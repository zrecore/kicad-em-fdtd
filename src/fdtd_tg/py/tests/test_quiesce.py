"""Step definitions for features/quiesce.feature (tinygpu_helper/quiesce.py and the places that call it): a
fake card records, in one ordered list, every config read and write, every register write and read, its close
and the helper's replies, so the order of the quiesce's steps is checked without a card, a GPU or tinygrad.
The fake ops_nv module stands for tinygrad's (the one name the guard replaces, NVDev); the run scenarios drive
the real EngineServer over real pipes."""

import os
import struct
import types

import numpy as np
import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import devices as D
from tinygpu_helper import protocol as P
from tinygpu_helper import quiesce as Q
from tinygpu_helper import server as S

from support import Run

scenarios("features/quiesce.feature")

WRITES = ("config write", "register write")


class FakePci:
    """tinygrad's PCI device object as the guard uses it: config space reads and writes (write_config_flush
    writes, then reads back, as tinygrad's PCIDevice does), and close() for the end of the connection."""

    def __init__(self, events, command, config_fails=False):
        """`events` is the shared ordered list; `command` what PCI_COMMAND reads; `config_fails` makes every
        config write raise (a server that refuses it)."""
        self.events, self.command, self.config_fails = events, command, config_fails

    def read_config(self, offset, size):
        """PCI_COMMAND's value (the only register the guard reads)."""
        self.events.append(("config read", offset, size))
        return self.command

    def write_config_flush(self, offset, value, size):
        """Records the write (or raises when config writes fail), then reads back."""
        if self.config_fails:
            raise RuntimeError("RPC failed: config write refused")
        self.events.append(("config write", offset, value, size))
        self.command = value

    def close(self):
        """The helper lets go of the card (its socket closes and the server frees its memory)."""
        self.events.append(("close",))


class FakeNVDev:
    """The base the guard subclasses, standing for tinygrad's NVDev: maps BAR0 (mmio) and then boots, which
    raises `boot_error` when the scenario set one; wreg and rreg record into the card's ordered list."""

    boot_error = None
    fmc_boot = False

    def __init__(self, pci_dev):
        """Keeps the PCI device and a register file, then boots (raising boot_error when set)."""
        self.pci_dev, self.mmio, self.regs = pci_dev, object(), {}
        if self.boot_error is not None:
            raise self.boot_error

    def wreg(self, addr, value):
        """A BAR0 register write."""
        self.pci_dev.events.append(("register write", addr, value))
        self.regs[addr] = value

    def rreg(self, addr):
        """A BAR0 register read (what was last written, as the ENGINE registers do)."""
        self.pci_dev.events.append(("register read", addr))
        return self.regs.get(addr, 0)

    def fini(self):
        """tinygrad's GSP unload at exit."""
        self.pci_dev.events.append(("gsp unload",))


class FakeCardDevice(D.Device):
    """A helper device for EngineServer on a fake card that opened under the guard: buffers in host memory,
    run() does nothing except raise at the `fail_at`-th call, quiesce() goes to the guard as TinyGpuDevice's
    does."""

    backend = "fake"

    def __init__(self, guard, fail_at=None):
        """Serves through `guard` (already bound to the fake card); run number `fail_at` (1-based) raises."""
        self.guard, self.fail_at, self.runs = guard, fail_at, 0

    def alloc(self, nbytes, host=False):
        """A zeroed bytearray."""
        return bytearray(max(int(nbytes), 4))

    def write(self, handle, data, offset=0):
        """Copies bytes in."""
        b = bytes(memoryview(data).cast("B"))
        handle[offset : offset + len(b)] = b

    def read(self, handle, nbytes):
        """The first nbytes."""
        return bytes(handle[: int(nbytes)])

    def run(self, launches):
        """Counts the submission; raises a device fault at the fail_at-th."""
        self.runs += 1
        if self.runs == self.fail_at:
            raise RuntimeError("Device fault detected")

    def quiesce(self, why):
        """As TinyGpuDevice.quiesce."""
        self.guard.quiesce(why)


@pytest.fixture
def st():
    """The scenario's state: the card's ordered events, the helper's log lines, the fake ops_nv module and
    whether tinygrad's exit teardown was skipped."""
    s = {"events": [], "log": [], "forgot": [], "blackwell": False, "boot_error": None, "config_fails": False}
    yield s
    for fd in s.get("fds", ()):
        os.close(fd)


def _guard(st):
    """A guard logging into the state, with the fake card's teardown switch."""
    return Q.Guard(say=st["log"].append, blackwell=st["blackwell"], forget=lambda: st["forgot"].append(1))


def _ops(st):
    """A fake ops_nv module whose NVDev boots as the scenario says."""
    base = type("NVDev", (FakeNVDev,), {"boot_error": st["boot_error"]})
    return types.SimpleNamespace(NVDev=base)


def _logged(st, text):
    """Whether a log line contains `text`."""
    return any(text in line for line in st["log"])


def _writes(st):
    """The writes and the close, in order (reads left out)."""
    return [e for e in st["events"] if e[0] in WRITES + ("close", "frame")]


# ---- givens --------------------------------------------------------------------------------
@given(parsers.re(r"a fake (?P<kind>Ada|Blackwell) card whose PCI_COMMAND reads (?P<value>0x[0-9a-f]+)"))
def _g_card(st, kind, value):
    """An Ada (AD10x) or Blackwell (GB20x) card with that PCI_COMMAND value."""
    st["blackwell"] = kind == "Blackwell"
    st["command"] = int(value, 16)


@given(parsers.parse('its GSP boot fails with "{message}"'))
def _g_boot_fails(st, message):
    """The boot raises as tinygrad's does when the GSP does not answer."""
    st["boot_error"] = RuntimeError(message)


@given("its GSP boot is interrupted by a SIGTERM")
def _g_boot_sigterm(st):
    """The helper's SIGTERM handler raises SystemExit(143) in the middle of the boot."""
    st["boot_error"] = SystemExit(143)


@given("its config writes fail")
def _g_config_fails(st):
    """Every config write raises."""
    st["config_fails"] = True


@given("no card is attached")
def _g_no_card(st):
    """No card: nothing will be built."""
    st["command"] = None


@given(parsers.parse("a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads {value}"))
def _g_serving(st, value):
    """A fake card opened under the guard without error, and pipes for one EngineServer."""
    st["command"] = int(value, 16)
    guard = _guard(st)
    st["pci"] = FakePci(st["events"], st["command"])
    ops = _ops(st)
    with guard.watch("open", ops_nv=ops):
        ops.NVDev(st["pci"])
    st["guard"] = guard


# ---- whens ---------------------------------------------------------------------------------
@when("the helper opens it under the quiesce guard")
def _w_open(st):
    """Opens the fake card as TinyGpuDevice does (the guard around the open), keeps what is raised, and closes
    the card afterwards, as the helper's exit does."""
    guard = _guard(st)
    st["guard"] = guard
    pci = FakePci(st["events"], st["command"], st["config_fails"])
    ops = _ops(st)
    try:
        with guard.watch("the card failed while it was being opened", ops_nv=ops):
            ops.NVDev(pci)
    except BaseException as e:  # noqa: BLE001 (the scenario checks what came out)
        st["raised"] = e
    finally:
        pci.close()
    assert ops.NVDev.__name__ == "NVDev", "the guard must give tinygrad its class back"


@when(parsers.parse('the helper\'s open fails with "{message}" before reaching the card'))
def _w_open_fails_early(st, message):
    """An open that fails before tinygrad builds anything (as preflight's CardMismatch would)."""
    guard = _guard(st)
    st["guard"] = guard
    try:
        with guard.watch("the card failed while it was being opened", ops_nv=_ops(st)):
            raise D.CardMismatch(message)
    except D.CardMismatch as e:
        st["raised"] = e
    st["expected"] = M.describe_error(D.CardMismatch(message))


@when("the helper quiesces the card a second time")
def _w_again(st):
    """A second quiesce, after the card was closed (only "already done" may happen)."""
    events_before = len(st["events"])
    st["guard"].quiesce("again")
    assert len(st["events"]) == events_before


def _serve(st, requests, fail_at=None):
    """Runs one EngineServer on the fake card over real pipes with `requests` [(opcode, payload)] already
    written and the request pipe then closed; replies are read back into st["replies"]. P.write_frame is
    wrapped so every reply also lands in the card's ordered list."""
    c2h_r, c2h_w = os.pipe()
    h2c_r, h2c_w = os.pipe()
    st["fds"] = [c2h_r, h2c_r]
    for code, payload in requests:
        P.write_request(c2h_w, code, 0, payload)
    os.close(c2h_w)
    real = S.P.write_frame

    def recording(fd, code, *parts):
        """The server's reply, recorded in order, then written."""
        st["events"].append(("frame", code, b"".join(bytes(memoryview(p).cast("B")) for p in parts)))
        real(fd, code, *parts)

    S.P.write_frame = recording
    try:
        S.EngineServer(FakeCardDevice(st["guard"], fail_at)).serve(c2h_r, h2c_w)
    finally:
        S.P.write_frame = real
        os.close(h2c_w)
    st["replies"] = []
    while True:
        try:
            st["replies"].append(P.read_frame(h2c_r))
        except EOFError:
            break


def _run_requests(steps):
    """HELLO, INIT of a small synthetic run (no CPML: small enough for the pipe's buffer) and `steps`
    STEPs."""
    run = Run(nn=(6, 5, 4), pml=0)
    words = run.port_table()
    out = [(P.HELLO, b""), (P.INIT, run.init_payload())]
    for s in range(steps):
        out.append((P.STEP, struct.pack("<I", 1) + run.waveform(words, s, 1).astype(np.float32).tobytes()))
    return out


@when(parsers.parse('the second STEP of a run fails on the card with "{message}"'))
def _w_run_fails(st, message):
    """HELLO, INIT, two STEPs; the second STEP's submission raises (fake card's run number 2)."""
    _serve(st, _run_requests(2), fail_at=2)


@when("a run of two STEPs succeeds and emfdtd sends QUIT")
def _w_run_ok(st):
    """HELLO, INIT, two STEPs that succeed, then QUIT."""
    _serve(st, _run_requests(2) + [(P.QUIT, b"")])


# ---- thens ---------------------------------------------------------------------------------
_ORDER = {
    "bus master off": ("config write", Q.PCI_COMMAND),
    "gsp": ("register write", Q.GSP_FALCON_ENGINE, 1),
    "sec2": ("register write", Q.SEC2_FALCON_ENGINE, 1),
}


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then 1 written to 0x8403c0, then its close"
    )
)
def _t_full_order(st, value):
    """Bus master off (the other bits kept), GSP reset, SEC2 reset, close: in that order and nothing else."""
    assert _writes(st) == [
        ("config write", Q.PCI_COMMAND, int(value, 16), 2),
        _ORDER["gsp"],
        _ORDER["sec2"],
        ("close",),
    ]


@then("the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close")
def _t_falcons_only(st):
    """No config write got through; both falcon resets did, before the close."""
    assert _writes(st) == [_ORDER["gsp"], _ORDER["sec2"], ("close",)]


@then(parsers.re(r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then its close"))
def _t_bus_master_only(st, value):
    """Bus master off and the close, no register write."""
    assert _writes(st) == [("config write", Q.PCI_COMMAND, int(value, 16), 2), ("close",)]


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then 1 written to 0x8403c0, then the ERROR reply"
    )
)
def _t_run_order(st, value):
    """The replies before the failure, then bus master off, GSP reset, SEC2 reset, then the ERROR frame."""
    tail = _writes(st)[-4:]
    assert tail[:3] == [("config write", Q.PCI_COMMAND, int(value, 16), 2), _ORDER["gsp"], _ORDER["sec2"]]
    assert tail[3][:2] == ("frame", P.ERROR)
    assert all(e[0] == "frame" and e[1] == P.OK for e in _writes(st)[:-4])


@then(parsers.parse('the ERROR reply reads "{text}"'))
def _t_error_text(st, text):
    """The reply emfdtd gets is the device error's own text (the farm's markers read it), nothing added."""
    status, payload = st["replies"][-1]
    assert status == P.ERROR
    assert payload.decode() == text


@then("the error the helper reports is the boot's own, unchanged")
def _t_boot_error(st):
    """The very exception the boot raised, so describe_error reports what it reported before the quiesce."""
    assert st["raised"] is st["boot_error"]
    assert M.describe_error(st["raised"]) == "RuntimeError: " + str(st["boot_error"])


@then("the error the helper reports is the open's own, unchanged")
def _t_open_error(st):
    """The open's own error, described as before."""
    assert M.describe_error(st["raised"]) == st["expected"]


@then(parsers.parse('the helper logged "{first}" and "{second}"'))
def _t_logged_two(st, first, second):
    """Both lines are in the log."""
    assert _logged(st, first) and _logged(st, second), st["log"]


@then("tinygrad's own exit teardown of the card is skipped")
def _t_teardown_skipped(st):
    """The card was taken out of tinygrad's exit teardown once."""
    assert st["forgot"] == [1]


@then("tinygrad's own exit teardown of the card still runs")
def _t_teardown_runs(st):
    """The card stays in tinygrad's exit teardown, and the recorded NVDev's fini still unloads the GSP."""
    assert st["forgot"] == []
    assert not st["guard"].quiesced
    st["guard"].impl.fini()
    assert st["events"][-1] == ("gsp unload",)


@then("the helper logged why bus master could not be turned off")
def _t_logged_bm_failed(st):
    """The failed step is named with its exception."""
    assert _logged(st, "bus master could not be turned off (RuntimeError: RPC failed: config write refused)")


@then("nothing was written to any card")
def _t_nothing_written(st):
    """No config or register write at all (replies may be there)."""
    assert [e for e in st["events"] if e[0] in WRITES] == []


@then("the helper logged that the quiesce was skipped because no card was opened")
def _t_logged_skipped(st):
    """The skip is said, with the reason."""
    assert _logged(st, "quiesce: skipped, no card was opened"), st["log"]
    assert st["forgot"] == []


@then("the helper logged why the falcons were not held in reset")
def _t_logged_blackwell(st):
    """The GB20x skip is said."""
    assert _logged(st, "GSP and SEC2 not held in reset: a GB20x card boots through its FSP"), st["log"]


@then("the helper logged that the card did not answer its config read")
def _t_logged_absent(st):
    """The all-ones read is said, and nothing was written to PCI_COMMAND."""
    assert _logged(st, "the card did not answer its config read (0xffff)"), st["log"]


@then("the card saw its close only")
def _t_close_only(st):
    """Not a single config or register access, read or write: only the close."""
    assert st["events"] == [("close",)]


@then("the SystemExit is what the helper raises, unchanged")
def _t_sigterm_raised(st):
    """The very SystemExit, so the helper still exits with status 143."""
    assert st["raised"] is st["boot_error"] and st["raised"].code == 143


@then("the helper logged that the quiesce was not attempted and why")
def _t_logged_not_attempted(st):
    """The skip names the interruption and the untrusted socket; tinygrad's teardown is left as it was."""
    assert _logged(st, "quiesce: not attempted: SystemExit interrupted the open"), st["log"]
    assert _logged(st, "its socket cannot be trusted"), st["log"]
    assert st["forgot"] == [] and not st["guard"].quiesced
