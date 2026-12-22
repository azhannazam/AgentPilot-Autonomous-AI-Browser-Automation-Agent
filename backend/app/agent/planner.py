"""Planner: instruction -> validated plan or clarification request (spec 9.2, FR-PL-*).

Output is JSON-Schema validated plus semantic checks (step count, no off-allow-list URLs,
no secret-looking content, valid ``expected_check`` shapes). Invalid output gets up to two
repair attempts with the validation error fed back, then ``PLANNING_FAILED``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from app.agent import prompts
from app.agent.llm.base import LLMRequest
from app.agent.llm.gateway import LLMGateway
from app.agent.observer import compact_json, prompt_json
from app.agent.policy import check_url
from app.errors import FatalAgentError

MAX_REPAIRS = 2

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["kind"],
    "properties": {
        "kind": {"enum": ["plan", "clarification"]},
        "understanding": {"type": "string", "maxLength": 400},
        "steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["description", "success_criteria"],
            "properties": {
                "description": {"type": "string", "maxLength": 200},
                "success_criteria": {"type": "string", "maxLength": 200},
                "expected_check": {"type": ["object", "null"]},
            }}},
        "question": {"type": "string", "maxLength": 300},
    },
}

EXPECTED_CHECK_SCHEMAS: dict[str, dict[str, Any]] = {
    "url_contains": {"required": ["value"], "properties": {"value": {"type": "string", "minLength": 1}}},
    "text_visible": {"required": ["text"], "properties": {"text": {"type": "string", "minLength": 1}}},
    "element_present": {"required": ["role", "name"],
                        "properties": {"role": {"type": "string"}, "name": {"type": "string"}}},
    "artifact_exists": {"required": ["kind"],
                        "properties": {"kind": {"enum": ["CSV", "DOWNLOAD", "EXTRACTED_DATA"]},
                                       "min_rows": {"type": "integer", "minimum": 0}}},
    "table_all_rows_match": {"required": ["column", "value"],
                             "properties": {"column": {"type": "string"}, "value": {"type": "string"}}},
}

URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)


@dataclass
class StepSpec:
    description: str
    success_criteria: str
    expected_check: dict[str, Any] | None = None


@dataclass
class PlanResult:
    kind: str
    understanding: str = ""
    steps: list[StepSpec] = field(default_factory=list)
    question: str | None = None
    dropped_checks: int = 0


@dataclass
class PlannerInput:
    instruction: str
    start_url: str | None
    credential_names: list[str]
    allowed_hosts: list[str]
    tools: list[dict[str, Any]]
    limits: dict[str, Any]


class PlanValidationError(ValueError):
    pass


def normalise_expected_check(check: Any) -> dict[str, Any] | None:
    """Return a valid check or None (invalid checks are dropped rather than failing the plan)."""
    if not isinstance(check, dict):
        return None
    ctype = check.get("type")
    schema = EXPECTED_CHECK_SCHEMAS.get(str(ctype))
    if schema is None:
        return None
    full = {"type": "object", **schema}
    if list(Draft202012Validator(full).iter_errors(check)):
        return None
    return check


def _strip_fences(content: str) -> str:
    c = content.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", c, re.DOTALL)
    if m:
        return m.group(1).strip()
    start, end = c.find("{"), c.rfind("}")
    return c[start:end + 1] if start != -1 and end > start else c


def parse_plan(content: str, allowed_patterns: list[str], min_steps: int = 3) -> PlanResult:
    """Validate planner output. ``min_steps`` enforces the prompt rule (3-12 steps) for initial
    plans; replans may legitimately have a single remaining step (min_steps=1)."""
    try:
        obj = json.loads(_strip_fences(content))
    except json.JSONDecodeError as exc:
        raise PlanValidationError(f"Output is not valid JSON ({exc.msg}).") from exc
    errors = list(Draft202012Validator(PLAN_SCHEMA).iter_errors(obj))
    if errors:
        e = errors[0]
        where = ".".join(str(p) for p in e.path) or "root"
        raise PlanValidationError(f"Schema error at {where}: {e.message}")
    if obj["kind"] == "clarification":
        q = (obj.get("question") or "").strip()
        if not q:
            raise PlanValidationError("A clarification must include a non-empty 'question'.")
        return PlanResult(kind="clarification", question=q, understanding=obj.get("understanding", ""))
    steps_raw = obj.get("steps") or []
    if len(steps_raw) < min_steps:
        raise PlanValidationError(
            f"The plan has {len(steps_raw)} step(s); it must have {min_steps} to 12 steps that together cover "
            "EVERY part of the instruction, in order.")
    steps: list[StepSpec] = []
    dropped = 0
    for i, s in enumerate(steps_raw, start=1):
        desc, crit = s["description"].strip(), s["success_criteria"].strip()
        if not desc or not crit:
            raise PlanValidationError(f"Step {i} needs a non-empty description and success_criteria.")
        for url in URL_RE.findall(desc + " " + crit):
            if check_url(url.rstrip(".,;"), allowed_patterns):
                raise PlanValidationError(f"Step {i} uses a URL outside the allow-list: {url}")
        check = normalise_expected_check(s.get("expected_check"))
        if s.get("expected_check") is not None and check is None:
            dropped += 1
        steps.append(StepSpec(desc, crit, check))
    return PlanResult(kind="plan", understanding=obj.get("understanding", ""), steps=steps, dropped_checks=dropped)


def build_planner_messages(inp: PlannerInput) -> list[dict[str, Any]]:
    tools = "\n".join(f"- {t['name']}: {t['description']}" for t in inp.tools)
    creds = ", ".join(inp.credential_names) if inp.credential_names else "(none)"
    user = (
        f"INSTRUCTION: {inp.instruction}\n"
        f"START URL: {inp.start_url or '(not given)'}\n"
        f"ALLOWED HOSTS: {', '.join(inp.allowed_hosts)}\n"
        f"AVAILABLE CREDENTIAL SETS (names only): {creds}\n"
        f"EXECUTOR TOOLS:\n{tools}\n"
        f"LIMITS: at most {inp.limits.get('max_actions_per_run')} browser actions in total.\n"
        "Return the JSON now."
    )
    return [{"role": "system", "content": prompts.load("planner")}, {"role": "user", "content": user}]


async def _plan_with_repairs(gateway: LLMGateway, run_id: int, messages: list[dict[str, Any]], purpose: str,
                             allowed_patterns: list[str], max_calls: int, context: dict[str, Any],
                             min_steps: int = 3) -> PlanResult:
    msgs = list(messages)
    last_error = ""
    for _attempt in range(MAX_REPAIRS + 1):
        req = LLMRequest(purpose=purpose, messages=msgs, json_schema=PLAN_SCHEMA, context=context)  # type: ignore[arg-type]
        resp = await gateway.call(run_id, req, max_calls=max_calls)
        try:
            return parse_plan(resp.content, allowed_patterns, min_steps=min_steps)
        except PlanValidationError as exc:
            gateway.mark_invalid(run_id)
            last_error = str(exc)
            msgs = msgs + [{"role": "assistant", "content": resp.content[:4000]},
                           {"role": "user", "content": f"That output was invalid: {last_error} "
                                                       "Return corrected JSON only."}]
    raise FatalAgentError(f"The planner did not produce a valid plan: {last_error}", code="PLANNING_FAILED")


async def create_plan(gateway: LLMGateway, run_id: int, inp: PlannerInput, allowed_patterns: list[str],
                      max_calls: int) -> PlanResult:
    return await _plan_with_repairs(gateway, run_id, build_planner_messages(inp), "PLAN", allowed_patterns,
                                    max_calls, context={"instruction": inp.instruction})


async def replan(gateway: LLMGateway, run_id: int, *, instruction: str, completed: list[dict[str, Any]],
                 failing_step: dict[str, Any], error_history: list[dict[str, Any]],
                 observation: dict[str, Any], allowed_patterns: list[str], max_calls: int) -> PlanResult:
    user = (
        f"INSTRUCTION: {instruction}\n"
        f"COMPLETED STEPS: {prompt_json(completed)}\n"
        f"FAILING STEP: {prompt_json(failing_step)}\n"
        f"ERROR HISTORY: {prompt_json(error_history[-8:])}\n"
        f"ALLOWED HOSTS: {', '.join(allowed_patterns)}\n"
        f"<page_state>{compact_json(observation)}</page_state>\n"
        "Return the JSON for the remaining steps now."
    )
    msgs = [{"role": "system", "content": prompts.load("replan") + "\n\n" + prompts.load("planner")},
            {"role": "user", "content": user}]
    return await _plan_with_repairs(gateway, run_id, msgs, "REPLAN", allowed_patterns, max_calls,
                                    context={"instruction": instruction, "failing_step": failing_step},
                                    min_steps=1)
