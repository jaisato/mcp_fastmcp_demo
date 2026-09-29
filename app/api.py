from __future__ import annotations
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from app.client.mcp_stdio_client import call_tool_sync
import json, os

app=FastAPI(title='MCP Demo Gateway', version='1.0.0')

class RepoReq(BaseModel):
    # Mismas reglas que app.common.github_api._check: rechazar aqui evita
    # arrancar un subproceso MCP para una peticion que va a fallar igualmente.
    owner: str=Field(default='modelcontextprotocol', pattern=r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$')
    repo: str=Field(default='python-sdk', pattern=r'^[A-Za-z0-9._-]{1,100}$')

    @field_validator('repo')
    @classmethod
    def _no_dot_segment(cls, v: str) -> str:
        # '.' y '..' encajan en el patron pero _check los rechaza (reescriben la ruta).
        if v in {'.', '..'}:
            raise ValueError('repo no puede ser "." ni ".."')
        return v

class SearchReq(BaseModel):
    query: str=Field(default='model context protocol', min_length=1, max_length=256)
    limit: int=Field(default=5, ge=1, le=20)

class ConvertReq(BaseModel):
    text: str=Field(default='# Hola MCP\n\nDocumento de prueba.')
    source_format: str='markdown'
    output_format: Literal['markdown','html','docx','pdf']='pdf'


def _call(server: str, tool: str, args: dict) -> dict:
    """Invoca la herramienta y traduce un error MCP a un error HTTP.

    La herramienta senala sus fallos con isError=true en un resultado
    normal; devolver ese resultado tal cual respondia 200 a una peticion
    fallida (repo inexistente, GitHub caido, rate limit...).
    """
    res = call_tool_sync(server, tool, args)
    if res.get('is_error'):
        raise HTTPException(status_code=502, detail=' '.join(res.get('content') or []) or 'MCP tool error')
    return res

@app.get('/health')
def health(): return {'status':'ok'}

@app.post('/github/repo-summary')
def repo_summary(req: RepoReq):
    return _call('github', 'repo_summary', req.model_dump())

@app.post('/github/search')
def search(req: SearchReq):
    return _call('github', 'search_repositories', req.model_dump())

@app.post('/documents/convert')
def convert(req: ConvertReq):
    res = _call('document', 'convert_document_tool', req.model_dump())
    try:
        payload=json.loads(res['content'][0])
    except (ValueError, IndexError, KeyError):
        raise HTTPException(status_code=502, detail='Unexpected response from document MCP server')
    return payload

OUTPUT_DIR = os.path.realpath('/data/out')


@app.get('/download/{filename}')
def download(filename: str):
    # os.path.join descarta la base en cuanto el segundo argumento es absoluto,
    # y no mira los '..'. Hoy no se puede explotar porque {filename} casa con un
    # unico segmento de ruta y el servidor descodifica antes de enrutar, asi que
    # ni '/' ni '%2F' llegan aqui; pero eso lo sostiene el convertidor de la
    # ruta, no este codigo. Cambiarlo a {filename:path} bastaria para convertirlo
    # en una fuga. La contencion se comprueba donde importa: sobre la ruta ya
    # resuelta.
    path = os.path.realpath(os.path.join(OUTPUT_DIR, filename))
    if os.path.commonpath([path, OUTPUT_DIR]) != OUTPUT_DIR:
        raise HTTPException(status_code=404, detail='File not found')
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail='File not found')
    return FileResponse(path, filename=os.path.basename(path))
