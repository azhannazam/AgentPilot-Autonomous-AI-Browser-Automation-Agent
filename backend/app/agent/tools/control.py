"""Control tools: step_done, give_up and ask_user (spec 9.4)."""

from __future__ import annotations

from typing import Any

from app.agent.tools.base import Tool, ToolContext, ToolResult


class StepDone(Tool):
    name = "step_done"
    description = ("Declare that the CURRENT STEP's success criteria are met. The system verifies the claim. If the "
                   "step asks for information, evidence must state it, with values exactly as the page shows them.")
    touches_page = False
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["evidence"],
        "properties": {"evidence": {"type": "string", "minLength": 1, "maxLength": 400}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        return ToolResult(data={"claimed": True}, terminal="step_done")


class AskUser(Tool):
    name = "ask_user"
    description = ("Ask the user a short question when the task is ambiguous or information is missing. "
                   "The run waits for the answer. Never ask for passwords or approvals (the system handles those).")
    touches_page = False
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["question"],
        "properties": {"question": {"type": "string", "minLength": 3, "maxLength": 500}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        # The loop parks the run as NEEDS_CLARIFICATION and adds the answer to this action's result.
        return ToolResult(data={"question": args["question"]}, terminal="ask_user")


class GiveUp(Tool):
    name = "give_up"
    description = "Stop the whole task because it cannot be completed. Explain why."
    touches_page = False
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["reason"],
        "properties": {"reason": {"type": "string", "minLength": 1, "maxLength": 400}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        return ToolResult(data={"reason": args["reason"]}, terminal="give_up")
