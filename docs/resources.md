# Resources

```python
@bridges.function(image=image, num_gpus=1, cpus=4, memory="16g", timeout=3600)
```

## CPU and memory

`cpus` and `memory` take what `docker run --cpus` and `--memory` take, and
leaving one out means no limit. Limits apply when the container starts, so
changing one does not rebuild the image. Each run records the limits it had, in
[`bridges provenance`](how-it-works.md#every-run-records-what-it-ran-in).

## GPUs

`num_gpus` leases that many devices from the ones listed in `BRIDGES_GPUS`,
with one lock file per device, so runs in separate processes never share a GPU.
**If `BRIDGES_GPUS` is unset, a job that asks for GPUs still runs, on CPU.** It
does not fail. The run's log says `no GPUs configured (BRIDGES_GPUS), running
on CPU`. Asking for more GPUs than are listed, or than are free at that moment,
fails the run instead of waiting.

## When a job is killed

A job that is killed gets no chance to report anything, so Bridges says why
instead. The run fails with exit code 137 and an error of `ran out of memory
(limit 16g)`, `timed out after 3600s`, or `killed from outside bridges, e.g. by
docker kill`, which is also what `JobFailed` shows. Docker does not always
confirm an out-of-memory kill, so with a memory limit set, an unconfirmed kill
reads `ran out of memory (limit 16g), or was stopped by docker kill`.

## Leftover containers

Each container is removed once its run is recorded. If Bridges itself is
killed mid-run, the container is left behind;
`docker rm $(docker ps -aq --filter name=bridges-)` clears them.
