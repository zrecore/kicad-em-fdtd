"""The card's power, temperature and P-state from its GSP firmware's shared data page (RM user shared data,
class NV00DE): the card_power_page switch (per card, off by default; stage 2 of the card sensors,
docs/tinygpu.md "Card sensors").

How: the helper takes one 4 KiB host page from tinygrad's own allocator (as sysmem_flush_page does), zeroes it
and keeps it for the process's life, then tells the GSP its bus address
(NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA, 0x20800afe, { NvU64 physAddr }) and asks it to refresh the
power, thermal and perf sections every POLL_MS (NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL,
0x20800aff, { NvU64 polledDataMask; NvU32 pollFrequencyMs }, 16 bytes). Reading the page then costs no request
to the card. This is what NVIDIA's own driver does in GSP-client mode (open-gpu-kernel-modules 570.144,
src/nvidia/src/kernel/gpu/gpu_user_shared_data.c: _gpushareddataInitGsp, _gpushareddataSendDataPollRpc).

The stop, before the page may be freed: polling off (mask 0), then the page unlinked (INIT_USER_SHARED_DATA
with physAddr 0, "0 to de-initialize", ctrl2080internal.h; measured on the M1 2026-12-28: sent first with
polling on, it did not stop the writes, so polling off and the stillness check are what is relied on), then
tinygrad's unload, then the card's bus mastering off (overrides.bus_master_off_at_close), and only then does
the TinyGPU server free the page (the helper's exit). A GSP unload that fails at exit stops tinygrad's
teardown before bus mastering goes off. A helper killed outright (SIGKILL, the watchdog's _exit) runs none of
this, and the signed TinyGPU driver does not turn bus mastering off when its connection ends (watchdog.py), so
the firmware may then write a page the server has freed; only the IOMMU's unmapping would stop it (inferred,
not shown). This is why the switch is off by default and refused on an Intel Mac.

On a GB20x card whose GSP stays running at exit (gsp_resident_at_exit) nothing unloads the GSP, so the page is
allowed there only with bus_master_off_at_exit on too (overrides.refuse_page_resident_without_bm). The hard
guarantee is then two facts read in the sources, not the stop: bus mastering goes off at the close, before the
TinyGPU server frees the page, and the next open resets the card before it turns bus mastering back on
(tinygrad 0.14.0 nvdev.py:105-111). The stop is detection (out/power-page-gb20x/DESIGN.md, private). With
`resident` it is stricter: it also runs after end of file (the GSP stays up), and after the timestamp check a
second window must find the whole 464-byte struct unchanged, so a section the firmware writes outside polling
(cl00de.h's "non-polled data": bar1MemoryInfo, pmaMemoryInfo, shadowErrCont) also fails it. A close that
cannot be confirmed prints the card guard's STOP marker for rule R7 (close_alarm; again only for a more
serious part of the close) and fails the card's close: the helper exits 71 (__main__.unload_exit_status reads
close_failure), so emfdtd prints no card-closed line and a farm worker stands the card down as a lost card,
with R7's advice. A start that fails on such a card fails the open instead (abandon_failed_start).

Layout (464 bytes, every section a volatile NvU64 lastModifiedTimestamp then its data): read with clang's
offsetof against NVIDIA's own headers (cl00de.h, nvfixedtypes.h at 570.144; out/telemetry-20261228/build/
offsets.c; LAYOUT). At 570.190, the firmware gsp_fw_570_190 boots, the layout is the same: cl00de.h at the
tag 570.190 of NVIDIA/open-gpu-kernel-modules (SHA-256 3c2ab679...ff7771) is byte-identical to 570.144's,
and ctrl2080internal.h differs by one line that neither control uses (NV2080_CTRL_INTERNAL_GRMGR_PARTITION_
MAX_TYPES); checked 2026-12-31 (out/nvidia-570.190-headers/RESULT.md, private). A timestamp of 0 means
"not available", all ones "being written: read again"; values at or above RUSD_SEQ_START are sequence numbers
whose low bit is set while written. A section is read as NVIDIA's RUSD_READ_DATA does: timestamp, data,
timestamp again, up to 10 tries. A zeroed page is never read as 0 W or 0 degrees: such a section is "not
available".
"""

import atexit
import contextlib
import ctypes
import os
import struct
import sys
import time

from . import quiesce as Q
from . import thermal as TH
from . import trace as T

NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA = 0x20800AFE
NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL = 0x20800AFF
POLL_CLOCK, POLL_PERF, POLL_MEMORY, POLL_POWER, POLL_THERMAL, POLL_PCI = 0x1, 0x2, 0x4, 0x8, 0x10, 0x20
POLL_MASK = POLL_PERF | POLL_POWER | POLL_THERMAL  # only what we use: a light load on the GSP
POLL_MS = 1000
# The stop's waits, in poll periods: 2.5 leaves room for a late poll (how late the firmware's polls can be
# under load is not measured; shorten only after recording the intervals during a long solve: the Intel
# session's review, 2026-12-28). It puts about 2.5 s on every run's close.
SETTLE_PERIODS = 2.5
PAGE_BYTES = 0x1000
# sizeof(NV00DE_SHARED_DATA), and where each of its sections starts (its lastModifiedTimestamp) by cl00de.h's
# member name: clang's sizeof and offsetof against NVIDIA's cl00de.h at 570.144 (out/telemetry-20261228/build/
# offsets.c); test_power_page.py pins every value, written from that run's output.
SHARED_DATA_BYTES = 464
LAYOUT = {
    "bar1MemoryInfo": 0,
    "pmaMemoryInfo": 16,
    "shadowErrCont": 40,
    "grInfo": 56,
    "clkPublicDomainInfos": 72,
    "clkThrottleReason": 96,
    "perfDevUtil": 112,
    "memEcc": 160,
    "perfCurrentPstate": 264,
    "powerLimitGpu": 280,
    "temperatures": 296,
    "memRowRemap": 328,
    "avgPowerUsage": 368,
    "instPowerUsage": 392,
    "pciBusData": 416,
}

# A close that was not confirmed on a card whose GSP stays resident is the card guard's rule R7 (guard.py's
# list; CLOSE_RULE is its one definition in the helper, and a plugin scenario pins the farm worker's
# GUARD_CLOSE_RULE to it). Its marker has the form of emfdtd's own card guard lines ("emfdtd card-guard:
# rule=R<n> key=int ..."; src/app/card_guard.cpp cardGuardMarker), printed by the helper itself: the close
# runs after QUIT's reply, where nothing reaches emfdtd any more (out/power-page-gb20x/DESIGN.md F6).
# Integers only (docs/lessons.md 63); `close` says which part was not confirmed.
CLOSE_RULE = 7
CLOSE_STOP_UNCONFIRMED = 1  # the page's stop (polling off, unlinked, then still) was not shown
CLOSE_STEPS_SKIPPED = 2  # the process leaves serving with the page still polled: the stop never ran
CLOSE_BUS_MASTER = 3  # bus mastering was not confirmed off at the close of a card whose page was used
# The parts of the close from least to most serious: the stop is detection only, a stop that never ran shows
# even less, and bus mastering off is the hard guarantee that a freed page stays unwritten on a resident GSP
# (the module docstring). A marker is printed again only for a part more serious than any printed before, so a
# failed stop never hides a later bus mastering failure (the 2026-12-31 review, finding 4).
CLOSE_SEVERITY = (CLOSE_STOP_UNCONFIRMED, CLOSE_STEPS_SKIPPED, CLOSE_BUS_MASTER)
CLOSE_MARKER = "emfdtd card-guard: rule=R{rule} close={code}"
CLOSE_TEXT = (
    "CARD GUARD STOP (R{rule}): the eGPU's shared data page was not confirmed stopped at the close "
    "({detail}); its GSP stays running, so switch the enclosure OFF before the card is used again"
)
# This process's close state. It is kept here, apart from quiesce.CLOSE_FAILURES, because finalize_devices
# clears that list when the unload starts, after the page's stop has run (the 2026-12-31 review, D1):
# the most serious part recorded (`worst`) and printed (`printed`), whether a page was ever started on a
# resident GSP (`resident_used`), whether bus mastering read back off since (`bus_master_off`), the resident
# pages started (`pages`, for check_at_close), whether that check ran (`checked`: the exit check is then a
# no-op) and whether check_after_unload ran (`unloaded`: the exit backstop is then a no-op).
_CLOSE = {}


def reset_close_state():
    """Forgets this process's close state (at import; in tests, each scenario is a fresh helper)."""
    _CLOSE.clear()
    _CLOSE.update(
        worst=None,
        printed=None,
        resident_used=False,
        bus_master_off=False,
        pages=[],
        checked=False,
        unloaded=False,
    )


reset_close_state()


def _rank(code):
    """`code`'s place in CLOSE_SEVERITY (-1 for None)."""
    return -1 if code is None else CLOSE_SEVERITY.index(code)


def close_alarm(code, detail, stream=None):
    """Records that part `code` (one of CLOSE_*) of a resident page's close was not confirmed, which fails the
    card's close (close_failure; the helper then exits 71). When `code` is more serious than every part
    printed before (CLOSE_SEVERITY), also prints the card guard's R7 STOP marker (CLOSE_MARKER) and the line
    for people (CLOSE_TEXT with `detail`) on `stream` (default sys.stderr: emfdtd's stderr, which a farm
    worker reads), with the trace line card_close_alarm. Returns whether it printed. Never raises (a closed
    stderr is ignored)."""
    if _rank(code) > _rank(_CLOSE["worst"]):
        _CLOSE["worst"] = code
    if _rank(code) <= _rank(_CLOSE["printed"]):
        return False
    _CLOSE["printed"] = code
    T.phase("card_close_alarm", rule=CLOSE_RULE, close=code, detail=detail)
    with contextlib.suppress(OSError, ValueError):
        out = sys.stderr if stream is None else stream
        print(CLOSE_MARKER.format(rule=CLOSE_RULE, code=code), file=out, flush=True)
        print(CLOSE_TEXT.format(rule=CLOSE_RULE, detail=detail), file=out, flush=True)
    return True


def close_failure():
    """The most serious part of a resident page's close this process could not confirm (a CLOSE_* code), or
    None when nothing failed."""
    return _CLOSE["worst"]


def resident_page_used():
    """Whether this process started a page on a card whose GSP stays resident (PowerPage with `resident`)."""
    return _CLOSE["resident_used"]


def note_bus_master_off():
    """Records that bus mastering read back off at the close (overrides.bm_off_at_exit_close)."""
    _CLOSE["bus_master_off"] = True


def check_at_close():
    """Before the card's unload (__main__.unload_exit_status, so a failed unload's _exit cannot skip it): for
    each page started on a resident GSP that is still polled, the R7 alarm (PowerPage.check_still_polled).
    The exit check is a no-op from then on. Never raises."""
    _CLOSE["checked"] = True
    for page in list(_CLOSE["pages"]):
        with contextlib.suppress(Exception):
            page.check_still_polled()


def check_after_unload():
    """After the card's unload: when a page was started on a resident GSP and bus mastering never read back
    off (its close failed, or the unload raised before the falcon's fini_hw reached it), the R7 alarm
    CLOSE_BUS_MASTER. The exit backstop is a no-op from then on. Never raises."""
    _CLOSE["unloaded"] = True
    if _CLOSE["resident_used"] and not _CLOSE["bus_master_off"]:
        close_alarm(
            CLOSE_BUS_MASTER, "bus mastering was not confirmed off: the unload failed or did not reach it"
        )


def _exit_check_after_unload():
    """check_after_unload at exit, unless the helper's own close already ran it."""
    if not _CLOSE["unloaded"]:
        check_after_unload()


def exit_backstop(exit=os._exit, streams=None):
    """At the process's exit when the helper's own close never ran check_after_unload (an exit through atexit:
    a failed open's `return 1`, a SIGTERM's SystemExit while serving or held during the close steps):
    check_after_unload (once: with the trace on, trace.finish has run it already, through before_finish, so
    its card_close_alarm line is written before the trace closes), and when any part of a resident page's
    close failed, flushes `streams` (default sys.stdout and sys.stderr) and ends the process with
    quiesce.CLOSE_FAILED_STATUS (71) through `exit` (os._exit; a stand-in in tests), as the helper's own close
    does. After the helper's own close it adds nothing: a failed close ended the process with os._exit there
    (no atexit), and a clean one left no failure. Registered with atexit when this module is imported, which
    is before tinygrad's device module is (it is imported lazily, devices.py, and no helper module imports it
    at module level: a helper scenario pins that), and atexit runs the last registered first: so this runs
    after tinygrad's own atexit unload, whose falcon fini_hw turns bus mastering off (the 2026-12-31 second
    review, finding 1). Never raises."""
    _exit_check_after_unload()
    if close_failure() is None:
        return
    for stream in (sys.stdout, sys.stderr) if streams is None else streams:
        with contextlib.suppress(Exception):
            stream.flush()
    exit(Q.CLOSE_FAILED_STATUS)


atexit.register(exit_backstop)
T.before_finish(_exit_check_after_unload)  # the trace's exit runs before the backstop: keep the alarm's line


TIMESTAMP_INVALID = 0
TIMESTAMP_WRITE_IN_PROGRESS = 0xFFFFFFFFFFFFFFFF
SEQ_START = 0xFF00000000000000

# section -> (offset of its timestamp, struct format of the data after it); the offsets are LAYOUT's
SECTIONS = {
    "clk_throttle": (LAYOUT["clkThrottleReason"], "<I"),  # reasonMask
    "perf_util": (LAYOUT["perfDevUtil"], "<II"),  # gpuPercentBusy, memoryPercentBusy (engUtil unused)
    "pstate": (LAYOUT["perfCurrentPstate"], "<I"),  # currentPstate (NV2080_CTRL_PERF_PSTATES_* bit)
    "power_limit": (LAYOUT["powerLimitGpu"], "<II"),  # requestedmW, enforcedmW
    "temperature_gpu": (LAYOUT["temperatures"], "<i"),  # NvTemp: signed 24.8 fixed point, degrees C x 256
    "avg_power": (LAYOUT["avgPowerUsage"], "<III"),  # averageGpuPower, averageModulePower, averageMemoryPower
    "inst_power": (LAYOUT["instPowerUsage"], "<III"),  # instGpuPower, instModulePower, instCpuPower (mW)
}
WATCHED = ("clk_throttle", "pstate", "temperature_gpu", "avg_power", "inst_power")  # POLL_MASK's sections
# Every section of NV00DE_SHARED_DATA as (offset, name) in offset order, from LAYOUT, so a change the resident
# stop's whole-struct check finds is named by section ("shadowErrCont@40"): whether it is a section written
# outside polling or a late write to a polled one tells an attended session what failed.
ALL_SECTIONS = tuple(sorted((offset, name) for name, offset in LAYOUT.items()))


def changed_sections(first, second):
    """The sections whose bytes differ between two reads of the struct, as "name@offset" in offset order
    (ALL_SECTIONS: the section a changed byte falls in)."""
    out = []
    for i, (start, name) in enumerate(ALL_SECTIONS):
        end = ALL_SECTIONS[i + 1][0] if i + 1 < len(ALL_SECTIONS) else SHARED_DATA_BYTES
        if first[start:end] != second[start:end]:
            out.append(f"{name}@{start}")
    return out


THROTTLE_REASONS = {  # RUSD_CLK_THROTTLE_REASON_* (cl00de.h)
    0x1: "gpu idle",
    0x2: "application clocks",
    0x4: "software power cap",
    0x8: "hardware slowdown",
    0x10: "sync boost",
    0x20: "software thermal slowdown",
    0x40: "hardware thermal slowdown",
    0x80: "hardware power brake",
    0x100: "display clocks",
}


def data_valid(stamp):
    """RUSD_SEQ_DATA_VALID: a polled timestamp that is set, or an even sequence number."""
    if stamp < SEQ_START:
        return stamp != TIMESTAMP_INVALID
    return stamp & 1 == 0


def read_section(read, name, tries=10):
    """(timestamp, values) of section `name` read through `read(offset, size) -> bytes` (the page) as
    RUSD_READ_DATA does; None when the section is not available (timestamp 0) or kept changing for `tries`
    reads."""
    off, fmt = SECTIONS[name]
    size = struct.calcsize(fmt)
    for _ in range(tries):
        (t0,) = struct.unpack("<Q", read(off, 8))
        if t0 == TIMESTAMP_WRITE_IN_PROGRESS:
            continue
        if not data_valid(t0):
            return None
        values = struct.unpack(fmt, read(off + 8, size))
        (t1,) = struct.unpack("<Q", read(off, 8))
        if t1 == t0:
            return t0, values
    return None


def throttle_names(mask):
    """The names of the clock-cut reasons set in `mask`, lowest bit first; unknown bits as hex."""
    names = [n for bit, n in THROTTLE_REASONS.items() if mask & bit]
    rest = mask & ~sum(THROTTLE_REASONS)
    return names + ([f"{rest:#x}"] if rest else [])


class InitParams(ctypes.Structure):
    """NV2080_CTRL_INTERNAL_INIT_USER_SHARED_DATA_PARAMS: NvU64 physAddr (8 bytes; 0 unlinks the page)."""

    _fields_ = [("physAddr", ctypes.c_uint64)]


class PollParams(ctypes.Structure):
    """NV2080_CTRL_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL_PARAMS: NvU64 polledDataMask, NvU32 pollFrequencyMs
    (16 bytes with the struct's 8-byte alignment, as tinygrad 0.14.0's autogen struct)."""

    _fields_ = [("polledDataMask", ctypes.c_uint64), ("pollFrequencyMs", ctypes.c_uint32)]


def timed_out(error):
    """Whether `error` is tinygrad's timeout waiting for the GSP's reply (ip.py:91, "Timeout waiting for RPC
    response for command N"): after one, the stop sends no further control, since each would wait another 10 s
    and, after end of file, the watcher's grace (30 s, watchdog.DEFAULT_GRACE_SECONDS) also has to cover the
    unload."""
    return isinstance(error, RuntimeError) and "Timeout waiting for RPC response" in str(error)


def stamps_still(before, after):
    """Whether the firmware stopped writing between two reads of the watched timestamps: every one either went
    to 0 (TIMESTAMP_INVALID: the firmware clearing the section as it stops, seen at every stop on the M1,
    2026-12-28) or stayed the same valid value. A changed value, all ones (a write in progress) or an odd
    sequence number (also in progress), even if unchanged, means it is still writing (the Intel session's
    review, 2026-12-28)."""
    return not any(a != TIMESTAMP_INVALID and (a != b or not data_valid(a)) for a, b in zip(after, before))


def watched_stamps(read):
    """The timestamps of the polled sections we ask for, in SECTIONS' order (raw, whatever their state): what
    the stop compares to tell whether the firmware still writes the page."""
    return [struct.unpack("<Q", read(SECTIONS[n][0], 8))[0] for n in WATCHED]


def sample(read):
    """One reading of the page through `read(offset, size)`: a dict with only what is available (a section
    whose timestamp is 0 or that kept changing is left out, never read as 0): power_w (average GPU board
    power), module_power_w, inst_power_w, temperature_c, pstate ("P0".."P15"), clocks_cut (reason names),
    power_limit_w (enforced), gpu_busy_percent."""
    out = {}
    s = read_section(read, "avg_power")
    if s:
        out["power_w"], out["module_power_w"] = s[1][0] / 1000.0, s[1][1] / 1000.0
    s = read_section(read, "inst_power")
    if s:
        out["inst_power_w"] = s[1][0] / 1000.0
    s = read_section(read, "temperature_gpu")
    if s:
        out["temperature_c"] = s[1][0] / 256.0
    s = read_section(read, "pstate")
    if s:
        value = s[1][0]
        if value and not value & (value - 1) and value <= 0x8000:
            out["pstate"] = f"P{value.bit_length() - 1}"
    s = read_section(read, "clk_throttle")
    if s:
        out["clocks_cut"] = throttle_names(s[1][0])
    s = read_section(read, "power_limit")
    if s and s[1][1]:
        out["power_limit_w"] = s[1][1] / 1000.0
    s = read_section(read, "perf_util")
    if s:
        out["gpu_busy_percent"] = s[1][0]
    return out


def describe(reading):
    """One short line for a sample: "52.3 W, 61.5 degC, P0, clocks cut: none" (missing items left out;
    "nothing available yet" for an empty sample). Plain ASCII: the line goes to logs."""
    parts = []
    if "power_w" in reading:
        parts.append(f"{reading['power_w']:.1f} W")
    if "temperature_c" in reading:
        parts.append(f"{reading['temperature_c']:.1f} degC")
    if "pstate" in reading:
        parts.append(reading["pstate"])
    if "clocks_cut" in reading:
        parts.append("clocks cut: " + (", ".join(reading["clocks_cut"]) or "none"))
    return ", ".join(parts) or "nothing available yet"


class PowerPage:
    """The shared data page of one open card, from start() to stop(). `dev` is tinygrad's NVDevice (rm_control
    on dev.subdevice; the page from dev.iface.dev_impl.pci_dev.alloc_sysmem), `say(text)` logs, `keep(view)`
    holds the page for the process's life (overrides.KEPT_PAGES: the TinyGPU server frees it only when the
    helper's connection closes), `sleep` and `clock` are time.sleep and time.monotonic (stand-ins in tests).
    `resident`: the card's GSP stays running at exit (gsp_resident_at_exit with bus_master_off_at_exit,
    overrides.resident_page): the stop always checks, also compares the whole struct, and a close it cannot
    confirm raises the R7 alarm and fails the card's close (close_alarm); `at_exit` registers the exit check
    (atexit.register; a stand-in in tests). `send` (with `resident`): thermal.tinygpu_send(dev)'s send(cmd,
    params bytes, timeout_ms) -> (status word, params, reply's control, reply's size), through which the
    start's and the stop's controls go so the GSP's own status for each is read (tinygrad's rm_control
    drops it, ip.py:571-582); `control_timeout_s` is how long each of them waits for the GSP (the card guard
    data's page_control_timeout_s; required with `send`: ValueError without it). Every method but start()
    is best effort and never raises."""

    def __init__(
        self,
        dev,
        say=None,
        keep=None,
        sleep=time.sleep,
        clock=time.monotonic,
        resident=False,
        at_exit=atexit.register,
        send=None,
        control_timeout_s=None,
    ):
        """Nothing is sent to the card until start(). Raises ValueError for `send` without a positive
        `control_timeout_s`."""
        if send is not None and not (control_timeout_s and control_timeout_s > 0):
            raise ValueError(
                "card_power_page: the GSP's status path needs page_control_timeout_s (card guard data)"
            )
        self.dev, self.say = dev, say or (lambda text: None)
        self.keep, self.sleep, self.clock = keep or (lambda view: None), sleep, clock
        self.resident, self.at_exit, self.send = resident, at_exit, send
        self.control_timeout_ms = int(round(control_timeout_s * 1000)) if send is not None else None
        self.open_failed = False  # the start failed and the open with it (abandon_failed_start)
        self.statuses = {}  # the GSP's status word for each stop control sent through `send` (cmd -> int)
        self.start_statuses = {}  # the same for the start's controls (control hex -> answer; with `send`)
        self.changed = []  # the sections the resident stop's whole-struct window found changed (name@offset)
        self.stops = 0  # how many times stop() ran its controls (the exit check tells skipped from failed)
        self.view = self.addr = None
        self.polling = False
        self.samples, self.peak, self.last_logged = 0, {}, None
        # whether the firmware was seen writing the page: a watched timestamp valid and changed between two
        # reads. The link and poll controls return nothing to check (tinygrad raises only for a failed RPC
        # header), so until this is seen nothing says the page is live, and a still page proves nothing.
        self.alive, self.last_stamps = False, None
        self.stamps = {}  # the watched sections' raw timestamps at the last poll (the card guard's freshness)

    def _note(self, stamps):
        """Records the watched timestamps of a read; sets `alive` when one is valid and differs from the read
        before."""
        if self.last_stamps is not None and any(
            data_valid(new) and new != old for new, old in zip(stamps, self.last_stamps)
        ):
            self.alive = True
        self.last_stamps = stamps

    def _read(self, offset, size):
        """`size` bytes of the page from `offset`."""
        return bytes(self.view[offset : offset + size])

    def _control(self, cmd, params):
        """One control on the card's subdevice."""
        return self.dev.iface.rm_control(self.dev.subdevice, cmd, params)

    def _stop_control(self, cmd, params):
        """One of the stop's controls: through tinygrad's rm_control without `send`; with it, through `send`
        so the GSP's own status word is read and kept in `statuses`. Raises RuntimeError for a reply that
        names another control (tinygrad matches replies by RPC function only), and for a non-zero status of
        polling off, which NVIDIA's own driver requires to succeed (NV_ASSERT_OK_OR_RETURN, 570.144
        gpu_user_shared_data.c:337-340). The unlink's status is only kept and logged: what the 570.144 GSP
        answers to physAddr 0 is closed source, and the close does not rely on it (out/power-page-gb20x/
        DESIGN.md, A9). Raises what `send` raises (a failed RPC, tinygrad's timeout)."""
        if self.send is None:
            return self._control(cmd, params)
        status, _body, reply_cmd, _size = self.send(cmd, bytes(params), self.control_timeout_ms)
        if reply_cmd != cmd:
            raise RuntimeError(f"a reply for control {reply_cmd:#x}, not {cmd:#x}")
        self.statuses[cmd] = status
        if status and cmd == NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL:
            raise RuntimeError(f"the GSP refused polling off: {TH.status_name(status)}")
        if status:
            self.say(
                f"card_power_page: the GSP answered the unlink with {TH.status_name(status)} "
                "(kept, not relied on)"
            )
        return params

    def start(self):
        """Takes, keeps and zeroes the page, links it (INIT_USER_SHARED_DATA with its bus address) and turns
        polling on (POLL_MASK every POLL_MS). Raises RuntimeError for a page address of 0 or not 4 KiB aligned
        (refused before anything is sent), and what tinygrad raises for a failed control; after a failed
        start the page is left linked or polled as far as it got, and stop() undoes that (on a resident GSP,
        abandon_failed_start). With `resident`, before the first control: the page counts as used on a
        resident GSP (resident_page_used), is listed for check_at_close, and the exit check (exit_check) is
        registered, as a backstop for an exit that never reaches the helper's close (a signal while
        serving)."""
        view, addrs = self.dev.iface.dev_impl.pci_dev.alloc_sysmem(PAGE_BYTES)
        self.keep(view)
        view[0:PAGE_BYTES] = bytes(PAGE_BYTES)  # TinyGPU's mapping starts with its own addresses
        addr = int(addrs[0])
        if addr == 0 or addr % PAGE_BYTES:
            raise RuntimeError(f"card_power_page: the page's bus address {addr:#x} is 0 or not 4 KiB aligned")
        self.view, self.addr = view, addr
        if self.resident:
            _CLOSE["resident_used"] = True
            _CLOSE["pages"].append(self)
            # a backstop only: the helper's close runs check_at_close before its explicit unload
            # (__main__.unload_exit_status), and a failed unload's os._exit skips atexit. For an exit that
            # never reaches that close (a SIGTERM's SystemExit, an exception while serving) atexit runs this
            # before tinygrad's own teardown (registered earlier, when its device module was imported,
            # device.py:57)
            self.at_exit(self.exit_check)
        self.polling = True  # from the link on the firmware may write the page: stop() must run, even if the
        # link control itself fails (it may have linked before failing)
        self._start_control(NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA, InitParams(physAddr=addr))
        self._start_control(
            NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL,
            PollParams(polledDataMask=POLL_MASK, pollFrequencyMs=POLL_MS),
        )
        extra = {"statuses": dict(self.start_statuses)} if self.send is not None else {}
        T.phase("card_power_page", step="start", page=addr, mask=POLL_MASK, poll_ms=POLL_MS, **extra)
        self.say(f"card_power_page: polling requested (page {addr:#x}, every {POLL_MS} ms)")

    def _start_control(self, cmd, params):
        """One of the start's controls: through tinygrad's rm_control without `send`; with it, through `send`,
        recording the GSP's answer in `start_statuses` ({control hex: status word, or "reply for 0x..." when
        the reply names another control}) and logging one that is not 0. Nothing more: the start goes on as
        without `send` (what the answers mean for this firmware is what an attended session reads; whether the
        page fills shows in its timestamps). Raises what tinygrad raises for a failed RPC."""
        if self.send is None:
            return self._control(cmd, params)
        status, _body, reply_cmd, _size = self.send(cmd, bytes(params), self.control_timeout_ms)
        answer = status if reply_cmd == cmd else f"reply for {reply_cmd:#x}"
        self.start_statuses[f"{cmd:#x}"] = answer
        if answer != 0:
            what = TH.status_name(answer) if isinstance(answer, int) else answer
            self.say(f"card_power_page: the GSP answered the start's control {cmd:#x} with {what}")
        return params

    def poll(self, log_every=60.0):
        """A sample now (no request to the card: the page is read in place), kept for the peaks; a log line
        and a trace line at most every `log_every` seconds. Returns the sample ({} when not started)."""
        if self.view is None:
            return {}
        try:
            reading = sample(self._read)
            stamps = watched_stamps(self._read)
            self._note(stamps)
            self.stamps = dict(zip(WATCHED, stamps))
        except Exception as e:  # noqa: BLE001 (best effort)
            self.say(f"card_power_page: the page could not be read ({type(e).__name__}: {e})")
            return {}
        self.samples += 1
        for key in ("power_w", "inst_power_w", "temperature_c"):
            if key in reading:
                self.peak[key] = max(self.peak.get(key, reading[key]), reading[key])
        for reason in reading.get("clocks_cut", ()):
            self.peak.setdefault("clocks_cut", set()).add(reason)
        now = self.clock()
        if self.last_logged is None or now - self.last_logged >= log_every:
            self.last_logged = now
            self.say(f"card sensors: {describe(reading)}")
            T.phase(
                "card_power",
                **{k: v for k, v in reading.items() if k != "clocks_cut"},
                clocks_cut=",".join(reading.get("clocks_cut", ())),
            )
        return reading

    def summary(self):
        """The peaks over the run, as one line ("peak 61.0 W average power, 158.2 W instant, 66.5 degC; clocks
        cut at some point: software power cap"), or None when nothing was read."""
        if not self.peak:
            return None
        parts = []
        if "power_w" in self.peak:
            parts.append(f"peak {self.peak['power_w']:.1f} W average power")
        if "inst_power_w" in self.peak:
            parts.append(f"{self.peak['inst_power_w']:.1f} W instant")
        if "temperature_c" in self.peak:
            parts.append(f"{self.peak['temperature_c']:.1f} degC")
        cut = sorted(self.peak.get("clocks_cut", ()))
        line = ", ".join(parts)
        return line + ("; clocks cut at some point: " + ", ".join(cut) if cut else "")

    def stop(self, order="poll-first", settle=None, confirm=True):
        """Stops the firmware's writes before the page may be freed. "poll-first" (normal use): polling off
        (mask 0), then the page unlinked (physAddr 0). "unlink-first" (the one-time rehearsal test of the
        unlink itself): unlinked while polling is still on, then polling off. Then the watched timestamps are
        read, `settle` seconds pass (default SETTLE_PERIODS poll periods) and they are read again: still means
        the page is no longer written. Logs what was shown: "un-linked" only when the timestamps were still
        while polling was on (unlink-first), "polling stopped" otherwise. The stillness means something only
        once the firmware was seen writing the page (`alive`, from the samples or, when not yet seen, from two
        reads `settle` seconds apart before the stop); when it never was, the controls are still sent and the
        result is "no result". Returns True when the page was seen written, then still, and every control
        succeeded; False otherwise (logged loudly: the close then relies on bus mastering going off after the
        unload, overrides.bus_master_off_at_close). With `confirm` False (emfdtd has gone: no time to wait)
        only the controls are sent, nothing is checked, and None is returned. With `resident` (the GSP stays
        running at exit): `confirm` is always True (after end of file it runs inside the watcher's 30 s grace,
        but not always with room: the worst case is 2.5 + 2 x page_control_timeout_s (10) + 2.5 + 2.5 = 27.5
        s before the unload; docs/tinygpu.md, "The page on a resident GSP"), and once the timestamps were
        still a second `settle` window must read the whole struct (SHARED_DATA_BYTES) byte for byte the same;
        a result that is not True then raises the R7 alarm (close_alarm, CLOSE_STOP_UNCONFIRMED), which fails
        the card's close (the helper exits 71). Never raises."""
        if not self.polling:
            return True
        confirm = confirm or self.resident
        self.stops += 1
        settle = SETTLE_PERIODS * POLL_MS / 1000.0 if settle is None else settle
        if confirm and not self.alive:  # see the page written first, or the stillness below proves nothing
            try:
                self._note(watched_stamps(self._read))
                self.sleep(settle)
                self._note(watched_stamps(self._read))
            except Exception:  # noqa: BLE001 (counts as not seen; the stop still runs)
                pass
        unlink = (NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA, InitParams(physAddr=0))
        poll_off = (NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL, PollParams(polledDataMask=0))
        steps = [unlink] if order == "unlink-first" else [poll_off, unlink]
        tail = [poll_off] if order == "unlink-first" else []
        failed = []
        silent = self._send_controls(steps + ([] if confirm else tail), failed, False)
        if not confirm:
            T.phase("card_power_page", step="stop", order=order, confirmed=False, failed="; ".join(failed))
            self.say(
                "card_power_page: polling off and unlink sent, not checked (emfdtd has gone)"
                + (f"; failed: {'; '.join(failed)}" if failed else "")
            )
            return None
        try:
            before = watched_stamps(self._read)
            self.sleep(settle)
            after = watched_stamps(self._read)
            still = stamps_still(before, after)
        except Exception as e:  # noqa: BLE001 (logged)
            failed.append(f"reading the page: {type(e).__name__}: {e}")
            before = after = None
            still = False
        self._send_controls(tail, failed, silent)
        # the resident GSP is never unloaded: once the polled timestamps were still, the whole struct must
        # stay the same for one more window (any section, polled or not, written later fails it)
        whole_still = None
        if self.resident and still and not failed and self.alive:
            whole_still = self._whole_still(settle, failed)
        ok = still and not failed and self.alive and whole_still is not False
        what = "un-linked" if order == "unlink-first" else "polling stopped"
        T.phase(
            "card_power_page",
            step="stop",
            order=order,
            alive=self.alive,
            still=still,
            # an Ada card's line stays as it was; a resident one adds the whole-struct check (with the
            # sections it found changed) and the GSP's status words ({control hex: status}, through `send`)
            **(
                {
                    "whole_still": whole_still,
                    "changed": list(self.changed),
                    "statuses": {f"{c:#x}": s for c, s in self.statuses.items()},
                }
                if self.resident
                else {}
            ),
            failed="; ".join(failed),
            before=before,
            after=after,
        )
        return self._report_stop(what, ok, still, whole_still, failed, (before, after), settle)

    def _send_controls(self, controls, failed, silent):
        """Sends the stop's `controls` ([(cmd, params)]) in order through _stop_control, appending each
        failure to `failed`; once one has timed out (`silent`, or a timeout here) the rest are skipped, since
        each would wait another 10 s (wait_resp). Returns whether the GSP has gone silent."""
        for cmd, params in controls:
            if silent:
                failed.append(f"{cmd:#x}: skipped (the GSP did not answer the control before)")
                continue
            try:
                self._stop_control(cmd, params)
            except Exception as e:  # noqa: BLE001 (logged; the remaining steps still run unless it timed out)
                failed.append(f"{cmd:#x}: {type(e).__name__}: {e}")
                silent = timed_out(e)
        return silent

    def _report_stop(self, what, ok, still, whole_still, failed, stamps, settle):
        """stop()'s log line and result: "no result" for a page never seen written, else what was shown or a
        WARNING; with `resident`, a result that is not True raises the R7 alarm. `stamps` is (before, after),
        the watched timestamps of the check. Sets `polling` and returns stop()'s value."""
        before, after = stamps
        if not self.alive:
            self.say(
                "card_power_page: the firmware was never seen writing the page (no timestamp moved): the "
                f"stop controls were sent, and there is nothing to confirm ({what}: no result)"
                + (f"; failed: {'; '.join(failed)}" if failed else "")
            )
            self.polling = False  # nothing was ever written: the page is not live
            if self.resident:
                close_alarm(CLOSE_STOP_UNCONFIRMED, "the firmware was never seen writing the page")
            return False
        if ok and whole_still:
            self.say(
                f"card_power_page: {what} (timestamps still over {settle:.1f} s, then the whole page "
                f"unchanged over {settle:.1f} s more)"
            )
        elif ok:
            self.say(f"card_power_page: {what} (timestamps still over {settle:.1f} s)")
        else:
            changed = f" ({', '.join(self.changed)})" if self.changed else ""
            moved = (
                "moved"
                if not still
                else (f"still, then the page changed{changed}" if whole_still is False else "still")
            )
            self.say(
                f"card_power_page: WARNING: the page may still be written ({what} not shown: "
                f"timestamps {moved}{'; ' + '; '.join(failed) if failed else ''}; "
                f"before {before}, after {after}); the close relies on bus mastering going off after the "
                "unload"
            )
            if self.resident:
                close_alarm(CLOSE_STOP_UNCONFIRMED, f"{what} not shown: timestamps {moved}")
        self.polling = not ok
        return ok

    def _whole_still(self, settle, failed):
        """Reads the whole struct, waits `settle` seconds and reads it again: True when every byte is the
        same, False when one changed (the changed sections kept in `changed`, for the log and the trace) or a
        read raised (the error appended to `failed`)."""
        try:
            first = self._read(0, SHARED_DATA_BYTES)
            self.sleep(settle)
            self.changed = changed_sections(first, self._read(0, SHARED_DATA_BYTES))
            return not self.changed
        except Exception as e:  # noqa: BLE001 (logged by the caller through `failed`)
            failed.append(f"reading the whole page: {type(e).__name__}: {e}")
            return False

    def check_still_polled(self):
        """When this page is still polled (and its start did not fail the open: abandon_failed_start), the
        R7 alarm: CLOSE_STEPS_SKIPPED when stop() never ran (serving ended by a device error, a closed reply
        pipe or a signal) or CLOSE_STOP_UNCONFIRMED when it ran and failed (its own alarm came first, so this
        one prints nothing). Never raises."""
        with contextlib.suppress(Exception):
            if self.polling and not self.open_failed:
                if self.stops:
                    close_alarm(CLOSE_STOP_UNCONFIRMED, "the page's stop did not confirm it")
                else:
                    close_alarm(
                        CLOSE_STEPS_SKIPPED, "the close steps did not run: serving did not end normally"
                    )

    def exit_check(self):
        """At the process's exit (registered by start() with `resident`; atexit runs it before tinygrad's own
        teardown): check_still_polled, only when the helper's close never ran check_at_close (an exit that did
        not reach it: a SIGTERM's SystemExit or an exception while serving). After check_at_close it does
        nothing: a failed unload ends the helper with os._exit, which skips atexit, so the check before the
        unload is the one that counts (the 2026-12-31 review, finding 3). Never raises."""
        if not _CLOSE["checked"]:
            self.check_still_polled()

    def abandon_failed_start(self, error=None):
        """After start() raised `error` on a resident GSP (the open then fails: devices.py): sends polling off
        and the unlink once, without the confirming waits (they would run under the open's deadline) and
        without the R7 alarm, which is for the close; when `error` was a timeout (timed_out) the GSP is taken
        as silent and the controls are skipped, so the open does not wait page_control_timeout_s more for
        each. Marks the page so no close check alarms for it later. Returns the line for the open's refusal:
        the start failed, the open fails, and the page may still be written until bus mastering goes off at
        the helper's exit. Never raises."""
        self.open_failed = True
        failed = []
        if self.polling:
            poll_off = (NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL, PollParams(polledDataMask=0))
            unlink = (NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA, InitParams(physAddr=0))
            silent = error is not None and timed_out(error)
            self._send_controls([poll_off, unlink], failed, silent)
        T.phase("card_power_page", step="abandon", failed="; ".join(failed))
        return (
            "the page's start failed on a GSP that stays running, so the open fails (no run without the "
            "card guard's readings here); polling off and the unlink were sent, not confirmed"
            + (f" (failed: {'; '.join(failed)})" if failed else "")
            + "; bus mastering goes off at the helper's exit"
        )


# The one-time rehearsal of the unlink itself (docs/tinygpu.md "Card sensors"): EMFDTD_TINYGPU_RUSD_ORDER=
# unlink-first, accepted only with EMFDTD_TINYGPU_TESTING=1 (as the watchdog's test hook); anything else is
# the normal order.
ORDER_VARIABLE = "EMFDTD_TINYGPU_RUSD_ORDER"


def stop_order(environ=None):
    """ "unlink-first" when ORDER_VARIABLE says so and EMFDTD_TINYGPU_TESTING is "1"; otherwise
    "poll-first"."""
    env = os.environ if environ is None else environ
    if env.get(ORDER_VARIABLE) == "unlink-first" and env.get("EMFDTD_TINYGPU_TESTING") == "1":
        return "unlink-first"
    return "poll-first"
