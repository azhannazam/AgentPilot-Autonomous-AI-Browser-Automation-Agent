"""Shared fixtures: a real demo site, a migrated temp database, agent dependencies."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.agent.approvals import ApprovalGate
from app.agent.llm.gateway import LLMGateway
from app.agent.loop import AgentDeps, AgentLoop
from app.agent.prompts import PROMPT_VERSION
from app.config import Settings
from app.db import Database, migrate
from app.models import Action, Approval, User
from app.redaction import clear_registered_secrets
from app.security import hash_password
from app.services import bootstrap
from app.services.events import EventBus
from app.services.vault import Vault
from app.timeutil import now_iso

REPO = Path(__file__).resolve().parents[2]
DEMO_PASSWORD = "demo-password-123"


def _free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port > 10080:  # Chromium refuses to open some lower ports (6000, 6667, 10080, ...)
            return port


@pytest.fixture(scope="session")
def demo_site() -> Iterator[str]:
    """Start the bundled demo site in a subprocess for the whole test session."""
    port = _free_port()
    env = {**os.environ, "DEMO_USERNAME": "demo@example.test", "DEMO_PASSWORD": DEMO_PASSWORD}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"], cwd=REPO / "demo-site", env=env)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{url}/__health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:  # pragma: no cover
        proc.kill()
        raise RuntimeError("demo site did not start")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture
def demo(demo_site: str) -> str:
    """Per-test: reset demo data and chaos state."""
    httpx.post(f"{demo_site}/__reset", timeout=5)
    return demo_site


@pytest.fixture
def settings(tmp_path: Path, demo_site: str) -> Settings:
    return Settings(data_dir=tmp_path / "data", demo_site_url=demo_site, demo_password=DEMO_PASSWORD,
                    llm_mode="scripted", start_worker=False, session_secret="test-secret", _env_file=None)


@pytest.fixture
def db(settings: Settings) -> Iterator[Database]:
    migrate(settings.database_url)
    database = Database(settings.database_url)
    yield database
    database.dispose()
    clear_registered_secrets()


@pytest.fixture
def vault() -> Vault:
    return Vault(Fernet.generate_key())


@pytest.fixture
def admin(db: Database, settings: Settings, vault: Vault) -> User:
    def _mk(s: Any) -> User:
        u = User(username="admin", display_name="Admin", password_hash=hash_password("admin-password-1"),
                 role="admin", created_at=now_iso())
        s.add(u)
        s.flush()
        bootstrap.bootstrap(s, settings, vault)
        return u
    return db.run(_mk)


class Harness:
    def __init__(self, db: Database, settings: Settings, vault: Vault, llm: Any, admin: User) -> None:
        self.db = db
        self.settings = settings
        self.events = EventBus(db)
        self.gate = ApprovalGate(db, self.events)
        self.llm = llm
        self.admin = admin
        self.deps = AgentDeps(db=db, gateway=LLMGateway(db, llm, PROMPT_VERSION), events=self.events,
                              approvals=self.gate, vault=vault, data_dir=settings.resolved_data_dir,
                              demo_host=settings.demo_host, check_llm_health=False)
        self.loop = AgentLoop(self.deps)
        # "approve" | "reject" | "ignore", or a callable(reasons: list[str]) -> one of those
        self.approval_policy: Any = "approve"
        self.decided: list[int] = []

    async def auto_approver(self) -> None:
        """Decide pending approvals as a human would (used by integration tests)."""
        def _pending(s: Any) -> list[tuple[int, list[str]]]:
            out = []
            for ap in s.scalars(select(Approval).where(Approval.status == "PENDING")):
                act = s.get(Action, ap.action_id)
                out.append((ap.id, json.loads(act.sensitivity_reasons_json or "[]") if act else []))
            return out
        while True:
            for ap_id, reasons in self.db.run(_pending):
                choice = self.approval_policy(reasons) if callable(self.approval_policy) else self.approval_policy
                if choice == "ignore":
                    continue
                if ap_id in self.gate._waiters:
                    self.gate.decide(ap_id, approve=choice == "approve", user_id=self.admin.id,
                                     note="test decision")
                    self.decided.append(ap_id)
            await asyncio.sleep(0.05)

    async def run(self, run_id: int, control: Any = None) -> str:
        approver = asyncio.create_task(self.auto_approver())
        try:
            return await self.loop.execute_run(run_id, control)
        finally:
            approver.cancel()


@pytest.fixture
def make_harness(db: Database, settings: Settings, vault: Vault, admin: User):  # type: ignore[no-untyped-def]
    def _make(llm: Any) -> Harness:
        return Harness(db, settings, vault, llm, admin)
    return _make
