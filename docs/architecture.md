# AgentPilot — Architecture

## Processes

| Process | Port | Role |
|---|---|---|
| Frontend (Vite dev / nginx in Docker) | 3000 | React SPA; proxies `/api` to the backend |
| Backend (FastAPI/Uvicorn) | 8000 | REST + SSE API, agent loop, browser, persistence |
| Demo site (FastAPI/Jinja2) | 8080 | Deterministic target with test account and chaos modes |
| Ollama | 11434 | Local LLM (`qwen2.5:7b` by default) |

All bind to `127.0.0.1` by default.

## Backend layout (`backend/app`)

```
config.py          settings (env / .env), REPO_ROOT, data dir
db.py              engine, WAL pragmas, busy-retry, Alembic migrate
security.py        argon2id, signed session cookie, login rate limit
main.py            app factory, lifespan, middleware (request id, CSRF, sliding session, headers)
api/               deps (auth, roles, pagination), v1 routers: system (health, setup, auth, users, allowed domains,
                   credentials, settings), runs (+ SSE, controls, reports, artifacts), approvals
models/            SQLAlchemy models for the 15 spec tables
schemas/           Pydantic request/response models
services/          settings, audit (hash chain), vault (Fernet), events (bus + run_events),
                   artifacts, runs (create/validate), bootstrap,
                   run_manager (queue + single worker, controls, orphan recovery),
                   reports (JSON / Markdown / HTML via Jinja2)
agent/
  llm/             base protocol, OllamaClient, ScriptedLLM, LLMGateway
  observer.js/.py  accessibility snapshot, state hash, token budget
  browser.py       isolated Chromium context per run, route-level allow-list, popups, dialogs
  tools/           18-tool registry (interaction, data, control incl. ask_user)
  planner.py       plan / replan with schema + semantic validation, repairs
  actor.py         per-turn prompt build, single tool proposal, repairs
  validator.py     schema, element existence, role compatibility
  hints.py         named records, answers checked against the page (D45, D46)
  policy.py        allow-list, schemes, sensitivity rules, limits
  approvals.py     BR-3 choke point, approval gate (wait / expiry / cancel)
  secrets.py       {{cred:NAME.field}} placeholders
  runner.py        credential substitution (host-bound) + tool execution
  verifier.py      action checks, expected_check evaluation, intent checks, LLM verify
  recovery.py      error classification, ladder L1–L4, loop detector
  goals.py         goals a finished plan surely missed (D50)
  text_calls.py    a tool call the model wrote as text (D51)
  summary.py       code-computed facts, number check, template fallback
  context.py       RunControl (cancel/pause), RunClock, RunContext (artifacts, data store)
  loop.py          AgentLoop.execute_run — the PLAN→…→REPORT state machine
  describe.py      plain-language action descriptions for approvals and reports
prompts/           versioned prompt templates (planner_v5, actor_v6, verify_v3, replan_v3, summary_v2);
                   PROMPT_VERSION agent-v10
templates/         report.md.j2, report.html.j2
alembic/           migration 0001 (spec DDL verbatim, incl. audit triggers), 0002 (evaluation repeats, D48)
```

## One turn of the loop

```
observe(page) ─► Observation (elements e1..eN, state_hash, budgeted)
     │
     ▼
actor.propose(plan, step, last 6 actions, observation) ─► ToolCall      (LLMGateway → Ollama)
     │                                     invalid ─► repair ≤2 ─► LLM_INVALID_OUTPUT
     ▼
validator.validate ─► policy.evaluate ─► (sensitive?) ApprovalGate.request_and_wait
     │                    blocked ─► action.blocked event, step fails
     ▼
assert_execution_permitted (BR-3) ─► runner.execute (placeholder substitution) ─► Tool
     │
     ▼
verifier.check_action ─► (step_done?) evaluate expected_check / intent / llm_verify
     │                    (auto_complete_steps: a passing intent check, or an expected_check
     │                     that turned true during the step, or a sign-in the site accepted (D38),
     │                     completes it without step_done)
     │
     ▼
recovery on failure: L1 retry → L2 re-observe + dismiss overlay → L3 alternative → L4 replan
```

Every transition publishes an event (`EventBus`), persisted to `run_events` with a per-run sequence
number, and security-relevant ones also write to the hash-chained `audit_log`.

## Data on disk

```
data/
  agentpilot.db          SQLite (WAL)
  secret.key             Fernet vault key (0600, never committed)
  session.secret         cookie signing key (if SESSION_SECRET unset)
  logs/agentpilot.log    JSON logs, rotating
  runs/<run_id>/         screenshots/, downloads/, exports/, report files
```

## Frontend layout (`frontend/src`)

```
api/client.ts        fetch wrapper with CSRF header and error envelope
hooks/               useAuth, useRunEvents (EventSource; de-duplicates by event id, invalidates queries)
lib/allowlist.ts     start-URL check mirroring the backend policy
pages/               AuthPage, NewTaskPage, RunsPage, RunDetailPage, ReportPage, ApprovalsPage
components/          AppShell (nav, pending-approval banner), RunStatusChip, PlanTimeline, ActionLog,
                     RunWidgets (browser view, limit meters, files), ApprovalDialog, SystemStatus
```

## Run lifecycle (Phase 2)

1. `POST /runs` stores the run as `QUEUED` and notifies the `RunManager`.
2. The single worker claims the oldest queued run with a conditional `UPDATE … WHERE status='QUEUED'`,
   so a run that was cancelled meanwhile is never started.
3. `AgentLoop.execute_run` publishes events; the `EventBus` persists them to `run_events` and fans them
   out to SSE subscribers. `GET /runs/{id}/events` subscribes first, then replays from `Last-Event-ID`,
   so no event is lost between replay and live.
4. Controls (`cancel`, `pause`, `resume`, approvals, plan review, clarification) signal the `RunControl`
   of the active run. These endpoints are `async def`: they must run on the event loop because asyncio
   primitives are not thread-safe. Cancel of a run stuck in a model call is forced after 3 s.
5. When the run ends, `on_finished` writes `report.json`, `report.md` and `report.html` as artifacts
   and publishes `report.ready`, which closes the SSE stream.
6. On start-up, runs left in an executing state fail with `SERVER_RESTARTED` and get a report.

## Docker Compose

`docker-compose.yml` builds three images: `backend` (Python 3.12 + Playwright Chromium, headless,
non-root, data in the `agentpilot-data` volume), `frontend` (static build served by nginx on 3000, which
proxies `/api` with buffering off for SSE) and `demo-site`. Ollama runs on the host and is reached via
`host.docker.internal`. All published ports bind to `127.0.0.1` unless `HOST` is set.
