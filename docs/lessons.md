# Lessons from mistakes (read before comparing solvers, changing the farm, CI or a command line)

Each entry: what went wrong, the rule it produced, and where the rule is enforced. Add one whenever a mistake costs
more than an hour; a rule with no enforcement is a wish, so say how it is checked.

## Comparing against a reference solver

1. **A control that tests nothing looked like a pass (2026-11-26).** The hand-made coupon snapshot had no `pads`, so
   `--part` silently did nothing and open, short and load agreed to 1.3e-6. *Rule:* a control must be shown to
   differ before its agreement means anything; a flag that can be ignored must say so. *Enforced:* the solver warns
   ("part R1 ignored: ... lists 0 pads", tested); `.claude/skills/fdtd-control-check` step 0.
2. **A reference number outlived the code that made it (2026-11-25 to 27).** The 25 November patch reference
   (-6.043 dB at 2.2195 GHz) was a coin toss on snapped edges, fixed by `872d69b`; for two days Windows and the Mac
   were "failing" to reproduce it. *Rule:* every reference number carries the commit, build and flags that made it,
   and is rerun on the current build before a comparison. *Enforced:* `.claude/skills/reference-comparison`.
3. **The reference was refined on one axis only (2026-11-27).** All openEMS runs had 83 mesh lines in z while x and y
   changed, so its vertical convergence was never tested; the Windows session saw the repeated 83 by reading the mesh
   line before a long run. *Rule:* vary every axis separately for each code and print per-axis counts. *Enforced:*
   `.claude/skills/reference-comparison`; `openems_case.py` (repository `/Volumes/CrucialX9/Projects/openEMS-check`) prints them.
4. **A trend claimed from one refined code (2026-11-27).** "The gap shrinks 3.0, 2.3, 2.0 %" compared our refined
   runs with an unrefined openEMS run; refining openEMS moved it up 0.96 % and the gap stayed near 3 %. *Rule:* no
   convergence statement until both codes are refined; label a one-sided trend as such. *Enforced:* `docs/trust.md`
   (statuses), review.
5. **An estimate was used without ever being checked against reality (2026-11-27).** The farm's memory check uses
   the solver's estimate (fields, materials, CPML only) with a guessed 1.5 margin. *Rule:* a number that gates
   behavior is a ledger item until measured. *Enforced:* `docs/trust.md` Established row on the memory estimates; the allocation counter is the fix.

## Farm, CLI and CI

6. **A command was only tested through its parser stub (2026-11-27).** `emfdtd-farm lock NAME --max-minutes 1 -- cmd`
   passed its tests, but `argparse` REMAINDER swallowed the options when it ran for real. *Rule:* run every new
   command once against the live system before calling it done. *Enforced:* `plugin/tests/test_farm_lock.py`
   parses a full command line; habit.
7. **Relaxing a one-at-a-time assumption exposed a second one (2026-11-27).** Two GPUs per worker were allowed
   (the scheduler already supported it) but the worker's status file held one job and showed none when either ended.
   *Rule:* when you lift a limit, search for state that assumed it. *Enforced:* a scenario with two jobs at once.
8. **A flaky test was a missing folder (2026-11-27).** The farm-client tests appended to a log in a scratch folder
   that a fresh CI runner had not created; the stand-in tool printed a shell error before its JSON. It looked random
   because test order decided whether another test had created the folder. *Rule:* tests create what they use; an
   error message shows the raw output it could not parse; a flake is a hypothesis to reproduce, not noise.
   *Enforced:* `tmpPath()` in `tests/cpu/farm_client_test.cpp`; the parse errors now quote the output.
9. **A guard was set from a wrong unit (2026-11-27).** The ctest `--timeout 300` killed the whole CPU suite, because
   one ctest test is the entire Catch2 binary. Also, jobs ran with GitHub's 360 minute default timeout, so a stuck
   build held a runner for 45 minutes. *Rule:* set a timeout on every CI job and step from the measured duration
   (about 3 times); know what a "test" is in each tool. *Enforced:* `.github/workflows/ci.yml`.
10. **A background watcher's exit was read as CI finishing (2026-11-27).** The command that started the watcher
    exited at once. *Rule:* wait on the thing itself (`gh run watch ID --exit-status` in the foreground, or check
    the run's state), never on the launcher. 
11. **A long-lived service ran old code.** The coordinator rejected a field the new client sent until it was
    restarted. *Rule:* after a protocol or schema change, restart the long-lived processes (when idle) and test
    one real submit. *Enforced (2026-12-06):* the coordinator takes a digest of its farm package at start and says
    in every status reply whether the files on disk still match; `queue` and `submit` warn when they do not
    (`solver_rev.code_digest`, `plugin/tests/features/farm_coordinator_code.feature`). Not covered: an agent run
    from a checkout ("agent source") that is older than its files; a bundle agent is judged by its revision.
12. **A blanket `git add -A` committed another agent's unfinished work (2026-11-27).** A subagent had written, but not
    compiled, a GPU memory counter in the working tree; my docs commit carried it into main and CI failed at the format
    check. *Rule:* while any agent works in the tree, stage by path (`git add docs/trust.md`), and read `git status`
    before every commit; code that was never built does not ride along with a docs change. *Enforced:* habit; CI
    caught it in 22 s because the format check runs first.
13. **A plausible mechanism was written into the ledger before it was tested (2026-11-27).** The strip-width
    explanation for the coarse-cell scatter was recorded as the "leading suspect" an hour before a single run could
    test it, and the test (a 30 um shift of the strip) refuted it. *Rule:* a suspect goes in the ledger labeled as
    untested with the test that would refute it, and is not given a name or a headline until that test has run.
    *Enforced:* `docs/trust.md` wording; review.
14. **A run that could not work was found by reading its log after 2 h 40 (2026-11-27).** `thin()` in
    `openems_case.py` (repository `/Volumes/CrucialX9/Projects/openEMS-check`) dropped the port's own mesh line when a snapped copper line lay within 0.07 mm,
    so openEMS ran 200 000 steps with the port never excited (energy exactly 0 on every line, a warning "unused primitive
    ... port_excite_1"). *Rule:* a script that builds a model checks that the model can do its job before a long run
    (the port is on the mesh), and an operator reads the first minutes of a long run's log for warnings and for a
    nonzero energy. *Enforced:* the guard `openems_guard.py` in the separate repository `/Volumes/CrucialX9/Projects/openEMS-check` (smoke run, then live checks on the console; usage in its README) and `openems_case.py` now exits before the solve if a port line is missing; `powershell`
    found it by reading the log and reported it with the evidence.
15. **Thresholds fitted to one log killed a healthy run (2026-11-27).** The run guard's instability rule was tuned
    on one healthy log (`c05`, whose excitation had ended long before) and stopped a healthy Windows run at step 18 270
    because the source was still on and the energy swings freely then. The unguarded run with identical inputs
    finished normally. *Rule:* a rule that kills a run is tested on every healthy log we have, from different cases,
    and may only act in a regime the log tells it has begun (here the end of the excitation signal); when in doubt it
    warns and does not kill. *Enforced:* a replay test of all healthy logs in `../openEMS-check`; the comparison of a guarded
    with an unguarded run on the same inputs, which is how it was found.
16. **A check that could not run reported "0 warnings" (2026-11-27).** `run-clang-tidy` did not find `clang-tidy` in
    its PATH, analyzed nothing, and the script printed a clean result after 7.5 hours in the CPU queue. It is the same
    failure as the void coupon controls (entry 1): silence read as success. *Rule:* every automated check proves it can
    fail before its pass is believed: it fails when the tool is missing or has analyzed zero files, and it runs a
    canary with a known problem that must be reported. *Enforced:* `scripts/tidy.sh` (canary and file count);
    `docs/lessons.md` entry 1 for controls.
17. **A new test that took seconds in a release build took 7 minutes under the CI sanitizers (2026-11-27).** The
    keep-fields scenario ran the full board pipeline on a real sample; with ASan and UBSan that is about 50 times
    slower, and the suite hit its 600 s limit (`main` was red for hours; and my own rapid pushes cancelled the
    runs that would have shown it). *Rule:* time every new test once under the CI preset (`build/ci`, sanitizers) before it
    is pushed; build tests on a tiny grid like the other solver scenarios (`checkpoint_test.cpp`) and leave the real-board
    run to a release CLI check; and do not push again while the CI run you are waiting for is still going
    (a new push cancels it). *Enforced:* the CI timeouts (`docs/lessons.md` 9); the habit. *Again 2026-12-14:* the
    suite crept from 473 s to a green run at 599.95 s and the next timed out at 600 (new checkpoint tests were not
    timed under the CI preset first; the 9 MiB stream test takes 5.6 s there); the ceilings were still the ones set
    when it took about 5 minutes, so they are now 3 times the measured run (1500 s; step 30 min, job 50 min).
18. **We called a 3 % gap "real" while our mesh was under-resolved where the field is singular (2026-11-28).** For a
    day the patch gap to openEMS (and the stub's) was treated as converged because shrinking `fine_cell_mm` (0.5, 0.35,
    0.25, 0.2 mm) did not move our resonance. But that setting only refines near the port; the open copper ends kept the
    coarse cell, so every "finer" run had the same coarse ends. Refining a box of 3 to 6 mm around each open end
    to 0.12 mm moved the patch from 4.5561 to 4.6731 GHz (openEMS 4.6899): the gap fell from 2.9 to 0.35 %. *Rule:*
    a convergence study refines where the field varies fastest (open ends, copper edges, gaps), checked with a dry run
    that prints the smallest cell AT those places and not only overall; a setting that does not change the result is
    first suspected of not being applied where it matters. *Enforced:* `docs/trust.md` convergence rows must name the
    cell size at the edges; the planned `refine_copper_edges` setting (docs/PLAN.md) puts the refinement in the product.


19. **A farm worker ran a day-old solver and nothing noticed (2026-11-28).** The Mac agent runs a pinned copy of the
    solver (`out/antennas/bin/emfdtd_antenna`, copied once on 27 November). It missed the lateral-growth fix and the
    new `refine_copper_edges_mm` setting, so farm jobs on the Mac used a different mesh from local runs and a job using
    the new setting failed with "setting ... is not allowed"; the worker also caches its solver's settings list, so even
    a restart is not enough if the binary is old. *Rule:* a solver says which commit it came from, and every place that
    uses one asserts it is current. *Enforced:* `emfdtd --build-info` (`cmake/BuildRev.cmake`, every run's `summary.txt`
    has `solver build:`), `scripts/solver_rev_check.py` (run by `scripts/check.sh`: the local builds and the agent's
    pinned solver, which must be clean and current), `agent doctor` (the solver must report a build), the worker's
    report to the coordinator (`queue` shows `solver REV`), and `submit` refusing a job pinned to a stale or
    non-reporting device unless `--allow-old-solver`.

20. **A label in a scratch tool became a fact in the ledger (2026-11-29).** A dump tool printed `ANTENNA` for a guessed bounding box;
    for two days the notes called that copper "the meander" of the antenna and tested its width, its connectivity and a 0.1 mm box over it. It is the chip's
    balun line, floating in the model, a few mm from the real antenna. *Rule:* before testing a feature, plot the copper and the port, and confirm what
    the feature is from the vendor's schematic or net; a scan that counts pieces of X is checked by removing X (our piece count still listed a pad that was not X).
    *Enforced:* habit; the picture goes into the run folder with the test, and since 2026-12-02 `scripts/series/series.py gate` draws it for every series (`gate/model.svg`: copper per layer, the port, every refinement box, every bridge; `scripts/series/picture.py`).
21. **Two spreads were compared with two different formulas (2026-11-29).** 0.57 % was a population std and 1.23 % a sample std; with one
    formula the ratio is 2.0 and borderline at 8 against 8 points. *Rule:* one named estimator per comparison, computed by the same code in
    the same run, and the sample sizes stated with the ratio needed to call it a difference. *Enforced:* `out/validation/*/RULE.md` written before the runs; `scripts/series/lib.py` `spread` is the one estimator the harness offers.
22. **Every exit-2 refusal of the command line was silent (2026-11-29).** `fail()` in `main.cpp` wrote its message only with `--json`;
    the text user saw nothing but the exit code, and a manual run that printed `rc=2` alone was read as a correct refusal. *Rule:* a test of a refusal checks the
    message, not only the code, and is run in text and in JSON. *Enforced:* `scripts/keep_fields_check.sh` (messages of three refusals).
23. **A parameter named `far` broke the Windows build (2026-11-29).** `<windows.h>` (through `core/resources.hpp`) defines `far` and
    `near` as empty macros; `printFar(... & far)` compiled on the Mac and on CI, and the PC build failed a commit later. *Rule:* a file that includes
    `core/resources.hpp` does not name anything `far` or `near`; before a commit that changes such a file goes to the PC, compile it with `-Dfar= -Dnear=`
    (it reproduces the MSVC error at the same line). *Enforced:* the `windows` job of CI (2026-12-02: MSVC as on the PC, warnings are errors, the CPU suite); its first run found a narrowing warning in the mesher that the PC would have met next.
24. **A threshold meant for sorting decided the physics (2026-11-29).** Gerbers have no nets, so the import kept a via only inside copper above 400 mm2 on
    both outer layers: 58 of 337. A 138 mm2 ground plate beside the antenna lost its 24 vias and floated, a resonator, for six days, in
    our runs and in openEMS's (same snapshot), and the second resonance it made was studied as a mesh effect. TI's measured curve, in our own notes, has no
    such resonance. *Rule:* a via joins whatever copper it lands in, so it needs no sorting; an import reports every hole it drops and every large
    piece of copper that ends up joined to nothing; two solvers that share an input do not check it. *Enforced:* since `e2ada83` (2026-11-30): the sanity checks (`CHECK floating` names large copper joined to nothing near a port, docs/sanity-checks.md) and the import keeps every hole that joins two layers as a via (the old rule only as `"keep"`), and counts by reason, and prints, every hole it drops. (This line said "not yet" until 2026-12-02, two days after it was built.) A rule about "supported" must name what follows for every verdict: ours said the openEMS
    numbers are void "if supported", so the corrected model needed its own reason (the 58-via case files, counted) before that was written down.
25. **A KiCad check that passed had not been shown to fail, and two checks were not run (2026-11-29).** The coupon's DRC gave 0 violations, but with the pin on
    the ground net it still named only side effects; ERC and the board-against-schematic comparison, which name the fault, had not been run because there was no
    schematic. *Rule:* a generated board has a schematic, and ERC, DRC and parity each catch a planted fault before their pass is believed. *Enforced:*
    `out/patch-coupon/kicad_checks.py` (to move into the coupon's selftest).
26. **A comparison that shares its method checks nothing (2026-11-30).** The mesh side of a copper check was first built from the connectivity of *pieces of the board*, so it agreed with itself: at 42
    cells per wavelength it said a plate was bridged to ground that the conductor graph says it is not. An independent script (its own walk, its own point-in-polygon, no shared code) over five
    models found that, a mislabeled shape, and breaks the check missed (a thin trace whose every node is shared with other copper). Then the first version of the script was itself too weak: it confirmed what was reported
    and never asked what was missing, and it took its pieces of the board from the code under test; a second version does both. *Rule:* a
    check of a result is written separately from the code it checks and run on the real boards before the check is believed; a "caught" mutation counts only if the unmutated tests pass before and after, and a
    mutation that cannot be applied fails loudly. *Enforced:* `scripts/mutate.py` (promoted 2026-12-02; the unmutated tests must pass before and after, a mutation that does not apply refuses the batch, and its first batch carried a control that must survive). The independent cross-check is `scripts/crosscheck_copper.py` (promoted the same day; the solver writes its input with `--mesh-edges` and lists every finding with `check_lines_per_kind=0`; it reproduced the night's numbers on the TI board).
27. **Silence was never tested (2026-11-30).** The copper checks said "silence means checked and clean". They started from the edges the mesh has, so 33 of 78 long traces of a real board, which had none, were silent (all more than 30 mm from its antenna, which the first report of it did not say); and they
    called copper reached if the ground reached it, so the cut feed of an inverted F, the fault they were asked for, was silent. 27 scenarios, 40 mutations and an independent cross-check had passed: all of them started from the same
    edges. *Rule:* for every "nothing to report", plant the fault in a real board and watch it being reported, before saying that silence means anything; write the expectation first, and check that the board is what it is
    thought to be (the one chosen had its antenna removed). *Enforced:* scenarios for both, and the planted faults P0 to P4 in `out/validation/sanity/EXPECTED.md`.
28. **A known pitfall of the shell was used again an hour later (2026-11-30).** In zsh, `cmd 2>&1 >/dev/null | grep '^X'` sends both streams to the pipe; a line is glued to another and `^` misses it. It was noticed, and then the same
    redirect measured "must be silent", which read 0 on a board that printed a false alarm, and was reported as a pass twice. *Rule:* output that decides something goes to a file first (`cmd >out 2>err`), and a count of 0 is
    believed only where the same command has been seen to count 1. *Enforced:* not yet.

29. **Agreement of an unsettled method with itself was reported as accuracy (2026-11-30).** The coupon's pole ratio was quoted as 1.1407 with 0.02 % agreement over four feeds and pushed. It was a rational fit of order 3; raising the
    order, as the tool's own text says to, moves every feed together to 1.1415 (0.07 %), where it stays. *Rule:* a number from a fit is quoted only with its value at the next orders and on another band; agreement between cases says nothing
    about a bias they share. And a rule's "as before" (here: "order 4, the order used for the 0.02 %") is looked up, not remembered. *Enforced:* the coupon rule's second amendment and `verdict.py`, which refuses a run whose orders 10 to 12 differ; `boards/patch-coupon/poles.py` raises the order until the poles stop and prints no result if they never do (its selftest shows order 3 to be wrong on data with known poles).
30. **A report that stops counting was read as a whole one (2026-11-30).** The DRC gate called a board clean when the port's nets were not among the findings. `kicad-cli` lists at most 199 of a kind and 499 missing connections, silently,
    so on an unrouted board the port's own could be left out. Every planted fault was a single one, so all passed; it was found because two unrelated boards both showed exactly 199. *Rule:* absence from a list is evidence only if the list is
    known to be whole; a repeated round-looking count is a limit until shown otherwise. *Enforced:* `drc_gate_test.cpp`, one below and at each limit. The same held for our own bridge notes (three shown of up to 191): the mesh report lists them all (`mesh.bridges`, 2026-12-02), and the full list found the strip-250 bridge in two port-box meshes where it ranked 4th and 48th.
31. **Sixteen runs that did not vary what they were meant to (2026-11-30).** The coupon's mesh series was judged USABLE and reported, and only then read: the refinement boxes act per axis (`src/board/voxelize.cpp`), so four strips along the
    patch's edges had covered the whole patch at 0.12 mm in every run, `fine_cell_mm` changed nothing, and the substrate had 3 cells throughout; only the rim and the air changed. Cost: 53 minutes on two GPUs and a verdict that had to be
    taken back. The old rule (vary every axis separately, entry 1) was known and not applied, because the settings' names were trusted. *Rule:* before a series, read the real grid lines of every run where the question is (cell in x, in y, in z)
    and refuse a run whose grid is not as meant; a setting that changes no line is not an axis. And a series of refinements is judged by its last steps, not by a standard deviation. *Enforced:* `out/validation/coupon-mesh/grid.py` (proof before
    submitting, cells compared after the run) and its selftest, which feeds it a grid that does not change; the same audit, run over older claims the same evening, found the flaw under a pushed one (0.008 % over eight meshes), a wrong cell count beside it, and antenna cells that were not fixed in the TI sweeps: after finding one, search the older claims for the same mistake; `.claude/skills/reference-comparison` rule 2 (updated). Since 2026-12-02 the solver reports its grid where the question is (`mesh` in the dry-run JSON, `mesh.json` in each run), `scripts/mesh_compare.py` compares two, and `scripts/series/series.py` gates a series on it and refuses a run whose grid lines differ from the gate's.
32. **Runs that stopped too early at a rate that depended on the mesh (2026-11-30).** The stop was judged over the last 200 steps: 20 to 95 ps, a fraction of the 410 ps period, so a run ended in a lull of the ring-down, and a finer
    mesh (shorter steps) in a shorter one. At the default 0.001 the coupon's pole ratio was off by 0.02 to 0.08 %, which is what the meshes were compared for. It was found only because one run did not fit its neighbors. *Rule:* a criterion in time is given
    in time, in units of the physics (periods), never in steps; a truncated record is a warning, not a number. *Enforced:* `src/sim/ring_down.hpp` with `ring_down_test.cpp` and `run_end_test.cpp`; every summary has an `ended:` line or a warning, and `complete` in the JSON is null where neither is there.
33. **Said "never tested" without searching for the test (2026-11-30).** The user was told three times that the stop rule had not been tried on TI. The ledger had it: three meshes at 1e-5 two days before, on the older model, and they spoke against the hypothesis. A reviewer
    found it by reading the file being edited. *Rule:* "untested" is a claim like any other: search `docs/trust.md`, `docs/PLAN.md` and the run folders for the setting's value before writing it. *Enforced:* since 2026-12-02 `scripts/series/index.py find WORDS` searches every series (RULE, verdict, report) and the paragraphs of docs/PLAN.md, trust.md, lessons.md and CHANGELOG.md in one command; the index seals the results of a series without a verdict.
34. **The same mistake in the fix of a fix (2026-11-30).** Four reviews of one change; the second and third each found a serious defect that the previous round of fixes had put in (a recording's limit that capped runs which record nothing). Each fix had a test for what it
    was meant to do and none for what it must leave alone. *Rule:* a fix that adds a condition gets a scenario where the condition must do nothing, end to end and not only on the function. *Enforced:* `scripts/keep_fields_check.sh` (a 1 MB limit on a run that records nothing gives the same S11, to the byte).

35. **A sensitivity pair varied the laminate of a model that had no antenna (2026-12-02).** Two runs of a real board at er 4.2 and 4.5 were planned, gated
    on identical grids and run; both showed |S11| within 0.1 dB of total reflection. The board file holds only the chip antenna's pads (its radiator is the
    maker's, inside), and the earlier chip-model runs of that board had never shown an antenna either; the rule assumed it was there. The new check then
    found a second fault behind it: the footprints' paste openings (no number, no net) were read as pads, so every 0402 part had four, its value was not
    modelled and it stood open, among them the 0 ohm link and both 1 pF capacitors of the antenna feed. *Rule:* before a series varies a quantity, one run
    (or a stored one) must show the effect it varies (here a resonance); a part the model leaves open is said, not silent. *Enforced:* `WARNING: CHECK
    antenna not in the model` before a run and `check: no resonance in the sweep` after it (docs/sanity-checks.md; scenarios, 4 of 4 mutations caught,
    replayed on 1715 stored runs); the snapshot reader drops openings that are not pads (scenario). Since 2026-12-06 the series harness's gate
    refuses a spec without `BASELINE` (a stored run that shows a resonance and ran to its end) or a `NO_BASELINE` reason, and a run whose dry run
    says the antenna is not in the model (`scripts/series/series.py`, `baseline_problem` and `run_problems`, planted cases in its selftest).
36. **Three runs that could not finish, found after six hours of farm time (2026-12-05).** A low-band control moved
    the sweep's bottom from 0.5 to 0.05 GHz on a fine mesh. The stop rule judges the decay over three periods of the
    slowest signal (here 0.025 GHz: 120 ns, 3 M steps at 0.04 ps), so with the 1 M step limit every run was cut
    short with the level at "1 of its peak": the window still held the pulse itself, whatever the signal did. The
    dry runs had said so, as an estimate equal to the cap ("~1000000 steps"), and the farm's workers cap a job at
    1 M steps anyway, so raising `max_steps` was refused at submit. *Rule:* before a long run, compare the dry run's
    estimate with `max_steps` and with the farm's step ceiling (docs/farm.md, worker ceilings); an estimate equal to
    either means the run cannot end by itself. Lowering the sweep's bottom lengthens every run by about
    3 / (0.5 f_min). *Enforced:* since 2026-12-06 `submit` does not send a job whose stop rule cannot be met within
    `max_steps` (the floor max(pulse, 3 periods of the slowest signal) from its own dry run, `estimate.cannot_end`;
    not the step estimate, which runs 2.7 times high), unless the job sets `max_steps` itself
    (`plugin/tests/features/farm_step_cap.feature`). A job with an estimate over every ceiling now runs and pauses,
    so series need no `--no-estimate`. Still habit: a job sent with `--no-estimate`, and a local run.
37. **A "DC" control read through a lossy line measured the line (2026-12-05).** A 50 ohm load at the end of a 28 mm
    line was read at 0.05 GHz to get its DC value (55.3 ohm on the fine grid, 51.4 on the old one), and a verdict, a
    ledger row and a budget note were written on those numbers ("the excess is ~+5 ohm; the 57.8 is ~55 at DC plus a
    frequency-dependent part"). The model's dielectric loss is one conductivity set at the band centre, so the line
    leaks the same ~0.8 mS at 0.05 GHz as at 0.5 GHz, in parallel with the load; with the line cut to 2.3 mm the load
    reads 57.5. The OPEN of the same runs had shown the leak (Re Y / Im Y 0.087 at 0.5 GHz) and was not read. Cost:
    several hours of farm time and four records to correct. *Rule:* a control for a lumped element sits at the
    element (a few cells of track, no line); before reading a low-band number through a line, read the OPEN of the
    same run for the line's leak. *Enforced:* habit, and docs/trust.md now states the loss model. Since 2026-12-07
    a run with a lossy dielectric whose f0/f at either sweep end is outside 0.8 to 1.25 gets a note that the
    loss is exact only at f0, with both end ratios (`board::dielectricLossNote`, scenarios in
    `tests/cpu/dielectric_loss_note_test.cpp`).
38. **A connectivity check that picked its own plane read the ground (2026-12-05).** To test whether some of a
    fitted resistor's strips were dead (an end node not joined to its pad), a script took "the plane where the most
    strip ends touch copper" instead of the part's own layer. That plane was the solid B.Cu ground, where every node
    is copper, so it printed "23 of 23 connected" and the mechanism was written down as refuted in three records. On
    R2's own F.Cu plane 3 of 22 strips are dead (the pad is a rounded rectangle; the strips span its bounding box)
    and 50 * 22 / 19 = 57.9 predicts the 57.5 read; a day of series then chased "the element type" and "the cell".
    The tell was there: the script counted 23 strips where the solver said 22, and nobody asked which plane it read.
    *Rule:* a check that searches for the case where it passes checks nothing; take the plane, layer or index from
    the object under test (the edges file's `#layer` line), and print it beside the verdict; a "connected" test is a
    flood fill from the pad, not "touches some conductor". When a check's count differs from the solver's, find out
    why before reading its verdict. *Enforced:* since 1729a93 the voxelizer itself tests each part strip by a flood
    fill on the part's own plane and says how many were left out (`CHECK part strips`,
    `tests/cpu/part_strips_test.cpp`); for other scratch checks, habit.
39. **`std::polar` with a negative magnitude, and a test that solved once per check (2026-12-05).** The part-tolerance
    estimate summed the source's phasor as `std::polar(weight * v, angle)`; the pulse `v` is negative half the time,
    `std::polar` needs a magnitude of zero or more, and libc++ returns NaN for a negative one, so every estimate was
    NaN. The summary then printed it as numbers: `std::max` drops a NaN and every comparison with it is false, so the
    line read "-200 dB, best match at the sweep's first frequency, |dS11| up to 0". Finding it took an end-to-end run
    and a slow scenario that held this Mac's shared CPU queue for an hour, because the scenario's four solves sat in
    a WHEN that Catch2 runs again for every THEN. *Rule:* a phasor of a signed signal is `v * std::polar(1.0, angle)`
    (the phasor bank's form); a line made from a computed number checks that the number is finite and says "not
    computed" when it is not; expensive work in a scenario is made once (a function-local static) and read by each
    THEN. *Enforced:* the "not finite" scenario in `tests/cpu/part_sensitivity_test.cpp`; `cornerRuns()` there; habit
    for `std::polar`.
40. **Unpinned jobs without an estimate went to a device ten times slower (2026-12-06).** The READY coupon series
    was sent with `--no-estimate` (so a job over a worker's ceiling pauses there instead of being kept off it) and
    unpinned. Without an estimate the scheduler gave a job the fastest *idle* device, so while the RTX was busy the
    first job to find the Radeon idle (M8, small: about 2.6 h) went there, and the seven larger ones still queued
    (up to 24 M cells: about a day each on the Radeon, then tied to it by their checkpoints) would have followed.
    They were cancelled and sent again pinned to the RTX before any started; M8 stayed. The soonest-finish rule of
    the day before covered only jobs with an estimate, and its documentation said `--no-estimate` "gives a job the
    old rule" as if that were harmless. *Rule:* a placement rule is checked for the jobs it does not cover too; a
    solve with nothing to weigh waits for a much faster device rather than gamble. *Enforced:* the scheduler keeps a
    solve without an estimate off an idle device more than `serve --max-slowdown` times (default 4) slower than one
    it may use, with the reason and the two ways out (dry runs and task jobs are exempt); a busy device frees at its
    worker's time ceiling at the latest (`plugin/tests/features/farm_placement.feature`). Since the same day a job
    with an estimate over every ceiling runs to its checkpoint and pauses when it can, so long series need no
    `--no-estimate` (`farm_checkpoint.feature`).
41. **Two coordinator restarts failed a coupon run (2026-12-06).** Deploying farm fixes, I restarted the coordinator
    twice, each time right after the running RTX job wrote a checkpoint, trusting `docs/farm.md`: "a job that has
    a checkpoint waits for its worker and continues from the last checkpoint". The second restart failed it
    ("worker disconnected; gave up after 2 attempts") and dropped its checkpoint: on stop, the coordinator's own
    closing connections went through the lost-worker path, which charged the job an attempt each time, and at the
    limit failed it. A scenario pinned that rule ("a job that has used all its attempts fails when the
    coordinator restarts"), written for jobs that start over; nobody had asked what it does to a job that
    continues from a checkpoint. About an hour of RTX time is run again. *Rule:* before relying on a documented
    promise in a live operation, find the scenario that proves it under the same conditions (here: more than one
    restart); a limit meant for crash loops must not count what is not the job's failure. *Enforced:* a stopping
    coordinator does not treat its closing connections as lost workers, and `restore` does not charge a restart
    to a job that holds a checkpoint (`farm_checkpoint.feature`: a job survives three restarts and finishes);
    a job without a checkpoint still counts the attempt (`farm_restart.feature`).
42. **A 0 ohm part in a measured path spent a whole error budget (2026-12-06).** A calibration coupon had an 0402
    0 ohm jumper in the path its S11 was measured and de-embedded through. The model joins a 0 ohm part's pads with
    a flat short, and the notes said only "its series inductance is not modelled": no size, no remedy, so it was
    read past. An unknown 0.1 to 0.3 nH of series L (a guess: no published inductance of a jumper was found) moved the
    de-embedded |S11| by up to 0.13 near a resonance, about 3 times what the same reactance in series with a matched
    port gives, and the only fix was a copper change (a trace in the part's place). *Rule:* a part the model
    simplifies inside a calibrated or measured path is sized at the run's frequency before the path is trusted, and
    the remedy is decided then (copper, BOM, bench), not after the measurement. *Enforced:* the `CHECK part
    tolerance` line of every 0 ohm part read from its value now gives the package (from its pad spacing), an
    assumed L range from `data/part_tolerances.json` (`zero_ohm`), its reactance, the matched-port |S11| change
    and the warning that a resonance multiplies it, the remedies and the `--part REF=l..n` command; it is a WARNING
    by the same impedance rule as any part and comes first (`tests/cpu/tolerance_test.cpp`, "A 0 ohm part says
    how large its unmodelled series inductance may be and how to fix it"). The range is assumed: its upper ends
    are a thick-film resistor's typical series L (KOA), a proxy, until a jumper's own L is measured or published.
43. **A plugin change merged after macOS tests only, and CI went red on Linux (2026-12-07).** The farm agent read a
    process's command line with `ps -o command=`; Linux's procps cuts that to `$COLUMNS` when it is set (80 on the
    GitHub runner), macOS's ps does not, so a scenario passed here and failed in CI, and the same cut could keep a
    real Linux agent from recognising its worker behind a long path. The merge check had run the plugin suite on
    macOS only. *Rule:* a change under `plugin/` also runs the plugin suite in a Linux container before it merges
    (`scripts/plugin_linux_check.sh`: python:3.9, CI's packages, `COLUMNS=80`, a runner-length `--basetemp`); only failures
    already recorded in PLAN may remain. *Enforced:* by the fix (`ps -ww`) and its scenario, which sets
    `COLUMNS=40`; the container run itself is a written rule and a script (CLAUDE.md, PLAN, here), not run by `scripts/check.sh`.
44. **A test stopped the real farm agent (2026-12-07).** The plugin's agent tests stop "the agent" in their cleanup
    after every scenario. A scenario that set no farm folder of its own, run by hand (`pytest
    tests/test_farm_agent.py`, the real HOME) instead of through `check.sh` (which gives pytest a clean HOME),
    acted on the real farm folder and stopped mac-m1's agent; it sat offline about 46 minutes until a coordinator
    restart showed it missing. *Rule:* no test may reach the machine's real farm folder or home, however pytest is
    started. *Enforced:* an autouse fixture in `plugin/tests/conftest.py` gives every test its own
    EMFDTD_FARM_HOME and HOME; the agent tests' cleanup asserts the farm folder is not the real one before it stops
    anything; a scenario checks that a test which chooses no folders still lands in its own temporary folder (it
    fails on the old harness).

45. **Four slab-copper runs were void, and nothing stopped them (2026-12-08).** A known-answer test compared slab
    copper with sheet copper on a two-length line. The line snapshots carried no copper thickness, so
    `copper_model=slab` left every layer a sheet: the four "slab" runs were the sheet model under another name, their
    files bit-identical to the sheet runs, and the series lost the runs and a turn of the night before they were redone
    with a thickness. The solver did say so, in an ordinary note among dozens ("copper layer F.Cu has no thickness ...
    so it is a sheet in the slab model"). *Rule:* a setting the solver cannot honor is a WARNING, never a plain note,
    and a warning that means the model is not the one asked for is refused by `submit --strict`. *Enforced for slab
    copper only;* still plain notes, open: a fab profile for another layer count ("its values are not applied"),
    a `dielN_*` setting for a dielectric the board lacks ("... ignored"), and an unknown saved setting. *Enforced:* the
    note now starts with `WARNING:` and says how to give the thickness (`tests/cpu/board_test.cpp`, the slab model
    asked for on a layer with no thickness); the farm preflight's strict list names it ("copper asked for as a slab
    that stays a sheet", `plugin/tests/features/farm_preflight.feature`, on a real dry run of the clean test board).

46. **A shell script "portable" from macOS took four round trips to pass on Windows (2026-12-11 to 12-12).** The farm
    bundle script and the keep-fields check had only run on macOS and Linux; under Git Bash on the Windows box each
    PC run found one more fault, a few hours in all: (1) MSYS turns `/c/...` into `C:\...` only when the path is a
    whole argument, never inside `python -c` code, so Python could not find the folder; (2) the Windows solver and
    Python print CRLF, and `$(...)` strips only the LF, so equal values compared unequal; (3) a stdlib check missed
    the `DLLs` folder that holds Windows' `.pyd` modules; (4) Git for Windows' GNU grep 3.0 aborts (exit 134) on
    `grep -i -F`. Meanwhile ctest could not start any `.sh` test on Windows (BAD_COMMAND), so nothing had ever
    caught these. *Rule:* a shell script meant for Windows is run there, under Git Bash, before it is called
    portable, and is written against the four faults above (`cygpath -m` for paths handed to native programs, `tr -d
    '\r'` on captured output, lowering with `tr` instead of `grep -i`, no assumption about where the stdlib lives);
    on Windows, never a bare `sh`, `bash` or `python3` (the WSL launcher and Store stubs answer to those names).
    *Enforced:* partly. ctest on Windows runs the three solver scripts through Git's `bin/sh.exe` with the Python in
    `PYTHON` (`tests/CMakeLists.txt`, `fdtd_sh_test`; disabled, not failed, without them), so a PC build configured
    with `-DPython3_EXECUTABLE` runs them; `scripts/package_farm_agent.sh` is checked only by hand on the PC, and the
    list of faults is a written rule.

47. **A memory fix proved on the Mac made checkpoints 20 times slower on the PC (2026-12-13).** Streaming a
    checkpoint to the file (17a3fee) cut its host memory as predicted, and the Mac, with the separate-GPU path
    forced, showed the same write time as before (1.1 GB in 4.4 s against 4.3 s). On the PC's RTX the same code
    wrote 6.07 GB in 606 s instead of 30.5 s, stalling the run for ten minutes: the checksum now read the mapped
    staging buffer byte by byte, and on NVIDIA the first host-visible coherent memory type, the one the staging
    buffer gets, is write-combined and uncached for the CPU (about 10 MB/s read that way); before, one `memcpy`
    copied it into ordinary memory first. Forcing the staged path on the Mac changes which buffers exist, not what
    kind of memory they are: Apple's host-visible memory is always cached. The slowdown was caught only because the
    job's log prints each checkpoint's write time. *Rule:* the separate-GPU path forced on the Mac is
    not evidence for a discrete GPU's host-side speed or memory: a change to how host code reads or writes mapped
    GPU memory is timed on the PC before it is called done, and host code never runs a byte-wise loop over mapped
    memory (copy it out in blocks first). *Enforced:* partly. The checkpoint save copies through a 4 MiB buffer
    (`src/app/checkpoint.cpp`, `kStreamChunk`; `tests/cpu/checkpoint_file_test.cpp` checks the file is unchanged
    across chunk boundaries, not the speed), and a PC build request now asks for the checkpoint write rate of a
    GPU run (`checkpoint: step N written (MB, s)`); the speed itself has no automatic check. *Again 2026-12-14:*
    the GPU setup packed each node's material word with `|=` straight into the staging copy, a read per axis per
    node: 26 s of the PC's 92 s setup on 89 M cells, none on the Mac. Found with timestamps on the PC (lesson 48),
    fixed by writing each word once (`src/fdtd_vk/gpu_solver.cpp`). Look for a compound assignment (`|=`, `+=`)
    or any read through `Buffer::as<T>()` of a staged buffer, not only for byte loops.

48. **A speed fix was predicted from reading code, and it saved a third of what was predicted (2026-12-14).** The PC
    spent 92 s before the first step of an 89 M-cell run (the Mac 10 s on 46.5 M). Reading the GPU setup found an
    uncached read-back; the prediction was 15 to 30 s left, and the PC measured 67 s: the read-back was real but
    only 26 s of the 92. One round of timestamps at each phase of the setup, on the PC, then found the rest in an
    hour: the CPU solver built its coefficients three times (12, 12 and 41 s), the last slowed under MSVC by
    building a hash set of the forced edges and a lookup per edge, none of which reading the GPU constructor could
    show. Both fixes together: 13 s instead of 94 s. *Rule:* before predicting what a speed fix gains, time the
    phases on the machine that is slow (a profiling-only build with timestamps at each step is cheap); a per-cell
    rate from another machine says where to look, not what the fix will save. *Enforced:* no; the habit, and the
    private profiling notes keep the timestamp patch to reuse.

49. **A fixed workgroup count hid a 4.8x cliff on the Mac and twice decided a comparison wrongly (2026-12-15).**
    The step kernel always dispatched 8192 workgroups, and every speed figure and A/B since the first kernel was
    measured at that one setting. Real runs on neighboring grids then differed by up to 4.8x on the Mac: with six
    streams in flight, arrays whose distance in GPU memory sat near a multiple of 1 MiB collided, and how much
    depended on the dispatch size. The same fixed setting first made a fused H+E kernel look 1.01x on the RTX
    (dropped), where at one invocation per node it is 0.68x; and the first fix tried, a larger fixed count
    (131072), was 21 to 33 % slower on a small board, caught only because the advisor asked for small grids.
    *Rule:* a tuning parameter is not a constant of a comparison. Before calling a kernel faster or slower, measure
    each at its own dispatch size, on several grid sizes (small boards as well as large) and shapes, not one; and a
    speed figure from the Mac is quoted with its grid. *Enforced:* partly. The step kernel now sizes each phase to
    its elements (`core::dispatchGroups`, `tests/cpu/dispatch_test.cpp`), so there is no hidden constant left in
    it; comparisons across sizes and shapes are a habit, not a check.

50. **The build did not recompile a shader when a file it includes changed, and two measurements were void
    (2026-12-16).** `cmake/Spirv.cmake` made each `.spv` depend on its `.comp` file only. A prototype that kept its
    kernel body in an included file rebuilt the C++ side after each edit and kept the old `.spv`, so the first
    "opaque index" and "no fold calls" results of the CPML-fold work measured the unchanged shader and had to be
    redone. The same gap applied to production: an edit of `src/shared/fdtd_params.h`, the parameter block the
    C++ and every shader share, would have run new host code against old shaders. *Rule:* after editing a file that
    a shader includes, confirm the shader recompiled (the build log names it, or the `.spv` changed) before
    measuring. *Enforced:* yes, for the cause. glslc writes a depfile (`-MD -MF`, `DEPFILE` in `Spirv.cmake`), so
    an include edit now recompiles every shader that uses it; checked on a fresh build (8 compiles), an unchanged
    rebuild (0) and a touch of the shared header (6), with every `.spv` byte-identical to the old build (42d17e6).

51. **The machine's CPU lock let a later job go first, and its liveness check could break mutual exclusion
    (2026-12-20).** A job queued after another got the slot first, and the lock kept no record of why. Reproducing
    it in a private lock folder found two faults. The dead-owner check compared the text of `ps -o lstart=`, which
    depends on the caller's time zone and language, so one caller with another `TZ` or `LC_ALL` would take every
    live job for dead and delete its ticket or its slot. And a waiter whose ticket was deleted, or that had already
    passed the queue check and was waiting for the slot, could be overtaken by a younger job. The second fault was
    only found when the new self-test case failed against the fix's first draft. *Rule:* a shared lock compares
    process identity in a canonical form (`LC_ALL=C TZ=UTC`), counts an unreadable owner as alive (waiting a
    second is harmless; taking a live holder's lock is not), and logs every grant and cleanup. A shell script that
    other processes are running is replaced by writing a new file and renaming it over the old one, never edited
    in place (`sh` reads a script as it runs). *Enforced:* `scripts/with_cpu_lock_selftest.sh` (in `check.sh`) has
    a case for another time zone and language, a removed ticket, and the old and new scripts sharing one queue in
    both orders (`tests/data/with_cpu_lock_v1.sh`); the atomic replacement is in CLAUDE.md, not a check.

52. **A timing called "fields on" recorded no fields, and a prototype was declared useless from it (2026-12-21).**
    A headless run records fields only with `--keep-fields`; `--set save_fields=off` changes only what a recording
    run keeps. The harness compared `save_fields` on and off, saw no difference on either machine, and the report
    said field recording cost nothing and the deferred-accumulate prototype gained nothing. With `--keep-fields`
    the RTX was 33 to 64 % slower with recording, and the prototype 1.08 to 2.25 times faster. The same harness also
    took `sample_every` for the steps per submission, which the solver caps at `min(sample_every, 5e7/nodes, 64)`.
    *Rule:* before a timing is credited to a feature, show that the feature ran in that run (here: field files in
    the run folder, or the run summary's fields line), and read how the knob being swept reaches the code. *Enforced:*
    not by a tool; `out/submit-20261221/NOTES.md` keeps the withdrawn claim and the correction side by side.
53. **WindowServer was killed by its watchdog, the login session went with it, and a farm job was lost; the first
    diagnosis cleared our own code on evidence that could not clear it (2026-12-22).** Another project's GPU test sent
    about 270,000 solver steps in one Metal command buffer; WindowServer got no GPU time for 40 s and its watchdog
    killed it, which logged the Mac out. The farm coordinator, started from a terminal, ended with the session; every
    worker's session ended, and the PC killed the solve it was running (a worker never leaves an orphan), so a job
    that had run one minute started again from step 0 after the restart. Memory was tight at the time (a swap file
    created 31 s before) but nothing showed it was the cause. The first diagnosis said our window could not be
    involved because no `emfdtd` process was in the stackshot: a stackshot lists only what is alive at that moment,
    and our windows had exited four minutes before, minutes after the first runs of new native window code. The
    cause was found from the process that held the GPU lock (its owner said so; the stackshot then showed its
    thread blocked for 43 s). *Rule:* after a WindowServer or GPU hang, name who held the GPU lock and what each
    candidate did in the minutes before; absence from a stackshot clears nothing. Start long-lived services (the
    coordinator) detached from the login session. Heavy jobs take the memory guard as well as a lock: the locks
    decide when a job starts and how many cores it gets, never how much memory it takes. *Enforced:* the memory
    guard is code (`plugin/src/emfdtd_plugin/farm/memguard.py`: the worker, the scheduler, `emfdtd-farm lock` and
    `guard`, `scripts/check.sh` and `scripts/tidy.sh`; `plugin/tests/features/farm_memory_pressure.feature`); our own
    GPU submits stay short by design (CLAUDE.md, Performance); starting the coordinator detached is in `docs/farm.md`
    ("Restarting the coordinator"), not enforced by a tool.
54. **The memory guard's own tests crashed the plugin suite on the first real memory event, and the guard missed
    events it was built on (2026-12-24).** `memguard.Watch` armed a real libdispatch memory-pressure source through
    ctypes and kept its handler only as long as the Watch lived. The farm tests start workers in the pytest process,
    and each one armed a source that outlived its handler. The first time the machine's level changed (a simulated
    warn), libdispatch called freed memory and pytest died with SIGSEGV inside `scripts/check.sh` (crash report:
    libffi `ffi_closure_SYSV_inner` from `_dispatch_source_invoke`). Every scenario had passed, because they all fed
    the levels in. The same held tests showed that macOS delivers these events to selected processes only: a small
    listener got none in two of three 30 s holds, although the sysctl level changed. *Rule:* a callback handed to
    the operating system through ctypes lives for the whole process (one trampoline, never freed, finding its object
    by a token), and stopping cancels the source. Tests never arm a real OS source. An OS event that is not
    promised to every listener gets a read of the state behind it. Before a guard is called working, show a real
    event reaching it. *Enforced:* `plugin/tests/conftest.py` fails any test that arms a real source; `Watch.start()`
    arms none while `EMFDTD_MEMORY_PRESSURE` is set (which the tests set for every process they start); the
    scenarios "A stopped watch passes nothing on..." and "On macOS a level change whose event never arrives...";
    the measurements are in `docs/farm.md` ("Memory pressure").

55. **Deleting finished worktrees broke the pinned farm solver, and every older pinned copy had been reading main's
    live shaders (2026-12-24).** The re-pin procedure copied a built binary to `out/antennas/bin/emfdtd_<rev>`. A copy
    is not self-contained: `core::resourceDir` falls back to the data and shader folders baked in at configure time
    when `<bin>/../share/emfdtd` does not exist. The Mac's pinned solver had been built in `out/wt/cpml-fold`; removing
    that worktree (clean, merged, "no longer needed") made it fail at start ("cannot open .../radio_profiles.json"), with
    three other copies. Worse and silent: the other 30 copies read main's `build/release/shaders`, so each ran whatever
    main was last built with. After main was built with the CPML fold, an old binary would have paired pre-fold host
    code with the fold shader. Three background agents caught it within minutes; no old copy was running when it was checked, and the lanes used a matching binary (not proven for the minutes before the check).
    *Rule:* a pinned or reference binary is an installed prefix from a clean build at its commit
    (`cmake --install ... --prefix out/antennas/rel/emfdtd_<rev>`), never a bare copy. Before deleting a worktree, check
    whether any binary's baked-in paths point into it (`strings BIN | grep /shaders`). *Enforced:* `docs/farm.md` and
    `CLAUDE.md` give the install step; `out/antennas/share/emfdtd/{data,shaders}` exist and are empty, so every flat copy
    in `out/antennas/bin/` refuses to start instead of loading foreign shaders (README there).

56. **A farm job paused at its time ceiling and sat for 17 hours, because my watcher could never fire
    (2026-12-24).** The end-to-end speed benchmark went to the RTX with a 45-minute worker ceiling, and the wait was
    `tail -F audit.log | grep JOB | grep -m1 'job_done|job_paused|...'` in the background. The job paused at 18:57;
    the last grep matched and exited, but the first grep only learns its reader is gone when it next writes, and no
    later line for that job ever came, so the pipeline (and the notification) never ended. It was found the next
    day by the advisor asking why a 2-hour job had not reported. *Rule:* wait for a farm job with
    `python3 scripts/farm_wait.py JOB` (it follows the audit log and exits itself: 0 done, 3 paused, 1 failed), run
    in the background right after `submit` or `resume`; never a `tail -F | grep | grep -m1` chain. A job longer than
    the worker's ceiling (`win-egpu`: 45 minutes) will pause: plan the resumes. *Enforced:* `scripts/farm_wait.py`
    and its selftest in CI; `docs/farm.md` (Daily use) names it. The same trap bit again the next day: `shasum ... | tee RULE.sha256 | head -2` let `head` exit after two lines and killed `tee`, so a pre-registration hash file held three of six inputs (out/strips-20261225/RESULT.md, integrity note); write the file with `>` and print it afterwards, never `tee | head`. A third time (2026-12-26): `farm_wait.py` followed the log only from its end, and a wideband job refused 0.2 s after it ran ended before the wait started, so the wait never ended; it now reads the endings already logged first (selftest scenarios for both an early end and a resumed pause).

57. **An eGPU test run sat deadlocked for 2 h 45 min, and every TinyGPU run started Docker (2026-12-25).** The
    TinyGPU engine's checkpoint scenario held two engines in one process. Each eGPU helper takes a machine-wide
    flock, and a flock belongs to the open file, so the second engine waited forever on a lock its own process held
    (its message named its own pid). Nothing bounded the test, and the coordinator found it hours later. Beside
    it sat a Docker container waiting on stdin, which looked like a forbidden run-time compile but was not one:
    tinygrad 0.14.0 builds the CUDA renderer when a program is loaded (ops_nv.py reads `dev.renderer`), and on
    macOS that starts NVRTC's compile server in Docker even when nothing is ever compiled. *Rules:* a lock that a
    process can hold must refuse a second taker from the same process at once, not wait; every test that drives
    hardware has a ctest `TIMEOUT`; a run of the TinyGPU back end never starts another process, so the helper gives
    the device a renderer without a compiler. *Enforced:* `HelperProcess` throws on a second eGPU helper in one
    process (scenario "A second eGPU engine in the same process is refused at once"); `tg_ref` and `tg_card`
    carry a `TIMEOUT` (`tests/CMakeLists.txt`; 1200 and 2400 s since the wideband scenarios, 2026-12-26); the
    eGPU scenario "starts no compiler and no process but its watcher" checks `pgrep -P` on the helper (since 2026-12-26 the helper forks one watcher process, the
    watchdog's, before any import; it runs no other program, and the scenario requires it to be the only
    child). Related in the same change: `ctest -L gpu` matched the first label
    names `tinygpu_ref` and `tinygpu` (a label is a regex), so they became `tg_ref` and `tg_card` and `check.sh`
    anchors `^gpu$`.
58. **A known-load control was a 16 ohm load for a month, and the check built for parts said nothing (found
    2026-12-25, fixed 2026-12-26).** A stored 49.9 ohm load run was read as a 49.9 ohm control while most of
    its part's cells lay over the ground pour that holds one pad: those cells had both ends in one conductor, so
    the model held about 16 ohm; a joint fit of the controls found ~16 ohm before anyone counted the cells. The 12-05 part-strips check tested only each strip's two end nodes, both on copper here,
    so it passed. *Rule:* a check of a lumped element tests every element of it, not its ends: a series edge
    whose two nodes are one conductor is shorted, wherever it sits; and a control's expected value is computed
    from the model's own plan before it is trusted as a control. *Enforced:* the voxelizer's strip check labels
    the conductor pieces of its window and drops and reports shorted cells (`CHECK part strips: ... cells across
    the gap lie on copper ...`; scenarios in `tests/cpu/part_strips_test.cpp`, docs/sanity-checks.md).

59. **Four CI runs in a day "failed" without running a test, and I read the first as a timeout (2026-12-26).** The
    macOS jobs (native, ThreadSanitizer) were cancelled at about 15 minutes with no steps and an empty runner name;
    I first suspected a 15-minute step limit in `ci.yml` and pushed main after a cancelled run (main was green on its
    own run). GitHub's annotation on every cancelled job said why: "The job was not acquired by Runner of type hosted
    even after multiple attempts", with the notice "Due to capacity constraints, jobs targeting macOS arm64 runners may
    experience longer queue times". Re-runs sometimes got a runner, sometimes not; the user paused CI over the
    holidays (docs/PLAN.md, Decisions). *Rule:* a cancelled job is not a test result: read its annotations
    (`gh api repos/OWNER/REPO/check-runs/JOB_ID/annotations`) before touching timeouts or code, and gate a push on
    the run's conclusion being success, never on a run that was cancelled. *Enforced:* by this entry and
    out/merge-20261226/CI-NOTE.md; while CI is paused, the local checks in docs/PLAN.md gate pushes.

60. **The sanitizer build saw an x86-only divide by zero and passed (2026-12-26).** A new test reached
    `recordBound` on a board with no far-field box: `1 / (2.5 x 0 Hz x dt)` cast to an integer is undefined; x86
    gave 0 and the next division trapped on Windows CI, ARM saturated and the Mac passed. The ASan + UBSan preset
    includes `float-cast-overflow`, but UBSan prints and continues by default, and ctest shows a test's output only
    when it fails, so the report went nowhere (a standalone copy: exit 0 with the report, exit 1 with
    `-fno-sanitize-recover`). *Rule:* undefined behaviour must fail the test, not print. *Enforced:*
    `-fno-sanitize-recover=undefined` in `CMakeLists.txt` for `FDTD_SANITIZE` (the ci and debug presets); the
    whole fast CPU suite was clean with it before it was turned on (out/ubsan-fatal-20261226).

61. **A clean close left the card one stray read away from the next boot's death (2026-12-27).** On the Intel Mac
    warm reruns lost the card 2 of 3 times during the booter; PCI Status had Received Master Abort set before both
    losses and not before the good run (measured); the M1's DART never set the bit. The likely mechanism (inferred,
    not shown): the close pointed the card's sysmem flush address back at 0 while bus mastering was still on, so a
    late flush read (or DMA into a buffer the server was about to free) hit address 0, which VT-d refused. *Rule:* at any close, turn bus
    mastering off before changing where the card may read or write, and record PCI Status around the close.
    *Enforced:* `bus_master_off_at_close` in src/fdtd_tg/py/tinygpu_helper/overrides.py (scenarios in
    boot_overrides.feature check the order) and the trace's `open_pci_status`/`unload_*` status fields; 0 of 94
    warm losses after the change (measured; the cause above stays inferred) (out/tinygpu-intel-20261227/SESSION.md, sessions 10-11).

62. **A real hardware ID reached a public branch through a scrubber's usage example (2026-12-27).** The tool that
    scrubbed ioreg fixtures had a real Thunderbolt UID of the Intel Mac in its docstring, and a fragment of the eGPU
    box's UID sat in another docstring; the fixtures themselves were clean. The branch history was rewritten twice;
    GitHub keeps the old commits by hash until its support purges them. *Rule:* examples, comments and fixtures use
    obviously synthetic IDs; before pushing a branch that touched ioreg/system_profiler data, grep EVERY commit of it
    (not only the tip) for the machine's real identifiers, fragments included. *Enforced:* by this entry and the
    pre-push check (out/private-ids/, never committed), and by telling subagents the rule in their brief.

63. **The farm read "checkpoint refused" from a word in the solver's last lines (2026-12-29).** The worker restarted a
    resumed job from step 0, discarding its checkpoint, whenever "checkpoint" appeared in the last three lines of a
    failed resume. Resource safety B's disk refusal said "checkpoints 3 x"; folder paths in any message carry the word
    too (ctest's own scratch folder `test-tmp/checkpoint_e2e` made B's new check fail on every machine, and a worker's
    work folder may be named so); and the first exact rule caught every `runtime_error` of the restore, so a lost GPU
    read as a refusal. Three reviews in a row found the next hole. *Rule:* an outcome the farm acts on travels as an
    exit code (or a marker line the solver owns), raised only where that outcome is decided, never as a word a message
    may happen to contain; a ctest-registered script is verified through ctest, from its own folder. *Enforced:*
    exit 65 from `app::checkpoint::Unresumable` and `core::StateMismatch` only (docs/checkpoint.md); exit 73 from
    `app::DiskRefusal` only, thrown at the one pre-solve disk check, with the integer marker line
    `emfdtd disk-refused: need_bytes=N free_bytes=M` on stderr (`disk_safety_check.sh`, `disk_space_test.cpp`); the
    exit statuses a solver raises named on `--build-info`'s second line (`exits=`, `cli_json_check.sh`); the
    farm_checkpoint scenarios (a disk refusal naming a work folder called "checkpoint", a lost device on a resume:
    neither is a refusal); `checkpoint_check.sh` checks the refusal's own words with the paths dropped.

64. **A Catch2 section in a loop skipped one of its three values, and the test still passed (2026-12-29).** A peer
    project measured the bug class: Catch2 tells sections apart by name and line, so a section met again with the same
    name is the one already run and is skipped; a fixed `THEN` inside a loop checks the first value only, and a
    varying name on an inner section does not help when the outer one is fixed (a Catch2 3.16.1 demo showed both,
    out/catch2-loops-20261229/mechanism). Of the outermost sections under a loop here (29; the lint's summary
    counts 52 because it includes the sections nested inside them), the 26 in tests/cpu were measured (Catch2's
    XML report lists every section entered) and the 3 in tests/gpu were read, not run; each names
    its loop's value, and every measured pass ran except in one scenario whose value went through `std::to_string`:
    `mesh_limits_test.cpp` asked for cells of 1e-12, 0 and -1e-4 m, and `std::to_string` prints both 1e-12 and 0 as
    `0.000000`, so the 0 case never ran (the scenario's 6 assertions became 8 with the value streamed; the 0 case
    passes). The guard's first version had a gate bug of its own, found in review: check.sh ran it as
    `selftest >/dev/null && lint` under `set -eu`, and a failing command that is not the last of an `&&` list does
    not stop a `set -e` script, so a broken selftest printed "check: ok" and skipped the lint. *Rule:* the outermost
    section inside a loop names the loop's value, streamed (`WHEN("cell " << c)`), never through `std::to_string`
    of a floating-point number (6 fixed decimals); streaming still collides at the 7th significant digit
    (1.0000001 and 1.0000002 both print 1). In a `set -e` script, two checks go on separate lines (or in a
    subshell), never in a top-level `a && b`. *Enforced:* `scripts/catch2_loop_lint.py` (check.sh runs its
    `--selftest` and the tree on separate lines; CI the same) fails when the outermost in-loop section names no loop
    name: a variable the header declares or changes, one the body changes, or a body value whose initializer uses a
    loop name (a constant like `kMax` in `k < kMax`, or a body value from a fixed initializer, does not count); a
    loop with no such name fails unless suppressed; `std::to_string` of a floating-point loop value fails, and so do
    two literals of a range-for list that print alike in the name (%f for `std::to_string`, %g for `<<` of a
    floating value, exact for integers into an integer variable). The CATCH_-prefixed macros are read too, and
    a `#define` whose body names a section macro is a finding (its uses cannot be followed). It is never silent:
    a section it did not reach, a bracket with no partner or a ')' that closes nothing is a finding, a run that
    read no file or (the default run) no section under a loop fails, and a clean run prints its counts. A
    suppression is
    `// catch2-loop-lint: ok <reason>` in a comment, with the reason required and every one counted. It cannot see a
    computed value that repeats, or a helper or lambda with a section called twice (`--list-unchecked` lists
    sections in helper functions and lambdas: none today); those stay review rules. The `set -e` rule is enforced
    by this entry and review only: on 2026-12-29 check.sh's other `&&` lists are an `if` condition, inside a
    `$( )` with its own fallback, or inside a `( )` subshell, whose failure still stops the script.

65. **`check.sh --gpu` could open a real eGPU unattended (2026-12-30, a near miss: found in review, no card was
    opened).** The GPU line of `scripts/check.sh` runs the `tg_cross` ctest, which sets no TinyGPU device: its
    TinyGPU side runs on whatever `EMFDTD_TINYGPU_BACKEND` names, so a caller who had `EMFDTD_TINYGPU_BACKEND=tinygpu`
    exported from an attended card session, with an eGPU switched on, would have had a card opened with nobody
    watching (docs/hazards.md: cards are opened only in attended sessions or by the farm with the card guard).
    `EMFDTD_DEVICE` was a second path (emfdtd opens the device it names), and the same inheritance let
    `UBSAN_OPTIONS=exitcode=0` (the ci test preset overrides `ASAN_OPTIONS` but not it, measured with a planted
    value) or a fresh configure's `CXXFLAGS` make a "check: ok" test less than it says. *Rule:* a check starts from
    an environment it builds: it removes what it knows can reach hardware or weaken the verdict, forces the safe
    device on every test line, and prints the names of the project variables it let through. *Enforced:*
    `scripts/check_env.sh` (sourced by check.sh before its first command; its header gives the reason for every
    variable removed, forced or kept), `env EMFDTD_TINYGPU_BACKEND=reference` on each ctest line of check.sh, and
    `scripts/check_env_selftest.sh` (ctest `check_env`, label cpu), which plants the card selectors, test opt-ins,
    sanitizer options and compiler flags, checks each is gone or forced in what a child sees, checks the CPU queue's
    variables survive, and fails if check.sh stops calling the cleaner first or a ctest line loses the force.

66. **A Catch2 filter with a comma ran nothing (2026-12-30).** A Catch2 filter containing a comma matched no test
    case: Catch2 reads a comma in a filter as "or", so `"Scenario: a, b"` is the two patterns `Scenario: a` and `b`
    (shown on tests_cpu with a real scenario name that has a comma). The binary printed "No tests ran" and exited 2;
    nothing compared what a run ran with what it was meant to run, and `--list-tests` of such a filter lists nothing
    and exits 0, so "the list and the run agree" alone passes it too. Lesson 64 was the same class (a section in a
    loop ran once and passed). *Rule:* a test run states what it ran and that is compared with what it was asked to
    run; a filter that lists nothing is a failure, never an empty pass. Escape a comma in a filter as `\,`, or select
    by tag. *Enforced:* `scripts/test_counts.py` (the user, 2026-12-30) runs check.sh's and CI's ctest and fails
    when a Catch2 entry ran a different set of cases than its filter lists, listed none, wrote no XML report, or
    skipped a case `scripts/test_counts.json` does not name; the plugin and helper pytest suites fail on nothing
    collected (pytest's exit 5) or fewer run than their per-platform floor; its `--selftest` plants each mismatch.
    ctest had the same holes one level up, found in review: `ctest -L LABEL` printed "No tests were found!!!" and
    exited 0 for a label that matched nothing (cmake 4.4.4, measured), and counted a DISABLED entry and one that
    exited its SKIP_RETURN_CODE as passes. Every test preset now sets `"noTestsAction": "error"` (exit 8); the
    wrapper reads each entry's outcome from `--output-junit` and fails a disabled or skipped one that
    `scripts/test_counts.json` does not allow, and an `-L` alternative that selects nothing. A dead half of an
    "or" (`"[threads],[nosuchtag]"` lists the 21 live cases and exits 0) fails through `--warn UnmatchedTestSpec`
    (exit 3) and per-entry case floors. A second review closed the rest: an allowance names the ctest statuses it
    covers, a skipped Catch2 entry must show every case skipped, a label that exists on one platform only is a
    SKIPPED line elsewhere, a `-L` form that cannot be split is refused, and shellcheck's ratchet moves an entry
    only on rename evidence. A by-hand filter
    goes through `scripts/test_counts.py catch2 BINARY FILTER`. Shell scripts got the same treatment in the same
    change (`scripts/shell_lint.py`: each parses with its shebang's shell, macOS bash 3.2 for bash, and shellcheck
    findings must equal a baseline that only falls); the /bin/sh leak of `VAR=x func` (VAR stays set after the
    call) is not seen by either check and stays a review rule.

67. **The RTX 5070 Ti's card guard read a target index as a target type, and the tests agreed (2026-12-30).** The
    temperature control asked `GET_INFO_SENSOR_TARGET` (0x520) for sensor 0 and compared its answer with
    `TARGET_GPU`. That answer is a target *index* (`ctrl2080thermal.h` at 610.43.03, lines 278-296: "Returns a
    sensor's target index"); a type comes only from `GET_INFO_TARGET_TYPE` (0x101). On the card the line read
    "sensor 0 targets none, not the GPU" (confirmed on the card the same evening: sensor 0 names target 0, and target 0 is the GPU) and R4 refused the run, fail-closed,
    costing an attended session. The offsets were right; the field's meaning had been assumed from its name, and
    the fake firmware was written from the same reading, so every scenario passed. The review of the fix found the
    same class twice more: an output the firmware never wrote read as 0 (0 degC is plausible; index 0 is a real
    target), and a reply was never tied to its request. *Rule:* confirm what a value means from its source (the
    header's own words, not the field's name), and write a fake from the source independently of the code under
    test; pre-fill every output with a sentinel no real answer can equal, and check that a reply echoes its
    request. *Enforced:* the layout scenario in `card_temp_control.feature` pins each field's offset, size,
    signedness and header line; the fake firmware in `test_card_temp_control.py` decodes requests with the header's
    numbers written out (never `thermal.py`'s layouts) and has "writes nothing", "stale reply" and "wrong echo"
    faults; revert checks of the discovery, sentinel and echo checks are caught (out/temp-control-fix/mutants.py,
    by hand). A matching correction of the CLAUDE.md "No hard coding" example waits for the user.
