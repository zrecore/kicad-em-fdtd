"""Where the helper's kernels run: one interface, two implementations.

- ReferenceDevice: the kernels' plain-C++ build (kernels.reference_library) on host memory through ctypes. No
  GPU and no tinygrad: the hardware-free reference the tests and the C++ engine's scenarios use, bit-identical
  to the GPU because both are built without FMA contraction (docs/PLAN.md, "TinyGPU back end", advisor change
  2).
- TinyGpuDevice: an NVIDIA eGPU through tinygrad 0.14.0 and TinyGPU. A run is one chained compute queue (exec
  after exec, no barrier between: the spike showed it equals per-call launches bit for bit,
  out/tinygpu-spike/RESULT.md); buffers the host reads every run (the ports words) live in host memory.
"""

import ctypes
import json
import os
import time

from . import boot_trace as BT
from . import checks as C
from . import guard as G
from . import iokit
from . import kernels as K
from . import overrides as O
from . import power_page as PP
from . import quiesce as Q
from . import sensors as S
from . import thermal as TH
from . import trace as T

LOCAL = 256  # threads per block, written into the kernels (blockDim reads 0 under tinygrad's NV runtime)
# A test hook: JSON the reference device reports as its identity ({"gpu_uuid": ...}), so the scenario "a card
# that answers as the wrong card is refused" runs without a card; accepted only with EMFDTD_TINYGPU_TESTING=1.
IDENTITY_HOOK = "EMFDTD_TINYGPU_TEST_IDENTITY"


def reference_identity(environ=None):
    """What the reference device says about itself when opened: its arch and, under IDENTITY_HOOK (with
    EMFDTD_TINYGPU_TESTING=1), the hook's fields. Raises ValueError for a hook set without the testing
    variable or that is not a JSON object."""
    env = os.environ if environ is None else environ
    got = {"arch": "reference"}
    text = env.get(IDENTITY_HOOK)
    if text:
        if env.get("EMFDTD_TINYGPU_TESTING") != "1":
            raise ValueError(f"{IDENTITY_HOOK} is a test hook: it needs EMFDTD_TINYGPU_TESTING=1")
        hook = json.loads(text)
        if not isinstance(hook, dict):
            raise ValueError(f"{IDENTITY_HOOK} must be a JSON object")
        got.update({str(k): v for k, v in hook.items()})
    return got


class Device:
    """A place to keep buffers and run kernels. Handles are opaque; launches are (kernel name, [handles],
    elements) and run in order, each one thread per element."""

    backend = "?"
    name = "?"
    arch = "?"
    vram_bytes = 0
    guard = None  # the card guard (guard.Guard) when the device is watched; the server asks it (server.py)
    unwatched = False  # the card's record says guard_unwatched: no guard, and the summary says so

    def alloc(self, nbytes, host=False):
        """A zeroed buffer of nbytes; `host` asks for memory the host reads without a copy (if the device has
        it)."""
        raise NotImplementedError

    def write(self, handle, data, offset=0):
        """Copies the bytes-like data into the buffer from byte `offset` on."""
        raise NotImplementedError

    def read(self, handle, nbytes):
        """The buffer's first nbytes, after everything run so far has finished."""
        raise NotImplementedError

    def run(self, launches):
        """Runs the launches in order and returns once they are queued (read() waits for them)."""
        raise NotImplementedError

    def before_close(self, ended="quit"):
        """Called once after a run ends normally (`ended`: "quit", or "eof" when emfdtd closed the pipe),
        before the exit gives the device back; nothing here (TinyGpuDevice reads its sensors and stops its
        page)."""

    def poll_sensors(self, stepping=False):
        """Called after every request (`stepping`: it was a STEP); nothing here (TinyGpuDevice samples its
        card_power_page through the card guard)."""

    def sensor_lines(self):
        """The run summary's lines from the card sensors (SENSORS); none here."""
        return []

    def info(self):
        """What HELLO reports: backend, name, arch, vram_bytes, the tinygrad version (or None) and "guard":
        "armed" when the card guard watches the device, "off" otherwise (emfdtd then knows whether a lost
        end-of-run SENSORS reply may have carried a STOP)."""
        return {
            "backend": self.backend,
            "name": self.name,
            "arch": self.arch,
            "vram_bytes": self.vram_bytes,
            "tinygrad": None,
            "guard": "armed" if self.guard is not None else "off",
        }

    def close(self):
        """Gives the device back (the GPU's GSP is torn down when the process exits)."""


class ReferenceDevice(Device):
    """The kernels' C++ build on host memory (ctypes arrays: no numpy, so any Python 3.9+ runs it), launched
    through ctypes."""

    backend = "reference"
    name = "reference (CPU, the TinyGPU kernels' C++ build)"
    arch = "reference"

    def __init__(self, cache, card=None, say=None, guard_data=None, sensor_log=None, guard_test_data=None):
        """Builds or loads the reference library from `cache`. With `card`, checks it as a card would be
        checked after opening (check_identity) against what setup recorded for that uuid; the reference device
        says only its arch ("reference") and, under the test hook IDENTITY_HOOK, a GPU UUID. Under the test
        hook guard.TEST_HOOK (with EMFDTD_TINYGPU_TESTING=1) it also has a fake card page, watched by the card
        guard exactly as a card's (guard.arm with `guard_data` and the TEST copy `guard_test_data`, the stream
        to `sensor_log`), on a fake clock
        that moves the hook's tick_s per request; raises guard.GuardRefusal as a card's open would, ValueError
        for an ungated hook."""
        hook = G.test_hook_source()
        self.lib = ctypes.CDLL(str(K.reference_library(cache)))
        self.fn = {name: getattr(self.lib, "run_" + name) for name in K.KERNELS}
        for f in self.fn.values():
            f.restype = None
        if card is not None:
            check_identity(card, expected_identity(card, K.card_record(cache, card)), reference_identity())
        self.fake_now, self.tick_s = 0.0, 1.0
        if hook is not None:
            source, pci, flags, self.tick_s = hook
            armed = G.arm(flags, pci, guard_data, say, test_path=guard_test_data)
            self.unwatched = armed is None
            if armed is not None:
                data, watts, degc, _kind = armed  # the hook's fake page stands for either source
                self.guard = G.Guard(
                    source,
                    data,
                    pci,
                    stream=sensor_log,
                    say=say,
                    clock=lambda: self.fake_now,
                    sleep=self._advance,
                    rated=(watts, degc),
                )

    def _advance(self, seconds):
        """The fake clock's sleep: moves it on by `seconds`."""
        self.fake_now += seconds

    def poll_sensors(self, stepping=False):
        """Under the sensor hook: the fake clock moves one tick and the guard samples."""
        if self.guard is not None:
            self._advance(self.tick_s)
            self.guard.tick(stepping=stepping)

    def sensor_lines(self):
        """The guard's summary line under the sensor hook (or that the card runs unwatched); none
        otherwise."""
        if self.unwatched:
            return [G.UNWATCHED_LINE]
        return self.guard.summary_lines() if self.guard is not None else []

    def alloc(self, nbytes, host=False):
        """A zeroed host array standing for a device buffer: 8-byte words, so floats and words are aligned."""
        return (ctypes.c_uint64 * ((max(int(nbytes), 4) + 7) // 8))()

    def write(self, handle, data, offset=0):
        """Copies data (bytes-like) into the array at byte `offset`; raises if it does not fit."""
        b = bytes(memoryview(data).cast("B"))
        if offset + len(b) > ctypes.sizeof(handle):
            raise ValueError(
                f"write of {len(b)} bytes at {offset} past a {ctypes.sizeof(handle)}-byte buffer"
            )
        ctypes.memmove(ctypes.addressof(handle) + offset, b, len(b))

    def read(self, handle, nbytes):
        """The array's first nbytes."""
        return ctypes.string_at(ctypes.addressof(handle), int(nbytes))

    def run(self, launches):
        """Calls each kernel's run_ entry once, in order (each loops over its elements)."""
        for name, bufs, elements in launches:
            args = [ctypes.c_void_p(ctypes.addressof(b)) for b in bufs] + [ctypes.c_uint(int(elements))]
            self.fn[name](*args)


class TinyGpuDevice(Device):
    """An NVIDIA eGPU through tinygrad 0.14.0's NV runtime and TinyGPU."""

    backend = "tinygpu"

    def __init__(
        self, cache, card=None, say=None, lister=None, guard_data=None, sensor_log=None, guard_test_data=None
    ):
        """Reads the cubins setup compiled for `card` (a uuid; None: the only attached card), refusing at
        once, before the card is touched, when there are none (a run never compiles) or when the card is not
        the one attached alone (preflight; `lister` replaces the IOKit listing). Then applies the card's
        opt-in overrides (overrides.py) and arms the card guard (guard.arm with the data file `guard_data` and
        its TEST copy `guard_test_data`, used only when no looser;
        raises guard.GuardRefusal, before the card is opened, for a card it cannot watch; its samples go to
        `sensor_log`), opens the card (boots its GSP; one process at a time), checks that
        the card that opened is the one asked for (check_identity: CardMismatch) and loads the cubins. Raises
        RuntimeError if the card is not the architecture setup compiled for. A boot that does not complete
        (tinygrad's Device["NV"] raises) quiesces the card first (quiesce.py) and is raised unchanged; every
        failure after a good open is left to tinygrad's own teardown at exit, as before."""
        card, listed, record, arch = resolve_card(cache, card, lister or iokit.list_cards)
        libs = K.load_cubins(cache, arch)
        self.card = card
        self.overrides = O.install(record.get("overrides"), listed["device"], say=say)
        pci = f"{listed.get('vendor', '10de')}:{listed['device']}"
        armed = G.arm(
            record.get("overrides"), pci, guard_data, say, test_path=guard_test_data
        )  # untouched card
        self.unwatched = armed is None
        from tinygrad.device import BufferSpec, TinyELF
        from tinygrad.device import Device as TgDevice
        from tinygrad.helpers import Target

        self._spec = BufferSpec
        guard = Q.Guard(say=say, blackwell=O.is_blackwell_pci(listed["device"]))
        BT.install()  # the trace's lines inside the boot (only when EMFDTD_TINYGPU_TRACE is set)
        self.dev = traced_boot(guard, lambda: TgDevice["NV"], card=card, overrides=self.overrides)
        impl = self.dev.iface.dev_impl
        self.arch = self.dev.arch
        got = dict(read_pci_identity(self.dev), arch=self.arch)
        if record.get("gpu_uuid"):  # only then is the GSP asked: two cards that differ nowhere else
            try:
                got["gpu_uuid"] = read_gpu_uuid(self.dev)
            except Exception as e:  # noqa: BLE001 (say so; the PCI ids and the one-card preflight still hold)
                if say:
                    say(f"could not read the card's GPU UUID ({type(e).__name__}: {e}); PCI ids only")
        self.gpu_uuid = got.get("gpu_uuid")
        if self.arch != arch:
            raise RuntimeError(
                f"the card is {self.arch} but setup compiled for {arch}: run the TinyGPU setup again"
            )
        check_identity(card, expected_identity(card, record, listed), got)
        self.name = "NVIDIA {} (TinyGPU)".format(getattr(impl, "chip_name", "GPU"))
        self.vram_bytes = int(getattr(impl, "vram_size", 0))
        self._renderer_without_compiler()
        self.prg = {n: self.dev.runtime(TinyELF(lib, n, Target("NV"), ())) for n, lib in libs.items()}
        for n, p in self.prg.items():
            if getattr(p, "max_threads", LOCAL) < LOCAL:  # a raw queue skips NVProgram.__call__'s own check
                raise RuntimeError(f"kernel {n} allows {p.max_threads} threads per block, fewer than {LOCAL}")
        self._host = set()
        # card_sensors (opt-in, read-only): the card's P-state now that it is open and known to be the card
        # asked for; a failed reading is logged and the run goes on (sensors.py)
        self.sensors = S.CardSensors(self.dev, say=say) if "card_sensors" in self.overrides else None
        if self.sensors is not None:
            self.sensors.snapshot("open")
        # card_power_page (opt-in): the GSP's shared data page, polled by the GSP itself; a start that fails
        # is logged and undone as far as it got (stop), and the card guard then has no readings, so its INIT
        # refuses the run (R4). On a GSP that stays running at exit (overrides.resident_page) the page's stop
        # is stricter and a close it cannot confirm raises the card guard's R7 alarm and fails the card's
        # close (power_page.py); a start that fails there fails the open (abandon_failed_start: the stop's
        # waits and the R7 alarm are the close's, not the open's)
        self.power, self._last_poll = None, None
        if "card_power_page" in self.overrides:
            resident = O.resident_page(self.overrides)
            page = PP.PowerPage(
                self.dev,
                say=say,
                keep=O.KEPT_PAGES.append,
                resident=resident,
                send=TH.tinygpu_send(self.dev) if resident else None,  # the stop reads the GSP's status words
                control_timeout_s=page_timeout_s(armed) if resident else None,
            )
            try:
                page.start()
                self.power = page
            except Exception as e:  # noqa: BLE001 (logged; the card guard decides at INIT, R4)
                if resident:
                    raise RuntimeError(
                        f"card_power_page: could not start ({type(e).__name__}: {e}); "
                        + page.abandon_failed_start(e)
                    ) from e
                if say:
                    say(f"card_power_page: could not start ({type(e).__name__}: {e}); no power readings")
                page.stop()
        # the card guard (guard.py): with the page, its samples once a period; without one (a start that
        # failed), no readings, so INIT waits for them and refuses (R4)
        if armed is not None:
            data, watts, degc, kind = armed
            if kind == "control":  # card_temp_control: temperature only, asked once a period (thermal.py)
                r = G.rules(data)
                control = TH.ThermalControl(
                    self.dev,
                    timeout_s=r["temp_control_timeout_s"],
                    plausible_c=r["temperature_plausible_c"],
                    drain_s=r["temp_control_drain_s"],
                    say=say,
                )
                source = TH.TempControlSource(control)
            elif self.power is not None:
                source = G.PageSource(self.power)
            else:
                source = G.ScriptedSource([], empty=True)
            self.guard = G.Guard(source, data, pci, stream=sensor_log, say=say, rated=(watts, degc))

    def poll_sensors(self, stepping=False, every=5.0):
        """With the card guard: its tick (a sample of the page once a period, judged; guard.Guard.tick;
        `stepping`: the request was a STEP). Without it (the page with no guard happens only when a test
        builds one), a sample of the page at most every `every` seconds (a read of host memory, no request to
        the card), logged once a minute (power_page.PowerPage.poll)."""
        if self.guard is not None:
            self.guard.tick(stepping=stepping)
            return
        if self.power is None:
            return
        now = time.monotonic()
        if self._last_poll is None or now - self._last_poll >= every:
            self._last_poll = now
            self.power.poll()

    def sensor_lines(self):
        """For SENSORS, at the end of a run (before QUIT): one line for the run summary, "card sensors:
        P-state P0 at the open; peak 104.7 W average power, 105.1 W instant, 46.4 degC (the card firmware's
        own figures)", with what the switches that are on have read (a fresh sample of the page first); []
        when both are off or nothing was read."""
        parts = []
        if self.sensors is not None:
            opened = self.sensors.readings.get("open", {})
            if "pstate" in opened:
                parts.append(f"P-state {opened['pstate']} at the open")
        if self.power is not None:
            self.power.poll(log_every=float("inf"))
            peaks = self.power.summary()
            if peaks:
                parts.append(f"{peaks} (the card firmware's own figures)")
        guard = self.guard.summary_lines() if self.guard is not None else []
        if self.unwatched:
            guard = [G.UNWATCHED_LINE]
        return (["card sensors: " + "; ".join(parts)] if parts else []) + guard

    def before_close(self, ended="quit"):
        """After a run that ended normally, before tinygrad's unload at exit (best effort, never raises): with
        card_sensors on and `ended` "quit", the card's P-state once more (not after "eof": emfdtd has gone and
        the exit must stay short); with card_power_page on, one last sample, the run's peaks and the page's
        stop (after "eof" without the wait that confirms it, power_page.PowerPage.stop; a page on a GSP that
        stays running at exit is confirmed after "eof" too, by the page itself)."""
        drain = getattr(getattr(self.guard, "source", None), "drain", None)
        if drain is not None:  # a timed-out temperature control's late reply, before any later control
            drain()
        if self.sensors is not None and ended == "quit":
            self.sensors.snapshot("close")
        if self.power is not None:
            if ended == "quit":
                self.power.poll(log_every=0)
                line = self.power.summary()
                if line and self.power.say:
                    self.power.say(f"card sensors over the run: {line}")
            self.power.stop(order=PP.stop_order(), confirm=ended == "quit")
        if self.guard is not None:
            self.guard.close()

    def _renderer_without_compiler(self):
        """Gives the device a renderer that has no compiler, before any program is loaded. tinygrad 0.14.0's
        NVProgram reads dev.renderer (only to ask whether it is NAK); building the default CUDA renderer
        constructs an NVRTCCompiler, which on macOS starts a Docker compile server (compiler_cuda.py) in every
        run, though nothing is compiled. A run must not need Docker (docs/PLAN.md, "TinyGPU back end"), so the
        renderer cache gets a CUDARenderer that is never initialized. Raises RuntimeError if tinygrad would
        still pick another renderer (a DEV or NV_* setting)."""
        from tinygrad.helpers import DEV
        from tinygrad.renderer.cstyle import CUDARenderer

        placeholder = CUDARenderer.__new__(CUDARenderer)  # no __init__: no compiler, no Docker
        self.dev.cached_renderer[(CUDARenderer, DEV.target("NV", arch=self.arch))] = placeholder
        if self.dev.renderer is not placeholder:
            raise RuntimeError("tinygrad chose another renderer for NV (is DEV or an NV_* variable set?)")

    def info(self):
        """HELLO's dict, with tinygrad's version, the card's uuid and GPU UUID (None when not asked) and the
        overrides applied."""
        import importlib.metadata

        d = super().info()
        d["tinygrad"] = importlib.metadata.version("tinygrad")
        d.update(card=self.card, gpu_uuid=self.gpu_uuid, overrides=list(self.overrides))
        return d

    def alloc(self, nbytes, host=False):
        """A device buffer, or host memory the GPU reaches (host=True: read without a DMA), zeroed."""
        n = max(int(nbytes), 4)
        b = self.dev.allocator.alloc(n, self._spec(host=True)) if host else self.dev.allocator.alloc(n)
        if host:
            self._host.add(id(b))
        self.write(b, bytes(n))
        return b

    def write(self, handle, data, offset=0):
        """Host memory: a plain copy; device memory: tinygrad's staged copy (ordered after queued work)."""
        mv = memoryview(data).cast("B")
        if id(handle) in self._host:
            self.dev.synchronize()
            view = handle.cpu_view().view(fmt="B")
            view[offset : offset + len(mv)] = mv
        elif offset == 0:
            self.dev.allocator._copyin(handle, mv)
        else:
            raise ValueError("partial writes go to host buffers only")

    def read(self, handle, nbytes):
        """Waits for queued work, then reads host memory directly or copies device memory out."""
        self.dev.synchronize()
        if id(handle) in self._host:
            return bytes(handle.cpu_view().view(fmt="B")[:nbytes])
        out = bytearray(nbytes)
        self.dev.allocator._copyout(memoryview(out), handle)
        return bytes(out)

    def run(self, launches):
        """One chained queue: every launch after the previous one, one submission (at most a few hundred
        launches, far below the ~6500 the kernel-argument ring holds between synchronizations)."""
        d = self.dev
        q = d.hw_compute_queue_t().wait(d.timeline_signal, d.timeline_value - 1).memory_barrier()
        for name, bufs, elements in launches:
            prg = self.prg[name]
            groups = (int(elements) + LOCAL - 1) // LOCAL
            if groups:
                q.exec(prg, prg.fill_kernargs(tuple(bufs)), (groups, 1, 1), (LOCAL, 1, 1))
        q.signal(d.timeline_signal, d.next_timeline()).submit(d)


def page_timeout_s(armed):
    """How long each power page control on a resident GSP waits for the GSP's answer, in seconds: the card
    guard data's page_control_timeout_s (data/card_guard.json) from guard.arm's answer `armed` (data, watts,
    degc, kind). Raises RuntimeError when the guard is not armed (`armed` None): the page never runs
    unwatched (guard_unwatched refuses card_power_page), so a missing value is not guessed."""
    if armed is None:
        raise RuntimeError(
            "card_power_page on a resident GSP needs the card guard's data (page_control_timeout_s)"
        )
    return G.rules(armed[0])["page_control_timeout_s"]


# The TinyGPU driver's counts asked before each traced open (checks.driver_instances: ps and ioreg by full
# path, 5 s timeout each); looked up at the call, so the tests' autouse fixture (tests/conftest.py) puts a
# fake here and no test reads the real process table or registry.
COUNT_DRIVER_INSTANCES = C.driver_instances


def trace_driver_instances():
    """With the trace on, one driver_instances line with "processes" and "servers" (the TinyGPU driver
    extension's running processes and registered IOUserServer objects, COUNT_DRIVER_INSTANCES), each
    "unknown" when it cannot be read or the counter raises; nothing, and no count, with the trace off.
    Information only, so open outcomes can be set against the count over time (50 of each were running
    when warm opens of an RTX 5070 Ti failed, cause not shown: the M1, 2026-12-31; docs/tinygpu.md, "Is it
    ready?"). Never raises: it must not fail an open."""
    if not T.active():
        return
    try:
        found = COUNT_DRIVER_INSTANCES()
    except Exception:  # noqa: BLE001 (any failure of the count is written as unknown; the open goes on)
        found = {}
    T.phase(
        "driver_instances",
        **{k: "unknown" if found.get(k) is None else found[k] for k in ("processes", "servers")},
    )


def traced_boot(guard, opener, **fields):
    """guard.boot(opener) (the card open and GSP boot) between synced trace lines: the driver's counts
    (trace_driver_instances), then open_begin with `fields` immediately before the open, then open_done, or
    open_failed naming the error (after the quiesce, which runs inside the boot) before the error is raised
    again; both carry the open's host buffers that no stage line inside the boot carried (boot_trace.py).
    Nothing is written, and nothing counted, when the trace is off (trace.py)."""
    trace_driver_instances()
    T.phase("open_begin", **fields)
    BT.take_buffers()  # a stale list from an earlier open is not this one's
    T.boot_window(True)  # boot_trace records the host buffers until the open is over
    try:
        dev = guard.boot(opener)
    except Exception as e:
        T.boot_window(False)
        T.phase("open_failed", error=f"{type(e).__name__}: {e}", buffers=BT.take_buffers())
        raise
    T.boot_window(False)
    T.phase("open_done", arch=getattr(dev, "arch", None), buffers=BT.take_buffers())
    return dev


def open_device(backend, cache, card=None, say=None, guard_data=None, sensor_log=None, guard_test_data=None):
    """The device for `backend` ("tinygpu" or "reference"); `card` is the uuid emfdtd asked for (None: the
    only card set up), checked after opening (check_identity). `say(text)` reports on stderr; `guard_data` is
    the card guard's data file (data/card_guard.json, from emfdtd), `sensor_log` the run folder's
    card_sensors.jsonl (None: no file), `guard_test_data` a TEST copy of the data file (None: none; used
    only when no looser, guard.load_test_data)."""
    if backend == "reference":
        return ReferenceDevice(
            cache,
            card,
            say=say,
            guard_data=guard_data,
            sensor_log=sensor_log,
            guard_test_data=guard_test_data,
        )
    if backend == "tinygpu":
        return TinyGpuDevice(
            cache,
            card,
            say=say,
            guard_data=guard_data,
            sensor_log=sensor_log,
            guard_test_data=guard_test_data,
        )
    raise ValueError(f"unknown backend {backend!r} (tinygpu or reference)")


# The single-device TinyGPU.app (checks.APP_COMMIT) opens the first `tinygpu` service whatever card was asked
# for (out/tinygpu-multi-20261226/PLAN.md, section 2), so with two cards attached a run cannot choose.
ONE_CARD = (
    "only the first card can be used with this TinyGPU.app (it serves one card); unplug the others "
    "(docs/tinygpu.md, one card per Mac)"
)


def probe(lister=iokit.list_cards):
    """The TinyGPU-reachable NVIDIA cards, found by IOKit listings without opening any (the farm lists devices
    before every job; opening one would boot its GSP, collide with a running job on tinygrad's non-waiting
    lock, or make ensure_app() restart the TinyGPU server). Returns iokit.identify()'s dicts (uuid, PCI ids,
    PCIe root, enclosure); raises iokit.ListingError when a listing fails."""
    return lister()


def preflight(card, cards):
    """Before a card is opened: the attached card whose uuid is `card` (None: the only attached card). Raises
    CardMismatch when it is not attached, when its uuid is shared by two attached cards, or when more than one
    card is attached (ONE_CARD)."""
    if len(cards) > 1:
        raise CardMismatch(
            f"{len(cards)} TinyGPU cards are attached ({', '.join(c['uuid'] for c in cards)}): " + ONE_CARD
        )
    if not cards:
        raise CardMismatch("no TinyGPU card is attached (emfdtd --list-devices)")
    if card is not None and cards[0]["uuid"] != card:
        raise CardMismatch(f"the TinyGPU card {card} is not attached; attached: {cards[0]['uuid']}")
    return cards[0]


def resolve_card(cache, card, lister):
    """Before a card is opened: (uuid, its listing row, setup's record for it, its arch). A cache with no
    record at all refuses first, without listing (FileNotFoundError telling to run setup); then the attached
    card is found (preflight: `card`, or the only attached card when `card` is None) and its record is looked
    up by that uuid only, so a card is never opened with another card's arch or overrides (FileNotFoundError
    when it has none: the card needs setup). Raises CardMismatch from preflight."""
    if not K.read_records(cache)["cards"]:
        K.recorded_arch(cache, card)  # raises the setup message (and the adopt hint for a legacy record)
    listed = preflight(card, lister())
    uuid = card or listed["uuid"]
    arch = K.recorded_arch(cache, uuid)
    return uuid, listed, K.card_record(cache, uuid), arch


class CardMismatch(RuntimeError):
    """The card that was opened (or is attached) is not the one asked for."""


def check_identity(card, expected, got):
    """Raises CardMismatch when what the open card says (`got`: vendor, device, subsystem_vendor, subsystem,
    arch, gpu_uuid; None for what it cannot say) contradicts what is known about card `card` (`expected`: the
    same keys, from its uuid, the listing and setup's record). Only keys both sides have are compared."""
    diffs = [
        f"{k} {got[k]} (expected {expected[k]})"
        for k in ("vendor", "device", "subsystem_vendor", "subsystem", "arch", "gpu_uuid")
        if expected.get(k) and got.get(k) and str(expected[k]).lower() != str(got[k]).lower()
    ]
    if diffs:
        raise CardMismatch(
            f"asked for the TinyGPU card {card or '(the one set up)'}, but the card that opened differs: "
            + ", ".join(diffs)
            + " (another card answered: unplug all but the card you mean; docs/tinygpu.md, one card per Mac)"
        )


def expected_identity(card, record, listed=None):
    """What card `card` must say when opened: its vendor and device (from the uuid), its subsystem ids (from
    the listing `listed`, when given), and its arch and GPU UUID (from setup's `record`)."""
    exp = {"arch": record.get("arch"), "gpu_uuid": record.get("gpu_uuid")}
    if card and len(card) == 16 and card.startswith(iokit.UUID_PREFIX):
        exp.update(vendor=card[4:8], device=card[8:12])
    if listed:
        exp.update(subsystem_vendor=listed.get("subsystem_vendor"), subsystem=listed.get("subsystem"))
    return exp


def format_gpu_uuid(raw):
    """NVIDIA's text form of a 16-byte GPU UUID: GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx."""
    h = bytes(raw).hex()
    return f"GPU-{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def read_gpu_uuid(dev):
    """The open card's GPU UUID, asked of its GSP (NV2080_CTRL_CMD_GPU_GET_GID_INFO, the control tinygrad's
    own kernel-driver path uses; 0.14.0's TinyGPU path never asks it)."""
    from tinygrad.runtime.autogen import nv_570 as nv_gpu

    params = nv_gpu.NV2080_CTRL_GPU_GET_GID_INFO_PARAMS(
        flags=nv_gpu.NV2080_GPU_CMD_GPU_GET_GID_FLAGS_FORMAT_BINARY, length=16
    )
    st = dev.iface.rm_control(dev.subdevice, nv_gpu.NV2080_CTRL_CMD_GPU_GET_GID_INFO, params)
    return format_gpu_uuid(st.data[i] for i in range(16))


def read_pci_identity(dev):
    """The open card's PCI ids from its config space (vendor, device, subsystem vendor, subsystem: 4 hex
    digits each)."""
    pci = dev.iface.pci_dev
    ids, sub = pci.read_config(0x00, 4), pci.read_config(0x2C, 4)
    return {
        "vendor": f"{ids & 0xFFFF:04x}",
        "device": f"{ids >> 16 & 0xFFFF:04x}",
        "subsystem_vendor": f"{sub & 0xFFFF:04x}",
        "subsystem": f"{sub >> 16 & 0xFFFF:04x}",
    }
