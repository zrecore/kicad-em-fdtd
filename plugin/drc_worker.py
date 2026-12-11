"""Runs KiCad's checks on a copy of a board in the background: drc_worker.py JOB.json (written by
emfdtd_plugin.drc)."""

import contextlib
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from emfdtd_plugin import drc  # noqa: E402


def end(*_):
    """A request to end: the tools of this worker's process group are asked to end too (the open board's check
    runs two kicad-cli at once, and the second one's thread would wait for its own), then the worker leaves by
    an exception, so that the board's copies are removed. Only when the worker leads its group, as drc.start
    makes it: a worker started from a shell would otherwise end the shell's other jobs."""
    if hasattr(os, "killpg") and os.getpgrp() == os.getpid():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with contextlib.suppress(OSError):
            os.killpg(os.getpgrp(), signal.SIGTERM)
    raise SystemExit(1)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, end)
    drc.work_on(sys.argv[1])
