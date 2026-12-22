"""DEVELOPER DIAGNOSTIC: run the reference scenario with the real Ollama model, headless, no UI.

Uses a throw-away database under evaluation/tmp/. Sensitive actions still go through the approval
gate (BR-3); with --auto-approve this script decides them as a dedicated 'diagnostic' user and
records the note "auto-approved by run_reference.py". Without the flag, approvals expire.
This is not the product flow - real runs are approved by a human in the UI (Phase 2+).

Usage (from repo root, demo site running on :8080, Ollama running):
    backend/.venv/Scripts/python scripts/run_reference.py --auto-approve
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
from typing import Any

from sqlalchemy import select

from app.agent.approvals import ApprovalGate
from app.agent.llm.gateway import LLMGateway
from app.agent.llm.ollama import OllamaClient
from app.agent.loop import AgentDeps, AgentLoop
from app.agent.prompts import PROMPT_VERSION
from app.config import REPO_ROOT, Settings
from app.db import Database, migrate
from app.models import Action, Approval, LLMCall, PlanStep, Run
from app.security import hash_password
from app.services import bootstrap
from app.services.events import EventBus
from app.services.runs import create_run
from app.services.vault import Vault, load_or_create_key
from app.timeutil import now_iso

INSTRUCTION = ("Open the demo website, log in using the provided test account, find all pending orders, "
               "export them to CSV and generate a summary.")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto-approve", action="store_true")
    ap.add_argument("--model", default=None)
    args = ap.parse_args()

    out_dir = REPO_ROOT / "evaluation" / "tmp" / f"reference_{int(time.time())}"
    shutil.rmtree(out_dir, ignore_errors=True)
    settings = Settings(data_dir=out_dir, start_worker=False)
    if args.model:
        settings.ollama_model = args.model
    migrate(settings.database_url)
    db = Database(settings.database_url)
    vault = Vault(load_or_create_key(out_dir))

    def _setup(s: Any) -> int:
        from app.models import User
        u = User(username="diagnostic", display_name="Diagnostic script", role="admin",
                 password_hash=hash_password("not-used-diagnostic-0"), created_at=now_iso())
        s.add(u)
        s.flush()
        bootstrap.bootstrap(s, settings, vault)
        return u.id

    user_id = db.run(_setup)
    client = OllamaClient(settings.ollama_base_url, settings.ollama_model, timeout_s=600,
                          num_ctx=settings.ollama_num_ctx)
    print("self-test:", await client.self_test())
    events = EventBus(db)
    gate = ApprovalGate(db, events)
    loop = AgentLoop(AgentDeps(db=db, gateway=LLMGateway(db, client, PROMPT_VERSION), events=events,
                               approvals=gate, vault=vault, data_dir=settings.resolved_data_dir,
                               demo_host=settings.demo_host))
    run = db.run(lambda s: create_run(s, user_id=user_id, instruction=INSTRUCTION,
                                      model_name=settings.ollama_model, start_url=settings.demo_site_url,
                                      credential_name="demo"))

    q = events.subscribe(run.id)

    async def printer() -> None:
        while True:
            ev = await q.get()
            p = ev.payload
            if ev.type == "action.proposed":
                print(f"  #{p['seq']} step {p['step_no']} PROPOSE {p['tool']} {json.dumps(p['args'])[:120]}"
                      f"  ({(p.get('reasoning') or '')[:80]})", flush=True)
            elif ev.type in ("action.result", "action.invalid", "action.blocked"):
                print(f"     -> {ev.type} {p.get('status', '')} {p.get('error') or p.get('message') or ''}"[:200],
                      flush=True)
            elif ev.type == "approval.requested" and args.auto_approve:
                gate.decide(p["approval_id"], approve=True, user_id=user_id,
                            note="auto-approved by run_reference.py (developer diagnostic)")
                print(f"     [auto-approved {p['reasons']}]", flush=True)
            else:
                print(f"[{ev.type}] {json.dumps(p)[:300]}", flush=True)

    t = asyncio.create_task(printer())
    started = time.time()
    status = await loop.execute_run(run.id)
    await asyncio.sleep(0.2)
    t.cancel()
    await client.aclose()

    def _summary(s: Any) -> dict[str, Any]:
        r = s.get(Run, run.id)
        calls = list(s.scalars(select(LLMCall).where(LLMCall.run_id == run.id)))
        return {
            "status": r.status, "failure_code": r.failure_code, "failure_message": r.failure_message,
            "outcome_summary": r.outcome_summary, "actions": r.action_count, "llm_calls": r.llm_call_count,
            "retries": r.retry_count, "replans": r.replan_count,
            "llm_seconds": round(sum((c.duration_ms or 0) for c in calls) / 1000, 1),
            "steps": [(st.step_no, st.status, st.description) for st in
                      s.scalars(select(PlanStep).where(PlanStep.run_id == run.id).order_by(PlanStep.id))],
            "action_statuses": [(a.seq, a.tool_name, a.status, a.error_type) for a in
                                s.scalars(select(Action).where(Action.run_id == run.id).order_by(Action.seq))],
            "approvals": [(a.status, a.note) for a in s.scalars(select(Approval).where(Approval.run_id == run.id))],
        }

    summary = {**db.run(_summary), "wall_seconds": round(time.time() - started, 1), "model": settings.ollama_model,
               "data_dir": str(out_dir)}
    print(json.dumps(summary, indent=1))
    (out_dir / "diagnostic_summary.json").write_text(json.dumps(summary, indent=1))
    db.dispose()
    return 0 if status == "SUCCEEDED" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
