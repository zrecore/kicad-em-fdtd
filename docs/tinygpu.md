# Running the solver on an eGPU attached to a Mac (TinyGPU)

On an Apple silicon Mac, macOS has no driver that lets Vulkan or Metal use an external NVIDIA or AMD card. The one
way in is **TinyGPU**, tinygrad's Apple-approved DriverKit extension: it hands the card to tinygrad's Python runtime
and nothing else. This project's optional **TinyGPU back end** runs the same FDTD step as the Vulkan solver as CUDA
kernels launched through tinygrad, from a helper process the solver starts. The plan, the measurements behind it and
the decisions are in `docs/PLAN.md`, section "TinyGPU back end".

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

## What you need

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
app_zip (in tinygrad's cache), kernels (compiled for the recorded card from this emfdtd's kernel source) and card
(the IOKit scan sees it). Exit 0 only when all pass; each failure has a fix. The farm agent's doctor runs it.

## Running (built: command line, macOS)

- `emfdtd --list-devices` adds one row per card the helper finds, without opening it (an IOKit scan), for example
  `-  NVIDIA AD106 (TinyGPU)  uuid 746710de28030000  discrete  16.0 GiB  backend tinygpu  driver tinygrad TinyGPU`.
  The uuid is `7467` (ASCII "tg"), the PCI vendor and device ids, and `0000`; `--list-devices --json` gives the same
  row with `"backend": "tinygpu"` (docs/cli-json.md).
- `emfdtd BOARD.json --gpu --device 7467` runs on the card. Checked on the patch test board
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
- **A card that will not open** (the next section): the run fails with "No interface for NV:0 is available"; the
  worker takes the eGPU offline for 15 minutes and puts the job back in the queue.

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

## Tests

- `ctest -L tg_ref` (in `check.sh` and CI on macOS): the engine's scenarios on the reference device, the kernels'
  C++ build through the helper; no GPU. `cd src/fdtd_tg/py && python3 -m pytest` (CI): the helper's own.
- `ctest -L tg_card` with `EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE` set: the same scenarios on the card
  (skipped without them). With `EMFDTD_TINYGPU_TESTS=1` the helper's pytest adds its two card scenarios.
- The watchdog's scenarios (`tests/tinygpu/tinygpu_watchdog_test.cpp`, tag `[watchdog]`) run in entries of their
  own, `tg_ref_watchdog` (label `tg_ref`) and `tg_card_watchdog` (label `tg_card`), so a killed helper never runs
  between the bit-identical scenarios. "emfdtd" there is `tinygpu_watchdog_driver`, a small program that drives
  the engine as `emfdtd` does and can be killed. The helper-only part is `src/fdtd_tg/py/tests/features/watchdog.feature`.
- `ctest -L tg_cross` (in `check.sh --gpu`, under the GPU lock): the TinyGPU engine against the Vulkan engine on
  this Mac's GPU, on the reference device or, with `EMFDTD_TINYGPU_BACKEND=tinygpu`, the card. Fields and phasors
  within 1e-5 of the peak over the run, S11 within 1e-6 relative.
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
