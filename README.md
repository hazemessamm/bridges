# Bridges

Run a Python function inside a container, without moving the function into an
image. Tools whose dependencies conflict can sit side by side in one project,
each in its own container, and be called like ordinary functions. Inspired by
[Modal](https://modal.com), for one machine with Docker.

```python
# anywhere in your project
import bridges

image = bridges.Image(base="python:3.10-slim").pip_install("biopython")

@bridges.function(image=image, timeout=600)
def summarise(fasta: bridges.File, min_length: int = 30):
    """Heavy imports go INSIDE the body -- see 'One rule' below."""
    from Bio import SeqIO
    records = [r for r in SeqIO.parse(fasta, "fasta") if len(r.seq) >= min_length]
    return {"count": len(records)}
```

```bash
bridges run mypkg.analysis:summarise --fasta in.fa --min-length 20
```

No `jobs/` directory, no config file, no server, no catalog. Install the
library, decorate a function where it already lives, and name it by its import
path.

## How it works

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
as data is a JSON file of arguments; nothing is pickled. Which directory to
mount is worked out from the function's own module, so a `src/` layout, a flat
repo or a deeply nested package all work without configuration.

[How it works](docs/how-it-works.md) goes further: how the mount is chosen,
widening it with `--mount`, content-addressed images, what each run records
about itself, and running x86 images on an ARM host.

## Install

Not on PyPI yet, so install from GitHub:

```bash
pip install git+https://github.com/hazemessamm/bridges
pip install 'pybridges[s3] @ git+https://github.com/hazemessamm/bridges'   # plus mirroring; also [gcs], [azure], [hf]
```

The package is named `pybridges`, and is imported and run as `bridges`.

Your machine needs Python 3.11+ and a working `docker`. The image needs Python
3.10+, because Bridges runs inside it from the mount; the image needs no
Bridges install.

Dependencies: none. Everything Bridges imports is standard library, so it
cannot conflict with your project's pins.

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

Third-party packages go in the image, as in `Image(...).pip_install("numpy")`;
your virtualenv is never mounted. Your own modules arrive by mount, so sibling
imports work with nothing declared.

Files written to `bridges.output_dir()` land in `runs/<id>/outputs/` on the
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

From Python:

```python
result = summarise.remote(fasta="in.fa", min_length=20)

run = bridges.call(summarise, {"fasta": "in.fa"}, echo=True)
run.result, run.run_id, run.ok, run.outputs, run.log
```

`.remote(...)` builds the image if needed, runs the container, and returns
whatever the job returned; a failed run raises `bridges.JobFailed`.
`bridges.call` returns the whole run instead: its id, its log and the files the
job wrote. Calling `summarise(...)` without `.remote` runs the body here, in
your own process, which is how you test it.

## Documentation

- [Python API](docs/python-api.md): `bridges.call`, `Run`, looking up past
  runs, composing jobs from a script, and the environment variables.
- [Resources](docs/resources.md): CPU and memory limits, GPU leases, and how a
  killed run explains itself.
- [Copying runs somewhere else](docs/mirroring.md): send each finished run to
  S3, GCS, Azure, a Hugging Face repo, or any fsspec URL.
- [Reusing results](docs/caching.md) (experimental): get an earlier run back
  instead of starting a container, when nothing it depends on has changed.
- [How it works](docs/how-it-works.md): how the mount is chosen,
  content-addressed images, provenance, and x86 images on ARM.

## Deliberate limits

- **One machine, and each call blocks.** Each call runs one container and
  returns when it finishes. To run several at once, call from several threads
  or processes -- a thread pool works, and a web server already has one. GPU
  leases are lock files, so they hold across processes.
- **No users, no auth, no sandbox.** Jobs run as root in containers with your
  project mounted. Fine for your own code; not for untrusted code.
- **No cancel.** Short of `docker kill` by hand.
- **Resource limits are off unless you set them.** A job with no `memory`
  limit that exhausts memory takes the host with it. See
  [Resources](docs/resources.md).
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
two jobs (`fasta_stats`, `kmer_profile`) and three drivers: `pipeline.py`
chains them from a script, `hf_mirror.py` mirrors runs to a Hugging Face
dataset repo, one folder per setting, and `cache_example.py` defines a job and
runs it with caching in the same file.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers running the tests, the code layout
and cutting a release. [ROADMAP.md](ROADMAP.md) has what is planned, what is
deliberately not, and why.
