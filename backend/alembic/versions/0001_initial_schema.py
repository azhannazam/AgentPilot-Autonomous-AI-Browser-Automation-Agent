"""Initial schema (spec 6.3).

The DDL is taken from the specification verbatim (CHECK constraints, indexes and the
append-only audit triggers included) so the database enforces the same invariants as the
code. All tables are created now, even those first used in later phases, to avoid
churn-only migrations.

Revision ID: 0001
Revises:
Create Date: 2026-12-11
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    """CREATE TABLE users (
  id            INTEGER PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name  TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('admin','operator','viewer')),
  is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  created_at    TEXT NOT NULL,
  last_login_at TEXT
)""",
    """CREATE TABLE credentials (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE,
  host_pattern TEXT NOT NULL,
  username_enc BLOB NOT NULL,
  secret_enc   BLOB NOT NULL,
  note         TEXT,
  created_by   INTEGER NOT NULL REFERENCES users(id),
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
)""",
    """CREATE TABLE allowed_domains (
  id           INTEGER PRIMARY KEY,
  host_pattern TEXT NOT NULL UNIQUE,
  note         TEXT,
  created_by   INTEGER REFERENCES users(id),
  created_at   TEXT NOT NULL
)""",
    """CREATE TABLE runs (
  id               INTEGER PRIMARY KEY,
  instruction      TEXT NOT NULL CHECK (length(instruction) BETWEEN 1 AND 2000),
  start_url        TEXT,
  credential_id    INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
  review_plan      INTEGER NOT NULL DEFAULT 0 CHECK (review_plan IN (0,1)),
  headless         INTEGER NOT NULL DEFAULT 1 CHECK (headless IN (0,1)),
  status           TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN (
                     'QUEUED','PLANNING','NEEDS_CLARIFICATION','AWAITING_PLAN_APPROVAL',
                     'RUNNING','AWAITING_APPROVAL','PAUSED',
                     'SUCCEEDED','FAILED','CANCELLED')),
  failure_code     TEXT,
  failure_message  TEXT,
  outcome_summary  TEXT,
  model_name       TEXT NOT NULL,
  prompt_version   TEXT NOT NULL,
  limits_json      TEXT NOT NULL,
  action_count     INTEGER NOT NULL DEFAULT 0,
  llm_call_count   INTEGER NOT NULL DEFAULT 0,
  retry_count      INTEGER NOT NULL DEFAULT 0,
  replan_count     INTEGER NOT NULL DEFAULT 0,
  parent_run_id    INTEGER REFERENCES runs(id) ON DELETE SET NULL,
  is_evaluation    INTEGER NOT NULL DEFAULT 0 CHECK (is_evaluation IN (0,1)),
  created_by       INTEGER NOT NULL REFERENCES users(id),
  created_at       TEXT NOT NULL,
  started_at       TEXT,
  finished_at      TEXT,
  CHECK (status NOT IN ('SUCCEEDED','FAILED','CANCELLED') OR finished_at IS NOT NULL),
  CHECK (status <> 'FAILED' OR failure_code IS NOT NULL)
)""",
    "CREATE INDEX ix_runs_status_created ON runs(status, created_at)",
    "CREATE INDEX ix_runs_created_by     ON runs(created_by, created_at)",
    """CREATE TABLE plans (
  id           INTEGER PRIMARY KEY,
  run_id       INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  version      INTEGER NOT NULL CHECK (version >= 1),
  reason       TEXT NOT NULL CHECK (reason IN ('INITIAL','REPLAN','USER_EDIT')),
  reason_detail TEXT,
  is_current   INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1)),
  created_at   TEXT NOT NULL,
  UNIQUE (run_id, version)
)""",
    """CREATE TABLE plan_steps (
  id               INTEGER PRIMARY KEY,
  plan_id          INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  run_id           INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  step_no          INTEGER NOT NULL CHECK (step_no >= 1),
  description      TEXT NOT NULL,
  success_criteria TEXT NOT NULL,
  expected_check_json TEXT,
  status           TEXT NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','FAILED','SKIPPED','SUPERSEDED')),
  result_note      TEXT,
  started_at       TEXT,
  finished_at      TEXT,
  UNIQUE (plan_id, step_no)
)""",
    "CREATE INDEX ix_plan_steps_run ON plan_steps(run_id, status)",
    """CREATE TABLE actions (
  id               INTEGER PRIMARY KEY,
  run_id           INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  plan_step_id     INTEGER REFERENCES plan_steps(id) ON DELETE SET NULL,
  seq              INTEGER NOT NULL CHECK (seq >= 1),
  tool_name        TEXT NOT NULL,
  args_json        TEXT NOT NULL,
  model_reasoning  TEXT,
  target_json      TEXT,
  url_before       TEXT,
  state_hash_before TEXT,
  status           TEXT NOT NULL CHECK (status IN (
                     'PROPOSED','INVALID','BLOCKED','AWAITING_APPROVAL','REJECTED',
                     'EXECUTING','SUCCEEDED','FAILED')),
  is_sensitive     INTEGER NOT NULL DEFAULT 0 CHECK (is_sensitive IN (0,1)),
  sensitivity_reasons_json TEXT,
  attempt          INTEGER NOT NULL DEFAULT 1,
  retry_of_action_id INTEGER REFERENCES actions(id),
  recovery_level   TEXT CHECK (recovery_level IN ('L1_RETRY','L2_REOBSERVE','L3_ALTERNATIVE','L4_REPLAN')),
  error_type       TEXT,
  error_message    TEXT,
  is_recoverable   INTEGER CHECK (is_recoverable IN (0,1)),
  result_json      TEXT,
  verification_json TEXT,
  url_after        TEXT,
  state_hash_after TEXT,
  duration_ms      INTEGER,
  created_at       TEXT NOT NULL,
  finished_at      TEXT,
  UNIQUE (run_id, seq)
)""",
    "CREATE INDEX ix_actions_run_step ON actions(run_id, plan_step_id)",
    "CREATE INDEX ix_actions_status   ON actions(run_id, status)",
    """CREATE TABLE approvals (
  id           INTEGER PRIMARY KEY,
  action_id    INTEGER NOT NULL UNIQUE REFERENCES actions(id) ON DELETE CASCADE,
  run_id       INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  status       TEXT NOT NULL DEFAULT 'PENDING'
               CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED')),
  screenshot_artifact_id INTEGER,
  requested_at TEXT NOT NULL,
  expires_at   TEXT NOT NULL,
  decided_by   INTEGER REFERENCES users(id),
  decided_at   TEXT,
  note         TEXT,
  CHECK (status IN ('PENDING','EXPIRED') OR decided_by IS NOT NULL)
)""",
    "CREATE INDEX ix_approvals_pending ON approvals(status, expires_at)",
    """CREATE TABLE artifacts (
  id          INTEGER PRIMARY KEY,
  run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  action_id   INTEGER REFERENCES actions(id) ON DELETE SET NULL,
  kind        TEXT NOT NULL CHECK (kind IN (
                'SCREENSHOT','ERROR_SCREENSHOT','APPROVAL_SCREENSHOT','CSV','DOWNLOAD',
                'EXTRACTED_DATA','REPORT_MD','REPORT_HTML','REPORT_JSON','TRACE')),
  name        TEXT NOT NULL,
  file_path   TEXT NOT NULL,
  mime_type   TEXT NOT NULL,
  size_bytes  INTEGER NOT NULL,
  sha256      TEXT NOT NULL,
  meta_json   TEXT,
  created_at  TEXT NOT NULL
)""",
    "CREATE INDEX ix_artifacts_run_kind ON artifacts(run_id, kind)",
    """CREATE TABLE llm_calls (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  action_id       INTEGER REFERENCES actions(id) ON DELETE SET NULL,
  purpose         TEXT NOT NULL CHECK (purpose IN ('PLAN','ACT','VERIFY','REPLAN','SUMMARISE','CLASSIFY')),
  model_name      TEXT NOT NULL,
  prompt_version  TEXT NOT NULL,
  request_json    TEXT NOT NULL,
  response_json   TEXT,
  status          TEXT NOT NULL CHECK (status IN ('OK','INVALID_OUTPUT','TIMEOUT','ERROR')),
  prompt_tokens   INTEGER,
  completion_tokens INTEGER,
  duration_ms     INTEGER,
  created_at      TEXT NOT NULL
)""",
    "CREATE INDEX ix_llm_calls_run ON llm_calls(run_id, created_at)",
    """CREATE TABLE run_events (
  id          INTEGER PRIMARY KEY,
  run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  seq         INTEGER NOT NULL,
  event_type  TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE (run_id, seq)
)""",
    """CREATE TABLE audit_log (
  id            INTEGER PRIMARY KEY,
  occurred_at   TEXT NOT NULL,
  actor_type    TEXT NOT NULL CHECK (actor_type IN ('USER','SYSTEM','AGENT')),
  actor_user_id INTEGER REFERENCES users(id),
  action        TEXT NOT NULL,
  entity_type   TEXT NOT NULL,
  entity_id     INTEGER,
  run_id        INTEGER,
  detail_json   TEXT,
  prev_hash     TEXT NOT NULL,
  entry_hash    TEXT NOT NULL UNIQUE
)""",
    "CREATE INDEX ix_audit_run  ON audit_log(run_id, occurred_at)",
    "CREATE INDEX ix_audit_time ON audit_log(occurred_at)",
    """CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
    """CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
    """CREATE TABLE eval_suite_runs (
  id            INTEGER PRIMARY KEY,
  suite_name    TEXT NOT NULL,
  suite_version TEXT NOT NULL,
  model_name    TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  git_commit    TEXT,
  status        TEXT NOT NULL CHECK (status IN ('RUNNING','SUCCEEDED','FAILED')),
  metrics_json  TEXT,
  started_at    TEXT NOT NULL,
  finished_at   TEXT
)""",
    """CREATE TABLE eval_task_results (
  id               INTEGER PRIMARY KEY,
  eval_suite_run_id INTEGER NOT NULL REFERENCES eval_suite_runs(id) ON DELETE CASCADE,
  task_key         TEXT NOT NULL,
  chaos_mode       TEXT NOT NULL DEFAULT 'none',
  run_id           INTEGER REFERENCES runs(id) ON DELETE SET NULL,
  passed           INTEGER NOT NULL CHECK (passed IN (0,1)),
  checks_json      TEXT NOT NULL,
  actions          INTEGER, retries INTEGER, replans INTEGER, duration_ms INTEGER,
  UNIQUE (eval_suite_run_id, task_key, chaos_mode)
)""",
    """CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(id),
  updated_at TEXT NOT NULL
)""",
]

TABLES = [
    "settings", "eval_task_results", "eval_suite_runs", "audit_log", "run_events", "llm_calls",
    "artifacts", "approvals", "actions", "plan_steps", "plans", "runs", "allowed_domains",
    "credentials", "users",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
    for t in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {t}")
