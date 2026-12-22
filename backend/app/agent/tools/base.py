"""Tool plug-in base (spec 9.4).

Each tool declares a name, a description, a JSON Schema for its arguments, a sensitivity
hint, an ``execute(ctx, args)`` coroutine and ``default_checks(before, after, args, result)``.
The model only ever references elements by observation IDs; ``resolve_element`` turns an ID
into a Playwright locator and fails with ``STALE_ELEMENT`` when it is gone.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from playwright.async_api import Locator

from app.errors import ToolError

if TYPE_CHECKING:
    from app.agent.browser import BrowserSession
    from app.agent.observer import Observation


@dataclass
class Check:
    check: str
    passed: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"check": self.check, "passed": self.passed, "detail": self.detail}


@dataclass
class ToolResult:
    """What a tool returns. ``data`` is shown to the model (keep it small)."""

    data: dict[str, Any] = field(default_factory=dict)
    artifact_ids: list[int] = field(default_factory=list)
    url_changed: bool = False
    download: bool = False
    dialog: bool = False
    terminal: str | None = None  # "step_done" | "give_up" | "ask_user"
    # Facts for deterministic checks only; never shown to the model or persisted verbatim.
    internal: dict[str, Any] = field(default_factory=dict)


class RunServices(Protocol):
    """Services a tool may use; implemented by the agent's run context."""

    run_id: int
    action_id: int | None

    def save_artifact(self, *, kind: str, name: str, content: bytes | None = None, path: Any = None,
                      mime_type: str, meta: dict[str, Any] | None = None) -> int: ...

    def store_data(self, rows: list[dict[str, str]], columns: list[str], source: str) -> str: ...

    def load_data(self, data_ref: str) -> tuple[list[str], list[dict[str, str]]]: ...

    def data_names(self) -> list[str]: ...

    async def summarise(self, data_ref: str, focus: str | None) -> dict[str, Any]: ...

    def setting(self, key: str) -> Any: ...


@dataclass
class ToolContext:
    session: BrowserSession
    before: Observation
    services: RunServices
    resolved_text: str | None = None  # type_text with secret placeholders substituted (runner only)
    password_only: bool = False  # resolved_text holds a stored password: the live field must be a password field


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
    sensitivity_hint: str | None = None
    # Tools that do not touch the page (e.g. step_done) skip post-action screenshots.
    touches_page: bool = True
    # The runner stops a page tool after this many seconds (None: only the run's own time limit applies).
    max_seconds: float | None = 60.0

    @property
    def element_arg(self) -> str | None:
        return "element_id" if "element_id" in self.parameters.get("properties", {}) else None

    def spec(self) -> dict[str, Any]:
        """Ollama/OpenAI tool spec. Adds the optional ``reasoning`` and ``sensitive`` fields."""
        params = {**self.parameters, "properties": dict(self.parameters.get("properties", {}))}
        params["properties"]["reasoning"] = {"type": "string", "description": "One short sentence: why."}
        params["properties"]["sensitive"] = {
            "type": "boolean", "description": "Set true if this action could have side effects a human should approve."}
        params.pop("additionalProperties", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": params}}

    @abstractmethod
    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult: ...

    def default_checks(self, before: Observation, after: Observation, args: dict[str, Any],
                       result: ToolResult) -> list[Check]:
        return []


async def resolve_element(ctx: ToolContext, element_id: str) -> Locator:
    """Re-resolve a ``data-ap-id`` in the live page (spec 9.3)."""
    loc = ctx.session.page.locator(f'[data-ap-id="{element_id}"]')
    if await loc.count() == 0:
        raise ToolError("STALE_ELEMENT", f"Element {element_id} is no longer on the page.")
    return loc.first


def state_changed(before: Observation, after: Observation) -> bool:
    """Did the page visibly react? URL, interactive elements, status/alert messages or the visible text."""
    return (before.state_hash != after.state_hash or before.url != after.url
            or before.alerts != after.alerts or before.text_excerpt != after.text_excerpt)


def empty_fields(el: dict[str, Any] | None, obs: Observation) -> list[str]:
    """Ids of the empty text fields in a submit button's form. Names are page text and stay out of the notes."""
    key = ((el or {}).get("_form") or {}).get("key")
    if not el or not el.get("_submit") or not key:
        return []
    return [str(e["id"]) for e in obs.elements
            if (e.get("_form") or {}).get("key") == key and e.get("role") in ("textbox", "spinbutton")
            and (e.get("value_length") == 0 if e.get("type") == "password" else e.get("value") == "")]
