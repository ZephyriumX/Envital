"""Tiny per-process TTL cache for expensive, read-mostly aggregate endpoints (heatmap, user list, analysis).

Results of these endpoints only change after ``/analyze`` or ``/demo/seed``, so a short TTL removes most
repeated database work under load. Each worker has its own copy; ``clear()`` is called after analyses.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, Hashable, Tuple

from backend.settings import settings

_store: Dict[Hashable, Tuple[float, Any]] = {}
_locks: Dict[Hashable, asyncio.Lock] = {}
MAX_ENTRIES = 512


async def cached(key: Hashable, producer: Callable[[], Awaitable[Any]], ttl: float | None = None) -> Any:
    ttl = settings.cache_ttl_seconds if ttl is None else ttl
    if ttl <= 0:
        return await producer()
    hit = _store.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:                              # single-flight: one request recomputes, the rest wait
        hit = _store.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        value = await producer()
        if len(_store) >= MAX_ENTRIES:
            _store.clear()
        _store[key] = (time.monotonic() + ttl, value)
        return value


def clear() -> None:
    _store.clear()
