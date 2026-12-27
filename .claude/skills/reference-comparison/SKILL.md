---
name: reference-comparison
description: Compare this project's solver with another solver (openEMS) or with an earlier result, without fooling yourself. Use before stating a gap or a convergence trend, when a reference number is older than the code, when adding a run to the openEMS ladder, or when two machines disagree.
---

# Comparing against a reference

**When openEMS is worth a run (the user, 2026-12-16):** the coupon bench, not another solver, judges the model's absolute frequency, and the old 2 to 3 % gap to openEMS is no longer chased (`docs/trust.md`, History: retired 2026-12-16). Run openEMS only to explain a coupon miss: on the coupon's own snapshot with the same inputs (permittivity, core thickness, copper model), so that if openEMS agrees with us and not the bench the inputs are suspect, and if it agrees with the bench our solver is (two solvers that share an input do not check it: `docs/lessons.md`). Exact-answer cases (closed cavity) stay the solver's own check.

Read `docs/lessons.md` entries 1 to 4 first. The rules:

1. **Same inputs.** Same snapshot (sha256), same band, same dielectric constants; write the flags and cell counts next to every number. A different quantity is not a comparison: a reactance zero crossing is not an S11 minimum.
2. **Vary every axis separately, for both codes.** **Our own grid too: read its lines at the place the question is about (cell in x, y and z) for every run before sending it; refinement boxes act per axis, so a strip along one edge refines the other axis over its whole length, and `fine_cell_mm` does nothing inside a finer box (`docs/lessons.md` 31).** x, y and z each at two or more resolutions; the case script prints the per-axis mesh line counts (`mesh lines X x Y x Z`): if one of them does not change when you change a flag, that axis was not refined. openEMS: `openems_case.py` (moved to the separate repository `/Volumes/CrucialX9/Projects/openEMS-check`, shim `openems_case.py` keeps the command line) flags `--cell`, `--fine`, `--coarse`, `--margin` refine x and y only unless it has a z option.
3. **Rerun the reference on the current build** before comparing (`docs/lessons.md` 2). Record commit, driver or version (openEMS v0.37.0 on the Windows PC; Mac master `ccb4472`, one commit behind upstream, CSXCAD identical, checked 2026-11-27).
4. **Do not claim a trend until both codes are refined**, to the same kind of step; say "one-sided" otherwise.
5. **Look at the sign of the gap on more than one structure.** The same sign on all of them suggests one cause (a port or feed model); different signs suggest mesh or edge treatment.
6. **Use a second pair of eyes.** An independent session (the `powershell` agent running the case cold) found the unrefined z axis by reading the mesh line; ask for the cell counts before a long run.
7. **Where to run:** CPU openEMS runs go through `emfdtd-farm lock cpu:MACHINE --max-minutes N -- COMMAND` (Mac: `scripts/with_cpu_lock.sh`); our solver on the farm GPUs (`docs/farm.md`), and use both machines at once.
8. **Record the result** in `docs/trust.md` with its status (established, provisional, open) the same day.
9. **A gate stays as written.** If a tolerance or gate is changed after the result is seen (the TinyGPU benchmark's S11
   gate went from 1e-6 relative to 1e-6 absolute, the user's decision, 2026-12-26), keep the original gate and its
   miss on record next to the new one, and say the change came after the data.
10. **Judge a model change on each run's own recipe.** A voxelizer or mesher fix changes a model only as run: its
   flags (`--refine`, `--nets`, `--part`, fixed lines, settings) decide the grid and the notes. A dry-run sweep at
   default settings said 190 of 228 saved models were unchanged and proved nothing for recipe runs (the coupon models
   had to be rerun on their frozen recipes, 2026-12-26). Dry-run old against new with the recorded flags, compare the
   JSON with the notes removed, and solve only what differs.

## Writing a judge before the measurement (lessons of 2026-12-26: three corrections to one hashed judge)
11. **A datasheet maximum is a bound, not a value.** Carry it as a corner, 0 and the maximum, never the maximum alone: a
    removed barrel's loss applied at its maximum in every corner lowered one model's band top and inflated the low-band
    ratio to 5.22; with the 0 / maximum corner it is 3.61.
12. **Every term the threshold lists is in the judge.** Check the judge's terms against the threshold file line by line
    before hashing: the solder mask's capacitance was listed and missing (Deviation 2: R 3.61 to 3.04, VOID limit
    0.010 to 0.008).
13. **Pin what the judge reads.** The judge refuses to run unless each input (the model curves, helper scripts, the
    connector bound) has its recorded sha256; record them in the hash note too.
14. **Test every verdict branch,** including the VOID edge on both sides (just over the limit voids, just under does
    not), before hashing.
15. **A change after the result is seen** gets a dated deviation note, goes only in the conservative direction (lower
    R, tighter VOID), and keeps the old judge byte-identical beside the new one. If a file was overwritten without a
    copy, rebuild it by reversing the edits and keep it only if its sha256 matches (out/control-band-20261226/
    judge_load-v4.REBUILT.md).

## How to run a long openEMS run

The openEMS tooling lives in the separate repository `/Volumes/CrucialX9/Projects/openEMS-check` (README there). Never start a long run bare: wrap it in the guard, which smoke-tests the case for about 3000 steps and then kills a run whose port is not excited (energy 0, unused `port_*` primitive), that goes NaN or unstable, stalls, or never peaks (exit 3, 4, 5; a warning if the -33 dB end lies beyond the step cap or `--max-minutes`). Under the farm lock: `emfdtd-farm lock cpu:MACHINE --max-minutes N -- python openems_guard.py -- python -I openems_case.py SNAP OUT --cell ... --threads 6`. Still read the first minutes of the log yourself.
