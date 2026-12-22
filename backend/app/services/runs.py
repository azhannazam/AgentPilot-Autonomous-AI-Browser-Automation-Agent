"""Run creation and queries shared by the API, the evaluation harness and tests."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app.agent import policy
from app.agent.prompts import PROMPT_VERSION
from app.errors import ApiError
from app.models import AllowedDomain, Credential, Run
from app.services import audit
from app.services import settings as settings_service
from app.timeutil import now_iso

MAX_INSTRUCTION = 2000


def allowed_patterns(session: Any) -> list[str]:
    return [d.host_pattern for d in session.scalars(select(AllowedDomain))]


def create_run(session: Any, *, user_id: int, instruction: str, model_name: str, start_url: str | None = None,
               credential_name: str | None = None, review_plan: bool = False, headless: bool = True,
               parent_run_id: int | None = None, is_evaluation: bool = False) -> Run:
    instruction = (instruction or "").strip()
    if not 1 <= len(instruction) <= MAX_INSTRUCTION:
        raise ApiError(400, "VALIDATION_ERROR", f"Instruction must be 1-{MAX_INSTRUCTION} characters.")
    if start_url:
        blocked = policy.check_url(start_url, allowed_patterns(session))
        if blocked:
            code, msg = blocked
            status = 403 if code == "DOMAIN_NOT_ALLOWED" else 400
            raise ApiError(status, code if code == "DOMAIN_NOT_ALLOWED" else "INVALID_URL", msg)
    cred_id = None
    if credential_name:
        cred = session.scalars(select(Credential).where(Credential.name == credential_name)).first()
        if cred is None:
            raise ApiError(400, "VALIDATION_ERROR", f"Credential set '{credential_name}' does not exist.")
        cred_id = cred.id
    values = settings_service.get_all(session)
    run = Run(instruction=instruction, start_url=start_url or None, credential_id=cred_id,
              review_plan=int(review_plan), headless=int(headless), status="QUEUED", model_name=model_name,
              prompt_version=PROMPT_VERSION, limits_json=json.dumps(settings_service.limits_snapshot(values)),
              parent_run_id=parent_run_id, is_evaluation=int(is_evaluation), created_by=user_id,
              created_at=now_iso())
    session.add(run)
    session.flush()
    audit.record(session, action="RUN_CREATED", entity_type="run", entity_id=run.id, actor_type="USER",
                 actor_user_id=user_id, run_id=run.id,
                 detail={"instruction": instruction, "start_url": start_url, "credential": credential_name})
    return run
