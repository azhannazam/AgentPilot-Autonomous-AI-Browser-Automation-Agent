"""Append-only, hash-chained audit log (spec 6.3, FR-RP-4).

``entry_hash = sha256(prev_hash || canonical_json(entry))``. The database rejects UPDATE and
DELETE on ``audit_log`` through triggers; ``verify_chain`` recomputes every hash.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditLog
from app.redaction import redact_obj
from app.timeutil import now_iso

GENESIS = "0" * 64


def _entry_hash(prev_hash: str, fields: dict[str, Any]) -> str:
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev_hash + canonical).encode("utf-8")).hexdigest()


def _fields(row: AuditLog) -> dict[str, Any]:
    return {
        "occurred_at": row.occurred_at, "actor_type": row.actor_type, "actor_user_id": row.actor_user_id,
        "action": row.action, "entity_type": row.entity_type, "entity_id": row.entity_id,
        "run_id": row.run_id, "detail_json": row.detail_json,
    }


def record(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    actor_type: str = "SYSTEM",
    actor_user_id: int | None = None,
    run_id: int | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """Append one entry. Must be called inside the caller's transaction."""
    # Take SQLite's write lock before reading the chain head, so two writers (thread-pool endpoints and the agent
    # loop) cannot both link to the same previous entry and fork the chain (QA finding M2, Phase 4). A
    # transaction holding an older snapshot gets "database is locked" here, and Database.run retries it.
    session.execute(text("UPDATE audit_log SET action = action WHERE 0"))
    last = session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(1)).first()
    prev_hash = last.entry_hash if last else GENESIS
    row = AuditLog(
        occurred_at=now_iso(), actor_type=actor_type, actor_user_id=actor_user_id, action=action,
        entity_type=entity_type, entity_id=entity_id, run_id=run_id,
        detail_json=json.dumps(redact_obj(detail), sort_keys=True, default=str) if detail is not None else None,
        prev_hash=prev_hash, entry_hash="",
    )
    row.entry_hash = _entry_hash(prev_hash, _fields(row))
    session.add(row)
    session.flush()
    return row


def verify_chain(session: Session) -> dict[str, Any]:
    prev = GENESIS
    count = 0
    for row in session.scalars(select(AuditLog).order_by(AuditLog.id)):
        if row.prev_hash != prev or row.entry_hash != _entry_hash(prev, _fields(row)):
            return {"valid": False, "entries": count, "first_bad_id": row.id}
        prev = row.entry_hash
        count += 1
    return {"valid": True, "entries": count, "first_bad_id": None}
