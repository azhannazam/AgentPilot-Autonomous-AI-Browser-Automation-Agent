"""The write guard over HTTPS (Phase 4 QA F1, D37): the egress proxy reads requests inside TLS, so senders that
Playwright's route handler never sees are checked too. Real Chromium, local TLS servers."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.agent.browser import BrowserSession, new_isolated_session

PAGE = b"""<html><body><a id=a href="/away" ping="/ping">away</a><script>
const t = (f) => { try { const r = f(); if (r && r.catch) r.catch(() => 0); } catch (e) {} };
t(() => navigator.sendBeacon('/beacon', 'd'));
t(() => fetch('/fetch', {method: 'POST', body: 'd'}));
t(() => fetchLater('/later', {method: 'POST', body: 'd', activateAfter: 300}));
t(() => new Worker('/w.js', {name: location.origin + '/worker'}));
t(() => new SharedWorker('/w.js', {name: location.origin + '/shared'}));
addEventListener('pagehide', () => {
  fetch('/unload-fetch', {method: 'POST', body: 'd', keepalive: true}); navigator.sendBeacon('/unload-beacon', 'd'); });
</script></body></html>"""
WORKER = b"fetch(self.name, {method: 'POST', body: 'd'}).catch(() => 0);"


class Site:
    def __init__(self, tmp: Path) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test site")])
        now = datetime.datetime.now(datetime.UTC)
        san = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=9)).add_extension(san, False)
                .sign(key, hashes.SHA256()))
        self.pem = tmp / "site.pem"
        self.pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.posts: list[str] = []
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _send(self, status: int, body: bytes, ctype: str = "text/html", **headers: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/w.js":
                    self._send(200, WORKER, "application/javascript")
                elif self.path == "/to-reserved":
                    self._send(302, b"", Location="/__state")
                elif self.path == "/__state":
                    self._send(200, b"GROUND TRUTH")
                else:
                    self._send(200, PAGE if self.path == "/" else b"plain page")

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.posts.append(self.path)
                self._send(200, b"ok")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.pem)
        self.srv.socket = tls.wrap_socket(self.srv.socket, server_side=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.srv.server_port}"

    async def session(self, tmp: Path, trusted: bool = True) -> BrowserSession:
        return await new_isolated_session(
            run_dir=tmp / "run", headless=True, is_host_allowed=lambda h: h == self.host, action_timeout_ms=8000,
            navigation_timeout_ms=8000,
            upstream_tls=ssl.create_default_context(cafile=str(self.pem)) if trusted else None)


@pytest.fixture
def site(tmp_path: Path) -> Any:
    s = Site(tmp_path)
    yield s
    s.srv.shutdown()


async def test_no_unapproved_write_leaves_over_https(site: Site, tmp_path: Path) -> None:
    s = await site.session(tmp_path)
    try:
        await s.page.goto(f"https://{site.host}/")
        await asyncio.sleep(1.5)
        await s.page.click("#a")
        await asyncio.sleep(1.5)
        assert site.posts == []
        blocked = {b["url"].rsplit("/", 1)[-1] for b in s.blocked_writes}
        assert {"beacon", "fetch", "later", "worker", "shared", "ping", "unload-fetch", "unload-beacon"} <= blocked
        s.allow_writes = True  # an approved action
        await s.page.evaluate("fetch('/approved', {method: 'POST', body: 'd'})")
        assert site.posts == ["/approved"]
    finally:
        await s.close()


async def test_https_redirect_hops_to_reserved_paths_are_blocked(site: Site, tmp_path: Path) -> None:
    s = await site.session(tmp_path)
    try:
        await s.page.goto(f"https://{site.host}/to-reserved")
        assert "GROUND TRUTH" not in await s.page.content()
        assert s.egress_blocked[-1]["reason"] == "RESERVED_PATH"
    finally:
        await s.close()


async def test_an_untrusted_certificate_is_refused(site: Site, tmp_path: Path) -> None:
    """Chromium accepts the proxy's key, so the proxy must do the real certificate check."""
    s = await site.session(tmp_path, trusted=False)
    try:
        resp = await s.page.goto(f"https://{site.host}/")
        assert resp is not None and resp.status == 502
        assert "certificate could not be verified" in await s.page.inner_text("body")
    finally:
        await s.close()
