"""Servidor MCP compuesto de RepoPulse.

- HTTP: montado en la API en ``/mcp`` (Streamable HTTP stateless, Bearer = API key con scope ``mcp``).
- stdio: ``python -m app.mcp_servers.composed`` (hosts MCP locales; identidad de sistema).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp import McpError
from mcp.types import ErrorData

from app.auth.security import ROLE_SCOPES
from app.config import get_settings
from app.context import build_context, get_context, has_context, set_context
from app.mcp_servers.document_server import mcp as document_mcp
from app.mcp_servers.github_server import mcp as github_mcp
from app.mcp_servers.reports_server import REPORT_RESOURCE_URI, report_markdown
from app.mcp_servers.reports_server import mcp as reports_mcp
from app.services.users import principal_for_token

INSTRUCTIONS = (
    "RepoPulse genera informes de ingeniería desde GitHub. Tools con prefijo github_* consultan datos, "
    "docs_* convierte documentos y reports_* genera y consulta informes (release notes, actividad semanal "
    "y salud de repositorio) con resumen ejecutivo y descargas en PDF/DOCX/HTML/Markdown."
)


class ApiKeyTokenVerifier(TokenVerifier):
    """Valida el Bearer contra las API keys de Postgres (requiere scope ``mcp``)."""

    def __init__(self) -> None:
        super().__init__(required_scopes=["mcp"])

    async def verify_token(self, token: str) -> AccessToken | None:
        ctx = get_context()
        async with ctx.sessionmaker() as session:
            principal = await principal_for_token(session, token)
        if principal is None:
            return None
        scopes = ROLE_SCOPES["admin"] if principal.is_admin else set(principal.scopes)
        return AccessToken(
            token=token,
            client_id=str(principal.api_key_id),
            scopes=sorted(scopes),
            expires_at=None,
            subject=str(principal.user_id),
            claims={
                "user_id": str(principal.user_id),
                "email": principal.email,
                "role": principal.role,
                "api_key_id": str(principal.api_key_id),
            },
        )


class ApiKeyRateLimit(Middleware):
    """El límite por API key de la API REST (RATE_LIMIT_PER_MINUTE) también en /mcp.

    get_principal lo aplica a cada petición REST, pero /mcp no pasa por ahí: una key con "mcp" y
    "write" podía lanzar informes sin freno (cada uno gasta cupo de GitHub, CPU de render y
    tokens del LLM). Usa el mismo contador que REST, así que el límite es por key y no por
    transporte. Cuenta las acciones (tools, recursos y prompts) y no on_request: FastMCP hace
    un tools/list interno en cada tools/call y se contaría dos veces. En stdio no hay token.
    """

    async def _hit(self) -> None:
        token = get_access_token()
        key_id = (token.claims or {}).get("api_key_id") if token is not None else None
        if not key_id or not has_context():
            return
        result = await get_context().rate_limiter.hit(f"key:{key_id}")
        if not result.allowed:
            raise McpError(
                ErrorData(code=-32000, message=f"Demasiadas peticiones; reintenta en {result.retry_after} s")
            )

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        await self._hit()
        return await call_next(context)

    async def on_read_resource(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        await self._hit()
        return await call_next(context)

    async def on_get_prompt(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        await self._hit()
        return await call_next(context)


@asynccontextmanager
async def _lifespan(server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    """En stdio crea su propio contexto; dentro de la API reutiliza el existente."""
    if has_context():
        yield {}
        return
    from app.jobs.broker import broker

    settings = get_settings()
    ctx = build_context(settings)
    set_context(ctx)
    await broker.startup()
    try:
        yield {}
    finally:
        await broker.shutdown()
        await ctx.aclose()
        set_context(None)


def build_server(*, auth: TokenVerifier | None = None) -> FastMCP[Any]:
    server: FastMCP[Any] = FastMCP(
        "repopulse",
        instructions=INSTRUCTIONS,
        version=get_settings().app_version,
        auth=auth,
        lifespan=_lifespan,
        middleware=[ApiKeyRateLimit()],
    )
    server.mount(github_mcp, namespace="github")
    server.mount(document_mcp, namespace="docs")
    server.mount(reports_mcp, namespace="reports")
    # El recurso se registra aquí: montado, su URI llevaría el namespace.
    server.resource(REPORT_RESOURCE_URI, mime_type="text/markdown", name="report_markdown")(report_markdown)
    return server


def main() -> None:  # pragma: no cover
    from app.logging_setup import configure_logging

    settings = get_settings()
    configure_logging(settings.log_level, json_logs=settings.log_json)
    build_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":  # pragma: no cover
    main()
