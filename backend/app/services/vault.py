"""Credential vault (FR-AD-2, spec 12.4).

Credential sets are stored Fernet-encrypted. The key lives in ``<DATA_DIR>/secret.key``
(created on first use, owner-only permissions, git-ignored). Decrypted values are
registered with the redactor before they are returned, so they can never be persisted.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Credential
from app.redaction import register_credential_name, register_secret
from app.timeutil import now_iso


def load_or_create_key(data_dir: Path) -> bytes:
    path = data_dir / "secret.key"
    if path.exists():
        return path.read_bytes().strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:  # pragma: no cover - best effort on Windows
        pass
    return key


@dataclass(frozen=True)
class ResolvedCredential:
    name: str
    host_pattern: str
    username: str
    password: str


class Vault:
    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    def encrypt(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode("utf-8"))

    def decrypt(self, token: bytes, *, password: bool = True) -> str:
        try:
            value = self._fernet.decrypt(token).decode("utf-8")
        except InvalidToken as exc:  # pragma: no cover - key mismatch
            raise RuntimeError("Credential could not be decrypted (vault key changed?)") from exc
        register_secret(value, password=password)
        return value

    def upsert(self, session: Session, *, name: str, host_pattern: str, username: str, password: str,
               user_id: int, note: str | None = None) -> Credential:
        register_secret(password)
        register_credential_name(name)
        row = session.scalars(select(Credential).where(Credential.name == name)).first()
        ts = now_iso()
        if row is None:
            row = Credential(name=name, host_pattern=host_pattern, username_enc=self.encrypt(username),
                             secret_enc=self.encrypt(password), note=note, created_by=user_id,
                             created_at=ts, updated_at=ts)
            session.add(row)
        else:
            row.host_pattern = host_pattern
            row.username_enc = self.encrypt(username)
            row.secret_enc = self.encrypt(password)
            row.note = note
            row.updated_at = ts
        session.flush()
        return row

    def resolve(self, cred: Credential) -> ResolvedCredential:
        register_credential_name(cred.name)
        return ResolvedCredential(name=cred.name, host_pattern=cred.host_pattern,
                                  username=self.decrypt(cred.username_enc, password=False),
                                  password=self.decrypt(cred.secret_enc))

    def register_all(self, session: Session) -> int:
        """Decrypt every stored credential once so its values are known to the redactor."""
        rows = list(session.scalars(select(Credential)))
        for row in rows:
            self.resolve(row)
        return len(rows)

    def resolve_by_name(self, session: Session, name: str) -> ResolvedCredential | None:
        row = session.scalars(select(Credential).where(Credential.name == name)).first()
        return self.resolve(row) if row else None
