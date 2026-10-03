"""Run a job: build its image if needed, start a container, capture logs.

A run executes in the calling thread. If it needs GPUs it leases them from the
devices listed in BRIDGES_GPUS (e.g. "0,1"), one lock file per device, so the
lease holds across every process on the host rather than the threads of one.
With no GPUs configured, GPU jobs still run, on CPU, which is what makes this
usable on a laptop.
"""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import subprocess
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from bridges import builder, config, logging_config, provenance, store
from bridges.core import Job

logger = logging_config.get(__name__)

# Every process that may lease a GPU must see the same directory. Lock files
# are never deleted: removing one while it is held lets another process lock a
# fresh file at the same path, and then two runs both hold the device.
_LOCK_DIR = Path(os.environ.get("BRIDGES_LOCK_DIR", "/tmp/bridges-gpu-locks"))

# Shared across all jobs so model weights are downloaded once, not per image.
WEIGHTS_VOLUME = "bridges-weights"

# How much of an error to keep in run.json. The tail, since that is where a
# traceback says what actually went wrong.
_MAX_ERROR_CHARS = 4000


def _ensure_weights_volume() -> None:
    subprocess.run(
        ["docker", "volume", "create", WEIGHTS_VOLUME],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _docker_command(job: Job, run_id: str, gpu_ids: list[str]) -> list:
    io_dir = store.run_dir(run_id).resolve()

    # Two separate questions, deliberately answered separately. What to mount is
    # "everything the job needs to see"; what goes on PYTHONPATH is "where the
    # job's own module is imported from". They are the same directory until
    # --mount widens the first, and collapsing them into one value is what used
    # to make --mount unusable.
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

    # bridges has to be importable inside the container too. Mount the package
    # itself rather than its parent: on an installed copy the parent is
    # site-packages, and putting that on the path would expose host-architecture
    # builds of every installed package to an emulated container.
    path_entries = [import_path]
    extra_mount: list = []
    if pkg.parent != imports:
        extra_mount = ["-v", f"{pkg}:/bridges/bridges:ro"]
        path_entries.insert(0, "/bridges")

    cmd = [
        "docker", "run", "--rm",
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
        # --gpus parses its value as CSV, so a device list must be wrapped in
        # literal double quotes or docker splits it at the comma. The quotes
        # are for docker's parser; there is no shell here.
        cmd += ["--gpus", f'"device={",".join(gpu_ids)}"']
    cmd += [job.image.tag, "python", "-m", "bridges.runner", job.ref]
    return cmd


def _run_container(cmd: list, run_id: str, timeout: int, log) -> int:
    """Run a container to completion, relaying its output line by line.

    Killed by name once ``timeout`` seconds pass; returns the exit code.
    """
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )

    def _kill_on_timeout():
        subprocess.run(["docker", "kill", f"bridges-{run_id}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    timer = threading.Timer(timeout, _kill_on_timeout)
    timer.start()
    try:
        for line in proc.stdout:
            log(line.rstrip("\n"))
        return proc.wait()
    finally:
        timer.cancel()


@contextmanager
def _lease_gpus(count: int | None):
    """Hold ``count`` devices from BRIDGES_GPUS for the duration of a run.

    Each device is an flock on its own lock file. The kernel drops a lock when
    its file closes, which includes the process dying, so a crashed run
    cannot leak a GPU. All or nothing: either every requested device is
    locked or none is. Yields the device ids; an empty list means run on CPU,
    which happens only when no GPU is wanted or this host has none configured.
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
                f"Requested {count} GPUs, only {len(collected_gpus)} free right now"
            )
        yield [dev for dev, _ in collected_gpus]

    finally:
        for _, f in collected_gpus:
            f.close()  # closing the file releases its lock


def _execute(job: Job, run_id: str, echo: bool = False) -> None:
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

        _ensure_weights_volume()
        store.update(run_id, status="running")

        with _lease_gpus(job.num_gpus) as leased_gpus:
            if job.num_gpus and not leased_gpus:
                event("no GPUs configured (BRIDGES_GPUS), running on CPU")

            cmd = _docker_command(job, run_id, leased_gpus)
            # shlex.join, not ' '.join: the line has to stay copy-pasteable,
            # and the --gpus value carries quotes a shell would otherwise eat.
            event(f"$ {shlex.join(cmd)}")
            code = _run_container(cmd, run_id, job.timeout, log)

            err_file = store.run_dir(run_id) / "error.txt"
            error = err_file.read_text()[-_MAX_ERROR_CHARS:] if err_file.exists() else None

            logger.info("run=%s finished exit=%s", run_id, code)
            store.update(
                run_id,
                status="succeeded" if code == 0 else "failed",
                exit_code=code,
                error=error,
                finished_at=time.time(),
            )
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


def prepare_run(job: Job, arguments: dict, run_id: str | None = None) -> str:
    """Create (or finalise) a run directory and write its call spec."""
    if run_id is None:
        run_id = store.create(job.ref, arguments)
    else:
        store.update(run_id, arguments=arguments)

    run_dir = store.run_dir(run_id)
    call = {"ref": job.ref, "arguments": arguments, "params": job.params}
    (run_dir / "call.json").write_text(json.dumps(call, indent=2))

    # call.json says what was called; this says what it was called against.
    provenance.write(job, run_dir)
    return run_id


def run_sync(job: Job, arguments: dict, run_id: str | None = None,
             echo: bool = True) -> str:
    """Run a job in the calling thread, and return its run id.

    ``run_id`` finalises a run the caller already created -- both the CLI and
    bridges.api create one first, because file arguments have to be staged
    into its directory before the job can be handed the paths.
    """
    run_id = prepare_run(job, arguments, run_id)
    _execute(job, run_id, echo=echo)
    return run_id
