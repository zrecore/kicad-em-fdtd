#!/usr/bin/env python3
"""Which mesh features move with a run's resonance? A statistical map over many meshes of one board, for the
scatter a single mesh's resonance carries (docs/trust.md, the TI scatter rows: the lateral line placement
causes it, and a finer cell does not cure it). It finds candidates for a held-lines test, never a cause.

  mesh_sensitivity.py map MANIFEST.csv SNAPSHOT.json OUT_DIR [--band F0 F1] [--tile MM] [--perm N] [--seed S]
  mesh_sensitivity.py manifest DIR... > MANIFEST.csv
  mesh_sensitivity.py --selftest

MANIFEST.csv has the columns group,name,mesh,s11 (optional f_res_ghz instead of s11). `mesh` is a dry run's
JSON (`emfdtd ... --dry-run --json --set check_lines_per_kind=0`: its mesh report and every copper finding) or
a run folder (its mesh.json, plus the notes in its summary.txt; a run made without check_lines_per_kind=0
lists only three of each kind). Runs in one group share a recipe; the response is each run's resonance as a
fraction of its group's median, so a drift of the mean with the cell size does not correlate with everything.
`manifest` lists run folders (a mesh.json and an s11.s1p) under each DIR (a `--sweep` folder or a farm results
folder), grouped by recipe: the saved settings without cells_per_wavelength, fixed lines or not, and the user
refinement boxes. `map` refuses a group in which two runs have identical x and y lines (held lines, or a
repeat).

Features, per mesh:
- binary, from the copper findings: each CHECK bridge (keyed by its pair of shapes), CHECK break and CHECK
  floating (keyed by the shape);
- continuous: each axis-aligned copper edge's signed outward offset to the nearest grid line as a fraction of
  the local cell (the solver makes a grid edge copper when its midpoint is inside the copper, so a boundary
  lands on a nearby line; this offset is a proxy for how far it moved), averaged by length per shape, 2 mm
  tile and axis.
Statistic: Spearman rho per feature against the response; the family-wise error from permutations of the
response within groups (the null of the maximum |rho| over all features). HIT: p_FWER < 0.05. ROBUST: still at
the null's 90th percentile with any one mesh left out. Rare binary features (in fewer than 3 meshes, or
missing from fewer than 3) are only listed.

Writes OUT_DIR/report.md, features.csv, map.svg (the board with each feature colored by rho, hits ringed and
numbered) and response.svg (each run's response by group). It runs on the CPU (NumPy): the whole map is a
fraction of a second, less than a GPU's setup and lock wait (the report prints the measured time). Exit
status: 0; 1 when a run has no resonance in the band; 2 on a bad command line.
"""

import argparse
import csv
import json
import os
import re
import shutil
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "antenna"))
import match  # noqa: E402
import touchstone as ts  # noqa: E402

NOTE_RE = re.compile(
    r"CHECK (break|floating): copper of (shape \d+ on [^,\s]+).*?near \(([-\d.]+), ([-\d.]+)\) mm"
)
MIN_RARE = 3  # a binary feature in fewer meshes than this (or in all but fewer) cannot be tested, only listed
BLUE, RED = "#2166ac", "#b2182b"


def resonance(path, band):
    """The first series resonance (the reactance crossing zero upward, match.py's estimator) in band (GHz) of
    a Touchstone file, in GHz, or None when there is none."""
    freqs, s11, z0 = ts.read(path)
    for f, _r, rising in match.resonances(freqs, s11, z0):
        if rising and band[0] <= f / 1e9 <= band[1]:
            return f / 1e9
    return None


def load_mesh(path):
    """(mesh report, notes) of a dry-run JSON or a run folder (mesh.json plus summary.txt's note lines)."""
    if os.path.isdir(path):
        mesh = json.load(open(os.path.join(path, "mesh.json")))
        summ = os.path.join(path, "summary.txt")
        notes = (
            [ln[6:].strip() for ln in open(summ) if ln.startswith("note: ")] if os.path.exists(summ) else []
        )
        return mesh, notes
    d = json.load(open(path))
    if "lines_mm" in d:
        return d, []
    return d["mesh"], d.get("notes", [])


def binary_features(mesh, notes):
    """{key: (x_mm, y_mm)} of the copper findings one mesh has: its bridges (from the mesh report, which lists
    them all) and its breaks and floating pieces (from the notes)."""
    out = {}
    for b in mesh.get("bridges", []):
        a, c = sorted((b["label"], b["joined_label"]))
        out.setdefault("bridge: %s + %s" % (a, c), tuple(b["at_mm"]))
    for n in notes:
        m = NOTE_RE.search(n)
        if m:
            out.setdefault("%s: %s" % (m.group(1), m.group(2)), (float(m.group(3)), float(m.group(4))))
    return out


def copper_edges(snapshot, tile, min_len=0.05):
    """The axis-aligned copper edges of a snapshot, once: arrays of position (mm, along the edge's normal
    axis), the other coordinate's midpoint, length, outward sign (+1 when copper's outside is toward larger
    coordinates), axis (0: x-normal, the edge runs along y) and group index, plus the groups' keys. A group is
    one shape, one axis and one tile of `tile` mm; holes count with their outward sign flipped (copper's
    outside is into the hole)."""
    pos, mid, length, sign, axis, group = [], [], [], [], [], []
    keys, index = [], {}
    for si, c in enumerate(snapshot["copper"]):
        label = "shape %d on %s" % (si, c["layer"])
        for ri, ring in enumerate([c["polygon"]] + list(c.get("holes", []))):
            p = np.asarray(ring, dtype=float) * 1e3
            if len(p) < 3:
                continue
            q = np.roll(p, -1, axis=0)
            area = 0.5 * np.sum(p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1])
            s = (1.0 if area > 0 else -1.0) * (1.0 if ri == 0 else -1.0)
            d = q - p
            for k in range(len(p)):
                dx, dy = d[k]
                if abs(dx) < 1e-9 and abs(dy) >= min_len:  # runs along y: its normal is x
                    ax, at, other, ln, out = 0, p[k, 0], p[k, 1] + dy / 2, abs(dy), np.sign(dy) * s
                elif abs(dy) < 1e-9 and abs(dx) >= min_len:  # runs along x: its normal is y
                    ax, at, other, ln, out = 1, p[k, 1], p[k, 0] + dx / 2, abs(dx), -np.sign(dx) * s
                else:
                    continue
                cx, cy = (at, other) if ax == 0 else (other, at)
                key = (label, "xy"[ax], int(cx // tile), int(cy // tile))
                if key not in index:
                    index[key] = len(keys)
                    keys.append(key)
                pos.append(at)
                mid.append(other)
                length.append(ln)
                sign.append(out)
                axis.append(ax)
                group.append(index[key])
    return {
        "pos": np.array(pos),
        "mid": np.array(mid),
        "len": np.array(length),
        "sign": np.array(sign),
        "axis": np.array(axis, dtype=int),
        "group": np.array(group, dtype=int),
        "keys": keys,
    }


def snap_fraction(edges, lines_mm):
    """Per edge group, the length-weighted mean signed outward offset of its edges to the nearest grid line,
    as a fraction of the local cell (NaN for a group with no edge inside the grid). Positive: the boundary
    lands outside the drawn copper (copper grows)."""
    frac = np.full(len(edges["pos"]), np.nan)
    for ax, name in ((0, "x"), (1, "y")):
        lines = np.asarray(lines_mm[name], dtype=float)
        sel = (edges["axis"] == ax) & (edges["pos"] > lines[0]) & (edges["pos"] < lines[-1])
        p = edges["pos"][sel]
        j = np.searchsorted(lines, p)
        lo, hi = lines[j - 1], lines[j]
        near = np.where(p - lo <= hi - p, lo, hi)
        frac[sel] = (near - p) * edges["sign"][sel] / (hi - lo)
    ok = ~np.isnan(frac)
    n = len(edges["keys"])
    w = np.bincount(edges["group"][ok], weights=edges["len"][ok], minlength=n)
    v = np.bincount(edges["group"][ok], weights=(frac * edges["len"])[ok], minlength=n)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(w > 0, v / w, np.nan)


def ranks(v):
    """Average ranks (ties share their mean rank) of a 1-D array, as floats starting at 1."""
    order = np.argsort(v, kind="mergesort")
    sv = v[order]
    r = np.empty(len(v))
    i = 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and sv[j + 1] == sv[i]:
            j += 1
        r[order[i : j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return r


def standardized_ranks(X):
    """Each row of X replaced by its ranks, centered and scaled so that a dot product of two rows is Spearman
    rho."""
    R = np.array([ranks(row) for row in X])
    R -= R.mean(axis=1, keepdims=True)
    norm = np.sqrt((R**2).sum(axis=1, keepdims=True))
    return R / np.where(norm > 0, norm, 1.0)


def permutations(groups, n_perm, seed):
    """n_perm index permutations, each shuffling only within the runs of one group (a (n_perm, n) array)."""
    rng = np.random.default_rng(seed)
    idx = {g: np.flatnonzero(groups == g) for g in np.unique(groups)}
    out = np.empty((n_perm, len(groups)), dtype=int)
    for k in range(n_perm):
        p = np.arange(len(groups))
        for members in idx.values():
            p[members] = rng.permutation(members)
        out[k] = p
    return out


def test_features(X, y, groups, n_perm=2000, seed=1):
    """Spearman rho of each row of X with y, its family-wise p (null of the max |rho| over the rows, y
    permuted within groups) and the null's 90th and 95th percentiles: (rho, p_fwer, thr90, thr95)."""
    Z = standardized_ranks(X)
    zy = standardized_ranks(y[None, :])[0]
    rho = Z @ zy
    perms = permutations(groups, n_perm, seed)
    null = np.empty(n_perm)
    for a in range(0, n_perm, 250):
        Y = zy[perms[a : a + 250]].T
        null[a : a + 250] = np.abs(Z @ Y).max(axis=0)
    p = (1 + (null[None, :] >= np.abs(rho)[:, None] - 1e-12).sum(axis=1)) / (n_perm + 1)
    return rho, p, float(np.quantile(null, 0.90)), float(np.quantile(null, 0.95))


def leave_one_out(x, y):
    """The smallest |Spearman rho| of x with y over every way of leaving one run out."""
    n = len(x)
    best = 1.0
    for j in range(n):
        keep = np.arange(n) != j
        z = standardized_ranks(np.vstack([x[keep], y[keep]]))
        best = min(best, abs(float(z[0] @ z[1])))
    return best


def eligible(row, binary):
    """Whether a feature row can be tested: a binary one present in MIN_RARE to n - MIN_RARE meshes, a
    continuous one with at least 5 distinct values."""
    if binary:
        k = int(row.sum())
        return MIN_RARE <= k <= len(row) - MIN_RARE
    return len(np.unique(row)) >= 5


def analyze(runs, snapshot, tile=2.0, n_perm=2000, seed=1):
    """The whole map from runs (dicts with group, name, mesh, notes, f) and a snapshot: a dict with the
    features, their statistics, the response and the CPU time of each phase."""
    t0 = time.perf_counter()
    groups = np.array([r["group"] for r in runs])
    f = np.array([r["f"] for r in runs])
    y = np.empty(len(runs))
    for g in np.unique(groups):
        m = groups == g
        y[m] = f[m] / np.median(f[m]) - 1.0
    found = [binary_features(r["mesh"], r["notes"]) for r in runs]
    bkeys = sorted({k for fd in found for k in fd})
    where = {}
    for fd in found:
        for k, at in fd.items():
            where.setdefault(k, at)
    B = np.array([[1.0 if k in fd else 0.0 for fd in found] for k in bkeys]).reshape(len(bkeys), len(runs))
    edges = copper_edges(snapshot, tile)
    C = np.array([snap_fraction(edges, r["mesh"]["lines_mm"]) for r in runs]).T
    cmask = ~np.isnan(C).any(axis=1)
    C, ckeys = C[cmask], [edges["keys"][i] for i in np.flatnonzero(cmask)]
    cwhere = {}
    for i, key in enumerate(edges["keys"]):
        cwhere.setdefault(key, [0.0, 0.0, 0.0])
    for e in range(len(edges["pos"])):
        key = edges["keys"][edges["group"][e]]
        cx, cy = (
            (edges["pos"][e], edges["mid"][e])
            if edges["axis"][e] == 0
            else (edges["mid"][e], edges["pos"][e])
        )
        acc = cwhere[key]
        acc[0] += cx * edges["len"][e]
        acc[1] += cy * edges["len"][e]
        acc[2] += edges["len"][e]
    t1 = time.perf_counter()
    feats = []
    for k, row in zip(bkeys, B):
        feats.append({"key": k, "kind": k.split(":")[0], "binary": True, "row": row, "at": where[k]})
    for k, row in zip(ckeys, C):
        acc = cwhere[k]
        feats.append(
            {
                "key": "snap %s-edge: %s, tile (%d, %d)" % (k[1], k[0], k[2], k[3]),
                "kind": "snap",
                "binary": False,
                "row": row,
                "at": (acc[0] / acc[2], acc[1] / acc[2]),
            }
        )
    test = [ft for ft in feats if eligible(ft["row"], ft["binary"])]
    rare = [
        ft
        for ft in feats
        if ft["binary"] and not eligible(ft["row"], True) and 0 < ft["row"].sum() < len(runs)
    ]
    res = {
        "y": y,
        "groups": groups,
        "names": [r["name"] for r in runs],
        "f": f,
        "tested": test,
        "rare": rare,
        "n_binary": len(bkeys),
        "n_snap": len(ckeys),
        "thr90": float("nan"),
        "thr95": float("nan"),
    }
    if test:
        X = np.array([ft["row"] for ft in test])
        rho, p, thr90, thr95 = test_features(X, y, groups, n_perm, seed)
        res["thr90"], res["thr95"] = thr90, thr95
        for ft, r_, p_ in zip(test, rho, p):
            ft["rho"], ft["p"] = float(r_), float(p_)
            ft["hit"] = p_ < 0.05
            ft["loo"] = leave_one_out(ft["row"], y) if ft["hit"] else float("nan")
            ft["robust"] = bool(ft["hit"] and ft["loo"] >= thr90)
            ft["varies"] = sorted(
                {g for g in np.unique(groups) if len(np.unique(ft["row"][groups == g])) > 1}
            )
    t2 = time.perf_counter()
    res["seconds"] = {"features": t1 - t0, "statistics": t2 - t1}
    return res


def svg_map(snapshot, res, width=1400):
    """The board (outline and copper in grey) with every tested feature drawn at its place, colored by rho
    (red: present or grown with a higher resonance, blue: with a lower one; stronger color for larger |rho|),
    hits ringed in black and numbered as in the report."""
    outline = [(x * 1e3, y * 1e3) for x, y in snapshot["outline"]]
    x0, y0 = min(p[0] for p in outline), min(p[1] for p in outline)
    x1, y1 = max(p[0] for p in outline), max(p[1] for p in outline)
    k = width / (x1 - x0)
    height = (y1 - y0) * k
    sc = lambda x, y: ((x - x0) * k, (y - y0) * k)  # noqa: E731 (mm to pixels; y down, as in KiCad)

    def poly(pts, fill, op):
        """One SVG polygon from points in mm."""
        return '<polygon points="%s" fill="%s" fill-opacity="%.2f"/>' % (
            " ".join("%.2f,%.2f" % sc(x, y) for x, y in pts),
            fill,
            op,
        )

    legend_h = 120
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
        'font-family="Helvetica, Arial, sans-serif">' % (width, height + legend_h, width, height + legend_h),
        '<rect width="100%" height="100%" fill="white"/>',
        poly(outline, "#f5f3ec", 1.0),
    ]
    for c in snapshot["copper"]:
        op = 0.35 if c["layer"] == "F.Cu" else 0.18
        out.append(poly([(x * 1e3, y * 1e3) for x, y in c["polygon"]], "#8c8c8c", op))
        for h in c.get("holes", []):
            out.append(poly([(x * 1e3, y * 1e3) for x, y in h], "#f5f3ec", 1.0))
    tested = sorted(res["tested"], key=lambda ft: abs(ft["rho"]))
    for ft in tested:
        cx, cy = sc(*ft["at"])
        col = RED if ft["rho"] > 0 else BLUE
        op = min(1.0, 0.08 + abs(ft["rho"]))
        if ft["binary"]:
            out.append(
                '<circle cx="%.1f" cy="%.1f" r="6" fill="%s" fill-opacity="%.2f"/>' % (cx, cy, col, op)
            )
        else:
            out.append(
                '<rect x="%.1f" y="%.1f" width="7" height="7" fill="%s" fill-opacity="%.2f"/>'
                % (cx - 3.5, cy - 3.5, col, op)
            )
    for i, ft in enumerate(hits_of(res), 1):
        cx, cy = sc(*ft["at"])
        out.append(
            '<circle cx="%.1f" cy="%.1f" r="12" fill="none" stroke="black" stroke-width="%d"/>'
            % (cx, cy, 3 if ft["robust"] else 1.5)
        )
        out.append(
            '<text x="%.1f" y="%.1f" font-size="16" font-weight="bold">%d</text>' % (cx + 14, cy - 10, i)
        )
    ty = height + 24
    legend = [
        "Circles: copper findings (bridge, break, floating). Squares: edge snap, per 2 mm tile.",
        "Red: present, or grown, with a HIGHER resonance. Blue: with a LOWER one. "
        "Stronger color: larger |rho|.",
        "Ringed and numbered: hits (family-wise p < 0.05; thick ring: robust to leaving any one mesh out).",
        "%d meshes, %d features tested. A hit is a candidate for a held-lines test, not a cause."
        % (len(res["y"]), len(res["tested"])),
    ]
    fs = max(11, min(15, int(width / 95)))
    for i, text in enumerate(legend):
        out.append(
            '<text x="10" y="%.0f" font-size="%d">%s</text>'
            % (ty + i * (fs + 7), fs, text.replace("&", "&amp;").replace("<", "&lt;"))
        )
    out.append("</svg>")
    return "\n".join(out)


def svg_response(res, width=900, height=420):
    """Each run's response (percent of its group's median) by group; runs beyond 1 % carry their names."""
    groups = list(dict.fromkeys(res["groups"]))
    y = res["y"] * 100
    lim = max(1.0, float(np.max(np.abs(y)))) * 1.15
    left, top, bottom = 60, 20, 50
    ph = height - top - bottom
    sy = lambda v: top + ph * (0.5 - v / (2 * lim))  # noqa: E731
    gx = lambda i: left + (width - left - 20) * (i + 0.5) / len(groups)  # noqa: E731
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" font-family="Helvetica, Arial, '
        'sans-serif">' % (width, height),
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for v in (-lim, -1, 0, 1, lim):
        out.append(
            '<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s"/>'
            % (left, width - 20, sy(v), sy(v), "#999" if v == 0 else "#e5e5e5")
        )
        out.append(
            '<text x="%d" y="%.1f" font-size="12" text-anchor="end">%+.1f %%</text>'
            % (left - 6, sy(v) + 4, v)
        )
    for i, g in enumerate(groups):
        out.append(
            '<text x="%.1f" y="%d" font-size="14" text-anchor="middle">%s</text>' % (gx(i), height - 20, g)
        )
        for v, name, gg in zip(y, res["names"], res["groups"]):
            if gg != g:
                continue
            out.append('<circle cx="%.1f" cy="%.1f" r="5" fill="#333" fill-opacity="0.7"/>' % (gx(i), sy(v)))
            if abs(v) > 1.0:
                out.append('<text x="%.1f" y="%.1f" font-size="12">%s</text>' % (gx(i) + 8, sy(v) + 4, name))
    out.append(
        '<text x="%d" y="14" font-size="13">Resonance of each mesh, percent of its group\'s median</text>'
        % left
    )
    out.append("</svg>")
    return "\n".join(out)


def hits_of(res):
    """The tested features that are hits, strongest first."""
    return sorted([ft for ft in res["tested"] if ft.get("hit")], key=lambda ft: -abs(ft["rho"]))


def report(res, rule=None):
    """The report.md text: data, the null thresholds, the verdict line, the hits and the strongest non-hits,
    the rare findings with their meshes' responses, and the measured CPU time."""
    hits = hits_of(res)
    robust = [ft for ft in hits if ft["robust"]]
    n = len(res["y"])
    lines = ["# Mesh sensitivity map", ""]
    if rule:
        lines += [rule, ""]
    lines += [
        "%d meshes in %d groups; features: %d copper findings, %d snap tiles; tested %d (rare findings %d)."
        % (n, len(set(res["groups"])), res["n_binary"], res["n_snap"], len(res["tested"]), len(res["rare"])),
        "Null of the max |rho| (permutations within groups): 90th %.3f, 95th %.3f."
        % (res["thr90"], res["thr95"]),
        "The same mesh in two groups (counted twice; it can only inflate a correlation): %s."
        % (", ".join("%s = %s" % d for d in res.get("same_mesh", [])) or "none"),
        "",
    ]
    lines.append(
        "**%s**"
        % (
            "HITS: %d (robust %d)" % (len(hits), len(robust))
            if hits
            else "NO HIT: no mesh feature moves with the resonance at this n"
        )
    )
    lines += [
        "",
        "| # | feature | at (mm) | rho | p_FWER | LOO min abs(rho) | robust | varies in |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i, ft in enumerate(hits, 1):
        lines.append(
            "| %d | %s | (%.1f, %.1f) | %+.3f | %.4f | %.3f | %s | %s |"
            % (
                i,
                ft["key"],
                ft["at"][0],
                ft["at"][1],
                ft["rho"],
                ft["p"],
                ft["loo"],
                "yes" if ft["robust"] else "no",
                ", ".join(ft["varies"]),
            )
        )
    lines += [
        "",
        "Strongest ten that are not hits:",
        "",
        "| feature | at (mm) | rho | p_FWER |",
        "|---|---|---|---|",
    ]
    rest = sorted([ft for ft in res["tested"] if not ft.get("hit")], key=lambda ft: -abs(ft["rho"]))[:10]
    for ft in rest:
        lines.append(
            "| %s | (%.1f, %.1f) | %+.3f | %.3f |" % (ft["key"], ft["at"][0], ft["at"][1], ft["rho"], ft["p"])
        )
    lines += [
        "",
        "Rare findings (in fewer than %d meshes, or missing from fewer than %d): listed, not tested."
        % (MIN_RARE, MIN_RARE),
        "",
    ]
    for ft in sorted(res["rare"], key=lambda ft: ft["key"]):
        has = ft["row"] > 0.5
        side = has if has.sum() <= n / 2 else ~has
        who = ", ".join("%s %+.2f %%" % (res["names"][j], 100 * res["y"][j]) for j in np.flatnonzero(side))
        lines.append("- %s, %s: %s" % (ft["key"], "only in" if side is has else "missing only from", who))
    s = res["seconds"]
    lines += [
        "",
        "Compute: features %.2f s, statistics %.2f s on the CPU (NumPy)." % (s["features"], s["statistics"]),
    ]
    return "\n".join(lines) + "\n"


def read_manifest(path, band):
    """The runs of a manifest: dicts with group, name, mesh, notes and f (GHz); raises SystemExit naming a run
    with no resonance in band."""
    runs = []
    for row in csv.DictReader(open(path)):
        mesh, notes = load_mesh(row["mesh"])
        f = float(row["f_res_ghz"]) if row.get("f_res_ghz") else resonance(row["s11"], band)
        if f is None:
            raise SystemExit("%s: no series resonance in %g to %g GHz" % (row["name"], band[0], band[1]))
        runs.append({"group": row["group"], "name": row["name"], "mesh": mesh, "notes": notes, "f": f})
    return runs


def recipe(folder):
    """A run folder's recipe key: its saved settings without cells_per_wavelength and backend, which lines it
    held fixed (the run's note says so; settings.json does not), and its user refinement boxes. Runs that
    share a key differ only in where the lines fall, which is what a group must mean."""
    values = {}
    p = os.path.join(folder, "settings.json")
    if os.path.exists(p):
        with open(p) as f:
            st = json.load(f)
        values = dict(st.get("values", {}), profile=st.get("profile"), variant=st.get("variant"))
        values.pop("cells_per_wavelength", None)
        values.pop("backend", None)  # where it ran, not what was meshed (farm runs record it, local ones not)
    summ = os.path.join(folder, "summary.txt")
    fixed = (
        ""  # the fixed-lines note names which lines were held (counts and extent), not only that some were
    )
    if os.path.exists(summ):
        with open(summ) as f:
            notes = [ln for ln in f if "fixed lines (--fixed-lines" in ln]
        if notes:
            # counts and extent only: the clause after them (copper edges off a line) varies with the cell
            fixed = notes[0].split("fixed lines (--fixed-lines", 1)[1].split(" (no snapping")[0].strip()
    with open(os.path.join(folder, "mesh.json")) as f:
        boxes = sorted(
            [round(v, 3) for v in r["box_mm"]]
            for r in json.load(f).get("regions", [])
            if r.get("origin") == "user"
        )
    return json.dumps([values, fixed, boxes], sort_keys=True)


def cmd_manifest(dirs):
    """Prints a manifest of the run folders (mesh.json and s11.s1p) under each DIR. A run folder's own
    subfolders are not searched (the solver keeps a copy of the run there). Groups are by recipe within each
    DIR, named DIR's folder name plus a letter per recipe; each group's recipe goes to stderr."""
    w = csv.writer(sys.stdout)
    w.writerow(["group", "name", "mesh", "s11"])
    for d in dirs:
        found = []
        for root, subdirs, files in os.walk(d):
            subdirs.sort()
            if "mesh.json" in files and "s11.s1p" in files:
                found.append(root)
                subdirs[:] = []
        names = {}
        for root in sorted(found):
            key = recipe(root)
            if key not in names:
                names[key] = "%s-%s" % (
                    os.path.basename(os.path.normpath(d)),
                    "abcdefghijklmnopqrstuvwxyz"[len(names)],
                )
                print("%s: %s" % (names[key], key), file=sys.stderr)
            w.writerow([names[key], os.path.basename(root), root, os.path.join(root, "s11.s1p")])


def same_mesh_across_groups(runs):
    """Pairs of run names in different groups whose x and y lines are identical (a held-lines run at its own
    reference is the reference mesh): legal, but the map then counts one mesh twice."""
    seen, out = {}, []
    for r in runs:
        key = json.dumps([r["mesh"]["lines_mm"]["x"], r["mesh"]["lines_mm"]["y"]])
        if key in seen and seen[key][0] != r["group"]:
            out.append((seen[key][1], r["name"]))
        seen.setdefault(key, (r["group"], r["name"]))
    return out


def duplicate_meshes(runs):
    """Pairs of run names in one group whose x and y lines are identical (held lines, or a repeat): such runs
    add only ties, and a group mixing them with free meshes makes every feature that tells the two apart look
    correlated."""
    seen, dups = {}, []
    for r in runs:
        key = (r["group"], json.dumps([r["mesh"]["lines_mm"]["x"], r["mesh"]["lines_mm"]["y"]]))
        if key in seen:
            dups.append((seen[key], r["name"]))
        else:
            seen[key] = r["name"]
    return dups


def main(argv):
    """Command line; returns the exit status."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    if argv[:1] == ["manifest"]:
        cmd_manifest(argv[1:])
        return 0
    ap = argparse.ArgumentParser(description="Mesh sensitivity map (see the module text)")
    ap.add_argument("cmd", choices=["map"])
    ap.add_argument("manifest")
    ap.add_argument("snapshot")
    ap.add_argument("out")
    ap.add_argument("--band", nargs=2, type=float, default=[0.0, 1e9], metavar=("F0", "F1"))
    ap.add_argument("--tile", type=float, default=2.0)
    ap.add_argument("--perm", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    runs = read_manifest(a.manifest, a.band)
    dups = duplicate_meshes(runs)
    if dups:
        print(
            "refused: these runs share identical x and y lines within a group (held lines or repeats; keep "
            "one, or "
            "put held-line runs in a group of their own): " + ", ".join("%s = %s" % d for d in dups),
            file=sys.stderr,
        )
        return 2
    snapshot = json.load(open(a.snapshot))
    res = analyze(runs, snapshot, a.tile, a.perm, a.seed)
    res["same_mesh"] = same_mesh_across_groups(runs)
    os.makedirs(a.out, exist_ok=True)
    open(os.path.join(a.out, "report.md"), "w").write(report(res))
    open(os.path.join(a.out, "map.svg"), "w").write(svg_map(snapshot, res))
    open(os.path.join(a.out, "response.svg"), "w").write(svg_response(res))
    with open(os.path.join(a.out, "features.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["feature", "x_mm", "y_mm", "rho", "p_fwer", "hit", "robust"] + res["names"])
        for ft in sorted(res["tested"], key=lambda ft: -abs(ft["rho"])):
            w.writerow(
                [
                    ft["key"],
                    "%.3f" % ft["at"][0],
                    "%.3f" % ft["at"][1],
                    "%.4f" % ft["rho"],
                    "%.4f" % ft["p"],
                    int(ft["hit"]),
                    int(ft["robust"]),
                ]
                + ["%.4g" % v for v in ft["row"]]
            )
    print(report(res), end="")
    return 0


def selftest():
    """Scenarios with known answers; prints ok per scenario and returns 0, or raises AssertionError."""
    # GIVEN a 2 x 2 mm square of copper on 0.5 mm lines, drawn either way round
    # WHEN it sits on the lines, and when it is shifted 0.1 mm right
    # THEN every edge's outward offset is 0; shifted, the left edge grows 0.2 cell, the right one shrinks 0.2
    lines = {"x": [i * 0.5 for i in range(11)], "y": [i * 0.5 for i in range(11)]}
    for ring in ([(1, 1), (3, 1), (3, 3), (1, 3)], [(1, 1), (1, 3), (3, 3), (3, 1)]):
        snap = {"copper": [{"layer": "F.Cu", "polygon": [(x / 1e3, y / 1e3) for x, y in ring]}]}
        e = copper_edges(snap, tile=10.0)
        assert np.allclose(snap_fraction(e, lines), 0.0), "on-grid square"
        moved = {"copper": [{"layer": "F.Cu", "polygon": [((x + 0.1) / 1e3, y / 1e3) for x, y in ring]}]}
        e = copper_edges(moved, tile=10.0)
        frac = snap_fraction(e, lines)
        got = {(k[1], k[2]): v for k, v in zip(e["keys"], frac)}
        assert len(got) == 2 and abs(got[("x", 0)] - 0.0) < 1e-9, (
            got
        )  # one x tile holds both x edges: +0.2 - 0.2
        e1 = copper_edges(moved, tile=2.0)
        f1 = {k[2]: v for k, v in zip(e1["keys"], snap_fraction(e1, lines)) if k[1] == "x"}
        assert abs(f1[0] - 0.2) < 1e-9 and abs(f1[1] + 0.2) < 1e-9, f1
    print("ok: an edge's outward snap offset, both ring orientations")
    # GIVEN a square hole in a larger square, shifted 0.1 mm right off the lines
    # THEN the hole's left edge (copper's outside points right, into the hole) shrinks the copper: -0.2 cell
    snap = {
        "copper": [
            {
                "layer": "F.Cu",
                "polygon": [(0.5e-3, 0.5e-3), (4.5e-3, 0.5e-3), (4.5e-3, 4.5e-3), (0.5e-3, 4.5e-3)],
                "holes": [[(2.1e-3, 2e-3), (3.1e-3, 2e-3), (3.1e-3, 3e-3), (2.1e-3, 3e-3)]],
            }
        ]
    }
    e = copper_edges(snap, tile=1.0)
    f = {(k[1], k[2], k[3]): v for k, v in zip(e["keys"], snap_fraction(e, lines))}
    assert abs(f[("x", 2, 2)] + 0.2) < 1e-9 and abs(f[("x", 3, 2)] - 0.2) < 1e-9, f
    print("ok: a hole's edges count with copper's outside into the hole")
    # GIVEN notes and a mesh report with one bridge, one break and one floating piece
    # THEN each becomes one keyed finding with its place
    mesh = {"bridges": [{"label": "shape 9 on F.Cu", "joined_label": "shape 3 on B.Cu", "at_mm": [1.0, 2.0]}]}
    notes = [
        "CHECK break: copper of shape 45 on F.Cu, 3.45 x 37.60 mm near (49.25, 76.10) mm, is in the ...",
        "CHECK floating: copper of shape 250 on F.Cu, 15.3 x 7.8 mm (17 mm2) near (61.7, 117.7) mm, ...",
        "WARNING: something else",
    ]
    got = binary_features(mesh, notes)
    assert got == {
        "bridge: shape 3 on B.Cu + shape 9 on F.Cu": (1.0, 2.0),
        "break: shape 45 on F.Cu": (49.25, 76.1),
        "floating: shape 250 on F.Cu": (61.7, 117.7),
    }, got
    print("ok: copper findings keyed and placed")
    # GIVEN average ranks with ties
    assert list(ranks(np.array([3.0, 1.0, 3.0, 2.0]))) == [3.5, 1.0, 3.5, 2.0]
    print("ok: average ranks")
    # GIVEN 37 runs in 5 groups, 300 random features and one planted binary feature moving the resonance 2 %
    # WHEN the features are tested
    # THEN the planted one is a robust hit and nothing else is; with nothing planted, nothing is a hit
    rng = np.random.default_rng(7)
    groups = np.array(["A"] * 8 + ["B"] * 8 + ["C"] * 4 + ["D"] * 8 + ["E"] * 9)
    n = len(groups)
    X = np.vstack([rng.random((150, n)) < 0.3, rng.normal(size=(150, n))]).astype(float)
    planted = (rng.random(n) < 0.35).astype(float)
    noise = rng.normal(scale=0.003, size=n)
    for y, want in ((0.02 * planted + noise, True), (noise, False)):
        rows = np.vstack([planted, X])
        rho, p, thr90, _thr95 = test_features(rows, y, groups, n_perm=1000, seed=1)
        hits = np.flatnonzero(p < 0.05)
        if want:
            assert list(hits) == [0], (hits, p[:3])
            assert leave_one_out(rows[0], y) >= thr90
        else:
            assert len(hits) == 0, (hits, p[hits])
    print("ok: a planted feature is a robust hit; pure noise gives no hit")
    # GIVEN two runs of one group with identical lines (a held-lines pair) and one with other lines
    # THEN the identical pair is named and the other run is not
    a = {"lines_mm": {"x": [0, 1], "y": [0, 1]}}
    b = {"lines_mm": {"x": [0, 2], "y": [0, 1]}}
    runs = [{"group": "g", "name": n, "mesh": m} for n, m in (("r1", a), ("r2", a), ("r3", b))]
    assert duplicate_meshes(runs) == [("r1", "r2")]
    print("ok: runs with identical lines in one group are named")
    # GIVEN a results folder with two free runs and two fixed-lines runs holding different lines, each with
    # the solver's copy of itself in a subfolder
    # THEN the manifest has four rows (no copies), the free runs share a group, each fixed run has a group
    import io
    import tempfile
    from contextlib import redirect_stderr, redirect_stdout

    # scratch in the repository's out/ (git-ignored), not the system temp folder (the 2026-12-28 audit, 3.6)
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out", "selftest")
    os.makedirs(root, exist_ok=True)
    top = tempfile.mkdtemp(prefix="mesh-sensitivity-selftest-", dir=root)
    for name, cpw, fixed in (("f1", 24, ""), ("f2", 30, ""), ("h1", 24, "223 x"), ("h2", 30, "193 x")):
        for sub in ("", os.path.join("em-fdtd", "results", "run-1")):
            d = os.path.join(top, "res", name, sub)
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "settings.json"), "w") as f:
                json.dump({"profile": "p", "values": {"cells_per_wavelength": cpw, "fine_cell_mm": 0.12}}, f)
            with open(os.path.join(d, "summary.txt"), "w") as f:
                f.write(
                    "note: NOTE: fixed lines (--fixed-lines, an experiment option): %s\n" % fixed
                    if fixed
                    else ""
                )
            for fn in ("mesh.json", "s11.s1p"):
                with open(os.path.join(d, fn), "w") as f:
                    f.write('{"regions": []}' if fn == "mesh.json" else "")
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        cmd_manifest([os.path.join(top, "res")])
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    groups = {r["name"]: r["group"] for r in rows}
    assert len(rows) == 4 and groups["f1"] == groups["f2"] != groups["h1"] != groups["h2"], rows
    shutil.rmtree(top)
    print("ok: the manifest groups runs by recipe and skips the solver's copies")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
