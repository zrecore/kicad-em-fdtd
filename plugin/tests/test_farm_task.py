"""Task jobs on the farm (docs/farm.md, "Task jobs"): who may send and run them, what source is sent, the job
record, the worker's unpacking and outputs, capability matching, and runs end to end on the in-process farm of
conftest.py (the commands are real: the worker's own Python, and cmake where it is installed)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import agent, cli, client, jobs, pki, policy, tasks
from emfdtd_plugin.farm.gui.controller import Settings
from emfdtd_plugin.farm.scheduler import Scheduler
from emfdtd_plugin.farm.worker import Worker, task_settings_problem
from farm_stub.paths import LOCKWRAP, STUB

scenarios("features/farm_task.feature")

PY = "python3"  # always the worker's own Python (tasks.RUNNER)
LIMITS = {"max_steps": 10**6, "max_tier": "advanced"}
HASHES = {"base": "a" * 40, "tree": "b" * 40, "patch_sha256": "c" * 64}
# git without the person's own configuration (signing, hooks, templates), for the checkouts the tests make
GIT_ENV = {
    **os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}  # fmt: skip


def git(repo, *args):
    """Run git in `repo` (without the person's configuration) and return its stdout as text."""
    r = subprocess.run(["git", *args], cwd=str(repo), env=GIT_ENV, capture_output=True, check=True)
    return r.stdout.decode()


def make_repo(path, files=None):
    """A checkout at `path` with one commit of `files` ({relative path: text}; default a.txt, b.txt and a
    .gitignore that ignores build/ and ignored.txt)."""
    files = files or {".gitignore": "build/\nignored.txt\n", "a.txt": "a\n", "b.txt": "b\n"}
    path.mkdir(parents=True)
    git(path, "init", "-q")
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


def task_spec(steps, outputs=(), needs=(), build=None, info=None):
    """A task job's record with the given commands (the source hashes from `info`, or placeholders)."""
    src = {k: (info or HASHES)[k] for k in ("base", "tree", "patch_sha256")}
    task = {"steps": steps, "outputs": list(outputs), "needs": list(needs), **src}
    if build:
        task["build"] = build
    return {"task": task, "cpu": True}


def archive_names(path):
    """The file names in a gzip tar archive."""
    with tarfile.open(str(path), "r:gz") as t:
        return sorted(m.name for m in t if m.isfile())


def cpu_slot():
    """A worker's CPU slot as the scheduler stores it."""
    return {"uuid": "cpu", "name": "CPU (8 cores)", "driver": "", "mcells_per_s": 0.0, "ok": True}


# --- who may ------------------------------------------------------------------------------------------------


@then('no role\'s default grants hold "task" and a newly enrolled client may not submit a task job')
def _no_default(tmp_path, monkeypatch):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))
    assert "task" in policy.ACTIONS
    assert all("task" not in grants for grants in policy.DEFAULT_GRANTS.values())
    policy.add_device("client", "alice")
    policy.add_device("worker", "box")
    assert policy.authorize(("client", "alice"), "submit")[0] is True
    assert policy.authorize(("client", "alice"), "task") == (False, "client:alice may not task")
    assert policy.authorize(("worker", "box"), "task")[0] is False


@given(parsers.parse('a client "{name}" with the task grant'))
def _client_granted(farm, name):
    policy.add_device("client", name, extra_grants=("task",))
    farm.clients[name] = pki.issue("client", name)


@given(parsers.parse('a worker "{name}" that takes task jobs running "{commands}"'))
def _task_worker(farm, name, commands):
    farm.add_worker(name, "stub gpu a", cpu_slot=True, task_jobs=True, task_commands=commands.split(","))


@given(
    parsers.parse(
        'a worker "{name}" that takes task jobs running "{commands}" and claims "{extra}" as a capability'
    )
)
def _lying_worker(farm, name, commands, extra):
    farm.add_worker(
        name, "stub gpu a", cpu_slot=True, task_jobs=True, task_commands=commands.split(","),
        task_capabilities=[extra],
    )  # fmt: skip


@given(parsers.parse('a worker "{name}" with a CPU slot and no task jobs'))
def _phase1_worker(farm, name):
    farm.add_worker(name, "stub gpu a", cpu_slot=True)


@given("a git checkout with a commit")
def _repo(farm):
    farm.repo = make_repo(farm.tmp / "repo")


@pytest.fixture
def pk(tmp_path):
    """What the packing scenarios share (no farm): the scratch folder, the checkout, the packed source."""

    class Packing:
        tmp = tmp_path

    return Packing()


@given("a local git checkout with a commit")
def _local_repo(pk):
    pk.repo = make_repo(pk.tmp / "repo")


@given(parsers.parse('a git checkout with a commit and an untracked file "{rel}"'))
def _repo_untracked(farm, rel):
    farm.repo = make_repo(farm.tmp / "repo")
    (farm.repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (farm.repo / rel).write_text("written after the last commit\n")
    farm.untracked = rel


def send_task(farm, who, steps, outputs=(), build=None):
    """Pack the scenario's checkout (made now if it has none) and send a task job with `steps`. A refusal is
    kept in farm.result["error"]."""
    farm.who = who
    if not getattr(farm, "repo", None):
        farm.repo = make_repo(farm.tmp / "repo")
    archive = farm.tmp / f"source{len(farm.jobs)}.tar.gz"
    farm.info = tasks.pack_source(farm.repo, archive, list(tasks.DEFAULT_EXCLUDES))
    spec = task_spec(steps, outputs, build=build, info=farm.info)
    try:
        job = farm.call(client.submit, who, spec, str(archive), "task", None, jobs.TASK_INPUT)
    except client.ClientError as e:
        farm.result["error"] = str(e)
        return None
    farm.jobs.append(job)
    return job


@when(parsers.parse('"{who}" sends a task job printing "{text}"'))
def _send_print(farm, who, text):
    send_task(farm, who, [[PY, "-c", f"print({text!r})"]])


@when(parsers.parse('"{who}" sends a task job running "{command}"'))
def _send_command(farm, who, command):
    send_task(farm, who, [command.split()])


@then(parsers.parse('the task submission is refused saying "{text}"'))
def _refused(farm, text):
    assert text in farm.result.get("error", ""), farm.result
    assert "policy.json" in farm.result["error"]


@then(parsers.parse('the audit log records the refused task grant for "{who}"'))
def _audited(farm, who):
    from emfdtd_plugin.farm import config

    rows = [json.loads(x) for x in (config.home() / "audit.log").read_text().splitlines()]
    assert any(r["who"] == who and r["action"] == "task" and r["allowed"] is False for r in rows), rows


@then(parsers.parse('the task job stays queued saying "{text}" and "{name}" ran nothing'))
def _stays_queued(farm, text, name):
    time.sleep(1.5)
    info = farm.job_info(farm.who, farm.jobs[0])
    assert info["state"] == "queued" and text in info["reason"], info
    assert info.get("task") is True and info.get("cpu") is True, info
    jobs_dir = farm.tmp / f"work-{name}" / "jobs"
    assert not jobs_dir.exists() or not list(jobs_dir.iterdir())


def _worker(tmp, **kw):
    """A worker that is not connected (for its own checks and its hello)."""
    return Worker({}, "", 0, STUB, tmp / "w", [], no_lock=True, **kw)


# Recorded from the code before task jobs existed (2026-12-05); "host" (the RAM available, for the host-memory
# rule) added 2026-12-13: a coordinator ignores fields it does not know.
HELLO_KEYS = {
    "type", "protocol", "name", "devices", "solver_version", "data_hash", "watchdog_s", "limits",
    "agent_rev", "agent_dirty", "features", "checkpoints", "host",
}  # fmt: skip


@then("a worker's hello says nothing about task jobs unless they are on")
def _hello(farm):
    plain = _worker(farm.tmp, cpu_slot=True).hello([])
    assert set(plain) == HELLO_KEYS and plain["features"] == ["checkpoint", "fingerprint"], plain
    on = _worker(farm.tmp, cpu_slot=True, task_jobs=True, task_commands=["python3", "CMake"]).hello([])
    assert set(on) == HELLO_KEYS | {"capabilities"} and on["features"][-1] == "task", on
    assert on["capabilities"] == sorted(["cmake", "python3", tasks.os_capability()]), on


# --- the scheduler ------------------------------------------------------------------------------------------


@pytest.fixture
def ctx():
    """A scheduler, its clock and the jobs submitted in the scenario."""
    return {"s": Scheduler(), "now": 1000.0, "jobs": []}


@given(parsers.parse('a scheduler with a worker "{name}" offering a CPU slot without the task feature'))
def _sched_old(ctx, name):
    ctx["s"].worker_hello(name, [cpu_slot()], ctx["now"], features=["checkpoint", "fingerprint"])


@given(parsers.parse('a scheduler with task workers "{a}" offering "{caps_a}" and "{b}" offering "{caps_b}"'))
def _sched_task(ctx, a, caps_a, b, caps_b):
    for name, caps in ((a, caps_a), (b, caps_b)):
        ctx["s"].worker_hello(name, [cpu_slot()], ctx["now"], features=["task"], capabilities=caps.split(","))


@when(parsers.parse('"{owner}" submits a task job running "{program}" and its input arrives'))
def _sched_submit(ctx, owner, program):
    _sched_add(ctx, owner, task_spec([[program, "--version"]]))


@when(
    parsers.parse(
        '"{owner}" submits a task job running "{program}" that needs "{need}" and its input arrives'
    )
)
def _sched_submit_needs(ctx, owner, program, need):
    _sched_add(ctx, owner, task_spec([[program, "--version"]], needs=[need]))


def _sched_add(ctx, owner, spec):
    """Submit a validated task job to the pure scheduler and let its input arrive."""
    job = ctx["s"].submit(owner, jobs.validate(spec, None, LIMITS), "0" * 64, 10, "t", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx["jobs"].append(job)


@when("offers are made")
def _offers(ctx):
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@then(parsers.parse('the task job is queued with a reason saying "{text}"'))
def _sched_reason(ctx, text):
    job = ctx["jobs"][0]
    assert job.state == "queued" and text in job.reason, (job.state, job.reason)


@then(parsers.parse('the task job runs on the CPU slot of "{name}"'))
def _sched_runs(ctx, name):
    job = ctx["jobs"][0]
    assert (job.state, job.worker, job.device) == ("running", name, "cpu"), (
        job.state,
        job.worker,
        job.reason,
    )


# --- the worker's own checks --------------------------------------------------------------------------------


@then(parsers.parse('the task job fails saying "{text}"'))
def _fails_saying(farm, text):
    info = farm.wait_state(farm.who, farm.jobs[0], ("failed", "done", "cancelled"))
    assert info["state"] == "failed" and text in info["reason"], info


@then(
    "a worker with task jobs off refuses a task job, and one with them on refuses a program not on its list"
)
def _refusals(tmp_path):
    spec = jobs.validate(task_spec([["cmake", "--build", "b"]]), None, LIMITS)
    assert "does not take task jobs" in _worker(tmp_path, cpu_slot=True).task_refusal(spec)
    on = _worker(tmp_path, cpu_slot=True, task_jobs=True, task_commands=["python3"])
    assert on.task_refusal(spec).startswith("'cmake' is not on this worker's task_commands (python3)")
    assert on.task_refusal(jobs.validate(task_spec([["Python3", "-V"]]), None, LIMITS)) == ""
    needy = jobs.validate(task_spec([["python3", "-V"]], needs=["msvc"]), None, LIMITS)
    assert on.task_refusal(needy) == "this worker does not have: msvc"


@then(
    "task jobs without the CPU slot, without task_commands or with a folder in a command, and task_commands "
    "with task jobs off are refused"
)
def _bad_settings(tmp_path):
    assert "cpu_slot" in task_settings_problem(True, False, ["cmake"])
    assert "task_commands" in task_settings_problem(True, True, [])
    assert "bare program names" in task_settings_problem(True, True, ["/usr/bin/cmake"])
    assert "task_jobs on" in task_settings_problem(False, True, ["cmake"])
    assert task_settings_problem(False, False, []) == ""
    assert task_settings_problem(True, True, ["cmake"], ["msvc"], ["cmd", "/c", "dev.cmd"], {"A": "b"}) == ""
    with pytest.raises(ValueError):
        _worker(tmp_path, task_jobs=True, task_commands=["cmake"])  # no CPU slot


# --- what is sent -------------------------------------------------------------------------------------------


@given(
    "it has an edited file, a deleted file, a new file, an ignored file, an excluded new file, an excluded "
    "tracked file and a nested repository"
)
def _messy(pk):
    repo = pk.repo
    (repo / "private").mkdir()
    (repo / "private" / "notes.txt").write_text("tracked but private\n")
    (repo / "gone.txt").write_text("deleted later\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")
    (repo / "a.txt").write_text("a, edited\n")
    (repo / "gone.txt").unlink()
    (repo / "new" / "file.txt").parent.mkdir()
    (repo / "new" / "file.txt").write_text("new\n")
    (repo / "ignored.txt").write_text("ignored\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.o").write_text("ignored folder\n")
    (repo / "scripts" / "antenna").mkdir(parents=True)
    (repo / "scripts" / "antenna" / "portgap_controls.py").write_text("private, untracked\n")
    make_repo(repo / "vendor" / "other", {"x.txt": "another repository\n"})
    (repo / "vendor" / "empty").mkdir(parents=True)
    git(repo / "vendor" / "empty", "init", "-q")  # a repository without a commit
    pk.status_before = git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    pk.index_before = (repo / ".git" / "index").read_bytes()


@given("it ignores a file that the exclude list also names")
def _ignored_and_excluded(pk):
    (pk.repo / ".gitignore").write_text(".claude/settings.local.json\n")
    (pk.repo / ".claude").mkdir(exist_ok=True)
    (pk.repo / ".claude" / "settings.local.json").write_text("{}\n")


@then("the archive does not hold the ignored file")
def _not_held(pk):
    assert ".claude/settings.local.json" not in archive_names(pk.archive)


@when("its source is packed")
def _pack(pk):
    pk.archive = pk.tmp / "source.tar.gz"
    patterns = list(tasks.DEFAULT_EXCLUDES) + ["private/"]
    pk.info = tasks.pack_source(pk.repo, pk.archive, patterns)


@then("the archive holds the edited and new files and none of the deleted, ignored, excluded or nested ones")
def _holds(pk):
    names = archive_names(pk.archive)
    assert names == [".gitignore", "a.txt", "b.txt", "new/file.txt"], names
    with tarfile.open(str(pk.archive), "r:gz") as t:
        assert t.extractfile("a.txt").read() == b"a, edited\n"
    assert pk.info["paths"] == names and pk.info["files"] == 4


@then(
    "the base is HEAD, the tree id is git's tree of the archive and the patch hash is the SHA-256 of the "
    "binary diff"
)
def _hashes(pk):
    repo, info = pk.repo, pk.info
    assert info["base"] == git(repo, "rev-parse", "HEAD").strip()
    assert git(repo, "ls-tree", "-r", "--name-only", info["tree"]).split() == archive_names(pk.archive)
    # made independently: git's own diff from the base to the tree that was sent
    diff = subprocess.run(
        ["git", "diff", "--binary", "--full-index", "--no-renames", "--no-color", info["base"], info["tree"]],
        cwd=str(repo), env=GIT_ENV, capture_output=True, check=True,
    ).stdout  # fmt: skip
    assert info["patch_sha256"] == hashlib.sha256(diff).hexdigest()
    assert b"a, edited" in diff and b"new/file.txt" in diff and b"deleted file" in diff


@then("the checkout's own index and status are unchanged")
def _untouched(pk):
    repo = pk.repo
    assert (repo / ".git" / "index").read_bytes() == pk.index_before
    assert git(repo, "status", "--porcelain", "-z", "--untracked-files=all") == pk.status_before


@then("the excluded and nested paths are listed as not sent")
def _listed(pk):
    ex = pk.info["excluded"]
    for path in ("scripts/antenna/portgap_controls.py", "private/notes.txt", "vendor/other", "vendor/empty"):
        assert path in ex, ex
    assert "ignored.txt" not in ex  # ignored files are never candidates: nothing to say about them


@then("the patch hash is the empty hash and the tree is HEAD's tree")
def _clean(pk):
    info = pk.info
    assert info["patch_sha256"] == tasks.EMPTY_SHA256 == hashlib.sha256(b"").hexdigest()
    assert info["tree"] == git(pk.repo, "rev-parse", "HEAD^{tree}").strip()
    pk.first = info


@when("a file is edited and the source is packed again")
def _edit_repack(pk):
    (pk.repo / "b.txt").write_text("b, edited\n")
    _pack(pk)


@then("the patch hash and the tree id change")
def _changed(pk):
    first, info = pk.first, pk.info
    assert info["base"] == first["base"]
    assert info["patch_sha256"] != first["patch_sha256"] and info["tree"] != first["tree"]


@given(parsers.parse("it has a new file of {n:d} MB"))
def _big(pk, n):
    (pk.repo / "capture.bin").write_bytes(b"\0" * (n << 20))


@then(parsers.parse("packing with a {n:d} MB file limit is refused naming the file"))
def _too_big(pk, n):
    with pytest.raises(tasks.SourceError, match="capture.bin"):
        tasks.pack_source(pk.repo, pk.tmp / "s.tar.gz", [], max_file_bytes=n << 20)
    assert not (pk.tmp / "s.tar.gz").exists()


# --- the job record -----------------------------------------------------------------------------------------


@then(
    "task records with ../x, /etc/passwd, C:/x, a backslash or an empty part as an output, a folder in a "
    "command, no commands or no source hashes are refused"
)
def _bad_records():
    ok = task_spec([[PY, "-V"]], outputs=["build/*.json", "out/report"])
    assert jobs.validate(ok, None, LIMITS)["task"]["outputs"] == ["build/*.json", "out/report"]
    for out in ("../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b", "a//b", "./a", ""):
        with pytest.raises(jobs.JobError):
            jobs.validate(task_spec([[PY, "-V"]], outputs=[out]), None, LIMITS)
    for steps in ([["/bin/sh", "-c", "x"]], [["./evil"]], [["-rf"]], [], [[]], [[PY, "a\0b"]]):
        with pytest.raises(jobs.JobError):
            jobs.validate(task_spec(steps), None, LIMITS)
    for key in ("base", "tree", "patch_sha256"):
        bad = task_spec([[PY, "-V"]])
        del bad["task"][key]
        with pytest.raises(jobs.JobError):
            jobs.validate(bad, None, LIMITS)
    with pytest.raises(jobs.JobError):  # a task job carries none of a solver job's fields
        jobs.validate({**task_spec([[PY, "-V"]]), "profile": "wifi"}, None, LIMITS)
    with pytest.raises(jobs.JobError):
        jobs.validate({**task_spec([[PY, "-V"]]), "cpu": False}, None, LIMITS)
    with pytest.raises(jobs.JobError):  # a task job has no solver command line
        jobs.build_argv("emfdtd", "in", jobs.validate(ok, None, LIMITS), "run", "cpu")


@then(
    "a task record has cpu true, needs that include every command's program, and a public row with task true"
)
def _record():
    spec = jobs.validate(
        {"task": {**task_spec([["cmake", "-B", "b"], ["CTest", "-L", "cpu"]], needs=["MSVC"])["task"]}},
        None,
        LIMITS,
    )
    assert spec["cpu"] is True and jobs.wants_cpu(spec) and jobs.is_task(spec)
    assert jobs.task_needs(spec) == ["cmake", "ctest", "msvc"]
    assert jobs.input_name(spec) == "source.tar.gz" and jobs.input_name({"profile": "x"}) == "input.json"
    row = Scheduler().submit("client:a", spec, "0" * 64, 1, "l", 0.0).public()
    assert row["task"] is True and row["cpu"] is True and "dry_run" not in row


# --- worker side: unpacking and outputs ---------------------------------------------------------------------


def _tar(path, members):
    """A gzip tar at `path` from [(name, kind, data)] with kind "file", "dir" or "link" (data: the target)."""
    with tarfile.open(str(path), "w:gz") as t:
        for name, kind, data in members:
            ti = tarfile.TarInfo(name)
            if kind == "dir":
                ti.type = tarfile.DIRTYPE
                t.addfile(ti)
            elif kind == "link":
                ti.type, ti.linkname = tarfile.SYMTYPE, data
                t.addfile(ti)
            else:
                ti.size = len(data)
                import io

                t.addfile(ti, io.BytesIO(data))
    return path


@then("an archive with a ../ path, an absolute path, a link or a file under the kept build folder is refused")
def _unpack_refusals(tmp_path):
    good = _tar(tmp_path / "good.tar.gz", [("src", "dir", None), ("src/a.c", "file", b"int x;\n")])
    tree = tmp_path / "tree"
    tree.mkdir()
    made = tasks.extract_source(good, tree, "build")
    assert (tree / "src" / "a.c").read_bytes() == b"int x;\n" and list(made) == ["src/a.c"]
    for i, members in enumerate(
        (
            [("../evil", "file", b"x")],
            [("/abs/evil", "file", b"x")],
            [("C:/evil", "file", b"x")],
            [("lib", "link", "/etc")],
            [("build/CMakeCache.txt", "file", b"x")],
        )
    ):
        bad = _tar(tmp_path / f"bad{i}.tar.gz", members)
        target = tmp_path / f"t{i}"
        target.mkdir()
        with pytest.raises(tasks.SourceError):
            tasks.extract_source(bad, target, "build")
        assert not (tmp_path / "evil").exists()


@then(
    "collecting outputs packs files and folders inside the tree, lists a missing pattern and refuses a link "
    "to a file outside and a name with a colon"
)
def _outputs(tmp_path):
    tree = tmp_path / "tree"
    (tree / "out" / "sub").mkdir(parents=True)
    (tree / "out" / "a.txt").write_text("a")
    (tree / "out" / "sub" / "b.txt").write_text("b")
    (tree / "top.json").write_text("{}")
    (tree / "out" / "run-12:00.txt").write_text("a name Windows and the unpacking refuse")
    secret = tmp_path / "outside.txt"
    secret.write_text("not the job's")
    (tree / "out" / "leak.txt").symlink_to(secret)
    dest = tmp_path / "outputs.tar.gz"
    info = tasks.collect_outputs(tree, ["out", "*.json", "nothing/*.bin"], dest, 1 << 20)
    assert info["outputs"] == ["out/a.txt", "out/sub/b.txt", "top.json"], info
    assert info["refused"] == ["out/leak.txt", "out/run-12:00.txt"], info
    assert info["missing"] == ["nothing/*.bin"], info
    assert archive_names(dest) == ["out/a.txt", "out/sub/b.txt", "top.json"]
    got = tasks.extract_outputs(dest, tmp_path / "back")
    assert len(got) == 3 and (tmp_path / "back" / "out" / "sub" / "b.txt").read_text() == "b"
    small = tasks.collect_outputs(tree, ["out"], tmp_path / "small.tar.gz", 1)
    assert small["dropped"] and not (tmp_path / "small.tar.gz").exists()


# --- end to end ---------------------------------------------------------------------------------------------


def _fetch(farm, job):
    """Fetch a task job's results; returns (folder, task.json as a dict)."""
    dest = farm.tmp / "got" / job[:8]
    farm.call(client.fetch, farm.who, job, str(dest))
    return dest, json.loads((dest / "task.json").read_text())


@when(
    parsers.parse(
        '"{who}" sends a task job from it that copies {src} to {dst} and declares {out} and {missing}'
    )
)
def _send_copy(farm, who, src, dst, out, missing):
    code = f"import os, shutil; os.makedirs('out', exist_ok=True); shutil.copy({src!r}, {dst!r})"
    send_task(farm, who, [[PY, "-c", code]], outputs=[out, missing])


@then(parsers.parse("the task job is done with exit status {code:d}"))
def _done(farm, code):
    info = farm.wait_state(farm.who, farm.jobs[-1], ("done", "failed", "cancelled"), timeout=40)
    assert info["state"] == "done" and info["device"] == "cpu" and info.get("task") is True, info
    farm.got, farm.record = _fetch(farm, farm.jobs[-1])
    assert farm.record["exit_status"] == code, farm.record


@then(
    "the results hold out/copy.txt with the new file's text, the log and a record with the base, tree and "
    "patch hash"
)
def _results(farm):
    assert (farm.got / "outputs" / "out" / "copy.txt").read_text() == "written after the last commit\n"
    assert not (farm.got / "outputs.tar.gz").exists()  # unpacked, not kept
    assert "emfdtd-farm: step 1 of 1:" in (farm.got / "task.log").read_text()
    for key in ("base", "tree", "patch_sha256"):
        assert farm.record[key] == farm.info[key], (key, farm.record)
    assert farm.record["patch_sha256"] != tasks.EMPTY_SHA256  # the untracked file is in the patch
    assert farm.record["outputs"] == ["out/copy.txt"]


@then(parsers.parse("the record lists {pattern} as missing"))
def _missing(farm, pattern):
    assert farm.record["missing"] == [pattern], farm.record


@then("the worker's task folders are gone")
def _clean_worker(farm):
    work = farm.tmp / "work-box"
    end = time.time() + 5
    while time.time() < end:
        left = list((work / "jobs").glob("*")) if (work / "jobs").exists() else []
        trees = [p for p in (work / "builds").glob("*/src/*") if p.name != "build"]
        if not left and not trees:
            return
        time.sleep(0.1)
    raise AssertionError(f"left behind: {left} {trees}")


@when(parsers.parse('"{who}" sends a task job from it whose first command exits with {code:d}'))
def _send_failing(farm, who, code):
    second = "open('second.txt', 'w').write('ran')"
    send_task(farm, who, [[PY, "-c", f"import sys; sys.exit({code})"], [PY, "-c", second]], ["second.txt"])


@then(
    parsers.parse(
        "the task job is done with exit status {code:d} from command 1 and the second command never ran"
    )
)
def _failed_first(farm, code):
    _done(farm, code)
    assert farm.record["failed_step"] == 1 and farm.record["outputs"] == [], farm.record
    assert farm.record["missing"] == ["second.txt"]
    log = (farm.got / "task.log").read_text()
    assert f"step 1 of 2 exited with {code}" in log and "step 2 of 2:" not in log, log


@then(parsers.parse('the job\'s row says "{text}"'))
def _row(farm, text):
    assert text in farm.job_info(farm.who, farm.jobs[-1])["reason"]


COUNT = (
    "import json, os\n"
    "os.makedirs('build', exist_ok=True)\n"
    "p = 'build/count.txt'\n"
    "n = int(open(p).read()) + 1 if os.path.exists(p) else 1\n"
    "open(p, 'w').write(str(n))\n"
    "st = {'n': n, 'a': os.stat('a.txt').st_mtime_ns, 'b': os.stat('b.txt').st_mtime_ns}\n"
    "json.dump(st, open('build/state.json', 'w'))\n"
)


@when(parsers.parse('"{who}" sends two jobs of the build "{name}" from it, editing b.txt in between'))
def _two_builds(farm, who, name):
    farm.states = []
    for i in range(2):
        if i:
            time.sleep(0.05)  # a later time stamp than the first job's, on any clock resolution
            (farm.repo / "b.txt").write_text("b, edited between the jobs\n")
        send_task(farm, who, [[PY, "-c", COUNT]], outputs=["build/state.json"], build=name)
        _done(farm, 0)
        farm.states.append(json.loads((farm.got / "outputs" / "build" / "state.json").read_text()))
    farm.build = name


@then("the second job counted 2, a.txt kept its time stamp and b.txt got a newer one")
def _incremental(farm):
    first, second = farm.states
    assert (first["n"], second["n"]) == (1, 2), farm.states
    assert second["a"] == first["a"], farm.states
    assert second["b"] > first["b"], farm.states


@then("the build's tree holds only its build folder after the jobs")
def _only_build(farm):
    src = farm.tmp / "work-box" / "builds" / farm.build / "src"
    end = time.time() + 5
    while time.time() < end and sorted(p.name for p in src.iterdir()) != ["build"]:
        time.sleep(0.1)
    assert sorted(p.name for p in src.iterdir()) == ["build"]
    assert json.loads((src.parent / "manifest.json").read_text())["build_dir"] == "build"


@given("a git checkout with a one-file CMake project")
def _cmake_repo(farm):
    if not (shutil.which("cmake") and shutil.which("ninja")):
        pytest.skip("needs cmake and ninja on PATH")
    farm.repo = make_repo(
        farm.tmp / "repo",
        {
            ".gitignore": "build/\n",
            "CMakeLists.txt": (
                "cmake_minimum_required(VERSION 3.10)\nproject(t C)\nadd_executable(hello main.c)\n"
            ),
            "main.c": "int main(void) { return 0; }\n",
        },
    )


@when(parsers.parse('"{who}" configures and builds it in the build "{name}", then builds it again'))
def _cmake_twice(farm, who, name):
    send_task(
        farm,
        who,
        [["cmake", "-S", ".", "-B", "build", "-G", "Ninja"], ["cmake", "--build", "build"]],
        build=name,
    )
    _done(farm, 0)
    farm.logs = [(farm.got / "task.log").read_text()]
    send_task(farm, who, [["cmake", "--build", "build"]], build=name)
    _done(farm, 0)
    farm.logs.append((farm.got / "task.log").read_text())


@when(parsers.parse('"{who}" sends a task job from it that prints one line of {n:d} kB and then "{text}"'))
def _send_long_line(farm, who, n, text):
    farm.long = n * 1000
    code = f"import sys; sys.stdout.write('x' * {farm.long} + '\\n'); sys.stdout.flush(); print({text!r})"
    send_task(farm, who, [[PY, "-c", code]])


@then(parsers.parse('the log holds the whole long line and then "{text}"'))
def _long_line_logged(farm, text):
    lines = (farm.got / "task.log").read_text().splitlines()
    assert "x" * farm.long in lines, [len(x) for x in lines]
    assert lines.index("x" * farm.long) < lines.index(text), lines[-3:]


@then("the first build compiled the program and the second had no work to do")
def _cmake_checked(farm):
    first, second = farm.logs
    assert "Linking C executable hello" in first, first
    assert "no work to do" in second and "Building C object" not in second, second


@given(parsers.parse('a worker "{name}" that takes task jobs running "{commands}" behind a CPU lock command'))
def _locked_worker(farm, name, commands):
    farm.cpu_log = farm.tmp / "cpu-lock.log"
    _record_locks(farm)
    farm.add_worker(
        name, "stub gpu a", cpu_slot=True, task_jobs=True, task_commands=commands.split(","),
        cpu_lock_command=[sys.executable, LOCKWRAP, str(farm.cpu_log), "0"],
    )  # fmt: skip


def _record_locks(farm):
    """Record every farm lock the coordinator takes (name, seconds)."""
    farm.lock_names = []
    acquire = farm.coord.locks.acquire

    async def recording(lock, label, max_s):
        farm.lock_names.append((lock, max_s))
        return await acquire(lock, label, max_s)

    farm.coord.locks.acquire = recording


@given(
    parsers.parse(
        'a worker "{name}" that takes task jobs with a {m:f} minute ceiling behind a CPU lock command that '
        "waits {n:d} seconds"
    )
)
def _slow_queue(farm, name, m, n):
    farm.cpu_log = farm.tmp / "cpu-lock.log"
    farm.add_worker(
        name, "stub gpu a", limits={"max_minutes": m}, cpu_slot=True, task_jobs=True, task_commands=[PY],
        cpu_lock_command=[sys.executable, LOCKWRAP, str(farm.cpu_log), str(n)],
    )  # fmt: skip


@when(parsers.parse('"{who}" sends a task job from it with two commands'))
def _two_commands(farm, who):
    send_task(farm, who, [[PY, "-c", "print('one')"], [PY, "-c", "print('two')"]])


@then('the farm lock "cpu:box" was held for it and the CPU lock command wrapped the runner once')
def _turns(farm):
    assert any(name == "cpu:box" for name, _ in farm.lock_names), farm.lock_names
    lines = [x for x in farm.cpu_log.read_text().splitlines() if "runner.py" in x]
    assert len(lines) == 1, farm.cpu_log.read_text()
    log = (farm.got / "task.log").read_text()
    assert "step 1 of 2" in log and "step 2 of 2" in log and "one" in log and "two" in log


@when(parsers.parse('"{who}" sends a task job from it that sleeps for a minute'))
def _send_sleeper(farm, who):
    farm.pid = farm.tmp / "task.pid"
    code = f"import os, time; open({str(farm.pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    send_task(farm, who, [[PY, "-c", code]])


@when("the task's command has started")
def _started(farm):
    end = time.time() + 20
    while time.time() < end and not farm.pid.exists():
        time.sleep(0.1)
    assert farm.pid.exists(), farm.job_info(farm.who, farm.jobs[0])
    time.sleep(0.3)


@when(parsers.parse('"{who}" cancels the task job'))
def _cancel(farm, who):
    farm.call(client.cancel, who, farm.jobs[0])


@then("the task job is cancelled and its command is gone")
def _cancelled(farm):
    assert farm.wait_state(farm.who, farm.jobs[0], ("cancelled",))["state"] == "cancelled"
    pid = int(farm.pid.read_text())
    end = time.time() + 5
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    raise AssertionError("the task's command is still running")


# --- records of the other jobs, and the settings ------------------------------------------------------------


@then(
    "the CPU and dry-run specs, their worker specs, command lines and rows, a GPU row and a hello without "
    "task jobs equal the recorded ones"
)
def _unchanged(tmp_path):
    # recorded from the code before task jobs existed (2026-12-05, commit b62d7f0), not from the code under
    # test
    parsed = cli._parser().parse_args
    base = [
        "submit",
        "b.json",
        "--profile",
        "bluetooth",
        "--set",
        "mesh_preset=medium",
        "--device",
        "win-egpu",
    ]
    cpu = cli._spec(parsed([*base, "--cpu"]))
    assert json.dumps(cpu, sort_keys=True) == (
        '{"bodies": {}, "cpu": true, "geoms": {}, "parts": {}, "pin": "win-egpu", "profile": "bluetooth", '
        '"refine": [], "sets": {"mesh_preset": "medium"}}'
    )
    v = jobs.validate(cpu, None, LIMITS)
    assert json.dumps(jobs.worker_spec(v, ("checkpoint", "fingerprint")), sort_keys=True) == (
        '{"bodies": {}, "cpu": true, "geoms": {}, "ground_nets": [], "nets": [], "parts": {}, '
        '"profile": "bluetooth", "refine": [], "sets": {"mesh_preset": "medium"}}'
    )
    assert jobs.build_argv("emfdtd", "in.json", v, "run", "cpu", checkpoint=("ck", 300, False)) == [
        "emfdtd", "in.json", "--profile", "bluetooth", "--set", "mesh_preset=medium", "--cpu",
        "--project-dir", "run", "--checkpoint-dir", "ck", "--checkpoint-every", "300",
    ]  # fmt: skip
    dry = cli._spec(parsed([*base, "--dry-run", "--mesh-edges"]))
    assert json.dumps(dry, sort_keys=True) == (
        '{"bodies": {}, "cpu": true, "dry_run": true, "geoms": {}, "mesh_edges": true, "parts": {}, '
        '"pin": "win-egpu", "profile": "bluetooth", "refine": [], "sets": {"mesh_preset": "medium"}}'
    )
    d = jobs.validate(dry, None, LIMITS)
    assert json.dumps(jobs.worker_spec(d, ("checkpoint", "fingerprint")), sort_keys=True) == (
        '{"bodies": {}, "cpu": true, "dry_run": true, "geoms": {}, "ground_nets": [], "mesh_edges": true, '
        '"nets": [], "parts": {}, "profile": "bluetooth", "refine": [], "sets": {"mesh_preset": "medium"}}'
    )
    assert jobs.build_dry_run_argv("emfdtd", "in.json", d, "run", "run/mesh.edges") == [
        "emfdtd", "in.json", "--profile", "bluetooth", "--set", "mesh_preset=medium", "--cpu", "--dry-run",
        "--json", "--mesh-edges", "run/mesh.edges", "--project-dir", "run",
    ]  # fmt: skip
    s = Scheduler()
    row = s.submit("client:a", {"cpu": True, "dry_run": True}, "0" * 64, 1, "l", 0.0).public()
    row.pop("job")
    assert json.dumps(row, sort_keys=True) == (
        '{"attempts": 0, "checkpoint_step": null, "cpu": true, "device": null, "dry_run": true, '
        '"label": "l", "owner": "client:a", "percent": null, "progress": "", "reason": "", "started": null, '
        '"state": "receiving", "worker": null}'
    )
    row = s.submit("client:a", {}, "0" * 64, 1, "l", 0.0).public()
    row.pop("job")
    assert json.dumps(row, sort_keys=True) == (
        '{"attempts": 0, "checkpoint_step": null, "device": null, "label": "l", "owner": "client:a", '
        '"percent": null, "progress": "", "reason": "", "started": null, "state": "receiving", '
        '"worker": null}'
    )
    hello = _worker(tmp_path, cpu_slot=True).hello([])
    assert set(hello) == HELLO_KEYS and hello["features"] == ["checkpoint", "fingerprint"]
    # the scheduler's device rows of a worker that takes no task jobs carry no new key
    s.worker_hello("w", [cpu_slot()], 0.0, features=["checkpoint"])
    assert "task" not in s.device_listing()[0] and "capabilities" not in s.device_listing()[0]


@then(
    "the agent accepts task_jobs with its commands, leaves the keys out when they are off, and the window "
    "round-trips them"
)
def _agent_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))
    base = {"solver": STUB, "devices": ["stub"], "turn": {"mode": "none"}, "cpu_slot": True}
    on = agent.validate(
        {**base, "task_jobs": True, "task_commands": ["cmake", "python3"], "task_capabilities": ["msvc"],
         "task_wrapper": ["cmd", "/c", "devshell.cmd"], "task_env": {"PATH": "/opt/bin"}}
    )  # fmt: skip
    assert (on["task_jobs"], on["task_commands"], on["task_capabilities"]) == (
        True,
        ["cmake", "python3"],
        ["msvc"],
    )
    assert on["task_wrapper"] == ["cmd", "/c", "devshell.cmd"] and on["task_env"] == {"PATH": "/opt/bin"}
    off = agent.validate(base)
    assert not [k for k in off if k.startswith("task_")], off
    for bad in (
        {**base, "task_jobs": "yes", "task_commands": ["cmake"]},
        {**base, "task_jobs": True},
        {**base, "task_commands": ["cmake"]},
        {**{k: v for k, v in base.items() if k != "cpu_slot"}, "task_jobs": True, "task_commands": ["cmake"]},
        {**base, "task_jobs": True, "task_commands": ["C:\\bin\\cmake.exe"]},
    ):
        with pytest.raises(agent.AgentError):
            agent.validate(bad)
    args = cli._parser().parse_args(
        ["agent", "configure", "--solver", STUB, "--device", "stub", "--no-lock", "--cpu-slot", "--task-jobs",
         "--task-commands", "cmake, python3", "--task-wrapper", "cmd /c devshell.cmd"]
    )  # fmt: skip
    flags = agent.validate(agent.config_from_args(args))
    assert flags["task_commands"] == ["cmake", "python3"] and flags["task_wrapper"] == [
        "cmd",
        "/c",
        "devshell.cmd",
    ]
    window = agent.validate(Settings.from_json(on).to_json())  # the window fills its own default limits
    assert {k: v for k, v in window.items() if k.startswith("task_")} == {
        k: v for k, v in on.items() if k.startswith("task_")
    }
    assert not [k for k in Settings.from_json(off).to_json() if k.startswith("task_")]
    agent.save(on)  # `worker --from-agent` reads agent.json
    worker_args = cli._args_from_agent(cli._parser().parse_args(["worker", "--from-agent"]))
    assert worker_args.task_jobs is True and worker_args.task_commands == "cmake,python3"
    assert worker_args.task_wrapper == ["cmd", "/c", "devshell.cmd"] and worker_args.task_env == {
        "PATH": "/opt/bin"
    }
    # configuring again with flags keeps task_env (no flag sets it), as long as task jobs stay on
    assert agent.validate(agent.config_from_args(args))["task_env"] == {"PATH": "/opt/bin"}
