"""Copy a finished run to any fsspec URL: s3://, gs://, hf://, or a plain path.

    bridges --mirror s3://bucket/runs run mypkg.train:main

Docker cannot bind-mount an object store, so the container still writes to the
local run directory, and this copies it once the container exits, in the same
layout: <url>/<run_id>/run.json and so on. fsspec is an optional extra and is
imported only here, so the base install stays standard library only.
"""

from __future__ import annotations

import logging
from pathlib import Path

from bridges import store

logger = logging.getLogger(__name__)


def target(base: str, run_id: str) -> str:
    """Where one run lands under a mirror URL."""
    return f"{base.rstrip('/')}/{run_id}"


def upload(run_dir: Path, dest: str) -> None:
    """Copy everything in ``run_dir`` to ``dest``, run.json last.

    Object stores cannot upload a directory atomically, so the record's
    presence marks a complete copy; a half-finished one has no run.json, and
    store.recent skips it.
    """
    try:
        from fsspec.core import url_to_fs
    except ImportError:
        raise RuntimeError(
            f"mirroring to {dest} needs fsspec and a backend for its protocol: "
            "pip install 'pybridges[s3]' (or [gcs], [azure], [hf])"
        ) from None

    fs, root = url_to_fs(dest)
    record = run_dir / store.RECORD
    # By path, not name: a job output may also be called run.json.
    entries = [p for p in sorted(run_dir.rglob("*")) if p != record]
    # Directories are in the list, parents first, as in fsspec's own recursive
    # put: a local target needs them created and object stores skip them. The
    # run's own directory is not in it, so it is made first.
    fs.makedirs(root, exist_ok=True)
    fs.put([str(p) for p in entries],
           [f"{root}/{p.relative_to(run_dir).as_posix()}" for p in entries])
    fs.put_file(str(record), f"{root}/{store.RECORD}")


def push(run_id: str, base: str, on_log) -> bool:
    """Mirror one run and record where it went. True if the copy completed.

    Never changes the run's status: a failed upload is retried with
    `bridges mirror <run_id>`, not by rerunning the whole job.
    """
    dest = target(base, run_id)
    # Recorded first, so the copy that lands already says where it lives.
    store.update(run_id, mirror=dest, mirror_error=None)
    on_log(f"mirroring to {dest}")
    try:
        upload(store.run_dir(run_id), dest)
    except Exception as exc:
        logger.exception("run=%s mirror to %s failed", run_id, dest)
        store.update(run_id, mirror_error=str(exc))
        on_log(f"mirror failed, run kept locally: {exc}")
        return False
    return True
