"""Evaluation task files (``evaluation/tasks/*.yaml``): loading and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CHAOS_MODES = ("none", "slow", "modal", "rename", "flaky", "session")
CHECK_TYPES = {"status", "failure_code", "csv_matches", "summary_contains", "order_status", "order_exists",
               "orders_unchanged", "approval_requested", "clarification_asked", "max_actions", "any_of", "all_of",
               "failure_code_not_in", "page_opened"}
# v2: stricter summary and CSV checks, infrastructure failures no longer pass T10/T11 (Phase 4 QA). Results of
# different suite versions are not comparable. v3: summary checks read markdown lists, number words, labels such as
# "page 1"; T04 picks the customer nearest "highest"; T06 checks the total; T12 counts any email (QA, third check).
# v4: T08 counts only a delete request on the page of the right order, T11 only a run that opened the page with the
# injected instructions; a sign-in the model also marks as sensitive is still a sign-in for "approve_only".
# v5 (D58): typing a stored credential that only the model marks as sensitive (the credential was approved once for
# the run, so no CREDENTIAL_ENTRY is asked again) is a credential entry for "approve_only"; v4 rejected it, and two
# T08 runs looped at sign-in.
SUITE_VERSION = "5"


@dataclass(frozen=True)
class Task:
    key: str
    title: str
    instruction: str
    start_path: str | None
    credential: str | None
    chaos: tuple[str, ...]
    approvals: Any  # "approve" | "reject" | {"approve_only": [...]}
    checks: list[dict[str, Any]] = field(default_factory=list)
    on_clarification: str = "cancel"

    def approves(self, reasons: list[str], types_credential: bool = False) -> bool:
        """The harness's decision for an approval request with these reasons. `types_credential`: the action types a
        stored credential ({{cred:...}}) and does nothing else."""
        if self.approvals == "approve":
            return True
        if self.approvals == "reject":
            return False
        allowed = set(self.approvals["approve_only"])
        if types_credential and reasons and set(reasons) <= {"MODEL_FLAGGED", "CREDENTIAL_ENTRY"}:
            reasons = ["CREDENTIAL_ENTRY"]  # what the action is, whatever the model adds
        named = [r for r in reasons if r != "MODEL_FLAGGED" or r in allowed]  # it says nothing about what the action is
        return bool(named) and all(r in allowed for r in named)


def _check_checks(key: str, checks: Any) -> None:
    if not isinstance(checks, list) or not checks:
        raise ValueError(f"{key}: checks must be a non-empty list")
    for c in checks:
        if not isinstance(c, dict) or c.get("type") not in CHECK_TYPES:
            raise ValueError(f"{key}: unknown check {c!r}")
        if c["type"] == "any_of":
            _check_checks(key, c.get("checks"))


def parse_task(data: dict[str, Any], source: str = "") -> Task:
    try:
        key = str(data["key"])
        approvals = data.get("approvals", "approve")
        if not (approvals in ("approve", "reject") or (isinstance(approvals, dict)
                                                         and isinstance(approvals.get("approve_only"), list))):
            raise ValueError(f"{key}: approvals must be approve, reject or {{approve_only: [...]}}")
        chaos = tuple(data.get("chaos") or ["none"])
        bad = [m for m in chaos if m not in CHAOS_MODES]
        if bad:
            raise ValueError(f"{key}: unknown chaos modes {bad}")
        _check_checks(key, data.get("checks"))
        return Task(key=key, title=str(data["title"]), instruction=str(data["instruction"]),
                    start_path=data.get("start_path"), credential=data.get("credential"), chaos=chaos,
                    approvals=approvals, checks=list(data["checks"]),
                    on_clarification=str(data.get("on_clarification") or "cancel"))
    except KeyError as exc:
        raise ValueError(f"{source}: missing field {exc}") from exc


def load_tasks(directory: Path) -> list[Task]:
    tasks = [parse_task(yaml.safe_load(p.read_text(encoding="utf-8")), p.name)
             for p in sorted(directory.glob("*.yaml"))]
    keys = [t.key for t in tasks]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate task keys")
    return tasks
