"""valkey-py adapters: passthrough over ``valkey.Valkey`` / ``ValkeyCluster``.

valkey-py is redis-py's fork and currently speaks the same call shapes, but
the library does **not** rely on that: it wraps valkey-py clients in their
own adapter classes, so any future API drift is absorbed here — verified by
the test suite running fully against valkey-py (see ``FUNC_CACHE_TEST_BACKEND``
in ``tests/_catches.py``).

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

import valkey.asyncio.client
import valkey.asyncio.cluster
import valkey.client
import valkey.cluster

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Awaitable, Iterator

    from valkey import Valkey as ValkeySync
    from valkey.asyncio.client import Valkey as ValkeyAsync
    from valkey.asyncio.cluster import ValkeyCluster as ValkeyClusterAsync
    from valkey.cluster import ValkeyCluster as ValkeyClusterSync

    from ..typing import (
        AsyncAdapter,
        AsyncCacheScript,
        KeyName,
        ScriptText,
        SyncAdapter,
        SyncCacheScript,
    )

__all__ = ("AsyncValkeyAdapter", "ValkeyAdapter")


class ValkeyAdapter:
    """Synchronous adapter over ``valkey.Valkey`` and ``valkey.cluster.ValkeyCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[False] = False

    def __init__(self, client: ValkeySync | ValkeyClusterSync) -> None:
        self._client = client

    def register_script(self, script: ScriptText) -> SyncCacheScript:
        # valkey-py annotates ``register_script`` with ``self: "Valkey"``, so
        # calling it on the cluster client fails the union statically although
        # the cluster method is otherwise identical (upstream stub gap); the
        # cast selects the standalone shape for both.
        return cast("ValkeySync", self._client).register_script(script)

    def scan_iter(self, *, match: str) -> Iterator[KeyName]:
        return self._client.scan_iter(match=match)

    def delete(self, *keys: KeyName) -> int:
        # valkey-py annotates its sync commands with the async-mixin union
        # (``Awaitable[Any] | Any``); on a sync client the reply is a plain int.
        return cast("int", self._client.delete(*keys))

    def unlink(self, *keys: KeyName) -> int:
        # See ``delete`` for the return-type stub gap.
        return cast("int", self._client.unlink(*keys))

    def scard(self, key: KeyName) -> int:
        # ``scard`` is annotated ``name: str``-only upstream (bytes keys work at
        # runtime); see ``delete`` for the return-type stub gap.
        return cast("int", self._client.scard(cast("str", key)))

    def zcard(self, key: KeyName) -> int:
        # See ``delete`` for the return-type stub gap.
        return cast("int", self._client.zcard(key))


class AsyncValkeyAdapter:
    """Asynchronous adapter over ``valkey.asyncio.Valkey`` / ``ValkeyCluster``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[True] = True

    def __init__(self, client: ValkeyAsync | ValkeyClusterAsync) -> None:
        self._client = client

    def register_script(self, script: ScriptText) -> AsyncCacheScript:
        # See the sync ``register_script`` for the ``self: "Valkey"`` stub gap.
        return cast("ValkeyAsync", self._client).register_script(script)

    def scan_iter(self, *, match: str) -> AsyncIterator[KeyName]:
        # Delegated as-is: valkey-py's async ``scan_iter`` is an async generator,
        # consumed directly by ``async for`` — not a coroutine.
        return self._client.scan_iter(match=match)

    async def delete(self, *keys: KeyName) -> int:
        return await self._client.delete(*keys)

    async def unlink(self, *keys: KeyName) -> int:
        return await self._client.unlink(*keys)

    async def scard(self, key: KeyName) -> int:
        # See the sync ``scard`` for the stub gaps; the async annotation also
        # keeps the ``Awaitable[int] | int`` union on an async client.
        return await cast("Awaitable[int]", self._client.scard(cast("str", key)))

    async def zcard(self, key: KeyName) -> int:
        return await self._client.zcard(key)


def matches(client: object) -> bool:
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


def create_adapter(
    client: ValkeySync | ValkeyClusterSync | ValkeyAsync | ValkeyClusterAsync,
) -> SyncAdapter | AsyncAdapter:
    """Build the nature-matching adapter for a valkey-py client."""
    if isinstance(client, (valkey.asyncio.client.Valkey, valkey.asyncio.cluster.ValkeyCluster)):
        return AsyncValkeyAdapter(client)
    return ValkeyAdapter(client)
