"""Jobs for the integration tests: standard library only, on the plain base image."""

import bridges

image = bridges.Image(base="python:3.10-slim")


@bridges.function(image=image, timeout=120)
def word_count(text: bridges.File, top: int = 2):
    from collections import Counter

    counts = Counter(text.read_text().split())
    (bridges.output_dir() / "counts.txt").write_text(
        "".join(f"{word}\t{n}\n" for word, n in counts.most_common())
    )
    print(f"counted {sum(counts.values())} words")
    return dict(counts.most_common(top))


@bridges.function(image=image, timeout=120)
def explode(reason: str = "boom"):
    raise ValueError(reason)


@bridges.function(image=image, timeout=120, cpus=0.5, memory="256m")
def limits():
    """Read back the limits the kernel was given for this container."""
    from pathlib import Path

    cgroup = Path("/sys/fs/cgroup")
    return {
        "cpu.max": (cgroup / "cpu.max").read_text().strip(),
        "memory.max": (cgroup / "memory.max").read_text().strip(),
    }


@bridges.function(image=image, timeout=120, memory="64m")
def hog():
    """Allocate far more than the limit, so the kernel kills it."""
    held = bytearray(512 * 1024 * 1024)
    return len(held)


@bridges.function(image=image, timeout=5)
def slow(seconds: int = 60):
    """Sleep past the timeout, so bridges kills it. Or `docker kill` it first."""
    import time

    time.sleep(seconds)
