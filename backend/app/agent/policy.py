"""Policy gate (spec 9.6, 12.2, BR-1/2/3, FR-VR-6). Pure functions only, fully unit-tested.

The model can only ever *add* approval requirements (``MODEL_FLAGGED``); nothing it outputs
can remove a rule match or unblock a blocked action.
"""

from __future__ import annotations

import functools
import ipaddress
import re
import socket
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.agent.observer import Observation
from app.agent.secrets import find_placeholders
from app.agent.validator import NormalisedCall

BLOCKED_SCHEMES = {"file", "chrome", "javascript", "data", "about", "chrome-extension", "view-source", "blob"}
PATTERN_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:[0-9]{1,5})?$")


# ---------------------------------------------------------------------------- allow-list
def validate_host_pattern(pattern: str) -> str:
    """Normalise and validate an allow-list pattern: host[:port] or *.domain (no bare '*')."""
    p = (pattern or "").strip().lower()
    if not p or p == "*" or not PATTERN_RE.match(p):
        raise ValueError("Pattern must be host[:port] or *.domain[:port] (a bare '*' is not allowed).")
    host, _, port = p.partition(":")
    if port and not 1 <= int(port) <= 65535:
        raise ValueError("The port must be between 1 and 65535.")
    if host.startswith("*.") and ("." not in host[2:] or host[2:] == "localhost" or host.endswith(".localhost")):
        raise ValueError("A wildcard needs a registered domain such as *.example.com (not *.com or *.localhost).")
    return p


def _split_host_port(netloc: str) -> tuple[str, int | None]:
    netloc = netloc.lower().rsplit("@", 1)[-1]
    if netloc.startswith("["):  # IPv6 literal
        host, _, rest = netloc[1:].partition("]")
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else None
        return host, port
    host, sep, port_s = netloc.partition(":")
    return host, (int(port_s) if sep and port_s.isdigit() else None)


def host_matches(netloc: str, pattern: str) -> bool:
    """Exact host[:port] match, or ``*.domain`` for subdomains. A pattern without a port only
    matches the default ports (none given / 80 / 443)."""
    host, port = _split_host_port(netloc)
    p_host, p_port = _split_host_port(pattern)
    if p_port is None:
        if port not in (None, 80, 443):
            return False
    elif port != p_port:
        return False
    if p_host.startswith("*."):
        base = p_host[2:]
        return host.endswith("." + base)
    return host == p_host


def _is_private_literal(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):  # *.localhost resolves to loopback in browsers
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def is_host_allowed(netloc: str, patterns: list[str]) -> bool:
    host, _ = _split_host_port(netloc)
    for pat in patterns:
        if host_matches(netloc, pat):
            # Private-network protection (12.2): loopback/private addresses must be listed
            # explicitly - a wildcard can never reach them.
            if pat.startswith("*.") and (_is_private_literal(host) or _resolves_private(host)):
                continue
            return True
    return False


@functools.lru_cache(maxsize=256)
def _resolves_private(host: str) -> bool:
    """A wildcard match must not reach the local network through DNS (for example *.nip.io names that resolve
    to 127.0.0.1). Unresolvable names are allowed here: the browser cannot reach them either."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    return any(_is_private_literal(str(info[4][0]).split("%")[0]) for info in infos)


def check_url(url: str, patterns: list[str]) -> tuple[str, str] | None:
    """Return (code, message) if navigation to ``url`` must be blocked, else None."""
    url = url.strip()
    # Browsers treat '\\' as '/' in http(s) URLs, so "http://evil.com\\@allowed/" would reach evil.com while
    # urlsplit sees "allowed" (QA finding, Phase 3). Backslashes, whitespace and control characters are refused.
    if "\\" in url or any(ord(ch) < 33 or ord(ch) == 127 for ch in url):
        return "INVALID_URL", "The URL contains characters that are not allowed (backslash, space or control)."
    try:
        parts = urlsplit(url)
    except ValueError:
        return "INVALID_URL", "The URL could not be parsed."
    scheme = parts.scheme.lower()
    if scheme in BLOCKED_SCHEMES:
        return "URL_SCHEME_BLOCKED", f"'{scheme}:' URLs are never allowed."
    if scheme not in ("http", "https") or not parts.netloc:
        return "INVALID_URL", "Only absolute http(s) URLs can be opened."
    if not is_host_allowed(parts.netloc, patterns):
        return "DOMAIN_NOT_ALLOWED", f"{parts.netloc} is not on the allow-list."
    return None


# ---------------------------------------------------------------------------- policy decision
@dataclass
class PolicyContext:
    allowed_patterns: list[str]
    start_host: str | None
    visited_hosts: set[str]
    demo_host: str
    credential_hosts: dict[str, str]  # credential name -> host_pattern (names only, never secrets)
    keywords: list[str]
    rules: dict[str, bool]
    approve_credentials_once: bool = True
    approved_login_form: str | None = None  # key of the form a person approved credential entry into (D36)
    approved_credentials: set[str] = field(default_factory=set)
    download_sensitive_on_demo_host: bool = False


@dataclass
class PolicyDecision:
    blocked: bool = False
    code: str | None = None
    message: str | None = None
    sensitive: bool = False
    reasons: list[str] = field(default_factory=list)
    credential_names: list[str] = field(default_factory=list)

    def block(self, code: str, message: str) -> PolicyDecision:
        self.blocked, self.code, self.message = True, code, message
        return self

    def add(self, reason: str, enabled: bool) -> None:
        if enabled and reason not in self.reasons:
            self.reasons.append(reason)
            self.sensitive = True


# Authentication phrases that contain a keyword ("sign") but are not sensitive actions: the
# reference flow (spec 10.1) clicks "Sign in" without approval and FORM_SUBMIT exempts login
# forms. Removed before keyword matching (documented deviation in docs/technical-design.md).
BENIGN_PHRASES = ("sign in", "signin", "sign-in", "sign out", "signout", "sign-out", "signing in", "signed in",
                  "signing out", "signed out")


# Latin lookalikes from Cyrillic and Greek that survive NFKC (QA finding, Phase 3: "Dеlete" with a Cyrillic е).
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "һ": "h", "ӏ": "l", "к": "k", "м": "m", "т": "t", "в": "b", "н": "h", "ո": "n",
    "α": "a", "ο": "o", "ρ": "p", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "τ": "t", "υ": "u", "χ": "x",
})


def normalise_label(text: str) -> str:
    """Fold a label for keyword matching: NFKC, drop invisible format characters (zero-width space, soft
    hyphen...), map lookalike letters, lowercase, collapse whitespace."""
    t = unicodedata.normalize("NFKC", text or "")
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf")
    t = t.translate(_CONFUSABLES).lower()
    return re.sub(r"\s+", " ", t)


def _keyword_regex(k: str) -> str:
    """Single words of 5+ letters also match their other forms: delete -> deleting/deletion, remove -> removal,
    cancel -> cancellation, purchase -> purchasing. Short words (pay, buy, send, sign) match as words with common
    endings (payment, paying, buys, signed), but not inside other words (design, payload). Phrases allow up to two
    words in between ("close my account")."""
    if " " in k:
        return r"(?<![a-z])" + r"(?:\s+[a-z]+){0,2}\s+".join(re.escape(w) for w in k.split()) + r"(?![a-z])"
    if len(k) >= 5:
        stem = k[:-1] if k.endswith("e") else k
        return r"(?<![a-z])" + re.escape(stem)
    return r"(?<![a-z])" + re.escape(k) + r"(?:s|es|ed|ing|ment|ments)?(?![a-z])"


def keyword_match(name: str, keywords: list[str]) -> str | None:
    lowered = normalise_label(name)
    for phrase in BENIGN_PHRASES:  # whole words: "sign insurance" is not "sign in"
        lowered = re.sub(r"(?<![a-z])" + re.escape(phrase) + r"(?![a-z])", " ", lowered)
    for kw in keywords:
        k = normalise_label(kw).strip()
        if k and re.search(_keyword_regex(k), lowered):
            return kw
    return None


def is_sign_out_label(name: str) -> bool:
    """The control is called "Log out" / "Sign out", at most with the account's address or "of all devices": it ends the
    session and changes no data."""
    return re.fullmatch(r"\W*(log|sign)[ -]?(out|off)( (of|from) all( (devices|sessions))?)?( \(?[^\s@]+@[^\s@]+)?\W*",
                        normalise_label(name).strip()) is not None


def _labels(el: dict[str, Any] | None) -> str:
    """Everything the element is called: accessible name plus the untruncated aria-label, text and title."""
    if not el:
        return ""
    return f"{el.get('name', '')} | {el.get('_policy_text', '')}"


def _is_login_form(form: dict[str, Any] | None) -> bool:
    """One password + one username field and nothing else (observer). A password-only form is not a login."""
    return bool(form and form.get("login"))


def is_approved_login_form(form: dict[str, Any] | None, approved_key: str | None) -> bool:
    """The one rule for the sign-in exemption, shared by this policy and the write guard (D36): a sign-in form,
    and the very one a person approved credential entry into. Page wording alone can be made to look right."""
    return _is_login_form(form) and approved_key is not None and (form or {}).get("key") == approved_key


def _is_data_form(form: dict[str, Any] | None) -> bool:
    return bool(form and not form.get("search") and form.get("data_fields", 0) > 0)


def _sends_data(el: dict[str, Any] | None) -> bool:
    """Submitting from ``el`` sends data: the form is not GET (or a dialog's own form), even with no field to fill in,
    such as a "Log out" or "Archive" button. A submit button may override the form's method. The write guard would
    block it, so a person is asked first (D39)."""
    form = (el or {}).get("_form")
    if not el or not form:
        return False
    own = el.get("_submit_method") or form.get("method") if el.get("_submit") else form.get("enter_method")
    return (own or form.get("method") or "get") not in ("get", "dialog")


def evaluate(call: NormalisedCall, obs: Observation, ctx: PolicyContext) -> PolicyDecision:
    d = PolicyDecision()
    rules = ctx.rules
    el = obs.element(str(call.args.get("element_id"))) if "element_id" in call.args else None

    if el is not None and (el.get("role") == "file" or el.get("type") == "file"):
        return d.block("FILE_UPLOAD_BLOCKED", "File-upload controls cannot be used (v1).")

    if call.tool == "navigate":
        url = str(call.args.get("url", ""))
        blocked = check_url(url, ctx.allowed_patterns)
        if blocked:
            return d.block(*blocked)
        host = urlsplit(url).netloc.lower()
        if ctx.start_host and host != ctx.start_host and host not in ctx.visited_hosts:
            d.add("FIRST_VISIT_NEW_HOST", rules.get("FIRST_VISIT_NEW_HOST", True))

    elif call.tool == "type_text":
        text = str(call.args.get("text", ""))
        refs = find_placeholders(text)
        names = sorted({n for n, _ in refs})
        for name in names:
            pattern = ctx.credential_hosts.get(name)
            if pattern is None:
                return d.block("UNKNOWN_CREDENTIAL", f"No credential set named '{name}' is available to this run."
                               + (f" Use {{{{cred:{next(iter(ctx.credential_hosts))}.username}}}} and "
                                  f"{{{{cred:{next(iter(ctx.credential_hosts))}.password}}}}."
                                  if ctx.credential_hosts else ""))
            if not host_matches(obs.host, pattern):
                return d.block("CREDENTIAL_HOST_MISMATCH",
                               f"Credential '{name}' may only be used on {pattern}, not {obs.host}.")
        d.credential_names = names
        is_password_field = bool(el and el.get("type") == "password")
        needs_cred_approval = any(not (ctx.approve_credentials_once and n in ctx.approved_credentials)
                                  for n in names)
        if (names and needs_cred_approval) or (is_password_field and not names):
            d.add("CREDENTIAL_ENTRY", rules.get("CREDENTIAL_ENTRY", True))
        if call.args.get("press_enter") and el is not None:
            form = el.get("_form")
            # An approval of this very credential entry also covers the Enter that submits the sign-in form.
            covered = is_approved_login_form(form, ctx.approved_login_form) or (
                _is_login_form(form) and bool(names) and needs_cred_approval and d.sensitive)
            if (_is_data_form(form) or _sends_data(el)) and not covered:
                d.add("FORM_SUBMIT", rules.get("FORM_SUBMIT", True))

    elif call.tool in ("click", "click_and_download"):
        if keyword_match(_labels(el), ctx.keywords):
            d.add("DESTRUCTIVE_KEYWORD", rules.get("DESTRUCTIVE_KEYWORD", True))
        if el is not None and el.get("_submit"):
            form = el.get("_form")
            if (_is_data_form(form) or _sends_data(el)) and \
                    not is_approved_login_form(form, ctx.approved_login_form):
                d.add("FORM_SUBMIT", rules.get("FORM_SUBMIT", True))
        if call.tool == "click_and_download":
            on_demo = obs.host == ctx.demo_host
            if not on_demo or ctx.download_sensitive_on_demo_host:
                d.add("DOWNLOAD", rules.get("DOWNLOAD", True))

    elif call.tool == "press_key":
        if call.args.get("key") == "Enter":
            # Enter activates the focused control like a click (QA finding, Phase 3: Enter on a focused
            # "Delete account" button). Unknown focus fails closed: any data form or any destructive control.
            focused = obs.element(obs.focused) if obs.focused else None
            candidates = [focused] if focused is not None else list(obs.elements)
            if any(keyword_match(_labels(e), ctx.keywords) for e in candidates
                   if e.get("role") in ("button", "link", "menuitem", "tab", "option", "checkbox", "switch")
                   or e.get("_submit")):
                d.add("DESTRUCTIVE_KEYWORD", rules.get("DESTRUCTIVE_KEYWORD", True))
            if any(_is_data_form(e.get("_form")) and not is_approved_login_form(e.get("_form"), ctx.approved_login_form)
                   for e in candidates):
                d.add("FORM_SUBMIT", rules.get("FORM_SUBMIT", True))
            if focused is not None and _sends_data(focused) and \
                    not is_approved_login_form(focused.get("_form"), ctx.approved_login_form):
                d.add("FORM_SUBMIT", rules.get("FORM_SUBMIT", True))

    elif call.tool == "set_checked":
        if keyword_match(_labels(el), ctx.keywords):
            d.add("DESTRUCTIVE_KEYWORD", rules.get("DESTRUCTIVE_KEYWORD", True))

    elif call.tool == "select_option":
        # Choosing "Delete account" in a dropdown may act at once (an onchange handler); the write guard in the
        # browser also stops an unapproved request (QA finding, Phase 3).
        if keyword_match(f"{_labels(el)} | {call.args.get('option', '')}", ctx.keywords):
            d.add("DESTRUCTIVE_KEYWORD", rules.get("DESTRUCTIVE_KEYWORD", True))

    elif call.tool == "handle_dialog":
        if call.args.get("accept") and obs.dialog and obs.dialog.get("type") in ("confirm", "beforeunload"):
            d.add("DIALOG_ACCEPT", rules.get("DIALOG_ACCEPT", True))

    if call.model_flagged:
        # Always honoured: the model can only add approval requirements.
        d.add("MODEL_FLAGGED", True)
    return d


# ---------------------------------------------------------------------------- limits
@dataclass
class Usage:
    actions: int = 0
    llm_calls: int = 0
    retries: int = 0
    replans: int = 0
    elapsed_s: float = 0.0


LIMIT_CODES = {
    "max_actions_per_run": "MAX_ACTIONS",
    "max_llm_calls_per_run": "MAX_LLM_CALLS",
    "max_run_seconds": "MAX_DURATION",
    "max_replans_per_run": "MAX_REPLANS",
}


def check_limits(usage: Usage, limits: dict[str, Any]) -> tuple[str, str] | None:
    """Return (failure_code, limit_name) for the first limit that is exhausted."""
    if usage.actions >= int(limits["max_actions_per_run"]):
        return LIMIT_CODES["max_actions_per_run"], "max_actions_per_run"
    if usage.llm_calls >= int(limits["max_llm_calls_per_run"]):
        return LIMIT_CODES["max_llm_calls_per_run"], "max_llm_calls_per_run"
    if usage.elapsed_s >= float(limits["max_run_seconds"]):
        return LIMIT_CODES["max_run_seconds"], "max_run_seconds"
    return None
