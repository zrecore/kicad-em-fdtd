#!/usr/bin/env python3
"""The coupon's two resonances as complex poles of its input impedance, from a rational fit (numpy).

Why poles and not |S11| minima: a minimum depends on the match, so a nanohenry in the feed moves it by tenths of a
percent. Why poles of Z and not of S11: a series feed reactance adds to Z and leaves its poles where they are, while
the poles of S11 are those of the antenna loaded by 50 ohm and move with it. A line in front (a connector, a cable)
does move the poles of Z, so a measurement is calibrated to the same plane first.

The fit is the Sanathanan-Koerner iteration, IEEE Trans. Automatic Control 8(1):56-58, 1963,
doi:10.1109/TAC.1963.1105517 (contents not read): Z = N(s)/D(s) in a scaled frequency, each round weighted with the
previous |D|. The order is raised until the two wanted modes stop moving; a ratio read before that looks repeatable
from feed to feed and is off (docs/lessons.md, 29: order 3 read 1.1407, settled 1.1415). Nothing is printed as a
result if the fit never settles.

  poles.py S11.s1p ... [--near F1 F2] [--band LO HI] [--orders]
"""

import argparse
import sys

import numpy as np


def load(path):
    """(f in GHz, S11) of a real/imaginary one-port Touchstone file in Hz."""
    rows = [line.split() for line in open(path) if line[0] not in "!#"]
    return np.array([float(r[0]) for r in rows]) * 1e-9, np.array(
        [float(r[1]) + 1j * float(r[2]) for r in rows]
    )


def fit(f, s, order, rounds=30):
    """Poles (complex f in GHz; the imaginary part is the half width) of the best N/D of this order, and the fit's rms.
    The reweighting halves the effect of noise in most cases tried and does nothing on clean data, so the selftest
    does not cover it."""
    mid, half = (f[0] + f[-1]) / 2, (f[-1] - f[0]) / 2
    x = (f - mid) / half  # -1..1, so powers stay small
    basis = np.polynomial.chebyshev.chebvander(x, order)
    weight = np.ones_like(x)
    for _ in range(rounds):
        # N(x) - s D(x) = 0 with D's leading coefficient 1, in least squares weighted by the last |D|
        a = np.hstack([basis, -s[:, None] * basis[:, :-1]]) * weight[:, None]
        sol = np.linalg.lstsq(a, s * basis[:, -1] * weight, rcond=None)[0]
        num, den = sol[: order + 1], np.append(sol[order + 1 :], 1.0)
        weight = 1 / np.abs(basis @ den)
    model = (basis @ num) / (basis @ den)
    roots = np.polynomial.chebyshev.chebroots(den) * half + mid
    return roots, float(np.sqrt(np.mean(np.abs(model - s) ** 2)))


def wanted(f, z, order, near):
    """The pole nearest each frequency of `near` (GHz) at this order, or None if one has no pole within 2 % of it
    with a quality factor of at least 8."""
    roots, _ = fit(f, z, order)
    good = [p for p in roots if abs(p.imag) > 0 and p.real / (2 * abs(p.imag)) > 8]
    out = [min(good, key=lambda p: abs(p.real - w), default=None) for w in near]
    return None if any(p is None or abs(p.real / w - 1) > 0.02 for p, w in zip(out, near)) else out


def settled(f, z, near, tol=1e-5, orders=range(3, 16), runs=3):
    """(order, poles) of the first of `runs` successive orders whose poles' frequencies agree within `tol`, or None
    if the fit never settles: then there is no result to report."""
    last = []
    for n in orders:
        p = wanted(f, z, n, near)
        last = last[-(runs - 1) :] + [(n, p)] if p else []
        if len(last) == runs and all(
            abs(q.real / r.real - 1) < tol for _, qs in last[1:] for q, r in zip(qs, last[0][1])
        ):
            return last[0]
    return None


def synthetic(noise=0.0):
    """(f, Z, true poles): two modes in the band, four others outside it and a series 1 nH, as a patch has them;
    `noise` is added to Z in ohms (rms, a fixed seed)."""
    f = np.linspace(2.0, 3.0, 1001)
    poles = [2.305 + 0.03j, 2.630 + 0.04j]
    z = 2j * np.pi * f * 1.0 / 50
    for p, k in zip(poles + [1.2 + 0.02j, 3.6 + 0.05j, 4.1 + 0.06j, 5.2 + 0.07j], (1, 1.2, 0.8, 1.5, 1.1, 1)):
        z = z + 0.03j * k * (1 / (f - p) + 1 / (f + np.conj(p)))  # and the mirror pole of a real signal
    g = np.random.default_rng(1)
    return f, z + noise / 50 * (g.standard_normal(f.size) + 1j * g.standard_normal(f.size)), poles


def selftest():
    """Failures, as text: the settled poles are the true ones, a low order is measurably wrong on the same data (so the
    check can fail), and data with noise is refused, not reported."""
    bad = []
    f, z, want = synthetic()
    got = settled(f, z, [p.real for p in want])
    if not got or any(abs(a.real / b.real - 1) > 1e-5 for a, b in zip(got[1], want)):
        bad.append(f"the settled poles are not the true ones: {got}")
    low = wanted(f, z, 3, [p.real for p in want])
    if low and all(abs(a.real / b.real - 1) < 1e-5 for a, b in zip(low, want)):
        bad.append("order 3 is already exact, so this data cannot show that settling matters")
    f, z, want = synthetic(noise=2.0)
    if settled(f, z, [p.real for p in want]):
        bad.append("noise of 2 ohm was reported as settled")
    return bad


def main():
    """Prints the settled modes and their ratio for each file; exit 1 if the selftest fails or a file never settles."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("s1p", nargs="*")
    ap.add_argument("--near", type=float, nargs=2, default=[2.305, 2.630], help="where to look, GHz")
    ap.add_argument("--band", type=float, nargs=2, default=[2.0, 3.0], help="fitted on this band, GHz")
    ap.add_argument("--orders", action="store_true", help="also print the ratio at every order from 3 to 15")
    a = ap.parse_args()
    bad = selftest()
    if bad:
        print("poles: the selftest failed: " + "; ".join(bad), file=sys.stderr)
        return 1
    if not a.s1p:
        print("poles: selftest ok")
    for path in a.s1p:
        f, s = load(path)
        k = (f >= a.band[0]) & (f <= a.band[1])
        f, z = f[k], (1 + s[k]) / (1 - s[k])
        if a.orders:
            for n in range(3, 16):
                p = wanted(f, z, n, a.near)
                print(f"  order {n:2d}  " + (f"{p[1].real / p[0].real:.5f}" if p else "-"))
        got = settled(f, z, a.near)
        if not got:
            print(f"{path[-44:]:44s} never settles: no result")
            bad.append(path)
            continue
        text = "  ".join(f"{p.real:.5f} GHz (Q {p.real / (2 * abs(p.imag)):.0f})" for p in got[1])
        print(f"{path[-44:]:44s} from order {got[0]}  {text}  ratio {got[1][1].real / got[1][0].real:.5f}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
