"""Run records on disk. One directory per run, one run.json inside it.

This is the storage backend. Everything else reaches run state through a Store
and never touches the format, so swapping this out -- for SQLite, Postgres, or
object storage -- changes nothing else.

The runs directory is constructor state rather than a module global, so a test
can build ``Store(tmp_path)`` with no environment variables and no patching, and
a second store can exist alongside the default. The module-level functions at
the bottom are a thin facade over one default instance, so call sites stay
``store.create(...)``.

Four of these methods (run_dir, append_log, read_log, artifacts) are plain
filesystem access and are independent of the record format.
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
    """Parse a JSON file in a run directory, or None.

    None covers both "not there" and "there but truncated" -- a run killed
    mid-write leaves a half-file, and losing one of its records is not a reason
    to lose the rest of the run with it.
    """
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return None


class Store:
    """Run records kept under one directory."""

    def __init__(self, runs_dir: Path | str):
        self.runs_dir = Path(runs_dir)

    def __repr__(self) -> str:
        return f"Store({str(self.runs_dir)!r})"

    # -- layout ------------------------------------------------------------

    def init(self) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def run_dir(self, run_id: str) -> Path:
        return self.runs_dir / run_id

    def _record(self, run_id: str) -> Path:
        return self.run_dir(run_id) / RECORD

    def _write(self, run_id: str, record: dict) -> None:
        """Replace a record atomically.

        A run's status is rewritten several times while something may be
        reading it, so the new content is staged beside the target and moved
        into place -- os.replace is atomic on POSIX, and a reader sees either
        the whole old record or the whole new one, never a truncated file.
        """
        path = self._record(run_id)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(record, indent=2, default=str))
        os.replace(tmp, path)

    # -- records -----------------------------------------------------------

    def create(self, job_ref: str, arguments: dict) -> str:
        run_id = uuid.uuid4().hex[:12]
        d = self.run_dir(run_id)
        (d / "inputs").mkdir(parents=True, exist_ok=True)
        (d / "outputs").mkdir(parents=True, exist_ok=True)
        (d / "log.txt").touch()
        self._write(
            run_id,
            {
                "id": run_id,
                "job_ref": job_ref,
                "status": "queued",
                # A real object. The SQLite backend stored this as a JSON
                # string inside a TEXT column, so readers decoded it twice.
                "arguments": arguments,
                "created_at": time.time(),
                "started_at": None,
                "finished_at": None,
                "exit_code": None,
                "error": None,
            },
        )
        return run_id

    def update(self, run_id: str, **fields) -> None:
        """Merge fields into a run's record.

        Read-modify-write without a lock, which is safe because a run's record
        is only ever written by the one thread executing that run. An unknown
        run_id is a no-op, matching an UPDATE against a missing row.
        """
        if not fields:
            return
        record = self.get(run_id)
        if record is None:
            return
        record.update(fields)
        self._write(run_id, record)

    def get(self, run_id: str) -> dict | None:
        return read_json(self._record(run_id))

    def recent(self, limit: int = 50) -> list:
        """Most recent runs first.

        Reads every record to sort by created_at, which is fine at the scale
        this works at and keeps the ordering a SELECT ... ORDER BY created_at
        gave. Directory mtime would be cheaper but changes on every status
        update, so it would not order by creation. Prefilter on it if the count
        ever grows enough to matter.

        Directories with no run.json predate this backend and are skipped
        rather than treated as corrupt.
        """
        if not self.runs_dir.exists():
            return []
        records = []
        for entry in os.scandir(self.runs_dir):
            if not entry.is_dir():
                continue
            record = self.get(entry.name)
            if record is not None:
                records.append(record)
        records.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        return records[:limit]

    # -- logs and artifacts ------------------------------------------------

    def append_log(self, run_id: str, line: str) -> None:
        with open(self.run_dir(run_id) / "log.txt", "a") as f:
            f.write(line.rstrip("\n") + "\n")

    def read_log(self, run_id: str) -> str:
        p = self.run_dir(run_id) / "log.txt"
        return p.read_text() if p.exists() else ""

    def artifacts(self, run_id: str) -> list:
        out = self.run_dir(run_id) / "outputs"
        if not out.exists():
            return []
        files = [
            {"name": str(p.relative_to(out)), "size": p.stat().st_size}
            for p in out.rglob("*")
            if p.is_file()
        ]
        return sorted(files, key=lambda a: a["name"])


# --------------------------------------------------------------------------
# Default instance
#
# Built on first use, not at import, so config.configure() has already run by
# the time the runs directory is resolved. use() replaces it outright.
# --------------------------------------------------------------------------

_default: Store | None = None


def use(store: Store) -> None:
    global _default
    _default = store


def default() -> Store:
    global _default
    if _default is None:
        _default = Store(config.runs_dir())
    return _default


def init() -> None:
    default().init()


def run_dir(run_id: str) -> Path:
    return default().run_dir(run_id)


def create(job_ref: str, arguments: dict) -> str:
    return default().create(job_ref, arguments)


def update(run_id: str, **fields) -> None:
    default().update(run_id, **fields)


def get(run_id: str) -> dict | None:
    return default().get(run_id)


def recent(limit: int = 50) -> list:
    return default().recent(limit)


def append_log(run_id: str, line: str) -> None:
    default().append_log(run_id, line)


def read_log(run_id: str) -> str:
    return default().read_log(run_id)


def artifacts(run_id: str) -> list:
    return default().artifacts(run_id)
