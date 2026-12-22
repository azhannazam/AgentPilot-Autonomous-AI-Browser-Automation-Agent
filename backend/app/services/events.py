"""Event bus (spec 4.2, 7.3 "Event stream").

Each event is persisted to ``run_events`` with a per-run monotonically increasing ``seq``
(the SSE ``id``) and then pushed to in-process subscribers. SSE clients that reconnect send
``Last-Event-ID`` and the missing events are replayed from the table.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from app.db import Database
from app.models import RunEvent
from app.redaction import redact_obj
from app.timeutil import now_iso

log = logging.getLogger(__name__)

EVENT_TYPES = {
    "run.status", "plan.created", "plan.replanned", "step.started", "step.finished", "action.proposed",
    "action.invalid", "action.blocked", "action.result", "recovery.started", "approval.requested",
    "approval.decided", "artifact.created", "limit.reached", "report.ready",
}


@dataclass
class Event:
    run_id: int
    seq: int
    type: str
    payload: dict[str, Any]
    created_at: str

    def as_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "seq": self.seq, "type": self.type, "payload": self.payload,
                "created_at": self.created_at}


class EventBus:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._subscribers: dict[int, set[asyncio.Queue[Event]]] = {}
        self._global: set[asyncio.Queue[Event]] = set()

    def publish(self, run_id: int, event_type: str, payload: dict[str, Any]) -> Event:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Unknown event type {event_type}")
        safe = redact_obj(payload)

        def _persist(s: Any) -> Event:
            seq = (s.scalar(select(func.max(RunEvent.seq)).where(RunEvent.run_id == run_id)) or 0) + 1
            ts = now_iso()
            s.add(RunEvent(run_id=run_id, seq=seq, event_type=event_type,
                           payload_json=json.dumps(safe, default=str, ensure_ascii=False), created_at=ts))
            return Event(run_id, seq, event_type, safe, ts)

        ev = self.db.run(_persist)
        for q in list(self._subscribers.get(run_id, ())) + list(self._global):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # pragma: no cover - slow consumer; it will replay from DB
                log.warning("event queue full", extra={"run_id": run_id})
        return ev

    def replay(self, run_id: int, after_seq: int = 0) -> list[Event]:
        def _q(s: Any) -> list[Event]:
            rows = s.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
                             .order_by(RunEvent.seq))
            return [Event(r.run_id, r.seq, r.event_type, json.loads(r.payload_json), r.created_at) for r in rows]

        return self.db.run(_q)

    def subscribe(self, run_id: int | None) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        if run_id is None:
            self._global.add(q)
        else:
            self._subscribers.setdefault(run_id, set()).add(q)
        return q

    def unsubscribe(self, run_id: int | None, q: asyncio.Queue[Event]) -> None:
        if run_id is None:
            self._global.discard(q)
        else:
            self._subscribers.get(run_id, set()).discard(q)
