"""The coordinator's code digest (docs/lessons.md 11): taken at start, compared at each status request, and
the warning `queue` prints."""

import io

import pytest
from pytest_bdd import given, scenarios, then, when

from emfdtd_plugin.farm import cli, client, config, solver_rev

scenarios("features/farm_coordinator_code.feature")


@pytest.fixture
def pkg(tmp_path):
    """A scratch folder standing in for a package, and the digests read from it."""
    return {"dir": tmp_path / "pkg", "digests": []}


@given("a folder with two Python files")
def _folder(pkg):
    """a.py and b.py; the first digest is taken."""
    pkg["dir"].mkdir()
    (pkg["dir"] / "a.py").write_text("x = 1\n")
    (pkg["dir"] / "b.py").write_text("y = 2\n")
    pkg["digests"].append(solver_rev.code_digest(pkg["dir"]))


@when("one of them is edited")
def _edit(pkg):
    """b.py changes by one character."""
    (pkg["dir"] / "b.py").write_text("y = 3\n")


@then("the folder's code digest changes")
def _changed(pkg):
    """A new digest differs from the first, and reading again gives the same new one."""
    now = solver_rev.code_digest(pkg["dir"])
    assert now and now != pkg["digests"][0]
    assert solver_rev.code_digest(pkg["dir"]) == now


@given("a farm with a coordinator whose files change after it starts")
def _changing(farm):
    """The farm fixture's coordinator, with a digest that differs from the one it took at start."""
    farm.coord.code_digest = lambda: "changed-on-disk"


def _coordinator_info(farm):
    """The `coordinator` part of a status reply, asked as alice."""
    return farm.call(client.status, "alice").get("coordinator") or {}


@then("the status reply says the coordinator's code has not changed")
def _same(farm):
    """code_changed is False and the start time is there."""
    info = _coordinator_info(farm)
    assert info.get("code_changed") is False and info.get("started"), info


@then("the status reply says the coordinator's code has changed")
def _differs(farm):
    """code_changed is True."""
    info = _coordinator_info(farm)
    assert info.get("code_changed") is True, info


@when("queue runs against a coordinator whose code changed", target_fixture="said")
def _queue(tmp_path, monkeypatch, capsys):
    """`queue` with a stand-in status whose coordinator reports changed code; returns stdout and stderr."""
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "home"))
    config.set_enabled("client", True)

    async def fake_status(bundle, host, port):
        return {"jobs": [], "devices": [], "locks": [],
                "coordinator": {"started": 1796500000.0, "code_changed": True}}  # fmt: skip

    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: {})
    monkeypatch.setattr(cli.client, "status", fake_status)
    out = io.StringIO()
    capsys.readouterr()
    assert cli.main(["queue"], out=out) == 0
    return out.getvalue(), capsys.readouterr().err


@then("it warns that the coordinator runs older code than its files and to restart it when idle")
def _warned(said):
    """The warning is on stderr, names the lesson and the cure."""
    _, err = said
    for part in ("coordinator runs older code than its files", "restart", "lessons.md 11"):
        assert part in err, (part, err)
