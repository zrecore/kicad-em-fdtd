"""Runs KiCad's checks on a copy of a board in the background: drc_worker.py JOB.json (written by
emfdtd_plugin.drc)."""

import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from emfdtd_plugin import drc  # noqa: E402


def end(*_):
    """A request to end: leave by an exception, so that kicad-cli is stopped and the board's copy removed."""
    raise SystemExit(1)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, end)
    drc.work_on(sys.argv[1])
