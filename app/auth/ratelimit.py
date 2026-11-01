"""Rate limiting por identidad (ventana fija por minuto) en Redis o memoria."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after: int


class RateLimiter(Protocol):
    async def hit(self, identity: str) -> RateLimitResult: ...


class MemoryRateLimiter:
    def __init__(self, per_minute: int) -> None:
        self._limit = per_minute
        self._windows: dict[str, tuple[int, int]] = {}
        self._swept_window = int(time.time() // 60)

    async def hit(self, identity: str) -> RateLimitResult:
        window = int(time.time() // 60)
        if window != self._swept_window:
            # Sin Redis, el limitador del login usa una identidad por IP de
            # cliente: las entradas de ventanas ya cerradas no caducaban nunca y
            # el diccionario crecía con cada IP vista (fuga de memoria
            # explotable rotando IPs). Se purgan una vez por ventana, O(n) por
            # minuto como mucho; Redis ya lo hace con el EXPIRE de cada clave.
            self._windows = {k: v for k, v in self._windows.items() if v[0] == window}
            self._swept_window = window
        current_window, count = self._windows.get(identity, (window, 0))
        if current_window != window:
            count = 0
        count += 1
        self._windows[identity] = (window, count)
        retry = 60 - int(time.time() % 60)
        return RateLimitResult(count <= self._limit, max(self._limit - count, 0), retry)


class RedisRateLimiter:
    def __init__(self, redis: Redis, per_minute: int) -> None:
        self._redis = redis
        self._limit = per_minute

    async def hit(self, identity: str) -> RateLimitResult:
        window = int(time.time() // 60)
        key = f"rl:{identity}:{window}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, 61)
            count, _ = await pipe.execute()
        retry = 60 - int(time.time() % 60)
        return RateLimitResult(int(count) <= self._limit, max(self._limit - int(count), 0), retry)
