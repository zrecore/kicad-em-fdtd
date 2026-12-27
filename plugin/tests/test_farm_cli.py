import argparse
import io
import json

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, config

scenarios("features/farm_cli.feature")


@pytest.fixture
def ctx():
    return {}


@given("a clean farm home")
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))


@given("the Python has no TLS 1.3")
def _no_tls13(monkeypatch):
    monkeypatch.setattr(cli.pki.ssl, "HAS_TLSv1_3", False)


@when(parsers.parse('the user runs "{command}" and answers "{answer}"'))
def _run(ctx, command, answer):
    out = io.StringIO()
    ctx["rc"] = cli.main(command.split(), stdin=io.StringIO(answer + "\n"), out=out)
    ctx["out"] = out.getvalue()


@then("the command fails")
def _fails(ctx):
    assert ctx["rc"] != 0


@then(parsers.parse('the command succeeds and the output mentions "{text}"'))
def _ok(ctx, text):
    assert ctx["rc"] == 0 and text in ctx["out"]


@then("the coordinator is off")
def _coord_off():
    assert config.enabled("coordinator") is False


@then("the coordinator is on and the worker is off")
def _coord_on():
    assert config.enabled("coordinator") is True and config.enabled("worker") is False


@then("the worker is on")
def _worker_on():
    assert config.enabled("worker") is True


@then("the status says every role is off")
def _status(ctx):
    assert json.loads(ctx["out"])["enabled"] == {"coordinator": False, "worker": False, "client": False}


@then("starting the worker with only a solver and a device exits with the turn message")
def _worker_needs_turn():
    with pytest.raises(SystemExit) as e:
        cli.main(["worker", "--solver", "emfdtd", "--device", "rtx"])
    assert "exactly one of" in str(e.value) and "--lock-command" in str(e.value)


@given("the client role is on and a coordinator address is stored but no identity exists")
def _no_identity(tmp_path):
    config.set_enabled("client", True)
    (config.home() / "coordinator.json").write_text('{"host": "127.0.0.1", "port": 7420}')


@when(parsers.parse('the user runs the command "{command}"'))
def _run_raw(ctx, command):
    try:
        cli.main(command.split(), stdin=io.StringIO(""), out=io.StringIO())
    except SystemExit as e:
        ctx["exit"] = str(e.code)


@then("it exits with a one-line message saying there is no client identity")
def _one_line(ctx):
    assert ctx["exit"].startswith("error:") and "no client identity" in ctx["exit"]
    assert "\n" not in ctx["exit"]


def _all_parsers(parser, path="emfdtd-farm"):
    """Every parser under parser with its command path: itself and each subcommand's, recursively."""
    found = [(path, parser)]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                found += _all_parsers(sub, path + " " + name)
    return found


@when("the help of every farm command and subcommand is formatted")
def _format_all_help(ctx):
    """Formats each parser's help as --help does; records the commands whose help raises (argparse %-formats
    help text, so a bare % breaks it)."""
    ctx["help_errors"] = []
    for path, p in _all_parsers(cli._parser()):
        try:
            p.format_help()
        except (TypeError, ValueError, KeyError) as e:
            ctx["help_errors"].append(f"{path}: {e}")
    ctx["help_count"] = len(_all_parsers(cli._parser()))


@then("every help text formats")
def _all_help_ok(ctx):
    assert ctx["help_count"] > 10, ctx["help_count"]
    assert not ctx["help_errors"], ctx["help_errors"]
