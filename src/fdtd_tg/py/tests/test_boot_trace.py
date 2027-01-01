"""Step definitions for features/boot_trace.feature: the trace's hooks inside tinygrad's boot
(tinygpu_helper/boot_trace.py) on stand-ins for tinygrad 0.14.0's ip and system modules, read back from the
trace file. No card, GPU or tinygrad is needed."""

import json
import subprocess
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import access_guard as G
from tinygpu_helper import boot_trace as BT
from tinygpu_helper import checks as C
from tinygpu_helper import devices as D
from tinygpu_helper import trace as T

scenarios("features/boot_trace.feature")


def stand_ins(st):
    """Stand-ins for ip (NV_FLCN, NV_FLCN_COT, NV_GSP, NVRpcQueue) and system (RemotePCIDevice and TinyGPU's
    APLRemotePCIDevice), shaped like tinygrad 0.14.0's: NV_FLCN.init_hw runs FWSEC on the GSP falcon, then the
    booter on the SEC2 (ip.py:186-210); NV_GSP.init_hw builds the status queue first (ip.py:510-511)."""

    class NvFlcn:
        """The falcon boot."""

        def __init__(self, nvdev):
            """Of a device."""
            self.nvdev = nvdev

        def init_hw(self):
            """FWSEC-FRTS on the GSP falcon, then the booter on the SEC2."""
            self.falcon, self.sec2 = 0x110000, 0x840000
            self.execute_hs(self.falcon, 0x1000, 0, 0x100)
            self.execute_hs(self.sec2, 0x2000, 0, 0x100, mailbox=0x3000)

        def execute_hs(self, base, img_paddr, code_off, data_off, mailbox=None):
            """One HS ucode on falcon `base`; the booter fails when the scenario says so."""
            if base == self.sec2 and st.get("booter_fails"):
                raise RuntimeError(st["booter_fails"])
            return (0, 0) if mailbox is not None else None

    class NvFlcnCot(NvFlcn):
        """GB20x: the FSP boot."""

        def init_hw(self):
            """The FSP message."""

    class NvRpcQueue:
        """An RPC queue; the status queue waits for the GSP to initialize it."""

        def __init__(self, gsp, view, completion_q_view=None):
            """Waits (instantly here)."""
            self.view = view

    class NvGsp:
        """GSP-RM's start."""

        def __init__(self, nvdev):
            """Of a device."""
            self.nvdev = nvdev

        def init_hw(self):
            """The status queue comes up first."""
            self.stat_q = ip.NVRpcQueue(self, "stat", "cmd")

    class RemotePCIDevice:
        """A TinyGPU connection."""

        def reset(self):
            """The server's reset of the card."""

        def alloc_sysmem(self, size, vaddr=0, contiguous=False):
            """Host memory and its pages."""
            return bytearray(size), list(st.get("pages", [0x5000]))

    class APLRemotePCIDevice(RemotePCIDevice):
        """TinyGPU's own alloc_sysmem."""

        def alloc_sysmem(self, size, vaddr=0, contiguous=False):
            """Host memory and its pages (from the table at the mapping's head)."""
            return bytearray(size), list(st.get("pages", [0x5000]))

    ip = types.SimpleNamespace(NV_FLCN=NvFlcn, NV_FLCN_COT=NvFlcnCot, NV_GSP=NvGsp, NVRpcQueue=NvRpcQueue)
    system = types.SimpleNamespace(RemotePCIDevice=RemotePCIDevice, APLRemotePCIDevice=APLRemotePCIDevice)
    return ip, system


def _seams(ip, system):
    """Everything the boot hooks may replace."""
    return (
        ip.NV_FLCN.__dict__["init_hw"],
        ip.NV_FLCN.__dict__["execute_hs"],
        ip.NV_FLCN_COT.__dict__["init_hw"],
        ip.NV_GSP.__dict__["init_hw"],
        ip.NVRpcQueue.__dict__["__init__"],
        system.RemotePCIDevice.__dict__["reset"],
        system.RemotePCIDevice.__dict__["alloc_sysmem"],
        system.APLRemotePCIDevice.__dict__["alloc_sysmem"],
    )


@pytest.fixture
def st(tmp_path, monkeypatch):
    """The scenario's state; the trace closed after."""
    monkeypatch.setattr(G, "CURRENT", None)
    s = {"tmp": tmp_path, "trace": tmp_path / "trace.jsonl"}
    yield s
    T.stop()


def _start_trace(st):
    """EMFDTD_TINYGPU_TRACE names the scenario's file (no atexit hook)."""
    T.start(environ={T.ENV: str(st["trace"])}, sync=lambda fd: None, at_exit=False, mode="test")


def _lines(st):
    """The trace file's lines as dicts."""
    return [json.loads(line) for line in st["trace"].read_text().splitlines()]


def _stages(st):
    """The phases other than start."""
    return [r["phase"] for r in _lines(st) if r["phase"] != "start"]


def prep_booter(dev):
    """Stands for tinygrad's call site of a boot buffer (ip.py:171-183): one 16 KiB host buffer."""
    return dev.alloc_sysmem(0x4000)


class Guard:
    """quiesce.Guard as traced_boot uses it: boot(opener)."""

    def boot(self, opener):
        """Runs the open."""
        return opener()


def _boot(st, extra=None, after_booter=None):
    """devices.traced_boot around a stand-in open: the PCI reset, `extra(dev)`, the falcon work,
    `after_booter(dev)`, the GSP start; keeps what it raised."""
    ip, system = st["ip"], st["system"]

    def opener():
        """The stand-in open."""
        dev = system.APLRemotePCIDevice()
        dev.reset()
        if extra:
            extra(dev)
        ip.NV_FLCN(None).init_hw()
        if after_booter:
            after_booter(dev)
        ip.NV_GSP(None).init_hw()
        st["dev"] = dev
        return types.SimpleNamespace(arch="sm_89")

    try:
        D.traced_boot(Guard(), opener)
    except RuntimeError as e:
        st["error"] = e


# ---- givens --------------------------------------------------------------------------------
@given("the trace is on and the boot hooks are installed on stand-ins for tinygrad")
def _g_installed(st):
    """Trace on; hooks on the stand-ins (tinygrad's files taken as 0.14.0's)."""
    _start_trace(st)
    st["ip"], st["system"] = stand_ins(st)
    assert BT.install(ip=st["ip"], system=st["system"], files_ok=True)


@given(parsers.parse('the booter fails with "{message}"'))
def _g_booter_fails(st, message):
    """The SEC2's HS ucode raises, as tinygrad's assert does (ip.py:207)."""
    st["booter_fails"] = message


@given("stand-ins for tinygrad and no trace")
def _g_no_trace(st):
    """No trace open."""
    st["ip"], st["system"] = stand_ins(st)
    st["before"] = _seams(st["ip"], st["system"])


@given("the trace is on")
def _g_trace_on(st):
    """Trace on, stand-ins fresh."""
    _start_trace(st)
    st["ip"], st["system"] = stand_ins(st)
    st["before"] = _seams(st["ip"], st["system"])


# ---- whens ---------------------------------------------------------------------------------
@when("a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start")
def _w_boot(st):
    """The open between traced_boot's lines."""
    _boot(st)


@when(
    "a stand-in boot allocates a 16 KiB buffer whose pages are 0x1000, 0x2000, 0x3000 and 0x9000 from "
    "prep_booter before the booter, and a 4 KiB buffer after it"
)
def _w_alloc(st):
    """One boot buffer from prep_booter before the booter, one 4 KiB buffer after it."""
    st["pages"] = [0x1000, 0x2000, 0x3000, 0x9000]
    _boot(st, extra=prep_booter, after_booter=lambda dev: dev.alloc_sysmem(0x1000))


@when("two more buffers are allocated after the open")
def _w_late(st):
    """Run-time host buffers (PCIIface.alloc, system.py:273)."""
    st["dev"].alloc_sysmem(0x1000)
    st["dev"].alloc_sysmem(0x1000)


@when("the helper's trace finishes at exit")
def _w_finish(st):
    """What the atexit hook runs."""
    T.finish()


@when("the boot hooks are asked to install")
def _w_install_off(st):
    """install() with no trace open."""
    st["installed"] = BT.install(ip=st["ip"], system=st["system"], files_ok=True)


@when("the boot hooks are asked to install on a tinygrad whose files are not 0.14.0's")
def _w_install_bad(st):
    """install() with tinygrad's files differing."""
    st["installed"] = BT.install(ip=st["ip"], system=st["system"], files_ok=False)


# ---- thens ---------------------------------------------------------------------------------
@then(parsers.parse("the trace's stage lines are {names}"))
def _t_stages(st, names):
    """In order."""
    want = [n.strip() for n in names.replace(" and ", ", ").split(",")]
    assert _stages(st) == want, _lines(st)


@then(parsers.parse("the trace's stage lines end with {a} and {b}"))
def _t_stages_end(st, a, b):
    """The last stage reached, then the failure."""
    assert _stages(st)[-2:] == [a, b], _lines(st)
    assert "booter_done" not in _stages(st)


@then("no line was written per buffer")
def _t_no_buffer_lines(st):
    """The buffers only ride on lines that are written anyway."""
    assert _stages(st) == [
        "driver_instances",
        "open_begin",
        "pci_reset_done",
        "booter_begin",
        "booter_done",
        "gsp_status_queue_up",
        "open_done",
        "exit",
    ], _lines(st)


def _row(st, phase):
    """The trace line of `phase`."""
    return next(r for r in _lines(st) if r["phase"] == phase)


@then(
    "the booter_begin line lists one buffer of 16384 bytes, ranges 0x1000-0x4000 and 0x9000-0xa000, from "
    "prep_booter"
)
def _t_buffers_before_booter(st):
    """Size, the contiguous runs of its pages, and where tinygrad asked for it."""
    bufs = _row(st, "booter_begin")["buffers"]
    assert len(bufs) == 1, bufs
    assert bufs[0]["size"] == 16384 and bufs[0]["ranges"] == [["0x1000", "0x4000"], ["0x9000", "0xa000"]], (
        bufs
    )
    assert "prep_booter" in bufs[0]["site"], bufs


@then("the open_done line lists the 4096-byte buffer allocated after the booter")
def _t_buffers_after_booter(st):
    """The rest of the open's buffers ride on open_done."""
    bufs = _row(st, "open_done")["buffers"]
    assert [b["size"] for b in bufs] == [4096], bufs


@then("the exit line counts 2 buffers allocated after the open")
def _t_late(st):
    """Counted, not written."""
    assert _lines(st)[-1]["phase"] == "exit" and _lines(st)[-1]["sysmem_allocs_after_open"] == 2


@then("nothing of tinygrad's stand-ins was replaced")
def _t_untouched(st):
    """Every seam as it was."""
    assert not st["installed"] and _seams(st["ip"], st["system"]) == st["before"]


@then(parsers.parse('the trace has a boot_hooks_skipped line naming "{text}"'))
def _t_skipped(st, text):
    """Said in the trace."""
    rows = [r for r in _lines(st) if r["phase"] == "boot_hooks_skipped"]
    assert len(rows) == 1 and text in rows[0]["why"], _lines(st)


# ---- the driver's counts before the open ---------------------------------------------------
@given(
    parsers.parse("the TinyGPU driver has {processes:d} processes running and {servers:d} servers registered")
)
def _g_counts(st, monkeypatch, processes, servers):
    """The counter answers with these counts."""
    monkeypatch.setattr(D, "COUNT_DRIVER_INSTANCES", lambda: {"processes": processes, "servers": servers})


@given("a TinyGPU driver counter that records each time it is asked")
def _g_recording_counter(st, monkeypatch):
    """The counter notes each call in st["counted"]."""
    st["counted"] = []

    def count():
        """Records the call; answers 1 and 1."""
        st["counted"].append(1)
        return {"processes": 1, "servers": 1}

    monkeypatch.setattr(D, "COUNT_DRIVER_INSTANCES", count)


def _fake_run(answers):
    """A stand-in for subprocess.run answering by the tool's file name: a str is its stdout (exit 0), an int
    its exit status, an exception instance is raised."""

    def run(cmd, **kwargs):
        """One command's answer."""
        answer = answers[cmd[0].rsplit("/", 1)[-1]]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, int):
            return subprocess.CompletedProcess(cmd, answer, stdout="", stderr="failed")
        return subprocess.CompletedProcess(cmd, 0, stdout=answer, stderr="")

    return run


# A ps listing with two TinyGPU driver processes (synthetic folder id; the executable as macOS names it).
DEXT = "/Library/SystemExtensions/00000000-0000-0000-0000-000000000001/org.tinygrad.tinygpu.driver2.dext"
PS_TWO = f"  101 {DEXT}/org.tinygrad.tinygpu.driver2\n  102 {DEXT}/org.tinygrad.tinygpu.driver2\n"


def _raises():
    """A counter that fails outright (as a bug in it would)."""
    raise RuntimeError("the counter failed")


# How each named problem reaches the counter: the real driver_instances over failing fake tools (a missing
# tool raises FileNotFoundError, a slow one TimeoutExpired, a failed one returns its status), or a counter
# that raises.
COUNT_PROBLEMS = {
    "ps is missing and ioreg times out": lambda: C.driver_instances(
        run=_fake_run(
            {"ps": FileNotFoundError("/bin/ps"), "ioreg": subprocess.TimeoutExpired("/usr/sbin/ioreg", 5)}
        )
    ),
    "ps lists 2 TinyGPU driver processes and ioreg exits 1": lambda: C.driver_instances(
        run=_fake_run({"ps": PS_TWO, "ioreg": 1})
    ),
    "the driver counter itself raises": _raises,
}


@given(parsers.re("(?P<problem>" + "|".join(COUNT_PROBLEMS) + ")"))
def _g_count_problem(st, monkeypatch, problem):
    """The counter meets the named problem (COUNT_PROBLEMS)."""
    monkeypatch.setattr(D, "COUNT_DRIVER_INSTANCES", COUNT_PROBLEMS[problem])


@then(parsers.parse("the trace's stage lines start with {a} and {b} and end with {c}"))
def _t_stages_start(st, a, b, c):
    """The count came first, the open began after it and finished."""
    stages = _stages(st)
    assert stages[:2] == [a, b] and stages[-1] == c, _lines(st)


@then(parsers.parse("the driver_instances line has processes {processes} and servers {servers}"))
def _t_counts_line(st, processes, servers):
    """The line's counts: numbers as numbers, "unknown" as written."""
    line = next(r for r in _lines(st) if r["phase"] == "driver_instances")

    def want(v):
        """The expected value of one count."""
        return int(v) if v.isdigit() else v

    assert (line["processes"], line["servers"]) == (want(processes), want(servers)), line


@then("the driver counter was not asked")
def _t_not_counted(st):
    """With the trace off there is no count (it would only delay the open) and no trace file."""
    assert st["counted"] == [] and not st["trace"].exists(), st["counted"]
