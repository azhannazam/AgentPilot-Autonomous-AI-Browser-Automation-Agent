"""API tests: setup, auth, CSRF, roles, validation, run creation and history (spec 7, 12.1)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.agent.llm.scripted import ScriptedLLM
from app.config import Settings
from app.main import create_app

H = {"X-Requested-With": "agentpilot"}
ADMIN = {"username": "admin", "display_name": "Admin", "password": "admin-password-1"}


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, llm=ScriptedLLM({}))
    with TestClient(app) as c:
        yield c


def setup_admin(c: TestClient) -> None:
    r = c.post("/api/v1/setup/admin", json=ADMIN, headers=H)
    assert r.status_code == 201, r.text


def test_health_is_public(client: TestClient) -> None:
    body = client.get("/api/v1/health").json()
    assert body["db"] == "ok" and body["ollama"] == "scripted" and body["demo_site"] == "ok"


def test_first_run_setup_then_disabled(client: TestClient) -> None:
    assert client.get("/api/v1/setup/status").json() == {"needs_setup": True}
    setup_admin(client)
    assert client.get("/api/v1/setup/status").json() == {"needs_setup": False}
    r = client.post("/api/v1/setup/admin", json={**ADMIN, "username": "second"}, headers=H)
    assert r.status_code == 403
    # setup seeded the demo credential set and allow-list
    domains = client.get("/api/v1/allowed-domains").json()
    assert any(d["host_pattern"] == "localhost:8080" for d in domains)


def test_csrf_header_required(client: TestClient) -> None:
    r = client.post("/api/v1/setup/admin", json=ADMIN)
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_HEADER_MISSING"


def test_short_password_rejected(client: TestClient) -> None:
    r = client.post("/api/v1/setup/admin", json={**ADMIN, "password": "short"}, headers=H)
    assert r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_login_logout_and_auth_required(client: TestClient) -> None:
    setup_admin(client)
    client.cookies.clear()
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"},
                       headers=H).status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]}, headers=H)
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert "httponly" in r.headers["set-cookie"].lower()
    assert client.get("/api/v1/auth/me").json()["username"] == "admin"


def test_login_rate_limited(client: TestClient) -> None:
    setup_admin(client)
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "nope-nope-nope"}, headers=H)
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]}, headers=H)
    assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"


def test_roles_enforced(client: TestClient) -> None:
    setup_admin(client)
    r = client.post("/api/v1/users", json={"username": "viewer1", "display_name": "V", "password": "viewer-pass-1",
                                           "role": "viewer"}, headers=H)
    assert r.status_code == 201
    client.post("/api/v1/auth/login", json={"username": "viewer1", "password": "viewer-pass-1"}, headers=H)
    r = client.post("/api/v1/runs", json={"instruction": "Open the demo site"}, headers=H)
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert client.get("/api/v1/users").status_code == 403
    assert client.get("/api/v1/runs").status_code == 200  # viewer may read


def test_create_run_validation_and_history(client: TestClient, demo: str) -> None:
    setup_admin(client)
    ok = client.post("/api/v1/runs", json={"instruction": "Open the demo website and log in.",
                                           "start_url": "http://localhost:8080", "credential_name": "demo"},
                     headers=H)
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["status"] == "QUEUED" and body["events_url"].endswith("/events")

    off_list = client.post("/api/v1/runs", json={"instruction": "x", "start_url": "https://example.com"}, headers=H)
    assert off_list.status_code == 403 and off_list.json()["error"]["code"] == "DOMAIN_NOT_ALLOWED"
    bad_scheme = client.post("/api/v1/runs", json={"instruction": "x", "start_url": "file:///etc/passwd"}, headers=H)
    assert bad_scheme.status_code == 400 and bad_scheme.json()["error"]["code"] == "INVALID_URL"
    too_long = client.post("/api/v1/runs", json={"instruction": "x" * 2001}, headers=H)
    assert too_long.status_code == 400
    empty = client.post("/api/v1/runs", json={"instruction": "   "}, headers=H)
    assert empty.status_code == 400
    no_cred = client.post("/api/v1/runs", json={"instruction": "x", "credential_name": "nope"}, headers=H)
    assert no_cred.status_code == 400

    hist = client.get("/api/v1/runs?page=1&page_size=10&q=log in").json()
    assert hist["total"] == 1 and hist["items"][0]["id"] == body["id"]
    assert client.get("/api/v1/runs?status=SUCCEEDED").json()["total"] == 0
    detail = client.get(f"/api/v1/runs/{body['id']}").json()
    assert detail["limits"]["max_actions_per_run"] == 40 and detail["plan"] is None
    assert client.get("/api/v1/runs/9999").status_code == 404


def test_tools_registry_has_no_code_execution_tools(client: TestClient) -> None:
    setup_admin(client)
    names = {t["name"] for t in client.get("/api/v1/tools").json()}
    assert {"navigate", "click", "type_text", "extract_table", "save_csv", "click_and_download",
            "step_done"} <= names
    assert not names & {"evaluate_javascript", "run_shell", "read_file"}


def test_security_headers(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
