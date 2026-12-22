"""One result per task, chaos mode and repeat (D48).

The specification's table (6.3) allows one result per task and chaos mode in a suite, but 13.6 repeats every task
N times. The second result of a task was refused by the database, which ended the suite. SQLite cannot change a
constraint in place, so the table is copied; nothing references it.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

COLUMNS = "id, eval_suite_run_id, task_key, chaos_mode, run_id, passed, checks_json, actions, retries, replans, duration_ms"


def _rebuild(extra_column: str, key: str) -> None:
    # Python's sqlite3 does not start a transaction for CREATE or DROP: without this, a failure or a power cut halfway
    # would leave a half-copied table behind.
    if not op.get_bind().connection.dbapi_connection.in_transaction:
        op.execute("BEGIN IMMEDIATE")
    op.execute(f"""CREATE TABLE eval_task_results_new (
  id               INTEGER PRIMARY KEY,
  eval_suite_run_id INTEGER NOT NULL REFERENCES eval_suite_runs(id) ON DELETE CASCADE,
  task_key         TEXT NOT NULL,
  chaos_mode       TEXT NOT NULL DEFAULT 'none',{extra_column}
  run_id           INTEGER REFERENCES runs(id) ON DELETE SET NULL,
  passed           INTEGER NOT NULL CHECK (passed IN (0,1)),
  checks_json      TEXT NOT NULL,
  actions          INTEGER, retries INTEGER, replans INTEGER, duration_ms INTEGER,
  UNIQUE ({key})
)""")
    op.execute(f"INSERT INTO eval_task_results_new ({COLUMNS}) SELECT {COLUMNS} FROM eval_task_results")
    op.execute("DROP TABLE eval_task_results")
    op.execute("ALTER TABLE eval_task_results_new RENAME TO eval_task_results")


def upgrade() -> None:
    _rebuild("\n  repeat_no        INTEGER NOT NULL DEFAULT 1 CHECK (repeat_no >= 1),",
             "eval_suite_run_id, task_key, chaos_mode, repeat_no")


def downgrade() -> None:
    # Fails, and changes nothing, when a suite with repeats is stored: its results do not fit the old table.
    _rebuild("", "eval_suite_run_id, task_key, chaos_mode")
