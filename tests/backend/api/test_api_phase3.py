"""Phase 3 API tests: ask_user during execution (spec 9.4), answered or cancelled through the API."""

from __future__ import annotations

from typing import Any

from api_helpers import H, create, run_status, wait_for, wait_terminal
from fakes.scripted_llm import SIMPLE_INSTRUCTION, simple_script

from app.agent.llm.scripted import ScriptedLLM

QUESTION = "Which status should I export: Pending or Shipped?"


def ask_script(demo: str) -> dict[str, Any]:
    script = simple_script(demo)
    acts = [a for a in script["actions"] if a["tool"] != "step_done"]
    # step 1: open /login (auto-completes); step 2: ask first, then open the fixture page
    acts.insert(1, {"tool": "ask_user", "args": {"question": QUESTION}, "keep": True})
    script["actions"] = acts
    return script


def test_ask_user_parks_run_and_answer_continues_it(make_client, demo) -> None:
    c = make_client(ScriptedLLM(ask_script(demo)))
    run_id = create(c, demo, SIMPLE_INSTRUCTION)
    wait_for(lambda: run_status(c, run_id) == "NEEDS_CLARIFICATION", 60)
    detail = c.get(f"/api/v1/runs/{run_id}").json()
    assert detail["question"] == QUESTION
    r = c.post(f"/api/v1/runs/{run_id}/clarification", json={"answer": "Pending"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RUNNING"  # answered in place
    again = c.post(f"/api/v1/runs/{run_id}/clarification", json={"answer": "Shipped"}, headers=H)
    assert again.status_code == 409  # the first answer wins
    final = wait_terminal(c, run_id)
    assert final["status"] == "SUCCEEDED", final
    assert final["instruction"] == SIMPLE_INSTRUCTION  # answered in place, not re-queued
    actions = c.get(f"/api/v1/runs/{run_id}/actions").json()["items"]
    ask = next(a for a in actions if a["tool"] == "ask_user")
    assert ask["status"] == "SUCCEEDED"
    assert ask["result"] == {"question": QUESTION, "answer": "Pending"}  # the model sees the answer
    report = c.get(f"/api/v1/runs/{run_id}/report?format=md").text
    assert "Ask you: " + QUESTION in report


def test_cancel_while_agent_waits_for_an_answer(make_client, demo) -> None:
    c = make_client(ScriptedLLM(ask_script(demo)))
    run_id = create(c, demo, SIMPLE_INSTRUCTION)
    wait_for(lambda: run_status(c, run_id) == "NEEDS_CLARIFICATION", 60)
    r = c.post(f"/api/v1/runs/{run_id}/cancel", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "CANCELLING"  # the live run is signalled, not cancelled behind its back
    final = wait_terminal(c, run_id)
    assert final["status"] == "CANCELLED"
