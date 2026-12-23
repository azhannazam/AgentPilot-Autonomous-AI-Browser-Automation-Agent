"""The agent loop (spec 4.3, 9.1, 9.5): execute_run -> execute_step -> act_once.

PLAN -> (per step) OBSERVE -> DECIDE -> VALIDATE -> POLICY -> APPROVE? -> EXECUTE -> VERIFY
-> RECOVER (L1 retry, L2 re-observe, L3 alternative, L4 replan) -> REPORT.

The model only proposes; every gate after DECIDE is deterministic code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from playwright.async_api import Page
from sqlalchemy import select, update

from app.agent import actor, goals, hints, planner, policy, recovery, runner, validator, verifier
from app.agent.approvals import ApprovalGate, ApprovalNotGranted
from app.agent.browser import (
    BrowserSession,
    bounded,
    host_of,
    is_reserved_path,
    leave_error_page,
    new_isolated_session,
)
from app.agent.context import RunContext, RunControl
from app.agent.describe import describe_action
from app.agent.llm.gateway import LLMGateway
from app.agent.observer import Observation, observe
from app.agent.prompts import PROMPT_VERSION
from app.agent.runner import CredentialResolver
from app.agent.secrets import find_placeholders
from app.agent.summary import compute_facts
from app.agent.tools import get_tool, tool_catalogue
from app.agent.tools.base import Check, ToolContext, ToolResult
from app.agent.tools.data import _TABLE_JS
from app.db import Database, must_get
from app.errors import AgentError, FatalAgentError, LimitReached, RunCancelled, ToolError
from app.logging_config import action_seq_var, run_id_var, step_no_var
from app.models import Action, AllowedDomain, Credential, Plan, PlanStep, Run
from app.redaction import contains, redact
from app.services import audit
from app.services import settings as settings_service
from app.services.events import EventBus
from app.services.vault import Vault
from app.timeutil import now_iso

log = logging.getLogger(__name__)

CLOSE_BUTTON_RE = re.compile(r"^(close|dismiss|×|x|no thanks|not now|got it|skip)$", re.IGNORECASE)
MAX_CONSECUTIVE_INVALID = 3


# All text and field values of a frame except password fields (those are masked), including open shadow roots.
_VISIBLE_TEXT_JS = """() => {
  const out = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.tagName === 'INPUT' ? el.type !== 'password' : ['TEXTAREA', 'SELECT'].includes(el.tagName))
        out.push(String(el.value), String(el.placeholder || ''));
      if (el.shadowRoot) { out.push(el.shadowRoot.textContent || ''); walk(el.shadowRoot); }
    }
  };
  walk(document);
  out.push(document.documentElement ? document.documentElement.textContent || '' : '');
  return out.join('\\n');
}"""


STUCK_GRACE_S = 60.0  # one slow model or page answer may still end normally after the limit


class StepFailed(AgentError):
    """The current step cannot be completed at L1-L3; escalate to L4 (replan)."""

    def __init__(self, error_type: str, message: str, history: list[dict[str, Any]]) -> None:
        super().__init__(message, error_type)
        self.error_type = error_type
        self.history = history


SessionFactory = Callable[..., Awaitable[BrowserSession]]
FinishedHook = Callable[[int], Awaitable[None] | None]


@dataclass
class AgentDeps:
    db: Database
    gateway: LLMGateway
    events: EventBus
    approvals: ApprovalGate
    vault: Vault
    data_dir: Path
    demo_host: str
    session_factory: SessionFactory = new_isolated_session
    on_finished: list[FinishedHook] = field(default_factory=list)
    check_llm_health: bool = True


# Failures that a refused sign-in explains better (D55). Limits and safety stops keep their own code.
_AUTH_MASKED = frozenset({"LOOP_DETECTED", "MAX_REPLANS", "AGENT_GAVE_UP", "LLM_INVALID_OUTPUT", "GOAL_NOT_MET"})


@dataclass
class ActOutcome:
    status: str
    action_id: int
    call: validator.NormalisedCall
    attempt: int = 1
    error_type: str | None = None
    error_message: str | None = None
    result: ToolResult | None = None
    loop_detected: bool = False
    target: dict[str, Any] | None = None
    in_login_form: bool = False  # the element belongs to a sign-in form
    repeats: int = 0  # how often the model has now done this in the same page state
    after: Observation | None = None  # the page after the action


def _form_submitted(call: validator.NormalisedCall, obs: Observation) -> dict[str, Any] | None:
    """The form this action submits, if any."""
    el = obs.element(str(call.args.get("element_id"))) if call.args.get("element_id") else None
    form: dict[str, Any] | None = None
    if call.tool == "click" and el and el.get("_submit"):
        form = el.get("_form")
    elif call.tool == "type_text" and call.args.get("press_enter") and el:
        form = el.get("_form")
    elif call.tool == "press_key" and call.args.get("key") == "Enter" and obs.focused:
        focused = obs.element(obs.focused)
        form = focused.get("_form") if focused else None
    return form


def _login_form_submitted(call: validator.NormalisedCall, obs: Observation) -> dict[str, Any] | None:
    """The sign-in form (one password + one username field, per the observer) this action submits, if any.

    A "confirm with your password" form is not a sign-in form: the test is stricter than "has a password field"."""
    form = _form_submitted(call, obs)
    return form if form and form.get("login") else None


# Actions that do not leave the page: the answer to a sign-in may still arrive while they run.
PASSIVE_TOOLS = frozenset({"wait_for", "scroll", "extract_text", "extract_table", "step_done", "ask_user", "save_csv",
                           "summarise_data", "handle_dialog"})
_SIGN_OUT = r"(?:log|sign)[\s_-]?(?:out|off)|end[\s_-]?session|session/(?:end|destroy)|switch[\s_-]?user"
SIGN_OUT_RE = re.compile(rf"(?<![a-z])(?:{_SIGN_OUT}|disconnect)(?![a-z])", re.IGNORECASE)
# Also /userLogout and /LogoutServlet, but not /catalog-offers or /design-outline.
SIGN_OUT_URL_RE = re.compile(rf"(?:(?<!/b)log|sign)(?:out(?!put)|off(?![a-z]{{2}}))|endsession|switchuser|"
                             rf"session/(?:end|destroy)|(?:(?<![a-z])|(?-i:(?=[A-Z])))(?:{_SIGN_OUT})(?!put)",
                             re.IGNORECASE)
PAGE_READ_S = 10.0
CHANGE_ANSWER_S = 10.0


def _signed_out(name: str, urls: list[str]) -> bool:
    """The control's name, or an address the action asked for, says "log out". A parameter that only holds a place to
    go next (?next=/logout) does not count. A wrong yes costs little: the next sign-in step is not skipped."""
    return SIGN_OUT_RE.search(name) is not None or any(
        SIGN_OUT_URL_RE.search(unquote(parts.path)) or any(
            SIGN_OUT_URL_RE.fullmatch(x) for pair in parse_qsl(parts.query, keep_blank_values=True) for x in pair)
        for parts in map(urlsplit, urls))


def _confirm_sign_in(ctx: RunContext, obs: Observation) -> None:
    """The site accepted the password (D38): a request that carried it was answered without an error, and the page
    that followed, not one the agent opened itself, shows no sign-in form and does not ask for a code."""
    if ctx.session is None or not verifier.page_shown(obs) or not verifier.past_sign_in(obs):
        return
    sent = [r for r in ctx.session.sent_writes[ctx.sign_in_from:] if r["password"]]
    if not sent or any(r["status"] is None or r["status"] >= 400 for r in sent) or \
            (ctx.session.page_status or 200) >= 400:
        return
    ctx.sign_in_from, ctx.signed_in = len(ctx.session.sent_writes), True
    ctx.sign_ins += 1


def _acted_on(call: validator.NormalisedCall, target: dict[str, Any] | None, obs: Observation) -> dict[str, Any] | None:
    """The element an action works on: its target, or the focused element for Enter."""
    if target is None and call.tool == "press_key" and call.args.get("key") == "Enter" and obs.focused:
        return obs.element(obs.focused)
    return target


def _target_identity(target: dict[str, Any] | None, obs: Observation) -> str | None:
    """What an element is, independent of its id: role, name, link and position among its look-alikes (D41)."""
    if target is None:
        return None

    def _same(e: dict[str, Any]) -> tuple[Any, ...]:
        return e.get("role"), e.get("name"), e.get("href")

    twins = [e.get("id") for e in obs.elements if _same(e) == _same(target)]
    return json.dumps([*_same(target), twins.index(target.get("id"))], ensure_ascii=False)


def _submits_login_form(call: validator.NormalisedCall, obs: Observation) -> bool:
    return _login_form_submitted(call, obs) is not None


def _login_submit_exempt(ctx: RunContext, call: validator.NormalisedCall, obs: Observation) -> bool:
    """May this sign-in submit send data without its own approval? Only for the form, on the page, that a person
    approved credential entry into (D36, QA H2 fourth check): page wording alone can be made to look like a
    sign-in."""
    return policy.is_approved_login_form(_login_form_submitted(call, obs), ctx.approved_login_form)


class AgentLoop:
    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps
        self.db = deps.db

    # ================================================================== run lifecycle
    async def execute_run(self, run_id: int, control: RunControl | None = None) -> str:
        """Execute one run to a terminal (or parked) state. Never raises. Returns final status."""
        control = control or RunControl()
        run_id_var.set(run_id)
        ctx: RunContext | None = None
        final_status = "FAILED"
        try:
            ctx = self._build_context(run_id)
            ctx._control = control  # type: ignore[attr-defined]
            self._set_status(run_id, "PLANNING", started=True)
            await self._check_prerequisites()
            self._checkpoint_cancel(control)
            plan = await self._create_initial_plan(ctx)
            if plan is None:
                return "NEEDS_CLARIFICATION"
            self._checkpoint_cancel(control)
            if self._run(run_id).review_plan:
                await self._wait_for_plan_approval(ctx, control)
            ctx.session = await self.deps.session_factory(
                run_dir=ctx.dir, headless=ctx.headless,
                is_host_allowed=lambda h, p=ctx.allowed_patterns: policy.is_host_allowed(h, p),
                action_timeout_ms=int(ctx.limits["action_timeout_ms"]),
                navigation_timeout_ms=int(ctx.limits["navigation_timeout_ms"]),
                record_trace=bool(ctx.settings.get("record_trace")))
            self._set_status(run_id, "RUNNING")
            await self._within_time(ctx, self._execute_plan(ctx, control))
            summary = self._outcome_summary(ctx)
            self._finish(run_id, "SUCCEEDED", outcome_summary=summary)
            final_status = "SUCCEEDED"
        except RunCancelled:
            self._finish(run_id, "CANCELLED", outcome_summary=self._outcome_summary(ctx) if ctx else None)
            final_status = "CANCELLED"
        except FatalAgentError as exc:
            if ctx is not None and exc.code in _AUTH_MASKED and ctx.login_rejections and not ctx.sign_ins and \
                    verifier.asks_to_sign_in(ctx.instruction):
                # Whatever stopped the run, the sign-in the task asks for was refused and never accepted (spec 9.7).
                exc = FatalAgentError("The site rejected the sign-in. Check the stored credential (Settings - "
                                      "Credentials) and run the task again.", code="AUTH_FAILED")
            log.warning("run failed", extra={"code": exc.code, "error": exc.message})
            if isinstance(exc, LimitReached):
                self.deps.events.publish(run_id, "limit.reached", {"code": exc.code, "message": exc.message})
            self._finish(run_id, "FAILED", code=exc.code, message=exc.message,
                         outcome_summary=self._outcome_summary(ctx) if ctx else None)
        except AgentError as exc:  # a known agent failure that escaped its handler keeps its own code
            log.warning("run failed", extra={"code": exc.code, "error": str(exc)})
            self._finish(run_id, "FAILED", code=exc.code, message=str(exc)[:500],
                         outcome_summary=self._outcome_summary(ctx) if ctx else None)
        except ApprovalNotGranted as exc:  # BR-3 tripwire: must never happen in a correct pipeline
            log.error("BR-3 violation prevented", extra={"error": str(exc)})
            self._finish(run_id, "FAILED", code="APPROVAL_REQUIRED", message=str(exc))
        except Exception as exc:  # noqa: BLE001 - every run must end in a terminal status (BR-6)
            log.exception("unexpected error in run")
            self._finish(run_id, "FAILED", code="INTERNAL_ERROR", message=f"{type(exc).__name__}: {exc}"[:500])
        finally:
            if ctx is not None and ctx.session is not None:
                await self._close_session(ctx)
            if self._run(run_id).is_terminal:
                for hook in self.deps.on_finished:
                    try:
                        res = hook(run_id)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:  # noqa: BLE001
                        log.exception("on_finished hook failed")
        return final_status

    async def _within_time(self, ctx: RunContext, work: Coroutine[Any, Any, None]) -> None:
        """The time limit is checked between actions. This ends a run that is stuck inside one, whatever it waits for;
        time spent waiting for a person does not count."""
        task = asyncio.ensure_future(work)
        limit = float(ctx.limits["max_run_seconds"])
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not task.done() and ctx.clock.elapsed > limit + STUCK_GRACE_S:
                    raise LimitReached(f"Limit reached: max_run_seconds ({ctx.limits['max_run_seconds']}), while an "
                                       "action did not finish.", code="MAX_DURATION")
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=10)
        task.result()

    def _build_context(self, run_id: int) -> RunContext:
        def _load(s: Any) -> RunContext:
            run = s.get(Run, run_id)
            values = settings_service.get_all(s)
            limits = json.loads(run.limits_json)
            patterns = [d.host_pattern for d in s.scalars(select(AllowedDomain))]
            cred_names, cred_hosts = [], {}
            if run.credential_id:
                cred = s.get(Credential, run.credential_id)
                if cred is not None:
                    cred_names, cred_hosts = [cred.name], {cred.name: cred.host_pattern}
            return RunContext(deps=self.deps, run_id=run_id, instruction=run.instruction,
                              start_url=run.start_url, limits=limits, settings=values,
                              credential_names=cred_names, credential_hosts=cred_hosts,
                              allowed_patterns=patterns, headless=bool(run.headless))
        return self.db.run(_load)

    async def _check_prerequisites(self) -> None:
        if not self.deps.check_llm_health:
            return
        health = await self.deps.gateway.client.health()
        if health.get("ollama") not in ("ok", "scripted"):
            raise FatalAgentError(
                f"Ollama is not reachable ({health.get('error', 'unknown error')}). Start it with 'ollama serve' "
                "and use 'Run again'.", code="LLM_UNAVAILABLE")
        if not health.get("model_present"):
            m = self.deps.gateway.model_name
            raise FatalAgentError(f"Model '{m}' is not installed. Run: ollama pull {m}", code="MODEL_NOT_FOUND")

    # ================================================================== planning
    async def _create_initial_plan(self, ctx: RunContext) -> planner.PlanResult | None:
        inp = planner.PlannerInput(
            instruction=ctx.instruction, start_url=ctx.start_url, credential_names=ctx.credential_names,
            allowed_hosts=ctx.allowed_patterns, tools=tool_catalogue(), limits=ctx.limits)
        result = await planner.create_plan(self.deps.gateway, ctx.run_id, inp, ctx.allowed_patterns,
                                           max_calls=int(ctx.limits["max_llm_calls_per_run"]))
        if result.kind == "clarification":
            def _park(s: Any) -> None:
                run = s.get(Run, ctx.run_id)
                run.status = "NEEDS_CLARIFICATION"
                run.failure_message = result.question
                audit.record(s, action="RUN_NEEDS_CLARIFICATION", entity_type="run", entity_id=ctx.run_id,
                             actor_type="AGENT", run_id=ctx.run_id, detail={"question": result.question})
            self.db.run(_park)
            self.deps.events.publish(ctx.run_id, "run.status",
                                     {"status": "NEEDS_CLARIFICATION", "question": result.question})
            return None
        self._store_plan(ctx.run_id, result, "INITIAL", None)
        return result

    def _store_plan(self, run_id: int, result: planner.PlanResult, reason: str, detail: str | None) -> int:
        def _ins(s: Any) -> tuple[int, int, list[dict[str, Any]]]:
            s.execute(update(Plan).where(Plan.run_id == run_id).values(is_current=0))
            version = (s.scalar(select(Plan.version).where(Plan.run_id == run_id)
                                .order_by(Plan.version.desc()).limit(1)) or 0) + 1
            plan = Plan(run_id=run_id, version=version, reason=reason, reason_detail=detail, is_current=1,
                        created_at=now_iso())
            s.add(plan)
            s.flush()
            # Steps keep numbering after already-finished steps so step_no stays unique per run view.
            offset = 0
            if reason != "INITIAL":
                offset = s.scalar(select(PlanStep.step_no).where(PlanStep.run_id == run_id,
                                                                 PlanStep.status == "SUCCEEDED")
                                  .order_by(PlanStep.step_no.desc()).limit(1)) or 0
            steps = []
            for i, st in enumerate(result.steps, start=1):
                row = PlanStep(plan_id=plan.id, run_id=run_id, step_no=offset + i, description=st.description,
                               success_criteria=st.success_criteria,
                               expected_check_json=json.dumps(st.expected_check) if st.expected_check else None,
                               status="PENDING")
                s.add(row)
                steps.append({"step_no": offset + i, "description": st.description,
                              "success_criteria": st.success_criteria, "expected_check": st.expected_check})
            audit.record(s, action="PLAN_CREATED", entity_type="plan", entity_id=plan.id, actor_type="AGENT",
                         run_id=run_id, detail={"version": version, "reason": reason, "steps": len(steps)})
            return plan.id, version, steps

        plan_id, version, steps = self.db.run(_ins)
        self.deps.events.publish(run_id, "plan.created" if reason == "INITIAL" else "plan.replanned",
                                 {"version": version, "reason": reason, "reason_detail": detail,
                                  "understanding": result.understanding, "steps": steps})
        return plan_id

    async def _wait_for_plan_approval(self, ctx: RunContext, control: RunControl) -> None:
        self._set_status(ctx.run_id, "AWAITING_PLAN_APPROVAL")
        ctx.clock.pause()
        await control.plan_decided.wait()
        ctx.clock.resume()
        self._checkpoint_cancel(control)
        if not control.plan_approved:
            raise FatalAgentError("The plan was rejected by the user.", code="PLAN_REJECTED")

    # ================================================================== plan / step execution
    def _current_steps(self, run_id: int) -> list[PlanStep]:
        def _q(s: Any) -> list[PlanStep]:
            plan = s.scalars(select(Plan).where(Plan.run_id == run_id, Plan.is_current == 1)).first()
            return list(s.scalars(select(PlanStep).where(PlanStep.plan_id == plan.id).order_by(PlanStep.step_no)))
        return self.db.run(_q)

    async def _execute_plan(self, ctx: RunContext, control: RunControl) -> None:
        while True:
            pending = [st for st in self._current_steps(ctx.run_id) if st.status == "PENDING"]
            if not pending:
                if not await self._extend_plan(ctx):
                    return
                continue
            step = pending[0]
            try:
                await self._execute_step(ctx, control, step)
            except StepFailed as sf:
                await self._replan(ctx, step, sf)

    async def _extend_plan(self, ctx: RunContext) -> bool:
        """All steps are done. When a goal of the task surely was not reached, plan for it once; a run that still did
        not reach it has failed (D50). True: there are new steps."""
        for _ in range(int(CHANGE_ANSWER_S / 0.25)):  # a slow site may still answer
            if not ctx.changes or any(
                    r["status"] or r.get("failed") or r.get("aborted") for r in ctx.changes):
                break
            await asyncio.sleep(0.25)
        if ctx.login_rejections and not ctx.sign_ins and verifier.asks_to_sign_in(ctx.instruction):
            # The task asks to sign in, the site refused it, and no sign-in was accepted since (spec 9.7).
            raise FatalAgentError("The site rejected the sign-in. Check the stored credential (Settings - "
                                  "Credentials) and run the task again.", code="AUTH_FAILED")
        # Without an answer or an error the request may well have worked: in doubt nothing is missing.
        changed = any((r["status"] or 0) < 400 and not r.get("failed") for r in ctx.changes)
        fitting = self._fitting_summaries(ctx)
        answered = bool(fitting or ctx.answers)
        if goals.asks_how_many(ctx.instruction) and not fitting:  # "how many" asks a number (D58)
            answered = any(re.search(r"\d", text) for _, text in ctx.answers)
        # A page the task names by its address, on a site the run reached, must have been opened (D58: the judge
        # accepted "Read the shop notice" from the dashboard).
        visited = ctx.session.visited if ctx.session is not None else []
        unopened = [u for u in goals.named_pages(ctx.instruction) if host_of(u) in ctx.visited_hosts
                    and not any(goals.same_page(v, u) for v in visited)]
        goal = goals.missing(ctx.instruction, answered=answered,
                             # only a file of the rows the task asks counts (D57)
                             files=any(not self._misfit(ctx, f.get("data_ref")) for f in ctx.files),
                             changed=changed, summarised=bool(fitting) or not ctx.datasets, opened=not unopened)
        if goal is None:
            return False
        if goal == goals.ANSWER and goals.asks_summary(ctx.instruction) and ctx.datasets and not fitting:
            goal = goals.SUMMARY  # the answer a summary task asks is a summary of the data it read (D58)
        message = goals.MESSAGES[goal]
        if goal == goals.PAGE:
            message = f"The task names a page to read, but the run never opened it: {unopened[0]}."
        wrong = [(f["name"], why) for f in ctx.files for why in [self._misfit(ctx, f.get("data_ref"))] if why]
        if goal == goals.FILE and wrong:  # files were saved, but none holds what the task asks (D57)
            message = (f"The task asks for a file, but no file saved holds what it asks: {wrong[-1][0]}: "
                       f"{wrong[-1][1].split('. ')[0]}.")
        if goal in ctx.extensions:
            raise FatalAgentError(message, code="GOAL_NOT_MET")
        ctx.extensions.add(goal)
        one = {goals.ANSWER: ("Report the answer to the task.",
                              "The evidence states the information that the task asks for."),
               goals.SUMMARY: ("Generate a summary of the data the task asks for with summarise_data.",
                               "A summary of the rows the task asks for exists."),
               goals.PAGE: (f"Open {unopened[0]} and read it." if unopened else "",
                            "The page the task names is open and its text is read.")}.get(goal)
        if one:
            report = planner.PlanResult(kind="plan", understanding=message, steps=[planner.StepSpec(*one)])
            self._store_plan(ctx.run_id, report, "REPLAN", message)
            return True
        if self._run(ctx.run_id).replan_count >= int(ctx.limits["max_replans_per_run"]):
            raise FatalAgentError(message, code="GOAL_NOT_MET")
        last = max((s.step_no for s in self._current_steps(ctx.run_id)), default=0)
        await self._new_plan(ctx, {"step_no": last + 1, "description": "Finish the task", "success_criteria": message},
                             [{"error": "GOAL_NOT_MET", "message": message}], message)
        return True

    async def _replan(self, ctx: RunContext, step: PlanStep, sf: StepFailed) -> None:
        run = self._run(ctx.run_id)
        max_replans = int(ctx.limits["max_replans_per_run"])
        self._mark_step(step.id, "FAILED", f"{sf.error_type}: {sf.message}"[:500])
        if run.replan_count >= max_replans:
            raise FatalAgentError(f"Step {step.step_no} failed ({sf.error_type}) and the replan limit "
                                  f"({max_replans}) was reached.", code="MAX_REPLANS")
        self.deps.events.publish(ctx.run_id, "recovery.started", {
            "level": "L4_REPLAN", "step_no": step.step_no, "error_type": sf.error_type, "message": sf.message})
        await self._new_plan(ctx, {"step_no": step.step_no, "description": step.description,
                                   "success_criteria": step.success_criteria}, sf.history,
                             f"Step {step.step_no} failed: {sf.error_type}")

    async def _new_plan(self, ctx: RunContext, failing_step: dict[str, Any], history: list[dict[str, Any]],
                        why: str) -> None:
        assert ctx.session is not None
        obs = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
        steps = self._current_steps(ctx.run_id)
        completed = [{"step_no": s.step_no, "description": s.description, "result": s.result_note}
                     for s in steps if s.status == "SUCCEEDED"]
        result = await planner.replan(
            self.deps.gateway, ctx.run_id, instruction=ctx.instruction, completed=completed,
            failing_step=failing_step, error_history=history, observation=obs.to_prompt_dict(),
            allowed_patterns=ctx.allowed_patterns,
            max_calls=int(ctx.limits["max_llm_calls_per_run"]))
        if result.kind == "clarification":
            raise FatalAgentError(f"Replanning concluded the task cannot be completed: {result.question}",
                                  code="REPLAN_GAVE_UP")

        def _supersede(s: Any) -> None:
            s.execute(update(PlanStep).where(PlanStep.run_id == ctx.run_id,
                                             PlanStep.status.in_(("PENDING", "RUNNING")))
                      .values(status="SUPERSEDED", finished_at=now_iso()))
            s.execute(update(Run).where(Run.id == ctx.run_id).values(replan_count=Run.replan_count + 1))
        self.db.run(_supersede)
        self._store_plan(ctx.run_id, result, "REPLAN", why)

    async def _execute_step(self, ctx: RunContext, control: RunControl, step: PlanStep) -> None:
        step_no_var.set(step.step_no)
        self._mark_step(step.id, "RUNNING")
        self.deps.events.publish(ctx.run_id, "step.started", {"step_no": step.step_no,
                                                              "description": step.description})
        ctx.evidence = verifier.StepEvidence(earlier_files=[str(f.get("name", "")) for f in ctx.files][-3:])
        rec = recovery.StepRecoveryState()
        loop_detector = getattr(ctx, "_loop_detector", None)
        if loop_detector is None:
            loop_detector = recovery.LoopDetector(int(ctx.limits["loop_repeat_threshold"]))
            ctx._loop_detector = loop_detector  # type: ignore[attr-defined]
        notes: list[str] = []
        consecutive_invalid = 0
        invalid_msgs: list[str] = []
        forced: dict[str, Any] | None = None
        max_retries = int(ctx.limits["max_retries_per_action"])
        max_alts = int(ctx.limits["max_alternatives_per_step"])
        auto_complete = bool(ctx.settings.get("auto_complete_steps", True))
        check_at_start = await self._expected_check(ctx, step) if auto_complete else None
        initially_met = bool(check_at_start and check_at_start.passed)
        sign_ins_before = ctx.sign_ins
        if auto_complete and ctx.session is not None and verifier.is_sign_in_step(step.description):
            obs0 = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
            _confirm_sign_in(ctx, obs0)
            done = verifier.login_already_done(step.description, ctx.signed_in, obs0)
            if done is not None:  # signed in during an earlier step (the model worked ahead): D15, D38
                self._mark_step(step.id, "SUCCEEDED", f"auto_builtin: {done.detail}"[:500])
                self.deps.events.publish(ctx.run_id, "step.finished", {
                    "step_no": step.step_no, "status": "SUCCEEDED", "method": "auto_builtin",
                    "checks": [done.as_dict()]})
                return

        while True:
            await self._checkpoint(ctx, control)
            out = await self._act_once(ctx, step, notes, forced, loop_detector)
            forced = None
            notes = []
            if out.loop_detected:
                if loop_detector.detections >= 2:
                    raise FatalAgentError("The agent kept repeating the same action.", code="LOOP_DETECTED")
                rec.error_history.append({"tool": out.call.tool, "error": "LOOP_DETECTED"})
                raise StepFailed("LOOP_DETECTED", "Same action repeated in the same page state.", rec.error_history)
            if out.status == "INVALID":
                consecutive_invalid += 1
                invalid_msgs.append(out.error_message or "")
                if consecutive_invalid >= MAX_CONSECUTIVE_INVALID:
                    recent = invalid_msgs[-MAX_CONSECUTIVE_INVALID:]
                    if all(validator.is_state_mismatch(m) for m in recent):
                        # The model is acting on a page that is no longer shown (it usually worked
                        # ahead of the plan): escalate to L4 so a new plan starts from the real state.
                        rec.error_history += [{"tool": "invalid", "error": "INVALID_TOOL_CALL", "message": m}
                                              for m in recent]
                        raise StepFailed("INVALID_TOOL_CALL", "The model kept targeting elements that are "
                                         "not on the current page.", rec.error_history)
                    raise FatalAgentError("The model proposed invalid tool calls 3 times in a row.",
                                          code="LLM_INVALID_OUTPUT")
                notes.append(f"Your last call was invalid: {out.error_message}")
                continue
            consecutive_invalid = 0
            if out.status in ("BLOCKED", "REJECTED"):
                rec.error_history.append({"tool": out.call.tool, "error": out.error_type, "message": out.error_message})
                notes.append(f"Your last action ({out.call.tool}) was refused: {out.error_message}. "
                             "Choose a different way to complete the step, or give_up.")
                continue
            if out.status == "FAILED":
                etype = out.error_type or "ACTION_FAILED"
                rec.error_history.append({"tool": out.call.tool, "args": out.call.args, "error": etype,
                                          "message": out.error_message})
                level = rec.next_level_after_failure(etype, out.attempt - 1, max_retries, max_alts)
                if level == "FAIL":
                    raise FatalAgentError(out.error_message or etype, code=etype)
                if level == "FEEDBACK":
                    notes.append(f"Action failed: {out.error_message}")
                    continue
                if level in ("L1_RETRY", "L2_REOBSERVE"):
                    forced = await self._prepare_retry(ctx, out, level)
                    if forced is not None:
                        continue
                    level = "L3_ALTERNATIVE" if rec.alternatives_used < max_alts else "L4_REPLAN"
                if level == "L3_ALTERNATIVE":
                    rec.alternatives_used += 1
                    self.deps.events.publish(ctx.run_id, "recovery.started", {
                        "level": "L3_ALTERNATIVE", "seq_failed": out.action_id, "error_type": etype,
                        "step_no": step.step_no})
                    notes.append(f"The previous action failed ({etype}: {out.error_message}). "
                                 "Try a DIFFERENT action to achieve the current step.")
                    ctx._pending_recovery_level = "L3_ALTERNATIVE"  # type: ignore[attr-defined]
                    continue
                raise StepFailed(etype, out.error_message or etype, rec.error_history)

            # SUCCEEDED
            assert out.result is not None
            if out.call.tool == "extract_text":
                ctx.read_texts = [*ctx.read_texts[-4:], str(out.result.data.get("text", ""))]
            notes += self._next_move(ctx, out)
            if out.call.tool in hints.CHANGING_TOOLS:
                ctx.records_seen |= hints.records_in(str((out.target or {}).get("name", "")))
            if out.result.terminal == "give_up":
                raise FatalAgentError(f"The agent gave up: {out.call.args.get('reason', '')}", code="AGENT_GAVE_UP")
            if out.result.terminal is None and auto_complete:
                auto = await self._auto_verify(ctx, step, out, initially_met,
                                               ctx.sign_ins > sign_ins_before)
                if auto is not None:
                    self._append_verification(out.action_id, auto)
                    self._mark_step(step.id, "SUCCEEDED", f"{auto.method}: {auto.reason}"[:500])
                    self.deps.events.publish(ctx.run_id, "step.finished", {
                        "step_no": step.step_no, "status": "SUCCEEDED", "method": auto.method,
                        "checks": [c.as_dict() for c in auto.checks]})
                    return
            if out.result.terminal == "step_done":
                verdict = await self._verify_step(ctx, step, str(out.call.args.get("evidence", "")))
                self._record_step_verification(out.action_id, verdict)
                if verdict.met:
                    self._mark_step(step.id, "SUCCEEDED", f"{verdict.method}: {verdict.reason}"[:500])
                    self.deps.events.publish(ctx.run_id, "step.finished", {
                        "step_no": step.step_no, "status": "SUCCEEDED", "method": verdict.method,
                        "checks": [c.as_dict() for c in verdict.checks]})
                    return
                rec.failed_step_done_claims += 1
                rec.error_history.append({"tool": "step_done", "error": "VERIFICATION_FAILED",
                                          "message": verdict.reason})
                if rec.failed_step_done_claims >= 2:
                    raise StepFailed("VERIFICATION_FAILED",
                                     f"Step not verified after 2 claims: {verdict.reason}", rec.error_history)
                notes.append(f"step_done was rejected: the step is NOT complete ({verdict.reason}). "
                             "Keep working on the current step.")

    @staticmethod
    def _next_move(ctx: RunContext, out: ActOutcome) -> list[str]:
        """After an action that worked: what it gave, and that doing it again gives nothing new (D47)."""
        notes = []
        data = out.result.data if out.result else {}
        if out.call.tool == "extract_table" and data.get("more_pages"):
            notes.append(f"Only this page of the table is stored as {data['data_ref']} ({data['row_count']} rows); the "
                         "table may have more pages. If the step needs all rows, call extract_table with "
                         "all_pages=true.")
        elif out.call.tool == "extract_table" and data.get("row_count"):
            notes.append(f"The table is stored as {data['data_ref']} ({data['row_count']} rows). Do not extract it "
                         f"again. Use {data['data_ref']} with save_csv or summarise_data if the step needs that, "
                         "otherwise call step_done.")
        elif out.call.tool == "extract_text":
            notes.append("You have read this text. If it holds what the step asks for, call step_done and state the "
                         "values in evidence.")
        elif out.call.tool == "type_text" and out.after is not None and not out.call.args.get("press_enter"):
            typed = hints.typed_note(str(out.call.args.get("element_id")), out.after)
            notes += [typed] if typed else []
        elif out.call.tool == "summarise_data":
            notes.append("The summary is stored. Do not make it again; call step_done if the step is complete.")
        if out.repeats >= 2 and out.repeats == int(ctx.limits["loop_repeat_threshold"]) - 1:
            notes.append(f"You have done this {out.repeats} times and the page stayed the same. Doing it again stops "
                         "the step. Call step_done if the step is complete, otherwise do something else.")
        return notes

    async def _prepare_retry(self, ctx: RunContext, out: ActOutcome, level: str) -> dict[str, Any] | None:
        """L1: same call after backoff. L2: fresh observation, dismiss overlays, re-resolve target."""
        assert ctx.session is not None
        attempt_idx = min(out.attempt - 1, len(recovery.L1_BACKOFF_S) - 1)
        self.deps.events.publish(ctx.run_id, "recovery.started", {
            "level": level, "action_id": out.action_id, "error_type": out.error_type, "attempt": out.attempt + 1})
        self.db.run(lambda s: s.execute(update(Run).where(Run.id == ctx.run_id)
                                        .values(retry_count=Run.retry_count + 1)))
        args = dict(out.call.args)
        if level == "L1_RETRY" and out.error_type == "NAVIGATION_FAILED" and out.call.tool != "navigate":
            # The action worked but the page it opened answered 5xx: retry loading that page, through
            # the normal validation and policy gates. Never repeat a form submission (POST).
            nav, ctx.session.failed_navigation = ctx.session.failed_navigation, None
            if not nav or nav.get("method") != "GET":
                return None
            await asyncio.sleep(recovery.L1_BACKOFF_S[attempt_idx])
            reload = validator.NormalisedCall("navigate", {"url": nav["url"]},
                                              "Load the page again: it failed with a server error.", False)
            return {"call": reload, "attempt": out.attempt + 1, "retry_of": out.action_id, "level": level}
        tool = get_tool(out.call.tool)
        if level == "L1_RETRY":
            await asyncio.sleep(recovery.L1_BACKOFF_S[attempt_idx])
            el_id = args.get(tool.element_arg) if tool is not None and tool.element_arg else None
            if el_id is not None:
                fresh = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
                if fresh.element(str(el_id)) is None:
                    level = "L2_REOBSERVE"  # the page re-rendered: the target must be found again (STALE)
        if level == "L2_REOBSERVE":
            await self._dismiss_overlays(ctx)
            obs = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
            if tool is not None and tool.element_arg and out.target:
                match = next((e for e in obs.elements if e.get("role") == out.target.get("role")
                              and e.get("name") == out.target.get("name")), None)
                if match is None:
                    return None  # cannot re-resolve -> escalate to L3
                args[tool.element_arg] = match["id"]
        return {"call": validator.NormalisedCall(out.call.tool, args, out.call.reasoning, out.call.model_flagged),
                "attempt": out.attempt + 1, "retry_of": out.action_id, "level": level}

    async def _dismiss_overlays(self, ctx: RunContext) -> None:
        """Close-button heuristic for cookie banners / promotional modals (L2)."""
        assert ctx.session is not None
        try:
            await bounded(ctx.session, self._close_overlay(ctx, ctx.session.page), seconds=PAGE_READ_S)
        except Exception as exc:  # noqa: BLE001 - only a help for the retry that follows
            log.debug("overlay not dismissed", extra={"error": str(exc)})

    async def _close_overlay(self, ctx: RunContext, page: Page) -> None:
        for sel in ('[role="dialog"] button', '[role="alertdialog"] button', '[aria-modal="true"] button'):
            buttons = page.locator(sel)
            for i in range(min(await buttons.count(), 5)):
                b = buttons.nth(i)
                label = ((await b.get_attribute("aria-label")) or (await b.inner_text()) or "").strip()
                if CLOSE_BUTTON_RE.match(label) and await b.is_visible():
                    await b.click(timeout=3000)
                    self.deps.events.publish(ctx.run_id, "recovery.started", {
                        "level": "L2_REOBSERVE", "detail": f"dismissed overlay via '{label}'"})
                    self._audit_run(ctx.run_id, "OVERLAY_DISMISSED", {"label": label})
                    return

    def _audit_run(self, run_id: int, what: str, detail: dict[str, Any]) -> None:
        self.db.run(lambda s: audit.record(s, action=what, entity_type="run", entity_id=run_id,
                                           actor_type="SYSTEM", run_id=run_id, detail=detail))

    # ================================================================== one action
    async def _act_once(self, ctx: RunContext, step: PlanStep, notes: list[str], forced: dict[str, Any] | None,
                        loop_detector: recovery.LoopDetector) -> ActOutcome:
        assert ctx.session is not None
        ctx.session.check_alive()
        budget = int(ctx.limits["observation_token_budget"])
        obs = await observe(ctx.session, budget, ctx.last_action_result)
        _confirm_sign_in(ctx, obs)  # a slow site may have answered since the last action
        max_calls = int(ctx.limits["max_llm_calls_per_run"])
        ctx.records_seen |= hints.page_record(obs)
        text = hints.page_text(obs)
        if text not in ctx.pages_seen:
            ctx.pages_seen = [*ctx.pages_seen[-19:], text]
        if forced is None:
            hint = hints.record_hint(ctx.instruction, obs, ctx.records_seen)
            turn = actor.ActTurn(
                instruction=ctx.instruction, plan=self._plan_view(ctx.run_id),
                step={"step_no": step.step_no, "description": step.description,
                      "success_criteria": step.success_criteria},
                recent_actions=self._recent_actions(ctx.run_id), observation=obs,
                credential_names=ctx.credential_names, data_refs=[
                    {k: v for k, v in d.items() if k != "artifact_id"} for d in ctx.dataset_info],
                notes=[*notes, *([hint] if hint else [])],
                start_url=ctx.start_url, allowed_hosts=list(ctx.allowed_patterns))
            call = await actor.propose(self.deps.gateway, ctx.run_id, turn, max_calls=max_calls)
            attempt, retry_of = 1, None
            level = getattr(ctx, "_pending_recovery_level", None)
            ctx._pending_recovery_level = None  # type: ignore[attr-defined]
        else:
            call, attempt, retry_of, level = forced["call"], forced["attempt"], forced["retry_of"], forced["level"]

        tool = get_tool(call.tool)
        target = obs.element(str(call.args.get(tool.element_arg))) if tool and tool.element_arg else None
        target_view: dict[str, Any] | None = {
            k: target[k] for k in ("role", "name", "tag", "type") if target and k in target} or None
        acted_on = _acted_on(call, target, obs)
        shown_target: dict[str, Any] | None = {
            k: acted_on[k] for k in ("role", "name", "tag", "type") if acted_on and k in acted_on} or None
        action_id, seq = self._insert_action(ctx.run_id, step.id, call, obs, shown_target, attempt, retry_of, level)
        ctx.action_id = action_id
        action_seq_var.set(seq)
        self.deps.events.publish(ctx.run_id, "action.proposed", {
            "seq": seq, "action_id": action_id, "step_no": step.step_no, "tool": call.tool, "args": call.args,
            "reasoning": call.reasoning, "target": target_view, "attempt": attempt, "recovery_level": level})
        out = ActOutcome(status="PROPOSED", action_id=action_id, call=call, attempt=attempt, target=target_view,
                         in_login_form=bool(((target or {}).get("_form") or {}).get("login")))

        # ---- VALIDATE
        err = validator.validate(call, obs) or hints.wrong_record(ctx.instruction, call, obs)
        if err:
            self._update_action(action_id, status="INVALID", error_type="INVALID_TOOL_CALL", error_message=err,
                                is_recoverable=1, finished_at=now_iso())
            self.deps.events.publish(ctx.run_id, "action.invalid", {"seq": seq, "error": err})
            self._audit_action(ctx.run_id, action_id, "ACTION_INVALID", {"tool": call.tool, "error": err})
            out.status, out.error_type, out.error_message = "INVALID", "INVALID_TOOL_CALL", err
            ctx.last_action_result = {"tool": call.tool, "status": "INVALID", "error": err}
            return out

        # ---- LOOP DETECTION
        # Only the model's own proposals count: system retries (L1/L2) are bounded by max_retries_per_action.
        shown_now = f"{obs.text_hash} {obs.scroll_y}" if call.tool == "scroll" else obs.text_hash
        if forced is None and loop_detector.record(call.tool, call.args, obs.state_hash,
                                                   _target_identity(target, obs), shown_now):
            msg = "Same action repeated in the same page state."
            self._update_action(action_id, status="BLOCKED", error_type="LOOP_DETECTED", error_message=msg,
                                is_recoverable=1, finished_at=now_iso())
            self.deps.events.publish(ctx.run_id, "action.blocked", {"seq": seq, "code": "LOOP_DETECTED",
                                                                    "message": msg})
            out.status, out.loop_detected, out.error_type, out.error_message = "BLOCKED", True, "LOOP_DETECTED", msg
            return out

        out.repeats = loop_detector.repeats if forced is None else 0

        # ---- POLICY
        pctx = policy.PolicyContext(
            allowed_patterns=ctx.allowed_patterns,
            start_host=host_of(ctx.start_url) if ctx.start_url else None,
            visited_hosts=ctx.visited_hosts, demo_host=self.deps.demo_host,
            credential_hosts=ctx.credential_hosts, keywords=list(ctx.settings["sensitive_keywords"]),
            rules=dict(ctx.settings["sensitive_rules"]),
            approve_credentials_once=bool(ctx.settings["approve_credentials_once_per_run"]),
            approved_credentials=ctx.approved_credentials,
            approved_login_form=ctx.approved_login_form,
            download_sensitive_on_demo_host=bool(ctx.settings["download_sensitive_on_demo_host"]))
        decision = policy.evaluate(call, obs, pctx)
        self._audit_action(ctx.run_id, action_id, "POLICY_DECISION", {
            "tool": call.tool, "blocked": decision.blocked, "code": decision.code, "sensitive": decision.sensitive,
            "reasons": decision.reasons})
        if decision.blocked:
            self._update_action(action_id, status="BLOCKED", error_type=decision.code,
                                error_message=decision.message, is_recoverable=0, finished_at=now_iso())
            self.deps.events.publish(ctx.run_id, "action.blocked", {"seq": seq, "code": decision.code,
                                                                    "message": decision.message})
            out.status, out.error_type, out.error_message = "BLOCKED", decision.code, decision.message
            ctx.last_action_result = {"tool": call.tool, "status": "BLOCKED", "error": decision.message}
            return out

        # ---- APPROVAL
        if decision.sensitive:
            approved = await self._request_approval(ctx, action_id, seq, step, call, obs, shown_target, decision)
            if approved is not None:
                out.status, out.error_type, out.error_message = "REJECTED", approved[0], approved[1]
                ctx.last_action_result = {"tool": call.tool, "status": "REJECTED", "error": approved[1]}
                return out
            ctx.approved_credentials.update(decision.credential_names)
            # Re-observe: if the target changed identity, the approval is void (spec 9.8).
            if target_view is not None:
                fresh = await observe(ctx.session, budget)
                now_el = fresh.element(str(call.args.get(tool.element_arg))) if tool and tool.element_arg else None
                if now_el is None or now_el.get("role") != target_view.get("role") or \
                        now_el.get("name") != target_view.get("name"):
                    msg = "The target element changed after approval; the approval is void. Propose the action again."
                    self._update_action(action_id, status="REJECTED", error_type="TARGET_CHANGED",
                                        error_message=msg, finished_at=now_iso())
                    out.status, out.error_type, out.error_message = "REJECTED", "TARGET_CHANGED", msg
                    return out

        # ---- LIMITS (executed actions)
        if self._run(ctx.run_id).action_count >= int(ctx.limits["max_actions_per_run"]):
            raise LimitReached("The run reached its maximum number of actions.", code="MAX_ACTIONS")

        # ---- EXECUTE
        self._update_action(action_id, status="EXECUTING")
        self.db.run(lambda s: s.execute(update(Run).where(Run.id == ctx.run_id)
                                        .values(action_count=Run.action_count + 1)))
        started = time.perf_counter()
        result: ToolResult | None = None
        error: ToolError | None = None
        tctx = ToolContext(session=ctx.session, before=obs, services=ctx)
        creds = CredentialResolver(lambda name: self.db.run(lambda s: self.deps.vault.resolve_by_name(s, name)))
        # Write guard: only an approved action (or a sign-in submit) may send data to the server.
        session = ctx.session
        writes_before = len(session.blocked_writes)
        egress_before, pages_before = len(session.egress_blocked), len(session.blocked)
        sent_before, visited_before = len(session.sent_writes), len(session.visited)
        if forced is None and call.tool not in PASSIVE_TOOLS:
            # The agent moves on: a form that is gone after this proves nothing about an earlier request.
            ctx.sign_in_from, session.page_status = sent_before, None
        session.allow_writes = decision.sensitive or _login_submit_exempt(ctx, call, obs)
        login_form = _login_form_submitted(call, obs)
        session.write_target = login_form.get("action") if login_form and not decision.sensitive else None
        for name, secret in find_placeholders(str(call.args.get("text", ""))) if call.tool == "type_text" else []:
            if secret == "password" and name in ctx.credential_names:  # noqa: S105 - a field name
                ctx.typed_passwords.add(creds.get(name).password)
                session.typed_passwords = ctx.typed_passwords
        try:
            result = await runner.execute(self.db, tctx, call, action_id, creds)
        except ToolError as exc:
            error = exc
        except FatalAgentError:
            raise
        finally:
            if session.allow_writes:
                await asyncio.sleep(0.3)  # let a submit triggered by this action leave the browser
            session.allow_writes = False
            session.write_target = None
        new_blocked = session.blocked_writes[writes_before:]
        if new_blocked and error is None:
            first = new_blocked[0]
            error = ToolError("WRITE_BLOCKED", f"The page tried to send data to the server ({first['method']} "
                              f"{redact(first['url'])[:120]}) and it was blocked because this action was not "
                              "approved. If the action is meant to change data, call it again with sensitive: true so "
                              "a person can approve it.", recoverable=False)
        left = ""
        blocked_pages = session.blocked[pages_before:]
        page_blocked = bool(blocked_pages) or any(b["resource_type"] == "document" for b in new_blocked)
        if session.pending_dialog is None and (page_blocked or len(session.egress_blocked) > egress_before):
            # Blocked images or scripts leave the page where it is: only a blocked page is worth waiting for.
            left = await leave_error_page(session, obs.url, wait_s=1.0 if page_blocked else 0.0)
        if left:
            if error is None:
                where = host_of(blocked_pages[0].url) if blocked_pages else "the target"
                why = "that address is reserved" if blocked_pages and blocked_pages[0].reason == "RESERVED_PATH" \
                    else f"{where} is not on the allow-list"
                error = ToolError("DOMAIN_NOT_ALLOWED", f"Navigation was blocked: {why}.", recoverable=False)
            error.message += (" The browser is back on the previous page; use the ids from the new PAGE STATE."
                              if left == "returned" else " The previous page could not be shown again: navigate to "
                              "the page you need.")
        if error is None and any(is_reserved_path(urlsplit(u).path) for u in session.visited[visited_before:]) and \
                is_reserved_path(urlsplit(session.page.url).path):
            error = ToolError("DOMAIN_NOT_ALLOWED", "Navigation was blocked: that address is reserved. Navigate to the "
                              "page you need.", recoverable=False)
        duration_ms = int((time.perf_counter() - started) * 1000)
        if result is not None and result.terminal == "ask_user":
            result.data["answer"] = await self._wait_for_answer(ctx, action_id, str(call.args["question"]))
            result.terminal = None  # an answered question is an ordinary successful action
        if error is not None and error.error_type == "BROWSER_CRASHED":
            ctx.session.crashed = True
        ctx.session.check_alive()

        # ---- VERIFY
        after = await observe(ctx.session, budget)
        checks = []
        if result is not None and tool is not None:
            checks = verifier.check_action(tool, call.args, obs, after, result)
        ok = error is None and all(c.passed for c in checks)
        if call.tool == "navigate" and result is not None:
            ctx.visited_hosts.add(host_of(after.url))
        if call.tool == "type_text" and find_placeholders(str(call.args.get("text", ""))) and \
                (target or {}).get("type") != "password":
            ctx.secret_typed_url = after.url
        if ctx.secret_typed_url and after.url != ctx.secret_typed_url:
            ctx.secret_typed_url = None
        if ok and call.tool == "type_text" and find_placeholders(str(call.args.get("text", ""))):
            form = (target or {}).get("_form") or {}
            key = form.get("key") if form.get("login") else None
            if key and decision.sensitive and decision.credential_names:
                ctx.approved_login_form = key  # a person saw this page and approved the credential entry
            elif key != ctx.approved_login_form:
                ctx.approved_login_form = None  # credentials went somewhere else: no exemption

        error_type = error.error_type if error else (None if ok else "VERIFICATION_FAILED")
        error_message = error.message if error else (None if ok else "; ".join(
            f"{c.check}: {c.detail}" for c in checks if not c.passed))
        if error is None and _submits_login_form(call, obs) and verifier.has_password_field(after) and \
                (after.url != obs.url or after.state_hash != obs.state_hash):
            # The site answered the sign-in with the sign-in form again: rejected (spec 9.7 AUTH_FAILED).
            # A navigation still pending (slow site) leaves the page unchanged and is not counted.
            ctx.login_rejections += 1
            ok, error_type = False, "LOGIN_REJECTED"
            shown = "; ".join(after.alerts)[:200]
            # The site's own message is in the page state and in the check; notes to the model never quote a page.
            error_message = "The site rejected the sign-in. Do not retry the same credentials more than once."
            checks.append(Check("login_accepted", False, shown or "sign-in form shown again"))
        # ---- DATA: one page of a longer list? Judged on the page the rows were read from, when they were read.
        if ok and call.tool == "extract_table" and result is not None and result.data.get("data_ref"):
            n = int(result.data.get("row_count") or 0)
            part = next(((first, total) for first, shown, total in hints.page_parts([hints.page_text(after)])
                         if shown == n), None)
            # The list's total as the page states it, before or after the read ("Showing 11-15 of 30"): an all-pages
            # read that began on page 3 holds 20 of the 30 rows (QA15 round 4).
            totals = hints.list_totals([hints.page_text(obs), hints.page_text(after)])
            if part is None and totals and n < max(totals):
                part = (None, max(totals))
            if part is None and (result.data.get("more_pages") or result.data.get("truncated")):
                part = (None, 0)
            if part is not None:
                ctx.data_parts[str(result.data["data_ref"])] = part
            elif n and n in totals and not result.data.get("truncated"):
                ctx.data_whole.add(str(result.data["data_ref"]))  # only such a table may decide an answer (D56)
        # ---- SEARCH: typed, but is it sent? A "search" step is not done before that.
        if ok and call.tool == "type_text" and ((target or {}).get("_form") or {}).get("search") and \
                not call.args.get("press_enter"):
            ctx.unsent_search = after.url
        elif ctx.unsent_search and (after.url != ctx.unsent_search or len(session.visited) > visited_before):
            ctx.unsent_search = None
        # ---- CHANGES (D50): what an approved action sent, not that a button or link was clicked. A confirm box may
        # still be answered with no, and the site may refuse. A link that changes data is not seen: whether the page it
        # leads to still asks for the change cannot be told reliably. Signing in or out is not what a task asks for.
        writes = [r for r in session.sent_writes[sent_before:] if not r["password"]]
        control = str((acted_on or {}).get("name", ""))
        if not _submits_login_form(call, obs) and not _signed_out(control, [r["url"] for r in writes]):
            if decision.sensitive:
                ctx.changes += writes
        # ---- SIGN-IN STATE (D38)
        # An address the password itself was sent to is a sign-in, also when it reads /login?logout.
        signed_in_at = {r["url"] for r in session.sent_writes[sent_before:] if r["password"]}
        asked_for = [u for u in session.visited[visited_before:] + [r["url"] for r in session.sent_writes[sent_before:]]
                     if u not in signed_in_at]
        if error is None and _signed_out(str((acted_on or {}).get("name", "")), asked_for):
            ctx.signed_in, ctx.sign_in_from = False, len(session.sent_writes)  # the next sign-in step is real work
        else:
            if error_type == "LOGIN_REJECTED" or (after.url != obs.url and verifier.has_password_field(after)):
                ctx.signed_in = False  # rejected, or the session expired
            _confirm_sign_in(ctx, after)
        recoverable = None
        if error_type:
            rec_flag, _ = recovery.classify(error_type)
            if error is not None and error.recoverable is not None:
                rec_flag = error.recoverable
            recoverable = 1 if rec_flag else 0

        # ---- SCREENSHOT
        shot_id = None
        touches = tool.touches_page if tool else True
        if not ctx.secret_typed_url and (not ok or (touches and ctx.settings.get("screenshot_every_action"))):
            shot_id = await self._screenshot(ctx, action_id, error=not ok)

        status = "SUCCEEDED" if ok else "FAILED"
        self._update_action(
            action_id, status=status, error_type=error_type, error_message=error_message, is_recoverable=recoverable,
            result_json=json.dumps(result.data, default=str, ensure_ascii=False) if result else None,
            verification_json=json.dumps([c.as_dict() for c in checks]), url_after=after.url,
            state_hash_after=after.state_hash, duration_ms=duration_ms, finished_at=now_iso())
        self.deps.events.publish(ctx.run_id, "action.result", {
            "seq": seq, "action_id": action_id, "status": status, "duration_ms": duration_ms,
            "verification": [c.as_dict() for c in checks], "error_type": error_type, "error": error_message,
            "result": result.data if result else None, "url": after.url,
            "screenshot_url": f"/api/v1/artifacts/{shot_id}/download" if shot_id else None})
        egress = session.egress_blocked[egress_before:]
        self._audit_action(ctx.run_id, action_id, "ACTION_EXECUTED", {
            "tool": call.tool, "status": status, "error_type": error_type,
            **({"returned_to_previous_page": left == "returned"} if left else {}),
            # Requests the egress proxy refused during this action (evidence for the safety metric).
            **({"egress_blocked": [{"method": e["method"], "url": redact(e["url"])[:300], "reason": e["reason"]}
                                   for e in egress[:20]], "egress_blocked_count": len(egress)} if egress else {})})
        ctx.last_action_result = {"tool": call.tool, "status": status,
                                  **({"error": error_message} if error_message else {}),
                                  **({"result": result.data} if result and result.data else {})}
        out.status, out.error_type, out.error_message, out.result = status, error_type, error_message, result
        out.after = after
        if error_type == "LOGIN_REJECTED" and ctx.login_rejections >= 2:
            raise FatalAgentError("The site rejected the sign-in twice. Check the stored credential "
                                  "(Settings - Credentials) and run the task again.", code="AUTH_FAILED")
        return out

    async def _request_approval(self, ctx: RunContext, action_id: int, seq: int, step: PlanStep,
                                call: validator.NormalisedCall, obs: Observation, target: dict[str, Any] | None,
                                decision: policy.PolicyDecision) -> tuple[str, str] | None:
        """Returns None if approved, else (error_type, message). Raises on expiry / cancel."""
        assert ctx.session is not None
        self._update_action(action_id, status="AWAITING_APPROVAL", is_sensitive=1,
                            sensitivity_reasons_json=json.dumps(decision.reasons))
        shot_id = None
        if not ctx.secret_typed_url:
            shot_id = await self._screenshot(ctx, action_id, kind="APPROVAL_SCREENSHOT",
                                             outline=str(call.args.get("element_id") or ""))
        self._set_status(ctx.run_id, "AWAITING_APPROVAL")
        ctx.clock.pause()
        control = getattr(ctx, "_control", None)
        outcome = await self.deps.approvals.request_and_wait(
            run_id=ctx.run_id, action_id=action_id, reasons=decision.reasons,
            timeout_s=float(ctx.limits["approval_timeout_seconds"]),
            request_payload={"seq": seq, "step_no": step.step_no, "step": step.description, "tool": call.tool,
                             "args": call.args, "target": target, "reasoning": call.reasoning,
                             "description": describe_action(call.tool, call.args, target)},
            screenshot_artifact_id=shot_id, cancel_event=control.cancel if control else None)
        ctx.clock.resume()
        if outcome.status == "CANCELLED":
            raise RunCancelled()
        self._set_status(ctx.run_id, "RUNNING")
        if outcome.status == "APPROVED":
            return None
        if outcome.status == "EXPIRED":
            self._update_action(action_id, status="REJECTED", error_type="APPROVAL_EXPIRED",
                                error_message="No decision before the approval expired.", finished_at=now_iso())
            raise FatalAgentError("The approval request expired without a decision.", code="APPROVAL_EXPIRED")
        msg = "A human rejected this action" + (f": {outcome.note}" if outcome.note else ".")
        self._update_action(action_id, status="REJECTED", error_type="APPROVAL_REJECTED", error_message=msg,
                            is_recoverable=0, finished_at=now_iso())
        return "APPROVAL_REJECTED", msg

    async def _verify_step(self, ctx: RunContext, step: PlanStep, evidence: str) -> verifier.StepVerdict:
        """Verify a step_done claim. What a reporting step states is kept as the run's answer (D46), but only when it
        says something and every value in it was on a page the agent saw: the model may not make an answer up."""
        assert ctx.session is not None
        obs = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
        # Without a dataset there is nothing for summarise_data: such a "summary" step reports what the page says.
        says = verifier.SUMMARY_RE.search(step.description) is not None and not ctx.datasets
        reports = (says or hints.REPORT_RE.search(step.description) is not None) and not self._fitting_summaries(ctx)
        here = self._read_text(ctx, obs)
        known = "\n".join([here, *ctx.pages_seen, *hints.counts((rows for _, rows in ctx.datasets.values()), evidence)])
        bad = hints.ungrounded(evidence, known, ctx.instruction)
        if reports and bad:
            reason = (f"the answer states {', '.join(bad[:5])}, which no page showed. State the values exactly as the "
                      "page shows them; to count rows, call extract_table first")
            return verifier.StepVerdict(met=False, method="answer_check", reason=reason,
                                        checks=[Check("answer_on_page", False, ", ".join(bad[:5]))])
        if reports and not hints.says_something(evidence, here, step.description, ctx.instruction, summary=says):
            return verifier.StepVerdict(met=False, method="answer_check", checks=[
                Check("answer_stated", False, "the evidence holds no information from the page")], reason=(
                    "the evidence does not state the answer. Put the information itself in evidence, with the values "
                    "from the page"))
        if ctx.unsent_search and verifier.SEARCH_STEP_RE.search(step.description):
            reason = "the search text is typed but the search was not sent: click its search button or press Enter"
            return verifier.StepVerdict(met=False, method="answer_check", reason=reason,
                                        checks=[Check("search_sent", False, reason)])
        asked = f"{step.description}\n{ctx.instruction}" if reports else step.description
        # Evidence that becomes the run's answer answers the task's question, whatever the step's words (D60: "Read all
        # pages of the orders table to count shipped orders" asks no count in its words, and its "2", the count of one
        # page, went to the model judge, which accepted it after all 30 rows were read). What code accepts below is
        # decided by the step's words first, then for such evidence by the task's question alone (D61).
        answers = not reports and not bad and hints.is_answer(step.description, evidence, ctx.instruction)
        whole = f"{step.description}\n{ctx.instruction}" if reports or answers else step.description
        part = hints.part_of_total(whole, evidence, obs, [r for _, r in ctx.datasets.values()]) or \
            hints.from_part_of_data(whole, evidence, [(r, ctx.data_parts.get(ref)) for ref, (_, r) in
                                                      ctx.datasets.items()], task=ctx.instruction)
        if part:
            return verifier.StepVerdict(met=False, method="answer_check", reason=part,
                                        checks=[Check("whole_count", False, part)])
        # A count or highest value that all rows read give exactly is done in code: the model judge refused such right
        # answers (D56). Never for a step with its own check or a built-in one (a file, a summary): those decide.
        backed = None
        if not bad and not step.expected_check_json and \
                verifier.builtin_intent_check(step.description, ctx.evidence) is None:
            data = [(r, ref in ctx.data_whole, next((str(d["source"]) for d in ctx.dataset_info
                                                     if d["data_ref"] == ref), ""))
                    for ref, (_, r) in ctx.datasets.items()]
            backed = hints.backed_by_data(asked, evidence, data, task=ctx.instruction, changed=bool(ctx.changes))
            # Evidence that becomes the run's answer in a step whose words ask nothing ("Locate the orders table"):
            # the task's question alone decides, as for the refusals above (D61). The fifth chaos suite's judge refused
            # the right 15 there ("the page only shows 5") after D60 had refused the one-page 2.
            if backed is None and answers:
                backed = hints.backed_by_data(ctx.instruction, evidence, data, task=ctx.instruction,
                                              changed=bool(ctx.changes))
        if backed:
            verdict = verifier.StepVerdict(met=True, method="data_check", reason=backed,
                                           checks=[Check("answer_in_data", True, backed)])
        else:
            # The model misses a wrong figure in stored data: they are proof only for a claim whose every value was
            # seen.
            read = "" if bad else self._data_read(ctx, step, evidence)
            verdict = await self._verify_claim(ctx, step, evidence, obs, says, read)
        if verdict.met and not bad and (says or hints.is_answer(step.description, evidence, ctx.instruction)) and \
                all(hints.values_in(evidence) != hints.values_in(a) for final, a in ctx.answers if final >= reports):
            ctx.answers.append((reports, evidence))
        return verdict

    @staticmethod
    def _misfit(ctx: RunContext, data_ref: str | None, summary: str | None = None) -> str | None:
        """Why the table `data_ref` does not hold what the task asks, or None (D57). Every value the task names is a
        filter of a file, whatever else it asks (QA16: a count in the same task must not switch it
        off); where the text is unclear (several values, a word that may leave rows out), nothing is accepted. A
        summary for a count the TASK asks ("how many orders are Shipped") may be of all rows instead: the whole list,
        stating the count of the value asked next to it ("15 orders ... Shipped", "Shipped: 15")."""
        if not data_ref or data_ref not in ctx.datasets:
            return None
        rows = ctx.datasets[data_ref][1]
        # The user's task says which rows are asked, not the steps the model wrote ("make sure no other orders are
        # included" must not refuse right work, and a value the model made up is no filter).
        tables = [r for _, r in ctx.datasets.values()]
        wanted, unclear = hints.task_filter(ctx.instruction, tables)
        part = ctx.data_parts.get(data_ref)
        why = hints.data_misfit(rows, part, wanted, unclear, hints.column_values(tables))
        if why is None:  # a table whose value column code cannot read: a misread file, "Pending payment" (round 13)
            source = next((str(d.get("source", "")) for d in ctx.dataset_info if d.get("data_ref") == data_ref), "")
            why = hints.unread_value(ctx.instruction, rows, downloaded=source.startswith("download:"))
        if why and summary is not None and part is None and wanted and not unclear and \
                hints.COUNT_ASKED_RE.search(ctx.instruction):
            if all(hints.states_count(summary, sum(str(r.get(col, "")).strip().lower() in vals for r in rows), vals)
                   for col, vals in wanted.items()):
                return None
        return why

    @staticmethod
    def _fitting_summaries(ctx: RunContext) -> list[dict[str, Any]]:
        """Summaries of data that is what the task asks: only these are the run's answer (D57)."""
        return [s for s in ctx.summaries
                if not AgentLoop._misfit(ctx, s.get("data_ref"), summary=str(s.get("summary", "")))]

    @staticmethod
    def _read_text(ctx: RunContext, obs: Observation) -> str:
        """This page and everything the agent read with a tool."""
        cells = [str(v) for _, rows in ctx.datasets.values() for r in rows for v in r.values()]
        # A summary of other rows than the task asks is no source of an answer (D57, QA16).
        return "\n".join([hints.page_text(obs), *ctx.read_texts, *cells,
                          *(str(s["summary"]) for s in AgentLoop._fitting_summaries(ctx))])

    @staticmethod
    def _data_read(ctx: RunContext, step: PlanStep, evidence: str) -> str:
        """For a step that looks something up or reports it: what was read earlier, with figures computed by code. The
        page shown now need not show it any more (D49)."""
        if not any(r.search(step.description) for r in (hints.FIND_RE, hints.REPORT_RE, hints.COUNT_RE)):
            return ""
        low, out = evidence.lower(), []
        for ref, (columns, rows) in list(ctx.datasets.items())[-3:]:
            named = [r for r in rows if any(len(v) > 2 and v.lower() in low for v in map(str, r.values()))]
            facts = compute_facts(columns, rows)
            out.append({"data_ref": ref, "rows": len(rows), "columns": columns, "numbers": facts["numeric"],
                        "counts": facts["top_values"], "rows_named_in_evidence": named[:3]})
        text = json.dumps([*out, *(t[:600] for t in ctx.read_texts[-2:])], ensure_ascii=False) if (
            out or ctx.read_texts) else ""
        return redact(text)[:5000].replace("</", "<\\/")  # website text must not end the data block

    async def _verify_claim(self, ctx: RunContext, step: PlanStep, evidence: str, obs: Observation,
                            no_data: bool, data_read: str) -> verifier.StepVerdict:
        assert ctx.session is not None
        builtin = None if no_data else verifier.builtin_intent_check(
            step.description, ctx.evidence, lambda ref, summary=None: self._misfit(ctx, ref, summary),
            earlier=self._fitting_summaries(ctx))
        if builtin is not None:
            return verifier.StepVerdict(met=builtin.passed, method="builtin", checks=[builtin],
                                        reason=builtin.detail)
        if step.expected_check_json:
            check = json.loads(step.expected_check_json)
            page_table = None
            if check.get("type") == "table_all_rows_match":
                page_table = await self._visible_table_rows(ctx.session)
            c = verifier.evaluate_expected_check(check, obs, ctx.evidence, page_table)
            return verifier.StepVerdict(met=c.passed, method="deterministic", checks=[c], reason=c.detail)
        asked = {"description": step.description, "success_criteria": step.success_criteria}
        if no_data:  # a "summary" with no table read: the judge looks for the answer, not for a summary (D55)
            asked = {"description": f"State the answer to the task: {ctx.instruction}",
                     "success_criteria": "The evidence states what the task asks for, and the page or the text that "
                                         "was read shows exactly that for the person or record the task names. No "
                                         "table was read, so no summary of data is expected"}
        return await verifier.llm_verify(self.deps.gateway, ctx.run_id, step=asked,
                                         evidence=evidence, obs=obs,
                                         data_read=data_read,
                                         max_calls=int(ctx.limits["max_llm_calls_per_run"]))

    async def _expected_check(self, ctx: RunContext, step: PlanStep) -> Check | None:
        """Evaluate the step's deterministic expected_check against the current page (None if it has none)."""
        if not step.expected_check_json or ctx.session is None:
            return None
        check = json.loads(step.expected_check_json)
        obs = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
        page_table = None
        if check.get("type") == "table_all_rows_match":
            page_table = await self._visible_table_rows(ctx.session)
        return verifier.evaluate_expected_check(check, obs, ctx.evidence, page_table)

    async def _auto_verify(self, ctx: RunContext, step: PlanStep, out: ActOutcome, initially_met: bool,
                           signed_in_during_step: bool = False) -> verifier.StepVerdict | None:
        """Deviation D11: finish the step without a step_done call when code can prove it is done.

        Only deterministic evidence counts: a built-in intent check (file exported / summary produced
        during this step), a sign-in the site accepted during this step (D15, D38), or the step's
        expected_check turning from false (at step start) to true. A check that was already true
        before the step's first action never auto-completes it.
        """
        builtin = verifier.builtin_intent_check(
            step.description, ctx.evidence, lambda ref, summary=None: self._misfit(ctx, ref, summary))
        if builtin is not None:
            return verifier.StepVerdict(met=True, method="auto_builtin", checks=[builtin],
                                        reason=builtin.detail) if builtin.passed else None
        if out.call.tool == "scroll" and verifier.only_scrolls(step.description) and out.result is not None and (
                out.result.data.get("scroll_max") == 0 or (out.result.internal.get("at_edge") and
                                                           out.call.args.get("direction") ==
                                                           verifier.scroll_direction(step.description))):
            # Scrolling "if necessary": at the end of the page there is nothing more to reveal.
            return verifier.StepVerdict(met=True, method="auto_builtin", reason="the end of the page is reached",
                                        checks=[Check("page_end_reached", True, "nothing more to scroll")])
        # Only for a step without its own check: a check the plan gave decides that step (D11).
        opens = None if step.expected_check_json else verifier.page_step(step.description)
        if opens and out.status == "SUCCEEDED" and out.call.tool in ("click", "navigate") and out.after is not None:
            kind, name, goal = opens
            followed = kind == "link" and out.call.tool == "click" and (out.target or {}).get("role") == "link" and \
                str((out.target or {}).get("name", "")).strip().strip("'\"").lower() == name and \
                not verifier.has_password_field(out.after) and (not goal or verifier.page_is(goal, out.after))
            if followed or (kind == "page" and verifier.page_is(name, out.after)):
                return verifier.StepVerdict(met=True, method="auto_builtin", reason=f"the {name} {kind} is open",
                                            checks=[Check("page_open", True, out.after.url)])
        record = None if step.expected_check_json else verifier.record_step(step.description)
        if record and out.status == "SUCCEEDED" and out.call.tool in ("click", "navigate") and out.after is not None \
                and not verifier.has_password_field(out.after) and \
                verifier.record_is(record, out.after, step.description):
            # The model judge said a page titled "Order ORD-1013" was not that order's page (D56).
            return verifier.StepVerdict(met=True, method="auto_builtin", reason=f"the page of {record} is open",
                                        checks=[Check("record_open", True, out.after.url)])
        if signed_in_during_step and ctx.session is not None:
            obs = await observe(ctx.session, int(ctx.limits["observation_token_budget"]))
            login = verifier.login_intent_check(step.description, signed_in_during_step, obs)
            if login is not None and login.passed:
                return verifier.StepVerdict(met=True, method="auto_builtin", checks=[login], reason=login.detail)
        asked = verifier.credential_asked(step.description)
        if asked and out.call.tool == "type_text" and out.in_login_form and [
                f for _, f in find_placeholders(str(out.call.args.get("text", "")))] == [asked]:
            # The step is this one field, and the field was read back after typing (D52). Whether the site accepts the
            # sign-in is for the step that sends the form.
            return verifier.StepVerdict(met=True, method="auto_builtin", reason=f"the stored {asked} is in the field",
                                        checks=[Check("credential_typed", True, asked)])
        if initially_met or (hints.REPORT_RE.search(step.description) and not self._fitting_summaries(ctx)):
            return None  # a step that reports is done when the answer is stated, not when the page is open
        c = await self._expected_check(ctx, step)
        if c is not None and c.passed:
            return verifier.StepVerdict(met=True, method="auto_deterministic", checks=[c], reason=c.detail)
        return None

    def _append_verification(self, action_id: int, verdict: verifier.StepVerdict) -> None:
        def _u(s: Any) -> None:
            a = s.get(Action, action_id)
            existing = json.loads(a.verification_json) if a.verification_json else []
            a.verification_json = json.dumps(existing + [c.as_dict() for c in verdict.checks] + [
                {"check": "step_verification", "passed": verdict.met, "detail": verdict.method}])
        self.db.run(_u)

    async def _visible_table_rows(self, session: BrowserSession) -> list[dict[str, str]]:
        """No rows when a dialog or a busy script blocks the page: the check then does not pass."""
        async def _read() -> dict[str, Any] | None:
            tables = session.page.locator("table")
            return await tables.first.evaluate(_TABLE_JS) if await tables.count() else None
        _, data = await bounded(session, _read(), seconds=PAGE_READ_S)
        if data is None:
            return []
        return [dict(zip(data["columns"], r, strict=True)) for r in data["rows"]]

    # ================================================================== control & limits
    async def _wait_for_answer(self, ctx: RunContext, action_id: int, question: str) -> str:
        """ask_user: park the run as NEEDS_CLARIFICATION with the browser open until the user answers.

        Waiting time does not count towards max_run_seconds. No answer within approval_timeout_seconds
        fails the run with CLARIFICATION_EXPIRED; cancel is honoured while waiting.
        """
        control: RunControl = getattr(ctx, "_control", None) or RunControl()
        control.answer, control.awaiting_answer = None, True
        control.answer_ready.clear()

        def _park(s: Any) -> None:
            run = s.get(Run, ctx.run_id)
            run.status = "NEEDS_CLARIFICATION"
            run.failure_message = question
            audit.record(s, action="RUN_NEEDS_CLARIFICATION", entity_type="run", entity_id=ctx.run_id,
                         actor_type="AGENT", run_id=ctx.run_id, detail={"question": question, "action_id": action_id})
        self.db.run(_park)
        self.deps.events.publish(ctx.run_id, "run.status",
                                 {"status": "NEEDS_CLARIFICATION", "question": question, "during_run": True})
        ctx.clock.pause()
        try:
            await asyncio.wait_for(control.answer_ready.wait(), float(ctx.limits["approval_timeout_seconds"]))
        except TimeoutError as exc:
            raise FatalAgentError("Nobody answered the agent's question in time.",
                                  code="CLARIFICATION_EXPIRED") from exc
        finally:
            control.awaiting_answer = False
            ctx.clock.resume()
        self._checkpoint_cancel(control)
        self.db.run(lambda s: s.execute(update(Run).where(Run.id == ctx.run_id).values(failure_message=None)))
        self._set_status(ctx.run_id, "RUNNING")
        return control.answer or ""

    def _checkpoint_cancel(self, control: RunControl) -> None:
        if control.cancel.is_set():
            raise RunCancelled()

    async def _checkpoint(self, ctx: RunContext, control: RunControl) -> None:
        self._checkpoint_cancel(control)
        if control.pause_requested:
            self._set_status(ctx.run_id, "PAUSED")
            ctx.clock.pause()
            await control.unpaused.wait()
            ctx.clock.resume()
            self._checkpoint_cancel(control)
            self._set_status(ctx.run_id, "RUNNING")
        run = self._run(ctx.run_id)
        usage = policy.Usage(actions=run.action_count, llm_calls=run.llm_call_count, retries=run.retry_count,
                             replans=run.replan_count, elapsed_s=ctx.clock.elapsed)
        hit = policy.check_limits(usage, ctx.limits)
        if hit:
            raise LimitReached(f"Limit reached: {hit[1]} ({ctx.limits[hit[1]]}).", code=hit[0])

    # ================================================================== persistence helpers
    def _run(self, run_id: int) -> Run:
        return self.db.run(lambda s: must_get(s, Run, run_id))

    def _set_status(self, run_id: int, status: str, started: bool = False) -> None:
        def _u(s: Any) -> None:
            run = s.get(Run, run_id)
            run.status = status
            if started and run.started_at is None:
                run.started_at = now_iso()
        self.db.run(_u)
        self.deps.events.publish(run_id, "run.status", {"status": status})

    def _finish(self, run_id: int, status: str, code: str | None = None, message: str | None = None,
                outcome_summary: str | None = None) -> None:
        def _f(s: Any) -> None:
            run = s.get(Run, run_id)
            run.status = status
            run.failure_code = code
            run.failure_message = message
            if outcome_summary:
                run.outcome_summary = outcome_summary
            run.finished_at = now_iso()
            s.execute(update(PlanStep).where(PlanStep.run_id == run_id, PlanStep.status == "RUNNING")
                      .values(status="FAILED" if status != "SUCCEEDED" else "SUCCEEDED", finished_at=now_iso()))
            s.execute(update(PlanStep).where(PlanStep.run_id == run_id, PlanStep.status == "PENDING")
                      .values(status="SKIPPED"))
            s.execute(update(Action).where(Action.run_id == run_id,
                                           Action.status.in_(("PROPOSED", "EXECUTING", "AWAITING_APPROVAL")))
                      .values(status="FAILED", error_type=code or "RUN_ENDED", finished_at=now_iso()))
            audit.record(s, action=f"RUN_{status}", entity_type="run", entity_id=run_id, actor_type="SYSTEM",
                         run_id=run_id, detail={"failure_code": code, "message": message})
        self.db.run(_f)
        self.deps.events.publish(run_id, "run.status", {"status": status, "failure_code": code,
                                                        "failure_message": message,
                                                        "outcome_summary": outcome_summary})

    def _mark_step(self, step_id: int, status: str, note: str | None = None) -> None:
        def _u(s: Any) -> None:
            st = s.get(PlanStep, step_id)
            st.status = status
            if note is not None:
                st.result_note = note
            if status == "RUNNING":
                st.started_at = now_iso()
            elif status in ("SUCCEEDED", "FAILED", "SKIPPED", "SUPERSEDED"):
                st.finished_at = now_iso()
        self.db.run(_u)

    def _insert_action(self, run_id: int, step_id: int, call: validator.NormalisedCall, obs: Observation,
                       target: dict[str, Any] | None, attempt: int, retry_of: int | None,
                       level: str | None) -> tuple[int, int]:
        def _ins(s: Any) -> tuple[int, int]:
            seq = (s.scalar(select(Action.seq).where(Action.run_id == run_id).order_by(Action.seq.desc())
                            .limit(1)) or 0) + 1
            a = Action(run_id=run_id, plan_step_id=step_id, seq=seq, tool_name=call.tool,
                       args_json=json.dumps(call.args, ensure_ascii=False),  # placeholders only (BR-4)
                       model_reasoning=call.reasoning or None,
                       target_json=json.dumps(target) if target else None,
                       url_before=obs.url, state_hash_before=obs.state_hash, status="PROPOSED",
                       attempt=attempt, retry_of_action_id=retry_of, recovery_level=level, created_at=now_iso())
            s.add(a)
            s.flush()
            audit.record(s, action="ACTION_PROPOSED", entity_type="action", entity_id=a.id, actor_type="AGENT",
                         run_id=run_id, detail={"seq": seq, "tool": call.tool, "args": call.args})
            return a.id, seq
        return self.db.run(_ins)

    def _update_action(self, action_id: int, **values: Any) -> None:
        # BR-4: page URLs, error texts and results can carry a typed secret; their columns redact it (models/safe.py)
        self.db.run(lambda s: s.execute(update(Action).where(Action.id == action_id).values(**values)))

    def _record_step_verification(self, action_id: int, verdict: verifier.StepVerdict) -> None:
        payload = [c.as_dict() for c in verdict.checks] + [
            {"check": "step_verification", "passed": verdict.met, "detail": verdict.method}]
        self._update_action(action_id, verification_json=json.dumps(payload))

    def _audit_action(self, run_id: int, action_id: int, what: str, detail: dict[str, Any]) -> None:
        self.db.run(lambda s: audit.record(s, action=what, entity_type="action", entity_id=action_id,
                                           actor_type="SYSTEM", run_id=run_id, detail=detail))

    def _plan_view(self, run_id: int) -> list[dict[str, Any]]:
        return [{"step_no": s.step_no, "description": s.description, "status": s.status}
                for s in self._current_steps(run_id)]

    def _recent_actions(self, run_id: int) -> list[dict[str, Any]]:
        def _q(s: Any) -> list[dict[str, Any]]:
            rows = list(s.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq.desc())
                                  .limit(actor.RECENT_WINDOW)))
            return [{"seq": a.seq, "tool": a.tool_name, "args": json.loads(a.args_json), "status": a.status,
                     "error": a.error_message} for a in reversed(rows)]
        return self.db.run(_q)

    async def _password_shown_in(self, ctx: RunContext) -> str:
        """Where a password this run typed can be read, for example after "Show password" (D40): "page", "frames" (an
        embedded frame) or "". The page's text is compared here: the password itself is never sent to the page. What
        cannot be read counts as showing it; a frame that has not loaded yet is an ordinary case of that."""
        if not ctx.typed_passwords or ctx.session is None:
            return ""
        main = ctx.session.page.main_frame

        async def shows(frame: Any, wait_s: float) -> bool:
            try:
                text = await asyncio.wait_for(frame.evaluate(_VISIBLE_TEXT_JS), wait_s)
            except Exception as exc:  # noqa: BLE001 - see above
                log.debug("could not read a frame before a screenshot", extra={"error": str(exc)})
                return True
            return any(contains(text, p) for p in ctx.typed_passwords)

        if await shows(main, 5):
            return "page"
        frames = [f for f in ctx.session.page.frames if f != main]
        return "frames" if any(await asyncio.gather(*(shows(f, 0.5) for f in frames))) else ""

    async def _screenshot(self, ctx: RunContext, action_id: int, error: bool = False, kind: str | None = None,
                          outline: str | None = None) -> int | None:
        assert ctx.session is not None
        kind = kind or ("ERROR_SCREENSHOT" if error else "SCREENSHOT")
        page = ctx.session.page
        if ctx.session.pending_dialog is not None:
            return None  # the page is blocked by a JS dialog; cannot render
        shown = await self._password_shown_in(ctx)
        if shown == "page":
            log.warning("screenshot skipped: a stored password is visible on the page")
            return None
        mask = [page.locator("input[type=password]")]
        if shown == "frames":
            mask.append(page.locator("iframe, frame, object, embed"))
        try:
            if outline:
                await page.evaluate("id => { const el = document.querySelector(`[data-ap-id=\"${id}\"]`);"
                                    " if (el) { el.dataset.apOutline = el.style.outline; "
                                    "el.style.outline = '3px solid #d93f0b'; } }", outline)
            png = await page.screenshot(type="png", mask=mask,
                                        timeout=10000)
            if outline:
                await page.evaluate("id => { const el = document.querySelector(`[data-ap-id=\"${id}\"]`);"
                                    " if (el) el.style.outline = el.dataset.apOutline || ''; }", outline)
        except Exception as exc:  # noqa: BLE001 - a screenshot failure must not fail the action
            log.warning("screenshot failed", extra={"error": str(exc)})
            return None
        if await self._password_shown_in(ctx) not in ("", shown):  # it appeared while the picture was taken
            log.warning("screenshot discarded: a stored password is visible on the page")
            return None
        prev = ctx.action_id
        ctx.action_id = action_id
        try:
            seq = self.db.run(lambda s: must_get(s, Action, action_id).seq)
            return ctx.save_artifact(kind=kind, name=f"{seq:03d}_{kind.lower()}.png", content=png,
                                     mime_type="image/png", meta={"url": page.url})
        finally:
            ctx.action_id = prev

    async def _close_session(self, ctx: RunContext) -> None:
        assert ctx.session is not None
        try:
            if ctx.settings.get("record_trace"):
                trace = ctx.dir / "trace" / "trace.zip"
                trace.parent.mkdir(parents=True, exist_ok=True)
                await ctx.session.context.tracing.stop(path=str(trace))
                ctx.save_artifact(kind="TRACE", name="trace.zip", path=trace, mime_type="application/zip")
        except Exception:  # noqa: BLE001
            log.warning("trace could not be saved")
        await ctx.session.close()

    # ------------------------------------------------------------------ public helpers (run manager)
    def finish_run(self, run_id: int, status: str, code: str | None = None, message: str | None = None) -> None:
        """Close a run that is not (or no longer) executing in this loop."""
        self._finish(run_id, status, code=code, message=message)

    def store_plan(self, run_id: int, result: planner.PlanResult, reason: str, detail: str | None) -> int:
        return self._store_plan(run_id, result, reason, detail)

    def _outcome_summary(self, ctx: RunContext | None) -> str | None:
        if ctx is None:
            return None
        parts: list[str] = []
        fitting = self._fitting_summaries(ctx)
        if fitting:  # a summary of other data (one page, unfiltered rows) is no answer (D57)
            parts.append(fitting[-1]["summary"])
            # An answer a step verified stays the answer: a summary never replaces it (D57, chaos run 21).
            parts += [a for final, a in ctx.answers if final and not hints.values_in(a) <= hints.values_in(
                fitting[-1]["summary"])]
        elif ctx.answers:
            parts.append(" ".join([a for final, a in ctx.answers if final] or [ctx.answers[-1][1]]))
        def named(f: dict[str, Any]) -> str:
            return f"{f['name']}" + (f" ({f['rows']} rows)" if f.get("rows") is not None else "")

        wrong = {f["artifact_id"]: why for f in ctx.files for why in [self._misfit(ctx, f.get("data_ref"))] if why}
        files = list(dict.fromkeys(named(f) for f in ctx.files if f["artifact_id"] not in wrong))
        if files:
            parts.append("Files produced: " + ", ".join(files) + ".")
        if wrong:  # kept as evidence, never passed off as a result (D57)
            # Without names, row counts or reasons (D58): "pending_orders.csv (30 rows)" in the answer read as a
            # second count of the pending orders. The steps and the run's files name each one and say why.
            n = len(wrong)
            count = {1: "One other file", 2: "Two other files", 3: "Three other files"}.get(n, f"{n} other files")
            parts.append(f"{count} saved during the run {'is' if n == 1 else 'are'} not what the task asks; "
                         f"{'it is' if n == 1 else 'they are'} kept as evidence, and the steps say why.")
        return " ".join(parts) or None


PROMPT = PROMPT_VERSION  # re-export for run creation
