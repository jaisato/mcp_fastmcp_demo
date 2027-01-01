"""Inicialización de Sentry SDK 3.x sin recogida de PII."""

from __future__ import annotations

import sentry_sdk
from sentry_sdk.data_collection import _resolve_data_collection

from app.config import Settings
from app.main import _init_sentry


def test_init_sentry_noop_sin_dsn(monkeypatch):
    called = False

    def fake_init(**kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(sentry_sdk, "init", fake_init)
    _init_sentry(Settings(sentry_dsn=None))
    assert not called


def test_init_sentry_desactiva_recogida_de_pii(monkeypatch):
    captured: dict[str, object] = {}

    def fake_init(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(sentry_sdk, "init", fake_init)
    settings = Settings(sentry_dsn="https://public@example.ingest.sentry.io/1")
    _init_sentry(settings)

    assert captured["dsn"] == settings.sentry_dsn
    assert captured["environment"] == settings.app_env
    assert captured["release"] == settings.app_version
    resolved = _resolve_data_collection(captured)
    assert resolved["user_info"] is False
    assert resolved["cookies"] == {"mode": "off"}
    assert resolved["http_headers"] == {"request": {"mode": "off"}}
    assert resolved["http_bodies"] == []
    assert resolved["url_query_params"] == {"mode": "off"}
    assert resolved["gen_ai"] == {"inputs": False, "outputs": False}
    assert resolved["mcp"] == {"inputs": False, "outputs": False}
