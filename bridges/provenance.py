"""What a run ran in, recorded beside it as provenance.json.

call.json says what was called; this says what it ran against: the image and
the Dockerfile it came from, the architecture, the git commit, and the bridges
version. The Dockerfile is generated in memory, so without this an edited
`Image` spec leaves no way to rebuild an old run's image. Written when the run
is prepared, since all of it is known before the build.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from bridges import config, store
from bridges.__version__ import __version__
from bridges.core import Job

logger = logging.getLogger(__name__)

FILENAME = "provenance.json"

# Enough to see what is going on without turning the record into a diff.
_MAX_DIRTY_PATHS = 20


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

    # The paths make "dirty" checkable: otherwise a modified source file and a
    # stray editor backup look the same.
    changed = _changed_paths(status.stdout, root)
    return {
        "sha": head.stdout.strip(),
        "branch": branch.stdout.strip() or None,
        "dirty": bool(changed),
        "dirty_paths": changed[:_MAX_DIRTY_PATHS],
    }


def _changed_paths(porcelain: str, root: Path) -> list:
    """Paths differing from HEAD, minus the runs directory bridges writes itself.

    Runs live inside the project by default, so otherwise every run would mark
    its own repository dirty. Anything else is for the project's .gitignore.
    """
    try:
        ours = config.runs_dir().relative_to(root).as_posix()
    except ValueError:
        ours = None  # runs live outside the project; nothing to filter

    changed = []
    for line in porcelain.splitlines():
        # Porcelain v1: two status characters, a space, then the path.
        status, path = line[:2], line[3:].strip()
        # A rename or copy reads "old -> new"; name the file that is there now.
        if status[0] in ("R", "C"):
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
        "bridges_version": __version__,
        "job_ref": job.ref,
        "image": {
            "tag": image.tag,
            "base": image.base,
            "platform": image.platform,
            # Exists nowhere else: it is piped to docker build and discarded.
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
