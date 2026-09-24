"""Compare sequences by k-mer composition.

An example job. It exercises the whole parameter surface -- several files, a
number, a choice and a flag -- so `bridges show examples.kmer_profile:kmer_profile`
prints one of every input kind. Each one comes from the signature; nothing is
declared twice.
"""

from typing import Literal

import bridges

# No pip_install at all: this job needs only the standard library, so its image
# is the base and nothing else. Smaller spec, faster build, and the Dockerfile
# stays a dependency bundle.
kmer_image = bridges.Image(base="python:3.10-slim")


@bridges.function(
    image=kmer_image,
    timeout=600,
    name="K-mer Profile",
    description="Compare sequences across FASTA files by k-mer composition.",
)
def kmer_profile(
    fastas: bridges.Files,
    k: int = 3,
    metric: Literal["cosine", "jaccard"] = "cosine",
    min_similarity: float = 0.0,
    write_matrix: bool = True,
):
    """Score every pair of sequences by how similarly they use short k-mers."""
    import itertools
    import math
    from collections import Counter

    out = bridges.output_dir()

    def read_fasta(path):
        sequences, name, buf = {}, None, []
        for line in path.read_text().splitlines():
            if line.startswith(">"):
                if name:
                    sequences[name] = "".join(buf)
                name, buf = line[1:].split()[0], []
            elif line.strip():
                buf.append(line.strip().upper())
        if name:
            sequences[name] = "".join(buf)
        return sequences

    # Sequences are labelled by file as well as by id, since two files may
    # legitimately use the same sequence name.
    profiles = {}
    for path in fastas:
        for seq_id, seq in read_fasta(path).items():
            if len(seq) < k:
                print(f"[kmer] skipped {seq_id}: {len(seq)} residues < k={k}")
                continue
            label = f"{path.stem}:{seq_id}"
            profiles[label] = Counter(seq[i : i + k] for i in range(len(seq) - k + 1))
            print(
                f"[kmer] {label}: {len(seq)} residues, "
                f"{len(profiles[label])} distinct {k}-mers"
            )

    if len(profiles) < 2:
        print(f"[kmer] found {len(profiles)} sequence(s); need two to compare")
        return {"sequences": len(profiles), "k": k, "metric": metric, "pairs": []}

    def cosine(a, b):
        """Counts as vectors: sensitive to how often each k-mer appears."""
        dot = sum(a[key] * b[key] for key in a.keys() & b.keys())
        norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(
            sum(v * v for v in b.values())
        )
        return dot / norm if norm else 0.0

    def jaccard(a, b):
        """Sets as vocabularies: sensitive only to which k-mers occur at all."""
        union = a.keys() | b.keys()
        return len(a.keys() & b.keys()) / len(union) if union else 0.0

    score = cosine if metric == "cosine" else jaccard
    labels = sorted(profiles)

    matrix = {a: dict.fromkeys(labels, 1.0) for a in labels}
    pairs = []
    for a, b in itertools.combinations(labels, 2):
        value = round(score(profiles[a], profiles[b]), 4)
        matrix[a][b] = matrix[b][a] = value
        if value >= min_similarity:
            pairs.append({"a": a, "b": b, "similarity": value})

    pairs.sort(key=lambda p: p["similarity"], reverse=True)
    print(
        f"[kmer] {len(pairs)} of {len(labels) * (len(labels) - 1) // 2} pair(s) "
        f"scored >= {min_similarity} by {metric}"
    )
    for pair in pairs[:10]:
        print(f"[kmer] {pair['similarity']:.4f}  {pair['a']}  {pair['b']}")

    # Files written here land in runs/<id>/outputs/ on the host as the job
    # writes them -- there is no copy-back step.
    if write_matrix:
        header = "\t".join(["", *labels])
        rows = [
            "\t".join([a, *(f"{matrix[a][b]:.4f}" for b in labels)]) for a in labels
        ]
        (out / f"{metric}_matrix.tsv").write_text("\n".join([header, *rows]) + "\n")
        print(f"[kmer] wrote {metric}_matrix.tsv")

    return {"sequences": len(profiles), "k": k, "metric": metric, "pairs": pairs}
