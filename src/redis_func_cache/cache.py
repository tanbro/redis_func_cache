from __future__ import annotations

from collections.abc import Callable, Coroutine, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import wraps
from inspect import BoundArguments, Parameter, iscoroutinefunction, signature
from logging import getLogger
from typing import TYPE_CHECKING, Any, Generic, cast

from .adapters import CLIENT_ERRORS, create_async_adapter, create_sync_adapter
from .constants import DEFAULT_MAXSIZE, DEFAULT_PREFIX, DEFAULT_TTL
from .exceptions import CacheMissError
from .handler import HandlerContext
from .policies import Policy
from .policies.lru import lru_t_policy
from .serializers import (
    DeserializerT,
    SerializerPairT,
    SerializerSetterValueT,
    SerializerT,
    _serializers,
)
from .typing import CallableT, ClientT, Encodable, Encoded, HashValue

if TYPE_CHECKING:  # pragma: no cover
    from .handler import AsyncHandlerProtocol, HandlerProtocol
    from .typing import AsyncAdapter, AsyncClient, Client, Key, SyncAdapter, SyncClient


__all__ = ("DEFAULT_MODE", "Mode", "RedisFuncCache", "Stats")


_FORBIDDEN_KEY_CHARS = frozenset("*?[]\\{}")
"""Characters rejected in ``name`` / ``prefix`` key fragments.

``*``, ``?``, ``[`` and ``\\`` are glob metacharacters: the maintenance operations enumerate keys via ``SCAN`` patterns built from these fragments,
and an unescaped metacharacter would widen the pattern to keys the cache does not own.
``{`` and ``}`` would corrupt the cluster hash tag the cluster keying variants wrap around the fragment (Redis reads the tag between the first``{`` and the first ``}``).
"""


def _validate_key_fragment(kind: str, value: str) -> None:
    """Reject key-fragment characters that would corrupt SCAN patterns or cluster hash tags."""
    forbidden = sorted(c for c in value if c in _FORBIDDEN_KEY_CHARS)
    if forbidden:
        raise ValueError(f"{kind} must not contain glob or hash-tag characters: {forbidden!r}")


class RedisFuncCache(Generic[ClientT]):
    """A function cache class backed by Redis.

    This class provides a decorator-based caching mechanism for functions, storing their results in Redis.
    It supports both synchronous and asynchronous Redis clients, customizable cache policies, and flexible serialization options.

    Example:

        ::

            import redis.asyncio as aioredis
            from redis_func_cache import lru_t_policy, RedisFuncCache

            pool = aioredis.ConnectionPool.from_url("redis://")
            factory = lambda: aioredis.from_pool(pool)

            # supply a client instance by a factory
            cache = RedisFuncCache(__name__, lru_t_policy(), factory=factory)


            @cache
            async def function_to_cache(*args, **kwargs):
                # your code here
                # ...
                # return result
                pass

    - The `serializer` parameter can be a string or a pair of callables.
    - If a callable factory is provided via the `factory` parameter, it will be invoked every time the redis client is accessed.
    - The cache supports both synchronous and asynchronous Redis clients, but the decorated function must match the redis client's async/sync nature.

    **Public vs. internal surface** — the stable public interface of this class is:

    - the constructor and its configuration properties (`maxsize`, `ttl`, `update_ttl`, ...),
    - :meth:`decorate` / :meth:`__call__` (the decorator),
    - the mode context managers: :meth:`mode_context`, :meth:`no_cache`, :meth:`read_only`, :meth:`write_only`,
    - :meth:`stats_context`,
    - the maintenance facade: :meth:`purge`, :meth:`apurge`, :meth:`vacuum`, :meth:`avacuum`, :meth:`get_size`, :meth:`aget_size`,
    - :attr:`policy` and :meth:`get_client` as introspection points.

    The following are **internal steps of :meth:`decorate`, published as attributes only
    so that advanced users can compose programmatic caching without the decorator**:
    :meth:`exec`, :meth:`aexec`, :meth:`make_bound`, :meth:`prepare`, :meth:`serialize`,
    :meth:`deserialize`. Their signatures may change in any release **without a
    deprecation cycle** — do not build on them expecting stability. (The same caveat
    applies to methods of :class:`~redis_func_cache.policies.Policy` that take an
    adapter or raw key names.)

    .. versionadded:: 1.1
        The stability boundary is declared in documentation; no name was renamed.
    """

    def __init__(
        self,
        name: str,
        policy: Policy = lru_t_policy,
        *,
        client: ClientT | None = None,
        factory: Callable[[], ClientT] | None = None,
        maxsize: int = DEFAULT_MAXSIZE,
        ttl: int = DEFAULT_TTL,
        update_ttl: bool = True,
        ignore_backend_errors: bool = False,
        prefix: str = DEFAULT_PREFIX,
        serializer: SerializerSetterValueT = "json",
        handler: HandlerProtocol | AsyncHandlerProtocol | None = None,
    ):
        """Initializes the Cache instance with the given parameters.

        Args:
            name: The name of the cache manager.

                It is assigned to property :attr:`name`.

            policy: A pre-instantiated :class:`Policy` instance to use for
                    eviction and key/hash calculation.

                    Defaults to ``lru_t_policy`` (LRU-T: timestamp-scored pseudo
                    LRU, single key pair). Note that its eviction ordering is
                    second-granular — writes within the same second are evicted
                    in arbitrary order.

                    Policies are stateless: the key namespace (``prefix`` and
                    ``name``) is passed to the policy's methods at every call,
                    so the instance is stored as-is — never copied, never bound.
                    Built-in preset instances (``lru_policy``, ...) are safe to
                    share across any number of caches.

                .. versionchanged:: 0.7
                    The ``policy`` argument now accepts a pre-instantiated policy instance, **NOT a class**.

                .. versionchanged:: 1.0
                    The policy is no longer copied or namespace-bound; policies
                    are stateless and preset instances are shareable.

                .. versionchanged:: 1.0
                    The argument became optional, defaulting to ``lru_t_policy``.

            client: Optional Redis client instance to use.

                This argument may be an already-created client instance (for
                simple scripts/tests), or ``None`` when a ``factory`` is supplied.

                A client of any supported family (:mod:`redis`, :mod:`valkey`,
                :mod:`glide` / :mod:`glide_sync`), standalone or cluster,
                synchronous or asynchronous. Its nature decides which execution
                paths are usable: sync methods (:meth:`cache`, :meth:`purge`, ...)
                need a synchronous client, async ones (:meth:`acache`,
                :meth:`apurge`, ...) an asynchronous client.

                .. versionchanged:: 0.7
                    Prefer providing a ``factory`` for concurrent/production use;
                    use ``client`` only for simple cases.

            factory: Optional callable that returns a client instance.

                A client of any supported family, of either nature — the same
                type :paramref:`client` takes. It fixes the cache's client
                type: :meth:`get_client` returns exactly what the factory
                produces.

                If provided, the callable will be invoked every time :meth:`get_client`
                is called or the cache instance requires a redis client internally.

                Caution:
                    The factory should return lightweight wrappers around a **shared
                    connection pool** (e.g. ``redis.Redis.from_pool(pool)``), and every
                    client it produces must address the same logical Redis dataset.
                    Creating a brand-new connection per call leaks connections, and
                    rotating servers silently scatters cache keys and maintenance
                    operations across servers. Clients returned by the factory must
                    be hashable and weakly referenceable: Lua script invocation state
                    is cached per client instance.

                .. versionadded:: 0.7

            maxsize: The maximum size of the cache.

                - If ``None`` or not provided, the default is :data:`.DEFAULT_MAXSIZE`.
                - Zero or negative values will cause a :class:`ValueError`.

                Assigned to property :attr:`maxsize`.

            ttl: The time-to-live (in seconds) for the whole cache data structures on Redis backend.

                - If ``None`` or not provided, the default is :data:`.DEFAULT_TTL`.
                - Zero or negative values will cause a :class:`ValueError`.

                Assigned to property :attr:`ttl`.

            update_ttl: Whether to update the TTL of the whole cache data structures on Redis backend when they are accessed.

                - When ``True`` (default), accessing a cached item will reset its TTL.
                - When ``False``, accessing a cached item will not update its TTL.

                Assigned to property :attr:`update_ttl`.

                .. versionadded:: 0.5

            ignore_backend_errors: Whether to ignore backend errors (any of :data:`redis_func_cache.adapters.CLIENT_ERRORS`, e.g. :class:`redis.RedisError` or :class:`valkey.exceptions.ValkeyError`) raised when reading from or writing to the redis server/cluster.

                - When ``False`` (default), the error is re-raised to the caller of the decorated function.
                - When ``True``, the error is logged and recorded in :attr:`Stats.err`, and the cache degrades gracefully:

                  - a read error is treated as a cache miss, and the user function executes as usual;
                  - a write error is discarded, and the user function's return value is still returned, just not cached.

                Assigned to property :attr:`ignore_backend_errors`.

                .. versionadded:: 1.0

            prefix: The prefix for cache keys.

                If not provided, the default is :data:`.DEFAULT_PREFIX`.

                Assigned to property :attr:`prefix`.

            serializer: Optional serialize/deserialize name or function pair for return value of what decorated.

                The decorated function‘s return value is serialized to string or bytes then stored in Redis when cached, deserialized to a Python object when retrieved.

                If not provided, the cache will use :func:`json.dumps` and :func:`json.loads`.

                - It could be a string, and must be one of the following:

                  - ``"json"``: Use :func:`json.dumps` and :func:`json.loads`
                  - ``"pickle"``: Use :func:`pickle.dumps` and :func:`pickle.loads`
                  - ``"dill"``: Use :func:`dill.dumps` and :func:`dill.loads`. Only available when `dill <https://pypi.org/project/dill/>`_ is installed.
                  - ``"bson"``: Use :func:`bson.decode` and :func:`bson.encode`. Only available when `pymongo <https://pypi.org/project/pymongo/>`_ is installed.
                  - ``"msgpack"``: Use :func:`msgpack.packb` and :func:`msgpack.unpackb`. Only available when :mod:`msgpack` is installed.
                  - ``"cbor"``: Use :func:`cbor2.dumps` and :func:`cbor2.loads`. Only available when `cbor2 <https://pypi.org/project/cbor2/>`_ is installed.
                  - ``"yaml"``: Use ``yaml.dump`` and ``yaml.load``. Only available when `PyYAML <https://pypi.org/project/PyYAML/>`_ is installed.
                  - ``"cloudpickle"``: Use :func:`cloudpickle.dumps` and :func:`pickle.loads`. Only available when `cloudpickle <https://pypi.org/project/cloudpickle/>`_ is installed.

                - Or it could be **a PAIR of callbacks**, the first one is used to serialize return value, the second one is used to deserialize return value.

                  Here is an example of first(serialize) callback::

                      def my_serializer(value):
                          return msgpack.packb(value, use_bin_type=True)

                  And and example of second(deserialize) callback::

                      def my_deserializer(data):
                          return msgpack.unpackb(data, raw=False)

                  We can then pass the two callbacks to ``serializer`` parameter::

                      my_cache = RedisFuncCache(
                          __name__,
                          client=client,
                          # here pass two callbacks to serializer
                          serializer=(my_serializer, my_deserializer),
                      )

                This argument is assigned to property :attr:`serializer`.

            handler: Optional handler wrapping the four serialization boundaries.

                See :class:`~redis_func_cache.handler.HandlerProtocol` for the method set, return conventions, and sync/async rules.

                .. versionadded:: 1.0

        Attributes:
            __call__: Equivalent to the :meth:`decorate` method.
        """
        self._logger = getLogger(f"{__name__}.{self.__class__.__name__}")
        self.name = name
        self.prefix = prefix
        self.maxsize = maxsize
        self.ttl = ttl
        self.update_ttl = update_ttl
        self.ignore_backend_errors = ignore_backend_errors
        # Only accept a policy instance. Policies are stateless: the key
        # namespace is passed to policy methods per call, so the instance is
        # stored as-is and built-in presets can be shared across caches.
        if not isinstance(policy, Policy):
            raise TypeError("policy must be an instance of Policy")
        self._policy = policy
        # Accept both a concrete client instance and an optional factory.
        # Prefer `factory` when present.
        self._client_instance: ClientT | None = None
        self._client_factory: Callable[[], ClientT] | None = None
        # explicit factory parameter overrides instance when present
        if factory is not None:
            if not callable(factory):
                raise TypeError("`factory` must be a callable")
            self._client_factory = factory
        elif client is not None:  # pragma: no cover
            self._client_instance = client
        else:
            raise RuntimeError("Either `client` or `factory` must be provided.")
        # Adapters owned by this cache (fixed-client mode only). The cache is
        # the adapter's owner: it holds it for the lifetime of its client, so
        # creation happens once per nature instead of per operation, and no
        # module-level registry keeps adapters (and through them, clients)
        # alive behind the user's back. Factory mode never caches: every call
        # may receive a different client.
        self._sync_adapter: SyncAdapter | None = None
        self._async_adapter: AsyncAdapter | None = None
        # other arguments
        self.serializer = serializer
        self._handler = handler
        self._mode: ContextVar[Mode] = ContextVar("mode", default=DEFAULT_MODE)
        self._stats: ContextVar[Stats | None] = ContextVar("stats", default=None)

    @property
    def name(self) -> str:
        """The name of the cache instance."""
        return self._name

    @name.setter
    def name(self, value: str):
        value = str(value).strip()
        if not value:
            raise ValueError("name must be a non-empty string")
        _validate_key_fragment("name", value)
        self._name = value

    @property
    def prefix(self) -> str:
        """The prefix for cache keys."""
        return self._prefix

    @prefix.setter
    def prefix(self, value: str):
        value = str(value).strip()
        if not value:
            raise ValueError("prefix must be a non-empty string")
        _validate_key_fragment("prefix", value)
        self._prefix = value

    @property
    def maxsize(self) -> int:
        """The cache's maximum capacity size."""
        return self._maxsize

    @maxsize.setter
    def maxsize(self, value: int):
        if not value > 0:
            raise ValueError("maxsize must be a greater than 0")
        self._maxsize = int(value)

    @property
    def ttl(self) -> int:
        """The time-to-live (in seconds) of the whole cache structure."""
        return self._ttl

    @ttl.setter
    def ttl(self, value: int):
        if not value > 0:
            raise ValueError("ttl must be a greater than 0")
        self._ttl = int(value)

    @property
    def update_ttl(self) -> bool:
        """Whether to update the TTL of whole cache structure each time accessed."""
        return self._update_ttl

    @update_ttl.setter
    def update_ttl(self, value: bool):
        self._update_ttl = bool(value)

    @property
    def ignore_backend_errors(self) -> bool:
        return self._ignore_backend_errors

    @ignore_backend_errors.setter
    def ignore_backend_errors(self, value: bool):
        self._ignore_backend_errors = bool(value)

    @property
    def serializer(self) -> SerializerPairT:
        """The serializer and deserializer pair used by the cache.

        This property returns a :class:`tuple` of two :term:`callable` objects:

        #. The first :term:`callable` is the serializer, which converts data into a storable format.
        #. The second :term:`callable` is the deserializer, which reconstructs the original data from the stored format.

        These are used to serialize and deserialize the return values of decorated functions.
        """
        return (self._serializer, self._deserializer)

    @serializer.setter
    def serializer(self, value: SerializerSetterValueT):
        if isinstance(value, str):
            try:
                self._serializer, self._deserializer = _serializers[value]
            except KeyError:
                raise ValueError(f"Unknown serializer: {value}")
        elif (
            isinstance(value, Sequence)
            and not isinstance(value, (bytes, bytearray, str))
            and len(value) == 2
            and all(callable(x) for x in value)
        ):
            self._serializer, self._deserializer = value
        else:
            raise ValueError("serializer must be a string or a sequence type of a pair of callable objects")

    @property
    def policy(self) -> Policy:
        """Instance of the caching policy.

        Note:
            Policies are stateless — the returned instance is exactly the one
            passed to the constructor, and may be shared with other caches.
        """
        return self._policy

    def get_client(self) -> ClientT:
        """Get the redis client instance used in the cache.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.

        Returns:
            The redis client instance used in the cache.

                - If a redis client instance was passed to the cache constructor, it will be returned.
                - If a `factory` callable was provided to the constructor, the factory will be invoked and its result returned.

        Caution:
            When using the factory pattern (providing a ``factory`` callable), the factory function will be **invoked every time** when this method is called.

        .. versionadded:: 0.5
        """
        # Prefer factory when available (recommended for concurrent use).
        if self._client_factory:
            return self._client_factory()
        if self._client_instance:
            return self._client_instance
        raise RuntimeError("No redis client or factory provided.")

    def _create_sync_adapter(self, client: Client | None = None) -> SyncAdapter:
        """Return the synchronous adapter for the client to work with.

        Args:
            client: The client to build the adapter for, or :data:`None` to
                use the cache's own client (from :meth:`get_client`).

        Fixed-client mode creates the adapter once and caches it on the cache
        — the cache owns it for the lifetime of its client. Factory mode
        never caches: every call may receive a different client, so each call
        builds fresh. Maintenance methods may still pass a foreign client,
        which is built per call as well.
        """
        if client is None and self._client_instance is not None:
            if self._sync_adapter is None:
                self._sync_adapter = create_sync_adapter(self._client_instance)
            return self._sync_adapter
        return create_sync_adapter(self.get_client() if client is None else client)

    def _create_async_adapter(self, client: Client | None = None) -> AsyncAdapter:
        """Async counterpart of :meth:`_create_sync_adapter`; see it for the caching semantics."""
        if client is None and self._client_instance is not None:
            if self._async_adapter is None:
                self._async_adapter = create_async_adapter(self._client_instance)
            return self._async_adapter
        return create_async_adapter(self.get_client() if client is None else client)

    def serialize(self, value: Any, serializer: SerializerT | None = None) -> bytes:
        """Serialize the return value of the decorated function.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.

        The decorated function's return value is serialized to string or bytes and then stored in Redis when cached, and deserialized back to a Python object when retrieved.

        Args:
            value: The value to be serialized.
            serializer: A custom serializer function. Defaults to :data:`None`, which means the class's default serializer will be used.

        Returns:
            The serialized value.
        """
        if serializer:
            return serializer(value)
        return self._serializer(value)

    def deserialize(self, data: Encoded, deserializer: DeserializerT | None = None) -> Any:
        """Deserialize the return value of the decorated function.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.

        Args:
            data: The serialized data to be deserialized.
            deserializer: A custom deserializer function. Defaults to :data:`None`, which means the class's default deserializer will be used.

        Returns:
            The deserialized value.
        """
        if deserializer:
            return deserializer(data)
        return self._deserializer(data)

    @classmethod
    def make_bound(
        cls,
        user_func: Callable,
        user_args: tuple[Any, ...],
        user_kwds: dict[str, Any],
        excludes: Sequence[str] | None = None,
        excludes_positional: Sequence[int] | None = None,
    ) -> BoundArguments | None:
        """Build the bound arguments whose values take part in the hash computation.

        Both filters apply to ``signature(user_func).bind(*user_args, **user_kwds)``;
        they are independent and their effect is a union.

        - ``excludes`` matches named parameters (including positional-only and
          keyword-only ones) and, since the ``**kwargs`` catch-all receives names
          outside the signature, also keys collected by it. The catch-all
          parameters themselves (``*args`` / ``**kwargs``) cannot be excluded as
          a whole — that would collapse every call onto one hash — and raise
          :class:`TypeError`.
        - ``excludes_positional`` indexes the expanded positional stream
          (``bound.args``): the positional slots actually bound (regardless of
          being passed by position or by keyword) plus the elements of a
          ``*args`` catch-all. Keyword-only parameters never occupy an index.
          An out-of-range index raises :class:`TypeError`.

        Returns :data:`None` when no filter is requested, so functions without
        ``excludes`` keep using all arguments.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.
        """
        if not excludes and not excludes_positional:
            return None
        sig = signature(user_func)
        bound = sig.bind(*user_args, **user_kwds)
        arguments = bound.arguments
        if excludes_positional:
            positional_kinds = (
                Parameter.POSITIONAL_ONLY,
                Parameter.POSITIONAL_OR_KEYWORD,
                Parameter.VAR_POSITIONAL,
            )
            # Descending order: each deletion removes exactly one slot, so
            # smaller indices keep pointing at the same values.
            for index in sorted(set(excludes_positional), reverse=True):
                offset = 0
                for param in sig.parameters.values():
                    if param.kind not in positional_kinds:
                        continue
                    if param.kind is Parameter.VAR_POSITIONAL:
                        values = arguments.get(param.name, ())
                        count = len(values)
                        if offset <= index < offset + count:
                            element = index - offset
                            arguments[param.name] = values[:element] + values[element + 1 :]
                            break
                        offset += count
                    elif param.name in arguments:
                        if index == offset:
                            del arguments[param.name]
                            break
                        offset += 1
                else:
                    raise TypeError(
                        f"excludes_positional index {index} is out of range for the signature of {user_func!r}"
                    )
        if excludes:
            catch_alls = {
                param.name
                for param in sig.parameters.values()
                if param.kind in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
            }
            var_keyword = next((p.name for p in sig.parameters.values() if p.kind is Parameter.VAR_KEYWORD), None)
            for name in excludes:
                if name in catch_alls:
                    raise TypeError(
                        f"Cannot exclude the catch-all parameter {name!r} as a whole; "
                        "exclude individual values via excludes_positional instead."
                    )
                if name in arguments:
                    del arguments[name]
                elif var_keyword is not None and name in arguments.get(var_keyword, ()):
                    del arguments[var_keyword][name]
        return bound

    def prepare(
        self,
        user_function: Callable,
        args: tuple[Any, ...],
        kwds: dict[str, Any],
    ) -> tuple[tuple[Key, Key], HashValue]:
        """Compute the ``(key pair, hash value)`` locating this call in the cache.

        Used for the handler context; the same identity is passed to the
        policy's get/put call via ``located`` so it is computed exactly once
        per invocation.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.
        """
        return self._policy.locate(self.prefix, self.name, user_function, args, kwds)

    def exec(
        self,
        user_function: Callable,
        user_args: tuple[Any, ...],
        user_kwds: dict[str, Any],
        serialize_func: SerializerT | None = None,
        deserialize_func: DeserializerT | None = None,
        bound: BoundArguments | None = None,
        field_ttl: int = 0,
        ignore_backend_errors: bool | None = None,
        handler: HandlerProtocol | AsyncHandlerProtocol | None = None,
        **options,
    ) -> Any:
        """Execute the given user function with the provided arguments.

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.
            This is the sync execution pipeline behind :meth:`decorate`; callers
            must assemble the arguments exactly as its wrapper does.

        Args:
            user_function: The user function to execute.
            user_args: Positional arguments to pass to the user function.
            user_kwds: Keyword arguments to pass to the user function.
            serialize_func: Custom serializer passed from :meth:`decorate`.
            deserialize_func: Custom deserializer passed from :meth:`decorate`.

            bound: Filtered bound arguments which will be used by the policy of the cache.

                - If it is provided, the policy will only use the filtered arguments to calculate the cache key and hash value.
                - If it is not provided, the policy will use all arguments to calculate the cache key and hash value.

            field_ttl: Time-to-live (in seconds) for the cached field.

            ignore_backend_errors: Whether to ignore backend errors (any of :data:`redis_func_cache.adapters.CLIENT_ERRORS`, e.g. :class:`redis.RedisError` or :class:`valkey.exceptions.ValkeyError`) raised when reading from or writing to the redis backend.

                - When :data:`None` (default), fall back to the instance-level :attr:`ignore_backend_errors` setting.
                - When ``False``, the error is re-raised to the caller.
                - When ``True``, the error is logged and recorded in :attr:`Stats.err`, and the cache degrades gracefully.

                .. versionadded:: 1.0

            handler: Optional handler overriding the instance-level handler for this call.

                - When :data:`None` (default), the instance-level handler is used.
                - See :class:`~redis_func_cache.handler.HandlerProtocol`.

            options: Additional options from :meth:`decorate`'s `**kwargs`.

        Returns:
            The cached return value if it exists in the cache; otherwise, the direct return value of the user function.

        Notes:
            This method first calls :meth:`get` to attempt retrieving a cached result before executing the ``user_function``.
            If no cached result is found, it executes the ``user_function``, then calls :meth:`put` to store the result in the cache.
        """
        mode = self._mode.get()
        stats = self._stats.get()
        if ignore_backend_errors is None:
            ignore_backend_errors = self.ignore_backend_errors
        adapter = self._create_sync_adapter()
        if stats:
            stats.count += 1
        handler = self._handler if handler is None else handler
        # A sync cache only ever invokes the sync handler surface; narrowing
        # here mirrors the sync-client requirement enforced by the adapter.
        handler = cast("HandlerProtocol", handler)
        # Effective arguments: the ones the key/hash are computed from, also
        # exposed to handlers so references built from them stay consistent.
        args, kwds = (bound.args, bound.kwargs) if bound else (user_args, user_kwds)
        keys, hash_value = self.prepare(user_function, args, kwds)
        ctx = HandlerContext(keys=keys, hash_value=hash_value, func=user_function, args=args, kwds=kwds)
        # Only attempt to get from cache if mode has READ flag
        if mode.read:
            try:
                cached = self._policy.get(
                    adapter,
                    self.prefix,
                    self.name,
                    user_function,
                    args,
                    kwds,
                    update_ttl=self.update_ttl,
                    ttl=self.ttl,
                    options=options,
                    located=(keys, hash_value),
                )
            except CLIENT_ERRORS as error:
                if stats:
                    stats.err += 1
                if ignore_backend_errors:
                    self._logger.error("exec backend error: %s", error)
                else:
                    raise
            else:
                if stats:
                    stats.read += 1
                if cached is None:
                    if stats:
                        stats.miss += 1
                else:
                    if stats:
                        stats.hit += 1
                    # --- before_deserialize ---
                    # Returns (handled, value). value always replaces cached.
                    # handled=True: value is the final result — skip the library
                    # deserialization AND after_deserialize.
                    # handled=False: value is the new bytes; keep deserializing.
                    if handler is not None:
                        handled, cached = handler.before_deserialize(cached, ctx=ctx)
                        if handled:
                            return cached
                    cache_retval = self.deserialize(cached, deserialize_func)
                    # --- after_deserialize ---
                    # Returns the replacement value directly; no handled flag
                    # since no library default step remains to skip.
                    if handler is not None:
                        cache_retval = handler.after_deserialize(cache_retval, ctx=ctx)
                    return cache_retval
        # Only attempt to execute if mode has not NO_EXEC flag
        if not mode.execute:
            raise CacheMissError("The cache does not hit and function will not execute")
        exec_retval = user_function(*user_args, **user_kwds)
        if stats:
            stats.exec += 1
        # Only put to cache if mode has WRITE flag
        if mode.write:
            # --- before_serialize ---
            # Returns (handled, value). value replaces the value to serialize,
            # but never affects exec_retval.
            # handled=True: the handler owns everything after this boundary —
            # value must be bytes/str and is written as-is; after_serialize is
            # skipped (no library-produced bytes remain to post-process).
            # handled=False: value is the new Python object; keep serializing.
            if handler is not None:
                handled, value = handler.before_serialize(exec_retval, ctx=ctx)
            else:
                handled, value = False, exec_retval
            if handled:
                user_retval_serialized = cast(Encodable, value)
            else:
                user_retval_serialized = self.serialize(value, serialize_func)
                # --- after_serialize ---
                # Returns the replacement value directly; no handled flag since
                # no library default step remains to skip.
                if handler is not None:
                    user_retval_serialized = cast(Encodable, handler.after_serialize(user_retval_serialized, ctx=ctx))
            try:
                self._policy.put(
                    adapter,
                    self.prefix,
                    self.name,
                    user_function,
                    args,
                    kwds,
                    value=user_retval_serialized,
                    maxsize=self.maxsize,
                    update_ttl=self.update_ttl,
                    ttl=self.ttl,
                    field_ttl=0 if field_ttl is None else field_ttl,
                    options=options,
                    located=(keys, hash_value),
                )
            except CLIENT_ERRORS as error:
                if stats:
                    stats.err += 1
                if ignore_backend_errors:
                    self._logger.error("exec backend error: %s", error)
                else:
                    raise
            else:
                if stats:
                    stats.write += 1
        return exec_retval

    async def aexec(
        self,
        user_function: Callable[..., Coroutine],
        user_args: tuple[Any, ...],
        user_kwds: dict[str, Any],
        serialize_func: SerializerT | None = None,
        deserialize_func: DeserializerT | None = None,
        bound: BoundArguments | None = None,
        field_ttl: int = 0,
        ignore_backend_errors: bool | None = None,
        handler: HandlerProtocol | AsyncHandlerProtocol | None = None,
        **options,
    ) -> Any:
        """Asynchronous version of :meth:`.exec`

        .. admonition:: Internal
            :class: warning

            No stability guarantee; the signature may change without deprecation.
        """
        mode = self._mode.get()
        stats = self._stats.get()
        if ignore_backend_errors is None:
            ignore_backend_errors = self.ignore_backend_errors
        adapter = self._create_async_adapter()
        if stats:
            stats.count += 1
        handler = handler if handler is not None else self._handler
        # An async cache only ever invokes the async handler surface; narrowing
        # here mirrors the async-client requirement enforced by the adapter.
        handler = cast("AsyncHandlerProtocol", handler)
        # Effective arguments: the ones the key/hash are computed from, also
        # exposed to handlers so references built from them stay consistent.
        args, kwds = (bound.args, bound.kwargs) if bound else (user_args, user_kwds)
        keys, hash_value = self.prepare(user_function, args, kwds)
        ctx = HandlerContext(keys=keys, hash_value=hash_value, func=user_function, args=args, kwds=kwds)
        # Only attempt to get from cache if mode has READ flag
        if mode.read:
            try:
                cached = await self._policy.aget(
                    adapter,
                    self.prefix,
                    self.name,
                    user_function,
                    args,
                    kwds,
                    update_ttl=self.update_ttl,
                    ttl=self.ttl,
                    options=options,
                    located=(keys, hash_value),
                )
            except CLIENT_ERRORS as error:
                if stats:
                    stats.err += 1
                if ignore_backend_errors:
                    self._logger.error("aexec backend error: %s", error)
                else:
                    raise
            else:
                if stats:
                    stats.read += 1
                if cached is None:
                    if stats:
                        stats.miss += 1
                else:
                    if stats:
                        stats.hit += 1
                    # --- before_deserialize ---
                    # Returns (handled, value). value always replaces cached.
                    # handled=True: value is the final result — skip the library
                    # deserialization AND after_deserialize.
                    # handled=False: value is the new bytes; keep deserializing.
                    if handler is not None:
                        handled, cached = await handler.before_deserialize(cached, ctx=ctx)
                        if handled:
                            return cached
                    cache_retval = self.deserialize(cached, deserialize_func)
                    # --- after_deserialize ---
                    # Returns the replacement value directly; no handled flag
                    # since no library default step remains to skip.
                    if handler is not None:
                        cache_retval = await handler.after_deserialize(cache_retval, ctx=ctx)
                    return cache_retval
        # Only attempt to execute if mode has not NO_EXEC flag
        if not mode.execute:
            raise CacheMissError("The cache does not hit and function will not execute")
        user_retval = await user_function(*user_args, **user_kwds)
        if stats:
            stats.exec += 1
        # Only put to cache if mode has WRITE flag
        if mode.write:
            # --- before_serialize ---
            # Returns (handled, value). value replaces the value to serialize,
            # but never affects user_retval.
            # handled=True: the handler owns everything after this boundary —
            # value must be bytes/str and is written as-is; after_serialize is
            # skipped (no library-produced bytes remain to post-process).
            # handled=False: value is the new Python object; keep serializing.
            if handler is not None:
                handled, value = await handler.before_serialize(user_retval, ctx=ctx)
            else:
                handled, value = False, user_retval
            if handled:
                user_retval_serialized = cast(Encodable, value)
            else:
                user_retval_serialized = self.serialize(value, serialize_func)
                # --- after_serialize ---
                # Returns the replacement value directly; no handled flag since
                # no library default step remains to skip.
                if handler is not None:
                    user_retval_serialized = cast(
                        Encodable, await handler.after_serialize(user_retval_serialized, ctx=ctx)
                    )
            try:
                await self._policy.aput(
                    adapter,
                    self.prefix,
                    self.name,
                    user_function,
                    args,
                    kwds,
                    value=user_retval_serialized,
                    maxsize=self.maxsize,
                    update_ttl=self.update_ttl,
                    ttl=self.ttl,
                    field_ttl=0 if field_ttl is None else field_ttl,
                    options=options,
                    located=(keys, hash_value),
                )
            except CLIENT_ERRORS as error:
                if stats:
                    stats.err += 1
                if ignore_backend_errors:
                    self._logger.error("aexec backend error: %s", error)
                else:
                    raise
            else:
                if stats:
                    stats.write += 1
        return user_retval

    def decorate(
        self,
        user_function: CallableT | None = None,
        /,
        *,
        serializer: SerializerSetterValueT | None = None,
        ttl: int | None = None,
        ignore_backend_errors: bool | None = None,
        handler: HandlerProtocol | AsyncHandlerProtocol | None = None,
        excludes: Sequence[str] | None = None,
        excludes_positional: Sequence[int] | None = None,
        **options,
    ) -> CallableT:
        """Decorate the given function with caching.

        Args:
            user_function: The function to be decorated.

            serializer: serialize/deserialize for the return value.

                Serializer/deserializer name or function pair for the decorated function's return value.
                The decorated function's return value is serialized to string or bytes and then stored in Redis when cached, and deserialized back to a Python object when retrieved.

                It accepts either:

                - A string key mapping to predefined serializers (like ``"yaml"``, ``"json"``)
                - A tuple of (`serialize_func`, `deserialize_func`) functions

                Note:
                    If assigned, it overwrite the :attr:`serializer` property of the cache instance on, and only affect the currently decorated function.

            ttl: The time-to-live (in seconds) for a single invocation's result cache.

                Note:
                    This parameter specifies the expiration time for a single invocation result inside the cached structures, not for the entire cache.

                Caution:
                    This expiration mechanism relies on `Redis Hashes Field expiration <https://redis.io/docs/latest/develop/data-types/hashes/#field-expiration)>`_, which requires Redis 7.4 or above.
                    Expiration only applies to the `HASH` field (the cached return value), and does **not** reduce the total number of items in the cache when a field expires.

                    Typically, the cached return value in the `HASH` portion is automatically released after expiration.
                    However, the corresponding hash key in the `ZSET` portion is **not** removed automatically.
                    Instead, it is only "lazily" cleaned up when accessed, or removed by the eviction policy when a new value is added.
                    During this period, the `ZSET` portion continues to occupy memory, and the reported number of cache items does not decrease.
                    Use :meth:`vacuum` to remove such stale members explicitly.

                .. versionadded:: 0.5

            ignore_backend_errors: Whether to ignore backend errors (any of :data:`redis_func_cache.adapters.CLIENT_ERRORS`, e.g. :class:`redis.RedisError` or :class:`valkey.exceptions.ValkeyError`) raised when reading from or writing to the redis backend.

                - When :data:`None` (default), fall back to the instance-level :attr:`ignore_backend_errors` setting.
                - When ``False``, the error is re-raised to the caller.
                - When ``True``, the error is logged and recorded in :attr:`Stats.err`, and the cache degrades gracefully.

                .. versionadded:: 1.0

            handler: Optional handler for the decorated function, overriding the instance-level handler.

                - When :data:`None` (default), the instance-level handler is used.
                - See :class:`~redis_func_cache.handler.HandlerProtocol` for the
                  method set, return conventions, and sync/async rules.

                .. versionadded:: 1.0

            excludes: Optional sequence of parameter names specifying keyword arguments to exclude from cache key generation.

                Example:

                    ::

                        @cache(excludes=["session", "token"])
                        def update_user(user_id: int, session: Session, token: str) -> None: ...

                .. versionadded:: 0.5


            excludes_positional: Optional sequence of indices specifying positional arguments to exclude from cache key generation.

                Example:

                    ::

                        @cache(excludes_positional=[1, 2])
                        def update_user(user_id: int, session: Session, token: str) -> None: ...

            options: Additional options passed to :meth:`exec`, they will encoded to json, then pass to redis lua script.

                .. versionadded:: 0.5

            cost: Per-function miss cost for the GDSF policies (positive, finite; float-coerced).
                Defaults to 1.0 when absent; ignored by other policies.

                .. versionadded:: 1.0

            reject_p: Probability of rejecting a new insertion for the ``lru_tr_*`` policies, within ``[0, 1]``.
                Overrides the value baked into the scripts instance.

                .. versionadded:: 1.0

        This method is equivalent to :attr:`__call__`.

        Example:
            Once we create a cache instance::

                from redis_func_cache import RedisFuncCache

                cache = RedisFuncCache("my_cache", MyPolicy(), client=client)

            We can use it as a decorator, either the instance itself or the :meth:`decorate` method, with or without parentheses::

                @cache
                def my_func(a, b):
                    return a + b

            or::

                @cache()
                def my_func(a, b):
                    return a + b

            or::

                @cache.decorate
                def my_func(a, b):
                    return a + b

            or::

                @cache.decorate()
                def my_func(a, b):
                    return a + b


            or::

                @cache(serializer=(lambda x: yaml.safe_dump(x), lambda y: yaml.safe_load(y)))
                def my_func(a, b):
                    return a + b

            or::

                @cache.decorate(serializer="yaml")
                def my_func(a, b):
                    return a + b
        """
        serialize_func: SerializerT | None = None
        deserialize_func: DeserializerT | None = None
        if isinstance(serializer, str):
            try:
                serialize_func, deserialize_func = _serializers[serializer]
            except KeyError:
                raise ValueError(f"Unknown serializer: {serializer}")
        elif serializer is not None:
            serialize_func, deserialize_func = serializer
        field_ttl = 0 if ttl is None else int(ttl)
        if field_ttl < 0:
            raise ValueError("ttl must be a non-negative integer")

        def decorator(user_func: CallableT) -> CallableT:
            if is_staticmethod := isinstance(user_func, staticmethod):
                wrapped_func = user_func.__func__
            else:
                wrapped_func = user_func
            if not callable(wrapped_func):
                raise TypeError("Can not decorate a non-callable object.")

            if iscoroutinefunction(wrapped_func):

                @wraps(wrapped_func)
                async def awrapper(*user_args, **user_kwargs):
                    bound = self.make_bound(wrapped_func, user_args, user_kwargs, excludes, excludes_positional)
                    return await self.aexec(
                        wrapped_func,
                        user_args,
                        user_kwargs,
                        serialize_func,
                        deserialize_func,
                        bound,
                        field_ttl,
                        ignore_backend_errors,
                        handler,
                        **options,
                    )

                decorated = awrapper
            else:

                @wraps(wrapped_func)
                def wrapper(*user_args, **user_kwargs):
                    bound = self.make_bound(wrapped_func, user_args, user_kwargs, excludes, excludes_positional)
                    return self.exec(
                        wrapped_func,
                        user_args,
                        user_kwargs,
                        serialize_func,
                        deserialize_func,
                        bound,
                        field_ttl,
                        ignore_backend_errors,
                        handler,
                        **options,
                    )

                decorated = wrapper

            if is_staticmethod:
                return cast(CallableT, staticmethod(decorated))
            return cast(CallableT, decorated)

        if user_function is None:
            return cast(CallableT, decorator)
        return cast(CallableT, decorator(user_function))

    __call__ = decorate

    @property
    def mode(self) -> Mode:
        """The active cache mode of the current context.

        The mode is contextual (a
        [ContextVar](https://docs.python.org/3/library/contextvars.html#contextvars.ContextVar)):
        each thread and each async task maintains its own independent active
        mode, so reading this property never interferes with other contexts.

        :class:`Mode` is frozen — the returned value can be held and shared
        freely, and a variant is built with :func:`dataclasses.replace` or a
        literal constructor call. To activate a mode, use :meth:`mode_context`
        (or one of its convenience wrappers :meth:`no_cache`, :meth:`read_only`
        and :meth:`write_only`); the context manager restores the previous mode
        on exit.

        Example:

            ::

                with cache.mode_context(replace(cache.mode, write=False)):
                    ...  # reads allowed, writes silently skipped

        .. versionadded:: 2.0
            Replaces ``get_mode()``.
        """
        return self._mode.get()

    @contextmanager
    def mode_context(self, mode: Mode) -> Generator[Mode]:
        """A context manager to control cache behavior.

        This context manager allows you to temporarily change cache mode flags.
        It's useful for temporarily disabling specific cache capabilities (e.g., disabling cache writes while keeping reads enabled).

        The context manager is thread local and thread safe.

        Args:
            mode(Mode): The cache mode to use within the context.

        Example:

            ::

                @cache
                def func(): ...


                with cache.mode_context(replace(cache.mode, write=False)):
                    result = func()  # will be executed without cache write

        .. versionadded:: 0.5
        """
        token = self._mode.set(mode)
        try:
            yield mode
        finally:
            self._mode.reset(token)

    @contextmanager
    def no_cache(self) -> Generator[Mode]:
        """A context manager who disables the cache read and write temporarily.

        This will disable the cache read and write, as if there is no cache.

        Example:

            ::

                @cache
                def func(): ...


                with cache.no_cache():
                    result = func()  # will be executed without cache ability

        .. versionchanged:: 1.0
            Renamed from ``disable_rw``.
        """
        mode = replace(self._mode.get(), read=False, write=False)
        with self.mode_context(mode) as x:
            yield x

    @contextmanager
    def read_only(self) -> Generator[Mode]:
        """A context manager that only reads from cache but does not write to cache.

        It doesn't execute the function if the cache was hit.

        A :class:`CacheMissError` will be raised if the cache was missed in readonly mode.

        Example:

            ::

                @cache
                def func(): ...


                with cache.read_only():
                    # The result is read from cache; if the cache was missed,
                    # `func()` is NOT executed and CacheMissError is raised.
                    result = func()

        .. versionchanged:: 1.0
            The function is no longer executed on a cache miss; instead,
            :class:`CacheMissError` is raised (``exec`` is now ``False``).

        .. versionadded:: 0.5
        """
        mode = replace(self._mode.get(), read=True, write=False, execute=False)
        with self.mode_context(mode) as x:
            yield x

    @contextmanager
    def write_only(self) -> Generator[Mode]:
        """A context manager that bypasses cache retrieval but still writes the result to cache.

        Example:

            ::

                @cache
                def func(): ...


                with cache.write_only():
                    # `func()` will be executed and result stored in cache, but not read from cache
                    result = func()

        .. versionadded:: 0.5
        """
        mode = replace(self._mode.get(), read=False, write=True)
        with self.mode_context(mode) as x:
            yield x

    @contextmanager
    def stats_context(self, stats: Stats | None = None) -> Generator[Stats]:
        """A context manager that yields a :class:`Stats` object.

        Args:
            stats(Stats): The initial object to make the statistics. If ``None``, a new ``stats`` object will be created.

        .. versionadded:: 0.5
        """
        if stats is None:
            stats = Stats()
        token = self._stats.set(stats)
        try:
            yield stats
        finally:
            self._stats.reset(token)

    def purge(self, batch_size: int = 500, client: SyncClient | None = None) -> int:
        """Delete every Redis key this cache owns.

        A convenience delegating to :meth:`Policy.purge_all_pairs
        <redis_func_cache.policies.Policy.purge_all_pairs>`, which contains
        the full description.

        Args:
            batch_size: The number of keys per deletion command.
            client: Optional Redis client of the same kind as the cache's
                own (checked statically); obtained from the cache when omitted.

        Returns:
            The number of keys deleted.

        .. versionadded:: 1.0
        """
        adapter = self._create_sync_adapter(client)
        return self._policy.purge_all_pairs(adapter, self.prefix, self.name, batch_size)

    async def apurge(self, batch_size: int = 500, client: AsyncClient | None = None) -> int:
        """Async version of :meth:`purge`.

        .. versionadded:: 1.0
        """
        adapter = self._create_async_adapter(client)
        return await self._policy.apurge_all_pairs(adapter, self.prefix, self.name, batch_size)

    def get_size(self, client: SyncClient | None = None) -> int:
        """Get the number of items in the cache synchronously.

        A convenience delegating to :meth:`Policy.get_size
        <redis_func_cache.policies.Policy.get_size>`, which contains
        the full description.

        Args:
            client: Optional Redis client of the same kind as the cache's
                own (checked statically); obtained from the cache when omitted.

        Returns:
            Number of items in the cache.

        .. versionadded:: 1.0
        """
        adapter = self._create_sync_adapter(client)
        return self._policy.get_size(adapter, self.prefix, self.name)

    async def aget_size(self, client: AsyncClient | None = None) -> int:
        """Async version of :meth:`get_size`.

        .. versionadded:: 1.0
        """
        adapter = self._create_async_adapter(client)
        return await self._policy.aget_size(adapter, self.prefix, self.name)

    def vacuum(self, batch_size: int = 500, client: SyncClient | None = None) -> int:
        """Remove ZSET members whose hash fields have expired ("ghost" entries).

        A convenience delegating to :meth:`Policy.vacuum_all_pairs
        <redis_func_cache.policies.Policy.vacuum_all_pairs>`, which contains
        the full description.

        Args:
            batch_size: The number of members to fetch per scan step.
            client: Optional Redis client of the same kind as the cache's
                own (checked statically); obtained from the cache when omitted.

        Returns:
            The number of ghost entries removed.

        .. versionadded:: 1.0
        """
        adapter = self._create_sync_adapter(client)
        return self._policy.vacuum_all_pairs(adapter, self.prefix, self.name, batch_size)

    async def avacuum(self, batch_size: int = 500, client: AsyncClient | None = None) -> int:
        """Async version of :meth:`vacuum`.

        .. versionadded:: 1.0
        """
        adapter = self._create_async_adapter(client)
        return await self._policy.avacuum_all_pairs(adapter, self.prefix, self.name, batch_size)


@dataclass(frozen=True)
class Mode:
    """A frozen :func:`dataclasses.dataclass` for cache operation mode flags.

    Defines how the cache behaves when executing decorated functions. A
    ``Mode`` is immutable: build a variant with :func:`dataclasses.replace`
    or a literal constructor call instead of mutating an existing one.

    .. versionadded:: 0.5

    .. versionchanged:: 2.0
        Frozen; the ``exec`` flag was renamed to ``execute``.
    """

    read: bool = True
    """Allow reading from cache backend"""
    write: bool = True
    """Allow writing to cache backend"""
    execute: bool = True
    """Allow function execution"""


DEFAULT_MODE = Mode()


@dataclass
class Stats:
    """A :func:`dataclasses.dataclass` for cache operation statistics.

    .. versionadded:: 0.5
    """

    count: int = 0
    """Number of cache operations"""
    read: int = 0
    """Number of read operations"""
    write: int = 0
    """Number of write operations"""
    exec: int = 0
    """Number of function execution operations"""
    miss: int = 0
    """Number of cache misses"""
    hit: int = 0
    """Number of cache hits"""
    err: int = 0
    """Number of errors"""
