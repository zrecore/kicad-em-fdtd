# Sanity checks on the copper

Before a run the solver compares the copper of the model with the copper on the board and adds lines that begin with `CHECK` (a layout break: `WARNING: CHECK`) to the run's notes (`summary.txt`, the preview, the dry run). They never change the
model. Silence means "checked and clean"; a check that cannot run says so (`CHECK not done: ...`).

| Line | Means | What to do |
|---|---|---|
| `CHECK break` ... `is one conductor on the board but N in the model` | the grid is too coarse for a neck or a thin line, so the model has an open circuit there | refine there (`--refine`, or a finer cell) |
| `CHECK break` ... `is not in the model`, `is in the model with only N mm of it in one part` | a trace or a shape between two grid lines: it makes no edge, or only bits of itself | refine there |
| `CHECK bridge` | copper that is apart on the board is one conductor in the model: the grid closes a gap | refine there |
| `WARNING: CHECK layout break` | copper of a net the port leads to, through copper or fitted two-terminal parts, that it does not reach: a cut trace, or an open in the layout. Followed from the port's first terminal and not through the copper of the second, so the cut feed of a grounded antenna (an inverted F) is found although the ground reaches the antenna. Copper that holds a pad counts however short it is | look at the place named; if it is meant, ignore it |
| `CHECK floating` | a long piece of copper near a port that joins neither terminal, by copper or by a fitted two-terminal part | ground it, remove it, or join it; near an antenna it is a second resonator |
| `CHECK not done` | the check could not run, and why (no net names; copper ending on an IC) | judge it yourself |
| `CHECK part tolerance`, `WARNING: CHECK part tolerance` | every R, L and C the model fits by value is fitted at its nominal value, ideal; the line gives its tolerance and where it came from (a footprint field such as `Tolerance`, the value text as in `10k 1%`, or a default from `data/part_tolerances.json`, printed as `assumed` with its maker source), its resistance or its reactance at the band centre and the band across the tolerance, and the two `--part` commands that run its corners. A WARNING when the tolerance is at least `part_tolerance_warn_percent` (5 %) and the part's impedance is near the port's: a 0.5 pF capacitor sold at +-0.25 pF is off by half. A 0 ohm link says its series inductance is not modelled | run the two corners and compare; mark the real tolerance in a `Tolerance` field; for a part that matters, buy the tighter grade |
| `WARNING: CHECK antenna not in the model` | a part whose inside is not modelled (no body; not a fitted R, L or C) stands across a port: pads on both of its conductors and on no other copper, as a chip antenna sits (either pad may feed). The board file has only its pads; the maker's radiator is inside, so if it is the antenna nothing radiates | give the part a model (`--body`, a modelled snapshot), or read the run as "no antenna" |

After the run, `summary.txt` (and the run's JSON as `s11_check`, `--run-info` as `s11.check`) has a line `check: no resonance in the sweep` when |S11| stays above -1 dB at every point (almost all power returns), or when the reactance never crosses zero and |S11| is deepest at an end of the sweep. Open and shorted controls and line tests give it by design; for an antenna it means the radiator is missing from the model or far off the band. It never changes `complete` or the exit status. Both checks came from two runs of a real board with a chip antenna whose interior was not in the board file: they passed every other check (2026-12-02; the rule and its replay over 1715 stored runs in `out/validation/sanity-radiator-20261202`).

At most three lines of a kind are printed, ranked by size over distance from the port, and the last counts the rest. `check_lines_per_kind` (0: all) changes that number. Every bridge counted, not only the three shown, is in the run's `mesh.json` and the dry run's JSON (`mesh.bridges`, docs/cli-json.md; added 2026-12-02 after a bridge that ranked fourth was missed in a series, docs/lessons.md 30).

What the part tolerance does to S11 is estimated after the run (built 2026-12-05, `src/app/part_sensitivity.*`): `summary.txt` and the console get a line `check: part tolerance effect: REF` per part (largest effect first, `check_lines_per_kind` of them) with the band's worst |S11| at nominal and at the part's low and high corner, the best-match frequency at each, and the largest |dS11| in the band, then one line bounding every part at its worst at once. It is first order, by reciprocity (dZin = -sum (V_k / I_in)^2 dY_k over the part's edges, the voltages from a running DFT of the run's own fields), so it costs no extra solve and leaves S11 untouched; past |dS11| 0.2 the line says to run the corners. A `WARNING:` when a corner lifts the band's worst match from -10 dB or below to above it, or moves the best match out of the band. Not in a run that writes checkpoints (every farm run does): the phasor list is not part of a checkpoint, and the line says `check: part tolerance effect not computed` instead. Not in the window or a `--sweep` yet. The numbers are the model's, for the part as the model holds it (see the part strips below). `part_tolerance_warn_percent` (expert, Mesh group, 5; 0 warns about none) sets the warning, and `part_tolerance_impedance_ratio` (10) limits it to parts whose impedance at the band centre is within that factor of the port impedance: a DC block of under an ohm or a bias resistor of kilohms is listed with the reason and not warned about (a judgment; a series coupling part far above the port impedance is the exception, and its line still names the corners).

Whether the model holds a fitted part at its value (the part strips, built 2026-12-05 in `board::voxelize`, every run and dry run): a part's strips span its pads' bounding boxes, so on a rounded or cut pad corner a strip can start or end on a node the copper raster leaves off the pad. Such a strip carries no current. Until 2026-12-05 it still counted in the per-edge share, so the model held R n / n_live (L the same, C the inverse): coupon C's 50 ohm R2 was 57.5 ohm in the model, a lossless box with the same pads 72 ohm, and the box with pad 1 squared off 50.0 (docs/trust.md, Established). Now the voxelizer leaves the dead strips out and spreads the part's value over the live ones (each edge's R and L times n_live / n, C times n / n_live; a dropped strip's edges back as they were), and says so in a note: `CHECK part strips: REF: k of its n strips start or end off its pads' copper ... and were left out; its value is spread over the n_live that reach both pads` (the part's own note gives the live count). A strip is live when its first node is in the conductor piece of the pad before the gap and its last node in that of the pad after it (flood fill over the PEC edges of the part's plane, near the pads). A part with no live strip gets `WARNING: CHECK part strips: REF: none of its n strips reaches both of its pads in the mesh: the part is open in the model`, which `emfdtd-farm submit --strict` refuses (the model is not the board). `Model::partStrips` keeps both counts. In-plane parts only (a vertical part has no pad corners in its plane). Scenarios: `tests/cpu/part_strips_test.cpp` (and a `[slow]` one: a part on cut-corner pads reads what it reads on square pads).

Settings (expert, Mesh group): `check_piece_wavelengths` (0.02: a fragment shorter than this fraction of the wavelength in air at the top of the band is not reported; 2.4 mm at 2.5 GHz), `check_float_wavelengths` (0.05) and
`check_float_reach_wavelengths` (0.5). 0 turns a check off. These are judgments, not measurements.

## How it works
Connectivity on the board comes from the shapes as drawn (`board::boardPieces`: overlapping or touching shapes of one layer, and vias, join; a via joins whatever copper it lands in, with no size limit). It uses no grid
and no net names. Connectivity in the model comes from the conductor edges the voxelizer made, each tagged with the shape or via it came from, without the edges a port or a fitted part opened on purpose. A conductor is
compared, not a net: what the board joins and the mesh splits is a break, what the board keeps apart and the mesh joins is a bridge. A bridge is named for the part of a piece that is in that conductor, because the
grid may have broken the piece. Parts (short, R, L, C, fitted, with a readable value) are followed for floating copper and for layout breaks; an IC, a connector and an unreadable value are not, and their
copper is counted as not judged.

Cost, warm, best of six, interleaved with and without: TI reference board 85 ms of 1.41 s (6.1 %), nRF52840 board 47 ms of 0.28 s (17 %), 6400 pads 12 ms of 0.03 s, 102 400 pads 98 ms of 0.34 s. The target written
beforehand was 5 % on TI and the pad board: missed on both; in absolute terms under 0.1 s on every board measured.

## How it was tested
`tests/cpu/continuity_test.cpp`: 32 scenarios. About 60 deliberate errors in the code were applied one by one; each is caught by a scenario, or the code it changed was found redundant and removed, or it only affects speed.
The fault the checks exist for was planted in a real KiCad export (nRF52840 board, 28 parts, inverted F, expectations written first): the feed cut at its last leg, at its corner, and a missing track between two
parts each give a layout break at the place, the board as drawn and the board with the series part opened give none.
On five TI models (193 to 198 thousand conductor edges each) a separate Python script (`out/overnight-20261129/crosscheck2.py`, kept out of the repository with the board) derives the board's pieces, the model's
conductors and which copper made which edge by itself, and compares both ways: every reported bridge is real (813 of 813) and none is missing or surplus (168, 180, 143, 166, 156 expected and reported); every broken
piece is named (15, 8, 11, 15, 12) and no other. It does not check the layout breaks, the floating copper, the distances or the places named: those rest on the scenarios. It reads the final edges and grid lines from the
solver's own model, so a fault of the voxelizer itself would be in both.
The eight models of the voxelizer's byte-identity test are unchanged. Expected output per board was written before the code (`out/validation/sanity/EXPECTED.md`) and was met, with the exceptions that file records.

## What it does not do
- Its first version was silent about copper with no edge at all (33 of the 78 long shapes of one nRF52840 snapshot at the default mesh, all of them chip lines more than 30 mm from the port) and about the cut feed of a grounded antenna. Both were found by asking what silence
  had been shown to mean, after every test had passed. What else it does not see is not known.
- Copper under a component body, a 3D obstacle or an IC's internals is not considered.
- It does not say whether a fault matters electrically: a short 60 mm from an antenna may be irrelevant; the ranking by angle subtended at the port is a guess at what matters.
- `layout break` needs net names: a Gerber board gets `CHECK not done`.
- A net overlap drawn by the designer (an inverted F's leg on ground) is one conductor on the board and therefore neither a break nor a bridge; the separate note `copper of nets ... touch` covers it.

## KiCad's own checks before a run
All three actions of the plugin start it. The ids of the open board's items were compared with the saved file's in a live PCB editor (2026-11-30, KiCad 10.0.7, StickHub: 1658 of 1658 with the same id and net). The plugin starts `kicad-cli pcb drc` in the background when it exports (a copy of the saved board, project file, rules and sheets in a temporary folder: the tool leaves lock and preference files, and nothing of the
user's is refilled, saved or written) and puts the result in `<project>/em-fdtd/drc/<key>.json`, one per state of those files, of the open board's net names and of KiCad; the newest five are kept, and a check runs again only when one of these changes. The window reads it, because only the window knows the ports, and every run of the plugin starts there (a run on the command line asks nothing). A check under way is waited for (up to 10 minutes; "Simulate without waiting" skips it and its stops, and the run summary then says `DRC was not waited for`); one that failed, is missing or never ends is named in the notes and stops nothing.

| Found | Then |
|---|---|
| a missing connection on a net of a port (either terminal, or on an unknown net), a copper zone KiCad has not filled (one it has filled and that came out empty does not count), an open outline | a dialog: "Back to the board" (default) or "Simulate anyway", which the run summary records |
| a finding that changes copper (a short, crossing tracks, intersecting zones, isolated copper, a dangling via or track, a starved thermal, a narrow connection, a clearance of 0.001 mm or less), a schematic difference on a port's net | a line in the notes, three places at most |
| anything else | one line with the count; excluded stops are counted apart |
| one of these checks switched off in the project | `not checked: ... is switched off in this project` |

Findings are told by type, item and place, never by KiCad's severity (the user's to set) or its text (translated). Findings about footprint libraries are dropped: the copy has none of the project's own.
`kicad-cli` 10.0.7 lists at most 199 findings of a kind, and 499 missing connections, and does not say that there are more (measured on generated boards). A full list of missing connections stops a run too, because the
port's may be among those left out; a full list of another copper finding gets a line.
Tested: `plugin/tests/features/drc.feature`, `tests/cpu/drc_gate_test.cpp`, `scripts/ui_drc_check.sh` (real clicks); with the real `kicad-cli` 10.0.7 on 19 demo boards, all files untouched to the byte and the
timestamp and the copper findings equal to those of a check in place, and with faults planted in a copy (a removed track, a removed edge of the outline, a switched-off check).

The lines speak of nets in the model or left out of it: the gate knows nets, not a region. A check whose worker has died, or did not start in 30 s, is not waited for (on Windows a dead worker is not noticed: the 30 s and the 10 minutes apply).
Not tested or not covered: **never started by a click in the PCB editor** (`add_check` itself was run against the live editor, on one board); a translated KiCad (`kicad-cli` answered in English with the language set to German, so only an invented report stands for
it); unsaved edits (the line says so); Windows and Linux. A run on the farm asks, but the worker's summary does not record the override. A run on the command line asks nothing.

## Before ordering: the fab files against the model
`scripts/gerber/fab_check.py` (2026-12-07; promoted from a one-off check on a calibration coupon) asks whether the files sent to the board maker are the board that was simulated. Nothing else does: the checks above look at the model, and KiCad's DRC at the board, never at the Gerbers.

```
python3 scripts/gerber/fab_check.py compare SNAPSHOT.json GERBER_DIR [--json] [--res MM] [--layer NAME=FILE]
python3 scripts/gerber/fab_check.py export BOARD.kicad_pcb OUT_DIR [--kicad-cli PATH] [--snapshot SNAPSHOT.json]
```

| Check | Verdict |
|---|---|
| copper, every layer of the snapshot's stack (found by the job file's `Copper,L<n>` or each file's X2 header), as the XOR of two rasters outside a 2-pixel band along every edge | FAIL with the largest differing places, in mm from the board's top-left corner |
| each model via has a drill hole within 0.0011 mm (other holes are counted) | FAIL when one has none |
| a two-pad part whose pads are on one net and not joined on the line between them; a net tie (pads touching) whose copper is broken; copper of a third net across the gap between a two-net part's pads (named from the model) | a note, never a FAIL: a route around, a part fitted later or a track under a part is legal |
| the job file's dielectrics against the snapshot's; the board thickness the model assumes | a note when they differ; the thickness to order is always printed (the fab's thickness option is not in any file) |
| a board edge of another size than the snapshot's outline, a missing copper layer, a file it cannot read | NOT DONE (exit 2), never a pass |

The frame is fixed by the board edge: its bounding box against the snapshot outline's gives the translation (an auxiliary origin moves Gerbers), and Gerbers are y up. `export` works on a copy of the project files, refills the zones there (a board saved unfilled would be made unfilled), writes Gerbers without aperture macros, the job file and Excellon drills, and reports DRC's errors and unconnected items.

Tested: `scripts/gerber/fab_check_selftest.py` (in `scripts/check.sh` and CI; skipped without numpy; CI installs numpy 2.0.2 on Python 3.9): 13 scenarios on synthetic boards, among them a 0.15 mm sliver caught and located within 1 mm, a 0.05 mm one not caught (the stated limit), a cut line, a via without a hole, an auxiliary origin, a wrong board size and a missing layer (NOT DONE), the part notes (and none for a track of the part's own net entering its gap), a stack mismatch, and a four-layer board with a fault on one inner layer only. On a real two-layer coupon: its snapshot against its Gerbers 0 differing pixels and 321 of 321 vias; against the Gerbers of the coupon's previous design, FAIL at exactly the two changed places and the three moved vias. On a real four-layer board through `export` (layers under imported names, blind-via drill pairs): all vias found and the stacks equal, and every layer FAILed: the snapshot had been exported from an editor whose pours stopped 0.5 mm from the board edge, while a refill of the saved board stops them at 0.3 mm, and left a 0.9 x 0.16 mm strip in its RF match out. A stale fill in a model is exactly what this check is for: re-export the snapshot after a refill.

What it does not do: copper narrower than about 0.1 mm at the default 0.02 mm pixel can hide in the edge band (`--res` finer for finer features); it compares the snapshot, not the run (solver-side options such as `--geom`, `--part` and `--nets` are not in a snapshot); via pads are left out of the copper comparison (an inner layer may drop unconnected ones; the holes are checked instead); masks, silkscreen and paste are not compared; it is a script, not yet shown in the plugin.

