"""CLI de administración: ``python -m app.cli --help``."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

import typer

from app.auth.security import SYSTEM_PRINCIPAL
from app.config import get_settings
from app.context import AppContext, build_context, set_context
from app.logging_setup import configure_logging
from app.reports.models import ReportKind
from app.services import reports as report_service
from app.services import users as user_service

app = typer.Typer(help="Administración de RepoPulse", no_args_is_help=True)


def _run[T](coro_factory: Callable[[AppContext], Awaitable[T]]) -> T:
    async def runner() -> T:
        settings = get_settings()
        configure_logging(settings.log_level, settings.log_json)
        ctx = build_context(settings)
        set_context(ctx)
        try:
            return await coro_factory(ctx)
        finally:
            await ctx.aclose()
            set_context(None)

    return asyncio.run(runner())


@app.command("create-admin")
def create_admin(
    email: Annotated[str, typer.Option(prompt=True)],
    password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)],
) -> None:
    """Crea un usuario administrador."""

    async def go(ctx: AppContext) -> None:
        async with ctx.sessionmaker() as session:
            user = await user_service.create_user(
                session, email=email, password=password, role="admin", actor="cli"
            )
            await session.commit()
            typer.echo(f"Administrador creado: {user.email}")

    _run(go)


@app.command("create-user")
def create_user(
    email: Annotated[str, typer.Option()],
    password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)],
    role: Annotated[str, typer.Option(help="admin | editor | viewer")] = "editor",
) -> None:
    """Crea un usuario con el rol indicado."""

    async def go(ctx: AppContext) -> None:
        async with ctx.sessionmaker() as session:
            user = await user_service.create_user(
                session, email=email, password=password, role=role, actor="cli"
            )
            await session.commit()
            typer.echo(f"Usuario creado: {user.email} ({user.role})")

    _run(go)


@app.command("create-api-key")
def create_api_key(
    email: Annotated[str, typer.Option(help="Usuario propietario")],
    name: Annotated[str, typer.Option()] = "cli",
    scopes: Annotated[str, typer.Option(help="Separados por comas")] = "read,write,mcp",
) -> None:
    """Crea una API key y la muestra (una sola vez)."""

    async def go(ctx: AppContext) -> None:
        async with ctx.sessionmaker() as session:
            user = await user_service.get_user_by_email(session, email)
            if user is None:
                raise typer.BadParameter(f"No existe el usuario {email}")
            _, generated = await user_service.create_api_key(
                session,
                user=user,
                name=name,
                scopes=[s.strip() for s in scopes.split(",") if s.strip()],
                actor="cli",
            )
            await session.commit()
            typer.echo(generated.token)

    _run(go)


@app.command("seed-dev")
def seed_dev() -> None:
    """Datos de desarrollo: admin (SEED_ADMIN_*) y una API key impresa. Idempotente. Solo dev/test."""
    settings = get_settings()
    if settings.is_production:
        typer.echo("seed-dev está deshabilitado en staging/prod", err=True)
        raise typer.Exit(1)

    async def go(ctx: AppContext) -> None:
        async with ctx.sessionmaker() as session:
            user = await user_service.get_user_by_email(session, settings.seed_admin_email)
            if user is None:
                user = await user_service.create_user(
                    session,
                    email=settings.seed_admin_email,
                    password=settings.seed_admin_password.get_secret_value(),
                    role="admin",
                    actor="seed",
                )
                typer.echo(
                    f"Admin: {settings.seed_admin_email} / {settings.seed_admin_password.get_secret_value()}"
                )
            else:
                typer.echo(f"Admin ya existe: {settings.seed_admin_email}")
            _, generated = await user_service.create_api_key(
                session,
                user=user,
                name=f"dev-{datetime.now(UTC):%Y%m%d%H%M%S}",
                scopes=["admin"],
                actor="seed",
            )
            await session.commit()
            typer.echo(f"API key (admin): {generated.token}")

    _run(go)


@app.command("run-report")
def run_report(
    kind: Annotated[ReportKind, typer.Argument()],
    repo: Annotated[list[str], typer.Option("--repo", "-r", help="owner/repo (repetible)")],
    base: Annotated[str | None, typer.Option()] = None,
    head: Annotated[str | None, typer.Option()] = None,
    since: Annotated[str | None, typer.Option()] = None,
    until: Annotated[str | None, typer.Option()] = None,
    formats: Annotated[str, typer.Option(help="Separados por comas")] = "pdf,markdown",
    output: Annotated[str | None, typer.Option(help="Directorio donde guardar los artefactos")] = None,
) -> None:
    """Genera un informe en este proceso (sin worker) y opcionalmente guarda los ficheros."""
    params: dict[str, object]
    if kind == ReportKind.WEEKLY_ACTIVITY:
        params = {"repositories": repo, "since": since, "until": until}
    elif kind == ReportKind.RELEASE_NOTES:
        params = {"repository": repo[0], "base": base, "head": head}
    else:
        params = {"repository": repo[0]}

    async def go(ctx: AppContext) -> None:
        async with ctx.sessionmaker() as session:
            run, _ = await report_service.create_run(
                ctx,
                session,
                kind=kind,
                params=params,
                formats=formats.split(","),
                principal=SYSTEM_PRINCIPAL,
                enqueue=False,
            )
        run = await report_service.execute_with_retries(ctx, run.id)
        typer.echo(json.dumps(report_service.run_to_dict(run), indent=2, ensure_ascii=False))
        if output and run.status == "succeeded":
            from pathlib import Path

            out = Path(output)
            await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)
            for artifact in run.artifacts:
                data = await ctx.storage.get(artifact.object_key)
                name = report_service.artifact_filename(
                    run, artifact.format, artifact.object_key.rsplit(".", 1)[-1]
                )
                await asyncio.to_thread((out / name).write_bytes, data)
                typer.echo(f"→ {out / name}")
        if run.status != "succeeded":
            raise typer.Exit(1)

    _run(go)


@app.command("deliver")
def deliver(run_id: str) -> None:
    """Reintenta las entregas de una ejecución programada."""
    from app.services.deliveries import deliver_run

    async def go(ctx: AppContext) -> None:
        results = await deliver_run(ctx, uuid.UUID(run_id))
        for d in results:
            typer.echo(f"{d.channel}: {d.status} ({d.last_error or 'ok'})")

    _run(go)


if __name__ == "__main__":  # pragma: no cover
    app()
