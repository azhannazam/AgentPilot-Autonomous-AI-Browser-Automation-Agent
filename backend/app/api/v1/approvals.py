"""Approval routes (spec 7.2 "Approvals", 9.8).

Deciding goes through ``ApprovalGate.decide``: an atomic conditional UPDATE, so a second decision
(another tab, another user) gets 409 ``APPROVAL_ALREADY_DECIDED``.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.agent.describe import describe_action
from app.agent.secrets import display
from app.api.deps import Page, current_user, get_state, pagination, require_role
from app.errors import not_found
from app.models import Action, Approval, PlanStep, Run, User
from app.schemas.api import DecisionIn
from app.state import AppState
from app.timeutil import now_iso

router = APIRouter(prefix="/approvals")


def approval_out(s: Any, ap: Approval) -> dict[str, Any]:
    action = s.get(Action, ap.action_id)
    run = s.get(Run, ap.run_id)
    step = s.get(PlanStep, action.plan_step_id) if action and action.plan_step_id else None
    args = json.loads(action.args_json) if action else {}
    target = json.loads(action.target_json) if action and action.target_json else None
    decided_by = s.get(User, ap.decided_by) if ap.decided_by else None
    status = ap.status
    if status == "PENDING" and ap.expires_at <= now_iso():
        status = "EXPIRED"  # display only; the gate closes it atomically when its timer fires
    return {
        "id": ap.id, "run_id": ap.run_id, "action_id": ap.action_id, "status": status,
        "requested_at": ap.requested_at, "expires_at": ap.expires_at, "decided_at": ap.decided_at,
        "decided_by": decided_by.username if decided_by else None, "note": ap.note,
        "screenshot_url": f"/api/v1/artifacts/{ap.screenshot_artifact_id}/download"
        if ap.screenshot_artifact_id else None,
        "run_instruction": run.instruction if run else None,
        "step": {"step_no": step.step_no, "description": step.description} if step else None,
        "action": {
            "seq": action.seq, "tool": action.tool_name,
            "args": {k: display(v) if isinstance(v, str) else v for k, v in args.items()},
            "target": target, "reasoning": action.model_reasoning,
            "reasons": json.loads(action.sensitivity_reasons_json) if action.sensitivity_reasons_json else [],
            "description": describe_action(action.tool_name, args, target),
        } if action else None,
    }


@router.get("")
def inbox(status: str | None = Query(None, pattern="^(PENDING|APPROVED|REJECTED|EXPIRED)$"),
          run_id: int | None = None, page: Page = Depends(pagination), _: User = Depends(current_user),
          state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        stmt = select(Approval)
        if status:
            stmt = stmt.where(Approval.status == status)
        if run_id:
            stmt = stmt.where(Approval.run_id == run_id)
        total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        # Pending first (oldest expiry first), then the most recent decisions.
        rows = s.scalars(stmt.order_by((Approval.status != "PENDING"), Approval.expires_at.asc()
                                       if status == "PENDING" else Approval.id.desc())
                         .offset(page.offset).limit(page.page_size))
        return {"items": [approval_out(s, a) for a in rows], "page": page.page, "page_size": page.page_size,
                "total": total}
    return state.db.run(_q)


@router.get("/{approval_id}")
def get_approval(approval_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)
                 ) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        ap = s.get(Approval, approval_id)
        if ap is None:
            raise not_found("Approval")
        return approval_out(s, ap)
    return state.db.run(_q)


def _decide(approval_id: int, approve: bool, body: DecisionIn | None, user: User, state: AppState) -> dict[str, Any]:
    ap = state.approvals.decide(approval_id, approve=approve, user_id=user.id, note=body.note if body else None)
    return {"id": ap.id, "status": ap.status, "decided_by": user.username, "decided_at": ap.decided_at}


@router.post("/{approval_id}/approve")
async def approve(approval_id: int, body: DecisionIn | None = None, user: User = Depends(require_role("operator")),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    return _decide(approval_id, True, body, user, state)


@router.post("/{approval_id}/reject")
async def reject(approval_id: int, body: DecisionIn | None = None, user: User = Depends(require_role("operator")),
           state: AppState = Depends(get_state)) -> dict[str, Any]:
    return _decide(approval_id, False, body, user, state)
