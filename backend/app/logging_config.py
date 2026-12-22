"""Structured JSON logging (spec 11.3): stdout + rotating file, with redaction.

Context fields ``run_id``, ``step_no`` and ``action_seq`` are carried in context variables
so every log line written while an action runs is tagged automatically.
"""

from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Any

from app.redaction import redact, redact_obj
from app.timeutil import now_iso

run_id_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("run_id", default=None)
step_no_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("step_no", default=None)
action_seq_var: contextvars.ContextVar[int | None] = contextvars.ContextVar("action_seq", default=None)

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": now_iso(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, var in (("run_id", run_id_var), ("step_no", step_no_var), ("action_seq", action_seq_var)):
            v = var.get()
            if v is not None:
                payload[key] = v
        for k, v in record.__dict__.items():
            if k not in _RESERVED and not k.startswith("_"):
                payload[k] = v
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Redact the values before JSON encoding: escaping (quotes, backslashes, newlines) would otherwise
        # hide a secret from the matcher (QA finding, Phase 1). Redact the encoded text again as a backstop.
        return redact(json.dumps(redact_obj(json.loads(json.dumps(payload, default=str))), ensure_ascii=False))


_configured = False


def configure_logging(level: str, log_dir: Path) -> None:
    global _configured
    if _configured:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level.upper())
    fmt = JsonFormatter()
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "agentpilot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.handlers = [stream, file_handler]
    for noisy in ("httpx", "httpcore", "asyncio", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True
