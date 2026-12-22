"""Column types for text that comes from pages, tools or the model: they redact secrets on every write (BR-4), so no
code path can store one by forgetting to."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from app.redaction import redact, redact_obj


class SafeText(TypeDecorator[str]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return redact(value) if isinstance(value, str) else value


class SafeJson(TypeDecorator[str]):
    """JSON text. Values are redacted one by one, so that the result is still valid JSON."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            return json.dumps(redact_obj(json.loads(value)), ensure_ascii=False)
        except ValueError:
            return redact(value)
