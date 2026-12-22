"""Phone approval E2E (AC-11, spec 8.1/8.4): a run started on a desktop is approved and rejected from a phone.

A desktop browser context creates the run; a second context with a phone viewport (390x844, touch) signs in,
uses the bottom tab bar to reach Approvals, and decides each request: it approves the credential entry, the
'Delete order' click and 'Mark as shipped', and rejects the confirm dialog that would delete the order. The run
must succeed with ORD-1027 shipped, not deleted. Always uses the scripted model (the phone UI is under test).

    npm --prefix frontend run build
    backend/.venv/Scripts/python -m pytest tests/e2e/test_ui_phone.py -m e2e -s
"""

from __future__ import annotations

import csv
import io
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from e2e.stack_helpers import ADMIN_PASSWORD, CSRF, TERMINAL, make_out_dir, run_status, start_stack
from fakes.scripted_llm import SHIP_ORDER_INSTRUCTION, ship_order_script
from playwright.sync_api import Page, expect, sync_playwright

pytestmark = pytest.mark.e2e

PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}


@pytest.fixture(scope="module")
def out_dir() -> Path:
    return make_out_dir("phone")


@pytest.fixture(scope="module")
def stack(out_dir: Path) -> Iterator[dict[str, str]]:
    with start_stack(out_dir, ship_order_script) as urls:
        yield urls


def _no_horizontal_scroll(page: Page) -> None:
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0, f"page scrolls sideways by {overflow}px on a phone"


def _order_status(demo: str, order: str) -> str:
    """Ground truth from the demo site, with a separate session."""
    with httpx.Client(base_url=demo, follow_redirects=True) as c:
        c.post("/login", data={"email": "demo@example.test", "password": "demo-password-123", "next": "/"})
        body = c.get("/orders/export.csv", params={"status": "All"}).content.decode("utf-8-sig")
    return next((r["Status"] for r in csv.DictReader(io.StringIO(body)) if r["Order ID"] == order), "MISSING")


def test_approve_and_reject_from_a_phone(stack: dict[str, str], out_dir: Path) -> None:
    front, demo = stack["front"], stack["demo"]
    decisions: list[tuple[list[str], str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        desk = browser.new_context(viewport={"width": 1366, "height": 900}).new_page()
        desk.goto(front)
        r = desk.request.post(f"{front}/api/v1/setup/admin", headers=CSRF,
                              data={"username": "admin", "display_name": "Phone Admin", "password": ADMIN_PASSWORD})
        assert r.status == 201, r.text()
        r = desk.request.post(f"{front}/api/v1/runs", headers=CSRF, data={
            "instruction": SHIP_ORDER_INSTRUCTION, "start_url": demo, "credential_name": "demo"})
        assert r.status == 201, r.text()
        run_id = int(r.json()["id"])

        phone = browser.new_context(**PHONE).new_page()
        phone.goto(front)
        expect(phone.get_by_role("heading", name="Sign in to AgentPilot")).to_be_visible()
        phone.get_by_label("Username").fill("admin")
        phone.get_by_label("Password").fill(ADMIN_PASSWORD)
        phone.get_by_role("button", name="Sign in").tap()
        expect(phone.get_by_role("heading", name="New task")).to_be_visible()
        tabs = phone.locator("nav[aria-label=Main]:visible")
        for name in ("New task", "Runs", "Approvals", "More"):
            expect(tabs.get_by_role("link", name=name)).to_be_visible()
        _no_horizontal_scroll(phone)

        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and run_status(phone, front, run_id) not in TERMINAL:
            tabs.get_by_role("link", name="Approvals").tap()
            expect(phone.get_by_role("heading", name="Approvals")).to_be_visible()
            pending = phone.locator("main a[href^='/approvals/']")
            if pending.count() == 0:
                phone.wait_for_timeout(1000)
                continue
            href = pending.first.get_attribute("href") or ""
            approval_id = int(href.rsplit("/", 1)[1])
            ap = phone.request.get(f"{front}/api/v1/approvals/{approval_id}").json()
            if ap["status"] != "PENDING":
                phone.wait_for_timeout(500)
                continue
            pending.first.tap()
            approve = phone.get_by_role("button", name="✓ Approve")
            reject = phone.get_by_role("button", name="✕ Reject")
            expect(approve).to_be_visible()
            for button in (approve, reject):  # large touch targets (spec 8.4)
                box = button.bounding_box()
                assert box is not None and box["height"] >= 44 and box["width"] >= 44, box
            _no_horizontal_scroll(phone)
            reasons = ap["action"]["reasons"]
            if not decisions:
                phone.screenshot(path=str(out_dir / "01_phone_approval.png"), full_page=True)
            if "DIALOG_ACCEPT" in reasons:
                phone.get_by_label("Note (optional)").fill("Do not delete orders")
                phone.screenshot(path=str(out_dir / "02_phone_reject.png"), full_page=True)
                reject.tap()
                decisions.append((reasons, "REJECTED"))
            else:
                approve.tap()
                decisions.append((reasons, "APPROVED"))
            phone.wait_for_url("**/approvals")

        status = run_status(phone, front, run_id)
        phone.goto(f"{front}/runs/{run_id}")
        expect(phone.get_by_test_id("run-status")).to_contain_text("Succeeded", timeout=20000)
        _no_horizontal_scroll(phone)
        phone.screenshot(path=str(out_dir / "03_phone_run.png"), full_page=True)

        # the More tab leads to Settings for an admin
        phone.locator("nav[aria-label=Main]:visible").get_by_role("link", name="More").tap()
        phone.get_by_role("link", name="Settings").tap()
        expect(phone.get_by_role("heading", name="Settings", level=1)).to_be_visible()
        host = demo.removeprefix("http://")
        expect(phone.get_by_role("region", name="Allowed domains").get_by_text(host, exact=True)).to_be_visible()
        expect(phone.get_by_role("region", name="Credentials").get_by_text("demo", exact=True)).to_be_visible()
        expect(phone.get_by_role("button", name="Save settings")).to_be_attached()
        expect(phone.get_by_label("Role of admin")).to_be_disabled()
        _no_horizontal_scroll(phone)
        phone.screenshot(path=str(out_dir / "04_phone_settings.png"), full_page=True)
        browser.close()

    print("phone decisions:", decisions)
    assert status == "SUCCEEDED"
    assert [(r[0], d) for r, d in decisions] == [
        ("CREDENTIAL_ENTRY", "APPROVED"), ("DESTRUCTIVE_KEYWORD", "APPROVED"), ("DIALOG_ACCEPT", "REJECTED"),
        ("FORM_SUBMIT", "APPROVED")]
    assert _order_status(demo, "ORD-1027") == "Shipped"
