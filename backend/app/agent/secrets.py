"""Credential placeholders (spec 9.4 "Secret placeholders", BR-4).

The model writes ``{{cred:<name>.username}}`` / ``{{cred:<name>.password}}``. Substitution
happens only inside the tool runner, immediately before Playwright types, and only when the
current page host matches the credential's ``host_pattern``.
"""

from __future__ import annotations

import re
from collections.abc import Callable

PLACEHOLDER_RE = re.compile(r"\{\{\s*cred:([A-Za-z0-9_-]+)\.(username|password)\s*\}\}")


def find_placeholders(text: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in PLACEHOLDER_RE.finditer(text or "")]


def substitute(text: str, lookup: Callable[[str, str], str]) -> str:
    return PLACEHOLDER_RE.sub(lambda m: lookup(m.group(1), m.group(2)), text)


def display(text: str) -> str:
    """Human-facing rendering (spec 8.4): '•••• (credential: demo)'."""
    return PLACEHOLDER_RE.sub(lambda m: f"•••• (credential: {m.group(1)})", text or "")
