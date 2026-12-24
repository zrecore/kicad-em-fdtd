# Eagle boards into KiCad

`scripts/eagle/eagle_to_kicad.py` turns an Eagle board (`.brd`, the XML format of Eagle 6 and later) into a KiCad
board that KiCad opens, with routed slots as real cuts. Boards only: KiCad's command line has no schematic import
(the KiCad window's importer, File > Import, also takes the schematic and asks how to map layers; that path was not
tried here).

```
uv pip install --python .venv shapely        # once: the polygon library (BSD-3-Clause), script-only
.venv/bin/python scripts/eagle/eagle_to_kicad.py IN.brd OUT.kicad_pcb [--report FILE] [--no-load-check]
.venv/bin/python scripts/eagle/selftest.py   # synthetic boards; the end-to-end part needs kicad-cli
```

The input is only read, and an existing output is refused. Exit codes: 0 done; 1 KiCad cannot load the result; 2
refused (the reason on stderr, nothing written); 3 written but **NOT FAB-READY**. The report's last line gives the
verdict: NOT FAB-READY when the outline gained points where three or more lines meet ("crossings"), has open ends, or
KiCad's DRC reports any malformed outline on the result, including ones already in KiCad's own import of the board
(compared on that import with its UNDEFINED items deleted), for example `NOT FAB-READY: review Edge.Cuts (56 new
crossings, 0 open ends, 112 malformed-outline report(s) from KiCad's DRC (0 in KiCad's own import))`. A board with
exit 3 needs a person to decide in KiCad which Edge.Cuts lines it keeps before it is ordered; the tool never decides.
Every report starts with the settings it ran with (`CUT_GROW`, `SAGITTA`, `TOL`).

## Why it is needed

`kicad-cli pcb import --format eagle` (KiCad 10.0.7) converts parts, pads, tracks, vias, zones and nets, but every
Eagle layer it has no counterpart for lands on a layer named UNDEFINED, and KiCad then refuses to open the file ("One
or more items were found on undefined layers"). Measured with a synthetic board carrying one line on each of 133
Eagle layers, on the board and inside a part: layers 1-16, 19-22, 25-36, 39, 40 and 48-52 are mapped; everything
else (17 Pads, 18 Vias, 23 tOrigins, 24 bOrigins, 37 and up, among them 41-43 Restrict, 44 Drills, 45 Holes, 46
Milling, 47 Measures and every user layer) is UNDEFINED. Part outlines drawn on tOrigins are common, so nearly every
real board hits it.

Milling is the other gap. Eagle draws a routed slot as the router's center line with the bit's width, open or closed;
KiCad's Edge.Cuts is a set of zero-width outline lines, and KiCad builds the board shape from closed loops of them. A
center line is neither.

## What it does

1. Runs KiCad's importer into a temporary file.
2. Checks the frame: the Eagle Dimension lines must reappear on Edge.Cuts at (x, -y) (90 percent of them), or it
   refuses; every match below relies on it.
3. Finds the Eagle source of every UNDEFINED item by geometry: board items against Eagle's board primitives, part
   items in the part's own frame against its package (the four axis flips are tried and the best one used; the part
   is found by position and package, since KiCad appends a "0" to a reference with no number). Each source is used
   once, so two identical rectangles on tRestrict and bRestrict go one to each layer. An Eagle rectangle or polygon
   may come back as one shape or as one line per edge; both are matched.
4. Milling becomes cuts: each path is swept by a disk of the bit's diameter (round ends and corners), plus 0.025 mm
   on each side (`CUT_GROW`), and all paths are united. Outline lines the cut does not reach stay exactly as KiCad
   drew them (arcs and circles included); the others keep only their parts outside the cut; the cut's own edge is
   added where it lies inside the outline, so a slot that runs off the panel edge leaves a notch, not a line in the
   air. All of it is split in one overlay on KiCad's 1 nm grid, so trimmed lines and the cut's edge share their end
   points exactly. Closed loops come out as polygons, open runs as line chains. A milling line of zero width is a
   contour cut and joins the outline as drawn.
5. Every other UNDEFINED item moves to a user layer named after its Eagle layer ("Eagle 41 tRestrict"); a zone there
   becomes an unfilled polygon (a zone cannot sit on a user layer), and a part field KiCad gave no layer goes to the
   part's fabrication layer. One it cannot match goes to "Eagle unmapped". Nothing is dropped silently, and the tool
   refuses rather than write a file that still has an UNDEFINED item.
6. Checks that everything else is untouched: with the layers table and every item on Edge.Cuts, UNDEFINED or the new
   user layers set aside (in footprints too), the rest of the board (parts, pads, tracks, vias, zones, nets, other
   drawings) must equal KiCad's own import item for item, or it refuses and writes nothing.
7. Writes the board, checks that KiCad loads it (an Edge.Cuts SVG export), and reports what it did, including the
   settings, the points where three or more outline lines meet and the open ends, before and after, and as its last
   line whether the outline is fab-ready.

**Why no area rule.** The tool never decides which side of a line is board. An Eagle panel draws each board's own
outline inside the panel's, so reading nested loops as holes (even-odd) turned real boards into holes and lost their
edges where a router channel overlapped them, on a real panel. Working on the lines keeps every outline line the board
had, so nothing is decided silently; where the result cannot form closed loops, the tool says so (exit 3).

**Why `CUT_GROW`.** Panelizers draw router paths that exactly graze an outline: a round end one radius from the panel
edge, an arc one radius around a round board. Touching at a point or along a curve is a malformed outline to KiCad;
crossing by 0.025 mm is not. It should exceed twice the arc segmentation error (`SAGITTA`, 0.01 mm). Measured with
KiCad's DRC on three real panels with grazing paths (malformed-outline reports): 8, 8 and 199 (capped) at 0; 8, 8
and 0 at 0.005 mm (a segmented round end at a straight edge still touched it); none at 0.025 mm. It is a quarter of a
typical routing tolerance (+-0.1 mm).

## How it was tested

- `scripts/eagle/selftest.py` (in `scripts/check.sh` and CI; skipped without shapely): a made-up 50 x 30 mm board
  with a straight slot, an L, a slot starting on the edge (a notch), a closed router loop (a channel around an island)
  and a part's own slot; the converted board area matches the closed forms (rectangles, half disks, corners) within
  0.2 mm2 (the arc segments). Also: no UNDEFINED left, user layers named and declared, lines the cut misses kept as
  drawn, a board outline nested in a panel outline keeps its edges, refusals (a frame that is not (x, -y), an existing
  output, a schematic). Where kicad-cli is installed it also shows that KiCad refuses its own raw import of the board
  and loads the converted one, with the same area.
- 14 real Eagle panels (private, read-only): every converted board loads in KiCad, and on every one the rest of
  the board is identical to KiCad's import (497 to 40 810 items compared). Malformed-outline reports from KiCad's
  DRC, KiCad's import with its UNDEFINED items deleted -> converted: 0 -> 0 on 8 panels (exit 0, fab-ready); 6 -> 6,
  6 -> 6, 10 -> 10 and 1 -> 1 on 4 panels whose own outlines are already malformed in KiCad's import (exit 3); 0 ->
  112 and 0 -> 80 on the 2 panels where the board's own outlines and its router paths cross (56 and 40 new crossings,
  a router path running between two board outlines drawn closed; exit 3). KiCad cannot form closed loops at such a
  crossing, and which lines the board keeps is the user's decision.
- Against Eagle's own DXF export of two of the panels (Eagle writes each milling wire as the outline of its swept
  area), on the swept area before `CUT_GROW`: the milling areas agree within 0.007 mm2 and 0.1 um on one, and within 0.07 mm2 and 9 um on the one with
  curved router paths, which also confirms the direction of Eagle's arcs.

## Not covered

- Schematics (the window's importer only).
- Milling drawn as anything but lines and arcs (Eagle circles or polygons on Milling stay drawings on a user layer).
- A board using more than 45 Eagle layers that KiCad has no counterpart for (one per KiCad user layer): refused.
- A part's own Edge.Cuts drawing is not cut by board milling (the report counts such parts).
- The panel detection of the plugin (`docs/PLAN.md`, "Excluding breakaway tabs") does not yet handle multi-up panels,
  so a converted panel's frame is not removed automatically.
