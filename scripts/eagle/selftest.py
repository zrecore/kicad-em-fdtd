#!/usr/bin/env python3
"""Self-test of the Eagle board converter on synthetic boards (needs shapely; skipped without it).
Run: .venv/bin/python scripts/eagle/selftest.py (the end-to-end part runs only where kicad-cli is installed).

The fixtures are made up: a 50 x 30 mm board with router paths whose cut areas have closed forms, so the converted
outline is checked against arithmetic, not against shapely's own answer."""

import math
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import eagle_to_kicad as E  # noqa: E402

if E.shapely is None:
    print("eagle converter: skipped (shapely is not installed)")
    sys.exit(0)

OUT = os.path.join(REPO, "out", "eagle-selftest")
shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(OUT)


def check(name, ok, detail=""):
    """Prints one result; stops the test at the first failure."""
    print(("ok   " if ok else "FAIL ") + name + (" " + detail if detail else ""))
    if not ok:
        sys.exit(1)


# ---------------------------------------------------------------- the synthetic Eagle board (mm, y up)
W, H = 50.0, 30.0
LAYERS = {
    1: "Top",
    16: "Bottom",
    20: "Dimension",
    21: "tPlace",
    23: "tOrigins",
    41: "tRestrict",
    46: "Milling",
    47: "Measures",
}
# router paths: (points, bit width)
SLOT_A = ([(10, 10), (30, 10)], 2.0)  # straight, inside
SLOT_B = ([(35, 5), (45, 5), (45, 20)], 1.5)  # an L, inside
SLOT_C = ([(5, 0), (5, 8)], 2.0)  # starts on the bottom edge: a notch
LOOP_D = (
    [(15, 18), (25, 18), (25, 26), (15, 26), (15, 18)],
    1.0,
)  # a closed loop: a channel around an island
PKG_SLOT = (
    (-2, 0),
    (2, 0),
    1.0,
)  # a part's own milling slot, local; the part sits at (40, 25) turned 90 degrees
PART = (40.0, 25.0, "R90")
# a curved router path: a quarter circle of radius 5 about (4, 16), counterclockwise from (9, 16) to (4, 21); its
# mirror image across the chord (a wrong reading of Eagle's curve sign) would bend the other way, about (9, 21)
ARC_E = ((9.0, 16.0), (4.0, 21.0), 90.0, 1.0)
ARC_MID = (
    4 + 5 / math.sqrt(2),
    16 + 5 / math.sqrt(2),
)  # on the true arc; the mirrored arc passes 3 mm from it


def area_straight(length, w):
    """Area swept by a disk of diameter w along a straight line of `length`: a rectangle and two half disks."""
    return length * w + math.pi * (w / 2) ** 2


def area_l(l1, l2, w):
    """Area swept along an L (a 90-degree turn) with round ends and corner: two rectangles that overlap in an r x r
    square on the inside, a quarter disk filling the outside corner, two half-disk ends."""
    r = w / 2
    return 2 * r * (l1 + l2) - r * r + math.pi * r * r / 4 + math.pi * r * r


def area_loop(perimeter, w, corners=4):
    """Area of a channel swept around a closed loop with `corners` 90-degree corners: rectangles along the sides,
    a quarter disk outside each corner, minus the r x r overlap inside each corner."""
    r = w / 2
    return perimeter * w + corners * (math.pi * r * r / 4 - r * r)


def wire_xml(p, q, w, layer):
    """An Eagle <wire> element."""
    return f'<wire x1="{p[0]}" y1="{p[1]}" x2="{q[0]}" y2="{q[1]}" width="{w}" layer="{layer}"/>'


def eagle_doc(plain, lib="<libraries/>", el="<elements/>"):
    """A whole Eagle 7 board file around the given <plain>, <libraries> and <elements> contents (what kicad-cli needs
    to import it)."""
    lay = "".join(
        f'<layer number="{n}" name="{nm}" color="1" fill="1" visible="yes" active="yes"/>'
        for n, nm in LAYERS.items()
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE eagle SYSTEM "eagle.dtd">\n<eagle version="7.6.0"><drawing>'
        '<settings><setting alwaysvectorfont="no"/></settings><grid distance="0.1" unitdist="inch" unit="inch" '
        'style="lines" multiple="1" display="no" altdistance="0.01" altunitdist="inch" altunit="inch"/>'
        f"<layers>{lay}</layers><board><plain>{plain}</plain>{lib}<attributes/><variantdefs/>"
        '<classes><class number="0" name="default" width="0" drill="0"/></classes><designrules name="default"/>'
        f"{el}<signals/></board></drawing></eagle>\n"
    )


def eagle_board():
    """The synthetic Eagle XML text."""
    corners = [(0, 0), (W, 0), (W, H), (0, H)]
    plain = [wire_xml(corners[k], corners[(k + 1) % 4], 0, 20) for k in range(4)]
    for pts, w in (SLOT_A, SLOT_B, SLOT_C, LOOP_D):
        plain += [wire_xml(pts[k], pts[k + 1], w, 46) for k in range(len(pts) - 1)]
    a, b, curve, w = ARC_E
    plain.append(
        f'<wire x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}" width="{w}" layer="46" curve="{curve}"/>'
    )
    plain.append(wire_xml((2, 28), (12, 28), 0.1, 47))  # a measure line: not milling, must go to a user layer
    plain.append('<text x="2" y="25" size="1" layer="47">NOTE</text>')
    plain.append(
        '<rectangle x1="30" y1="22" x2="34" y2="26" layer="41"/>'
    )  # a keepout rectangle (a zone in KiCad)
    a, b, w = PKG_SLOT
    pkg = wire_xml(a, b, w, 46) + wire_xml((-1, -1), (1, -1), 0.1, 23) + wire_xml((-1, 1), (1, 1), 0.1, 21)
    lib = f'<libraries><library name="t"><packages><package name="SLOTPART">{pkg}</package></packages></library></libraries>'
    el = f'<elements><element name="J" library="t" package="SLOTPART" value="" x="{PART[0]}" y="{PART[1]}" rot="{PART[2]}"/></elements>'
    return eagle_doc("".join(plain), lib, el)


# ---------------------------------------------------------------- a stand-in for KiCad's import of it


def gr_line(p, q, layer, w=0.05, head="gr_line"):
    """A KiCad line item at KiCad coordinates."""
    return f'\t({head} (start {p[0]} {p[1]}) (end {q[0]} {q[1]}) (stroke (width {w}) (type solid)) (layer "{layer}") (uuid "u"))\n'


def kicad_import(flip=True):
    """What kicad-cli makes of eagle_board(), as measured: mapped layers converted, every other layer UNDEFINED, the
    part as a footprint at (x, -y) with local items at (x, -y). flip=False writes the outline unflipped (a frame
    the converter must refuse)."""
    k = (lambda p: (p[0], -p[1])) if flip else (lambda p: p)
    corners = [(0, 0), (W, 0), (W, H), (0, H)]
    body = "".join(gr_line(k(corners[i]), k(corners[(i + 1) % 4]), "Edge.Cuts") for i in range(4))
    for pts, w in (SLOT_A, SLOT_B, SLOT_C, LOOP_D):
        body += "".join(gr_line(k(pts[i]), k(pts[i + 1]), "UNDEFINED", w) for i in range(len(pts) - 1))
    a, b, _curve, w = ARC_E
    body += (
        f"\t(gr_arc (start {a[0]} {-a[1]}) (mid {ARC_MID[0]} {-ARC_MID[1]}) (end {b[0]} {-b[1]}) "
        f'(stroke (width {w}) (type solid)) (layer "UNDEFINED") (uuid "u"))\n'
    )
    body += gr_line(k((2, 28)), k((12, 28)), "UNDEFINED", 0.1)
    body += '\t(gr_text "NOTE" (at 2 -25 0) (layer "UNDEFINED") (uuid "u") (effects (font (size 1 1))))\n'
    body += '\t(zone (layer "UNDEFINED") (uuid "u") (polygon (pts (xy 30 -22) (xy 34 -22) (xy 34 -26) (xy 30 -26))))\n'
    a, b, w = PKG_SLOT
    lk = lambda p: (p[0], -p[1])  # noqa: E731
    fp = (
        f'\t(footprint "SLOTPART" (layer "F.Cu") (uuid "u") (at {PART[0]} {-PART[1]} 90)\n'
        '\t\t(property "Reference" "J0" (at 0 0 90) (layer "F.SilkS") (uuid "u"))\n'
        + gr_line(lk(a), lk(b), "UNDEFINED", w, "fp_line")
        + gr_line(lk((-1, -1)), lk((1, -1)), "UNDEFINED", 0.1, "fp_line")
        + gr_line(lk((-1, 1)), lk((1, 1)), "F.SilkS", 0.1, "fp_line")
        + "\t)\n"
    )
    layers = (
        "\t(layers\n"
        + "".join(
            f'\t\t({n} "{nm}" {kind})\n'
            for n, nm, kind in (
                (0, "F.Cu", "signal"),
                (2, "B.Cu", "signal"),
                (5, "F.SilkS", "user"),
                (25, "Edge.Cuts", "user"),
                (39, "User.1", "user"),
                (41, "User.2", "user"),
            )
        )
        + "\t)\n"
    )
    copper = (
        '\t(net 0 "")\n\t(segment (start 20 -2) (end 30 -2) (width 0.25) (layer "F.Cu") (net 0) (uuid "s"))\n'
        '\t(via (at 25 -3) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 0) (uuid "v"))\n'
    )
    return f'(kicad_pcb\n\t(version 20260206)\n\t(generator "pcbnew")\n{layers}{copper}{body}{fp})\n'


def board_area(text):
    """The board area of a converted KiCad text, even-odd over its board-level Edge.Cuts items."""
    tree = E.sexpr_tree(text)
    root = tree[1][None][0]
    lines = []
    for i in E.children(tree, root):
        item = text[i : tree[0][i] + 1]
        if tree[2][i].startswith("gr_") and E.item_layer(item) == "Edge.Cuts":
            g = E.edge_geometry(item, tree[2][i])
            if g is not None:
                lines.append(g)
    region, _ = E.region_of(lines)
    return region.area


xml_text = eagle_board()
text, report = E.convert(xml_text, kicad_import())
rep = "\n".join(report)
open(os.path.join(OUT, "converted.kicad_pcb"), "w").write(text)


# ---- the cut geometry
# the converter cuts each path E.CUT_GROW wider than its bit on every side (so a path that grazes an outline crosses it)
def cw(w):
    """The width actually cut for a bit of width w (mm)."""
    return w + 2 * E.CUT_GROW


removed = (
    area_straight(20, cw(2.0))  # A
    + area_l(10, 15, cw(1.5))  # B
    + (
        8 * cw(2.0) + math.pi * (cw(2.0) / 2) ** 2 / 2
    )  # C: the part inside the board (the other half disk is outside)
    + area_loop(36, cw(1.0))  # D
    + area_straight(4, cw(1.0))  # the part's slot
    + (math.pi / 2) * 5 * cw(1.0)
    + math.pi * (cw(1.0) / 2) ** 2  # E: a quarter ring sector and two half-disk ends
)
got = board_area(text)
want = W * H - removed
check(
    "board area after the cuts matches the closed forms (rectangles, half disks, corners)",
    abs(got - want) < 0.2,
    f"{got:.3f} vs {want:.3f} mm2",
)
check("no UNDEFINED layer is left (KiCad refuses to open a board with one)", '"UNDEFINED"' not in text)
check(
    "the rest of the board (tracks, vias, nets, parts) is identical to KiCad's import",
    any(
        line.startswith("rest of the board identical") and "1 segment" in line and "1 via" in line
        for line in report
    ),
    rep,
)
tampered = text.replace("(via (at 25 -3)", "(via (at 25.1 -3)")
try:
    E.rest_check(kicad_import(), tampered, {"User.1", "User.2", "User.3"})
    check("a changed via outside the outline is caught by the rest-of-board check", False)
except E.RefusedError as e:
    check(
        "a changed via outside the outline is caught by the rest-of-board check", "differs" in str(e), str(e)
    )
check(
    "a board with no new crossings or open ends ends its report fab-ready",
    report[-1].startswith("fab-ready"),
    report[-1],
)
tree_c = E.sexpr_tree(text)
region_c, _ = E.region_of(
    [
        E.edge_geometry(text[i : tree_c[0][i] + 1], tree_c[2][i])
        for i in E.children(tree_c, tree_c[1][None][0])
        if tree_c[2][i].startswith("gr_") and E.item_layer(text[i : tree_c[0][i] + 1]) == "Edge.Cuts"
    ]
)
check(
    "a curved router path bends the way Eagle's curve sign says (its midpoint is cut, not board)",
    not region_c.contains(E.shapely.geometry.Point(ARC_MID[0], -ARC_MID[1])),
)
check(
    "the milling drawings themselves are gone (9 on the board, 1 in the part; the cut replaces them)",
    "removed 10 milling" in rep,
    rep,
)
# closed: cutouts A, B, the part's slot, D's channel and the island inside it; the notch is an open chain that joins
# the outer edge's untouched lines, which stay as drawn
n_poly = len(re.findall(r'\(gr_poly[^()]*\(pts[^"]*\(layer "Edge\.Cuts"\)', text))
check(
    "the cut gives six closed outlines: five cutouts and the island a closed loop leaves",
    n_poly == 6,
    f"{n_poly}",
)
check(
    "outline lines the cut does not reach stay exactly as drawn (the top edge)",
    "(start 50.0 -30.0) (end 0 -30.0)" in text,
)

# ---- the other unmapped layers
check(
    "the measure line and text go to a user layer named after their Eagle layer",
    '"Eagle 47 Measures"' in text and 'user layer User.3 "Eagle 47 Measures": 2 item(s)' in rep,
    rep,
)
check(
    "the keepout rectangle (a zone in KiCad) becomes an unfilled polygon on the tRestrict user layer",
    '"Eagle 41 tRestrict"' in text and "(zone" not in text,
    rep,
)
check(
    "a part's own drawing on tOrigins is matched inside the footprint and moved to its user layer",
    '"Eagle 23 tOrigins"' in text and "Eagle unmapped" not in rep,
    rep,
)
check(
    "user layers already declared are reused under the new names",
    '(39 "User.1" user "Eagle 23 tOrigins")' in text and '(41 "User.2" user "Eagle 41 tRestrict")' in text,
)
check("a new user layer is declared in the layers table", '(43 "User.3" user "Eagle 47 Measures")' in text)


# ---- a board outline nested inside the panel outline (Eagle panels draw each board's Dimension inside the panel's)
def rect_edges(x0, y0, x1, y1):
    """The four edges of a rectangle as point pairs."""
    return [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]


def nested_pair():
    """(Eagle XML, KiCad stand-in) of a 40 x 20 panel holding a 20 x 10 board outline, and a router path along
    y = 4.5 whose 2 mm channel (y 3.5 to 5.5) eats the board's bottom edge (y = 5)."""
    edges = rect_edges(0, 0, 40, 20) + rect_edges(10, 5, 30, 15)
    plain = "".join(wire_xml(a, b, 0, 20) for a, b in edges) + wire_xml((5, 4.5), (35, 4.5), 2.0, 46)
    xml = eagle_doc(plain)
    k = lambda p: (p[0], -p[1])  # noqa: E731
    body = "".join(gr_line(k(a), k(b), "Edge.Cuts") for a, b in edges)
    body += gr_line(k((5, 4.5)), k((35, 4.5)), "UNDEFINED", 2.0)
    layers = '\t(layers\n\t\t(0 "F.Cu" signal)\n\t\t(25 "Edge.Cuts" user)\n\t)\n'
    return xml, f"(kicad_pcb\n\t(version 20260206)\n{layers}{body})\n"


nested, nested_report = E.convert(*nested_pair())
check(
    "a router channel meeting a nested board outline's sides ends the report NOT FAB-READY",
    nested_report[-1].startswith("NOT FAB-READY: review Edge.Cuts (")
    and "new crossings" in nested_report[-1],
    nested_report[-1],
)
check(
    "a nested board outline keeps the edges the cut does not reach (its top edge stays as drawn)",
    "(start 30 -15) (end 10 -15)" in nested,
)
check(
    "the board's bottom edge inside the channel is gone and the channel's edge (y = 5.5 + CUT_GROW) takes its place",
    "(start 10 -5) (end 30 -5)" not in nested and f"{-(5.5 + E.CUT_GROW):.6f}" in nested,
)


# ---- one slot alone inside a board: the cut gives a single outline line (shapely returns no collection then)
def single_slot_pair():
    """(Eagle XML, KiCad stand-in) of a 30 x 20 board with one 10 mm slot, 1 mm bit, inside it."""
    edges = rect_edges(0, 0, 30, 20)
    plain = "".join(wire_xml(a, b, 0, 20) for a, b in edges) + wire_xml((10, 10), (20, 10), 1.0, 46)
    k = lambda p: (p[0], -p[1])  # noqa: E731
    body = "".join(gr_line(k(a), k(b), "Edge.Cuts") for a, b in edges)
    body += gr_line(k((10, 10)), k((20, 10)), "UNDEFINED", 1.0)
    layers = '\t(layers\n\t\t(0 "F.Cu" signal)\n\t\t(25 "Edge.Cuts" user)\n\t)\n'
    return eagle_doc(plain), f"(kicad_pcb\n\t(version 20260206)\n{layers}{body})\n"


single, single_report = E.convert(*single_slot_pair())
check(
    "one slot alone becomes one closed cutout and the board stays fab-ready",
    len(re.findall(r"\(gr_poly", single)) == 1 and single_report[-1].startswith("fab-ready"),
    single_report[-1],
)
check(
    "its area is the board minus one swept slot",
    abs(board_area(single) - (600 - area_straight(10, cw(1.0)))) < 0.05,
    f"{board_area(single):.3f} mm2",
)

# ---- refusals
try:
    E.convert(xml_text, kicad_import(flip=False))
    check("an import whose outline is not at (x, -y) is refused", False)
except E.RefusedError as e:
    check("an import whose outline is not at (x, -y) is refused", "Dimension" in str(e), str(e))
existing = os.path.join(OUT, "exists.kicad_pcb")
open(existing, "w").write("keep me")
src = os.path.join(OUT, "board.brd")
open(src, "w").write(xml_text)
rc = E.main([src, existing, "--no-load-check"])
check("an existing output file is refused and left untouched", rc == 2 and open(existing).read() == "keep me")
check(
    "a missing input is refused",
    E.main([os.path.join(OUT, "missing.brd"), os.path.join(OUT, "x.kicad_pcb")]) == 2,
)
try:
    E.read_eagle("<eagle><drawing><schematic/></drawing></eagle>")
    check("a schematic is refused", False)
except E.RefusedError as e:
    check("a schematic is refused", "board" in str(e), str(e))

# ---- end to end through kicad-cli, where it is installed
cli = shutil.which("kicad-cli")
if cli is None:
    print("skip end to end: kicad-cli is not installed")
else:
    out = os.path.join(OUT, "e2e.kicad_pcb")
    raw = os.path.join(OUT, "raw.kicad_pcb")
    subprocess.run(
        [cli, "pcb", "import", "--format", "eagle", "-o", raw, src], capture_output=True, check=False
    )
    raw_err = E.load_check(cli, raw)
    check(
        "kicad-cli's own import of the board does not load (the reason this tool exists)",
        raw_err is not None,
        (raw_err or "")[:120],
    )
    rc = E.main([src, out, "--report", os.path.join(OUT, "e2e.txt")])
    check(
        "end to end: the converted board loads in KiCad",
        rc == 0 and "load check: ok" in open(os.path.join(OUT, "e2e.txt")).read(),
    )
    with open(out) as f:
        e2e = f.read()
    check(
        "end to end: the same board area as the closed forms",
        abs(board_area(e2e) - want) < 0.2,
        f"{board_area(e2e):.3f} vs {want:.3f} mm2",
    )
    nsrc = os.path.join(OUT, "nested.brd")
    with open(nsrc, "w") as f:
        f.write(nested_pair()[0])
    rc = E.main([nsrc, os.path.join(OUT, "nested.kicad_pcb"), "--report", os.path.join(OUT, "nested.txt")])
    with open(os.path.join(OUT, "nested.txt")) as f:
        last = f.read().strip().splitlines()[-1]
    check(
        "end to end: a board whose outline gains crossings exits 3, NOT FAB-READY last",
        rc == 3 and "NOT FAB-READY" in last,
        last,
    )
shutil.rmtree(OUT, ignore_errors=True)
print("eagle converter: ok")
