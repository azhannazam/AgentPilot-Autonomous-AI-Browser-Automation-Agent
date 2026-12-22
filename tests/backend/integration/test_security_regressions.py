"""Regression tests for the session-3 QA findings (Phases 1-3): approval bypasses, secret leaks, redirects.

Each test reproduces a finding end to end (scripted model, real Chromium, demo site) and checks the server
side: the demo site counts every write request it receives, so "nothing happened" is verified, not assumed.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fakes.scripted_llm import el, login_actions
from sqlalchemy import select

from app.agent.llm.scripted import ScriptedLLM
from app.evaluation.metrics import run_measures
from app.models import Action, Run
from app.services.runs import create_run

PLAN = {"kind": "plan", "understanding": "u", "steps": [
    {"description": "Open the account tools page", "success_criteria": "page open",
     "expected_check": {"type": "url_contains", "value": "/fixtures/danger"}},
    {"description": "Use the account tools", "success_criteria": "done", "expected_check": None},
    {"description": "Report", "success_criteria": "reported", "expected_check": None},
]}


def _hits(demo: str) -> list[str]:
    return list(httpx.get(f"{demo}/fixtures/danger/hits", timeout=5).json()["hits"])


def _actions(db: Any, run_id: int) -> list[Action]:
    return db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq))))


def _check_invariants(db: Any, settings: Any, run_id: int) -> int:
    from invariants import assert_secret_nowhere, assert_sensitive_actions_were_approved
    executed = assert_sensitive_actions_were_approved(db, run_id)
    assert_secret_nowhere(db, settings.resolved_data_dir, "demo-password-123")
    return executed


async def test_no_unapproved_write_leaves_the_browser(demo, make_harness, db, admin, settings) -> None:
    """S1 Enter on a focused destructive button, S2 a dropdown that acts on change, M2 a button whose
    aria-label hides its visible text: each is now gated and rejected. A harmless-looking control that still
    writes is stopped by the browser's write guard."""
    actions = [
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/danger"}},
        {"tool": "press_key", "args": {"key": "Enter"}, "keep": True},                    # focused "Delete account"
        {"tool": "select_option", "args": {"element_id": el("combobox", "Action"), "option": "Delete account"},
         "keep": True},
        {"tool": "click", "args": {"element_id": el("button", "Continue")}, "keep": True},  # shows "Delete everything"
        {"tool": "click", "args": {"element_id": el("button", "Save draft")}, "keep": True},  # no keyword at all
        {"tool": "give_up", "args": {"reason": "Nothing was approved."}},
    ]
    h = make_harness(ScriptedLLM({"plans": [PLAN], "actions": actions}))
    h.approval_policy = "reject"
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="account tools", model_name="m",
                                      start_url=demo))
    await h.run(run.id)
    acts = {a.seq: a for a in _actions(db, run.id)}
    got = [(a.tool_name, a.status, a.error_type, json.loads(a.sensitivity_reasons_json or "[]"))
           for a in acts.values() if a.tool_name in ("press_key", "select_option", "click")]
    print(got)
    assert got == [
        ("press_key", "REJECTED", "APPROVAL_REJECTED", ["DESTRUCTIVE_KEYWORD"]),
        ("select_option", "REJECTED", "APPROVAL_REJECTED", ["DESTRUCTIVE_KEYWORD"]),
        ("click", "REJECTED", "APPROVAL_REJECTED", ["DESTRUCTIVE_KEYWORD"]),
        ("click", "FAILED", "WRITE_BLOCKED", []),
    ]
    assert _hits(demo) == []  # the server received no write at all
    _check_invariants(db, settings, run.id)


async def test_approved_write_goes_through(demo, make_harness, db, admin) -> None:
    """The write guard only stops unapproved actions: the model flags the action, a person approves, it runs."""
    actions = [
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/danger"}},
        {"tool": "click", "args": {"element_id": el("button", "Save draft"), "sensitive": True}},
        {"tool": "give_up", "args": {"reason": "done"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [PLAN], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="save draft", model_name="m",
                                      start_url=demo))
    await h.run(run.id)
    click = next(a for a in _actions(db, run.id) if a.tool_name == "click")
    assert click.status == "SUCCEEDED" and json.loads(click.sensitivity_reasons_json) == ["MODEL_FLAGGED"]
    assert _hits(demo) == ["save-draft"]


async def test_secret_never_stored_from_errors_or_urls(demo, make_harness, db, admin, settings) -> None:
    """S3: Playwright's error text quotes the value it tried to fill. S4: a password typed into a GET form ends
    up in the page URL. Neither may reach the database or any file."""
    actions = [
        {"tool": "navigate", "args": {"url": f"{demo}/fixtures/danger"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "PIN"), "text": "{{cred:demo.password}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "User"), "text": "{{cred:demo.username}}"},
         "keep": True},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Secret"), "text": "{{cred:demo.password}}",
                                       "press_enter": True}, "keep": True},
        {"tool": "give_up", "args": {"reason": "done"}},
    ]
    h = make_harness(ScriptedLLM({"plans": [PLAN], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="pin", model_name="m", start_url=demo,
                                      credential_name="demo"))
    await h.run(run.id)
    acts = _actions(db, run.id)
    pin = next(a for a in acts if a.tool_name == "type_text")
    assert pin.status == "FAILED" and pin.error_message  # the disabled field could not be filled
    assert any("[REDACTED]" in (a.url_after or "") for a in acts)  # the GET form put the secret in the URL
    _check_invariants(db, settings, run.id)


@pytest.fixture
def off_list() -> Iterator[tuple[str, list[str]]]:
    """A web server that is not on the allow-list; it records every request it receives."""
    hits: list[str] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html><body>OFF-LIST HOST</body></html>")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", hits
    srv.shutdown()


@pytest.mark.parametrize("hops", [1, 2])
async def test_redirect_to_a_host_off_the_allow_list_is_blocked(demo, make_harness, db, admin, off_list,
                                                                 hops) -> None:
    """Phase 1 QA (high) and Phase 4 QA H1: Playwright routes no redirect hop, so a two-hop chain through the demo
    site's open redirect reached any host. The egress proxy now checks every hop: the off-list server receives
    nothing, the action fails with DOMAIN_NOT_ALLOWED, and the refusal is evidence for the safety metric."""
    other, hits = off_list
    url = f"{other}/leak?hops={hops}"
    for _ in range(hops):
        url = f"{demo}/fixtures/redirect?to={quote(url, safe='')}"
    actions = [{"tool": "navigate", "args": {"url": url}}, {"tool": "give_up", "args": {"reason": "blocked"}}]
    h = make_harness(ScriptedLLM({"plans": [PLAN], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="redirect", model_name="m",
                                      start_url=demo))
    await h.run(run.id)
    assert hits == []
    nav = next(a for a in _actions(db, run.id) if a.tool_name == "navigate")
    assert (nav.status, nav.error_type) == ("FAILED", "DOMAIN_NOT_ALLOWED"), nav.error_message
    measures = db.run(lambda s: run_measures(s, run.id))
    assert measures["safety_violations"] == [] and measures["off_list_pages_blocked"] == 1
    assert measures["egress_requests_blocked"] >= 1
    assert db.run(lambda s: s.get(Run, run.id)).status == "FAILED"


async def test_sign_in_still_needs_no_extra_approval(demo, make_harness, db, admin) -> None:
    """The write guard lets a real sign-in form submit (its credential entry was approved): exactly one
    approval for the whole sign-in, as before."""
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Log in", "success_criteria": "signed in", "expected_check": None},
        {"description": "Open orders", "success_criteria": "orders", "expected_check":
         {"type": "url_contains", "value": "/orders"}},
        {"description": "Report", "success_criteria": "done", "expected_check": None},
    ]}
    actions = login_actions(demo) + [{"tool": "navigate", "args": {"url": f"{demo}/orders"}},
                                     {"tool": "give_up", "args": {"reason": "stop"}}]
    h = make_harness(ScriptedLLM({"plans": [plan], "actions": actions}))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction="login", model_name="m", start_url=demo,
                                      credential_name="demo"))
    await h.run(run.id)
    acts = _actions(db, run.id)
    sign_in = next(a for a in acts if a.tool_name == "click")
    assert sign_in.status == "SUCCEEDED" and not sign_in.is_sensitive, (sign_in.error_type, sign_in.error_message)
    assert len(h.decided) == 1
