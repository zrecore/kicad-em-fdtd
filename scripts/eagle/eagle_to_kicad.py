#!/usr/bin/env python3
"""An Eagle board (.brd, Eagle 6 to 9 XML) as a KiCad board that KiCad opens, with routed slots as real cuts.

Usage: .venv/bin/python scripts/eagle/eagle_to_kicad.py IN.brd OUT.kicad_pcb [--report FILE] [--no-load-check]
Exit 0 done, 1 KiCad cannot load the result, 2 refused (nothing written), 3 written but NOT FAB-READY (Edge.Cuts has
new crossings or open ends: review it in KiCad).

KiCad's own importer (`kicad-cli pcb import --format eagle`) does the conversion: parts, pads, tracks, vias, zones,
nets. It leaves every Eagle layer it has no counterpart for on a layer named UNDEFINED, and KiCad then refuses to
open the file. This tool runs that importer and then:
  - Milling (Eagle layer 46: router center lines drawn with the bit's width, on the board or inside a part) becomes
    cut geometry: each path swept by a disk of the bit's diameter (round ends and corners), all paths united, and the
    board's Edge.Cuts outline replaced by the board minus that area, as closed polygons (arcs in segments of at most
    0.01 mm sagitta). A milling line of zero width is a contour cut and moves to Edge.Cuts as drawn.
  - Every other item on UNDEFINED goes to a named user layer per Eagle layer ("Eagle 41 tRestrict" on User.N), found
    by matching it to its source in the Eagle file; one it cannot match goes to "Eagle unmapped". Nothing is dropped.
  - It checks that the importer kept Eagle's coordinates (KiCad x, -y) on the Dimension layer before it trusts any
    match, and refuses otherwise.
Boards only: KiCad's command line has no schematic import. The input is only read; an existing OUT is refused.
Needs shapely (polygon booleans): `uv pip install --python .venv shapely` (or `pip install shapely`), and kicad-cli.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

try:
    import shapely
    from shapely.geometry import LineString, Polygon
    from shapely.ops import linemerge, polygonize_full, unary_union
except ImportError:  # the selftest and main() report it; importing this module must not fail
    shapely = None

TOL = 0.005  # mm: two points closer than this are the same point (Eagle stores 0.1 um steps, KiCad 1 nm)
# mm cut beyond the bit's radius on each side, so a path that exactly grazes an outline (a cap ending one radius from
# the panel edge, an arc one radius around a round board, as Eagle panelizers draw them) crosses it cleanly instead of
# touching it, which KiCad reads as a malformed outline. It should exceed twice SAGITTA (a segmented arc lies up to
# SAGITTA inside the true curve). Measured with KiCad's DRC on real panels (malformed-outline reports): at 0, 8, 8 and
# 199 (capped) on three panels with grazing paths; at 0.005, 8, 8 and 0 (a segmented cap at a straight edge still
# touched); at 0.025, 0, 0 and 0. A quarter of a typical +-0.1 mm routing tolerance.
CUT_GROW = 0.025
SAGITTA = 0.01  # mm: the most a written polygon edge may cut inside an arc
ZERO_WIDTH = 0.01  # mm: a milling line narrower than this is a contour cut, not a router path
MILLING = 46
DIMENSION = 20
MATCH_SHARE = 0.9  # share of the Eagle Dimension lines that must reappear on Edge.Cuts at (x, -y)


class RefusedError(Exception):
    """The input cannot be converted safely; the message says why."""


# ---------------------------------------------------------------- the KiCad file as text with a list tree


def sexpr_tree(text):
    """(close, kids, heads) for every list in a KiCad s-expression: close[open] is the index of its ')',
    kids[open] the open indices of its direct child lists in file order (kids[None] holds the root), heads[open]
    its first token. Strings ("..." with backslash escapes) are skipped, so parentheses inside them do not count."""
    close, kids, heads, stack = {}, {None: []}, {}, []
    for m in re.finditer(r'"(?:[^"\\]|\\.)*"|[()]', text):
        if m.group(0) == "(":
            i = m.start()
            kids[stack[-1] if stack else None].append(i)
            kids[i] = []
            h = re.match(r"\(\s*([^\s()\"]+)", text[i : i + 64])
            heads[i] = h.group(1) if h else ""
            stack.append(i)
        elif m.group(0) == ")":
            if not stack:
                raise RefusedError("the imported board file is not balanced s-expression text")
            close[stack.pop()] = m.start()
    if stack:
        raise RefusedError("the imported board file is not balanced s-expression text")
    return close, kids, heads


def children(tree, node):
    """Open indices of the direct child lists of `node` (an open index), in file order."""
    return tree[1][node]


def nums(item, key):
    """The numbers after `(key ` in item text (first occurrence), or None."""
    m = re.search(r"\(" + key + r"((?:\s+[-\d.eE+]+)+)\s*\)", item)
    return [float(v) for v in m.group(1).split()] if m else None


def item_layer(item):
    """The item's own layer name: the first `(layer "X")` in its text (KiCad writes it before any child that
    carries another layer), or None."""
    m = re.search(r'\(layer\s+"([^"]+)"', item)
    return m.group(1) if m else None


def pts_of(item):
    """[(x, y)] of every `(xy x y)` in the item (polygons, zones), in order."""
    return [(float(a), float(b)) for a, b in re.findall(r"\(xy\s+([-\d.eE+]+)\s+([-\d.eE+]+)\)", item)]


# ---------------------------------------------------------------- geometry helpers (mm)


def arc_center(p0, p1, p2):
    """Center and radius of the circle through three points, or None when they are collinear."""
    ax, ay = p0
    bx, by = p1
    cx, cy = p2
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    ux = (
        (ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)
    ) / d
    uy = (
        (ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)
    ) / d
    return (ux, uy), math.dist((ux, uy), p0)


def arc_steps(radius, sweep):
    """Segments needed for an arc of `radius` (mm) and `sweep` (radians) to stay within SAGITTA."""
    if radius <= SAGITTA:
        return 1
    step = 2 * math.acos(1 - SAGITTA / radius)
    return max(1, math.ceil(abs(sweep) / step))


def arc_points_3(p0, pm, p1):
    """Points from p0 through pm to p1 along their circle (a straight line when collinear)."""
    cr = arc_center(p0, pm, p1)
    if cr is None:
        return [p0, p1]
    (cx, cy), r = cr
    a0, am, a1 = (math.atan2(p[1] - cy, p[0] - cx) for p in (p0, pm, p1))
    sweep = (a1 - a0) % (2 * math.pi)
    if (am - a0) % (2 * math.pi) > sweep:  # pm is not on the counterclockwise way: go the other way round
        sweep -= 2 * math.pi
    n = arc_steps(r, sweep)
    return (
        [p0]
        + [
            (cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n))
            for k in range(1, n)
        ]
        + [p1]
    )


def eagle_arc(p0, p1, curve_deg):
    """Points of an Eagle curved wire from p0 to p1 turning `curve_deg` degrees (positive counterclockwise), in
    Eagle's own y-up coordinates: the center sits on the chord's perpendicular bisector, (chord/2)/tan(curve/2) to
    the chord's left."""
    a = math.radians(curve_deg)
    if abs(a) < 1e-9:
        return [p0, p1]
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    c = math.hypot(dx, dy)
    off = (c / 2) / math.tan(a / 2)
    cx, cy = mx - dy / c * off, my + dx / c * off
    r = math.dist((cx, cy), p0)
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    n = arc_steps(r, a)
    return (
        [p0]
        + [(cx + r * math.cos(a0 + a * k / n), cy + r * math.sin(a0 + a * k / n)) for k in range(1, n)]
        + [p1]
    )


def to_kicad(p):
    """Eagle (x, y) mm, y up, as KiCad (x, y) mm, y down."""
    return (p[0], -p[1])


def placement(rot):
    """(mirror, degrees) of an Eagle element rotation string ("R90", "MR180", "SMR270"; S, spin, does not move
    geometry)."""
    m = re.match(r"S?(M?)S?R([-\d.]+)", rot or "R0")
    return (bool(m.group(1)), float(m.group(2))) if m else (False, 0.0)


def place(p, x, y, rot):
    """A package-local Eagle point placed by its element: mirrored in x first when M, turned counterclockwise,
    then moved to (x, y)."""
    mirror, deg = placement(rot)
    px, py = (-p[0], p[1]) if mirror else p
    a = math.radians(deg)
    return (x + px * math.cos(a) - py * math.sin(a), y + px * math.sin(a) + py * math.cos(a))


def same(p, q):
    """True when two points are within TOL."""
    return abs(p[0] - q[0]) <= TOL and abs(p[1] - q[1]) <= TOL


# ---------------------------------------------------------------- the Eagle file


def eagle_items(prims, layers, xf):
    """Flat records {kind, layer, pts, width, text} of the Eagle primitives under `prims` (an XML element), with
    points passed through `xf` (Eagle coordinates in, Eagle coordinates out)."""
    out = []
    for e in prims:
        lay = int(e.get("layer", -1))
        if e.tag == "wire":
            p0 = xf((float(e.get("x1")), float(e.get("y1"))))
            p1 = xf((float(e.get("x2")), float(e.get("y2"))))
            curve = float(e.get("curve", 0) or 0)
            raw0, raw1 = (float(e.get("x1")), float(e.get("y1"))), (float(e.get("x2")), float(e.get("y2")))
            path = [xf(p) for p in eagle_arc(raw0, raw1, curve)] if curve else [p0, p1]
            out.append(
                {
                    "kind": "wire",
                    "layer": lay,
                    "pts": [p0, p1],
                    "path": path,
                    "width": float(e.get("width", 0)),
                }
            )
        elif e.tag == "circle":
            c = xf((float(e.get("x")), float(e.get("y"))))
            out.append(
                {
                    "kind": "circle",
                    "layer": lay,
                    "pts": [c],
                    "r": float(e.get("radius")),
                    "width": float(e.get("width", 0)),
                }
            )
        elif e.tag == "rectangle":
            x1, y1, x2, y2 = (float(e.get(k)) for k in ("x1", "y1", "x2", "y2"))
            corners = [xf(p) for p in ((x1, y1), (x2, y1), (x2, y2), (x1, y2))]
            out.append({"kind": "rect", "layer": lay, "pts": corners})
        elif e.tag == "polygon":
            out.append(
                {
                    "kind": "poly",
                    "layer": lay,
                    "pts": [xf((float(v.get("x")), float(v.get("y")))) for v in e.iter("vertex")],
                    "width": float(e.get("width", 0)),
                }
            )
        elif e.tag == "text":
            out.append(
                {
                    "kind": "text",
                    "layer": lay,
                    "pts": [xf((float(e.get("x")), float(e.get("y"))))],
                    "text": (e.text or ""),
                }
            )
    return out


def read_eagle(xml_text):
    """{layers: {number: name}, plain: [records], elements: [{name, package records, x, y, rot}]} of an Eagle board.
    Package records keep package-local coordinates in `local` and placed ones in `pts`/`path`."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise RefusedError(f"not an Eagle XML board (Eagle 6 or later): {e}") from e
    board = root.find("drawing/board")
    if board is None:
        raise RefusedError("the file has no <board>: is it an Eagle board (.brd) and not a schematic?")
    layers = {int(lay.get("number")): lay.get("name") for lay in root.iter("layer")}
    plain = eagle_items(board.find("plain") if board.find("plain") is not None else [], layers, lambda p: p)
    libs = {}
    for lib in board.iter("library"):
        for pkg in lib.iter("package"):
            libs[(lib.get("name"), pkg.get("name"))] = pkg
    elements = []
    for el in board.iter("element"):
        pkg = libs.get((el.get("library"), el.get("package")))
        if pkg is None:
            continue
        x, y, rot = float(el.get("x")), float(el.get("y")), el.get("rot", "R0")
        local = eagle_items(pkg, layers, lambda p: p)
        placed = eagle_items(pkg, layers, lambda p, x=x, y=y, rot=rot: place(p, x, y, rot))
        for lo, pl in zip(local, placed):
            pl["local"] = lo["pts"]
        elements.append(
            {
                "name": el.get("name"),
                "package": el.get("package"),
                "x": x,
                "y": y,
                "rot": rot,
                "items": placed,
            }
        )
    return {"layers": layers, "plain": plain, "elements": elements}


# ---------------------------------------------------------------- matching KiCad items to their Eagle source


def kicad_sig(item, head):
    """(kind, points) to match a KiCad graphic item: endpoints of lines and arcs, center of circles, corners of
    rectangles, vertices of polygons and zones, anchor of texts; None for a kind it does not know."""
    if head.endswith(("_line", "_arc")):
        s, e = nums(item, "start"), nums(item, "end")
        return ("wire", [tuple(s[:2]), tuple(e[:2])]) if s and e else None
    if head.endswith("_circle"):
        c = nums(item, "center")
        return ("circle", [tuple(c[:2])]) if c else None
    if head.endswith("_rect"):
        s, e = nums(item, "start"), nums(item, "end")
        return ("rect", [tuple(s[:2]), (e[0], s[1]), tuple(e[:2]), (s[0], e[1])]) if s and e else None
    if head.endswith("_poly") or head == "zone":
        return ("poly", pts_of(item))
    if head.endswith("_text"):
        a = nums(item, "at")
        return ("text", [tuple(a[:2])]) if a else None
    return None


def units(rec, pts):
    """The shapes an Eagle record can become in KiCad, as (kind, points) with `pts` its points in the KiCad frame:
    KiCad draws an Eagle rectangle or polygon either as one shape (a zone, a polygon) or as one line per edge
    (seen in parts: a rectangle came back as four lines), so those give both."""
    if rec["kind"] in ("rect", "poly"):
        n = len(pts)
        return [("poly", pts)] + [("wire", [pts[k], pts[(k + 1) % n]]) for k in range(n)]
    return [(rec["kind"], pts)]


def fits(sig, unit):
    """True when a KiCad signature (kind, points) is the shape `unit` (kind, points): a line's two ends in either
    order, a circle's center or a text's anchor, or a polygon's vertex set (a rectangle counts as a polygon)."""
    kind, kp = sig
    uk, up = unit
    kind = "poly" if kind == "rect" else kind
    if kind != uk or not kp or not up:
        return False
    if kind == "wire":
        return (same(kp[0], up[0]) and same(kp[1], up[1])) or (same(kp[0], up[1]) and same(kp[1], up[0]))
    if kind in ("circle", "text"):
        return same(kp[0], up[0])
    return all(any(same(a, b) for b in up) for a in kp) and all(any(same(a, b) for b in kp) for a in up)


class Matcher:
    """Finds the Eagle record a KiCad item came from among `records`, each unit used once while an unused one fits
    (two identical rectangles on tRestrict and bRestrict then go one to each layer). `points` gives a record's
    points in the KiCad frame."""

    def __init__(self, records, points):
        """Expands every record into its units."""
        self.units = [(rec, u) for rec in records for u in units(rec, points(rec))]
        self.used = set()

    def find(self, sig):
        """The record of the first unused unit that fits `sig` (then marked used), else of any fitting unit, or
        None."""
        if sig is None:
            return None
        again = None
        for k, (rec, u) in enumerate(self.units):
            if fits(sig, u):
                if k not in self.used:
                    self.used.add(k)
                    return rec
                again = again or rec
        return again


LOCAL_FRAMES = (
    lambda p: (p[0], -p[1]),
    lambda p: (-p[0], -p[1]),
    lambda p: (p[0], p[1]),
    lambda p: (-p[0], p[1]),
)


def match_footprint(fp_items, element, unmapped):
    """{open index: Eagle record} for a footprint's UNDEFINED items ([(open index, signature)]) against its
    element's package records on unmapped layers, in footprint-local coordinates. KiCad's local frame for a placed
    part is tried in its four axis flips (front, back) and the one that matches most is used."""
    cands = [r for r in element["items"] if r["layer"] in unmapped]
    best = {}
    for frame in LOCAL_FRAMES:
        m = Matcher(cands, lambda r, frame=frame: [frame(p) for p in r["local"]])
        found = {i: rec for i, sig in fp_items for rec in [m.find(sig)] if rec is not None}
        if len(found) > len(best):
            best = found
    return best


# ---------------------------------------------------------------- the conversion


def kicad_mapped(layers):
    """Eagle layer numbers that KiCad's importer maps to a KiCad layer, measured with kicad-cli 10.0.7 on synthetic
    boards with one line on each of 133 layers, on the board and inside a part: 1-16, 19-22, 25-36, 39, 40 and
    48-52. Every other layer (17 Pads, 18 Vias, 23 tOrigins, 24 bOrigins, 37 and up except those) lands on
    UNDEFINED."""
    mapped = set(range(1, 17)) | {19, 20, 21, 22} | set(range(25, 37)) | {39, 40, 48, 49, 50, 51, 52}
    return {n for n in layers if n in mapped}


def find_element(fp, by_place, by_name):
    """The Eagle element a KiCad footprint came from: the one of the same package at the footprint's position
    (Eagle x, -y), else the one named like its reference. Matching by reference alone fails: KiCad appends a "0"
    to a reference with no number ("BALUN" became "BALUN0")."""
    at = nums(fp, "at")
    name = re.match(r'\(\s*footprint\s+"([^"]*)"', fp)
    if at and name:
        pkg = name.group(1).split(":")[-1]
        cands = by_place.get((round(at[0], 2), round(at[1], 2), pkg))
        if cands:
            return cands[0]
    ref = re.search(r'\(property\s+"Reference"\s+"((?:[^"\\]|\\.)*)"', fp)
    return by_name.get(ref.group(1)) if ref else None


def check_frame(text, tree, eagle):
    """Refuses unless the Eagle Dimension lines reappear on Edge.Cuts at (x, -y): the matches below trust that
    frame. Returns a line for the report."""
    dims = [r for r in eagle["plain"] if r["layer"] == DIMENSION and r["kind"] == "wire"]
    if not dims:
        return "frame: no Dimension lines on the board to check KiCad's coordinates against (matching by (x, -y) anyway)"
    close = tree[0]
    edges = []
    for i in children(tree, tree[1][None][0]):
        head = tree[2][i]
        if head in ("gr_line", "gr_arc"):
            item = text[i : close[i] + 1]
            if item_layer(item) == "Edge.Cuts":
                edges.append(kicad_sig(item, head))
    hit = sum(1 for r in dims if any(s and fits(s, ("wire", [to_kicad(p) for p in r["pts"]])) for s in edges))
    if hit < MATCH_SHARE * len(dims):
        raise RefusedError(
            f"only {hit} of {len(dims)} Eagle Dimension lines are on KiCad's Edge.Cuts at (x, -y): the importer did "
            "not keep Eagle's coordinates as this tool expects, so nothing it matched could be trusted"
        )
    return f"frame: {hit} of {len(dims)} Dimension lines found on Edge.Cuts at (x, -y)"


def edge_geometry(item, head):
    """A shapely line for a KiCad Edge.Cuts item (lines, arcs, circles, rectangles, polygons), or None."""
    if head == "gr_line":
        return LineString([tuple(nums(item, "start")[:2]), tuple(nums(item, "end")[:2])])
    if head == "gr_arc":
        return LineString(
            arc_points_3(
                tuple(nums(item, "start")[:2]), tuple(nums(item, "mid")[:2]), tuple(nums(item, "end")[:2])
            )
        )
    if head == "gr_circle":
        c, e = nums(item, "center")[:2], nums(item, "end")[:2]
        r = math.dist(c, e)
        n = max(8, arc_steps(r, 2 * math.pi))
        ring = [
            (c[0] + r * math.cos(2 * math.pi * k / n), c[1] + r * math.sin(2 * math.pi * k / n))
            for k in range(n)
        ]
        # closed on its own first point: computing the last at 2 pi (sin = -2.4e-16) left 10 of 25 real circles open
        return LineString(ring + ring[:1])
    if head == "gr_rect":
        s, e = nums(item, "start")[:2], nums(item, "end")[:2]
        return LineString([(s[0], s[1]), (e[0], s[1]), (e[0], e[1]), (s[0], e[1]), (s[0], s[1])])
    if head == "gr_poly":
        p = pts_of(item)
        return LineString(p + p[:1]) if len(p) > 2 else None
    return None


def region_of(lines):
    """The area enclosed by closed Edge.Cuts lines read even-odd (a ring inside a ring is a hole), and the open pieces
    left over. For checks on boards known to nest that way (the selftest); the conversion itself applies no area rule,
    since an Eagle panel's board outlines sit inside the panel's own."""
    faces, _cuts, dangles, invalid = polygonize_full(unary_union(lines))
    faces = list(faces.geoms)
    keep = []
    for f in faces:
        p = f.representative_point()
        depth = sum(1 for g in faces if Polygon(g.exterior).contains(p))
        if depth % 2 == 1:
            keep.append(f)
    return unary_union(keep), list(dangles.geoms) + list(invalid.geoms)


def chain_text(line):
    """KiCad items for one merged Edge.Cuts line: a closed ring as one unfilled gr_poly, an open chain as one
    gr_line per segment (KiCad joins Edge.Cuts pieces that share end points)."""
    pts = list(line.coords)
    if len(pts) > 3 and pts[0] == pts[-1]:
        return poly_text(line)
    return "".join(
        f"\t(gr_line\n\t\t(start {a[0]:.6f} {a[1]:.6f})\n\t\t(end {b[0]:.6f} {b[1]:.6f})\n\t\t(stroke\n"
        f'\t\t\t(width 0.05)\n\t\t\t(type solid)\n\t\t)\n\t\t(layer "Edge.Cuts")\n\t\t(uuid "{uuid.uuid4()}")\n\t)\n'
        for a, b in zip(pts, pts[1:])
    )


def poly_text(ring, layer="Edge.Cuts"):
    """A KiCad gr_poly item (closed outline, stroke 0.05 mm, unfilled) for a shapely ring."""
    pts = list(ring.coords)[:-1]
    body = " ".join(f"(xy {x:.6f} {y:.6f})" for x, y in pts)
    return (
        f"\t(gr_poly\n\t\t(pts {body})\n\t\t(stroke\n\t\t\t(width 0.05)\n\t\t\t(type solid)\n\t\t)\n\t\t(fill no)\n"
        f'\t\t(layer "{layer}")\n\t\t(uuid "{uuid.uuid4()}")\n\t)\n'
    )


def convert(xml_text, kicad_text):
    """(new KiCad text, report lines) for a board imported by KiCad from this Eagle file. Raises RefusedError."""
    if shapely is None:
        raise RefusedError(
            "shapely is not installed: uv pip install --python .venv shapely (or pip install shapely)"
        )
    eagle = read_eagle(xml_text)
    tree = sexpr_tree(kicad_text)
    report = [
        f"settings: CUT_GROW {CUT_GROW:g} mm each side, SAGITTA {SAGITTA:g} mm, TOL {TOL:g} mm",
        check_frame(kicad_text, tree, eagle),
    ]
    unmapped = set(eagle["layers"]) - kicad_mapped(eagle["layers"])
    deletes, moves = _board_undefined(kicad_text, tree, eagle, unmapped)
    fp_deletes, fp_moves, fields = _footprint_undefined(kicad_text, tree, eagle, unmapped)
    deletes += fp_deletes
    moves += fp_moves
    cut, contours, swept, widths = _milling(eagle)
    cut_deletes, new_items, cut_report, edge_lines = _cut_outline(kicad_text, tree, cut, contours)
    deletes += cut_deletes
    if cut is not None or contours:
        report.append(
            f"milling: {swept} router path(s) (bit {', '.join(f'{w:g}' for w in sorted(widths)) or '-'} mm, cut "
            f"{CUT_GROW * 1000:g} um wider each side), {len(contours)} zero-width contour line(s); "
            + cut_report[0]
        )
    else:
        report.append("milling: none")
    move_edits, moved, user_names = _assign_user_layers(kicad_text, moves, eagle["layers"])
    report.extend(moved)
    if fields:
        report.append(
            f"{len(fields)} part field(s) KiCad gave no layer (no >NAME or >VALUE text) put on F.Fab/B.Fab"
        )
    out = _splice(kicad_text, [(a, b, "") for a, b, _ in deletes] + move_edits + fields, new_items)
    report.append(
        f"removed {sum(1 for d in deletes if d[2] == 'milling')} milling drawing item(s) (replaced by the cut)"
    )
    report.extend(cut_report[1:])
    before, after = outline_junctions(edge_lines), outline_junctions(_edge_lines(out))
    report.append(
        f"outline: {after[0]} point(s) where three or more cut lines meet ({before[0]} before), {after[1]} open "
        f"end(s) ({before[1]} before)"
    )
    new_crossings = max(0, after[0] - before[0])
    if new_crossings:
        report.append(
            f"{new_crossings} new crossing(s) where the board's own outlines and its router paths cross: KiCad cannot "
            "form closed loops there and reports a malformed outline; decide in KiCad which lines the board keeps"
        )
    left = _undefined_left(out)
    if left:
        raise RefusedError(
            f"items still on UNDEFINED after the conversion ({left}); KiCad would refuse the board"
        )
    out = _declare_layers(out, user_names)
    report.append(rest_check(kicad_text, out, set(user_names)))
    report.append(verdict_line(new_crossings, after[1]))
    return out, report


def verdict_line(new_crossings, open_ends, drc_out=None, drc_raw=None):
    """The report's last line. NOT FAB-READY when the outline gained crossings, has open ends, or (when KiCad's DRC
    was run) KiCad reports any malformed outline, the ones already in KiCad's own import included: a board KiCad
    cannot form outline loops for is not ready to order, whoever caused it."""
    drc = (
        ""
        if drc_out is None
        else f", {drc_out} malformed-outline report(s) from KiCad's DRC ({drc_raw} in KiCad's own import)"
    )
    if new_crossings or open_ends or drc_out:
        return f"NOT FAB-READY: review Edge.Cuts ({new_crossings} new crossings, {open_ends} open ends{drc})"
    return f"fab-ready outline: no new crossings, no open ends{drc}"


def _board_undefined(kicad_text, tree, eagle, unmapped):
    """(deletes, moves) for board-level UNDEFINED items, each matched to its Eagle source among the plain primitives:
    a milling line is deleted (the cut replaces it), anything else moves to its Eagle layer's user layer.
    deletes: [(open, close, why)]; moves: [(open, close, Eagle layer or None, head, inside a footprint)]."""
    close, kids, heads = tree
    plain = Matcher(
        [r for r in eagle["plain"] if r["layer"] in unmapped], lambda r: [to_kicad(p) for p in r["pts"]]
    )
    deletes, moves = [], []
    for i in kids[kids[None][0]]:
        head = heads[i]
        item = kicad_text[i : close[i] + 1]
        if not (head.startswith("gr_") or head == "zone") or item_layer(item) != "UNDEFINED":
            continue
        src = plain.find(kicad_sig(item, head))
        if src is not None and src["layer"] == MILLING and head in ("gr_line", "gr_arc"):
            deletes.append((i, close[i], "milling"))
        else:
            moves.append((i, close[i], None if src is None else src["layer"], head, False))
    return deletes, moves


def _footprint_undefined(kicad_text, tree, eagle, unmapped):
    """(deletes, moves, field edits) for UNDEFINED items inside footprints, matched against the package of the
    footprint's Eagle element; a field (Value, Reference) the package gave no place (no >VALUE or >NAME text) has no
    Eagle layer and goes to the part's fabrication layer, keeping its hidden flag."""
    close, kids, heads = tree
    by_name = {e["name"]: e for e in eagle["elements"]}
    by_place = {}
    for e in eagle["elements"]:
        by_place.setdefault((round(e["x"], 2), round(-e["y"], 2), e["package"]), []).append(e)
    deletes, moves, fields = [], [], []
    for i in kids[kids[None][0]]:
        if heads[i] != "footprint":
            continue
        fp = kicad_text[i : close[i] + 1]
        fab = "B.Fab" if item_layer(fp) == "B.Cu" else "F.Fab"
        items = []
        for j in kids[i]:
            h, sub = heads[j], kicad_text[j : close[j] + 1]
            if (h.startswith("fp_") or h == "zone") and item_layer(sub) == "UNDEFINED":
                items.append((j, h, sub))
            elif h == "property" and item_layer(sub) == "UNDEFINED":
                fields.append((j, close[j], sub.replace('(layer "UNDEFINED")', f'(layer "{fab}")', 1)))
        if not items:
            continue
        element = find_element(fp, by_place, by_name)
        found = (
            match_footprint([(j, kicad_sig(sub, h)) for j, h, sub in items], element, unmapped)
            if element
            else {}
        )
        for j, h, _sub in items:
            src = found.get(j)
            if src is not None and src["layer"] == MILLING and h in ("fp_line", "fp_arc"):
                deletes.append((j, close[j], "milling"))
            else:
                moves.append((j, close[j], None if src is None else src["layer"], h, True))
    return deletes, moves, fields


def _milling(eagle):
    """(cut area or None, zero-width contour lines, router path count, bit widths) from the Eagle file's milling on
    the board and in its parts, in KiCad coordinates: each path swept by a disk of the bit's diameter plus CUT_GROW,
    arcs segmented within SAGITTA."""
    mills = [r for r in eagle["plain"] if r["layer"] == MILLING and r["kind"] == "wire"]
    mills += [
        r for e in eagle["elements"] for r in e["items"] if r["layer"] == MILLING and r["kind"] == "wire"
    ]
    swept, contours, widths = [], [], set()
    for r in mills:
        path = [to_kicad(p) for p in r["path"]]
        if r["width"] < ZERO_WIDTH:
            contours.append(LineString(path))
            continue
        widths.add(r["width"])
        radius = r["width"] / 2 + CUT_GROW
        quad = (
            max(4, math.ceil((math.pi / 2) / (2 * math.acos(1 - SAGITTA / radius))))
            if radius > SAGITTA
            else 4
        )
        swept.append(LineString(path).buffer(radius, quad_segs=quad, cap_style="round", join_style="round"))
    return (unary_union(swept) if swept else None), contours, len(swept), widths


def _cut_outline(kicad_text, tree, cut, contours):
    """(deletes, new Edge.Cuts item texts, report lines, the outline's lines before) for the milling cut.

    Edge.Cuts lines are cut lines; which side is board is not in the file, and Eagle panels nest board outlines
    inside the panel's, so no area rule is applied: items the cut does not reach stay as drawn, the others keep only
    their parts outside the cut, and the cut's own edge is added where it lies inside the outline (a slot that runs
    off the panel edge leaves a notch, not a line in the air). One overlay on KiCad's 1 nm grid splits every line
    where it meets another, so a trimmed outline and the cut's edge share their meeting points exactly (separate
    overlays left them a few nm apart: open ends)."""
    close, kids, heads = tree
    root = kids[None][0]
    edge_items = []
    for i in kids[root]:
        item = kicad_text[i : close[i] + 1]
        if heads[i].startswith("gr_") and item_layer(item) == "Edge.Cuts":
            g = edge_geometry(item, heads[i])
            if g is not None:
                edge_items.append((i, g))
    before = [g for _, g in edge_items] + contours
    if cut is None and not contours:
        return [], [], [], before
    faces, _c, dangles, _inv = polygonize_full(unary_union(before))
    inside = unary_union(list(faces.geoms))  # everything any closed outline encloses
    if inside.is_empty:
        raise RefusedError(
            "the Edge.Cuts lines enclose no area, so the milling cannot be placed against them"
        )
    notes = (
        [f"{len(dangles.geoms)} open Edge.Cuts piece(s) close no outline; left as drawn"]
        if len(dangles.geoms)
        else []
    )
    reach = cut.buffer(TOL) if cut is not None else None
    touched = [(i, g) for i, g in edge_items if reach is not None and g.intersects(reach)]
    edge_of_cut = cut.boundary if cut is not None else None
    hug = edge_of_cut.buffer(TOL) if edge_of_cut is not None else None
    parts = [g for _, g in touched] + contours + ([edge_of_cut] if edge_of_cut is not None else [])
    kept = []
    arrangement = shapely.unary_union(parts, grid_size=1e-6)
    for g in getattr(arrangement, "geoms", [arrangement]):
        if g.is_empty:
            continue
        mid = g.interpolate(0.5, normalized=True)
        if edge_of_cut is not None and mid.distance(edge_of_cut) < 1e-5:
            if inside.distance(mid) <= TOL:  # the cut's edge where it borders the panel, not in the air
                kept.append(g)
        elif cut is not None and (cut.contains(mid) or hug.covers(g)):
            continue  # an outline inside the cut, or one the router runs along (its edge replaces it)
        else:
            kept.append(g)
    net = shapely.unary_union(kept, grid_size=1e-6) if kept else LineString()
    merged = linemerge(list(getattr(net, "geoms", [net]))) if not net.is_empty else net  # one line: no Multi
    new_items = [
        chain_text(g) for g in getattr(merged, "geoms", [merged]) if not g.is_empty and g.length >= TOL
    ]
    fp_edges = sum(
        1
        for fi in kids[root]
        if heads[fi] == "footprint"
        and any(
            heads[j].startswith("fp_") and item_layer(kicad_text[j : close[j] + 1]) == "Edge.Cuts"
            for j in kids[fi]
        )
    )
    if fp_edges:
        notes.append(
            f"{fp_edges} part(s) carry their own Edge.Cuts drawing, which the cut was not applied to"
        )
    cut_inside = cut.intersection(inside).area if cut is not None else 0.0
    line = (
        f"{cut_inside:.2f} mm2 cut inside the outline; {len(touched)} outline item(s) the cut reaches trimmed, "
        f"{len(edge_items) - len(touched)} kept as drawn; {len(new_items)} line chain(s) written"
    )
    return [(i, close[i], "outline") for i, _ in touched], new_items, [line] + notes, before


def _splice(kicad_text, edits, new_items):
    """The board text with `edits` [(open, close, replacement; "" deletes the item's whole line)] applied from the
    end backwards, and `new_items` appended before the board's closing parenthesis."""
    out = kicad_text
    for a, b, rep in sorted(edits, key=lambda e: e[0], reverse=True):
        if rep:
            out = out[:a] + rep + out[b + 1 :]
            continue
        lo, hi = a, b + 1
        while lo > 0 and out[lo - 1] in " \t":
            lo -= 1
        if hi < len(out) and out[hi] == "\n":
            hi += 1
        out = out[:lo] + out[hi:]
    end = out.rstrip().rfind(")")
    return out[:end] + "".join(new_items) + out[end:]


def rest_of_board(text, drop_layers, raw=False):
    """The board without what the converter may change, as a list of whitespace-normalized item texts in file order:
    the layers table, every graphic item or zone on a layer in `drop_layers` (Edge.Cuts, UNDEFINED and the user
    layers the converter fills), and the same inside footprints. With raw=True (KiCad's own import) a footprint field
    on UNDEFINED is read as the converter places it, on the part's fabrication layer (F.Fab, B.Fab on the back)."""
    close, kids, heads = sexpr_tree(text)
    root = kids[None][0]
    norm = lambda t: re.sub(r"\s+", " ", t).strip()  # noqa: E731
    out = []
    for i in kids[root]:
        h, item = heads[i], text[i : close[i] + 1]
        if h == "layers" or ((h.startswith("gr_") or h == "zone") and item_layer(item) in drop_layers):
            continue
        if h != "footprint":
            out.append(norm(item))
            continue
        fab = "B.Fab" if item_layer(item) == "B.Cu" else "F.Fab"
        cuts = []
        for j in kids[i]:
            sub = text[j : close[j] + 1]
            if (heads[j].startswith("fp_") or heads[j] == "zone") and item_layer(sub) in drop_layers:
                cuts.append((j - i, close[j] - i + 1, ""))
            elif raw and heads[j] == "property" and item_layer(sub) == "UNDEFINED":
                cuts.append(
                    (j - i, close[j] - i + 1, sub.replace('(layer "UNDEFINED")', f'(layer "{fab}")', 1))
                )
        for a, b, rep in reversed(cuts):
            item = item[:a] + rep + item[b:]
        out.append(norm(item))
    return out


def rest_check(raw_text, out_text, user_layers):
    """The report line saying the rest of the board (parts, pads, tracks, vias, zones, nets, other drawings) is
    identical to KiCad's own import; raises RefusedError at the first difference (a converter bug, nothing written)."""
    drop = {"Edge.Cuts", "UNDEFINED"} | set(user_layers)
    a, b = rest_of_board(raw_text, drop, raw=True), rest_of_board(out_text, drop)
    if a != b:
        k = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        what = (a[k] if k < len(a) else b[k])[:60]
        raise RefusedError(
            f"internal check failed: item {k} differs from KiCad's import ({what!r}); nothing written"
        )
    counts = {}
    for t in a:
        h = t[1:].split(" ", 1)[0]
        counts[h] = counts.get(h, 0) + 1
    shown = ", ".join(
        f"{counts.get(h, 0)} {h}" for h in ("footprint", "segment", "arc", "via", "zone", "net")
    )
    return f"rest of the board identical to KiCad's import ({shown}; {len(a)} items compared)"


def _edge_lines(text):
    """Shapely lines of every board-level Edge.Cuts item in a KiCad board text."""
    tree = sexpr_tree(text)
    out = []
    for i in children(tree, tree[1][None][0]):
        item = text[i : tree[0][i] + 1]
        if tree[2][i].startswith("gr_") and item_layer(item) == "Edge.Cuts":
            g = edge_geometry(item, tree[2][i])
            if g is not None:
                out.append(g)
    return out


def outline_junctions(lines):
    """(points where three or more outline lines meet, open ends) of a set of Edge.Cuts lines, on KiCad's 1 nm grid
    after splitting every line where it meets another. KiCad's DRC calls an outline malformed at either: it needs
    separate simple closed loops."""
    if not lines:
        return 0, 0
    net = shapely.unary_union(lines, grid_size=1e-6)  # splits every line where it meets another (shapely 2.0)
    deg = {}
    for g in getattr(net, "geoms", [net]):
        c = list(g.coords)
        if len(c) < 2 or c[0] == c[-1]:
            continue
        deg[c[0]] = deg.get(c[0], 0) + 1
        deg[c[-1]] = deg.get(c[-1], 0) + 1
    return sum(1 for n in deg.values() if n >= 3), sum(1 for n in deg.values() if n == 1)


def _undefined_left(text):
    """A summary ("2 property, 1 fp_text") of the items whose own layer is still UNDEFINED, or "" when none."""
    if '"UNDEFINED"' not in text:
        return ""
    close, kids, heads = sexpr_tree(text)
    count = {}
    for i, h in heads.items():
        if any(
            text[k : close[k] + 1].startswith('(layer "UNDEFINED"') for k in kids[i] if heads[k] == "layer"
        ):
            count[h] = count.get(h, 0) + 1
    return ", ".join(f"{n} {h}" for h, n in sorted(count.items())) or "a reference in a layer list"


def _assign_user_layers(kicad_text, layer_moves, names):
    """(edits [(open, close, new item text)], report lines, {user layer: name}) moving each UNDEFINED item to the
    user layer of its Eagle layer; zones become unfilled polygons there (a zone cannot live on a user layer)."""
    used = set(re.findall(r'\(layer\s+"(User\.\d+)"', kicad_text))
    named = set(re.findall(r'\(\d+\s+"(User\.\d+)"\s+user\s+"', kicad_text))
    free = [f"User.{n}" for n in range(1, 46) if f"User.{n}" not in used and f"User.{n}" not in named]
    want = {}
    for _, _, lay, _, _ in layer_moves:
        key = lay if lay is not None else -1
        want[key] = want.get(key, 0) + 1
    if len(want) > len(free):
        raise RefusedError(
            f"{len(want)} Eagle layers with no KiCad counterpart carry items, but only {len(free)} of KiCad's 45 user "
            "layers are free; nothing written (move or delete drawings on the extra Eagle layers first)"
        )
    chosen = {}
    for key in sorted(want, key=lambda k: (k < 0, k)):
        chosen[key] = free.pop(0)
    user_names = {}
    for key, ul in chosen.items():
        user_names[ul] = "Eagle unmapped" if key < 0 else f"Eagle {key} {names.get(key, '?')}"
    edits = []
    for a, b, lay, head, in_fp in layer_moves:
        ul = chosen[lay if lay is not None else -1]
        item = kicad_text[a : b + 1]
        if head == "zone":
            pts = pts_of(item)
            if len(pts) > 2:
                body = " ".join(f"(xy {x:.6f} {y:.6f})" for x, y in pts)
                kind = "fp_poly" if in_fp else "gr_poly"
                item = (
                    f"({kind}\n\t\t(pts {body})\n\t\t(stroke\n\t\t\t(width 0.1)\n\t\t\t(type solid)\n\t\t)\n"
                    f'\t\t(fill no)\n\t\t(layer "{ul}")\n\t\t(uuid "{uuid.uuid4()}")\n\t)'
                )
            else:
                item = item.replace('(layer "UNDEFINED")', f'(layer "{ul}")', 1)
        else:
            item = item.replace('"UNDEFINED"', f'"{ul}"', 1)
        edits.append((a, b, item))
    lines = [f'user layer {ul} "{user_names[ul]}": {want[key]} item(s)' for key, ul in chosen.items()]
    return edits, lines, user_names


def _declare_layers(text, user_names):
    """The board text with each chosen user layer declared in its layers table under its Eagle name (KiCad
    numbers User.N as 39 + 2 (N - 1))."""
    for ul, name in user_names.items():
        n = int(ul.split(".")[1])
        lid = 39 + 2 * (n - 1)
        decl = f'({lid} "{ul}" user "{name}")'
        m = re.search(r"\(\s*" + str(lid) + r'\s+"' + re.escape(ul) + r'"\s+user\s*\)', text)
        if m:
            text = text[: m.start()] + decl + text[m.end() :]
            continue
        lt = re.search(r"\n(\t)\(layers\b", text)
        if not lt:
            raise RefusedError("the imported board has no layers table")
        # insert before the table's closing parenthesis: the first line that is just "\t)" after the table opens
        close_at = text.index("\n\t)", lt.end())
        text = text[:close_at] + f"\n\t\t{decl}" + text[close_at:]
    return text


def without_undefined(text):
    """The board text with every item whose own layer is UNDEFINED removed (outermost items only): KiCad's import as
    KiCad can load it, the reference the converted board's DRC is compared with."""
    close, kids, heads = sexpr_tree(text)
    spans = sorted(
        (i, close[i])
        for i, h in heads.items()
        if any(
            text[k : close[k] + 1].startswith('(layer "UNDEFINED"') for k in kids[i] if heads[k] == "layer"
        )
    )
    keep, end = [], -1
    for a, b in spans:
        if a > end:
            keep.append((a, b))
            end = b
    for a, b in reversed(keep):
        text = text[:a] + text[b + 1 :]
    return text


def drc_outline(kicad_cli, path):
    """How many malformed-outline reports KiCad's DRC gives for a board, or None when the DRC could not run."""
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(path))) as d:
        js = os.path.join(d, "drc.json")
        subprocess.run(
            [kicad_cli, "pcb", "drc", "--format", "json", "-o", js, path], capture_output=True, check=False
        )
        if not os.path.exists(js):
            return None
        with open(js, encoding="utf-8") as f:
            return sum(1 for v in json.load(f).get("violations", []) if v.get("type") == "invalid_outline")


def load_check(kicad_cli, path):
    """None when KiCad loads the board (an Edge.Cuts SVG export succeeds), else KiCad's message."""
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(path))) as d:
        r = subprocess.run(
            [
                kicad_cli,
                "pcb",
                "export",
                "svg",
                "--layers",
                "Edge.Cuts",
                "--mode-single",
                "--page-size-mode",
                "2",
                "-o",
                os.path.join(d, "edge.svg"),
                path,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode != 0 or not os.path.exists(os.path.join(d, "edge.svg")):
            return (r.stdout + r.stderr).strip() or f"kicad-cli exited {r.returncode}"
    return None


def main(argv=None):
    """Command line: import with kicad-cli, convert, write OUT, check KiCad loads it. Exit 0 when done, 1 when KiCad's
    load check failed, 2 when refused (the reason on stderr, nothing written), 3 when written but NOT FAB-READY (the
    outline gained crossings or has open ends: review Edge.Cuts in KiCad)."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("brd", help="Eagle board file (.brd, XML; only read)")
    ap.add_argument("out", help="KiCad board to write (.kicad_pcb; must not exist)")
    ap.add_argument("--report", help="also write the report to this file")
    ap.add_argument("--no-load-check", action="store_true", help="skip the final kicad-cli load check")
    a = ap.parse_args(argv)
    try:
        if not os.path.isfile(a.brd):
            raise RefusedError(f"{a.brd} is not a file")
        if os.path.exists(a.out):
            raise RefusedError(
                f"{a.out} exists; this tool writes only new files (delete it or pick another name)"
            )
        if os.path.abspath(a.out) == os.path.abspath(a.brd):
            raise RefusedError("the output would replace the input")
        if shapely is None:
            raise RefusedError(
                "shapely is not installed: uv pip install --python .venv shapely (or pip install shapely)"
            )
        kicad_cli = shutil.which("kicad-cli")
        if not kicad_cli:
            raise RefusedError("kicad-cli is not on PATH (it comes with KiCad 8 or later)")
        with open(a.brd, encoding="utf-8", errors="replace") as f:
            xml_text = f.read()
        with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(a.out)) or ".") as d:
            raw = os.path.join(d, "import.kicad_pcb")
            r = subprocess.run(
                [kicad_cli, "pcb", "import", "--format", "eagle", "-o", raw, a.brd],
                capture_output=True,
                text=True,
                check=False,
            )
            if r.returncode != 0 or not os.path.exists(raw):
                raise RefusedError("kicad-cli could not import the board: " + (r.stdout + r.stderr).strip())
            with open(raw, encoding="utf-8") as f:
                raw_text = f.read()
            text, report = convert(xml_text, raw_text)
            drc_raw = None
            if not a.no_load_check:
                base = os.path.join(d, "import-without-undefined.kicad_pcb")
                with open(base, "w", encoding="utf-8") as f:
                    f.write(without_undefined(raw_text))
                drc_raw = drc_outline(kicad_cli, base)
        with open(a.out, "x", encoding="utf-8") as f:  # "x": never replaces a file that appeared meanwhile
            f.write(text)
        verdict = report.pop()  # the fab-ready line stays the report's last line
        if not a.no_load_check:
            err = load_check(kicad_cli, a.out)
            report.append("KiCad load check: ok" if err is None else f"KiCad load check: FAILED: {err}")
            m = re.search(r"\((\d+) new crossings, (\d+) open ends", verdict)
            crossings, open_ends = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
            verdict = verdict_line(crossings, open_ends, drc_outline(kicad_cli, a.out), drc_raw)
        report.append(verdict)
        msg = "\n".join(report)
        print(msg)
        if a.report:
            with open(a.report, "w", encoding="utf-8") as f:
                f.write(msg + "\n")
        if any("FAILED" in line for line in report):
            return 1
        return 3 if verdict.startswith("NOT FAB-READY") else 0
    except RefusedError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
