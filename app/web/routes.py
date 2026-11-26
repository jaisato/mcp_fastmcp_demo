"""Panel web (Jinja + HTMX) servido por FastAPI.

Autenticación por sesión (cookie firmada, HttpOnly, SameSite=Lax) y CSRF en
todos los POST (campo oculto o cabecera ``X-CSRF-Token`` que envía HTMX).
"""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import func, select

from app.api.deps import get_ctx, session_principal
from app.auth.ratelimit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.auth.security import ROLE_SCOPES, SCOPES, Principal
from app.context import AppContext
from app.db.models import ReportRun, Schedule
from app.rendering.render import format_dt, format_hours, markdown_to_html_fragment
from app.reports.models import ALL_FORMATS, ReportKind
from app.services import reports as report_service
from app.services import repositories as repo_service
from app.services import schedules as schedule_service
from app.services import users as user_service
from app.services.errors import ServiceError, ValidationFailed

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _md_html(value: Any) -> Markup:
    # markdown_to_html_fragment ya sanea con nh3 (allowlist): es seguro marcarlo como Markup.
    return Markup(markdown_to_html_fragment(str(value or "")))  # noqa: S704


templates.env.filters.update(dt=format_dt, hours=format_hours, md=_md_html)

KIND_LABELS = {
    "release_notes": "Release notes",
    "weekly_activity": "Actividad semanal",
    "repo_health": "Salud del repositorio",
}
templates.env.globals.update(KIND_LABELS=KIND_LABELS, ALL_FORMATS=ALL_FORMATS)


class LoginRequired(Exception):
    pass


# ------------------------------------------------------------- utilidades
def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return str(token)


async def verify_csrf(request: Request) -> None:
    expected = request.session.get("csrf", "")
    provided = request.headers.get("x-csrf-token")
    if provided is None:
        form = await request.form()
        provided = str(form.get("csrf_token", ""))
    if not expected or not hmac.compare_digest(str(expected), provided):
        raise HTTPException(403, "Token CSRF no válido; recarga la página")


async def panel_user(request: Request, ctx: AppContext = Depends(get_ctx)) -> Principal:
    principal = await session_principal(request, ctx)
    if principal is None:
        raise LoginRequired()
    return principal


def require_write(principal: Principal) -> None:
    if not principal.can("write"):
        raise HTTPException(403, "Tu rol solo permite lectura")


def render(request: Request, name: str, principal: Principal | None, **context: Any) -> HTMLResponse:
    context.update(
        request=request, user=principal, csrf=csrf_token(request), flash=request.session.pop("flash", None)
    )
    return templates.TemplateResponse(request, name, context)


def flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session["flash"] = {"message": message, "kind": kind}


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def _login_limiter(ctx: AppContext) -> RateLimiter:
    limiter = ctx.extras.get("login_limiter")
    if limiter is None:
        limiter = RedisRateLimiter(ctx.redis, 10) if ctx.redis else MemoryRateLimiter(10)
        ctx.extras["login_limiter"] = limiter
    return limiter  # type: ignore[return-value]


# -------------------------------------------------------------------- login
@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> HTMLResponse:
    return render(request, "login.html.j2", None)


@router.post("/login", response_class=HTMLResponse, dependencies=[Depends(verify_csrf)])
async def login(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    client = request.client.host if request.client else "unknown"
    if not (await _login_limiter(ctx).hit(f"login:{client}")).allowed:
        return render(request, "login.html.j2", None, error="Demasiados intentos; espera un minuto.")
    form = await request.form()
    async with ctx.sessionmaker() as session:
        user = await user_service.authenticate_user(
            session, str(form.get("email", "")), str(form.get("password", ""))
        )
        if user is None:
            return render(request, "login.html.j2", None, error="Credenciales incorrectas.")
        await session.commit()
        request.session.clear()
        request.session["user_id"] = str(user.id)
        csrf_token(request)
    return redirect("/")


@router.post("/logout", dependencies=[Depends(verify_csrf)])
async def logout(request: Request) -> Response:
    request.session.clear()
    return redirect("/login")


# ---------------------------------------------------------------- dashboard
@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> HTMLResponse:
    async with ctx.sessionmaker() as session:
        runs, total = await report_service.list_runs(session, limit=8)
        since = datetime.now(UTC) - timedelta(days=7)
        by_status = dict(
            (
                await session.execute(
                    select(ReportRun.status, func.count())
                    .where(ReportRun.created_at >= since)
                    .group_by(ReportRun.status)
                )
            ).all()
        )
        upcoming = list(
            (
                await session.execute(
                    select(Schedule).where(Schedule.enabled.is_(True)).order_by(Schedule.next_run_at).limit(5)
                )
            ).scalars()
        )
        repos = await repo_service.list_repositories(session)
    return render(
        request,
        "dashboard.html.j2",
        principal,
        runs=runs,
        total=total,
        by_status=by_status,
        upcoming=upcoming,
        repo_count=len(repos),
    )


# ----------------------------------------------------------------- informes
@router.get("/reports", response_class=HTMLResponse)
async def reports_list(
    request: Request,
    page: int = 1,
    kind: str | None = None,
    status: str | None = None,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> HTMLResponse:
    page = max(page, 1)
    kind = kind if kind in KIND_LABELS else None
    status = status if status in {"queued", "running", "succeeded", "failed"} else None
    async with ctx.sessionmaker() as session:
        runs, total = await report_service.list_runs(
            session, limit=20, offset=(page - 1) * 20, kind=kind, status=status
        )
    return render(
        request,
        "reports_list.html.j2",
        principal,
        runs=runs,
        total=total,
        page=page,
        kind=kind,
        status=status,
    )


@router.get("/reports/new", response_class=HTMLResponse)
async def report_new_form(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> HTMLResponse:
    require_write(principal)
    async with ctx.sessionmaker() as session:
        repos = await repo_service.list_repositories(session)
    return render(request, "report_new.html.j2", principal, repos=repos, form={})


def _lines(value: Any) -> list[str]:
    return [line.strip() for line in str(value or "").replace(",", "\n").splitlines() if line.strip()]


def _params_from_form(kind: str, form: Any) -> dict[str, Any]:
    repos = _lines(form.get("repositories"))
    if kind == ReportKind.WEEKLY_ACTIVITY:
        return {
            "repositories": repos,
            "since": form.get("since") or None,
            "until": form.get("until") or None,
        }
    if not repos:
        raise ValidationFailed("Indica un repositorio 'owner/repo'")
    params: dict[str, Any] = {"repository": repos[0]}
    if kind == ReportKind.RELEASE_NOTES:
        params |= {"base": form.get("base") or None, "head": form.get("head") or None}
    return params


@router.post("/reports/new", response_class=HTMLResponse, dependencies=[Depends(verify_csrf)])
async def report_create(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> Response:
    require_write(principal)
    form = await request.form()
    kind = str(form.get("kind", ""))
    formats = [str(f) for f in form.getlist("formats")]
    async with ctx.sessionmaker() as session:
        try:
            if kind not in KIND_LABELS:
                raise ValidationFailed("Tipo de informe no válido")
            run, _ = await report_service.create_run(
                ctx,
                session,
                kind=kind,
                params=_params_from_form(kind, form),
                formats=formats,
                principal=principal,
            )
        except ServiceError as exc:
            repos = await repo_service.list_repositories(session)
            return render(request, "report_new.html.j2", principal, repos=repos, form=form, error=exc.message)
    return redirect(f"/reports/{run.id}")


async def _load_run(ctx: AppContext, run_id: uuid.UUID) -> ReportRun:
    async with ctx.sessionmaker() as session:
        try:
            return await report_service.get_run(session, run_id)
        except ServiceError as exc:
            raise HTTPException(404, exc.message) from exc


@router.get("/reports/{run_id}", response_class=HTMLResponse)
async def report_detail(
    request: Request,
    run_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> HTMLResponse:
    run = await _load_run(ctx, run_id)
    return render(request, "report_detail.html.j2", principal, run=run)


@router.get("/reports/{run_id}/status", response_class=HTMLResponse)
async def report_status_partial(
    request: Request,
    run_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> HTMLResponse:
    run = await _load_run(ctx, run_id)
    response = render(request, "partials/report_status.html.j2", principal, run=run)
    if run.is_finished:
        response.headers["HX-Refresh"] = "true"  # recarga la página para mostrar resumen y descargas
    return response


@router.get("/reports/{run_id}/row", response_class=HTMLResponse)
async def report_row_partial(
    request: Request,
    run_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> HTMLResponse:
    run = await _load_run(ctx, run_id)
    return render(request, "partials/report_row.html.j2", principal, run=run)


# ------------------------------------------------------------ repositorios
@router.get("/repos", response_class=HTMLResponse)
async def repos_page(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> HTMLResponse:
    async with ctx.sessionmaker() as session:
        repos = await repo_service.list_repositories(session)
    return render(request, "repos.html.j2", principal, repos=repos)


@router.post("/repos", dependencies=[Depends(verify_csrf)])
async def repos_create(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> Response:
    require_write(principal)
    form = await request.form()
    async with ctx.sessionmaker() as session:
        try:
            repo = await repo_service.create_repository(
                session,
                ctx.github,
                full_name=str(form.get("full_name", "")),
                llm_allowed=form.get("llm_allowed") == "on",
                actor=principal.actor,
            )
            await session.commit()
            flash(request, f"Repositorio {repo.full_name} añadido")
        except Exception as exc:  # errores de validación o de GitHub se muestran al usuario
            flash(request, str(getattr(exc, "message", exc)), "error")
    return redirect("/repos")


@router.post("/repos/{repo_id}/llm", dependencies=[Depends(verify_csrf)])
async def repos_toggle_llm(
    request: Request,
    repo_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    require_write(principal)
    form = await request.form()
    async with ctx.sessionmaker() as session:
        await repo_service.update_repository(
            session, repo_id, llm_allowed=form.get("llm_allowed") == "true", actor=principal.actor
        )
        await session.commit()
    return redirect("/repos")


@router.post("/repos/{repo_id}/delete", dependencies=[Depends(verify_csrf)])
async def repos_delete(
    request: Request,
    repo_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    require_write(principal)
    async with ctx.sessionmaker() as session:
        await repo_service.delete_repository(session, repo_id, actor=principal.actor)
        await session.commit()
    flash(request, "Repositorio eliminado")
    return redirect("/repos")


# ---------------------------------------------------------- programaciones
@router.get("/schedules", response_class=HTMLResponse)
async def schedules_page(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> HTMLResponse:
    async with ctx.sessionmaker() as session:
        schedules = await schedule_service.list_schedules(session)
        repos = await repo_service.list_repositories(session)
    items = [schedule_service.schedule_to_dict(s, ctx.secret_box) for s in schedules]
    return render(request, "schedules.html.j2", principal, schedules=items, repos=repos, form={})


@router.get("/schedules/preview", response_class=HTMLResponse)
async def schedules_preview(
    request: Request,
    cron: str = "",
    timezone: str = "UTC",
    principal: Principal = Depends(panel_user),
) -> HTMLResponse:
    try:
        runs = schedule_service.next_runs(cron, timezone, datetime.now(UTC), count=3)
        error = None
    except ServiceError as exc:
        runs, error = [], exc.message
    return render(
        request, "partials/cron_preview.html.j2", principal, runs=runs, error=error, timezone=timezone
    )


def _channels_from_form(form: Any) -> list[dict[str, Any]]:
    channels: list[dict[str, Any]] = []
    if form.get("webhook_url"):
        channels.append(
            {"type": "webhook", "url": form.get("webhook_url"), "secret": form.get("webhook_secret") or None}
        )
    if form.get("slack_webhook_url"):
        channels.append({"type": "slack", "webhook_url": form.get("slack_webhook_url")})
    if form.get("email_to"):
        channels.append({"type": "email", "to": _lines(form.get("email_to")), "attach": ["pdf"]})
    if form.get("gh_issue_repo") and form.get("gh_issue_number"):
        channels.append(
            {
                "type": "github_issue",
                "repository": form.get("gh_issue_repo"),
                "issue_number": int(str(form.get("gh_issue_number"))),
            }
        )
    return channels


@router.post("/schedules", response_class=HTMLResponse, dependencies=[Depends(verify_csrf)])
async def schedules_create(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> Response:
    require_write(principal)
    form = await request.form()
    kind = str(form.get("kind", ""))
    async with ctx.sessionmaker() as session:
        try:
            if kind not in KIND_LABELS:
                raise ValidationFailed("Tipo de informe no válido")
            await schedule_service.create_schedule(
                session,
                ctx.secret_box,
                name=str(form.get("name", "")),
                kind=kind,
                params=_params_from_form(kind, form),
                cron=str(form.get("cron", "")),
                timezone=str(form.get("timezone") or "UTC"),
                formats=[str(f) for f in form.getlist("formats")] or ["pdf"],
                channels=_channels_from_form(form),
                actor=principal.actor,
                limits=report_service.limits_for(ctx.settings),
            )
            await session.commit()
        except (ServiceError, ValueError) as exc:
            schedules = await schedule_service.list_schedules(session)
            repos = await repo_service.list_repositories(session)
            items = [schedule_service.schedule_to_dict(s, ctx.secret_box) for s in schedules]
            message = getattr(exc, "message", str(exc))
            return render(
                request,
                "schedules.html.j2",
                principal,
                schedules=items,
                repos=repos,
                form=form,
                error=message,
            )
    flash(request, "Programación creada")
    return redirect("/schedules")


@router.post("/schedules/{schedule_id}/toggle", dependencies=[Depends(verify_csrf)])
async def schedules_toggle(
    request: Request,
    schedule_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    require_write(principal)
    async with ctx.sessionmaker() as session:
        schedule = await schedule_service.get_schedule(session, schedule_id)
        await schedule_service.update_schedule(
            session, ctx.secret_box, schedule_id, actor=principal.actor, enabled=not schedule.enabled
        )
        await session.commit()
    return redirect("/schedules")


@router.post("/schedules/{schedule_id}/run", dependencies=[Depends(verify_csrf)])
async def schedules_run(
    request: Request,
    schedule_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    require_write(principal)
    async with ctx.sessionmaker() as session:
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
    return redirect(f"/reports/{run.id}")


@router.post("/schedules/{schedule_id}/delete", dependencies=[Depends(verify_csrf)])
async def schedules_delete(
    request: Request,
    schedule_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    require_write(principal)
    async with ctx.sessionmaker() as session:
        await schedule_service.delete_schedule(session, schedule_id, actor=principal.actor)
        await session.commit()
    flash(request, "Programación eliminada")
    return redirect("/schedules")


# ----------------------------------------------------------------- API keys
@router.get("/settings/api-keys", response_class=HTMLResponse)
async def api_keys_page(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> HTMLResponse:
    async with ctx.sessionmaker() as session:
        keys = await user_service.list_api_keys(session)
    if not principal.is_admin:
        keys = [k for k in keys if k.user_id == principal.user_id]
    allowed = sorted(ROLE_SCOPES.get(principal.role, set()))
    return render(request, "api_keys.html.j2", principal, keys=keys, scopes=SCOPES, allowed_scopes=allowed)


@router.post("/settings/api-keys", response_class=HTMLResponse, dependencies=[Depends(verify_csrf)])
async def api_keys_create(
    request: Request, ctx: AppContext = Depends(get_ctx), principal: Principal = Depends(panel_user)
) -> Response:
    form = await request.form()
    async with ctx.sessionmaker() as session:
        user = await user_service.get_user_by_email(session, principal.email)
        token = None
        error = None
        if user is None:
            raise LoginRequired()
        try:
            _, generated = await user_service.create_api_key(
                session,
                user=user,
                name=str(form.get("name", "")),
                scopes=[str(s) for s in form.getlist("scopes")] or ["read"],
                actor=principal.actor,
            )
            await session.commit()
            token = generated.token
        except (ServiceError, ValueError) as exc:
            error = getattr(exc, "message", str(exc))
        keys = await user_service.list_api_keys(session)
    if not principal.is_admin:
        keys = [k for k in keys if k.user_id == principal.user_id]
    allowed = sorted(ROLE_SCOPES.get(principal.role, set()))
    return render(
        request,
        "api_keys.html.j2",
        principal,
        keys=keys,
        scopes=SCOPES,
        allowed_scopes=allowed,
        new_token=token,
        error=error,
    )


@router.post("/settings/api-keys/{key_id}/revoke", dependencies=[Depends(verify_csrf)])
async def api_keys_revoke(
    request: Request,
    key_id: uuid.UUID,
    ctx: AppContext = Depends(get_ctx),
    principal: Principal = Depends(panel_user),
) -> Response:
    async with ctx.sessionmaker() as session:
        keys = await user_service.list_api_keys(session)
        target = next((k for k in keys if k.id == key_id), None)
        if target is None or (not principal.is_admin and target.user_id != principal.user_id):
            raise HTTPException(404, "API key no encontrada")
        await user_service.revoke_api_key(session, key_id, actor=principal.actor)
        await session.commit()
    flash(request, "API key revocada")
    return redirect("/settings/api-keys")
