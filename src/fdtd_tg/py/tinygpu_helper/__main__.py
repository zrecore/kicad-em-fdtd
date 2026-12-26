"""The TinyGPU helper's command line (docs/tinygpu.md):

  python -m tinygpu_helper --serve --fd-in N --fd-out M [--fd-life L [--orphan-grace G]] [--start-deadline S]
                           [--backend tinygpu|reference] [--cache DIR]
  python -m tinygpu_helper --setup [--arch sm_89] [--cache DIR]   # compile the kernels once (Docker), record
  the card
  python -m tinygpu_helper --probe [--cache DIR]                  # list the cards without opening them (JSON)
  python -m tinygpu_helper --check [--cache DIR]                  # is this Mac ready? (JSON; opens no card)
  python -m tinygpu_helper --prefetch                             # seed tinygrad's TinyGPU.app zip cache

--serve is what emfdtd starts: frames on fds N and M (protocol.py), logs on stderr; with --fd-life the
read end of emfdtd's lifeline pipe, watched by a watcher process forked first thing (watchdog.py), and a
deadline of S seconds for opening the device. --probe never opens a
card: the farm lists devices before every job (docs/PLAN.md, "TinyGPU back end", advisor change 5). Exit
status 0, or 2 on bad arguments, 1 on a failed setup or prefetch (--check exits 0 and says in its JSON).
--setup without --arch opens the card, so it first takes emfdtd's TinyGPU lock (checks.card_turn).
"""

import sys

# The watcher is forked before anything else is imported (watchdog.py says why): this module imports only what
# the interpreter loaded at startup.
from . import watchdog as W

W.start(sys.argv[1:])

import argparse  # noqa: E402 (after the fork, on purpose)
import json  # noqa: E402
import pathlib  # noqa: E402
import signal  # noqa: E402

from . import checks as C  # noqa: E402
from . import devices as D  # noqa: E402
from . import kernels as K  # noqa: E402
from . import protocol as P  # noqa: E402
from .server import EngineServer  # noqa: E402


def _exit_on_sigterm(signum, frame):
    """SIGTERM handler: raises SystemExit (status 143, as a shell reports SIGTERM) so atexit handlers run."""
    sys.exit(128 + signum)


def setup(cache, arch):
    """Compiles every kernel for the card (its architecture read from the card unless `arch` is given) and
    records the card's name, architecture and memory next to the cubins; returns the record."""
    record = {}
    if arch is None:  # open the card itself (no cubins are needed for that) to read its architecture
        with C.card_turn(lambda text: print(text, file=sys.stderr)):
            from tinygrad.device import Device as TgDevice

            d = TgDevice["NV"]
            impl = d.iface.dev_impl
            arch = d.arch
            record = {
                "name": "NVIDIA {} (TinyGPU)".format(getattr(impl, "chip_name", "GPU")),
                "vram_bytes": int(getattr(impl, "vram_size", 0)),
            }
    K.compile_cubins(cache, arch)
    record["arch"] = arch
    path = pathlib.Path(cache) / K.DEVICE_RECORD
    path.write_text(json.dumps(record, indent=1))
    return record


def probe(cache):
    """The cards an IOKit scan finds, with what setup recorded about them (their name, architecture and
    memory)."""
    rec = K.read_record(cache)
    return [dict(card, **rec) for card in D.probe()]


def main(argv):
    """Command line; returns the exit status."""
    ap = argparse.ArgumentParser(prog="tinygpu_helper", description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--setup", action="store_true")
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--prefetch", action="store_true")
    ap.add_argument("--fd-in", type=int)
    ap.add_argument("--fd-out", type=int)
    ap.add_argument("--backend", default="tinygpu", choices=["tinygpu", "reference"])
    ap.add_argument("--cache", default=str(K.default_cache_dir()))
    ap.add_argument("--arch")
    ap.add_argument("--fd-life", type=int)  # used by watchdog.start() before this parser runs
    ap.add_argument("--orphan-grace", type=float)  # likewise (watchdog.DEFAULT_GRACE_SECONDS when absent)
    ap.add_argument("--start-deadline", type=float, default=0.0)
    a = ap.parse_args(argv)
    if a.probe:
        print(json.dumps(probe(a.cache)))
        return 0
    if a.check:
        print(json.dumps(C.run_checks(a.cache, D.probe)))
        return 0
    if a.prefetch:
        try:
            print(json.dumps({"app_zip": str(C.prefetch())}))
        except Exception as e:  # noqa: BLE001 (report and fail)
            print(f"prefetch failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        return 0
    if a.setup:
        try:
            print(json.dumps(setup(a.cache, a.arch)))
        except Exception as e:  # noqa: BLE001 (report and fail)
            print(f"setup failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        return 0
    if a.fd_in is None or a.fd_out is None:
        ap.error("--serve needs --fd-in and --fd-out")
    # A SIGTERM becomes an ordinary exit, so tinygrad's exit handlers still give the card back: a helper
    # killed in the middle of that left the card unbootable until it was reset (2026-12-25, docs/tinygpu.md).
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        hook = W.TestHook.from_environment(P.NAMES)
        W.arm(a.start_deadline)  # opening boots the card's GSP: a dead card or a stalled server hangs here
        try:
            device = D.open_device(a.backend, a.cache)
        finally:
            W.disarm()
    except Exception as e:  # noqa: BLE001 (no setup, no card, a card that will not boot: say why, then stop)
        refuse_first_request(a.fd_in, a.fd_out, f"{type(e).__name__}: {e}")
        return 1
    EngineServer(device, hook).serve(a.fd_in, a.fd_out)
    # Serving is over and the interpreter's exit (tinygrad giving the card back) follows: a SIGTERM now would
    # raise inside those exit handlers, so it is ignored (emfdtd's last resort is SIGKILL, 10 s later).
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    return 0


def refuse_first_request(fd_in, fd_out, message):
    """When the device cannot be opened: answers the first request (emfdtd's HELLO) with an ERROR carrying
    `message`, so the run stops at once with the reason instead of on a closed pipe; also prints it."""
    print(f"tinygpu_helper: {message}", file=sys.stderr)
    try:
        P.read_request(fd_in)
    except EOFError:
        return
    P.write_frame(fd_out, P.ERROR, message.encode())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
