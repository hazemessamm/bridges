# Bridges

Bridges runs a Python function inside a Docker container without copying the
function into an image. Each function can have its own image, so tools with
conflicting dependencies can live in one project and be called like ordinary
Python functions. The interface is inspired by [Modal](https://modal.com), but
everything runs on your own machine.

```python
# anywhere in your project
import bridges

image = bridges.Image(base="python:3.10-slim").pip_install("biopython")

@bridges.function(image=image, timeout=600)
def summarise(fasta: bridges.File, min_length: int = 30):
    """Heavy imports go inside the body; see "Writing a function" below."""
    from Bio import SeqIO
    records = [r for r in SeqIO.parse(fasta, "fasta") if len(r.seq) >= min_length]
    return {"count": len(records)}
```

```bash
bridges run mypkg.analysis:summarise --fasta in.fa --min-length 20
```

There is no jobs directory, config file, server or catalog to set up. You
install the library, decorate a function where it already is, and refer to it
by its import path.

## How it works

The function is never copied into the image. Your project is bind-mounted into
the container, and the function is imported there by name, the same way Python
imports any module.

```
  HOST                                  CONTAINER

  your project ────── -v …:/app:ro ───→ /app      (read-only)
  runs/<id>/   ────── -v …:/io ───────→ /io       (read-write)
  bridges/     ────── -v …:ro ────────→ /bridges  (only if installed elsewhere)

                                        python -m bridges.runner mypkg.mod:fn
```

The image holds only dependencies, so editing your function takes effect on
the next run without a rebuild. Arguments reach the container as a JSON file,
and nothing is pickled. The directory to mount is worked out from the
function's module, so a `src/` layout, a flat repo or a deeply nested package
all work without configuration.

[How it works](docs/how-it-works.md) covers how the mount is chosen, widening
it with `--mount`, how images are tagged, what each run records about itself,
and running x86 images on an ARM host.

## Install

Not on PyPI yet, so install from GitHub:

```bash
pip install git+https://github.com/hazemessamm/bridges
pip install 'pybridges[s3] @ git+https://github.com/hazemessamm/bridges'   # plus mirroring; also [gcs], [azure], [hf]
```

The package is named `pybridges`, and is imported and run as `bridges`.

Your machine needs Python 3.11+ and a working `docker`. The image needs Python
3.10+, because Bridges runs inside it from the mount; the image does not need
Bridges installed.

Bridges has no dependencies outside the standard library, so it cannot
conflict with your project's pinned versions.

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

Heavy imports must go inside the function body. Bridges imports your module on
the host to read the function's signature, and the host usually does not have
the job's packages installed. Imports inside the body run only in the
container.

Third-party packages go in the image, for example
`Image(...).pip_install("numpy")`, because your virtualenv is not mounted. Your
own modules are mounted, so imports between them work without any setup.

Files written to `bridges.output_dir()` appear in `runs/<id>/outputs/` on the
host as the job writes them. `/app` is read-only, so scratch work goes to
`tempfile.mkdtemp()`. Return values must be JSON-serialisable.

Resources are set on the decorator:

```python
@bridges.function(image=image, num_gpus=1, cpus=4, memory="16g", timeout=3600)
```

Leaving out `cpus` or `memory` means no limit. GPUs come from the devices
listed in `BRIDGES_GPUS`; with it unset, a job that asks for GPUs runs on CPU
instead of failing. See [Resources](docs/resources.md).

## Running it

From the command line:

```bash
bridges run        mypkg.mod:fn --arg value  # build if needed, run, stream output
bridges show       mypkg.mod:fn             # image, resources, inputs
bridges build      mypkg.mod:fn             # build the image without running
bridges dockerfile mypkg.mod:fn             # the Dockerfile the spec generates
bridges runs                                # recent runs
bridges logs       <run_id>                 # print a run's log
bridges provenance <run_id>                 # what that run ran in
bridges mirror     <run_id> --to URL        # copy a run elsewhere, or retry
```

Flags are generated from the signature, so `min_length` becomes `--min-length`.
File parameters take a local path (comma-separated for `bridges.Files`) and are
copied into the run directory. `run` exits non-zero if the job failed, so it
can be used in scripts and CI.

From Python:

```python
result = summarise.remote(fasta="in.fa", min_length=20)

run = bridges.call(summarise, {"fasta": "in.fa"}, echo=True)
run.result, run.run_id, run.ok, run.outputs, run.log
```

`.remote(...)` builds the image if needed, runs the container, and returns
whatever the job returned; a failed run raises `bridges.JobFailed`.
`bridges.call` returns the whole run instead: its id, its log and the files the
job wrote. Calling `summarise(...)` without `.remote` runs the body in your own
process, which is useful for testing. Its imports run there too, so the job's
packages (Biopython, in this case) must be installed on your machine.

## Documentation

- [Python API](docs/python-api.md): `bridges.call`, `Run`, looking up past
  runs, chaining jobs from a script, and the environment variables.
- [Resources](docs/resources.md): CPU and memory limits, GPU leases, and the
  error a killed run reports.
- [Copying runs somewhere else](docs/mirroring.md): send each finished run to
  S3, GCS, Azure, a Hugging Face repo, or any fsspec URL.
- [Reusing results](docs/caching.md) (experimental): return an earlier run
  instead of starting a container when nothing it depends on has changed.
- [How it works](docs/how-it-works.md): how the mount is chosen, how images
  are tagged, provenance, and x86 images on ARM.

## Limitations

- **One machine, and each call blocks.** Each call runs one container and
  returns when it finishes. To run several at once, call from several threads
  or processes, for example with a thread pool. GPU leases use lock files, so
  they work across processes.
- **No users, authentication or sandboxing.** Jobs run as root in containers
  with your project mounted, so only run code you trust.
- **No cancel command.** To stop a run, run `docker kill bridges-<run_id>`.
- **Resource limits are off unless you set them.** A job with no `memory`
  limit can use up the host's memory and bring the host down. See
  [Resources](docs/resources.md).
- **Docker is called through its CLI, not docker-py.** docker-py has no
  BuildKit support and handles `--gpus` poorly. Each run logs its `docker run`
  command, which you can copy and run yourself to debug.

## Try it

```bash
git clone https://github.com/hazemessamm/bridges.git && cd bridges
pip install -e .

bridges show examples.fasta_stats:fasta_stats
bridges run  examples.fasta_stats:fasta_stats --fasta examples/sample.fa --min-length 20

# three container runs, chained from a Python script
python -m examples.pipeline examples/sample.fa examples/sample2.fa
```

`examples/` is an ordinary package; Bridges does not look for a directory with
that name. It holds two jobs (`fasta_stats`, `kmer_profile`) and three
drivers: `pipeline.py` chains them from a script, `hf_mirror.py` mirrors runs
to a Hugging Face dataset repo with one folder per setting, and
`cache_example.py` defines a job and runs it with caching in the same file.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers running the tests, the code layout
and cutting a release.
