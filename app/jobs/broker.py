"""Broker de Taskiq.

``taskiq worker app.jobs.broker:broker app.jobs.tasks`` arranca el worker.
Con ``JOBS_BACKEND=inmemory`` (tests, CLI) las tareas se ejecutan en el propio proceso.
"""

from __future__ import annotations

import asyncio

from redis.asyncio import Redis
from taskiq import AsyncBroker, InMemoryBroker, TaskiqEvents, TaskiqState
from taskiq_redis import ListQueueBroker

from app.config import get_settings
from app.context import build_context, get_context, has_context, set_context
from app.jobs import liveness
from app.logging_setup import configure_logging, get_logger

log = get_logger(__name__)
LIVENESS_SECONDS = 15.0


def _make_broker() -> AsyncBroker:
    settings = get_settings()
    if settings.jobs_backend == "inmemory" or not settings.redis_url:
        return InMemoryBroker(await_inplace=True)
    # socket_timeout=None: el worker espera trabajo con un BRPOP sin plazo, y redis-py 8 corta por
    # defecto cualquier lectura a los 5 s con un TimeoutError que taskiq-redis no captura. Con la cola
    # vacía el proceso moría cada 5 s, y con él la tarea que estuviera en marcha.
    return ListQueueBroker(settings.redis_url, queue_name="repopulse:reports", socket_timeout=None)


broker: AsyncBroker = _make_broker()


async def _beat_forever(redis: Redis | None) -> None:
    """Latido del worker: se renueva mientras su bucle de eventos responde y Redis (la cola) contesta.

    El primero llega tras un intervalo entero: un proceso que muere al poco de arrancar, y que taskiq
    relanza una y otra vez, nunca llega a darse por vivo.
    """
    while True:
        await asyncio.sleep(LIVENESS_SECONDS)
        try:
            if redis is not None:
                await redis.ping()
            liveness.beat(3 * LIVENESS_SECONDS)
        except Exception:
            log.warning("worker_liveness_failed", exc_info=True)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _worker_startup(state: TaskiqState) -> None:
    if has_context():  # InMemoryBroker dentro de la API: el contexto ya existe
        return
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    settings.validate_for_runtime()
    ctx = build_context(settings)
    set_context(ctx)
    state.owns_context = True
    state.liveness = asyncio.create_task(_beat_forever(ctx.redis))
    log.info("worker_started", env=settings.app_env)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _worker_shutdown(state: TaskiqState) -> None:
    if task := getattr(state, "liveness", None):
        task.cancel()
    if getattr(state, "owns_context", False) and has_context():
        await get_context().aclose()
        set_context(None)
