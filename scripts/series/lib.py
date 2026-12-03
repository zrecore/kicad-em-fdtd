"""The pieces every validation series under out/validation/ rewrote by hand (docs/PLAN.md, "Troubleshooting tools"):
the freeze of the rule, the farm's build check, submit and fetch, reading a run folder, the series crossing, the one
spread estimator and the grid check. Used by scripts/series/series.py; no third-party module.

Each function was a mistake once: a hash list checked from the wrong folder (2026-12-02), a verdict that crashed on a
missing run, two spreads with two formulas (docs/lessons.md 21), a series whose grids were not as meant (31).
"""

import hashlib
import json
import os
import re
import statistics
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the repository
FARM = [os.path.join(ROOT, "plugin/.venv/bin/python"), os.path.join(ROOT, "plugin/tools/emfdtd_farm.py")]
GPUS = {"rtx": ("win-egpu", "win-egpu:RTX"), "mac": ("mac-m1", "mac-m1")}  # name: (worker, --device)

import sys  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "scripts/antenna"))
import match  # noqa: E402  (the resonances every TI verdict used, through antcheck/scan.py)
import touchstone  # noqa: E402


class Refused(SystemExit):
    """A series step that must not go on; the message says why. Exit status 3 (2 is argparse's)."""

    def __init__(self, why):
        """Keeps the reason as the message."""
        super().__init__(why)
        self.code, self.why = 3, why

    def __str__(self):
        """The reason."""
        return self.why


def path(p):
    """A path relative to the repository root, whatever the current folder (the hash list's mistake)."""
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def sha256(p):
    """Hex SHA-256 of a file."""
    with open(path(p), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def freeze(series, files):
    """Writes SERIES/frozen.sha (shasum format, paths from the repository root) over `files` (relative to the
    series folder). Refuses to overwrite an existing list: a rule is frozen once; amendments get a new file."""
    out = path(os.path.join(series, "frozen.sha"))
    if os.path.exists(out):
        raise Refused("%s exists: a rule is frozen once (write an amendment and freeze it under a new name)" % out)
    rows = ["%s  %s" % (sha256(os.path.join(series, f)), os.path.relpath(path(os.path.join(series, f)), ROOT))
            for f in files]
    with open(out, "w") as f:
        f.write("\n".join(rows) + "\n")
    return rows


def verify(series):
    """Refuses unless every file in SERIES/frozen.sha still has its hash. Returns the number checked."""
    p = path(os.path.join(series, "frozen.sha"))
    if not os.path.exists(p):
        raise Refused("no frozen.sha in %s: freeze the rule before anything runs" % series)
    bad, n = [], 0
    for line in open(p):
        if line.strip():
            want, name = line.split(None, 1)
            name, n = name.strip(), n + 1
            if not os.path.exists(path(name)):
                bad.append(name + " (missing)")
            elif sha256(name) != want:
                bad.append(name)
    if bad:
        raise Refused("changed since the freeze: %s" % ", ".join(bad))
    return n


def farm(*args):
    """One call of the farm tool: (stdout, stderr)."""
    r = subprocess.run(FARM + list(args), capture_output=True, text=True, cwd=ROOT)
    return r.stdout, r.stderr


def check_builds(build, gpus):
    """What keeps a series from being sent: each named GPU must be online with the one clean build. [] if none."""
    devices, bad = json.loads(farm("queue", "--json")[0])["devices"], []
    for name in gpus:
        worker, pin = GPUS[name]
        mine = [x for x in devices if x["worker"] == worker and pin.partition(":")[2] in x["name"]]
        if not mine:
            bad.append("%s: not online" % name)
        for x in mine:
            if x["solver_rev"] != build or x["solver_dirty"]:
                bad.append("%s: solver %s%s, not %s" % (name, x["solver_rev"], " dirty" if x["solver_dirty"] else "",
                                                         build))
    return bad


def submit(snapshot, profile, settings, boxes, gpu, label):
    """Sends one run; returns the job id. Refuses with the tool's own words if it does not give one."""
    args = ["submit", path(snapshot), "--profile", profile]
    args += [x for k, v in settings.items() for x in ("--set", "%s=%s" % (k, v))]
    args += [x for b in boxes for x in ("--refine",) + tuple("%g" % v for v in b)]
    o, e = farm(*args, "--device", GPUS[gpu][1], "--label", label)
    job = (o.strip().splitlines() or [""])[-1]
    if not re.fullmatch("[0-9a-f]{32}", job):
        raise Refused("submit %s: %s" % (label, (o + e)[-400:]))
    return job


def fetch(folder, jobs, hours=5.0, poll=30.0):
    """Waits for the runs {label: job} and fetches each into FOLDER/label; refuses on the first failed job."""
    end = time.time() + hours * 3600
    while time.time() < end:
        left = [lb for lb in jobs if not os.path.exists(path(os.path.join(folder, lb, "s11.s1p")))]
        if not left:
            return
        q = farm("queue")[0]
        for lb in left:
            row = [x for x in q.splitlines() if jobs[lb] in x]
            if row and re.search(r" (failed|cancelled) ", row[0]):
                raise Refused("job failed: " + row[0].strip())
            if row and " done " in row[0]:
                farm("results", jobs[lb], "--dest", path(os.path.join(folder, lb)))
        time.sleep(poll)
    raise Refused("timed out after %.1f h; fetch again to go on" % hours)


def summary(run):
    """A run folder's summary.txt."""
    with open(path(os.path.join(run, "summary.txt"))) as f:
        return f.read()


def rev(run):
    """(rev, dirty) of the solver that made the run, from its summary; (None, None) if it does not say."""
    m = re.search(r"solver build: rev=(\w+) dirty=(\d)", summary(run))
    return (m[1], m[2]) if m else (None, None)


def cells(run):
    """The run's grid (x, y, z) cells."""
    return tuple(int(v) for v in re.search(r"^grid: (\d+) x (\d+) x (\d+) cells", summary(run), re.M).groups())


def ended(run):
    """What the summary says about how the run ended (docs/lessons.md 32)."""
    # the warning is written as "note: WARNING: ..." (app::endLine); found anywhere in a line, as app::savedWarning does
    found = re.findall(r"^ended: .*$|WARNING: the (?:run was cut short|port saw no voltage).*$", summary(run), re.M)
    return found[0] if found else "(no line about the end)"


def ns(run):
    """Simulated time in ns: steps times the time step."""
    m = re.search(r"^steps: (\d+).*?([\d.]+) ps", summary(run), re.M)
    return int(m[1]) * float(m[2]) / 1000


def s11(run):
    """(frequencies in Hz, S11, reference ohm) of a run folder or a .s1p file."""
    p = path(run)
    if os.path.isdir(p):
        p = os.path.join(p, "s11.s1p")
    with open(p) as f:
        return touchstone.parse(f.read())


def resonances(run):
    """Every zero crossing of the reactance, as match.py finds them: [(f_hz, r_ohm, series), ...]."""
    f, s, z0 = s11(run)
    return match.resonances(f, s, z0)


def series_ghz(run):
    """The first series crossing over the whole sweep in GHz, rounded to 4 decimals as match.py prints it: the value
    every TI verdict used (antcheck/scan.py `res`). None if there is none."""
    first = next((f for f, _, rising in resonances(run) if rising), None)
    return None if first is None else round(first / 1e9, 4)


def series_count(run, lo_hz, hi_hz):
    """Series crossings between lo and hi Hz: more than one makes "the" resonance ambiguous (removal h11_c60)."""
    return sum(1 for f, _, rising in resonances(run) if rising and lo_hz <= f <= hi_hz)


def s11_diff(a, b):
    """Largest |difference| between two runs' S11; refuses if their frequencies differ."""
    (fa, sa, _), (fb, sb, _) = s11(a), s11(b)
    if fa != fb:
        raise Refused("S11 of %s and %s are not on the same frequencies" % (a, b))
    return max(abs(x - y) for x, y in zip(sa, sb))


def spread(values):
    """THE estimator of every series: sample standard deviation over the mean, in percent (docs/lessons.md 21)."""
    return 100 * statistics.stdev(values) / statistics.mean(values)


def mesh(run):
    """The run's mesh report (src/app/mesh_report.hpp), or None for a run made before it existed."""
    p = path(os.path.join(run, "mesh.json"))
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)
