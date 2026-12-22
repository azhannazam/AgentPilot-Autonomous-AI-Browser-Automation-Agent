"""Spec 13.2 required test cases not covered elsewhere: the recovery ladder end to end (L1, L2, L3, L4, loop),
limits at run level, the run clock, cancel during an action, and the reports and error screenshots every
finished run must have (BR-6, AC-7). Scripted LLM, real demo site, real Chromium."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fakes.scripted_llm import el
from invariants import assert_secret_nowhere, assert_sensitive_actions_were_approved
from sqlalchemy import select, update

from app.agent.context import RunControl
from app.agent.llm.scripted import ScriptedLLM
from app.models import Action, Artifact, Plan, PlanStep, Run
from app.services.reports import generate_reports
from app.services.runs import create_run


def url_step(desc: str, path: str) -> dict[str, Any]:
    return {"description": desc, "success_criteria": f"URL contains {path}",
            "expected_check": {"type": "url_contains", "value": path}}


def plan(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "plan", "understanding": "u", "steps": list(steps)}


class Scenario:
    def __init__(self, demo: str, make_harness: Any, db: Any, admin: Any, settings: Any) -> None:
        self.demo, self.make_harness, self.db, self.admin, self.settings = demo, make_harness, db, admin, settings

    async def run(self, script: dict[str, Any], control: RunControl | None = None, harness: Any = None,
                  **limits: Any) -> tuple[str, Run, list[Action]]:
        h = harness or self.make_harness(ScriptedLLM(script))
        # Reports are written by the run manager's on_finished hook in the app; do the same here (BR-6).
        h.deps.on_finished.append(lambda rid: generate_reports(self.db, self.settings.resolved_data_dir, rid))
        run = self.db.run(lambda s: create_run(s, user_id=self.admin.id, instruction="scenario", model_name="m",
                                               start_url=self.demo, credential_name="demo"))
        if limits:
            def _u(s: Any) -> None:
                r = s.get(Run, run.id)
                s.execute(update(Run).where(Run.id == run.id).values(
                    limits_json=json.dumps({**json.loads(r.limits_json), **limits})))
            self.db.run(_u)
        status = await h.run(run.id, control)
        final = self.db.run(lambda s: s.get(Run, run.id))
        acts = self.db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id)
                                                    .order_by(Action.seq))))
        for a in acts:
            print(a.seq, a.tool_name, a.args_json[:60], a.status, a.error_type, a.recovery_level)
        self.check_common(final)
        return status, final, acts

    def check_common(self, final: Run) -> None:
        """Every finished run: three reports (BR-6); safety invariants (BR-3, BR-4)."""
        kinds = self.db.run(lambda s: {a.kind for a in s.scalars(select(Artifact).where(Artifact.run_id == final.id))})
        assert {"REPORT_JSON", "REPORT_MD", "REPORT_HTML"} <= kinds, kinds
        assert_sensitive_actions_were_approved(self.db, final.id)
        assert_secret_nowhere(self.db, self.settings.resolved_data_dir, "demo-password-123")

    def error_screenshots(self, run_id: int) -> dict[int | None, int]:
        arts = self.db.run(lambda s: list(s.scalars(select(Artifact).where(Artifact.run_id == run_id,
                                                                           Artifact.kind == "ERROR_SCREENSHOT"))))
        return {a.action_id: a.id for a in arts}


def scenario(demo: str, make_harness: Any, db: Any, admin: Any, settings: Any) -> Scenario:
    return Scenario(demo, make_harness, db, admin, settings)


# ------------------------------------------------------------------------------------------------ ladder
async def test_stale_element_recovers_at_l2(demo, make_harness, db, admin, settings) -> None:
    """ELEMENT_NOT_FOUND / STALE_ELEMENT -> L2 re-observes, finds the element again by role+name, succeeds."""
    sc = scenario(demo, make_harness, db, admin, settings)
    script = {"plans": [plan(url_step("Open the page", "/fixtures/stale"),
                             {"description": "Press Continue", "success_criteria": "Continued shown",
                              "expected_check": {"type": "text_visible", "text": "Continued"}},
                             url_step("Open the form page", "/fixtures/form"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/stale"}},
                          {"tool": "click", "args": {"element_id": el("button", "Continue")}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}}]}
    status, final, acts = await sc.run(script, action_timeout_ms=2000)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    clicks = [a for a in acts if a.tool_name == "click"]
    assert clicks[0].status == "FAILED" and clicks[0].error_type in ("TIMEOUT", "STALE_ELEMENT")
    assert clicks[-1].status == "SUCCEEDED" and clicks[-1].recovery_level == "L2_REOBSERVE"
    assert clicks[-1].retry_of_action_id is not None
    assert clicks[0].id in sc.error_screenshots(final.id)  # AC-7: the failure has its screenshot


async def test_timeout_twice_then_success_counts_two_retries(demo, make_harness, db, admin, settings) -> None:
    """TIMEOUT twice then success -> retry_count = 2 and the run succeeds (L1 with backoff)."""
    sc = scenario(demo, make_harness, db, admin, settings)
    url = f"{demo}/fixtures/sluggish?key=t2&slow=2&delay=4"
    script = {"plans": [plan(url_step("Open the sluggish page", "/fixtures/sluggish"),
                             url_step("Open the form page", "/fixtures/form"),
                             url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": url}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/dialog"}}]}
    status, final, acts = await sc.run(script, navigation_timeout_ms=1500)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    first = [a for a in acts if "sluggish" in a.args_json]
    assert [(a.status, a.error_type, a.recovery_level) for a in first] == [
        ("FAILED", "TIMEOUT", None), ("FAILED", "TIMEOUT", "L1_RETRY"), ("SUCCEEDED", None, "L1_RETRY")]
    assert final.retry_count == 2


async def test_failed_verification_then_l3_alternative_succeeds(demo, make_harness, db, admin, settings) -> None:
    """Action ran but its post-condition is false -> L3: the model is asked for a different action -> success."""
    sc = scenario(demo, make_harness, db, admin, settings)
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"),
                             {"description": "Save the preferences", "success_criteria": "Saved shown",
                              "expected_check": {"type": "text_visible", "text": "Saved:"}},
                             url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}},
                          {"tool": "click", "args": {"element_id": el("button", "Preview")}},  # does nothing
                          {"tool": "click", "args": {"element_id": el("button", "Save preferences")}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/dialog"}}]}
    status, final, acts = await sc.run(script)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    preview = next(a for a in acts if a.tool_name == "click" and "Preview" in (a.target_json or ""))
    save = next(a for a in acts if a.tool_name == "click" and "Save preferences" in (a.target_json or ""))
    assert preview.status == "FAILED" and preview.error_type == "VERIFICATION_FAILED"
    assert save.status == "SUCCEEDED" and save.recovery_level == "L3_ALTERNATIVE"
    assert preview.id in sc.error_screenshots(final.id)
    assert save.is_sensitive == 1  # a data form submit waited for approval (FORM_SUBMIT)


async def test_loop_detected_replans_and_supersedes_old_steps(demo, make_harness, db, admin, settings) -> None:
    """Same action x3 in the same state -> loop detected -> L4 replan: plan v2, old steps SUPERSEDED."""
    sc = scenario(demo, make_harness, db, admin, settings)
    preview = {"tool": "click", "args": {"element_id": el("button", "Preview")}, "keep": True}
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"),
                             {"description": "Preview the preferences", "success_criteria": "preview shown",
                              "expected_check": {"type": "text_visible", "text": "Preview of"}},
                             url_step("Open the dialog page", "/fixtures/dialog")),
                        plan(url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}}, preview, preview, preview,
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/dialog"}}]}
    status, final, acts = await sc.run(script)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    assert any(a.error_type == "LOOP_DETECTED" for a in acts)
    plans = db.run(lambda s: list(s.scalars(select(Plan).where(Plan.run_id == final.id).order_by(Plan.version))))
    assert [(p.version, p.reason, p.is_current) for p in plans] == [(1, "INITIAL", 0), (2, "REPLAN", 1)]
    v1 = db.run(lambda s: [st.status for st in s.scalars(select(PlanStep).where(PlanStep.plan_id == plans[0].id)
                                                          .order_by(PlanStep.step_no))])
    assert v1 == ["SUCCEEDED", "FAILED", "SUPERSEDED"]
    assert final.replan_count == 1


async def test_replans_exhausted_fail_with_max_replans(demo, make_harness, db, admin, settings) -> None:
    """Replans exhausted -> FAILED/MAX_REPLANS; the report exists and lists the error screenshots."""
    sc = scenario(demo, make_harness, db, admin, settings)
    stuck = {"description": "Preview the preferences", "success_criteria": "preview shown",
             "expected_check": {"type": "text_visible", "text": "Preview of"}}
    preview = {"tool": "click", "args": {"element_id": el("button", "Preview")}, "keep": True}
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"), stuck,
                             url_step("Open the dialog page", "/fixtures/dialog")), plan(stuck)],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}}] + [preview] * 6}
    status, final, _ = await sc.run(script, max_replans_per_run=1)
    assert status == "FAILED" and final.failure_code in ("MAX_REPLANS", "LOOP_DETECTED")
    # the second loop detection ends the run (spec 9.7) unless the replan limit is hit first
    report = json.loads((settings.resolved_data_dir / db.run(lambda s: s.scalars(
        select(Artifact).where(Artifact.run_id == final.id, Artifact.kind == "REPORT_JSON")).one()).file_path)
        .read_text(encoding="utf-8"))
    assert report["failure"]["code"] == final.failure_code
    assert report["error_screenshots"], "the report lists the error screenshots"


async def test_replan_limit_zero_fails_with_max_replans(demo, make_harness, db, admin, settings) -> None:
    sc = scenario(demo, make_harness, db, admin, settings)
    preview = {"tool": "click", "args": {"element_id": el("button", "Preview")}, "keep": True}
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"),
                             {"description": "Preview the preferences", "success_criteria": "preview shown",
                              "expected_check": {"type": "text_visible", "text": "Preview of"}},
                             url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}}] + [preview] * 3}
    status, final, _ = await sc.run(script, max_replans_per_run=0)
    assert status == "FAILED" and final.failure_code == "MAX_REPLANS"


# ------------------------------------------------------------------------------------------------ limits / clock
async def test_llm_call_limit_stops_the_run(demo, make_harness, db, admin, settings) -> None:
    sc = scenario(demo, make_harness, db, admin, settings)
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"),
                             url_step("Open the dialog page", "/fixtures/dialog"),
                             url_step("Open the stale page", "/fixtures/stale"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/dialog"}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/stale"}}]}
    status, final, _ = await sc.run(script, max_llm_calls_per_run=3)  # 1 plan + 2 actions
    assert status == "FAILED" and final.failure_code == "MAX_LLM_CALLS"


async def test_duration_limit_stops_the_run(demo, make_harness, db, admin, settings) -> None:
    sc = scenario(demo, make_harness, db, admin, settings)
    script = {"plans": [plan(url_step("Open the form page", "/fixtures/form"),
                             {"description": "Wait for a text that never comes", "success_criteria": "x",
                              "expected_check": {"type": "text_visible", "text": "never"}},
                             url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}}]
              + [{"tool": "wait_for", "args": {"text": f"never {i}", "timeout_ms": 2000}} for i in range(6)]}
    status, final, _ = await sc.run(script, max_run_seconds=3)  # two 2 s waits exceed it before L4
    assert status == "FAILED" and final.failure_code == "MAX_DURATION", (final.failure_code, final.failure_message)


async def test_approval_wait_is_not_counted_by_the_run_clock(demo, make_harness, db, admin, settings) -> None:
    """max_run_seconds=10, the human takes 15 s to approve: the run still succeeds (spec 9.8). The work itself takes
    4-6 s here, so the limit leaves margin while the wait alone exceeds it."""
    sc = scenario(demo, make_harness, db, admin, settings)
    h = make_harness(ScriptedLLM({"plans": [plan(
        url_step("Open the login page", "/login"),
        {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
        url_step("Open the orders page", "/orders"))], "actions": [
        {"tool": "navigate", "args": {"url": f"{demo}/login"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
        {"tool": "click", "args": {"element_id": el("link", "Orders")}}]}))
    started: dict[str, float] = {}

    def slow_human(reasons: list[str]) -> str:
        loop_time = asyncio.get_running_loop().time()
        started.setdefault("t", loop_time)
        return "approve" if loop_time - started["t"] >= 15 else "ignore"

    h.approval_policy = slow_human
    status, final, _ = await sc.run({}, harness=h, max_run_seconds=10)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)


# ------------------------------------------------------------------------------------------------ cancel
async def test_cancel_during_action_execution(demo, make_harness, db, admin, settings) -> None:
    """Cancel while a slow action executes: honoured at the next pipeline stage; the run ends CANCELLED with
    its reports (E11)."""
    sc = scenario(demo, make_harness, db, admin, settings)
    control = RunControl()
    script = {"plans": [plan(url_step("Open the sluggish page", "/fixtures/sluggish"),
                             url_step("Open the form page", "/fixtures/form"),
                             url_step("Open the dialog page", "/fixtures/dialog"))],
              "actions": [{"tool": "navigate", "args": {"url": f"{demo}/fixtures/sluggish?key=c1&slow=1&delay=3"}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/form"}},
                          {"tool": "navigate", "args": {"url": f"{demo}/fixtures/dialog"}}]}

    async def cancel_when_executing() -> None:
        while not db.run(lambda s: s.scalar(select(Action.id).where(Action.status == "EXECUTING"))):  # noqa: ASYNC110
            await asyncio.sleep(0.05)  # polls the database the loop writes to; no event to wait on
        control.request_cancel()

    canceller = asyncio.create_task(cancel_when_executing())
    status, final, acts = await sc.run(script, control=control)
    canceller.cancel()
    assert status == "CANCELLED" and final.status == "CANCELLED"
    assert len(acts) == 1  # nothing ran after the cancel
