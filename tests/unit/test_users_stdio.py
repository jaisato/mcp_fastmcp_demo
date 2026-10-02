"""Casos límite de usuarios/API keys y cliente MCP por stdio (subproceso real)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.client.mcp_stdio_client import call_tool
from app.services import users
from app.services.errors import ConflictError, NotFoundError, ValidationFailed


async def test_validaciones_de_usuario(ctx):
    async with ctx.sessionmaker() as session:
        for kwargs, error in (
            ({"email": "sin-arroba", "password": "x" * 12}, "Email"),
            ({"email": "a@example.com", "password": "corta"}, "10 caracteres"),
            ({"email": "a@example.com", "password": "x" * 12, "role": "root"}, "Rol"),
        ):
            with pytest.raises(ValidationFailed, match=error):
                await users.create_user(session, **kwargs)
        user = await users.create_user(session, email="A@Example.com", password="x" * 12)
        assert user.email == "a@example.com"
        with pytest.raises(ConflictError):
            await users.create_user(session, email="a@example.com", password="x" * 12)
        with pytest.raises(ValidationFailed, match="nombre"):
            await users.create_api_key(session, user=user, name=" ", scopes=["read"])
        with pytest.raises(NotFoundError):
            import uuid

            await users.revoke_api_key(session, uuid.uuid4(), actor="t")
        assert await users.authenticate_user(session, "a@example.com", "mala") is None
        assert await users.authenticate_user(session, "a@example.com", "x" * 12) is not None


async def test_keys_caducadas_revocadas_o_de_usuarios_inactivos(ctx):
    async with ctx.sessionmaker() as session:
        user = await users.create_user(session, email="b@example.com", password="x" * 12, role="editor")
        _, expired = await users.create_api_key(
            session, user=user, name="old", scopes=["read"], expires_at=datetime.now(UTC) - timedelta(days=1)
        )
        key, active = await users.create_api_key(session, user=user, name="ok", scopes=["read", "write"])
        await session.commit()
        assert await users.principal_for_token(session, expired.token) is None
        assert await users.principal_for_token(session, "no-es-una-key") is None
        assert await users.principal_for_token(session, active.token[:-1] + "x") is None
        principal = await users.principal_for_token(session, active.token)
        assert principal is not None and principal.can("write")
        # Degradar el rol reduce los scopes efectivos de sus keys.
        user.role = "viewer"
        await session.commit()
        assert not (await users.principal_for_token(session, active.token)).can("write")
        user.is_active = False
        await session.commit()
        assert await users.principal_for_token(session, active.token) is None
        await users.revoke_api_key(session, key.id, actor="t")
        await users.revoke_api_key(session, key.id, actor="t")  # idempotente


async def test_cliente_stdio_arranca_el_servidor_mcp_real():
    result = await call_tool("github", "repo_summary", {"owner": "..", "repo": "user"})
    assert result["is_error"] is True
    assert "owner no valido" in result["content"][0]
