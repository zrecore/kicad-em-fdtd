#!/usr/bin/env python3
"""A validation series from one spec file, in the order the lessons ask for (docs/lessons.md 13, 21, 30, 31):
write RULE.md and spec.py, `gate` (the solver's real grids, before any GPU time), `freeze`, `submit`, `verdict`
(refuses until every run is in, made by the frozen build, on the gate's grids, with the control passed).

  series.py gate DIR [--solver BIN] [--trial]   dry runs of every run (CPU): mesh reports into DIR/gate/, spec.gate() checks,
                                      and gate/model.svg (picture.py: copper, port, boxes, bridges of the first run)
  series.py freeze DIR                hashes RULE.md, spec.py, spec.FROZEN and the gate into DIR/frozen.sha (once)
  series.py submit DIR [--plan]       checks the freeze, the gate and both GPUs' builds, sends what jobs.txt lacks,
                                      then fetches (as `fetch`)
  series.py fetch DIR                 waits for the jobs of jobs.txt and fetches them
  series.py status DIR                which runs are in
  series.py verdict DIR               the checks, then spec.verdict(); writes DIR/verdict.txt
  series.py selftest                  planted series: one good, six broken in one way each

DIR/spec.py names (all but CONTROL, RUN_DIR, FROZEN, GATE and gate() are required):
  SNAPSHOT, PROFILE, BUILD (12 hex)   the board, the radio profile, the solver build every run must report
  BASE = {setting: value}             for every run
  RUNS = [{"label", "set": {...}, "refine": [(x0, y0, x1, y1, cell_mm)], "gpu": "rtx" | "mac"}]
  CONTROL = {"label", "against": RUNDIR, "limit_pct"}   a run whose series crossing must match an older one
  RUN_DIR = folder of the runs (default DIR: set it to judge runs made elsewhere, as the proof does)
  GATE = False                        only for runs made before the mesh report existed (no grid check then)
  BASELINE = RUNDIR                   a stored run of this board that shows the resonance the series varies (no
                                      "check: no resonance in the sweep", not cut short); gate refuses without it
  NO_BASELINE = "why"                 instead of BASELINE, for a control that varies nothing resonant (docs/lessons.md 35)
  def gate(label, report) -> None or the reason to refuse (report: scripts/mesh_compare.py's dict)
  def verdict(r) -> [lines], the last one "VERDICT: ..."; r is a Results (below)
Exit status: 0, 3 when a step refuses (the reason is printed), 1 on a broken spec.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # scripts/: mesh_compare for specs
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402
from lib import Refused  # noqa: E402

# the stop rule's floor, as `emfdtd-farm submit` judges it (plugin/src/emfdtd_plugin/farm/estimate.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                "plugin", "src"))
from emfdtd_plugin.farm import estimate as farm_estimate  # noqa: E402

NO_ANTENNA = "WARNING: CHECK antenna not in the model"  # the dry run's note (docs/sanity-checks.md)


def baseline_problem(spec):
    """Why the spec's series may not start (docs/lessons.md 35: a laminate pair was run on a model with no
    antenna), or None: it names BASELINE, a stored run that shows a resonance and ran to its end, or says
    NO_BASELINE with a reason."""
    if getattr(spec, "NO_BASELINE", None):
        return None
    base = getattr(spec, "BASELINE", None)
    if not base:
        return ("the spec names no BASELINE (a stored run that shows the resonance the series varies) and no "
                "NO_BASELINE reason (docs/lessons.md 35)")
    try:
        text = lib.summary(base)
    except OSError:
        return "BASELINE %s has no summary.txt" % base
    if "check: no resonance in the sweep" in text:
        return "BASELINE %s shows no resonance in its sweep: the series would vary nothing (docs/lessons.md 35)" % base
    if "cut short" in lib.ended(base):
        return "BASELINE %s was cut short: %s" % (base, lib.ended(base))
    return None


def run_problems(spec, label, doc, max_steps):
    """Why one run's dry run (its JSON document) refuses the gate, or []: a model with no antenna in a series
    that varies a resonance (lesson 35), and a run whose stop rule cannot be met within max_steps (lesson 36)."""
    out = []
    if not getattr(spec, "NO_BASELINE", None):
        out += ["%s: %s" % (label, n[:160]) for n in doc.get("notes", []) if NO_ANTENNA in n]
    floor = farm_estimate.floor_steps(doc)
    if floor is not None and floor[0] > max_steps:
        out.append("%s cannot end by itself: its stop rule needs at least %d steps (3 periods of %g GHz), over "
                   "max_steps %d (docs/lessons.md 36)" % (label, round(floor[0]), floor[1] / 1e9, max_steps))
    return out

FOUND = "out/antennas/bin/emfdtd_antenna"  # the Mac agent's pinned solver: its grids are the runs' grids


def load_spec(folder):
    """The series' spec.py as a module."""
    p = lib.path(os.path.join(folder, "spec.py"))
    if not os.path.exists(p):
        raise Refused("no spec.py in %s" % folder)
    s = importlib.util.spec_from_file_location("series_spec_%d" % abs(hash(p)), p)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    for name in ("SNAPSHOT", "PROFILE", "BUILD", "BASE", "RUNS", "verdict"):
        if not hasattr(m, name):
            raise SystemExit("spec.py of %s has no %s" % (folder, name))
    return m


def run_dir(folder, spec):
    """Where the runs are: spec.RUN_DIR, else the series folder."""
    return getattr(spec, "RUN_DIR", None) or folder


def settings(spec, run):
    """The settings of one run: BASE, then the run's own."""
    return dict(spec.BASE, **run.get("set", {}))


def build_of(binary):
    """(rev, dirty) a solver binary reports."""
    out = subprocess.run([lib.path(binary), "--build-info"], capture_output=True, text=True).stdout
    w = dict(t.split("=", 1) for t in out.split() if "=" in t)
    return w.get("rev"), w.get("dirty")


def gate(folder, solver=FOUND, trial=False):
    """Dry runs (CPU) of every run with the solver the runs will use; mesh reports into FOLDER/gate/; spec.gate().
    trial=True accepts a dirty build of the spec's commit, to try a spec before the solver is committed; such a
    gate says TRIAL and freeze and submit refuse it."""
    spec = load_spec(folder)
    why = baseline_problem(spec)
    if why:
        raise Refused(why)
    if build_of(solver) != (spec.BUILD, "0") and not (trial and build_of(solver)[0] == spec.BUILD):
        raise Refused("%s reports %s, not the spec's clean %s" % (solver, build_of(solver), spec.BUILD))
    os.makedirs(lib.path(os.path.join(folder, "gate")), exist_ok=True)
    bad, rows = [], []
    for run in spec.RUNS:
        cmd = [lib.path(solver), lib.path(spec.SNAPSHOT), "--cpu", "--dry-run", "--json", "--profile", spec.PROFILE]
        cmd += [x for k, v in settings(spec, run).items() for x in ("--set", "%s=%s" % (k, v))]
        cmd += [x for b in run.get("refine", []) for x in ("--refine",) + tuple("%g" % v for v in b)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise Refused("dry run of %s failed: %s" % (run["label"], r.stderr[-400:]))
        d = json.loads(r.stdout)
        if "mesh" not in d:
            raise Refused("%s has no mesh report: a solver older than it cannot gate a series" % solver)
        with open(lib.path(os.path.join(folder, "gate", run["label"] + ".json")), "w") as f:
            json.dump({"grid": d["grid"], "estimate": d["estimate"], "mesh": d["mesh"], "notes": d["notes"]}, f)
        why = spec.gate(run["label"], d["mesh"]) if hasattr(spec, "gate") else None
        extra = run_problems(spec, run["label"], d, float(settings(spec, run).get("max_steps", 1000000)))
        if extra:
            why = "; ".join(([why] if why else []) + extra)
        rows.append("%s grid %s%s" % (run["label"], d["grid"]["cells"], "" if why is None else "  REFUSED: " + why))
        if why is not None:
            bad.append("%s: %s" % (run["label"], why))
    print("\n".join(rows))
    import picture  # the copper, the port, the boxes and the bridges of the first run (docs/lessons.md 20)

    with open(lib.path(spec.SNAPSHOT)) as f:
        snap = json.load(f)
    with open(lib.path(os.path.join(folder, "gate", spec.RUNS[0]["label"] + ".json"))) as f:
        first = json.load(f)["mesh"]
    with open(lib.path(os.path.join(folder, "gate", "model.svg")), "w") as f:
        f.write(picture.draw(snap, first))
    print("picture of %s: %s" % (spec.RUNS[0]["label"], os.path.join(folder, "gate", "model.svg")))
    if bad:
        raise Refused("gate: " + "; ".join(bad))
    with open(lib.path(os.path.join(folder, "gate", "ok.txt")), "w") as f:
        f.write("%sgate passed %s with %s %s\n%s\n" % ("TRIAL (dirty solver; not for a series) " if trial else "",
                time.strftime("%Y-%m-%d %H:%M"), solver, build_of(solver), "\n".join(rows)))
    return rows


def freeze(folder):
    """Hashes RULE.md, spec.py, spec.FROZEN and every gate file into frozen.sha."""
    spec = load_spec(folder)
    files = ["RULE.md", "spec.py"] + list(getattr(spec, "FROZEN", []))
    g = lib.path(os.path.join(folder, "gate"))
    if getattr(spec, "GATE", True):
        if not os.path.exists(os.path.join(g, "ok.txt")):
            raise Refused("no passed gate in %s: run `gate` before the freeze" % folder)
        with open(os.path.join(g, "ok.txt")) as f:
            if f.read().startswith("TRIAL"):
                raise Refused("the gate is a TRIAL (a dirty solver): gate again with the committed build")
        files += ["gate/" + n for n in sorted(os.listdir(g))]
    return lib.freeze(folder, files)


LIMITS = {"rtx": 45, "mac": 120}  # minutes: each farm agent's --max-minutes (docs/farm.md; agent.json on each)


def estimate(folder, spec):
    """Per run: (label, gpu, typical minutes, upper minutes) from the gate's cells and step estimate and the index's
    measured speed and steps/estimate on this board (scripts/series/index.py rates). A rough figure (lesson 5): it
    warns, it never refuses. None where the gate or the index lacks what it needs."""
    import index

    try:
        with open(lib.path(spec.SNAPSHOT)) as f:
            board = json.load(f).get("board", {}).get("name")
        mine, every = index.rates(board), index.rates()
    except (SystemExit, OSError, ValueError):
        return []
    # this board's figures where it has three runs on the device, else every board's
    rates = {d: (mine[d] if len(mine.get(d, {}).get("step_ratio", [])) >= 3 else every[d]) for d in every}
    out = []
    for r in spec.RUNS:
        g = lib.path(os.path.join(folder, "gate", r["label"] + ".json"))
        e = rates.get(r["gpu"])
        if not os.path.exists(g) or not e or not e["step_ratio"]:
            out.append((r["label"], r["gpu"], None, None))
            continue
        with open(g) as f:
            d = json.load(f)
        work = d["grid"]["cell_count"] * d["estimate"]["steps"] / 1e6 / 60  # Mcell-steps per minute of speed
        speed, ratio = sorted(e["mcells_per_s"]), sorted(e["step_ratio"])
        out.append((r["label"], r["gpu"], work * ratio[len(ratio) // 2] / speed[len(speed) // 2],
                    work * ratio[-1] / speed[0]))
    return out


def jobs(folder):
    """{label: job} from FOLDER/jobs.txt."""
    p = lib.path(os.path.join(folder, "jobs.txt"))
    return dict(line.split() for line in open(p) if line.strip()) if os.path.exists(p) else {}


def submit(folder, plan_only=False):
    """Sends the runs jobs.txt does not have, after the freeze, the gate and the GPUs' builds are checked."""
    spec = load_spec(folder)
    lib.verify(folder)
    if getattr(spec, "GATE", True) and not os.path.exists(lib.path(os.path.join(folder, "gate", "ok.txt"))):
        raise Refused("no passed gate")
    gpus = sorted({r["gpu"] for r in spec.RUNS})
    bad = lib.check_builds(spec.BUILD, gpus)
    for label, gpu, typical, upper in estimate(folder, spec):
        if typical is None:
            print("%-14s %-4s (no estimate: no gate file or no measured runs on this device)" % (label, gpu))
        else:
            warn = "  WARNING: may pass the %s agent's %d min limit" % (gpu, LIMITS[gpu]) if upper > LIMITS[gpu] else ""
            print("%-14s %-4s about %.0f min, at most %.0f%s" % (label, gpu, typical, upper, warn))
    print("keeps it from starting:", "; ".join(bad) or "nothing")
    if plan_only:
        return
    if bad:
        raise Refused("; ".join(bad))
    done = jobs(folder)
    for r in spec.RUNS:
        if r["label"] not in done:
            job = lib.submit(spec.SNAPSHOT, spec.PROFILE, settings(spec, r), r.get("refine", []), r["gpu"], r["label"])
            with open(lib.path(os.path.join(folder, "jobs.txt")), "a") as f:
                f.write("%s %s\n" % (r["label"], job))
            done[r["label"]] = job
            print("sent", r["label"], r["gpu"], flush=True)
    lib.fetch(folder, done)
    print("all fetched")


def missing(folder, spec):
    """Labels of the spec's runs without an S11 file."""
    d = run_dir(folder, spec)
    return [r["label"] for r in spec.RUNS if not os.path.exists(lib.path(os.path.join(d, r["label"], "s11.s1p")))]


class Results:
    """What a spec's verdict() reads: runs by label (in the series' run folder) or by path (older runs)."""

    def __init__(self, folder, spec):
        """Bound to one series."""
        self.folder, self.spec, self.dir = folder, spec, run_dir(folder, spec)

    def run(self, label_or_path):
        """The run folder of a label of this series, or the path as given."""
        p = os.path.join(self.dir, label_or_path)
        return p if os.path.isdir(lib.path(p)) else label_or_path

    def value(self, x):
        """Series crossing in GHz (lib.series_ghz)."""
        return lib.series_ghz(self.run(x))

    def count(self, x, lo_hz=2.0e9, hi_hz=2.6e9):
        """Series crossings in the band."""
        return lib.series_count(self.run(x), lo_hz, hi_hz)

    def ended(self, x):
        """How the run ended."""
        return lib.ended(self.run(x))

    def ns(self, x):
        """Simulated time, ns."""
        return lib.ns(self.run(x))

    def diff(self, a, b):
        """Largest S11 difference."""
        return lib.s11_diff(self.run(a), self.run(b))

    spread = staticmethod(lib.spread)


def verdict(folder):
    """Every check, then spec.verdict(); returns its lines and writes them to FOLDER/verdict.txt."""
    spec = load_spec(folder)
    n = lib.verify(folder)
    miss = missing(folder, spec)
    if miss:
        raise Refused("not all in (%d of %d missing): %s" % (len(miss), len(spec.RUNS), " ".join(miss)))
    r, out = Results(folder, spec), ["frozen: %d files unchanged" % n]
    for run in spec.RUNS:
        d = r.run(run["label"])
        if lib.rev(d) != (spec.BUILD, "0"):
            raise Refused("other build: %s was made by %s, not %s clean" % (run["label"], lib.rev(d), spec.BUILD))
        if getattr(spec, "GATE", True):
            with open(lib.path(os.path.join(folder, "gate", run["label"] + ".json"))) as f:
                g = json.load(f)
            if list(lib.cells(d)) != g["grid"]["cells"]:
                raise Refused("grid of %s is %s, the gate's %s" % (run["label"], lib.cells(d), g["grid"]["cells"]))
            m = lib.mesh(d)
            if m is not None and m["lines_mm"] != g["mesh"]["lines_mm"]:
                raise Refused("grid lines of %s differ from the gate's" % run["label"])
    out.append("builds: all %d runs by %s clean%s" % (len(spec.RUNS), spec.BUILD,
                                                    "; grids as the gate's" if getattr(spec, "GATE", True) else ""))
    c = getattr(spec, "CONTROL", None)
    if c:
        a, b = r.value(c["label"]), lib.series_ghz(c["against"])
        shift = 100 * (a / b - 1)
        out.append("CONTROL %s: %.4f against %.4f GHz, %+.4f %% (limit %.4f), S11 %.1e, %s" % (
            c["label"], a, b, shift, c["limit_pct"], r.diff(c["label"], c["against"]), r.ended(c["label"])))
        if abs(shift) > c["limit_pct"]:
            print("\n".join(out))
            raise Refused("CONTROL FAILED: nothing is compared")
    out += spec.verdict(r)
    if not out[-1].startswith("VERDICT"):
        raise SystemExit("spec.verdict() must end with a VERDICT line")
    with open(lib.path(os.path.join(folder, "verdict.txt")), "w") as f:
        f.write("\n".join(out) + "\n")
    return out


def selftest():
    """A planted good series and six copies, each broken in one way, each refused with its own reason."""
    base = lib.path("build/series-selftest/" + time.strftime("%Y%m%d-%H%M%S"))
    good = os.path.join(base, "good")
    os.makedirs(good)

    def run(folder, label, f0, rev="abc123abc123", cells=(10, 10, 10), second=None):
        """A run folder whose reactance crosses zero upward at f0 GHz (and at `second`, if given)."""
        d = os.path.join(folder, label)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "summary.txt"), "w") as f:
            f.write("grid: %d x %d x %d cells, smallest cell 0.1 mm\nsolver build: rev=%s dirty=0\n"
                    "steps: 1000, time step 1 ps, backend gpu\nended: complete\n" % (cells + (rev,)))
        with open(os.path.join(d, "s11.s1p"), "w") as f:
            f.write("# Hz S RI R 50\n")
            for i in range(201):
                g = 2.0 + 0.005 * i + 0.0001
                x = (g - f0) * (1 if second is None else (g - (f0 + second) / 2) * (g - second) * 40)
                z = complex(50, 300 * x)
                s = (z - 50) / (z + 50)
                f.write("%.6e %.9f %.9f\n" % (g * 1e9, s.real, s.imag))

    with open(os.path.join(good, "RULE.md"), "w") as f:
        f.write("planted\n")
    with open(os.path.join(good, "spec.py"), "w") as f:
        f.write('SNAPSHOT, PROFILE, BUILD = "x.json", "custom", "abc123abc123"\nBASE = {}\n'
                'RUNS = [{"label": "a", "gpu": "rtx"}, {"label": "b", "gpu": "rtx"}, {"label": "c", "gpu": "mac"},'
                ' {"label": "ctl", "gpu": "rtx"}]\n'
                'CONTROL = {"label": "ctl", "against": %r, "limit_pct": 0.02}\n'
                "def verdict(r):\n    v = [r.value(x) for x in 'abc']\n"
                "    return ['values %%s' %% v, 'VERDICT: std %%.3f %%%%' %% r.spread(v)]\n" % os.path.join(base, "old"))
    os.makedirs(os.path.join(good, "gate"))
    for label, f0 in (("a", 2.40), ("b", 2.41), ("c", 2.42), ("ctl", 2.40)):
        run(good, label, f0)
        with open(os.path.join(good, "gate", label + ".json"), "w") as f:
            json.dump({"grid": {"cells": [10, 10, 10]}, "mesh": {"lines_mm": {}}}, f)
    run(base, "old", 2.40)
    with open(os.path.join(good, "gate", "ok.txt"), "w") as f:
        f.write("planted\n")
    freeze(good)
    want = lib.spread([lib.series_ghz(os.path.join(good, x)) for x in "abc"])
    out = verdict(good)
    assert out[-1] == "VERDICT: std %.3f %%" % want and abs(want - 0.4149) < 1e-3, (out, want)
    assert any(x.startswith("CONTROL ctl: 2.4000 against 2.4000") for x in out), out
    try:
        freeze(good)
        raise AssertionError("a second freeze was allowed")
    except Refused as e:
        assert "frozen once" in str(e)

    def broken(name, change, words):
        """A copy of the good series with one change; its verdict must refuse with `words` in the reason."""
        d = os.path.join(base, name)
        shutil.copytree(good, d)
        os.remove(os.path.join(d, "frozen.sha"))  # the copied list names the original's files
        freeze(d)
        change(d)
        try:
            verdict(d)
        except Refused as e:
            assert words in str(e), (name, str(e))
            return str(e)
        raise AssertionError("%s was not refused" % name)

    def edit(p, text):
        """Appends text to a file."""
        with open(p, "a") as f:
            f.write(text)

    print(broken("rule", lambda d: edit(os.path.join(d, "RULE.md"), "changed after the freeze\n"), "changed since"))
    print(broken("missing", lambda d: os.remove(os.path.join(d, "b", "s11.s1p")), "not all in (1 of 4 missing): b"))
    print(broken("build", lambda d: run(d, "c", 2.42, rev="def456def456"), "other build: c"))
    print(broken("grid", lambda d: run(d, "a", 2.40, cells=(10, 11, 10)), "grid of a is (10, 11, 10)"))
    print(broken("control", lambda d: run(d, "ctl", 2.45), "CONTROL FAILED"))
    print(broken("gate", lambda d: os.remove(os.path.join(d, "gate", "b.json")), "changed since"))
    # the gate's own checks (lessons 35 and 36), on planted specs and dry-run documents
    class Spec:
        """A spec module's stand-in."""

    s = Spec()
    assert "no BASELINE" in baseline_problem(s)
    s.BASELINE = os.path.join(base, "old")
    assert baseline_problem(s) is None, baseline_problem(s)
    flat = os.path.join(base, "flat")
    run(base, "flat", 2.40)
    edit(os.path.join(flat, "summary.txt"), "check: no resonance in the sweep: |S11| is deepest at 2.0 GHz\n")
    s.BASELINE = flat
    assert "shows no resonance" in baseline_problem(s)
    doc = {"time_step_s": 4e-14, "excitation_hz": [0.05e9, 5.45e9], "sweep_hz": [0.05e9, 5e9],
           "notes": [NO_ANTENNA + ": part J1 stands across port 'P1'"]}
    probs = run_problems(s, "x", doc, 1000000)
    assert len(probs) == 2 and "antenna not in the model" in probs[0] and "1500000 steps" in probs[1], probs
    s.NO_BASELINE = "a control with no antenna"
    assert baseline_problem(s) is None and len(run_problems(s, "x", doc, 2000000)) == 0
    print("gate checks ok: baseline, no antenna, cannot end")
    two = os.path.join(base, "two")
    run(two, "x", 2.30, second=2.50)
    assert lib.series_count(os.path.join(two, "x"), 2.0e9, 2.6e9) == 2 and lib.series_ghz(os.path.join(two, "x")) == 2.3
    print("selftest ok (%s)" % base)


def main(argv):
    """Command line."""
    if argv[:1] == ["selftest"]:
        selftest()
        return 0
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, folder = argv[0], argv[1]
    try:
        if cmd == "gate":
            gate(folder, argv[argv.index("--solver") + 1] if "--solver" in argv else FOUND, "--trial" in argv)
        elif cmd == "freeze":
            print("\n".join(freeze(folder)))
        elif cmd == "submit":
            submit(folder, "--plan" in argv)
        elif cmd == "fetch":
            lib.fetch(folder, jobs(folder))
        elif cmd == "status":
            spec = load_spec(folder)
            miss = missing(folder, spec)
            print("%d of %d in; missing: %s" % (len(spec.RUNS) - len(miss), len(spec.RUNS), " ".join(miss) or "none"))
        elif cmd == "verdict":
            print("\n".join(verdict(folder)))
        else:
            print(__doc__)
            return 2
    except Refused as e:
        print("REFUSED:", e)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
