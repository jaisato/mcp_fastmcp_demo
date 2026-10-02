from __future__ import annotations

import asyncio
import hmac

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import get_ctx
from app.context import AppContext

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request) -> dict[str, str]:
    """Liveness: el proceso responde."""
    return {"status": "ok", "version": request.app.version}


@router.get("/ready")
async def ready(ctx: AppContext = Depends(get_ctx)) -> JSONResponse:
    """Readiness: dependencias (Postgres, Redis, object storage) accesibles."""
    checks: dict[str, str] = {}

    async def check(name: str, coro: object) -> None:
        try:
            await asyncio.wait_for(coro, timeout=3)  # type: ignore[arg-type]
            checks[name] = "ok"
        except Exception as exc:
            checks[name] = f"error: {type(exc).__name__}"

    async def db() -> None:
        async with ctx.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    await check("database", db())
    if ctx.redis is not None:
        await check("redis", ctx.redis.ping())
    await check("storage", ctx.storage.healthcheck())
    healthy = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ok" if healthy else "degraded", "checks": checks}, status_code=200 if healthy else 503
    )


def metrics_guard(request: Request) -> bool:
    ctx: AppContext = request.app.state.ctx
    token = ctx.settings.metrics_token.get_secret_value() if ctx.settings.metrics_token else None
    if not token:
        return True
    provided = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    return hmac.compare_digest(provided, token)
