# Machine-readable output (`--json`)

`emfdtd` can print one JSON document instead of text, for scripts and for AI assistants that drive the solver. The text output is unchanged when `--json` is absent.

Every document starts with:

```json
{ "schema": 1, "tool": "emfdtd", "version": "0.1.0", ... }
```

**Stability.** Changes within a schema number are additive only: new keys may appear, existing keys keep their meaning and type. A breaking change bumps `schema`. Read the keys you need and ignore the rest. Units are SI (Hz, s, m, bytes) except where a key name says otherwise.

**stdout is exactly one document.** In `--json` mode everything else the program prints (progress lines, notes, the human summary) goes to stderr. On failure the document is `{"error": "..."}` (with the header) and the exit code is the same as without `--json` (1 for a failed run or bad input, 2 for a bad command line, 65 for a `--resume` whose checkpoint cannot be used: docs/checkpoint.md, 73 for a run refused for lack of free disk space: `disk` below; 75 is a paused run, not a failure; 77 for a run the card guard stopped: `card_guard` below). `emfdtd --build-info` names the statuses a caller may act on on its second line, `exits=65,73,75,77`, after the build identity `rev=<12 hex> dirty=<0|1>` (docs/farm.md, "Is the solver the right build?"), and on its third the TinyGPU card lines it prints on stderr, `card_lines=open,closed` (`emfdtd tinygpu: card open` once the helper accepted HELLO, `emfdtd tinygpu: card closed` only after a clean close: docs/farm.md, "An eGPU lost while open"); additive, so a reader of the first two lines is unaffected.

`--json` covers the five commands below. It is refused (exit 2) together with `--ui`, `--ui-screenshot`, `--view`, `--sweep` and `--prune-runs`.

## `emfdtd --list-settings --json`

```json
{ "settings": [
  { "key": "mesh_preset", "label": "...", "tier": "essential", "group": "Mesh", "unit": "", "help": "...",
    "kind": "choice", "value": "medium", "default": "medium", "choices": ["coarse", "medium", "fine"] },
  { "key": "decay_threshold", "kind": "number", "value": 1e-05, "default": 1e-05, "min": 1e-09, "max": 0.5, ... }
] }
```

`kind` is `number`, `choice` or `colour`. Numbers are JSON numbers; `min`/`max` are the registry's own limits (numbers only), `choices` is the valid list (choices only). Without a board, `value` equals `default`. Tiers: `essential`, `common`, `advanced`, `expert`.

## `emfdtd --list-devices --json`

```json
{ "devices": [
  { "index": 0, "name": "Apple M1 Pro", "uuid": "0000106b...", "memory_bytes": 17179869184,
    "vulkan": [1, 2], "driver": "MoltenVK 1.4.2", "discrete": false, "usable": true, "backend": "vulkan" } ] }
```

`index` is the number `--device` accepts: usable devices only, in enumeration order; it is `null` for a device below Vulkan 1.2 (`usable: false`). `--device` also takes a UUID prefix. `backend` (added 2026-12-25) is `vulkan`, or `tinygpu` for an NVIDIA eGPU on a Mac reached through TinyGPU (docs/tinygpu.md): such a row has `index` null and `vulkan` [0, 0], its uuid starts with `7467`, and `--device` selects it by that uuid (a prefix that matches more than one card is refused with exit 2 and an error document naming each). It is listed only when the TinyGPU helper is configured, and listing never opens the card. A `tinygpu` row also has (added 2026-12-26) `arch` (what setup recorded for that card, `null` before setup), `needs_setup`, `root` (its PCIe root, `Slot-N`), `enclosure` (its Thunderbolt enclosure's name, empty when none is known) and `note` (the helper's remark: a uuid that follows the port, a uuid two cards share, a record to adopt). On a machine with no Vulkan loader the answer is an error document.

`--list-devices --backend vulkan|tinygpu` (added 2026-12-26) lists only that kind; `tinygpu` makes no Vulkan call at
all (the farm's device check for an eGPU job, which must not touch the Apple GPU: docs/farm.md, "An eGPU on a Mac").

## `emfdtd --tinygpu-check --json` (added 2026-12-26)

```json
{ "schema": 1, "tool": "emfdtd", "version": "0.1.0",
  "tinygpu": { "configured": true, "ok": true, "python": "/Users/you/emfdtd-tinygpu-venv/bin/python",
    "cache": "/Users/you/Library/Caches/emfdtd/tinygpu", "package": ".../share/emfdtd/tinygpu",
    "checks": [ { "id": "config", "ok": true, "detail": "python ..., kernel cache ...", "fix": "" },
                { "id": "python", ... }, { "id": "tinygrad", ... }, { "id": "app", ... }, { "id": "driver", ... },
                { "id": "driver_instances", ... }, { "id": "app_zip", ... }, { "id": "kernels", ... }, { "id": "card", ... } ] } }
```

Whether the TinyGPU helper is ready, found as a run finds it (docs/tinygpu.md, "Is it ready?"). The rows after
`config` come from the helper's own `python -m tinygpu_helper --check`, which opens no card: python, tinygrad, app, driver, driver_instances (added 2026-12-31: how many TinyGPU driver processes run and how many of its IOUserServer objects are registered, or unknown; information only, always passes), app_zip, kernels, card (fails with more than one TinyGPU card attached) and overrides (added 2026-12-26), then bus_master only when an attached GB20x card has `gsp_resident_at_exit` on (added 2026-12-30: whether `bus_master_off_at_exit` is on for it; always passes, with a WARNING in its detail when it is off), then on an Intel Mac only intel_mac (added 2026-12-27: the experimental path's warning and whether `guard_card_access` is on for each attached card; fails when it is off for one). `fix` is empty on a row
that passed. Exit status 0 when `ok`, else 1; a build without the TinyGPU back end (not macOS) answers with an error
document. The farm agent's doctor reads it.

## `emfdtd SNAPSHOT.json [options] --dry-run --json`

The plan and the estimate, no solve (no GPU time beyond opening the device to read its memory).

```json
{ "mode": "dry_run", "profile": "bluetooth", "variant": "...", "variant_status": "verified",
  "band_hz": [2.4e9, 2.4835e9], "sweep_hz": [...], "excitation_hz": [...],
  "grid": { "cells": [474, 327, 127], "cell_count": 19684746, "smallest_cell_m": 3.5e-05 },
  "time_step_s": 7.75e-14,
  "estimate": { "steps": 120000, "memory_bytes": 2.0e9, "seconds": 900, "exceeds_memory": false },
  "backend": "gpu", "device": "Apple M1 Pro",
  "changed_settings": ["mesh_preset"], "notes": ["..."] }
```

`backend` is `gpu` or `cpu`; `device` is empty on the CPU. `estimate` is the same rough figure the text prints (it is labeled rough in the window too). `estimate.field_bytes` (added 2026-11-27, additive) is the size of the saved field data (`fields/`) that a run with `--keep-fields` would write, from the grid and the settings alone (the files hold half-float phasors, so the figure is exact for the `.f16` files and approximate, about 0.6 MB, for the far-field table); it is absent when the solver could not work it out. Without `--keep-fields` a headless run writes none of it. `estimate.host_bytes` (added 2026-12-13, additive) is the host (system) memory the run needs at its peak, from the arrays the code allocates, per backend: `cpu`, `gpu_unified` (a GPU sharing the computer's memory) and `gpu_discrete` (a separate GPU: its large buffers keep no host copy, but Windows charges their memory to the process's commit), plus what checkpoints add (`checkpoint_cpu`, `checkpoint_gpu`: a resume holds the state once until the engine has it; writing one streams it to the file, costing at most one GPU buffer); it leaves out the process's own base (about 0.4 GB) and `--keep-fields`. The text output prints the figure for the backend in use (`host memory: about X GiB at the peak`). That figure plus 0.5 GiB (with the resume figure on `--resume`, and the cost of writing one, at most one GPU buffer, when `--checkpoint-dir` is given without it) is checked before any solver is built (changed 2026-12-28): above the computer's total memory the run is not started (exit 1, the error document's text begins `too large for this computer:`; a dry run prints the same line and still exits 0), above what is available now it is only a warning (`warning: ...`, both figures named). The personal setting `host_memory_check` = `warn` turns that refusal into a warning.

`disk` (added 2026-12-28, additive; also in the run document) is the free disk space against what the run will write (`src/app/disk_space.hpp`): `folder` (the project's results folder, `<project>/em-fdtd/results`; it need not exist yet: the free space is read at its nearest existing parent, on the volume it will be made on), `free_bytes` (what an unprivileged process may still write there; `null` when the system does not say), `need_bytes` (the field data of `--keep-fields`, the port record when `port_record` is on, three checkpoint files when `--checkpoint-dir` is given, less the checkpoint files already in that folder, plus `margin_bytes`), `fits` (every volume), `volumes` (one entry per volume, the same four keys; a second one when `--checkpoint-dir` is on another volume), `margin_bytes` (the setting `disk_free_margin_mb`), `field_bytes`, `port_record_bytes`, `checkpoint_state_bytes` (one checkpoint file of this run, also when it writes none, so a farm can work out three of them), `checkpoint_state_bytes_by_backend` (added 2026-12-29, additive: `{"cpu": N, "gpu": M}`, one checkpoint file of each backend, so one dry run tells a farm what a CPU or a GPU worker needs; `checkpoint_state_bytes` is the one of the run's backend. They are file sizes, `app::checkpointFileBytes`: the backend's state plus the port histories; not the host memory of `estimate.host_bytes.checkpoint_cpu`/`checkpoint_gpu`, which is the state alone. The CPU figure is within 2 % of a real file; the GPU figure, which TinyGPU also writes, is an upper bound, the state plus one staged buffer) and `check` (the setting `disk_space_check`). The free figure moves with every other program, so compare it, never the document's bytes. A dry run only reports; a run with `check` `on` that does not fit is refused before its solver is built with exit status 73 (since 2026-12-29; it was 1): first one line per volume short of room on stderr, `emfdtd disk-refused: need_bytes=<integer> free_bytes=<integer>` (the exact figures, the ones a program reads; in `--json` mode too, never on stdout), then the refusal, `not enough free disk space: FOLDER has X free and the run needs about Y there (...)` (with `--json`, the error document's text). A `--sweep` is refused once, before its first point, the same way. The text output has a `disk:` line per volume.

`mesh` (added 2026-12-02, additive; also in the run document, and written as `mesh.json` into every run folder, before the solve and before the `results:` line, so a farm worker can compare it with the submitter's dry run, docs/farm.md) is what the mesh really is where a question is asked (`src/app/mesh_report.hpp`), lengths in mm, x and y in board coordinates:

```json
"mesh": { "lines_mm": { "x": [...], "y": [...], "z": [...] },
  "regions": [ { "origin": "port", "box_mm": [x0, y0, x1, y1], "cell_mm": 0.12,
                 "x": { "cells": 72, "largest_mm": 0.159, "smallest_mm": 0.075 }, "y": { ... } } ],
  "ports": [ { "name": "FEED", "lumped": false, "at_mm": [x, y, z], "cell_mm": [dx, dy, dz], "edges": 22 } ],
  "bridges": [ { "item": 40, "label": "shape 40 on F.Cu", "joined_to": 225, "joined_label": "...",
                 "contact": 225, "at_mm": [x, y], "nodes": 16, "extent_mm": 51.9, "direct": true } ],
  "snap": { "dropped": [ { "axis": "x", "at_mm": 0.2, "reason": "squeeze", "nearest_line_mm": 1.0,
                           "cell_mm": [0.0, 1.0], "shrink": 0.2, "held_by": "snapped_line", "held_by_mm": 0.0 } ],
            "merged": [ { "axis": "x", "sources_mm": [5.0, 5.03], "mean_mm": 5.015, "box_cell_mm": 0.1 } ] } }
```

`snap` (added 2026-12-31, additive; always present, its lists empty when snapping did everything asked) says what the mesher's snapping did not do (`src/board/mesh.hpp`, docs/trust.md row "The mesher drops or averages snap targets"); the grid is the same as without it. `dropped`: every snap target (an outline, pad-like copper or port corner, a body corner, or a long copper edge inside a refinement box) that has no x or y line within 1 pm, one entry per position. `reason` is `squeeze` (moving the nearest line there, `nearest_line_mm`, would leave a cell under 60 % of the size it had before any snap: `cell_mm` is that cell as it was, `shrink` its size after the move over before, and `held_by` what stopped the shift on that side, `snapped_line` (a line already on an earlier target), `domain_end` or `taper` (no such line within the 3 lines the shift is spread over), at `held_by_mm`), `no_free_line` (every inner line was already on another target), `too_few_lines` (an axis of fewer than 5 lines snaps nothing), `outside` (beyond the model) or `displaced` (it lay on a line that a later target's shift moved off; `nearest_line_mm` is the nearest line now). `merged`: each group of long copper edges inside a refinement box closer together than half its cell (`box_cell_mm`), which became one target at `mean_mm` (each edge segment counts once, so a position drawn twice weighs twice); `sources_mm` lists the distinct positions. A mean can itself be in `dropped`. Targets inside a `--fixed-lines` box are left out (its run note counts those off a line). The text output of a dry run lists them (`snap: ...` lines, at most `check_lines_per_kind` of each kind), every run prints one `note: the mesh put no grid line on ...` line on stderr when either list is not empty, and `summary.txt` has a `mesh snap: N edge positions without a grid line, M groups of close edges merged into one line` line. `scripts/bit_identical.sh` compares `mesh.json` byte for byte, so against a build older than this key it reports `mesh.json` as DIFFER; compare the other keys instead.

`regions` are the refinement boxes in the order the mesh got them; `origin` says what asked for each (`port`: the box around a port, `refine_port_reach_mm`; `copper_edge`: `refine_copper_edges_mm`; `user`: `--refine`, `--refine-gaps` and the window's saved boxes; `extra`: a caller of `app::prepare`). Their `cells`, `largest_mm` and `smallest_mm` count the cells whose centre lies in the box: a box can hold cells larger than it asks for where copper edges were snapped. `bridges` is every bridge the `CHECK bridge` notes count, in their order (the notes show the first three). `scripts/mesh_compare.py show|diff` reads a run folder, a `mesh.json` or this document.

## `emfdtd SNAPSHOT.json [options] --json` (a headless run)

The same document with `"mode": "run"` and:

```json
{ "results_dir": "/path/em-fdtd/results/run-20261125-231912", "steps": 118000, "time_step_s": 7.75e-14,
  "wall_seconds": 906.2, "mcells_per_second": 1250.0,
  "best_match": { "freq_hz": 2.3664e9, "db": -33.2 }, "exit_status": 0, "complete": true,
  "gpu_bytes_allocated": 1.9e9 }
```

`fields` (added 2026-11-27, additive) is `null` unless the run was given `--keep-fields`; then it is `{"kept": true|false, "bytes": N, "note": "..."}`: `bytes` is the size of `fields/` and `note` says why nothing was kept (for example a resumed run, `docs/checkpoint.md`), empty otherwise.

`port_record` (added 2026-12-25, additive) is `null` unless the setting `port_record` is `on`. When it is on, the field is `{"written": true|false, "file": "port_record.f64", "bytes": N, "note": "..."}`. `file` is relative to `results_dir`, and empty when nothing was written. `bytes` is the file's size. `note` says why the record was not written (for example a full disk), and is empty otherwise. The record holds the driven port's voltage, source and strip voltages at every step; its format is in `src/app/port_record.hpp` and `scripts/port_record.py` reads it. A record that cannot be written never fails the run.

`s11_check` (added 2026-12-02, additive) is `null`, or the line `check: no resonance in the sweep: ...` (docs/sanity-checks.md) when nothing in the model resonates in the sweep; it is never one of `notes` and never changes `complete`.

`card_guard` (added 2026-12-29): a run the TinyGPU card guard stopped (an eGPU's power or temperature out of bounds, or its readings stale or missing; docs/tinygpu.md, "Card guard") ends with exit status 77 and, instead of the document above, `{"mode": "run", "card_guard": {"rule": "R2", "watts_x10": null, "degc_x10": 880, "before_open": false, "text": "CARD GUARD STOP (R2): ..."}, "steps": N, "checkpoint_state": "written", "checkpoint_step": N, "checkpoint_dir": "...", "results_dir": "...", "exit_status": 77}`; `steps` is the step the stopped solve reached, 0 when its set-up was refused (no step of it ran), and `null` when not known (added 2026-12-30: a step the helper refused after its grace; never 0 for that; a type widening of this field from an integer to an integer or null, which no reader in this repository parses); `checkpoint_state` is `written`, `kept` (an earlier checkpoint left as it was: the stop came before a quiet point), `failed: <reason>` or `none`; `checkpoint_step` is `null` unless `written`, `checkpoint_dir` is `null` without `--checkpoint-dir`, a reading that was not read is `null` (never 0), `before_open` is true for a card refused before it was opened (its text then says what to set up), and `results_dir` is empty when the card was refused before the run started. A run made with a card guard TEST data file (docs/tinygpu.md, "Card guard") has `card_guard_test_data` (its path; `null` otherwise), so does the paused document of exit status 75 (added 2026-12-30), and its stop document `test_data_file`. A run's document also has `device_notes` (added 2026-12-29): the device's own summary lines, e.g. the TinyGPU card sensors and `card guard: OFF (guard_unwatched) ...`. Before the document, in both modes, stderr has the integer marker line `emfdtd card-guard: rule=R<n> [watts_x10=N] [degc_x10=N] [temp_only=1]` and the alarm's text, which tells the person to switch the enclosure OFF and check the power plug (a stop does not remove power from the card). A warning prints `emfdtd card-guard-warning: ...` and its text on stderr and the run goes on. The exit status is to be reconciled with the planned "device unavailable" status (69) before the farm acts on it.

`complete` is false if the step limit cut the run short, it was stopped, or the port saw no voltage: S11 is then incomplete or means nothing, and the last of `notes` says which. `--run-info` gives it too, and null for a run whose summary does not say (builds before 2026-11-30, whose runs ended too early without knowing it). `gpu_bytes_allocated` is the most kernel-bound buffer memory (the VRAM copy of every solver and accumulator buffer; staging copies and the driver's own overhead excluded) alive at once during the run, counted in `vkcore`; `null` on the CPU. It is the figure to set against `estimate.memory_bytes` (see `docs/trust.md`). `host_peak_bytes` and `host_peak_resident_bytes` (added 2026-12-13) are this process's host memory peak: the commit (private bytes) on Windows, the physical footprint on macOS, the resident peak on Linux; and the peak of what was in RAM. `null` when the system did not say. The summary has the same line (`host memory: peak X GiB, Y GiB resident`). `best_match` is `null` if the run produced no S11. `best_match` is the deepest point of the sweep; it is not a resonance estimate (the sweep resolution limits it; see `--run-info` and `scripts/antenna/subbin.py`).

## `emfdtd --run-info RUNDIR [--s11] --json`

Summarizes a saved run folder without solving, with no GPU and no window. The folder is the first argument after `--run-info`; `--json` is accepted for symmetry (this command always prints JSON).

```json
{ "mode": "run_info", "run_dir": "/abs/path", "board": "cc2430db", "profile": "bluetooth",
  "variant": "...", "variant_status": "verified", "band_hz": [..] or null, "sweep_hz": [..] or null,
  "grid": { "cells": [474, 327, 127], "cell_count": 19684746, "smallest_cell_m": 3.5e-05 } or null,
  "steps": 128224, "time_step_s": 7.75e-14, "backend": "gpu",
  "changed_settings": ["mesh_preset"], "notes": ["..."],
  "settings": { ...the run's settings.json, the user's deviations... } or null,
  "s11": { "points": 101, "f_min_hz": ..., "f_max_hz": ...,
           "best": { "freq_hz": ..., "db": ... },
           "band_10db": { "low_hz": ..., "high_hz": ..., "width_hz": ... } or null,
           "table": [ { "f_hz": ..., "re": ..., "im": ... }, ... ] },
  "files": { "summary": true, "settings": true, "board": true, "s11": true } }
```

- Missing pieces are `null`: a folder with only `s11.s1p` still works. A folder with neither `summary.txt` nor `s11.s1p` is an error.
- `table` appears only with `--s11`.
- `resonances` (added 2026-12-02, additive) lists every zero crossing of the reactance, Z from S11 at the file's reference, interpolated linearly between points as `scripts/antenna/match.py` does: `{ "freq_hz", "r_ohm", "series" }`, `series` true where the reactance rises from - to + (a series resonance). `series_resonances` counts those: more than one near the band makes "the" resonance ambiguous. `check` is the same post-run line as the run's `s11_check`, computed from the file, or `null`.
- `best` is the deepest S11 point on the sweep grid. `band_10db` is the stretch around it that stays at or below -10 dB, with edges interpolated linearly in dB (`null` if the dip never reaches -10 dB). For the series resonance to better than one sweep bin use the reactance zero crossing (`scripts/antenna/subbin.py`).
- Older runs wrote `dt` and no band lines in `summary.txt`; both wordings are read.

## Using it

```
emfdtd --list-settings --json | python3 -c 'import json,sys; print([s["key"] for s in json.load(sys.stdin)["settings"] if s["tier"] == "essential"])'
emfdtd board.json --cpu --dry-run --json --set mesh_preset=coarse | jq .estimate
emfdtd --run-info em-fdtd/results/run-20261125-231912 --json | jq .s11.best
```

Tests: `tests/cpu/cli_json_test.cpp` (shapes, exact) and `scripts/cli_json_check.sh` (the built binary; run by `ctest -L cpu`).
