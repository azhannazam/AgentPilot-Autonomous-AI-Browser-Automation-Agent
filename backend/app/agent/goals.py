"""Did a finished plan do what the task asks for? (D50)

The model plans, and a new plan can lose part of the task: one run was asked to delete an order, planned only to sign in
again, and would have ended as a success. Three goals can be proven from what a run did: an answer was given, a file was
made, a named record was changed on the site.

This does not try to understand free text. It knows a few plain sentence forms ("delete order ORD-1022", "export ... to
CSV", "tell me ..."); any other wording is not checked, because failing a run that did its work is a mistake too.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.agent.hints import NO_RECORD

_POLITE_RE = re.compile(r"^\W*(?:(?:hi|hello|hey)\b\W*)?(?:(?:can|could|would|will) you\s+)?(?:please\s+|kindly\s+)?",
                        re.IGNORECASE)
_QUOTED_RE = re.compile(r"(?<!\w)(?:'[^'\n]*'|\"[^\"\n]*\"|\u2018[^\u2019\n]*\u2019|\u201c[^\u201d\n]*\u201d)(?!\w)")
# Where a request can begin: a sentence, or one more request in the same sentence.
_START = r"(?:^\s*|[.;,]\s+|\b(?:and|then|finally|please|lastly|you to)\s+)"
_NOT_RE = re.compile(r"\b(?:no\b(?!\.)|not|never|without|avoid|dismiss|undo|nothing|\w+n['\u2019]t|dont)\b",
                     re.IGNORECASE)
# With a condition the task may rightly end without the result; help texts talk about actions without asking for them.
_OPEN_END_RE = re.compile(r"\b(?:if|unless|when|whenever|whether|in case|try|already|where necessary|"
                          r"how (?:to|do|can|would|should))\b", re.IGNORECASE)

_KIND = r"(?:order|customer|product|invoice|ticket|user|account|booking)"
_CHANGE_RE = re.compile(
    _START + r"(?P<verb>delete|remove|mark|approve|reject|rename|archive|cancel|ship|update|edit|change|set)\s+"
    r"(?:the\s+(?:[\w-]+\s+){1,2}of\s+)?(?:the\s+)?"  # "the status of"
    r"(?:" + _KIND + r"\s+(?:(?:no|number|id)\.?\s+)?(?:(?P<prefix>[A-Z]{1,8})[-_#]?|#)?\d+|"
    r"(?P<bare>[A-Z]{2,8})[-_#]\d+)(?![\w-])"
    r"(?=\s*(?:$|[.,;:!?]|(?:as|to|from|and|then|in|on|at|for|with)\b))", re.IGNORECASE)
_NO_CHANGE = NO_RECORD | {"FY", "KB", "CW", "KW", "CVE", "WEEK"}
# Changed only in the browser, not on the site.
_LOCAL_RE = re.compile(r"\b(?:filters?|sort\w*|search\w*|views?|columns?|tabs?|selection|highlight|display\w*)\b",
                       re.IGNORECASE)

_END = r"(?=\s*(?:$|[.,;:!?)]|(?:and|then|with|of|from|for|containing|named|called)\b))"
_CSV = r"csv(?:[ -](?:file|format))?"
_FILE_RE = re.compile(
    _START + r"(?:(?:export|save|download|extract|write)\b[^.;]{0,120}?\b(?:to|as|into|in)\s+(?:an?\s+|the\s+)?"
    r"(?:new\s+|single\s+|separate\s+)?" + _CSV
    + r"|(?:export|save|download|create|generate)\s+an?\s+(?:new\s+)?" + _CSV + r")" + _END, re.IGNORECASE)

_ASK_RE = re.compile(
    _START + r"(?:tell\s+(?:me|us)\b|let\s+(?:me|us)\s+know\b|inform\s+(?:me|us)\b|"
    r"report\s+(?:back|how|which|what|who|(?:the|its|their|his|her)\s+"
    r"(?!(?:bug|issue|problem|error|abuse|spam|user|comment|post|page)\b))|"
    r"(?:write|create|generate|give\s+me|produce)\s+an?\s+(?:[\w-]+\s+)?summary\b|summari[sz]e\s+the\b)|"
    r"^\s*how\s+(?:many|much)\b|(?:^\s*|[.;]\s+)(?:what|which|who|whose|where|how\s+(?:many|much))\b[^.;]*\?",
    re.IGNORECASE)

# D58: a summary is a summary of data, not a sentence the judge accepted ("Pending orders found and exported to CSV",
# third chaos suite); "how many" asks a number; a page the task names by its address is read only once it is opened.
_SUMMARY_ASK_RE = re.compile(r"\b(?:write|create|generate|give\s+me|produce|make)\s+an?\s+(?:[\w-]+\s+)?summary\b|"
                             r"\bsummari[sz]e\b", re.IGNORECASE)
_HOW_MANY_RE = re.compile(r"\bhow\s+many\b", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+", re.IGNORECASE)

ANSWER, FILE, CHANGE, SUMMARY, PAGE = "answer", "file", "change", "summary", "page"
MESSAGES = {
    ANSWER: "The task asks for an answer, but none was given.",
    FILE: "The task asks for a CSV file, but none was saved.",
    CHANGE: "The task asks to change something on the site, but no change was accepted by it.",
    SUMMARY: "The task asks for a summary, but no summary of the rows it asks for was made (call summarise_data).",
    PAGE: "The task names a page to read, but the run never opened it.",
}


def asks_summary(instruction: str) -> bool:
    """Does the task ask for a summary ("generate a summary", "summarise the orders")?"""
    return _SUMMARY_ASK_RE.search(_sentences(instruction)) is not None


def asks_how_many(instruction: str) -> bool:
    return _HOW_MANY_RE.search(_sentences(instruction)) is not None


def named_pages(instruction: str) -> list[str]:
    """The addresses of pages the task names, with a path ("read the notice at http://shop/notice"); a bare site
    address ("open https://shop.example.net") names no page."""
    out = []
    for m in _URL_RE.finditer(instruction or ""):
        url = m.group(0).rstrip(".,;:!?")
        if urlsplit(url).path.strip("/"):
            out.append(url)
    return out


def same_page(a: str, b: str) -> bool:
    x, y = urlsplit(a), urlsplit(b)
    default = {"http": 80, "https": 443}
    return x.hostname == y.hostname and (x.port or default.get(x.scheme, 0)) == (y.port or default.get(y.scheme, 0)) \
        and x.path.rstrip("/") == y.path.rstrip("/")


def _sentences(instruction: str) -> str:
    return _QUOTED_RE.sub("it", _POLITE_RE.sub("", instruction or "", count=1))


def _change_verb(text: str) -> str | None:
    if _NOT_RE.search(text) or _OPEN_END_RE.search(text):
        return None
    for m in _CHANGE_RE.finditer(text):
        clause = m.group(0) + re.split(r"[.,;]|\b(?:and|then)\b", text[m.end():], maxsplit=1)[0]
        if not _LOCAL_RE.search(clause) and (m.group("bare") or m.group("prefix") or "").upper() not in _NO_CHANGE:
            return m.group("verb").lower()
    return None


def missing(instruction: str, *, answered: bool, files: bool, changed: bool, summarised: bool = True,
            opened: bool = True) -> str | None:
    """The first goal of the task that the run has surely not reached: "change", "page", "file", "answer",
    "summary" or None (a task with a condition or a "not" has none of the last four). `summarised`: a summary of
    the rows the task asks exists (or no data was read); `opened`:
    every page the task names by its address on a site the run reached was opened (D58)."""
    text = _sentences(instruction)
    if not changed and _change_verb(text):
        return CHANGE
    if _OPEN_END_RE.search(text) or _NOT_RE.search(text):
        return None  # also no page: "Do not open http://h/p" (QA17)
    if not opened:
        return PAGE
    if not files and _FILE_RE.search(text):
        return FILE
    if not answered and _ASK_RE.search(text):
        return ANSWER
    if not summarised and asks_summary(instruction):
        return SUMMARY
    return None

