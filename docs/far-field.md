# Far-field frequencies: every way to choose them (plan, 2026-11-29; the user asked for all options as settings and flags)

The near-to-far-field transform needs the fields on a closed surface. Accumulating phasors needs the frequencies before
the run; the resonance is only known after it. Status of each part: see "Status" at the end.

## Settings (group View; `far_field_mode` and `far_field_ghz` Common, the rest Advanced)

| Key | Values (default) | Meaning |
|---|---|---|
| `far_field_mode` | `channels` (default), `list`, `even`, `resonance`, `record` | how the frequencies are chosen |
| `far_field_ghz` | text, comma separated GHz, empty (default) | the list for `list`; added to every other mode |
| `far_field_points` | 1 to 41 (5) | number of points for `even` |
| `far_field_max_mb` | 1 to 100000 (2000) | `record` refuses to start if 1.5 times the run's estimated length would not fit, and ends a run that reaches it (which then says so) |

Flag: `--far-field MODE[:GHZ,GHZ,...]` sets the first two; a headless run without `--keep-fields` is refused and told to add it
(the farm worker returns fields only if `--keep-fields` is literally in the arguments, so implying it would lose them there).
Any setting also works with `--set` (also on the farm) and in the saved settings files. `--open-run RUNDIR --far-field-at GHZ,...` computes a recorded run at new frequencies.

- `channels`: the profile variant's channel centers inside the reported sweep (others are dropped with a note); none left, or a
  variant without channels: band start, center and end (the band may be overridden, as in our patch runs).
- `resonance`: two solves of the same model; the first only for S11, then every local minimum of |S11| below -3 dB
  (the deepest three; the global minimum if none) is recorded in the second. The two S11 curves must agree (1e-6), or the run says so.
- One resolver: a pure function in `src/app` (mode, variant, band, optional S11 -> frequencies and notes) and one dip finder, used by
  the dry run, the command line and the window. A `resonance` dry run and estimate report twice the time (farm time limits).
- A saved run's frequencies come from its own files on reopening, never from the settings (zigbee 2.4 GHz has five channels, as many
  as the old five even points, so a count cannot tell them apart).
- `record`: the surface fields are stored in time, decimated, half floats with a scale per sample, in `fields/ntff_time.f16`, with the
  port histories in `fields/port.bin`; the phasors at any frequency are a DFT afterward. After the run the far field is
  computed at the dips found as above, plus the list.
- Rules for all: frequencies are sorted and deduplicated; one of the user's own list outside the excited band is refused with the range; a dry run prints
  the frequencies (or what decides them) and the size; a run prints a warning if the |S11| minimum is not within half a
  -10 dB bandwidth (at least 1 %) of a recorded frequency.

## Sampling rule for `record`

The source is a Gaussian of center f0 and width BW (`sim::bandPulse`), 5 % at the edges, so it is 1e-6 of its peak at
f_top = f0 + BW/2 * sqrt(ln 1e6 / ln 20). The interval is the largest multiple of `sample_every` steps with a rate of at least
2 f_top * 1.25. Aliasing is then a 1e-6 effect by construction; a scenario with a deliberately slow rate must fail.

## Scenarios (tolerance in the THEN), written first

1. Each mode gives the stated list on profiles with and without channels; out of band, empty `list`, bad text are refused by name.
2. `even` with 5 points equals the old list exactly.
3. Recorded then transformed phasors equal the accumulated ones within 1 % of the peak at three frequencies (CPU and GPU), and the far-field
   power within 1 %; at a quarter of the needed rate the error exceeds 10 %.
3b. Undecimated, unquantized, in double, the recorded transform equals `PhasorBank` to 1e-9; without the H half step it fails.
3c. Radiation efficiency of the dipole scenario from the recorded surface within 1 % of the accumulated one.
4. `resonance`: on the dipole scenario the recorded frequency is within one bin of the S11 minimum, and the passes' S11 agree to 1e-6.
5. `record` is refused before the solve if 1.5 times the estimated length would be above the limit, and a run that reaches the limit ends there and says so; the
   expected size is printed, the file is streamed, and a partial file is deleted on failure.
6. Reopening a recorded run and computing a frequency gives the number the run would have given, within 1 %.
7. `--list-settings --json` lists the new keys and the text kind; a settings file round-trips.

## Implementation notes
- `record` reads `Engine::field()` at the decimated samples (order 100 to 300 per run); a gather kernel only if that is measured slow.
- The new text kind has fall-through branches to fix: `Settings::set`, `cli_json.cpp`, `drawSetting`, `sweep.cpp`, the plugin's settings parser.
- The command line's summary goes through `app::writeResults` (it omits the `solver build:` line today).
- The default mode and the View/Common placement are proposals the user has not confirmed (`docs/ux.md`).

## Not in scope: new window controls (the registry's own widgets only), checkpoints with fields (already refused), far fields in sweeps.

## Status
Built 2026-11-29 (all five modes, headless and window): `src/app/far_field.*` (resolver, dips, warning), `src/app/far_record.*` (the recording),
`FieldRecorder` (`resolveFar`, `startRecord`), the settings, the two flags. Scenarios: `tests/cpu/far_field_test.cpp`, `settings_test.cpp`,
`field_recorder_test.cpp` (some `[slow]`), `scripts/keep_fields_check.sh` section 5, `plugin/tests/test_farm_jobs.py`.
Measured on the RTX 4060 Ti (2026-11-29, TI board, 20 000 steps, 3 runs each way, alternating): `record` 89.1 s, `list` 89.0 s (median; runs 88.3 to 89.7), S11
byte-identical, 133 MB against 52 MB on disk; a file written by the MSVC build reads on the Mac. So a gather kernel for `record` has nothing to gain. Keeping field
data at all costs more: about 1220 Mcells/s against about 2100 without `--keep-fields`.
Not done: a far-field frequency
control in the window beyond the registry's widgets, checkpoints with fields (refused, as before), `--far-field-at --json`.
Proposed and not confirmed by the user: `channels` as the default, the View group and the tiers.
