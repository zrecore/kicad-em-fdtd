"""A run whose stop rule cannot be met within max_steps is not sent (docs/lessons.md 36): `submit` judges it
from its own dry run, through the real command line with a stand-in local solver and a stand-in farm."""

import io
import json
import stat

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, config, estimate, solver_rev

scenarios("features/farm_step_cap.feature")


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    """A farm home of its own and the scenario's scratch folder."""
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "home"))
    return {"tmp": tmp_path}


def _doc(sweep_min_hz, dt_s, steps):
    """A dry run's JSON document (docs/cli-json.md) for a 0.5-5 GHz profile swept from `sweep_min_hz`: the
    excitation starts at a tenth of the sweep's width below it (excitation_margin_fraction 0.1), at least at
    0.05 GHz, as the coupon runs had it."""
    ex_min = max(0.05e9, sweep_min_hz - 0.1 * (5e9 - sweep_min_hz))
    return {"schema": 1, "grid": {"cells": [100, 100, 100], "cell_count": 1e6, "smallest_cell_m": 2e-5},
            "time_step_s": dt_s, "band_hz": [sweep_min_hz, 5e9], "sweep_hz": [sweep_min_hz, 5e9],
            "excitation_hz": [ex_min, 5.45e9], "estimate": {"steps": steps, "memory_bytes": 1e9},
            "notes": [], "changed_settings": []}  # fmt: skip


def _solver(ctx, monkeypatch, doc):
    """A stand-in local solver whose dry run prints `doc` and whose build is clean."""
    data = ctx["tmp"] / "dry.json"
    data.write_text(json.dumps(doc))
    path = ctx["tmp"] / "solver.py"
    path.write_text(
        "#!/usr/bin/env python3\nimport sys\n"
        "if '--build-info' in sys.argv: print('rev=abc123def456 dirty=0'); sys.exit(0)\n"
        f"sys.stdout.write(open({str(data)!r}).read())\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(estimate, "default_solver", lambda: str(path))
    monkeypatch.setattr(solver_rev, "default_repo", lambda: None)


@given(parsers.parse("a local solver whose dry run sweeps from {f:g} GHz with a {dt:g} ps time step"))
def _low(ctx, monkeypatch, f, dt):
    """Its estimate is the solver's cap, as a dry run that hits it prints."""
    _solver(ctx, monkeypatch, _doc(f * 1e9, dt * 1e-12, 1000000))


@given(
    parsers.parse(
        "a local solver whose dry run sweeps from {f:g} GHz with a {dt:g} ps time step "
        "and estimates {n:d} steps"
    )
)
def _sized(ctx, monkeypatch, f, dt, n):
    """A dry run with the given sweep start, time step and step estimate."""
    _solver(ctx, monkeypatch, _doc(f * 1e9, dt * 1e-12, n))


def _submit(ctx, monkeypatch, capsys, extra):
    """Runs `submit` against a stand-in farm (no devices) and keeps what it sent, its exit code and stderr."""
    config.set_enabled("client", True)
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
    capsys.readouterr()
    ctx["rc"] = cli.main(["submit", str(snap)] + extra, out=io.StringIO())
    ctx["sent"], ctx["err"] = sent, capsys.readouterr().err


@when("the job is submitted")
def _plain(ctx, monkeypatch, capsys):
    """submit with no extra flags."""
    _submit(ctx, monkeypatch, capsys, [])


@when(parsers.parse("the job is submitted with max_steps {n:d} set"))
def _capped(ctx, monkeypatch, capsys, n):
    """submit with --set max_steps=n."""
    _submit(ctx, monkeypatch, capsys, ["--set", f"max_steps={n}"])


@then("nothing is sent and submit fails")
def _refused(ctx):
    """Exit 1, no job."""
    assert ctx["rc"] == 1 and not ctx["sent"], (ctx["rc"], ctx["sent"], ctx["err"])


@then(
    "the reason says the run cannot end by itself and names the floor, the slowest frequency, max_steps and "
    "lesson 36"
)
def _reason(ctx):
    """The error line: 3 periods of 0.05 GHz (the excitation's start) = 60 ns = 1 500 000 steps of 0.04 ps."""
    err = ctx["err"]
    for part in ("cannot end by itself", "1500000 steps", "0.05 GHz", "max_steps 1000000", "lessons.md 36",
                 "band_min_ghz"):  # fmt: skip
        assert part in err, (part, err)


@then("the job is sent")
def _sent(ctx):
    """Exit 0 and one job."""
    assert ctx["rc"] == 0 and len(ctx["sent"]) == 1, (ctx["rc"], ctx["err"])
