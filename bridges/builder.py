"""Build job images on first use, keyed by a hash of the Dockerfile."""

from __future__ import annotations

import subprocess
from typing import Callable

from bridges.core import Image


def image_exists(tag: str) -> bool:
    return subprocess.run(
        ["docker", "image", "inspect", tag],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def build(image: Image, on_log: Callable[[str], None]) -> None:
    """Build the image unless its tag already exists, passing each line to on_log.

    The Dockerfile is piped in on stdin with no build context: it never COPYs
    anything, because the code is bind-mounted at run time instead.
    """
    tag = image.tag
    if image_exists(tag):
        on_log(f"[bridges] image {tag} already built, reusing")
        return

    on_log(f"[bridges] building image {tag}")
    proc = subprocess.Popen(
        ["docker", "build", "-t", tag, "-"],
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
