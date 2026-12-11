"""Policy: the composition of keying, hashing and scripts dimensions.

A :class:`Policy` is the object a :class:`~redis_func_cache.RedisFuncCache` takes;
it composes the three orthogonal dimensions instead of weaving them through a
multiple-inheritance hierarchy:

- :class:`~redis_func_cache.keying.Keying` — how Redis keys are named
- :class:`~redis_func_cache.hashing.Hasher` — how each call is hashed to a sub-key
- :class:`~redis_func_cache.scripts.Scripts` — which Lua scripts run and what they expect

The policy is the **single entry point from the cache layer**: it computes
hashes and key pairs, invokes the Lua scripts (via the ARGV helpers in
:mod:`~redis_func_cache.scripts`), and owns the cross-key-pair maintenance
operations (``purge_all_pairs`` / ``vacuum_all_pairs`` / ``get_size``). Higher layers never talk
to :attr:`scripts` directly.

IO ownership follows each component's abstraction — Redis IO is *not*
exclusive to the policy:

- :class:`~redis_func_cache.keying.Keying` owns key-lifecycle IO (enumerating
  and deleting the key pairs it names — only it knows the layout);
- the policy owns entry-level IO (get/put/vacuum/size — it must orchestrate
  keying, hasher and scripts);
- :class:`~redis_func_cache.scripts.Scripts` stays pure declaration (script
  names, ARGV builders, cached texts) — it never touches a client or adapter.

Like :class:`~redis_func_cache.keying.Keying`, a policy is **completely
stateless**: it holds no namespace, no client and no cache reference. The key
namespace (``prefix`` / ``name``) is passed to every method that needs it, so
built-in preset instances (``lru_policy``, ``rr_policy``, ...) can be shared
freely across caches and processes — there is never a reason to copy one.

Build a custom policy by composing components::

    from dataclasses import replace

    from redis_func_cache.hashing import JsonMd5Hasher
    from redis_func_cache.keying import SingleKeying
    from redis_func_cache.scripts import LruScripts


    class StableJsonMd5Hasher(JsonMd5Hasher):
        __hash_config__ = replace(JsonMd5Hasher.__hash_config__, use_bytecode=False)


    policy = Policy(SingleKeying("my-lru"), StableJsonMd5Hasher(), LruScripts())
    cache = RedisFuncCache("my-cache", policy, factory=factory)

The built-in policies (``lru_policy``, ``rr_policy``, ...) are preset
:class:`Policy` instances — despite living in the package namespace under
snake_case names, they are objects, not classes.

.. versionchanged:: 1.0
    Replaces the mixin-based ``AbstractPolicy`` class hierarchy. Custom policies
    are now built by composition rather than by subclassing mixins. The policy
    no longer stores the key namespace: ``prefix`` / ``name`` are explicit
    arguments, and preset instances are shareable singletons.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, cast

from ..hashing import Hasher
from ..keying import Keying
from ..scripts import Scripts, build_get_args, build_put_args
from ..typing import Encoded

if TYPE_CHECKING:  # pragma: no cover
    from ..typing import (
        AsyncAdapter,
        Encodable,
        HashValue,
        Key,
        KeyName,
        SyncAdapter,
    )

__all__ = ("Policy",)


class Policy:
    """A caching policy composed of a keying, a hasher and a scripts component.

    .. admonition:: Stateless component, explicit namespace

        A policy holds no per-cache state: the key namespace (``prefix`` /
        ``name``) is an explicit argument of every method that builds or
        enumerates key names, supplied by :class:`RedisFuncCache` at each call.
        Preset policy instances are therefore safe to share across caches.

    .. admonition:: Adapter lifecycle contract

        Every method that talks to Redis takes the adapter as an explicit
        ``adapter`` argument — supplied by :class:`RedisFuncCache`, which
        resolves it from the user's ``client`` or ``factory``. Policy
        code must **never** obtain a adapter itself and must **never** store
        a adapter on the instance: with a ``factory``, clients are
        per-operation and must not outlive the call. Script invocation state
        (the per-client registered script objects) is cached inside the
        adapter itself, which its cache owns; the only client-independent
        artifacts cached elsewhere are pure ones (script *text*, key names).

    .. versionadded:: 1.0
        Composed of a :class:`~redis_func_cache.keying.Keying`, a :class:`~redis_func_cache.hashing.Hasher`
        and a :class:`~redis_func_cache.scripts.Scripts`; stateless and shareable.
        Replaces the 0.x ``AbstractPolicy`` mixin hierarchy.
    """

    keying: Keying
    """The key-naming component."""
    hasher: Hasher
    """The sub-key hashing component."""
    scripts: Scripts
    """The Lua scripts / Redis-structure component."""

    def __init__(self, keying: Keying, hasher: Hasher, scripts: Scripts) -> None:
        """Compose a policy from its three components.

        The policy is stateless and may be instantiated standalone and shared;
        :class:`RedisFuncCache` passes its key namespace (``prefix`` and
        ``name``) to the policy's methods at every call.

        Args:
            keying: The key-naming component.
            hasher: The sub-key hashing component.
            scripts: The Lua scripts / Redis-structure component.
        """
        self.keying = keying
        self.hasher = hasher
        self.scripts = scripts

    def __repr__(self) -> str:
        keying = type(self.keying).__name__
        hasher = type(self.hasher).__name__
        scripts = type(self.scripts).__name__
        return f"{self.__class__.__name__}({keying}({self.keying.key!r}), {hasher}(), {scripts}())"

    # --- hash dimension ---------------------------------------------------

    def calc_hash(
        self,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
    ) -> HashValue:
        """Calculate the sub-key hash for the function and its arguments.

        Delegates to :attr:`hasher`.

        Args:
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.

        Returns:
            The calculated hash value.

        .. versionchanged:: 1.0
            Signature rebuilt: the policy is stateless; see :meth:`locate`.
        """
        return self.hasher.calc_hash(fn, args, kwds)

    # --- keying dimension -------------------------------------------------

    def calc_key_pair(
        self,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        """Calculate the Redis key pair for caching. Delegates to :attr:`keying`.

        Args:
            prefix: The cache's key prefix.
            name: The cache's name.
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.

        Returns:
            Tuple of two Redis key names (index key, value key).

        .. versionchanged:: 1.0
            Signature rebuilt: the policy is stateless; see :meth:`locate`.
        """
        return self.keying.calc_key_pair(prefix, name, fn, args, kwds)

    def iterate_key_pairs(self, adapter: SyncAdapter, prefix: str, name: str) -> Iterator[tuple[KeyName, KeyName]]:
        """Iterate over the (index key, value key) pairs owned by this policy.

        The read-only twin of :meth:`purge_all_pairs`: used internally by
        :meth:`vacuum` / :meth:`get_size`, and part of the policy's user
        introspection surface for building custom maintenance or inspection
        tools. Streams lazily — nothing is materialized. See
        :meth:`Keying.iterate_key_pairs <redis_func_cache.keying.Keying.iterate_key_pairs>`.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.

        Returns:
            Iterator of (index key, value key) pairs.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return self.keying.iterate_key_pairs(adapter, prefix, name)

    def aiterate_key_pairs(
        self, adapter: AsyncAdapter, prefix: str, name: str
    ) -> AsyncIterator[tuple[KeyName, KeyName]]:
        """Async version of :meth:`iterate_key_pairs`.

        Not a coroutine: returns the async iterator directly, so callers can
        ``async for`` over it without awaiting first.

        Args:
            adapter: The asynchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.

        Returns:
            Async iterator of (index key, value key) pairs.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return self.keying.aiterate_key_pairs(adapter, prefix, name)

    def purge_all_pairs(self, adapter: SyncAdapter, prefix: str, name: str, batch_size: int = 500) -> int:
        """Purge the cache synchronously. Delegates to :attr:`keying`.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            batch_size: The number of keys per deletion command.

        Returns:
            Number of keys deleted.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return self.keying.purge_all_pairs(adapter, prefix, name, batch_size)

    async def apurge_all_pairs(self, adapter: AsyncAdapter, prefix: str, name: str, batch_size: int = 500) -> int:
        """Async version of :meth:`purge_all_pairs`.

        Args:
            adapter: The asynchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            batch_size: The number of keys per deletion command.

        Returns:
            Number of keys deleted.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return await self.keying.apurge_all_pairs(adapter, prefix, name, batch_size)

    def purge_one_pair(self, adapter: SyncAdapter, index_key: KeyName, value_key: KeyName) -> int:
        """Delete one (index, value) key pair outright.

        The granularity counterpart of :meth:`vacuum_one_pair`: where vacuum
        removes the expired *members* of a pair, this removes the pair itself.
        Takes raw key names — typically obtained from :meth:`iterate_key_pairs`
        or :meth:`calc_key_pair` — so the semantics are unambiguous regardless
        of the keying variant (under ``MultipleKeying`` a function's entries
        span several pairs; the caller knows exactly which one is deleted).

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            index_key: The index key (ZSET, or SET for the RR family).
            value_key: The value key (HASH).

        Returns:
            Number of keys actually deleted (0, 1 or 2).

        .. versionadded:: 1.0
        """
        return adapter.unlink(index_key, value_key)

    async def apurge_one_pair(self, adapter: AsyncAdapter, index_key: KeyName, value_key: KeyName) -> int:
        """Async version of :meth:`purge_one_pair`.

        Args:
            adapter: The asynchronous adapter built from the bound cache's client.
            index_key: The index key (ZSET, or SET for the RR family).
            value_key: The value key (HASH).

        Returns:
            Number of keys actually deleted (0, 1 or 2).

        .. versionadded:: 1.0
        """
        return await adapter.unlink(index_key, value_key)

    def _fetch_index_size(self, adapter: SyncAdapter, index_key: KeyName) -> int:
        """Cardinality of one index structure — ``ZCARD``, or ``SCARD`` for the RR family."""
        if self.scripts.index_structure == "set":
            return adapter.scard(index_key)
        return adapter.zcard(index_key)

    async def _afetch_index_size(self, adapter: AsyncAdapter, index_key: KeyName) -> int:
        """Async version of :meth:`_fetch_index_size`."""
        if self.scripts.index_structure == "set":
            return await adapter.scard(index_key)
        return await adapter.zcard(index_key)

    def get_size(self, adapter: SyncAdapter, prefix: str, name: str) -> int:
        """Get the number of items in the cache synchronously.

        Reports the sum of the index structure cardinalities (``ZCARD``, or
        ``SCARD`` for the set-based RR family, selected via
        :attr:`Scripts.index_structure <redis_func_cache.scripts.Scripts.index_structure>`),
        which is the same number the eviction
        script enforces ``maxsize`` against. With per-item TTL, expired-but-not-
        yet-vacuumed entries ("ghosts") keep this number elevated. Note that
        under the Hyperbolic and GDSF policies the value HASH also holds one
        ``:m`` companion metadata field per entry, so its ``HLEN`` is about
        twice the entry count — neither number is the live-value count.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.

        Returns:
            Number of items in the cache.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return sum(
            self._fetch_index_size(adapter, index_key)
            for index_key, _ in self.keying.iterate_key_pairs(adapter, prefix, name)
        )

    async def aget_size(self, adapter: AsyncAdapter, prefix: str, name: str) -> int:
        """Async version of :meth:`get_size`; see it for the size semantics.

        Args:
            adapter: The asynchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.

        Returns:
            Number of items in the cache.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        total = 0
        async for index_key, _ in self.keying.aiterate_key_pairs(adapter, prefix, name):
            total += await self._afetch_index_size(adapter, index_key)
        return total

    # --- entry-level IO: script invocation and per-pair maintenance ---------

    def locate(
        self,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
    ) -> tuple[tuple[Key, Key], HashValue]:
        """Compute the ``(key pair, hash value)`` locating one call in the cache.

        A pure query combining :meth:`calc_key_pair` and :meth:`calc_hash` —
        handy for inspecting which Redis keys and hash field a decorated call
        maps to. :meth:`get` / :meth:`put` (and their async mirrors) use it
        internally.

        Args:
            prefix: The cache's key prefix.
            name: The cache's name.
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.

        Returns:
            Tuple of the ``(index_key, hash_key)`` pair and the hash value.

        .. versionadded:: 1.0
        """
        key_pair = self.calc_key_pair(prefix, name, fn, args, kwds)
        return key_pair, self.calc_hash(fn, args, kwds)

    def get(
        self,
        adapter: SyncAdapter,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
        *,
        update_ttl: bool,
        ttl: int,
        options: Mapping[str, Any] | None = None,
        located: tuple[tuple[Key, Key], HashValue] | None = None,
    ) -> Encoded | None:
        """Attempt one cache read: run the get Lua script for this call.

        Forwards the get script's text to the adapter's ``run_script`` (which
        memoizes the per-client invocation state) with the ARGV layout built by
        :func:`~redis_func_cache.scripts.build_get_args`.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.
            update_ttl: Whether to refresh the TTL of the cache structures on this access.
            ttl: Time-to-live of the cache in seconds.
            options: Reserved for future use.
            located: Pre-computed ``(key pair, hash value)`` from
                :meth:`locate`. When omitted it is computed here; callers that
                already located the call (e.g. to build a handler context)
                pass it in so the identity is computed once per call.

        Returns:
            The serialized hit value, or :data:`None` on a miss.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        if located is None:
            located = self.locate(prefix, name, fn, args, kwds)
        keys, hash_value = located
        get_text, _put_text = self.scripts.read_get_put_scripts()
        return cast(
            Encoded | None,
            adapter.run_script(get_text, keys=keys, args=build_get_args(update_ttl, ttl, hash_value, options)),
        )

    async def aget(
        self,
        adapter: AsyncAdapter,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
        *,
        update_ttl: bool,
        ttl: int,
        options: Mapping[str, Any] | None = None,
        located: tuple[tuple[Key, Key], HashValue] | None = None,
    ) -> Encoded | None:
        """Async version of :meth:`get`; see it for the semantics of ``located``.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        if located is None:
            located = self.locate(prefix, name, fn, args, kwds)
        keys, hash_value = located
        get_text, _put_text = self.scripts.read_get_put_scripts()
        return cast(
            Encoded | None,
            await adapter.run_script(get_text, keys=keys, args=build_get_args(update_ttl, ttl, hash_value, options)),
        )

    def put(
        self,
        adapter: SyncAdapter,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
        *,
        value: Encodable,
        maxsize: int,
        update_ttl: bool,
        ttl: int,
        field_ttl: int = 0,
        options: Mapping[str, Any] | None = None,
        located: tuple[tuple[Key, Key], HashValue] | None = None,
    ) -> None:
        """Store one call result: run the put Lua script for this call.

        On reaching ``maxsize`` the script evicts items according to the policy
        before inserting. The ARGV layout is built by
        :func:`~redis_func_cache.scripts.build_put_args`; extra arguments from
        :meth:`Scripts.calc_ext_args` start at ARGV[7] and the reserved options
        JSON goes last — the Lua scripts rely on that fixed layout.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.
            value: The serialized value to store.
            maxsize: The maximum size of the cache.
            update_ttl: Whether to refresh the TTL of the cache structures on this write.
            ttl: Time-to-live of the cache in seconds.
            field_ttl: Time-to-live of the hash field.
            options: Reserved for future use.
            located: Pre-computed ``(key pair, hash value)`` from
                :meth:`locate`. When omitted it is computed here; callers that
                already located the call (e.g. to build a handler context)
                pass it in so the identity is computed once per call. Note
                ``fn`` / ``args`` / ``kwds`` are still used for
                :meth:`Scripts.calc_ext_args`.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        if located is None:
            located = self.locate(prefix, name, fn, args, kwds)
        keys, hash_value = located
        ext_args = self.scripts.calc_ext_args(fn, args, kwds, options=options)
        _get_text, put_text = self.scripts.read_get_put_scripts()
        adapter.run_script(
            put_text,
            keys=keys,
            args=build_put_args(maxsize, update_ttl, ttl, hash_value, value, field_ttl, ext_args, options),
        )

    async def aput(
        self,
        adapter: AsyncAdapter,
        prefix: str,
        name: str,
        fn: Callable | None = None,
        args: tuple[Any, ...] | None = None,
        kwds: dict[str, Any] | None = None,
        *,
        value: Encodable,
        maxsize: int,
        update_ttl: bool,
        ttl: int,
        field_ttl: int = 0,
        options: Mapping[str, Any] | None = None,
        located: tuple[tuple[Key, Key], HashValue] | None = None,
    ) -> None:
        """Async version of :meth:`put`; see it for the semantics of ``located``.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        if located is None:
            located = self.locate(prefix, name, fn, args, kwds)
        keys, hash_value = located
        ext_args = self.scripts.calc_ext_args(fn, args, kwds, options=options)
        _get_text, put_text = self.scripts.read_get_put_scripts()
        await adapter.run_script(
            put_text,
            keys=keys,
            args=build_put_args(maxsize, update_ttl, ttl, hash_value, value, field_ttl, ext_args, options),
        )

    # --- maintenance --------------------------------------------------------

    def vacuum_one_pair(self, adapter: SyncAdapter, index_key: KeyName, value_key: KeyName, batch_size: int) -> int:
        """Vacuum one (index, value) key pair; see :meth:`vacuum_all_pairs` for the semantics.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        vacuum_text = self.scripts.read_vacuum_script()
        removed = 0
        cursor: int | str | bytes = 0
        while True:
            cursor, removed_in_chunk = cast(
                "tuple[HashValue, int]",
                adapter.run_script(vacuum_text, keys=(index_key, value_key), args=(cursor, batch_size)),
            )
            removed += removed_in_chunk
            if cursor in (0, b"0", "0"):
                return removed

    def vacuum_all_pairs(self, adapter: SyncAdapter, prefix: str, name: str, batch_size: int = 500) -> int:
        """Remove index members whose hash fields have expired ("ghost" entries).

        Ghost entries appear when a per-field TTL expires a hash field while the
        matching index member survives. Every key pair of this policy is scanned
        in batches; each script invocation performs one scan step plus the probe
        and the removal atomically, and the loop runs until the cursor returns
        to zero.

        Args:
            adapter: The synchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            batch_size: The number of members to fetch per scan step.

        Returns:
            The number of ghost entries removed.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        return sum(
            self.vacuum_one_pair(adapter, index_key, value_key, batch_size)
            for index_key, value_key in self.iterate_key_pairs(adapter, prefix, name)
        )

    async def avacuum_one_pair(
        self, adapter: AsyncAdapter, index_key: KeyName, value_key: KeyName, batch_size: int
    ) -> int:
        """Async version of :meth:`vacuum_one_pair`.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        vacuum_text = self.scripts.read_vacuum_script()
        removed = 0
        cursor: int | str | bytes = 0
        while True:
            cursor, removed_in_chunk = cast(
                "tuple[HashValue, int]",
                await adapter.run_script(vacuum_text, keys=(index_key, value_key), args=(cursor, batch_size)),
            )
            removed += removed_in_chunk
            if cursor in (0, b"0", "0"):
                return removed

    async def avacuum_all_pairs(self, adapter: AsyncAdapter, prefix: str, name: str, batch_size: int = 500) -> int:
        """Async version of :meth:`vacuum_all_pairs`.

        Args:
            adapter: The asynchronous adapter built from the bound cache's client.
            prefix: The cache's key prefix.
            name: The cache's name.
            batch_size: The number of members to fetch per scan step.

        Returns:
            The number of ghost entries removed.

        .. versionchanged:: 1.0
            Takes ``adapter``, ``prefix`` and ``name`` explicitly; the policy is stateless.
        """
        removed = 0
        async for index_key, value_key in self.aiterate_key_pairs(adapter, prefix, name):
            removed += await self.avacuum_one_pair(adapter, index_key, value_key, batch_size)
        return removed
