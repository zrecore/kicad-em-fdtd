# Farm preflight test data

Two generic boards with planted faults (`preflight_board.json`) and without them (`preflight_clean.json`, whose only
finding is the antenna warning a connector-fed board always gets), and the real solver's dry run of each
(`*.dry.json`, captured 2026-12-03 from rev 505836e built with uncommitted edits: the negative body offset and the mesh report written before the solve, neither of which changes these notes), so the `--strict` list is tested on what the solver really
prints, not on text written for the test. Regenerate after a change to the solver's notes:

```
mkdir -p out/preflight-fixture
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_board.json --cpu --dry-run --json --body U1=metal \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_board.dry.json
build/release/apps/emfdtd/emfdtd plugin/tests/data/preflight_clean.json --cpu --dry-run --json \
  --set check_lines_per_kind=0 --project-dir out/preflight-fixture > plugin/tests/data/preflight_clean.dry.json
```
