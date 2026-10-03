"""Container entrypoint: import a job module, call the function, write results.

Invoked as:  python -m bridges.runner <module>:<function>

The repo is bind-mounted at /app and the run directory at /io, so nothing is
serialized across the boundary except JSON arguments.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import traceback
from pathlib import Path

IO = Path(os.environ.get("BRIDGES_IO", "/io"))


def _materialize(payload: dict, params: list) -> dict:
    """Turn JSON argument values into real Python arguments.

    File-typed parameters arrive as paths relative to the run directory and
    become Path objects under /io.
    """
    kinds = {p["name"]: p["kind"] for p in params}
    kwargs = {}
    for name, value in payload.items():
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


def check_version() -> int | None:
    # The image's Python, not the host's: bridges arrives by bind mount, so
    # requires-python never sees it. Without this a 3.9 image fails on
    # eval_str inside core.py, which says nothing about why.
    if sys.version_info < (3, 10):
        message = (f"bridges needs Python 3.10+ in the image; "
                    f"this one has {sys.version.split()[0]}")
        print(message, file=sys.stderr)
        (IO / "error.txt").write_text(message + "\n")
        return 1
    


def main() -> int:
    if check_version() is not None:
        return 1

    ref = sys.argv[1]
    module_name, fn_name = ref.split(":")

    spec = json.loads((IO / "call.json").read_text())
    module = importlib.import_module(module_name)

    fn = module
    for part in fn_name.split("."):
        fn = getattr(fn, part)

    kwargs = _materialize(spec["arguments"], spec["params"])

    (IO / "outputs").mkdir(parents=True, exist_ok=True)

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
