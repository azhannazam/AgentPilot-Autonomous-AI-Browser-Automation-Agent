"""Admin endpoints (spec 2.10, 7.2): allow-list, credential vault, users. Roles are enforced server-side."""

from __future__ import annotations

import json

from api_helpers import H, create
from sqlalchemy import select

from app.agent.llm.scripted import ScriptedLLM
from app.models import AuditLog, Credential

NEW_SECRET = "Sup3r-secret-value-77"  # noqa: S105 - test value


def _audit(c) -> str:
    state = c.app.state.ap
    return state.db.run(lambda s: json.dumps([[a.action, a.detail_json] for a in s.scalars(select(AuditLog))],
                                             default=str))


def _login_as(c, username: str, password: str) -> None:
    c.post("/api/v1/auth/logout", headers=H)
    r = c.post("/api/v1/auth/login", json={"username": username, "password": password}, headers=H)
    assert r.status_code == 200, r.text


def test_allowed_domains_add_validate_delete(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    before = {d["host_pattern"] for d in c.get("/api/v1/allowed-domains").json()}
    r = c.post("/api/v1/allowed-domains", json={"host_pattern": " *.Example.ORG ", "note": "docs"}, headers=H)
    assert r.status_code == 201, r.text
    added = r.json()
    assert added["host_pattern"] == "*.example.org"
    assert c.post("/api/v1/allowed-domains", json={"host_pattern": "*.example.org"},
                  headers=H).status_code == 409
    for bad in ("*", "http://example.org", "exa mple.org", ""):
        resp = c.post("/api/v1/allowed-domains", json={"host_pattern": bad}, headers=H)
        assert resp.status_code in (400, 422), bad
    assert c.delete(f"/api/v1/allowed-domains/{added['id']}", headers=H).status_code == 204
    assert {d["host_pattern"] for d in c.get("/api/v1/allowed-domains").json()} == before
    assert c.delete(f"/api/v1/allowed-domains/{added['id']}", headers=H).status_code == 404
    audit = _audit(c)
    assert "ALLOWED_DOMAIN_ADDED" in audit and "ALLOWED_DOMAIN_REMOVED" in audit


def test_credentials_are_write_only(make_client, settings) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    r = c.post("/api/v1/credentials", json={"name": "shop", "host_pattern": "shop.example.test",
                                            "username": "buyer@example.test", "password": NEW_SECRET}, headers=H)
    assert r.status_code == 201, r.text
    cred = r.json()
    assert set(cred) == {"id", "name", "host_pattern", "note", "created_at", "updated_at"}
    assert c.post("/api/v1/credentials", json={"name": "shop", "host_pattern": "x.test", "username": "u",
                                               "password": "p"}, headers=H).status_code == 409
    # names must fit the {{cred:name.field}} placeholder grammar
    assert c.post("/api/v1/credentials", json={"name": "my shop", "host_pattern": "x.test", "username": "u",
                                               "password": "p"}, headers=H).status_code == 400
    # partial update: password only; the stored username is kept
    r = c.put(f"/api/v1/credentials/{cred['id']}", json={"password": NEW_SECRET + "-2", "note": "rotated"},
              headers=H)
    assert r.status_code == 200 and r.json()["note"] == "rotated"
    state = c.app.state.ap
    resolved = state.db.run(lambda s: state.vault.resolve(
        s.scalars(select(Credential).where(Credential.name == "shop")).one()))
    assert resolved.username == "buyer@example.test" and resolved.password == NEW_SECRET + "-2"
    # secrets appear in no response, and not in the audit trail or the database in clear text
    blob = json.dumps(c.get("/api/v1/credentials").json()) + _audit(c)
    assert NEW_SECRET not in blob and "buyer@example.test" not in blob
    raw = (settings.resolved_data_dir / "app.db").read_bytes()
    assert NEW_SECRET.encode() not in raw and b"buyer@example.test" not in raw
    assert c.delete(f"/api/v1/credentials/{cred['id']}", headers=H).status_code == 204
    assert [x["name"] for x in c.get("/api/v1/credentials").json()] == ["demo"]


def test_credential_in_use_by_unfinished_run_cannot_be_deleted(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    demo_id = c.get("/api/v1/credentials").json()[0]["id"]
    run_id = create(c, demo, "uses the demo credentials", credential_name="demo")  # stays QUEUED: no worker
    r = c.delete(f"/api/v1/credentials/{demo_id}", headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFLICT"
    c.post(f"/api/v1/runs/{run_id}/cancel", headers=H)
    assert c.delete(f"/api/v1/credentials/{demo_id}", headers=H).status_code == 204
    assert c.get(f"/api/v1/runs/{run_id}").status_code == 200  # the finished run is kept


def test_admin_only_endpoints_refuse_operator_and_viewer(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    for role in ("operator", "viewer"):
        r = c.post("/api/v1/users", json={"username": role + "1", "display_name": role, "password": "role-password-1",
                                          "role": role}, headers=H)
        assert r.status_code == 201, r.text
    admin_calls = [
        ("post", "/api/v1/allowed-domains", {"host_pattern": "a.test"}),
        ("delete", "/api/v1/allowed-domains/1", None),
        ("post", "/api/v1/credentials", {"name": "x", "host_pattern": "a.test", "username": "u", "password": "p"}),
        ("put", "/api/v1/credentials/1", {"note": "n"}),
        ("delete", "/api/v1/credentials/1", None),
        ("get", "/api/v1/settings", None),
        ("put", "/api/v1/settings", {"max_run_seconds": 600}),
        ("get", "/api/v1/users", None),
        ("patch", "/api/v1/users/1", {"display_name": "x"}),
    ]
    for role in ("operator", "viewer"):
        _login_as(c, role + "1", "role-password-1")
        for method, url, body in admin_calls:
            kwargs = {"json": body} if body is not None else {}
            resp = getattr(c, method)(url, headers=H, **kwargs)
            assert resp.status_code == 403, (role, method, url, resp.status_code)
    # viewers do not even see credential names (D10 lets operators read them for the New Task form)
    assert c.get("/api/v1/credentials").status_code == 403
    assert c.get("/api/v1/tools").status_code == 200 and c.get("/api/v1/allowed-domains").status_code == 200


def test_admin_cannot_lock_themselves_out(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    me = c.get("/api/v1/auth/me").json()
    for body in ({"is_active": False}, {"role": "operator"}):
        r = c.patch(f"/api/v1/users/{me['id']}", json=body, headers=H)
        assert r.status_code == 400, body
    assert c.patch(f"/api/v1/users/{me['id']}", json={"display_name": "Chief"}, headers=H).json()[
        "display_name"] == "Chief"
    r = c.post("/api/v1/users", json={"username": "olly", "display_name": "Olly", "password": "role-password-1",
                                      "role": "operator"}, headers=H)
    uid = r.json()["id"]
    assert c.patch(f"/api/v1/users/{uid}", json={"is_active": False}, headers=H).json()["is_active"] is False
    c.post("/api/v1/auth/logout", headers=H)
    assert c.post("/api/v1/auth/login", json={"username": "olly", "password": "role-password-1"},
                  headers=H).status_code == 401


def test_retention_purges_old_finished_runs_but_keeps_evaluation_runs(make_client, settings, demo) -> None:
    """Spec 12.5: retention setting, default keep."""
    from datetime import timedelta

    from sqlalchemy import update

    from app.models import Run
    from app.services.artifacts import run_dir
    from app.services.retention import purge_expired_runs
    from app.timeutil import to_iso, utcnow

    c = make_client(ScriptedLLM({}), start_worker=False)
    state = c.app.state.ap
    ids = [create(c, demo, f"task {i}") for i in range(4)]
    old, recent = to_iso(utcnow() - timedelta(days=40)), to_iso(utcnow() - timedelta(days=2))
    finished = {ids[0]: ("SUCCEEDED", old, 0), ids[1]: ("CANCELLED", recent, 0), ids[2]: ("SUCCEEDED", old, 1)}
    def _finish(s) -> None:
        for rid, (status, at, ev) in finished.items():
            s.execute(update(Run).where(Run.id == rid).values(status=status, finished_at=at, is_evaluation=ev))
    state.db.run(_finish)
    data_dir = settings.resolved_data_dir
    for rid in ids:
        (run_dir(data_dir, rid)).mkdir(parents=True, exist_ok=True)

    assert purge_expired_runs(state.db, data_dir) == []  # default 0: keep everything
    assert c.put("/api/v1/settings", json={"run_retention_days": -1}, headers=H).status_code == 400
    assert c.put("/api/v1/settings", json={"run_retention_days": 30}, headers=H).status_code == 200
    assert purge_expired_runs(state.db, data_dir) == [ids[0]]
    left = state.db.run(lambda s: sorted(r for r in s.scalars(select(Run.id))))
    assert left == sorted(ids[1:])  # recent, evaluation and unfinished runs stay
    assert not run_dir(data_dir, ids[0]).exists() and run_dir(data_dir, ids[1]).exists()
    assert "RUNS_PURGED" in _audit(c)


def test_password_reset_and_deactivation_end_the_users_sessions(make_client) -> None:
    """QA L5, Phase 4: only sign-out revoked sessions; an admin's password reset did not."""
    from fastapi.testclient import TestClient

    c = make_client(ScriptedLLM({}), start_worker=False)
    r = c.post("/api/v1/users", json={"username": "op2", "display_name": "Op", "password": "op-password-123",
                                      "role": "operator"}, headers=H)
    uid = r.json()["id"]
    other = TestClient(c.app)  # the operator's own browser
    assert other.post("/api/v1/auth/login", json={"username": "op2", "password": "op-password-123"},
                      headers=H).status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 200
    assert c.patch(f"/api/v1/users/{uid}", json={"password": "new-password-456"}, headers=H).status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 401
    assert c.get("/api/v1/auth/me").status_code == 200  # the admin's own session is untouched
