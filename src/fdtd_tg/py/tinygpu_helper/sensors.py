"""Read-only readings of an open card's state, asked of its GSP firmware: the card_sensors switch (per card,
off by default; overrides.py, docs/tinygpu.md "Card sensors").

Stage 1 (this file): the card's current performance state (P0 = full clocks ... P8 = idle, P15 lowest), read
once just after the open and once before the close, through the same control path the helper already uses
for the card's GPU UUID (devices.read_gpu_uuid): tinygrad's iface.rm_control on the card's subdevice. Nothing
is written to the card, no memory is shared with it and the close is unchanged.

Why: TinyGPU has no nvidia-smi, so nothing tells whether the card idles at a low P-state under tinygrad's
minimal start-up; and tinygrad 0.14.0 asks for maximum clocks at every open (ops_nv.py:600,
NV2080_CTRL_CMD_PERF_BOOST with CMD_BOOST_TO_MAX and duration 0xffffffff), so an open card may stay at P0
while idle (not shown; out/telemetry-20261228). Power and temperature need the firmware's shared data page
(RUSD, class NV00DE), a later stage with its own switch and a close-path change.

Source: open-gpu-kernel-modules 570.144, src/common/sdk/nvidia/inc/ctrl/ctrl2080/ctrl2080perf.h:
NV2080_CTRL_CMD_PERF_GET_CURRENT_PSTATE = 0x20802068, params { NvU32 currPstate }, the value one bit of
NV2080_CTRL_PERF_PSTATES_P0 (0x1) ... _P15 (0x8000), 0 = UNDEFINED; in the 570.144 export table the control is
NON_PRIVILEGED and served by GSP-RM (out/egpu-fan-20261228/RESEARCH.md). The same values in tinygrad 0.14.0's
autogen/nv_570.py (read 2026-12-28). The 570.190 firmware a GB20x card may boot (gsp_fw_570_190) has the
same control: its number and parameter block in ctrl2080perf.h at 570.190 were compared with 570.144's
(2026-12-28).

A reading never fails a run: any error is reported as such and the run goes on (sensors are best effort).
"""

import ctypes

from . import trace as T

NV2080_CTRL_CMD_PERF_GET_CURRENT_PSTATE = 0x20802068
PSTATE_UNDEFINED = 0  # NV2080_CTRL_PERF_PSTATES_UNDEFINED: also what an unanswered request leaves in params


class PstateParams(ctypes.Structure):
    """NV2080_CTRL_PERF_GET_CURRENT_PSTATE_PARAMS: one NvU32 currPstate (4 bytes, ctrl2080perf.h at 570.144),
    the same layout as tinygrad 0.14.0's autogen struct (a ctypes.Structure too, so rm_control sends it as
    bytes and reads the answer back into this type)."""

    _fields_ = [("currPstate", ctypes.c_uint32)]


def pstate_name(value):
    """The P-state name for a NV2080_CTRL_PERF_PSTATES value: "P0" for 0x1 ... "P15" for 0x8000; None for 0
    (undefined: not answered) or a value that is not exactly one of the 16 bits (not a P-state)."""
    if value <= 0 or value > 0x8000 or value & (value - 1):
        return None
    return f"P{value.bit_length() - 1}"


def read_pstate(dev):
    """The open card's current P-state name ("P0".."P15"), asked of its GSP through `dev` (tinygrad's
    NVDevice: iface.rm_control on dev.subdevice, as devices.read_gpu_uuid does). Raises RuntimeError when the
    firmware's answer is not a P-state (0, or more than one bit), and whatever tinygrad raises for a failed
    request (a nonzero RPC result, a timeout)."""
    params = PstateParams()
    st = dev.iface.rm_control(dev.subdevice, NV2080_CTRL_CMD_PERF_GET_CURRENT_PSTATE, params)
    value = int(st.currPstate)
    name = pstate_name(value)
    if name is None:
        raise RuntimeError(f"the card's answer {value:#x} is not a P-state")
    return name


class CardSensors:
    """The card_sensors readings of one open card: snapshot(when) reads them, logs one line and one trace
    phase, and keeps them in `readings` ({when: {pstate | error}}) for info()."""

    def __init__(self, dev, say=None, reader=None):
        """`dev` is the open tinygrad NVDevice, `say(text)` logs, `reader(dev)` reads the P-state (None:
        read_pstate, looked up at each reading so a test can stand in for it)."""
        self.dev, self.say, self.reader = dev, say or (lambda text: None), reader
        self.readings = {}

    def snapshot(self, when):
        """Reads the card's P-state now (`when`: "open" or "close", a label only) and reports it: a line
        "card sensors at <when>: P-state P8" (or "... could not be read (<error>)") and a trace phase
        card_sensors. Returns the reading ({"pstate": name} or {"error": text}); never raises for a failed
        reading, so a run never stops for a sensor."""
        try:
            reading = {"pstate": (self.reader or read_pstate)(self.dev)}
            self.say(f"card sensors at {when}: P-state {reading['pstate']}")
        except Exception as e:  # noqa: BLE001 (best effort: a sensor never fails a run)
            reading = {"error": f"{type(e).__name__}: {e}"}
            self.say(f"card sensors at {when}: P-state could not be read ({reading['error']})")
        T.phase("card_sensors", when=when, **reading)
        self.readings[when] = reading
        return reading
