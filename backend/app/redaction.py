"""The single ``redact()`` function (spec 11.3, BR-4).

Every secret value that is ever decrypted from the vault is registered here first. Anything
written to logs, events, LLM request records or reports passes through ``redact`` /
``redact_obj`` so that a resolved secret can never be persisted, even by mistake. Free-text
columns of the run tables also redact themselves on every write (``app.models.safe``).
"""

from __future__ import annotations

import re
import threading
from typing import Any

REDACTED = "[REDACTED]"
_NOT_IN_FILE_NAMES = r"[^A-Za-z0-9._-]"
MAX_ESCAPES = 8  # backslashes before one character. Bounded: a page full of backslashes must not take minutes
_lock = threading.Lock()
_EXAMPLES = ("{{cred:NAME.username}}", "{{cred:NAME.password}}")  # as written in the prompts
_placeholders: set[str] = set(_EXAMPLES)
_usernames: dict[str, re.Pattern[str]] = {}
_passwords: dict[str, re.Pattern[str]] = {}
_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;|&#34;|&#x22;", "'": "&#39;|&#x27;|&apos;"}


def _char_pattern(ch: str) -> str:
    """One character as it is, percent-encoded (also twice, also Latin-1), JSON-escaped or as an HTML entity. Which
    characters get encoded differs between Python, forms and encodeURIComponent, so any of them may be."""
    forms = [re.escape(ch)]
    if ch == '"':
        forms = [rf'\\{{0,{MAX_ESCAPES}}}"']
    elif ch == "/":
        forms.append(rf"\\{{1,{MAX_ESCAPES}}}/")
    encoded = [ch.encode("utf-8", "replace")] + ([ch.encode("latin-1")] if "\x80" <= ch <= "\xff" else [])
    forms += ["(?i:" + "".join(f"%(?:25)*{b:02X}" for b in raw) + ")" for raw in encoded]
    utf16 = ch.encode("utf-16-be", "replace")
    units = [f"{utf16[i]:02x}{utf16[i + 1]:02x}" for i in range(0, len(utf16), 2)]
    forms.append("(?i:" + "".join(rf"\\{{1,{MAX_ESCAPES}}}u{unit}" for unit in units) + ")")
    if ch in _ENTITIES:
        forms.append(f"(?i:{_ENTITIES[ch]})")
    return "(?:" + "|".join(forms) + ")"


def pattern_for(value: str) -> re.Pattern[str]:
    """Matches a value however it is written in text, URLs, JSON or HTML, with its spaces collapsed or not."""
    core = value.strip() if len(value.strip()) >= 3 else value
    parts = []
    for run in re.findall(r"\s+|\\+|.", core, re.DOTALL):
        if run.isspace():
            parts.append(r"(?:\s|\+|%(?:25)*(?:20|09|0A|0D|C2%(?:25)*A0)|&nbsp;)+")
        elif run[0] == "\\":
            parts.append(rf"(?:\\|%(?:25)*5[Cc]){{1,{MAX_ESCAPES * len(run)}}}")
        else:
            parts.append(_char_pattern(run))
    return re.compile("".join(parts))


def contains(text: str, value: str) -> bool:
    return pattern_for(value).search(text) is not None


def register_secret(value: str | None, *, password: bool = True) -> None:
    if value and len(value) >= 3:
        with _lock:
            (_passwords if password else _usernames).setdefault(value, pattern_for(value))


def register_credential_name(name: str) -> None:
    """The placeholders of a known credential set are public. They stay readable even when the stored password is a
    word in them ("password", or the set's own name); otherwise the model could not sign in."""
    with _lock:
        _placeholders.update(f"{{{{cred:{name}.{field}}}}}" for field in ("username", "password"))


def redact_file_name(name: str) -> str:
    """Browsers and AgentPilot replace characters such as * and : in a file name, so a password in it is looked for
    with those characters replaced too."""
    name = redact(name, passwords_only=True)
    plain = re.sub(_NOT_IN_FILE_NAMES, "_", name)
    with _lock:
        forms = {re.sub(_NOT_IN_FILE_NAMES, "_", p) for p in _passwords}
    hits = [f for f in forms if len(re.sub("[^A-Za-z0-9]", "", f)) >= 3 and f in plain]
    for form in sorted(hits, key=len, reverse=True):
        plain = plain.replace(form, "REDACTED")
    return plain if hits else name


def clear_registered_secrets() -> None:  # tests only
    with _lock:
        _placeholders.clear()
        _placeholders.update(_EXAMPLES)
        _passwords.clear()
        _usernames.clear()


def redact(text: str, *, passwords_only: bool = False) -> str:
    """``passwords_only`` is for data the user asked for: a customer list may well contain the account's address."""
    if not text:
        return text
    with _lock:
        known = {**({} if passwords_only else _usernames), **_passwords}
        public = [p for p in _placeholders if p in text]
    if public:
        parts = re.split("(" + "|".join(map(re.escape, public)) + ")", text)
        return "".join(p if i % 2 else _redact(p, known) for i, p in enumerate(parts))
    return _redact(text, known)


def _redact(text: str, known: dict[str, re.Pattern[str]]) -> str:
    for value in sorted(known, key=len, reverse=True):
        text = known[value].sub(REDACTED, text)
    return text


def redact_obj(obj: Any, *, passwords_only: bool = False) -> Any:
    """Recursively redact strings inside dicts (keys too) / lists / tuples."""
    if isinstance(obj, str):
        return redact(obj, passwords_only=passwords_only)
    if isinstance(obj, dict):
        return {redact(k, passwords_only=passwords_only) if isinstance(k, str) else k:
                redact_obj(v, passwords_only=passwords_only) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [redact_obj(v, passwords_only=passwords_only) for v in obj]
    return obj
