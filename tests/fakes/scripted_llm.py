"""Scripted fake LLM scripts for tests (spec 13.1).

The fake itself lives in ``app.agent.llm.scripted`` so the backend can load it with
``LLM_MODE=scripted`` for UI E2E tests; this module holds the recorded scripts.
"""

from __future__ import annotations

from typing import Any

from app.agent.llm.scripted import ScriptedLLM

REFERENCE_INSTRUCTION = ("Open the demo website, log in using the provided test account, find all pending orders, "
                         "export them to CSV and generate a summary.")


def el(role: str, name: str, contains: bool = False) -> dict[str, Any]:
    return {"$element": {"role": role, "name": name, "contains": contains}}


def reference_plan() -> dict[str, Any]:
    return {
        "kind": "plan",
        "understanding": "Log in to the demo shop, export pending orders to CSV and summarise them.",
        "steps": [
            {"description": "Open the demo website login page",
             "success_criteria": "Login form with username and password fields is visible",
             "expected_check": {"type": "element_present", "role": "textbox", "name": "Password"}},
            {"description": "Log in with the provided test account", "success_criteria": "Page shows the user is signed in",
             "expected_check": {"type": "text_visible", "text": "Signed in as"}},
            {"description": "Open the orders page and filter by status Pending",
             "success_criteria": "Orders table shows only rows with status Pending",
             "expected_check": {"type": "table_all_rows_match", "column": "Status", "value": "Pending"}},
            {"description": "Export all pending orders to a CSV file",
             "success_criteria": "A CSV artifact exists containing every pending order",
             "expected_check": {"type": "artifact_exists", "kind": "CSV", "min_rows": 1}},
            {"description": "Write a summary of the pending orders",
             "success_criteria": "Summary text produced with count and total", "expected_check": None},
        ],
    }


def reference_actions(base_url: str) -> list[dict[str, Any]]:
    return [
        {"tool": "navigate", "args": {"url": f"{base_url}/login"}, "reasoning": "Go to the login page."},
        {"tool": "step_done", "args": {"evidence": "Login form visible"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"},
         "reasoning": "Enter the test account username."},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"},
         "reasoning": "Enter the stored password."},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}, "reasoning": "Submit the login form."},
        {"tool": "step_done", "args": {"evidence": "Signed in as indicator visible"}},
        {"tool": "click", "args": {"element_id": el("link", "Orders")}, "reasoning": "Open orders."},
        {"tool": "select_option", "args": {"element_id": el("combobox", "Status"), "option": "Pending"},
         "reasoning": "Filter pending orders."},
        {"tool": "step_done", "args": {"evidence": "Only pending orders shown"}},
        {"tool": "click_and_download", "args": {"element_id": el("link", "Export CSV")},
         "reasoning": "Use the site's export."},
        {"tool": "step_done", "args": {"evidence": "CSV downloaded"}},
        {"tool": "summarise_data", "args": {"data_ref": "d1", "focus": "pending orders count and total"}},
        {"tool": "step_done", "args": {"evidence": "Summary produced"}},
    ]


def reference_script(base_url: str) -> dict[str, Any]:
    return {"plans": [reference_plan()], "actions": reference_actions(base_url)}


def reference_llm(base_url: str) -> ScriptedLLM:
    return ScriptedLLM(reference_script(base_url))


SIMPLE_INSTRUCTION = "Open the demo site login page, then the 200-button fixture page, then the login page again."


def simple_script(base_url: str) -> dict[str, Any]:
    """Three non-sensitive navigation steps: no approvals, fast, deterministic (run manager / SSE tests)."""
    def step(n: int, path: str) -> dict[str, Any]:
        return {"description": f"Step {n}: open {path}", "success_criteria": f"URL contains {path}",
                "expected_check": {"type": "url_contains", "value": path}}
    paths = ["/login", "/fixtures/many", "/login"]
    actions: list[dict[str, Any]] = []
    for p in paths:
        actions += [{"tool": "navigate", "args": {"url": f"{base_url}{p}"}, "reasoning": f"Open {p}."},
                    {"tool": "step_done", "args": {"evidence": f"On {p}"}}]
    return {"plans": [{"kind": "plan", "understanding": "Visit three pages.",
                       "steps": [step(i + 1, p) for i, p in enumerate(paths)]}],
            "actions": actions}


def clarification_plan(question: str = "Which status should be exported?") -> dict[str, Any]:
    return {"kind": "clarification", "question": question, "understanding": "The status is ambiguous."}


def login_actions(base_url: str) -> list[dict[str, Any]]:
    return [
        {"tool": "navigate", "args": {"url": f"{base_url}/login"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Email"), "text": "{{cred:demo.username}}"}},
        {"tool": "type_text", "args": {"element_id": el("textbox", "Password"), "text": "{{cred:demo.password}}"}},
        {"tool": "click", "args": {"element_id": el("button", "Sign in")}},
    ]


SHIP_ORDER_INSTRUCTION = "Ship order 1027"


def ship_order_script(base_url: str) -> dict[str, Any]:
    """Four approval gates: credential entry, 'Delete order' click, the delete confirm dialog, 'Mark as shipped'.

    A human who rejects only the confirm dialog keeps the order and ships it (the run still succeeds).
    """
    plan = {"kind": "plan", "understanding": "u", "steps": [
        {"description": "Log in with the test account", "success_criteria": "signed in", "expected_check": None},
        {"description": "Open order ORD-1027", "success_criteria": "order page",
         "expected_check": {"type": "url_contains", "value": "/orders/1027"}},
        {"description": "Mark the order as shipped", "success_criteria": "confirmation shown",
         "expected_check": {"type": "text_visible", "text": "Order marked as shipped"}},
    ]}
    actions = login_actions(base_url) + [
        {"tool": "navigate", "args": {"url": f"{base_url}/orders/1027"}},
        {"tool": "click", "args": {"element_id": el("button", "Delete order")}},
        {"tool": "handle_dialog", "args": {"accept": True}},
        {"tool": "handle_dialog", "args": {"accept": False}},
        {"tool": "click", "args": {"element_id": el("button", "Mark as shipped")}},
    ]
    return {"plans": [plan], "actions": actions}
