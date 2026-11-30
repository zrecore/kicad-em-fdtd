#!/usr/bin/env python3
"""What imperfect homemade standards do to the measured resonances of the patch coupon.

A one-port open-short-load calibration makes the VNA's reading the bilinear map T that sends what the standards really
are (Go, Gs, Gl) to what the software believes (1, -1, 0), whatever the VNA and the cable do. So the effect of an
imperfect standard needs no VNA model: apply T to a known S11 and compare its dips.

  cal_error.py S11.s1p [--z0 50]     prints the shift of each |S11| dip and of their ratio for a range of standards

The element values are estimates, not measurements: an 0603 part has about 0.5 to 0.8 nH, so two in parallel have 0.25
to 0.4 and four 0.13 to 0.2; an open pad has some tens of femtofarad. A 1 % resistor pair is 50 +- 0.5 ohm.
"""

import argparse
import cmath
import math
import sys


def load(path):
    """(frequencies Hz, S11) of a real/imaginary one-port Touchstone file in Hz."""
    rows = [line.split() for line in open(path) if line[0] not in "!#"]
    return [float(r[0]) for r in rows], [complex(float(r[1]), float(r[2])) for r in rows]


def gamma(z, z0):
    """Reflection of an impedance; None is an ideal open."""
    return 1 if z is None else (z - z0) / (z + z0)


def standards(f, v, z0):
    """(Go, Gs, Gl) at f for a set of element values: co (F), ls (H), rl (ohm), ll (H)."""
    w = 2 * math.pi * f
    z_open = 1 / (1j * w * v["co"]) if v["co"] else None
    return gamma(z_open, z0), gamma(1j * w * v["ls"], z0), gamma(v["rl"] + 1j * w * v["ll"], z0)


def corrected(g, go, gs, gl):
    """T(g): the map with Go -> 1, Gs -> -1, Gl -> 0. Built from the cross ratio, which a bilinear map keeps."""
    k = (g - gl) * (go - gs) / ((g - gs) * (go - gl))  # the cross ratio (g, go; gl, gs)
    # for the ideal three points the same cross ratio is 2 x / (x + 1), so x = k / (2 - k)
    return k / (2 - k)


def dips(f, s):
    """|S11| dips below -3 dB as (frequency GHz, dB), refined by a parabola through three points."""
    m, out = [abs(x) for x in s], []
    for i in range(1, len(f) - 1):
        if m[i] < m[i - 1] and m[i] <= m[i + 1] and m[i] < 0.7:
            a, b, c = m[i - 1], m[i], m[i + 1]
            out.append(((f[i] + 0.5 * (f[1] - f[0]) * (a - c) / (a - 2 * b + c)) * 1e-9, 20 * math.log10(b)))
    return out


def selftest():
    """Ideal standards must change nothing, and each real standard must come out as the ideal one."""
    v = {"co": 50e-15, "ls": 0.3e-9, "rl": 49.0, "ll": 0.4e-9}
    go, gs, gl = standards(2.4e9, v, 50)
    ok = abs(corrected(go, go, gs, gl) - 1) < 1e-12 and abs(corrected(gl, go, gs, gl)) < 1e-12
    near = gs + 1e-9  # the map is 0/0 exactly at the short
    ok = ok and abs(corrected(near, go, gs, gl) + 1) < 1e-6
    g = cmath.rect(0.3, 1.0)
    return ok and abs(corrected(g, 1, -1, 0) - g) < 1e-12


def main():
    """Prints the table; exit 1 if the arithmetic's own check fails."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("s1p", nargs="?")
    ap.add_argument("--z0", type=float, default=50.0)
    a = ap.parse_args()
    if not selftest():
        print("cal_error: the selftest failed", file=sys.stderr)
        return 1
    if not a.s1p:
        print("cal_error: selftest ok")
        return 0
    f, s = load(a.s1p)
    true = dips(f, s)
    print("true dips:", ", ".join(f"{x:.4f} GHz {d:.1f} dB" for x, d in true))
    ideal = {"co": 0.0, "ls": 0.0, "rl": 50.0, "ll": 0.0}
    cases = [
        ("load 0.13 nH (four parts)", {"ll": 0.13e-9}), ("load 0.20 nH (four parts)", {"ll": 0.20e-9}),
        ("load 0.40 nH (two parts)", {"ll": 0.40e-9}), ("load 0.80 nH (one part)", {"ll": 0.80e-9}),
        ("load 49.5 ohm", {"rl": 49.5}), ("load 47 ohm", {"rl": 47.0}), ("open 30 fF", {"co": 30e-15}),
        ("open 100 fF", {"co": 100e-15}), ("short 0.25 nH", {"ls": 0.25e-9}), ("short 0.40 nH", {"ls": 0.40e-9}),
        ("typical: 50 fF, 0.2 nH, 49.8 ohm + 0.16 nH", {"co": 50e-15, "ls": 0.2e-9, "rl": 49.8, "ll": 0.16e-9}),
        ("bad: 100 fF, 0.4 nH, 49 ohm + 0.8 nH", {"co": 100e-15, "ls": 0.4e-9, "rl": 49.0, "ll": 0.8e-9}),
    ]  # fmt: skip
    for name, change in cases:
        v = {**ideal, **change}
        got = dips(f, [corrected(x, *standards(q, v, a.z0)) for q, x in zip(f, s)])
        if len(got) != len(true):
            print(f"{name:45s} changes the number of dips: {got}")
            continue
        shift = ", ".join(f"{100 * (y[0] / x[0] - 1):+.3f} %" for x, y in zip(true, got))
        ratio = 100 * ((got[-1][0] / got[0][0]) / (true[-1][0] / true[0][0]) - 1)
        print(f"{name:45s} dips {shift}   ratio {ratio:+.3f} %")
    return 0


if __name__ == "__main__":
    sys.exit(main())
