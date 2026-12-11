"""Scripts: the *declarations* dimension of a policy.

A :class:`Scripts` object declares everything needed to *state* what a policy
runs against Redis — it is **pure declaration and pure functions**:

- which Lua script files implement the get/put/vacuum operations,
- which Redis structure the index is (sorted set vs set),
- any extra ARGV entries the scripts expect (e.g. the MRU flag on ARGV[7]).

It never touches a client or an adapter: the Lua source texts are read (and
cached, they are static per declaration) through :meth:`Scripts.read_get_put_scripts`
and :meth:`Scripts.read_vacuum_script`, and all invocation lives in
:meth:`~redis_func_cache.policies.Policy` — the single entry point to the
Redis side, which forwards the text to its per-call adapter's ``run_script``.
The ARGV layout shared by the scripts is encoded by the module-level
:func:`build_get_args` / :func:`build_put_args` helpers.

It is one of the three orthogonal components composed into a
:class:`~redis_func_cache.policies.Policy`:

- :class:`~redis_func_cache.keying.Keying` — how Redis keys are named
- :class:`~redis_func_cache.hashing.Hasher` — how each call is hashed to a sub-key
- :class:`Scripts` — which Lua scripts run and what they expect

.. versionchanged:: 1.0
    Replaces the ``mixins.scripts`` mixin classes; invocation moved to Policy.

.. versionchanged:: 1.1
    Per-adapter script registration removed: script invocation state is
    cached inside the adapter itself (which its cache owns), leaving this
    class fully adapter-free.
"""

from __future__ import annotations

import importlib.resources
import math
import sys
from abc import ABC
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import lru_cache
from textwrap import dedent
from typing import TYPE_CHECKING, Any
from warnings import warn

from .serializers import json_encode
from .typing import Encodable, ScriptText, is_module

if sys.version_info < (3, 12):  # pragma: no cover
    from typing_extensions import override
else:  # pragma: no cover
    from typing import override

if TYPE_CHECKING:  # pragma: no cover
    from typing import Literal

__all__ = (
    "FifoScripts",
    "FifoTScripts",
    "GdsfScripts",
    "HyperbolicScripts",
    "LfuScripts",
    "LruScripts",
    "LruTScripts",
    "LruTrScripts",
    "MruScripts",
    "RrScripts",
    "Scripts",
    "build_get_args",
    "build_put_args",
    "read_lua_file",
)


def build_get_args(
    update_ttl: bool,
    ttl: int,
    hash_value: Encodable,
    options: Mapping[str, Any] | None = None,
) -> list[Encodable]:
    """Assemble the ARGV list of the get Lua scripts.

    Layout: ``ARGV[1]=update_ttl, ARGV[2]=ttl, ARGV[3]=hash_value,
    ARGV[4]=options JSON``. The options JSON is serialized here; pass
    :data:`None` for the reserved slot.

    Args:
        update_ttl: Whether to refresh the TTL of the cache structures.
        ttl: Time-to-live of the cache in seconds.
        hash_value: The hash of this call (index member / hash field).
        options: Reserved options mapping, or None.

    Returns:
        The ARGV list expected by the get scripts.
    """
    encoded_options = json_encode(options) if options is not None else b"{}"
    return [int(update_ttl), ttl, hash_value, encoded_options]


def build_put_args(
    maxsize: int,
    update_ttl: bool,
    ttl: int,
    hash_value: Encodable,
    value: Encodable,
    field_ttl: int,
    ext_args: Iterable[Encodable] | None = None,
    options: Mapping[str, Any] | None = None,
) -> list[Encodable]:
    """Assemble the ARGV list of the put Lua scripts.

    The core arguments occupy ARGV[1..6]; any extra arguments (e.g. the MRU
    flag) start at ARGV[7]; the reserved options JSON always goes last —
    the Lua scripts rely on that fixed layout.

    Args:
        maxsize: The maximum size of the cache.
        update_ttl: Whether to refresh the TTL of the cache structures.
        ttl: Time-to-live of the cache in seconds.
        hash_value: The hash of this call (index member / hash field).
        value: The serialized value to store.
        field_ttl: Time-to-live of the hash field.
        ext_args: Extra arguments from :meth:`Scripts.calc_ext_args`.
        options: Reserved options mapping, or None.

    Returns:
        The ARGV list expected by the put scripts.
    """
    encoded_options = json_encode(options) if options is not None else b"{}"
    return [maxsize, int(update_ttl), ttl, hash_value, value, field_ttl, *(ext_args or ()), encoded_options]


try:  # pragma: no cover
    import pygments  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    pygments = None  # type: ignore[assignment]
    _LUA_PYGMENTS_FILTER_TYPES = None
else:  # pragma: no cover
    from pygments.filter import simplefilter
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment, String

    _LUA_PYGMENTS_FILTER_TYPES = (
        String.Doc,
        Comment,
        Comment.Hashbang,
        Comment.Multiline,
        Comment.Preproc,
        Comment.PreprocFile,
        Comment.Single,
        Comment.Special,
    )


@lru_cache
def read_lua_file(file: str) -> str:
    """Read a Lua file from the package resources.

    Args:
        file: The name of the Lua file to read.

    Returns:
        The contents of the Lua file as a string.

    Note:
        - This function locates and reads the entire text content of a specified Lua file.
          It uses the :mod:`importlib.resources` to locate the file.
        - This function utilizes the :mod:`pygments` library to remove comments and empty lines from the Lua script.
          If :mod:`pygments` is not installed, the source code will be returned unchanged.
    """
    if __package__ is None:
        raise RuntimeError("__package__ is None")
    source = dedent(importlib.resources.files(__package__).joinpath("lua").joinpath(file).read_text("utf-8")).strip()
    if is_module(pygments):  # pragma: no cover
        lexer = get_lexer_by_name("lua")  # pyright: ignore[reportPossiblyUnboundVariable]
        if lexer is None:  # pragma: no cover
            warn("Lua lexer not found in pygments, return source code as is", RuntimeWarning)
            return source
        lexer.add_filter(_lua_source_code_filter())  # pyright: ignore[reportCallIssue]
        code = "".join(tok_str for _, tok_str in lexer.get_tokens(source))
        # remote empty lines
        return "\n".join(s for line in code.splitlines() if (s := line.strip()))
    return source


if is_module(pygments):

    @simplefilter  # pyright: ignore[reportPossiblyUnboundVariable]
    def _lua_source_code_filter(self, lexer, stream, options):
        if _LUA_PYGMENTS_FILTER_TYPES is None:
            raise RuntimeError("_LUA_PYGMENTS_FILTER_TYPES is None")
        yield from ((ttype, value) for ttype, value in stream if ttype not in _LUA_PYGMENTS_FILTER_TYPES)


class Scripts(ABC):
    """Declare the Lua scripts and Redis-structure facts of a policy.

    Subclasses set :attr:`get_script` / :attr:`put_script` /
    :attr:`vacuum_script` / :attr:`index_structure` and may override
    :meth:`calc_ext_args` (extra ARGV entries). Invoking the scripts is the
    policy's job (via its per-call adapter), not this class's: the instance
    holds nothing but the declared facts and the cached script texts.
    """

    get_script: str
    """File name of the Lua script implementing the cache read."""
    put_script: str
    """File name of the Lua script implementing the cache write."""
    vacuum_script: str = "vacuum.lua"
    """File name of the Lua script implementing vacuum."""
    index_structure: Literal["zset", "set"] = "zset"
    """The Redis structure of the index (``KEYS[1]`` of the scripts).

    ``"zset"`` (default) means the sorted-set based policies, ``"set"`` the
    RR family. Consumed by :meth:`Policy.get_size` to dispatch between
    ``ZCARD`` and ``SCARD`` when counting entries.
    """

    def __init__(self) -> None:
        # Lazily-read Lua source texts: static per declaration, safe to cache on the shared preset.
        # They reference no client and no adapter.
        self._lua_texts: tuple[ScriptText, ScriptText] | None = None
        self._vacuum_text: str | None = None

    def calc_ext_args(
        self,
        fn: Callable | None = None,
        args: Sequence | None = None,
        kwds: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> Iterable[Encodable] | None:
        """Extra ARGV entries the scripts expect, beyond the core put arguments.

        The core arguments occupy ARGV[1..6]; the first value returned here must
        land on ARGV[7] (e.g. the MRU flag); the reserved options JSON goes last.

        Args:
            fn: The function being cached.
            args: Positional arguments.
            kwds: Keyword arguments.
            options: Decorator-local keyword arguments from ``cache(...)``
                (may be None); policies that need a per-function declaration
                (e.g. GDSF's ``cost``) read it here.

        Returns:
            Iterable of extra encodable arguments, or None.
        """
        return None

    def read_get_put_scripts(self) -> tuple[ScriptText, ScriptText]:
        """Read and clean the get/put Lua scripts from package resources.

        The texts are static per declaration, so the read happens once and is
        cached on the instance.
        """
        if self._lua_texts is None:
            self._lua_texts = (read_lua_file(self.get_script), read_lua_file(self.put_script))
        return self._lua_texts

    def read_vacuum_script(self) -> str:
        """Read and clean the vacuum Lua script; see :meth:`read_get_put_scripts` for the caching."""
        if self._vacuum_text is None:
            self._vacuum_text = read_lua_file(self.vacuum_script)
        return self._vacuum_text


class FifoScripts(Scripts):
    """Scripts for the FIFO policies (sorted set index, insertion-order scores)."""

    get_script = "fifo_get.lua"
    put_script = "fifo_put.lua"


class FifoTScripts(Scripts):
    """Scripts for the FIFO-T policies (sorted set index, timestamp scores)."""

    get_script = "fifo_get.lua"
    put_script = "fifo_t_put.lua"


class LfuScripts(Scripts):
    """Scripts for the LFU policies (sorted set index, frequency scores)."""

    get_script = "lfu_get.lua"
    put_script = "lfu_put.lua"


class HyperbolicScripts(Scripts):
    """Scripts for the Hyperbolic policies (sorted set index, LFU-with-aging scores).

    The score is the Hyperbolic priority ``log(freq + 1) / (age + 1) ^ 0.25``,
    recomputed on every access from a per-entry metadata field
    (``<hash>:m`` in the value hash) that stores the access frequency and the
    last-access time (every access resets the clock, per the Hyperbolic
    Caching paper). See ``lua/hyperbolic_put.lua`` for the full contract.

    .. versionadded:: 1.0
    """

    get_script = "hyperbolic_get.lua"
    put_script = "hyperbolic_put.lua"


class GdsfScripts(Scripts):
    """Scripts for the GDSF policies (sorted set index, cost-benefit scores).

    The score is the Greedy-Dual-Size priority ``freq * cost / size``
    (Cherkasova 1998), where ``size`` is the serialized byte length of the
    stored value (computed in Lua from ARGV[5]) and ``cost`` is the per-function
    miss cost the user declares as the ``cost`` decorator kwarg. ``cost`` travels
    as an extra argument (ARGV[7]); a per-entry metadata field (``<hash>:m``)
    stores ``"<freq> <cost>"`` so hits can re-score. See ``lua/gdsf_put.lua``.

    .. versionadded:: 1.0
    """

    get_script = "gdsf_get.lua"
    put_script = "gdsf_put.lua"

    #: Default miss cost when the ``cost`` decorator kwarg is absent.
    DEFAULT_COST = 1.0

    @override
    def calc_ext_args(
        self,
        fn: Callable | None = None,
        args: Sequence | None = None,
        kwds: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> tuple[float]:
        """Pass the per-function miss ``cost`` (ARGV[7]).

        Reads the ``cost`` decorator kwarg (default 1.0). The value is coerced
        with ``float()`` — whatever that raises for a non-numeric value is
        propagated as-is; a non-positive or non-finite result raises
        ``ValueError``. No fallback, per the GDSF design decision (a zero cost
        would make every score zero and eviction degenerate).

        Infinity is rejected for the mirror-image reason: Redis accepts an
        infinite ZSET score, and eviction is ``ZPOPMIN`` (lowest first), so an
        ``inf``-cost entry could never be evicted at all.
        """
        raw = None if options is None else options.get("cost")
        cost = self.DEFAULT_COST if raw is None else float(raw)
        if not math.isfinite(cost) or cost <= 0:
            raise ValueError(f"cost must be a positive finite number, got {cost!r}")
        return (cost,)


class LruScripts(Scripts):
    """Scripts for the LRU policies (sorted set index, recency scores)."""

    get_script = "lru_get.lua"
    put_script = "lru_put.lua"


class LruTScripts(Scripts):
    """Scripts for the LRU-T policies (sorted set index, timestamp scores)."""

    get_script = "lru_t_get.lua"
    put_script = "lru_t_put.lua"


class MruScripts(Scripts):
    """Scripts for the MRU policies.

    Uses the LRU script pair with the ``mru`` flag passed as an extra argument,
    which must land on ARGV[7].
    """

    get_script = "lru_get.lua"
    put_script = "lru_put.lua"

    @override
    def calc_ext_args(
        self,
        fn: Callable | None = None,
        args: Sequence | None = None,
        kwds: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> tuple[str]:
        """Pass the MRU eviction-direction flag (ARGV[7])."""
        return ("mru",)


class RrScripts(Scripts):
    """Scripts for the RR policies.

    The RR family indexes cache entries in a Redis SET instead of a sorted set.
    """

    get_script = "rr_get.lua"
    put_script = "rr_put.lua"
    index_structure = "set"


class LruTrScripts(Scripts):
    """Scripts for the LRU-T policies with random admission (the ``lru_tr`` family).

    Reads are served by the shared ``lru_t_get.lua``; writes go through
    ``lru_tr_put.lua`` — the LRU-T put script plus a random-admission block:
    entries already in the index always pass through (an update must never be
    dropped), while a **new** insertion is rejected with probability ``reject_p``
    (the script returns 0 without writing; no eviction is triggered for it).
    This is the fixed-probability admission rule — the cheap anti-scan-pollution
    baseline of the TinyLFU admission principle.

    The rejection draws on Lua's ``math.random``, seeded per script execution
    from Redis 7.0 on: random admission therefore requires **Redis >= 7.0**.

    The baked rejection probability (default :attr:`DEFAULT_P`) travels as an
    extra argument (ARGV[7]); the ``reject_p`` decorator kwarg overrides it per
    function (resolved by :meth:`calc_ext_args`, validated like the GDSF
    ``cost`` — no fallback).

    .. versionadded:: 1.0
    """

    get_script = "lru_t_get.lua"
    put_script = "lru_tr_put.lua"

    #: Default rejection probability for new insertions.
    DEFAULT_P = 0.5

    def __init__(self, reject_p: float = DEFAULT_P) -> None:
        """Declare the rejection probability baked into the scripts.

        Args:

            reject_p: Probability of rejecting a new insertion, within ``[0, 1]``.
                Non-numeric values propagate whatever ``float()`` raises; a
                value outside the range (or NaN) raises ``ValueError``.
        """
        super().__init__()
        probability = float(reject_p)
        if math.isnan(probability) or not 0.0 <= probability <= 1.0:
            raise ValueError(f"reject_p must be within [0, 1], got {reject_p!r}")
        self.reject_p = probability

    @override
    def calc_ext_args(
        self,
        fn: Callable | None = None,
        args: Sequence | None = None,
        kwds: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> tuple[float]:
        """Pass the effective rejection probability (ARGV[7]).

        The baked ``reject_p`` is the default; the ``reject_p`` decorator kwarg
        overrides it. Validation matches the GDSF ``cost`` semantics: a
        non-numeric value propagates whatever ``float()`` raises, and a value
        outside ``[0, 1]`` (or NaN) raises ``ValueError`` — no fallback.
        """
        raw = self.reject_p if options is None else options.get("reject_p", self.reject_p)
        p = float(raw)
        if math.isnan(p) or not 0.0 <= p <= 1.0:
            raise ValueError(f"reject_p must be within [0, 1], got {raw!r}")
        return (p,)
