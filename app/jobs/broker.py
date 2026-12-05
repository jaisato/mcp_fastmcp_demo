"""Broker de Taskiq.

``taskiq worker app.jobs.broker:broker app.jobs.tasks`` arranca el worker.
Con ``JOBS_BACKEND=inmemory`` (tests, CLI) las tareas se ejecutan en el propio proceso.
"""

from __future__ import annotations

from taskiq import AsyncBroker, InMemoryBroker, TaskiqEvents, TaskiqState
from taskiq_redis import ListQueueBroker

from app.config import get_settings
from app.context import build_context, get_context, has_context, set_context
from app.logging_setup import configure_logging, get_logger

log = get_logger(__name__)


def _make_broker() -> AsyncBroker:
    settings = get_settings()
    if settings.jobs_backend == "inmemory" or not settings.redis_url:
        return InMemoryBroker(await_inplace=True)
    # socket_timeout=None: el worker espera trabajo con un BRPOP sin plazo, y redis-py 8 corta por
    # defecto cualquier lectura a los 5 s con un TimeoutError que taskiq-redis no captura. Con la cola
    # vacía el proceso moría cada 5 s, y con él la tarea que estuviera en marcha.
    return ListQueueBroker(settings.redis_url, queue_name="repopulse:reports", socket_timeout=None)


broker: AsyncBroker = _make_broker()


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
    log.info("worker_started", env=settings.app_env)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _worker_shutdown(state: TaskiqState) -> None:
    if getattr(state, "owns_context", False) and has_context():
        await get_context().aclose()
        set_context(None)
