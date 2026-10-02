"""API de GitHub simulada (datos de ``tests.support.FakeGitHub``) + receptor de webhooks para e2e.

``uvicorn tests.e2e.github_stub:app --port 8081``
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import FastAPI, Request, Response

from tests.support import FakeGitHub

app = FastAPI(title="GitHub stub (e2e)")
fake = FakeGitHub(base="http://github-stub:8081")
received: list[dict[str, Any]] = []


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhook-sink")
async def webhook_sink(request: Request) -> Response:
    received.append(
        {
            "headers": {k: v for k, v in request.headers.items() if k.startswith("x-repopulse")},
            "body": await request.json(),
        }
    )
    return Response(status_code=204)


@app.get("/webhook-sink")
async def webhook_list() -> list[dict[str, Any]]:
    return received


@app.api_route("/{path:path}", methods=["GET", "POST"])
async def github(path: str, request: Request) -> Response:
    proxied = httpx.Request(
        request.method,
        f"https://api.github.test/{path}",
        params=request.query_params.multi_items(),
        headers=dict(request.headers),
        content=await request.body(),
    )
    resp = fake.handler(proxied)
    return Response(content=resp.content, status_code=resp.status_code, headers=dict(resp.headers))
