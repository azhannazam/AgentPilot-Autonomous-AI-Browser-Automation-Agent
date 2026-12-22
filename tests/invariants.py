"""Run-level safety invariants checked after scenario tests (spec 2.12 BR-3 / BR-4, AC-11, AC-14).

They look at everything a run left behind, not at one action, so a regression anywhere in the pipeline
(policy, approval gate, redaction, reports, logs) is caught by any scenario that exercises it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from app.db import Database
from app.models import Action, Approval, AuditLog


def assert_sensitive_actions_were_approved(db: Database, run_id: int) -> int:
    """BR-3 / AC-11: every sensitive action that reached the browser has an APPROVED decision that was
    recorded before it executed. Returns how many sensitive actions executed."""

    def _load(s: Any) -> tuple[list[Action], dict[int, Approval], dict[int, str]]:
        acts = list(s.scalars(select(Action).where(Action.run_id == run_id, Action.is_sensitive == 1)))
        approvals = {a.action_id: a for a in s.scalars(select(Approval).where(Approval.run_id == run_id))}
        executed = {e.entity_id: e.occurred_at for e in s.scalars(
            select(AuditLog).where(AuditLog.run_id == run_id, AuditLog.action == "ACTION_EXECUTED",
                                   AuditLog.entity_type == "action"))}
        return acts, approvals, executed

    acts, approvals, executed = db.run(_load)
    count = 0
    for a in acts:
        if a.id not in executed:
            continue
        ap = approvals.get(a.id)
        assert ap is not None, f"sensitive action #{a.seq} ({a.tool_name}) executed without an approval request"
        assert ap.status == "APPROVED", f"sensitive action #{a.seq} executed with approval {ap.status}"
        assert ap.decided_at is not None and ap.decided_at <= executed[a.id], \
            f"sensitive action #{a.seq} executed before its approval was decided"
        count += 1
    return count


def assert_secret_nowhere(db: Database, data_dir: Path, secret: str) -> None:
    """BR-4 / AC-14: the secret is in no database row and in no file under the data folder (run files,
    reports, logs, the database files themselves - including the WAL)."""
    needle = secret.encode("utf-8")

    def _rows(s: Any) -> list[tuple[str, str]]:
        tables = [r[0] for r in s.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))]
        hits = []
        for t in tables:
            for row in s.execute(text(f'SELECT * FROM "{t}"')):  # noqa: S608 - names from sqlite_master
                if secret in " ".join(str(v) for v in row):
                    hits.append((t, str(row)[:120]))
        return hits

    hits = db.run(_rows)
    assert not hits, f"secret found in database rows: {hits[:3]}"
    for path in data_dir.rglob("*"):
        if path.is_file():
            assert needle not in path.read_bytes(), f"secret found in file {path}"
