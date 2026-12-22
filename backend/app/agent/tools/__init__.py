"""Tool registry: every tool the model may call is registered here, in one place (spec 9.4).

There is deliberately no JavaScript-evaluation, shell, file-read or arbitrary-selector tool.
"""

from __future__ import annotations

from typing import Any

from app.agent.tools.base import Check, Tool, ToolContext, ToolResult
from app.agent.tools.control import AskUser, GiveUp, StepDone
from app.agent.tools.data import ClickAndDownload, ExtractTable, SaveCsv, SummariseData
from app.agent.tools.interaction import (
    Click,
    ExtractText,
    GoBack,
    HandleDialog,
    Navigate,
    PressKey,
    Scroll,
    SelectOption,
    SetChecked,
    TypeText,
    WaitFor,
)

_TOOLS: list[Tool] = [
    Navigate(), Click(), TypeText(), SelectOption(), SetChecked(), PressKey(), Scroll(), WaitFor(), GoBack(),
    HandleDialog(), ExtractText(),
    ExtractTable(), SaveCsv(), ClickAndDownload(), SummariseData(), StepDone(), AskUser(), GiveUp(),
]
REGISTRY: dict[str, Tool] = {t.name: t for t in _TOOLS}


def get_tool(name: str) -> Tool | None:
    return REGISTRY.get(name)


def tool_specs() -> list[dict[str, Any]]:
    return [t.spec() for t in _TOOLS]


def tool_catalogue() -> list[dict[str, Any]]:
    """For the planner prompt and GET /tools: names, descriptions, schemas."""
    return [{"name": t.name, "description": t.description, "parameters": t.parameters,
             "sensitivity_hint": t.sensitivity_hint} for t in _TOOLS]


__all__ = ["REGISTRY", "Check", "Tool", "ToolContext", "ToolResult", "get_tool", "tool_catalogue", "tool_specs"]
