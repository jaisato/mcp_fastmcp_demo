"""Contenedor de dependencias del proceso (API, worker, scheduler o MCP stdio)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.auth.ratelimit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.auth.security import SecretBox
from app.config import Settings
from app.db.session import create_engine, create_sessionmaker
from app.github.cache import ETagCache, MemoryETagCache, RedisETagCache
from app.github.client import GitHubClient
from app.llm.base import LLMProvider
from app.llm.budget import KeyValueStore, MemoryStore, RedisStore, TokenBudget
from app.llm.factory import build_llm_provider
from app.storage.base import ArtifactStorage, LocalStorage, S3Storage


def _secret(value: object) -> str | None:
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if getter else value
    return str(raw) if raw else None


@dataclass
class AppContext:
    settings: Settings
    engine: AsyncEngine
    sessionmaker: async_sessionmaker[AsyncSession]
    redis: Redis | None
    storage: ArtifactStorage
    github: GitHubClient
    llm: LLMProvider | None
    kv: KeyValueStore
    budget: TokenBudget
    rate_limiter: RateLimiter
    secret_box: SecretBox
    etag_cache: ETagCache
    enqueue: Callable[[uuid.UUID], Awaitable[None]] | None = None
    extras: dict[str, object] = field(default_factory=dict)

    async def aclose(self) -> None:
        await self.github.aclose()
        if self.redis is not None:
            await self.redis.aclose()
        await self.engine.dispose()


def build_storage(settings: Settings) -> ArtifactStorage:
    if settings.storage_backend == "local":
        return LocalStorage(f"{settings.data_dir.rstrip('/')}/artifacts")
    return S3Storage(
        bucket=settings.s3_bucket,
        endpoint_url=settings.s3_endpoint_url,
        public_endpoint_url=settings.s3_public_endpoint_url,
        region=settings.s3_region,
        access_key_id=_secret(settings.s3_access_key_id),
        secret_access_key=_secret(settings.s3_secret_access_key),
        create_bucket=settings.s3_create_bucket,
    )


def build_context(
    settings: Settings,
    *,
    storage: ArtifactStorage | None = None,
    llm: LLMProvider | None = None,
    github: GitHubClient | None = None,
    use_llm_from_settings: bool = True,
) -> AppContext:
    engine = create_engine(settings.database_url, echo=settings.database_echo)
    redis = Redis.from_url(settings.redis_url) if settings.redis_url else None
    etag_cache: ETagCache = (
        RedisETagCache(redis, settings.github_cache_ttl_seconds)
        if redis
        else MemoryETagCache(settings.github_cache_ttl_seconds)
    )
    kv: KeyValueStore = RedisStore(redis) if redis else MemoryStore()
    limiter: RateLimiter = (
        RedisRateLimiter(redis, settings.rate_limit_per_minute)
        if redis
        else MemoryRateLimiter(settings.rate_limit_per_minute)
    )
    gh = github or GitHubClient(
        base_url=settings.github_api_url,
        token=_secret(settings.github_token),
        timeout=settings.github_timeout_seconds,
        max_retries=settings.github_max_retries,
        cache=etag_cache,
    )
    return AppContext(
        settings=settings,
        engine=engine,
        sessionmaker=create_sessionmaker(engine),
        redis=redis,
        storage=storage or build_storage(settings),
        github=gh,
        llm=llm if llm is not None or not use_llm_from_settings else build_llm_provider(settings),
        kv=kv,
        budget=TokenBudget(kv, settings.llm_daily_token_budget),
        rate_limiter=limiter,
        secret_box=SecretBox(settings.fernet_key_bytes()),
        etag_cache=etag_cache,
    )


_current: AppContext | None = None


def set_context(ctx: AppContext | None) -> None:
    global _current
    _current = ctx


def has_context() -> bool:
    return _current is not None


def get_context() -> AppContext:
    if _current is None:
        raise RuntimeError("AppContext no inicializado")
    return _current
