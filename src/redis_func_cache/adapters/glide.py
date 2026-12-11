"""valkey-glide adapters.

GLIDE ships two official bindings with disjoint import modules, installable
side by side (both built on one Rust core) and exposed as **separate extras**:

- ``glide``      (package ``valkey-glide``)      — the async client,
- ``glide_sync`` (package ``valkey-glide-sync``) — the sync client.

The adapter uses **both**: the sync adapter wraps ``glide_sync`` clients and
the async adapter wraps ``glide`` clients — no asyncio bridging involved.
Neither binding is imported at module import time: each is imported only on
paths that handle clients of its own nature, so installing just one extra
keeps the other half of the family fully usable.

Unlike the redis-py / valkey-py passthroughs, GLIDE's shapes differ from the
contract in three places, reconciled here:

- script invocation is ``client.invoke_script(Script(code), keys=..., args=...)``
  instead of ``register_script()`` returning a callable — ``run_script``
  wraps both into a single call with the ``keys=/args=`` shape (GLIDE only
  transports the text: ``invoke_script`` sends ``EVAL`` every time, so no
  per-client script memo is needed);
- ``delete`` / ``unlink`` take a single list, not variadic keys;
- ``scan`` returns ``[cursor, keys]`` (raw reply array) and the cluster client
  uses a stateful ``ClusterScanCursor`` object instead of an integer.

The adapter maps the glide family error bases (``glide.GlideError`` /
``glide_sync.GlideError``) into :data:`redis_func_cache.adapters.CLIENT_ERRORS`
via :func:`redis_func_cache.adapters._installed_client_error_types`.

.. versionadded:: 1.1
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypeAlias, cast

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import AsyncIterator, Iterable, Iterator, Sequence

    # Same disjoint-extras rule as at runtime: each binding is its own extra,
    # so either import may fail without dropping the other's names.
    try:
        from glide import GlideClient as GlideAsync
        from glide import GlideClusterClient as GlideAsyncCluster
        from glide_sync import GlideClient as GlideSync
        from glide_sync import GlideClusterClient as GlideClusterSync
    except ImportError:  # pragma: no cover - glide extras not installed
        pass

    from ..typing import AsyncAdapter, Encodable, Key, KeyName, ScriptText, SyncAdapter


__all__ = ("AsyncGlideAdapter", "GlideAdapter")

GlideEncodable: TypeAlias = str | bytes | bytearray | memoryview
"""An argument value GLIDE's ``invoke_script`` accepts — narrower than redis-py:
no ``int`` / ``float`` (they travel as ``repr``-encoded bytes, see below).
"""


def _encode_script_args(args: Iterable[Encodable]) -> list[GlideEncodable]:
    """Encode script ARGV entries the way redis-py's encoder does.

    GLIDE's script invocation accepts only ``str`` / bytes-like arguments,
    while the ARGV contract carries ints (``maxsize``, ``ttl``, the update
    flag, the vacuum cursor); redis-py encodes those with ``repr``. Bools and
    other types are rejected, mirroring ``redis.connection.Encoder.encode``.
    """
    encoded: list[GlideEncodable] = []
    for arg in args:
        if isinstance(arg, (str, bytes, bytearray, memoryview)):
            encoded.append(arg)
        elif isinstance(arg, (int, float)) and not isinstance(arg, bool):
            encoded.append(repr(arg).encode())
        else:
            raise TypeError(f"Unsupported script argument type: {type(arg).__name__}")
    return encoded


class GlideAdapter:
    """Synchronous adapter over ``glide_sync.GlideClient`` / ``GlideClusterClient``."""

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[False] = False

    def __init__(self, client: GlideSync | GlideClusterSync) -> None:
        self._client = client

    def run_script(self, script: ScriptText, *, keys: Sequence[Key], args: Sequence[Encodable]) -> Any:
        """Run one Lua script: GLIDE's ``invoke_script`` sends ``EVAL`` with the
        full text every time, so each call just re-wraps the text — there is
        no per-client script object to memoize."""
        import glide_sync

        return self._client.invoke_script(glide_sync.Script(script), keys=list(keys), args=_encode_script_args(args))

    def scan_iter(self, *, match: str) -> Iterator[KeyName]:
        """Iterate key names via GLIDE's ``scan`` (raw ``[cursor, keys]`` replies)."""
        import glide_sync

        if isinstance(self._client, glide_sync.GlideClusterClient) or getattr(self._client, "is_cluster", False):
            cursor = glide_sync.ClusterScanCursor()
            while not cursor.is_finished():
                # The reply is [next_cursor, keys]; GLIDE annotates the raw
                # reply array as List[Union[ClusterScanCursor, List[bytes]]],
                # so the positions are narrowed with casts to its own types.
                # The ``or getattr`` capability fallback defeats branch
                # narrowing, so the client is cast to the cluster class that
                # this branch handles.
                client = cast(glide_sync.GlideClusterClient, self._client)
                cluster_reply = client.scan(cursor, match=match)
                cursor = cast(glide_sync.ClusterScanCursor, cluster_reply[0])
                keys = cast("list[bytes]", cluster_reply[1])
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

    def delete(self, *keys: KeyName) -> int:
        return self._client.delete(list(keys))

    def unlink(self, *keys: KeyName) -> int:
        return self._client.unlink(list(keys))

    def scard(self, key: KeyName) -> int:
        return self._client.scard(key)

    def zcard(self, key: KeyName) -> int:
        return self._client.zcard(key)


class AsyncGlideAdapter:
    """Asynchronous adapter over ``glide.GlideClient`` / ``GlideClusterClient``.

    .. admonition:: Loop affinity is the caller's contract

        A glide async client resolves every command result on the event loop
        it was created on, so create it on — and use it from — one loop. The
        adapter itself is loop-agnostic: it only awaits the client's own
        coroutines.
    """

    __slots__ = ("__weakref__", "_client")

    is_async: Literal[True] = True

    def __init__(self, client: GlideAsync | GlideAsyncCluster) -> None:
        self._client = client

    async def run_script(self, script: ScriptText, *, keys: Sequence[Key], args: Sequence[Encodable]) -> Any:
        """Async counterpart of :meth:`GlideAdapter.run_script`; see it for the semantics."""
        import glide

        return await self._client.invoke_script(glide.Script(script), keys=list(keys), args=_encode_script_args(args))

    async def scan_iter(self, *, match: str) -> AsyncIterator[KeyName]:
        """Async-generator counterpart of :meth:`GlideAdapter.scan_iter`."""
        import glide

        if isinstance(self._client, glide.GlideClusterClient) or getattr(self._client, "is_cluster", False):
            cursor = glide.ClusterScanCursor()
            while not cursor.is_finished():
                # See the sync scan_iter: the reply is [next_cursor, keys],
                # and the capability fallback defeats branch narrowing.
                client = cast(glide.GlideClusterClient, self._client)
                cluster_reply = await client.scan(cursor, match=match)
                cursor = cast(glide.ClusterScanCursor, cluster_reply[0])
                keys = cast("list[bytes]", cluster_reply[1])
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

    async def delete(self, *keys: KeyName) -> int:
        return await self._client.delete(list(keys))

    async def unlink(self, *keys: KeyName) -> int:
        return await self._client.unlink(list(keys))

    async def scard(self, key: KeyName) -> int:
        return await self._client.scard(key)

    async def zcard(self, key: KeyName) -> int:
        return await self._client.zcard(key)


def _glide_client_types() -> tuple[type, ...]:
    """Classes of whichever GLIDE bindings are installed, for identity checks.

    Each binding is a separate extra, so either tuple may be empty; ``glide``
    contributes the async client classes, ``glide_sync`` the sync ones.
    """
    types: list[type] = []
    for module_name in ("glide", "glide_sync"):
        try:
            module = __import__(module_name)
        except ImportError:  # pragma: no cover - matching extra not installed
            continue
        types.extend(getattr(module, name) for name in ("GlideClient", "GlideClusterClient"))
    return tuple(types)


def matches(client: object) -> bool:
    """Return ``True`` if the client belongs to the valkey-glide family.

    Matches glide classes by identity, plus a capability fallback
    (``invoke_script`` is glide-only) so wrapper views around glide clients —
    e.g. the test harness's redis-py-shaped compat view — resolve as glide.
    """
    return isinstance(client, _glide_client_types()) or hasattr(type(client), "invoke_script")


def create_adapter(client: GlideAsync | GlideAsyncCluster | GlideSync | GlideClusterSync) -> SyncAdapter | AsyncAdapter:
    """Build the nature-matching adapter for a valkey-glide client."""
    try:
        import glide
    except ImportError:  # pragma: no cover - glide extra not installed
        pass
    else:
        if isinstance(client, (glide.GlideClient, glide.GlideClusterClient)):
            return AsyncGlideAdapter(client)
    try:
        import glide_sync
    except ImportError:  # pragma: no cover - glide-sync extra not installed
        pass
    else:
        if isinstance(client, (glide_sync.GlideClient, glide_sync.GlideClusterClient)):
            return GlideAdapter(client)
    # Capability fallback (see ``matches``): the client's nature — and hence
    # which half of the union reaches which adapter — is decided at runtime
    # beyond what the static union expresses, so each branch casts to the
    # adapter's own client union.
    if getattr(client, "is_async", False):
        return AsyncGlideAdapter(cast("GlideAsync | GlideAsyncCluster", client))
    return GlideAdapter(cast("GlideSync | GlideClusterSync", client))
