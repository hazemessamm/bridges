# Bridges

Run a Python function inside a container, without moving the function into an
image.

```python
# anywhere in your project
import bridges

image = bridges.Image(base="python:3.10-slim").pip_install("biopython")

@bridges.function(image=image, timeout=600)
def summarise(fasta: bridges.File, min_length: int = 30):
    """Heavy imports go INSIDE the body -- see 'One rule' below."""
    from Bio import SeqIO
    ...
    return {"count": n}
```

```bash
bridges run mypkg.analysis:summarise --fasta in.fa --min-length 20
```

No `jobs/` directory, no config file, no server, no catalog. Install the
library, decorate a function where it already lives, and name it by its import
path.

## The one idea

**The function is never copied into the image.** Your project is bind-mounted
into the container and the function is looked up by name, exactly the way
`import` finds anything.

```
  HOST                                  CONTAINER

  your project ────── -v …:/app:ro ───→ /app      (read-only)
  runs/<id>/   ────── -v …:/io ───────→ /io       (read-write)
  bridges/     ────── -v …:ro ────────→ /bridges  (only if installed elsewhere)

                                        python -m bridges.runner mypkg.mod:fn
```

The image therefore holds dependencies only, never code. Editing your function
takes effect on the very next run with no rebuild. The only thing that crosses
as data is a JSON file of arguments; nothing is pickled.

Which directory gets mounted is **derived from the function itself** — Bridges
imports the module and climbs out of the package it lives in, landing on the
same directory Python resolved the import against. A `src/` layout, a flat
repo, or a package nested four deep all work without being told anything.

So sibling imports and relative data paths just work, with nothing declared:

```python
from shared.mathy import weighted_mean        # sibling package
from services.helpers import parse_table      # sibling module
Path("data/table.csv").read_text()            # relative to the project root
```

**Third-party dependencies are the exception.** Your virtualenv is never
mounted — under emulation those are the wrong architecture — so `numpy` belongs
in `Image(...).pip_install("numpy")` while your own modules arrive by mount.

### When the project is wider than the import root

The mount stops at the directory your job imports from. If data lives above it:

```
proj/
├── datasets/table.csv     ← above the import root
└── src/pkg/worker.py      ← the job
```

Running from `src/` mounts only `src/`, and the job cannot see `datasets/`.
Two ways out. Run from the wider directory and name the module from there,
which needs no flags and no `__init__.py` thanks to namespace packages:

```bash
cd proj && bridges run src.pkg.worker:total
```

Or mount the wider directory explicitly:

```bash
cd proj/src && bridges --mount .. run pkg.worker:total
```

`--mount` changes only what is *visible*. The import root is a fact about the
module, so it stays where it is and goes on `PYTHONPATH` as a path inside the
mount — here `/app` is `proj/` and `PYTHONPATH` is `/app/src`.

## Install

```bash
pip install pybridges              # imported and run as `bridges`
pip install 'pybridges[s3]'        # plus mirroring; also [gcs], [azure], [hf]
```

Requires Python 3.11+ and a working `docker`. Dependencies: none. Everything
Bridges imports is standard library, so it cannot conflict with your project's
pins, and your image needs no Bridges install either -- but its base must ship
Python 3.10 or newer, since Bridges runs inside it from the mount.

## Commands

```bash
bridges run        mypkg.mod:fn --arg value  # build if needed, run, stream output
bridges show       mypkg.mod:fn             # image, resources, inputs
bridges build      mypkg.mod:fn             # warm the image, don't run
bridges dockerfile mypkg.mod:fn             # the Dockerfile the spec generates
bridges runs                                # recent runs
bridges logs       <run_id>                 # replay one
bridges provenance <run_id>                 # what that run ran in
bridges mirror     <run_id> --to URL        # copy a run elsewhere, or retry
```

Flags are generated from the signature, so `min_length` becomes `--min-length`.
File parameters take a local path (comma-separated for `bridges.Files`) and are
copied into the run directory. `run` exits non-zero if the job failed, so it
drops into scripts and CI.

## Calling it from a script

The command line is one front end; the other is an ordinary function call.

```python
from examples.kmer_profile import kmer_profile

result = kmer_profile.remote(fastas=["a.fa", "b.fa"], k=4)
```

`.remote(...)` builds the image if needed, runs the container, and returns
whatever the job returned. A failed run raises `bridges.JobFailed`, which
carries the run id and the error, rather than returning something falsy.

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

**`fn(...)` still runs locally**, in your own process, with no container. That
is deliberate: inside the container, the runner executes a job by calling
`fn(**kwargs)`, so if calling dispatched to Docker a container would launch a
container. It also means you can test a job's body directly. Set `BRIDGES_IO`
to a writable directory first if the body calls `output_dir()`.

`examples/pipeline.py` is a worked example: it stats each input file, drops the
ones with nothing usable, and compares only what is left -- three container
runs with ordinary Python deciding between them.

```bash
python -m examples.pipeline a.fa b.fa c.fa
```

Compose jobs from a script like that, **not from inside a job**. A decorated
function runs in a container with no docker socket, and `bridges.api` reaches
for paths that exist only on the host.

| Variable | Meaning |
| --- | --- |
| `BRIDGES_RUNS` | Where run directories are written. Default `./runs`. Also `--runs`. |
| `BRIDGES_MOUNT` | Widen the mounted directory. Also `--mount`. See below. |
| `BRIDGES_MIRROR` | fsspec URL each finished run is copied to. Also `--mirror`. See below. |
| `BRIDGES_GPUS` | GPU indices to lease, e.g. `0,1`. Unset = CPU only. |
| `BRIDGES_LOCK_DIR` | Where GPU lease lock files live. Default `/tmp/bridges-gpu-locks`. Must be shared by every process that runs jobs on the host. |
| `BRIDGES_LOG_LEVEL` | `DEBUG`/`INFO`/… Default `WARNING`. |

## Copying runs somewhere else

Runs are written to a local directory, because that is what the container
writes into. To keep a copy elsewhere -- S3, GCS, Azure, a Hugging Face repo, a
network drive -- give Bridges an [fsspec](https://filesystem-spec.readthedocs.io)
URL, and each run is copied there once its container exits:

```bash
pip install 'pybridges[s3]'                       # or [gcs], [azure], [hf]
bridges --mirror s3://my-bucket/runs run mypkg.train:main --epochs 3
bridges mirror <run_id> --to s3://my-bucket/runs  # copy, or retry, one run
```

```python
bridges.configure(mirror="s3://my-bucket/runs")                 # every run here
train.options(mirror="hf://datasets/me/exp").remote(epochs=3)    # one call
run = bridges.call(train, {"epochs": 3}, mirror="gs://lab/runs") # one call
run.mirror        # 'gs://lab/runs/3f9a1c2e7b10'
run.mirror_error  # None, or why the copy failed
```

To send different groups of runs to different places, use a block. It applies
to every run started inside it and restores the previous setting on exit:

```python
with bridges.defaults(mirror="hf://datasets/me/ablation-a/runs"):
    train.remote(lr=1e-3)
    evaluate.remote()

with bridges.defaults(mirror="hf://datasets/me/ablation-b/runs"):
    train.remote(lr=1e-4)
    evaluate.remote()
```

`examples/hf_mirror.py` is a runnable version of this, against a Hugging Face
dataset repo.

The narrowest setting wins: a per-call `mirror`, then a `defaults()` block,
then `configure()` or `--mirror`, then `BRIDGES_MIRROR`. Per-call settings go
through `fn.options(...)` rather than `fn.remote(...)` because every keyword
`remote()` takes belongs to the job.

- The whole run directory is copied, in the same layout: `<url>/<run_id>/`.
  `run.json` goes last, so a copy that has one is complete.
- The copy is made on the host, with the host's own credentials (`~/.aws`,
  gcloud's application default credentials, `HF_TOKEN`). Nothing is installed
  in the image and no credentials enter the container. Backend options such as
  a custom endpoint come from fsspec's own environment variables, e.g.
  `FSSPEC_S3_ENDPOINT_URL`.
- A failed copy does not fail the run. It is logged and recorded as
  `mirror_error`, and `bridges mirror <run_id>` retries it.
- Failed runs are copied too: their log and error are what you want when you
  are not on the machine they ran on.

## Writing a function

The signature becomes the command line:

| Annotation | Flag |
| --- | --- |
| `bridges.File` | a path; the function gets a `Path` |
| `bridges.Files` | comma-separated paths; the function gets `list[Path]` |
| `str` / `int` / `float` | value |
| `bool` | `--flag true` |
| `Literal["a", "b"]` | one of the choices |
| anything else | JSON |

**One rule:** heavy imports go inside the function body. Bridges imports your
module on the host to read its signature, and the host has none of those
packages installed. Imports inside the body only run in the container.

Files written to `bridges.output_dir()` land in `runs/<id>/outputs/` on the
host as the job writes them. `/app` is read-only, so scratch work goes to
`tempfile.mkdtemp()`. Return values must be JSON-serialisable.

### Resources

```python
@bridges.function(image=image, num_gpus=1, cpus=4, memory="16g", timeout=3600)
```

`cpus` and `memory` take what `docker run --cpus` and `--memory` take, and
leaving one out means no limit. Limits apply when the container starts, so
changing one does not rebuild the image. Each run records the limits it had, in
`bridges provenance`.

A job that is killed gets no chance to report anything, so Bridges says why
instead. The run fails with exit code 137 and an error of `ran out of memory
(limit 16g)`, `timed out after 3600s`, or `killed from outside bridges, e.g. by
docker kill`, which is also what `JobFailed` shows. Docker does not always
confirm an out-of-memory kill, so with a memory limit set, an unconfirmed kill
reads `ran out of memory (limit 16g), or was stopped by docker kill`.

Each container is removed once its run is recorded. If Bridges itself is
killed mid-run, the container is left behind;
`docker rm $(docker ps -aq --filter name=bridges-)` clears them.

## Images are content-addressed

An `Image` is a frozen spec whose Dockerfile is a pure function of its fields,
and whose tag is a hash of that Dockerfile:

```python
Image(base="python:3.10-slim").pip_install("torch").tag
# bridges/img:<sha256[:12]>
```

Identical specs produce an identical tag, so building reduces to "does this tag
exist?" There is no cache to invalidate. The flip side: editing a spec mints a
new tag rather than replacing the old one, so `docker image prune` is your
housekeeping.

The generated Dockerfile has no `COPY` and no build context — the code arrives
by mount. It is a dependency bundle, nothing else.

### Every run records what it ran in

The flip side of generating a Dockerfile in memory is that it exists nowhere
afterwards, so a tag alone cannot be rebuilt once its spec has changed. Each run
therefore writes a `provenance.json` beside its inputs and outputs:

```
$ bridges provenance 75f70be30798
run 75f70be30798  pkg.job:probe
  bridges    0.1.0
  image      bridges/img:0be821abb4d0
  base       python:3.10-slim
  platform   linux/amd64
  code       /Users/hazem/projects/thing
  commit     9eea7a3268de (main, dirty)
               ~ pkg/helper.py
               ~ pkg/job.py
  gpus       1
  timeout    120s

  Dockerfile:
    # check=skip=FromPlatformFlagConstDisallowed
    FROM --platform=linux/amd64 python:3.10-slim
```

`call.json` says what was *called*; this says what it was called *against*. The
dirty paths are listed rather than just flagged, so "the commit does not
describe this run" can be checked instead of merely feared. Bridges filters its
own `runs/` directory out of that check, since it writes there itself.

`run.provenance` gives the same record from Python, and `--json` gives it raw.

### Running x86 images on an ARM host

```python
bridges.Image(base="python:3.10-slim", platform="linux/amd64").pip_install("torch_xla")
```

`platform` goes into the `FROM` line, so it is part of the hash: the same spec
built for two architectures gets two tags, neither shadowing the other. The pin
is deliberately *not* passed to `docker run` as well — an explicit `--platform`
there makes docker re-resolve the tag and try to pull it, which fails for a
locally built image. The image is single-arch, so the runtime emulates it
regardless; the cost is a cosmetic "does not match the detected host platform"
warning in the log.

Emulated containers are much slower than native ones. This is for running code
that could not otherwise run on the machine, not for measuring how fast it is.

## Deliberate limits

- **One machine, one run at a time.** `run` executes in the calling process.
  Concurrency is the caller's to arrange -- a thread pool works, and a web
  server already has one.
- **No users, no auth, no sandbox.** Jobs run as root in containers with your
  project mounted. Fine for your own code; not for untrusted code.
- **No cancel.** Short of `docker kill` by hand.
- **No resource limits.** A job that exhausts memory takes the host with it.
- **Docker is driven through the CLI, not docker-py**, which has no BuildKit
  support and maps `--gpus` awkwardly. The logged `docker run …` line is
  copy-pasteable for debugging.

## Try it

```bash
git clone https://github.com/hazemessamm/bridges.git && cd bridges
pip install -e .

bridges show examples.fasta_stats:fasta_stats
bridges run  examples.fasta_stats:fasta_stats --fasta examples/sample.fa --min-length 20

# three containers, with ordinary Python deciding between them
python -m examples.pipeline examples/sample.fa examples/sample2.fa
```

`examples/` is an ordinary package with no special status -- `examples/` is not
a convention Bridges looks for, it is just where these happen to live. It holds
two jobs (`fasta_stats`, `kmer_profile`) and two drivers: `pipeline.py` chains
them from a script, and `hf_mirror.py` mirrors runs to a Hugging Face dataset
repo, one folder per setting.

## Running the tests

```bash
pip install -e '.[test]'
pytest                    # everything; the Docker tests skip without a daemon
pytest -m "not docker"    # only the fast ones
```

CI runs the same suite, Docker tests included, on Python 3.11 to 3.14 for every
push to `main` and every pull request.

## Releasing

Bump `bridges/__version__.py`, commit, then push a matching tag:

```bash
git tag v0.2.0 && git push origin v0.2.0
```

`.github/workflows/release.yml` runs the tests, refuses a tag that does not
match the version, builds, and publishes to PyPI with trusted publishing, so no
API token is stored anywhere. PyPI has to trust the workflow once, before the
first release: on pypi.org, under *Publishing*, add a pending publisher for
project `pybridges`, owner `hazemessamm`, repository `bridges`, workflow
`release.yml` and environment `pypi`. The GitHub repository also needs an
environment named `pypi` (Settings → Environments).

## Layout

| Path | Role |
| --- | --- |
| `bridges/core.py` | decorator, `Image` spec, signature to schema |
| `bridges/runner.py` | container entrypoint; the only module that runs inside |
| `bridges/builder.py` | generates the Dockerfile and builds it |
| `bridges/executor.py` | assembles `docker run`, streams logs, enforces timeout |
| `bridges/store.py` | run directories and their `run.json` records |
| `bridges/caching.py` | the cache key: a hash of everything a result depends on |
| `bridges/mirror.py` | copies finished runs to any fsspec URL |
| `bridges/config.py` | mount root derivation and paths |
| `bridges/provenance.py` | what each run ran in, written beside it |
| `bridges/cli.py` | the command line |
| `bridges/api.py` | `bridges.call`, `fn.remote`, `Run` |
| `tests/` | pytest suite; `tests/jobs.py` holds the jobs the Docker tests run |

Storage and execution are backends: `store.py` is the storage backend,
`builder.py` and `executor.py` the execution one. The core is the decorator, the
schema layer, and the `/io` contract between host and container.

[ROADMAP.md](ROADMAP.md) has what is planned, what is deliberately not, and why.
[CLAUDE.md](CLAUDE.md) records the invariants -- worth reading before changing
anything, since breaking one tends to fail confusingly rather than obviously.
