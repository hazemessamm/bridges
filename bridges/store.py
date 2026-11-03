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


def run_dir(run_id: str) -> Path:
    return config.runs_dir() / run_id


def _write(run_id: str, record: dict) -> None:
    """Replace a run's record atomically.

    Readers may look at it while a run updates its status, so the new content
    is written beside it and moved into place with os.replace, which is atomic.
    """
    path = run_dir(run_id) / RECORD
    tmp = path.with_name(f"{RECORD}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, indent=2, default=str))
    os.replace(tmp, path)


def create(job_ref: str, arguments: dict) -> str:
    run_id = uuid.uuid4().hex[:12]
    directory = run_dir(run_id)
    (directory / "inputs").mkdir(parents=True, exist_ok=True)
    (directory / "outputs").mkdir(parents=True, exist_ok=True)
    (directory / "log.txt").touch()
    _write(
        run_id,
        {
            "id": run_id,
            "job_ref": job_ref,
            "status": "queued",
            "arguments": arguments,
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "exit_code": None,
            "error": None,
        },
    )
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
