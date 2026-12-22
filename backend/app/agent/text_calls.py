"""Read a tool call that the model wrote as text instead of using the tool interface (D51).

Small models do this now and then: ``scroll {"direction": "down"}`` or ``step_done evidence: "..."``. Only an answer
that is nothing but one complete call counts. A sentence with a call in it is not one: the model may be quoting a page.
The result goes through the same validation, policy and approval as any other call.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.llm.base import ToolCall
from app.agent.tools import get_tool
from app.agent.validator import META_KEYS

_WRAPPERS = (("<tool_call>", "</tool_call>"), ("```json", "```"), ("```", "```"))
MAX_CHARS = 4000
_NAMED_RE = re.compile(r"([a-z_]+)\s*(\(?)\s*(\{.*\})\s*(\)?)", re.DOTALL)
_HEAD_RE = re.compile(r"([a-z_]+)(?:\s+|\((?=.*\)$))(?=[a-z_]+\s*[:=])", re.DOTALL)
# "step_done with evidence "..." and reasoning "..."": connecting words, still nothing else.
_WITH_RE = re.compile(r"([a-z_]+)\s+with\s+(?=[a-z_]+\s+\")")
_WITH_PAIR_RE = re.compile(r"([a-z_]+)\s+(\"(?:[^\"\\]|\\.)*\")(?:\s+and\s+|\s*,\s*|\s*$)", re.DOTALL)
_PAIR_RE = re.compile(r"([a-z_]+)\s*[:=]\s*(\"(?:[^\"\\]|\\.)*\"|true|false|-?\d+)\s*(?:,\s*)?", re.DOTALL)


def _object(text: str) -> dict[str, Any] | None:
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _call(name: Any, args: Any) -> ToolCall | None:
    tool = get_tool(name) if isinstance(name, str) else None
    if tool is None or not isinstance(args, dict):
        return None
    known = {*tool.parameters.get("properties", {}), *META_KEYS}
    return ToolCall(name=str(name), arguments=args) if set(args) <= known else None


def parse(content: str) -> ToolCall | None:
    text = (content or "").strip()
    if len(text) > MAX_CHARS:
        return None
    for start, end in _WRAPPERS:
        if text.startswith(start) and text.endswith(end) and len(text) > len(start) + len(end):
            text = text[len(start):-len(end)].strip()
            break
    obj = _object(text)
    if obj is not None:
        name = obj.get("name", obj.get("tool"))
        keys = [k for k in ("arguments", "args", "parameters") if k in obj]
        if len(keys) != 1 or set(obj) - {"name", "tool", "reasoning", keys[0]}:
            return None
        args = obj[keys[0]]
        if isinstance(args, dict) and isinstance(obj.get("reasoning"), str):
            args = {"reasoning": obj["reasoning"], **args}
        return _call(name, args)
    named = _NAMED_RE.fullmatch(text)
    if named and bool(named.group(2)) == bool(named.group(4)):
        return _call(named.group(1), _object(named.group(3)))
    with_ = _WITH_RE.match(text)
    if with_:
        args, at = {}, with_.end()
        while at < len(text):
            pair = _WITH_PAIR_RE.match(text, at)
            if pair is None or pair.group(1) in args or pair.end() == at:
                return None
            try:
                args[pair.group(1)] = json.loads(pair.group(2), strict=False)
            except ValueError:
                return None
            at = pair.end()
        return _call(with_.group(1), args) if args and text.rstrip()[-1] == '"' else None
    head = _HEAD_RE.match(text)
    if head:
        if text[head.end() - 1] == "(":  # scroll(direction="down")
            text = text[:-1].rstrip()
        args, at = {}, head.end()
        while at < len(text):
            pair = _PAIR_RE.match(text, at)
            if pair is None or pair.group(1) in args:
                return None
            try:
                args[pair.group(1)] = json.loads(pair.group(2), strict=False)
            except ValueError:
                return None
            at = pair.end()
        return _call(head.group(1), args)
    return None
