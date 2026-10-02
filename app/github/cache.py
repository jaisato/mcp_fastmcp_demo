"""Caché de respuestas condicionales (ETag) de GitHub.

Una respuesta 304 Not Modified no consume cuota de rate limit, así que guardar
el ETag y el cuerpo permite repetir informes casi gratis.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

from redis.asyncio import Redis


class ETagCache(Protocol):
    async def get(self, key: str) -> tuple[str, Any] | None: ...

    async def set(self, key: str, etag: str, body: Any) -> None: ...


class MemoryETagCache:
    def __init__(self, ttl_seconds: int = 3600, max_items: int = 2048) -> None:
        self._ttl = ttl_seconds
        self._max = max_items
        self._data: dict[str, tuple[float, str, Any]] = {}

    async def get(self, key: str) -> tuple[str, Any] | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires, etag, body = item
        if expires < time.monotonic():
            self._data.pop(key, None)
            return None
        return etag, body

    async def set(self, key: str, etag: str, body: Any) -> None:
        if key not in self._data and len(self._data) >= self._max:
            self._data.pop(next(iter(self._data)))
        self._data[key] = (time.monotonic() + self._ttl, etag, body)


class RedisETagCache:
    def __init__(self, redis: Redis, ttl_seconds: int, prefix: str = "gh:etag:") -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._prefix = prefix

    async def get(self, key: str) -> tuple[str, Any] | None:
        raw = await self._redis.get(self._prefix + key)
        if raw is None:
            return None
        data = json.loads(raw)
        return data["etag"], data["body"]

    async def set(self, key: str, etag: str, body: Any) -> None:
        await self._redis.set(self._prefix + key, json.dumps({"etag": etag, "body": body}), ex=self._ttl)
