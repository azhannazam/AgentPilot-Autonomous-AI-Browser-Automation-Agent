"""Audit log routes (spec 7.2, FR-RP-4): filtered timeline and hash-chain verification."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import Page, current_user, get_state, pagination, require_role
from app.models import AuditLog, User
from app.services import audit
from app.state import AppState

router = APIRouter(prefix="/audit")


def audit_out(row: AuditLog, users: dict[int, str]) -> dict[str, Any]:
    return {
        "id": row.id, "occurred_at": row.occurred_at, "actor_type": row.actor_type,
        "actor_user_id": row.actor_user_id,
        "actor": users.get(row.actor_user_id) if row.actor_user_id else row.actor_type.lower(),
        "action": row.action, "entity_type": row.entity_type, "entity_id": row.entity_id, "run_id": row.run_id,
        "detail": json.loads(row.detail_json) if row.detail_json else None, "entry_hash": row.entry_hash,
    }


@router.get("")
def list_audit(run_id: int | None = None, actor: str | None = Query(None, max_length=64),
               action: str | None = Query(None, max_length=64), from_: str | None = Query(None, alias="from"),
               to: str | None = None, order: str = Query("desc", pattern="^(asc|desc)$"),
               page: Page = Depends(pagination), _: User = Depends(current_user),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    """``actor`` is a username, or SYSTEM / AGENT / USER for the actor type. ``action`` may end in ``*``
    for a prefix match (e.g. ``APPROVAL_*``). ``from``/``to`` compare ISO timestamps (a date works)."""
    def _q(s: Any) -> dict[str, Any]:
        stmt = select(AuditLog)
        if run_id:
            stmt = stmt.where(AuditLog.run_id == run_id)
        if actor:
            if actor.upper() in ("SYSTEM", "AGENT", "USER"):
                stmt = stmt.where(AuditLog.actor_type == actor.upper())
            else:
                uid = s.scalar(select(User.id).where(User.username == actor))
                stmt = stmt.where(AuditLog.actor_user_id == (uid or -1))
        if action:
            a = action.strip().upper()
            if a.endswith("*"):  # prefix match; LIKE wildcards in the input are literal
                prefix = a[:-1].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                stmt = stmt.where(AuditLog.action.like(prefix + "%", escape="\\"))
            else:
                stmt = stmt.where(AuditLog.action == a)
        if from_:
            stmt = stmt.where(AuditLog.occurred_at >= from_)
        if to:
            # a bare date includes the whole day
            stmt = stmt.where(AuditLog.occurred_at <= (to + "T23:59:59.999Z" if len(to) == 10 else to))
        total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        key = AuditLog.id.asc() if order == "asc" else AuditLog.id.desc()
        rows = list(s.scalars(stmt.order_by(key).offset(page.offset).limit(page.page_size)))
        users = {u.id: u.username for u in s.scalars(select(User))}
        actions = [r for (r,) in s.execute(select(AuditLog.action).distinct().order_by(AuditLog.action))]
        return {"items": [audit_out(r, users) for r in rows], "page": page.page, "page_size": page.page_size,
                "total": total, "actions": actions}
    return state.db.run(_q)


@router.get("/verify")
def verify(_: User = Depends(require_role("admin")), state: AppState = Depends(get_state)) -> dict[str, Any]:
    return state.db.run(audit.verify_chain)
