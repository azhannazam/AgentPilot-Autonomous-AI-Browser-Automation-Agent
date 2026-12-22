"""UI end-to-end test: the reference scenario driven through the real web UI (spec 13, AC-1/AC-21, M2).

Starts the demo site, the backend and the built frontend (``vite preview``, which proxies /api),
then uses Playwright to act as the user: create the admin, pick the template, run it, approve the
credential request in the dialog, wait for the result, check the outcome and open the report.

    npm --prefix frontend run build                     # once, after frontend changes
    backend/.venv/Scripts/python -m pytest tests/e2e -m e2e -s          # scripted LLM (CI)
    E2E_REAL_MODEL=1 backend/.venv/Scripts/python -m pytest tests/e2e -m e2e -s   # real Ollama model (M2)

The real-model mode raises LLM_TIMEOUT_SECONDS and max_run_seconds for CPU-only machines and
writes a result summary and screenshots to evaluation/tmp/e2e_<timestamp>/.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e.stack_helpers import ADMIN_PASSWORD, REAL, TERMINAL, make_out_dir, start_stack
from e2e.stack_helpers import run_status as _run_status
from fakes.scripted_llm import reference_script
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def out_dir() -> Path:
    return make_out_dir("reference")


@pytest.fixture(scope="module")
def stack(out_dir: Path) -> Iterator[dict[str, str]]:
    with start_stack(out_dir, reference_script, real=REAL) as urls:
        yield urls


def test_reference_scenario_through_the_ui(stack: dict[str, str], out_dir: Path) -> None:
    front, demo = stack["front"], stack["demo"]
    approvals = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        page.goto(front)

        # First-run setup
        expect(page.get_by_role("heading", name="Create the administrator account")).to_be_visible()
        page.get_by_label("Username").fill("admin")
        page.get_by_label("Display name").fill("E2E Admin")
        page.get_by_label("Password").fill(ADMIN_PASSWORD)
        page.get_by_role("button", name="Create account").click()
        expect(page.get_by_role("heading", name="New task")).to_be_visible()

        if REAL:  # CPU-only machines need a longer run budget than the 900 s default
            r = page.request.put(f"{front}/api/v1/settings", headers={"X-Requested-With": "agentpilot"},
                                 data={"max_run_seconds": int(os.getenv("E2E_MAX_RUN_SECONDS", "3600"))})
            assert r.ok, r.text()

        # New task from the template, with the demo credential set
        expect(page.get_by_label("Start URL (optional)")).to_have_value(demo)
        expect(page.get_by_role("option", name="demo (127.0.0.1:" + demo.rsplit(":", 1)[1] + ")")).to_be_attached()
        page.get_by_role("button", name="Export pending orders").click()
        expect(page.get_by_label("Credential set (optional)")).to_have_value("demo")
        page.screenshot(path=str(out_dir / "01_new_task.png"))
        page.get_by_role("button", name="▶ Run").click()
        page.wait_for_url("**/runs/*")
        run_id = int(page.url.rstrip("/").rsplit("/", 1)[1])

        # Follow the live run; approve requests in the dialog as the user would
        deadline = time.monotonic() + (float(os.getenv("E2E_TIMEOUT_S", "4000")) if REAL else 180)
        shot_at = time.monotonic()
        while time.monotonic() < deadline:
            dialog = page.get_by_role("dialog", name="Approval required")
            if dialog.is_visible():
                approve = dialog.get_by_role("button", name="✓ Approve")
                if approve.is_visible() and approve.is_enabled():
                    if approvals == 0:
                        page.screenshot(path=str(out_dir / "02_approval_dialog.png"))
                    approve.click()
                    approvals += 1
                    expect(dialog).to_be_hidden(timeout=15000)
            if _run_status(page, front, run_id) in TERMINAL:
                break
            if REAL and time.monotonic() - shot_at > 120:
                page.screenshot(path=str(out_dir / "03_live_run.png"))
                shot_at = time.monotonic()
            page.wait_for_timeout(1000)

        run: dict[str, Any] = page.request.get(f"{front}/api/v1/runs/{run_id}").json()
        arts = page.request.get(f"{front}/api/v1/runs/{run_id}/artifacts").json()
        summary = {"mode": "real" if REAL else "scripted", "run_id": run_id, "status": run["status"],
                   "failure_code": run["failure_code"], "failure_message": run["failure_message"],
                   "outcome_summary": run["outcome_summary"], "actions": run["action_count"],
                   "llm_calls": run["llm_call_count"], "retries": run["retry_count"],
                   "replans": run["replan_count"], "approvals_clicked": approvals,
                   "started_at": run["started_at"], "finished_at": run["finished_at"],
                   "files": [a["name"] for a in arts if a["kind"] in ("CSV", "DOWNLOAD")]}
        (out_dir / "result.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        print("E2E result:", json.dumps(summary, indent=1))

        # The run page itself must show the outcome (the chip is an icon followed by the label)
        try:
            expect(page.get_by_test_id("run-status")).to_have_text(re.compile(r"Succeeded$"), timeout=20000)
        finally:
            page.screenshot(path=str(out_dir / "04_finished_run.png"), full_page=True)
        assert run["status"] == "SUCCEEDED", summary
        assert approvals >= 1  # the credential entry needed a human decision (BR-3)
        outcome = page.get_by_role("heading", name="Outcome").locator("..")
        expect(outcome).to_contain_text("7")
        expect(outcome).to_contain_text("2474.28")
        expect(outcome.get_by_role("link", name="⬇ ")).not_to_have_count(0)

        # Report page
        page.get_by_role("link", name="View report").click()
        expect(page.get_by_role("heading", name=f"Report — run #{run_id}")).to_be_visible()
        expect(page.get_by_text("Verified: computed by code, not by the model")).to_be_visible()
        page.screenshot(path=str(out_dir / "05_report.png"), full_page=True)
        browser.close()
