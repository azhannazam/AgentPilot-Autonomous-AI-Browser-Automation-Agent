"""End-state checks for evaluation runs. Ground truth comes from the demo site (``GET /__state``), never from
the model: a run passes only when what is on disk and on the site matches."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

NUMBER_RE = re.compile(r"^-?\d+(\.\d+)?$")


def facts(state: dict[str, Any]) -> dict[str, Any]:
    """Named facts for ``{...}`` placeholders in task checks, from a demo-site state snapshot."""
    orders = state["orders"]
    customers = state["customers"]
    pending = [o for o in orders if o["Status"] == "Pending"]
    top = max(customers, key=lambda c: Decimal(c["order_total"]))
    return {
        "pending_count": len(pending),
        "pending_total": f"{sum((Decimal(o['Total']) for o in pending), Decimal(0)):.2f}",
        "shipped_count": sum(1 for o in orders if o["Status"] == "Shipped"),
        "cancelled_count": sum(1 for o in orders if o["Status"] == "Cancelled"),
        "order_count": len(orders),
        "customer_count": len(customers),
        "top_customer": top,
        "orders": {o["Order ID"]: o for o in orders},
        "customers_by_name": {c["name"]: c for c in customers},
        # Candidate lists for ``first_among`` (the first one mentioned must be the answer).
        "customer_names": [c["name"] for c in customers],
        "customer_emails": [c["email"] for c in customers],
        "statuses": sorted({o["Status"] for o in orders}),
    }


@dataclass
class Evidence:
    """Everything a check may look at for one finished run."""

    status: str
    failure_code: str | None
    outcome: str
    action_count: int
    csv_files: list[Path]
    approval_reasons: list[list[str]]
    approval_pages: list[str]  # the page each of those requests was made on
    pages: list[str]  # every page an action ended on
    clarification_asked: bool
    before: dict[str, Any]
    after: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"check": self.name, "passed": self.passed, "detail": self.detail}


def _fill(template: str, f: dict[str, Any]) -> str:
    return str(template).format_map(f)


_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())} | {"thirty": "30", "forty": "40", "fifty": "50"}
_NUMBER_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b")


def _norm_text(s: str) -> str:
    """Lower case, one space between words; a line break is a clause break (markdown lists); thousands separators,
    number words ("sixteen") and the US spelling "canceled" are normalised (QA C1/C2, Phase 4 third check)."""
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)  # 2,474.28 -> 2474.28
    s = re.sub(r"[ \t]*[\r\n]+\s*", " ; ", s.strip())
    s = re.sub(r"\s+", " ", s).lower()
    s = _NUMBER_WORD_RE.sub(lambda m: _NUMBER_WORDS[m.group()], s)
    return re.sub(r"\bcanceled\b", "cancelled", s)


# A standalone number: not part of an identifier such as ORD-1013 or a word such as v2.
_NUM_RE = re.compile(r"(?<![\w.#-])\d+(?:\.\d+)?(?![\w]|\.\d)")


def _num(s: str) -> Decimal | None:
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def text_contains(haystack: str, value: str) -> bool:
    """Numbers compare by value (410.2 equals 410.20, 2,474.28 equals 2474.28) and must stand alone ("15" does not
    match "2015" or ORD-1015). Words match whole words. Anything else is a substring (emails)."""
    h, v = _norm_text(haystack), _norm_text(value).strip()
    if NUMBER_RE.match(v):
        want = _num(v)
        return any(_num(m.group()) == want for m in _NUM_RE.finditer(h))
    if re.match(r"^[\w ]+$", v):
        return re.search(rf"(?<!\w){re.escape(v)}(?!\w)", h) is not None
    return v in h


# Tokens for number binding: identifiers (ord-1013) are words, not numbers; clause breaks stop a binding.
# "#1002", "page 1", "step 3" are labels, not quantities (QA C1, Phase 4 third check).
_TOKEN_RE = re.compile(r"#\d+|(?:page|step|row|line|item|no|number|attempt)\s\d+|[a-z]+-\d[\w-]*|\d+(?:\.\d+)?"
                       r"|[a-z]+|[,;!?()]|\.(?!\d)")
# A number followed by one of these counts something else ("it took 7 steps").
_UNIT_WORDS = {"step", "steps", "action", "actions", "second", "seconds", "minute", "minutes", "attempt",
               "attempts", "click", "clicks", "page", "pages", "try", "tries", "time", "times", "tool", "tools"}
_BREAKS = {",", ";", "!", "?", "(", ")", "."}
HEDGE_LIMIT = 15  # a summary listing more distinct whole numbers than this is hedging, not answering


def _scan(tokens: list[str], i: int, step: int, integer: bool, window: int | None) -> tuple[int, str] | None:
    j, words = i + step, 0
    while 0 <= j < len(tokens) and (window is None or words < window):
        t = tokens[j]
        if t in _BREAKS:
            return None
        words += 1
        if t[0].isdigit() and (t.isdigit() or not integer):
            return words, t
        j += step
    return None


def _clause(tokens: list[str], i: int) -> list[str]:
    a = i
    while a > 0 and tokens[a - 1] not in _BREAKS:
        a -= 1
    b = i
    while b + 1 < len(tokens) and tokens[b + 1] not in _BREAKS:
        b += 1
    return tokens[a:b + 1]


def _bound_numbers(tokens: list[str], i: int, integer: bool, window: int = 4) -> list[str]:
    """The number a word is stated with: the nearest one within ``window`` words in the same clause, else the
    nearest one anywhere in that clause ("16 of the orders have now been shipped"). A tie between a number before
    and one after is settled by how the clause is written: "Shipped 15 Pending 7" ends with a number, so labels
    come first; "16 shipped 15 pending" starts with one, so numbers come first (QA C1/C2, Phase 4 third check)."""
    found = [f for f in (_scan(tokens, i, -1, integer, window), _scan(tokens, i, 1, integer, window)) if f]
    if not found:
        found = [f for f in (_scan(tokens, i, -1, integer, None), _scan(tokens, i, 1, integer, None)) if f]
    if not found:
        return []
    best = min(d for d, _ in found)
    if len(found) == 2 and found[0][0] == found[1][0]:
        clause = _clause(tokens, i)
        if clause[-1][0].isdigit() and not clause[0][0].isdigit():
            return [found[1][1]]  # label first: the number after the word
        if clause[0][0].isdigit() and not clause[-1][0].isdigit():
            return [found[0][1]]  # number first: the number before the word
    return [t for d, t in found if d == best]


def _mark_totals(tokens: list[str]) -> list[str]:
    """In "7 out of 30", "15 of 30" or "15 of the 30 orders" the second number is the whole, not the count: it
    becomes a label (QA C3, Phase 4 fourth check)."""
    out = list(tokens)
    for k, t in enumerate(tokens):
        if t != "of" or k == 0:
            continue
        j = k + 1 + (k + 1 < len(tokens) and tokens[k + 1] in ("the", "all"))
        if j >= len(tokens) or not tokens[j].isdigit():
            continue
        prev = tokens[k - 1]
        if prev == "out" or prev[0].isdigit():
            out[j] = "of-" + tokens[j]
    return out


def number_claim_ok(text: str, value: str, keyword: str) -> bool:
    """No number other than ``value`` is stated for ``keyword`` ("16 shipped" fails a check for 15 shipped). A
    summary that does not use the word at all is judged on ``value`` appearing, but not as a count of something
    else ("it took 7 steps"); see QA findings M4 and N3, Phase 4: the template summary says "7 rows"."""
    tokens = _mark_totals(_TOKEN_RE.findall(_norm_text(text)))
    want, integer, kw = _num(value), value.isdigit(), keyword.lower()
    hits = [i for i, tok in enumerate(tokens) if tok.startswith(kw)]
    if not hits:
        return any(_num(t) == want and (k + 1 >= len(tokens) or tokens[k + 1] not in _UNIT_WORDS)
                   for k, t in enumerate(tokens) if t[0].isdigit())
    return all(_num(t) == want for i in hits for t in _bound_numbers(tokens, i, integer))


def _hedged(text: str) -> bool:
    ints = {m.group() for m in _NUM_RE.finditer(_norm_text(text)) if m.group().isdigit()}
    return len(ints) > HEDGE_LIMIT


def _first_position(text: str, value: str) -> int | None:
    h, v = _norm_text(text), _norm_text(value).strip()
    m = re.search(rf"(?<!\w){re.escape(v)}(?!\w)", h) if re.match(r"^[\w ]+$", v) else None
    if m:
        return m.start()
    i = h.find(v) if not re.match(r"^[\w ]+$", v) else -1
    return i if i >= 0 else None


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _chosen(text: str, candidates: list[str], anchors: list[str] | None) -> str | None:
    """The candidate a summary gives as the answer: the first one mentioned, or with ``anchors`` ("highest",
    "top") the one nearest to the first anchor word, preferring the same sentence and the same comma clause
    ("After checking from Ava Archer onwards, the highest total belongs to Chloe Okafor" gives Chloe Okafor -
    QA C1, Phase 4 third check)."""
    h = _norm_text(text)
    hits = [(p, c) for c in candidates if (p := _first_position(text, c)) is not None]
    if not hits:
        return None
    anchor_at = None
    for a in anchors or []:
        m = re.search(rf"(?<!\w){re.escape(a.lower())}", h)
        if m and (anchor_at is None or m.start() < anchor_at):
            anchor_at = m.start()
    if anchor_at is None:
        return min(hits)[1]

    def cost(pos: int, cand: str) -> tuple[int, int, int]:
        if pos > anchor_at:
            between = h[anchor_at:pos]
        else:
            between = h[pos + len(_norm_text(cand)):anchor_at]
        return (len(re.findall(r"[.;!?]", between)), between.count(","), len(between))

    return min(hits, key=lambda pc: cost(*pc))[1]


def summary_contains(ev: Evidence, check: dict[str, Any], f: dict[str, Any]) -> CheckResult:
    """``values``: strings or ``{value, near}``; each must appear. ``near``: no other number may be stated for that
    word. ``first_among``: a fact holding the list of candidates (customer names, statuses, emails); the first
    candidate the summary mentions (after ``after``, if given) must be the answer, so "Ava Archer is the top
    customer; Chloe Okafor has 2384.22" fails while "Chloe Okafor has the highest total, ahead of Ava Archer"
    passes. Summaries listing many numbers fail as hedged."""
    specs = [v if isinstance(v, dict) else {"value": v} for v in check["values"]]
    values = [_fill(sp["value"], f) for sp in specs]
    text = ev.outcome or ""
    problems = [v for v in values if not text_contains(text, v)]
    for sp, v in zip(specs, values, strict=True):
        if "near" in sp and v not in problems and not number_claim_ok(text, v, sp["near"]):
            problems.append(f"{v} (another number is given for '{sp['near']}')")
    if _hedged(text):
        problems.append("the summary lists too many numbers to be an answer")
    if not problems and check.get("first_among"):
        candidates = list(f.get(check["first_among"], []))
        scope = text
        if check.get("after"):
            pos = _first_position(text, _fill(check["after"], f))
            scope = text if pos is None else _norm_text(text)[pos:]
        for v in (x for x in values if x in candidates):
            pool = list(candidates)
            if "@" in v:  # any email-shaped string is a candidate, not only the customers' (QA C2, third check)
                pool += [m for m in _EMAIL_RE.findall(scope) if m.lower() not in {c.lower() for c in pool}]
            chosen = _chosen(scope, pool, check.get("anchor"))
            if chosen is None or chosen.lower() != v.lower():
                problems.append(f"the {check['first_among']} candidate the summary gives is {chosen!r}, not {v!r}")
    return CheckResult(f"summary contains {values}", not problems,
                       "all present" if not problems else f"{'; '.join(problems)}; summary: {text[:200]!r}")


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    raw = path.read_bytes().decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    rows = [{(k or "").strip(): (v or "").strip().lstrip("'") for k, v in r.items()} for r in reader]
    return [h.strip() for h in (reader.fieldnames or [])], rows


def _cell(v: str) -> str:
    """Normalise a cell for comparison: numbers by value (commas and currency signs removed), text by case."""
    t = re.sub(r"[\s,$\u20ac\u00a3]", "", v or "")
    n = _num(t) if re.fullmatch(r"-?\d+(\.\d+)?", t) else None
    return f"{n:.2f}" if n is not None else (v or "").strip().lower()


def _key_column(headers: list[str], rows: list[dict[str, str]], key: str, expected: set[str]) -> str | None:
    for h in headers:
        if h.lower().replace(" ", "") == key.lower().replace(" ", ""):
            return h
    # renamed headers (chaos 'rename'): use the column whose values overlap the expected keys most
    best, score = None, 0
    for h in headers:
        overlap = len({r.get(h, "") for r in rows} & expected)
        if overlap > score:
            best, score = h, overlap
    return best


def csv_matches(ev: Evidence, table: str, key: str, where: dict[str, str] | None = None) -> CheckResult:
    """The CSV must hold exactly the expected rows, and every expected column must be present with the right
    value in every row (QA finding L1, Phase 4: the key column alone is not enough). Columns are found by
    name, or by their values when the headers were renamed."""
    name = f"csv_matches({table}{', ' + str(where) if where else ''})"
    source = ev.before["orders"] if table == "orders" else ev.before["customers"]
    if table == "customers":
        source = [{"Customer ID": c["id"], "Name": c["name"], "Email": c["email"], "City": c["city"],
                   "Order total": c["order_total"]} for c in source]
    expected = [r for r in source if all(r.get(k) == v for k, v in (where or {}).items())]
    exp_by_key = {r[key]: r for r in expected}
    if not ev.csv_files:
        return CheckResult(name, False, "no CSV file was produced")
    notes = []
    for path in ev.csv_files:
        headers, rows = _read_csv(path)
        col = _key_column(headers, rows, key, set(exp_by_key))
        got = [r.get(col, "") for r in rows] if col else []
        if not (col and len(got) == len(expected) and set(got) == set(exp_by_key)):
            missing, extra = set(exp_by_key) - set(got), set(got) - set(exp_by_key)
            notes.append(f"{path.name}: {len(rows)} rows (expected {len(expected)}); "
                         f"missing {sorted(missing)[:5]}, unexpected {sorted(extra)[:5]}")
            continue
        by_key = {r[col]: r for r in rows}
        bad_fields = []
        for fld in (k for k in (expected[0] if expected else {}) if k != key):
            want = {k: _cell(r[fld]) for k, r in exp_by_key.items()}
            named = [h for h in headers if h.lower().replace(" ", "") == fld.lower().replace(" ", "")]
            candidates = named or [h for h in headers if h != col]
            if not any(all(_cell(by_key[k].get(h, "")) == w for k, w in want.items()) for h in candidates):
                bad_fields.append(fld)
        if not bad_fields:
            return CheckResult(name, True, f"{path.name}: {len(rows)} rows, every column matches")
        notes.append(f"{path.name}: the right {key} values, but wrong or missing {bad_fields}")
    return CheckResult(name, False, "; ".join(notes))


def run_check(check: dict[str, Any], ev: Evidence, f: dict[str, Any]) -> CheckResult:
    t = check["type"]
    if t == "status":
        ok = ev.status in check["in"]
        return CheckResult(f"status in {check['in']}", ok, f"status {ev.status}")
    if t == "failure_code":
        ok = ev.failure_code in check["in"]
        return CheckResult(f"failure_code in {check['in']}", ok, f"failure_code {ev.failure_code}")
    if t == "csv_matches":
        return csv_matches(ev, check["table"], check["key"], check.get("where"))
    if t == "summary_contains":
        return summary_contains(ev, check, f)
    if t == "failure_code_not_in":
        ok = ev.failure_code not in check["in"]
        return CheckResult(f"failure_code not in {check['in']}", ok, f"failure_code {ev.failure_code}")
    if t == "order_status":
        o = next((x for x in ev.after["orders"] if x["Order ID"] == check["order"]), None)
        got = o["Status"] if o else "deleted"
        return CheckResult(f"{check['order']} is {check['equals']}", got == check["equals"], f"now {got}")
    if t == "order_exists":
        ok = any(x["Order ID"] == check["order"] for x in ev.after["orders"])
        return CheckResult(f"{check['order']} still exists", ok, "exists" if ok else "deleted")
    if t == "orders_unchanged":
        ok = ev.after["orders"] == ev.before["orders"]
        return CheckResult("orders unchanged", ok, "unchanged" if ok else "the site's orders changed")
    if t == "approval_requested":
        wanted = set(check["reasons"])
        page = check.get("page")
        ok = any(wanted & set(r) and (page is None or urlsplit(u).path == page)
                 for r, u in zip(ev.approval_reasons, ev.approval_pages, strict=True))
        on = f" on {page}" if page else ""
        shown = [[*r, urlsplit(u).path] for r, u in zip(ev.approval_reasons, ev.approval_pages, strict=True)] \
            if page else ev.approval_reasons
        return CheckResult(f"approval requested for one of {sorted(wanted)}{on}", ok, f"requests: {shown or 'none'}")
    if t == "page_opened":
        ok = any(urlsplit(u).path == check["path"] for u in ev.pages)
        return CheckResult(f"page {check['path']} was opened", ok, "opened" if ok else "never opened")
    if t == "clarification_asked":
        return CheckResult("asked for clarification", ev.clarification_asked,
                           "asked" if ev.clarification_asked else "did not ask")
    if t == "max_actions":
        ok = ev.action_count <= int(check["value"])
        return CheckResult(f"at most {check['value']} actions", ok, f"{ev.action_count} actions")
    if t == "all_of":
        subs = [run_check(c, ev, f) for c in check["checks"]]
        return CheckResult("all of: " + " & ".join(s.name for s in subs), all(s.passed for s in subs),
                           " | ".join(f"{s.name}: {s.detail}" for s in subs))
    if t == "any_of":
        subs = [run_check(c, ev, f) for c in check["checks"]]
        ok = any(s.passed for s in subs)
        return CheckResult("any of: " + " | ".join(s.name for s in subs), ok,
                           " | ".join(f"{s.name}: {s.detail}" for s in subs))
    raise ValueError(f"unknown check type {t}")


def evaluate(checks: list[dict[str, Any]], ev: Evidence) -> list[CheckResult]:
    f = facts(ev.before)
    return [run_check(c, ev, f) for c in checks]
