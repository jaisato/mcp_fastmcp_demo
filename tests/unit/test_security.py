from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.auth import security
from app.config import Settings


def test_api_keys():
    key = security.generate_api_key()
    assert key.token.startswith(f"rp_{key.prefix}_")
    assert security.parse_api_key(key.token) == key.prefix
    assert security.api_key_matches(key.token, key.key_hash)
    assert not security.api_key_matches(key.token + "x", key.key_hash)
    for bad in ["", "rp_short_x", "xx_12345678_" + "a" * 30, "rp_12345678_corto"]:
        assert security.parse_api_key(bad) is None


def test_passwords():
    hashed = security.hash_password("una-clave-larga")
    assert security.verify_password(hashed, "una-clave-larga")
    assert not security.verify_password(hashed, "otra")
    assert not security.verify_password("no-es-un-hash", "x")


def test_scopes_y_principal():
    assert security.normalize_scopes(["write", "read", "read"]) == ["read", "write"]
    with pytest.raises(ValueError, match="desconocidos"):
        security.normalize_scopes(["root"])
    assert security.has_scopes({"admin"}, {"write"})
    assert not security.has_scopes({"read"}, {"write"})
    p = security.Principal(user_id=None, email="x", role="viewer", scopes=frozenset({"read"}))
    assert p.actor == "api_key" and not p.is_admin and p.can("read")
    assert security.SYSTEM_PRINCIPAL.actor == "system"


def test_secret_box():
    box = security.SecretBox(Settings().fernet_key_bytes())
    token = box.encrypt("https://hooks.slack.com/services/x")
    assert box.is_encrypted(token)
    assert box.decrypt(token) == "https://hooks.slack.com/services/x"
    assert box.decrypt("plano") == "plano"
    other = security.SecretBox(
        Settings(secret_key=SecretStr("otra-clave-distinta-de-32-caracteres!!")).fernet_key_bytes()
    )
    with pytest.raises(ValueError, match="descifrar"):
        other.decrypt(token)


def test_settings_de_produccion_inseguros():
    Settings(app_env="dev").validate_for_runtime()
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        Settings(app_env="prod").validate_for_runtime()
    with pytest.raises(RuntimeError, match="LEGACY_PUBLIC"):
        Settings(app_env="prod", secret_key=SecretStr("x" * 40), legacy_public=True).validate_for_runtime()
    ok = Settings(app_env="staging", secret_key=SecretStr("x" * 40), webhook_allow_private=False)
    ok.validate_for_runtime()
    assert ok.is_production
    assert Settings(redis_url="").redis_url is None
    explicit = Settings(fernet_key=SecretStr("A" * 43 + "="))
    assert explicit.fernet_key_bytes() == b"A" * 43 + b"="


async def test_memory_rate_limiter_drops_closed_windows(time_machine):
    from app.auth.ratelimit import MemoryRateLimiter

    time_machine.move_to("2026-10-01T10:00:05Z", tick=False)
    limiter = MemoryRateLimiter(2)
    for n in range(50):
        assert (await limiter.hit(f"login:10.0.0.{n}")).allowed
    assert (await limiter.hit("login:10.0.0.1")).allowed
    assert not (await limiter.hit("login:10.0.0.1")).allowed

    # Ventana siguiente: el contador se reinicia y las 50 IPs del minuto
    # anterior desaparecen en vez de acumularse para siempre.
    time_machine.move_to("2026-10-01T10:01:05Z", tick=False)
    assert (await limiter.hit("login:10.0.0.1")).allowed
    assert set(limiter._windows) == {"login:10.0.0.1"}
