"""Run routes (spec 7.2 "Runs"): create, history, detail, controls, plan review, live events (SSE),
screenshots, artifacts and reports.

Rule: an endpoint that signals the running agent (RunControl events, approval waiters, the worker
wake-up, timers) MUST be ``async def`` so it runs on the event-loop thread. FastAPI runs plain
``def`` endpoints in a thread pool, and asyncio primitives are not thread-safe.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from sqlalchemy import delete, func, or_, select

from app.agent.secrets import display
from app.api.deps import Page, current_user, get_state, pagination, require_role
from app.errors import ApiError, not_found
from app.models import Action, Approval, Artifact, Plan, PlanStep, Run, User
from app.schemas.api import ClarificationIn, PlanEditIn, RunCreatedOut, RunCreateIn
from app.services import audit
from app.services.artifacts import artifact_path
from app.services.events import Event
from app.services.reports import FORMATS, build_report, generate_reports, render
from app.services.retention import remove_run_folder
from app.services.run_manager import RunManager
from app.services.runs import create_run
from app.state import AppState

router = APIRouter(prefix="/runs")


def run_summary(r: Run) -> dict[str, Any]:
    return {
        "id": r.id, "instruction": r.instruction, "status": r.status, "start_url": r.start_url,
        "failure_code": r.failure_code, "failure_message": r.failure_message, "outcome_summary": r.outcome_summary,
        "model_name": r.model_name, "prompt_version": r.prompt_version, "action_count": r.action_count,
        "llm_call_count": r.llm_call_count, "retry_count": r.retry_count, "replan_count": r.replan_count,
        "review_plan": bool(r.review_plan), "headless": bool(r.headless), "parent_run_id": r.parent_run_id,
        "is_evaluation": bool(r.is_evaluation), "created_by": r.created_by, "created_at": r.created_at,
        "started_at": r.started_at, "finished_at": r.finished_at, "limits": json.loads(r.limits_json),
    }


def action_out(a: Action) -> dict[str, Any]:
    args = json.loads(a.args_json)
    if "text" in args:
        args = {**args, "text_display": display(str(args["text"]))}
    return {
        "id": a.id, "seq": a.seq, "plan_step_id": a.plan_step_id, "tool": a.tool_name, "args": args,
        "reasoning": a.model_reasoning, "target": json.loads(a.target_json) if a.target_json else None,
        "status": a.status, "is_sensitive": bool(a.is_sensitive),
        "sensitivity_reasons": json.loads(a.sensitivity_reasons_json) if a.sensitivity_reasons_json else [],
        "attempt": a.attempt, "retry_of_action_id": a.retry_of_action_id, "recovery_level": a.recovery_level,
        "error_type": a.error_type, "error_message": a.error_message,
        "result": json.loads(a.result_json) if a.result_json else None,
        "verification": json.loads(a.verification_json) if a.verification_json else [],
        "url_before": a.url_before, "url_after": a.url_after, "duration_ms": a.duration_ms,
        "created_at": a.created_at, "finished_at": a.finished_at,
    }


def plans_out(s: Any, run_id: int) -> list[dict[str, Any]]:
    out = []
    for p in s.scalars(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version)):
        steps = s.scalars(select(PlanStep).where(PlanStep.plan_id == p.id).order_by(PlanStep.step_no))
        out.append({"id": p.id, "version": p.version, "reason": p.reason, "reason_detail": p.reason_detail,
                    "is_current": bool(p.is_current), "created_at": p.created_at,
                    "steps": [{"id": st.id, "step_no": st.step_no, "description": st.description,
                               "success_criteria": st.success_criteria,
                               "expected_check": json.loads(st.expected_check_json) if st.expected_check_json
                               else None, "status": st.status, "result_note": st.result_note,
                               "started_at": st.started_at, "finished_at": st.finished_at} for st in steps]})
    return out


@router.post("", status_code=201, response_model=RunCreatedOut)
async def create(body: RunCreateIn, user: User = Depends(require_role("operator")),
           state: AppState = Depends(get_state)) -> RunCreatedOut:
    def _c(s: Any) -> tuple[Run, int]:
        run = create_run(s, user_id=user.id, instruction=body.instruction, model_name=state.llm.model_name,
                         start_url=body.start_url, credential_name=body.credential_name,
                         review_plan=body.review_plan, headless=body.headless)
        ahead = s.scalar(select(func.count(Run.id)).where(Run.status == "QUEUED", Run.id < run.id)) or 0
        return run, int(ahead)

    run, position = state.db.run(_c)
    if state.run_manager is not None:
        state.run_manager.notify()
    return RunCreatedOut(id=run.id, status=run.status, queue_position=position,
                         events_url=f"/api/v1/runs/{run.id}/events")


@router.get("")
def history(status: str | None = None, q: str | None = None, from_: str | None = Query(None, alias="from"),
            to: str | None = None, created_by: int | None = None, is_evaluation: bool | None = None,
            page: Page = Depends(pagination),
            _: User = Depends(current_user), state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        stmt = select(Run)
        if status:
            stmt = stmt.where(Run.status.in_([x.strip().upper() for x in status.split(",")]))
        if q:
            text_q = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # literal text search
            like = f"%{text_q}%"
            stmt = stmt.where(or_(Run.instruction.ilike(like, escape="\\"),
                                  Run.outcome_summary.ilike(like, escape="\\")))
        if from_:
            stmt = stmt.where(Run.created_at >= from_)
        if to:  # a bare date includes the whole day, as in GET /audit
            stmt = stmt.where(Run.created_at <= (to + "T23:59:59.999Z" if len(to) == 10 else to))
        if created_by:
            stmt = stmt.where(Run.created_by == created_by)
        if is_evaluation is not None:
            stmt = stmt.where(Run.is_evaluation == int(is_evaluation))
        total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = s.scalars(stmt.order_by(Run.created_at.desc(), Run.id.desc()).offset(page.offset)
                         .limit(page.page_size))
        return {"items": [run_summary(r) for r in rows], "page": page.page, "page_size": page.page_size,
                "total": total}
    return state.db.run(_q)


@router.get("/{run_id}")
def detail(run_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        run = s.get(Run, run_id)
        if run is None:
            raise not_found("Run")
        plans = plans_out(s, run_id)
        current = next((p for p in plans if p["is_current"]), None)
        ahead = 0
        if run.status == "QUEUED":
            ahead = s.scalar(select(func.count(Run.id)).where(Run.status == "QUEUED", Run.id < run.id)) or 0
        return {**run_summary(run), "plan": current, "plan_versions": len(plans),
                "pending_approval": pending_approval(s, run_id), "queue_position": int(ahead),
                "question": run.failure_message if run.status == "NEEDS_CLARIFICATION" else None}
    return state.db.run(_q)


@router.get("/{run_id}/plan")
def plan_versions(run_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)
                  ) -> list[dict[str, Any]]:
    def _q(s: Any) -> list[dict[str, Any]]:
        if s.get(Run, run_id) is None:
            raise not_found("Run")
        return plans_out(s, run_id)
    return state.db.run(_q)


@router.get("/{run_id}/actions")
def actions(run_id: int, page: Page = Depends(pagination), _: User = Depends(current_user),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _q(s: Any) -> dict[str, Any]:
        if s.get(Run, run_id) is None:
            raise not_found("Run")
        total = s.scalar(select(func.count(Action.id)).where(Action.run_id == run_id)) or 0
        rows = s.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq)
                         .offset(page.offset).limit(page.page_size))
        return {"items": [action_out(a) for a in rows], "page": page.page, "page_size": page.page_size,
                "total": total}
    return state.db.run(_q)


# ------------------------------------------------------------------ helpers
SSE_HEARTBEAT_S = 15.0
SCREENSHOT_KINDS = ("SCREENSHOT", "ERROR_SCREENSHOT", "APPROVAL_SCREENSHOT")


def manager(state: AppState) -> RunManager:
    if state.run_manager is None:
        raise ApiError(503, "INTERNAL_ERROR", "The run worker is not running.")
    rm: RunManager = state.run_manager
    return rm


def _must_run(s: Any, run_id: int) -> Run:
    run = s.get(Run, run_id)
    if run is None:
        raise not_found("Run")
    return run


def pending_approval(s: Any, run_id: int) -> dict[str, Any] | None:
    ap = s.scalars(select(Approval).where(Approval.run_id == run_id, Approval.status == "PENDING")
                   .order_by(Approval.id.desc())).first()
    return {"id": ap.id, "expires_at": ap.expires_at, "action_id": ap.action_id} if ap else None


def artifact_out(a: Artifact) -> dict[str, Any]:
    meta = json.loads(a.meta_json) if a.meta_json else {}
    return {"id": a.id, "run_id": a.run_id, "action_id": a.action_id, "kind": a.kind, "name": a.name,
            "mime_type": a.mime_type, "size_bytes": a.size_bytes, "sha256": a.sha256, "rows": meta.get("rows"),
            "created_at": a.created_at, "download_url": f"/api/v1/artifacts/{a.id}/download"}


# ------------------------------------------------------------------ controls
@router.post("/{run_id}/cancel")
async def cancel(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
           ) -> dict[str, Any]:
    return {"id": run_id, "status": manager(state).cancel(run_id, user.id)}


@router.post("/{run_id}/pause")
async def pause(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
          ) -> dict[str, Any]:
    return {"id": run_id, "status": manager(state).pause(run_id, user.id)}


@router.post("/{run_id}/resume")
async def resume(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
           ) -> dict[str, Any]:
    return {"id": run_id, "status": manager(state).resume(run_id, user.id)}


@router.post("/{run_id}/rerun", status_code=201, response_model=RunCreatedOut)
async def rerun(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
          ) -> RunCreatedOut:
    rm = manager(state)
    run = rm.rerun(run_id, user.id, state.llm.model_name)
    return RunCreatedOut(id=run.id, status=run.status, queue_position=rm.queue_position(run),
                         events_url=f"/api/v1/runs/{run.id}/events")


@router.post("/{run_id}/clarification")
async def clarification(run_id: int, body: ClarificationIn, user: User = Depends(require_role("operator")),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    status = manager(state).answer_clarification(run_id, user.id, body.answer)
    return {"id": run_id, "status": status}


@router.post("/{run_id}/plan/approve")
async def approve_plan(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
                 ) -> dict[str, Any]:
    manager(state).approve_plan(run_id, user.id)
    return {"id": run_id, "status": "RUNNING"}


@router.post("/{run_id}/plan/reject")
async def reject_plan(run_id: int, user: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
                ) -> dict[str, Any]:
    manager(state).reject_plan(run_id, user.id)
    return {"id": run_id, "status": "FAILED"}


@router.put("/{run_id}/plan")
async def edit_plan(run_id: int, body: PlanEditIn, user: User = Depends(require_role("operator")),
              state: AppState = Depends(get_state)) -> dict[str, Any]:
    manager(state).approve_plan(run_id, user.id, steps=[st.model_dump() for st in body.steps])
    return {"id": run_id, "status": "RUNNING"}


@router.delete("/{run_id}", status_code=204)
def delete_run(run_id: int, user: User = Depends(require_role("admin")), state: AppState = Depends(get_state)
               ) -> Response:
    rm = state.run_manager
    def _del(s: Any) -> None:
        run = _must_run(s, run_id)
        if not run.is_terminal or (rm is not None and rm.active_run_id == run_id):
            raise ApiError(409, "INVALID_STATE_TRANSITION", f"Only finished runs can be deleted (run is {run.status}).")
        s.execute(delete(Run).where(Run.id == run_id))
        audit.record(s, action="RUN_DELETED", entity_type="run", entity_id=run_id, actor_type="USER",
                     actor_user_id=user.id, run_id=run_id, detail={"instruction": run.instruction[:200]})
    state.db.run(_del)
    remove_run_folder(state.settings.resolved_data_dir, run_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ live events (SSE)
def _sse(ev: Event) -> str:
    return f"id: {ev.seq}\nevent: {ev.type}\ndata: {json.dumps(ev.payload, ensure_ascii=False, default=str)}\n\n"


@router.get("/{run_id}/events")
async def events(run_id: int, request: Request, last_event_id: int | None = Query(None, ge=0),
                 _: User = Depends(current_user), state: AppState = Depends(get_state)) -> StreamingResponse:
    """Server-sent events. Reconnecting clients send Last-Event-ID; missed events are replayed from the DB.

    The stream ends after ``report.ready`` (or when the run is finished and the stream has been idle),
    so the browser's automatic reconnect only replays what it has not seen.
    """
    state.db.run(lambda s: _must_run(s, run_id))
    header = request.headers.get("last-event-id", "")
    after = int(header) if header.isdigit() else (last_event_id or 0)
    queue = state.events.subscribe(run_id)  # subscribe before replay so nothing falls in between

    async def gen() -> AsyncIterator[str]:
        sent = after
        try:
            yield "retry: 3000\n\n"
            for ev in state.events.replay(run_id, after):
                yield _sse(ev)
                sent = ev.seq
                if ev.type == "report.ready":
                    return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=SSE_HEARTBEAT_S)
                except TimeoutError:
                    if state.db.run(lambda s: _must_run(s, run_id).is_terminal):
                        return
                    yield ": keep-alive\n\n"
                    continue
                if ev.seq <= sent:
                    continue
                yield _sse(ev)
                sent = ev.seq
                if ev.type == "report.ready":
                    return
        finally:
            state.events.unsubscribe(run_id, queue)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ screenshots, artifacts, reports
def _file_response(state: AppState, a: Artifact, inline: bool) -> FileResponse:
    try:
        path = artifact_path(state.settings.resolved_data_dir, a)
    except ValueError as exc:
        raise not_found("Artifact") from exc
    if not path.is_file():
        raise not_found("Artifact file")
    resp = FileResponse(path, media_type=a.mime_type, filename=a.name,
                        content_disposition_type="inline" if inline else "attachment")
    # Files came from visited sites or the agent: even served inline they get no script and no same-origin
    # access (QA finding, Phase 2: an HTML report opened through the artifact link).
    resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    return resp


@router.get("/{run_id}/screenshot/latest")
def latest_screenshot(run_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)
                      ) -> FileResponse:
    def _q(s: Any) -> Artifact:
        _must_run(s, run_id)
        a = s.scalars(select(Artifact).where(Artifact.run_id == run_id, Artifact.kind.in_(SCREENSHOT_KINDS))
                      .order_by(Artifact.id.desc())).first()
        if a is None:
            raise not_found("Screenshot")
        return a
    resp = _file_response(state, state.db.run(_q), inline=True)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/{run_id}/artifacts")
def run_artifacts(run_id: int, _: User = Depends(current_user), state: AppState = Depends(get_state)
                  ) -> list[dict[str, Any]]:
    def _q(s: Any) -> list[dict[str, Any]]:
        _must_run(s, run_id)
        return [artifact_out(a) for a in s.scalars(select(Artifact).where(Artifact.run_id == run_id)
                                                   .order_by(Artifact.id))]
    return state.db.run(_q)


@router.get("/{run_id}/report", response_model=None)
def report(run_id: int, format: str = Query("json", pattern="^(json|md|html)$"), download: bool = False,
           _: User = Depends(current_user), state: AppState = Depends(get_state)) -> Response:
    run = state.db.run(lambda s: _must_run(s, run_id))
    kind, mime = FORMATS[format]
    if run.is_terminal:
        art = state.db.run(lambda s: s.scalars(select(Artifact).where(Artifact.run_id == run_id,
                                                                      Artifact.kind == kind)).first())
        if art is None:  # e.g. generated before Phase 2 or a failed write: build it now
            generate_reports(state.db, state.settings.resolved_data_dir, run_id)
            art = state.db.run(lambda s: s.scalars(select(Artifact).where(Artifact.run_id == run_id,
                                                                          Artifact.kind == kind)).first())
        if art is None:
            raise not_found("Report")
        body = artifact_path(state.settings.resolved_data_dir, art).read_text(encoding="utf-8")
    else:  # live preview of a run in progress; not stored
        body = render(state.db.run(lambda s: build_report(s, run_id)), format)
    headers: dict[str, str] = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="report_run{run_id}.{format}"'
    if format == "json" and not download:
        return JSONResponse(json.loads(body), headers=headers)
    if format == "html":
        # The report contains text taken from websites: render it with scripts disabled.
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    return Response(body, media_type=mime, headers=headers)


artifacts_router = APIRouter(prefix="/artifacts")


@artifacts_router.get("/{artifact_id}/download")
def download(artifact_id: int, inline: bool = False, _: User = Depends(current_user),
             state: AppState = Depends(get_state)) -> FileResponse:
    a = state.db.run(lambda s: s.get(Artifact, artifact_id))
    if a is None:
        raise not_found("Artifact")
    is_image = a.mime_type.startswith("image/")
    return _file_response(state, a, inline=inline or is_image)
