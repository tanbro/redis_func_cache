"""Shared type aliases, the backend contract protocols, and client capability guards.

The library never talks to a client library directly: every Redis/Valkey IO goes
through the backend contract defined here, implemented by the adapters in
:mod:`redis_func_cache.adapters`. This module therefore imports **no** client
library at runtime — the contract is expressed with structural protocols and
capability detection, so any redis-py-shaped client family can be supported by
writing an adapter, without touching the core.

.. versionchanged:: 1.1
    The concrete ``redis.*`` type unions and the isinstance-based guards are
    replaced by client-agnostic protocols and capability detection.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from inspect import iscoroutinefunction, ismodule
from types import ModuleType
from typing import Any, Literal, Protocol, TypeGuard, TypeVar

__all__ = (
    "AsyncBackendProto",
    "AsyncCacheScriptProto",
    "AsyncRedisClientProto",
    "BackendProto",
    "CacheScriptProto",
    "CallableTV",
    "EncodableT",
    "EncodedT",
    "HashObjectProto",
    "HashValueT",
    "KeyNameT",
    "KeyT",
    "RedisAsyncClientT",
    "RedisClientT",
    "RedisClientTV",
    "RedisSyncClientT",
    "ScriptTextT",
    "SerializerName",
    "SyncBackendProto",
    "SyncRedisClientProto",
    "is_async_client",
    "is_module",
    "is_redis_async_client",
    "is_redis_sync_client",
    "is_sync_client",
)

CallableTV = TypeVar("CallableTV", bound=Callable)
"""Type variable for callables, bound to :class:`collections.abc.Callable`."""

RedisClientTV = TypeVar("RedisClientTV")
"""Type variable of :class:`RedisFuncCache` for the user-supplied client.

Unbound on purpose: the cache facade never inspects the client, it only
resolves it into a backend; the type variable just records what the user
passed for :meth:`RedisFuncCache.get_redis_client` typing.
"""

# --- value aliases (client-library-free) -------------------------------------

EncodableT = bytes | bytearray | memoryview | str | int | float
"""A value the library passes to the backend: the JSON-encoded options, the
serialized result, ARGV entries. Mirrors ``redis.typing.EncodableT``."""

EncodedT = bytes | bytearray | str | memoryview
"""A value the backend returns: the serialized result read from the hash map.
Mirrors ``redis.typing.EncodedT`` plus ``str`` (clients with
``decode_responses=True`` return strings)."""

ScriptTextT = bytes | str | memoryview
"""The Lua source text handed to ``register_script``. Mirrors ``redis.typing.ScriptTextT``."""

KeyT = str | bytes | memoryview
"""A Redis key as backend APIs accept it. Mirrors ``redis.typing.KeyT``."""

SerializerName = Literal["json", "pickle", "dill", "bson", "msgpack", "yaml", "cbor", "cloudpickle"]

KeyNameT = str | bytes
"""A Redis key name the library produces or enumerates.

Deliberately narrower than ``redis.typing.KeyT``: key names built from the
namespace are always ``str``; pattern scans return ``bytes`` or ``str``
(following the client's ``decode_responses``), never ``memoryview``.
"""

HashValueT = bytes | str
"""The sub-key produced by a hasher: the index member and hash-map field name.

Deliberately narrower than ``redis.typing.KeyT``: the library never produces
``memoryview`` sub-keys, and the narrower union keeps composed code compatible
with backend APIs typed via constrained type variables.
"""


class HashObjectProto(Protocol):
    """Hash-object operations used by fingerprinting and hashers."""

    @property
    def name(self) -> str: ...

    @property
    def digest_size(self) -> int: ...

    @property
    def block_size(self) -> int: ...

    def update(self, data: bytes | bytearray | memoryview, /) -> None: ...

    def digest(self) -> bytes: ...

    def hexdigest(self) -> str: ...

    def copy(self) -> HashObjectProto: ...


# --- backend contract --------------------------------------------------------


class CacheScriptProto(Protocol):
    """A registered Lua script callable (synchronous).

    The shape every backend's ``register_script`` returns: invoked with
    keyword-only ``keys`` / ``args``. The result shape is script-specific —
    the get/put scripts yield the encoded value (or ``None``), the vacuum
    script yields a ``(cursor, removed)`` pair — so callers narrow via
    :func:`typing.cast`.
    """

    def __call__(self, *, keys: Sequence[KeyT], args: Sequence[EncodableT]) -> Any: ...


class AsyncCacheScriptProto(Protocol):
    """Async version of :class:`CacheScriptProto`."""

    def __call__(self, *, keys: Sequence[KeyT], args: Sequence[EncodableT]) -> Awaitable[Any]: ...


class BackendProto(Protocol):
    """Common part of the backend contract: the wrapped client and its nature."""

    @property
    def is_async(self) -> bool:
        """Whether this backend awaits (``True``) or blocks (``False``)."""
        ...


class SyncBackendProto(BackendProto, Protocol):
    """The contract the library needs from a synchronous backend.

    Implemented by :class:`redis_func_cache.adapters.RedisBackend` (and the
    valkey/glide siblings). The method set is the library's *complete* IO
    surface — nothing else is ever called on a backend.
    """

    def register_script(self, script: ScriptTextT) -> CacheScriptProto:
        """Register a Lua script with the wrapped client, returning a callable."""
        ...

    def scan_iter(self, *, match: str) -> Iterator[KeyNameT]:
        """Iterate over key names matching the glob pattern."""
        ...

    def delete(self, *keys: KeyNameT) -> int:
        """Delete the given keys."""
        ...

    def unlink(self, *keys: KeyNameT) -> int:
        """Asynchronously (server-side) delete the given keys."""
        ...

    def scard(self, key: KeyNameT) -> int:
        """Cardinality of the set at ``key``."""
        ...

    def zcard(self, key: KeyNameT) -> int:
        """Cardinality of the sorted set at ``key``."""
        ...


class AsyncBackendProto(BackendProto, Protocol):
    """Async version of :class:`SyncBackendProto`."""

    def register_script(self, script: ScriptTextT) -> AsyncCacheScriptProto:
        """Register a Lua script with the wrapped client, returning an awaitable callable."""
        ...

    def scan_iter(self, *, match: str) -> AsyncIterator[KeyNameT]:
        """Iterate over key names matching the glob pattern.

        Declared non-``async`` on purpose: it is an async-*generator* method
        (like redis-py's ``scan_iter``), usable directly in ``async for`` —
        not a coroutine returning an iterator.
        """
        ...

    async def delete(self, *keys: KeyNameT) -> int:
        """Delete the given keys."""
        ...

    async def unlink(self, *keys: KeyNameT) -> int:
        """Asynchronously (server-side) delete the given keys."""
        ...

    async def scard(self, key: KeyNameT) -> int:
        """Cardinality of the set at ``key``."""
        ...

    async def zcard(self, key: KeyNameT) -> int:
        """Cardinality of the sorted set at ``key``."""
        ...


# --- raw-client structural views (for annotations and guard narrowing) -------


class SyncRedisClientProto(Protocol):
    """Structural view of a synchronous redis-py-shaped client.

    Deliberately loose: it only pins the method *names and kinds* the library
    resolves into a backend, so redis-py, valkey-py and future redis-py-shaped
    clients all satisfy it without the library importing them.
    """

    def register_script(self, script: ScriptTextT) -> Any: ...

    def scan_iter(self, *, match: Any) -> Iterator[Any]: ...

    def delete(self, *keys: Any) -> int: ...

    def unlink(self, *keys: Any) -> int: ...

    def scard(self, key: Any) -> int: ...

    def zcard(self, key: Any) -> int: ...


class AsyncRedisClientProto(Protocol):
    """Structural view of an asynchronous redis-py-shaped client."""

    def register_script(self, script: ScriptTextT) -> Any: ...

    def scan_iter(self, *, match: Any) -> AsyncIterator[Any]: ...

    async def delete(self, *keys: Any) -> int: ...

    async def unlink(self, *keys: Any) -> int: ...

    async def scard(self, key: Any) -> int: ...

    async def zcard(self, key: Any) -> int: ...


RedisSyncClientT = SyncRedisClientProto
"""Alias kept for compatibility: a synchronous, redis-py-shaped client."""

RedisAsyncClientT = AsyncRedisClientProto
"""Alias kept for compatibility: an asynchronous, redis-py-shaped client."""

RedisClientT = SyncRedisClientProto | AsyncRedisClientProto
"""Alias kept for compatibility: a redis-py-shaped client of either nature."""


# --- capability detection ----------------------------------------------------

_ASYNC_COMMAND_CANDIDATES = ("execute_command", "unlink", "delete", "get")
"""Method names probed, in order, for the coroutine-function check.

``execute_command`` is the first choice: it is ``async def`` on every
redis-py/valkey-py async client (since the 4.2 asyncio port) and a plain
function on sync clients, and it is not overridden by command mixins.
"""


def _detect_async(client: Any) -> bool:
    """Return ``True`` if the client's command methods are coroutine functions."""
    cls = type(client)
    for name in _ASYNC_COMMAND_CANDIDATES:
        fn = getattr(cls, name, None)
        if fn is not None:
            return iscoroutinefunction(fn)
    raise TypeError(f"Cannot determine whether {cls.__module__}.{cls.__qualname__} is synchronous or asynchronous")


def is_sync_client(client: Any) -> TypeGuard[Any]:
    """Return ``True`` if the given client is a synchronous client.

    Works for any supported client family (redis-py, valkey-py, ...): the
    detection is capability-based, no client library is imported.
    """
    return not _detect_async(client)


def is_async_client(client: Any) -> TypeGuard[Any]:
    """Return ``True`` if the given client is an asynchronous client."""
    return _detect_async(client)


def is_redis_sync_client(client: Any) -> TypeGuard[SyncRedisClientProto]:
    """Deprecated alias of :func:`is_sync_client`; kept for compatibility."""
    return is_sync_client(client)


def is_redis_async_client(client: Any) -> TypeGuard[AsyncRedisClientProto]:
    """Deprecated alias of :func:`is_async_client`; kept for compatibility."""
    return is_async_client(client)


def is_module(val: Any) -> TypeGuard[ModuleType]:
    return ismodule(val)
