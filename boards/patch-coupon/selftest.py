#!/usr/bin/env python3
"""Checks of the patch coupon's generator that need no solver and no KiCad: geometry, one hole, and that the board file
and the solver snapshot describe the same copper. Exit 1 on the first failure."""

import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate as g  # noqa: E402

FAILED = []


def check(what, ok, detail=""):
    """Prints one check and remembers a failure."""
    print("ok  " if ok else "FAIL", what, detail)
    if not ok:
        FAILED.append(what)


def area(ring):
    """Area of a ring, mm^2."""
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))) / 2


def rings(text, layer):
    """The filled polygons of a layer in a board file."""
    out = []
    for block in re.findall(r'\(filled_polygon \(layer "%s"\) \(pts (.*?)\)\)\)' % re.escape(layer), text):
        out.append([(float(x), float(y)) for x, y in re.findall(r"\(xy ([-\d.]+) ([-\d.]+)", block)])
    return out


def main():
    """Every check, on the default design and on one with other frequencies."""
    for args in ({}, {"f10": 1.25, "f01": 1.40}, {"margin": 6.0}):
        d = g.design(**args)
        t = g.board_text(d)
        name = str(args or "default")
        want = (args.get("f10", 2.40), args.get("f01", 2.75))
        check(
            name + ": the cavity model gives the wanted modes within 0.1 %",
            all(abs(a / b - 1) < 1e-3 for a, b in zip(d["f_cavity"], want)),
        )
        check(name + ": exactly one drilled hole", t.count("(drill ") == 1 and "(via " not in t)
        x0, y0, x1, y1 = d["patch"]
        r = g.PIN_PAD / 2
        inside = x0 + r < d["pin"][0] < x1 - r and y0 + r < d["pin"][1] < y1 - r
        check(name + ": the hole and its pad lie inside the patch", inside, str(d["pin"]))
        check(
            name + ": the pin is off both center lines",
            abs(d["pin"][0] - d["board"][0] / 2) > 1 and abs(d["pin"][1] - d["board"][1] / 2) > 1,
        )
        check(
            name + ": the ground opening clears the pad by the fab's space",
            (g.B_CLEAR - g.PIN_PAD) / 2 > 0.1524,
        )
        corner = math.hypot(g.LEG_PITCH - g.LEG_PAD / 2, g.LEG_PITCH - g.LEG_PAD / 2)
        check(name + ": the leg pads clear the ground opening", corner > g.B_CLEAR / 2, "%.2f mm" % corner)
        check(
            name + ": the ground net has pads, so a refill keeps its zone",
            t.count('(net 1 "GND") (uuid') == 4,
        )
        check(
            name + ": copper keeps the edge keepout",
            min(x0, y0, d["board"][0] - x1, d["board"][1] - y1) >= 0.381 and g.EDGE_INSET >= 0.381,
        )
        f, b = rings(t, "F.Cu"), rings(t, "B.Cu")
        check(name + ": the board has one patch and one ground", len(f) == 1 and len(b) == 1)
        s = g.snapshot(d, "pin")
        sf = [[(x * 1e3, y * 1e3) for x, y in c["polygon"]] for c in s["copper"] if c["layer"] == "F.Cu"]
        check(
            name + ": the board's three marks are in the solver's model",
            t.count('(layer "F.Cu") (uuid') - 1 == 3 and len(sf) == 4,
        )
        corner = [(x, y) for x, y in rings(t, "B.Cu")[0] if x < g.BARE - 0.1 and y < g.BARE - 0.1]
        check(name + ": the bare corner has no ground copper", not corner)
        gap = min(abs(m[0][0] - x1) if m[0][0] > x1 else x0 - m[1][0] for m in g.marks(d))
        check(name + ": the marks keep clear of the patch", gap >= 2.0, f"{gap:.1f} mm")
        back = [c for c in s["copper"] if c["layer"] == "B.Cu" and "holes" in c][0]
        sb = area([(x * 1e3, y * 1e3) for x, y in back["polygon"]]) - area(
            [(x * 1e3, y * 1e3) for x, y in back["holes"][0]]
        )
        check(
            name + ": board and snapshot agree on the patch area",
            abs(area(f[0]) / area(sf[0]) - 1) < 1e-4,
            "%.2f mm2" % area(f[0]),
        )
        check(
            name + ": board and snapshot agree on the ground area",
            abs(area(b[0]) / sb - 1) < 1e-4,
            "%.2f mm2" % sb,
        )
        check(
            name + ": the polygon circle has the circle's area",
            abs(area(g.circle(0, 0, 2)) / math.pi - 1) < 1e-9,
        )
        p = s["ports"][0]
        gap = (p["b"][0] - p["a"][0]) * 1e3
        check(
            name + ": the pin port spans the opening, copper to copper",
            abs(gap - (g.B_CLEAR - g.PIN_PAD) / 2) < 1e-9,
            "%.3f mm" % gap,
        )
        check(
            name
            + ": the pin port is one edge wide (a wide one across the round gap reads a false loss of 10 ohm)",
            p["width"] == 0.0,
            "%.3f mm" % (p["width"] * 1e3),
        )
        check(name + ": text parentheses balance", t.count("(") == t.count(")"))
        check(name + ": the same design gives the same file", g.board_text(g.design(**args)) == t)
    c = g.cal_design()
    t = g.cal_text(c)
    px, py = c["pin"]
    check("calibration: one pin hole of the patch board's size", t.count(f"(drill {g.PIN_HOLE})") == 1)
    check("calibration: the jack is the patch board's, to the character", g.jack_text(c["pin"]) in t)
    check("calibration: four parts, 200 ohm each makes 50", len(c["parts"]) == 4)
    for q in c["parts"]:
        near, far = math.dist(q["in"], (px, py)), math.dist(q["out"], (px, py))
        check(f"calibration: {q['ref']} touches the pin pad", near - 0.4 < g.PIN_PAD / 2)
        check(
            f"calibration: {q['ref']} reaches the top ground",
            far + 0.4 > g.CAL_GND_IN and far - 0.4 >= g.CAL_GND_IN - 1e-9,
        )
        check(
            f"calibration: {q['ref']}'s inner pad clears the top ground",
            g.CAL_GND_IN - (near + 0.4) > 0.1524,
            f"{g.CAL_GND_IN - near - 0.4:.2f} mm",
        )
    s = g.cal_snapshot(c)
    joined = {v["net"] for v in s["vias"]}
    check(
        "calibration: the snapshot has the pin and the stitching",
        joined == {"RF", "GND"} and len(s["vias"]) == 1 + len(c["vias"]),
    )
    check(
        "calibration: every part has two pads on two nets",
        all({q["net"] for q in k["pads"]} == {"RF", "GND"} for k in s["components"]),
    )
    print("patch coupon generator:", "FAILED: " + "; ".join(FAILED) if FAILED else "ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
