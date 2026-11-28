"""Constructor-level validation: key-fragment characters and client sync/async kind.

None of these tests need a live Redis server: every rejection happens before
the first command is issued. The client family follows
``FUNC_CACHE_TEST_BACKEND`` (see ``tests/_catches.py``).
"""

import asyncio
from collections.abc import Generator

import pytest

from redis_func_cache import RedisFuncCache, lru_policy

from ._catches import bare_async_client, bare_sync_client

BAD_FRAGMENTS = [
    "with-star*",
    "with-question?",
    "with-bracket[",
    "with-backslash\\",
    "with-open-brace{",
    "with-close-brace}",
]


@pytest.fixture
def sync_client() -> Generator:
    client = bare_sync_client()
    yield client
    client.close()


@pytest.fixture
def async_client() -> Generator:
    client = bare_async_client()
    yield client
    # release resources without touching the network; use a private loop so
    # the session-level current-loop state managed by conftest stays intact.
    # Family-tolerant: redis-py/valkey-py clients have a connection_pool to
    # detach; glide clients have a close()/aclose() instead.
    loop = asyncio.new_event_loop()
    try:
        closer = getattr(client, "aclose", None) or getattr(client, "close", None)
        if closer is not None:
            result = closer()
            if asyncio.iscoroutine(result):
                loop.run_until_complete(result)
        pool = getattr(client, "connection_pool", None)
        if pool is not None and hasattr(pool, "disconnect"):
            loop.run_until_complete(pool.disconnect())
    finally:
        loop.close()


@pytest.mark.parametrize("fragment", BAD_FRAGMENTS)
def test_prefix_rejects_glob_and_hash_tag_characters(sync_client, fragment):
    with pytest.raises(ValueError, match="glob or hash-tag"):
        RedisFuncCache(name="validation-test", policy=lru_policy, redis_client=sync_client, prefix=fragment)


@pytest.mark.parametrize("fragment", BAD_FRAGMENTS)
def test_name_rejects_glob_and_hash_tag_characters(sync_client, fragment):
    with pytest.raises(ValueError, match="glob or hash-tag"):
        RedisFuncCache(name=fragment, policy=lru_policy, redis_client=sync_client)


def test_prefix_and_name_accept_plain_fragments(sync_client):
    cache = RedisFuncCache(name="app-1", policy=lru_policy, redis_client=sync_client, prefix="rfc:")
    assert cache.prefix == "rfc:"
    assert cache.name == "app-1"


def test_sync_decorated_function_rejects_async_client(async_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=async_client)

    @cache
    def echo(x):
        return x

    with pytest.raises(TypeError, match="synchronous redis client"):
        echo(1)


@pytest.mark.asyncio(loop_scope="function")
async def test_async_decorated_function_rejects_sync_client(sync_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=sync_client)

    @cache
    async def aecho(x):
        return x

    with pytest.raises(TypeError, match="asynchronous redis client"):
        await aecho(1)


def test_purge_rejects_wrong_client_kind(async_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=async_client)
    with pytest.raises(TypeError, match="synchronous"):
        cache.purge(redis_client=async_client)


@pytest.mark.asyncio(loop_scope="function")
async def test_apurge_rejects_wrong_client_kind(sync_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=sync_client)
    with pytest.raises(TypeError, match="asynchronous"):
        await cache.apurge(redis_client=sync_client)


def test_get_size_rejects_wrong_client_kind(async_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=async_client)
    with pytest.raises(TypeError, match="synchronous"):
        cache.get_size(redis_client=async_client)


def test_vacuum_rejects_wrong_client_kind(async_client):
    cache = RedisFuncCache("validation-test", lru_policy, redis_client=async_client)
    with pytest.raises(TypeError, match="synchronous"):
        cache.vacuum(redis_client=async_client)
