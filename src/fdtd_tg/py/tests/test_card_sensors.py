"""Step definitions for features/card_sensors.feature (tinygpu_helper/sensors.py, its hooks in devices.py,
server.py and __main__.py). The reading's own scenarios use a fake open card whose iface.rm_control records
each control and answers the P-state one; the open and close scenarios run the helper's real TinyGpuDevice on
test_quiesce's stand-ins for tinygrad 0.14.0, with sensors.read_pstate replaced by a stand-in that records
when it was called in the fake card's ordered event list."""

import os
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import protocol as P
from tinygpu_helper import sensors as S
from tinygpu_helper import server as SV
from tinygpu_helper import trace as T

import test_quiesce as TQ

scenarios("features/card_sensors.feature")


class FakeOpenCard:
    """tinygrad's NVDevice as read_pstate uses it: iface.rm_control(obj, cmd, params) and a subdevice handle.
    The P-state control is answered with `answer` (copied into the caller's parameter block, as tinygrad
    copies the GSP's reply into a new block of the same type) or fails with `error`."""

    SUBDEVICE = 0xCAFE0002

    def __init__(self, answer=None, error=None):
        """Answers 0x20802068 with `answer` (an int) or raises RuntimeError(`error`)."""
        self.answer, self.error, self.sent = answer, error, []
        self.subdevice = self.SUBDEVICE
        self.iface = types.SimpleNamespace(rm_control=self._rm_control)

    def _rm_control(self, obj, cmd, params=None, **kwargs):
        """Records (obj, cmd, size of params), then answers or raises."""
        self.sent.append((obj, cmd, len(bytes(params)) if params is not None else 0))
        if self.error is not None:
            raise RuntimeError(self.error)
        reply = type(params).from_buffer_copy(bytes(params))
        reply.currPstate = self.answer
        return reply


@pytest.fixture
def st(tmp_path):
    """The scenario's state: test_quiesce's keys (the fake card's events, the log, what the open needs) and
    this feature's (the fake open card, readings)."""
    s = {
        "events": [],
        "log": [],
        "forgot": [],
        "tmp": tmp_path,
        "uuid": TQ.ADA_UUID,
        "attached": True,
        "boot_error": None,
        "during": None,
        "config_fails": False,
        "answer_id": None,
        "arch": "sm_89",
        "gone": False,
        "leaves_on_write": False,
        "leaves_on": None,
        "regs": {},
        "overrides": None,
        "command": 0x0406,
    }
    yield s
    T.stop()


def _logged(st, *texts):
    """Whether one log line contains every text."""
    return any(all(t in line for t in texts) for line in st["log"])


def _reads(st):
    """The indexes of the P-state readings in the fake card's event list."""
    return [i for i, e in enumerate(st["events"]) if e[0] == "pstate read"]


# ---- givens --------------------------------------------------------------------------------
@given(parsers.parse("a fake open card whose GSP answers the P-state control with {value}"))
def _g_answers(st, value):
    """A fake open card answering with `value` (hex)."""
    st["card"] = FakeOpenCard(answer=int(value, 16))


@given(parsers.parse('a fake open card whose GSP fails the P-state control with "{error}"'))
def _g_fails(st, error):
    """A fake open card whose P-state control raises `error`."""
    st["card"] = FakeOpenCard(error=error)


@given(
    parsers.re(
        r"a fake Ada card set up with (?P<which>card_sensors on|no overrides), whose GSP "
        r"(?:answers the P-state control with (?P<value>0x[0-9a-f]+)"
        r'|fails the P-state control with "(?P<error>[^"]+)")'
    )
)
def _g_setup(st, monkeypatch, which, value, error):
    """An AD106 card set up with card_sensors on or with nothing on; sensors.read_pstate replaced by a
    stand-in recording "pstate read" in the card's events and answering `value` or raising `error`."""
    st["overrides"] = {"card_sensors": True} if which == "card_sensors on" else None

    def fake_read(dev):
        """Records the reading among the card's events; answers or raises."""
        st["events"].append(("pstate read",))
        if error:
            raise RuntimeError(error)
        return S.pstate_name(int(value, 16))

    monkeypatch.setattr(S, "read_pstate", fake_read)


# ---- whens ---------------------------------------------------------------------------------
@when("its P-state is read")
def _w_read(st):
    """read_pstate on the fake card; keeps the answer or what it raised."""
    try:
        st["reading"] = S.read_pstate(st["card"])
    except Exception as e:  # noqa: BLE001 (the scenario looks at it)
        st["raised"] = e


@when("the card sensors take a snapshot at close")
def _w_snapshot(st):
    """A CardSensors snapshot at "close" on the fake card, logging into the state."""
    st["snapshot"] = S.CardSensors(st["card"], say=st["log"].append).snapshot("close")


@when("the helper opens it")
def _w_open(st, monkeypatch):
    """The helper's TinyGpuDevice built on the fake card (test_quiesce's stand-ins)."""
    TQ._make_pci(st)
    st["device"] = TQ._open_tinygpu(st, monkeypatch)
    st["identity_checked_at"] = len(st["events"])  # TinyGpuDevice's identity check is done by now


@when("the run ends with QUIT and the helper finishes serving")
def _w_quit(st):
    """A server that saw QUIT, then finish_serving, then tinygrad's unload at exit (recorded)."""
    server = types.SimpleNamespace(ended="quit")
    M.finish_serving(server, st["device"])
    st["events"].append(("gsp unload",))


@when(parsers.parse("serving ended with {ended}"))
def _w_ended(st, ended):
    """finish_serving after a server that ended with `ended`, on a device that records before_close()."""
    calls = []
    device = types.SimpleNamespace(before_close=lambda: calls.append(1))
    st["finished"] = M.finish_serving(types.SimpleNamespace(ended=ended), device)
    st["calls"] = calls


@when(parsers.parse("a server is sent {what}"))
def _w_server(st, what):
    """A real EngineServer over real pipes, sent QUIT, nothing (the request pipe closed at once), or a HELLO
    whose device's info() raises (a device error)."""

    class FailingDevice:
        """A device whose info() fails as a lost card would."""

        def info(self):
            """Raises like a card that has left the bus."""
            raise OSError("the card has left the bus")

    req_r, req_w = os.pipe()
    rep_r, rep_w = os.pipe()
    if what == "QUIT":
        P.write_request(req_w, P.QUIT, 0)
    elif what == "a HELLO its device fails":
        P.write_request(req_w, P.HELLO, 0)
    os.close(req_w)
    server = SV.EngineServer(FailingDevice())
    try:
        server.serve(req_r, rep_w)
    finally:
        for fd in (req_r, rep_r, rep_w):
            os.close(fd)
    st["server"] = server


# ---- thens ---------------------------------------------------------------------------------
@then(parsers.parse("the P-state value {value} is named {name}"))
def _t_name(value, name):
    """pstate_name's answer, None written as "none"."""
    assert (S.pstate_name(int(value, 16)) or "none") == name


@then(parsers.parse("the reading is {name}"))
def _t_reading(st, name):
    """read_pstate answered `name`."""
    assert st.get("raised") is None, st.get("raised")
    assert st["reading"] == name


@then(
    parsers.parse(
        "one control was sent: 0x20802068 on the card's subdevice with {size:d} bytes of parameters"
    )
)
def _t_sent(st, size):
    """Exactly one control: the P-state one, on the subdevice, with a parameter block of `size` bytes."""
    assert st["card"].sent == [(FakeOpenCard.SUBDEVICE, 0x20802068, size)]


@then(parsers.parse('the reading raises naming "{text}"'))
def _t_raises(st, text):
    """read_pstate raised RuntimeError naming `text`."""
    assert isinstance(st.get("raised"), RuntimeError), st.get("raised")
    assert text in str(st["raised"])


@then(parsers.parse('one log line says both "{a}" and "{b}"'))
def _t_log_two(st, a, b):
    """One log line with both texts."""
    assert _logged(st, a, b), st["log"]


@then(parsers.parse('the log says "{text}"'))
def _t_log(st, text):
    """One log line with `text`."""
    assert _logged(st, text), st["log"]


@then("the snapshot is an error, not a P-state")
def _t_snapshot_error(st):
    """The snapshot kept the error and no P-state."""
    assert "error" in st["snapshot"] and "pstate" not in st["snapshot"]


@then("the P-state was read after tinygrad's early init and the identity check")
def _t_after_open(st):
    """One reading so far, after tinygrad's early init (the boot) and inside the open, which checks the
    card's identity before it reads (devices.TinyGpuDevice)."""
    reads = _reads(st)
    early = [i for i, e in enumerate(st["events"]) if e[0] == "tinygrad early init"]
    assert len(reads) == 1 and early and early[0] < reads[0] < st["identity_checked_at"], st["events"]


@then("the P-state was read twice, both before tinygrad's unload")
def _t_twice(st):
    """Two readings, both before the unload event."""
    reads = _reads(st)
    unload = [i for i, e in enumerate(st["events"]) if e[0] == "gsp unload"]
    assert len(reads) == 2 and unload and reads[-1] < unload[0], st["events"]


@then("the P-state was never read")
def _t_never(st):
    """No reading at all."""
    assert _reads(st) == [], st["events"]


@then(parsers.parse('the open succeeded and the log says "{text}"'))
def _t_open_ok(st, text):
    """The open returned a device and logged `text`."""
    assert st.get("device") is not None
    assert _logged(st, text), st["log"]


@then(parsers.parse("the close reading was {taken}"))
def _t_taken(st, taken):
    """finish_serving called before_close() once ("taken") or not at all ("not taken")."""
    want = taken == "taken"
    assert st["finished"] is want and len(st["calls"]) == (1 if want else 0)


@then(parsers.parse("the server says serving ended with {ended}"))
def _t_server_ended(st, ended):
    """EngineServer.ended."""
    assert st["server"].ended == ended
