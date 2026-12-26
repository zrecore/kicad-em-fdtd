"""Steps for features/farm_preflight.feature: the submitter's dry-run notes and --strict, the model's
fingerprint,
and the worker's check of the real run's grid against it."""

import io
import json
import stat
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, client, config, estimate, jobs, preflight, solver_rev

scenarios("features/farm_preflight.feature")

DATA = Path(__file__).parent / "data"
LIMITS = {"max_steps": 10**9, "max_tier": "expert"}


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    """A scratch folder and farm home per scenario."""
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "home"))
    return {"tmp": tmp_path}


def _dry(name):
    """The real solver's dry run of a test board (tests/data/README.md)."""
    return json.loads((DATA / f"preflight_{name}.dry.json").read_text())


# --- the strict findings, on real dry runs ------------------------------------------------------------------


@given("the real dry run of the board with planted faults")
def _faults(ctx):
    ctx["doc"] = _dry("board")


@given("the real dry run of the clean board")
def _clean(ctx):
    ctx["doc"] = _dry("clean")


@given("the real dry run of the board with an open part")
def _open_part(ctx):
    ctx["doc"] = _dry("open_part")


@given("the real dry run of the board with a cut-corner pad")
def _cut_pad(ctx):
    ctx["doc"] = _dry("cut_pad")


@given("the real dry run of the board with a port short of the copper")
def _gap_port(ctx):
    """The cut-pad board with its port a cell short of the copper at both ends."""
    ctx["doc"] = _dry("gap_port")


@then("the strict findings name a port that drives only its own gap")
def _gap_port_named(ctx):
    """The port none of whose strips reaches the copper is refused, named as such."""
    assert "a port that drives only its own gap" in {w for w, _ in ctx["found"]}, (ctx["found"], ctx["notes"])


@given("the real dry run of the board with copper across a part's whole gap")
def _shorted_part(ctx):
    """The cut-pad board with net B copper filling R1's gap up to pad 1."""
    ctx["doc"] = _dry("shorted_part")


@given("the real dry run of the board with an island of another net in a part's gap")
def _foreign_part(ctx):
    """The cut-pad board with an island of net C inside R1's gap."""
    ctx["doc"] = _dry("foreign_part")


@then("the strict findings name a part shorted in the model")
def _shorted_named(ctx):
    """The part whose gap copper joins both pads is refused, named as such."""
    assert "a part shorted in the model" in {w for w, _ in ctx["found"]}, (ctx["found"], ctx["notes"])


@then("the strict findings name a part or port touching another conductor in the model")
def _foreign_named(ctx):
    """The part with another conductor's copper in its gap is refused, named as such."""
    what = "a part or port touching another conductor in the model"
    assert what in {w for w, _ in ctx["found"]}, (ctx["found"], ctx["notes"])


@then("no other strict finding is named")
def _only_foreign(ctx):
    """The island board's only strict finding is the one it was made for."""
    only = {"a part or port touching another conductor in the model"}
    assert {w for w, _ in ctx["found"]} == only, ctx["found"]


@given("the real dry run of the clean board with the slab model")
def _slab_sheet(ctx):
    ctx["doc"] = _dry("slab_sheet")


@then("the strict findings name copper asked for as a slab that stays a sheet")
def _slab_named(ctx):
    """The slab request that fell back to sheet copper is refused, named as such."""
    assert "copper asked for as a slab that stays a sheet" in {w for w, _ in ctx["found"]}, ctx["found"]


@then("the strict findings name a part open in the model")
def _open_named(ctx):
    assert "a part open in the model" in {w for w, _ in ctx["found"]}, (ctx["found"], ctx["notes"])


@when("its notes are judged")
def _judge(ctx):
    ctx["notes"] = ctx["doc"]["notes"]
    ctx["found"] = preflight.strict_findings(ctx["notes"])


@then("every note is kept to be shown")
def _kept(ctx):
    assert ctx["notes"] and all(n in ctx["notes"] for _, n in ctx["found"])


@then(
    "the strict findings name a body that covers no cell, a via that short-circuits, copper that touches, "
    "a bridge, "
    "a layout break and a port joined by copper"
)
def _named(ctx):
    whats = {w for w, _ in ctx["found"]}
    want = {
        "a body that covers no cell",
        "a via that lands on another net",
        "copper of two nets that touch in the grid",
        "a bridge",
        "a layout break",
        "a port whose terminals are joined",
    }
    assert want <= whats, (whats, ctx["notes"])


@then("no note about refinement is a strict finding")
def _no_refinement(ctx):
    assert not [n for _, n in ctx["found"] if "refine" in n.split(":")[0]], ctx["found"]


@then(parsers.parse('its notes include "{text}"'))
def _includes(ctx, text):
    assert any(text in n for n in ctx["notes"]), ctx["notes"]


@then("there are no strict findings")
def _none_found(ctx):
    assert ctx["found"] == [], ctx["found"]


# --- submit -------------------------------------------------------------------------------------------------


def _local_solver(ctx, monkeypatch, which, dirty):
    """A stand-in local solver: its dry run prints the captured document, --build-info a clean or dirty
    build."""
    path = ctx["tmp"] / "solver.py"
    path.write_text(
        "#!/usr/bin/env python3\nimport sys\n"
        f"if '--build-info' in sys.argv: print('rev=abc123def456 dirty={1 if dirty else 0}'); sys.exit(0)\n"
        f"sys.stdout.write(open({str(DATA / f'preflight_{which}.dry.json')!r}).read())\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(estimate, "default_solver", lambda: str(path))
    monkeypatch.setattr(solver_rev, "default_repo", lambda: None)  # no checkout: the dirty flag alone decides


@given("a local solver whose dry run is the one of the board with planted faults")
def _local_faults(ctx, monkeypatch):
    _local_solver(ctx, monkeypatch, "board", False)


@given("a local solver whose dry run is the one of the clean board")
def _local_clean(ctx, monkeypatch):
    _local_solver(ctx, monkeypatch, "clean", False)


@given("a local solver whose dry run fails")
def _local_fails(ctx, monkeypatch):
    """A stand-in local solver that cannot read the board (its dry run exits 2)."""
    path = ctx["tmp"] / "solver.py"
    path.write_text(
        "#!/usr/bin/env python3\nimport sys\n"
        "print('emfdtd: cannot read the board', file=sys.stderr)\nsys.exit(2)\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(estimate, "default_solver", lambda: str(path))
    monkeypatch.setattr(solver_rev, "default_repo", lambda: None)


@given("the solver built in this checkout")
def _built(ctx):
    """The release solver of this checkout; the scenario is skipped where none is built (CI's Python job)."""
    solver = Path(__file__).resolve().parents[2] / "build" / "release" / "apps" / "emfdtd" / "emfdtd"
    if not solver.is_file():
        pytest.skip("no solver built in this checkout (build/release)")
    ctx["solver"] = solver


@then("its dry runs of the two test boards have the captured notes and grids")
def _still(ctx):
    """Both boards dry-run again: the same notes and the same grid as captured, or regenerate the data."""
    import subprocess

    for name, extra in (("board", ["--body", "U1=metal"]), ("clean", [])):
        project = ctx["tmp"] / name
        project.mkdir()
        argv = [str(ctx["solver"]), str(DATA / f"preflight_{name}.json"), "--cpu", "--dry-run", "--json"]
        argv += extra + ["--set", "check_lines_per_kind=0", "--project-dir", str(project)]
        doc = json.loads(subprocess.run(argv, capture_output=True, text=True, check=True, timeout=300).stdout)
        want = _dry(name)
        assert doc["notes"] == want["notes"], (
            f"{name}: the solver's notes changed: regenerate (tests/data/README.md)"
        )
        assert preflight.fingerprint(doc) == preflight.fingerprint(want), f"{name}: the grid changed"


@given("a local solver whose dry run is the one of the clean board and whose build is dirty")
def _local_dirty(ctx, monkeypatch):
    _local_solver(ctx, monkeypatch, "clean", True)


def _submit(ctx, monkeypatch, capsys, extra):
    """Runs `submit` against a stand-in farm (no devices, so no solver gate) and keeps what it sent and
    said."""
    config.set_enabled("client", True)  # in this scenario's own farm home (the ctx fixture)
    sent = []

    async def fake_status(bundle, host, port):
        return {"jobs": [], "devices": [], "locks": []}

    async def fake_submit(bundle, host, port, spec, snapshot, label="", group=None):
        sent.append(spec)
        return f"job{len(sent)}"

    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: {})
    monkeypatch.setattr(cli.client, "status", fake_status)
    monkeypatch.setattr(cli.client, "submit", fake_submit)
    snap = ctx["tmp"] / "snap.json"
    snap.write_text("{}")
    out = io.StringIO()
    capsys.readouterr()
    ctx["rc"] = cli.main(["submit", str(snap)] + extra, out=out)
    ctx["sent"], ctx["out"], ctx["err"] = sent, out.getvalue(), capsys.readouterr().err


@when("a job is submitted")
def _submit_plain(ctx, monkeypatch, capsys):
    _submit(ctx, monkeypatch, capsys, [])


@when(parsers.parse("a job is submitted {how}"))
def _submit_how(ctx, monkeypatch, capsys, how):
    extra = {
        "with --strict": ["--strict"],
        "with --json": ["--json"],
        "as a sweep": ["--sweep", "decay_threshold=0.001,0.0001"],
        "with --allow-old-solver": ["--allow-old-solver"],
        "with --no-estimate": ["--no-estimate"],
    }[how]
    _submit(ctx, monkeypatch, capsys, extra)


@then("the job is sent")
def _sent(ctx):
    assert ctx["rc"] == 0 and len(ctx["sent"]) >= 1, ctx["err"]


@then("stderr lists the dry run's notes with the strict findings marked")
def _listed(ctx):
    doc = _dry("board")
    marked = [x for x in ctx["err"].splitlines() if x.startswith("  ! ")]
    plain = [x for x in ctx["err"].splitlines() if x.startswith("  - ")]
    assert len(marked) == len(preflight.strict_findings(doc["notes"])) and marked, ctx["err"]
    assert len(marked) + len(plain) == len(doc["notes"]), ctx["err"]


@then("stdout is only the job id")
def _only_id(ctx):
    assert ctx["out"] == "job1\n", ctx["out"]


@then(parsers.parse('nothing is sent and the submit fails saying "{text}"'))
def _refused(ctx, text):
    assert ctx["rc"] == 1 and ctx["sent"] == [] and text in ctx["err"], (ctx["rc"], ctx["err"])


@then("stdout is one JSON document with the jobs and the notes")
def _one_doc(ctx):
    doc = json.loads(ctx["out"])
    assert doc["jobs"] == ["job1"] and doc["notes"] == _dry("clean")["notes"] and doc["strict"] == [], doc


@then(parsers.parse('the job is sent and stderr says "{text}"'))
def _sent_says(ctx, text):
    assert ctx["rc"] == 0 and len(ctx["sent"]) == 1 and text in ctx["err"], ctx["err"]


@then("the job carries a fingerprint with the grid 250 x 135 x 55, its time step and its lines")
def _carries(ctx):
    fp = ctx["sent"][0]["fingerprint"]
    doc = _dry("clean")
    assert fp["cells"] == [250, 135, 55] and fp["dt_s"] == doc["time_step_s"], fp["cells"]
    assert fp["lines_mm"] == doc["mesh"]["lines_mm"]
    jobs.validate(ctx["sent"][0], None, LIMITS)  # what the coordinator will accept


@then("the job carries no fingerprint")
def _carries_none(ctx):
    assert ctx["rc"] == 0 and ctx["sent"] and all("fingerprint" not in s for s in ctx["sent"]), ctx["sent"]


# --- the job field ------------------------------------------------------------------------------------------


def _good_fp():
    """A valid fingerprint: a 3 x 2 x 2 grid, its lines in mm and a time step."""
    return {
        "cells": [3, 2, 2],
        "dt_s": 0.0693e-12,
        "lines_mm": {"x": [0, 1, 2, 3], "y": [0, 1, 2], "z": [0, 1, 2]},
    }


@when(parsers.parse("a job with the fingerprint {which} is validated"))
def _validate(ctx, which):
    fp = _good_fp()
    if which == "one with a grid of two numbers":
        fp["cells"] = [3, 2]
    elif which == "one with a negative time step":
        fp["dt_s"] = -1e-13
    elif which == "one with too many lines":
        fp["lines_mm"]["x"] = list(range(preflight.MAX_LINES + 1))
    elif which == "one with a line that is not a number":
        fp["lines_mm"]["y"] = [0, "1", 2]
    try:
        jobs.validate({"sets": {}, "fingerprint": fp}, None, LIMITS)
        ctx["verdict"] = "accepted"
    except jobs.JobError:
        ctx["verdict"] = "refused"


@then(parsers.parse("it is {verdict}"))
def _verdict(ctx, verdict):
    assert ctx["verdict"] == verdict


@given("a job with a fingerprint")
def _job_fp(ctx):
    ctx["spec"] = {"sets": {}, "fingerprint": _good_fp(), "estimate": {"cells": 12, "steps": 5}}


@then("a worker that says it checks fingerprints gets the job with it")
def _gets(ctx):
    got = jobs.worker_spec(ctx["spec"], {"checkpoint", "fingerprint"})
    assert got["fingerprint"] == _good_fp() and "estimate" not in got


@then("an older worker gets the job without it")
def _older(ctx):
    assert jobs.worker_spec(ctx["spec"], {"checkpoint"}) == {"sets": {}}


# --- the worker's check, line by line -----------------------------------------------------------------------

GRID = "grid {} x {} x {} = 0.00 M cells, smallest cell 1 mm, time step {} ps"


@given("a fingerprint with the grid 3 x 2 x 2, time step 0.0693 ps and its lines")
def _fp(ctx):
    ctx["fp"] = _good_fp()


@when(parsers.parse("the check is fed {lines}"))
def _feed(ctx, lines):
    run = ctx["tmp"] / "run"
    run.mkdir()
    check = preflight.ModelCheck(ctx["fp"], ctx["tmp"])
    mesh = json.loads(json.dumps(ctx["fp"]["lines_mm"]))
    fed = []
    if lines == "the matching grid line and a matching mesh report":
        fed = [GRID.format(3, 2, 2, "0.0693"), "results: run"]
    elif lines == "the matching grid line after a resume line":
        fed = ["resuming from the checkpoint at step 120", GRID.format(3, 2, 2, "0.0693")]
    elif lines == "a grid line of 3 x 2 x 3":
        fed = [GRID.format(3, 2, 3, "0.0693")]
    elif lines == "a grid line with the time step 0.0700 ps":
        fed = [GRID.format(3, 2, 2, "0.0700")]
    elif lines == "the matching grid line and a mesh report with one line moved":
        mesh["x"][1] = 1.1
        fed = [GRID.format(3, 2, 2, "0.0693"), f"results: {run}"]
    elif lines == "the matching grid line and a mesh report within 0.1 um":
        mesh["x"][1] = 1.0001
        fed = [GRID.format(3, 2, 2, "0.0693"), f"results: {run}"]
    elif lines == "no grid line and no mesh report":
        fed = ["progress: 10 steps, about 1%, 5 s"]
    (run / "mesh.json").write_text(json.dumps({"lines_mm": mesh}))
    reasons = [check.feed(x) for x in fed + ["step 1", "results: elsewhere"]]
    ctx["reason"] = next((r for r in reasons if r), None)
    ctx["check"] = check


@then(parsers.parse("its verdict is {verdict}"))
def _its_verdict(ctx, verdict):
    reason, check = ctx["reason"], ctx["check"]
    if verdict == "the same":
        assert reason is None and "the same" in check.summary(), (reason, check.summary())
    elif verdict == "the same so far":
        assert reason is None and check.grid_seen and not check.lines_seen
    elif verdict == "not compared":
        assert reason is None and "not compared" in check.summary()
    else:
        what = verdict.split(": ", 1)[1]
        assert reason and what in reason and "submitter" in reason, reason


@given("a job with a profile, settings, refine boxes, parts, bodies, nets and ground nets")
def _full_job(ctx):
    ctx["spec"] = {
        "profile": "wifi", "sets": {"decay_threshold": 1e-5, "mesh_preset": "fine"},
        "geoms": {"RF.x": 0.5}, "refine": [[1.0, 2.0, 3.0, 4.0, 0.05]],
        "parts": {"R2": "open"}, "bodies": {"J3": "dielectric:2.05"},
        "nets": ["RF"], "ground_nets": ["GND"],
    }  # fmt: skip


@then("the estimate's dry run and the worker's command line carry the same model arguments")
def _same_args(ctx):
    mine = estimate._model_args(ctx["spec"])
    argv = jobs.build_argv("emfdtd", "in.json", jobs.validate(ctx["spec"], None, LIMITS), "proj", "0")
    assert mine == argv[2 : argv.index("--gpu")] and "--refine" in mine and "--body" in mine, (mine, argv)


# --- a real farm --------------------------------------------------------------------------------------------


def _fp_for(grid, lines, dt_ps=1.03):
    """A fingerprint for the stub's run: its grid line prints `grid` and `dt_ps`, its mesh report `lines`."""
    return {"cells": list(grid), "dt_s": dt_ps * 1e-12, "lines_mm": lines}


STUB_LINES = {"x": [0, 1, 2], "y": [0, 1], "z": [0, 1]}


@given(parsers.parse('a worker "{name}" offering "{allow}" that does not check fingerprints'))
def _old_worker(farm, name, allow):
    """A worker that does not say it checks fingerprints, as one from before they existed."""
    farm.add_worker(name, allow, fingerprint_check=False)


@when(parsers.parse('"{who}" submits a job with a fingerprint the stub\'s run matches'))
def _real_match(farm, who):
    farm.submit(who, {"profile": "bluetooth", "sets": {}, "fingerprint": _fp_for((2, 1, 1), STUB_LINES)})


@when(
    parsers.parse(
        '"{who}" submits a job whose fingerprint has the grid 10 x 10 x 10 while the stub\'s run makes '
        "10 x 10 x 11"
    )
)
def _real_grid(farm, who):
    farm.marker = farm.tmp / "solve-reached"
    farm.submit(
        who, {"profile": "bluetooth", "sets": {}, "fingerprint": _fp_for((10, 10, 10), STUB_LINES)},
        grid=[10, 10, 11], preamble_wait=2.0, solve_marker=str(farm.marker),
    )  # fmt: skip


@when(
    parsers.parse(
        '"{who}" submits a job whose fingerprint has an x line at 1.5 mm where the stub\'s run has 1.6 mm'
    )
)
def _real_lines(farm, who):
    farm.marker = farm.tmp / "solve-reached"
    mine = {**STUB_LINES, "x": [0, 1.5, 2]}
    farm.submit(
        who, {"profile": "bluetooth", "sets": {}, "fingerprint": _fp_for((2, 1, 1), mine)},
        mesh_lines={**STUB_LINES, "x": [0, 1.6, 2]}, preamble_wait=2.0, solve_marker=str(farm.marker),
    )  # fmt: skip


@when(parsers.parse('"{who}" submits a job with a fingerprint to a stub that prints no grid line'))
def _real_no_grid(farm, who):
    farm.submit(
        who, {"profile": "bluetooth", "sets": {}, "fingerprint": _fp_for((2, 1, 1), STUB_LINES)}, no_grid=True
    )


@then("the latest job finishes")
def _latest_finishes(farm):
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed", "cancelled"))
    assert info["state"] == "done", info


@then(parsers.parse('the latest job fails and its reason says "{text}"'))
def _latest_fails(farm, text):
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed", "cancelled"))
    assert info["state"] == "failed" and text in info["reason"], info
    farm.last_info = info


@then("its reason says the model here differs, with both grids")
def _both(farm):
    reason = farm.last_info["reason"]
    assert "differs" in reason and "10 x 10 x 10" in reason and "10 x 10 x 11" in reason, reason


@then("the stub never reached its solve")
def _not_reached(farm):
    time.sleep(2.5)  # past the stub's preamble wait: a solver left alive would have written the marker by now
    assert not farm.marker.exists()


@then(parsers.parse('the job\'s run.log says "{text}"'))
def _run_log(farm, text):
    dest = farm.tmp / "fetched"
    got = farm.call(client.fetch, "alice", farm.jobs[-1], str(dest))
    log = Path(got["run.log"]).read_text()
    assert text in log, log
