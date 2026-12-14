"""针对 ``purge`` / ``apurge`` 的集成测试。

需要真实 Redis 服务器。
按照设计说明（``docs/adr/0006-purge-scan-unlink.md``）的测试计划：
单策略删除静态键对；多策略经 `SCAN` 枚举并分批 `UNLINK`，
验证删除的键数量准确、活缓存不可再命中。
"""

from uuid import uuid4

import pytest

from redis_func_cache import RedisFuncCache, lru_policy
from redis_func_cache.adapters import create_async_adapter, create_sync_adapter
from redis_func_cache.policies.lru import lru_multiple_policy

from ._catches import async_redis_pool_factory, fresh_sync_client, redis_factory

POLICY_FACTORIES = [(lru_policy,), (lru_multiple_policy,)]


def make_sync_cache(policy) -> RedisFuncCache:
    return RedisFuncCache(uuid4().hex, policy, factory=redis_factory)


def make_async_cache(policy) -> RedisFuncCache:
    return RedisFuncCache(uuid4().hex, policy, factory=async_redis_pool_factory)


def test_single_policy_purge():
    """单策略 purge 删除两个静态键，返回 2，之后重新计算。"""
    cache = make_sync_cache(lru_policy)
    client = fresh_sync_client()

    def echo(x):
        return x

    decorated = cache.decorate(echo)
    assert decorated("a") == "a"

    zset_key, hmap_key = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    assert cache.purge() == 2
    assert sum(client.exists(k) for k in (zset_key, hmap_key)) == 0
    assert decorated("a") == "a"  # 缓存已清空，重新执行


def test_multiple_policy_purge():
    """多策略 purge 经 SCAN 枚举删除所有函数的键对，返回键数。"""
    cache = make_sync_cache(lru_multiple_policy)
    client = fresh_sync_client()

    def echo_a(x):
        return x

    def echo_b(x):
        return x

    cache.decorate(echo_a)("a")
    cache.decorate(echo_b)("b")

    assert cache.purge() == 4  # 每个函数一个 ZSET + 一个 HASH
    pat = f"{cache.prefix}{cache.name}:*"
    assert list(client.scan_iter(match=pat)) == []


def test_multiple_policy_purge_with_small_batch_size():
    """batch_size=1 时分批 UNLINK 仍删除全部键，计数准确。"""
    cache = make_sync_cache(lru_multiple_policy)
    client = fresh_sync_client()

    def echo_a(x):
        return x

    def echo_b(x):
        return x

    cache.decorate(echo_a)("a")
    cache.decorate(echo_b)("b")

    assert cache.purge(batch_size=1) == 4
    pat = f"{cache.prefix}{cache.name}:*"
    assert list(client.scan_iter(match=pat)) == []


def test_purge_on_empty_cache():
    """从未写入的缓存 purge 返回 0。"""
    cache = make_sync_cache(lru_multiple_policy)
    assert cache.purge() == 0


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("policy_factory", POLICY_FACTORIES, ids=["single", "multiple"])
async def test_apurge(policy_factory):
    """``apurge`` 的异步镜像测试。"""
    cache = make_async_cache(policy_factory[0])
    client = async_redis_pool_factory()

    async def echo(x):
        return x

    decorated = cache.decorate(echo)
    assert await decorated("a") == "a"

    assert await cache.apurge(batch_size=1) >= 2
    pat = f"{cache.prefix}{cache.name}:*"
    assert [key async for key in client.scan_iter(match=pat)] == []


def test_purge_one_pair():
    """policy.purge_one_pair 只删除指定键对，其余键对不受影响。"""
    cache = make_sync_cache(lru_multiple_policy)
    client = fresh_sync_client()

    def echo_a(x):
        return x

    def echo_b(x):
        return x

    cache.decorate(echo_a)("a")
    cache.decorate(echo_b)("b")

    pair_a = cache.policy.calc_key_pair(cache.prefix, cache.name, echo_a)
    assert cache.policy.purge_one_pair(create_sync_adapter(client), *pair_a) == 2
    assert sum(client.exists(k) for k in pair_a) == 0

    pair_b = cache.policy.calc_key_pair(cache.prefix, cache.name, echo_b)
    assert sum(client.exists(k) for k in pair_b) == 2  # 另一个函数的键对完好

    # 删除不存在的键对返回 0
    assert cache.policy.purge_one_pair(create_sync_adapter(client), *pair_a) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_apurge_one_pair():
    """``apurge_one_pair`` 的异步镜像测试。"""
    cache = make_async_cache(lru_multiple_policy)
    client = async_redis_pool_factory()

    async def echo(x):
        return x

    decorated = cache.decorate(echo)
    assert await decorated("a") == "a"

    pair = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    assert await cache.policy.apurge_one_pair(create_async_adapter(client), *pair) == 2
    assert sum([await client.exists(k) for k in pair]) == 0
    assert await cache.policy.apurge_one_pair(create_async_adapter(client), *pair) == 0
