#!/usr/bin/env python3
"""Port-only controls in AIR (eps_r 1, no loss) for the solver-against-openEMS gap on the 60 x 60 mm patch.

Both codes read the same snapshots (openEMS through openems_case.py, which has one port, copper, vias, dielectrics).
  pad_open_hH   an 8 x 8 mm pad over a 30 x 30 mm ground, the vertical port at the pad centre, nothing else:
                Z = j(w Lp - 1 / (w Cp)); Lp is the port's series inductance, Cp the pad capacitance
  pad_short_hH  the same with a PEC via column 1 mm from the port: Z = j w Ls, the port plus its return loop
  line_open / line_via   50 ohm air microstrip stub (h 1.6 mm), the port 5 mm from the end: phase 0 / 180 deg at f = 0
H is the air gap (stack thickness) 0.8, 1.6, 3.2 mm: the port's inductance should scale with it.
A matched-load control needs a lumped part, which openems_case.py does not build: not included.

  portgap_controls.py gen | submit | collect | table      (everything under out/validation/portgap)
"""

import argparse
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import port_controls as pc  # noqa: E402

OUT = os.path.join(pc.ROOT, "out", "validation", "portgap")
JOBS = os.path.join(OUT, "jobs.json")
MU0 = 4e-7 * math.pi
BAND = (0.5, 4.0)
GND = 30e-3
PAD = 8e-3
EPS = pc.EPS


def air_stack(snap, h):
    """Give SNAP a two-copper stack with an air core of thickness H (m), lossless; returns SNAP."""
    snap["stackup"] = [
        {"name": "F.Cu", "kind": "copper"},
        {"name": "core", "kind": "dielectric", "thickness": h, "epsilon_r": 1.0, "loss_tangent": 0.0},
        {"name": "B.Cu", "kind": "copper"},
    ]
    return snap


def pad_snapshot(h, short):
    """An 8 x 8 mm pad centered over a 30 x 30 mm ground, air gap H (m), a vertical port at the pad center;
    SHORT adds a ground via 1 mm from the port. Returns the snapshot dict."""
    c = GND / 2 + EPS
    snap = {
        "format": "kicad-em-fdtd.snapshot",
        "version": 1,
        "board": {"name": "pad %s h%.1f" % ("short" if short else "open", h * 1e3), "kicad_version": "none"},
        "outline": pc.rect(0, 0, GND, GND),
        "copper": [
            {"layer": "B.Cu", "owner": "", "net": "GND", "polygon": pc.rect(-1e-3, -1e-3, GND + 1e-3, GND + 1e-3)},
            {"layer": "F.Cu", "owner": "", "net": "RF", "polygon": pc.rect(c - PAD / 2, c - PAD / 2, c + PAD / 2, c + PAD / 2)},
        ],
        "vias": [],
        "components": [],
        "ports": [{"name": "probe", "layer": "F.Cu", "layer_b": "B.Cu", "a": [c, c], "width": 0.0, "impedance": 50}],
        "notes": ["pad control in air, h %.1f mm" % (h * 1e3)],
    }
    if short:
        snap["vias"].append({"x": c + 1e-3, "y": c, "diameter": 0.5e-3, "drill": 0.25e-3, "net": "GND", "owner": ""})
    return air_stack(snap, h)


def line_snapshot(end):
    """The air microstrip stub of port_controls (port 5 mm from the end), END "open" or "via", loss set to 0."""
    snap = pc.stub_snapshot(end=end, lp=5e-3, er=1.0)
    for e in snap["stackup"]:
        if e["kind"] == "dielectric":
            e["loss_tangent"] = 0.0
    return snap


def cases():
    """Case name -> spec: make (builds the snapshot), h (m), kind (open, short, line), fine (refine box, mm) or None."""
    out = {}
    for h in (0.8, 1.6, 3.2):
        for short in (False, True):
            out["pad_%s_h%02d" % ("short" if short else "open", round(h * 10))] = dict(
                make=lambda h=h, s=short: pad_snapshot(h * 1e-3, s), h=h * 1e-3, kind="short" if short else "open", box=(5, 25), fine=(11, 11, 19, 19)
            )
    for end in ("open", "via"):
        out["line_" + end] = dict(make=lambda e=end: line_snapshot(e), h=pc.H, kind="line", box=None, fine=None)
    return out


def flags(name, spec, cell):
    """The emfdtd flags for one run: band 0.5 to 4 GHz, boundary 0.25 wavelength away, a refine box of CELL mm around the pad
    (2 mm margin) or around the line stub."""
    f = ["--profile", "wifi", "--set", "band_min_ghz=%g" % BAND[0], "--set", "band_max_ghz=%g" % BAND[1]]
    f += ["--set", "sweep_points=351", "--set", "decay_threshold=0.001", "--set", "boundary_distance_wavelengths=0.25"]
    f += ["--set", "max_steps=300000", "--set", "mesh_preset=medium"]
    if spec["fine"]:
        x0, y0, x1, y1 = spec["fine"]
        f += ["--refine", str(x0 - 2), str(y0 - 2), str(x1 + 2), str(y1 + 2), "%g" % cell]
    else:
        f += ["--refine", "4", "6", "20", "%g" % ((12e-3 + 10e-3) * 1e3 + 4), "%g" % cell]
    return f


def runs():
    """(run name, case name, cell mm): every case at two fine cells (mm) for mesh convergence."""
    r = []
    for n, s in cases().items():
        r.append((n + "_c05", n, 0.5))
        r.append((n + "_c025", n, 0.25))
    return r


def gen():
    """Write every case's snapshot to OUT/<case>.json."""
    os.makedirs(OUT, exist_ok=True)
    for n, s in cases().items():
        json.dump(s["make"](), open(os.path.join(OUT, n + ".json"), "w"))


def jobs():
    """The submitted runs, run name -> farm job id, from OUT/jobs.json ({} when missing or unreadable)."""
    try:
        return json.load(open(JOBS))
    except (OSError, ValueError):
        return {}


def submit(only):
    """Submit to the farm every run not yet in jobs.json (ONLY: a regex on the run name), recording each job id."""
    gen()
    j = jobs()
    for rn, n, cell in runs():
        if rn in j or (only and not re.search(only, rn)):
            continue
        r = pc.farm("submit", os.path.join(OUT, n + ".json"), *flags(n, cases()[n], cell), "--label", "pg_" + rn, "--no-estimate")
        job = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
        if not job:
            print("FAILED", rn, r.stderr.strip()[-200:])
            continue
        j[rn] = job
        json.dump(j, open(JOBS, "w"), indent=1, sort_keys=True)
        print("submitted", rn, job)


def collect():
    """Fetch each submitted run's results from the farm into OUT/<run>, skipping runs that already have s11.s1p."""
    for rn, job in sorted(jobs().items()):
        dest = os.path.join(OUT, rn)
        if os.path.exists(os.path.join(dest, "s11.s1p")):
            continue
        r = pc.farm("results", job, "--dest", dest)
        print(rn, "fetched" if r.returncode == 0 else "not done yet")


def zin(s):
    """Input impedance (ohm) from a complex reflection coefficient against 50 ohm."""
    return 50 * (1 + s) / (1 - s)


def fit_L(data, lo=0.5, hi=2.5, open_pad=False):
    """Least squares on X(f): short: X = w L (through the origin); open: X = w L - 1/(w C). Returns (L nH, C pF or None)."""
    pts = [(2 * math.pi * f * 1e9, zin(s).imag) for f, s in data if lo <= f <= hi]
    if not open_pad:
        return sum(w * x for w, x in pts) / sum(w * w for w, x in pts) * 1e9, None
    # X = w L - u / w, u = 1/C: normal equations in (L, u)
    a11 = sum(w * w for w, x in pts)
    a12 = -len(pts)
    a22 = sum(1 / (w * w) for w, x in pts)
    b1 = sum(w * x for w, x in pts)
    b2 = -sum(x / w for w, x in pts)
    det = a11 * a22 - a12 * a12
    L = (b1 * a22 - a12 * b2) / det
    u = (a11 * b2 - a12 * b1) / det
    return L * 1e9, 1e12 / u


def table():
    """Print one line per finished run: fitted L (nH) and C (pF) for the pads, phase at f=0 and slope for the lines."""
    print("run                    h mm   L_nH   C_pF   |S11| mean   note")
    for rn, n, cell in runs():
        p = os.path.join(OUT, rn, "s11.s1p")
        if not os.path.exists(p):
            continue
        d = pc.read_s1p(p)
        s = cases()[n]
        if s["kind"] == "line":
            sl, ph = pc.phase_fit(d, 1.8, 3.2)
            print("%-22s %4.1f   phase(f=0) %.1f deg  slope %.1f deg/GHz" % (rn, s["h"] * 1e3, ph, sl))
        else:
            L, C = fit_L(d, open_pad=s["kind"] == "open")
            print("%-22s %4.1f  %6.3f %s  %.4f   L/h = %.3f nH/mm (mu0*0.5mm=%.3f)" % (rn, s["h"] * 1e3, L, "%6.3f" % C if C else "   -  ", pc.mean_mag(d, 0.5, 2.5), L / (s["h"] * 1e3), MU0 * 0.5e-3 * 1e9))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen")
    s = sub.add_parser("submit")
    s.add_argument("--only")
    sub.add_parser("collect")
    sub.add_parser("table")
    a = ap.parse_args()
    {"gen": gen, "submit": lambda: submit(a.only), "collect": collect, "table": table}[a.cmd]()
