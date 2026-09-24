"""Run a job: build its image if needed, start a container, capture logs.

A run executes in the calling thread. If it needs a GPU it leases one index
from a pool set by BRIDGES_GPUS (e.g. "0,1"); with no GPUs configured, GPU jobs
still run, on CPU, which is what makes this usable on a laptop.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import traceback

from bridges import builder, config, logging_config, provenance, store
from bridges.core import Job

logger = logging_config.get(__name__)

_GPU_POOL: queue.Queue = queue.Queue()
for _idx in os.environ.get("BRIDGES_GPUS", "").split(","):
    if _idx.strip():
        _GPU_POOL.put(_idx.strip())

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


def _docker_command(job: Job, run_id: str, gpu_index: str | None) -> list:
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
    if gpu_index is not None:
        # No shell here, so the flag must not carry shell quoting.
        cmd += ["--gpus", f"device={gpu_index}"]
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

    gpu_index = None

    try:
        store.update(run_id, status="building", started_at=time.time())
        builder.build(job.image, on_log=log)

        if job.gpu and not _GPU_POOL.empty():
            gpu_index = _GPU_POOL.get()
            event(f"leased GPU {gpu_index}")
        elif job.gpu:
            event("no GPU available in pool, running on CPU")

        _ensure_weights_volume()
        store.update(run_id, status="running")

        cmd = _docker_command(job, run_id, gpu_index)
        event(f"$ {' '.join(cmd)}")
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
    finally:
        if gpu_index is not None:
            _GPU_POOL.put(gpu_index)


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
