from __future__ import annotations
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from app.client.mcp_stdio_client import call_tool_sync
import json, os

app=FastAPI(title='MCP Demo Gateway', version='1.0.0')

class RepoReq(BaseModel):
    owner: str='modelcontextprotocol'
    repo: str='python-sdk'

class SearchReq(BaseModel):
    query: str='model context protocol'
    limit: int=5

class ConvertReq(BaseModel):
    text: str=Field(default='# Hola MCP\n\nDocumento de prueba.')
    source_format: str='markdown'
    output_format: str='pdf'

@app.get('/health')
def health(): return {'status':'ok'}

@app.post('/github/repo-summary')
def repo_summary(req: RepoReq):
    return call_tool_sync('github', 'repo_summary', req.model_dump())

@app.post('/github/search')
def search(req: SearchReq):
    return call_tool_sync('github', 'search_repositories', req.model_dump())

@app.post('/documents/convert')
def convert(req: ConvertReq):
    res = call_tool_sync('document', 'convert_document_tool', req.model_dump())
    try:
        payload=json.loads(res['content'][0])
    except Exception:
        raise HTTPException(status_code=500, detail=res)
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
