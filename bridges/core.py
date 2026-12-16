"""Image specs, the @function decorator, and signature-to-schema conversion.

Standard library only. This module is imported both on the host (to read a
function's signature) and inside job containers (by the runner), so it must
never grow third-party dependencies.

Job modules follow one rule: heavy imports (torch, transformers, ...) go
*inside* the function body, not at module top level. The host imports a job
module to read its signature, and it has none of those packages installed.
"""

from __future__ import annotations

import hashlib
import inspect
import os
import sys
import types
import typing
from dataclasses import dataclass, field, replace
from pathlib import Path


class File:
    """Annotate a parameter with this to pass it a file.

    The function receives a ``pathlib.Path`` to the file inside the container.

        @bridges.function(image=image)
        def count_lines(fasta: bridges.File):
            return {"lines": len(fasta.read_text().splitlines())}

        count_lines.remote(fasta="in.fa")    # CLI: --fasta in.fa
    """


class Files:
    """Like :class:`File`, but accepts many files; the function gets a list.

        @bridges.function(image=image)
        def count_files(fastas: bridges.Files):
            return {"files": len(fastas)}

        count_files.remote(fastas=["a.fa", "b.fa"])    # CLI: --fastas a.fa,b.fa
    """


def io_root() -> Path:
    """The run's directory as seen from inside the container.

    Read per call, so a test can set BRIDGES_IO before calling fn() directly.
    """
    return Path(os.environ.get("BRIDGES_IO", "/io"))


def output_dir() -> Path:
    """Directory a job writes result files to; contents come back as files.

        (bridges.output_dir() / "lengths.tsv").write_text(table)

    On the host they land in the run's ``outputs/`` and are listed by
    ``run.outputs``. To call ``fn(...)`` locally, outside a container, set
    BRIDGES_IO to a writable directory first.
    """
    d = io_root() / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass(frozen=True)
class Image:
    """A declarative container image spec.

    Every builder method returns a new Image, so specs can be shared and
    extended without aliasing surprises.

        image = (
            bridges.Image(base="python:3.11-slim")
            .apt_install("git")
            .pip_install("numpy", "pandas")
            .env(PYTHONUNBUFFERED="1")
        )
    """

    base: str = "python:3.10-slim"
    # e.g. "linux/amd64" to run an x86 image on an ARM host under emulation.
    # It goes into the FROM line, so it is part of the tag: the same spec built
    # for two architectures gets two tags instead of one shadowing the other.
    platform: str | None = None
    steps: tuple = ()
    env_vars: tuple = ()

    def apt_install(self, *pkgs: str) -> "Image":
        """Install system packages with apt; needs a Debian or Ubuntu base."""
        return self.run(
            "apt-get update && apt-get install -y --no-install-recommends "
            + " ".join(pkgs)
            + " && rm -rf /var/lib/apt/lists/*"
        )

    def pip_install(self, *pkgs: str) -> "Image":
        """Install Python packages with the image's own pip."""
        return self.run("pip install --no-cache-dir " + " ".join(pkgs))

    def run(self, *cmds: str) -> "Image":
        """Add one ``RUN`` step per shell command, in order."""
        return replace(self, steps=self.steps + tuple(f"RUN {c}" for c in cmds))

    def env(self, **kwargs: str) -> "Image":
        """Set environment variables.

        They go before every ``RUN`` step, whatever order the calls come in.
        """
        return replace(self, env_vars=self.env_vars + tuple(sorted(kwargs.items())))

    def dockerfile(self) -> str:
        if self.platform:
            # Pinned here, not with `docker run --platform`, which tries to
            # pull the tag and fails for a locally built image. The check
            # directive silences a BuildKit lint that wants $TARGETPLATFORM.
            lines = [
                "# check=skip=FromPlatformFlagConstDisallowed",
                f"FROM --platform={self.platform} {self.base}",
            ]
        else:
            lines = [f"FROM {self.base}"]
        lines += [f"ENV {k}={v}" for k, v in self.env_vars]
        lines += list(self.steps)
        # No COPY: the code is bind-mounted at run time, not baked in.
        return "\n".join(lines) + "\n"

    @property
    def tag(self) -> str:
        """Content-addressed tag: same spec -> same tag -> build happens once."""
        digest = hashlib.sha256(self.dockerfile().encode()).hexdigest()[:12]
        return f"bridges/img:{digest}"


_SCALARS = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _unwrap_optional(ann):
    """Optional[X] / X | None -> (X, True); anything else -> (ann, False)."""
    origin = typing.get_origin(ann)
    if origin is typing.Union or origin is types.UnionType:
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    return ann, False


def _describe(name: str, p: inspect.Parameter) -> dict:
    ann, optional = _unwrap_optional(p.annotation)
    has_default = p.default is not inspect.Parameter.empty
    spec: dict = {
        "name": name,
        "required": not has_default and not optional,
        "default": p.default if has_default else None,
    }

    if ann is File:
        spec["kind"] = "file"
    elif ann is Files:
        spec["kind"] = "files"
    elif typing.get_origin(ann) is typing.Literal:
        spec["kind"] = "enum"
        spec["choices"] = list(typing.get_args(ann))
    elif ann in _SCALARS:
        spec["kind"] = _SCALARS[ann]
    else:
        # Unannotated or exotic: accept JSON so nothing is silently undeliverable.
        spec["kind"] = "json"
    return spec


def describe_signature(fn) -> list:
    # eval_str turns the string annotations left by
    # `from __future__ import annotations` back into objects, so `ann is File`
    # can match. Without it every parameter of such a module is kind "json".
    try:
        sig = inspect.signature(fn, eval_str=True)
    except NameError as exc:
        raise TypeError(
            f"{fn.__qualname__}: cannot resolve a parameter annotation ({exc}). "
            "Annotations are evaluated on the host, which has none of the job's "
            "packages installed -- annotate with a builtin and convert in the body."
        ) from None
    return [_describe(n, p) for n, p in sig.parameters.items()]


@dataclass
class Job:
    ref: str
    name: str
    image: Image
    num_gpus: int | None
    memory: str | None
    cpus: float | None
    timeout: int
    params: list
    fn: typing.Callable = field(repr=False, default=None)

    @property
    def resources(self) -> dict:
        """The limits a run gets, as provenance records them."""
        return {
            "num_gpus": self.num_gpus,
            "cpus": self.cpus,
            "memory": self.memory,
            "timeout": self.timeout,
        }


@dataclass(frozen=True)
class Options:
    """Per-call settings, kept apart from the job's own keyword arguments.

        fn.options(mirror="s3://bucket/runs").remote(epochs=3)
    """

    fn: typing.Callable
    mirror: str | None = None
    cache: bool = False

    def remote(self, **kwargs):
        """Run the function in its container and return what it returned."""
        # Imported here: this module is loaded inside every container.
        from bridges.api import call

        return call(self.fn, kwargs, check=True, mirror=self.mirror, cache=self.cache).result


def _module_name(fn) -> str:
    """The name a container can import ``fn``'s module by.

    The file Python was asked to run is loaded as ``__main__``, which inside
    the container names the runner instead. ``python -m pkg.mod`` keeps the
    real name on ``__spec__``; ``python pkg/mod.py`` puts ``pkg/`` on
    sys.path, so the file's own name imports. A REPL, notebook or
    ``python -c`` has neither and stays ``__main__``: ``fn(...)`` still works,
    and ``.remote()`` refuses it.
    """
    if fn.__module__ != "__main__":
        return fn.__module__
    main = sys.modules["__main__"]
    if main.__spec__ is not None:
        return main.__spec__.name
    if getattr(main, "__file__", None):
        return Path(main.__file__).stem
    return "__main__"


def function(
    image: Image,
    num_gpus: int | None = None,
    memory: str | None = None,
    cpus: float | None = None,
    timeout: int = 3600,
    name: str | None = None,
):
    """Mark a function as runnable in a container.

        @bridges.function(image=image, num_gpus=1, cpus=4, memory="16g")

    ``memory`` and ``cpus`` take what ``docker run --memory`` and ``--cpus``
    take; left out, the run has no limit. Attaches the resolved spec to the
    function as ``fn.job``, so importing ``module:function`` is all a run needs.
    """
    # Checked here, at import, rather than at lease time: a negative count
    # never satisfies the lease's "got enough" test and would take every GPU.
    if num_gpus is not None and num_gpus < 0:
        raise ValueError(f"num_gpus must be 0 or more, got {num_gpus}")

    def decorator(fn):
        ref = f"{_module_name(fn)}:{fn.__qualname__}"
        job = Job(
            ref=ref,
            name=name or fn.__name__.replace("_", " ").title(),
            image=image,
            num_gpus=num_gpus,
            memory=memory,
            cpus=cpus,
            timeout=timeout,
            params=describe_signature(fn),
            fn=fn,
        )
        fn.job = job

        def options(*, mirror: str | None = None, cache: bool = False) -> Options:
            """Settings for one call, kept apart from the job's own arguments.

                fn.options(mirror="s3://bucket/runs").remote(epochs=3)

            ``mirror`` copies the finished run to an fsspec URL. ``cache``
            (experimental) returns an earlier successful run with the same
            inputs instead of starting a container.
            """
            return Options(fn, mirror=mirror, cache=cache)

        fn.options = options
        # Not __call__: runner.py calls fn(**kwargs) inside the container, so
        # dispatching from __call__ would have a container launch a container.
        fn.remote = Options(fn).remote
        return fn

    return decorator
