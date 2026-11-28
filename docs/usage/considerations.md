# Important Considerations

Before using this library, please be aware of the following important considerations:

## Cache Stampede Risk

> ⚠️ **Important:** \
> When a cached function is expensive and called concurrently with the same arguments, multiple calls may execute simultaneously if the cache is empty or expired. This is known as **"cache stampede"** or **"thundering herd"** problem.

### Understanding the Problem

While the library ensures atomicity of individual Redis operations (via Lua scripts), there is a race condition window between:

1. Checking the cache (returning `None`)
2. Executing the user function
3. Writing the result to cache

When multiple concurrent requests with identical arguments arrive simultaneously:

```
Thread A: cache miss → execute expensive function (5s) → write to cache
Thread B: cache miss → execute expensive function (5s) → write to cache
Thread C: cache miss → execute expensive function (5s) → write to cache
...
```

This behavior is **by design**. The library's responsibility is to manage cache storage efficiently, not to control application-level concurrency. Concurrency control strategies depend heavily on your specific use case, deployment environment, and latency requirements.

### Mitigation Strategies

Since this is fundamentally an **application-level concern**, the mitigation strategy should be chosen and implemented by you based on your requirements:

#### Strategy 1: Redis Distributed Lock (Recommended for Distributed Systems)

Use Redis locks to ensure only one thread executes the expensive function:

```python
import time
from redis import Redis
from redis_func_cache import RedisFuncCache, lru_t_policy

pool = Redis.ConnectionPool.from_url("redis://")
factory = lambda: Redis.from_pool(pool)
cache = RedisFuncCache("my-cache", lru_t_policy, factory=factory)


@cache
def expensive_function(x: int) -> int:
    # Acquire lock before executing expensive operation
    lock_key = f"lock:expensive_function:{x}"
    redis_client = Redis.from_url("redis://")
    lock = redis_client.lock(lock_key, timeout=30, blocking_timeout=5)

    try:
        if lock.acquire():
            # Double-check: cache might have been populated while waiting
            # (You would need to implement a cache re-check here)
            return x * x  # Your expensive operation
        else:
            # Couldn't acquire lock - wait and retry
            time.sleep(0.1)
            # Re-fetch from cache or raise exception
            raise TimeoutError("Cache lookup timeout")
    finally:
        if lock.locked():
            lock.release()
```

#### Strategy 2: Semaphore (For Single-Process Concurrency)

For single-process scenarios, use Python's threading primitive:

```python
from threading import Semaphore
from redis_func_cache import RedisFuncCache, lru_t_policy

cache = RedisFuncCache("my-cache", lru_t_policy, redis_client=redis_client)

# Limit concurrent executions to 1
semaphore = Semaphore(1)


@cache
def expensive_function(x: int) -> int:
    with semaphore:
        # Only one thread can execute this block at a time
        return x * x  # Your expensive operation
```

#### Strategy 3: TTL Jitter

Add random jitter to cache expiration to prevent simultaneous expirations:

```python
import random
from redis_func_cache import RedisFuncCache, lru_t_policy

# Base TTL + random jitter (0-60 seconds)
cache = RedisFuncCache("my-cache", lru_t_policy, redis_client=redis_client, ttl=300 + random.randint(0, 60))
```

#### Strategy 4: Stale-While-Revalidate (Advanced)

Allow returning slightly stale data while refreshing the cache in the background. This requires custom implementation outside the library's core functionality.

### Choosing the Right Strategy

| Strategy               | Best For                                     | Trade-offs                                 |
| ---------------------- | -------------------------------------------- | ------------------------------------------ |
| Redis Lock             | Distributed systems, long-running functions  | Adds latency for waiting threads           |
| Semaphore              | Single-process scenarios                     | Not suitable for multi-process deployments |
| TTL Jitter             | Preventing mass expiration                   | Doesn't prevent stampede on cold cache     |
| Stale-While-Revalidate | Read-heavy workloads, tolerant of stale data | Requires complex implementation            |

> 💡 **Recommendation:** Start with **Strategy 1 (Redis Lock)** for most distributed applications. It provides the best balance between correctness and usability.

For more detailed examples and advanced patterns, see [Important Considerations - Cache Stampede Risk](#important-considerations).

## Concurrency and Atomicity

All cache operations — get and put — are **single Lua scripts executed atomically** by the Redis server: each script runs in its entirety without interruption, so concurrent calls cannot interleave their Redis commands, and no additional locking is needed. Each policy implements two scripts:

- a "get" script that attempts to retrieve a value and updates access information;
- a "put" script that adds or updates a value and performs eviction if necessary.

Both operate on the cache's two structures (the sorted-set index and the hash map of values) in one atomic step, rather than issuing several Redis commands that could interleave under load.

On [Redis][] Cluster, atomicity holds within a single hash slot: each cache owns two keys (index and values), and the cluster keying variants hash-tag both into the same slot, so all data of one cache lives on the same node and every operation stays atomic.

What the library does **not** manage is the concurrency of the surrounding machinery — the [redis-py][] client and your own functions. The subsections below explain where each responsibility lies.

### Redis Client Lifecycle

The cache issues single Lua script invocations through the client you supply (directly, or via `factory` for each operation) — redis-py, valkey-py, or another supported family (see [Client Libraries](client-libraries.md)). It does **not** manage connections, threads or event loops — those semantics are defined by the client library, and how you wire the client is your application's decision. The guidance below is phrased in redis-py terms; valkey-py behaves the same (it is the same API shape, and the library verifies each family separately). The main points, at the time of writing:

- **Synchronous `redis.Redis`** is thread-safe for command execution: each command runs on a connection drawn from the client's [`ConnectionPool`](https://redis-py.readthedocs.io/en/stable/connections.html#connection-pool), so one client (and its pool) may be shared across threads.
- **`Pipeline` and `PubSub` objects** carry per-object state and must not be shared across threads. This library never creates them, but your own code should.
- **`redis.asyncio` clients are bound to the event loop that created them.** Sharing one client or pool across event loops is undefined behavior. In multi-loop deployments (e.g. one loop per worker), create an independent pool per loop.
- **Fork safety**: connections inherited across `fork()` are shared by two processes and corrupt silently. Rebuild the pool in the child process.

Practical guidance for the `factory` argument:

- The factory is invoked every time the cache needs a client, so it should return a **lightweight client sharing one pre-configured pool** — e.g. `redis.Redis.from_pool(pool)` — never construct a new pool per call. Creating a pool (or connection) per invocation leaks connections and defeats redis-py's server-side Lua script cache (`EVALSHA` falls back to `EVAL` for each fresh client).
- All clients produced by one factory must address the same logical Redis dataset, otherwise cache keys and bookkeeping are scattered across servers.

For best results, use the library with Redis 6.0+ or Valkey 7.2+ to take advantage of native Lua script atomicity and advanced connection management features.

### Function Execution Concurrency

Decorated functions are executed as-is: a synchronous function runs on the caller's thread and an async function on the caller's event loop, so each function remains responsible for its own thread, coroutine or process safety — the cache adds no serialization of its own. The only concurrency the cache introduces lies in the Redis I/O described above: it uses a synchronous Redis client for synchronous functions and an asynchronous one for async functions, which is why concurrent scenarios call for an appropriate client or factory, as described in the previous subsection.

### Contextual State Isolation

The [ContextVar](https://docs.python.org/3/library/contextvars.html#contextvars.ContextVar)-based `mode_context()` and the other cache control context managers are thread- and coroutine-isolated: each thread or async task maintains its own independent mode state, so one context can never interfere with another.

## Other Key Limitations

- **Generator functions** are not supported.
- **Decorator compatibility** with other decorators is not guaranteed.
- **Unique cache names**: Each [`RedisFuncCache`][] instance must have a unique `name` argument. Sharing the same name across different instances may lead to serious errors.

## Per-Request Accounting in Frequency-Based Policies

The frequency-carrying policies (LFU, Hyperbolic, GDSF) share one accounting convention: **a call counts as exactly one request.** A get hit increments the entry's frequency by 1; a put that lands on an existing entry (only reachable via `write_only` mode, or the rare stale-cleanup races) counts the request that produced it instead — never both. A put that inserts a new entry initializes the frequency to 1 (that put is the entry's first request; the get miss that preceded it had nothing to count). Recency-only policies (LRU/LRU-T/FIFO) do not count frequencies, so the convention does not apply to them.

## Known Capacity Boundaries

- **`maxsize` counts entries, not bytes** — including for GDSF. GDSF's score is size-aware (benefit per byte), but the cache's capacity limit is an entry count; the library does not bound the total bytes held. Treat `maxsize` as a slot count and pick a GDSF `cost` scale that reflects your actual recomputation costs.

## The GDSF Policies' `cost` and Size Semantics

The [`gdsf_policy`][] family scores each entry as `frequency × cost / size` — the retained benefit per byte — and evicts the smallest score.

- **`size` is the serialized byte length** of the stored value: the physical space the entry occupies in Redis. This makes GDSF's hit rate **sensitive to the `serializer` choice**: the same return value serializes to different byte lengths under different serializers (and their relative sizes may even invert). Byte length is the theoretically correct measure — GDSF's rationale is "keep the greatest benefit per byte actually held" — but be consistent about your serializer when comparing hit rates across configurations.
- **`cost` is the per-function miss cost**, declared per decorated function with the `cost` kwarg (default `1.0`, unit-free — pick one consistent unit, e.g. milliseconds or a downstream API's charge per call). It is coerced with `float()`; a non-positive or non-finite value raises `ValueError` and a non-numeric one propagates whatever `float()` raises — there is no fallback, because a zero cost would collapse every score to zero and reduce eviction to a tie, and an infinite one would make the entry impossible to evict (Redis accepts an infinite ZSET score, and eviction pops the lowest).
- **`cost` only matters when functions share a key pair.** Under [`gdsf_policy`][] / [`gdsf_cluster_policy`][] (single key pair), entries of different functions compete and `cost` weighs the cross-function trade-off. Under [`gdsf_multiple_policy`][] / [`gdsf_cluster_multiple_policy`][] (one key pair per function), a pair's entries all carry the same cost — a positive constant cannot change their relative order — so scoring reduces to `frequency / size`, which remains fully effective (large results are still evicted first).

## The Random Admission Policies' (`lru_tr`) Probabilistic Contract

The [`lru_tr_policy`][] family is LRU-T with random admission: a **new** insertion is rejected with probability `p` (baked in at 0.5 for the presets), while an **update** of an already-cached entry always passes. Rejection is invisible to the caller — the call succeeds, only its result is not stored, and the next call invokes the function again.

- **Nondeterminism is the point.** Hit rates are not reproducible run-to-run; load tests need statistical treatment (averages over many runs), and unit tests must not assert exact cache contents against these policies.
- **Requires Redis ≥ 7.0.** Admission draws on Lua's `math.random`, which is seeded per script execution only from Redis 7.0 on. On older servers every run would replay the same random sequence — the same calls would be admitted or rejected identically, silently defeating the mechanism. The library does not enforce this; you must.
- **The baked `p` and the per-function `reject_p` override.** The probability is baked into a policy (`LruTrScripts(reject_p=0.5)` composes a custom one); a decorated function can override it with the `reject_p` kwarg — `@cache.decorate(reject_p=0.0)` exempts the function from admission entirely. The override is validated like the GDSF `cost`: a non-numeric value propagates `float()`'s error and a value outside `[0, 1]` (or NaN) raises `ValueError` at call time — no fallback. Under the single-key-pair variants (`lru_tr_policy` / `lru_tr_cluster_policy`) a per-function override skews the cross-function competition — a lower `p` grabs more slots; treat it as a blunt priority knob.
- **Cheap baseline, not TinyLFU.** A one-pass scan of length S displaces at most an expected `p·S` pre-existing entries, whatever its length; that caps the pollution damage. It does not approximate W-TinyLFU's hit rates — that needs a frequency-estimating admission filter. Admission is an LRU-T-specific mechanism, not a general add-on.

## Known Issues

- Arguments passed to a cached function — including `self`/`cls` when decorating methods inside a class body — must be serializable by the args serializer of the policy's hasher (pickle for the built-in policies, JSON for the `Json*` hashers), or excluded from the key and hash calculations with `excludes` and/or `excludes_positional`.

  - Instance methods: the instance is hashed **by value**. If the result does not depend on instance state, use `excludes_positional=[0]` — cache entries are then shared across instances; otherwise the instance must be serializable.
  - Class methods: classes pickle **by reference**, so importable classes work out of the box. Place `@classmethod` outside the cache decorator to preserve descriptor binding. If the result does not depend on the declaring class or subclass, use `excludes_positional=[0]` to keep `cls` out of the cache key:

    ```python
    class MyClass:
        @classmethod
        @cache(excludes_positional=[0])
        def cm(cls, value): ...
    ```

  - Passing an already-bound _instance_ method (e.g. `cache.decorate(obj.method)`) raises `TypeError` at key calculation; decorate the unbound function in the class body instead.

- Compatibility with other [decorator][]s is not guaranteed.

- It cannot hit cache across different Python versions by default. Because:

  - The built-in policies use [`pickle`][] to serialize function arguments and then calculate the cache key by hashing the serialized data with `md5` by default.

    [`pickle`][] is chosen deliberately, and the choice is safe:

    - **No security risk.** The danger of [`pickle`][] lies in _deserializing_ untrusted data (`loads`); the hasher only ever _serializes_ your own function's arguments (`dumps`) and never reads anything back — the digest bytes are stored in Redis but never deserialized.
    - **Why not JSON?** Pickle can serialize almost any Python object (`datetime`, `Decimal`, `bytes`, `set`, custom objects, ...), so the built-in policies work out of the box. A JSON-based hasher raises `TypeError` on such arguments, which is a poor default for "preset" policies that take no configuration. If you prefer JSON-key semantics, compose a custom policy with a `Json*` hasher as shown below.
    - **Why does this differ from the constructor's `serializer="json"`?** They serve different purposes: the constructor `serializer` encodes the cached _return values_ (stored in Redis and must be deserializable later), while the hasher only derives an internal _key digest_ that nobody reads back. Their formats do not need to match.

    However, [`pickle`][] causes **incompatibility between different Python versions**.

  - The key calculation defined in `hashing.Hasher.calc_hash()` uses the function's bytecode as part of the hash computation by default. So it cannot hit cache across different Python versions.

  This is **by design**, not a defect: bytecode differs between Python versions (and between builds of the same code), so the fingerprint deliberately changes with them. A Python upgrade therefore invalidates stale entries automatically, instead of serving results computed by an incompatible interpreter. Only opt out of it — via a custom hasher as shown below — if you _want_ entries to survive interpreter changes.

  If your application needs to be compatible across Python versions, compose a policy with a hasher that disables `use_bytecode` in its `__hash_config__` and uses a [json][] based serializer. Or define your own hasher using a version-compatible serialization method. For example:

  ```python
  from dataclasses import replace
  from redis_func_cache import RedisFuncCache as Cache
  from redis_func_cache.hashing import JsonMd5Hasher
  from redis_func_cache.keying import SingleKeying
  from redis_func_cache.policies import Policy
  from redis_func_cache.scripts import LfuScripts


  class MyLfuHasher(JsonMd5Hasher):
      # Override hash config here !!!
      __hash_config__ = replace(JsonMd5Hasher.__hash_config__, use_bytecode=False)


  my_lfu_policy = Policy(SingleKeying("my-lfu"), MyLfuHasher(), LfuScripts())
  cache = Cache(__name__, my_lfu_policy, factory=redis_client_factory)
  ```

  As shown above, the `JsonMd5Hasher` uses [json][], which can be used across different Python versions, rather than [`pickle`][]. `use_bytecode` is set to `False` to avoid version compatible problems caused by bytecode.

- The cache eviction policies are mainly based on [Redis][] sorted set's score ordering. For most policies, the score is a positive integer. Its maximum value is `2^32-1` in [Redis][], which limits the number of times of eviction replacement. [Redis][] will return an `overflow` error when the score overflows.

- **Cache Stampede Risk:** Under high concurrency, multiple requests with identical arguments may simultaneously execute the decorated function when the cache is empty or expired. This is a **known limitation** by design—concurrency control is the responsibility of the application layer. See [Important Considerations - Cache Stampede Risk](#important-considerations) for mitigation strategies and code examples.

- **LRU-T eviction ordering is second-granular.** The default policy ([`lru_t_policy`][]) scores entries with second-resolution timestamps, so many writes within the same second are evicted in arbitrary order among themselves. This is the trade-off for timestamp scores that keep eviction and structure TTL coherent; use [`lru_policy`][] if you need strict recency ordering.

- Generator functions are not supported.

- If there are multiple [`RedisFuncCache`][] instances with the same name, they may share the same cache data.
  This may lead to serious errors, so we should avoid using the same `name` argument for different cache instances.

- The Redis keys generated by _Multiple_ policies include a hash derived from Python bytecode, making them **incompatible across Python versions**.

  However, you can define a custom hasher that subclasses `hashing.Hasher`, in which you can implement your own hash function to support compatibility across Python versions.

  Additionally, the decorator **cannot be used with native or built-in functions**: they carry no stable cross-process function identity for key calculation, so they are rejected with a `TypeError` — regardless of the `use_bytecode` setting.

[redis]: https://redis.io/ "Redis is an in-memory data store used by millions of developers as a cache"
[redis-py]: https://redis.io/docs/develop/clients/redis-py/ "Connect your Python application to a Redis database"
[decorator]: https://docs.python.org/glossary.html#term-decorator "A function returning another function, usually applied as a function transformation using the @wrapper syntax"
[json]: https://www.json.org/ "JSON (JavaScript Object Notation) is a lightweight data-interchange format."
[`pickle`]: https://docs.python.org/library/pickle.html "The pickle module implements binary protocols for serializing and de-serializing a Python object structure."
[`RedisFuncCache`]: redis_func_cache.cache.RedisFuncCache
[`lru_policy`]: redis_func_cache.policies.lru.lru_policy "Least Recently Used policy"
[`lru_t_policy`]: redis_func_cache.policies.lru.lru_t_policy "Time based Least Recently Used policy."
[`gdsf_policy`]: redis_func_cache.policies.gdsf.gdsf_policy "Greedy-Dual-Size policy"
[`gdsf_multiple_policy`]: redis_func_cache.policies.gdsf.gdsf_multiple_policy "Greedy-Dual-Size policy, one key pair per function"
[`gdsf_cluster_policy`]: redis_func_cache.policies.gdsf.gdsf_cluster_policy "Greedy-Dual-Size policy with cluster hash tags"
[`gdsf_cluster_multiple_policy`]: redis_func_cache.policies.gdsf.gdsf_cluster_multiple_policy "Greedy-Dual-Size policy with cluster hash tags, one key pair per function"
[`lru_tr_policy`]: redis_func_cache.policies.lru.lru_tr_policy "LRU-T with random admission policy"
