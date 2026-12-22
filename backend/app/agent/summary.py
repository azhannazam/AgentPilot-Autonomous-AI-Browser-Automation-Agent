"""Fact computation and number-checked summaries (spec 9.9, FR-EX-6).

The model interprets and words; code counts. Facts are computed first; the model receives
them plus up to 30 sample rows and writes 2-5 sentences. Every number in the text must
appear in the facts (after normalisation), otherwise one regeneration is attempted and then
a deterministic template is used.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

NUM_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w])")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
ID_LIKE_RE = re.compile(r"\b[A-Z]{1,5}-\d+\b")  # e.g. ORD-1002, C-001 (identifiers, not quantities)


def _to_decimal(value: str) -> Decimal | None:
    v = value.strip().replace(",", "")
    v = re.sub(r"^[^\d\-.]+", "", v)  # leading currency symbols
    if not v or not re.fullmatch(r"-?\d+(\.\d+)?", v):
        return None
    try:
        return Decimal(v)
    except InvalidOperation:  # pragma: no cover
        return None


def _decimal_places(d: Decimal) -> int:
    exp = d.as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def _to_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def compute_facts(columns: list[str], rows: list[dict[str, str]]) -> dict[str, Any]:
    facts: dict[str, Any] = {"row_count": len(rows), "columns": columns, "numeric": {}, "dates": {},
                             "top_values": {}}
    for col in columns:
        values = [str(r.get(col, "")).strip() for r in rows]
        non_empty = [v for v in values if v]
        if not non_empty:
            continue
        nums = [_to_decimal(v) for v in non_empty]
        if all(n is not None for n in nums) and not all(ID_LIKE_RE.fullmatch(v) for v in non_empty):
            ds = [n for n in nums if n is not None]
            places = max(_decimal_places(n) for n in ds)
            q = Decimal(1).scaleb(-places) if places > 0 else Decimal(1)
            total = sum(ds, Decimal(0))
            facts["numeric"][col] = {
                "sum": str(total.quantize(q)), "min": str(min(ds).quantize(q)), "max": str(max(ds).quantize(q)),
                "mean": str((total / len(ds)).quantize(Decimal("0.01"))), "count": len(ds),
            }
            continue
        dates = [_to_date(v) for v in non_empty]
        if all(d is not None for d in dates):
            dd = [d for d in dates if d is not None]
            facts["dates"][col] = {"min": min(dd).isoformat(), "max": max(dd).isoformat()}
            continue
        distinct = Counter(non_empty)
        if len(distinct) <= 10:
            facts["top_values"][col] = dict(distinct.most_common(5))
    return facts


def _norm_number(s: str) -> str:
    d = _to_decimal(s)
    if d is None:
        return s
    d = d.normalize()
    return format(d, "f")


def allowed_numbers(facts: dict[str, Any]) -> tuple[set[str], set[str]]:
    nums: set[str] = {_norm_number(str(facts.get("row_count", 0)))}
    dates: set[str] = set()
    for stats in facts.get("numeric", {}).values():
        for k in ("sum", "min", "max", "mean", "count"):
            nums.add(_norm_number(str(stats[k])))
    for stats in facts.get("dates", {}).values():
        dates.update({stats["min"], stats["max"]})
    for counts in facts.get("top_values", {}).values():
        nums.update(_norm_number(str(c)) for c in counts.values())
    nums.add(str(len(facts.get("columns", []))))
    return nums, dates


def check_numbers(text: str, facts: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return (ok, offending_numbers). Identifiers such as ORD-1002 are not quantities."""
    nums, dates = allowed_numbers(facts)
    bad: list[str] = []
    for d in DATE_RE.findall(text):
        if d not in dates:
            bad.append(d)
    stripped = DATE_RE.sub(" ", text)
    stripped = ID_LIKE_RE.sub(" ", stripped)
    for m in NUM_RE.findall(stripped):
        if _norm_number(m) not in nums:
            bad.append(m)
    return (not bad), bad


def template_summary(facts: dict[str, Any], focus: str | None = None) -> str:
    parts = [f"The dataset contains {facts['row_count']} rows."]
    for col, s in facts.get("numeric", {}).items():
        parts.append(f"{col}: total {s['sum']}, smallest {s['min']}, largest {s['max']}.")
    for col, s in facts.get("dates", {}).items():
        parts.append(f"{col} ranges from {s['min']} to {s['max']}.")
    for col, counts in facts.get("top_values", {}).items():
        if len(counts) > 1:
            listed = ", ".join(f"{k} ({v})" for k, v in counts.items())
            parts.append(f"{col} values: {listed}.")
    return " ".join(parts)


def brief_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Compact facts for the report's computed_facts (spec 7.3)."""
    out: dict[str, Any] = {"rows": facts["row_count"]}
    for col, s in facts.get("numeric", {}).items():
        key = re.sub(r"[^a-z0-9]+", "_", col.lower()).strip("_")
        out[f"sum_{key}"] = s["sum"]
    for col, s in facts.get("dates", {}).items():
        key = re.sub(r"[^a-z0-9]+", "_", col.lower()).strip("_")
        out[f"min_{key}"] = s["min"]
        out[f"max_{key}"] = s["max"]
    return out
