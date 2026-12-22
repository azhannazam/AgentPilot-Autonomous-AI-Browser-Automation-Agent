# AgentPilot — Project Understanding

Source of truth: `Project_2_Technical_Specification.md` (19 sections). This document records how that
specification was understood before and during Phase 1. Where the implementation deviates, see
`technical-design.md` § Deviations.

## 1. What the project does

AgentPilot is a self-hosted, local-only web application. A user types a natural-language browser task
("log in to the demo site, find all pending orders, export them to CSV and summarise them"). An AI agent
backed by a **local** LLM (Ollama, default `qwen2.5:7b`) plans the task, drives a real Chromium browser
through Playwright, verifies every step, asks a human before sensitive actions, recovers from failures,
and produces an auditable report with screenshots, extracted data and a summary.

It is not a scripted RPA tool and not a chat wrapper. The LLM only *proposes* the next tool call;
deterministic code validates it, applies the security policy, asks for approval where required,
executes it, and verifies the outcome.

## 2. Architecture

```
Browser UI (React/Vite)  ──HTTP/SSE──>  FastAPI backend ──> SQLite (WAL)
                                            │
                                            ├─ Agent loop (per run, asyncio task)
                                            │    ├─ Planner / Actor / Verifier  ──> LLM gateway ──> Ollama
                                            │    ├─ Observer (injected JS, accessibility snapshot)
                                            │    ├─ Validator → Policy → Approval gate → Runner → Tools
                                            │    └─ Recovery ladder, loop detector, limits
                                            ├─ Playwright Chromium (one isolated context per run)
                                            ├─ Vault (Fernet), audit log (hash chain), event bus
                                            └─ Artifacts on disk: data/runs/<run_id>/...
Demo site (FastAPI + Jinja2, port 8080) — deterministic target with chaos modes
```

Details: `architecture.md`.

## 3. Technologies

| Area | Choice |
|---|---|
| Backend | Python 3.11+ (dev venv 3.12), FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| DB | SQLite (WAL, foreign keys, busy_timeout) via SQLAlchemy 2.0, Alembic migrations |
| Browser | Playwright (async, Chromium) |
| LLM | Ollama `/api/chat` — native tool calling, JSON-schema `format` fallback |
| Security | argon2id passwords, Fernet credential vault, signed session cookie, CSRF header |
| Frontend | React 18, TypeScript, Vite 5, Tailwind 3, React Router 6, TanStack Query 5 |
| Tests | pytest, pytest-asyncio, Vitest, React Testing Library |
| Quality | Ruff, mypy, ESLint 9, Prettier, gitleaks (CI) |

No LangChain / LangGraph / agent frameworks (spec requirement; see `technical-design.md`).

## 4. Agent lifecycle

`QUEUED → PLANNING → (AWAITING_PLAN_APPROVAL) → RUNNING ⇄ (WAITING_APPROVAL | PAUSED | WAITING_USER)
→ SUCCEEDED | FAILED | CANCELLED | LIMIT_REACHED`

Per step, the loop runs:

1. **PLAN**: the planner produces a 3–12 step JSON plan with an `expected_check` per step; replans happen on step failure.
2. **OBSERVE**: an injected script gives an accessibility snapshot with stable `e<N>` element ids. The result is budget-trimmed and hashed.
3. **DECIDE**: the actor LLM proposes exactly one tool call.
4. **VALIDATE**: schema, element existence and role compatibility checks. Invalid output gets up to 2 repairs.
5. **POLICY**: domain allow-list, blocked schemes, sensitivity rules and limits.
6. **APPROVE**: a human approval gate for sensitive actions. `assert_execution_permitted` is the single choke point.
7. **EXECUTE**: the runner substitutes `{{cred:…}}` placeholders only for matching hosts, then calls the tool.
8. **VERIFY**: the action-level check, then the step `expected_check`, built-in intent checks or LLM verification.
9. **RECOVER**: L1 retry, L2 re-observe and dismiss overlays, L3 alternative action, L4 replan. A loop detector also runs.
10. **REPORT**: a code-computed facts summary (number-checked LLM prose or a template fallback), plus artifacts and the audit trail.

## 5. Database architecture

There are 15 tables, created by migration `0001_initial_schema` (verbatim spec DDL):

- `users`
- `credentials`
- `allowed_domains`
- `settings`
- `runs`
- `plans`
- `plan_steps`
- `actions`
- `approvals`
- `artifacts`
- `llm_calls`
- `run_events`
- `audit_log`
- `eval_suite_runs`
- `eval_task_results`

Key properties:

- **WAL mode**, with a bounded retry on `SQLITE_BUSY`.
- **`audit_log` is append-only**, enforced by triggers. Each row also carries `prev_hash`/`row_hash` (a SHA-256 chain), checked by `services/audit.verify_chain`.
- **`run_events`** stores a per-run monotonic `seq`. This allows SSE replay via `Last-Event-ID` (Phase 2).
- **Secrets never reach the DB in plaintext.** Credentials are Fernet-encrypted, and `llm_calls`, events and errors pass through `redact()`.

## 6. Backend vs frontend responsibilities

**Backend** owns everything that matters for safety and correctness:

- authentication and roles
- the agent loop and policy
- approvals and the vault
- persistence and artifacts
- reports, and the API envelope `{error:{code,message,details}}`

**Frontend** is a thin client:

- setup and login
- the new-task form
- run history
- the live run view (SSE)
- approval dialogs
- admin pages

The frontend never holds secrets and never makes policy decisions.

## 7. Security and approval system

- **Local-only by default.** It binds to 127.0.0.1, with phone access opt-in per the spec's phone-access section. There are no cloud calls.
- **Domain allow-list.** It applies to every navigation, including popups and redirects; these are blocked at the Playwright route layer. Pattern syntax is `host[:port]` or `*.domain`, and wildcards never match IP literals.
- **Sensitive actions need human approval.** These are credential entry, destructive keywords, form submit, dialog accept, downloads, model-flagged actions, and first visits to new hosts. Approval for credential entry is asked once per run per credential set. Approvals expire.
- **Credentials.** The LLM only sees placeholders. Substitution happens at execution time, and only on hosts the credential is bound to. Screenshots mask password inputs.
- **Prompt injection.** Page text is data. The tool set is closed, and policy is enforced in code, not in prompts.

Full detail: `safety.md`.

## 8. Development roadmap (spec § 17)

| Phase | Scope | Milestone |
|---|---|---|
| 1 | Foundation: repo, config, DB, auth, demo site, browser, observer, tools, Ollama, planner, scripted LLM | M1: scripted LLM completes the reference scenario; the real model produces a valid plan |
| 2 | Run manager/worker, SSE, approvals/cancel/pause API, reports, core UI, Docker Compose | M2: an end-to-end run from the UI with approvals |
| 3 | Remaining tools, recovery hardening, chaos modes, admin UI, clarifications | M3: chaos scenarios recover |
| 4 | Evaluation harness, suites, metrics | M4: evaluation report |
| 5 | Polish, docs, phone access, demo video | M5: portfolio-ready |

## 9. Hardest components

1. **Observer stability.** It needs stable element ids across re-renders and navigation races ("execution context destroyed"), within a token budget a 7B model can use.
2. **Verification.** Deciding that a step *actually* succeeded, without trusting the model's own claim.
3. **Recovery.** Bounded retries that don't loop, plus replanning that keeps progress.
4. **Small-model reliability.** A 7B CPU model gives short plans, wrong checks and slow responses (100–150 s per call on CPU). Output validation, repair and deterministic fallbacks carry most of the weight.
5. **Secret hygiene.** Secrets must stay out of prompts, logs, events, screenshots, DB rows and reports.

## 10. Missing or ambiguous information (and the decision taken)

| Gap | Decision |
|---|---|
| Exact allow-list port semantics | A pattern without a port matches default ports only |
| Whether keyword "sign" in "Sign in" counts as destructive | No: benign phrases are stripped first (documented deviation) |
| Whether GET forms are "form submit" sensitive | GET search/filter forms are not sensitive; POST forms are |
| Hardware for timing targets | CPU-only dev machine: real-model latency exceeds spec targets; recorded, not hidden |
| Scripted LLM location | `backend/app/agent/llm/scripted.py` (runtime-selectable), scenarios in `tests/fakes/` |
| Extra settings not in spec § 6.4 | `approve_credentials_once_per_run`, per-rule `sensitive_rules` switches, `download_sensitive_on_demo_host` |
