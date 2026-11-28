"""valkey-glide backend adapters.

GLIDE ships two official bindings with disjoint import modules, installable
side by side (both built on one Rust core):

- ``glide``      (package ``valkey-glide``)     — the async client,
- ``glide_sync`` (package ``valkey-glide-sync``) — the sync client.

The adapter uses **both**: the sync backend wraps ``glide_sync`` clients and
the async backend wraps ``glide`` clients — no asyncio bridging involved.

Unlike the redis-py / valkey-py passthroughs, GLIDE's shapes differ from the
contract in three places, reconciled here:

- script invocation is ``client.invoke_script(Script(code), keys=..., args=...)``
  instead of ``register_script()`` returning a callable — the adapter wraps
  both into a ``ScriptProto``-shaped callable;
- ``delete`` / ``unlink`` take a single list, not variadic keys;
- ``scan`` returns ``[cursor, keys]`` (raw reply array) and the cluster client
  uses a stateful ``ClusterScanCursor`` object instead of an integer.

The adapter maps the glide family error bases (``glide.GlideError`` /
``glide_sync.GlideError``) into :data:`redis_func_cache.adapters.BACKEND_ERRORS`
via :func:`redis_func_cache.adapters._installed_error_types`.

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import glide
import glide_sync

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Iterator

    from ..typing import (
        AsyncBackendProto,
        KeyNameT,
        ScriptTextT,
        SyncBackendProto,
    )

__all__ = ("AsyncGlideBackend", "AsyncGlideScript", "GlideBackend", "GlideScript")


class GlideScript:
    """Sync script callable: ``glide_sync.Script`` + ``client.invoke_script``."""

    __slots__ = ("_client", "_script")

    def __init__(self, client: Any, code: ScriptTextT) -> None:
        self._client = client
        self._script = glide_sync.Script(code)

    def __call__(self, *, keys: Any, args: Any) -> Any:
        return self._client.invoke_script(self._script, keys=list(keys), args=list(args))


class AsyncGlideScript:
    """Async counterpart of :class:`GlideScript` over the ``glide`` binding."""

    __slots__ = ("_client", "_script")

    def __init__(self, client: Any, code: ScriptTextT) -> None:
        self._client = client
        self._script = glide.Script(code)

    async def __call__(self, *, keys: Any, args: Any) -> Any:
        return await self._client.invoke_script(self._script, keys=list(keys), args=list(args))


class GlideBackend:
    """Synchronous backend over ``glide_sync.GlideClient`` / ``GlideClusterClient``."""

    __slots__ = ("__weakref__", "_client")

    is_async = False

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> GlideScript:
        return GlideScript(self._client, script)

    def scan_iter(self, *, match: str) -> Iterator[KeyNameT]:
        """Iterate key names via GLIDE's ``scan`` (raw ``[cursor, keys]`` replies)."""
        if isinstance(self._client, glide_sync.GlideClusterClient):
            cursor = glide_sync.ClusterScanCursor()
            while not cursor.is_finished():
                result = self._client.scan(cursor, match=match)
                cursor, keys = result[0], result[1]
                yield from keys
        else:
            cursor = 0
            while True:
                result = self._client.scan(cursor, match=match)
                yield from result[1]
                if result[0] in (0, b"0", "0"):
                    return
                cursor = result[0]

    def delete(self, *keys: KeyNameT) -> int:
        return self._client.delete(list(keys))

    def unlink(self, *keys: KeyNameT) -> int:
        return self._client.unlink(list(keys))

    def scard(self, key: KeyNameT) -> int:
        return self._client.scard(key)

    def zcard(self, key: KeyNameT) -> int:
        return self._client.zcard(key)


class AsyncGlideBackend:
    """Asynchronous backend over ``glide.GlideClient`` / ``GlideClusterClient``."""

    __slots__ = ("__weakref__", "_client")

    is_async = True

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> AsyncGlideScript:
        return AsyncGlideScript(self._client, script)

    async def scan_iter(self, *, match: str) -> AsyncIterator[KeyNameT]:
        """Async-generator counterpart of :meth:`GlideBackend.scan_iter`."""
        if isinstance(self._client, glide.GlideClusterClient):
            cursor = glide.ClusterScanCursor()
            while not cursor.is_finished():
                result = await self._client.scan(cursor, match=match)
                cursor, keys = result[0], result[1]
                for key in keys:
                    yield key
        else:
            cursor = 0
            while True:
                result = await self._client.scan(cursor, match=match)
                for key in result[1]:
                    yield key
                if result[0] in (0, b"0", "0"):
                    return
                cursor = result[0]

    async def delete(self, *keys: KeyNameT) -> int:
        return await self._client.delete(list(keys))

    async def unlink(self, *keys: KeyNameT) -> int:
        return await self._client.unlink(list(keys))

    async def scard(self, key: KeyNameT) -> int:
        return await self._client.scard(key)

    async def zcard(self, key: KeyNameT) -> int:
        return await self._client.zcard(key)


def matches(client: Any) -> bool:
    """Return ``True`` if the client belongs to the valkey-glide family."""
    return isinstance(
        client,
        (
            glide.GlideClient,
            glide.GlideClusterClient,
            glide_sync.GlideClient,
            glide_sync.GlideClusterClient,
        ),
    )


def create_backend(client: Any) -> SyncBackendProto | AsyncBackendProto:
    """Build the nature-matching backend for a valkey-glide client."""
    if isinstance(client, (glide.GlideClient, glide.GlideClusterClient)):
        return AsyncGlideBackend(client)
    return GlideBackend(client)
