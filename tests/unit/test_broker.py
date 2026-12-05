"""Broker de Taskiq sobre Redis: lo que el worker necesita para esperar trabajo sin morir."""

from __future__ import annotations

from app.config import get_settings
from app.jobs import broker as broker_module


def test_el_broker_de_redis_espera_trabajo_sin_plazo_de_lectura(monkeypatch):
    # Con el plazo de 5 s que redis-py 8 pone por defecto, el BRPOP del worker moría con la cola vacía.
    settings = get_settings().model_copy(update={"jobs_backend": "redis", "redis_url": "redis://cola:6379/0"})
    monkeypatch.setattr(broker_module, "get_settings", lambda: settings)
    made = broker_module._make_broker()
    assert made.connection_pool.connection_kwargs["socket_timeout"] is None
