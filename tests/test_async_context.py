import asyncio
from uuid import uuid4

import pytest

from redis_func_cache import RedisFuncCache, lru_t_policy

from ._catches import async_redis_pool_factory
from ._mocks import patch_object


@pytest.fixture
def async_redis_client():
    """创建独立的异步Redis客户端"""
    client = async_redis_pool_factory()
    yield client
    # 清理客户端
    try:
        loop = asyncio.get_event_loop()
        if not loop.is_closed():
            closer = getattr(client, "aclose", None) or getattr(client, "close", None)
            if closer is not None:
                result = closer()
                if asyncio.iscoroutine(result):
                    loop.run_until_complete(result)
    except Exception:  # noqa: BLE001, S110
        pass


@pytest.fixture
def cache(async_redis_client):
    """创建独立的缓存实例"""
    cache_instance = RedisFuncCache(__name__, lru_t_policy, factory=lambda: async_redis_client, maxsize=8)
    yield cache_instance
    # 清理缓存
    try:
        loop = asyncio.get_event_loop()
        if not loop.is_closed():
            loop.run_until_complete(cache_instance.apurge())
    except Exception:  # noqa: BLE001, S110
        pass


class TestAsyncContext:
    @pytest.mark.asyncio(loop_scope="session")
    async def test_no_cache(self, cache):
        """测试 no_cache 上下文管理器是否正确禁用读写操作。"""

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        val = uuid4().hex

        # 正常调用，缓存应生效
        assert await echo(val) == val
        with patch_object(cache.policy, "aput") as mock_put:
            assert await echo(val) == val
            mock_put.assert_not_called()

        # 在 no_cache 上下文中调用，缓存应完全禁用
        with cache.no_cache():  # noqa: SIM117
            # 直接调用函数，不经过缓存
            with patch_object(cache.policy, "aget", return_value=None) as mock_get:
                with patch_object(cache.policy, "aput") as mock_put:
                    result = await echo(val)  # 不触发缓存读写
                    # 确保 get 未被调用
                    mock_get.assert_not_called()
                    # 确保 put 未被调用
                    mock_put.assert_not_called()
                    # 确保返回值正确
                    assert result == val

        # 离开上下文后，缓存应恢复正常
        with patch_object(cache.policy, "aget", return_value=cache.serialize(val)) as mock_get:  # noqa: SIM117
            with patch_object(cache.policy, "aput") as mock_put:
                result = await echo(val)
                mock_get.assert_called_once()
                mock_put.assert_not_called()
                assert result == val

    @pytest.mark.asyncio(loop_scope="session")
    async def test_read_only(self, cache):
        """测试 read_only 上下文管理器是否只允许读取操作。"""

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        val = uuid4().hex
        # 先正常调用一次，确保缓存中有值
        assert await echo(val) == val

        # 在 read_only 上下文中调用
        with cache.read_only():  # noqa: SIM117
            # 函数不应该被执行，只应该从缓存中获取
            with patch_object(cache.policy, "aget", return_value=cache.serialize(val)) as mock_get:
                with patch_object(cache.policy, "aput") as mock_put:
                    result = await echo(val)
                    # 确保 get 被调用
                    mock_get.assert_called_once()
                    # 确保 put 未被调用
                    mock_put.assert_not_called()
                    # 确保返回值正确
                    assert result == val

    @pytest.mark.asyncio(loop_scope="session")
    async def test_write_only(self, cache):
        """测试 write_only 上下文管理器是否只允许写入操作。"""

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        val = uuid4().hex
        # 确保缓存中没有值
        await cache.apurge()

        # 在 write_only 上下文中调用
        with cache.write_only():  # noqa: SIM117
            # 函数应该被执行，结果应该被写入缓存
            with patch_object(cache.policy, "aget", return_value=None) as mock_get:
                with patch_object(cache.policy, "aput") as mock_put:
                    result = await echo(val)
                    # 确保 get 未被调用
                    mock_get.assert_not_called()
                    # 确保 put 被调用
                    mock_put.assert_called_once()
                    # 确保返回值正确
                    assert result == val

        # 离开上下文后，缓存应恢复正常
        with patch_object(cache.policy, "aget", return_value=cache.serialize(val)) as mock_get:  # noqa: SIM117
            with patch_object(cache.policy, "aput") as mock_put:
                result = await echo(val)
                mock_get.assert_called_once()
                mock_put.assert_not_called()
                assert result == val

    @pytest.mark.asyncio(loop_scope="session")
    async def test_mode_cross_coroutine(self, cache):
        """测试 mode 在跨 coroutine 环境中的隔离性。"""
        from asyncio import create_task

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        results = {}

        async def coroutine_func():
            # 在子协程中，mode 应该是默认值（可读可写可执行）
            mode = cache.mode
            results["initial_mode"] = (mode.read, mode.write, mode.execute)

            # 在子协程中修改 mode
            with cache.no_cache():
                mode = cache.mode
                results["disabled_mode"] = (mode.read, mode.write, mode.execute)

            # 离开上下文后，mode 应该恢复为默认值
            mode = cache.mode
            results["restored_mode"] = (mode.read, mode.write, mode.execute)

        # 主线程中的 mode 测试
        main_initial_mode = cache.mode

        # 启动子协程
        task = create_task(coroutine_func())
        await task

        # 验证子协程中的 mode 隔离性
        assert results["initial_mode"] == (True, True, True)
        assert results["disabled_mode"] == (False, False, True)  # read=False, write=False, execute=True
        assert results["restored_mode"] == (True, True, True)

        # 主线程中的 mode 测试
        main_after_coroutine_mode = cache.mode

        # 验证主线程中的 mode 未受影响
        assert (main_initial_mode.read, main_initial_mode.write, main_initial_mode.execute) == (True, True, True)
        assert (main_after_coroutine_mode.read, main_after_coroutine_mode.write, main_after_coroutine_mode.execute) == (
            True,
            True,
            True,
        )

    @pytest.mark.asyncio(loop_scope="session")
    async def test_mode_propagates_down_await_chain(self, cache):
        """with 块包住 await 时，mode 应对整条 await 链生效（await 不切换上下文）。"""

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        async def inner():
            # 处于外层 with 的上下文中：mode 已被 no_cache
            assert not cache.mode.read
            assert not cache.mode.write
            return await echo("inner")

        async def outer():
            return await inner()

        with cache.no_cache():
            assert await outer() == "inner"

        # 离开 with 后恢复默认
        assert cache.mode.read and cache.mode.write

    @pytest.mark.asyncio(loop_scope="session")
    async def test_mode_task_snapshot(self, cache):
        """task 的 mode 是创建时刻的快照：创建后再安装的 mode 对 task 不可见，task 内的修改也不外泄。"""
        from asyncio import create_task

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        observed = {}

        async def worker():
            observed["inside_task"] = (cache.mode.read, cache.mode.write)

        # 在 with 之外创建 task：快照是默认 mode
        task = create_task(worker())

        with cache.no_cache():
            observed["outside_during_with"] = (cache.mode.read, cache.mode.write)
            # with 内直接 await 的链路受 no_cache 影响
            with patch_object(cache.policy, "get") as mock_get, patch_object(cache.policy, "put") as mock_put:
                assert await echo("v") == "v"
                mock_get.assert_not_called()
                mock_put.assert_not_called()
            # 但先于 with 创建的 task 看不到后来安装的 mode
            await task

        assert observed["inside_task"] == (True, True)  # 快照，不受 with 影响
        assert observed["outside_during_with"] == (False, False)
        assert cache.mode.read and cache.mode.write  # with 退出后恢复

    @pytest.mark.asyncio(loop_scope="session")
    async def test_stats_context_cross_coroutine(self, cache):
        """stats 与 mode 同界：task 内的 stats_context 不影响外层，外层的也不进入快照之后创建的 task。"""
        from asyncio import create_task

        @cache
        async def echo(x):
            await asyncio.sleep(0)
            return x

        observed = {}

        async def worker_with_stats():
            with cache.stats_context() as stats:
                await echo("a")
                observed["task_stats"] = (stats.count, stats.exec)

        assert await echo("v") == "v"

        # 外层 stats_context 不统计 task 内的操作（task 在其外创建）
        with cache.stats_context() as stats:
            task = create_task(worker_with_stats())
            await task
            await echo("b")

        assert observed["task_stats"] == (1, 1)  # task 只看到自己的一次调用
        assert stats.count == 1  # 外层只统计了自己的 echo("b")
        assert stats.exec == 1
        assert cache._stats.get() is None  # 退出后无残留
