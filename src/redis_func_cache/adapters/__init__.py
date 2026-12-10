"""Adapters: the single seam between the library core and client libraries.

Every client the user supplies is resolved exactly once, at the cache facade
boundary, into a :class:`~redis_func_cache.typing.SyncAdapter` /
:class:`~redis_func_cache.typing.AsyncAdapter` — the object the rest of
the library (policies, keying, scripts) talks to. The core never imports a
client library at runtime; only the adapter modules do, and each one is
optional: a family participates in resolution only if its client library is
installed.

Resolution is memoized per client instance (``WeakKeyDictionary``), so
adapters — and the script objects registered through them — stay stable for
the lifetime of the client, matching the per-client script caching contract.

.. versionadded:: 1.1
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

__all__ = ("CLIENT_ERRORS", "resolve", "resolve_async", "resolve_sync")

if TYPE_CHECKING:  # pragma: no cover
    from ..typing import AsyncAdapter, SyncAdapter

    FamilyMatcher = Callable[[Any], bool]
    FamilyFactory = Callable[[Any], SyncAdapter | AsyncAdapter]


def _installed_client_error_types() -> tuple[type[Exception], ...]:
    """Collect the error base classes of every installed client family.

    ``ignore_backend_errors`` catches exactly these, whatever family the bound
    client belongs to.
    """
    types: list[type[Exception]] = []
    try:
        from redis import RedisError
    except ImportError:  # pragma: no cover - redis extra not installed
        pass
    else:
        types.append(RedisError)
    try:
        from valkey.exceptions import ValkeyError
    except ImportError:  # pragma: no cover - valkey extra not installed
        pass
    else:
        types.append(ValkeyError)
    try:
        import glide
    except ImportError:
        pass
    else:
        types.append(glide.GlideError)
    try:
        import glide_sync
    except ImportError:
        pass
    else:
        types.append(glide_sync.GlideError)
    return tuple(types)


CLIENT_ERRORS: tuple[type[Exception], ...] = _installed_client_error_types()
"""Error base classes of the installed client families, for ``except`` clauses."""


# --- family registry ---------------------------------------------------------

_FAMILIES: list[tuple[str, FamilyMatcher, FamilyFactory]] = []


def _register_family(name: str, matches: FamilyMatcher, factory: FamilyFactory) -> None:
    _FAMILIES.append((name, matches, factory))


try:  # pragma: no cover
    from .redis import create_adapter as _redis_create
    from .redis import matches as _redis_matches
except ImportError:  # pragma: no cover - redis extra not installed
    pass
else:
    _register_family("redis-py", _redis_matches, _redis_create)

try:  # pragma: no cover
    from .valkey import create_adapter as _valkey_create
    from .valkey import matches as _valkey_matches
except ImportError:  # pragma: no cover - valkey extra not installed
    pass
else:  # pragma: no cover
    _register_family("valkey-py", _valkey_matches, _valkey_create)

try:  # pragma: no cover
    from .glide import create_adapter as _glide_create
    from .glide import matches as _glide_matches
except ImportError:  # pragma: no cover - glide extra not installed
    pass
else:  # pragma: no cover
    _register_family("valkey-glide", _glide_matches, _glide_create)


def _unsupported_message(client: Any) -> str:
    cls = type(client)
    installed = ", ".join(name for name, _, _ in _FAMILIES)
    return (
        f"Unsupported client type: {cls.__module__}.{cls.__qualname__}. "
        f"Supported client families: {installed or 'none installed'}. "
        "Install the matching extra (e.g. 'redis', 'valkey', 'glide') or supply a client of a supported family."
    )


# --- resolution ----------------------------------------------------------------

_ADAPTERS: WeakKeyDictionary[Any, SyncAdapter | AsyncAdapter] = WeakKeyDictionary()
"""Memoizes the adapter built for each client instance.

Keyed weakly so adapters never outlive the client they wrap — the same
lifetime contract the per-client script caches follow.
"""


def resolve(client: Any) -> SyncAdapter | AsyncAdapter:
    """Resolve a user-supplied client into the family-matching adapter.

    Args:
        client: A client instance of a supported family (redis-py, and with
            the matching extras installed: valkey-py, valkey-glide). Sync and
            async clients are detected from the instance itself.

    Returns:
        The adapter implementing the library's IO contract. The same client
        instance always yields the same adapter object.

    Raises:
        TypeError: If ``client`` belongs to no supported family (e.g. its
            client library is not installed), or if the client cannot be
            weak-referenced or hashed.
    """
    if client is None:
        raise TypeError("The cache requires a client instance, got None")
    adapter = _ADAPTERS.get(client)
    if adapter is None:
        for _, matches, factory in _FAMILIES:
            if matches(client):
                adapter = factory(client)
                _ADAPTERS[client] = adapter
                break
        else:
            raise TypeError(_unsupported_message(client))
    return adapter


def resolve_sync(client: Any, *, reason: str = "Expected a synchronous redis client") -> SyncAdapter:
    """Resolve a client and require it to be synchronous.

    Args:
        client: A client instance of a supported family.
        reason: The first part of the ``TypeError`` message when the client
            turns out to be asynchronous; call sites that must name their
            execution path pass a more specific phrase.

    Returns:
        The synchronous adapter for ``client``.

    Raises:
        TypeError: If the client is asynchronous, unsupported, or cannot be
            weak-referenced or hashed.
    """
    adapter = resolve(client)
    if adapter.is_async:
        raise TypeError(f"{reason}, got {type(client).__name__}")
    return adapter  # pyright: ignore[reportReturnType]


def resolve_async(client: Any, *, reason: str = "Expected an asynchronous redis client") -> AsyncAdapter:
    """Async counterpart of :func:`resolve_sync`; see it for the semantics."""
    adapter = resolve(client)
    if not adapter.is_async:
        raise TypeError(f"{reason}, got {type(client).__name__}")
    return adapter  # pyright: ignore[reportReturnType]
