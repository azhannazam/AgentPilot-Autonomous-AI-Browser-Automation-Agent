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
from collections.abc import Iterable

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
