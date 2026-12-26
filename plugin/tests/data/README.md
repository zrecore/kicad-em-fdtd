# Farm preflight test data

Two generic boards with planted faults (`preflight_board.json`) and without them (`preflight_clean.json`, whose only
finding is the antenna warning a connector-fed board always gets), and the real solver's dry run of each
(`*.dry.json`, captured 2026-12-03 from rev 505836e built with uncommitted edits: the negative body offset and the mesh report written before the solve, neither of which changes these notes), so the `--strict` list is tested on what the solver really
prints, not on text written for the test. Two more (2026-12-05): a fitted part whose pad 1 is far narrower than a cell, so no strip reaches it (`preflight_open_part.json`, open in the model: a strict finding), and one on a pad with cut corners whose dead strips are left out (`preflight_cut_pad.json`: noted, not a strict finding). One more (2026-12-10): the clean board's dry run with `copper_model=slab` (`preflight_slab_sheet.dry.json`): its copper layers have no thickness, so the slab request stays a sheet (a strict finding). One more (2026-12-25), when driven ports got the strip check: the cut-pad board with its port as it was before, a cell short of the copper at both ends (`preflight_gap_port.json`: none of the port's strips reaches the copper, a strict finding); the port of the cut-pad and open-part boards now runs from one copper edge to the other (x 2.9 to 5.1 mm), so those two boards keep only the finding each is for. Two more (2026-12-26), when cells of a part's gap over copper went back to copper: the cut-pad board with net B copper filling R1's gap up to pad 1 (`preflight_shorted_part.json`: the part is shorted in the model, a strict finding; the board also has copper of A and B touching and a joined port) and with an island of net C in R1's gap (`preflight_foreign_part.json`: the part touches another conductor, its only strict finding). Regenerate after a change to the solver's notes:

```
mkdir -p out/preflight-fixture
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_board.json --cpu --dry-run --json --body U1=metal \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_board.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_clean.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_clean.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_open_part.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_open_part.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_cut_pad.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_cut_pad.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_gap_port.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_gap_port.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_clean.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --set copper_model=slab --project-dir out/preflight-fixture \
  > plugin/tests/data/preflight_slab_sheet.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_shorted_part.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_shorted_part.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_foreign_part.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_foreign_part.dry.json
```
