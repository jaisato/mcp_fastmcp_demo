"""Servidor MCP de RepoPulse: generar y consultar informes."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token, get_http_request
from pydantic import Field

from app.auth.security import SYSTEM_PRINCIPAL, Principal
from app.context import AppContext, get_context
from app.rendering.render import render_markdown
from app.reports.models import ReportKind, report_from_dict
from app.services import reports as report_service
from app.services.errors import ServiceError

mcp = FastMCP(
    "repopulse-reports",
    instructions=(
        "Genera informes de ingeniería a partir de GitHub: release notes entre dos refs, actividad semanal "
        "de varios repositorios y salud de un repositorio. Cada informe devuelve un run_id, un resumen "
        "ejecutivo y enlaces de descarga (PDF, DOCX, HTML, Markdown). El contenido completo en Markdown "
        "está disponible en el recurso repopulse://reports/{run_id}."
    ),
)

Format = Literal["markdown", "html", "pdf", "docx"]
Formats = Annotated[list[Format], Field(min_length=1, description="Formatos de salida")]
WaitSeconds = Annotated[
    int, Field(ge=0, le=120, description="Segundos a esperar a que termine (0 = no esperar)")
]
Repo = Annotated[
    str, Field(description="Repositorio 'owner/repo'", examples=["modelcontextprotocol/python-sdk"])
]
WRITE = {"readOnlyHint": False, "idempotentHint": False, "openWorldHint": True}
READ = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}


def current_principal() -> Principal:
    """Identidad de la llamada: la API key del token Bearer, o el sistema en stdio (local)."""
    try:
        get_http_request()
    except RuntimeError:
        return SYSTEM_PRINCIPAL
    token = get_access_token()
    if token is None:
        raise ToolError("No autenticado")
    claims = token.claims or {}
    return Principal(
        user_id=uuid.UUID(claims["user_id"]) if claims.get("user_id") else None,
        email=str(claims.get("email", "")),
        role=str(claims.get("role", "viewer")),
        scopes=frozenset(token.scopes),
        api_key_id=uuid.UUID(claims["api_key_id"]) if claims.get("api_key_id") else None,
        via="mcp",
    )


def _require(principal: Principal, scope: str) -> None:
    if not principal.can(scope):
        raise ToolError(f"La API key no tiene el scope '{scope}'")


async def _payload(ctx: AppContext, run: Any) -> dict[str, Any]:
    data = report_service.run_to_dict(run)
    base = ctx.settings.public_base_url.rstrip("/")
    downloads: dict[str, str] = {}
    for artifact in run.artifacts:
        url = await report_service.artifact_download_url(ctx, run, artifact.format)
        downloads[artifact.format] = (
            url or f"{base}{report_service.api_download_path(run.id, artifact.format)}"
        )
    return {
        "run_id": data["id"],
        "status": data["status"],
        "title": data["title"],
        "summary": data["summary"],
        "summary_source": data["summary_source"],
        "error": data["error"],
        "downloads": downloads,
        "resource_uri": f"repopulse://reports/{data['id']}" if run.status == "succeeded" else None,
        "panel_url": f"{base}/reports/{data['id']}",
        "created_at": data["created_at"],
        "finished_at": data["finished_at"],
    }


async def _generate(
    kind: ReportKind, params: dict[str, Any], formats: Sequence[str], wait_seconds: int
) -> dict[str, Any]:
    principal = current_principal()
    _require(principal, "write")
    ctx = get_context()
    try:
        async with ctx.sessionmaker() as session:
            run, _ = await report_service.create_run(
                ctx, session, kind=kind, params=params, formats=formats, principal=principal
            )
        run = await report_service.wait_for_run(ctx, run.id, min(wait_seconds, ctx.settings.max_wait_seconds))
        return await _payload(ctx, run)
    except ServiceError as exc:
        raise ToolError(exc.message) from exc


@mcp.tool(annotations=WRITE)
async def generate_release_notes(
    repository: Repo,
    base: Annotated[str | None, Field(description="Ref inicial; por defecto la release anterior")] = None,
    head: Annotated[str | None, Field(description="Ref final; por defecto la rama principal")] = None,
    formats: Formats = ["pdf", "markdown"],  # noqa: B006
    wait_seconds: WaitSeconds = 45,
) -> dict[str, Any]:
    """Genera release notes entre dos refs agrupadas por Conventional Commits.

    Incluye cambios incompatibles, contribuidores y resumen ejecutivo.
    """
    return await _generate(
        ReportKind.RELEASE_NOTES,
        {"repository": repository, "base": base, "head": head},
        formats,
        wait_seconds,
    )


@mcp.tool(annotations=WRITE)
async def generate_weekly_activity(
    repositories: Annotated[list[str], Field(min_length=1, description="Lista de 'owner/repo'")],
    since: Annotated[str | None, Field(description="Fecha inicio YYYY-MM-DD (incluida)")] = None,
    until: Annotated[str | None, Field(description="Fecha fin YYYY-MM-DD (incluida)")] = None,
    formats: Formats = ["pdf", "markdown"],  # noqa: B006
    wait_seconds: WaitSeconds = 60,
) -> dict[str, Any]:
    """Genera el informe de actividad de uno o varios repos.

    Commits, PRs abiertos/mergeados, issues, releases y PRs estancados en la ventana indicada.
    """
    params = {"repositories": repositories, "since": since, "until": until}
    return await _generate(ReportKind.WEEKLY_ACTIVITY, params, formats, wait_seconds)


@mcp.tool(annotations=WRITE)
async def generate_repo_health(
    repository: Repo,
    formats: Formats = ["pdf", "markdown"],  # noqa: B006
    wait_seconds: WaitSeconds = 45,
) -> dict[str, Any]:
    """Calcula la salud de un repositorio (score 0-100 explicado y recomendaciones)."""
    return await _generate(ReportKind.REPO_HEALTH, {"repository": repository}, formats, wait_seconds)


@mcp.tool(annotations=READ)
async def get_status(run_id: str, wait_seconds: WaitSeconds = 0) -> dict[str, Any]:
    """Estado, resumen y enlaces de descarga de un informe."""
    _require(current_principal(), "read")
    ctx = get_context()
    try:
        rid = uuid.UUID(run_id)
    except ValueError as exc:
        raise ToolError("run_id no válido") from exc
    try:
        run = await report_service.wait_for_run(ctx, rid, min(wait_seconds, ctx.settings.max_wait_seconds))
    except ServiceError as exc:
        raise ToolError(exc.message) from exc
    return await _payload(ctx, run)


@mcp.tool(annotations=READ)
async def list_recent(
    limit: Annotated[int, Field(ge=1, le=50)] = 10,
    kind: Literal["release_notes", "weekly_activity", "repo_health"] | None = None,
) -> list[dict[str, Any]]:
    """Lista los informes más recientes."""
    _require(current_principal(), "read")
    ctx = get_context()
    async with ctx.sessionmaker() as session:
        runs, _ = await report_service.list_runs(session, limit=limit, kind=kind)
    return [
        {
            "run_id": str(r.id),
            "kind": r.kind,
            "status": r.status,
            "title": r.title,
            "created_at": r.created_at.isoformat(),
        }
        for r in runs
    ]


REPORT_RESOURCE_URI = "repopulse://reports/{run_id}"


async def report_markdown(run_id: str) -> str:
    """Contenido completo de un informe en Markdown."""
    _require(current_principal(), "read")
    ctx = get_context()
    try:
        async with ctx.sessionmaker() as session:
            run = await report_service.get_run(session, uuid.UUID(run_id))
    except (ValueError, ServiceError) as exc:
        raise ToolError("Informe no encontrado") from exc
    if run.status != "succeeded" or not run.report_data:
        return f"El informe {run_id} está en estado '{run.status}'."
    return render_markdown(report_from_dict(run.report_data))


@mcp.prompt
def weekly_status_prompt(repositories: str) -> str:
    """Plantilla: informe semanal + email de estado para el equipo."""
    return (
        f"Usa la tool reports_generate_weekly_activity con repositories={repositories!r} y formats "
        "['pdf','markdown']. Después lee el recurso repopulse://reports/<run_id> y redacta un email "
        "breve de estado para el equipo: logros, riesgos (PRs estancados, CI) y próximos pasos. "
        "Incluye el enlace de descarga del PDF."
    )


@mcp.prompt
def release_announcement_prompt(repository: str, tag: str) -> str:
    """Plantilla: anuncio de release para usuarios finales."""
    return (
        f"Usa la tool reports_generate_release_notes con repository={repository!r} y head={tag!r}. "
        "Lee el recurso repopulse://reports/<run_id> y redacta un anuncio de la release para usuarios "
        "finales: novedades principales, cambios incompatibles con instrucciones de migración y "
        "agradecimientos."
    )
