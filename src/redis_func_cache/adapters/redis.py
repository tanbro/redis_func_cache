"""redis-py adapters: passthrough over ``redis.Redis`` / ``RedisCluster``.

The redis-py family already speaks the adapter contract natively — every
method here is a plain delegation. The classes exist so the core can stay
client-library-free: :func:`redis_func_cache.adapters.resolve` hands it a
:class:`RedisAdapter` and it never knows redis-py was involved.

Sync and async, standalone and cluster clients all funnel through one class
per nature: the client keeps its own routing (cluster clients hash-tag route
inside each command), so the adapter adds nothing on top.

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import redis.asyncio.client
import redis.asyncio.cluster
import redis.client
import redis.cluster

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Iterator

    from redis import Redis as RedisSync
    from redis.asyncio.client import Redis as RedisAsync
    from redis.asyncio.cluster import RedisCluster as RedisClusterAsync
    from redis.cluster import RedisCluster as RedisClusterSync

    from ..typing import (
        AsyncAdapter,
        AsyncCacheScript,
        KeyName,
        ScriptText,
        SyncAdapter,
        SyncCacheScript,
    )

__all__ = ("AsyncRedisAdapter", "RedisAdapter")


class RedisAdapter:
    """Synchronous adapter over ``redis.Redis`` and ``redis.cluster.RedisCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[False] = False

    def __init__(self, client: RedisSync | RedisClusterSync) -> None:
        self._client = client

    def register_script(self, script: ScriptText) -> SyncCacheScript:
        return self._client.register_script(script)

    def scan_iter(self, *, match: str) -> Iterator[KeyName]:
        return self._client.scan_iter(match=match)

    def delete(self, *keys: KeyName) -> int:
        return self._client.delete(*keys)

    def unlink(self, *keys: KeyName) -> int:
        return self._client.unlink(*keys)

    def scard(self, key: KeyName) -> int:
        return self._client.scard(key)

    def zcard(self, key: KeyName) -> int:
        return self._client.zcard(key)


class AsyncRedisAdapter:
    """Asynchronous adapter over ``redis.asyncio.Redis`` / ``RedisCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[True] = True

    def __init__(self, client: RedisAsync | RedisClusterAsync) -> None:
        self._client = client

    def register_script(self, script: ScriptText) -> AsyncCacheScript:
        return self._client.register_script(script)

    def scan_iter(self, *, match: str) -> AsyncIterator[KeyName]:
        # Delegated as-is: redis-py's async ``scan_iter`` is an async generator,
        # consumed directly by ``async for`` — not a coroutine.
        return self._client.scan_iter(match=match)

    async def delete(self, *keys: KeyName) -> int:
        return await self._client.delete(*keys)

    async def unlink(self, *keys: KeyName) -> int:
        return await self._client.unlink(*keys)

    async def scard(self, key: KeyName) -> int:
        return await self._client.scard(key)

    async def zcard(self, key: KeyName) -> int:
        return await self._client.zcard(key)


def matches(client: object) -> bool:
    """Return ``True`` if the client belongs to the redis-py family."""
    return isinstance(
        client,
        (
            redis.client.Redis,
            redis.cluster.RedisCluster,
            redis.asyncio.client.Redis,
            redis.asyncio.cluster.RedisCluster,
        ),
    )


def create_adapter(client: RedisSync | RedisClusterSync | RedisAsync | RedisClusterAsync) -> SyncAdapter | AsyncAdapter:
    """Build the nature-matching adapter for a redis-py client."""
    if isinstance(client, (redis.asyncio.client.Redis, redis.asyncio.cluster.RedisCluster)):
        return AsyncRedisAdapter(client)
    return RedisAdapter(client)
