# ADR 0008: Split the handler protocols by execution path

- Status: Accepted
- Date: 2026-12-22
- Supersedes: the method-naming aspect of [ADR 0005](0005-handler-system.md) (paired sync / `*_async` methods on one protocol)

## Summary

The handler extension point keeps its four serialization boundaries and
return conventions unchanged, but the sync/async duality moves from
method names to classes. Instead of one protocol and one base class
carrying eight methods — `before_serialize` plus `abefore_serialize` and
three more such pairs — there are two protocols and two base classes
with four identically named methods each:

- `HandlerProtocol` / `BaseHandler` — synchronous path, plain methods;
- `AsyncHandlerProtocol` / `AsyncBaseHandler` — asynchronous path, the
  same four methods as `async def` coroutines.

A handler serves one execution path, mirroring the cache's own rule
that a synchronous cache requires a synchronous client and an
asynchronous cache an asynchronous one. The four boundaries, the
`(handled, value)` convention, the takeover short-circuit, the context
object, and the no-runtime-validation stance are all inherited from
ADR 0005 verbatim; only the spelling of the asynchronous hooks changes.

## Motivation

The `a`-prefixed names of ADR 0005 (`abefore_deserialize` being the
worst case) read poorly, and the experience of writing an asynchronous
handler differed gratuitously from writing a synchronous one: eight
names to learn, a suffix convention to remember, and a documentation
table with two spelling columns for one contract. Ecosystem practice
for paired sync/async APIs of any size — pymongo, SQLAlchemy, redis-py
— is separate classes with identical method names, and users of those
libraries already read this shape fluently.

The separation itself is *not* revised: the asynchronous path still
calls only genuinely asynchronous hooks, with no async-to-sync
fallback. The sync/async split was justified in ADR 0005 by the cache
itself being split by client family, and that justification stands.
Only its encoding — names on one class — is replaced by the cheaper
encoding of two classes.

## Consequences

1. `handler.py` exports two protocols (`HandlerProtocol`,
   `AsyncHandlerProtocol`) and two concrete base classes
   (`BaseHandler`, `AsyncBaseHandler`). Each carries exactly four hook
   methods, all sharing the four boundary names.
2. `cache.py` call sites invoke the four plain names on both paths; the
   asynchronous path awaits. The `handler` parameter annotation is
   `HandlerProtocol | AsyncHandlerProtocol | None`. No runtime check is
   added: passing a sync handler to an async cache fails naturally at
   the first invocation (the result is a coroutine object, not a
   value), consistent with the library's no-runtime-validation stance
   and its natural-error convention.
3. This is a breaking change to the handler API. It lands before 1.0,
   where the handler system is still new; no deprecation shim is
   provided.
4. Documentation presents one four-method table; the sync/async
   distinction is stated once (which pair to subclass) instead of
   reappearing as name suffixes.

## Alternatives Considered

### Keep `a`-prefix names (status quo of ADR 0005)

Rejected: the double-`a` forms (`aafter_deserialize`) and the eight-name
contract are real readability costs, and the naming convention is unique
to this library rather than an ecosystem pattern — every handler author
pays a learning tax for no compensating benefit.

### Single method set with await-if-awaitable (Starlette/FastAPI style)

Rejected. The paths would share one class, so a handler could no longer
be statically classified as sync-safe or async-only, and a coroutine
return could silently leak onto the synchronous path where it is never
awaited. The path separation is deliberate (ADR 0005); only its spelling
is revised here.

### Runtime coroutine detection on one set of names

Rejected for the same reasons ADR 0005 rejected it — branching on every
call, weakened static contract — and additionally because it erases the
explicit class-level separation this ADR makes the primary statement of
the sync/async rule.

## References

1. Usage documentation: `docs/usage/handlers.md`.
2. Superseded decision: [ADR 0005](0005-handler-system.md).
3. Implementation: `src/redis_func_cache/handler.py`,
   `src/redis_func_cache/cache.py`.
4. Tests: `tests/test_handler.py`.
