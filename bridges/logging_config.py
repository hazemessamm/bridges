"""Logging setup for bridges' own events.

Three kinds of output, kept apart:

  1. Platform events (image builds, container lifecycle, failures) -> logging,
     on stderr. This module configures that.
  2. A job's container output -> the run's log.txt, verbatim. Those lines are
     another process's data, not our log records.
  3. CLI display output (listings, results) -> print, on stdout, so it stays
     pipeable.

Modules log with ``logging.getLogger(__name__)``, which puts them under the
"bridges" logger configured here.
"""

from __future__ import annotations

import logging
import os
import sys


def setup(default: str = "INFO") -> logging.Logger:
    """Send the "bridges" logger to stderr. Safe to call more than once.

    ``default`` is the level when BRIDGES_LOG_LEVEL is unset. The CLI passes
    WARNING because it already prints every event to stdout.
    """
    logger = logging.getLogger("bridges")
    if logger.handlers:
        return logger

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(handler)
    logger.setLevel(os.environ.get("BRIDGES_LOG_LEVEL", default).upper())
    # Don't print twice when the host application also logs through the root.
    logger.propagate = False
    return logger
