"""Audit log API (spec 7.2, FR-RP-4): filters, ordering, pagination, roles and hash-chain verification."""

from __future__ import annotations

from api_helpers import H
from sqlalchemy import select, text, update

from app.agent.llm.scripted import ScriptedLLM
from app.models import AuditLog


def _setup(c) -> None:
    for host in ("a.example.org", "b.example.org"):
        assert c.post("/api/v1/allowed-domains", json={"host_pattern": host}, headers=H).status_code == 201
    r = c.post("/api/v1/users", json={"username": "viewer1", "display_name": "V", "password": "viewer-pass-123",
                                      "role": "viewer"}, headers=H)
    assert r.status_code == 201, r.text


def test_audit_filters_order_and_pagination(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    _setup(c)
    page = c.get("/api/v1/audit?action=ALLOWED_DOMAIN_ADDED").json()
    assert page["total"] == 2 and all(i["action"] == "ALLOWED_DOMAIN_ADDED" for i in page["items"])
    assert page["items"][0]["detail"]["host_pattern"] == "b.example.org"  # newest first by default
    asc = c.get("/api/v1/audit?action=ALLOWED_DOMAIN_ADDED&order=asc").json()
    assert [i["id"] for i in asc["items"]] == sorted(i["id"] for i in page["items"])
    assert "USER_CREATED" in page["actions"]

    prefix = c.get("/api/v1/audit?action=allowed_domain_*").json()
    expected = sum(c.get(f"/api/v1/audit?action={a}").json()["total"]
                   for a in page["actions"] if a.startswith("ALLOWED_DOMAIN_"))
    assert prefix["total"] == expected >= 2
    # "_" and "%" in a prefix are literal, not LIKE wildcards
    assert c.get("/api/v1/audit?action=ALLOWED%25*").json()["total"] == 0
    assert c.get("/api/v1/audit?action=ALLOWED_DOMAIN_ADDE_*").json()["total"] == 0

    by_admin = c.get("/api/v1/audit?actor=admin").json()
    assert by_admin["total"] >= 3 and all(i["actor"] == "admin" for i in by_admin["items"])
    assert c.get("/api/v1/audit?actor=nobody").json()["total"] == 0
    users = c.get("/api/v1/audit?actor=USER").json()
    assert all(i["actor_type"] == "USER" for i in users["items"])

    today = page["items"][0]["occurred_at"][:10]
    assert c.get(f"/api/v1/audit?to={today}&action=ALLOWED_DOMAIN_ADDED").json()["total"] == 2  # whole day
    assert c.get("/api/v1/audit?from=2999-01-01").json()["total"] == 0

    p1 = c.get("/api/v1/audit?page_size=1&page=1").json()
    p2 = c.get("/api/v1/audit?page_size=1&page=2").json()
    assert len(p1["items"]) == 1 and p1["items"][0]["id"] != p2["items"][0]["id"]
    assert c.get("/api/v1/audit?order=sideways").status_code in (400, 422)


def test_chain_verification_detects_tampering_and_is_admin_only(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    _setup(c)
    ok = c.get("/api/v1/audit/verify").json()
    assert ok["valid"] is True and ok["entries"] >= 3

    state = c.app.state.ap
    target = state.db.run(lambda s: s.scalars(select(AuditLog.id).where(
        AuditLog.action == "ALLOWED_DOMAIN_ADDED").order_by(AuditLog.id)).first())
    # The database refuses updates (append-only trigger); an attacker with file access could drop it.
    def _tamper(s) -> None:
        s.execute(text("DROP TRIGGER audit_log_no_update"))
        s.execute(update(AuditLog).where(AuditLog.id == target).values(detail_json='{"host_pattern": "evil.example"}'))
    state.db.run(_tamper)
    bad = c.get("/api/v1/audit/verify").json()
    assert bad["valid"] is False and bad["first_bad_id"] == target

    c.post("/api/v1/auth/logout", headers=H)
    assert c.post("/api/v1/auth/login", json={"username": "viewer1", "password": "viewer-pass-123"},
                  headers=H).status_code == 200
    assert c.get("/api/v1/audit").status_code == 200  # any signed-in user may read
    assert c.get("/api/v1/audit/verify").status_code == 403
    c.post("/api/v1/auth/logout", headers=H)
    assert c.get("/api/v1/audit").status_code == 401


def test_audit_rows_cannot_be_changed_or_deleted(make_client) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    state = c.app.state.ap
    import pytest
    from sqlalchemy.exc import IntegrityError
    for stmt in ("UPDATE audit_log SET action = 'X'", "DELETE FROM audit_log"):
        with pytest.raises(IntegrityError, match="append-only"):
            state.db.run(lambda s, q=stmt: s.execute(text(q)))
