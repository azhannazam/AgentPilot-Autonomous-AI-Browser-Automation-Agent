"""The UI server used for phone access (``vite preview``, ``npm run lan``) must not let a client choose its own
address (Phase 5, D59).

Uvicorn trusts ``X-Forwarded-For`` from 127.0.0.1, which is where the UI server's proxy connects from. If the proxy
passed a phone's own ``X-Forwarded-For`` through, a device on the LAN could send a new fake address with each
attempt and never reach the sign-in lockout (spec 12.1: 5 failures in 15 minutes). The proxy drops those headers.

    npm --prefix frontend run build
    backend/.venv/Scripts/python -m pytest tests/e2e/test_lan_proxy.py -m e2e
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from e2e.stack_helpers import ADMIN_PASSWORD, CSRF, make_out_dir, start_stack
from fakes.scripted_llm import ship_order_script

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def stack() -> Iterator[dict[str, str]]:
    out: Path = make_out_dir("lanproxy")
    with start_stack(out, ship_order_script) as urls:
        yield urls


def test_forwarded_headers_from_a_client_do_not_reset_the_sign_in_lockout(stack: dict[str, str]) -> None:
    front = stack["front"]
    with httpx.Client(base_url=front) as c:
        r = c.post("/api/v1/setup/admin", headers=CSRF,
                   json={"username": "admin", "display_name": "Admin", "password": ADMIN_PASSWORD})
        assert r.status_code == 201, r.text
        codes = []
        for i in range(7):
            spoof = {**CSRF, "X-Forwarded-For": f"10.9.8.{i}", "X-Real-IP": f"10.9.7.{i}",
                     "Forwarded": f"for=10.9.6.{i}"}
            codes.append(c.post("/api/v1/auth/login", headers=spoof,
                                json={"username": "admin", "password": "wrong-password"}).status_code)
        assert codes[:5] == [401] * 5, codes
        assert codes[5:] == [429, 429], f"a client-chosen address reset the lockout: {codes}"
