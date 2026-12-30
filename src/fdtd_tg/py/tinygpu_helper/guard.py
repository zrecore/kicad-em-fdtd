"""The card guard: the eGPU's power and temperature watched during a run, and a safe stop on an anomaly
(docs/tinygpu.md, "Card guard"; the design: out/card-guard-20261229/DESIGN.md).

What it sees: the card's GSP shared data page (card_power_page, power_page.py), sampled once a period (1 s) in
the helper, next to the data, so it keeps working when nothing else watches. Every sample is one JSON line in
the run folder's card_sensors.jsonl (and a line in the synced trace when EMFDTD_TINYGPU_TRACE is set); a
section the firmware has not written is left out, never written as 0.

What it judges (the limits from data/card_guard.json: one entry per card model, each value with a source; the
page's own live power limit takes precedence over the data file's rating; every multiplier and window there
is provisional):
- R1 average power above limit x power_over_limit_factor for power_over_limit_samples distinct readings: STOP;
- R2 temperature at or above the card's maximum: STOP; within temperature_warn_below_max_c of it: WARN;
- R3 the firmware cutting clocks for thermal slowdown: WARN once; still cut after thermal_cut_stop_s: STOP;
- R4 a required section whose firmware timestamp has not moved for stale_stop_s while the solver steps: STOP
  (an unwatched card on an unattended farm is the hazard); no readings before the run: the run does not start;
- R5 power under collapse_fraction of the run's median for collapse_s while the solver steps: WARN (an
  enclosure supply sag or a card leaving the bus);
- R6 the temperature's rate of rise: recorded in each line only, until baselines from real runs exist;
- R0 (not in the design note): the guard cannot watch this card (no data file, no entry for its model).

What it cannot see: a melting power connector. One 12 V pin can overheat while the board's total power and
the GPU temperature stay normal; only a meter or probe at the plug sees that (docs/hazards.md, H6). And a
stop does not remove power: with the GSP resident the card probably stays powered after a pause; only
switching the enclosure off does. Every alarm therefore tells the person to switch the enclosure OFF and
check the power plug.

How a verdict travels (docs/lessons.md 63: an outcome is a code, never a word): integer words, WORDS
(version, action, rule, flags, watts x 10, degC x 10), after the port words of every STEP reply, and as the
payload of a request refused with the protocol's GUARD status. The guard is blind for the length of one
request: it samples between requests, and judges R4 by the firmware's timestamps, so a long request is not a
stale page.
"""

import contextlib
import json
import os
import statistics
import struct
import time

from . import power_page as PP
from . import trace as T

NONE, WARN, STOP = 0, 1, 2
ACTION_NAMES = {NONE: "none", WARN: "warn", STOP: "stop"}
WORDS_VERSION = 1
# version, action, rule, flags (FLAG_*: which readings are present), watts x 10, degC x 10 (signed): 24 bytes
WORDS = struct.Struct("<IIIIii")
FLAG_WATTS, FLAG_DEGC = 0x1, 0x2
# The guard watches temperature only (card_temp_control: no power page), so R1, R3 and R5 cannot be judged.
FLAG_TEMP_ONLY = 0x4
TEMP_ONLY_RULES = [
    "R1",
    "R3",
    "R5",
]  # what a temperature-only guard cannot judge (no power, no clock-cut flags)
ENCLOSURE = "switch the enclosure OFF and check the power plug (a stop does not remove power from the card)"
# The test hook: a JSON file of scripted samples the reference device reads as its card's page (the precedent
# is devices.IDENTITY_HOOK); accepted only with EMFDTD_TINYGPU_TESTING=1.
TEST_HOOK = "EMFDTD_TINYGPU_TEST_SENSORS"
UNWATCHED = "guard_unwatched"
# The rule values the helper reads from the data file (data/card_guard.json, "rules"), each {"value": ...}.
RULE_NAMES = (
    "sample_period_s",
    "power_over_limit_factor",
    "power_over_limit_samples",
    "temperature_warn_below_max_c",
    "thermal_cut_stop_s",
    "thermal_cut_reasons",
    "stale_stop_s",
    "first_sample_wait_s",
    "required_sections",
    "collapse_fraction",
    "collapse_s",
    "collapse_baseline_samples",
    "stop_grace_s",
    "temp_control_timeout_s",
)
SCRIPTED_SECTIONS = ("avg_power", "temperature_gpu", "pstate")  # what the test hook's fake page writes


class GuardDataError(ValueError):
    """The guard's data file is missing a rule value or a card's figure, or is not JSON."""


class Alarm:
    """One alarm: `rule` (0..6), `action` (WARN or STOP; R6 is never one), the readings behind it (`watts`,
    `degc`: floats, None when not read) and `text` (one line for people)."""

    def __init__(self, rule, action, watts=None, degc=None, text=""):
        """Keeps the fields (`temperature_only` is set by the guard that raises it)."""
        self.rule, self.action, self.watts, self.degc, self.text = rule, action, watts, degc, text
        self.temperature_only = False

    @property
    def watts_x10(self):
        """The watts in tenths (an integer), or None."""
        return None if self.watts is None else int(round(self.watts * 10))

    @property
    def degc_x10(self):
        """The degrees in tenths (an integer), or None."""
        return None if self.degc is None else int(round(self.degc * 10))

    def words(self):
        """The alarm as WORDS (an absent reading is 0 with its flag clear, never a 0 reading)."""
        flags = (FLAG_WATTS if self.watts is not None else 0) | (FLAG_DEGC if self.degc is not None else 0)
        flags |= FLAG_TEMP_ONLY if self.temperature_only else 0
        return WORDS.pack(
            WORDS_VERSION, self.action, self.rule, flags, self.watts_x10 or 0, self.degc_x10 or 0
        )

    def __repr__(self):
        """For test messages."""
        return f"Alarm(R{self.rule} {ACTION_NAMES[self.action]} {self.watts} W {self.degc} degC)"


class GuardRefusal(RuntimeError):
    """The guard refuses the run before it starts (R0: it cannot watch this card; R4: no readings): `alarm` is
    the STOP to send back under the protocol's GUARD status."""

    def __init__(self, alarm):
        """The refusal carries its alarm; its message is the alarm's text."""
        super().__init__(alarm.text)
        self.alarm = alarm


NONE_WORDS = WORDS.pack(WORDS_VERSION, NONE, 0, 0, 0, 0)


def decode(data):
    """WORDS as a dict: version, action, rule, flags, watts_x10 and degc_x10 (None when the flag says
    absent)."""
    version, action, rule, flags, w, d = WORDS.unpack(bytes(data)[: WORDS.size])
    return {
        "version": version,
        "action": action,
        "rule": rule,
        "flags": flags,
        "watts_x10": w if flags & FLAG_WATTS else None,
        "degc_x10": d if flags & FLAG_DEGC else None,
    }


def load_data(path):
    """The data file as a dict, checked: every RULE_NAMES value present, each card's board_power_w and
    max_gpu_temp_c with a value. Raises GuardDataError (also for a file that cannot be read or parsed)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise GuardDataError(f"the card guard data {path} could not be read ({type(e).__name__}: {e})") from e
    given = data.get("rules") or {}
    missing = [n for n in RULE_NAMES if not isinstance(given.get(n), dict) or "value" not in given[n]]
    if missing:
        raise GuardDataError(f"the card guard data {path} lacks the rule values {', '.join(missing)}")
    for key, card in (data.get("cards") or {}).items():
        for field in ("board_power_w", "max_gpu_temp_c"):
            value = card.get(field, {}).get("value") if isinstance(card.get(field), dict) else None
            if not isinstance(value, (int, float)):
                raise GuardDataError(f"the card guard data {path}: card {key} lacks {field}")
    return data


def rules(data):
    """{rule name: value} from a loaded data file."""
    return {n: data["rules"][n]["value"] for n in RULE_NAMES}


def refusal(rule, text):
    """A GuardRefusal by `rule` with the message "card guard: refused (R<rule>): <text>"."""
    return GuardRefusal(Alarm(rule, STOP, text=f"card guard: refused (R{rule}): {text}"))


def card_figures(data, pci):
    """(board power W, maximum GPU temperature degC) of the card model `pci` ("10de:2c05"); raises
    GuardRefusal (R0) when the data file has no entry for it."""
    card = (data.get("cards") or {}).get(str(pci).lower())
    if card is None:
        raise refusal(
            0,
            f"data/card_guard.json has no entry for {pci}; add its board power and maximum temperature from "
            "NVIDIA's spec page, or turn guard_unwatched on for a card with no sensors",
        )
    return float(card["board_power_w"]["value"]), float(card["max_gpu_temp_c"]["value"])


def arm(flags, pci, data_path, say=None):
    """Before a card is opened: whether the guard watches it, and through what. Returns (data, board W, max
    degC, source) when the card's record has a sensor source on: "page" for card_power_page (power,
    temperature, clock cuts), else "control" for card_temp_control (temperature only); None when the record
    says guard_unwatched (logged: the person said the card has no sensors). Raises GuardRefusal: R0 when no
    data file is given or it has no entry for `pci` (a card is never run silently unwatched), R4 when the
    record has no sensor source and no opt-in (no readings: the run does not start). guard_unwatched with a
    sensor source is refused earlier, by overrides.install."""
    flags = flags or {}
    say = say or (lambda text: None)
    page, control = bool(flags.get("card_power_page")), bool(flags.get("card_temp_control"))
    if flags.get(UNWATCHED) and not (page or control):
        say("card guard: OFF for this card (guard_unwatched: no power or temperature readings)")
        return None
    if not (page or control):
        raise refusal(
            4,
            "this card has no power or temperature readings (card_power_page and card_temp_control are off); "
            "turn one on, or, for a card with no sensors, guard_unwatched on (scripts/tinygpu/setup.sh "
            "--card UUID --override guard_unwatched=on --skip-compile)",
        )
    if data_path is None:
        raise refusal(0, "no card guard data was given (emfdtd passes --guard-data)")
    try:
        data = load_data(data_path)
    except GuardDataError as e:
        raise refusal(0, str(e)) from e
    watts, degc = card_figures(data, pci)
    if page and control:
        say("card guard: card_power_page and card_temp_control are both on: the page is used (it has power)")
    return data, watts, degc, "page" if page else "control"


class PageSource:
    """The guard's view of a PowerPage: read() -> (power_page.sample's reading, the watched sections' raw
    timestamps). The page's own minute log and peaks go on as before (PowerPage.poll)."""

    def __init__(self, page):
        """Reads `page` (a started power_page.PowerPage)."""
        self.page = page

    def read(self):
        """One poll of the page."""
        reading = self.page.poll()
        return reading, dict(getattr(self.page, "stamps", {}) or {})


class ScriptedSource:
    """The reference device's fake page (TEST_HOOK): read() gives the scripted samples in turn, each with
    timestamps that move; past the end it repeats the last one, still moving. With `empty` it never has a
    reading (a page the firmware never fills)."""

    def __init__(self, samples, empty=False):
        """`samples`: readings as power_page.sample gives them."""
        self.samples, self.empty, self.index, self.counter = list(samples), bool(empty), 0, 1000

    def read(self):
        """The next sample and its timestamps."""
        if self.empty or not self.samples:
            return {}, {}
        reading = dict(self.samples[min(self.index, len(self.samples) - 1)])
        self.index += 1
        self.counter += 1
        return reading, dict.fromkeys(SCRIPTED_SECTIONS, self.counter)


def test_hook_source(environ=None):
    """The fake page TEST_HOOK names, as (ScriptedSource, card model, overrides, seconds per tick), or None
    when the variable is unset. Raises ValueError for the hook without EMFDTD_TINYGPU_TESTING=1, or a file
    that is not the hook's JSON object."""
    env = os.environ if environ is None else environ
    path = env.get(TEST_HOOK)
    if not path:
        return None
    if env.get("EMFDTD_TINYGPU_TESTING") != "1":
        raise ValueError(f"{TEST_HOOK} is a test hook: it needs EMFDTD_TINYGPU_TESTING=1")
    with open(path, encoding="utf-8") as f:
        hook = json.load(f)
    if not isinstance(hook, dict):
        raise ValueError(f"{TEST_HOOK} must name a JSON object")
    source = ScriptedSource(hook.get("samples") or [], empty=hook.get("empty", False))
    return (
        source,
        str(hook.get("pci_device", "10de:0000")),
        hook.get("overrides") or {},
        float(hook.get("tick_s", 1.0)),
    )


def _round(value):
    """A reading as a float rounded to 1/1000 for the stream (the firmware gives mW and 1/256 degC)."""
    return round(float(value), 3)


class Guard:
    """The detector of one open card, from its open to its close. `source.read()` gives (reading, stamps);
    `data` is the loaded data file, `pci` the card model; `stream` the path of card_sensors.jsonl (None: no
    file); `say(text)` logs; `clock` (monotonic seconds), `wall` (epoch seconds) and `sleep` are stand-ins in
    tests. tick() never raises for a bad sample: a guard that cannot read goes stale, and R4 stops the run."""

    def __init__(
        self, source, data, pci, stream=None, say=None, clock=None, wall=None, sleep=None, rated=None
    ):
        """`rated`: (board W, max degC) when already looked up (arm); else from `data` for `pci` (raises
        GuardRefusal, R0, for a card model with no entry). `clock`, `wall` and `sleep` default to time's,
        looked up at each call (a test may replace time.monotonic)."""
        self.source, self.pci, self.stream_path = source, pci, stream
        self.say = say or (lambda text: None)
        self.clock = clock or (lambda: time.monotonic())
        self.wall = wall or (lambda: time.time())
        self.sleep = sleep or (lambda seconds: time.sleep(seconds))
        self.r = rules(data)
        self.rated_w, self.max_c = rated if rated is not None else card_figures(data, pci)
        # a temperature-only source (thermal.TempControlSource) is judged on the temperature alone
        self.source_name = getattr(source, "name", "page")
        self.temp_only = bool(getattr(source, "temperature_only", False))
        self.required = ["temperature_gpu"] if self.temp_only else list(self.r["required_sections"])
        self.started = self.clock()
        self.last_sample = None
        self.fresh_at, self.last_stamp = {}, {}  # section -> when its timestamp last moved, its last value
        self.over_count = 0
        self.temp_warned = False
        self.cut_since, self.cut_warned = None, False
        self.collapse_since, self.collapse_warned = None, False
        self.stepping_powers = []
        self.last_temp = None  # (time, degC) of the last fresh temperature, for R6
        self.peak_rise = None
        self.alarms, self.pending = [], []
        self.stop, self.stop_delivered_at = None, None
        self.stream, self.stream_failed = None, False
        self.samples = 0
        self.judged_at = self.started  # when a sample was last judged without an error (the guard's own R4)

    # ---- the stream ----------------------------------------------------------------------------------------
    def _write(self, record):
        """Appends one JSON line to the stream (opened on first use, in append mode: a resumed run keeps the
        lines of its first part). A file that cannot be written is said once; the guard goes on."""
        if self.stream_path is None or self.stream_failed:
            return
        try:
            if self.stream is None:
                self.stream = open(self.stream_path, "a", encoding="utf-8")  # noqa: SIM115 (kept open)
            self.stream.write(json.dumps(record) + "\n")
            self.stream.flush()
        except OSError as e:
            self.stream_failed = True
            self.say(
                f"card guard: card_sensors.jsonl could not be written ({type(e).__name__}: {e}); the guard "
                "goes on without the file"
            )

    def close(self):
        """Closes the stream (at the close of the card)."""
        if self.stream is not None:
            with contextlib.suppress(OSError):
                self.stream.close()
            self.stream = None

    # ---- sampling ------------------------------------------------------------------------------------------
    def ready(self):
        """Whether every required section has been read fresh at least once."""
        return all(s in self.fresh_at for s in self.required)

    def wait_first(self):
        """Before the run: samples once a period until every required section is fresh, for at most
        first_sample_wait_s; returns whether it is (False: the run must not start, R4)."""
        deadline = self.clock() + float(self.r["first_sample_wait_s"])
        while True:
            self.tick(stepping=False, force=True)
            if self.ready():
                return True
            if self.clock() >= deadline:
                return False
            self.sleep(float(self.r["sample_period_s"]))

    def first_refusal(self):
        """The R4 STOP for readings that never came before the run (raised and logged; not delivered on a
        STEP: it goes back as INIT's GUARD answer)."""
        missing = ", ".join(s for s in self.required if s not in self.fresh_at)
        wait = self.r["first_sample_wait_s"]
        text = (
            f"card guard: STOP (R4): no readings of {missing} within {wait:g} s of the start; the run did "
            f"not start; {ENCLOSURE}"
        )
        return self._raise(Alarm(4, STOP, text=text), deliver=False)

    def tick(self, stepping=False, force=False):
        """After a request: a sample when a period has passed since the last (or `force`), judged and written.
        `stepping`: the request was a STEP (the "during a run" rules R4 and R5 are judged only then). Returns
        the sample's record, or None when it was not time."""
        now = self.clock()
        period = float(self.r["sample_period_s"])
        if not force and self.last_sample is not None and now - self.last_sample < period:
            return None
        self.last_sample = now
        try:
            reading, stamps = self.source.read()
        except Exception as e:  # noqa: BLE001 (a failed read is a stale reading: R4 judges it)
            self.say(f"card guard: the page could not be read ({type(e).__name__}: {e})")
            reading, stamps = {}, {}
        try:
            fresh = self._freshness(stamps, now)
            record = self._record(reading, now, stepping)
            self._judge(reading, fresh, now, stepping, record["limit_w"], record)
        except Exception as e:  # noqa: BLE001 (the guard fails closed: R4 below once it lasts)
            self.say(f"card guard: could not judge a sample ({type(e).__name__}: {e})")
            self._unjudged(now, stepping)
            return None
        self.judged_at = now
        self.samples += 1
        self._write(record)
        fields = {k: v for k, v in record.items() if k != "clocks_cut"}
        T.phase("card_sample", **fields, clocks_cut=",".join(record.get("clocks_cut", ())))
        return record

    def _unjudged(self, now, stepping):
        """After a sample the guard itself could not judge (a bug in a rule, a reading of an odd type): an R4
        STOP once no sample has been judged for stale_stop_s while the solver steps, so a broken guard never
        leaves the card unwatched."""
        if stepping and now - self.judged_at >= float(self.r["stale_stop_s"]):
            text = (
                f"card guard: STOP (R4): no sample could be judged for {now - self.judged_at:.0f} s while "
                f"the solver ran (the card is unwatched); {ENCLOSURE}"
            )
            self._raise(Alarm(4, STOP, text=text))

    def _record(self, reading, now, stepping):
        """One sample's line: what the page gave (absent sections left out), the limit that applies and where
        it came from ("page": the card's own live limit; "data": the data file's rating)."""
        live = reading.get("power_limit_w")
        record = {"t_s": _round(now - self.started), "unix_s": round(self.wall(), 3)}
        record["source"] = self.source_name
        if self.temp_only:  # said in every line: never read as passing
            record["not_available"] = list(TEMP_ONLY_RULES)
        for key, out in (("power_w", "avg_w"), ("inst_power_w", "inst_w"), ("temperature_c", "degc")):
            if key in reading:
                record[out] = _round(reading[key])
        if "pstate" in reading:
            record["pstate"] = reading["pstate"]
        record["limit_w"] = _round(live if live else self.rated_w)
        record["limit_source"] = "page" if live else "data"
        if "clocks_cut" in reading:
            record["clocks_cut"] = list(reading["clocks_cut"])
        record["stepping"] = bool(stepping)
        return record

    def _freshness(self, stamps, now):
        """The sections whose timestamp moved since the last sample (a valid, nonzero value); updates when
        each was last fresh."""
        fresh = set()
        for section, stamp in stamps.items():
            # only a set, settled timestamp counts (power_page.data_valid: not 0, not all ones, not an odd
            # sequence number being written)
            if (
                stamp
                and PP.data_valid(stamp)
                and stamp != PP.TIMESTAMP_WRITE_IN_PROGRESS
                and (stamp != self.last_stamp.get(section))
            ):
                fresh.add(section)
                self.fresh_at[section] = now
            self.last_stamp[section] = stamp
        return fresh

    # ---- the rules -----------------------------------------------------------------------------------------
    def _judge(self, reading, fresh, now, stepping, limit_w, record):
        """Applies R1-R6 to one sample (R1, R2 and R6 only to fresh readings; R4 and R5 only while
        stepping)."""
        power = reading.get("power_w") if "avg_power" in fresh else None
        degc = reading.get("temperature_c") if "temperature_gpu" in fresh else None
        if power is not None:
            self._r1(power, reading, limit_w)
        if degc is not None:
            self._r2(degc, reading)
            self._r6(degc, now, record)
        if "clocks_cut" in reading:
            self._r3(reading, now)
        if stepping:
            self._r4(now)
            if power is not None:
                self._r5(power, reading, now)

    def _r1(self, power, reading, limit_w):
        """R1: distinct readings in a row above the limit times the factor."""
        factor = float(self.r["power_over_limit_factor"])
        if power <= limit_w * factor:
            self.over_count = 0
            return
        self.over_count += 1
        if self.over_count >= int(self.r["power_over_limit_samples"]):
            text = (
                f"card guard: STOP (R1): average power {power:.1f} W above {factor:g} x the {limit_w:g} W "
                f"limit for {self.over_count} readings in a row; {ENCLOSURE}"
            )
            self._raise(Alarm(1, STOP, watts=power, degc=reading.get("temperature_c"), text=text))

    def _r2(self, degc, reading):
        """R2: at or above the card's maximum, a STOP; within the margin of it, one WARN until it falls
        back."""
        margin = float(self.r["temperature_warn_below_max_c"])
        watts = reading.get("power_w")
        if degc >= self.max_c:
            text = (
                f"card guard: STOP (R2): {degc:.1f} degC at or above the card's maximum {self.max_c:g} degC; "
                f"{ENCLOSURE}"
            )
            self._raise(Alarm(2, STOP, watts=watts, degc=degc, text=text))
        elif degc >= self.max_c - margin:
            if not self.temp_warned:
                self.temp_warned = True
                text = (
                    f"card guard: WARN (R2): {degc:.1f} degC, within {margin:g} degC of the card's maximum "
                    f"{self.max_c:g} degC; if it goes on, {ENCLOSURE}"
                )
                self._raise(Alarm(2, WARN, watts=watts, degc=degc, text=text))
        else:
            self.temp_warned = False

    def _r3(self, reading, now):
        """R3: a thermal clock cut warns once; still set after thermal_cut_stop_s it stops; a sample without
        it starts the count again."""
        thermal = [c for c in reading["clocks_cut"] if c in self.r["thermal_cut_reasons"]]
        if not thermal:
            self.cut_since, self.cut_warned = None, False
            return
        watts, degc, names = reading.get("power_w"), reading.get("temperature_c"), ", ".join(thermal)
        if self.cut_since is None:
            self.cut_since = now
        if not self.cut_warned:
            self.cut_warned = True
            text = (
                f"card guard: WARN (R3): the card's firmware cut its clocks ({names}); if it goes on, "
                f"{ENCLOSURE}"
            )
            self._raise(Alarm(3, WARN, watts=watts, degc=degc, text=text))
        held = now - self.cut_since
        if held >= float(self.r["thermal_cut_stop_s"]):
            text = (
                f"card guard: STOP (R3): the card's firmware has cut its clocks ({names}) for {held:.0f} s; "
                f"{ENCLOSURE}"
            )
            self._raise(Alarm(3, STOP, watts=watts, degc=degc, text=text))

    def _r4(self, now):
        """R4: a required section seen before whose timestamp has not moved for stale_stop_s (the start waits
        for the first readings itself)."""
        for section in self.required:
            seen = self.fresh_at.get(section)
            if seen is not None and now - seen >= float(self.r["stale_stop_s"]):
                text = (
                    f"card guard: STOP (R4): the card's {section} reading has not changed for "
                    f"{now - seen:.0f} s while the solver ran (the card is unwatched); {ENCLOSURE}"
                )
                self._raise(Alarm(4, STOP, text=text))
                return

    def _r5(self, power, reading, now):
        """R5: power under collapse_fraction of the run's stepping median for collapse_s warns once (after
        collapse_baseline_samples stepping readings); a recovery starts it again."""
        self.stepping_powers.append(power)
        if len(self.stepping_powers) < int(self.r["collapse_baseline_samples"]):
            return
        median = statistics.median(self.stepping_powers)
        fraction = float(self.r["collapse_fraction"])
        if power >= fraction * median:
            self.collapse_since, self.collapse_warned = None, False
            return
        if self.collapse_since is None:
            self.collapse_since = now
        held = now - self.collapse_since
        if held >= float(self.r["collapse_s"]) and not self.collapse_warned:
            self.collapse_warned = True
            text = (
                f"card guard: WARN (R5): power fell to {power:.1f} W, under {fraction:g} x the run's median "
                f"{median:.1f} W, for {held:.0f} s while the solver ran (an enclosure supply sag or a card "
                f"leaving the bus?); {ENCLOSURE}"
            )
            self._raise(Alarm(5, WARN, watts=power, degc=reading.get("temperature_c"), text=text))

    def _r6(self, degc, now, record):
        """R6: the rise since the last fresh temperature, degC per second, into the sample's line (recorded
        only, never an alarm)."""
        if self.last_temp is not None and now > self.last_temp[0]:
            rise = (degc - self.last_temp[1]) / (now - self.last_temp[0])
            record["degc_per_s"] = _round(rise)
            self.peak_rise = rise if self.peak_rise is None else max(self.peak_rise, rise)
        self.last_temp = (now, degc)

    def _raise(self, alarm, deliver=True):
        """Records an alarm: logged, written to the stream, queued for the next STEP reply (with `deliver`).
        Only the first STOP counts (the run is already stopping). Returns the alarm."""
        if alarm.action == STOP and self.stop is not None:
            return self.stop
        alarm.temperature_only = self.temp_only
        self.alarms.append(alarm)
        if alarm.action == STOP:
            self.stop = alarm
        self.say(alarm.text)
        line = {"rule": f"R{alarm.rule}", "action": ACTION_NAMES[alarm.action]}
        line.update(watts_x10=alarm.watts_x10, degc_x10=alarm.degc_x10)
        now = self.clock()
        self._write({"t_s": _round(now - self.started), "unix_s": round(self.wall(), 3), "alarm": line})
        T.phase("card_alarm", **line)
        if deliver:
            self.pending.append(alarm)
        return alarm

    # ---- delivery ------------------------------------------------------------------------------------------
    def take_words(self):
        """The words for the next STEP reply: the STOP when one is pending (first), else the oldest pending
        warning, else NONE_WORDS. A STOP's delivery starts the grace (stop_grace_s) after which STEPs are
        refused."""
        if not self.pending:
            return NONE_WORDS
        stops = [a for a in self.pending if a.action == STOP]
        alarm = stops[0] if stops else self.pending[0]
        self.pending.remove(alarm)
        if alarm.action == STOP and self.stop_delivered_at is None:
            self.stop_delivered_at = self.clock()
        return alarm.words()

    def refuses_step(self):
        """Whether a STEP must be refused: a STOP was delivered stop_grace_s ago or more (emfdtd has not
        acted)."""
        if self.stop_delivered_at is None:
            return False
        return self.clock() - self.stop_delivered_at >= float(self.r["stop_grace_s"])

    def summary_lines(self):
        """The run summary's line from the guard (SENSORS): "card guard: STOP by R2 (...)" or "card guard:
        watched (...), N samples, no alarm"."""
        if self.stop is not None:
            only = ""
            if self.temp_only:
                only = "; temperature only, no power reading; R1, R3 and R5 not available (no power page)"
            return [f"card guard: STOP by R{self.stop.rule} ({self.stop.text.split(': ', 2)[-1]}){only}"]
        warns = [a for a in self.alarms if a.action == WARN]
        rise = f"; fastest rise {self.peak_rise:.2f} degC/s" if self.peak_rise is not None else ""
        what = "no alarm"
        if warns:
            plural = "s" if len(warns) != 1 else ""
            what = f"{len(warns)} warning{plural} ({', '.join(f'R{a.rule}' for a in warns)})"
        if self.temp_only:
            return [
                f"card guard: watched, temperature only, no power reading (card_temp_control; maximum "
                f"{self.max_c:g} degC; R1, R3 and R5 not available (no power page)), {self.samples} samples, "
                f"{what}{rise}"
            ]
        limits = f"limits {self.rated_w:g} W or the card's own, {self.max_c:g} degC"
        return [f"card guard: watched (card_power_page; {limits}), {self.samples} samples, {what}{rise}"]
