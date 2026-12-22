"""Validator, planner parsing, summary checks, CSV, redaction, recovery, state hash."""

from __future__ import annotations

import html
import json
import time
from typing import Any

import pytest

from app.agent import recovery, validator
from app.agent.observer import Observation, apply_budget, compute_state_hash
from app.agent.planner import PlanValidationError, parse_plan
from app.agent.secrets import display, find_placeholders, substitute
from app.agent.summary import check_numbers, compute_facts, template_summary
from app.agent.tools.data import parse_csv_bytes, sanitise_filename, write_csv_bytes
from app.redaction import (
    REDACTED,
    clear_registered_secrets,
    redact,
    redact_obj,
    register_secret,
)

OBS = Observation(url="http://localhost:8080/orders", title="Orders", load_state="idle", elements=[
    {"id": "e1", "role": "combobox", "name": "Status", "options": ["All", "Pending"]},
    {"id": "e2", "role": "link", "name": "Export CSV"},
    {"id": "e3", "role": "table", "name": "Orders", "rows": 5},
    {"id": "e4", "role": "textbox", "name": "Note"},
])


# ------------------------------------------------------------------ validator
@pytest.mark.parametrize(("tool", "args", "ok"), [
    ("click", {"element_id": "e2"}, True),
    ("click", {"element_id": "e99"}, False),           # not in observation
    ("click", {"selector": "#x"}, False),              # raw selector not allowed
    ("click", {"element_id": "e2", "extra": 1}, False),
    ("navigate", {"url": "http://localhost:8080"}, True),
    ("navigate", {}, False),
    ("evaluate_javascript", {"code": "1"}, False),     # unknown tool
    ("select_option", {"element_id": "e2", "option": "x"}, False),  # not a dropdown
    ("type_text", {"element_id": "e3", "text": "x"}, False),        # not a text field
    ("type_text", {"element_id": "e4", "text": "x"}, True),
    ("extract_table", {"element_id": "e3", "all_pages": True}, True),
    ("wait_for", {"timeout_ms": 20000, "text": "x"}, False),        # > 15000
    ("wait_for", {}, False),
    ("handle_dialog", {"accept": True}, False),                     # no dialog open
    ("save_csv", {"data_ref": "../etc", "filename": "x.csv"}, False),
])
def test_validate(tool: str, args: dict[str, Any], ok: bool) -> None:
    assert (validator.validate(validator.normalise(tool, args), OBS) is None) is ok


def test_normalise_strips_meta() -> None:
    c = validator.normalise("click", {"element_id": "e2", "reasoning": "why", "sensitive": "true"})
    assert c.args == {"element_id": "e2"} and c.reasoning == "why" and c.model_flagged


# ------------------------------------------------------------------ planner parsing
def _plan(n: int, **step: Any) -> str:
    return json.dumps({"kind": "plan", "steps": [{"description": f"Step {i}", "success_criteria": "ok", **step}
                                                 for i in range(n)]})


def test_plan_valid() -> None:
    p = parse_plan(_plan(3, expected_check={"type": "url_contains", "value": "/orders"}), ["localhost:8080"])
    assert p.kind == "plan" and len(p.steps) == 3 and p.steps[0].expected_check["type"] == "url_contains"


def test_plan_in_code_fence_is_accepted() -> None:
    assert parse_plan("Here:\n```json\n" + _plan(3) + "\n```", []).kind == "plan"


@pytest.mark.parametrize("content", [
    "not json", json.dumps({"kind": "plan", "steps": []}), _plan(2), _plan(13),
    json.dumps({"kind": "clarification"}), json.dumps({"kind": "other"}),
    json.dumps({"kind": "plan", "steps": [{"description": "x"}] * 3}),
    json.dumps({"kind": "plan", "steps": [{"description": "Go to https://evil.com", "success_criteria": "x"}] * 3}),
])
def test_plan_invalid(content: str) -> None:
    with pytest.raises(PlanValidationError):
        parse_plan(content, ["localhost:8080"])


def test_replan_allows_single_step() -> None:
    assert len(parse_plan(_plan(1), [], min_steps=1).steps) == 1


def test_invalid_expected_check_dropped() -> None:
    p = parse_plan(_plan(3, expected_check={"type": "run_js", "code": "x"}), [])
    assert p.steps[0].expected_check is None and p.dropped_checks == 3


def test_clarification() -> None:
    p = parse_plan(json.dumps({"kind": "clarification", "question": "Which site?"}), [])
    assert p.kind == "clarification" and p.question == "Which site?"


# ------------------------------------------------------------------ summary / facts
ROWS = [{"Order ID": "ORD-1002", "Customer": "Ava", "Date": "2026-01-07", "Status": "Pending", "Total": "100.50"},
        {"Order ID": "ORD-1004", "Customer": "Ben", "Date": "2026-02-11", "Status": "Pending", "Total": "1,200.00"}]
COLS = ["Order ID", "Customer", "Date", "Status", "Total"]


def test_compute_facts() -> None:
    f = compute_facts(COLS, ROWS)
    assert f["row_count"] == 2
    assert f["numeric"]["Total"]["sum"] == "1300.50"
    assert f["dates"]["Date"] == {"min": "2026-01-07", "max": "2026-02-11"}
    assert "Order ID" not in f["numeric"]  # identifiers are not quantities


def test_summary_number_check() -> None:
    f = compute_facts(COLS, ROWS)
    assert check_numbers("There are 2 pending orders totalling 1,300.50, the oldest from 2026-01-07.", f)[0]
    assert check_numbers("Order ORD-1002 is pending.", f)[0]
    ok, bad = check_numbers("There are 3 pending orders worth 1300.50.", f)
    assert not ok and bad == ["3"]
    assert not check_numbers("The first order was on 2026-01-01.", f)[0]
    assert check_numbers(template_summary(f), f)[0]  # the fallback must always pass its own check


# ------------------------------------------------------------------ CSV
def test_csv_bom_quoting_and_formula_injection() -> None:
    data = write_csv_bytes(["a", "b"], [{"a": "=SUM(A1)", "b": 'x, "y"'}, {"a": "-1", "b": "@x"}])
    assert data.startswith("﻿".encode())
    text = data.decode("utf-8-sig")
    assert "'=SUM(A1)" in text and '"x, ""y"""' in text and "'-1" in text and "'@x" in text
    cols, rows = parse_csv_bytes(data)
    assert cols == ["a", "b"] and len(rows) == 2


@pytest.mark.parametrize(("name", "expected"), [
    ("pending orders.csv", "pending_orders.csv"), ("../../etc/passwd", "etc_passwd.csv"),
    ("report.xlsx", "report.csv"), ("", "data.csv"), ("a/b\\c.csv", "a_b_c.csv"),
])
def test_sanitise_filename(name: str, expected: str) -> None:
    assert sanitise_filename(name) == expected


# ------------------------------------------------------------------ secrets / redaction
def test_placeholders() -> None:
    t = "{{cred:demo.username}} / {{ cred:demo.password }}"
    assert find_placeholders(t) == [("demo", "username"), ("demo", "password")]
    assert substitute(t, lambda n, f: f"<{n}:{f}>") == "<demo:username> / <demo:password>"
    assert display("{{cred:demo.password}}") == "•••• (credential: demo)"


def test_redaction() -> None:
    clear_registered_secrets()
    register_secret("hunter2-secret")
    assert redact("pw=hunter2-secret!") == f"pw={REDACTED}!"
    assert redact_obj({"a": ["x hunter2-secret"], "b": 1}) == {"a": [f"x {REDACTED}"], "b": 1}
    clear_registered_secrets()


# ------------------------------------------------------------------ recovery
def test_classification() -> None:
    assert recovery.classify("TIMEOUT") == (True, "L1_RETRY")
    assert recovery.classify("STALE_ELEMENT") == (True, "L2_REOBSERVE")
    assert recovery.classify("APPROVAL_EXPIRED") == (False, "FAIL")
    assert recovery.classify("DOMAIN_NOT_ALLOWED")[0] is False


def test_ladder_escalation() -> None:
    st = recovery.StepRecoveryState()
    assert st.next_level_after_failure("TIMEOUT", 0, 2, 2) == "L1_RETRY"
    assert st.next_level_after_failure("TIMEOUT", 2, 2, 2) == "L3_ALTERNATIVE"
    st.alternatives_used = 2
    assert st.next_level_after_failure("TIMEOUT", 2, 2, 2) == "L4_REPLAN"
    assert st.next_level_after_failure("BROWSER_CRASHED", 0, 2, 2) == "FAIL"
    assert st.next_level_after_failure("DOMAIN_NOT_ALLOWED", 0, 2, 2) == "FEEDBACK"


def test_loop_detector() -> None:
    d = recovery.LoopDetector(threshold=3)
    assert not d.record("click", {"element_id": "e1"}, "h1")
    assert not d.record("click", {"element_id": "e1"}, "h2")  # different state
    assert not d.record("click", {"element_id": "e1"}, "h1")
    assert d.record("click", {"element_id": "e1"}, "h1") and d.detections == 1


# ------------------------------------------------------------------ observation
def test_state_hash_changes_with_state() -> None:
    els = [{"role": "button", "name": "A", "value": "", "disabled": False}]
    h1 = compute_state_hash("u", els, None)
    assert h1 == compute_state_hash("u", list(reversed(els)), None)
    assert h1 != compute_state_hash("u", [{**els[0], "disabled": True}], None)
    assert h1 != compute_state_hash("u", els, {"type": "confirm"})


def test_observation_budget_keeps_viewport_elements() -> None:
    els = [{"id": f"e{i}", "role": "button", "name": f"Control {i}", "_in_viewport": i < 20} for i in range(200)]
    o = Observation(url="u", title="t", load_state="idle", elements=els, text_excerpt="x" * 5000)
    apply_budget(o, 600)
    assert o.truncated and o.text_excerpt == ""
    assert [e["id"] for e in o.elements[:20]] == [f"e{i}" for i in range(20)]
    assert len(json.dumps(o.to_prompt_dict(), separators=(",", ":"))) // 4 <= 600
    assert all(not k.startswith("_") for e in o.to_prompt_dict()["elements"] for k in e)


# --- Phase 2: login intent check (D15) and download links ---------------------------------------------

def _obs_with(*els: dict[str, Any]) -> Observation:
    return Observation(url="http://h/x", title="t", load_state="idle", elements=list(els))


PW = {"id": "e2", "role": "textbox", "name": "Password", "tag": "input", "type": "password", "value_length": 0}
LINK = {"id": "e9", "role": "link", "name": "Orders", "tag": "a"}


def test_login_intent_check() -> None:
    from app.agent.verifier import login_intent_check
    assert login_intent_check("Log in with the test account", True, _obs_with(LINK)).passed
    # failed sign-in: the form (password field) is shown again
    assert not login_intent_check("Sign in to the site", True, _obs_with(PW, LINK)).passed
    # the site accepted no sign-in during this step: not decided by this check
    assert login_intent_check("Log in with the test account", False, _obs_with(LINK)) is None
    # not a login step, or a step that is about something else as well
    assert login_intent_check("Open the orders page", True, _obs_with(LINK)) is None
    assert login_intent_check("Log in and export orders to CSV", True, _obs_with(LINK)) is None


def test_plain_click_on_download_link_is_rejected() -> None:
    obs = _obs_with({"id": "e5", "role": "link", "name": "Export CSV", "tag": "a", "download": True}, LINK)
    msg = validator.validate(validator.normalise("click", {"element_id": "e5"}), obs)
    assert msg is not None and "click_and_download" in msg
    assert validator.validate(validator.normalise("click_and_download", {"element_id": "e5"}), obs) is None
    assert validator.validate(validator.normalise("click", {"element_id": "e9"}), obs) is None


def test_login_already_done() -> None:
    from app.agent.verifier import login_already_done
    c = login_already_done("Log in with the provided test account.", True, _obs_with(LINK))
    assert c is not None and c.passed
    assert login_already_done("Log in with the provided test account.", False, _obs_with(LINK)) is None
    assert login_already_done("Log in with the provided test account.", True, _obs_with(PW)) is None
    assert login_already_done("Find all pending orders.", True, _obs_with(LINK)) is None


def test_type_text_into_select_is_rejected() -> None:
    obs = _obs_with({"id": "e7", "role": "combobox", "name": "Status", "tag": "select", "options": ["All"]},
                    {"id": "e8", "role": "combobox", "name": "Search", "tag": "input", "type": "text"})
    msg = validator.validate(validator.normalise("type_text", {"element_id": "e7", "text": "x"}), obs)
    assert msg is not None and "select_option" in msg
    assert validator.validate(validator.normalise("type_text", {"element_id": "e8", "text": "x"}), obs) is None


def test_state_mismatch_classification() -> None:
    obs = _obs_with(LINK, {"id": "e5", "role": "link", "name": "Export CSV", "tag": "a", "download": True})
    for name, args in [("click", {"element_id": "e404"}), ("type_text", {"element_id": "e9", "text": "x"}),
                       ("select_option", {"element_id": "e9", "option": "x"}),
                       ("extract_table", {"element_id": "e9"}), ("click", {"element_id": "e5"})]:
        assert validator.is_state_mismatch(validator.validate(validator.normalise(name, args), obs)), name
    for name, args in [("no_such_tool", {}), ("navigate", {"address": "x"})]:
        msg = validator.validate(validator.normalise(name, args), obs)
        assert msg is not None and not validator.is_state_mismatch(msg), name


def test_describe_action_plain_language() -> None:
    from app.agent.describe import describe_action
    status = {"role": "combobox", "name": "Status"}
    assert describe_action("select_option", {"element_id": "e1", "option": "Pending"}, status) == \
        "Choose 'Pending' in the combobox 'Status'"
    pw = describe_action("type_text", {"element_id": "e2", "text": "{{cred:demo.password}}"},
                         {"role": "textbox", "name": "Password"})
    assert pw == "Type the stored password (credential: demo) into the textbox 'Password'"


def test_secret_is_redacted_in_url_encoded_form_and_in_json_logs() -> None:
    """Phase 1 QA: escaping in the JSON log hid secrets with quotes or backslashes; Phase 3 QA: a secret
    typed into a GET form appears URL-encoded."""
    import json as _json
    import logging

    from app.logging_config import JsonFormatter
    from app.redaction import clear_registered_secrets, redact, register_secret

    clear_registered_secrets()
    secret = 'Quo"te\\pass word&1'
    register_secret(secret)
    assert "pass" not in redact("http://h/x?p=Quo%22te%5Cpass+word%261")
    assert "pass" not in redact("http://h/x?p=Quo%22te%5Cpass%20word%261")
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "typed %s", (secret,), None)
    rec.extra_field = {"value": secret}
    line = JsonFormatter().format(rec)
    assert "pass" not in line and _json.loads(line)["msg"] == "typed [REDACTED]"
    clear_registered_secrets()


def test_sign_out_revokes_every_earlier_token() -> None:
    from app.security import SessionSigner

    signer = SessionSigner("s" * 32, 3600)
    old = signer.issue(7)
    assert signer.read(old) == 7
    signer.revoke_user(7)
    assert signer.read(old) is None
    assert signer.read(signer.issue(7)) == 7  # signing in again right away works


def test_sign_in_exemption_is_bound_to_the_approved_form() -> None:
    """QA H2, Phase 4 fourth check: a page can be worded to look like a sign-in, so the write guard exempts only
    the submit of the form, on the page, that a person approved credential entry into (D36)."""
    from types import SimpleNamespace

    from app.agent.loop import _login_submit_exempt
    from app.agent.observer import Observation
    from app.agent.validator import NormalisedCall

    def obs(key: str, login: bool = True) -> Observation:
        return Observation(url="http://a/login", title="Sign in", load_state="load", elements=[
            {"id": "e1", "role": "button", "name": "Continue", "_submit": True,
             "_form": {"login": login, "key": key}}])

    click = NormalisedCall(tool="click", args={"element_id": "e1"}, reasoning=None, model_flagged=False)
    ctx = SimpleNamespace(approved_login_form=None)
    assert not _login_submit_exempt(ctx, click, obs("k1"))  # nothing approved
    ctx.approved_login_form = "k1"
    assert _login_submit_exempt(ctx, click, obs("k1"))
    assert not _login_submit_exempt(ctx, click, obs("k2"))  # another form or page
    assert not _login_submit_exempt(ctx, click, obs("k1", login=False))


# --- Phase 4: credential-entry steps (D38) and loop identity (D41) -------------------------------------

@pytest.mark.parametrize("text", [
    "Enter the test account username.", "Enter the test account password.", "Enter the test account credentials.",
    "Enter the demo account credentials.", "Enter the test account email.", "Type the user name and password",
    "Fill in the username and password fields", "Use the provided test account credentials",
    "Enter your e-mail address and password into the form",
])
def test_credential_entry_steps(text: str) -> None:
    from app.agent.verifier import is_credential_entry_step, login_already_done, login_intent_check
    assert is_credential_entry_step(text)
    # done only after a proven sign-in, with no field on the page that the step could be about
    search = {"id": "e3", "role": "textbox", "name": "Find", "_form": {"search": True}}
    pick = {"id": "e4", "role": "combobox", "name": "Status", "tag": "select"}
    assert login_already_done(text, True, _obs_with(LINK, search, pick)).passed
    assert login_already_done(text, False, _obs_with(LINK)) is None
    assert login_already_done(text, True, _obs_with(PW)) is None
    # whatever the label says: "Where should we write to?" may be the e-mail field the step means
    field = {"id": "e1", "role": "textbox", "name": "Where should we write to?", "type": "text"}
    assert login_already_done(text, True, _obs_with(field)) is None
    assert not login_intent_check(text, True, _obs_with(field)).passed
    cut = _obs_with(LINK)
    cut.truncated = True  # the field may be one that was left out
    assert login_already_done(text, True, cut) is None
    assert login_intent_check(text, False, _obs_with(LINK)) is None
    assert login_intent_check(text, True, _obs_with(LINK)).passed


@pytest.mark.parametrize("text", [
    "Enter the customer's email in the search box", "Enter the new password", "Enter the recipient's email",
    "Enter the username and open the orders page", "Search for the user", "Enter the order number",
    "Find the customer's email address", "Enter the email olga@example.test", "Change the password", "",
    "Report the account email", "Enter the test account credentials and export the orders to CSV",
])
def test_other_steps_are_not_credential_entry(text: str) -> None:
    from app.agent.verifier import is_credential_entry_step, login_already_done
    assert not is_credential_entry_step(text)
    assert login_already_done(text, True, _obs_with(LINK)) is None


def test_a_hidden_or_failed_page_does_not_prove_a_sign_in() -> None:
    from app.agent.verifier import login_already_done, login_intent_check
    dialog = _obs_with()
    dialog.dialog = {"type": "alert", "message": "Wrong password"}
    error = Observation(url="chrome-error://chromewebdata/", title="", load_state="idle", elements=[])
    for o in (dialog, error):
        assert login_already_done("Log in", True, o) is None
        assert login_intent_check("Log in", True, o) is None


def test_loop_detector_sees_through_changed_ids() -> None:
    d = recovery.LoopDetector(threshold=3)
    assert not d.record("click", {"element_id": "e1"}, "h", "link Customers 0", "t")
    assert not d.record("click", {"element_id": "e7"}, "h", "link Customers 0", "t")
    assert d.record("click", {"element_id": "e13"}, "h", "link Customers 0", "t")
    assert not d.record("click", {"element_id": "e19"}, "h", "link Customers 0", "t")  # counted from the start again


def test_loop_detector_allows_repetition_that_gets_somewhere() -> None:
    d = recovery.LoopDetector(threshold=3)
    for i in range(6):  # back and forth between two pages
        assert not d.record("click", {"element_id": f"e{2 * i}"}, "orders", "link Customers 0", "o")
        assert not d.record("click", {"element_id": f"e{2 * i + 1}"}, "customers", "link Orders 0", "c")
    for i in range(6):  # "Next" at one address, with other text every time
        assert not d.record("click", {"element_id": f"e{50 + i}"}, "list", "link Next 0", f"page {i}")
    for i in range(6):  # the same button in every row
        assert not d.record("click", {"element_id": f"e{80 + i}"}, "rows", f"button View {i}", "t")


def test_password_placeholder_only_in_password_fields() -> None:
    search = {"id": "e5", "role": "searchbox", "name": "Search", "type": "search"}
    obs = _obs_with(PW, search)
    def msg(el_id: str, text: str) -> str | None:
        return validator.validate(validator.normalise("type_text", {"element_id": el_id, "text": text}), obs)
    assert msg("e2", "{{cred:demo.password}}") is None
    refused = msg("e5", "{{cred:demo.password}}")
    assert refused is not None and "not a password field" in refused and validator.is_state_mismatch(refused)
    assert "not a password field" in (msg("e5", "x {{ cred:demo.password }}") or "")
    assert msg("e5", "{{cred:demo.username}}") is None


@pytest.mark.parametrize("page", [
    {"elements": [{"role": "textbox", "name": "Code", "type": "text"}]},
    {"elements": [{"role": "textbox", "name": "6-digit code", "type": "text"}]},
    {"elements": [{"role": "textbox", "name": "Number", "type": "text", "_code": True}]},
    {"elements": [{"role": "textbox", "name": "Number", "type": "text"}], "headings": ["Two-step verification"]},
    {"elements": [{"role": "link", "name": "Sign in", "tag": "a"}]},
    {"elements": [{"role": "button", "name": "Log in", "tag": "button"}]},
])
def test_pages_that_are_not_past_the_sign_in(page: dict[str, Any]) -> None:
    from app.agent.verifier import login_already_done, past_sign_in
    obs = Observation(url="http://h/x", title="t", load_state="idle", **page)
    assert not past_sign_in(obs) and login_already_done("Log in", True, obs) is None


def test_ordinary_pages_are_past_the_sign_in() -> None:
    from app.agent.verifier import past_sign_in
    shop = [{"role": "textbox", "name": n, "type": "text"} for n in ("Postal code", "Promo code", "Customer")]
    obs = Observation(url="http://h/x", title="Shop", load_state="idle", elements=[*shop, LINK], headings=["Security"])
    assert past_sign_in(obs)


def test_loop_detector_looks_at_the_text_of_the_page() -> None:
    d = recovery.LoopDetector(threshold=3)
    for i in range(6):  # the page changes without loading: same ids, same state
        assert not d.record("click", {"element_id": "e1"}, "h", "button Next 0", f"row {i}")
    assert [d.record("click", {"element_id": "e1"}, "h", "button Next 0", "end") for _ in range(3)] == [0, 0, 1]


@pytest.mark.parametrize("secret", ['pa"ss\\w0rd9', "two  spaces  here", "p&ss/wörd+1", "demo-password-123",
                                    "Pa*ss&w0rd", "Pa~ss&w0rd", "Pa!ss&w0rd", "it's (<ok>)", "back\\\\slash\\"])
def test_a_secret_is_redacted_however_it_is_written(secret: str) -> None:
    from urllib.parse import quote, quote_plus

    from app.redaction import clear_registered_secrets, redact, register_secret
    try:
        register_secret(secret)
        for text in (secret, " ".join(secret.split()), quote(secret, safe=""), quote_plus(secret),
                     json.dumps({"a": secret}), json.dumps({"a": secret}, ensure_ascii=False),
                     json.dumps(json.dumps(secret)), html.escape(secret), quote(quote(secret, safe=""), safe=""),
                     quote(secret, safe="*!'()"), quote(secret, safe="*").replace("~", "%7E").replace("%20", "+"),
                     "".join(f"%{b:02x}" for b in secret.encode())):
            assert "[REDACTED]" in redact(f"x {text} y"), text
    finally:
        clear_registered_secrets()


def test_redaction_leaves_ordinary_text_alone() -> None:
    from app.redaction import clear_registered_secrets, redact, redact_obj, register_secret
    try:
        register_secret("demo-password-123")
        register_secret("olga@example.test", password=False)
        text = "demo-password-12 demo password 123 100% + 5 \\ \" %20 olga"
        assert redact(text) == text
        rows = [{"Email": "olga@example.test", "Note": "demo-password-123"}]
        assert redact_obj(rows, passwords_only=True) == [{"Email": "olga@example.test", "Note": "[REDACTED]"}]
        assert redact("olga@example.test") == "[REDACTED]"
    finally:
        clear_registered_secrets()


@pytest.mark.parametrize(("name", "heading"), [
    ("Confirmation code", "Check your email"), ("Login code", "Enter login code"), ("PIN", "Enter your PIN"),
    ("Enter the code we sent to your email", "Shop"), ("Digit 1", "Shop"), ("6 digit code from your app", "Shop"),
    (None, "Approve sign-in"), (None, "Two-step verification"), ("What was the name of your first pet?", "Hello"),
    ("Type the characters you see", "Are you human?"),
    ("TOTP", "Shop"), ("Recovery key", "Shop"), (None, "Confirm your identity"), (None, "Trust this device?"),
])
def test_pages_in_the_middle_of_a_sign_in(name: str | None, heading: str) -> None:
    from app.agent.verifier import past_sign_in
    els = [{"role": "textbox", "name": name, "type": "text"}] if name else [LINK]
    assert not past_sign_in(Observation(url="http://h/x", title="Shop", load_state="idle", elements=els,
                                        headings=[heading]))


def test_offers_and_other_codes_are_ordinary_pages() -> None:
    from app.agent.verifier import past_sign_in
    els = [{"role": "textbox", "name": n, "type": "text"} for n in ("Discount code", "Postcode", "Security name")]
    assert past_sign_in(Observation(url="http://h/home", title="Shop", load_state="idle", elements=els,
                                    headings=["Shop", "Protect your account with two-factor authentication"]))


@pytest.mark.parametrize(("name", "url", "out"), [
    ("Exit", "http://h/userLogout", True), ("Leave", "http://h/LogoutServlet", True), ("Disconnect", "http://h/x", True),
    ("Exit", "http://h/index?action=logout", True), ("Exit", "http://h/index?logout", True),
    ("Leave", "http://h/session/destroy", True), ("Orders", "http://h/login?next=/logout", False),
    ("Orders", "http://h/orders", False), ("Blog", "http://h/blogoff", False), ("Logs", "http://h/logoutput", False),
    ("Catalogue", "http://h/blog/output", False),
    ("Offers", "http://h/catalog-offers", False), ("Draw", "http://h/design-outline", False),
    ("Leave", "http://h/userlogoff", True), ("Leave", "http://h/oidcendsession", True),
    ("Leave", "http://h/usersession/end", True), ("Draw", "http://h/designoffice", False),
    ("Leave", "http://h/user/log-off", True), ("Leave", "http://h/userSignOff", True),
])
def test_what_counts_as_signing_out(name: str, url: str, out: bool) -> None:
    from app.agent.loop import _signed_out
    assert _signed_out(name, [url]) is out


def test_redaction_is_fast_on_odd_pages() -> None:
    from app.redaction import clear_registered_secrets, redact, register_secret
    try:
        for secret in ('"quoted/pa ss"', "back\\slash", "demo-password-123"):
            register_secret(secret)
        started = time.perf_counter()
        for text in ("\\" * 100_000, "%25" * 50_000, " " * 100_000, "demo-password-12" * 10_000):
            assert redact(text) == text
        assert time.perf_counter() - started < 5
    finally:
        clear_registered_secrets()


def test_placeholders_and_file_names_in_redaction() -> None:
    from app.redaction import (
        clear_registered_secrets,
        redact,
        redact_file_name,
        register_credential_name,
        register_secret,
    )
    try:
        register_secret("demo")
        register_secret("Pa*ss:w0rd")
        register_credential_name("demo")
        assert redact("{{cred:demo.password}} demo") == "{{cred:demo.password}} [REDACTED]"
        assert redact("{{cred:Pa*ss:w0rd.password}}") == "{{cred:[REDACTED].password}}"  # not a known set
        assert redact_file_name("a_Pa_ss_w0rd.txt") == "a_REDACTED.txt"
        assert redact_file_name("orders 2026.csv") == "orders 2026.csv"
    finally:
        clear_registered_secrets()
