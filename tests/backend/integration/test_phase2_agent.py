"""Phase 2 agent behaviour: LLM timeout mapping and deterministic step auto-completion (deviation D11)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes.scripted_llm import SIMPLE_INSTRUCTION, simple_script
from sqlalchemy import select

from app.agent.llm.base import LLMRequest, LLMResponse
from app.agent.llm.gateway import LLMGateway
from app.agent.llm.ollama import LLMTimeout
from app.agent.llm.scripted import ScriptedLLM
from app.errors import FatalAgentError
from app.models import Action, LLMCall, PlanStep, Run
from app.services import settings as settings_service
from app.services.runs import create_run


class TimeoutLLM(ScriptedLLM):
    timeout_s = 120.0

    async def chat(self, request: LLMRequest) -> LLMResponse:
        raise LLMTimeout("Ollama did not answer within 120 s (ReadTimeout).")


async def test_second_llm_timeout_fails_with_llm_timeout_code(db, admin) -> None:
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m"))
    gw = LLMGateway(db, TimeoutLLM({}), "test")
    with pytest.raises(FatalAgentError) as ei:
        await gw.call(run.id, LLMRequest(purpose="PLAN", messages=[]), max_calls=10)
    assert ei.value.code == "LLM_TIMEOUT" and "LLM_TIMEOUT_SECONDS" in ei.value.message
    calls = db.run(lambda s: list(s.scalars(select(LLMCall).where(LLMCall.run_id == run.id))))
    assert [c.status for c in calls] == ["TIMEOUT", "TIMEOUT"]  # retried exactly once (spec 9.7)


async def test_run_with_llm_timeout_ends_failed_not_internal_error(demo, make_harness, db, admin) -> None:
    h = make_harness(TimeoutLLM({}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m", start_url=demo))
    assert await h.run(run.id) == "FAILED"
    final = db.run(lambda s: s.get(Run, run.id))
    assert final.failure_code == "LLM_TIMEOUT"


async def test_steps_auto_complete_without_step_done(demo, make_harness, db, admin) -> None:
    # Script WITHOUT any step_done: each url_contains check turns true right after the navigation.
    script = simple_script(demo)
    script["actions"] = [a for a in script["actions"] if a["tool"] != "step_done"]
    h = make_harness(ScriptedLLM(script))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=SIMPLE_INSTRUCTION, model_name="m",
                                      start_url=demo))
    assert await h.run(run.id) == "SUCCEEDED"
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.step_no))))
    assert [st.status for st in steps] == ["SUCCEEDED"] * 3
    assert all((st.result_note or "").startswith("auto_deterministic") for st in steps)
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))))
    assert [a.tool_name for a in acts] == ["navigate"] * 3
    checks = json.loads(acts[0].verification_json)
    assert {"check": "step_verification", "passed": True, "detail": "auto_deterministic"} in checks
    assert any(c["check"] == "url_contains" for c in checks)  # the action's own checks are kept too


async def test_check_already_true_at_step_start_needs_step_done(demo, make_harness, db, admin) -> None:
    # Step 2's check (URL contains /login) is already true when step 2 starts, so a successful action
    # in step 2 must NOT complete it: only the model's explicit step_done (verified in code) does.
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Open the login page", "success_criteria": "on /login",
         "expected_check": {"type": "url_contains", "value": "/login"}},
        {"description": "Look at the login page", "success_criteria": "still on /login",
         "expected_check": {"type": "url_contains", "value": "/login"}},
        {"description": "Open the fixture page", "success_criteria": "on /fixtures/many",
         "expected_check": {"type": "url_contains", "value": "/fixtures/many"}},
    ]}
    actions: list[dict[str, Any]] = [
        {"tool": "navigate", "args": {"url": f"{demo}/login"}},
        {"tool": "wait_for", "args": {"text": "Sign in"}, "keep": True},  # step 2: check already true
        {"tool": "step_done", "args": {"evidence": "on login"}, "keep": True},
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/many"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [plan], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="three steps", model_name="m",
                                      start_url=demo))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.step_no))))
    assert steps[1].result_note.startswith("deterministic")  # completed by the explicit step_done
    assert steps[0].result_note.startswith("auto_deterministic")


def test_auto_complete_setting_default_on() -> None:
    assert settings_service.DEFAULTS["auto_complete_steps"] is True


async def test_real_model_run3_shape_completes_without_step_done(demo, make_harness, db, admin) -> None:
    """Regression for real-model UI run #3 (agent-v5): the plan's login step had no expected_check and the
    model never called step_done, so the run stayed on "Log in" and eventually failed. Now:
    * the login step completes when the password form disappears after sign-in (D15);
    * a plain click on a download link is rejected with a hint to use click_and_download.
    """
    from fakes.scripted_llm import el
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Navigate to the demo website.", "success_criteria": "title contains Demo",
         "expected_check": {"type": "url_contains", "value": "/"}},
        {"description": "Log in with the provided test account.", "success_criteria": "a Dashboard link",
         "expected_check": None},
        {"description": "Find all pending orders.", "success_criteria": "rows with Pending status",
         "expected_check": {"type": "table_all_rows_match", "column": "Status", "value": "Pending"}},
        {"description": "Export the pending orders to CSV.", "success_criteria": "A CSV file is downloaded",
         "expected_check": {"type": "artifact_exists", "kind": "CSV", "min_rows": 1}},
        {"description": "Generate a summary of the exported data.", "success_criteria": "A summary text",
         "expected_check": None},
    ]}
    actions: list[dict[str, Any]] = [
        {"tool": "navigate", "args": {"url": demo}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
        {"tool": "click", "args": {"element_id": el("link", "Orders")}},
        {"tool": "select_option", "args": {"element_id": el("combobox", "Status"), "option": "Pending"}},
        {"tool": "click", "args": {"element_id": el("link", "Export CSV")}},  # wrong tool: rejected
        {"tool": "click_and_download", "args": {"element_id": el("link", "Export CSV")}},
        {"tool": "summarise_data", "args": {"data_ref": "d1", "focus": "count and total"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [plan], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="reference", model_name="m",
                                      start_url=demo, credential_name="demo"))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.step_no))))
    assert [st.status for st in steps] == ["SUCCEEDED"] * 5
    assert steps[1].result_note.startswith("auto_builtin: the sign-in form is gone")
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))))
    rejected = [a for a in acts if a.status == "INVALID"]
    assert len(rejected) == 1 and "click_and_download" in (rejected[0].error_message or "")
    assert "2474.28" in (final.outcome_summary or "")


async def test_login_step_after_model_signed_in_early_completes_at_once(demo, make_harness, db, admin) -> None:
    """Regression for real-model UI run #4: the model signed in during step 1 ("Navigate"), so step 2
    ("Log in") started already signed in and the model typed credentials into the Status dropdown."""
    from fakes.scripted_llm import el
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Navigate to the demo website.", "success_criteria": "site open", "expected_check": None},
        {"description": "Log in with the provided test account.", "success_criteria": "signed in",
         "expected_check": None},
        {"description": "Open the orders page.", "success_criteria": "on /orders",
         "expected_check": {"type": "url_contains", "value": "/orders"}},
    ]}
    actions: list[dict[str, Any]] = [
        {"tool": "navigate", "args": {"url": demo}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
        {"tool": "step_done", "args": {"evidence": "signed in"}, "keep": True},  # step 1 claims it all
        {"tool": "click", "args": {"element_id": el("link", "Orders")}},
    ]
    script = {"plans": [plan], "actions": actions, "verify": [{"met": True, "reason": "site open"}]}
    h = make_harness(ScriptedLLM(script))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m",
                                      start_url=demo, credential_name="demo"))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.step_no))))
    assert steps[1].status == "SUCCEEDED" and "already signed in" in (steps[1].result_note or "")
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.plan_step_id == steps[1].id))))
    assert acts == []  # no action was needed (or allowed to go wrong) in the login step


async def test_stale_element_streak_replans_instead_of_failing(demo, make_harness, db, admin) -> None:
    """Regression for real-model UI run #5: after working ahead, the model kept using element ids from a
    page that was no longer shown. Three such calls in a row now escalate to a replan (L4) from the
    current page; malformed calls still fail the run with LLM_INVALID_OUTPUT."""
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Open the login page", "success_criteria": "on /login",
         "expected_check": {"type": "url_contains", "value": "/login"}},
        {"description": "Type into the old form", "success_criteria": "done", "expected_check": None},
        {"description": "Open the login page again", "success_criteria": "on /login",
         "expected_check": {"type": "url_contains", "value": "/login"}},
    ]}
    replan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Open the fixture page", "success_criteria": "on /fixtures/many",
         "expected_check": {"type": "url_contains", "value": "/fixtures/many"}},
    ]}
    stale = {"tool": "click", "args": {"element_id": "e9999"}, "keep": True}
    actions: list[dict[str, Any]] = [
        {"tool": "navigate", "args": {"url": f"{demo}/login"}},
        stale, stale, stale,
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/many"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [plan, replan], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m", start_url=demo))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    assert final.replan_count == 1
    failed = db.run(lambda s: s.scalars(select(PlanStep).where(PlanStep.run_id == run.id,
                                                               PlanStep.status == "FAILED")).one())
    assert failed.result_note.startswith("INVALID_TOOL_CALL")


async def test_malformed_call_streak_still_fails(demo, make_harness, db, admin) -> None:
    step = {"description": "Open the login page", "success_criteria": "on /login",
            "expected_check": {"type": "url_contains", "value": "/login"}}
    plan = {"kind": "plan", "understanding": "u", "steps": [step, step, step]}
    bad = {"tool": "navigate", "args": {"address": "nowhere"}, "keep": True}
    h = make_harness(ScriptedLLM({"plans": [plan], "actions": [bad, bad, bad]}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m", start_url=demo))
    assert await h.run(run.id) == "FAILED"
    assert db.run(lambda s: s.get(Run, run.id)).failure_code == "LLM_INVALID_OUTPUT"
