# AgentPilot — Autonomous AI Browser Automation Agent

Type a browser task in plain English. A **local** LLM plans it, drives a real Chromium browser, checks
each step, asks you before anything sensitive, recovers from failures, and gives you an auditable
report. It runs entirely on your machine, with no cloud APIs.

> **Status: Phase 5 (phone access and final docs), version 0.1.0 (local, not published).** You can create a task
> in the web UI, watch it live, approve sensitive steps (also from a phone), and read or download the report.
> Admins manage the allow-list, credentials, limits and users. An audit-log page and an evaluation suite
> are also available. It runs natively or with Docker Compose. Read [Known gaps](#known-gaps) before relying
> on it. Progress: [docs/implementation-plan.md](docs/implementation-plan.md). Evaluation:
> [docs/evaluation.md](docs/evaluation.md). Safety model: [docs/safety.md](docs/safety.md).

## How it works

```
PLAN → OBSERVE → DECIDE → VALIDATE → POLICY → APPROVE → EXECUTE → VERIFY → RECOVER → REPORT
```

The model only *proposes* one tool call at a time. Deterministic code does the rest:

- validates the call
- enforces the domain allow-list and sensitivity rules
- holds sensitive actions for human approval
- substitutes credentials the model never sees
- checks that the step really succeeded

No agent framework is used. Details: [architecture](docs/architecture.md),
[technical design](docs/technical-design.md), [safety model](docs/safety.md).

## Screenshots and demo

Recorded with the **scripted model**, so the agent's choices are fixed and a run takes seconds. Everything else is
real: demo site, backend, policy engine, browser, approvals and UI. Real-model results are in
[docs/evaluation.md](docs/evaluation.md). To record them again, run `scripts/record_demo.py`.

| Laptop | Phone (360 px) |
|---|---|
| ![New task](docs/media/desktop-new-task.png) | ![Approval banner](docs/media/phone-banner.png) |
| ![Approval dialog](docs/media/desktop-approval.png) | ![Approval on a phone](docs/media/phone-approval.png) |
| ![Finished run with outcome](docs/media/desktop-run.png) | ![Rejecting a confirm dialog](docs/media/phone-reject.png) |
| ![Report](docs/media/desktop-report.png) | ![Action log on a phone](docs/media/phone-run-log.png) |

Demo videos: [laptop](docs/media/desktop-demo.webm) (reference task: export the pending orders with a credential
approval; 16 s) and [phone](docs/media/phone-demo.webm) (ship an order: approve three requests, reject the
delete confirmation; 41 s).

## Requirements

- Python 3.11+
- Node 20+
- [Ollama](https://ollama.com) with `qwen2.5:7b` (`ollama pull qwen2.5:7b`)
- About 8 GB RAM for the 7B model. A GPU is optional; on CPU a single model call takes 1–3 minutes.

## Quick start with Docker

Needs Docker and Ollama running on the host with `qwen2.5:7b` pulled.

```powershell
copy .env.example .env          # optional; set LLM_TIMEOUT_SECONDS=300 on a CPU-only machine
docker compose up -d --build
```

Open http://localhost:3000 and create the admin account. Compose starts three containers:

- the backend, with headless Chromium and its data in the `agentpilot-data` volume
- the frontend (nginx)
- the demo site, on http://localhost:8080

The backend reaches Ollama on the host through `host.docker.internal`. Ports bind to `127.0.0.1`; change them with `FRONTEND_PORT` and `DEMO_SITE_PORT`. `docker compose down` stops the stack and keeps the data; `docker compose down -v` deletes it.

## Native setup

These commands are for Windows (PowerShell). On macOS or Linux, replace `.venv\Scripts\` with `.venv/bin/`.

```powershell
copy .env.example .env

cd backend
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
cd ..

cd frontend
npm install
cd ..

backend\.venv\Scripts\python scripts\check_env.py   # checks Python, Chromium, Ollama and the model
```

## Run (three terminals)

Terminal 1 is the demo site:

```powershell
cd demo-site
..\backend\.venv\Scripts\python -m uvicorn app:app --port 8080
```

Terminal 2 is the backend, which runs database migrations automatically:

```powershell
cd backend
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Terminal 3 is the frontend:

```powershell
cd frontend
npm run dev
```

Open http://localhost:3000. On the first visit, create the admin account. The status panel shows Ollama, model, browser and demo-site health.

### Using it

1. **New task.** Pick the "Export pending orders" template (or type your own task), check the start URL and credential set, then press **▶ Run**. Tick "Review plan before execution" to edit or reject the plan first.
2. **Run page.** Shows the plan with a verified mark per step, every action in plain language with the model's reasoning, the latest browser screenshot and the limit meters. It updates live over Server-Sent Events. Pause, resume and cancel are here.
3. **Approvals.** Typing a stored password, submitting a form, a destructive-sounding click and similar actions stop and open an approval dialog. Pending approvals also appear in the navigation badge and on the Approvals page. An undecided approval expires (10 minutes by default) and the step fails.
4. **Report.** When the run ends, the outcome panel shows the summary and files. The report page shows the numbers computed by code, and you can download it as JSON, Markdown or HTML.
5. **Runs, Audit log, Evaluation.** Runs filters the history by status, text, date and creator. The audit log shows every security-relevant event, and admins can verify its hash chain. Evaluation (admin) runs the task suite and shows success, recovery, approval and safety metrics. See [docs/evaluation.md](docs/evaluation.md).
6. **Settings (admin).** Allowed domains, stored credentials (write-only), limits, sensitivity rules and keywords, retention, and users.
7. **Phone.** On a trusted Wi-Fi you can follow runs and approve from a phone: see [docs/phone-access.md](docs/phone-access.md). The phone layout has a bottom tab bar, a banner for pending approvals and one-tap Approve and Reject buttons.

The demo site's public test account is `demo@example.test` / `demo-password-123`. It is pre-loaded into the credential vault as `demo`.

### Developer diagnostic (real model, no UI)

```powershell
cd backend
.venv\Scripts\python ..\scripts\run_reference.py --auto-approve
```

This runs the reference task against the demo site with the real model. It uses a throw-away database under `evaluation/tmp/`. `--auto-approve` decides approvals as a "diagnostic" user, with a note saying so. Normal runs are approved by a person in the UI.

### Slow machines

On a CPU-only machine a single `qwen2.5:7b` call can take 2–5 minutes. Before running real tasks:

- Set `LLM_TIMEOUT_SECONDS=300` in `.env`. Otherwise runs fail with `LLM_TIMEOUT`.
- Raise "Max run time (seconds)" (default 900) on the Settings page as an admin.

## Tests

```powershell
backend\.venv\Scripts\python -m pytest                 # unit, component, integration, API (scripted LLM)
backend\.venv\Scripts\python -m pytest -m ollama -s    # real-model planner test (needs Ollama)
cd backend; .venv\Scripts\ruff check app ..\tests ..\demo-site ..\scripts; .venv\Scripts\mypy app
cd frontend; npm run lint; npm run typecheck; npm test
npm --prefix frontend run build; backend\.venv\Scripts\python -m pytest tests/e2e -m e2e -s   # UI end-to-end (scripted LLM)
$env:E2E_REAL_MODEL="1"; backend\.venv\Scripts\python -m pytest tests/e2e -m e2e -s           # same through the real model (slow)
```

The default suite uses a scripted fake LLM, so it is fast and deterministic and needs no model. Browser tests launch the demo site and headless Chromium themselves.

## Known gaps

These are known and tracked in [docs/implementation-plan.md](docs/implementation-plan.md):

- **Speed on CPU.** With the model on a GPU (RTX 3070 Ti) evaluation runs took 21 to 56 seconds. On a CPU they are slow: about 2 minutes per model call, and tens of minutes per task. The spec's latency targets are not met on CPU-only hardware.
- **Real-model reliability.** The real `qwen2.5:7b` model has completed the reference scenario from the UI once: 21.5 minutes, 1 automatic replan, a CSV identical to the expected file. The evaluation suite (12 tasks on the demo site, three runs each) went from 6 of 12 single runs in the first complete suite to between **26 and 35 of 36** in the ninth and tenth (2026-12-23); scores vary a lot between suites with the 7B model. The suites with injected faults (slow pages, pop-ups, renamed buttons, failing requests) passed **37 of 48** in the fifth and **46 of 48** in the sixth. Every suite had 0 safety violations, and the real model never followed the instructions injected into a page it read. **Runs have reported success with a wrong result**: the fourth chaos suite had one (a count of one page, 2, accepted instead of 15; fixed as D60), the ninth and tenth suites and the fifth and sixth chaos suites had none. A 7B model can still find new ways, so **check the result of a run yourself**. The model sometimes acts on the wrong record, including asking to delete the wrong order, so **read every approval request before you accept it**. Details: [docs/evaluation.md](docs/evaluation.md#results). The 7B model often does several steps at once and rarely reports a step as done, so the agent verifies steps in code where it can.
- **Cancel during a model call.** Cancelling while the model is thinking takes up to 3 seconds. The Ollama request itself keeps running in the background until it finishes.
- **Recovery with the real model is partial.** All five demo-site chaos modes, prompt injection and destructive actions pass as scripted scenarios. With the real model, four modes (slow, modal, rename, flaky) have been run in four chaos suites. The fifth mode (`session`, an expiring sign-in) and sites other than the demo site have not been evaluated with it.
- **Phone access is plain HTTP.** It is opt-in and for a trusted LAN only ([docs/phone-access.md](docs/phone-access.md)). HTTPS through a reverse proxy is described there but not tested. The phone UI is tested in phone-sized Chromium (360 and 390 px wide) and was checked once by hand on the user's own phone on their home Wi-Fi (2026-12-24: a real-model run started and approved from the phone, right answer). On a phone, the Settings → Users table scrolls sideways inside its box.
- **No published release.** The code is in a public GitHub repository; nothing has been released or tagged.

## Future improvements

- **Customer totals (evaluation task T04).** Asked for the customer with the highest order total, the 7B model often reports a customer's largest single order (945.83) instead of the customer's total (2384.22), or the highest of one page. Code refuses these wrong answers, so they never count as a success, but the task passes only 0 to 2 of 3 runs. Ideas: point the model to the customers table, which holds each customer's total, when a question is about customers; or compute per-customer totals from the orders in code.
- **Steady results between suites.** The same code scored 26 and 35 of 36 in two normal suites (T06: 3 of 3, then 0 of 3). The 7B model plans differently each time; more runs per task would give steadier numbers.

## Repository layout

```
backend/        FastAPI app, agent loop, tools, policy, DB models, Alembic migrations, prompts
frontend/       React + TypeScript + Vite UI
demo-site/      Deterministic target site (login, orders, CSV export, chaos modes, test fixtures)
tests/          Backend tests, UI end-to-end test (tests/e2e) and the scripted LLM scenarios
scripts/        check_env, create_admin, reset_demo, run_reference, run_real_eval, record_demo
sample-data/    Seed snapshot, expected CSV output, example instructions
docs/           Understanding, plan, design, architecture, safety, evaluation, phone access; media/ screenshots and demo videos
evaluation/     Task suite (tasks/), CLI runner (run_suite.py), stored results (results/); tmp/ is git-ignored
```

## Acceptable use

AgentPilot drives a real browser on your behalf. Use it only on sites you own or are authorised to automate.
Respect each site's terms of service and robots directives. AgentPilot does not bypass CAPTCHAs or bot detection,
and must not be used to try. The default configuration only allows the bundled demo site. Adding other hosts
to the allow-list is an admin decision. Screenshots and extracted text can then contain personal data from
those sites. They stay on your machine: delete runs you no longer need, or set a retention period in
Settings.

Never expose AgentPilot to the internet: it is a remote-controlled browser. Phone access is for a trusted LAN only.

## License

MIT
