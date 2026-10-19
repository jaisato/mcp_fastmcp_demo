"""Identidad y scopes de una llamada MCP, comunes a todos los servidores montados."""

from __future__ import annotations

import uuid

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token, get_http_request

from app.auth.security import SYSTEM_PRINCIPAL, Principal


def current_principal() -> Principal:
    """Identidad de la llamada: la API key del token Bearer, o el sistema en stdio (local)."""
    try:
        get_http_request()
    except RuntimeError:
        return SYSTEM_PRINCIPAL
    token = get_access_token()
    if token is None:
        raise ToolError("No autenticado")
    claims = token.claims or {}
    return Principal(
        user_id=uuid.UUID(claims["user_id"]) if claims.get("user_id") else None,
        email=str(claims.get("email", "")),
        role=str(claims.get("role", "viewer")),
        scopes=frozenset(token.scopes),
        api_key_id=uuid.UUID(claims["api_key_id"]) if claims.get("api_key_id") else None,
        via="mcp",
    )


def require_scope(scope: str) -> Principal:
    """El principal actual, si tiene ``scope``; si no, un error de tool legible."""
    principal = current_principal()
    if not principal.can(scope):
        raise ToolError(f"La API key no tiene el scope '{scope}'")
    return principal
