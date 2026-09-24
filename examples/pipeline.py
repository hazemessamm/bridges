"""Chaining jobs from a script -- the thing the command line cannot do.

    python -m examples.pipeline a.fa b.fa c.fa

Each step is an ordinary container run; the decisions between them are ordinary
Python. `bridges run` executes one job with fixed arguments, so branching on
what a job returned, or feeding one job's answer into the next, has to happen
out here.

This is a *driver*, not a job. It runs on the host and launches containers. A
decorated function cannot do this from inside its own container: there is no
docker socket in there, and bridges.api reaches for paths that only exist on
the host. Compose jobs from a script like this one, not from inside a job.
"""

import sys
from pathlib import Path

import bridges
from examples.fasta_stats import fasta_stats
from examples.kmer_profile import kmer_profile


def survey(paths, min_length: int = 20, k: int = 3) -> dict:
    """Stat each file, drop the ones with nothing usable, compare what is left."""
    usable = []

    for path in paths:
        # The simple form: hand it arguments, get the return value back. A run
        # that fails raises rather than returning something falsy, so one bad
        # input does not quietly skew the comparison.
        try:
            stats = fasta_stats.remote(fasta=path, min_length=min_length)
        except bridges.JobFailed as exc:
            print(f"  {path.name}: run {exc.run_id} failed, skipping")
            continue

        if not stats:
            print(f"  {path.name}: nothing at least {min_length} residues, skipping")
            continue

        longest, detail = max(stats.items(), key=lambda kv: kv[1]["length"])
        print(f"  {path.name}: {len(stats)} sequence(s), longest {longest} "
              f"at {detail['length']}")
        usable.append(path)

    if len(usable) < 2:
        print(f"\n[pipeline] {len(usable)} usable file(s); need two to compare")
        return {"compared": 0, "matrix": None}

    # The complete form, because this step's real output is a file and only the
    # Run knows where it landed on the host.
    print(f"\n[pipeline] comparing {len(usable)} file(s) at k={k}")
    run = bridges.call(kmer_profile, {"fastas": usable, "k": k}, check=True)

    matrix = next((p for p in run.outputs if p.name.endswith("_matrix.tsv")), None)
    top = run.result["pairs"][:3]

    print(f"[pipeline] run {run.run_id} wrote {matrix}")
    for pair in top:
        print(f"[pipeline]   {pair['similarity']:.4f}  {pair['a']}  {pair['b']}")

    return {
        "compared": run.result["sequences"],
        "matrix": str(matrix) if matrix else None,
        "closest": top,
        "run_id": run.run_id,
    }


def main(argv: list) -> int:
    paths = [Path(a) for a in argv] or sorted(Path.cwd().glob("*.fa"))
    missing = [p for p in paths if not p.is_file()]
    if missing:
        print("no such file: " + ", ".join(str(p) for p in missing))
        return 1
    if not paths:
        print(f"usage: python -m examples.pipeline FILE [FILE ...]\n"
              f"(no .fa files found in {Path.cwd()})")
        return 1

    print(f"[pipeline] surveying {len(paths)} file(s)")
    summary = survey(paths)
    return 0 if summary["compared"] else 1


# Guarded, and it matters more than usual here: importing this module must not
# launch containers. Nothing discovers job modules any more, but a driver that
# ran on import would be a trap for anyone who imported it for `survey`.
if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
