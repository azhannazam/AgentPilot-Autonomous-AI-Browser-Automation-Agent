"""Component tests: observer and tools against the real demo site in Chromium (spec 13.1)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from app.agent.browser import BrowserSession, new_isolated_session
from app.agent.observer import observe
from app.agent.policy import is_host_allowed
from app.agent.tools import get_tool
from app.agent.tools.base import ToolContext
from app.errors import ToolError

pytestmark = pytest.mark.browser


class FakeServices:
    run_id = 1
    action_id = None

    def __init__(self) -> None:
        self.data: dict[str, tuple[list[str], list[dict[str, str]]]] = {}
        self.artifacts: list[dict[str, Any]] = []

    def save_artifact(self, *, kind: str, name: str, content: bytes | None = None, path: Any = None,
                      mime_type: str, meta: dict[str, Any] | None = None) -> int:
        self.artifacts.append({"kind": kind, "name": name, "size": len(content or Path(path).read_bytes()),
                               "meta": meta})
        return len(self.artifacts)

    def store_data(self, rows: list[dict[str, str]], columns: list[str], source: str) -> str:
        ref = f"d{len(self.data) + 1}"
        self.data[ref] = (columns, rows)
        return ref

    def load_data(self, data_ref: str) -> tuple[list[str], list[dict[str, str]]]:
        return self.data[data_ref]

    def data_names(self) -> list[str]:
        return list(self.data)

    async def summarise(self, data_ref: str, focus: str | None) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    def setting(self, key: str) -> Any:
        return {"action_timeout_ms": 10000}[key]


@pytest.fixture
async def session(tmp_path: Path, demo: str) -> AsyncIterator[BrowserSession]:
    host = demo.split("//")[1]
    s = await new_isolated_session(run_dir=tmp_path / "run", headless=True,
                                   is_host_allowed=lambda h: is_host_allowed(h, [host]),
                                   action_timeout_ms=10000, navigation_timeout_ms=15000)
    yield s
    await s.close()


async def run_tool(session: BrowserSession, services: FakeServices, name: str, *, allow_writes: bool = False,
                   **args: Any) -> Any:
    """Run one tool. ``allow_writes`` stands in for the loop: it opens the write guard only for a sign-in
    submit or an approved sensitive action."""
    before = await observe(session, 3000)
    tool = get_tool(name)
    assert tool is not None
    session.allow_writes = allow_writes
    try:
        result = await tool.execute(ToolContext(session=session, before=before, services=services), args)
        if allow_writes:
            await asyncio.sleep(0.3)
    finally:
        session.allow_writes = False
    after = await observe(session, 3000)
    return result, tool.default_checks(before, after, args, result), after


def find(obs: Any, role: str, name: str) -> str:
    return next(e["id"] for e in obs.elements if e["role"] == role and e["name"] == name)


async def login(session: BrowserSession, demo: str, services: FakeServices) -> None:
    await run_tool(session, services, "navigate", url=f"{demo}/login")
    obs = await observe(session, 3000)
    await run_tool(session, services, "type_text", element_id=find(obs, "textbox", "Email"), text="demo@example.test")
    await run_tool(session, services, "type_text", element_id=find(obs, "textbox", "Password"),
                   text="demo-password-123")
    await run_tool(session, services, "click", element_id=find(obs, "button", "Sign in"), allow_writes=True)


async def test_observer_login_page(session: BrowserSession, demo: str) -> None:
    await session.page.goto(f"{demo}/login")
    await session.page.fill("#password", "typed-secret")
    obs = await observe(session, 3000)
    roles = {(e["role"], e["name"]) for e in obs.elements}
    assert ("textbox", "Email") in roles and ("button", "Sign in") in roles
    pw = next(e for e in obs.elements if e.get("type") == "password")
    assert "value" not in pw and pw["value_length"] == len("typed-secret")  # never read
    assert "typed-secret" not in str(obs.to_prompt_dict())
    assert obs.headings == ["Sign in"] and len(obs.state_hash) == 64
    # IDs are stable within a page and never reused after navigation
    again = await observe(session, 3000)
    assert [e["id"] for e in again.elements] == [e["id"] for e in obs.elements]
    await session.page.goto(f"{demo}/login")
    fresh = await observe(session, 3000)
    assert not {e["id"] for e in fresh.elements} & {e["id"] for e in obs.elements}


async def test_stale_element(session: BrowserSession, demo: str) -> None:
    await session.page.goto(f"{demo}/login")
    obs = await observe(session, 3000)
    email = find(obs, "textbox", "Email")
    await session.page.goto(f"{demo}/login")
    with pytest.raises(ToolError) as e:
        await get_tool("click").execute(ToolContext(session, obs, FakeServices()), {"element_id": email})  # type: ignore[union-attr]
    assert e.value.error_type == "STALE_ELEMENT"


async def test_login_filter_and_checks(session: BrowserSession, demo: str) -> None:
    svc = FakeServices()
    await login(session, demo, svc)
    obs = await observe(session, 3000)
    assert any("Signed in as" in a for a in obs.alerts)
    await session.page.goto(f"{demo}/orders")
    obs = await observe(session, 3000)
    _res, checks, after = await run_tool(session, svc, "select_option", element_id=find(obs, "combobox", "Status"),
                                        option="pending")
    assert all(c.passed for c in checks), checks
    assert "status=Pending" in after.url
    table = next(e for e in after.elements if e["role"] == "table")
    assert table["rows"] == 5 and table["columns"][3] == "Status"


async def test_extract_table_all_pages_and_save_csv(session: BrowserSession, demo: str) -> None:
    svc = FakeServices()
    await login(session, demo, svc)
    await session.page.goto(f"{demo}/customers")
    obs = await observe(session, 3000)
    table = next(e["id"] for e in obs.elements if e["role"] == "table")
    res, checks, _ = await run_tool(session, svc, "extract_table", element_id=table, all_pages=True)
    assert res.data["row_count"] == 18 and res.data["pages"] == 4  # spans 4 pages
    assert all(c.passed for c in checks)
    res2, checks2, _ = await run_tool(session, svc, "save_csv", data_ref=res.data["data_ref"],
                                      filename="../customers list")
    assert res2.data["filename"] == "customers_list.csv" and res2.data["rows"] == 18
    assert all(c.passed for c in checks2)


async def test_click_and_download_parses_csv(session: BrowserSession, demo: str) -> None:
    svc = FakeServices()
    await login(session, demo, svc)
    await session.page.goto(f"{demo}/orders?status=Pending")
    obs = await observe(session, 3000)
    res, checks, _ = await run_tool(session, svc, "click_and_download", element_id=find(obs, "link", "Export CSV"))
    assert res.data["rows"] == 7 and res.data["filename"] == "orders_pending.csv"
    assert all(c.passed for c in checks)
    assert (session.run_dir / "downloads" / "orders_pending.csv").exists()


async def test_dialog_is_held_for_handle_dialog(session: BrowserSession, demo: str) -> None:
    svc = FakeServices()
    await session.page.goto(f"{demo}/fixtures/dialog")
    obs = await observe(session, 3000)
    res, _, after = await run_tool(session, svc, "click", element_id=find(obs, "button", "Open confirm"))
    assert res.dialog and after.dialog == {"type": "confirm", "message": "Proceed?", "default_value": None}
    _res2, checks, after2 = await run_tool(session, svc, "handle_dialog", accept=False)
    assert all(c.passed for c in checks) and after2.dialog is None
    assert "dismissed" in await session.page.inner_text("#out")


async def test_route_handler_blocks_off_list_navigation(session: BrowserSession, demo: str) -> None:
    """BR-2 defence in depth: tested independently of the policy gate."""
    svc = FakeServices()
    with pytest.raises(ToolError) as e:
        await run_tool(session, svc, "navigate", url="http://blocked.example.com/")
    assert e.value.error_type == "DOMAIN_NOT_ALLOWED"
    assert session.blocked and session.blocked[0].reason == "DOMAIN_NOT_ALLOWED"


async def test_popup_to_blocked_host_is_closed(session: BrowserSession, demo: str) -> None:
    await session.page.goto(f"{demo}/fixtures/dialog")
    await session.page.click("text=Open popup")
    for _ in range(50):
        if session.popup_events:
            break
        await session.page.wait_for_timeout(100)
    assert session.popup_events and session.popup_events[0]["action"] == "closed"
    for _ in range(50):  # the event is recorded just before close() finishes (QA: flaky under load)
        if len(session.context.pages) == 1:
            break
        await session.page.wait_for_timeout(100)
    assert len(session.context.pages) == 1


async def test_observation_truncation_on_large_page(session: BrowserSession, demo: str) -> None:
    await session.page.goto(f"{demo}/fixtures/many")
    obs = await observe(session, 1500)
    assert obs.truncated and 0 < len(obs.elements) < 200


# --- Phase 3 tools ---------------------------------------------------------------------------------------

async def test_set_checked_checkbox_and_radio(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    box = find(obs, "checkbox", "Subscribe to the newsletter")
    result, checks, after = await run_tool(session, services, "set_checked", element_id=box, checked=True)
    assert result.data["checked"] is True and all(c.passed for c in checks)
    assert after.element(box)["checked"] is True
    _, checks, after = await run_tool(session, services, "set_checked", element_id=box, checked=False)
    assert all(c.passed for c in checks) and after.element(box)["checked"] is False
    radio = find(after, "radio", "Express")
    _, checks, after = await run_tool(session, services, "set_checked", element_id=radio, checked=True)
    assert all(c.passed for c in checks) and after.element(radio)["checked"] is True


async def test_press_key_enter_submits_focused_form(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    note = find(obs, "textbox", "Note")
    await run_tool(session, services, "type_text", element_id=note, text="hello")
    result, checks, after = await run_tool(session, services, "press_key", key="Enter", allow_writes=True)
    assert all(c.passed for c in checks)
    assert any("Saved:" in a for a in after.alerts) or "note=hello" in after.text_excerpt


async def test_write_guard_blocks_a_post_that_was_not_allowed(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    await run_tool(session, services, "type_text", element_id=find(obs, "textbox", "Note"), text="hello")
    _, _, after = await run_tool(session, services, "press_key", key="Enter")
    assert session.blocked_writes and session.blocked_writes[-1]["method"] == "POST"
    assert not any("Saved:" in a for a in after.alerts) and "note=hello" not in after.text_excerpt


async def test_press_key_rejects_keys_outside_the_allow_list() -> None:
    from app.agent import validator
    from app.agent.observer import Observation
    obs = Observation(url="http://h/", title="t", load_state="idle", elements=[])
    msg = validator.validate(validator.normalise("press_key", {"key": "Control+A"}), obs)
    assert msg is not None and "Invalid arguments" in msg


async def test_scroll_moves_then_reports_page_end(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    result, checks, _ = await run_tool(session, services, "scroll", direction="down", amount=600)
    assert result.data["scroll_y"] > 0 and all(c.passed for c in checks)
    await run_tool(session, services, "scroll", direction="down", amount=10000)
    result, checks, _ = await run_tool(session, services, "scroll", direction="down", amount=600)
    assert result.data["at_edge"] is True and all(c.passed for c in checks)  # at the end is not a failure
    result, checks, _ = await run_tool(session, services, "scroll", direction="up", amount=10000)
    assert result.data["scroll_y"] == 0


async def test_go_back_returns_to_previous_page(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    await run_tool(session, services, "navigate", url=f"{demo}/fixtures/dialog")
    result, checks, after = await run_tool(session, services, "go_back")
    assert after.url.endswith("/fixtures/form") and all(c.passed for c in checks)


async def test_extract_text_main_content_and_element(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/fixtures/form")
    result, checks, _ = await run_tool(session, services, "extract_text")
    assert "This page exercises checkboxes" in result.data["text"] and all(c.passed for c in checks)
    assert services.artifacts[-1]["kind"] == "EXTRACTED_DATA"
    assert "Demo Shop" not in result.data["text"].split("Form controls")[0]  # main only, not the header
    button = find(obs, "button", "Save preferences")
    result, _, _ = await run_tool(session, services, "extract_text", element_id=button)
    assert result.data["text"] == "Save preferences"


async def test_ask_user_is_terminal_for_the_loop(session: BrowserSession, demo: str) -> None:
    result, _, _ = await run_tool(session, FakeServices(), "ask_user", question="Which status?")
    assert result.terminal == "ask_user" and result.data == {"question": "Which status?"}


# ---------------------------------------------------------------- Phase 4 QA: egress proxy and sign-in forms
async def test_egress_proxy_checks_every_redirect_hop_and_reserved_paths(session: BrowserSession, demo: str) -> None:
    """Redirect hops of subresources and navigations are refused by the proxy; '/__' paths are refused even when
    percent-encoded or reached through a redirect (QA H1, M1)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import quote

    hits: list[str] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    off = f"http://127.0.0.1:{srv.server_port}"
    try:
        def two_hop(tag: str) -> str:
            inner = f"{demo}/fixtures/redirect?to={quote(f'{off}/{tag}', safe='')}"
            return f"{demo}/fixtures/redirect?to={quote(inner, safe='')}"
        await session.page.goto(f"{demo}/login")
        await session.page.evaluate(
            """([img, frame, f]) => { const i = new Image(); i.src = img;
                 const fr = document.createElement('iframe'); fr.src = frame; document.body.appendChild(fr);
                 fetch(f).catch(() => 0); }""",
            [two_hop("img"), two_hop("iframe"), two_hop("fetch")])
        await session.page.goto(two_hop("top"))
        assert "Blocked by AgentPilot" in await session.page.inner_text("body")
        await asyncio.sleep(1)
        assert hits == []
        assert any(b["reason"] == "DOMAIN_NOT_ALLOWED" for b in session.egress_blocked)

        for path in ("/%5F%5Fstate", "/%255F%255Fstate", "/./__state", "/fixtures/redirect?to=/__state"):
            try:
                await session.page.goto(f"{demo}{path}")
            except Exception:  # noqa: BLE001 - refused by the route handler
                continue
            assert "Order ID" not in await session.page.content(), path  # the ground truth was not served
    finally:
        srv.shutdown()


@pytest.mark.parametrize(("html", "login"), [
    ('<form method="post"><input name="email" aria-label="Email"><input type="password" aria-label="Password">'
     '<button>Sign in</button></form>', True),
    ('<form method="post"><input name="new_email" aria-label="New email">'
     '<input type="password" aria-label="Current password"><button>Save</button></form>', False),
    ('<form method="post"><input name="owner" aria-label="New owner username">'
     '<input type="password" aria-label="Your password"><button>Continue</button></form>', False),
    ('<form method="post"><input name="username" aria-label="Username">'
     '<input type="password" autocomplete="new-password" aria-label="Password"><button>Sign in</button></form>', False),
    # QA H2 re-check: sign-in-shaped fields, but the page and the action say what the form really does
    ('<h1>Delete your account permanently</h1><form method="post" action="/account/delete">'
     '<input name="email" aria-label="Email"><input type="password" aria-label="Password">'
     '<button>Continue</button></form>', False),
    ('<h1>Sign in</h1><form method="post" action="/login"><input name="email" aria-label="Email">'
     '<input type="password" aria-label="Password"><button>Continue</button></form>', True),

    # QA H2 third check: destructive pages whose wording a deny-list missed; sign-in wording is now required
    ('<title>Sign in</title><h1>Disable account</h1><form method="post" action="/account/disable"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form>',
     False),
    ('<title>Sign in</title><h1>Leave team</h1><form method="post" action="/team/leave"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Next</button></form>',
     False),
    ('<title>Sign in</title><h1>Send money</h1><form method="post" action="/money/send"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form>',
     False),
    ('<title>Sign in</title><h1>Sign in</h1><form method="post" action="/login"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form><h4>Delete account</h4>',
     False),
    ('<title>Sign in</title><div class=title>Delete your account</div><form method="post" action="/x1"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form>',
     False),
    ('<title>Sign in</title><h2>Danger zone</h2><p>Permanently delete this workspace.</p><form method="post" action="/s"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form>',
     False),
    ('<h1>Account</h1><form method="post" action="/acct/a"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Continue</button></form>',
     False),
    ('<title>Log in | New Relic</title><h1>Welcome back</h1><form method="post" action="/login?next=/account/update"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Log in</button></form>',
     True),
    ('<title>Acme</title><form method="post" action="/session"><input name="email" aria-label="Email"><input type="password" aria-label="Password"><button>Sign in</button></form>',
     True),
])
async def test_only_plain_sign_in_forms_count_as_sign_in(session: BrowserSession, html: str, login: bool) -> None:
    """QA H2: a sign-in submit opens the write guard without its own approval, so the definition must not
    cover forms that change account data."""
    await session.page.set_content(html)
    obs = await observe(session, 3000)
    btn = next(e for e in obs.elements if e.get("_submit"))
    assert btn["_form"]["login"] is login


@pytest.mark.parametrize("chaos", ["none", "rename", "modal", "slow"])
async def test_demo_sign_in_page_is_a_sign_in_form_in_every_chaos_mode(session: BrowserSession, demo: str,
                                                                      chaos: str) -> None:
    await session.page.goto(f"{demo}/login?chaos={chaos}")
    obs = await observe(session, 3000)
    btn = next(e for e in obs.elements if e.get("_submit") and (e.get("_form") or {}).get("has_password"))
    assert btn["_form"]["login"] is True, btn


async def test_sign_in_form_key_survives_session_expiry_but_not_another_target(session: BrowserSession,
                                                                               demo: str) -> None:
    """D36: the sign-in exemption is bound to the form. /login and /login?expired=1 show the same form; a form on
    another path, with another action, or posting to its own URL with another query is a different one."""
    async def form() -> dict[str, Any]:
        obs = await observe(session, 3000)
        return next(e["_form"] for e in obs.elements if e.get("_submit") and (e.get("_form") or {}).get("has_password"))

    await session.page.goto(f"{demo}/login")
    key = (await form())["key"]
    await session.page.goto(f"{demo}/login?expired=1&next=/orders")
    assert (await form())["key"] == key
    await session.page.evaluate("document.getElementById('login-form').setAttribute('action', '/orders/1/delete')")
    assert (await form())["key"] != key
    await session.page.evaluate("document.getElementById('login-form').setAttribute('action', '/login');"
                                "history.pushState({}, '', '/account')")
    assert (await form())["key"] != key
    await session.page.evaluate("document.getElementById('login-form').removeAttribute('action');"
                                "history.pushState({}, '', '/login?view=a')")
    own = (await form())["key"]
    await session.page.evaluate("history.pushState({}, '', '/login?view=b')")
    assert (await form())["key"] != own

    await session.page.goto(f"{demo}/login")
    assert (await form())["login"] is True
    await session.page.evaluate("document.querySelector('#login-form button').setAttribute('formaction', '/x/delete')")
    assert (await form())["login"] is False  # the button sends the form somewhere else


LOGIN = ('<h1>{h}</h1><form id="f{n}" method="post" action="/login">{hidden}<input name="email" aria-label="Email">'
         '<input type="password" name="pw" aria-label="Password"><button>Sign in</button></form>')


async def _login_forms(session: BrowserSession, html: str) -> list[dict[str, Any]]:
    await session.page.set_content(html)
    obs = await observe(session, 3000)
    return [e["_form"] for e in obs.elements if e.get("type") == "password"]


@pytest.mark.parametrize("outside", [
    '<button form="f1" formaction="/archive">Archive workspace</button>',
    '<button form="f1" name="op" value="archive">Archive workspace</button>',
    '<input type="image" form="f1" alt="Archive workspace" src="x">',
    '<input form="f1" name="new_plan" aria-label="Plan">',
])
async def test_controls_outside_the_form_count(session: BrowserSession, outside: str) -> None:
    """QA F2a, Phase 4 fifth check: a form="..." button elsewhere on a sign-in page inherited the exemption."""
    page = LOGIN.format(h="Sign in", n=1, hidden="")
    assert (await _login_forms(session, page))[0]["login"] is True
    for html in (page + outside, outside + page):
        assert (await _login_forms(session, html))[0]["login"] is False


async def test_form_key_names_the_purpose(session: BrowserSession) -> None:
    """QA F2b: the same address and fields with another heading or hidden operation is another form."""
    async def key(h: str, hidden: str) -> str:
        return (await _login_forms(session, LOGIN.format(h=h, n=1, hidden=hidden)))[0]["key"]

    base = await key("Sign in", '<input type="hidden" name="next" value="/"><input type="hidden" name="csrf" value="a">')
    assert base == await key("Sign in", '<input type="hidden" name="next" value="/orders">'
                                        '<input type="hidden" name="csrf" value="b">')
    assert base != await key("Sign in to archive workspace 42", '<input type="hidden" name="next" value="/">'
                                                                '<input type="hidden" name="csrf" value="a">')
    ops = {await key("Sign in", f'<input type="hidden" name="op" value="{v}">') for v in ("login", "archive-42")}
    assert len(ops) == 2


async def test_sign_in_post_may_only_go_to_the_forms_action(session: BrowserSession, demo: str) -> None:
    """QA F2c: a submit handler that swaps the action cannot use the exemption."""
    await session.page.goto(f"{demo}/login")
    session.allow_writes, session.write_target = True, f"{demo}/login"
    await session.page.evaluate("const f = document.getElementById('login-form'); f.action = '/orders/1/delete';"
                                "HTMLFormElement.prototype.submit.call(f)")
    await asyncio.sleep(1)
    assert session.blocked_writes and session.blocked_writes[-1]["url"].endswith("/orders/1/delete")


async def test_form_fields_cannot_shadow_form_properties(session: BrowserSession) -> None:
    """QA R1, Phase 4 sixth check: a field named "method" made the observer throw and ended the run."""
    hidden = "".join(f'<input type="hidden" name="{n}" value="x">' for n in ("method", "id", "action", "elements", "getAttribute", "contains", "querySelectorAll"))
    form = (await _login_forms(session, LOGIN.format(h="Sign in", n=1, hidden=hidden)))[0]
    assert form["login"] is True and form["method"] == "post"


# --- Phase 4: blocked navigations and links to the open page (D39, D41) ----------------------------------

async def test_leave_error_page_returns_without_sending_anything(session: BrowserSession, demo: str) -> None:
    from app.agent.browser import leave_error_page
    services = FakeServices()
    await login(session, demo, services)
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/orders?status=Pending")
    _, _, after = await run_tool(session, services, "click", element_id=find(obs, "button", "Log out"))
    assert after.url.startswith("chrome-error:") and session.blocked_writes[-1]["url"].endswith("/logout")
    n = len(session.blocked_writes)
    assert await leave_error_page(session, obs.url) == "returned"
    back = await observe(session, 3000)
    assert back.url == obs.url and "Signed in as" in " ".join(back.alerts)  # still signed in: nothing was sent
    assert len(session.blocked_writes) == n
    # not on an error page, or no page to go back to: nothing happens
    assert not await leave_error_page(session, obs.url, wait_s=0)
    assert not await leave_error_page(session, "about:blank")
    assert not await leave_error_page(session, "http://off-list.example.com/")


async def test_link_to_the_open_page(session: BrowserSession, demo: str) -> None:
    services = FakeServices()
    await login(session, demo, services)
    _, _, obs = await run_tool(session, services, "navigate", url=f"{demo}/customers")
    result, checks, after = await run_tool(session, services, "click", element_id=find(obs, "link", "Customers"))
    assert all(c.passed for c in checks) and "already open" in result.data["note"]
    # a "#" link used as a button that does nothing is still a failed click
    await session.page.evaluate("() => { const a = document.createElement('a'); a.href = '#'; a.textContent = 'Menu';"
                                " a.addEventListener('click', (e) => e.preventDefault());"
                                " document.querySelector('main').prepend(a); }")
    obs = await observe(session, 3000)
    result, checks, _ = await run_tool(session, services, "click", element_id=find(obs, "link", "Menu"))
    assert "note" not in result.data and not all(c.passed for c in checks)


async def test_click_on_a_link_to_an_off_list_host_can_be_undone(session: BrowserSession, demo: str) -> None:
    from app.agent.browser import leave_error_page
    await session.page.goto(f"{demo}/login")
    await session.page.evaluate("() => { const a = document.createElement('a'); a.href = 'http://off-list.example.com/';"
                                " a.textContent = 'Partner'; document.querySelector('main').prepend(a); }")
    obs = await observe(session, 3000)
    await run_tool(session, FakeServices(), "click", element_id=find(obs, "link", "Partner"))
    assert session.blocked[-1].url.startswith("http://off-list.example.com")
    assert await leave_error_page(session, obs.url) == "returned" and session.page.url == f"{demo}/login"
