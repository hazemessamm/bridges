# Roadmap

What is planned, what is deliberately not, and why.

Items are ordered by signal: how much they buy, divided by how much they cost.
Effort estimates assume the current shape and are honest guesses, not promises.

## Where it stands

| | |
| --- | --- |
| Install | `pip install -e`, zero dependencies, stdlib only; fsspec extras for mirroring |
| Front ends | `bridges` CLI, and `fn.remote()` / `fn.options(...).remote()` / `bridges.call()` from Python |
| Execution | synchronous, one container per run, in the calling thread |
| State | one directory per run, `run.json` inside it; optionally mirrored to any fsspec URL |
| Images | content-addressed on the Dockerfile; no `COPY`, no build context |
| Code delivery | bind mount, derived from the job's own module location |
| Tests | pytest, 113 tests; the 10 that need Docker skip without a daemon |

Verified working end to end: CLI, the Python API, chained jobs from a script
(`examples/pipeline.py`), a job defined in the script that calls it, started
either as `python -m` or as `python script.py` (`examples/cache_example.py`),
an external project with sibling imports, x86 emulation on an ARM host, and
four concurrent containers driven by a FastAPI service using this as a
dependency.

## Direction

A small, sharp tool rather than a platform: your function, in your own Docker
image, with no account, no server and no dependencies, and every run recording
exactly what it ran in. Depth over breadth. That decides where it grows:

- **Trustworthy before bigger.** Tests and a PyPI release come before new
  features.
- **One remote backend, not one per cloud.** Any machine with Docker that you
  can SSH into covers an EC2 or GCE instance, a Lambda box, a lab server or
  your own workstation, with no provider-specific code (3.1).
- **Starting machines belongs to other tools.** SkyPilot, dstack or a
  provider's own CLI starts the machine; bridges takes the host.
- **Providers when users ask.** A provider-specific integration such as RunPod
  (3.2) waits until people actually request it.

---

# 1. Do these first

## 1.1 Look up a past run

**`bridges.get_run(run_id) -> Run`** — reconstruct a `Run` from its directory.

Today `bridges.call()` hands back a `Run` and there is no way to get one again.
Writing a web service against this hit it within minutes: the server had to
keep an in-memory dict of `Run` objects, lost on restart, so log and artifact
endpoints stopped resolving for every run that came before. Any server
integration hits the same wall.

- [x] `bridges.get_run(run_id)` — returns None for an unknown id, like dict.get
- [x] `bridges.recent_runs(limit)` returning `Run`s rather than raw dicts
- [x] `bridges.configure(runs=..., mount=...)` exported

Done. `Run` gained `arguments`, `exit_code`, the three timestamps and a
`duration`, so a reconstructed Run carries the whole record; `call()` now builds
its Run by reading the finished run back, so the two paths cannot drift apart.
`Run.log` and `Run.outputs` read from `Run.directory` instead of the default
store, which also fixes a latent bug where they ignored `store.use()`. Added
`Run.output(name)`, which refuses to escape the outputs directory.

The demo service dropped its in-memory dict, and its log and artifact endpoints
now resolve runs made by earlier processes — verified against six runs left
behind by a server that had been killed.

## 1.2 Record what a run ran in

A run records what was *called*, never what it ran *in*:

```
call.json : ref, arguments, params
run.json  : id, job_ref, status, arguments, timestamps, exit_code, error
```

The image tag appears exactly once, incidentally, inside `log.txt`. The
Dockerfile is generated in memory and never written down.

That is the gap most at odds with what the tool is already good at: it hashes a
Dockerfile to mint a tag, then keeps neither. Edit an `Image` spec and every
earlier run becomes unreconstructable — its tag no longer resolves to anything
you can rebuild.

It matters doubly for the x86-on-ARM case, where the same code runs against two
architectures and the question "which one produced this number" has to be
answerable from the record rather than from memory.

- [x] `provenance.json` per run: git SHA, branch, dirty flag, image tag, base,
      resolved Dockerfile, platform, mount and import roots, gpu, timeout,
      bridges version
- [x] `Run.provenance`, and `bridges provenance <run_id>` (`--json` for raw)
- [x] `bridges dockerfile <ref>` to print a job's resolved Dockerfile

Done, in `bridges/provenance.py`, called from `executor.run_sync`. Writing it
never fails a run -- a failure is logged and the run continues.

Two things the work turned up. The dirty check records *which* paths differ, not
just that some do, so the warning can be checked rather than only believed. And
it filters the run directory out of that check: Bridges writes runs into the
project by default, so without the filter the first run of any job marks its own
repository dirty. Nothing else is filtered -- `__pycache__` and friends belong in
a project's `.gitignore`, which git has already applied by then.

## 1.3 Result caching

The most interesting item, because it falls out of the existing design rather
than being bolted on. Images are already content-addressed; extend that to
runs. Hash `(image tag, ref, arguments, input file contents)`, and if a
succeeded run already carries that key, return it instead of starting a
container.

For iterative work — rerun a pipeline after editing one input — this turns
minutes into nothing.

Two things that decide whether it is safe:

- **Opt in per job.** A job that calls an external API, reads the clock or uses
  unseeded randomness is not a pure function of its arguments. Default off;
  `@bridges.function(cache=True)` for jobs that are honest about it.
- **Hashing inputs is not free.** Default to size plus mtime, with full content
  hashing available for when that is not good enough.

- [x] Compute and store a cache key per run: `caching.key()`, recorded as
      `cache_key` in `run.json` by `stage()`. Covers the ref, the image tag,
      the arguments with defaults filled in, and file arguments by name and
      content hash. Not yet the code, so nothing looks keys up
- [x] Read each input file only when it changes, the way git does:
      `runs/.file-hashes.json` remembers each file's size, modification time
      and checksum. Concurrent writers can lose an update, which only means
      that file is read again next time. A file changed in the last 2 seconds
      is not remembered, git's fix for two writes within one timestamp tick
      (FAT and exFAT store times in 2-second steps). Still exposed: a tool
      that deliberately restores an old modification time over new contents
      of the same size, as `make` is
- [x] An index from key to run: `runs/.cache/<key>.json`, one file per key,
      written by `store.cache_run()` only when a run succeeds and read by
      `store.find_cached()`, which returns a run id and treats a run deleted since
      as a miss. One file per key means concurrent successes never write the
      same file, and the layout carries over to object storage unchanged
- [x] Put the code in the key: every `.py` file under the job's import root,
      by relative path and content hash, through the same file-hash record.
      Hashing the function alone (`__code__.co_code`) was ruled out: it misses
      string literals, module constants and helper modules, and differs
      between Python versions. Hidden directories and virtual environments
      (anything holding a `pyvenv.cfg`) are skipped. Files a job reads that
      are not `.py` must be passed as `bridges.File`, or caching it is unsafe
- [ ] Look keys up in `stage()`, before the run is created, returning the
      cached run on a hit; and only hash input files for jobs with
      `cache=True`, since a file seen for the first time is still read in full
- [ ] `cache=True` on the decorator; `--no-cache` to force a real run
- [ ] Say in the log when a result was served from cache, and from which run

**Scope of the first version:** look up the local runs directory only, assuming
runs are never deleted. Two choices keep it extensible: a key with no
machine-specific parts (no absolute paths), so a run made on another machine
can match later; and every lookup going through one function in `store.py`,
so it can later also consult the mirror. The key's hard part is the code:
it is mounted, not baked into the image, so editing a job does not change the
image tag, and the key needs something else to stand for it.

**Effort:** ~40 lines.

## 1.4 Publish to PyPI

Installing means cloning and running `pip install -e`. For anyone else to use
it, `pip install pybridges` has to work, and a release should be one tag push
rather than a manual upload. The distribution name is already set in
`pyproject.toml`.

- [x] CI that runs the tests, Docker ones included, on Python 3.11 to 3.14,
      for every push to `main` and every pull request
- [x] A workflow that builds and publishes on a version tag, using PyPI's
      trusted publishing. It runs the tests first and refuses a tag that does
      not match `bridges/__version__.py`
- [ ] The first release: add the pending publisher on PyPI and a `pypi`
      environment on GitHub (CONTRIBUTING.md, "Releasing"), then push `v0.1.0`
- [ ] README install instructions switch to `pip install pybridges`. Until
      the first release they install from GitHub, since the PyPI name does
      not resolve yet

Both workflows are written but have not run on GitHub yet. Locally: the
package builds, `twine check` passes, the wheel holds only `bridges/`, and
the suite passes on Python 3.10 and 3.14.

---

# 2. Cheap, and they prevent real damage

## 2.1 Resource limits

One job exhausting memory currently takes the host and every other run with it.
Under emulation, where everything is slower and fatter, that is likelier than
usual.

- [x] `memory=` and `cpus=` on `@bridges.function`, passed as `--memory` /
      `--cpus` in `_docker_command`
- [ ] Per-call overrides in `fn.options`, and CLI flags for them. A CLI flag
      must not collide with a job parameter of the same name
- [x] Say why a run was killed. An out-of-memory kill, a timeout and
      `docker kill` all exit 137 with no message. Containers now run without
      `--rm`, so `_run_container` can ask Docker (`OOMKilled`) before removing
      them; a timeout is known from bridges' own timer, since Docker cannot
      tell it from any other kill. The reason becomes the run's `error`, so
      `JobFailed` and the CLI show it. A missing or stopped Docker is caught
      in `api.stage`, after the arguments and before the run is created, so
      it leaves no run behind

Done: both on the decorator, in Docker's own formats (`memory="16g"`,
`cpus=0.5`), with no limit by default. `Job.resources` holds GPUs, CPUs,
memory and timeout together, and is what provenance records, so
`bridges provenance` shows the limits each run had. A Docker test reads the
container's cgroup files to check the limits really reach the kernel, and
another checks that a job over its memory limit is killed.

## 2.2 Cancel a run

No way to stop a run short of `docker kill` by hand. The mechanism already
exists — container names are deterministic (`bridges-<run_id>`) and the timeout
path already kills by name. It just is not exposed.

- [ ] `bridges cancel <run_id>`
- [ ] A `Run.cancel()` for the API path
- [ ] Record the outcome as `cancelled`, distinct from `failed`
- [ ] Ctrl+C on `bridges run` leaves the run `running` forever: the container
      is removed, but `KeyboardInterrupt` is not an `Exception`, so `_execute`
      never records a final status

In a terminal, Ctrl+C and `docker kill` already stop a run, so the command
itself waits for a concrete need, such as a stop button in a service, where
another request has to stop a run that is already executing. The Ctrl+C gap is
the part worth fixing first.

## 2.3 Tests

Not a feature, and the highest-leverage item on this page. Everything so far
has been verified by hand.

The targets that would have caught real bugs already:

- [x] `config.import_root` — module vs package, nesting depth, `src/` layouts.
      The `__init__.py` depth adjustment was wrong on the first attempt
- [x] `store` round-trip, atomic replace, skipping directories without a record
- [x] `api.stage` — required arguments, missing files, unknown arguments, and
      that a failure creates no run directory
- [x] Image tag stability, and that `platform` changes the tag
- [x] One integration test: submit → build → run → artifacts, against a
      stdlib-only job

Done, in `tests/`, plus coverage for what came after the list was written:
mirroring (including that `run.json` is uploaded last and only last),
`defaults()` blocks across threads, CLI flag parsing, provenance's git
parsing and the runner's argument handling. Two known image tags are pinned,
so a change to Dockerfile generation that would rebuild everyone's images
fails a test. Checked by breaking the record-last rule, the package depth fix
and `defaults()` restoration on purpose: each one fails the suite.

## 2.4 Move `coerce` out of `core.py`

`coerce` exists for one reason — argparse hands you strings — and has exactly
one caller, `cli.py`. The Python API never uses it, because `fn.remote(n=20)`
already gives an int. Yet it lives in `core.py`, the stdlib-only module
imported *inside every container*, and is exported in `bridges.__all__` as if
it were public API.

It also fails badly. A typo produces a raw traceback rather than a message:

```
$ bridges run examples.fasta_stats:fasta_stats --fasta in.fa --min-length abc
ValueError: invalid literal for int() with base 10: 'abc'
```

And the `json` fallback is dishonest: any unrecognised annotation — `Window`,
`Path`, `complex` — is reported as kind `json`, then arrives in the function as
a dict. No error at decoration, no error at parse; it surfaces as an
`AttributeError` inside the container, possibly hours later.

- [x] Move it into `cli.py`; drop it from `core.py` and from `__all__`
- [x] Let argparse do the converting via `type=`, so a bad value produces
      `argument --min-length: invalid int value: 'abc'` and the right exit code
- [ ] Make the fallback honest — rename the kind to `any`, or reject
      unsupported annotations at decoration time

Prerequisite for describing serialization honestly (section 4).

## 2.5 Fan out over inputs

`examples/pipeline.py` surveys files in a `for` loop, one container at a time. The
web service demonstrated four concurrent containers running happily, so the
capability is there and unused.

- [ ] `fn.map(iterable_of_kwargs, workers=N)` over a thread pool, returning
      results in input order
- [ ] Decide what one failure does to the batch — collect and report, rather
      than abort, is probably right

**Effort:** ~20 lines.

---

# 3. Run somewhere else

## 3.1 Remote machines over SSH

Every run happens on the machine that calls it. The next step is any machine
with Docker that you can SSH into: one backend that covers an EC2 or GCE
instance, a Lambda box, a lab server or your own GPU workstation, with no code
specific to any provider. You start the machine however you like; bridges takes
the host.

The mount is the problem again, as it was for remote storage: `/app`, the
bridges package and `/io` are bind-mounted from the caller's disk, which a
remote Docker daemon cannot see. So a remote run copies the code, the bridges
package and the run directory to the host, runs `docker run` there with the
same mounts, streams its output back over ssh, and copies `/io` back.
`runner.py`, `call.json`, provenance and mirroring stay as they are.

The image needs no registry: builds already take the Dockerfile on stdin with
no context, so `ssh host docker build -t TAG -` builds it on the remote host
directly.

It is also the second implementation the execution seam (`builder.py` plus
`executor.py`) has never had, so it tests whether that seam is in the right
place.

- [ ] Choose the host per run, the way `mirror` is chosen: `fn.options(host=)`,
      `--host`, `BRIDGES_HOST`. Where a job runs is not part of the job
- [ ] Build on the remote host when its tag is missing there
- [ ] Copy in, run, copy back; a failed copy-back records the error and keeps
      whatever arrived
- [ ] GPU leases are lock files on the local machine, so they do not
      coordinate runs on a remote one. Start with one run per host at a time

**Effort:** the largest item here; a few hundred lines.

## 3.2 RunPod

A RunPod pod is not a machine with Docker on it: the pod *is* the container,
started from an image pulled from a registry, and Docker cannot run inside it.
So RunPod is a variant of 3.1 rather than a use of it:

1. Build the image for `linux/amd64` and push it to a registry
2. Create a pod through RunPod's API with that image and SSH exposed
3. Copy in, run `python -m bridges.runner` over ssh, copy `/io` back
4. Delete the pod in a `finally`: a pod bills until it is deleted

Waits for 3.1, and for users asking for it.

---

# 4. When you actually hit them

- **Secrets.** A job that calls an external API has nowhere to get credentials
  from. Needs injection at container start and, crucially, keeping them out of
  the logged `docker run` line.
- **Progress callback.** `.remote()` is silent until it returns;
  `call(echo=True)` prints to stdout. A server wants neither — it wants a
  callback per line to relay over a websocket.
- **A `serializer=` parameter**, opt in per job, default `"json"`. Arguments and
  results currently cross as JSON, so a parameter annotated with a type JSON
  cannot carry silently arrives as a dict instead (see 2.4).

  Measured before assuming cloudpickle is the answer: pickling on host Python
  3.14 and unpickling in a 3.10 container, twelve stdlib types and a *project*
  dataclass all round-tripped intact, method and all — plain `pickle`, no
  cloudpickle. That works because the project is bind-mounted, so the
  container resolves the class by reference. cloudpickle's real delta is
  narrow: `__main__`-defined classes, lambdas, closures, notebook objects.

  What it costs, all of it specific to decisions already made here:

  - `call.json` stops being readable, which undercuts provenance (1.2)
  - pickle bytes are not canonical for equal objects, which weakens a cache
    key (1.3)
  - the type must be importable *and* installed on both sides. The host is
    dependency-light on purpose — a service whose job needs biopython does not
    install biopython itself, so it could not construct one to pass
  - cloudpickle would be the first dependency, on the host and in every image

  **Do not allow functions or lambdas across.** That is code crossing by
  serialization, which is precisely what the no-`COPY` design exists to avoid.

  Worth remembering the existing answer first: `bridges.File` moves big or rich
  data by filesystem, which beats serialising it — no memory doubling, no
  encode cost, and the bytes land where provenance can see them.

- **Retries** with backoff, for transient failures.
- **Image garbage collection.** Content-addressed tags accumulate forever;
  `docker image prune` is the current answer.
- **Local dry-run** that skips Docker entirely, for testing a job body. Partly
  there already: calling `fn()` runs locally if `BRIDGES_IO` points somewhere
  writable.
- **Remote run storage — S3, GCS, or anything with an fsspec backend.** Runs
  live in a local directory. That breaks the moment the machine that writes a
  run and the machine that reads it are different ones, which is the real
  trigger: not volume, but a second host.

  The storage seam is already there. Everything reaches run state through
  `store.py`'s functions, so a remote backend changes that one module rather
  than the whole codebase.

  **The blocker is not storage, it is the `/io` mount.** `_docker_command`
  bind-mounts `store.run_dir(run_id)` into the container, and Docker cannot
  mount an object store. So a remote backend has to execute into a local
  scratch directory and sync afterwards — which gives up the property that
  outputs appear on the host *as the job writes them*, with no copy-back step.
  That property is worth knowing you are trading away.

  Split by difficulty: the records (`run.json`, `provenance.json`,
  `result.json`, `log.txt`) are write-once or append-only and move easily.
  `inputs/` and `outputs/` are the hard half, because they are what the
  container touches directly.

  One implementation detail that does not survive: `_write` gets its atomicity
  from `os.replace`. Object stores have no atomic rename, but a single PUT is
  atomic, so the *guarantee* holds — just not that code.

  **The write half is done, as a mirror** (`bridges/mirror.py`). The run
  executes exactly as before; once the container exits, the host copies the
  run directory to `<url>/<run_id>/` in the runs directory's own layout, so the
  `/io` mount, the images and `runner.py` are untouched. Set by `--mirror`,
  `BRIDGES_MIRROR`, `configure(mirror=)`, `with defaults(mirror=)`,
  `fn.options(mirror=)` or `call(..., mirror=)`; `bridges mirror <run_id>`
  copies or retries one.
  `run.json` is uploaded last, so its presence marks a complete copy. A failed
  copy records `mirror_error` and never fails the run -- otherwise an expired
  credential makes `fn.remote()` raise, and the natural response reruns the
  whole job to retry an upload. fsspec is an extra per protocol
  (`pybridges[s3]`, `[gcs]`, `[azure]`, `[hf]`), imported only when a run is
  mirrored, so the base install stays dependency-free.

  Verified against local paths, `file://` and `memory://` only, not yet real
  S3, GCS or Hugging Face. Hugging Face's fsspec layer may commit once per
  file, which is worth checking before mirroring a run with many outputs.

  **Still open: the read half.** A second host still cannot `get_run`,
  `bridges logs` or `bridges runs` against a mirror. That is a read-only fsspec
  version of `store.py` over the same layout -- and `store.recent` already
  skips directories with no `run.json`, which is exactly what a partial upload
  leaves.

  It also unlocks retention: a server that deletes local runs after N days,
  keeping the mirror as where runs live. Build it in this order:
  1. Caching, with a machine-independent key (1.3)
  2. Fetching a run back from the mirror when it is not on local disk, at the
     store level, so every reader keeps working
  3. `bridges prune --older-than 7d`, deleting only runs whose mirror copy is
     confirmed (`mirror` set, no `mirror_error`)

  A cache lookup in the mirror should be one request, not a listing: a small
  file in the mirror named after the cache key, pointing to its run.

- **Block-scoped defaults** — done: `with bridges.defaults(mirror=...)`, for
  sending different groups of runs to different places. It sits between
  per-call and `configure()` in precedence, and keeps its setting in a
  `ContextVar`, so concurrent requests each see their own. `mirror` is required
  for now, so a bare `defaults()` cannot silently clear an outer block; a
  second setting will have to decide how partial overrides combine.

  One trap left for `fn.map` (2.5): threads in a pool do not inherit the
  block, so submit each item through `contextvars.copy_context().run`.

- **Recover runs whose bridges process died.** If the process running a run is
  killed (SIGTERM, `kill -9`, a closed terminal), nothing writes the final
  status: `run.json` says `running` forever, and the container may keep going
  past its timeout, since the timer lived in the dead process. The outcome is
  often still recoverable: the container writes `result.json` or `error.txt`
  into the run directory, and a stopped container's `State` says how it ended.

  As an explicit `bridges recover`, run by the user, the way `bridges mirror`
  retries an upload: reads stay reads, nothing gets slower, and it is clear
  when and why a record changed. It finalizes each dead run from what is on
  disk and in its stopped container, then removes the container.

  The trap is telling dead from alive. No container in Docker does not mean
  dead: a run building its image has none for minutes, and another process,
  such as a service running jobs concurrently, may own the run. So each run
  would record its owner (process id and host), and `recover` touches only
  runs whose owner is gone from this host. If stale statuses become a
  nuisance, `bridges runs` can hint at `recover` without changing anything.

- **Non-Docker execution backend.** Podman, or a plain subprocess. Running on
  another machine is 3.1.

---

# 5. Deliberately not

- **Multi-host scheduling.** Put Ray, Nomad or Kubernetes underneath rather
  than growing this. Do not write a scheduler.
- **An integration per cloud provider.** SkyPilot and dstack already start GPU
  machines across RunPod, AWS, GCP and more, with teams behind them. Bridges
  takes a host (3.1); starting and stopping the machine is their job.
- **Autoscaling, scale-to-zero, cold-start work.** This is where Modal's real
  engineering investment sits, and it is not worth matching.
- **A built-in web UI.** An earlier version of this had one. The better answer
  is that the consumer owns its own interface and the library stays a library —
  a FastAPI service built on this is about 120 lines.
- **Untrusted multi-tenancy.** Jobs run as root with the project mounted.
  Making that safe is genuinely hard, and the honest answer is probably
  "don't".

---

## Suggested order

1. ~~`get_run` (1.1)~~ — done
2. ~~Provenance (1.2)~~ — done
3. ~~Tests (2.3)~~ — done
4. Publish to PyPI (1.4) — workflows written and CI green; the first release
   waits until the repository is public, since a release publishes the source
5. Resource limits and cancel (2.1, 2.2) — an afternoon, prevents real damage
6. The rest of 2.4 — an honest answer for unsupported annotations
7. Caching (1.3) — once there are enough runs for it to pay off
8. Remote machines over SSH (3.1) — the next large piece
9. `fn.map` (2.5) — when a batch is slow enough to notice

Nothing in section 4 is scheduled; each waits for a concrete need. The
`serializer=` entry in particular should not be started before 2.4 is finished,
which is what makes the current behaviour describable. RunPod (3.2) waits for
3.1 and for users asking.
