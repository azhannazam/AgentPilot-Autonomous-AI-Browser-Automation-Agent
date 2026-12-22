"""First-start data: demo allow-list entries and the "demo" credential set (spec 6.5, 15.3, Q2)."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.models import AllowedDomain, Credential, User
from app.services import audit
from app.services.vault import Vault
from app.timeutil import now_iso

log = logging.getLogger(__name__)

DEMO_CREDENTIAL = "demo"


def ensure_allowed_domains(session: Any, settings: Settings) -> None:
    wanted = {settings.demo_host: "Bundled demo site",
              "localhost:8080": "Bundled demo site",
              "demo-site:8080": "Bundled demo site (Docker network)"}
    existing = {d.host_pattern for d in session.scalars(select(AllowedDomain))}
    for host, note in wanted.items():
        if host and host not in existing:
            session.add(AllowedDomain(host_pattern=host, note=note, created_at=now_iso()))
            audit.record(session, action="ALLOWED_DOMAIN_SEEDED", entity_type="allowed_domain",
                         detail={"host_pattern": host})


def ensure_demo_credential(session: Any, settings: Settings, vault: Vault) -> None:
    """Create the 'demo' credential set from .env once an admin exists (created_by is required)."""
    if session.scalars(select(Credential).where(Credential.name == DEMO_CREDENTIAL)).first() is not None:
        return
    admin = session.scalars(select(User).where(User.role == "admin").order_by(User.id)).first()
    if admin is None:
        return
    row = vault.upsert(session, name=DEMO_CREDENTIAL, host_pattern=settings.demo_host,
                       username=settings.demo_username, password=settings.demo_password, user_id=admin.id,
                       note="Public test account for the bundled demo site")
    audit.record(session, action="CREDENTIAL_SEEDED", entity_type="credential", entity_id=row.id,
                 detail={"name": DEMO_CREDENTIAL, "host_pattern": settings.demo_host})
    log.info("demo credential set created", extra={"host_pattern": settings.demo_host})


def bootstrap(session: Any, settings: Settings, vault: Vault) -> None:
    ensure_allowed_domains(session, settings)
    ensure_demo_credential(session, settings, vault)
