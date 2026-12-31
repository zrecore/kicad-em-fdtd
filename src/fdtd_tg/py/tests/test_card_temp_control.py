"""Step definitions for features/card_temp_control.feature (tinygpu_helper/thermal.py and the card guard's
temperature-only mode). A fake GSP stands at tinygrad's queue level (iface.root, subdevice,
dev_impl.gsp.cmd_q.send_rpc and stat_q.wait_resp), so the request's bytes, the RPC header the helper builds
and the status word it reads back are all checked. Behind it a fake firmware executes whatever instruction
list arrives, decoded with the numbers of ctrl2080thermal.h (open-gpu-kernel-modules 610.43.03) written out
here, never with thermal.py's layouts, so a wrong offset in the helper cannot be mirrored by the fake. No card
is opened."""

import json
import pathlib
import struct
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import guard as G
from tinygpu_helper import kernels as K
from tinygpu_helper import overrides as O
from tinygpu_helper import thermal as TH
from tinygpu_helper import trace as T

scenarios("features/card_temp_control.feature")

DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"
ROOT, SUBDEVICE = 0xC1D00001, 0xCAFE0002  # synthetic handles
# ctrl2080thermal.h at 610.43.03, written out independently of thermal.py: the parameter block's six NvU32
# (lines 407-415), then 32 instructions (line 404) of 44 bytes: result, executed, opcode, a 32-byte operand
# union (lines 345, 397-402); a target's type (lines 73-80).
H_LIST, H_INSTR, H_OPCODE, H_OPERANDS, H_COUNT, H_PARAMS = 24, 44, 8, 12, 32, 1432
H_SUCCESSFUL, H_LIST_SIZE = 16, 20  # successfulInstructions, instructionListSize (lines 412-413)
# The client field of each opcode's operands (byte 0 of the union, lines 184-186, 293-295, 272-274): what a
# reply must echo; the output word sits at byte 4 (0x101 type, 0x520 targetIndex, 0x1500 value) or byte 0
# (the counts).
H_INPUT = {0x101: "targetIndex", 0x520: "sensorIndex", 0x1500: "sensorIndex"}
TYPES = {"none": 0, "gpu": 1, "memory": 2, "power supply": 4, "board": 8, "unknown": 0xFFFFFFFF}
NV_ERR_INVALID_ARGUMENT = 31


class FakeFirmware:
    """The GSP's thermal system as the header describes it: `types` (one target type per target), `sensors`
    (each sensor's target index) and `readings` (each sensor's value in whole degC, or a function of how many
    readings were asked so far). `counts` replaces the reported (targets, sensors); `faults` maps an opcode
    to what every instruction with that opcode does wrong: ("fail", NV status), ("skip",) (not executed),
    ("silent",) (executed and OK, but writes no output), ("echo", field, value) (the reply's copy of a client
    field, or of the opcode, changed). A key (opcode, "reading") applies only in a request that reads a value
    (one with 0x1500), so a fault can pass the discovery and spoil the reading alone."""

    def __init__(self, types, sensors, readings, counts=None, faults=None):
        """The firmware's state."""
        self.types, self.sensors, self.readings = list(types), list(sensors), readings
        self.counts, self.faults, self.asked_readings = counts, dict(faults or {}), 0
        self.requests = []  # each request's parameter block, as sent

    def value(self, sensor):
        """Sensor `sensor`'s reading now."""
        r = self.readings
        return r(self.asked_readings) if callable(r) else r[sensor]

    def execute(self, params):
        """The reply's parameter block for the request `params`."""
        self.requests.append(bytes(params))
        buf = bytearray(params)
        n = struct.unpack_from("<I", buf, 20)[0]
        targets, sensors = self.counts or (len(self.types), len(self.sensors))
        listed = [
            struct.unpack_from("<I", buf, H_LIST + H_INSTR * i + H_OPCODE)[0] for i in range(min(n, H_COUNT))
        ]
        reading = 0x1500 in listed
        ok = 0
        for i in range(min(n, H_COUNT)):
            base = H_LIST + H_INSTR * i
            opcode = struct.unpack_from("<I", buf, base + H_OPCODE)[0]
            ops = base + H_OPERANDS
            index = struct.unpack_from("<I", buf, ops)[0]
            result = 0
            fault = self.faults.get((opcode, "reading")) if reading else None
            fault = fault or self.faults.get(opcode)
            if fault and fault[0] == "silent":
                pass  # executed and OK below, but nothing written: the request's bytes stay as sent
            elif opcode == 0x100:
                struct.pack_into("<I", buf, ops, targets)
            elif opcode == 0x500:
                struct.pack_into("<I", buf, ops, sensors)
            elif opcode == 0x101 and index < len(self.types):
                struct.pack_into("<I", buf, ops + 4, self.types[index])
            elif opcode == 0x520 and index < len(self.sensors):
                struct.pack_into("<I", buf, ops + 4, self.sensors[index])
            elif opcode == 0x1500 and index < len(self.sensors):
                struct.pack_into("<i", buf, ops + 4, self.value(index))
                self.asked_readings += 1
            else:
                result = NV_ERR_INVALID_ARGUMENT
            executed = 1
            if fault and fault[0] == "fail":
                result = fault[1]
            elif fault and fault[0] == "skip":
                executed = 0
            elif fault and fault[0] == "echo" and fault[1] == "opcode":
                struct.pack_into("<I", buf, base + H_OPCODE, fault[2])
            elif fault and fault[0] == "echo":
                struct.pack_into("<I", buf, ops, fault[2])  # every client field here is at byte 0
            struct.pack_into("<II", buf, base, result, executed)
            ok += executed and not result
        struct.pack_into("<I", buf, 16, ok)
        return bytes(buf)

    def outputs(self, k):
        """The output words of request `k` as sent (byte 0 for the counts, byte 4 otherwise)."""
        req = self.requests[k]
        n = struct.unpack_from("<I", req, H_LIST_SIZE)[0]
        out = []
        for i in range(n):
            base = H_LIST + H_INSTR * i
            opcode = struct.unpack_from("<I", req, base + H_OPCODE)[0]
            at = base + H_OPERANDS + (4 if opcode in H_INPUT else 0)
            out.append(struct.unpack_from("<I", req, at)[0])
        return out

    def opcodes(self, k):
        """The (opcode, first operand word) pairs of request `k`."""
        req = self.requests[k]
        n = struct.unpack_from("<I", req, 20)[0]
        return [struct.unpack_from("<II", req, H_LIST + H_INSTR * i + H_OPCODE) for i in range(n)]


class FakeGsp:
    """tinygrad's GSP queues as thermal.tinygpu_send uses them: send_rpc records (function, control header,
    params) and wait_resp answers through `answer(cmd, params)`, which returns the reply's (status word,
    params, control) or raises as tinygrad would."""

    def __init__(self, answer):
        """`answer(cmd, params)` gives the reply for control `cmd` carrying `params`."""
        self.answer, self.sent, self.waits = answer, [], []
        self.cmd_q = types.SimpleNamespace(send_rpc=self._send)
        self.stat_q = types.SimpleNamespace(wait_resp=self._wait)

    def _send(self, func, msg):
        """Records the RPC (the 24-byte control header, rpc_gsp_rm_control_v03_00, then the params)."""
        hclient, hobject, cmd, status, size, flags = struct.unpack_from("<IIIIII", msg, 0)
        self.sent.append({"func": func, "client": hclient, "object": hobject, "cmd": cmd, "size": size})
        self.last = (cmd, bytes(msg[24:]))

    def _wait(self, func, timeout=10000):
        """The answer to the last RPC as reply bytes; records the wait asked for (ms)."""
        self.waits.append((func, timeout))
        status, params, cmd, *size = self.answer(*self.last)  # a fourth item: the header's paramsSize
        size = size[0] if size else len(params)
        return struct.pack("<IIIIII", ROOT, SUBDEVICE, cmd, status, size, 0) + params


def faulty_answer(fw, fault):
    """answer(cmd, params) for FakeGsp: the firmware's reply, then spoilt as `fault` says (the scenario's
    words): the map's reply given back to the reading, the successful count one off, the instruction count
    changed, a reply cut to 1000 bytes, or a whole reply whose control header says 1000 bytes."""
    replies = []

    def answer(cmd, params):
        """Executes the list, then spoils the reply."""
        reply = bytearray(fw.execute(params))
        n = struct.unpack_from("<I", params, H_LIST_SIZE)[0]
        opcodes = [struct.unpack_from("<I", params, H_LIST + H_INSTR * i + H_OPCODE)[0] for i in range(n)]
        if fault == "answers the reading with the map's reply" and 0x1500 in opcodes:
            return 0, replies[-1], cmd  # a stale reply of the same control, to another request
        replies.append(bytes(reply))
        ok = struct.unpack_from("<I", reply, H_SUCCESSFUL)[0]
        if fault == "reports one more successful instruction than ran":
            struct.pack_into("<I", reply, H_SUCCESSFUL, ok + 1)
        elif fault == "reports one fewer successful instruction than ran":
            struct.pack_into("<I", reply, H_SUCCESSFUL, ok - 1)
        elif fault == "changes the instruction count in its reply":
            struct.pack_into("<I", reply, H_LIST_SIZE, n + 1)
        elif fault == "sends a short reply":
            reply = reply[:1000]
        elif fault == "names a wrong size in its control header":
            return 0, bytes(reply), cmd, 1000
        return 0, bytes(reply), cmd

    return answer


def firmware_answer(fw, refuse=None):
    """answer(cmd, params) for FakeGsp: the firmware's reply naming the control asked; `refuse(cmd)` may
    raise first (an RPC refusal)."""

    def answer(cmd, params):
        """Executes the list."""
        if refuse is not None:
            refuse(cmd)
        return 0, fw.execute(params), cmd

    return answer


def fake_dev(gsp):
    """tinygrad's NVDevice as far as thermal.tinygpu_send reaches into it."""
    iface = types.SimpleNamespace(root=ROOT, dev_impl=types.SimpleNamespace(gsp=gsp))
    return types.SimpleNamespace(iface=iface, subdevice=SUBDEVICE)


def rpc_failed(result):
    """tinygrad's error for a non-zero RPC result (ip.py read_resp)."""
    return RuntimeError(f"RPC call 76 failed with result {result}")


@pytest.fixture
def st(tmp_path):
    """The scenario's state."""
    s = {"log": [], "tmp": tmp_path, "now": 0.0, "stream": tmp_path / "card_sensors.jsonl"}
    yield s
    T.stop()


def _rules():
    """The project's data file's rules."""
    return G.rules(G.load_data(DATA))


def _control(st, answer):
    """A ThermalControl on a fake GSP answering with `answer`, with the data file's limits."""
    st["gsp"] = FakeGsp(answer)
    r = _rules()
    st["control"] = TH.ThermalControl(
        fake_dev(st["gsp"]),
        timeout_s=r["temp_control_timeout_s"],
        plausible_c=r["temperature_plausible_c"],
        drain_s=r["temp_control_drain_s"],
        say=st["log"].append,
    )
    st["source"] = TH.TempControlSource(st["control"])


def _words(text):
    """A comma-separated list as words."""
    return [w.strip() for w in text.split(",") if w.strip()]


def _firmware(st, targets, sensors, readings, **kw):
    """A fake firmware from the scenario's words, behind a ThermalControl."""
    st["fw"] = FakeFirmware(
        [TYPES[t] for t in _words(targets)],
        [int(s) for s in _words(sensors)],
        [int(v) for v in _words(readings)],
        **kw,
    )
    _control(st, firmware_answer(st["fw"]))


# ---- the layouts -------------------------------------------------------------------------------------------
LAYOUTS = {
    "EXECUTE_V2_PARAMS": lambda: TH.PARAMS,
    "INSTRUCTION": lambda: TH.INSTRUCTION,
    "TARGETS_AVAILABLE_OPERANDS": lambda: TH.OPERANDS[0x100][0],
    "TARGET_TYPE_OPERANDS": lambda: TH.OPERANDS[0x101][0],
    "SENSORS_AVAILABLE_OPERANDS": lambda: TH.OPERANDS[0x500][0],
    "SENSOR_TARGET_OPERANDS": lambda: TH.OPERANDS[0x520][0],
    "SENSOR_READING_OPERANDS": lambda: TH.OPERANDS[0x1500][0],
    "CONTROL_HEADER": lambda: TH.CONTROL_HEADER,
}


@then("the thermal layouts match ctrl2080thermal.h at 610.43.03")
def _t_layouts(st, datatable):
    """Every row's field at its documented offset with its documented size and signedness (U32: struct "I",
    S32: "i", raw: bytes); the line column names the header line it was read from (0: tinygrad's nv.py:3594,
    the RPC control header), for the reader."""
    kinds = {"U32": "I", "S32": "i"}
    for name, field, offset, size, kind, _line in datatable[1:]:
        layout = LAYOUTS[name]()
        assert layout.offset(field) == int(offset), (name, field, layout.offset(field))
        fmt = layout.fields[field][1]
        assert struct.calcsize("<" + fmt) == int(size), (name, field, fmt)
        assert fmt == kinds.get(kind, f"{size}s"), (name, field, fmt, kind)


@then("the parameter block is 1432 bytes, an instruction 44, the list holds 32 and TARGET_GPU is 1")
def _t_sizes(st):
    """The sizes and the one target type the helper looks for."""
    assert (TH.PARAMS.size, TH.INSTRUCTION.size, TH.INSTRUCTION_MAX_COUNT) == (H_PARAMS, H_INSTR, H_COUNT)
    assert TH.TARGET_GPU == TYPES["gpu"] == 1


# ---- the requests ------------------------------------------------------------------------------------------
@then(
    parsers.parse(
        "the first request is 1432 bytes with version 1, revision 0, instruction size 44, flags IGNORE_FAIL "
        "and {n:d} instructions"
    )
)
def _t_header(st, n):
    """The six header words of the first request."""
    req = st["fw"].requests[0]
    assert len(req) == H_PARAMS
    assert struct.unpack_from("<IIIIII", req, 0) == (1, 0, 44, 1, 0, n)


@then(
    "its instructions are 0x100, then 0x500, their outputs hold the unwritten sentinel, and every other byte "
    "is 0"
)
def _t_counts_request(st):
    """The two count opcodes; each count pre-filled with 0xFFFFFFFF (no list can hold that many); zeros
    elsewhere."""
    req = bytearray(st["fw"].requests[0])
    assert st["fw"].opcodes(0) == [(0x100, 0xFFFFFFFF), (0x500, 0xFFFFFFFF)]
    for i in range(2):
        struct.pack_into("<II", req, H_LIST + H_INSTR * i + H_OPCODE, 0, 0)
    struct.pack_into("<IIIIII", req, 0, 0, 0, 0, 0, 0, 0)
    assert not any(req)


ORDINALS = {"first": 0, "second": 1, "third": 2}


@then(parsers.re(r"the (?P<nth>second|third) request lists (?P<items>.+)"))
def _t_request_lists(st, nth, items):
    """The request's opcodes and their client field in order ("0x520 for sensor 0, then 0x101 for target 0");
    every output field pre-filled with its unwritten sentinel (type: TARGET_UNKNOWN; index: 0xFFFFFFFF; value:
    INT32_MIN)."""
    want = []
    for item in items.split(", then "):
        opcode, _, _, index = item.split()
        want.append((int(opcode, 16), int(index)))
    k = ORDINALS[nth]
    got = st["fw"].opcodes(k)
    req = st["fw"].requests[k]
    inputs = [struct.unpack_from("<I", req, H_LIST + H_INSTR * i + H_OPERANDS)[0] for i in range(len(got))]
    assert [(op, idx) for (op, _), idx in zip(got, inputs)] == want, got
    sentinels = {0x101: 0xFFFFFFFF, 0x520: 0xFFFFFFFF, 0x1500: 0x80000000}
    assert st["fw"].outputs(k) == [sentinels[op] for op, _ in want]


# ---- fake firmwares ----------------------------------------------------------------------------------------
@given(
    parsers.parse(
        'a fake firmware with targets "{targets}" and sensors on targets "{sensors}" reading "{readings}"'
    )
)
def _g_firmware(st, targets, sensors, readings):
    """Targets by type name, each sensor's target index, each sensor's reading."""
    _firmware(st, targets, sensors, readings)


@given(
    parsers.parse(
        'a fake firmware with targets "{targets}" and sensors on targets "{sensors}" reading "{readings}" '
        "whose {opcode} instructions {fault}"
    )
)
def _g_firmware_fault(st, targets, sensors, readings, opcode, fault):
    """As above, with every instruction of `opcode` failing ("fail with N"), not executed, executed and OK but
    writing nothing ("write nothing"), or echoing a changed field ("echo FIELD VALUE"); "in the reading only
    ..." spoils only the reading's instructions, after a discovery that passed."""
    key = int(opcode, 16)
    if fault.startswith("in the reading only "):
        fault, key = fault[len("in the reading only ") :], (key, "reading")
    words = fault.split()
    if fault.startswith("fail with"):
        how = ("fail", int(words[-1]))
    elif fault == "write nothing":
        how = ("silent",)
    elif words[0] == "echo":
        how = ("echo", words[1], int(words[2], 0))
    else:
        how = ("skip",)
    _firmware(st, targets, sensors, readings, faults={key: how})


@given(
    parsers.parse(
        'a fake firmware with targets "{targets}" and sensors on targets "{sensors}" reading "{readings}" '
        "that {fault}"
    )
)
def _g_firmware_reply_fault(st, targets, sensors, readings, fault):
    """As above, with every reply spoilt as `fault` says (faulty_answer)."""
    st["fw"] = FakeFirmware(
        [TYPES[t] for t in _words(targets)],
        [int(x) for x in _words(sensors)],
        [int(v) for v in _words(readings)],
    )
    _control(st, faulty_answer(st["fw"], fault))


@given(
    parsers.parse(
        'a fake firmware with targets "{targets}" and sensors on targets "{sensors}" whose readings go '
        '"{readings}" and whose second reading is answered with the first reading\'s reply'
    )
)
def _g_stale_reading(st, targets, sensors, readings):
    """Readings that change from one request to the next; the second reading request is answered with the
    first reading's reply (a late reply of an identical request, as after a timeout)."""
    values = [int(v) for v in _words(readings)]
    st["fw"] = FakeFirmware(
        [TYPES[t] for t in _words(targets)],
        [int(x) for x in _words(sensors)],
        lambda k: values[min(k, len(values) - 1)],
    )
    replies = []

    def answer(cmd, params):
        """Executes the list; the second reading gets the first reading's reply."""
        reply = st["fw"].execute(params)
        n = struct.unpack_from("<I", params, H_LIST_SIZE)[0]
        opcodes = [struct.unpack_from("<I", params, H_LIST + H_INSTR * i + H_OPCODE)[0] for i in range(n)]
        if 0x1500 in opcodes:
            replies.append(reply)
            reply = replies[0]
        return 0, reply, cmd

    _control(st, answer)


@then(parsers.parse("the samples read {a:g} and {b:g} degC"))
def _t_two_values(st, a, b):
    """Two readings, these values."""
    assert [r for r, _ in st["samples"]] == [{"temperature_c": a}, {"temperature_c": b}], st["samples"]


@then("a reading request is identical to the one before it, byte for byte")
def _t_identical_requests(st):
    """Requests 2 and 3 (the two readings) are the same bytes: no echo can tell their replies apart."""
    assert st["fw"].requests[2] == st["fw"].requests[3]


@given(parsers.parse("a fake firmware with a GPU target and {n:d} sensors, all on it"))
def _g_all_on_gpu(st, n):
    """One GPU target; every sensor names it and reads 40 degC."""
    st["fw"] = FakeFirmware([TYPES["gpu"]], [0] * n, [40] * n)
    _control(st, firmware_answer(st["fw"]))


@given(parsers.parse("a fake firmware that reports {targets:d} targets and {sensors:d} sensors"))
def _g_counts(st, targets, sensors):
    """Reported counts that the scenario names (one GPU target and one sensor behind them)."""
    st["fw"] = FakeFirmware([TYPES["gpu"]], [0], [40], counts=(targets, sensors))
    _control(st, firmware_answer(st["fw"]))


@given(
    parsers.parse(
        "a fake firmware with a GPU target, a board target and {n:d} sensors, only sensor {s:d} on the GPU, "
        "reading {d:d}"
    )
)
def _g_full_list(st, n, s, d):
    """Target 0 the GPU, target 1 the board; every sensor on the board but sensor `s`."""
    sensors = [0 if i == s else 1 for i in range(n)]
    st["fw"] = FakeFirmware([TYPES["gpu"], TYPES["board"]], sensors, [d] * n)
    _control(st, firmware_answer(st["fw"]))


@given(
    parsers.parse(
        "a fake firmware whose GPU sensor reads the data file's plausible {edge}, then one degree {beyond}"
    )
)
def _g_plausible(st, edge, beyond):
    """One GPU sensor reading temperature_plausible_c's top (or bottom), then one beyond it."""
    lo, hi = (int(v) for v in _rules()["temperature_plausible_c"])
    at, step = (hi, 1) if edge == "maximum" else (lo, -1)
    st["edge"] = at
    st["fw"] = FakeFirmware([TYPES["gpu"]], [0], lambda k: at if k == 0 else at + step)
    _control(st, firmware_answer(st["fw"]))


@given(
    parsers.parse(
        "a fake firmware that refuses 0x20808513 with RPC result {r:d} and reads {d:d} degC through "
        "0x20800513"
    )
)
def _g_fallback(st, r, d):
    """The physical control refused by the RPC; the plain one answers."""

    def refuse(cmd):
        """Refuses the physical control."""
        if cmd == TH.CMD_PHYSICAL:
            raise rpc_failed(r)

    st["fw"] = FakeFirmware([TYPES["gpu"]], [0], [d])
    _control(st, firmware_answer(st["fw"], refuse))


@given(parsers.parse("a fake GSP that refuses every temperature control with RPC result {r:d}"))
def _g_refuses(st, r):
    """Both controls refused by the RPC."""

    def answer(cmd, params):
        """Refuses."""
        raise rpc_failed(r)

    _control(st, answer)


@given(parsers.parse("a fake GSP whose temperature reply has status word {s:d} in its control header"))
def _g_status(st, s):
    """RPC success, the control's own status set."""
    fw = FakeFirmware([TYPES["gpu"]], [0], [47])
    _control(st, lambda cmd, params: (s, fw.execute(params), cmd))


@given("a fake GSP that never answers the temperature control")
def _g_never(st):
    """tinygrad's timeout (ip.py wait_resp)."""

    def answer(cmd, params):
        """Times out."""
        raise RuntimeError("Timeout waiting for RPC response for command 76")

    _control(st, answer)


@given(parsers.parse("a fake GSP whose temperature reply names control {cmd}"))
def _g_other_cmd(st, cmd):
    """RPC success, but the reply is another control's (a late answer to something else)."""
    fw = FakeFirmware([TYPES["gpu"]], [0], [47])
    _control(st, lambda c, params: (0, fw.execute(params), int(cmd, 16)))


@given("a fake GSP that never answers the temperature control in time, then sends its late reply")
def _g_late(st):
    """The first wait times out; the late reply is there at the next wait (the drain)."""
    calls = []
    fw = FakeFirmware([TYPES["gpu"]], [0], [47])

    def answer(cmd, params):
        """Times out once, then answers."""
        calls.append(cmd)
        if len(calls) == 1:
            raise RuntimeError("Timeout waiting for RPC response for command 76")
        return 0, fw.execute(params), cmd

    _control(st, answer)


@given("a trace file")
def _g_trace(st):
    """The synced trace, into the scenario's folder."""
    st["trace"] = st["tmp"] / "trace.jsonl"
    T.start(environ={T.ENV: str(st["trace"])}, sync=lambda fd: None, at_exit=False)


# ---- reading -----------------------------------------------------------------------------------------------
@when(parsers.parse("the temperature is read {n:d} times"))
def _w_read_n(st, n):
    """`n` reads of the source."""
    st["samples"] = [st["source"].read() for _ in range(n)]


@when("the temperature is read twice")
def _w_read_twice(st):
    """Two reads."""
    _w_read_n(st, 2)


@when("the temperature is read once")
def _w_read_once(st):
    """One read."""
    _w_read_n(st, 1)


@when(parsers.parse("the temperature is read {n:d} more times"))
def _w_read_more(st, n):
    """`n` more reads, after the ones before."""
    st["samples"] += [st["source"].read() for _ in range(n)]


@when(parsers.parse('the firmware now says the targets are "{targets}"'))
def _w_retype(st, targets):
    """The targets' types change after the open."""
    st["fw"].types = [TYPES[t] for t in _words(targets)]


@when(parsers.parse('the firmware now says the sensors are on targets "{sensors}"'))
def _w_remap(st, sensors):
    """The sensors' targets change after the open."""
    st["fw"].sensors = [int(s) for s in _words(sensors)]


@then(parsers.parse("both samples read {d:g} degC with a fresh timestamp each time"))
def _t_both(st, d):
    """Two readings of `d`, their temperature timestamps moving."""
    (r1, s1), (r2, s2) = st["samples"]
    assert r1 == {"temperature_c": d} and r2 == {"temperature_c": d}, (st["samples"], st["log"])
    assert s1["temperature_gpu"] != s2["temperature_gpu"] and s1["temperature_gpu"]


@then(parsers.parse("the sample reads {d:g} degC"))
def _t_one(st, d):
    """One reading of `d`."""
    assert st["samples"][0][0] == {"temperature_c": d}, (st["samples"], st["log"])


@then(parsers.parse("the first sample read {d:g} degC and the others have no temperature"))
def _t_first_only(st, d):
    """A reading, then none."""
    assert st["samples"][0][0] == {"temperature_c": d}, (st["samples"], st["log"])
    assert all(r == {} and s == {} for r, s in st["samples"][1:]), st["samples"]


@then(parsers.parse("the first sample reads the plausible {edge} and the others have no temperature"))
def _t_plausible(st, edge):
    """The range's edge is taken; one degree beyond it is not."""
    _t_first_only(st, float(st["edge"]))


@then(
    "every control sent was 0x20808513 on the subdevice, waiting at most the data file's "
    "temp_control_timeout_s"
)
def _t_sent(st):
    """GSP_RM_CONTROL (76), the iface's root client, the subdevice, 1432 bytes, the bounded wait."""
    timeout = _rules()["temp_control_timeout_s"]
    for s in st["gsp"].sent:  # the literal the step names, not thermal.py's constant
        assert s == {"func": 76, "client": ROOT, "object": SUBDEVICE, "cmd": 0x20808513, "size": 1432}
    assert st["gsp"].waits and all(w == (76, int(timeout * 1000)) for w in st["gsp"].waits)


@then(parsers.parse("the controls sent were {cmds}"))
def _t_cmds(st, cmds):
    """The controls in order."""
    assert [hex(s["cmd"]) for s in st["gsp"].sent] == _words(cmds)


@then("no sample has a temperature")
def _t_none(st):
    """Every reading empty, with no timestamp."""
    assert all(r == {} and s == {} for r, s in st["samples"]), st["samples"]


@then(
    parsers.parse('the helper logged once that the temperature control is off for this run, naming "{text}"')
)
def _t_off(st, text):
    """One line saying the path is off, naming the reason."""
    hits = [x for x in st["log"] if "card_temp_control: off for this run" in x]
    assert len(hits) == 1 and text in hits[0], st["log"]


@then(parsers.parse('the helper logged "{text}"'))
def _t_logged(st, text):
    """A line holding `text`."""
    assert any(text in x for x in st["log"]), st["log"]


@then("no sensor reading was asked")
def _t_no_reading(st):
    """No request carried GET_STATUS_SENSOR_READING (0x1500)."""
    fw = st["fw"]
    assert all(op != 0x1500 for k in range(len(fw.requests)) for op, _ in fw.opcodes(k)), fw.requests


@then("only the counts request was sent")
def _t_counts_only(st):
    """One request, the counts."""
    assert len(st["fw"].requests) == 1 and [op for op, _ in st["fw"].opcodes(0)] == [0x100, 0x500]


@then("the helper logged the reading reply once")
def _t_reading_once(st):
    """The first reading's raw reply, not the second's."""
    hits = [x for x in st["log"] if "reading reply to" in x]
    assert len(hits) == 1 and "[2] 0x1500" in hits[0], st["log"]


@then(
    "the trace has one temp_control_reply line each for the counts, the map and the reading, with eight "
    "operand words per instruction"
)
def _t_trace(st):
    """The trace's reply lines, raw words in hex."""
    lines = [json.loads(x) for x in st["trace"].read_text().splitlines()]
    replies = [x for x in lines if x["phase"] == "temp_control_reply"]
    assert [x["stage"] for x in replies] == ["counts", "map", "reading"], replies
    assert [len(x["instructions"]) for x in replies] == [2, 4, 3], replies
    for x in replies:
        for ins in x["instructions"]:
            assert len(ins["operands"].split()) == 8 and all(len(w) == 8 for w in ins["operands"].split()), (
                ins
            )
    assert replies[0]["instructions"][0]["operands"].split()[0] == "00000002"  # two targets


@then("the late reply was drained once, waiting at most the data file's temp_control_drain_s")
def _t_drained(st):
    """Two waits in all: the control's bounded one, then one drain bounded by temp_control_drain_s; one RPC
    sent."""
    r = _rules()
    assert len(st["gsp"].sent) == 1, st["gsp"].sent
    assert st["gsp"].waits == [
        (76, int(r["temp_control_timeout_s"] * 1000)),
        (76, int(r["temp_control_drain_s"] * 1000)),
    ], st["gsp"].waits


@then("the helper logged that the late reply was drained")
def _t_drained_log(st):
    """Logged."""
    assert any("late reply" in x and "drained" in x for x in st["log"]), st["log"]


@when("card_temp_control and guard_unwatched are turned on together for that card")
def _w_pair(st):
    """--override card_temp_control=on --override guard_unwatched=on."""
    try:
        M.set_overrides(
            st["cache"], st["uuid"], ["card_temp_control=on", "guard_unwatched=on"], prefetch=None
        )
        st["error"] = None
    except O.OverrideError as e:
        st["error"] = e


@then(parsers.parse('the setup command refuses naming "{text}"'))
def _t_setup_refuses(st, text):
    """Refused at setup."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


@then("the card's record has no overrides")
def _t_no_record(st):
    """Nothing recorded."""
    assert not K.card_record(st["cache"], st["uuid"]).get("overrides")


# ---- the temperature-only guard ----------------------------------------------------------------------------
def _guard_on(st, card):
    """A guard on the scenario's source, with the fake clock (a sleep moves it)."""

    def sleep(s):
        """The fake clock moves."""
        st["now"] += s

    st["guard"] = G.Guard(
        st["source"],
        G.load_data(DATA),
        card,
        stream=st["stream"],
        say=st["log"].append,
        clock=lambda: st["now"],
        sleep=sleep,
    )


def _temp_guard(st, answers):
    """A guard on a fake firmware whose GPU sensor reads each value of `answers` in turn (past the end, the
    last again); None: the RPC carrying that reading is refused, which turns the path off."""
    queue = list(answers)
    fw = FakeFirmware([TYPES["gpu"]], [0], lambda k: queue[min(k, len(queue) - 1)])

    def answer(cmd, params):
        """Executes the list; a reading whose value is None is refused by the RPC."""
        reading = struct.unpack_from("<I", params, 20)[0] == 3  # the reading request's three instructions
        if reading and queue[min(fw.asked_readings, len(queue) - 1)] is None:
            raise rpc_failed(86)
        return 0, fw.execute(params), cmd

    _control(st, answer)
    _guard_on(st, st["card"])


@given(
    parsers.parse(
        'a temperature-only guard for the card "{card}" whose control reads {a:d} degC, then {b:d} degC'
    )
)
def _g_temp_guard(st, card, a, b):
    """Two readings."""
    st["card"] = card
    _temp_guard(st, [a, b])


@given(
    parsers.parse(
        'a temperature-only guard for the card "{card}" whose control reads {a:d} degC, then turns off'
    )
)
def _g_temp_guard_off(st, card, a):
    """One reading, then a refusal (the path goes off)."""
    st["card"] = card
    _temp_guard(st, [a, None])


@given(
    parsers.parse(
        'a temperature-only guard for the card "{card}" on a fake firmware with targets "{targets}" and '
        'sensors on targets "{sensors}"'
    )
)
def _g_temp_guard_fw(st, card, targets, sensors):
    """A guard on a firmware the scenario describes (each sensor reading 40)."""
    _firmware(st, targets, sensors, ", ".join("40" for _ in _words(sensors)))
    _guard_on(st, card)


@when("the guard waits for its first readings")
def _w_wait_first(st):
    """INIT's wait for the first readings (first_sample_wait_s on the fake clock)."""
    st["ready"] = st["guard"].wait_first()


@then(parsers.parse("the guard refuses the run by rule R{rule:d} before it starts"))
def _t_first_refusal(st, rule):
    """Not ready, and the refusal is a STOP by `rule`."""
    assert st["ready"] is False
    alarm = st["guard"].first_refusal()
    assert alarm.rule == rule and alarm.action == G.STOP, alarm


@when(parsers.parse("the guard samples at {a:g} and {b:g} s while stepping"))
def _w_two(st, a, b):
    """Two ticks."""
    for t in (a, b):
        st["now"] = t
        st["guard"].tick(stepping=True)


@when(parsers.parse("the guard samples every second from {a:g} s to {b:g} s while stepping"))
def _w_span(st, a, b):
    """A tick every second."""
    t = a
    while t <= b + 1e-9:
        st["now"] = t
        st["guard"].tick(stepping=True)
        t += 1.0


@then(parsers.parse("the guard's verdict is a STOP by rule R{rule:d} marked temperature only"))
def _t_stop_temp(st, rule):
    """The STOP, flagged temperature only."""
    stop = st["guard"].stop
    assert stop is not None and stop.rule == rule and stop.temperature_only, stop


@then(parsers.parse("the guard's verdict is a STOP by rule R{rule:d}"))
def _t_stop(st, rule):
    """A STOP by `rule`."""
    assert st["guard"].stop is not None and st["guard"].stop.rule == rule, st["guard"].stop


@then('every sample line has source "control", no "avg_w", and not_available R1, R3 and R5')
def _t_lines(st):
    """The stream's sample lines."""
    lines = [json.loads(x) for x in st["stream"].read_text().splitlines()]
    samples = [x for x in lines if "alarm" not in x]
    assert samples
    for x in samples:
        assert x["source"] == "control" and "avg_w" not in x and x["not_available"] == ["R1", "R3", "R5"], x


@then(parsers.parse('the guard\'s summary line says "{a}" and "{b}"'))
def _t_summary(st, a, b):
    """The summary's words."""
    line = st["guard"].summary_lines()[0]
    assert a in line and b in line, line


@then(parsers.parse("the next STEP words are a STOP by rule {rule:d} with the temperature-only flag"))
def _t_words(st, rule):
    """The words' flags carry FLAG_TEMP_ONLY."""
    w = G.decode(st["guard"].take_words())
    assert w["action"] == G.STOP and w["rule"] == rule and w["flags"] & G.FLAG_TEMP_ONLY, w


# ---- arming and overrides ----------------------------------------------------------------------------------
@given(
    parsers.parse(
        'a card record with card_temp_control and gsp_resident_at_exit on for the PCI device "{pci}"'
    )
)
def _g_record(st, pci):
    """Both switches."""
    st["flags"], st["pci"] = {"card_temp_control": True, "gsp_resident_at_exit": True}, pci


@when("the guard is armed for it")
def _w_arm(st):
    """guard.arm with the project's data file."""
    st["armed"] = G.arm(st["flags"], st["pci"], DATA, say=st["log"].append)


@then("the guard watches it through the temperature control")
def _t_armed(st):
    """Armed, source "control"."""
    assert st["armed"] is not None and st["armed"][3] == "control", st["armed"]


@then("installing card_temp_control with gsp_resident_at_exit for PCI device 2c05 is accepted")
def _t_install_resident(st):
    """overrides.install accepts the pair (nothing of tinygrad is replaced for the control itself)."""
    nvdev = types.SimpleNamespace(NV_GSP=object, NV_FLCN=object, NV_FLCN_COT=object)
    ip = types.SimpleNamespace(NV_GSP=type("G", (), {}), NV_FLCN=object, NV_FLCN_COT=object, nv=None)
    names = O.install(
        {"card_temp_control": True, "gsp_resident_at_exit": True}, "2c05", ip=ip, nvdev=nvdev, files_ok=True
    )
    assert names == ["gsp_resident_at_exit", "card_temp_control"], names


@when("the overrides card_temp_control and guard_unwatched are installed together")
def _w_install_both(st):
    """Both switches."""
    try:
        O.install({"card_temp_control": True, "guard_unwatched": True}, "2c05", files_ok=True)
        st["error"] = None
    except O.OverrideError as e:
        st["error"] = e


@then(parsers.parse('the install refuses naming "{text}"'))
def _t_refused(st, text):
    """The refusal's message."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


@given("a kernel cache with a Blackwell card set up for the temperature control")
def _g_cache(st):
    """A record for a GB203 card (a synthetic uuid)."""
    st["cache"], st["uuid"] = st["tmp"] / "cache", "746710de2c05bbbb"
    K.update_card_record(st["cache"], st["uuid"], {"arch": "sm_120"})


@when("card_temp_control is turned on for that card")
def _w_turn_on(st):
    """--override card_temp_control=on."""
    M.set_overrides(st["cache"], st["uuid"], ["card_temp_control=on"], prefetch=lambda: None)


@then("the card's record says card_temp_control on")
def _t_record(st):
    """Recorded per card."""
    assert K.card_record(st["cache"], st["uuid"])["overrides"] == {"card_temp_control": True}
