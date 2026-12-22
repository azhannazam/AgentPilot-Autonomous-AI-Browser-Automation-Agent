"""Request/response bodies (Pydantic v2)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetupAdminIn(Strict):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    display_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=10, max_length=256)


class LoginIn(Strict):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: str
    last_login_at: str | None = None


class UserCreateIn(Strict):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    display_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin", "operator", "viewer"]


class UserPatchIn(Strict):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    password: str | None = Field(default=None, min_length=10, max_length=256)
    role: Literal["admin", "operator", "viewer"] | None = None
    is_active: bool | None = None


class AllowedDomainIn(Strict):
    host_pattern: str = Field(min_length=1, max_length=253)
    note: str | None = Field(default=None, max_length=200)


CRED_NAME_PATTERN = r"^[A-Za-z0-9_-]+$"  # must match the {{cred:name.field}} placeholder grammar


class CredentialIn(Strict):
    name: str = Field(min_length=1, max_length=64, pattern=CRED_NAME_PATTERN)
    host_pattern: str = Field(min_length=1, max_length=253)
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=1024)
    note: str | None = Field(default=None, max_length=200)


class CredentialPatchIn(Strict):
    """Write-only secret fields: a field left out keeps its stored value."""

    host_pattern: str | None = Field(default=None, min_length=1, max_length=253)
    username: str | None = Field(default=None, min_length=1, max_length=256)
    password: str | None = Field(default=None, min_length=1, max_length=1024)
    note: str | None = Field(default=None, max_length=200)


class RunCreateIn(Strict):
    instruction: str = Field(min_length=1, max_length=2000)
    start_url: str | None = Field(default=None, max_length=2000)
    credential_name: str | None = Field(default=None, max_length=100)
    review_plan: bool = False
    headless: bool = True

    @field_validator("instruction")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Instruction must not be empty.")
        return v


class RunCreatedOut(BaseModel):
    id: int
    status: str
    queue_position: int
    events_url: str


class Paginated(BaseModel):
    items: list[Any]
    page: int
    page_size: int
    total: int


class DecisionIn(Strict):
    note: str | None = Field(default=None, max_length=500)


class PlanStepIn(Strict):
    description: str = Field(min_length=1, max_length=300)
    success_criteria: str = Field(min_length=1, max_length=300)


class PlanEditIn(Strict):
    steps: list[PlanStepIn] = Field(min_length=1, max_length=12)


class ClarificationIn(Strict):
    answer: str = Field(min_length=1, max_length=500)
