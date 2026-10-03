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
import json
import os
import types
import typing
from dataclasses import dataclass, field, replace
from pathlib import Path


# --------------------------------------------------------------------------
# Parameter marker types
# --------------------------------------------------------------------------

class File:
    """Annotate a parameter with this to get a file upload in the web form.

    The function receives a ``pathlib.Path`` pointing at the uploaded file
    inside the container.
    """


class Files:
    """Like :class:`File`, but accepts many files; the function gets a list."""


# --------------------------------------------------------------------------
# Container-side IO conventions
# --------------------------------------------------------------------------

def io_root() -> Path:
    """The run's directory as seen from inside the container.

    Read per call rather than captured at import, so that calling a job
    function directly -- to test its body without Docker -- can point it
    somewhere writable by setting BRIDGES_IO at any time. The executor always
    sets it for a real run.
    """
    return Path(os.environ.get("BRIDGES_IO", "/io"))


def output_dir() -> Path:
    """Directory a job writes result files to; contents come back as files."""
    d = io_root() / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------
# Image spec
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Image:
    """A declarative container image spec.

    Every builder method returns a new Image, so specs can be shared and
    extended without aliasing surprises.
    """

    base: str = "python:3.10-slim"
    # e.g. "linux/amd64" to run an x86 image on an ARM host under emulation.
    # It goes into the FROM line, so it is part of the tag: the same spec built
    # for two architectures gets two tags instead of one shadowing the other.
    platform: str | None = None
    steps: tuple = ()
    env_vars: tuple = ()

    def apt_install(self, *pkgs: str) -> "Image":
        return self.run(
            "apt-get update && apt-get install -y --no-install-recommends "
            + " ".join(pkgs)
            + " && rm -rf /var/lib/apt/lists/*"
        )

    def pip_install(self, *pkgs: str) -> "Image":
        return self.run("pip install --no-cache-dir " + " ".join(pkgs))

    def run(self, *cmds: str) -> "Image":
        return replace(self, steps=self.steps + tuple(f"RUN {c}" for c in cmds))

    def env(self, **kwargs: str) -> "Image":
        return replace(self, env_vars=self.env_vars + tuple(sorted(kwargs.items())))

    def dockerfile(self) -> str:
        if self.platform:
            # Pinning the platform here rather than passing --platform to
            # `docker run`: an explicit --platform makes docker re-resolve the
            # tag and try to pull it, which fails for a locally built image.
            # The image is single-arch, so the runtime emulates it anyway.
            #
            # The check directive silences a BuildKit lint that wants
            # $TARGETPLATFORM here; a constant is the whole point. It is only
            # emitted when a platform is set, so other specs keep their tags.
            lines = [
                "# check=skip=FromPlatformFlagConstDisallowed",
                f"FROM --platform={self.platform} {self.base}",
            ]
        else:
            lines = [f"FROM {self.base}"]
        lines += [f"ENV {k}={v}" for k, v in self.env_vars]
        lines += list(self.steps)
        # Nothing else: an Image is a dependency bundle, not a code bundle. The
        # code is bind-mounted at run time rather than COPY'd, and where it
        # lands is the executor's business -- it passes PYTHONPATH and the
        # working directory itself, so the same spec works whatever the layout.
        return "\n".join(lines) + "\n"

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.dockerfile().encode()).hexdigest()[:12]

    @property
    def tag(self) -> str:
        """Content-addressed tag: same spec -> same tag -> build happens once."""
        return f"bridges/img:{self.digest}"


# --------------------------------------------------------------------------
# Signature -> form schema
# --------------------------------------------------------------------------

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


def coerce(raw, kind: str):
    """Turn a string from a form field or CLI flag into the parameter's type."""
    if raw is None or raw == "":
        return None
    if kind == "integer":
        return int(raw)
    if kind == "number":
        return float(raw)
    if kind == "boolean":
        return str(raw).lower() in ("1", "true", "on", "yes")
    if kind == "json":
        return json.loads(raw)
    return raw


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------

@dataclass
class Job:
    ref: str
    name: str
    description: str
    image: Image
    num_gpus: int | None
    timeout: int
    params: list
    fn: typing.Callable = field(repr=False, default=None)

    def to_dict(self) -> dict:
        return {
            "ref": self.ref,
            "name": self.name,
            "description": self.description,
            "num_gpus": self.num_gpus,
            "timeout": self.timeout,
            "image_tag": self.image.tag,
            "params": self.params,
        }


def function(
    image: Image,
    num_gpus: int | None = None,
    timeout: int = 3600,
    name: str | None = None,
    description: str | None = None,
):
    """Mark a function as runnable in a container.

    Attaches the resolved spec to the function as ``fn.job``, which is all a
    run needs: importing ``module:function`` yields the image, the resource
    requests and the parameter schema together. There is no registry and
    nothing to discover.
    """
    # Checked here, at import, rather than at lease time: a negative count
    # never satisfies the lease's "got enough" test and would take every GPU.
    if num_gpus is not None and num_gpus < 0:
        raise ValueError(f"num_gpus must be 0 or more, got {num_gpus}")

    def decorator(fn):
        ref = f"{fn.__module__}:{fn.__qualname__}"
        job = Job(
            ref=ref,
            name=name or fn.__name__.replace("_", " ").title(),
            description=description or (inspect.getdoc(fn) or "").strip(),
            image=image,
            num_gpus=num_gpus,
            timeout=timeout,
            params=describe_signature(fn),
            fn=fn,
        )
        fn.job = job

        def remote(**kwargs):
            """Run this function in its container; return what it returned.

            Deliberately not __call__: runner.py executes a job by calling
            fn(**kwargs) inside the container, so dispatching from __call__
            would have a container launch a container. Calling fn() directly
            still runs the body here, which is what makes it testable.
            """
            # Imported lazily. This module is imported inside every container,
            # where bridges.api's host-side machinery has no business being.
            from bridges.api import call

            return call(fn, kwargs, check=True).result

        fn.remote = remote
        return fn

    return decorator
