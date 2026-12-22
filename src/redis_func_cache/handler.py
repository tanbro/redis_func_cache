"""Handler system: protocols and call context.

A handler intervenes at the four serialization boundaries of the cache —
before/after the library serializes a value on the write path, and
before/after it deserializes bytes on the read path. The two execution
paths are served by separate protocol/base-class pairs with identical
method names: :class:`HandlerProtocol` and :class:`BaseHandler` for the
synchronous path, :class:`AsyncHandlerProtocol` and :class:`AsyncBaseHandler`
for the asynchronous path. A method on the asynchronous path is the
``async def`` twin of its synchronous namesake.

The protocols are pure structural contracts: they carry no
implementations. An implementation conforms by matching its signatures;
the type annotations are the contract, enforced by static checking.
The base classes are optional concrete counterparts whose methods are
all pass-through defaults: subclass one and override only the hooks you
care about, instead of writing pass-through placeholders by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .typing import Encodable, Encoded, HashValue, Key

__all__ = (
    "AsyncBaseHandler",
    "AsyncHandlerProtocol",
    "BaseHandler",
    "HandlerContext",
    "HandlerProtocol",
)


@dataclass(frozen=True)
class HandlerContext:
    """Immutable context passed to every handler method.

    Attributes:
        keys: The ``(zset_key, hash_key)`` pair for this cache entry.
        hash_value: The hash field for this invocation.
        func: The decorated function.
        args: The effective positional arguments, i.e. the arguments used
            for cache key calculation (after ``excludes`` filtering when
            :meth:`RedisFuncCache.decorate` was called with ``excludes``).
        kwds: The effective keyword arguments, same filtering as ``args``.
    """

    keys: tuple[Key, Key]
    hash_value: HashValue
    func: Callable | None
    args: tuple = ()
    kwds: dict = field(default_factory=dict)


class HandlerProtocol(Protocol):
    """Extension points around the four serialization boundaries of the cache.

    The cache converts every cached value twice on each full cycle:

    - **Write path** (cache miss): the user function's return value is
      *serialized* into bytes stored in Redis.
    - **Read path** (cache hit): those bytes are *deserialized* back into
      the value returned to the caller.

    A handler may intervene at up to four points — before and after each of
    the two conversions. The four intervention points have distinct jobs:

    - ``before_serialize``: replace the value the library is about to
      serialize, or take over the write entirely by returning ready-made
      bytes.
    - ``after_serialize``: post-process the serialized bytes (e.g. compress,
      encrypt, prefix) before they are written to Redis.
    - ``before_deserialize``: replace the raw bytes the library is about to
      deserialize, or take over the read entirely by returning the final
      value.
    - ``after_deserialize``: post-process the deserialized value (e.g.
      enrich, validate, convert) before it is returned to the caller.

    A handler serves one execution path: a handler for the synchronous
    path implements the four methods below as plain functions (see
    :class:`AsyncHandlerProtocol` for the asynchronous counterpart, whose
    methods are ``async def`` with identical names and semantics). There
    is no fallback between the paths. Within a served path every method is
    defined; a method with nothing to do still returns explicitly, passing
    its input through unchanged (see the return conventions below).
    Subclassing :class:`BaseHandler` or :class:`AsyncBaseHandler` replaces
    all of this placeholder bookkeeping with inherited pass-through
    defaults.

    Return conventions differ between the two halves:

    - A ``before_*`` method returns a ``(handled, value)`` pair. ``value``
      always replaces the value flowing through that point. ``handled``
      states whether the implementation performed the library's job itself:
      when true, the library skips its own conversion **and every later
      step on that path** (including the corresponding ``after_*`` method);
      when false, the library continues with ``value``. A method with
      nothing to do returns ``(False, value)`` — explicitly unhandled,
      with its input unchanged — so the library's default step runs as
      usual.
    - An ``after_*`` method returns the replacement value directly — there
      is no library step left after it, so there is nothing for a
      ``handled`` flag to control. A method with nothing to do returns
      its input unchanged.

    Every method receives the value at that point as its first positional
    argument, plus the :class:`HandlerContext` of the current invocation as
    a keyword-only ``ctx`` argument. The protocol is purely structural: an
    implementation does not need to inherit from this class.
    """

    def before_serialize(self, value: Any, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Intervene on the write path before the library serializes ``value``.

        Args:
            value: The user function's return value, about to be serialized.
            ctx: The invocation context.

        Returns:
            A ``(handled, value)`` pair. ``value`` replaces the value to be
            stored. If ``handled`` is true, ``value`` must already be bytes
            (or a str accepted by Redis); the library skips its serializer
            and ``after_serialize`` and writes ``value`` as-is. If false,
            the library serializes ``value`` and proceeds to
            ``after_serialize``. A method with nothing to do returns
            ``(False, value)`` unchanged.
        """
        ...

    def after_serialize(self, value: Encodable, *, ctx: HandlerContext) -> Any:
        """Post-process the serialized bytes before they are written to Redis.

        Only invoked when ``before_serialize`` did not take over the write.

        Args:
            value: The serialized bytes produced by the library.
            ctx: The invocation context.

        Returns:
            The replacement bytes to store in Redis. A method with nothing
            to do returns ``value`` unchanged.
        """
        ...

    def before_deserialize(self, value: Encoded, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Intervene on the read path before the library deserializes the cached bytes.

        Args:
            value: The raw bytes read from Redis (cache hit only).
            ctx: The invocation context.

        Returns:
            A ``(handled, value)`` pair. ``value`` replaces the bytes to be
            deserialized. If ``handled`` is true, ``value`` is the **final**
            result returned to the caller; the library skips its
            deserializer and ``after_deserialize``. If false, the library
            deserializes ``value`` and proceeds to ``after_deserialize``.
            A method with nothing to do returns ``(False, value)`` unchanged.
        """
        ...

    def after_deserialize(self, value: Any, *, ctx: HandlerContext) -> Any:
        """Post-process the deserialized value before it is returned to the caller.

        Only invoked when ``before_deserialize`` did not take over the read.

        Args:
            value: The value produced by the library's deserializer.
            ctx: The invocation context.

        Returns:
            The replacement value to return to the caller. A method with
            nothing to do returns ``value`` unchanged.
        """
        ...


class AsyncHandlerProtocol(Protocol):
    """Asynchronous-path counterpart of :class:`HandlerProtocol`.

    The four hooks have identical names, signatures (modulo
    ``async def``) and return conventions as their synchronous
    counterparts; see :class:`HandlerProtocol` for the full contract —
    the boundaries, the ``(handled, value)`` convention of ``before_*``
    methods and the direct-return convention of ``after_*`` methods apply
    verbatim. Each method below is the ``async def`` twin of its
    synchronous namesake, invoked only by the asynchronous execution path
    of an async cache.

    The protocol is purely structural: an implementation does not need to
    inherit from this class.
    """

    async def before_serialize(self, value: Any, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Async-path counterpart of :meth:`HandlerProtocol.before_serialize`."""
        ...

    async def after_serialize(self, value: Encodable, *, ctx: HandlerContext) -> Any:
        """Async-path counterpart of :meth:`HandlerProtocol.after_serialize`."""
        ...

    async def before_deserialize(self, value: Encoded, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Async-path counterpart of :meth:`HandlerProtocol.before_deserialize`."""
        ...

    async def after_deserialize(self, value: Any, *, ctx: HandlerContext) -> Any:
        """Async-path counterpart of :meth:`HandlerProtocol.after_deserialize`."""
        ...


class BaseHandler:
    """Concrete handler base class with pass-through defaults for every hook.

    Subclass it and override only the hooks you care about — inherited
    hooks pass their input through unchanged, which is exactly the
    "nothing to do" behavior the conventions in :class:`HandlerProtocol`
    prescribe. The class is instantiable on its own, and a bare instance
    behaves as a no-op handler for the synchronous execution path. For the
    asynchronous path, subclass :class:`AsyncBaseHandler` instead.
    """

    def before_serialize(self, value: Any, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Pass-through: report unhandled, return ``value`` unchanged."""
        return False, value

    def after_serialize(self, value: Encodable, *, ctx: HandlerContext) -> Any:
        """Pass-through: return ``value`` unchanged."""
        return value

    def before_deserialize(self, value: Encoded, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Pass-through: report unhandled, return ``value`` unchanged."""
        return False, value

    def after_deserialize(self, value: Any, *, ctx: HandlerContext) -> Any:
        """Pass-through: return ``value`` unchanged."""
        return value


class AsyncBaseHandler:
    """Asynchronous-path counterpart of :class:`BaseHandler`.

    Subclass it and override only the hooks you care about — inherited
    hooks pass their input through unchanged, exactly like the synchronous
    :class:`BaseHandler`, but as coroutine functions. A bare instance
    behaves as a no-op handler for the asynchronous execution path.
    """

    async def before_serialize(self, value: Any, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Async pass-through: report unhandled, return ``value`` unchanged."""
        return False, value

    async def after_serialize(self, value: Encodable, *, ctx: HandlerContext) -> Any:
        """Async pass-through: return ``value`` unchanged."""
        return value

    async def before_deserialize(self, value: Encoded, *, ctx: HandlerContext) -> tuple[bool, Any]:
        """Async pass-through: report unhandled, return ``value`` unchanged."""
        return False, value

    async def after_deserialize(self, value: Any, *, ctx: HandlerContext) -> Any:
        """Async pass-through: return ``value`` unchanged."""
        return value
