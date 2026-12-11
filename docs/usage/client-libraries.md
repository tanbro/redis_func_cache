# Client Libraries

`redis_func_cache` is client-library-agnostic: it never talks to a client library directly, only to
a small **adapter contract** — six methods including running one Lua script. Every client family you
can supply is wrapped into a backend adapter at the cache boundary, and **each family runs the
full test suite against its own server** in CI: the compatibility you read here is verified, not
assumed from a shared fork lineage.

```{mermaid}
---
caption: The cache builds your client into a backend at the facade boundary.
---
flowchart
    A["your client<br/>redis-py / valkey-py / ..."] -->|"create_adapter( )"| B["backend adapter<br/>(family-specific)"]
    B -->|"adapter contract"| C["library core<br/>policies · keying · scripts"]
    C -->|"Lua scripts + 6 commands"| D["server<br/>Redis or Valkey"]
```

## Supported client libraries

Install exactly one client extra (plus any serializer extras you want):

| Client library                                          | Extra    | Client classes                                                      | Verified against                 |
| ------------------------------------------------------- | -------- | ------------------------------------------------------------------- | -------------------------------- |
| [redis-py](https://redis-py.readthedocs.io/) ≥ 5.2, < 9 | `redis`  | `redis.Redis`, `redis.cluster.RedisCluster`, `redis.asyncio.*`      | [Redis](https://redis.io) 6.0+   |
| [valkey-py](https://valkey-py.readthedocs.io/) ≥ 6.1    | `valkey` | `valkey.Valkey`, `valkey.cluster.ValkeyCluster`, `valkey.asyncio.*` | [Valkey](https://valkey.io) 7.2+ |
| [valkey-glide](https://glide.valkey.io/) ≥ 2.0          | `glide`  | `glide.GlideClient`, `glide.GlideClusterClient`, `glide_sync.*`     | [Valkey](https://valkey.io) 7.2+ |

```bash
pip install "redis_func_cache[redis]"    # redis-py — Redis servers, and Valkey servers via RESP
pip install "redis_func_cache[valkey]"   # valkey-py — Valkey-native deployments
pip install "redis_func_cache[glide]"    # valkey-glide — GLIDE-backed deployments
```

Either client works against either server (all speak RESP2/RESP3); choose the one your
application already standardizes on — the library wraps it either way. A bare install without a
client extra raises `ImportError` at first use, and an unsupported client object raises
`TypeError` naming the supported families.

The `glide` extra installs both official GLIDE bindings — the async `valkey-glide` (import
module `glide`) and the sync `valkey-glide-sync` (import module `glide_sync`), side by side on
one Rust core. Their wheels cover macOS and Linux on Python ≤ 3.14 only, and the extra carries
**no environment markers** on purpose: on platforms or interpreters without wheels the install
fails loudly, which is the intended signal — silently installing nothing would look like success
and blow up at first use. (The test suite handles the gap the other way round: when the selected
family's client library is absent, the session skips itself, `tests/conftest.py`.)

## Server feature requirements

| Feature                                                    | Redis | Valkey |
| ---------------------------------------------------------- | ----- | ------ |
| Core caching (all policies)                                | 6.0+  | 7.2+   |
| Per-item field-level TTL (the `cache(...)` `ttl` argument) | 7.4+  | 9.0+   |
| Cache-level TTL (the constructor `ttl`, key `EXPIRE`)      | 6.0+  | 7.2+   |

Field-level TTL relies on hash-field expiration (`HEXPIRE`). Redis added it in 7.4; Valkey —
forked from Redis OSS 7.2 — added the API-compatible commands in 9.0. On older servers the put
script fails with an explicit server error; the portable alternative is the constructor-level
`ttl`, which uses plain key expiration.

## Cluster

Cluster compatibility is a property of the **keying** component, not the client: the
`*_cluster_policy` / `*_cluster_multiple_policy` presets hash-tag the two keys of a cache into
one slot, so every family's cluster client (`redis.cluster.RedisCluster`,
`valkey.cluster.ValkeyCluster`, their async siblings) routes all operations of one cache to a
single node. See [Multiple Key Pairs and Cluster](configuration.md#multiple-key-pairs-and-cluster).

## The adapter layer

The library builds your client into an adapter
(a `RedisAdapter` / `ValkeyAdapter` / `GlideAdapter` or its async sibling; their types
`SyncAdapter` / `AsyncAdapter` live in `redis_func_cache.typing`) exposing
`run_script`, `scan_iter`, `delete`, `unlink`, `scard`, `zcard`. That is the library's
entire IO surface: everything else is server-side Lua. The cache owns the adapter for the
lifetime of its client (with a `factory`, a fresh one is built per call, since the client
differs). Sync/async detection is capability-based
(it probes whether the client's command methods are coroutine functions), so it needs no client
library imports in the core.

Practical consequences:

- Your `factory` and pool habits are unchanged — the adapter wraps whatever the factory returns,
  per invocation (see [Redis Client Lifecycle](considerations.md#redis-client-lifecycle)).
- `ignore_backend_errors` catches the error base classes of the **installed** client families
  (`redis.RedisError`, `valkey.exceptions.ValkeyError`, `glide.GlideError`, ...), so degradation
  behaves the same whichever family is bound.
- Supporting a further redis-py-shaped client means writing one adapter module (a dozen
  delegating methods); a structurally different client needs a thin adapter on top of the same
  contract — the valkey-glide adapter is the worked example: its `run_script` wraps
  `invoke_script(Script(code), ...)`, `delete`/`unlink` take lists, and `scan` replies are
  `[cursor, keys]` arrays with a stateful cluster cursor.
