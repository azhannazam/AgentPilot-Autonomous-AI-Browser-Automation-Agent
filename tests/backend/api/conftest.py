"""API test fixtures: an app with the real run worker, logged in as the first admin."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from api_helpers import ADMIN, H
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def make_client(settings: Settings, demo: str) -> Iterator[Callable[..., TestClient]]:
    opened: list[TestClient] = []

    def _make(llm: Any, start_worker: bool = True, **overrides: Any) -> TestClient:
        s = settings.model_copy(update={"start_worker": start_worker, **overrides})
        c = TestClient(create_app(s, llm=llm))
        c.__enter__()
        opened.append(c)
        r = c.post("/api/v1/setup/admin", json=ADMIN, headers=H)
        assert r.status_code in (201, 403), r.text
        if r.status_code == 403:
            assert c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]},
                          headers=H).status_code == 200
        return c

    yield _make
    for c in opened:
        c.__exit__(None, None, None)
