"""Cache keys: a hash of everything a run's result depends on.

Two runs with the same key ran the same job code, in the same image, on the same
arguments and input files. Files count by contents and by name or relative
path, never by absolute path, so a run made on another machine can match.

The code is every .py file under the job's import root. It is mounted rather
than built into the image, so the image tag says nothing about it, and hashing
only the job's own function would miss its helpers and module constants. Any
other file a job reads should be passed as a bridges.File, or caching that job
is not safe.

Reading every file on every run would be slow, so like git, a small record in
the runs directory remembers each file's size, modification time and checksum,
and a file is read again only when its size or modification time changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from bridges import config, store
from bridges.core import Job

# Local to this machine: entries are keyed by absolute path.
_RECORD = ".file-hashes.json"

# FAT and exFAT store modification times in 2-second steps, so a file changed
# within the last 2 seconds can change again without its time moving. Such a
# file is hashed but not remembered, so it is read again next time: git's fix
# for what it calls "racily clean" files.
_FRESH_NS = 2_000_000_000


def _read_sha256(path: Path) -> str:
    """Hash a file's contents. file_digest reads it in pieces, so size is no problem."""
    with open(path, "rb") as f:
        digest = hashlib.file_digest(f, "sha256")
    return digest.hexdigest()


def _file_sha256(path: Path, record: dict) -> str:
    """The file's checksum, read again only if its size or modification time changed.

    A file whose contents change while both stay the same keeps its old
    checksum. Short of a tool that deliberately restores modification times,
    which `make` is exposed to as well, the freshness rule above prevents it.
    """
    stat = path.stat()
    known = record.get(str(path))
    if known and known["size"] == stat.st_size and known["mtime_ns"] == stat.st_mtime_ns:
        return known["sha256"]
    sha256 = _read_sha256(path)
    if time.time_ns() - stat.st_mtime_ns >= _FRESH_NS:
        record[str(path)] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": sha256}
    return sha256


def _code_files(root: Path) -> list[Path]:
    """Every .py file under ``root``: the code a job can import from its project.

    Hidden directories (.git, .venv) and virtual environments, which hold a
    pyvenv.cfg whatever they are called, are skipped: installed packages are
    not the project's code, and there can be thousands of them.
    """
    found = []
    for directory, subdirs, names in os.walk(root):
        # Pruned in place, so os.walk never goes into them.
        subdirs[:] = [
            name for name in subdirs
            if not name.startswith(".") and not (Path(directory, name) / "pyvenv.cfg").exists()
        ]
        found += [Path(directory, name) for name in names if name.endswith(".py")]
    return found


def key(job: Job, values: dict, files: dict) -> str:
    """The cache key for running ``job`` on ``values``.

    ``files`` maps each file parameter that was given to its resolved paths,
    as stage() checks them. Defaults are filled in, so leaving an argument out
    and passing its default give the same key.

        key(job, {"fastas": ["a.fa"], "k": 3}, {"fastas": [Path("/data/a.fa")]})
    """
    record_path = config.runs_dir() / _RECORD
    # A missing or half-written record just means files get read again.
    record = store.read_json(record_path) or {}
    before = dict(record)

    arguments = {}
    for p in job.params:
        name = p["name"]
        if name in files:
            described = [{"name": path.name, "sha256": _file_sha256(path, record)}
                         for path in files[name]]
            arguments[name] = described[0] if p["kind"] == "file" else described
        elif values.get(name) is None:
            arguments[name] = p["default"]
        else:
            arguments[name] = values[name]

    root = config.import_root(job.ref)
    code = {path.relative_to(root).as_posix(): _file_sha256(path, record)
            for path in _code_files(root)}

    if record != before:
        record_path.parent.mkdir(parents=True, exist_ok=True)
        store.write_json(record_path, record)

    # sort_keys at every level, so equal arguments give equal text.
    text = json.dumps(
        {"ref": job.ref, "image": job.image.tag, "code": code, "arguments": arguments},
        sort_keys=True,
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
