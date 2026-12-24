"""Steps for farm_fixed_lines.feature: a job's fixed grid lines travel as numbers and the worker writes them
to a file it names inside the job folder (the solver's --fixed-lines, an experiment option)."""

import argparse
import json
import math

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, jobs, policy

scenarios("features/farm_fixed_lines.feature")

LIST_SETTINGS = """\
profile                        essential  wifi  [Band] The kind of radio
decay_threshold                advanced  0.001  [Run] stop at
"""

# Lines a mm round trip would change in the last bits (0.1 + 0.2 style): the file must carry them exactly.
X_M = [0.0431, 0.04310000000000001, 0.0433 + 1e-17, 0.04412345678901234, 0.0715]
Y_M = [0.1185, 0.11873, 0.1229999999999999, 0.133]
BOX_MM = [43.0, 118.5, 71.5, 133.0]


@pytest.fixture
def ctx():
    """Per-scenario state: the limits, the parsed settings tiers and what each step makes."""
    return {"limits": dict(policy.DEFAULT_LIMITS)}


@given("the solver's settings with tiers")
def _tiers(ctx):
    """The settings the validator checks a job's `sets` against."""
    ctx["tiers"] = jobs.parse_list_settings(LIST_SETTINGS)


def _box(unit="m"):
    """One fixed-lines box in metres (as --grid-lines-out writes) or in millimetres."""
    if unit == "m":
        return {"box_mm": list(BOX_MM), "x_m": list(X_M), "y_m": list(Y_M)}
    return {"box_mm": list(BOX_MM), "x_mm": [43.1, 50.25, 71.4], "y_mm": [118.6, 125.0, 132.9]}


def _validate(ctx, spec):
    """Validates `spec` against the scenario's tiers and limits and keeps the result."""
    ctx["spec"] = spec
    ctx["job"] = jobs.validate(spec, ctx["tiers"], ctx["limits"])


@when("the job has one fixed-lines box with lines in metres")
def _metres(ctx):
    """A normal job carrying one box in exact metres."""
    _validate(ctx, {"profile": "bluetooth", "sets": {"decay_threshold": 0.001}, "fixed_lines": [_box("m")]})


@when("the job has one fixed-lines box with lines in millimetres")
def _millimetres(ctx):
    """A normal job carrying one box in millimetres."""
    _validate(ctx, {"profile": "bluetooth", "fixed_lines": [_box("mm")]})


@when("the job is a dry run with one fixed-lines box")
def _dry(ctx):
    """A dry-run job (CPU slot) carrying one box."""
    _validate(ctx, {"profile": "bluetooth", "cpu": True, "dry_run": True, "fixed_lines": [_box("m")]})


@when("the job has no fixed lines")
def _none(ctx):
    """A job without the field: the command line must be what it always was."""
    _validate(ctx, {"profile": "bluetooth", "sets": {"decay_threshold": 0.001}})


@when("the argv is built for a GPU in a fresh job folder")
def _argv(ctx, tmp_path):
    """The worker's command line for a GPU device, the project folder a new empty one."""
    ctx["folder"] = tmp_path / "run"
    ctx["folder"].mkdir()
    ctx["argv"] = jobs.build_argv("emfdtd", tmp_path / "in.json", ctx["job"], ctx["folder"], "99cbe8b6")


@when("the dry-run argv is built in a fresh job folder")
def _dry_argv(ctx, tmp_path):
    """The worker's dry-run command line, the project folder a new empty one."""
    ctx["folder"] = tmp_path / "run"
    ctx["folder"].mkdir()
    ctx["argv"] = jobs.build_dry_run_argv("emfdtd", tmp_path / "in.json", ctx["job"], ctx["folder"])


@then(parsers.parse('the argv has "{flag}" once, followed by a file inside the job folder'))
def _has_flag(ctx, flag):
    """Exactly one --fixed-lines, and its value a file the worker wrote inside the project folder."""
    argv = [str(a) for a in ctx["argv"]]
    assert argv.count(flag) == 1
    path = argv[argv.index(flag) + 1]
    assert path.startswith(str(ctx["folder"]) + "/") or path.startswith(str(ctx["folder"]) + "\\")
    ctx["file"] = path
    with open(path, encoding="utf-8") as f:
        ctx["written"] = json.load(f)


@then("that file holds the box and every line exactly as given")
def _exact(ctx):
    """The file's numbers equal the job's to the bit (json.dumps round-trips every double)."""
    if "written" not in ctx:
        _has_flag(ctx, "--fixed-lines")
    assert ctx["written"] == ctx["spec"]["fixed_lines"][0]
    for k, v in ctx["spec"]["fixed_lines"][0].items():
        assert [float(x).hex() for x in ctx["written"][k]] == [float(x).hex() for x in v]


@then(parsers.parse('the argv has no "{flag}"'))
def _no_flag(ctx, flag):
    """No --fixed-lines anywhere in the command line."""
    assert flag not in [str(a) for a in ctx["argv"]]


@then("the job folder holds no fixed-lines file")
def _no_file(ctx):
    """Nothing written to the project folder when the job has no fixed lines."""
    assert list(ctx["folder"].iterdir()) == []


BAD = {
    "not a list": {"box_mm": BOX_MM, "x_m": X_M, "y_m": Y_M},
    "a box that is not an object": ["43,118,71,133"],
    "a box with three corner numbers": [{"box_mm": [43, 118, 71], "x_m": X_M, "y_m": Y_M}],
    "a box whose x1 is not above x0": [{"box_mm": [71.5, 118.5, 43.0, 133.0], "x_m": X_M, "y_m": Y_M}],
    "a box with lines in both units": [{"box_mm": BOX_MM, "x_m": X_M, "x_mm": [43.1, 44.0], "y_m": Y_M}],
    "a box with no y lines": [{"box_mm": BOX_MM, "x_m": X_M}],
    "a box with one x line": [{"box_mm": BOX_MM, "x_m": [0.05], "y_m": Y_M}],
    "a box whose x lines do not increase": [{"box_mm": BOX_MM, "x_m": [0.05, 0.05, 0.06], "y_m": Y_M}],
    "a box with a line that is text": [{"box_mm": BOX_MM, "x_m": [0.05, "0.06"], "y_m": Y_M}],
    "a box with a line that is infinite": [{"box_mm": BOX_MM, "x_m": [0.05, math.inf], "y_m": Y_M}],
    "a box with an unknown key named path": [{"box_mm": BOX_MM, "x_m": X_M, "y_m": Y_M, "path": "/etc/x"}],
    "too many boxes": [_box("m")] * (jobs.MAX_FIXED_LINE_BOXES + 1),
    "a box with too many lines": [
        {"box_mm": BOX_MM, "x_m": [i * 1e-6 for i in range(jobs.MAX_FIXED_LINES + 1)], "y_m": Y_M}
    ],
}


@when(parsers.parse("the job has a fixed-lines field that is {bad}"))
def _bad(ctx, bad):
    """A job whose fixed_lines field is malformed in the named way."""
    ctx["spec"] = {"profile": "bluetooth", "fixed_lines": BAD[bad]}


@then("validation fails with a message naming fixed lines")
def _fails(ctx):
    """jobs.validate refuses it with a JobError that says it is about the fixed lines."""
    with pytest.raises(jobs.JobError) as e:
        jobs.validate(ctx["spec"], ctx["tiers"], ctx["limits"])
    assert "fixed lines" in str(e.value)


@given("a local fixed-lines file with lines in metres")
def _local_file(ctx, tmp_path):
    """A --fixed-lines file on the submitter's disk, as --grid-lines-out plus a box makes."""
    ctx["local"] = tmp_path / "lines.json"
    ctx["local"].write_text(json.dumps(_box("m")), encoding="utf-8")


@when("the submit spec is made with that file")
def _submit_spec(ctx):
    """emfdtd-farm submit's spec builder given --fixed-lines FILE (every other option at its default)."""
    args = argparse.Namespace(
        refine=[],
        profile=None,
        set=[],
        part=[],
        body=[],
        nets=None,
        ground_nets=None,
        fixed_lines=[ctx["local"]],
    )
    ctx["submitted"] = cli._spec(args)


@then("the spec's fixed lines equal the file's box and lines exactly")
def _spec_exact(ctx):
    """The spec carries the file's numbers, not its path, and they validate."""
    assert ctx["submitted"]["fixed_lines"] == [_box("m")]
    assert str(ctx["local"]) not in json.dumps(ctx["submitted"])
    jobs.validate(ctx["submitted"], ctx["tiers"], ctx["limits"])
