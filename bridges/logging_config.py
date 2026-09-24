"""Logging setup for the control plane.

Three kinds of output in this codebase, deliberately kept apart:

  1. Platform events (image builds, container lifecycle, failures) -> logging,
     on stderr. This module configures that.
  2. Output captured from a job's container -> the run's log.txt, and from
     there the web UI. Those lines are data produced by another process, not
     log records of ours, so they are not reformatted or levelled.
  3. CLI display output (job listings, results) -> print, on stdout, so it
     stays pipeable and is not mixed with diagnostics.
"""

from __future__ import annotations

import logging
import os
import sys

LOGGER_NAME = "bridges"


def setup(level: str | None = None, default: str = "INFO") -> logging.Logger:
    """Configure the 'bridges' logger. Safe to call more than once.

    ``default`` is the level when BRIDGES_LOG_LEVEL is unset. The CLI passes
    WARNING because it already streams every event to stdout; logging them to
    stderr as well would print each line twice. The server passes INFO, since
    nothing else reports what it is doing.
    """
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger

    level = (level or os.environ.get("BRIDGES_LOG_LEVEL", default)).upper()

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False        # don't double-log through uvicorn's root
    return logger


def get(name: str) -> logging.Logger:
    """Logger for a module, e.g. get(__name__) -> 'bridges.executor'."""
    return logging.getLogger(name if name.startswith(LOGGER_NAME) else f"{LOGGER_NAME}.{name}")
