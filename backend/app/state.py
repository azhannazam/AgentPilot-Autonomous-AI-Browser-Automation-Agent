"""Application-wide objects created at startup and shared by the API and the agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent.approvals import ApprovalGate
from app.agent.context import RunControl
from app.agent.llm.base import LLMClient
from app.config import Settings
from app.db import Database
from app.security import LoginRateLimiter, SessionSigner
from app.services.events import EventBus
from app.services.vault import Vault


@dataclass
class AppState:
    settings: Settings
    db: Database
    vault: Vault
    events: EventBus
    approvals: ApprovalGate
    llm: LLMClient
    signer: SessionSigner
    limiter: LoginRateLimiter = field(default_factory=LoginRateLimiter)
    controls: dict[int, RunControl] = field(default_factory=dict)
    llm_self_test: dict[str, Any] | None = None
    run_manager: Any = None  # app.services.run_manager.RunManager (Phase 2)
    evaluation: Any = None  # app.evaluation.runner.EvaluationRunner (Phase 4)
