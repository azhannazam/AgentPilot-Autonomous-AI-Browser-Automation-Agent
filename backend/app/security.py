"""Password hashing, session tokens and login rate limiting (spec 12.1)."""

from __future__ import annotations

import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

MIN_PASSWORD_LENGTH = 10
SESSION_COOKIE = "ap_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "agentpilot"

_hasher = PasswordHasher()  # argon2id by default


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def load_or_create_session_secret(configured: str, data_dir: Path) -> str:
    if configured:
        return configured
    path = data_dir / "session.secret"
    if path.exists():
        return path.read_text().strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    path.write_text(value)
    return value


class SessionSigner:
    """Signed session tokens with a sliding idle expiry (re-issued on every request)."""

    def __init__(self, secret: str, idle_seconds: int) -> None:
        self._s = URLSafeTimedSerializer(secret, salt="ap-session")
        self.idle_seconds = idle_seconds
        # Sign-out revokes every token the user holds that was issued before it (QA finding, Phase 1). Kept in
        # memory: after a restart, tokens issued before a sign-out are valid again until their idle expiry.
        self._revoked_before: dict[int, float] = {}

    def issue(self, user_id: int) -> str:
        # Always later than the user's last sign-out, even within one clock tick.
        issued = max(time.time(), self._revoked_before.get(user_id, 0.0) + 0.001)
        return self._s.dumps({"uid": user_id, "iat": issued})

    def revoke_user(self, user_id: int) -> None:
        self._revoked_before[user_id] = time.time()

    def read(self, token: str) -> int | None:
        try:
            data = self._s.loads(token, max_age=self.idle_seconds)
        except (BadSignature, SignatureExpired):
            return None
        uid = data.get("uid") if isinstance(data, dict) else None
        if not isinstance(uid, int):
            return None
        issued = data.get("iat", 0.0)
        if not isinstance(issued, int | float) or issued <= self._revoked_before.get(uid, 0.0):
            return None
        return uid


class LoginRateLimiter:
    """At most ``max_failures`` failed logins per key within ``window`` seconds."""

    def __init__(self, max_failures: int = 5, window: float = 15 * 60) -> None:
        self.max_failures = max_failures
        self.window = window
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def is_limited(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.max_failures

    def fail(self, key: str) -> None:
        with self._lock:
            self._prune(key, time.monotonic()).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)
