# Changelog

All notable changes are listed here. The project follows [Semantic Versioning](https://semver.org): while the
major version is 0, anything may change in a minor release. Format: [Keep a Changelog](https://keepachangelog.com).

## [Unreleased]

### Added (a shared coding standard, 2027-01-01)
- The project now follows a coding standard shared with other repositories, `CODING-STANDARDS.md`, copied
  unchanged. `docs/standards-enforcement.md` lists, for every rule, how this project checks it and whether that
  check is in place yet, and `scripts/check.sh` (also with `--changed`) fails if the copy is edited here. (#45)

### Added (a quicker health check for work in progress, 2027-01-01)
- `scripts/check.sh --changed` runs only the test suites the changed files can affect, plus the quick lints,
  and says which ran and why; a file it has no rule for runs the full check. It is for checking work in
  progress, not for merging: its last line starts with `check --changed: ok`, never the full check's `check: ok`,
  and the full `scripts/check.sh` still runs before every merge.

### Fixed (a farm GPU whose uuid changes at every restart, 2027-01-01)
- Some Vulkan drivers give a GPU a new uuid after a restart, and the farm then refused every job for it until
  someone recorded it again by hand. The worker now does that itself when exactly one device has the same name,
  driver and kind, and otherwise says which devices it saw and how to fix it by hand. Only a built-in GPU is
  matched this way unless you allow cards too (two identical cards look the same), and never an eGPU.

### Added (a failed farm run keeps its whole output on the worker, 2027-01-01)
- When a farm run fails or ends in an unusual way, the worker keeps the last part of the solver's output in its
  work folder (`failed-runs/<job>.log`, private to that machine), and the job's reason names the file. Before,
  only about 200 characters were kept, which hid the real cause of an eGPU that would not open.

### Added (the TinyGPU check counts the eGPU driver's leftover copies, 2026-12-31)
- `emfdtd --tinygpu-check` has a new information-only row, `driver_instances`: how many copies of the TinyGPU driver
  are running. One is left behind each time the enclosure is switched on, and only a reboot clears them; a high
  count was seen while warm starts of an RTX 5070 Ti failed, but the cause is not shown, so the row never fails.
  With a trace on, the same count is written before every card start. (#43)

### Added (power and temperature readings for an RTX 50 eGPU, built against stand-ins, 2026-12-31)
- An RTX 50 card whose GSP stays running between runs may now use the power page (power, temperature and the
  card guard's full watch) when bus mastering off at close is also on. Its close is checked more strictly, and a
  close that cannot be confirmed fails the card's close: the farm takes the eGPU out of use until you switch the
  enclosure off and re-enable it, and the job waits at its last checkpoint. Not yet run on a card. (#42)

### Fixed (an eGPU lost during a run, 2026-12-30)
- If an eGPU is lost while a run is using it (a power cut, the enclosure switched off, a card that stops
  answering), the farm now takes it out of use until you check it and re-enable it, instead of opening it again
  for the next job; the solver now says when it opens the card and when it has given it back cleanly, so a loss
  during setup or while closing counts too, as does a close that cannot switch the card's memory access off and a
  run with two solves that closes the card only once. The job waits at its last checkpoint for you to resume it,
  or runs on another device if it has none. (#40)

### Added (the mesh says which edges it could not put a grid line on, 2026-12-31)
- A run now reports the copper and outline edges that got no grid line and the close edges that were merged into one
  line: a line on stderr, a count in `summary.txt`, the full list in `mesh.json` (`snap`) and in a dry run. The mesh
  itself is unchanged. (#41)

### Fixed (the card guard reads the RTX 5070 Ti's temperature, 2026-12-30)
- The card guard now asks the card which temperature sensor is the GPU's instead of misreading the first one, which
  had left the RTX 5070 Ti with no temperature and every run refused (it still refuses when the answer is unclear),
  and a run refused before its first step no longer blames a missing `--checkpoint-dir`. (#37)

### Fixed (real card identifiers in tests and the docs, 2026-12-30)
- Some tests, docs examples and code comments used two real identifiers of a graphics card; they are now
  synthetic. (#38)

### Added (bus mastering off at close for an RTX 50 eGPU, 2026-12-30)
- An RTX 50 card whose GSP is left running between runs now has its bus mastering switched off at each close, which
  stopped the stream of memory faults the Mac logged after every close (measured on an RTX 5070 Ti). Setting up such a
  card turns it on together with the resident GSP, and `--tinygpu-check` and the farm doctor warn when it is off. A
  card record with the new switch is refused by older solvers, so re-pin them before writing it. (#39)

### Added (test counts and shell script checks, 2026-12-30)
- `scripts/check.sh` now fails when a test run ran nothing, ran fewer tests than it selects, or skipped or disabled
  a test it was not told it may skip, instead of passing quietly. Every shell script is also checked with the shell
  it names, as macOS runs it, and with shellcheck (a fixed version on CI). (#36)

### Fixed (the health check starts from a clean environment, 2026-12-30)
- `scripts/check.sh` no longer takes test settings from the shell that starts it: it removes the TinyGPU, card guard,
  device, sanitizer, compiler and Python variables that could weaken its verdict, and its GPU tests can no longer
  open an eGPU by accident. A self-test checks the cleaning. (#35)

### Added (the farm acts on a card guard stop, 2026-12-30)
- When the card guard stops a run on an eGPU, the farm now pauses the job at its checkpoint and takes the eGPU out of
  use until you check the card and re-enable it; the job continues only when you resume it. A worker whose solver
  has no card guard no longer offers its eGPU. (#34)

### Fixed (tests that ran once inside a loop, 2026-12-29)
- One test case had never run: two of its values got the same name, so it was skipped. It runs now, and passes.
  A new check in `scripts/check.sh` stops a test inside a loop from silently checking only its first value. (#31)

### Added (the eGPU card guard, 2026-12-29)
- An eGPU run now watches the card's power and temperature and stops safely when they go out of bounds (with
  `--checkpoint-dir` it saves its progress first); every alarm tells you to switch the enclosure off and check the
  power plug, because a stop does not cut power and no software can see a melting connector. On the RTX 5070 Ti
  it watches temperature only; on the RTX 4060 Ti, power and temperature. A TinyGPU card now needs a sensor setting
  (or an explicit "no sensors" opt-out) before it will run; details in docs/tinygpu.md, "Card guard". (#33)

### Changed (the test builds check standard-library bounds, 2026-12-29)
- The sanitizer builds (debug, ci, fuzz) now stop at an out-of-range index into a standard container, which the
  address sanitizer alone can miss, and the test run names the scenario that stopped. Release builds and their
  results are unchanged. (#29)

### Fixed (overlapping runs and refusals on a worker, 2026-12-29)
- A job offered again to a worker while its earlier run there was still stopping (an eGPU job after a dropped
  connection) could run twice at once, lose its folder and ignore a cancel; the new run now waits for the old one
  to finish. A solver that will not die even when killed now keeps its device out of use until it exits (an eGPU
  is stood down until you re-enable it). A GPU missing at its pre-job check, or a stood-down eGPU offered by an
  older coordinator, could fail a job after two quick refusals; the worker now reports the device unavailable
  first, so the job waits. (#32)

### Fixed (farm holds, 2026-12-29)
- When the farm gave a checkpoint up (a resume refused with exit 65, a hold that ran out, a reconnecting worker
  without it, the owner's `restart`), the job was often offered again at once to the same worker and the discard
  sent after that offer, so it reached the worker during the fresh run, which then deleted the checkpoint of its
  own pause. Discards now go out before offers, and a worker drops a discard still pending for a job when a new
  offer of it starts.
- A coordinator restart could discard a held checkpoint whose hold time had passed while memory pressure kept it:
  the first check ran before the worker reconnected. A restart now gives every timed hold the hold time from the
  restart.
- An eGPU that failed to open was kept out for 15 minutes only in the worker's memory: a reconnect or an agent
  restart inside them offered it again at once (the hello listed it as ok), and a second failed open stood it
  down, which needs a power cycle. The wait is now kept in `wedged.json` in the work folder, the hello sends the
  device with `ok: false` (the coordinator now honours that; restart it before the workers), and the worker
  refuses an offer for it before opening the card (an older coordinator's offer: the job loses that attempt, and
  fails if it was its last). A stood-down eGPU is also sent with `ok: false` in the hello, and a refusal says the card
  is not ok before the failure. A damaged record (not JSON, nesting too deep, a time too large) is ignored with a log
  line and never stops the worker from starting; a wait longer than 15 minutes (a wall clock set back) is cut to
  15 minutes; `wedged.json` and `stood_down.json` are synced to disk before they replace the old file. (#28)

### Changed (no disk room is its own exit status, 2026-12-29)
- A run refused before its solver is built for lack of free disk space now exits 73 (it was 1, as any failure),
  also a resume and a `--sweep` (refused once, before its first point). One line per volume short of room goes
  to stderr first, in text and `--json` mode, with the exact figures:
  `emfdtd disk-refused: need_bytes=<integer> free_bytes=<integer>`. The refusal's text is unchanged. A checkpoint
  at a pause that does not fit stays exit 1.
- `emfdtd --build-info` prints a second line, `exits=65,73,75`: the exit statuses a caller may act on. The first
  line is unchanged, and the farm's reader still finds it.
- The dry-run and run JSON's `disk` gains `checkpoint_state_bytes_by_backend` (`cpu`, `gpu`): the size of one
  checkpoint file on each backend. It is a file size, not the host memory of `estimate.host_bytes.checkpoint_*`.
- `scripts/checkpoint_kill_check.sh` (in `checkpoint_cli`, and the `gpu` ctest `checkpoint_kill_gpu` on Vulkan):
  a resume killed with SIGKILL right after it reads its checkpoint, and another inside a checkpoint write, leave
  one the next resume finishes from, with the uninterrupted S11 byte for byte. Skipped on Windows. (#27)

### Changed (TinyGPU eGPU: safer cleanup after a failed start, 2026-12-29)
- When an eGPU fails to start, the cleanup now touches the card's registers only if the card clearly answers as an
  NVIDIA card, so a card that is still starting up or has gone away is left alone. If the cleanup could not make
  the card safe, the log says so and asks you to switch the enclosure off (on an Intel Mac, shut the Mac down
  first). (#30)

### Changed (the CPU queue's grant caps every thread request, 2026-12-29)
- With a CPU-queue grant (`EMFDTD_CPU_CORES_GRANTED`, set by `scripts/with_cpu_lock.sh`; the whole budget
  without `-c`) the solver now uses min(asked, grant) threads whatever the source: `--threads`,
  `EMFDTD_THREADS`, the setting `cpu_threads` or auto. Before, only the automatic count was capped, so an
  explicit request inside a shared queue ran more threads than the queue gave out. A lowered request prints
  one line on stderr (`CPU threads: --threads asked for 8, but the CPU queue granted 2 cores
  (EMFDTD_CPU_CORES_GRANTED), so this run uses 2`) and the run summary names both numbers. Without a grant
  nothing changes; a value above the logical processors is still refused. Results do not depend on the thread
  count (bit-identical). The user's decision (option A). The farm's CPU-queue launcher still lowers
  `--threads` to the grant, for workers pinned to an older solver. (#26)

### Fixed (farm certificates: SHA-256 with macOS's own openssl, 2026-12-29)
- The farm's certificate authority names its signature digest (`-sha256`) when it makes the CA, a request and a
  device certificate. With macOS's `/usr/bin/openssl` (LibreSSL 3.3.6) first on the coordinator's PATH, device
  certificates came out signed with SHA-1, which a Python with OpenSSL 3 refuses (`CA_MD_TOO_WEAK`), so a worker
  or the coordinator could not load them. Found by the Intel Mac's plugin suite (179 of 900 failed there).
  Certificates already issued with Homebrew's OpenSSL were SHA-256 and are unaffected. (#25)

### Added (fuzz testing, 2026-12-28)
- Fuzz targets for every reader of untrusted input (`fuzz/`, docs/fuzzing.md): the board snapshot, the snapshot
  through the voxelizer, settings files, the selection sidecar, port records, phasor files, checkpoints and
  `--fixed-lines` files. Every build replays the committed corpus as a ctest (`fuzz_replay`, label cpu, under
  the ci sanitizers too); random exploration with libFuzzer is a hand step (`cmake --preset fuzz`,
  `scripts/fuzz.sh TARGET SECONDS`). Port records and phasor files can now be read from bytes
  (`app::parsePortRecord`, `app::parsePhasors`); the file readers call them, unchanged.
- Property tests (Hypothesis 6.141.1, dev only) of the farm protocol: framing, decoding and blob receipt. (#23)

### Fixed (found by fuzzing, 2026-12-28)
- A snapshot port whose corner was an empty array (`"a": []`) was read past its end (undefined behaviour); a
  corner must now be a pair `[x, y]`. A snapshot `"version"` or a port record's `"steps"`/`"strips"` given as a
  huge float was cast to an integer (undefined behaviour); they must be whole numbers.
- The voxelizer refused a stackup with no dielectric, or copper, a via or a port on a layer the stackup lacks,
  with `std::invalid_argument`; it is a snapshot error now (same message, the readers' documented refusal).
- The farm protocol: a frame of deeply nested JSON (under the 1 MiB cap) raised RecursionError instead of a
  protocol error, also from a peer that is still enrolling, and frames are now refused past 64 levels of
  nesting (one just under the recursion limit could fail later, when serialised again); a blob named "." raised
  OSError instead of being refused.
- The DRC result file's `"schema"` and `"pid"` and the farm tool's `"percent"`, `"attempts"` and `"pid"` given as
  a huge float were cast to integers (undefined behaviour); the DRC result is refused, the farm values clamped.
- `src/board/mesh.cpp` built only through another header's `<string>` (LLVM 23's libc++ refused it). (#23)

### Changed (resource safety: the farm, 2026-12-29)
- A refused checkpoint is now its own exit status: `--resume` exits 65 with `emfdtd: checkpoint refused: ...` when
  no checkpoint can be used or its state does not fit the run (it was exit 1, as any failure); a device or helper
  fault while the state goes back in stays exit 1 (an eGPU that would not open is requeued with its checkpoint
  kept while the job has an attempt left; any other such failure fails the farm job and drops its checkpoint, as
  before). The farm worker
  starts a job again from step 0 only for that; any other failure of a resumed run (a full disk, a lost device)
  fails the job with its reason (it read the word "checkpoint" in the last lines, which the solver's own
  `resuming from the checkpoint` line and a disk refusal both have). Results are bit-identical to before.
- Farm: a received input or fetch must leave 2 GiB free on its disk (checked before a byte is written; results
  are refused only by a full disk, and `submit` checks the coordinator's room for them instead); the coordinator's
  job store is capped at 20 GiB (`serve --max-store-gib`); `agent.log` is rotated by size while the worker runs;
  `agent doctor` warns when the farm folder's disk is low, and its work folder figure counts the worker's own input
  limit; build trees of task jobs unused for 14 days are removed.
- The window's farm Run no longer sends this computer's own settings (`cpu_threads`, `host_memory_check`, `disk_space_check`, `disk_free_margin_mb`).
- Farm: a solve sent without an estimate is placed as needing 2 GiB of host memory (`serve --assume-host-gib`), so
  it no longer lands beside another job on a worker without room for both.
- Farm: a task job's archive is read as a stream with every member counted and headers capped at 1 MiB; one device
  may hold 64 connections and, besides them, 256 lock requests (a lock request counts as a connection until its
  first message, at most 30 s); `lock --hold` no longer keeps what arrives on stdin; the
  worker's file work runs on two threads of its own; `agent stop` signals a listed solver only if its start time is
  the one the worker recorded, names any it left alone (the window too), and touches only the status file of the
  worker its own agent started.
- Farm: behind a CPU queue that grants cores, a CPU job's `--threads` is lowered to the grant; a job may no longer
  set `host_memory_check`, `disk_space_check`, `disk_free_margin_mb` or `cpu_threads`. (#24)

### Changed (resource safety: sizes capped, host memory checked, 2026-12-28)
- A run whose host memory peak is above this computer's total memory is now refused (it was only warned
  about): by the command line (exit 1), by each point of a sweep and by the window's Run (not when Run goes to
  the farm), the CPU path included, before any solver is built; the message names both figures. Above what is
  available now it is still only a warning. The new personal setting `host_memory_check` (Run, Expert) set to
  `warn` starts such a run anyway.
- New mesh limits, checked before anything grid-sized is allocated: `min_cell_mm` (default 0.001 mm) for every
  refinement cell and `max_lines_per_axis` (default 20000) per axis; snapshot coordinates and thicknesses must be
  finite and within 2.147 m (KiCad's range); `--refine` refuses text that is not a number (it read "abc" as 0 and
  crashed) and a cell of 0 or below (a negative one dropped every refinement silently).
- Saved field files must be exactly the size their header claims (a short file once made the reader zero-fill up
  to 16 GiB first); port and far-field records, `--fixed-lines` files, text files read whole (1 GiB) and the
  Gerber rasteriser are capped likewise. Results are bit-identical to before on the comparison set. (#20)

### Changed (TinyGPU: card_power_page on an Intel Mac, 2026-12-28)
- `card_power_page` on an Intel Mac no longer needs `EMFDTD_TINYGPU_TESTING=1`: the Intel session's series with the
  page on passed (30 of 30 warm runs, a 60,000-step run at no measurable cost, a helper killed mid-run with bus
  mastering turned off by the driver; S11 identical in all 38 runs). It still needs `guard_card_access` and
  `sysmem_flush_page`, and now also the self-built TinyGPU driver at build 4 or later, enabled (read from
  `systemextensionsctl list` before the card is opened; build 4 turns bus mastering off when a client goes away). (#19)

### Fixed (resource safety: disk space, whole results, concurrent runs, 2026-12-28)
- A headless run is refused before its solver is built when the disk of its results folder (or of
  `--checkpoint-dir`) lacks room for what it will write (`--keep-fields` data, the port record, three checkpoint
  files) plus `disk_free_margin_mb` (a new setting, default 1024 MB); the message names both figures and the folder.
  `--set disk_space_check=off` (new) runs anyway. A periodic checkpoint that would not fit is skipped with a line
  instead of failing the run. The dry run's JSON has a `disk` object ([docs/cli-json.md](docs/cli-json.md)).
- These files are now written whole or not at all (a temporary name, synced, then renamed): `s11.s1p`,
  `settings.json`, `board.json`, `summary.txt`, `mesh.json`, the `.f16` phasor files, `farfield.json`, `run.json`,
  `index.json`, the board's `settings.json`, the user's `preferences.json` and `selection.json`. In a headless run
  (the farm's) and in `writeResults`, `s11.s1p` appears last, so a run that cannot write one of its files fails and
  leaves no `s11.s1p` (the farm worker takes one as a finished run); the window still writes its field data,
  `run.json` and `probes.csv` after that. Still written in place: `port_record.f64` (removed when cut short), the
  far-field recording, `sweep.json` and `probes.csv`.
- `--prune-runs` and the window's "Remove the fields of older runs" go on past a run whose `run.json` cannot be
  rewritten and name it; `--prune-runs` then exits 1.
- Two runs started in the same second could be given one run folder; each now gets its own.
- A run holds a lock on its `--checkpoint-dir`; a second run on the same folder is refused instead of deleting the
  first one's checkpoints ([docs/checkpoint.md](docs/checkpoint.md)).
- `scripts/plugin_linux_check.sh` copies only the source into its container (not `out/`, `build/`, `.venv`, `.git`,
  `.claude`) and refuses a copy above 1 GiB; `--list` shows what it would copy. Four selftests keep their scratch in
  `out/selftest` instead of the system temp folder. (#21)

### Added (TinyGPU card sensors, follow-up, 2026-12-28)
- With either card sensor switch on, the run's `summary.txt` (which the farm returns with every job) has one line:
  `card sensors: P-state P0 at the open; peak 104.7 W average power, ... degC (the card firmware's own figures)`.
  emfdtd asks the helper for it at the end of the run (a new request, SENSORS); a helper that cannot answer leaves
  the line out.
- `card_power_page` on an Intel Mac: allowed with `guard_card_access` and `sysmem_flush_page` on and
  `EMFDTD_TINYGPU_TESTING=1` (a test series only, for now) instead of refused.
- With `sysmem_flush_page` or `card_power_page` on, a GSP unload that fails at exit now turns the card's bus mastering
  off before tinygrad's error goes on (tinygrad's teardown stopped there before, so it stayed on).
- `intel-setup.sh`'s warning says the path is independent of tinygrad and that problems go to this project. (#17)


### Added (TinyGPU: card sensors, stage 1, 2026-12-28)
- `card_sensors`, a per-card TinyGPU switch (off by default): the helper reads the card's current P-state from its
  GSP firmware just after the open and again after a run that ended normally, before the unload, and logs it
  (`card sensors at open: P-state P0`) and traces it. Read-only: nothing is written to the card and the close is
  unchanged; a failed reading never fails a run. The fan cannot be read or set with this firmware
  ([docs/tinygpu.md](docs/tinygpu.md), "Card sensors"). Measured on the M1: an open, idle RTX 4060 Ti stays at P0
  for at least 15 minutes (tinygrad asks for maximum clocks at every open; whether that is what holds it at P0
  is not shown, and it says nothing about the card after the close).
- `card_power_page`, a second per-card switch (off by default; refused with `gsp_resident_at_exit`, and on an Intel Mac at first: see the follow-up
  entry above): the card's GSP keeps a shared host page with board power, temperature, P-state and the
  reasons clocks were cut; the helper logs a line a minute and the run's peaks. The close stops the firmware's
  writes in order (polling off, the page unlinked and checked still, the unload, bus mastering off) before the page
  is freed. Measured on the M1 (RTX 4060 Ti): about 25.5 W at idle (open, P0) and about 105 W in a short solve;
  polling off is what stops the firmware's writes (the documented unlink with address 0 did not). (#16)

### Fixed (farm doctor: a configured GPU that was never recorded, 2026-12-28)
- `agent doctor`'s `devices` check now fails when a configured device matches none of the recorded ones (a GPU
  added with `agent configure --device` but not yet recorded by `devices --save`), naming it and the fix; it passed
  before as long as another configured device matched, while the new one was silently not offered.
  `agent start` (and the autostart at login) still starts with the recorded GPUs and prints the problem as a
  warning, so one unrecorded entry does not take a working worker off the farm. (#15)

### Added (TinyGPU: an experimental Intel Mac path, 2026-12-27)
- TinyGPU on an Intel Mac, **experimental and not supported** (Apple silicon stays the supported path): a section
  with a warning box, the build's provenance and the setup, recovery, removal and undo steps
  ([docs/tinygpu.md](docs/tinygpu.md), "Intel Mac (experimental)"). `scripts/tinygpu/intel-setup.sh` refuses without
  `--i-accept-the-risks`, on Apple silicon (also under Rosetta) and while SIP is on; it checks a tinygrad checkout's
  driver source file for file against PR 17776's tree, applies our patches in a copy and checks the result, records
  the CDHashes of the user's own build and checks them before card runs (with tinygrad's TinyGPU zip cached, so
  tinygrad does not reinstall its release app), and records `guard_card_access` (mandatory), `sysmem_flush_page`,
  `pcie_link_pin` and `refuse_warm_open` for a listed card without opening it. Before card runs it also compares the
  driver extension macOS runs (`/Library/SystemExtensions`) with the recorded build and requires version `(1.0.0/4)`
  exactly. It never changes SIP, VT-d, Startup Security or System Settings and installs nothing.
- The card uuid ignores a Thunderbolt UID of all zeros or all ones (a blank or a gone device), so such boxes no longer
  share one uuid; the next join answers instead.
- `scripts/tinygpu/intel/patches/`: the NVIDIA-only match, the driver turning bus mastering off at Stop and its
  project version 4, as patches to tinygrad's MIT driver source with tinygrad's license notice; no TinyGPU.app or
  built binary is shipped. `scripts/tinygpu/intel/provenance.json` holds the per-file hashes and the tested build's.
- `emfdtd --tinygpu-check` and the farm doctor show an `intel_mac` row on an Intel Mac ("experimental TinyGPU path;
  guard_card_access required: on|off"), failing while the guard is off for an attached card. (#14)

### Changed (TinyGPU: card identity on an Intel Mac, 2026-12-27)
- A card's uuid now comes from its enclosure's Thunderbolt UID on an Intel Mac too (the enclosure's tunnel GUID, or
  the host's bus found through the NHI's DROM), so the RTX 4060 Ti in its Sonnet box lists as `746710de2803aaaa` there
  as on the M1, not `746710de2803cb02`. A record kept under the old uuid is not moved silently: the probe names it and
  `scripts/tinygpu/setup.sh --card NEW --adopt --from OLD` moves it, overrides and all
  ([docs/tinygpu.md](docs/tinygpu.md), "Which card is which"). (#14)

### Added (TinyGPU: boot overrides, 2026-12-27)
- TinyGPU: four opt-in per-card overrides, off by default and refused unless tinygrad's files are 0.14.0's
  (`scripts/tinygpu/setup.sh --card UUID --override NAME=on|off`): `sysmem_flush_page` points the card's sysmem
  flush at a zeroed host page before the first falcon reset and back at 0 after a clean unload, with bus
  mastering turned off first (RTX 30 and 40 only;
  refused on RTX 50; a page address of 0 refused), `pcie_link_pin` pins the card's PCIe link at its current speed
  before the GSP starts (RTX 30 and 40; a link below 8 GT/s refuses the boot: power-cycle the enclosure),
  `refuse_warm_open` refuses a card whose WPR2 is up instead of letting tinygrad reset it ("power-cycle the
  enclosure"), and `guard_card_access` sends nothing more to a card once it has left the bus, through the boot, a
  run and the unload (a vendor-ID read before each BAR request, counted and logged at exit). The first two refuse the boot when their registers do not read back as written, and log the old
  and new values. From an Intel Mac on which one cold GSP start came up with the first two (which of them
  mattered is unknown). Tested with fakes only; TinyGPU is still Apple silicon only
  ([docs/tinygpu.md](docs/tinygpu.md), "Boot overrides").

- TinyGPU: an opt-in synced trace for finding where a host froze: with `EMFDTD_TINYGPU_TRACE=FILE` (passed
  through by emfdtd) the helper appends one JSON line per phase (start, before and after the card open, each boot
  override's old and new values, before and after the first kernel submission, the first result, QUIT, before and
  after tinygrad's unload, the flush cleared, the guard's counters, exit) and syncs each with `F_FULLFSYNC`
  ([docs/tinygpu.md](docs/tinygpu.md), "Tracing a freeze"). Inside the boot: after tinygrad's PCI reset, immediately
  before the booter (with every host buffer's size and bus address ranges so far) and after it, and when the GSP's
  status queue comes up; a progress line about every 5 s during a run; local wall-clock time on every line. Tested
  with fakes only.
- TinyGPU: on an Intel Mac the helper refuses to open a card unless `guard_card_access` is on for it. (#13)

### Fixed (TinyGPU: the quiesce, 2026-12-27)
- TinyGPU: the quiesce no longer touches a card that has left the bus. When the card's PCI command register or
  vendor ID reads all ones (the vendor ID is now read before each falcon reset write and before its read-back),
  it makes no further config write and no register access; before, a card whose command register read 0xffff
  still got both falcon reset writes. Tested with fakes only. (#13)

## [0.2.0] - 2026-12-27

The release of everything since 0.1.0: the contents of [0.2.0-rc.1](https://github.com/zrecore/kicad-em-fdtd/blob/v0.2.0/CHANGELOG.md#020-rc1---2026-12-27)
plus the fixes in this section. Still a working prototype for macOS; what the model can be trusted for, and how far, is in
[docs/trust.md](https://github.com/zrecore/kicad-em-fdtd/blob/v0.2.0/docs/trust.md) (audited for this release). TinyGPU
(an NVIDIA eGPU on a Mac) runs on Apple silicon only.

### Fixed (TinyGPU: stopping a card whose boot did not complete, 2026-12-27)
- TinyGPU: a card whose boot did not complete is now stopped before the helper exits: bus mastering off,
  then (RTX 30 and 40) the GSP and SEC2 held in reset, while the helper still holds the card's memory. Before, a
  failed boot left the card running while the TinyGPU server freed the memory it had been given. Failures after a
  good open keep tinygrad's own clean teardown. SIGTERM and Ctrl-C are held while the card opens and act once it
  has returned or failed; a second one aborts at once. A test hook (`EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT`, only with
  `EMFDTD_TINYGPU_TESTING=1`) fails a boot on purpose so the quiesce can be checked on a card. Tested with fakes and
  once on the RTX 4060 Ti on an M1: forced failure, quiesce read-backs, then a normal open with no power cycle ([docs/tinygpu.md](docs/tinygpu.md), "The
  quiesce").

### Fixed (tests, 2026-12-27)
- `ctest -L tg_card` now runs the TinyGPU card scenarios with the configuration emfdtd finds (the setup's
  tinygpu.json, or the variables) and reports skipped when there is none; before, it reported a pass in 0.01 s with
  nothing run. The card-selection scenarios that need no card run under `tg_ref` only.

## [0.2.0-rc.1] - 2026-12-27

A pre-release of everything since 0.1.0, for testing before 0.2.0. It is still a working prototype for macOS on
Apple silicon with KiCad 10, installed from source; the archive is unsigned. How far its results can be trusted is in
[docs/trust.md](https://github.com/zrecore/kicad-em-fdtd/blob/v0.2.0-rc.1/docs/trust.md): the solver reproduces exact answers (a closed cavity within 0.17 %) and itself across
GPUs, but it has not yet been judged against a bench measurement.

Highlights (the full list follows):
- **An NVIDIA eGPU on a Mac (TinyGPU back end, opt-in):** the solver's own kernels on an RTX 4060 Ti through tinygrad's
  TinyGPU driver, about 3 billion cell updates a second, bit-identical to its reference build; each card known by its own
  identity; usable on the farm, with a watchdog for a helper that hangs ([docs/tinygpu.md](https://github.com/zrecore/kicad-em-fdtd/blob/v0.2.0-rc.1/docs/tinygpu.md)). **Apple
  silicon only:** do not install TinyGPU on an Intel Mac (a test there failed and the Mac crashed afterwards).
- **A wideband dielectric model (opt-in):** loss that follows frequency (Djordjevic-Sarkar, as Debye poles) on the CPU,
  Vulkan GPUs and TinyGPU; the default stays the constant model.
- **A GPU farm (off by default):** jobs on the GPUs of other machines on your network, TLS 1.3 only, a Farm tab in the
  window, pausing and resuming, CPU and task jobs, a memory guard ([docs/farm.md](https://github.com/zrecore/kicad-em-fdtd/blob/v0.2.0-rc.1/docs/farm.md)).
- **Checkpoint and resume:** a resumed run is bit-identical to an uninterrupted one on the same machine.
- **Faster:** the CPU solver uses several cores (bit-identical at any thread count); GPU steps faster (the absorbing
  boundary inside the field updates, one submission per step chunk, up to 5.7 times on grids the Mac's GPU handled
  badly); setup faster and with less memory.
- **Before a simulation:** KiCad's own checks on the open board and sanity checks on the copper; a one-pad port in the
  KiCad plugin.
- **Accessibility:** every control named for screen readers, plots that can be read without seeing them, keyboard paths,
  the system's text size, contrast and motion settings.
- **Tools:** a NanoVNA V2 reader with on-computer calibration, a fab-output check, Gerber and Eagle import, the port
  voltage record, mesh-sensitivity maps, machine-readable `--json` output, and `--ui-phase` for looping renders.
- **Results change:** the rule for when a run ends changed during this cycle, so every result and run time differs from
  0.1.0 (see "Changed (when a run ends ...)" below).

### Added (screenshots: a still at a set phase, 2026-12-27)
- `emfdtd ... --ui-screenshot FILE --ui-phase DEG` renders the field DEG degrees after the phase a still image
  shows by default, paused there. With a colour map (`volume_colour_map` magma, viridis, inferno, plasma) the 3D
  view then shows the field's size at that instant instead of its peak, so a series of stills makes a pulsing loop
  (the README media are rendered this way in magma). The window and plain screenshots are unchanged.

### Changed (builds: ccache when installed, Vulkan errors name the file by its base name, 2026-12-26)
- `scripts/check.sh` compiles through [ccache](https://ccache.dev) when it is installed, one cache shared by every
  worktree on the machine (CMake option `FDTD_CCACHE`, off by default, so CI and plain `cmake --preset` builds are
  unchanged); `EMFDTD_NO_CCACHE=1` turns it off. With it on, debug info records its compile folder as `.`
  (`-fdebug-compilation-dir=.`) so `-g` builds share the cache across worktrees too (measured on ci); lldb finds
  the sources when started from the build folder, and from anywhere else after
  `settings set target.source-map ../.. <checkout>`.
  Measured on this Mac (docs/PLAN.md, "Compiler cache"): a second worktree at the same commit gets 89 % hits
  (release 63 s against 151 s without ccache, at two compiles at once); the solver binary is byte-identical with and
  without ccache, the test binaries differ only in the source file names Catch2 records for failure messages
  (accepted by the user); a cache miss costs about 30 % more than a plain compile.
- A Vulkan error's text names the source file by its base name and line (`gpu_solver.cpp:412 ...`), not by its full
  path: an intended change of error text only, so builds with and without ccache (which hands the compiler relative
  paths) give the same text and the same solver objects.

### Added (the wideband dielectric on the GPUs, phases 3 and 3b, 2026-12-26)
- `dielectric_model = wideband` runs on a Vulkan GPU and on a TinyGPU card, not only on the CPU. Vulkan: the
  FoldDispersive step kernel (`shaders/fdtd_step_disp.comp`: the folded step plus the Debye pole terms on the
  dispersive E edges), picked by itself for a run with poles; bits 24-26 of a node's material word mark its
  dispersive edges, the dispersion table and the pole state are bindings 11 and 12 (13 storage buffers; a
  constant run still binds 11). TinyGPU: the helper's `fdtd_e_disp` kernel, the same statements in CUDA
  (`--fmad=false`), with the table and the pole state as two more buffers. A run prints and summarizes the
  kernel it took ("GPU step kernel: FoldDispersive" or "fdtd_e_disp").
- The GPU checkpoint state ("GPUS") is version 4: its header holds the pole state's size and a wideband run's
  pole state follows the CPML state; a version-3 state is refused with both numbers.
- `bench --board SNAPSHOT [--set K=V]... [--refine ...] [--steps N] [--repeats R] --out FILE`: one board's warm
  GPU step time and device memory (the wideband model's cost).

### Changed (the wideband dielectric on the farm, 2026-12-26)
- The window no longer blocks a wideband run on "Run on: the farm" (nor anywhere else), and `sim::engineRefusal`
  is gone: every back end runs the pole terms. A worker whose pinned solver predates the GPU path fails such a
  GPU job cleanly with its own refusal (exit 2, or exit 1 "unknown setting" for a build older than the setting),
  reported as a failed job and not retried; until the workers are re-pinned, choose "the farm, on a CPU".

### Added (TinyGPU: each card as itself, and the RTX 50 preparations, 2026-12-26)
- Each TinyGPU card is listed from macOS's own listings (`ioreg`, `system_profiler`; no card opened) with its PCIe
  root and enclosure, and named `7467` + vendor + device + 4 hex digits of its enclosure's Thunderbolt UID (the port's
  when no single enclosure is on its bus). A listing that fails fails the probe; two attached cards that would share
  a uuid cannot be chosen (docs/tinygpu.md, "Which card is which").
- Per-card setup records in the kernel cache's `devices.json` (schema 2: arch, name, VRAM, GPU UUID, root, enclosure,
  overrides per uuid), so one cache serves an sm_89 and an sm_120 card; `--list-devices` shows each card's own arch or
  "needs setup" (and, in `--json`, `arch`, `needs_setup`, `root`, `enclosure`, `note`); `scripts/tinygpu/setup.sh`
  takes `--card UUID`, `--adopt` and `--override NAME=on|off`.
- A run tells the helper its card: it refuses before opening when that card is not the one attached alone, and after
  opening when the card's PCI or subsystem ids, arch or GPU UUID are another card's. `--tinygpu-check` lists each card,
  fails while more than one is attached with the single-device TinyGPU.app, and names each card's overrides.
- Two opt-in Blackwell overrides, off by default, per card, GB20x only, refused unless tinygrad's files are 0.14.0's:
  `gsp_fw_570_190` (GSP firmware 570.190 and Blackwell `nonWprHeapSize` 0x230000, upstream's values) and
  `gsp_resident_at_exit` (a GB20x card keeps its GSP running at exit; Ada always unloads). Not yet run on a Blackwell
  card (docs/tinygpu.md, "Blackwell overrides").
- Farm: an eGPU that fails to open twice in a row is stood down until a person re-enables it (`agent configure
  --enable-device UUID`); `queue`, the Farm tab and `agent doctor` say so and how. The worker moves a card's speed
  history to its new uuid once.

### Changed (TinyGPU, 2026-12-26)
- The TinyGPU uuid scheme (the RTX 4060 Ti's uuid changes once; one-time farm steps in docs/farm.md, "An eGPU on a
  Mac"). A cache set up before this change lists its card as "needs setup" until `setup.sh --card UUID --adopt`.
- `--device` refuses a TinyGPU uuid prefix that matches more than one card (exit 2, naming each); it used to take the
  last match silently.

### Added (TinyGPU phase 6: the eGPU on the farm, 2026-12-26)
- A Mac worker offers its NVIDIA eGPU (TinyGPU back end) as a farm device of its own beside its Apple GPU
  (docs/farm.md, "An eGPU on a Mac"). The worker reads `emfdtd --list-devices --json` (stdout alone), so the
  TinyGPU row is no longer dropped; every device carries its backend (vulkan, tinygpu, cpu) to the coordinator,
  `queue` and the Farm tab, whose device rows now say "Vulkan" or "TinyGPU eGPU".
- `device_locks`, a GPU's own turn: `agent configure --device-lock PREFIX=COMMAND|none` (and the worker's
  `--device-lock`). The eGPU uses `none`: emfdtd's own TinyGPU lock is its turn. An eGPU job never waits for the
  Apple GPU's shared lock (its device check is `--list-devices --backend tinygpu`, no Vulkan call), an Apple-GPU
  job never for the eGPU, and on a worker that takes the coordinator's turn the eGPU needs none. `setup` and
  `local-worker enable` give a recorded eGPU this entry; the agent window keeps it through a Save.
- The doctor's `tinygpu` check (last): `emfdtd --tinygpu-check --json` in a job's environment (the helper's Python,
  tinygrad 0.14.0, TinyGPU.app, the driver extension, tinygrad's app zip, the kernels, the card); passes as not
  offered when no eGPU is.
- `emfdtd --list-devices --backend vulkan|tinygpu`, `emfdtd --tinygpu-check [--json]` (docs/cli-json.md); the
  helper's `--check` and `--prefetch`; `--setup` now takes emfdtd's TinyGPU lock before it opens the card.
- `scripts/tinygpu/setup.sh`: the venv by hash, tinygrad's TinyGPU.app zip seeded through tinygrad's own fetch,
  the kernels compiled (and the GSP firmware fetched), `tinygpu.json`, then the checks. TinyGPU.app and its driver
  stay manual steps; the app is never shipped.
- A job's solver keeps `EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE` (not the helper's test-hook variables).

### Fixed (TinyGPU phase 6)
- A farm cancel SIGKILLed an eGPU job's process group, the watcher then SIGKILLed the helper mid-kernel, and the
  card would not open for 4.3 to 6.3 minutes (the kernel logged a DART InvalidPTE fault: the card read host memory
  the killed process's death had unmapped). Every farm stop of an eGPU solve now sends SIGTERM, waits the
  checkpoint grace (60 s), then SIGKILLs; a cancel writes the checkpoint stop file first; emfdtd stops a TinyGPU
  run cleanly on SIGTERM without `--checkpoint-dir` (exit 143). An eGPU run that fails with "No interface for
  NV:0" takes the device offline for 15 minutes and requeues the job (docs/tinygpu.md, "Recovering a card that
  will not open").

### Added (TinyGPU: the helper watchdog, 2026-12-26)
- A TinyGPU helper stuck inside tinygrad no longer outlives emfdtd with the eGPU and emfdtd's TinyGPU lock
  (docs/PLAN.md, "Helper watchdog"). emfdtd gives the helper the read end of a lifeline pipe and keeps the only
  write end (close-on-exec); the helper forks a watcher process before any import. When the lifeline closes
  (emfdtd died in any way) the watcher gives the helper 30 s to exit by itself (an idle one exits at once, a
  busy one after its kernel in flight, and tinygrad gives the card back) and SIGKILLs it only if it is still
  running then (a hung one); it says which on stderr, and exits when the helper does. The watcher keeps only the
  lifeline and a pipe from the helper, so a helper that dies by itself still ends the run at once.
- Every request now carries a deadline (a protocol change on both sides): the helper stops itself after it,
  printing where it hung (Python's faulthandler timer, which needs no GIL), and emfdtd's error names the request
  and its deadline instead of waiting out its 600 s timeout. Opening the card and the long requests get 300 s,
  a step chunk 20 times its slowest measured time per step with a 60 s floor (settings in `HelperConfig`).
- A test hook (`EMFDTD_TINYGPU_TEST_HOOK=hang:STEP:N` or `crash:STEP:N`, refused unless
  `EMFDTD_TINYGPU_TESTING=1`) hangs a STEP mid-kernel holding the GIL, or kills the helper; the watchdog's
  scenarios (`tg_ref_watchdog`, `tg_card_watchdog`, the helper's `watchdog.feature`) use it.
- Why the grace: the card gate found that a helper killed while it has the card open leaves the card
  unopenable at once, for a time not yet measured (open again within about 40 and 11 minutes the two times),
  while the lock reads free, so the next run fails at once; the first watcher killed at once and wedged the
  card after a farm cancel. A really hung helper, or one stopped by its deadline, still costs the card this way
  (docs/PLAN.md, "Helper watchdog").

### Added (window: support link, 2026-12-26)
- A "Support this project (Ko-fi)" link at the end of the Preview tab opens https://ko-fi.com/zrecore in the
  browser (donations help cover equipment, development tools and testing); the usage text (`emfdtd` with no
  arguments) ends with the same address.

### Changed (faster setup: the board's dielectric and the update coefficients, 2026-12-26)
- The dielectric fill tested every cell column against the board outline and its cutouts once per dielectric z
  plane; it now tests each column once. An 81 M-cell coupon's dry run takes 1.8 s instead of 3.4 s (peak memory
  unchanged).
- The update coefficients, which every CPU and GPU run builds before its first step, are built on all the run's
  threads instead of one. With both changes, runs capped at 100 steps on 4 threads: a CPU run of a 34 M-cell coupon
  takes 17.7 s instead of 20.7 s, the TI board at 63 cells per wavelength 7.2 s instead of 7.7 s, and a GPU run of
  the 81 M-cell coupon 10.9 s instead of 16.7 s. Results are identical: S11, mesh.json and every field
  file byte for byte (`scripts/bit_identical.sh`, CPU and GPU, and a wideband dielectric run), the dry run's JSON,
  and the coefficients themselves at 1, 2, 3 and 9 threads.

### Fixed (farm: waiting for a job, a failed job's reason, 2026-12-26)
- `scripts/farm_wait.py` first reads what the audit log already says: a job that ended between `submit` and the
  start of the wait (a refusal a fraction of a second after it ran) ended it never; now at once. A pause that a
  later resume or retry made live again does not count.
- A failed job's reason lists the solver's last three lines newest first: the solver prints its refusal last,
  after notes longer than the 200-character reason, and oldest first the refusal was cut off (seen on a wideband
  dielectric job sent to a GPU worker, which the solver refuses).

### Fixed (farm agent: macOS Local Network hint, autostart that recovers, 2026-12-26)
- Autostart no longer leaves a worker offline when the coordinator is not reachable at login (Wi-Fi not up yet, the
  coordinator off): every entry (launchd, systemd, Task Scheduler) runs the new `agent start --wait-for-coordinator`,
  which starts the worker anyway when the only failed check is an unreachable coordinator; the worker keeps trying by
  itself. Any other failed check still refuses, and `agent start` typed in a terminal still refuses at once. An entry
  installed earlier needs `agent autostart on` again, which now works with that entry loaded: on macOS it unloads the
  old job before loading the new one (macOS 15 answered the second bootstrap with "5: Input/output error", leaving the
  rewritten plist and the old job loaded; found on mbp-intel).
- The worker writes one log line per try to reach the coordinator, with the next pause; pauses are 1 s doubling to
  30 s as before, now shortened at random by up to 20 %, and they start again from 1 s after a session that had
  connected (before, only after one that ended without an error).
- macOS: when the coordinator is unreachable with errno 65 ("No route to host"), 51 or 64, `agent doctor`'s fix (the
  window's "What to do"), the failed `agent start` and the worker's log line and last error say that an agent started
  by launchd needs the Local Network permission for the Python that runs it (named), where to grant it, and that a
  Terminal start working while the start at login fails is the telltale (found on mbp-intel, macOS 15). Tested by simulation (fake clock, an in-process coordinator stopped and restarted);
  a real login on a Mac with the new entry is not yet checked.

### Changed (faster setup, less memory for the field-size estimate, 2026-12-26)
- Every run printed its saved-field size by building the whole far-field box plan and a set of every forced copper
  edge, only to count them. It now counts them: on an 81 M-cell coupon a dry run takes 3.8 s instead of 5.3 s and
  peaks at 1.04 GB instead of 1.70 GB; on the TI board at 63 cells per wavelength 1.96 s instead of 2.21 s and 127 MB
  instead of 316 MB. Where the lists are needed (the window, `--keep-fields`, the far field) they are built without
  search trees and allocated once (a TI run that keeps its fields peaks 75 MB lower). Results are identical: S11,
  mesh.json and every field file byte for byte (`scripts/bit_identical.sh`, CPU and GPU), and the dry run's JSON.

### Added (a wideband dielectric model, opt-in, CPU only, 2026-12-25)
- The setting `dielectric_model` (group PCB): `constant` (the default, unchanged: each layer's loss tangent is one
  conductivity at the band center, exact only there) or `wideband`, a causal Djordjevic-Sarkar permittivity
  through each layer's permittivity and loss tangent at the band center. The solver runs it as 1 to 4 Debye poles
  shared by the whole run, fitted over the sweep, plus a small conductivity, through an auxiliary-equation update
  on the edges where the board is. The loss tangent then stays within a few percent of flat over the sweep, where
  the constant model's is f0/f times too large or small (5.5 times at the bottom of a 0.5-5 GHz run); the
  permittivity falls by about 1.5 x er x tan d per decade, as causality requires. At the band center both models
  are the same.
- The CPU solver only for now: a wideband run on a GPU (Vulkan or TinyGPU) is refused with a message saying to
  run it with `--cpu`; in the window "Run on: the farm" is refused the same way and "the farm, on a CPU" runs it.
  The run notes list the poles, the fit's worst error over the sweep and the memory the dispersive region adds;
  a sweep of about three decades gets a WARNING (the fit is then more than 5 % off). The corner frequencies of the
  Djordjevic-Sarkar curve (1 kHz, 1 THz, assumed) are in `data/fab_profiles.json`.
- With `constant` every result is bit-identical to the build before (`scripts/bit_identical.sh`). The CPU
  checkpoint format is now version 2 (it carries the pole state); a checkpoint of version 1 is refused with both
  version numbers.

### Added (TinyGPU back end: the solver on an NVIDIA eGPU attached to a Mac, phases 1-4, 2026-12-26)
- An optional back end for macOS (`src/fdtd_tg/`): our step kernels in CUDA, compiled once at setup, launched through
  tinygrad 0.14.0's runtime and the TinyGPU driver extension in a helper process. `emfdtd --list-devices` lists the eGPU
  when the helper is configured, without opening it; `--device` picks it. Setup and traps: `docs/tinygpu.md`.
- Checked on an RTX 4060 Ti over Thunderbolt 4: S11 within 4e-9 of the Vulkan solver on the patch board, a paused and
  resumed run byte-identical, the engine scenarios pass. Not yet compared: the field files (slice, volume, NTFF) against
  Vulkan. The shared GPU model (`fdtd_gpu::DeviceModel`) leaves the Vulkan path bit-identical. The farm does not use
  TinyGPU devices yet (planned).
- Phase 4: the TinyGPU engine against the Vulkan engine on the Mac's own GPU (`ctest -L tg_cross`, in
  `check.sh --gpu`): fields within 5.3e-8 of the run's peak, port voltage 9.3e-8, phasors 3.0e-7, S11 at 22 % of its
  allowance, on both Apple drivers. On the 34 M-cell benchmark the card's S11 is within 4.3e-7 of the RTX's own Vulkan
  run (the absolute gate chosen for it; 1.6e-6 relative at the dip). A SIGTERM to `emfdtd`'s process group now pauses
  the run with a checkpoint (the helper has its own group) instead of killing the helper, and the GPU lock stays held
  until an orphaned helper has released the card.

### Fixed (a fitted part or port over copper that reaches into its gap, 2026-12-26)
- A fitted part's cells run from pad box to pad box, so where copper of one conductor reaches into the gap (a
  shunt part's ground pad in a pour that fills up to the clearance from the other pad) the cells over it had both
  ends in that conductor and carried no voltage: the part held its value times the fraction of the gap not over
  copper (L the same, C the inverse), and nothing warned. A 50 ohm test box with two thirds of its gap over the
  pour read 16.73 ohm; it now reads 49.94 ohm at 0.5 GHz (50.00 fitted to f = 0). Those cells now go back to
  copper, the part is spread over each strip's open length, and a `CHECK part strips` note says how much of the
  gap lay over copper (a `WARNING:` when the copper belongs to neither pad, or when copper joins the two pads:
  the part is shorted in the model; `emfdtd-farm submit --strict` refuses both). Driven ports, single-strip
  ones included, get the same: their source and impedance are spread over the open length (`CHECK port strips`). Models of boards with such a part or port change; every other run
  is bit-identical (`scripts/bit_identical.sh`, and the dry runs of every tracked snapshot).
  Of 228 saved models here, 38 gain a note and 25 change (out/ only; the frozen coupon C and D models do not).

### Fixed (build against LunarG's macOS SDK, 2026-12-26)
- Binaries built against the SDK's `vulkan.framework` had no rpath to it and aborted at launch ("Library not loaded");
  CMake now adds the framework's folder to the build and install rpath. Homebrew's loader is unaffected.

### Fixed (a port across two rounded pads, 2026-12-25)
- A driven port that spans two pads, as the plugin's "select two pads" flow makes it (as wide as the pads
  overlap), now gets the strip check fitted parts have had since 2026-12-05. On rounded or cut pad corners the
  outer strips start off the copper. They used to count in the port's impedance, so its reference read
  Z n / n_live, and part of the source drove strips that lead nowhere. In a test box with 7 of 8 strips live,
  S11 into a 100 ohm load differed from square pads by 0.022 to 0.029 over 1 to 3 GHz; it now differs by 0.006
  to 0.016. The dead strips are left out, the port's impedance and source are spread over the live ones, and a
  `CHECK port strips` note says so. A port none of whose strips reaches the copper at both ends (its ends
  placed short of the copper) is left as it was, with a `WARNING: CHECK port strips` that `emfdtd-farm submit
  --strict` refuses. Parts and driven ports share one function for this. Models of boards fed through such a
  port change; runs with vertical ports, single-strip ports or no dead strips are bit-identical
  (`scripts/bit_identical.sh`, which now has an in-plane port case).
- The wide-port note no longer says the radiation efficiency is overstated: an overstatement is not shown,
  since the efficiency divides by the accepted power summed strip by strip, not by (1 - |S11|^2)
  (docs/trust.md keeps what was measured). The |S11| apparent-loss warning stays. Text only: S11 and
  mesh.json are unchanged.

### Added (port voltage record, 2026-12-25)
- The setting `port_record` (Run, Advanced; off by default). With it on, a finished run also writes
  `port_record.f64` in its folder: the driven port's voltage, source voltage and strip voltages at every time
  step, as float64 columns after a small JSON header (8 bytes times 2 plus the strip count per step: 24 MB per
  million steps for a one-strip port). It is output only: S11, `mesh.json` and the field files are byte-identical
  with it on and off. A run resumed from a checkpoint writes the whole record, the same bytes as a run left
  alone. It works on every engine (CPU, Vulkan, TinyGPU), since it reads the run's result and not the engine. The summary gets a `port record:` line and the JSON document a `port_record` object (`null` when off).
  The farm does not return the file yet.
- `scripts/port_record.py`: `info` shows a record's header; `check RUNDIR` recomputes S11 from the record and
  compares it with `s11.s1p`; `scan` reports the envelope's decay rate and loaded Q, the decay in each third of
  the ringing, envelope nulls and the beat of two close modes, the modes in the ringing, and a short-time
  spectrum (`--json`, `--stft-csv`). It always says the smallest mode spacing the record can show. `scan`
  needs numpy. Its `--selftest` runs in CI.

### Added (troubleshooting tools, 2026-12-25)
- `scripts/mesh_sensitivity.py`: which mesh features move with a run's resonance, over many meshes of one board.
  `manifest DIR...` lists run folders grouped by recipe; `map MANIFEST.csv SNAPSHOT.json OUT_DIR --band F0 F1`
  ranks the copper findings (bridges, breaks, floating pieces) and copper-edge snaps against the resonance
  (rank correlation, a permutation test across the whole family, leave-one-out) and draws a map of the board. It
  refuses a group whose runs have identical meshes. It finds candidates for a held-lines test, never a cause.
  Make the runs with `--set check_lines_per_kind=0` so every finding is listed. Needs numpy.
- `scripts/farm_wait.py JOB...`: waits until farm jobs end and exits at the first pause (status 3) or failure
  (1), or when all are done (0), so a background wait wakes its caller. It replaces a `tail -F | grep` watch
  that never exited (docs/lessons.md 56).
- Both have a `--selftest`, run in CI.

### Changed (GPU step: the absorbing boundary is computed inside the field updates, 2026-12-24)
- The absorbing-boundary (CPML) terms are now added inside the H and E updates instead of in six separate GPU
  passes after them. GPU runs are faster on the development Mac: 19 to 28 % on 3.7 to 8.0 M cell boards and 6 to
  11 % at 46.5 M cells (KosmicKrisp and MoltenVK). The prototype measured 13 to 22 % on an RTX 4060 Ti and a
  Radeon Pro 555X.
- Results move at the rounding level only: S11 differs from the previous build by at most 4.3e-8 relative on the
  sample boards, because the compiler contracts the changed expressions into fused multiply-adds differently.
  With every update marked `precise`, the old and new steps agree bit for bit (a GPU test checks this). Runs made
  before this change are not bit-identical to runs after it.

### Changed (GPU runs submit once per step chunk, 2026-12-21)
- On a discrete GPU each 16-step chunk of a run was three GPU submissions waited for one after the other, plus two
  per recorded field list; the copies and field updates now go into the one step submission. Results are the same
  bit for bit. Measured on an RTX 4060 Ti with fields recorded (as the window always does): 2.25 times faster at
  0.26 M cells, 1.47 times at 0.88 M, 1.08 times at 2.4 M; on the development Mac's GPU 1.24, 1.06 and 1.02 times.

### Added (the CPU solver uses several cores, 2026-12-20)
- The CPU solver, the far field and the CPU drawing run on several threads through one shared primitive; the
  result is the same bit for bit at any thread count (checked against the single-threaded build on S11, the mesh
  and every field file). By default each uses 75 to 80 % of the computer's processor threads (the nearest whole
  number; 6 of 8 on the development machine, where a CPU solve is 3.3 times faster at 6 threads than at 1).
- Setting "CPU threads" (Run, Advanced; auto or 1 to the computer's logical processors), saved for the person,
  not with the board; flag `--threads N|auto` and environment `EMFDTD_THREADS` (flag over environment over
  setting). The run summary has a `CPU threads:` line and Settings shows the count in use.
- Farm: `agent configure --cpu-threads N|auto` sets the thread count of a worker's CPU jobs.
- A CPU solve and the window's CPU drawing share one thread budget, so they no longer oversubscribe the cores
  (the solve ran 38 % slower beside the drawing). The window finds the split itself: the drawing uses threads only
  while it draws the 3D view, and only as many as its picture needs, measured as it draws (fewer than half the
  budget); with the automatic count it also measures whether the solve is faster with them taken from it or added
  on top of the budget, and keeps the faster (on a 12-thread test machine adding was faster: the solve lost 12 %
  instead of 23 %, with a sharper view). The run summary says what the solve used.

### Fixed (found by Clang's thread-safety analysis, 2026-12-20)
- The farm client could read from the invite tool's process while the window was stopping and destroying it.
- The window read a run's result every frame without its lock while the solve thread replaced it at the end.
- `scripts/with_cpu_lock.sh` version 2: `-c CORES` lets jobs share the machine's CPU queue within a core budget;
  the liveness check no longer depends on the caller's time zone or language; a waiter keeps its place; every
  grant and cleanup is logged. Older copies of the script still share the queue safely.
- CI: a ThreadSanitizer job and a check that threads start only through the shared primitive.

### Changed (accessibility settings follow the person, 2026-12-17)
- The view and accessibility settings (appearance, reduce motion, high contrast, reduce transparency, spoken
  progress, text size, font, the slice and 3D panels, the field colours and the 3D colour map) are saved for the
  person, in `preferences.json` in the user's configuration folder, as soon as one is changed in the window, and
  apply to every board. A board's `settings.json`, a run's record and a saved profile no longer carry them; an
  older board file that does is still read, and the skipped settings are named once. "Reset accessibility
  settings" puts them all back to following the system; "Reset all to defaults" now resets only the board's.
- Settings group "View" is headed "View and accessibility" in the window (its name in `--list-settings --json`
  is unchanged).

### Added (plots that can be read without seeing them, 2026-12-17)
- The S11 plot has a readout cursor: point at the curve, or Tab to the plot and use the arrow keys (Page Up and
  Page Down jump a tenth, Home and End go to the ends); it shows and reads out the point ("2.430 GHz, -12.4 dB").
- The Smith chart and the impedance plot have the same readout cursor, read out as "2.430 GHz, impedance 48.2
  minus j3.1 Ω, VSWR 1.07"; on the Smith chart the mouse picks the nearest point of the curve; the three views
  share one cursor. The Smith chart's words no longer overlap at large text sizes or run off the right edge
  (they go under the chart when that leaves it bigger), and the two band-end labels no longer cover each other.
- "Show as a table" lists the S11 views' numbers, one row per frequency (|S11| in dB, impedance, VSWR); a screen
  reader steps through the rows.
- The field slice has a scale bar in millimetres.
- Setting "Differentiate without color" (follow the system, or on or off): the S11 curve gets marks, the
  reactance in the impedance plot is dashed, and the field legend marks values with + and −.

### Fixed (plot text at large text sizes, 2026-12-17)
- The S11 and impedance plots placed their text at fixed pixel offsets, so at 200 % text the -10 dB label ran
  under the legend, "-30" sat on "2.04", channel names overlapped, the axis title was cut off and the view
  buttons ran off the pane. Margins now follow the text size, the y axis has its title above it, numbers that
  would touch are left out, curves stay inside the plot and the buttons wrap.

### Added (accessibility, 2026-12-17)
- The field slice and the 3D view work from the keyboard: Tab to the picture, then the arrow keys pan the slice
  or rotate the 3D view 15° (Shift+arrows pan it), + and - zoom, Home resets or refits; the focused picture
  shows a focus ring. Setting "Keyboard focus ring": while using the keyboard (default), or always (it stays
  after a mouse click).
- Settings "Reduce transparency" (follow the system, or force it on or off) and "Spoken progress" (how often a
  screen reader announces a running simulation: every 10 %, every 25 % or only at the start and end).
- A screen reader now finds the window's structure: the Settings and the Run and results panes as groups, a
  heading per settings group and per section, the tab strip as a tab list with the selected tab's panel, and the
  model's notes as one list named with its count, which can be stepped over. Sliders report their number, range
  and step and can be stepped up and down; greyed-out controls are announced as unavailable; a section says
  whether it is open; an error is announced at once; a status line keeps its place when its text changes.
- `--ui-a11y-act KIND:NAME` (click, focus, increment, decrement, set:NAME=VALUE) and `--ui-keys K,K,...` ask a
  control what a screen reader would, or press keys, before `--ui-screenshot`; `--ui-prefs FILE` names a
  preferences file for such a check. `scripts/a11y_lint.py` (in `check.sh` and CI) fails when the window draws a
  control without recording it for a screen reader.

### Fixed (screen readers and the keyboard, 2026-12-17)
- The five sections that open and close ("Parts and nets in the model", "Sweep a setting", "Field probes", "Fine
  cells in narrow gaps", "Before you run") were missing for a screen reader, so they could be neither found nor
  opened. The legend toggles, the saved profiles in "Load one of my profiles" and "Fetch and open" were missing too.
- A screen reader's press on a control scrolled out of its pane did nothing (it clicked where the control would
  be, outside the pane): the control is now scrolled into view first. Moving the screen reader's cursor to a
  control now moves the keyboard focus there.
- Tab and the arrow keys moved between the two panes as unnamed items and reached a pane's controls only after
  Space on it; they now go through the controls of both panes and the settings list in order.

### Changed (the window's labels use unit signs, 2026-12-16)
- Impedances, part values, the Smith and impedance charts and setting units read "Ω" instead of "ohm", a body's
  permittivity "εᵣ" instead of "epsilon_r", angles and phase "°" instead of "deg", copper thickness "µm" instead of
  "um". The command line, `--list-settings` (also as JSON), `summary.txt` and the model's notes are unchanged.

### Fixed (KiCad names and long rows in the parts lists, 2026-12-16)
- A net name with a character KiCad stores escaped ("SDA{slash}20") is shown as KiCad shows it ("SDA/20") in the
  window; the command line and `summary.txt` keep the stored name, which is what `--nets` takes.
- A long part value no longer runs under its drop-down: it wraps and the drop-down moves to the next line. The net
  checkboxes flow onto several rows instead of one row running off the pane.

### Fixed (math symbols and unit signs in the window, 2026-12-16)
- The window drew any character past Latin-1 as "?": a part value such as "600Ω" or "1.0μF" (with a Greek mu)
  read "600?" and "1.0?F". It now loads Greek, punctuation, sub- and superscripts and a list of math symbols and
  unit signs (both Ω, both µ, ≈ ≤ ≥ ∂ ∇ √ ∑ ∫ and more), with the system's symbol fonts behind its UI font for
  the ones that font lacks (macOS: Apple Symbols and Geneva). Equations are drawn on one line; stacked fractions
  are not supported.
- `--ui-screenshot ... --ui-a11y-dump` also exits 1 when the window's text has a character its fonts cannot
  draw, and names it; the part values in the parts lists are now read out by a screen reader.

### Fixed (Greek mu in part values, 2026-12-16)
- A part value written with a Greek mu ("1.0μF", U+03BC) was not read, so that capacitor or inductor was left
  out of the model; it is now read like the micro sign ("1.0µF"). No saved board here uses it, so no result
  changes.

### Fixed (building from source, 2026-12-16)
- Editing a file that a GPU shader includes (such as the parameter block shared with the C++ code) now recompiles
  that shader. Before, only an edit of the shader's own file did, so a build could run new host code against old
  shaders. The compiled shaders are byte-identical to the previous build's.

### Changed (GPU steps 11 to 17 % faster, and up to 5.7 times on grids the Mac's GPU handled badly, 2026-12-15)
- Each part of a GPU time step now launches one GPU thread per element it updates (the field nodes, each absorbing
  boundary slab, the ports), capped at the device's limit, instead of a fixed 8192 thread groups. On the Mac the
  fixed size made some grid shapes run up to 4.8 times slower, depending on where the field arrays landed in GPU
  memory, so two runs one cell apart in resolution could differ that much in speed. Mac, same machine and batch, old
  and new build alternated: a 3.7 M-cell board 3.04 to 2.66 ms per step, the 8 M-cell patch sample 6.08 to 5.41 ms,
  a 46.5 M-cell run 29.0 to 24.1 ms, and a 43 M-cell run that hit the slow case 127.8 to 22.4 ms. On the PC the
  RTX 4060 Ti was 4 to 14 % faster on the same cases and the Radeon Pro 555X 7 to 17 % (it allows only 65535
  groups, so its large grids loop past the cap). S11, mesh and every field file are byte-identical to the
  previous build on both Apple drivers, the RTX and the Radeon (`scripts/bit_identical.sh`).

### Changed (a run starts its first step 7 times sooner on the PC, 2026-12-14)
- The setup before the first step built the solver's update coefficients three times (for vacuum, then the
  materials, then the forced conductor edges) and looked every edge up in a hash set; they are now built once,
  when first needed, in one pass without lookups. On a discrete GPU the setup also read the material words back
  from the GPU's staging memory, which the CPU does not cache; it now writes each word once. An 89 M-cell model on
  the PC's RTX 4060 Ti reached its first step in 13 s instead of 94 s (a 480-step run in 30 s instead of 111 s,
  35 s instead of 116 s for the whole process); on the Mac the setup went from 10 to 5 s on 46.5 M cells. S11 is byte-identical to the
  previous build, and host memory is unchanged.

### Changed (GPU boundary layers 22 % faster on the RTX, 2026-12-14)
- The absorbing boundary on the x walls updated its elements in an order that made every GPU memory access separate; it now walks the layers first. A step of an 89 M-cell model on the RTX 4060 Ti took 35.8 ms instead of 45.8 ms, with S11, mesh and fields byte-identical to the previous build on two GPUs (the stock build on the PC: -21 %). On the Mac's GPU the step time did not change measurably (about 30 ms on a 46.5 M-cell model, old and new alike). GPU checkpoints written before this change are refused (format 3), since the boundary state is stored in the new order.

### Changed (checkpoints streamed to the file, 2026-12-13)
- A checkpoint goes from the engine straight to the file instead of being built in memory first, and a resume reads it once and frees it when the engine has it. On the Mac (41 M nodes, separate-GPU path forced) a run writing checkpoints peaked at 1.82 GB instead of 4.09 GB (the same as without checkpoints) and a resume at 2.93 GB instead of 5.13 GB; on the PC the largest job's checkpoint had added 11.3 GiB. The file format is unchanged and results are bit-identical; `estimate.host_bytes.checkpoint_*` is now the resume's figure, so the farm reserves about half as much for a job that can pause. On the PC the 239 M-cell job peaked at 7.75 GiB instead of 19.07 GiB. The bytes pass through a 4 MiB buffer on the way: read straight from a discrete GPU's staging memory, which the CPU does not cache, the first version wrote at 10 MB/s on the PC instead of 200 MB/s.
- `--checkpoint-every` counts from the first step, not from the start of the setup: a long setup no longer triggers a checkpoint at step 16 that a resume would not use.

### Changed (much less host memory for a GPU run; the run states its memory, 2026-12-13)
- A GPU run no longer keeps the CPU solver's arrays: the fields and CPML arrays are allocated on first use, and the GPU setup frees the coefficients once it has packed them. On the Mac a 41 M-node run went from 5.73 GB to 1.65 GB of host memory at its peak, at the same speed and with bit-identical results (`scripts/bit_identical.sh`, new: compares two solver builds byte for byte).
- Every run's summary and `--json` state the process's host memory peak; the dry run states the host memory a run needs per backend (`estimate.host_bytes`), and a headless run warns when that is more than the computer has available.
- On a separate GPU the large buffers no longer keep a full copy in system memory (it is made only to read a field back or write a checkpoint, then given back); small buffers read every step keep theirs. Results are bit-identical; with the separate-GPU path forced on the Mac, a checkpointed 41 M-node run took 4.09 GB instead of 9.25 GB with the previous release.
- The farm holds a job a worker does not have the RAM for (workers report their available RAM).
- Fixed: the far-field recording wrote unset padding bytes, so two identical runs wrote different files.

### Changed (the field slice the same way up as KiCad, 2026-12-12)
- The Field slice tab draws the board with y down, as the Preview tab and KiCad do (it was upside down). The board outline, power-flow arrows, surface current and drag-to-pan follow; the CPU and GPU renderers share the change. No solver number changes.

### Fixed (ctest runs the shell-script tests on Windows, 2026-12-12)
- `cli_json`, `checkpoint_cli` and `keep_fields_cli` ran as bare `.sh` files, which ctest on Windows cannot start (BAD_COMMAND). On Windows they now run through Git for Windows' `bin/sh.exe` (found next to `git.exe`, override with `-DFDTD_TEST_SH`), with the Python passed in `PYTHON` (`-DPython3_EXECUTABLE`); without either they show as disabled, not failed. The three scripts call `${PYTHON:-python3}`, so macOS and Linux are unchanged.

### Fixed (the farm bundle script and the keep-fields check under Git Bash on Windows, 2026-12-12)
- `scripts/package_farm_agent.sh` passes its own check under Git Bash: paths inside the Python checks are given in Windows form (`cygpath -m`), the standard library's `DLLs` folder counts as standard library, the agent revision is compared without the CR Windows Python prints, the status line is compared with forward slashes and lowered with `tr` (Git for Windows' grep 3.0 aborts on `-i -F`), and the launchers' CRLF line ends are counted byte for byte.
- `scripts/keep_fields_check.sh` compares the recorded far field without carriage returns (on Windows the solver's stdout ends lines in CRLF).

### Changed (fine cells in narrow gaps on by default in the window; the preview the same way up as KiCad; a guide to speed and quality, 2026-12-11)
- The window now refines every narrow gap between two nets near a port by default (6 cells across, the box it already suggested), so a run from the plugin no longer reads a coplanar feed's impedance low (3 cells across: 15 % low, 5 cells: 8 %) unless the user switches a gap off. It costs time (on a coplanar-fed test board about 9 times: the smallest cell sets the time step), and the estimate shows it before the run. A run started at once by Simulate gets the boxes too, and each applied box is a run note. A choice is saved only when the user makes one; entries saved before, which the old window wrote as off for every gap it showed, are not read as choices. The command line keeps `--refine-gaps` off by default for now. The gap note's advice now says six cells across, as applied.
- The Preview tab draws the board with y down, as KiCad does (it was upside down). The field slice is unchanged.
- New user guide `docs/speed-and-quality.md`: what makes a run slow or accurate, each control's cost and measured effect, a fast and a quality recipe, and how to check a result, with screenshots; written for people new to antenna design.

### Changed (one-pad refusal names zones in quotes, 2026-12-11)
- A one-pad port refused over a zone without copper names the zone in quotes, as the DRC lines do ("the zone 'GND B.Cu' on B.Cu"), and a zone with neither a name nor a net as "an unnamed zone".

### Changed (KiCad's check reads the open board, 2026-12-11)
- The DRC before a run now checks the open board as KiCad holds it (kipy's `get_as_string`, which writes no file), with its unsaved edits and its fill as they are, so it judges the copper the run uses: a board filled but not saved is checked correctly without any refill, and a fill that went stale in memory (copper moved after the last fill) is judged as it is (a track through a pour is a clearance of 0, a cut a missing connection). A second copy is refilled at the same time, only to name in the run's notes where a refill would change a zone's copper by 1 mm2 or more, with the sizes (a line, not a stop; the refill has half the time the window waits). A worker asked to end stops both kicad-cli runs. The project's files are still never refilled, saved or written. A KiCad that cannot hand the board over gets the saved-file check below, and the notes say why. The plugin waits up to 60 s for KiCad's answers (an 83 MB board takes 2.3 s; kipy's own limit is 2 s).

### Fixed (KiCad's check on a board filled but not saved, 2026-12-11)
- The DRC before a run checks a copy of the saved files, and KiCad saves a board as it is in memory: a board whose zones were filled but not saved reported every item on their nets as not connected (a generated coupon: 204 GND items) while the run itself used the filled copper. When a copper zone holds copper in the open board and none in the saved file, the plugin now fills the copy's zones before the check (`kicad-cli pcb drc --refill-zones`, never `--save-board`; the user's files are not touched), and the window says which zones these were and to fill and save the board: a line in the run's notes, not a stop. What stays unconnected after the fill still stops the run. A zone with no copper in the open board is never a reason to fill (the run has none there, so its missing connections must still stop it); a zone the fill reaches anyway, with no copper in the open board, stops the run as not checked. A fill that fails says that the check did not run and why. Results of the earlier way of checking are not reused (the method is part of each result's key). The open board is still never filled by the plugin; whether to do that before every run is the user's open question (`docs/ux.md`).

### Changed (re-pinning a farm solver, 2026-12-10)
- A stale farm solver's fix-it text (`scripts/check.sh`, `solver_rev_check.py --agent`) and `docs/farm.md` now say: copy the new build to a new path named by its revision and run `agent configure --solver NEW_PATH`; an idle worker switches and reconnects at its next heartbeat, with no restart. The old advice, copy over the pinned path and restart, left a worker advertising the old build while it would run the new file until it reconnected (seen 2026-12-10).

### Changed (slab copper without a thickness, 2026-12-10)
- Slab copper (`copper_model=slab`) asked for on a copper layer with no thickness is now a WARNING, not a plain note, and says how to give one (the stackup's copper thickness, or `copper_outer_um` / `copper_inner_um`). `submit --strict` refuses it ("copper asked for as a slab that stays a sheet"): such a run is the sheet model under another name. Four runs were void this way on 2026-12-08 (`docs/lessons.md` 45).
- The help of the outer and inner copper thickness settings and of `copper_model`, and `docs/ux.md`, no longer say the solver only uses zero-thickness sheets: the thickness is used by the solver when the copper model is slab, and the help gives the measured slab shifts (a 50 ohm grounded coplanar line: effective permittivity -5.5 %, impedance -7 % against sheet; an inverted-F: resonance about +0.6 %).

### Added (one-pad port in the KiCad plugin, 2026-12-09)
- Selecting one pad and running Simulate (or opening the window) makes a thin vertical port (width 0, the convention validated 2026-11-20) from the pad to the copper on the next layer toward the inside of the board, as `docs/ux.md` (Port definition) decided. Two pads still make a gap port. The pad is checked before anything starts, and the action is refused with the reason in KiCad's Messages dialog for: no copper under the pad, copper of the pad's own net under it (a short), a through-hole pad, a board with one copper layer, or more than two pads. A refused pad is never replaced by an earlier export's port.
- When the copper under the pad is a zone that holds no fill in the open board, the refusal names the zone and says to fill the zones (Edit > Fill All Zones), or to select two pads if they were already filled. A board saved with `(fill yes)` and no fill data opens in KiCad as filled with no polygons, so the zones' polygons are read rather than their filled flag. Scenarios in `plugin/tests/features/one_pad_port.feature`; tried in KiCad on a coupon board.

### Added (NanoVNA V2 reader and calibration guide, 2026-12-07)
- `scripts/vna/nanovna_v2.py`: S11 from a NanoVNA V2 over USB into Touchstone files (`info`, `cal open|short|load`, `sweep`), with the one-port calibration done on the computer, since the device's own calibration cannot be read over USB. Written from the maker's documentation of the USB interface (clean room: the device firmware and the usual host programs are GPL); standard library, pyserial optional. Scenarios against a fake device on a pseudo-terminal (`scripts/vna/nanovna_selftest.py`, in `check.sh` and CI).
- `docs/nanovna-v2.md`: which part of the kit is OPEN, SHORT and LOAD, and the calibration step by step with the menu before and after each tap, from a real calibration (photos without location data).

### Added (fab-output check, 2026-12-07)
- `scripts/gerber/fab_check.py`: the files sent to the board maker against the simulated snapshot, before ordering: copper per layer (a FAIL names where it differs), vias against drill holes, notes on two-pad parts (a link not drawn, a broken net tie, copper across a part's gap) and on the stack, and the board thickness to order; `export` makes the files from a refilled copy first. Unreadable or mismatched input is NOT DONE, never a pass. Scenarios in `scripts/gerber/fab_check_selftest.py`; `docs/sanity-checks.md`, "Before ordering".
- `scripts/bdd_check.py` works on Windows: it named files with `\` there, so no file matched its baseline and every bare test was reported as new (seen in a farm task job on the Windows PC, 2026-12-07); it also reads files as UTF-8 rather than the system code page.
- CI installs NumPy (2.0.2, BSD-3-Clause; dev only, not shipped) and runs the Gerber tools' scenarios (`scripts/gerber/selftest.py`, `fab_check_selftest.py`), which before ran only locally.

### Added and fixed (farm agent's Python, 2026-12-07)
- `agent configure --python PATH` (`python` in `agent.json`): the Python the farm worker runs on, so a task job's `python3` can have the packages it needs (a venv; managed Pythons refuse `pip install`). Kept on reconfigure and through the agent window's Save; `--python ""` clears it. A new `python` doctor check (runs, 3.9+, TLS 1.3); `agent start` refuses a bad one. `docs/farm.md`, "The agent's Python"; `docs/farm-setup.md` 6d.
- Changed: `agent configure` with a saved configuration changes only the flags given and keeps the rest (`agent configure --python PATH` alone works; before, every setting had to be given again, and one left out was dropped). New `--no-cpu-slot` and `--no-task-jobs` switch those off. `--json-in` still replaces the whole configuration, and is (with the Farm window) the way to clear a limit now that leaving a flag out keeps it. With nothing saved, the refusal says so.
- Fixed: the agent read a process's command line with `ps -o command=`, which Linux cuts to `$COLUMNS` (80 on the CI runner): a long path could hide `emfdtd_farm.py ... --from-agent`, and the new launcher scenario failed in CI. It now asks for the full line (`ps -ww`).
- Fixed: the agent recognised its worker by pid, which is wrong when the started process is a launcher whose child is the worker (a Windows venv's `python.exe`): `start` waited its full 10 s, `status` said "not connected" while it was connected, and on macOS and Linux `stop` killed the launcher and left the worker running. It now matches by a token the worker echoes, shows the worker's pid, and signals and waits for both. `agent status --json` gains `launcher_pid` and `python` (additive).

### Changed (0 ohm parts in the sanity checks, lesson 42, 2026-12-06)
- A part-tolerance WARNING is never folded into the "N more part(s) not shown" line: three 0 ohm links near the port's impedance sort first and would otherwise hide a real warning (a 5 % resistor next to the port); every warning is printed whatever `check_lines_per_kind` is, and the other lines fill what is left.
- The `CHECK part tolerance` line of a 0 ohm part (modelled as a flat short) now sizes the series inductance the model leaves out: an assumed range for its package, read from its pad spacing (`zero_ohm` in `data/part_tolerances.json`), its reactance at the band centre, the |S11| change that alone makes against a matched port, the note that a resonance multiplies it, and the remedies (a trace or net tie, a characterized part, a bench measurement, then `--part REF=l..n`). It is a WARNING, listed first, when that reactance is near the port's impedance (an 0402 at 2.45 GHz is). A short the user set is named as such.

### Added (dielectric loss note, lesson 37, 2026-12-07)
- A run whose model has a lossy dielectric and whose sweep is wide gets a note: dielectric loss is exact only at the band center f0, and over the sweep the model's loss is f0/f times a real laminate's, with the ratio at both ends of the reported sweep (for example 6.47x at 0.425 GHz and 0.478x at 5.75 GHz for a 0.5-5 GHz band at the default sweep margin), and what to do before trusting a low-band resistive reading through a line. It appears when f0/f at either end is outside 0.8 to 1.25: the narrow built-in bands (2.4 GHz, sub-GHz, a single UWB channel) stay quiet at the default margin, while the wider ones (Wi-Fi 5 GHz and 6 GHz, UWB channels 5 to 9) get it. A plain note (not a `WARNING`), so farm preflight is unchanged.

### Changed (farm coordinator, lessons 36 and 40, 2026-12-06)
- A farm solve without an estimate (dry runs and task jobs aside) no longer takes an idle device far slower than one it may use: it waits for the faster one when that is more than `serve --max-slowdown` times faster (default 4; 0 restores the old rule), and says why and how to avoid it (send the estimate, or pin). A busy device is now expected to free by its worker's time ceiling at the latest.
- `submit` does not send a job whose stop rule cannot be met within `max_steps` (its dry run's floor: the pulse or three periods of the slowest signal), so it would be cut short with S11 incomplete, unless the job sets `max_steps` itself.
- The series harness (`scripts/series/series.py gate`) asks for a baseline run that shows the resonance a series varies (or a `NO_BASELINE` reason), and refuses a run with no antenna in the model or one whose stop rule cannot be met within `max_steps`.
- The coordinator says when its files changed after it started (it still runs the old code): `queue` and `submit` print a warning; the status reply has a `coordinator` part (additive).
- A job whose estimate is over every worker's time ceiling is no longer kept off the farm when it can pause at a checkpoint: it runs to the ceiling and pauses, and its reason says so. Send long jobs with their estimate; `--no-estimate` is no longer needed for them.

### Added (part tolerance and farm CPU work, 2026-12-05)
- Part tolerances in the sanity checks: each fitted R, L and C gets a `CHECK part tolerance` line with its tolerance (a footprint field, the value text, or a maker default from `data/part_tolerances.json`, marked assumed) and the exact `--part` commands for its two corners; a `WARNING` when a large tolerance sits where the part's impedance is near the port's.
- After a run, `check: part tolerance effect` per part: what its tolerance corners do to the band's worst match and to the best-match frequency, first order by reciprocity from the run's own fields (no extra solve, S11 unchanged), and one line bounding every part at its worst at once. Not in a run that writes checkpoints (it says so).
- The farm runs CPU work: a worker can offer its CPU as a slot (`cpu_slot`, `cpu_lock_command`), `submit --cpu` runs a CPU solve there, `submit --dry-run [--mesh-edges]` returns a dry run's JSON, notes and mesh edges. GPU jobs never go to a CPU slot; older workers are never offered a CPU job and GPU job records are unchanged.
- Farm placement: a job with an estimate goes to the device where it finishes soonest, waiting for a busy faster device when that is sooner; within one owner's share, jobs expected to take at most 15 minutes go first (`serve --quick-minutes`, `--long-wait-minutes`; no long job waits forever).
- The window's Farm tab lists CPU slots and CPU and dry-run jobs, the Agent section says when this computer's CPU is offered, and "Run on" offers "The farm, on a CPU".

### Added (farm task jobs, 2026-12-06; off by default)
- `emfdtd-farm task [--build NAME] [--needs CAP] [--step CMD ...] [--output PATH ...] [--wait DEST] -- ARGV`: a build, a test suite or a script run on a worker's CPU slot from a shipped copy of the submitter's tree (HEAD, the diff and untracked non-ignored files; ignored and excluded paths never sent; base revision and patch hash in the result), its outputs, log and exit status back; a kept build folder per worker and name makes builds incremental.
- Three locks on it: the policy grant `task` (in no role's defaults), the worker's opt-in (`task_jobs`), and the worker's allow-list of programs (`task_commands`), checked by the worker itself; no shell anywhere.
- Fix for every farm job: a child's output line over 64 KiB stalled the worker's reader until the job's ceiling; output is now read in chunks.

### Fixed (farm coordinator, 2026-12-06)
- A coordinator restart failed a running job that held a checkpoint once its attempts were used up, and dropped the checkpoint: each restart counted as an attempt, because the stopping coordinator treated its own closing connections as lost workers. A restart is no longer charged to a job with a checkpoint; it continues from it.

### Fixed (2026-12-05)
- **A fitted part on rounded pads was not at its value in the model** (coupon C's 50 ohm R2 read 57.5 ohm, a box with the same pads 72): its strips span the pads' bounding boxes, and those starting on a rounded corner carried no current but counted in the per-edge share. The voxelizer now leaves them out and spreads the part over the live ones; a note says how many. **Results of boards with fitted parts on rounded pads change.** A part with no live strip is a `WARNING` (open in the model) that `submit --strict` refuses.
- The part-tolerance estimate printed NaN as numbers ("-200 dB"): `std::polar` was given a negative magnitude; a line whose estimate is not finite now says "not computed".

### Added (farm preflight, 2026-12-03)
- `emfdtd-farm submit` prints the local dry run's notes on stderr (the findings `--strict` refuses marked), warns when that dry run's solver is not the current clean build, and `--strict` refuses such a job before sending it; `--json` adds `notes` and `strict` (additive).
- A job carries its dry run's grid (`fingerprint`); a worker that says it checks one compares the real run's grid line and mesh report with it as soon as the solver has made them, and stops and fails a run whose model differs before it solves (docs/farm.md, "Before a job runs").
- The solver writes `mesh.json` before the solve (it was written at the end), so the worker can read it.
- A component body's `offset` may be negative: it reaches below the board surface into cutouts and past the board edge, never into the board (a connector block in an edge notch); a coax made of bodies can leave the grid through the CPML, which terminates it.

### Added (troubleshooting tools, 2026-12-02)
- Every run folder has `mesh.json`, and the dry-run and run JSON a `mesh` member (additive): the grid lines in board coordinates, each refinement box with what asked for it (`port`, `copper_edge`, `user`, `extra`) and the cells it actually got, the cell at each port, and every place the mesh joins copper that is apart on the board (the `CHECK bridge` notes show three). `scripts/mesh_compare.py show|diff` reads it.
- Setting `refine_port_reach_mm` (Mesh, advanced): how far the port's fine box reaches; 0, the default, keeps two coarse cells (grids unchanged), so the region around the feed no longer has to shrink with the coarse cell.
- `--run-info --json` lists every zero crossing of the reactance (`s11.resonances`, `s11.series_resonances`), as `scripts/antenna/match.py` finds them.
- `scripts/series/`: a series from one spec (gate with the real grids and a picture of the copper, freeze, submit with a time estimate, a verdict that refuses until every run is in, made by the frozen build on the gate's grids); `index.py` indexes every run and series under `out/` and searches them with the docs; `scripts/mutate.py` runs mutation checks.
- Setting `check_lines_per_kind` (default 3, 0 shows all) and `--mesh-edges FILE` (the model's conductor edges): with them `scripts/crosscheck_copper.py`, a check of the copper checks that shares no code with them, runs on the product instead of a scratch build; it reproduced the numbers of 2026-11-30 on the TI board.
- Two checks for an antenna that is not in the model: before the run `WARNING: CHECK antenna not in the model` names a part whose inside is not modelled standing across a port (a chip antenna's pads), and after it `check: no resonance in the sweep` (summary, `s11_check`, `--run-info`) when |S11| stays near total reflection or never resonates in the sweep.
- CI compiles with MSVC on Windows (warnings are errors) and runs the CPU suite there.

### Fixed (2026-12-02)
- **Small parts exported with paste openings were left open.** A footprint's openings with neither number nor net were read as pads, so a 0402 part had four and its value was not modelled: on a real board every such part in an antenna's feed (a 0 ohm link, two 1 pF capacitors) was an open circuit. Such openings are no longer pads.
- The note "N more pairs of metal bodies touch in the grid" counted three too many.
- MSVC narrowing warnings in the mesher (`std::max<long>` on an iterator difference) and in three GPU pipelines (push-constant sizes).

### Changed (when a run ends; **every result and run time changes**)
- A run ends when the port's voltage has stayed below `decay_threshold` of its peak for three periods of the slowest signal of interest. Until now it was judged over the last 200 steps, 20 to 95 ps on usual meshes against a period of about 400 ps, so a run could end wherever the swing passed through zero, and where that was depended on the mesh. The default level is 1e-5 (was 1e-3), the default `max_steps` 1,000,000 (was 200,000), and runs take longer. A run that the step limit ends says so in its summary, in the window, in `--json` (`complete`, `notes`) and in a sweep; so does a run that was stopped, and a port that saw no voltage, which now ends at once. Fields that become infinite are an error. Checkpoints of earlier builds are refused.
- A far-field recording (`record`) no longer refuses for the size it could reach at `max_steps`: it is refused if 1.5 times its estimated length does not fit into `far_field_max_mb`, and a run that would outgrow it ends there and says so.
- The farm takes the solver's own estimate of the steps (it was scaled by shares measured under the old rule).

### Fixed
- A run's saved `board.json` is the export that was solved (a geometry override is applied on top of it and named in the summary, and is not in `board.json`). It was copied when the run ended, from whatever KiCad had exported by then, so a reopened run could show another board than the one solved.
- Opening a saved run, or a new export from KiCad, is refused while a sweep runs (its thread reads the board and the model).

### Added (hard limit on cell size, off by default, 2026-12-01)
- Setting `hard_cell_limit` (`off`, `on`). Moving grid lines onto copper edges can leave cells between them larger than their refinement box asks for (measured on the TI board: 41 to 85 per grid, up to 1.7 times). `on` gives such a stretch more cells, so that along the board no cell is larger than asked; lines on copper edges stay. Off, every grid is bit-identical to before.

### Added (KiCad's own checks before a simulation, 2026-11-30)
- The plugin runs KiCad's DRC in the background on a copy of the saved board, and the window asks before a run if a connection is missing on a net of the port, a zone has no fill or the outline is open ("Back to the board" or "Simulate anyway", which the run summary records; while the check is under way, "Simulate without waiting"). Findings that change copper are lines in the notes. See `docs/sanity-checks.md`. New optional snapshot fields `drc_key`, `unfilled_zones`, `ports[].net_a`, `net_b`. (A run on the farm asks too, but its summary does not record an override.)

### Added (sanity checks on the copper, 2026-11-30)
- The run notes now name, in lines that begin with `CHECK`, a conductor the mesh breaks or has not got at all, a gap it closes, copper of the port's net that the port does not reach (a cut trace: this line is a `WARNING`), and long copper near a port that joins nothing (settings `check_piece_wavelengths`, `check_float_wavelengths`, `check_float_reach_wavelengths`; expert; 0 turns a check off). They never change the model. See `docs/sanity-checks.md`.
- `scripts/gerber/gerber_to_snapshot.py`: every hole that reaches copper on two or more layers becomes a via (it dropped most holes of TI's board before, which left a ground plate floating); the old rule is kept as `"keep": "ground"`. What is dropped is counted and printed. **Recipes without `keep` now keep more vias: rebuild the models made with the old rule or add `"keep": "ground"` to their recipe.**

### Changed (preparing a model no longer grows with shapes times grid)
- The voxelizer looks for each copper shape and via only inside its own bounding box. The model is unchanged, edge for edge (eight models compared byte for byte, notes included; `tests/cpu/voxelize_bounds_test.cpp` against a search of the whole grid, five mutations caught). Measured on the Mac: the TI reference board (419 shapes, 37 200 corners) prepares in 2.2 s instead of 24 s, a board of 6 400 pads in 0.03 s instead of 9.4 s.

### Added (every way to choose the far-field frequencies: settings and flags)
- Settings `far_field_mode` (channels, list, even, resonance, record; **default `channels`, so new runs record the radio profile's channel centers instead of five even points**: `even` gives the old list), `far_field_ghz`, `far_field_points`, `far_field_max_mb`; flags `--far-field MODE[:GHZ,...]` (with `--keep-fields` in a headless run) and `--far-field-at RUNDIR GHZ,...`. `resonance` solves twice and records at the |S11| dips; `record` keeps the box fields in time (`fields/ntff_time.f16`) so a far field at any frequency is computed later without solving. A dry run prints the frequencies and the size; a run warns when the best match is far from every recorded frequency. Design and rules: `docs/far-field.md`. `--list-settings --json` has a new kind, `text`.
- A farm job may set `far_field_ghz` (the job validator refused commas): the coordinator and workers need the new bundle for that.

### Added (every function has a comment, checked)
- `scripts/doc_check.py` (in `check.sh` and CI): a new C++ or Python function or type without a comment fails; the old ones are a per-file baseline (`scripts/doc_baseline.json`) that may only fall.

### Fixed
- A refused command line (exit 2) says why on stderr; without `--json` it said nothing.
- A command-line run's `summary.txt` has the `solver build:` line (only window runs had it).

### Added (a solver says which commit it was built from; the farm checks it)
- `emfdtd --build-info` prints `rev=<12 hex> dirty=<0|1>`; every run's `summary.txt` has a `solver build:` line. `scripts/solver_rev_check.py` (run by `scripts/check.sh`) fails when a local build or the farm agent's pinned solver predates the last solver change; `agent doctor` requires the solver to report a build; workers report it and `queue` shows it; `submit` refuses a job pinned to a stale or non-reporting device unless `--allow-old-solver`. A stale pinned solver had run farm jobs for a day (`docs/lessons.md` 19).

### Changed (farm: a stale solver no longer gets an unpinned job; the agent bundle reports its version)
- `submit` sends the job field `solver_revs` (revisions of the online devices whose solver is current and clean) and the scheduler offers the job only to those; the queue reason names what is accepted; with no current device `submit` refuses; `--allow-old-solver` sends no hint. The old unpinned warning is now one line per excluded device. New job field: a coordinator and its workers need the same update only for the check to apply (an older coordinator rejects the unknown field).
- `scripts/package_farm_agent.sh` writes `BUNDLE_INFO`; workers report `agent_rev`/`agent_dirty`, `queue` shows `agent REV`, `submit` warns about an agent bundle older than the last farm-code change.
- A worker re-reads its solver's settings and build info when the solver file changes between jobs (it cached them for its lifetime).

### Added (fine cells at open copper ends, on by default)
- Setting `refine_copper_edges_mm` (advanced, Mesh; default 0.12; 0 is off, and a run then prints a WARNING naming the accuracy cost): puts 3 mm deep boxes of this cell at each open end of the copper a port feeds (a patch's four edges), where a coarse cell reads the resonance low. On the 60 mm air patch 0.12 mm moves the resonance from 4.5561 to 4.6728 GHz (openEMS 4.6899) at 18 times the cells, so default runs of boards with open copper ends now carry more cells and take longer than before. The run notes list each box. Implementation: `board::suggestCopperEnds`. Limit: it finds nothing when the antenna copper is part of the ground pour polygon (the plane rule skips it), as on the TI board; a run now prints a NOTE naming the port (`board::portsInPlane`), and the setting's help says so.

### Changed (lateral growth ratio applies to both horizontal axes)
- `lateral_growth_ratio` was applied to x only; y always grew by 1.3 (`src/board/voxelize.cpp`). It now applies to x and y. The default is unchanged (1.3), so default runs produce the same grid; a run that sets a smaller ratio (1.1 for antenna boxes) now also grades y more gently, which makes y finer near fine boxes and adds cells (see `out/validation/ygrowth/` for counts). Results of earlier runs with a ratio below 1.3 do not reproduce exactly.

### Added (field data of a command-line or farm job, only when asked)
- `emfdtd BOARD.json ... --keep-fields` makes a headless run keep the field data of the window's views (3D, slice, surface current, power flow, far field) and a `run.json`, so `--open-run` and Open run show the job. Without the flag nothing changes: a headless run writes the same four files and costs the same time. The window's `save_fields` setting is untouched. The accumulators are shared with the window (`src/app/field_recorder.cpp`); a run resumed from a checkpoint keeps none and says so (`docs/checkpoint.md`). `--dry-run --json` reports `estimate.field_bytes`; a run's JSON has `fields`.
- `emfdtd-farm submit ... --keep-fields` (job field `keep_fields`): the worker runs the solver with the flag and returns `run.json`, `board.json` and the field files with the result; `results JOB --dest DIR` puts them in `DIR/fields/` so the folder opens with `emfdtd --open-run`. A job whose estimated field data is over the submitter's result limit (default 256 MB) is refused at submission with the size and the limit; if the real result is over the worker's limit the S11 is still delivered and `summary.txt` says `fields requested but not kept: N MB over the result limit of M MB`. Nothing raises a limit. An older worker refuses the job (unknown field); the coordinator and workers must be updated together.

### Added (farm: jobs are kept off a GPU whose memory they would exceed)
- The dry run's memory estimate travels with the job and the scheduler refuses a GPU for a job that needs more than 80 percent of its memory with a 1.5 margin; the queue says why a job waits (`needs about 5.0 GiB of GPU memory ...`). Unknown memory or no estimate is not refused. Not yet checked against real GPU use (`docs/trust.md`, Open).

### Changed (farm worker: one status entry per job)
- A worker that runs two jobs at once (two GPUs of one machine with their own locks) reported only the last job it started and no job once either ended. The status file now has `job` (the newest) and `jobs` (all). The Radeon Pro 555X of the Windows box is on the farm on its own lock.

### Added (farm: its own CPU and GPU lock queue)
- The coordinator now has a turn manager: named locks (`cpu:MACHINE`, `gpu:MACHINE[:GPU]`), first come first served, a turn ends by itself after its time and the moment the holder's connection drops. `gates.json` entries can name a lock (`{"lock": ...}`) and a key `worker:GPU` guards one GPU of a machine, so two GPUs of one machine take separate turns. `emfdtd-farm lock NAME [--max-minutes N] (-- COMMAND | --hold)` waits for a turn from any enrolled machine and runs the command inside it; `queue` lists every lock. New `lock` grant (default for workers and clients). See `docs/farm.md`.

### Fixed (farm: a cancelled job left its device busy)
- Cancelling a running job did not free its device in the coordinator, so the device showed `busy` with nothing running on it and its queue waited until the worker reconnected (seen on the RTX for over an hour after a cancel, and probably once before a resume). The device is now freed when the worker says the solver is gone, and any device still marked busy for a job that ended more than two minutes ago is freed.

### Fixed (farm: device speed)
- A device's speed is the median of its last five full runs. The end-of-run line of a resumed run (it covers only the last segment) and of a run shorter than three minutes no longer count, so the listing no longer shows a slowdown that did not happen (417, 636 and 848 Mcells/s for jobs that ran normally).

### Fixed (`--part` treatments that cannot apply)
- A `--part REF=...` treatment for a part that is not in the snapshot, is left out by the selection, or does not have exactly two pads on two different nets now gets a run note ("part R6 ignored: it needs exactly two pads on two different nets (the snapshot lists 0 pads)") instead of silently doing nothing.

### Fixed (GPU solver: passive loads keep no voltage history)
- Lumped loads (`--part`) no longer keep a per-step voltage and source history on the host (it grew with load edges times steps, 760 MB for 238 edges over 200 000 steps, and went into the checkpoint); only port 0's edges do. The GPU state in a checkpoint has format 2.

### Fixed (solver: lumped loads)
- Adding a lumped part (a resistor, capacitor or inductor from `--part`) rebuilt every update coefficient on the grid after each of its edges, and each node scanned all ports, so preparation grew with the square of the load edges: 238 load edges on 11 M cells took about 40 minutes before the first step (383 s against 7.7 s on a 3.5 M cell case, the same S11 byte for byte). Each load now updates only its own edge. A resume pays the preparation again, so this mattered most on the farm.

### Fixed (farm worker, Windows build)
- A worker offers checkpoints (`features: ["checkpoint"]`) only if its solver's usage text names `--checkpoint-dir`, so a solver built before checkpoints existed is not sent checkpoint jobs it would fail on.
- The farm client builds under MSVC (the Windows branch has a stand-in for the child-process calls), and its test uses portable environment helpers.

### Added (validation tools)
- `docs/trust.md`: the one-page ledger of what the solver and the antenna model are trusted for (established, provisional, open, refuted), with the evidence.
- `scripts/gerber/snapshot_to_kicad.py`: a snapshot back into a KiCad board (copper zones, vias, outline, stackup), checked by reading it back (copper area per layer equal).
- `scripts/antenna/grid_offset.py` (the board moved by a fraction of a cell, through the farm), `known_answer.py` (a probe-fed patch and a closed cavity with exact answers), `slope.py`.
- `docs/farm.md`: a "Daily use" section (submit, read the queue, fetch results, pauses, agent commands, when stuck).

### Tests (CI)
- The farm client test waits 90 s and says what the client saw when its first read fails (it failed in 3 of 9 CI runs, never locally).

### Fixed (solver: sheet copper edges)
- Zero-thickness (sheet) copper now uses the same robust edge test as slab copper. With grid lines snapped onto a copper edge the old ray cast decided a whole row of PEC edges by rounding, so the patch's resonance jumped by up to 6 % with the domain size and a 2 nm shift of the copper moved it 2.8 %. Results of earlier sheet-copper runs can change.

### Added (farm: pausing and resuming)
- A worker that can checkpoint (`features: ["checkpoint"]` in its hello) runs jobs with `--checkpoint-dir`. At its time ceiling it no longer kills the solver: it asks it to write a checkpoint and leave, and the job is **paused** (`paused at step N on WORKER (ceiling reached); resume with: emfdtd-farm resume JOB [--max-minutes N]`). `emfdtd-farm resume JOB [--max-minutes N]` continues it on the worker that holds the checkpoint (the ceiling is now per run segment); `emfdtd-farm restart JOB` drops it and starts from step 0. A job whose worker is lost, or whose agent restarts, waits for that worker for 60 minutes (`serve --hold-minutes`) and continues from the checkpoint when it is back; a polite `agent stop` pauses the job the same way. Checkpoints stay on the worker (7 days), are listed in its hello, and are deleted when the job is cancelled, restarted or finished. `agent doctor` checks the disk for them; `agent stop` waits up to 90 s. Old workers keep the old behavior. Docs: `docs/farm.md` "Pausing and resuming".

### Added (checkpoint and resume)
- `emfdtd BOARD.json ... --checkpoint-dir DIR [--checkpoint-every SEC]` writes the run's state now and then (two generations, CRC-checked, atomic); `--resume` continues from the newest intact one and gives bit-identical results to an uninterrupted run (CPU and GPU, tested). `DIR/stop` or SIGTERM writes a checkpoint and ends the run with exit status 75. Same machine, device, driver, binary and inputs only: anything else is refused with the reason. Not with the window, `--view`, `--frames`, `--sweep` or `--dry-run`. `--json` documents carry `paused` / `resumed_from_step`. See `docs/checkpoint.md`. The farm side (a paused job state, `resume`) is the next step.

### Added (jobs that would not fit)
- A job that would outrun a worker's time ceiling is no longer sent there (`fd_dk42_bd10` ran 45 minutes on the Mac and was killed at its 45-minute ceiling). `submit` asks the local solver for a CPU dry run (`--cpu --dry-run --json`), scales its step bound to what runs really take and sends `estimate: {cells, steps}` with the job; workers now tell the coordinator their ceiling in `hello` (`limits.max_minutes`; an older worker that does not is judged by the policy and gate ceilings, and by the first time-limit failure it has). The scheduler skips devices the job would not fit (expected seconds with a 25 % margin), keeps the job queued with a reason when none fits, and the reason updates as workers come and go. `submit --device WORKER[:GPU]` pins a job to one worker; `--no-estimate` skips the dry run. A time-limit failure now says whose ceiling it was and what to do.

### Added (Agent section)
- Farm tab: an **Agent** section, shown while the worker role is on: the agent's state (stopped, running, connected, its job and last error), Start, Stop and Restart (Stop and Restart ask first when a job is running), Start held back with the failing doctor check and its fix, and "Show checks" and "Show log". The window runs `agent status|doctor|start|stop|restart --json` and `agent logs`; "This computer's GPU" keeps the one-time setup.

### Added (machine-readable CLI)
- `emfdtd --json`: one JSON document on stdout (human text to stderr) for `--list-settings`, `--list-devices`, `--dry-run` and a headless run; new `emfdtd --run-info RUNDIR [--s11]` summarizes a saved run (grid, steps, best match, -10 dB band, S11 table) without solving. Schema 1, additive changes only; see `docs/cli-json.md`. Tests: `tests/cpu/cli_json_test.cpp`, `scripts/cli_json_check.sh` (`ctest -L cpu`).

### Changed (window font)
- The window uses the operating system's UI font (San Francisco on macOS, Segoe UI on Windows, the desktop's interface font on Linux; loaded at run time, never bundled) instead of the small built-in bitmap font, at the same text size and following the system text-size setting. Settings, View, "Font" (system or built-in) and `EMFDTD_UI_FONT` choose; the built-in font stays as the fallback for missing characters. Only macOS is exercised.

### Added (coordinator's own GPU)
- `emfdtd-farm local-worker status|enable|disable`: the coordinator machine offers its own GPU to the farm on request (never automatic): it turns the worker role on, enrolls this computer with its own certificate authority, records one entry per physical GPU, saves the agent settings (an existing `agent.json` is kept) and starts the agent. The Farm tab has the button (see below).

### Added (this computer's GPU in the Farm tab)
- Farm tab: a section "This computer's GPU" (coordinator role on) with one explicit, two-step control to offer the coordinator machine's own GPU to the farm, and a Stop button. Off until clicked. The window runs `emfdtd_farm.py local-worker status|enable|disable --json`; `scripts/ui_farm_check.sh` covers the states.

### Tests (farm placement)
- Scheduler scenarios pin down the placement order: fastest idle device first, an unmeasured device last but used when it is the only one idle, ties by worker name.

### Added (KiCad toolbar button)
- Plugin action **EM FDTD farm** (`plugin/action_farm.py`, its own icon): opens the solver window on the Farm tab, or switches an open window to it, without starting a run. The farm stays off until turned on there. A new window gets `--ui-tab Farm`; an open one reads `farm` from `request.txt`.

### Fixed
- `agent stop` on Windows ended every worker only after the 20 s timeout (a console-less process ignores `taskkill /T` without `/F`): it now writes an `agent.stop` file the worker watches. The detached start no longer sets `CREATE_NO_WINDOW`.

### Added (agent window)
- `emfdtd-farm gui`: a tkinter window (standard library only, no listening port, nothing in the background unless open) to manage the farm worker agent on a machine that has only the farm bundle: status with Start, Stop and Restart (asks first when a job would be cancelled), the doctor checks, settings (solver, GPU, GPU-turn mode, limits, start-at-login off by default), a step-by-step set-up wizard, and the log. Logic is in `farm/gui/controller.py` (headless, 43 tests); the window is walked by `tests/gui_smoke.py` (`EMFDTD_GUI_TESTS=1`).

### Added (Farm tab and a progress estimate)
- Window, Farm tab and Preview: a "Run on" choice (This GPU or the farm) when the client role is on, remembered in the farm folder (`window.json`); a farm run sends the snapshot, the settings deviations, refine boxes, part and body treatments and picked nets as a job and switches to the Farm tab; running jobs show how long they have run, the list shows the newest 20, and a done job says where it ran and has **Fetch and open** (S11 into the S11 tab, "Fetched from the farm"). `emfdtd_farm.py submit --json` and a `started` time in `queue --json` support it. `scripts/ui_farm_check.sh` covers the Run-on choice, elapsed time, the cap on the list, a click on Fetch and the fetched result.
- Window: a **Farm** tab (docs/ux.md "Farm screen"). Role switches with a two-step confirmation that says what turning a role on allows; the farm's devices; your jobs with a progress bar, the phase text and Cancel; Add a device (an invitation with its one-time code and fingerprint); Members with Revoke. The window never touches the network: a background thread runs the farm tool (`emfdtd_farm.py status|queue|members --json`) while the tab is showing, so a window that never opens the tab runs nothing. `EMFDTD_FARM_COMMAND` replaces the tool (tests), `EMFDTD_PYTHON` picks the Python; `enable` records the Python it ran under. "Where a run goes" on the run preview is not built yet. `scripts/ui_farm_check.sh` (in `check.sh`) renders the tab against a stand-in tool at 720x520 and checks that every control is named.
- Solver: `emfdtd` prints `progress: N steps, about P%, T s` every 5 s. The estimate is 60 % for the pulse being injected and 40 % for the ring-down on a log scale (`RunResult::progress`, never backwards, ends at 1); the farm turns it into the job's progress bar. `emfdtd_farm.py queue` shows it too; `members --json` is new.

### Added (GPU farm; docs/farm.md, docs/PLAN.md "GPU farm"; off by default)
- `emfdtd --device SELECTOR` (an index or UUID prefix) and `emfdtd --list-devices`; env `EMFDTD_DEVICE`. A named device that cannot be used is an error, never a silent fallback. The default device is now the newest Vulkan version (discrete GPU first, then newest API, then most memory): an Apple GPU offered through KosmicKrisp (1.4) and MoltenVK (1.2) now runs on KosmicKrisp.
- GPU speed on discrete GPUs: the simulation state (fields, tables, CPML, port and phasor buffers) is device-resident with a host staging copy (`vkcore::Residency::Device`), as it must be off unified memory; unified-memory GPUs keep the old path. A 0.3 M cell job on an RTX 4060 Ti over Thunderbolt went from 24 to 1185 Mcells/s (49 times faster) with a bit-identical S11. `EMFDTD_STAGED_BUFFERS=1` forces staging for tests.
- Windows builds: an MSVC branch in `CMakeLists.txt`, POSIX guards, `<complex>` include and a `setvbuf` crash fix (the solver builds with Visual Studio 2026 and passes the CPU tests).
- `plugin/src/emfdtd_plugin/farm/` and `plugin/tools/emfdtd_farm.py`: a job farm in the Python standard library. Mutually authenticated TLS 1.3 with a private CA, one-time-code pairing with a pinned fingerprint, per-request policy, validated jobs (the worker builds the command line), fair-share scheduling with leases and requeue, separate transfer connections, audit log, 7-day retention, cancel and timeout that kill the process tree, and a command line for coordinator, workers and clients. TLS 1.3 is required with no fallback. A worker must be given a GPU turn mechanism (a lock command that wraps every Vulkan call, a turn the coordinator holds per job from `gates.json`, or an explicit no-lock), makes no GPU call from its heartbeat, keeps its own limit ceilings that the coordinator can only lower, the farm folder is restricted to the current user (icacls on Windows), and the worker makes no dry run (it duplicated the model preparation, over two minutes on the Windows box), reports each phase of a job, and a coordinator-held GPU turn is never given back while the solver might still run: the coordinator pings, a silent worker kills its solver tree after its watchdog, and the turn is released only on confirmation or after the watchdog plus a margin. Off until the user enables a role.

### Added (mesh snapping of traced copper)
- Inside a `--refine` box, the long straight edges (at least two cells, 0.15 mm minimum) of copper shapes with more than 8 vertices (Gerber-traced or merged pours) now become grid lines, so a traced radiator's widths are on the grid.
- New setting `lateral_growth_ratio` (Mesh group, Advanced, default 1.3 as before): how fast cells grow along the board away from a refined box. 1.1 gave less scatter between cell sizes on the TI antenna board.
- `scripts/antenna/validate_lines.py` takes `--er`, `--board W H`, `--full-refine` and repeated `--set KEY=VALUE`.

### Added (copper thickness and the feed-line field solve; docs/PLAN.md, "Not-built items, status")
- New setting `copper_model` (PCB group, Advanced; `sheet` by default, so every earlier result is reproduced): `slab` makes a copper layer with a thickness (from the board, the fab profile or `copper_outer_um` / `copper_inner_um`) fill grid cells of that thickness, with the planes and the z edges inside the footprint conducting. A 35 um trace's effective permittivity then falls by about 1 percent and its resonance rises by about as much; the thin cells cost time step and memory, and a layer without a thickness stays a sheet. The run notes say which model is in use.
- The snapshot takes an optional `thickness` (m) on copper stackup entries; the plugin exporter reads it from the KiCAD stackup. The settings `copper_outer_um` and `copper_inner_um` override it (a value you type wins, then the board's, then the fab profile's) and are used by the feed-line estimate; the solver model still treats copper as a zero-thickness sheet.
- Tests: a hidden report scenario sizes what a solder mask does to a line's effective permittivity in the 2D solver (`feed_solve_test`: "Report: what a solder mask does").
- Antenna tab, Feed line: the field solve's grounded walls are 8 line-widths away (they were 4, which biased the effective permittivity about 2 percent low).
- Antenna tab, Feed line: below the closed-form estimate, a field solve of the same line with the copper's thickness (computed in the background; a coplanar line reads 6 to 9 percent lower than the closed form). On the IFA test board's feed: 58 ohm closed form, 54.4 ohm solved.
- Antenna tab, Feed line: the row says how uniform the line is. It lists stretches of different width with each one's impedance (the IFA test board's feed is 0.48 mm for 1.0 to 1.4 mm from the pad, about 91 ohm by the closed form, then 0.76 mm, 58 ohm), names other parts' pads on the feed net (their copper no longer counts as line width) and says where the copper turns or branches, with how much a short step or a stub matters.
- Antenna tab, Feed line: a line with ground copper along one side only is no longer read as plain microstrip; the report says so, with the gap, and the field solve includes that ground.

### Added (board geometry and run checks; docs/PLAN.md, "Plugin lessons from the antenna study")
- The snapshot takes optional `cutouts` (holes in the board) and optional `from`/`to` layers on a via (blind and micro vias); the plugin exporter reads the true Edge.Cuts outline (arcs, circles, beziers, holes) instead of a bounding rectangle and writes via spans. A via narrower than the local grid cell is no longer dropped.
- Run notes now report: copper of different nets that touches on the grid, a via that lands on another net, a port whose terminals are joined by copper or that floats, metal bodies that touch in the grid, and dielectric bodies under two cells across. Component bodies can carry a loss tangent (`--body REF=dielectric:EPS:TAND`) and a label (`--body-label REF=TEXT`, shown in the notes; unlabelled bodies read "assumed, not fitted").
- Grid lines snap to the corners of modeled component bodies (shapes of 8 vertices or fewer); two snap targets closer than a cell both become grid lines.
- The plugin exporter finds a panel frame at its breakaway tabs (slot-end bridging, `outline.board_proper`) and writes the board proper next to the outline as drawn (snapshot `board_proper`). The new setting `board_outline` (PCB group; proper by default, or whole) picks which is modeled; with proper, the frame's copper, vias and parts are dropped and the run notes say so. Panels without slots, with a single slot, or whose region is under a fifth of the drawn outline are exported as drawn.
- The 3D volume view keeps animating when a sequential color map is chosen (View, 3D volume colors): the color follows the instantaneous field and pulses at twice the wave's frequency; paused (or in a still image) it shows the peak magnitude, as before.
- Antenna tab: the chosen part is saved in the project's `selection.json`; a project can add its own rules in `em-fdtd/antenna_rules.json` (they win over the shipped ones); new settings for the keepout placement (rule, edge or corner) and the vendor test board size; rules may carry `placement`.
- Antenna tab: static checks of a chip antenna's surroundings against rules in `data/antenna_rules.json` (copper and vias in the keepout on every layer, ground size against the vendor's test board, stackup under the part); settings `antenna_keepout_along_mm` and `antenna_keepout_depth_mm` for parts without a stored rule.
- Saved runs can be opened again without solving: each run keeps `run.json` and its field data (setting `save_fields`, on by default), the window has "Open run..." (list of the project's runs, and a button that drops the fields of older ones), `--open-run DIR` and `--prune-runs N` do the same from the command line. The setting `board_outline` picks the board proper or the whole panel.
- Saved phasor files (fp16, one scale per frequency; `src/app/run_archive.*`) as the first step of reloading a saved run.
- The window's controls and text wrap and flow instead of running off their pane, the tab strip scrolls, and the window has a 720 x 520 minimum size.
- Project skills for known-load control checks, reference-board antenna comparison and sourcing an antenna part's files.

### Changed (GPU rendering; docs/PLAN.md, "GPU rendering")
- The 3D volume ray march, the field slice and the window's UI are drawn by the GPU through Vulkan (compute shaders for the two field views, Dear ImGui's Vulkan backend for the UI). With the GPU backend the window frame drops from about 45 ms to under 10 ms; the CPU renderers stay as the reference, the fallback and the path for screenshots (`--cpu-ui` forces the CPU UI). New options `--ui-frames N` and `--cpu-ui`; `EMFDTD_VALIDATE=1` turns on the Vulkan validation layer in the window.
- MoltenVK is deprecated upstream; KosmicKrisp (in the LunarG Vulkan SDK) is the target Vulkan driver on Apple Silicon and runs the GPU tests and the benchmark as fast as MoltenVK. `vkcore::Timing` reports when a driver gives no device timestamps (KosmicKrisp), and the benchmark falls back to wall time.

### Added (credits)
- `CREDITS.md`; release archives ship it with the license texts of ImGui, GLFW, nlohmann/json and AccessKit (`share/doc/emfdtd/licenses/`).

### Added (feed checks, 2026-11-22; docs/PLAN.md, "Feed impedance row and refinement suggestions")
- Antenna tab: a Feed line section reads the copper leaving the antenna part's signal pad (width, gap to ground beside it, ground plane below, dielectric between) and gives the line's characteristic impedance (`src/board/line_impedance.*`: Hammerstad and Jensen microstrip, grounded coplanar by conformal mapping) against the port impedance. It does not need the keepout size.
- Preview tab: "Fine cells in narrow gaps (optional)" lists narrow gaps between two nets near a port with a suggested refinement box and an editable cell; each is off until switched on, the choice is saved in `em-fdtd/selection.json`. Command line: `--refine-gaps CELLS`; a dry run lists the suggestions. `board::Selection::refine` carries the boxes to every run and sweep (the window now also honors `--refine` boxes).
- Project skills `antenna-matching`, `antenna-placement`, `antenna-debug` and `vendor-reference-board`, with standard-library helpers in `scripts/antenna/` (`match.py`, `lines.py`, `validate_lines.py`, a self-test run by `scripts/check.sh`).

### Added (internal)
- `docs/methods/`: in-house write-ups for work whose papers cannot be read: `paper-claims.md` (each paywalled work, its abstract paraphrased, what could be tested), `bode-fano.md` (a self-contained proof of the Bode-Fano limit for an RC load with a numerical check), `microstrip-closed-forms.md` (the Z0 = 1/(c sqrt(C C0)) derivation and the closed forms against an independent 2D solve: microstrip within 0.28 percent in eeff over 21 cases, conductor-backed coplanar within 0.2 percent for gap <= h/2), `line-extraction-and-bends.md` (two-length line extraction, the FDTD solver's own effective permittivity, and a right-angle bend measured as a capacitance and a length shift, with the capacitance-compensated mitre at about 70 percent for a 2.0 mm line on 1.6 mm FR-4). Tools: `scripts/antenna/{bodefano,line_extract,bend_extract,openend}.py` (`openend.py`: open-end extension formulas from the Qucs documentation, `validate_lines.py --behind`) (numpy; self-tested, skipped without it); `validate_lines.py` gained `--line-len`, `--width`, `--thickness-um`, `--copper-model`, `--miter`, `--leg1`, `--leg2`, a bend case, and one snapshot file per run.
- `scripts/gerber/`: a Gerber (RS-274X) and Excellon reader and rasterizer, a raster-to-polygon tracer and a recipe-driven builder that turns a vendor's manufacturing files into a snapshot (outline, stackup, copper traced from Gerber layers, ground vias only, a controlled port); self-tested on synthetic files (`scripts/gerber/selftest.py`, run by `scripts/check.sh`, skipped without numpy).
- Project skills `rf-board-engineering` (trust order, sizing, which lever moves which number, where each skill and script lives) and `gerber-to-model` (a vendor's Gerbers into a model, with the controls and the limits to state).
- `scripts/with_cpu_lock.sh`: a CPU queue for heavy jobs (fair first-come slots, stale-owner takeover, nested calls pass through), self-tested, used by `scripts/check.sh`.
- `src/fdtd/line2d.*`: a 2D quasi-static field solve of a line's cross-section (CPU reference, Jacobi and red-black over-relaxation, Richardson-extrapolated impedance). The grid has a line on every conductor edge and layer interface and can grow away from them (`GridOptions`), so widths, gaps and copper thickness are exact whatever the cell; on the graded grid a feed line solves in about 0.07 s. It reproduces the coplanar and microstrip closed forms to 2 percent and shows what they cannot (one-sided grounds, copper thickness).
- `src/fdtd_vk/gpu_line2d.*` and `shaders/line2d_rb.comp`: the same solve on the GPU (float32 red-black over-relaxation, capacitance summed in double on the CPU); agrees with the CPU to 0.5 percent. It wins only on large uniform grids (2.2 s against 0.9 s measured), so the window uses the CPU.
- `src/board/feed_solve.*`: the measured feed line solved as a cross-section with the copper's thickness.
- `scripts/antenna/cascade.py`: sizes a short neck, step or open stub on a feed by cascading ideal line sections.

### Changed
- Antenna tab: the antenna part list puts antenna-looking parts first (reference ANT or AE, a value saying antenna or IFA) and the rest in natural order, and preselects the only such part when no stored rule recognizes one; before, a board whose antenna part had no rule showed "choose the antenna part" with the part buried in export order.
- The run note for a via whose column meets another net's copper now measures the real gap: copper under the via is still "short-circuits them", but copper beside it that is apart on the board (a legal 0.15 mm clearance on a coarse grid) now says "on the board they are G mm apart; only the grid joins them" and advises refining there.
- The air above and below the board is now graded: its cells grow from the board's own cell size by the new setting `mesh_growth_ratio` (default 1.3) up to the coarse cell, so neighboring z cells never differ by more than that ratio. Before, the first air cell could be 12 times the cell below it, which read a 50 ohm microstrip as 44 ohm (now 50.8 ohm, formula 50.0); the cost is about 18 percent more cells. Set the ratio to 1 for the earlier even split. Results from earlier versions of a planar feed or antenna differ for this reason (docs/PLAN.md, "Air meshing next to the board").
- New run note: a gap of 4 cells or fewer between two nets near a port (a coplanar feed's gap to its ground, a feed to a pour) is reported with its width in cells and millimeters, because the field in it is under-resolved and the line's impedance reads low (15 percent at 3 cells, 8 percent at 5 in the validation runs); the note says to refine there (`--refine`, or the Fine cell near ports setting).
- The voxelizer's net-touch note also fires when two nets' copper meets at one grid node, which is how a coplanar gap narrower than a cell joined a feed to its pour without any note (docs/PLAN.md, "IFA control failure: cause found").
- Known limit, not a fix: a port as wide as the copper it feeds still reads an apparent loss in |S11| (the strips see different voltages; a 3 mm port on a lossless pad gave 0.886 at 3 GHz). The run notes now flag such a port, and the far-field efficiency uses the power measured strip by strip. A narrow port is exact (a lossless pad gives 1.0000; a shorted microstrip line gives an effective permittivity within 1.5 % of the quasi-static formula).
- The Settings panel starts collapsed (the button reads "Settings >>"; open it to read "<< Hide settings"). For screenshots, `--ui-hide-settings` became `--ui-show-settings`.
- 3D volume: right-drag, middle-drag or Shift+drag pans; double-click refits the view. The camera's look-at point is now honored by the renderer (auto-fit follows the field's activity).

### Fixed
- The swapchain reused one render-finished semaphore for all images (found by the validation layer).
- The collapsible legends over the 3D volume and the field slice (the "[-]" on Board, Positive field, Negative field) and the axis triad did not react to clicks: the invisible button that catches drags over the view took every click. It now lets the controls drawn over it have theirs (checked with a new `--ui-click X,Y` screenshot option).
- The 3D view of a board with hundreds of copper shapes drew huge gray triangles and stray lines over the window. Two causes: ImGui draw lists use 16-bit indices and our backend never enabled vertex offsets (indices wrapped past 65 535 vertices), and the CPU rasterizer's clip rectangle ignored the display scale on its left and top edges (Retina). Copper fills now use our own ear-clipping triangulation instead of ImGui's concave fill.

### Added (visual features, antenna figures, parts and sweeps; docs/PLAN.md has the measurements)
- 3D view: axis triad and keys 1 to 6 and 0 for the +X, -X, +Y, -Y, +Z, -Z and isometric views; layer toggles (field, surface current, copper, isosurface); magnitude color maps (viridis, magma, inferno, plasma; CC0) as the setting "3D volume colors"; threshold isosurface; export of the volume for ParaView (legacy VTK) and of the isosurface (OBJ).
- Field slice: power-flow arrows, surface current on the copper, a phase slider while paused, an animation speed slider.
- S11 tab: Smith chart, impedance and VSWR, a pinned reference S11, and a sweep overlay. Far field tab: gain pattern cuts, directivity, radiation efficiency, realized gain (near-to-far-field transform, checked against a short dipole and a half-wave dipole).
- Two-terminal parts: resistors, 0 ohm links, capacitors, inductors and a parallel R, L, C (ferrite bead) are modeled across their pads (value field decides, not the reference letter; DNP parts stay open); component bodies as dielectric or metal blocks; net-driven selection (`--nets`) that follows the matching network; per-part treatment in the window and in the sidecar file.
- Parameter sweeps (`--sweep KEY=a,b,c`, a window panel) with one results folder per point, geometry overrides (`--geom NET.x=MM`, never edits the board), field probes with a spectrum tab and `probes.csv`.
- GPU phasor accumulator (Kahan-compensated) for every animated quantity; float controls of the device in the run summary.
- The model view of the preview ("Show the model as the solver sees it").
- PCB properties are settings (group PCB): choose the board's own stackup or a fab profile (OSH Park 2, 4, 6 layers; PCBWay 2, 4 layers; ENIG FR4-class) and edit each dielectric layer's thickness, permittivity and loss tangent. Values the fab does not publish are marked assumed in `data/fab_profiles.json` and in the run notes.

## [0.1.0]

First tagged version: a working prototype on macOS (Apple silicon).

### Added
- FDTD solver (CPU reference and Vulkan GPU) with CPML absorbing boundary and lumped ports; S11 (Touchstone) output.
- Board snapshot format, voxelizer with a graded grid, component selection, radio and fab profiles.
- Standalone window (`emfdtd --ui`): setup, settings, run, results, field slice and 3D volume views.
- Theme (Auto, Light, Dark) with configurable field colors; system Reduce Motion, Increase Contrast, Reduce
  Transparency and text size respected.
- Screen reader support on macOS (AccessKit) and keyboard navigation.
- KiCAD IPC plugin entry points (untested inside KiCAD).
- `emfdtd --version`; release archives built by GitHub Actions for macOS arm64.
