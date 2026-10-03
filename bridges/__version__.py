"""The version of bridges, and the only place it is written down.

pyproject.toml reads it at build time, so the package metadata and the code
cannot disagree. Standard library only: like core.py, this is imported inside
every container.
"""

__version__ = "0.1.0"
