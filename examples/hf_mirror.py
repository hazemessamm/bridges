"""Mirror runs to a Hugging Face dataset repo, one folder per setting.

    pip install 'pybridges[hf]'
    hf auth login                        # or set HF_TOKEN
    python -m examples.hf_mirror you/kmer-runs examples/sample.fa examples/sample2.fa

Each `bridges.defaults` block sends its runs to its own folder, so the two
settings land side by side in the repo:

    k2/<run_id>/run.json, outputs/cosine_matrix.tsv, ...
    k3/<run_id>/...

The repo is created private if it does not exist yet, since a run's provenance
records local paths and git state.
"""

import sys

from huggingface_hub import HfApi

import bridges
from examples.kmer_profile import kmer_profile


def main(argv: list) -> int:
    if len(argv) < 3:
        print("usage: python -m examples.hf_mirror USER/REPO FASTA FASTA [FASTA ...]")
        return 1
    repo_id, fastas = argv[0], argv[1:]

    api = HfApi()
    repo_url = api.create_repo(repo_id, repo_type="dataset", private=True, exist_ok=True)
    print(f"mirroring to {repo_url}")

    for k in (2, 3):
        with bridges.defaults(mirror=f"hf://datasets/{repo_id}/k{k}"):
            result = kmer_profile.remote(fastas=fastas, k=k)
        print(f"k={k}: compared {result['sequences']} sequences, "
              f"{len(result['pairs'])} pair(s) scored")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
