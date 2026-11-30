"""Small in-process TTL cache keyed by normalized domain/identity."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from app.config import settings

_MISSING = object()


class DomainCache:
    def __init__(self, ttl_seconds: int | None = None) -> None:
        self.ttl = max(1, int(ttl_seconds if ttl_seconds is not None else settings.DOMAIN_CACHE_TTL_SECONDS))
        self._values: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def get_or_set(self, key: str, producer: Callable[[], Awaitable[Any]]) -> Any:
        now = time.monotonic()
        cached = self._values.get(key, (_MISSING, None))
        if cached[0] is not _MISSING and cached[0] > now:
            return cached[1]

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            cached = self._values.get(key, (_MISSING, None))
            if cached[0] is not _MISSING and cached[0] > now:
                return cached[1]
            value = await producer()
            self._values[key] = (now + self.ttl, value)
            return value

    def clear(self) -> None:
        self._values.clear()
        self._locks.clear()
