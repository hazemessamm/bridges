"""Command line interface.

    bridges run        mypkg.analysis:summarise --fasta in.fa --min-length 20
    bridges show       mypkg.analysis:summarise
    bridges build      mypkg.analysis:summarise
    bridges dockerfile mypkg.analysis:summarise
    bridges logs       <run_id>
    bridges runs
    bridges provenance <run_id>
    bridges mirror     <run_id> --to s3://bucket/runs

A job is named by its ``module:function`` reference; importing the module is
all it takes to find it. `run` streams container output to stdout and exits
non-zero if the job failed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from bridges import api, builder, config, executor, logging_config, mirror


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _boolean(raw: str) -> bool:
    lowered = raw.lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"invalid boolean value: {raw!r}")


def _json(raw: str):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise argparse.ArgumentTypeError(f"invalid JSON value: {raw!r}") from None


def _paths(raw: str) -> list:
    return raw.split(",")


# How each parameter kind is read from its flag; anything else stays a string.
# A value that does not convert is reported by argparse, not as a traceback.
_PARSERS = {
    "integer": int,
    "number": float,
    "boolean": _boolean,
    "json": _json,
    "file": _paths,
    "files": _paths,
}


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
    print(f"  cpus    {job.cpus or 'no limit'}")
    print(f"  memory  {job.memory or 'no limit'}")
    print(f"  timeout {job.timeout}s")
    print("  inputs:")
    for p in job.params:
        req = "required" if p["required"] else f"default={p['default']!r}"
        print(f"    {_flag(p['name']):<24} {p['kind']:<8} {req}")


def cmd_build(args) -> None:
    try:
        builder.build(_load(args.ref).image, on_log=print)
    except RuntimeError as exc:
        sys.exit(str(exc))


def cmd_dockerfile(args) -> None:
    """Print the Dockerfile a job's image spec generates; it is not saved anywhere."""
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
    # Older runs stored a GPU type under "gpu", and had no cpus or memory limits.
    field("gpus", resources.get("num_gpus") or resources.get("gpu") or "none")
    field("cpus", resources.get("cpus") or "no limit")
    field("memory", resources.get("memory") or "no limit")
    field("timeout", f"{resources['timeout']}s")
    print("\n  Dockerfile:")
    for line in image["dockerfile"].splitlines():
        print(f"    {line}")


def cmd_logs(args) -> None:
    run = api.get_run(args.run_id)
    if run is None:
        sys.exit(f"no such run: {args.run_id}")
    print(run.log, end="")


def cmd_mirror(args) -> None:
    base = args.to or config.mirror_url()
    if not base:
        sys.exit("nowhere to mirror to: pass --to URL, or set --mirror or BRIDGES_MIRROR")
    if api.get_run(args.run_id) is None:
        sys.exit(f"no such run: {args.run_id}")
    if not mirror.push(args.run_id, base, on_log=lambda line: print(f"[bridges] {line}")):
        sys.exit(1)
    print(f"[bridges] mirrored: {mirror.target(base, args.run_id)}")


def cmd_runs(args) -> None:
    runs = api.recent_runs(args.limit)
    if not runs:
        print(f"no runs in {config.runs_dir()}")
        return
    for run in runs:
        when = datetime.fromtimestamp(run.created_at).strftime("%Y-%m-%d %H:%M")
        took = f"{run.duration:5.1f}s" if run.duration is not None else "     -"
        print(f"{run.run_id}  {when}  {took}  {run.status:<10} {run.job_ref}")


def cmd_run(args, extra: list) -> None:
    job = _load(args.ref)

    parser = argparse.ArgumentParser(prog=f"bridges run {job.ref}", add_help=False)
    for p in job.params:
        parser.add_argument(_flag(p["name"]), dest=p["name"], default=None,
                            type=_PARSERS.get(p["kind"], str))
    parsed = vars(parser.parse_args(extra))

    # Flags left out stay None, so stage() can fill in defaults and report
    # missing required ones.
    values = {name: value for name, value in parsed.items() if value is not None}

    try:
        run_id, arguments, from_cache = api.stage(job, values, cache=args.cache)
    except api.ArgumentError as exc:
        # Name the flag the user would type, not the parameter behind it.
        sys.exit(exc.render(_flag(exc.param)))
    except (ValueError, FileNotFoundError, TypeError, RuntimeError) as exc:
        sys.exit(str(exc))

    if from_cache:
        created = datetime.fromtimestamp(api.get_run(run_id).created_at)
        print(f"[bridges] cached: run {run_id} from {created:%Y-%m-%d %H:%M}")
    else:
        print(f"[bridges] run {run_id}")
        executor.run_sync(job, arguments, run_id=run_id, echo=True)

    run = api.get_run(run_id)
    result_path = run.directory / "result.json"
    if result_path.exists():
        print("\n[bridges] result:")
        print(result_path.read_text())

    outputs = run.outputs
    for path in outputs:
        print(f"[bridges] output: {path} ({path.stat().st_size} bytes)")
    if not outputs:
        print("[bridges] no output files were written")
    # A failed copy already said so in the log as it happened.
    if run.mirror and not run.mirror_error:
        print(f"[bridges] mirrored: {run.mirror}")

    sys.exit(0 if run.ok else 1)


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
    parser.add_argument("--mirror", metavar="URL",
                        help="copy each finished run here: s3://, gs://, hf://, "
                             "or a path (env: BRIDGES_MIRROR)")

    parser.add_argument("--cache", action="store_true")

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

    p_mirror = sub.add_parser("mirror", help="copy a past run to a mirror")
    p_mirror.add_argument("run_id")
    p_mirror.add_argument("--to", metavar="URL",
                          help="destination; defaults to --mirror / BRIDGES_MIRROR")
    p_mirror.set_defaults(handler=cmd_mirror)

    p_runs = sub.add_parser("runs", help="list recent runs")
    p_runs.add_argument("-n", "--limit", type=int, default=20)
    p_runs.set_defaults(handler=cmd_runs)

    args, extra = parser.parse_known_args()

    logging_config.setup(default="WARNING")
    config.configure(runs=args.runs, mount=args.mount, mirror=args.mirror)

    if args.command == "run":
        cmd_run(args, extra)
    elif extra:
        sys.exit(f"unexpected arguments: {' '.join(extra)}")
    else:
        args.handler(args)


if __name__ == "__main__":
    main()
