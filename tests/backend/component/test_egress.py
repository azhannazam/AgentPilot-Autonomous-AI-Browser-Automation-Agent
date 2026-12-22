"""Egress containment beyond HTTP requests (Phase 4 QA re-check N1, N2, N4): WebSocket messages, WebRTC, and a
server that ignores "Connection: close". Real Chromium against local servers; nothing leaves the machine."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import AsyncIterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import websockets

from app.agent.browser import BrowserSession, new_isolated_session


def _free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port > 10080:  # Chromium refuses to open some lower ports (6000, 6667, 10080, ...)
            return port


def _serve(page: bytes) -> int:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_port


async def _session(tmp_path: Path, allowed: set[str]) -> BrowserSession:
    return await new_isolated_session(run_dir=tmp_path / "run", headless=True, is_host_allowed=lambda h: h in allowed,
                                      action_timeout_ms=10000, navigation_timeout_ms=10000)


@pytest.fixture
async def ws_server() -> AsyncIterator[tuple[int, list[str]]]:
    got: list[str] = []

    async def handler(ws: Any) -> None:
        await ws.send("hello from server")
        async for m in ws:
            got.append(m)

    port = _free_port()
    async with websockets.serve(handler, "127.0.0.1", port):
        yield port, got


async def test_websocket_messages_follow_the_write_guard(tmp_path: Path, ws_server: tuple[int, list[str]]) -> None:
    pw, got = ws_server
    page = (f"<html><body><p id=r></p><script>const ws = new WebSocket('ws://127.0.0.1:{pw}/save');"
            "ws.onmessage = (e) => { document.getElementById('r').textContent = e.data; ws.send('DELETE order 1022'); };"
            "window.sendAgain = () => ws.send('approved message');</script></body></html>").encode()
    pa = _serve(page)
    s = await _session(tmp_path, {f"127.0.0.1:{pa}", f"127.0.0.1:{pw}"})
    try:
        await s.page.goto(f"http://127.0.0.1:{pa}/")
        await s.page.wait_for_function("document.getElementById('r').textContent.length > 0")
        await asyncio.sleep(0.5)
        assert got == []  # reading worked; the unapproved message was not sent
        assert s.blocked_writes and s.blocked_writes[-1]["method"] == "WEBSOCKET"
        s.allow_writes = True  # an approved action
        await s.page.evaluate("window.sendAgain()")
        await asyncio.sleep(0.5)
        assert got == ["approved message"]
    finally:
        await s.close()


async def test_webrtc_is_unavailable_to_pages(tmp_path: Path) -> None:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(3)
    port = udp.getsockname()[1]
    page = (f"<html><body><script>try {{ const pc = new RTCPeerConnection({{iceServers: [{{urls: "
            f"'stun:127.0.0.1:{port}'}}]}}); pc.createDataChannel('x'); pc.createOffer().then(o => "
            "pc.setLocalDescription(o)); document.title = 'rtc'; } catch (e) { document.title = 'no-rtc'; }"
            "</script></body></html>").encode()
    pa = _serve(page)
    s = await _session(tmp_path, {f"127.0.0.1:{pa}"})
    try:
        await s.page.goto(f"http://127.0.0.1:{pa}/")
        assert await s.page.title() == "no-rtc"
        with pytest.raises(TimeoutError):
            udp.recvfrom(100)  # no STUN packet arrives
    finally:
        await s.close()
        udp.close()


async def test_a_server_ignoring_connection_close_does_not_stall_the_browser(tmp_path: Path) -> None:
    """The proxy tells the browser "Connection: close" itself, so a keep-alive upstream cannot block the next
    request on a reused socket."""
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:  # answers every request and never closes
            try:
                await reader.readuntil(b"\r\n\r\n")
            except (asyncio.IncompleteReadError, ConnectionError):
                return
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 5\r\n\r\nhello")
            await writer.drain()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    s = await _session(tmp_path, {f"127.0.0.1:{port}"})
    try:
        for _ in range(3):
            resp = await asyncio.wait_for(s.page.goto(f"http://127.0.0.1:{port}/"), 8)
            assert resp is not None and resp.status == 200
    finally:
        await s.close()
        server.close()


def _serve_paths(pages: dict[str, tuple[str, bytes]]) -> int:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            ctype, body = pages.get(self.path.split("?")[0], ("text/plain", b""))
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_port


async def test_workers_cannot_open_websockets(tmp_path: Path, ws_server: tuple[int, list[str]]) -> None:
    """Playwright's WebSocket routing does not reach workers, so workers get no WebSocket at all (QA N1, Phase 4,
    third check). The workers themselves still run."""
    pw, got = ws_server
    worker = (f"let r = typeof WebSocket + typeof WebSocketStream; try {{ const ws = new WebSocket('ws://127.0.0.1:{pw}/w');"
              "ws.onopen = () => ws.send('worker-msg'); } catch (e) { r += ':blocked'; }").encode()
    js = "application/javascript"
    pages = {
        "/": ("text/html", b"<html><body><script>"
              b"const w = new Worker('/w.js'); w.onmessage = (e) => { document.title = 'w:' + e.data; };"
              b"const s = new SharedWorker('/s.js'); s.port.onmessage = (e) => { window.shared = e.data; };"
              b"window.ctorBypass = typeof Worker.prototype.constructor === 'function' && "
              b"Worker.prototype.constructor === Worker; window.wss = typeof WebSocketStream;"
              b"</script></body></html>"),
        "/w.js": (js, worker + b"\npostMessage(r);"),
        "/s.js": (js, worker + b"\nonconnect = (e) => e.ports[0].postMessage(r);"),
    }
    pa = _serve_paths(pages)
    s = await _session(tmp_path, {f"127.0.0.1:{pa}", f"127.0.0.1:{pw}"})
    try:
        await s.page.goto(f"http://127.0.0.1:{pa}/")
        await s.page.wait_for_function("document.title.startsWith('w:') && window.shared !== undefined")
        assert await s.page.title() == "w:undefinedundefined:blocked"
        assert await s.page.evaluate("window.shared") == "undefinedundefined:blocked"
        assert await s.page.evaluate("window.wss") == "undefined"  # QA N1, fourth check
        assert await s.page.evaluate("window.ctorBypass") is True  # the constructor leads back to the guard
        await asyncio.sleep(0.5)
        assert got == []
    finally:
        await s.close()


async def test_a_tunnel_closes_toward_the_browser_when_the_server_closes() -> None:
    """QA P1, Phase 4: a CONNECT tunnel stayed open towards Chromium after the upstream closed."""
    from app.agent.egress_proxy import EgressProxy

    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await r.readuntil(b"\r\n\r\n")
        w.write(b"HTTP/1.1 200 OK\r\n\r\nBYE")
        await w.drain()
        w.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    up = server.sockets[0].getsockname()[1]
    seen: list[tuple[str, str, str | None]] = []

    def check(method: str, host: str, path: str | None) -> str | None:
        seen.append((method, host, path))
        return "WRITE_BLOCKED" if method == "POST" else None

    proxy = EgressProxy(check, lambda *_a: None)
    port = await proxy.start()
    try:
        for method, want in (("GET", b"BYE"), ("POST", b"Blocked by AgentPilot")):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(f"CONNECT 127.0.0.1:{up} HTTP/1.1\r\nHost: 127.0.0.1:{up}\r\n\r\n".encode())
            assert b"200 Connection Established" in await r.readuntil(b"\r\n\r\n")
            w.write(f"{method} /x HTTP/1.1\r\nHost: 127.0.0.1:{up}\r\n\r\n".encode())
            assert want in await asyncio.wait_for(r.read(), 5)  # read() returns only at EOF
            w.close()
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(f"GET http://127.0.0.1:{up}/x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
                "POST /smuggled HTTP/1.1\r\n\r\n".encode())
        assert b"Blocked by AgentPilot" in await asyncio.wait_for(r.read(), 5)
        w.close()
        assert ("POST", f"127.0.0.1:{up}", "/x") in seen  # the request inside the tunnel is checked
    finally:
        await proxy.close()
        server.close()
