"""Endpoints de la demo original (deprecados; se mantienen por compatibilidad).

Antes cada petición arrancaba un subproceso Python con el servidor MCP por
stdio. Ahora se usa el cliente MCP en memoria de FastMCP contra los mismos
servidores: se conserva el contrato ``{is_error, content}`` sin coste de proceso.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from fastmcp import Client, FastMCP
from pydantic import BaseModel, Field

from app.api.deps import bearer_scheme, get_ctx, get_principal
from app.auth.security import Principal
from app.context import AppContext
from app.mcp_servers.document_server import mcp as document_mcp
from app.mcp_servers.github_server import mcp as github_mcp

router = APIRouter(tags=["legacy"])


class RepoReq(BaseModel):
    owner: str = "modelcontextprotocol"
    repo: str = "python-sdk"


class SearchReq(BaseModel):
    query: str = Field(default="model context protocol", min_length=1, max_length=256)
    limit: int = Field(default=5, ge=1, le=20)


class ConvertReq(BaseModel):
    text: str = Field(default="# Hola MCP\n\nDocumento de prueba.")
    source_format: str = "markdown"
    output_format: str = "pdf"


def legacy_guard(scope: str) -> Callable[..., Awaitable[Principal | None]]:
    async def dependency(
        request: Request,
        ctx: AppContext = Depends(get_ctx),
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> Principal | None:
        if ctx.settings.legacy_public:
            return None
        principal = await get_principal(request, ctx, credentials)
        if not principal.can(scope):
            raise HTTPException(403, f"Se requiere el scope: {scope}")
        return principal

    return dependency


_STATUS_BY_PREFIX = (
    ("owner no valido", 422),
    ("repo no valido", 422),
    ("ref no valida", 422),
    ("No encontrado en GitHub", 404),
    ("Rate limit", 503),
    ("La entrada supera", 413),
    ("La conversión superó el tiempo máximo", 422),
    ("Todos los conversores están ocupados", 503),
    ("output_format", 422),
)


def _status_for(message: str) -> int:
    if "validation error" in message.lower():
        return 422
    for prefix, code in _STATUS_BY_PREFIX:
        if message.startswith(prefix):
            return code
    return 502


async def call_tool(server: FastMCP[Any], tool: str, args: dict[str, Any]) -> dict[str, Any]:
    async with Client(server) as client:
        result = await client.call_tool(tool, args, raise_on_error=False)
    contents = [getattr(c, "text", str(c)) for c in result.content]
    envelope = {"is_error": bool(result.is_error), "content": contents}
    if result.is_error:
        message = contents[0] if contents else "Error en la herramienta MCP"
        raise HTTPException(_status_for(message), detail=envelope)
    return envelope


@router.post("/github/repo-summary", deprecated=True)
async def repo_summary(req: RepoReq, _: Principal | None = Depends(legacy_guard("read"))) -> dict[str, Any]:
    return await call_tool(github_mcp, "repo_summary", req.model_dump())


@router.post("/github/search", deprecated=True)
async def search(req: SearchReq, _: Principal | None = Depends(legacy_guard("read"))) -> dict[str, Any]:
    return await call_tool(github_mcp, "search_repositories", req.model_dump())


@router.post("/documents/convert", deprecated=True)
async def convert(req: ConvertReq, _: Principal | None = Depends(legacy_guard("write"))) -> dict[str, Any]:
    envelope = await call_tool(document_mcp, "convert_document_tool", req.model_dump())
    try:
        payload: dict[str, Any] = json.loads(envelope["content"][0])
    except (json.JSONDecodeError, IndexError, KeyError) as exc:
        raise HTTPException(status_code=500, detail=envelope) from exc
    return payload


_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


@router.get("/download/{filename}", deprecated=True)
def download(
    filename: str,
    request: Request,
    _: Principal | None = Depends(legacy_guard("read")),
) -> FileResponse:
    if not _SAFE_FILENAME_RE.fullmatch(filename) or ".." in filename:
        raise HTTPException(status_code=404, detail="File not found")
    output_dir = os.path.realpath(request.app.state.ctx.settings.legacy_output_dir)
    # La contención se comprueba sobre la ruta normalizada y resuelta: no depende de que el
    # convertidor de rutas de Starlette impida '/' o '%2F' en {filename}.
    path = os.path.normpath(os.path.realpath(os.path.join(output_dir, filename)))
    if not path.startswith(output_dir + os.sep):
        raise HTTPException(status_code=404, detail="File not found")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, filename=os.path.basename(path), headers={"X-Content-Type-Options": "nosniff"})
