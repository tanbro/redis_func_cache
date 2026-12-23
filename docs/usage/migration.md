# Migration Guide

## v1.x → v2.x

### Cache mode API (ADR 0009)

`Mode` is now a **frozen** dataclass, and the get/set raw API is gone in favor
of a read-only property plus context managers:

- `Mode.exec` is renamed to `Mode.execute`.
- `cache.get_mode()` is replaced by the read-only `mode` property
  (`cache.mode`). It returns the active mode directly — no copy is needed
  because the value is immutable. Build a variant with
  `dataclasses.replace(cache.mode, write=False)` or a literal `Mode(...)`.
- `cache.set_mode()` / `cache.reset_mode()` are removed. The only way to
  activate a mode is `mode_context()` (or its wrappers `no_cache()` /
  `read_only()` / `write_only()`), which restores the previous mode on exit.

**Old (v1.x):**

```python
mode = cache.get_mode()
mode.write = False
with cache.mode_context(mode):
    ...
```

**New (v2.x):**

```python
from dataclasses import replace

with cache.mode_context(replace(cache.mode, write=False)):
    ...
```

Mutating a `Mode` (or assigning to `cache.mode`) now raises immediately,
instead of silently modifying a copy that never takes effect.

### Handler protocols split by execution path (ADR 0008)

The paired `a`-prefixed async hooks (`abefore_serialize`, `aafter_deserialize`,
...) on one protocol are replaced by two protocols with identically named
methods: `HandlerProtocol` / `BaseHandler` for the synchronous path and
`AsyncHandlerProtocol` / `AsyncBaseHandler` for the asynchronous path, whose
four hooks are `async def`. A handler now serves one execution path, mirroring
the cache's own sync-client/sync-cache rule.

## v0.x → v1.x

v1.0 replaces the mixin-based policy architecture with **composition**. The
everyday decorator API — pick a built-in policy, pass it to `RedisFuncCache`,
decorate with a bare `@cache` — is unchanged:

```python
cache = RedisFuncCache("my-cache", lru_policy, factory=factory)

@cache
def my_func(x): ...
```

Built-in policies are now preset `Policy` **instances** (previously classes you
instantiated): pass `lru_policy` itself, not `lru_policy()`. Policies are
completely stateless — the key namespace is an argument of every policy method,
so sharing a preset instance across caches (or processes) is safe and requires
no copying. Key names, hash values, Lua scripts and the ARGV layout are
unchanged — existing Redis data stays readable (golden tests pin this contract).

### Summary of Changes

- The `mixins/` package (`hash.py`, `scripts.py`) and `policies/abstract.py` /
  `policies/base.py` are removed.
- New components: `keying.py` (`SingleKeying`, `MultipleKeying`,
  `ClusterSingleKeying`, `ClusterMultipleKeying`), `hashing.py`
  (`Hasher`, `HashConfig`, presets such as `PickleMd5Hasher`) and
  `scripts.py` (`LruScripts`, `RrScripts`, ...).
- `Policy(keying, hasher, scripts)` composes the three dimensions and exposes
  the same facade the cache calls (`calc_key_pair`, `calc_hash`, `purge_all_pairs`,
  `get_size`, `vacuum_all_pairs`, ...).
- The hash factory `make_hash_mixin` is replaced by
  :func:`~redis_func_cache.hashing.make_hasher`; `make_scripts_mixin`
  is removed (a :class:`~redis_func_cache.scripts.Scripts` subclass is the way).
- `get_size`/`aget_size` report the index-structure cardinality (ZCARD, SCARD
  for RR) instead of HLEN, matching what `maxsize` enforcement uses.
- Policy methods that talk to Redis take the **adapter** as an explicit first
  parameter named `adapter` (the object `redis_func_cache.adapters.create_adapter` builds from your client), and the key namespace as explicit `prefix` /
  `name` parameters right after it: `purge_all_pairs`, `apurge_all_pairs`, `get_size`, `aget_size`,
  `vacuum_all_pairs`, `avacuum_all_pairs`, `get` / `put` / `aget` / `aput`, and
  `iterate_key_pairs` / `aiterate_key_pairs` (namespace comes first on
  `calc_key_pair`, which takes no client). Script invocation (`get` / `put` /
  `aget` / `aput` / `vacuum_all_pairs`) lives on the **policy**, which forwards
  the script text to the adapter's `run_script`; the `scripts` component only
  _declares_ the Lua files and their ARGV expectations. The cache obtains the
  client from your `client=` / `factory=`, builds the adapter from it and passes that down; the
  cache-level API (`cache.purge()`, `cache.vacuum()`, `cache.get_size()`, ...) is
  unchanged and takes no namespace arguments.
- `RedisFuncCache.__init__`: the client instance parameter is `client=` (its
  v1.0 pre-releases called it `redis_client=`); passing a callable as the client
  was deprecated in v0.7 and is gone — use `factory=`. `cache.get_client()`
  keeps its name (the v1.0 pre-releases had renamed it `get_redis_client()`);
  the `cache.client` attribute is removed.
- **Client libraries are optional extras.** `redis` is no longer a mandatory
  dependency: install `redis_func_cache[redis]`, `[valkey]` or `[glide]` to
  match your client (see :doc:`client-libraries`). A bare install imports fine
  but raises `ImportError` at first cache use.
- **Type aliases are family-neutral** and spelled without a `T` suffix:
  `RedisSyncClientT` / `RedisAsyncClientT` / `RedisClientT` are now
  `SyncClient` / `AsyncClient` / `Client`; `EncodableT` / `EncodedT` /
  `ScriptTextT` / `KeyT` / `KeyNameT` / `HashValueT` are now `Encodable` /
  `Encoded` / `ScriptText` / `Key` / `KeyName` / `HashValue`; `CallableTV` is
  now `CallableT`. The type variable of `RedisFuncCache` is `ClientT`
  (previously `RedisClientTV`), bounded by `Client`. The capability checks
  `is_sync_client` / `is_async_client` replace `is_redis_sync_client` /
  `is_redis_async_client`; the dead aliases (`RedisClusterClientT`,
  `RedisClientTypes`, `RedisScriptT`, `is_redis_cluster_client`,
  `is_redis_sync_script`, `is_redis_async_script`) are removed. `Encodable` no
  longer includes `bytearray`.
- `RedisFuncCache.disable_rw()` is renamed to `no_cache()` — the name describes
  the resulting mode ("as if there is no cache") and reads consistently with
  its siblings `read_only()` / `write_only()`.
- Custom policies that annotated the `backend:` parameters of their Redis-
  touching methods must rename them to `adapter` (same call shapes).
- The policy no longer holds a back-reference to the cache and no longer stores
  the key namespace at all: `prefix` / `name` are explicit per-call arguments.
- The JSON serializer now emits `ensure_ascii=False` with compact separators.
  Existing cache entries are keyed differently and are invalidated once on
  upgrade, then repopulated transparently — no code change needed.

### Custom Policy Migration

**Old (v0.x):**

```python
from dataclasses import replace
from redis_func_cache.mixins.hash import JsonMd5HashMixin
from redis_func_cache.mixins.scripts import LruScriptsMixin
from redis_func_cache.policies.base import BaseSinglePolicy

class MyLruPolicy(LruScriptsMixin, JsonMd5HashMixin, BaseSinglePolicy):
    __key__ = "my-lru"
    __hash_config__ = replace(JsonMd5HashMixin.__hash_config__, use_bytecode=False)

cache = RedisFuncCache("my-cache", MyLruPolicy(), factory=factory)
```

**New (v1.0):**

```python
from dataclasses import replace
from redis_func_cache import RedisFuncCache
from redis_func_cache.hashing import JsonMd5Hasher
from redis_func_cache.keying import SingleKeying
from redis_func_cache.policies import Policy
from redis_func_cache.scripts import LruScripts

class MyHasher(JsonMd5Hasher):
    __hash_config__ = replace(JsonMd5Hasher.__hash_config__, use_bytecode=False)

my_policy = Policy(SingleKeying("my-lru"), MyHasher(), LruScripts())
cache = RedisFuncCache("my-cache", my_policy, factory=factory)
```

### Renamed API Quick Reference

| Old (v0.x)                                                                     | New (v1.0)                                                                                                                                                      |
| ------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `lru_policy()` (class instantiation)                                           | `lru_policy` (preset instance)                                                                                                                                  |
| `mixins.hash.*Mixin` classes                                                   | `hashing.*Hasher` classes                                                                                                                                       |
| `mixins.scripts.*ScriptsMixin` classes                                         | `scripts.*Scripts` classes                                                                                                                                      |
| `policies.abstract.AbstractPolicy`                                             | `policies.Policy`                                                                                                                                               |
| `policies.base.BaseSinglePolicy`                                               | `keying.SingleKeying` (composed)                                                                                                                                |
| `policies.base.BaseMultiplePolicy`                                             | `keying.MultipleKeying` (composed)                                                                                                                              |
| `policies.base.BaseClusterSinglePolicy`                                        | `keying.ClusterSingleKeying` (composed)                                                                                                                         |
| `policies.base.BaseClusterMultiplePolicy`                                      | `keying.ClusterMultipleKeying` (composed)                                                                                                                       |
| `make_hash_mixin(name, config)`                                                | `make_hasher(name, config)` or a `Hasher` subclass                                                                                                              |
| `policy.__key__` / `policy.__scripts__`                                        | `policy.keying.key` / `policy.scripts.get_script`                                                                                                               |
| `policy.__hash_config__`                                                       | `policy.hasher.__hash_config__`                                                                                                                                 |
| `RedisFuncCache.__serializers__`                                               | `serializers.SERIALIZERS` (module-level registry)                                                                                                               |
| `RedisFuncCache(client=<callable>)`                                            | `RedisFuncCache(factory=...)` (callable-as-client removed)                                                                                                      |
| `cache.client`                                                                 | `cache.get_client()` (the attribute is removed)                                                                                                                 |
| `policy.cache`                                                                 | nothing — the namespace is a per-call `prefix` / `name` argument                                                                                                |
| `policy.vacuum_script` (property)                                              | `policy.scripts.vacuum_script` (script file name); the policy reads its text via `policy.scripts.read_vacuum_script()` and runs it through `adapter.run_script` |
| `policy.lua_scripts` (property)                                                | `policy.scripts.read_get_put_scripts()` (the declared texts)                                                                                                    |
| `policy.scripts.get` / `put` / `vacuum`                                        | `policy.get` / `put` / `vacuum_all_pairs` (invocation moved to the policy; `build_get_args` / `build_put_args` pin the ARGV layout)                             |
| `RedisSyncClientT` / `RedisAsyncClientT` / `RedisClientT`                      | `SyncClient` / `AsyncClient` / `Client`                                                                                                                         |
| `EncodableT` / `EncodedT` / `ScriptTextT` / `KeyT` / `KeyNameT` / `HashValueT` | `Encodable` / `Encoded` / `ScriptText` / `Key` / `KeyName` / `HashValue`                                                                                        |
| `CallableTV`                                                                   | `CallableT`                                                                                                                                                     |
| `RedisClientTV` (type variable)                                                | `ClientT` (bounded by `Client`)                                                                                                                                 |
| `is_redis_sync_client` / `is_redis_async_client`                               | `is_sync_client` / `is_async_client` (capability detection)                                                                                                     |
| `RedisFuncCache.disable_rw()`                                                  | `RedisFuncCache.no_cache()`                                                                                                                                     |
| policy method parameter `backend:`                                             | `adapter:` (same call shapes)                                                                                                                                   |

For the v2.x renames (`get_mode`/`set_mode`/`reset_mode`, `Mode.exec`), see the
[mode section](#cache-mode-api-adr-0009) above.

## v0.6 → v0.7

v0.7 introduced breaking changes to the `RedisFuncCache` constructor:

## Summary of Changes

- The Redis client parameters renamed to `client` and `factory`. `factory` is preferred for concurrent/production use.
- The `policy` parameter must now be an **instance** (e.g., `lru_t_policy`), not a class. Since 1.0 it is also optional, defaulting to `lru_t_policy`.
- Passing a callable as the `client` positional argument is deprecated. Use `factory=` instead.

## Migration Example

**Old (pre-v0.7.0):**

```python
import redis
from redis_func_cache import RedisFuncCache, lru_t_policy

pool = redis.ConnectionPool.from_url("redis://")
factory = lambda: redis.Redis.from_pool(pool)
# Passing policy class and client positional arg
cache = RedisFuncCache("my-cache", lru_t_policy, client=factory)
```

**New (v0.7.0+):**

```python
import redis
from redis_func_cache import RedisFuncCache, lru_t_policy

pool = redis.ConnectionPool.from_url("redis://")
factory = lambda: redis.Redis.from_pool(pool)
# Policy must be instantiated; use factory= keyword
cache = RedisFuncCache("my-cache", lru_t_policy, factory=factory)
```
