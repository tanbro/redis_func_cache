"""Adapters: the single seam between the library core and client libraries.

Every client the user supplies is built into a
:class:`~redis_func_cache.typing.SyncAdapter` /
:class:`~redis_func_cache.typing.AsyncAdapter` — the object the rest of
the library (policies, keying, scripts) talks to. The core never imports a
client library at runtime; only the adapter modules do, and each one is
optional: a family participates in construction only if its client library is
installed.

Construction is a pure function: the **cache facade owns the created
adapter**, holding it for the lifetime of its client (fixed-client mode
creates once; the ``factory`` mode creates per call, since each call may
receive a different client). No module-level registry keeps adapters — and
through them, clients — alive behind the user's back.

This package also answers the runtime questions about a client: which family
it belongs to (``create_adapter``), its nature — sync or async — both for
adapters (``is_sync_adapter`` / ``is_async_adapter``) and for raw, duck-typed
clients (``is_sync_client`` / ``is_async_client``), and which error base
classes the installed families raise (``CLIENT_ERRORS``).

.. versionadded:: 1.1
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING, Any, TypeGuard

if sys.version_info >= (3, 13):
    from typing import TypeIs
else:
    from typing_extensions import TypeIs


if TYPE_CHECKING:  # pragma: no cover
    from ..typing import AsyncAdapter, Client, SyncAdapter

__all__ = (
    "CLIENT_ERRORS",
    "create_adapter",
    "create_async_adapter",
    "create_sync_adapter",
    "is_async_adapter",
    "is_async_client",
    "is_sync_adapter",
    "is_sync_client",
)

if TYPE_CHECKING:  # pragma: no cover
    # ``Any`` — not ``object`` — because the registry cannot express, in its
    # type, the runtime invariant that a factory is only ever invoked after its
    # matcher accepted the client: the factory entries of the individual family
    # modules declare their (narrower) client unions, and a ``Callable[[object],
    # ...]`` alias would reject them by contravariance.
    FamilyMatcher = Callable[[Any], bool]
    FamilyFactory = Callable[[Any], SyncAdapter | AsyncAdapter]


def is_sync_adapter(adapter: SyncAdapter | AsyncAdapter) -> TypeIs[SyncAdapter]:
    """Return ``True`` if the created adapter is synchronous.

    Unlike :func:`is_sync_client` — a capability probe
    over duck-typed foreign objects that deliberately narrows nothing — the
    adapters are this library's own concrete classes, so this guard soundly
    narrows to :data:`~redis_func_cache.typing.SyncAdapter` (``TypeIs``, both
    branches).
    """
    return not adapter.is_async


def is_async_adapter(adapter: SyncAdapter | AsyncAdapter) -> TypeIs[AsyncAdapter]:
    """Async counterpart of :func:`is_sync_adapter`; see it for the semantics."""
    return adapter.is_async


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


# --- client capability guards --------------------------------------------------

_ASYNC_COMMAND_CANDIDATES = ("execute_command", "unlink", "delete", "get")
"""Method names probed, in order, for the coroutine-function check.

``execute_command`` is the first choice: it is ``async def`` on every
redis-py/valkey-py async client (since the 4.2 asyncio port) and a plain
function on sync clients, and it is not overridden by command mixins.
"""


def _detect_async(client: object) -> bool:
    """Return ``True`` if the client's command methods are coroutine functions."""
    cls = type(client)
    for name in _ASYNC_COMMAND_CANDIDATES:
        fn = getattr(cls, name, None)
        if fn is not None:
            return iscoroutinefunction(fn)
    raise TypeError(f"Cannot determine whether {cls.__module__}.{cls.__qualname__} is synchronous or asynchronous")


def is_sync_client(client: object) -> TypeGuard[Any]:
    """Return ``True`` if the given client is a synchronous client.

    Works for any supported client family (redis-py, valkey-py, ...): the
    detection is capability-based, no client library is imported.

    Unlike :func:`is_sync_adapter` — a ``TypeIs`` guard over this library's own
    concrete adapter classes — this is a probe over duck-typed foreign objects,
    so it deliberately narrows nothing.
    """
    return not _detect_async(client)


def is_async_client(client: object) -> TypeGuard[Any]:
    """Return ``True`` if the given client is an asynchronous client."""
    return _detect_async(client)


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


def _unsupported_message(client: object) -> str:
    cls = type(client)
    installed = ", ".join(name for name, _, _ in _FAMILIES)
    return (
        f"Unsupported client type: {cls.__module__}.{cls.__qualname__}. "
        f"Supported client families: {installed or 'none installed'}. "
        "Install the matching extra (e.g. 'redis', 'valkey', 'glide') or supply a client of a supported family."
    )


# --- construction ---------------------------------------------------------------


def create_adapter(client: Client) -> SyncAdapter | AsyncAdapter:
    """Create the family-matching adapter for a user-supplied client.

    Args:
        client: A client instance of a supported family (redis-py, and with
            the matching extras installed: valkey-py, valkey-glide). Sync and
            async clients are detected from the instance itself.

    Returns:
        The adapter implementing the library's IO contract.

    Raises:
        TypeError: If ``client`` belongs to no supported family (e.g. its
            client library is not installed).
    """
    if client is None:
        raise TypeError("The cache requires a client instance, got None")
    for _, matches, factory in _FAMILIES:
        if matches(client):
            return factory(client)
    raise TypeError(_unsupported_message(client))


def create_sync_adapter(client: Client) -> SyncAdapter:
    """Create the adapter for ``client`` and require it to be synchronous.

    Args:
        client: A client instance of a supported family.

    Returns:
        The synchronous adapter for ``client``.

    Raises:
        TypeError: If the client is asynchronous or unsupported.
    """
    adapter = create_adapter(client)
    if not is_sync_adapter(adapter):
        raise TypeError(f"Expected a synchronous redis client, got {type(client).__name__}")
    return adapter


def create_async_adapter(client: Client) -> AsyncAdapter:
    """Async counterpart of :func:`create_sync_adapter`; see it for the semantics."""
    adapter = create_adapter(client)
    if not is_async_adapter(adapter):
        raise TypeError(f"Expected an asynchronous redis client, got {type(client).__name__}")
    return adapter
