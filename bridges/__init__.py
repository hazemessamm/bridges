"""Bridges: decorate a function, run it in a container.

    import bridges

    image = bridges.Image(base="python:3.10-slim").pip_install("biopython")

    @bridges.function(image=image, timeout=600)
    def summarise(fasta: bridges.File, min_length: int = 30):
        ...

Then, from the command line:

    bridges run mypkg.mod:summarise --fasta in.fa --min-length 30

or from any script:

    result = summarise.remote(fasta="in.fa", min_length=30)
"""

from bridges.__version__ import __version__
from bridges.core import (
    File,
    Files,
    Image,
    Job,
    coerce,
    function,
    output_dir,
)

__all__ = [
    "ArgumentError",
    "File",
    "Files",
    "Image",
    "Job",
    "JobFailed",
    "Run",
    "call",
    "coerce",
    "configure",
    "function",
    "get_run",
    "output_dir",
    "recent_runs",
]

# bridges.api reaches for docker, the run store and the working directory, none
# of which belong in a container -- and this package is imported inside every
# one of them. So the host-side names are resolved on first access instead of
# at import, and only the module a name actually lives in gets imported. PEP 562.
_LAZY = {
    "ArgumentError": "api",
    "JobFailed": "api",
    "Run": "api",
    "call": "api",
    "get_run": "api",
    "recent_runs": "api",
    "configure": "config",
}


def __getattr__(name: str):
    module = _LAZY.get(name)
    if module is not None:
        import importlib

        return getattr(importlib.import_module(f"bridges.{module}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list:
    return sorted(__all__)
