# Handlers: Extending the Serialization Boundaries

## The scenario: large return values in object storage

Your cached function returns a large payload — a generated report, a rendered page, a
bundle of binary blobs — tens of megabytes per call. Storing it in Redis is expensive and
pointless: the value is written once and read rarely, and Redis is paying RAM for it. What
you actually want is: **Redis keeps only a small reference; the payload lives in S3-like
object storage.**

The `serializer` hook cannot do this:

- its `serialize`/`deserialize` are **synchronous** — an S3 upload/download is async I/O;
- it only transforms the **value** — it cannot decide by size, and it has no access to the
  call context (`keys`, `hash_value`, `args`) you want to build a stable object key from;
- it cannot take over **one direction only** — you want small values to keep flowing
  through the library's default JSON path untouched.

A `handler` solves exactly this. Here is the complete implementation:

```python
import redis.asyncio
from redis_func_cache import lru_t_policy, RedisFuncCache
from redis_func_cache.handler import AsyncBaseHandler, HandlerContext

LARGE = 1 << 20  # 1 MiB

class ObjectStorageOffload(AsyncBaseHandler):
    """Store big payloads in object storage; Redis keeps only a reference."""

    async def before_serialize(self, value, *, ctx: HandlerContext):
        payload = encode(value)  # your encoding, e.g. msgpack / HTML bytes
        if len(payload) <= LARGE:
            return False, value  # small: library serializes as usual
        ref = await object_store.put(payload, ctx.args)
        return True, encode_ref(ref)  # large: write only the reference bytes

    async def before_deserialize(self, data, *, ctx: HandlerContext):
        if not is_ref(data):
            return False, data  # small: library deserializes as usual
        payload = await object_store.get(decode_ref(data))
        return True, decode(payload)  # reference: resolve to the final value

    # Every other hook — the after_* methods — is inherited
    # from AsyncBaseHandler as the exact pass-through the conventions prescribe.

pool = redis.asyncio.ConnectionPool.from_url("redis://")

cache = RedisFuncCache(
    __name__,
    lru_t_policy,
    factory=lambda: redis.Redis.from_pool(pool),
    handler=ObjectStorageOffload(),
)

# Decorating looks completely normal — the handler is invisible at the call site.
# First call: renders the page, uploads the payload to object storage,
# and Redis stores only the reference bytes. Later calls: the cache hit
# returns reference bytes, the handler downloads the payload, and the
# caller receives the rendered page — unaware any of this happened.
@cache
async def user_info_page(userid):
    user_info = await get_ueser_info(userid)
    return render_user_info_page(user_info)


# Handlers can also be attached per function instead of cache-wide —
# useful when only some functions return oversized payloads:
@cache(handler=ObjectStorageOffload())
async def other_big_function(...): ...
```

The offload logic lives in the two `before_*` methods; every other boundary is inherited
pass-through from [`BaseHandler`][]. The library never learns about object storage: it
sees a small value on write and a final value on read. The rest of this page explains the
machinery this example uses — the four boundaries, the conventions their return values
follow, and the guarantees the library makes around them.

A handler is an active extension point, not a passive callback: when it reports that it
has handled a boundary, the library skips **all** of its own remaining steps on that side,
including the corresponding `after_*` method.

## When to Use a Handler vs a Serializer

The scenario above needed async I/O, size-based decisions and one-direction takeover — all handler territory. The full decision matrix:

|                                                            | `serializer=(ser, des)` | `handler=`                        |
| ---------------------------------------------------------- | ----------------------- | --------------------------------- |
| Encoding format only (JSON, msgpack, …)                    | ✅ preferred            | overkill                          |
| Sync custom encoding                                       | ✅ preferred            | overkill                          |
| Async I/O (object storage, remote fetch)                   | ❌ sync only            | ✅                                |
| Needs keys / args / func context                           | ❌ value only           | ✅                                |
| Take over one direction, keep library default on the other | ❌ both required        | ✅ per-boundary                   |
| Post-process deserialized value (enrichment, validation)   | possible inside `des`   | ✅ clearer at `after_deserialize` |
| Compress/encrypt library-produced bytes                    | ❌                      | ✅ at `after_serialize`           |

Rule of thumb: if you are only choosing an encoding, use the [serializer](advanced-usage.md#custom-serializer). If you need async I/O, call context, or taking over part of the library's own steps, use `handler`. The two may be combined: `serializer` defines the default encoding; `handler` may replace bytes at any boundary.

## The Four Boundaries

The four hooks come in two protocol/base-class pairs with **identical method names**: `HandlerProtocol` and [`BaseHandler`][] serve the synchronous execution path, `AsyncHandlerProtocol` and [`AsyncBaseHandler`][] serve the asynchronous path — there the same four methods are `async def`. A handler serves one path, matching the cache's client family (the sync/async separation mirrors the sync-client/async-client rule of the cache itself). Pick the pair for your execution path and implement all four methods: boundaries you don't use return their input unchanged and unhandled — `before_*`: `(False, value)`, `after_*`: the value.

The protocols are purely structural — implementations need not inherit from anything; matching the signatures is the contract, checked statically. Writing all the placeholders by hand is optional: subclass [`BaseHandler`][] or [`AsyncBaseHandler`][] and override only the hooks you care about — every inherited hook is exactly the pass-through described above, and a bare instance is itself a valid no-op handler. Duck-typed implementations (not inheriting anything) remain equally first-class.

| Boundary                          | Sync method           | Async method          |
| --------------------------------- | -------------------- | -------------------------- |
| Write, before library serializes  | `before_serialize`   | `async def before_serialize`   |
| Write, after library serializes   | `after_serialize`    | `async def after_serialize`    |
| Read, before library deserializes | `before_deserialize` | `async def before_deserialize` |
| Read, after library deserializes  | `after_deserialize`  | `async def after_deserialize`  |

## Handler Context

Every handler method receives the value plus an immutable `HandlerContext` as a keyword-only argument:

```python
@dataclass(frozen=True)
class HandlerContext:
    keys: tuple[KeyName, KeyName]  # (zset_key, hash_key) for this cache entry
    hash_value: HashValue         # hash field for this invocation
    func: Callable | None    # the decorated function
    args: tuple              # effective positional arguments
    kwds: dict               # effective keyword arguments
```

`args` / `kwds` are the **effective** arguments — the same excludes-filtered arguments used to compute the cache keys — so references a handler builds from them stay consistent with cache identity.

## Return Conventions

- `before_serialize` / `before_deserialize` return `(handled, value)`. The `value` **always** replaces the working value; `handled` decides whether the library still runs its own serialize/deserialize step. When `handled=True`, the handler owns everything after that boundary: the library performs **no** further processing on that side, including the corresponding `after_*` method:
  - `before_serialize`, `handled=True`: skip the library serializer **and** `after_serialize` — `value` must already be bytes and is written to Redis as-is.
  - `before_deserialize`, `handled=True`: `value` is the final result — skip the library deserializer **and** `after_deserialize`.
- `after_serialize` / `after_deserialize` return the replacement value directly (not a tuple); there is no default library step left after them to skip.
- A boundary you don't use still returns explicitly and identically: `before_*` → `(False, value)` (unhandled, value unchanged — the library's default step runs), `after_*` → the value unchanged.

## The Write Path and the Read Path

### Write path

Runs only when the mode allows writing:

1. The user function executes and returns a value.
2. The library calls `before_serialize` with the return value.
3. The returned `value` replaces the value to store. If `handled` is `True`, the library skips everything else on this path and uses `value` as the stored bytes. Otherwise it serializes `value`, calls `after_serialize` with the bytes, replaces them with the return value, and writes the result to Redis.

The value returned to the caller is always the original return value of the user function. The handler affects what is stored, not what is returned.

```mermaid
sequenceDiagram
    autonumber
    participant U as user function
    participant C as cache
    participant H as handler
    participant S as serializer
    participant R as Redis

    U->>C: return value
    Note over C: mode allows writing
    C->>H: before_serialize(value, ctx)
    H-->>C: (handled, value)
    alt handled = True
        C->>R: store value as bytes<br>(library steps skipped)
    else handled = False
        C->>S: serialize(value)
        S-->>C: data
        C->>H: after_serialize(data, ctx)
        H-->>C: replacement bytes
        C->>R: store replacement
    end
    Note over C,U: the caller still receives the<br>original return value
```

### Read path

Runs only when the mode allows reading:

1. The library reads bytes from Redis.
2. No bytes → cache miss.
3. The library calls `before_deserialize` with the bytes.
4. The returned `value` replaces the working bytes. If `handled` is `True`, `value` is the final result: return it directly. If `handled` is `False`, deserialize `value`, call `after_deserialize` with the deserialized value, and return the replacement.

```mermaid
sequenceDiagram
    autonumber
    participant U as user function
    participant C as cache
    participant H as handler
    participant S as serializer
    participant R as Redis

    U->>C: call
    C->>R: run get script
    R-->>C: cached bytes (or miss)
    alt miss
        Note over U: execute the user function,<br>then continue with the write path
    else hit
        C->>H: before_deserialize(bytes, ctx)
        H-->>C: (handled, value)
        alt handled = True
            C-->>U: value is the final result
        else handled = False
            C->>S: deserialize(value)
            S-->>C: deserialized result
            C->>H: after_deserialize(result, ctx)
            H-->>C: replacement result
            C-->>U: return replacement
        end
    end
```

## Interaction with Cache Mode

- When reading is disabled, `before_deserialize` and `after_deserialize` are never called.
- When writing is disabled, `before_serialize` and `after_serialize` are never called.
- When both are disabled, no handler method is called.

This preserves the existing [write-only, read-only, and disabled mode semantics](configuration.md).

## Sync and Async Methods

The two paths are served by separate handler classes: `HandlerProtocol`/`BaseHandler` for the synchronous path, `AsyncHandlerProtocol`/`AsyncBaseHandler` for the asynchronous path — there is **no** fallback between them. An async cache calls **only** the async handler's methods, so a handler for an async cache must be an async handler (subclass `AsyncBaseHandler` or match `AsyncHandlerProtocol` duck-typed). This guarantees that blocking synchronous I/O can never be introduced onto the event loop implicitly, and mirrors the cache's own rule that a sync cache requires a sync client and an async cache an async client.

A function decorated on a sync cache uses sync handlers; on an async cache, async handlers. If a single decorated function must work on both — rare — implement two handlers and attach the right one per cache.

## Registration

A handler may be set at cache level (constructor `handler=`) or per decorated function (`decorate(handler=...)`); the per-function value wins when given:

```python
cache = RedisFuncCache("name", lru_policy, factory=factory, handler=my_handler)  # instance-level

@cache.decorate(handler=offload_handler)  # per-function override
def big_payload_function(...): ...
```

With no handler at any level, behavior is identical to a cache without the handler system.

## Error Handling

Handlers are orthogonal to `ignore_backend_errors`, and handler errors are **entirely the application's responsibility**:

1. Redis errors from the library's own get/put are handled by the existing logic and are not routed through the handler.
2. Exceptions raised by a handler propagate to the caller. The library provides **no** retry, fallback, degradation, or error counting for handler failures. A handler that wants to degrade should catch its own exceptions and return `handled=False` (before-boundaries) or the original value (after-boundaries) to fall back to the library default.

The library also performs **no** runtime validation of handler behavior — no shape checks at registration, no return-value checks at invocation. The type annotations on `HandlerProtocol` are the contract; mypy (or any type checker) is the enforcement.

[`AsyncBaseHandler`]: redis_func_cache.handler.AsyncBaseHandler
[`BaseHandler`]: redis_func_cache.handler.BaseHandler
