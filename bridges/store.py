"""Run records on disk: one directory per run, with a run.json record inside.

This is the storage backend. Everything else reaches run state through these
functions and never touches the format.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from bridges import config

RECORD = "run.json"


def read_json(path: Path) -> dict | None:
    """Parse a JSON file in a run directory, or None if it is missing or truncated.

    A run killed mid-write leaves a half-written file, and losing that one file
    is no reason to lose the rest of the run.
    """
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return None


def write_json(path: Path, data: dict) -> None:
    """Replace a JSON file atomically.

    Readers may look at it while it is rewritten, so the new content is written
    beside it and moved into place with os.replace, which is atomic. The
    temporary name is unique, so concurrent writers never share one.
    """
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str))
    os.replace(tmp, path)


def run_dir(run_id: str) -> Path:
    return config.runs_dir() / run_id


def _write(run_id: str, record: dict) -> None:
    write_json(run_dir(run_id) / RECORD, record)


def create(job_ref: str, arguments: dict, cache_key: str | None = None) -> str:
    # Its own id, never the cache key: two runs with the same inputs are still
    # two runs, and must not share a directory or a container name.
    run_id = uuid.uuid4().hex[:12]
    directory = run_dir(run_id)
    (directory / "inputs").mkdir(parents=True, exist_ok=True)
    (directory / "outputs").mkdir(parents=True, exist_ok=True)
    (directory / "log.txt").touch()

    record = {
        "id": run_id,
        "job_ref": job_ref,
        "status": "queued",
        "arguments": arguments,
        "created_at": time.time(),
        "started_at": None,
        "finished_at": None,
        "exit_code": None,
        "error": None,
    }

    if cache_key is not None:
        record["cache_key"] = cache_key

    _write(run_id, record)
    return run_id


def update(run_id: str, **fields) -> None:
    """Merge fields into a run's record. An unknown run_id is a no-op.

    No lock: a run's record is only written by the thread executing that run.
    """
    record = get(run_id)
    if record is None:
        return
    record.update(fields)
    _write(run_id, record)


def get(run_id: str) -> dict | None:
    return read_json(run_dir(run_id) / RECORD)


def recent(limit: int = 50) -> list:
    """Most recent runs first. Directories without a run.json are skipped.

    Reads every record to sort by created_at, which is fine at this scale.
    Directory mtime would be cheaper but changes on every status update.
    """
    runs = config.runs_dir()
    if not runs.exists():
        return []
    records = [get(entry.name) for entry in os.scandir(runs) if entry.is_dir()]
    records = [record for record in records if record is not None]
    records.sort(key=lambda record: record.get("created_at") or 0, reverse=True)
    return records[:limit]


def append_log(run_id: str, line: str) -> None:
    with open(run_dir(run_id) / "log.txt", "a") as f:
        f.write(line.rstrip("\n") + "\n")


# The cache index maps a cache key to the latest run that succeeded with it.
# One small file per key, so two runs succeeding at once never write the same
# file, and a lookup reads one file however many runs there are. The same
# layout works in object storage, for when the mirror is consulted too.


def _cache_entry(key: str) -> Path:
    return config.runs_dir() / ".cache" / f"{key}.json"


def cache_run(key: str, run_id: str) -> None:
    """Point ``key`` at a run that succeeded with it. The latest success wins."""
    path = _cache_entry(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {"run_id": run_id})


def find_cached(key: str) -> str | None:
    """The id of the latest run that succeeded with ``key``, or None.

    Only successes are cached, but a run can be deleted by hand afterwards, so
    one whose record is gone is a miss. That check lives here so no caller can
    forget it.
    """
    entry = read_json(_cache_entry(key))
    if entry is None or not (run_dir(entry["run_id"]) / RECORD).exists():
        return None
    return entry["run_id"]
