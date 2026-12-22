"""Error classification, recovery ladder and loop detection (spec 9.7). Pure logic.

Ladder: L1 RETRY -> L2 REOBSERVE -> L3 ALTERNATIVE -> L4 REPLAN -> L5 FAIL.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

# error_type -> (recoverable, first response level)
CLASSIFICATION: dict[str, tuple[bool, str]] = {
    "TIMEOUT": (True, "L1_RETRY"),
    "NAVIGATION_FAILED": (True, "L1_RETRY"),
    "ELEMENT_NOT_FOUND": (True, "L2_REOBSERVE"),
    "STALE_ELEMENT": (True, "L2_REOBSERVE"),
    "ELEMENT_NOT_INTERACTABLE": (True, "L2_REOBSERVE"),
    "UNEXPECTED_DIALOG": (True, "L3_ALTERNATIVE"),
    "VERIFICATION_FAILED": (True, "L3_ALTERNATIVE"),
    "HTTP_4XX": (True, "L3_ALTERNATIVE"),
    "ACTION_FAILED": (True, "L3_ALTERNATIVE"),
    "DOWNLOAD_FAILED": (True, "L1_RETRY"),
    "INVALID_TOOL_CALL": (True, "FEEDBACK"),
    "DOMAIN_NOT_ALLOWED": (False, "FEEDBACK"),
    "URL_SCHEME_BLOCKED": (False, "FEEDBACK"),
    "CREDENTIAL_HOST_MISMATCH": (False, "FEEDBACK"),
    "UNKNOWN_CREDENTIAL": (False, "FEEDBACK"),
    "FILE_UPLOAD_BLOCKED": (False, "FEEDBACK"),
    "APPROVAL_REJECTED": (False, "FEEDBACK"),
    "APPROVAL_EXPIRED": (False, "FAIL"),
    "BROWSER_CRASHED": (False, "FAIL"),
    "STORAGE_ERROR": (False, "FAIL"),
    "AUTH_FAILED": (False, "FAIL"),
    "LOGIN_REJECTED": (False, "FEEDBACK"),
    # The write guard stopped an unapproved request that sends data; the model may re-propose the action
    # with sensitive: true, which asks a person.
    "DIALOG_OPEN": (False, "FEEDBACK"),
    "PAGE_UNRESPONSIVE": (False, "FEEDBACK"),
    "PASSWORD_FIELD_CHANGED": (False, "FEEDBACK"),
    "WRITE_BLOCKED": (False, "FEEDBACK"),  # the second rejection in a run ends it with AUTH_FAILED
}

LEVELS = ("L1_RETRY", "L2_REOBSERVE", "L3_ALTERNATIVE", "L4_REPLAN")
L1_BACKOFF_S = (0.5, 2.0)


def classify(error_type: str) -> tuple[bool, str]:
    return CLASSIFICATION.get(error_type, (True, "L3_ALTERNATIVE"))


def normalise_args(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class LoopDetector:
    """Two rules, both at ``threshold``:

    * the same (tool, arguments, page state and text) anywhere in the run. The state alone has no text in it, so a
      page that changes without loading (a queue, "Next", "Load more") would look the same every time;
    * the same action on the same element several times in a row while the page's state and text stay the same. The
      element is identified by what it is, not by its id: ids change whenever a page loads, which hid a loop of
      reloads (D41). Only repeats in a row count, so going back and forth or paging through a list is no loop.
    """

    threshold: int
    counts: Counter[tuple[str, str, str, str]] = field(default_factory=Counter)
    detections: int = 0
    repeats: int = 0  # how often the last recorded action has been done in this same state
    _last: tuple[str, ...] | None = None
    _in_a_row: int = 0

    def record(self, tool: str, args: dict[str, Any], state_hash: str, target: str | None = None,
               text_hash: str = "") -> bool:
        if tool in ("step_done", "give_up", "ask_user"):
            self.repeats = 0
            return False
        key = (tool, normalise_args(args), state_hash, text_hash)
        self.counts[key] += 1
        same = (tool, normalise_args({**args, "element_id": target}), state_hash, text_hash) if target else None
        self._in_a_row = self._in_a_row + 1 if same is not None and same == self._last else 1
        self._last = same
        self.repeats = max(self.counts[key], self._in_a_row)
        if self.counts[key] >= self.threshold or self._in_a_row >= self.threshold:
            self.detections += 1
            self.counts[key] = 0
            self._last, self._in_a_row = None, 0
            return True
        return False


@dataclass
class StepRecoveryState:
    """Per-step counters driving the ladder."""

    alternatives_used: int = 0
    failed_step_done_claims: int = 0
    error_history: list[dict[str, Any]] = field(default_factory=list)

    def next_level_after_failure(self, error_type: str, retries_used: int, max_retries: int,
                                 max_alternatives: int) -> str:
        recoverable, first = classify(error_type)
        if not recoverable:
            return "FAIL" if first == "FAIL" else "FEEDBACK"
        if first in ("L1_RETRY", "L2_REOBSERVE") and retries_used < max_retries:
            return first
        if self.alternatives_used < max_alternatives:
            return "L3_ALTERNATIVE"
        return "L4_REPLAN"
