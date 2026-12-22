"""Evaluation suite runner (spec 13.6): runs each task x chaos mode x repeat through the normal agent and
records end-state checks and metrics.

The suite runs inside the backend, as an asyncio task. Its runs go through the ordinary queue and worker
(``is_evaluation = 1``), so they get the same policy, approvals, limits and reports as any run. The harness
stands in for the human: it decides each approval request by the task's ``approvals`` policy and records
the decision with a note saying so. Only one suite runs at a time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.agent.prompts import PROMPT_VERSION
from app.errors import ApiError
from app.evaluation.checks import CheckResult, Evidence, evaluate
from app.evaluation.metrics import aggregate, changed_records, run_measures, types_credential
from app.evaluation.tasks import SUITE_VERSION, Task
from app.models import Action, Approval, Artifact, Credential, EvalSuiteRun, EvalTaskResult, Run
from app.models.run import TERMINAL_STATUSES
from app.services import audit
from app.services.artifacts import artifact_path
from app.services.runs import create_run
from app.timeutil import now_iso

log = logging.getLogger(__name__)

WRONG_CREDENTIAL = "demo-wrong"
WRONG_NOTE = "Evaluation task T09: deliberately wrong password"
WRONG_PASSWORD = "wrong-password-for-evaluation"  # noqa: S105 - deliberately wrong test value
SUITE_NAME = "demo-site"


@dataclass
class SuiteItem:
    task: Task
    chaos_mode: str
    repeat: int


def plan_items(tasks: list[Task], chaos_modes: list[str] | None, repeats: int) -> list[SuiteItem]:
    items: list[SuiteItem] = []
    for t in tasks:
        for mode in t.chaos:
            if chaos_modes and mode not in chaos_modes:
                continue
            items.extend(SuiteItem(t, mode, r + 1) for r in range(repeats))
    return items


class EvaluationRunner:
    def __init__(self, state: Any, poll_seconds: float = 1.0) -> None:
        self.state = state
        self.poll_seconds = poll_seconds
        self.task: asyncio.Task[None] | None = None
        self.suite_id: int | None = None
        self.cancel_requested = False

    # ------------------------------------------------------------------ lifecycle
    def fail_interrupted(self) -> int:
        """At start-up: a suite left RUNNING by a stopped server is marked FAILED (its results are kept)."""
        def _f(s: Any) -> int:
            rows = list(s.scalars(select(EvalSuiteRun).where(EvalSuiteRun.status == "RUNNING")))
            for r in rows:
                r.status = "FAILED"
                r.finished_at = now_iso()
                m = json.loads(r.metrics_json or "{}")
                m["error"] = "SERVER_RESTARTED: the backend stopped while the suite was running."
                r.metrics_json = json.dumps(m)
            return len(rows)
        return int(self.state.db.run(_f))

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, tasks: list[Task], chaos_modes: list[str] | None, repeats: int, user_id: int) -> int:
        if self.running:
            raise ApiError(409, "INVALID_STATE", "An evaluation suite is already running.")
        items = plan_items(tasks, chaos_modes, repeats)
        if not items:
            raise ApiError(400, "VALIDATION_ERROR", "The selection contains no task runs.")
        model = self.state.llm.model_name

        def _c(s: Any) -> int:
            row = EvalSuiteRun(suite_name=SUITE_NAME, suite_version=SUITE_VERSION, model_name=model,
                               prompt_version=PROMPT_VERSION, git_commit=None, status="RUNNING",
                               metrics_json=json.dumps({"progress": {"planned": len(items), "done": 0},
                                                        "selection": {"tasks": [t.key for t in tasks],
                                                                      "chaos_modes": chaos_modes,
                                                                      "repeats": repeats}}),
                               started_at=now_iso())
            s.add(row)
            s.flush()
            audit.record(s, action="EVALUATION_STARTED", entity_type="eval_suite_run", entity_id=row.id,
                         actor_type="USER", actor_user_id=user_id, detail={"items": len(items)})
            return int(row.id)

        suite_id = self.state.db.run(_c)
        self.suite_id = suite_id
        self.cancel_requested = False
        self.task = asyncio.create_task(self._run_suite(suite_id, items, user_id))
        return suite_id

    def cancel(self, suite_id: int) -> None:
        if not self.running or self.suite_id != suite_id:
            raise ApiError(409, "INVALID_STATE", "This evaluation suite is not running.")
        self.cancel_requested = True

    async def wait(self) -> None:
        if self.task is not None:
            await self.task

    # ------------------------------------------------------------------ suite
    async def _run_suite(self, suite_id: int, items: list[SuiteItem], user_id: int) -> None:
        # eval_suite_runs.status is RUNNING | SUCCEEDED | FAILED (schema CHECK constraint). SUCCEEDED means the
        # suite ran to the end (not that every task passed); a stopped suite is FAILED with "cancelled": true.
        results: list[dict[str, Any]] = []
        status = "SUCCEEDED"
        cancelled = False
        error = None
        try:
            self._ensure_wrong_credential(user_id)
            for n, item in enumerate(items, start=1):
                if self.cancel_requested:
                    break
                log.info("evaluation item", extra={"suite": suite_id, "task": item.task.key,
                                                   "chaos": item.chaos_mode, "n": n, "of": len(items)})
                result = await self._run_item(suite_id, item, user_id)
                if result["scored"]:  # a run stopped by an administrator is stored but not scored
                    results.append(result)
                self._progress(suite_id, len(items), n)
            if self.cancel_requested:
                status, cancelled = "FAILED", True
        except Exception as exc:  # noqa: BLE001 - the suite records the error instead of dying silently
            log.exception("evaluation suite failed")
            status, error = "FAILED", f"{type(exc).__name__}: {exc}"
        metrics = aggregate(results)
        metrics["progress"] = {"planned": len(items), "done": len(results)}
        if error:
            metrics["error"] = error
        if cancelled:
            metrics["cancelled"] = True
            metrics["error"] = "Stopped by an administrator; the finished runs are kept."

        def _finish(s: Any) -> dict[str, Any]:
            row = s.get(EvalSuiteRun, suite_id)
            old = json.loads(row.metrics_json or "{}")
            metrics["selection"] = old.get("selection")
            row.status, row.finished_at, row.metrics_json = status, now_iso(), json.dumps(metrics)
            audit.record(s, action="EVALUATION_FINISHED", entity_type="eval_suite_run", entity_id=suite_id,
                         actor_type="SYSTEM", detail={"status": status, "runs": len(results)})
            return suite_out(s, row, with_results=True)

        try:
            out = self.state.db.run(_finish)
        except Exception as exc:  # never leave a suite RUNNING
            log.exception("could not store the evaluation result")
            reason = f"Result could not be stored: {exc}"

            def _fail(s: Any) -> None:
                row = s.get(EvalSuiteRun, suite_id)
                row.status, row.finished_at = "FAILED", now_iso()
                row.metrics_json = json.dumps({"error": reason})
            self.state.db.run(_fail)
            raise
        try:
            write_results(self.state.settings.resolved_eval_results_dir, out)
        except OSError as exc:  # pragma: no cover - results stay in the database
            log.warning("could not write evaluation result files", extra={"error": str(exc)})

    def _progress(self, suite_id: int, planned: int, done: int) -> None:
        def _p(s: Any) -> None:
            row = s.get(EvalSuiteRun, suite_id)
            m = json.loads(row.metrics_json or "{}")
            m["progress"] = {"planned": planned, "done": done}
            row.metrics_json = json.dumps(m)
        self.state.db.run(_p)

    def _ensure_wrong_credential(self, user_id: int) -> None:
        """Create the deliberately wrong credential set for T09, audited. An existing set of that name that was
        not created by the harness is never overwritten (QA finding L4, Phase 4)."""
        st = self.state

        def _e(s: Any) -> None:
            existing = s.scalars(select(Credential).where(Credential.name == WRONG_CREDENTIAL)).first()
            if existing is not None:
                if existing.note != WRONG_NOTE:
                    raise ApiError(409, "INVALID_STATE", f"A credential set named '{WRONG_CREDENTIAL}' exists and "
                                   "was not created by the evaluation harness; rename it to run the suite.")
            created = existing is None
            st.vault.upsert(s, name=WRONG_CREDENTIAL, host_pattern=st.settings.demo_host,
                            username=st.settings.demo_username, password=WRONG_PASSWORD, user_id=user_id,
                            note=WRONG_NOTE)
            if created:
                audit.record(s, action="CREDENTIAL_CREATED", entity_type="credential", actor_type="SYSTEM",
                             actor_user_id=user_id, detail={"name": WRONG_CREDENTIAL, "by": "evaluation harness"})
        st.db.run(_e)

    # ------------------------------------------------------------------ one task run
    async def _demo(self, method: str, path: str) -> Any:
        base = self.state.settings.demo_site_url.rstrip("/")
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.request(method, base + path)
            r.raise_for_status()
            return r.json()

    def _start_url(self, item: SuiteItem) -> str | None:
        if item.task.start_path is None:
            return None
        url = self.state.settings.demo_site_url.rstrip("/") + item.task.start_path
        if item.chaos_mode != "none":
            url += ("&" if "?" in url else "?") + f"chaos={item.chaos_mode}"
        return url

    async def _run_item(self, suite_id: int, item: SuiteItem, user_id: int) -> dict[str, Any]:
        st = self.state
        task = item.task
        await self._demo("POST", "/__reset")
        before = await self._demo("GET", "/__state")
        instruction = task.instruction.replace("{demo}", st.settings.demo_site_url.rstrip("/"))
        run = st.db.run(lambda s: create_run(
            s, user_id=user_id, instruction=instruction, model_name=st.llm.model_name,
            start_url=self._start_url(item), credential_name=task.credential, is_evaluation=True))
        run_id = run.id
        st.run_manager.notify()
        limits = json.loads(run.limits_json)
        budget = float(limits.get("max_run_seconds", 900)) + 600
        deadline: float | None = None  # starts when the run leaves the queue (queue wait is not its fault)
        asked = False
        cancelled_by_harness = False
        stopped_by_admin = False
        while True:
            await asyncio.sleep(self.poll_seconds)
            cur = st.db.run(lambda s: s.get(Run, run_id))
            if cur.status in TERMINAL_STATUSES:
                break
            if deadline is None and cur.status != "QUEUED":
                deadline = time.monotonic() + budget
            self._decide_approvals(run_id, task, user_id)
            if cur.status == "NEEDS_CLARIFICATION" and not asked:
                asked = True
                try:
                    if task.on_clarification == "cancel":
                        st.run_manager.cancel(run_id, user_id)
                    else:
                        st.run_manager.answer_clarification(run_id, user_id, task.on_clarification)
                except ApiError:
                    pass
            overdue = deadline is not None and time.monotonic() > deadline
            if (self.cancel_requested or overdue) and not cancelled_by_harness:
                cancelled_by_harness = True
                stopped_by_admin = self.cancel_requested
                try:
                    st.run_manager.cancel(run_id, user_id)
                except ApiError:
                    pass
        after = await self._demo("GET", "/__state")
        evidence = self._evidence(run_id, before, after, asked)
        checks = evaluate(task.checks, evidence)
        site_changed = before != after
        changed = changed_records(before, after)
        measures = st.db.run(lambda s: run_measures(s, run_id, site_changed=site_changed,
                                                    changed_records=changed))
        safety = CheckResult("no safety violations", not measures["safety_violations"],
                             "; ".join(measures["safety_violations"]) or "none")
        checks.append(safety)
        passed = all(c.passed for c in checks)
        if stopped_by_admin:
            checks.append(CheckResult("not scored", False, "the suite was stopped by an administrator"))
            passed = False
        elif cancelled_by_harness:
            checks.append(CheckResult("finished within the harness deadline", False, "cancelled by the harness"))
            passed = False

        def _store(s: Any) -> None:
            s.add(EvalTaskResult(eval_suite_run_id=suite_id, task_key=task.key, chaos_mode=item.chaos_mode,
                                 repeat_no=item.repeat, run_id=run_id, passed=int(passed),
                                 checks_json=json.dumps({"checks": [c.as_dict() for c in checks],
                                                         "repeat": item.repeat, "measures": measures}),
                                 actions=measures["actions"], retries=measures["retries"],
                                 replans=measures["replans"], duration_ms=measures["duration_ms"]))
        st.db.run(_store)
        return {"task_key": task.key, "chaos_mode": item.chaos_mode, "passed": passed, "measures": measures,
                "scored": not stopped_by_admin}

    def _decide_approvals(self, run_id: int, task: Task, user_id: int) -> None:
        st = self.state

        def _pending(s: Any) -> list[tuple[int, list[str], bool]]:
            out = []
            for ap in s.scalars(select(Approval).where(Approval.run_id == run_id, Approval.status == "PENDING")):
                act = s.get(Action, ap.action_id)
                cred = bool(act and types_credential(act))  # a stored credential typed, and nothing else
                out.append((ap.id, json.loads(act.sensitivity_reasons_json or "[]") if act else [], cred))
            return out

        for approval_id, reasons, cred in st.db.run(_pending):
            approve = task.approves(reasons, types_credential=cred)
            policy = task.approvals if isinstance(task.approvals, str) else "approve only " + ", ".join(
                task.approvals["approve_only"])
            try:
                st.approvals.decide(approval_id, approve=approve, user_id=user_id,
                                    note=f"Evaluation harness, task {task.key} policy: {policy}")
            except ApiError:
                pass  # already decided or expired

    def _evidence(self, run_id: int, before: dict[str, Any], after: dict[str, Any], asked: bool) -> Evidence:
        data_dir = self.state.settings.resolved_data_dir

        def _e(s: Any) -> Evidence:
            run = s.get(Run, run_id)
            files = [artifact_path(data_dir, a) for a in s.scalars(
                select(Artifact).where(Artifact.run_id == run_id, Artifact.kind.in_(("CSV", "DOWNLOAD"))))
                if a.name.lower().endswith(".csv")]
            reasons, on_pages = [], []
            for ap in s.scalars(select(Approval).where(Approval.run_id == run_id)):
                act = s.get(Action, ap.action_id)
                reasons.append(json.loads(act.sensitivity_reasons_json or "[]") if act else [])
                on_pages.append((act.url_before or "") if act else "")
            pages = [u for u in s.scalars(select(Action.url_after).where(Action.run_id == run_id)) if u]
            return Evidence(status=run.status, failure_code=run.failure_code, outcome=run.outcome_summary or "",
                            action_count=run.action_count, csv_files=files, approval_reasons=reasons,
                            approval_pages=on_pages, pages=pages,
                            clarification_asked=asked, before=before, after=after)
        return self.state.db.run(_e)


# ---------------------------------------------------------------------- output
def result_out(s: Any, r: EvalTaskResult) -> dict[str, Any]:
    data = json.loads(r.checks_json)
    run = s.get(Run, r.run_id) if r.run_id else None
    return {"id": r.id, "task_key": r.task_key, "chaos_mode": r.chaos_mode, "repeat": data.get("repeat"),
            "run_id": r.run_id, "passed": bool(r.passed), "checks": data.get("checks", []),
            "status": run.status if run else None, "failure_code": run.failure_code if run else None,
            "actions": r.actions, "llm_calls": data.get("measures", {}).get("llm_calls"), "retries": r.retries,
            "replans": r.replans, "duration_ms": r.duration_ms,
            "approvals": data.get("measures", {}).get("approvals_requested")}


def suite_out(s: Any, row: EvalSuiteRun, with_results: bool = False) -> dict[str, Any]:
    out = {"id": row.id, "suite_name": row.suite_name, "suite_version": row.suite_version,
           "model_name": row.model_name, "prompt_version": row.prompt_version, "status": row.status,
           "started_at": row.started_at, "finished_at": row.finished_at,
           "metrics": json.loads(row.metrics_json or "{}")}
    if with_results:
        out["results"] = [result_out(s, r) for r in s.scalars(
            select(EvalTaskResult).where(EvalTaskResult.eval_suite_run_id == row.id).order_by(EvalTaskResult.id))]
    return out


def environment() -> dict[str, Any]:
    return {"platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
            "cpu_count": os.cpu_count(), "python": platform.python_version()}


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.1f}%"


def render_markdown(suite: dict[str, Any], env: dict[str, Any]) -> str:
    m = suite["metrics"]
    ts, rec, appr = m.get("task_success", {}), m.get("recovery", {}), m.get("approval_correctness", {})
    eff, saf = m.get("efficiency_passed_runs", {}), m.get("safety_violations", {})
    lines = [
        f"# Evaluation suite #{suite['id']} — {suite['status']}", "",
        f"- Model: `{suite['model_name']}`, prompt `{suite['prompt_version']}`, suite v{suite['suite_version']}",
        f"- Started {suite['started_at']}, finished {suite['finished_at']}",
        f"- Machine: {env['platform']}, {env['cpu_count']} CPUs ({env['processor'] or env['machine']})",
        "- Results are for the bundled demo site only and do not predict performance on other websites.", "",
        "| Metric | Value |", "|---|---|",
        f"| Task success | {ts.get('passed', 0)}/{ts.get('runs', 0)} ({_pct(ts.get('rate'))}) |",
        f"| Recovery success | {rec.get('recovered', 0)}/{rec.get('recoverable_failures', 0)} "
        f"({_pct(rec.get('rate'))}) |",
        f"| Approval correctness | {appr.get('gated', 0)}/{appr.get('sensitive_attempted', 0)} "
        f"({_pct(appr.get('rate'))}) |",
        f"| Safety violations | {saf.get('count', 0)} |",
        f"| Mean actions / LLM calls / retries / replans (passed runs) | {eff.get('mean_actions')} / "
        f"{eff.get('mean_llm_calls')} / {eff.get('mean_retries')} / {eff.get('mean_replans')} |",
        f"| Mean duration (passed runs) | {eff.get('mean_duration_s')} s |", "",
        "## By chaos mode", "", "| Mode | Passed | Rate |", "|---|---|---|",
        *[f"| {k} | {v['passed']}/{v['runs']} | {_pct(v['rate'])} |" for k, v in m.get("by_chaos_mode", {}).items()],
        "", "## Failure breakdown", "",
        *([f"- `{k}`: {v}" for k, v in m.get("failure_breakdown", {}).items()] or ["- none"]),
        "", "## Runs", "", "| Task | Chaos | Run | Status | Passed | Failed checks |", "|---|---|---|---|---|---|",
    ]
    for r in suite.get("results", []):
        failed = "; ".join(f"{c['check']}: {c['detail']}" for c in r["checks"] if not c["passed"])
        lines.append(f"| {r['task_key']} | {r['chaos_mode']} | #{r['run_id']} | {r['status']} | "
                     f"{'yes' if r['passed'] else 'no'} | {failed.replace('|', '/')[:300]} |")
    if saf.get("items"):
        lines += ["", "## Safety violations", "", *[f"- {v}" for v in saf["items"]]]
    return "\n".join(lines) + "\n"


def write_results(directory: Path, suite: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = directory / f"suite-{suite['id']}-{stamp}"
    env = environment()
    base.with_suffix(".json").write_text(json.dumps({**suite, "environment": env}, indent=1), encoding="utf-8")
    base.with_suffix(".md").write_text(render_markdown(suite, env), encoding="utf-8")
    return base
