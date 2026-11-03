"""Where things live: the runs directory, what to mount, and where to mirror.

Nothing here is a convention imposed on the project: the mounted directory is
derived from the module being run. Values are read through functions rather
than module constants, so CLI flags parsed after import still apply.
"""

from __future__ import annotations

import contextvars
import importlib
import os
from contextlib import contextmanager
from pathlib import Path

# Set by configure(); an entry here wins over the environment.
_OVERRIDES: dict = {}

# Set by defaults() for the length of a with-block, and wins over configure().
# A ContextVar rather than a global, so concurrent requests each see their own.
_SCOPED_MIRROR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bridges_mirror", default=None
)


def configure(runs: str | Path | None = None, mount: str | Path | None = None,
              mirror: str | None = None) -> None:
    """Override the environment for this process. Call before running anything.

        bridges.configure(runs="/var/lib/myapp/runs", mirror="s3://bucket/runs")
    """
    if runs is not None:
        _OVERRIDES["runs"] = Path(runs).expanduser()
    if mount is not None:
        _OVERRIDES["mount"] = Path(mount).expanduser()
    if mirror is not None:
        # Kept as a string: Path("s3://bucket/runs") would collapse the "//".
        _OVERRIDES["mirror"] = mirror


@contextmanager
def defaults(*, mirror: str):
    """Settings for every run started inside the block, restored on exit.

        with bridges.defaults(mirror="hf://datasets/me/ablation-a/runs"):
            train.remote(lr=1e-3)
            evaluate.remote()
    """
    token = _SCOPED_MIRROR.set(mirror)
    try:
        yield
    finally:
        _SCOPED_MIRROR.reset(token)


def _override_or_env(key: str, env_var: str) -> Path | None:
    """The configure() value, else the environment variable, else None."""
    if key in _OVERRIDES:
        return _OVERRIDES[key].resolve()
    raw = os.environ.get(env_var)
    return Path(raw).expanduser().resolve() if raw else None


def runs_dir() -> Path:
    """Where run directories are written. --runs, BRIDGES_RUNS, else ./runs."""
    return _override_or_env("runs", "BRIDGES_RUNS") or (Path.cwd() / "runs").resolve()


def mirror_url() -> str | None:
    """Where finished runs are copied: a defaults() block, then --mirror or
    configure(), then BRIDGES_MIRROR, else nowhere."""
    scoped = _SCOPED_MIRROR.get()
    if scoped:
        return scoped
    if "mirror" in _OVERRIDES:
        return _OVERRIDES["mirror"]
    return os.environ.get("BRIDGES_MIRROR") or None


def bridges_pkg() -> Path:
    """The bridges package directory itself, for mounting into a container."""
    return Path(__file__).resolve().parent


def import_root(ref: str) -> Path:
    """The directory that must be on sys.path for ``ref`` to import.

    For ``pkg.sub.mod:fn`` at ``/x/pkg/sub/mod.py`` this is ``/x``. Never
    overridden: --mount widens what a job can see, not where its module is
    imported from.
    """
    module_name = ref.split(":")[0]
    module = importlib.import_module(module_name)
    if not getattr(module, "__file__", None):
        raise RuntimeError(f"cannot locate {module_name} on disk (namespace package?)")

    path = Path(module.__file__).resolve()
    # One level per dot, plus one when the module is a package, since its
    # __init__.py sits one directory deeper.
    depth = module_name.count(".")
    if path.name == "__init__.py":
        depth += 1
    return path.parents[depth]


def mount_root(ref: str) -> Path:
    """The directory mounted at /app. --mount, BRIDGES_MOUNT, else the import root.

    Widen it for a job that reads files outside its package, such as a
    datasets/ directory beside src/. The import root then goes on PYTHONPATH
    as a path inside the mount.
    """
    return _override_or_env("mount", "BRIDGES_MOUNT") or import_root(ref)
