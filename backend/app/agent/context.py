"""Per-run state and the services tools use (artifacts, datasets, summaries, settings)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.agent import prompts
from app.agent.llm.base import LLMRequest
from app.agent.observer import prompt_json
from app.agent.summary import brief_facts, check_numbers, compute_facts, template_summary
from app.agent.verifier import StepEvidence
from app.redaction import redact, redact_obj
from app.services.artifacts import run_dir, store_artifact

if TYPE_CHECKING:
    from app.agent.browser import BrowserSession
    from app.agent.loop import AgentDeps

log = logging.getLogger(__name__)


class RunControl:
    """Signals from the API/run manager into a running run (cancel, pause/resume, plan review)."""

    def __init__(self) -> None:
        self.cancel = asyncio.Event()
        self.unpaused = asyncio.Event()
        self.unpaused.set()
        self.plan_decided = asyncio.Event()
        self.plan_approved: bool = False
        self.pause_requested = False
        # ask_user (spec 9.4): the loop waits on answer_ready while the run is NEEDS_CLARIFICATION.
        self.answer_ready = asyncio.Event()
        self.answer: str | None = None
        self.awaiting_answer = False

    def deliver_answer(self, answer: str) -> None:
        self.answer = answer
        self.answer_ready.set()

    def request_pause(self) -> None:
        self.pause_requested = True
        self.unpaused.clear()

    def request_resume(self) -> None:
        self.pause_requested = False
        self.unpaused.set()

    def request_cancel(self) -> None:
        self.cancel.set()
        self.unpaused.set()
        self.plan_decided.set()
        self.answer_ready.set()


class RunClock:
    """Wall-clock budget that excludes time spent waiting for approvals or paused."""

    def __init__(self) -> None:
        self._start = time.monotonic()
        self._paused_total = 0.0
        self._paused_at: float | None = None

    def pause(self) -> None:
        if self._paused_at is None:
            self._paused_at = time.monotonic()

    def resume(self) -> None:
        if self._paused_at is not None:
            self._paused_total += time.monotonic() - self._paused_at
            self._paused_at = None

    @property
    def elapsed(self) -> float:
        now = self._paused_at if self._paused_at is not None else time.monotonic()
        return now - self._start - self._paused_total


@dataclass
class RunContext:
    deps: AgentDeps
    run_id: int
    instruction: str
    start_url: str | None
    limits: dict[str, Any]
    settings: dict[str, Any]
    credential_names: list[str]
    credential_hosts: dict[str, str]
    allowed_patterns: list[str]
    headless: bool
    session: BrowserSession | None = None
    action_id: int | None = None
    clock: RunClock = field(default_factory=RunClock)
    evidence: StepEvidence = field(default_factory=StepEvidence)
    approved_credentials: set[str] = field(default_factory=set)
    visited_hosts: set[str] = field(default_factory=set)
    datasets: dict[str, tuple[list[str], list[dict[str, str]]]] = field(default_factory=dict)
    dataset_info: list[dict[str, Any]] = field(default_factory=list)
    summaries: list[dict[str, Any]] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)
    secret_typed_url: str | None = None
    # Key of the sign-in form a person approved credential entry into in this run (D36). Only a submit of that
    # form may send data without its own approval.
    approved_login_form: str | None = None
    # Requests from this position in ``session.sent_writes`` on can prove a sign-in: those of the last action (D38).
    sign_in_from: int = 0
    signed_in: bool = False  # the site accepted a request that carried the password, and its form went away by itself
    sign_ins: int = 0  # how many times (lets a step tell whether it signed in itself)
    typed_passwords: set[str] = field(default_factory=set, repr=False)  # must not be visible in a screenshot (D40)
    login_rejections: int = 0  # sign-in submissions the site answered with the sign-in form again
    last_action_result: dict[str, Any] | None = None
    # What steps stated, every value checked against the pages (D46). True: it came from a step that reports, not from
    # one that only looked something up.
    answers: list[tuple[bool, str]] = field(default_factory=list)
    # Datasets read from one page of a longer list: data_ref -> (first row number or None, rows in all or 0).
    data_parts: dict[str, tuple[int | None, int]] = field(default_factory=dict)
    data_whole: set[str] = field(default_factory=set)  # read to the end, or the page said it shows all (D56)
    unsent_search: str | None = None  # the page where a search was typed and not sent yet
    pages_seen: list[str] = field(default_factory=list)  # text of the latest pages shown to the model
    records_seen: set[str] = field(default_factory=set)  # records of the task that were opened or used (D45)
    read_texts: list[str] = field(default_factory=list)  # the latest texts the agent read with extract_text
    # Requests sent by approved actions other than signing in or out; the site's answer may still come (D50).
    changes: list[dict[str, Any]] = field(default_factory=list)
    extensions: set[str] = field(default_factory=set)  # goals for which the plan was extended once (D50)

    @property
    def dir(self) -> Path:
        return run_dir(self.deps.data_dir, self.run_id)

    # ------------------------------------------------------------------ RunServices
    def setting(self, key: str) -> Any:
        return self.limits.get(key, self.settings.get(key))

    def save_artifact(self, *, kind: str, name: str, content: bytes | None = None, path: Any = None,
                      mime_type: str, meta: dict[str, Any] | None = None) -> int:
        art = store_artifact(self.deps.db, self.deps.data_dir, run_id=self.run_id, kind=kind, name=name,
                             mime_type=mime_type, content=content, path=Path(path) if path else None,
                             action_id=self.action_id, meta=meta)
        info = {"artifact_id": art.id, "kind": kind, "name": art.name, "rows": (meta or {}).get("rows")}
        if kind in ("CSV", "DOWNLOAD") and (meta or {}).get("data_ref"):
            info["data_ref"] = str((meta or {})["data_ref"])  # the rows the file holds (D57)
        self.evidence.artifacts.append(info)
        if kind in ("CSV", "DOWNLOAD"):
            self.files.append(info)
        self.deps.events.publish(self.run_id, "artifact.created", {
            **info, "action_id": self.action_id, "size_bytes": art.size_bytes,
            "download_url": f"/api/v1/artifacts/{art.id}/download"})
        return art.id

    def store_data(self, rows: list[dict[str, str]], columns: list[str], source: str) -> str:
        ref = f"d{len(self.datasets) + 1}"
        # A page can print a password in a table. Everything made from the data (file, CSV, summary) is made from this.
        source = redact(source, passwords_only=True)
        columns = redact_obj(columns, passwords_only=True)
        rows = redact_obj(rows, passwords_only=True)
        for known, data in self.datasets.items():
            if data == (columns, rows):  # read again: nothing new to store
                info = next(d for d in self.dataset_info if d["data_ref"] == known)
                self.evidence.artifacts.append({"artifact_id": info["artifact_id"], "kind": "EXTRACTED_DATA",
                                                "name": f"{known}.json", "rows": len(rows)})
                return known
        self.datasets[ref] = (columns, rows)
        content = json.dumps({"data_ref": ref, "source": source, "columns": columns, "rows": rows},
                             ensure_ascii=False, indent=1).encode("utf-8")
        artifact_id = self.save_artifact(kind="EXTRACTED_DATA", name=f"{ref}.json", content=content,
                           mime_type="application/json", meta={"rows": len(rows), "columns": columns,
                                                               "data_ref": ref, "source": source})
        self.dataset_info.append({"data_ref": ref, "artifact_id": artifact_id, "rows": len(rows), "columns": columns,
                                  "source": source})
        return ref

    def load_data(self, data_ref: str) -> tuple[list[str], list[dict[str, str]]]:
        return self.datasets[data_ref]

    def data_names(self) -> list[str]:
        return list(self.datasets)

    async def summarise(self, data_ref: str, focus: str | None) -> dict[str, Any]:
        columns, rows = self.load_data(data_ref)
        facts = compute_facts(columns, rows)
        method, text, ok = "template", "", False
        note = ""
        for _attempt in range(2):  # first try + one regeneration
            msgs = [
                {"role": "system", "content": prompts.load("summary")},
                {"role": "user", "content": (
                    f"TASK: {self.instruction}\nFOCUS: {focus or '(none)'}\n"
                    f"COMPUTED FACTS: {prompt_json(facts)}\n"
                    f"<data>{prompt_json(rows[:30])}</data>{note}")},
            ]
            resp = await self.deps.gateway.call(
                self.run_id, LLMRequest(purpose="SUMMARISE", messages=msgs,
                                        context={"facts": facts, "focus": focus}),
                max_calls=int(self.limits["max_llm_calls_per_run"]), action_id=self.action_id)
            candidate = resp.content.strip()
            good, bad = check_numbers(candidate, facts)
            if candidate and good:
                method, text, ok = "llm_checked", candidate, True
                break
            self.deps.gateway.mark_invalid(self.run_id)
            note = (f"\nYour previous summary used numbers that are not in COMPUTED FACTS: {', '.join(bad)}. "
                    "Rewrite it using only numbers from COMPUTED FACTS.")
        if not ok:
            text, method, ok = template_summary(facts, focus), "template_fallback", True
        out = {"summary": text, "facts": facts, "facts_brief": brief_facts(facts), "numbers_ok": ok,
               "method": method, "data_ref": data_ref}
        self.summaries.append(out)
        self.evidence.summaries.append(out)
        return out
