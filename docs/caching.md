# Reusing results (experimental)

Caching is off unless a call turns it on, and the way to turn it on may change.
When a cached call matches an earlier successful run, it returns that run (the
same run id, result and outputs) without starting a container:

```bash
bridges --cache run mypkg.analysis:summarise --fasta in.fa   # --cache goes before run
```

```python
summarise.options(cache=True).remote(fasta="in.fa")
run = bridges.call(summarise, {"fasta": "in.fa"}, cache=True)
```

Two calls match when all of these are the same:

- the job and its image tag, so editing the `Image` spec misses;
- the arguments, with defaults filled in, so leaving one out and passing its
  default are the same call;
- each input file's name and contents, but not where it is;
- every `.py` file under the job's
  [import root](how-it-works.md#which-directory-is-mounted), not just the
  function, so editing a helper misses. Hidden directories and virtualenvs are
  skipped.

Anything else a job reads is invisible to the cache: a data file opened by
path instead of passed as `bridges.File`, a URL, an environment variable, the
clock, an unseeded random number. Turn caching on only for jobs whose result
depends on their arguments alone.

Only successful runs are cached, so a failed call runs again next time, and a
run whose directory you delete stops matching. Only this machine's runs
directory is searched, not the mirror. A file is read for its checksum the
first time and then only when its size or modification time changes, so a
cached call does not reread the whole project every time.

`python -m examples.cache_example` runs a job with caching on. Run it twice:
the second run returns the first run's result without starting a container.
