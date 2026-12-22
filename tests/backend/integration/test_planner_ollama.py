"""Milestone M1 (real model): the planner produces a valid plan from the reference instruction.

Needs a running Ollama with OLLAMA_MODEL pulled. Excluded by default; run with ``-m ollama``.
"""

from __future__ import annotations

import json
import os

import pytest
from fakes.scripted_llm import REFERENCE_INSTRUCTION
from sqlalchemy import select

from app.agent import planner
from app.agent.llm.gateway import LLMGateway
from app.agent.llm.ollama import OllamaClient
from app.agent.prompts import PROMPT_VERSION
from app.agent.tools import tool_catalogue
from app.models import LLMCall
from app.services.runs import create_run

pytestmark = pytest.mark.ollama


async def test_real_model_plans_reference_instruction(db, admin, settings, demo) -> None:
    model = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
    client = OllamaClient(os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"), model, timeout_s=600)
    try:
        selftest = await client.self_test()
        gateway = LLMGateway(db, client, PROMPT_VERSION)
        run = db.run(lambda s: create_run(s, user_id=admin.id, instruction=REFERENCE_INSTRUCTION,
                                          model_name=model, start_url=demo, credential_name="demo"))
        patterns = [settings.demo_host]
        inp = planner.PlannerInput(REFERENCE_INSTRUCTION, demo, ["demo"], patterns, tool_catalogue(),
                                   {"max_actions_per_run": 40})
        result = await planner.create_plan(gateway, run.id, inp, patterns, max_calls=10)
    finally:
        await client.aclose()

    print("\nself-test:", selftest)
    print(json.dumps({"kind": result.kind, "understanding": result.understanding,
                      "steps": [s.__dict__ for s in result.steps]}, indent=1))
    assert result.kind == "plan"
    assert 3 <= len(result.steps) <= 12
    text = " ".join(s.description.lower() for s in result.steps)
    assert "log" in text and "csv" in text and "summar" in text
    calls = db.run(lambda s: list(s.scalars(select(LLMCall).where(LLMCall.run_id == run.id))))
    assert calls and calls[-1].status == "OK" and calls[-1].purpose == "PLAN"
    print("llm calls:", [(c.status, c.duration_ms, c.prompt_tokens, c.completion_tokens) for c in calls])
