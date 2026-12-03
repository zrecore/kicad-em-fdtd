#!/usr/bin/env python3
"""Reads the solver's mesh report (src/app/mesh_report.hpp) and shows one mesh or compares two, so a series is
checked where its question is before any GPU time (docs/lessons.md 18, 30, 31).

A report is any of: a run folder (its mesh.json), a mesh.json, or the output of `emfdtd ... --dry-run --json`
(its "mesh" member).

  mesh_compare.py show A [--box X0 Y0 X1 Y1 ...] [--bridges N]
  mesh_compare.py diff A B [--box X0 Y0 X1 Y1 ...]
  mesh_compare.py --selftest

`--box` (mm, board coordinates; repeatable) counts the cells whose centre lies in the box on each axis, with
the largest and smallest cell there. `diff` names the bridges only one mesh has (by the two pieces' labels), the
refinement regions whose cells differ and the change of the cell at each port. Exit status: 0, or 1 for `diff`
when the two meshes differ in anything it compares (so a script can require "same").
"""

import json
import os
import sys


def load(path):
    """The mesh report at `path` (run folder, mesh.json or dry-run JSON) as a dict; raises SystemExit if none."""
    if os.path.isdir(path):
        path = os.path.join(path, "mesh.json")
    with open(path) as f:
        d = json.load(f)
    if "lines_mm" in d:
        return d
    if "mesh" in d:
        return d["mesh"]
    raise SystemExit("%s: no mesh report in it (a solver older than the mesh report?)" % path)


def cells_in(lines, lo, hi):
    """(count, largest, smallest) mm of the cells of one axis whose centre lies in [lo, hi] mm."""
    sizes = [b - a for a, b in zip(lines, lines[1:]) if lo <= 0.5 * (a + b) <= hi]
    return len(sizes), max(sizes, default=0.0), min(sizes, default=0.0)


def box_cells(report, box):
    """{"x": (count, largest, smallest), "y": ...} over a box (x0, y0, x1, y1) mm."""
    x0, y0, x1, y1 = box
    return {"x": cells_in(report["lines_mm"]["x"], x0, x1), "y": cells_in(report["lines_mm"]["y"], y0, y1)}


def grid(report):
    """Cell counts (x, y, z)."""
    return tuple(len(report["lines_mm"][a]) - 1 for a in "xyz")


def bridge_key(b):
    """What identifies a bridge across meshes: the two pieces (their largest shapes), whatever the contact."""
    return (b["label"], b["joined_label"])


def region_key(r):
    """What identifies a refinement region across meshes: its origin and requested box and cell."""
    return (r["origin"], tuple(r["box_mm"]), r["cell_mm"])


def fmt_box(name, c):
    """One line for a box count."""
    return "%s: x %d cells (%.3f..%.3f mm), y %d cells (%.3f..%.3f mm)" % (
        name, c["x"][0], c["x"][2], c["x"][1], c["y"][0], c["y"][2], c["y"][1])


def show(report, boxes, nbridges=10):
    """Lines describing one mesh: grid, regions, ports, boxes, bridges (the first `nbridges` of them)."""
    out = ["grid %d x %d x %d cells" % grid(report)]
    for r in report["regions"]:
        out.append("region %-11s box %s cell %.3f: x %d cells (largest %.3f), y %d cells (largest %.3f)" % (
            r["origin"], r["box_mm"], r["cell_mm"], r["x"]["cells"], r["x"]["largest_mm"], r["y"]["cells"],
            r["y"]["largest_mm"]))
    for p in report["ports"]:
        out.append("port %s%s at %s mm: cell %s mm, %d edges" % (
            p["name"], " (lumped)" if p["lumped"] else "", p["at_mm"], p["cell_mm"], p["edges"]))
    for b in boxes:
        out.append(fmt_box("box %s" % list(b), box_cells(report, b)))
    out.append("bridges: %d" % len(report["bridges"]))
    for b in report["bridges"][:nbridges]:
        out.append("  %s -> %s at %s mm, %d nodes, %.1f mm%s" % (
            b["label"], b["joined_label"], b["at_mm"], b["nodes"], b["extent_mm"], "" if b["direct"] else
            ", through other copper"))
    return out


def diff(a, b, boxes):
    """(lines, differs): what differs between meshes a and b in grid, regions, ports, boxes and bridges."""
    out, differs = [], False
    if grid(a) != grid(b):
        out.append("grid %s -> %s" % (grid(a), grid(b))); differs = True
    ra, rb = {region_key(r): r for r in a["regions"]}, {region_key(r): r for r in b["regions"]}
    for k in sorted(set(ra) | set(rb), key=str):
        if k not in ra or k not in rb:
            out.append("region %s %s only in %s" % (k[0], list(k[1]), "A" if k in ra else "B")); differs = True
            continue
        for ax in "xy":
            u, v = ra[k][ax], rb[k][ax]
            if (u["cells"], u["largest_mm"]) != (v["cells"], v["largest_mm"]):
                out.append("region %s %s %s: %d cells (largest %.3f) -> %d (largest %.3f)" % (
                    k[0], list(k[1]), ax, u["cells"], u["largest_mm"], v["cells"], v["largest_mm"]))
                differs = True
    pa, pb = {p["name"]: p for p in a["ports"]}, {p["name"]: p for p in b["ports"]}
    for n in sorted(set(pa) | set(pb)):
        if n not in pa or n not in pb:
            out.append("port %s only in %s" % (n, "A" if n in pa else "B")); differs = True
        elif pa[n]["cell_mm"] != pb[n]["cell_mm"] or pa[n]["at_mm"] != pb[n]["at_mm"]:
            out.append("port %s: at %s cell %s -> at %s cell %s mm" % (
                n, pa[n]["at_mm"], pa[n]["cell_mm"], pb[n]["at_mm"], pb[n]["cell_mm"])); differs = True
    for box in boxes:
        u, v = box_cells(a, box), box_cells(b, box)
        if u != v:
            out += [fmt_box("box %s A" % list(box), u), fmt_box("box %s B" % list(box), v)]; differs = True
    ka, kb = {bridge_key(x) for x in a["bridges"]}, {bridge_key(x) for x in b["bridges"]}
    out.append("bridges: %d in A, %d in B, %d in both" % (len(ka), len(kb), len(ka & kb)))
    for k in sorted(ka - kb):
        out.append("  only in A: %s -> %s" % k)
    for k in sorted(kb - ka):
        out.append("  only in B: %s -> %s" % k)
    differs = differs or ka != kb
    out.append("DIFFER" if differs else "SAME")
    return out, differs


def selftest():
    """Two planted meshes with known differences, and one compared with itself."""
    def mesh(xs, bridges, port_cell):
        """A small report: given x lines, fixed y and z, one port, one region and the given bridges."""
        r = {"lines_mm": {"x": xs, "y": [0, 1, 2, 3], "z": [0, 1]},
             "ports": [{"name": "P", "lumped": False, "at_mm": [1, 1, 0], "cell_mm": port_cell, "edges": 1}],
             "bridges": [{"label": l, "joined_label": "G", "at_mm": [0, 0], "nodes": 1, "extent_mm": 3,
                          "direct": True} for l in bridges]}
        c = cells_in(xs, 0.5, 2.5)
        r["regions"] = [{"origin": "port", "box_mm": [0.5, 0.5, 2.5, 2.5], "cell_mm": 0.5,
                         "x": {"cells": c[0], "largest_mm": c[1], "smallest_mm": c[2]},
                         "y": {"cells": 2, "largest_mm": 1, "smallest_mm": 1}}]
        return r
    a = mesh([0, 1, 2, 3], ["s1", "s2"], [1, 1, 1])
    b = mesh([0, 0.5, 1, 1.5, 2, 3], ["s2", "s3"], [0.5, 1, 1])
    assert cells_in([0, 1, 2, 3], 0.5, 2.5) == (3, 1, 1)  # the centres 0.5 and 2.5 lie on the edges: counted
    assert cells_in([0, 1, 3], 1.5, 2.5) == (1, 2, 2)
    assert box_cells(b, (0, 0, 1.6, 3))["x"] == (3, 0.5, 0.5)
    lines, d = diff(a, a, [(0, 0, 3, 3)])
    assert not d and lines[-1] == "SAME", lines
    lines, d = diff(a, b, [(0, 0, 1.6, 3)])
    text = "\n".join(lines)
    for want in ("grid (3, 3, 1) -> (5, 3, 1)", "only in A: s1 -> G", "only in B: s3 -> G", "port P:", "box [0, 0, 1.6, 3] A",
                 "region port [0.5, 0.5, 2.5, 2.5] x: 3 cells (largest 1.000) -> 4 (largest 1.000)", "DIFFER"):
        assert want in text, (want, text)
    assert "s2" not in text.split("bridges:")[1].replace("in both", ""), text  # a shared bridge is not listed
    print("selftest ok")


def main(argv):
    """Command line: show, diff or --selftest."""
    if argv[:1] == ["--selftest"]:
        selftest(); return 0
    if len(argv) < 2 or argv[0] not in ("show", "diff"):
        print(__doc__); return 2
    boxes, nb, rest, i = [], 10, [], 1
    while i < len(argv):
        if argv[i] == "--box":
            boxes.append(tuple(float(v) for v in argv[i + 1:i + 5])); i += 5
        elif argv[i] == "--bridges":
            nb = int(argv[i + 1]); i += 2
        else:
            rest.append(argv[i]); i += 1
    if argv[0] == "show":
        print("\n".join(show(load(rest[0]), boxes, nb))); return 0
    lines, differs = diff(load(rest[0]), load(rest[1]), boxes)
    print("\n".join(lines))
    return 1 if differs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
