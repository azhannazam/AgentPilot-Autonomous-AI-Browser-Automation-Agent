"""Phase 2 API tests: run worker, controls, approvals, SSE, artifacts and reports (spec 7.2, 9.1, 9.10).

These run the real worker inside the app (TestClient keeps its event loop alive), the real demo
site and headless Chromium, with the scripted LLM. Approvals are decided through the API, as a
person in the UI would.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import time
from pathlib import Path
from typing import Any

from fakes.scripted_llm import (
    REFERENCE_INSTRUCTION,
    SIMPLE_INSTRUCTION,
    clarification_plan,
    reference_script,
    simple_script,
)

from app.agent.llm.scripted import ScriptedLLM
from app.config import Settings
from app.db import Database, migrate
from app.models import Run, User
from app.security import hash_password
from app.timeutil import now_iso

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "demo-site"))
from api_helpers import (  # noqa: E402 - after the demo-site path insert, like seed
    ADMIN,
    H,
    HangingLLM,
    create,
    read_sse,
    run_status,
    wait_for,
    wait_terminal,
)
from seed import seed_summary


# ---------------------------------------------------------------------------------------------- reference scenario
def test_reference_scenario_through_api_with_ui_style_approval(make_client, demo, settings) -> None:
    c = make_client(ScriptedLLM(reference_script(demo)))
    run_id = create(c, demo, REFERENCE_INSTRUCTION, credential_name="demo")

    # A person sees the pending approval in the inbox and approves it.
    pending = wait_for(lambda: c.get("/api/v1/approvals?status=PENDING").json()["items"], 60)
    ap = pending[0]
    assert ap["run_id"] == run_id and ap["action"]["reasons"] == ["CREDENTIAL_ENTRY"]
    assert "credential: demo" in ap["action"]["description"]
    assert "demo-password-123" not in json.dumps(ap)
    detail = c.get(f"/api/v1/runs/{run_id}").json()
    assert detail["status"] == "AWAITING_APPROVAL" and detail["pending_approval"]["id"] == ap["id"]
    r = c.post(f"/api/v1/approvals/{ap['id']}/approve", json={"note": "test account"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"
    second = c.post(f"/api/v1/approvals/{ap['id']}/reject", json={}, headers=H)
    assert second.status_code == 409 and second.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"

    final = wait_terminal(c, run_id)
    assert final["status"] == "SUCCEEDED", final
    truth = seed_summary()

    arts = c.get(f"/api/v1/runs/{run_id}/artifacts").json()
    kinds = {a["kind"] for a in arts}
    assert {"CSV", "SCREENSHOT", "REPORT_JSON", "REPORT_MD", "REPORT_HTML"} <= kinds
    csv_art = next(a for a in arts if a["kind"] == "CSV")
    dl = c.get(csv_art["download_url"])
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(dl.content.decode("utf-8-sig"))))
    assert sorted(r["Order ID"] for r in rows) == sorted(truth["pending_ids"])

    shot = c.get(f"/api/v1/runs/{run_id}/screenshot/latest")
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/png"

    rep = c.get(f"/api/v1/runs/{run_id}/report?format=json").json()
    assert rep["run"]["status"] == "SUCCEEDED" and rep["computed_facts"]["rows"] == truth["pending_count"]
    assert [a["status"] for a in rep["approvals"]] == ["APPROVED"] and rep["approvals"][0]["decided_by"] == "admin"
    assert any(f["kind"] == "CSV" and f["rows"] == truth["pending_count"] for f in rep["artifacts"])
    md = c.get(f"/api/v1/runs/{run_id}/report?format=md")
    assert md.status_code == 200 and "# AgentPilot execution report" in md.text and "SUCCEEDED" in md.text
    assert "Type the stored password (credential: demo)" in md.text
    html = c.get(f"/api/v1/runs/{run_id}/report?format=html")
    assert html.status_code == 200 and "sandbox" in html.headers["content-security-policy"]
    for body in (json.dumps(rep), md.text, html.text):
        assert "demo-password-123" not in body

    # SSE replay of the finished run: ordered, gap-free, ends with report.ready
    events = read_sse(c, run_id)
    ids = [e["id"] for e in events]
    assert ids == list(range(1, len(ids) + 1))
    types = [e["event"] for e in events]
    assert types[-1] == "report.ready"
    for t in ("plan.created", "approval.requested", "approval.decided", "action.result", "artifact.created"):
        assert t in types
    assert {"status": "SUCCEEDED"}.items() <= next(e["data"] for e in events if e["event"] == "run.status"
                                                    and e["data"]["status"] == "SUCCEEDED").items()
    # Last-Event-ID resumes after the given id
    tail = read_sse(c, run_id, headers={"Last-Event-ID": str(ids[-3])})
    assert [e["id"] for e in tail] == ids[-2:]


def test_live_sse_stream_while_running(make_client, demo) -> None:
    c = make_client(ScriptedLLM(simple_script(demo)))
    run_id = create(c, demo, SIMPLE_INSTRUCTION)
    events = read_sse(c, run_id)  # opened immediately; stream follows the run live until report.ready
    ids = [e["id"] for e in events]
    assert ids == list(range(1, len(ids) + 1))
    statuses = [e["data"]["status"] for e in events if e["event"] == "run.status"]
    assert statuses[-1] == "SUCCEEDED" and "RUNNING" in statuses
    assert events[-1]["event"] == "report.ready"
    assert sum(1 for e in events if e["event"] == "step.finished") == 3


# ---------------------------------------------------------------------------------------------- queue and controls
def test_runs_execute_one_at_a_time_in_order(make_client, demo) -> None:
    script = simple_script(demo)
    both = {"plans": script["plans"] * 2, "actions": script["actions"] * 2}
    c = make_client(ScriptedLLM(both), start_worker=False)
    a = create(c, demo, SIMPLE_INSTRUCTION)
    b = create(c, demo, SIMPLE_INSTRUCTION)
    assert c.get(f"/api/v1/runs/{b}").json()["queue_position"] == 1
    c.portal.call(c.app.state.ap.run_manager.start)  # type: ignore[union-attr]
    fa, fb = wait_terminal(c, a), wait_terminal(c, b)
    assert fa["status"] == fb["status"] == "SUCCEEDED"
    assert fa["finished_at"] <= fb["started_at"]


def test_cancel_queued_run(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    run_id = create(c, demo, "Do something")
    r = c.post(f"/api/v1/runs/{run_id}/cancel", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    final = c.get(f"/api/v1/runs/{run_id}").json()
    assert final["status"] == "CANCELLED" and final["finished_at"]
    assert c.get(f"/api/v1/runs/{run_id}/report?format=json").json()["run"]["status"] == "CANCELLED"
    again = c.post(f"/api/v1/runs/{run_id}/cancel", headers=H)
    assert again.status_code == 409 and again.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


def test_cancel_while_waiting_for_approval(make_client, demo) -> None:
    c = make_client(ScriptedLLM(reference_script(demo)))
    run_id = create(c, demo, REFERENCE_INSTRUCTION, credential_name="demo")
    ap = wait_for(lambda: c.get("/api/v1/approvals?status=PENDING").json()["items"], 60)[0]
    assert c.post(f"/api/v1/runs/{run_id}/cancel", headers=H).json()["status"] == "CANCELLING"
    final = wait_terminal(c, run_id, 20)
    assert final["status"] == "CANCELLED"
    assert c.get(f"/api/v1/approvals/{ap['id']}").json()["status"] == "EXPIRED"
    late = c.post(f"/api/v1/approvals/{ap['id']}/approve", json={}, headers=H)
    assert late.status_code == 409
    # BR-3: the action that was waiting on the PENDING approval never ran.
    acts = c.get(f"/api/v1/runs/{run_id}/actions").json()
    acts = acts["items"] if isinstance(acts, dict) else acts
    gated = next(a for a in acts if a["id"] == ap["action_id"])
    assert (gated["status"], gated["error_type"], gated["url_after"], gated["duration_ms"]) == \
        ("FAILED", "RUN_ENDED", None, None)


def test_force_cancel_when_loop_is_blocked_in_llm_call(make_client, demo) -> None:
    c = make_client(HangingLLM({}))
    c.app.state.ap.run_manager.force_cancel_after = 0.3  # type: ignore[attr-defined]
    run_id = create(c, demo, "Anything")
    wait_for(lambda: run_status(c, run_id) == "PLANNING", 10)
    started = time.monotonic()
    assert c.post(f"/api/v1/runs/{run_id}/cancel", headers=H).json()["status"] == "CANCELLING"
    final = wait_terminal(c, run_id, 15)
    assert final["status"] == "CANCELLED"
    assert time.monotonic() - started < 10


def test_pause_and_resume(make_client, demo) -> None:
    c = make_client(ScriptedLLM(reference_script(demo)))
    run_id = create(c, demo, REFERENCE_INSTRUCTION, credential_name="demo")
    ap = wait_for(lambda: c.get("/api/v1/approvals?status=PENDING").json()["items"], 60)[0]
    assert c.post(f"/api/v1/runs/{run_id}/pause", headers=H).json()["status"] == "PAUSING"
    c.post(f"/api/v1/approvals/{ap['id']}/approve", json={}, headers=H)
    wait_for(lambda: run_status(c, run_id) == "PAUSED", 30)
    time.sleep(0.5)
    assert run_status(c, run_id) == "PAUSED"  # stays paused: nothing executes between actions
    assert c.post(f"/api/v1/runs/{run_id}/resume", headers=H).json()["status"] == "RUNNING"
    assert wait_terminal(c, run_id)["status"] == "SUCCEEDED"
    bad = c.post(f"/api/v1/runs/{run_id}/resume", headers=H)
    assert bad.status_code == 409


def test_plan_review_approve_and_edit(make_client, demo) -> None:
    script = simple_script(demo)
    c = make_client(ScriptedLLM({"plans": script["plans"], "actions": script["actions"][:2]}))
    run_id = create(c, demo, SIMPLE_INSTRUCTION, review_plan=True)
    wait_for(lambda: run_status(c, run_id) == "AWAITING_PLAN_APPROVAL", 30)
    edited = {"steps": [{"description": "Open /login", "success_criteria": "URL contains /login"}]}
    assert c.put(f"/api/v1/runs/{run_id}/plan", json=edited, headers=H).status_code == 200
    # the first decision wins, even before the agent loop wakes up (QA finding, Phase 2)
    assert c.put(f"/api/v1/runs/{run_id}/plan", json=edited, headers=H).status_code == 409
    assert c.post(f"/api/v1/runs/{run_id}/plan/reject", headers=H).status_code == 409
    final = wait_terminal(c, run_id)
    assert final["status"] == "SUCCEEDED", final
    plans = c.get(f"/api/v1/runs/{run_id}/plan").json()
    assert [p["reason"] for p in plans] == ["INITIAL", "USER_EDIT"]
    assert all(st["status"] == "SUPERSEDED" for st in plans[0]["steps"])
    assert [st["status"] for st in plans[1]["steps"]] == ["SUCCEEDED"]


def test_plan_review_reject(make_client, demo) -> None:
    c = make_client(ScriptedLLM(simple_script(demo)))
    run_id = create(c, demo, SIMPLE_INSTRUCTION, review_plan=True)
    wait_for(lambda: run_status(c, run_id) == "AWAITING_PLAN_APPROVAL", 30)
    assert c.post(f"/api/v1/runs/{run_id}/plan/reject", headers=H).status_code == 200
    final = wait_terminal(c, run_id)
    assert final["status"] == "FAILED" and final["failure_code"] == "PLAN_REJECTED"


def test_clarification_answer_requeues_run(make_client, demo) -> None:
    script = simple_script(demo)
    c = make_client(ScriptedLLM({"plans": [clarification_plan(), *script["plans"]], "actions": script["actions"]}))
    run_id = create(c, demo, SIMPLE_INSTRUCTION)
    wait_for(lambda: run_status(c, run_id) == "NEEDS_CLARIFICATION", 30)
    assert c.get(f"/api/v1/runs/{run_id}").json()["question"] == "Which status should be exported?"
    r = c.post(f"/api/v1/runs/{run_id}/clarification", json={"answer": "Pending"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "QUEUED"
    final = wait_terminal(c, run_id)
    assert final["status"] == "SUCCEEDED"
    assert "A: Pending" in final["instruction"]


def test_rerun_creates_child_run(make_client, demo) -> None:
    script = simple_script(demo)
    c = make_client(ScriptedLLM({"plans": script["plans"] * 2, "actions": script["actions"] * 2}))
    first = create(c, demo, SIMPLE_INSTRUCTION)
    wait_terminal(c, first)
    r = c.post(f"/api/v1/runs/{first}/rerun", headers=H)
    assert r.status_code == 201
    child = r.json()["id"]
    final = wait_terminal(c, child)
    assert final["status"] == "SUCCEEDED" and final["parent_run_id"] == first


def test_delete_finished_run_removes_files(make_client, demo, settings) -> None:
    c = make_client(ScriptedLLM(simple_script(demo)))
    run_id = create(c, demo, SIMPLE_INSTRUCTION)
    wait_terminal(c, run_id)
    folder = settings.resolved_data_dir / "runs" / str(run_id)
    assert folder.is_dir()
    assert c.delete(f"/api/v1/runs/{run_id}", headers=H).status_code == 204
    assert c.get(f"/api/v1/runs/{run_id}").status_code == 404
    assert not folder.exists()


# ---------------------------------------------------------------------------------------------- roles, recovery
def test_viewer_cannot_control_runs_or_decide(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    run_id = create(c, demo, "Viewer test")
    assert c.post("/api/v1/users", json={"username": "viewer", "display_name": "V", "password": "viewer-password",
                                         "role": "viewer"}, headers=H).status_code == 201
    c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-password"},
                  headers=H).status_code == 200
    assert c.get(f"/api/v1/runs/{run_id}").status_code == 200
    for path in ("cancel", "pause", "resume", "rerun"):
        r = c.post(f"/api/v1/runs/{run_id}/{path}", headers=H)
        assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN", path
    assert c.post("/api/v1/approvals/1/approve", json={}, headers=H).status_code == 403
    assert c.get("/api/v1/credentials").status_code == 403


def test_orphaned_runs_fail_on_startup(settings: Settings, make_client, demo) -> None:
    migrate(settings.database_url)
    db = Database(settings.database_url)

    def _seed(s: Any) -> int:
        u = User(username="admin", display_name="Admin", password_hash=hash_password(ADMIN["password"]),
                 role="admin", created_at=now_iso())
        s.add(u)
        s.flush()
        r = Run(instruction="left running", status="RUNNING", model_name="m", prompt_version="p",
                limits_json=json.dumps({"max_actions_per_run": 40, "max_llm_calls_per_run": 100,
                                        "max_replans_per_run": 3}),
                created_by=u.id, created_at=now_iso(), started_at=now_iso())
        q = Run(instruction="still queued", status="QUEUED", model_name="m", prompt_version="p",
                limits_json="{}", created_by=u.id, created_at=now_iso())
        s.add_all([r, q])
        s.flush()
        return r.id

    orphan = db.run(_seed)
    db.dispose()
    c = make_client(ScriptedLLM({}), start_worker=False)
    c.portal.call(c.app.state.ap.run_manager.fail_orphaned_runs)  # type: ignore[union-attr]
    final = c.get(f"/api/v1/runs/{orphan}").json()
    assert final["status"] == "FAILED" and final["failure_code"] == "SERVER_RESTARTED"
    assert c.get(f"/api/v1/runs/{orphan}/report?format=json").json()["failure"]["code"] == "SERVER_RESTARTED"
    queued = c.get("/api/v1/runs?status=QUEUED").json()["items"]
    assert [r["instruction"] for r in queued] == ["still queued"]


def test_report_html_escapes_page_and_instruction_text(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    run_id = create(c, demo, "<script>alert(1)</script> export orders")
    c.post(f"/api/v1/runs/{run_id}/cancel", headers=H)
    r = c.get(f"/api/v1/runs/{run_id}/report?format=html")
    html = r.text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    csp = r.headers["content-security-policy"]
    assert "sandbox" in csp and "default-src 'none'" in csp


def test_credentials_listing_never_exposes_secrets(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    creds = c.get("/api/v1/credentials").json()
    assert [x["name"] for x in creds] == ["demo"]
    blob = json.dumps(creds)
    assert "demo-password-123" not in blob and "demo@example.test" not in blob


def test_settings_admin_get_put_with_validation(make_client, demo) -> None:
    c = make_client(ScriptedLLM({}), start_worker=False)
    values = c.get("/api/v1/settings").json()
    assert values["max_run_seconds"] == 900 and values["auto_complete_steps"] is True
    r = c.put("/api/v1/settings", json={"max_run_seconds": 2700, "sensitive_rules": {"DOWNLOAD": False}},
              headers=H)
    assert r.status_code == 200
    assert r.json()["max_run_seconds"] == 2700
    assert r.json()["sensitive_rules"]["DOWNLOAD"] is False and r.json()["sensitive_rules"]["FORM_SUBMIT"] is True
    # a run created afterwards snapshots the new limit
    run_id = create(c, demo, "limit snapshot")
    assert c.get(f"/api/v1/runs/{run_id}").json()["limits"]["max_run_seconds"] == 2700
    for bad in ({"max_run_seconds": "lots"}, {"max_run_seconds": 5}, {"auto_complete_steps": 1},
                {"nope": 1}, {"sensitive_rules": {"UNKNOWN": True}}):
        resp = c.put("/api/v1/settings", json=bad, headers=H)
        assert resp.status_code == 400 and resp.json()["error"]["code"] == "VALIDATION_ERROR", bad
