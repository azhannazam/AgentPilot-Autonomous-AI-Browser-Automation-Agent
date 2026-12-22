"""Run manager (spec 9.1, FR-TS-4/5, BR-6).

One worker executes queued runs one at a time. The API never touches a running agent directly:
it goes through this class, which holds the ``RunControl`` of the active run.

Concurrency rules
- A run is *claimed* with a conditional UPDATE (``QUEUED -> PLANNING``) after its control has been
  registered, so a cancel that races with the claim is never lost.
- Cancelling a queued or parked run (``QUEUED``, ``NEEDS_CLARIFICATION``) is a conditional UPDATE;
  cancelling the active run sets its control's cancel event and the loop stops at the next checkpoint.
- Startup recovery: runs left in an in-progress status by a previous process are failed with
  ``SERVER_RESTARTED``, their pending approvals expire, and a report is generated (BR-6).
  ``QUEUED`` and ``NEEDS_CLARIFICATION`` runs are kept: they hold no in-memory state.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update

from app.agent import planner
from app.agent.approvals import ApprovalGate
from app.agent.context import RunControl
from app.agent.llm.base import LLMClient
from app.agent.llm.gateway import LLMGateway
from app.agent.loop import AgentDeps, AgentLoop, SessionFactory
from app.agent.prompts import PROMPT_VERSION
from app.db import Database
from app.errors import ApiError
from app.models import Approval, Credential, PlanStep, Run
from app.services import audit
from app.services.events import EventBus
from app.services.reports import generate_reports
from app.services.runs import MAX_INSTRUCTION, create_run
from app.services.vault import Vault
from app.timeutil import now_iso

log = logging.getLogger(__name__)

IN_PROGRESS = ("PLANNING", "AWAITING_PLAN_APPROVAL", "RUNNING", "AWAITING_APPROVAL", "PAUSED")
CANCELLABLE_IDLE = ("QUEUED", "NEEDS_CLARIFICATION")
MAX_USER_STEPS = 12


class RunManager:
    def __init__(self, *, db: Database, events: EventBus, approvals: ApprovalGate, vault: Vault, llm: LLMClient,
                 data_dir: Path, demo_host: str, controls: dict[int, RunControl] | None = None,
                 session_factory: SessionFactory | None = None, check_llm_health: bool = True,
                 poll_interval: float = 1.0, force_cancel_after: float = 3.0) -> None:
        self.db = db
        self.events = events
        self.data_dir = data_dir
        self.controls: dict[int, RunControl] = controls if controls is not None else {}
        deps = AgentDeps(db=db, gateway=LLMGateway(db, llm, PROMPT_VERSION), events=events, approvals=approvals,
                         vault=vault, data_dir=data_dir, demo_host=demo_host, check_llm_health=check_llm_health,
                         on_finished=[self._on_finished])
        if session_factory is not None:
            deps.session_factory = session_factory
        self.loop = AgentLoop(deps)
        self.poll_interval = poll_interval
        self.force_cancel_after = force_cancel_after
        self._inner: asyncio.Task[str] | None = None
        self._forced: set[int] = set()
        self.active_run_id: int | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.fail_orphaned_runs()
        self._task = asyncio.create_task(self._worker(), name="agentpilot-run-worker")

    async def stop(self, grace_s: float = 15.0) -> None:
        self._stopping = True
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
            await asyncio.wait_for(self._task, grace_s)
        self._task = None
        # Anything that was mid-run is now orphaned: close it the same way a restart would.
        self.fail_orphaned_runs(message="The server stopped while this run was in progress.")

    def notify(self) -> None:
        self._wake.set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _worker(self) -> None:
        while not self._stopping:
            run_id = self._claim_next()
            if run_id is None:
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self.poll_interval)
                continue
            control = self.controls[run_id]
            self.active_run_id = run_id
            self._inner = asyncio.create_task(self.loop.execute_run(run_id, control))
            try:
                await self._inner  # execute_run never raises, except when its task is cancelled
            except asyncio.CancelledError:
                if run_id not in self._forced or self._stopping:
                    raise
                # Forced cancel (the loop was blocked, e.g. in a long LLM call): close the run here.
                self._expire_pending_approvals(run_id)
                if not self._is_terminal(run_id):
                    self.loop.finish_run(run_id, "CANCELLED", message="Cancelled by the user.")
                    self.write_reports(run_id)
            except Exception:  # noqa: BLE001 - defensive: the worker must survive any run
                log.exception("run worker: execute_run raised", extra={"run_id": run_id})
                self._fail_if_open(run_id, "INTERNAL_ERROR", "The run stopped unexpectedly.")
            finally:
                self._inner = None
                self._forced.discard(run_id)
                self.active_run_id = None
                self.controls.pop(run_id, None)

    def _is_terminal(self, run_id: int) -> bool:
        run = self.db.run(lambda s: s.get(Run, run_id))
        return run is None or bool(run.is_terminal)

    def _claim_next(self) -> int | None:
        run_id = self.db.run(lambda s: s.scalar(
            select(Run.id).where(Run.status == "QUEUED").order_by(Run.created_at, Run.id).limit(1)))
        if run_id is None:
            return None
        self.controls[run_id] = RunControl()

        def _claim(s: Any) -> int:
            res = s.execute(update(Run).where(Run.id == run_id, Run.status == "QUEUED")
                            .values(status="PLANNING", started_at=func.coalesce(Run.started_at, now_iso())))
            return int(res.rowcount)

        if self.db.run(_claim) == 0:  # cancelled between select and claim
            self.controls.pop(run_id, None)
            return None
        return int(run_id)

    # ------------------------------------------------------------------ finishing
    def _on_finished(self, run_id: int) -> None:
        self.write_reports(run_id)

    def write_reports(self, run_id: int) -> None:
        try:
            ids = generate_reports(self.db, self.data_dir, run_id)
            self.events.publish(run_id, "report.ready", {
                "formats": list(ids), "report_url": f"/api/v1/runs/{run_id}/report"})
        except Exception:  # noqa: BLE001 - a report failure must not mask the run outcome
            log.exception("report generation failed", extra={"run_id": run_id})

    def _fail_if_open(self, run_id: int, code: str, message: str) -> None:
        run = self.db.run(lambda s: s.get(Run, run_id))
        if run is not None and not run.is_terminal:
            self._expire_pending_approvals(run_id)
            self.loop.finish_run(run_id, "FAILED", code=code, message=message)
            self.write_reports(run_id)

    def _expire_pending_approvals(self, run_id: int) -> None:
        def _x(s: Any) -> None:
            s.execute(update(Approval).where(Approval.run_id == run_id, Approval.status == "PENDING")
                      .values(status="EXPIRED", note="Run ended before a decision was made"))
        self.db.run(_x)

    def fail_orphaned_runs(self, message: str = "The server restarted while this run was in progress.") -> list[int]:
        ids = self.db.run(lambda s: list(s.scalars(select(Run.id).where(Run.status.in_(IN_PROGRESS)))))
        for run_id in ids:
            if run_id == self.active_run_id and self.running:
                continue
            log.warning("failing orphaned run", extra={"run_id": run_id})
            self._fail_if_open(run_id, "SERVER_RESTARTED", message)
        return ids

    def fail_orphaned_evaluation_runs(self) -> list[int]:
        """At start-up no evaluation suite is running, so an unfinished evaluation run has no harness to decide
        its approvals: fail it instead of letting it block the queue (QA finding L6, Phase 4)."""
        ids = self.db.run(lambda s: list(s.scalars(select(Run.id).where(
            Run.is_evaluation == 1, Run.status.in_(("QUEUED", "NEEDS_CLARIFICATION"))))))
        for run_id in ids:
            self._fail_if_open(run_id, "SERVER_RESTARTED", "The evaluation suite that started this run was "
                                                           "interrupted by a server restart.")
        return ids

    # ------------------------------------------------------------------ controls (API)
    def _get(self, run_id: int) -> Run:
        run = self.db.run(lambda s: s.get(Run, run_id))
        if run is None:
            raise ApiError(404, "NOT_FOUND", "Run not found.")
        return run

    @staticmethod
    def _invalid(run: Run, what: str) -> ApiError:
        return ApiError(409, "INVALID_STATE_TRANSITION", f"Cannot {what} a run that is {run.status}.")

    def cancel(self, run_id: int, user_id: int) -> str:
        run = self._get(run_id)
        active = run_id in self.controls  # an executing run may also be NEEDS_CLARIFICATION (ask_user)

        def _cancel_idle(s: Any) -> int:
            if active:
                return 0
            res = s.execute(update(Run).where(Run.id == run_id, Run.status.in_(CANCELLABLE_IDLE))
                            .values(status="CANCELLED", finished_at=now_iso()))
            if res.rowcount:
                audit.record(s, action="RUN_CANCEL_REQUESTED", entity_type="run", entity_id=run_id,
                             actor_type="USER", actor_user_id=user_id, run_id=run_id, detail={"was": run.status})
            return int(res.rowcount)

        if self.db.run(_cancel_idle):
            self.loop.finish_run(run_id, "CANCELLED", message="Cancelled before it started executing.")
            self.write_reports(run_id)
            return "CANCELLED"
        control = self.controls.get(run_id)
        run = self._get(run_id)
        if control is None or run.is_terminal:
            raise self._invalid(run, "cancel")
        self.db.run(lambda s: audit.record(s, action="RUN_CANCEL_REQUESTED", entity_type="run", entity_id=run_id,
                                           actor_type="USER", actor_user_id=user_id, run_id=run_id,
                                           detail={"was": run.status}))
        control.request_cancel()
        asyncio.get_running_loop().call_later(self.force_cancel_after, self._force_cancel, run_id)
        return "CANCELLING"

    def _force_cancel(self, run_id: int) -> None:
        inner = self._inner
        if self.active_run_id == run_id and inner is not None and not inner.done():
            log.info("run did not stop at a checkpoint in time; cancelling its task", extra={"run_id": run_id})
            self._forced.add(run_id)
            inner.cancel()

    def pause(self, run_id: int, user_id: int) -> str:
        run = self._get(run_id)
        control = self.controls.get(run_id)
        if control is None or run.status not in ("PLANNING", "RUNNING", "AWAITING_APPROVAL"):
            raise self._invalid(run, "pause")
        control.request_pause()
        self.db.run(lambda s: audit.record(s, action="RUN_PAUSE_REQUESTED", entity_type="run", entity_id=run_id,
                                           actor_type="USER", actor_user_id=user_id, run_id=run_id))
        return "PAUSING" if run.status != "PAUSED" else "PAUSED"

    def resume(self, run_id: int, user_id: int) -> str:
        run = self._get(run_id)
        control = self.controls.get(run_id)
        if control is None or not (run.status == "PAUSED" or control.pause_requested):
            raise self._invalid(run, "resume")
        control.request_resume()
        self.db.run(lambda s: audit.record(s, action="RUN_RESUMED", entity_type="run", entity_id=run_id,
                                           actor_type="USER", actor_user_id=user_id, run_id=run_id))
        return "RUNNING"

    def approve_plan(self, run_id: int, user_id: int, steps: list[dict[str, Any]] | None = None) -> None:
        run = self._get(run_id)
        control = self.controls.get(run_id)
        if control is None or run.status != "AWAITING_PLAN_APPROVAL":
            raise self._invalid(run, "approve the plan of")
        if control.plan_decided.is_set():  # decided, but the loop has not woken up yet: first decision wins
            raise ApiError(409, "INVALID_STATE_TRANSITION", "The plan has already been decided.")
        if steps is not None:
            if not 1 <= len(steps) <= MAX_USER_STEPS:
                raise ApiError(400, "VALIDATION_ERROR", f"A plan needs 1-{MAX_USER_STEPS} steps.")
            result = planner.PlanResult(kind="plan", understanding="Edited by the user.", steps=[
                planner.StepSpec(description=st["description"], success_criteria=st["success_criteria"])
                for st in steps])
            self.db.run(lambda s: s.execute(update(PlanStep).where(PlanStep.run_id == run_id,
                                                                   PlanStep.status == "PENDING")
                                            .values(status="SUPERSEDED")))
            self.loop.store_plan(run_id, result, "USER_EDIT", f"Edited by user {user_id}")
        self.db.run(lambda s: audit.record(s, action="PLAN_APPROVED", entity_type="run", entity_id=run_id,
                                           actor_type="USER", actor_user_id=user_id, run_id=run_id,
                                           detail={"edited": steps is not None}))
        control.plan_approved = True
        control.plan_decided.set()

    def reject_plan(self, run_id: int, user_id: int) -> None:
        run = self._get(run_id)
        control = self.controls.get(run_id)
        if control is None or run.status != "AWAITING_PLAN_APPROVAL":
            raise self._invalid(run, "reject the plan of")
        if control.plan_decided.is_set():  # decided, but the loop has not woken up yet: first decision wins
            raise ApiError(409, "INVALID_STATE_TRANSITION", "The plan has already been decided.")
        self.db.run(lambda s: audit.record(s, action="PLAN_REJECTED", entity_type="run", entity_id=run_id,
                                           actor_type="USER", actor_user_id=user_id, run_id=run_id))
        control.plan_approved = False
        control.plan_decided.set()

    def answer_clarification(self, run_id: int, user_id: int, answer: str) -> str:
        """Returns the run's status afterwards: RUNNING (live ask_user answer) or QUEUED (re-planned)."""
        run = self._get(run_id)
        if run.status != "NEEDS_CLARIFICATION":
            raise self._invalid(run, "answer a clarification for")
        question = run.failure_message or "(question)"
        control = self.controls.get(run_id)
        if control is not None and control.awaiting_answer:
            # Asked during execution (ask_user): the live run continues with the answer.
            if control.answer_ready.is_set():  # answered, but the loop has not woken up yet
                raise ApiError(409, "INVALID_STATE_TRANSITION", "This question has already been answered.")
            self.db.run(lambda s: audit.record(s, action="CLARIFICATION_ANSWERED", entity_type="run",
                                               entity_id=run_id, actor_type="USER", actor_user_id=user_id,
                                               run_id=run_id, detail={"question": question, "answer": answer,
                                                                      "during_run": True}))
            control.deliver_answer(answer.strip())
            return "RUNNING"
        addition = f"\n\nClarification - Q: {question} A: {answer.strip()}"
        instruction = run.instruction + addition
        if len(instruction) > MAX_INSTRUCTION:
            raise ApiError(400, "VALIDATION_ERROR", "The instruction plus the answer would exceed "
                                                    f"{MAX_INSTRUCTION} characters; start a new run instead.")

        def _requeue(s: Any) -> int:
            res = s.execute(update(Run).where(Run.id == run_id, Run.status == "NEEDS_CLARIFICATION")
                            .values(status="QUEUED", instruction=instruction, failure_message=None))
            if res.rowcount:
                audit.record(s, action="CLARIFICATION_ANSWERED", entity_type="run", entity_id=run_id,
                             actor_type="USER", actor_user_id=user_id, run_id=run_id,
                             detail={"question": question, "answer": answer})
            return int(res.rowcount)

        if not self.db.run(_requeue):
            raise self._invalid(self._get(run_id), "answer a clarification for")
        self.events.publish(run_id, "run.status", {"status": "QUEUED", "clarification_answered": True})
        self.notify()
        return "QUEUED"

    def rerun(self, run_id: int, user_id: int, model_name: str) -> Run:
        def _r(s: Any) -> Run:
            old = s.get(Run, run_id)
            if old is None:
                raise ApiError(404, "NOT_FOUND", "Run not found.")
            if not old.is_terminal:
                raise ApiError(409, "INVALID_STATE_TRANSITION", "Only a finished run can be run again.")
            cred = s.get(Credential, old.credential_id) if old.credential_id else None
            return create_run(s, user_id=user_id, instruction=old.instruction.split("\n\nClarification - ")[0],
                              model_name=model_name, start_url=old.start_url,
                              credential_name=cred.name if cred else None, review_plan=bool(old.review_plan),
                              headless=bool(old.headless), parent_run_id=old.id)
        run = self.db.run(_r)
        self.notify()
        return run

    def queue_position(self, run: Run) -> int:
        if run.status != "QUEUED":
            return 0
        return int(self.db.run(lambda s: s.scalar(select(func.count(Run.id)).where(
            Run.status == "QUEUED", Run.id < run.id))) or 0)
