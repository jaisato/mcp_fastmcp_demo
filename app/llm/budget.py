"""Presupuesto diario de tokens y caché de resúmenes (Redis o memoria)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from redis.asyncio import Redis


class KeyValueStore(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, ttl_seconds: int) -> None: ...

    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self._data.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._data[key] = value

    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        value = int(self._data.get(key, "0")) + amount
        self._data[key] = str(value)
        return value


class RedisStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def get(self, key: str) -> str | None:
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else str(raw)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        await self._redis.set(key, value, ex=ttl_seconds)

    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incrby(key, amount)
            pipe.expire(key, ttl_seconds)
            value, _ = await pipe.execute()
        return int(value)


class TokenBudget:
    def __init__(self, store: KeyValueStore, daily_limit: int) -> None:
        self._store = store
        self._limit = daily_limit

    @staticmethod
    def _key(now: datetime | None = None) -> str:
        return f"llm:tokens:{(now or datetime.now(UTC)).strftime('%Y%m%d')}"

    async def remaining(self) -> int:
        used = int(await self._store.get(self._key()) or 0)
        return max(self._limit - used, 0)

    async def consume(self, tokens: int) -> int:
        return await self._store.incr(self._key(), tokens, ttl_seconds=2 * 86400)
