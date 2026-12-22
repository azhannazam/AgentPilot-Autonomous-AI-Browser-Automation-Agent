"""Evaluation routes (spec 7.2): start a suite run (admin), list and read results (viewer)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import func, select

from app.api.deps import Page, current_user, get_state, pagination, require_role
from app.errors import ApiError, not_found
from app.evaluation.runner import plan_items, suite_out
from app.evaluation.tasks import CHAOS_MODES, Task, load_tasks
from app.models import EvalSuiteRun, User
from app.schemas.api import Strict
from app.services import audit
from app.state import AppState

router = APIRouter(prefix="/evaluation")


class SuiteRunIn(Strict):
    # Omit a field for "all"; an empty list is refused rather than read as "all" (QA, Phase 4).
    task_keys: list[str] | None = Field(default=None, min_length=1, max_length=50)
    chaos_modes: list[str] | None = Field(default=None, min_length=1, max_length=len(CHAOS_MODES))
    repeats: int = Field(default=3, ge=1, le=10)


def _tasks(state: AppState) -> list[Task]:
    try:
        return load_tasks(state.settings.resolved_eval_tasks_dir)
    except (OSError, ValueError) as exc:
        raise ApiError(500, "INTERNAL_ERROR", f"Evaluation tasks could not be loaded: {exc}") from exc


def task_out(t: Task) -> dict[str, Any]:
    return {"key": t.key, "title": t.title, "instruction": t.instruction, "chaos": list(t.chaos),
            "credential": t.credential, "approvals": t.approvals, "checks": t.checks}


@router.get("/tasks")
def list_tasks(_: User = Depends(current_user), state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    return [task_out(t) for t in _tasks(state)]


@router.post("/runs", status_code=201)
async def start_suite(body: SuiteRunIn, admin: User = Depends(require_role("admin")),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Starts in the background; poll GET /evaluation/runs/{id}. Default: every task, each of its chaos
    modes, 3 repeats (spec 13.6). Runs use the queue, so they wait behind user runs."""
    tasks = _tasks(state)
    if body.task_keys:
        unknown = set(body.task_keys) - {t.key for t in tasks}
        if unknown:
            raise ApiError(400, "VALIDATION_ERROR", f"Unknown tasks: {', '.join(sorted(unknown))}")
        tasks = [t for t in tasks if t.key in body.task_keys]
    if body.chaos_modes and set(body.chaos_modes) - set(CHAOS_MODES):
        raise ApiError(400, "VALIDATION_ERROR", f"Chaos modes must be among {', '.join(CHAOS_MODES)}")
    planned = len(plan_items(tasks, body.chaos_modes, body.repeats))
    suite_id = state.evaluation.start(tasks, body.chaos_modes, body.repeats, admin.id)
    return {"id": suite_id, "status": "RUNNING", "planned_runs": planned}


@router.post("/runs/{suite_id}/cancel")
async def cancel_suite(suite_id: int, admin: User = Depends(require_role("admin")),
                       state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Stops after the current task run is cancelled; finished results are kept."""
    state.evaluation.cancel(suite_id)
    state.db.run(lambda s: audit.record(s, action="EVALUATION_CANCEL_REQUESTED", entity_type="eval_suite_run",
                                        entity_id=suite_id, actor_type="USER", actor_user_id=admin.id))
    return {"id": suite_id, "status": "CANCELLING"}


@router.get("/runs")
def list_suites(page: Page = Depends(pagination), _: User = Depends(current_user),
                state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        total = s.scalar(select(func.count(EvalSuiteRun.id))) or 0
        rows = s.scalars(select(EvalSuiteRun).order_by(EvalSuiteRun.id.desc()).offset(page.offset)
                         .limit(page.page_size))
        return {"items": [suite_out(s, r) for r in rows], "page": page.page, "page_size": page.page_size,
                "total": total}
    return state.db.run(_q)


@router.get("/runs/{suite_id}")
def get_suite(suite_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)
              ) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        row = s.get(EvalSuiteRun, suite_id)
        if row is None:
            raise not_found("Evaluation run")
        return suite_out(s, row, with_results=True)
    return state.db.run(_q)
