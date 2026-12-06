import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

scenarios("features/farm_cli_e2e.feature")

TOOL = str(Path(__file__).resolve().parent.parent / "tools" / "emfdtd_farm.py")
STUB = str(Path(__file__).parent / "farm_stub" / "stub_solver.py")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Machines:
    def __init__(self, tmp):
        self.tmp = tmp
        self.homes = {n: tmp / n for n in ("coord", "worker", "client")}
        self.procs = []
        self.out = {}

    def run(self, who, *args, timeout=60, input=None):
        env = {**os.environ, "EMFDTD_FARM_HOME": str(self.homes[who])}
        r = subprocess.run([sys.executable, TOOL, *args], env=env, capture_output=True, text=True,
                           timeout=timeout, input=input)  # fmt: skip
        assert r.returncode == 0, f"{who} {args}: {r.stdout}\n{r.stderr}"
        return r.stdout

    def spawn(self, who, *args):
        env = {**os.environ, "EMFDTD_FARM_HOME": str(self.homes[who])}
        p = subprocess.Popen([sys.executable, "-u", TOOL, *args], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)  # fmt: skip
        self.procs.append(p)
        return p

    def close(self):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


@pytest.fixture
def m(tmp_path):
    machines = Machines(tmp_path)
    yield machines
    machines.close()


def _read_until(proc, pattern, timeout=15):
    end = time.time() + timeout
    seen = ""
    while time.time() < end:
        line = proc.stdout.readline()
        seen += line
        if re.search(pattern, line):
            return seen
    raise AssertionError(f"never saw {pattern!r}; got:\n{seen}")


def _invite(m, name, role):
    port = free_port()
    p = m.spawn("coord", "invite", name, "--role", role, "--listen", "127.0.0.1", "--port", str(port))
    text = _read_until(p, r"listening on")
    code = re.search(r"code:\s+(\S+)", text).group(1)
    fp = re.search(r"fingerprint:\s+(\S+)", text).group(1)
    return p, port, code, fp


@given("three machines with their own farm folders")
def _machines(m):
    assert len(m.homes) == 3


@when("the coordinator machine enables its role, initialises and opens an invitation for a worker")
def _setup_coord(m):
    m.run("coord", "enable", "coordinator", "--yes")
    m.run("coord", "init", "--host", "127.0.0.1")
    m.serve_port = free_port()
    m.invite = _invite(m, "gpu-box", "worker")


@when("the worker machine enrols with that code and fingerprint")
def _enrol_worker(m):
    p, port, code, fp = m.invite
    m.run("worker", "enable", "worker", "--yes")
    out = m.run("worker", "enroll", f"127.0.0.1:{port}", "--fingerprint", fp, "--code", code,
                "--coordinator", f"127.0.0.1:{m.serve_port}")  # fmt: skip
    assert "enrolled as worker" in out
    p.wait(15)


@when("the coordinator opens an invitation for a client and the client machine enrols")
def _enrol_client(m):
    p, port, code, fp = _invite(m, "alice", "client")
    m.run("client", "enable", "client", "--yes")
    out = m.run("client", "enroll", f"127.0.0.1:{port}", "--fingerprint", fp, "--code", code,
                "--coordinator", f"127.0.0.1:{m.serve_port}")  # fmt: skip
    assert "enrolled as client" in out
    p.wait(15)


@when("the coordinator serves and the worker connects out")
def _serve(m):
    p = m.spawn("coord", "serve", "--listen", "127.0.0.1", "--port", str(m.serve_port))
    _read_until(p, r"listening on")
    # a worker makes no Vulkan call to connect: record its devices once first
    out = m.run("worker", "devices", "--solver", STUB, "--save", "--device", "stub gpu a", "--no-lock")
    assert "recorded 1 device" in out
    m.spawn("worker", "worker", "--solver", STUB, "--device", "stub gpu a", "--no-lock")
    time.sleep(1.5)


@when("the client submits a sweep of 2 values and waits for the results")
def _submit(m):
    snap = m.tmp / "board.json"
    snap.write_text(json.dumps({"stub": {}}))
    m.dest = m.tmp / "results"
    m.out["submit"] = m.run("client", "submit", str(snap), "--profile", "bluetooth", "--sweep",
                            "mesh_preset=coarse,medium", "--wait", str(m.dest), timeout=120)  # fmt: skip


@then("the client has the results of both jobs")
def _results(m):
    runs = sorted(p for p in m.dest.iterdir() if p.is_dir())
    assert len(runs) == 2
    for r in runs:
        assert (r / "s11.s1p").exists() and (r / "summary.txt").exists()
    texts = sorted((r / "settings.json").read_text() for r in runs)
    assert "mesh_preset=coarse" in texts[0] and "mesh_preset=medium" in texts[1]
    assert m.out["submit"].count(" done") == 2


@then("the coordinator lists the two enrolled devices")
def _members(m):
    out = m.run("coord", "members")
    assert "worker:gpu-box" in out and "client:alice" in out


@then("revoking the worker removes it from the farm")
def _revoke(m):
    out = m.run("coord", "revoke", "worker", "gpu-box")
    assert "revoked" in out
    assert "(removed)" in m.run("coord", "members")


# --- SIGTERM gives a held turn back ------------------------------------------------------------------------

GATE_HOLD = str(Path(__file__).parent / "farm_stub" / "gate_hold.py")
GATE_RELEASE = str(Path(__file__).parent / "farm_stub" / "gate_release.py")


@when("the coordinator serves with a gate for the worker and the worker relies on the coordinator's turn")
def _serve_gated(m):
    log = m.tmp / "gate.log"
    label = "{worker}-{job}-{lease}"
    flag = str(m.tmp / "gate-flag") + "-" + label
    gate = {
        "gpu-box": {
            "hold": [sys.executable, GATE_HOLD, str(log), label, flag],
            "release": [sys.executable, GATE_RELEASE, str(log), label, flag],
        }
    }
    (m.homes["coord"] / "gates.json").write_text(json.dumps(gate))
    # the devices the worker offers are recorded once, as a real worker does while it holds a turn
    m.run("worker", "devices", "--solver", STUB, "--save", "--device", "stub gpu a", "--no-lock")
    m.serve_proc = m.spawn("coord", "serve", "--listen", "127.0.0.1", "--port", str(m.serve_port))
    _read_until(m.serve_proc, r"listening on")
    m.spawn("worker", "worker", "--solver", STUB, "--device", "stub gpu a", "--turn-from-coordinator")
    time.sleep(1.5)
    m.gate_log = log


@when("the client submits a job whose solver hangs")
def _submit_hang(m):
    m.pid_file = m.tmp / "solver.pid"
    snap = m.tmp / "hang.json"
    snap.write_text(json.dumps({"stub": {"hang": True, "pid_file": str(m.pid_file)}}))
    m.run("client", "submit", str(snap), "--profile", "bluetooth", "--label", "hang")


@when("the coordinator is holding the turn for the running job")
def _holding(m):
    end = time.time() + 30
    while time.time() < end:
        held = m.gate_log.exists() and any(x.startswith("hold ") for x in m.gate_log.read_text().splitlines())
        if held and m.pid_file.exists():
            return
        time.sleep(0.1)
    raise AssertionError("the job never started under a held turn")


@when("the coordinator is sent SIGTERM")
def _sigterm(m):
    m.serve_proc.send_signal(signal.SIGTERM)


@then(parsers.parse("the coordinator exits cleanly within {n:d} seconds"))
def _exits(m, n):
    assert m.serve_proc.wait(n) == 0
    assert "stopping: giving back any GPU turn" in m.serve_proc.stdout.read()


@then("the turn was released and its hold command ended")
def _released(m):
    kinds = [x.split()[0] for x in m.gate_log.read_text().splitlines()]
    assert kinds == ["hold", "release", "hold-exit"], kinds


# --- a dry run on a CPU slot, from the command line (docs/farm.md, "CPU jobs") ---------------------------


@when("the coordinator serves and the worker connects out offering a CPU slot")
def _serve_cpu(m):
    p = m.spawn("coord", "serve", "--listen", "127.0.0.1", "--port", str(m.serve_port))
    _read_until(p, r"listening on")
    m.run("worker", "devices", "--solver", STUB, "--save", "--device", "stub gpu a", "--no-lock")
    m.spawn("worker", "worker", "--solver", STUB, "--device", "stub gpu a", "--no-lock", "--cpu-slot")
    time.sleep(1.5)


@when("the client submits a dry run with mesh edges and waits for the result")
def _submit_dry(m):
    snap = m.tmp / "board.json"
    snap.write_text(json.dumps({"stub": {}}))
    m.dest = m.tmp / "results"
    m.out["submit"] = m.run("client", "submit", str(snap), "--profile", "bluetooth", "--dry-run",
                            "--mesh-edges", "--wait", str(m.dest), timeout=120)  # fmt: skip


@then("the client has the dry run's JSON, its notes and the edges file")
def _dry_results(m):
    runs = [p for p in m.dest.iterdir() if p.is_dir()]
    assert len(runs) == 1 and " done" in m.out["submit"], m.out["submit"]
    assert json.loads((runs[0] / "dry_run.json").read_text())["mode"] == "dry_run"
    assert "CHECK antenna" in (runs[0] / "run.log").read_text()
    assert (runs[0] / "mesh.edges").read_text().startswith("#x")


@then("the queue lists the worker's CPU slot next to its GPU")
def _queue_cpu(m):
    rows = [x for x in m.run("client", "queue").splitlines() if x.startswith("  gpu-box")]
    assert any("CPU (" in x for x in rows) and any("Stub GPU A" in x for x in rows), rows
    devices = json.loads(m.run("client", "queue", "--json"))["devices"]
    assert sorted(d["kind"] for d in devices) == ["cpu", "gpu"], devices


# --- a task job from the command line (docs/farm.md, "Task jobs") -------------------------------------------

# git without the person's own configuration (signing, hooks), for the checkout the scenario makes
GIT_ENV = {
    **os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}  # fmt: skip
TASK_CODE = (
    "import os; os.makedirs('out', exist_ok=True); "
    "open('out/result.txt', 'w').write(open('data/in.txt').read().upper())"
)


def _git(repo, *args):
    """Run git in `repo` without the person's configuration; returns stdout."""
    return subprocess.run(
        ["git", *args], cwd=str(repo), env=GIT_ENV, capture_output=True, check=True
    ).stdout.decode()


@when(
    parsers.parse('the coordinator serves and the worker connects out taking task jobs running "{commands}"')
)
def _serve_tasks(m, commands):
    p = m.spawn("coord", "serve", "--listen", "127.0.0.1", "--port", str(m.serve_port))
    _read_until(p, r"listening on")
    m.run("worker", "devices", "--solver", STUB, "--save", "--device", "stub gpu a", "--no-lock")
    m.spawn(
        "worker", "worker", "--solver", STUB, "--device", "stub gpu a", "--no-lock", "--cpu-slot",
        "--task-jobs", "--task-commands", commands,
    )  # fmt: skip
    time.sleep(1.5)


@when("the client has a checkout with a commit, an untracked input file and an ignored file")
def _checkout(m):
    repo = m.tmp / "checkout"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("secret.txt\nout/\n")
    (repo / "README").write_text("a checkout\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "start")
    (repo / "data").mkdir()
    (repo / "data" / "in.txt").write_text("not committed yet\n")
    (repo / "secret.txt").write_text("ignored, never sent\n")
    m.repo = repo


def _run_status(m, who, *args):
    """Run the tool on machine `who` and return (exit code, stdout, stderr) without asserting success."""
    env = {**os.environ, "EMFDTD_FARM_HOME": str(m.homes[who])}
    r = subprocess.run([sys.executable, TOOL, *args], env=env, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


@then("the client's task is refused because it has no task grant")
def _no_grant(m):
    code, out, err = _run_status(
        m, "client", "task", "--source", str(m.repo), "--", "python3", "-c", TASK_CODE
    )
    assert code != 0 and "may not task" in err and "policy.json" in err, (code, out, err)


@then("listing the files of a task sends nothing and shows the untracked file but not the ignored one")
def _list_files(m):
    out = m.run("client", "task", "--list-files", "--source", str(m.repo))
    assert out.split() == [".gitignore", "README", "data/in.txt"], out
    assert json.loads(m.run("client", "queue", "--json"))["jobs"] == []


@when("the coordinator grants the client task jobs in its policy file")
def _grant(m):
    path = m.homes["coord"] / "policy.json"
    data = json.loads(path.read_text())
    data["devices"]["client:alice"]["may"].append("task")
    path.write_text(json.dumps(data))  # read again at every request: no restart


@when("the client sends a task from the checkout that reads the untracked file and waits for the result")
def _send_task(m):
    m.dest = m.tmp / "task-results"
    m.out["task"] = m.run(
        "client", "task", "--source", str(m.repo), "--output", "out/result.txt", "--json", "--wait",
        str(m.dest), "--", "python3", "-c", TASK_CODE, timeout=120,
    )  # fmt: skip


@then("the client has the task's output, its log and its record with the checkout's base revision")
def _task_results(m):
    lines = m.out["task"].splitlines()
    sent = json.loads(lines[0])
    job = sent["jobs"][0]
    assert sent["base"] == _git(m.repo, "rev-parse", "HEAD").strip()
    assert "done: exit status 0" in lines[-1], lines
    got = m.dest / job
    assert (got / "outputs" / "out" / "result.txt").read_text() == "NOT COMMITTED YET\n"
    record = json.loads((got / "task.json").read_text())
    assert (record["base"], record["tree"], record["patch_sha256"]) == (
        sent["base"], sent["tree"], sent["patch_sha256"]
    )  # fmt: skip
    assert record["exit_status"] == 0 and "step 1 of 1: python3 -c" in (got / "task.log").read_text()


@then("the queue lists the worker's CPU slot with what it offers task jobs")
def _queue_tasks(m):
    rows = [x for x in m.run("client", "queue").splitlines() if "CPU (" in x]
    assert rows and "task jobs: " in rows[0] and "python3" in rows[0], rows
    cpu = next(d for d in json.loads(m.run("client", "queue", "--json"))["devices"] if d["kind"] == "cpu")
    assert cpu["task"] is True and "python3" in cpu["capabilities"], cpu
    jobs_ = json.loads(m.run("client", "queue", "--json"))["jobs"]
    assert jobs_ and jobs_[-1]["task"] is True and jobs_[-1]["label"].startswith("task: python3 -c"), jobs_
