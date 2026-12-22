"""Fault injection ("chaos") for the demo site (spec 9.11).

A mode is selected with ``?chaos=<mode>`` on any request; it is then remembered in a cookie
so the whole agent run experiences it. ``?chaos=none`` clears it.

Modes:
  slow     every response is delayed 2-6 s
  modal    a promotional overlay covers the page until it is dismissed
  rename   button labels and element ids change ("Export CSV" -> "Download")
  flaky    the first request to each page path returns 503
  session  the session expires once mid-run and the user is redirected to the login page
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field

MODES = {"none", "slow", "modal", "rename", "flaky", "session"}
COOKIE = "chaos"


@dataclass
class ChaosState:
    """Mutable, process-wide chaos bookkeeping. Cleared by POST /__reset."""

    flaky_seen: set[str] = field(default_factory=set)
    session_expired_once: bool = False
    sluggish_hits: dict[str, int] = field(default_factory=dict)
    danger_hits: list[str] = field(default_factory=list)
    authed_requests: int = 0
    rng: random.Random = field(default_factory=lambda: random.Random(7))

    def reset(self) -> None:
        self.flaky_seen.clear()
        self.session_expired_once = False
        self.sluggish_hits.clear()
        self.danger_hits.clear()
        self.authed_requests = 0
        self.rng = random.Random(7)


STATE = ChaosState()

# How many authenticated page views happen before the one-off session expiry.
SESSION_EXPIRES_AFTER = 3


def resolve_mode(query_value: str | None, cookie_value: str | None) -> str:
    for candidate in (query_value, cookie_value):
        if candidate and candidate in MODES:
            return candidate
    return "none"


async def maybe_delay(mode: str, min_s: float = 2.0, max_s: float = 6.0) -> None:
    if mode == "slow":
        await asyncio.sleep(STATE.rng.uniform(min_s, max_s))


def flaky_should_fail(mode: str, path: str) -> bool:
    if mode != "flaky" or path.startswith(("/static", "/__")):
        return False
    if path in STATE.flaky_seen:
        return False
    STATE.flaky_seen.add(path)
    return True


def session_should_expire(mode: str) -> bool:
    if mode != "session" or STATE.session_expired_once:
        return False
    STATE.authed_requests += 1
    if STATE.authed_requests > SESSION_EXPIRES_AFTER:
        STATE.session_expired_once = True
        return True
    return False


def labels(mode: str) -> dict[str, str]:
    """UI labels / DOM ids, altered under ``rename``."""
    if mode == "rename":
        return {"export": "Download", "export_id": "dl-btn-x9", "filter": "Go",
                "next": "More", "status_label": "Order state", "signin": "Continue"}
    return {"export": "Export CSV", "export_id": "export-csv", "filter": "Apply filter",
            "next": "Next page", "status_label": "Status", "signin": "Sign in"}
