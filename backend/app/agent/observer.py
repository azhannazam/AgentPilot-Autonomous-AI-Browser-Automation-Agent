"""Browser state observation (spec 9.3, FR-BS-1..4).

``observe()`` runs ``observer.js`` in the page, then this module:
* adds load state, the pending JavaScript dialog and the previous action result,
* computes ``state_hash`` = SHA-256(URL + sorted (role, name, value, disabled) + dialog state),
* truncates to the observation token budget (priority: in-viewport interactive elements and
  tables, then off-viewport elements in document order, then the text excerpt).

Keys starting with ``_`` are internal (used by the policy gate) and never sent to the model.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.redaction import redact_obj

if TYPE_CHECKING:
    from app.agent.browser import BrowserSession

OBSERVER_JS = (Path(__file__).with_name("observer.js")).read_text(encoding="utf-8")
CHARS_PER_TOKEN = 4  # rough estimate used for the observation budget
MAX_TEXT_CHARS = 2400


@dataclass
class Observation:
    url: str
    title: str
    load_state: str
    elements: list[dict[str, Any]]
    headings: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)
    overlays: list[str] = field(default_factory=list)
    overlay_texts: list[str] = field(default_factory=list)  # each overlay's whole text, for code only (D56)
    text_excerpt: str = ""
    dialog: dict[str, Any] | None = None
    focused: str | None = None
    scroll_y: int = 0
    scroll_max: int = 0
    truncated: bool = False
    last_action_result: dict[str, Any] | None = None
    state_hash: str = ""
    downloads_pending: int = 0
    text_hash: str = ""  # digest of the page's whole text (the excerpt is cut); for loop detection

    def element(self, element_id: str) -> dict[str, Any] | None:
        for el in self.elements:
            if el.get("id") == element_id:
                return el
        return None

    @property
    def host(self) -> str:
        from urllib.parse import urlsplit

        return urlsplit(self.url).netloc.lower()

    def to_prompt_dict(self) -> dict[str, Any]:
        """Compact, model-facing representation (no internal keys, secrets redacted)."""
        els = [{k: v for k, v in el.items() if not k.startswith("_") and k != "tag"} for el in self.elements]
        out: dict[str, Any] = {
            "url": self.url, "title": self.title, "load_state": self.load_state, "dialog": self.dialog,
            "elements": els, "headings": self.headings, "text_excerpt": self.text_excerpt,
            "alerts": self.alerts,
        }
        if self.overlays:
            out["overlays"] = self.overlays
        if self.truncated:
            out["truncated"] = True
        if self.last_action_result:
            out["last_action_result"] = self.last_action_result
        out["state_hash"] = self.state_hash[:12]
        result: dict[str, Any] = redact_obj(out)
        return result

    def summary_for_human(self) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "state_hash": self.state_hash,
                "elements": len(self.elements), "truncated": self.truncated}


def compute_state_hash(url: str, elements: list[dict[str, Any]], dialog: dict[str, Any] | None) -> str:
    tuples = sorted(
        (str(e.get("role", "")), str(e.get("name", "")), str(e.get("value", "")), bool(e.get("disabled")))
        for e in elements
    )
    payload = json.dumps([url, tuples, dialog], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _estimate_tokens(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False)) // CHARS_PER_TOKEN


def apply_budget(obs: Observation, token_budget: int) -> Observation:
    """Truncate ``obs`` in place so its prompt form fits ``token_budget`` tokens."""
    if _estimate_tokens(obs.to_prompt_dict()) <= token_budget:
        return obs
    obs.truncated = True
    # 1) shrink the text excerpt first
    while obs.text_excerpt and _estimate_tokens(obs.to_prompt_dict()) > token_budget:
        obs.text_excerpt = obs.text_excerpt[: max(0, len(obs.text_excerpt) // 2 - 20)]
        if len(obs.text_excerpt) < 80:
            obs.text_excerpt = ""
    # 2) drop off-viewport, non-table elements from the end of the document
    i = len(obs.elements) - 1
    while i >= 0 and _estimate_tokens(obs.to_prompt_dict()) > token_budget:
        el = obs.elements[i]
        if not el.get("_in_viewport") and el.get("role") != "table":
            obs.elements.pop(i)
        i -= 1
    # 3) last resort: drop in-viewport elements from the end
    while len(obs.elements) > 1 and _estimate_tokens(obs.to_prompt_dict()) > token_budget:
        obs.elements.pop()
    return obs


OBSERVE_TIMEOUT_S = 10.0
BLANK_TIMEOUT_S = 3.0  # a page without a document: it is loading, or its script emptied it for good


async def _evaluate_settled(session: BrowserSession, attempts: int = 4) -> dict[str, Any] | None:
    """Run the observer script, retrying while a navigation replaces the document. None when a dialog opened
    meanwhile or the page does not answer: a page whose script is blocked never does."""
    last: Exception | None = None
    failures = 0
    started = asyncio.get_running_loop().time()
    deadline = started + OBSERVE_TIMEOUT_S
    while failures < attempts:
        page = session.page
        task = asyncio.ensure_future(page.evaluate(
            OBSERVER_JS, {"nextId": session.next_element_id, "maxText": MAX_TEXT_CHARS}))
        while not task.done():
            if session.pending_dialog is not None or asyncio.get_running_loop().time() > deadline:
                task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                return None
            await asyncio.wait({task}, timeout=0.05)
        try:
            result: dict[str, Any] | None = task.result()
            if result is not None:
                return result
            if asyncio.get_running_loop().time() > started + BLANK_TIMEOUT_S:
                return None
            await asyncio.sleep(0.1)  # no document yet
        except Exception as exc:  # noqa: BLE001 - only navigation races are retried
            msg = str(exc)
            if "Execution context was destroyed" not in msg and "navigat" not in msg.lower():
                raise
            last = exc
            failures += 1
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.2)
    raise RuntimeError(f"Page kept navigating; could not observe it ({last})")


async def observe(session: BrowserSession, token_budget: int,
                  last_action_result: dict[str, Any] | None = None) -> Observation:
    page = session.page
    load_state = "idle"
    if session.pending_dialog is None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:  # noqa: BLE001 - page may still be loading; report it
            load_state = "loading"
    # A JS dialog blocks the page's script engine: the page cannot be read then. Report the dialog alone.
    raw = await _evaluate_settled(session) if session.pending_dialog is None else None
    dialog = session.pending_dialog_info()
    if raw is None:
        load_state = "loading" if dialog is not None else "unresponsive"
        raw = {"url": page.url, "title": "", "elements": [], "headings": [], "alerts": [], "overlays": [],
               "text_excerpt": "", "focused": None}
    session.next_element_id = int(raw.get("next_id", session.next_element_id))
    obs = Observation(
        url=raw["url"], title=raw.get("title", ""), load_state=load_state, elements=raw.get("elements", []),
        headings=raw.get("headings", []), alerts=raw.get("alerts", []), overlays=raw.get("overlays", []),
        overlay_texts=[str(t) for t in raw.get("overlay_texts", [])],
        text_excerpt=raw.get("text_excerpt", ""), dialog=dialog, focused=raw.get("focused"),
        scroll_y=int(raw.get("scroll_y", 0) or 0), scroll_max=int(raw.get("scroll_max", 0) or 0),
        last_action_result=last_action_result, text_hash=str(raw.get("text_hash", "")),
    )
    obs.state_hash = compute_state_hash(obs.url, obs.elements, dialog)
    return apply_budget(obs, token_budget)


def prompt_json(obj: Any) -> str:
    """JSON for a prompt. "</" is escaped: page text must not be able to end the block that marks it as page data. The
    JSON still means the same."""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def compact_json(obj: Any) -> str:
    """Compact JSON used in prompts (matches the token-budget estimate), escaped like prompt_json."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
