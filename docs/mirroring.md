# Copying runs somewhere else

Runs are written to a local directory, because that is what the container
writes into. To keep a copy elsewhere -- S3, GCS, Azure, a Hugging Face repo, a
network drive -- give Bridges an [fsspec](https://filesystem-spec.readthedocs.io)
URL, and each run is copied there once its container exits:

```bash
pip install 'pybridges[s3] @ git+https://github.com/hazemessamm/bridges'   # or [gcs], [azure], [hf]
bridges --mirror s3://my-bucket/runs run mypkg.train:main --epochs 3
bridges mirror <run_id> --to s3://my-bucket/runs  # copy, or retry, one run
```

```python
bridges.configure(mirror="s3://my-bucket/runs")                 # every run here
train.options(mirror="hf://datasets/me/exp").remote(epochs=3)    # one call
run = bridges.call(train, {"epochs": 3}, mirror="gs://lab/runs") # one call
run.mirror        # 'gs://lab/runs/3f9a1c2e7b10'
run.mirror_error  # None, or why the copy failed
```

To send different groups of runs to different places, use a block. It applies
to every run started inside it and restores the previous setting on exit:

```python
with bridges.defaults(mirror="hf://datasets/me/ablation-a/runs"):
    train.remote(lr=1e-3)
    evaluate.remote()

with bridges.defaults(mirror="hf://datasets/me/ablation-b/runs"):
    train.remote(lr=1e-4)
    evaluate.remote()
```

`examples/hf_mirror.py` is a runnable version of this, against a Hugging Face
dataset repo.

The narrowest setting wins: a per-call `mirror`, then a `defaults()` block,
then `configure()` or `--mirror`, then `BRIDGES_MIRROR`. Per-call settings go
through `fn.options(...)` rather than `fn.remote(...)` because every keyword
`remote()` takes belongs to the job.

- The whole run directory is copied, in the same layout: `<url>/<run_id>/`.
  `run.json` goes last, so a copy that has one is complete.
- The copy is made on the host, with the host's own credentials (`~/.aws`,
  gcloud's application default credentials, `HF_TOKEN`). Nothing is installed
  in the image and no credentials enter the container. Backend options such as
  a custom endpoint come from fsspec's own environment variables, e.g.
  `FSSPEC_S3_ENDPOINT_URL`.
- A failed copy does not fail the run. It is logged and recorded as
  `mirror_error`, and `bridges mirror <run_id>` retries it.
- Failed runs are copied too: their log and error are what you want when you
  are not on the machine they ran on.
