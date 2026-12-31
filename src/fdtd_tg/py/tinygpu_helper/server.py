"""The helper's side of one run: keeps the run's buffers on a Device and turns protocol commands into kernel
launches. Everything about the layout (sizes, the palette, the tables, the port table, the waveform, the log,
the checkpoint format) is decided in C++ by fdtd_gpu (src/fdtd/device_model.hpp); this side only stores bytes
and runs the step in the order the Vulkan back end does (GpuSolver::step): any queued phasor samples first,
then per step H, E (E_DISP, with the pole terms, for a wideband dielectric run) and, with ports, PORTS and
COUNTER.
"""

import contextlib
import json
import struct
import sys

from . import guard as G
from . import protocol as P
from . import trace as T
from . import watchdog as W

# How often a long run writes a progress line to the trace (seconds of wall time).
PROGRESS_INTERVAL_S = 5.0

STEP_PARAMS_BYTES = 104  # sizeof(fdtd_gpu::StepParams), static_assert in src/shared/fdtd_params.h
PALETTE_FLOATS = 2 * 256  # (ca, cb) x kMaxPalette


class RunError(Exception):
    """A request that does not fit the run (sizes, order); its message goes back to the client."""


class EngineServer:
    """One run on one device, driven by protocol frames."""

    def __init__(self, device, hook=None):
        """Serves `device` (a devices.Device); the run itself starts with INIT. `hook` is the watchdog's test
        hook (watchdog.TestHook) or None."""
        self.dev = device
        self.hook = hook
        self.layout = None
        self.lists = []
        self.queued = []
        self.first_traced = False  # the trace's first_submit/first_launch/first_result lines are written once
        self.steps_done = 0  # steps submitted so far, for the trace's progress lines
        # how serving ended: "quit", "eof" (emfdtd closed the pipe), "device_error", "reply_pipe_closed"
        # (None while serving); the helper touches the card again before its exit only after quit or eof
        self.ended = None

    # ---- commands --------------------------------------------------------------------------------
    def hello(self, payload):
        """HELLO: the device's description as JSON, with the watcher's pid."""
        return [json.dumps(dict(self.dev.info(), watcher=W.watcher_pid())).encode()]

    def sensors(self, payload):
        """SENSORS: the run summary's lines from the card sensors as JSON {lines: [...]} (devices.Device.
        sensor_lines; empty when they are off), and "guard": the card guard's undelivered STOP as integers
        (guard.Guard.pending_stop), so a STOP found after the run's last STEP still stops it. Never an error:
        a failure gives no lines."""
        try:
            lines = list(self.dev.sensor_lines())
        except Exception:  # noqa: BLE001 (a sensor never fails a run; the summary then has no sensor line)
            lines = []
        doc = {"lines": lines}
        guard = getattr(self.dev, "guard", None)
        if guard is not None:
            stop = guard.pending_stop()
            if stop is not None:
                doc["guard"] = stop
        return [json.dumps(doc).encode()]

    def init(self, payload):
        """INIT: the layout, the step parameters and every buffer's initial content (fields default to 0). A
        wideband dielectric run (dispCoefFloats > 0) also sends its dispersion table, and gets a pole state of
        dispStateFloats zeros, as psi starts (src/fdtd/device_model.hpp, kDispHeader)."""
        (jlen,) = struct.unpack_from("<I", payload, 0)
        lay = json.loads(payload[4 : 4 + jlen].decode())
        need = (
            "nodes",
            "pml",
            "portCount",
            "portWords",
            "tableFloats",
            "psiFloats",
            "dispCoefFloats",
            "dispStateFloats",
            "hasFields",
        )
        missing = [k for k in need if k not in lay]
        if missing:
            raise RunError("INIT: the layout lacks {}".format(", ".join(missing)))
        nodes = int(lay["nodes"])
        disp_coef, disp_state = int(lay["dispCoefFloats"]), int(lay["dispStateFloats"])
        if (disp_coef > 0) != (disp_state > 0):
            raise RunError("INIT: a dispersion table without a pole state, or the other way round")
        sizes = (
            [
                STEP_PARAMS_BYTES,
                4 * nodes,
                4 * int(lay["tableFloats"]),
                4 * PALETTE_FLOATS,
                4 * int(lay["portWords"]),
            ]
            + ([4 * disp_coef] if disp_coef else [])
            + ([4 * nodes] * 6 if lay["hasFields"] else [])
        )
        body = memoryview(payload)[4 + jlen :]
        if len(body) != sum(sizes):
            raise RunError(f"INIT: {len(body)} bytes of buffers, expected {sum(sizes)}")
        parts, off = [], 0
        for n in sizes:
            parts.append(body[off : off + n])
            off += n
        self.layout = lay
        d = self.dev
        self.params = d.alloc(STEP_PARAMS_BYTES)
        d.write(self.params, parts[0])
        self.mat = d.alloc(4 * nodes)
        d.write(self.mat, parts[1])
        self.tab = d.alloc(4 * int(lay["tableFloats"]))
        d.write(self.tab, parts[2])
        self.pal = d.alloc(4 * PALETTE_FLOATS)
        d.write(self.pal, parts[3])
        self.words = d.alloc(4 * int(lay["portWords"]), host=True)
        d.write(self.words, parts[4])
        self.psi = d.alloc(4 * int(lay["psiFloats"]))
        first_field = 5
        self.dc = self.ds = None
        if disp_coef:
            self.dc = d.alloc(4 * disp_coef)
            d.write(self.dc, parts[5])
            self.ds = d.alloc(4 * disp_state)  # zeroed, as psi
            first_field = 6
        self.fields = []
        for c in range(6):
            b = d.alloc(4 * nodes)
            if lay["hasFields"]:
                d.write(b, parts[first_field + c])
            self.fields.append(b)
        self.lists, self.queued = [], []
        return []

    def step(self, payload):
        """STEP: writes the port words (counter header, port state, the submission's waveform), runs the
        queued samples and `steps` steps, and returns the port words (state and the E log)."""
        lay = self._need_run()
        (steps,) = struct.unpack_from("<I", payload, 0)
        if not 1 <= steps <= 64:
            raise RunError(f"STEP: {steps} steps; a submission holds 1 to 64 (kMaxStepsPerSubmit)")
        words = memoryview(payload)[4:]
        if len(words) != 4 * int(lay["portWords"]):
            raise RunError(f"STEP: {len(words)} bytes of port words, expected {4 * int(lay['portWords'])}")
        # about every 5 s of wall time a synced line with the steps so far (trace.py; checked per request)
        T.periodic("progress", PROGRESS_INTERVAL_S, steps=self.steps_done)
        self.dev.write(self.words, words)
        launches = self._queued_launches()
        nodes, ports = int(lay["nodes"]), int(lay["portCount"])
        f = self.fields
        common = f + [self.mat, self.tab, self.pal, self.psi, self.params]
        if self.ds is None:
            e_kernel, e_args = "fdtd_e", common
        else:
            e_kernel, e_args = "fdtd_e_disp", common[:-1] + [self.dc, self.ds, self.params]
        for _ in range(steps):
            launches.append(("fdtd_h", common, nodes))
            launches.append((e_kernel, e_args, nodes))
            if ports:
                launches.append(("fdtd_ports", f[:3] + [self.mat, self.pal, self.words, self.params], ports))
                launches.append(("fdtd_counter", [self.words], 1))
        first = not self.first_traced
        if first:  # synced before the first submission, so a freeze in it falls after this line
            self.first_traced = True
            T.phase("first_submit", steps=steps, launches=len(launches))
        self.dev.run(launches)
        self.steps_done += steps
        if first:
            T.phase("first_launch")
        if self.hook:  # the kernels are queued and not yet waited for: a hang here is a hang mid-kernel
            self.hook.reached("STEP")
        out = [self.dev.read(self.words, 4 * int(lay["portWords"]))]
        if first:
            T.phase("first_result")
        return out

    def field(self, payload):
        """FIELD: one field component (0..5 = ex ey ez hx hy hz) as nodes floats."""
        lay = self._need_run()
        (index,) = struct.unpack_from("<I", payload, 0)
        if index > 5:
            raise RunError(f"FIELD: component {index} (0..5)")
        return [self.dev.read(self.fields[index], 4 * int(lay["nodes"]))]

    def add_list(self, payload):
        """ADD_LIST: a phasor list of channels (field id, node) at `freqs` frequencies; returns its id."""
        lay = self._need_run()
        channels, freqs = struct.unpack_from("<II", payload, 0)
        if channels == 0 or freqs == 0:
            raise RunError("ADD_LIST: a list needs at least one channel and one frequency")
        words = bytes(memoryview(payload)[8:])
        if len(words) != 8 * channels:
            raise RunError(f"ADD_LIST: {len(words) // 4} channel words, expected {2 * channels}")
        pairs = struct.unpack(f"<{2 * channels}I", words)
        if max(pairs[0::2]) > 5 or max(pairs[1::2]) >= int(lay["nodes"]):
            raise RunError("ADD_LIST: a channel outside the fields or the grid")
        d = self.dev
        entry = {
            "channels": channels,
            "freqs": freqs,
            "list": d.alloc(len(words)),
            "acc": d.alloc(4 * 4 * channels * freqs),
            "trig": d.alloc(4 * 2 * 2 * freqs),
            "params": d.alloc(8),
        }
        d.write(entry["list"], words)
        d.write(entry["params"], struct.pack("<II", channels, freqs))
        self.lists.append(entry)
        return [struct.pack("<I", len(self.lists) - 1)]

    def accum(self, payload):
        """ACCUM: queues one sample of a list (its trig table: 2 kinds x freqs x (cos, sin) * weight). A list
        with a sample already queued runs that one first, as the Vulkan back end does."""
        (lid,) = struct.unpack_from("<I", payload, 0)
        entry = self._list(lid)
        trig = memoryview(payload)[4:]
        if len(trig) != 4 * 2 * 2 * entry["freqs"]:
            raise RunError(f"ACCUM: {len(trig)} bytes of trig, expected {4 * 4 * entry['freqs']}")
        if lid in self.queued:
            self.dev.run(self._queued_launches())
        self.dev.write(entry["trig"], trig)
        self.queued.append(lid)
        return []

    def phasors(self, payload):
        """PHASORS: runs what is queued, then returns a list's re and im sums (freqs x channels each)."""
        (lid,) = struct.unpack_from("<I", payload, 0)
        entry = self._list(lid)
        if self.queued:
            self.dev.run(self._queued_launches())
        n = 4 * entry["channels"] * entry["freqs"]
        acc = self.dev.read(entry["acc"], 2 * n)
        return [acc[:n], acc[n : 2 * n]]

    def save(self, payload):
        """SAVE: the six fields, psi, a wideband run's pole state and the port words, in the order of the
        "GPUS" checkpoint (checkpoints are refused while phasor lists exist, as in the Vulkan back end; the
        C++ side checks first)."""
        lay = self._need_run()
        if self.lists:
            raise RunError("checkpoints do not cover phasor lists (animation views)")
        n = 4 * int(lay["nodes"])
        state = [self.dev.read(self.ds, 4 * int(lay["dispStateFloats"]))] if self.ds is not None else []
        return (
            [self.dev.read(b, n) for b in self.fields]
            + [self.dev.read(self.psi, 4 * int(lay["psiFloats"]))]
            + state
            + [self.dev.read(self.words, 4 * int(lay["portWords"]))]
        )

    def restore(self, payload):
        """RESTORE: what SAVE returned, back into the buffers."""
        lay = self._need_run()
        if self.lists:
            raise RunError("checkpoints do not cover phasor lists (animation views)")
        n = 4 * int(lay["nodes"])
        psi, words = 4 * int(lay["psiFloats"]), 4 * int(lay["portWords"])
        state = 4 * int(lay["dispStateFloats"]) if self.ds is not None else 0
        if len(payload) != 6 * n + psi + state + words:
            raise RunError(f"RESTORE: {len(payload)} bytes, expected {6 * n + psi + state + words}")
        mv = memoryview(payload)
        for c, b in enumerate(self.fields):
            self.dev.write(b, mv[c * n : (c + 1) * n])
        self.dev.write(self.psi, mv[6 * n : 6 * n + psi])
        if state:
            self.dev.write(self.ds, mv[6 * n + psi : 6 * n + psi + state])
        self.dev.write(self.words, mv[6 * n + psi + state :])
        return []

    # ---- plumbing --------------------------------------------------------------------------------
    HANDLERS = {
        P.HELLO: "hello",
        P.INIT: "init",
        P.STEP: "step",
        P.FIELD: "field",
        P.ADD_LIST: "add_list",
        P.ACCUM: "accum",
        P.PHASORS: "phasors",
        P.SAVE: "save",
        P.RESTORE: "restore",
        P.SENSORS: "sensors",
    }

    def _need_run(self):
        """The layout; raises RunError before INIT."""
        if self.layout is None:
            raise RunError("no run: INIT first")
        return self.layout

    def _list(self, lid):
        """Phasor list `lid`; raises RunError for an unknown id."""
        if lid >= len(self.lists):
            raise RunError(f"no phasor list {lid}")
        return self.lists[lid]

    def _queued_launches(self):
        """The launches of every queued sample, in the order queued (the queue is then empty)."""
        out = []
        for lid in self.queued:
            e = self.lists[lid]
            out.append(
                ("fdtd_accum", self.fields + [e["list"], e["acc"], e["trig"], e["params"]], e["channels"])
            )
        self.queued = []
        return out

    def handle(self, code, payload):
        """Runs one request; returns (status, [reply parts])."""
        name = self.HANDLERS.get(code)
        if name is None:
            return P.ERROR, [f"unknown opcode {code}".encode()]
        if self.hook and code != P.STEP:  # STEP's hook point is inside step(), mid-kernel
            self.hook.reached(P.NAMES[code])
        guard = getattr(self.dev, "guard", None)
        if guard is not None:  # the card guard's refusals (guard.py): a GUARD status with the STOP's words
            if code == P.INIT and not guard.ready() and not guard.wait_first():
                return P.GUARD, [guard.first_refusal().words()]
            if code == P.INIT and guard.stop is not None:  # the first readings were already over a limit
                guard.pending_stop()  # delivered here, as INIT's refusal
                return P.GUARD, [guard.stop.words()]
            if code == P.STEP and guard.refuses_step():  # a STOP delivered, its grace over, emfdtd went on
                return P.GUARD, [guard.stop.words()]
        try:
            reply = P.OK, getattr(self, name)(payload)
        except RunError as e:
            return P.ERROR, [str(e).encode()]
        if guard is not None and code == P.INIT:
            guard.running = True  # R4 is judged on every sample of the run from now on
        try:  # the card guard's samples (a host memory read): a failed sample goes stale, and R4 judges it
            self.dev.poll_sensors(stepping=code == P.STEP)
        except Exception as e:  # noqa: BLE001 (during a run: an R4 STOP, never only a log line)
            with contextlib.suppress(OSError, ValueError):
                print(
                    f"tinygpu_helper: card sensors: a sample failed ({type(e).__name__}: {e})",
                    file=sys.stderr,
                )
            if guard is not None and (guard.running or code == P.STEP):
                guard.force_stop(
                    4, f"the card guard's sampling failed ({type(e).__name__}); the card is unwatched"
                )
        if (
            code == P.STEP
        ):  # every STEP reply ends with the guard's words (none when unguarded or all is well)
            reply = reply[0], list(reply[1]) + [guard.take_words() if guard is not None else G.NONE_WORDS]
        return reply

    def serve(self, fd_in, fd_out):
        """Answers frames until QUIT or the client closes the pipe. A device error (the eGPU gone, a hang) is
        reported to the client and ends the helper: the run cannot continue on a broken device. Each request's
        deadline runs from when it has been read to when its reply is written; waiting for the next request
        has none (an idle helper is not hung). When emfdtd dies, the helper ends here by itself, within
        the watcher's grace: at end of file on its request pipe when idle, or, with a request in flight, once
        the request's kernels are done and its reply finds the pipe closed; it then exits normally, so
        tinygrad gives the card back (a killed helper leaves the card unopenable for a while, docs/PLAN.md
        "Helper watchdog")."""
        try:
            self._serve(fd_in, fd_out)
        except BrokenPipeError:
            self.ended = "reply_pipe_closed"
            with contextlib.suppress(OSError):  # emfdtd's stderr may be gone too
                print("tinygpu_helper: emfdtd closed the reply pipe; exiting", file=sys.stderr)

    def _serve(self, fd_in, fd_out):
        """serve()'s loop; a reply to a closed pipe raises BrokenPipeError (Python ignores SIGPIPE)."""
        while True:
            try:
                code, deadline_ms, payload = P.read_request(fd_in)
            except EOFError:
                T.phase("eof")
                self.ended = "eof"
                return
            if code == P.QUIT:
                # the test hook's QUIT point (crash:QUIT:1: a helper dying as it closes the card)
                if self.hook:
                    self.hook.reached(P.NAMES[code])
                T.phase("quit")
                self.ended = "quit"
                P.write_frame(fd_out, P.OK)
                return
            W.arm(deadline_ms / 1000.0)
            try:
                try:
                    status, parts = self.handle(code, payload)
                except Exception as e:  # noqa: BLE001 (the device failed: say why, then stop)
                    T.phase(
                        "device_error", request=P.NAMES.get(code, str(code)), error=f"{type(e).__name__}: {e}"
                    )
                    self.ended = "device_error"
                    P.write_frame(fd_out, P.ERROR, (f"device error: {type(e).__name__}: {e}").encode())
                    return
                P.write_frame(fd_out, status, *parts)
            finally:
                W.disarm()  # before the next wait and before any exit (tinygrad's exit gives the card back)
