#!/usr/bin/env python3
"""Reads the driven port's voltage record of a run (port_record.f64, written when the setting port_record is
on) and reports how its ringing dies away: the envelope's decay rate and loaded Q, the decay in each third of
the ringing, any nulls of the envelope (two close modes beat, and the stop rule can end a run in a null:
docs/trust.md, the stop-rule row), the modes the ringing holds, and a short-time spectrum.

  port_record.py info RECORD_OR_RUN_DIR             the header (standard library only)
  port_record.py check RUN_DIR [--tol T]            S11 recomputed from the record against the run's s11.s1p
  port_record.py scan RECORD_OR_RUN_DIR [--null-db DB] [--window-ns NS] [--stft-csv FILE] [--json]
  port_record.py --selftest

The format (version 1, written by src/app/port_record.cpp): 8 bytes "EMFDTDPR", a little-endian uint32
version, a little-endian uint32 header length H (a multiple of 8), H bytes of a JSON object padded with
spaces, then the columns named by the header's "columns", each "steps" little-endian float64 values, one
column after the other. Sample n of a column is at time (n + time_offset_steps[column]) * dt_s: the voltage
and each strip after step n, at (n + 1) dt; the source voltage Vs at mid-step, (n + 1/2) dt
(src/fdtd/sparam.hpp). S11 = 2 V(f) / Vs(f) - 1, each transform with its own time stamps, is what the run
reported.

`scan` judges only the ringing: from the end of the source pulse (8 tau, tau = 1.1 / excitation width, as
sim::bandPulse) plus 4 / width for the band filter to settle, to 4 / width before the record's end (the
filter's response to the abrupt end of the record reaches that far back). It filters the voltage to the
excitation band (flat inside, Gaussian skirts half the band wide, so its impulse response dies within that
margin and noise above the band, from fp32 rounding, is gone), takes the envelope of the analytic signal,
fits a line to it in dB (refitted on what lies within 3 dB under the line, so narrow nulls do not tilt it)
and reads the nulls from what is left. A record whose ringing is shorter than the beat period of two
modes cannot show their beat: the report always says the smallest mode spacing this record could show, and
the spacing below which a beat lasts longer than the stop rule's window. "No null" is therefore not "no
close modes". `scan` needs NumPy; `check` uses it when present (pure Python otherwise, slow on long records).
Exit status: 0; 1 when `check` finds a difference; 2 on a bad command line or an unreadable record.
"""

import argparse
import array
import cmath
import json
import math
import os
import struct
import sys

MAGIC = b"EMFDTDPR"
VERSION = 1
FILE_NAME = "port_record.f64"


def resolve(path):
    """The record's path: `path` itself, or the record inside a run folder."""
    return os.path.join(path, FILE_NAME) if os.path.isdir(path) else path


def read_record(path):
    """(header dict, {column name: array of float}) from a record file or run folder; raises ValueError on a
    file that is not a version 1 record or is cut short."""
    with open(resolve(path), "rb") as f:
        data = f.read()
    if len(data) < 16 or data[:8] != MAGIC:
        raise ValueError("not a port record (no EMFDTDPR magic)")
    version, hlen = struct.unpack_from("<II", data, 8)
    if version != VERSION:
        raise ValueError(f"port record version {version}, this reader knows {VERSION}")
    header = json.loads(data[16 : 16 + hlen].decode("utf-8"))
    steps, names = int(header["steps"]), header["columns"]
    body = data[16 + hlen :]
    if len(body) != 8 * steps * len(names):
        raise ValueError(
            f"the record holds {len(body)} bytes of data, its header says {8 * steps * len(names)}"
        )
    cols = {}
    for c, name in enumerate(names):
        a = array.array("d")
        a.frombytes(body[8 * steps * c : 8 * steps * (c + 1)])
        if sys.byteorder == "big":
            a.byteswap()
        cols[name] = a
    return header, cols


def write_record(path, header, cols):
    """Writes a record in the format above (for the selftest, and a description of the format in code):
    `header` without steps and columns, which are taken from `cols` (an ordered {name: list of float})."""
    names = list(cols)
    h = dict(header, steps=len(cols[names[0]]), columns=names)
    text = json.dumps(h, sort_keys=True).encode("utf-8")
    text += b" " * (-len(text) % 8)
    with open(path, "wb") as f:
        f.write(MAGIC + struct.pack("<II", VERSION, len(text)) + text)
        for name in names:
            a = array.array("d", cols[name])
            if sys.byteorder == "big":
                a.byteswap()
            f.write(a.tobytes())


def cmd_info(path):
    """Prints the header's facts: steps, time step, length in time, strips, how the run ended, size."""
    h, _ = read_record(path)
    steps, dt = h["steps"], h["dt_s"]
    print(
        f"port {h.get('port', '?')}: {steps} steps of {dt * 1e12:.6g} ps ({steps * dt * 1e9:.4g} ns), "
        f"{h['strips']} strip(s), {h['ended']}"
    )
    print("columns: " + ", ".join(h["columns"]))
    sw, ex = h["sweep_hz"], h["excitation_hz"]
    print(
        f"sweep {sw[0] * 1e-9:.6g} to {sw[1] * 1e-9:.6g} GHz, excitation {ex[0] * 1e-9:.6g} to "
        f"{ex[1] * 1e-9:.6g} GHz, stop window {h['stop_window_s'] * 1e9:.4g} ns, "
        f"level at the end {h['level']:.3g}"
    )
    print(f"size: {os.path.getsize(resolve(path))} bytes")
    return 0


def dft(values, dt, offset, freqs):
    """sum_n values[n] exp(-j 2 pi f (n + offset) dt) at each frequency, as the solver's RunningDft
    (fdtd/dft.hpp)."""
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        v = np.asarray(values, dtype=float)
        t = (np.arange(len(v)) + offset) * dt
        return [complex(np.sum(v * np.exp(-2j * math.pi * f * t))) for f in freqs]
    out = []
    for f in freqs:
        w = -2j * math.pi * f * dt
        out.append(sum(x * cmath.exp(w * (n + offset)) for n, x in enumerate(values)))
    return out


def s11_from_record(h, cols, freqs):
    """S11 at `freqs` (Hz) from the record, as fdtd::s11FromPort computes it."""
    dt, off = h["dt_s"], h["time_offset_steps"]
    v = dft(cols["voltage"], dt, off["voltage"], freqs)
    vs = dft(cols["source"], dt, off["source"], freqs)
    return [2 * a / b - 1 for a, b in zip(v, vs)]


def read_s1p(path):
    """(frequencies in Hz, S11 list) of the solver's own Touchstone file (Hz, RI, one port)."""
    freqs, s11 = [], []
    with open(path) as f:
        for line in f:
            line = line.split("!", 1)[0].strip()
            if not line or line.startswith("#"):
                continue
            v = line.split()
            freqs.append(float(v[0]))
            s11.append(complex(float(v[1]), float(v[2])))
    return freqs, s11


def cmd_check(run_dir, tol):
    """S11 from the record against the run's s11.s1p (printed with 9 digits); 1 if any point differs by more
    than `tol`. Proves the record holds the very series the run's S11 came from."""
    h, cols = read_record(run_dir)
    freqs, ref = read_s1p(os.path.join(run_dir, "s11.s1p"))
    got = s11_from_record(h, cols, freqs)
    worst = max(abs(a - b) for a, b in zip(got, ref)) if ref else float("inf")
    ok = worst <= tol
    print(
        f"check: S11 from the record against s11.s1p at {len(freqs)} frequencies: largest difference "
        f"{worst:.3g} (limit {tol:.3g}): {'same' if ok else 'DIFFERENT'}"
    )
    return 0 if ok else 1


def band_filter_weights(np, f, lo, hi):
    """Flat 1 from `lo` to `hi` Hz with Gaussian skirts half the band wide: a rectangle convolved with a
    Gaussian, so its impulse response is a sinc times a Gaussian and dies within 4 / (hi - lo) seconds."""
    s = 0.5 * (hi - lo)
    w = np.zeros(len(f))
    near = (f > lo - 6 * s) & (f < hi + 6 * s)
    erf = np.vectorize(math.erf)
    w[near] = 0.5 * (erf((f[near] - lo) / s) - erf((f[near] - hi) / s))
    return w


def find_peaks_1d(np, y, prominence):
    """Indices of local maxima of `y` that stand at least `prominence` above the lower of the two minima
    around them (up to the next higher point on each side), in ascending order."""
    idx = np.where((y[1:-1] > y[:-2]) & (y[1:-1] >= y[2:]))[0] + 1
    out = []
    for i in idx:
        left = y[: i + 1][::-1]
        higher = np.where(left > y[i])[0]
        lmin = left[: higher[0]].min() if len(higher) else left.min()
        right = y[i:]
        higher = np.where(right > y[i])[0]
        rmin = right[: higher[0]].min() if len(higher) else right.min()
        if y[i] - max(lmin, rmin) >= prominence:
            out.append(int(i))
    return out


def spectrum_peaks(np, x, dt, lo, hi, count, floor_db=40.0):
    """The strongest `count` spectral peaks of `x` (Hann window, zero-padded 4x, each peak placed by a
    parabola through its bin and its neighbors) between lo and hi Hz: [(Hz, dB relative to the strongest)],
    strongest first; peaks under `floor_db` below it are left out."""
    n = len(x)
    if n < 8:
        return []
    nfft = 1 << int(math.ceil(math.log2(4 * n)))
    spec = np.abs(np.fft.rfft(x * np.hanning(n), nfft))
    f = np.fft.rfftfreq(nfft, dt)
    inband = (f >= lo) & (f <= hi)
    if not inband.any() or spec[inband].max() <= 0:
        return []
    db = 20 * np.log10(np.maximum(spec, 1e-300) / spec[inband].max())
    peaks = [
        i for i in find_peaks_1d(np, db, 3.0) if inband[i] and db[i] >= -floor_db and 0 < i < len(db) - 1
    ]
    peaks.sort(key=lambda i: -db[i])
    out = []
    for i in peaks[:count]:  # a parabola through the peak's bin and its neighbors, for a finer frequency
        a, b, c = db[i - 1], db[i], db[i + 1]
        shift = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c < 0 else 0.0
        out.append((float(f[i] + shift * (f[1] - f[0])), float(b - 0.25 * (a - c) * shift)))
    return out


def scan(h, cols, null_db=6.0, window_ns=0.0):
    """The analysis `scan` prints, as a dict (see the module text). Raises ValueError when the record holds
    no ringing after the pulse."""
    import numpy as np

    v = np.asarray(cols["voltage"], dtype=float)
    dt, n = h["dt_s"], len(v)
    t = (np.arange(n) + h["time_offset_steps"]["voltage"]) * dt
    lo, hi = h["excitation_hz"]
    width = hi - lo
    tail_start = 8 * 1.1 / width + 4.0 / width
    nfft = 1 << int(math.ceil(math.log2(2 * n)))  # zero padding: the filter's response must not wrap around
    f = np.fft.rfftfreq(nfft, dt)
    spec = np.fft.rfft(v, nfft) * band_filter_weights(np, f, lo, hi)
    full = np.zeros(nfft, dtype=complex)
    full[: len(f)] = 2 * spec
    full[0] *= 0.5
    env = np.abs(np.fft.ifft(full)[:n])
    peak = env.max()
    if peak <= 0:
        raise ValueError("the port voltage is zero in the excitation band")
    settle = 4.0 / width  # the filter's response to the record's abrupt end reaches this far back from it
    tail = (t >= tail_start) & (t <= t[-1] - settle)
    if tail.sum() < 16:
        raise ValueError(
            f"the record ends {t[-1] * 1e9:.3g} ns after its start, before the pulse and the filter have "
            f"settled ({tail_start * 1e9:.3g} ns, and {settle * 1e9:.3g} ns before its end)"
        )
    tt, db = t[tail], 20 * np.log10(np.maximum(env[tail], 1e-300) / peak)
    duration = tt[-1] - tt[0]
    # the envelope is limited to the band's width: a few points per 1/width are enough to follow it
    step = max(1, int(0.1 / (width * dt)))
    ts, ds = tt[::step], db[::step]
    slope, icpt = np.polyfit(ts, ds, 1)
    for _ in range(3):  # refit on what is within 3 dB under the line: nulls (deep, narrow) would tilt it
        keep = ds - (slope * ts + icpt) > -3.0
        if keep.sum() < 3:
            break
        slope, icpt = np.polyfit(ts[keep], ds[keep], 1)
    resid = ds - (slope * ts + icpt)
    modes = spectrum_peaks(np, v[tail], dt, lo, hi, 5)
    f_dom = modes[0][0] if modes else 0.5 * (lo + hi)
    alpha = -slope * math.log(10) / 20  # nepers per second
    q = math.pi * f_dom / alpha if alpha > 0 else float("inf")
    thirds = []
    for k in range(3):
        sel = (ts >= ts[0] + k * duration / 3) & (ts <= ts[0] + (k + 1) * duration / 3)
        if sel.sum() >= 3:
            thirds.append(float(np.polyfit(ts[sel], ds[sel], 1)[0] * 1e-9))
    nulls = [(float(ts[i]), float(-resid[i])) for i in find_peaks_1d(np, -resid, null_db)]
    beat = None
    if len(nulls) >= 2:
        spacing = float(np.median(np.diff([x[0] for x in nulls])))
        beat = {"period_s": spacing, "spacing_hz": 1.0 / spacing}
    window = window_ns * 1e-9 if window_ns > 0 else max(duration / 6, 4.0 / width)
    stft = []
    seg = int(window / dt)
    if seg >= 8:
        x, t0 = v[tail], tt[0]
        for start in range(0, len(x) - seg + 1, max(1, seg // 2)):
            stft.append(
                {
                    "t_s": float(t0 + (start + seg / 2) * dt),
                    "peaks": spectrum_peaks(np, x[start : start + seg], dt, lo, hi, 2),
                }
            )
    return {
        "tail_start_s": float(tt[0]),
        "tail_s": float(duration),
        "peak": float(peak),
        "level_end_db": float(db[-1]),
        "decay_db_per_ns": float(slope * 1e-9),
        "dominant_hz": f_dom,
        "loaded_q": q,
        "decay_thirds_db_per_ns": thirds,
        "residual_pp_db": float(resid.max() - resid.min()),
        "nulls": nulls,
        "beat": beat,
        "modes": modes,
        "smallest_spacing_shown_hz": 1.0 / duration if duration > 0 else float("inf"),
        "stop_window_s": h["stop_window_s"],
        "spacing_beating_past_window_hz": 1.0 / h["stop_window_s"] if h["stop_window_s"] > 0 else 0.0,
        "stft_window_s": window,
        "stft": stft,
    }


def print_scan(r):
    """The text report of a scan() result."""
    print(
        "ringing from {:.4g} ns for {:.4g} ns; envelope at the end {:.1f} dB of its peak".format(
            r["tail_start_s"] * 1e9, r["tail_s"] * 1e9, r["level_end_db"]
        )
    )
    print(
        "decay {:.3f} dB/ns (by thirds: {}); loaded Q about {:.4g} at {:.6g} GHz".format(
            r["decay_db_per_ns"],
            ", ".join(f"{x:.3f}" for x in r["decay_thirds_db_per_ns"]),
            r["loaded_q"],
            r["dominant_hz"] * 1e-9,
        )
    )
    print(
        "modes in the ringing: %s"
        % (", ".join(f"{fz * 1e-9:.6g} GHz ({d:.1f} dB)" for fz, d in r["modes"]) or "none found")
    )
    print("envelope around its fitted line: {:.2f} dB peak to peak".format(r["residual_pp_db"]))
    if r["nulls"]:
        print(
            "envelope nulls: {}".format(
                ", ".join(f"{tn * 1e9:.4g} ns ({d:.1f} dB deep)" for tn, d in r["nulls"])
            )
        )
    if r["beat"]:
        print(
            "beat: two modes about {:.4g} MHz apart (null spacing {:.4g} ns)".format(
                r["beat"]["spacing_hz"] * 1e-6, r["beat"]["period_s"] * 1e9
            )
        )
    else:
        print(
            "beat: none shown%s"
            % (
                " (one null only: a beat slower than the record, or a mode crossing)"
                if len(r["nulls"]) == 1
                else ""
            )
        )
    print(
        "this record can show a beat of modes at least {:.4g} MHz apart; a beat longer than the stop window "
        "({:.4g} ns) needs modes under {:.4g} MHz apart".format(
            r["smallest_spacing_shown_hz"] * 1e-6,
            r["stop_window_s"] * 1e9,
            r["spacing_beating_past_window_hz"] * 1e-6,
        )
    )
    rows = r["stft"]
    if rows:
        print(
            "short-time spectrum (window %.4g ns, two strongest peaks per window):"
            % (r["stft_window_s"] * 1e9)
        )
        pick = rows if len(rows) <= 12 else [rows[int(i * (len(rows) - 1) / 11)] for i in range(12)]
        for row in pick:
            print(
                "  {:8.3f} ns  {}".format(
                    row["t_s"] * 1e9, "  ".join(f"{fz * 1e-9:.6g} GHz {d:.1f} dB" for fz, d in row["peaks"])
                )
            )


def cmd_scan(path, args):
    """Runs scan() on a record and prints it (or JSON); writes the short-time spectrum as CSV if asked."""
    h, cols = read_record(path)
    r = scan(h, cols, args.null_db, args.window_ns)
    if args.stft_csv:
        with open(args.stft_csv, "w") as f:
            f.write("t_ns,f1_ghz,db1,f2_ghz,db2\n")
            for row in r["stft"]:
                p = row["peaks"] + [(float("nan"), float("nan"))] * (2 - len(row["peaks"]))
                f.write(
                    "{:.6f},{:.9g},{:.3f},{:.9g},{:.3f}\n".format(
                        row["t_s"] * 1e9, p[0][0] * 1e-9, p[0][1], p[1][0] * 1e-9, p[1][1]
                    )
                )
    if args.json:
        print(json.dumps(r, indent=1))
    else:
        print_scan(r)
    return 0


def synthetic(modes, dt, steps, lo, hi):
    """A record of damped cosines [(Hz, Q, amplitude)] that start smoothly after the pulse's peak, and the
    band pulse of sim::bandPulse over lo..hi as its source: (header, columns)."""
    tau = 1.1 / (hi - lo)
    t0, f0 = 4 * tau, 0.5 * (lo + hi)
    volt, src = [], []
    for n in range(steps):
        t = (n + 1) * dt
        on = 0.0 if t < t0 else 1 - math.exp(-(((t - t0) / tau) ** 2))
        volt.append(
            on
            * sum(
                a * math.exp(-math.pi * fz * (t - t0) / q) * math.cos(2 * math.pi * fz * (t - t0))
                for fz, q, a in modes
            )
        )
        ts = (n + 0.5) * dt
        src.append(math.exp(-(((ts - t0) / tau) ** 2)) * math.cos(2 * math.pi * f0 * (ts - t0)))
    header = {
        "format": "kicad-em-fdtd.port_record",
        "version": VERSION,
        "port": "P1",
        "dt_s": dt,
        "strips": 1,
        "time_offset_steps": {"voltage": 1.0, "source": 0.5, "strip0": 1.0},
        "reference_ohm": 50.0,
        "strip_resistance_ohm": 50.0,
        "sweep_hz": [lo, hi],
        "excitation_hz": [lo, hi],
        "stop_window_s": 3.0 / lo,
        "decay_threshold": 1e-5,
        "ended": "complete",
        "level": 1e-5,
        "byte_order": "little",
    }
    return header, {"voltage": volt, "source": src, "strip0": volt}


def selftest():
    """Runs selftest_in() in a temporary folder under the repository's out/selftest (git-ignored; not the
    system temp folder: the 2026-12-28 audit, 3.6) that is removed afterwards."""
    import tempfile

    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out", "selftest")
    os.makedirs(root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="port-record-selftest-", dir=root) as d:
        return selftest_in(d)


def selftest_in(d):
    """In folder `d`: round trip of the format; check passes on a matching s11.s1p and fails on one off by
    1e-3; one decaying mode gives its Q and no null; two equal modes 20 MHz apart give their spacing from the
    nulls, and 5 MHz apart in a short record they show none and the report says it could not; a record that
    ends inside the pulse is refused."""
    lo, hi, dt = 2.2e9, 2.7e9, 4e-12
    h, cols = synthetic([(2.45e9, 50.0, 1.0)], dt, 12000, lo, hi)
    write_record(os.path.join(d, FILE_NAME), h, cols)
    h2, c2 = read_record(d)
    assert h2["steps"] == 12000 and list(c2) == ["voltage", "source", "strip0"], h2
    assert list(c2["voltage"]) == cols["voltage"] and list(c2["source"]) == cols["source"]
    assert os.path.getsize(os.path.join(d, FILE_NAME)) % 8 == 0
    freqs = [2.3e9 + 0.05e9 * i for i in range(7)]
    s11 = s11_from_record(h2, c2, freqs)
    for planted, want in ((0.0, 0), (1e-3, 1)):
        with open(os.path.join(d, "s11.s1p"), "w") as f:
            f.write("! selftest\n# Hz S RI R 50\n")
            for i, (fz, g) in enumerate(zip(freqs, s11)):
                f.write(f"{fz:.9g} {g.real + (planted if i == 3 else 0.0):.9g} {g.imag:.9g}\n")
        assert cmd_check(d, 1e-6) == want, planted
    try:
        import numpy  # noqa: F401
    except ImportError:
        print("port_record selftest: format and check passed; scan SKIPPED (no NumPy)")
        return 0
    r = scan(h2, c2)
    assert abs(r["loaded_q"] / 50.0 - 1) < 0.03, r["loaded_q"]
    assert abs(r["dominant_hz"] / 2.45e9 - 1) < 0.002, r["dominant_hz"]
    assert not r["nulls"] and r["beat"] is None, r["nulls"]
    assert r["residual_pp_db"] < 1.0, r["residual_pp_db"]
    h, cols = synthetic([(2.44e9, 500.0, 1.0), (2.46e9, 500.0, 1.0)], dt, 60000, lo, hi)
    r = scan(h, cols)
    assert r["beat"] is not None and abs(r["beat"]["spacing_hz"] / 20e6 - 1) < 0.1, (r["beat"], r["nulls"])
    assert len(r["nulls"]) >= 3, r["nulls"]
    assert abs(r["loaded_q"] / 500.0 - 1) < 0.1, r["loaded_q"]
    assert r["smallest_spacing_shown_hz"] < 20e6
    # two equal modes 5 MHz apart in a 50 ns record: their beat (200 ns) cannot show, and the report says the
    # record could not have shown it, so "no beat" here is not "one mode" (docs/lessons.md 27)
    h, cols = synthetic([(2.4475e9, 500.0, 1.0), (2.4525e9, 500.0, 1.0)], dt, 12500, lo, hi)
    r = scan(h, cols)
    assert r["beat"] is None and not r["nulls"], (r["beat"], r["nulls"])
    assert r["smallest_spacing_shown_hz"] > 5e6, r["smallest_spacing_shown_hz"]
    h, cols = synthetic([(2.45e9, 50.0, 1.0)], dt, 3000, lo, hi)
    try:
        scan(h, cols)
        raise AssertionError("a record that ends inside the pulse was scanned")
    except ValueError:
        pass
    print("port_record selftest: ok")
    return 0


def main(argv):
    """Command line (see the module text)."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    p = argparse.ArgumentParser(description="Reads and scans a run's port voltage record (port_record.f64).")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info").add_argument("path")
    c = sub.add_parser("check")
    c.add_argument("run_dir")
    c.add_argument("--tol", type=float, default=1e-6)
    s = sub.add_parser("scan")
    s.add_argument("path")
    s.add_argument("--null-db", type=float, default=6.0, help="how far under the fitted line a null must dip")
    s.add_argument(
        "--window-ns", type=float, default=0.0, help="short-time spectrum window (default: a sixth)"
    )
    s.add_argument("--stft-csv", default="")
    s.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.cmd == "info":
            return cmd_info(args.path)
        if args.cmd == "check":
            return cmd_check(args.run_dir, args.tol)
        return cmd_scan(args.path, args)
    except (OSError, ValueError, KeyError) as e:
        print(f"port_record: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
