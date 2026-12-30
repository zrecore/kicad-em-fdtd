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

Layout (464 bytes, every section a volatile NvU64 lastModifiedTimestamp then its data): read with clang's
offsetof against NVIDIA's own headers (cl00de.h, nvfixedtypes.h at 570.144; out/telemetry-20261228/build/
offsets.c), and cl00de.h is identical at 570.190 (the firmware gsp_fw_570_190 boots). A timestamp of 0 means
"not available", all ones "being written: read again"; values at or above RUSD_SEQ_START are sequence numbers
whose low bit is set while written. A section is read as NVIDIA's RUSD_READ_DATA does: timestamp, data,
timestamp again, up to 10 tries. A zeroed page is never read as 0 W or 0 degrees: such a section is "not
available".
"""

import ctypes
import os
import struct
import time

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
SHARED_DATA_BYTES = 464

TIMESTAMP_INVALID = 0
TIMESTAMP_WRITE_IN_PROGRESS = 0xFFFFFFFFFFFFFFFF
SEQ_START = 0xFF00000000000000

# section -> (offset of its timestamp, struct format of the data after it), from offsets.c
SECTIONS = {
    "clk_throttle": (96, "<I"),  # reasonMask
    "perf_util": (112, "<II"),  # gpuPercentBusy, memoryPercentBusy (engUtil follows, unused)
    "pstate": (264, "<I"),  # currentPstate (NV2080_CTRL_PERF_PSTATES_* bit)
    "power_limit": (280, "<II"),  # requestedmW, enforcedmW
    "temperature_gpu": (296, "<i"),  # NvTemp: signed 24.8 fixed point, degrees C x 256
    "avg_power": (368, "<III"),  # averageGpuPower, averageModulePower, averageMemoryPower (mW)
    "inst_power": (392, "<III"),  # instGpuPower, instModulePower, instCpuPower (mW)
}
WATCHED = ("clk_throttle", "pstate", "temperature_gpu", "avg_power", "inst_power")  # POLL_MASK's sections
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
    Every method but start() is best effort and never raises."""

    def __init__(self, dev, say=None, keep=None, sleep=time.sleep, clock=time.monotonic):
        """Nothing is sent to the card until start()."""
        self.dev, self.say = dev, say or (lambda text: None)
        self.keep, self.sleep, self.clock = keep or (lambda view: None), sleep, clock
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

    def start(self):
        """Takes, keeps and zeroes the page, links it (INIT_USER_SHARED_DATA with its bus address) and turns
        polling on (POLL_MASK every POLL_MS). Raises RuntimeError for a page address of 0 or not 4 KiB aligned
        (refused before anything is sent), and what tinygrad raises for a failed control; after a failed
        start the page is left linked or polled as far as it got, and stop() undoes that."""
        view, addrs = self.dev.iface.dev_impl.pci_dev.alloc_sysmem(PAGE_BYTES)
        self.keep(view)
        view[0:PAGE_BYTES] = bytes(PAGE_BYTES)  # TinyGPU's mapping starts with its own addresses
        addr = int(addrs[0])
        if addr == 0 or addr % PAGE_BYTES:
            raise RuntimeError(f"card_power_page: the page's bus address {addr:#x} is 0 or not 4 KiB aligned")
        self.view, self.addr = view, addr
        self.polling = True  # from the link on the firmware may write the page: stop() must run, even if the
        # link control itself fails (it may have linked before failing)
        self._control(NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA, InitParams(physAddr=addr))
        self._control(
            NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL,
            PollParams(polledDataMask=POLL_MASK, pollFrequencyMs=POLL_MS),
        )
        T.phase("card_power_page", step="start", page=addr, mask=POLL_MASK, poll_ms=POLL_MS)
        self.say(f"card_power_page: polling requested (page {addr:#x}, every {POLL_MS} ms)")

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
        only the controls are sent, nothing is checked, and None is returned. Never raises."""
        if not self.polling:
            return True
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
        silent = False  # the GSP timed out on a control: send it no more (each waits 10 s, wait_resp)
        for cmd, params in steps + ([] if confirm else tail):
            if silent:
                failed.append(f"{cmd:#x}: skipped (the GSP did not answer the control before)")
                continue
            try:
                self._control(cmd, params)
            except Exception as e:  # noqa: BLE001 (logged; the remaining steps still run unless it timed out)
                failed.append(f"{cmd:#x}: {type(e).__name__}: {e}")
                silent = timed_out(e)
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
        for cmd, params in tail:
            if silent:
                failed.append(f"{cmd:#x}: skipped (the GSP did not answer the control before)")
                continue
            try:
                self._control(cmd, params)
            except Exception as e:  # noqa: BLE001 (logged)
                failed.append(f"{cmd:#x}: {type(e).__name__}: {e}")
        ok = still and not failed and self.alive
        what = "un-linked" if order == "unlink-first" else "polling stopped"
        T.phase(
            "card_power_page",
            step="stop",
            order=order,
            alive=self.alive,
            still=still,
            failed="; ".join(failed),
            before=before,
            after=after,
        )
        if not self.alive:
            self.say(
                "card_power_page: the firmware was never seen writing the page (no timestamp moved): the "
                f"stop controls were sent, and there is nothing to confirm ({what}: no result)"
                + (f"; failed: {'; '.join(failed)}" if failed else "")
            )
            self.polling = False  # nothing was ever written: the page is not live
            return False
        if ok:
            self.say(f"card_power_page: {what} (timestamps still over {settle:.1f} s)")
        else:
            self.say(
                f"card_power_page: WARNING: the page may still be written ({what} not shown: "
                f"timestamps {'still' if still else 'moved'}{'; ' + '; '.join(failed) if failed else ''}; "
                f"before {before}, after {after}); the close relies on bus mastering going off after the "
                "unload"
            )
        self.polling = not ok
        return ok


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
