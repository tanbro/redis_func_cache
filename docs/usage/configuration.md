# Configuration

## Cache Size and TTL

Control cache size and expiration:

```python
cache = RedisFuncCache(
    "my-cache",
    client=redis_client,
    maxsize=100,  # Maximum number of cached items
    ttl=300,  # Cache expires after 300 seconds of inactivity
)
```

- **`maxsize`**: Maximum number of items the cache can hold. When reached, items are evicted according to the policy.
- **`ttl`**: Time-to-live in seconds. The entire cache structure expires after this period of inactivity (sliding expiration).

For "multiple" policies, each decorated function has its own independent data structure, so `maxsize` and `ttl` apply to each function's cache individually.

### Runtime Size Adjustment

`maxsize` is settable at runtime, which is handy for adaptive sizing based on observed hit rates:

```python
cache.maxsize = cache.maxsize * 2
```

The change is **lazy**: growing takes effect immediately on subsequent writes, while shrinking takes effect on the **next write**, which then evicts all excess items in one batch. Size a shrink burst accordingly when a large cache is downsized.

### Sliding Expiration Semantics

When `ttl` is set, the structure TTL is refreshed on every **hit** and every **write** (if `update_ttl` is enabled). A **miss** never slides the expiration — instead, a miss cleans up the stale entry it probed (one-item lazy vacuum; see also `vacuum` in the _Cache Maintenance_ section below).

### Per-Item TTL (Experimental)

You can also set TTL on individual cached items:

```python
@cache(ttl=300)  # Each result expires after 300 seconds
def my_func(x): ...
```

> ⚠️ **Warning:** This feature requires [Redis][] 7.4+ (Valkey 9.0+) and uses [Redis Hashes Field expiration](https://redis.io/docs/latest/develop/data-types/hashes/#field-expiration). When a field expires, it's removed from the HASH but the corresponding entry in the ZSET is only lazily cleaned up. Use `vacuum` (see the _Cache Maintenance_ section below) to reclaim those slots on demand. On older servers the portable alternative is the constructor-level `ttl`, which uses plain key expiration — see the [server feature requirements](client-libraries.md#server-feature-requirements).

## Serialization

The default serializer is [JSON][], which works with simple data types. For complex objects, you can specify alternative serializers:

```python
import pickle

from redis import Redis
from redis_func_cache import RedisFuncCache

pool = Redis.ConnectionPool.from_url("redis://")

# Method 1: Set at cache instance level
cache = RedisFuncCache(
    __name__,
    factory=lambda: Redis.from_pool(pool),
    serializer="pickle",  # or (pickle.dumps, pickle.loads)
)


# Method 2: Override at decorator level
@cache(serializer="pickle")
def my_func_with_complex_return(x):
    return {...}  # Complex object
```

Supported serializers: JSON, Pickle, Dill, MsgPack, YAML, BSON, CBOR, and cloudpickle.

> ⚠️ **Warning:** [`pickle`][] and `dill` can execute arbitrary code during deserialization. Use with extreme caution, especially with untrusted data.

## Handling Non-Serializable Arguments

For functions with non-serializable arguments (e.g., database connections), use `excludes` or `excludes_positional`:

```python
@cache(excludes=["session", "config"])
def get_user_data(session, user_id: int, config=None):
    # session and config are excluded from cache key
    return fetch_user_data(user_id)


# These calls hit the same cache entry
data1 = get_user_data(session1, user_id=123, config=config1)
data2 = get_user_data(session2, user_id=123, config=config2)  # Cache hit
```

Both filters apply to the bound arguments (`signature(fn).bind(*args, **kwds)`) and are independent — an argument hit by either one does not take part in the cache key.

`excludes` matches by name:

- Any named parameter, including positional-only and keyword-only ones.
- Keys collected by a `**kwargs` catch-all (those names are outside the signature, so they can never clash with a named parameter).

```python
@cache(excludes=["conn"])
def search(**kwds):
    ...  # kwds["conn"] does not take part in the cache key
```

`excludes_positional` indexes the **expanded positional stream** — the positional parameters actually bound (whether passed by position or by keyword) followed by the elements of a `*args` catch-all. Keyword-only parameters never occupy an index:

```python
@cache(excludes_positional=[0])
def get_data(conn, *args):
    ...  # conn is excluded; each element of *args has its own index (1, 2, ...)


@cache(excludes_positional=[0])
def search(conn, *, book_id: int):
    ...  # index 0 is conn; the keyword-only book_id has no positional index
```

Two misuses fail fast with `TypeError` instead of silently corrupting cache keys: excluding the catch-all parameter itself (`excludes=["args"]` — it would collapse every call onto one key), and an `excludes_positional` index beyond the positional stream.

## Multiple Key Pairs

By default, all decorated functions share the same Redis key pair. To give each function its own keys, use a "Multiple" policy:

```python
from redis_func_cache import RedisFuncCache, lru_t_multiple_policy

cache = RedisFuncCache("my-cache", lru_t_multiple_policy, client=redis_client)


@cache
def func1(x): ...


@cache
def func2(x): ...


# func1 and func2 have separate Redis key pairs
```

Available multiple-key policies: [`fifo_multiple_policy`][], [`gdsf_multiple_policy`][], [`hyperbolic_multiple_policy`][], [`lfu_multiple_policy`][], [`lru_multiple_policy`][], [`lru_t_multiple_policy`][], [`lru_tr_multiple_policy`][], [`mru_multiple_policy`][], [`rr_multiple_policy`][].

## Redis Cluster

For Redis Cluster deployments, use a Cluster-aware policy. These policies use hash tags `{...}` to ensure both keys are on the same cluster node:

```python
from redis_func_cache import RedisFuncCache, lru_t_cluster_policy

cache = RedisFuncCache("my-cache", lru_t_cluster_policy, client=redis_client)


@cache
def my_func(x): ...
```

Available cluster policies: [`fifo_cluster_policy`][], [`gdsf_cluster_policy`][], [`hyperbolic_cluster_policy`][], [`lfu_cluster_policy`][], [`lru_cluster_policy`][], [`lru_t_cluster_policy`][], [`lru_tr_cluster_policy`][], [`mru_cluster_policy`][], [`rr_cluster_policy`][] (the `lru_tr` family requires Redis >= 7.0).

For per-function keys in cluster mode, use the `*_cluster_multiple_policy` variants — every cluster policy family has one (e.g. [`lru_t_cluster_multiple_policy`][]).

## Cache Maintenance

Two on-demand maintenance operations are available:

```python
removed = cache.vacuum(batch_size=500)  # Reclaim "ghost" entries (see below)
deleted = cache.purge(batch_size=500)  # Drop all cache structures outright
```

For async caches, use `await cache.avacuum()` / `await cache.apurge()`. Both scan incrementally (in `batch_size` chunks) and are atomic per step, so they are safe to run while the cache is serving traffic.

Per-item TTL expiry (see _Per-Item TTL_ above) removes the HASH field but leaves the corresponding member in the index structure (ZSET or SET). Such "ghost" entries can be reclaimed on demand with `vacuum`, which returns the number of ghosts removed.

Note on size reporting: `cache.get_size()` returns the index structure cardinality — the same number the eviction script enforces `maxsize` against. Ghost entries keep it elevated until reclaimed. The value HASH's length (`HLEN`) of the second key from `cache.policy.calc_key_pair(cache.prefix, cache.name, fn)` is close to the live-value count for most policies — but under the [Hyperbolic](considerations.md) and GDSF policies each entry also carries a `:m` companion metadata field, so there HLEN is about twice the entry count.

## Cache Mode Control

Cache behavior can be steered per call scope: bypass reads, bypass writes, or disable the cache entirely — plus a [`Stats`](modes-and-stats.md) object counting reads, writes, hits, misses, executions and errors for calls made inside a scope. Full semantics, the flag table, the raw `set_mode`/`reset_mode` API and `stats_context()` usage are documented in [Cache Mode Control and Statistics](modes-and-stats.md):

```python
# Normal operation
data = get_user_data(123)

# Bypass cache reading, but still write to cache
with cache.write_only():
    data = get_user_data(123)  # Function executed, result cached

# Only read from cache
with cache.read_only():
    data = get_user_data(123)  # Only attempts to read from cache

# Disable cache entirely
with cache.no_cache():
    data = get_user_data(123)  # Function executed, no cache interaction
```

## Error Tolerance

By default, a Redis failure propagates to the caller of the decorated function. With `ignore_backend_errors` enabled, `RedisError`s raised by cache reads and writes are swallowed instead — a failing Redis never takes the application down, and errors are counted in the cache statistics (`Stats.err`):

```python
cache = RedisFuncCache("my-cache", lru_t_policy, factory=factory, ignore_backend_errors=True)
```

The option can also be overridden per invocation on `exec` / `aexec` (passing `None` falls back to the instance-level setting). Handler exceptions are _not_ covered — they are always the application's responsibility (see [Handlers](handlers.md#error-handling)).

[redis]: https://redis.io/ "Redis is an in-memory data store used by millions of developers as a cache"
[json]: https://www.json.org/ "JSON (JavaScript Object Notation) is a lightweight data-interchange format."
[`pickle`]: https://docs.python.org/library/pickle.html "The pickle module implements binary protocols for serializing and de-serializing a Python object structure."
[`fifo_multiple_policy`]: redis_func_cache.policies.fifo.fifo_multiple_policy
[`gdsf_multiple_policy`]: redis_func_cache.policies.gdsf.gdsf_multiple_policy
[`hyperbolic_multiple_policy`]: redis_func_cache.policies.hyperbolic.hyperbolic_multiple_policy
[`lfu_multiple_policy`]: redis_func_cache.policies.lfu.lfu_multiple_policy
[`lru_multiple_policy`]: redis_func_cache.policies.lru.lru_multiple_policy
[`mru_multiple_policy`]: redis_func_cache.policies.mru.mru_multiple_policy
[`rr_multiple_policy`]: redis_func_cache.policies.rr.rr_multiple_policy
[`lru_t_multiple_policy`]: redis_func_cache.policies.lru.lru_t_multiple_policy
[`fifo_cluster_policy`]: redis_func_cache.policies.fifo.fifo_cluster_policy
[`gdsf_cluster_policy`]: redis_func_cache.policies.gdsf.gdsf_cluster_policy
[`hyperbolic_cluster_policy`]: redis_func_cache.policies.hyperbolic.hyperbolic_cluster_policy
[`lfu_cluster_policy`]: redis_func_cache.policies.lfu.lfu_cluster_policy
[`lru_cluster_policy`]: redis_func_cache.policies.lru.lru_cluster_policy
[`mru_cluster_policy`]: redis_func_cache.policies.mru.mru_cluster_policy
[`rr_cluster_policy`]: redis_func_cache.policies.rr.rr_cluster_policy
[`lru_t_cluster_policy`]: redis_func_cache.policies.lru.lru_t_cluster_policy
[`lru_tr_multiple_policy`]: redis_func_cache.policies.lru.lru_tr_multiple_policy
[`lru_tr_cluster_policy`]: redis_func_cache.policies.lru.lru_tr_cluster_policy
[`lru_t_cluster_multiple_policy`]: redis_func_cache.policies.lru.lru_t_cluster_multiple_policy
