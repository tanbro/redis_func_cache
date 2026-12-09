"""Shared type aliases, the backend contract protocols, and client capability guards.

The library never talks to a client library directly: every Redis/Valkey IO goes
through the backend contract defined here, implemented by the adapters in
:mod:`redis_func_cache.adapters`. This module therefore imports **no** client
library at runtime — clients are detected by capability and named only for type
checkers, so another client family is supported by writing an adapter and
extending the type aliases here, without touching the core.

.. versionchanged:: 1.1
    The ``redis.*`` type unions and the isinstance-based guards are replaced:
    clients are detected by capability, and the client type aliases name the
    concrete classes of every supported family (for type checkers only).
"""

from __future__ import annotations

from collections.abc import Callable
from inspect import iscoroutinefunction, ismodule
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeAlias, TypeGuard, TypeVar

if TYPE_CHECKING:  # pragma: no cover
    # The raw clients a user may hand to the cache facade. They are named only
    # for type checkers: each family is an optional extra, so a family that is
    # not installed simply drops out of the unions below.
    try:
        from redis import Redis as RedisSync
        from redis.cluster import RedisCluster as RedisClusterSync
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    try:
        from redis.asyncio.client import Redis as RedisAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from redis.asyncio.cluster import RedisCluster as RedisClusterAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    try:
        from valkey import Valkey as ValkeySync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from valkey.cluster import ValkeyCluster as ValkeyClusterSync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    try:
        from valkey.asyncio import Valkey as ValkeyAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from valkey.asyncio.cluster import ValkeyCluster as ValkeyClusterAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    try:
        from glide import GlideClient as GlideAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from glide import GlideClusterClient as GlideClusterAsync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - glide extra not installed
        pass
    try:
        from glide_sync import GlideClient as GlideSync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from glide_sync import GlideClusterClient as GlideClusterSync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - glide extra not installed
        pass
    try:
        from redis.commands.core import AsyncScript as RedisAsyncScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from redis.commands.core import Script as RedisScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        from .adapters.redis import AsyncRedisBackend, RedisBackend  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    try:
        from valkey.commands.core import AsyncScript as ValkeyAsyncScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        from valkey.commands.core import Script as ValkeyScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        from .adapters.valkey import AsyncValkeyBackend, ValkeyBackend  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    try:
        from .adapters.glide import AsyncGlideBackend, AsyncGlideScript, GlideBackend, GlideScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    except ImportError:  # pragma: no cover - glide extra not installed
        pass

__all__ = (
    "AsyncBackendT",
    "AsyncCacheScriptT",
    "BackendT",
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
    "SyncBackendT",
    "SyncCacheScriptT",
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

EncodableT = bytes | memoryview | str | int | float
"""A value the library passes to the backend: the JSON-encoded options, the
serialized result, ARGV entries. Mirrors ``redis.typing.EncodableT`` — what the
client libraries' script callables accept."""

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


# --- backends and script callables -------------------------------------------
#
# The other side of the adapter registry: what :func:`redis_func_cache.adapters.resolve`
# turns a client into, and what a backend's ``register_script`` hands back. Like
# the client unions below, these name the concrete classes — the library's own
# adapter classes, plus the script objects redis-py / valkey-py register —
# because the set is closed: a backend reaches the core only through
# ``resolve``, and a script only through a backend. The backend classes are
# declared in the adapter modules, which import their client library; naming
# them here is still type-checker-only.


# --- raw clients (what the cache facade accepts) -----------------------------
#
# Deliberately concrete: the unions name the client classes of the supported
# families instead of describing them with structural protocols. The client
# libraries' own declarations disagree with each other (parameter names, sync
# commands declared as async generators, ``Awaitable[X] | X`` returns), so no
# protocol covering several families is both correct and accepted by a type
# checker — while their concrete classes split sync from async exactly, which
# no protocol can do for valkey-py. Which family an object belongs to is still
# decided by the adapter registry at runtime; a new family extends these unions
# together with its adapter module. The unions are quoted forward references
# because the classes live in ``TYPE_CHECKING``: the module still imports no
# client library at runtime.


RedisSyncClientT: TypeAlias = (
    "RedisSync | RedisClusterSync | ValkeySync | ValkeyClusterSync | GlideSync | GlideClusterSync"
)
"""A synchronous client of any supported family: standalone or cluster, redis-py,
valkey-py, valkey-glide."""

RedisAsyncClientT: TypeAlias = (
    "RedisAsync | RedisClusterAsync | ValkeyAsync | ValkeyClusterAsync | GlideAsync | GlideClusterAsync"
)
"""An asynchronous client of any supported family.

Async counterpart of :data:`RedisSyncClientT`.
"""

RedisClientT: TypeAlias = "RedisSyncClientT | RedisAsyncClientT"
"""A client of any supported family, of either nature: what the cache facade
(:class:`.RedisFuncCache`) takes."""

SyncBackendT: TypeAlias = "RedisBackend | ValkeyBackend | GlideBackend"
"""A synchronous backend of any supported family.

The complete IO surface the core uses: ``register_script``, ``scan_iter``,
``delete``, ``unlink``, ``scard``, ``zcard``. Everything else is server-side
Lua.
"""

AsyncBackendT: TypeAlias = "AsyncRedisBackend | AsyncValkeyBackend | AsyncGlideBackend"
"""An asynchronous backend of any supported family.

Async counterpart of :data:`SyncBackendT`.
"""

BackendT: TypeAlias = "SyncBackendT | AsyncBackendT"
"""A backend of either nature: what :func:`redis_func_cache.adapters.resolve` returns."""

SyncCacheScriptT: TypeAlias = "RedisScript | ValkeyScript | GlideScript"
"""A registered Lua script to call without awaiting.

What a :data:`SyncBackendT` returns from ``register_script``: invoked with
keyword-only ``keys`` / ``args``. The result shape is script-specific — the
get/put scripts yield the encoded value (or ``None``), the vacuum script yields
a ``(cursor, removed)`` pair — so callers narrow via :func:`typing.cast`.
"""

AsyncCacheScriptT: TypeAlias = "RedisAsyncScript | ValkeyAsyncScript | AsyncGlideScript"
"""A registered Lua script returning an awaitable.

Async counterpart of :data:`SyncCacheScriptT`.
"""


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


def is_redis_sync_client(client: Any) -> TypeGuard[RedisSyncClientT]:
    """Deprecated alias of :func:`is_sync_client`; kept for compatibility."""
    return is_sync_client(client)


def is_redis_async_client(client: Any) -> TypeGuard[RedisAsyncClientT]:
    """Deprecated alias of :func:`is_async_client`; kept for compatibility."""
    return is_async_client(client)


def is_module(val: Any) -> TypeGuard[ModuleType]:
    return ismodule(val)
