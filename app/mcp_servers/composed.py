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
