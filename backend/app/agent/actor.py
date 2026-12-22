"""Decision step: ask the model for exactly one tool call (spec 9.5 "Acting prompt").

Conversation history is not accumulated: each turn is rebuilt from the plan, a rolling
window of the last 6 actions and the fresh observation (small context, no stale IDs).
A reply without a tool call gets up to 2 repair re-asks, then ``LLM_INVALID_OUTPUT``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent import prompts, text_calls
from app.agent.llm.base import LLMRequest
from app.agent.llm.gateway import LLMGateway
from app.agent.observer import Observation, compact_json, prompt_json
from app.agent.tools import tool_specs
from app.agent.validator import NormalisedCall, normalise
from app.errors import FatalAgentError

MAX_REPAIRS = 2
RECENT_WINDOW = 6


@dataclass
class ActTurn:
    instruction: str
    plan: list[dict[str, Any]]          # [{"step_no","description","status"}]
    step: dict[str, Any]                # {"step_no","description","success_criteria"}
    recent_actions: list[dict[str, Any]]
    observation: Observation
    credential_names: list[str]
    data_refs: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # system feedback (validation errors, refusals...)
    start_url: str | None = None
    allowed_hosts: list[str] = field(default_factory=list)


def build_actor_messages(turn: ActTurn) -> list[dict[str, Any]]:
    plan_lines = "\n".join(f"{p['step_no']}. [{p['status']}] {p['description']}" for p in turn.plan)
    recent = "\n".join(
        prompt_json({k: v for k, v in a.items() if v not in (None, "", [])})
        for a in turn.recent_actions[-RECENT_WINDOW:]) or "(none yet)"
    creds = ", ".join(f"{{{{cred:{n}.username}}}} / {{{{cred:{n}.password}}}}" for n in turn.credential_names) \
        or "(none available)"
    data = "\n".join(prompt_json(d) for d in turn.data_refs) or "(none yet)"
    notes = ("\nSYSTEM NOTES:\n- " + "\n- ".join(turn.notes)) if turn.notes else ""
    user = (
        f"TASK: {turn.instruction}\n"
        f"START URL: {turn.start_url or '(not given)'}\n"
        f"ALLOWED HOSTS (navigation elsewhere is blocked): {', '.join(turn.allowed_hosts) or '(none)'}\n"
        f"PLAN:\n{plan_lines}\n"
        f"CURRENT STEP: {turn.step['step_no']}. {turn.step['description']}  | success: "
        f"{turn.step['success_criteria']}\n"
        f"CREDENTIAL PLACEHOLDERS: {creds}\n"
        f"STORED DATASETS:\n{data}\n"
        f"RECENT ACTIONS (last {RECENT_WINDOW}):\n{recent}{notes}\n"
        f"PAGE STATE:\n<page_state>\n{compact_json(turn.observation.to_prompt_dict())}\n"
        "</page_state>\nCall exactly one tool now."
    )
    return [{"role": "system", "content": prompts.load("actor")}, {"role": "user", "content": user}]


async def propose(gateway: LLMGateway, run_id: int, turn: ActTurn, *, max_calls: int) -> NormalisedCall:
    messages = build_actor_messages(turn)
    context = {"observation": turn.observation.to_prompt_dict(), "step": turn.step, "notes": turn.notes}
    for _attempt in range(MAX_REPAIRS + 1):
        resp = await gateway.call(run_id, LLMRequest(purpose="ACT", messages=messages, tools=tool_specs(),
                                                     context=context), max_calls=max_calls)
        # Exactly one action per turn; extra calls are ignored.
        tc = resp.tool_calls[0] if resp.tool_calls else text_calls.parse(resp.content)
        if tc is not None:
            return normalise(tc.name, tc.arguments)
        gateway.mark_invalid(run_id)
        messages = messages + [
            {"role": "assistant", "content": (resp.content or "")[:2000]},
            {"role": "user", "content": "You must respond by calling exactly one of the provided tools. "
                                        "Call a tool now."}]
    raise FatalAgentError("The model repeatedly answered without calling a tool.", code="LLM_INVALID_OUTPUT")
