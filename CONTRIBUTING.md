# Contributing

[CLAUDE.md](CLAUDE.md) records the invariants -- worth reading before changing
anything, since breaking one tends to fail confusingly rather than obviously.
[ROADMAP.md](ROADMAP.md) has what is planned, what is deliberately not, and why.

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
