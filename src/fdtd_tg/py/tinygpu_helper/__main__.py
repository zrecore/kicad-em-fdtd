"""The TinyGPU helper's command line (docs/tinygpu.md):

  python -m tinygpu_helper --serve --fd-in N --fd-out M [--fd-life L [--orphan-grace G]] [--start-deadline S]
  [--backend tinygpu|reference] [--cache DIR] [--card UUID] [--guard-data FILE] [--guard-test-data FILE]
  [--sensor-log FILE]
  python -m tinygpu_helper --setup [--card UUID]
  [--arch sm_89] [--no-compile] [--cache DIR] # compile the kernels once (Docker), record the card python -m
  tinygpu_helper --adopt --card UUID [--from OLD]  # a pre-2026-12-26 record (or OLD's) to that card python -m
  tinygpu_helper --override NAME=on|off --card UUID   # the per-card overrides (overrides.py) python -m
  tinygpu_helper --probe [--cache DIR]     # list the cards without opening them (JSON) python -m
  tinygpu_helper --check [--cache DIR]     # is this Mac ready? (JSON; opens no card) python -m tinygpu_helper
  --prefetch                # seed tinygrad's TinyGPU.app zip cache

--serve is what emfdtd starts: frames on fds N and M (protocol.py), logs on stderr; with --fd-life the read
end of emfdtd's lifeline pipe, watched by a watcher process forked first thing (watchdog.py), and a deadline
of S seconds for opening the device; --card is the uuid emfdtd chose, checked before and after the card is
opened (devices.py); --guard-data is the card guard's data file (data/card_guard.json), --guard-test-data
a TEST copy for an attended forced STOP (used only with EMFDTD_TINYGPU_TESTING=1 and when no looser in any
value: guard.py, load_test_data) and --sensor-log the run folder's card_sensors.jsonl, all from emfdtd
(guard.py: a card the guard cannot watch is refused before it is opened, its first request answered with the
GUARD status). --probe never opens a card: the farm lists
devices before every job (docs/PLAN.md, "TinyGPU back end", advisor change 5). Exit status 0, or 2 on bad
arguments, 1 on a failed probe, setup, adoption, override or prefetch (--check exits 0 and says in its JSON);
--serve exits UNLOAD_FAILED_STATUS (71) when the card's unload after serving raised or a step of its close
failed (bus mastering could not be confirmed off: quiesce.record_close_failure; or a part of a resident power
page's close was not confirmed: power_page.close_failure).
--setup without --arch opens the card, so it first takes emfdtd's TinyGPU lock (checks.card_turn).
"""

import sys

# The watcher is forked before anything else is imported (watchdog.py says why): this module imports only what
# the interpreter loaded at startup.
from . import watchdog as W

W.start(sys.argv[1:])

import argparse  # noqa: E402 (after the fork, on purpose)
import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402

from . import boot_trace as BT  # noqa: E402
from . import checks as C  # noqa: E402
from . import devices as D  # noqa: E402
from . import guard as G  # noqa: E402
from . import kernels as K  # noqa: E402
from . import overrides as O  # noqa: E402
from . import power_page as PP  # noqa: E402
from . import protocol as P  # noqa: E402
from . import quiesce as Q  # noqa: E402
from . import trace as T  # noqa: E402
from .server import EngineServer  # noqa: E402


def _exit_on_sigterm(signum, frame):
    """SIGTERM handler: raises SystemExit (status 143, as a shell reports SIGTERM) so atexit handlers run."""
    sys.exit(128 + signum)


def _say(text):
    """A line on stderr (stdout carries the mode's JSON)."""
    print(f"tinygpu_helper: {text}", file=sys.stderr)


def describe_error(e):
    """`Type: message` of an exception, then the same for each exception it groups (tinygrad raises an
    ExceptionGroup when no interface opens the card: its own line, "No interface for NV:0 ...", stays first,
    as the farm's WEDGE_MARKERS read it; the reasons that tell the arrival steps apart, a GSP boot failure
    "RPC call 4097 failed with result 101" or a reopen failure "Must be table pt=0x0", are inside it)."""
    words = [f"{type(e).__name__}: {e}"]
    pending = list(getattr(e, "exceptions", ()) or ())
    while pending and len(words) < 12:
        x = pending.pop(0)
        words.append(f"{type(x).__name__}: {x}")
        pending[:0] = list(getattr(x, "exceptions", ()) or ())
    return " | ".join(words)


def is_card_uuid(text):
    """Whether `text` is a whole TinyGPU card uuid: "7467" and 12 more hex digits."""
    t = str(text or "").lower()
    return len(t) == 16 and t.startswith("7467") and all(ch in "0123456789abcdef" for ch in t)


def _where(card):
    """The listing's facts about a card that a record keeps: PCI ids, PCIe root and enclosure."""
    return {
        "pci": f"{card['vendor']}:{card['device']}",
        "subsystem": f"{card.get('subsystem_vendor')}:{card.get('subsystem')}",
        "root": card.get("root_name"),
        "enclosure_uid": card.get("enclosure_uid"),
        "enclosure_name": card.get("enclosure_name"),
    }


def setup(cache, arch, card=None, compile_kernels=True, lister=None):
    """Compiles every kernel for a card and records it in the cache under its uuid (B4): its name,
    architecture,
    memory, GPU UUID (read from the GSP) and where it is attached. With `arch` the card is not opened (only
    the arch is recorded); without, the one attached card is opened, under emfdtd's TinyGPU lock, to read
    them. `card` (a uuid) must then be that card; without `card` and with no card attached, `arch` only
    compiles. Opening applies the card's recorded overrides, as a run would. Returns {"card": uuid or None,
    "record": ...}. Raises RuntimeError (a card that is not attached, or more than one attached),
    FileNotFoundError, what compiling raises; a boot that does not complete quiesces the card first
    (quiesce.py), with SIGTERM and SIGINT held while it opens."""
    if card is not None and not is_card_uuid(card):
        raise ValueError(
            f"{card!r} is not a TinyGPU card uuid (16 hex digits starting 7467: emfdtd --list-devices)"
        )
    cards = (lister or D.probe)()
    if arch is None or cards:  # opening, or recording against what is attached: exactly one card
        listed = D.preflight(card, cards)
    elif card is not None:  # --arch for a card that is not attached now: recorded under the uuid given
        listed = None
    else:
        if compile_kernels:
            K.compile_cubins(cache, arch)
        _say(
            "no card attached: kernels compiled for "
            + arch
            + ", no card recorded (run again with --card UUID)"
        )
        return {"card": None, "record": {"arch": arch}}
    uuid = card or listed["uuid"]
    record = {"arch": arch} if arch else {}
    if listed is not None:
        record.update(_where(listed))
    if arch is None:  # open the card itself (no cubins are needed for that) to read its architecture
        flags = K.card_record(cache, uuid).get("overrides")
        with C.card_turn(_say):
            O.install(flags, listed["device"], say=_say)
            from tinygrad.device import Device as TgDevice

            guard = Q.Guard(say=_say, blackwell=O.is_blackwell_pci(listed["device"]))
            BT.install()  # the trace's lines inside the boot (only when EMFDTD_TINYGPU_TRACE is set)
            with Q.HeldSignals() as held:
                try:
                    d = D.traced_boot(guard, lambda: TgDevice["NV"], card=uuid, overrides=O.enabled(flags))
                except Exception as e:
                    if held.pending:  # the held signal ends setup on leaving: its failure line goes first
                        print(setup_failed_line(e), file=sys.stderr)
                    raise
            impl = d.iface.dev_impl
            got = D.read_pci_identity(d)
            D.check_identity(uuid, D.expected_identity(uuid, {}, listed), got)
            record.update(
                arch=d.arch,
                name="NVIDIA {} (TinyGPU)".format(getattr(impl, "chip_name", "GPU")),
                vram_bytes=int(getattr(impl, "vram_size", 0)),
            )
            try:
                record["gpu_uuid"] = D.read_gpu_uuid(d)
            except Exception as e:  # noqa: BLE001 (record without it: runs then check the PCI ids only)
                _say(f"could not read the card's GPU UUID ({type(e).__name__}: {e}); recorded without it")
    if compile_kernels:
        K.compile_cubins(cache, record["arch"])
    return {"card": uuid, "record": K.update_card_record(cache, uuid, record)}


def adopt(cache, card, lister=None, old=None):
    """A one-time migration: gives card `card` (which must be the one attached card, so a record is never
    handed to another card) the cache's record from before per-card records, or with `old` (a uuid) the record
    made under that uuid when it followed the port (kernels.rekey_record: the Intel Mac's cb02 to aaaa), and
    checks that the cubins for its arch are there; returns {"card", "record"}. Nothing is compiled and the
    card is not opened; its first run checks the recorded GPU UUID after opening. Raises RuntimeError,
    FileNotFoundError or ValueError."""
    listed = D.preflight(card, (lister or D.probe)())
    rec = K.rekey_record(cache, old, card) if old else K.adopt_legacy(cache, card)
    K.load_cubins(cache, rec.get("arch", "?"))
    return {"card": card, "record": K.update_card_record(cache, card, _where(listed))}


def set_overrides(cache, card, settings, prefetch=O.prefetch_firmware):
    """Turns the named overrides on or off for card `card` (settings: ["NAME=on|off", ...]) in its record;
    turning gsp_fw_570_190 on first downloads its firmware (so runs work offline). Turning
    gsp_resident_at_exit on for a GB20x card also records bus_master_off_at_exit on, unless this call or the
    record already says it (overrides.resident_default_applies), and says so on stderr. Returns the card's
    overrides. Raises OverrideError (an unknown name or value, a switch the card is not for: the Blackwell
    switches on a card that is not GB20x, sysmem_flush_page on one that is; overrides.arch_problems;
    bus_master_off_at_exit without gsp_resident_at_exit; card_power_page with gsp_resident_at_exit but
    without bus_master_off_at_exit) or what the download raises; nothing is recorded then."""
    recorded = dict(K.card_record(cache, card).get("overrides") or {})
    flags, named = dict(recorded), {}
    for s in settings:
        name, _, value = s.partition("=")
        if value not in ("on", "off"):
            raise O.OverrideError(f"--override takes NAME=on or NAME=off, not {s!r}")
        O.parse_flags({name: True})
        flags[name] = named[name] = value == "on"
    paired = O.resident_default_applies(recorded, named, card[8:12])
    if paired:
        flags[O.BM_EXIT] = True
    O.refuse_unwatched_with_sensors(O.enabled(flags))  # at setup, not at the next run (the 2026-12-29 review)
    wrong = O.arch_problems(O.enabled(flags), card[8:12])
    if wrong:
        raise O.OverrideError(f"card {card} (PCI device {card[8:12]}): {'; '.join(wrong)}")
    O.refuse_bm_without_resident(O.enabled(flags))
    O.refuse_page_resident_without_bm(O.enabled(flags))  # at setup too, naming the switch to turn on
    if flags.get("gsp_fw_570_190"):
        prefetch()
    out = K.update_card_record(cache, card, {"overrides": flags})["overrides"]
    if paired:
        _say(
            f"card {card}: {O.BM_EXIT} turned on with gsp_resident_at_exit (a GB20x card whose GSP stays "
            f"resident); --override {O.BM_EXIT}=off keeps it off. Solvers built before this switch refuse a "
            "record with it: re-pin them (docs/tinygpu.md, Bus mastering off at close)"
        )
    return out


def probe(cache, lister=None):
    """The cards the IOKit listings find (no card is opened), each with what setup recorded under its uuid
    (its name, architecture, memory, overrides) and "needs_setup" when nothing is."""
    records = K.read_records(cache)
    cards = (lister or D.probe)()
    out = []
    for card in cards:
        rec = records["cards"].get(card["uuid"], {})
        row = dict(card)
        row.update({k: rec[k] for k in ("name", "arch", "vram_bytes", "gpu_uuid", "overrides") if k in rec})
        row["needs_setup"] = not rec.get("arch")
        if row["needs_setup"] and records.get("legacy"):
            row["note"] = (row.get("note", "") + "; " if row.get("note") else "") + (
                "the cache has a record from before per-card records: scripts/tinygpu/setup.sh --card "
                + card["uuid"]
                + " --adopt"
            )
        elif row["needs_setup"] and card.get("enclosure_uid"):
            # a record of the same model kept under a uuid that followed the port (the Intel Mac's ...cb02,
            # before the enclosure joins): named, never adopted silently
            olds = K.port_keyed_records(cache, card["uuid"], [c["uuid"] for c in cards])
            if olds:
                row["note"] = (row.get("note", "") + "; " if row.get("note") else "") + (
                    "the cache has a record of the same model under a uuid that followed the port ("
                    + ", ".join(olds)
                    + f"): if it is this card's, scripts/tinygpu/setup.sh --card {card['uuid']} --adopt"
                    + f" --from {olds[0]}"
                )
        out.append(row)
    return out


def _check_record_args(ap, a):
    """Stops with the parser's usage error (exit 2) when --adopt or --override lacks a whole --card uuid, or
    when --from is not a whole uuid given with --adopt."""
    if (a.adopt or a.override) and not is_card_uuid(a.card):
        ap.error("--adopt and --override need --card UUID (a whole uuid: emfdtd --list-devices)")
    if a.adopt_from is not None and not (a.adopt and is_card_uuid(a.adopt_from)):
        ap.error("--from takes a whole card uuid and goes with --adopt")


def main(argv):
    """Command line; returns the exit status."""
    ap = argparse.ArgumentParser(prog="tinygpu_helper", description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--setup", action="store_true")
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--prefetch", action="store_true")
    mode.add_argument("--adopt", action="store_true")
    mode.add_argument("--override", action="append", metavar="NAME=on|off")
    ap.add_argument("--fd-in", type=int)
    ap.add_argument("--fd-out", type=int)
    ap.add_argument("--backend", default="tinygpu", choices=["tinygpu", "reference"])
    ap.add_argument("--cache", default=str(K.default_cache_dir()))
    ap.add_argument("--arch")
    ap.add_argument("--card")  # a card uuid: --serve, --setup, --adopt, --override
    ap.add_argument("--from", dest="adopt_from")  # --adopt: the uuid whose record moves to --card
    ap.add_argument("--no-compile", action="store_true")  # --setup records the card only
    ap.add_argument("--fd-life", type=int)  # used by watchdog.start() before this parser runs
    ap.add_argument("--orphan-grace", type=float)  # likewise (watchdog.DEFAULT_GRACE_SECONDS when absent)
    ap.add_argument("--start-deadline", type=float, default=0.0)
    ap.add_argument("--guard-data")  # --serve: the card guard's data file (data/card_guard.json)
    ap.add_argument("--guard-test-data")  # --serve: a TEST copy of it (tighter only; guard.load_test_data)
    ap.add_argument("--sensor-log")  # --serve: the run folder's card_sensors.jsonl
    a = ap.parse_args(argv)
    if a.probe:
        try:
            print(json.dumps(probe(a.cache)))
        except Exception as e:  # noqa: BLE001 (a failed listing is a failed probe, never an empty one)
            _say(f"probe failed: {type(e).__name__}: {e}")
            return 1
        return 0
    if a.check:
        print(json.dumps(C.run_checks(a.cache, lambda: probe(a.cache))))
        return 0
    _check_record_args(ap, a)
    if a.adopt or a.override:
        try:
            out = (
                adopt(a.cache, a.card, old=a.adopt_from)
                if a.adopt
                else {"overrides": set_overrides(a.cache, a.card, a.override)}
            )
        except Exception as e:  # noqa: BLE001 (report and fail)
            _say(f"{'--adopt' if a.adopt else '--override'} failed: {type(e).__name__}: {e}")
            return 1
        print(json.dumps(out))
        return 0
    if a.prefetch:
        try:
            print(json.dumps({"app_zip": str(C.prefetch())}))
        except Exception as e:  # noqa: BLE001 (report and fail)
            print(f"prefetch failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        return 0
    start_trace(a)
    if a.setup:
        try:
            print(json.dumps(setup(a.cache, a.arch, a.card, compile_kernels=not a.no_compile)))
        except Exception as e:  # noqa: BLE001 (report and fail)
            print(setup_failed_line(e), file=sys.stderr)
            return 1
        return 0
    if a.fd_in is None or a.fd_out is None:
        ap.error("--serve needs --fd-in and --fd-out")
    # A SIGTERM becomes an ordinary exit, so tinygrad's exit handlers still give the card back: a helper
    # killed in the middle of that left the card unbootable until it was reset (2026-12-25, docs/tinygpu.md).
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        hook = W.TestHook.from_environment(P.NAMES)
        apply_test_hook(hook, a.backend)
    except Exception as e:  # noqa: BLE001 (a malformed or ungated test hook: say why, then stop)
        refuse_first_request(a.fd_in, a.fd_out, describe_error(e))
        return 1

    def opener():
        """Opens the device under the start deadline (opening boots the card's GSP: a dead card or a stalled
        server hangs here). The test hook's fail:OPEN fails it first (W.TestHook.at_open)."""
        W.arm(a.start_deadline)
        try:
            W.at_open(hook)
            return D.open_device(
                a.backend,
                a.cache,
                a.card,
                say=_say,
                guard_data=a.guard_data,
                sensor_log=a.sensor_log,
                guard_test_data=a.guard_test_data,
            )
        finally:
            W.disarm()

    device, failure, refusal = open_held(opener)
    if failure is not None:  # no setup, no card, a card that will not boot: say why, then stop
        refuse_first_request(a.fd_in, a.fd_out, failure, guard=refusal)
        return 1
    server = EngineServer(device, hook)
    server.serve(a.fd_in, a.fd_out)
    # the close steps (card_power_page's ordered stop: controls and a 2.5 s check) run with SIGTERM and SIGINT
    # held, so a signal cannot cut them short between "polling off" and "unlinked"; a held signal acts after
    with Q.HeldSignals(say=lambda text: Q._stderr_line(CLOSE_WAITING)):
        finish_serving(server, device)
    # Serving is over and tinygrad gives the card back (the GSP unload): a SIGTERM now would raise inside it,
    # so it is ignored (emfdtd's last resort is SIGKILL, 10 s later). unload_exit_status first runs the
    # power page's check for a page still polled (the close steps skipped), here rather than at exit: a
    # failed unload ends the helper with os._exit below, which skips atexit.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    status = unload_exit_status(_say, hook)
    if status:
        # the card may not have been given back (a card gone mid-unload): a distinct status, so emfdtd prints
        # no card-closed line and the farm stands the eGPU down (docs/farm.md, "An eGPU lost while open")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)
    return 0


# The helper's exit status when the card's unload after serving raised or a step of its close failed
# (finalize_devices): EX_OSERR, not 0, so emfdtd (HelperProcess's destructor) prints no card-closed line.
# tinygrad's own atexit unload cannot say this: an exception in an atexit callback is printed ("Exception
# ignored") and the process still exits 0.
UNLOAD_FAILED_STATUS = Q.CLOSE_FAILED_STATUS


def unload_exit_status(say, hook=None, modules=None):
    """Gives the card back after serving and returns the helper's exit status: 0 when the card was given
    back, UNLOAD_FAILED_STATUS when its unload raised, a close step failed, or a part of a resident power
    page's close was not confirmed. In order: the page's check before the unload
    (power_page.check_at_close: a page still polled; here, not at exit, since a failed unload ends the helper
    with os._exit, which skips atexit: the 2026-12-31 review, finding 3), the unload
    (quiesce.finalize_devices with `say`, the test hook `hook` and, in tests, `modules` for sys.modules),
    the page's check after it (power_page.check_after_unload: bus mastering never read back off), then
    power_page.close_failure, which also holds the page's own stop failure from before the unload
    (finalize_devices clears quiesce.CLOSE_FAILURES when it starts, so the page keeps its own record: the
    review's D1)."""
    PP.check_at_close()
    ok = Q.finalize_devices(say, hook, modules=modules)
    PP.check_after_unload()
    page = PP.close_failure()
    if page is not None:
        say(
            f"the card's close failed (card_power_page: R{PP.CLOSE_RULE} close={page}, the shared data page "
            "on a GSP that stays running was not confirmed stopped): the card may not have been given back"
        )
        ok = False
    return 0 if ok else UNLOAD_FAILED_STATUS


CLOSE_WAITING = (
    "waiting for the card's close steps to finish; press Ctrl-C again to abort now (the card's firmware may "
    "then go on writing its shared data page)"
)


def finish_serving(server, device):
    """After serving: the device's before_close(how it ended) when the run ended normally (QUIT, or emfdtd
    closed the request pipe: the device then keeps it short), never after a device error or a closed reply
    pipe (the card may be gone, or emfdtd killed the run). Returns whether it was called."""
    if server.ended not in ("quit", "eof"):
        return False
    try:
        device.before_close(server.ended)
    except Exception as e:  # noqa: BLE001 (a sensor never fails the exit: tinygrad's unload must still run)
        _say(f"card sensors: the close steps failed ({type(e).__name__}: {e})")
    return True


def start_trace(a):
    """Starts the synced phase trace (EMFDTD_TINYGPU_TRACE; trace.py) for the modes that open a card (--setup,
    --serve) with the process's mode, backend, card and the card's recorded overrides (read best-effort: a
    missing record is the open's to report). Nothing for the other modes or when the variable is unset."""
    if not (a.setup or a.serve):
        return
    overrides = None
    try:
        if a.card:
            overrides = O.enabled(K.card_record(a.cache, a.card).get("overrides"))
    except Exception:  # noqa: BLE001 (the trace must not change what the helper reports)
        overrides = None
    T.start(mode="setup" if a.setup else "serve", backend=a.backend, card=a.card, overrides=overrides)


def apply_test_hook(hook, backend, ip=None):
    """Arms what a test hook needs before the card is opened: for fail:BOOT the forced boot failure
    (quiesce.force_boot_failure; `ip` replaces tinygrad's module in tests). Raises RuntimeError for fail:BOOT
    on a backend that has no boot (the reference device) or without EMFDTD_TINYGPU_TESTING=1."""
    if hook is None or hook.action != "fail" or hook.opcode != "BOOT":  # fail:UNLOAD acts after serving
        return
    if backend != "tinygpu":
        raise RuntimeError(
            f"the fail:BOOT test hook needs --backend tinygpu (not {backend}): only a card boots"
        )
    Q.force_boot_failure(_say, ip=ip)


def setup_failed_line(e):
    """The line --setup prints on stderr when it fails."""
    return f"setup failed: {describe_error(e)}"


def open_held(opener):
    """Runs opener() (opening the device) with SIGTERM and SIGINT held (quiesce.HeldSignals: no handler runs
    in the middle of one of tinygrad's requests); returns (device, None, None), or (None, the error described,
    the guard.GuardRefusal when the card guard refused the card, else None) when it raised an Exception (a
    boot that did not complete has been quiesced by then, inside the open). A signal that came meanwhile acts
    as the open returns, through the restored handler: SIGTERM raises SystemExit(143) from here (the error, if
    the open failed, is printed first), Ctrl-C KeyboardInterrupt."""
    device = failure = refusal = None
    with Q.HeldSignals() as held:
        try:
            device = opener()
        except Exception as e:  # noqa: BLE001 (reported to emfdtd by the caller)
            failure = describe_error(e)
            refusal = e if isinstance(e, G.GuardRefusal) else None
            if held.pending:  # the held signal ends the helper on leaving: the reason goes to stderr first
                _say(failure)
    return device, failure, refusal


def refuse_first_request(fd_in, fd_out, message, guard=None):
    """When the device cannot be opened: answers the first request (emfdtd's HELLO) with an ERROR carrying
    `message`, so the run stops at once with the reason instead of on a closed pipe; also prints it. With
    `guard` (a guard.GuardRefusal: the card guard refused the card before it was opened) the answer is the
    GUARD status with the refusal's words instead (emfdtd exits with the card guard's status, docs/lessons.md
    63)."""
    print(f"tinygpu_helper: {message}", file=sys.stderr)
    try:
        P.read_request(fd_in)
    except EOFError:
        return
    if guard is not None:
        P.write_frame(fd_out, P.GUARD, guard.alarm.words())
    else:
        P.write_frame(fd_out, P.ERROR, message.encode())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
