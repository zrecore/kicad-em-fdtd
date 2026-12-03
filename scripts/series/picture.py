#!/usr/bin/env python3
"""A picture of what a series is about, before it runs (docs/lessons.md 20: copper called "the meander" for two days
was the chip's balun line; the rule is to plot the copper and the port first). SVG, no third-party module.

  picture.py SNAPSHOT.json REPORT OUT.svg [--box X0 Y0 X1 Y1] [--lines] [--label shape=NAME ...]

REPORT is a mesh report (run folder, mesh.json or dry-run JSON; scripts/mesh_compare.py reads it). Drawn: the
board outline, copper per layer (F.Cu over B.Cu, inner layers faint), vias, each port, every refinement region with
what asked for it, and every bridge contact (red crosses, the first three ringed as the notes show them). `--box`
zooms (mm, board coordinates); `--lines` draws the grid lines inside it.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mesh_compare  # noqa: E402

COLORS = {"F.Cu": "#c8553d", "B.Cu": "#3d6fc8", "In1.Cu": "#9a9a9a", "In2.Cu": "#b0b0b0"}
REGION = {"port": "#2a9d4b", "copper_edge": "#e0a100", "user": "#8a2be2", "extra": "#555555"}


def polygon(points, scale, color, opacity, stroke="none"):
    """One SVG polygon from points in mm."""
    pts = " ".join("%.3f,%.3f" % scale(x, y) for x, y in points)
    return '<polygon points="%s" fill="%s" fill-opacity="%.2f" stroke="%s" stroke-width="0.5"/>' % (
        pts, color, opacity, stroke)


def draw(snapshot, report, box=None, lines=False, width=1400):
    """The SVG text. Snapshot coordinates are metres; everything drawn is converted to mm first."""
    outline = [(x * 1e3, y * 1e3) for x, y in snapshot["outline"]]
    x0, y0, x1, y1 = box or (min(p[0] for p in outline), min(p[1] for p in outline),
                             max(p[0] for p in outline), max(p[1] for p in outline))
    k = width / (x1 - x0)
    height = (y1 - y0) * k

    def scale(x, y):
        """mm to SVG pixels; y down as on the board drawing (KiCad's y grows downward too)."""
        return (x - x0) * k, (y - y0) * k

    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (
        width, height + 40, width, height + 40), '<rect width="100%" height="100%" fill="white"/>',
        polygon(outline, scale, "#f3efe0", 1.0, "#777")]
    order = sorted({c["layer"] for c in snapshot["copper"]}, key=lambda n: {"B.Cu": 0, "F.Cu": 9}.get(n, 1))
    for layer in order:
        for i, c in enumerate(snapshot["copper"]):
            if c["layer"] == layer:
                op = 0.55 if layer in ("F.Cu", "B.Cu") else 0.15
                out.append(polygon([(x * 1e3, y * 1e3) for x, y in c["polygon"]], scale, COLORS.get(layer, "#999"), op))
                for h in c.get("holes", []):
                    out.append(polygon([(x * 1e3, y * 1e3) for x, y in h], scale, "white", 0.8))
    for v in snapshot["vias"]:
        cx, cy = scale(v["x"] * 1e3, v["y"] * 1e3)
        out.append('<circle cx="%.2f" cy="%.2f" r="%.2f" fill="#333"/>' % (cx, cy, max(1.0, v["diameter"] * 500 * k)))
    if lines and box:
        for x in report["lines_mm"]["x"]:
            if x0 <= x <= x1:
                out.append('<line x1="%.2f" y1="0" x2="%.2f" y2="%.2f" stroke="#000" stroke-opacity="0.15"/>' % (
                    scale(x, 0)[0], scale(x, 0)[0], height))
        for y in report["lines_mm"]["y"]:
            if y0 <= y <= y1:
                out.append('<line x1="0" y1="%.2f" x2="%d" y2="%.2f" stroke="#000" stroke-opacity="0.15"/>' % (
                    scale(0, y)[1], width, scale(0, y)[1]))
    for r in report["regions"]:
        a, b, c, d = r["box_mm"]
        (px, py), (qx, qy) = scale(a, b), scale(c, d)
        col = REGION.get(r["origin"], "#000")
        out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="none" stroke="%s" stroke-width="2" '
                   'stroke-dasharray="6 3"/>' % (px, py, qx - px, qy - py, col))
        out.append('<text x="%.2f" y="%.2f" font-size="12" fill="%s">%s %.2f mm</text>' % (
            px + 2, py + 13, col, r["origin"], r["cell_mm"]))
    for n, w in enumerate(report["bridges"]):
        cx, cy = scale(*w["at_mm"])
        out.append('<path d="M%.1f %.1fl8 8m0 -8l-8 8" stroke="#d00" stroke-width="2"/>' % (cx - 4, cy - 4))
        if n < 3:
            out.append('<circle cx="%.1f" cy="%.1f" r="9" fill="none" stroke="#d00"/>' % (cx, cy))
    for p in report["ports"]:
        cx, cy = scale(p["at_mm"][0], p["at_mm"][1])
        out.append('<circle cx="%.1f" cy="%.1f" r="7" fill="#0b0" stroke="black"/><text x="%.1f" y="%.1f" '
                   'font-size="14">%s</text>' % (cx, cy, cx + 9, cy - 9, p["name"]))
    legend = ("F.Cu red, B.Cu blue, inner layers grey; dashed boxes: refinement (green port, amber copper ends, "
              "violet user); red crosses: the %d bridges (ringed: the three the notes show); grid %s" % (
                  len(report["bridges"]), "x".join(str(n) for n in mesh_compare.grid(report))))
    out.append('<text x="6" y="%.1f" font-size="13">%s</text></svg>' % (height + 25, legend))
    return "\n".join(out)


def main(argv):
    """Command line."""
    if len(argv) < 3:
        print(__doc__)
        return 2
    with open(argv[0]) as f:
        snap = json.load(f)
    rep = mesh_compare.load(argv[1])
    box = tuple(float(v) for v in argv[argv.index("--box") + 1:argv.index("--box") + 5]) if "--box" in argv else None
    with open(argv[2], "w") as f:
        f.write(draw(snap, rep, box, "--lines" in argv))
    print("wrote", argv[2])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
