"""How provenance.py found the bridges version before bridges/__version__.py.

Superseded when the distribution was renamed to pybridges. ``version()`` takes
the distribution name, not the import name, so after the rename this raised
PackageNotFoundError, the bare except swallowed it, and every provenance.json
said "unknown" -- or, with UNC's unrelated ``bridges`` package installed, its
version instead of ours.

Even with the name fixed it was a second source of truth: an editable install
records the version at install time, so bumping it without reinstalling made
provenance report the old one. Reading ``bridges.__version__`` has neither
problem, and works from a source tree that was never installed.

Kept as it stood.
"""


def _bridges_version() -> str:
    try:
        from importlib.metadata import version

        return version("bridges")
    except Exception:
        # Running from a source tree that was never installed.
        return "unknown"
