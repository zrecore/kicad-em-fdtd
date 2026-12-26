#!/usr/bin/env python3
# ruff: noqa
"""A stand-in for a GPU's lock command that a test can hold: waits for an exclusive flock on LOCKFILE (held by the
test while "someone else" has the GPU), prints a line on stdout as with_gpu_lock.sh does, logs the command it is
asked to run to LOG, then becomes it (the lock's file stays open, so the run keeps the lock).
filelock.py LOCKFILE LOG CMD..."""

import fcntl
import os
import sys

lockfile, log, cmd = sys.argv[1], sys.argv[2], sys.argv[3:]
fd = os.open(lockfile, os.O_CREAT | os.O_RDWR, 0o644)
fcntl.flock(fd, fcntl.LOCK_EX)
os.set_inheritable(fd, True)
print("filelock: got the lock; running: " + " ".join(cmd), flush=True)
with open(log, "a") as f:
    f.write(" ".join(os.path.basename(c) if i == 0 else c for i, c in enumerate(cmd)) + "\n")
os.execv(cmd[0], cmd)
