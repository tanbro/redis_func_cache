"""Backend resolution: family detection, memoization, and rejection.

These tests run without a live server — resolution is a local operation. The
valkey family is exercised when its extra is installed (it is, with
``--all-extras``); its absence skips those cases instead of failing, so a
minimal ``redis``-only install still validates the core behavior.
"""

import asyncio
import importlib.util

import pytest

from redis_func_cache.adapters import resolve, resolve_async, resolve_sync
from redis_func_cache.typing import is_async_client, is_sync_client

from ._catches import SERVER_URL, bare_async_client, bare_sync_client

has_valkey = importlib.util.find_spec("valkey") is not None
has_glide = importlib.util.find_spec("glide") is not None and importlib.util.find_spec("glide_sync") is not None


def test_bare_sync_client_resolves_to_sync_backend():
    client = bare_sync_client()
    backend = resolve(client)
    assert backend.is_async is False


def test_bare_async_client_resolves_to_async_backend():
    client = bare_async_client()
    backend = resolve(client)
    assert backend.is_async is True


def test_resolution_is_memoized_per_client_instance():
    client = bare_sync_client()
    assert resolve(client) is resolve(client)
    other = bare_sync_client()
    assert resolve(client) is not resolve(other)


def test_unsupported_client_raises_type_error():
    class NotAClient:
        """No client-like methods at all."""

    with pytest.raises(TypeError, match="Unsupported client type"):
        resolve(NotAClient())


def test_none_raises_type_error():
    with pytest.raises(TypeError, match="got None"):
        resolve(None)


def test_resolve_sync_rejects_async_client():
    client = bare_async_client()
    with pytest.raises(TypeError, match="Expected a synchronous redis client, got "):
        resolve_sync(client)


def test_resolve_sync_custom_reason():
    client = bare_async_client()
    with pytest.raises(TypeError, match="The sync execution path requires a synchronous redis client, got "):
        resolve_sync(client, reason="The sync execution path requires a synchronous redis client")


def test_resolve_async_rejects_sync_client():
    client = bare_sync_client()
    with pytest.raises(TypeError, match="Expected an asynchronous redis client, got "):
        resolve_async(client)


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
def test_valkey_family_resolves_to_its_own_backend():
    from valkey import Valkey
    from valkey.asyncio import Valkey as AsyncValkey

    from redis_func_cache.adapters.valkey import AsyncValkeyBackend, ValkeyBackend

    sync_client = Valkey()
    sync_backend = resolve(sync_client)
    async_backend = resolve(AsyncValkey())
    assert type(sync_backend) is ValkeyBackend
    assert sync_backend.is_async is False
    assert type(async_backend) is AsyncValkeyBackend
    assert async_backend.is_async is True
    # The memoization map is shared across families: same instance, same backend.
    assert resolve(sync_client) is sync_backend


@pytest.mark.skipif(not has_valkey, reason="valkey extra is not installed")
def test_valkey_backend_passthrough_calls(mocker):
    """The valkey backend delegates every contract method to the wrapped client."""
    from redis_func_cache.adapters.valkey import ValkeyBackend

    client = mocker.MagicMock()
    backend = ValkeyBackend(client)
    backend.register_script("return 1")
    client.register_script.assert_called_once_with("return 1")
    backend.scan_iter(match="a:*")
    client.scan_iter.assert_called_once_with(match="a:*")
    backend.delete("k1", "k2")
    client.delete.assert_called_once_with("k1", "k2")
    backend.unlink("k1")
    client.unlink.assert_called_once_with("k1")
    backend.scard("s")
    client.scard.assert_called_once_with("s")
    backend.zcard("z")
    client.zcard.assert_called_once_with("z")


@pytest.mark.skipif(not has_glide, reason="glide extra is not installed")
def test_glide_family_resolves_to_its_own_backend():

    from glide import GlideClient  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]
    from glide_sync import GlideClient as SyncGlideClient  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

    from redis_func_cache.adapters.glide import AsyncGlideBackend, GlideBackend

    # GLIDE 2.x requires the ``create`` classmethods: a plain constructor call
    # yields a hollow instance (NULL native pointer).
    sync_client = SyncGlideClient.create(_glide_sync_config(lazy=True))
    async_client = asyncio.run(GlideClient.create(_glide_async_config(lazy=True)))
    sync_backend = resolve(sync_client)
    async_backend = resolve(async_client)
    assert type(sync_backend) is GlideBackend
    assert sync_backend.is_async is False
    assert type(async_backend) is AsyncGlideBackend
    assert async_backend.is_async is True
    assert resolve(sync_client) is sync_backend
    sync_client.close()
    closed = async_client.close()
    if asyncio.iscoroutine(closed):
        asyncio.run(closed)


@pytest.mark.skipif(not has_glide, reason="glide extra is not installed")
def test_glide_backend_shape_adaptation(mocker):
    """GLIDE's list-shaped delete/unlink and invoke_script wrap into contract shapes."""
    from redis_func_cache.adapters.glide import GlideBackend

    client = mocker.MagicMock()
    backend = GlideBackend(client)
    script = backend.register_script("return 1")
    script(keys=("k",), args=(1,))
    called_script, called_kwargs = client.invoke_script.call_args.args[0], client.invoke_script.call_args.kwargs
    # int ARGV entries are encoded the way redis-py's encoder does
    assert called_kwargs == {"keys": ["k"], "args": [b"1"]}
    assert called_script is not None
    backend.delete("k1", "k2")
    client.delete.assert_called_once_with(["k1", "k2"])
    backend.unlink("k1")
    client.unlink.assert_called_once_with(["k1"])
    backend.scard("s")
    client.scard.assert_called_once_with("s")
    backend.zcard("z")
    client.zcard.assert_called_once_with("z")


def _glide_sync_config(lazy: bool = False):
    from urllib.parse import urlparse

    from glide_sync import GlideClientConfiguration, NodeAddress  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

    parsed = urlparse(SERVER_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    return GlideClientConfiguration(addresses=[NodeAddress(host, port)], lazy_connect=lazy)


def _glide_async_config(lazy: bool = False):
    from urllib.parse import urlparse

    from glide import GlideClientConfiguration, NodeAddress  # ty: ignore[import-not-found] # type: ignore[import-not-found]  # pyright: ignore[reportMissingImports]

    parsed = urlparse(SERVER_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    return GlideClientConfiguration(addresses=[NodeAddress(host, port)], lazy_connect=lazy)
