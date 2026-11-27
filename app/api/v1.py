"""API REST v1."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from fastapi.responses import PlainTextResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_ctx, get_session, require
from app.api.schemas import (
    ApiKeyCreated,
    ApiKeyIn,
    ApiKeyOut,
    CronPreview,
    MeOut,
    ReleaseNotesRequest,
    RepoHealthRequest,
    RepositoryIn,
    RepositoryOut,
    RepositoryPatch,
    RunList,
    RunOut,
    ScheduleIn,
    ScheduleOut,
    SchedulePatch,
    WeeklyActivityRequest,
)
from app.auth.security import Principal
from app.context import AppContext
from app.db.models import ApiKey, Repository
from app.rendering.render import render_markdown
from app.reports.models import ReportKind, report_from_dict
from app.services import reports as report_service
from app.services import repositories as repo_service
from app.services import schedules as schedule_service
from app.services import users as user_service
from app.services.errors import NotFoundError, ValidationFailed

router = APIRouter(prefix="/api/v1")

Wait = Annotated[int, Query(ge=0, le=120, description="Segundos a esperar a que termine")]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)]


def _run_out(run: Any) -> RunOut:
    return RunOut.model_validate(report_service.run_to_dict(run))


async def _create_report(
    kind: ReportKind,
    body: Any,
    response: Response,
    ctx: AppContext,
    session: AsyncSession,
    principal: Principal,
    wait: int,
    idempotency_key: str | None,
) -> RunOut:
    params = body.model_dump(mode="json", exclude={"formats"})
    run, created = await report_service.create_run(
        ctx,
        session,
        kind=kind,
        params=params,
        formats=body.formats,
        principal=principal,
        idempotency_key=idempotency_key,
    )
    if wait:
        run = await report_service.wait_for_run(ctx, run.id, min(wait, ctx.settings.max_wait_seconds))
    response.headers["Location"] = f"/api/v1/reports/{run.id}"
    response.status_code = status.HTTP_200_OK if run.is_finished else status.HTTP_202_ACCEPTED
    if not created:
        response.headers["Idempotent-Replayed"] = "true"
    return _run_out(run)


# ------------------------------------------------------------------ informes
@router.post("/reports/release-notes", response_model=RunOut, status_code=202, tags=["reports"])
async def create_release_notes(
    body: ReleaseNotesRequest,
    response: Response,
    wait: Wait = 0,
    idempotency_key: IdempotencyKey = None,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RunOut:
    """Release notes entre dos refs (por defecto: release anterior → rama principal)."""
    return await _create_report(
        ReportKind.RELEASE_NOTES, body, response, ctx, session, principal, wait, idempotency_key
    )


@router.post("/reports/weekly-activity", response_model=RunOut, status_code=202, tags=["reports"])
async def create_weekly_activity(
    body: WeeklyActivityRequest,
    response: Response,
    wait: Wait = 0,
    idempotency_key: IdempotencyKey = None,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RunOut:
    """Actividad de uno o varios repositorios en una ventana de fechas (por defecto, últimos 7 días)."""
    return await _create_report(
        ReportKind.WEEKLY_ACTIVITY, body, response, ctx, session, principal, wait, idempotency_key
    )


@router.post("/reports/repo-health", response_model=RunOut, status_code=202, tags=["reports"])
async def create_repo_health(
    body: RepoHealthRequest,
    response: Response,
    wait: Wait = 0,
    idempotency_key: IdempotencyKey = None,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RunOut:
    """Salud del repositorio: score 0-100 explicado y recomendaciones."""
    return await _create_report(
        ReportKind.REPO_HEALTH, body, response, ctx, session, principal, wait, idempotency_key
    )


@router.get("/reports", response_model=RunList, tags=["reports"])
async def list_reports(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    kind: ReportKind | None = None,
    status_filter: Annotated[
        str | None, Query(alias="status", pattern="^(queued|running|succeeded|failed)$")
    ] = None,
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require("read")),
) -> RunList:
    runs, total = await report_service.list_runs(
        session, limit=limit, offset=offset, kind=kind.value if kind else None, status=status_filter
    )
    return RunList(items=[_run_out(r) for r in runs], total=total, limit=limit, offset=offset)


@router.get("/reports/{run_id}", response_model=RunOut, tags=["reports"])
async def get_report(
    run_id: uuid.UUID,
    wait: Wait = 0,
    ctx: AppContext = Depends(get_ctx),
    _: Principal = Depends(require("read")),
) -> RunOut:
    run = await report_service.wait_for_run(ctx, run_id, min(wait, ctx.settings.max_wait_seconds))
    return _run_out(run)


@router.get("/reports/{run_id}/markdown", response_class=PlainTextResponse, tags=["reports"])
async def get_report_markdown(
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require("read")),
) -> PlainTextResponse:
    run = await report_service.get_run(session, run_id)
    if run.status != "succeeded" or not run.report_data:
        raise NotFoundError(f"El informe está en estado '{run.status}'")
    return PlainTextResponse(render_markdown(report_from_dict(run.report_data)), media_type="text/markdown")


@router.get("/reports/{run_id}/artifacts/{fmt}", tags=["reports"], response_model=None)
async def download_artifact(
    run_id: uuid.UUID,
    fmt: Annotated[str, Path(pattern="^(markdown|html|pdf|docx)$")],
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require("read")),
) -> Response:
    """Redirige a una URL firmada temporal (S3) o sirve el fichero (almacenamiento local)."""
    run = await report_service.get_run(session, run_id)
    artifact = report_service.find_artifact(run, fmt)
    url = await report_service.artifact_download_url(ctx, run, fmt)
    if url:
        return RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    data = await ctx.storage.get(artifact.object_key)
    filename = report_service.artifact_filename(run, fmt, artifact.object_key.rsplit(".", 1)[-1])
    return Response(
        data,
        media_type=artifact.mime,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


# ------------------------------------------------------------ repositorios
def _repo_out(repo: Repository) -> RepositoryOut:
    return RepositoryOut(
        id=str(repo.id),
        full_name=repo.full_name,
        default_branch=repo.default_branch,
        llm_allowed=repo.llm_allowed,
        created_at=repo.created_at,
    )


@router.get("/repositories", response_model=list[RepositoryOut], tags=["repositories"])
async def list_repositories(
    session: AsyncSession = Depends(get_session), _: Principal = Depends(require("read"))
) -> list[RepositoryOut]:
    return [_repo_out(r) for r in await repo_service.list_repositories(session)]


@router.post("/repositories", response_model=RepositoryOut, status_code=201, tags=["repositories"])
async def create_repository(
    body: RepositoryIn,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RepositoryOut:
    repo = await repo_service.create_repository(
        session, ctx.github, full_name=body.full_name, llm_allowed=body.llm_allowed, actor=principal.actor
    )
    await session.commit()
    return _repo_out(repo)


@router.patch("/repositories/{repo_id}", response_model=RepositoryOut, tags=["repositories"])
async def patch_repository(
    repo_id: uuid.UUID,
    body: RepositoryPatch,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RepositoryOut:
    repo = await repo_service.update_repository(
        session, repo_id, llm_allowed=body.llm_allowed, actor=principal.actor
    )
    await session.commit()
    return _repo_out(repo)


@router.delete("/repositories/{repo_id}", status_code=204, tags=["repositories"])
async def delete_repository(
    repo_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> Response:
    await repo_service.delete_repository(session, repo_id, actor=principal.actor)
    await session.commit()
    return Response(status_code=204)


# ---------------------------------------------------------- programaciones
def _schedule_out(schedule: Any, ctx: AppContext) -> ScheduleOut:
    return ScheduleOut.model_validate(schedule_service.schedule_to_dict(schedule, ctx.secret_box))


@router.get("/schedules", response_model=list[ScheduleOut], tags=["schedules"])
async def list_schedules(
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require("read")),
) -> list[ScheduleOut]:
    return [_schedule_out(s, ctx) for s in await schedule_service.list_schedules(session)]


@router.get("/schedules/preview", response_model=CronPreview, tags=["schedules"])
async def preview_cron(
    cron: str,
    timezone: str = "UTC",
    _: Principal = Depends(require("read")),
) -> CronPreview:
    runs = schedule_service.next_runs(cron, timezone, datetime.now(UTC), count=5)
    return CronPreview(cron=cron, timezone=timezone, next_runs=runs)


@router.post("/schedules", response_model=ScheduleOut, status_code=201, tags=["schedules"])
async def create_schedule(
    body: ScheduleIn,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> ScheduleOut:
    schedule = await schedule_service.create_schedule(
        session,
        ctx.secret_box,
        name=body.name,
        kind=body.kind.value,
        params=body.params,
        cron=body.cron,
        timezone=body.timezone,
        formats=list(body.formats),
        channels=body.channels,
        enabled=body.enabled,
        actor=principal.actor,
        limits=report_service.limits_for(ctx.settings),
    )
    await session.commit()
    return _schedule_out(schedule, ctx)


@router.get("/schedules/{schedule_id}", response_model=ScheduleOut, tags=["schedules"])
async def get_schedule(
    schedule_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    _: Principal = Depends(require("read")),
) -> ScheduleOut:
    return _schedule_out(await schedule_service.get_schedule(session, schedule_id), ctx)


@router.patch("/schedules/{schedule_id}", response_model=ScheduleOut, tags=["schedules"])
async def patch_schedule(
    schedule_id: uuid.UUID,
    body: SchedulePatch,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> ScheduleOut:
    changes = body.model_dump(exclude_unset=True)
    schedule = await schedule_service.update_schedule(
        session,
        ctx.secret_box,
        schedule_id,
        actor=principal.actor,
        limits=report_service.limits_for(ctx.settings),
        **changes,
    )
    await session.commit()
    return _schedule_out(schedule, ctx)


@router.delete("/schedules/{schedule_id}", status_code=204, tags=["schedules"])
async def delete_schedule(
    schedule_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> Response:
    await schedule_service.delete_schedule(session, schedule_id, actor=principal.actor)
    await session.commit()
    return Response(status_code=204)


@router.post("/schedules/{schedule_id}/run", response_model=RunOut, status_code=202, tags=["schedules"])
async def run_schedule_now(
    schedule_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("write")),
) -> RunOut:
    """Lanza la programación ahora (incluidas sus entregas)."""
    schedule = await schedule_service.get_schedule(session, schedule_id)
    run, _ = await report_service.create_run(
        ctx,
        session,
        kind=schedule.kind,
        params=schedule.params,
        formats=schedule.formats,
        principal=principal,
        schedule_id=schedule.id,
    )
    return _run_out(run)


# --------------------------------------------------------------- identidad
@router.get("/me", response_model=MeOut, tags=["auth"])
async def me(principal: Principal = Depends(require())) -> MeOut:
    return MeOut(
        email=principal.email, role=principal.role, scopes=sorted(principal.scopes), via=principal.via
    )


def _key_out(key: ApiKey) -> dict[str, Any]:
    return {
        "id": str(key.id),
        "name": key.name,
        "prefix": key.prefix,
        "scopes": key.scopes,
        "user_email": key.user.email,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "revoked_at": key.revoked_at,
        "last_used_at": key.last_used_at,
    }


@router.get("/api-keys", response_model=list[ApiKeyOut], tags=["auth"])
async def list_keys(
    session: AsyncSession = Depends(get_session), _: Principal = Depends(require("admin"))
) -> list[ApiKeyOut]:
    return [ApiKeyOut.model_validate(_key_out(k)) for k in await user_service.list_api_keys(session)]


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201, tags=["auth"])
async def create_key(
    body: ApiKeyIn,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("admin")),
) -> ApiKeyCreated:
    email = body.user_email or principal.email
    user = await user_service.get_user_by_email(session, email)
    if user is None:
        raise ValidationFailed(f"No existe el usuario {email}")
    try:
        expires = datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days else None
        key, generated = await user_service.create_api_key(
            session, user=user, name=body.name, scopes=body.scopes, expires_at=expires, actor=principal.actor
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    await session.commit()
    await session.refresh(key, attribute_names=["user"])
    return ApiKeyCreated.model_validate({**_key_out(key), "token": generated.token})


@router.delete("/api-keys/{key_id}", response_model=ApiKeyOut, tags=["auth"])
async def revoke_key(
    key_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require("admin")),
) -> ApiKeyOut:
    key = await user_service.revoke_api_key(session, key_id, actor=principal.actor)
    await session.commit()
    await session.refresh(key, attribute_names=["user"])
    return ApiKeyOut.model_validate(_key_out(key))
