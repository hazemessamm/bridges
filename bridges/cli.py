"""Command line interface.

    bridges run        mypkg.analysis:summarise --fasta in.fa --min-length 20
    bridges show       mypkg.analysis:summarise
    bridges build      mypkg.analysis:summarise
    bridges dockerfile mypkg.analysis:summarise
    bridges logs       <run_id>
    bridges runs
    bridges provenance <run_id>

A job is named by an explicit ``module:function`` reference. Importing that
module is all it takes -- the decorator attaches the spec to the function -- so
there is nothing to discover and no project layout to conform to.

`run` executes in the calling process and streams container output to stdout,
so it behaves like running the script directly, and exits non-zero if the job
failed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from bridges import api, builder, config, executor, logging_config, store
from bridges.core import coerce


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _load(ref: str):
    """Resolve a module:function reference, reporting failures as CLI errors."""
    try:
        return api.load(ref)
    except ImportError as exc:
        sys.exit(f"cannot import {ref.split(':', 1)[0]}: {exc}")
    except (ValueError, AttributeError, TypeError) as exc:
        sys.exit(str(exc))


def cmd_show(args) -> None:
    job = _load(args.ref)
    print(f"{job.name}  ({job.ref})")
    print(f"  image   {job.image.tag}")
    if job.image.platform:
        print(f"  platform {job.image.platform}")
    print(f"  gpus    {job.num_gpus or 'none'}")
    print(f"  timeout {job.timeout}s")
    print("  inputs:")
    for p in job.params:
        req = "required" if p["required"] else f"default={p['default']!r}"
        print(f"    {_flag(p['name']):<24} {p['kind']:<8} {req}")


def cmd_build(args) -> None:
    builder.build(_load(args.ref).image)


def cmd_dockerfile(args) -> None:
    """The Dockerfile a job's image spec generates. It exists nowhere else."""
    print(_load(args.ref).image.dockerfile(), end="")


def cmd_provenance(args) -> None:
    run = api.get_run(args.run_id)
    if run is None:
        sys.exit(f"no such run: {args.run_id}")

    record = run.provenance
    if record is None:
        sys.exit(f"run {args.run_id} predates provenance being recorded")

    if args.json:
        print(json.dumps(record, indent=2))
        return

    image, code = record["image"], record["code"]
    git = code.get("git")

    def field(label: str, value) -> None:
        print(f"  {label:<10} {value}")

    print(f"run {run.run_id}  {record['job_ref']}")
    field("bridges", record["bridges_version"])
    field("image", image["tag"])
    field("base", image["base"])
    if image["platform"]:
        field("platform", image["platform"])
    field("code", code["mount_root"])
    if git:
        dirty = ", dirty" if git["dirty"] else ""
        field("commit", f"{git['sha'][:12]} ({git['branch']}{dirty})")
        for path in git.get("dirty_paths", []):
            print(f"               ~ {path}")
    else:
        field("commit", "not a git checkout")
    resources = record["resources"]
    # Runs recorded before the rename stored a GPU type under "gpu".
    field("gpus", resources.get("num_gpus") or resources.get("gpu") or "none")
    field("timeout", f"{resources['timeout']}s")
    print("\n  Dockerfile:")
    for line in image["dockerfile"].splitlines():
        print(f"    {line}")


def cmd_logs(args) -> None:
    print(store.read_log(args.run_id), end="")


def cmd_runs(args) -> None:
    runs = api.recent_runs(args.limit)
    if not runs:
        print(f"no runs in {store.default().runs_dir}")
        return
    for run in runs:
        when = datetime.fromtimestamp(run.created_at).strftime("%Y-%m-%d %H:%M")
        took = f"{run.duration:5.1f}s" if run.duration is not None else "     -"
        print(f"{run.run_id}  {when}  {took}  {run.status:<10} {run.job_ref}")


def cmd_run(args, extra: list) -> None:
    job = _load(args.ref)

    parser = argparse.ArgumentParser(prog=f"bridges run {job.ref}", add_help=False)
    for p in job.params:
        parser.add_argument(_flag(p["name"]), dest=p["name"], default=None)
    parsed = vars(parser.parse_args(extra))

    # Turn flag strings into Python values, then hand them to the same staging
    # path bridges.api uses -- which validates before creating a run directory,
    # so a bad argument leaves nothing behind.
    values = {}
    for p in job.params:
        raw = parsed.get(p["name"])
        if raw is None:
            continue
        values[p["name"]] = (
            raw.split(",") if p["kind"] in ("file", "files")
            else coerce(raw, p["kind"])
        )

    try:
        run_id, arguments = api.stage(job, values)
    except api.ArgumentError as exc:
        # Name the flag the user would type, not the parameter behind it.
        sys.exit(exc.render(_flag(exc.param)))
    except (ValueError, FileNotFoundError, TypeError) as exc:
        sys.exit(str(exc))

    print(f"[bridges] run {run_id}")
    executor.run_sync(job, arguments, run_id=run_id, echo=True)

    record = store.get(run_id)
    run_dir = store.run_dir(run_id)
    result_path = run_dir / "result.json"
    if result_path.exists():
        print("\n[bridges] result:")
        print(result_path.read_text())

    written = store.artifacts(run_id)
    for artifact in written:
        path = run_dir / "outputs" / artifact["name"]
        print(f"[bridges] output: {path} ({artifact['size']} bytes)")
    if not written:
        print("[bridges] no output files were written")

    sys.exit(0 if record["status"] == "succeeded" else 1)


def main() -> None:
    # Installed as a console script, sys.path[0] is the script's directory
    # rather than the working directory, so a project's own modules would not
    # import. Running as `python -m bridges.cli` already puts cwd on the path.
    cwd = str(Path.cwd())
    if cwd not in sys.path and "" not in sys.path:
        sys.path.insert(0, cwd)

    parser = argparse.ArgumentParser(
        prog="bridges",
        description="Run a decorated function inside a container.",
    )
    # Global, and deliberately before the subcommand: a job's own flags are
    # parsed separately, so `--runs` here can never shadow a job parameter.
    parser.add_argument("--runs", metavar="DIR",
                        help="where run directories are written (env: BRIDGES_RUNS)")
    parser.add_argument("--mount", metavar="DIR",
                        help="directory to mount at /app (env: BRIDGES_MOUNT)")

    sub = parser.add_subparsers(dest="command", required=True)

    for name, handler, help_text in [
        ("show", cmd_show, "show a job's image and inputs"),
        ("build", cmd_build, "build a job's image without running it"),
        ("dockerfile", cmd_dockerfile, "print the Dockerfile a job's image generates"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("ref", help="module:function")
        p.set_defaults(handler=handler)

    # No handler: run is the one command that also takes the job's own flags,
    # so it is dispatched by name below.
    p_run = sub.add_parser("run", help="run a job")
    p_run.add_argument("ref", help="module:function")

    p_logs = sub.add_parser("logs", help="print a run's log")
    p_logs.add_argument("run_id")
    p_logs.set_defaults(handler=cmd_logs)

    p_prov = sub.add_parser("provenance", help="what a past run ran in")
    p_prov.add_argument("run_id")
    p_prov.add_argument("--json", action="store_true", help="raw record")
    p_prov.set_defaults(handler=cmd_provenance)

    p_runs = sub.add_parser("runs", help="list recent runs")
    p_runs.add_argument("-n", "--limit", type=int, default=20)
    p_runs.set_defaults(handler=cmd_runs)

    args, extra = parser.parse_known_args()

    logging_config.setup(default="WARNING")
    config.configure(runs=args.runs, mount=args.mount)
    store.init()

    if args.command == "run":
        cmd_run(args, extra)
    elif extra:
        sys.exit(f"unexpected arguments: {' '.join(extra)}")
    else:
        args.handler(args)


if __name__ == "__main__":
    main()
