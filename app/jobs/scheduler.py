"""Scheduler: convierte programaciones vencidas en ejecuciones encoladas.

Solo una instancia actúa como líder (``pg_try_advisory_lock``), así que se
pueden levantar réplicas sin duplicar informes. ``python -m app.jobs.scheduler``.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import uuid
from datetime import UTC, datetime

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth.security import SYSTEM_PRINCIPAL
from app.config import get_settings
from app.context import AppContext, build_context, set_context
from app.db.models import ReportRun, Schedule
from app.jobs import liveness
from app.logging_setup import configure_logging, get_logger
from app.services.reports import enqueue_run
from app.services.schedules import next_runs

log = get_logger(__name__)
LOCK_ID = 0x5245504F  # "REPO"


def _following_run(schedule: Schedule, now: datetime) -> datetime | None:
    """Próxima ejecución de una programación vencida; ``None`` si su cron guardado ya no se puede planificar.

    Pasa con expresiones guardadas antes de validarlas al dar de alta (``0 0 31 2 *``), o que una versión
    nueva de croniter o de tzdata deja de aceptar. Lanzar aquí sacaba la excepción del bucle antes del
    commit: ninguna programación vencida recibía su ejecución, ni en este tick ni en los siguientes. Sin
    ``next_run_at`` deja de reclamarse hasta que alguien corrija el cron (``update_schedule`` lo vuelve a
    calcular); ``enabled`` no se toca porque es del usuario.
    """
    try:
        return next_runs(schedule.cron, schedule.timezone, now)[0]
    except Exception:
        log.exception(
            "schedule_unschedulable",
            schedule_id=str(schedule.id),
            cron=schedule.cron,
            timezone=schedule.timezone,
        )
        return None


async def tick(ctx: AppContext, now: datetime | None = None) -> list[uuid.UUID]:
    now = now or datetime.now(UTC)
    created: list[uuid.UUID] = []
    async with ctx.sessionmaker() as session:
        query = select(Schedule).where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
        if ctx.engine.dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        for schedule in (await session.execute(query)).scalars():
            following = _following_run(schedule, now)
            run = ReportRun(
                kind=schedule.kind,
                params=schedule.params,
                formats=schedule.formats,
                status="queued",
                requested_by=f"schedule:{schedule.id}",
                schedule_id=schedule.id,
                idempotency_key=f"schedule:{schedule.id}:{schedule.next_run_at:%Y%m%dT%H%M}",
            )
            session.add(run)
            await session.flush()
            schedule.last_run_at = now
            schedule.last_run_id = run.id
            schedule.next_run_at = following
            created.append(run.id)
        await session.commit()
    for run_id in created:
        await enqueue_run(ctx, run_id)
    if created:
        log.info("schedules_enqueued", count=len(created), actor=SYSTEM_PRINCIPAL.actor)
    return created


async def _try_lock(conn: AsyncConnection) -> bool:
    if conn.dialect.name != "postgresql":
        return True
    result = await conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": LOCK_ID})
    return bool(result.scalar())


async def _heartbeat(url: str | None) -> None:
    if not url:
        return
    with contextlib.suppress(httpx.HTTPError):
        async with httpx.AsyncClient(timeout=5) as client:
            await client.get(url)


async def run_forever(ctx: AppContext, stop: asyncio.Event) -> None:
    interval = ctx.settings.scheduler_interval_seconds
    alive_for = 3 * interval + 30  # margen para un tick lento antes de que el contenedor pase a unhealthy
    async with ctx.engine.connect() as lock_conn:
        while not stop.is_set():
            if await _try_lock(lock_conn):
                break
            liveness.beat(alive_for)  # en espera, pero vivo y con la base de datos accesible
            log.info("scheduler_standby", reason="otra instancia tiene el lock")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval)
        log.info("scheduler_leader")
        while not stop.is_set():
            try:
                await tick(ctx)
                liveness.beat(alive_for)
                await _heartbeat(ctx.settings.scheduler_heartbeat_url)
            except Exception:
                log.exception("scheduler_tick_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    settings.validate_for_runtime()
    ctx = build_context(settings, use_llm_from_settings=False)
    set_context(ctx)
    from app.jobs.broker import broker

    await broker.startup()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await run_forever(ctx, stop)
    finally:
        await broker.shutdown()
        await ctx.aclose()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
