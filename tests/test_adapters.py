"""Adapter resolution: family detection, rejection, and ownership.

These tests run without a live server — resolution is a local operation. The
valkey family is exercised when its extra is installed (it is, with
``--all-extras``); its absence skips those cases instead of failing, so a
minimal ``redis``-only install still validates the core behavior.
"""

import asyncio
import gc
import importlib.util
import weakref

import pytest

from redis_func_cache import RedisFuncCache
from redis_func_cache.adapters import (
    create_adapter,
    create_async_adapter,
    create_sync_adapter,
    is_async_client,
    is_sync_client,
)
from redis_func_cache.policies.lru import lru_t_policy

from ._catches import SERVER_URL, bare_async_client, bare_sync_client

has_valkey = importlib.util.find_spec("valkey") is not None
has_glide = importlib.util.find_spec("glide") is not None and importlib.util.find_spec("glide_sync") is not None


def test_bare_sync_client_creates_sync_adapter():
    client = bare_sync_client()
    adapter = create_adapter(client)
    assert adapter.is_async is False


def test_bare_async_client_creates_async_adapter():
    client = bare_async_client()
    adapter = create_adapter(client)
    assert adapter.is_async is True


def test_construction_is_pure_per_call():
    # Construction is a pure function: the cache facade owns the returned
    # adapter, so nothing here memoizes.
    client = bare_sync_client()
    assert create_adapter(client) is not create_adapter(client)
    other = bare_sync_client()
    assert create_adapter(client) is not create_adapter(other)


def test_cache_owns_adapter_for_fixed_client():
    # Fixed-client mode: the cache creates the adapter once per nature and
    # holds it for its own lifetime.
    client = bare_sync_client()
    cache = RedisFuncCache(__name__, lru_t_policy, client=client)
    assert cache._create_sync_adapter() is cache._create_sync_adapter()


def test_dropped_cache_and_client_are_collected():
    # Regression: no module-level registry may keep the client — and through
    # it the adapter and its scripts — alive after the cache is gone. The
    # adapter's owner is the cache; the chain cache → adapter → client must
    # collapse as soon as the cache becomes unreachable.
    client = bare_sync_client()
    client_wref = weakref.ref(client)
    cache = RedisFuncCache(__name__, lru_t_policy, client=client)
    cache_wref = weakref.ref(cache)
    adapter = cache._create_sync_adapter()
    adapter_wref = weakref.ref(adapter)
    del cache, client, adapter
    gc.collect()
    assert client_wref() is None
    assert adapter_wref() is None
    assert cache_wref() is None


def test_unsupported_client_raises_type_error():
    class NotAClient:
        """No client-like methods at all."""

    with pytest.raises(TypeError, match="Unsupported client type"):
        create_adapter(NotAClient())  # ty: ignore[invalid-argument-type] # pyright: ignore[reportArgumentType]


def test_none_raises_type_error():
    with pytest.raises(TypeError, match="got None"):
        create_adapter(None)  # ty: ignore[invalid-argument-type] # pyright: ignore[reportArgumentType]


def test_create_sync_adapter_rejects_async_client():
    client = bare_async_client()
    with pytest.raises(TypeError, match="Expected a synchronous redis client, got "):
        create_sync_adapter(client)


def test_create_async_adapter_rejects_sync_client():
    client = bare_sync_client()
    with pytest.raises(TypeError, match="Expected an asynchronous redis client, got "):
        create_async_adapter(client)


def test_capability_guards_agree_with_resolution():
    sync_client = bare_sync_client()
    async_client = bare_async_client()
    assert is_sync_client(sync_client)
    assert is_async_client(async_client)
    assert not is_async_client(sync_client)
    assert not is_sync_client(async_client)


def test_capability_guard_raises_for_unresolvable_object():
    class NoCommands:
        """Not even ``execute_command`` to probe."""

    with pytest.raises(TypeError, match="synchronous or asynchronous"):
        is_async_client(NoCommands())


@pytest.mark.skipif(not has_valkey, reason="valkey extra is not installed")
def test_valkey_family_creates_its_own_adapter():
    from valkey import Valkey
    from valkey.asyncio import Valkey as AsyncValkey

    from redis_func_cache.adapters.valkey import AsyncValkeyAdapter, ValkeyAdapter

    sync_client = Valkey()
    sync_backend = create_adapter(sync_client)
    async_backend = create_adapter(AsyncValkey())
    assert type(sync_backend) is ValkeyAdapter
    assert sync_backend.is_async is False
    assert type(async_backend) is AsyncValkeyAdapter
    assert async_backend.is_async is True


@pytest.mark.skipif(not has_valkey, reason="valkey extra is not installed")
def test_valkey_backend_passthrough_calls(mocker):
    """The valkey adapter delegates every contract method to the wrapped client."""
    from redis_func_cache.adapters.valkey import ValkeyAdapter

    client = mocker.MagicMock()
    adapter = ValkeyAdapter(client)
    adapter.run_script("return 1", keys=(), args=())
    client.register_script.assert_called_once_with("return 1")
    adapter.scan_iter(match="a:*")
    client.scan_iter.assert_called_once_with(match="a:*")
    adapter.delete("k1", "k2")
    client.delete.assert_called_once_with("k1", "k2")
    adapter.unlink("k1")
    client.unlink.assert_called_once_with("k1")
    adapter.scard("s")
    client.scard.assert_called_once_with("s")
    adapter.zcard("z")
    client.zcard.assert_called_once_with("z")


@pytest.mark.skipif(not has_glide, reason="glide extra is not installed")
def test_glide_family_creates_its_own_adapter():

    from glide import GlideClient
    from glide_sync import GlideClient as SyncGlideClient

    from redis_func_cache.adapters.glide import AsyncGlideAdapter, GlideAdapter

    # GLIDE 2.x requires the ``create`` classmethods: a plain constructor call
    # yields a hollow instance (NULL native pointer).
    sync_client = SyncGlideClient.create(_glide_sync_config(lazy=True))
    async_client = asyncio.run(GlideClient.create(_glide_async_config(lazy=True)))
    sync_backend = create_adapter(sync_client)
    async_backend = create_adapter(async_client)
    assert type(sync_backend) is GlideAdapter
    assert sync_backend.is_async is False
    assert type(async_backend) is AsyncGlideAdapter
    assert async_backend.is_async is True
    sync_client.close()
    closed = async_client.close()
    if asyncio.iscoroutine(closed):
        asyncio.run(closed)


@pytest.mark.skipif(not has_glide, reason="glide extra is not installed")
def test_glide_backend_shape_adaptation(mocker):
    """GLIDE's list-shaped delete/unlink and invoke_script wrap into contract shapes."""
    from redis_func_cache.adapters.glide import GlideAdapter

    client = mocker.MagicMock()
    adapter = GlideAdapter(client)
    adapter.run_script("return 1", keys=("k",), args=(1,))
    called_script, called_kwargs = client.invoke_script.call_args.args[0], client.invoke_script.call_args.kwargs
    # int ARGV entries are encoded the way redis-py's encoder does
    assert called_kwargs == {"keys": ["k"], "args": [b"1"]}
    assert called_script is not None
    adapter.delete("k1", "k2")
    client.delete.assert_called_once_with(["k1", "k2"])
    adapter.unlink("k1")
    client.unlink.assert_called_once_with(["k1"])
    adapter.scard("s")
    client.scard.assert_called_once_with("s")
    adapter.zcard("z")
    client.zcard.assert_called_once_with("z")


def _glide_sync_config(lazy: bool = False):
    from urllib.parse import urlparse

    from glide_sync import GlideClientConfiguration, NodeAddress

    parsed = urlparse(SERVER_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    return GlideClientConfiguration(addresses=[NodeAddress(host, port)], lazy_connect=lazy)


def _glide_async_config(lazy: bool = False):
    from urllib.parse import urlparse

    from glide import GlideClientConfiguration, NodeAddress

    parsed = urlparse(SERVER_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    return GlideClientConfiguration(addresses=[NodeAddress(host, port)], lazy_connect=lazy)
