"""Plain-language descriptions of proposed actions (spec 8.2 "Approval decision").

Used by the approval dialog, the action log and reports. Secret placeholders are never
expanded: they are shown as "the stored password (credential: demo)".
"""

from __future__ import annotations

from typing import Any

from app.agent.secrets import PLACEHOLDER_RE, display

MAX_TEXT = 80


def _target_label(target: dict[str, Any] | None) -> str:
    if not target:
        return "the element"
    role = str(target.get("role") or "element")
    name = str(target.get("name") or "").strip()
    return f"the {role} '{name[:MAX_TEXT]}'" if name else f"the unnamed {role}"


def describe_action(tool: str, args: dict[str, Any], target: dict[str, Any] | None = None) -> str:
    args = args or {}
    if tool == "navigate":
        return f"Open {args.get('url', '(no URL)')}"
    if tool == "click":
        return f"Click {_target_label(target)}"
    if tool == "click_and_download":
        return f"Click {_target_label(target)} and save the downloaded file"
    if tool == "type_text":
        text = str(args.get("text", ""))
        whole = PLACEHOLDER_RE.fullmatch(text.strip())
        if whole:
            return f"Type the stored {whole.group(2)} (credential: {whole.group(1)}) into {_target_label(target)}"
        shown = display(text)
        if len(shown) > MAX_TEXT:
            shown = shown[:MAX_TEXT] + "…"
        return f"Type \"{shown}\" into {_target_label(target)}"
    if tool == "select_option":
        return f"Choose '{args.get('option', '')}' in {_target_label(target)}"
    if tool == "set_checked":
        return f"{'Tick' if args.get('checked') else 'Untick'} {_target_label(target)}"
    if tool == "press_key":
        return f"Press the {args.get('key', '?')} key"
    if tool == "scroll":
        return f"Scroll {args.get('direction', 'down')}"
    if tool == "go_back":
        return "Go back to the previous page"
    if tool == "extract_text":
        return f"Read the text of {_target_label(target)}" if args.get("element_id") else "Read the page text"
    if tool == "ask_user":
        return f"Ask you: {str(args.get('question', ''))[:200]}"
    if tool == "handle_dialog":
        return "Accept the browser dialog" if args.get("accept") else "Dismiss the browser dialog"
    if tool == "wait_for":
        return "Wait for the page to change"
    if tool == "extract_table":
        return "Read the table on the page" + (" (all pages)" if args.get("all_pages") else "")
    if tool == "save_csv":
        return f"Save data {args.get('data_ref', '')} as {args.get('filename', 'a CSV file')}"
    if tool == "summarise_data":
        return f"Summarise data {args.get('data_ref', '')}"
    if tool == "step_done":
        return "Mark the current step as done"
    if tool == "give_up":
        return "Stop the task"
    return f"Run {tool}"
