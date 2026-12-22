"""FastAPI application factory (spec 7, 12.6).

Run natively:  uvicorn app.main:app --host 127.0.0.1 --port 8000   (from backend/)
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from app.agent.approvals import ApprovalGate
from app.agent.browser import BrowserSession, new_isolated_session
from app.agent.llm.base import LLMClient
from app.agent.llm.ollama import OllamaClient
from app.agent.llm.scripted import ScriptedLLM
from app.agent.loop import SessionFactory
from app.api.v1 import approvals, runs, system
from app.api.v1 import audit as audit_routes
from app.api.v1 import evaluation as evaluation_routes
from app.config import APP_VERSION, Settings, get_settings
from app.db import init_db, set_db
from app.errors import ApiError
from app.evaluation.runner import EvaluationRunner
from app.logging_config import configure_logging
from app.security import CSRF_HEADER, CSRF_VALUE, SESSION_COOKIE, SessionSigner, load_or_create_session_secret
from app.services import bootstrap
from app.services.events import EventBus
from app.services.retention import purge_expired_runs
from app.services.run_manager import RunManager
from app.services.vault import Vault, load_or_create_key
from app.state import AppState

log = logging.getLogger(__name__)
API_PREFIX = "/api/v1"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def build_llm(settings: Settings) -> LLMClient:
    if settings.llm_mode == "scripted":
        if settings.scripted_llm_scenario:
            return ScriptedLLM.from_file(settings.scripted_llm_scenario)
        return ScriptedLLM({})
    return OllamaClient(settings.ollama_base_url, settings.ollama_model, settings.llm_timeout_seconds,
                        mode=settings.llm_mode, num_ctx=settings.ollama_num_ctx)


def headless_policy(settings: Settings) -> SessionFactory:
    """BROWSER_HEADLESS=true (default, always in Docker) forces every run headless; when false, the
    run's own 'show the browser window' choice applies (native use, demo recordings)."""

    async def factory(**kwargs: Any) -> BrowserSession:
        if settings.browser_headless:
            kwargs["headless"] = True
        return await new_isolated_session(**kwargs)

    return factory


def error_body(code: str, message: str, request: Request, details: list[Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or [],
                      "request_id": getattr(request.state, "request_id", None)}}


def create_app(settings: Settings | None = None, llm: LLMClient | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        data_dir = settings.resolved_data_dir
        configure_logging(settings.log_level, data_dir / "logs")
        db = init_db(settings.database_url)
        vault = Vault(load_or_create_key(data_dir))
        events = EventBus(db)
        client = llm or build_llm(settings)
        state = AppState(settings=settings, db=db, vault=vault, events=events, approvals=ApprovalGate(db, events),
                         llm=client, signer=SessionSigner(
                             load_or_create_session_secret(settings.session_secret, data_dir),
                             settings.session_idle_seconds))
        db.run(lambda s: bootstrap.bootstrap(s, settings, vault))
        # BR-4 after a restart: register every stored secret before anything can be logged or stored.
        db.run(vault.register_all)
        app.state.ap = state
        self_test_task = None
        if isinstance(client, OllamaClient):
            async def _self_test() -> None:
                try:
                    state.llm_self_test = await client.self_test()
                    log.info("LLM self-test finished", extra=state.llm_self_test)
                except Exception as exc:  # noqa: BLE001 - reported on /health
                    log.warning("LLM self-test failed", extra={"error": str(exc)})
            self_test_task = asyncio.create_task(_self_test())
        manager = RunManager(db=db, events=events, approvals=state.approvals, vault=vault, llm=client,
                             data_dir=data_dir, demo_host=settings.demo_host, controls=state.controls,
                             session_factory=headless_policy(settings))
        state.run_manager = manager
        state.evaluation = EvaluationRunner(state)
        interrupted = state.evaluation.fail_interrupted()
        manager.fail_orphaned_evaluation_runs()
        if interrupted:
            log.warning("evaluation suites interrupted by a restart were marked FAILED",
                        extra={"count": interrupted})
        if settings.start_worker:
            manager.start()

        async def _retention() -> None:
            while True:
                try:
                    purge_expired_runs(db, data_dir, active_run_id=manager.active_run_id)
                except Exception:  # noqa: BLE001 - retried next hour
                    log.exception("run retention failed")
                await asyncio.sleep(3600)
        retention_task = asyncio.create_task(_retention())
        log.info("AgentPilot started", extra={"version": APP_VERSION, "model": client.model_name,
                                              "llm_mode": settings.llm_mode})
        try:
            yield
        finally:
            retention_task.cancel()
            if self_test_task is not None:
                self_test_task.cancel()
            if state.evaluation.task is not None:
                state.evaluation.task.cancel()
            await manager.stop()
            await client.aclose()
            db.dispose()
            set_db(None)

    app = FastAPI(title="AgentPilot", version=APP_VERSION, lifespan=lifespan,
                  docs_url=f"{API_PREFIX}/docs", openapi_url=f"{API_PREFIX}/openapi.json")

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.request_id = secrets.token_hex(4)
        if request.url.path.startswith(API_PREFIX) and request.method not in SAFE_METHODS \
                and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            resp: Response = JSONResponse(error_body("CSRF_HEADER_MISSING",
                                                     f"State-changing requests must send {CSRF_HEADER}.",
                                                     request), status_code=403)
        else:
            resp = await call_next(request)
        # Sliding idle expiry: re-issue the session cookie on authenticated requests.
        uid = getattr(request.state, "user_id", None)
        if uid is not None and SESSION_COOKIE not in resp.headers.get("set-cookie", ""):
            st: AppState = request.app.state.ap
            resp.set_cookie(SESSION_COOKIE, st.signer.issue(uid), max_age=st.settings.session_idle_seconds,
                            httponly=True, samesite="lax", secure=st.settings.cookie_secure, path="/")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                "frame-ancestors 'none'")
        resp.headers["X-Request-ID"] = request.state.request_id
        return resp

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, request, exc.details), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse(error_body("VALIDATION_ERROR", "The request is invalid.", request, details),
                            status_code=400)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled API error", extra={"path": request.url.path})
        return JSONResponse(error_body("INTERNAL_ERROR", "Something went wrong. See the server log.", request),
                            status_code=500)

    app.include_router(system.router, prefix=API_PREFIX)
    app.include_router(runs.router, prefix=API_PREFIX)
    app.include_router(runs.artifacts_router, prefix=API_PREFIX)
    app.include_router(approvals.router, prefix=API_PREFIX)
    app.include_router(audit_routes.router, prefix=API_PREFIX)
    app.include_router(evaluation_routes.router, prefix=API_PREFIX)
    return app


def __getattr__(name: str) -> Any:  # lazy module-level app for "uvicorn app.main:app"
    if name == "app":
        return create_app()
    raise AttributeError(name)
