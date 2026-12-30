"""Step definitions for features/card_temp_control.feature (tinygpu_helper/thermal.py and the card guard's
temperature-only mode). A fake GSP stands at tinygrad's queue level (iface.root, subdevice,
dev_impl.gsp.cmd_q.send_rpc and stat_q.wait_resp), so the request's bytes, the RPC header the helper builds
and the status word it reads back are all checked; it answers as the scenario says. No card is opened."""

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

scenarios("features/card_temp_control.feature")

DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"
ROOT, SUBDEVICE = 0xC1D00001, 0xCAFE0002  # synthetic handles


def reply(status=0, successful=3, results=(0, 0, 0), available=1, target=1, value=47, cmd=0):
    """A GSP_RM_CONTROL reply: the 24-byte control header (the control at offset 8, the status at offset 12)
    and the 1432-byte params as the firmware fills them for the three instructions. `cmd` 0: the fake GSP puts
    in the control that was asked (FakeGsp._wait)."""
    params = bytearray(TH.build_request())
    struct.pack_into("<I", params, 16, successful)
    for i, result in enumerate(results):
        struct.pack_into("<II", params, 24 + 44 * i, result, 1)
    struct.pack_into("<I", params, 24 + 12, available)
    struct.pack_into("<II", params, 24 + 44 + 12, 0, target)
    struct.pack_into("<Ii", params, 24 + 88 + 12, 0, value)
    head = struct.pack("<IIIIII", ROOT, SUBDEVICE, cmd, status, len(params), 0)
    return head + bytes(params)


class FakeGsp:
    """tinygrad's GSP queues as thermal.tinygpu_send uses them: send_rpc records (function, control header,
    params) and wait_resp answers through `answer(cmd)`, which returns reply bytes or raises."""

    def __init__(self, answer):
        """`answer(cmd)` gives the reply for control `cmd` (or raises as tinygrad would)."""
        self.answer, self.sent, self.waits = answer, [], []
        self.cmd_q = types.SimpleNamespace(send_rpc=self._send)
        self.stat_q = types.SimpleNamespace(wait_resp=self._wait)

    def _send(self, func, msg):
        """Records the RPC."""
        hclient, hobject, cmd, status, size, flags = struct.unpack_from("<IIIIII", msg, 0)
        self.sent.append({"func": func, "client": hclient, "object": hobject, "cmd": cmd, "size": size})
        self.last_cmd = cmd

    def _wait(self, func, timeout=10000):
        """The answer to the last RPC, naming the control that was asked unless the answer names another;
        records the wait asked for (ms)."""
        self.waits.append((func, timeout))
        res = bytearray(self.answer(self.last_cmd))
        if struct.unpack_from("<I", res, 8)[0] == 0:
            struct.pack_into("<I", res, 8, self.last_cmd)
        return bytes(res)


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
    return {"log": [], "tmp": tmp_path, "now": 0.0, "stream": tmp_path / "card_sensors.jsonl"}


def _control(st, answer):
    """A ThermalControl on a fake GSP answering with `answer`."""
    st["gsp"] = FakeGsp(answer)
    r = G.rules(G.load_data(DATA))
    st["control"] = TH.ThermalControl(
        fake_dev(st["gsp"]),
        timeout_s=r["temp_control_timeout_s"],
        say=st["log"].append,
        drain_s=r["temp_control_drain_s"],
    )
    st["source"] = TH.TempControlSource(st["control"])


# ---- the request -------------------------------------------------------------------------------------------
@when("the temperature request is built")
def _w_build(st):
    """The 1432-byte parameter block."""
    st["request"] = TH.build_request()


@then(
    "it is 1432 bytes with version 1, revision 0, instruction size 44, flags IGNORE_FAIL and 3 instructions"
)
def _t_header(st):
    """The six header words."""
    req = st["request"]
    assert len(req) == 1432
    assert struct.unpack_from("<IIIIII", req, 0) == (1, 0, 44, 1, 0, 3)


@then(
    "its instructions are 0x500, then 0x520 for sensor 0, then 0x1500 for sensor 0, and every other byte is 0"
)
def _t_instructions(st):
    """Opcodes at offset 8 of each 44-byte instruction, sensor 0 in the operands, zeros elsewhere."""
    req = bytearray(st["request"])
    assert [struct.unpack_from("<I", req, 24 + 44 * i + 8)[0] for i in range(3)] == [0x500, 0x520, 0x1500]
    for i in range(3):
        struct.pack_into("<I", req, 24 + 44 * i + 8, 0)
    struct.pack_into("<IIIIII", req, 0, 0, 0, 0, 0, 0, 0)
    assert not any(req)  # the sensor indices are 0, so nothing else is set


# ---- fake GSPs ---------------------------------------------------------------------------------------------
@given(parsers.parse("a fake GSP that answers the temperature control with {d:d} degC"))
def _g_answers(st, d):
    """Status 0, every instruction done, sensor 0 the GPU at `d`."""
    _control(st, lambda cmd: reply(value=d))


@given(
    parsers.parse(
        "a fake GSP that refuses 0x20808513 with RPC result {r:d} and answers 0x20800513 with {d:d} degC"
    )
)
def _g_fallback(st, r, d):
    """The physical control refused by the RPC; the plain one answers."""

    def answer(cmd):
        """Refuses the physical control."""
        if cmd == TH.CMD_PHYSICAL:
            raise rpc_failed(r)
        return reply(value=d)

    _control(st, answer)


@given(parsers.parse("a fake GSP that refuses every temperature control with RPC result {r:d}"))
def _g_refuses(st, r):
    """Both controls refused by the RPC."""

    def answer(cmd):
        """Refuses."""
        raise rpc_failed(r)

    _control(st, answer)


@given(parsers.parse("a fake GSP whose temperature reply has status word {s:d} at offset 12"))
def _g_status(st, s):
    """RPC success, the control's own status set."""
    _control(st, lambda cmd: reply(status=s))


@given("a fake GSP whose sensor 0 targets the memory")
def _g_memory(st):
    """Sensor 0's target is TARGET_MEMORY (2)."""
    _control(st, lambda cmd: reply(target=2))


@given(parsers.parse("a fake GSP whose sensor reading instruction fails with {r:d}"))
def _g_instruction(st, r):
    """The third instruction executed with result `r`; two succeeded."""
    _control(st, lambda cmd: reply(successful=2, results=(0, 0, r)))


@given("a fake GSP that never answers the temperature control")
def _g_never(st):
    """tinygrad's timeout (ip.py wait_resp)."""

    def answer(cmd):
        """Times out."""
        raise RuntimeError("Timeout waiting for RPC response for command 76")

    _control(st, answer)


@when(parsers.parse("the temperature is read {n:d} times"))
def _w_read_n(st, n):
    """`n` reads of the source."""
    st["samples"] = [st["source"].read() for _ in range(n)]


@when("the temperature is read twice")
def _w_read_twice(st):
    """Two reads."""
    _w_read_n(st, 2)


@then(parsers.parse("both samples read {d:g} degC with a fresh timestamp each time"))
def _t_both(st, d):
    """Two readings of `d`, their temperature timestamps moving."""
    (r1, s1), (r2, s2) = st["samples"]
    assert r1 == {"temperature_c": d} and r2 == {"temperature_c": d}
    assert s1["temperature_gpu"] != s2["temperature_gpu"] and s1["temperature_gpu"]


@then(
    "every control sent was 0x20808513 on the subdevice, waiting at most the data file's "
    "temp_control_timeout_s"
)
def _t_sent(st):
    """GSP_RM_CONTROL (76), the iface's root client, the subdevice, 1432 bytes, the bounded wait."""
    timeout = G.rules(G.load_data(DATA))["temp_control_timeout_s"]
    for s in st["gsp"].sent:
        assert s == {"func": 76, "client": ROOT, "object": SUBDEVICE, "cmd": TH.CMD_PHYSICAL, "size": 1432}
    assert st["gsp"].waits and all(w == (76, int(timeout * 1000)) for w in st["gsp"].waits)


@then(parsers.parse("the controls sent were {cmds}"))
def _t_cmds(st, cmds):
    """The controls in order."""
    assert [hex(s["cmd"]) for s in st["gsp"].sent] == [c.strip() for c in cmds.split(",")]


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


@given(parsers.parse("a fake GSP whose temperature reply names control {cmd}"))
def _g_other_cmd(st, cmd):
    """RPC success, but the reply is another control's (a late answer to something else)."""
    _control(st, lambda c: reply(cmd=int(cmd, 16)))


@given("a fake GSP that never answers the temperature control in time, then sends its late reply")
def _g_late(st):
    """The first wait times out; the late reply is there at the next wait (the drain)."""
    calls = []

    def answer(cmd):
        """Times out once, then answers."""
        calls.append(cmd)
        if len(calls) == 1:
            raise RuntimeError("Timeout waiting for RPC response for command 76")
        return reply(value=47)

    _control(st, answer)


@then("the late reply was drained once, waiting at most the data file's temp_control_drain_s")
def _t_drained(st):
    """Two waits in all: the control's bounded one, then one drain bounded by temp_control_drain_s; one RPC
    sent."""
    r = G.rules(G.load_data(DATA))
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
def _temp_guard(st, answers):
    """A guard on the temperature control of a fake GSP that answers each read from `answers` (a value, or
    None: refused, which turns the path off)."""
    queue = list(answers)

    def answer(cmd):
        """The next answer; past the end, the last again."""
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        if value is None:
            raise rpc_failed(86)
        return reply(value=value)

    _control(st, answer)
    st["guard"] = G.Guard(
        st["source"],
        G.load_data(DATA),
        st["card"],
        stream=st["stream"],
        say=st["log"].append,
        clock=lambda: st["now"],
        sleep=lambda s: None,
    )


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
