"""SQLite engine, sessions, migrations and busy-retry (spec 6.1, 11.2).

Every connection sets ``journal_mode=WAL``, ``foreign_keys=ON`` and ``busy_timeout=5000``.
The schema is owned by Alembic (``alembic/versions``); ``migrate()`` upgrades to head.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import BACKEND_DIR

log = logging.getLogger(__name__)
T = TypeVar("T")


class Base(DeclarativeBase):
    pass


def _set_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)
    event.listen(engine, "connect", _set_pragmas)
    return engine


class Database:
    """Owns the engine and session factory for one SQLite file."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.engine = make_engine(url)
        self.session_factory = sessionmaker(self.engine, expire_on_commit=False, future=True)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Transactional scope: commit on success, rollback on error."""
        s = self.session_factory()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    def run(self, fn: Callable[[Session], T]) -> T:
        """Run ``fn`` in a transaction, retrying 'database is locked' (100/300/900 ms)."""
        delays = (0.1, 0.3, 0.9)
        for attempt in range(len(delays) + 1):
            try:
                with self.session() as s:
                    return fn(s)
            except OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == len(delays):
                    raise
                log.warning("db busy, retrying", extra={"attempt": attempt + 1})
                time.sleep(delays[attempt])
        raise RuntimeError("unreachable")

    def dispose(self) -> None:
        self.engine.dispose()


M = TypeVar("M")


def must_get(session: Session, model: type[M], ident: int) -> M:
    """``session.get`` for rows that must exist (raises instead of returning None)."""
    row = session.get(model, ident)
    if row is None:
        raise LookupError(f"{getattr(model, '__name__', model)} {ident} not found")
    return row


def migrate(url: str) -> None:
    """Upgrade the database at ``url`` to the latest Alembic revision."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


_db: Database | None = None


def init_db(url: str) -> Database:
    global _db
    migrate(url)
    _db = Database(url)
    return _db


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("Database not initialised")
    return _db


def set_db(db: Database | None) -> None:
    global _db
    _db = db
