"""Step definitions for features/card_guard.feature (tinygpu_helper/guard.py, the card guard). The detector is
driven by a fake sensor source (a reading dict and the firmware's per-section timestamps, as power_page.sample
and PowerPage.stamps give them) and a fake clock; the protocol scenarios run the real helper on the reference
device with its fake sensor hook (EMFDTD_TINYGPU_TEST_SENSORS, accepted only with EMFDTD_TINYGPU_TESTING=1).
No card is opened."""

import json
import pathlib
import struct

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import devices as D
from tinygpu_helper import guard as G
from tinygpu_helper import overrides as O
from tinygpu_helper import protocol as P
from tinygpu_helper import server as SV
from tinygpu_helper import trace as T

import support

scenarios("features/card_guard.feature")

DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"
SECTION_OF = {  # reading key -> the page section whose timestamp moves when the firmware writes it
    "power_w": "avg_power",
    "inst_power_w": "inst_power",
    "temperature_c": "temperature_gpu",
    "pstate": "pstate",
    "clocks_cut": "clk_throttle",
    "power_limit_w": "power_limit",
}


class FakeSource:
    """The card's page as the guard reads it: read() -> (reading, stamps). Each write() moves the timestamp of
    every section present in the reading (the firmware refreshes them all at each poll); `live` makes every
    read() a write too, and `frozen_keys` keeps those sections' timestamps still (a firmware that stopped
    writing them)."""

    def __init__(self):
        """A page that reads 100 W, 50 degC and P0 with no clocks cut and no limit, written once."""
        self.reading = {"power_w": 100.0, "temperature_c": 50.0, "pstate": "P0", "clocks_cut": []}
        self.stamps, self.counter = {}, 1000
        self.live, self.frozen_keys = True, set()
        self.write()

    def write(self):
        """Moves the timestamps of the sections present (not of the frozen ones)."""
        self.counter += 1
        for key, section in SECTION_OF.items():
            if key in self.reading and key not in self.frozen_keys:
                self.stamps[section] = self.counter

    def read(self):
        """(a copy of the reading, a copy of the stamps), after a write when live."""
        if self.live:
            self.write()
        return dict(self.reading), dict(self.stamps)


@pytest.fixture
def st(tmp_path):
    """The scenario's state: the fake clock, the source, the log, the files."""
    s = {"now": 0.0, "log": [], "tmp": tmp_path, "stream": tmp_path / "card_sensors.jsonl", "client": None}
    yield s
    if s["client"] is not None:
        s["client"].close()
    T.stop()


def _guard(st, card="10de:2c05", stream=None):
    """A guard on the state's fake source and clock, with the project's data file."""
    st.setdefault("source", FakeSource())
    data = G.load_data(DATA)
    st["guard"] = G.Guard(
        st["source"],
        data,
        card,
        stream=stream if stream is not None else st["stream"],
        say=lambda text: st.get("say", st["log"].append)(text),
        clock=lambda: st["now"],
        sleep=lambda s: st.__setitem__("now", st["now"] + s),
    )
    return st["guard"]


def _tick(st, at, stepping=True):
    """The guard ticked at `at` seconds."""
    st["now"] = float(at)
    st["guard"].tick(stepping=stepping)


def _lines(path):
    """The JSON lines of a stream file."""
    return [json.loads(x) for x in pathlib.Path(path).read_text().splitlines() if x.strip()]


def _samples(st):
    """The stream's sample lines (not its alarm lines)."""
    return [x for x in _lines(st["stream"]) if "alarm" not in x]


# ---- givens ---- -------------------------------------------------------------------------------------------


@given(parsers.parse('a guard for the card "{card}" writing its stream to a file'))
def _g_guard(st, card):
    """A guard with its stream in the scenario's folder."""
    _guard(st, card)


@given(parsers.parse('a guard for the card "{card}" writing its stream to that file'))
def _g_guard_that(st, card):
    """A guard whose stream is the file a step before made."""
    _guard(st, card)


@given(parsers.parse('a guard for the card "{card}" writing its stream into a folder that does not exist'))
def _g_guard_nowhere(st, card):
    """A guard whose stream cannot be opened."""
    st["stream"] = st["tmp"] / "missing" / "card_sensors.jsonl"
    _guard(st, card, stream=st["stream"])


@given(parsers.parse("a stream file that already holds {n:d} lines"))
def _g_old_stream(st, n):
    """A stream left by the first part of a run."""
    st["stream"].write_text("".join(json.dumps({"t_s": i}) + "\n" for i in range(n)))


@given("the trace is on")
def _g_trace(st):
    """The synced trace, into the scenario's folder."""
    st["trace"] = st["tmp"] / "trace.jsonl"
    T.start(environ={T.ENV: str(st["trace"])}, sync=lambda fd: None, at_exit=False)


@given(
    parsers.parse(
        "the page reads average {avg:g} W, instant {inst:g} W, {degc:g} degC, P-state {ps}, limit {lim:g} W "
        "and "
        'clocks cut "{cut}"'
    )
)
def _g_full(st, avg, inst, degc, ps, lim, cut):
    """Every section written."""
    st.setdefault("source", FakeSource()).reading = {
        "power_w": avg,
        "inst_power_w": inst,
        "temperature_c": degc,
        "pstate": ps,
        "power_limit_w": lim,
        "clocks_cut": [cut],
    }
    st["source"].write()


@given(parsers.parse("the page reads average {avg:g} W with no temperature and no P-state"))
def _g_partial(st, avg):
    """Only the average power written."""
    st.setdefault("source", FakeSource()).reading = {"power_w": avg}
    st["source"].write()


@given(parsers.parse("the page reads average {avg:g} W and {degc:g} degC with no limit"))
def _g_plain(st, avg, degc):
    """Power and temperature, no limit field."""
    st.setdefault("source", FakeSource()).reading = {"power_w": avg, "temperature_c": degc, "clocks_cut": []}
    st["source"].write()


@given(parsers.parse("the page's power limit is {lim:g} W"))
def _g_limit(st, lim):
    """The page's live limit."""
    st["source"].reading["power_limit_w"] = lim
    st["source"].write()


@given(parsers.parse("the page reads {w:g} W once and the firmware writes nothing new after it"))
def _g_once(st, w):
    """One reading, then a still page."""
    st["source"].reading["power_w"] = w
    st["source"].write()
    st["source"].live = False


@given(parsers.parse("the page reads {w:g} W at {at:g} s"))
def _g_reads_at(st, w, at):
    """A new power reading, sampled at `at`."""
    st["source"].reading["power_w"] = w
    st["source"].write()
    _tick(st, at)


# ---- whens ---- --------------------------------------------------------------------------------------------


@when(parsers.parse("the guard samples at {at:g} s while stepping"))
def _w_sample(st, at):
    """One tick while the solver steps."""
    _tick(st, at)


@when(parsers.parse("the guard samples at {a:g}, {b:g} and {c:g} s while {mode}"))
def _w_three(st, a, b, c, mode):
    """Three ticks."""
    for at in (a, b, c):
        _tick(st, at, stepping=mode == "stepping")


@when(parsers.parse("the guard is ticked at {times} s while stepping"))
def _w_ticks(st, times):
    """Ticks at each listed time ("1.0, 1.2 and 2.0")."""
    for at in times.replace(" and ", ", ").split(", "):
        _tick(st, float(at))


@when(parsers.parse("the page reads {a:g} W at {ta:g} s and {b:g} W at {tb:g} s"))
def _w_two(st, a, ta, b, tb):
    """Two power readings."""
    for w, at in ((a, ta), (b, tb)):
        st["source"].reading["power_w"] = w
        st["source"].write()
        _tick(st, at)


@when(parsers.parse("the page reads {w:g} W at {at:g} s"))
def _w_reads_at(st, w, at):
    """One power reading."""
    _g_reads_at(st, w, at)


@when(parsers.parse("the page reads {w:g} W at {at:g} s while stepping"))
def _w_reads_at_stepping(st, w, at):
    """One power reading while stepping."""
    _g_reads_at(st, w, at)


@when(parsers.parse("the page reads {d:g} degC at {at:g} s"))
def _w_degc(st, d, at):
    """One temperature reading."""
    st["source"].reading["temperature_c"] = d
    st["source"].write()
    _tick(st, at)


def _cut_names(cut):
    """The clock-cut list a step names ("none": no reason)."""
    return [] if cut == "none" else [cut]


@when(parsers.parse('the page reads clocks cut "{cut}" every second from {a:g} s to {b:g} s'))
def _w_cut_span(st, cut, a, b):
    """The same clock-cut reasons at each second of a span."""
    st["source"].reading["clocks_cut"] = _cut_names(cut)
    t = a
    while t <= b + 1e-9:
        st["source"].write()
        _tick(st, t)
        t += 1.0


@when(parsers.parse('the page reads clocks cut "{cut}" at {at:g} s'))
def _w_cut_at(st, cut, at):
    """The clock-cut reasons at one time."""
    st["source"].reading["clocks_cut"] = _cut_names(cut)
    st["source"].write()
    _tick(st, at)


@when(
    parsers.parse(
        "the firmware writes nothing new and the guard samples every second from {a:g} s to {b:g} s while "
        "{mode}"
    )
)
def _w_stale_span(st, a, b, mode):
    """A still page, sampled every second."""
    st["source"].live = False
    t = a
    while t <= b + 1e-9:
        _tick(st, t, stepping=mode == "stepping")
        t += 1.0


@when(
    parsers.parse(
        "the power moves every second from {a:g} s to {b:g} s while the temperature was written only at "
        "{t0:g} s"
    )
)
def _w_temp_frozen(st, a, b, t0):
    """The power section written every second; the temperature's timestamp held from the first write."""
    st["source"].write()
    _tick(st, t0)
    st["source"].frozen_keys = {"temperature_c"}
    t = a + 1.0
    while t <= b + 1e-9:
        st["source"].reading["power_w"] += 1.0
        _tick(st, t)
        t += 1.0


@when(parsers.parse("the page reads {w:g} W every second from {a:g} s to {b:g} s while stepping"))
def _w_power_span(st, w, a, b):
    """The same power at each second of a span, while stepping."""
    st["source"].reading["power_w"] = w
    t = a
    while t <= b + 1e-9:
        st["source"].write()
        _tick(st, t)
        t += 1.0


@given("the guard's judging raises from now on")
def _g_judging_raises(st):
    """A bug in the rules, as a guard would meet it: every sample's judging raises."""

    def broken(*args, **kwargs):
        """Raises as a broken rule would."""
        raise ZeroDivisionError("a broken rule")

    st["guard"]._judge = broken


@when(
    parsers.parse(
        "the power section's timestamp reads all ones, as one being written, every second from {a:g} s to "
        "{b:g} s while stepping"
    )
)
def _w_being_written(st, a, b):
    """The firmware's "being written" value (power_page.TIMESTAMP_WRITE_IN_PROGRESS) in the power section,
    which moves nothing; the temperature section goes on being written."""
    st["source"].live = False
    t = a
    while t <= b + 1e-9:
        st["source"].counter += 1
        st["source"].stamps["avg_power"] = 0xFFFFFFFFFFFFFFFF
        st["source"].stamps["temperature_gpu"] = st["source"].counter
        _tick(st, t)
        t += 1.0


@when(parsers.parse("the guard samples every second from {a:g} s to {b:g} s while stepping"))
def _w_every_second(st, a, b):
    """A tick every second while stepping, the page written each time (live)."""
    t = a
    while t <= b + 1e-9:
        _tick(st, t)
        t += 1.0


@then("the helper said that the guard could not judge a sample")
def _t_said_judging(st):
    """The failure is logged."""
    assert any("could not judge a sample" in x for x in st["log"]), st["log"]


# ---- thens ---- --------------------------------------------------------------------------------------------


def _number(text):
    """A step's value: a quoted string or a number."""
    return text.strip('"') if text.startswith('"') else float(text)


@then(parsers.parse("the stream's last line has {pairs}"))
def _t_last(st, pairs):
    """Each "key value" pair (comma- or "and"-separated) is in the last sample line; "a unix_s time" checks
    the wall time; "no X" checks that X is absent."""
    line = _samples(st)[-1]
    for item in pairs.replace(" and ", ", ").split(", "):
        item = item.strip()
        if item == "a unix_s time":
            assert line["unix_s"] > 1.7e9
            continue
        if item.startswith("no "):
            assert item[4:-1] not in line, (item, line)
            continue
        key, _, value = item.partition(" ")
        want = _number(value)
        got = line[key]
        if key == "clocks_cut":
            assert got == [want], line
        elif isinstance(want, float):
            assert abs(got - want) <= 1e-9, (key, got, want)
        else:
            assert got == want, (key, got, want)


@then(parsers.parse('the trace has a "{name}" line with avg_w {w:g} and degc {d:g}'))
def _t_trace(st, name, w, d):
    """The sample in the synced trace."""
    lines = [json.loads(x) for x in st["trace"].read_text().splitlines()]
    hits = [x for x in lines if x.get("phase") == name]
    assert hits and hits[-1]["avg_w"] == w and hits[-1]["degc"] == d, lines


@then(parsers.parse("the stream file holds {n:d} lines"))
def _t_count(st, n):
    """The number of lines in the stream."""
    assert len(_lines(st["stream"])) == n


@then("the helper said once that the stream could not be written")
def _t_said_once(st):
    """One log line about the stream, however many samples failed to go there."""
    hits = [x for x in st["log"] if "card_sensors.jsonl could not be written" in x]
    assert len(hits) == 1, st["log"]


@then("the guard has no verdict")
def _t_none(st):
    """No STOP."""
    assert st["guard"].stop is None, st["guard"].stop


@then(parsers.parse("the guard's verdict is a STOP by rule R{rule:d}"))
def _t_stop(st, rule):
    """A STOP by `rule`."""
    assert st["guard"].stop is not None and st["guard"].stop.rule == rule, st["guard"].stop


@then(parsers.parse("the guard's verdict is a STOP by rule R{rule:d} with {key} {value:d}"))
def _t_stop_value(st, rule, key, value):
    """A STOP by `rule` with its integer reading."""
    stop = st["guard"].stop
    assert stop is not None and stop.rule == rule, stop
    assert getattr(stop, key) == value, (key, stop)


def _warnings(st):
    """The warnings the guard raised."""
    return [a for a in st["guard"].alarms if a.action == G.WARN]


@then(parsers.parse("the guard warned {n:d} time, by rule R{rule:d} with {key} {value:d}"))
def _t_warn_value(st, n, rule, key, value):
    """`n` warnings, the last by `rule` with its integer reading."""
    w = _warnings(st)
    assert len(w) == n and w[-1].rule == rule and getattr(w[-1], key) == value, w


@then(parsers.parse("the guard warned {n:d} time, by rule R{rule:d}"))
@then(parsers.parse("the guard warned {n:d} times, by rule R{rule:d}"))
def _t_warn(st, n, rule):
    """`n` warnings, all by `rule`."""
    w = _warnings(st)
    assert len(w) == n and all(a.rule == rule for a in w), w


@then(parsers.parse("the guard warned {n:d} times"))
def _t_warn_n(st, n):
    """`n` warnings."""
    assert len(_warnings(st)) == n, _warnings(st)


@then(parsers.parse('every alarm line the helper logged says "{text}"'))
def _t_alarm_text(st, text):
    """The enclosure advice in every logged alarm."""
    alarms = [x for x in st["log"] if x.startswith("card guard: ") and ("WARN" in x or "STOP" in x)]
    assert alarms and all(text in x for x in alarms), st["log"]


@then(
    parsers.parse(
        'the stream has an alarm line for rule R{rule:d} with action "{a}" and one with action "{b}"'
    )
)
def _t_alarm_lines(st, rule, a, b):
    """The alarms are in the stream too."""
    got = [(x["alarm"]["rule"], x["alarm"]["action"]) for x in _lines(st["stream"]) if "alarm" in x]
    assert (f"R{rule}", a) in got and (f"R{rule}", b) in got, got


# ---- the data file and the arming ---- ---------------------------------------------------------------------


@given("the project's data file data/card_guard.json")
def _g_data(st):
    """The data file as the helper loads it."""
    st["data"] = G.load_data(DATA)
    st["raw"] = json.loads(DATA.read_text())


@then(
    parsers.parse(
        'the card "{card}" has board power {w:d} W and maximum temperature {d:d} degC, each with a source '
        "naming "
        "nvidia.com"
    )
)
def _t_card(st, card, w, d):
    """NVIDIA's figures with their source."""
    entry = st["raw"]["cards"][card]
    assert entry["board_power_w"]["value"] == w and entry["max_gpu_temp_c"]["value"] == d
    for key in ("board_power_w", "max_gpu_temp_c"):
        assert "nvidia.com" in entry[key]["source"], entry[key]


@then("every rule value has a source and is marked provisional")
def _t_rules(st):
    """No rule value without a source; all provisional until the advisor and the user settle them."""
    rules = {k: v for k, v in st["raw"]["rules"].items() if isinstance(v, dict)}
    assert len(rules) >= 10
    for name, v in rules.items():
        assert v.get("source") and v.get("provisional") is True, (name, v)


@given(parsers.parse('a card record with card_power_page on for the PCI device "{pci}"'))
def _g_rec_page(st, pci):
    """A record whose power page is on."""
    st["flags"], st["pci"] = {"card_power_page": True}, pci


@given(parsers.parse('a card record with no switches for the PCI device "{pci}"'))
def _g_rec_none(st, pci):
    """A record with nothing on."""
    st["flags"], st["pci"] = {}, pci


@given(parsers.parse('a card record with guard_unwatched on for the PCI device "{pci}"'))
def _g_rec_unwatched(st, pci):
    """A record that opts out of the guard."""
    st["flags"], st["pci"] = {"guard_unwatched": True}, pci


def _arm(st, data):
    """G.arm on the state's record; keeps the result or the refusal."""
    try:
        st["armed"] = G.arm(st["flags"], st["pci"], data, say=st["log"].append)
        st["refusal"] = None
    except G.GuardRefusal as e:
        st["armed"], st["refusal"] = None, e


@when("the guard is armed for it")
def _w_arm(st):
    """Armed with the project's data file."""
    _arm(st, DATA)


@when("the guard is armed for it with no data file")
def _w_arm_nodata(st):
    """Armed without a data file."""
    _arm(st, None)


@then(parsers.parse('the arming refuses by rule R{rule:d} naming "{text}"'))
def _t_refused(st, rule, text):
    """A refusal by `rule` whose message names `text` and the enclosure advice is not needed (not a stop)."""
    e = st["refusal"]
    assert e is not None and e.alarm.rule == rule and text in str(e), (e, st["armed"])


@then(parsers.parse('the guard is off, logged as "{text}"'))
def _t_off(st, text):
    """Unwatched, and said."""
    assert st["refusal"] is None and st["armed"] is None and text in st["log"], (st["armed"], st["log"])


@when("the overrides card_power_page and guard_unwatched are installed together")
def _w_install(st):
    """O.install with both switches (no tinygrad touched: the refusal comes first)."""
    try:
        O.install({"card_power_page": True, "guard_unwatched": True}, "2c05", files_ok=True)
        st["error"] = None
    except O.OverrideError as e:
        st["error"] = e


@then(parsers.parse('the install refuses naming "{text}"'))
def _t_install(st, text):
    """The refusal's message."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


# ---- the protocol (the real helper on the reference device) ---- -------------------------------------------


def _hook(st, samples, overrides=None, empty=False):
    """Writes the fake sensor hook's file and starts the helper on the reference device with it."""
    hook = {
        "pci_device": st["card"],
        "overrides": {"card_power_page": True} if overrides is None else overrides,
        "tick_s": 1.0,
        "samples": samples,
        "empty": empty,
    }
    path = st["tmp"] / "sensors-hook.json"
    path.write_text(json.dumps(hook))
    st["client"] = support.Client(
        "reference",
        st["cache"],
        env={"EMFDTD_TINYGPU_TESTING": "1", G.TEST_HOOK: str(path)},
        extra_args=("--guard-data", str(DATA), "--sensor-log", str(st["stream"])),
    )


def _normal(n):
    """`n` normal readings."""
    return [{"power_w": 100.0, "temperature_c": 50.0, "pstate": "P0", "clocks_cut": []} for _ in range(n)]


@given(parsers.parse('the reference helper with a fake card "{card}" whose readings are normal'))
def _g_ref_normal(st, kernel_cache, card):
    """Normal readings throughout."""
    st["card"], st["cache"] = card, kernel_cache
    _hook(st, _normal(3))


@given(
    parsers.parse(
        'the reference helper with a fake card "{card}" whose temperature reaches {d:g} degC at the {nth} '
        "sample"
    )
)
def _g_ref_hot(st, kernel_cache, card, d, nth):
    """Normal readings, then the given temperature at sample `nth` (one sample per request: HELLO, INIT, then
    each STEP)."""
    index = ["first", "second", "third", "fourth", "fifth", "sixth"].index(nth)
    samples = _normal(index) + [{"power_w": 100.0, "temperature_c": d, "pstate": "P0", "clocks_cut": []}]
    samples.append(dict(samples[-1], temperature_c=50.0))
    st["card"], st["cache"] = card, kernel_cache
    _hook(st, samples)


@given(parsers.parse('the reference helper with a fake card "{card}" whose page never fills'))
def _g_ref_empty(st, kernel_cache, card):
    """A page the firmware never writes."""
    st["card"], st["cache"] = card, kernel_cache
    _hook(st, [], empty=True)


@given(parsers.parse('the reference helper with a fake card "{card}" whose record has no sensor source'))
def _g_ref_nosource(st, kernel_cache, card):
    """A record with neither the page nor the opt-in."""
    st["card"], st["cache"] = card, kernel_cache
    _hook(st, _normal(3), overrides={})


def _setup(st):
    """HELLO and INIT of a synthetic run; keeps INIT's (status, payload)."""
    c = st["client"]
    st["hello"] = c.call(P.HELLO)
    st["run"] = support.Run()
    st["init"] = c.call(P.INIT, st["run"].init_payload())
    st["words"] = st["run"].port_table()
    st["steps_done"] = 0
    st["replies"] = []


def _step(st):
    """One STEP of 4 steps; keeps the (status, payload)."""
    run = st["run"]
    status, payload = st["client"].call(
        P.STEP, struct.pack("<I", 4), run.waveform(st["words"], st["steps_done"], 4).tobytes()
    )
    st["replies"].append((status, payload))
    if status == P.OK:
        st["words"] = support.port_words(run, payload)
        st["steps_done"] += 4
    return status, payload


@when("a run is set up and stepped once")
def _w_once(st):
    """HELLO, INIT, one STEP."""
    _setup(st)
    _step(st)


@when(parsers.parse("a run is set up and stepped {n:d} times"))
def _w_n(st, n):
    """HELLO, INIT, `n` STEPs."""
    _setup(st)
    for _ in range(n):
        _step(st)


@when("a run is set up")
def _w_setup(st):
    """HELLO and INIT."""
    _setup(st)


@when("the run is stepped until the stop's grace has passed")
def _w_grace(st):
    """The STEPs a grace allows (one fake second each)."""
    grace = G.rules(G.load_data(DATA))["stop_grace_s"]
    for _ in range(int(grace)):
        status, payload = _step(st)
        assert status == P.OK, payload


@when("HELLO is sent")
def _w_hello(st):
    """HELLO only."""
    st["hello"] = st["client"].call(P.HELLO)


def _trailer(payload):
    """The guard words at the end of a STEP reply, decoded."""
    return G.decode(payload[-G.WORDS.size :])


@then(parsers.parse("the STEP reply ends with the guard words version {v:d}, action none"))
def _t_trailer_none(st, v):
    """Version and no alarm."""
    status, payload = st["replies"][-1]
    assert status == P.OK
    w = _trailer(payload)
    assert w["version"] == v and w["action"] == G.NONE, w


@then(
    parsers.parse(
        "the last STEP reply ends with the guard words version {v:d}, action stop, rule {rule:d}, "
        "degc_x10 {d:d}"
    )
)
def _t_trailer_stop(st, v, rule, d):
    """The STOP's words."""
    status, payload = st["replies"][-1]
    assert status == P.OK
    w = _trailer(payload)
    assert (w["version"], w["action"], w["rule"], w["degc_x10"]) == (v, G.STOP, rule, d), w


@then("SAVE and SENSORS are answered OK after it")
def _t_save_sensors(st):
    """The checkpoint path still works after a STOP."""
    c = st["client"]
    assert c.call(P.SAVE)[0] == P.OK
    status, payload = c.call(P.SENSORS)
    assert status == P.OK
    st["sensor_lines"] = json.loads(payload)["lines"]


@then(parsers.parse('the SENSORS lines include "{text}"'))
def _t_sensor_lines(st, text):
    """The guard's line in the summary (SENSORS is asked here when no earlier step asked it)."""
    if "sensor_lines" not in st:
        status, payload = st["client"].call(P.SENSORS)
        assert status == P.OK, payload
        st["sensor_lines"] = json.loads(payload)["lines"]
    assert any(text in x for x in st["sensor_lines"]), st["sensor_lines"]


@then(parsers.parse("QUIT ends the helper with status {code:d}"))
def _t_quit(st, code):
    """A normal close (never a kill)."""
    assert st["client"].close() == code
    st["client"] = None


@then(parsers.parse("the next STEP is refused with the guard status and rule {rule:d}"))
def _t_step_refused(st, rule):
    """GUARD with the stop's words."""
    status, payload = _step(st)
    assert status == P.GUARD and G.decode(payload)["rule"] == rule, (status, payload)


@then(parsers.parse("INIT is refused with the guard status and rule {rule:d}"))
def _t_init_refused(st, rule):
    """GUARD at INIT."""
    status, payload = st["init"]
    assert status == P.GUARD and G.decode(payload)["rule"] == rule, (status, payload)


@then(parsers.parse("HELLO is refused with the guard status and rule {rule:d}"))
def _t_hello_refused(st, rule):
    """GUARD at the first request (the card refused before it was opened)."""
    status, payload = st["hello"]
    assert status == P.GUARD and G.decode(payload)["rule"] == rule, (status, payload)


@then(parsers.parse("exactly one STEP reply carried a warning, by rule {rule:d}"))
def _t_one_warning(st, rule):
    """A warning is delivered once."""
    warned = [_trailer(p) for s, p in st["replies"] if s == P.OK and _trailer(p)["action"] == G.WARN]
    assert len(warned) == 1 and warned[0]["rule"] == rule, warned


@given("the fake sensor hook is set without EMFDTD_TINYGPU_TESTING")
def _g_hook_ungated(st, kernel_cache):
    """The hook's variable alone."""
    st["cache"], st["env"] = kernel_cache, {G.TEST_HOOK: str(st["tmp"] / "hook.json")}


@when("the reference device is opened")
def _w_ref_open(st):
    """The reference device's sensor hook read under the scenario's environment."""
    try:
        G.test_hook_source(st["env"])
        st["error"] = None
    except ValueError as e:
        st["error"] = e


@then(parsers.parse('the open raises naming "{text}"'))
def _t_open_raises(st, text):
    """The gate's refusal."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


# ---- review fixes ------------------------------------------------------------------------------------------
@given("the run has started")
def _g_running(st):
    """The server accepted INIT: every sample is now one of the run's."""
    st["guard"].running = True


@given("the helper's log raises OSError from now on")
def _g_log_raises(st):
    """stderr gone (EPIPE) or a full disk (ENOSPC): every log line raises."""

    def broken(text):
        """Raises as a closed or full stderr would."""
        raise OSError(28, "No space left on device")

    st["say"] = broken


@then(parsers.parse("the next STEP words are a STOP by rule {rule:d}"))
def _t_next_words(st, rule):
    """The words the next STEP reply carries."""
    w = G.decode(st["guard"].take_words())
    assert w["action"] == G.STOP and w["rule"] == rule, w


@then("STEPs are refused once the stop's grace has passed")
def _t_grace_refuses(st):
    """refuses_step after stop_grace_s."""
    st["now"] += float(G.rules(G.load_data(DATA))["stop_grace_s"])
    assert st["guard"].refuses_step()


@given(parsers.parse("a copy of the project's data file whose rule {rule} is {value}"))
def _g_bad_rule(st, rule, value):
    """The data file with one rule value replaced (JSON)."""
    raw = json.loads(DATA.read_text())
    raw["rules"][rule]["value"] = json.loads(value)
    st["data_path"] = st["tmp"] / "card_guard.json"
    st["data_path"].write_text(json.dumps(raw))


@given(parsers.parse('a copy of the project\'s data file whose card "{card}" has board power {w:g}'))
def _g_bad_card(st, card, w):
    """The data file with one card's board power replaced."""
    raw = json.loads(DATA.read_text())
    raw["cards"][card]["board_power_w"]["value"] = w
    st["data_path"] = st["tmp"] / "card_guard.json"
    st["data_path"].write_text(json.dumps(raw))


@when("the guard is armed for it with that data file")
def _w_arm_copy(st):
    """Armed with the scenario's data file."""
    _arm(st, st["data_path"])


@given("a server whose device's guard raises when it samples, after the run has started")
def _g_server_raises(st):
    """A real EngineServer on a device whose sampling raises (a bug in the guard, a page gone bad); its STEP
    handler stands in for a run (no buffers needed)."""
    guard = _guard(st)
    guard.running = True

    class Device:
        """A device with a guard whose sampling raises."""

        def __init__(self):
            """The scenario's guard."""
            self.guard = guard

        def poll_sensors(self, stepping=False):
            """Raises as a broken guard would."""
            raise TypeError("'<' not supported between instances of 'NoneType' and 'float'")

    server = SV.EngineServer(Device())
    server.step = lambda payload: [b"port words"]
    st["server"] = server


@when("a STEP is answered")
def _w_step_answered(st):
    """handle(STEP)."""
    st["reply"] = st["server"].handle(P.STEP, b"")


@then(parsers.parse("its guard words are a STOP by rule {rule:d}"))
def _t_reply_words(st, rule):
    """The STEP reply's last part."""
    status, parts = st["reply"]
    w = G.decode(parts[-1])
    assert status == P.OK and w["action"] == G.STOP and w["rule"] == rule, (status, w)


@then("the helper said a reading was implausible")
def _t_implausible(st):
    """Logged."""
    assert any("implausible" in x for x in st["log"]), st["log"]


@then("the helper said the live limit was clamped")
def _t_clamped(st):
    """Logged."""
    assert any("clamped" in x for x in st["log"]), st["log"]


@then("the guard keeps no more stepping samples than the data file's collapse_window_samples")
def _t_window(st):
    """A bounded window."""
    window = int(G.rules(G.load_data(DATA))["collapse_window_samples"])
    assert 0 < len(st["guard"].stepping_powers) <= window


@when("a field is read")
def _w_field(st):
    """FIELD 0 (ex)."""
    status, _ = st["client"].call(P.FIELD, struct.pack("<I", 0))
    assert status == P.OK


@then(parsers.parse("the SENSORS reply carries a STOP by rule {rule:d}"))
def _t_sensors_stop(st, rule):
    """The undelivered STOP in SENSORS' JSON, as integers."""
    status, payload = st["client"].call(P.SENSORS)
    guard = json.loads(payload).get("guard")
    assert status == P.OK and guard and guard["action"] == G.STOP and guard["rule"] == rule, payload


@then("the refusal's words say it was refused before the card was opened")
def _t_before_open(st):
    """FLAG_BEFORE_OPEN in the refusal's words."""
    w = G.decode(st["refusal"].alarm.words())
    assert w["flags"] & G.FLAG_BEFORE_OPEN, w


@then(parsers.parse('the refusal\'s message starts with "{text}"'))
def _t_refusal_starts(st, text):
    """The setup command first (the farm keeps a job's last 200 characters)."""
    assert str(st["refusal"]).startswith(text), str(st["refusal"])


@then("the refusal's message names guard_unwatched only as the last resort")
def _t_last_resort(st):
    """guard_unwatched after the sensor switches, called the last resort."""
    m = str(st["refusal"])
    assert "last resort" in m and m.index("guard_unwatched") > m.index("card_temp_control"), m


@given(parsers.parse('the reference helper with a fake card "{card}" whose record says guard_unwatched'))
def _g_ref_unwatched(st, kernel_cache, card):
    """A record that opts out of the guard."""
    st["card"], st["cache"] = card, kernel_cache
    _hook(st, _normal(3), overrides={"guard_unwatched": True})


@then("the refusal's words carry the page hint")
def _t_page_hint(st):
    """FLAG_PAGE_HINT: emfdtd's text names card_power_page (an Ada card)."""
    assert G.decode(st["refusal"].alarm.words())["flags"] & G.FLAG_PAGE_HINT


@then("the refusal's words carry no page hint")
def _t_no_page_hint(st):
    """No FLAG_PAGE_HINT: emfdtd's text names card_temp_control (a GB20x card)."""
    assert not G.decode(st["refusal"].alarm.words())["flags"] & G.FLAG_PAGE_HINT


@then(parsers.parse("the guard watches it through the page, with the card's {w:d} W and {d:d} degC"))
def _t_page_armed(st, w, d):
    """Armed through the page with the data file's figures."""
    data, watts, degc, kind = st["armed"]
    assert kind == "page" and (watts, degc) == (w, d), st["armed"]


@then(
    parsers.parse(
        "a guard on that page stops by R1 on {w:g} W, its words and summary not marked temperature only"
    )
)
def _t_page_full(st, w):
    """The full guard: R1 judges power (above 1.10 x 165 W), and nothing says temperature only."""
    data, watts, degc, _ = st["armed"]
    source, st["now"] = FakeSource(), 0.0
    guard = G.Guard(
        source, data, st["pci"], say=st["log"].append, clock=lambda: st["now"], rated=(watts, degc)
    )
    assert "temperature only" not in guard.summary_lines()[0], guard.summary_lines()
    for t in (1.0, 2.0, 3.0):
        source.reading["power_w"] = w
        st["now"] = t
        guard.tick(stepping=True)
    words = G.decode(guard.take_words())
    assert words["action"] == G.STOP and words["rule"] == 1 and not words["flags"] & G.FLAG_TEMP_ONLY, words
    assert "temperature only" not in guard.summary_lines()[0], guard.summary_lines()


# ---- re-review fixes ---------------------------------------------------------------------------------------
@given("the helper's log notes whether each alarm was already queued, then raises RuntimeError")
def _g_log_notes_queue(st):
    """A log that records, for each alarm line, whether the guard had already queued a STOP, then fails with
    an error of no particular kind (the log must never cost an alarm)."""
    st["queued_when_logged"] = []

    def noting(text):
        """Records the queue's state at an alarm line, then raises."""
        if "STOP" in text:
            st["queued_when_logged"].append(any(a.action == G.STOP for a in st["guard"].pending))
        raise RuntimeError("a broken log")

    st["say"] = noting


@then("the STOP was already queued when its line was logged")
def _t_queued_first(st):
    """Queued, then logged."""
    assert st["queued_when_logged"] == [True], st["queued_when_logged"]


@given("a server on a guarded device whose page stops changing right after INIT")
def _g_server_dead_after_init(st):
    """A real EngineServer on a device with the scenario's guard; each request's poll moves the fake clock one
    second and ticks the guard; its INIT and FIELD handlers stand in for a run (no buffers)."""
    guard = _guard(st)

    class Device:
        """A device whose guard samples the scenario's page."""

        def __init__(self):
            """The scenario's guard."""
            self.guard = guard

        def poll_sensors(self, stepping=False):
            """One fake second, then the guard's tick."""
            st["now"] += 1.0
            self.guard.tick(stepping=stepping)

        def sensor_lines(self):
            """No card sensor lines."""
            return []

    server = SV.EngineServer(Device())
    server.init = lambda payload: []
    server.field = lambda payload: [b"field"]
    st["server"] = server


@when("INIT is answered, then only FIELD requests for 6 seconds")
def _w_init_then_fields(st):
    """INIT (the run starts), the page goes still, then six FIELD requests (one fake second each)."""
    status, _ = st["server"].handle(P.INIT, b"")
    assert status == P.OK
    st["source"].live = False
    for _ in range(6):
        assert st["server"].handle(P.FIELD, b"")[0] == P.OK


@then(parsers.parse("the SENSORS reply carries the guard's STOP by rule {rule:d}"))
def _t_server_sensors_stop(st, rule):
    """The STOP as integers in SENSORS' JSON."""
    status, parts = st["server"].handle(P.SENSORS, b"")
    guard = json.loads(parts[0]).get("guard")
    assert status == P.OK and guard and guard["action"] == G.STOP and guard["rule"] == rule, parts


@when("the guard is armed for it with the project's data")
def _w_arm_project(st):
    """Armed with the project's data file."""
    _arm(st, DATA)


@when("the guard is armed for it with a broken data file")
def _w_arm_broken(st):
    """Armed with a copy whose stale_stop_s is null."""
    raw = json.loads(DATA.read_text())
    raw["rules"]["stale_stop_s"]["value"] = None
    path = st["tmp"] / "broken.json"
    path.write_text(json.dumps(raw))
    _arm(st, path)


@then(parsers.parse('the refusal\'s words carry the cause "{cause}"'))
def _t_r0_cause(st, cause):
    """R0, with FLAG_R0_REINSTALL, FLAG_R0_FIX_DATA or neither (the card model missing from the data)."""
    w = G.decode(st["refusal"].alarm.words())
    assert w["rule"] == 0, w
    reinstall, fix = bool(w["flags"] & G.FLAG_R0_REINSTALL), bool(w["flags"] & G.FLAG_R0_FIX_DATA)
    want = {"model missing": (False, False), "reinstall emfdtd": (True, False), "fix the data": (False, True)}
    assert (reinstall, fix) == want[cause], w


@given("a device with no card guard, and one with a guard")
def _g_devices(st):
    """Two bare devices (no kernels): one whose guard is None, one with the scenario's guard."""
    st["devices"] = [D.Device.__new__(D.Device), D.Device.__new__(D.Device)]
    st["devices"][1].guard = _guard(st)


@then('HELLO\'s guard field is "off" for the first and "armed" for the second')
def _t_hello_guard(st):
    """Device.info, what HELLO reports."""
    assert [d.info()["guard"] for d in st["devices"]] == ["off", "armed"]
