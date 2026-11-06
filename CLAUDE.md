# Bridges

A library for running a decorated Python function inside a container. Install it,
decorate a function wherever it already lives, and run it by `module:function`
reference. There is no job catalog, no directory convention, and no server.

```bash
bridges run mypkg.train:main --epochs 3
```

## How we work

I am building this partly to learn it and partly as a public project under my
name, so I need to be able to explain every design decision in it. Work is
split by kind; `ROADMAP.md` has the order.

- **Design-heavy items are mine to write**, with you reviewing: resource
  limits and cancel (2.1, 2.2), the rest of 2.4, caching (1.3), the SSH
  backend (3.1) and `fn.map` (2.5). Review my design before I
  write code, then review my diffs: point out problems and explain them rather
  than handing back corrected code. Give a hint before a snippet, and a snippet
  only when I ask or am stuck. Do not edit source files for these items.
- **Mechanical work is yours to do directly**, and I review it like a pull
  request: packaging and the PyPI release (1.4), CI, tests (including tests for
  the items I write), docs, README polish and mechanical refactors.
- When it is unclear which kind a task is, ask.

## Writing code

Favor simplicity and obviousness over cleverness, and clarity over performance
that does not affect the task.

- **Scope.** Make the smallest complete change that satisfies the request. No
  speculative features, extra configuration, frameworks, or unrelated cleanup.
- **Performance.** Add complexity for optimization only when a measured
  bottleneck or a concrete requirement justifies it.
- **Minimal means fewer concepts to understand**, not the fewest possible lines
  or compressed code. Use descriptive names and straightforward control flow.
- **Helpers.** Add one only when it makes the code easier to follow or keeps a
  shared definition consistent. Avoid layers that merely forward calls.
- **Validation.** Keep necessary validation and useful error messages. Do not
  add defensive machinery for hypothetical cases.
- **Comments and docstrings.** Keep them short. Explain non-obvious choices and
  show a small usage example; do not narrate code that already explains itself.

## Invariants

These are load-bearing. Breaking one produces a confusing failure, not an obvious
one.

**Heavy imports go inside the decorated function body.** The host process imports
job modules to read their signatures and has none of those packages installed. A
top-level `import torch` makes the module fail to load on the host. Imports inside
the body only run in the container, where the dependency exists.

**`core.py` and `runner.py` are standard library only.** Both are imported inside
every container, from the bind mount, with no packages installed beyond what the
image provides.

**The image tag is a hash of the Dockerfile.** Editing an `Image` spec mints a new
tag and forces a rebuild; editing job code is free, because the code is mounted at
run time rather than copied in at build time. This is also why the generated
Dockerfile must never `COPY` anything.

**A decorated function has two front ends and one body.** `fn(...)` runs the
body here, in this process. `fn.remote(...)` runs it in a container. Never make
`__call__` dispatch remotely: `runner.py` executes a job by calling
`fn(**kwargs)` inside the container, so a container would launch a container.

**`core.py` must not import `api`, `executor`, `store` or `config` at module
level.** It is imported inside every container. `fn.remote` therefore imports
`bridges.api` lazily, and `bridges/__init__.py` exposes the host-side names
through `__getattr__`.

**What is mounted and what is on PYTHONPATH are two different questions.**
`config.mount_root()` answers "everything the job must see" and is widened by
`--mount`; `config.import_root()` answers "where the job's own module is
imported from" and is never overridden. They are equal until `--mount` widens
the first, at which point PYTHONPATH becomes a path *inside* the mount. Do not
collapse them back into one value.

**`/app` is read-only inside the container.** Scratch work goes to
`tempfile.mkdtemp()`; anything worth keeping goes to `bridges.output_dir()`.

**Return values must be JSON-serializable.** Results are written with
`json.dumps(..., default=str)`, which stringifies exotic types rather than failing —
so a numpy array comes back as its repr. Return plain types and write real data to
`output_dir()`.

## Layout

| Path | Role |
| --- | --- |
| `bridges/core.py` | decorator, `Image` spec, signature→schema |
| `bridges/runner.py` | container entrypoint; the only module that runs inside |
| `bridges/builder.py` | generates the Dockerfile and builds it |
| `bridges/executor.py` | assembles `docker run`, streams logs, enforces timeout |
| `bridges/store.py` | run directories and their `run.json` records |
| `bridges/caching.py` | cache keys; machine-independent, so runs can match across hosts |
| `bridges/mirror.py` | copies finished runs to any fsspec URL; host-side only |
| `bridges/config.py` | mount root derivation and paths |
| `bridges/provenance.py` | what each run ran in, written beside it |
| `bridges/cli.py` | the command line interface |
| `bridges/api.py` | the Python interface: `bridges.call`, and `fn.remote` |
| `tests/` | pytest suite; `pytest -m "not docker"` skips the Docker runs |

Storage and execution are backends. `store.py` is the storage backend and
`builder.py` + `executor.py` are the execution backend; the core is the decorator,
the schema layer, and the `/io` contract between host and container.
