"""Database invariants (WAL, FKs, CHECKs, append-only audit), audit chain, vault, passwords."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError, IntegrityError

from app.db import Database
from app.models import AuditLog, Run
from app.security import SessionSigner, hash_password, verify_password
from app.services import audit
from app.services.vault import Vault
from app.timeutil import now_iso


def test_pragmas(db: Database) -> None:
    with db.engine.connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert c.execute(text("PRAGMA busy_timeout")).scalar() == 5000


def test_check_constraints(db: Database, admin) -> None:  # type: ignore[no-untyped-def]
    def bad_status(s):  # type: ignore[no-untyped-def]
        s.add(Run(instruction="x", status="BOGUS", model_name="m", prompt_version="p", limits_json="{}",
                  created_by=admin.id, created_at=now_iso()))
        s.flush()
    with pytest.raises(IntegrityError):
        db.run(bad_status)

    def failed_without_code(s):  # type: ignore[no-untyped-def]
        s.add(Run(instruction="x", status="FAILED", finished_at=now_iso(), model_name="m", prompt_version="p",
                  limits_json="{}", created_by=admin.id, created_at=now_iso()))
        s.flush()
    with pytest.raises(IntegrityError):
        db.run(failed_without_code)


def test_foreign_keys_enforced(db: Database) -> None:
    def orphan(s):  # type: ignore[no-untyped-def]
        s.add(Run(instruction="x", model_name="m", prompt_version="p", limits_json="{}", created_by=999,
                  created_at=now_iso()))
        s.flush()
    with pytest.raises(IntegrityError):
        db.run(orphan)


def test_audit_chain_and_append_only(db: Database) -> None:
    for i in range(3):
        db.run(lambda s, i=i: audit.record(s, action=f"TEST_{i}", entity_type="test", detail={"i": i}))
    assert db.run(audit.verify_chain) == {"valid": True, "entries": 3, "first_bad_id": None}
    with pytest.raises(DatabaseError, match="append-only"):
        db.run(lambda s: s.execute(text("UPDATE audit_log SET action='X'")))
    with pytest.raises(DatabaseError, match="append-only"):
        db.run(lambda s: s.execute(text("DELETE FROM audit_log")))


def test_audit_chain_detects_tampering(db: Database) -> None:
    for i in range(3):
        db.run(lambda s, i=i: audit.record(s, action=f"TEST_{i}", entity_type="test"))
    with db.engine.begin() as c:  # simulate an attacker who drops the trigger
        c.execute(text("DROP TRIGGER audit_log_no_update"))
        c.execute(text("UPDATE audit_log SET action='FORGED' WHERE id=2"))
    res = db.run(audit.verify_chain)
    assert res["valid"] is False and res["first_bad_id"] == 2
    assert db.run(lambda s: s.get(AuditLog, 2).action) == "FORGED"


def test_vault_roundtrip_and_no_plaintext(db: Database, admin) -> None:  # type: ignore[no-untyped-def]
    v = Vault(Fernet.generate_key())
    row = db.run(lambda s: v.upsert(s, name="t", host_pattern="localhost:8080", username="u@example.test",
                                    password="pw-secret-value", user_id=admin.id))
    assert b"pw-secret-value" not in row.secret_enc
    cred = db.run(lambda s: v.resolve_by_name(s, "t"))
    assert cred is not None and cred.password == "pw-secret-value"


def test_password_hashing() -> None:
    h = hash_password("correct-horse-1")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct-horse-1") and not verify_password(h, "wrong-horse-1")
    with pytest.raises(ValueError):
        hash_password("short")


def test_session_signer() -> None:
    s = SessionSigner("secret", 60)
    tok = s.issue(7)
    assert s.read(tok) == 7
    assert s.read(tok + "x") is None
    assert SessionSigner("other", 60).read(tok) is None


def test_concurrent_audit_writers_keep_one_chain(db: Database) -> None:
    """QA M2, Phase 4: thread-pool endpoints and the agent loop write audit entries at the same time; each
    entry must link to the one before it, or verification reports tampering that never happened."""
    import threading

    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(40):
                db.run(lambda s, i=i: audit.record(s, action="TEST", entity_type="t", entity_id=n * 1000 + i))
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    result = db.run(audit.verify_chain)
    assert result["valid"] is True and result["entries"] == 160
