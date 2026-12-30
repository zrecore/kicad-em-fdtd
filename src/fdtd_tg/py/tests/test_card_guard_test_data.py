"""Steps for card_guard_test_data.feature: the card guard's TEST data file is used only when it is no
looser than the installed data/card_guard.json in every value (guard.arm with test_path). Copies of the
project's data file in the scenario's tmp folder; no card is opened."""

import copy
import json
import pathlib

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import guard as G

scenarios("features/card_guard_test_data.feature")

DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"


@pytest.fixture
def st(tmp_path, monkeypatch):
    """The scenario's state: the log, the tmp folder and the TEST copy (a deep copy of the installed file,
    written when armed); EMFDTD_TINYGPU_TESTING=1 unless a scenario removes it."""
    monkeypatch.setenv("EMFDTD_TINYGPU_TESTING", "1")
    raw = json.loads(DATA.read_text())
    return {"log": [], "tmp": tmp_path, "installed": DATA, "test": copy.deepcopy(raw), "mp": monkeypatch}


@given(parsers.parse('a card record with card_power_page on for the PCI device "{pci}"'))
def _g_record(st, pci):
    """A record whose power page is on (the full guard)."""
    st["flags"], st["pci"] = {"card_power_page": True}, pci


@given(parsers.parse("a TEST copy of the installed data file whose rule {rule} is {value}"))
@given(parsers.parse("the TEST copy's rule {rule} is {value}"))
def _g_rule(st, rule, value):
    """One rule value of the TEST copy replaced (JSON)."""
    st["test"]["rules"][rule]["value"] = json.loads(value)


@given(parsers.parse('a TEST copy of the installed data file whose card "{card}" has {field} {value:g}'))
def _g_card(st, card, field, value):
    """One card figure of the TEST copy replaced."""
    st["test"]["cards"][card][field]["value"] = value


def _change(raw, change):
    """Applies one named structural change to the data dict `raw`."""
    if change == "a card the installed file lacks":
        raw["cards"]["10de:ffff"] = copy.deepcopy(raw["cards"]["10de:2803"])
    elif change == "the RTX 5070 Ti's entry removed":
        del raw["cards"]["10de:2c05"]
    elif change == "an unknown top-level field":
        raw["extra_field"] = 1
    elif change == "an unknown rule":
        raw["rules"]["new_rule"] = {"value": 1, "source": "a test", "provisional": True}
    elif change == "an unknown field in a rule entry":
        raw["rules"]["stale_stop_s"]["override"] = True
    elif change == "an unknown field in a card entry":
        raw["cards"]["10de:2803"]["boost"] = {"value": 1}
    elif change == "an unknown field in a card figure":
        raw["cards"]["10de:2803"]["board_power_w"]["scale"] = 10
    elif change == "another schema number":
        raw["schema"] = raw["schema"] + 1
    elif change == "every value of the review's loose example":
        for card in raw["cards"].values():  # the reviewer's file (2026-12-30): looser everywhere at once
            card["board_power_w"]["value"], card["max_gpu_temp_c"]["value"] = 2000, 130
        loose = {
            "stale_stop_s": 600,
            "stop_grace_s": 600,
            "power_over_limit_factor": 3,
            "power_over_limit_samples": 60,
            "sample_period_s": 60,
            "temperature_plausible_c": [-1e9, 1e9],
            "required_sections": ["pstate"],
        }
        for name, value in loose.items():
            raw["rules"][name]["value"] = value
    elif change != "unchanged":
        raise AssertionError(change)


@given(parsers.parse("a TEST copy of the installed data file with {change}"))
def _g_change(st, change):
    """The TEST copy with one named change."""
    _change(st["test"], change)


@given("a TEST copy of the installed data file unchanged")
def _g_same(st):
    """The TEST copy equal to the installed file."""


@given(parsers.parse("a broken installed data file whose rule {rule} is {value}"))
def _g_broken_installed(st, rule, value):
    """An installed file (a copy in tmp) with one rule value replaced; the TEST copy stays valid."""
    raw = json.loads(DATA.read_text())
    raw["rules"][rule]["value"] = json.loads(value)
    st["installed"] = st["tmp"] / "installed_card_guard.json"
    st["installed"].write_text(json.dumps(raw))


def _arm(st):
    """guard.arm with the installed file and the TEST copy (written to tmp); keeps the result or the
    refusal."""
    st["test_path"] = st["tmp"] / "test_card_guard.json"
    st["test_path"].write_text(json.dumps(st["test"]))
    try:
        st["armed"] = G.arm(
            st["flags"], st["pci"], st["installed"], say=st["log"].append, test_path=st["test_path"]
        )
        st["refusal"] = None
    except G.GuardRefusal as e:
        st["armed"], st["refusal"] = None, e


@when("the guard is armed with the installed data file and that TEST copy")
@when("the guard is armed with the broken installed file and that TEST copy")
def _w_arm(st):
    """Armed with both files."""
    _arm(st)


@when("the guard is armed with the installed data file and that TEST copy without EMFDTD_TINYGPU_TESTING=1")
def _w_arm_untested(st):
    """Armed with both files, the testing variable removed."""
    st["mp"].delenv("EMFDTD_TINYGPU_TESTING", raising=False)
    _arm(st)


@then(parsers.parse('the arming refuses by rule R0 naming "{text}" and the TEST copy'))
def _t_refused_test(st, text):
    """R0 before the card opens; the message names `text` and the TEST copy's path."""
    e = st["refusal"]
    assert e is not None and e.alarm.rule == 0 and e.alarm.before_open, (e, st["armed"])
    assert text in str(e) and str(st["test_path"]) in str(e), str(e)


@then("the arming refuses by rule R0 naming the broken installed file")
def _t_refused_installed(st):
    """R0 naming the installed file's path, not the TEST copy's."""
    e = st["refusal"]
    assert e is not None and e.alarm.rule == 0, (e, st["armed"])
    assert str(st["installed"]) in str(e) and str(st["test_path"]) not in str(e), str(e)


@then("the refusal's words say the TEST data file is the one to fix")
def _t_words_test(st):
    """FLAG_R0_FIX_DATA with FLAG_R0_TEST_DATA, so emfdtd names the TEST file."""
    w = G.decode(st["refusal"].alarm.words())
    assert w["flags"] & G.FLAG_R0_FIX_DATA and w["flags"] & G.FLAG_R0_TEST_DATA, w


@then("the refusal's words say the installed data file is the one to fix")
def _t_words_installed(st):
    """FLAG_R0_FIX_DATA without FLAG_R0_TEST_DATA."""
    w = G.decode(st["refusal"].alarm.words())
    assert w["flags"] & G.FLAG_R0_FIX_DATA and not w["flags"] & G.FLAG_R0_TEST_DATA, w


@then(
    parsers.parse(
        "the guard is armed with the card's maximum {degc:g} degC and the TEST copy's {rule} {value:g}"
    )
)
def _t_armed_tighter(st, degc, rule, value):
    """Armed from the TEST copy: its figures and its rule values."""
    assert st["refusal"] is None and st["armed"] is not None, st["refusal"]
    data, _watts, got, _kind = st["armed"]
    assert got == degc and G.rules(data)[rule] == value, (got, G.rules(data)[rule])


@then(parsers.parse("the guard is armed with the card's maximum {degc:g} degC"))
def _t_armed(st, degc):
    """Armed, with that maximum."""
    assert st["refusal"] is None and st["armed"] is not None, st["refusal"]
    assert st["armed"][2] == degc, st["armed"]


@then("the helper logged that the TEST data file is used, no looser than the installed one")
def _t_logged(st):
    """One line naming both files."""
    lines = [x for x in st["log"] if "TEST data file" in x]
    assert lines and str(st["test_path"]) in lines[0] and str(st["installed"]) in lines[0], st["log"]
    assert "no looser" in lines[0], lines


@given("the guard module")
def _g_module():
    """Nothing to set up."""


@then("its TEST directions name exactly the rule values the data file must hold")
def _t_directions():
    """TEST_DIRECTIONS has one entry per RULE_NAMES value and each direction is a known one."""
    assert set(G.TEST_DIRECTIONS) == set(G.RULE_NAMES), set(G.TEST_DIRECTIONS) ^ set(G.RULE_NAMES)
    assert set(G.TEST_DIRECTIONS.values()) <= {"at most", "at least", "equal", "superset", "inside"}
