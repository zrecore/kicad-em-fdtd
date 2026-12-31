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
- R0 (not in the design note): the guard cannot watch this card (no data file, no entry for its model);
- R7 (2026-12-31; not judged here, raised by the close): on a card whose GSP stays running at exit
  (card_power_page with gsp_resident_at_exit and bus_master_off_at_exit), a close that did not confirm the
  page stopped and bus mastering off: STOP. It comes after QUIT's reply, so the helper prints the marker
  itself on emfdtd's stderr (power_page.close_alarm: "emfdtd card-guard: rule=R7 close=N"; power_page's
  CLOSE_RULE is the number's one definition here) and fails the card's close: the helper exits 71, emfdtd
  prints no card-closed line, and a farm worker stands the card down as a lost card with R7's advice.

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

import collections
import contextlib
import json
import math
import os
import statistics
import struct
import time

from . import iokit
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
# The guard refused the card before it was opened (R0, R4 at the open): emfdtd then says what to set up, not
# to switch the enclosure off (the card was never opened).
FLAG_BEFORE_OPEN = 0x8
# With FLAG_BEFORE_OPEN: the card's sensor switch is card_power_page (an Ada or Ampere card, where the page is
# allowed); without it, card_temp_control (a GB20x card: there the page needs bus_master_off_at_exit too and
# is not yet proven on a card, so the hint stays the control until an attended session passes).
FLAG_PAGE_HINT = 0x10
# With FLAG_BEFORE_OPEN and rule R0: the data file failed its validation ("fix data/card_guard.json"), or none
# was given ("reinstall emfdtd"); neither: the card's model has no entry. emfdtd's last line, the one a farm
# keeps, says the real cause.
FLAG_R0_FIX_DATA, FLAG_R0_REINSTALL = 0x20, 0x40
# With FLAG_R0_FIX_DATA: the file to fix is the TEST data file emfdtd passed (--guard-test-data), not the
# installed one: it failed its validation or is looser than the installed file in a value (the 2026-12-30
# review).
FLAG_R0_TEST_DATA = 0x80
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
UNWATCHED_LINE = "card guard: OFF (guard_unwatched): this card's power and temperature were not watched"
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
    "temp_control_drain_s",
    "page_control_timeout_s",
    "collapse_window_samples",
    "power_plausible_factor",
    "limit_clamp_factor",
    "temperature_plausible_c",
)


def _number(lo=None, hi=None, lo_open=False, integer=False):
    """A check for a finite number (not a bool) within [lo, hi] (lo excluded with `lo_open`; an integer with
    `integer`); returns the reason it fails, or None."""

    def check(v):
        """Why `v` is not such a number, or None."""
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return "must be a number"
        if integer and v != int(v):
            return "must be a whole number"
        if lo is not None and (v <= lo if lo_open else v < lo):
            return f"must be {'above' if lo_open else 'at least'} {lo:g}"
        if hi is not None and v > hi:
            return f"must be at most {hi:g}"
        return None

    return check


def _names(allowed):
    """A check for a non-empty list of names, each one of `allowed`; returns the reason it fails, or None."""

    def check(v):
        """Why `v` is not such a list, or None."""
        if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
            return "must be a non-empty list of names"
        unknown = [x for x in v if x not in allowed]
        return f"names {', '.join(unknown)}, not one of {', '.join(sorted(allowed))}" if unknown else None

    return check


def _range_pair(v):
    """Why `v` is not [low, high] with low < high (degC), or None."""
    ok = isinstance(v, list) and len(v) == 2 and all(_number()(x) is None for x in v) and v[0] < v[1]
    return None if ok else "must be [low, high] with low below high"


# Every rule value's type and range (load_data): a value outside them refuses the card before it opens (R0),
# so a bad file never turns the guard off at run time (the 2026-12-29 review). The bounds are sanity limits,
# wider than any sensible setting.
RULE_CHECKS = {
    "sample_period_s": _number(0, 60, lo_open=True),
    "power_over_limit_factor": _number(1, 3),
    "power_over_limit_samples": _number(1, 60, integer=True),
    "temperature_warn_below_max_c": _number(0, 50),
    "thermal_cut_stop_s": _number(0, 3600, lo_open=True),
    "thermal_cut_reasons": _names(set(PP.THROTTLE_REASONS.values())),
    "stale_stop_s": _number(0, 600, lo_open=True),
    "first_sample_wait_s": _number(0, 600, lo_open=True),
    "required_sections": _names(set(PP.SECTIONS)),
    "collapse_fraction": _number(0, 1, lo_open=True),
    "collapse_s": _number(0, 3600, lo_open=True),
    "collapse_baseline_samples": _number(1, 100000, integer=True),
    "stop_grace_s": _number(0, 600, lo_open=True),
    "temp_control_timeout_s": _number(0, 30, lo_open=True),
    "temp_control_drain_s": _number(0, 30, lo_open=True),
    "page_control_timeout_s": _number(0, 30, lo_open=True),
    "collapse_window_samples": _number(1, 100000, integer=True),
    "power_plausible_factor": _number(1, 10),
    "limit_clamp_factor": _number(1, 3),
    "temperature_plausible_c": _range_pair,
}
CARD_CHECKS = {"board_power_w": _number(0, 2000, lo_open=True), "max_gpu_temp_c": _number(40, 130)}
# How a TEST data file's value may differ from the installed one's (looser_problem): the direction in which
# the guard stops sooner, or watches more. A TEST file is for forcing a STOP in an attended session, so it may
# only tighten; the 2026-12-30 review showed a copy that raised a card's rating to 2000 W and left R4 watching
# the P-state only. Every RULE_NAMES value has one (a scenario checks it, and a rule without one is refused).
TEST_DIRECTIONS = {
    "sample_period_s": "at most",  # samples at least as often
    "power_over_limit_factor": "at most",  # R1 at a lower power
    "power_over_limit_samples": "at most",  # R1 after fewer readings
    "temperature_warn_below_max_c": "at least",  # R2 warns earlier (a wider margin below the maximum)
    "thermal_cut_stop_s": "at most",  # R3 stops sooner
    "thermal_cut_reasons": "superset",  # R3 counts every reason the installed file counts
    "stale_stop_s": "at most",  # R4 stops sooner
    "first_sample_wait_s": "at most",  # the open refuses sooner for want of readings
    "required_sections": "superset",  # R4 needs every section the installed file needs
    "collapse_fraction": "at least",  # R5 warns at a smaller fall
    "collapse_s": "at most",  # R5 warns sooner
    "collapse_baseline_samples": "at most",  # R5 judges from fewer samples, so sooner
    "stop_grace_s": "at most",  # the helper refuses STEPs sooner after a STOP
    "temp_control_timeout_s": "at most",  # a silent temperature control counts as no reading sooner
    # equal: a shorter drain lets a late reply land in a later control, a longer one delays the samples
    "temp_control_drain_s": "equal",
    "page_control_timeout_s": "at most",  # a silent GSP fails the page's stop (R7) sooner
    # equal: the window bounds memory and sets R5's median; neither way is plainly tighter
    "collapse_window_samples": "equal",
    "power_plausible_factor": "at most",  # fewer readings taken as plausible (the rest are no reading: R4)
    "limit_clamp_factor": "at most",  # a live power limit is clamped lower
    "temperature_plausible_c": "inside",  # the plausible range within the installed one
}
assert set(TEST_DIRECTIONS) == set(RULE_NAMES), "every rule value needs a TEST direction"
# A card's figures in a TEST file: at most the installed ones (R1 and R2 at a lower power and temperature).
TEST_CARD_DIRECTIONS = {"board_power_w": "at most", "max_gpu_temp_c": "at most"}
SCRIPTED_SECTIONS = ("avg_power", "temperature_gpu", "pstate")  # what the test hook's fake page writes


class GuardDataError(ValueError):
    """The guard's data file is missing a rule value or a card's figure, or is not JSON."""


class Alarm:
    """One alarm: `rule` (0..6), `action` (WARN or STOP; R6 is never one), the readings behind it (`watts`,
    `degc`: floats, None when not read) and `text` (one line for people)."""

    def __init__(self, rule, action, watts=None, degc=None, text=""):
        """Keeps the fields (`temperature_only` is set by the guard that raises it; `before_open` by a refusal
        before the card is opened)."""
        self.rule, self.action, self.watts, self.degc, self.text = rule, action, watts, degc, text
        self.temperature_only = False
        self.before_open = False
        self.page_hint = False
        self.cause_flags = 0  # FLAG_R0_FIX_DATA or FLAG_R0_REINSTALL for an R0 refusal with that cause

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
        flags |= FLAG_BEFORE_OPEN if self.before_open else 0
        flags |= FLAG_PAGE_HINT if self.page_hint else 0
        flags |= self.cause_flags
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


def _shape_problem(data):
    """Why the parsed data file `data` is not shaped as data/card_guard.json is, or None: an object whose
    "rules" and "cards" are objects, every card an object, and every card figure CARD_CHECKS names an object
    (a list, a string or a number in any of those places would otherwise raise AttributeError or TypeError,
    the 2026-12-30 re-review)."""
    if not isinstance(data, dict):
        return f"is a JSON {type(data).__name__}, not an object"
    for part in ("rules", "cards"):
        if not isinstance(data.get(part), dict):
            return f'has no "{part}" object'
    for key, card in data["cards"].items():
        if not isinstance(card, dict):
            return f"card {key} is not an object"
        for field in CARD_CHECKS:
            if not isinstance(card.get(field), dict):
                return f"card {key} {field} is not an object with a value"
    return None


def load_data(path):
    """The data file as a dict, checked: shaped as the project's (_shape_problem), every RULE_NAMES value
    present and of its type and range (RULE_CHECKS), each card's board_power_w and max_gpu_temp_c a number in
    range (CARD_CHECKS). Raises GuardDataError naming the value (also for a file that cannot be read or
    parsed, or of the wrong shape), never another error."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise GuardDataError(f"the card guard data {path} could not be read ({type(e).__name__}: {e})") from e
    why = _shape_problem(data)
    if why:
        raise GuardDataError(f"the card guard data {path} {why}")
    given = data["rules"]
    missing = [n for n in RULE_NAMES if not isinstance(given.get(n), dict) or "value" not in given[n]]
    if missing:
        raise GuardDataError(f"the card guard data {path} lacks the rule values {', '.join(missing)}")
    for name, check in RULE_CHECKS.items():
        why = check(given[name]["value"])
        if why:
            raise GuardDataError(
                f"the card guard data {path}: rule {name} {why} (it is {given[name]['value']!r})"
            )
    window = given["collapse_window_samples"]["value"]
    if window < given["collapse_baseline_samples"]["value"]:
        raise GuardDataError(
            f"the card guard data {path}: rule collapse_window_samples is below the baseline"
        )
    for key, card in data["cards"].items():
        for field, check in CARD_CHECKS.items():
            value = card[field].get("value")
            why = "is missing" if value is None else check(value)
            if why:
                raise GuardDataError(f"the card guard data {path}: card {key} {field} {why}")
    return data


def rules(data):
    """{rule name: value} from a loaded data file."""
    return {n: data["rules"][n]["value"] for n in RULE_NAMES}


def _no_looser(direction, test, installed):
    """Whether the TEST value `test` is no looser than `installed` in `direction` (TEST_DIRECTIONS' words);
    both values have passed load_data's checks."""
    if direction == "at most":
        return test <= installed
    if direction == "at least":
        return test >= installed
    if direction == "equal":
        return test == installed
    if direction == "superset":
        return set(test) >= set(installed)
    if direction == "inside":
        return installed[0] <= test[0] and test[1] <= installed[1]
    raise ValueError(f"unknown direction {direction!r}")


def _kind(value):
    """The JSON kind of a parsed value: "object", "array", "string", "number", "boolean" or "null"."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    kinds = {dict: "object", list: "array", str: "string", type(None): "null"}
    return kinds.get(type(value), type(value).__name__)


def _fields_problem(where, installed, test):
    """Why the dict `test` does not have exactly the fields of `installed` at `where`, each of the same JSON
    kind, or None (also when it is not an object)."""
    if not isinstance(test, dict) or not isinstance(installed, dict):
        return f"{where} is not shaped as in the installed file"
    extra, missing = sorted(set(test) - set(installed)), sorted(set(installed) - set(test))
    if extra:
        return f"{where} has fields the installed file does not ({', '.join(map(str, extra))})"
    if missing:
        return f"{where} lacks fields of the installed file ({', '.join(map(str, missing))})"
    for key, value in installed.items():
        if _kind(test[key]) != _kind(value):
            return f"{where} {key} is a JSON {_kind(test[key])} where the installed file has a {_kind(value)}"
    return None


def _structure_problem(installed, test):
    """Why the TEST data dict `test` is not shaped exactly as `installed` (the same fields at every level, the
    same schema, the same cards), or None. A field the installed file lacks is refused, never ignored."""
    why = _fields_problem("the file", installed, test)
    if why or test.get("schema") != installed.get("schema"):
        return why or f"its schema {test.get('schema')!r} is not the installed {installed.get('schema')!r}"
    why = _fields_problem("its rules", installed["rules"], test["rules"])
    for name, entry in installed["rules"].items():
        if why is None and isinstance(entry, dict):
            why = _fields_problem(f"rule {name}", entry, test["rules"][name])
    why = why or _fields_problem("its cards", installed["cards"], test["cards"])
    for key, card in installed["cards"].items():
        why = why or _fields_problem(f"card {key}", card, test["cards"][key])
        for field, figure in card.items():
            if why is None and isinstance(figure, dict):
                why = _fields_problem(f"card {key} {field}", figure, test["cards"][key][field])
    return why


def looser_problem(installed, test):
    """Why the loaded TEST data `test` is looser than the loaded installed data `installed` anywhere, or None:
    exactly the installed fields and cards (_structure_problem), every rule value no looser in its
    TEST_DIRECTIONS direction, every card figure at most the installed one."""
    why = _structure_problem(installed, test)
    if why:
        return why
    for name, entry in test["rules"].items():
        if not isinstance(entry, dict):
            continue  # the rules' status text
        direction = TEST_DIRECTIONS.get(name)
        if direction is None:
            return f"rule {name} has no TEST direction (only the guard's own rule values may differ)"
        mine, theirs = entry["value"], installed["rules"][name]["value"]
        if not _no_looser(direction, mine, theirs):
            return (
                f"rule {name} is {mine!r}, looser than the installed {theirs!r} (it must be {direction} that)"
            )
    for key, card in test["cards"].items():
        for field, direction in TEST_CARD_DIRECTIONS.items():
            mine, theirs = card[field]["value"], installed["cards"][key][field]["value"]
            if not _no_looser(direction, mine, theirs):
                return (
                    f"card {key} {field} is {mine!r}, above the installed {theirs!r} "
                    f"(it must be {direction} that)"
                )
    return None


def refusal(rule, text, todo="", page_hint=False, cause_flags=0):
    """A GuardRefusal by `rule` before the card is opened (its words carry FLAG_BEFORE_OPEN): the message is
    "<todo>: the card guard refused this card before opening it (R<rule>): <text>", what to do first, since a
    farm keeps only a failed job's last 200 characters."""
    head = f"{todo}: " if todo else ""
    alarm = Alarm(
        rule, STOP, text=f"{head}the card guard refused this card before opening it (R{rule}): {text}"
    )
    alarm.before_open, alarm.page_hint, alarm.cause_flags = True, page_hint, cause_flags
    return GuardRefusal(alarm)


def is_blackwell(pci):
    """Whether the card model `pci` ("10de:2c05") is a GB20x card (iokit.BLACKWELL)."""
    try:
        return iokit.matches(int(str(pci).split(":")[-1], 16), iokit.BLACKWELL)
    except ValueError:
        return False


def sensor_switch(pci):
    """The sensor switch to set up for the card model `pci`: card_temp_control on a GB20x card (there the page
    needs bus_master_off_at_exit with the resident GSP and is not yet proven on a card), card_power_page on
    any other (Ada: the full guard, power and temperature)."""
    return "card_temp_control" if is_blackwell(pci) else "card_power_page"


def card_figures(data, pci, path="data/card_guard.json"):
    """(board power W, maximum GPU temperature degC) of the card model `pci` ("10de:2c05"); raises
    GuardRefusal (R0) naming the data file `path` when it has no entry for it."""
    card = (data.get("cards") or {}).get(str(pci).lower())
    if card is None:
        raise refusal(
            0,
            f"{path} has no entry for {pci} (its board power and maximum temperature from "
            "NVIDIA's spec page, each with its source)",
            todo=f"add {pci} to {path}",
        )
    return float(card["board_power_w"]["value"]), float(card["max_gpu_temp_c"]["value"])


def load_test_data(installed, data_path, test_path, environ=None):
    """The TEST data file `test_path` loaded, checked like the installed file (load_data) and no looser than
    the loaded `installed` (from `data_path`) anywhere (looser_problem); honoured only with
    EMFDTD_TINYGPU_TESTING=1 in `environ` (default os.environ), so a stray argument never loosens or replaces
    the installed limits. Raises GuardRefusal (R0, FLAG_R0_FIX_DATA | FLAG_R0_TEST_DATA) naming the TEST
    file."""
    env = os.environ if environ is None else environ
    cause = FLAG_R0_FIX_DATA | FLAG_R0_TEST_DATA
    todo = f"fix the TEST data file {test_path}"
    if env.get("EMFDTD_TINYGPU_TESTING") != "1":
        raise refusal(
            0,
            f"the TEST data file {test_path} is honoured only with EMFDTD_TINYGPU_TESTING=1",
            todo=f"drop the TEST data file {test_path}",
            cause_flags=cause,
        )
    try:
        test = load_data(test_path)
    except GuardDataError as e:
        raise refusal(0, f"the TEST data file: {e}", todo=todo, cause_flags=cause) from e
    why = looser_problem(installed, test)
    if why:
        raise refusal(
            0,
            f"the TEST data file {test_path}: {why}; a TEST file may only tighten the installed {data_path}",
            todo=todo,
            cause_flags=cause,
        )
    return test


def arm(flags, pci, data_path, say=None, test_path=None, environ=None):
    """Before a card is opened: whether the guard watches it, and through what. Returns (data, board W, max
    degC, source) when the card's record has a sensor source on: "page" for card_power_page (power,
    temperature, clock cuts), else "control" for card_temp_control (temperature only); None when the record
    says guard_unwatched (logged: the person said the card has no sensors). With `test_path` (emfdtd's
    --guard-test-data) the data are the TEST file's, used only when it is no looser than the installed
    `data_path` in every value (load_test_data, with `environ`; logged). Raises GuardRefusal: R0 when no data
    file is given, a file fails its checks, the TEST file is looser or it has no entry for `pci` (a card is
    never run silently unwatched), R4 when the record has no sensor source and no opt-in (no readings: the run
    does not start). guard_unwatched with a sensor source is refused earlier, by overrides.install."""
    flags = flags or {}
    say = say or (lambda text: None)
    page, control = bool(flags.get("card_power_page")), bool(flags.get("card_temp_control"))
    if flags.get(UNWATCHED) and not (page or control):
        say("card guard: OFF for this card (guard_unwatched: no power or temperature readings)")
        return None
    if not (page or control):
        switch = sensor_switch(pci)
        why = (
            "card_temp_control, temperature only: the power page on this card's resident GSP needs "
            "bus_master_off_at_exit and is not yet proven on a card"
            if switch == "card_temp_control"
            else "card_power_page, the full guard: power and temperature"
        )
        raise refusal(
            4,
            f"its record has no power or temperature sensor switch ({why}); only for a card with no sensors "
            "at all, --override guard_unwatched=on is the last resort",
            todo=f"scripts/tinygpu/setup.sh --card UUID --override {switch}=on, then run again",
            page_hint=switch == "card_power_page",
        )
    if data_path is None:
        raise refusal(
            0,
            "no card guard data was given (emfdtd passes --guard-data)",
            todo="reinstall emfdtd",
            cause_flags=FLAG_R0_REINSTALL,
        )
    try:
        data = load_data(data_path)
    except GuardDataError as e:
        raise refusal(0, str(e), todo=f"fix {data_path}", cause_flags=FLAG_R0_FIX_DATA) from e
    if test_path is not None:
        data = load_test_data(data, data_path, test_path, environ)
        say(
            f"card guard: TEST data file {test_path} is used: no looser than the installed {data_path} "
            "in any value"
        )
    watts, degc = card_figures(data, pci, data_path)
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
        raw_say = say or (lambda text: None)

        def safe_say(text):
            """The log, never raising: a closed stderr (EPIPE), a full disk or any other failure of the log
            must not lose an alarm."""
            with contextlib.suppress(Exception):
                raw_say(text)

        self.say = safe_say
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
        self.stepping_powers = collections.deque(maxlen=int(self.r["collapse_window_samples"]))
        self.running = False  # the server accepted INIT: R4 is judged on every sample from now on
        self.said = set()  # the one-time log lines already written (an implausible reading, a clamped limit)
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
        `stepping`: the request was a STEP (R5 is judged only then; R4 then and on every sample once the run
        has started, `running`). Returns the sample's record, or None when it was not time."""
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
            reading, stamps = self._plausible(reading, stamps, stepping)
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

    def _say_once(self, key, text):
        """Logs `text` the first time `key` is said in this run."""
        if key not in self.said:
            self.said.add(key)
            self.say(text)

    def _plausible(self, reading, stamps, stepping):
        """(reading, stamps) with every reading that cannot be right left out, its section's timestamp too, so
        it never counts as fresh and R4 decides: a temperature outside temperature_plausible_c, a power below
        0 or above the card's rating times power_plausible_factor, and exactly 0 W while the solver steps (an
        idle open card draws about 25 W, docs/tinygpu.md "Card sensors"). Each kind is logged once."""
        lo, hi = self.r["temperature_plausible_c"]
        top = self.rated_w * float(self.r["power_plausible_factor"])
        reading, stamps = dict(reading), dict(stamps)
        checks = (
            ("temperature_c", "temperature_gpu", lambda v: lo <= v <= hi, f"outside {lo:g}..{hi:g} degC"),
            (
                "power_w",
                "avg_power",
                lambda v: 0 < v <= top if stepping else 0 <= v <= top,
                f"0 or above {top:g} W",
            ),
            ("inst_power_w", "inst_power", lambda v: 0 <= v <= top * 2, f"above {2 * top:g} W"),
        )
        for key, section, ok, bound in checks:
            if key in reading and not ok(float(reading[key])):
                self._say_once(
                    key,
                    f"card guard: an implausible {key} reading ({reading[key]}; {bound}) is not taken as one",
                )
                del reading[key]
                stamps.pop(section, None)
        return reading, stamps

    def _unjudged(self, now, stepping):
        """After a sample the guard itself could not judge (a bug in a rule, a reading of an odd type): an R4
        STOP once no sample has been judged for stale_stop_s while the solver steps, so a broken guard never
        leaves the card unwatched."""
        if (stepping or self.running) and now - self.judged_at >= float(self.r["stale_stop_s"]):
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
        cap = self.rated_w * float(self.r["limit_clamp_factor"])
        limit, source = (live, "page") if live else (self.rated_w, "data")
        if live and live > cap:  # a live limit far above the rating would switch R1 off
            limit, source = cap, "clamped"
            self._say_once(
                "limit", f"card guard: the card's live power limit {live:g} W is clamped to {cap:g} W"
            )
        record["limit_w"] = _round(limit)
        record["limit_source"] = source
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
        if stepping or self.running:
            self._r4(now)
        if stepping and power is not None:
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
        """R4: a required section whose timestamp has not moved for stale_stop_s, or that has never been fresh
        for that long since the guard started (the run's start waits for the first readings itself)."""
        for section in self.required:
            seen = self.fresh_at.get(section, self.started)  # never fresh: counted from the guard's start
            if now - seen >= float(self.r["stale_stop_s"]):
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
        # queued first, logged after: a log or file that fails must never lose the alarm (the review's probe:
        # a STOP recorded but never delivered when stderr raised)
        self.alarms.append(alarm)
        if alarm.action == STOP:
            self.stop = alarm
        if deliver:
            self.pending.append(alarm)
        self.say(alarm.text)
        with contextlib.suppress(Exception):  # the stream and trace are records, never the verdict
            line = {"rule": f"R{alarm.rule}", "action": ACTION_NAMES[alarm.action]}
            line.update(watts_x10=alarm.watts_x10, degc_x10=alarm.degc_x10)
            now = self.clock()
            self._write({"t_s": _round(now - self.started), "unix_s": round(self.wall(), 3), "alarm": line})
            T.phase("card_alarm", **line)
        return alarm

    def force_stop(self, rule, text):
        """A STOP the server raises itself (the guard's sampling raised during a run: never only a log line).
        Never raises."""
        with contextlib.suppress(Exception):
            self._raise(Alarm(rule, STOP, text=f"card guard: STOP (R{rule}): {text}; {ENCLOSURE}"))

    def pending_stop(self):
        """The undelivered STOP as integers for the SENSORS reply ({action, rule, flags, watts_x10, degc_x10};
        its delivery, so it counts as delivered), or None when no STOP waits: a STOP found after the run's
        last STEP still reaches emfdtd."""
        stops = [a for a in self.pending if a.action == STOP]
        if not stops:
            return None
        self.pending.remove(stops[0])
        if self.stop_delivered_at is None:
            self.stop_delivered_at = self.clock()
        w = decode(stops[0].words())
        return {k: w[k] for k in ("action", "rule", "flags", "watts_x10", "degc_x10")}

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
