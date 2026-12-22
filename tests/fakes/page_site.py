"""A tiny web site for one test: pages the demo site does not have (rejections, odd forms, slow or hostile pages)."""

from __future__ import annotations

import contextlib
import random
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

# path -> (status, html[, headers]), or a function of (method, body) returning that
Reply = tuple[Any, ...]
Routes = dict[str, "Reply | Callable[[str, str], Reply]"]

SIGN_IN = ("<title>Sign in</title><main><h1>Sign in</h1><form method=post action='/login'>"
           "<label>Email<input name=email></label><label>Password<input type=password name=password></label>"
           "<button>Sign in</button></form></main>")


def page(body: str, title: str = "Page") -> str:
    return f"<title>{title}</title><main><h1>{title}</h1>{body}</main>"


class PageSite:
    def __init__(self, routes: Routes) -> None:
        self.log: list[tuple[str, str, str]] = []  # (method, path, body)
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _reply(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                site.log.append((self.command, self.path, body))
                route = routes.get(urlsplit(self.path).path, (404, "<h1>Not found</h1>"))
                status, html, *headers = route(self.command, body) if callable(route) else route
                data = html.encode()
                with contextlib.suppress(OSError):  # the browser went away
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    for k, v in (headers[0] if headers else {}).items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            do_GET = do_POST = _reply

        class Server(ThreadingHTTPServer):
            allow_reuse_address = False  # on Windows it would allow sharing a port that is in use

        while True:  # not port 0: the system may pick a low port, and Chromium refuses some of those
            with contextlib.suppress(OSError):
                self._server = Server(("127.0.0.1", random.randrange(20000, 60000)), Handler)
                break
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def writes(self) -> list[tuple[str, str, str]]:
        return [r for r in self.log if r[0] != "GET"]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
