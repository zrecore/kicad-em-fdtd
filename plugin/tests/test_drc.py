"""Steps of features/drc.feature: kicad-cli is a stand-in, so nothing here needs KiCad."""

import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from kipy.proto.board import board_types_pb2
from kipy.proto.board.board_types_pb2 import BoardLayer
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin import actions, drc, kicad_reader

scenarios("features/drc.feature")

UUID = "aac29d70-ff4c-4bbb-9457-634dbe637b9f"
NETS = {UUID: "ANT"}
FOREIGN = {  # an invented report, worded as a translated KiCad would
    "ignored_checks": [],
    "unconnected_items": [
        {
            "type": "unconnected_items",
            "description": "Fehlende Verbindung zwischen Elementen",
            "items": [{"description": "Pad 1", "uuid": UUID, "pos": {"x": 12.4, "y": 30.1}}],
        }
    ],
    "violations": [],
}


DEAD = subprocess.Popen(["true"] if os.name != "nt" else ["cmd", "/c", "exit"])
DEAD.wait()
DEAD = DEAD.pid  # a process that has ended

FILES = ["board.kicad_dru", "board.kicad_pcb", "board.kicad_pro", "board.kicad_sch", "sub/sheet.kicad_sch"]


class Tool:
    """A stand-in for kicad-cli: writes the report it is given, and litter into the board's folder as the
    real one does (lock and preference files). Remembers the files it was given."""

    def __init__(
        self,
        report=FOREIGN,
        code=0,
        text=None,
        hang=False,
        forbidden=False,
        refill=None,
        refill_code=0,
        refill_hangs=False,
    ):
        self.report, self.code, self.text, self.hang, self.given = report, code, text, hang, None
        self.forbidden = forbidden
        self.watch = None  # a result file to look at while the tool works
        # what a refill that is saved makes of a board's text (None: leaves it as it is), and its exit code
        self.refill, self.refill_code, self.refilled = refill, refill_code, None
        self.refill_hangs = refill_hangs  # the refill alone does not end in time; the limit it was given
        self.refill_limit = None

    def __call__(self, command, cwd, timeout, capture_output, check):
        """What subprocess.run would do with this command."""
        if self.forbidden:
            raise PermissionError("not allowed")
        if self.hang:
            raise subprocess.TimeoutExpired(command, timeout)
        board = Path(command[-1])
        if "--save-board" in command:  # the refill that is compared with the open board's fill
            return self._refill(command, board, timeout)
        self.given = sorted(
            p.relative_to(board.parent).as_posix() for p in board.parent.rglob("*") if p.is_file()
        )
        self.judged = board
        self.judged_text = board.read_text()
        self.command, self.seen = command, drc.load(self.watch) if self.watch else {}
        (board.parent / "~board.kicad_pcb.lck").write_text("lock")
        board.write_text("overwritten by the tool")
        if self.text is not None:
            Path(command[command.index("--output") + 1]).write_text(self.text)
        elif self.report is not None:
            Path(command[command.index("--output") + 1]).write_text(json.dumps(self.report))
        return subprocess.CompletedProcess(command, self.code)

    def _refill(self, command, board, timeout):
        """A refill saved into the board it is given: only ever with the refill, on a copy."""
        assert "--refill-zones" in command
        self.refilled, self.refill_command = board, command
        if self.refill_hangs:
            self.refill_limit = timeout
            raise subprocess.TimeoutExpired(command, timeout)
        if self.refill is not None:
            board.write_text(self.refill(board.read_text()))
        (board.parent / "~board.kicad_pcb.lck").write_text("lock")
        Path(command[command.index("--output") + 1]).write_text(json.dumps(self.report))
        return subprocess.CompletedProcess(command, self.refill_code)


@pytest.fixture
def context():
    """What the steps of one scenario share."""
    return {"started": []}


def _state(root):
    """Every file below `root` with its bytes and times."""
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file() and "em-fdtd" not in p.parts
    }


def _start(context, filled=(), open_text=None):
    """Starts a check as the plugin does, with a spawn that only remembers; `filled`: the ids of the zones
    that hold copper in the open board; `open_text`: the open board as KiCad hands it over (None: the saved
    file is checked)."""
    context["started"].clear()

    def spawn(command, **how):
        """Remembers the command; the check must outlive the action's process and print nowhere."""
        assert how["start_new_session"] is True and how["stdout"] == subprocess.DEVNULL
        context["started"].append(command)

    key = drc.start(
        context["board"],
        context["work"],
        "kicad-cli",
        NETS,
        "worker.py",
        spawn,
        filled=filled,
        open_text=open_text,
    )
    context["key"] = key


def _file(context, key=None):
    """Where the result of the last start (or of a key) is."""
    return drc.result_path(context["work"], key or context["key"])


def _result(context, key=None):
    """The result file as the window reads it."""
    return drc.load(_file(context, key))


def _job(context):
    """The job file of the last start."""
    return _file(context).with_name(context["key"] + ".job.json")


@given("a project with a board, a schematic sheet in a subfolder and custom rules")
def _project(context, tmp_path):
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    (root / "em-fdtd").mkdir()
    (root / "board-backups").mkdir()
    for name in ("board.kicad_pcb", "board.kicad_pro", "board.kicad_dru", "sub/sheet.kicad_sch", "other.txt"):
        (root / name).write_text(name)
    (root / "board.kicad_sch").write_text('(property "Sheetfile" "sub/sheet.kicad_sch")')
    (root / "board-backups" / "old.kicad_sch").write_text("old")
    context.update(root=root, board=root / "board.kicad_pcb", work=root / "em-fdtd")


@given("a project folder without the board's file")
def _unsaved(context, tmp_path):
    context.update(board=tmp_path / "board.kicad_pcb", work=tmp_path / "em-fdtd")


@given("a project whose check is running")
def _running(context, tmp_path):
    _project(context, tmp_path)
    _start(context)


@given("a project whose check is done")
def _done(context, tmp_path):
    _running(context, tmp_path)
    drc.work_on(_job(context), Tool())
    assert _result(context)["state"] == "done"


@given("a project whose check failed")
def _failed(context, tmp_path):
    _running(context, tmp_path)
    drc.work_on(_job(context), Tool(code=3))
    assert _result(context)["state"] == "failed"


@given("a report in another language with an unconnected pad of net ANT at 12.4, 30.1 mm")
def _foreign(context):
    context["report"] = FOREIGN


@given(parsers.parse('a clearance finding described as "{text}"'))
def _clearance(context, text):
    v = {"type": "clearance", "description": text, "items": []}
    context["report"] = {"violations": [v], "unconnected_items": []}


@given("a report with one excluded finding and the check via_dangling switched off")
def _excluded(context):
    v = {"type": "track_dangling", "description": "", "excluded": True, "items": []}
    context["report"] = {
        "violations": [v],
        "unconnected_items": [],
        "ignored_checks": [{"key": "via_dangling", "description": "x"}],
    }


@given("a report with a footprint that differs from its library and a dangling track")
def _libraries(context):
    types = ("lib_footprint_issues", "lib_footprint_mismatch", "track_dangling")
    context["report"] = {"violations": [{"type": t, "items": []} for t in types], "unconnected_items": []}


# Zones as they are written in a saved board: KiCad 10's own format, and the one before it (net by number and
# name, all on one line) that the generator still writes.
ZONE_UNFILLED = """	(zone
		(net "GND")
		(net_name "GND")
		(layers "F.Cu" "B.Cu")
		(uuid "z1")
		(name "GND")
		(fill
			(thermal_gap 0.5)
		)
		(polygon (pts (xy 0 0) (xy 10 0) (xy 10 10)))
	)
"""
ZONE_CLAIMED = (
    '\t(zone (net 1) (net_name "GND") (layer "F.Cu") (uuid "z2") (fill yes (thermal_gap 0.3)) '
    "(polygon (pts (xy 0 0) (xy 10 0) (xy 10 10))))\n"
)
ZONE_UNNAMED = '\t(zone (net "ANT") (layer "F.Cu") (uuid "z3") (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1))))\n'
ZONE_FILLED = (
    '\t(zone (net "GND") (layer "F.Cu") (uuid "z4") (name "GND") (fill yes) (polygon (pts (xy 0 0))) '
    '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))\n'
)
# A rule area (no fill by nature) and a zone on the silkscreen (no copper): neither is a zone to fill. The
# rule area's name has a parenthesis in it, which a reader that does not skip strings would count.
OTHERS = (
    '\t(zone (net "") (layer "F.Cu") (uuid "r") (name "keep (out)") (keepout (tracks not_allowed)) '
    "(polygon (pts (xy 0 0))))\n"
    '\t(zone (net "") (layer "F.SilkS") (uuid "s") (name "logo") (polygon (pts (xy 0 0))))\n'
)
ZONE_VDD = '\t(zone (net "VDD") (layer "B.Cu") (uuid "z5") (name "VDD") (polygon (pts (xy 0 0))))\n'
ZONE_IDS = {ZONE_UNFILLED: "z1", ZONE_CLAIMED: "z2", ZONE_UNNAMED: "z3", ZONE_FILLED: "z4"}
ZONES = {
    "a zone GND on F.Cu and B.Cu that KiCad never filled": ZONE_UNFILLED,
    "a zone written as filled with no copper (as a generator writes it), in the format before KiCad 10": (
        ZONE_CLAIMED
    ),
    "an unnamed zone of net ANT with no copper": ZONE_UNNAMED,
    "a zone GND with copper": ZONE_FILLED,
}


@given(parsers.parse("a project whose saved board has {zone}, a rule area and a zone on the silkscreen"))
def _zoned(context, tmp_path, zone):
    _project(context, tmp_path)
    text = '(kicad_pcb (version 20250000) (generator "pcbnew")\n' + ZONES[zone] + OTHERS + ")\n"
    context["board"].write_text(text)
    context["zone_id"] = ZONE_IDS[ZONES[zone]]


@given(
    "a project whose saved board has a zone GND with no copper that the open board has filled, and a zone "
    "VDD with no copper in either"
)
def _zoned_two(context, tmp_path):
    _project(context, tmp_path)
    text = '(kicad_pcb (version 20250000) (generator "pcbnew")\n' + ZONE_CLAIMED + ZONE_VDD + ")\n"
    context["board"].write_text(text)


@when(parsers.parse("the check runs, the open board having {copper} in {which}"))
def _run_open(context, copper, which):
    """The check of the saved board, the open board holding copper in the zone the scenario names, or not."""
    zone = ["z2"] if which == "GND only" else [context["zone_id"]]
    filled = zone if copper == "copper" else []
    context["before"] = _state(context["root"])
    context["tool"] = Tool(code=3 if which.endswith("an error") else 0)
    key = drc.files_key(context["board"])
    found = drc.check(context["board"], "kicad-cli", NETS, key, context["tool"], filled=filled)
    context["done"] = context["bad"] = found


@when("the open board's zone GND gets copper and the plugin starts the check again")
def _gets_copper(context):
    _start(context, filled=["z4"])


@then("no zone is said to be unjudged")
def _none_unjudged(context):
    assert context["done"]["unjudged"] == []


@then(parsers.parse("the result names the zone {name} on {layers} as unjudged"))
def _unjudged(context, name, layers):
    assert context["done"]["unjudged"] == [{"name": name, "layers": layers.split(", ")}]


@then("only the filled zone is named as holding copper")
def _holding(context):
    assert context["filled"] == ["f"]


@then("the tool was asked to fill the zones of the copy and not to save it")
def _asked_fill(context):
    assert "--refill-zones" in context["tool"].command and context["tool"].refilled is None


@then(parsers.parse("the result names the zone {name} on {layers} as filled on the copy, and no other"))
def _named_fill(context, name, layers):
    assert context["done"]["refilled"] == [{"name": name, "layers": layers.split(", ")}]


@then("the tool was not asked to fill the zones, and the result names no zone")
def _not_asked_fill(context):
    assert "--refill-zones" not in context["tool"].command
    assert context["done"]["refilled"] == []


@when("the key of its result is made without the version of the check")
def _unversioned(context):
    files = drc.files_key(context["board"])
    context["old_key"] = drc.result_key(files, NETS, "kicad-cli\0", method="")


@then("it is another key")
def _another_key(context):
    assert context["old_key"] != context["key"]


# The open board as KiCad hands it over: a zone GND on two layers with copper on both (the saved file is
# older and has none). A refill that changes its copper moves one corner.
ZONE_GND_COPPER = (
    '\t(zone (net "GND") (layers "F.Cu" "B.Cu") (uuid "z6") (name "GND") (fill yes) (polygon (pts (xy 0 0))) '
    '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))) '
    '(filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))\n'
)
# A teardrop: KiCad makes it as a zone of its own, here with no copper yet.
TEARDROP = (
    '\t(zone (net "ANT") (layer "F.Cu") (uuid "t1") (name "$teardrop_padvia$") '
    "(attr (teardrop (type padvia))) (fill yes) (polygon (pts (xy 0 0))))\n"
)
OPEN_TEXT = (
    '(kicad_pcb (version 20250000) (generator "pcbnew")\n' + ZONE_GND_COPPER + TEARDROP + OTHERS + ")\n"
)
# Each layer's piece of GND is a triangle of 0.5 mm2: (1, 5) for (1, 1) makes it 2.5 mm2, (1, 2) 1 mm2.
REFILLS = {
    "growing that zone's copper by 2 mm2 on each layer": lambda text: text.replace(
        "(xy 1 1)))", "(xy 1 5)))"
    ),
    "growing it by 2 mm2 on B.Cu and a teardrop's by 3 mm2": lambda text: (
        text[::-1]
        .replace(")))1 1 yx(", ")))5 1 yx(", 1)[::-1]
        .replace(
            "(attr (teardrop (type padvia))) ",
            "(attr (teardrop (type padvia))) "
            '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 3 0) (xy 3 2))) ',
        )
    ),
    "growing that zone's copper by 0.5 mm2 on each layer": lambda text: text.replace(
        "(xy 1 1)))", "(xy 1 2)))"
    ),
    "changing nothing": None,
}
NAMED = {
    "GND on F.Cu and GND on B.Cu, by 2 of 0.5 mm2": [
        {"name": "GND", "layers": ["F.Cu"], "mm2": 2.0, "of_mm2": 0.5},
        {"name": "GND", "layers": ["B.Cu"], "mm2": 2.0, "of_mm2": 0.5},
    ],
    "the teardrop on F.Cu by 3 of 0, then GND on B.Cu": [
        {"name": "teardrop", "layers": ["F.Cu"], "mm2": 3.0, "of_mm2": 0.0},
        {"name": "GND", "layers": ["B.Cu"], "mm2": 2.0, "of_mm2": 0.5},
    ],
    "no zone": [],
}


@given(
    "a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older"
)
def _open_zoned(context, tmp_path):
    _project(context, tmp_path)
    context["open_text"] = OPEN_TEXT


def _start_open(context, text):
    """Starts a check of the open board `text` as the plugin does; returns its key."""
    _start(context, open_text=text)
    return context["key"]


def _work_open(context, tool):
    """Starts the check of the open board and runs its worker with `tool`."""
    context["before"], context["tool"] = _state(context["root"]), tool
    _start_open(context, context["open_text"])
    drc.work_on(_job(context), tool)
    context["done"] = _result(context)


@when("the plugin starts the check of the open board and the worker runs it")
def _open_run(context):
    _work_open(context, Tool())


@when(
    parsers.parse("the plugin starts the check of the open board and the worker runs it, a refill {change}")
)
def _open_refill(context, change):
    _work_open(context, Tool(refill=REFILLS[change]))


@when("the plugin starts the check of the open board and the worker runs it, the refill ending with an error")
def _open_refill_fails(context):
    _work_open(context, Tool(refill_code=3))


@when("the plugin starts the check of the open board and the worker runs it, the refill not ending in time")
def _open_refill_hangs(context):
    _work_open(context, Tool(refill_hangs=True))


@then(
    "the result is done with its findings, names no zone, and says the fill was not compared because it took "
    "longer than half the time the window waits"
)
def _stale_late(context):
    done, half = context["done"], drc.TIMEOUT_S / 2
    assert done["state"] == "done" and len(done["findings"]) == 1 and done["stale"] == []
    assert context["tool"].refill_limit == half and done["stale_problem"] == f"it took longer than {half:g} s"


@then(
    "the board the tool judged is the open board's text, next to the project file, the rules and the "
    "schematic"
)
def _judged_open(context):
    assert context["tool"].judged_text == OPEN_TEXT
    assert context["tool"].given == FILES


@then("the tool was not asked to fill the zones of the board it judged")
def _judged_as_is(context):
    assert "--refill-zones" not in context["tool"].command


@then("the result says that it read the open board")
def _read_open(context):
    assert context["done"]["state"] == "done" and context["done"]["source"] == "open"


@then("the open board's text is gone from the project's em-fdtd folder")
def _text_gone(context):
    assert not [p.name for p in context["work"].rglob("*.kicad_pcb")]


@then(parsers.parse("the result names {named} as changed by a refill, the biggest change first"))
def _stale(context, named):
    assert context["done"]["stale"] == NAMED[named] and context["done"]["stale_problem"] == ""


@then("the refill was made and saved on another copy than the board the tool judged")
def _second_copy(context):
    tool = context["tool"]
    assert tool.refilled is not None and tool.refilled.parent != tool.judged.parent
    assert "--refill-zones" in tool.refill_command and "--save-board" in tool.refill_command


@then(
    "the result is done with its findings, names no zone, and says the fill was not compared because "
    "kicad-cli ended with code 3"
)
def _stale_failed(context):
    done = context["done"]
    assert done["state"] == "done" and len(done["findings"]) == 1 and done["stale"] == []
    assert done["stale_problem"] == "kicad-cli ended with code 3"


@when(
    "the plugin starts the check of the open board, of the same open board again, and of it after an edit "
    "not saved"
)
def _three_starts(context):
    keys, started = [], []
    for text in (OPEN_TEXT, OPEN_TEXT, OPEN_TEXT.replace("(xy 0 0) (xy 1 0)", "(xy 0 0) (xy 3 0)", 1)):
        keys.append(_start_open(context, text))
        started.append(len(context["started"]))
    context["keys"], context["counts"] = keys, started


@then("the first two have one key and one process, and the edit has another key and a process of its own")
def _keys_by_text(context):
    first, again, edited = context["keys"]
    assert first == again != edited and context["counts"] == [1, 0, 1]


@given("an open board of a project with a saved file, which KiCad hands over as text")
def _hands_text(context, tmp_path):
    _saved(context, tmp_path)
    context["open"].text = OPEN_TEXT


@given("an open board of a project with a saved file, which KiCad cannot hand over as text")
def _keeps_text(context, tmp_path):
    _saved(context, tmp_path)
    context["open"].text = RuntimeError("KiCad returned error: no such command")


@then("the job holds the open board's text, and the saved file is not what it judges")
def _job_open(context):
    context["key"] = context["snapshot"]["drc_key"]
    job = drc.load(_job(context))
    assert Path(job["open_board"]).read_text(encoding="utf-8") == OPEN_TEXT
    assert job["files"] != drc.files_key(context["board"]) and job["open_problem"] == ""


@then("the job is the saved file's, and says why the open board was not read")
def _job_saved(context):
    context["key"] = context["snapshot"]["drc_key"]
    job = drc.load(_job(context))
    assert job["open_board"] is None and job["files"] == drc.files_key(context["board"])
    assert job["open_problem"] == "RuntimeError: KiCad returned error: no such command"


@when("the check runs with a tool that writes into the folder of the board it is given")
def _run(context):
    context["before"], context["tool"] = _state(context["root"]), Tool()
    found = drc.check(context["board"], "kicad-cli", NETS, drc.files_key(context["board"]), context["tool"])
    assert found["state"] == "done", found
    context["done"] = found


@when("it is read with the nets of the open board")
def _read(context):
    context["found"], context["off"] = drc.read_report(context["report"], NETS)


@when("it is read without the nets of the open board")
def _read_without(context):
    context["found"], context["off"] = drc.read_report(context["report"], {})


@when("the plugin starts the check")
@when("the plugin starts the check again")
def _again(context):
    _start(context)


@when(parsers.parse("{file} changes and the plugin starts the check again"))
def _change(context, file):
    path = context["root"] / file
    path.write_text(path.read_text().upper())  # the same length: only the content differs
    _start(context)


@when(parsers.parse("the check runs and {what}"))
def _bad(context, what):
    tools = {
        "kicad-cli was not found": Tool(),
        "the tool ends with an error": Tool(code=3),
        "the tool writes no report": Tool(report=None),
        "the tool writes something that is not a report": Tool(text="[]"),
        "the tool does not finish": Tool(hang=True),
        "the tool may not be run": Tool(forbidden=True),
    }
    cli = "" if what.startswith("kicad-cli") else "kicad-cli"
    key = "an older key" if what.startswith("the board was") else drc.files_key(context["board"])
    context["bad"] = drc.check(context["board"], cli, NETS, key, tools.get(what, Tool()), 5)


@when("a schematic that the board's own does not name is added and the plugin starts the check again")
def _foreign_sheet(context):
    (context["root"] / "sub" / "another.kicad_sch").write_text("another project's")
    _start(context)


@when("its sheets name each other and one outside the folder")
def _loop(context):
    (context["root"].parent / "outside.kicad_sch").write_text("outside")
    text = '(property "Sheetfile" "../board.kicad_sch") (property "Sheet file" "../../outside.kicad_sch")'
    (context["root"] / "sub" / "sheet.kicad_sch").write_text(text)


@when("the schematic names its sheet in the older way")
def _older(context):
    (context["root"] / "board.kicad_sch").write_text('(property "Sheet file" "sub/sheet.kicad_sch" (id 1))')


@when("the worker runs")
def _worker(context):
    context["tool"] = Tool()
    context["tool"].watch = _file(context)
    drc.work_on(_job(context), context["tool"])


@then("every file of the project is the same to the byte and the second, and none was added")
def _same(context):
    assert _state(context["root"]) == context["before"]


@then("the tool was given the board, the project file, the rules, the schematic and its sheet in the copy")
def _given(context):
    assert context["tool"].given == FILES


@then("the tool was asked for findings of every severity")
def _severities(context):
    assert "--severity-all" in context["tool"].command


@then("the finding has the type unconnected_items, the net ANT and the place 0.0124, 0.0301 m")
def _finding(context):
    (f,) = context["found"]
    assert (f["type"], f["nets"]) == ("unconnected_items", ["ANT"])
    assert f["places"][0] == pytest.approx([0.0124, 0.0301])


@then(parsers.parse("its gap is {gap} mm"))
def _gap(context, gap):
    assert context["found"][0]["gap_mm"] == (None if gap == "none" else float(gap))


@then("its gap is none mm")
def _no_gap(context):
    assert context["found"][0]["gap_mm"] is None


@then("only the dangling track is left")
def _no_libraries(context):
    assert [f["type"] for f in context["found"]] == ["track_dangling"]


@then("the finding has no net")
def _no_net(context):
    assert context["found"][0]["nets"] == []


@then("the finding is marked excluded and via_dangling is listed as not checked")
def _marked(context):
    assert context["found"][0]["excluded"] is True
    assert context["off"] == ["via_dangling"]


@then("no process is started and the result keeps its findings")
def _kept(context):
    assert context["started"] == []
    assert len(_result(context)["findings"]) == 1


@then(parsers.parse("the result says failed because {reason}"))
def _reason(context, reason):
    assert context["bad"]["state"] == "failed"
    assert reason in context["bad"]["problem"]


def _item(uid, net, **more):
    """A board item as kipy gives it: an id and a net (None for a rule area)."""
    named = SimpleNamespace(name=net) if net is not None else None
    return SimpleNamespace(id=SimpleNamespace(value=uid), net=named, **more)


def _zone(uid, net, name, layers, filled, rule=False):
    """A zone with copper (or nothing) in its fill."""
    ids = [getattr(BoardLayer, "BL_" + n.replace(".", "_")) for n in layers]
    fill = {i: (["polygon"] if filled else []) for i in ids}
    more = {"filled": filled, "filled_polygons": fill, "is_rule_area": lambda: rule}
    return _item(uid, net, name=name, layers=ids, **more)


class OpenBoard:
    """The board open in KiCad, as far as the check asks it."""

    def __init__(self, zones, name="board.kicad_pcb"):
        self.zones, self.name, self.shapes = zones, name, []
        self.text = None  # what get_as_string hands over: text, an error to raise, or None for an older KiCad

    def get_as_string(self):
        """The open board as KiCad would save it, or the error the scenario gave."""
        if isinstance(self.text, Exception):
            raise self.text
        if self.text is None:
            raise AttributeError("this KiCad cannot")
        return self.text

    def get_pads(self):
        """One pad of net ANT."""
        return [_item("p", "ANT")]

    def get_tracks(self):
        """One track of net ANT."""
        return [_item("t", "ANT")]

    def get_vias(self):
        """One via of net ANT."""
        return [_item("v", "ANT")]

    def get_shapes(self):
        """The graphics the scenario gave."""
        return self.shapes

    def get_zones(self):
        """The zones the scenario gave."""
        if self.zones is None:
            raise RuntimeError("KiCad does not answer")
        return self.zones


@given(
    "an open board with a pad, a track and a via of net ANT, a rule area, a filled zone and an unfilled zone "
    "GND on two layers"
)
def _open_board(context):
    context["open"] = OpenBoard(
        [
            _zone("r", None, "keepout", ["F.Cu"], False, rule=True),
            _zone("f", "VDD", "VDD", ["F.Cu"], True),
            _zone("g", "GND", "GND", ["F.Cu", "B.Cu"], False),
        ]
    )


@given("an open board with an unnamed unfilled zone of net ANT and an unfilled zone on the silkscreen")
def _unnamed(context):
    silk = _zone("s", "", "logo", ["F.SilkS"], False)
    context["open"] = OpenBoard([_zone("a", "ANT", "", ["F.Cu"], False), silk])


@given("an open board of a project with a saved file")
def _saved(context, tmp_path):
    _project(context, tmp_path)
    context["open"] = OpenBoard([])


@given("an open board that fails to answer")
def _mute(context, tmp_path):
    _project(context, tmp_path)
    context["open"] = OpenBoard(None)


@when("the plugin reads what the check needs from it")
def _inputs(context):
    context["nets"], context["unfilled"], context["filled"] = kicad_reader.check_inputs(context["open"])


@when("the plugin prepares the check")
def _prepare(context):
    def path(name):
        """kicad-cli's place, as KiCad tells it."""
        return "/somewhere/" + name

    context["snapshot"] = {}
    kicad = SimpleNamespace(get_kicad_binary_path=path)
    actions.add_check(
        context["snapshot"],
        kicad,
        context["open"],
        context["root"],
        Path("plugin"),
        lambda command, **kw: context["started"].append(command),
    )


@then("every item but the rule area has its net, and only GND is unfilled, on F.Cu and B.Cu")
def _open_nets(context):
    assert context["nets"] == {"p": "ANT", "t": "ANT", "v": "ANT", "f": "VDD", "g": "GND"}
    assert context["unfilled"] == [{"name": "GND", "layers": ["F.Cu", "B.Cu"]}]


@then("only a zone called ANT is unfilled")
def _open_unnamed(context):
    assert context["unfilled"] == [{"name": "ANT", "layers": ["F.Cu"]}]


@then("the snapshot has the key of the saved files and one process is started")
def _keyed(context):
    assert len(context["started"]) == 1
    context["key"] = context["snapshot"]["drc_key"]
    job = drc.load(_job(context))
    assert (job["cli"], job["nets"]["p"]) == ("/somewhere/kicad-cli", "ANT")


@then("the check still finds exactly the board's files")
def _files(context):
    assert [p.as_posix() for p in drc.project_files(context["board"])] == FILES


@then("while the tool worked, the result named the worker's process")
def _pid(context):
    assert context["tool"].seen["state"] == "running" and context["tool"].seen["pid"] == os.getpid()


PORT = {"name": "P1", "layer": "F.Cu", "a": [0, 0], "b": [1, 0]}


@given("an open board of a project with a saved file and the port of an earlier export")
def _exported(context, tmp_path):
    _saved(context, tmp_path)
    (context["work"] / "snapshot.json").write_text(json.dumps({"ports": [PORT]}))
    context["open"].get_project = lambda: SimpleNamespace(path=str(context["root"]))


def _act(context, monkeypatch, port=None, **how):
    """Runs an action against the stand-in editor; remembers, for each process it starts, what the snapshot
    file held at that moment."""
    snapshot_file = context["work"] / "snapshot.json"

    def spawn(command, **kw):
        """Remembers the command and the board the window would read now."""
        context["started"].append((command, json.loads(snapshot_file.read_text())))

    board = context["open"]
    kicad = SimpleNamespace(get_board=lambda: board, get_kicad_binary_path=lambda n: "/somewhere/" + n)
    monkeypatch.setattr(actions, "KiCad", lambda **how: kicad)
    monkeypatch.setattr(actions.kicad_reader, "read_board", lambda k: {"board": {"name": board.name}})
    monkeypatch.setattr(actions, "port_from_selection", lambda b, s: port)
    monkeypatch.setattr(actions.launcher, "find_solver", lambda d: "emfdtd")
    actions.run(Path("plugin"), spawn=spawn, **how)


@when(parsers.parse('the user starts the action "{action}"'))
def _action(context, action, monkeypatch):
    how = {
        "window": {"require_port": False},
        "farm": {"require_port": False, "request": "farm"},
        "simulate with two pads": {"require_port": True, "port": PORT},
    }[action]
    _act(context, monkeypatch, **how)


@when("the user starts Simulate without selecting a pad")
def _no_pads(context, monkeypatch):
    with pytest.raises(SystemExit, match="Select one pad"):
        _act(context, monkeypatch, require_port=True)


@then("the check was started before the snapshot was there, and the snapshot names it")
def _in_order(context):
    (check, seen_by_check), (window, seen_by_window) = context["started"]
    assert Path(check[1]).name == "drc_worker.py" and "board" not in seen_by_check
    key = seen_by_window["drc_key"]
    assert window[0] == "emfdtd"
    assert _result(context, key)["state"] == "running" and _result(context, key)["key"] == key
    assert seen_by_window["ports"] == [PORT]


@then("it is refused, and no process was started")
def _refused(context):
    assert context["started"] == []
    assert not (context["work"] / "drc").exists()


@when("the board changes, another check starts and both workers finish, the older one last")
def _crossed(context):
    old_job, context["old"] = _job(context), context["key"]
    context["board"].write_text("changed")
    _start(context)
    drc.work_on(_job(context), Tool(report={"violations": [], "unconnected_items": [], "ignored_checks": []}))
    drc.work_on(old_job, Tool())


@then("each state of the board has its own result, and the newer one's is as its check left it")
def _own(context):
    assert context["old"] != context["key"]
    assert (_result(context)["state"], _result(context)["findings"]) == ("done", [])
    assert _result(context, context["old"])["state"] in ("done", "failed")


@when("the plugin starts the check again at the moment the worker has written its result")
def _moment(context):
    drc.work_on(_job(context), Tool())
    _start(context)


@given(parsers.parse("a project whose check began {what}"))
def _in_state(context, tmp_path, what):
    _running(context, tmp_path)
    now = time.time()
    states = {
        "ten seconds ago, its worker not heard of yet": (10, None),
        "ten seconds ago, its worker living": (10, os.getpid()),
        "ten seconds ago, its worker dead": (10, DEAD),
        "a minute ago, its worker never heard of": (60, None),
        "a minute ago, its worker living": (60, os.getpid()),
        "eleven minutes ago, its worker living": (660, os.getpid()),
        "tomorrow (the clock was set back), its worker living": (-86400, os.getpid()),
        "tomorrow (the clock was set back), its worker never heard of": (-86400, None),
    }
    age, pid = states[what]
    drc.write(_file(context), {**_result(context), "started": now - age, **({"pid": pid} if pid else {})})


@then(parsers.parse("a process is started: {answer}"))
def _spawned(context, answer):
    assert len(context["started"]) == (answer == "yes")


@then("a process is started and the result says running")
def _restarted(context):
    assert len(context["started"]) == 1
    assert _result(context)["state"] == "running" and _result(context)["key"] == context["key"]
    assert time.time() - _result(context)["started"] < 60


@then("no process is started and the result says failed because the board has not been saved, each time anew")
def _not_saved(context):
    assert context["started"] == [] and context["key"] == _result(context)["key"]
    assert _result(context)["state"] == "failed"
    assert _result(context)["problem"] == "the board has not been saved"
    first = context["key"]
    _start(context)
    assert context["key"] != first


@when("its sheet is a link to a file elsewhere in the project")
def _link(context):
    real = context["root"] / "lib.txt"
    (context["root"] / "sub" / "sheet.kicad_sch").rename(real)
    (context["root"] / "sub" / "sheet.kicad_sch").symlink_to(real)


@then("the check runs on it under the name the project uses")
def _linked(context):
    tool = Tool()
    found = drc.check(context["board"], "kicad-cli", NETS, drc.files_key(context["board"]), tool)
    assert found["state"] == "done" and tool.given == FILES


@when("the result cannot be replaced for a moment, as on Windows while the window reads it")
def _busy(context, monkeypatch):
    really, context["tries"] = os.replace, 0

    def replace(a, b):
        """Refuses twice, then does it."""
        context["tries"] += 1
        if context["tries"] < 3:
            raise PermissionError("in use")
        really(a, b)

    monkeypatch.setattr(drc.os, "replace", replace)
    drc.write(context["work"] / "r.json", {"schema": 1, "x": 1}, wait=0)


@then("it is replaced in the end")
def _replaced(context):
    assert context["tries"] == 3 and drc.load(context["work"] / "r.json")["x"] == 1
    assert [p.name for p in context["work"].glob("r.json*")] == ["r.json"]


@when("the result can never be replaced")
def _stuck(context, monkeypatch):
    def replace(a, b):
        """Always refuses."""
        raise PermissionError("in use")

    monkeypatch.setattr(drc.os, "replace", replace)
    with pytest.raises(PermissionError):
        drc.write(context["work"] / "r.json", {"schema": 1}, tries=3, wait=0)


@then("the writer is told, and nothing is left behind")
def _told_so(context):
    assert list(context["work"].glob("r.json*")) == []


@when("the real worker script runs with a tool that takes long, and is asked to end")
def _ended(context, tmp_path):
    _ended_on(context, tmp_path, None, 1)


@when("the real worker script runs on the open board with a tool that takes long, and is asked to end")
def _ended_open(context, tmp_path):
    _ended_on(context, tmp_path, OPEN_TEXT, 2)


def _ended_on(context, tmp_path, open_text, tools):
    """Starts the real worker on the saved file or on `open_text`, waits until its `tools` slow kicad-cli
    run, and asks it to end."""
    slow = tmp_path / "kicad-cli"
    slow.write_text(f"#!/bin/sh\necho $$ >> {tmp_path}/tool.pid\nexec sleep 60\n")
    slow.chmod(0o755)
    (tmp_path / "temp").mkdir()
    env = {**os.environ, "TMPDIR": str(tmp_path / "temp")}
    worker = Path(__file__).resolve().parents[1] / "drc_worker.py"
    started = []
    key = drc.start(
        context["board"],
        context["work"],
        str(slow),
        NETS,
        worker,
        lambda c, **kw: started.append(subprocess.Popen(c, env=env, **kw)),
        open_text=open_text,
    )
    context.update(key=key, temp=tmp_path / "temp", tool_pid=tmp_path / "tool.pid")
    for _ in range(200):
        if context["tool_pid"].is_file() and len(context["tool_pid"].read_text().split()) == tools:
            break
        time.sleep(0.05)
    context["while"] = (_result(context), _job(context).exists(), started[0].pid)
    started[0].terminate()
    started[0].wait(timeout=20)


@then("it had said that it runs and taken its job file away")
def _said(context):
    found, job_there, pid = context["while"]
    assert found["state"] == "running" and found["pid"] == pid and not job_there


@then("neither a copy of the board nor the tool is left")
def _clean(context):
    assert list(context["temp"].iterdir()) == []
    assert not list(context["work"].rglob("*.kicad_pcb"))  # the open board's text, as big as the board
    time.sleep(0.2)
    assert not any(drc.alive(int(pid)) for pid in context["tool_pid"].read_text().split())


@when("the real worker script runs with a tool that writes a report")
def _real_worker(context, tmp_path):
    tool = tmp_path / "kicad-cli"
    report = tmp_path / "report.json"
    report.write_text(json.dumps(FOREIGN))
    tool.write_text(f'#!/bin/sh\nwhile [ "$1" != --output ]; do shift; done\ncp "{report}" "$2"\n')
    tool.chmod(0o755)
    worker = Path(__file__).resolve().parents[1] / "drc_worker.py"
    context["key"] = drc.start(
        context["board"],
        context["work"],
        str(tool),
        NETS,
        worker,
        lambda c, **kw: subprocess.Popen(c, **kw).wait(timeout=30),
    )


@then("the result is done, with the finding and its net")
def _really_done(context):
    assert _result(context)["state"] == "done", _result(context)
    assert _result(context)["findings"][0]["nets"] == ["ANT"]
    assert [p.name for p in (context["work"] / "drc").iterdir()] == [context["key"] + ".json"]


@when("eight states of the board are checked")
def _many(context):
    (context["work"] / "drc").mkdir(exist_ok=True)
    (context["work"] / "drc" / "notes.json").write_text("the user's")
    for n in range(8):
        context["board"].write_text(str(n))
        _start(context)
        drc.work_on(_job(context), Tool())
        os.utime(_file(context), (n, n))
    context["board"].write_text("last")
    _start(context)


@then("only the newest results are kept, and a file that is not ours stays")
def _pruned(context):
    names = {p.name for p in (context["work"] / "drc").iterdir()}
    assert "notes.json" in names and context["key"] + ".json" in names
    assert len([n for n in names if n.endswith(".json") and ".job." not in n]) == drc.KEEP + 1


@then("the result says that there was a schematic and that the switched-off checks are known")
def _known(context):
    found = drc.check(context["board"], "kicad-cli", NETS, drc.files_key(context["board"]), Tool())
    assert found["schematic"] is True and found["off_known"] is True


@then("without a schematic, and from a KiCad that does not list them, it says so")
def _unknown(context):
    (context["root"] / "board.kicad_sch").unlink()
    report = {k: v for k, v in FOREIGN.items() if k != "ignored_checks"}
    found = drc.check(context["board"], "kicad-cli", NETS, drc.files_key(context["board"]), Tool(report))
    assert found["schematic"] is False and found["off_known"] is False


@when("the plugin prepares the check and KiCad does not tell where kicad-cli is")
def _no_cli(context):
    def path(name):
        """KiCad's answer when the program is not installed."""
        raise RuntimeError("no such binary")

    context["open"].zones = [_zone("g", "GND", "GND", ["F.Cu"], False)]
    context["snapshot"] = {}
    kicad = SimpleNamespace(get_kicad_binary_path=path)
    root, opened = context["root"], context["open"]
    actions.add_check(context["snapshot"], kicad, opened, root, Path("plugin"), lambda *a, **k: None)


@then("the zones without fill are in the snapshot all the same")
def _zones_kept(context):
    assert context["snapshot"]["unfilled_zones"] == [{"name": "GND", "layers": ["F.Cu"]}]
    assert _result(context, context["snapshot"]["drc_key"])["state"] == "running"


@then("the result says failed with what went wrong, in words first, under the key of the snapshot")
def _told(context):
    found = _result(context, context["snapshot"]["drc_key"])
    assert context["started"] == [] and found["state"] == "failed"
    assert found["problem"] == "it could not be started or read: RuntimeError: KiCad does not answer"


@given("an open board with a zone KiCad has filled, which is empty, and a graphic with a net")
def _empty_zone(context):
    zone = _zone("e", "CHASSIS", "CHASSIS", ["B.Cu"], False)
    zone.filled = True
    context["open"] = OpenBoard([zone])
    context["open"].shapes = [_item("s", "SHIELD"), SimpleNamespace(id=SimpleNamespace(value="q"))]


@then("no zone is unfilled, and the graphic has its net")
def _no_zone(context):
    assert context["unfilled"] == []
    assert context["nets"]["s"] == "SHIELD" and "q" not in context["nets"]


@given("two selected pads of the nets ANT and GND that do not face each other")
def _diagonal(context):
    pads = []
    for net in ("ANT", "GND"):
        proto = board_types_pb2.Pad()
        proto.net.name = net
        pads.append(actions.Pad(proto=proto))
    context["pads"] = pads


@when("a port is made from the selection")
def _from_selection(context, monkeypatch):
    boxes = iter([((0, 0, 1e-3, 1e-3), "F.Cu"), ((2e-3, 5e-3, 3e-3, 6e-3), "F.Cu")])
    monkeypatch.setattr(actions, "pad_box", lambda s, p, r: next(boxes))
    board = SimpleNamespace(get_selection=lambda: context["pads"], get_footprints=list)
    context["port"] = actions.port_from_selection(board, {})


@then("the port names both nets, although its second end is 1.5 mm off the pad")
def _named(context):
    assert (context["port"]["net_a"], context["port"]["net_b"]) == ("ANT", "GND")
    assert context["port"]["b"] == pytest.approx([0.5e-3, 5e-3])


def _start_with(context, nets, tool="10.0.7"):
    """Starts a check with these nets of the open board, by this version of KiCad."""
    context["started"].clear()
    context["old"], how = context["key"], {"stdout": None}
    context["key"] = drc.start(
        context["board"],
        context["work"],
        "kicad-cli",
        nets,
        "worker.py",
        lambda command, **kw: (how.update(kw), context["started"].append(command)),
        tool,
    )


@when("a net of the open board is renamed and the plugin starts the check again")
def _renamed(context):
    _start_with(context, {UUID: "RF_ANT"}, "")


@then("the result of before still has the net's old name, under its own key")
def _kept_old(context):
    assert context["old"] != context["key"]
    assert _result(context, context["old"])["findings"][0]["nets"] == ["ANT"]
    drc.work_on(_job(context), Tool())
    assert _result(context)["findings"][0]["nets"] == ["RF_ANT"]


@when("another version of KiCad starts the check again")
def _other_kicad(context):
    _start_with(context, NETS, "11.0.0")
    assert context["old"] != context["key"]


@when("the worker cannot be started")
def _no_worker(context):
    def spawn(command, **kw):
        """What the system answers when it has no process to give."""
        raise OSError("too many processes")

    with pytest.raises(OSError, match="too many"):
        drc.start(context["board"], context["work"], "kicad-cli", NETS, "worker.py", spawn)


@then("the caller is told, and neither a job nor a result is left")
def _nothing_left(context):
    assert list((context["work"] / "drc").iterdir()) == []


@when("eleven minutes later another state of the board is checked")
def _much_later(context):
    context["old_job"] = _job(context)
    then = time.time() - 660
    os.utime(context["old_job"], (then, then))
    context["board"].write_text("changed")
    _start(context)


@then("the job of before is gone, and the new one is there")
def _job_gone(context):
    assert not context["old_job"].exists() and _job(context).exists()


@when("the plugin starts the check twenty times")
def _twenty(context):
    for _ in range(20):
        _start(context)


@then("only the newest results are kept")
def _few(context):
    assert len(list((context["work"] / "drc").iterdir())) == drc.KEEP
    assert _result(context)["state"] == "failed"


@when("no result can be written and the plugin prepares the check twice")
def _unwritable(context, monkeypatch):
    def write(path, data, **how):
        """A full disk."""
        raise OSError("no space left")

    monkeypatch.setattr(drc, "write", write)
    context["keys"] = []
    for _ in range(2):
        snapshot = {}
        kicad = SimpleNamespace(get_kicad_binary_path=lambda n: n)
        actions.add_check(
            snapshot, kicad, OpenBoard([]), context["root"], Path("plugin"), lambda *a, **k: None
        )
        context["keys"].append(snapshot["drc_key"])


@then("the snapshots name two different results, and there is none")
def _two_keys(context):
    assert len(set(context["keys"])) == 2 and all(context["keys"])
    assert not any(drc.result_path(context["work"], k).exists() for k in context["keys"])


@when("its sheet has quotes in its name")
def _quoted(context):
    context["sheet"] = 'a "b".kicad_sch'
    (context["root"] / context["sheet"]).write_text("quoted")
    (context["root"] / "board.kicad_sch").write_text('(property "Sheetfile" "a \\"b\\".kicad_sch")')


@then("the sheet is among the files of the check")
def _quoted_found(context):
    assert context["sheet"] in [p.as_posix() for p in drc.project_files(context["board"])]


@given("a project whose last export has a port with the nets ANT and GND")
def _named_port(context, tmp_path):
    _saved(context, tmp_path)
    port = {**PORT, "net_a": "ANT", "net_b": "GND"}
    (context["work"] / "snapshot.json").write_text(json.dumps({"ports": [port]}))
    context["open"].get_project = lambda: SimpleNamespace(path=str(context["root"]))


@when("the window is opened without selecting pads")
def _window(context, monkeypatch):
    _act(context, monkeypatch, require_port=False)


@then("the port is kept, without the names of its nets")
def _unnamed_port(context):
    assert context["started"][-1][1]["ports"] == [PORT]


@when("the plugin prepares the check with KiCad 10.0.7 and then with KiCad 11.0.0")
def _two_kicads(context):
    context["keys"] = []
    for version in ("10.0.7", "11.0.0"):
        snapshot = {"board": {"kicad_version": version}}
        kicad = SimpleNamespace(get_kicad_binary_path=lambda n: n)
        root, opened = context["root"], context["open"]
        actions.add_check(snapshot, kicad, opened, root, Path("plugin"), lambda *a, **k: None)
        context["keys"].append(snapshot["drc_key"])


@then("these are two checks")
def _two_checks(context):
    assert len(set(context["keys"])) == 2


@when("a second worker begins with the job that is gone")
def _second_worker(context):
    context["left"] = _result(context)
    drc.work_on(_job(context), Tool())


@then("the result is as the first left it")
def _as_left(context):
    assert _result(context) == context["left"]


@when('the user starts the action "window" while the file system shows every write')
def _watched(context, monkeypatch):
    snapshot_file = context["work"] / "snapshot.json"
    context["direct"] = []
    really = Path.write_text

    def write_text(self, *args, **how):
        """Notes a write that goes straight into the file the window watches."""
        if self == snapshot_file:
            context["direct"].append(self)
        return really(self, *args, **how)

    monkeypatch.setattr(Path, "write_text", write_text)
    _act(context, monkeypatch, require_port=False)


@then("the snapshot was never there half written")
def _in_one_step(context):
    assert context["direct"] == []
    assert json.loads((context["work"] / "snapshot.json").read_text())["ports"] == [PORT]


@given("an open board with a zone that has copper and no flag")
def _copper_no_flag(context):
    zone = _zone("c", "GND", "GND", ["F.Cu"], True)
    zone.filled = False
    context["open"] = OpenBoard([zone])


@then("no zone is unfilled at all")
def _none_unfilled(context):
    assert context["unfilled"] == []


@when("the user starts a simulation and the snapshot cannot be written")
def _unwritable(context, monkeypatch):
    def full(path, value):
        """A disk with no room left."""
        raise OSError("No space left on device")

    (context["root"] / "em-fdtd").mkdir(exist_ok=True)
    monkeypatch.setattr(actions.launcher.drc, "write", full)
    with pytest.raises(OSError, match="No space left"):
        actions.launcher.publish({}, context["root"], Path("plugin"), lambda *a, **k: None, request="run")


@then("the error is reported and no request waits for a later export")
def _no_request(context):
    assert not (context["root"] / "em-fdtd" / "request.txt").exists()
