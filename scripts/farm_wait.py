#!/usr/bin/env python3
"""Waits, on the coordinator's machine, until farm jobs end or stop: done, paused at a ceiling, failed,
cancelled or lease expired. Prints each ending audit line and exits at the first pause (status 3) or failure
(1), or when every job is done (0), so a background wait wakes its caller. A `tail -F | grep | grep -m1`
pipeline never exits: the first grep only notices the closed pipe when it next writes a matching line, and a
paused job sat unnoticed for 17 hours (docs/lessons.md 56).

  farm_wait.py JOB [JOB...] [--log AUDIT_LOG]
  farm_wait.py --selftest

It first reads the audit log for an ending already written (a job can end between `submit` and the start of the
wait: the latest ending, unless a later resume, retry or run made the job live again, ends the wait at once),
then follows the log from its end the way `tail -F` follows a file, and reads nothing else. The default log is audit.log in the farm folder,
found as the plugin finds it (emfdtd_plugin.farm.config.home): $EMFDTD_FARM_HOME, else %APPDATA%\\emfdtd\\farm
on Windows, ~/Library/Application Support/emfdtd/farm on macOS, $XDG_CONFIG_HOME (or ~/.config)/emfdtd/farm
elsewhere.
"""

import json
import os
import sys
import time

END = {"job_done": 0, "job_paused": 3, "job_failed": 1, "cancel": 1, "lease_expired": 1}
# the actions after which a job is live again (a resume after a pause, a retry after a failure): an earlier ending
# in the log no longer counts
LIVE = {"submit", "resume", "restart", "offer", "run"}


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


def wait(jobs, log, poll=1.0, out=sys.stdout):
    """Reads `log` for an ending already written, then follows it from its end until the jobs need attention: returns 3 at the first pause and 1 at
    the first failure, cancel or expired lease (so the caller can resume or look at once), else 0 when every
    job is done. Each ending line is printed. `jobs` is one id or a list. A line that is not JSON is skipped;
    `poll` (s) is how long it sleeps at the end of the file before reading again."""
    waiting = {jobs} if isinstance(jobs, str) else set(jobs)
    with open(log) as f:
        # what the log already says: a job can end between `submit` and the start of this wait (a refusal 0.2 s
        # after the run started, 2026-12-26), and a wait that only followed new lines then never ended
        last = {}
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            live_or_end = d.get("action") in END or d.get("action") in LIVE
            if d.get("job") in waiting and live_or_end and d.get("allowed", True):
                last[d["job"]] = line
        for job in sorted(last):
            d = json.loads(last[job])
            if d["action"] in END:
                print(last[job].strip(), file=out, flush=True)
                if END[d["action"]]:
                    return END[d["action"]]
                waiting.discard(job)
        if not waiting:
            return 0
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
            if d.get("job") in waiting and d.get("action") in END:
                print(line.strip(), file=out, flush=True)
                if END[d["action"]]:
                    return END[d["action"]]
                waiting.discard(d["job"])
                if not waiting:
                    return 0


def selftest():
    """GIVEN an audit log WHEN lines for other jobs, a status line, junk and then this job's pause are
    appended THEN the wait returns 3 with the pause line, and a done line returns 0. Returns 0 or raises
    AssertionError."""
    import io
    import tempfile
    import threading

    # scratch in the repository's out/ (git-ignored), not the system temp folder (the 2026-12-28 audit, 3.6)
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out", "selftest")
    os.makedirs(root, exist_ok=True)
    d = tempfile.mkdtemp(prefix="farm-wait-selftest-", dir=root)
    log = os.path.join(d, "audit.log")
    with open(log, "w") as f:
        f.write(json.dumps({"job": "j0", "action": "job_done"}) + "\n")  # another job's, before: ignored
    for action, want in (("job_paused", 3), ("job_done", 0)):
        buf = io.StringIO()
        result = {}
        job = "j1-" + action  # its own job: j1's pause is in the log by the second pass, and ends a wait on j1
        t = threading.Thread(target=lambda: result.setdefault("rc", wait(job, log, poll=0.01, out=buf)))
        t.start()
        time.sleep(0.1)
        with open(log, "a") as f:
            f.write(json.dumps({"job": "j2", "action": "job_done"}) + "\n")
            f.write(json.dumps({"job": job, "action": "status"}) + "\n")
            f.write("not json\n")
            f.write(json.dumps({"job": job, "action": action}) + "\n")
        t.join(5)
        assert not t.is_alive() and result["rc"] == want and action in buf.getvalue(), (
            action,
            result,
            buf.getvalue(),
        )
        print("ok: %s ends the wait with status %d" % (action, want))
    # GIVEN two jobs WHEN the first is done THEN the wait goes on; WHEN the second is done THEN it returns 0
    buf = io.StringIO()
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", wait(["a", "b"], log, poll=0.01, out=buf)))
    t.start()
    time.sleep(0.1)
    with open(log, "a") as f:
        f.write(json.dumps({"job": "a", "action": "job_done"}) + "\n")
    time.sleep(0.1)
    assert t.is_alive(), "returned before the second job ended"
    with open(log, "a") as f:
        f.write(json.dumps({"job": "b", "action": "job_done"}) + "\n")
    t.join(5)
    assert not t.is_alive() and result["rc"] == 0 and buf.getvalue().count("job_done") == 2, (
        result,
        buf.getvalue(),
    )
    print("ok: several jobs: the wait ends when the last is done")
    # GIVEN a job that failed before the wait started (2026-12-26: refused 0.2 s after it ran, while the caller
    # was still starting the wait, which then never ended) THEN the wait returns 1 at once with that line
    with open(log, "a") as f:
        f.write(json.dumps({"job": "early", "action": "run", "allowed": True}) + "\n")
        f.write(json.dumps({"job": "early", "action": "job_failed", "allowed": True}) + "\n")
        f.write(json.dumps({"job": "early", "action": "turn_released", "allowed": True}) + "\n")
    buf = io.StringIO()
    assert wait("early", log, poll=0.01, out=buf) == 1 and "job_failed" in buf.getvalue(), buf.getvalue()
    print("ok: a job that ended before the wait started ends it at once")
    # GIVEN a job paused and then resumed before the wait started THEN the old pause does not end the wait; its
    # next ending does
    with open(log, "a") as f:
        for action in ("job_paused", "resume", "run"):
            f.write(json.dumps({"job": "again", "action": action, "allowed": True}) + "\n")
    buf = io.StringIO()
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", wait("again", log, poll=0.01, out=buf)))
    t.start()
    time.sleep(0.1)
    assert t.is_alive(), "an old pause, since resumed, ended the wait"
    with open(log, "a") as f:
        f.write(json.dumps({"job": "again", "action": "job_done", "allowed": True}) + "\n")
    t.join(5)
    assert not t.is_alive() and result["rc"] == 0, (result, buf.getvalue())
    print("ok: a pause that was resumed before the wait does not end it")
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
    jobs = [a for i, a in enumerate(argv) if not a.startswith("-") and (i == 0 or argv[i - 1] != "--log")]
    return wait(jobs, log)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
