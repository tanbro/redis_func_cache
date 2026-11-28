import asyncio

import pytest
import pytest_asyncio

from ._catches import (
    BACKEND_UNAVAILABLE,
    FUNC_CACHE_TEST_BACKEND,
    aglide_create_async_clients,
    close_all_async_resources,
)

if BACKEND_UNAVAILABLE:
    # The selected backend's client library has no wheel for this interpreter
    # or platform (e.g. valkey-glide on Python 3.15 / Windows): skip the whole
    # session instead of failing collection.
    pytest.skip(
        f"the {FUNC_CACHE_TEST_BACKEND!r} backend client library is not installed here",
        allow_module_level=True,
    )


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def _create_glide_async_clients():
    """Create the glide async clients once, on the session loop.

    Glide async clients are loop-bound (results resolve on their creation
    loop), so they must be created on — and used from — the same loop the
    async tests run on. All async tests declare ``loop_scope="session"``.
    """
    if FUNC_CACHE_TEST_BACKEND == "glide":
        await aglide_create_async_clients()
    yield


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def cleanup_all_async_resources():
    """在所有测试运行完毕后清理异步资源"""
    yield
    # 尝试获取当前事件循环
    try:
        loop = asyncio.get_event_loop()
        # 如果事件循环未关闭且未运行，则执行清理
        if not loop.is_closed() and not loop.is_running():
            await close_all_async_resources()
    except RuntimeError:
        # 如果没有可用的事件循环，创建一个新的来执行清理
        try:
            new_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(new_loop)
            await close_all_async_resources()
            new_loop.close()
        except Exception:  # noqa: BLE001, S110
            # 忽略任何清理过程中出现的异常
            pass
    except Exception:  # noqa: BLE001, S110
        # 忽略任何其他异常
        pass
