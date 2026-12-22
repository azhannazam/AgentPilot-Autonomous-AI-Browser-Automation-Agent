"""LLM adapter interface (spec 4.2 "LLM adapter": one interface, two implementations).

Callers build a provider-neutral ``LLMRequest``. ``context`` carries the structured inputs the
prompt was built from (observation, step, facts...). Real adapters ignore it; the scripted
fake LLM uses it to answer deterministically without parsing prompts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Purpose = Literal["PLAN", "ACT", "VERIFY", "REPLAN", "SUMMARISE", "CLASSIFY"]


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMRequest:
    purpose: Purpose
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None          # Ollama/OpenAI style tool specs
    json_schema: dict[str, Any] | None = None           # structured-output schema
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw: dict[str, Any] | None = None
    mode: str = "native_tools"


class LLMClient(Protocol):
    model_name: str

    @property
    def mode(self) -> str: ...

    async def chat(self, request: LLMRequest) -> LLMResponse: ...

    async def health(self) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...
