"""API dependencies: app state, current user, role checks, pagination (spec 7.1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Query, Request

from app.errors import ApiError
from app.models import User
from app.security import SESSION_COOKIE
from app.state import AppState

ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2}


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.ap
    return state


def current_user(request: Request, state: AppState = Depends(get_state)) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    uid = state.signer.read(token) if token else None
    if uid is None:
        raise ApiError(401, "NOT_AUTHENTICATED", "Please sign in.")
    user = state.db.run(lambda s: s.get(User, uid))
    if user is None or not user.is_active:
        raise ApiError(401, "NOT_AUTHENTICATED", "Please sign in.")
    request.state.user_id = user.id  # sliding session renewal in middleware
    return user


def require_role(min_role: str) -> Callable[..., User]:
    def _dep(user: User = Depends(current_user)) -> User:
        if ROLE_RANK.get(user.role, -1) < ROLE_RANK[min_role]:
            raise ApiError(403, "FORBIDDEN", f"This action requires the {min_role} role.")
        return user
    return _dep


@dataclass
class Page:
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def pagination(page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200)) -> Page:
    return Page(page, page_size)
