"""Run a job: build its image if needed, start a container, capture logs.

A run executes in the calling thread. GPUs are leased from the devices in
BRIDGES_GPUS (e.g. "0,1") with one lock file per device, so a lease holds
across every process on the host. With none configured, GPU jobs run on CPU.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from bridges import builder, config, mirror, provenance, store
from bridges.core import Job

logger = logging.getLogger(__name__)

# Every process that may lease a GPU must see the same directory. Lock files
# are never deleted: removing one while it is held lets another process lock a
# fresh file at the same path, and then two runs both hold the device.
_LOCK_DIR = Path(os.environ.get("BRIDGES_LOCK_DIR", "/tmp/bridges-gpu-locks"))

# Shared across all jobs so model weights are downloaded once, not per image.
# `docker run` creates it on first use.
WEIGHTS_VOLUME = "bridges-weights"

# How much of an error to keep in run.json: the tail, where a traceback says
# what went wrong.
_MAX_ERROR_CHARS = 4000

# Where a plain `pip install` puts packages. Debian and Ubuntu's system Python
# uses dist-packages; everything else uses site-packages.
_SITE_DIRS = ("site-packages", "dist-packages")


def require_docker() -> None:
    """Raise with a clear message if Docker is missing or its daemon is down."""
    if shutil.which("docker") is None:
        raise RuntimeError("docker is not installed: there is no `docker` on PATH")
    if subprocess.run(["docker", "version"], capture_output=True).returncode != 0:
        raise RuntimeError("cannot reach the Docker daemon; is Docker running?")


def _docker_command(job: Job, run_id: str, gpu_ids: list[str]) -> list:
    io_dir = store.run_dir(run_id).resolve()

    # What the job can see and where its module imports from are separate
    # questions; they differ once --mount widens the first.
    app = config.mount_root(job.ref)
    imports = config.import_root(job.ref)
    pkg = config.bridges_pkg()

    if imports == app:
        import_path = "/app"
    else:
        try:
            import_path = f"/app/{imports.relative_to(app)}"
        except ValueError:
            raise RuntimeError(
                f"{job.ref} is imported from {imports}, which is not inside the "
                f"mounted directory {app}. Mount a parent of it, or drop --mount."
            ) from None

    # bridges must import inside the container too. Mount the package, not its
    # parent: for an installed copy that is site-packages, full of host builds.
    path_entries = [import_path]
    extra_mount: list = []
    if pkg.parent != imports:
        extra_mount = ["-v", f"{pkg}:/bridges/bridges:ro"]
        path_entries.insert(0, "/bridges")

    cmd = [
        "docker", "run",
        "--name", f"bridges-{run_id}",
        "-v", f"{app}:/app:ro",
        "-v", f"{io_dir}:/io",
        "-v", f"{WEIGHTS_VOLUME}:/weights",
        # Without this, Python block-buffers stdout when it is a pipe rather
        # than a TTY, so a long job's output arrives only when it exits.
        "-e", "PYTHONUNBUFFERED=1",
        "-e", "BRIDGES_IO=/io",
        "-e", f"PYTHONPATH={':'.join(path_entries)}",
        "-e", "HF_HOME=/weights/huggingface",
        "-e", "TORCH_HOME=/weights/torch",
        "-w", "/app",
    ] + extra_mount
    if gpu_ids:
        # --gpus parses its value as CSV, so a device list needs literal quotes
        # or docker splits it at the comma. There is no shell here.
        cmd += ["--gpus", f'"device={",".join(gpu_ids)}"']
    if job.cpus:
        cmd += [f"--cpus={job.cpus}"]
    if job.memory:
        cmd += [f"--memory={job.memory}"]

    cmd += [job.image.tag, "python", "-m", "bridges.runner", job.ref]
    return cmd


def _why_killed(job: Job, run_id: str, timed_out: bool) -> str:
    """Why a container that exited 137 (128 + SIGKILL) was killed.

    The job itself gets no chance to say, so this asks the timeout timer, then
    Docker. Docker cannot tell a timeout from any other `docker kill`.
    """
    if timed_out:
        return f"timed out after {job.timeout}s"
    inspect = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.OOMKilled}}", f"bridges-{run_id}"],
        capture_output=True, text=True,
    )
    if inspect.stdout.strip() == "true":
        limit = f" (limit {job.memory})" if job.memory else ""
        return f"ran out of memory{limit}"
    # Docker does not always record an out-of-memory kill (seen on CI's Linux
    # runners), so with a memory limit set, that stays the first suspect.
    if job.memory:
        return f"ran out of memory (limit {job.memory}), or was stopped by docker kill"
    return "killed from outside bridges, e.g. by docker kill"


def _run_container(cmd: list, job: Job, run_id: str, log) -> tuple[int, str | None]:
    """Run a container to completion, relaying its output line by line.

    Killed by name once the job's timeout passes, and removed once it exits.
    Returns the exit code, and why the container was killed if it was.
    """
    name = f"bridges-{run_id}"
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )

    timed_out = threading.Event()

    def kill_on_timeout():
        # Set before the kill, so it is recorded before the container can exit.
        timed_out.set()
        subprocess.run(["docker", "kill", name],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    timer = threading.Timer(job.timeout, kill_on_timeout)
    timer.start()
    try:
        for line in proc.stdout:
            log(line.rstrip("\n"))
        code = proc.wait()
        return code, _why_killed(job, run_id, timed_out.is_set()) if code == 137 else None
    finally:
        timer.cancel()
        # `docker run` has no --rm, so the container survives long enough to be
        # inspected. --force, so one still running because something here failed
        # does not outlive its run.
        subprocess.run(["docker", "rm", "--force", name],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@contextmanager
def _lease_gpus(count: int | None):
    """Hold ``count`` devices from BRIDGES_GPUS for the duration of a run.

    Yields the device ids, or an empty list to run on CPU. Each device is an
    flock on its own file, which the kernel releases when the file closes,
    even if the process dies, so a crashed run cannot leak a GPU.
    """
    devices = [d.strip() for d in os.environ.get("BRIDGES_GPUS", "").split(",") if d.strip()]
    if not count or not devices:
        yield []
        return
    if count > len(devices):
        raise RuntimeError(
            f"wanted {count} GPUs, this host has {len(devices)} (BRIDGES_GPUS)"
        )

    _LOCK_DIR.mkdir(parents=True, exist_ok=True)
    collected_gpus = []

    try:
        for dev in devices:
            f = open(_LOCK_DIR / f"gpu-{dev}.lock", "w")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                f.close()
                continue

            collected_gpus.append((dev, f))
            if len(collected_gpus) == count:
                break

        if len(collected_gpus) < count:
            raise RuntimeError(
                f"wanted {count} GPUs, only {len(collected_gpus)} free right now"
            )
        yield [dev for dev, _ in collected_gpus]

    finally:
        for _, f in collected_gpus:
            f.close()  # closing the file releases its lock


def _execute(job: Job, run_id: str, echo: bool, mirror_url: str | None) -> None:
    def log(line: str) -> None:
        """A line the user should see: run log, and stdout under the CLI."""
        store.append_log(run_id, line)
        if echo:
            print(line, flush=True)

    def event(message: str) -> None:
        """A platform event: user-visible and recorded for whoever runs this."""
        log(f"[bridges] {message}")
        logger.info("run=%s %s", run_id, message)

    try:
        store.update(run_id, status="building", started_at=time.time())
        builder.build(job.image, on_log=log)
        store.update(run_id, status="running")

        with _lease_gpus(job.num_gpus) as leased_gpus:
            if job.num_gpus and not leased_gpus:
                event("no GPUs configured (BRIDGES_GPUS), running on CPU")

            cmd = _docker_command(job, run_id, leased_gpus)
            # shlex.join, not ' '.join: the line has to stay copy-pasteable,
            # and the --gpus value carries quotes a shell would otherwise eat.
            event(f"$ {shlex.join(cmd)}")
            code, kill_reason = _run_container(cmd, job, run_id, log)
            if kill_reason:
                event(f"container killed: {kill_reason}")

            # A killed job had no chance to write error.txt, so say why instead.
            err_file = store.run_dir(run_id) / "error.txt"
            error = err_file.read_text()[-_MAX_ERROR_CHARS:] if err_file.exists() else kill_reason

            logger.info("run=%s finished exit=%s", run_id, code)
            store.update(
                run_id,
                status="succeeded" if code == 0 else "failed",
                exit_code=code,
                error=error,
                finished_at=time.time(),
            )
            # Only successes go in the index, so it never points at a failure.
            cache_key = store.get(run_id).get("cache_key", None)
            if code == 0 and cache_key:
                store.cache_run(cache_key, run_id)
    except Exception as exc:  # build failure, docker missing, ...
        # logger.exception keeps the traceback, which str(exc) throws away.
        logger.exception("run=%s failed: %s", run_id, exc)
        log(f"[bridges] {exc}")
        store.update(
            run_id,
            status="failed",
            error=traceback.format_exc()[-_MAX_ERROR_CHARS:],
            finished_at=time.time(),
        )

    # After the GPU lease, so an upload does not hold a device, and after the
    # except, so failed runs are mirrored too.
    base = mirror_url or config.mirror_url()
    if base:
        mirror.push(run_id, base, on_log=event)


def run_sync(job: Job, arguments: dict, run_id: str, echo: bool = True,
             mirror_url: str | None = None) -> None:
    """Run a job in the calling thread, in a run api.stage() already created.

    ``mirror_url`` overrides config.mirror_url() for this run. Not named
    ``mirror``, which would hide the module of that name.
    """
    store.update(run_id, arguments=arguments)
    run_dir = store.run_dir(run_id)
    call = {"ref": job.ref, "arguments": arguments, "params": job.params}
    (run_dir / "call.json").write_text(json.dumps(call, indent=2))
    provenance.write(job, run_dir)

    _execute(job, run_id, echo, mirror_url)
