"""Verification (spec 9.5, FR-VR-1, BR-5).

* ``check_action``: deterministic post-conditions from the tool's ``default_checks``.
* ``verify_step``: on ``step_done``. Order:
    1. built-in intent checks for export/CSV and summary steps (these produce files / text
       that never appear on the website, so they take precedence - documented deviation);
    2. the step's deterministic ``expected_check``;
    3. only when no deterministic check applies: an LLM VERIFY call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlsplit

from app.agent import prompts
from app.agent.llm.base import LLMRequest
from app.agent.llm.gateway import LLMGateway
from app.agent.observer import Observation, compact_json
from app.agent.tools.base import Check, Tool, ToolResult

EXPORT_RE = re.compile(r"\b(export|csv|download)\b", re.IGNORECASE)
SUMMARY_RE = re.compile(r"\b(summary|summari[sz]e|summari[sz]ing)\b", re.IGNORECASE)
LOGIN_RE = re.compile(r"\b(log\s?-?in|logging in|sign\s?-?in|signing in|authenticate)\b", re.IGNORECASE)

# Steps that only enter credentials ("Enter the test account username"). Planners split a sign-in into such steps.
# Every word must be on this list: "Enter the customer's email in the search box" is a different task (D38).
_ENTRY_VERBS = frozenset({"enter", "type", "input", "fill", "provide", "supply", "insert", "submit", "use"})
_CREDENTIAL_NOUNS = frozenset({"username", "password", "credentials", "credential", "email", "userid"})
# Where the credentials come from: "from the test account", not "from the page". What follows is still on the list.
_FROM_ACCOUNT_RE = re.compile(
    r"\bfrom (?!.*(?:(?<!\blogin )\bpage|\b(?:site|website|shop)\b(?! account))\b)(?:"
    r"(?=(?:(?:the|your|a|provided|given|stored|saved|valid|correct|test|demo|user|shop|site|website) )*"
    r"(?:account|login|user)\b(?! (?:page|fields?|form)\b))|"
    r"(?:(?:the|your|a) )?(?:[\w-]+ ){0,3}credentials?(?: set)?\b)")
_ENTRY_FILLER = frozenset({
    "the", "a", "an", "your", "and", "both", "as", "for", "of", "in", "into", "on", "to", "with", "using", "out", "s",
    "user", "test", "demo", "account", "provided", "given", "stored", "saved", "valid", "correct", "address",
    "field", "fields", "form", "box", "input", "textbox", "login", "page", "site", "website", "shop", "set"})


@dataclass
class StepVerdict:
    met: bool
    method: str
    checks: list[Check] = field(default_factory=list)
    reason: str = ""


def check_action(tool: Tool, args: dict[str, Any], before: Observation, after: Observation,
                 result: ToolResult) -> list[Check]:
    return tool.default_checks(before, after, args, result)


@dataclass
class StepEvidence:
    """What happened during the step, collected by the loop (deterministic inputs)."""

    artifacts: list[dict[str, Any]] = field(default_factory=list)  # {"kind","rows"}
    summaries: list[dict[str, Any]] = field(default_factory=list)  # summarise_data results
    table_rows: dict[str, list[dict[str, str]]] = field(default_factory=dict)  # data_ref -> rows
    earlier_files: list[str] = field(default_factory=list)  # files saved before this step started


def evaluate_expected_check(check: dict[str, Any], obs: Observation, ev: StepEvidence,
                            page_table: list[dict[str, str]] | None) -> Check:
    ctype = check.get("type")
    if ctype == "url_contains":
        ok = str(check["value"]).lower() in obs.url.lower()
        return Check("url_contains", ok, f"URL {obs.url}")
    if ctype == "text_visible":
        needle = str(check["text"]).lower()
        hay = " ".join([obs.text_excerpt, *obs.headings, *obs.alerts, obs.title]).lower()
        return Check("text_visible", needle in hay, f"'{check['text']}'")
    if ctype == "element_present":
        role, name = str(check["role"]).lower(), str(check["name"]).lower()
        ok = any(e.get("role") == role and name in str(e.get("name", "")).lower() for e in obs.elements)
        return Check("element_present", ok, f"{role} '{check['name']}'")
    if ctype == "artifact_exists":
        kind, min_rows = check["kind"], int(check.get("min_rows", 0) or 0)
        ok = any(a["kind"] == kind and int(a.get("rows") or 0) >= min_rows for a in ev.artifacts)
        if kind == "CSV" and not ok:  # a CSV download is stored as CSV too
            ok = any(a["kind"] == "DOWNLOAD" and int(a.get("rows") or 0) >= min_rows for a in ev.artifacts)
        return Check("artifact_exists", ok, f"{kind} with >= {min_rows} rows")
    if ctype == "table_all_rows_match":
        col, val = str(check["column"]), str(check["value"]).lower()
        rows = page_table or []
        ok = bool(rows) and all(str(r.get(col, "")).strip().lower() == val for r in rows)
        return Check("table_all_rows_match", ok, f"{len(rows)} visible rows, column {col} = {check['value']}")
    return Check("unknown_check", False, f"unsupported check {ctype}")


def builtin_intent_check(description: str, ev: StepEvidence,
                         misfit: Callable[..., str | None] | None = None,
                         earlier: list[dict[str, Any]] | None = None) -> Check | None:
    """A file or summary step is done by a file or summary made during it, but only one whose rows are what the task
    asks: never one page of a longer list, nor rows with another value than the one the task names (D57: unfiltered
    tables passed as "the pending orders"). `misfit(data_ref[, summary])` says why a table (or a summary of it)
    does not fit, or None."""
    if SUMMARY_RE.search(description):
        if not ev.summaries:
            if earlier:  # made one step early, of the rows the task asks (D58: T02 read all pages, then summarised)
                return Check("summary_produced", True, f"an earlier summary of {earlier[-1].get('data_ref')} is of "
                             "the data the task asks for")
            return Check("summary_produced", False, "no summary produced")
        reasons = [misfit(str(s.get("data_ref", "")), str(s.get("summary", ""))) if misfit else None
                   for s in ev.summaries]
        if all(reasons):
            ref = ev.summaries[-1].get("data_ref")
            return Check("summary_of_the_data_asked", False, f"the summary is of {ref}, which does not hold what the "
                         f"task asks: {reasons[-1]}. Then call summarise_data on the data that does")
        return Check("summary_produced", True, "summarise_data result exists, of the data the task asks for")
    if EXPORT_RE.search(description):
        files = [a for a in ev.artifacts if a["kind"] in ("CSV", "DOWNLOAD")]
        # The latest file decides: a wrong file saved before the right one stays, named as such in the result.
        why = misfit(str(files[-1]["data_ref"])) if files and misfit and files[-1].get("data_ref") else None
        if why:
            return Check("file_holds_the_data_asked", False, f"{files[-1]['name']} does not hold what the task asks: "
                         f"{why}. Then save the file again")
        ok = bool(files)
        detail = f"{len(files)} file(s) created during the step"
        if not ok and ev.earlier_files:  # done one step early: it counts once it is saved for this step
            detail += (f". {ev.earlier_files[-1]} was saved in an earlier step; to use it for this step, call save_csv "
                       "for it again now")
        return Check("export_file_created", ok, detail)
    return None


_SCROLL_ONLY_RE = re.compile(r"^\W*scroll\b", re.IGNORECASE)
# Every word of a scroll-only step must be on this list: a list of words that mean other work is never complete
# ("Scroll down and accept the terms"). A step with any other word is judged as before.
_SCROLL_WORDS = frozenset("""
    scroll scrolling down up to the a an of and if when as needed necessary required until all way further more rest
    remaining whole entire full fully through it its this that page bottom top end ensure make sure is are be visible
    loaded load reveal see view content contents everything section footer table list results rows items entries
    records data orders order products product customers customer related details information
    """.split())
_SCROLL_UP_RE = re.compile(r"\bup\b|\bto\s+the\s+top\b", re.IGNORECASE)


def only_scrolls(description: str) -> bool:
    """A step that does nothing but scroll ("Scroll down to reveal the table if necessary")."""
    words = re.findall(r"[a-z]+", description.lower())
    return bool(_SCROLL_ONLY_RE.search(description)) and all(w in _SCROLL_WORDS for w in words)


def scroll_direction(description: str) -> str:
    """Which way a scroll-only step goes: "up" to the top, else down."""
    return "up" if _SCROLL_UP_RE.search(description) else "down"


_PAGE_STEP_RE = re.compile(
    r"^\W*(?:(?:navigate|go|return|head)\s+(?:back\s+)?to|open|visit)\s+the\s+['\"]?([a-z][a-z ]{1,30}?)['\"]?\s+"
    r"(?:page|section|list)\W*$", re.IGNORECASE)
_LINK_STEP_RE = re.compile(
    r"^\W*click(?:\s+on)?\s+the\s+['\"]?([a-z][a-z ]{1,30}?)['\"]?\s+(?:link|tab|menu item)(?:\s+to\s+(?:navigate\s+to|"
    r"go\s+to|open|view|see|reach|access)\s+the\s+([a-z]+)[a-z' ]{0,40}?)?\W*$", re.IGNORECASE)
_ACTS = frozenset({"delete", "remove", "cancel", "log", "logout", "sign", "export", "download", "pay", "buy", "submit",
                   "approve", "reject", "confirm", "archive", "ship", "mark"})  # "Delete order", "Remove item": acts
_NOT_A_PAGE = frozenset({"delete", "remove", "log out", "logout", "sign out", "cancel", "export csv", "download"})


def page_step(description: str) -> tuple[str, str, str] | None:
    """A step that only opens a page ("Navigate to the customers page") or follows a link ("Click the Orders link"):
    ("page" or "link", the name, the first word of the page a link step names or ""). None for any other step."""
    for kind, pattern in (("link", _LINK_STEP_RE), ("page", _PAGE_STEP_RE)):
        m = pattern.match(description.strip())
        name = m.group(1).strip().lower() if m else ""
        if m and name not in _NOT_A_PAGE and name.split()[0] not in _ACTS:
            goal = (m.group(2) or "").lower() if kind == "link" else ""
            return kind, m.group(1).strip().lower(), "" if goal in ("next", "previous", "same") else goal
    return None


def _same_name(a: str, b: str) -> bool:
    a, b = a.strip().lower(), b.strip().lower()
    return bool(a) and (a == b or a + "s" == b or a == b + "s")


def page_is(name: str, obs: Observation) -> bool:
    """Is this the page with that name: the address is /name (a list, not a record below it), or the title before
    its site name, or the first heading, is the name (singular or plural)?"""
    path = [p for p in re.sub(r"^[a-z]+://[^/]+", "", obs.url.lower()).split("?")[0].split("/") if p]
    title = re.split(r"\s+[-\u2013\u2014|:]\s+", obs.title)[0]
    return (len(path) == 1 and _same_name(name, path[0].replace("-", " ").replace("_", " "))) or \
        _same_name(name, title) or bool(obs.headings and _same_name(name, obs.headings[0]))


# A step that only opens one record ("Click on the order link for ORD-1013", "Open order ORD-1013"): every other
# word must be on this list, so that "Delete order ORD-1013" or "Open ORD-1013 and mark it shipped" are never such
# steps.
_RECORD_ID_RE = re.compile(r"(?<![\w-])([A-Z]{1,8}[-_#]?\d{2,10})(?![\w-])")
_OPEN_WORDS = frozenset({"click", "open", "view", "go", "navigate", "visit"})  # not "select": that can tick a box
_RECORD_KINDS = frozenset({"order", "record", "entry", "item", "customer", "invoice", "product", "ticket"})
_RECORD_WORDS = _OPEN_WORDS | _RECORD_KINDS | frozenset("on to the a an its link page details detail for of".split())
# A page that acts on the record or says it is missing is not the record's page (QA15): "ORD-1013 | Confirm deletion",
# "Refund order ORD-1013", "Cancelled order ORD-1013", "Not found ORD-1013".
_NOT_THE_RECORD_RE = re.compile(
    r"\b(?:delet|remov|cancel|refund|edit|return|confirm|archiv|ship|mark|pay|approv|reject|submit|updat|chang|"
    r"creat|new|copy|clon|print|export|download|error|missing|invalid|sign|log|unauthori|forbidden|denied|"
    r"authenticat|verif|session|restrict|captcha|2fa|unavailab|search|result|sure)\w*|"
    r"\bnot\s+(?:found|available)\b|\bno\b|\baccess\b",
    re.IGNORECASE)


# Errors anywhere on the page, its alerts included (QA15 round 4); "Signed in as ..." is no error.
_RECORD_ERROR_RE = re.compile(
    r"\b(?:not\s+found|denied|forbidden|unauthori[sz]ed|permission|fail\w*|error\w*|unable|could\s*n[o']t|"
    r"can\s*n[o']t|wrong|too\s+many|rate\s+limit\w*|timed?\s*out|expired|invalid|withdrawn|missing|unavailable|"
    r"code\s+we\s+sent)\b|(?<![\w-])[45]\d\d(?![\w-])", re.IGNORECASE)  # "403", not ORD-450


# Any other heading or alert that says no or names a problem ("Order does not exist", "No such order", "Oops!",
# "Gone", "Maintenance", "Loading..."): the page is not shown as asked. "Signed in as ..." says nothing of the kind.
_PROBLEM_RE = re.compile(
    r"\b(?:not|no|never|none|n't|cannot|exist\w*|such|delet\w*|remov\w*|gone|oops|block\w*|problem\w*|down|"
    r"maintenance|loading|wait\w*|members?|instead|unexpected|sorry|retry|again|warning|alert|issue\w*|offline|"
    r"unknown|nothing|empty|hidden|preview|merged|draft|private|restricted|sign\s*in|log\s*in|signed\s+out|"
    r"session|archiv\w*|locked|duplicate)\b|n't\b",
    re.IGNORECASE)


# On the whole page, its text, dialog and overlays included (QA15 round 6): asking to sign in, access refused, an
# error or no connection. Not numbers ("Total 410.20") and not "Signed in as ...".
_BODY_ERROR_RE = re.compile(
    r"\b(?:(?:sign|log)\s*(?:in|on)\s+(?:required|to\s+(?:see|view|continue|access))|please\s+(?:sign|log)\s*(?:in|on)|"
    r"signed\s+out|logged\s+out|session\s+(?:has\s+)?(?:ended|expired)|not\s+found|could\s*n[o']t\s+be|"
    r"does\s*n[o']t\s+exist|no\s+such|access\s+(?:denied|blocked|restricted)|restricted\s+access|permission|"
    r"forbidden|unauthori[sz]ed|is\s+private|belongs\s+to\s+another|upgrade\s+to|hidden|offline|unreachable|"
    r"server\s+(?:busy|error)|try\s+(?:again\s+)?later|refresh\s+the\s+page|under\s+construction|coming\s+soon|"
    r"placeholder|merged\s+into|preview|draft|something\s+went\s+wrong|went\s+wrong|unknown\s+\w+|nothing\s+here|"
    # QA15 round 7: the usual wordings of web frameworks for errors, denied access and gone records.
    r"error\s+(?:occurred|loading|while)|an\s+error|network\s+error|unexpected\s+error|archived|"
    r"(?:failed|unable|could\s*n[o']t|can\s*n[o']t|cannot)\s+(?:to\s+)?(?:load|fetch|find|display|retrieve|open|show|get)|"
    r"not\s+(?:be\s+)?authori[sz]ed|(?:must|need\s+to|have\s+to)\s+(?:be\s+)?(?:sign|log)(?:ged|ed)?\s*(?:in|on|up)|"
    r"sign\s+(?:in|up)\s+or\s+sign|(?:do\s*n[o']t|do\s+not|no)\s+(?:have\s+)?access|access\b.{0,30}\bdenied|"
    r"insufficient\s+\w+|authentication\s+required|no\s+longer\s+(?:exists?|available)|"
    r"has\s+been\s+(?:deleted|archived|removed|locked|suspended)|account\s+(?:suspended|locked)|"
    r"service\s+unavailable|bad\s+gateway|request\s+failed|status\s+code\s+[45]\d\d|error\s*:?\s*[45]\d\d|"
    r"[45]\d\d\s+(?:service|not|bad|forbidden|internal|error|unauthori[sz]ed|gateway)|too\s+many\s+requests|"
    r"loading\b|not\s+available|admins?\s+only|only\s+the\s+(?:account\s+)?owner|verify\s+your|something\s+broke|"
    r"(?:logged|signed)\s+in\s+to\s+(?:view|see|continue|access))\b",
    re.IGNORECASE)


# QA15 round 8: phrase lists kept missing wordings, so the page's own text is judged word by word. A word here makes C
# leave the step to the model judge, as before D56: it can only refuse too much, never accept a wrong page.
_PROBLEM_WORDS = frozenset("""
    error errors failed fail failure unable cannot can't couldn't could not no none nothing empty unavailable
    unavailability available deleted delete removed remove archived purged trash invalid timed timeout retry again
    wait loading fetching connecting connection reconnect offline denied forbidden unauthorized unauthorised
    permission permissions permitted allowed required requires sign signin login log authenticate authentication
    verify verification confirm human robot captcha moment checking blocked locked disabled deactivated suspended
    closed restricted private hidden admin admins administrator administrators staff manager managers owner
    subscription subscribe upgrade payment maintenance down oops sorry problem issue went wrong exception typeerror
    undefined null uncaught http gateway refused lost reach expired session merged preview draft unknown missing
    gone isn't aren't doesn't don't won't exceeded limit throttled quota unauthenticated exist exists find access
    accessible inaccessible bad whoops account belongs different own mismatch csrf limited members premium withdrawn
    moved unexpected retrieving processing later soon refresh reload hang need permanently response can't
    wasn't weren't didn't hasn't haven't hadn't wouldn't shouldn't mustn't redirecting redirected initializing
    initialising preparing prepared unrecognized unrecognised vanished erased discarded withheld rejected busy
    interrupted downtime subscriber subscribers member membership trial plan register join unlock pro rights lack
    stand placeholder appear nan shortly service back
    select choose pick mean nonexistent confidential unpublished revoked destroyed expunged retracted masked
    protected disconnected reconnecting syncing retrying refreshing reloading outage overloaded conflict
    unprocessable unsupported broken dead crashed corrupted malformed stale cached sample lorem ipsum skeleton
    awaiting javascript browser
    """.split())
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u201c": '"', "\u201d": '"'})


def _says_a_problem(obs: Observation) -> bool:
    """Does any text of the page besides its first heading, its title and its own buttons and links ("Delete order",
    "Log out") hold one of _PROBLEM_WORDS? "Signed in as ..." holds none."""
    text = " ".join([obs.text_excerpt or "", *obs.headings[1:], *obs.alerts,
                     json.dumps(obs.dialog or "", ensure_ascii=False), *map(str, obs.overlays),
                     *obs.overlay_texts]).translate(_QUOTES)
    if obs.headings:
        text = text.replace(obs.headings[0].translate(_QUOTES), " ", 1)
    text = _without_element_names(text, obs)
    words = set(re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower()))
    return bool(words & _PROBLEM_WORDS) or any(w.endswith("n't") for w in words)  # "wasn't" (QA15 round 10)


# Problem words a page's own button or link may hold and still be set aside ("Delete order", "Log out", "Back to
# orders"); a "Retry" button or an "Order unavailable" link is read like the page's text (QA15 round 11).
_HARMLESS_NAME_WORDS = frozenset({"delete", "log", "back"})


def _without_element_names(text: str, obs: Observation) -> str:
    """The text without the names of the page's own buttons and links ("Delete order", "Log out"): whole words only,
    so a "Load" button never cuts "loading" (QA15 round 9), and only short names that are not a sentence, so a link
    "This order is unavailable. Back to orders" is still read (round 10)."""
    names = {str(e.get("name", "")).translate(_QUOTES).strip() for e in obs.elements if e.get("name")}
    for name in sorted((n for n in names if n and len(n.split()) <= 4 and not re.search(r"[.!?\u2026]", n)
                        and set(re.findall(r"[a-z]+", n.lower())) & _PROBLEM_WORDS <= _HARMLESS_NAME_WORDS),
                       key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return text


# Words a field value never is when capitalised ("Your", "The", "Please"): a sentence, not a name (QA15 round 10).
_SENTENCE_WORDS = frozenset("""
    a an the this that these those it its is are was were be been being am do does did has have had will would shall
    should can could may might must to of in on at by for from with as into about you your yours we our us they their
    them he she his her i me my please here there not no yes if or but so than then when while what which who whom
    why how all any some just still now soon yet already only also very more again back go see view open
    """.split())
# Lower-case words a field label may hold ("Order date", "Payment method").
_LABEL_WORDS = frozenset("""
    date note notes address method number name email phone status total amount id type city country code item items
    price quantity qty subtotal tax shipping billing payment customer created updated placed
    """.split())
_SIGNED_IN_RE = re.compile(r"\bSigned in as \S+", re.IGNORECASE)
# Capitalised words that are no field value: a placeholder or a short notice ("Details Pending", "TBD") (round 12).
_NOT_A_VALUE = frozenset("""
    details detail content contents info information data partial partially needed authorization approval credentials
    clearance security check adblock detected enable cookies encrypted moderation redacted withheld uh oh tbd tba xxx
    xxxx secret classified undisclosed hidden pending
    """.split()) - {"pending"}
# A value with digits: a number, an amount, a date, a time, a percentage or an id ("410.20", "$2384.22",
# "2026-01-29", "ORD-1013"); never "404NotFound" (QA15 round 12).
_VALUE_RE = re.compile(r"[#$\u20ac\u00a3]?(?:[A-Z]{1,5}-)?\d[\d.,:/\-]*%?")
# Names of buttons that dismiss an overlay: an overlay set apart from the page must have one ("Close").
_DISMISS_NAMES = frozenset({"close", "dismiss", "no thanks", "not now", "got it", "ok", "\u00d7", "x", "maybe later"})


def _only_fields(record: str, obs: Observation) -> bool:
    """Apart from its first heading, its own buttons and links, "Signed in as ..." and any overlay (each checked
    for problem words on its own), does the page hold only field labels and values: names and statuses that are
    capitalised, numbers, dates, ids and addresses ("Customer Liam Fischer Date 2026-01-29 Status Cancelled Total
    410.20")? A sentence ("The order wasn't found.", "Become a member to view.") is never a field (QA15 round 10:
    a list of problem words keeps missing wordings, so the record page is accepted on what it holds instead)."""
    overlays = [t.translate(_QUOTES) for t in obs.overlay_texts if t.strip()]
    if obs.overlays and not overlays:  # an overlay whose text was not read
        return False
    dismiss = [str(e.get("name", "")).strip() for e in obs.elements
               if str(e.get("name", "")).strip().lower() in _DISMISS_NAMES]
    if any(not any(re.search(rf"(?<!\w){re.escape(d)}(?!\w)", o) for d in dismiss) or _BODY_ERROR_RE.search(o)
           for o in overlays):  # only a notice one can close is set apart (QA15 round 12)
        return False
    parts = [obs.text_excerpt or "", *obs.headings[1:], *obs.alerts]
    text = " \n ".join(p.translate(_QUOTES) for p in parts)
    for overlay in sorted(overlays, key=len, reverse=True):
        text = text.replace(overlay, " \n ")
    if obs.headings:
        text = text.replace(obs.headings[0].translate(_QUOTES), " \n ", 1)
    for overlay in overlays:  # an overlay's own heading ("Spring sale!") is part of it
        for heading in obs.headings[1:]:
            if heading and heading.translate(_QUOTES) in overlay:
                text = text.replace(heading.translate(_QUOTES), " \n ")
    text = _without_element_names(_SIGNED_IN_RE.sub(" \n ", text), obs)
    if set(_RECORD_ID_RE.findall(" ".join([text, *overlays]))) - {record} or \
            re.search(r"[!?\u2026]|\.\.|\.(?=\s|$)", text):  # an id in an overlay too (QA15 round 11)
        return False
    tokens = [t for t in (t.strip(",:;()[]{}\"'|/*\u2013\u2014-") for t in text.split()) if t]
    if sum(bool(_VALUE_RE.fullmatch(t)) for t in tokens) < 2:  # labels without values: nothing of the record shown,
        return False  # so at least two values such as a date and a total (QA15 rounds 11 and 12)
    for token in tokens:
        if _VALUE_RE.fullmatch(token) or re.fullmatch(r"[^@\s]+@[^@\s]+\.\w+", token):
            continue
        if token.lower() in _LABEL_WORDS:
            continue
        if not re.fullmatch(r"[A-Z][a-z'\-]*", token) or token.lower() in _SENTENCE_WORDS | _NOT_A_VALUE or \
                token.lower() in _PROBLEM_WORDS or token.lower().endswith("n't"):
            return False
    return True


def record_step(description: str) -> str | None:
    """The record a step only opens, or None (D56)."""
    ids = set(_RECORD_ID_RE.findall(description))
    words = re.findall(r"[a-z]+", _RECORD_ID_RE.sub(" ", description).lower())
    if len(ids) != 1 or not words or words[0] not in _OPEN_WORDS or any(w not in _RECORD_WORDS for w in words):
        return None
    if len({w.rstrip("s") for w in words} & _RECORD_KINDS) > 1:  # "the invoice for order ORD-1013" (QA15)
        return None
    # "The customer of ORD-1013" is another page; "for" only in "the order link for", "the details page for" (round 5).
    if "of" in words or any(w == "for" and (i == 0 or words[i - 1] not in ("link", "page", "details", "detail"))
                            for i, w in enumerate(words)):
        return None
    return ids.pop()


def record_is(record: str, obs: Observation, step: str = "") -> bool:
    """Is this the page of that record: its first heading (or, without one, its title before the site name) is the
    record, after at most two words that are the kind of record the step names ("Order ORD-1013") or "details", and
    nothing in its title or heading acts on the record or says it is missing?"""
    obs = replace(obs, title=(obs.title or "").translate(_QUOTES),  # "can’t" is "can't" (QA15 round 9)
                  headings=[h.translate(_QUOTES) for h in obs.headings],
                  alerts=[a.translate(_QUOTES) for a in obs.alerts],
                  text_excerpt=(obs.text_excerpt or "").translate(_QUOTES),
                  overlays=[str(o).translate(_QUOTES) for o in obs.overlays],
                  overlay_texts=[str(o).translate(_QUOTES) for o in obs.overlay_texts])
    title = obs.title
    heading = obs.headings[0] if obs.headings else ""
    if _NOT_THE_RECORD_RE.search(" ".join([title, *obs.headings])) or \
            _RECORD_ERROR_RE.search(" ".join([title, *obs.headings, *obs.alerts])) or \
            set(_RECORD_ID_RE.findall(" ".join([title, *obs.headings, *obs.alerts]))) - {record} or \
            any(_PROBLEM_RE.search(text) for text in [*obs.headings[1:], *obs.alerts]) or \
            _PROBLEM_RE.search(title) or \
            _BODY_ERROR_RE.search(" ".join([title, *obs.headings, *obs.alerts, obs.text_excerpt or "",
                                            json.dumps(obs.dialog or ""), *map(str, obs.overlays)])) or \
            _says_a_problem(obs) or obs.dialog or not _only_fields(record, obs):  # QA15 rounds 6, 8, 10
        return False
    kinds = (_RECORD_KINDS & set(re.findall(r"[a-z]+", step.lower()))) | {"details", "detail"}
    text = heading or re.split(r"\s+[-\u2013\u2014|:]\s+", title)[0]
    m = re.fullmatch(rf"\W*((?:[A-Za-z]+\s+){{0,2}}){re.escape(record)}\W*", text.strip())
    return m is not None and set(m.group(1).lower().split()) <= kinds


SEARCH_STEP_RE = re.compile(r"^\W*search(?:es|ing)?\b", re.IGNORECASE)
_NO_LOGIN_RE = re.compile(r"\b(?:without|not|never|no need to|don't|do not|no)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)


# "Don't forget to log in", "must not skip the log in step": a negation that still asks for it.
_STILL_ASKED_RE = re.compile(r"\b(?:forget|skip|fail|miss)\w*\s+(?:\w+\s+){0,2}$", re.IGNORECASE)


def asks_to_sign_in(text: str) -> bool:
    """Does a task ask to sign in? Not "Without logging in, open ...": every mention may be negated."""
    return any(not _NO_LOGIN_RE.search(before) or _STILL_ASKED_RE.search(before)
               for before in (text[max(0, m.start() - 40):m.start()] for m in LOGIN_RE.finditer(text)))


def has_password_field(obs: Observation) -> bool:
    return any(e.get("type") == "password" for e in obs.elements)


def is_credential_entry_step(description: str) -> bool:
    """A step whose whole text is about entering sign-in credentials, and nothing else (D38)."""
    text = description.lower()
    for pattern, word in ((r"\be-mail\b", "email"), (r"\buser[\s-]name\b", "username"),
                          (r"\buser[\s-]id\b", "userid"), (r"\b(log|sign)[\s-]?in\b", "login")):
        text = re.sub(pattern, word, text)
    text = _FROM_ACCOUNT_RE.sub(" ", re.sub(r"['\"\u2018\u2019\u201c\u201d](?!s\b)", "", text))
    words = re.findall(r"\w+", text)
    return bool(words) and words[0] in _ENTRY_VERBS and any(w in _CREDENTIAL_NOUNS for w in words) and all(
        w in _CREDENTIAL_NOUNS or w in _ENTRY_FILLER for w in words[1:])


def credential_asked(description: str) -> str | None:
    """For a step that only fills in one field of a sign-in form ("Enter the username"): "username" or "password"."""
    text = re.sub(r"['\"\u2018\u2019\u201c\u201d](?!s\b)", "", description.lower())
    text = re.sub(r"\b(?:on|in|into|of) the (?:log|sign)[\s-]?in (?:page|form)\b(?:s\b)?", " ", text)  # only says where
    if not is_credential_entry_step(description) or re.match(r"\W*submit\b", text) or "credential" in \
            _FROM_ACCOUNT_RE.sub(" ", text) or LOGIN_RE.search(text):
        return None
    password = re.search(r"\bpassword\b", text) is not None
    username = re.search(r"\b(?:user[\s-]?(?:name|id)|e-?mail)\b", text) is not None
    return None if password == username else "password" if password else "username"


def is_sign_in_step(description: str) -> bool:
    if EXPORT_RE.search(description) or SUMMARY_RE.search(description):
        return False
    return bool(LOGIN_RE.search(description)) or is_credential_entry_step(description)


def page_shown(obs: Observation) -> bool:
    """False while a dialog hides the page or the browser shows an error page: a missing sign-in form proves
    nothing there."""
    return obs.dialog is None and obs.load_state != "unresponsive" and not obs.url.startswith("chrome-error:")


def _nothing_to_fill_in(obs: Observation) -> bool:
    """No text field on the page except searches. A credential-entry step may be about any field that is there,
    whatever its label says; with a shortened observation there may be more fields than shown."""
    return not obs.truncated and not any(
        e.get("type") == "password" or (e.get("role") in ("textbox", "combobox") and e.get("tag") != "select"
                                        and not (e.get("_form") or {}).get("search")) for e in obs.elements)


# A sign-in is not finished on a page that asks for a second proof. Such pages can only be recognised by their wording
# (D38 names this limit); an ordinary page taken for one costs little: the model then reports the step itself.
CODE_FIELD_RE = re.compile(
    r"\bcode\b|\bpin\b|\b(otp|passcode|one.time|sms|captcha)\b|\bverification\b|\bauthenticat\w+|"
    r"\b(security|recovery) (code|key|question|answer)\b|\btotp\b|"
    r"\bdigit \d|\bcharacters you see\b|\b(first pet|maiden name)\b",
    re.IGNORECASE)
OTHER_CODE_RE = re.compile(
    r"\b(postal|post|zip|promo\w*|discount|coupon|voucher|gift|referral|country|area|product|item|article|sku|bar|qr|"
    r"colou?r|source|currency|language|dial\w*|tax|department|project|cost|customer|order|branch|sort)\W+code\b",
    re.IGNORECASE)
CODE_PAGE_RE = re.compile(
    r"\b(two|2|multi).?(step|factor)\b|\b(2fa|mfa|otp|one.time|captcha|passcode)\b|\bverif(y|ication)\b|"
    r"\bauthenticat(ion|or|e)\b|\b(login|sign.?in|access|confirmation|security) code\b|\bsecurity (check|question)\b|"
    r"\bapprove\b.*\b(sign|log).?in\b|\bcheck your (e-?mail|inbox|phone|messages|device)\b|\bone more step\b|"
    r"\benter\b.*\b(code|pin)\b|\bconfirm (your identity|(that )?it'?s you)\b|\btrust this (device|browser|computer)\b|"
    r"\bare you (a )?(human|robot)\b|\bnot a robot\b", re.IGNORECASE)
OFFER_RE = re.compile(r"\W*(protect|set up|enable|turn on|add|manage|activate|try|learn)\b", re.IGNORECASE)
SIGN_IN_LABEL_RE = re.compile(r"\W*(log|sign)[ -]?(in|on)\W*", re.IGNORECASE)


def past_sign_in(obs: Observation) -> bool:
    """The page is one a signed-in user sees: no password field, no "Sign in" link or button, and no request for a
    code (two-step sign-in is only half done there)."""
    if has_password_field(obs) or any(e.get("role") in ("link", "button") and SIGN_IN_LABEL_RE.fullmatch(
            str(e.get("name", ""))) for e in obs.elements):
        return False
    names = [str(e.get("name", "")) for e in obs.elements
             if e.get("role") in ("textbox", "spinbutton") and not (e.get("_form") or {}).get("search")]
    if any(e.get("_code") for e in obs.elements) or any(
            CODE_FIELD_RE.search(OTHER_CODE_RE.sub(" ", n)) for n in names):
        return False
    path = re.sub(r"[-_/.]+", " ", urlsplit(obs.url).path)
    return not any(CODE_PAGE_RE.search(t) and not OFFER_RE.match(t) for t in (path, obs.title, *obs.headings))


def _signed_in_page(description: str, obs: Observation) -> bool:
    return past_sign_in(obs) and (bool(LOGIN_RE.search(description)) or _nothing_to_fill_in(obs))


def login_intent_check(description: str, signed_in_during_step: bool, obs: Observation) -> Check | None:
    """Deterministic check for a sign-in step (documented deviation, D15).

    Applies only to a step whose description is about signing in, and only when the site accepted a sign-in with a
    stored password during the step (``RunContext.sign_ins``, D38). It passes when the form is gone.
    """
    if not signed_in_during_step or not is_sign_in_step(description) or not page_shown(obs):
        return None
    ok = _signed_in_page(description, obs)
    return Check("login_form_left", ok,
                 "the sign-in form is gone" if ok else "a password field is still shown")


def login_already_done(description: str, signed_in: bool, obs: Observation) -> Check | None:
    """A sign-in step that starts when this run is signed in, with no sign-in form on the page, is already done (the
    model signed in during an earlier step). Returns a passing check, or None when the rule does not apply. For a
    credential-entry step ("Enter the username", D38) the page must have no field to fill in at all."""
    if not signed_in or not is_sign_in_step(description) or not page_shown(obs):
        return None
    if not _signed_in_page(description, obs):
        return None
    return Check("already_signed_in", True,
                 "already signed in earlier in this run (the site accepted the password, no sign-in form shown)")


async def llm_verify(gateway: LLMGateway, run_id: int, *, step: dict[str, Any], evidence: str,
                     obs: Observation, max_calls: int, data_read: str = "") -> StepVerdict:
    read = f"<data_read>{data_read}</data_read>\n" if data_read else ""
    msgs = [
        {"role": "system", "content": prompts.load("verify")},
        {"role": "user", "content": (
            f"STEP: {step['description']}\nSUCCESS CRITERIA: {step['success_criteria']}\n"
            f"CLAIMED EVIDENCE: {evidence.replace('</', '<' + chr(92) + '/')}\n{read}"
            f"<page_state>{compact_json(obs.to_prompt_dict())}</page_state>")},
    ]
    schema = {"type": "object", "required": ["met", "reason"],
              "properties": {"met": {"type": "boolean"}, "reason": {"type": "string"}}}
    resp = await gateway.call(run_id, LLMRequest(purpose="VERIFY", messages=msgs, json_schema=schema,
                                                 context={"step": step, "observation": obs.to_prompt_dict()}),
                              max_calls=max_calls)
    try:
        m = re.search(r"\{.*\}", resp.content, re.DOTALL)
        obj = json.loads(m.group(0) if m else resp.content)
        met = obj.get("met") is True
        reason = str(obj.get("reason", ""))[:300]
    except (json.JSONDecodeError, AttributeError):
        gateway.mark_invalid(run_id)
        met, reason = False, "verifier output was not valid JSON"
    return StepVerdict(met=met, method="llm", checks=[Check("llm_judged_success_criteria", met, reason)],
                       reason=reason)
