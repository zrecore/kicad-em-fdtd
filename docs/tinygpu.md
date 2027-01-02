# Running the solver on an eGPU attached to a Mac (TinyGPU)

On an Apple silicon Mac, macOS has no driver that lets Vulkan or Metal use an external NVIDIA or AMD card. The one
way in is **TinyGPU**, tinygrad's Apple-approved DriverKit extension: it hands the card to tinygrad's Python runtime
and nothing else. This project's optional **TinyGPU back end** runs the same FDTD step as the Vulkan solver as CUDA
kernels launched through tinygrad, from a helper process the solver starts. The plan, the measurements behind it and
the decisions are in `docs/PLAN.md`, section "TinyGPU back end".

> **Independent project.** kicad-em-fdtd is not affiliated with, endorsed by or supported by tinygrad or the tiny
> corp. Please report problems with this back end, its helper or its setup scripts to this project, not to
> tinygrad.

**Status (2026-12-26): usable from the command line and as a farm device.** What works today is marked *built*; the rest is *planned*.

| Piece | Status |
|---|---|
| TinyGPU driver, tinygrad 0.14.0, the card answering on this Mac | built: verified on an RTX 4060 Ti in a Sonnet Breakaway Box 650 OC over Thunderbolt 4 |
| Hand-written FDTD kernels through tinygrad's runtime | built as a prototype: 3365 to 3417 Mcells/s, bit-identical to a NumPy reference (`out/tinygpu-20261225/PROTOTYPE.md`, private) |
| The helper (`src/fdtd_tg/py/tinygpu_helper`) and the kernels (`src/fdtd_tg/kernels/fdtd_step.cu`, compiled with `--fmad=false`) | built: bit-identical to their C++ build on the eGPU over 3 x 64 steps with CPML, ports and phasor samples |
| The back end in `emfdtd` on the command line: `--list-devices`, `--device <uuid>`, S11, kept fields, far field, checkpoints | built (macOS only): the patch test board gives the Vulkan back end's S11 within 4e-9, and a paused and resumed run the same S11 file |
| Hardware differential tests against the CPU and Vulkan | built (phase 4): pass on small boards; the benchmark case meets the absolute S11 gate (1e-6), chosen after it missed the relative one at its dip (see Tests) |
| The helper watchdog: a helper stuck in tinygrad never outlives `emfdtd`, and a hung request fails the run with its name | built (2026-12-26): its first watcher killed at once and a killed helper left the card unopenable for minutes; with the 30 s grace (05d2472), emfdtd SIGKILLed mid-run on the card gave "exited by itself 0.14 s later" and the next job ran (the phase 6 gate, see "The eGPU on the farm") |
| The window's device picker | planned: `--ui` with a TinyGPU card is refused for now |
| A setup script (`scripts/tinygpu/setup.sh`) and the readiness check (`emfdtd --tinygpu-check`) | built (2026-12-26): checked on this Mac into a scratch venv (`--skip-compile`, against kernels compiled before); the compile step is the helper's `--setup`, used since phase 2 |
| The eGPU as a farm device, with its own turn | built (2026-12-26): a farm job on the eGPU while the Apple GPU's lock was held, and one on each GPU at the same time, both S11 files byte-identical to direct runs (see "The eGPU on the farm") |
| The wideband dielectric (`dielectric_model = wideband`): the `fdtd_e_disp` kernel, the pole state in checkpoints | built (2026-12-26, phase 3b): on the RTX 4060 Ti bit-identical to the kernels' C++ build, within 4.6e-7 of the CPU's S11 and 2e-7 of the Vulkan back end's on the test boards, a resume bit-identical; about 22-24 % more time than the constant model where the board's box is a quarter of the grid (docs/PLAN.md, the wideband dielectric). A constant run stays bit-identical to the build before. New kernels need the compile step again |
| Each card's own identity, setup record and checks (uuid from its enclosure, `--device` refuses an ambiguous prefix, a run refuses another card, more than one card flagged) | built (2026-12-26, late): see "Which card is which"; checked on stand-ins and on the RTX 4060 Ti (one card); two cards at once not tried |
| The Blackwell overrides (GSP firmware 570.190; the GSP left running at exit) | built, **off by default, never run on a Blackwell card** (2026-12-26): see "Blackwell overrides" |
| The quiesce: a card whose boot did not complete is stopped (bus mastering off, GSP and SEC2 held in reset) before the helper exits | built (2026-12-27), tested with fakes and one forced failure on the RTX 4060 Ti on the M1 (2026-12-27): bus master 0x0007 -> 0x0003 read back, GSP and SEC2 reset registers read back 0x1, then a normal run opened with no power cycle: see "The quiesce". A card that reads all ones in config space is not touched again (2026-12-27, fakes only) |
| The boot overrides (sysmem flush page, PCIe link pin, refusing a warm card, a guard that sends nothing to a card that has left the bus), from the Intel Mac investigation | built (2026-12-27), **off by default**; run on the RTX 4060 Ti (2026-12-27; the flush page, the link pin and the guard on, `refuse_warm_open` on for cold starts only): on the M1 a control series of 1 cold + 30 warm runs, and on the Intel Mac 1 cold + 94 warm runs at 75009c9 (incl. one after 45 min idle and three 60,000-step runs), every S11 byte-identical to the M1's; which switch matters for a cold start is unknown. TinyGPU stays **Apple silicon only**: see "Boot overrides" |
| The Intel Mac path: setup checks (`scripts/tinygpu/intel-setup.sh`), the driver patches with tinygrad's MIT notice, the build's provenance, a card uuid from its enclosure there too | **experimental, not supported** (2026-12-27): tested with stand-ins, and on 2026-12-28 `intel-setup.sh configure` ran on the real card there (reported by the Intel session; `record-build` and `verify-source` not yet run on that Mac); the patched driver build it checks ran the Intel sessions 4 to 11 and the merged build's 11 solves. See "Intel Mac (experimental)" |
| A farm eGPU that fails to open twice in a row is stood down until a person re-enables it | built (2026-12-26): on the stub solver; see "The eGPU on the farm" |

## What you need

> **Apple silicon only. Do not install tinygrad's signed TinyGPU on an Intel Mac.** Its driver's match rule takes any
> display controller, AMD included, so it would also match an Intel Mac's internal GPU (not tried). An Intel Mac path
> exists only as an **experimental, unsupported** one, with SIP off, a self-built driver and its own warnings and
> tooling: see "Intel Mac (experimental)" (before its fixes, three GSP starts crashed the Mac there).
> Any Mac that runs eGPU jobs unattended (a farm worker) should not sleep: keep it on power and turn off automatic
> sleep (System Settings > Battery or Energy Saver > Options, or `sudo pmset -c sleep 0`, which you type yourself);
> "Keep the Mac awake" in "Intel Mac (experimental)" has the steps. Sleep with an eGPU open has not been tested.
>
> After a failed open, never switch the eGPU box off while a helper or the TinyGPU server still has the card: wait until
> the helper has exited and stop the TinyGPU server first ("Intel Mac (experimental)", Recovering a lost card, has what
> was shown); if you cannot, shut the Mac down before switching the box off.
> On an Intel Mac the helper refuses to open a card unless `guard_card_access` is on for it (its card has dropped off
> the bus, and without the guard the next access can freeze the Mac; "Boot overrides").

- An Apple silicon Mac with a Thunderbolt 4/5 or USB4 port, macOS 13 or later.
- An NVIDIA card of the Ampere generation or newer (RTX 30, 40, 50) in a Thunderbolt eGPU enclosure with its own
  power supply. AMD RDNA3/4 cards work in tinygrad but are not part of this back end yet.
- Docker Desktop (it runs NVIDIA's compiler once, at setup) and Homebrew's Python 3.12.

## Setup (built; done by hand today)

1. **Install TinyGPU.app and approve its driver.**
   - Download tinygrad's signed build (the one tinygrad 0.14.0 pins):
     `https://github.com/tinygrad/tinygpu_releases/raw/c0d024f9ff0e1dc8fdf217f255da7101d91e8323/TinyGPU.zip`
     (sha256 `0c47285e2232643210555cf30ce08289b9e55da261c300e0c82e8448a359a21f`).
   - Unpack it and check it before running it:
     `codesign --verify --deep --strict TinyGPU.app` and `spctl -a -vv -t exec TinyGPU.app` (must say "Notarized
     Developer ID", "tinygrad, Corp.").
   - Copy it to `/Applications` and run `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU install`.
   - In System Settings > General > Login Items & Extensions, click the ⓘ next to **Driver Extensions** and turn
     **TinyGPU** on (your password or Touch ID).
   - Check: `systemextensionsctl list | grep -i tiny` shows `[activated enabled]`.
   - TinyGPU.app has no license stated by its publisher; this project never redistributes it.
   - **One card per Mac.** The signed app serves one card and one client at a time (its server source, MIT in tinygrad's
     `extra/usbgpu/tbgpu`, opens the first `tinygpu` service and ignores the device number; tinygrad PR 15797). Never run
     two TinyGPU servers to reach two cards: both would open the same card (out/tinygpu-multi-20261226/PLAN.md).
     `emfdtd --tinygpu-check` fails its `card` row when more than one TinyGPU card is attached ("only the first card can
     be used ... unplug the others"), and a run refuses to open a card then.
2. **A Python for tinygrad.** tinygrad's development branch removed the macOS TinyGPU path in September 2026 and its
   maintainers point users to the released version, so the back end pins **tinygrad 0.14.0** from PyPI by hash
   (0.15.0 no longer has TinyGPU). Checked again 2026-12-26 against 0.15.0 and master: `PCIDevice` opens a GPU only
   through Linux's `/sys/bus/pci` and VFIO, so on macOS a card is listed (IOKit) but cannot be opened, and
   `APLRemotePCIDevice` survives only in upstream's own `extra/setup_tinygpu_osx.sh`, which imports it and so fails
   on master too. Upstream's `docs/tinygpu.md` still describes the Mac setup; the path looks mid-rewrite onto the
   socket-based `REMOTE` device ("hcq: work to adopt new remote", tinygrad #19909, 2026-12-18); until a release has
   it, install 0.14.0:
   ```
   /opt/homebrew/opt/python@3.12/bin/python3.12 -m venv ~/emfdtd-tinygpu-venv
   ~/emfdtd-tinygpu-venv/bin/pip install --require-hashes -r src/fdtd_tg/py/requirements.txt
   ```
3. **NVIDIA's compiler, once.** tinygrad compiles CUDA with `nvcc` inside Docker (`extra/setup_nvcc_osx.sh` in
   tinygrad puts an `nvcc` shim in `~/.local/bin`). The back end compiles its kernels at setup, never during a run.
4. **Plug the eGPU in and switch it on.** System Information > Thunderbolt/USB should list the enclosure, and
   System Information > PCI the card with "Driver Installed: Yes".

5. **Tell `emfdtd` where the Python is, and compile the kernels.** Write `tinygpu.json` in the user configuration
   folder (`~/Library/Application Support/kicad-em-fdtd/` on macOS) or set the variables instead:
   ```
   {"python": "/Users/you/emfdtd-tinygpu-venv/bin/python", "cache": "/Users/you/Library/Caches/emfdtd/tinygpu"}
   ```
   (`EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE` override the file; the cache defaults to the path shown.)
   Then compile the kernels for the card, once (this is the only step that runs `nvcc`):
   ```
   PATH=$HOME/.local/bin:$PATH PYTHONPATH=<emfdtd>/share/emfdtd/tinygpu \
     ~/emfdtd-tinygpu-venv/bin/python -m tinygpu_helper --setup --cache ~/Library/Caches/emfdtd/tinygpu
   ```
   (from a source tree, `PYTHONPATH=src/fdtd_tg/py`). A run never compiles: without the cubins it stops and says to
   run the setup.

**Or run the setup script (built 2026-12-26)**, which does steps 2, 3 and 5 after you have done step 1 (and has
tinygrad's nvcc shim from step 3 for the compile):
```
scripts/tinygpu/setup.sh [--venv DIR] [--cache DIR] [--config FILE | --no-config] [--arch sm_89] [--skip-compile]
```
With `--card UUID` it sets up that card (each card has its own record in the cache, so one cache serves an sm_89 and an
sm_120 card side by side; without it, the one attached card); `--card UUID --adopt` is the one-time migration of a cache
set up before per-card records (below); `--card UUID --override NAME=on|off` sets the per-card overrides (below:
"Blackwell overrides", "Boot overrides").
It checks TinyGPU.app and its driver (exit 3 with the step to do by hand when one is missing; it never installs or
ships the app), makes the Python 3.12 venv and installs `requirements.txt` by hash, puts tinygrad's TinyGPU.app zip
in tinygrad's download cache through tinygrad's own fetch (checked against the pinned SHA-256; without it tinygrad
stops a running TinyGPU server to reinstall the app), compiles the kernels (this opens the card, under emfdtd's
TinyGPU lock, which also fetches the card's GSP firmware into tinygrad's cache, so later runs work offline), writes
`tinygpu.json`, and ends with the helper's checks. Run it again at any time: each step skips what is done. A new
emfdtd whose kernels changed needs the compile again (the cubins are named by the kernel source's hash).

**Is it ready?** `emfdtd --tinygpu-check [--json]` finds the helper as a run would (`tinygpu.json` or the
variables), then asks the helper's Python (`python -m tinygpu_helper --check`, which opens no card): python,
tinygrad (0.14.0), app (TinyGPU.app in /Applications), driver (`systemextensionsctl` says `[activated enabled]`),
driver_instances (information only, always passes: below), app_zip (in tinygrad's cache), kernels (compiled for each attached card's own recorded arch from this emfdtd's kernel
source), card (macOS's listings see exactly one card, each named by uuid, PCIe root and enclosure; more than one fails)
and overrides (each attached card's override switches, named with their state). Exit 0 only when all pass; each failure
has a fix. The farm agent's doctor runs it.

The `driver_instances` row counts the TinyGPU driver extension's running processes (`ps`, executable named
`org.tinygrad.tinygpu.driver2`) and its registered `IOUserServer` objects (`ioreg`, named
`org.tinygrad.tinygpu.Driver-0x...`), or says `unknown (... unavailable)` when a listing cannot be read. Measured on
the M1 (2026-12-31): the driver leaves one process per enclosure power-on and none exits when the box is switched off,
even on a freshly rebooted Mac; a reboot clears them. In a state with 50 of each, warm opens of an RTX 5070 Ti failed
(GSP boot timeout, card off the bus) and passed after a reboot, but a morning with about 46 was clean, so the cause is
not shown: the row is information only, with no threshold, and never fails. A high count with failing warm opens is a
reason to try a reboot. **Never kill a leftover driver process or remove the extension to clear them:** Apple's developer forums report a Mac that hard-crashed when a leftover DriverKit process was killed (thread 823145; a report, not measured here); the kernel ends a dext's server only when its process exits, and the process exits only when nothing in it is still alive (xnu's IOUserServer.cpp, read by the femto project), so a reboot is the safe way. The farm doctor lists the row's id among the passing checks but does not relay its detail.
With `EMFDTD_TINYGPU_TRACE` on, every card open also writes both counts in a `driver_instances` trace line before
`open_begin` ("Tracing a freeze"), so open outcomes can be set against the count over time.

## Running (built: command line, macOS)

- `emfdtd --list-devices` adds one row per card the helper finds, without opening it (macOS's own listings), for
  example `-  NVIDIA AD106 (TinyGPU)  uuid 746710de2803xxxx  discrete  16.0 GiB  backend tinygpu  driver tinygrad
  TinyGPU  arch sm_89  on Slot-2 (eGFX Breakaway Box 650 OC)`, or `(needs setup: ...)` for a card with no record. The
  uuid is `7467` (ASCII "tg"), the PCI vendor and device ids, and 4 hex digits from the enclosure (next section);
  `--list-devices --json` gives the same row with `"backend": "tinygpu"`, `arch`, `needs_setup`, `root`, `enclosure`
  and `note` (docs/cli-json.md).
- `emfdtd BOARD.json --gpu --device 7467` runs on the card. A prefix that matches more than one card is refused (exit
  2, naming each candidate, also as a `--json` error document); give more of the uuid. Checked on the patch test board
  (`tests/data/bit_identical/`): S11 within 4e-9 of the Vulkan back end's with `--keep-fields --far-field record`,
  and a run paused by `DIR/stop` and resumed with `--checkpoint-dir DIR --resume` writes the same S11 file, byte for
  byte, as an uninterrupted one (a resume only on the same card). A two-point `--sweep` runs its points one
  after the other on the card. The summary says `backend: TinyGPU (<card>, <arch>)`.
- The first submission of a run takes several seconds: tinygrad boots the card's GSP firmware when the helper opens
  it. A run's speed line includes that time.
- One run at a time uses the card. A second `emfdtd` waits for the first (a machine-wide lock in the per-user
  temporary folder) and prints who holds it.
- The window (`--ui`) does not offer the card yet.

## The eGPU on the farm (built 2026-12-26)

A Mac worker offers its eGPU as a device of its own beside its Apple GPU, with its own speed, memory and turn
(docs/farm.md, "An eGPU on a Mac"). In short:
- The worker reads `emfdtd --list-devices --json`, so the TinyGPU row (backend `tinygpu`) reaches the
  coordinator; `queue` and the Farm tab show each device's backend.
- **Its own turn.** The agent setting `device_locks` gives a device a turn of its own: `agent configure
  --device-lock 7467=none`. `none` means no outside lock command: emfdtd's own TinyGPU lock
  (`$TMPDIR/emfdtd_tinygpu.lock`, the folder from macOS's confstr, whatever TMPDIR the caller has) is the turn.
  A wrapper that took that same file would deadlock the emfdtd it starts (a flock belongs to the open file:
  lesson 57). An eGPU job then never waits for the Apple GPU's shared lock, its device check is `--list-devices
  --backend tinygpu` (no Vulkan call at all), and an Apple-GPU job never waits for the eGPU. `setup` gives a
  recorded eGPU this entry by itself.
- A job finds the helper through `tinygpu.json` (written by the setup script; a launchd-started agent has nothing
  else) or `EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE`, which the worker passes to the solver (the helper's
  test-hook variables are not passed).
- **Stopping an eGPU job never kills the helper mid-kernel**: every farm stop (cancel, time limit, lost
  coordinator, critical memory, worker shutdown) sends SIGTERM first, waits the checkpoint grace (60 s by
  default), then SIGKILL. A cancel writes the checkpoint stop file first (exit 75); emfdtd stops a TinyGPU run
  without a checkpoint folder cleanly on SIGTERM (exit 143). If emfdtd dies anyway, the watcher's 30 s grace
  lets the helper exit by itself (below).
- **The card lines (2026-12-30).** emfdtd prints `emfdtd tinygpu: card open` on stderr once the helper has
  accepted HELLO, before the run's setup upload or a checkpoint restore, and `emfdtd tinygpu: card closed` only
  after the helper acknowledged QUIT and exited with status 0 (`kCardOpenLine`, `kCardClosedLine` in
  `src/fdtd_tg/helper_process.hpp`, no ids). The farm worker counts the card open from the first and given back
  only with the second: a card lost at any point after the open is stood down until a person re-enables it
  (docs/farm.md, "An eGPU lost while open"). Before the open line, a failure is a failed open (below). The helper
  gives the card back explicitly after serving and exits 71 when that unload raises or a step of its close
  fails (`bus_master_off_at_exit` could not confirm bus mastering off: a card that has left the bus reads
  PCI_COMMAND 0xffff; tinygrad's own atexit unload exits 0 whatever happens). A far-field run builds two engines,
  so it prints the pair twice; the worker counts them. The test hook's `crash:QUIT:1` makes a helper die as it closes the card,
  `fail:UNLOAD` makes the unload raise and `crash:UNLOAD` kills the helper there (no closed line for any).
- **A card that will not open** (the next section): the run fails with "No interface for NV:0 is available"; the
  worker takes the eGPU offline for 15 minutes and puts the job back in the queue (the time is kept in `wedged.json`
  in its work folder, so a reconnect or an agent restart inside it does not offer the card: docs/farm.md). **If it fails to open again** (the
  next open after those 15 minutes, with no run in between that got past opening it), the worker **stands it down**:
  no timer brings it back, because every failed open leaves one more TinyGPU driver process behind and a Blackwell
  card that cannot reopen was reported to recover only by a power cycle of its enclosure. `queue` prints `STOOD DOWN:`
  under its row, the Farm tab shows "Stood down: ..." and `agent doctor` fails its `tinygpu` check, each with what to
  do: switch the enclosure off and on, then `emfdtd-farm agent configure --enable-device <uuid>` (the agent offers it
  again at its next heartbeat; the saved configuration is not changed). The record lives in the worker's work folder
  (`stood_down.json`), so an agent restart keeps the device down.

## Which card is which (built 2026-12-26)

Every card is named, set up and checked as itself (out/tinygpu-multi-20261226/PLAN.md, changes B1 to B6):

- **Listing (B1).** The helper reads `ioreg -a -r -c IOPCIDevice` and `system_profiler SPThunderboltDataType -json`
  (`tinygpu_helper/iokit.py`; no card is opened, about 0.2 s): each NVIDIA display device tinygrad 0.14.0 accepts, its
  PCI and subsystem ids, its PCIe root (the "Slot-N" port, one per Thunderbolt port on Apple silicon) and its
  enclosure. The enclosure is found by the first of three joins that answers (2026-12-27): the "Tunnel Endpoint GUID"
  on the box's own upstream bridge above the card (the enclosure's Thunderbolt UID itself; present on the Intel
  MacBook Pro 2018, absent on the M1 Pro); the card's "Thunderbolt Path" through the host's NHI, whose DROM holds the
  host switch's UID, which names one Thunderbolt bus, whose single device is the box (the Intel Mac: its slot names
  "Slot- 1" and "Slot- 2" repeat on each of its two controllers, so a slot number names no bus); and on Apple silicon
  root N to Thunderbolt bus N. Each was seen in one real listing (scrubbed copies in
  `src/fdtd_tg/py/tests/fixtures/`); the join of root N to bus N on one Thunderbolt 3 box only, so check it with a
  second box, and the first two joins on one Intel Mac only (another Intel model, or a dock in front of the box, is
  unchecked).
- **The uuid (B2):** `7467` + vendor + device + 4 hex digits of a SHA-256 of the enclosure's Thunderbolt UID, so a card
  keeps its uuid when its box moves to another port. When the bus holds no single enclosure (a dock in the chain), the
  digits come from the root's number and the row's note says the uuid follows the port. A listing that fails or times
  out fails the probe instead (falling back would change the uuid between two calls). Two attached cards that would
  share a uuid are both marked and cannot be chosen. The RTX 4060 Ti's uuid changed once with this scheme
  (`746710de28030000` before); see docs/farm.md for the farm's one-time steps. **On an Intel Mac it changed again
  (2026-12-27):** before the enclosure joins above, the Intel MacBook Pro 2018 found no "Slot-N" root, hashed the
  port as "root:None" and listed the same card as `746710de2803cb02`; it now lists `746710de2803aaaa`, as on the M1.
  A cache set up there under `cb02` is not re-keyed silently: the card lists as "needs setup", its note names the
  old record, and `scripts/tinygpu/setup.sh --card 746710de2803aaaa --adopt --from 746710de2803cb02` (no compile, no
  open) moves the record, overrides and all, to the new uuid; the first run then checks the recorded GPU UUID after
  opening the card. A farm agent configured with the whole old uuid (`--device 746710de2803cb02`, a `device_locks`
  entry, the farm's recorded speed) needs the same change; a `7467` prefix keeps matching (docs/farm.md, "An eGPU on
  a Mac").
- **`--device` (B3)** takes a uuid prefix and refuses one that matches more than one card, naming each (exit 2).
- **Setup records (B4).** The cache's `devices.json` holds one record per uuid (name, arch, VRAM, the GPU UUID read
  from the card's GSP at setup, PCI ids, root, enclosure, overrides). Cubins are named by arch, so an sm_89 and an
  sm_120 card share one cache. A cache set up before 2026-12-26 holds one record that belongs to no card: the card lists
  as "needs setup" with a note, and `scripts/tinygpu/setup.sh --card <uuid> --adopt` (no compile, no open) gives the
  record to the one attached card. A new card is never read against another card's record.
- **The run's card (B5).** emfdtd passes the chosen uuid to the helper (`--card`). Before opening, the helper lists the
  cards again (`ioreg` and `system_profiler`, bounded to 8 s each; the only programs a run starts besides the helper's
  watcher, and both have exited before the card is opened) and refuses when that card is not the one attached alone; after opening, when the card's PCI ids, subsystem ids (a PNY and an
  ASUS card of one model differ there), arch or GPU UUID (asked only when setup recorded one) are not the ones known
  for that uuid. It fails loudly and exits by itself; nothing is killed. With the signed app and two cards attached
  this is the only defense: its server opens the first card whatever was asked.
- **More than one card (B6).** `--tinygpu-check` lists each card and fails while more than one is attached with the
  single-device TinyGPU.app (build c0d024f); the farm doctor runs it.

## Blackwell overrides (built 2026-12-26; opt-in, off by default)

Changes to what tinygrad 0.14.0 does on the card **for an RTX 50 card that fails its TinyGPU gates**, and only then:
the first two approved by the user (2026-12-26), the third (`bus_master_off_at_exit`) added after an attended test on
2026-12-30. All are off by default in code and recorded per card (the card's record in the cache's `devices.json`);
`--tinygpu-check` names them in its `overrides` row. Nothing changes for a card whose switches are off:
the helper then touches nothing of tinygrad (checked bit for bit on the RTX 4060 Ti, docs/trust.md).

| Switch | What it does | When to use it |
|---|---|---|
| `gsp_fw_570_190` | GSP firmware 570.190 instead of 0.14.0's 570.144, and Blackwell's `nonWprHeapSize` 0x230000 instead of 0x220000: upstream tinygrad's values (commit 16e34206b, 2026-11-07). The files come from tinygrad's own release `firmware-570.190` (open-gpu-kernel-modules), each checked by SHA-256 (matched against GitHub's asset digests, 2026-12-26). Turning it on downloads them, so runs stay offline-capable. | The card's first open fails at the GSP boot: "RPC call 4097 failed with result 101" (an RTX 5060 Ti on 570.144, tinygrad discussion 18213). |
| `gsp_resident_at_exit` | When the helper exits, a card whose chip reads GB20x keeps its GSP running instead of unloading it; the next open finds WPR2 up and tinygrad resets the card itself. An Ada card always unloads, switch or not. | The first open works but the next one fails ("Must be table pt=0x0", or "No interface for NV:0") until the enclosure is power-cycled (an RTX 5090 and an RTX 5060 Ti, tinygrad PR 18199 and discussion 18213). |
| `bus_master_off_at_exit` | At the close, after the GSP was left resident (or unloaded), the card's Bus Master Enable bit (PCI Command register, offset 0x04, bit 2) is cleared, then read back; the next open sets it again (tinygrad's own open). Applied only on a chip that reads GB20x; a write that fails or a read-back with the bit still set prints a `bus_master_off_at_exit: FAILED at close` line. Refused for any other card. | Always with `gsp_resident_at_exit` on a GB20x card, and only with it (refused without it): `setup.sh` turns it on together with that switch (see "Bus mastering off at close" below). |

```
scripts/tinygpu/setup.sh --card <uuid> --override gsp_fw_570_190=on     # or =off; repeatable
emfdtd --tinygpu-check                                                    # the overrides row names every switch
```

**How (our own code, in the helper's process only):** `tinygpu_helper/overrides.py` puts a subclass of tinygrad's
`NV_GSP` where `nvdev.py` looks the class up when it builds a device, and wraps `ip.py`'s firmware fetch, before the
card is opened. The installed wheel is never patched, and the override refuses to run unless tinygrad's `ip.py`,
`nvdev.py`, `system.py` and `ops_nv.py` have the SHA-256 of 0.14.0's wheel (equal to its RECORD), unless the card's PCI
id is GB20x, and for an unknown switch name. A scenario checks the installed tinygrad's files and seams without a card.

**What only a Blackwell card can tell (not verified here):** whether 570.190 boots a GB203 (the RTX 5070 Ti; a GB206
did); whether a GB203 needs the resident rule at all; and whether the reset that follows a resident exit gives back a
usable card with the signed TinyGPU dext. The one report of the resident rule working (a GB202 behind an Intel TB5
bridge, deacix field notes) paired it with a config-space restore around the reset (the reset clears the BARs and macOS
did not write them back), done by its own driver. That restore is **not built** (outside what was approved): if a
reopen after a resident exit fails with BAR reads of all ones, stop and take it to the user.

**Measured on an RTX 5070 Ti (GB203, 10de:2c05) on this M1 Pro, 2026-12-29 (one session, one card, the signed
TinyGPU dext; logs in git-ignored out/):**
- The first open boots on tinygrad 0.14.0's own GSP firmware, **570.144**, with every switch off: `gsp_fw_570_190`
  is not needed for a GB203 (so whether 570.190 also boots it was not tried).
- **The next open fails without the resident rule:** "Must be table pt=0x0" (the reopen failure reported for other
  GB20x cards). With `gsp_resident_at_exit=on` and one power cycle of the enclosure, everything that followed passed:
  the helper's bit-identical card scenarios (3 of 3), four short runs with byte-identical S11 (one after 12 minutes
  idle), and `ctest -L tg_card` (13 cases, 1660 assertions, 36 opens and closes in a row with no reopen failure).
  The reset after a resident exit gave back a usable card each time, with no config-space restore.
- **This Mac's IOMMU ignores the resident GSP's reads, but they never stop while the enclosure is on:** the kernel
  logs DART "PTE invalid exception on read of DVA 0x80041000 ... Ignored", each with a PCIe "Read Response Error"
  whose link state reads `ltssm 0x11` (L0, link up). Measured 2026-12-29, one session:
  - with the cold card powered and nothing opened, 0 faults in 2 minutes;
  - after one open and close, about 2.5 a second with no helper running (101 in the first 10 s, then 19 to 32 per
    10 s), 530 in 3 minutes, still going when the capture ended.

  The bring-up's "one in 13 minutes idle" used a different log filter and is not comparable. No panic, and no effect
  on results (S11 byte-identical throughout); the same reads panicked an M3 Ultra with an Ada card (docs/hazards.md
  H4). `log show` afterwards returned none of these lines, so only a live `/usr/bin/log stream` records them.
  Switch the enclosure off between sessions; an idle card with its GSP resident is not a safe state.
  **2026-12-30: with `bus_master_off_at_exit` on these faults stopped** ("Bus mastering off at close" below); the
  enclosure off is still the safe state, because a killed helper never reaches that close.
- **Speed:** a 10.2 M-cell run (patch_2g45 at `mesh_preset=fine`, 20 000 steps) ran at 6007 Mcells/s. One run on a
  busy Mac, not compared with the RTX 4060 Ti on the same Mac (the farm's 2529 Mcells/s for that card was measured on
  another Mac), so only roughly "about 2.4 times".
- **The attended runs (2026-12-29, the user at the box):**
  - `tg_card_watchdog` passed on the card: 372 assertions in 6 test cases, 71.6 s, with the card opening normally
    afterwards.
  - The `fail:BOOT` quiesce from the vendor-allow-list branch: bus master off (PCI_COMMAND `0x0007 -> 0x0003`, reads
    back `0x0003`), and the falcon reset skipped on purpose (a GB20x card boots through its FSP). The normal run right
    after opened with no power cycle, with S11 byte-identical.
  - The 2-byte vendor-ID read guards only the falcon step, so it does not run on GB20x. On an Ada card the same read
    is measured: the Intel session's recorder logs hold 7.8 M of them on the RTX 4060 Ti (7,823,101 of 0x10de,
    2 of 0xffff at the two card losses). The end-to-end fail:BOOT run on Ada waits for that card on an Apple-silicon Mac.
  - `card_sensors` (the P-state control) answered with the GSP resident: P0 at the open and at the close.
- **First connection:** newer macOS asks "Allow accessory to connect?" for a new Thunderbolt enclosure. The card
  is not reachable until a person presses Allow.

**Checked against our stop rules (measured on Ada only):**
- A normal end (QUIT), a SIGTERM (the helper turns it into an ordinary exit) and emfdtd's own stop all leave through
  tinygrad's exit handlers, so the switch applies; the exit is shorter (no unload request), and emfdtd's 60 s wait for
  the helper to exit is unchanged.
- A helper SIGKILLed by its watcher after the 30 s grace, or stopped by its deadline (`_exit`), never runs those
  handlers: the GSP stays running with or without the switch, as on Ada today, where that wedged the card for 4 to 40
  minutes. On a Blackwell card under the resident rule the next open resets it instead; a reset of a card left in a bad
  state was reported to hang it in CRS for over an hour (enclosure power cycle). The farm stands such a card down after
  its second failed open.
- A resident GSP keeps reading its old message queue in host memory that the exited helper no longer maps (about once a
  second, reported). macOS ignored the faults on an M4 Pro; on an M3 Ultra with an **Ada** card it panicked twice
  (macOS 27), which is why Ada always unloads. This Mac is an M1 Pro on macOS 27: whether its IOMMU tolerates it with a
  Blackwell card is unknown until tried. Try the switch only with the Mac's other work saved. (Tried 2026-12-29 with
  an RTX 5070 Ti: the M1 logs the faults and ignores them, as measured above; `bus_master_off_at_exit` stops them.)

### Bus mastering off at close (`bus_master_off_at_exit`, built 2026-12-30)

**What it does:** at the close (`NV_FLCN_COT.fini_hw`, which tinygrad runs after the GSP's own `fini_hw`, so after the
GSP was left resident), the helper reads the card's PCI Command register, writes it back with Bus Master Enable
cleared (offset 0x04, bit 2; PCI Local Bus Specification 3.0, defined once in `tinygpu_helper/pci_regs.py`) and reads it
back. With bus mastering off the card cannot start DMA, so the resident GSP's reads of host memory the exited helper no
longer maps stop at the card instead of faulting in the Mac's IOMMU. tinygrad's next open turns bus mastering back on
itself. The helper logs the read-back (`bus_master_off_at_exit: command at close: bus_master=0 memory=1`) and, at the
next open, the first PCI Command value tinygrad reads (`command at open: bus_master=0 ...`). A write that raises, a
card that has left the bus, a read-back with bit 2 still set, or a chip that does not read GB20x prints a
`bus_master_off_at_exit: FAILED at close: ...` line (and a `bm_off_at_exit_failed` trace line); nothing is silent.
Since the 2026-12-31 review such a close also fails the card's close: the helper exits 71 as for a failed unload, so
emfdtd prints no `card closed` line and the farm stands the eGPU down (the run keeps its own result).

**Why (measured 2026-12-30, attended, an RTX 5070 Ti (GB203) on this M1 Pro, one card, one evening):** with the GSP
resident and bus mastering left on, the card made 1.89 to 4.20 DART "PTE invalid" faults a second in every phase
measured after a close (about 1380 in the 10.5 minutes from the first close to power-off); with this switch on, 0 in
every phase (225 s idle, three reopens, then a
repeat of four cycles), every reopen worked and read `bus_master=0 memory=1` at its first PCI Command read, the S11 was
byte-identical every time, and the card's IORegistry entry stayed the same across the closes. The result files are in
git-ignored `out/card-guard-20261230/` (`part2-RESULT.md`, `part2-repeat-RESULT.md`).
**The product build, a second evening (2026-12-31 01:11-01:55, attended, the same card; PR #39's head, whose tree the
merge kept):** 0 faults over the whole session: the gate, a reference run, 3 minutes idle, three reopens, a 31-minute
soak (a 21.7 M-cell TI model at 7980 Mcells/s; the GPU 37 degC rising to a flat 67 degC, against the warning at 83),
3 minutes idle after it and a final reopen. Every close read bus mastering back off (`0x0007 -> 0x0003`), and every
reopen gave an S11 byte-identical to the reference (git-ignored `out/bm-off-at-close-20261231/attended/RESULT.md`).
A close that cannot confirm bus mastering off now fails the card's close (the helper exits 71; PR #40).

**What it does not cover:** a helper killed by SIGKILL, or stopped by its deadline (`_exit`), runs no Python and never
reaches this close: bus mastering stays on and the faults go on until the enclosure is switched off (docs/hazards.md
H4). The enclosure switched off stays the safe state between sessions.

**The default:** `setup.sh --card UUID --override gsp_resident_at_exit=on` on an RTX 50 card records
`bus_master_off_at_exit` on with it, and the helper says so on stderr. Why the default is on: the faults were measured
only in that combination, and the switch changed nothing else that was measured. An explicit
`--override bus_master_off_at_exit=off`, in the same run or already in the record, wins. The guarantee is narrow:
**any run that switches `gsp_resident_at_exit` from off to on adds the key** when the record has none, including
turning it off and on again on a card that was resident before this switch existed. Setting another switch, or
repeating `gsp_resident_at_exit=on` on a card already resident, does not add it. So before the solvers are re-pinned
(below), do not switch the resident GSP on and do not name `bus_master_off_at_exit`. A card already resident before
this switch existed gets it from deploy step 4 below (the `bus_master` row warns until then). Nothing is paired at run
time: the record says what a run does.

**Only with the resident GSP:** the switch is refused without `gsp_resident_at_exit`, by `setup.sh`, by
`--tinygpu-check`'s overrides row and before the card is opened. Why: it was measured only in that state, and without
it a failed GSP unload stops tinygrad's teardown before the falcon's close, so the switch would neither write nor say
anything there (a GB20x card also cannot reopen after a clean unload, which is why the resident switch is on for it).
Turning `gsp_resident_at_exit` off therefore needs `--override bus_master_off_at_exit=off` in the same run. With
`card_power_page` on a resident card it cannot be turned off at all: the page there needs it ("The page on a resident
GSP" under "Card sensors").

**The doctor:** `--tinygpu-check` names the switch in its `overrides` row, and adds a `bus_master` row right after it
for each attached GB20x card whose record has `gsp_resident_at_exit` on: `... with bus_master_off_at_exit on`, or a
`WARNING ... bus_master_off_at_exit off: about 2 DART faults a second after each close` that says to turn it on
after re-pinning older solvers. The row always passes and `emfdtd-farm agent doctor` repeats it in its passing eGPU
line, before the Intel Mac's warning (the doctor cuts its detail at 400 characters, so with both rows the Intel
warning may be cut). The farm warns but does not insist (unlike `guard_card_access` on an Intel Mac): a failing row
would make `--tinygpu-check` exit 1 and keep the card out of the farm, while the cost of the switch being off is faults
this Mac logs and ignores, not a measured crash.

**Compatibility trap: a record with this switch stops every older build.** The helper refuses a record naming a switch
it does not know, even one set to `false` (`overrides.parse_flags`), so once `devices.json` holds
`bus_master_off_at_exit`, every solver built before it (the farm's pinned solver too) refuses the card, and
`--override bus_master_off_at_exit=off` does not undo that: the key stays. This is on purpose (decided 2026-12-30): an
unknown switch may be a safety switch, and a build that ignored it would run the card in the very state the record asks
to avoid while every check reads OK. A scenario (`boot_overrides.feature`) pins that an older build refuses the record.
So the order of a deploy is below. `devices.json` is per Mac: each Mac with an RTX 50 eGPU has its own (in its cache:
`~/Library/Caches/emfdtd/tinygpu` by default, or the `cache` in its `tinygpu.json`, a `setup.sh --cache DIR`, or
`EMFDTD_TINYGPU_CACHE` for one process), so do steps 1, 3, 4 and 5 on each such Mac, for each cache its solvers read.

1. Back up the record of each cache: `cp -p CACHE/devices.json` into a new folder under `out/` (the only way back to an
   older solver is restoring this file).
2. Merge, rebuild and install the solver (`cmake --install build/release --prefix out/antennas/rel/emfdtd_<rev>`),
   and update the farm tool where each agent runs it from (its checkout or bundle; the doctor's relay of the
   `bus_master` row is in the farm tool): `agent restart` on each worker, and restart the coordinator after farm code
   changes (docs/farm.md, "Is the solver the right build?").
3. Re-pin every solver that reads that cache: `emfdtd_farm.py agent configure --solver PREFIX/bin/emfdtd` on each
   worker whose eGPU uses it (an idle agent switches at its next heartbeat), and any solver you run by hand.
4. Only then write the key: `scripts/tinygpu/setup.sh --card UUID --override bus_master_off_at_exit=on --skip-compile
   --no-config` (add `--cache DIR` for a cache other than the default).
5. Check with the pinned solver: `PREFIX/bin/emfdtd --tinygpu-check` shows `bus_master_off_at_exit on` in the overrides
   row and the `bus_master` row, and `emfdtd_farm.py agent doctor` repeats it.

**Going back** to a solver from before this switch: with every agent of that Mac idle (no job on its eGPU; `agent
stop` or wait), copy the backup from step 1 over `CACHE/devices.json`, re-pin the older solver, and check with its
`--tinygpu-check` that no row names an unknown override. Never "undo" with `--override bus_master_off_at_exit=off`: the
key stays and the older build still refuses the record.

## Boot overrides (built 2026-12-27; opt-in, off by default)

Four more per-card switches, from the Intel Mac investigation (see "What you need": an RTX 4060 Ti crashed an Intel
MacBook Pro 2018 at every GSP start). **TinyGPU is still Apple silicon only; these switches do not change that.** One
cold GSP start on that Intel Mac came up when the first two were done before the boot (both are things tinygrad 0.14.0
leaves out); **which of the two mattered is unknown**. Through this code (the flush page, the link pin and the guard on; `refuse_warm_open` on for cold starts only) the RTX 4060 Ti then ran
on the M1 (a control series of 1 cold + 30 warm runs) and on the Intel Mac (sessions 6 to 10: 3,000- and 60,000-step
solves, then 1 cold + 30 warm runs at 75009c9; session 11: 64 more warm runs), every S11 byte-identical to the M1's ("Intel Mac (experimental)").
All four are off by default, recorded per card like the Blackwell switches, refused unless tinygrad's files are
0.14.0's, and named by `--tinygpu-check`.

| Switch | What it does | Cards |
|---|---|---|
| `sysmem_flush_page` | Before the first falcon reset, points the card's sysmem flush at a zeroed 4 KiB host page that the helper takes from tinygrad's own allocator and holds for its whole life: `NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI` (BAR0 0x100c40, address bits 46:40) then `NV_PFB_NISO_FLUSH_SYSMEM_ADDR` (0x100c10, bits 39:8), both read back; a mismatch refuses the boot, and so does a page address of 0 (it cannot be told from "not set"). After a clean unload, bus mastering is turned off first (PCI_COMMAND bit 2, read back; tinygrad turns it on again at the next open) and only then do both go back to 0, so no flush read or late DMA reaches host memory once the flush aims at 0; if bus mastering cannot be confirmed off (or PCI_COMMAND reads all ones) the registers are left as they are. Why: on the Intel Mac, PCI Status had Received Master Abort set (0x2010) before both warm runs that lost the card, and 0x0010 before the one that passed. NVIDIA's driver does this in GSP-client mode (open-gpu-kernel-modules 570.144, `kern_mem_sys_ga100.c`: the flush reads host memory at that address, which "does have to be valid"); tinygrad leaves the register at 0 (read 0x0 on the M1 after a good open). | RTX 30, 40 (GA10x, AD10x). Refused on RTX 50, which flushes through other registers and boots through its FSP. |
| `pcie_link_pin` | Before the GSP starts, sets the card's own PCIe Link Control 2 (capability + 0x30): target speed = the link's current speed (Link Status, capability + 0x12), Hardware Autonomous Speed Disable on, other bits kept; read back, and the boot is refused if the pin did not take or the link's speed or width changed. Only the card's end: the bridge above it belongs to macOS. A link below 8 GT/s is not pinned: the boot is refused, naming the speed, with "power-cycle the enclosure" (a warm card's link sits at 2.5 GT/s after a previous session; the Intel session's own boot script refuses the same). The pin survives tinygrad's warm-open PCI reset and a full open (measured on the M1, 2026-12-27); only a power cycle clears it. So turning the pin on for a card that has already run without it needs one power cycle first: a normal close leaves the link at 2.5 GT/s, which the pin refuses (seen on the M1 when the overrides were switched on mid-evening). | GA10x and AD10x (RTX 30, 40): tried only on an AD106; refused on GB20x (RTX 50), which boots through its FSP and is untested. |
| `refuse_warm_open` | A card whose WPR2 is up (booted since it was last powered on) is refused before tinygrad's full PCI reset of it, with "power-cycle the enclosure". Because the refusal is a failed boot, the quiesce runs: bus mastering off, GSP and SEC2 held in reset. | Any. |
| `guard_card_access` | Every request tinygrad's TinyGPU device makes of the card (config reads and writes, the reset, BAR reads and writes) goes through a guard (`tinygpu_helper/access_guard.py`), in the boot, a run and the unload: one config read of the vendor ID before each BAR request; a config read of all ones (two bytes or more) or a vendor ID of all ones marks the card gone, logged once, and from then on every request raises without being sent, including the server requests that are not card registers (a host buffer, a BAR address, a BAR resize); a 4-byte BAR read of all ones is confirmed with one vendor-ID read; a value of 0xbadf.... is the card refusing a read, not a missing card. What it cannot stop: the request the card left on, and writes or long BAR reads sent before the next read shows it gone (at most 3 requests on the stand-in). Its cost is one extra config round trip per BAR request: the counters (requests passed, checks added, refused) are logged when the helper exits, before tinygrad's own teardown (read in tinygrad's exit order, not shown in a run), so the unload's requests are not in that line. On a stand-in card leaving at each of the 56 requests of a simulated open and unload, nothing was sent after the guard marked it gone; without the guard, 36 of the 56 cases went on sending to the missing card. | Any. |

```
scripts/tinygpu/setup.sh --card <uuid> --override sysmem_flush_page=on --override pcie_link_pin=on --skip-compile
emfdtd --tinygpu-check                                                    # the overrides row names every switch
```
`--skip-compile` records the switches without opening the card. Without it the compile step opens the card (a GSP
start) with the switches on; on an Intel Mac, before these switches, a GSP start is what crashed the Mac (there use
`scripts/tinygpu/intel-setup.sh configure`, which records them without opening the card).

**A card that leaves the bus** is handled by the quiesce after a boot that did not complete ("The quiesce"),
and during the boot, a run and the unload **only with `guard_card_access` on**. Without it tinygrad goes on sending
requests to a card that has gone (on the Intel Mac the CPU's next access to the missing card is the inferred cause of
the freeze).

**What the log says** (helper stderr, `tinygpu_helper: ...`): `sysmem_flush_page: NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI
0x100c40 0x0 -> 0x12, NV_PFB_NISO_FLUSH_SYSMEM_ADDR 0x100c10 0x0 -> 0x34567890 (page 0x123456789000), read back`;
`pcie_link_pin: Link Control 2 0x0004 -> 0x0023 (target 8 GT/s, hardware autonomous speed changes off), Link Status
0x1043`; `refuse_warm_open: WPR2 is down (...): a cold card, opened as usual`.

**How:** `tinygpu_helper/overrides.py` puts subclasses of tinygrad's `NV_FLCN` and `NV_FLCN_COT` where `nvdev.py`
looks them up (the page is allocated in `init_sw`; the pin and the flush registers come first in `init_hw`, whose
first statement is the GSP falcon's reset; the registers are cleared in `fini_hw`, which tinygrad runs only after the
GSP's unload succeeds), and a subclass of `NVDev` where `ops_nv.py` builds the device (its `_early_ip_init` reads WPR2
before tinygrad's own test). Only the switches that are on are installed. On a warm card that is not refused,
tinygrad's own full reset, the bus-master enable, the wait for the card and the VBIOS read all come before these hooks.

**Not covered:** a boot that fails after the flush page was set leaves the register pointing at the page until the
card is reset; the TinyGPU server frees the page when the helper's connection closes (after the quiesce, which holds
the GSP and SEC2 in reset first).

## Card sensors (built 2026-12-28; opt-in, off by default; both stages run on the M1)

TinyGPU has no `nvidia-smi`, so nothing reports what the card is doing: its performance state, power, temperature.
The card's own GSP firmware knows, and the helper can ask it through the same control path it already uses for the
card's GPU UUID. **Stage 1 (built):** with `card_sensors` on, the helper reads the card's current **P-state**
(P0 = full clocks ... P8 = idle ... P15 = lowest) just after the open and again after a run that ended normally,
before tinygrad's unload at exit. It writes nothing to the card, shares no memory with it and leaves the close as
it was. A reading that fails is logged and the run goes on.

```
scripts/tinygpu/setup.sh --card <uuid> --override card_sensors=on --skip-compile
```

**What the log says** (helper stderr): `card sensors at open: P-state P0` and `card sensors at close: P-state P0`,
or `... P-state could not be read (<error>)`. With `EMFDTD_TINYGPU_TRACE` set, each reading is also a
`card_sensors` line in the trace (`when`, `pstate` or `error`). The close reading comes only after a run that ended
with QUIT: not after a device error (the card may be gone), and not when emfdtd died or closed the pipe (the exit
must stay short then).

**Measured on the M1 (2026-12-28, RTX 4060 Ti):** 3 solves (1 cold, 2 warm) read P0 at every open and every close,
with S11 byte-identical to the reference; and an open card left idle with no work read **P0 at 0, 1, 2, 5, 10 and
15 minutes**. An open TinyGPU card does not drop its clocks while idle.

**Why it matters:** tinygrad 0.14.0 asks the card for maximum clocks at every open, with no time limit
(`NV2080_CTRL_CMD_PERF_BOOST`, `CMD_BOOST_TO_MAX`, duration `0xffffffff`; ops_nv.py:600). That this request is what
holds the idle card at P0 is inferred, not shown; clearing it would change the card's state and is not done. They do not show the card after the
close: once tinygrad unloads the firmware there is nothing left to ask, so idle power after a close needs a meter
at the wall.

**What is not available:** the fan. GSP firmware 570.144 (and the 570.190 that RTX 50 cards may boot) publishes no
fan control or fan-speed reading (`ctrl2080fan.h` is empty; fan RPM appears in the shared data only from 575).

**Stage 2 (built; run on the M1): power and temperature, `card_power_page`.** The firmware fills a
shared page (RM user shared data, class `NV00DE`; `cl00de.h`, identical in 570.144 and 570.190) with average and
instantaneous board power in mW, the GPU temperature (signed 24.8 fixed point, °C x 256), the P-state, the power
limit and the reasons clocks were cut (power cap, thermal slowdown). With the switch on the helper gives the
firmware a zeroed 4 KiB host page and asks for the power, thermal and perf sections every second; reading the page
costs no request to the card. It logs a line a minute during a run (`card sensors: 52.3 W, 61.5 degC, P0, clocks
cut: none`) and the run's peaks at the end (`card sensors over the run: peak ...`). A section the firmware has not
written yet is left out, never shown as 0 W or 0 °C.

```
scripts/tinygpu/setup.sh --card <uuid> --override card_power_page=on --skip-compile
```

The link and poll controls return nothing to check, so the helper says "polling requested" at the start and counts the
page as live only once it has seen a timestamp in it change; until then a still page proves nothing. The firmware
writes the page on its own, so the close is ordered: polling off, the page unlinked (the link control with address 0),
a check that the page's timestamps stand still for 2.5 s (after first seeing them move, when no sample has yet; a page
never seen written gets the controls anyway and "no result"), then tinygrad's unload, then the card's bus mastering
off (even with `sysmem_flush_page` off), and only then is the page freed (the helper's exit). If the unload itself
fails, bus mastering is turned off anyway (a config write, no GSP needed) before tinygrad's error goes on as before;
the same holds with `sysmem_flush_page` on. After end of file (emfdtd gone) the two controls are sent without the
check. A stop control that times out (the GSP not answering) makes the stop send no further control, so the exit stays
inside the watcher's 30 s. If the check fails, the log says `WARNING: the page may still be written` and the close
relies on bus mastering going off. The close steps run with SIGTERM and Ctrl-C held. **The cost:** the close takes
about 2.5 s longer (5 s when no sample saw the page written yet), and a run's printed time includes the close, so a
short job's Mcells/s reads lower; the solve itself is not slower (the same steps per second).

**Not covered:** a run that ends in a device error, a closed reply pipe, a SIGTERM or a Ctrl-C while serving skips the
close steps, so the page stays linked and polled into the unload (the unload and bus mastering off still cover it);
and a helper killed outright (SIGKILL, the watchdog's exit) runs none of this. The signed TinyGPU driver on Apple
silicon does not turn bus mastering off when its connection ends, so the firmware may then write a page the server has
freed, and only the IOMMU's unmapping would stop it (inferred, not shown); the Intel Mac's self-built driver (build 4)
does turn it off then (the Intel session's busmaster test). For this reason the switch is off by default, refused with
`gsp_resident_at_exit` unless `bus_master_off_at_exit` is on too (a GSP left running at exit would go on writing; "The
page on a resident GSP" below) and, on an Intel Mac, refused unless
`guard_card_access` and `sysmem_flush_page` are on and the enabled TinyGPU driver is build 4 or later
(`/usr/bin/systemextensionsctl list` shows `org.tinygrad.tinygpu.driver2 (1.0.0/4)` `[activated enabled]` with team ID
`-`, the ad hoc signed self-built driver; with two such lines the lower build counts; the helper reads it before the
card is opened). Limit: the build number cannot tell our patched source from a later tinygrad source built here
without the patch at build 4 or more; the real fix is our own bundle id at the next driver change. The test-only gate (`EMFDTD_TINYGPU_TESTING=1`) it needed before is lifted after the Intel
session's series (session 14, 2026-12-28, RTX 4060 Ti on mbp-intel, build 7841653660f2, one card, one box, one Mac):
- with the page off (the farm record), 1 cold and 5 warm runs, 6 of 6, each with the summary's card sensors line;
- with it on, 30 of 30 warm runs, each with the page seen written and then still, no failed stop control, and bus
  mastering off; peaks 99.1 to 101.6 W, 46.1 to 47.7 °C;
- a 60,000-step run each way: 180.94 s with the page off and 180.85 s with it on, no measurable cost; with it on the
  peak was 103.3 W and 51.9 °C at P0, with no clocks cut;
- a helper SIGKILLed about 3 s into a run with the page on: the driver logged "bus master off" in the same second, and
  the Mac did not freeze.

S11 was identical in all 38 runs, PCI Status 0x0010 at every point, and no VT-d fault was recorded. A kill during the
open or the close was not tested.

**Where the readings go:** the helper's log (a line a minute, the run's peaks) and trace, and, with either switch on,
one line in the run's `summary.txt`, which the farm returns with every job: `card sensors: P-state P0 at the open;
peak 104.7 W average power, 105.1 W instant, 46.4 degC (the card firmware's own figures)` (emfdtd asks the helper for
it at the end of the run, after the last field is read; a helper that cannot answer leaves the line out).

**Measured on the M1 (2026-12-28, RTX 4060 Ti 16 GB, kernel log recorded, no IOMMU fault or panic):** an open, idle
card drew **25.4-25.8 W** (GPU board power, averaged) at P0 for 5 minutes, warming from 34.3 to 36.9 °C; the page's
P-state matched the P-state control's, and its power limit read 165 W (the card's rated board power). Two short solves
peaked at about 105 W and 46-48 °C with no clock cuts, S11 byte-identical to the reference. Every stop was "polling
stopped", with the firmware clearing the timestamps to 0. **The link control with
address 0 does not stop the writes:** sent first, with polling still on (twice, from a stand-alone probe calling the
helper's stop in the unlink-first order; the `EMFDTD_TINYGPU_TESTING=1 EMFDTD_TINYGPU_RUSD_ORDER=unlink-first` hook
that does the same inside a run is tested with fakes only), the firmware went on writing our page for the next 2.5 s
(no sign of a write to address 0: no IOMMU fault logged, and the firmware kept using our page); only polling off
stopped it. So the close relies on polling off and the stillness check, then bus mastering off; the unlink stays as
NVIDIA's documented de-init, not as a guarantee (whether the firmware rejected it or ignored it cannot be told: the
controls' status is not visible to the helper). Sources and the verified layout: out/telemetry-20261228 (private).

### The page on a resident GSP (built 2026-12-31; run on an RTX 5070 Ti, see below)

**Attended, 2026-12-31 (the M1's RTX 5070 Ti, build 974cef7):** the page filled (38 to 219 W, up to 65 degC, limit 300
W), every close stopped it (polling off answered 0, timestamps and the whole struct still; the unlink answers
INVALID_ARGUMENT every time), and a TEST rating forced a real R1 stop (exit 77, checkpoint, clean close). Warm opens
then failed in three power cycles, the last with the page off (the GSP boot timed out, RPC 4097, and the card left the
bus): the Mac's state, not the build or the page. After a reboot (50 stale TinyGPU driver instances gone) 15 page-off
and 15 page-on warm opens passed, the real record took `card_power_page=on`, and a farm job ran with power and
temperature watched (S11 byte-identical to the earlier build's). The host-state failure's cause is unknown; after a
lost card, reboot the Mac (farm.md, "An eGPU lost while open"). Evidence: git-ignored out/power-session-20261231/.

An RTX 50 card needs `gsp_resident_at_exit` to reopen, and nothing unloads a resident GSP, so the page used to be
refused there. It is now allowed on a GB20x card **only with `gsp_resident_at_exit` and `bus_master_off_at_exit`
both on** (setup, `--tinygpu-check` and the install refuse it otherwise, naming `--override bus_master_off_at_exit=on`;
with the page on, turning `bus_master_off_at_exit` off is refused naming `card_power_page`). The card guard's setup
hint for a GB20x card stays `card_temp_control` until an attended session passes.

```
scripts/tinygpu/setup.sh --card <uuid> --override card_power_page=on --skip-compile   # resident and bus master already on
```

**What keeps a freed page unwritten (read in the sources; the due diligence with file:line citations is in
out/power-page-gb20x/DESIGN.md, private):** not the page's stop but two facts. Bus mastering goes off at the close
(`bus_master_off_at_exit`, read back; measured on the RTX 5070 Ti: 0 DART faults after the close), before the TinyGPU
server frees the page when the helper's connection ends. And the next open resets the card before it turns bus mastering
back on: tinygrad 0.14.0 reads WPR2, and when it is up clears bus mastering, resets the card (a synchronous request:
a function-level reset, else a hot reset) and only then sets it (`nvdev.py:105-111`). There is no NV00DE object on the
GSP to free (the class is kernel-RM only; NVIDIA's own free of one only sets the poll mask to 0), and 570.144's own
driver frees the page without telling the GSP; 610.43.03 adds an explicit de-init with a different (16-byte) layout,
never sent to 570.x firmware.

**The stop on a resident GSP is stricter** (detection, so a firmware that does not stop gets the card stood down
instead of trusted): polling off, then the unlink, sent so the GSP's own status word is read (the reply's control
header, which tinygrad's `rm_control` drops; polling off must answer 0, as NVIDIA's driver requires; the unlink's
answer is logged and not relied on); then the watched timestamps must stand still for 2.5 s; then the **whole 464-byte
struct** must stay byte for byte the same for 2.5 s more (a section the firmware writes outside polling, such as
`shadowErrCont`, fails it). It runs after end of file too (the GSP stays up), inside the watcher's 30 s grace
(`watchdog.DEFAULT_GRACE_SECONDS`). The close costs about 5 s (7.5 s when no sample saw the page written yet). It does
**not** always fit that grace with room to spare: the worst case before the unload starts is 2.5 s (the wait to see the
page written) + 10 s + 10 s (polling off and the unlink, each answered just inside `page_control_timeout_s`; after a
timeout the rest are skipped) + 2.5 s (timestamps still) + 2.5 s (the whole struct) = 27.5 s, which leaves about 2.5 s
for bus mastering off before the watcher's SIGKILL. A GSP that slow after end of file could be killed before bus
mastering goes off (the next open's reset still comes before bus mastering returns). Fitting with margin needs a
shorter `page_control_timeout_s`; no measurement of the GSP's answer times supports one yet, so it stays at
tinygrad's 10 s (open). A helper killed past the grace prints no R7 marker, but it never exits 0, so emfdtd
prints no card-closed line and a farm worker still stands the card down as a generic lost card (fail closed). Log: `card_power_page: polling stopped (timestamps
still over 2.5 s, then the whole page unchanged over 2.5 s more)`; trace: the stop's `card_power_page` line gains
`whole_still` and `statuses`.

**A close that is not confirmed fails the card's close (card guard rule R7).** The stop not confirmed (a timestamp
moved, the struct changed, a control refused, failed or timed out, the page never seen written), the helper reaching
its close with the page still polled (a device error or a closed reply pipe: the close steps never ran; checked before
the unload, so a failed unload cannot skip it), or bus mastering not confirmed off by the end of the unload on a card
whose page was used (its close failed, or the unload raised before it): each prints, on stderr,

```
emfdtd card-guard: rule=R7 close=<1|2|3>
CARD GUARD STOP (R7): the eGPU's shared data page was not confirmed stopped at the close (...); its GSP stays running, so switch the enclosure OFF before the card is used again
```

(`close` 1 the stop, 2 the close steps skipped, 3 bus mastering; ranked in that order, and a marker is printed again
only for a part more serious than one already printed, so a failed stop never hides a later bus mastering failure).
The helper prints it itself because the close comes after the run's last request, where no reply reaches emfdtd. The
card's close then fails exactly like a failed unload (2026-12-31 review, D1): the helper exits 71, so emfdtd prints no
`emfdtd tinygpu: card closed` line (its own exit status stays 0 for a finished run). A farm worker judges the run a
lost card whatever its exit status, with R7's advice (switch the enclosure OFF) in the stand-down record and the job's
reason; the job pauses at its checkpoint, or goes to another device if it has none, and its results are not delivered
(docs/farm.md, "An eGPU lost while open"). A person running by hand sees the two lines: switch the enclosure off. A
page whose start fails on such a card fails the open instead: polling off and the unlink are sent once, without the
close's waits, and the start's failure prints no marker (the open's refusal says what happened); bus mastering goes
off at the helper's exit as usual, and if it is not confirmed off there, the exit prints `close=3` and the helper
exits 71 like any close.

**Exits that never reach the helper's close** (a failed open's exit, a SIGTERM while serving or held during the close
steps) go through Python's atexit, where tinygrad's own unload turns bus mastering off. A backstop registered when
`power_page` is imported (before tinygrad, which is imported lazily, so it runs after tinygrad's unload) checks
bus mastering then: not confirmed off on a card whose page was used, it prints `close=3` and ends the helper with
exit 71 (2026-12-31, second review). **emfdtd never reopens a card whose close failed**: once a helper of the
process ended without a clean QUIT and exit 0 after the card-open line, or with the close-failed status 71
(`kHelperCloseFailedExit`, `quiesce.CLOSE_FAILED_STATUS`) at any point, also before HELLO was accepted (a page
start that failed at the open), a later engine of the same process (a far-field run's second solve, a
`--sweep`'s next value) is refused before it opens the card, naming the earlier close.

How long each of the page's controls on a resident GSP waits for the GSP's answer is the card guard data's
`page_control_timeout_s` (`data/card_guard.json`, 10 s: tinygrad's own wait for any control).

**Not covered:** a helper killed outright (SIGKILL, the deadline's `_exit`) runs none of this, as on Ada; the TinyGPU
driver turns bus mastering on by itself when it starts (a restart between sessions, a sleep and wake, a reinstall),
without a reset; and DART write faults on the M1 are untested (only reads were measured). Open assumptions and the
attended check: out/power-page-gb20x/ (private).

## Card guard (built 2026-12-29 against fakes; not yet run on a card)

The card guard watches an eGPU's power and temperature during a run and stops the run safely when they look wrong.
It runs in the helper, next to the data, so it works with or without the farm (a plain `emfdtd --device <uuid>` gets
the same stop). Design and reasoning: out/card-guard-20261229/DESIGN.md (private).

**What it cannot do.** It cannot see a melting power connector: one 12 V pin can overheat while the board's total
power and the GPU temperature stay normal, and only a meter or probe at the plug sees that (docs/hazards.md, H6).
And **a stop does not remove power**: the card may stay powered and clocked after a run stops (with the GSP resident
it probably does). Only switching the enclosure off removes power, so every alarm says: *switch the enclosure OFF and
check the power plug.*

**Our two cards, plainly:**
- **RTX 5070 Ti (GB20x): the guard is temperature only.** It needs `gsp_resident_at_exit` to reopen, which refused the
  power page until 2026-12-31, so it is watched through `card_temp_control`: no power reading, so no R1 (power over
  the rating), R3 (thermal clock cuts) or R5 (power collapse). A melting connector would not show in any case. The
  page is now allowed there with `bus_master_off_at_exit` too ("The page on a resident GSP", above), built against
  fakes only: the full guard on this card waits for its attended check.
- **RTX 4060 Ti (Ada): the full guard,** power and temperature, through `card_power_page` (allowed on Ada and measured
  there, on the M1 and on the Intel Mac, where it also needs `guard_card_access`, `sysmem_flush_page` and the
  self-built driver at build 4).
- A refusal for want of a sensor switch names the right one: `card_power_page=on` for an Ada record,
  `card_temp_control=on` for a GB20x record.

**Where the readings come from** (per card, in its record):
- `card_power_page` (Card sensors, above): average and instant power, temperature, P-state, power limit, clock-cut
  reasons. The full guard.
- `card_temp_control` (off by default; `setup.sh --card <uuid> --override card_temp_control=on --skip-compile`): the
  GPU temperature asked of the GSP once a second with the read-only control `0x20808513`
  (`THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL`; `0x20800513` only after NOT_SUPPORTED). It shares no memory with the card,
  so it works with `gsp_resident_at_exit`, which the RTX 5070 Ti needs (the page there also needs
  `bus_master_off_at_exit` and is not yet proven on a card). **Temperature
  only, no power reading**: rules R1, R3 and R5 are written as not available, never as passing. Both failure places
  are checked (the RPC result and the control's own status word); any failure or no answer within
  `temp_control_timeout_s` turns it off for the run with one log line, and R4 then stops the run.
  **How the GPU's sensor is found** (at every open of the card, never assumed; `ctrl2080thermal.h` at 610.43.03):
  the control first asks how many thermal targets and sensors there are (`GET_INFO_TARGETS_AVAILABLE` 0x100,
  `GET_INFO_SENSORS_AVAILABLE` 0x500), then, in one instruction list, every target's type (`GET_INFO_TARGET_TYPE`
  0x101) and every sensor's target index (`GET_INFO_SENSOR_TARGET` 0x520); both counts together must fit the
  list's 32 instructions. Exactly one target must be the GPU and at least one sensor must name it; no count, too
  many, a sensor naming a target that does not exist, no GPU target or several, no sensor on it, more GPU sensors
  than one reading list holds (each costs two instructions), or a failed instruction turns the path off with a line
  that lists what was found (`targets: 0 none, 1 memory; sensors: 0 -> target 0, 1 -> target 1`), and R4 refuses
  the run at INIT. On success one line names the sensors read (`reading sensor 0 (target 0, the GPU)`, or
  `reading sensors 0, 2 (target 0, the GPU; the hottest each time)` when several sensors, e.g. core and hotspot,
  name the GPU). Every reading asks again, in the same reply as the values, that each sensor still names that
  target and that the target is still the GPU; every value must lie inside `temperature_plausible_c` in
  `data/card_guard.json` (one bad value fails the reading), and the guard gets the **hottest**; the first reading's
  line names which sensor gave it. **Every reply is tied to its request:** its control header names this control
  and a 1432-byte block, the block's instruction count is the request's, each instruction echoes the request's
  opcode and client field (a stale reply to an earlier request fails), every instruction ran with result 0, and the
  successful count equals the list's length. Two reading requests are identical byte for byte, so a late reply of
  an earlier reading would pass every echo check: that is why any timeout turns the path off for the run and its
  late reply is only drained, never taken. Two scenarios in `card_temp_control.feature` pin the halves: "A late
  reply to an identical reading request passes every echo check and is taken" (the stale reply is accepted), and
  "A GSP that never answers turns the path off after the bounded wait" with "After a timeout the late reply is
  drained once ..." (the path stays off after a timeout and its late reply is only drained). **Every output is pre-filled with a sentinel** (a type `TARGET_UNKNOWN`,
  an index or count `0xFFFFFFFF`, a reading `INT32_MIN`), so an instruction that comes back "executed, OK" but wrote
  nothing is refused instead of read as 0 degC or target 0. Each discovery reply and the first reading's are logged
  with their raw words in hex (stderr: `card_temp_control: counts reply to 0x20808513: [0] 0x100 result 0 executed
  1 operands ...`; with `EMFDTD_TINYGPU_TRACE`, a `temp_control_reply` line with all eight operand words). Three
  controls go out before the first reading; with the 2 s timeout a GSP that stalls on them refuses the run at INIT
  (the first-sample wait is 5 s), which fails closed. **Measured on the card (2026-12-30 evening, attended, RTX 5070
  Ti on the M1):** `GET_INFO_TARGETS_AVAILABLE` (0x100) and `GET_INFO_SENSORS_AVAILABLE` (0x500) answered 1 target
  and 1 sensor; `GET_INFO_TARGET_TYPE` (0x101) said target 0 is type 1 (the GPU); `GET_INFO_SENSOR_TARGET` (0x520)
  said sensor 0 names target 0; the first reading (0x1500) was 0x19 = 25 degC at idle. Every check held on the real
  replies: outputs pre-filled with sentinels, the 1432-byte reply header, every echoed opcode and client field, and
  the exact successful count; solves then read 26 to 37 degC, and a TEST maximum of 41 degC stopped a run by R2 with
  its checkpoint (out/card-guard-20261230/m1-retry/RESULT.md, git-ignored). Why: the first version (2026-12-29) read
  sensor 0 and took `GET_INFO_SENSOR_TARGET`'s
  answer, a target *index*, for a target *type*; on the RTX 5070 Ti (2026-12-30) it said "sensor 0 targets none, not
  the GPU", which meant sensor 0 names target 0 (confirmed on the card that evening: target 0 is the GPU), and R4
  refused the run (docs/lessons.md 67).
- `guard_unwatched`: the last resort for a card with no sensors at all; it runs without the guard, and its summary
  and `--json` document say `card guard: OFF (guard_unwatched)`. Refused, at the setup command already, together
  with either sensor switch. **A card with no sensor switch and no `guard_unwatched` is refused before it is opened**
  (R4), so every existing record needs one of the three (deployment note: the RTX 5070 Ti's record needs
  `card_temp_control` until the page on its resident GSP has passed its attended check). The refusal leads with what to do, within the
  farm's last 200 characters: `CARD GUARD REFUSED (R4) before the card was opened: run scripts/tinygpu/setup.sh
  --card <uuid> --override card_temp_control=on ...`, and says nothing about switching the enclosure off (the card
  was never opened).
- A card model with no entry in `data/card_guard.json`, or a data file whose values are of the wrong type or out of
  range (every rule value and card figure is checked), is refused before it is opened (R0), never run unwatched.
- With both sensor switches on, the page is used (it has power) and the control is not asked: comparing the page's
  temperature with the control's (the attended session's plan) takes two runs, one with each switch.

**The rules** (limits in `data/card_guard.json`: per card model the board power and maximum temperature from NVIDIA's
spec page, each with its source; the page's own live power limit wins over the data file; every multiplier and window
there is provisional, for the advisor and then the user):

| Rule | Condition | Action |
|---|---|---|
| R1 | average power above limit x 1.10 for 3 distinct readings in a row | STOP |
| R2 | temperature at or above the card's maximum / within 5 °C of it | STOP / WARN once |
| R3 | firmware cut clocks for thermal slowdown / still cut after 30 s | WARN once / STOP |
| R4 | a needed reading whose firmware timestamp has not moved for 5 s while the solver steps; no readings within 5 s of the start | STOP / the run does not start |
| R5 | power under 10 % of the run's median for 3 s while the solver steps | WARN |
| R6 | temperature rise, °C/s | recorded only |
| R0 | no data file or no entry for the card model | the run does not start |
| R7 | at the close of a GB20x card whose GSP stays running, its shared data page not confirmed stopped or bus mastering not confirmed off ("The page on a resident GSP") | the card's close fails (the helper exits 71, no card-closed line); a farm worker stands the eGPU down as a lost card, with R7's advice, and pauses the job |

R4 is judged on the firmware's own timestamps, on every sample once the run has started (a checkpoint's save as well
as a step), so a long request is not a stale page; the guard is blind for the length of one request (it samples
between requests). A reading that cannot be right is not taken as one, and R4 then decides: a temperature outside
`temperature_plausible_c` (-40..150 °C), a power below 0 or above the rating times `power_plausible_factor` (2), and
exactly 0 W while the solver steps (an idle open card draws about 25 W). The page's live power limit is used up to
the rating times `limit_clamp_factor` (1.2), and clamped and logged above it (a limit of 1e6 W would switch R1 off).
R3 needs the page's clock-cut section: a card that never fills it gets no R3 at all (the samples have no
`clocks_cut`). R5's median is a bounded window of the latest `collapse_window_samples` (600) stepping samples. The
guard never fails open: an alarm is queued before it is logged and the log never raises (a closed stderr or a full
disk), any error in its own sampling during a run is an R4 STOP, and a sample its rules cannot judge leads to R4 once
none has been judged for 5 s.

**What a stop does.** The helper puts integer words after the port words of every STEP reply (rule, action, watts x
10, °C x 10, flags; docs/lessons.md 63); a refused request gets the protocol's GUARD status with the same words. emfdtd
stops at the next quiet point, writes a checkpoint when `--checkpoint-dir` is given (the job is never dropped), prints
`emfdtd card-guard: rule=R<n> [watts_x10=N] [degc_x10=N] [temp_only=1]` on stderr (a reading not read is left out,
never 0) and the alarm's text, and **exits 77**. The helper still serves the checkpoint and QUIT and closes the card
normally; it is never killed for a stop (H1). If emfdtd does not act, the helper refuses further STEPs itself after
`stop_grace_s`. A warning prints `emfdtd card-guard-warning: ...` and the run goes on. A STOP in the chunk where the
run would have finished wins (no result; the resumed job finishes it), and so does one found after the last STEP (it
rides on the SENSORS reply at the end of the run); a STOP at the first readings refuses INIT. If the STOP's checkpoint
cannot be written (a full disk), the run still ends with the marker, the alarm and exit 77, and says `checkpoint
failed: <reason>`; a refusal where no quiet point was reached (INIT, or a STEP after the grace) names the checkpoint
folder's earlier state as kept. The `--json` document's `checkpoint_state` is `written`, `kept`, `failed: ...` or
`none`. The window shows each alarm in its run pane, read out by a screen reader (a stop at once), with the same text;
the window cannot run a TinyGPU card yet. A `--sweep` gets the stop and the exit status but writes no
`card_sensors.jsonl` and prints no warnings (its runs do not pass the run folder to the helper).

**Words that cannot be read stop the run (2026-12-30 review).** Only words of the known version whose action is
0 mean "all well": words cut short, of another version, or a STEP reply that is not exactly the port words and
the guard's words are a STOP by R4, and so is any action but a warning (1), on a STEP reply and in the
SENSORS reply's `guard` field alike. HELLO says `"guard": "armed"` or `"off"`; when the guard watches the card
and the SENSORS reply at the run's end is lost or cannot be read (a STOP pending there could be in it), the run
stops by R4 with exit 77 instead of ending as if all were well. A run that pauses asks the same reply after its
checkpoint: a STOP raised during the pause's own save ends it with exit 77 and that checkpoint, never 75 (a farm
stands a card down only on 77). A data file of the wrong JSON shape (a list, a card that is a string, an entry of
another JSON kind than the installed file's) is an R0 refusal naming the file, never another error.

**A forced STOP for an attended session.** `EMFDTD_CARD_GUARD_TEST_DATA=<file>` names a copy of
`data/card_guard.json`, for example with the card's `max_gpu_temp_c` lowered to 40 (the lowest the validation accepts),
so R2 stops the run on an ordinary warm-up through the normal close (checkpoint, exit 77, QUIT; the helper is never
killed). It is honoured only with `EMFDTD_TINYGPU_TESTING=1` exactly as well (in emfdtd and again in the helper's own
environment); without it the variable is ignored, with a line on stderr saying so.

**A TEST file may only tighten (the 2026-12-30 review).** emfdtd passes the installed file as `--guard-data` and the
TEST copy beside it as `--guard-test-data`; the helper loads both before the card opens and uses the copy only when
it is no looser in every value (`guard.TEST_DIRECTIONS`): limits, factors, sample counts, durations, periods and
the grace at or below the installed ones; `temperature_warn_below_max_c` and `collapse_fraction` at or above;
`temp_control_drain_s` and `collapse_window_samples` equal (neither way is plainly tighter); `required_sections`
and `thermal_cut_reasons` a superset; `temperature_plausible_c` inside the installed range; each card's
`board_power_w` and `max_gpu_temp_c` at or below; and exactly the installed fields and cards at every level (an
unknown field is refused, never ignored). Anything else is refused before the card opens (R0) naming the value and
the TEST file (`CARD GUARD REFUSED (R0) ...: fix the TEST data file <path>`); before the review a copy could raise
a card's rating to 2000 W and leave R4 watching the P-state only. Lowering `board_power_w` also lowers the
plausible power bound (`power_plausible_factor` times it) and the clamp on the live limit: a load reading above
the lowered bound is then no reading, and the run stops by R4 after `stale_stop_s`, not by R1.

A run made with it says `card guard: TEST data file: <path>` on stderr at the start and before the stop's marker,
in `summary.txt`, and in the `--json` documents (`card_guard_test_data` in a finished or paused run's,
`test_data_file` in a stop's), so its result never passes for a normal run. Its checkpoint records the file's path
and content hash: it resumes only with the same file and content, never as a normal run, and a normal checkpoint
never resumes with a TEST file (exit 65, `emfdtd: checkpoint refused: ...`). `--sweep` is refused while a TEST
file is honoured (exit 2): a sweep's outputs do not all name it.

**Where the readings go.** Every sample is one JSON line in the run folder's `card_sensors.jsonl` (appended, so a
resumed run keeps the first part's), with `t_s`, `unix_s`, `source` (`page` or `control`), `avg_w`, `inst_w`, `degc`,
`pstate`, `limit_w` and `limit_source` (`page`, `clamped` or `data`), `clocks_cut`, `stepping`, `degc_per_s` and, temperature
only, `not_available`; a section the firmware has not written is left out, never 0. Alarms are lines there too. With
`EMFDTD_TINYGPU_TRACE` set each sample is also a synced trace line (`card_sample`, `card_alarm`). The run summary's
card sensors line is followed by the guard's (`card guard: watched (...), N samples, no alarm`).

**Tested with fakes only** (no card opened): `card_guard.feature` and `card_temp_control.feature` (the helper),
`tests/cpu/card_guard_test.cpp` (the stop at a quiet point, exit 77, the marker and text), the `[card_guard]`
scenarios in `tests/tinygpu/` (the reference device with a scripted page through the test hook
`EMFDTD_TINYGPU_TEST_SENSORS`, accepted only with `EMFDTD_TINYGPU_TESTING=1`), `scripts/tinygpu/cli_card_guard_check.sh`
(ctest `tg_cli_card_guard`: emfdtd itself with a stand-in Python that runs the real helper on its reference device;
exit 77, the marker, the checkpoint, the samples file, the `--json` document, the R4 refusal, the resume) and
`scripts/ui_card_guard_check.sh` (the window, with the test aid `EMFDTD_TEST_CARD_ALARM`). If the guard's own rules
fail on a sample, it fails closed: R4 stops the run once no sample has been judged for 5 s. After a timed-out
temperature control its late reply is taken off the GSP's queue once, between requests and before the close
(`temp_control_drain_s`, 10 s), because tinygrad matches replies by their RPC function only; the control's own reply
is checked to name its control; and `card_temp_control` turns bus mastering off after a failed GSP unload, as the page
does. Shown on the RTX 5070 Ti (2026-12-30, attended): its GSP answers the temperature control `0x20808513`. Not
shown: whether GB203 firmware fills the page; which targets and sensors it reports and a temperature read through
the discovery above (fakes only, among them one whose sensor 0 names a GPU target 0 and one whose GPU is target 1);
the RTX 5070 Ti's real baselines (the planned attended session). The farm's side
(exit 77 pauses the job at its checkpoint and stands the eGPU down; a solver without exit 77 gets no eGPU offers)
is in docs/farm.md, "A card guard stop", built against stand-in solvers.

## Tracing a freeze (built 2026-12-27; opt-in; used on the card in the 2026-12-27 sessions)

A freeze of the whole Mac leaves no log: the helper's stderr goes with it. With `EMFDTD_TINYGPU_TRACE=FILE` in
emfdtd's environment (emfdtd passes it to the helper), the helper appends one JSON line per phase to FILE and makes
each durable before going on (`fcntl(F_FULLFSYNC)`, which on macOS also empties the drive's cache; `os.fsync` where
there is none). After a reboot, the last line names the last phase reached.

```
EMFDTD_TINYGPU_TRACE=out/trace-$(date +%Y%m%d-%H%M%S).jsonl emfdtd BOARD.json --gpu --device <uuid> ...
```

Each line has `phase`, `ms` (monotonic milliseconds since the helper started), `wall` (local ISO time with its
offset, to match other logs), `pid` and, with `guard_card_access` on, the guard's counters (`guard`). The phases, in
order: `start` (mode, card, its overrides); `driver_instances` (the TinyGPU driver's running processes and registered IOUserServer objects, as the `--tinygpu-check` row counts them, or `unknown`; only with the trace on, and never holding up or failing the open); `open_begin` (immediately before the card open); `open_pci_status` (PCI Status as the previous run left it, read as soon as tinygrad has the card's connection and before any reset: `open_begin` comes before the connection exists); `refuse_warm_open`,
`sysmem_flush_page` (old and new `_HI` and `_ADDR`, the page), `pcie_link_pin` (old and new Link Control 2, Link
Status), or their `..._refused` lines; inside the boot (`tinygpu_helper/boot_trace.py`): `pci_reset_done` (after
tinygrad's PCI reset of a warm card returns), `booter_begin` (immediately before the booter, the SEC2's HS ucode in
`NV_FLCN.init_hw`; it carries every host buffer allocated so far: size, bus address ranges, tinygrad's call site),
`booter_done`, `gsp_status_queue_up` (the GSP has initialized its status queue); `quiesce_done` after a boot that did
not complete; `open_done` or `open_failed` (with the open's later buffers); `first_submit` (immediately before the
first kernel submission), `first_launch`, `first_result`; `progress` about every 5 s of wall time during STEP
requests, with the steps submitted (checked per request, no thread); `quit`, `eof` or `device_error`; `unload_begin`
(immediately before tinygrad's GSP unload, with PCI Status), `bus_master_off_at_close` (PCI_COMMAND before and after, PCI Status; with `bus_master_off_at_exit` on also `bm_off_at_exit_close` with the read-back's two bits, or `bm_off_at_exit_failed` with the reason, and `bm_off_at_exit_open` at the next open with the first PCI_COMMAND tinygrad reads), `flush_cleared`, `unload_done` (with PCI Status; the guard's counters there include the
unload's requests) or `unload_failed`; `guard_stats` and `exit` (with the count of host buffers allocated after the
open). Each sync costs 10 to 60 ms on the Intel Mac and shifts the stage it brackets, so inside the boot there are
only those four lines (FWSEC-FRTS before the booter gets none) and the buffers ride on them instead of a line each. Lines come immediately before the open, the first submission and the
unload, so a freeze falls between two synced lines. Only phase lines, never one per request: each costs one write
and one sync. A file that cannot be opened or written is said once on stderr and the run goes on without it. A
helper ended by SIGKILL or its deadline writes no `exit` line; that absence is itself the answer.

## Intel Mac (experimental)

> **WARNING: EXPERIMENTAL AND NOT SUPPORTED. The supported TinyGPU path is Apple silicon only.**
> **This is an independent project. It is not affiliated with, endorsed by or supported by tinygrad or the tiny
> corp. tinygrad does not support Intel Macs. Please do not report problems with this Intel path, our patches or a
> driver built from them to tinygrad: report them here.**
> **Disclaimer: if you choose this route, you do so entirely at your own risk.** It weakens your Mac's security, it
> crashed the test Mac before the fixes described here, and it has been tested on one Intel Mac, one card and one box
> only. Use a machine you can afford to lose data on, keep backups, and expect no support. The software comes with no
> warranty (MIT license; tinygrad's driver patches under tinygrad's MIT license).
> - **What it weakens:** System Integrity Protection (SIP) stays **off** for as long as the driver is installed, and the
>   driver is a self-built, ad hoc signed DriverKit extension whose development entitlements let any local process open
>   it (`allow-any-userclient-access`).
> - **What was observed** (Intel MacBook Pro 2018, RTX 4060 Ti, 2026-12-27): before the fixes below, three GSP starts each
>   crashed the Mac with a fatal CPU error (T2 report "x86 CPU CATERR", no macOS panic text); host memory corruption
>   after a failed start was not ruled out. After the first two fixes the card still left the bus at 2 of 3 warm starts;
>   with the close fix (75009c9) 0 of 94 warm starts lost it (30 in session 10, 64 in session 11 incl. one after 45 min idle and three 60,000-step runs; 95 % upper bound 3.1 % per warm start; one Mac, one card, one box; not shown: ~20 cold starts, sleep, a power cut with a helper or the server connected, farm use) (as
>   reported by the Intel Mac's session). Measured on one Mac, not promised.
> - **With `guard_card_access` on, the Mac did not freeze in 2 of 2 card losses**, and a power cycle of the box brought
>   the card back. The guard cannot stop a request already in flight when the card leaves, so a freeze is not ruled
>   out.
> - **Use only a machine you can afford to lose data on, and make a backup first.**
> - Removal and undo are at the end of this section; `scripts/tinygpu/intel-setup.sh undo` prints them.

**What was shown** on one Intel MacBook Pro 2018 (MacBookPro15,1, T2, Thunderbolt 3, macOS 15.8.5, VT-d on, SIP off)
with one RTX 4060 Ti in a Sonnet eGFX Breakaway Box 650 OC, on 2026-12-27 (evidence private: out/tinygpu-intel-20261227/
SESSION.md): a full open and a 4 MiB copy (session 5); the patch test board for 3,000 steps through the helper with all
four boot overrides, S11 byte-identical to the M1's (session 6; warm runs later with `refuse_warm_open` off); 60,000 steps, S11 SHA-256 equal to the M1's (session 7);
then 1 cold + 30 warm runs back to back with the close of 75009c9 (bus mastering off before the flush registers go to 0),
no card lost, every S11 byte-identical to the M1's (session 10; session 11 added 64 more warm runs, among them one after
45 min idle and three 60,000-step runs, again none lost: 94 of 94 warm; before that change warm starts lost the card 2 of 3
times, each with PCI Status bit 13, Received Master Abort, set beforehand). 0 of 94 bounds the warm loss rate below
about 3.1 % (95 %). **Not shown:** which of `sysmem_flush_page` and `pcie_link_pin` matters for a cold start, about 20
cold starts, a power cut with a helper or the TinyGPU server connected, sleep, farm use, another Intel model, another card
or box, a dock in the chain.

**Provenance (as tested).** The same values are in `scripts/tinygpu/intel/provenance.json`; `intel-setup.sh` refuses
while any value there starts with `PLACEHOLDER`. A user's own build is checked by its source and its own recorded
CDHashes, not by the built hashes below (rebuilds were never shown to be byte-reproducible).

| Input | Value |
|---|---|
| tinygrad release at run time | 0.14.0, PyPI wheel sha256 `d2a5bea33c637fdf105963632329876b3d3253d38295ac1ffd2ff81646d93be3` (tag `v0.14.0` = `6f87158d77f66a36d5f8bbe915170b24e2acabe8`) |
| Driver source | tinygrad `extra/usbgpu/tbgpu` at PR 17776, commit `4ccc1000e692be577ab3d9fee191fdd0c5ae44f8`, tree `c543e0798e3b0ab3cbccb9f3b3b8756c1be2df6c` (base master `54d69f439fa371506e5daa6600067ec22a8e8f55`, whose `tbgpu` equals `v0.14.0`'s); per-file SHA-256 in provenance.json `source_pr17776` |
| Our patches (`scripts/tinygpu/intel/patches/`, MIT with tinygrad's notice) | `nvidia-only.patch` `034fd1b48535db186f39f014ad5ac95925eb803b25b42f8556943023f737d5f8`; `dext-stop-busmaster.patch` `b0ecacaca56b49c349dcfbcb87c24dcef41867eaaa7e5e159b553123c1c10bcd`; `dext-version-4.patch` `03839f5ba7db8dad357c78ecaaa71c54dd1a725724600793ed8066a4b6d1c1fb`; the patched files' SHA-256 in provenance.json `source_as_built` (all 28 checked 2026-12-27) |
| Build (build 2) | `./install_nosip.sh --build` in `installer/` (Debug, ad hoc signed), Xcode 26.3 (17C529; xip sha256 `cf87232e0419785170edcfa070b750f28808ec00b489ab540c08b7d197c79ae4`), DriverKit SDK 25.2, on macOS 15.8.5 (24H350); build log sha256 `203f24debc9e68e2374d9d2ad53154d512b0b9b26d354d4ae54b6230af8528b9` |
| Built app | `TinyGPU.app/Contents/MacOS/TinyGPU` sha256 `f83663a2ba1a76caa7d599816d61c08199df3f3d908c07c011a74c862796aa29`, CDHash `97d4610e9332fe942e4b9af5d477cecf00aa0537` |
| Built driver extension | `org.tinygrad.tinygpu.driver2` 1.0.0 (4), binary sha256 `64ed42db0966d9c9286dc925a0e248a0a5efb65954bc9725e00200eadda0eb1a`, CDHash `5cbeffa27056e97eccfeef3651da02bc8e88e243`, Info.plist sha256 `f228445128af4f94ea90236191a448307cad800d1f396dc03e81076b96cbb93b` |
| Machine | MacBookPro15,1, macOS 15.8.5 (24H350), SIP disabled, VT-d on (unchanged) |
| emfdtd (x86_64 builds) | sessions 6, 7 and 8: `1342226aa8a637794a3a5dc8b8f7580e2b0e350b` (sessions 7 and 8 from the build in pr13-build/src, per the Intel Mac's session); session 9: `cb10c51`; session 10: `75009c9b6e46c935f91043d623e4dea3c96bf46f`. Sessions 4 and 5 ran stand-alone boot scripts, not emfdtd. Helper overrides `guard_card_access`, `sysmem_flush_page`, `pcie_link_pin`, `refuse_warm_open` (off for the warm runs) |
| Verified | 2026-12-27: driver build 2 ran sessions 4 to 11 on that Mac (hashes from its provenance notes) |

Kernel cubins on that Mac (sm_89; from its provenance notes, which do not say which session's cache they were read
from; the kernel sources are the same at 1342226, cb10c51 and 75009c9, and the cubins are named by that source's hash,
so a later emfdtd with other kernels has others):

| Cubin | SHA-256 |
|---|---|
| `fdtd_accum_sm_89_e6ccc693dc3a6abe.cubin` | `3f2ff61ec9556173c9a6fb7105b22799be0952546796cd5ec4832f165fbaae38` |
| `fdtd_counter_sm_89_397e4cb958a77c95.cubin` | `c7c9953ce2a4f7abdc35fe659b583a8edb314675df5bad42b2383479cfc79e8f` |
| `fdtd_e_disp_sm_89_62115953e1798075.cubin` | `d26ed75625c9cd73d2c4c1bcb3f8cbf72c612fed5a6f7cd74a8ac78cf81f298d` |
| `fdtd_e_sm_89_03a65d855c52a4d9.cubin` | `47a92996abedbd6d102b5b9f74dcefbd0d4d38b180d5cf4483d433397ff9f735` |
| `fdtd_h_sm_89_a43e38cf1d83eb20.cubin` | `986157ca2a572f892bfbf04f0f6d84dd4ad03b59a3f973028365ed34ee5412d0` |
| `fdtd_ports_sm_89_24d57422b6048d78.cubin` | `437226dcfa0c82ffe23de9b4b23af32c8b98f5bf7feb69fc8bd7b71f2d36973a` |

**Setup, by hand, in this order.** `scripts/tinygpu/intel-setup.sh` checks and records; it never changes SIP, VT-d,
Startup Security or System Settings, never builds, installs or approves anything, never opens the card and never uses
sudo. Every action needs `--i-accept-the-risks` and prints the warning first.
1. **Back up the Mac.**
2. **SIP off, yourself:** start up in macOS Recovery (hold Cmd-R at start-up), open Terminal from the Utilities menu,
   run `csrutil disable`, restart. Leave VT-d and Startup Security as they are. `csrutil status` must say
   `System Integrity Protection status: disabled.` (a custom configuration is refused).
3. **Tools:** Xcode 26.3 (the version tested), Homebrew's Python 3.12 (`/usr/local/opt/python@3.12/bin/python3.12` on
   Intel), and a tinygrad checkout at the PR's commit:
   `git clone https://github.com/tinygrad/tinygrad && cd tinygrad && git fetch origin pull/17776/head && git checkout 4ccc1000e`
   (or `v0.14.0` with `gh pr diff 17776 -R tinygrad/tinygrad | patch -p1`).
4. **Check the source and patch a copy:** `scripts/tinygpu/intel-setup.sh --i-accept-the-risks verify-source --tinygrad
   ~/src/tinygrad --work ~/emfdtd-tinygpu-intel`. It copies `extra/usbgpu/tbgpu` into a new folder, checks every file
   against `source_pr17776`, applies the three patches (dry run first), checks every file against `source_as_built`,
   and prints the next steps with that folder's path.
5. **Build and install, yourself:** in that folder's `extra/usbgpu/tbgpu/installer`, `./install_nosip.sh --build`; if
   tinygrad's signed TinyGPU.app is installed, turn its driver off and delete `/Applications/TinyGPU.app` first; then
   `cp -R build/Debug/TinyGPU.app /Applications/` and `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU install`, and
   turn TinyGPU on in System Settings > General > Login Items & Extensions > Driver Extensions.
6. **Record this Mac's build:** `intel-setup.sh --i-accept-the-risks record-build --source <the folder from step 4>`. It
   checks that the installed app and driver extension are the ones built there (CDHash), that `systemextensionsctl
   list` shows `(1.0.0/4) [activated enabled]` and that the copy macOS runs (`/Library/SystemExtensions/*/
   org.tinygrad.tinygpu.driver2.dext`, read with `codesign -dvvv`, no sudo) has the same CDHash, then records them
   (`~/Library/Application Support/kicad-em-fdtd/tinygpu-intel-build.json`).
7. **The helper's venv, tinygrad's TinyGPU zip and the kernels, without opening the card:** `scripts/tinygpu/setup.sh
   --python /usr/local/opt/python@3.12/bin/python3.12 --card 746710de2803aaaa --arch sm_89` (compiles in Docker; not
   tried on the Intel Mac) or `--skip-compile` and a copy of a kernel cache set up on another Mac with the same emfdtd
   (the sessions did this; the card's record carries over, since its uuid comes from its box on both Macs). **On an
   Intel Mac never run setup.sh without `--arch` or `--skip-compile`:** its compile step would open the card before the
   overrides below are recorded. The zip matters: without it in tinygrad's download cache, tinygrad replaces your build
   with its signed release app at the next card open. setup.sh ends with the helper's checks and exits 1 here: the
   `intel_mac` row fails until step 8 turns `guard_card_access` on (and the kernels row until the cubins are there).
8. **The card's overrides:** `intel-setup.sh --i-accept-the-risks configure --card 746710de2803aaaa` records
   `guard_card_access` (mandatory), `sysmem_flush_page` and `pcie_link_pin` on and `refuse_warm_open` off, for a card the
   helper lists, without opening it (warm reopens through tinygrad's reset passed 94 of 94 times with these settings);
   `--refuse-warm-open` records it on instead, so every run after the first needs a power cycle of the enclosure.
9. **Before each session:** `intel-setup.sh --i-accept-the-risks check` (the installed app and the driver extension
   macOS runs are still the recorded build, version `(1.0.0/4)` is enabled, the zip is cached; after a reinstall macOS
   keeps the old copy until a restart, and the check refuses until then) and `emfdtd --tinygpu-check`, whose last row says
   `intel_mac  Intel Mac: experimental TinyGPU path ...; guard_card_access required: on for <uuid>`; the farm doctor's
   eGPU check shows the same line.
10. **First run:** one short run (`--set max_steps=3000`) with `EMFDTD_TINYGPU_TRACE` set ("Tracing a freeze").

A cache set up on this Mac before 2026-12-27 holds the card under `746710de2803cb02`: move it with
`scripts/tinygpu/setup.sh --card 746710de2803aaaa --adopt --from 746710de2803cb02` ("Which card is which").

**Recovering a lost card.** A run fails because the card has left the bus (the guard logs it; config reads give all
ones). Then: wait until the helper has exited **and** the TinyGPU server is stopped (stop it by a pid you have checked
is `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU server ...`: `lsof $TMPDIR/tinygpu.sock`), then switch the box off
and on. The Mac may stay running. Hot power-offs were clean 5 of 5 times on the Intel Mac (one lost card, four healthy idle
cards), all with no helper and the server stopped; with the server running or mid-job it is untested. One stale driver process stays
behind after each removal.

**Keep the Mac awake (required before farm use or long runs).** Sleep with this card attached has NOT been tested on
the Intel Mac: a sleep or wake while the card is open is exactly the kind of event that can take a Thunderbolt device off
the bus, and the guard cannot stop a request already in flight. Before you leave the Mac running jobs:
1. Keep it on its power adapter (a laptop on battery may sleep or throttle no matter what you set).
2. System Settings > Battery (or Energy Saver) > Options: turn on "Prevent automatic sleeping on power adapter when the
   display is off"; turn off "Put hard disks to sleep when possible"; "Wake for network access" may stay on.
3. Or in Terminal (you type it; this project never runs sudo for you): `sudo pmset -c sleep 0 disksleep 0`, and check
   with `pmset -g custom` (the "AC Power" block should show `sleep 0` and `disksleep 0`). The display may still sleep.
   To undo: `sudo pmset -c sleep 10 disksleep 10` (or your previous values, noted from `pmset -g custom` first).
4. Do not close the lid of a laptop running jobs unless an external display, keyboard and power keep it awake
   (clamshell mode); a closed lid otherwise sleeps the Mac.
5. For a single long run without changing settings: `caffeinate -s emfdtd ...` keeps the Mac awake on power while that
   command runs.
If the Mac did sleep with the card attached, treat the card as suspect: let the helper exit, stop the TinyGPU server,
power-cycle the box, and run `scripts/tinygpu/intel-setup.sh --i-accept-the-risks check` before the next job.

**Removing the eGPU.**
- **Recommended:** let any run finish, shut the Mac down, wait until it is completely off, then switch the box off and
  unplug it. Nothing can be using the card then, and macOS shows no notice.
- **With the Mac running:** only when no run is going, the helper has exited and the TinyGPU server is stopped; then the
  box off, then unplug. 5 of 5 such removals were clean on the one Intel Mac tested, none with a helper or the server
  connected.

macOS may show "GPU Not Disconnected Properly. Disconnect safely from the menu before unplugging or turning off." when
you switch the box off with the Mac running. macOS probably shows it because it has no graphics driver for this card, so its own
menu cannot disconnect it (Apple's `SafeEjectGPU` does not list the card). If you followed the steps above, the card was
already idle and you can dismiss the notice. If a run was going, the notice is right: that run is lost. On the Intel Mac
macOS logged 3 of 5 removals as unsafe, its flag for this notice (the notice was seen at two; the third was not asked); all three came after simulations had run since power-on, and the two without it had no run and a short attach time, so which of the two matters is not known; not seen on the M1 Pro in several.

**Undoing everything (UNTESTED: neither this order nor another has been tried on the Intel Mac).** The plan, every
step before SIP goes back on: `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU uninstall`; check that
`systemextensionsctl list` no longer shows `org.tinygrad.tinygpu.driver2` as `[activated enabled]`; delete
`/Applications/TinyGPU.app`, the build record and the folder from step 4; only then turn SIP back on (macOS Recovery,
Terminal, `csrutil enable`, restart).

## When an RTX 50 card arrives

The order of out/tinygpu-multi-20261226/PLAN.md, section 8, with the commands this build adds. One card on the Mac at a
time; never retry a failed open on a timer; never kill a helper with the card open; keep the Mac awake
(`caffeinate -dimsu`).

0. Do this only after the farm's one-time uuid steps (docs/farm.md, "An eGPU on a Mac"): a build from before this
   change reads a cache that this setup has written to (schema 2) as "no setup". Otherwise give every command a cache of
   its own (`EMFDTD_TINYGPU_CACHE=...` and `--cache`), leaving the live one alone.
1. Take the RTX 4060 Ti out of the farm while idle (a person), switch its box off and unplug it.
2. Plug in the new box with the card alone. `emfdtd --list-devices --backend tinygpu` shows one row, uuid
   `746710de2c05xxxx`, "needs setup", its root and enclosure. Note the uuid.
3. Compile without opening it: `scripts/tinygpu/setup.sh --card <uuid> --arch sm_120 --no-config` (Docker; the card is
   not opened; the sm_89 card's record and cubins stay beside it in the same cache).
4. **Open 1:** `scripts/tinygpu/setup.sh --card <uuid> --no-config` (without `--arch` it opens the card under emfdtd's
   TinyGPU lock and records its name, VRAM and GPU UUID; the cubins from step 3 are kept), then the helper's card pytest
   (`EMFDTD_TINYGPU_TESTS=1`: the bit-identical gate). If the GSP does not boot ("RPC call 4097 failed with result
   101"): switch the box off for 10 s, then `scripts/tinygpu/setup.sh --card <uuid> --override gsp_fw_570_190=on
   --no-config` (it downloads the 570.190 files, then opens the card with them) once.
5. **Opens 2 to 4:** three short runs in a row (`emfdtd tests/data/bit_identical/patch_2g45.json --gpu --device <uuid>
   --set max_steps=3000`). If a reopen fails: power-cycle the box, then `--override gsp_resident_at_exit=on` (which also
   turns `bus_master_off_at_exit` on: "Bus mastering off at close"), power-cycle again and repeat the three runs; if it still fails (BAR reads of all ones after the reset), stop (above).
6. Only then the card suite, a benchmark-size farm job to seed its speed, and the farm (docs/farm.md).
6a. **Card sensors** (each step with the user's yes; "Card sensors" above): first `card_sensors` alone (`setup.sh
   --card <uuid> --override card_sensors=on --skip-compile`, then a cold and two warm short runs: P-state at every
   open and close, S11 unchanged), then `card_power_page` the way it was rehearsed on the RTX 4060 Ti: the probe in
   the normal stop order with the kernel log recorded (out/telemetry-20261228/tools/power_probe.py: idle watts,
   temperature, the page's P-state equal to the control's, "polling stopped", no IOMMU fault), then short runs with
   it on. A GB20x card may boot GSP firmware 570.190; its controls and page layout were compared with 570.144's
   and are the same. **A card record with a switch an older build does not know makes that build refuse the card**
   (`unknown TinyGPU override`): before the farm's pinned solver is a build that knows the switch, take the key
   out of the record (not just `=off`) or use a cache of its own.
7. Back to the RTX 4060 Ti: unplug the new box, plug the 650 OC in, `emfdtd --tinygpu-check`.

## Recovering a card that will not open (measured 2026-12-26)

**Never kill a helper while it has the card open, least of all mid-kernel.** Each time a helper was SIGKILLed
mid-kernel on 2026-12-26 (twice by the watchdog's card tests, once by a farm cancel before the grace existed) the
card could not be opened afterwards: tinygrad says "No interface for NV:0 is available" (2 sub-exceptions), and
emfdtd's TinyGPU lock reads free over the unusable card.

*Why (measured, from the kernel log):* in the same millisecond as the kill (12:41:02.253) the kernel logged a DART
(the IOMMU) fault on the eGPU's PCIe port, "InvalidPTE caused by read from address 0x80001000": the card was still
reading host memory whose mapping the killed process's death had just removed. AER errors and a reset of the device
(0x10de:0x2803) followed, the next open at 12:41:04 got a completion timeout, and AER errors went on until about
12:44 (`out/tinygpu-phase6-20261226/kernel-pcie-1241-1248.txt`). A fresh TinyGPU server, already running at 12:44,
did not help: an open at 12:45:20 still failed. It is the card and its DMA state, not the server.

*How long (measured):* it recovered by itself each time, with no replug: 4.3 to 6.3 minutes after the farm
cancel (failed at 12:45:20, opened at 12:47:17), and up to 656 s and about 40 min (sparse probes) after the
watchdog's tests (`out/tinygpu-watchdog-20261226/recovery.log`). The farm's offline time (15 min) covers the
measured cases.

*What to do, least invasive first:*
1. Wait, and probe with one small run every few minutes: `emfdtd BOARD.json --gpu --device 7467 --set
   max_steps=3000` (or the helper's `--check`, which only says the card is visible, not that it opens). Do not
   reinstall anything: tinygrad's `ensure_app()` stops the TinyGPU server and reinstalls the app.
2. Only after 20 minutes: restart the TinyGPU server, by a pid you have checked is
   `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU server ...` (`lsof $TMPDIR/tinygpu.sock`); the next open
   starts a new one. Untested as a cure (the fresh server at 12:44 did not cure it).
3. Then unplug and replug the eGPU (untested).

## When the helper hangs (built 2026-12-26)

tinygrad has no timeout on the TinyGPU server's socket, and a dead card spins about 30 s before an error, so a
helper can get stuck inside a tinygrad call, where it reads no pipe. Two guards (docs/PLAN.md, "Helper watchdog"):

- **If `emfdtd` dies** (killed, crashed, or its farm job's process tree killed), a healthy helper exits by
  itself, and only a hung one is killed. `emfdtd` holds the only write end of a *lifeline* pipe; the helper
  forks a small *watcher* process before it imports anything. When the lifeline closes, the watcher waits up
  to 30 s (`HelperConfig::orphanGraceSeconds`) for the helper to exit by itself: an idle helper sees end of
  file on its request pipe, a busy one finishes the kernel in flight and then finds its reply pipe closed;
  either way tinygrad's exit gives the card back. Only a helper still running after the grace (a hung one) is
  killed (SIGKILL). The watcher says on stderr which happened, and it exits when the helper does.
  `pgrep -P <helper>` therefore shows one child: the watcher; its pid is in the helper's HELLO. `emfdtd`'s
  TinyGPU lock frees when the helper is gone.
  **Why the grace (measured 2026-12-26):** a helper killed while it has the card open leaves the card
  unopenable ("No interface for NV:0 is available"), presumably until the TinyGPU driver extension has reset
  it (derived); it opened again within about 40 and about 11 minutes the two times (upper bounds: the probes
  were sparse), and a run started meanwhile fails at once, with the lock reading free. The first watcher killed
  at once, and that wedged the card after a farm cancel. A really hung helper still costs the card this way,
  and so does a helper stopped by the deadline below.
- **If `emfdtd` lives**, every request carries a deadline: 300 s for opening the card and the long requests
  (setup of the run, readbacks, checkpoints), and for a step chunk 20 times its slowest measured time per step,
  at least 60 s (`HelperConfig` in `src/fdtd_tg/helper_process.hpp`). A helper past it prints where every thread
  was (Python's faulthandler) and exits; the run fails with, for example, "the TinyGPU helper stopped itself: STEP
  passed its 60 s deadline". Before, the run waited out the 600 s request timeout.

A test hook makes a helper hang or die on purpose: `EMFDTD_TINYGPU_TEST_HOOK=hang:STEP:3` (the third STEP hangs
after its kernels are queued, holding Python's GIL as a call stuck inside tinygrad might) or `crash:STEP:3`
(the helper kills itself). The helper refuses the hook unless `EMFDTD_TINYGPU_TESTING=1` is also set, so a
stray variable cannot hang a real run.

## The quiesce: stopping a card whose boot did not complete (built 2026-12-27; tested with fakes and once on a card)

After a failed GSP boot tinygrad 0.14.0 leaves the card running: it raises inside its own device setup, so its
exit handler has nothing to tear down, bus mastering stays on and the card's GSP and SEC2 processors keep running,
while the TinyGPU server frees every host buffer the card was given as soon as the helper's connection closes. A
processor that keeps running can then DMA into memory that now belongs to someone else. A public report (tinygrad
discussion 18213) saw a GSP left resident keep writing into unmapped host memory and panic macOS; the Intel Mac
crash above may be the same thing (not shown).

**What the helper does now** (`src/fdtd_tg/py/tinygpu_helper/quiesce.py`): when the boot does not complete
(tinygrad's `Device["NV"]` raises), before the helper exits and while it still holds the card's memory:
1. clears Bus Master Enable in the card's PCI command register (the other bits kept), so the card cannot start a
   DMA to host memory;
2. on GA10x and AD10x (RTX 30 and 40), holds the GSP and SEC2 processors in reset (1 written to their reset
   registers, the first half of tinygrad's own reset; the next open releases them). Not on GB20x (RTX 50), whose
   boot through its FSP never touches those registers, so nothing would release them; the log says so;
3. then exits as before. Each step that fails is logged and the next still runs; the error emfdtd gets is the
   boot's own, unchanged. The log lines start `tinygpu_helper: quiesce:`.

**A card that has left the bus is left alone (added 2026-12-27, tested with fakes only):** if the PCI command
register reads all ones (0xffff), before or after its write, or the vendor ID does (it is read before each reset
write of step 2 and before its read-back), the card is gone: the helper logs it and makes no further config write and no register read or
write. This covers the quiesce only; during the boot, a run and the unload only `guard_card_access` stops requests to a
card that has gone ("Boot overrides"). With the guard on, a request the guard refuses counts as the card having left. A register read of 0xbadf.... is different: the card answered and refused the read.

**When it does not run (decided 2026-12-27):** every failure after a good open is left as it was, to tinygrad's own
teardown at exit and its clean GSP unload: the card refused after opening (another card answered, the wrong
architecture), a program that will not load, a device error during a run. Holding a healthy card's processors in
reset instead of unloading its GSP might leave it unopenable for a while (as a killed helper did); that stays so
until a card has been shown to reopen after a quiesce.

**Signals during the open:** SIGTERM and SIGINT are held while the card opens, so no handler runs in the middle of
one of tinygrad's requests to the TinyGPU server (a half-sent request or an unread reply would make the quiesce read
or write the wrong thing). The first one prints "waiting for the card open to finish so the card can be stopped
safely; press Ctrl-C again to abort now (the card is then left as it is)" and acts the moment the open returns or
fails, after the quiesce. A second SIGTERM or SIGINT before then ends the helper at once (the signal's default
action: no quiesce, no tinygrad teardown), so a stuck open never needs `kill -9`. The same holds for `--setup`,
which prints its "setup failed" line before a held signal ends it. What bounds
that wait: a good open took 5.6 s on the RTX 4060 Ti (recovery probes, 2026-12-26); a boot that fails stops at the
first of tinygrad's own timeouts, 10 s each (`wait_cond`, an RPC reply), so a failed open is that step's time plus
10 s. The helper runs in a process group of its own, so the farm's signals to a job (SIGTERM, then SIGKILL after its
grace) reach emfdtd, not the helper. emfdtd sends SIGTERM only from its teardown of a helper
(`HelperProcess::abandon`, after up to 30 s waiting for a reply to QUIT and 30 s for the helper to exit), and SIGKILL
10 s later; the watcher sends only SIGKILL, 30 s after emfdtd dies. So a held SIGTERM normally acts within seconds;
an open stuck in a server request (tinygrad has no timeout on that socket) is still ended by emfdtd's SIGKILL or the
watcher's, and in any case by the 300 s start deadline of `--serve`, none of which can quiesce. `--setup` has no
start deadline (it is run by hand, and the first open may download TinyGPU.app and the GSP firmware): a setup stuck
in its open is ended by a second Ctrl-C (an end the quiesce does not cover).

**What it does not cover:** a helper killed by SIGKILL or stopped by its deadline runs no Python, so it cannot
quiesce. On Apple silicon with the signed TinyGPU driver nothing covers those ends. A driver-extension patch that
clears Bus Master Enable when the helper's connection ends exists only for self-built drivers (out/tinygpu-quiesce-20261227/,
private; not built or tested). On GB20x a boot that failed before the GSP's protected memory (WPR2) was set up gets
no reset at the next open before bus mastering comes back (tinygrad resets the card only when WPR2 is up), so
whatever the card was still doing can reach memory again until its boot restarts (read in tinygrad, not shown on
hardware; quiesce.py says more).

**Tested with fakes, and once on a card (2026-12-27):** 21 scenarios in `src/fdtd_tg/py/tests/features/quiesce.feature` (the card that has left the bus and the warm refusal: fakes only)
run the helper's own open on a stand-in for tinygrad and a fake card that records every access in order; a check
against the installed tinygrad 0.14.0 with a fake card confirmed the register offsets and the order of the writes.

## Tests

- `ctest -L tg_ref` (in `check.sh` and CI on macOS): the engine's scenarios on the reference device, the kernels'
  C++ build through the helper; no GPU. `cd src/fdtd_tg/py && python3 -m pytest` (CI): the helper's own. Among them
  `identity_listings.feature` (the card's uuid from scrubbed real listings of the Intel Mac and the M1, made by
  `tests/fixtures/scrub_listing.py`) and `intel_setup.feature` (`scripts/tinygpu/intel-setup.sh` against stand-ins).
- `ctest -L tg_card` on a Mac set up for the card: the same scenarios on the card, with the configuration `emfdtd`
  finds (the setup's `tinygpu.json`, or `EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE`); reported as skipped
  when there is none. The `[card]` scenarios (card-selection logic, no card needed) run under `tg_ref` only: one of
  them once made an unconfigured `tg_card` report a pass with everything else skipped (2026-12-27). It includes
  `tg_card_watchdog`, whose scenarios kill and hang helpers on the card. With `EMFDTD_TINYGPU_TESTS=1` the helper's
  pytest adds its two card scenarios.
- The watchdog's scenarios (`tests/tinygpu/tinygpu_watchdog_test.cpp`, tag `[watchdog]`) run in entries of their
  own, `tg_ref_watchdog` (label `tg_ref`) and `tg_card_watchdog` (label `tg_card`), so a killed helper never runs
  between the bit-identical scenarios. "emfdtd" there is `tinygpu_watchdog_driver`, a small program that drives
  the engine as `emfdtd` does and can be killed. The helper-only part is `src/fdtd_tg/py/tests/features/watchdog.feature`.
- `ctest -L tg_cross` (in `check.sh --gpu`, under the GPU lock): the TinyGPU engine against the Vulkan engine on
  this Mac's GPU, on the reference device or, with `EMFDTD_TINYGPU_BACKEND=tinygpu` in an attended session, the card.
  `check.sh` always forces the reference device (it removes every `EMFDTD_TINYGPU_*` and `EMFDTD_CARD_GUARD_*`
  variable and `EMFDTD_DEVICE` first: `scripts/check_env.sh`, docs/lessons.md 65), so it never opens a card. Fields and phasors
  within 1e-5 of the peak over the run, S11 within 1e-6 relative.
- **The quiesce on the card, on purpose (the test hook `fail:BOOT`; PASS once on the M1 with the RTX 4060 Ti, 2026-12-27, at 5cd64c85f71d: the quiesce lines below appeared with `0x0007 -> 0x0003` and both reset registers reading back `0x1`, and the normal run right after opened with no power cycle, 3008 steps, exit 0).** With
  `EMFDTD_TINYGPU_TESTING=1` and `EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT` (emfdtd passes both to the helper; the hook
  is refused without the first, and refused on the reference device) the helper makes tinygrad's GSP boot fail on
  purpose after the booter has run, at the GSP's status-queue wait, in that process only
  (`quiesce.force_boot_failure`), so the quiesce of a boot that did not complete runs on the real card. On this Mac
  (RTX 4060 Ti, Ada: both quiesce steps apply), from the root of a checkout of the branch built with
  `cmake --build --preset release`, the card attached and idle (no other run holds emfdtd's TinyGPU lock; no GPU
  lock wrapper: eGPU-only work takes emfdtd's own):
  ```
  mkdir -p out/quiesce-m1-20261227
  build/release/apps/emfdtd/emfdtd --list-devices --backend tinygpu
  EMFDTD_TINYGPU_TESTING=1 EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT build/release/apps/emfdtd/emfdtd \
    tests/data/bit_identical/patch_2g45.json --gpu --device 7467 --project-dir out/quiesce-m1-20261227 \
    --set max_steps=3000 > out/quiesce-m1-20261227/forced.log 2>&1; echo "exit $?"
  build/release/apps/emfdtd/emfdtd tests/data/bit_identical/patch_2g45.json --gpu --device 7467 \
    --project-dir out/quiesce-m1-20261227 --set max_steps=3000 > out/quiesce-m1-20261227/normal.log 2>&1; echo "exit $?"
  ```
  **PASS:** `forced.log` (the helper's stderr is emfdtd's) has, in this order, `tinygpu_helper: test hook armed`,
  `tinygpu_helper: test hook: the GSP boot fails here on purpose, after the booter ran`, `tinygpu_helper: quiesce:
  the card's boot did not complete`, `tinygpu_helper: quiesce: bus master off (PCI_COMMAND 0x.... -> 0x....,
  reads back 0x....)` with bit 2 (0x4) clear in the value read back, and `tinygpu_helper: quiesce: GSP and SEC2 held
  in reset (0x1103c0 reads back 0x1, 0x8403c0 reads back 0x1)`; the first run fails (a non-zero exit) with the boot's error, which ends
  "FORCED by the test hook EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT (not a card fault)". Then `normal.log`, run at once with
  no power cycle and no replug, is an ordinary run: the card opens and the run ends with its S11 (`exit 0`). **FAIL:** a
  quiesce line missing or saying a step could not be done, bit 2 still set in the read-back, or the normal run not
  opening the card ("No interface for NV:0" or a GSP boot error). After a failed normal run do not loop: probe as in
  "Recovering a card that will not open" and note how long the card took to open again; that would mean a quiesce
  leaves the card unopenable for a while, and the next step would be a change, not more runs.
- Measured 2026-12-26 on the benchmark case (34.35 M cells, 418 272 steps): 3075 Mcells/s end to end on the
  RTX 4060 Ti, comparable to Vulkan on the same card under Windows (2887; one run each), same steps and best match as the RTX's Vulkan run,
  S11 within 4.3e-7 everywhere but 1.6e-6 relative at the dip (|S11| 0.083), over the 1e-6 relative gate. The user chose (2026-12-26, after this result) to judge the benchmark against an absolute S11 gate of 1e-6 near the dip, where relative error grows as |S11| falls; it meets that (4.3e-7). The relative gate was written first and missed; the cause stays open. docs/trust.md.

## Things that bite

- **Do not run Python from a folder that contains a folder named `tinygrad`**: Python imports that folder instead of
  the installed package and `from tinygrad import Tensor` fails.
- **tinygrad reinstalls TinyGPU.app if its own download cache lacks the zip** (`~/Library/Caches/tinygrad/downloads/`),
  and on the way it stops a running TinyGPU server. Keep the zip there.
- **One process at a time owns the card.** A second process fails at once instead of waiting (`emfdtd` waits on
  its own lock first, but a hand-run tinygrad script does not take it).
- **tinygrad 0.14.0 starts a Docker container whenever a program is loaded on macOS**, even one compiled
  beforehand: loading reads the device's renderer, and building the CUDA renderer starts NVRTC's compile server
  in Docker. The helper gives the device a renderer without a compiler, so a run needs no Docker (only setup does);
  a scenario checks that the helper has no child process.
- **Never kill a process that has the card open while it exits.** tinygrad gives the card back in its exit
  handlers; a helper stopped by SIGTERM in the middle (an early `emfdtd` build did that after every run) left the
  card failing to boot ("Booter failed to execute, mailbox is ffffffff") until the TinyGPU driver extension
  restarted and reset it (on its own, within a few minutes, the one time it happened). A helper SIGKILLed or
  stopped by its deadline in the middle of a kernel does the same (2026-12-26: "No interface for NV:0 is
  available"; open again within about 40 and 11 minutes the two times, upper bounds; "When the helper hangs" above). `emfdtd` now waits for the helper to exit, and the helper turns a
  SIGTERM into an ordinary exit.
- **In hand-written CUDA kernels, `blockDim` and `gridDim` read 0** under tinygrad's runtime: the block size is
  written into the kernels.
- **The first run downloads NVIDIA's GSP firmware** (once); an offline first run fails.
- **There is no `nvidia-smi` on macOS**, so no power limit. Mind the 16-pin power connector of high-power cards on
  long unattended runs (docs/PLAN.md, section I of the hardware notes).

## Removing it

Turn TinyGPU off in System Settings > General > Login Items & Extensions > Driver Extensions, delete
`/Applications/TinyGPU.app` (macOS removes its driver with it), and delete the venv.
On an Intel Mac (experimental) follow "Intel Mac (experimental)", Undoing everything (untested): the driver is
uninstalled and the app deleted while SIP is still off, then SIP goes back on.
