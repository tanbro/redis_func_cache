# ADR 0009: Immutable Mode and a Single Write Path

- Status: Accepted
- Date: 2026-12-23

## Summary

The cache mode API is reshaped around one rule: **reading a mode is a plain
property, activating a mode is a context manager — nothing else.**

- `Mode` becomes a frozen dataclass; the `exec` flag is renamed `execute`.
- `get_mode()` is replaced by the read-only `mode` property. It returns the
  active mode directly — with an immutable value, the copy-on-get dance
  disappears.
- `set_mode()` / `reset_mode()` are removed. `mode_context()` (and its
  wrappers `no_cache()` / `read_only()` / `write_only()`) is the only way to
  activate a mode; the previous mode is restored on exit.

## Motivation

Three usability problems shared one root cause: `Mode` was mutable.

1. **The copy-on-get contract was invisible.** `get_mode()` returned a copy;
   mutating the result silently did nothing until it was installed again.
   The "fetch, mutate, re-install" dance had to be explained in the docs —
   a sign the API shape itself was manufacturing confusion. The name
   `get_mode` promised a reference to live state and delivered a snapshot,
   and no renaming (`copy_mode`, `peek_mode`, ...) fixes a mutable-by-design
   value object.
2. **`set_mode` leaked.** It set the context-local mode and returned a token
   the caller was responsible for resetting. A forgotten `finally` left the
   mode changed for the whole thread or coroutine — and because the mode is
   scoped to _the cache instance times the context_, a leaked write affected
   every function the cache decorates.
3. **`DEFAULT_MODE` was a mutable shared singleton.** Any stray retained
   reference could silently corrupt the default for all future contexts.

Freezing `Mode` dissolves all three: `cache.mode` can return the active value
directly (immutable values need no defensive copy), variants are built with
`dataclasses.replace` — the standard idiom — and mutation attempts fail loudly
at the assignment site instead of failing silently later.

Removing the raw token API follows from the scope discussion that motivated
this ADR: a mode set without an accompanying restore is precisely the failure
mode `mode_context()` exists to prevent, so the library does not offer that
shape at all. `contextlib.contextmanager` objects also work as decorators,
covering framework-style integration where a `with` block does not fit.

The `exec` → `execute` rename rides the same major version: `execute` reads as
a switch in prose ("allow function execution") and avoids the shadow of the
built-in `exec`.

## Alternatives Considered

- **Rename only** (`copy_mode`, `snapshot_mode`, `active_mode`, ...): keeps
  the mutable value object, so the copy contract still needs explaining and
  the default singleton stays corruptible. Rejected.
- **Writable `mode` property** (`cache.mode = replace(cache.mode, ...)`):
  property assignment reads like persistent configuration but changes only
  the current context and never restores. It re-creates the `set_mode` leak
  behind more attractive syntax. Rejected.
- **Per-function mode** (decorator-level flags, a per-function ContextVar, or
  function-scoped context managers): the mode's scope is deliberately the
  cache instance times the context — that is what makes cache-wide
  operational moves (circuit-breaking a failing Redis, `write_only` during a
  deploy, `read_only` warmup validation) expressible. Function-level control
  has a cheaper answer that already works: give the function its own
  `RedisFuncCache` instance sharing the same client pool; instance isolation
  is near-free because policies are stateless. Adding per-function mode would
  split the state, dilute the cache-level circuit breaker, and require a
  flag-merge semantics (decorator default ∩ context active) documented and
  tested for marginal benefit. Rejected for now; revisit only if a real
  use case appears where instance isolation is genuinely inconvenient.
- **Keep `set_mode`/`reset_mode` with a deprecation cycle**: the audience
  these served (framework integration) is covered by `mode_context` used as
  a decorator; the token pair's only remaining use is the leak. Since this
  lands in the 2.0 major, there is no compatibility argument for keeping a
  documented footgun. Removed outright.

## Consequences

1. `Mode` is `@dataclass(frozen=True)` with flags `read`, `write`, `execute`
   (all defaulting to `True`). `DEFAULT_MODE` remains a safe shared constant.
2. `RedisFuncCache.mode` is a read-only property returning the mode active in
   the current context. Assigning to it raises.
3. `get_mode` / `set_mode` / `reset_mode` are removed in 2.0. The migration is
   mechanical (`docs/usage/migration.md`); the previous `mode_context` example
   already showed the target shape.
4. All mode installation flows through `mode_context` / `no_cache` /
   `read_only` / `write_only`. Their semantics are unchanged.
5. Docs, `tests/test_mode.py`, `tests/test_async_context.py`,
   `tests/test_handler.py` and `tests/test_api_surface.py` are updated
   accordingly.
