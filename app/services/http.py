"""Process-wide HTTP client pool for source/enrichment calls.

Keeping one client avoids rebuilding connection pools for every lead. Callers
may still pass an explicit client (tests and staged adapters), in which case
this module never closes it.
"""
from __future__ import annotations

import asyncio
import threading

import httpx

from app.config import settings

_client: httpx.AsyncClient | None = None
_client_lock = threading.Lock()


def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        with _client_lock:
            if _client is None or _client.is_closed:
                _client = httpx.AsyncClient(
                    timeout=settings.HTTP_TIMEOUT,
                    limits=httpx.Limits(
                        max_connections=max(20, settings.SOURCE_CONCURRENCY * 4),
                        max_keepalive_connections=max(10, settings.SOURCE_CONCURRENCY * 2),
                    ),
                    follow_redirects=True,
                )
    return _client


async def close_http_client() -> None:
    global _client
    with _client_lock:
        client, _client = _client, None
    if client is not None and not client.is_closed:
        await client.aclose()


async def gather_limited(items, handler, *, limit: int, return_exceptions: bool = True) -> list:
    """Bound fan-out while preserving input order in the result list."""
    semaphore = asyncio.Semaphore(max(1, int(limit or 1)))

    async def run(item):
        async with semaphore:
            return await handler(item)

    return await asyncio.gather(
        *(run(item) for item in items), return_exceptions=return_exceptions
    )
