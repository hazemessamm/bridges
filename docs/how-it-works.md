# How it works

As the [README](../README.md#how-it-works) explains, your project is
bind-mounted into the container instead of being copied into the image. This
page covers how the mounted directory is chosen and how images are built and
recorded.

## Which directory is mounted

Bridges derives the directory to mount from the function's module. It imports
the module and walks up out of its package to the directory Python found the
import in. A `src/` layout, a flat repo and a deeply nested package all work
without configuration.

As a result, imports of sibling modules and paths relative to the project root
work without any setup:

```python
from shared.mathy import weighted_mean        # sibling package
from services.helpers import parse_table      # sibling module
Path("data/table.csv").read_text()            # relative to the project root
```

Third-party packages are different. Your virtualenv is not mounted, because it
was built for your machine and the container can have a different OS, CPU
architecture or Python version. Install packages such as `numpy` in the image
with `Image(...).pip_install("numpy")`.

## When the project is wider than the import root

By default only the directory your job imports from is mounted. Suppose the
data is above it:

```
proj/
├── datasets/table.csv     ← above the import root
└── src/pkg/worker.py      ← the job
```

Running from `src/` mounts only `src/`, so the job cannot see `datasets/`.
There are two fixes. The first is to run from the wider directory and name the
module from there. This needs no flags, and because of namespace packages it
needs no `__init__.py` files:

```bash
cd proj && bridges run src.pkg.worker:total
```

The second is to mount the wider directory explicitly:

```bash
cd proj/src && bridges --mount .. run pkg.worker:total
```

`--mount` changes only which files the job can see. The import root depends on
the module, so it does not change; it is added to `PYTHONPATH` as a path inside
the mount. In this example `/app` is `proj/` and `PYTHONPATH` is `/app/src`.

## How images are tagged

An `Image` is an immutable spec. Its Dockerfile is generated only from its
fields, and its tag is a hash of that Dockerfile:

```python
Image(base="python:3.10-slim").pip_install("torch").tag
# bridges/img:<sha256[:12]>
```

Identical specs produce the same tag, so Bridges builds an image only when no
image with that tag exists yet. Editing a spec creates a new tag rather than
replacing the old image, so old images stay until you remove them with
`docker image prune`.

The generated Dockerfile has no `COPY` instructions and no build context,
because the code is mounted at run time. The image contains only dependencies.

## What each run records

The Dockerfile is generated in memory and not saved, so once a spec changes,
the old image cannot be rebuilt from its tag alone. Each run therefore writes a
`provenance.json` next to its inputs and outputs:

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

`call.json` records the function and its arguments; `provenance.json` records
the environment they ran in. Uncommitted changes are listed by path, not just
flagged, so you can see which files differed from the commit. Bridges leaves
its own `runs/` directory out of that list, since it writes there itself.

`run.provenance` returns the same record in Python, and
`bridges provenance --json` prints it as JSON.

## Running x86 images on an ARM host

```python
bridges.Image(base="python:3.10-slim", platform="linux/amd64").pip_install("torch_xla")
```

`platform` goes into the `FROM` line, so it is part of the hash, and the same
spec built for two architectures gets two separate tags. The platform is not
passed to `docker run`: with an explicit `--platform`, Docker looks the tag up
again and tries to pull it, which fails for a locally built image. Docker
emulates the single-architecture image anyway. The only side effect is a
harmless "does not match the detected host platform" warning in the log.

Emulated containers are much slower than native ones, so use this to run code
that would not otherwise run on your machine, not to measure performance.
