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
