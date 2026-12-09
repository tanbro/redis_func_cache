"""Shared type aliases and client capability guards.

The library never talks to a client library directly: every Redis/Valkey IO goes
through an adapter (see :mod:`redis_func_cache.adapters`), and this module names
what the core works with — clients, adapters, registered scripts and a few value
aliases. It imports **no** client library at runtime: clients are detected by
capability, and their classes are named only for type checkers. Another client
family is therefore supported by writing an adapter module and extending the
unions here, without touching the core.

.. versionchanged:: 1.0
    The ``redis.*`` type unions and the isinstance-based guards are replaced:
    clients are detected by capability, and the type aliases name the concrete
    classes of every supported family (for type checkers only). Aliases are
    renamed to be family-neutral and spelled without a ``T`` suffix (``Client``,
    ``SyncAdapter``, ``Key``, ...); the ``Redis*ClientT`` / ``...T`` spellings
    and ``CallableTV`` are removed.
"""

from __future__ import annotations

from collections.abc import Callable
from inspect import iscoroutinefunction, ismodule
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeAlias, TypeGuard, TypeVar

if TYPE_CHECKING:  # pragma: no cover
    # The raw clients a user may hand to the cache facade, the adapters the
    # library wraps them into, and the registered script callables. They are
    # named only for type checkers: each family is an optional extra, so a
    # family that is not installed simply drops out of the unions below.
    # The two GLIDE bindings are separate extras with disjoint import modules,
    # so they get separate try blocks: installing only one must not drop the
    # other binding's names from the unions.
    try:
        from redis import Redis as RedisSync
        from redis.cluster import RedisCluster as RedisClusterSync
        from redis.commands.core import AsyncScript as RedisAsyncScript
        from redis.commands.core import Script as RedisScript

        from .adapters.redis import AsyncRedisAdapter, RedisAdapter
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    try:
        from redis.asyncio.client import Redis as RedisAsync
        from redis.asyncio.cluster import RedisCluster as RedisClusterAsync
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    try:
        from valkey import Valkey as ValkeySync
        from valkey.cluster import ValkeyCluster as ValkeyClusterSync
        from valkey.commands.core import AsyncScript as ValkeyAsyncScript
        from valkey.commands.core import Script as ValkeyScript

        from .adapters.valkey import AsyncValkeyAdapter, ValkeyAdapter
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    try:
        from valkey.asyncio import Valkey as ValkeyAsync
        from valkey.asyncio.cluster import ValkeyCluster as ValkeyClusterAsync
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    try:
        from glide import GlideClient as GlideAsync
        from glide import GlideClusterClient as GlideClusterAsync

        from .adapters.glide import AsyncGlideAdapter, AsyncGlideScript
    except ImportError:  # pragma: no cover - glide extra not installed
        pass
    try:
        from glide_sync import GlideClient as GlideSync
        from glide_sync import GlideClusterClient as GlideClusterSync

        from .adapters.glide import GlideAdapter, GlideScript
    except ImportError:  # pragma: no cover - glide-sync extra not installed
        pass


CallableT = TypeVar("CallableT", bound=Callable)
"""Type variable for callables, bound to :class:`collections.abc.Callable`."""

ClientT = TypeVar("ClientT", bound="Client")
"""Type variable of :class:`.RedisFuncCache` for the client it is bound to.

Defined at runtime (``Generic[ClientT]`` needs the object), with the bound as a
forward reference: :data:`Client` names concrete client classes only for type
checkers (see the ``TYPE_CHECKING`` block below), so the bound is never
resolved at runtime. Static checkers resolve it in this module's namespace.

Bounded by :data:`Client`, so whatever is passed as ``client`` or returned by
``factory`` must be a supported client. While
:meth:`.RedisFuncCache.get_client` still hands back the user's own client
class, not the whole union.
"""


Encodable = bytes | memoryview | str | int | float
"""A value the library passes to the adapter: the JSON-encoded options, the serialized result, ARGV entries.
Mirrors ``redis.typing.EncodableT`` — what the client libraries' script callables accept."""

Encoded = bytes | bytearray | str | memoryview
"""A value the adapter returns: the serialized result read from the hash map.
Mirrors ``redis.typing.EncodedT`` plus ``str`` (clients with ``decode_responses=True`` return strings)."""

ScriptText = bytes | str | memoryview
"""The Lua source text handed to ``register_script``. Mirrors ``redis.typing.ScriptTextT``."""

Key = str | bytes | memoryview
"""A Redis key as client APIs accept it. Mirrors ``redis.typing.KeyT``."""

SerializerName = Literal["json", "pickle", "dill", "bson", "msgpack", "yaml", "cbor", "cloudpickle"]

KeyName = str | bytes
"""A Redis key name the library produces or enumerates.

Deliberately narrower than ``redis.typing.KeyT``:
- key names built from the namespace are always ``str``;
- pattern scans return ``bytes`` or ``str`` (following the client's ``decode_responses``), never ``memoryview``.
"""

HashValue = bytes | str
"""The sub-key produced by a hasher: the index member and hash-map field name.

Deliberately narrower than ``redis.typing.KeyT``: the library never produces
``memoryview`` sub-keys, and the narrower union keeps composed code compatible
with client APIs typed via constrained type variables.
"""

if TYPE_CHECKING:  # pragma: no cover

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

    SyncClient: TypeAlias = RedisSync | RedisClusterSync | ValkeySync | ValkeyClusterSync | GlideSync | GlideClusterSync  # pyright: ignore[reportPossiblyUnboundVariable]
    """A synchronous client of any supported family: standalone or cluster, redis-py, valkey-py, valkey-glide."""

    AsyncClient: TypeAlias = (
        RedisAsync | RedisClusterAsync | ValkeyAsync | ValkeyClusterAsync | GlideAsync | GlideClusterAsync  # pyright: ignore[reportPossiblyUnboundVariable]
    )
    """An asynchronous client of any supported family.

    Async counterpart of :data:`SyncClient`.
    """

    Client: TypeAlias = (
        RedisSync  # pyright: ignore[reportPossiblyUnboundVariable]
        | RedisClusterSync  # pyright: ignore[reportPossiblyUnboundVariable]
        | ValkeySync  # pyright: ignore[reportPossiblyUnboundVariable]
        | ValkeyClusterSync  # pyright: ignore[reportPossiblyUnboundVariable]
        | GlideSync  # pyright: ignore[reportPossiblyUnboundVariable]
        | GlideClusterSync  # pyright: ignore[reportPossiblyUnboundVariable]
        | RedisAsync  # pyright: ignore[reportPossiblyUnboundVariable]
        | RedisClusterAsync  # pyright: ignore[reportPossiblyUnboundVariable]
        | ValkeyAsync  # pyright: ignore[reportPossiblyUnboundVariable]
        | ValkeyClusterAsync  # pyright: ignore[reportPossiblyUnboundVariable]
        | GlideAsync  # pyright: ignore[reportPossiblyUnboundVariable]
        | GlideClusterAsync  # pyright: ignore[reportPossiblyUnboundVariable]
    )
    """A client of any supported family, of either nature:
    what the cache facade (:class:`.RedisFuncCache`) takes, as an instance or from its ``factory``."""

    SyncAdapter: TypeAlias = RedisAdapter | ValkeyAdapter | GlideAdapter  # pyright: ignore[reportPossiblyUnboundVariable]
    """A synchronous adapter of any supported family.

    The complete IO surface the core uses: ``register_script``, ``scan_iter``, ``delete``, ``unlink``, ``scard``, ``zcard``. Everything else is server-side Lua.
    """

    AsyncAdapter: TypeAlias = AsyncRedisAdapter | AsyncValkeyAdapter | AsyncGlideAdapter  # pyright: ignore[reportPossiblyUnboundVariable]
    """An asynchronous adapter of any supported family.

    Async counterpart of :data:`SyncAdapter`.
    """

    Adapter: TypeAlias = (
        RedisAdapter | ValkeyAdapter | GlideAdapter | AsyncRedisAdapter | AsyncValkeyAdapter | AsyncGlideAdapter  # pyright: ignore[reportPossiblyUnboundVariable]
    )
    """An adapter of either nature: what :func:`redis_func_cache.adapters.resolve`
    returns."""

    SyncCacheScript: TypeAlias = RedisScript | ValkeyScript | GlideScript  # pyright: ignore[reportPossiblyUnboundVariable]
    """A registered Lua script to call without awaiting.

    What a :data:`SyncAdapter` returns from ``register_script``: invoked with keyword-only ``keys`` / ``args``.
    The result shape is script-specific — the get/put scripts yield the encoded value (or ``None``), the vacuum script yields a ``(cursor, removed)`` pair — so callers narrow via :func:`typing.cast`.
    """

    AsyncCacheScript: TypeAlias = RedisAsyncScript | ValkeyAsyncScript | AsyncGlideScript  # pyright: ignore[reportPossiblyUnboundVariable]
    """A registered Lua script returning an awaitable.

    Async counterpart of :data:`SyncCacheScript`.
    """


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


def is_module(val: Any) -> TypeGuard[ModuleType]:
    return ismodule(val)
