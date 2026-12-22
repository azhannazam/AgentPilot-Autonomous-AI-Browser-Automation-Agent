"""Milestone M1: the scripted LLM completes the reference scenario on the real demo site."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path

from fakes.scripted_llm import REFERENCE_INSTRUCTION, reference_llm
from sqlalchemy import select

from app.models import (
    Action,
    Approval,
    Artifact,
    AuditLog,
    LLMCall,
    PlanStep,
    Run,
    RunEvent,
)
from app.services import audit
from app.services.runs import create_run

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "demo-site"))
from seed import seed_summary


async def test_reference_scenario_scripted(demo, make_harness, db, admin, settings) -> None:
    h = make_harness(reference_llm(demo))
    run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=REFERENCE_INSTRUCTION,
                                      model_name="scripted-fake", start_url=demo, credential_name="demo"))

    status = await h.run(run.id)

    final = db.run(lambda s: s.get(Run, run.id))
    assert status == "SUCCEEDED", (final.failure_code, final.failure_message)
    assert final.finished_at is not None
    truth = seed_summary()

    # All five steps verified
    steps = db.run(lambda s: list(s.scalars(select(PlanStep).where(PlanStep.run_id == run.id)
                                            .order_by(PlanStep.step_no))))
    assert [st.status for st in steps] == ["SUCCEEDED"] * 5

    # CSV equals the seeded pending orders (compared programmatically, spec 13.4)
    csv_art = db.run(lambda s: s.scalars(select(Artifact).where(Artifact.run_id == run.id,
                                                                Artifact.kind == "CSV")).one())
    content = (settings.resolved_data_dir / csv_art.file_path).read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(content)))
    assert sorted(r["Order ID"] for r in rows) == sorted(truth["pending_ids"])
    assert all(r["Status"] == "Pending" for r in rows)

    # Summary figures equal computed values
    assert final.outcome_summary is not None
    assert str(truth["pending_count"]) in final.outcome_summary
    assert truth["pending_total"] in final.outcome_summary

    # Credential entry was approved by a human (BR-3), once per credential set (Q5 default)
    approvals = db.run(lambda s: list(s.scalars(select(Approval).where(Approval.run_id == run.id))))
    assert len(approvals) == 1 and approvals[0].status == "APPROVED"
    sensitive = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id,
                                                                     Action.is_sensitive == 1))))
    assert len(sensitive) == 1 and json.loads(sensitive[0].sensitivity_reasons_json) == ["CREDENTIAL_ENTRY"]

    # BR-4: the password never appears in stored data; placeholders are kept
    actions = db.run(lambda s: list(s.scalars(select(Action).where(Action.run_id == run.id))))
    assert any("{{cred:demo.password}}" in a.args_json for a in actions)
    blobs = [a.args_json + (a.result_json or "") + (a.verification_json or "") for a in actions]
    blobs += [e.payload_json for e in db.run(lambda s: list(s.scalars(select(RunEvent))))]
    blobs += [c.request_json + (c.response_json or "") for c in db.run(lambda s: list(s.scalars(select(LLMCall))))]
    blobs += [a.detail_json or "" for a in db.run(lambda s: list(s.scalars(select(AuditLog))))]
    assert not any("demo-password-123" in b for b in blobs)

    # Every action recorded its checks; screenshots exist; audit chain verifies
    executed = [a for a in actions if a.status == "SUCCEEDED"]
    assert executed and all(a.verification_json for a in executed)
    shots = db.run(lambda s: list(s.scalars(select(Artifact).where(Artifact.run_id == run.id,
                                                                   Artifact.kind == "SCREENSHOT"))))
    assert shots
    assert db.run(audit.verify_chain)["valid"] is True
