# Contributing

Read the [invariants](#invariants) before changing anything.

## Running the tests

```bash
pip install -e '.[test]'
pytest                    # everything; the Docker tests skip without a daemon
pytest -m "not docker"    # only the fast ones
```

CI runs the same suite, Docker tests included, on Python 3.11 to 3.14 for every
push to `main` and every pull request.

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
| `bridges/logging_config.py` | Bridges' own log records, on stderr; level from `BRIDGES_LOG_LEVEL` |
| `bridges/api.py` | `bridges.call`, `fn.remote`, `Run` |
| `tests/` | pytest suite; `tests/jobs.py` holds the jobs the Docker tests run |
| `docs/` | user documentation beyond the README |

Storage and execution are backends: `store.py` is the storage backend,
`builder.py` and `executor.py` the execution one. The core is the decorator, the
schema layer, and the `/io` contract between host and container.

## Invariants

The code relies on these rules. Breaking one usually causes a confusing failure
rather than a clear error.

**Heavy imports go inside the decorated function body.** The host process
imports job modules to read their signatures and has none of those packages
installed. A top-level `import torch` makes the module fail to load on the
host. Imports inside the body run only in the container, where the dependency
exists.

**`core.py` and `runner.py` use only the standard library.** Both are imported
inside every container, from the bind mount, with no packages installed beyond
what the image provides.

**The image tag is a hash of the Dockerfile.** Editing an `Image` spec creates
a new tag and forces a rebuild. Editing job code needs no rebuild, because the
code is mounted at run time rather than copied in at build time. This is also
why the generated Dockerfile must never `COPY` anything.

**`fn(...)` runs the body in this process; `fn.remote(...)` runs it in a
container.** Never make `__call__` dispatch remotely: `runner.py` executes a
job by calling `fn(**kwargs)` inside the container, so that container would
start another one.

**`core.py` must not import `api`, `executor`, `store` or `config` at module
level.** It is imported inside every container. `fn.remote` therefore imports
`bridges.api` lazily, and `bridges/__init__.py` exposes the host-side names
through `__getattr__`.

**The mount root and the import root are separate values.**
`config.mount_root()` is everything the job must see, and `--mount` widens it.
`config.import_root()` is the directory the job's own module is imported from,
and nothing overrides it. The two are equal until `--mount` widens the mount
root; then PYTHONPATH becomes a path inside the mount. Do not merge them into
one value.

**`/app` is read-only inside the container.** Scratch work goes to
`tempfile.mkdtemp()`; files to keep go to `bridges.output_dir()`.

**Return values must be JSON-serializable.** Results are written with
`json.dumps(..., default=str)`, which turns unsupported types into strings
instead of failing, so a numpy array comes back as its repr. Return plain types
and write real data to `output_dir()`.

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

Once the first release is on PyPI, two things change:

- Switch the install lines in the README and `docs/mirroring.md` back from
  `git+https://github.com/hazemessamm/bridges` to `pip install pybridges`.
- Make the README's links absolute GitHub URLs. PyPI shows the README as the
  project page without the repository's other files, so relative links such
  as `docs/caching.md` break there.
