"""Where things live: the runs directory, and what to mount into a container.

Nothing here is a convention imposed on the host project. The directory that
gets mounted is *derived* from the function being run, so a project can lay its
code out however it likes and does not need a package named `jobs`, a marker
file, or any Bridges-shaped structure at all.

Values are read through functions rather than module constants. A constant is
evaluated at import time, which is before the CLI has parsed its flags -- the
same capture-the-old-binding trap that the job registry used to warn about.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

# Set by configure(); an entry here wins over the environment.
_OVERRIDES: dict = {}


def configure(runs: str | Path | None = None, mount: str | Path | None = None) -> None:
    """Apply CLI overrides. Call before anything reads a path."""
    if runs is not None:
        _OVERRIDES["runs"] = Path(runs).expanduser()
    if mount is not None:
        _OVERRIDES["mount"] = Path(mount).expanduser()


def reset() -> None:
    """Drop every override, falling back to the environment. For tests."""
    _OVERRIDES.clear()


def _resolve(key: str, env_var: str, fallback) -> Path:
    """Precedence, stated once: CLI override, then environment, then default."""
    if key in _OVERRIDES:
        return _OVERRIDES[key].resolve()
    raw = os.environ.get(env_var)
    if raw:
        return Path(raw).expanduser().resolve()
    return fallback()


def runs_dir() -> Path:
    """Where run directories are written. --runs, BRIDGES_RUNS, else ./runs."""
    return _resolve("runs", "BRIDGES_RUNS", lambda: (Path.cwd() / "runs").resolve())


def bridges_pkg() -> Path:
    """The bridges package directory itself, for mounting into a container."""
    return Path(__file__).resolve().parent


def import_root(ref: str) -> Path:
    """The directory that must be on sys.path for ``ref`` to import.

    Derived from the module's own location rather than from any convention:
    import it, then climb out of the package it lives in. For
    ``pkg.sub.mod:fn`` at ``/x/pkg/sub/mod.py`` that yields ``/x`` -- the same
    directory Python itself resolved the import against.

    Never overridden. --mount widens what is *visible* to a job; it cannot
    change where the job's own module is imported from, because that is a fact
    about the module rather than a preference.
    """
    module_name = ref.split(":")[0]
    module = importlib.import_module(module_name)
    if not getattr(module, "__file__", None):
        raise RuntimeError(f"cannot locate {module_name} on disk (namespace package?)")

    path = Path(module.__file__).resolve()
    # One level per dot, plus one more when the module is a package, since its
    # file sits one directory deeper than a plain module's would.
    depth = module_name.count(".")
    if path.name == "__init__.py":
        depth += 1
    return path.parents[depth]


def mount_root(ref: str) -> Path:
    """The directory to mount at /app. Defaults to the import root.

    --mount or BRIDGES_MOUNT widen it, for a job that reads files living above
    its own package root -- a datasets/ directory beside src/, say. The import
    root stays where it is and is put on PYTHONPATH as a path inside the mount,
    so widening what is visible never breaks the job's own import.
    """
    return _resolve("mount", "BRIDGES_MOUNT", lambda: import_root(ref))
