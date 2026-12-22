"""Scripted fake LLM (spec 13.1): makes the agent loop fully deterministic for tests and CI.

A script is plain JSON so it can be loaded from a file (``LLM_MODE=scripted``) for UI E2E tests:

    {
      "plans":   [ {planner output}, ... ],          # consumed by PLAN, then REPLAN calls
      "actions": [ {"tool": "...", "args": {...}, "reasoning": "..."}, ... ],
      "verify":  [ {"met": true, "reason": "..."} ],  # optional; default: met
      "summaries": [ "text" ]                          # optional; default: built from facts
    }

Element references are resolved against the observation the agent actually sent, because
element IDs are assigned at run time:

    {"tool": "click", "args": {"element_id": {"$element": {"role": "button", "name": "Sign in"}}}}

``{"$no_tool_call": true}`` in the action list simulates a model answer with no tool call.
When the action list is exhausted the fake answers ``give_up``.

Scripts end each step with ``step_done``. When the loop completes a step on its own (deterministic
auto-completion, deviation D11), that pending ``step_done`` is stale: it is skipped as soon as the
CURRENT STEP number changes. Mark an entry ``"keep": true`` to opt out.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from app.agent.llm.base import LLMRequest, LLMResponse, ToolCall


class ScriptExhausted(Exception):
    pass


class ScriptedLLM:
    model_name = "scripted-fake"

    def __init__(self, script: dict[str, Any]) -> None:
        self.script = copy.deepcopy(script)
        self._plans: list[dict[str, Any]] = list(self.script.get("plans", []))
        self._actions: list[Any] = list(self.script.get("actions", []))
        self._verify: list[dict[str, Any]] = list(self.script.get("verify", []))
        self._summaries: list[str] = list(self.script.get("summaries", []))
        self.requests: list[LLMRequest] = []
        self._last_step: Any = None

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedLLM:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    @property
    def mode(self) -> str:
        return "scripted"

    async def aclose(self) -> None:
        return None

    async def health(self) -> dict[str, Any]:
        return {"ollama": "scripted", "model": self.model_name, "model_present": True,
                "tool_calling": "scripted"}

    @property
    def remaining_actions(self) -> int:
        return len(self._actions)

    async def chat(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if request.purpose in ("PLAN", "REPLAN"):
            if not self._plans:
                raise ScriptExhausted("No scripted plan left")
            return LLMResponse(content=json.dumps(self._plans.pop(0)), mode="scripted")
        if request.purpose == "VERIFY":
            verdict = self._verify.pop(0) if self._verify else {"met": True, "reason": "scripted"}
            return LLMResponse(content=json.dumps(verdict), mode="scripted")
        if request.purpose == "SUMMARISE":
            if self._summaries:
                return LLMResponse(content=self._summaries.pop(0), mode="scripted")
            facts = request.context.get("facts", {})
            return LLMResponse(content=_summary_from_facts(facts), mode="scripted")
        # ACT
        step_no = (request.context.get("step") or {}).get("step_no")
        if self._last_step is not None and step_no != self._last_step:
            while self._actions and isinstance(self._actions[0], dict) \
                    and self._actions[0].get("tool") == "step_done" and not self._actions[0].get("keep"):
                self._actions.pop(0)
        self._last_step = step_no
        if not self._actions:
            return LLMResponse(tool_calls=[ToolCall("give_up", {"reason": "Script exhausted"})],
                               mode="scripted")
        entry = self._actions.pop(0)
        if callable(entry):
            entry = entry(request)
        if entry.get("$no_tool_call"):
            return LLMResponse(content=entry.get("content", "I think we should continue."), mode="scripted")
        obs = request.context.get("observation", {})
        args = _resolve(copy.deepcopy(entry.get("args", {})), obs)
        if "reasoning" in entry:
            args["reasoning"] = entry["reasoning"]
        if entry.get("sensitive"):
            args["sensitive"] = True
        return LLMResponse(tool_calls=[ToolCall(entry["tool"], args)], mode="scripted")


def _resolve(value: Any, obs: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if "$element" in value:
            return _find_element(value["$element"], obs)
        return {k: _resolve(v, obs) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, obs) for v in value]
    return value


def _find_element(spec: dict[str, Any], obs: dict[str, Any]) -> str:
    role = spec.get("role")
    name = str(spec.get("name", "")).lower()
    contains = spec.get("contains", False)
    for el in obs.get("elements", []):
        if role and el.get("role") != role:
            continue
        el_name = str(el.get("name", "")).lower()
        if (contains and name in el_name) or el_name == name:
            return str(el["id"])
    # Deliberately return an id that does not exist: the validator will reject it, which is
    # what a confused model would cause.
    return "e_missing"


def _summary_from_facts(facts: dict[str, Any]) -> str:
    rows = facts.get("row_count", 0)
    parts = [f"{rows} rows were extracted."]
    for col, stats in (facts.get("numeric") or {}).items():
        parts.append(f"The {col} column sums to {stats.get('sum')}.")
    return " ".join(parts)
