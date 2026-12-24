#!/usr/bin/env python3
"""`emfdtd-farm guard` for scripts that run without the farm tool (check.sh, tidy.sh): the farm's memory guard
(plugin/src/emfdtd_plugin/farm/memguard.py; docs/farm.md "Memory pressure") on whatever python3 is at hand. It
is standard library only, so it needs no venv; the arguments are memguard.main's:

    python3 -I scripts/guard.py [--wait] [--label L] -- COMMAND...     # refuse or wait at warn, stop at critical
    python3 -I scripts/guard.py jobs --per-job-gib G [--reserve-gib R]  # parallel jobs that fit the memory
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugin", "src"))
from emfdtd_plugin.farm.memguard import main  # noqa: E402  (the path above first)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
