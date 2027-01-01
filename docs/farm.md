# GPU farm: run jobs on other machines' GPUs

The farm lets one person (or a small group on a trusted LAN) send simulation jobs to GPUs on other
machines: another Mac, a Windows PC with an eGPU, a Linux box with an NVIDIA card. It is **off by default**:
nothing runs, listens or connects until you turn a role on. Design, threat model and measurements:
`docs/PLAN.md`, "GPU farm".

## Roles

| Role | What it does | Opens a port? |
|---|---|---|
| **coordinator** | keeps the queue, the private certificate authority and the audit log; hands jobs to workers | yes, one LAN address you choose |
| **worker** | runs the solver on the GPUs you choose, for jobs the coordinator sends | no: it connects out |
| **client** | a person submitting jobs and fetching results | no: it connects out |

One machine can have several roles (the usual set-up: this machine is coordinator and client, the other
machines are workers).

## Requirements

- Python 3.9 or newer **built with OpenSSL 1.1.1 or newer (TLS 1.3)**. The farm refuses to run without it;
  there is no fallback to older TLS and no exception. KiCad's own bundled Python (3.9, OpenSSL 1.1.1n) qualifies
  and is the interpreter the plugin runs on; the macOS system (Xcode) Python 3.9 does not (LibreSSL). Check with
  `python3 -c "import ssl; print(ssl.HAS_TLSv1_3)"`: it must print `True`.
- The coordinator needs the `openssl` command-line tool (macOS and Linux have it; it only issues
  certificates, workers do not need it).
- Workers need the `emfdtd` solver built for their platform (macOS arm64, macOS x86_64 on an Intel Mac and Windows x64
  work today) and a Vulkan 1.2 GPU, or an NVIDIA eGPU on a Mac through the TinyGPU back end (docs/tinygpu.md; "An eGPU
  on a Mac" below). On macOS, a background (launchd) agent needs the Local Network permission for its Python ("macOS:
  the Local Network permission" below).
- No other packages: the farm uses only the Python standard library.

Run the tool as `python3 plugin/tools/emfdtd_farm.py ...` (in a packaged build:
`share/emfdtd/plugin/tools/emfdtd_farm.py`). Below it is written `emfdtd-farm`.

## Quick start

1. **Coordinator machine** (pick the LAN address other machines will reach it on, for example `192.168.1.20`):

   ```
   emfdtd-farm enable coordinator          # asks you to type a confirmation
   emfdtd-farm init --host 192.168.1.20    # creates the certificate authority; prints the coordinator fingerprint
   ```

2. **Add a worker.** On the coordinator, open an invitation (it lists a one-time code and the fingerprint, and
   listens for the new device only until the invitation is used or expires after 10 minutes):

   ```
   emfdtd-farm invite win-egpu --role worker --listen 192.168.1.20 --port 7421
   ```

   On the worker machine, type the code and fingerprint you read off the coordinator's screen:

   ```
   emfdtd-farm enable worker
   emfdtd-farm enroll 192.168.1.20:7421 --fingerprint AAAA-BBBB-... --code XXXX-XXXX-XXXX --coordinator 192.168.1.20:7420
   ```

3. **Add yourself (and anyone else who submits jobs)** the same way, with `--role client` and
   `emfdtd-farm enable client`. Each person gets their own identity; jobs and results are private to the
   person who submitted them.

4. **Run the coordinator** (`7420` is the default port; the address must be one of your machine's own):

   ```
   emfdtd-farm serve --listen 192.168.1.20 --port 7420
   ```

5. **Start the worker.** A worker must be told how it takes its GPU turn; it refuses to start otherwise. Every
   call that creates a Vulkan device (listing devices, the solve) happens inside that turn, and the
   heartbeat makes no GPU call. Choose exactly one:

   - `--lock-command CMD...`: a command put in front of every GPU call that waits for your turn and then runs
     the rest (for example a script like the project's `with_gpu_lock.sh`). Use this when the GPU is shared with
     other tools on the same machine.
   - `--turn-from-coordinator`: the coordinator takes the turn for each job (see *GPU turns held by the
     coordinator* below) and says so in the offer; the worker refuses an offer that does not carry it. Use this
     when the lock lives on another machine.
   - `--no-lock`: nobody else uses this GPU.

   **In every mode the worker makes no Vulkan call to connect.** It offers the devices you recorded once with
   `devices --save` (under a free lock, a turn you hold, or with `--no-lock`), so a GPU that someone else is
   using for the next hour (a long run holding the shared lock) never stops the worker from joining the farm; the
   live check that the GPU is still there happens before each job, inside the turn. A GPU that check does not
   find is reported not ok in a heartbeat sent before the job is refused (since 2026-12-29; before, the
   coordinator could offer the GPU another job, or the same one, before the next periodic heartbeat, and two
   refusals in a row failed a job after both its attempts). Without a recorded list the worker refuses to start
   and says which command to run.

   ```
   emfdtd-farm devices --solver C:\emfdtd\emfdtd.exe --save --device "RTX 4060 Ti" --lock-command /path/to/with_gpu_lock.sh
   emfdtd-farm worker --solver C:\emfdtd\emfdtd.exe --device "RTX 4060 Ti" --lock-command /path/to/with_gpu_lock.sh
   ```

   Without `--save`, `devices` only lists the GPUs (one Vulkan call, so it also takes the turn through
   `--lock-command` or needs `--no-lock`).

   A worker also has its own **ceilings** (`--max-minutes`, `--max-steps`, `--max-input-mb`, `--max-tier`,
   defaults 120 minutes, 1,000,000 steps, 64 MB, `advanced`): the coordinator's limits can only lower them,
   never raise them.

   `--device` takes a UUID prefix or part of the GPU's name and can be repeated. Only devices with
   Vulkan 1.2 or newer are offered, and an Apple GPU that is listed once per Vulkan driver is offered once
   (the newest driver).

6. **Submit.**

   ```
   emfdtd-farm submit board.json --profile bluetooth --set mesh_preset=medium --wait results/
   emfdtd-farm submit board.json --profile wifi --sweep mesh_preset=coarse,medium,fine --wait results/
   emfdtd-farm queue          # your jobs (state, progress estimate, phase) and the farm's devices
   emfdtd-farm results JOB --dest results/   # fetch a finished job later
   emfdtd-farm cancel JOB
   ```

   A sweep becomes one job per value; all points of one sweep run on the same kind of device so the
   results are comparable.

Turn a role off with `emfdtd-farm disable ROLE`; `emfdtd-farm status` shows what is on.
`emfdtd-farm members` lists enrolled devices on the coordinator and `emfdtd-farm revoke worker NAME` removes one
for good (its certificate stops working at once, even for an open connection).

## Daily use

Everything below runs on the machine you submit from, with the farm tool (`emfdtd-farm`, or `python3 plugin/tools/emfdtd_farm.py` in a
checkout, with the plugin's Python that has TLS 1.3). Job ids are the long hex strings at the start of each line of `queue`.

**1. Submit a job.** A job is a board snapshot plus the same settings you would give `emfdtd`:

```
emfdtd-farm submit BOARD.json --profile bluetooth \
    --set mesh_preset=medium --set boundary_distance_wavelengths=0.5 --set copper_model=slab \
    --refine 40 32 90 133 0.5 --label my-run
```

It prints the job id. `--refine X0 Y0 X1 Y1 CELL` (mm) can be repeated; `--part`, `--body`, `--nets` and `--sweep KEY=a,b,c` (one job per
value) work as in `emfdtd`. Before sending, the tool asks the local solver for a dry run, so the farm knows the size and the time
the job will need (a big model can take a minute or more here). Add `--device WORKER[:GPU]` to pin the job to one worker (for
example `--device mac-m1`), and `--wait DEST` to wait for the result and save it there.

**2. Watch it.** To be woken when a job ends or pauses at a worker's time ceiling, run `python3 scripts/farm_wait.py JOB` in the background on the coordinator's machine right after `submit` or `resume` (it exits itself: 0 done, 3 paused, 1 failed; it first reads what the log already says, so a job that ended before the wait started ends it at once, unless a later resume or retry made the job live again; never a `tail -F | grep | grep -m1` chain, which does not exit: `docs/lessons.md` 56). A failed job's reason is the solver's last three output lines, newest first (its refusal is its last line, `emfdtd: ...`). `emfdtd-farm queue` lists the farm's devices and your jobs (`queue --json` is the same for scripts):

```
devices:
  win-egpu   NVIDIA GeForce RTX 4060 Ti   idle    1928 Mcells/s
  mac-m1     Apple M1 Pro                 busy     974 Mcells/s
your jobs:
  9cf37054e5064a39...  running  45%  my-run  progress: 70560 steps, about 45%, 1881 s
```

| State | What it means | What to do |
|---|---|---|
| `queued`, with a reason | waiting: `waiting for mac-m1 (busy)`, or `needs about 49 min; the online workers allow 45 (win)` | wait; for a time problem pin the job to a worker with a longer ceiling, or accept a pause (below) |
| `running` | on a worker; the percent is a fraction of the run's time, estimated from how fast the signal falls: the step count keeps rising | wait |
| `paused` | stopped at the worker's time ceiling with a checkpoint | `resume JOB --max-minutes N` (section 4) |
| `done` | finished | fetch the results |
| `failed`, `cancelled` | the reason is shown on the line | read it; resubmit if it was a time limit or a lost worker |

**3. Fetch results.** `emfdtd-farm results JOB --dest DIR` copies `s11.s1p`, `summary.txt`, `settings.json` and `run.log` into `DIR`.

**3a. Field data, only when you ask.** A job returns no field data unless it was submitted with `--keep-fields` (job field `keep_fields: true`; the default, and every earlier job, is without). The worker then runs the solver with `--keep-fields` and returns `run.json`, `board.json` and the field files too (on the wire `fields.slice_e.f16` and so on, since a blob name is a plain file name); `results JOB --dest DIR` puts them into `DIR/fields/`, and `emfdtd BOARD.json --open-run DIR` (or Open run, in the window, after copying the folder under a project's `em-fdtd/results/run-*`) shows the 3D view, the slice, the current and the far field without solving. It costs result bytes (see the measurements in `docs/PLAN.md`, Next steps 16b) and the solver's accumulation time. Limits are never raised silently: `submit` sends the solver's own estimate of the field data (`estimate.field_bytes`, from the dry run) and the coordinator refuses the job at once when it is over the submitter's `max_result_bytes` (`the field data of this job would be about 286 MB, over the result limit of 256 MB: submit without --keep-fields, or ask for a higher limit for your device (policy)`); with `--no-estimate` the size is not known at submission. If the real result (the S11 and the field files together) is over the worker's or coordinator's limit anyway, the worker still delivers the S11, the summary and the settings, drops the field files, and writes `note: fields requested but not kept: N MB over the result limit of M MB` into `summary.txt` (with N the whole result with fields). A job submitted with `--keep-fields` runs without checkpoints (field accumulators are not part of one, `docs/checkpoint.md`): it cannot pause or resume, so one that outruns the worker's time ceiling fails. The solver on the worker must know `--keep-fields`; an older worker refuses the job as an unknown field. The far field goes with it as in the solver: `submit --far-field MODE[:GHZ,...] --keep-fields` sets `far_field_mode` (and `far_field_ghz`), and `submit` refuses `--far-field` without `--keep-fields` (a far field is field data) or beside a `--set far_field_mode`/`far_field_ghz` (2026-12-22: a script written with the solver's spelling failed at submit before).
`emfdtd-farm cancel JOB` stops a job (a running one is killed, a paused one drops its checkpoint).

**3b. A job too big for a GPU's memory.** The submitting machine's dry run also reports the device memory the job needs (the solver's own estimate: six field arrays, the material word and the CPML slabs per node). The scheduler keeps the job off any GPU whose memory it would exceed: 1.5 times the estimate against 80 percent of the GPU's memory (the solver's own budget rule, plus a margin because the estimate leaves out the animation accumulators and the logs). A job that fits no online GPU waits with the reason (`needs about 5.0 GiB of GPU memory (the farm adds 50%); the largest online GPU has 3.8 GiB, of which a job may use 80%`); a pinned job gets the same reason for its GPU. A GPU that did not report its memory, and a job without the estimate (`--no-estimate`), are not refused. The worker's own solver still refuses a run that does not fit.

**3c. A job too big for a worker's RAM (2026-12-13).** The dry run also says how much host memory the job needs at its peak, per backend (`estimate.host_bytes`: CPU, a GPU sharing the computer's memory, a separate GPU). Each worker says how much RAM is available in its hello and every heartbeat (`hostmem.py`: on Windows the smaller of the available RAM and the available commit). A job that can pause at a checkpoint on a worker that writes them also counts what resuming one adds (`checkpoint_cpu` or `checkpoint_gpu`: the state, held once until the engine has it). A job fits when its need plus 0.5 GiB for the process is at most 90 percent of that, less what the worker's running jobs will take until a report comes after their first step line (the peak is the setup, before stepping; it took 2 to 4 minutes on the PC). A job that fits no worker waits with the reason (`needs about 30.5 GiB of host memory; box has about 20.0 GiB available, of which a job may use 90%`). A worker that did not report its RAM, and a job without the figure, are not refused. Why: the PC once ran out of RAM on a job its GPU had room for (`docs/trust.md`, the memory row).

**3c. A run that cannot end by itself (2026-12-06).** The solver ends a run once it is past the pulse and the port voltage has stayed under the decay level for three periods of the slowest signal (`src/sim/simulation.cpp`, `src/sim/ring_down.hpp`), so no run ends before max(pulse, that span), however fast it decays. `submit` computes that floor from its own dry run and does not send a job whose floor is over `max_steps` (1 000 000, the solver's default and the policy's limit): `error: not sent: this run cannot end by itself: its stop rule judges the last 60 ns (3 periods of 0.05 GHz, the slowest signal), so it needs at least 1500000 steps of 0.04 ps, over max_steps 1000000; it would be cut short with S11 incomplete (docs/lessons.md 36). Raise band_min_ghz ..., or set max_steps yourself to send a run that stops there`. It is not judged on the step estimate: that adds a guessed ring-down and ran 2.6 to 2.7 times high on the coupon runs (M60: estimate 927 254, floor 302 351, ended at 340 432), so an estimate at the cap does not mean a run cannot end. A job that sets `max_steps` itself goes as sent; a job with `--no-estimate` makes no dry run and is not checked. A job that sets `max_steps` above the coordinator's limit for its device is refused with the reason, whose limit it is and where it is raised (2026-12-22): `max_steps 2000000 is over this farm's limit of 1000000 for this device (the solver itself allows up to 1e8): the limit is set in the coordinator's policy.json, under the device's "limits" (default 1000000); ask the farm's owner to raise it there, or shorten the run (a higher decay_threshold or a narrower band)`. A run the limit cuts short says in `summary.txt` how many more steps the decay it measured needs, and what `max_steps` to set (`src/sim/ring_down.hpp`, `stepsMoreToLevel`).

**4. A job that outruns a worker's ceiling.** Every worker has a time ceiling per run (the worker's own setting; the coordinator can only
lower it; the `queue` device listing shows it as `ceiling_minutes` in `--json`). The scheduler keeps a job off a worker whose ceiling it
would exceed, unless the job can pause there (2026-12-06): a job that writes checkpoints (not `--keep-fields`, not a dry run or a task)
on a worker that offers them is placed with its estimate as usual, runs to the ceiling, writes a checkpoint and is `paused`; its
reason says so when it starts (`needs about 300 min, over the ceiling of 45 min on win-egpu: it pauses at a checkpoint there; continue
it with emfdtd-farm resume JOB`). A job that cannot pause still waits, and its reason says why (`..., and it cannot pause at a
checkpoint (it keeps its fields, which a checkpoint does not hold)`). So send long jobs **with** their estimate: placement then weighs
them (`--no-estimate` hides the size, see "Soonest finish"). Continue a paused job with:

```
emfdtd-farm resume JOB --max-minutes 45
```

It goes back to the same worker, which loads the checkpoint and carries on. **Each continuation rebuilds the model first** (the checkpoint
holds the fields, not the prepared model), so the preparation time is paid again in every segment; a job whose preparation alone is close to the
ceiling makes no progress. A resumed result matches an uninterrupted one on the same machine. `restart JOB` starts again from step 0.
Details: "Pausing and resuming" below.

**5. Check and control the agent** on a worker machine (`emfdtd-farm agent ...`):

| Command | Use |
|---|---|
| `agent status` | running or not, connected or not, the current job and percent, the GPU, the last error (`--json` for scripts) |
| `agent logs` | the agent's log |
| `agent doctor` | checks the solver, disk space for a job (4.31 GiB: 2 kept free, the largest input, a job's results, a checkpoint), TLS and settings |
| `agent stop`, `start`, `restart` | `stop` is polite: it pauses a running job at a checkpoint (waits up to 90 s). Prefer it to killing the process |

**6. When something looks stuck.**
- A job is `queued` for a long time with `waiting for X (busy)`, but X shows `idle` in `agent status` or no solver is running there: the
  coordinator's view of X is stale. Run `emfdtd-farm agent restart` on X. A job that holds a checkpoint on X resumes from it. (Seen once,
  after a job's second pause in a row on the same worker; being investigated.)
- `queue` shows a worker `busy` and no job anywhere: same cure.
- `needs about N min; the online workers allow M, and it cannot pause at a checkpoint (...)`: the job is bigger than every ceiling and
  cannot pause (it keeps its fields, or no worker writes checkpoints). Pin it to a longer-ceiling worker, split it, or send it without
  `--keep-fields`; a job that can pause is never held back for its size.
- A step count that moves but a percent that does not: normal at the end of a run (see the table).
- `warning: the coordinator runs older code than its files on disk`: its farm package changed after it started (a pull, a
  commit, an edit), so it still runs the code it loaded then (`docs/lessons.md` 11). Restart it when nothing runs, or right after the
  running jobs' next checkpoint.
- Restart the coordinator when nothing runs if you can. A job that has a checkpoint waits for its worker and continues from the last checkpoint (at most one checkpoint interval is lost, 5 minutes by default), and since 2026-12-06 a restart is not counted as one of its attempts, however many there are (before, the second restart failed it and dropped its checkpoint: `docs/lessons.md` 41); one without a checkpoint (a worker that is too old to checkpoint, or a job that had not written one yet) starts again from step 0 and the restart counts as an attempt.

## Setting up a worker on another machine

A worker needs only the farm's Python package (standard library, no installs), a launcher that finds a Python with TLS 1.3,
the `emfdtd` program for that machine and a Vulkan 1.2 GPU. `scripts/package_farm_agent.sh` builds a self-contained bundle
(`out/dist/emfdtd-farm-agent-<version>-<date>.tar.gz` and `.zip`, with `SHA256SUMS`) and checks that it runs on its own;
`farm-setup.md` in it is a step-by-step guide for a person with no assistant: prerequisites, enroll, record devices, the three
GPU-turn modes, start and stop, update, uninstall, a table of the tool's messages, and the coordinator owner's side.

## The Farm tab

The emfdtd window has a **Farm** tab for what the command line does: turn roles on and off (turning one on asks
you to confirm and says what it allows), see the farm's devices, watch your jobs (state, a progress bar, the phase,
Cancel), create an invitation for a new device (the one-time code and this machine's fingerprint are shown) and list
or revoke members. It runs the same `emfdtd_farm.py` while the tab is showing and nothing otherwise, and it needs the
same Python with TLS 1.3 (set `EMFDTD_PYTHON` to choose one; `enable` records the Python it ran under). The progress
bar is the solver's estimate ("about N %": 60 % for the pulse, 40 % for the ring-down).

## The agent window

On a worker machine that has only the farm bundle (no emfdtd window), `emfdtd-farm gui` opens a small window to manage
the worker agent with the mouse and keyboard. It is plain Python `tkinter` (no installs, no listening port) and it does
nothing in the background unless it is open: while open it asks the agent for its status every 2 seconds, and for the
log only while the Log tab is showing. Everything it does goes through the command line (`emfdtd-farm agent ...`, `setup`,
`enroll`, `devices --save`), so the window and the terminal always agree.

- **Status panel (always visible):** Running or Stopped in words, how long, whether it is connected to the coordinator, the
  current job with its phase and a progress bar, the GPU in use, the last problem; Start, Stop and Restart. Stopping while a
  job runs asks first and says the job is cancelled and requeued.
- **Checks:** every check of `agent doctor` with OK or Problem in words, the detail and what to do; Check again.
- **Settings:** the solver (Browse...), the GPU (from the ones recorded on this machine), how the worker takes its GPU's turn
  (three choices with a sentence each), the limits and the watchdog; Save goes through `agent configure`, which validates.
  **Start when I log in** is off by default; switching it on asks first and names what it installs (a launchd agent, a systemd
  user unit or a Windows scheduled task).
  **A solver or work folder on an external drive (macOS):** after a restart, macOS may ask "Allow accessory to
  connect?" for the drive at login (System Settings, Privacy & Security, "Allow accessories to connect"). Until you
  allow it the drive is not mounted, so an agent that starts at login cannot start; once it is allowed, run
  `emfdtd-farm agent start` (and `agent doctor`). Seen 2026-12-31 on the M1 after a reboot.
  **A Vulkan GPU whose uuid changed** (measured 2027-01-01 on the M1: KosmicKrisp gave its Apple GPU three different
  uuids after three reboots; MoltenVK reports all zeros): since 2027-01-01 the worker records it again by itself
  (below, "A Vulkan GPU whose uuid changed"). When it cannot tell which device is the GPU, every job offered to it
  fails at once with "the GPU is not present any more: ... record it by hand", and `agent doctor` may fail "The GPUs
  to offer are recorded". Fix by hand: `emfdtd --list-devices --backend vulkan` (under the GPU lock) for the new
  uuid, `agent configure --device NEW --device OTHER ...` (the whole list), then
  `emfdtd-farm devices --solver PATH --lock-command CMD --save --device NEW --device OTHER --work WORKDIR` with the
  agent's own work folder (the default folder is not the agent's if `work` is set), then `agent restart`; a running
  job pauses at its checkpoint and continues by itself.
- **Set up this machine:** the same steps as `emfdtd-farm setup`, one at a time, each opening only after the one before
  succeeded: check Python, turn the worker role on, join the farm (invitation address, fingerprint, one-time code,
  coordinator address; the code is cleared from the screen after use and is never written to any file or history), record the
  GPUs (one GPU call: do it while you hold the GPU's turn if the GPU is shared), save the settings, run the checks, start.
- **Log:** the tail of the agent's log with Copy.

Needs a Python with `tkinter` (the python.org and Windows installers and the macOS system Python have it; Homebrew's
needs `python-tk`) and a display; on a machine without it the command says so and points to `agent status`. The window
follows the system font (larger system text makes it larger), wraps its text, scrolls its content, works from the keyboard
(Tab, Space or Return on a focused button, the underlined letters) and never uses color alone. Tests: the controller is
tested headless in `plugin/tests/test_farm_gui_controller.py`; the window itself is built and walked against a fake agent by
`tests/gui_smoke.py`, run by `EMFDTD_GUI_TESTS=1 pytest tests/test_farm_gui_view.py` (opt-in: it needs tkinter and a display,
and with the variable set any failure to build the window fails the test; `EMFDTD_GUI_PYTHON` picks the Python,
`EMFDTD_GUI_SHOTS=<folder>` saves a screenshot of each tab on macOS).

## An eGPU on a Mac (TinyGPU, built 2026-12-26)

A Mac with an NVIDIA eGPU reached through TinyGPU (docs/tinygpu.md) offers it as a farm device of its own beside its Apple
GPU, with its own measured speed, memory fit, checkpoints and turn. Nothing changes in the protocol or the scheduler: pin a
job to it like any device (`submit --device WORKER:7467`).

- **Discovery.** The worker reads `emfdtd --list-devices --json` (docs/cli-json.md), stdout alone, after any lines the lock
  command prints there. Each device carries its `backend` (`vulkan`, `tinygpu`, or `cpu` for the CPU slot) to the
  coordinator; `queue` prints it and the Farm tab shows it. `devices.json` keeps it (a file recorded before has none and
  reads as Vulkan).
- **Record the devices again after a card change.** The worker offers the devices recorded by `setup` or `devices --save`
  (its `devices.json`, no Vulkan call at connect); `agent configure --device` only chooses among them. A card swapped behind
  the same `7467` prefix stays offered as the old card (2026-12-31: the M1 advertised an RTX 4060 Ti recorded on 12-27 while
  an RTX 5070 Ti was attached). After any card change: `emfdtd-farm devices --solver PIN --save --device ... [--lock-command ...]`,
  then `agent restart`, and check `queue` names the card.
- **Seed its speed with a real job first.** A device's first finished run sets its speed even when it is short (later runs under 3 minutes are ignored), and the scheduler places jobs by that figure. On 2026-12-26 a 7-second test job seeded the eGPU at 281 Mcells/s, below the M1; a benchmark-size job then measured 3044 (the D60 slab case capped at 25 000 steps, about 5 minutes). So make a new device's first farm job one of at least a few minutes on a large grid, or remove a short first sample from the worker's `speed.json` (in its work folder) and restart the idle agent.
- **Its own turn: `device_locks`.** `emfdtd-farm agent configure --device-lock 7467=none` (or `setup`, which adds it for a
  recorded eGPU). For a device whose uuid starts with a listed prefix, that command replaces the worker's turn: its jobs and
  their device checks go through it and never through `--lock-command`, and on a worker that takes the coordinator's turn
  they need none. `none` means no outside command: **the eGPU's turn is emfdtd's own TinyGPU lock**
  (`$TMPDIR/emfdtd_tinygpu.lock`; emfdtd takes the folder from macOS's confstr, whatever TMPDIR the agent was started with,
  so a launchd agent and a shell share it), which every emfdtd that opens the card takes and waits on, the farm's and a
  person's alike. A lock command that took that same file would deadlock the solver it starts (a flock belongs to the open
  file: docs/lessons.md 57). The Apple GPU keeps the worker's lock command (on this Mac the shared `with_gpu_lock.sh`, which
  the pg-strom agent also uses), so an eGPU job never queues behind it and an Apple-GPU job never behind the eGPU. An eGPU
  job's device check is `--list-devices --backend tinygpu`, which makes no Vulkan call.
- **Finding the helper.** A job's solver gets a scrubbed environment: it finds the helper through `tinygpu.json` in
  `~/Library/Application Support/kicad-em-fdtd/` (written by `scripts/tinygpu/setup.sh`; the only way for an agent started
  at login) or through `EMFDTD_TINYGPU_PYTHON` and `EMFDTD_TINYGPU_CACHE`, which the worker passes on. The doctor's `tinygpu`
  check runs in that same environment.
- **Stopping an eGPU job.** Every way the worker stops a solve on an eGPU (cancel, the time limit, a lost coordinator,
  critical memory, the worker or agent stopping) sends SIGTERM to its process group, waits the checkpoint grace
  (`checkpoint_wait_s`, 60 s), then SIGKILLs. A cancel writes the checkpoint stop file first. emfdtd stops a TinyGPU run at
  the next chunk on SIGTERM (with a checkpoint folder: a checkpoint and exit 75; without: exit 143) and its helper gives the
  card back as it exits; the helper is in a process group of its own, so the signal never reaches it. If emfdtd dies anyway,
  the helper's watcher waits 30 s for it to exit by itself. Why: a helper killed mid-kernel left the card unopenable for
  minutes (docs/tinygpu.md, "Recovering a card that will not open").
- **A card that will not open.** The device check (an IOKit scan) cannot see it; the run fails at once with "No interface for
  NV:0 is available". The worker then reports the eGPU not ok, offers it again after 15 minutes, and puts the job back in the
  queue (its attempt counts). The 15 minutes are kept in `wedged.json` in the worker's work folder (since 2026-12-29), so a
  reconnect or an agent restart inside them does not offer the card: the hello sends it with `ok: false` and the
  heartbeats keep saying so until the time is up. A stood-down eGPU is also sent with `ok: false` in the hello (since
  2026-12-29; before, it was offered between the hello and the first heartbeat and refused, which cost the job an
  attempt). When the worker refuses an offer for a waiting or stood-down card (the stood-down one since
  2026-12-29 too), it says the card is not ok in a heartbeat before the failure, so the coordinator does not
  offer it the next job at once (an older coordinator that took the hello as ok then loses one attempt of one
  job, not two). A wait that ends further ahead than 15 minutes (a wall
  clock set back) is cut to 15 minutes (a coordinator older than this change takes every device of a hello as ok
  and offers a job at once; the worker then refuses it without opening the card, but that refusal costs the job an
  attempt, and a job that already lost one to the failed open has none left (two in all): it fails and its checkpoint is
  dropped. So restart the coordinator before the workers when updating). A damaged `wedged.json` is ignored with a line in the worker's log. **A second failed open in a row stands it down** until a person re-enables it: no timer, since
  every failed open leaves a TinyGPU driver process behind and a Blackwell card that cannot reopen was reported to need a
  power cycle of its enclosure (docs/tinygpu.md). `queue` prints `STOOD DOWN: <why>; ... agent configure --enable-device
  <uuid>` under its row, the Farm tab shows the same line, and `agent doctor` fails its `tinygpu` check with that fix. The
  record is `stood_down.json` in the worker's work folder (an agent restart keeps it); a run that gets past opening the card
  (finished or paused) clears its count. The field reaches `queue` and the Farm tab through the coordinator, so a coordinator
  older than this change shows the device only as not ok: restart it after updating. A solve whose process is still alive
  10 s after its SIGKILL (stuck in the kernel) stands the eGPU down the same way, the reason naming its pid (since
  2026-12-29; "A job offered again while its run is ending" under "Pausing and resuming").
- **A card guard stop (2026-12-30).** The solver's card guard (docs/tinygpu.md, "Card guard") stops a run whose card
  draws over its rating, overheats, has its clocks cut for heat too long or stops reporting: it writes a checkpoint,
  prints a marker line `emfdtd card-guard: rule=R<n> [watts_x10=N] [degc_x10=N] [temp_only=1]` on stderr and exits
  **77**. The worker decides from the exit status and the marker's integers only (docs/lessons.md 63):
  - **The eGPU is stood down** the moment the marker line appears, before the solver has exited (it may still be
    writing its checkpoint), and again with the final verdict once it has: recorded in `stood_down.json` first, so
    a worker or agent restarted right after keeps it out, then a heartbeat says it is not ok. `queue` prints
    `STOOD DOWN: card guard STOP R2 in job ...: emfdtd card-guard: ...; switch the enclosure OFF and check the
    power plug, then re-enable it: emfdtd-farm agent configure --enable-device <uuid>`, and `agent doctor` fails
    its `tinygpu` check with that line (a warning at `agent start`, which still starts: the worker keeps the eGPU
    out by itself, and its other devices stay in the farm; since 2026-12-30 for every stand-down). A stop does not
    remove power from the card: only the enclosure's switch does, and no software sees a melting plug
    (docs/hazards.md, H6a). Nothing re-enables it but a person. **The record fails closed** (since 2026-12-30): a
    write that fails (a full disk) keeps the stand-down in memory, says so in the log (`NOT RECORDED`) and in the
    status file, where the doctor reads it, and is written again at each heartbeat (an agent restarted meanwhile
    would forget it); a `stood_down.json` that cannot be read keeps every recorded eGPU out until a person checks
    the cards and repairs or removes it (the doctor says so, and `--enable-device` refuses); and the worker's
    changes and `--enable-device` read, merge and write it under a lock file (`stood_down.json.lock`, flock; no
    lock on Windows), so a re-enable never overwrites a STOP recorded at the same moment.
  - **The job is paused at its checkpoint**, `paused at step N on WORKER (card guard); emfdtd-farm resume JOB;
    stood down (enclosure OFF, check the power plug; emfdtd-farm agent configure --enable-device <uuid>); emfdtd
    card-guard: rule=R2 ...`. It is never resumed or offered again by itself, not
    even when the eGPU is re-enabled (a "ceiling" pause works the same way): its owner resumes it, once the card is
    checked, with `emfdtd-farm resume JOB` (the job waits for that worker's eGPU, so re-enable it first). It is not
    a failed attempt. `scripts/farm_wait.py` sees the pause (exit 3), `queue` shows the reason, and `results` says
    the job is paused, with the reason. A cancelled job stays cancelled (the eGPU is still stood down). **The
    report can be lost** (the machine switched off, the agent restarted, the session dropped between the marker and
    the report). The worker tells the coordinator when the marker appears, before the solver has exited (a progress
    line under the job's lease with the guard's reason), and the coordinator keeps that on the job: a worker lost
    afterwards, a coordinator restart or a failed run then leaves the job paused at its checkpoint at once (or
    failed without a retry when there is none), never queued again or held for the worker's return. As a backstop
    the worker also marks the job's checkpoint (`guard` in `checkpoint.json`, kept by later checkpoint lines and
    listed in its hello), and the coordinator turns a hold for it into the same pause. An owner's `resume` or
    `restart` clears both. An older coordinator ignores the progress line's field (only the hello's mark, which it
    also ignores, would help): update the coordinator first.
  - **A refusal before the card opened** (`before_open=1`: R0, no data for the card's model or a data file that
    fails validation; R4, a card record with no sensor switch) writes no checkpoint. The eGPU is stood down with
    the cause the solver named (`fix that, then re-enable it`; no power cycle is needed: the card was never
    opened). A fresh job then **fails without a retry**, with the cause as its reason (a paused job needs a
    checkpoint on its worker: `resume` asks for one, and a worker's hello without it fails the job; resubmit it
    once the cause is fixed); a resumed job keeps its earlier checkpoint and is paused there, as above.
  - **Anything that is not exactly that report is handled as a STOP** (the guard fails closed, so the farm does):
    exit 77 with no marker or a marker not in that form, or a STOP marker with any other exit status (even 0 with
    results: they are not delivered). The eGPU is stood down and the job paused, its reason starting `malformed
    card guard report, treated as a STOP`. With no checkpoint to pause at (the STOP's own could not be written and
    the run had written none), the job fails without a retry. A warning (`emfdtd card-guard-warning: ...`)
    changes nothing. **One exception (2026-12-31): the TinyGPU helper's close marker** `emfdtd card-guard: rule=R7
    close=N` (well formed, rule 7, a `close` integer), which the helper prints itself on a GB20x card whose GSP stays
    running when it could not confirm the shared data page stopped at the close (docs/tinygpu.md, "The page on a
    resident GSP"). Such a close fails the card's close (the helper exits 71, so emfdtd prints no card-closed
    line, though it still exits 0 for a finished run), and the worker judges the run a lost card ("An eGPU lost
    while open") whatever its exit status and card lines, even with no card-open line (fail closed; the
    2026-12-31 review, D2), with R7's advice taking the place of the lost card's: the stand-down record reads
    `card guard STOP R7 at the close (job ..., exit 0 without the card-closed line): emfdtd card-guard: rule=R7
    close=N; ...; its GSP stays running and its shared data page may still be written: switch the enclosure OFF,
    then re-enable it`, and the job's reason starts `card guard STOP R7 at the close`. The job pauses at its
    checkpoint, or goes to another device if it has none, and its results are not delivered. Of several markers
    the most serious (the highest close number) is kept, and a far-field run whose first engine's close failed
    is refused its second open by emfdtd itself, so it ends with 1 and is judged the same way. A worker from
    before this treats the line as a malformed STOP (fail closed), so update the workers before a resident card
    gets the page.
  - **A solver without the card guard gets no eGPU offers.** The worker reads `--build-info` when it connects (and
    whenever the solver file changes): unless its second line lists 77, every recorded eGPU is sent not ok in the
    hello and the heartbeats and refused if offered anyway (`the pinned solver has no card guard ...`), and
    `agent doctor` fails its `tinygpu` check (`the solver has no card guard (exits=65,73,75; no exit 77)`; a
    warning at `agent start`, which still starts with the other devices). So
    install and pin a solver built with the card guard before updating a worker that offers an eGPU; until then its
    eGPU is out of the farm. Update the coordinator first, too: an older one takes the `guard` pause for a worker
    that stopped and resumes the job by itself once its eGPU is offered again.
  - Not covered: a guard stop whose run was cancelled at the same moment only stands the device down (the job is
    cancelled); a worker lost before its progress line reached the coordinator (the marker and the loss within the
    same instant) leaves the job to the usual path: held for that worker's checkpoint (the hello's mark then pauses
    it) or, with no checkpoint the coordinator knows of, queued again on any device but the stood-down one; an
    older coordinator does none of this.
- **An eGPU lost while open (2026-12-30, the user's decision).** A card lost while a run has it open (a power
  cut, a brownout, the enclosure switched off, a card that stops answering) is stood down at once, with no retry
  on it, until a person re-enables it: the farm never makes an unattended cold start of a card that came back by
  itself. This is unconditional, not behind a setting.
  **On a Mac, reboot before re-enabling (2026-12-31, the M1's RTX 5070 Ti):** after a day with a deliberate cut and
  many enclosure power cycles, warm opens began to fail (the GSP boot timed out and the card left the bus) even after
  a power cycle and a passing gate; a Mac reboot cleared it (30 warm opens clean after it). The cause is not known;
  one TinyGPU driver process stays behind after every enclosure power cycle, even right after a reboot.
  So after a lost card: switch the enclosure off, reboot the Mac, then the gate and `agent configure --enable-device`.
  - **The solver's two card lines.** emfdtd prints `emfdtd tinygpu: card open` on stderr the moment its TinyGPU
    helper has accepted HELLO (the helper opens the card before it answers), before the engine's setup upload or
    a checkpoint restore, and `emfdtd tinygpu: card closed` only once the helper acknowledged QUIT, its exit was
    seen and it exited with status 0. Never after a failed QUIT, a timeout or a helper that had to be killed.
    The helper gives the card back (tinygrad's finalize: the GSP unload, with the overrides' fini_hw paths in
    their usual order) explicitly after serving and exits 71 when that raises: tinygrad's own atexit unload
    would print "Exception ignored" and still exit 0, so a card lost during the unload would have passed
    (the 2026-12-30 re-review). It also exits 71 when `bus_master_off_at_exit` cannot confirm bus mastering
    off at the close (a card that has left the bus reads PCI_COMMAND 0xffff; the 2026-12-31 review), and when a
    power page on a GSP that stays running could not confirm its close (R7, above: such a run is a lost card
    with R7's advice, and its job pauses even after a finished run). A far-field
    run builds two engines in one process, each printing its own pair of lines. The solver names both lines on its `--build-info` (`card_lines=open,closed`);
    the worker uses them only for a solver that does, judges one without that line the older way (below),
    and offers no eGPU to one that names only some of them. Both are defined once (`kCardOpenLine`, `kCardClosedLine` in
    `src/fdtd_tg/helper_process.hpp`) and name no card.
  - **What counts.** After the open line, the run's end is clean only with a closed line for every open line
    (the worker counts them: a far-field run with two engines needs two) and an exit status of
    0 (finished), 75 (paused), 65 (checkpoint refused), 73 (no disk room) or 143 (the solver's answer to a SIGTERM
    with no checkpoint folder); 77 is the card guard's own path. Anything else is the card lost or failed while
    open: a failed exit, a signal (SIGKILL from anywhere), a solver that vanished, and a clean status without the
    closed line (a card lost while the helper gives it back: QUIT or the GSP unload). Only the exit status and
    the solver's own two lines decide (docs/lessons.md 63); the other last lines (`TinyGPU helper: ...`, `the card
    has left the bus`, `reads 0xffff`) only name the cause. **A solver bug on the eGPU stands the card down too**:
    that false positive is accepted (fail closed), and a person re-enables the card. Before the open line, a
    failure is a failed open, handled as before (the wedge words: the 15-minute wait, then the stand-down after a
    second failure; any other failure: the job fails, the card stays in). A run whose card guard STOP marker came
    is the guard's (above), never a lost card, even when its solver is killed after a dropped session's grace.
    Vulkan GPUs and the CPU slot are unchanged.
  - **A solver from before the card lines** never prints them: for it the worker counts the first line only a
    stepping engine prints (its `progress:` line, a `checkpoint: step N written` line, the wideband `GPU step
    kernel: fdtd_e_disp` line or a card guard warning marker) as the open and judges by the exit status alone,
    which leaves a window (setup, restore and at least 5 s of stepping) and misses a loss during the close:
    re-pin a solver with the lines.
  - **A run this worker cut short** (a cancel, critical memory, its time limit, a dropped session, the
    watchdog) is judged the same way once its solver has exited. The worker keeps reading the solver's output
    after its SIGTERM until it exits (up to its grace and the reap's wait), so a card-open line printed while it
    stops is seen; if the reading still ended before the solver did, the open is unknown and any end without the
    closed line stands the card down (75 and 143 included; a false stand-down after a double Ctrl-C is
    accepted: fail closed). The job's own report stays the stop's.
  - **The open journal.** When the card-open line arrives the worker writes `cards_open.json` in its work folder
    (the job, the solver's pid and start time), and drops the entry only once that run's end has been judged and
    recorded. A worker that exits before (a stop that does not wait for a slow solver, a crash) stands every eGPU
    still named there down at its next start, the reason naming the job and whether its solver is still running.
    A stop waits for the runs' cleanups first (their reaps and judgments: the grace, the reap's wait and a margin).
    A crashed worker with a healthy card therefore also stands it down (fail closed). An entry stays while its
    device's stand-down is held in memory only (a failed write), until the record is written. A journal that
    cannot be used (unreadable, not JSON, nested too deeply for the parser, or with an entry that is not an
    object) is moved aside (never overwritten: `cards_open.json.corrupt-...`) and `cards_open.blocked`
    keeps every eGPU out (by its record, or by its `7467` uuid when `devices.json` cannot be read either) until a
    person runs `agent configure --enable-device`, which removes the block. When `cards_open.blocked` cannot be
    written, the journal is put back where it was, every eGPU is kept out in memory, and the worker's start
    stops with that error (a block in memory only would be gone at the next start); met at a run's card-open
    line instead, the run goes on and is judged as usual, the journal left unchanged.
  - **No lock command around an eGPU.** An eGPU whose solver would run behind a lock command (its device_locks
    entry, or the worker's lock command in lock mode) is never offered and is refused if offered: the wrapper
    turns the solver's signals into exit statuses. Its turn is emfdtd's own TinyGPU lock (`agent configure
    --device-lock UUID=none`, which `setup` gives a recorded eGPU).
  - **The stand-down** is recorded in `stood_down.json` before anything is sent (the same locked path as the
    other stand-downs), then a heartbeat says the card is not ok; hellos keep it out. `queue` prints `STOOD DOWN:
    lost or failed while a run had it open (job ..., exit 1): <cause>; a solver fault on the eGPU stands it down
    too (fail closed); check the enclosure's power and its cable ..., then re-enable it: emfdtd-farm agent
    configure --enable-device <uuid>`, and `agent doctor` fails its `tinygpu` check with that line (a warning at
    `agent start`). Re-enabling it is `--enable-device`, as for every stand-down; the next open after that is the
    card's cold start (the farm keeps no warm state of a card).
  - **The job.** A failed end with a checkpoint in the job's folder (this run's, or the one a resumed run started
    from) is **paused** there, `paused at step N on WORKER (eGPU lost); emfdtd-farm resume JOB; eGPU lost (exit
    1); stood down, check its power, then: emfdtd-farm agent configure --enable-device <uuid>; <cause>`: never
    resumed by itself, not even after the re-enable (a checkpoint resumes only on the card that wrote it), and not
    a failed attempt; its owner resumes it once the card is checked. A pause (75) without the closed line is paused
    the same way. A finished run (0) without it delivers its results (the solve was complete). With no checkpoint a
    failed end is **queued again for any other device that fits it** and never for that card, not even after the
    re-enable (the coordinator keeps the card on the job's avoid list); this costs an attempt. With no other device
    that fits it now (a job pinned to that card) it **fails without a retry** (`no other device fits this job, so
    it fails (resubmit it once the card is checked): ...`).
  - **A lost report** (the agent restarted or the session dropped right after the loss): the worker marks the
    job's checkpoint (`lost` in `checkpoint.json`, listed in its hello) before its report, and the coordinator
    turns its hold for that checkpoint into the same pause. With no checkpoint, the coordinator queues the job as
    for any lost worker, never on the stood-down card (every hello and heartbeat lists it not ok). An owner's
    resume clears the mark only once the device passed its checks. Update the coordinator first: an older one
    reads `card_lost` as "stopped" and resumes the job by itself once the card is offered again.
  - **Accepted (availability, not safety).** A failure of the run itself after the open (fields that became
    infinite, a result that cannot be written on a full disk) exits 1 and stands the card down; the avoid-list
    requeue of a job with no checkpoint can stand down a second card on a solver fault. Both are bounded by the
    job's two attempts, and a person re-enables the card. No new exit status is added for them.
  - Not covered: on a solver pinned from before the card lines, a loss between the open and its first progress
    line, or during the close (above); a job with no checkpoint whose report was lost is queued again without the
    avoid mark, so once a person re-enables the card it may run there again; a gone-card line with exit 0 and the
    closed line (the results are delivered, the card stays in); a dropped session whose solver ends dirty after the
    reconnect's hello (the card is stood down when the solver has exited; the coordinator's hold for the checkpoint
    then runs out, or the job resumes once a person re-enables the card); a power loss of the worker's own machine
    (the journal stands the card down at its next start; the recorder that will label it comes later).
- **One card per Mac, each by its own uuid.** Since 2026-12-26 a TinyGPU uuid is `7467` + vendor + device + 4 hex digits of
  its enclosure (docs/tinygpu.md, "Which card is which"), so two cards of one model on two Macs, or one after the other on
  one Mac, are told apart. `--tinygpu-check` (and so the doctor) fails while more than one TinyGPU card is attached to one
  Mac: the signed TinyGPU.app drives only the first.
- **One-time steps after the uuid change** (an agent that recorded an eGPU before 2026-12-26 has it as
  `<vendor><device>0000`, for example `746710de28030000`):
  1. Install and pin the new solver as usual ("Is the solver the right build?"), the agent idle.
  2. Give the kernel cache's old record to the card, once: `scripts/tinygpu/setup.sh --card <new uuid> --adopt
     --no-config` (the new uuid from `emfdtd --list-devices --backend tinygpu`; it compiles nothing and does not open the
     card). Until then the card lists as "needs setup" and jobs on it fail. The adopted record has no GPU UUID, so runs
     check the card by its PCI ids until one setup that opens it (`setup.sh --card <uuid> --no-config`) adds it. A build
     from before this change (another worktree, an older pinned copy) reads the adopted cache as "no setup".
  3. Record the devices again: `emfdtd-farm devices --solver PATH --save --device <Apple GPU> --device 7467` (under the Apple
     GPU's turn) or `setup`. `device_locks` `7467=none` and an allow list naming `7467` match the new uuid unchanged; an entry
     naming the whole old uuid must be edited.
  4. Restart the agent: at start it moves the old uuid's speed history in `speed.json` to the new uuid (only when exactly one
     recorded TinyGPU device has the same vendor and device and no speed of its own; the status file says what moved).
  5. Restart the coordinator (it keeps devices by `WORKER:uuid`; a job pinned to the old uuid must be resubmitted with the new
     one, and a paused job whose checkpoint names the old uuid resumes only on a device of that uuid: let such jobs finish
     first).
- **Setting one up:** on the Mac, run `scripts/tinygpu/setup.sh` (after installing TinyGPU.app and approving its driver),
  then `emfdtd-farm setup ... --device <Apple GPU> --device 7467` or, on an enrolled worker, `devices --save` with both and
  `agent configure --device 7467 --device <Apple GPU> --device-lock 7467=none`; `agent doctor` checks the helper.

## A Vulkan GPU whose uuid changed (built 2027-01-01)

Some Vulkan drivers give a GPU another uuid at each boot: on 2027-01-01 the M1 Pro's KosmicKrisp uuid was
different after each of three reboots. A worker offers its recorded devices by uuid (`devices.json` in its work
folder, and `agent.json` `devices` when they name a uuid prefix), so before this such a GPU looked unplugged
after every reboot.

- **Where.** Only at the pre-job check, which lists the GPUs live inside the GPU's turn. Connecting and heartbeats
  still make no GPU call.
- **The match.** When a recorded Vulkan GPU is missing from the live list, the worker lists every Vulkan device once
  more (its allow list may name only the old uuid) and looks for a current device
  that is usable and Vulkan, has the same name, the same driver text (the whole string, version included) and the
  same kind (discrete or integrated), and has a uuid no recorded device has. If there is exactly one, it is the
  same GPU. On a Mac that lists its GPU twice (KosmicKrisp, and MoltenVK with an all-zero uuid) only the
  recorded driver's device can match, since the driver text differs.
- **Which kinds.** Only a GPU that is not discrete is recorded again by default (agent setting `rerecord_kinds`,
  a list of `integrated` and `discrete`, `[]` for none; `agent configure --rerecord-kinds integrated,discrete`
  or `none`). A machine has one integrated GPU, but two identical cards look the same: with one offered and the
  other left out on purpose, losing the offered one would quietly put the other in its place. Discrete cards are
  assumed to keep their uuid across restarts; that was not checked on the Intel Mac's Radeon. A missing GPU of a
  kind not listed is refused with "a discrete GPU is not recorded again by look (agent setting
  rerecord_kinds), so if its uuid changed, record it by hand".
- **What changes.** In this order: the agent settings name both uuids (each `devices` entry and `device_locks`
  key that named the old uuid by prefix gets the new uuid's prefix of the same length, made longer if another
  recorded device starts with it; an entry that names the GPU by its name stays), the speed history moves
  (`speed.json`), the row in `devices.json` takes the new uuid (written atomically), each job folder's checkpoint
  record (`checkpoint.json`, what the hello reports) that named the old uuid names the new one, and the settings
  drop the old uuid. Each agent.json write re-reads the file, is saved through a temporary file renamed over
  it, and holds `agent.json.lock` (an flock), which `agent configure` holds too for its own read, merge and
  save, so neither overwrites the other's change. Windows has no flock: there each write is still whole, and
  the later of two writes at the same moment wins. The agent's log gets one line: `GPU <name> (<driver>) changed uuid <old4>... -> <new4>... after a
  restart; re-recorded`. The worker's status file (`agent.status.json`) keeps it as `uuid_changed`. A worker started by hand (not
  `--from-agent`) changes only its own process's device list and `devices.json`, so give its next start the new
  `--device`.
- **The job that found it.** It was offered for the old uuid, so it is refused with a retry ("recorded again ...
  the job goes back to the queue"), which costs it one of its two attempts. The old uuid is reported not ok. Once
  nothing runs on the worker (no solve, no cleanup), it ends its session and connects again. A coordinator learns a
  worker's devices only from the hello, and a heartbeat that names an unknown uuid is ignored. The hello then
  offers the new uuid with the old speed. The reconnect waits for running jobs and their cleanups, because a
  session end stops every running solver: on a worker whose eGPU runs a long job, the GPU stays unoffered until
  that job ends. A reconnect for any other reason offers the new uuid too, and then no second one follows. A later
  offer for the old uuid before then is refused at once, with no GPU call.
- **When it refuses.** No look-alike, or more than one (for example two identical cards, one of them gone), is
  refused as before: "the GPU is not present any more: ... look like it (<name> (<uuid8>...), ...), so none is
  taken for it; if its uuid changed, record it by hand". The fix by hand is under "The agent window" above.
- **Never for an eGPU.** A TinyGPU card's uuid is made from its hardware identity (docs/tinygpu.md, "Which card is
  which"), so a missing eGPU stays missing, even when a TinyGPU device with the same name and driver is listed.
- **Checkpoints written on the old uuid.** A job the coordinator holds for this worker's checkpoint (the run
  that was going on when the machine restarted) is the first one offered after the restart: it finds the change,
  is refused, is held again, and after the reconnect it is offered on the new uuid (the hello reports its
  checkpoint there). A job paused for its owner follows the same way once the coordinator has this change
  (`_reconcile_checkpoints` takes the device the worker reports for a paused job's checkpoint; an older
  coordinator keeps the old uuid, and such a job then waits after `resume`: use `emfdtd-farm restart JOB`). Both
  are scenarios in `farm_gpu_uuid_change.feature`, with the stub solver. The real solver refuses a checkpoint
  written under another device uuid (docs/checkpoint.md, exit 65), so on a real GPU the resume starts the job
  again from step 0, which does not cost an attempt (farm_checkpoint.feature).
- **Limits.** The job that finds the change loses one of its two attempts. The driver text must match as a whole,
  so a restart that also updated the driver (a new Vulkan SDK) still needs the fix by hand. A job pinned by the
  old uuid's prefix (`--device WORKER:9f0e`) no longer matches: pin by the GPU's name.
- **A stable id from the solver (not done).** The solver prints Vulkan's `deviceUUID`, which the driver chooses. On
  macOS, Metal's `registryID` is an I/O Registry entry id, probably assigned at boot (not checked), so it is likely
  no better. An id built from the machine's own identity plus the GPU's model name would be stable for a Mac's one
  integrated GPU, but it would be a new solver output, and it is not built.

## A failed run's whole output (built 2027-01-01)

A job's reason carries only about 200 characters of the solver's last lines, and the job's folder, with its
`run.log`, is removed after a failure. On 2027-01-01 that hid why an eGPU would not open. The reason kept "... No
interface for NV:0 is available ... FileNotFoun", while the real error (a GSP "Timeout waiting for RPC response"
and the card leaving the bus) was earlier in the output.

- **What is kept.** Every failed or unusual solve leaves the last part of the solver's output (stdout and stderr
  together, as the worker reads them) in the worker's work folder, in `failed-runs/<job>.log`. The part is 256 KiB
  unless the agent setting `failed_log_kb` says otherwise (1 to 65536). Each run adds a header line (the time, the
  job, the device, why it was kept, the exit status, the solver build) and, if lines were left out, a line saying
  how many. A job that fails twice has both runs in one file. Only the newest 50 such files are kept
  (`failed_log_keep`, 1 to 10000); other files in that folder are never touched. Set both with
  `agent configure --failed-log-kb N --failed-log-keep N`.
- **Which runs count.** Solves only: a dry run and a task job keep their own logs as before. A solve counts when it ends with an exit status other than 0 or 75 that the worker did not
  cause. A cancel, a memory stop, a model-check stop or a CPU queue that never let it start is the worker's own
  doing. A run also counts when it has a card guard report, when it lost its eGPU while it had it open (also one
  the worker cut short, judged in its cleanup), or when the TinyGPU helper printed its close marker. A run that
  finishes, or pauses at a checkpoint, keeps nothing.
- **Private to the worker.** The folder and the file are made readable by the worker's user only (`config.restrict`:
  mode 0700 and 0600, or the user's own ACL on Windows). It may name the
  card. It lies outside the job folders, so it is never returned with results.
- **Where the reasons point.** The job's reason ends with ` [full output: failed-runs/<job>.log on the worker]`:
  the cause before it is cut to fit, and the file has it in full. The worker's `last_error` (`agent status`) and an
  eGPU's stand-down record carry the same note. For a plain failure and a failed eGPU open, the note sits inside
  the first 200 characters, which is what the coordinator's `audit.log` keeps of a failure's reason
  (`audit.REASON_CHARS`). A card guard's or a lost card's reason keeps its re-enable command first, so there the
  note may fall past the audit's cut (the job's reason and the stand-down record still have it).

## Using the coordinator's own GPU

The coordinator machine does not offer its own GPU until you ask. One command (or the button in the Farm tab) does what you would do by hand on another machine, without the network step because the certificate authority is on the same computer:

```
emfdtd-farm local-worker status [--json]
emfdtd-farm local-worker enable [--solver PATH] [--lock-command CMD] [--max-minutes N] [--yes] [--no-start]
emfdtd-farm local-worker disable
```

`enable` turns the worker role on, enrolls this computer as a worker of its own farm (named after the host), asks the solver which GPUs it has (one Vulkan call, through the lock command if you gave one; the call can wait in that queue), keeps one entry per physical GPU (an Apple GPU is listed once per Vulkan driver: the newest is kept), saves the agent's settings (an existing `agent.json` is kept: solver, lock and limits) and starts the agent. The default longest job is 45 minutes. Run it again and nothing is duplicated. `disable` stops the agent and turns the worker role off; the identity stays, so enabling again is quick. It needs the coordinator role on and the coordinator's address in `coordinator.json`.

## Running the worker as a managed agent

The worker can be configured once and then started and stopped like any program, with no assistant: `emfdtd-farm agent ...`
(`python3 plugin/tools/emfdtd_farm.py agent ...` from a source tree). Everything below also has a `--json` form with a fixed
shape, which the agent window uses.

| Command | What it does |
|---|---|
| `agent configure --solver PATH --device NAME [--device ...] (--no-lock \| --lock-command "CMD" \| --turn-from-coordinator) [--max-minutes N --max-steps N --max-input-mb N --max-tier T --watchdog S --work DIR --log FILE --python PATH]` | Validate and save the worker's settings in `agent.json` in the farm folder (private to you; no keys or tokens in it). The first time: a solver, a device and exactly one turn mode. **Once saved, only the flags you give change** (`agent configure --python PATH` alone changes just the Python; `--device` replaces the whole list); `--no-cpu-slot` and `--no-task-jobs` switch those off. Leaving a flag out never clears a setting: to remove a limit (`--max-minutes` and the like) or the work folder, edit the settings in the Farm window or replace them with `--json-in`. An agent has this if `agent configure --help` lists `--no-cpu-slot`; an older one needs every setting given again. The solver must exist. `--lock-command` takes one quoted string. |
| `agent configure --device-lock PREFIX=COMMAND [--device-lock ...]` / `--no-device-locks` | A turn of its own for the GPU whose uuid starts with PREFIX (4 to 32 hex digits): its lock command as one quoted string, or `none` for no outside command (an eGPU: emfdtd takes its own TinyGPU lock). When given, the whole map is replaced; `--no-device-locks` removes it. Saved as `device_locks` ("An eGPU on a Mac" below); `setup` and `local-worker enable` add `none` for a recorded eGPU. |
| `agent configure --enable-device UUID [--enable-device ...] [--json]` | Offer again an eGPU the worker stood down (after it failed to open twice in a row: switch its enclosure off and on first; after a card guard stop or a card lost while a run had it open: do what the reason says first): drops its record from the work folder's `stood_down.json`; a running agent offers it at its next heartbeat. Done on its own: the saved settings are not changed. Refused for a device that is not stood down ("An eGPU on a Mac" below). |
| `agent configure --rerecord-kinds LIST` | Which kinds of Vulkan GPU the worker records again by itself when its uuid changed after a restart: `integrated` (the default), `discrete` too, or `none`: "A Vulkan GPU whose uuid changed". |
| `agent configure --failed-log-kb N --failed-log-keep N` | How much of a failed or unusual run's output the worker keeps in its work folder (`failed-runs/JOB.log`, KiB, default 256) and how many such files (default 50): "A failed run's whole output". |
| `agent configure --show [--json]` / `--json-in [--json]` | Print the saved settings / replace them from a JSON object on stdin (same checks). |
| `agent doctor [--json]` | Run every check (below), each with a one-line fix. Exit 0 only if all pass. |
| `agent start [--wait-for-coordinator]` | Run the doctor, then start `worker --from-agent` detached from the terminal, logging to `agent.log` (rotated at 10 MB at each start, and since 2026-12-29 by the worker itself while it runs: at a heartbeat past 10 MB it copies the log to `agent.log.1` and empties it in place). Refuses to start a second copy and says why it cannot start. With `--wait-for-coordinator` (what autostart runs) a coordinator that is only not reachable now (the doctor's probe ran and got no answer, so the certificate could not be checked either) does not stop it: it prints `the coordinator is not reachable yet (...): starting the agent anyway; it keeps trying ...` with the fix, and the worker keeps trying by itself (below). Every other failed check still refuses, with or without the flag; without it an unreachable coordinator refuses at once, as before. |
| `agent stop [--timeout S]` | Polite stop (SIGTERM to the worker itself; on Windows a stop file the worker watches), wait for the worker and the process `agent start` launched, then kill the whole process tree; a running solver is ended too. |
| `agent restart` | Stop, then start. |
| `agent status [--json]` | Running or not, the worker's pid (and the launcher's, when it is another process), the Python it runs on, uptime, connected to the coordinator, the current job and its phase. |
| `agent logs [-n N] [--follow]` | The last N lines of the log (default 50), optionally following. |
| `agent autostart on\|off\|status [--json]` | Start the agent when you log in: a launchd user agent (macOS), a systemd user unit (Linux) or a Task Scheduler task at logon (Windows), each running `agent start --wait-for-coordinator`. **Off unless you turn it on**, `on` needs a saved configuration, `off` removes only what `on` installed. See "Autostart and a coordinator that is not there yet" below. |
| `setup [--yes] [flags]` | Walk a new machine through: check Python, turn the worker role on, enroll (invitation address, fingerprint, one-time code, coordinator address), record the GPUs (one GPU call, explained first), save the settings, run the doctor, offer to start. With `--yes` and the flags it never asks and says which flag is missing. |

The agent knows it is ours by a small `agent.status.json` the worker rewrites every 10 seconds (pid, connected, job, phase,
solver pids, the token below), so a pid that was recycled by an unrelated program is never mistaken for it and never killed.
`agent start` gives the worker a random token (in its environment, which the worker clears so no solver or task job
inherits it) and the worker writes it back: that, not a pid, says which worker this agent started. The process `agent start`
launches is not always the worker: a Windows venv's `python.exe` is a launcher that runs the real Python as a child (a shell
script that runs Python without `exec` does the same), so the two pids differ. `agent.pid` keeps both (`pid`, the launched
one; `worker_pid`); `agent status` shows the worker's and names the launcher's apart; `agent stop` signals the worker itself
(a launcher may not pass a signal on) and waits for both. Before 2026-12-07 the agent matched by pid only: through such a
launcher `start` waited its full 10 s, `status` said "not connected" while the worker was connected, and on macOS and Linux
`stop` killed the launcher and left the worker running.

**Doctor checks** (stable ids, in this order): `tls13` (this Python has TLS 1.3), `python` (the agent's Python, when one is
configured: it runs, is 3.9 or newer and has TLS 1.3; otherwise it passes naming this Python), `role` (the worker role is on),
`identity` (enrolled; the certificate is not expired when `openssl` can tell), `coordinator` (an address is stored and the TCP
port answers; on macOS, when the connection fails with `EHOSTUNREACH` (errno 65, "No route to host"), `ENETUNREACH` (51) or
`EHOSTDOWN` (64), the fix, which the window shows as "What to do", also names the Local Network permission: below), `certificate` (the TLS handshake completes and the coordinator takes our certificate: "rejected" otherwise),
`solver` (`--version` runs; not a GPU call), `settings` (`--list-settings` lists settings), `devices` (the GPUs to offer were
recorded with `devices --save` and every configured name matches one of them: a GPU added with `agent configure --device`
alone is not offered until `devices --save` records it with the others, followed by `agent restart`; the check fails and names it, and `agent start` still starts with the recorded GPUs and prints it as a warning), `workdir` (writable, at least 2 GiB free), `config`
(saved and valid), `tinygpu` (last; when a recorded eGPU is offered: `emfdtd --tinygpu-check --json`, run in the
environment a job's solver gets, passes: the helper's Python, tinygrad 0.14.0, TinyGPU.app, its driver extension enabled,
tinygrad's app zip, the kernels compiled for this solver, the card visible; the first failure and its fix are shown. With no
eGPU offered it passes as "no eGPU is offered", so Linux and Windows workers are not affected).

**Autostart and a coordinator that is not there yet (2026-12-26).** On the macOS worker mbp-intel the start at login
exited 1 whenever the coordinator was not reachable at that moment (Wi-Fi not up yet, the coordinator off), and nothing tried
again, so the worker stayed offline until someone started it by hand. Every autostart entry now runs
`agent start --wait-for-coordinator`: the worker starts anyway and keeps trying by itself, with pauses of 1 s doubling to
30 s, each shortened at random by up to 20 % (so workers that lost the same coordinator do not all knock at once), and one
line per try in `agent.log` (`2026-12-26 08:01:02 cannot reach the coordinator HOST:PORT: ConnectionRefusedError: [Errno
61] Connect call failed ('HOST', PORT); next try in 3.6 s`); a session that had connected starts again from 1 s. `agent status` shows it running, not
connected, with the last error. The cap stays at 30 s, not minutes: the worker rewrites its status file once per try and
`agent status` trusts that file only while it is under 45 s old (a try that times out adds up to 15 s; an older file falls
back to matching the worker's command line), and coordinator restarts are routine. Retrying is the
worker's job, not the service manager's: the launchd entry keeps `KeepAlive` false and the systemd unit has no `Restart=`
(the job they see is `agent start`, which exits 0 once the worker is detached, and a restart on a failed exit would re-run
it every throttle interval forever, without backoff, for failures that waiting cannot fix, including "already running"
when `autostart on` is run with the agent up); `schtasks /Create` has no restart-on-failure without an XML definition.
So a failure waiting cannot fix (the worker role off, no identity, a rejected certificate, the solver, the devices, the
configuration) still ends the start at login with the error in the log. **An entry installed before this change runs the
old `agent start`: run `agent autostart on` again to rewrite it.**

**macOS: the Local Network permission.** macOS 15 asks before a program reaches other machines on the local network. A
farm agent started by launchd at login is not covered by the permission Terminal has: until the Python that runs the agent
is allowed under System Settings > Privacy & Security > Local Network, every connection to the coordinator fails with
`OSError: [Errno 65] No route to host` (seen on mbp-intel, 2026-12-26), while `agent start` from a Terminal works. That
difference is the telltale. On macOS, for errnos 65, 51 and 64, the doctor's fix names the permission and the Python
(`agent.json`'s `python`, or the one running the tool, with the file a venv's link resolves to), and the worker's log line
and last error add a short form of it. Allow it (macOS may list it as "Python"), then `agent restart`.

**JSON shapes.**
`agent status --json` (`cpu_slot` added 2026-12-05: whether this worker offers its CPU, "CPU jobs"; `launcher_pid` and
`python` added 2026-12-07): `{"running": bool, "pid": int|null, "started": epoch|null, "uptime_s": float|null,
"connected": bool, "coordinator": "host:port"|null, "job": {"id", "label", "phase", "percent"}|null, "device": str|null,
"last_error": str|null, "log": path, "cpu_slot": bool, "launcher_pid": int|null, "python": path|null}` (`pid` is the
worker's own; `launcher_pid` the process `agent start` launched when it is another one, else null; `python` the interpreter
the worker runs on, null when nothing runs).
`agent doctor --json`: `{"ok": bool, "checks": [{"id", "title", "ok", "detail", "fix"}]}`.
`agent configure --show --json`: `{"solver", "devices": [..], "turn": {"mode": "lock"|"coordinator"|"none", "lock_command": [..]},
"max_minutes", "max_steps", "max_input_mb", "max_tier", "watchdog", "work", "log"}` (unset limits are null), plus
`"device_locks": {prefix: [words]}` only when set ([] is `none`), plus
`"cpu_slot": true, "cpu_lock_command": [..]` only when the CPU slot is on ("CPU jobs" below), and
`"task_jobs": true, "task_commands": [..], "task_capabilities": [..], "task_wrapper": [..], "task_env": {..}` only
when task jobs are on ("Task jobs" below), and `"python": path` only when the agent's Python is set (below).
`agent stop --json`: `{"was_running": bool, "stopped": bool, "forced": bool}`, plus `"solvers_left": [{"pid", "why"}]` only when it left a listed solver alone (2026-12-29).
`agent autostart status --json`: `{"enabled": bool, "mechanism": "launchd"|"systemd"|"schtasks", "detail": str}`.
**Exit codes:** 0 success; 1 an expected failure (the message goes to stderr, or with `--json` to stdout as `{"error": "..."}`;
`doctor` prints its report and exits 1 when a check fails); 2 flags the command line could not parse.

**The agent's Python.** The worker runs on the Python named by `python` in `agent.json` (`agent configure --python PATH`;
`--python ""` clears it; a `configure` without the flag keeps it, and the agent window keeps it through a Save). Unset, it
runs on the Python that runs `agent start`, as before. Only this setting decides the worker's Python: the launcher's
(`EMFDTD_PYTHON`, the one `emfdtd-farm` finds) and the window's only run the command, and `autostart` runs `agent start
--wait-for-coordinator`, so the setting holds however the agent is started. A configured Python that is missing, older than 3.9 or
without TLS 1.3 fails the `python` check, and `agent start` refuses with the fix; there is no silent fallback.
Why set it: a task job's `python3` is the worker's own Python, so the packages task jobs need must be installed in it
(this repository's Gerber tools need numpy). Many Pythons refuse that: a uv-managed Python, Homebrew's and most Linux
distributions' mark themselves externally managed (PEP 668), and `pip install` stops with `externally-managed-environment`.
Do not override that with `--break-system-packages` (an update of that Python drops what you added, and you change a Python
other programs rely on); give the agent a virtual environment of its own instead:

```
python3 -m venv ~/emfdtd-agent-venv                         # macOS, Linux (from a Python 3.9+ with TLS 1.3)
~/emfdtd-agent-venv/bin/python -m pip install numpy
emfdtd-farm agent configure --python ~/emfdtd-agent-venv/bin/python
emfdtd-farm agent restart

py -3.13 -m venv C:\farm\agent-venv                          # Windows (or: uv venv --python <that python> C:\farm\agent-venv)
C:\farm\agent-venv\Scripts\python.exe -m pip install numpy    # (uv: uv pip install --python <the venv's python> numpy)
emfdtd-farm agent configure --python C:\farm\agent-venv\Scripts\python.exe
emfdtd-farm agent restart
```

The farm itself needs nothing outside the standard library, so a venv needs only what your task jobs import. An agent bundle
older than this setting refuses an `agent.json` that has it: update the bundle first, then set it.

Not tested on Windows from here: the detached start (`DETACHED_PROCESS`), `taskkill`/`tasklist`/PowerShell process lookups,
`schtasks` and the file ACLs are written to the documented Windows commands and unit-tested by their exact text, but have not
been run on a Windows machine.

## What protects it

- **Every connection is mutually authenticated TLS 1.3** with certificates from the farm's own authority. Being
  on the LAN gives no access. Certificates last 90 days.
- **Pairing** uses a one-time code (12 characters, valid for 10 minutes, a few tries, single use) *and* the
  coordinator's fingerprint, which you read from its screen: the new device accepts only the coordinator with
  that fingerprint, then proves it knows the code without sending it. The enrollment port exists only while an
  invitation is open.
- **Policy is checked on every request.** A worker may only run jobs, a client may only submit, list, cancel
  and fetch its own work. Nothing is allowed that is not granted.
- **A job is data, not a command, with one exception that is off by default.** A *task job* ("Task jobs" below)
  runs commands from the submitter's source tree; it needs a grant no device has unless you add it, a worker that
  opted in, and a program on that worker's own allow-list. Every other job: the worker builds the solver's command line itself from a validated record:
  only settings that exist in the worker's own solver and are not `expert`-tier, never `backend`, a step limit,
  no values that look like options, no paths, no shell. `--gpu`, `--device` and the job folder are set by the
  worker (`--cpu` instead on a CPU slot, below). The job runs in its own folder, with a time limit, a scrubbed environment and a process group the
  worker can kill (cancel and timeout stop the whole tree).
- **Limits**: input 64 MB, results 256 MB, 120 minutes, 1,000,000 steps, 100 waiting jobs per person by default;
  `policy.json` in the farm folder can tighten them per device.
- **Audit log**: every decision (who, what, allowed or not) is appended to `audit.log` in the farm folder.
- Workers never listen. The coordinator listens only on the address you give it. Use a firewall rule that
  allows that one port from your LAN only.
- Finished jobs, their inputs and results are deleted from the coordinator after 7 days.
- **Disk, memory and connections are bounded (2026-12-29, the resource audit's part C).** A job's input and a
  fetch are received only if the disk keeps 2 GiB free after them, checked before a byte is written (`not enough
  free disk space to receive input.json ...`). Results are not held to that floor (a refused upload would make
  the worker solve the job again): instead `submit` is refused when the coordinator's disk lacks 2 GiB plus the
  input plus the result limit (`not enough free disk space on the coordinator for this job ...`). The
  coordinator's job store (`jobs/` in the farm folder, on the boot disk by default) holds at most 20 GiB (`serve
  --max-store-gib N`, 0 for no cap): a submission whose input would pass it is refused with what it holds. `serve` warns at start when the farm folder's disk has less than 4 GiB free, and `agent doctor`'s `farmdisk` check says the same (a warning: it
  never blocks a start). One device may hold 64 connections and, besides them, 256 lock requests (held or waiting; a lock request's connection counts as a connection until its first message says what it is, at most READ_TIMEOUT, 30 s, and against the lock cap after that; the lock cap bounds memory, not concurrency: every tool on a machine shares its client identity, and a refused request fails at once);
  more are refused with the reason, and a device's `"limits"` in `policy.json` can set its own
  (`"max_connections"`, `"max_lock_requests"`). A task job's source archive is read as a stream: every member,
  folders included, counts toward the 200,000 limit, and a header over 1 MiB is refused while it is read.
- **Settings a job may not set:** `backend`, `host_memory_check` (a run above the worker's RAM is refused there;
  a job cannot switch that off), `disk_space_check` and `disk_free_margin_mb` (likewise the worker's disk) and
  `cpu_threads` (the worker's owner sets it: "CPU jobs" below), whatever the device's tier. The window's farm Run
  does not send them.

The farm folder (`~/Library/Application Support/emfdtd/farm` on macOS, `%APPDATA%\emfdtd\farm` on Windows,
`~/.config/emfdtd/farm` elsewhere; override with `EMFDTD_FARM_HOME`) holds private keys. It is created readable by
you only: mode 0700/0600 on macOS and Linux, and on Windows (where mode bits do not restrict access) inheritance is
removed and only your account is granted access (`icacls`).
It is never stored next to a board file, so a copied project cannot turn the farm on.

## GPU turns held by the coordinator

When the GPU's lock lives on the coordinator's machine (for example a Windows eGPU whose turn queue is a script on the
Mac), list the worker in `gates.json` in the coordinator's farm folder. The coordinator then takes the turn before
it offers a job to that worker and gives it back when the job ends, fails, is cancelled or the worker is lost; if
the turn never comes the job goes back to the queue without counting an attempt:

```json
{
  "win-egpu": {
    "hold": ["sh", "/path/to/win_gpu_lock.sh", "hold", "farm-{job}-{lease}", "{minutes}"],
    "release": ["sh", "/path/to/win_gpu_lock.sh", "release", "farm-{job}-{lease}"]
  }
}
```

`hold` must be a command that prints a line starting with `HOLDING` once it has the turn and keeps the turn until
the `release` command makes it exit (the coordinator runs `release`, then waits up to `release_wait_s` seconds,
default 20, for `hold` to exit on its own so it can clean up, and kills it only after that: a lock script killed
first leaves a stale lock); `{worker}`, `{job}`, `{lease}` (so a retry of a job takes a new turn label) and `{minutes}` are filled in. Start such a worker with
`--turn-from-coordinator`. An optional `"max_minutes"` caps the job's time limit for that worker (the turn is held
for that plus 10 minutes), so a shared GPU is never held for the default two hours.

**The turn is never given back while the solver might still be running.** A worker that is cut off from the
coordinator (a network partition, the coordinator's machine asleep) would otherwise keep using the GPU after the
lock said "free". So: the coordinator pings every worker every 5 s (or a quarter of the worker's watchdog if
shorter); if a worker hears nothing authenticated for its *watchdog* time (`--watchdog`, default 20 s) it kills the
solver's whole process tree, refuses to start a solve, and drops the connection; and the coordinator
gives a turn back only when the worker has said the solver is dead (a result, a failure, or a `stopped` message
after a cancel; a cancel stops the job wherever it is: fetching input, checking the device or in the solve, and nothing of it is left alive when `stopped` is sent) or, failing that, when the worker's watchdog plus a 10 s margin has certainly passed since the job
ended on the coordinator's side. If the hold command itself ends while the job runs, the coordinator cancels the
job and requeues it.

## The farm's own lock queue (CPU and GPU turns)

The coordinator has a turn manager of its own, so no outside lock script is needed. A lock is a name, one turn at
a time, first come first served: `cpu:MACHINE` for a machine's CPU (name it after the worker, e.g. `cpu:mac-m1`,
`cpu:win-egpu`; every machine that has connected is listed in `queue`) and `gpu:MACHINE[:GPU]` for a GPU.

**For the farm's own jobs.** In `gates.json` a gate can name a lock instead of a hold and a release command
(`{"lock": "gpu:win-egpu:rtx"}`), and the key can be `worker:TEXT` to guard only the worker's GPUs whose name
contains TEXT (or whose uuid starts with it); that entry wins over the plain `worker` entry. Two GPUs of one
machine with two lock names therefore run two jobs at the same time, while a script-based gate (as above) still
works for a lock shared with other projects. The turn rules are the ones above: never given back while the
solver might still run.

**For any other work on any enrolled machine** (an openEMS run, a build, a benchmark):

```
emfdtd-farm lock cpu:win-egpu --max-minutes 240 -- python run_case.py     # waits its turn, runs, gives the turn back
emfdtd-farm lock gpu:win-egpu:radeon --hold                              # prints HOLDING, keeps the turn until stdin closes (what arrives on stdin is read and dropped)
emfdtd-farm queue                                                        # lists every lock, its holder and who waits
```

The open connection is the turn: if the command, the machine or the network dies the coordinator takes the turn
back at once, and a turn ends by itself after `--max-minutes` (default 60; the command is stopped, exit status
75). A worker or a client may use it (the `lock` grant is a default of both roles; devices enrolled before it
existed need `"lock"` added to their `may` list in `policy.json`). Names that do not look like `cpu:` or `gpu:`
are refused. Each lock has one slot. The Mac's own `with_cpu_lock.sh` is separate and still guards that machine's
CPU against local tools that do not use the farm.

## CPU jobs (a CPU slot next to the GPUs)

*Built 2026-12-05, not yet deployed (docs/PLAN.md, GPU farm).* A worker can offer its machine's CPU as one more job
slot. A job submitted with `--cpu` runs the solver with `--cpu` on such a slot; GPU jobs never go to a CPU slot and
CPU jobs never go to a GPU. The solver's headless `--cpu` path creates no Vulkan instance (`apps/emfdtd/main.cpp`: the
`vkcore::Context` is made only when the plan's backend is not `cpu`), so a CPU job needs no GPU turn and no GPU check.

**Turn the slot on** (off by default) on the worker machine, then restart its agent:

```
emfdtd-farm agent configure --cpu-slot [--cpu-lock-command "sh /path/to/with_cpu_lock.sh -c 3 -l farm_{job}"] [--cpu-threads N|auto]
emfdtd-farm agent restart
```

or by hand in `agent.json`: `"cpu_slot": true` and optionally `"cpu_lock_command": [...]` (a list of words, like
`turn.lock_command`; `{job}` is replaced by the first 12 characters of the job id). `worker` takes the same as
`--cpu-slot` and `--cpu-lock-command CMD...`. The worker then offers one extra device, uuid `cpu`, named
`CPU (N cores)`; it is never in `devices.json` and needs no Vulkan call. The CPU solver runs on several threads
(2026-12-20; bit-identical at any count): by default 75 to 80 % of the machine's processor threads (9 of 12 on a six-core PC with two threads per
core), or fewer when the CPU
queue grants fewer (`with_cpu_lock.sh -c 3` lets the job share the queue with others and caps it at 3). `--cpu-threads
N` (or `"cpu_threads": N` in `agent.json`) passes `--threads N` to every CPU job; `auto` removes it. A solver built
before 2026-12-20 refuses `--threads`, so set a number only once the pinned solver is newer. Behind a CPU queue that
grants cores (`EMFDTD_CPU_CORES_GRANTED`, which `with_cpu_lock.sh` sets on every turn: the `-c` count, or the whole
budget without `-c`), the launcher lowers that `--threads` to the grant once the turn comes (2026-12-29: a solver of
that date took an explicit `--threads` over the grant, so a queue shared by core count ran more threads than it gave
out). Since the user's decision of 2026-12-29 (option A) the solver itself also caps every thread request at the
grant, so on the farm the launcher's lowering is belt and braces, kept for a worker pinned to an older solver. Because
the launcher lowers first, the solver sees `--threads` already at the grant: it prints no `CPU threads:` line and the
run summary reads `CPU threads: 2 of 8 (--threads)`, not the "asked for" form a hand run under a grant shows. A job
cannot set `cpu_threads` itself.
An agent older than this version refuses an `agent.json` with these keys (unknown setting): update the agent first,
then add the keys, then restart it.

**Submit:**

```
emfdtd-farm submit BOARD.json --profile bluetooth --cpu [--device WORKER] ...
emfdtd-farm submit BOARD.json --profile bluetooth --dry-run [--mesh-edges]
```

`--cpu` adds `"cpu": true` to the job; a GPU job's record is exactly what it was before (no new field), so a worker
on an older bundle keeps working and is never offered a CPU job (it does not offer a CPU slot; an older coordinator
drops a `cpu` device as malformed). `--device mac-m1` pins a CPU job to mac-m1's CPU slot and a GPU job to its GPUs:
a pin never crosses. The submit's solver check (`solver_revs`) looks only at devices of the job's own kind.

**Dry-run jobs.** `--dry-run` (it implies `--cpu`) asks a CPU slot for the solver's dry run instead of a solve:
the worker runs `emfdtd INPUT <model flags> --cpu --dry-run --json [--mesh-edges PATH] --project-dir RUN`, with
`PATH` chosen by the worker inside the job folder (`mesh.edges`), never by the submitter, and no checkpoint flags (the
solver refuses them with `--dry-run`). `results` brings back `dry_run.json` (the JSON document, `docs/cli-json.md`),
`run.log` (the notes the solver writes on stderr) and, with `--mesh-edges`, `mesh.edges` (the file
`scripts/crosscheck_copper.py` reads). The submit makes no local dry run for such a job (no estimate, no fingerprint);
`--strict` and `--keep-fields` are refused with `--dry-run`, and `--mesh-edges` needs `--dry-run`.

**Turns, two layers.**
- *On the coordinator:* before offering a CPU job it takes the farm lock `cpu:WORKER` (the same queue as
  `emfdtd-farm lock cpu:WORKER -- ...` users), never the worker's plain gate in `gates.json`, whose GPU turn and
  `max_minutes` cap stay the GPU's. A gate keyed `WORKER:cpu` replaces the farm lock for the CPU slot (and its own
  `max_minutes` caps CPU jobs). The lock is held for the job's limit, plus the time the worker may wait in its own
  CPU queue (it says how long in its hello), plus 10 minutes.
- *On the worker:* a CPU job never runs behind the GPU's `--lock-command`, and a worker in
  `--turn-from-coordinator` mode runs it without a GPU turn. `cpu_lock_command`, if set, wraps the CPU solve (and a
  dry run) in this machine's own CPU queue, for example `scripts/with_cpu_lock.sh -l farm_{job}` on the Mac.
- *The wait does not count against the ceiling.* A small launcher behind the CPU queue prints a marker when the
  queue lets the job start and then becomes the solver; the job's time ceiling counts from that marker. The wait may
  last as long as a GPU lock wait (6 h by default); if the turn never comes the job goes back to the queue
  (`this machine's CPU queue did not let the job start within 6 h`). The watchdog and the coordinator's lease work
  as for any job (the coordinator keeps pinging; the worker's heartbeats keep the lease).
- *Lock order:* the farm lock first (coordinator), then the local queue (worker). Never wrap
  `emfdtd-farm lock cpu:X` inside `with_cpu_lock.sh` on machine X: that is the opposite order and two such
  holders can wait for each other for ever.

**Scheduling.** Each worker's CPU slot runs one job at a time, beside its GPU jobs (a worker can run a GPU job and a
CPU job at once; the worker's status file `agent.status.json` lists both in `jobs` and maps each to its device in
`job_devices`, while `agent status --json` keeps its fixed shape and shows the newest job). Speeds are measured per device as for GPUs; a
CPU slot with no measured speed is judged only against other CPU slots (ten to a hundred times slower than a GPU),
never at a GPU's speed, and the reverse; with none measured, nothing is skipped. The CPU slot reports no memory, so
the memory check does not apply to it. `queue` lists the slot as a device row (`CPU (N cores)`); `queue --json`
gives each device a `kind` (`cpu` or `gpu`; absent from an older coordinator: a GPU) and its own `ceiling_minutes`,
and a job row has `"cpu": true` for a CPU job and `"dry_run": true` for a dry-run job (absent: false). A CPU job waits with
`no online worker offers a CPU slot` when none is online.

**Pause and resume** work as for GPU jobs (the solver checkpoints on the CPU, `docs/checkpoint.md`): a CPU job pauses
at its ceiling and resumes on the same worker's CPU slot (`resume JOB`); a job with `--keep-fields` runs unpausable.

**Which machines add capacity.** A CPU slot on the coordinator's own machine (here mac-m1, the agent run from this
checkout) shares that machine's CPU with everything else on it and its local queue (`with_cpu_lock.sh`): it adds no
capacity, only a way to queue farm CPU jobs there; give it `--cpu-lock-command` with `with_cpu_lock.sh` so it waits
its turn like any heavy local job. The capacity is another machine's CPU (win-egpu: its MSVC solver, no local CPU
queue there unless one is set up).

**Limits.** One CPU slot per worker (one CPU job at a time, on the threads above); no RAM check; a CPU job slows a GPU job on
the same machine and skews the GPU's measured speed (the Mac's GPU lost about 18 % with the CPU busy, docs/PLAN.md); the agent window has no control
for the slot yet (it keeps the settings when it saves); the emfdtd window's Farm tab shows the slot as a device row,
but its "Solved on" line names a worker's last device row (being changed to use the job's `device`), so a CPU job
may be shown with the worker's GPU name (the CPU row is listed first so GPU jobs are named right).

## Task jobs (builds, test suites and scripts from your source tree)

*Built 2026-12-06, not deployed (docs/PLAN.md, GPU farm, "CPU work on the farm", phase 2).* A task job runs a few
commands (argv lists, never a shell) in a copy of the submitter's checkout on a worker's CPU slot and brings back
their log, their exit status and the files the job names. The use it is made for: build and test a tree with
uncommitted edits on the Windows PC (`cmake --build --preset release`, `ctest -L cpu`) while this Mac's CPU does
something else.

**What this changes, plainly.** Every other job is "the pinned solver with validated arguments". A task job is code
from the submitter's tree, run on the worker with the rights of the worker's user: `cmake` runs whatever the tree's
`CMakeLists.txt` says, `python3` runs whatever script it is given, `ctest` runs the tests the tree defines. The
allow-list below limits **which program starts, not what it does**. So task jobs are for devices you own, and all
three of these must be true before one runs (turning any of them on is the user's decision):

1. **The submitter has the `task` grant.** It is in no role's defaults: enrolling a device never gives it. Add it by
   hand to that device's `may` list in the coordinator's `policy.json` (read at every request, no restart):
   `"client:mac": {"may": ["submit", "cancel", "status", "results", "lock", "task"], ...}`. Without it the submit is
   refused (`client:NAME may not task ...`) and the refusal is in `audit.log`.
2. **The worker opted in:** `"task_jobs": true` in its `agent.json` (off by default; it needs `"cpu_slot": true`).
   Only then does its hello say `task`, and the coordinator never offers a task job to a worker that did not say it
   (an older worker never does).
3. **The program is on the worker's own allow-list:** `"task_commands": ["cmake", "ctest", "python3"]`, bare names;
   an empty list is refused. The worker checks every command of every offer itself, whatever the coordinator sent,
   and fails the job with the reason (`'rm' is not on this worker's task_commands (cmake, ctest, python3)`).

**Send one:**

```
emfdtd-farm task [--device WORKER] [--needs msvc,os:windows] [--output PATH ...] [--build NAME [--build-dir DIR]]
                 [--step 'PROGRAM ARGS' ...] [--source DIR] [--exclude PATH ...] [--max-file-mb N]
                 [--label TEXT] [--json] [--wait DEST] [-- PROGRAM ARGS...]
emfdtd-farm task --list-files [--source DIR] [--exclude PATH ...]      # what would be sent; sends nothing
```

Everything after `--` is one command, options and all; `--step` adds one more before it (split into words as a POSIX
shell would, never run by one). Commands run in order in the top folder of the tree and the job stops at the first
that fails (at most 8). `python3` and `python` are always the worker's own Python (the agent's: `python` in `agent.json` when set, see "The agent's
Python"; 3.9 or later; a PATH
`python3` may be missing on Windows or a stub on macOS). With `--wait` the command waits, saves the results in
`DEST/JOB/` and exits with the commands' own exit status (1 for a job that failed or was cancelled). A build and its
tests, for example, on the PC:

```
emfdtd-farm task --device win-egpu --needs msvc --build main \
    --step 'cmake --preset release' --step 'cmake --build --preset release' \
    --output 'build/release/Testing/**' --wait out/farm-tasks -- ctest --preset release -L cpu
```

**What is sent.** The checkout that holds `--source` (default: the current folder): its `HEAD`, every change in the
working tree, and every untracked file git does not ignore (a bare `git diff` would miss new files). Never sent:
anything git ignores; the exclude list, which is always `scripts/antenna/portgap_controls.py`,
`.claude/settings.local.json` and `.claude/worktrees/`, plus the farm folder's `task.json` `{"exclude": [...]}`, plus
`--exclude` (a trailing `/` is a folder, globs allowed; it applies to tracked files too); nested repositories and
submodules (another checkout inside this one); files deleted in the working tree. A single file over 16 MB
(`--max-file-mb`) refuses the whole submit, naming it; so does an archive over the input limit (64 MB). The submit
prints what is sent and what was kept out. It is built in a temporary git index (your index, working tree, branches
and stash are untouched; `git add` writes blob objects into the repository's object store, as any `git add` does) and
sent as one compressed archive of that tree. The job records, and `task.json` in the result repeats: `base` (the
`HEAD` commit), `tree` (git's id of exactly the tree that was sent: `git diff BASE TREE` shows the edits) and
`patch_sha256` (the SHA-256 of `git diff --binary --full-index --no-renames BASE TREE`; the hash of nothing,
`e3b0c442...`, means no local changes). The worker needs no git.

**What comes back.** `task.json` (exit status, the failed command, the commands, the three source hashes, the build,
what the worker offers, the seconds from start to end, the outputs packed, the patterns that matched nothing, what was
refused, and why outputs were dropped if they were), `task.log` (every command's stdout and stderr, at most 16 MB;
`log_truncated` says if it was cut) and the outputs, unpacked into `DEST/JOB/outputs/` with their paths. An output
is a path or glob relative to the top of the tree (a folder brings everything under it); `..`, absolute paths,
drives, colons and backslashes are refused at submit, and a file reached through a link that leads out of the tree
is refused at collection. Outputs over the result limit (256 MB) are dropped with a note; the log still comes back.
**A command that fails is a result, not a failure:** the job is `done`, its row says `the commands exited with N
(see task.log)`, and the log is there to read. The job *fails* only when it cannot run (refused, the source cannot be
unpacked) or reaches its time ceiling; a failed job returns no log (the ceiling's reason quotes its last two lines),
so give a long build a ceiling it fits in.

**Builds keep their build folder.** Without `--build` the job runs in a fresh folder that is removed afterwards. With
`--build NAME` it runs in that build's tree on the worker, `work/builds/NAME/src`, always the same path (CMake records
the source path in its cache and refuses a different one), and the folder `build/` at its top (`--build-dir` names
another) is kept between jobs of that name; this project's presets put their binary folders there
(`binaryDir: ${sourceDir}/build/${presetName}`). The rest of the tree is unpacked fresh for every job and removed
after it, whatever happened (untracked files may be private), and again when the agent reconnects after a crash.
That is the worker's copy: the coordinator keeps the job's source archive, like any job's input, until the job's
record is forgotten (7 days after it ended).
Files whose content did not change since the last job of that build get back their old time stamp (a manifest of
hashes next to the tree), so Ninja or MSBuild rebuilds only what changed: tested with a real CMake and Ninja project,
whose second build through the farm reports `no work to do`. The build folder itself (objects, binaries, generated
files) stays on the worker; one job at a time uses a build's tree. A build tree no job has used for 14 days is
removed when the worker connects (2026-12-29; never one a job holds), and the next job of that build starts clean.

**Where it runs, and its turn.** A task job is a CPU job: it goes only to a CPU slot of a worker with task jobs on,
takes the farm lock `cpu:WORKER` like any CPU job, and runs behind the worker's `cpu_lock_command` (the machine's own
CPU queue) once for all its commands; the time ceiling counts from the moment the commands start, not from the wait.
A worker offers task jobs `os:macos`/`os:windows`/`os:linux`, every program on its `task_commands`, and what its
owner adds in `task_capabilities` (`msvc`, `openems`); nothing is probed. A job needs its `--needs` plus every
command's program; with no online worker that has all of it, the job waits and says why
(`needs cmake, msvc: no online worker that takes task jobs has all of it (mac-m1 lacks msvc)`, or
`no online worker takes task jobs`). `queue` lists what a worker offers on its CPU row (`task jobs: cmake, ...`), and
`queue --json` marks the row `"task": true` with its `capabilities`; a job row has `"task": true` (and `"cpu": true`).
Cancel stops the commands' whole process tree. Task jobs never pause (no checkpoint); they go back to the queue
only as any job does (the worker was lost or reported a worker error, up to 2 attempts), never because a command
failed or the ceiling was reached.

**The worker's settings** (`agent.json`, or `agent configure --task-jobs --task-commands LIST [--task-capabilities
LIST] [--task-wrapper "CMD"]`, or `worker --task-jobs --task-commands LIST ...`): `task_jobs`, `task_commands`,
`task_capabilities`, `task_wrapper` (a command put in front of the commands, the owner's and never a job's; on the PC
one that enters the MSVC developer shell and runs what follows it, docs/farm-setup.md 6c) and `task_env` (variables
set for the commands, e.g. a `PATH` with Homebrew for an agent started at login; no flag sets it, and `agent
configure --task-jobs ...` keeps the saved one). The commands get the solver's
scrubbed environment (no tokens or credentials), then `task_env`; on Windows also `NoDefaultCurrentDirectoryInExePath`,
and a program that resolves inside the job's tree is refused, so a `cmake.exe` in the tree is never the one that
runs. An agent older than this version refuses an `agent.json` with these keys; the agent window keeps them when it
saves but has no control for them.

**Limits of this version.** Not run on Windows yet (the wrapper, `cmd.exe` quoting and the developer shell are
written to the documented commands and tested only on macOS); links in the source are not supported (the job is
refused); one command list per job, no shell features (pipes, `&&`); the farm does not order jobs: send a build's
jobs one after the other, or as `--step`s of one job.

## Pausing and resuming

A worker that says `features: ["checkpoint"]` in its hello (this version and later, and only if its solver's usage text names `--checkpoint-dir`: the worker reads it when it connects, so an `emfdtd` built before checkpoints existed is not offered them) runs every job with the solver's checkpoints on (`docs/checkpoint.md`), so a job that is stopped can continue instead of starting over. **A checkpoint lives only on the worker that wrote it and resumes only there, on the same GPU, driver and binary.** Nothing moves between machines. An older worker that says nothing keeps the old behavior: no checkpoint flags are sent to it, and a job at its ceiling fails as before.

**What is saved where.** Each job gets a folder under the worker's work folder (`jobs/JOBID/`) with `in/` (the snapshot), `run/` (the results folder) and `ckpt/` (the solver's two checkpoint generations, `ckpt.a` and `ckpt.b`, written every 5 minutes by default; `serve --checkpoint-every SECONDS` changes it, clamped to 10 s to 1 h on the worker). `checkpoint.json` records the newest step; it is what the worker lists in its hello. A checkpoint is about 28 bytes per cell per generation (the 20 M cell board: about 0.55 GB each). The folder of a finished, failed or cancelled job is removed. The folder of a paused job is kept for 7 days (the worker's retention time, checked at every connect), then removed; the job is then `failed` with the reason `paused at step N, but WORKER no longer has its checkpoint (kept for 7 days); submit the job again`.

**The ceiling is now per run segment, not per job.** At the worker's time ceiling the worker no longer kills the solver: it writes `ckpt/stop`, waits up to 60 s for the solver to write a checkpoint and exit (status 75), and reports the job **paused** at that step (a solver that does not leave in time is killed and the job fails as before). A 65 minute job on a worker with a 45 minute ceiling therefore pauses once and finishes after a resume. The coordinator never raises a worker's ceiling.

```
paused at step 91200 on mac-m1 (ceiling reached); resume with: emfdtd-farm resume JOBID [--max-minutes N]
```

- `emfdtd-farm resume JOB [--max-minutes N]` (the submitter, with the same grant as cancel) queues the job again, **pinned to the worker and GPU that hold the checkpoint**, and the solver continues with `--resume`. `N` shortens this run's ceiling; more than the worker allows is refused (`mac-m1 allows at most 120 minutes per run: resume with --max-minutes 120 or less`). Resuming does not count as a failed attempt. A resume after the ceiling is never automatic: the owner decides.
- `emfdtd-farm restart JOB` drops the checkpoint (the worker deletes the folder) and starts the job again from step 0 on any worker. `cancel` also removes it.
- **After a lost connection, a restart of the coordinator or of the agent** a job that has a checkpoint is not sent to another worker. It waits for the worker that holds it (`waiting for mac-m1 to come back (it holds the checkpoint at step 91200); starts again from step 0 on any worker after 60 min`) and continues automatically when that worker is back, because the worker lists its checkpoints at every connect. If the worker does not return within the waiting time (`serve --hold-minutes N`, default 60; 0 = never wait) or comes back without the checkpoint, the job starts again from step 0 on any worker (`gave up waiting for mac-m1's checkpoint after 60 min; starting from step 0`). A job that never wrote a checkpoint is requeued at once, as before.
- **`agent stop` signals only its own solver (2026-12-29).** A solver a killed worker left behind is stopped only while it is still that process: the worker records each solver's start time beside its pid in the status file (`solver_starts`), and `agent stop` compares it first, so a pid the system has given to another program since is left alone. A status file from an older worker has no times; then the process's command line must name the work folder. A listed solver it leaves alone is named, with why (`solver pid N was not stopped: its start time could not be read ...; check it by hand`), in the text, in `solvers_left` with `--json` and in the window; the stop itself still exits 0 (the agent is gone). `agent stop` looks only at the status file of the worker its own agent started (its token): with no agent of its own running, or a status file a worker started by hand in a terminal wrote last, it touches neither the file nor any solver listed there.
- **`agent stop` and a worker's SIGTERM** are polite: the worker first tells the coordinator its GPUs are out (so the paused job is not offered back to it), asks the solver for a checkpoint and waits for it (up to 75 s; a second signal kills at once). The job shows `paused at step N (the worker stopped); it resumes when WORKER is back` and continues when the agent starts again. This does not count as a failed attempt. `agent stop` now waits up to 90 s by default for that.
- **A job offered again while its run is ending (2026-12-29).** Two runs of one job never overlap on a worker. A
  run can still be ending when the same job is offered again: an eGPU solve whose session dropped gets its grace
  (`checkpoint_wait_s`, 60 s) to write its checkpoint and close the card, the worker reconnects after about a
  second, and its hello leaves the job out (it is still running), so the coordinator offers it afresh, often to
  the same worker. The new run accepts the offer, shows `waiting for an earlier run of this job on this worker to
  end` and starts only when that run's cleanup is over; it waits at most 10 s plus the grace plus 15 s (85 s by
  default). It does not refuse instead: a refusal costs the job one of its two attempts, and the coordinator would
  offer the job straight back to the same device. A run takes a job only when no earlier run of it is ending, no
  run or hold still holds it, and no process of it is alive. If that is still not so at the bound, the new run
  fails with retry and the job loses that attempt. A cancel that comes while the new run waits ends it as soon as
  the earlier run has ended, and only then says "stopped". A run's cleanup removes only what it still holds (the
  job's solver, checkpoint folder, status entry, cancel mark and folder), and it finishes even if the run is
  cancelled again meanwhile (a second session end or coordinator restart); a gentle stop's kill timer acts only
  on the run it was armed for. A worker that begins to stop while a run waits does not start it.
  **A process that outlives SIGKILL** (still alive 10 s after the kill, plus the eGPU's grace: stuck in the
  kernel, as on a wedged card) keeps its job held: its folder is kept, nothing says "stopped", no later run of
  the job starts (each offer waits to the bound and fails with retry, so a job offered twice meanwhile fails),
  and its device is kept out. A GPU is reported not ok (a heartbeat first) and refuses other jobs, naming the
  process, until it exits; an eGPU is also stood down as after a second failed open (`STOOD DOWN: a process of
  job ... (pid N) was still alive ...`), so a person re-enables it with `agent configure --enable-device`. A CPU
  slot's job is only held. A reconnect's hello sends such a GPU not ok too. So does it, and every heartbeat, from a session's end until each of its runs' cleanup on a GPU is over, before any process has been declared stuck (since 2026-12-30: a reconnect inside a dropped run's reap offered its GPU as ok, and the coordinator places jobs right after a hello; the GPU is kept out from the session's end, since a cancelled solve unwinds only when its solver's output closes, seconds later for an eGPU solver writing its checkpoint); a heartbeat names the GPU again once that cleanup is over. When the process exits, the hold drops
  the job's folder and state as the cleanup would have, says "stopped" if the job was cancelled (so the
  coordinator frees the device), and a GPU is offered again, unless the worker is stopping. Before 2026-12-29 the new run started at once: it emptied the job folder while
  the old solver was writing its checkpoint, the two solvers ran together, and the old run's cleanup then dropped
  the new run's entries and, with nothing to keep, its folder, so a cancel, the watchdog and a graceful stop could
  no longer reach the new solver (`plugin/tests/features/farm_job_overlap.feature`).
- The GPU turn of a paused job is given back exactly like the turn of a finished job (the coordinator-held turn after the worker confirms the solver is gone; the lock command ends with the solver).
- **Disk.** `agent doctor` now wants 2 GiB free for work plus 2 GiB for a job's checkpoint (2 x 1 GiB, because the size of the biggest job is not known). `queue --json` shows `checkpoint_step` for a job that has one; a paused job's reason says how to resume it. Since 2026-12-29 `agent doctor`'s `workdir` figure is 2 GiB plus the worker's own input limit, its result limit and 2 GiB for a checkpoint (4.31 GiB with the defaults). The worker does not check its disk before a job (planned separately; out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md): the solver's own check (`disk_space_check`, docs/checkpoint.md) refuses a run its disk cannot hold, and the job fails with that reason. Since 2026-12-29 that refusal is exit status 73 with a marker line per volume (`emfdtd disk-refused: need_bytes=N free_bytes=M`, docs/cli-json.md, "disk"), but today's worker treats 73 like any exit 1 (holding the job until the disk has room is planned separately, in the design above). The 7-day retention of a paused job's folder is unchanged: the folder is what a resume needs, so the worker never removes it for space; `restart` or `cancel` frees it.
- **A refused checkpoint (2026-12-29).** The solver refuses a checkpoint it cannot use (`docs/checkpoint.md`) with exit status 65 and a line `emfdtd: checkpoint refused: ...`; only that makes the job start again from step 0. Only a checkpoint that does not fit the run is refused (its format, version, grid, ports, CPML, precision or length): a device fault while the state goes back in (a lost GPU, `VK_ERROR_DEVICE_LOST`; a TinyGPU helper that timed out or would not open) is exit 1 with its own words, never a restart from step 0: an eGPU that would not open goes through the wedge check, back to the queue held for that worker, which keeps the job's folder and so its checkpoint for the next try, only while the job has an attempt left (MAX_ATTEMPTS, 2): after a lost worker its held resume is already the second attempt, and a second failed open in a row (the stand-down) is too, so either fails the job and drops its checkpoint; any other failure of a resumed run (a lost GPU, exit 1; a full disk, exit 73 since 2026-12-29, which today's worker treats like exit 1) fails the job and drops its checkpoint, as before (since 2026-12-30 not on an eGPU past the card's open: that is a lost card, and the job pauses at its checkpoint, "An eGPU lost while open") (keeping it needs a farm outcome that does not exist yet, planned separately). Before, the worker took any failure whose last three lines held the word "checkpoint" for a refusal, which the solver's own `resuming from the checkpoint` line and a disk refusal (`checkpoints 3 x ...`) both did. A solver built before this refuses with exit 1: the worker still recognises its `no checkpoint can be resumed in` line; its refusals from inside the restore (another grid, CPML or format) then fail the job, and `restart JOB` starts it again. The coordinator tells a worker to delete a checkpoint it gave up (a refused one, a hold that ran out, one a reconnecting worker no longer lists, the owner's `restart`) before it offers the job again (since 2026-12-29): the job is often offered at once to the same worker, which applies a discard that arrives during a run when that run ends, so a discard sent after the offer deleted the checkpoint of the new run's own pause; a worker also drops a discard still pending for a job when a new offer of it starts.

Not covered: moving a checkpoint to another machine or device, jobs with animation views (those are not farmed), sweeps (each point is its own job and pauses on its own).

## Memory pressure

The user's rule (2026-12-22, after this Mac's WindowServer was killed by its watchdog while heavy jobs of
several projects ran, `docs/lessons.md` 53): heavy work steps aside when the machine's memory is pressed. The
level is the operating system's own, read in `hostmem.py` (`pressure()`): macOS `kern.memorystatus_vm_pressure_level`
(normal, warn, critical), Windows the low-memory resource notification (low counts as critical; Windows has no
warn), Linux none yet. `memguard.py` watches it: on macOS through the public libdispatch memory-pressure events, with a read of
the level every 2 s behind them (macOS does not deliver these events to every listener: see below; the user chose
the read, 2026-12-24), on Windows a thread waiting on the low-memory notification, elsewhere a sample every 5 s of
the available memory (critical under 0.5 GiB). A worker also acts on the level each heartbeat reads when it differs
from the last one it acted on, so a missed event costs at most one heartbeat there.

- **Warn.** The worker tells the coordinator at once (an extra heartbeat; every heartbeat carries `host.pressure`)
  and is offered no new job; its running jobs go on. `queue` says why: `memory pressure warn on mac-m1: a worker
  takes no new job until its level is normal again`.
- **Critical.** Every running solver that writes checkpoints gets its `ckpt/stop` file, saves one, exits, and the job
  is reported paused with the reason `memory` (killed if it has not left within the checkpoint wait plus 15 s). It is
  held on that worker, does not count as a failed attempt, and resumes there by itself once the worker reports
  normal again: `paused at step 5000 (memory pressure on mac-m1); it resumes there when the level is normal again,
  or from step 0 elsewhere after 1 h` (`serve --hold-minutes`; the hold does not run out while that worker is
  online and still under pressure. A coordinator restart gives every timed hold the hour again from the
  restart: the workers have not reconnected yet, and a restart never costs a checkpoint). A solver with no checkpoint to pause at, one that does not leave in time, and
  one that starts while the worker is already at critical are killed and their jobs queued again
  (`stopped at critical memory pressure on this worker (no checkpoint to pause at); queued again`); none of these
  counts as a failed attempt. A worker under pressure is never offered a job, a resume included.
- **`emfdtd-farm guard [--wait] [--min-available-gib G] [--grace S] -- COMMAND...`** runs any local command under the
  same rule: refused at warn or critical (exit 3; `--wait` waits for normal instead), its whole process group asked
  to stop at critical (SIGTERM: a solver checkpoints and exits 75; CTRL_BREAK on Windows) and killed after
  `--grace` seconds (default 60); the guard then exits 76. `emfdtd-farm guard jobs --per-job-gib G` prints how many
  jobs of that peak fit the available memory, at most the CPUs. `emfdtd-farm lock ... -- COMMAND` refuses at warn
  or critical before it asks for the turn (exit 3), and inside the turn its command runs under the guard's stop at
  critical only (`--stop-only`), so a turn is never held waiting for memory. `scripts/check.sh` waits for normal
  before each heavy phase queues, runs it under the guard, and sizes the compiles (1.0 GiB each) and clang-tidy
  (0.75 GiB each, `scripts/tidy.sh`) from the memory available (`scripts/guard.py`: the same guard on the system
  Python; peaks measured 2026-12-22 under ASan and UBSan: 0.85 GiB for the heaviest compile, 0.73 GiB for
  clang-tidy).

`EMFDTD_MEMORY_PRESSURE=normal|warn|critical` replaces the system's level for that process and its children (the
plugin tests pin it to normal; it also tries the rule by hand, for example a worker started with `warn`).

**Tested on this Mac with simulated pressure (2026-12-23/24, five simulations run by the user: a 1 s critical
and a 1 s warn, then three 30 s warns held with `sudo memory_pressure -S -l warn -s 30`; without `-s` the tool resets
after 1 s; the simulated critical also stopped another session's GPU run, so tell the other sessions first).**
**Then tested end to end, PASS "real warn; simulated critical" (2026-12-24, a frozen rule with a throwaway farm: one
coordinator, one worker, three solver jobs (one of them the uninterrupted reference) and a solve under `guard`).**
Real pressure (macOS's own allocator, `memory_pressure -l warn` without `-S`) reached warn four times over two runs; job2 stayed queued with the memory reason
and started only at normal. Real allocation never reached critical on this 16 GiB M1 in 600 s (the kernel compresses
and swaps instead), so the critical was simulated for 60 s, as the user chose: the worker and the guard had it within
0.1 s (by the simulated event; a real critical should be expected within about 2 s, see below), the running job checkpointed and went back to queued (`memory pressure critical on WORKER: it resumes there
from step N ...`, no attempt counted), the guarded solve checkpointed and the guard exited 76; at normal both resumed
by themselves and finished, and both S11 files (and the mesh) are byte-identical to the same solves run without a
stop. Every real level change arrived through the 2 s read, none through the dispatch event (worst 1.6 s), which is
why the read is there. In the two held warns that had a 300 MB listener, it got
the dispatch event within 0.15 s both times; a small listener got none in two of the three held warns, although the
sysctl level changed. No broadcast signal for memory exists: Darwin notify names and the kernel event socket
stayed silent, although both demonstrably received other posts. So the 2 s read is what makes the guard's
reaction certain; the event only makes it faster. The first build also had a crash: a source armed in a test
process outlived its ctypes handler, and the next real event segfaulted pytest (`docs/lessons.md` 54). Now every
source shares one handler that is never freed and finds its watch by a token, `stop()` cancels the source, no
source is armed while `EMFDTD_MEMORY_PRESSURE` fixes the level, and the plugin tests fail if one is. A process with
five stopped and collected watches then survived a real event. The scenarios
(`plugin/tests/features/farm_memory_pressure.feature`) feed the levels in. Not covered yet: task jobs (builds on another machine) are not stopped at critical; Linux has no
level (PSI is the candidate); the Windows paths (the notification, CTRL_BREAK) are written but not yet run on the
PC. The window's
own rule (warn, then pause at a checkpoint) is in `docs/ux.md`.

## Before a job runs: the submitter's dry run and the worker's model check

**The submitter (its own CPU).** `submit` already asks the local solver for a dry run (`--cpu --dry-run --json`,
for the estimate below). It now also prints that dry run's notes on stderr, the ones `--strict` refuses marked `!`,
and warns when the local solver is not the current clean build (`warning: the dry run's solver is not the current
clean build: ...`: a dirty build always, a stale one where this checkout can tell). `--strict` refuses the job,
sending nothing, when there is such a finding or such a solver. The findings it refuses are one list,
`STRICT` in `plugin/src/emfdtd_plugin/farm/preflight.py`: a body that covers no cell, copper of two nets the grid
joins, a via that lands on another net, `CHECK bridge`, `CHECK break`, `CHECK floating`, `WARNING: CHECK layout
break`, a port whose terminals are joined by copper, a fitted part none of whose strips reaches both pads (open in
the model), a driven port none of whose strips reaches the copper at both ends (`WARNING: CHECK port strips: ...
none of its`: it drives only its own gap; 2026-12-25), a part or port whose gap copper shorts it or touches
another conductor (`WARNING: CHECK part strips: ... is shorted in the model`, `... touches another conductor in the
model`; 2026-12-26), and slab copper asked for on a layer with no thickness (`WARNING: copper layer ... has no thickness`:
the run would be the sheet model under another name, docs/lessons.md 45). Not on it: `WARNING: CHECK antenna not in the model`
(every board fed through a connector gets it, since the connector stands across the port), `CHECK not done`, and
refinement notes. The list is tested on the real solver's dry runs of two generic boards
(`plugin/tests/data/`). `--strict` needs the dry run, so it refuses `--no-estimate`. stdout is unchanged (a job id
per line; with `--json` one document, which now also has `notes` and `strict`).

**The fingerprint.** A single job (not a sweep, whose points each have their own grid; not one sent with
`--allow-old-solver` or `--no-estimate`) carries the dry run's model: the cell counts, the time step and every grid
line (job field `fingerprint`, about 6 KB for a 7 M cell grid). The coordinator passes it only to a worker that
says `features: ["fingerprint"]` in its hello; an older worker gets the job without it (it would refuse a field it
does not know).

**The worker (no extra preparation).** A worker does not run a dry run of its own: a model's preparation is CPU
work but long (230 s of a 737 s job on the Windows box), and a worker whose GPU turn the coordinator holds would
hold it through a second preparation. It reads the real run instead. The solver prints `grid NX x NY x NZ ...
time step T ps` once the model is made, then writes the run's `mesh.json` and prints `results: DIR`, and only then
solves. The worker compares the grid line with the fingerprint (cell counts exactly, the time step to the printed
3 digits) and the mesh report line by line (to 0.15 um: the report rounds to 0.1 um and two builds may round a
line either way). A difference stops the solver at once and fails the job, not to be retried, with the reason:
`the model here differs from the submitter's dry run: grid 250 x 135 x 55 (submitter) against 250 x 135 x 56
(here)`, or the first line that differs. A run that matches gets a line in its `run.log` saying what was compared;
one whose solver printed no grid line is not failed and its `run.log` says `not compared`. What it catches: a
worker's solver that builds a different model from the submitter's (another build, settings it does not know, a
different snapshot reader). What it does not: a difference in the solve itself (the kernels, the stop rule): that
is what `Is the solver the right build?` below is for.

## Jobs that would not fit

Every worker has a longest-job ceiling (its agent's `--max-minutes`, lowered further by the coordinator's policy and gates). A job that outruns it is killed and fails, and the time already spent is lost: there is no checkpoint to resume from. To avoid that, `submit` sizes the job first and the scheduler places it only where it fits.

- **The estimate.** (The same dry run gives the notes and the fingerprint: "Before a job runs" above.) `submit` runs the local solver's dry run on the CPU (`emfdtd --cpu --dry-run --json`, in a scratch folder of its own, no GPU turn) for the cell count and the number of steps the solver expects (`src/sim/ring_down.hpp`), and sends `estimate: {cells, steps}` with the job. A sweep uses its first point. `--no-estimate` skips the dry run; if the dry run cannot run, the job goes without an estimate (a note on stderr) and is placed as before.
- **The ceilings.** A worker tells the coordinator its own ceiling when it connects; the coordinator takes the smallest of that, the policy's `max_minutes` for the worker and a gate's cap. An older worker that does not say is judged by the last two and, after its first time-limit failure, by the limit it hit.
- **Placement.** Expected seconds on a device are cells x steps / measured speed x 1.25. A device is skipped when that exceeds its worker's ceiling; a device with no measured speed is judged at the slowest speed measured anywhere among devices of its kind, GPU or CPU slot (if none is measured, nothing is skipped).
- **Memory of a job without an estimate (2026-12-29).** A solve sent without the dry run's host figure (`--no-estimate`, a dry run that could not run) is counted as needing 2 GiB of host memory (`serve --assume-host-gib N`; 0 counts nothing, the old rule) until a report after its first step line shows what it took, like one with an estimate. So it waits instead of joining a worker without that much room, and a second one waits while the first sets up: `no memory estimate: counted as 2.0 GiB of host memory (send it with an estimate, no --no-estimate, so the farm knows its real need); box has about 1.0 GiB available, of which a job may use 90%`. A worker that does not report its RAM (an agent from before 2026-12-13) still takes it; a dry run and a task job are not counted. Before, such a job was placed as if it needed nothing.
- **Soonest finish (2026-12-05).** Among the devices a job with an estimate may use (its kind, pin or checkpoint, sweep class, memory, ceiling, solver), it goes to the idle one where it would finish soonest, and it waits instead when a busy one would free up and still finish it sooner: a busy device is free at its running job's start plus that job's expected seconds there; a running job with no estimate, or one that has outrun its estimate, is counted on to free its device at its worker's time ceiling at the latest, and not at all when the worker states none. So a small check takes the idle Radeon while the RTX is busy for an hour (`on win-egpu (Radeon Pro 555X): finishes soonest, in about 1 min (a faster device is busy for longer)`), and a large job waits for the RTX that frees in 5 minutes rather than take the Radeon for 50 (`waiting for win-egpu (RTX 4060 Ti), which frees in about 5 min and finishes it sooner than win-egpu (Radeon Pro 555X) would, in about 50 min`). A job without an estimate takes the fastest idle device, unless a device it may use (busy or not) is more than `serve --max-slowdown` times faster (default 4; 0 turns the rule off): it then waits for that one, with the reason (`no estimate: waiting for win-egpu (NVIDIA GeForce RTX 4060 Ti) rather than take win-egpu (Radeon Pro 555X), 9 times slower; send it with an estimate (no --no-estimate, and a local dry run that works) so the farm can weigh the two, or pin it with --device win-egpu:Radeon`). A pin, a checkpoint or a slow device that is the only one online still places it; a dry run and a task job are not held (Mcells/s says nothing about their time). 2026-12-06: the READY coupon runs went unpinned with `--no-estimate`, one landed on the Radeon and seven larger ones would have whenever it was idle while the RTX was busy (`docs/lessons.md` 40). A job held by its checkpoint never moves.
- **Sanity checks and control boxes:** send them **without** `--device` and **with** the estimate (the default; not `--no-estimate`), so the farm can place them on whatever is idle and run them as quick checks (below). A series whose results must be compared on one kind of device stays on one class: a `--sweep` does that by itself (all its points run on one device class), otherwise pin it with `--device`. (There is no `--group` flag on `submit`; the device-class rule applies to the points of one sweep.)
- **Waiting.** A job that fits nowhere right now stays queued and says why in `queue`: `waiting for mac-m1 (busy)`, or `needs about 49 min; the online workers allow 45 (win-egpu) and 45 (mac-m1)` when every online ceiling is too low (raise one with `emfdtd-farm agent configure --max-minutes N` on that machine, or connect a worker that allows more; the reason updates by itself).
- **Pinning.** `submit --device mac-m1` (or `mac-m1:Apple`, a GPU whose name contains the text) sends the job only there; it waits for that worker if it is busy or away (`waiting for mac-m1 (not connected)`) and the submission is refused if no enrolled worker has that name.
- **When a job still hits a ceiling** its reason reads `over the time limit of 45.0 minutes on win-egpu (its ceiling). Raise the ceiling on that machine (emfdtd-farm agent configure --max-minutes N) or send the job to a faster/longer-allowed worker with --device.`

The estimate and the pin are hints for the scheduler: the coordinator removes them from the job it hands to the worker, and the worker enforces its own ceilings whatever a submitter says.

## Restarting the coordinator

**Start it so that it outlives your login session** (`nohup emfdtd-farm serve ... > LOG 2>&1 < /dev/null &`, or as a
managed agent): one started from a terminal ends with the session. On 2026-12-22 WindowServer's watchdog logged the
Mac out, the coordinator went with it, every worker's session ended, and the PC killed the solve it was running (a
worker never leaves an orphan solver); after the restart the coordinator requeued it, from step 0 because it had not
reached a checkpoint (`docs/lessons.md` 53).

Stop it with Ctrl-C or SIGTERM (`kill PID`): it gives back any GPU turn it is holding and closes its ports before it
exits, so a stop never leaves a lock held. Do not kill it with SIGKILL while a turn is held: the lock's hold command
would be left running until its time limit. `gates.json` is read again before every dispatch, so adding or changing a
gate applies to the next job without a restart; a `gates.json` that is broken at that moment is ignored and the last
good one stays in force (a broken one at start-up stops the coordinator with a message).

## Fairness and sharing

**Quick checks first (2026-12-05).** Within one person's share, a queued job expected to need at most 15 minutes on
the fastest device it may use (a dry-run job always counts) goes ahead of that person's longer jobs; otherwise jobs
keep the order they were sent in. A longer job that has waited more than 2 hours keeps its place, so quick checks
cannot starve it. `queue` shows it in the job's reason: `quick check: ahead of 2 longer jobs`. Both are coordinator
settings: `serve --quick-minutes N` (default 15; 0 turns it off) and `serve --long-wait-minutes N` (default 120).
`serve --max-slowdown K` (default 4; 0 off) is the third placement setting, for jobs without an estimate (above).
Nothing in the protocol changed: only the coordinator decides.

Several people can share a coordinator. Jobs are served round-robin by how many each person has already had
started, so one person's long sweep does not starve everyone else. Each device runs one job at a time and the
device is chosen by the job's estimate (see "Soonest finish" under "Jobs that would not fit"): the idle device where
it finishes soonest, or a wait for a busy faster one that would still finish it sooner, counting the jobs already
waiting for it. A job without an estimate takes the fastest idle device (speed is measured from completed
jobs; a device with no measurement yet ranks after measured ones but still gets a job when it is the only one idle,
which is how a new worker records its first speed; equal speeds go by worker name), and waits only when a device
it may use is more than `serve --max-slowdown` times faster than that one (default 4; 0 gives the old rule). There
is no switch to turn soonest-finish off. A
never-measured device is judged at the slowest measured speed of its kind, so run one short pinned job on a new GPU
first; a job that still waits for its turn (a coordinator-held turn or the worker's CPU queue) counts as started, so
the time its device frees is then optimistic. On a worker that shares its GPU with
other tools, wrap the solver in your own lock with `--lock-command`, for example
`--lock-command /path/to/with_gpu_lock.sh nice -n 10`.

## Limits of this version

- The queue is saved (`jobs.json` in the farm folder, on every state change) and comes back when the coordinator
  starts again: waiting jobs stay queued, finished jobs and their results are still listed, and a job that was
  running is queued again with that attempt counted (its worker's watchdog killed the solver), or fails with "gave
  up" if it had used its attempts. Fair-share counters start again from zero, and progress text is not kept.
- Machine-wide Windows service or launchd installation is not provided; run the coordinator and workers in a
  terminal or under your own service manager. A Windows worker needs Python installed by you.
- The window's Farm tab runs on macOS and Linux; the Windows build of the window has no Farm tab yet (use the command line).
- The model is prepared on the worker while it holds the GPU turn (for a large board that is about a third of the time); preparing it first is designed but not built (docs/PLAN.md, "prepare before the turn").
- The coordinator does not check that a job's memory estimate fits the chosen GPU; a job that does not fit fails
  on the worker with the solver's own message.
- Discovery is manual (host and port); there is no mDNS.
- Different GPUs and drivers give slightly different floating-point results. Compare runs from the same kind of
  device, or check a known case on each new device first. Measured so far: a small patch antenna agrees with the
  solver's CPU reference to 4e-8 on an RTX 4060 Ti, and the TI reference board (118,000 steps) agrees between that
  RTX and an Apple M1 Pro GPU to 4e-7 in S11 (the same resonance to four digits); MoltenVK and KosmicKrisp agree to
  3e-8.

## Is the solver the right build?

A worker runs whatever solver binary its `agent.json` points at, and that binary does not update itself. A worker
started with `--from-agent` (the agent) reads the solver path in `agent.json` again at each heartbeat while it has no
job (since 2026-12-02): when it names another binary that reports a build, the worker uses it and reconnects, and its
hello reports the new build, as a restart would. It keeps the old binary while it holds a paused job's checkpoint
(a checkpoint resumes only on the binary that wrote it), and a named binary that reports no build is asked once per
version of the file; both are said in `agent status` (`last_error`). So after a solver commit, pointing `agent.json` at
the new build is enough; a change of the farm's own code (the agent bundle) still needs a restart. A result also
carries `mesh.json` (the solver's mesh report, docs/cli-json.md) when the solver writes one. Every
build records the git commit it came from: `emfdtd --build-info` prints `rev=<12 hex> dirty=<0|1>` (dirty: tracked
files under `src apps data shaders cmake CMakeLists.txt VERSION` differed from the commit; since 2026-12-29 a second line,
`exits=65,73,75,77`, names the exit statuses a worker may act on; the worker reads both lines, and offers an eGPU only when the second lists 77, the card guard's STOP: "A card guard stop" under "An eGPU on a Mac"), and each run's
`summary.txt` has a `solver build:` line, so a result says which solver made it. A solver is **current** when it was
built from the last commit that changed those paths, or a later one (`scripts/solver_rev_check.py` works that out
with `git log` and `git merge-base --is-ancestor`). It is checked in these places:

| Where | What it asserts |
|---|---|
| `scripts/check.sh` (also `--fast`) | `build/ci` and `build/release` are current (dirty allowed: uncommitted edits being tested); the agent's pinned solver is current and clean, or the whole check fails with the command that fixes it |
| `emfdtd-farm agent doctor` | the solver reports a build (an older binary without `--build-info` fails the check); a dirty one passes with a warning. The worker has no checkout, so it cannot judge currency |
| the worker's hello | each device carries `solver_rev` and `solver_dirty`; `emfdtd-farm queue` shows `solver REV`, `(dirty)` or `unknown` |
| `emfdtd-farm submit` | a job pinned (`--device`) to a device whose solver is stale, dirty or does not report is refused with the reason, unless `--allow-old-solver` (for reproducing an old result on purpose). An unpinned job warns once per excluded device (`win-egpu's solver abc123 is stale: this job will not run there`), is refused when no online device is current, and otherwise carries the job field `solver_revs` (the revisions of the online devices whose solver is current and clean, at most 16): the scheduler offers it only to a device reporting one of them, and the queue reason then reads `waiting for a device whose solver is one of: ...`. A device whose solver was updated after the submit needs the job submitted again. `--allow-old-solver` sends no `solver_revs`. Skipped (no check, no hint) when the submitting machine has no checkout or git, or the status call fails. A coordinator or job without `solver_revs` behaves as before |
| the agent bundle | `scripts/package_farm_agent.sh` writes `BUNDLE_INFO` (`rev=<12 hex> dirty=<0|1>`, dirty: tracked changes under `plugin/` or the farm docs) into the bundle root and its own check fails when it is missing or malformed. The worker reports it as `agent_rev` and `agent_dirty` in its hello (`source` when run from a checkout, no bundle; an older worker sends nothing); `queue` prints `agent REV`, `agent source` or `agent unknown`; `submit` warns (never refuses) for each online worker whose bundle is older than the last commit that touched `plugin/src/emfdtd_plugin/farm`, or that does not report one (`agent bundle unknown (older than build reporting): update it`) |

To update a solver after a solver commit: build it from a clean tree (`cmake --build --preset release`), **install** it
to a **new** prefix named by its revision (`cmake --install build/release --prefix out/antennas/rel/emfdtd_<rev>`)
and point the agent at `<prefix>/bin/emfdtd` with `agent configure --solver NEW_PATH`. A bare copy of the binary is
not enough: it reads data and shaders from the build tree it was configured in (`core::resourceDir` prefers
`<bin>/../share/emfdtd`, else that baked-in path), so deleting that tree breaks it and rebuilding it changes its
shaders under it (lesson 55). `out/antennas/share/emfdtd/` holds deliberately empty folders so the old flat copies in
`out/antennas/bin/` refuse to start instead. An idle worker reads `agent.json` at each heartbeat, sees another file, checks that it
reports a build, and reconnects; `queue` then shows the new revision, with no restart (it keeps the old binary while
it holds a paused job's checkpoint). **Do not copy over the pinned path:** the worker compares paths, so it does not
switch, and keeps advertising the old build while a new job would run the new file, until it reconnects
(2026-12-10). A worker notices a replaced file by its modification time and size only once per job. After a change to the farm
code itself (new device facts, new job fields) restart the coordinator as well (`kill PID`, then `serve --listen ADDRESS
--port 7420` again, see "Restarting the coordinator"): a coordinator started before the change does not know the new
fields (a worker's solver then shows as `unknown` in `queue` although it reports a build). A worker's bundle is
updated like its solver (`farm-setup.md`, section 10); the PC needs both, because the bundle's `worker.py` is what
reports the build.

## Troubleshooting

- *cannot enable: this Python has no TLS 1.3*: use a newer Python (see Requirements).
- *the coordinator's fingerprint is ..., not the one you gave*: stop; the address you reached is not your
  coordinator, or the fingerprint was mistyped.
- A worker that cannot connect keeps retrying with growing pauses (1 s up to 30 s, each shortened at random by up to 20 %)
  and writes one line per try in its log (`cannot reach the coordinator HOST:PORT: ...; next try in N s`).
- macOS, an agent started at login: `OSError: [Errno 65] No route to host` while a start from a Terminal works means the
  Python that runs the agent lacks the Local Network permission ("macOS: the Local Network permission" above).
- *does not exist / not allowed* on submit: the setting is unknown to the worker's solver, `expert`-tier or
  denied; list settings with `emfdtd --list-settings`.
- Windows prompts for a firewall rule the first time the coordinator listens: allow it for the private network
  only.
