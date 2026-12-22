"""Per-run egress proxy (spec 12.2, BR-2): the browser's only way out.

Chromium is launched with ``--proxy-server`` pointing here and ``--proxy-bypass-list=<-loopback>``, so every
request goes through this proxy, including loopback ones. That covers each redirect hop, which Playwright's
route handler never sees (QA finding H1, Phase 4). Each request is checked before any byte leaves:

* plain HTTP (``GET http://host/path``): host allow-list, reserved ``/__`` paths, and the write guard
  (methods other than GET/HEAD/OPTIONS only while the current action may write);
* ``CONNECT host:port`` (HTTPS and WebSockets): host allow-list, then the same checks on the request inside. TLS is
  terminated here with a key made for this browser session, which Chromium is told to accept by its fingerprint
  (D37); the proxy verifies the real site's certificate on its own upstream connection. Without this, requests that
  Playwright does not route (shared workers, ``fetchLater``, beacons while a page unloads, redirect hops) could
  send data over HTTPS unseen (QA finding F1, Phase 4 fifth check).

A refused request gets ``403`` and is recorded on the session. Each forwarded request uses its own upstream
connection with ``Connection: close``, so one check covers exactly one request.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import hashlib
import logging
import random
import ssl
import tempfile
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

log = logging.getLogger(__name__)

BROWSER_PORTS = range(20000, 60000)
MAX_HEAD = 256 * 1024  # request or response head; long URLs up to this size work (QA, Phase 4)
IDLE_TIMEOUT = 60.0  # seconds without data before a forwarded connection is closed
CONNECT_TIMEOUT = 30.0  # seconds to reach a server, TLS handshake included
TUNNEL_IDLE = 300.0  # seconds without data in either direction before a CONNECT tunnel is closed
# check(method, host, path) -> refusal reason or None. ``path`` is None for CONNECT.
Checker = Callable[[str, str, str | None], str | None]
OnBlock = Callable[[str, str, str], None]  # (method, url, reason)

_HOP_HEADERS = {"connection", "proxy-connection", "keep-alive", "proxy-authorization", "te", "upgrade"}


def _forbidden(reason: str) -> bytes:
    body = (f"<!doctype html><title>Blocked</title><h1>Blocked by AgentPilot</h1><p>{reason}</p>").encode()
    return (b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, limit: int | None = None,
                idle: float | None = None) -> None:
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            size = 65536 if remaining is None else min(65536, remaining)
            chunk = await (asyncio.wait_for(reader.read(size), idle) if idle else reader.read(size))
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
            if remaining is not None:
                remaining -= len(chunk)
    except (ConnectionError, asyncio.IncompleteReadError, OSError, TimeoutError):
        pass


def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()


def _session_tls() -> tuple[ssl.SSLContext, str]:
    """A server context with a throw-away key, and the key's fingerprint for Chromium's accept list. The key lives
    in memory for one browser session; only that browser trusts it."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AgentPilot egress proxy")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.set_alpn_protocols(["http/1.1"])
    with tempfile.TemporaryDirectory() as d:  # load_cert_chain reads only from files
        f = Path(d) / "k.pem"
        f.write_bytes(pem)
        ctx.load_cert_chain(f)
    spki = key.public_key().public_bytes(serialization.Encoding.DER,
                                         serialization.PublicFormat.SubjectPublicKeyInfo)
    return ctx, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def _upstream_tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()  # verifies the certificate and the host name
    ctx.load_verify_locations(certifi.where())  # Windows fetches some roots only on demand
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


class EgressProxy:
    def __init__(self, check: Checker, on_block: OnBlock, upstream_tls: ssl.SSLContext | None = None) -> None:
        self.check, self.on_block = check, on_block
        self.server: asyncio.Server | None = None
        self.port = 0
        self.upstream_tls = upstream_tls or _upstream_tls()
        self._server_tls, self.spki = _session_tls()
        # Tunnels end at one of these two loopback servers (TLS or plain), which read the request inside. A
        # connection is served only if its source port was registered by _connect.
        self._inner: dict[bool, asyncio.Server] = {}
        self._targets: dict[int, tuple[str, int, str]] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def _listen(self) -> asyncio.Server:
        """Chromium refuses a proxy on a port it calls unsafe (2049, 5060, 6000, 6667, 10080, ...), and the system
        may hand out any port from 1024 up. All of them are below BROWSER_PORTS."""
        for _ in range(50):
            with contextlib.suppress(OSError):  # in use, or reserved by Windows
                return await asyncio.start_server(self._accept, "127.0.0.1", random.choice(BROWSER_PORTS),  # noqa: S311
                                                  limit=MAX_HEAD)
        return await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=MAX_HEAD)

    async def start(self) -> int:
        self.server = await self._listen()
        self.port = self.server.sockets[0].getsockname()[1]
        self._inner[True] = await asyncio.start_server(
            lambda r, w: self._spawn(self._handle_inner(r, w, True)), "127.0.0.1", 0, limit=MAX_HEAD,
            ssl=self._server_tls)
        self._inner[False] = await asyncio.start_server(
            lambda r, w: self._spawn(self._handle_inner(r, w, False)), "127.0.0.1", 0, limit=MAX_HEAD)
        return self.port

    async def close(self) -> None:
        servers = [srv for srv in (self.server, *self._inner.values()) if srv is not None]
        for srv in servers:
            srv.close()
        for t in list(self._tasks):
            t.cancel()
        for srv in servers:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(srv.wait_closed(), timeout=2)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._spawn(self._handle(reader, writer))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _refuse(self, writer: asyncio.StreamWriter, method: str, url: str, reason: str) -> None:
        log.warning("egress blocked", extra={"method": method, "url": url[:300], "reason": reason})
        with contextlib.suppress(Exception):
            self.on_block(method, url, reason)
        with contextlib.suppress(Exception):
            writer.write(_forbidden(reason))
            await writer.drain()
        _close(writer)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
            _close(writer)
            return
        if len(head) > MAX_HEAD:
            _close(writer)
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            _close(writer)
            return
        method = method.upper()
        if method == "CONNECT":
            await self._connect(reader, writer, target)
        else:
            await self._forward(reader, writer, method, target, version, lines[1:])

    async def _connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, target: str) -> None:
        host, _, port_s = target.rpartition(":")
        if not host or not port_s.isdigit():
            await self._refuse(writer, "CONNECT", target, "INVALID_TARGET")
            return
        port = int(port_s)
        netloc = host.lower() if port in (80, 443) else f"{host.lower()}:{port}"
        reason = self.check("CONNECT", netloc, None)
        if reason:
            await self._refuse(writer, "CONNECT", f"https://{target}", reason)
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            await writer.drain()
            first = await asyncio.wait_for(reader.read(65536), TUNNEL_IDLE)
        except (ConnectionError, OSError, TimeoutError):
            first = b""
        if not first:
            _close(writer)
            return
        # 0x16 starts a TLS handshake; anything else must be plain HTTP (Chromium tunnels ws:// this way).
        inner = self._inner[first[0] == 0x16]
        up_r, up_w = await asyncio.open_connection("127.0.0.1", inner.sockets[0].getsockname()[1])
        source = up_w.get_extra_info("sockname")[1]
        self._targets[source] = (host.strip("[]"), port, netloc)
        up_w.write(first)
        try:
            await self._join(reader, writer, up_r, up_w)
        finally:
            self._targets.pop(source, None)

    @staticmethod
    async def _join(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, up_r: asyncio.StreamReader,
                    up_w: asyncio.StreamWriter) -> None:
        # The tunnel ends when either side closes (QA P1, Phase 4: an upstream close never reached Chromium) or
        # when neither side has sent anything for TUNNEL_IDLE seconds.
        activity = [asyncio.get_running_loop().time()]

        async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            try:
                while chunk := await r.read(65536):
                    activity[0] = asyncio.get_running_loop().time()
                    w.write(chunk)
                    await w.drain()
            except (ConnectionError, asyncio.IncompleteReadError, OSError):
                pass

        async def idle_watch() -> None:
            while True:
                left = activity[0] + TUNNEL_IDLE - asyncio.get_running_loop().time()
                if left <= 0:
                    return
                await asyncio.sleep(left)

        tasks = [asyncio.ensure_future(c) for c in (pipe(reader, up_w), pipe(up_r, writer), idle_watch())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            _close(up_w)
            _close(writer)

    async def _forward(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str,
                       target: str, version: str, header_lines: list[str]) -> None:
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            await self._refuse(writer, method, target, "INVALID_TARGET")
            return
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        await self._relay(reader, writer, method, (parts.hostname, parts.port or 80, parts.netloc.lower()), path,
                          version, header_lines, secure=False, upgrade=False)

    async def _handle_inner(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secure: bool) -> None:
        """One request from inside a tunnel: the same checks as plain HTTP, with the tunnel's host."""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), TUNNEL_IDLE)
            lines = head.decode("latin-1").split("\r\n")
            method, path, version = lines[0].split(" ", 2)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError, TimeoutError,
                ValueError):
            _close(writer)
            return
        # Looked up after reading: _connect registers the target before it sends the first byte.
        target = self._targets.get(writer.get_extra_info("peername")[1])
        if target is None:  # not one of our tunnels
            _close(writer)
            return
        if not path.startswith("/") and path != "*":
            await self._refuse(writer, method, path, "INVALID_TARGET")
            return
        await self._relay(reader, writer, method.upper(), target, path, version, lines[1:], secure=secure,
                          upgrade=True)

    async def _relay(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str,
                     target: tuple[str, int, str], path: str, version: str, header_lines: list[str], *,
                     secure: bool, upgrade: bool) -> None:
        """Check one request, then send it on its own upstream connection and stream the answer back."""
        host, port, netloc = target
        reason = self.check(method, netloc, path.split("?", 1)[0])
        if reason:
            await self._refuse(writer, method, f"{'https' if secure else 'http'}://{netloc}{path}", reason)
            return
        headers: list[tuple[str, str]] = []
        length: int | None = None
        chunked = websocket = False
        for line in header_lines:
            if not line:
                continue
            name, _, value = line.partition(":")
            low = name.strip().lower()
            if low == "upgrade" and upgrade and method == "GET" and value.strip().lower() == "websocket":
                websocket = True
            if low in _HOP_HEADERS:
                continue
            if low == "content-length" and value.strip().isdigit():
                length = int(value.strip())
            if low == "transfer-encoding" and "chunked" in value.lower():
                chunked = True
            headers.append((name.strip(), value.strip()))
        if chunked and method in ("GET", "HEAD", "OPTIONS"):
            # Browsers never send this; the "body" could smuggle a second, unchecked request (QA, sixth check).
            await self._refuse(writer, method, f"{'https' if secure else 'http'}://{netloc}{path}", "INVALID_REQUEST")
            return
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(
                host, port, limit=MAX_HEAD, ssl=self.upstream_tls if secure else None,
                server_hostname=host if secure else None), CONNECT_TIMEOUT)
        except (OSError, TimeoutError) as exc:  # ssl.SSLError is an OSError
            log.warning("upstream connection failed", extra={"host": netloc, "error": str(exc)[:200]})
            why = "its security certificate could not be verified" if isinstance(
                exc, ssl.SSLCertVerificationError) else "the server could not be reached"
            body_502 = f"<!doctype html><title>Connection failed</title><p>AgentPilot: {why}.</p>".encode()
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Type: text/html\r\n"
                         b"Content-Length: " + str(len(body_502)).encode() + b"\r\n\r\n" + body_502)
            _close(writer)
            return
        body: asyncio.Future[None] | None = None
        try:
            connection = "Connection: Upgrade\r\nUpgrade: websocket" if websocket else "Connection: close"
            out = f"{method} {path} {version}\r\n" + "".join(f"{n}: {v}\r\n" for n, v in headers) + \
                f"{connection}\r\n\r\n"
            up_w.write(out.encode("latin-1"))
            await up_w.drain()
            # Request body: exactly Content-Length bytes; a chunked body until the server answers and closes.
            if length:
                body = asyncio.ensure_future(_pipe(reader, up_w, length))
            elif chunked:
                body = asyncio.ensure_future(_pipe(reader, up_w))
            # The response head is rewritten to "Connection: close", so the browser never reuses this connection for
            # another request, even if the server ignores our "Connection: close" (QA N4, Phase 4). The body is
            # streamed until the server closes or goes quiet.
            while True:
                resp_head = await asyncio.wait_for(up_r.readuntil(b"\r\n\r\n"), IDLE_TIMEOUT)
                lines = resp_head.decode("latin-1").split("\r\n")
                status = lines[0].split(" ", 2)[1] if " " in lines[0] else ""
                if not (status.startswith("1") and status != "101"):  # skip 100 Continue, 103 Early Hints
                    break
            if websocket and status == "101":
                writer.write(resp_head)
                await self._join(reader, writer, up_r, up_w)
            else:
                kept = [ln for ln in lines[1:] if ln and ln.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
                writer.write(("\r\n".join([lines[0], *kept, "Connection: close"]) + "\r\n\r\n").encode("latin-1"))
                await _pipe(up_r, writer, idle=IDLE_TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError, TimeoutError):
            pass
        finally:
            if body is not None:
                body.cancel()
            _close(up_w)
            _close(writer)
