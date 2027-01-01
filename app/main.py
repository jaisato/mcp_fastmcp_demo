"""Aplicación FastAPI: REST v1, MCP remoto (/mcp), panel web y endpoints legacy.

Arranque: ``uvicorn app.main:create_app --factory``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastmcp.utilities.lifespan import combine_lifespans
from starlette.middleware.sessions import SessionMiddleware

from app.api import health, legacy, v1
from app.api.errors import register_error_handlers
from app.config import Settings, get_settings
from app.context import AppContext, build_context, set_context
from app.logging_setup import configure_logging, get_logger
from app.mcp_servers.composed import ApiKeyTokenVerifier, build_server
from app.web import routes as web

log = get_logger(__name__)

_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


def cleanup_legacy_outputs(directory: str, max_age_hours: int) -> int:
    """Borra ficheros del conversor legacy más antiguos que ``max_age_hours``."""
    removed = 0
    limit = time.time() - max_age_hours * 3600
    with contextlib.suppress(FileNotFoundError):
        for entry in os.scandir(directory):
            if (
                entry.is_file()
                and entry.name.startswith("converted_document_")
                and entry.stat().st_mtime < limit
            ):
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)
                    removed += 1
    return removed


async def _cleanup_loop(settings: Settings) -> None:
    while True:
        removed = await asyncio.to_thread(
            cleanup_legacy_outputs, settings.legacy_output_dir, settings.legacy_output_retention_hours
        )
        if removed:
            log.info("legacy_outputs_cleaned", removed=removed)
        await asyncio.sleep(3600)


def _init_sentry(settings: Settings) -> None:
    if not settings.sentry_dsn:
        return
    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        release=settings.app_version,
        traces_sample_rate=0.05,
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
        },
    )


def create_app(*, settings: Settings | None = None, context: AppContext | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)
    settings.validate_for_runtime()
    _init_sentry(settings)

    mcp_server = build_server(auth=ApiKeyTokenVerifier())
    mcp_app = mcp_server.http_app(path="/mcp", stateless_http=True)

    @asynccontextmanager
    async def app_lifespan(app: FastAPI) -> AsyncIterator[None]:
        ctx = context or build_context(settings)
        set_context(ctx)
        app.state.ctx = ctx
        from app.jobs.broker import broker

        await broker.startup()
        cleanup = asyncio.create_task(_cleanup_loop(settings))
        log.info("api_started", env=settings.app_env, version=settings.app_version, storage=ctx.storage.kind)
        try:
            yield
        finally:
            cleanup.cancel()
            await broker.shutdown()
            if context is None:
                await ctx.aclose()
            set_context(None)

    app = FastAPI(
        title="RepoPulse API",
        version=settings.app_version,
        description=(
            "Informes de ingeniería automáticos desde GitHub (release notes, actividad semanal, salud de "
            "repositorio) con resumen ejecutivo por LLM y descargas en PDF/DOCX/HTML/Markdown.\n\n"
            "Autenticación: cabecera `Authorization` con una API key (esquema Bearer). "
            "El endpoint MCP (Streamable HTTP) está en `/mcp`."
        ),
        lifespan=combine_lifespans(app_lifespan, mcp_app.lifespan),
        docs_url="/docs",
        redoc_url=None,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if response.headers.get("content-type", "").startswith(
            "text/html"
        ) and not request.url.path.startswith("/docs"):
            response.headers.setdefault("Content-Security-Policy", _CSP)
            response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path not in {"/health", "/metrics"}:
            log.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                ms=round((time.perf_counter() - start) * 1000, 1),
            )
        return response

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key.get_secret_value(),
        session_cookie="repopulse_session",
        max_age=settings.session_max_age_seconds,
        same_site="lax",
        https_only=settings.is_production,
    )

    register_error_handlers(app)

    @app.exception_handler(web.LoginRequired)
    async def _login_required(request: Request, _: web.LoginRequired) -> Response:
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(TimeoutError)
    async def _timeout(_: Request, __: TimeoutError) -> JSONResponse:
        return JSONResponse({"detail": "Tiempo de espera agotado"}, status_code=504)

    app.include_router(health.router)
    app.include_router(v1.router)
    if settings.legacy_endpoints_enabled:
        app.include_router(legacy.router)
    app.include_router(web.router)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "web" / "static")), name="static")

    from prometheus_fastapi_instrumentator import Instrumentator

    instrumentator = Instrumentator(excluded_handlers=["/health", "/metrics", "/static.*"])
    instrumentator.instrument(app)

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request) -> Response:
        if not health.metrics_guard(request):
            return Response(status_code=401)
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # Último: sirve /mcp y recoge el resto de rutas no encontradas.
    app.mount("/", mcp_app)
    return app
