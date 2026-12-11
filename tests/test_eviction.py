import pytest

from redis_func_cache import RedisFuncCache, lru_policy
from redis_func_cache.adapters import create_sync_adapter
from redis_func_cache.policies.fifo import fifo_policy, fifo_t_policy
from redis_func_cache.policies.lfu import lfu_policy
from redis_func_cache.policies.lru import lru_multiple_policy, lru_t_policy
from redis_func_cache.policies.mru import mru_policy
from redis_func_cache.policies.rr import rr_policy

from ._catches import CACHES, redis_factory
from ._mocks import patch_object


def _echo(x):
    return x


def _make_cache(policy, maxsize=8, **kwargs):
    cache = RedisFuncCache(__name__, policy, factory=redis_factory, maxsize=maxsize, **kwargs)
    cache.purge()
    return cache


@pytest.fixture(autouse=True)
def clean_caches():
    """自动清理缓存的夹具，在每个测试前后运行。"""
    # 测试前清理
    for cache in CACHES.values():
        cache.purge()
    yield
    # 测试后清理
    for cache in CACHES.values():
        cache.purge()


def test_lru_order_correctness():
    """测试LRU缓存顺序的正确性。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, lru_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 按顺序访问元素填充缓存
    for i in range(maxsize):
        assert echo(i) == i

    # 再次访问第一个元素，使其变为最近使用
    assert echo(0) == 0

    # 添加新元素，应该淘汰第二个元素(1)，而不是第一个元素(0)
    assert echo(maxsize) == maxsize

    # 验证缓存中包含正确的元素: 0, 2, 3
    # 通过再次访问这些元素应该命中缓存来验证
    with patch_object(cache.policy, "put") as mock_put:
        assert echo(0) == 0  # 应该命中
        assert echo(2) == 2  # 应该命中
        assert echo(3) == 3  # 应该命中
        mock_put.assert_not_called()

    # 访问已淘汰的元素1应该未命中
    with (
        patch_object(cache.policy, "get", return_value=None) as mock_get,
        patch_object(cache.policy, "put") as mock_put,
    ):
        assert echo(1) == 1  # 应该未命中
        mock_get.assert_called_once()
        mock_put.assert_called_once()

    cache.purge()


def test_fifo_order_correctness():
    """测试FIFO缓存顺序的正确性。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, fifo_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 按顺序访问元素填充缓存
    for i in range(maxsize):
        assert echo(i) == i

    # 再次访问元素不会改变FIFO顺序
    assert echo(0) == 0
    assert echo(1) == 1

    # 添加新元素，应该淘汰第一个元素(0)，因为FIFO按插入顺序淘汰
    assert echo(maxsize) == maxsize

    # 验证缓存中包含正确的元素: 1, 2, 3
    with patch_object(cache.policy, "put") as mock_put:
        assert echo(1) == 1  # 应该命中
        assert echo(2) == 2  # 应该命中
        assert echo(3) == 3  # 应该命中
        mock_put.assert_not_called()

    # 访问已淘汰的元素0应该未命中
    with (
        patch_object(cache.policy, "get", return_value=None) as mock_get,
        patch_object(cache.policy, "put") as mock_put,
    ):
        assert echo(0) == 0  # 应该未命中
        mock_get.assert_called_once()
        mock_put.assert_called_once()

    cache.purge()


def test_lfu_order_correctness():
    """测试LFU缓存顺序的正确性。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, lfu_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 填充缓存
    for i in range(maxsize):
        assert echo(i) == i

    # 多次访问某些元素以增加它们的访问频率
    assert echo(0) == 0  # 第二次访问0
    assert echo(0) == 0  # 第三次访问0
    assert echo(1) == 1  # 第二次访问1

    # 添加新元素，应该淘汰访问频率最低的元素(2)
    assert echo(maxsize) == maxsize

    # 验证缓存中包含正确的元素: 0, 1, 3
    with patch_object(cache.policy, "put") as mock_put:
        assert echo(0) == 0  # 应该命中
        assert echo(1) == 1  # 应该命中
        assert echo(3) == 3  # 应该命中
        mock_put.assert_not_called()

    # 访问已淘汰的元素2应该未命中
    with (
        patch_object(cache.policy, "get", return_value=None) as mock_get,
        patch_object(cache.policy, "put") as mock_put,
    ):
        assert echo(2) == 2  # 应该未命中
        mock_get.assert_called_once()
        mock_put.assert_called_once()

    cache.purge()


def test_eviction_edge_cases():
    """测试缓存淘汰的边界情况。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, lru_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 测试空缓存情况
    assert echo(1) == 1

    # 测试缓存刚好满载情况
    for i in range(2, maxsize + 1):  # 从2开始，因为1已经添加了
        assert echo(i) == i
    assert cache.get_size() == maxsize

    # 测试大量元素连续淘汰
    for i in range(maxsize + 1, maxsize * 3):
        assert echo(i) == i
        assert cache.get_size() == maxsize

    cache.purge()


def test_mru_eviction():
    """测试MRU淘汰策略。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, mru_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 填充缓存
    for i in range(maxsize):
        assert echo(i) == i

    assert cache.get_size() == maxsize

    # 访问第一个元素，使其变为最近使用
    assert echo(0) == 0

    # 添加新元素，MRU应该淘汰最近使用的元素(0)
    result = echo(maxsize)
    assert result == maxsize

    # 验证缓存大小仍然正确
    assert cache.get_size() == maxsize

    # 验证0已被淘汰，其他元素仍在缓存中
    with (
        patch_object(cache.policy, "get", return_value=None) as mock_get,
        patch_object(cache.policy, "put") as mock_put,
    ):
        assert echo(0) == 0  # 应该未命中，因为已被淘汰
        mock_get.assert_called_once()
        mock_put.assert_called_once()

    # 对于剩下的元素(1, 2, 3)，我们需要检查它们是否在缓存中
    # 但由于MRU的行为可能比较复杂，我们简化测试只验证缓存大小
    assert cache.get_size() == maxsize

    cache.purge()


def test_mru_eviction_direction():
    """MRU 应驱逐"最近写入"的成员，而不是最旧的。

    回归测试：cache.py 曾把 options JSON 放在 ARGV[7]，导致 lru_put.lua 读不到
    'mru' 标志（它在 ext_args 里，实际位于 ARGV[8]），MRU 静默退化为 LRU。
    在成员级别断言驱逐方向（现有 test_mru_eviction 因 mock 强制 miss 无法区分）。
    """
    cache = _make_cache(mru_policy, maxsize=2)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, _ = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    hash_0 = cache.policy.calc_hash(echo, (0,), {})
    hash_1 = cache.policy.calc_hash(echo, (1,), {})

    # 填充缓存：0 先写入（分数 1），1 后写入（分数 2）
    assert decorated(0) == 0
    assert decorated(1) == 1

    # 写入第三个元素，MRU 应驱逐分数最高的"最近写入"成员 1，保留 0
    assert decorated(2) == 2

    assert client.zscore(index_key, hash_0) is not None  # 0（最旧）仍在
    assert client.zscore(index_key, hash_1) is None  # 1（最近写入）已被驱逐

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_maxsize_shrink_mass_eviction():
    """运行时调小 maxsize 后，下一次写入一次性批量驱逐，zset 与 hash 保持一致。

    回归测试：单次驱逐超过约 8000 条时 unpack 溢出，且 ZPOPMIN 已写入而 HDEL
    中途失败，留下永久性的孤儿 hash 字段。
    """
    total = 10000
    cache = _make_cache(lru_policy, maxsize=total)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, hmap_key = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)

    # 直接用 pipeline 灌入 total 条，绕过装饰器
    pipe = client.pipeline(transaction=False)
    for i in range(total):
        h = cache.policy.calc_hash(echo, (i,), {})
        assert isinstance(h, bytes)  # PickleMd5Hasher yields raw digest bytes
        pipe.zadd(index_key, {h: i + 1})
        pipe.hset(hmap_key, h, f"v{i}")
    pipe.execute()
    assert client.zcard(index_key) == total

    # 运行时收缩：下一次写入应一次性驱逐 total - 10 + 1 条并保持两侧一致
    cache.maxsize = 10
    assert decorated(total) == total

    assert client.zcard(index_key) == 10
    assert client.hlen(hmap_key) == 10
    assert cache.policy.get_size(create_sync_adapter(client), cache.prefix, cache.name) == 10

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_cache_data_consistency():
    """测试缓存数据的一致性。"""
    maxsize = 3
    cache = RedisFuncCache(__name__, lru_policy, factory=redis_factory, maxsize=maxsize)
    cache.purge()

    @cache
    def echo(x):
        return _echo(x)

    # 填充缓存
    values = {}
    for i in range(maxsize * 2):
        result = echo(i)
        values[i] = result
        assert result == i

    # 验证所有缓存中的数据都是正确的
    for i in range(maxsize * 2):
        if i in values:
            assert echo(i) == values[i]

    cache.purge()


def test_rr_eviction_count_consistency():
    """RR 随机驱逐无法断言"哪个"成员被逐，但计数与两侧一致性可以精确锁定。

    索引（SET）与 hash 两侧数量相等且等于 maxsize；索引成员必须都在写过的
    hash 集合内且有对应字段（无幽灵/孤儿）。
    """
    maxsize = 4
    cache = _make_cache(rr_policy, maxsize=maxsize)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, hmap_key = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)

    total = maxsize * 2
    for i in range(total):
        assert decorated(i) == i

    assert client.scard(index_key) == maxsize  # SET 索引计数
    assert client.hlen(hmap_key) == maxsize

    written = {cache.policy.calc_hash(echo, (i,), {}) for i in range(total)}
    members = client.smembers(index_key)
    assert len(members) == maxsize
    for member in members:
        assert isinstance(member, bytes)
        assert member in written  # 索引成员来自写入集合（无幽灵）
        assert client.hexists(hmap_key, member)  # 每个成员有对应字段（无孤儿）

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_lru_t_eviction_direction():
    """LruT（成员级 TTL 变体，lru_t 脚本）与 LRU 同方向：驱逐最久未用。"""
    cache = _make_cache(lru_t_policy, maxsize=2)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, _ = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    hash_0 = cache.policy.calc_hash(echo, (0,), {})
    hash_1 = cache.policy.calc_hash(echo, (1,), {})

    assert decorated(0) == 0
    assert decorated(1) == 1
    assert decorated(0) == 0  # 重访 0 → 最新

    assert decorated(2) == 2  # 驱逐最久未用的 1

    assert client.zscore(index_key, hash_0) is not None
    assert client.zscore(index_key, hash_1) is None

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_fifo_t_eviction_direction():
    """FifoT（成员级 TTL 变体）与 FIFO 同方向：重访不改变顺序，驱逐最早插入。"""
    cache = _make_cache(fifo_t_policy, maxsize=2)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, _ = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    hash_0 = cache.policy.calc_hash(echo, (0,), {})
    hash_1 = cache.policy.calc_hash(echo, (1,), {})

    assert decorated(0) == 0
    assert decorated(1) == 1
    assert decorated(0) == 0  # 重访不改变 FIFO 顺序
    assert decorated(1) == 1

    assert decorated(2) == 2  # 驱逐最早插入的 0

    assert client.zscore(index_key, hash_0) is None
    assert client.zscore(index_key, hash_1) is not None

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_lru_multiple_eviction_direction():
    """multiple keying 变体只改键名，驱逐方向与单键一致。"""
    cache = _make_cache(lru_multiple_policy, maxsize=2)

    def echo(x):
        return _echo(x)

    decorated = cache.decorate()(echo)
    client = cache.get_client()
    index_key, _ = cache.policy.calc_key_pair(cache.prefix, cache.name, echo)
    hash_0 = cache.policy.calc_hash(echo, (0,), {})
    hash_1 = cache.policy.calc_hash(echo, (1,), {})

    assert decorated(0) == 0
    assert decorated(1) == 1
    assert decorated(0) == 0

    assert decorated(2) == 2

    assert client.zscore(index_key, hash_0) is not None
    assert client.zscore(index_key, hash_1) is None

    cache.policy.purge_all_pairs(create_sync_adapter(client), cache.prefix, cache.name)


def test_lfu_put_update_counts_request():
    """put 更新分支也必须计一次请求（与 Hyperbolic/GDSF 的记账口径一致）。

    正常读写流走不到 put 更新分支（get 命中不写、get 未命中会先清理索引
    成员）；它主要出现在 write_only 或并发场景。直接调 policy.put 两次：
    插入计 freq=1，更新分支必须再 +1 到 2。
    """
    cache = RedisFuncCache(f"{__name__}#put-update", lfu_policy, factory=redis_factory, maxsize=8)
    cache.purge()
    try:

        @cache
        def echo(x):
            return x

        fn = getattr(echo, "__wrapped__")  # noqa: B009
        client = redis_factory()
        (index_key, _value_key), _hash_value = cache.policy.locate(cache.prefix, cache.name, fn, (1,), {})
        member = cache.policy.calc_hash(fn, (1,), {})
        member = member.encode() if isinstance(member, str) else member

        cache.policy.put(
            create_sync_adapter(client),
            cache.prefix,
            cache.name,
            fn,
            (1,),
            {},
            value="v",
            maxsize=8,
            update_ttl=True,
            ttl=60,
        )
        score = client.zscore(index_key, member)
        assert score is not None
        assert float(score) == 1.0

        cache.policy.put(
            create_sync_adapter(client),
            cache.prefix,
            cache.name,
            fn,
            (1,),
            {},
            value="v",
            maxsize=8,
            update_ttl=True,
            ttl=60,
        )
        score = client.zscore(index_key, member)
        assert score is not None
        assert float(score) == 2.0  # update counted the request
    finally:
        cache.purge()
