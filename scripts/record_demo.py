"""Record the demo videos and take the screenshots in docs/media (Phase 5, spec section 1: "screenshots, a recorded
demo and setup instructions for showing the project without hosting").

Uses the scripted model, so the agent's choices are fixed and the run takes seconds. Everything else is real:
the demo site, the backend, the policy engine, the browser, the approvals and the built UI. Real-model results are
in docs/evaluation.md.

    npm --prefix frontend run build
    backend/.venv/Scripts/python scripts/record_demo.py [--out docs/media]

Writes:
  desktop-demo.webm   the reference scenario on a laptop: new task, credential approval, live run, outcome, report
  phone-demo.webm     the ship-order task approved and rejected from a 360 px phone
  *.png               screenshots of the same moments
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

from e2e.stack_helpers import ADMIN_PASSWORD, CSRF, TERMINAL, make_out_dir, run_status, start_stack  # noqa: E402
from fakes.scripted_llm import SHIP_ORDER_INSTRUCTION, reference_script, ship_order_script  # noqa: E402
from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402

DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 360, "height": 740}
PAUSE_MS = 1200  # lets a viewer read each screen in the video


def _save_video(page: Page, target: Path) -> None:
    video = page.video
    page.context.close()
    if video is not None:
        shutil.move(video.path(), target)


def desktop(out: Path, work: Path) -> None:
    with start_stack(work / "desktop", reference_script) as urls, sync_playwright() as pw:
        front = urls["front"]
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport=DESKTOP, record_video_dir=str(work / "video"), record_video_size=DESKTOP)
        page = ctx.new_page()
        page.goto(front)
        page.get_by_label("Username").fill("admin")
        page.get_by_label("Display name").fill("Demo Admin")
        page.get_by_label("Password").fill(ADMIN_PASSWORD)
        page.get_by_role("button", name="Create account").click()
        expect(page.get_by_role("heading", name="New task")).to_be_visible()
        page.wait_for_timeout(PAUSE_MS)
        page.get_by_role("button", name="Export pending orders").click()
        page.wait_for_timeout(PAUSE_MS)
        page.screenshot(path=str(out / "desktop-new-task.png"))
        page.get_by_role("button", name="▶ Run").click()
        page.wait_for_url("**/runs/*")
        run_id = int(page.url.rstrip("/").rsplit("/", 1)[1])

        shots = 0
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and run_status(page, front, run_id) not in TERMINAL:
            dialog = page.get_by_role("dialog", name="Approval required")
            approve = dialog.get_by_role("button", name="✓ Approve")
            if dialog.is_visible() and approve.is_visible() and approve.is_enabled():
                page.wait_for_timeout(PAUSE_MS)
                if shots == 0:
                    page.screenshot(path=str(out / "desktop-approval.png"))
                    shots += 1
                approve.click()
                expect(dialog).to_be_hidden(timeout=15000)
            page.wait_for_timeout(500)
        expect(page.get_by_test_id("run-status")).to_contain_text("Succeeded", timeout=20000)
        page.wait_for_timeout(PAUSE_MS)
        page.screenshot(path=str(out / "desktop-run.png"))
        page.get_by_role("heading", name="Outcome").scroll_into_view_if_needed()
        page.wait_for_timeout(PAUSE_MS)
        page.get_by_role("link", name="View report").click()
        expect(page.get_by_role("heading", name=f"Report — run #{run_id}")).to_be_visible()
        page.wait_for_timeout(PAUSE_MS)
        page.screenshot(path=str(out / "desktop-report.png"))
        page.mouse.wheel(0, 900)
        page.wait_for_timeout(PAUSE_MS * 2)
        _save_video(page, out / "desktop-demo.webm")
        browser.close()


def phone(out: Path, work: Path) -> None:
    with start_stack(work / "phone", ship_order_script) as urls, sync_playwright() as pw:
        front, demo = urls["front"], urls["demo"]
        browser = pw.chromium.launch()
        desk = browser.new_context(viewport=DESKTOP).new_page()
        desk.goto(front)
        r = desk.request.post(f"{front}/api/v1/setup/admin", headers=CSRF,
                              data={"username": "admin", "display_name": "Demo Admin", "password": ADMIN_PASSWORD})
        assert r.status == 201, r.text()

        ctx = browser.new_context(viewport=PHONE, device_scale_factor=2, is_mobile=True, has_touch=True,
                                  record_video_dir=str(work / "video"), record_video_size=PHONE)
        page = ctx.new_page()
        page.goto(front)
        page.get_by_label("Username").fill("admin")
        page.get_by_label("Password").fill(ADMIN_PASSWORD)
        page.get_by_role("button", name="Sign in").tap()
        expect(page.get_by_role("heading", name="New task")).to_be_visible()
        r = desk.request.post(f"{front}/api/v1/runs", headers=CSRF, data={
            "instruction": SHIP_ORDER_INSTRUCTION, "start_url": demo, "credential_name": "demo"})
        assert r.status == 201, r.text()
        run_id = int(r.json()["id"])

        decided = 0
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and run_status(page, front, run_id) not in TERMINAL:
            banner = page.get_by_role("status").filter(has_text="waiting")
            try:
                banner.wait_for(timeout=3000)
            except PlaywrightTimeoutError:  # nothing pending yet
                continue
            page.wait_for_timeout(PAUSE_MS)
            if decided == 0:
                page.screenshot(path=str(out / "phone-banner.png"))
            banner.get_by_role("link").tap()
            page.wait_for_url("**/approvals/*")
            approve = page.get_by_role("button", name="✓ Approve")
            expect(approve).to_be_visible()
            approval_id = int(page.url.rstrip("/").rsplit("/", 1)[1])
            ap: dict[str, Any] = page.request.get(f"{front}/api/v1/approvals/{approval_id}").json()
            approve.scroll_into_view_if_needed()
            page.wait_for_timeout(PAUSE_MS)
            if "DIALOG_ACCEPT" in ap["action"]["reasons"]:
                page.screenshot(path=str(out / "phone-reject.png"))
                page.get_by_label("Note (optional)").fill("Do not delete orders")
                page.get_by_role("button", name="✕ Reject").tap()
            else:
                if decided == 0:
                    page.screenshot(path=str(out / "phone-approval.png"))
                approve.tap()
            decided += 1
            page.wait_for_url("**/approvals")
        page.goto(f"{front}/runs/{run_id}")
        expect(page.get_by_test_id("run-status")).to_contain_text("Succeeded", timeout=20000)
        page.get_by_role("tab", name="log").tap()
        page.wait_for_timeout(PAUSE_MS)
        page.screenshot(path=str(out / "phone-run-log.png"))
        page.mouse.wheel(0, 700)
        page.wait_for_timeout(PAUSE_MS * 2)
        _save_video(page, out / "phone-demo.webm")
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "media")
    args = ap.parse_args()
    out: Path = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = make_out_dir("demo")
    for sub in ("desktop", "phone"):
        (work / sub).mkdir()
    desktop(out, work)
    phone(out, work)
    for f in sorted(out.iterdir()):
        print(f"{f.name:24} {f.stat().st_size / 1024:8.0f} KB")


if __name__ == "__main__":
    main()
