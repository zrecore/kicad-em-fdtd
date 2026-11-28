import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, config, solver_rev
from emfdtd_plugin.farm.coordinator import Coordinator

scenarios("features/farm_solver_rev.feature")

SCRIPT = str(Path(__file__).resolve().parents[2] / "scripts" / "solver_rev_check.py")
UNKNOWN_REV = "aaaaaaaaaaaa"  # a commit no checkout has


def _val(text):
    return {"None": None, "True": True, "False": False}.get(text, text)


@pytest.fixture
def ctx(tmp_path):
    return {"tmp": tmp_path}


# --- a throwaway checkout -----------------------------------------------------------------------


def _git(repo, *argv):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    r = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *argv], cwd=repo, env=env, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _commit(repo, name, text):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name + text)
    return _git(repo, "rev-parse", "--short=12", "HEAD")


@given("a checkout whose last solver change is followed by a change to the docs only")
def _checkout(ctx, monkeypatch):
    repo = ctx["tmp"] / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    revs = {}
    revs["first"] = _commit(repo, "src/a.cpp", "1")
    revs["before"] = _commit(repo, "docs/x.md", "1")
    revs["latest"] = _commit(repo, "src/a.cpp", "2")
    revs["later"] = _commit(repo, "docs/y.md", "1")
    _git(repo, "checkout", "-q", "--orphan", "other")
    revs["unrelated"] = _commit(repo, "src/b.cpp", "1")
    _git(repo, "checkout", "-q", "-f", "main")
    revs["lacking"] = UNKNOWN_REV
    ctx["repo"], ctx["revs"] = repo, revs
    ctx["latest_full"] = _git(repo, "rev-parse", revs["latest"])
    monkeypatch.setattr(solver_rev, "default_repo", lambda: repo)


@given("no checkout can be found")
def _no_checkout(monkeypatch):
    monkeypatch.setattr(solver_rev, "default_repo", lambda: None)


_FROM = {
    "the last solver change": "latest",
    "a later docs-only commit": "later",
    "the commit before the change": "before",
    "a commit of an unrelated line": "unrelated",
    "a commit this checkout lacks": "lacking",
}


# --- parsing and judging ------------------------------------------------------------------------


@when(parsers.parse("the text {text} is read as build info"))
def _parse(ctx, text):
    ctx["parsed"] = solver_rev.parse_build_info(text)


@then(parsers.parse("the revision is {rev} and the dirty flag is {dirty}"))
def _parsed(ctx, rev, dirty):
    assert ctx["parsed"] == (_val(rev), _val(dirty))


@when(parsers.parse("a {build} solver built from {frm} is judged under the {policy} policy"))
def _judge(ctx, build, frm, policy):
    latest = solver_rev.latest_solver_commit(ctx["repo"])
    assert latest == ctx["latest_full"]
    rev = ctx["revs"][_FROM[frm]]
    ctx["verdict"] = solver_rev.assess(
        rev, build == "dirty", latest, repo=ctx["repo"], farm=policy == "farm", where="/x/emfdtd"
    )


@then(parsers.parse("the verdict is {state}, {ok}"))
def _verdict(ctx, state, ok):
    v = ctx["verdict"]
    assert (v.state, v.ok) == (state, _val(ok)), v


@then("the reason names the rebuild, the copy over the pinned path and the agent restart")
def _fix_text(ctx):
    reason = ctx["verdict"].reason
    assert "rebuild it" in reason and "copy it over /x/emfdtd" in reason
    assert "python3 plugin/tools/emfdtd_farm.py agent restart" in reason


@then(
    parsers.parse(
        'a solver with no build info is "missing" and one built outside git is "unknown", '
        "both refused with a fix"
    )
)
def _missing(ctx):
    latest = solver_rev.latest_solver_commit(ctx["repo"])
    for rev, state in ((None, "missing"), ("unknown", "unknown")):
        v = solver_rev.assess(rev, None, latest, repo=ctx["repo"])
        assert (v.state, v.ok) == (state, False) and "rebuild it" in v.reason, v


# --- the script ---------------------------------------------------------------------------------


def _fake(ctx, line, name="emfdtd"):
    path = ctx["tmp"] / "bin" / name
    path.parent.mkdir(exist_ok=True)
    if line:
        path.write_text(f'#!/bin/sh\nif [ "$1" = "--build-info" ]; then echo "{line}"; exit 0; fi\nexit 2\n')
    else:  # an older solver: it does not know the flag
        path.write_text('#!/bin/sh\necho "usage: emfdtd SNAPSHOT.json"\nexit 2\n')
    path.chmod(0o755)
    ctx["fake"] = path


def _line(ctx, which, dirty):
    return f"rev={ctx['revs'][_FROM[which]]} dirty={int(dirty)}"


@given(parsers.parse("a fake solver built from {which}"))
def _fake_clean(ctx, which):
    _fake(ctx, _line(ctx, which, False))


@given(parsers.parse("a fake solver built dirty from {which}"))
def _fake_dirty(ctx, which):
    _fake(ctx, _line(ctx, which, True))


@given("a fake solver that predates the build-info flag")
def _fake_old(ctx):
    _fake(ctx, "")


@given("a fake solver that does not exist")
def _fake_none(ctx):
    ctx["fake"] = ctx["tmp"] / "bin" / "nothing"


@given("the farm agent is configured with that solver")
def _agent_cfg(ctx):
    (ctx["tmp"] / "farm").mkdir()
    (ctx["tmp"] / "farm" / "agent.json").write_text(json.dumps({"solver": str(ctx["fake"])}))


def _script(ctx, *argv):
    env = {**os.environ, "EMFDTD_FARM_HOME": str(ctx["tmp"] / "farm")}
    r = subprocess.run(
        [sys.executable, SCRIPT, "--repo", str(ctx["repo"]), *argv], env=env, capture_output=True, text=True
    )
    ctx["code"], ctx["text"] = r.returncode, r.stdout + r.stderr


@when(parsers.parse("the script checks it with {options}"))
def _script_bin(ctx, options):
    extra = [] if options == "no options" else options.split()
    _script(ctx, *extra, str(ctx["fake"]))


@when("the script checks the agent")
def _script_agent(ctx):
    _script(ctx, "--agent")


@then(parsers.parse('the script exits {code:d} and prints "{text}"'))
def _script_out(ctx, code, text):
    assert (ctx["code"], text in ctx["text"]) == (code, True), ctx["text"]


# --- what the coordinator keeps -----------------------------------------------------------------


@when(parsers.parse("a worker reports the solver {rev} {dirty}"))
def _report(ctx, rev, dirty):
    ctx["kept"] = Coordinator._clean_devices(
        [{"uuid": "aaaa1111", "solver_rev": rev, "solver_dirty": _val(dirty)}]
    )


@when("a worker reports no solver build")
def _report_none(ctx):
    ctx["kept"] = Coordinator._clean_devices([{"uuid": "aaaa1111"}])


@then(parsers.parse("the coordinator keeps the revision {rev} and the dirty flag {dirty}"))
def _kept(ctx, rev, dirty):
    d = ctx["kept"][0]
    assert (d["solver_rev"], d["solver_dirty"]) == (_val(rev), _val(dirty))


def _stub_says_in_work_folder(farm, text):
    work = farm.tmp / "work-gpu-box"
    work.mkdir(parents=True, exist_ok=True)
    (work / "stub-build-info").write_text(text)


@given(parsers.parse("a stub solver that says {line}"))
def _stub_says(farm, line):
    _stub_says_in_work_folder(farm, line)


@given("a stub solver that predates the build-info flag")
def _stub_old(farm):
    _stub_says_in_work_folder(farm, "none")


def _isolated_client(monkeypatch, tmp_path):
    """A farm home of its own with the client role on: the CLI refuses a client that is off, and without this
    the test would read the farm state of whoever runs it (it passed on a machine with the farm enabled and
    failed on CI)."""
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "client-home"))
    config.set_enabled("client", True)


def _queue(monkeypatch, status, tmp_path):
    _isolated_client(monkeypatch, tmp_path)

    async def fake_status(bundle, host, port):
        return status()

    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: {})
    monkeypatch.setattr(cli.client, "status", fake_status)
    out = io.StringIO()
    cli.main(["queue"], out=out)
    return out.getvalue()


@then(parsers.parse('the queue lists the device with "{text}"'))
def _queue_real(farm, monkeypatch, text):
    config.set_enabled("client", True)
    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", farm.coord.port))
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: farm.clients["alice"])
    out = io.StringIO()
    cli.main(["queue"], out=out)
    lines = [ln for ln in out.getvalue().splitlines() if "Stub GPU" in ln]
    assert lines and all(text in ln for ln in lines), out.getvalue()


def _device(worker, rev, dirty, **extra):
    d = {"worker": worker, "uuid": "aaaa1111", "name": "GPU", "state": "idle", "mcells_per_s": 1.0}
    if rev != "absent":
        d.update(solver_rev=rev, solver_dirty=dirty)
    return {**d, **extra}


@when(parsers.parse("the queue shows a device with the revision {rev} and the dirty flag {dirty}"))
def _queue_fake(ctx, monkeypatch, rev, dirty):
    dev = _device("box", _val(rev), _val(dirty))
    ctx["queue"] = _queue(monkeypatch, lambda: {"jobs": [], "devices": [dev], "locks": []}, ctx["tmp"])


@then(parsers.parse('the device line ends with "{text}"'))
def _ends(ctx, text):
    line = next(ln for ln in ctx["queue"].splitlines() if "box" in ln)
    assert line.rstrip().endswith(text), line


# --- submit -------------------------------------------------------------------------------------


@given(parsers.parse("a farm with the devices win-egpu ({win}) and mac-m1 (current)"))
def _farm_devices(ctx, win):
    revs = ctx.get("revs") or {"before": UNKNOWN_REV, "later": UNKNOWN_REV}
    rev = {"stale": revs["before"], "current": revs["later"], "not reporting": "absent"}[win]
    ctx["devices"] = [_device("win-egpu", rev, False), _device("mac-m1", revs["later"], False)]


@when(parsers.parse("a job is submitted {how}"))
def _submit(ctx, monkeypatch, capsys, how):
    _isolated_client(monkeypatch, ctx["tmp"])
    sent = []

    async def fake_status(bundle, host, port):
        return {"jobs": [], "devices": ctx["devices"], "locks": []}

    async def fake_submit(bundle, host, port, spec, snapshot, label="", group=None):
        sent.append(spec)
        return "job1"

    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: {})
    monkeypatch.setattr(cli.client, "status", fake_status)
    monkeypatch.setattr(cli.client, "submit", fake_submit)
    snap = ctx["tmp"] / "snap.json"
    snap.write_text("{}")
    argv = ["submit", str(snap), "--no-estimate"]
    if "pinned to" in how:
        argv += ["--device", how.split("pinned to ")[1].split()[0]]
    if "--allow-old-solver" in how:
        argv.append("--allow-old-solver")
    ctx["rc"] = cli.main(argv, out=io.StringIO())
    ctx["sent"] = sent
    ctx["err"] = capsys.readouterr().err


@then(parsers.parse('the submit {result} and says "{text}"'))
def _submit_result(ctx, result, text):
    assert result in ("is sent", "is refused")
    assert ctx["rc"] == (0 if result == "is sent" else 1), ctx["err"]
    assert len(ctx["sent"]) == (1 if result == "is sent" else 0)
    if text != "-":
        assert text in ctx["err"], ctx["err"]
    else:
        assert "warning" not in ctx["err"] and "error" not in ctx["err"], ctx["err"]
