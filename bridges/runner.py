"""Container entrypoint: import a job module, call the function, write results.

Invoked as:  python -m bridges.runner <module>:<function>

The repo is bind-mounted at /app and the run directory at /io, so nothing is
serialized across the boundary except JSON arguments.
"""

from __future__ import annotations

import importlib
import json
import sys
import traceback

from bridges.core import io_root

IO = io_root()


def _materialize(arguments: dict, params: list) -> dict:
    """Turn JSON arguments into Python ones: file paths become Paths under /io."""
    kinds = {p["name"]: p["kind"] for p in params}
    kwargs = {}
    for name, value in arguments.items():
        kind = kinds.get(name)
        if value is None:
            kwargs[name] = None
        elif kind == "file":
            kwargs[name] = IO / value
        elif kind == "files":
            kwargs[name] = [IO / v for v in value]
        else:
            kwargs[name] = value
    return kwargs


def main() -> int:
    # The image's Python, not the host's: bridges arrives by bind mount, so
    # requires-python never checks it, and a 3.9 image would otherwise fail
    # inside core.py with no hint why.
    if sys.version_info < (3, 10):
        message = ("bridges needs Python 3.10+ in the image; "
                   f"this one has {sys.version.split()[0]}")
        print(message, file=sys.stderr)
        (IO / "error.txt").write_text(message + "\n")
        return 1

    module_name, fn_name = sys.argv[1].split(":")
    call = json.loads((IO / "call.json").read_text())

    fn = importlib.import_module(module_name)
    for part in fn_name.split("."):
        fn = getattr(fn, part)

    kwargs = _materialize(call["arguments"], call["params"])

    try:
        result = fn(**kwargs)
    except Exception:
        traceback.print_exc()
        (IO / "error.txt").write_text(traceback.format_exc())
        return 1

    (IO / "result.json").write_text(json.dumps(result, indent=2, default=str))
    print("\n[bridges] job finished successfully")
    return 0


if __name__ == "__main__":
    sys.exit(main())
