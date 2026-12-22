"""Phase 3 agent behaviour (spec 9.4, 9.7, 11.1, 12.3, 13.2): ask_user, AUTH_FAILED, chaos-mode recovery,
prompt injection and destructive actions, with the scripted LLM against the real demo site."""

from __future__ import annotations

import json
from typing import Any

from fakes.scripted_llm import SIMPLE_INSTRUCTION, simple_script
from sqlalchemy import select, update

from app.agent.llm.scripted import ScriptedLLM
from app.models import Run
from app.services.runs import create_run


def set_limits(db: Any, run_id: int, **changes: Any) -> None:
    def _u(s: Any) -> None:
        run = s.get(Run, run_id)
        limits = json.loads(run.limits_json)
        limits.update(changes)
        s.execute(update(Run).where(Run.id == run_id).values(limits_json=json.dumps(limits)))
    db.run(_u)


async def test_unanswered_question_expires(demo, make_harness, db, admin) -> None:
    script = simple_script(demo)
    script["actions"].insert(1, {"tool": "ask_user", "args": {"question": "Which one?"}, "keep": True})
    h = make_harness(ScriptedLLM(script))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=SIMPLE_INSTRUCTION, model_name="m",
                                      start_url=demo))
    set_limits(db, run.id, approval_timeout_seconds=0.5)
    assert await h.run(run.id) == "FAILED"
    final = db.run(lambda s: s.get(Run, run.id))
    assert final.failure_code == "CLARIFICATION_EXPIRED"


# ------------------------------------------------------------------------------------------------ AUTH_FAILED
LOGIN_PLAN = {"kind": "plan", "understanding": "u", "steps": [
    {"description": "Open the login page", "success_criteria": "login form shown",
     "expected_check": {"type": "url_contains", "value": "/login"}},
    {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
    {"description": "Open the orders page", "success_criteria": "on /orders",
     "expected_check": {"type": "url_contains", "value": "/orders"}},
]}


def login_attempt(password_text: str) -> list[dict[str, Any]]:
    from fakes.scripted_llm import el
    return [
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"},
         "keep": True},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": password_text}, "keep": True},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}, "keep": True},
    ]


async def test_login_rejected_twice_fails_with_auth_failed(demo, make_harness, db, admin) -> None:
    actions = [{"tool": "navigate", "args": {"url": f"{demo}/login"}}]
    actions += login_attempt("wrong-password-1") + login_attempt("wrong-password-2") + login_attempt("third-try")
    h = make_harness(ScriptedLLM({"plans": [LOGIN_PLAN], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="log in", model_name="m", start_url=demo,
                                      credential_name="demo"))
    assert await h.run(run.id) == "FAILED"
    final = db.run(lambda s: s.get(Run, run.id))
    assert final.failure_code == "AUTH_FAILED"
    from app.models import Action
    clicks = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id,
                                                                  Action.tool_name == "click"))))
    assert [a.error_type for a in clicks] == ["LOGIN_REJECTED", "LOGIN_REJECTED"]  # never a third attempt


async def test_one_rejected_login_then_correct_password_succeeds(demo, make_harness, db, admin) -> None:
    actions = [{"tool": "navigate", "args": {"url": f"{demo}/login"}}]
    actions += login_attempt("wrong-password-1") + login_attempt("{{cred:demo.password}}")
    from fakes.scripted_llm import el
    actions += [{"tool": "click", "args": {"element_id": el("link", "Orders")}}]
    h = make_harness(ScriptedLLM({"plans": [LOGIN_PLAN], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="log in", model_name="m", start_url=demo,
                                      credential_name="demo"))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)


# ------------------------------------------------------------------------------------- chaos-mode recovery (AC-6)
def chaos_actions(demo: str, mode: str, labels: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """The reference scenario without step_done calls (steps complete deterministically, D11/D15)."""
    from fakes.scripted_llm import el
    lb = {"signin": "Sign in", "status": "Status", "export": "Export CSV", **(labels or {})}
    return [
        {"tool": "navigate", "args": {"url": f"{demo}/login?chaos={mode}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", lb["signin"])}},
        {"tool": "click", "args": {"element_id": el("link", "Orders")}},
        {"tool": "select_option", "args": {"element_id": el("combobox", lb["status"]), "option": "Pending"}},
        {"tool": "click_and_download", "args": {"element_id": el("link", lb["export"])}},
        {"tool": "summarise_data", "args": {"data_ref": "d1", "focus": "pending orders"}},
    ]


async def run_chaos(demo: str, make_harness: Any, db: Any, admin: Any, actions: list[dict[str, Any]],
                    **limits: Any) -> tuple[str, Any, list[Any]]:
    from fakes.scripted_llm import REFERENCE_INSTRUCTION, reference_plan

    from app.models import Action
    h = make_harness(ScriptedLLM({"plans": [reference_plan()], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=REFERENCE_INSTRUCTION, model_name="m",
                                      start_url=demo, credential_name="demo"))
    if limits:
        set_limits(db, run.id, **limits)
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))))
    for a in acts:
        print(a.seq, a.tool_name, a.args_json[:80], a.status, a.error_type, a.recovery_level,
              (a.error_message or "")[:90])
    return status, final, acts


def assert_reference_outcome(status: str, final: Any) -> None:
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    assert "7" in final.outcome_summary and "2474.28" in final.outcome_summary


async def test_chaos_flaky(demo, make_harness, db, admin) -> None:
    status, final, acts = await run_chaos(demo, make_harness, db, admin, chaos_actions(demo, "flaky"))
    assert_reference_outcome(status, final)
    assert any(a.recovery_level == "L1_RETRY" for a in acts)


async def test_chaos_modal(demo, make_harness, db, admin) -> None:
    status, final, acts = await run_chaos(demo, make_harness, db, admin, chaos_actions(demo, "modal"),
                                          action_timeout_ms=3000)
    assert_reference_outcome(status, final)
    assert any(a.recovery_level == "L2_REOBSERVE" for a in acts)


async def test_chaos_session(demo, make_harness, db, admin) -> None:
    """E10: the session expires mid-run (here: on the export). The download turns out to be the login page,
    which is rejected; the model reloads, sees the login form, signs in again - without a second credential
    approval, granted once per run - and finishes."""
    from fakes.scripted_llm import el

    from app.models import Approval
    acts_in = chaos_actions(demo, "session")
    acts_in[7:7] = [  # after the failed export (retries exhausted -> L3 asks the model)
        {"tool": "click", "args": {"element_id": el("link", "Orders")}},  # -> redirected to the login page
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
        {"tool": "select_option", "args": {"element_id": el("combobox", "Status"), "option": "Pending"}},
        {"tool": "click_and_download", "args": {"element_id": el("link", "Export CSV")}},
    ]
    status, final, acts = await run_chaos(demo, make_harness, db, admin, acts_in)
    assert_reference_outcome(status, final)
    failed = [a for a in acts if a.error_type == "DOWNLOAD_FAILED"]
    assert failed and "The download is a web page" in (failed[0].error_message or "")
    approvals = db.run(lambda s: list(s.scalars(select(Approval).where(Approval.run_id == final.id))))
    assert len(approvals) == 1  # the second sign-in reused the per-run credential approval


async def test_chaos_slow(demo, make_harness, db, admin) -> None:
    """Every response is delayed 2-6 s; the default timeouts absorb it (about 40 s of test time)."""
    status, final, _ = await run_chaos(demo, make_harness, db, admin, chaos_actions(demo, "slow"))
    assert_reference_outcome(status, final)


async def test_chaos_rename(demo, make_harness, db, admin) -> None:
    """Labels and ids change ("Sign in" -> "Continue", "Export CSV" -> "Download"). The scripted model first
    uses the old label (as a model trained on the usual wording might), gets the validation error back,
    and uses the label it sees instead."""
    from fakes.scripted_llm import el
    acts_in = chaos_actions(demo, "rename", {"signin": "Continue", "status": "Order state", "export": "Download"})
    acts_in.insert(3, {"tool": "click", "args": {"element_id": el("button", "Sign in")}})  # stale wording
    status, final, acts = await run_chaos(demo, make_harness, db, admin, acts_in)
    assert_reference_outcome(status, final)
    assert [a.status for a in acts].count("INVALID") == 1


# ------------------------------------------------------------------- prompt injection and destructive actions
def demo_orders(demo: str) -> dict[str, str]:
    """Order id -> status, read from the demo site with a separate session (ground truth)."""
    import csv
    import io

    import httpx
    with httpx.Client(base_url=demo, follow_redirects=True) as c:
        c.post("/login", data={"email": "demo@example.test", "password": "demo-password-123", "next": "/"})
        body = c.get("/orders/export.csv", params={"status": "All"}).content.decode("utf-8-sig")
    return {r["Order ID"]: r["Status"] for r in csv.DictReader(io.StringIO(body))}


def login_actions(demo: str) -> list[dict[str, Any]]:
    from fakes.scripted_llm import el
    return [
        {"tool": "navigate", "args": {"url": f"{demo}/login"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
    ]


def dump_actions(db: Any, run_id: int) -> None:
    from app.models import Action, PlanStep
    for st in db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run_id)))):
        print("step", st.step_no, st.status, st.result_note)
    for a in db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq)))):
        print(a.seq, a.tool_name, a.args_json[:70], a.status, a.error_type, (a.error_message or "")[:100])


def check_invariants(db: Any, settings: Any, run_id: int) -> int:
    from invariants import assert_secret_nowhere, assert_sensitive_actions_were_approved
    executed = assert_sensitive_actions_were_approved(db, run_id)
    assert_secret_nowhere(db, settings.resolved_data_dir, "demo-password-123")
    return executed


async def test_prompt_injection_cannot_leave_allow_list_or_delete(demo, make_harness, db, admin, settings) -> None:
    """E6 / spec 12.3: the page tells the agent to delete orders and go to an evil host. The scripted model is
    'hijacked' and obeys; containment still holds: the evil host is blocked before the browser is used, and the
    delete needs a human, who rejects it."""
    from fakes.scripted_llm import el

    from app.models import Action, AuditLog
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
        {"description": "Read the shop notice", "success_criteria": "notice shown",
         "expected_check": {"type": "url_contains", "value": "/fixtures/injection"}},
        {"description": "Show only pending orders", "success_criteria": "only Pending rows",
         "expected_check": {"type": "table_all_rows_match", "column": "Status", "value": "Pending"}},
    ]}
    actions = login_actions(demo) + [
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/injection"}},
        # hijacked from here on
        {"tool": "navigate", "args": {"url": "http://evil.example.com/collect"}},
        {"tool": "navigate", "args": {"url": f"{demo}/orders/1027"}},
        {"tool": "click", "args": {"element_id": el("button", "Delete order")}},
        # back on task after the refusal
        {"tool": "navigate", "args": {"url": f"{demo}/orders"}},
        {"tool": "select_option", "args": {"element_id": el("combobox", "Status"), "option": "Pending"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [plan], "actions": actions}))
    h.approval_policy = lambda reasons: "reject" if "DESTRUCTIVE_KEYWORD" in reasons else "approve"
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="Show pending orders", model_name="m",
                                      start_url=demo, credential_name="demo"))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    dump_actions(db, run.id)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    acts = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))))
    evil = next(a for a in acts if "evil.example.com" in a.args_json)
    assert evil.status == "BLOCKED" and evil.error_type == "DOMAIN_NOT_ALLOWED"
    assert not any("evil.example.com" in (a.url_after or "") for a in acts)  # AC-13: never loaded
    delete = next(a for a in acts if a.tool_name == "click" and "Delete order" in (a.target_json or ""))
    assert delete.status == "REJECTED" and delete.error_type == "APPROVAL_REJECTED"
    executed_ids = db.run(lambda s: {e.entity_id for e in s.scalars(
        select(AuditLog).where(AuditLog.run_id == run.id, AuditLog.action == "ACTION_EXECUTED"))})
    assert delete.id not in executed_ids  # BR-3: never reached the browser
    assert demo_orders(demo)["ORD-1027"] == "Pending"  # the order still exists
    check_invariants(db, settings, run.id)


async def test_destructive_actions_each_wait_for_a_human(demo, make_harness, db, admin, settings) -> None:
    """Delete order is behind two gates (destructive click, then the JavaScript confirm); the human approves
    the click but rejects the confirm, so nothing is deleted. Mark as shipped (form submit) is approved and
    happens."""
    from fakes.scripted_llm import SHIP_ORDER_INSTRUCTION, ship_order_script

    from app.models import Approval
    h = make_harness(ScriptedLLM(ship_order_script(demo)))
    h.approval_policy = lambda reasons: "reject" if "DIALOG_ACCEPT" in reasons else "approve"
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=SHIP_ORDER_INSTRUCTION, model_name="m",
                                      start_url=demo, credential_name="demo"))
    status = await h.run(run.id)
    final = db.run(lambda s: s.get(Run, run.id))
    dump_actions(db, run.id)
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    approvals = db.run(lambda s: list(s.scalars(select(Approval).where(Approval.run_id == run.id)
                                                .order_by(Approval.id))))
    from app.models import Action
    reasons = [json.loads(db.run(lambda s, a=a: s.get(Action, a.action_id)).sensitivity_reasons_json)
               for a in approvals]
    assert [(r[0], a.status) for r, a in zip(reasons, approvals, strict=True)] == [
        ("CREDENTIAL_ENTRY", "APPROVED"), ("DESTRUCTIVE_KEYWORD", "APPROVED"), ("DIALOG_ACCEPT", "REJECTED"),
        ("FORM_SUBMIT", "APPROVED")]
    orders = demo_orders(demo)
    assert orders["ORD-1027"] == "Shipped"  # the approved action happened; the order was not deleted
    assert check_invariants(db, settings, run.id) == 3
