"""Execution report generator (spec 9.10, 7.3 "Report", BR-6).

The JSON report is built from the database only; Markdown and HTML are rendered from it with
Jinja2 (autoescaped for HTML). Reports are generated for every terminal status and stored as
REPORT_JSON / REPORT_MD / REPORT_HTML artifacts. Regeneration replaces the previous files.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import delete, select

from app.agent.describe import describe_action
from app.agent.secrets import display
from app.config import APP_VERSION
from app.db import Database
from app.models import Action, Approval, Artifact, Plan, PlanStep, Run, User
from app.redaction import redact_obj
from app.services.artifacts import artifact_path, store_artifact

log = logging.getLogger(__name__)

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
REPORT_KINDS = ("REPORT_JSON", "REPORT_MD", "REPORT_HTML")
FORMATS = {"json": ("REPORT_JSON", "application/json"), "md": ("REPORT_MD", "text/markdown; charset=utf-8"),
           "html": ("REPORT_HTML", "text/html; charset=utf-8")}

_env_html = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html", "j2"]),
                        trim_blocks=True, lstrip_blocks=True)
_env_md = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=False,  # noqa: S701 - Markdown output
                      trim_blocks=True, lstrip_blocks=True)


def _duration_s(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    try:
        return round((datetime.strptime(end, fmt) - datetime.strptime(start, fmt)).total_seconds(), 1)
    except ValueError:
        return None


def _display_args(args: dict[str, Any]) -> dict[str, Any]:
    return {k: display(v) if isinstance(v, str) else v for k, v in args.items()}


def build_report(session: Any, run_id: int) -> dict[str, Any]:
    run = session.get(Run, run_id)
    if run is None:
        raise ValueError(f"run {run_id} not found")
    users = {u.id: u.username for u in session.scalars(select(User))}
    plans = list(session.scalars(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version)))
    all_steps = list(session.scalars(select(PlanStep).where(PlanStep.run_id == run_id).order_by(PlanStep.id)))
    actions = list(session.scalars(select(Action).where(Action.run_id == run_id).order_by(Action.seq)))
    approvals = list(session.scalars(select(Approval).where(Approval.run_id == run_id).order_by(Approval.id)))
    artifacts = list(session.scalars(select(Artifact).where(Artifact.run_id == run_id,
                                                            Artifact.kind.not_in(REPORT_KINDS))
                                     .order_by(Artifact.id)))
    seq_by_action = {a.id: a.seq for a in actions}

    plan_versions = []
    for p in plans:
        plan_versions.append({
            "version": p.version, "reason": p.reason, "reason_detail": p.reason_detail,
            "is_current": bool(p.is_current), "created_at": p.created_at,
            "steps": [{"step_no": s.step_no, "description": s.description, "success_criteria": s.success_criteria,
                       "status": s.status} for s in all_steps if s.plan_id == p.id]})

    def action_row(a: Action) -> dict[str, Any]:
        args = json.loads(a.args_json)
        target = json.loads(a.target_json) if a.target_json else None
        return {"seq": a.seq, "tool": a.tool_name, "args": _display_args(args),
                "description": describe_action(a.tool_name, args, target),
                "reasoning": a.model_reasoning, "status": a.status, "attempt": a.attempt,
                "recovery_level": a.recovery_level, "error_type": a.error_type, "error_message": a.error_message,
                "verification": json.loads(a.verification_json) if a.verification_json else [],
                "url_after": a.url_after, "duration_ms": a.duration_ms}

    steps = []
    for s in all_steps:
        if s.status == "SUPERSEDED" and not any(a.plan_step_id == s.id for a in actions):
            continue
        steps.append({"step_no": s.step_no, "description": s.description, "status": s.status,
                      "result_note": s.result_note,
                      "actions": [action_row(a) for a in actions if a.plan_step_id == s.id]})

    recoveries = []
    for a in actions:
        if a.recovery_level:
            later_ok = any(b.seq > a.seq and b.plan_step_id == a.plan_step_id and b.status == "SUCCEEDED"
                           for b in actions)
            # The recovery action itself usually succeeded; the error is on the action it recovered from.
            prior = next((b for b in actions if b.id == a.retry_of_action_id), None) or next(
                (b for b in reversed(actions) if b.seq < a.seq and b.error_type), None)
            error_type = a.error_type or (prior.error_type if prior else None)
            recoveries.append({"seq": a.seq, "error_type": error_type, "level": a.recovery_level,
                               "resolved": later_ok})
    for p in plans:
        if p.reason == "REPLAN":
            recoveries.append({"seq": None, "error_type": p.reason_detail, "level": "L4_REPLAN",
                               "resolved": run.status == "SUCCEEDED", "plan_version": p.version})

    approvals_out = []
    for ap in approvals:
        act = next((a for a in actions if a.id == ap.action_id), None)
        approvals_out.append({
            "id": ap.id, "seq": seq_by_action.get(ap.action_id),
            "reasons": json.loads(act.sensitivity_reasons_json) if act and act.sensitivity_reasons_json else [],
            "description": describe_action(act.tool_name, json.loads(act.args_json),
                                           json.loads(act.target_json) if act.target_json else None)
            if act else None,
            "status": ap.status, "decided_by": users.get(ap.decided_by) if ap.decided_by else None,
            "decided_at": ap.decided_at, "note": ap.note})

    computed_facts: dict[str, Any] | None = None
    summary_method = None
    for a in reversed(actions):
        if a.tool_name == "summarise_data" and a.status == "SUCCEEDED" and a.result_json:
            data = json.loads(a.result_json)
            computed_facts = data.get("computed_facts")
            break
    if computed_facts is not None:
        summary_method = "computed facts + checked model wording"

    def art(a: Artifact) -> dict[str, Any]:
        meta = json.loads(a.meta_json) if a.meta_json else {}
        return {"id": a.id, "kind": a.kind, "name": a.name, "rows": meta.get("rows"), "size_bytes": a.size_bytes,
                "sha256": a.sha256, "seq": seq_by_action.get(a.action_id) if a.action_id else None,
                "path": a.file_path, "download_url": f"/api/v1/artifacts/{a.id}/download"}

    files = [art(a) for a in artifacts if a.kind in ("CSV", "DOWNLOAD")]
    error_shots = [art(a) for a in artifacts if a.kind == "ERROR_SCREENSHOT"]
    report = {
        "run": {"id": run.id, "instruction": run.instruction, "status": run.status, "model": run.model_name,
                "prompt_version": run.prompt_version, "start_url": run.start_url,
                "created_by": users.get(run.created_by), "created_at": run.created_at,
                "started_at": run.started_at, "finished_at": run.finished_at,
                "duration_s": _duration_s(run.started_at, run.finished_at), "parent_run_id": run.parent_run_id},
        "outcome_summary": run.outcome_summary,
        "failure": {"code": run.failure_code, "message": run.failure_message} if run.failure_code else None,
        "computed_facts": computed_facts,
        "summary_method": summary_method,
        "plan_versions": plan_versions,
        "steps": steps,
        "recoveries": recoveries,
        "approvals": approvals_out,
        "artifacts": files,
        "error_screenshots": error_shots,
        "usage": {"actions": run.action_count, "llm_calls": run.llm_call_count, "retries": run.retry_count,
                  "replans": run.replan_count},
        "limits": json.loads(run.limits_json),
        "environment": {"app_version": APP_VERSION, "model": run.model_name, "prompt_version": run.prompt_version},
    }
    return redact_obj(report)


def render(report: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(report, indent=2, ensure_ascii=False)
    env = _env_md if fmt == "md" else _env_html
    return env.get_template(f"report.{fmt}.j2").render(r=report)


def generate_reports(db: Database, data_dir: Path, run_id: int) -> dict[str, int]:
    """Build and store all report formats; replaces earlier report artifacts of the run."""
    report = db.run(lambda s: build_report(s, run_id))

    def _old(s: Any) -> list[Artifact]:
        rows = list(s.scalars(select(Artifact).where(Artifact.run_id == run_id, Artifact.kind.in_(REPORT_KINDS))))
        s.execute(delete(Artifact).where(Artifact.run_id == run_id, Artifact.kind.in_(REPORT_KINDS)))
        return rows

    for old in db.run(_old):
        try:
            artifact_path(data_dir, old).unlink(missing_ok=True)
        except (OSError, ValueError):
            log.warning("could not remove old report file", extra={"artifact_id": old.id})
    ids: dict[str, int] = {}
    for fmt, (kind, mime) in FORMATS.items():
        content = render(report, fmt).encode("utf-8")
        a = store_artifact(db, data_dir, run_id=run_id, kind=kind, name=f"report_run{run_id}.{fmt}",
                           mime_type=mime.split(";")[0], content=content)
        ids[fmt] = a.id
    return ids
