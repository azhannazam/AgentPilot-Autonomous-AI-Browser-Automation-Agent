"""Tool runner (spec 4.2 "Tool runner", 9.4, BR-3, BR-4).

The last gate before Playwright:
1. BR-3 - ``assert_execution_permitted`` (approval record required for sensitive actions);
2. BR-4 - credential placeholders are substituted here and only here, and only when the
   live page host matches the credential's host pattern;
3. the tool executes; Playwright exceptions become classified ``ToolError``s.
"""

from __future__ import annotations

from collections.abc import Callable

from app.agent.approvals import assert_execution_permitted
from app.agent.browser import bounded
from app.agent.policy import host_matches
from app.agent.secrets import find_placeholders, substitute
from app.agent.tools import get_tool
from app.agent.tools.base import Tool, ToolContext, ToolResult
from app.agent.validator import NormalisedCall
from app.db import Database
from app.errors import ToolError
from app.services.vault import ResolvedCredential

DIALOG_GRACE_S = 1.0  # a tool that knows about dialogs returns its own result well within this


class CredentialResolver:
    """Lazily decrypts credential sets available to the run (never exposed to the model)."""

    def __init__(self, loader: Callable[[str], ResolvedCredential | None]) -> None:
        self._loader = loader
        self._cache: dict[str, ResolvedCredential] = {}

    def get(self, name: str) -> ResolvedCredential:
        if name not in self._cache:
            cred = self._loader(name)
            if cred is None:
                raise ToolError("UNKNOWN_CREDENTIAL", f"No credential set named '{name}'.", recoverable=False)
            self._cache[name] = cred
        return self._cache[name]


def _time_limit(ctx: ToolContext, tool: Tool) -> float | None:
    """Never shorter than an ordinary slow action under the time limits an admin set for the browser."""
    if tool.max_seconds is None:
        return None
    return max(tool.max_seconds, 2 * max(ctx.session.action_timeout_ms, ctx.session.navigation_timeout_ms) / 1000)


async def execute(db: Database, ctx: ToolContext, call: NormalisedCall, action_id: int,
                  credentials: CredentialResolver) -> ToolResult:
    assert_execution_permitted(db, action_id)  # BR-3 - raises ApprovalNotGranted
    tool = get_tool(call.tool)
    if tool is None:  # validated earlier; defensive
        raise ToolError("INVALID_TOOL_CALL", f"Unknown tool {call.tool}", recoverable=False)
    ctx.session.check_alive()
    if ctx.session.pending_dialog is not None and tool.touches_page and tool.name != "handle_dialog":
        raise ToolError("DIALOG_OPEN", "A dialog is open and blocks the page. Answer it with handle_dialog first.",
                        recoverable=False)
    if call.tool == "type_text" and find_placeholders(str(call.args.get("text", ""))):
        live_host = ctx.session.page.url.split("/")[2].lower() if "://" in ctx.session.page.url else ""

        def lookup(name: str, field: str) -> str:
            cred = credentials.get(name)
            if not host_matches(live_host, cred.host_pattern):
                raise ToolError("CREDENTIAL_HOST_MISMATCH",
                                f"Credential '{name}' may not be used on {live_host}.", recoverable=False)
            return cred.username if field == "username" else cred.password

        ctx.resolved_text = substitute(str(call.args["text"]), lookup)
        ctx.password_only = any(f == "password" for _, f in find_placeholders(str(call.args["text"])))
    try:
        if not tool.touches_page or tool.name == "handle_dialog":
            return await tool.execute(ctx, call.args)
        how, result = await bounded(ctx.session, tool.execute(ctx, call.args), seconds=_time_limit(ctx, tool),
                                    dialog_grace=DIALOG_GRACE_S)
        if how == "dialog":
            more = " No rows were stored: go back to the table's first page before you extract it again." \
                if tool.name == "extract_table" else ""
            raise ToolError("DIALOG_OPEN", "The page opened a dialog before this action was finished. Answer it with "
                            f"handle_dialog, then check what the page shows.{more}", recoverable=False)
        if how == "timeout" or result is None:
            raise ToolError("PAGE_UNRESPONSIVE", "The page stopped answering; a script may be blocking it. "
                            "Navigate to the page you need instead of trying again.", recoverable=False)
        return result
    finally:
        ctx.resolved_text, ctx.password_only = None, False
