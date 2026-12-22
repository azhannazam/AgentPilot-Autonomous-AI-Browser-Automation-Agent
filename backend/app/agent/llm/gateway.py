"""Single entry point for every model call made during a run.

Responsibilities: enforce ``max_llm_calls_per_run``, retry an LLM timeout once (spec 9.7),
record every call in ``llm_calls`` (request redacted, duration and token counts; NFR-13)
and keep ``runs.llm_call_count`` up to date.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, replace
from typing import Any

from sqlalchemy import update

from app.agent.llm.base import LLMClient, LLMRequest, LLMResponse
from app.agent.llm.ollama import LLMTimeout
from app.db import Database, must_get
from app.errors import AgentError, FatalAgentError, LimitReached
from app.models import LLMCall, Run
from app.redaction import redact_obj
from app.timeutil import now_iso

log = logging.getLogger(__name__)


class LLMGateway:
    def __init__(self, db: Database, client: LLMClient, prompt_version: str) -> None:
        self.db = db
        self.client = client
        self.prompt_version = prompt_version

    @property
    def model_name(self) -> str:
        return self.client.model_name

    async def call(self, run_id: int, request: LLMRequest, *, max_calls: int, action_id: int | None = None
                   ) -> LLMResponse:
        request = self._without_secrets(request)
        attempts = 0
        while True:
            attempts += 1
            used = self.db.run(lambda s: must_get(s, Run, run_id).llm_call_count)
            if used >= max_calls:
                raise LimitReached("The run used its maximum number of model calls.", code="MAX_LLM_CALLS")
            started = time.perf_counter()
            status = "OK"
            response: LLMResponse | None = None
            error: AgentError | None = None
            try:
                response = await self.client.chat(request)
            except LLMTimeout as exc:
                status, error = "TIMEOUT", exc
            except AgentError as exc:
                status, error = "ERROR", exc
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._record(run_id, action_id, request, response, status, duration_ms, error)
            if response is not None:
                return response
            assert error is not None
            if status == "TIMEOUT" and attempts == 1:
                log.warning("LLM timeout, retrying once", extra={"run_id": run_id, "purpose": request.purpose})
                continue
            if status == "TIMEOUT":  # spec 9.7: retry once, then the run fails with LLM_TIMEOUT
                limit = getattr(self.client, "timeout_s", None)
                raise FatalAgentError(
                    f"The model did not answer in time twice ({request.purpose.lower()} call"
                    + (f", limit {limit:.0f} s" if limit else "") + "). On a CPU-only machine raise "
                    "LLM_TIMEOUT_SECONDS (for example to 300) or use a smaller model, then use 'Run again'.",
                    code="LLM_TIMEOUT") from error
            raise error

    @staticmethod
    def _without_secrets(request: LLMRequest) -> LLMRequest:
        """BR-4: whatever a page shows, a stored password is never sent to the model."""
        return replace(request, messages=redact_obj(request.messages, passwords_only=True))

    def mark_invalid(self, run_id: int) -> None:
        """Flag the latest call for this run as INVALID_OUTPUT (bad tool call / bad JSON)."""
        def _m(s: Any) -> None:
            last = s.query(LLMCall).filter(LLMCall.run_id == run_id).order_by(LLMCall.id.desc()).first()
            if last is not None:
                last.status = "INVALID_OUTPUT"
        self.db.run(_m)

    def _record(self, run_id: int, action_id: int | None, request: LLMRequest, response: LLMResponse | None,
                status: str, duration_ms: int, error: Exception | None) -> None:
        req = redact_obj({"purpose": request.purpose, "messages": request.messages,
                          "tools": [t["function"]["name"] for t in (request.tools or [])],
                          "json_schema": bool(request.json_schema), "mode": getattr(self.client, "mode", None)})
        resp: dict[str, Any] | None = None
        if response is not None:
            resp = redact_obj({"content": response.content, "mode": response.mode,
                               "tool_calls": [asdict(tc) for tc in response.tool_calls]})
        elif error is not None:
            resp = {"error": str(error)[:500]}

        def _ins(s: Any) -> None:
            s.add(LLMCall(run_id=run_id, action_id=action_id, purpose=request.purpose,
                          model_name=self.client.model_name, prompt_version=self.prompt_version,
                          request_json=json.dumps(req, ensure_ascii=False, default=str),
                          response_json=json.dumps(resp, ensure_ascii=False, default=str) if resp else None,
                          status=status,
                          prompt_tokens=response.prompt_tokens if response else None,
                          completion_tokens=response.completion_tokens if response else None,
                          duration_ms=duration_ms, created_at=now_iso()))
            s.execute(update(Run).where(Run.id == run_id).values(llm_call_count=Run.llm_call_count + 1))

        self.db.run(_ins)
