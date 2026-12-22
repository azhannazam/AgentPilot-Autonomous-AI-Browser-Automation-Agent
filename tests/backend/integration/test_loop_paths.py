"""Agent loop paths with the scripted LLM: BR-3, invalid calls, limits, alternative export path."""

from __future__ import annotations

import json
from typing import Any

from fakes.scripted_llm import REFERENCE_INSTRUCTION, el, reference_plan
from sqlalchemy import select, update

from app.agent.llm.scripted import ScriptedLLM
from app.models import Action, Approval, Artifact, PlanStep, Run
from app.services.runs import create_run


def make_run(db: Any, admin: Any, demo: str, instruction: str = REFERENCE_INSTRUCTION) -> int:
    return db.run(lambda s: create_run(s, user_id=admin.id, instruction=instruction, model_name="scripted",
                                       start_url=demo, credential_name="demo")).id


def plan(*steps: tuple[str, str]) -> dict[str, Any]:
    return {"kind": "plan", "steps": [{"description": d, "success_criteria": c} for d, c in steps]}


THREE = plan(("Open the login page", "Login form visible"), ("Log in", "Signed in"), ("Stop", "Done"))
LOGIN = [
    {"tool": "navigate", "args": {"url": "{demo}/login"}},
    {"tool": "step_done", "args": {"evidence": "form"}},
    {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
]


def actions(demo: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return json.loads(json.dumps(items).replace("{demo}", demo))


async def test_rejected_credential_approval_never_reaches_browser(demo, make_harness, db, admin) -> None:
    """BR-3: a REJECTED approval means the action is not executed; the agent must stop or re-route."""
    llm = ScriptedLLM({"plans": [THREE], "actions": actions(demo, LOGIN) + [
        {"tool": "give_up", "args": {"reason": "The human refused the login."}}]})
    h = make_harness(llm)
    h.approval_policy = "reject"
    run_id = make_run(db, admin, demo)
    assert await h.run(run_id) == "FAILED"
    run = db.run(lambda s: s.get(Run, run_id))
    assert run.failure_code == "AGENT_GAVE_UP"
    typed = db.run(lambda s: s.scalars(select(Action).where(Action.run_id == run_id,
                                                            Action.tool_name == "type_text")).one())
    assert typed.status == "REJECTED" and typed.is_sensitive == 1 and typed.duration_ms is None
    ap = db.run(lambda s: s.scalars(select(Approval).where(Approval.run_id == run_id)).one())
    assert ap.status == "REJECTED" and ap.decided_by == admin.id


async def test_approval_expiry_fails_run(demo, make_harness, db, admin) -> None:
    llm = ScriptedLLM({"plans": [THREE], "actions": actions(demo, LOGIN)})
    h = make_harness(llm)
    h.approval_policy = "ignore"
    run_id = make_run(db, admin, demo)
    db.run(lambda s: s.execute(update(Run).where(Run.id == run_id).values(
        limits_json=json.dumps({**json.loads(s.get(Run, run_id).limits_json), "approval_timeout_seconds": 1}))))
    assert await h.run(run_id) == "FAILED"
    run = db.run(lambda s: s.get(Run, run_id))
    assert run.failure_code == "APPROVAL_EXPIRED"
    assert db.run(lambda s: s.scalars(select(Approval).where(Approval.run_id == run_id)).one().status) == "EXPIRED"


async def test_three_invalid_calls_fail_run(demo, make_harness, db, admin) -> None:
    # Malformed calls (bad arguments). Stale element ids escalate to a replan instead (test_phase2_agent).
    bad = {"tool": "click", "args": {"element": "e1"}}
    llm = ScriptedLLM({"plans": [THREE], "actions": [bad, bad, bad]})
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    assert await h.run(run_id) == "FAILED"
    assert db.run(lambda s: s.get(Run, run_id).failure_code) == "LLM_INVALID_OUTPUT"
    statuses = db.run(lambda s: [a.status for a in s.scalars(select(Action).where(Action.run_id == run_id))])
    assert statuses == ["INVALID"] * 3


async def test_no_tool_call_repaired_then_fails(demo, make_harness, db, admin) -> None:
    llm = ScriptedLLM({"plans": [THREE], "actions": [{"$no_tool_call": True}] * 3})
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    assert await h.run(run_id) == "FAILED"
    assert db.run(lambda s: s.get(Run, run_id).failure_code) == "LLM_INVALID_OUTPUT"


async def test_off_list_navigation_blocked_then_agent_continues(demo, make_harness, db, admin) -> None:
    llm = ScriptedLLM({"plans": [THREE], "actions": actions(demo, [
        {"tool": "navigate", "args": {"url": "https://evil.example.com/"}},
        {"tool": "give_up", "args": {"reason": "blocked"}}])})
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    await h.run(run_id)
    a = db.run(lambda s: s.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq)).first())
    assert a.status == "BLOCKED" and a.error_type == "DOMAIN_NOT_ALLOWED"
    # the model was told about the refusal on the next turn
    assert any("refused" in n for n in llm.requests[-1].context["notes"])


async def test_max_actions_limit(demo, make_harness, db, admin) -> None:
    nav = {"tool": "navigate", "args": {"url": f"{demo}/login"}}
    llm = ScriptedLLM({"plans": [THREE], "actions": [nav, {"tool": "navigate", "args": {"url": f"{demo}/"}}] * 5})
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    db.run(lambda s: s.execute(update(Run).where(Run.id == run_id).values(
        limits_json=json.dumps({**json.loads(s.get(Run, run_id).limits_json), "max_actions_per_run": 3}))))
    assert await h.run(run_id) == "FAILED"
    run = db.run(lambda s: s.get(Run, run_id))
    assert run.failure_code == "MAX_ACTIONS" and run.action_count == 3


async def test_extract_and_save_csv_alternative_path(demo, make_harness, db, admin, settings) -> None:
    """Q6: export by extract_table(all_pages) + save_csv instead of the site's button."""
    acts = actions(demo, [
        {"tool": "navigate", "args": {"url": "{demo}/login"}},
        {"tool": "step_done", "args": {"evidence": "form"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
        {"tool": "step_done", "args": {"evidence": "signed in"}},
        {"tool": "navigate", "args": {"url": "{demo}/orders?status=Pending"}},
        {"tool": "step_done", "args": {"evidence": "filtered"}},
        {"tool": "extract_table", "args": {"element_id": el("table", "Orders"), "all_pages": True}},
        {"tool": "save_csv", "args": {"data_ref": "d1", "filename": "pending_orders.csv"}},
        {"tool": "step_done", "args": {"evidence": "saved"}},
        {"tool": "summarise_data", "args": {"data_ref": "d1"}},
        {"tool": "step_done", "args": {"evidence": "summary"}},
    ])
    llm = ScriptedLLM({"plans": [reference_plan()], "actions": acts,
                       "summaries": ["There are 99 pending orders."]})  # wrong number -> rejected
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    assert await h.run(run_id) == "SUCCEEDED", db.run(lambda s: s.get(Run, run_id).failure_message)
    art = db.run(lambda s: s.scalars(select(Artifact).where(Artifact.run_id == run_id, Artifact.kind == "CSV")).one())
    assert art.name == "pending_orders.csv" and json.loads(art.meta_json)["rows"] == 7
    run = db.run(lambda s: s.get(Run, run_id))
    assert "99" not in run.outcome_summary and "7" in run.outcome_summary  # regenerated from facts
    steps = db.run(lambda s: [st.status for st in s.scalars(select(PlanStep).where(PlanStep.run_id == run_id))])
    assert steps == ["SUCCEEDED"] * 5


async def test_failed_step_verification_feeds_back(demo, make_harness, db, admin) -> None:
    """A step_done claim that fails deterministic verification is rejected and the step continues."""
    p = {"kind": "plan", "steps": [
        {"description": "Open the orders page", "success_criteria": "URL contains /orders",
         "expected_check": {"type": "url_contains", "value": "/orders"}},
        {"description": "b", "success_criteria": "b"}, {"description": "c", "success_criteria": "c"}]}
    llm = ScriptedLLM({"plans": [p], "actions": actions(demo, [
        {"tool": "navigate", "args": {"url": "{demo}/login"}},
        {"tool": "step_done", "args": {"evidence": "I think so"}},
        {"tool": "give_up", "args": {"reason": "stop"}}])})
    h = make_harness(llm)
    run_id = make_run(db, admin, demo)
    await h.run(run_id)
    done = db.run(lambda s: s.scalars(select(Action).where(Action.run_id == run_id,
                                                           Action.tool_name == "step_done")).one())
    checks = json.loads(done.verification_json)
    assert checks[0]["check"] == "url_contains" and checks[0]["passed"] is False
    assert any("NOT complete" in n for n in llm.requests[-1].context["notes"])
