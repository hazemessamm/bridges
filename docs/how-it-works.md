# How it works

The [README](../README.md#how-it-works) has the core idea: your project is
bind-mounted into the container, never copied into the image. This page covers
how the mount is chosen and what follows from building images that way.

## Which directory is mounted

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
mounted: it was built for your machine, and the container can differ in OS, CPU
architecture or Python version. So `numpy` belongs in
`Image(...).pip_install("numpy")` while your own modules arrive by mount.

## When the project is wider than the import root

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

## Every run records what it ran in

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

## Running x86 images on an ARM host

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
