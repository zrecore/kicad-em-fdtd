"""Steps for farm_far_field_flag.feature: submit's --far-field, parsed as the real command line parses it."""

import shlex

import pytest
from pytest_bdd import parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, jobs

scenarios("features/farm_far_field_flag.feature")
LIMITS = {"max_steps": 10**9, "max_tier": "expert"}


@pytest.fixture
def ctx():
    """What one scenario parsed: the argparse result, the refusal (if any) and the job spec."""
    return {}


@when(parsers.parse('submit is given "{flags}"'))
def _given(ctx, flags):
    """Parse `submit SNAPSHOT FLAGS` with the farm's own parser, then check and build the spec as submit
    does."""
    args = cli._parser().parse_args(["submit", "board.json"] + shlex.split(flags))
    ctx["why"] = cli._far_field_problem(args)
    if not ctx["why"]:
        ctx["spec"] = cli._spec(args)


@then(parsers.parse('the job\'s settings have far_field_mode "{mode}" and no far_field_ghz'))
def _mode_only(ctx, mode):
    """Only the mode setting is set."""
    assert ctx["spec"]["sets"]["far_field_mode"] == mode
    assert "far_field_ghz" not in ctx["spec"]["sets"]


@then(parsers.parse('the job\'s settings have far_field_mode "{mode}" and far_field_ghz "{ghz}"'))
def _both(ctx, mode, ghz):
    """Both settings are set, the list as text (the solver parses it)."""
    assert ctx["spec"]["sets"]["far_field_mode"] == mode
    assert ctx["spec"]["sets"]["far_field_ghz"] == ghz


@then("the worker's command line sets far_field_mode=resonance")
def _argv(ctx):
    """The validated job reaches the solver as --set far_field_mode=resonance, beside --keep-fields."""
    argv = jobs.build_argv("emfdtd", "in.json", jobs.validate(ctx["spec"], None, LIMITS), "proj", "0")
    assert "far_field_mode=resonance" in argv and "--keep-fields" in argv


@then("submit refuses it because a far field needs --keep-fields")
def _needs_keep(ctx):
    """The solver's own rule, said before anything is sent."""
    assert "--keep-fields" in ctx["why"]


@then("submit refuses it because the far field is given twice")
def _twice(ctx):
    """Two answers to one question: neither is picked silently."""
    assert "far_field_mode" in ctx["why"] and "--far-field" in ctx["why"]
