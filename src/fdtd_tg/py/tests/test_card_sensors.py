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
from tinygpu_helper import devices as D
from tinygpu_helper import guard as G
from tinygpu_helper import power_page as PP
from tinygpu_helper import protocol as P
from tinygpu_helper import sensors as S
from tinygpu_helper import server as SV
from tinygpu_helper import thermal as TH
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


@when(parsers.re(r"the run ends with (?P<how>QUIT|end of file) and the helper finishes serving"))
def _w_quit(st, how):
    """A server that saw QUIT (or end of file: emfdtd gone), then finish_serving, then tinygrad's unload at
    exit (recorded)."""
    server = types.SimpleNamespace(ended="quit" if how == "QUIT" else "eof")
    M.finish_serving(server, st["device"])
    st["events"].append(("gsp unload",))


@when(parsers.parse("serving ended with {ended}"))
def _w_ended(st, ended):
    """finish_serving after a server that ended with `ended`, on a device that records before_close()."""
    calls = []
    device = types.SimpleNamespace(before_close=lambda ended: calls.append(ended))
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


@then(parsers.parse("the device was told of the close: {taken}"))
def _t_taken(st, taken):
    """finish_serving called before_close() once ("taken") or not at all ("not taken")."""
    want = taken == "taken"
    assert st["finished"] is want and len(st["calls"]) == (1 if want else 0)
    assert all(c in ("quit", "eof") for c in st["calls"]), st["calls"]  # told how serving ended


@then(parsers.parse("the server says serving ended with {ended}"))
def _t_server_ended(st, ended):
    """EngineServer.ended."""
    assert st["server"].ended == ended


@then("the P-state was read once, at the open")
def _t_once(st):
    """One reading, before the identity check finished (inside the open)."""
    reads = _reads(st)
    assert len(reads) == 1 and reads[0] < st["identity_checked_at"], st["events"]


class FakePowerPage:
    """Stands for power_page.PowerPage in the device scenarios: records start, poll, summary and stop (with
    its arguments) in the fake card's ordered events; `fail` makes start() raise."""

    fail = None
    events = None

    created = None  # the keyword arguments of the last page built (a scenario reads `resident` and `send`)

    def __init__(self, dev, say=None, keep=None, resident=False, send=None, control_timeout_s=None):
        """Remembers the log and how the page was asked for."""
        self.say = say
        FakePowerPage.created = {"resident": resident, "send": send, "control_timeout_s": control_timeout_s}

    def start(self):
        """Recorded; raises when told to."""
        self.events.append(("page start",))
        if self.fail:
            raise RuntimeError(self.fail)

    def poll(self, log_every=60.0):
        """Recorded."""
        self.events.append(("page poll",))
        return {}

    def summary(self):
        """Recorded; a fixed line."""
        self.events.append(("page summary",))
        return "peak 1.0 W average power"

    def stop(self, order="poll-first", settle=None, confirm=True):
        """Recorded with how it was asked."""
        self.events.append(("page stop", order, confirm))
        return True

    def abandon_failed_start(self, error=None):
        """Recorded; the line power_page's gives the open's refusal (its words, shortened)."""
        self.events.append(("page abandon",))
        return "the open fails (stand-in)"


@then(parsers.parse('the helper logged "{text}"'))
def _t_logged_line(st, text):
    """A log line, exactly."""
    assert text in st["log"], st["log"]


@then("INIT is refused with the guard status and rule 4 after the guard waited for readings")
def _t_init_refused(st, monkeypatch):
    """A real EngineServer on the opened device answers INIT with GUARD (R4): the page never started, so no
    reading comes; the guard's waits move the scenario's clock instead of sleeping."""
    monkeypatch.setattr(D.time, "sleep", lambda s: st["now"].__setitem__(0, st["now"][0] + s))
    status, parts = SV.EngineServer(st["device"]).handle(P.INIT, b"")
    assert status == P.GUARD and G.decode(parts[0])["rule"] == 4, (status, parts)


@given("the real card guard arms the open")
def _g_real_arm(st):
    """test_quiesce's opener uses the real guard.arm (no unwatched stand-in)."""
    st["real_arm"] = True


@when("the helper tries to open it")
def _w_try_open(st, monkeypatch):
    """The helper's TinyGpuDevice on the fake card; keeps what it raised."""
    TQ._make_pci(st)
    try:
        st["device"] = TQ._open_tinygpu(st, monkeypatch)
        st["raised"] = None
    except Exception as e:  # noqa: BLE001 (the scenario looks at it)
        st["raised"] = e


@then("the open was refused by the card guard (R4) before the card was opened")
def _t_refused_before_boot(st):
    """guard.GuardRefusal by R4, and no event of tinygrad's open on the fake card."""
    assert isinstance(st["raised"], G.GuardRefusal) and st["raised"].alarm.rule == 4, st["raised"]
    assert not [e for e in st["events"] if e[0] in ("tinygrad early init", "falcon reset", "fsp boot")], st[
        "events"
    ]


@given("a fake Blackwell card set up with card_temp_control on")
def _g_temp_control(st, monkeypatch):
    """A GB203 card whose record turns the temperature control on (nothing of tinygrad is replaced for it)."""
    st["uuid"] = TQ.BLACKWELL_UUID
    st["overrides"] = {"card_temp_control": True}
    monkeypatch.setattr(D.O, "install", lambda flags, device, say=None: ["card_temp_control"])


@then("its card guard reads the temperature control, temperature only")
def _t_temp_source(st):
    """The guard's source is the temperature control's, and the guard judges temperature only."""
    guard = st["device"].guard
    assert isinstance(guard.source, TH.TempControlSource) and guard.temp_only, guard


@given(
    parsers.re(
        r"a fake Ada card set up with card_power_page on, whose page "
        r'(?:starts|fails to start with "(?P<error>[^"]+)")$'
    )
)
def _g_power(st, monkeypatch, error):
    """An AD106 card set up with card_power_page on; power_page.PowerPage replaced by FakePowerPage, the
    device's clock by one the scenario moves, and overrides.install by one that only names the switch."""
    st["overrides"] = {"card_power_page": True}
    FakePowerPage.fail, FakePowerPage.events = error, st["events"]
    FakePowerPage.created = None  # no earlier scenario's page is read as this one's
    monkeypatch.setattr(PP, "PowerPage", FakePowerPage)
    st["now"] = [100.0]
    monkeypatch.setattr(D.time, "monotonic", lambda: st["now"][0])
    # the switch's close step (bus master off after the unload) is boot_overrides.feature's; here install()
    # only reports the switch as on, so the stand-in tinygrad needs no ip module
    monkeypatch.setattr(D.O, "install", lambda flags, device, say=None: ["card_power_page"])


@given(
    parsers.re(
        r"a fake card whose install applies card_power_page, gsp_resident_at_exit and "
        r'bus_master_off_at_exit, whose page (?:starts|fails to start with "(?P<error>[^"]+)")$'
    )
)
def _g_power_resident(st, monkeypatch, error):
    """The fake card of _g_power with an install that names the three switches (the page on a resident
    GSP)."""
    _g_power(st, monkeypatch, error)
    applied = ["gsp_resident_at_exit", "bus_master_off_at_exit", "card_power_page"]
    monkeypatch.setattr(D.O, "install", lambda flags, device, say=None: list(applied))


@then("the page was built for a resident GSP, with the GSP's status path to send its stop controls")
def _t_page_resident(st):
    """PowerPage got resident=True, a send (thermal.tinygpu_send's closure: a callable) and the card guard
    data's page_control_timeout_s."""
    assert FakePowerPage.created["resident"] is True
    assert callable(FakePowerPage.created["send"])
    want = G.rules(G.load_data(TQ.GUARD_DATA))["page_control_timeout_s"]
    assert FakePowerPage.created["control_timeout_s"] == want, FakePowerPage.created


@then("the page was built without a resident GSP and without the GSP's status path")
def _t_page_not_resident(st):
    """An Ada card's page: resident False, no send (its stop goes through tinygrad's rm_control as before)."""
    assert FakePowerPage.created == {"resident": False, "send": None, "control_timeout_s": None}


@when("the server answers 4 requests 0, 0.5, 1 and 6 seconds after the open")
def _w_requests(st):
    """poll_sensors after each request, as EngineServer.handle calls it: the card guard samples the page once
    a second (data/card_guard.json, sample_period_s), so the request 0.5 s after the first takes no sample."""
    for dt in (0.0, 0.5, 0.5, 5.0):
        st["now"][0] += dt
        st["device"].poll_sensors()


def _kinds(st, kind):
    """The indexes of events of `kind`."""
    return [i for i, e in enumerate(st["events"]) if e[0] == kind]


@then("the page was started after tinygrad's early init and the identity check")
def _t_page_started(st):
    """One start, inside the open, after the boot."""
    starts = _kinds(st, "page start")
    early = _kinds(st, "tinygrad early init")
    assert len(starts) == 1 and early and early[0] < starts[0] < st["identity_checked_at"], st["events"]


@then(parsers.parse("the page was sampled {n:d} times"))
def _t_sampled(st, n):
    """`n` polls so far."""
    assert len(_kinds(st, "page poll")) == n, st["events"]


@then(
    "the page was sampled, summed up, then stopped with the wait that confirms it, before tinygrad's unload"
)
def _t_quit_order(st):
    """The last events: a poll, the summary, the stop (normal order, confirmed), then the unload."""
    tail = [e for e in st["events"] if e[0] in ("page poll", "page summary", "page stop", "gsp unload")][-4:]
    assert tail == [("page poll",), ("page summary",), ("page stop", "poll-first", True), ("gsp unload",)]
    assert _logged(st, "card sensors over the run: peak 1.0 W average power"), st["log"]


@then("the page was stopped without the confirming wait and not summed up")
def _t_eof_stop(st):
    """One stop with confirm False; no summary."""
    assert [e for e in st["events"] if e[0] == "page stop"] == [("page stop", "poll-first", False)]
    assert not _kinds(st, "page summary"), st["events"]


@then("the failed page was stopped, and requests do not sample it")
def _t_failed_page(st):
    """The failed start was undone with a stop; the device keeps no page."""
    assert _kinds(st, "page stop") and st["device"].power is None
    st["device"].poll_sensors()
    assert not _kinds(st, "page poll"), st["events"]


@when("a server whose device's sensor sample raises is sent HELLO, then QUIT")
def _w_poll_raises(st, capfd):
    """A real EngineServer over real pipes; the device's info() works and poll_sensors() raises."""

    class Device:
        """A device whose sample fails."""

        def info(self):
            """A minimal HELLO."""
            return {"backend": "test"}

        def poll_sensors(self, stepping=False):
            """Fails as a broken page read would."""
            raise ValueError("page gone")

    req_r, req_w = os.pipe()
    rep_r, rep_w = os.pipe()
    P.write_request(req_w, P.HELLO, 0)
    P.write_request(req_w, P.QUIT, 0)
    os.close(req_w)
    server = SV.EngineServer(Device())
    try:
        server.serve(req_r, rep_w)
        st["hello_status"] = P.read_frame(rep_r)[0]
    finally:
        for fd in (req_r, rep_r, rep_w):
            os.close(fd)
    st["server"] = server
    st["stderr"] = capfd.readouterr().err


@then(parsers.parse('HELLO was answered OK, serving ended with quit, and stderr says "{text}"'))
def _t_poll_raises(st, text):
    """The reply went out OK and the run ended normally."""
    assert st["hello_status"] == P.OK and st["server"].ended == "quit"
    assert text in st["stderr"], st["stderr"]


@when("the helper finishes serving after QUIT on a device whose close steps raise")
def _w_close_raises(st, capfd):
    """finish_serving on a device whose before_close() raises."""

    def boom(ended):
        """Fails as a broken stop would."""
        raise RuntimeError("stop failed")

    st["finished"] = M.finish_serving(
        types.SimpleNamespace(ended="quit"), types.SimpleNamespace(before_close=boom)
    )
    st["stderr"] = capfd.readouterr().err


@then(parsers.parse('finishing returned normally and stderr says "{text}"'))
def _t_close_raises(st, text):
    """True returned, the failure said."""
    assert st["finished"] is True and text in st["stderr"], st["stderr"]


@given("a fake Ada card set up with card_sensors and card_power_page on")
def _g_both(st, monkeypatch):
    """Both switches on: read_pstate answers P0 (recorded), PowerPage is FakePowerPage, install only names
    the two switches."""
    st["overrides"] = {"card_sensors": True, "card_power_page": True}

    def fake_read(dev):
        """Records the reading; P0."""
        st["events"].append(("pstate read",))
        return "P0"

    monkeypatch.setattr(S, "read_pstate", fake_read)
    FakePowerPage.fail, FakePowerPage.events = None, st["events"]
    monkeypatch.setattr(PP, "PowerPage", FakePowerPage)
    monkeypatch.setattr(D.O, "install", lambda flags, device, say=None: ["card_sensors", "card_power_page"])


@then(parsers.parse('its sensor lines are "{line}" and the card guard\'s line'))
def _t_lines_guard(st, line):
    """sensor_lines() is that line, then the card guard's (guard.py: watched, its limits, no alarm)."""
    lines = st["device"].sensor_lines()
    assert len(lines) == 2 and lines[0] == line and lines[1].startswith("card guard: watched"), lines


@then(parsers.parse('its sensor lines are "{line}"'))
def _t_lines(st, line):
    """sensor_lines() is that one line."""
    assert st["device"].sensor_lines() == [line]


@then("its only sensor line says the card guard is off (guard_unwatched)")
def _t_only_unwatched(st):
    """No card sensor line; the record (guard_unwatched in test_quiesce's opener) is said."""
    assert st["device"].sensor_lines() == [G.UNWATCHED_LINE], st["device"].sensor_lines()


@then("it has no sensor lines")
def _t_no_lines(st):
    """sensor_lines() is empty."""
    assert st["device"].sensor_lines() == []


@when(parsers.re(r'a server whose device\'s sensor lines (?P<behave>are "[^"]*"|raise) is sent SENSORS'))
def _w_sensors_request(st, behave):
    """A real EngineServer over real pipes, sent SENSORS then QUIT; the device's sensor_lines() returns the
    quoted line or raises."""

    class Device:
        """A device with sensor lines, or one whose lines fail."""

        def sensor_lines(self):
            """The quoted line, or an error."""
            if behave == "raise":
                raise OSError("page gone")
            return [behave.split('"')[1]]

        def poll_sensors(self, stepping=False):
            """Nothing."""

    req_r, req_w = os.pipe()
    rep_r, rep_w = os.pipe()
    P.write_request(req_w, P.SENSORS, 0)
    P.write_request(req_w, P.QUIT, 0)
    os.close(req_w)
    server = SV.EngineServer(Device())
    try:
        server.serve(req_r, rep_w)
        st["reply"] = P.read_frame(rep_r)
    finally:
        for fd in (req_r, rep_r, rep_w):
            os.close(fd)


@then(parsers.parse("the SENSORS reply is OK with lines {lines}"))
def _t_sensors_reply(st, lines):
    """Status OK, payload JSON {lines: ...} equal to `lines`."""
    import json

    status, payload = st["reply"]
    assert status == P.OK and json.loads(payload.decode())["lines"] == json.loads(lines)


@given("a fake Blackwell card set up with card_temp_control and card_sensors on")
def _g_temp_and_sensors(st, monkeypatch):
    """A GB203 card with the temperature control and the P-state readings on; the P-state read is recorded in
    the card's events (nothing of tinygrad is replaced for either switch)."""
    st["uuid"] = TQ.BLACKWELL_UUID
    st["overrides"] = {"card_temp_control": True, "card_sensors": True}
    monkeypatch.setattr(D.O, "install", lambda flags, device, say=None: ["card_sensors", "card_temp_control"])

    def fake_read(dev):
        """Records the reading; answers P0."""
        st["events"].append(("pstate read",))
        return "P0"

    monkeypatch.setattr(S, "read_pstate", fake_read)


@when("its temperature control has a late reply waiting")
def _w_late_waiting(st):
    """A control timed out earlier (its late reply may come); the drain's wait is recorded in the events."""
    control = st["device"].guard.source.control
    control.late = True
    control.wait = lambda timeout_ms: st["events"].append(("late reply drained",))


@then("the late reply was drained before the close's P-state reading")
def _t_drained_first(st):
    """The drain comes before the last P-state reading (the close's)."""
    ev = [e[0] for e in st["events"]]
    assert "late reply drained" in ev, ev
    last_read = len(ev) - 1 - ev[::-1].index("pstate read")
    assert ev.index("late reply drained") < last_read, ev


@then(parsers.parse('the open failed naming "{first}" and "{second}"'))
def _t_open_failed(st, first, second):
    """The open raised RuntimeError with both texts (the helper then refuses HELLO with it: a failed open)."""
    e = st["raised"]
    assert isinstance(e, RuntimeError) and first in str(e) and second in str(e), e


@then("the failed page was abandoned, not stopped")
def _t_abandoned(st):
    """abandon_failed_start ran once and stop() never did."""
    assert _kinds(st, "page abandon") and not _kinds(st, "page stop"), st["events"]
