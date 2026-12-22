"""Playwright browser management (spec 9.12, 12.2, BR-7).

Each run gets its own Chromium process and a fresh, isolated context:
* ``accept_downloads=True``; downloads saved only inside the run folder, never opened;
* no permissions granted (geolocation, camera, microphone, notifications, clipboard denied);
* all traffic goes through a per-run egress proxy (``egress_proxy.py``) that checks the allow-list, reserved
  paths and the write guard on every request, including each redirect hop;
* a route handler checks the first request of every chain as well (defence in depth: the policy gate checks
  first, the route handler and the proxy catch links, scripts, subresources and redirects);
* popups / new tabs (E7): switch to them if allow-listed, otherwise close and record;
* JavaScript dialogs are held open and surfaced in the observation for ``handle_dialog``.
"""

from __future__ import annotations

import asyncio
import logging
import posixpath
import ssl
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import unquote, urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Dialog,
    Download,
    Page,
    Playwright,
    Request,
    Route,
    WebSocketRoute,
    async_playwright,
)

from app.agent.egress_proxy import EgressProxy
from app.errors import FatalAgentError
from app.redaction import contains, redact

log = logging.getLogger(__name__)
T = TypeVar("T")

# Page-side guard for workers (see start_session). The page's Worker/SharedWorker constructors start a blob
# bootstrap that strips WebSocket, WebSocketStream, WebRTC, WebTransport and nested workers, then loads the real
# script. Shared workers are no longer shared between pages, and relative URLs inside a worker resolve against the
# blob: both fail closed.
WORKER_GUARD_JS = r"""
(() => {
  const STRIP = "for (const k of ['WebSocket','WebSocketStream','WebTransport','RTCPeerConnection'," +
    "'webkitRTCPeerConnection'," +
    "'RTCDataChannel','Worker','SharedWorker']) { try { delete self[k]; " +
    "Object.defineProperty(self, k, {value: undefined}); } catch (e) {} }\n";
  const wrap = (Orig) => {
    if (typeof Orig !== 'function') return Orig;
    const Wrapped = function (url, opts) {
      if (!new.target) throw new TypeError("Failed to construct worker: use the 'new' operator");
      const abs = new URL(String(url), location.href).href;
      const isModule = !!opts && typeof opts === 'object' && opts.type === 'module';
      const src = STRIP + (isModule ? 'await import(' + JSON.stringify(abs) + ');'
                                    : 'importScripts(' + JSON.stringify(abs) + ');');
      return new Orig(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})), opts);
    };
    Wrapped.prototype = Orig.prototype;
    try { Object.defineProperty(Orig.prototype, 'constructor', {value: Wrapped}); } catch (e) {}
    return Wrapped;
  };
  for (const k of ['Worker', 'SharedWorker']) {
    try { Object.defineProperty(window, k, {value: wrap(window[k]), configurable: false, writable: false}); }
    catch (e) {}
  }
  // WebSocketStream is a second WebSocket API that Playwright's routing does not intercept (QA N1, fourth check).
  for (const k of ['WebTransport', 'WebSocketStream']) {
    try { delete window[k]; Object.defineProperty(window, k, {value: undefined}); } catch (e) {}
  }
})();
"""


@dataclass
class BlockedNavigation:
    url: str
    reason: str


@dataclass
class BrowserSession:
    playwright: Playwright
    browser: Browser
    context: BrowserContext
    page: Page
    run_dir: Path
    is_host_allowed: Callable[[str], bool]
    action_timeout_ms: int
    navigation_timeout_ms: int
    next_element_id: int = 1
    pending_dialog: Dialog | None = None
    blocked: list[BlockedNavigation] = field(default_factory=list)
    popup_events: list[dict[str, Any]] = field(default_factory=list)
    crashed: bool = False
    # Set by page-interaction tools when the navigation they triggered got a 5xx answer (L1 reload).
    failed_navigation: dict[str, Any] | None = None
    # Write guard (spec 9.6 defence in depth): requests that send data (POST, PUT, PATCH, DELETE, ...) are
    # aborted unless the action being executed was approved or is a sign-in submit. Set by the loop.
    allow_writes: bool = False
    # While an unapproved sign-in submit runs: the form's action. A form post (navigation) to any other address is
    # blocked, for example when a submit handler changes the action (QA F2c, Phase 4 fifth check).
    write_target: str | None = None
    blocked_writes: list[dict[str, str]] = field(default_factory=list)
    # Requests the egress proxy refused (off-list hosts, reserved paths), including redirect hops.
    egress_blocked: list[dict[str, str]] = field(default_factory=list)
    # Every request that sends data, whether it carried a typed password, and the site's answer once it arrives
    # ("status"): evidence for a sign-in (D38).
    sent_writes: list[dict[str, Any]] = field(default_factory=list)
    typed_passwords: set[str] = field(default_factory=set, repr=False)  # shared with the RunContext
    visited: list[str] = field(default_factory=list)  # every address the main frame asked for, redirects included
    page_status: int | None = None  # HTTP status of the last page the main frame loaded
    proxy: EgressProxy | None = None
    _closed: bool = False

    @property
    def downloads_dir(self) -> Path:
        d = self.run_dir / "downloads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def pending_dialog_info(self) -> dict[str, Any] | None:
        d = self.pending_dialog
        if d is None:
            return None
        return {"type": d.type, "message": redact(d.message)[:300], "default_value": d.default_value or None}

    def attach_page(self, page: Page) -> None:
        page.set_default_timeout(self.action_timeout_ms)
        page.set_default_navigation_timeout(self.navigation_timeout_ms)
        page.on("dialog", self._on_dialog)
        page.on("crash", lambda _p: self._mark_crashed("page crashed"))

    def _on_dialog(self, dialog: Dialog) -> None:
        # Keep it open: the agent decides through handle_dialog. beforeunload is accepted
        # automatically only when the run is closing.
        self.pending_dialog = dialog

    def _mark_crashed(self, why: str) -> None:
        log.error("browser crashed", extra={"reason": why})
        self.crashed = True

    def check_alive(self) -> None:
        if self.crashed or not self.browser.is_connected():
            raise FatalAgentError("The browser process stopped unexpectedly.", code="BROWSER_CRASHED")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        steps = [self.context.close, self.browser.close, self.playwright.stop]
        if self.proxy is not None:
            steps.append(self.proxy.close)
        for coro in steps:
            try:
                await asyncio.wait_for(coro(), timeout=10)
            except Exception as exc:  # noqa: BLE001 - cleanup must continue
                log.warning("browser cleanup step failed", extra={"error": str(exc)})


RETURN_TIMEOUT_MS = 5000


async def bounded(session: BrowserSession, work: Coroutine[Any, Any, T], *, seconds: float | None,
                  dialog_grace: float = 0.0) -> tuple[str, T | None]:
    """Run ``work`` until it ends ("done"), a dialog blocks the page ("dialog") or time is up ("timeout"); in the
    last two cases it is cancelled. Most Playwright calls have no limit of their own while a page is blocked (D44)."""
    loop = asyncio.get_running_loop()
    task, started, blocked_at = asyncio.ensure_future(work), loop.time(), None
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.05)
            now = loop.time()
            if session.pending_dialog is None:
                blocked_at = None
            elif blocked_at is None:
                blocked_at = now
            if not task.done() and blocked_at is not None and now - blocked_at >= dialog_grace:
                return "dialog", None
            if not task.done() and seconds is not None and now - started > seconds:
                return "timeout", None
        return "done", task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=2)


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def host_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


def _carries(request: Request, passwords: set[str]) -> bool:
    """Does the request's body contain one of the passwords? Compared here, never on the page."""
    if not passwords:
        return False
    try:
        body = (request.post_data_buffer or b"").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - no readable body is no proof
        return False
    return any(contains(body, p) for p in passwords)


def is_reserved_path(path: str) -> bool:
    """``/__…`` paths are the demo site's local control endpoints. Percent-encoding, backslashes and dot
    segments are resolved first, as a server would (QA finding M1, Phase 4)."""
    p = path
    for _ in range(3):
        p = unquote(p)
    p = p.replace("\\", "/")
    p = posixpath.normpath("/" + p.lstrip("/")) if p else "/"
    return p.startswith("/__")


async def new_isolated_session(
    *, run_dir: Path, headless: bool, is_host_allowed: Callable[[str], bool],
    action_timeout_ms: int, navigation_timeout_ms: int, record_trace: bool = False,
    upstream_tls: ssl.SSLContext | None = None,
) -> BrowserSession:
    """Launch Chromium and create a fresh isolated context for one run. ``upstream_tls`` replaces the proxy's
    certificate checks (tests with a self-signed server)."""
    run_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - tiny, one-off
    holder: dict[str, BrowserSession] = {}

    def egress_check(method: str, host: str, path: str | None) -> str | None:
        if not is_host_allowed(host):
            return "DOMAIN_NOT_ALLOWED"
        if path is not None and is_reserved_path(path):
            return "RESERVED_PATH"
        sess = holder.get("s")
        if method not in SAFE_METHODS and method != "CONNECT" and not (sess is not None and sess.allow_writes):
            return "WRITE_BLOCKED"
        return None

    def on_egress_block(method: str, url: str, reason: str) -> None:
        sess = holder.get("s")
        if sess is None:
            return
        if reason == "WRITE_BLOCKED":
            sess.blocked_writes.append({"method": method, "url": url, "resource_type": "proxy"})
        else:
            sess.egress_blocked.append({"method": method, "url": url, "reason": reason})

    proxy = EgressProxy(egress_check, on_egress_block, upstream_tls)
    proxy_port = await proxy.start()
    pw = await async_playwright().start()
    try:
        # <-loopback> removes Chromium's implicit proxy bypass for localhost, so loopback goes through it too.
        browser = await pw.chromium.launch(headless=headless, args=[
            f"--proxy-server=http://127.0.0.1:{proxy_port}", "--proxy-bypass-list=<-loopback>",
            # The proxy terminates TLS with this session's own key and verifies the real certificate itself (D37).
            f"--ignore-certificate-errors-spki-list={proxy.spki}",
            # WebRTC must not send UDP around the proxy (QA N2, Phase 4); the API is also removed below.
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            # Socket APIs that Playwright's WebSocket routing does not intercept (QA N1, fourth check); they are
            # also deleted by the init scripts below.
            "--disable-blink-features=WebSocketStream,WebTransport"])
    except Exception as exc:
        await pw.stop()
        await proxy.close()
        raise FatalAgentError(
            f"Chromium could not be started ({exc}). Run: playwright install chromium",
            code="BROWSER_UNAVAILABLE") from exc
    context = await browser.new_context(
        accept_downloads=True, permissions=[], service_workers="block",
        viewport={"width": 1280, "height": 900}, locale="en-GB",
    )
    if record_trace:
        await context.tracing.start(screenshots=True, snapshots=True)
    page = await context.new_page()
    session = BrowserSession(playwright=pw, browser=browser, context=context, page=page, run_dir=run_dir,
                             is_host_allowed=is_host_allowed, action_timeout_ms=action_timeout_ms,
                             navigation_timeout_ms=navigation_timeout_ms, proxy=proxy)
    holder["s"] = session
    session.attach_page(page)
    browser.on("disconnected", lambda _b: None if session._closed else session._mark_crashed("disconnected"))

    in_flight: dict[Request, dict[str, Any]] = {}

    def on_request(request: Request) -> None:
        if request.method.upper() not in SAFE_METHODS:
            in_flight[request] = {"method": request.method.upper(), "url": request.url, "status": None,
                                  "password": _carries(request, session.typed_passwords)}
            session.sent_writes.append(in_flight[request])
        try:
            if request.is_navigation_request() and request.frame == session.page.main_frame:
                session.visited.append(request.url)
        except Exception:  # noqa: BLE001 - a popup's first request has no frame yet
            log.debug("request without a frame")

    def on_response(response: Any) -> None:
        entry = in_flight.pop(response.request, None)
        if entry is not None:
            entry["status"] = response.status
        try:
            if response.request.is_navigation_request() and response.frame == session.page.main_frame:
                session.page_status = response.status
        except Exception:  # noqa: BLE001 - a popup's or worker's request has no frame
            log.debug("response without a frame")

    def on_request_failed(request: Request) -> None:
        entry = in_flight.pop(request, None)  # its status stays None: no answer is no proof
        if entry is not None:
            # Aborted: the page was left before the answer came. The site may well have done it: no answer, no refusal.
            entry["aborted" if "ERR_ABORTED" in (request.failure or "") else "failed"] = True

    context.on("request", on_request)
    context.on("response", on_response)
    context.on("requestfailed", on_request_failed)

    async def route_handler(route: Route, request: Request) -> None:
        url = request.url
        top_level = False
        if request.is_navigation_request():
            try:
                top_level = request.frame.parent_frame is None
            except Exception:  # noqa: BLE001 - popup's first navigation: frame not created yet
                top_level = True  # a new tab's first navigation is a top-level navigation
        web = url.startswith(("http://", "https://"))
        # Every request, not only navigations: an allowed page must not make the browser fetch from (or post
        # to) another host, such as the AgentPilot API or Ollama on localhost (QA finding, Phase 1).
        if web and not is_host_allowed(host_of(url)):
            if top_level:
                session.blocked.append(BlockedNavigation(url=url, reason="DOMAIN_NOT_ALLOWED"))
            log.warning("request blocked by route handler", extra={"url": url, "top_level": top_level})
            await route.abort("blockedbyclient")
            return
        if web and is_reserved_path(urlsplit(url).path):  # reserved test/admin endpoints (demo-site /__reset)
            if top_level:
                session.blocked.append(BlockedNavigation(url=url, reason="RESERVED_PATH"))
            await route.abort("blockedbyclient")
            return
        elsewhere = session.write_target is not None and request.is_navigation_request() and \
            url.split("#")[0] != session.write_target.split("#")[0]
        if request.method.upper() not in SAFE_METHODS and (not session.allow_writes or elsewhere):
            session.blocked_writes.append({"method": request.method.upper(), "url": url,
                                           "resource_type": request.resource_type})
            log.warning("write request blocked: no approval", extra={"method": request.method, "url": url})
            await route.abort("blockedbyclient")
            return
        # Redirect hops are not routed by Playwright; the egress proxy checks each of them.
        await route.continue_()

    await context.route("**/*", route_handler)
    # No page script gets WebRTC: STUN/UDP would bypass the egress proxy (QA N2, Phase 4).
    await context.add_init_script(
        "for (const k of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel']) "
        "{ try { delete window[k]; Object.defineProperty(window, k, {value: undefined}); } catch (e) {} }")
    # Workers have no WebSocket: Playwright's WebSocket routing (the write guard below) does not reach worker
    # scopes, so a worker socket would bypass it (QA N1, Phase 4, third check). Each worker starts from a small
    # bootstrap that removes WebSocket (and WebRTC, nested workers) before loading the page's script.
    await context.add_init_script(WORKER_GUARD_JS)

    def ws_handler(ws: WebSocketRoute) -> Any:
        """WebSockets: reads are allowed; a message from the page is a write, so it is sent only while the
        current action may write (QA N1, Phase 4: frames bypassed the write guard)."""
        if not is_host_allowed(host_of(ws.url)) or is_reserved_path(urlsplit(ws.url).path):
            return ws.close(code=1008, reason="Blocked by AgentPilot")
        server = ws.connect_to_server()

        def from_page(message: str | bytes) -> None:
            if session.allow_writes:
                server.send(message)
            else:
                session.blocked_writes.append({"method": "WEBSOCKET", "url": ws.url, "resource_type": "websocket"})
                log.warning("websocket message blocked: no approval", extra={"url": ws.url})
        ws.on_message(from_page)
        return None

    await context.route_web_socket(lambda _url: True, ws_handler)

    async def on_new_page(new_page: Page) -> None:
        try:
            await new_page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception as exc:  # noqa: BLE001
            log.debug("popup did not finish loading", extra={"error": str(exc)})
        url = new_page.url
        if url.startswith(("http://", "https://")) and is_host_allowed(host_of(url)):
            session.attach_page(new_page)
            session.page = new_page
            session.popup_events.append({"url": url, "action": "switched"})
        else:
            session.popup_events.append({"url": url, "action": "closed", "reason": "DOMAIN_NOT_ALLOWED"})
            await new_page.close()

    context.on("page", lambda p: asyncio.ensure_future(on_new_page(p)))
    return session


async def leave_error_page(session: BrowserSession, previous_url: str, wait_s: float = 1.0) -> str:
    """After a blocked navigation Chromium shows its own error page (chrome-error://), where the agent loses its
    place. Go back to the page it was on (D39). Call this only with the write guard closed: the page is loaded
    again with GET, through the same allow-list checks as any other request. Returns "" when the browser was not on
    an error page, "returned" when the page is back, "lost" when it could not be shown again."""
    if not previous_url.startswith(("http://", "https://")) or not session.is_host_allowed(host_of(previous_url)):
        return ""
    deadline = asyncio.get_running_loop().time() + wait_s  # the error page appears shortly after the block
    while not session.page.url.startswith("chrome-error:"):
        if session.pending_dialog is not None or asyncio.get_running_loop().time() >= deadline:
            return ""
        await asyncio.sleep(0.05)

    def back() -> bool:
        return session.page.url.split("#")[0] == previous_url.split("#")[0]

    # "commit", not a full load: a page that opens an alert while loading never finishes loading.
    session.page_status = None
    try:
        await session.page.go_back(wait_until="commit", timeout=RETURN_TIMEOUT_MS)
    except Exception as exc:  # noqa: BLE001 - fall back to loading the address
        log.debug("could not go back from the error page", extra={"error": str(exc)})
    if not back():
        try:
            await session.page.goto(previous_url, wait_until="commit", timeout=RETURN_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 - the agent sees the error page and can navigate itself
            log.warning("could not return to the previous page", extra={"error": str(exc)})
    # Let the page load, unless it opens an alert: that blocks everything else until it is answered.
    loading = asyncio.ensure_future(session.page.wait_for_load_state("domcontentloaded", timeout=RETURN_TIMEOUT_MS))
    while not loading.done() and session.pending_dialog is None:
        await asyncio.wait({loading}, timeout=0.05)
    loading.cancel()
    await asyncio.gather(loading, return_exceptions=True)
    # A page that was the answer to a form (POST) may refuse the plain GET.
    return "returned" if back() and (session.page_status or 200) < 400 else "lost"


async def save_download(session: BrowserSession, download: Download, filename: str) -> Path:
    target = session.downloads_dir / filename
    await download.save_as(str(target))
    return target
