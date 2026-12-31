"""The card's GPU temperature asked of its GSP on demand: the card_temp_control switch (per card, off by
default; docs/tinygpu.md "Card guard"; the research: out/card-guard-20261229/GSP-CONTROLS.md).

What: the read-only control NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL (0x20808513, interface
THERMAL_LEGACY_NON_PRIVILEGED; its bit 0x8000 sends it straight to the GSP), whose 1432-byte parameter block
carries a list of up to 32 instructions. Only published GET opcodes are sent. The layout and constants were
read as an interface description from NVIDIA's open-gpu-kernel-modules 610.43.03,
src/common/sdk/nvidia/inc/ctrl/ctrl2080/ctrl2080thermal.h (HEADER below; line numbers are that file's, and
tinygrad 0.14.0's autogen nv_610.py:13508-13596 holds the same in generated form); this encoder is our own.
The plain 0x20800513 is tried only when the physical one answers NOT_SUPPORTED.

Which sensor is the GPU's is asked, never assumed (the 2026-12-30 card session: the first version compared
GET_INFO_SENSOR_TARGET's answer, a target INDEX (header lines 278-296), with TARGET_GPU, a target TYPE, and
so read "sensor 0 targets none" where sensor 0 most likely names target 0). At every open of the card:
  1. GET_INFO_TARGETS_AVAILABLE (0x100) and GET_INFO_SENSORS_AVAILABLE (0x500): the counts;
  2. GET_INFO_TARGET_TYPE (0x101) for every target and GET_INFO_SENSOR_TARGET (0x520) for every sensor, in one
     list, so both counts together must fit the instruction list's capacity (INSTRUCTION_MAX_COUNT);
  3. the one target whose type is TARGET_GPU, and every sensor that names it (a GPU may have several, e.g.
     core and hotspot: the coordinator's decision, 2026-12-30). Anything else (no count, a count beyond the
     capacity, a sensor naming a target that does not exist, no GPU target or several, no sensor on it, more
     GPU sensors than one reading list holds, a failed instruction) is refused: the path turns off, naming
     the targets and sensors it found, and the guard's R4 decides.
Every reading then asks GET_INFO_SENSOR_TARGET for each GPU sensor, GET_INFO_TARGET_TYPE for the target and
GET_STATUS_SENSOR_READING (0x1500) for each sensor in one list. It is taken only when the same reply still
says every sensor names that target and the target is the GPU, and every value is valid; the guard gets the
HOTTEST. A value is whole degrees C (inferred: 610's kernel RM fills it with
NV_TYPES_NV_TEMP_TO_CELSIUS_ROUNDED) and must lie inside the card guard data file's temperature_plausible_c
(passed in; this file holds no policy number); one invalid value fails the whole reading.

Every reply is tied to its request (the 2026-12-30 review): its control header names this control and the
block's size; the block's instruction count is the request's; each instruction echoes the request's opcode
and client fields (a stale reply to another request fails here); every instruction ran with result 0, and
the successful count equals the list's length. Every field the firmware should write is pre-filled with a
sentinel (UNWRITTEN_*), so an instruction that comes back executed and OK but wrote nothing is caught instead
of read as 0 degC or target index 0. Each discovery reply, and the first reading's, is logged with its raw
words in hex (stderr: result, executed, opcode and the first two operand words, all that any opcode here
uses; the trace, EMFDTD_TINYGPU_TRACE: all eight operand words, phase temp_control_reply), so an attended
session sees exactly what the firmware returned.

Why: the power page (power_page.py) was refused with gsp_resident_at_exit, which the RTX 5070 Ti needs to
reopen, and is now allowed there only with bus_master_off_at_exit and not yet proven on a card (2026-12-31);
a control shares no memory with the card, so nothing is left for a resident GSP to write. It gives no power:
the card guard then judges temperature only (guard.py). power_page.py borrows tinygpu_send to read the GSP's
status word for its stop controls on a resident GSP.

How a refusal shows (both are checked): tinygrad raises "RPC call 76 failed with result N" for a non-zero RPC
result, and the control's own status word sits in the reply's control header, which tinygrad's
rpc_rm_control ignores. So the control goes as the same GSP_RM_CONTROL RPC that tinygrad's iface.rm_control
sends (the iface's root client, the card's subdevice), one level lower, to read that word. A failure of
either, a refused discovery, a reading outside the plausible range or no answer within the bounded wait
(data/card_guard.json, temp_control_timeout_s) turns this path off for the run with one log line; the guard
then sees no temperature, and its rule R4 decides.
"""

import re
import struct

from . import trace as T

HEADER = "open-gpu-kernel-modules 610.43.03 ctrl2080thermal.h"


class Layout:
    """A little-endian C struct described by its fields in order, each (name, struct format: "I" NvU32, "i"
    NvS32, "Ns" N bytes). Offsets follow one another with no padding: every field here is a 4-byte word or a
    whole number of words, so C adds none. The one place offsets are computed (tests pin them against the
    header's numbers)."""

    def __init__(self, *fields):
        """The fields as (name, format) pairs."""
        self.fields, offset = {}, 0
        for name, fmt in fields:
            self.fields[name] = (offset, fmt)
            offset += struct.calcsize("<" + fmt)
        self.size = offset

    def offset(self, name):
        """The byte offset of field `name`."""
        return self.fields[name][0]

    def get(self, buf, name, base=0):
        """Field `name` of the struct at byte `base` of `buf`."""
        offset, fmt = self.fields[name]
        return struct.unpack_from("<" + fmt, buf, base + offset)[0]

    def put(self, buf, name, value, base=0):
        """Writes field `name` of the struct at byte `base` of the bytearray `buf`."""
        offset, fmt = self.fields[name]
        struct.pack_into("<" + fmt, buf, base + offset, value)


# ---- protocol facts (not policy), each once; HEADER's line numbers ---------------------------------------
CMD_PHYSICAL = 0x20808513  # NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL, line 137
CMD_PLAIN = 0x20800513  # NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2, line 135: only after NOT_SUPPORTED
API_VERSION, API_REVISION = 1, 0  # THERMAL_SYSTEM_API_VER / _REV, lines 38-39: the client fills these in
EXECUTE_FLAGS_IGNORE_FAIL = 1  # NV2080_CTRL_THERMAL_SYSTEM_EXECUTE_FLAGS_IGNORE_FAIL, line 86: run them all
INSTRUCTION_MAX_COUNT = 0x20  # NV2080_CTRL_THERMAL_SYSTEM_INSTRUCTION_MAX_COUNT, line 404
OPERANDS_BYTES = 8 * 4  # the operand union's widest member, NvU32 space[8], line 345
# NV2080_CTRL_THERMAL_SYSTEM_INSTRUCTION, lines 397-402
INSTRUCTION = Layout(("result", "I"), ("executed", "I"), ("opcode", "I"), ("operands", f"{OPERANDS_BYTES}s"))
# NV2080_CTRL_THERMAL_SYSTEM_EXECUTE_V2_PARAMS, lines 407-415
PARAMS = Layout(
    ("clientAPIVersion", "I"),
    ("clientAPIRevision", "I"),
    ("clientInstructionSizeOf", "I"),
    ("executeFlags", "I"),
    ("successfulInstructions", "I"),
    ("instructionListSize", "I"),
    ("instructionList", f"{INSTRUCTION.size * INSTRUCTION_MAX_COUNT}s"),
)
# NV2080_CTRL_THERMAL_SYSTEM_TARGET_*, lines 73-80: a target's type
TARGET_GPU = 0x1
TARGET_UNKNOWN = 0xFFFFFFFF
TARGET_NAMES = {
    0x0: "none",
    TARGET_GPU: "gpu",
    0x2: "memory",
    0x4: "power supply",
    0x8: "board",
    TARGET_UNKNOWN: "unknown",
}
# What every output field holds before the firmware writes it (build_request): an answer the firmware never
# wrote must not read as data (the 2026-12-30 review: a zero-filled block read 0 degC, inside the plausible
# range, and target index 0, the same class of mistake as the first version's).
UNWRITTEN_TYPE = TARGET_UNKNOWN  # the header's own "unknown" (line 80): never the GPU, so never chosen
UNWRITTEN_INDEX = 0xFFFFFFFF  # a count or target index no 32-instruction list can hold or name
UNWRITTEN_VALUE = -(2**31)  # INT32_MIN for the NvS32 reading: never a temperature, refused by name
# The opcodes sent, each with its operand struct (fields from byte 0 of the union), the fields the client sets
# (the reply must echo them), and the fields the firmware writes, each with its unwritten sentinel and whether
# a reply still holding it is refused outright (True: no real answer equals it) or left to the meaning (False:
# a real target may report TARGET_UNKNOWN, and an unwritten type is then simply not the GPU).
GET_INFO_TARGETS_AVAILABLE = 0x100  # lines 145-159
GET_INFO_TARGET_TYPE = 0x101  # lines 161-187
GET_INFO_SENSORS_AVAILABLE = 0x500  # lines 214-228
GET_INFO_SENSOR_TARGET = 0x520  # lines 278-296
GET_STATUS_SENSOR_READING = 0x1500  # lines 256-275
OPERANDS = {
    GET_INFO_TARGETS_AVAILABLE: (
        Layout(("availableTargets", "I")),
        (),
        {"availableTargets": (UNWRITTEN_INDEX, True)},
    ),
    GET_INFO_TARGET_TYPE: (
        Layout(("targetIndex", "I"), ("type", "I")),
        ("targetIndex",),
        {"type": (UNWRITTEN_TYPE, False)},
    ),
    GET_INFO_SENSORS_AVAILABLE: (
        Layout(("availableSensors", "I")),
        (),
        {"availableSensors": (UNWRITTEN_INDEX, True)},
    ),
    GET_INFO_SENSOR_TARGET: (
        Layout(("sensorIndex", "I"), ("targetIndex", "I")),
        ("sensorIndex",),
        {"targetIndex": (UNWRITTEN_INDEX, True)},
    ),
    GET_STATUS_SENSOR_READING: (
        Layout(("sensorIndex", "I"), ("value", "i")),
        ("sensorIndex",),
        {"value": (UNWRITTEN_VALUE, True)},
    ),
}
# The GSP_RM_CONTROL RPC (tinygrad 0.14.0 autogen nv.py: NV_VGPU_MSG_FUNCTION_GSP_RM_CONTROL in rpc_fns, line
# 226) and its header, rpc_gsp_rm_control_v03_00 (nv.py:3594): the reply names its control in `cmd`, and the
# control's own status is `status`.
RPC_GSP_RM_CONTROL = 76
CONTROL_HEADER = Layout(
    ("hClient", "I"), ("hObject", "I"), ("cmd", "I"), ("status", "I"), ("paramsSize", "I"), ("flags", "I")
)
# NV status values a refusal carries (tinygrad 0.14.0 autogen nv_570.py: NV_ERR_*), named in the log line.
STATUS_NAMES = {
    86: "NOT_SUPPORTED",
    58: "INVALID_PARAM_STRUCT",
    31: "INVALID_ARGUMENT",
    27: "INSUFFICIENT_PERMISSIONS",
    51: "INVALID_OBJECT_HANDLE",
    35: "INVALID_CLIENT",
}
NOT_SUPPORTED = 86


def status_name(code):
    """ "NOT_SUPPORTED (86)" for a known NV status, else the number."""
    return f"{STATUS_NAMES[code]} ({code})" if code in STATUS_NAMES else f"status {code}"


def target_name(kind):
    """A target type's name ("gpu", "memory", ...), else its number in hex."""
    return TARGET_NAMES.get(kind, f"{kind:#x}")


def instruction_base(i):
    """The byte offset of instruction `i` in the parameter block."""
    return PARAMS.offset("instructionList") + INSTRUCTION.size * i


def operands_base(i):
    """The byte offset of instruction `i`'s operand union in the parameter block."""
    return instruction_base(i) + INSTRUCTION.offset("operands")


def build_request(program):
    """The 1432-byte parameter block for `program`, a list of (opcode, {input field: value}): version 1,
    revision 0, the instruction size, IGNORE_FAIL, the list's length, each opcode and its inputs, each output
    field pre-filled with its unwritten sentinel; every other byte 0. Raises ControlFailed when the list is
    longer than INSTRUCTION_MAX_COUNT or an input is not one of its opcode's client fields."""
    if len(program) > INSTRUCTION_MAX_COUNT:
        raise ControlFailed(f"{len(program)} instructions; one list holds {INSTRUCTION_MAX_COUNT}")
    buf = bytearray(PARAMS.size)
    head = {
        "clientAPIVersion": API_VERSION,
        "clientAPIRevision": API_REVISION,
        "clientInstructionSizeOf": INSTRUCTION.size,
        "executeFlags": EXECUTE_FLAGS_IGNORE_FAIL,
        "instructionListSize": len(program),
    }
    for name, value in head.items():
        PARAMS.put(buf, name, value)
    for i, (opcode, inputs) in enumerate(program):
        layout, client, outputs = OPERANDS[opcode]
        INSTRUCTION.put(buf, "opcode", opcode, instruction_base(i))
        for name, value in inputs.items():
            if name not in client:
                raise ControlFailed(f"{name} is not set by the client for opcode {opcode:#x}")
            layout.put(buf, name, value, operands_base(i))
        for name, (sentinel, _) in outputs.items():
            layout.put(buf, name, sentinel, operands_base(i))
    return bytes(buf)


ANOTHER_REQUEST = "a reply to another request"


def parse_reply(params, program):
    """Each instruction's operand fields (a dict per instruction, in order) from the reply's parameter block,
    once the reply is shown to answer `program`; raises ControlFailed naming why when the reply is short, its
    instruction count is not the request's, an instruction does not echo the request's opcode or client
    fields, an instruction failed or did not run, the successful count is not the list's length, or a field
    the firmware should have written still holds its unwritten sentinel."""
    if len(params) < PARAMS.size:
        raise ControlFailed(f"a reply of {len(params)} bytes, not {PARAMS.size}")
    count = PARAMS.get(params, "instructionListSize")
    if count != len(program):
        raise ControlFailed(f"{count} instructions in the reply, not {len(program)}: {ANOTHER_REQUEST}")
    for i, (opcode, inputs) in enumerate(program):
        echoed = INSTRUCTION.get(params, "opcode", instruction_base(i))
        if echoed != opcode:
            raise ControlFailed(
                f"instruction {i} echoes opcode {echoed:#x}, not {opcode:#x}: {ANOTHER_REQUEST}"
            )
        layout = OPERANDS[opcode][0]
        for name, value in inputs.items():
            got = layout.get(params, name, operands_base(i))
            if got != value:
                raise ControlFailed(
                    f"instruction {i} ({opcode:#x}) echoes {name} {got}, not {value}: {ANOTHER_REQUEST}"
                )
        result = INSTRUCTION.get(params, "result", instruction_base(i))
        executed = INSTRUCTION.get(params, "executed", instruction_base(i))
        if result or not executed:
            why = status_name(result) if result else "not executed"
            raise ControlFailed(f"instruction {i} ({opcode:#x}) failed: {why}")
    successful = PARAMS.get(params, "successfulInstructions")
    if successful != len(program):
        raise ControlFailed(f"{successful} successful instructions, not {len(program)}")
    out = []
    for i, (opcode, _) in enumerate(program):
        layout, _, outputs = OPERANDS[opcode]
        fields = {name: layout.get(params, name, operands_base(i)) for name in layout.fields}
        for name, (sentinel, refuse) in outputs.items():
            if refuse and fields[name] == sentinel:
                raise ControlFailed(f"instruction {i} ({opcode:#x}) left {name} unwritten")
        out.append(fields)
    return out


def raw_words(params, count):
    """The first `count` instructions of a reply as raw NvU32 words: [(result, executed, opcode, (eight
    operand words))]; a short reply gives what it holds."""
    words = []
    for i in range(count):
        base = instruction_base(i)
        if base + INSTRUCTION.size > len(params):
            break
        head = tuple(INSTRUCTION.get(params, name, base) for name in ("result", "executed", "opcode"))
        operands = struct.unpack_from(f"<{OPERANDS_BYTES // 4}I", params, operands_base(i))
        words.append(head + (operands,))
    return words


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
    """send(cmd, params, timeout_ms) -> (status word, reply params, the reply's control, the reply's
    paramsSize) for the card `dev`
    (tinygrad's NVDevice through TinyGPU): one GSP_RM_CONTROL RPC on dev.subdevice with the iface's root
    client, as tinygrad's rpc_rm_control sends it (ip.py:582-586, read as the interface), waiting at most
    timeout_ms for the answer (tinygrad's wait_resp raises after it). tinygrad matches a reply by its RPC
    function only, so the reply's own control and size are returned for the caller to check. Raises what
    tinygrad raises (a non-zero RPC result, a timeout)."""

    def send(cmd, params, timeout_ms):
        """One control; its status word, parameter block, the control the reply names and its size."""
        gsp = dev.iface.dev_impl.gsp
        head = bytearray(CONTROL_HEADER.size)
        for name, value in (("hClient", dev.iface.root), ("hObject", dev.subdevice), ("cmd", cmd)):
            CONTROL_HEADER.put(head, name, value)
        CONTROL_HEADER.put(head, "paramsSize", len(params))
        gsp.cmd_q.send_rpc(RPC_GSP_RM_CONTROL, bytes(head) + params)
        res = gsp.stat_q.wait_resp(RPC_GSP_RM_CONTROL, timeout=timeout_ms)
        body = bytes(res[CONTROL_HEADER.size : CONTROL_HEADER.size + len(params)])
        size = CONTROL_HEADER.get(res, "paramsSize")
        return CONTROL_HEADER.get(res, "status"), body, CONTROL_HEADER.get(res, "cmd"), size

    return send


def tinygpu_wait(dev):
    """wait(timeout_ms): one wait for a GSP_RM_CONTROL reply on `dev`'s status queue (to take a late reply off
    it); raises what tinygrad's wait_resp raises."""

    def wait(timeout_ms):
        """Waits once."""
        return dev.iface.dev_impl.gsp.stat_q.wait_resp(RPC_GSP_RM_CONTROL, timeout=timeout_ms)

    return wait


class ThermalControl:
    """The on-demand temperature of one open card. read() finds the GPU's sensor at its first call (once per
    open: a new card open builds a new ThermalControl) and then asks once per call, returning whole degC, or
    None once the path is off (the first failure turns it off for the run, with one log line through `say`).
    `timeout_s` bounds each wait for the GSP's answer and `plausible_c` is the (low, high) range a reading
    must lie in, both from the card guard's data file (temp_control_timeout_s, temperature_plausible_c);
    after a timeout the late reply is taken off the queue once (drain(), waiting at most `drain_s`, the data
    file's temp_control_drain_s) before any later control. `send` and `wait` replace tinygpu_send(dev) and
    tinygpu_wait(dev) in tests."""

    def __init__(self, dev, timeout_s, plausible_c, drain_s, say=None, send=None, wait=None):
        """Nothing is sent until read()."""
        self.send = send or tinygpu_send(dev)
        self.wait = wait or tinygpu_wait(dev)
        self.timeout_ms = int(round(float(timeout_s) * 1000))
        self.drain_ms = int(round(float(drain_s) * 1000))
        self.plausible = (float(plausible_c[0]), float(plausible_c[1]))
        self.say = say or (lambda text: None)
        self.cmd, self.off, self.why = CMD_PHYSICAL, False, None
        self.late = False  # a control timed out: its reply may still come, and must not reach a later control
        self.chosen = None  # (GPU sensor indices, GPU target index), found at the first read of this open
        self.recorded = set()  # the stages whose raw reply has been logged in this open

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

    def _record(self, stage, cmd, program, params):
        """The raw words of `stage`'s reply, once per stage per open: one stderr line (result, executed,
        opcode, the first two operand words of each instruction) and one trace line (all eight)."""
        if stage in self.recorded:
            return
        self.recorded.add(stage)
        words = raw_words(params, len(program))
        short = "; ".join(
            f"[{i}] {op:#x} result {res} executed {ex} operands {ops[0]:#010x} {ops[1]:#010x}"
            for i, (res, ex, op, ops) in enumerate(words)
        )
        self.say(f"card_temp_control: {stage} reply to {cmd:#x}: {short}")
        T.phase(
            "temp_control_reply",
            stage=stage,
            cmd=f"{cmd:#x}",
            instructions=[
                {
                    "result": res,
                    "executed": ex,
                    "opcode": f"{op:#x}",
                    "operands": " ".join(f"{w:08x}" for w in ops),
                }
                for res, ex, op, ops in words
            ],
        )

    def _ask(self, cmd, program, stage):
        """One control carrying `program`: each instruction's operand fields, or ControlFailed (with the NV
        status when there is one)."""
        try:
            status, params, reply_cmd, size = self.send(cmd, build_request(program), self.timeout_ms)
        except ControlFailed:
            raise
        except Exception as e:  # noqa: BLE001 (every way the RPC can fail ends here)
            code = rpc_result(e)
            if code is not None:
                raise ControlFailed(f"{cmd:#x}: the RPC failed: {status_name(code)}", code) from e
            if "Timeout" in str(e):
                # Load-bearing: two reading requests are identical byte for byte, so no echo can tell a late
                # reply of an earlier reading from the answer to this one (a scenario pins it). A timeout must
                # therefore end the path for the run (read() turns it off) and its late reply is only ever
                # drained, never accepted.
                self.late = True
                raise ControlFailed(f"{cmd:#x}: no answer within {self.timeout_ms} ms") from e
            raise ControlFailed(f"{cmd:#x}: {type(e).__name__}: {e}") from e
        if reply_cmd != cmd:  # another control's late reply, matched by its RPC function alone
            raise ControlFailed(f"{cmd:#x}: a reply for control {reply_cmd:#x}, not this one")
        if status:
            raise ControlFailed(f"{cmd:#x}: the control's status word is {status_name(status)}", status)
        if size != PARAMS.size:  # the header's own size of the block that came back
            raise ControlFailed(f"{cmd:#x}: a reply of {size} bytes, not {PARAMS.size}")
        self._record(stage, cmd, program, params)
        return parse_reply(params, program)

    def _execute(self, program, stage):
        """`program` through the control in use; NOT_SUPPORTED from the physical control tries the plain one
        once and keeps it for the run."""
        try:
            return self._ask(self.cmd, program, stage)
        except ControlFailed as e:
            if e.status != NOT_SUPPORTED or self.cmd != CMD_PHYSICAL:
                raise
            self.cmd = CMD_PLAIN
            return self._ask(self.cmd, program, stage)

    def discover(self):
        """Finds the GPU's sensors (see the module's docstring): sets self.chosen to (sensors, target) and
        logs the targets and sensors found; raises ControlFailed naming them when the answer is not exactly
        one GPU target with at least one sensor on it, or its sensors would not fit one reading list."""
        counts = self._execute([(GET_INFO_TARGETS_AVAILABLE, {}), (GET_INFO_SENSORS_AVAILABLE, {})], "counts")
        targets, sensors = counts[0]["availableTargets"], counts[1]["availableSensors"]
        if not targets or not sensors:
            raise ControlFailed(f"the card reports {targets} thermal targets and {sensors} sensors")
        if targets + sensors > INSTRUCTION_MAX_COUNT:
            raise ControlFailed(
                f"the card reports {targets} thermal targets and {sensors} sensors; one instruction list "
                f"holds {INSTRUCTION_MAX_COUNT}"
            )
        program = [(GET_INFO_TARGET_TYPE, {"targetIndex": t}) for t in range(targets)]
        program += [(GET_INFO_SENSOR_TARGET, {"sensorIndex": s}) for s in range(sensors)]
        answer = self._execute(program, "map")
        kinds = [answer[t]["type"] for t in range(targets)]
        names = [answer[targets + s]["targetIndex"] for s in range(sensors)]
        found = "targets: " + ", ".join(f"{t} {target_name(k)}" for t, k in enumerate(kinds))
        found += "; sensors: " + ", ".join(f"{s} -> target {t}" for s, t in enumerate(names))
        beyond = [s for s, t in enumerate(names) if t >= targets]
        if beyond:
            raise ControlFailed(f"sensor {beyond[0]} names a target that does not exist ({found})")
        gpu = [t for t, k in enumerate(kinds) if k == TARGET_GPU]
        if len(gpu) != 1:
            which = "no target is the GPU" if not gpu else "several targets are the GPU"
            raise ControlFailed(f"{which} ({found})")
        on_gpu = [s for s, t in enumerate(names) if t == gpu[0]]
        if not on_gpu:
            raise ControlFailed(f"no sensor names the GPU target {gpu[0]} ({found})")
        if len(self._reading_program(on_gpu, gpu[0])) > INSTRUCTION_MAX_COUNT:
            raise ControlFailed(
                f"{len(on_gpu)} sensors name the GPU target {gpu[0]}; one reading list holds "
                f"{INSTRUCTION_MAX_COUNT} instructions ({found})"
            )
        self.chosen = (tuple(on_gpu), gpu[0])
        if len(on_gpu) == 1:
            which = f"reading sensor {on_gpu[0]} (target {gpu[0]}, the GPU)"
        else:
            listed = ", ".join(str(x) for x in on_gpu)
            which = f"reading sensors {listed} (target {gpu[0]}, the GPU; the hottest each time)"
        self.say(f"card_temp_control: {found}; {which}")

    @staticmethod
    def _reading_program(sensors, target):
        """The reading's instruction list: every GPU sensor's target, the target's type, every sensor's
        value."""
        program = [(GET_INFO_SENSOR_TARGET, {"sensorIndex": s}) for s in sensors]
        program.append((GET_INFO_TARGET_TYPE, {"targetIndex": target}))
        return program + [(GET_STATUS_SENSOR_READING, {"sensorIndex": s}) for s in sensors]

    def _reading(self):
        """One reading of every GPU sensor, re-verified in the same reply: the hottest in whole degC, or
        ControlFailed when a sensor no longer names the GPU target, the target is no longer the GPU, or any
        one value is not plausible."""
        sensors, target = self.chosen
        answer = self._execute(self._reading_program(sensors, target), "reading")
        names, kind = answer[: len(sensors)], answer[len(sensors)]
        values = [a["value"] for a in answer[len(sensors) + 1 :]]
        for sensor, named in zip(sensors, names):
            if named["targetIndex"] != target or kind["type"] != TARGET_GPU:
                raise ControlFailed(
                    f"sensor {sensor} now names target {named['targetIndex']}, and target {target} is "
                    f"{target_name(kind['type'])}: no longer the GPU found at the open"
                )
        lo, hi = self.plausible
        for sensor, value in zip(sensors, values):
            if not lo <= value <= hi:
                raise ControlFailed(f"sensor {sensor} read {value} degC, outside {lo:g}..{hi:g} degC")
        hottest = max(values)
        if "first reading" not in self.recorded:  # once per open: which sensor gave the guard its value
            self.recorded.add("first reading")
            if len(sensors) == 1:
                self.say(f"card_temp_control: first reading {hottest} degC from sensor {sensors[0]}")
            else:
                each = ", ".join(f"sensor {s} at {v}" for s, v in zip(sensors, values))
                self.say(f"card_temp_control: first reading {hottest} degC, the hottest of {each}")
        return hottest

    def read(self):
        """The GPU temperature in whole degC, or None when the path is off; the first call finds the GPU's
        sensor first."""
        if self.off:
            return None
        try:
            if self.chosen is None:
                self.discover()
            return self._reading()
        except ControlFailed as e:
            # off for the run on ANY failure, a timeout included: see _ask on why a late reply must never be
            # taken (identical reading requests cannot be told apart by their echoes)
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
