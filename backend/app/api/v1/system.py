"""System, setup, auth and user routes (spec 7.2 "System and auth")."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from app.agent.policy import validate_host_pattern
from app.agent.tools import tool_catalogue
from app.api.deps import current_user, get_state, require_role
from app.errors import ApiError, not_found
from app.models import AllowedDomain, Credential, Run, User
from app.models.run import TERMINAL_STATUSES
from app.redaction import register_secret
from app.schemas.api import (
    AllowedDomainIn,
    CredentialIn,
    CredentialPatchIn,
    LoginIn,
    SetupAdminIn,
    UserCreateIn,
    UserOut,
    UserPatchIn,
)
from app.security import SESSION_COOKIE, hash_password, verify_password
from app.services import audit, bootstrap
from app.services import settings as settings_service
from app.state import AppState
from app.timeutil import now_iso

router = APIRouter()


def user_out(u: User) -> dict[str, Any]:
    return UserOut(id=u.id, username=u.username, display_name=u.display_name, role=u.role,
                   is_active=bool(u.is_active), created_at=u.created_at, last_login_at=u.last_login_at).model_dump()


def set_session_cookie(response: Response, state: AppState, user_id: int) -> None:
    response.set_cookie(SESSION_COOKIE, state.signer.issue(user_id), max_age=state.settings.session_idle_seconds,
                        httponly=True, samesite="lax", secure=state.settings.cookie_secure, path="/")


# ------------------------------------------------------------------ health
@router.get("/health")
async def health(state: AppState = Depends(get_state)) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "ok"}
    try:
        state.db.run(lambda s: s.execute(select(1)))
        out["db"] = "ok"
    except Exception as exc:  # noqa: BLE001 - health reports, never raises
        out["db"] = f"error: {exc}"
    llm = await state.llm.health()
    out.update({"ollama": llm.get("ollama"), "model": llm.get("model"), "model_present": llm.get("model_present"),
                "tool_calling": llm.get("tool_calling")})
    out["browser"] = "ok" if _chromium_installed() else "BROWSER_UNAVAILABLE"
    try:
        async with httpx.AsyncClient(timeout=2.0) as c:
            r = await c.get(state.settings.demo_site_url.rstrip("/") + "/__health")
        out["demo_site"] = "ok" if r.status_code == 200 else f"HTTP {r.status_code}"
    except httpx.HTTPError:
        out["demo_site"] = "unreachable"
    out["demo_site_url"] = state.settings.demo_site_url  # default start URL for the New Task form
    out["browser_window_available"] = not state.settings.browser_headless
    if out["db"] != "ok" or out["ollama"] not in ("ok", "scripted") or not out["model_present"] or \
            out["browser"] != "ok":
        out["status"] = "degraded"
    return out


def _chromium_installed() -> bool:
    """Cheap check that 'playwright install chromium' has been run (E3)."""
    import os
    import sys
    from pathlib import Path

    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env and env != "0":
        root = Path(env)
    elif sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Caches" / "ms-playwright"
    else:
        root = Path.home() / ".cache" / "ms-playwright"
    return root.exists() and any(p.name.startswith("chromium") for p in root.iterdir())


# ------------------------------------------------------------------ setup
@router.get("/setup/status")
def setup_status(state: AppState = Depends(get_state)) -> dict[str, bool]:
    count = state.db.run(lambda s: s.scalar(select(func.count(User.id))))
    return {"needs_setup": count == 0}


@router.post("/setup/admin", status_code=201)
def setup_admin(body: SetupAdminIn, response: Response, state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _create(s: Any) -> User:
        if s.scalar(select(func.count(User.id))):
            raise ApiError(403, "FORBIDDEN", "Setup is already complete.")
        u = User(username=body.username, display_name=body.display_name, password_hash=hash_password(body.password),
                 role="admin", created_at=now_iso())
        s.add(u)
        s.flush()
        audit.record(s, action="ADMIN_CREATED", entity_type="user", entity_id=u.id, actor_type="SYSTEM",
                     detail={"username": u.username})
        bootstrap.bootstrap(s, state.settings, state.vault)
        return u

    user = state.db.run(_create)
    set_session_cookie(response, state, user.id)
    return user_out(user)


# ------------------------------------------------------------------ auth
@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, state: AppState = Depends(get_state)) -> dict[str, Any]:
    key = f"{body.username.lower()}|{request.client.host if request.client else ''}"
    if state.limiter.is_limited(key):
        raise ApiError(429, "RATE_LIMITED", "Too many failed sign-in attempts. Try again in 15 minutes.")

    def _check(s: Any) -> User | None:
        u = s.scalars(select(User).where(User.username == body.username)).first()
        if u is None or not u.is_active or not verify_password(u.password_hash, body.password):
            audit.record(s, action="LOGIN_FAILED", entity_type="user", actor_type="USER",
                         detail={"username": body.username})
            return None
        u.last_login_at = now_iso()
        audit.record(s, action="LOGIN", entity_type="user", entity_id=u.id, actor_type="USER", actor_user_id=u.id)
        return u

    user = state.db.run(_check)
    if user is None:
        state.limiter.fail(key)
        raise ApiError(401, "NOT_AUTHENTICATED", "Incorrect username or password.")
    state.limiter.reset(key)
    set_session_cookie(response, state, user.id)
    return user_out(user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, state: AppState = Depends(get_state)) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    uid = state.signer.read(token) if token else None
    if uid is not None:
        state.signer.revoke_user(uid)  # signs the user out everywhere
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.status_code = 204
    return response


@router.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return user_out(user)


# ------------------------------------------------------------------ users (admin)
@router.get("/users")
def list_users(_: User = Depends(require_role("admin")), state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    return state.db.run(lambda s: [user_out(u) for u in s.scalars(select(User).order_by(User.id))])


@router.post("/users", status_code=201)
def create_user(body: UserCreateIn, admin: User = Depends(require_role("admin")),
                state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _c(s: Any) -> User:
        if s.scalars(select(User).where(User.username == body.username)).first():
            raise ApiError(400, "VALIDATION_ERROR", "Username already exists.")
        u = User(username=body.username, display_name=body.display_name, password_hash=hash_password(body.password),
                 role=body.role, created_at=now_iso())
        s.add(u)
        s.flush()
        audit.record(s, action="USER_CREATED", entity_type="user", entity_id=u.id, actor_type="USER",
                     actor_user_id=admin.id, detail={"username": u.username, "role": u.role})
        return u
    return user_out(state.db.run(_c))


@router.patch("/users/{user_id}")
def patch_user(user_id: int, body: UserPatchIn, admin: User = Depends(require_role("admin")),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    def _p(s: Any) -> User:
        u = s.get(User, user_id)
        if u is None:
            raise not_found("User")
        changes = body.model_dump(exclude_none=True)
        if u.id == admin.id and (changes.get("is_active") is False or changes.get("role", "admin") != "admin"):
            raise ApiError(400, "VALIDATION_ERROR",
                           "You cannot deactivate yourself or remove your own admin role.")
        if "password" in changes:
            u.password_hash = hash_password(changes.pop("password"))
            changes["password"] = "changed"  # noqa: S105 - audit marker, not a secret
        for k in ("display_name", "role"):
            if k in changes:
                setattr(u, k, changes[k])
        if "is_active" in changes:
            u.is_active = int(changes["is_active"])
        audit.record(s, action="USER_UPDATED", entity_type="user", entity_id=u.id, actor_type="USER",
                     actor_user_id=admin.id, detail=changes)
        return u
    user = state.db.run(_p)
    if body.password is not None or body.is_active is False:
        # A reset password or a deactivated account ends the user's existing sessions (QA finding L5, Phase 4),
        # including the admin's own when they change their own password: they sign in again.
        state.signer.revoke_user(user_id)
    return user_out(user)


# ------------------------------------------------------------------ registry / allow-list
@router.get("/tools")
def tools(_: User = Depends(current_user)) -> list[dict[str, Any]]:
    return tool_catalogue()


@router.get("/allowed-domains")
def allowed_domains(_: User = Depends(current_user), state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    return state.db.run(lambda s: [
        {"id": d.id, "host_pattern": d.host_pattern, "note": d.note, "created_at": d.created_at}
        for d in s.scalars(select(AllowedDomain).order_by(AllowedDomain.id))])


@router.post("/allowed-domains", status_code=201)
def add_allowed_domain(body: AllowedDomainIn, admin: User = Depends(require_role("admin")),
                       state: AppState = Depends(get_state)) -> dict[str, Any]:
    """New patterns apply to runs created afterwards (the allow-list is read at run start)."""
    pattern = _host_pattern(body.host_pattern)

    def _a(s: Any) -> dict[str, Any]:
        if s.scalars(select(AllowedDomain).where(AllowedDomain.host_pattern == pattern)).first():
            raise ApiError(409, "CONFLICT", f"'{pattern}' is already on the allow-list.")
        d = AllowedDomain(host_pattern=pattern, note=body.note, created_by=admin.id, created_at=now_iso())
        s.add(d)
        s.flush()
        audit.record(s, action="ALLOWED_DOMAIN_ADDED", entity_type="allowed_domain", entity_id=d.id,
                     actor_type="USER", actor_user_id=admin.id, detail={"host_pattern": pattern})
        return {"id": d.id, "host_pattern": d.host_pattern, "note": d.note, "created_at": d.created_at}
    return state.db.run(_a)


@router.delete("/allowed-domains/{domain_id}", status_code=204)
def delete_allowed_domain(domain_id: int, admin: User = Depends(require_role("admin")),
                          state: AppState = Depends(get_state)) -> Response:
    def _d(s: Any) -> None:
        d = s.get(AllowedDomain, domain_id)
        if d is None:
            raise not_found("Allowed domain")
        audit.record(s, action="ALLOWED_DOMAIN_REMOVED", entity_type="allowed_domain", entity_id=d.id,
                     actor_type="USER", actor_user_id=admin.id, detail={"host_pattern": d.host_pattern})
        s.delete(d)
    state.db.run(_d)
    return Response(status_code=204)


def _host_pattern(raw: str) -> str:
    try:
        return validate_host_pattern(raw)
    except ValueError as exc:
        raise ApiError(400, "VALIDATION_ERROR", str(exc)) from exc


# ------------------------------------------------------------------ credentials (vault)
def _cred_out(c: Credential) -> dict[str, Any]:
    """Never includes the username or the secret: those fields are write-only (FR-AD-2)."""
    return {"id": c.id, "name": c.name, "host_pattern": c.host_pattern, "note": c.note,
            "created_at": c.created_at, "updated_at": c.updated_at}


@router.get("/credentials")
def credential_names(_: User = Depends(require_role("operator")), state: AppState = Depends(get_state)
                     ) -> list[dict[str, Any]]:
    """Names and host patterns only, for the New Task credential selector. Never usernames or secrets.

    The spec lists /credentials as admin-only; read access for operators is a documented deviation (D10)
    because operators must be able to choose a credential set when they create a run.
    """
    return state.db.run(lambda s: [_cred_out(c) for c in s.scalars(select(Credential).order_by(Credential.name))])


@router.post("/credentials", status_code=201)
def create_credential(body: CredentialIn, admin: User = Depends(require_role("admin")),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    pattern = _host_pattern(body.host_pattern)

    def _c(s: Any) -> dict[str, Any]:
        if s.scalars(select(Credential).where(Credential.name == body.name)).first():
            raise ApiError(409, "CONFLICT", f"A credential set named '{body.name}' already exists.")
        c = state.vault.upsert(s, name=body.name, host_pattern=pattern, username=body.username,
                               password=body.password, user_id=admin.id, note=body.note)
        audit.record(s, action="CREDENTIAL_CREATED", entity_type="credential", entity_id=c.id, actor_type="USER",
                     actor_user_id=admin.id, detail={"name": c.name, "host_pattern": pattern})
        return _cred_out(c)
    return state.db.run(_c)


@router.put("/credentials/{cred_id}")
def update_credential(cred_id: int, body: CredentialPatchIn, admin: User = Depends(require_role("admin")),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Partial update. Username and password are write-only: send them only to replace them."""
    pattern = _host_pattern(body.host_pattern) if body.host_pattern is not None else None

    def _u(s: Any) -> dict[str, Any]:
        c = s.get(Credential, cred_id)
        if c is None:
            raise not_found("Credential set")
        changed: list[str] = []
        if pattern is not None:
            c.host_pattern = pattern
            changed.append("host_pattern")
        if body.username is not None:
            c.username_enc = state.vault.encrypt(body.username)
            changed.append("username")
        if body.password is not None:
            register_secret(body.password)
            c.secret_enc = state.vault.encrypt(body.password)
            changed.append("password")
        if "note" in body.model_fields_set:
            c.note = body.note
            changed.append("note")
        c.updated_at = now_iso()
        audit.record(s, action="CREDENTIAL_UPDATED", entity_type="credential", entity_id=c.id, actor_type="USER",
                     actor_user_id=admin.id, detail={"name": c.name, "changed": changed})
        return _cred_out(c)
    return state.db.run(_u)


@router.delete("/credentials/{cred_id}", status_code=204)
def delete_credential(cred_id: int, admin: User = Depends(require_role("admin")),
                      state: AppState = Depends(get_state)) -> Response:
    """Refused while an unfinished run uses the set. Finished runs keep the name in their audit trail."""
    def _d(s: Any) -> None:
        c = s.get(Credential, cred_id)
        if c is None:
            raise not_found("Credential set")
        runs = list(s.scalars(select(Run).where(Run.credential_id == cred_id)))
        if any(r.status not in TERMINAL_STATUSES for r in runs):
            raise ApiError(409, "CONFLICT", "A run that has not finished uses this credential set.")
        for r in runs:
            r.credential_id = None
        audit.record(s, action="CREDENTIAL_DELETED", entity_type="credential", entity_id=c.id, actor_type="USER",
                     actor_user_id=admin.id, detail={"name": c.name})
        s.delete(c)
    state.db.run(_d)
    return Response(status_code=204)


@router.get("/settings")
def get_settings_values(_: User = Depends(require_role("admin")), state: AppState = Depends(get_state)
                        ) -> dict[str, Any]:
    return state.db.run(settings_service.get_all)


@router.put("/settings")
def put_settings_values(body: dict[str, Any], admin: User = Depends(require_role("admin")),
                        state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Partial update. New values apply to runs created afterwards (limits are snapshotted per run)."""
    def _u(s: Any) -> dict[str, Any]:
        try:
            values = settings_service.set_values(s, body, admin.id)
        except ValueError as exc:
            raise ApiError(400, "VALIDATION_ERROR", str(exc)) from exc
        audit.record(s, action="SETTINGS_UPDATED", entity_type="settings", actor_type="USER",
                     actor_user_id=admin.id, detail={"keys": sorted(body)})
        return values
    return state.db.run(_u)
