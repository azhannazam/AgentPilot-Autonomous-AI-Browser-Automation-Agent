"""Regression tests for the first real-model evaluation (2026-12-14, 0 of 7 passed): sign-ins split into several
steps (D38), blocked writes that left the browser on an error page (D39), the stored password typed into other
fields (D40), and links to the page that is already open (D41). Scripted model, real Chromium, demo site."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes.scripted_llm import el, login_actions
from sqlalchemy import select

from app.agent import policy
from app.agent.llm.scripted import ScriptedLLM
from app.models import Action, Approval, PlanStep, Run
from app.services.runs import create_run

ORDERS_STEP = {"description": "Open the orders page", "success_criteria": "on /orders",
               "expected_check": {"type": "url_contains", "value": "/orders"}}
STOP = {"tool": "give_up", "args": {"reason": "stop"}}


def step(description: str, check: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"description": description, "success_criteria": "done", "expected_check": check}


async def execute(h: Any, db: Any, admin: Any, demo: str) -> tuple[str, Run, list[PlanStep], list[Action]]:
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="x", model_name="m", start_url=demo,
                                      credential_name="demo"))
    status = await h.run(run.id)
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.id))))
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))))
    for a in acts:
        print(a.seq, a.tool_name, a.args_json[:70], a.status, a.error_type, (a.error_message or "")[:120], a.url_after)
    return status, db.run(lambda s: s.get(Run, run.id)), steps, acts


def script(steps: list[dict[str, Any]], actions: list[dict[str, Any]]) -> ScriptedLLM:
    return ScriptedLLM({"plans": [{"kind": "plan", "understanding": "u", "steps": steps}], "actions": actions})


def orders_click() -> dict[str, Any]:
    return {"tool": "click", "args": {"element_id": el("link", "Orders")}}


# ------------------------------------------------------------------------------------ D38: split sign-in steps
async def test_split_sign_in_steps_are_done_after_one_sign_in(demo, make_harness, db, admin) -> None:
    """Runs 2-5 and 7: the model signed in during step 1, then "Enter the test account username" started over."""
    llm = script([step("Navigate to the demo shop login page."), step("Enter the test account username."),
                  step("Enter the test account password."), step("Click the login button."), ORDERS_STEP],
                 [*login_actions(demo), orders_click()])
    status, run, steps, acts = await execute(make_harness(llm), db, admin, demo)
    assert status == "SUCCEEDED", (run.failure_code, run.failure_message)
    assert [s.status for s in steps] == ["SUCCEEDED"] * 5
    assert all("already signed in" in (s.result_note or "") for s in steps[1:4])
    assert len(acts) == 5  # nothing was typed or clicked twice


async def test_credential_entry_step_completes_when_the_sign_in_happens_in_it(demo, make_harness, db, admin) -> None:
    llm = script([step("Open the demo shop", {"type": "url_contains", "value": "/login"}),
                  step("Enter the test account credentials"), step("Click the Sign in button"), ORDERS_STEP],
                 [*login_actions(demo), orders_click()])
    status, run, steps, _ = await execute(make_harness(llm), db, admin, demo)
    assert status == "SUCCEEDED", (run.failure_code, run.failure_message)
    assert "sign-in form is gone" in steps[1].result_note and "already signed in" in steps[2].result_note


async def test_typed_but_not_submitted_password_does_not_complete_the_step(demo, make_harness, db, admin) -> None:
    """The form is gone because the model left the page, not because it signed in."""
    llm = script([step("Open the demo shop", {"type": "url_contains", "value": "/fixtures/many"}),
                  step("Enter the test account password"), ORDERS_STEP],
                 [*login_actions(demo)[:3], {"tool": "navigate", "args": {"url": f"{demo}/fixtures/many"}}, STOP])
    status, run, steps, _ = await execute(make_harness(llm), db, admin, demo)
    assert status == "FAILED" and run.failure_code == "AGENT_GAVE_UP"
    assert steps[1].status == "FAILED"  # it started, and was not treated as done


async def test_rejected_sign_in_does_not_complete_credential_steps(demo, make_harness, db, admin) -> None:
    bad = [login_actions(demo)[0], login_actions(demo)[1], login_actions(demo)[2],
           {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "wrong"}},
           login_actions(demo)[3], STOP]
    llm = script([step("Open the demo shop", {"type": "url_contains", "value": "/login"}),
                  step("Enter the test account credentials"), ORDERS_STEP], bad)
    status, _, steps, acts = await execute(make_harness(llm), db, admin, demo)
    assert status == "FAILED" and steps[1].status == "FAILED"
    assert any(a.error_type == "LOGIN_REJECTED" for a in acts)


# ------------------------------------------------------------------- D39: blocked writes and the previous page
LOG_OUT = {"tool": "click", "args": {"element_id": el("button", "Log out")}, "keep": True}


async def test_log_out_asks_a_person_and_a_refusal_changes_nothing(demo, make_harness, db, admin) -> None:
    llm = script([step("Log in"), step("Do something"), ORDERS_STEP], [*login_actions(demo), LOG_OUT, STOP])
    h = make_harness(llm)
    h.approval_policy = lambda reasons: "approve" if reasons == ["CREDENTIAL_ENTRY"] else "reject"
    _, _, _, acts = await execute(h, db, admin, demo)
    out = acts[4]
    assert (out.status, out.error_type) == ("REJECTED", "APPROVAL_REJECTED")
    assert json.loads(out.sensitivity_reasons_json) == ["FORM_SUBMIT"]
    assert acts[5].url_before == f"{demo}/"


async def test_after_an_approved_log_out_the_next_sign_in_step_is_real_work(demo, make_harness, db, admin) -> None:
    llm = script([step("Log in"), step("End the session", {"type": "url_contains", "value": "/login"}),
                  step("Enter the test account credentials"), ORDERS_STEP],
                 [*login_actions(demo), LOG_OUT, *login_actions(demo)[1:], orders_click()])
    status, run, steps, acts = await execute(make_harness(llm), db, admin, demo)
    assert status == "SUCCEEDED", (run.failure_code, run.failure_message)
    assert sum(1 for a in acts if a.plan_step_id == steps[2].id) == 3  # typed and submitted again


async def test_blocked_write_returns_to_the_previous_page(demo, make_harness, db, admin, monkeypatch) -> None:
    """Runs 3, 4 and 7: the write guard blocks the POST and the agent keeps its place. The policy rule is switched
    off here to show that the guard alone still stops the request (the user stays signed in)."""
    monkeypatch.setattr(policy, "_sends_data", lambda form: False)
    llm = script([step("Log in"), step("Do something"), ORDERS_STEP],
                 [*login_actions(demo), {"tool": "navigate", "args": {"url": f"{demo}/customers?q=a&page=2"}},
                  LOG_OUT, LOG_OUT, STOP])
    _, run, _, acts = await execute(make_harness(llm), db, admin, demo)
    outs = [a for a in acts if a.tool_name == "click" and "Log out" in (a.target_json or "")]
    assert [a.error_type for a in outs] == ["WRITE_BLOCKED", "WRITE_BLOCKED"]
    assert all(a.url_after == f"{demo}/customers?q=a&page=2" for a in outs)
    assert "back on the previous page" in outs[0].error_message
    approvals = db.run(lambda s: list(s.scalars(select(Approval).where(Approval.run_id == run.id))))
    assert len(approvals) == 1  # only the credential entry


# ------------------------------------------------------------------------- D41: a link to the page already open
async def test_link_to_the_open_page_is_not_a_failure(demo, make_harness, db, admin) -> None:
    """Run 4: nine clicks on "Customers" while on /customers used up every replan."""
    customers = {"tool": "click", "args": {"element_id": el("link", "Customers")}, "keep": True}
    llm = script([step("Log in"), step("Open the customers page"), step("Report")],
                 [*login_actions(demo), customers, customers,
                  {"tool": "step_done", "args": {"evidence": "on the customers page"}, "keep": True}, STOP])
    _, _, steps, acts = await execute(make_harness(llm), db, admin, demo)
    again = acts[5]
    assert again.status == "SUCCEEDED" and "already open" in json.loads(again.result_json)["note"]
    assert "already open" in json.dumps(llm.requests[-3].context["observation"]["last_action_result"]) or \
        any("already open" in json.dumps(r.context.get("observation", {})) for r in llm.requests)
    assert steps[1].status == "SUCCEEDED"


async def test_clicking_the_open_page_forever_is_a_loop(demo, make_harness, db, admin) -> None:
    """Element ids change with every reload; the loop detector must see through that."""
    customers = {"tool": "click", "args": {"element_id": el("link", "Customers")}, "keep": True}
    llm = ScriptedLLM({"plans": [
        {"kind": "plan", "understanding": "u", "steps": [step("Log in"), step("Look around"), ORDERS_STEP]},
        {"kind": "plan", "understanding": "u", "steps": [ORDERS_STEP]}],
        "actions": [*login_actions(demo), customers, customers, customers, customers, orders_click()]})
    status, run, steps, acts = await execute(make_harness(llm), db, admin, demo)
    assert status == "SUCCEEDED", (run.failure_code, run.failure_message)
    assert run.replan_count == 1 and steps[1].result_note.startswith("LOOP_DETECTED")
    ids = {json.loads(a.args_json)["element_id"] for a in acts if "Customers" in (a.target_json or "")}
    assert len(ids) > 1  # the premise: the ids really differ


# ---------------------------------------------------------------- D40: the password only goes in password fields
@pytest.mark.parametrize("press_enter", [False, True])
async def test_password_is_never_typed_into_a_search_box(demo, make_harness, db, admin, settings, press_enter) -> None:
    """Run 5: with the credential already approved, the model typed the password into "Search customers"."""
    from invariants import assert_secret_nowhere
    args = {"element_id": el("searchbox", "Search customers"), "text": "{{cred:demo.password}}"}
    llm = script([step("Log in"), step("Search"), step("Report")],
                 [*login_actions(demo), {"tool": "navigate", "args": {"url": f"{demo}/customers"}},
                  {"tool": "type_text", "args": {**args, **({"press_enter": True} if press_enter else {})}}, STOP])
    _, _, _, acts = await execute(make_harness(llm), db, admin, demo)
    typed = acts[5]
    assert typed.status == "INVALID" and "not a password field" in typed.error_message
    assert_secret_nowhere(db, settings.resolved_data_dir, "demo-password-123")


async def test_sign_in_that_hits_a_network_error_is_not_a_sign_in(demo, make_harness, db, admin, monkeypatch) -> None:
    """The submit ends on the browser's error page: no sign-in form there, but nobody signed in either."""
    from app.agent import loop as loop_module
    real = loop_module.new_isolated_session

    async def broken(**kw: Any) -> Any:
        session = await real(**kw)

        async def abort(route: Any) -> None:
            await (route.abort("connectionreset") if route.request.method == "POST" else route.fallback())
        await session.context.route("**/login", abort)
        return session

    llm = script([step("Open the demo shop", {"type": "url_contains", "value": "/fixtures/many"}),
                  step("Enter the test account username"), ORDERS_STEP],
                 [*login_actions(demo), {"tool": "navigate", "args": {"url": f"{demo}/fixtures/many"}}, STOP])
    h = make_harness(llm)
    h.deps.session_factory = broken
    status, _, steps, acts = await execute(h, db, admin, demo)
    assert acts[3].url_after.startswith("chrome-error:")  # the premise
    assert status == "FAILED" and steps[1].status == "FAILED"
