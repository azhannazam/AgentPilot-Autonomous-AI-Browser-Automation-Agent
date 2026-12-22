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
from dataclasses import dataclass, field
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


def builtin_intent_check(description: str, ev: StepEvidence) -> Check | None:
    if SUMMARY_RE.search(description):
        ok = any(s.get("numbers_ok") for s in ev.summaries) or bool(ev.summaries)
        return Check("summary_produced", ok, "summarise_data result exists" if ok else "no summary produced")
    if EXPORT_RE.search(description):
        files = [a for a in ev.artifacts if a["kind"] in ("CSV", "DOWNLOAD")]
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
