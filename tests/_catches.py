"""Test client factories: the single place a client family is named.

Backend selection — ``FUNC_CACHE_TEST_BACKEND`` (default ``"redis"``):

- ``redis``:  redis-py clients
- ``valkey``: valkey-py clients
- ``glide``:  valkey-glide clients

Server addresses come from the session containers (``tests/_containers.py``):
each pytest process starts its own standalone server and 3-node cluster for
the selected family and stops them at exit.

The whole suite runs once per backend, against that family's server: this is
the mechanism that *verifies* each client family against the backend contract
instead of assuming redis-py/valkey-py isomorphism. The cache dicts
(``CACHES``, ``CLUSTER_CACHES``, ...) keep their names across backends so the
test files stay client-agnostic; the historical aliases (``REDIS_URL``,
``REDIS_FACTORY``, ``redis_factory``, ...) name the *family under test* and
are kept so existing test files did not need renaming.

Each family entry provides uniform factory callables (``sync_factory``,
``async_factory``, ``cluster_*_factory``, ``bare_*``) because the client
libraries differ in construction shapes: redis-py/valkey-py share a
``ConnectionPool``, while valkey-glide builds clients from a configuration
object (no pool; process-wide singletons instead).

.. versionchanged:: 1.1
    Added the backend switch (redis | valkey | glide); previously redis-py was
    hardwired.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from os import getenv
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse
from warnings import warn

from redis_func_cache import (
    RedisFuncCache,
    fifo_cluster_multiple_policy,
    fifo_policy,
    gdsf_cluster_multiple_policy,
    gdsf_multiple_policy,
    gdsf_policy,
    hyperbolic_cluster_multiple_policy,
    hyperbolic_multiple_policy,
    hyperbolic_policy,
    lfu_cluster_multiple_policy,
    lfu_policy,
    lru_cluster_multiple_policy,
    lru_policy,
    lru_t_cluster_multiple_policy,
    lru_t_policy,
    mru_cluster_multiple_policy,
    mru_policy,
    rr_cluster_multiple_policy,
    rr_policy,
)
from redis_func_cache.policies.fifo import fifo_cluster_policy, fifo_multiple_policy
from redis_func_cache.policies.gdsf import gdsf_cluster_policy
from redis_func_cache.policies.hyperbolic import hyperbolic_cluster_policy
from redis_func_cache.policies.lfu import lfu_cluster_policy, lfu_multiple_policy
from redis_func_cache.policies.lru import (
    lru_cluster_policy,
    lru_multiple_policy,
    lru_t_cluster_policy,
    lru_t_multiple_policy,
)
from redis_func_cache.policies.mru import mru_cluster_policy, mru_multiple_policy
from redis_func_cache.policies.rr import rr_cluster_policy, rr_multiple_policy
from redis_func_cache.typing import is_async_client

from ._containers import start_servers

if TYPE_CHECKING:
    from redis_func_cache.typing import RedisAsyncClientT, RedisSyncClientT

try:
    from dotenv import load_dotenv
except ImportError as err:
    warn(f"{err} is not installed.")
else:
    load_dotenv()


FUNC_CACHE_TEST_BACKEND = getenv("FUNC_CACHE_TEST_BACKEND", "redis").strip().lower()
"""Which client family the suite binds: ``"redis"``, ``"valkey"`` or ``"glide"``."""

if FUNC_CACHE_TEST_BACKEND not in ("redis", "valkey", "glide"):
    raise ValueError(f"FUNC_CACHE_TEST_BACKEND must be 'redis', 'valkey' or 'glide', got {FUNC_CACHE_TEST_BACKEND!r}")

__all__ = (
    "ASYNC_CACHES",
    "ASYNC_MULTI_CACHES",
    "ASYNC_REDIS_FACTORY",
    "BACKEND_UNAVAILABLE",
    "CACHES",
    "CLUSTER_CACHES",
    "CLUSTER_MULTI_CACHES",
    "FUNC_CACHE_TEST_BACKEND",
    "MAXSIZE",
    "MULTI_CACHES",
    "REDIS_CLUSTER_FACTORY",
    "REDIS_CLUSTER_NODES",
    "REDIS_FACTORY",
    "REDIS_URL",
    "SERVER_CLUSTER_NODES",
    "SERVER_URL",
    "aglide_create_async_clients",
    "async_redis_pool_factory",
    "bare_async_client",
    "bare_sync_client",
    "close_all_async_resources",
    "fresh_sync_client",
    "make_async_cluster_client_factory",
    "redis_factory",
)


class _GlideCompatPipeline:
    """Buffered redis-py-shaped pipeline over a glide sync client."""

    def __init__(self, compat: _GlideSyncCompat) -> None:
        self._compat = compat
        self._ops: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def record(*args: Any, **kwargs: Any):
            self._ops.append((name, args, kwargs))
            return self

        return record

    def execute(self) -> list:
        results = []
        for name, args, kwargs in self._ops:
            results.append(getattr(self._compat, name)(*args, **kwargs))
        return results


class _GlideSyncCompat:
    """redis-py-shaped test view over a glide_sync client.

    Test files assert raw server state with redis-py-shaped calls (variadic
    ``exists`` / ``delete`` / ``unlink``, ``scan_iter``, ``zrange(...,
    withscores=True)``, ``hset(key, field, value)``), which glide exposes with
    different signatures. Only the test harness needs this view: the backend
    contract itself always talks to raw glide clients.
    """

    is_async = False

    def __init__(self, client: Any, is_cluster: bool = False) -> None:
        self._client = client
        self.is_cluster = is_cluster

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    # glide-shaped contract passthroughs (used by the backend adapter).
    # The glide_sync binding has no register_script: wrap a Script object and
    # expose the invoke_script-callable shape the adapter expects.
    def register_script(self, script: Any) -> Any:
        from glide_sync import Script as _SyncScript  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        script_obj = _SyncScript(script)

        def _invoke(keys: Any = None, args: Any = None) -> Any:
            return self._client.invoke_script(script_obj, keys=list(keys or []), args=_glide_encode_args(args or []))

        return _invoke

    def invoke_script(self, script: Any, keys: Any = None, args: Any = None) -> Any:
        return self._client.invoke_script(script, keys=keys, args=args)

    def scan(self, cursor: Any, match: Any = None, **kwargs: Any) -> Any:
        if getattr(self, "is_cluster", False):
            # GLIDE cluster scan takes a stateful cursor object; keep it here
            # across calls and answer the [cursor, keys] reply shape.
            from glide_sync import ClusterScanCursor  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

            if not isinstance(cursor, ClusterScanCursor):
                cursor = ClusterScanCursor()
            reply = self._client.scan(cursor, match=match)
            print("SYNC compat cluster scan:", len(reply[1]), "keys")
            return reply
        return self._client.scan(cursor, match=match, **kwargs)

    # redis-py-shaped conveniences
    def exists(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return sum(self._client.exists([k]) for k in keys)

    def delete(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return self._client.delete(keys)

    def unlink(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return self._client.unlink(keys)

    def scan_iter(self, *, match: Any = None) -> Any:
        cursor: Any = b"0"
        while True:
            # Route through self.scan so cluster clients get their stateful
            # cursor handling.
            reply = self.scan(cursor, match=match)
            yield from reply[1]
            if reply[0] in (0, b"0", "0") or getattr(reply[0], "is_finished", lambda: False)():
                return
            cursor = reply[0]

    def zrange(self, key: Any, start: Any, stop: Any, withscores: bool = False, **kwargs: Any) -> Any:
        from glide_sync import RangeByIndex  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        rq = RangeByIndex(start, stop)
        if withscores:
            # GLIDE answers a {member: score} dict; redis-py answers a
            # [(member, score), ...] sequence.
            return list(self._client.zrange_withscores(key, rq).items())
        return self._client.zrange(key, rq)

    def hset(self, key: Any, field: Any, value: Any = None) -> Any:
        if value is None and isinstance(field, dict):
            return self._client.hset(key, field)
        return self._client.hset(key, {field: value})

    def hdel(self, key: Any, *fields: Any) -> Any:
        return self._client.hdel(key, list(fields))

    def zrem(self, key: Any, *members: Any) -> Any:
        return self._client.zrem(key, list(members))

    def srem(self, key: Any, *members: Any) -> Any:
        return self._client.srem(key, list(members))

    def zadd(self, key: Any, mapping: Any, **kwargs: Any) -> Any:
        return self._client.zadd(key, mapping, **kwargs)

    def pipeline(self, transaction: bool = False) -> _GlideCompatPipeline:
        return _GlideCompatPipeline(self)


class _GlideAsyncCompat:
    """Async counterpart of :class:`_GlideSyncCompat`.

    The wrapped glide async client is loop-bound; the session fixture created
    it on the session loop and every async test runs on that same loop, so the
    methods below can simply await the client's own coroutines.
    """

    is_async = True

    def __init__(self, client: Any, is_cluster: bool = False) -> None:
        self._client = client
        self.is_cluster = is_cluster
        self._cluster_cursor: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    # glide-shaped contract passthroughs (used by the backend adapter)
    def register_script(self, script: Any) -> Any:
        import glide  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        script_obj = glide.Script(script)

        async def _invoke(keys: Any = None, args: Any = None) -> Any:
            return await self._client.invoke_script(
                script_obj, keys=list(keys or []), args=_glide_encode_args(args or [])
            )

        return _invoke

    def invoke_script(self, script: Any, keys: Any = None, args: Any = None) -> Any:
        return self._client.invoke_script(script, keys=keys, args=args)

    def scan(self, cursor: Any, match: Any = None, **kwargs: Any) -> Any:
        if getattr(self, "is_cluster", False):
            # GLIDE cluster scan takes a stateful cursor object; keep it here
            # across calls and answer the [cursor, keys] reply shape.
            from glide import ClusterScanCursor  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

            if not isinstance(cursor, ClusterScanCursor):
                cursor = ClusterScanCursor()
            return self._client.scan(cursor, match=match)
        return self._client.scan(cursor, match=match, **kwargs)

    # redis-py-shaped conveniences
    async def exists(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return sum([await self._client.exists([k]) for k in keys])

    async def delete(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return await self._client.delete(keys)

    async def unlink(self, *args: Any) -> int:
        keys = list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)
        return await self._client.unlink(keys)

    async def scan_iter(self, *, match: Any = None) -> Any:
        cursor: Any = b"0"
        while True:
            # Route through self.scan so cluster clients get their stateful
            # cursor handling.
            reply = await self.scan(cursor, match=match)
            for key in reply[1]:
                yield key
            if reply[0] in (0, b"0", "0") or getattr(reply[0], "is_finished", lambda: False)():
                return
            cursor = reply[0]

    async def zrange(self, key: Any, start: Any, stop: Any, withscores: bool = False, **kwargs: Any) -> Any:
        import glide  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

        rq = glide.RangeByIndex(start, stop)
        if withscores:
            return list((await self._client.zrange_withscores(key, rq)).items())
        return await self._client.zrange(key, rq)

    async def hset(self, key: Any, field: Any, value: Any = None) -> Any:
        if value is None and isinstance(field, dict):
            return await self._client.hset(key, field)
        return await self._client.hset(key, {field: value})

    async def hdel(self, key: Any, *fields: Any) -> Any:
        return await self._client.hdel(key, list(fields))

    async def zrem(self, key: Any, *members: Any) -> Any:
        return await self._client.zrem(key, list(members))

    async def srem(self, key: Any, *members: Any) -> Any:
        return await self._client.srem(key, list(members))

    async def zadd(self, key: Any, mapping: Any, **kwargs: Any) -> Any:
        return await self._client.zadd(key, mapping, **kwargs)


def _glide_encode_args(args: Any) -> list[Any]:
    """Encode script ARGV entries like redis-py's encoder (ints via repr)."""
    out: list[Any] = []
    for arg in args:
        if isinstance(arg, (str, bytes, bytearray, memoryview)):
            out.append(arg)
        elif isinstance(arg, (int, float)) and not isinstance(arg, bool):
            out.append(repr(arg).encode())
        else:
            raise TypeError(f"Unsupported script argument type: {type(arg).__name__}")
    return out


def _load_family() -> dict[str, Any]:
    """Import the client family under test and build its factory callables.

    The imports live inside a function on purpose: mypy sees independent
    scopes instead of conflicting declarations of the same names, each
    backend run binds exactly one family, and an uninstalled family (e.g.
    ``glide`` on a Python or platform without wheels) degrades to the
    ``unavailable`` marker instead of breaking collection — ``conftest.py``
    skips the session in that case.
    """
    backend = FUNC_CACHE_TEST_BACKEND
    if backend == "glide":
        try:
            import glide  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
            import glide_sync  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
        except ImportError:
            return {
                "unavailable": True,
                "SERVER_URL": "",
                "SERVER_CLUSTER_NODES": None,
            }

        url, nodes_str = _SERVER_ADDR
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6379

        def _nodes() -> list[tuple[str, int]]:
            return [(n.rsplit(":", 1)[0], int(n.rsplit(":", 1)[1])) for n in (nodes_str or "").split()]

        holders: dict[str, list] = {}

        def singleton(key: str, make: Callable[[], Any]) -> Any:
            if key not in holders:
                holders[key] = [make()]
            return holders[key][0]

        def cluster_nodes() -> list[tuple[str, int]]:
            return _nodes()

        # GLIDE 2.x requires creating clients through the ``create`` classmethods:
        # a plain ``GlideClient(config)`` yields a hollow instance whose native
        # pointer is NULL ("Invalid client pointer." on first command). The sync
        # ``create`` is a plain classmethod; the async one is a coroutine, and
        # glide async clients are loop-bound — they are created once on the
        # session loop by ``aglide_create_async_clients`` (invoked by the
        # conftest session fixture) and every async test runs on that loop.
        _async_clients: dict[str, Any] = {}

        def _require(key: str) -> Any:
            try:
                return _async_clients[key]
            except KeyError:
                raise RuntimeError(
                    "glide async clients are created on the session loop by tests/conftest.py; "
                    "async tests must run with loop_scope='session'"
                ) from None

        def _sync_config(lazy: bool = False) -> Any:
            return glide_sync.GlideClientConfiguration(
                addresses=[glide_sync.NodeAddress(host, port)], lazy_connect=lazy
            )

        def _async_config(lazy: bool = False) -> Any:
            return glide.GlideClientConfiguration(addresses=[glide.NodeAddress(host, port)], lazy_connect=lazy)

        # GLIDE's client classes carry empty-bodied FFI-backed methods that mypy
        # treats as implicitly abstract (e.g. ``_cluster_scan``), so every direct
        # instantiation carries a targeted ``ignore[abstract]`` — the documented
        # way to consume a typed library with this artifact.
        family: dict[str, Any] = {
            "SyncClient": glide_sync.GlideClient,
            "AsyncClient": glide.GlideClient,
            "SyncClusterClient": glide_sync.GlideClusterClient,
            "AsyncClusterClient": glide.GlideClusterClient,
            "ConnectionPool": None,
            "AsyncConnectionPool": None,
            "SERVER_URL": url,
            "SERVER_CLUSTER_NODES": nodes_str,
            # Shared singletons: GLIDE has no pool and per-test clients would leak connections.
            "fresh_sync": lambda: singleton(
                "sync",
                lambda: _GlideSyncCompat(glide_sync.GlideClient.create(_sync_config())),  # type: ignore[abstract]
            ),
            "fresh_async": lambda: _require("async"),
            "bare_sync": lambda: _GlideSyncCompat(glide_sync.GlideClient.create(_sync_config(lazy=True))),
            # The pre-connect validation tests need a real async client object:
            # it is created (lazy, no I/O) on the session loop alongside the
            # other async clients (see aglide_create_async_clients).
            "bare_async": lambda: _require("bare_async"),
            # GLIDE has no user-side pool: one process-wide client per shape.
            "sync_factory": lambda: singleton(
                "sync",
                lambda: _GlideSyncCompat(glide_sync.GlideClient.create(_sync_config())),  # type: ignore[abstract]
            ),
            "async_factory": lambda: _require("async"),
            "cluster_sync_factory": lambda: singleton(
                "cluster-sync",
                lambda: _GlideSyncCompat(
                    glide_sync.GlideClusterClient.create(
                        glide_sync.GlideClusterClientConfiguration(
                            addresses=[glide_sync.NodeAddress(h, p) for h, p in cluster_nodes()]
                        )
                    ),
                    is_cluster=True,
                ),
            ),
            "cluster_async_factory": lambda: _require("cluster_async"),
            "make_async_cluster_client_factory": lambda nodes: lambda: _require("cluster_async"),
        }

        async def aglide_create_async_clients() -> None:
            """Create the glide async clients on the running (session) loop.

            Invoked by tests/conftest.py's session fixture; every async test
            runs on that same loop, matching glide's loop affinity.
            """
            _async_clients["async"] = _GlideAsyncCompat(await glide.GlideClient.create(_async_config()))
            # A lazy (no-I/O) client for the pre-connect validation tests.
            _async_clients["bare_async"] = await glide.GlideClient.create(_async_config(lazy=True))
            # Mirror the other families: cluster clients only when cluster
            # nodes are configured; the cluster test groups skip otherwise.
            if cluster_nodes():
                _async_clients["cluster_async"] = _GlideAsyncCompat(
                    await glide.GlideClusterClient.create(
                        glide.GlideClusterClientConfiguration(
                            addresses=[glide.NodeAddress(h, p) for h, p in cluster_nodes()]
                        )
                    ),
                    is_cluster=True,
                )

        family["aglide_create_async_clients"] = aglide_create_async_clients
        return family

    if backend == "redis":
        return _redis_family()
    return _valkey_family()


def _redis_family() -> dict[str, Any]:
    """Import redis-py and build its factory callables (own scope: no name merging)."""
    from redis import Redis
    from redis.asyncio import ConnectionPool as AsyncPool
    from redis.asyncio import Redis as AsyncRedis
    from redis.asyncio.cluster import ClusterNode as AsyncNode
    from redis.asyncio.cluster import RedisCluster as AsyncCluster
    from redis.cluster import ClusterNode as SyncNode
    from redis.cluster import RedisCluster as SyncCluster
    from redis.connection import ConnectionPool as SyncPool

    return _redis_like_family(
        sync_cls=Redis,
        async_cls=AsyncRedis,
        sync_cluster_cls=SyncCluster,
        async_cluster_cls=AsyncCluster,
        sync_node_cls=SyncNode,
        async_node_cls=AsyncNode,
        pool_cls=SyncPool,
        async_pool_cls=AsyncPool,
        server_url=_SERVER_ADDR[0],
        cluster_env=_SERVER_ADDR[1],
    )


def _valkey_family() -> dict[str, Any]:
    """Import valkey-py and build its factory callables (own scope: no name merging)."""
    from valkey import Valkey
    from valkey.asyncio import ConnectionPool as AsyncPool
    from valkey.asyncio import Valkey as AsyncValkey
    from valkey.asyncio.cluster import ClusterNode as AsyncNode
    from valkey.asyncio.cluster import ValkeyCluster as AsyncCluster
    from valkey.cluster import ClusterNode as SyncNode
    from valkey.cluster import ValkeyCluster as SyncCluster
    from valkey.connection import ConnectionPool as SyncPool

    return _redis_like_family(
        sync_cls=Valkey,
        async_cls=AsyncValkey,
        sync_cluster_cls=SyncCluster,
        async_cluster_cls=AsyncCluster,
        sync_node_cls=SyncNode,
        async_node_cls=AsyncNode,
        pool_cls=SyncPool,
        async_pool_cls=AsyncPool,
        server_url=_SERVER_ADDR[0],
        cluster_env=_SERVER_ADDR[1],
    )


def _redis_like_family(
    *,
    sync_cls: Any,
    async_cls: Any,
    sync_cluster_cls: Any,
    async_cluster_cls: Any,
    sync_node_cls: Any,
    async_node_cls: Any,
    pool_cls: Any,
    async_pool_cls: Any,
    server_url: str,
    cluster_env: str | None,
) -> dict[str, Any]:
    """Common factory machinery for the pool-based families (redis-py, valkey-py)."""
    from weakref import ref as weakref_ref

    def _parse_nodes(env: str) -> list[tuple[str, int]]:
        return [(n.rsplit(":", 1)[0], int(n.rsplit(":", 1)[1])) for n in env.split()]

    cluster_tuples: list[tuple[str, int]] = _parse_nodes(cluster_env) if cluster_env else []

    # redis-py / valkey-py share a connection pool: the factory returns a
    # lightweight client over one process-wide sync pool.
    sync_pool_holder: list = []
    loop_pools: dict[int, tuple] = {}
    cluster_sync_holder: list = []
    cluster_async_holder: list = []

    def sync_factory() -> Any:
        if not sync_pool_holder:
            sync_pool_holder.append(pool_cls.from_url(server_url))
        return sync_cls(connection_pool=sync_pool_holder[0])

    def async_factory() -> Any:
        # 异步连接绑定创建时的事件循环，池不能跨 loop 复用
        # （pytest-asyncio 每测试独立 loop）；但同一 loop 内应当像生产环境一样共享池。
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 无事件循环的上下文（如类型守卫测试）只构造客户端、不发起请求，一次性新建即可
            return async_cls.from_url(server_url)
        entry = loop_pools.get(id(loop))
        if entry is not None and entry[0]() is loop:
            return async_cls(connection_pool=entry[1])
        for key, (ref, _) in list(loop_pools.items()):
            pooled_loop = ref()
            if pooled_loop is None or pooled_loop.is_closed():
                del loop_pools[key]
        pool = async_pool_cls.from_url(server_url)
        loop_pools[id(loop)] = (weakref_ref(loop), pool)
        return async_cls(connection_pool=pool)

    def cluster_sync_factory() -> Any:
        if not cluster_sync_holder:
            cluster_sync_holder.append(
                sync_cluster_cls(startup_nodes=[sync_node_cls(h, p) for h, p in cluster_tuples])  # type: ignore[abstract,arg-type]
            )
        return cluster_sync_holder[0]

    def cluster_async_factory() -> Any:
        if not cluster_async_holder:
            cluster_async_holder.append(
                async_cluster_cls(startup_nodes=[async_node_cls(h, p) for h, p in cluster_tuples])  # type: ignore[abstract,arg-type]
            )
        return cluster_async_holder[0]

    def make_async_cluster_client_factory(nodes: list[tuple[str, int]]) -> Callable[[], Any]:
        holder: list = []

        def factory() -> Any:
            if not holder:
                holder.append(async_cluster_cls(startup_nodes=[async_node_cls(h, p) for h, p in nodes]))  # type: ignore[abstract,arg-type]
            return holder[0]

        return factory

    return {
        "SyncClient": sync_cls,
        "AsyncClient": async_cls,
        "SyncClusterClient": sync_cluster_cls,
        "AsyncClusterClient": async_cluster_cls,
        "ConnectionPool": pool_cls,
        "AsyncConnectionPool": async_pool_cls,
        "SERVER_URL": server_url,
        "SERVER_CLUSTER_NODES": cluster_env,
        "bare_sync": lambda: sync_cls(),
        "bare_async": lambda: async_cls(),
        # A client not shared with the cache dicts, for tests that inspect raw keys.
        "fresh_sync": lambda: sync_cls.from_url(server_url),
        "fresh_async": lambda: async_cls.from_url(server_url),
        "sync_factory": sync_factory,
        "async_factory": async_factory,
        "cluster_sync_factory": cluster_sync_factory,
        "cluster_async_factory": cluster_async_factory,
        "make_async_cluster_client_factory": make_async_cluster_client_factory,
    }


# The server containers: the single address source. Started once per pytest
# process for the selected family; the historic REDIS_URL / *_CLUSTER_NODES
# environment-variable addressing is gone (containers own the addresses).
_SERVER_ADDR = start_servers(FUNC_CACHE_TEST_BACKEND)

_FAMILY = _load_family()

BACKEND_UNAVAILABLE: bool = bool(_FAMILY.get("unavailable"))
"""True when the selected backend's client library is not installed here."""

SERVER_URL: str = _FAMILY["SERVER_URL"]
SERVER_CLUSTER_NODES: str | None = _FAMILY["SERVER_CLUSTER_NODES"]

# The family classes under test, typed ``Any``: exactly one family is bound
# per run (``None`` for shapes a family does not have, e.g. glide pools).
SyncClient: Any = _FAMILY.get("SyncClient")
AsyncClient: Any = _FAMILY.get("AsyncClient")
SyncClusterClient: Any = _FAMILY.get("SyncClusterClient")
AsyncClusterClient: Any = _FAMILY.get("AsyncClusterClient")
ConnectionPool: Any = _FAMILY.get("ConnectionPool")
AsyncConnectionPool: Any = _FAMILY.get("AsyncConnectionPool")

# Historical aliases: the family under test, whatever it is.
REDIS_URL = SERVER_URL
REDIS_CLUSTER_NODES = SERVER_CLUSTER_NODES


def _unavailable_factory(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError(f"The {FUNC_CACHE_TEST_BACKEND!r} backend client library is not installed in this environment")


fresh_sync_client: Callable[[], Any] = _FAMILY.get("fresh_sync", _unavailable_factory)
"""A client not shared with the cache dicts, for tests that inspect raw keys."""

aglide_create_async_clients: Callable[[], Coroutine[Any, Any, None]] = _FAMILY.get(
    "aglide_create_async_clients", _unavailable_factory
)
"""Create the glide async clients on the running loop (no-op for other families)."""

bare_sync_client: Callable[[], Any] = _FAMILY.get("bare_sync", _unavailable_factory)
"""A bare sync client of the family under test, for pre-connect validation tests."""

bare_async_client: Callable[[], Any] = _FAMILY.get("bare_async", _unavailable_factory)
"""A bare async client of the family under test, for pre-connect validation tests."""

redis_factory: Callable[[], Any] = _FAMILY.get("sync_factory", _unavailable_factory)
"""返回包在共享池/单例之上的客户端。

与 cache.py 文档一致：factory 每次访问都会被调用，应当返回轻量包装，
而不是每次新建连接（redis-py/valkey-py 共享池，valkey-glide 为进程单例）。
"""

REDIS_FACTORY = redis_factory

async_redis_pool_factory: Callable[[], Any] = _FAMILY.get("async_factory", _unavailable_factory)
"""返回包在当前事件循环共享池（redis-py/valkey-py）或进程单例（glide）之上的异步客户端。"""

ASYNC_REDIS_FACTORY = async_redis_pool_factory

cluster_client_factory: Callable[[], Any] = _FAMILY.get("cluster_sync_factory", _unavailable_factory)
"""集群客户端按进程单例复用：拓扑发现开销大，不宜每次访问重建。"""

REDIS_CLUSTER_FACTORY = cluster_client_factory


def make_async_cluster_client_factory(nodes: list[tuple[str, int]]) -> Callable[[], Any]:
    """Build a per-factory-singleton async cluster client factory for ``nodes``."""
    if BACKEND_UNAVAILABLE:
        return _unavailable_factory
    return _FAMILY["make_async_cluster_client_factory"](nodes)


MAXSIZE = 8

CLUSTER_CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {}
CLUSTER_MULTI_CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {}

if SERVER_CLUSTER_NODES:
    CLUSTER_CACHES = {
        "tlru": RedisFuncCache(__name__, lru_t_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "lru": RedisFuncCache(__name__, lru_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "mru": RedisFuncCache(__name__, mru_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "rr": RedisFuncCache(__name__, rr_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "fifo": RedisFuncCache(__name__, fifo_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "hyperbolic": RedisFuncCache(
            __name__, hyperbolic_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE
        ),
        "gdsf": RedisFuncCache(__name__, gdsf_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "lfu": RedisFuncCache(__name__, lfu_cluster_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
    }

    CLUSTER_MULTI_CACHES = {
        "tlru": RedisFuncCache(__name__, lru_t_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "lru": RedisFuncCache(__name__, lru_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "mru": RedisFuncCache(__name__, mru_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "rr": RedisFuncCache(__name__, rr_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "fifo": RedisFuncCache(__name__, fifo_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "hyperbolic": RedisFuncCache(
            __name__, hyperbolic_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE
        ),
        "gdsf": RedisFuncCache(__name__, gdsf_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
        "lfu": RedisFuncCache(__name__, lfu_cluster_multiple_policy, factory=REDIS_CLUSTER_FACTORY, maxsize=MAXSIZE),
    }


CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {
    "tlru": RedisFuncCache(__name__, lru_t_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "lru": RedisFuncCache(__name__, lru_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "mru": RedisFuncCache(__name__, mru_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "rr": RedisFuncCache(__name__, rr_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "fifo": RedisFuncCache(__name__, fifo_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "hyperbolic": RedisFuncCache(__name__, hyperbolic_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "gdsf": RedisFuncCache(__name__, gdsf_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "lfu": RedisFuncCache(__name__, lfu_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
}

MULTI_CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {
    "tlru": RedisFuncCache(__name__, lru_t_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "lru": RedisFuncCache(__name__, lru_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "mru": RedisFuncCache(__name__, mru_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "rr": RedisFuncCache(__name__, rr_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "fifo": RedisFuncCache(__name__, fifo_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "hyperbolic": RedisFuncCache(__name__, hyperbolic_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "gdsf": RedisFuncCache(__name__, gdsf_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
    "lfu": RedisFuncCache(__name__, lfu_multiple_policy, factory=REDIS_FACTORY, maxsize=MAXSIZE),
}


ASYNC_CACHES: dict[str, RedisFuncCache[RedisAsyncClientT]] = {
    "tlru": RedisFuncCache(__name__, lru_t_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "lru": RedisFuncCache(__name__, lru_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "mru": RedisFuncCache(__name__, mru_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "rr": RedisFuncCache(__name__, rr_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "fifo": RedisFuncCache(__name__, fifo_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "hyperbolic": RedisFuncCache(__name__, hyperbolic_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "gdsf": RedisFuncCache(__name__, gdsf_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "lfu": RedisFuncCache(__name__, lfu_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
}


ASYNC_MULTI_CACHES: dict[str, RedisFuncCache[RedisAsyncClientT]] = {
    "tlru": RedisFuncCache(__name__, lru_t_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "lru": RedisFuncCache(__name__, lru_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "mru": RedisFuncCache(__name__, mru_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "rr": RedisFuncCache(__name__, rr_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "fifo": RedisFuncCache(__name__, fifo_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "lfu": RedisFuncCache(__name__, lfu_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
    "hyperbolic": RedisFuncCache(
        __name__, hyperbolic_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE
    ),
    "gdsf": RedisFuncCache(__name__, gdsf_cluster_multiple_policy, factory=ASYNC_REDIS_FACTORY, maxsize=MAXSIZE),
}


async def close_all_async_resources():
    """关闭所有异步资源，防止出现 'Event loop is closed' 错误"""
    try:
        # 关闭所有异步缓存实例中的客户端连接
        tasks: list[Coroutine] = []  # type:ignore[annotation-unchecked]
        for cache in ASYNC_CACHES.values():
            client = cache.get_redis_client()
            assert is_async_client(client)
            try:
                if aclose := getattr(client, "aclose", None):
                    tasks.append(aclose())
                elif close := getattr(client, "close", None):
                    if asyncio.iscoroutinefunction(close):
                        tasks.append(close())
                    else:  # sync close() (e.g. glide) — call directly, not as a task
                        close()
            except Exception:  # noqa: BLE001, S110
                # 忽略单个客户端关闭过程中可能出现的异常
                pass

        for cache in ASYNC_MULTI_CACHES.values():
            client = cache.get_redis_client()
            assert is_async_client(client)
            try:
                if aclose := getattr(client, "aclose", None):
                    tasks.append(aclose())
                elif close := getattr(client, "close", None):
                    if asyncio.iscoroutinefunction(close):
                        tasks.append(close())
                    else:  # sync close() (e.g. glide) — call directly, not as a task
                        close()
            except Exception:  # noqa: BLE001, S110
                # 忽略单个客户端关闭过程中可能出现的异常
                pass

        if tasks:
            # 使用return_exceptions=True确保即使某些任务失败也不会影响其他任务
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:  # noqa: BLE001, S110
        # 忽略所有异常，确保不会因为清理过程中的错误导致测试失败
        pass
