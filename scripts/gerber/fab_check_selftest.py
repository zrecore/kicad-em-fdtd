#!/usr/bin/env python3
"""Scenarios of the fab-output check (scripts/gerber/fab_check.py) on synthetic boards: the snapshot
and the Gerbers are drawn from one list of rectangles, then one fault is planted per scenario. Each
check is GIVEN / WHEN / THEN with its tolerance in the THEN. Needs numpy (skipped without it).
Run: python3 scripts/gerber/fab_check_selftest.py"""

import copy
import io
import json
import math
import os
import re
import shutil
import sys

try:
    import numpy  # noqa: F401
except ImportError:
    print("fab check: skipped (numpy is not installed)")
    sys.exit(0)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import fab_check  # noqa: E402

OUT = os.path.join(REPO, "out", "fab-check-selftest")
PAGE = (
    100.0  # the board's top-left corner on the layout's page, mm (KiCad puts boards there; Gerbers keep it)
)
W, H = 30.0, 20.0  # board mm
DIEL = 1.5  # mm


def check(name, ok, detail=""):
    """One scenario's verdict; stops at the first failure."""
    print(("ok   " if ok else "FAIL ") + name + (" [" + detail + "]" if detail else ""))
    if not ok:
        sys.exit(1)


def put(path, text):
    """Writes text to path."""
    with open(path, "w") as f:
        f.write(text)


def board():
    """The synthetic board: copper rectangles (layer, net, owner, x0, y0, x1, y1 board mm, y down), vias
    and parts."""
    cu = [
        ("F.Cu", "SIG", "", 5.0, 9.5, 25.0, 10.5),  # a line
        ("F.Cu", "SIG", "R1", 11.7, 14.7, 12.3, 15.3),  # R1: two nets, a gap between the pads
        ("F.Cu", "GND", "R1", 13.7, 14.7, 14.3, 15.3),
        ("F.Cu", "SIG", "L1", 17.7, 14.7, 18.3, 15.3),  # L1: one net, its pads joined by a link
        ("F.Cu", "SIG", "L1", 19.7, 14.7, 20.3, 15.3),
        ("F.Cu", "SIG", "", 18.0, 14.8, 20.0, 15.2),
        ("F.Cu", "SIG", "NT1", 23.7, 14.7, 24.3, 15.3),  # NT1: a net tie, its pads overlap
        ("F.Cu", "GND", "NT1", 23.7, 15.2, 24.3, 15.8),
        ("B.Cu", "GND", "", 1.0, 1.0, 29.0, 19.0),  # the bottom pour
    ]
    vias = [(3.0, 3.0), (27.0, 3.0), (3.0, 17.0)]
    parts = [
        ("R1", "SIG", 12.0, 15.0, "GND", 14.0, 15.0),
        ("L1", "SIG", 18.0, 15.0, "SIG", 20.0, 15.0),
        ("NT1", "SIG", 24.0, 15.0, "GND", 24.0, 15.5),
    ]
    return {"cu": cu, "vias": vias, "parts": parts, "layers": ["F.Cu", "B.Cu"], "diel": [DIEL]}


def snapshot(b):
    """The snapshot of board b (metres on the page, y down)."""
    m = lambda x, y: [(PAGE + x) / 1e3, (PAGE + y) / 1e3]  # noqa: E731
    stack = [{"name": b["layers"][0], "kind": "copper", "thickness": 35e-6}]
    for k, name in enumerate(b["layers"][1:]):
        stack += [
            {"name": f"d{k}", "kind": "dielectric", "thickness": b["diel"][k] / 1e3, "epsilon_r": 4.5},
            {"name": name, "kind": "copper", "thickness": 35e-6},
        ]
    return {
        "format": "kicad-em-fdtd.snapshot",
        "version": 1,
        "board": {"name": "synthetic"},
        "outline": [m(0, 0), m(W, 0), m(W, H), m(0, H)],
        "stackup": stack,
        "copper": [
            {
                "layer": la,
                "net": n,
                "owner": o,
                "polygon": [m(x0, y0), m(x1, y0), m(x1, y1), m(x0, y1)],
                "holes": [],
            }
            for la, n, o, x0, y0, x1, y1 in b["cu"]
        ],
        "vias": [
            {
                "x": (PAGE + x) / 1e3,
                "y": (PAGE + y) / 1e3,
                "diameter": 0.0006,
                "drill": 0.0003,
                "net": "GND",
                "owner": "",
            }
            for x, y in b["vias"]
        ],
        "components": [
            {
                "ref": r,
                "value": "",
                "layer": "F.Cu",
                "x": (PAGE + ax) / 1e3,
                "y": (PAGE + ay) / 1e3,
                "pads": [
                    {"number": "1", "net": na, "x": (PAGE + ax) / 1e3, "y": (PAGE + ay) / 1e3},
                    {"number": "2", "net": nb, "x": (PAGE + bx) / 1e3, "y": (PAGE + by) / 1e3},
                ],
            }
            for r, na, ax, ay, nb, bx, by in b["parts"]
        ],
    }


def region(x0, y0, x1, y1, ox, oy):
    """A Gerber region (G36/G37) of a board-mm rectangle; the file is mm, 6 decimals, y up, origin
    offset (ox, oy)."""
    c = lambda x, y: f"X{round((PAGE + x + ox) * 1e6)}Y{round((-(PAGE + y) + oy) * 1e6)}"  # noqa: E731
    return (
        f"G36*\n{c(x0, y0)}D02*\n{c(x1, y0)}D01*\n{c(x1, y1)}D01*\n{c(x0, y1)}D01*\n{c(x0, y0)}D01*\nG37*\n"
    )


def write_gerbers(
    b,
    folder,
    ox=0.0,
    oy=0.0,
    extra=(),
    clear=(),
    holes_extra=(),
    drop_holes=(),
    profile=(W, H),
    job_diel=None,
    skip_layers=(),
):
    """Gerbers, job file and drill file of board b in folder. extra / clear: (layer, x0, y0, x1, y1) drawn
    on / cut out of a layer in the Gerbers only; holes_extra / drop_holes: drill holes added / via holes
    left out."""
    os.makedirs(folder)
    head = "%FSLAX36Y36*%\n%MOMM*%\n%ADD10C,0.600*%\n%ADD11C,0.100*%\n"
    files = []
    for n, la in enumerate(b["layers"], 1):
        if la in skip_layers:
            continue
        body = "%LPD*%\n" + "".join(region(*r[3:], ox, oy) for r in b["cu"] if r[0] == la)
        body += "".join(region(*e[1:], ox, oy) for e in extra if e[0] == la)
        body += "D10*\n" + "".join(
            f"X{round((PAGE + x + ox) * 1e6)}Y{round((-(PAGE + y) + oy) * 1e6)}D03*\n" for x, y in b["vias"]
        )
        if any(c[0] == la for c in clear):
            body += "%LPC*%\n" + "".join(region(*c[1:], ox, oy) for c in clear if c[0] == la)
        name = f"syn-{la.replace('.', '_')}.gbr"
        side = "Top" if n == 1 else "Bot" if n == len(b["layers"]) else "Inr"
        put(os.path.join(folder, name), f"%TF.FileFunction,Copper,L{n},{side}*%\n" + head + body + "M02*\n")
        files.append({"Path": name, "FileFunction": f"Copper,L{n},{side}", "FilePolarity": "Positive"})
    pw, ph = profile
    c = lambda x, y: f"X{round((PAGE + x + ox) * 1e6)}Y{round((-(PAGE + y) + oy) * 1e6)}"  # noqa: E731
    put(
        os.path.join(folder, "syn-Edge_Cuts.gm1"),
        "%TF.FileFunction,Profile,NP*%\n"
        + head
        + f"D11*\n{c(0, 0)}D02*\n{c(pw, 0)}D01*\n{c(pw, ph)}D01*\n{c(0, ph)}D01*\n"
        f"{c(0, 0)}D01*\nM02*\n",
    )
    files.append({"Path": "syn-Edge_Cuts.gm1", "FileFunction": "Profile,NP", "FilePolarity": "Positive"})
    diel = job_diel if job_diel is not None else b["diel"]
    ms = [{"Type": "Copper", "Thickness": 0.035}]
    for d in diel:
        ms += [{"Type": "Dielectric", "Thickness": d}, {"Type": "Copper", "Thickness": 0.035}]
    put(os.path.join(folder, "syn-job.gbrjob"), json.dumps({"FilesAttributes": files, "MaterialStackup": ms}))
    holes = [h for k, h in enumerate(b["vias"]) if k not in drop_holes] + list(holes_extra)
    put(
        os.path.join(folder, "syn.drl"),
        "M48\n; FORMAT={-:-/ absolute / metric / decimal}\nMETRIC\nT1C0.300\n%\nG90\nT1\n"
        + "".join(f"X{PAGE + x + ox:.3f}Y{-(PAGE + y) + oy:.3f}\n" for x, y in holes)
        + "M30\n",
    )


def run(b, name, snap=None, **kw):
    """Writes the Gerbers of b (with kw's faults) and compares them with snap (default: b's snapshot);
    returns (rows, exit code)."""
    folder = os.path.join(OUT, name)
    write_gerbers(b, folder, **kw)
    try:
        rows = fab_check.compare(snap or snapshot(b), fab_check.Path(folder))
    except fab_check.NotDone as e:
        rows = [(fab_check.NOT_DONE, "fab check", str(e))]
    code = fab_check.report(rows, out=io.StringIO())
    return rows, code


def near(detail, x, y, tol):
    """True when the first location a FAIL row reports ('largest at ... (x, y) mm') is within tol mm of
    (x, y)."""
    m = re.search(r"largest at .*?\((-?[\d.]+), (-?[\d.]+)\) mm", detail)
    return bool(m) and math.hypot(float(m.group(1)) - x, float(m.group(2)) - y) <= tol


def rows_of(rows, status, word=""):
    """The rows with this status whose check names word."""
    return [r for r in rows if r[0] == status and word in r[1]]


def main():
    """The scenarios."""
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    b = board()
    rows, code = run(b, "match")
    check(
        "GIVEN Gerbers drawn from the snapshot's own copper WHEN compared THEN it passes with no FAIL and "
        "no note "
        "(0 differing pixels away from edges, 3 of 3 vias drilled)",
        code == 0
        and not rows_of(rows, "FAIL")
        and not rows_of(rows, "note")
        and "3 of 3" in rows_of(rows, "ok", "vias")[0][2],
        str([r for r in rows if r[0] != "ok"]),
    )
    rows, code = run(b, "aux-origin", ox=-80.0, oy=95.0)
    check(
        "GIVEN the same Gerbers written from another origin (an auxiliary origin) WHEN compared THEN it "
        "still passes "
        "and reports the offset",
        code == 0 and "(-80.000, +95.000)" in rows_of(rows, "ok", "frame")[0][2],
        rows_of(rows, "ok", "frame")[0][2],
    )
    rows, code = run(b, "sliver-015", extra=[("F.Cu", 5.0, 5.0, 8.0, 5.15)])
    f = rows_of(rows, "FAIL", "F.Cu")
    check(
        "GIVEN a 0.15 mm wide sliver only in the Gerber WHEN compared THEN F.Cu FAILs, the copper is 'only "
        "in the "
        "Gerber', and the largest block is within 1 mm of the sliver's middle (6.5, 5.1)",
        code == 1 and bool(f) and "only in the Gerber" in f[0][2] and near(f[0][2], 6.5, 5.1, 1.0),
        f[0][2] if f else str(rows),
    )
    rows, code = run(b, "sliver-005", extra=[("F.Cu", 5.0, 5.0, 8.0, 5.05)])
    check(
        "GIVEN a 0.05 mm sliver (under the stated limit) WHEN compared THEN it is NOT caught (the edge band "
        "hides "
        "features under about 0.1 mm at 0.02 mm pixels; fabs make nothing that narrow)",
        code == 0,
        str(rows_of(rows, "FAIL")),
    )
    rows, code = run(b, "cut-line", clear=[("F.Cu", 10.0, 9.4, 10.2, 10.6)])
    f = rows_of(rows, "FAIL", "F.Cu")
    check(
        "GIVEN a 0.2 mm cut across the line only in the Gerber WHEN compared THEN F.Cu FAILs with copper "
        "'only in "
        "the model'",
        code == 1 and bool(f) and " 0 px only in the model" not in f[0][2] and near(f[0][2], 10.1, 10.0, 1.0),
        f[0][2] if f else str(rows),
    )
    rows, code = run(b, "holes", drop_holes=[1], holes_extra=[(15.0, 3.0)])
    v = rows_of(rows, "FAIL", "vias")
    check(
        "GIVEN one via without its drill hole and one extra (mounting) hole WHEN compared THEN the vias "
        "FAIL (2 of 3) "
        "and the extra hole is counted, not failed",
        code == 1 and v and "2 of 3" in v[0][2] and "1 other hole" in v[0][2],
        v[0][2] if v else str(rows),
    )
    rows, code = run(b, "outline", profile=(31.0, 20.0))
    check(
        "GIVEN a board edge 1 mm wider than the snapshot's outline WHEN compared THEN it is NOT DONE (exit "
        "2), not a "
        "pass",
        code == 2 and "not the same board" in rows[-1][2],
        str(rows),
    )
    rows, code = run(b, "no-bottom", skip_layers=["B.Cu"])
    check(
        "GIVEN no Gerber for B.Cu WHEN compared THEN it is NOT DONE and names B.Cu",
        code == 2 and "B.Cu" in rows[-1][2],
        str(rows),
    )
    nolink = copy.deepcopy(b)
    nolink["cu"] = [
        r for r in b["cu"] if not (r[1] == "SIG" and r[3] == 18.0)
    ]  # L1's link gone, from both sides
    rows, code = run(nolink, "no-link")
    n = rows_of(rows, "note", "L1")
    check(
        "GIVEN a part whose two pads are on one net and no copper joins them (in the model and the Gerbers "
        "alike) "
        "WHEN compared THEN it is a note naming L1, never a FAIL (a part fitted later is legal)",
        code == 0 and n and "pads on one net" in n[0][1],
        str(rows),
    )
    sliver = copy.deepcopy(b)
    sliver["cu"].append(
        ("F.Cu", "GND2", "", 12.9, 14.0, 13.1, 16.0)
    )  # a third net across R1's gap, on both sides
    rows, code = run(sliver, "third-net")
    n = rows_of(rows, "note", "R1")
    check(
        "GIVEN copper of a third net across the gap between a part's pads WHEN compared THEN a note names "
        "the part "
        "and the net from the model (GND2), never a FAIL",
        code == 0 and bool(n) and "GND2 in the model" in n[0][2],
        str(rows),
    )
    own = copy.deepcopy(b)
    own["cu"].append(("F.Cu", "SIG", "", 12.0, 14.9, 13.2, 15.1))  # R1's own SIG track running into its gap
    rows, code = run(own, "own-net-track")
    check(
        "GIVEN a track of the part's own net running into the gap between its pads (in the model and the "
        "Gerbers alike) WHEN compared THEN there is no note on that part (routing, not a third net)",
        code == 0 and not rows_of(rows, "note", "R1"),
        str(rows_of(rows, "note")),
    )
    rows, code = run(b, "job-stack", job_diel=[0.8])
    n = rows_of(rows, "note", "job file")
    check(
        "GIVEN a job file whose dielectric is 0.8 mm and a model of 1.5 mm WHEN compared THEN a note says "
        "the stacks "
        "differ (tolerance 1 %), and 'board to order' states the model's 1.500 mm",
        code == 0 and n and "1.500 mm" in rows_of(rows, "ok", "board to order")[0][2],
        str(rows),
    )
    four = copy.deepcopy(b)
    four["layers"] = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    four["diel"] = [0.2, 1.1, 0.2]
    four["cu"].append(("In1.Cu", "GND", "", 1.0, 1.0, 29.0, 19.0))
    four["cu"].append(("In2.Cu", "PWR", "", 2.0, 2.0, 28.0, 18.0))
    rows, code = run(four, "four-layer", extra=[("In2.Cu", 6.0, 0.2, 9.0, 0.6)])
    f = rows_of(rows, "FAIL")
    check(
        "GIVEN a four-layer board with copper added only on the second inner layer's Gerber WHEN compared "
        "THEN only "
        "In2.Cu FAILs (layers mapped by the job file's L1..L4)",
        code == 1 and len(f) == 1 and "In2.Cu" in f[0][1],
        str(f),
    )
    shutil.rmtree(OUT, ignore_errors=True)
    print("fab check: ok")


if __name__ == "__main__":
    main()
