"""Latido de worker y scheduler, que es lo que mira su healthcheck en producción."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from taskiq import TaskiqState

from app.context import has_context, set_context
from app.jobs import broker as broker_module
from app.jobs import liveness, scheduler

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PROD = yaml.safe_load((ROOT / "deploy/compose.prod.yaml").read_text())
PROD_ALIVE_FILE = str(liveness.ALIVE_FILE)  # antes de que la fixture `alive` lo lleve al directorio del test


def _healthcheck(alive: Path) -> int:
    """Ejecuta la orden de healthcheck de compose.prod.yaml contra el fichero de latido del test."""
    kind, command = COMPOSE_PROD["services"]["worker"]["healthcheck"]["test"]
    assert kind == "CMD-SHELL" and PROD_ALIVE_FILE in command
    assert COMPOSE_PROD["services"]["scheduler"]["healthcheck"]["test"] == [kind, command]
    command = command.replace("$$", "$").replace(PROD_ALIVE_FILE, str(alive))
    return subprocess.run(["sh", "-c", command], capture_output=True, check=False).returncode


async def _espera(condicion: Callable[[], bool], plazo: float = 5.0) -> bool:
    """Sondea en vez de dormir un tiempo fijo: con la máquina cargada el latido puede tardar."""
    limite = time.monotonic() + plazo
    while not condicion() and time.monotonic() < limite:
        await asyncio.sleep(0.01)
    return condicion()


async def _cancela(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def test_el_healthcheck_de_compose_sigue_al_latido(alive):
    assert _healthcheck(alive) != 0  # sin latido todavía
    liveness.beat(60)
    assert 50 < alive.stat().st_mtime - time.time() <= 60
    assert _healthcheck(alive) == 0
    liveness.beat(-1)  # caducado: el proceso dejó de renovarlo
    assert _healthcheck(alive) != 0


def test_un_latido_que_no_se_puede_escribir_no_tumba_el_proceso(tmp_path, monkeypatch):
    monkeypatch.setattr(liveness, "ALIVE_FILE", tmp_path / "no-existe" / "alive")
    liveness.beat(60)


async def _scheduler(ctx) -> tuple[asyncio.Task[None], asyncio.Event]:
    ctx.settings.scheduler_interval_seconds = 0.01
    stop = asyncio.Event()
    return asyncio.create_task(scheduler.run_forever(ctx, stop)), stop


async def test_scheduler_late_tras_un_tick_correcto(ctx, alive):
    task, stop = await _scheduler(ctx)
    assert await _espera(alive.exists)
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    assert _healthcheck(alive) == 0


async def test_scheduler_no_late_si_el_tick_falla(ctx, alive, monkeypatch):
    async def roto(_ctx):
        raise RuntimeError("base de datos caída")

    monkeypatch.setattr(scheduler, "tick", roto)
    task, stop = await _scheduler(ctx)
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    assert not alive.exists()


async def test_scheduler_en_espera_tambien_late(ctx, alive, monkeypatch):
    async def sin_lock(_conn):
        return False

    monkeypatch.setattr(scheduler, "_try_lock", sin_lock)
    task, stop = await _scheduler(ctx)
    assert await _espera(alive.exists)
    assert _healthcheck(alive) == 0
    stop.set()
    await asyncio.wait_for(task, timeout=5)


class _Redis:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    async def ping(self) -> bool:
        if not self.ok:
            raise ConnectionError("redis caído")
        return True


@pytest.mark.parametrize("redis", [None, _Redis(ok=True)], ids=["sin-redis", "redis-contesta"])
async def test_worker_late_mientras_la_cola_contesta(alive, monkeypatch, redis):
    monkeypatch.setattr(broker_module, "LIVENESS_SECONDS", 0.01)
    task = asyncio.create_task(broker_module._beat_forever(redis))
    assert await _espera(alive.exists)
    await _cancela(task)


async def test_worker_no_late_si_la_cola_no_contesta(alive, monkeypatch):
    monkeypatch.setattr(broker_module, "LIVENESS_SECONDS", 0.01)
    task = asyncio.create_task(broker_module._beat_forever(_Redis(ok=False)))
    await asyncio.sleep(0.1)
    await _cancela(task)
    assert not alive.exists()


async def test_worker_no_se_da_por_vivo_hasta_sobrevivir_un_intervalo(alive, monkeypatch):
    # Un proceso que muere a los pocos segundos y se relanza en bucle no debe llegar a latir.
    monkeypatch.setattr(broker_module, "LIVENESS_SECONDS", 1.0)
    task = asyncio.create_task(broker_module._beat_forever(None))
    await asyncio.sleep(0.1)
    assert not alive.exists()
    assert await _espera(alive.exists)
    await _cancela(task)


async def test_worker_arranca_el_latido_y_lo_para_al_salir(alive, monkeypatch):
    monkeypatch.setattr(broker_module, "LIVENESS_SECONDS", 0.01)
    set_context(None)
    state = TaskiqState()
    await broker_module._worker_startup(state)
    try:
        assert await _espera(alive.exists)
    finally:
        await broker_module._worker_shutdown(state)
    with contextlib.suppress(asyncio.CancelledError):
        await state.liveness
    assert state.liveness.cancelled() and not has_context()
