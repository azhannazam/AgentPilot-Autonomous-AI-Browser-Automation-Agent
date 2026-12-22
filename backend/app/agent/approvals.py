"""Approval gate (spec 9.8, FR-HA-*, BR-3).

``assert_execution_permitted`` is THE single place that enforces BR-3: a sensitive action is
executed only when a joined approval row has status ``APPROVED``. The tool runner calls it
immediately before Playwright, regardless of what happened earlier in the pipeline.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from app.db import Database, must_get
from app.errors import ApiError
from app.models import Action, Approval
from app.services import audit
from app.services.events import EventBus
from app.timeutil import now_iso, to_iso, utcnow

log = logging.getLogger(__name__)


class ApprovalNotGranted(Exception):
    """Raised by assert_execution_permitted. Never caught silently."""


def assert_execution_permitted(db: Database, action_id: int) -> None:
    """BR-3: refuse to execute a sensitive action without an APPROVED approval record."""

    def _check(s: Any) -> None:
        action = s.get(Action, action_id)
        if action is None:
            raise ApprovalNotGranted(f"Action {action_id} does not exist")
        if not action.is_sensitive:
            return
        approval = s.scalars(select(Approval).where(Approval.action_id == action_id)).first()
        if approval is None or approval.status != "APPROVED":
            status = approval.status if approval else "MISSING"
            raise ApprovalNotGranted(f"Sensitive action {action_id} has approval status {status}")

    db.run(_check)


@dataclass
class ApprovalOutcome:
    approval_id: int
    status: str  # APPROVED | REJECTED | EXPIRED | CANCELLED
    note: str | None = None
    decided_by: int | None = None


class ApprovalGate:
    def __init__(self, db: Database, events: EventBus) -> None:
        self.db = db
        self.events = events
        self._waiters: dict[int, asyncio.Event] = {}

    async def request_and_wait(self, *, run_id: int, action_id: int, reasons: list[str], timeout_s: float,
                               request_payload: dict[str, Any], screenshot_artifact_id: int | None,
                               cancel_event: asyncio.Event | None = None) -> ApprovalOutcome:
        requested = utcnow()
        expires = requested + timedelta(seconds=timeout_s)

        def _create(s: Any) -> int:
            ap = Approval(action_id=action_id, run_id=run_id, status="PENDING",
                          screenshot_artifact_id=screenshot_artifact_id, requested_at=to_iso(requested),
                          expires_at=to_iso(expires))
            s.add(ap)
            s.flush()
            audit.record(s, action="APPROVAL_REQUESTED", entity_type="approval", entity_id=ap.id,
                         actor_type="AGENT", run_id=run_id, detail={"action_id": action_id, "reasons": reasons})
            return ap.id

        approval_id = self.db.run(_create)
        waiter = asyncio.Event()
        self._waiters[approval_id] = waiter
        self.events.publish(run_id, "approval.requested", {
            **request_payload, "approval_id": approval_id, "reasons": reasons, "expires_at": to_iso(expires),
            "screenshot_url": f"/api/v1/artifacts/{screenshot_artifact_id}/download"
            if screenshot_artifact_id else None})
        try:
            waits = [asyncio.create_task(waiter.wait())]
            if cancel_event is not None:
                waits.append(asyncio.create_task(cancel_event.wait()))
            done, pending = await asyncio.wait(waits, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        finally:
            self._waiters.pop(approval_id, None)

        if not waiter.is_set():
            # Expired or cancelled: atomically close the request if still pending.
            final = "CANCELLED" if cancel_event is not None and cancel_event.is_set() else "EXPIRED"

            def _expire(s: Any) -> int:
                res = s.execute(update(Approval).where(Approval.id == approval_id, Approval.status == "PENDING")
                                .values(status="EXPIRED", note="Run cancelled" if final == "CANCELLED" else None))
                if res.rowcount:
                    audit.record(s, action="APPROVAL_EXPIRED", entity_type="approval", entity_id=approval_id,
                                 run_id=run_id, detail={"reason": final})
                return int(res.rowcount)

            if self.db.run(_expire):
                self.events.publish(run_id, "approval.decided", {"approval_id": approval_id, "status": "EXPIRED"})
                return ApprovalOutcome(approval_id, final)
        row = self.db.run(lambda s: must_get(s, Approval, approval_id))
        return ApprovalOutcome(approval_id, row.status, row.note, row.decided_by)

    def decide(self, approval_id: int, *, approve: bool, user_id: int, note: str | None) -> Approval:
        """Atomic decision (E15): the second decider gets 409."""
        status = "APPROVED" if approve else "REJECTED"

        def _decide(s: Any) -> Approval:
            ap = s.get(Approval, approval_id)
            if ap is None:
                raise ApiError(404, "NOT_FOUND", "Approval not found.")
            if ap.status == "PENDING" and ap.expires_at <= now_iso():
                raise ApiError(409, "APPROVAL_EXPIRED", "This approval request has expired.")
            res = s.execute(update(Approval).where(Approval.id == approval_id, Approval.status == "PENDING")
                            .values(status=status, decided_by=user_id, decided_at=now_iso(),
                                    note=(note or None)))
            if res.rowcount == 0:
                s.refresh(ap)
                if ap.status == "EXPIRED":
                    raise ApiError(409, "APPROVAL_EXPIRED", "This approval request has expired.")
                raise ApiError(409, "APPROVAL_ALREADY_DECIDED", f"Approval already {ap.status.lower()}.")
            audit.record(s, action=f"APPROVAL_{status}", entity_type="approval", entity_id=approval_id,
                         actor_type="USER", actor_user_id=user_id, run_id=ap.run_id, detail={"note": note})
            s.refresh(ap)
            return ap

        ap = self.db.run(_decide)
        self.events.publish(ap.run_id, "approval.decided",
                            {"approval_id": ap.id, "status": ap.status, "decided_by": user_id, "note": ap.note})
        waiter = self._waiters.get(approval_id)
        if waiter is not None:
            waiter.set()
        return ap
