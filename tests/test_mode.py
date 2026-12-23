from dataclasses import FrozenInstanceError, replace
from uuid import uuid4

import pytest

from redis_func_cache.cache import DEFAULT_MODE, Mode, RedisFuncCache
from redis_func_cache.exceptions import CacheMissError

from ._catches import CACHES
from ._mocks import patch_object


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


def test_mode_is_frozen():
    """Mode 是不可变值对象：字段赋值和属性赋值都直接抛错。"""
    mode = Mode()
    with pytest.raises(FrozenInstanceError):
        mode.write = False  # ty: ignore[invalid-assignment]

    cache_mode = Mode(write=False)
    assert not cache_mode.write
    with pytest.raises(FrozenInstanceError):
        cache_mode.read = False  # ty: ignore[invalid-assignment]

    # DEFAULT_MODE 是共享常量，frozen 保证它不可被污染
    assert DEFAULT_MODE == Mode(read=True, write=True, execute=True)


@pytest.mark.parametrize("cache_name,cache", CACHES.items())
def test_mode_property(cache_name: str, cache: RedisFuncCache):
    """mode 属性返回当前上下文活跃的 Mode，只读。"""
    assert cache.mode == DEFAULT_MODE
    with pytest.raises(AttributeError):
        cache.mode = Mode()  # ty: ignore[invalid-assignment]

    with cache.mode_context(replace(cache.mode, write=False)):
        assert cache.mode == Mode(read=True, write=False, execute=True)
    assert cache.mode == DEFAULT_MODE


@pytest.mark.parametrize("cache_name,cache", CACHES.items())
def test_no_cache(cache_name: str, cache: RedisFuncCache):
    """测试 no_cache 上下文管理器是否正确禁用读写操作。"""

    @cache
    def echo(x):
        return x

    val = uuid4().hex
    # 正常调用，缓存应生效
    assert echo(val) == val
    with patch_object(cache.policy, "put") as mock_put:
        assert cache.mode.read
        assert cache.mode.write
        assert echo(val) == val
        mock_put.assert_not_called()

    # 在 no_cache 上下文中调用，函数仍然会被执行，但不会读写缓存
    with cache.no_cache():
        assert not cache.mode.read
        assert not cache.mode.write
        # 直接调用函数，不经过缓存
        with patch_object(cache.policy, "get") as mock_get, patch_object(cache.policy, "put") as mock_put:
            result = echo(val)  # 函数被执行，但不读写缓存
            # 确保 get 未被调用
            mock_get.assert_not_called()
            # 确保 put 未被调用
            mock_put.assert_not_called()
            # 确保返回值正确
            assert result == val

    # 离开上下文后，缓存应恢复正常
    with patch_object(cache.policy, "get", return_value=cache.serialize(val)) as mock_get:  # noqa: SIM117
        with patch_object(cache.policy, "put") as mock_put:
            result = echo(val)
            mock_get.assert_called_once()
            mock_put.assert_not_called()
            assert result == val


@pytest.mark.parametrize("cache_name,cache", CACHES.items())
def test_read_only(cache_name: str, cache: RedisFuncCache):
    """测试 read_only 上下文：命中读缓存不执行函数；未命中抛 CacheMissError 且不写入。"""

    calls = []

    @cache
    def echo(x):
        calls.append(x)
        return x

    val = uuid4().hex

    # 未命中时进入 read_only：函数不执行，抛 CacheMissError，且不写缓存
    with cache.read_only():
        mode = cache.mode
        assert mode.read
        assert not mode.write
        assert not mode.execute
        with pytest.raises(CacheMissError):
            echo(val)
    assert calls == []
    assert cache.get_size() == 0

    # 正常调用一次，填充缓存
    assert echo(val) == val
    assert calls == [val]

    # 命中时进入 read_only：返回缓存值，函数不执行，也不写缓存
    with patch_object(cache.policy, "put") as mock_put:
        with cache.read_only():
            assert echo(val) == val
        mock_put.assert_not_called()
    assert calls == [val]


@pytest.mark.parametrize("cache_name,cache", CACHES.items())
def test_write_only(cache_name: str, cache: RedisFuncCache):
    """测试 write_only 上下文：不读缓存，函数照常执行并写入缓存。"""

    @cache
    def echo(x):
        return x

    val = uuid4().hex

    # 预填充缓存
    assert echo(val) == val

    with cache.write_only():
        mode = cache.mode
        assert not mode.read
        assert mode.write
        assert mode.execute
        with patch_object(cache.policy, "get") as mock_get:
            assert echo(val) == val
            mock_get.assert_not_called()

    # 结果已写入缓存
    assert cache.get_size() == 1


@pytest.mark.parametrize("cache_name,cache", CACHES.items())
def test_mode_cross_thread(cache_name: str, cache: RedisFuncCache):
    """测试 mode 在跨线程环境中的隔离性。"""
    from threading import Thread

    results = {}

    def thread_func():
        # 在子线程中，mode 应该是默认值（可读可写可执行）
        mode = cache.mode
        results["thread_default_mode"] = (mode.read, mode.write, mode.execute)

    # 主线程中的 mode 测试
    main_initial_mode = cache.mode

    # 启动子线程
    thread = Thread(target=thread_func)
    thread.start()
    thread.join()

    # 验证子线程执行结果
    assert "thread_default_mode" in results

    # 验证子线程中的 mode 隔离性
    assert results["thread_default_mode"] == (True, True, True)

    # 主线程中的 mode 测试
    main_after_thread_mode = cache.mode

    # 验证主线程中的 mode 未受影响
    assert (main_initial_mode.read, main_initial_mode.write, main_initial_mode.execute) == (True, True, True)
    assert (main_after_thread_mode.read, main_after_thread_mode.write, main_after_thread_mode.execute) == (
        True,
        True,
        True,
    )
