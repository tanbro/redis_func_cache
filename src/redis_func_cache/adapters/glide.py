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
  both into a callable with the ``keys=/``args=`` call shape;
- ``delete`` / ``unlink`` take a single list, not variadic keys;
- ``scan`` returns ``[cursor, keys]`` (raw reply array) and the cluster client
  uses a stateful ``ClusterScanCursor`` object instead of an integer.

The adapter maps the glide family error bases (``glide.GlideError`` /
``glide_sync.GlideError``) into :data:`redis_func_cache.adapters.BACKEND_ERRORS`
via :func:`redis_func_cache.adapters._installed_error_types`.

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

import glide  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
import glide_sync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Iterator

    from ..typing import (
        AsyncBackendT,
        EncodableT,
        KeyNameT,
        ScriptTextT,
        SyncBackendT,
    )

__all__ = ("AsyncGlideBackend", "AsyncGlideScript", "GlideBackend", "GlideScript")


def _encode_script_args(args: Any) -> list[EncodableT]:
    """Encode script ARGV entries the way redis-py's encoder does.

    GLIDE's script invocation accepts only ``str`` / bytes-like arguments,
    while the ARGV contract carries ints (``maxsize``, ``ttl``, the update
    flag, the vacuum cursor); redis-py encodes those with ``repr``. Bools and
    other types are rejected, mirroring ``redis.connection.Encoder.encode``.
    """
    encoded: list[EncodableT] = []
    for arg in args:
        if isinstance(arg, (str, bytes, bytearray, memoryview)):
            encoded.append(arg)
        elif isinstance(arg, (int, float)) and not isinstance(arg, bool):
            encoded.append(repr(arg).encode())
        else:
            raise TypeError(f"Unsupported script argument type: {type(arg).__name__}")
    return encoded


class GlideScript:
    """Sync script callable: ``glide_sync.Script`` + ``client.invoke_script``."""

    __slots__ = ("_client", "_script")

    def __init__(self, client: Any, code: ScriptTextT) -> None:
        self._client = client
        self._script = glide_sync.Script(code)

    def __call__(self, *, keys: Any, args: Any) -> Any:
        return self._client.invoke_script(self._script, keys=list(keys), args=_encode_script_args(args))


class AsyncGlideScript:
    """Async counterpart of :class:`GlideScript` over the ``glide`` binding."""

    __slots__ = ("_client", "_script")

    def __init__(self, client: Any, code: ScriptTextT) -> None:
        self._client = client
        self._script = glide.Script(code)

    async def __call__(self, *, keys: Any, args: Any) -> Any:
        return await self._client.invoke_script(self._script, keys=list(keys), args=_encode_script_args(args))


class GlideBackend:
    """Synchronous backend over ``glide_sync.GlideClient`` / ``GlideClusterClient``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[False] = False

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> GlideScript:
        return GlideScript(self._client, script)

    def scan_iter(self, *, match: str) -> Iterator[KeyNameT]:
        """Iterate key names via GLIDE's ``scan`` (raw ``[cursor, keys]`` replies)."""
        if isinstance(self._client, glide_sync.GlideClusterClient) or getattr(self._client, "is_cluster", False):
            cursor = glide_sync.ClusterScanCursor()
            while not cursor.is_finished():
                # The reply is [next_cursor, keys]; GLIDE annotates the raw
                # reply array as List[Union[ClusterScanCursor, List[bytes]]],
                # so the positions are narrowed with casts to its own types.
                reply = self._client.scan(cursor, match=match)
                cursor = cast(glide_sync.ClusterScanCursor, reply[0])
                keys = cast("list[bytes]", reply[1])
                yield from keys
        else:
            # GLIDE's argument encoder only accepts str/bytes-like, so the SCAN
            # cursor travels as bytes; RESP answers an integer cursor, which the
            # loose reply annotation does not express.
            scan_cursor: bytes = b"0"
            while True:
                reply = self._client.scan(scan_cursor, match=match)
                yield from cast("list[bytes]", reply[1])
                if reply[0] in (0, b"0", "0") or getattr(reply[0], "is_finished", lambda: False)():
                    return
                scan_cursor = cast("bytes", reply[0])

    def delete(self, *keys: KeyNameT) -> int:
        return self._client.delete(list(keys))

    def unlink(self, *keys: KeyNameT) -> int:
        return self._client.unlink(list(keys))

    def scard(self, key: KeyNameT) -> int:
        return self._client.scard(key)

    def zcard(self, key: KeyNameT) -> int:
        return self._client.zcard(key)


class AsyncGlideBackend:
    """Asynchronous backend over ``glide.GlideClient`` / ``GlideClusterClient``.

    .. admonition:: Loop affinity is the caller's contract

        A glide async client resolves every command result on the event loop
        it was created on, so create it on — and use it from — one loop. The
        backend itself is loop-agnostic: it only awaits the client's own
        coroutines.
    """

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[True] = True

    def __init__(self, client: Any) -> None:
        self._client = client

    def register_script(self, script: ScriptTextT) -> AsyncGlideScript:
        return AsyncGlideScript(self._client, script)

    async def scan_iter(self, *, match: str) -> AsyncIterator[KeyNameT]:
        """Async-generator counterpart of :meth:`GlideBackend.scan_iter`."""
        if isinstance(self._client, glide.GlideClusterClient) or getattr(self._client, "is_cluster", False):
            cursor = glide.ClusterScanCursor()
            while not cursor.is_finished():
                # See the sync scan_iter: the reply is [next_cursor, keys].
                reply = await self._client.scan(cursor, match=match)
                cursor = cast(glide.ClusterScanCursor, reply[0])
                keys = cast("list[bytes]", reply[1])
                for key in keys:
                    yield key
        else:
            # See the sync scan_iter: the SCAN cursor travels as bytes.
            scan_cursor: bytes = b"0"
            while True:
                reply = await self._client.scan(scan_cursor, match=match)
                for key in cast("list[bytes]", reply[1]):
                    yield key
                if reply[0] in (0, b"0", "0") or getattr(reply[0], "is_finished", lambda: False)():
                    return
                scan_cursor = cast("bytes", reply[0])

    async def delete(self, *keys: KeyNameT) -> int:
        return await self._client.delete(list(keys))

    async def unlink(self, *keys: KeyNameT) -> int:
        return await self._client.unlink(list(keys))

    async def scard(self, key: KeyNameT) -> int:
        return await self._client.scard(key)

    async def zcard(self, key: KeyNameT) -> int:
        return await self._client.zcard(key)


def matches(client: Any) -> bool:
    """Return ``True`` if the client belongs to the valkey-glide family.

    Matches glide classes by identity, plus a capability fallback
    (``invoke_script`` is glide-only) so wrapper views around glide clients —
    e.g. the test harness's redis-py-shaped compat view — resolve as glide.
    """
    return isinstance(
        client,
        (
            glide.GlideClient,
            glide.GlideClusterClient,
            glide_sync.GlideClient,
            glide_sync.GlideClusterClient,
        ),
    ) or hasattr(type(client), "invoke_script")


def create_backend(client: Any) -> SyncBackendT | AsyncBackendT:
    """Build the nature-matching backend for a valkey-glide client."""
    if isinstance(client, (glide.GlideClient, glide.GlideClusterClient)):
        return AsyncGlideBackend(client)
    if isinstance(client, (glide_sync.GlideClient, glide_sync.GlideClusterClient)):
        return GlideBackend(client)
    if getattr(client, "is_async", False):
        return AsyncGlideBackend(client)
    return GlideBackend(client)
