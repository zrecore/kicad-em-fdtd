#!/usr/bin/env python3
"""The patch coupon's schematic, so KiCad can check the circuit and not only the geometry (ERC, and the comparison of
board and schematic). Two nets: RF from the jack's pin to the patch, GND from its legs to the bottom copper.

The symbols are written into the file (no library needed). The patch is a symbol without a footprint: on the board it
is a copper zone of net RF. generate.py calls schematic_text() and gives the footprints the ids used here.
"""

import uuid

NS = uuid.UUID("6b0a6f7e-55f1-4a54-9a0e-0f6d1a3c7b21")
SHEET = str(uuid.uuid5(NS, "sch/sheet"))
PROJECT = "patch_coupon"


def uid(*parts):
    """A stable id of a schematic object."""
    return str(uuid.uuid5(NS, "/".join(map(str, ("sch", *parts)))))


def pin(kind, number, name, x, y, angle):
    """One pin of a symbol definition, 2.54 mm long, its free end at (x, y)."""
    font = "(effects (font (size 1.27 1.27)))"
    return f'(pin {kind} line (at {x} {y} {angle}) (length 2.54) (name "{name}" {font}) (number "{number}" {font}))'


def lib_symbol(name, ref, body, pins, flags="(exclude_from_sim no) (in_bom yes) (on_board yes)", power=""):
    """A symbol definition: a drawing and its pins."""
    font = "(effects (font (size 1.27 1.27)))"
    return (
        f'(symbol "coupon:{name}" {power}{flags} (property "Reference" "{ref}" (at 0 5 0) {font})'
        f' (property "Value" "{name}" (at 0 -7 0) {font}) (property "Footprint" "" (at 0 0 0) {font})'
        f' (property "Datasheet" "" (at 0 0 0) {font}) (property "Description" "" (at 0 0 0) {font})'
        f' (symbol "{name}_0_1" {body}) (symbol "{name}_1_1" {" ".join(pins)}))'
    )


def box(x0, y0, x1, y1):
    """The rectangle of a symbol."""
    return f"(rectangle (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0.254) (type default)) (fill (type none)))"


def instance(name, ref, value, footprint, x, y, pins, board="yes"):
    """A symbol placed on the sheet."""
    font = "(effects (font (size 1.27 1.27)))"
    pin_ids = " ".join(f'(pin "{n}" (uuid "{uid(ref, "pin", n)}"))' for n in pins)
    return (
        f'\t(symbol (lib_id "coupon:{name}") (at {x} {y} 0) (unit 1) (exclude_from_sim no) (in_bom yes) (on_board {board})'
        f' (dnp no) (uuid "{uid(ref)}") (property "Reference" "{ref}" (at {x} {y - 8} 0) {font})'
        f' (property "Value" "{value}" (at {x} {y + 8} 0) {font}) (property "Footprint" "{footprint}" (at {x} {y} 0)'
        f' (effects (font (size 1.27 1.27)) (hide yes))) (property "Datasheet" "" (at {x} {y} 0) {font})'
        f' (property "Description" "" (at {x} {y} 0) {font}) {pin_ids} (instances (project "{PROJECT}"'
        f' (path "/{SHEET}" (reference "{ref}") (unit 1)))))\n'
    )


def wire(a, b):
    """A wire between two points."""
    return (
        f"\t(wire (pts (xy {a[0]} {a[1]}) (xy {b[0]} {b[1]})) (stroke (width 0) (type default))"
        f' (uuid "{uid("wire", a, b)}"))\n'
    )


def label(text, x, y):
    """A global label: a local one would name the net "/RF", and the board's net is "RF"."""
    return (
        f'\t(global_label "{text}" (shape passive) (at {x} {y} 0) (effects (font (size 1.27 1.27)) (justify left))'
        f' (uuid "{uid("label", text, x, y)}"))\n'
    )


def schematic_text():
    """The .kicad_sch file: J1 (pin 1 to RF, pin 2 to GND), AE1 (the patch) on RF, GND with its power flag."""
    jack = lib_symbol(
        "SMA",
        "J",
        box(-2.54, 3.81, 2.54, -3.81),
        [pin("passive", 1, "IN", 5.08, 2.54, 180), pin("passive", 2, "GND", 5.08, -2.54, 180)],
    )
    patch = lib_symbol("PATCH", "AE", box(-2.54, 2.54, 2.54, -2.54), [pin("passive", 1, "A", -5.08, 0, 0)])
    gnd = lib_symbol(
        "GND",
        "#PWR",
        box(-1, 0, 1, -1),
        [
            '(pin power_in line (at 0 0 270) (length 0) (name "GND" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))'
        ],
        power="(power global) ",
    )
    flag = lib_symbol(
        "PWR_FLAG",
        "#FLG",
        box(-1, 1, 1, 0),
        [
            '(pin power_out line (at 0 0 90) (length 0) (name "" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))'
        ],
        power="(power global) ",
    )
    x, y = 101.6, 101.6  # the jack; everything is on KiCad's 1.27 mm grid
    rf, gd = (x + 5.08, y - 2.54), (x + 5.08, y + 2.54)
    return "".join(
        [
            f'(kicad_sch (version 20260101) (generator "kicad-em-fdtd") (generator_version "0") (uuid "{SHEET}") (paper "A4")\n',
            f"\t(lib_symbols {jack} {patch} {gnd} {flag})\n",
            instance(
                "SMA", "J1", "SMA vertical, on the back, legs trimmed", "SMA_back_one_hole", x, y, (1, 2)
            ),
            instance("PATCH", "AE1", "copper zone of net RF", "", x + 30.48, rf[1], (1,), board="no"),
            wire(rf, (x + 25.4, rf[1])),
            label("RF", x + 25.4, rf[1]),
            wire(gd, (x + 15.24, gd[1])),  # two wires: a pin joins a wire at its end, not in its middle
            wire((x + 15.24, gd[1]), (x + 20.32, gd[1])),
            instance("GND", "#PWR01", "GND", "", x + 20.32, gd[1], (1,), board="yes"),
            instance("PWR_FLAG", "#FLG01", "PWR_FLAG", "", x + 15.24, gd[1], (1,), board="yes"),
            '\t(sheet_instances (path "/" (page "1")))\n)\n',
        ]
    )
