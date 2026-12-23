# AgentPilot — Implementation Plan and Progress

Legend: `[x]` done and tested · `[~]` in progress or partial · `[ ]` not started.
Last updated: 2026-12-22 (Phase 4 in progress, see [HANDOFF.md](HANDOFF.md)).

## Current position

- **Phase:** 4 (evaluation and engineering quality) is **in progress**. Phases 1–3 are complete. Nothing has been released or tagged. The code is on the user's GitHub repository, public since 2026-12-24.
- **Milestones:** M1 and M2 met. M3 met by automated tests with the scripted model; the first real-model chaos run (2026-12-22) passed 36 of 48 with 0 safety violations and 2 false successes (`evaluation.md`).
- **Milestone M4** ("CI green; first real evaluation results stored and displayed"): **met on 2026-12-22**.
  - CI on GitHub, first run after the push (2026-12-22, run 50965595376): all five jobs passed (backend, frontend, docker, secret scan, UI end-to-end). GitHub warned that the actions used target Node.js 20, which is deprecated.
  - The first complete real-model evaluation is stored and shown on the Evaluation page (2026-12-21, 6 of 12 passed). A second one after four improvements passed 13 of 36, a third after the fixes D49–D52 22 of 36, a fourth after D53–D54 19 of 36 and a fifth after D55 31 of 36 (all 2026-12-22).
- **Where development stopped:** Phase 4 QA passed at its sixth check, its follow-up fixes are in, and all local suites pass. The three agent problems from the partial evaluation are fixed (D38–D44). The seventh, eighth and ninth QA checks (2026-12-21) failed the first three versions of those fixes; their findings are fixed with regression tests. The tenth check and its re-check passed; a few small fixes after the re-check are covered by tests only. The full evaluation has run: 6 of 12 passed. Four improvements followed (D45–D48). Their QA failed three times and passed at the fourth check. The second evaluation passed 13 of 36 runs, with a regression from the improvements and a graphics card failure during the suite.
- **Latest (2026-12-22):** the causes of the third and fourth evaluations are fixed (D53–D55, item 4.13d), each round passed independent QA at its second try, and the fifth evaluation passed **31 of 36** with 0 safety violations and no false success.
- **Chaos suite (2026-12-22):** the chaos modes with the real model: 36 of 48 passed, 0 safety violations. **Two T02 runs reported a wrong count as success**: the D53 count rule refuses a count from one page, but accepts the same count once all rows were read, without checking it against them. The 7B judge also refused correct answers (T02, T04, T06). Not fixed yet.
- **After D56 (2026-12-22):** QA15 passed at round 13. Sixth suite 25 of 36 with no false success; second chaos suite 33 of 48 with **8 false successes** from the older export and summary checks (item 4.13e).
- **After D57 (2026-12-23):** export and summary checks look at the rows (item 4.13f); QA16 left findings outside the demo data as documented limits by the user's decision.
- **After the D57 evaluations (2026-12-22):** seventh suite 30 of 36; third chaos suite 36 of 48 with 1 false success (was 8).
- **After D58 (2026-12-23):** QA17 passed at round 1 (item 4.13g).
- **After the D58 evaluations (2026-12-23):** eighth suite 30 of 36 with no false success; fourth chaos suite 43 of 48 with 1 false success (T02 run 21, a new cause, not fixed).
- **Phase 5 (2026-12-23):** phone access on a trusted LAN, the 360 px phone pass, final docs, screenshots and demo videos are done (items 5.1–5.4, D59). QA18 passed at round 3.
- **After D60 (2026-12-23):** QA19 passed at round 1 (item 4.13h). Ninth suite **35 of 36**; fifth chaos suite **37 of 48** (was 43); no false success and 0 safety violations in both.
- **Pushed (2026-12-23):** up to 6da64de to the user's GitHub, at their request.
- **After D61 (2026-12-23):** QA20 passed at round 1 (item 4.13i). Tenth suite **26 of 36**; sixth chaos suite **46 of 48**; no false success and 0 safety violations in both.
- **Pushed (2026-12-23):** up to f74c50c, at the user's request.
- **Real phone (2026-12-24):** the user ran a task from their own phone on their home Wi-Fi and approved it there; right answer (15).
- **Public (2026-12-24):** the user made the GitHub repository public after a scan of the full history.
- **Future improvements (the user's decision, 2026-12-24):** the customer-total task T04 and steadier suite results; see the README.
- **Next action:** the user's choice.

## Phase 1 — Foundation (milestone M1)

- [x] Repository structure, `.gitignore`, `.env.example`, LICENSE, Makefile, CI workflow (lint, types, tests, gitleaks)
- [x] Backend initialisation:
  - FastAPI app factory and lifespan
  - JSON logging with run context
  - Error envelope
  - Request id, CSRF and security-header middleware
- [x] Config and env management with pydantic-settings, spec § 15.2 variables, repo-relative data dir
- [x] SQLite with WAL, foreign keys and busy_timeout, plus busy-retry wrapper
- [x] Alembic migration `0001`: all 15 spec tables, indexes and audit-log triggers
- [x] Hash-chained append-only audit log, with `verify_chain`
- [x] Fernet credential vault, with key file created at 0600
- [x] Central redaction of registered secrets
- [x] Auth foundation:
  - First-run admin setup
  - argon2id passwords
  - Signed sliding session cookie
  - Login rate limit
  - Roles
  - User CRUD (admin)
- [x] Settings service (spec § 6.4 defaults plus documented extras), and bootstrap of allowed domains and the `demo` credential
- [x] Demo site:
  - Login and test account
  - Dashboard
  - Orders, with a status filter and pagination
  - CSV export
  - Order detail with ship and delete (POST, plus JS confirm)
  - Customers with search
  - Chaos modes (slow, modal, rename, flaky, session)
  - Fixtures (injection, 200-element page, dialog and popup, empty download)
  - `/__reset`
- [x] Deterministic seed (`SEED=20260302`) with ground truth: 7 pending orders totalling 2474.28
- [x] Playwright browser sessions:
  - One isolated context per run, with no permissions granted
  - Route-level allow-list that also covers popups and redirects
  - Dialog holding
  - Popup handling
- [x] Observer:
  - Accessibility snapshot with stable `e<N>` ids
  - Password value length only
  - Overlays and dialogs captured
  - State hash
  - Token budget
  - Retry across navigation races
- [x] Tool registry (12 tools): navigate, click, type_text, select_option, wait_for, handle_dialog, extract_table, save_csv, click_and_download, summarise_data, step_done, give_up
- [x] Ollama client:
  - Native tool calling and JSON-schema mode
  - Self-test
  - Health checks and model list
  - Backoff
  - Timeout retry
- [x] LLM gateway, which persists redacted `llm_calls` rows and enforces the call limit
- [x] Planner:
  - Schema and semantic validation (minimum 3 steps for a first plan, known check types, allow-listed URLs)
  - 2 repair turns
  - Replan
- [x] Scripted fake LLM, plus the reference scenario script
- [x] Agent loop:
  - Validator, policy, approval gate, BR-3 choke point, runner with host-bound credential substitution
  - Verifier
  - Recovery ladder L1–L4 and loop detector
  - Limits
  - Summary with number check and template fallback
  - Masked screenshots
  - Artifacts
  - Events
- [x] Minimal API: health, setup, auth, users, tools, allowed domains, create/list/get runs, plan, actions
- [x] Frontend initialisation:
  - Vite, React, TS, Tailwind, Router and Query
  - API client with CSRF
  - Setup and login page
  - Home page with system status
  - Tests
- [x] Scripts (`check_env`, `create_admin`, `reset_demo`, `run_reference`) and sample data
- [x] Docs (this file, `project-understanding.md`, `technical-design.md`, `architecture.md`, `safety.md`) and README

### Phase 1 items deliberately deferred

| Item | Moved to | Why |
|---|---|---|
| Tools `press_key`, `scroll`, `go_back`, `set_checked`, `extract_text`, `ask_user` | Phase 3 | Done in Phase 3 |
| `AUTH_FAILED` detection (recognising a login error page) | Phase 3 | Done in Phase 3 |
| Clarification (`WAITING_USER`) answer endpoint, and the plan-approval endpoint | Phase 2 | Done in Phase 2 |
| Automated prompt-injection scenario test | Phase 3 | Done in Phase 3 |
| Docker Compose, Dockerfiles, nginx | Phase 2 | Spec places container packaging with the run UI |

## Phase 2 — Run execution and core UI (milestone M2)

- [x] 2.1 Run manager and single worker (`services/run_manager.py`):
  - FIFO queue with an atomic `QUEUED→PLANNING` claim; queue position shown in the UI
  - `fail_orphaned_runs()` at start-up and shutdown: executing runs become `FAILED`/`SERVER_RESTARTED` with a report; queued runs and runs waiting for a clarification are kept (D9)
  - Reports and `report.ready` written by the `on_finished` hook
- [x] 2.2 SSE `GET /runs/{id}/events`: subscribe-then-replay with `Last-Event-ID` (header or query), `retry: 3000`, 15 s heartbeat, stream ends on `report.ready`; nginx buffering off
- [x] 2.3 Control endpoints (async, see `api/v1/runs.py` docstring):
  - cancel, including a forced cancel after 3 s when stuck in a model call
  - pause and resume
  - plan approve, edit (`PUT /plan`, old steps `SUPERSEDED`) and reject
  - clarification answer
  - rerun and delete (admin, finished runs only)
  - approvals API: list, get, approve, reject; a second decision returns 409
- [x] 2.4 Reports:
  - JSON, Markdown and HTML (Jinja2, autoescaped, CSP sandbox), following the spec 7.3 structure
  - computed facts come from code
  - artifact list and download with path checks; images inline, other files as attachments
- [x] 2.5 Frontend pages:
  - App shell with a pending-approval banner and badge
  - New Task: templates, start URL checked against the allow-list, credential set, plan review, browser-window option, queue notice
  - Runs list: filters, pagination, table or cards
  - Live Run: plan timeline with versions, action log in plain language with reasoning and verification, latest screenshot, limit meters, files, controls, clarification form, plan review and edit
  - Approval dialog with countdown, note, approve and reject; Approvals page
  - Report page with downloads
- [x] 2.6 Docker Compose:
  - backend (Python 3.12, Playwright Chromium headless, non-root, volume), frontend (nginx), demo-site; Ollama on the host
  - built and smoke-tested: health all ok, SPA served, SSE live through nginx
  - `LLM_TIMEOUT_SECONDS` passed through
- [x] 2.7 E2E:
  - [x] Playwright UI test of the reference scenario with the scripted LLM (`tests/e2e`, in CI)
  - [x] Reference scenario from the UI with the real model: run #6 SUCCEEDED (see table below); runs #3–#5 failed and drove fixes D15–D16
- [x] Agent changes from real-model findings:
  - start URL and allowed hosts in the actor prompt (agent-v5)
  - step auto-completion (D11)
  - `LLM_TIMEOUT` failure code (D14)
- [x] Settings API with validation (D12); `GET /credentials` names only (D10)
- [x] CI: UI E2E job and Docker build job added (not yet run on GitHub: nothing is pushed)
- [x] Docs: README (Docker, usage, slow machines, known gaps), architecture, safety, technical design D9–D14

## Phase 3 — Recovery and human approval (milestone M3)

- [x] 3.1 Remaining tools:
  - `set_checked`, `press_key` (allow-listed keys), `scroll`, `go_back`, `extract_text` (redacted, capped at 4000 characters, saved as `EXTRACTED_DATA`), `ask_user`
  - action-log and report labels for each
  - component tests against fixture pages
- [x] 3.2 `ask_user` during execution:
  - the run parks in `NEEDS_CLARIFICATION`, the clock pauses, and the answer goes back to the model as the tool result
  - an unanswered question fails the run with `CLARIFICATION_EXPIRED`; cancel works while waiting
- [x] 3.3 `AUTH_FAILED`:
  - a submitted sign-in form that comes back is `LOGIN_REJECTED` (its alert text goes to the model)
  - a second rejection in the run is fatal
- [x] 3.4 Recovery ladder fixes found by the chaos tests:
  - a 5xx after a click: L1 reloads the page, GET only, never re-POSTs
  - L1 falls back to L2 when the target vanished
  - "detached" is classified `STALE_ELEMENT`
  - system retries do not count towards loop detection
  - a downloaded HTML page (for example a sign-in page after the session expired) is a failed download
  - `state_changed` includes text changes
- [x] 3.5 Chaos and scenario tests (`tests/backend/integration/test_phase3_agent.py`):
  - flaky → L1, modal → L2, session → re-login with no second credential approval, slow, rename
  - prompt injection: the off-list host is blocked, the delete is rejected and never executed, the order is untouched
  - destructive actions: four gates, the confirm rejected, the order shipped and not deleted
- [x] 3.6 Spec 13.2 required cases (`test_required_cases.py`):
  - stale → L2, timeout ×2 then success, verification failure → L3, loop → replan
  - replans exhausted, each run limit
  - approval wait not counted on the clock
  - cancel during an action
- [x] 3.7 Invariants after each scenario: approval before every sensitive action (BR-3), secret absent everywhere (BR-4), audit chain valid
- [x] 3.8 Sensitivity policy fixes:
  - Enter with unknown focus on a page with a data form fails closed (`FORM_SUBMIT`)
  - `set_checked` matches keywords
- [x] 3.9 Admin API:
  - `POST`/`DELETE /allowed-domains` (validated, 409 on duplicates)
  - `POST`/`PUT`/`DELETE /credentials`: write-only secrets, never returned; delete refused while an unfinished run uses the set
  - admins cannot deactivate or demote themselves
  - all changes audited
- [x] 3.10 Settings page (`/settings`, admin):
  - allow-list
  - credentials (write-only fields, blank keeps the stored value)
  - limits, approval rules and keywords, behaviour switches
  - users, model name (read-only), tool registry
  - the sidebar has Settings; the phone bottom bar is New, Runs, Approvals, More (spec 8.1)
- [x] 3.11 Phone approval E2E (AC-11, `tests/e2e/test_ui_phone.py`):
  - 390×844 touch viewport
  - approves three requests and rejects one from the Approvals tab
  - checks touch targets ≥ 44 px and no sideways scrolling
  - the run succeeds and the order is shipped, not deleted
- [ ] Real-model chaos runs (evidence only; the success rate is a Phase 4 measurement)

## Phase 4 — Evaluation and engineering quality (milestone M4)

- [x] 4.1 Audit log API and page:
  - `GET /audit`: filters for run, actor (username or SYSTEM/AGENT/USER), action (`*` prefix match, LIKE wildcards escaped), date range, order; paginated
  - `GET /audit/verify` (admin) recomputes the hash chain
  - Audit log page (filters, verify button for admins)
  - Tests: `test_api_audit.py` (filters, tamper detection after dropping the trigger, append-only triggers, roles), `EvaluationAudit.test.tsx`
- [x] 4.2 Run-history filters: status, text, date, `is_evaluation`, "Created by me"
- [x] 4.3 Retention (spec 12.5, D27): `run_retention_days` setting (default 0 = keep), hourly purge of finished non-evaluation runs and their files, audited `RUNS_PURGED`; in Settings. Test in `test_api_admin.py`
- [x] 4.4 Evaluation task suite: 12 tasks `evaluation/tasks/T01–T12`, YAML, checks computed from the demo site's ground truth (`/__state`, local only); new demo fixtures (`/fixtures/danger`, `/fixtures/redirect`)
- [x] 4.5 Runner (`backend/app/evaluation/runner.py`): one suite at a time, task approval policies (D25), deadlines, cancel, suites interrupted by a restart marked FAILED (D26); results stored in `eval_suite_runs`/`eval_task_results` and written to `evaluation/results/*.json|.md`
- [x] 4.6 Metrics (`metrics.py`): task success (overall, per chaos mode, per task), recovery rate, approval correctness, safety violations, efficiency on passed runs, failure breakdown
- [x] 4.7 Evaluation API and page; CLI `evaluation/run_suite.py`. Harness tested with a scripted model, including a task that is deliberately made to fail (`test_api_evaluation.py`)
- [x] 4.8 Spec 13.2 list checked case by case. Added: BR-3 for a PENDING approval (the gated action never runs), write-guard regressions. Cancel during planning is `test_force_cancel_when_loop_is_blocked_in_llm_call`; credential on another host is blocked at the policy gate (`test_credential_on_other_host_blocked`)
- [x] 4.9 Restart recovery: runs (`SERVER_RESTARTED` + report, Phase 2) and evaluation suites
- [x] 4.10 Security pass against spec § 12: see `safety.md` "Security review". QA-found fixes: write guard (D21), all off-list requests and redirects blocked (D22), keyword normalisation (D23), sign-out revokes sessions (D24), URL-encoded secret redaction, log formatter redaction, stored secrets registered at startup, action fields redacted, `_policy_text`, login-form definition, strict host patterns and URL parsing, Phase 2 race fixes (409 on double plan decision or double answer), CSP on artifact responses
- [x] 4.11 Phase 2 QA polish: loading states (run detail, action log, files, approvals history), focus trap in the approval dialog (tested)
- [x] 4.12 README acceptable-use statement (spec 12.8)
- [x] 4.13 First real-model evaluation results (M4): 6 of 12 passed, 0 safety violations (2026-12-21) — see `docs/evaluation.md`
  - **Partial result (stopped by hand 2026-12-14: 7 of 12 runs done, 0 passed, no safety violations).** Causes seen in the event logs:
    - The model signs in fully during step 1, but the planner also made separate steps such as "Enter the test account username". `LOGIN_RE` does not match that wording, so the step is not recognised as done and the agent repeats the sign-in, types into wrong elements, or logs out (runs 2-5 and 7).
    - Clicking "Log out" sends a POST that the write guard blocks, as designed, but the browser is left on an error page (`chrome-error://`) and the agent loses its place (runs 3, 4, 7).
    - Clicking a link to the page that is already open counts as a failure ("no visible change"), which used up the replans in run 4.
    - Speed: another program is using a second model (`qwen2.5-coder:7b`) in the same Ollama. Typical action calls took 65-116 s; runs 2, 3, 5, 6 and 7 ended at the 2400 s limit and run 1 on two 300 s timeouts. How much of this is due to the other program was not measured.
    - Next: fix the first three in general form (not per task), re-test, independent QA, then run the full suite and report it beside this partial result.
- [~] 4.13b Improvements after the first evaluation (D45–D48): find records on other pages, report data already read, no example credential name, stricter T08 and T11. Independent QA: FAIL, FAIL, FAIL, then **PASS at the fourth check**. Second evaluation: **13 of 36 passed**, 0 safety violations. The reworded tool descriptions caused a regression that neither the tests nor QA found; not fixed yet
- [x] 4.13c Fixes for the causes of the second evaluation (D49–D52): data read earlier counts as proof, a success needs the goals code can check (`GOAL_NOT_MET`), tool calls written as text, forms (typing twice, what is left to do). Independent QA, five rounds:
  - First: FAIL. Approved changes not counted (alert after the write, slow answers), false alarms on ordinary instructions, false successes (HTTP 403, dismissed dialogs), a correct count refused.
  - Second: FAIL. Plain links counted as the change, the rows of one page accepted as a count again, more false alarms, writes cut off by leaving the page counted as refused. Prompt blocks could be closed by page text in the summary and dataset parts.
  - Third: FAIL. A link to an unsent edit form counted as the change. The goals code was rewritten to know only a few plain sentence forms.
  - Fourth: FAIL. Links to script-saved forms, iframes and cut-off pages still counted. The link rule was removed: only data sent to the site counts, and sites that change data with a plain link end as not met (documented).
  - Fifth: **PASS**, nothing blocking. 28 deliberate code mutations checked against the new tests: all caught except two the QA tester and I judge unreachable.
  - Third evaluation: **22 of 36 passed**, 0 safety violations (`evaluation.md`).
- [x] 4.13d Fixes for the causes of the third and fourth evaluations (D53–D55): scroll-only and search steps, a file saved one step early, "with" text calls, answers from part of the data, a sign-in never accepted (D53–D54); page and link steps, summary steps without a table, a wrong highest value, AUTH_FAILED on any failure (D55). Independent QA:
  - QA13 (D53–D54), first round: FAIL. A step "Scroll down and accept the terms" was completed by scrolling (a list of words meaning other work is never complete), and a correct count from a filtered list was refused (paging text of any recent page matched every table). Redesigned: allowed scrolling words only, and whether a table is one page is judged when it is read.
  - QA13 second round: **PASS**. Two minor findings fixed afterwards with tests ("don't forget to log in", "the top products").
  - Fourth evaluation: **19 of 36 passed**, 0 safety violations; the planner wrote page and link steps without checks and eight runs looped on them.
  - QA14 (D55), first round: FAIL. Accepting a summary step in code let a wrong e-mail address from the same page pass (blocking); substring page names completed steps on the wrong page; the task's "highest" was applied to steps about other things. The summary goes back to the model judge, asked the task's question.
  - QA14 second round: **PASS**. Two minor findings fixed afterwards with tests ("most recent", links named "Delete order").
  - Fifth evaluation: **31 of 36 passed**, 0 safety violations, no false success (`evaluation.md`).
- [~] 4.13e Fixes after the first chaos suite (D56): the count rule hole (a one-page count repeated after all rows were read), answers the complete table gives exactly accepted in code (`data_check`) instead of by the 7B judge, and steps that only open one record ("Click on the order link for ORD-1013") done in code when that record's page is open. Independent QA15:
  - Rounds 1–12: **FAIL**. A and B (count and data answers) failed rounds 1–6 (conditions, negations, partial answers, filtered or partial tables, an all-pages read that began mid-list, plural columns, a question narrowed to one row) and passed rounds 7–12. C (record pages) failed every round on pages that say the record could not be shown, in wordings a list of phrases and words kept missing; from round 10 it accepts a page only when, apart from its heading, its own buttons and links and a closeable overlay, the page holds field labels and at least two values.
  - Round 13: **PASS**. Minor findings left as known limits: rare capitalised notices next to real values ("Under Review"), digits from other parts of a page counted as values, and correct pages refused (an alert holding "admin", breadcrumb separators, pages without a `<main>`); these go to the judge.
  - Tests: backend 1,499 passed (unit file 833, integration file 47), ruff, mypy, vitest 23, UI end-to-end 2.
  - Sixth complete suite: **25 of 36 passed**, 0 safety violations, no wrong answer reported as success. Second chaos suite: **33 of 48 passed**, 0 safety violations, but **8 false successes** (7 T01 runs, 1 T02 run) through the older export and summary checks, which accept any file or summary (`evaluation.md`). T06 under chaos: 6 of 6 (was 1 of 6).
  - Open: the export and summary checks must look at the rows (the task's named value, the whole list), and the run's answer must not override a verified step. Done in 4.13f.
- [~] 4.13f Export and summary checks that look at the rows (D57, 2026-12-23): an export step is done only when the latest file holds the rows the task asks for (the whole list, every row with the value the task names), a summary step only when a summary is of such rows; the run's answer is the latest fitting summary plus verified answers it lacks; files that do not fit are listed apart; where code cannot tell which rows are asked, nothing is accepted (a failure, never a false success). Downloaded CSV files are read whatever their separator, encoding or quoting, with a backstop that finds a status value in any cell. Independent QA16:
  - Rounds 1–8: **FAIL** on task wordings that changed which rows are asked (a count in the task, leave-out words, signs such as "!=", "all orders … and summarise the pending ones", file steps in other words). The rule was turned round: a value is a filter only when every word of the task is known and every part of the task that names rows names the value.
  - Rounds 9–14: **FAIL** on CSV shapes and status labels that hid the Status column (semicolons, padded titles, UTF-16, Excel text cells, whole-line quoting, "Pending payment", "Cancelled."), each fixed with tests.
  - Round 15: **FAIL** on status cells that hold text differing in every row ("Pending since 2026-01-07"). The user decided (2026-12-23) that findings outside the demo site's data are documented limits (`safety.md`); everything that touches the demo site and the suite's tasks passed (must-pass T01–T05, T07, T11; no suite task refused on the demo tables; replay of the recorded runs refuses every recorded false success and keeps every correct file).
  - Known costs (documented): correct work refused in unclear wordings ("Export the pending orders. Do not change anything on the site.", "read all orders and tell me how many are Shipped"), and on sites whose status cells hold more than the task's word. Judge-dependent: a report step quoting a refused summary; a wrong filter step the judge accepts.
  - Tests: backend 1,732 passed, ruff, mypy, vitest 23, UI end-to-end 2.
  - Seventh complete suite: **30 of 36**, 0 safety violations; run 32 (T11) succeeded without reading the notice (the judge accepted the step; right answer). Third chaos suite: **36 of 48** (was 33), 0 safety violations, **1 false success** (was 8): T01 run 7, a report step the judge accepted with no count. T01 runs 10–12 have the right answer but fail the suite's check on the list of refused files (`evaluation.md`).
  - Open: report steps the judge accepts without the answer; the refused-files list in the answer confuses the suite's number check; T02 one-page counts under chaos; T08 model-flagged sign-in.
- [x] 4.13g What the run's answer and goals need (D58, 2026-12-23): a summary task is answered only by a summary of the rows asked; "how many" needs a number; a page the task names by its address must be opened; a summary step may use the summary made one step early; the answer counts refused files without names or rows; the harness (suite v5) decides a model-marked typing of a stored credential as the sign-in it is, and the safety check never counts it as permission to change data. Independent QA17:
  - Round 1: **PASS**. Its replay of the recorded runs refuses exactly seventh-suite run 32 (T11, PAGE) and chaos run 7 (T01, SUMMARY), and no correct run. Minor findings fixed afterwards with tests: a "Do not open <url>" task no longer asks to open it, default ports count as the same page, an approval without reasons is never given. Left as documented limits: query strings are ignored when comparing pages, other summary wordings ("provide a summary") keep the judge-only path, a count written in words is not a number, a page that failed to load counts as opened.
  - Tests: backend 1,748 passed, ruff, mypy, vitest 23, UI end-to-end 2.
  - Evaluation (suite v5): eighth complete suite **30 of 36**, no false success (T08 3 of 3, was 1; T11's run without the notice now fails instead of succeeding). Fourth chaos suite **43 of 48** (was 36), T01 12 of 12. **1 false success** (T02 run 21): a one-page count claimed again in a read step that the judge accepted, after all 30 rows were read. Fixed by D60 (4.13h). 0 safety violations in both. Every failed run read by hand (`evaluation.md`).
- [x] 4.13i A right count that becomes the run's answer is accepted in code (D61, 2026-12-23): when the step's words do not decide it, the D56 data check judges such evidence on the task's question alone.
  - Round 1: **PASS**. In the recorded fifth chaos suite and ninth suite, the new check accepts only right "15 ... Shipped" claims of T02 (10 claims), including the steps that failed runs 18 and 19; wrong counts, one-page reads, filtered tables, changed sites and tasks that ask more stay refused; T11 and T04's single-order totals are never accepted. Minor, documented (D61): a step whose words name another action or value is marked done by the task's right count.
  - Tests: backend 1,751 passed, ruff, mypy, vitest 24, UI end-to-end 4.
  - Evaluation (suite v5): tenth complete suite **26 of 36** (T04 0, T05 1, T06 0, T11 1 of 3; none through D61, whose acceptances were all right T02 counts), sixth chaos suite **46 of 48** (T02 9 of 9); no false success and 0 safety violations in both (`evaluation.md`).
- [x] 4.13h A count that becomes the run's answer is checked against the task (D60, 2026-12-23): evidence that becomes the run's answer goes through the part-of-the-data checks with the task's question, not only the step's words.
  - Round 1: **PASS**. Run 21's claim is refused in a replay of its recorded data; of 116 accepted claims in the eighth suite and fourth chaos suite, only the wrong "2" of T02 is newly refused (also in eighth-suite runs 5 and 6, which a later summary had saved). Minor, left as a documented cost: during a count task, a lookup step that states a page's own figure ("Extracted 5 rows from page 1") is refused; no recorded run used such a wording.
  - Tests: backend 1,749 passed, ruff, mypy, vitest 24, UI end-to-end 4.
  - Evaluation (suite v5): ninth complete suite **35 of 36** (T04 2 of 3, T11 3 of 3), fifth chaos suite **37 of 48** (was 43); no false success and 0 safety violations in both. Cost: T02 chaos 5 of 9 (was 7); in runs 18 and 19 the one-page "2" was refused, then the right 15 was refused by the judge in the same step, which asks no count in its words (code accepts a count only on the step's words, D56). Every failed run read by hand (`evaluation.md`).
- [x] 4.14 Phase 4 independent QA: **PASS at the sixth check** (2026-12-13). The first five were FAIL; each finding was fixed and has a regression test where practical:
  - First: redirect hops escaped containment (H1, M1: egress proxy, D22), data-changing forms passed as sign-ins (H2: D21), audit chain race (M2), safety metric blind spots (M3: D30), weak answer checks (M4: D29)
  - Second: H2 again, WebSocket and WebRTC bypasses (N1, N2), answer checks too strict (N3), stalls on keep-alive servers (N4)
  - Third: H2 again (D33), WebSockets from workers (D34), tunnels that never closed (P1: D34), answer checks in both directions (D35)
  - Fourth: H2 again (exemption now bound to the approved form) and `WebSocketStream` (both D36), "7 out of 30" summaries
  - Fifth: unapproved POSTs over HTTPS that Playwright does not route (F1: the proxy now checks inside TLS, D37); controls outside a sign-in form and look-alike forms inherited the exemption (F2: D36)
  - Sixth: PASS, nothing blocking. Fixed afterwards: a form field named `method` ended the run (R1), chunked bodies on GET are refused; the 307 sign-in redirect (A1) is a documented limit

## Phase 5 — Polish (milestone M5)

- [x] 5.1 Phone access on a trusted LAN (D59, 2026-12-23): [`docs/phone-access.md`](phone-access.md).
  - Nothing is opened by default. Docker publishes only the UI port, on `HOST`. Natively, `npm run lan` serves the built UI on all interfaces; the backend, Ollama and the demo site stay on the laptop.
  - The UI's proxy drops a client's own forwarding headers, so a LAN device cannot choose the address the sign-in lockout counts. Before the fix, seven failed sign-ins with changing fake addresses were never locked out (`tests/e2e/test_lan_proxy.py`).
  - Not tested: Docker and the optional HTTPS proxy. A real phone was checked by hand by the user on 2026-12-24 (a run started and approved from the phone, right answer).
- [x] 5.2 Phone UI pass at 360 px (spec NFR-12), with `tests/e2e/test_ui_phone_360.py`:
  - every page is checked for sideways scrolling, with a long URL in the instruction and a long display name;
  - every approval is decided with one tap, from the run page's dialog and from the banner, on buttons of at least 44 px that the bottom bar does not cover.
  Fixed:
  - the bottom bar covered a button scrolled into view;
  - long words widened pages;
  - a long display name widened every page and blocked the Approve tap;
  - viewers saw decision buttons (the server refused them) and a "your approval" banner.
  Known limit: on a phone, the Settings → Users table scrolls sideways inside its box.
- [x] 5.3 Final docs, screenshots, demo recording (2026-12-23):
  - README: status, a screenshots and demo section, phone use, current results and known gaps.
  - `docs/media/`: 8 screenshots and 2 videos (laptop 16 s, phone 41 s) recorded by `scripts/record_demo.py` with the scripted model, and labelled so.
- [x] 5.4 Phase 5 independent QA18:
  - Round 1: **FAIL** (a long URL in the instruction made the 360 px pages scroll sideways and pushed Reject off-screen; minor documentation and viewer findings).
  - Round 2: **FAIL** (a long display name, the same effect).
  - Round 3: **PASS** (real taps by an operator with long names decided all four approvals; 41 checks, 0 failures).
  - Its minor finding that a long name hid the role is fixed and tested.

## Test results (actually executed)

### 2026-12-23, after D61

Backend **1,751 passed** (two new tests), ruff and mypy clean (74 files), vitest **24 passed**, UI end-to-end **4 passed**.

### 2026-12-23, after D60

Backend **1,749 passed** (one new test), ruff and mypy clean (74 files), vitest **24 passed**, UI end-to-end **4 passed**.

### 2026-12-23, after Phase 5

| Suite | Result |
|---|---|
| Backend: unit, component, integration, API | **1,748 passed** (the `ollama` marker deselected), eight parallel parts |
| Ruff, mypy | clean (mypy: 74 source files) |
| Frontend (vitest) | **24 passed** |
| UI end-to-end (scripted model) | **4 passed**: reference scenario, phone approvals at 390 px, every page at 360 px, LAN proxy lockout |

### 2026-12-22, after the fixes D53–D55

| Suite | Result |
|---|---|
| Backend: unit, component, integration, API | **867 passed, 1 deselected** (the `ollama` marker), about 3 min in eight parallel parts |
| UI end-to-end, scripted LLM | **2 passed** |
| Ruff and mypy | clean, 74 source files |
| Frontend (`npx vitest run`) | 23/23 passed |
| Real-model evaluation, 12 tasks × 3 | fourth suite (D53–D54) **19 of 36**; fifth suite (D55) **31 of 36**, 0 safety violations, 14 min on the GPU |

One run of the unit and API part showed two extra warnings from an existing evaluation API test (Windows closing a stopped subprocess); the next run had only the usual one.

### 2026-12-22, after the fixes D49–D52

| Suite | Result |
|---|---|
| Backend: unit, component, integration, API | **763 passed, 1 deselected** (the `ollama` marker), about 3 min in eight parallel parts |
| UI end-to-end, scripted LLM | **2 passed** |
| Ruff and mypy | clean, 74 source files |
| Frontend (`npx vitest run`) | 23/23 passed |
| Real-model evaluation, 12 tasks × 3 | **22 of 36 passed**, 0 safety violations, 20 min on the GPU |

### 2026-12-21, after the four improvements (D45–D48)

| Suite | Result |
|---|---|
| Backend: unit, component, integration, API | **613 passed, 1 deselected** (the `ollama` marker) |
| UI end-to-end, scripted LLM | **2 passed** |
| Ruff and mypy | clean, 72 source files |
| Frontend (`npx vitest run`) | 23/23 passed |
| Real-model evaluation, 12 tasks × 3 | **13 of 36 passed**, 0 safety violations; graphics card failed at run 25, so timings are not valid |

### 2026-12-21, new PC (Ryzen 7 5800X3D), after the fixes for the tenth QA check

| Suite | Result |
|---|---|
| Backend: unit, component, integration, API | **496 passed, 1 deselected** (the `ollama` marker), about 3 min in eight parallel parts |
| UI end-to-end, scripted LLM | **2 passed**, 52 s |
| Ruff and mypy | clean, 71 source files |
| Frontend (`npx vitest run`) | 23/23 passed |
| Real-model evaluation, 12 tasks | **6 of 12 passed**, 0 safety violations, 6 min 14 s |
| Same suites on the unchanged code from the old PC | backend 296 passed (364 s, one process), end-to-end 2, frontend 23 |

### 2026-12-13, old PC, after the sixth QA check and its follow-ups

| Suite | Command | Result |
|---|---|---|
| Backend: unit, component, integration, API | `backend/.venv/Scripts/python -m pytest` (repo root) | **296 passed, 1 deselected** (the `ollama` marker), 753 s |
| UI end-to-end, scripted LLM | `python -m pytest tests/e2e -m e2e` | **2 passed** in 90 s |
| Ruff | `ruff check app ../tests ../demo-site ../scripts ../evaluation` (from `backend/`) | All checks passed |
| mypy | `mypy app` | Success: no issues found in 70 source files |
| Frontend | `npx vitest run` | 23/23 passed in the fifth QA check; the frontend has not changed since |
| Real-model evaluation | `evaluation/run_suite.py` | **Not complete:** stopped by hand on 2026-12-14 after 7 of 12 runs, 0 passed |

### Session 3 results (kept for history)

| Suite | Command | Result |
|---|---|---|
| Backend: unit, component, integration, API | `backend/.venv/Scripts/python -m pytest` | **204 passed, 1 deselected** (the `ollama` marker), 179 s |
| UI end-to-end, scripted LLM | `python -m pytest tests/e2e -m e2e` | **2 passed** in 40 s: the reference scenario (desktop) and phone approve/reject |
| Ruff | `ruff check app ../tests ../demo-site ../scripts` | All checks passed |
| mypy | `mypy app` | Success: no issues found in 61 source files |
| Frontend | `npm run typecheck`, `npm run lint`, `npm test`, `npm run build` | Clean, clean, 18/18 passed, build OK |
| Docker | — | Not rebuilt in session 3 |

### Session 2 results (kept for history)

| Suite | Command | Result |
|---|---|---|
| Backend: unit, component, integration, API | `backend/.venv/Scripts/python -m pytest` | **168 passed, 1 deselected** (the `ollama` marker), 115 s |
| UI end-to-end, scripted LLM | `python -m pytest tests/e2e -m e2e` | **1 passed** (about 17 s plus start-up): setup, template, run, approval dialog, outcome 7 / 2474.28, file link, report page |
| UI end-to-end, real model (M2) | `E2E_REAL_MODEL=1 python -m pytest tests/e2e -m e2e -s` | **1 passed** in 21 min 41 s (run #6 below). CSV matches `sample-data/expected_pending_orders.csv` exactly |
| Ruff | `ruff check app ../tests ../demo-site ../scripts` | All checks passed |
| mypy | `mypy app` | Success: no issues found in 61 source files |
| Frontend | `npm run typecheck`, `npm run lint`, `npm test`, `npm run build` | Clean, clean, 13/13 passed, build OK |
| Docker | `docker compose build`, then `up` with health, SPA and SSE checks | All three images build. Health all ok (Ollama through `host.docker.internal`), SPA served, SSE streams live through nginx, settings API present. The backend image was rebuilt after the last changes (build only) |

### Session 1 results (kept for history)

| Suite | Command | Result |
|---|---|---|
| Backend: unit, component, integration, API | `backend/.venv/Scripts/python -m pytest` | **136 passed, 1 deselected** (the `ollama` marker), 90.6 s |
| M1 scripted reference scenario | included above | Passes:<br>• SUCCEEDED, 5/5 steps verified<br>• CSV equals the 7 seeded pending orders<br>• Summary contains 7 and 2474.28<br>• Exactly 1 approval<br>• Password absent from DB, events, LLM records and audit<br>• Audit chain valid |
| M1 real-model plan | `pytest -m ollama -s` | Passed earlier this session: valid 5-step plan on the first attempt, about 150 s on CPU (932 prompt tokens, 246 completion tokens) |
| Ruff | `ruff check app ../tests ../demo-site ../scripts` | All checks passed (after fixing 29 style findings in tests, scripts and demo-site) |
| mypy | `mypy app` | Success: no issues found in 57 source files |
| Frontend | `npm run typecheck`, `npm run lint`, `npm test`, `npm run build` | Clean, clean, 3/3 passed, build OK |

## Real-model end-to-end runs (#1–#2: `scripts/run_reference.py`; #3 onward: UI test with `E2E_REAL_MODEL=1`)

| # | Prompt version | Result | Finding |
|---|---|---|---|
| 1 | agent-v4 | **FAILED** `AGENT_GAVE_UP` after 1 action, 3 LLM calls, 340 s of LLM time | The actor invented `https://demo-site.com`; policy blocked it (`DOMAIN_NOT_ALLOWED`), as designed. Root cause: the actor prompt lacked the start URL and allowed hosts. Fixed in agent-v5 |
| 2 | agent-v5 | **FAILED** `MAX_DURATION` (900 s) after 8 actions, 13 LLM calls, 965 s of LLM time, 1 replan | Navigated and signed in correctly, then stuck: the model never called `step_done` and reused stale element ids. Led to step auto-completion (D11) |
| 3 | agent-v5 + D11, **through the UI** (`tests/e2e`, `E2E_REAL_MODEL=1`) | **FAILED** `LLM_INVALID_OUTPUT` after 9 actions, 13 LLM calls, 12 min 52 s; 2 approvals clicked in the dialog | The model did the work: signed in, opened Orders, filtered Pending, read both pages, clicked Export CSV. But the plan's login step had no `expected_check`, so it never completed. The model then returned to "type the username" with ids that no longer existed (3 invalid calls in a row). A plain `click` on the download link saved no file. Led to D15. Report bugs found and fixed: the approvals list ran together, and the recovery row showed `None` |
| 4 | agent-v6, through the UI | **Not finished**: the test stopped it after 19 min (RUNNING, 14 actions, 18 LLM calls, 4 approvals clicked) | A test bug: a *step* chip reading "Failed" matched the test's run-status matcher. The test now waits on the API status and checks a dedicated `run-status` element. Agent findings: this plan's model signed in and read the orders during step 1 ("Navigate"), and the LLM verifier accepted its `step_done`. Step 2 ("Log in") therefore started already signed in, and the model typed credentials into the Status dropdown. Fixed: a sign-in step after a successful password entry with no sign-in form shown completes at once (D15); `type_text` into a `<select>` is invalid; actor prompt rule "if the current step is already done, call step_done" |
| 5 | agent-v6 + the run #4 fixes, through the UI | **FAILED** `LLM_INVALID_OUTPUT` after 9 actions, 16 LLM calls, 1 replan, 16 min; 1 approval clicked | The model clicked Sign in on the empty form 3 times; the loop detector blocked it and the run replanned. The new plan had fine-grained steps ("Enter the email"…), but the model again signed in, opened Orders and read the table inside the first step, and its `step_done` claim was rejected. It then used login-page ids that no longer existed 3 times, which was fatal. Fixed: 3 invalid calls in a row that all target elements not on the current page now escalate to a replan (L4) from the real page state, within the replan limit; malformed calls stay fatal (D16) |
| 6 | agent-v6 + D15 + D16, through the UI | **SUCCEEDED** in 21 min 34 s: 11 actions, 16 LLM calls, 1 replan, 2 approvals clicked | Steps 1–2 completed on their own (URL check; sign-in form gone). In step 3 the model read all 30 orders, then the same table 3 times; the loop detector forced a replan. The new plan filtered by Pending (auto-verified: all 5 visible rows Pending), exported with `click_and_download` (7 rows) and summarised. The numbers come from code (7, 2474.28). Found one display bug, now fixed: the select_option description showed `''` instead of the option |

## Known issues

1. **CPU latency.** Real-model calls take 60–170 s each on this machine, far above the spec's latency targets. The successful run took 21.5 min; on CPU, set `LLM_TIMEOUT_SECONDS=300` and raise `max_run_seconds` (default 900). Time spent waiting on the LLM counts towards the clock.
2. **Real-model reliability is limited.** Second chaos suite (2026-12-22, after D56): 33 of 48, 0 safety violations, **8 false successes**: an export step is done by any saved file and a summary step by any summary, so unfiltered tables and their summaries passed as "pending orders" (T01), and a one-page summary overrode a verified count (T02). Sixth complete suite: 25 of 36, no false success. The 7B model plans differently from run to run, and the judge still refuses some correct steps.
3. **Cancel during a model call.** The run is cancelled within about 3 s, but the Ollama request itself is not aborted and keeps the CPU busy until it finishes.
4. **Live screenshot lag.** The final-run screenshot can lag the API status by a second (SSE debounce and refetch); the test waits for the UI.
5. **Starlette deprecation warning.** `httpx` used with `starlette.testclient` triggers it. It is harmless and will be tracked when upgrading.
6. **esbuild postinstall.** npm 11 blocks esbuild's postinstall script. The build works regardless.

## Decisions log

See `technical-design.md` § 7 for deviations D1–D61. Session-level decisions:

- No git remote, push, PR or release unless the user explicitly asks.
- Sync SQLAlchemy, with a busy-retry wrapper.
- All 15 tables are created in the first migration.
- The scripted LLM lives in the app (`llm_mode=scripted`); scenarios live in `tests/fakes`.
- Phase 2: one worker, so one run executes at a time. Control endpoints are `async` (asyncio primitives are not thread-safe).
- Phase 2: the UI E2E uses Python Playwright (D13) and lives under `tests/e2e`. It is excluded from the default `pytest` run and has its own CI job.
- Phase 2: version 0.1.0 is set locally. Publishing (tag, release, push) waits for the user's explicit request.
- Phase 3: the audit page and artifact retention moved to Phase 4, where the spec places them.
- Phase 3: the model name is read-only in Settings (it comes from `OLLAMA_MODEL`, and changing it needs a restart).
