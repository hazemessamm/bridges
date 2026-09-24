"""Build job images on first use, keyed by a hash of the Dockerfile."""

from __future__ import annotations

import subprocess
from typing import Callable

from bridges import logging_config
from bridges.core import Image

logger = logging_config.get(__name__)


def image_exists(tag: str) -> bool:
    return subprocess.run(
        ["docker", "image", "inspect", tag],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def build(image: Image, on_log: Callable[[str], None] | None = None) -> str:
    """Build the image if its tag is missing. Returns the tag.

    No build context is sent: the Dockerfile never COPYs anything, because the
    repo is bind-mounted at run time instead.
    """
    # on_log tees build output into a run's log.txt; without it, build output
    # is a platform event and goes to the logger.
    if on_log is None:
        on_log = logger.info

    tag = image.tag
    if image_exists(tag):
        on_log(f"[bridges] image {tag} already built, reusing")
        return tag

    on_log(f"[bridges] building image {tag}")
    proc = subprocess.Popen(
        ["docker", "build", "-t", tag, "-f", "-", "."],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    proc.stdin.write(image.dockerfile())
    proc.stdin.close()

    for line in proc.stdout:
        on_log(line.rstrip("\n"))

    if proc.wait() != 0:
        raise RuntimeError(f"docker build failed for {tag}")

    on_log(f"[bridges] built {tag}")
    return tag
