#!/usr/bin/env python3
"""Waits, on the coordinator's machine, until a farm job ends or stops: done, paused at a ceiling, failed,
cancelled or its lease expired. Prints that audit line and exits (status 0 for done, 3 for paused, 1
otherwise), so a background wait wakes its caller. A `tail -F | grep | grep -m1` pipeline never exits: the
first grep only notices the closed pipe when it next writes a matching line, and a paused job sat unnoticed
for 17 hours (docs/lessons.md 56).

  farm_wait.py JOB [--log AUDIT_LOG]
  farm_wait.py --selftest

It follows the audit log from its end (lines written after it starts), the way `tail -F` follows a file, and
reads nothing else; run it right after `submit` or `resume`. The default log is audit.log in the farm folder,
found as the plugin finds it (emfdtd_plugin.farm.config.home): $EMFDTD_FARM_HOME, else %APPDATA%\\emfdtd\\farm
on Windows, ~/Library/Application Support/emfdtd/farm on macOS, $XDG_CONFIG_HOME (or ~/.config)/emfdtd/farm
elsewhere.
"""

import json
import os
import sys
import time

END = {"job_done": 0, "job_paused": 3, "job_failed": 1, "cancel": 1, "lease_expired": 1}


def default_log():
    """The farm audit log, in the folder emfdtd_plugin.farm.config.home() uses (kept equal to it by hand: this
    script must run without the plugin installed)."""
    home = os.environ.get("EMFDTD_FARM_HOME")
    if not home:
        if sys.platform == "win32":
            home = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "emfdtd", "farm")
        elif sys.platform == "darwin":
            home = os.path.expanduser("~/Library/Application Support/emfdtd/farm")
        else:
            home = os.path.join(
                os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "emfdtd", "farm"
            )
    return os.path.join(home, "audit.log")


def wait(job, log, poll=1.0, out=sys.stdout):
    """Follows `log` from its current end until a line ends `job`; prints it and returns its exit status. A
    line that is not JSON is skipped. `poll` (s) is how long it sleeps at the end of the file before reading
    again."""
    with open(log) as f:
        f.seek(0, 2)
        partial = ""
        while True:
            chunk = f.readline()
            if not chunk:
                time.sleep(poll)
                continue
            partial += chunk
            if not partial.endswith("\n"):
                continue  # a line still being written
            line, partial = partial, ""
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("job") == job and d.get("action") in END:
                print(line.strip(), file=out, flush=True)
                return END[d["action"]]


def selftest():
    """GIVEN an audit log WHEN lines for other jobs, a status line, junk and then this job's pause are
    appended THEN the wait returns 3 with the pause line, and a done line returns 0. Returns 0 or raises
    AssertionError."""
    import io
    import tempfile
    import threading

    d = tempfile.mkdtemp(prefix="farm-wait-selftest-")
    log = os.path.join(d, "audit.log")
    with open(log, "w") as f:
        f.write(json.dumps({"job": "j1", "action": "job_done"}) + "\n")  # before the wait: must be ignored
    for action, want in (("job_paused", 3), ("job_done", 0)):
        buf = io.StringIO()
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("rc", wait("j1", log, poll=0.01, out=buf)))
        t.start()
        time.sleep(0.1)
        with open(log, "a") as f:
            f.write(json.dumps({"job": "j2", "action": "job_done"}) + "\n")
            f.write(json.dumps({"job": "j1", "action": "status"}) + "\n")
            f.write("not json\n")
            f.write(json.dumps({"job": "j1", "action": action}) + "\n")
        t.join(5)
        assert not t.is_alive() and result["rc"] == want and action in buf.getvalue(), (
            action,
            result,
            buf.getvalue(),
        )
        print("ok: %s ends the wait with status %d" % (action, want))
    os.remove(log)
    os.rmdir(d)
    return 0


def main(argv):
    """Command line; returns the exit status."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    if not argv or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    log = argv[argv.index("--log") + 1] if "--log" in argv else default_log()
    return wait(argv[0], log)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
