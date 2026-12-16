"""Call a job from Python instead of from the command line.

    from mypkg.analysis import summarise

    result = summarise.remote(fasta="in.fa", min_length=30)

``fn.remote(...)`` returns the job's return value and raises on failure.
``bridges.call(fn, {...})`` returns a :class:`Run` instead, for when the caller
also wants the run id, the log, or the files the job wrote. ``fn(...)`` still
runs the body locally, so it can be tested without Docker, provided the
packages it imports are installed here too.
"""

from __future__ import annotations

import importlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bridges import caching, executor, provenance, store
from bridges.core import Job


@dataclass
class Run:
    """A finished run: what it returned, and where everything else landed.

    Read entirely from the run's directory, so get_run() works from any process.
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
    # Where a copy of this run was sent, and why it did not arrive if it did
    # not. A failed copy leaves status alone: the run itself still happened.
    mirror: str | None = None
    mirror_error: str | None = None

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
        return sorted(p for p in (self.directory / "outputs").rglob("*") if p.is_file())

    def output(self, name: str) -> Path | None:
        """One output file by name, or None. Safe against a traversing name."""
        base = (self.directory / "outputs").resolve()
        target = (base / name).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return None
        return target


class JobFailed(RuntimeError):
    """Raised by fn.remote(), and by call(check=True), when a run does not succeed.

    Carries the failed :class:`Run`, so its error and log are still at hand:

        try:
            summarise.remote(fasta="in.fa")
        except bridges.JobFailed as exc:
            print(exc.run_id, exc.run.error)
            print(exc.run.log)
    """

    def __init__(self, run: Run):
        self.run = run
        self.run_id = run.run_id
        # The error may be blank, so there may be no last line to show.
        lines = (run.error or "").strip().splitlines()
        detail = f": {lines[-1]}" if lines else ""
        super().__init__(f"{run.job_ref} failed (run {run.run_id}){detail}")


class ArgumentError(ValueError):
    """A problem with one argument, carrying which parameter it was about.

    The message is a template, because each front end names parameters its own
    way: ``min_length`` in Python, ``--min-length`` on the command line.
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


def stage(job: Job, values: dict, cache: bool = False) -> tuple[str, dict | None, bool]:
    """Validate arguments, then return a cached run or create a new one.

    ``values`` maps parameter names to Python values; a file parameter takes a
    path or a list of paths. Returns ``(run_id, arguments, from_cache)``:

        hit:   (the cached run's id, None, True)    nothing is created
        miss:  (a new run's id, arguments, False)   file paths rewritten
               relative to the run directory, as runner.py expects

    A hit needs no Docker, since its result is already on disk. Otherwise
    Docker is checked before the run is created, so neither a bad argument nor
    a stopped Docker leaves an orphaned run directory.
    """
    # Checked first: the cache key and the executor both import job.ref, and
    # "__main__" there is not the user's module. See core._module_name.
    if job.ref.startswith("__main__:"):
        raise RuntimeError(
            f"cannot run {job.ref} in a container: it is defined in a REPL, "
            f"notebook or `python -c`, so there is no file for the container "
            f"to import it from. Move it into a .py file."
        )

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


    if cache:
        cache_key = caching.key(job, values, sources)
        cached_run_id = store.find_cached(cache_key)
        if cached_run_id is not None:
            return cached_run_id, None, True

    executor.require_docker()
    run_id = store.create(job.ref, {}, cache_key=cache_key if cache else None)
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

    return run_id, arguments, False


def _run_from(record: dict) -> Run:
    """Assemble a Run from a stored record plus whatever is in its directory."""
    directory = store.run_dir(record["id"])

    return Run(
        run_id=record["id"],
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
        mirror=record.get("mirror"),
        mirror_error=record.get("mirror_error"),
    )


def get_run(run_id: str) -> Run | None:
    """Look up a run by id, or None, like dict.get. Works from any process."""
    record = store.get(run_id)
    return None if record is None else _run_from(record)


def recent_runs(limit: int = 50) -> list:
    """The most recent runs, newest first."""
    return [_run_from(record) for record in store.recent(limit)]


def call(fn, arguments: dict | None = None, *, echo: bool = False,
         check: bool = False, mirror: str | None = None, cache: bool = False) -> Run:
    """Run a job in its container and return the finished :class:`Run`.

        run = bridges.call(summarise, {"fasta": "in.fa"}, echo=True)
        run.ok, run.result, run.outputs

    The job's arguments go in one dict, not as keyword arguments, so a job
    parameter named ``echo`` or ``check`` cannot collide with call's own.
    ``fn`` is a decorated function, a Job, or a ``module:function`` string.
    ``echo`` streams container output to stdout as it arrives, which is worth
    turning on for anything long. ``check`` raises :class:`JobFailed` instead of
    returning a failed Run, as ``check`` does in subprocess.run.
    ``mirror`` copies the finished run to an fsspec URL, in place of the one
    set by configure() or BRIDGES_MIRROR. ``cache`` (experimental) returns an
    earlier successful run with the same inputs instead of starting a container.
    """
    job = _job_of(fn)
    run_id, staged, from_cache = stage(job, arguments or {}, cache=cache)
    if not from_cache:
        executor.run_sync(job, staged, run_id=run_id, echo=echo, mirror_url=mirror)
    run = get_run(run_id)
    if check and not run.ok:
        raise JobFailed(run)
    return run
