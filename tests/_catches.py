"""Test client factories: the single place a client family is named.

Backend selection — ``FUNC_CACHE_TEST_BACKEND`` (default ``"redis"``):

- ``redis``:  redis-py clients against ``REDIS_URL`` / ``REDIS_CLUSTER_NODES``
- ``valkey``: valkey-py clients against ``VALKEY_URL`` / ``VALKEY_CLUSTER_NODES``

The whole suite runs once per backend, against that family's server: this is
the mechanism that *verifies* each client family against the backend contract
instead of assuming redis-py/valkey-py isomorphism. The cache dicts
(``CACHES``, ``CLUSTER_CACHES``, ...) keep their names across backends so the
test files stay client-agnostic; the historical aliases (``REDIS_URL``,
``REDIS_FACTORY``, ``redis_factory``, ...) name the *family under test* and
are kept so existing test files did not need renaming.

.. versionchanged:: 1.1
    Added the backend switch; previously redis-py was hardwired.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable, Coroutine
from os import getenv
from typing import TYPE_CHECKING, Any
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

__all__ = (
    "ASYNC_CACHES",
    "ASYNC_CLUSTER_NODES",
    "ASYNC_MULTI_CACHES",
    "ASYNC_REDIS_FACTORY",
    "CACHES",
    "CLUSTER_CACHES",
    "CLUSTER_MULTI_CACHES",
    "FUNC_CACHE_TEST_BACKEND",
    "MAXSIZE",
    "MULTI_CACHES",
    "REDIS_CLUSTER_FACTORY",
    "REDIS_CLUSTER_NODES",
    "REDIS_FACTORY",
    "REDIS_POOL",
    "REDIS_URL",
    "SERVER_CLUSTER_NODES",
    "SERVER_URL",
    "AsyncClient",
    "AsyncClusterClient",
    "AsyncClusterNode",
    "AsyncConnectionPool",
    "ClusterNode",
    "ConnectionPool",
    "SyncClient",
    "SyncClusterClient",
    "async_redis_factory",
    "async_redis_pool_factory",
    "bare_async_client",
    "bare_sync_client",
    "close_all_async_resources",
    "close_async_redis_client",
    "redis_factory",
)

if TYPE_CHECKING:
    from redis_func_cache.typing import RedisAsyncClientT, RedisSyncClientT

try:
    from dotenv import load_dotenv
except ImportError as err:
    warn(f"{err} is not installed.")
else:
    load_dotenv()


FUNC_CACHE_TEST_BACKEND = getenv("FUNC_CACHE_TEST_BACKEND", "redis").strip().lower()
"""Which client family the suite binds: ``"redis"`` or ``"valkey"``."""

if FUNC_CACHE_TEST_BACKEND not in ("redis", "valkey"):
    raise ValueError(f"FUNC_CACHE_TEST_BACKEND must be 'redis' or 'valkey', got {FUNC_CACHE_TEST_BACKEND!r}")


def _load_family() -> dict[str, Any]:
    """Import the client family under test.

    The imports live inside a function on purpose: mypy sees two independent
    scopes instead of conflicting declarations of the same names, and each
    backend run binds exactly one family.
    """
    if FUNC_CACHE_TEST_BACKEND == "redis":
        from redis import Redis
        from redis.asyncio import ConnectionPool as AsyncPool
        from redis.asyncio import Redis as AsyncRedis
        from redis.asyncio.cluster import ClusterNode as AsyncNode
        from redis.asyncio.cluster import RedisCluster as AsyncCluster
        from redis.cluster import ClusterNode as Node
        from redis.cluster import RedisCluster as SyncCluster
        from redis.connection import ConnectionPool as SyncPool

        return {
            "SyncClient": Redis,
            "AsyncClient": AsyncRedis,
            "SyncClusterClient": SyncCluster,
            "AsyncClusterClient": AsyncCluster,
            "ConnectionPool": SyncPool,
            "AsyncConnectionPool": AsyncPool,
            "ClusterNode": Node,
            "AsyncClusterNode": AsyncNode,
            "SERVER_URL": getenv("REDIS_URL") or "redis://",
            "SERVER_CLUSTER_NODES": getenv("REDIS_CLUSTER_NODES") or None,
        }
    from valkey import Valkey
    from valkey.asyncio import ConnectionPool as ValkeyAsyncPool
    from valkey.asyncio import Valkey as ValkeyAsyncClient
    from valkey.asyncio.cluster import ClusterNode as ValkeyAsyncNode
    from valkey.asyncio.cluster import ValkeyCluster as ValkeyAsyncCluster
    from valkey.cluster import ClusterNode as ValkeyNode
    from valkey.cluster import ValkeyCluster as ValkeySyncCluster
    from valkey.connection import ConnectionPool as ValkeySyncPool

    return {
        "SyncClient": Valkey,
        "AsyncClient": ValkeyAsyncClient,
        "SyncClusterClient": ValkeySyncCluster,
        "AsyncClusterClient": ValkeyAsyncCluster,
        "ConnectionPool": ValkeySyncPool,
        "AsyncConnectionPool": ValkeyAsyncPool,
        "ClusterNode": ValkeyNode,
        "AsyncClusterNode": ValkeyAsyncNode,
        "SERVER_URL": getenv("VALKEY_URL") or "redis://127.0.0.1:6390",
        "SERVER_CLUSTER_NODES": getenv("VALKEY_CLUSTER_NODES") or None,
    }


_FAMILY = _load_family()

# The family classes under test, typed ``Any``: exactly one family is bound
# per run, and the suite verifies that family in full.
SyncClient: Any = _FAMILY["SyncClient"]
AsyncClient: Any = _FAMILY["AsyncClient"]
SyncClusterClient: Any = _FAMILY["SyncClusterClient"]
AsyncClusterClient: Any = _FAMILY["AsyncClusterClient"]
ConnectionPool: Any = _FAMILY["ConnectionPool"]
AsyncConnectionPool: Any = _FAMILY["AsyncConnectionPool"]
ClusterNode: Any = _FAMILY["ClusterNode"]
AsyncClusterNode: Any = _FAMILY["AsyncClusterNode"]
SERVER_URL: str = _FAMILY["SERVER_URL"]
SERVER_CLUSTER_NODES: str | None = _FAMILY["SERVER_CLUSTER_NODES"]

# Historical aliases: the family under test, whatever it is.
Redis = SyncClient
AsyncRedis = AsyncClient
REDIS_URL = SERVER_URL
REDIS_CLUSTER_NODES = SERVER_CLUSTER_NODES


sync_pool: ConnectionPool | None = None
sync_client_instance: SyncClient | None = None
async_client_instance: AsyncClient | None = None


def bare_sync_client() -> SyncClient:
    """A bare sync client of the family under test, for pre-connect validation tests."""
    return SyncClient()


def bare_async_client() -> AsyncClient:
    """A bare async client of the family under test, for pre-connect validation tests."""
    return AsyncClient()


def redis_factory(**kwargs):
    """返回包在进程级共享连接池之上的客户端。

    与 cache.py 文档一致：factory 每次访问都会被调用，应当返回共享池上的
    轻量包装，而不是每次新建连接池。
    """
    global sync_pool
    if sync_pool is None:
        sync_pool = ConnectionPool.from_url(SERVER_URL)
    return SyncClient(connection_pool=sync_pool)


def async_redis_factory(**kwargs):
    global async_client_instance
    if async_client_instance is None:
        async_client_instance = AsyncClient.from_url(SERVER_URL)
    return async_client_instance


async def close_async_redis_client():
    """关闭全局异步客户端连接"""
    global async_client_instance
    if async_client_instance is not None:
        # 使用 aclose() 而不是 close() 以避免弃用警告
        if aclose := getattr(async_client_instance, "aclose", None):
            await aclose()
        else:
            await async_client_instance.close()
        async_client_instance = None


MAXSIZE = 8

REDIS_POOL = ConnectionPool.from_url(SERVER_URL)
REDIS_FACTORY = lambda: SyncClient(connection_pool=REDIS_POOL)

# 异步连接绑定创建时的事件循环，池不能跨 loop 复用
# （pytest-asyncio 每测试独立 loop）；但同一 loop 内应当像生产环境一样共享池，
# 而不是 factory 每次访问都新建。因此按运行中的 loop 缓存池，loop 结束后清理。
async_loop_pools: dict[int, tuple] = {}


def async_redis_pool_factory(**kwargs):
    """返回包在当前事件循环共享连接池之上的异步客户端。

    与同步侧和 cache.py 文档一致：factory 每次访问都会被调用，应当返回共享
    池上的轻量包装；池本身按事件循环隔离。
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # 无事件循环的上下文（如类型守卫测试）只构造客户端、不发起请求，一次性新建即可
        return AsyncClient.from_url(SERVER_URL)
    entry = async_loop_pools.get(id(loop))
    if entry is not None and entry[0]() is loop:
        return AsyncClient(connection_pool=entry[1])
    for key, (ref, _) in list(async_loop_pools.items()):
        pooled_loop = ref()
        if pooled_loop is None or pooled_loop.is_closed():
            del async_loop_pools[key]
    pool = AsyncConnectionPool.from_url(SERVER_URL)
    async_loop_pools[id(loop)] = (weakref.ref(loop), pool)
    return AsyncClient(connection_pool=pool)


ASYNC_REDIS_FACTORY = async_redis_pool_factory

# 解析集群节点
CLUSTER_NODES: list[ClusterNode] = []
ASYNC_CLUSTER_NODES: list[AsyncClusterNode] = []
CLUSTER_CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {}
CLUSTER_MULTI_CACHES: dict[str, RedisFuncCache[RedisSyncClientT]] = {}

if SERVER_CLUSTER_NODES:
    CLUSTER_NODES = [
        ClusterNode(cluster.split(":")[-2], int(cluster.split(":")[-1])) for cluster in SERVER_CLUSTER_NODES.split()
    ]
    ASYNC_CLUSTER_NODES = [
        AsyncClusterNode(cluster.split(":")[-2], int(cluster.split(":")[-1]))
        for cluster in SERVER_CLUSTER_NODES.split()
    ]

    cluster_client_instance: SyncClusterClient | None = None

    def cluster_client_factory(**kwargs):
        """集群客户端按进程单例复用：拓扑发现开销大，不宜每次访问重建。"""
        global cluster_client_instance
        if cluster_client_instance is None:
            cluster_client_instance = SyncClusterClient(startup_nodes=CLUSTER_NODES)  # type: ignore[abstract,arg-type]
        return cluster_client_instance

    REDIS_CLUSTER_FACTORY: Callable[[], SyncClusterClient] = cluster_client_factory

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
        # 关闭全局异步客户端
        await close_async_redis_client()

        # 关闭所有异步缓存实例中的客户端连接
        tasks: list[Coroutine] = []  # type:ignore[annotation-unchecked]
        for cache in ASYNC_CACHES.values():
            client = cache.get_redis_client()
            assert is_async_client(client)
            try:
                if aclose := getattr(client, "aclose", None):
                    tasks.append(aclose())
                elif hasattr(client, "close"):
                    tasks.append(client.close())
            except Exception:  # noqa: BLE001, S110
                # 忽略单个客户端关闭过程中可能出现的异常
                pass

        for cache in ASYNC_MULTI_CACHES.values():
            client = cache.get_redis_client()
            assert is_async_client(client)
            try:
                if aclose := getattr(client, "aclose", None):
                    tasks.append(aclose())
                elif hasattr(client, "close"):
                    tasks.append(client.close())
            except Exception:  # noqa: BLE001, S110
                # 忽略单个客户端关闭过程中可能出现的异常
                pass

        if tasks:
            # 使用return_exceptions=True确保即使某些任务失败也不会影响其他任务
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:  # noqa: BLE001, S110
        # 忽略所有异常，确保不会因为清理过程中的错误导致测试失败
        pass
