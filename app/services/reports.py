"""Casos de uso de informes: crear ejecución, ejecutarla (worker), esperar y descargar."""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import Principal
from app.config import Settings
from app.context import AppContext
from app.db.models import ReportArtifact, ReportRun
from app.github.client import GitHubAuthError, GitHubError, GitHubNotFound, GitHubRateLimited
from app.github.validation import InvalidRepositoryRef
from app.logging_setup import get_logger
from app.rendering.render import RenderedArtifact, RenderError, render_report
from app.reports.builders import (
    Limits,
    check_weekly_limits,
    collect_release_notes,
    collect_repo_health,
    collect_weekly_activity,
)
from app.reports.models import (
    ALL_FORMATS,
    PARAMS_BY_KIND,
    OutputFormat,
    ReleaseNotesParams,
    ReleaseNotesReport,
    RepoHealthParams,
    RepoHealthReport,
    ReportInputError,
    ReportKind,
    WeeklyActivityParams,
    WeeklyActivityReport,
)
from app.reports.summary import SummaryOutcome, summarize
from app.services.errors import NotFoundError, ValidationFailed
from app.services.repositories import llm_allowed_for
from app.storage.base import StorageError

log = get_logger(__name__)
AnyReport = ReleaseNotesReport | WeeklyActivityReport | RepoHealthReport
FINAL_STATUSES = {"succeeded", "failed"}
_PERMANENT_ERRORS = (
    ReportInputError,
    InvalidRepositoryRef,
    GitHubNotFound,
    GitHubAuthError,
    ValidationError,
    RenderError,
)
_TRANSIENT_ERRORS = (GitHubRateLimited, GitHubError, StorageError, OSError)


class TransientReportError(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


def parse_params(kind: ReportKind | str, params: dict[str, Any]) -> BaseModel:
    try:
        model = PARAMS_BY_KIND[ReportKind(kind)]
    except ValueError as exc:
        raise ValidationFailed(f"Tipo de informe desconocido: {kind}") from exc
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        raise ValidationFailed(exc.errors(include_url=False)[0]["msg"]) from exc


def normalize_formats(formats: Sequence[str] | None) -> list[OutputFormat]:
    chosen = list(dict.fromkeys(formats or ["pdf", "markdown"]))
    invalid = [f for f in chosen if f not in ALL_FORMATS]
    if invalid or not chosen:
        raise ValidationFailed(f"Formatos no válidos: {invalid}. Usa {list(ALL_FORMATS)}")
    return chosen  # type: ignore[return-value]


def limits_for(settings: Settings) -> Limits:
    return Limits(
        max_repos=settings.report_max_repos,
        max_days=settings.report_max_days,
        max_commits=settings.report_max_commits,
        stale_pr_days=settings.stale_pr_days,
    )


def check_limits(kind: ReportKind | str, params: BaseModel, limits: Limits, today: date) -> None:
    """Cotas de tamaño que no necesitan GitHub (``ReportInputError`` si no se cumplen).

    Antes solo se miraban dentro de ``collect_weekly_activity``, después de ``llm_allowed_for``,
    que hace un GET a GitHub por cada repo no registrado: un informe semanal con miles de repos
    reales gastaba el cupo horario del token del servidor antes de fallar por "Máximo N".
    """
    if ReportKind(kind) == ReportKind.WEEKLY_ACTIVITY and isinstance(params, WeeklyActivityParams):
        check_weekly_limits(params, today, limits)


def enforce_limits(kind: ReportKind | str, params: BaseModel, limits: Limits) -> None:
    """``check_limits`` como error de validación (422) para quien recibe la petición."""
    try:
        check_limits(kind, params, limits, utcnow().date())
    except ReportInputError as exc:
        raise ValidationFailed(str(exc)) from exc


def repositories_of(kind: str, params: dict[str, Any]) -> list[str]:
    if kind == ReportKind.WEEKLY_ACTIVITY:
        return list(params.get("repositories") or [])
    return [str(params["repository"])] if params.get("repository") else []


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "informe"


def artifact_filename(run: ReportRun, fmt: str, extension: str) -> str:
    repos = repositories_of(run.kind, run.params)
    base = f"{run.kind.replace('_', '-')}-{repos[0] if repos else 'repopulse'}"
    return f"{_slug(base)}-{run.created_at:%Y%m%d}.{extension}"


# ------------------------------------------------------------- creación
async def create_run(
    ctx: AppContext,
    session: AsyncSession,
    *,
    kind: ReportKind | str,
    params: dict[str, Any],
    formats: Sequence[str] | None,
    principal: Principal,
    idempotency_key: str | None = None,
    schedule_id: uuid.UUID | None = None,
    enqueue: bool = True,
) -> tuple[ReportRun, bool]:
    validated = parse_params(kind, params)
    kind = ReportKind(kind)
    enforce_limits(kind, validated, limits_for(ctx.settings))
    chosen = normalize_formats(formats)
    if idempotency_key:
        idempotency_key = idempotency_key.strip()[:100]
        existing = await session.execute(
            select(ReportRun).where(
                ReportRun.idempotency_key == idempotency_key,
                ReportRun.requested_by == principal.actor,
                ReportRun.created_at >= utcnow() - timedelta(hours=24),
            )
        )
        found = existing.scalars().first()
        if found is not None:
            return found, False
    run = ReportRun(
        kind=kind.value,
        params=validated.model_dump(mode="json"),
        formats=list(chosen),
        status="queued",
        requested_by=principal.actor,
        schedule_id=schedule_id,
        idempotency_key=idempotency_key,
        artifacts=[],
        deliveries=[],
    )
    session.add(run)
    await session.commit()
    if enqueue:
        await enqueue_run(ctx, run.id)
    return run, True


async def enqueue_run(ctx: AppContext, run_id: uuid.UUID) -> None:
    if ctx.enqueue is not None:
        await ctx.enqueue(run_id)
        return
    from app.jobs.tasks import generate_report_task

    await generate_report_task.kiq(str(run_id))


# ------------------------------------------------------------- consulta
async def get_run(session: AsyncSession, run_id: uuid.UUID) -> ReportRun:
    run = await session.get(ReportRun, run_id)
    if run is None:
        raise NotFoundError("Informe no encontrado")
    return run


async def list_runs(
    session: AsyncSession,
    *,
    limit: int = 20,
    offset: int = 0,
    kind: str | None = None,
    status: str | None = None,
    schedule_id: uuid.UUID | None = None,
) -> tuple[list[ReportRun], int]:
    query = select(ReportRun)
    count = select(func.count()).select_from(ReportRun)
    if kind:
        query = query.where(ReportRun.kind == kind)
        count = count.where(ReportRun.kind == kind)
    if status:
        query = query.where(ReportRun.status == status)
        count = count.where(ReportRun.status == status)
    if schedule_id:
        query = query.where(ReportRun.schedule_id == schedule_id)
        count = count.where(ReportRun.schedule_id == schedule_id)
    rows = await session.execute(query.order_by(ReportRun.created_at.desc()).limit(limit).offset(offset))
    total = int((await session.execute(count)).scalar_one())
    return list(rows.scalars()), total


async def wait_for_run(
    ctx: AppContext, run_id: uuid.UUID, wait_seconds: float, poll: float = 0.5
) -> ReportRun:
    deadline = asyncio.get_running_loop().time() + max(wait_seconds, 0)
    while True:
        async with ctx.sessionmaker() as session:
            run = await get_run(session, run_id)
            if run.is_finished or asyncio.get_running_loop().time() >= deadline:
                return run
        await asyncio.sleep(poll)


def find_artifact(run: ReportRun, fmt: str) -> ReportArtifact:
    for artifact in run.artifacts:
        if artifact.format == fmt:
            return artifact
    raise NotFoundError(f"El informe no tiene formato '{fmt}'")


async def artifact_download_url(
    ctx: AppContext, run: ReportRun, fmt: str, *, ttl_seconds: int | None = None
) -> str | None:
    artifact = find_artifact(run, fmt)
    return await ctx.storage.presigned_url(
        artifact.object_key,
        filename=artifact_filename(run, fmt, artifact.object_key.rsplit(".", 1)[-1]),
        ttl_seconds=ttl_seconds or ctx.settings.artifact_url_ttl_seconds,
    )


def api_download_path(run_id: uuid.UUID, fmt: str) -> str:
    return f"/api/v1/reports/{run_id}/artifacts/{fmt}"


# ------------------------------------------------------------ ejecución
async def generate_report(
    ctx: AppContext, kind: str, params: dict[str, Any], *, now: datetime, allow_llm: bool
) -> tuple[AnyReport, SummaryOutcome]:
    s = ctx.settings
    limits = limits_for(s)
    report: AnyReport
    if kind == ReportKind.RELEASE_NOTES:
        report = await collect_release_notes(
            ctx.github,
            ReleaseNotesParams.model_validate(params),
            now=now,
            max_commits=min(limits.max_commits, 250),
        )
    elif kind == ReportKind.WEEKLY_ACTIVITY:
        report = await collect_weekly_activity(
            ctx.github, WeeklyActivityParams.model_validate(params), now=now, limits=limits
        )
    elif kind == ReportKind.REPO_HEALTH:
        report = await collect_repo_health(
            ctx.github, RepoHealthParams.model_validate(params), now=now, limits=limits
        )
    else:  # pragma: no cover - validado antes
        raise ReportInputError(f"Tipo desconocido: {kind}")
    outcome = await summarize(
        report,
        provider=ctx.llm,
        allow_llm=allow_llm,
        store=ctx.kv,
        budget=ctx.budget,
        max_input_chars=s.llm_max_input_chars,
        max_output_tokens=s.llm_max_output_tokens,
        cache_ttl_seconds=s.llm_cache_ttl_seconds,
    )
    report.summary = outcome.text
    report.summary_source = outcome.source
    return report, outcome


async def _store_artifacts(
    ctx: AppContext, session: AsyncSession, run: ReportRun, artifacts: dict[OutputFormat, RenderedArtifact]
) -> None:
    await session.execute(delete(ReportArtifact).where(ReportArtifact.run_id == run.id))
    for fmt, art in artifacts.items():
        key = f"reports/{run.created_at:%Y/%m}/{run.id}/{artifact_filename(run, fmt, art.extension)}"
        await ctx.storage.put(key, art.content, art.mime)
        session.add(
            ReportArtifact(
                run_id=run.id,
                format=fmt,
                object_key=key,
                bytes=len(art.content),
                mime=art.mime,
                sha256=hashlib.sha256(art.content).hexdigest(),
            )
        )


async def _discard_attempt(session: AsyncSession, run: ReportRun) -> None:
    """Deshace lo que dejó a medias un intento fallido y recarga la ejecución.

    Si el fallo vino de la propia BD (p. ej. una conexión caída, que asyncpg señala con un
    OSError) la sesión queda inservible y el commit del estado ``failed``/``queued`` lanzaba
    PendingRollbackError: la ejecución se quedaba en ``running`` para siempre. También evita
    persistir artefactos a medio guardar (borrados los del intento anterior y solo parte de los
    nuevos) cuando falla el almacenamiento a mitad de ``_store_artifacts``.
    """
    await session.rollback()
    await session.refresh(run)


async def execute_run(ctx: AppContext, run_id: uuid.UUID, *, max_attempts: int = 3) -> ReportRun:
    """Ejecuta una ejecución encolada. Idempotente: si ya terminó con éxito no hace nada."""
    async with ctx.sessionmaker() as session:
        run = await get_run(session, run_id)
        if run.status == "succeeded":
            return run
        run.status = "running"
        run.started_at = utcnow()
        run.attempts += 1
        run.error = None
        await session.commit()
        log.info("report_run_started", run_id=str(run.id), kind=run.kind, attempt=run.attempts)
        try:
            # También aquí, antes de la primera llamada a GitHub: las ejecuciones del scheduler y las
            # ya encoladas no pasan por create_run (o se crearon con otras cotas).
            params_model = PARAMS_BY_KIND[ReportKind(run.kind)].model_validate(run.params)
            check_limits(run.kind, params_model, limits_for(ctx.settings), utcnow().date())
            allow_llm = await llm_allowed_for(session, ctx.github, repositories_of(run.kind, run.params))
            report, outcome = await generate_report(
                ctx, run.kind, run.params, now=utcnow(), allow_llm=allow_llm
            )
            rendered = await asyncio.to_thread(render_report, report, list(run.formats))  # type: ignore[arg-type]
            await _store_artifacts(ctx, session, run, rendered)
            run.title = report.title[:300]
            run.summary = report.summary
            run.summary_source = report.summary_source
            run.llm_model = outcome.model
            run.llm_input_tokens = outcome.input_tokens
            run.llm_output_tokens = outcome.output_tokens
            run.report_data = report.model_dump(mode="json")
            run.status = "succeeded"
            if outcome.error:
                log.warning("report_summary_fallback", run_id=str(run.id), error=outcome.error)
        except _PERMANENT_ERRORS as exc:
            await _discard_attempt(session, run)
            run.status = "failed"
            run.error = str(exc)[:2000]
        except _TRANSIENT_ERRORS as exc:
            await _discard_attempt(session, run)
            run.error = str(exc)[:2000]
            if run.attempts < max_attempts:
                run.status = "queued"
                await session.commit()
                raise TransientReportError(run.error) from exc
            run.status = "failed"
        except Exception as exc:
            # run_id y no run.id: con la sesión rota, leer atributos de run también falla.
            log.exception("report_run_crashed", run_id=str(run_id))
            await _discard_attempt(session, run)
            run.status = "failed"
            run.error = f"Error interno: {type(exc).__name__}"
        run.finished_at = utcnow() if run.status in FINAL_STATUSES else None
        await session.commit()
        await session.refresh(run, attribute_names=["artifacts", "deliveries"])
        log.info("report_run_finished", run_id=str(run.id), status=run.status, error=run.error)
        return run


async def execute_with_retries(
    ctx: AppContext, run_id: uuid.UUID, *, max_attempts: int = 3, base_delay: float = 2.0
) -> ReportRun:
    for attempt in range(1, max_attempts + 1):
        try:
            return await execute_run(ctx, run_id, max_attempts=max_attempts)
        except TransientReportError:
            if attempt >= max_attempts:
                break
            await asyncio.sleep(base_delay * attempt)
    async with ctx.sessionmaker() as session:
        return await get_run(session, run_id)


def run_to_dict(run: ReportRun, *, include_report: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": str(run.id),
        "kind": run.kind,
        "status": run.status,
        "params": run.params,
        "formats": run.formats,
        "title": run.title,
        "summary": run.summary,
        "summary_source": run.summary_source,
        "llm_model": run.llm_model,
        "error": run.error,
        "requested_by": run.requested_by,
        "schedule_id": str(run.schedule_id) if run.schedule_id else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "artifacts": [
            {
                "format": a.format,
                "bytes": a.bytes,
                "mime": a.mime,
                "sha256": a.sha256,
                "download_path": api_download_path(run.id, a.format),
            }
            for a in run.artifacts
        ],
        "deliveries": [
            {
                "channel": d.channel,
                "target": d.target,
                "status": d.status,
                "attempts": d.attempts,
                "error": d.last_error,
            }
            for d in run.deliveries
        ],
    }
    if include_report:
        data["report"] = run.report_data
    return data
