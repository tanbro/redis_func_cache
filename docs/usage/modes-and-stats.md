# Cache Mode Control and Statistics

Two coupled facilities let you observe and steer what the cache does on each call, without
changing your decorated functions:

- **Mode control** — temporarily disable cache reads, writes, or both, scoped to the current
  thread or async task.
- **Statistics** — a [`Stats`][] object that counts reads, writes, hits, misses, function
  executions and errors for the calls made inside a scope.

Both are built on a [ContextVar](https://docs.python.org/3/library/contextvars.html#contextvars.ContextVar):
the active mode and the active stats object are _contextual_ — each thread and each async
task maintains its own independent state, so one context can never interfere with another.

## Cache Mode

The mode is a small **immutable** value object with three flags:

```python
@dataclass(frozen=True)
class Mode:
    read: bool = True    # allow reading from the cache backend
    write: bool = True   # allow writing to the cache backend
    execute: bool = True # allow function execution
```

Because `Mode` is frozen, the [`mode` property][] can return the active mode
directly — the value can be held and shared freely, and a variant is built
with [`replace()`](https://docs.python.org/3/library/dataclasses.html#dataclasses.replace)
or a literal constructor call. There is deliberately **no setter**: the only
way to activate a mode is a context manager, so the previous mode is always
restored on exit and a mode change can never leak out of a scope.

```python
from dataclasses import replace
from redis_func_cache import RedisFuncCache

cache = RedisFuncCache("my-cache", lru_t_policy, client=redis_client)


@cache
def get_user_data(user_id):
    return load_user(user_id)


get_user_data(123)  # normal operation: read, then write on miss

# Bypass cache reading, but still write the result
with cache.write_only():
    get_user_data(123)  # executed, result stored, nothing read

# Only read from cache; never write, never execute on miss
with cache.read_only():
    get_user_data(123)  # CacheMissError if the entry is not in the cache

# Disable cache interaction entirely
with cache.no_cache():
    get_user_data(123)  # always executed, as if no cache existed

# Arbitrary flag combination: reads allowed, writes silently skipped
with cache.mode_context(replace(cache.mode, write=False)):
    get_user_data(123)
```

Semantics per flag combination (with the default `execute=True`):

| Context        | `read` | `write` | On hit                | On miss                                   |
| -------------- | ------ | ------- | --------------------- | ----------------------------------------- |
| default        | ✅     | ✅      | cached value returned | function executed, result written         |
| `write_only()` | ❌     | ✅      | —                     | function executed, result written         |
| `read_only()`  | ✅     | ❌      | cached value returned | [`CacheMissError`][] raised               |
| `no_cache()`   | ❌     | ❌      | —                     | function executed, nothing stored or read |

Notes:

- In `read_only()` mode a miss raises [`CacheMissError`][] instead of executing the
  function — useful for consistency checks and warmup validation ("this key must be cached").
- Handlers follow the mode: with reading disabled the `*_deserialize` hooks are never
  called, and with writing disabled the `*_serialize` hooks are never called (see
  [Handlers — Interaction with Cache Mode](handlers.md#interaction-with-cache-mode)).
- Contexts nest and compose freely: the innermost active mode wins, and the previous mode
  is restored on exit.

### `mode_context()` and the active mode

The three convenience managers are sugar over `mode_context()`, which installs an explicit
`Mode` and restores the previous one on exit. Reading [`cache.mode`][`mode` property]
shows the mode active in the current thread or async task:

```python
from dataclasses import replace

# e.g. a maintenance job that must not repopulate the cache
with cache.mode_context(replace(cache.mode, write=False)):
    get_user_data(123)  # reads allowed, writes silently skipped
```

There is no raw token API: installing a mode without an accompanying restore is
precisely the failure mode `mode_context()` exists to prevent, so the library
does not offer it. `cache.mode` is read-only by design — assigning to it raises,
directing you to `mode_context()`.

`mode_context` also works as a decorator, since context managers created with
`contextlib.contextmanager` support both protocols.

### Mode boundaries in async code

ContextVar semantics have two consequences worth knowing precisely, because
`await` and `create_task` behave differently:

- **`await` does not switch contexts.** A mode installed around an `await`
  applies to the entire awaited chain — every coroutine that chain reaches
  before the `with` block exits sees it:

  ```python
  with cache.no_cache():
      await outer()  # outer() and everything it awaits: no cache
  ```

- **`create_task()` takes a snapshot.** A task receives a _copy_ of the
  context as it was at task-creation time. Modes installed afterwards are
  invisible to the task, and changes inside the task never leak back:

  ```python
  with cache.no_cache():
      await outer()                # covered
      task = create_task(inner())  # NOT covered: it captured the
      await task                   # default mode at creation time
  ```

  To put a background task under a mode, either create it inside the `with`
  block, or — clearer — wrap the task body itself:

  ```python
  async def worker():
      with cache.mode_context(replace(cache.mode, write=False)):
          ...
  ```

The same boundaries apply to `stats_context()`.

## Statistics

Pass a `stats_context()` around any block and every cache operation performed inside it —
including calls into decorated functions — is counted on the yielded [`Stats`][] object:

```python
with cache.stats_context() as stats:
    get_user_data(1)
    get_user_data(1)   # served from cache
    get_user_data(2)

stats.count  # 3 — cache operations attempted
stats.read   # 3 — get attempts
stats.write  # 2 — successful puts
stats.hit    # 1
stats.miss   # 2
stats.exec   # 2 — function executions
stats.err    # 0 — backend errors
```

`stats_context()` accepts an existing `Stats` instance to accumulate into, so counters can
span several scopes:

```python
stats = RedisFuncCache.Stats()

with cache.stats_context(stats):
    get_user_data(1)

with cache.stats_context(stats):
    get_user_data(1)

stats.hit  # counts both scopes
```

Counter semantics:

| Counter | Incremented when                                                        |
| ------- | ----------------------------------------------------------------------- |
| `count` | every cache operation attempt (once per call into a decorated function) |
| `read`  | a cache get is attempted (only when mode allows reading)                |
| `write` | a cache put completes successfully                                      |
| `hit`   | a get finds the entry                                                   |
| `miss`  | a get finds nothing                                                     |
| `exec`  | the user function is executed                                           |
| `err`   | a backend error is swallowed because `ignore_backend_errors` is enabled |

`err` connects to error tolerance: with `ignore_backend_errors=True` a failing Redis never
takes the application down, and each swallowed read/write failure shows up here (see
[Configuration — Error Tolerance](configuration.md#error-tolerance)). Errors that are
_not_ swallowed still propagate to the caller and are not counted.

Statistics observe; they never alter behavior. Running with `stats_context()` costs only
the counter increments — no extra Redis round trips.

## Related pages

- [Handlers](handlers.md) — how handler hooks interact with the active mode.
- [Configuration — Error Tolerance](configuration.md#error-tolerance) — `ignore_backend_errors` and `Stats.err`.
- [Considerations](considerations.md) — ContextVar isolation guarantees.

[`Stats`]: redis_func_cache.cache.RedisFuncCache.Stats
[`mode` property]: redis_func_cache.cache.RedisFuncCache.mode
[`CacheMissError`]: redis_func_cache.exceptions.CacheMissError
