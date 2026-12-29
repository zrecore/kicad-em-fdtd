"""Free disk space for the farm: one floor, and one way to read it (the 2026-12-28 resource audit, 3.3 and
3.4: nothing checked free space before a file was received or a job started, and the farm folder is on the
boot disk by default)."""

import os
import shutil

GIB = 1 << 30
# What a farm machine keeps free on a disk it writes to: a received file, a job's folder or the job store may
# not take a disk below it. 2 GiB, as `agent doctor` has asked of the work folder since 2026-11-26 (macOS
# needs some free space on its boot volume to keep working; the farm folder is on it by default).
MIN_FREE_BYTES = 2 * GIB
# What a job that writes checkpoints adds on top (the doctor's figure, docs/farm.md "Pausing and resuming").
CHECKPOINT_RESERVE_BYTES = 2 * GIB
# agent.log is rotated above this size: at `agent start`, and by the worker while it writes it (10 MiB).
LOG_ROTATE_BYTES = 10 * 1024 * 1024


def worker_floor(result_bytes, checkpoints=True, input_bytes=0):
    """The free bytes a worker's work folder needs before it takes a job: MIN_FREE_BYTES kept free, room for
    the input (`input_bytes`: the job's own, or the largest the worker accepts), the results at the worker's
    limit (`result_bytes`) and, when its jobs write checkpoints, CHECKPOINT_RESERVE_BYTES. The worker's
    per-job check, its heartbeats and `agent doctor` use this one figure, so the doctor never passes a disk on
    which every job would be handed back, and a heartbeat never offers a device a job would be handed back
    from."""
    reserve = CHECKPOINT_RESERVE_BYTES if checkpoints else 0
    return MIN_FREE_BYTES + int(input_bytes) + int(result_bytes) + reserve


def free_bytes(path):
    """Bytes free on the disk that holds `path` (or its nearest existing parent folder), or None when it
    cannot be read: a check that cannot tell must not refuse."""
    p = os.path.abspath(str(path))
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def gib(n):
    """`n` bytes as text in GiB with one decimal, for a reason a person reads."""
    return f"{n / GIB:.1f} GiB"


def tree_bytes(root, skip_suffix=None):
    """The bytes of the regular files under `root` (0 when it does not exist), without following links, less
    the files whose names end in `skip_suffix` (e.g. ".part": a transfer still arriving)."""
    total = 0
    stack = [str(root)]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False) and not (skip_suffix and e.name.endswith(skip_suffix)):
                    total += e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total
