"""Call a job from Python instead of from the command line.

    from mypkg.analysis import summarise

    result = summarise.remote(fasta="in.fa", min_length=30)

``fn.remote(...)`` returns the job's return value and raises on failure.
``bridges.call(fn, {...})`` returns a :class:`Run` instead, for when the caller
also wants the run id, the log, or the files the job wrote.

Why ``fn.remote(...)`` and not ``fn(...)``: inside the container, runner.py
executes the job by calling ``fn(**kwargs)``. If calling dispatched to Docker,
a container would launch a container, forever. Keeping ``fn()`` local also
means the body can be unit-tested without Docker at all.
"""

from __future__ import annotations

import importlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bridges import executor, provenance, store
from bridges.core import Job


@dataclass
class Run:
    """A finished run: what it returned, and where everything else landed.

    Everything here is read from the run's own directory, so a Run reconstructed
    by :func:`get_run` is indistinguishable from one :func:`call` just produced.
    """

    run_id: str
    job_ref: str
    status: str
    result: Any
    error: str | None
    directory: Path
    arguments: dict | None = None
    exit_code: int | None = None
    created_at: float | None = None
    started_at: float | None = None
    finished_at: float | None = None

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"

    @property
    def duration(self) -> float | None:
        """Wall-clock seconds, or None while a run has not finished."""
        if self.started_at is None or self.finished_at is None:
            return None
        return self.finished_at - self.started_at

    @property
    def provenance(self) -> dict | None:
        """What this run ran in: image, Dockerfile, commit, platform.

        None for runs made before provenance was recorded.
        """
        return provenance.read(self.directory)

    @property
    def log(self) -> str:
        """Everything the container printed, plus the platform's own events."""
        path = self.directory / "log.txt"
        return path.read_text() if path.exists() else ""

    @property
    def outputs(self) -> list:
        """Files the job wrote to output_dir(), as paths on the host."""
        base = self.directory / "outputs"
        if not base.exists():
            return []
        files = (p for p in base.rglob("*") if p.is_file())
        return sorted(files, key=lambda p: p.relative_to(base).as_posix())

    def output(self, name: str) -> Path | None:
        """One output file by name, or None. Safe against a traversing name."""
        base = (self.directory / "outputs").resolve()
        target = (base / name).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return None
        return target


class JobFailed(RuntimeError):
    """Raised by fn.remote() when a run does not succeed."""

    def __init__(self, run: Run):
        self.run = run
        self.run_id = run.run_id
        # An error that is present but blank -- a container that wrote nothing
        # but whitespace -- has no last line. Reaching for one anyway would
        # raise while reporting a failure, hiding the failure being reported.
        lines = (run.error or "").strip().splitlines()
        detail = f": {lines[-1]}" if lines else ""
        super().__init__(f"{run.job_ref} failed (run {run.run_id}){detail}")


class ArgumentError(ValueError):
    """A problem with one argument, carrying which parameter it was about.

    A front end names parameters in its own terms -- ``min_length`` in Python,
    ``--min-length`` on the command line -- so the message is kept as a
    template rather than a finished string. Subclasses ValueError, so callers
    that catch that keep working.
    """

    def __init__(self, param: str, template: str):
        self.param = param
        self.template = template
        super().__init__(self.render(param))

    def render(self, name: str) -> str:
        """The message with the parameter written the way a front end names it."""
        return self.template.format(name=name)


def load(ref: str) -> Job:
    """Resolve a ``module:function`` reference to its job."""
    if ":" not in ref:
        raise ValueError(
            f"a job is named module:function, e.g. mypkg.analysis:summarise "
            f"(got {ref!r})"
        )

    module_name, fn_name = ref.split(":", 1)
    module = importlib.import_module(module_name)

    target = module
    for part in fn_name.split("."):
        target = getattr(target, part, None)
        if target is None:
            raise AttributeError(f"{module_name} has no attribute {fn_name}")

    return _job_of(target)


def _job_of(target) -> Job:
    if isinstance(target, Job):
        return target
    if isinstance(target, str):
        return load(target)
    job = getattr(target, "job", None)
    if isinstance(job, Job):
        return job
    name = getattr(target, "__name__", target)
    raise TypeError(f"{name} is not decorated with @bridges.function")


def _resolve_files(name: str, kind: str, value) -> list:
    """Check a file argument's paths exist, before any run directory is made."""
    items = [value] if isinstance(value, (str, Path)) else list(value)
    paths = []
    for item in items:
        path = Path(item).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"no such file: {path}")
        paths.append(path)

    if kind == "file" and len(paths) != 1:
        raise ArgumentError(name, "{name} takes one file, got " + str(len(paths)))
    return paths


def stage(job: Job, values: dict) -> tuple:
    """Validate arguments, create a run, and copy file arguments into it.

    ``values`` maps parameter names to Python values; a file parameter takes a
    path or an iterable of paths. Returns ``(run_id, arguments)``, where
    arguments is the JSON-safe form that crosses into the container -- file
    parameters rewritten as paths relative to the run directory, which is what
    runner.py expects on the other side.

    Everything that can be checked without a run directory is checked first.
    Creating the run before validating would leave an orphaned "queued"
    directory behind every time an argument is wrong.
    """
    known = {p["name"] for p in job.params}
    unknown = set(values) - known
    if unknown:
        raise TypeError(
            f"{job.ref} got unexpected argument(s): {', '.join(sorted(unknown))}"
        )

    sources = {}
    for p in job.params:
        name, kind = p["name"], p["kind"]
        value = values.get(name)
        if value is None:
            if p["required"]:
                raise ArgumentError(name, "missing required argument: {name}")
            continue
        if kind in ("file", "files"):
            sources[name] = _resolve_files(name, kind, value)

    run_id = store.create(job.ref, {})
    run_root = store.run_dir(run_id)

    arguments = {}
    for p in job.params:
        name, kind = p["name"], p["kind"]
        value = values.get(name)

        if value is None:
            arguments[name] = p["default"]
        elif kind in ("file", "files"):
            dest = run_root / "inputs" / name
            dest.mkdir(parents=True, exist_ok=True)
            staged = []
            for src in sources[name]:
                target = dest / src.name
                shutil.copy2(src, target)
                staged.append(str(target.relative_to(run_root)))
            arguments[name] = staged[0] if kind == "file" else staged
        else:
            arguments[name] = value

    return run_id, arguments


def _run_from(run_id: str, record: dict) -> Run:
    """Assemble a Run from a stored record plus whatever is in its directory."""
    directory = store.run_dir(run_id)

    return Run(
        run_id=run_id,
        job_ref=record.get("job_ref", ""),
        status=record.get("status", "unknown"),
        result=store.read_json(directory / "result.json"),
        error=record.get("error"),
        directory=directory,
        arguments=record.get("arguments"),
        exit_code=record.get("exit_code"),
        created_at=record.get("created_at"),
        started_at=record.get("started_at"),
        finished_at=record.get("finished_at"),
    )


def get_run(run_id: str) -> Run | None:
    """Look up a finished run by id. None if there is no such run.

    Named for dict.get, and behaves like it. Run state lives on disk rather
    than in the process that produced it, so this works across restarts and
    from a different process entirely.
    """
    record = store.get(run_id)
    return None if record is None else _run_from(run_id, record)


def recent_runs(limit: int = 50) -> list:
    """The most recent runs, newest first, as Runs rather than raw records."""
    return [_run_from(record["id"], record) for record in store.recent(limit)]


def call(fn, arguments: dict | None = None, *, echo: bool = False,
         check: bool = False) -> Run:
    """Run a job in its container and return the finished :class:`Run`.

    ``fn`` is a decorated function, a Job, or a ``module:function`` string.
    ``echo`` streams container output to stdout as it arrives, which is worth
    turning on for anything long. ``check`` raises :class:`JobFailed` instead of
    returning a failed Run -- the same split as subprocess.run's own ``check``.
    """
    job = _job_of(fn)
    run_id, staged = stage(job, arguments or {})
    executor.run_sync(job, staged, run_id=run_id, echo=echo)

    # Read the finished run back the same way anyone else would, so a Run from
    # here and a Run from get_run() cannot drift apart.
    record = store.get(run_id) or {"job_ref": job.ref}
    run = _run_from(run_id, record)

    if check and not run.ok:
        raise JobFailed(run)
    return run
