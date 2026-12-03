"""Steps of farm_solver_reload.feature: Worker._maybe_switch_solver on stand-in solvers (no coordinator)."""

import asyncio
import json
import stat
import sys

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm.worker import Worker

scenarios("features/farm_solver_reload.feature")


class Writer:
    """Stands in for the control connection: records whether the session was ended."""

    def __init__(self):
        """Open."""
        self.closed = False

    def close(self):
        """Ends the session."""
        self.closed = True


def solver(tmp_path, name, rev="abc123abc123"):
    """A stand-in solver that answers --build-info with `rev` (None: prints usage, as a solver without the
    flag) and counts how often it was asked, in NAME.calls."""
    p = tmp_path / name
    line = f"rev={rev} dirty=0" if rev else "usage: emfdtd SNAPSHOT.json"
    p.write_text(
        f"#!{sys.executable}\nimport pathlib\nc = pathlib.Path({str(p) + '.calls'!r})\n"
        f"c.write_text(str(int(c.read_text()) + 1) if c.exists() else '1')\nprint({line!r})\n"
    )
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


@pytest.fixture
def ctx(tmp_path):
    """The worker under test, its writer and its stand-in solvers."""
    return {"tmp": tmp_path, "writer": Writer()}


def make(ctx, source):
    """A worker on solver "old" with this solver source."""
    old = solver(ctx["tmp"], "old")
    w = Worker(
        {},
        "127.0.0.1",
        1,
        str(old),
        ctx["tmp"] / "work",
        [],
        no_lock=True,
        solver_source=source,
        status_file=ctx["tmp"] / "status.json",
    )
    (ctx["tmp"] / "work" / "jobs").mkdir(parents=True)
    w._tiers = {"stale": "from the old solver"}
    ctx["w"] = w
    return w


@given(parsers.parse('an idle worker running solver "old" whose configuration now names solver "{name}"'))
def named(ctx, name):
    new = solver(ctx["tmp"], name, rev="def456def456")
    make(ctx, lambda: str(new))


@given('an idle worker running solver "old" whose configuration now names a binary that reports no build')
def named_bad(ctx):
    ctx["bad"] = solver(ctx["tmp"], "bad", rev=None)
    make(ctx, lambda: str(ctx["bad"]))


@given('an idle worker running solver "old" whose configuration cannot be read')
def unreadable(ctx):
    def source():
        raise ValueError("agent.json: expecting value")

    make(ctx, source)


@given('an idle worker running solver "old" started without an agent configuration')
def no_source(ctx):
    make(ctx, None)


@given("a job is running on it")
def busy(ctx):
    ctx["w"].tasks["a" * 32] = object()


@given("it holds the checkpoint of a paused job")
def paused(ctx):
    job = "b" * 32
    folder = ctx["w"]._job_folder(job)
    folder.mkdir(parents=True)
    (folder / "checkpoint.json").write_text(json.dumps({"job": job, "step": 1200, "device": "aaaa"}))
    assert ctx["w"].held_checkpoints(), "the planted checkpoint must count, or the scenario tests nothing"


@when("a heartbeat passes")
def beat(ctx):
    asyncio.run(ctx["w"]._maybe_switch_solver(ctx["writer"]))


@when("the binary is replaced by one that reports a build and a heartbeat passes")
def replaced(ctx):
    solver(ctx["tmp"], "bad", rev="0123456789ab")  # same path, new content and size
    ctx["writer"] = Writer()
    asyncio.run(ctx["w"]._maybe_switch_solver(ctx["writer"]))


SWITCHED = 'the worker uses solver "{name}", has forgotten the old settings list and ended its session'


def status(ctx):
    """The worker's status file."""
    return json.loads((ctx["tmp"] / "status.json").read_text())


@then(parsers.parse(SWITCHED))
def switched(ctx, name):
    w = ctx["w"]
    assert w.solver == str(ctx["tmp"] / name)
    assert w._tiers is None and w._solver_stamp is None
    assert ctx["writer"].closed
    st = status(ctx)
    assert st["solver"] == w.solver and st["previous_solver"].endswith("/old")


@then(parsers.parse('the worker uses solver "{name}" and its session goes on'))
def kept(ctx, name):
    assert ctx["w"].solver == str(ctx["tmp"] / name)
    assert not ctx["writer"].closed
    assert ctx["w"]._tiers == {"stale": "from the old solver"}


@then("its status says the old solver is kept for the checkpoint")
def says_checkpoint(ctx):
    assert "kept while a paused job's checkpoint needs it" in status(ctx)["last_error"]


@then("its status says the named solver reports no build")
def says_no_build(ctx):
    assert "reports no build" in status(ctx)["last_error"]


@then(parsers.parse("the binary was asked for its build {n:d} time"))
def asked(ctx, n):
    assert int((ctx["tmp"] / "bad.calls").read_text()) == n


@then("the worker uses the replaced binary and ended its session")
def uses_replaced(ctx):
    assert ctx["w"].solver == str(ctx["bad"]) and ctx["writer"].closed


@then("its status says the configuration was not read")
def says_unread(ctx):
    assert "agent configuration not read" in status(ctx)["last_error"]
