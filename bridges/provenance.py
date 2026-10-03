"""What a run ran in, recorded beside it.

A run's arguments already say what was *called*. This says what it was called
against: which image, generated from which Dockerfile, for which architecture,
from which commit of which directory, by which version of bridges.

Without it, a run is only reproducible until someone edits an `Image` spec —
the tag is a hash of a Dockerfile that was generated in memory and never
written down, so the old tag stops resolving to anything reconstructable.

Recorded when the run is prepared, not after it finishes, because every input
is known by then: an image tag is a pure function of its spec and does not need
the build to have happened.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from bridges import config, logging_config, store
from bridges.core import Job

logger = logging_config.get(__name__)

FILENAME = "provenance.json"

# Enough to see what is going on without turning the record into a diff.
_MAX_DIRTY_PATHS = 20


def _bridges_version() -> str:
    try:
        from importlib.metadata import version

        return version("bridges")
    except Exception:
        # Running from a source tree that was never installed.
        return "unknown"


def _git(root: Path) -> dict | None:
    """Commit and cleanliness of ``root``, or None when it is not a checkout."""

    def git(*args) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=5,
        )

    try:
        head = git("rev-parse", "HEAD")
        if head.returncode != 0:
            return None
        branch = git("rev-parse", "--abbrev-ref", "HEAD")
        status = git("status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        # No git binary, or it hung. Not a reason to fail a run.
        return None

    # A dirty tree means the sha does not describe what actually ran, which is
    # exactly what someone reading this later needs to be warned about. The
    # paths come along so the warning is checkable rather than just alarming --
    # a modified source file and a stray editor backup both read as "dirty"
    # otherwise.
    changed = _changed_paths(status.stdout, root)
    return {
        "sha": head.stdout.strip(),
        "branch": branch.stdout.strip() or None,
        "dirty": bool(changed),
        "dirty_paths": changed[:_MAX_DIRTY_PATHS],
    }


def _changed_paths(porcelain: str, root: Path) -> list:
    """Paths differing from HEAD, excluding the run directory we wrote ourselves.

    Bridges puts runs inside the project by default, so without this the first
    run of any job marks its own repository dirty. Nothing else is filtered:
    `__pycache__` and friends are the ecosystem's noise, and .gitignore is
    where a project says so -- git has already applied it by this point.
    """
    try:
        ours = config.runs_dir().relative_to(root).as_posix()
    except ValueError:
        ours = None  # runs live outside the project; nothing to filter

    changed = []
    for line in porcelain.splitlines():
        # Porcelain v1: two status characters, a space, then the path.
        status, path = line[:2], line[3:].strip()
        if not path:
            continue
        # A rename or copy reads "old -> new". The destination is the file that
        # is there now, so that is the one worth naming.
        if status[0] in ("R", "C") and " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        if ours and (path == ours or path.startswith(f"{ours}/")):
            continue
        changed.append(path)
    return sorted(changed)


def describe(job: Job) -> dict:
    """Everything worth knowing about the environment a job is about to run in."""
    image = job.image
    mount_root = config.mount_root(job.ref)

    return {
        "bridges_version": _bridges_version(),
        "job_ref": job.ref,
        "image": {
            "tag": image.tag,
            "base": image.base,
            "platform": image.platform,
            # The generated Dockerfile exists nowhere else -- it is piped to
            # docker build on stdin and discarded.
            "dockerfile": image.dockerfile(),
        },
        "code": {
            "mount_root": str(mount_root),
            "import_root": str(config.import_root(job.ref)),
            "git": _git(mount_root),
        },
        "resources": {"num_gpus": job.num_gpus, "timeout": job.timeout},
    }


def write(job: Job, run_dir: Path) -> None:
    """Record provenance beside a run. Never fails the run."""
    try:
        (run_dir / FILENAME).write_text(json.dumps(describe(job), indent=2))
    except Exception:
        logger.warning(
            "run=%s could not record provenance", run_dir.name, exc_info=True
        )


def read(run_dir: Path) -> dict | None:
    """The provenance of a past run, or None if it predates this being kept."""
    return store.read_json(run_dir / FILENAME)
