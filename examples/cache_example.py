"""Caching, shown on a copy of the fasta_stats job.

Run it twice from the repository root. The second run starts no container and
returns the first run's result:

    python -m examples.cache_example
"""

import bridges

basic_image = bridges.Image(base="python:3.10-slim").pip_install("biopython")


@bridges.function(
    image=basic_image,
    timeout=300,
    name="FASTA Stats",
)
def fasta_stats(fasta: bridges.File, min_length: int = 0):
    """Report per-sequence length and amino acid composition."""
    from collections import Counter

    out = bridges.output_dir()
    sequences, name, buf = {}, None, []

    for line in fasta.read_text().splitlines():
        if line.startswith(">"):
            if name:
                sequences[name] = "".join(buf)
            name, buf = line[1:].split()[0], []
        elif line.strip():
            buf.append(line.strip())
    if name:
        sequences[name] = "".join(buf)

    report, rows, skipped = {}, [], []
    for seq_id, seq in sequences.items():
        if len(seq) < min_length:
            skipped.append((seq_id, len(seq)))
            continue
        composition = Counter(seq)
        report[seq_id] = {
            "length": len(seq),
            "most_common": composition.most_common(3),
        }
        rows.append(f"{seq_id}\t{len(seq)}")
        print(f"[stats] {seq_id}: {len(seq)} residues")

    # Report skipped sequences, so a short output file is explained in the log.
    for seq_id, length in skipped:
        print(f"[stats] skipped {seq_id}: {length} residues < min_length={min_length}")
    print(f"[stats] {len(rows)} of {len(sequences)} sequence(s) passed the filter")

    (out / "lengths.tsv").write_text("\n".join(["sequence_id\tlength", *rows]) + "\n")
    return report


if __name__ == "__main__":
    output = fasta_stats.options(cache=True).remote(fasta="examples/sample.fa", min_length=3)
    print(output)
