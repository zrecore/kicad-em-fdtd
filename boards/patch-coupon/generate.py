#!/usr/bin/env python3
"""A two-mode rectangular patch coupon on OSH Park's 2-layer service: KiCad 10 board and solver snapshot.

Why a patch with two modes. The patch is the structure the solver is checked best on (docs/trust.md). With L and W
different and the feed off both center lines, both TM10 (along L) and TM01 (along W) show as dips. The absolute
frequencies move together with the board's Dk and thickness (the fab allows +-10 % on the core), but their ratio
hardly moves: the ratio tests the solver, and the level then gives the Dk of this board. One board, one connector.

Why one hole. A stock vertical SMA jack has four ground legs 2.54 mm from its pin (KiCad Connector_Coaxial,
132134 and others); in plated holes they would rise through the patch and change it. Here only the pin goes
through: the jack sits on the bottom, its legs are trimmed and soldered to four surface pads of the bottom ground (they
also give the ground zone a pad: without one KiCad treats it as an island and a refill may delete it). The pad
is KiCad's for that jack family (pin hole 1.5 mm, pad 2.05 mm); it has NOT been checked against the maker's
drawing: compare before ordering.

The calibration board. One small design with the same jack and the same hole; OSH Park makes three copies of every
design, and the three copies are the three standards: OPEN (nothing fitted), SHORT (four 0 ohm 0603) and LOAD (four
200 ohm 0603 around the pin: 50 ohm and a quarter of one part's inductance. Two 100 ohm parts would shift the mode
ratio by 0.2 to 0.35 %, cal_error.py, which is more than the coupon is meant to resolve). So the VNA's reference plane is the
pin at the top of the board, where the solver's port is, and the jack and its hole are calibrated away. The load is
not perfect (see cal_error.py for what that does to the answer).

The antenna is dimensioned from the cavity model with Hammerstad's edge extension; nothing is copied from a
vendor's design. The stackup is data/fab_profiles.json, profile oshpark_2layer (sources there).

Frame: board x along L, y along W, millimeters, the board's corner at (0, 0), KiCad's y down.

  generate.py [--f10 GHZ] [--f01 GHZ] [--margin MM] [--out DIR]     default: 2.40 and 2.75 GHz, 10 mm
writes DIR/patch_coupon.kicad_pcb, .kicad_pro, snapshot.json and design.json, and prints the price.
"""

import argparse
import json
import math
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schematic  # noqa: E402

REPO = Path(__file__).resolve().parent.parent.parent
NS = uuid.UUID("6b0a6f7e-55f1-4a54-9a0e-0f6d1a3c7b21")  # fixed, so regenerating gives the same file
C0 = 299_792_458.0
EDGE_INSET = 0.4  # copper to board edge: OSH Park's 15 mil keepout, rounded up
PIN_HOLE, PIN_PAD = 1.5, 2.05
B_CLEAR = (
    4.1  # diameter of the opening in the bottom ground around the pin: the jack's own dielectric diameter
)
LEG_PITCH, LEG_PAD = 2.54, 2.0  # the trimmed legs' surface pads; 2.0 keeps their corners clear of the opening
BARE = 5.5  # side of the corner without copper or mask on either side, where a caliper finds the core's thickness
MARK, MARK_IN = (
    2.0,
    1.5,
)  # the scanner's copper marks in the other three corners: side, and distance from the edges
MASK_OPEN = 3.0  # the mask is open this far beyond the patch, so the fringing field sees no mask
CAL_SIDE = 14.0  # the calibration board is a square of this side, mm
R_PAD, R_AT = (0.8, 0.95), 1.65  # 0603 pad (along x, along y) and the pitch of its two pads
R_IN = (
    1.35  # distance of a resistor's inner pad from the pin: it overlaps the pin's pad, so no track is needed
)
CAL_GND_IN = 2.2  # the top ground of the calibration board starts this far from the pin (the parts bridge it)
CAL_VIA, CAL_DRILL = 0.6, 0.3
PRICE_IN2 = 5.0  # USD per square inch for three boards, docs.oshpark.com/services/two-layer, read 2026-11-26


def load_profile():
    """The fab's 2-layer stack: (core thickness mm, Dk, loss tangent, copper um)."""
    p = json.loads((REPO / "data" / "fab_profiles.json").read_text())["profiles"]["oshpark_2layer"]
    d = p["dielectrics"][0]
    return d["thickness_mm"], d["epsilon_r"], d["loss_tangent"], p["copper_outer_um"]


def edge_extension(width, h, er):
    """(effective permittivity, extension in mm) of a patch edge `width` mm long: Hammerstad's closed form, good to
    about 1 % of the resonance, so it only starts the design: the solver fixes it."""
    ee = (er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 * h / width)
    r = width / h
    return ee, 0.412 * h * (ee + 0.3) * (r + 0.264) / ((ee - 0.258) * (r + 0.8))


def mode(length, width, h, er):
    """Resonance in GHz of the half-wave mode along `length` (mm)."""
    ee, ext = edge_extension(width, h, er)
    return C0 / (2 * (length + 2 * ext) * 1e-3 * math.sqrt(ee)) * 1e-9


def size(f10, f01, h, er):
    """(L, W) in mm for the two wanted modes: each depends a little on the other side, so iterate to 1 um."""
    length = width = C0 / (2 * f10 * 1e9 * math.sqrt(er)) * 1e3
    for _ in range(100):
        ee, ext = edge_extension(width, h, er)
        new_l = C0 / (2 * f10 * 1e9 * math.sqrt(ee)) * 1e3 - 2 * ext
        ee, ext = edge_extension(new_l, h, er)
        new_w = C0 / (2 * f01 * 1e9 * math.sqrt(ee)) * 1e3 - 2 * ext
        if abs(new_l - length) + abs(new_w - width) < 1e-3:
            break
        length, width = new_l, new_w
    return round(new_l, 2), round(new_w, 2)


def design(f10=2.40, f01=2.75, margin=10.0, feed=(0.30, 0.30)):
    """Every dimension of the coupon in mm. `feed` is the pin's offset from the patch center as a share of L and W:
    0 is the center (no coupling to that mode) and 0.5 the edge (the highest resistance)."""
    h, er, tand, cu = load_profile()
    length, width = size(f10, f01, h, er)
    bx, by = round(length + 2 * margin, 1), round(width + 2 * margin, 1)
    cx, cy = bx / 2, by / 2
    return {
        "L": length, "W": width, "board": (bx, by), "h": h, "er": er, "tand": tand, "cu_um": cu,
        "margin": margin, "patch": (cx - length / 2, cy - width / 2, cx + length / 2, cy + width / 2),
        "pin": (round(cx + feed[0] * length, 2), round(cy + feed[1] * width, 2)),
        "f_cavity": (mode(length, width, h, er), mode(width, length, h, er)),
        "price_usd": round(bx * by / 645.16 * PRICE_IN2, 2),
    }  # fmt: skip


def rect(x0, y0, x1, y1):
    """A rectangle as a ring of corners."""
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def circle(x, y, d, n=48):
    """A circle of diameter d as a ring of n corners. Its area is made equal to the circle's, not its corners' radius."""
    r = d / 2 / math.sqrt(n / (2 * math.pi) * math.sin(2 * math.pi / n))
    return [(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def ground(d):
    """(outer ring, hole) of the bottom ground: the board less the edge keepout, open around the pin, and without the
    bare corner at the origin on the patch board (the corner farthest from the pin)."""
    bx, by = d["board"]
    e = EDGE_INSET
    outer = rect(e, e, bx - e, by - e)
    if "patch" in d:
        outer = [(bx - e, e), (bx - e, by - e), (e, by - e), (e, BARE), (BARE, BARE), (BARE, e)]
    return outer, circle(*d["pin"], B_CLEAR)


def marks(d):
    """The scanner's marks: copper squares on the top in the three corners that are not bare. They are in the solver's
    model too (2 mm over a ground: far too small to resonate here, but copper left out is how a model goes wrong)."""
    bx, by = d["board"]
    at = [
        (bx - MARK_IN - MARK, MARK_IN),
        (bx - MARK_IN - MARK, by - MARK_IN - MARK),
        (MARK_IN, by - MARK_IN - MARK),
    ]
    return [rect(x, y, x + MARK, y + MARK) for x, y in at]


# ---- KiCad ---------------------------------------------------------------------------------------------------
def uid(*parts):
    """A stable id for an object, so a regenerated file is the same file."""
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


def pts(ring):
    """A ring as KiCad points."""
    return " ".join(f"(xy {x:.4f} {y:.4f})" for x, y in ring)


def keyhole(outer, hole):
    """One ring with a slit to the hole: a filled polygon in a board file has no holes. The slit runs from the outer
    corner nearest to the hole and has no width."""
    k = min(range(len(hole)), key=lambda i: math.dist(hole[i], outer[0]))
    around = hole[k:] + hole[: k + 1]
    return [outer[0], *around[::-1], *outer]


def zone(net, name, layer, outer, filled):
    """A copper zone with its fill, connected solidly to its net's pads (no thermal spokes: they would change the
    antenna and the ground around the pin)."""
    return (
        f'\t(zone (net {net}) (net_name "{name}") (layer "{layer}") (uuid "{uid("zone", layer)}") (hatch edge 0.5)'
        " (connect_pads yes (clearance 0.2)) (min_thickness 0.16) (fill yes (thermal_gap 0.3)"
        f' (thermal_bridge_width 0.3)) (polygon (pts {pts(outer)})) (filled_polygon (layer "{layer}")'
        f" (pts {pts(filled)})))\n"
    )


def text(s, x, y, size_mm=1.0, layer="F.SilkS"):
    """Silkscreen text; on the bottom it is mirrored so it reads right from that side."""
    just = " (justify mirror)" if layer.startswith("B.") else ""
    return (
        f'\t(gr_text "{s}" (at {x:.3f} {y:.3f}) (layer "{layer}") (uuid "{uid("text", s, layer)}")'
        f" (effects (font (size {size_mm} {size_mm}) (thickness 0.15)){just}))\n"
    )


def leg_pads():
    """The four surface pads of the trimmed legs, net GND, as lines of the jack's footprint."""
    return [
        f'\t\t(pad "2" smd rect (at {sx * LEG_PITCH} {sy * LEG_PITCH}) (size {LEG_PAD} {LEG_PAD})'
        f' (layers "B.Cu" "B.Mask") (net 1 "GND") (uuid "{uid("leg", sx, sy)}"))\n'
        for sx in (-1, 1)
        for sy in (-1, 1)
    ]


def mask(ring, layer, tag=""):
    """A solder-mask opening. `tag` tells several on one layer apart (their ids must differ)."""
    return f'\t(gr_poly (pts {pts(ring)}) (stroke (width 0) (type solid)) (fill yes) (layer "{layer}") (uuid "{uid("mask", layer, tag)}"))\n'


def head_text(d):
    """The part of a board file every board here shares: layers, stackup and nets."""
    cu = d["cu_um"] / 1e3
    layers = "".join(
        f'\t\t({n} "{name}" {kind})\n'
        for n, name, kind in (
            (0, "F.Cu", "signal"), (2, "B.Cu", "signal"), (5, "F.SilkS", "user"), (7, "B.SilkS", "user"),
            (13, "F.Paste", "user"), (1, "F.Mask", "user"), (3, "B.Mask", "user"), (25, "Edge.Cuts", "user"), (35, "F.Fab", "user"),
            (33, "B.Fab", "user"),
        )
    )  # fmt: skip
    return (
        '(kicad_pcb\n\t(version 20260206)\n\t(generator "kicad-em-fdtd")\n\t(generator_version "0")\n'
        f'\t(general (thickness {d["h"] + 2 * cu:.4f}) (legacy_teardrops no))\n\t(paper "A4")\n\t(layers\n{layers}\t)\n'
        f'\t(setup (stackup (layer "F.Cu" (type "copper") (thickness {cu})) (layer "dielectric 1" (type "core")'
        f' (thickness {d["h"]}) (material "FR4") (epsilon_r {d["er"]}) (loss_tangent {d["tand"]}))'
        f' (layer "B.Cu" (type "copper") (thickness {cu})) (copper_finish "ENIG") (dielectric_constraints no))'
        " (pad_to_mask_clearance 0))\n"
        '\t(net 0 "")\n\t(net 1 "GND")\n\t(net 2 "RF")\n'
    )


def jack_text(pin):
    """The back-mounted jack: one plated hole for the pin and four surface pads for the trimmed legs. The same on every
    board, because the calibration is only worth something if its jack is the antenna's."""
    return (
        f'\t(footprint "SMA_back_one_hole" (layer "B.Cu") (uuid "{uid("J1")}") (at {pin[0]} {pin[1]})\n'
        f'\t\t(property "Reference" "J1" (at 0 -6) (layer "B.Fab") (uuid "{uid("ref")}") (effects (font (size 1 1)'
        " (thickness 0.15)) (justify mirror)))\n"
        f'\t\t(property "Value" "SMA vertical, on the back, legs trimmed" (at 0 6) (layer "B.Fab")'
        f' (uuid "{uid("value")}") (effects (font (size 1 1) (thickness 0.15)) (justify mirror)))\n'
        f'\t\t(path "/{schematic.uid("J1")}") (sheetname "/") (sheetfile "patch_coupon.kicad_sch")\n'
        "\t\t(attr through_hole)\n"
        f'\t\t(pad "1" thru_hole circle (at 0 0) (size {PIN_PAD} {PIN_PAD}) (drill {PIN_HOLE})'
        f' (layers "*.Cu" "*.Mask") (net 2 "RF") (uuid "{uid("pad")}"))\n' + "".join(leg_pads()) + "\t)\n"
    )


def copper_mark(ring, k):
    """One of the scanner's marks: a filled copper polygon without a net, and its mask opening."""
    body = f'(gr_poly (pts {pts(ring)}) (stroke (width 0) (type solid)) (fill yes) (layer "F.Cu") (uuid "{uid("mark", k)}"))'
    return f"\t{body}\n" + mask(ring, "F.Mask", f"mark{k}")


def board_text(d):
    """The .kicad_pcb file."""
    bx, by = d["board"]
    px, py = d["pin"]
    x0, y0, x1, y1 = d["patch"]
    outer, hole = ground(d)
    open_top = rect(
        max(x0 - MASK_OPEN, 0.1),
        max(y0 - MASK_OPEN, 0.1),
        min(x1 + MASK_OPEN, bx - 0.1),
        min(y1 + MASK_OPEN, by - 0.1),
    )
    return "".join(
        [
            head_text(d),
            jack_text((px, py)),
            zone(2, "RF", "F.Cu", rect(x0, y0, x1, y1), rect(x0, y0, x1, y1)),
            zone(1, "GND", "B.Cu", outer, keyhole(outer, hole)),
            mask(open_top, "F.Mask"),
            mask(rect(0.1, 0.1, BARE - 0.2, BARE - 0.2), "F.Mask", "bare"),
            mask(rect(0.1, 0.1, BARE - 0.2, BARE - 0.2), "B.Mask", "bare"),
            *(copper_mark(ring, k) for k, ring in enumerate(marks(d))),
            f'\t(gr_rect (start 0 0) (end {bx} {by}) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts")'
            f' (uuid "{uid("edge")}"))\n',
            text(f"patch {d['L']:.2f} x {d['W']:.2f} mm", bx / 2, by - 3.0, 1.0, "B.SilkS"),
            text("SMA here: trim legs, solder to GND", bx / 2, 3.0, 0.9, "B.SilkS"),
            ")\n",
        ]
    )


def project_text():
    """The .kicad_pro file: OSH Park's 2-layer limits, so a DRC run checks against them."""
    rules = {
        "min_clearance": 0.1524, "min_track_width": 0.1524, "min_through_hole_diameter": 0.254,
        "min_via_annular_width": 0.127, "min_copper_edge_clearance": 0.381,
    }  # fmt: skip
    return (
        json.dumps(
            {
                "meta": {"filename": "patch_coupon.kicad_pro", "version": 3},
                "board": {"design_settings": {"rules": rules}},
                # only the two checks that ask for a library on disk are off: the symbols are inside the schematic
                # and the footprint inside the board, on purpose, so the files stand alone
                "erc": {
                    "rule_severities": {"lib_symbol_issues": "ignore", "footprint_link_issues": "ignore"}
                },
            },
            indent=2,
        )
        + "\n"
    )


# ---- calibration board ---------------------------------------------------------------------------------------
def cal_design():
    """The calibration board's dimensions in mm: the pin in the middle and a resistor on each of its four sides."""
    h, er, tand, cu = load_profile()
    c = CAL_SIDE / 2
    parts = []
    for k, (ux, uy) in enumerate(((-1, 0), (1, 0), (0, -1), (0, 1))):
        near, far = R_IN, R_IN + R_AT
        size_xy = R_PAD if ux else R_PAD[::-1]  # the pad lies along the part
        parts.append(
            {
                "ref": f"R{k + 1}",
                "in": (c + ux * near, c + uy * near),
                "out": (c + ux * far, c + uy * far),
                "pad": size_xy,
            }
        )
    around = [(c + sx * 4.6, c + dy) for sx in (-1, 1) for dy in (-1.5, 0.0, 1.5)]
    around += [(c + dx, c + sy * 4.6) for sy in (-1, 1) for dx in (-1.5, 0.0, 1.5)]
    return {
        "board": (CAL_SIDE, CAL_SIDE), "pin": (c, c), "parts": parts, "vias": around, "h": h, "er": er, "tand": tand,
        "cu_um": cu, "price_usd": round(CAL_SIDE**2 / 645.16 * PRICE_IN2, 2),
    }  # fmt: skip


def cal_ground(d):
    """(outer ring, hole) of the calibration board's top ground: around the pin, under the resistors' outer pads."""
    bx, by = d["board"]
    return rect(EDGE_INSET, EDGE_INSET, bx - EDGE_INSET, by - EDGE_INSET), circle(*d["pin"], 2 * CAL_GND_IN)


def cal_text(d):
    """The calibration board's .kicad_pcb: the patch board's jack, a ground on both sides and two resistors."""
    bx, by = d["board"]
    outer, hole = ground(d)
    _, top_hole = cal_ground(d)
    out = [head_text(d), jack_text(d["pin"])]
    for part in d["parts"]:
        out.append(
            f'\t(footprint "R_0603_coupon" (layer "F.Cu") (uuid "{uid("fp", part["ref"])}") (at 0 0)\n'
            f'\t\t(property "Reference" "{part["ref"]}" (at {part["out"][0]} {part["out"][1] - 1.4}) (layer "F.Fab")'
            f' (uuid "{uid("ref", part["ref"])}") (effects (font (size 0.7 0.7) (thickness 0.1))))\n\t\t(attr smd)\n'
        )
        for num, at, net, name in (("1", part["in"], 2, "RF"), ("2", part["out"], 1, "GND")):
            out.append(
                f'\t\t(pad "{num}" smd rect (at {at[0]:.4f} {at[1]:.4f}) (size {part["pad"][0]} {part["pad"][1]})'
                f' (layers "F.Cu" "F.Mask" "F.Paste") (net {net} "{name}") (uuid "{uid("rpad", part["ref"], num)}"))\n'
            )
        out.append("\t)\n")
    out.append(zone(1, "GND", "F.Cu", keyhole(outer, top_hole), keyhole(outer, top_hole)))
    out.append(zone(1, "GND", "B.Cu", keyhole(outer, hole), keyhole(outer, hole)))
    for k, (x, y) in enumerate(d["vias"]):
        out.append(
            f'\t(via (at {x:.4f} {y:.4f}) (size {CAL_VIA}) (drill {CAL_DRILL}) (layers "F.Cu" "B.Cu") (net 1)'
            f' (uuid "{uid("via", k)}"))\n'
        )
    out.append(
        f'\t(gr_rect (start 0 0) (end {bx} {by}) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts")'
        f' (uuid "{uid("edge", "cal")}"))\n'
    )
    out.append(text("O S L", bx / 2, by - 1.6, 0.9) + ")\n")
    return "".join(out)


def cal_snapshot(d):
    """The calibration board for the solver, port across the bottom opening as in snapshot(d, "pin"). What the parts
    are is the run's choice: --part R1=open|short|r200 and the same for R2, R3 and R4."""

    def m(ring):
        """Millimeters to the snapshot's meters."""
        return [[x * 1e-3, y * 1e-3] for x, y in ring]

    s = snapshot({**d, "L": 0, "W": 0}, "pin")  # the board, the stack, the jack and its port
    px, py = d["pin"]
    outer, hole = cal_ground(d)
    s["copper"].append({"layer": "F.Cu", "owner": "", "net": "GND", "polygon": m(outer), "holes": [m(hole)]})
    s["copper"].append({"layer": "F.Cu", "owner": "", "net": "RF", "polygon": m(circle(px, py, PIN_PAD))})
    for x, y in d["vias"]:
        s["vias"].append(
            {
                "x": x * 1e-3,
                "y": y * 1e-3,
                "diameter": CAL_VIA * 1e-3,
                "drill": CAL_DRILL * 1e-3,
                "net": "GND",
                "owner": "",
            }
        )
    for part in d["parts"]:
        pads = []
        for num, key, net in (("1", "in", "RF"), ("2", "out", "GND")):
            x, y = part[key]
            dx, dy = part["pad"][0] / 2, part["pad"][1] / 2
            box = rect(x - dx, y - dy, x + dx, y + dy)
            s["copper"].append({"layer": "F.Cu", "owner": part["ref"], "net": net, "polygon": m(box)})
            pads.append({"number": num, "net": net, "x": x * 1e-3, "y": y * 1e-3})
        mid = [(part["in"][k] + part["out"][k]) / 2 * 1e-3 for k in (0, 1)]
        s["components"].append(
            {"ref": part["ref"], "value": "", "layer": "F.Cu", "x": mid[0], "y": mid[1], "pads": pads}
        )
    s["board"]["name"], s["notes"] = "patch coupon calibration", ["calibration board of the patch coupon"]
    return s


# ---- solver --------------------------------------------------------------------------------------------------
def snapshot(d, feed="thin"):
    """The same geometry for the solver. feed 'thin': a port from the patch straight down to the ground at the pin, no
    opening in the ground (the plain patch of docs/trust.md). 'pin', whose port is one edge wide (a 1 mm wide port
    across the round gap read a false loss of 10 ohm: its parallel strips see different voltages): the real ground opening, the pin as a via-like
    barrel of the pad's hole, and the port across the opening at the bottom, where the jack's coax begins."""

    def m(ring):
        return [[x * 1e-3, y * 1e-3] for x, y in ring]

    outer, hole = ground(d)
    px, py = d["pin"]
    copper = []
    if "patch" in d:
        copper.append({"layer": "F.Cu", "owner": "", "net": "RF", "polygon": m(rect(*d["patch"]))})
    copper += [
        {"layer": "F.Cu", "owner": "", "net": "", "polygon": m(r)} for r in (marks(d) if d["L"] else [])
    ]
    back = {"layer": "B.Cu", "owner": "", "net": "GND", "polygon": m(outer)}
    vias, ports = [], []
    if feed == "pin":
        back["holes"] = [m(hole)]
        copper.append({"layer": "B.Cu", "owner": "", "net": "RF", "polygon": m(circle(px, py, PIN_PAD))})
        vias.append(
            {
                "x": px * 1e-3,
                "y": py * 1e-3,
                "diameter": PIN_PAD * 1e-3,
                "drill": PIN_HOLE * 1e-3,
                "net": "RF",
                "owner": "",
            }
        )
        a, b = (px + PIN_PAD / 2) * 1e-3, (px + B_CLEAR / 2) * 1e-3
        ports.append(
            {
                "name": "SMA",
                "layer": "B.Cu",
                "a": [a, py * 1e-3],
                "b": [b, py * 1e-3],
                "width": 0.0,  # one edge: parallel strips across a round gap see different voltages
                "impedance": 50,
            }
        )
    else:
        ports.append(
            {
                "name": "SMA",
                "layer": "F.Cu",
                "layer_b": "B.Cu",
                "a": [px * 1e-3, py * 1e-3],
                "width": 0.0,
                "impedance": 50,
            }
        )
    cu = d["cu_um"] * 1e-6
    core = {
        "name": "core",
        "kind": "dielectric",
        "thickness": d["h"] * 1e-3,
        "epsilon_r": d["er"],
        "loss_tangent": d["tand"],
    }
    return {
        "format": "kicad-em-fdtd.snapshot", "version": 1, "board": {"name": "patch coupon " + feed, "kicad_version": "10"},
        "outline": m(rect(0, 0, *d["board"])),
        "stackup": [{"name": "F.Cu", "kind": "copper", "thickness": cu}, core, {"name": "B.Cu", "kind": "copper", "thickness": cu}],
        "copper": [*copper, back], "vias": vias, "components": [], "ports": ports,
        "notes": ["patch coupon %.2f x %.2f mm, feed %s" % (d["L"], d["W"], feed)],
    }  # fmt: skip


def main():
    """Writes the files and prints the design."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--f10", type=float, default=2.40, help="GHz, the mode along L")
    ap.add_argument("--f01", type=float, default=2.75, help="GHz, the mode along W")
    ap.add_argument("--margin", type=float, default=10.0, help="mm of ground beyond the patch")
    ap.add_argument("--feed", type=float, nargs=2, default=(0.30, 0.30), metavar=("FX", "FY"))
    ap.add_argument("--out", default=str(REPO / "out" / "patch-coupon"))
    a = ap.parse_args()
    d = design(a.f10, a.f01, a.margin, tuple(a.feed))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "patch_coupon.kicad_pcb").write_text(board_text(d))
    (out / "patch_coupon.kicad_pro").write_text(project_text())
    (out / "patch_coupon.kicad_sch").write_text(schematic.schematic_text())
    for feed in ("thin", "pin"):
        (out / f"snapshot_{feed}.json").write_text(json.dumps(snapshot(d, feed)))
    (out / "design.json").write_text(json.dumps(d, indent=1) + "\n")
    c = cal_design()
    (out / "cal_board.kicad_pcb").write_text(cal_text(c))
    (out / "cal_board.kicad_pro").write_text(project_text())
    (out / "snapshot_cal.json").write_text(json.dumps(cal_snapshot(c)))
    (out / "cal_design.json").write_text(json.dumps(c, indent=1) + "\n")
    print(
        f"calibration board {c['board'][0]} mm square, about ${c['price_usd']} for three (open, short, load)"
    )
    print(
        f"patch {d['L']} x {d['W']} mm, board {d['board'][0]} x {d['board'][1]} mm, pin at {d['pin']}, cavity model "
        f"{d['f_cavity'][0]:.3f} and {d['f_cavity'][1]:.3f} GHz, about ${d['price_usd']} for three boards"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
