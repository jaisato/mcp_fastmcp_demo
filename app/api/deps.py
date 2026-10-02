from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import Principal
from app.context import AppContext
from app.db.models import User
from app.services.users import principal_for_token, principal_for_user

bearer_scheme = HTTPBearer(auto_error=False, description="API key de RepoPulse (rp_xxxxxxxx_...)")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_ctx(request: Request) -> AppContext:
    ctx: AppContext = request.app.state.ctx
    return ctx


async def get_session(ctx: AppContext = Depends(get_ctx)) -> AsyncIterator[AsyncSession]:
    async with ctx.sessionmaker() as session:
        yield session


async def session_principal(request: Request, ctx: AppContext) -> Principal | None:
    user_id = request.session.get("user_id") if "session" in request.scope else None
    if not user_id:
        return None
    async with ctx.sessionmaker() as session:
        user = await session.get(User, uuid.UUID(user_id))
    if user is None or not user.is_active:
        request.session.clear()
        return None
    return principal_for_user(user)


async def get_principal(
    request: Request,
    ctx: AppContext = Depends(get_ctx),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Principal:
    if credentials is not None:
        async with ctx.sessionmaker() as session:
            principal = await principal_for_token(session, credentials.credentials)
        if principal is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "API key inválida, caducada o revocada",
                headers={"WWW-Authenticate": "Bearer"},
            )
        result = await ctx.rate_limiter.hit(f"key:{principal.api_key_id}")
        if not result.allowed:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Demasiadas peticiones",
                headers={"Retry-After": str(result.retry_after)},
            )
        return principal
    # La cookie de sesión del panel solo vale para lecturas (sin riesgo de CSRF).
    if request.method in SAFE_METHODS:
        principal = await session_principal(request, ctx)
        if principal is not None:
            return principal
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Se requiere una API key", headers={"WWW-Authenticate": "Bearer"}
    )


def require(*scopes: str) -> Callable[..., Awaitable[Principal]]:
    async def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.can(*scopes):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Se requiere el scope: {', '.join(scopes)}")
        return principal

    return dependency
