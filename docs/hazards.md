# Hazards: the eGPU card and the farm

One table of what can go wrong with the TinyGPU eGPU and the GPU farm, the safeguard against each, and how far
each safeguard is trusted. Written 2026-12-29; it gathers what docs/tinygpu.md, docs/farm.md and docs/lessons.md
already say, and links to them instead of restating them. Status:
- **built** means merged and covered by a scenario;
- **measured** means seen on our hardware;
- **read** means taken from documentation or source;
- **inferred** means reasoned, not shown;
- **open** means the safeguard is not merged yet (a branch or a design note).

A card session or farm change that accepts a hazard names its ID. "Accepted by" quotes only what the user said;
this table adds no new gate.

## Safe states

- **Card:** no emfdtd holds the TinyGPU lock, no helper is running, and the enclosure is switched off.
  - Check that nothing is running: `pgrep -f tinygpu_helper` prints nothing.
  - Check that the box is off: `emfdtd --list-devices --backend tinygpu` lists no card.
  - Idle with a resident GSP (the Blackwell switch) is NOT the safe state: see H4.
- **Farm:** no job is running, paused or held, no lock is held, and the coordinator was stopped with SIGTERM. A
  SIGTERM gives back any GPU turn it holds (docs/farm.md, "Restarting the coordinator").
  - Check: `emfdtd_farm.py queue` shows no running or held job and every lock "held by nobody".

## The card (TinyGPU)

| ID | Hazard | Safeguard | Status | Where |
|---|---|---|---|---|
| H1 | A helper killed with the card open leaves the card unopenable: 4 to 40 min on Ada; a reset of a Blackwell card left in a bad state was reported to hang for over an hour | never kill a helper with the card open; every farm stop is SIGTERM, then the grace period, then SIGKILL; the watcher's 30 s grace | built; Ada measured, Blackwell read | tinygpu.md "Recovering a card that will not open", "When the helper hangs" |
| H2 | Retrying a failed open piles up driver processes, and the card recovers only by a power cycle | no retry on a timer; the farm stands a card down after its second failed open in a row, until a person re-enables it | built | tinygpu.md "The eGPU on the farm"; farm.md "An eGPU on a Mac" |
| H3 | A boot that did not complete leaves bus mastering on, and the card can DMA into host memory the server frees | the quiesce (bus master off, falcons held in reset) | built; passed once on the RTX 4060 Ti | tinygpu.md "The quiesce" |
| H3a | The quiesce trusts a vendor ID other than NVIDIA's before a register access (0x0001 from a card still initializing) | only 0x10de counts as answering; a vendor read that fails counts as not ready | built; the 2-byte read measured on an Ada card (7,823,103 reads: 7,823,101 of 0x10de, 2 of 0xffff at the two known card losses; Intel recorder logs); the end-to-end fail:BOOT run on Ada still open (it needs an Ada card on an Apple-silicon Mac) | CHANGELOG; tinygpu.md "The quiesce" |
| H4 | With `gsp_resident_at_exit` on, the resident GSP reads host memory the exited helper no longer maps: it panicked an M3 Ultra with an Ada card (read); this M1 Pro logs the faults and ignores them, about 2.5 a second for as long as the enclosure stays on after a close (measured 2026-12-29: 0 before the first open, 530 in 3 minutes after one close) | the switch only for GB20x, never for Ada; `bus_master_off_at_exit` (bus mastering off at the close, on with the resident switch by `setup.sh` and refused without it; the `bus_master` row of `--tinygpu-check` and the farm doctor warns when it is off); switch the enclosure off between sessions, since a helper killed by SIGKILL or its deadline never reaches that close | built; M1 measured: faults about 2 a second without the switch, 0 with it (RTX 5070 Ti, attended, 2026-12-30) | tinygpu.md "Blackwell overrides", "Bus mastering off at close" |
| H4a | A card record naming a switch an older build does not know (such as `bus_master_off_at_exit`, even set to false) makes every older solver, the farm's pinned one included, refuse the card; `--override NAME=off` does not remove the key | the helper refuses unknown switches on purpose (fail closed: an ignored safety switch would run the card unprotected); deploy order, on each Mac with its own `devices.json`: back up the record, update the solver and the farm tool, re-pin every solver that reads that cache, then write the key; going back means restoring the backup with the agents idle | documented; a scenario pins the refusal | tinygpu.md "Bus mastering off at close" |
| H5 | The card leaves the bus during a run (enclosure power loss, a pulled Thunderbolt cable); a register read to a missing card stopped the Intel Mac hard (CATERR, measured there) | `guard_card_access` (off in the RTX 5070 Ti's record); the quiesce's vendor read before each register access | inferred on the M1; unmeasured | tinygpu.md "Boot overrides", "Intel Mac (experimental)" |
| H6 | TinyGPU applies no power limit, so the card can draw its full rated power | the native 16-pin cable from the enclosure, no adapter, fully seated; a hard, non-flammable surface; a smoke detector | read; practice, not code | tinygpu.md "What you need" |
| H6a | A 16-pin (12V-2x6) connector overheats at one pin: uneven current from a high-resistance or partly seated contact, with no per-pin balancing on the card. Board power and GPU temperature look normal while it happens; connectors have melted on cards capped at 500 W (read: press reports and independent testers, not a formal root-cause study) | **software cannot see it**: only per-pin sensing at the plug (an inline per-pin meter with its own alarm, or a temperature probe at the plug); the H6 practices; watch the plug during card sessions; only the enclosure's switch removes power, never a software stop | read; practice, not code | tinygpu.md "What you need"; this file |
| H6b | During a run, a card draws over its rating, overheats, has its clocks cut by its own firmware, or its readings stop updating | the card guard: per-second samples to `card_sensors.jsonl`, rules R1-R6 in the helper (and R7 at the close of a GB20x card whose GSP stays running with the page on: the eGPU stood down), and on a STOP a checkpoint, exit 77 and "switch the enclosure OFF and check the power plug"; the RTX 5070 Ti is watched for temperature only (`card_temp_control`; the page with `gsp_resident_at_exit` needs `bus_master_off_at_exit` and is built against fakes only, 2026-12-31), the RTX 4060 Ti for power and temperature (`card_power_page`); a card with no sensor switch is refused before it opens. **Farm side:** the worker stands the eGPU down the moment the STOP marker appears (before the solver has exited, so a restart keeps it out) until a person runs `agent configure --enable-device`; the job is paused at its checkpoint (`paused ... (card guard)`, never resumed by itself) or, with no checkpoint, failed without a retry, also when the worker is lost before its report (the coordinator keeps the STOP on the job from the marker on); the stand-down record fails closed (a failed write stays in memory and in the doctor, an unreadable record keeps every eGPU out, changes are serialized with `--enable-device`); a report that is not exactly exit 77 with a well-formed marker is handled as a STOP (fail closed); a worker whose solver's `--build-info` does not list exit 77 offers no eGPU | built against fakes (the solver: PR #33; the farm side: branch feat/card-guard-worker); not yet run on a card | tinygpu.md "Card guard"; farm.md "A card guard stop" |
| H7 | Inducing a real device loss on the shared M1 to test a recovery path can trigger WindowServer's watchdog, which logs the user out (lesson 53) | not done without the user's yes; test seams instead | rule | lessons.md 53 |
| H8 | Power loss or a storm during a card session: the enclosure has no battery, and a card lost mid-run on the M1 is unmeasured | no card session while a wind or thunderstorm warning is active (the advisor's verdict, 2026-12-29) | rule | this file |
| H9 | Two cards attached: the single-device TinyGPU.app opens the first, whichever was asked for | one card per Mac; the helper refuses more than one attached card before opening | built | tinygpu.md "Which card is which" |
| H10 | A run touching both GPUs deadlocks on emfdtd's own TinyGPU lock (lesson 57) | eGPU-only work runs with no wrapper; commands touching both take the shared lock | built | lessons.md 57; CLAUDE.md |

## The farm

| ID | Hazard | Safeguard | Status | Where |
|---|---|---|---|---|
| F1 | A refused checkpoint misread from words in the output restarts a job from step 0 (lesson 63) | exit 65 plus its own line, raised only where the refusal is decided | built | lessons.md 63; checkpoint.md |
| F2 | A resumed run that fails for a passing reason (device lost, disk refusal, worker error) drops its checkpoint | the "never drop" design: a checkpoint is dropped only for a refusal, the owner's cancel or restart, or retention | open (design) | out/ design note, not public yet |
| F3 | A memory hold or a held resume is lost across a blip, or when its GPU turn never comes | the "never drop" design (PR 2a); the first attempt is parked on a local branch | open (design) | farm.md "Memory pressure" |
| F3a | A wedged eGPU's wait is lost across a reconnect or an agent restart, and a coordinator restart drops a timed hold | wedged.json and `ok: false` in the hello; restore() gives a timed hold the hold time again | built (branch fix/farm-hold-fixes) | farm.md "An eGPU on a Mac", "Memory pressure" |
| F3b | A given-up checkpoint's discard (a refused resume, a hold that ran out, a hello without it, the owner's restart), sent after the job's next offer, deletes the checkpoint of the new run's pause | discards go out before offers; a new offer drops a pending discard | built (branch fix/farm-hold-fixes) | farm.md "Pausing and resuming" |
| F3c | A job offered again while its earlier run on the same worker is still ending (an eGPU's grace after a dropped session) runs twice at once, its folder emptied under the old solver's checkpoint, and the old run's cleanup drops the new run, which a cancel then cannot stop; a second cancel during that cleanup (two session ends, two coordinator restarts) cuts it short, so the next run starts beside the solver; a solver that outlives SIGKILL (stuck in the kernel, H1) is left behind and a new run opens the device beside it; a device refused as missing or stood down is offered again before a heartbeat says so, and two refusals fail a job | the new run waits (bounded, then fail with retry) until no earlier run is ending, nothing holds the job and no process of it is alive; the cleanup finishes even if cancelled again and removes only what it holds; a process still alive after SIGKILL keeps its job and folder held and its device out (a GPU not ok and refusing other jobs until it exits, an eGPU stood down until a person re-enables it); a gentle stop's kill timer acts only on its own run; a heartbeat saying not ok goes before every device refusal; a GPU whose run's cleanup is still under way (a reconnect inside a dropped run's reap) is sent not ok in hellos and heartbeats until that cleanup ends | built (branch fix/farm-overlapping-runs; the reap window: branch feat/card-guard-worker) | farm.md "Pausing and resuming", "An eGPU on a Mac" |
| F4 | Heavy jobs squeeze this Mac until WindowServer is killed (lesson 53) | the memory guard: warn at warning pressure, checkpoint-pause at critical; heavy work in the CPU queue | built | farm.md "Memory pressure"; lessons.md 53 |
| F5 | A disk fills mid-run or mid-checkpoint | the solver refuses before the solve (exit 73 with exact figures); results written whole; the coordinator's receive floor and store cap | built; farm-side gating open | cli-json.md "disk"; checkpoint.md |
| F6 | The coordinator does not restart itself after a power loss (it is started by hand with nohup) | the restart steps in farm.md; a recovery note kept by the operator | rule | farm.md "Restarting the coordinator" |
| F7 | A stale pinned solver runs jobs on old code | `solver_rev_check.py --agent` in check.sh; re-pin after every solver commit; the farm reads the solver's rev from `--build-info` | built | farm.md "Is the solver the right build?" |
| F8 | `agent stop` signals a process that is not ours (a reused pid, or a hand-run worker) | the recorded start time must match; only our own agent's status file is read | built | farm.md |
| F9 | A size read from untrusted input allocates without bound (four test servers once squeezed this Mac with 2^40-byte buffers) | hard caps before allocating; fuzzing of the readers | built | CLAUDE.md; fuzzing.md |
| F10 | A real hardware ID reaches the public repository (lesson 62) | synthetic IDs in examples; every commit grepped against a private pattern list before a push | rule plus check | lessons.md 62 |

## Accepted by

- **The RTX 5070 Ti bring-up** (H1, H2, H4, H6; 2026-12-29). The user said: "no need to ask for permission, you have
  my yes, no need to ask again". This covers opens, the card tests and the Blackwell switches.
- **Attended only:** power cycles of the enclosure; `tg_card_watchdog` and the fail:BOOT quiesce run (H1, H3) with
  a person at the box.
