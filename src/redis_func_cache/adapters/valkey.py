"""valkey-py backend adapters: passthrough over ``valkey.Valkey`` / ``ValkeyCluster``.

valkey-py is redis-py's fork and currently speaks the same call shapes, but
the library does **not** rely on that: it wraps valkey-py clients in their
own backend classes, so any future API drift is absorbed here — verified by
the test suite running fully against valkey-py (see ``FUNC_CACHE_TEST_BACKEND``
in ``tests/_catches.py``).

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import valkey.asyncio.client
import valkey.asyncio.cluster
import valkey.client
import valkey.cluster

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Iterator

    from ..typing import (
        AsyncBackendT,
        AsyncCacheScriptT,
        KeyNameT,
        ScriptTextT,
        SyncBackendT,
        SyncCacheScriptT,
    )

__all__ = ("AsyncValkeyBackend", "ValkeyBackend")


class ValkeyBackend:
    """Synchronous backend over ``valkey.Valkey`` and ``valkey.cluster.ValkeyCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[False] = False

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> SyncCacheScriptT:
        return self._client.register_script(script)

    def scan_iter(self, *, match: str) -> Iterator[KeyNameT]:
        return self._client.scan_iter(match=match)

    def delete(self, *keys: KeyNameT) -> int:
        return self._client.delete(*keys)

    def unlink(self, *keys: KeyNameT) -> int:
        return self._client.unlink(*keys)

    def scard(self, key: KeyNameT) -> int:
        return self._client.scard(key)

    def zcard(self, key: KeyNameT) -> int:
        return self._client.zcard(key)


class AsyncValkeyBackend:
    """Asynchronous backend over ``valkey.asyncio.Valkey`` / ``ValkeyCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[True] = True

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> AsyncCacheScriptT:
        return self._client.register_script(script)

    def scan_iter(self, *, match: str) -> AsyncIterator[KeyNameT]:
        # Delegated as-is: valkey-py's async ``scan_iter`` is an async generator,
        # consumed directly by ``async for`` — not a coroutine.
        return self._client.scan_iter(match=match)

    async def delete(self, *keys: KeyNameT) -> int:
        return await self._client.delete(*keys)

    async def unlink(self, *keys: KeyNameT) -> int:
        return await self._client.unlink(*keys)

    async def scard(self, key: KeyNameT) -> int:
        return await self._client.scard(key)

    async def zcard(self, key: KeyNameT) -> int:
        return await self._client.zcard(key)


def matches(client: Any) -> bool:
    """Return ``True`` if the client belongs to the valkey-py family."""
    return isinstance(
        client,
        (
            valkey.client.Valkey,
            valkey.cluster.ValkeyCluster,
            valkey.asyncio.client.Valkey,
            valkey.asyncio.cluster.ValkeyCluster,
        ),
    )


def create_backend(client: Any) -> SyncBackendT | AsyncBackendT:
    """Build the nature-matching backend for a valkey-py client."""
    if isinstance(client, (valkey.asyncio.client.Valkey, valkey.asyncio.cluster.ValkeyCluster)):
        return AsyncValkeyBackend(client)
    return ValkeyBackend(client)
