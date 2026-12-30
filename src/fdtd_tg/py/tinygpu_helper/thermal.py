"""The card's GPU temperature asked of its GSP on demand: the card_temp_control switch (per card, off by
default; docs/tinygpu.md "Card guard"; the research: out/card-guard-20261229/GSP-CONTROLS.md).

What: the read-only control NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL (0x20808513, interface
THERMAL_LEGACY_NON_PRIVILEGED; its bit 0x8000 sends it straight to the GSP), with a 1432-byte instruction
list: GET_INFO_SENSORS_AVAILABLE (0x500), GET_INFO_SENSOR_TARGET (0x520) and GET_STATUS_SENSOR_READING
(0x1500) for sensor 0, whose value is whole degrees C (inferred: 610's kernel RM fills it with
NV_TYPES_NV_TEMP_TO_CELSIUS_ROUNDED). Only published GET opcodes are sent. The layout and constants were read
as an interface description from tinygrad 0.14.0's autogen nv_610.py
(NV2080_CTRL_THERMAL_SYSTEM_EXECUTE_V2_PARAMS: six NvU32, then 32 44-byte instructions from offset 24; an
instruction: result, executed, opcode, then a 32-byte operand union); this encoder is our own. The plain
0x20800513 is tried only when the physical one answers NOT_SUPPORTED.

Why: the power page (power_page.py) is refused with gsp_resident_at_exit, which the RTX 5070 Ti needs to
reopen; a control shares no memory with the card, so nothing is left for a resident GSP to write. It gives no
power: the card guard then judges temperature only (guard.py).

How a refusal shows (both are checked): tinygrad raises "RPC call 76 failed with result N" for a non-zero RPC
result, and the control's own status word sits at offset 12 of the reply, which tinygrad's rpc_rm_control
ignores. So the control goes as the same GSP_RM_CONTROL RPC that tinygrad's iface.rm_control sends (the
iface's root client, the card's subdevice), one level lower, to read that word. A failure of either, a failed
instruction, no sensor, a sensor 0 that is not the GPU, a reading outside -40..150 degC or no answer within
the bounded wait (data/card_guard.json, temp_control_timeout_s) turns this path off for the run with one log
line; the guard then sees no temperature, and its rule R4 decides.
"""

import re
import struct

CMD_PHYSICAL = 0x20808513  # NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL
CMD_PLAIN = 0x20800513  # NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2: only after NOT_SUPPORTED from the first
RPC_GSP_RM_CONTROL = 76  # NV_VGPU_MSG_FUNCTION_GSP_RM_CONTROL (tinygrad 0.14.0 autogen nv.py)
API_VERSION, API_REVISION = 1, 0  # NV2080_CTRL_THERMAL_SYSTEM_API_VER / _REV: the client fills these in
INSTRUCTION_BYTES, INSTRUCTION_MAX = 44, 32  # sizeof(NV2080_CTRL_THERMAL_SYSTEM_INSTRUCTION), _MAX_COUNT
HEADER_BYTES = 24  # six NvU32 before the instruction list
PARAMS_BYTES = HEADER_BYTES + INSTRUCTION_BYTES * INSTRUCTION_MAX  # 1432
CONTROL_HEADER_BYTES = 24  # rpc_gsp_rm_control_v03_00: hClient, hObject, cmd, status, paramsSize, flags
CMD_OFFSET, STATUS_OFFSET = 8, 12  # the reply's control and the control's own status word in that header
EXECUTE_FLAGS_IGNORE_FAIL = 1  # run every instruction even after one fails
GET_INFO_SENSORS_AVAILABLE, GET_INFO_SENSOR_TARGET, GET_STATUS_SENSOR_READING = 0x500, 0x520, 0x1500
TARGET_GPU = 1  # NV2080_CTRL_THERMAL_SYSTEM_TARGET_GPU
TARGET_NAMES = {0: "none", 1: "the GPU", 2: "the memory", 4: "the power supply", 8: "the board"}
SENSOR = 0
# A reading outside this is not a GPU temperature (whole degC): the path counts it as a failure.
PLAUSIBLE_C = (-40, 150)
# NV status values a refusal carries (nv_570.py: NV_ERR_*), named in the log line.
STATUS_NAMES = {
    86: "NOT_SUPPORTED",
    58: "INVALID_PARAM_STRUCT",
    31: "INVALID_ARGUMENT",
    27: "INSUFFICIENT_PERMISSIONS",
    51: "INVALID_OBJECT_HANDLE",
    35: "INVALID_CLIENT",
}
NOT_SUPPORTED = 86
PROGRAM = (
    (GET_INFO_SENSORS_AVAILABLE, None),
    (GET_INFO_SENSOR_TARGET, SENSOR),
    (GET_STATUS_SENSOR_READING, SENSOR),
)


def status_name(code):
    """ "NOT_SUPPORTED (86)" for a known NV status, else the number."""
    return f"{STATUS_NAMES[code]} ({code})" if code in STATUS_NAMES else f"status {code}"


def build_request():
    """The 1432-byte parameter block: version 1, revision 0, instruction size 44, IGNORE_FAIL, and PROGRAM's
    three instructions (each opcode at offset 8, its sensor index at the operands' offset 0); every other byte
    0."""
    buf = bytearray(PARAMS_BYTES)
    head = (API_VERSION, API_REVISION, INSTRUCTION_BYTES, EXECUTE_FLAGS_IGNORE_FAIL, 0, len(PROGRAM))
    struct.pack_into("<IIIIII", buf, 0, *head)
    for i, (opcode, sensor) in enumerate(PROGRAM):
        off = HEADER_BYTES + INSTRUCTION_BYTES * i
        struct.pack_into("<I", buf, off + 8, opcode)
        if sensor is not None:
            struct.pack_into("<I", buf, off + 12, sensor)
    return bytes(buf)


def parse_reply(params):
    """The temperature (whole degC, an int) from the reply's parameter block; raises ControlFailed naming why
    when an instruction failed or did not run, no sensor is available, sensor 0 is not the GPU, or the value
    is not plausible."""
    if len(params) < PARAMS_BYTES:
        raise ControlFailed(f"a reply of {len(params)} bytes, not {PARAMS_BYTES}")
    (successful,) = struct.unpack_from("<I", params, 16)
    for i in range(len(PROGRAM)):
        result, executed = struct.unpack_from("<II", params, HEADER_BYTES + INSTRUCTION_BYTES * i)
        if result or not executed:
            why = status_name(result) if result else "not executed"
            raise ControlFailed(f"instruction {i} ({PROGRAM[i][0]:#x}) failed: {why}")
    if successful < len(PROGRAM):
        raise ControlFailed(f"{successful} of {len(PROGRAM)} instructions succeeded")
    (available,) = struct.unpack_from("<I", params, HEADER_BYTES + 12)
    (target,) = struct.unpack_from("<I", params, HEADER_BYTES + INSTRUCTION_BYTES + 16)
    (value,) = struct.unpack_from("<i", params, HEADER_BYTES + 2 * INSTRUCTION_BYTES + 16)
    if available < 1:
        raise ControlFailed("the card reports no thermal sensor")
    if target != TARGET_GPU:
        raise ControlFailed(f"sensor 0 targets {TARGET_NAMES.get(target, hex(target))}, not the GPU")
    if not PLAUSIBLE_C[0] <= value <= PLAUSIBLE_C[1]:
        raise ControlFailed(f"a reading of {value} degC is not a GPU temperature")
    return value


class ControlFailed(RuntimeError):
    """The temperature control was refused or answered something unusable; `status` is the NV status when one
    was given (the RPC's result or the control's own status word), else None."""

    def __init__(self, text, status=None):
        """The reason for the log, and the status if any."""
        super().__init__(text)
        self.status = status


def rpc_result(error):
    """The N of tinygrad's "RPC call 76 failed with result N", or None for any other error."""
    found = re.search(r"failed with result (\d+)", str(error))
    return int(found.group(1)) if found else None


def tinygpu_send(dev):
    """send(cmd, params, timeout_ms) -> (status word, reply params, the reply's control) for the card `dev`
    (tinygrad's NVDevice through TinyGPU): one GSP_RM_CONTROL RPC on dev.subdevice with the iface's root
    client, as tinygrad's rpc_rm_control sends it (ip.py:582-586, read as the interface), waiting at most
    timeout_ms for the answer (tinygrad's wait_resp raises after it). tinygrad matches a reply by its RPC
    function only, so the reply's own control (offset 8) is returned for the caller to check. Raises what
    tinygrad raises (a non-zero RPC result, a timeout)."""

    def send(cmd, params, timeout_ms):
        """One control; its status word, parameter block and the control the reply names."""
        gsp = dev.iface.dev_impl.gsp
        head = struct.pack("<IIIIII", dev.iface.root, dev.subdevice, cmd, 0, len(params), 0)
        gsp.cmd_q.send_rpc(RPC_GSP_RM_CONTROL, head + params)
        res = gsp.stat_q.wait_resp(RPC_GSP_RM_CONTROL, timeout=timeout_ms)
        reply_cmd, status = struct.unpack_from("<II", res, CMD_OFFSET)
        return status, bytes(res[CONTROL_HEADER_BYTES : CONTROL_HEADER_BYTES + len(params)]), reply_cmd

    return send


def tinygpu_wait(dev):
    """wait(timeout_ms): one wait for a GSP_RM_CONTROL reply on `dev`'s status queue (to take a late reply off
    it); raises what tinygrad's wait_resp raises."""

    def wait(timeout_ms):
        """Waits once."""
        return dev.iface.dev_impl.gsp.stat_q.wait_resp(RPC_GSP_RM_CONTROL, timeout=timeout_ms)

    return wait


class ThermalControl:
    """The on-demand temperature of one open card. read() asks once and returns whole degC, or None once the
    path is off (the first failure turns it off for the run, with one log line through `say`). `timeout_s`
    bounds each wait for the GSP's answer; after a timeout the late reply is taken off the queue once
    (drain(), waiting at most `drain_s`) before any later control. `send` and `wait` replace tinygpu_send(dev)
    and tinygpu_wait(dev) in tests."""

    def __init__(self, dev, timeout_s, say=None, send=None, drain_s=10.0, wait=None):
        """Nothing is sent until read()."""
        self.send = send or tinygpu_send(dev)
        self.wait = wait or tinygpu_wait(dev)
        self.timeout_ms = int(round(float(timeout_s) * 1000))
        self.drain_ms = int(round(float(drain_s) * 1000))
        self.say = say or (lambda text: None)
        self.cmd, self.off, self.why = CMD_PHYSICAL, False, None
        self.late = False  # a control timed out: its reply may still come, and must not reach a later control

    def drain(self):
        """After a timed-out control: one bounded wait (drain_ms) that takes its late reply off the GSP's
        status queue, so tinygrad's next control (the close's P-state, the page's stop, the unload) does not
        read it as its own; logged. Called between requests, with no RPC of ours outstanding. Never raises."""
        if not self.late:
            return
        self.late = False
        try:
            self.wait(self.drain_ms)
            self.say("card_temp_control: the late reply of the timed-out control was drained")
        except Exception as e:  # noqa: BLE001 (a failed late reply is taken off the queue too; a timeout is said)
            if "Timeout" in str(e):
                self.say(f"card_temp_control: no late reply within {self.drain_ms} ms; none was drained")
            else:
                self.say(f"card_temp_control: the late reply was drained ({type(e).__name__}: {e})")

    def _ask(self, cmd):
        """One control: the temperature, or ControlFailed (with the NV status when there is one)."""
        try:
            status, params, reply_cmd = self.send(cmd, build_request(), self.timeout_ms)
        except Exception as e:  # noqa: BLE001 (every way the RPC can fail ends here)
            code = rpc_result(e)
            if code is not None:
                raise ControlFailed(f"{cmd:#x}: the RPC failed: {status_name(code)}", code) from e
            if "Timeout" in str(e):
                self.late = True
                raise ControlFailed(f"{cmd:#x}: no answer within {self.timeout_ms} ms") from e
            raise ControlFailed(f"{cmd:#x}: {type(e).__name__}: {e}") from e
        if reply_cmd != cmd:  # another control's late reply, matched by its RPC function alone
            raise ControlFailed(f"{cmd:#x}: a reply for control {reply_cmd:#x}, not this one")
        if status:
            raise ControlFailed(f"{cmd:#x}: the control's status word is {status_name(status)}", status)
        return parse_reply(params)

    def read(self):
        """The GPU temperature in whole degC, or None when the path is off. NOT_SUPPORTED from the physical
        control tries the plain one once and keeps whichever answered."""
        if self.off:
            return None
        try:
            try:
                return self._ask(self.cmd)
            except ControlFailed as e:
                if e.status != NOT_SUPPORTED or self.cmd != CMD_PHYSICAL:
                    raise
                self.cmd = CMD_PLAIN
                return self._ask(self.cmd)
        except ControlFailed as e:
            self.off, self.why = True, str(e)
            self.say(
                f"card_temp_control: off for this run ({e}); the card guard sees no temperature from it now"
            )
            return None


class TempControlSource:
    """The card guard's view of a ThermalControl: read() -> ({"temperature_c": degC}, {"temperature_gpu": a
    counter that moves at every reading}), or ({}, {}) once the path is off. Temperature only: no power and no
    clock-cut flags (guard.Guard reads `temperature_only` and `name`)."""

    temperature_only = True
    name = "control"

    def __init__(self, control):
        """Reads `control`."""
        self.control, self.counter = control, 0

    def drain(self):
        """The control's late-reply drain (before the close)."""
        self.control.drain()

    def read(self):
        """One reading (after taking a timed-out control's late reply off the queue, once)."""
        self.control.drain()
        value = self.control.read()
        if value is None:
            return {}, {}
        self.counter += 1
        return {"temperature_c": float(value)}, {"temperature_gpu": self.counter}
