"""The in-process GPU pool executor.py used before lock-file leases.

Superseded by executor._lease_gpus. A queue.Queue only coordinates threads
inside one process, so every gunicorn worker -- or every `bridges run` in its
own terminal -- built a full pool from BRIDGES_GPUS and could lease the same
device as another. It also leased one GPU at most, from a ``gpu`` field that
was only ever tested for truthiness.

Kept as it stood. The lease and release blocks lived inside _execute and are
not runnable on their own.
"""

import os
import queue

_GPU_POOL: queue.Queue = queue.Queue()
for _idx in os.environ.get("BRIDGES_GPUS", "").split(","):
    if _idx.strip():
        _GPU_POOL.put(_idx.strip())


# In _execute, after builder.build():
#
#     if job.gpu and not _GPU_POOL.empty():
#         gpu_index = _GPU_POOL.get()
#         event(f"leased GPU {gpu_index}")
#     elif job.gpu:
#         event("no GPU available in pool, running on CPU")
#
# and in its finally clause:
#
#     if gpu_index is not None:
#         _GPU_POOL.put(gpu_index)
