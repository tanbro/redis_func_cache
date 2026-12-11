"""Stable fingerprints of callables, shared by hashers and multiple policies.

The fingerprint of a callable is the pair of its fullname and (optionally) its
bytecode — the inputs that never change for a given function object. A hash object
seeded with the fingerprint can therefore be computed once and reused: hash digests
are defined over the byte stream, so seeding incrementally is identical to hashing
the concatenation, and any number of readers may call ``digest()``-style accessors
on the seeded object without consuming it. Callers who need to ``update()`` further
data must operate on ``copy()`` and never on the cached object itself.
"""

from __future__ import annotations

import hashlib
import types
from base64 import b64encode
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .typing import HashObjectProto

__all__ = (
    "MAX_FINGERPRINT_HASH_ENTRIES",
    "b64digest",
    "calculate_callable_fullname",
    "get_callable_bytecode",
    "hash_fingerprint",
)


def b64digest(x: HashObjectProto) -> bytes:
    """Convert hash digest to base64 string.

    Args:
        x: The hash object.

    Returns:
        The base64 encoded digest of the hash object.

    This function takes a hash object (e.g., SHA256, MD5, etc.) and returns its digest,
    encoded in Base64 format, with `"="` paddings stripped.

    It is useful when you need to represent a hash value in a compact and readable format.
    """
    return b64encode(x.digest()).rstrip(b"=")


@lru_cache
def calculate_callable_fullname(val: Callable) -> str:
    if not callable(val):
        raise TypeError("object must be callable")
    if isinstance(val, staticmethod):
        val = val.__func__
    if isinstance(val, types.FunctionType):
        module, qualname = val.__module__, val.__qualname__
    elif isinstance(val, types.MethodType) and isinstance(val.__self__, type):
        func = val.__func__
        if not isinstance(func, types.FunctionType):
            raise TypeError(f"Unsupported method {val!r}")
        module = func.__module__
        qualname = f"{val.__self__.__qualname__}.{func.__name__}"
    else:
        raise TypeError(
            f"Can not calculate a stable cross-process hash for {type(val).__name__}. "
            "Only functions, static methods and class methods are supported. "
            "Wrap it in a plain function, or use excludes/excludes_positional for methods."
        )
    return f"{module}:{qualname}"


@lru_cache
def get_callable_bytecode(val: Callable) -> bytes:
    """Retrieve the bytecode of the given callable object.

    Args:
        obj: The function to retrieve bytecode from.

    Returns:
        The bytecode of the function, or `b""` if the function has no `__code__` attribute.
    """
    if not callable(val):
        raise TypeError("object must be callable")
    if isinstance(val, staticmethod):
        val = val.__func__
    # Function objects have a `__code__` attribute, but not all callable objects are functions
    try:
        return val.__code__.co_code  # type: ignore
    except AttributeError:
        return b""


MAX_FINGERPRINT_HASH_ENTRIES = 1024
"""Upper bound of the fingerprint cache; a safety valve, not a tuned limit.

Entries normally track one decorated function each (dozens to hundreds in real projects), so the bound is only reached by pathological dynamic-callable usage.
"""


@lru_cache(maxsize=MAX_FINGERPRINT_HASH_ENTRIES)
def hash_fingerprint(algorithm: str, use_bytecode: bool, fn: Callable) -> HashObjectProto:
    """Return the hash object seeded with the fingerprint of ``fn``.

    The result is cached per ``(algorithm, use_bytecode, fn)``: the cache key holds
    only the fields the fingerprint consumes, so configurations differing merely in
    digest encoding or in argument serializer share one entry.

    The cached object itself must never be updated — always operate on a copy.

    Args:
        algorithm: Name of the hash algorithm, as accepted by :func:`hashlib.new`.
        use_bytecode: Whether to include the bytecode of ``fn`` in the fingerprint.
        fn: The callable to fingerprint.

    Returns:
        The seeded hash object, suitable for further ``update()`` calls on a
        ``copy()``, or for direct digest-style reads.
    """
    h = hashlib.new(algorithm, calculate_callable_fullname(fn).encode())
    if use_bytecode:
        h.update(get_callable_bytecode(fn))
    return h
