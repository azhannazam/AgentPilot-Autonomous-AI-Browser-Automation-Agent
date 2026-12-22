"""Versioned prompt files (NFR-11: prompts versioned in files)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parents[1] / "prompts"
PROMPT_VERSION = "agent-v10"  # v10: URLs in the task may be opened, totals not visible rows, data read counts as proof
FILES = {
    "planner": "planner_v5.md", "actor": "actor_v6.md", "verify": "verify_v3.md",
    "replan": "replan_v3.md", "summary": "summary_v2.md",
}


@lru_cache
def load(name: str) -> str:
    return (PROMPT_DIR / FILES[name]).read_text(encoding="utf-8").strip()
