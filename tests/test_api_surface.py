"""Executable declaration of the public vs. internal API boundary.

Mirrors the "Public vs. internal surface" section of the
``RedisFuncCache`` class docstring: the stable set must keep existing
(this test guards against accidental removal); the internal set is the
complement that carries no stability guarantee in documentation.
"""

from redis_func_cache import RedisFuncCache

STABLE_PUBLIC_METHODS = (
    # the decorator
    "decorate",
    # mode context managers
    "mode_context",
    "no_cache",
    "read_only",
    "write_only",
    "stats_context",
    # maintenance facade
    "purge",
    "apurge",
    "vacuum",
    "avacuum",
    "get_size",
    "aget_size",
    # introspection points
    "get_client",
)

INTERNAL_METHODS = (
    "exec",
    "aexec",
    "make_bound",
    "prepare",
    "serialize",
    "deserialize",
)


def test_stable_public_surface_exists():
    for name in STABLE_PUBLIC_METHODS:
        assert callable(getattr(RedisFuncCache, name)), name


def test_internal_surface_is_declared():
    """The internal methods exist (renaming them would break users silently)."""
    for name in INTERNAL_METHODS:
        assert callable(getattr(RedisFuncCache, name)), name


def test_boundary_is_documented():
    """The class docstring declares the boundary, so readers see it in the API docs."""
    doc = RedisFuncCache.__doc__ or ""
    assert "Public vs. internal surface" in doc
    for name in INTERNAL_METHODS:
        assert f":meth:`{name}`" in doc, name
