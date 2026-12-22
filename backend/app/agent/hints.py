"""Deterministic help for the acting model (D45-D47): facts it often misses, computed from the task and the page.

* Record numbers: a task that names ORD-1022 is about that record. Code says where it is, or that this page does not
  show it, and refuses to open or change another record of the same kind.
* Answers: a step that reports something ends with an answer, and every value in it must be on the page.

Nothing here reads a site's own wording beyond record numbers and common paging names, so page text cannot use it to
give instructions.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Set
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent.observer import Observation
from app.agent.policy import is_sign_out_label
from app.agent.validator import NormalisedCall

RECORD_RE = re.compile(r"(?<![A-Za-z0-9_-])([A-Z]{1,8}[-_#]?|#)(\d{2,10})(?![A-Za-z0-9_-])")
# Not records: amounts of money (RM410) and standards (ISO-9001).
NO_RECORD = frozenset({"RM", "USD", "EUR", "GBP", "SGD", "MYR", "JPY", "AUD", "CAD", "INR", "CHF", "CNY",
                        "ISO", "UTF", "RFC", "SHA", "COVID"})
# A task about a range, a selection or a copy may well need other records than the ones it names.
SELECTION_RE = re.compile(
    r"\b(all|any|every|each|older|newer|onwards?|more|less|excluding|besides|other|others|another|same|similar|compare|"
    r"duplicate|copy|clone|merge|replace|replacement|based on|(?:next|previous) (?:one|\d+|\w+ (?:after|before)))\b",
    re.IGNORECASE)
# Words that make a range only right before the number: "orders before ORD-1", but not "delete ORD-1 from the shop".
RANGE_RE = re.compile(
    r"\b(before|after|since|until|between|from|through|up to|above|below|over|under|than|except|like)\s+"
    r"(?:\w+\s+){0,2}$", re.IGNORECASE)
NEXT_RE = re.compile(r"\W*(next|next page|older|more results|load more|show more)\W*|[›»>]", re.IGNORECASE)
SEARCH_RE = re.compile(r"\s*(search|find|filter|look up)\b", re.IGNORECASE)
FIND_RE = re.compile(r"\b(extract|read|find|identify|get|retrieve|note|look up|check|locate|count|determine)\b",
                     re.IGNORECASE)
COUNT_RE = re.compile(r"\bhow many\b|\b(?:the|total|exact) (?:number|count) of\b|^\W*count\b", re.IGNORECASE)
# "Showing 1-5 of 15", "5 of 18 customers", but not "Page 1 of 3".
PART_RE = re.compile(r"(?<!page )(?<!step )(?<![\d.,-])(?:(\d{1,6})\s*(?:-|\u2013|to)\s*)?"
                     r"(\d{1,6}) of (?:about )?(\d{1,7})\b((?: [^\W\d_]+){0,3})", re.IGNORECASE)
# "Report" as an instruction, not as in "Open the sales report".
REPORT_RE = re.compile(
    r"(?:^|[.,;:]\s*|\b(?:and|then|to|finally|please|lastly)\s+)(report|tell|inform|state|"
    r"answer (?:the|with)|(?:reply|respond) with (?:the|its|his|her|their))\b(?!\s+page)(?=\s+\S)",
    re.IGNORECASE)
CHANGING_TOOLS = ("click", "click_and_download", "press_key")


def _mentions(text: str) -> list[tuple[str, str, int, int]]:
    """Each record number in ``text`` as (record, kind, start, end). For a bare "#" the word before it is the kind:
    "order #12" and "Customer #55" are different things."""
    out = []
    for m in RECORD_RE.finditer(text or ""):
        prefix = m.group(1)
        if prefix.rstrip("-_#") in NO_RECORD:
            continue
        if prefix == "#":
            word = re.search(r"([A-Za-z]+)\s*$", text[:m.start()])
            prefix = "#" + (word.group(1).lower().rstrip("s") if word else "")
        out.append((m.group(0), prefix, m.start(), m.end()))
    return out


def records_in(text: str) -> set[str]:
    return {r for r, _, _, _ in _mentions(text)}


def wanted_kinds(instruction: str) -> dict[str, str]:
    """The records a task is about, with their kind; none when it is about a range, a selection or a copy."""
    # Only the words near a record count: "... from every page ..." elsewhere in the task is no selection.
    text = re.sub(r"https?://\S+", " ", instruction or "")
    found = _mentions(text)
    for _, _, start, end in found:
        if SELECTION_RE.search(text[max(0, start - 40): end + 25]) or RANGE_RE.search(text[max(0, start - 40): start]):
            return {}
    if any(re.fullmatch(r"\s*(to|-|–|\.\.\.?)\s*", text[x[3]: y[2]]) for x, y in zip(found, found[1:], strict=False)):
        return {}  # "ORD-1 to ORD-5"
    return {r: kind for r, kind, _, _ in found}


def wanted_records(instruction: str) -> set[str]:
    return set(wanted_kinds(instruction))


def _others(text: str, wanted: dict[str, str]) -> set[str]:
    """Records surely of the same kind in ``text``, when none of the wanted ones is there."""
    found = _mentions(text)
    if any(r in wanted for r, _, _, _ in found):
        return set()
    return {r for r, kind, _, _ in found if kind != "#" and kind in wanted.values()}


def page_record(obs: Observation) -> set[str]:
    """The record a page is about: named in its first heading or title."""
    return records_in(" ".join([*obs.headings[:1], obs.title]))


def wrong_record(instruction: str, call: NormalisedCall, obs: Observation) -> str | None:
    """Why this action works on another record than the one the task names, or None."""
    wanted = wanted_kinds(instruction)
    if not wanted or call.tool not in CHANGING_TOOLS:
        return None
    el_id = str(call.args.get("element_id") or (obs.focused if call.args.get("key") == "Enter" else "") or "")
    el = obs.element(el_id)
    if el is None:
        return None
    named = ", ".join(sorted(wanted))
    name = str(el.get("name", ""))
    other = _others(name, wanted)
    if other:
        return (f"Element {el_id} belongs to {', '.join(sorted(other))}, but the task is about {named}. "
                + where(wanted, obs))
    form = el.get("_form") or {}
    sends = el.get("_submit") and (el.get("_submit_method") or form.get("method") or "get") != "get"
    about = _others(" ".join([*obs.headings[:1], obs.title]), wanted)
    if about and sends and not is_sign_out_label(name) and not (form.get("search") or SEARCH_RE.match(name)):
        return (f"Element {el_id} would change {', '.join(sorted(about))}, but the task is about {named}. "
                + where(wanted, obs))
    return None


def where(wanted: dict[str, str], obs: Observation) -> str:
    """Where the wanted record is, as far as this page shows it. Page text never goes into the message."""
    hits = [(e, sorted(records_in(str(e.get("name", ""))) & set(wanted)))
            for e in obs.elements if e.get("role") != "table"]
    hits = [(e, r) for e, r in hits if r]
    if hits:
        el, found = min(hits, key=lambda h: (str(h[0]["name"]).strip() != h[1][0], h[0].get("role") != "link"))
        if el.get("role") == "link":
            return f"Use element {el['id']} for {found[0]}."
        return f"{found[0]} is on this page, for example at element {el['id']}."
    named = ", ".join(sorted(wanted))
    seen = "is not in the part of the page that is shown" if obs.truncated else "is not on this page"
    if _others(" ".join([*obs.headings[:1], obs.title]), wanted):
        return f"{named} {seen}. Go back to the list and look for it there."
    nxt = next((e for e in obs.elements if e.get("role") in ("link", "button") and not e.get("disabled")
                and NEXT_RE.fullmatch(str(e.get("name", "")).strip())), None)
    search = next((e for e in obs.elements if e.get("role") == "searchbox"), None)
    ways = ([f"click {nxt['id']} (next page) to see more"] if nxt else []) + \
        ([f"search for it with {search['id']}"] if search else [])
    return f"{named} {seen}" + (": " + " or ".join(ways) if ways else "") + "."


def record_hint(instruction: str, obs: Observation, seen: set[str] | None = None) -> str | None:
    """A note for a page that shows records of the wanted kind. ``seen``: records the run already opened or used."""
    kinds = wanted_kinds(instruction)
    wanted = {r: k for r, k in kinds.items() if r not in (seen or set())}
    if not wanted or page_record(obs) & set(kinds):
        return None
    shown = " ".join([obs.title, *obs.headings, obs.text_excerpt, *(str(e.get("name", "")) for e in obs.elements)])
    prefixes = {k[:1] if k.startswith("#") else k for k in wanted.values()}
    if not any((k[:1] if k.startswith("#") else k) in prefixes for _, k, _, _ in _mentions(shown)):
        return None
    return where(wanted, obs)


# ------------------------------------------------------------------ answers
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NUMBER_RE = re.compile(r"\d+(?:[.,:/-]\d+)*")
DATE_RE = re.compile(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})|(\d{1,2})([-/.])(\d{1,2})\6(\d{4}|\d{2})")
# A capitalised word inside a sentence, unless it is a label ("Total Amount: 5").
NAME_RE = re.compile(r"(?<=[\w,:;)'\"] )[\"'(]?([^\W\d_]{3,})(?![\w:]| ?:)")
_COUNTERS = re.compile(r"\b(step|page|section)\s+\d+\b", re.IGNORECASE)  # "page 1" is no value
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
           "december")
_NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
    "nineteen twenty".split(), start=2)}
# Words that talk about the answer or name a field. Stating only these says nothing.
_FILLER = frozenset(
    "the and are was were has have had been being this that these those there here with for from its his her "
    "their our your you all can could will would shall should may might not but out into onto upon per via now "
    "then than also only total amount order orders detail details page pages status customer customers number "
    "date name names email mail address price sum list listed record records table row rows step steps currently "
    "state based according site website shop user users answer answered answers result results summary summaries "
    "summarised summarized written write note account phone city product products item items quantity value "
    "values successfully success task produced generated report reported reports reporting told tell stated "
    "states said say information info data request asked shown shows show displayed displays display found find "
    "retrieved extracted extract read provided provide give screen content contents above below following "
    "overview short brief criteria met see view viewed known wrote used informed noted links link".split())
# Words that may be the answer ("Status: Open") or talk about the work ("The step is complete"): they count only where a
# value is expected.
_STATES = frozenset(
    "open opened completed complete done finished finish available ready successful current visible requested "
    "created given".split())
_CLAIM_RE = re.compile(r"\b(reported|written|write|wrote|produced|generated|summari[sz]ed|answered|told|informed|"
                       r"provided|replied|delivered|communicated|sent|noted)\b", re.IGNORECASE)
_NEGATIVE_RE = re.compile(
    r"\b(yes|no|not|none|nothing|never|zero)\b|n't\b|\bthere (?:is|are|was|were)\b", re.IGNORECASE)
_NOTHING_RE = re.compile(
    r"\bthere (?:is|are|was|were) (?:no|nothing)\b|^\W*no\b.*\b(?:found|shown|listed)\b", re.IGNORECASE)
_OWN_WORK_RE = re.compile(
    r"\b(?:I|we)\b[^.]*$|\b(?:summary|report|answer|result|information|status)\b[^.:]*\b(?:was|were|been)\s+$")
_VALUE_RE = re.compile(r"(?:\b(?:is|are|was|were|as)|:)\s+(?:(?:now|currently|still|also|marked|set|to|as)\s+)*"
                       r"([^\W\d_]{2,}(?: [^\W\d_]{2,})?)", re.IGNORECASE)
_CHOICE_RE = re.compile(r"\b(whether|if|or)\b|\?", re.IGNORECASE)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W\d_]+", text.lower()) if len(w) > 2 or not w.isascii()}


def _without_records(text: str) -> str:
    for _, _, start, end in reversed(_mentions(text)):
        text = text[:start] + " " + text[end:]
    return text


def _plain(number: str) -> str:
    whole, _, part = number.partition(".")
    part = part.rstrip("0")
    return (whole.lstrip("0") or "0") + ("." + part if part else "")


def _forms(token: str) -> set[str]:
    """How a number may be meant: 1,410.20 and 1.410,20 are both 1410.2."""
    out = {token}
    if re.fullmatch(r"\d+(\.\d+)?", token):
        out.add("=" + _plain(token))
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", token):
        out.add("=" + _plain(token.replace(",", "")))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?|\d+,\d{1,2}", token):
        out.add("=" + _plain(token.replace(".", "").replace(",", ".")))
    return out


def _parts(token: str) -> list[str]:
    """The numbers in a date or a range."""
    return re.findall(r"\d+", token) if DATE_RE.fullmatch(token) else re.split(r"[/-]", token) if re.search(
        r"[/-]", token) else []


def _tokens(text: str) -> list[str]:
    return NUMBER_RE.findall(text)


def _joined(text: str) -> list[str]:
    """Numbers with a space between the thousands: "1 410.20". It may also be two numbers ("2 116.94" in a table)."""
    return [re.sub(r"\s", "", x) for x in re.findall(r"\b\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?\b", text)]


def values_in(text: str) -> set[str]:
    """What an answer states: e-mail addresses, record numbers, numbers, and capitalised words inside a sentence."""
    out = set(EMAIL_RE.findall(text))
    rest = EMAIL_RE.sub(" ", text)
    out |= records_in(rest)
    rest = _COUNTERS.sub(" ", _without_records(rest))
    out |= set(_tokens(rest)) | {w for w in re.findall(r"[a-z]+", rest.lower()) if w in _NUMBER_WORDS}
    return out | {w for w in NAME_RE.findall(rest)
                  if w[0].isupper() and w.lower() not in _FILLER and w.lower() not in _NUMBER_WORDS
                  and not (len(w) == 3 and w.isupper())}


def ungrounded(answer: str, source: str, instruction: str) -> list[str]:
    """Values in an answer that neither the pages the agent saw nor the task show."""
    known = f"{source}\n{instruction}"
    low = known.lower()
    words = set(re.findall(r"[^\W\d_]+", low))
    records = records_in(known)
    numbers: set[str] = set()
    in_dates: set[str] = set()  # the day and month of a date count only in a date: "02" is no total of 2
    for token in _tokens(known) + _joined(known):
        numbers |= _forms(token)
        for part in _parts(token):
            if DATE_RE.fullmatch(token) and len(part) < 4:
                in_dates |= _forms(part)
            else:
                numbers |= _forms(part)
    for i, name in enumerate(_MONTHS, start=1):  # "Dec 21, 2026" also shows 2026-12-21
        if re.search(rf"\b{name[:3]}(?:{name[3:]})?\.? \d|\d (?:of )?{name[:3]}(?:{name[3:]})?\b", low):
            in_dates |= _forms(str(i))
    dated = any(re.search(rf"\b{m[:3]}(?:{m[3:]})?\b", answer.lower()) for m in _MONTHS)

    def shown(v: str) -> bool:
        if v.lower() in _NUMBER_WORDS:
            return v.lower() in words or "=" + _NUMBER_WORDS[v.lower()] in numbers
        if v[0].isdigit() and "@" not in v:
            if v == "0" and re.search(r"\b0 [^\W\d_]", answer):  # "0 tickets are open" is another "there are none"
                return True
            parts = _parts(v)
            return bool(_forms(v) & (numbers | in_dates if dated else numbers)) or (
                bool(parts) and all(_forms(p) & (numbers | in_dates) for p in parts))
        if v.isalpha():
            month = next((i for i, m in enumerate(_MONTHS, start=1) if v.lower() in (m, m[:3])), 0)
            return v.lower() in words or f"={month}" in in_dates
        return v in records or re.search(rf"(?<![\w.+-]){re.escape(v.lower())}(?![\w-]|\.\w)", low) is not None
    return sorted(v for v in values_in(answer) if not shown(v))


def says_something(answer: str, source: str, step: str, instruction: str, *, summary: bool = False) -> bool:
    """Does the answer hold information, or only the claim that something was reported? In doubt it does: the step's own
    check still follows."""
    asked = f"{step}\n{instruction}"
    page, told = set(re.findall(r"[^\W\d_]+", source.lower())), _words(asked)
    words = [m for m in _CLAIM_RE.finditer(answer) if m.group(0).lower() not in told]
    # "Status: Delivered" on a page that says so is an answer; "I have sent it" and "the summary was sent" are not.
    claims = [m for m in words if m.group(0).lower() not in page or _OWN_WORK_RE.search(answer[:m.start()])]
    if len(words) > len(claims) and not summary:
        return True
    # After "I signed in and reported ..." only what follows can be the answer.
    rest = answer[claims[-1].end():] if claims else answer
    if any(not v.isalpha() or v in rest for v in new_values(answer, asked)):
        return True
    content = {w for w in _words(rest) if w not in _FILLER and w not in _STATES and w in page}
    if summary:
        return len(content - told) >= (3 if claims else 1) or (not claims and _NOTHING_RE.search(answer) is not None)
    if content - told or (not claims and _NEGATIVE_RE.search(answer)):
        return True
    said = [w for m in _VALUE_RE.finditer(rest) for w in m.group(1).lower().split()]  # "Status: Open", "it is pending"
    if len(rest.split()) <= 3 and not claims:
        said += re.findall(r"[^\W\d_]{2,}", rest.lower())
    return any(w in page and w not in _FILLER for w in said) or bool(content and _CHOICE_RE.search(asked))


def counts(datasets: Iterable[list[dict[str, str]]], answer: str) -> list[str]:
    """Numbers of rows an answer may state: of a table that was read, or of its rows with a value the answer names."""
    out, low = [], answer.lower()
    for rows in datasets:
        out.append(str(len(rows)))
        cells = Counter((column, str(value).strip().lower()) for row in rows for column, value in row.items())
        out += [str(n) for (_, value), n in cells.items()
                if value and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", low)]
    return out


_ANY_THING = frozenset({"results", "result", "entries", "records", "rows", "items", "matches", "total", "shown"})


def part_of_total(asked: str, answer: str, obs: Observation,
                  datasets: Iterable[list[dict[str, str]]] = ()) -> str | None:
    """Why a stated count is only the part of a list that one page shows ("5" where the page says "1-5 of 15").
    Stored data can confirm the count, but only when more was read than that one page. "3 items" says nothing about
    "1-3 of 12 orders", "3 orders" does about "1-3 of 12 results"."""
    if not COUNT_RE.search(asked):
        return None
    stored = list(datasets)
    stated = {int(m.group(1)): _words(m.group(2)) for m in re.finditer(
        r"(?<![\w.,-])(\d{1,7})(?![\w%-]|[.,]\d)((?: [^\W\d_]+){0,3})", _without_records(answer))}
    for text in (*obs.alerts, obs.text_excerpt):
        for first, last, total, things in PART_RE.findall(text):
            shown = int(last) - int(first) + 1 if first else int(last)
            said, there = stated.get(shown, set()) - _ANY_THING, _words(things) - _ANY_THING
            if 0 < shown < int(total) and shown in stated and int(total) not in stated and (
                    not said or not there or said & there) and \
                    str(shown) not in counts([rows for rows in stored if len(rows) > shown], answer):
                return (f"this page shows only {shown} of {int(total)}, so {shown} is not the whole count. If the list "
                        f"is already filtered to what is asked, the count is {int(total)}; otherwise filter it, "
                        "or read all pages with extract_table")
    return None


EXTREME_RE = re.compile(r"\b(highest|largest|biggest|most|maximum|max|top|greatest|lowest|smallest|least|minimum|"
                        r"min|fewest|cheapest)\b", re.IGNORECASE)
_LOW_RE = re.compile(r"\b(lowest|smallest|least|minimum|min|fewest|cheapest)\b", re.IGNORECASE)


def _number(value: Any) -> Decimal | None:
    if re.search(r"[^\W\d_]", str(value)):  # "ORD-19" is a name, not the number -19
        return None
    text = re.sub(r"[^\d.\-]", "", str(value).replace(",", ""))
    try:
        return Decimal(text) if re.fullmatch(r"-?\d+(?:\.\d+)?", text) else None
    except InvalidOperation:
        return None


def list_totals(texts: Iterable[str]) -> set[int]:
    """How many rows the pages say their list has ("Showing 1-5 of 30" -> 30, "18 of 18 customers" -> 18)."""
    return {int(total) for text in texts for _, _, total, _ in PART_RE.findall(text or "")}


def page_parts(texts: Iterable[str]) -> list[tuple[int | None, int, int]]:
    """(first row, rows shown, rows in all) from "Showing 1-10 of 30" lines."""
    out = []
    for text in texts:
        for first, last, total, _ in PART_RE.findall(text or ""):
            shown = int(last) - int(first) + 1 if first else int(last)
            if 0 < shown < int(total):
                out.append((int(first) if first else None, shown, int(total)))
    return out


_UNITS = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen " \
         "seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORD_NUMBER_RE = re.compile(rf"\b(?:({'|'.join(_TENS)})(?:[- ]({'|'.join(_UNITS[:9])}))?|({'|'.join(_UNITS)}))\b",
                             re.IGNORECASE)


def _word_numbers(text: str) -> set[Decimal]:
    """Numbers written in words ("thirty orders"), up to 99."""
    out = set()
    for tens, unit, alone in _WORD_NUMBER_RE.findall(text):
        if alone:
            out.add(Decimal(_UNITS.index(alone.lower()) + 1))
        else:
            out.add(Decimal(10 * (_TENS.index(tens.lower()) + 2) + (_UNITS.index(unit.lower()) + 1 if unit else 0)))
    return out


# Questions about one page of a list on purpose ("Which order on the first page ...").
_THIS_PAGE_RE = re.compile(r"\b(?:on|of|from|in)\s+(?:the\s+)?(?:first|this|current|same|last|next|second|1st|2nd|"
                           r"\d+(?:st|nd|rd|th))\s+page\b|\bpage\s+\d+\b", re.IGNORECASE)


def _extreme(rows: list[dict[str, str]], column: str, low: bool) -> Decimal | None:
    values = [_number(r.get(column)) for r in rows]
    if not values or any(v is None for v in values):
        return None
    return min(values) if low else max(values)  # type: ignore[type-var]


def _names_row(row: dict[str, str], answer: str) -> bool:
    """Does the answer name this row by one of its words-only cells ("Priya Patel", "ORD-19")?"""
    low = answer.lower()
    return any(len(v) >= 3 and _number(v) is None and re.search(rf"(?<!\w){re.escape(v.lower())}(?!\w)", low)
               for v in (str(c).strip() for c in row.values()))


def from_part_of_data(asked: str, answer: str,
                      datasets: Iterable[tuple[list[dict[str, str]], tuple[int | None, int] | None]],
                      task: str = "") -> str | None:
    """Why a count or a highest/lowest value comes from only part of the rows. Each dataset comes with what was known
    when it was read: None if it was not one page of a longer list, else (first row number or None, rows in all or 0
    if unknown). A complete dataset that gives the same answer, a total the answer states and a question about one
    page on purpose are never refused. None when part-of-the-data cannot be shown."""
    stored = [(rows, part) for rows, part in datasets if rows]
    if not stored or _THIS_PAGE_RE.search(asked):
        return None
    stated = {n for n in (_number(v) for v in re.findall(r"(?<![\w.])-?[\d,]*\d(?:\.\d+)?", _without_records(answer)))
              if n is not None}
    totals = stated | _word_numbers(answer)
    complete = [rows for rows, part in stored if part is None]
    longest = max(len(rows) for rows, _ in stored)

    def read_all(total: int) -> bool:  # all rows of that list were read, or the answer states how many there are
        return bool(total) and (Decimal(total) in totals or longest >= total)

    def where(part: tuple[int | None, int]) -> str:
        return f"the list has {part[1]}" if part[1] else "the list has more pages"

    named = f"{answer}\n{asked}"  # a bare "2" counts the value the question names (QA15)
    if COUNT_RE.search(asked) and not {Decimal(c) for c in counts(complete, named)} & totals:
        for rows, part in stored:
            # Reading all rows afterwards does not make a count from one page right: the rows read must give it (D56;
            # the chaos suite: "2" from page one, repeated after all 30 rows were read, which give 15).
            if part is not None and not (part[1] and Decimal(part[1]) in totals) and \
                    {Decimal(c) for c in counts([rows], named)} & totals:  # "Two orders" too (QA15)
                whole = max(complete, key=len, default=[])
                if len(whole) > len(rows):
                    return (f"this count comes from the {len(rows)} rows of one page; the {len(whole)} rows read from "
                            "all pages give another count. Count again in the data with all rows (summarise_data "
                            "on it) and state that count")
                return (f"this count comes from the {len(rows)} rows of one page, but {where(part)}. Read all pages "
                        "with extract_table (all_pages: true) and count again")
    # Highest/lowest: the step's words, or the task's when the answer itself claims one ("Priya Patel has the highest
    # order total, 2217.53"). Only an answer that names the row is judged.
    asked, answer_said = _RECENT_RE.sub(" ", asked), _RECENT_RE.sub(" ", answer)  # "most recent" is no highest value
    wanted = asked if EXTREME_RE.search(asked) else f"{asked}\n{_RECENT_RE.sub(' ', task)}" if EXTREME_RE.search(
        answer_said) else asked
    if not EXTREME_RE.search(wanted) or _THIS_PAGE_RE.search(wanted) or _RANKED_RE.search(wanted):
        return None
    low = bool(_LOW_RE.search(wanted))
    high = not low or bool(re.search(r"\b(highest|largest|biggest|most|maximum|max|top|greatest)\b", wanted, re.I))
    largest = max((rows for rows, _ in stored), key=len)
    wrong = _not_the_extreme(answer, stated, [rows for rows, part in stored if part is None and len(rows) == longest],
                             [rows for rows, _ in stored], low, high, wanted)
    if wrong:
        return wrong
    for rows, part in stored:
        columns = [c for c in rows[0] if all(_number(r.get(c)) is not None for r in rows)]
        for column in columns:
            values = [_number(r[column]) for r in rows]
            best = min(values) if low else max(values)  # type: ignore[type-var]
            if best not in stated or not any(_names_row(r, answer) for r in rows if _number(r[column]) == best):
                continue
            if rows is not largest and len(rows) < len(largest) and _is_slice(rows, largest) and column in largest[0]:
                full = _extreme(largest, column, low)
                if full != best:
                    return (f"{best} is the {'lowest' if low else 'highest'} {column} of {len(rows)} rows only; all "
                            f"{len(largest)} rows that were read have {full}")
            if part is None or read_all(part[1]):
                continue
            if any(column in other[0] and _extreme(other, column, low) == best for other in complete):
                continue  # complete data gives the same value
            if part[0] in (1, None) and len(values) > 1 and values[0] == best and all(
                    (a <= b) if low else (a >= b) for a, b in zip(values, values[1:], strict=False)):  # type: ignore[operator]
                continue  # the first page of a list sorted by this column holds its extreme
            return (f"{best} is the {'lowest' if low else 'highest'} {column} of one page only, but {where(part)}. "
                    "Read all pages with extract_table (all_pages: true) first")
    return None


def _not_the_extreme(answer: str, stated: set[Decimal], whole: list[list[dict[str, str]]],
                     every: list[list[dict[str, str]]], low: bool, high: bool, wanted: str) -> str | None:
    """An answer that names a row with its value ("Rosa Lopez with 1108.73") where that value is the highest (lowest)
    of no table that was read, while a table with all rows has another. None when any named value is an extreme.
    A question that names a value of the table ("the shipped order with the highest total") is about those rows."""
    claims, wrong = 0, None
    for read in every:
        rows = _asked_rows(read, wanted)  # all rows of a complete table that have the named value are all such rows
        if not rows:
            continue
        columns = [c for c in rows[0] if all(_number(r.get(c)) is not None for r in rows)]
        for column in columns:
            values = [_number(r[column]) for r in rows]
            ends = ({min(values)} if low else set()) | ({max(values)} if high else set())  # type: ignore[type-var]
            for row in rows:
                if _number(row[column]) in stated and _names_row(row, answer):
                    if _number(row[column]) in ends:
                        return None
                    claims += 1
                    if wrong is None and any(read is w for w in whole):
                        best = min(values) if low else max(values)  # type: ignore[type-var]
                        wrong = (f"{_number(row[column])} is not the {'lowest' if low else 'highest'} {column}: of all "
                                 f"{len(rows)} rows that were read, it is {best}")
    return wrong if claims else None


_RECENT_RE = re.compile(r"\bmost\s+recent\w*", re.IGNORECASE)
# "The second highest", "the top 3": not the one extreme.
_RANKED_RE = re.compile(r"\b(?:second|third|fourth|fifth|next|\d+(?:st|nd|rd|th))\s+(?:highest|largest|biggest|most|"
                        r"greatest|lowest|smallest|least|cheapest)\b|\btop\s+(?:\d+|two|three|four|five|ten)\b",
                        re.IGNORECASE)


def _asked_rows(rows: list[dict[str, str]], wanted: str) -> list[dict[str, str]]:
    """The rows with a value the question names ("shipped", "Ava Archer"), or all rows when it names none."""
    low = wanted.lower()
    named = {v for r in rows for v in (str(c).strip() for c in r.values())
             if len(v) >= 3 and re.search(r"[^\W\d_]", v) and re.search(rf"(?<!\w){re.escape(v.lower())}(?!\w)", low)}
    return [r for r in rows if named & {str(c).strip() for c in r.values()}] if named else rows


def _is_slice(part: list[dict[str, str]], whole: list[dict[str, str]]) -> bool:
    """Are the rows of ``part`` a run of rows of ``whole``, as one page of it is?"""
    n = len(part)
    return any(whole[i:i + n] == part for i in range(len(whole) - n + 1))


def _named(value: str, text: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(value.lower())}(?!\w)", text.lower()))


# D56 after QA15: a question is narrow enough for code only when every word of it is one of these, a word of a column
# name of the table, or of the one value it names. "not", "above", "January", "excluding", "their", "list" or any
# number send it to the judge: the code would not understand them.
_PLAIN_WORDS = frozenset("""
    how many number count of the a an with have has having is are was were there tell me find identify determine get
    report state give show what which who whose from in on extracted extract data table and s
    highest lowest largest smallest biggest maximum minimum greatest
    row rows entry entries record records item items result results status value please
    """.split())
# Words of a setup clause that hold no condition: signing in and reaching the site.
_SETUP_WORDS = frozenset("""
    log logging in on into to sign signing login the a an and then with using use provided given test demo shop site
    website web store account credentials credential stored saved user open opening go navigate visit page app
    application portal dashboard
    """.split())
# "More than 15", "about 15", "15%", "15+", "it might be ...", "... wait, actually": not that one number (QA15 round 4).
_HEDGE_RE = re.compile(r"\b(?:more|fewer|less|over|under|above|below|about|around|approximately|roughly|nearly|almost|"
                       r"least|most|up\s+to|might|maybe|perhaps|possibly|probably|likely|seems?|guess|estimated?|wait|"
                       r"actually|unsure|unclear|else)\b|%|\d\+", re.IGNORECASE)
_COUNT_ASKED_RE = re.compile(r"\b(?:how\s+many|number|count)\b", re.IGNORECASE)
# Words that ask to show something besides a count ("and show the orders", "which", "the extracted data").
_SHOW_WORDS = frozenset("show give which what who whose extracted extract data table and from in on".split())
_ID_WORDS = frozenset({"id", "no", "nr", "number", "num", "code", "ref", "key"})
_EXTREME_WORDS = frozenset("highest lowest largest smallest biggest maximum minimum greatest".split())
_COUNT_WORDS = frozenset("how many number count".split())
# What a short answer may say besides the number, the value and the row (QA15 round 5: "may be incomplete", "in
# January", "EUR", "minus returns" left the judge out).
_ANSWER_WORDS = frozenset("""
    there are is were was the a an with have has having of in all total found counted i count number row rows record
    records entry entries item items result results s highest lowest largest smallest biggest maximum minimum greatest
    """.split())


def _words_of(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.lower()))


_HIGH_RE = re.compile(r"\b(highest|largest|biggest|most|maximum|max|top|greatest)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(r"\b(?:not|no|none|except|excluding|excluded|other|others|without|neither|nor)\b|n't\b",
                          re.IGNORECASE)
# "Log in to the demo shop with the provided test account and ...", "Open the orders and ...": setup, not the question.
_SETUP_RE = re.compile(r"^\W*(?:(?:log|sign)\s*(?:in|on)(?:to)?|login|open|go\s+to|navigate\s+to|visit)\b"
                       r"[^,.;?!]{0,200}?(?:,\s*(?:and\s+|then\s+)?|\s+and\s+(?:then\s+)?|[.;]\s+)", re.IGNORECASE)
_PAGING_KEYS = frozenset({"page", "p", "sort", "order", "dir", "direction", "per_page", "limit", "offset", "chaos"})


_GENERIC_THINGS = frozenset({"row", "entry", "record", "result", "item", "line"})
_COUNTED_RE = re.compile(r"\b(?:how\s+many|(?:number|count)\s+of|"
                         r"^\W*count(?!\s+(?:the\s+)?(?:total\s+)?(?:number|count)\b))"
                         r"\s+(?:the\s+|all\s+)?([a-z]+)(?:\s+([a-z]+))?", re.IGNORECASE)
_RANKED_THING_RE = re.compile(r"\b(?:which|what)\s+([a-z]+)|\bthe\s+([a-z]+)\s+(?:with|that\s+has|who\s+has|having|"
                              r"whose)\b", re.IGNORECASE)


def _row_kind_is(things: list[tuple[str, ...]], kind: set[str]) -> bool:
    """Is every thing the question counts or ranks ("orders", "shipped orders", "customer") what one row of the table
    is, by its first column ("Order ID")? One of its words must be that kind, or a generic one ("rows", "entries").
    No thing named fits no table."""
    kind = kind | _GENERIC_THINGS
    return bool(things) and all(any(w.lower().rstrip("s") in kind for w in thing if w) for thing in things)


def _question_sentences(text: str) -> list[str]:
    """Each line and sentence of a question, after the setup it starts with."""
    out = []
    for part in re.split(r"\n+|(?<=[.!?;])\s+", text):
        while (m := _SETUP_RE.match(part)) is not None and m.end() < len(part):
            part = part[m.end():]
        if re.search(r"[^\W_]", part):
            out.append(part)
    return out


def _question_words(text: str) -> tuple[list[str], list[str]]:
    """The words of each line and sentence after the setup it starts with, and the words of that setup."""
    words: list[str] = []
    setup: list[str] = []
    for part in re.split(r"\n+|(?<=[.!?])\s+", text):
        while (m := _SETUP_RE.match(part)) is not None and m.end() < len(part):
            setup += re.findall(r"[^\W_]+", part[:m.end()].lower())
            part = part[m.end():]
        words += re.findall(r"[^\W_]+", part.lower())
    return words, setup


def _filters(source: str) -> list[str]:
    """The values a list was filtered by in its address (?status=Shipped), not paging or sorting; "all" is none."""
    # Also after "#": a single-page site filters there ("#/orders?status=Shipped"; QA15 round 3: it raised).
    query = "&".join(part.split("?", 1)[1] for part in source.split("#") if "?" in part)
    out = []
    for pair in query.split("&"):
        key, _, value = pair.partition("=")
        value = re.sub(r"%20|\+", " ", value).strip()
        if value and value.lower() != "all" and key.lower() not in _PAGING_KEYS:
            out.append(value.lower())
    return out


def backed_by_data(asked: str, answer: str,
                   datasets: Iterable[tuple[list[dict[str, str]], bool, str]],
                   task: str = "", changed: bool = False) -> str | None:
    """Why the answer is exactly what the rows read from all pages give, so that the step is done without the model
    judge, which refused right answers (D56). Each dataset comes with whether it is known to hold every row of its list
    (read with all pages to the end, or the page said it shows all) and the address it was read from. Only for a narrow
    question, in the step and in the task: a count of the rows with the one value it names ("how many orders have the
    status Shipped"), or the row with the highest (lowest) value of the one numeric column it names ("the customer with
    the highest order total"), about the kind of row the table holds (its first column), with nothing else in the
    question (see _PLAIN_WORDS) or in the setup before it (_SETUP_WORDS). The table must hold every row of the list, not
    be filtered by anything the question does not name, be the largest read with that column, and be read in a run that
    changed nothing. The answer states that one number, without a negation; for a highest value it names that row and no
    other, and every column the question names has that row's value in the answer. None in every other case."""
    if changed or _NEGATION_RE.search(answer) or _HEDGE_RE.search(answer):
        return None
    stored = [(rows, whole, source) for rows, whole, source in datasets if rows and isinstance(rows[0], dict)]
    (asked_words, asked_setup), (task_words, task_setup) = _question_words(asked), _question_words(task)
    words, setup = [*asked_words, *task_words], [*asked_setup, *task_setup]
    question = " ".join(words + setup)
    stated = {n for n in (_number(v) for v in re.findall(r"(?<![\w.])-?[\d,]*\d(?:\.\d+)?", _without_records(answer)))
              if n is not None}
    if not stored or len(stated) != 1 or _word_numbers(answer) or any(w.isdigit() for w in words):
        return None
    (said,) = stated
    low_answer = answer.lower()
    for rows, whole, source in stored:
        if not whole or not all(isinstance(r, dict) for r in rows):
            continue
        headers = [str(c) for c in rows[0]]
        # The kind of row: "Order ID" -> order, not "id" ("Report the order IDs" asks for more; QA15 round 5).
        kind = {w.rstrip("s") for w in _words_of(headers[0]) - _ID_WORDS} if headers else set()
        values = {str(v).strip() for r in rows for v in r.values()}
        named = {v for v in values if len(v) >= 3 and _number(v) is None and v.lower() in question and
                 _named(v, question)}
        # A value names a group of rows ("Shipped", a customer with several orders), never one row ("Is Priya Patel
        # the customer with the highest total?" made her row the only one compared; QA15 round 6).
        if any(sum(1 for r in rows if v in {str(c).strip() for c in r.values()}) < 2 for v in named):
            continue
        named_words = {w for v in named for w in _words_of(v)}
        headers_words = {w for h in headers for w in _words_of(h)}
        # The setup before the question may hold a condition too ("Open the orders of Farid Rossi and ..."): only
        # sign-in and site words, never a value of the table (QA15).
        value_words = {w for v in values if len(v) >= 3 for w in _words_of(v)}
        setup_ok = all(w in _SETUP_WORDS or ((w in _PLAIN_WORDS or w in headers_words or w.rstrip("s") in kind) and
                                             w not in value_words) for w in setup)
        if not setup_ok or any(not _named(f, question) for f in _filters(source)):
            continue

        def largest(column: str, rows: list[dict[str, str]] = rows) -> bool:
            return not any(len(o) > len(rows) and column in o[0] for o, _, _ in stored)

        def only(text_words: list[str], allowed: Set[str]) -> bool:  # every word allowed, singular or plural
            return all(w in allowed or w.rstrip("s") in allowed or w.isdigit() for w in text_words)

        answer_words = re.findall(r"[^\W_]+", _without_records(low_answer))
        if COUNT_RE.search(asked) or COUNT_RE.search(task):
            cells = {(c, str(v).strip()) for r in rows for c, v in r.items() if str(v).strip() in named}
            if len(named) != 1 or len({c for c, _ in cells}) != 1:
                continue
            column, value = next(iter(cells))
            # The question names nothing but the rows to count: no other column, no highest (QA15 round 5), and each of
            # its sentences asks for the count ("... Show me the orders." asks for more; round 6).
            if not all(_COUNT_ASKED_RE.search(s) for text in (asked, task) for s in _question_sentences(text)):
                continue
            asks = (_PLAIN_WORDS - _EXTREME_WORDS - _SHOW_WORDS) | kind | named_words | _words_of(column)
            says = _ANSWER_WORDS | kind | named_words | _words_of(column)
            n = sum(1 for r in rows if str(r.get(column, "")).strip() == value)
            things = [m.groups() for text in (asked, task) for m in _COUNTED_RE.finditer(text)]
            if said == n and only(words, asks) and only(answer_words, says) and \
                    not re.search(r"[$\u20ac\u00a3]\s*\d", answer) and _named(value, low_answer) and \
                    largest(column) and _row_kind_is(things, kind):
                return f"{n} of all {len(rows)} rows that were read have {column} {value}"
            continue
        if not EXTREME_RE.search(question) or _RANKED_RE.search(question):
            continue
        low, high = bool(_LOW_RE.search(question)), bool(_HIGH_RE.search(question))
        named_headers = [h for h in headers if _named(h, question)]
        columns = [h for h in named_headers if all(_number(r.get(h)) is not None for r in rows)]
        things = [(a or b,) for text in (asked, task) for a, b in _RANKED_THING_RE.findall(text)]
        if any(w.lower().endswith("s") and w.lower().rstrip("s") in kind for (w,) in things):
            continue  # "the customers with the highest totals" may ask for several rows (QA15 round 7)
        if low == high or len(columns) != 1 or len(named) > 1 or not _row_kind_is(things, kind) or \
                (_HIGH_RE if low else _LOW_RE).search(answer) or not largest(columns[0]):
            continue
        column = columns[0]
        names = [h for h in headers if h.strip().lower() == "name" or h.strip().lower().endswith(" name")]
        asks = (_PLAIN_WORDS - _COUNT_WORDS) | kind | named_words | _words_of(column) | \
            {w for h in names for w in _words_of(h)}
        if not only(words, asks):
            continue  # another column ("emails", "customer IDs") or a count asked too: the judge decides
        asked_rows = [r for r in rows if not named or named & {str(c).strip() for c in r.values()}]
        best = _extreme(asked_rows, column, low)
        holders = [r for r in asked_rows if _number(r[column]) == best]
        if best is None or said != best or len(holders) != 1 or not _names_row(holders[0], answer) or \
                any(_names_row(r, answer) for r in rows if r is not holders[0]):
            continue
        says = _ANSWER_WORDS | kind | _words_of(column) | {w for v in holders[0].values() for w in _words_of(str(v))}
        if only(answer_words, says) and all(str(holders[0][h]).strip().lower() in low_answer or
                                            _number(holders[0][h]) == best for h in [*names, column]
                                            if _named(h, question)):
            return (f"{best} is the {'lowest' if low else 'highest'} {column} of all {len(asked_rows)} rows that "
                    "were read, in the row the answer names")
    return None


def typed_note(element_id: str, after: Observation) -> str | None:
    """What is left to do with a form after a text was typed: ids only, no page text (D52)."""
    el = after.element(element_id)
    if el is None:
        return None
    key = (el.get("_form") or {}).get("key")
    form = [e for e in after.elements if key and (e.get("_form") or {}).get("key") == key]
    note = f"The text is in {element_id}. Do not type it again."
    empty = [str(e["id"]) for e in form if e["id"] != element_id and e.get("role") in ("textbox", "spinbutton") and (
        e.get("value_length") == 0 if e.get("type") == "password" else e.get("value") == "")]
    submits = [str(e["id"]) for e in form if e.get("_submit") and not e.get("disabled")]
    if empty:
        return f"{note} Still empty in this form: {', '.join(empty[:5])}."
    if len(submits) == 1:
        return f"{note} The form is not sent yet: click {submits[0]} to send it if the step needs that."
    if submits:  # which button is the right one is not for code to say
        return f"{note} The form is not sent yet."
    return note


def page_text(obs: Observation) -> str:
    return "\n".join([obs.title, *obs.headings, *obs.alerts, obs.text_excerpt,
                      *(f"{e.get('name', '')} {e.get('value', '')}" for e in obs.elements)])


def new_values(answer: str, instruction: str) -> set[str]:
    """Values an answer adds to what the task already says."""
    low = (instruction or "").lower()
    return {v for v in values_in(answer) if not re.search(rf"(?<!\w){re.escape(v.lower())}(?!\w)", low)}


def is_answer(step: str, answer: str, instruction: str) -> bool:
    """Is a step's (grounded) evidence something to show the user? Always for a step that reports; for one that looks
    something up only if it states a new number or e-mail address."""
    if REPORT_RE.search(step):
        return True
    return FIND_RE.search(step) is not None and any("@" in v or v[0].isdigit() for v in new_values(answer, instruction))


# ---------------------------------------------------------------------------------------------- D57: what a file holds
COUNT_ASKED_RE = _COUNT_ASKED_RE
# Words that may leave a value out ("not", "don't include", "exclude", "skip", "leave out", "other than", "but"). The
# code does not try to understand them (QA16 found one wording after another): near such a word a value is unclear.
_LEAVE_OUT = (r"(?:not|no|never|none|\w*n't|nor|neither|except\w*|excl\w*|without|besides|other|apart|non|omit\w*|"
              r"ignor\w*|skip\w*|leav\w*|left|drop\w*|remov\w*|minus|aside|instead|rather|but|filter\w*\s+out|avoid\w*|"
              r"save\s+for)")
# Words that name rows of a list: a part of a task with one of them and without the value asks for other rows.
_ROW_NOUN = r"\b(?:orders?|customers?|rows?|records?|entry|entries|items?|tables?|list|data|everything|results?)\b"
# A step that makes a file, in any words (QA16 round 8: "extract every page to a spreadsheet file").
_FILE_STEP = (r"\b(?:export\w*|download\w*|sav\w*|csv|files?|spreadsheets?|excel|xlsx|write|writing|create|creating|"
              r"produce|producing|make|making|extract\w*|colect\w*|gather\w*)\b")
# The words of a task to read, export or summarise a list that hold no condition on its rows (D57 after QA16 round 5).
# Not "include", "also", "too", "only if", "out", "but": they may change which rows are asked for.
_FILE_TASK_WORDS = frozenset("""
    find all every each list export exporting exported csv file files spreadsheet generate generating create make
    produce write summary summarise summarize summarising summarizing summarised summarized overview them it its they
    their these those this save saving download downloading as for full whole complete entire table tables page pages
    extract extracting read reading collect gather fetch retrieve order orders customer customers then by filter
    filtered filtering only just showing shown can you could would i want need like be at notice total totals
    """.split())


def _spelt(text: str) -> str:
    """Lower case with doubled letters single ("canceled" and "Cancelled" are one value) and straight quotes."""
    return re.sub(r"([a-z])\1", r"\1", text.lower().replace("\u2019", "'").replace("\u2018", "'"))


def task_filter(text: str, datasets: Iterable[list[dict[str, str]]]) -> tuple[dict[str, set[str]], dict[str, str]]:
    """What rows a text asks for, as far as code can tell (D57): the values of a table it names ("find all pending
    orders" -> {"Status": {"pending"}}), and the columns where that is unclear -> why. A value is a cell value without
    digits that names two or more rows of the data read, not a sign-in, site or question word ("Open", "Log in").
    Unclear: two or more values of one column ("pending and shipped", "not shipped or cancelled"), or one in a
    sentence with a word that may leave rows out ("don't include cancelled", "excluding every order with the status
    cancelled", "cancelled orders shouldn't be included")."""
    seen: Counter[tuple[str, str]] = Counter()
    for rows in datasets:
        for row in rows:
            for column, value in row.items():
                seen[(str(column), str(value).strip().lower())] += 1
    spelt = _spelt(text)
    named: dict[str, set[str]] = {}
    for (column, value), n in seen.items():
        if n >= 2 and value and not re.search(r"\d", value) and len(value.split()) <= 3 and \
                value not in _SETUP_WORDS | _PLAIN_WORDS and _named(_spelt(value), spelt):
            named.setdefault(column, set()).add(value)
    wanted: dict[str, set[str]] = {}
    unclear: dict[str, str] = {}
    if not named:
        return wanted, unclear
    # Turned round after QA16 round 5 ("dont need", "disregarding", "excl.", "w/o", a "Do not include:" line): a list
    # of words that leave rows out is never complete. A value is clear only when every word of the whole task is a
    # known word, a word of a column name, or a word of the data read; any other word makes the value unclear.
    known = {_spelt(w) for w in _SETUP_WORDS | _PLAIN_WORDS | _FILE_TASK_WORDS}
    for (column, value), _n in seen.items():
        for w in re.findall(r"[a-z]+", f"{column} {value}".lower()):
            if not re.fullmatch(_LEAVE_OUT, w):
                known.add(_spelt(w))
    text_words = re.sub(r"https?://\S+|\{demo\}\S*", " ", spelt)
    strange = sorted({w for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text_words)
                      if w not in known and not (w.endswith("s") and w[:-1] in known)
                      and not (re.search(r"(?:s|x|z|ch|sh)es$", w) and w[:-2] in known)})  # not "ones" = "on"
    phrase = re.search(rf"\b{_LEAVE_OUT}\b", text_words)  # known words that leave rows out together: "save for"
    if phrase and phrase.group(0) not in strange:
        strange = sorted([*strange, phrase.group(0)])
    # A sign may leave rows out too: "status != cancelled", "-cancelled", "(!cancelled)", "<>", "≠" (QA16 round 6).
    # Only letters, digits, spaces and plain punctuation; a hyphen only inside a word ("ORD-1013").
    sign = re.search(r"[^a-z0-9\s.,;:?'\"()-]|(?<![a-z0-9])-|-(?![a-z0-9])", text_words)
    if sign:
        strange = sorted([*strange, sign.group(0)])
    # Every part of the task that names rows must name the value: in "export all orders to a CSV file and summarise
    # the pending orders" the file is of all orders, and refusing it must not steer the model to the pending ones.
    # QA16 round 7: also "with", "for" ("export all orders to a CSV file with a summary of the pending orders").
    parts = [p for p in re.split(r"[,;.!?\n]+|\b(?:and|then|also|with|for|plus|while)\b", text_words) if p.strip()]
    # A part that only goes somewhere ("open the orders", "go to the orders page") names a place, not rows; but
    # "them" or "it" after it means those rows ("open all orders, export them and summarise the pending orders").
    # "All", "every", "whole" ... not right before the value ask for all rows ("export all to CSV", "every order"),
    # and a file step that names neither the value nor rows that name it is of other rows ("download the CSV").
    for values in named.values():
        val = "|".join(re.escape(_spelt(v)) for v in values)
        loose: list[str] = []
        rows_have_value: bool | None = None
        for p in parts:
            has_value = any(_named(_spelt(v), p) for v in values)
            pronoun = re.search(r"\b(?:them|it|they|those|these|its|their)\b", p)
            # "every page" only in a part that names the value ("all pending orders from every page", QA16 round 8)
            after = rf"(?!\W+(?:the\W+)?(?:{val}|pages?)\b)" if has_value else ""
            if re.search(rf"\b(?:al|every|each|whole|ful|entire|complete)\b{after}", p):
                loose.append(p.strip())
            elif has_value:
                rows_have_value = True
            elif re.search(_ROW_NOUN, p):
                if re.match(r"\s*(?:open|opening|go|navigate|visit|log|sign|click)\b", p):
                    rows_have_value = False
                elif not (pronoun and rows_have_value):  # "with their order number"
                    loose.append(p.strip())
            elif pronoun and rows_have_value is False:
                loose.append(p.strip())
            elif rows_have_value is not True and re.search(_FILE_STEP, p):
                loose.append(p.strip())
        if loose:
            strange = sorted([*strange, f'"{loose[0]}"'])
    for column, values in named.items():
        if len(values) > 1 or strange:
            unclear[column] = (f"the task names {' and '.join(sorted(values))} for {column}"
                               + (f" with words code does not understand ({', '.join(strange[:4])})" if strange
                                  else "")
                               + ", so code cannot tell which rows it asks for")
        else:
            wanted[column] = values
    return wanted, unclear


def states_count(summary: str, n: int, values: Set[str]) -> bool:
    """Does a summary state `n` as the count of a value, next to it ("15 orders with the status Shipped", "Shipped:
    15")? Not a 15 anywhere else in it ("30 shipped orders, the cheapest at 15", QA16)."""
    text = _spelt(summary)
    for value in values:
        v = re.escape(_spelt(value))
        if re.search(rf"(?<![\d.,]){n}(?![\d.,]*\d)(?:\W+(?:[a-z]+|of\W+(?:the\W+)?\d+)){{0,5}}?\W+{v}(?!\w)|"
                     rf"(?<!\w){v}\W*(?::|=|-|\(|\bcount\b|\btotal\b)?\W*{n}(?![\d.,]*\d)|"
                     rf"(?<!\w){v}(?:\W+[a-z]+){{1,2}}\W*[:=]\W*{n}(?![\d.,]*\d)", text):  # "Shipped orders: 15"
            return True
    return False


def task_values(text: str, datasets: Iterable[list[dict[str, str]]]) -> dict[str, set[str]]:
    """The values a text clearly asks for (see task_filter)."""
    return task_filter(text, datasets)[0]


def column_values(datasets: Iterable[list[dict[str, str]]]) -> dict[str, set[str]]:
    """Every value each column holds in the tables read, as `_spelt` writes them."""
    known: dict[str, set[str]] = {}
    for rows in datasets:
        for row in rows:
            for column, value in row.items():
                if str(value).strip():
                    known.setdefault(str(column), set()).add(_spelt(str(value).strip()))
    return known


def unread_value(text: str, rows: list[dict[str, str]], downloaded: bool = False) -> str | None:
    """Why a table cannot be judged, or None (D57 after QA16 rounds 12-14): a word of the task that is no sign-in,
    question or file word ("pending") is inside two or more cells, but fewer than two cells are just that word. Then
    the code cannot read the column that holds it and cannot tell whether the table holds only the rows asked.
    A downloaded file read as one column may be misread as a whole (every line quoted as one cell), so all its cells
    count. Otherwise only a column whose values repeat counts ("Pending payment", "● Pending",
    "Cancelled."), never one whose every value differs (names, e-mails): any wording of the task then works, and a
    name it looks up ("Olga Ivanova", T12) is no filter. Words of a record number ("ORD" of "ORD-1013") are none."""
    plain = {_spelt(w) for w in _SETUP_WORDS | _PLAIN_WORDS | _FILE_TASK_WORDS}
    spelt = _spelt(re.sub(r"https?://\S+|\{demo\}\S*", " ", text))
    words = {w for token in re.findall(r"[a-z0-9@_]+(?:['-][a-z0-9@_]+)*", spelt)
             if not re.search(r"[\d@_]", token) for w in re.findall(r"[a-z]+", token)}
    columns = {c for row in rows for c in row}
    if downloaded and len(columns) < 2:  # a file read as one column: misread as a whole
        groups = [[_spelt(str(v)).strip() for row in rows for v in row.values()]]
    else:
        groups = [[_spelt(str(row.get(c, ""))).strip() for row in rows] for c in sorted(columns)]
        groups = [g for g in groups if len(set(g)) < len(g)]  # values repeat: a status, not a name
    for word in sorted(words - plain):
        if len(word) < 3:
            continue
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])")
        for cells in groups:
            if sum(1 for c in cells if c == word) < 2 and sum(1 for c in cells if pattern.search(c)) >= 2:
                return (f"the task's word '{word}' is inside its cells, but code cannot read which column holds it, "
                        "so it cannot tell whether the file holds only the rows asked. Read the list on the site "
                        "with extract_table (all_pages=true) and save that instead")
    return None


def data_misfit(rows: list[dict[str, str]], part: tuple[int | None, int] | None,
                values: dict[str, set[str]], unclear: dict[str, str] | None = None,
                known: dict[str, set[str]] | None = None) -> str | None:
    """Why a table does not hold what was asked (D57), or None: it is one page of a longer list, some of its rows
    have another value in a column whose value the task names ("Status Shipped" in a file of the pending orders), or
    it has a column for which the task is unclear (then no table of it is accepted in code: a failure, never a wrong
    success)."""
    if not rows:  # a header-only export is no file of the rows asked (QA16 round 4)
        return "it holds no rows. Read the list the task asks for, then save or summarise it again"
    if part is not None:
        whole = f"the list has {part[1]}" if part[1] else "the list has more pages"
        return (f"it holds the {len(rows)} rows of one page, but {whole}. Read all pages (extract_table with "
                "all_pages=true) or use the site's own export")
    # A file whose column the code cannot read (a CSV shape it misparses, QA16 round 10) still holds the values:
    # one of that column's values in any cell, or in a column name, puts the column in the file.
    # As a word anywhere in a cell: '="Pending"' (an Excel text cell) or a whole line quoted as one cell (round 11).
    cells = {_spelt(str(c)) for row in rows for pair in row.items() for c in pair}

    def held(vals: set[str]) -> list[str]:
        return sorted(v for v in vals if any(re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", c) for c in cells))

    for column, why in sorted((unclear or {}).items()):
        if any(column in row for row in rows) or held((known or {}).get(column, set())):
            return why
    for column, wanted in sorted(values.items()):
        if not any(column in row for row in rows):
            stray = held((known or {}).get(column, set()) - {_spelt(w) for w in wanted})
            if stray:
                return (f"it holds '{stray[0]}', a {column} the task does not ask for, in a table whose {column} "
                        f"column code cannot read. Show only the {' or '.join(sorted(wanted))} rows on the site "
                        "(its filter), then read or export them again")
            continue
        other = [row for row in rows if str(row.get(column, "")).strip().lower() not in wanted]
        if other:
            asked = " or ".join(sorted(wanted))
            return (f"{len(other)} of its {len(rows)} rows have {column} '{other[0].get(column, '')}', not {asked} as "
                    f"the task asks. Show only the {asked} rows on the site (its filter), then read or export them "
                    "again")
    return None
