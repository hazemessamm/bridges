"""The Python 3.9-compatible annotation reading core.py used before 3.10+.

Superseded when bridges dropped Python 3.9. describe_signature read
annotations raw, so a job module with ``from __future__ import annotations``
handed _describe strings like "bridges.File": ``ann is File`` never matched
and every parameter fell through to kind "json". The fix,
``inspect.signature(fn, eval_str=True)``, does not exist on 3.9.

_unwrap_optional compared ``str(origin)`` because ``types.UnionType`` does not
exist on 3.9 either.

Kept as they stood.
"""

import inspect
import typing


def _unwrap_optional(ann):
    """Optional[X] / X | None -> (X, True); anything else -> (ann, False)."""
    origin = typing.get_origin(ann)
    if origin is typing.Union or (origin is not None and str(origin) == "types.UnionType"):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    return ann, False


def describe_signature(fn) -> list:
    sig = inspect.signature(fn)
    return [_describe(n, p) for n, p in sig.parameters.items()]  # noqa: F821
