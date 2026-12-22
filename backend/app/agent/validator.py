"""Tool-call validation (spec 9.5, FR-EX-3/4, BR-1).

A proposed call is valid only if: the tool exists, its arguments pass the tool's JSON
Schema, and any ``element_id`` exists in the observation the model was shown.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from app.agent.observer import Observation
from app.agent.secrets import find_placeholders
from app.agent.tools import get_tool

META_KEYS = ("reasoning", "sensitive")


@dataclass
class NormalisedCall:
    tool: str
    args: dict[str, Any]
    reasoning: str | None
    model_flagged: bool


def normalise(name: str, arguments: dict[str, Any]) -> NormalisedCall:
    """Split model meta fields (reasoning, sensitive) from the tool's own arguments."""
    args = dict(arguments or {})
    reasoning = args.pop("reasoning", None)
    flagged = args.pop("sensitive", False)
    return NormalisedCall(tool=name, args=args,
                          reasoning=str(reasoning)[:500] if reasoning is not None else None,
                          model_flagged=flagged is True or str(flagged).lower() == "true")


def is_state_mismatch(message: str | None) -> bool:
    """True for errors that mean the call targets a page other than the current one (stale or
    wrong element), as opposed to a malformed call (unknown tool, bad arguments)."""
    return bool(message) and str(message).startswith("Element ")


def validate(call: NormalisedCall, obs: Observation) -> str | None:
    """Return a human/model-readable error message, or ``None`` if the call is valid."""
    tool = get_tool(call.tool)
    if tool is None:
        return f"Unknown tool '{call.tool}'."
    errors = sorted(Draft202012Validator(tool.parameters).iter_errors(call.args), key=lambda e: list(e.path))
    if errors:
        parts = []
        for e in errors[:3]:
            where = ".".join(str(p) for p in e.path) or "arguments"
            parts.append(f"{where}: {e.message}")
        return f"Invalid arguments for {call.tool}: " + "; ".join(parts)
    if tool.element_arg:
        el_id = call.args.get(tool.element_arg)
        if el_id is not None and obs.element(str(el_id)) is None:
            return (f"Element '{el_id}' is not in the latest PAGE STATE. Use only ids listed there "
                    f"(the page may have changed).")
    if call.tool == "handle_dialog" and obs.dialog is None:
        return "There is no open dialog to handle."
    if call.tool in ("select_option",):
        el = obs.element(str(call.args.get("element_id")))
        if el is not None and el.get("role") not in ("combobox", "listbox"):
            return f"Element {el['id']} is a {el.get('role')}, not a dropdown."
    if call.tool == "type_text":
        el = obs.element(str(call.args.get("element_id")))
        if el is not None and el.get("role") not in ("textbox", "searchbox", "combobox", "spinbutton"):
            return f"Element {el['id']} is a {el.get('role')}; you can only type into text fields."
        if el is not None and el.get("tag") == "select":
            return f"Element {el['id']} is a dropdown; use select_option to choose one of its options."
        if el is not None and el.get("type") != "password" and any(
                field == "password" for _, field in find_placeholders(str(call.args.get("text", "")))):
            # Any other field shows the secret on the page and may put it in a URL (D40).
            return (f"Element {el['id']} is not a password field; the stored password can only be typed into a "
                    "password field. If no sign-in form is shown, you may already be signed in.")
    if call.tool == "click":
        el = obs.element(str(call.args.get("element_id")))
        if el is not None and el.get("download"):
            return (f"Element {el['id']} downloads a file, and click does not save downloads. "
                    f"Use click_and_download on it instead.")
    if call.tool == "set_checked":
        el = obs.element(str(call.args.get("element_id")))
        if el is not None and el.get("role") not in ("checkbox", "radio", "switch", "menuitemcheckbox"):
            return f"Element {el['id']} is a {el.get('role')}, not a checkbox or radio button."
    if call.tool == "extract_table":
        el = obs.element(str(call.args.get("element_id")))
        if el is not None and el.get("role") != "table":
            return f"Element {el['id']} is a {el.get('role')}, not a table."
    return None
