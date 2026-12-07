#!/usr/bin/env python3
"""Fab-output check: are the files sent to the board maker the board that was simulated?
(docs/sanity-checks.md, "Before ordering"). Needs numpy (through gerber.py).

  python3 scripts/gerber/fab_check.py compare SNAPSHOT.json GERBER_DIR [--json] [--res MM]
                                      [--layer NAME=FILE]...
  python3 scripts/gerber/fab_check.py export BOARD.kicad_pcb OUT_DIR [--kicad-cli PATH]
                                      [--snapshot SNAPSHOT.json]

`compare` reads the snapshot (what the solver was given) and a folder of Gerbers, drill files and the
Gerber job file, and checks:
  - copper, layer by layer: the XOR of the two rasters, outside a band of EDGE_PX pixels along every
    edge (edge rounding); a FAIL names where the copper differs. Copper narrower than about
    (2 EDGE_PX + 1) pixels can hide inside that band: at the default 0.02 mm, differences 0.12 mm wide
    and more are caught, 0.05 mm and less are not (the selftest plants both). Fabs' minimum track and
    space are 0.1 mm and up.
  - vias: each model via has a drill hole within 0.0011 mm (FAIL if not); other holes (pad and
    mounting holes) are counted, not failed;
  - two-pad parts (notes, never a FAIL: a track routed between a part's pads is legal): pads on one
    net not joined by copper on the straight line between them (a link not drawn), copper of a third
    net across the gap between pads on two nets (a pour sliver under the part), a net tie (pads
    touching) whose copper does not join;
  - the stack: the job file's against the snapshot's (a note), and the board thickness to order.
The frame: the Profile (board edge) file's bounding box against the snapshot's outline fixes the
translation (an auxiliary origin moves the Gerbers); Gerbers are y up, the snapshot y down. A size
mismatch, a missing copper layer or an unreadable file is NOT DONE (exit 2), never a pass. It
compares the snapshot: solver-side options (--geom, --part, --nets) are not in it.
Exit: 0 pass (notes allowed), 1 a FAIL, 2 not done.

`export` copies the board's project files to OUT_DIR/board/ (the user's files are never opened by
KiCad), refills the zones there (kicad-cli pcb drc --refill-zones --save-board on the copy: a board
saved unfilled would be fabricated unfilled), exports Gerbers (no aperture macros: plain shapes, which
every reader takes and this one reads back), the job file and Excellon drill files to
OUT_DIR/gerbers/, reports DRC's errors and unconnected items, and runs `compare` when --snapshot is
given.
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gerber  # noqa: E402

EDGE_PX = (
    2  # pixels on each side of an edge not compared: rounding of arcs and pad corners (see the docstring)
)
HOLE_TOL_MM = (
    0.0011  # a drill file's resolution is 0.001 mm (KiCad writes 3 decimals); the snapshot keeps more
)
BLOCK_MM = 1.0  # differing pixels are reported in blocks of this size
NOT_DONE, FAIL, NOTE, OK = "NOT DONE", "FAIL", "note", "ok"


class NotDone(Exception):
    """The check cannot be made (a missing or unreadable file, frames that do not match); the message
    says why."""


def loops_of(ops, tol=1e-3):
    """Closed loops (lists of (x, y) mm) from the strokes of a Profile file, chained end to end within
    tol mm."""
    segs = []
    for op in ops:
        if op[0] == "stroke":
            segs.extend(zip(op[1][:-1], op[1][1:]))
    loops = []
    while segs:
        a, b = segs.pop(0)
        loop = [a, b]
        grown = True
        while grown and math.dist(loop[0], loop[-1]) > tol:
            grown = False
            for k, (p, q) in enumerate(segs):
                if math.dist(p, loop[-1]) <= tol or math.dist(q, loop[-1]) <= tol:
                    loop.append(q if math.dist(p, loop[-1]) <= tol else p)
                    segs.pop(k)
                    grown = True
                    break
        if math.dist(loop[0], loop[-1]) <= tol:
            loops.append(loop[:-1])
    return loops


def x2_function(path):
    """The X2 FileFunction attribute of a Gerber file (e.g. 'Copper,L1,Top'), or None."""
    m = re.search(r"%TF\.FileFunction,([^*]*)\*%", path.read_text(errors="replace")[:4000])
    return m.group(1) if m else None


def find_files(gdir, copper_names, overrides):
    """{layer name: Gerber path} for the snapshot's copper layers (in stack order) and 'Profile', from
    the job file's FileFunction, else each file's X2 header, overridden by NAME=FILE pairs; and the drill
    files. Raises NotDone."""
    funcs = {}
    for job in sorted(gdir.glob("*.gbrjob")):
        for fa in json.loads(job.read_text()).get("FilesAttributes", []):
            funcs[gdir / fa["Path"]] = fa.get("FileFunction", "")
    if not funcs:
        for p in sorted(gdir.iterdir()):
            if p.is_file() and p.suffix.lower() not in (".drl", ".xln", ".exc", ".gbrjob"):
                f = x2_function(p)
                if f:
                    funcs[p] = f
    found = {}
    for p, f in funcs.items():
        parts = f.split(",")
        if parts[0] == "Copper" and len(parts) > 1 and parts[1].startswith("L") and parts[1][1:].isdigit():
            n = int(parts[1][1:])
            if 1 <= n <= len(copper_names):
                found[copper_names[n - 1]] = p
        elif parts[0] == "Profile":
            found["Profile"] = p
    for pair in overrides:
        name, _, file = pair.partition("=")
        found[name] = (gdir / file) if not Path(file).is_absolute() else Path(file)
    missing = [n for n in copper_names + ["Profile"] if n not in found or not found[n].is_file()]
    if missing:
        raise NotDone(
            f"no Gerber file found for {', '.join(missing)} (job file or X2 FileFunction; "
            "or give --layer NAME=FILE)"
        )
    drills = [p for p in sorted(gdir.iterdir()) if p.suffix.lower() in (".drl", ".xln", ".exc")]
    return found, drills


def read_holes(path):
    """Holes (x, y, diameter) in mm from an Excellon file, its units and number format read from the
    header."""
    text = path.read_text(errors="replace")
    units = "inch" if re.search(r"^\s*INCH", text, re.M) else "mm"
    m = re.search(r"FORMAT=\{(\d+):(\d+)", text)
    ints, decs = (int(m.group(1)), int(m.group(2))) if m else ((2, 4) if units == "inch" else (3, 3))
    zeros = "leading" if re.search(r"^\s*(INCH|METRIC),\s*TZ", text, re.M) else "trailing"
    holes, dia = gerber.excellon(str(path), ints, decs, units, zeros)
    return [(x, y, dia.get(t, 0.0)) for t, x, y in holes]


def edge_band(img, k=EDGE_PX):
    """Pixels within k pixels of a change in img."""
    import numpy as np

    out = np.zeros_like(img)
    for di in range(-k, k + 1):
        for dj in range(-k, k + 1):
            if di or dj:
                out |= np.roll(np.roll(img, di, 0), dj, 1) != img
    return out


def blocks(diff, canvas, to_board, limit=8):
    """The largest blocks (BLOCK_MM square) of differing pixels: [(board x mm, board y mm, pixels)]."""
    import numpy as np

    n = max(1, int(round(BLOCK_MM / canvas.res)))
    h, w = diff.shape
    pad = np.zeros(((h + n - 1) // n * n, (w + n - 1) // n * n), bool)
    pad[:h, :w] = diff
    counts = pad.reshape(pad.shape[0] // n, n, pad.shape[1] // n, n).sum(axis=(1, 3))
    out = []
    for i, j in zip(*np.nonzero(counts)):
        gx, gy = canvas.x0 + (j + 0.5) * n * canvas.res, canvas.y0 + (i + 0.5) * n * canvas.res
        out.append((*to_board(gx, gy), int(counts[i, j])))
    return sorted(out, key=lambda b: -b[2])[:limit]


class Frame:
    """Where the board lies in the Gerbers: snapshot metres (y down) against Gerber mm (y up), found from
    the board edge (an auxiliary origin moves the Gerbers by a translation)."""

    def __init__(self, gbox, mbox):
        """gbox: the Profile's (x0, y0, x1, y1) in Gerber mm; mbox: the snapshot outline's, in mm, y down."""
        self.gbox, self.mbox = gbox, mbox
        self.dx, self.dy = gbox[0] - mbox[0], gbox[1] + mbox[3]  # Gerber = (model x + dx, -model y + dy)

    def g(self, x_m, y_m):
        """Snapshot metres to Gerber mm."""
        return x_m * 1e3 + self.dx, -y_m * 1e3 + self.dy

    def model_xy(self, x, y):
        """Gerber mm to snapshot metres (the inverse of g)."""
        return (x - self.dx) / 1e3, (self.dy - y) / 1e3

    def to_board(self, x, y):
        """Gerber mm to board mm from the outline's top-left corner, y down (as a layout tool shows it)."""
        return round(x - self.dx - self.mbox[0], 2), round(-(y - self.dy) - self.mbox[1], 2)


def _box(pts):
    """(x0, y0, x1, y1) of points."""
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def frame_of(snap, profile):
    """(Frame, its row) from the Profile file against the snapshot's outline. Raises NotDone when the
    sizes differ."""
    try:
        loops = loops_of(gerber.parse(str(profile)))
    except gerber.GerberError as e:
        raise NotDone(f"the Profile file cannot be read: {e}") from e
    if not loops:
        raise NotDone("the Profile file has no closed loop")
    gb = _box([p for loop in loops for p in loop])
    mb = _box([(x * 1e3, y * 1e3) for x, y in snap["outline"]])
    gw, gh, mw, mh = gb[2] - gb[0], gb[3] - gb[1], mb[2] - mb[0], mb[3] - mb[1]
    # The Profile's strokes have a width; their centre lines are the edge. 0.05 mm covers arcs drawn as
    # chords.
    if abs(gw - mw) > 0.05 or abs(gh - mh) > 0.05:
        raise NotDone(
            f"the board edge in the Gerbers is {gw:.3f} x {gh:.3f} mm, the snapshot's outline "
            f"{mw:.3f} x {mh:.3f} mm: not the same board, or not the same outline"
        )
    f = Frame(gb, mb)
    cut = 1 + len(snap.get("cutouts") or [])
    detail = (
        f"board edge {gw:.3f} x {gh:.3f} mm in both; Gerber origin offset ({f.dx:+.3f}, {f.dy:+.3f}) mm; "
        f"{len(loops)} closed loop(s) in the Profile, {cut} in the snapshot (outline and cutouts)"
    )
    return f, (OK, "frame", detail)


def copper_rows(snap, files, names, frame, res):
    """One row per copper layer (the XOR outside the edge band) and the rasters
    {layer: (canvas, gerber, model)}."""
    gb, margin = frame.gbox, 0.5
    box = (gb[0] - margin, gb[1] - margin, gb[2] + margin, gb[3] + margin)
    rows, rasters = [], {}
    for name in names:
        cg = gerber.Canvas(*box, res)
        try:
            cg.render(gerber.parse(str(files[name])))
        except gerber.GerberError as e:
            raise NotDone(f"{name}: {files[name].name} cannot be read: {e}") from e
        cm = gerber.Canvas(*box, res)
        for c in snap.get("copper") or []:
            if c["layer"] == name:
                cm.polygon([frame.g(x, y) for x, y in c["polygon"]])
                for h in c.get("holes") or []:
                    cm.polygon([frame.g(x, y) for x, y in h], on=False)
        skip = gerber.Canvas(
            *box, res
        )  # via pads: an inner layer may drop unconnected ones; holes are checked
        for v in snap.get("vias") or []:
            skip.disc(*frame.g(v["x"], v["y"]), v["diameter"] * 1e3 + 4 * res)
        a, b = cg.img, cm.img
        diff = (a ^ b) & ~edge_band(a) & ~edge_band(b) & ~skip.img
        rasters[name] = (cg, a, b)
        only_g, only_m = int((diff & a).sum()), int((diff & b).sum())
        detail = (
            f"copper {a.mean():.4f} of the frame in the Gerber, {b.mean():.4f} in the model; differing away "
            f"from edges: {only_g} px only in the Gerber, {only_m} px only in the model ({res} mm pixels)"
        )
        if only_g or only_m:
            where = "; ".join(f"({x}, {y}) mm: {n} px" for x, y, n in blocks(diff, cg, frame.to_board))
            detail += f"; largest at (board mm from the top-left corner) {where}"
        rows.append((FAIL if only_g or only_m else OK, f"copper {name} ({files[name].name})", detail))
    return rows, rasters


def _take(holes, x, y):
    """Removes and returns the hole within HOLE_TOL_MM of (x, y) from holes, or None."""
    for i, (hx, hy, _d) in enumerate(holes):
        if abs(hx - x) <= HOLE_TOL_MM and abs(hy - y) <= HOLE_TOL_MM:
            return holes.pop(i)
    return None


def via_rows(snap, drills, frame):
    """A row on the vias' holes (FAIL when one has none) and a note on drill sizes that differ."""
    vias = snap.get("vias") or []
    if vias and not drills:
        raise NotDone("the snapshot has vias and the folder has no drill file (.drl, .xln, .exc)")
    left = [h for p in drills for h in read_holes(p)]
    missing, wrong = [], []
    for v in vias:
        vx, vy = frame.g(v["x"], v["y"])
        hole = _take(left, vx, vy)
        if hole is None:
            missing.append(frame.to_board(vx, vy))
        elif hole[2] and abs(hole[2] - v["drill"] * 1e3) > 0.01:
            wrong.append((frame.to_board(vx, vy), hole[2], v["drill"] * 1e3))
    detail = f"{len(vias) - len(missing)} of {len(vias)} model vias have a hole within {HOLE_TOL_MM} mm"
    if missing:
        detail += f"; without a hole, e.g. {missing[:3]}"
    detail += f"; {len(left)} other hole(s) (pad and mounting holes) counted, not checked"
    rows = [(FAIL if missing else OK, "vias have drill holes", detail)]
    if wrong:
        (at, got, want) = wrong[0]
        rows.append(
            (
                NOTE,
                "via drill sizes",
                f"{len(wrong)} via(s) drilled at another size than the model's, e.g. {at}: "
                f"{got:.3f} mm drilled, {want:.3f} mm in the model",
            )
        )
    return rows


def compare(snap, gdir, res=0.02, overrides=()):
    """Runs every check; returns a list of (status, check, detail) rows. Raises NotDone."""
    names = [s["name"] for s in snap.get("stackup") or [] if s.get("kind") == "copper"]
    if not names:
        raise NotDone("the snapshot has no copper layers in its stackup")
    files, drills = find_files(gdir, names, overrides)
    frame, row = frame_of(snap, files["Profile"])
    rows = [row]
    more, rasters = copper_rows(snap, files, names, frame, res)
    rows += more
    rows += via_rows(snap, drills, frame)
    rows += two_pad_notes(snap, rasters, frame)
    rows += stack_rows(snap, gdir)
    return rows


def _inside(px, py, poly):
    """True when (px, py) lies inside the polygon (even-odd)."""
    c = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay):
            c = not c
    return c


def _near_edge(px, py, poly, d):
    """True when (px, py) is within d of an edge of the polygon."""
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        ex, ey = bx - ax, by - ay
        k = max(0.0, min(1.0, ((px - ax) * ex + (py - ay) * ey) / (ex * ex + ey * ey or 1.0)))
        if math.hypot(px - ax - k * ex, py - ay - k * ey) <= d:
            return True
    return False


def two_pad_notes(snap, rasters, frame):
    """Notes on two-pad parts read from the Gerber copper: a same-net pair not joined on the line
    between its pads, a net tie not joined, and copper across the gap of a two-net pair (with the
    model's net there)."""
    rows = []
    copper = snap.get("copper") or []
    for comp in snap.get("components") or []:
        pads = comp.get("pads") or []
        if len(pads) != 2:
            continue
        layer = comp.get("layer", "F.Cu")
        if layer not in rasters:
            continue
        cg, gimg, _m = rasters[layer]
        own = [c for c in copper if c.get("owner") == comp["ref"] and c["layer"] == layer]
        if not own:
            continue
        (ax, ay), (bx, by) = frame.g(pads[0]["x"], pads[0]["y"]), frame.g(pads[1]["x"], pads[1]["y"])
        n = max(8, int(math.dist((ax, ay), (bx, by)) / (cg.res / 2)))
        line = [(ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(n + 1)]
        polys = [[frame.g(x, y) for x, y in c["polygon"]] for c in own]

        def lit(x, y, cg=cg, gimg=gimg):
            """Gerber copper at (x, y) mm on this layer."""
            i, j = int((y - cg.y0) / cg.res), int((x - cg.x0) / cg.res)
            return 0 <= i < gimg.shape[0] and 0 <= j < gimg.shape[1] and bool(gimg[i, j])

        # a point within EDGE_PX pixels of a pad counts as the pad (the raster rounds its edge either way)
        in_pad = [
            any(_inside(x, y, p) or _near_edge(x, y, p, EDGE_PX * cg.res) for p in polys) for x, y in line
        ]
        nets = f"{pads[0]['net']}/{pads[1]['net']}"
        touching = all(in_pad)  # the pads' copper covers the whole line between their centres: a net tie
        if pads[0]["net"] == pads[1]["net"] or touching:
            dark = [frame.to_board(x, y) for x, y in line if not lit(x, y)]
            if dark:
                one_net = pads[0]["net"] == pads[1]["net"]
                kind = "pads on one net" if one_net else "a net tie (its pads touch)"
                why = (
                    "a part fitted later, or a route around, is fine; a link meant to be copper is missing"
                    if one_net
                    else "a net tie joins its nets with its own copper: here that copper is broken"
                )
                rows.append(
                    (
                        NOTE,
                        f"{comp['ref']}: {kind} ({nets}) not joined by copper on the line between them",
                        f"{len(dark)} of {len(line)} points without copper, e.g. {dark[0]}: {why}",
                    )
                )
            continue
        gap = [(x, y) for (x, y), p in zip(line, in_pad) if not p]
        hit = [(x, y) for x, y in gap if lit(x, y)]
        own_nets = {pads[0]["net"], pads[1]["net"]}

        def net_at(x, y, comp=comp, layer=layer):
            """The model's net of the copper (not this part's pads) at Gerber point (x, y), or '?'."""
            mx, my = frame.model_xy(x, y)
            for c in copper:
                if c["layer"] == layer and c.get("owner") != comp["ref"] and _inside(mx, my, c["polygon"]):
                    return c.get("net", "?")
            return "?"

        # a track of the part's own net running into its pad is routing, not a sliver: only a third net is
        # noted
        third = [(x, y, n) for x, y in hit for n in [net_at(x, y)] if n not in own_nets]
        if third:
            x, y, net = third[len(third) // 2]
            rows.append(
                (
                    NOTE,
                    f"{comp['ref']}: copper of another net across the gap between its pads ({nets})",
                    f"{len(third)} of {len(gap)} points of the gap on copper of a third net, {net} in the "
                    f"model, e.g. {frame.to_board(x, y)}: a track routed under the part is fine; a pour "
                    f"sliver there joins {net} to the part's pads' surroundings",
                )
            )
    return rows


def stack_rows(snap, gdir):
    """The job file's stack against the snapshot's (a note when they differ), and the thickness to order."""
    rows = []
    diel = [s for s in snap.get("stackup") or [] if s.get("kind") == "dielectric"]
    cu = [s for s in snap.get("stackup") or [] if s.get("kind") == "copper"]
    total = sum(s.get("thickness", 0.0) for s in diel + cu) * 1e3
    desc = ", ".join(f"{s.get('thickness', 0) * 1e3:.3f} mm er {s.get('epsilon_r', '?')}" for s in diel)
    rows.append(
        (
            OK,
            "board to order",
            f"the model assumes {len(cu)} copper layers and {desc} "
            f"(about {total:.3f} mm with copper): order that thickness and material; the fab's "
            "thickness option "
            "is not in the Gerbers",
        )
    )
    for job in sorted(gdir.glob("*.gbrjob")):
        ms = json.loads(job.read_text()).get("MaterialStackup") or []
        jd = [m for m in ms if str(m.get("Type", "")).lower() == "dielectric"]
        if not jd:
            continue
        jt = [float(m.get("Thickness", 0)) for m in jd]
        mt = [s.get("thickness", 0) * 1e3 for s in diel]
        same = len(jt) == len(mt) and all(abs(a - b) <= 0.01 * max(b, 1e-9) + 1e-3 for a, b in zip(jt, mt))
        rows.append(
            (
                OK if same else NOTE,
                "job file stack against the model",
                f"dielectrics in the job file {[round(t, 4) for t in jt]} mm, "
                f"in the model {[round(t, 4) for t in mt]} mm"
                + (
                    ""
                    if same
                    else ": the board's own stackup differs from the simulated one; order the simulated one, "
                    "or simulate the board's"
                ),
            )
        )
    return rows


def report(rows, as_json=False, out=sys.stdout):
    """Prints the rows (or one JSON document) and returns the exit code: 0 pass, 1 a FAIL, 2 not done."""
    code = 2 if any(r[0] == NOT_DONE for r in rows) else 1 if any(r[0] == FAIL for r in rows) else 0
    if as_json:
        json.dump(
            {
                "result": ["pass", "fail", "not done"][code],
                "checks": [{"status": s, "check": c, "detail": d} for s, c, d in rows],
            },
            out,
            indent=1,
        )
        out.write("\n")
    else:
        for s, c, d in rows:
            out.write(f"{s:8s} {c}: {d}\n")
        out.write(
            [
                "PASS: the fab files carry the simulated copper\n",
                "FAIL: the fab files differ from the simulated board\n",
                "NOT DONE: the check could not be made\n",
            ][code]
        )
    return code


def kicad_cli(given):
    """The kicad-cli to use: --kicad-cli, else the one on PATH. Raises NotDone with where to look."""
    cli = given or shutil.which("kicad-cli")
    if not cli or not Path(cli).exists():
        raise NotDone(
            "kicad-cli not found: give --kicad-cli PATH (macOS: inside KiCad.app/Contents/MacOS/; Windows: "
            "KiCad's bin folder)"
        )
    return cli


def export(board, out, cli, run=subprocess.run):
    """Copies the board's project files into out/board/, refills the zones there, writes Gerbers, the job
    file and drill files into out/gerbers/; returns rows (DRC's counts). Raises NotDone when kicad-cli
    fails."""
    board = Path(board).resolve()
    bdir, gdir = out / "board", out / "gerbers"
    bdir.mkdir(parents=True, exist_ok=False)
    gdir.mkdir()
    for (
        p
    ) in board.parent.iterdir():  # the board, its project and rules; never lock, backup or preference files
        if (
            p.is_file()
            and p.stem == board.stem
            and p.suffix in (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".kicad_sch")
        ):
            shutil.copy2(p, bdir / p.name)
    for extra in ("fp-lib-table", "sym-lib-table"):
        if (board.parent / extra).is_file():
            shutil.copy2(board.parent / extra, bdir / extra)
    pcb = bdir / board.name
    drc = out / "drc.json"
    r = run(
        [
            cli,
            "pcb",
            "drc",
            "--refill-zones",
            "--save-board",
            "--severity-all",
            "--format",
            "json",
            "-o",
            str(drc),
            str(pcb),
        ],
        capture_output=True,
        text=True,
    )
    if not drc.is_file():
        raise NotDone(f"kicad-cli pcb drc wrote no report (code {r.returncode}): {r.stderr[-300:]}")
    j = json.loads(drc.read_text())
    errs = [v for v in j.get("violations", []) if v.get("severity") == "error"]
    unc = j.get("unconnected_items", [])
    rows = [
        (
            NOTE if errs or unc else OK,
            "DRC on the refilled copy",
            f"{len(errs)} error(s), {len(unc)} unconnected item(s) (report {drc})",
        )
    ]
    for args in (
        [
            "pcb",
            "export",
            "gerbers",
            "--check-zones",
            "--disable-aperture-macros",
            "-o",
            str(gdir) + "/",
            str(pcb),
        ],
        [
            "pcb",
            "export",
            "drill",
            "--format",
            "excellon",
            "--excellon-units",
            "mm",
            "-o",
            str(gdir) + "/",
            str(pcb),
        ],
    ):
        r = run([cli] + args, capture_output=True, text=True)
        if r.returncode != 0:
            raise NotDone(f"kicad-cli {' '.join(args[:3])} failed (code {r.returncode}): {r.stderr[-300:]}")
    rows.append((OK, "files written", f"{len(list(gdir.iterdir()))} files in {gdir}"))
    return rows


def main(argv=None):
    """Command line; returns the exit code."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compare")
    c.add_argument("snapshot")
    c.add_argument("gerbers")
    e = sub.add_parser("export")
    e.add_argument("board")
    e.add_argument("out")
    e.add_argument("--kicad-cli", default=None)
    e.add_argument("--snapshot", default=None)
    for p in (c, e):
        p.add_argument("--json", action="store_true")
        p.add_argument("--res", type=float, default=0.02, help="raster pixel in mm (default 0.02)")
        p.add_argument(
            "--layer",
            action="append",
            default=[],
            help="NAME=FILE: the Gerber of a copper layer or 'Profile'",
        )
    a = ap.parse_args(argv)
    rows = []
    try:
        if a.cmd == "export":
            out = Path(a.out)
            rows += export(a.board, out, kicad_cli(a.kicad_cli))
            if a.snapshot:
                rows += compare(json.loads(Path(a.snapshot).read_text()), out / "gerbers", a.res, a.layer)
        else:
            rows += compare(json.loads(Path(a.snapshot).read_text()), Path(a.gerbers), a.res, a.layer)
    except NotDone as err:
        rows.append((NOT_DONE, "fab check", str(err)))
    return report(rows, a.json)


if __name__ == "__main__":
    sys.exit(main())
