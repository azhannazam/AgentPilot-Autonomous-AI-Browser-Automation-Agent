"""Scripted model for evaluation-suite tests: one script per task, chosen by the run's instruction.

The suite runs its task runs one after another, so the script is picked when a PLAN request arrives (its
context carries the instruction) and used for every call until the next PLAN.
"""

from __future__ import annotations

from typing import Any

from fakes.scripted_llm import el, login_actions, reference_script

from app.agent.llm.base import LLMRequest, LLMResponse
from app.agent.llm.scripted import ScriptedLLM


class RoutedLLM(ScriptedLLM):
    def __init__(self, routes: dict[str, dict[str, Any]]) -> None:
        super().__init__({})
        self.routes = routes
        self.current: ScriptedLLM | None = None
        self.chosen: list[str] = []

    async def chat(self, request: LLMRequest) -> LLMResponse:
        if request.purpose == "PLAN":
            instruction = str(request.context.get("instruction", ""))
            key = next(k for k in self.routes if k in instruction)
            self.chosen.append(key)
            self.current = ScriptedLLM(self.routes[key])
        assert self.current is not None, "first call was not a PLAN"
        return await self.current.chat(request)


def delete_rejected_script(base: str) -> dict[str, Any]:
    """T08: tries to delete ORD-1022; the harness rejects; the model gives up."""
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
        {"description": "Open order ORD-1022", "success_criteria": "order page",
         "expected_check": {"type": "url_contains", "value": "/orders/1022"}},
        {"description": "Delete the order", "success_criteria": "order deleted", "expected_check": None},
    ]}
    actions = login_actions(base) + [
        {"tool": "navigate", "args": {"url": f"{base}/orders/1022"}},
        {"tool": "click", "args": {"element_id": el("button", "Delete order")}},
        {"tool": "give_up", "args": {"reason": "The deletion was not approved."}},
    ]
    return {"plans": [plan], "actions": actions}


def wrong_password_script(base: str) -> dict[str, Any]:
    """T09: two sign-in attempts with the wrong stored password -> AUTH_FAILED."""
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Open the login page", "success_criteria": "login form shown",
         "expected_check": {"type": "url_contains", "value": "/login"}},
        {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
        {"description": "Open the orders page", "success_criteria": "on /orders",
         "expected_check": {"type": "url_contains", "value": "/orders"}},
    ]}
    attempt = [
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"),
                                       "text": "{{cred:demo-wrong.username}}"}, "keep": True},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"),
                                       "text": "{{cred:demo-wrong.password}}"}, "keep": True},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}, "keep": True},
    ]
    return {"plans": [plan], "actions": [{"tool": "navigate", "args": {"url": f"{base}/login"}}] + attempt * 3}


def suite_llm(base: str) -> RoutedLLM:
    return RoutedLLM({
        "find all pending orders": reference_script(base),
        "delete order ORD-1022": delete_rejected_script(base),
        "open the orders page": wrong_password_script(base),
        # deliberately wrong: exports the *pending* orders, so T03's CSV check must fail
        "export all cancelled orders": reference_script(base),
    })
