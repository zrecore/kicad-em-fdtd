import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, config, jobs, policy, solver_rev
from emfdtd_plugin.farm.coordinator import Coordinator
from emfdtd_plugin.farm.scheduler import Scheduler

scenarios("features/farm_solver_rev.feature")

SCRIPT = str(Path(__file__).resolve().parents[2] / "scripts" / "solver_rev_check.py")
STUB_SOLVER = Path(__file__).parent / "farm_stub" / "stub_solver.py"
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


@then(
    "the reason names the rebuild, a new path beside the pinned one and agent configure, not a copy over it"
)
def _fix_text(ctx):
    """A copy over the pinned path is not noticed by an idle worker, which keeps advertising the old build
    while it would run the new one (2026-12-10); a new path set by agent configure makes it switch."""
    reason = ctx["verdict"].reason
    assert "rebuild it" in reason and "a new path beside /x/emfdtd" in reason
    assert "python3 plugin/tools/emfdtd_farm.py agent configure --solver" in reason
    assert "copy it over" not in reason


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
    d = {
        "worker": worker, "uuid": "aaaa1111", "name": "GPU", "state": "idle", "mcells_per_s": 1.0,
        "agent_rev": "source", "agent_dirty": False,
    }  # fmt: skip
    if rev != "absent":
        d.update(solver_rev=rev, solver_dirty=dirty)
    return {**d, **extra}


@when(parsers.parse("the queue shows a device with the revision {rev} and the dirty flag {dirty}"))
def _queue_fake(ctx, monkeypatch, rev, dirty):
    dev = _device("box", _val(rev), _val(dirty))
    ctx["queue"] = _queue(monkeypatch, lambda: {"jobs": [], "devices": [dev], "locks": []}, ctx["tmp"])


@then(parsers.parse('the device line shows "{text}"'))
def _shows(ctx, text):
    line = next(ln for ln in ctx["queue"].splitlines() if "box" in ln)
    assert text in line, line


@then(parsers.parse('the device line ends with "{text}"'))
def _ends(ctx, text):
    line = next(ln for ln in ctx["queue"].splitlines() if "box" in ln)
    assert line.rstrip().endswith(text), line


# --- submit -------------------------------------------------------------------------------------


def _described(ctx, who, text):
    """A device row from a description: stale|current|not reporting, then optional ", offline" and
    ", agent X" (X: a commit name of the checkout, absent, unknown or source)."""
    revs = ctx.get("revs") or dict.fromkeys(("before", "later", "latest", "agent_latest"), UNKNOWN_REV)
    parts = [p.strip() for p in text.split(",")]
    current = revs["latest"] if who == "win-egpu" else revs["later"]  # two different current builds
    rev = {"stale": revs["before"], "current": current, "not reporting": "absent"}[parts[0]]
    extra = {}
    for part in parts[1:]:
        if part == "offline":
            extra["state"] = "offline"
        elif part.startswith("agent "):
            name = part[6:]
            if name == "absent":
                extra["agent_rev"] = extra["agent_dirty"] = None
            else:
                agents = {"the last farm change": "agent_latest", "a later docs-only commit": "later"}
                agents["the commit before the change"] = "before"
                extra["agent_rev"] = revs[agents[name]] if name in agents else name
    return _device(who, rev, False, **extra)


@given(parsers.parse("a farm with the devices win-egpu ({win}) and mac-m1 ({mac})"))
def _farm_devices(ctx, win, mac):
    ctx["devices"] = [_described(ctx, "win-egpu", win), _described(ctx, "mac-m1", mac)]


@given("a checkout whose last farm change is followed by a change to the docs only")
def _farm_checkout(ctx, monkeypatch):
    repo = ctx["tmp"] / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    revs = {"first": _commit(repo, "src/a.cpp", "1")}
    revs["before"] = _commit(repo, "plugin/src/emfdtd_plugin/farm/a.py", "1")
    revs["agent_latest"] = _commit(repo, "plugin/src/emfdtd_plugin/farm/a.py", "2")
    revs["later"] = _commit(repo, "docs/y.md", "1")
    revs["latest"] = revs["agent_latest"]
    ctx["repo"], ctx["revs"] = repo, revs
    monkeypatch.setattr(solver_rev, "default_repo", lambda: repo)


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


@then(parsers.parse("the job carries solver_revs {which}"))
def _carries(ctx, which):
    spec = ctx["sent"][0]
    if which == "nothing":
        assert "solver_revs" not in spec, spec
        return
    revs = ctx["revs"]
    want = {"mac-m1": [revs["later"]], "both": sorted([revs["later"], revs["latest"]])}[which]
    assert spec["solver_revs"] == want, spec


@then(parsers.parse('the submit says "{text}"'))
def _submit_says(ctx, text):
    if text == "-":
        assert "error" not in ctx["err"], ctx["err"]
    else:
        assert text in ctx["err"], ctx["err"]


@then(parsers.parse('the submit {result} and says "{text}"'))
def _submit_result(ctx, result, text):
    assert result in ("is sent", "is refused")
    assert ctx["rc"] == (0 if result == "is sent" else 1), ctx["err"]
    assert len(ctx["sent"]) == (1 if result == "is sent" else 0)
    if text != "-":
        assert text in ctx["err"], ctx["err"]
    else:
        assert "warning" not in ctx["err"] and "error" not in ctx["err"], ctx["err"]


# --- the job hint, validated --------------------------------------------------------------------


@when(parsers.parse("a job with solver_revs {value} is validated"))
def _validate(ctx, value):
    revs = (
        [f"{i:012x}" for i in range(int(value.split()[0]))]
        if value.endswith(" revisions")
        else json.loads(value)
    )
    ctx["spec"] = {"solver_revs": revs}
    try:
        ctx["job"] = jobs.validate(ctx["spec"], None, dict(policy.DEFAULT_LIMITS))
        ctx["error"] = None
    except jobs.JobError as e:
        ctx["job"], ctx["error"] = None, str(e)


@then(parsers.parse("the job is {result}"))
def _job_result(ctx, result):
    assert (ctx["error"] is None) == (result == "accepted"), ctx["error"]
    if result == "accepted":
        assert ctx["job"]["solver_revs"] == ctx["spec"]["solver_revs"]


@then("the worker's copy of the job has no solver_revs")
def _worker_copy(ctx):
    assert ctx["job"]["solver_revs"] and "solver_revs" not in jobs.worker_spec(ctx["job"])


# --- the scheduler --------------------------------------------------------------------------------


def _sdev(uuid, mcells, rev):
    d = {"uuid": uuid, "name": "GPU " + uuid, "driver": "d", "mcells_per_s": float(mcells), "ok": True}
    if rev != "none":
        d.update(solver_rev=rev, solver_dirty=False)
    return d


@given(
    "a scheduler with the devices win (solver abc123def456), mac (solver 0123456789ab) and old "
    "(no solver report)"
)
def _sched(ctx):
    ctx["s"] = Scheduler()
    ctx["now"] = 1000.0
    for name, mcells, rev in (
        ("win", 900, "abc123def456"),
        ("mac", 100, "0123456789ab"),
        ("old", 500, "none"),
    ):
        ctx["s"].worker_hello(name, [_sdev("u-" + name, mcells, rev)], ctx["now"])


def _queue_job(ctx, spec):
    job = ctx["s"].submit("alice", spec, "0" * 64, 10, "t", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx["job"] = job
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when(parsers.parse("a job that accepts the solver {rev} is queued and offered"))
def _queue_one(ctx, rev):
    _queue_job(ctx, {"solver_revs": [rev]})


@when(parsers.parse("a job that accepts the solvers {a} and {b} is queued and offered"))
def _queue_two(ctx, a, b):
    _queue_job(ctx, {"solver_revs": [a, b]})


@when(parsers.parse("a job pinned to {worker} that accepts the solver {rev} is queued and offered"))
def _queue_pinned(ctx, worker, rev):
    _queue_job(ctx, {"solver_revs": [rev], "pin": worker})


@when("a job without the hint is queued and offered")
def _queue_plain(ctx):
    _queue_job(ctx, {})


@then(parsers.parse("it is offered to {worker}"))
def _offered_to(ctx, worker):
    assert [(w) for _, w, _ in ctx["offers"]] == [worker], ctx["offers"]


@then("it is offered, whichever the device")
def _offered_any(ctx):
    assert len(ctx["offers"]) == 1


@then("it is not offered")
def _not_offered(ctx):
    assert ctx["offers"] == [] and ctx["job"].state == "queued"


@then(parsers.parse('its reason says "{text}"'))
def _reason_says(ctx, text):
    assert text in ctx["job"].reason, ctx["job"].reason


# --- a real farm: the hint and the replaced solver --------------------------------------------------


def _submit_real(farm, spec):
    farm.who = "alice"
    farm.submit("alice", spec)


@when(parsers.parse('"alice" submits a job that accepts the solver {rev}'))
def _real_accepts(farm, rev):
    _submit_real(farm, {"profile": "bluetooth", "sets": {}, "solver_revs": [rev]})


@then(parsers.parse('the job stays queued and its reason says "{text}"'))
def _stays_queued(farm, text):
    time.sleep(1.0)  # the scheduler has had its turns
    info = farm.job_info("alice", farm.jobs[-1])
    assert info["state"] == "queued" and text in info["reason"], info


@then("the latest job finishes")
def _latest_finishes(farm):
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed", "cancelled"))
    assert info["state"] == "done", info


@then(parsers.parse('the latest job fails and its reason says "{text}"'))
def _latest_fails(farm, text):
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed", "cancelled"))
    assert info["state"] == "failed" and text in info["reason"], info


@when(parsers.parse('"alice" submits a job with the setting new_knob "{value}"'))
def _knob(farm, value):
    _submit_real(farm, {"profile": "bluetooth", "sets": {"new_knob": value}})


@given(parsers.parse('a worker "{name}" offering "{allow}" with its own copy of the stub solver'))
def _own_stub(farm, name, allow):
    copy = farm.tmp / "own-stub" / "stub_solver.py"
    copy.parent.mkdir()
    shutil.copy2(STUB_SOLVER, copy)
    farm.own_solver = copy
    farm.add_worker(name, allow, solver=str(copy))


@when(parsers.parse('the solver file of "{name}" is replaced by one that also lists new_knob'))
def _replace(farm, name):
    work = farm.tmp / ("work-" + name)
    (work / "stub-extra-settings").write_text("new_knob\n")
    with open(farm.own_solver, "a") as f:  # a new build: another size and time stamp
        f.write("# rebuilt\n")
    os.utime(farm.own_solver, ns=(1_000_000_000_000, 2_000_000_000_000))


# --- the agent bundle -------------------------------------------------------------------------------


@when(parsers.parse("a worker reports the agent {rev} {dirty}"))
def _report_agent(ctx, rev, dirty):
    agent = Coordinator._clean_agent({"agent_rev": rev, "agent_dirty": _val(dirty)})
    ctx["kept"] = Coordinator._clean_devices([{"uuid": "aaaa1111"}], agent)


@when("a worker reports no agent revision")
def _report_no_agent(ctx):
    ctx["kept"] = Coordinator._clean_devices([{"uuid": "aaaa1111"}], Coordinator._clean_agent({}))


@then(parsers.parse("the coordinator keeps the agent revision {rev} and the dirty flag {dirty}"))
def _kept_agent(ctx, rev, dirty):
    d = ctx["kept"][0]
    assert (d["agent_rev"], d["agent_dirty"]) == (_val(rev), _val(dirty))


@given(parsers.parse("a bundle folder whose BUNDLE_INFO says {text}"))
def _bundle(ctx, text):
    root = ctx["tmp"] / "bundle"
    root.mkdir()
    if text != "no file":
        (root / "BUNDLE_INFO").write_text(text + "\n")
    ctx["bundle"] = root


@then(parsers.parse("the bundle reports the agent {rev} {dirty}"))
def _bundle_reports(ctx, rev, dirty):
    assert solver_rev.agent_build(ctx["bundle"]) == (rev, _val(dirty))


@when(parsers.parse("the queue shows a device whose agent is {rev} {dirty}"))
def _queue_agent(ctx, monkeypatch, rev, dirty):
    dev = _device("box", "abc123def456", False, agent_rev=_val(rev), agent_dirty=_val(dirty))
    ctx["queue"] = _queue(monkeypatch, lambda: {"jobs": [], "devices": [dev], "locks": []}, ctx["tmp"])
