"""An append-only record of every decision the coordinator makes: who asked for what, and the answer."""

import json
import os
import time

from . import config

MAX_BYTES = 10 * 1024 * 1024
# How much of a worker's failure reason a "job_failed" line keeps (the job's own reason keeps 300): a worker
# puts what must reach this record, such as the name of a failed run's output file, inside it.
REASON_CHARS = 200


def _file():
    return config.home() / "audit.log"


def record(identity, action, allowed, job=None, reason=""):
    path = _file()
    config.ensure_home()
    try:
        if path.stat().st_size > MAX_BYTES:
            os.replace(str(path), str(path) + ".1")
    except OSError:
        pass
    line = {
        "t": round(time.time(), 3),
        "who": "{}:{}".format(*identity) if identity else None,
        "action": action,
        "allowed": bool(allowed),
        "job": job,
        "reason": reason,
    }
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(line) + "\n")
