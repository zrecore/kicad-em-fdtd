#!/usr/bin/env python3
# ruff: noqa
"""A stand-in for emfdtd, enough for the farm tests: --list-devices, --list-settings, --dry-run, and a run that
writes the results folder. Behaviour switches come from the snapshot file's "stub" key."""

import json
import os
import subprocess
import sys
import time

args = sys.argv[1:]
# The rows of --list-devices. A file "stub-tinygpu" in the working folder (a worker's work folder: it scrubs the
# environment) or STUB_TINYGPU adds an NVIDIA eGPU reached through TinyGPU (docs/tinygpu.md); its text is "ready"
# or "unprepared" (setup has not compiled the kernels: listed, not usable).
ROWS = [
    {"index": 0, "name": "Stub GPU A", "uuid": "aaaa1111bbbb2222cccc3333dddd4444", "memory_bytes": 8 << 30,
     "vulkan": [1, 4], "driver": "Stub 1.0", "discrete": True, "usable": True, "backend": "vulkan"},
    {"index": 1, "name": "Stub GPU B", "uuid": "eeee5555ffff6666aaaa7777bbbb8888", "memory_bytes": 8 << 30,
     "vulkan": [1, 4], "driver": "Stub 1.0", "discrete": True, "usable": True, "backend": "vulkan"},
    {"index": None, "name": "Old GPU", "uuid": "0000000000000000000000000000cafe", "memory_bytes": 1 << 30,
     "vulkan": [1, 1], "driver": "Old", "discrete": True, "usable": False, "backend": "vulkan"},
]  # fmt: skip
TINYGPU = os.environ.get("STUB_TINYGPU") or (
    open("stub-tinygpu").read().strip() if os.path.isfile("stub-tinygpu") else ""
)
if TINYGPU:
    ROWS.append(
        {"index": None, "name": "NVIDIA AD106 (TinyGPU)", "uuid": "746710de28030000", "memory_bytes": 16 << 30,
         "vulkan": [0, 0], "driver": "tinygrad TinyGPU", "discrete": True, "usable": TINYGPU == "ready",
         "backend": "tinygpu"}
    )  # fmt: skip
# A file "stub-apple" in the working folder (or STUB_APPLE) adds an Apple GPU as a Mac lists it: one integrated
# GPU twice, once per Vulkan driver (KosmicKrisp, Vulkan 1.4; MoltenVK, 1.2, whose uuid is all zeros). Synthetic
# uuid; the file's text is not read.
if os.environ.get("STUB_APPLE") or os.path.isfile("stub-apple"):
    ROWS += [
        {"index": 3, "name": "Apple M1 Pro", "uuid": "a1e0a1e0a1e0a1e0a1e0a1e0a1e0a1e0", "memory_bytes": 12 << 30,
         "vulkan": [1, 4], "driver": "KosmicKrisp stub", "discrete": False, "usable": True, "backend": "vulkan"},
        {"index": 4, "name": "Apple M1 Pro", "uuid": "0" * 32, "memory_bytes": 12 << 30,
         "vulkan": [1, 2], "driver": "MoltenVK stub", "discrete": False, "usable": True, "backend": "vulkan"},
    ]  # fmt: skip
if args[:1] == ["--list-devices"] and "--json" in args:
    # like the real solver (docs/cli-json.md): one indented document on stdout, the driver's chatter on stderr;
    # --backend tinygpu makes no Vulkan call (each call is logged to ./stub-list-calls for the scenarios)
    backend = args[args.index("--backend") + 1] if "--backend" in args else ""
    with open("stub-list-calls", "a") as f:
        f.write((backend or "all") + "\n")
    if backend != "tinygpu":
        print("[mvk-info] a Vulkan driver's line on stderr", file=sys.stderr)
    rows = [r for r in ROWS if not backend or r["backend"] == backend]
    # a file "stub-hide" in the working folder names uuids the live listing leaves out (a GPU unplugged)
    hidden = open("stub-hide").read().split() if os.path.isfile("stub-hide") else []
    rows = [r for r in rows if r["uuid"] not in hidden]
    # a file "stub-relist" in the working folder, {uuid: [changes, ...]}, lists that device once per change
    # instead, each its row with the change applied ({"uuid": NEW}: the same GPU under a new uuid, as a driver
    # that gives it another uuid at each boot; two changes: two look-alikes). Applied after the --backend
    # filter, so a change of backend is listed as it says (the worker must not trust the filter alone).
    relist = json.load(open("stub-relist")) if os.path.isfile("stub-relist") else {}
    rows = [dict(r, **c) for r in rows for c in relist.get(r["uuid"], [{}])]
    print(json.dumps({"schema": 1, "tool": "emfdtd", "version": "0.0.0", "devices": rows}, indent=2))
    sys.exit(0)
if args[:1] == ["--tinygpu-check"]:
    # STUB_TINYGPU_CHECK: "ok", or "fail:ID" (that check fails with a fix), as the real solver's document;
    # "intel" adds the passing intel_mac row an Intel Mac's helper ends with (docs/cli-json.md)
    # "bus_master:off" or "bus_master:on" adds the passing bus_master row a helper adds for a GB20x card whose
    # GSP stays resident (tinygpu_helper/checks.py check_bus_master; synthetic uuid); "intel+bus_master:off"
    # both rows, as an Intel Mac with a resident RTX 50 card would print them
    parts = os.environ.get("STUB_TINYGPU_CHECK", "ok").split("+")
    bus_master = next((p.split(":", 1)[1] for p in parts if p.startswith("bus_master:")), None)
    want = os.environ.get("STUB_TINYGPU_CHECK", "ok")
    ids = ["config", "python", "tinygrad", "app", "driver", "app_zip", "kernels", "card"]
    if bus_master:
        ids += ["overrides", "bus_master"]
    if "intel" in parts or want == "fail:intel_mac":
        ids.append("intel_mac")
    bad = want.split(":", 1)[1] if want.startswith("fail:") else ""
    fixes = {
        "driver": "System Settings > General > Login Items & Extensions > Driver Extensions: turn TinyGPU on"
    }
    details = {
        "intel_mac": "Intel Mac: experimental TinyGPU path; guard_card_access required: on for 746710de2803aaaa",
        "bus_master": (
            "WARNING 746710de2c050000: gsp_resident_at_exit on with bus_master_off_at_exit off: about 2 DART "
            "faults a second after each close; turn it on after re-pinning older solvers (docs/tinygpu.md, Bus "
            "mastering off at close)"
            if bus_master == "off"
            else "746710de2c050000: gsp_resident_at_exit with bus_master_off_at_exit on"
        ),
    }
    rows = [
        {
            "id": i,
            "ok": i != bad,
            "detail": details.get(i, f"stub {i}"),
            "fix": fixes.get(i, "run scripts/tinygpu/setup.sh") if i == bad else "",
        }
        for i in ids
    ]
    doc = {"python": "/stub/venv/bin/python", "configured": True, "ok": not bad, "checks": rows}
    print(json.dumps({"schema": 1, "tool": "emfdtd", "version": "0.0.0", "tinygpu": doc}, indent=2))
    sys.exit(0 if not bad else 1)
if args[:1] == ["--list-devices"]:
    print(
        "0  Stub GPU A  uuid aaaa1111bbbb2222cccc3333dddd4444  discrete  8.0 GiB  vulkan 1.4  driver Stub 1.0"
    )
    print(
        "1  Stub GPU B  uuid eeee5555ffff6666aaaa7777bbbb8888  discrete  8.0 GiB  vulkan 1.4  driver Stub 1.0"
    )
    print(
        "2  Old GPU  uuid 0000000000000000000000000000cafe  discrete  1.0 GiB  vulkan 1.1  driver Old  (below Vulkan 1.2: not usable)"
    )
    if TINYGPU:
        note = "" if TINYGPU == "ready" else "  (run the TinyGPU setup first)"
        print(
            f"-  NVIDIA AD106 (TinyGPU)  uuid 746710de28030000  discrete  16.0 GiB  backend tinygpu  driver tinygrad TinyGPU{note}"
        )
    sys.exit(0)
if args[:1] == ["--build-info"]:
    # STUB_BUILD_INFO overrides the line ("none": an older solver that does not know the flag)
    # (a worker scrubs the environment: it can set the same text in ./stub-build-info of its work folder)
    fake = os.environ.get("STUB_BUILD_INFO")
    if os.path.isfile("stub-build-info"):
        fake = open("stub-build-info").read().strip()
    if fake == "none":
        print("usage: stub_solver [--checkpoint-dir DIR [--resume]] ...")
        sys.exit(2)
    if fake is None:  # the checkout's own HEAD, so the stub counts as a current solver
        try:
            head = subprocess.run(
                ["git", "rev-parse", "--short=12", "HEAD"],
                capture_output=True,
                text=True,
                cwd=os.path.dirname(os.path.abspath(__file__)),
            )
            fake = f"rev={head.stdout.strip() or 'unknown'} dirty=0"
        except OSError:
            fake = "rev=unknown dirty=0"
        # a current solver's second line (docs/cli-json.md): the exit statuses a worker may act on, 77 the card
        # guard's STOP (the worker offers an eGPU only to a solver that lists it); its third, the TinyGPU card
        # lines it prints (the worker judges a lost eGPU by them only for a solver that names both)
        fake += "\nexits=65,73,75,77\ncard_lines=open,closed"
    print(fake)
    sys.exit(0)
if args[:1] == ["--version"]:
    print("emfdtd stub 0.0.0")
    sys.exit(0)
if args[:1] == ["--list-settings"]:
    print("mesh_preset                    essential  medium  [Mesh] Coarse is fast")
    print("decay_threshold                advanced  0.001  [Run] stop at")
    print("max_steps                      advanced  400000  [Run] cap")
    print("backend                        common  auto  [Run] backend")
    print("expert_knob                    expert  1  [Run] expert")
    if os.path.isfile("stub-extra-settings"):  # settings a newer build of the stub knows (work folder)
        for name in open("stub-extra-settings").read().split():
            print(f"{name:<30} common  1  [Run] extra")
    sys.exit(0)

if not sys.argv[1:]:  # like the real solver: no arguments prints the usage (the worker looks for the flag)
    print("usage: stub_solver [--checkpoint-dir DIR [--resume]] ...")
    sys.exit(0)
snapshot = args[0]
opts = {}
i = 1
while i < len(args):
    a = args[i]
    if a in (
        "--set",
        "--part",
        "--body",
        "--geom",
        "--nets",
        "--ground-nets",
        "--profile",
        "--device",
        "--project-dir",
        "--checkpoint-dir",
        "--checkpoint-every",
        "--mesh-edges",
    ):
        opts.setdefault(a, []).append(args[i + 1])
        i += 2
    elif a == "--refine":
        i += 6
    else:
        opts.setdefault(a, []).append(True)
        i += 1
stub = json.load(open(snapshot)).get("stub", {})
if "--dry-run" in opts and "--cpu" in opts and "--json" in opts:
    # A dry-run job on a CPU slot (like the real solver: stdout is one JSON document, the notes go to stderr;
    # --mesh-edges FILE writes the conductor edges; the solver refuses checkpoint flags with --dry-run)
    if "--checkpoint-dir" in opts:
        print("emfdtd: --checkpoint-dir cannot be used with --dry-run", file=sys.stderr)
        sys.exit(2)
    if stub.get("pid_file"):
        open(stub["pid_file"], "w").write(str(os.getpid()))
    print("note: WARNING: CHECK antenna not in the model (stub)", file=sys.stderr, flush=True)
    if (opts.get("--mesh-edges") or [None])[0]:
        open(opts["--mesh-edges"][0], "w").write("#x 0 0.00000\n#y 0 0.00000\n0 0 0 0 0.0 0.0 0.0\n")
    doc = {"mode": "dry_run", "grid": {"cell_count": 2}, "estimate": {"steps": 100}, "stub_argv": args}
    if stub.get("pad"):  # a long one-line document (a real one with every grid line can be hundreds of KB)
        doc["pad"] = "x" * int(stub["pad"])
    print(json.dumps(doc), flush=True)
    sys.exit(0)
if "--dry-run" in opts:
    print("the farm must not call --dry-run (it repeats the whole preparation)", file=sys.stderr)
    sys.exit(9)
if "--gpu" not in opts and "--cpu" not in opts:
    print("emfdtd: stub requires --gpu or --cpu", file=sys.stderr)
    sys.exit(2)
if "--cpu" in opts and "--device" in opts:
    print("emfdtd: stub: --device is a GPU's", file=sys.stderr)
    sys.exit(2)
if stub.get("refuse_after_note"):  # the real solver's notes come first, its refusal last (emfdtd: ...)
    print("note: " + "a long note about the model " * 11, file=sys.stderr, flush=True)
    print("note: WARNING: a second note", file=sys.stderr, flush=True)
    print("emfdtd: stub refuses this model: run it with --cpu", file=sys.stderr, flush=True)
    sys.exit(2)
fail_open = stub.get("open_fail_once") and not os.path.exists(stub["open_fail_once"])
if fail_open:  # a wedged eGPU, once: the helper's words when the card will not open (docs/tinygpu.md)
    open(stub["open_fail_once"], "w").write("failed once\n")
once = stub.get("open_fail_on_resume_once")  # the same, on the first --resume only
if once and "--resume" in opts and not os.path.exists(once):
    open(once, "w").write("failed once on a resume\n")
    fail_open = True
if stub.get("open_fail_file") and os.path.exists(stub["open_fail_file"]):
    # a card that will not open as long as the file exists (a person "power-cycles" it by deleting the file);
    # each attempt adds a line, so a scenario can count the opens tried
    with open(stub["open_fail_file"], "a") as f:
        f.write("open failed\n")
    fail_open = True
if fail_open:
    # "open_fail_noise_kb": that many KB of note lines first, and "open_fail_cause": a line after them (a GSP
    # error in the real helper's output), so the cause sits far from the last line
    for i in range(int(stub.get("open_fail_noise_kb", 0)) * 1024 // 64):
        print(f"note: stub helper chatter line {i:06d} " + "." * 28, file=sys.stderr)
    if stub.get("open_fail_cause"):
        print(stub["open_fail_cause"], file=sys.stderr, flush=True)
    print(
        "tinygpu_helper: ExceptionGroup: No interface for NV:0 is available is available (2 sub-exceptions)",
        file=sys.stderr,
        flush=True,
    )
    print(
        "emfdtd: TinyGPU helper: ExceptionGroup: No interface for NV:0 is available is available (2 sub-exceptions)",
        file=sys.stderr,
        flush=True,
    )
    sys.exit(1)
if stub.get("reject"):
    print("emfdtd: unknown setting", file=sys.stderr, flush=True)
    sys.exit(7)
# "life_log": a file outside the job folder where each solve appends "start PID TIME" and, when it exits by
# itself, "end PID TIME", so a scenario can tell whether two solves of a job overlapped.
LIFE_LOG = stub.get("life_log")


def life(word):
    """Appends one line about this solve to the life log (nothing without one)."""
    if LIFE_LOG:
        with open(LIFE_LOG, "a") as f:
            f.write(f"{word} {os.getpid()} {time.time():.3f}\n")


if LIFE_LOG:
    import atexit

    life("start")
    atexit.register(life, "end")
# The card guard's refusal before the card opened (docs/tinygpu.md, "Card guard"): "guard_before_open" is the
# rule (0: no data for the card; 4: no sensor switch); "guard_on_resume" refuses only a --resume. The real
# solver's words: its error line, the marker with before_open=1, the cause for people, where the saved state is,
# then exit 77; nothing is solved and no checkpoint is written.
if stub.get("guard_before_open") is not None and ("--resume" in opts or not stub.get("guard_on_resume")):
    rule = int(stub["guard_before_open"])
    cause = {
        0: "add the card's model to data/card_guard.json (its board power and maximum temperature from "
        "NVIDIA's spec page), then run again; the card guard has no data for it.",
        4: "run scripts/tinygpu/setup.sh --card 746710de28030000 --override card_power_page=on (the full "
        "guard: power and temperature), then run again; its record has no power or temperature sensor switch.",
    }[rule]
    print("emfdtd: the card guard refused the run before the card was opened", file=sys.stderr, flush=True)
    print(f"emfdtd card-guard: rule=R{rule} before_open=1", file=sys.stderr, flush=True)
    print(f"CARD GUARD REFUSED (R{rule}) before the card was opened: {cause}", file=sys.stderr, flush=True)
    print("card guard: the run stopped before a quiet point; its saved state is kept", flush=True)
    sys.exit(77)
print("backend: CPU reference" if "--cpu" in opts else "backend: GPU (Stub)", flush=True)
# The real solver's preamble (apps/emfdtd/main.cpp): the grid line, then the mesh report in the run folder, then
# "results: DIR", then the solve. stub "grid": [nx, ny, nz] and "dt_ps" set the grid line ("no_grid": none),
# "mesh_lines": {"x": [...], ...} the mesh report; "preamble_wait" s pass before the solve, which first touches
# "solve_marker" (a file), so a test can tell whether the solve was reached.
project = opts["--project-dir"][0]
run = os.path.join(project, "em-fdtd", "results", "run-20260101-000000")
os.makedirs(run, exist_ok=True)
if not stub.get("no_grid"):
    g = stub.get("grid", [2, 1, 1])
    print(
        f"grid {g[0]} x {g[1]} x {g[2]} = 0.00 M cells, smallest cell 1 mm, time step {stub.get('dt_ps', 1.03)} ps",
        flush=True,
    )
    lines = stub.get("mesh_lines", {"x": [0, 1, 2], "y": [0, 1], "z": [0, 1]})
    open(os.path.join(run, "mesh.json"), "w").write(json.dumps({"lines_mm": lines}) + "\n")
print(f"results: {run}", flush=True)
time.sleep(float(stub.get("preamble_wait", 0.0)))
if stub.get("solve_marker"):
    open(stub["solve_marker"], "w").write("reached\n")
pid_file = stub.get("pid_file")
if pid_file:
    open(pid_file, "w").write(str(os.getpid()))

# Checkpoints (the real solver: docs/checkpoint.md): --checkpoint-dir DIR [--resume]; a DIR/stop file makes the run
# write a checkpoint, print "paused: checkpoint at step N" and exit 75. The stub's state is just the line number.
import hashlib

ckdir = (opts.get("--checkpoint-dir") or [None])[0]
ident = hashlib.sha256(open(snapshot, "rb").read()).hexdigest()[:16]
start = 0
resumed_at = None


def write_checkpoint(step):
    names = ("ckpt.a", "ckpt.b")
    old = [
        (json.load(open(os.path.join(ckdir, n)))["step"], n)
        for n in names
        if os.path.exists(os.path.join(ckdir, n))
    ]
    target = names[0] if not old else (names[1] if max(old)[1] == names[0] else names[0])
    with open(os.path.join(ckdir, target), "w") as f:
        json.dump({"hash": ident, "step": step}, f)


def refuse_resume(why):
    """The real solver's refusal of a checkpoint (docs/checkpoint.md): exit 65 with "emfdtd: checkpoint refused:
    ..." since 2026-12-29; with "old_refusal" in the stub key, an older solver's exit 1 and bare text."""
    text = f"no checkpoint can be resumed in {ckdir}: {why}"
    if stub.get("old_refusal"):
        print(f"emfdtd: {text}", file=sys.stderr, flush=True)
        sys.exit(1)
    print(f"emfdtd: checkpoint refused: {text}", file=sys.stderr, flush=True)
    sys.exit(65)


if ckdir and "--resume" in opts:
    found = []
    for n in ("ckpt.a", "ckpt.b"):
        path = os.path.join(ckdir, n)
        try:
            found.append((json.load(open(path)), n))
        except (OSError, ValueError):
            continue
    if not found:
        refuse_resume("ckpt.a is damaged: the file is cut short; ckpt.b is missing")
    best, name = max(found, key=lambda x: x[0]["step"])
    if best["hash"] != ident:
        refuse_resume(f"{name} was written for other inputs (the board, the settings or the options differ)")
    start = resumed_at = best["step"]
    try:
        os.remove(os.path.join(ckdir, "stop"))
    except OSError:
        pass
    print(f"resuming from the checkpoint at step {start}", flush=True)
    if stub.get("fail_on_resume"):  # a failure after the checkpoint was read: not a refusal of it
        # "{cwd}": the run's folder, as a real refusal names its folder (the worker's work folder is in it)
        print(stub["fail_on_resume"].replace("{cwd}", os.getcwd()), file=sys.stderr, flush=True)
        # its exit status: 1 by default; 73 for the real solver's disk refusal since 2026-12-29 (docs/cli-json.md)
        sys.exit(int(stub.get("fail_on_resume_code", 1)))
elif ckdir:
    for n in os.listdir(ckdir):
        os.remove(os.path.join(ckdir, n))  # a fresh run clears the files of an earlier run
# The solver's two card lines (src/fdtd_tg/helper_process.hpp, kCardOpenLine and kCardClosedLine), opt-in with
# "card_open" so the scenarios of a solver from before them stay as they were: the open line once the helper
# has accepted HELLO, after the checkpoint is loaded and before the engine's setup and restore, as in the real
# order (apps/emfdtd/main.cpp, sim::runOnePort), "open_after" seconds later. Each engine's end (closed(), at each
# clean end) follows the scenario: "closes" lists, per engine, whether its helper quit cleanly (the card-closed
# line) or not ("close_fail_lines" on stderr instead, the helper's words for a close that failed: a card lost
# while the helper gives it back, so the real solver prints no closed line); a missing entry is a failed close;
# the default is a clean close for each engine, or none with "no_close". "engines" n (default 1): a far-field
# run's further engines (apps/emfdtd/main.cpp: the second solve builds a new engine, which opens the card again)
# each print the open line and then their own end, after the first engine's clean end. "term_ignore": SIGTERM
# is ignored (a store run only sets a flag: the farm's review, out/review-cardlost). "exit_after_open": {"code",
# "line", "close"} ends the run right after the open line (a refusal or a disk refusal after the open).
if stub.get("term_ignore"):
    import signal as _signal_i

    _signal_i.signal(_signal_i.SIGTERM, _signal_i.SIG_IGN)
ENGINES = int(stub.get("engines", 1))
CLOSES = stub.get("closes", [not stub.get("no_close")] * ENGINES)


def closed(engine=0):
    """Ends engine `engine`'s hold on the card as the scenario says (see above): first, for each engine (each
    has a helper of its own), the TinyGPU helper's R7 close marker when the scenario has one ("close_marker",
    "close_markers" times, each with its line for people: tinygpu_helper/power_page.py close_alarm prints them
    during the helper's close, before it exits and so before the real solver's card-closed line would come);
    then the card-closed line, as the real solver prints once its helper has quit cleanly (exit 0), or the
    helper's close_fail_lines and no closed line."""
    if not stub.get("card_open"):
        return
    for _ in range(int(stub.get("close_markers", 1)) if stub.get("close_marker") else 0):
        print(stub["close_marker"], file=sys.stderr, flush=True)
        print(
            "CARD GUARD STOP (R7): the eGPU's shared data page was not confirmed stopped at the close (stub); "
            "its GSP stays running, so switch the enclosure OFF before the card is used again",
            file=sys.stderr,
            flush=True,
        )
    if engine < len(CLOSES) and CLOSES[engine]:
        print("emfdtd tinygpu: card closed", file=sys.stderr, flush=True)
        return
    for text in stub.get("close_fail_lines", []):
        print(text, file=sys.stderr, flush=True)


if stub.get("card_open"):
    time.sleep(float(stub.get("open_after", 0.0)))
    print("emfdtd tinygpu: card open", file=sys.stderr, flush=True)
    after = stub.get("exit_after_open")
    if after:
        if after.get("close"):
            closed()
        print(after.get("line", "emfdtd: stub ends after the open"), file=sys.stderr, flush=True)
        sys.exit(int(after["code"]))
every = int(stub.get("checkpoint_lines", 0))
current = start
if stub.get("term_wait") is not None:
    # An eGPU solve's answer to SIGTERM, slowed down: it takes "term_wait" seconds before it writes its checkpoint
    # and exits 75 (the real solver writes a checkpoint and closes the card). Further SIGTERMs are ignored. The
    # life log then says whether the checkpoint landed in the folder the solve started in ("intact") or that
    # folder was removed, replaced or emptied meanwhile ("clobbered"): a marker file this solve leaves in it at
    # start must still be there (an inode comparison could be fooled by a file system that reuses inodes).
    import signal

    marker = os.path.join(ckdir, f".stub-solve-{os.getpid()}") if ckdir else None
    if marker:
        open(marker, "w").write("mine\n")

    def on_term(signum, frame):
        """Writes the checkpoint slowly and exits 75 (see above)."""
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(float(stub["term_wait"]))
        verdict = "intact"
        try:
            write_checkpoint(current)
            if not os.path.exists(marker):
                verdict = "clobbered: the folder was replaced or emptied"
        except (OSError, TypeError) as e:
            verdict = f"clobbered: {e}"
        life("checkpoint-" + verdict.split(":")[0])
        print(f"paused: checkpoint at step {current}", flush=True)
        closed()
        sys.exit(75)

    signal.signal(signal.SIGTERM, on_term)
# The card guard's STOP at line "guard_at" (docs/tinygpu.md, "Card guard"), as the real solver ends such a run:
# the checkpoint first (its "checkpoint: step N written" line), then on stderr the marker line and the alarm's
# text, then where the state is, and exit 77. "guard_marker" replaces the marker ("" leaves it out),
# "guard_code" the exit status, "guard_exit_wait" s pass between the marker and the exit, "guard_results" writes
# s11.s1p first (a solver that also finished). "guard_warn_at" prints a warning there and the run goes on.
# A card lost mid-run (docs/farm.md, "An eGPU lost while open"): "progress_every" k prints the real solver's
# progress line ("progress: N steps, about P%, S s", apps/emfdtd/main.cpp) every k steps, which a real run prints
# only once its engine is stepping, so after the card opened; "die_at" n ends the first run (not a resume, unless
# "die_on_resume") at step n: "die_lines" go to stderr, then the exit status "die_code" (default 1; "kill": the
# solver is SIGKILLed, as by another process). "term_exit" CODE answers a SIGTERM with "die_lines" and that
# status, as a solver whose card has gone cannot write its checkpoint.
PROGRESS_EVERY = int(stub.get("progress_every", 0))
DIE_AT = stub.get("die_at")


def die():
    """Ends the run as a card lost while it was open would (see above)."""
    for text in stub.get("die_lines", []):
        print(text, file=sys.stderr, flush=True)
    code = stub.get("die_code", 1)
    if code == "kill":
        import signal as _signal

        os.kill(os.getpid(), _signal.SIGKILL)
        time.sleep(5)
    sys.exit(int(code))


if stub.get("term_exit") is not None:
    import signal as _signal_t

    def on_term_exit(signum, frame):
        """A SIGTERM on a run whose card has gone: no checkpoint, the helper's error, a failed exit."""
        stub["die_code"] = int(stub["term_exit"])
        if stub["die_code"] == 143:  # the real solver's clean answer: its helper closed the card
            closed()
        die()

    _signal_t.signal(_signal_t.SIGTERM, on_term_exit)
GUARD_AT = stub.get("guard_at")
GUARD_RULE = int(stub.get("guard_rule", 2))


def guard_stop(step):
    """Ends the run as a card guard STOP at `step` (see above); with "guard_ckpt_fails" its checkpoint cannot
    be written (a full disk), as the real solver then says."""
    saved = bool(ckdir) and not stub.get("guard_ckpt_fails")
    if saved:
        write_checkpoint(step)
        print(f"checkpoint: step {step} written (0 MB, 0.0 s)", flush=True)
    if stub.get("guard_results"):
        open(os.path.join(run, "s11.s1p"), "w").write("# Hz S RI R 50\n2.4e9 -0.1 0.0\n")
    marker = stub.get("guard_marker", f"emfdtd card-guard: rule=R{GUARD_RULE} degc_x10=881")
    if marker:
        print(marker, file=sys.stderr, flush=True)
    print(
        f"CARD GUARD STOP (R{GUARD_RULE}): GPU temperature 88.1 degC, at or above the card's maximum. The run "
        "stopped, but a stop does not remove power from the card: switch the enclosure OFF and check the power "
        "plug.",
        file=sys.stderr,
        flush=True,
    )
    if saved:
        print(f"card guard: the run stopped at step {step}; its state is saved in {ckdir}", flush=True)
    elif ckdir:
        print(f"card guard: the run stopped at step {step}; checkpoint failed: disk full", flush=True)
    else:
        print("card guard: the run stopped, with no saved state (no --checkpoint-dir)", flush=True)
    time.sleep(float(stub.get("guard_exit_wait", 0.0)))
    closed()
    sys.exit(int(stub.get("guard_code", 77)))


for n in range(start, int(stub.get("lines", 2))):
    current = n
    if GUARD_AT is not None and n == int(GUARD_AT) and resumed_at is None:  # a resumed run goes past it
        guard_stop(n)
    if DIE_AT is not None and n == int(DIE_AT) and (resumed_at is None or stub.get("die_on_resume")):
        die()
    if stub.get("guard_warn_at") is not None and n == int(stub["guard_warn_at"]):
        print("emfdtd card-guard-warning: rule=R2 degc_x10=851", file=sys.stderr, flush=True)
        print(
            "CARD GUARD WARNING (R2): GPU temperature 85.1 degC, near the card's maximum. The run goes on; if "
            "this persists, switch the enclosure OFF and check the power plug.",
            file=sys.stderr,
            flush=True,
        )
    if ckdir and os.path.exists(os.path.join(ckdir, "stop")):
        write_checkpoint(n)
        if stub.get("stop_marker"):  # a scenario can tell a run that stopped by itself from a killed one
            open(stub["stop_marker"], "w").write(f"stopped at step {n}\n")
        print(f"paused: checkpoint at step {n}", flush=True)
        closed()
        sys.exit(75)
    print(f"step {n}", flush=True)
    if PROGRESS_EVERY and (n + 1) % PROGRESS_EVERY == 0:
        print(f"progress: {n + 1} steps, about {min(99, n + 1)}%, 0 s", flush=True)
    time.sleep(float(stub.get("sleep", 0.0)))
    if ckdir and every and (n + 1) % every == 0:
        write_checkpoint(n + 1)
        print(f"checkpoint: step {n + 1} written (0 MB, 0.0 s)", flush=True)
if stub.get("crash"):
    print("boom", file=sys.stderr, flush=True)
    sys.exit(3)
if stub.get("hang"):
    time.sleep(600)
closed()  # the engine is gone once the solve has returned, before the results are written
for engine in range(1, ENGINES if stub.get("card_open") else 1):  # a far-field run's further engines
    if not (engine - 1 < len(CLOSES) and CLOSES[engine - 1]):
        # the real solver refuses to open the card again in a process whose earlier close failed (no clean QUIT
        # or a helper exit other than 0: src/fdtd_tg/helper_process.cpp), and the run ends with 1
        print(
            "TinyGPU: refusing to open the card again: an earlier engine's close failed in this process (stub)",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)
    print("emfdtd tinygpu: card open", file=sys.stderr, flush=True)
    closed(engine)
open(os.path.join(run, "s11.s1p"), "w").write("# Hz S RI R 50\n2.4e9 -0.1 0.0\n")
open(os.path.join(run, "summary.txt"), "w").write(
    ("backend cpu" if "--cpu" in opts else "device " + opts["--device"][0])
    + "\n"
    + (f"resumed at step {resumed_at}\n" if resumed_at is not None else "")
)
if "--keep-fields" in opts:  # what the real solver leaves for --keep-fields (docs/ux.md, "Saved runs")
    size = int(stub.get("field_bytes", 64))
    os.makedirs(os.path.join(run, "fields"), exist_ok=True)
    for name in ("slice_e.f16", "volume_e.f16"):
        open(os.path.join(run, "fields", name), "wb").write(b"\0" * size)
    open(os.path.join(run, "fields", "farfield.json"), "w").write("[]")
    open(os.path.join(run, "run.json"), "w").write(json.dumps({"schema": 1, "fields": True}))
    open(os.path.join(run, "board.json"), "w").write("{}")
    open(os.path.join(run, "summary.txt"), "a").write(f"fields: kept, {2 * size} bytes\n")
open(os.path.join(run, "settings.json"), "w").write(json.dumps({"set": opts.get("--set", [])}))
print("12448 steps of 1.03 ps in 3.2 s (1185 Mcells/s)", flush=True)
print("best match -6.043 dB at 2.2195 GHz", flush=True)
