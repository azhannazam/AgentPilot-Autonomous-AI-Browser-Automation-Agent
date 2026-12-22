"""Runtime settings stored in the ``settings`` table (spec 6.4)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Setting
from app.timeutil import now_iso

DEFAULT_SENSITIVE_KEYWORDS = [
    "delete", "remove", "cancel order", "pay", "purchase", "buy", "checkout", "place order",
    "confirm", "submit", "send", "transfer", "approve", "reject", "sign", "unsubscribe",
    "deactivate", "close account", "erase", "destroy", "wipe", "submission",
]

DEFAULTS: dict[str, Any] = {
    "max_actions_per_run": 40,
    "max_llm_calls_per_run": 100,
    "max_run_seconds": 900,
    "action_timeout_ms": 15000,
    "navigation_timeout_ms": 30000,
    "max_retries_per_action": 2,
    "max_alternatives_per_step": 2,
    "max_replans_per_run": 3,
    "loop_repeat_threshold": 3,
    "approval_timeout_seconds": 600,
    "observation_token_budget": 3000,
    "screenshot_every_action": True,
    "record_trace": False,
    "sensitive_keywords": DEFAULT_SENSITIVE_KEYWORDS,
    # Design note in spec 10.1 / Q5.
    "approve_credentials_once_per_run": True,
    # Per-rule switches for the sensitivity policy (spec 9.6: "keyword list and per-rule switches").
    "sensitive_rules": {
        "CREDENTIAL_ENTRY": True,
        "DESTRUCTIVE_KEYWORD": True,
        "FORM_SUBMIT": True,
        "DIALOG_ACCEPT": True,
        "DOWNLOAD": True,
        "MODEL_FLAGGED": True,
        "FIRST_VISIT_NEW_HOST": True,
    },
    # DOWNLOAD rule is off for the demo host by default (spec 9.6).
    "download_sensitive_on_demo_host": False,
    # Deviation D11: complete a step as soon as its deterministic check turns true after an action,
    # without waiting for the model to call step_done (saves one LLM call per step).
    "auto_complete_steps": True,
    # Spec 12.5: delete finished runs (and their files) this many days after they end; 0 keeps everything.
    "run_retention_days": 0,
}

# Keys that make up the per-run limits snapshot (runs.limits_json).
LIMIT_KEYS = (
    "max_actions_per_run", "max_llm_calls_per_run", "max_run_seconds", "action_timeout_ms",
    "navigation_timeout_ms", "max_retries_per_action", "max_alternatives_per_step",
    "max_replans_per_run", "loop_repeat_threshold", "approval_timeout_seconds",
    "observation_token_budget",
)


def get_all(session: Session) -> dict[str, Any]:
    values = dict(DEFAULTS)
    for row in session.scalars(select(Setting)):
        values[row.key] = json.loads(row.value_json)
    return values


# Inclusive bounds for numeric settings; anything outside is rejected.
BOUNDS: dict[str, tuple[int, int]] = {
    "max_actions_per_run": (1, 500), "max_llm_calls_per_run": (1, 1000), "max_run_seconds": (30, 86400),
    "action_timeout_ms": (1000, 120000), "navigation_timeout_ms": (1000, 300000),
    "max_retries_per_action": (0, 5), "max_alternatives_per_step": (0, 5), "max_replans_per_run": (0, 10),
    "loop_repeat_threshold": (2, 10), "approval_timeout_seconds": (30, 86400),
    "observation_token_budget": (500, 16000), "run_retention_days": (0, 3650),
}


def validate_updates(updates: dict[str, Any]) -> None:
    """Type- and range-check admin updates against DEFAULTS. Raises ValueError with a readable message."""
    unknown = set(updates) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    for key, value in updates.items():
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false.")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be a whole number.")
            lo, hi = BOUNDS.get(key, (0, 10**9))
            if not lo <= value <= hi:
                raise ValueError(f"{key} must be between {lo} and {hi}.")
        elif isinstance(default, list):
            if not isinstance(value, list) or not all(isinstance(v, str) and 0 < len(v.strip()) <= 60
                                                      for v in value) or len(value) > 200:
                raise ValueError(f"{key} must be a list of up to 200 short phrases.")
        elif isinstance(default, dict):
            if not isinstance(value, dict) or set(value) - set(default) or \
                    not all(isinstance(v, bool) for v in value.values()):
                raise ValueError(f"{key} must map {', '.join(default)} to true/false.")


def set_values(session: Session, updates: dict[str, Any], user_id: int | None) -> dict[str, Any]:
    validate_updates(updates)
    if isinstance(updates.get("sensitive_rules"), dict):  # partial update of the rule switches
        updates = {**updates, "sensitive_rules": {**get_all(session)["sensitive_rules"],
                                                  **updates["sensitive_rules"]}}
    ts = now_iso()
    for key, value in updates.items():
        row = session.get(Setting, key)
        if row is None:
            session.add(Setting(key=key, value_json=json.dumps(value), updated_by=user_id, updated_at=ts))
        else:
            row.value_json = json.dumps(value)
            row.updated_by = user_id
            row.updated_at = ts
    session.flush()
    return get_all(session)


def limits_snapshot(values: dict[str, Any]) -> dict[str, Any]:
    return {k: values[k] for k in LIMIT_KEYS}
