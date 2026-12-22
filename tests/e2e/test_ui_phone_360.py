"""Phone UI pass at the smallest supported width (Phase 5, spec NFR-12 and 8.1/8.4).

NFR-12: "Responsive from 360 px. Approval requests are prominent and actionable with one tap on a phone."
A desktop context starts the scripted ship-order run; a phone context 360 px wide (touch) then:

- visits every page of the app and checks that none scrolls sideways, with a long URL in the instruction and a long display name;
- reaches each approval from the persistent banner and decides it with one tap on a button that is at least
  44 px high and wide and is not covered by the bottom tab bar;
- uses the run page's Plan, Log and Browser tabs.

Screenshots go to the test's output folder (``evaluation/tmp/e2e_phone360_*``). Always uses the scripted model.

    npm --prefix frontend run build
    backend/.venv/Scripts/python -m pytest tests/e2e/test_ui_phone_360.py -m e2e -s
"""

from __future__ import annotations

import csv
import io
import re
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from e2e.stack_helpers import ADMIN_PASSWORD, CSRF, TERMINAL, make_out_dir, run_status, start_stack
from fakes.scripted_llm import SHIP_ORDER_INSTRUCTION, ship_order_script
from playwright.sync_api import Locator, Page, expect, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

pytestmark = pytest.mark.e2e

PHONE_360 = {"viewport": {"width": 360, "height": 740}, "device_scale_factor": 2, "is_mobile": True,
             "has_touch": True}


# A long unbroken URL in the instruction once widened the run page, the approval dialog and the report (QA18).
LONG_INSTRUCTION = (f"{SHIP_ORDER_INSTRUCTION}. Reference: https://shop.example.com/account/orders/ORD-1027/details"
                    "?utm_source=newsletter&utm_campaign=december_2026_sale&ref=abc123def456 thanks")


# A display name without spaces once widened every page and blocked the Approve tap (QA18).
LONG_NAME = "maximiliana.featherstonehaugh@operations.example.com"


@pytest.fixture(scope="module")
def out_dir() -> Path:
    return make_out_dir("phone360")


@pytest.fixture(scope="module")
def stack(out_dir: Path) -> Iterator[dict[str, str]]:
    with start_stack(out_dir, ship_order_script) as urls:
        yield urls


def _fits(page: Page, where: str) -> None:
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0, f"{where} scrolls sideways by {overflow}px at 360 px"


def _one_tap_target(page: Page, button: Locator) -> None:
    """Large enough for a thumb and really on top at its centre (not under the fixed bottom bar)."""
    button.scroll_into_view_if_needed()
    box = button.bounding_box()
    assert box is not None and box["height"] >= 44 and box["width"] >= 44, box
    covered = page.evaluate(
        "([x, y, el]) => { const hit = document.elementFromPoint(x, y);"
        " return hit && el.contains(hit) ? '' : (hit ? hit.outerHTML.slice(0, 120) : 'nothing'); }",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, button.element_handle()])
    assert not covered, f"the button is covered at its centre by {covered}"


def _shot(page: Page, out_dir: Path, name: str) -> None:
    page.screenshot(path=str(out_dir / f"360_{name}.png"), full_page=True)


def test_every_page_fits_360_px_and_approvals_take_one_tap(stack: dict[str, str], out_dir: Path) -> None:
    front, demo = stack["front"], stack["demo"]
    decisions: list[tuple[list[str], str]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        desk = browser.new_context(viewport={"width": 1366, "height": 900}).new_page()
        desk.goto(front)
        r = desk.request.post(f"{front}/api/v1/setup/admin", headers=CSRF,
                              data={"username": "admin", "display_name": LONG_NAME, "password": ADMIN_PASSWORD})
        assert r.status == 201, r.text()

        phone = browser.new_context(**PHONE_360).new_page()
        phone.goto(front)
        expect(phone.get_by_role("heading", name="Sign in to AgentPilot")).to_be_visible()
        _fits(phone, "the sign-in page")
        phone.get_by_label("Username").fill("admin")
        phone.get_by_label("Password").fill(ADMIN_PASSWORD)
        phone.get_by_role("button", name="Sign in").tap()
        expect(phone.get_by_role("heading", name="New task")).to_be_visible()
        _fits(phone, "the New task page")
        role = phone.locator("header").get_by_text("(admin)")  # a long name is cut, the role stays in view (QA18)
        expect(role).to_be_visible()
        role_box = role.bounding_box()
        assert role_box is not None and role_box["x"] + role_box["width"] <= 360, role_box
        _shot(phone, out_dir, "01_new_task")

        r = desk.request.post(f"{front}/api/v1/runs", headers=CSRF, data={
            "instruction": LONG_INSTRUCTION, "start_url": demo, "credential_name": "demo"})
        assert r.status == 201, r.text()
        run_id = int(r.json()["id"])

        tabs = phone.locator("nav[aria-label=Main]:visible")
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and run_status(phone, front, run_id) not in TERMINAL:
            phone.goto(f"{front}/runs/{run_id}")
            expect(phone.get_by_role("heading", name=f"Run #{run_id}")).to_be_visible()
            dialog = phone.get_by_role("dialog", name="Approval required")
            try:
                dialog.wait_for(timeout=5000)
            except PlaywrightTimeoutError:  # no approval pending yet
                continue
            approve = dialog.get_by_role("button", name="✓ Approve")
            expect(approve).to_be_visible()
            _fits(phone, "the run page with the approval dialog")
            pending = phone.request.get(f"{front}/api/v1/approvals", params={"status": "PENDING"}).json()["items"]
            if not pending:
                continue
            reasons = pending[0]["action"]["reasons"]
            # Odd decisions are taken in the run page's dialog, even ones from the banner on the approval page.
            if len(decisions) % 2 == 0:
                if not decisions:
                    _shot(phone, out_dir, "02_run_dialog")
                scope: Page | Locator = dialog
            else:
                dialog.get_by_role("button", name="Decide later").tap()
                expect(dialog).to_be_hidden()
                banner = phone.get_by_role("status").filter(has_text="waiting")
                expect(banner).to_be_visible()
                _fits(phone, "the run page with the approval banner")
                banner.get_by_role("link").tap()
                phone.wait_for_url("**/approvals/*")
                expect(phone.get_by_role("button", name="✓ Approve")).to_be_visible()
                _fits(phone, "the approval page")
                if len(decisions) == 1:
                    _shot(phone, out_dir, "03_approval_page")
                scope = phone
            approve = scope.get_by_role("button", name="✓ Approve")
            reject = scope.get_by_role("button", name="✕ Reject")
            for button in (approve, reject):
                _one_tap_target(phone, button)
            if "DIALOG_ACCEPT" in reasons:
                reject.tap()
                decisions.append((reasons, "REJECTED"))
            else:
                approve.tap()
                decisions.append((reasons, "APPROVED"))
            expect(approve).to_be_hidden(timeout=10000)

        status = run_status(phone, front, run_id)
        phone.goto(f"{front}/runs/{run_id}")
        expect(phone.get_by_test_id("run-status")).to_contain_text("Succeeded", timeout=20000)
        for name in ("plan", "log", "browser"):
            phone.get_by_role("tab", name=name).tap()
            expect(phone.get_by_role("tab", name=name)).to_have_attribute("aria-selected", "true")
            _fits(phone, f"the finished run page ({name} tab)")
            _shot(phone, out_dir, f"04_run_{name}")

        phone.goto(f"{front}/runs/{run_id}/report")
        expect(phone.get_by_role("heading", name=f"Report — run #{run_id}")).to_be_visible()
        expect(phone.get_by_text("SUCCEEDED").first).to_be_visible(timeout=20000)
        _fits(phone, "the report page")
        _shot(phone, out_dir, "05_report")

        for tab, heading in (("Runs", "Runs"), ("Approvals", "Approvals"), ("More", "More")):
            tabs.get_by_role("link", name=tab).tap()
            expect(phone.get_by_role("heading", name=heading, level=1)).to_be_visible()
            _fits(phone, f"the {heading} page")
        _shot(phone, out_dir, "06_more")
        for link, heading in (("Evaluation", "Evaluation"), ("Audit log", "Audit log"), ("Settings", "Settings")):
            tabs.get_by_role("link", name="More").tap()
            phone.locator("main").get_by_role("link", name=link).tap()
            expect(phone.get_by_role("heading", name=heading, level=1)).to_be_visible()
            phone.wait_for_load_state("networkidle")
            # check the loaded page, not its "Loading…" placeholders
            expect(phone.locator("main").get_by_text(re.compile(r"^Loading"))).to_have_count(0, timeout=15000)
            if heading == "Settings":
                expect(phone.get_by_role("button", name="Save settings")).to_be_visible()
            _fits(phone, f"the {heading} page")
            _shot(phone, out_dir, f"07_{link.split()[0].lower()}")
        browser.close()

    print("phone decisions:", decisions)
    assert status == "SUCCEEDED"
    assert [(r[0], d) for r, d in decisions] == [
        ("CREDENTIAL_ENTRY", "APPROVED"), ("DESTRUCTIVE_KEYWORD", "APPROVED"), ("DIALOG_ACCEPT", "REJECTED"),
        ("FORM_SUBMIT", "APPROVED")]
    with httpx.Client(base_url=demo, follow_redirects=True) as c:  # ground truth: shipped, not deleted
        c.post("/login", data={"email": "demo@example.test", "password": "demo-password-123", "next": "/"})
        body = c.get("/orders/export.csv", params={"status": "All"}).content.decode("utf-8-sig")
    rows = {r["Order ID"]: r["Status"] for r in csv.DictReader(io.StringIO(body))}
    assert rows.get("ORD-1027") == "Shipped", rows.get("ORD-1027", "MISSING")
