# Python API

The command line is one front end; the other is an ordinary function call.

## `fn.remote()`

```python
from examples.kmer_profile import kmer_profile

result = kmer_profile.remote(fastas=["a.fa", "b.fa"], k=4)
```

`.remote(...)` builds the image if needed, runs the container, and returns
whatever the job returned. A failed run raises `bridges.JobFailed`, which
carries the run id and the error, rather than returning something falsy.

## `bridges.call()` and `Run`

When the caller also wants the run id, the log, or the files the job wrote:

```python
import bridges

run = bridges.call(kmer_profile, {"fastas": ["a.fa"]}, echo=True)
run.result      # the same value .remote() would have returned
run.run_id      # '12acbd122e57'
run.ok          # True
run.outputs     # [PosixPath('runs/12acbd122e57/outputs/cosine_matrix.tsv')]
run.log         # everything the container printed
```

`call` returns a failed `Run` rather than raising, unless given `check=True` --
the same split as `subprocess.run`. `echo=True` streams container output as it
arrives, which is worth turning on for anything long-running.

## Looking runs up later

Run state lives on disk, not in the process that produced it, so a run can be
looked up later -- after a restart, or from somewhere else entirely:

```python
bridges.get_run("12acbd122e57")   # a Run, or None
bridges.recent_runs(20)           # newest first
bridges.configure(runs="/var/lib/myapp/runs")   # where they live
```

A `Run` also carries `arguments`, `exit_code`, `duration` and its timestamps,
and `run.output(name)` resolves one output file without escaping the run's own
directory.

## Running the body locally

**`fn(...)` still runs locally**, in your own process, with no container. That
is deliberate: inside the container, the runner executes a job by calling
`fn(**kwargs)`, so if calling dispatched to Docker a container would launch a
container. It also means you can test a job's body directly. Set `BRIDGES_IO`
to a writable directory first if the body calls `output_dir()`.

## Composing jobs

`examples/pipeline.py` is a worked example: it stats each input file, drops the
ones with nothing usable, and compares only what is left -- three container
runs with ordinary Python deciding between them.

```bash
python -m examples.pipeline a.fa b.fa c.fa
```

Compose jobs from a script like that, **not from inside a job**. A decorated
function runs in a container with no docker socket, and `bridges.api` reaches
for paths that exist only on the host.

## Environment variables

| Variable | Meaning |
| --- | --- |
| `BRIDGES_RUNS` | Where run directories are written. Default `./runs`. Also `--runs`. |
| `BRIDGES_MOUNT` | Widen the mounted directory. Also `--mount`. See [How it works](how-it-works.md#when-the-project-is-wider-than-the-import-root). |
| `BRIDGES_MIRROR` | fsspec URL each finished run is copied to. Also `--mirror`. See [Mirroring](mirroring.md). |
| `BRIDGES_GPUS` | GPU indices to lease, e.g. `0,1`. Unset = CPU only, even for jobs that ask for GPUs. See [Resources](resources.md#gpus). |
| `BRIDGES_LOCK_DIR` | Where GPU lease lock files live. Default `/tmp/bridges-gpu-locks`. Must be shared by every process that runs jobs on the host. |
| `BRIDGES_LOG_LEVEL` | `DEBUG`/`INFO`/… Default `WARNING`. |
