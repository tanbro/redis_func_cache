# Changelog

> Pre-release sections (v1.0.a1/b1) are digests, not exhaustive histories: the
> details of the whole 1.0 cycle live in the migration guide
> (`docs/usage/migration.md`) and the design notes (`docs/design/`, `docs/adr/`).

## v1.0.b1 (unreleased)

- 💔 **Breaking:**
  - Client libraries move to extras: `redis_func_cache[redis]` (redis-py ≥ 5.2, < 9), `[valkey]` (valkey-py ≥ 6.1), `[glide]` (valkey-glide ≥ 2.0); serializer extras unchanged. A bare install imports but raises `ImportError` at first cache use.
  - The core no longer imports any client library — it talks to the adapters of `redis_func_cache.adapters` (`SyncAdapter` / `AsyncAdapter`). Script invocation state is memoized inside the adapter (`run_script`); `Scripts` is pure declaration. `redis_func_cache.utils` is dissolved (`fingerprint` helpers → `fingerprint`, Lua reader → `scripts`).
  - Renames: `redis_client=` → `client=`, `get_redis_client()` → `get_client()` (its pre-v1.0 name), `disable_rw()` → `no_cache()`, policy `backend:` parameters → `adapter:`. Type aliases are made family-neutral without the `T` suffix (`SyncClient` / `AsyncClient` / `Client`, `Key`, `KeyName`, `HashValue`, `Encodable`, `Encoded`, `ScriptText`, `CallableT`); the old spellings are removed, and the `ClientT` type variable is now **bounded** by `Client`.
  - Within-cycle names from v1.0.a1 / v1.0.a2 (see below) are adjusted without transition.

- ✨ **New:**
  - **valkey-py and valkey-glide support**, each with its own backend adapter; the full test suite runs once per client family against that family's server (`FUNC_CACHE_TEST_BACKEND=redis|valkey|glide`; CI runs all three). Field-level TTL requires Valkey ≥ 9.0.
  - **Adapter layer** (`redis_func_cache.adapters`): the single seam to client libraries — six-method IO contract (`run_script`, `scan_iter`, `delete`, `unlink`, `scard`, `zcard`), sync/async invariant enforcement, per-client script memoization. `ignore_backend_errors` catches the error bases of all installed families; deserializers accept `str` payloads (`decode_responses=True`).
  - Three new eviction policies, each with `multiple` / `cluster` / `cluster-multiple` variants (ADRs 0002–0004):
    - **GDSF** (`gdsf_policy`): score `frequency × cost / size`; decorator kwarg `cost` (default `1.0`).
    - **Random admission LRU-T** (`lru_tr_policy`): new insertions rejected with probability `p` (0.5 in presets); decorator kwarg `reject_p`. Requires Redis ≥ 7.0.
    - **Hyperbolic** (`hyperbolic_policy`): LFU with aging, score `log(freq + 1) / (age + 1) ^ 0.25`, last-access clock. Requires Redis ≥ 6.2.
  - `RedisFuncCache` docstring now declares the **public vs. internal API boundary**: `exec` / `aexec` / `make_bound` / `prepare` / `serialize` / `deserialize` carry no stability guarantee (executable guard in `tests/test_api_surface.py`).

- 🐞 **Fixes:**
  - GDSF `cost` guard requires a finite positive number (`inf`/NaN rejected — an infinite score could never be evicted).
  - `excludes` / `excludes_positional` no longer collapse `*args` / `**kwargs` calls onto one hash (silent wrong results); catch-all exclusion and out-of-range indexes fail fast with `TypeError`.
  - Frequency-based policies share one accounting convention: one call counts as exactly one request, on hit or on update, never both.
  - Hyperbolic `age` resets on every access (last-access time, not insertion time).
  - `vacuum()` also deletes the companion metadata field of expired entries (memory leak under field-level TTL).
  - `read_only()` really raises `CacheMissError` on a miss and never executes the function (it used to execute without caching).

## v1.0.a2

> 📅 2026-09-28 — pre-release; superseded by the digests above (which contain the
> consolidated change list for the whole cycle, including a2's changes below).

Digest only — the full a2 entry is superseded by the v1.0.b1 section and the
migration guide:

- Policy layer rebuilt from inheritance into composition: `Policy(keying, hasher, scripts)`; policies are stateless (`prefix` / `name` explicit per call) and every Redis-touching policy method takes the client explicitly; maintenance methods name their granularity (`purge_all_pairs` / `vacuum_one_pair`, ...).
- New: optional `policy` argument (default `lru_t_policy`), `Policy.locate`, `make_hasher`, the `handler` option (serialization-boundary extension; design note `docs/design/handler.md`), `ignore_backend_errors`, `vacuum()` / `avacuum()`, cache-level `purge()` / `apurge()`, `get_size()` on multiple policies.
- Improvements: `SCAN` + `UNLINK` batched purge (no blocking `KEYS`); per-callable fingerprint caching; compact `ensure_ascii=False` JSON output (invalidates existing entries once on upgrade).

## v1.0.a1

> 📅 2026-09 — first pre-release of the 1.0 rewrite. No separate digest: every
> change that survived the cycle is captured in the v1.0.b1 section above.

## v0.8.0

> 📅 2026-09-17

- 💔 **Breaking Changes:**
  - Require Python 3.10 or later; Python 3.9 is no longer supported.
  - Require redis-py `>=5.2,<9`, replacing the previous `>=3.5.0` constraint.
  - Rename the callable parameter of the public policy extension methods `calc_key_pair`, `calc_hash`, and `calc_ext_args` from `f` to `fn`. Custom policies and direct keyword calls must migrate from `f=` to `fn=`.
  - Reject callables without a stable cross-process identity when calculating cache keys. Bound instance methods, `functools.partial` objects, callable instances, and built-in functions now raise `TypeError`; plain functions, static methods, and bound class methods remain supported.

- 🐛 **Bug Fixes:**
  - Preserve descriptor semantics when the cache decorator wraps synchronous or asynchronous static methods, allowing calls through both the class and an instance.

- ✨ **Improvements:**
  - Use explicit MessagePack settings (`use_bin_type=True` and `raw=False`) for stable `str` and `bytes` handling.
  - Accept `memoryview` values returned by redis-py when deserializing JSON and YAML data.
  - Provide actionable errors when a callable cannot be used to generate a stable cache identity.

- 📦 **Packaging:**
  - Migrate the build backend from setuptools/setuptools-scm to Hatchling/hatch-vcs.
  - Normalize optional dependency definitions while preserving the existing extra names.

- 📚 **Documentation:**
  - Clarify how `self` and `cls` participate in cache-key serialization, including `excludes_positional=[0]` and the supported classmethod decorator order.
  - Correct the explanation for unsupported built-in functions: the limitation is stable callable identity, not bytecode availability.

- 🛠 **Maintenance:**
  - Modernize type annotations to PEP 604 syntax and simplify static type-checking dependencies.
  - Update GitHub Actions to Node 24-compatible releases.

## v0.7.0

> 📅 2026-03-30

- 💔 **Breaking Changes:**
  - Constructor parameter rename: the Redis client parameters have been renamed to `client` and `factory` (keyword-only). `factory` is preferred for concurrent/production usage.
  - Policy must be an instance: the `policy` argument to `RedisFuncCache` now requires a pre-instantiated `AbstractPolicy` instance (e.g. `lru_t_policy()`), previously callers might have passed the policy class.
  - Passing a callable as the `client` positional argument is deprecated. Use `factory=` instead. The library will emit a `DeprecationWarning` when detecting the old pattern.

  Migration example:

  ```python
  # OLD
  cache = RedisFuncCache("my-cache", lru_t_policy, client=redis_client)

  # NEW (v0.7+)
  cache = RedisFuncCache("my-cache", lru_t_policy(), factory=lambda: redis.from_pool(redis.ConnectionPool(...)))
  ```

- 🛠 **Notes:**
  - The change to require policy instances was made to ensure policy objects can be bound to the cache (policies hold cache-specific state). Reuse of the same policy instance across multiple caches is discouraged; create a new policy object per cache if independent state is required.
  - Please update any code that relied on passing policy classes or that passed a callable as the `client` positional argument.

## v0.6.0

- 💔 **Breaking Changes:**
  - Drop support for Python 3.8
  - Upgrade build backend to `setuptools>=80`
- 🛠 **Improvements:**
  - Optimized cache eviction logic in Lua scripts to improve performance and correctness
  - Fixed issues with evicted keys handling in LRU cache implementation
  - Improved consistency in cache TTL handling across all cache policies
  - Simplified and unified code structure in all put scripts for better maintainability
  - Enhanced efficiency by replacing loops with batch operations in FIFO_T policy
- 🐛 **Bug Fixes:**
  - Fixed LRU cache score update logic that could cause incorrect eviction order
  - Corrected cache access frequency update logic in LFU policy
  - Fixed timestamp update logic in LRU-T policy
  - Fixed wrong usages of table unpack in Lua scripts
- 🧹 **Chore:**
  - Added Python 3.14 in CI and tests scripts

## v0.5

> 📅 2025-08-26

- ✨ **New Features:**
  - Added arguments excluding support for the `RedisFuncCache` class, which makes it possible to cache functions with arguments that cannot be serialized.
  - Added support for controlling cache TTL update behavior with `update_ttl` parameter.
  - Enhanced cache mode control with mode context managers:
    - `RedisFuncCache.mode_context()` for applying mode contextually
    - `RedisFuncCache.disable_rw()` as an alias for completely disabling cache read and write operations
    - `RedisFuncCache.read_only()` for read-only cache mode
    - `RedisFuncCache.write_only()` for write-only cache mode
  - Added new `RedisFuncCache.Stats` class for cache statistics, and `RedisFuncCache.stats_context()` for retrieving cache statistics in a context manager.
  - Added support for per-invocation's cache TTL(experimental).
  - Added `use_bytecode` attribute to `HashConfig` class.

- 💔 **Breaking Changes:**
  - Rename `redis_func_cache.mixins.policies` to `redis_func_cache.mixins.scripts`.
  - Remove `asynchronous` property and related checks, you must ensure to decorate an async function with a cache instance has asynchronous redis client and a common function with a cache instance has synchronous redis client.

- 👎 Deprecated:
  - The property `RedisFuncCache.cache` is deprecated, use `RedisFuncCache.get_cache()` instead

- 🛠 **Improvements:**
  - Optimized Lua scripts for better performance
  - Improved documentation and examples for cache mode control
  - Enhanced test coverage for new cache mode context managers

## v0.4

> 📅 2025-06-24

- ✨ **New Features:**
  - Added `bson` and `yaml` serializer/deserializer support for the `RedisFuncCache` class.
  - Added comprehensive unit tests for exception handling, unserializable objects, various argument types, cache purge, custom serializers, and high concurrency scenarios (multi-thread/thread pool/concurrent exception handling).

- 💔 **Breaking Changes:**
  - The `serializer` optional parameter in the `RedisFuncCache`'s `decorate` and `__call__` methods has been replaced. It now accepts a tuple of `(serializer, deserializer)` or simply the name of the serializer function.

- 🛠 **Improvements:**
  - Updated and optimized several Lua scripts to improve performance, reliability, and compatibility with Redis.
  - Refactored test code for better readability and maintainability.
  - Improved code style and type annotations across the codebase.
  - Improved Redis Lua script cleaning logic: now handles the absence of `pygments` or Lua lexer more gracefully, and marks these branches as uncovered for coverage tools.

- 📦 **Packaging:**
  - Added `bson`, `yaml` as optional dependencies, and `all` for all serializers.
  - Added `types-all`, `types-PyYAML`, and `types-Pygments` as optional dependencies for typing hints.
  - Build and dependency management migrated to [uv](https://docs.astral.sh/uv/).

- 📝 **Misc**
  - Minor adjustments to documentation and configuration files.

## v0.3

> 📅 2025-01-08

- ✨ **New Features:**
  - Added setter methods for the `name`, `prefix`, `maxsize`, `ttl`, and `serializer` properties in the `RedisFuncCache` class.
  - Introduced support for `msgpack` and `cloudpickle`.
  - Added "per-function" custom serializer/deserializer parameter to `RedisFuncCache`'s decorate method.

- 💔 **Breaking Changes:**
  - Moved the `lru-t` policy class to the `policies/lru` module.
  - Moved the `fifo-t` policy class to the `policies/fifo` module.
  - Renamed `size` to `get_size` and `asize` to `aget_size` in `AbstractPolicy` and its subclasses.

- 💹 **Improvements:**
  - The default hash function now calculates the hash value based on the callable's byte code instead of source code.
  - Updated the default values of several arguments in the `RedisFuncCache` constructor.
  - Improved type casting in the `cache` module.

- 📦 **Packaging:**
  - Added `msgpack` and `cloudpickle` as optional dependencies.
  - Adjusted the `manifest.in` file.

- 🧪 **Tests:**
  - Added more test cases.
  - Fixed asynchronous bugs in existing tests.
  - Optimized Docker Compose-based tests.

- ⚙️ **CI:**
  - Added Redis cluster tests in GitHub Actions.
  - Fixed issues with `codecov` coverage upload.
  - Removed PyPy testing from `tests/run.sh`.

## v0.2.2

> 📅 2024-12-23

- ✨ **New Features:**
  - New `fifo-t` (Timestamp based pseudo FIFO replacement policy)

- 🐛 **Bug Fixes:**
  - Wrong type checking for `redis.cluster.RedisCluster` and `redis.asyncio.cluster.RedisCluster`

- 🛠 **Improvements:**
  - Remove some un-used utilities

- 📦 **Packaging:**
  - Add `hiredis` extras requirements
  - Adjust `manifest.in` file

- 📚 **Documentation:**
  - Modify documentation for docker-composed unit testing

- 🧪 **Tests:**
  - New add cluster based tests
  - Improved docker-composed based tests

## v0.2.1

> 📅 2024-12-19

- ✨ **New Features:**
  - Added support for asynchronous operations.

- 🐛 **Bug Fixes:**
  - Resolved several known issues.
  - Eliminated duplicate parts in the function full name used as a key.

- 🛠 **Improvements:**
  - Enhanced type hints for better code clarity.
  - Provided more detailed documentation to improve user understanding.

## v0.1

> 📅 2024-12-17

The First release, it's an early version, do not use it in production.
