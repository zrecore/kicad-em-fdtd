"""The one-pad port (features/one_pad_port.feature): geometry.vertical_port_at and the selection rules in
actions."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from kipy.proto.board import board_types_pb2
from kipy.proto.board.board_types_pb2 import BoardLayer
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin import actions, geometry

scenarios("features/one_pad_port.feature")

MM = 1e-3


@pytest.fixture
def context():
    """What one scenario has made so far."""
    return {}


def _square(cx, cy, side):
    """A square ring of `side` metres centred on (cx, cy) metres, counter-clockwise."""
    h = side / 2
    return [[cx - h, cy - h], [cx + h, cy - h], [cx + h, cy + h], [cx - h, cy + h]]


def _board(copper_layers, shapes):
    """A snapshot with these copper layers (top to bottom, FR-4 between them) and copper shapes."""
    stackup = []
    for i, name in enumerate(copper_layers):
        stackup.append({"name": name, "kind": "copper"})
        if i + 1 < len(copper_layers) or len(copper_layers) == 1:
            stackup.append({"name": f"d{i}", "kind": "dielectric", "thickness": 0.5 * MM, "epsilon_r": 4.4})
    return {"stackup": stackup, "copper": shapes}


def _pad(layer, net="RF"):
    """The 1 mm pad J1 at 5,5 mm on `layer`."""
    return {
        "layer": layer,
        "owner": "J1",
        "net": net,
        "polygon": _square(5 * MM, 5 * MM, 1 * MM),
        "holes": [],
    }


def _pour(layer, net="GND", holes=()):
    """A 10 mm pour covering the board on `layer`, with optional holes."""
    return {
        "layer": layer,
        "owner": "",
        "net": net,
        "polygon": _square(5 * MM, 5 * MM, 10 * MM),
        "holes": list(holes),
    }


@given("a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over a GND pour on B.Cu")
def _g_top(context):
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu"), _pour("B.Cu")])


@given("a 2-layer board with a 1 mm pad of net RF on B.Cu at 5,5 mm over a GND pour on F.Cu")
def _g_bottom(context):
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pour("F.Cu"), _pad("B.Cu")])


@given("a 4-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm and GND pours on In1.Cu and B.Cu")
def _g_four(context):
    layers = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    context["snap"] = _board(layers, [_pad("F.Cu"), _pour("In1.Cu"), _pour("B.Cu")])


@given("a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm and nothing on B.Cu")
def _g_nothing(context):
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu")])


@given("a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an unfilled GND zone on B.Cu")
def _g_unfilled(context):
    """The zone exists in the board but has no fill, so the snapshot has no copper there (a saved board whose
    zones were never filled, 2026-12-09)."""
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu")])
    context["empty_zones"] = [{"name": "GND", "layers": ["B.Cu"]}]


@given(
    "a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an unfilled zone with no name or net "
    "on B.Cu"
)
def _g_unfilled_unnamed(context):
    """As the unfilled GND zone, but with no name and no net, so `actions.empty_zones` lists it as ""."""
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu")])
    context["empty_zones"] = [{"name": "", "layers": ["B.Cu"]}]


def _zone(name, layer, polygons, rule_area=False):
    """A stand-in KiCad zone that KiCad marks filled, with `polygons` fill polygons on `layer`."""
    bl = BoardLayer.Value("BL_" + layer.replace(".", "_"))
    return SimpleNamespace(
        name=name,
        net=SimpleNamespace(name="GND"),
        layers=[bl],
        filled=True,
        filled_polygons={bl: [object()] * polygons},
        is_rule_area=lambda: rule_area,
    )


@given("an open board whose GND zone on B.Cu is marked filled but has no fill polygons, and a rule area")
def _g_empty_zone(context):
    """The state a generated board saved with `(fill yes)` and no fill opens in (2026-12-09)."""
    zones = [_zone("GND B.Cu", "B.Cu", 0), _zone("GND F.Cu", "F.Cu", 3), _zone("keepout", "B.Cu", 0, True)]
    context["board"] = SimpleNamespace(get_zones=lambda: zones)


@when("its zones without copper are listed")
def _w_empty_zones(context):
    context["empty"] = actions.empty_zones(context["board"])


@then("the list names the GND zone on B.Cu and not the rule area")
def _t_empty_zones(context):
    assert context["empty"] == [{"name": "GND B.Cu", "layers": ["B.Cu"]}]


@given(
    "a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over a GND pour on B.Cu with a 3 mm hole "
    "under the pad"
)
def _g_hole(context):
    hole = _square(5 * MM, 5 * MM, 3 * MM)
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu"), _pour("B.Cu", holes=[hole])])


@given("a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an RF pour on B.Cu")
def _g_own_net(context):
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu"), _pour("B.Cu", net="RF")])


@given("a 2-layer board with a 1 mm through-hole pad of net RF at 5,5 mm on both layers, GND poured on B.Cu")
def _g_tht(context):
    hole = _square(5 * MM, 5 * MM, 1.6 * MM)  # the pour's clearance around the pad
    context["snap"] = _board(["F.Cu", "B.Cu"], [_pad("F.Cu"), _pad("B.Cu"), _pour("B.Cu", holes=[hole])])


@given("a 1-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm")
def _g_one_layer(context):
    context["snap"] = _board(["F.Cu"], [_pad("F.Cu")])


@when("a port is made from that pad")
def _w_pad(context):
    try:
        empty = context.get("empty_zones", ())
        context["port"] = geometry.vertical_port_at(
            context["snap"], "J1", "RF", 5 * MM, 5 * MM, empty_zones=empty
        )
    except geometry.PortError as e:
        context["refused"] = str(e)


@then(parsers.parse("the port runs from {a} to {b} at 5,5 mm, 0 mm wide, 50 ohms"))
def _t_port(context, a, b):
    port = context["port"]
    assert (port["layer"], port["layer_b"]) == (a, b)
    assert port["a"] == pytest.approx([5 * MM, 5 * MM], abs=1e-12)
    assert port["width"] == 0 and port["impedance"] == 50


@then("the port names the nets RF and GND")
def _t_nets(context):
    assert (context["port"]["net_a"], context["port"]["net_b"]) == ("RF", "GND")


@then(parsers.parse('it is refused with a reason that names "{one}" and "{two}"'))
def _t_refused(context, one, two):
    assert "port" not in context, f"expected a refusal, got {context.get('port')}"
    assert one in context["refused"] and two in context["refused"], context["refused"]


@then("the reason suggests selecting two pads")
def _t_two(context):
    assert "select two pads" in context["refused"]


def _pads(n, net="RF"):
    """`n` selected pads of the stand-in editor."""
    pads = []
    for _ in range(n):
        proto = board_types_pb2.Pad()
        proto.net.name = net
        pads.append(actions.Pad(proto=proto))
    return pads


@given(parsers.parse("{n:d} selected pads"))
def _g_n_pads(context, n):
    context["pads"] = _pads(n)


@when("a port is made from the selection")
def _w_selection(context):
    board = SimpleNamespace(get_selection=lambda: context["pads"], get_footprints=list)
    try:
        context["port"] = actions.port_from_selection(board, {})
    except geometry.PortError as e:
        context["refused"] = str(e)


@given("an open board whose one selected pad has no copper under it, and the port of an earlier export")
def _g_window(context, tmp_path, monkeypatch):
    work = tmp_path / "em-fdtd"
    work.mkdir()
    old = '{"ports": [{"name": "P1", "layer": "F.Cu", "a": [0, 0], "b": [1, 0]}]}'
    (work / "snapshot.json").write_text(old)
    snap = _board(["F.Cu", "B.Cu"], [_pad("F.Cu")])
    board = SimpleNamespace(
        get_selection=lambda: _pads(1),
        get_footprints=list,
        get_project=lambda: SimpleNamespace(path=str(tmp_path)),
        name="b.kicad_pcb",
    )
    kicad = SimpleNamespace(get_board=lambda: board)
    monkeypatch.setattr(actions, "KiCad", lambda **how: kicad)
    monkeypatch.setattr(actions.kicad_reader, "read_board", lambda k: snap)
    monkeypatch.setattr(actions, "pad_place", lambda pad, refs: ("J1", "RF", 5 * MM, 5 * MM))
    context["started"] = []


@when("the user opens the window")
def _w_window(context):
    with pytest.raises(SystemExit) as refused:
        actions.run(Path("plugin"), require_port=False, spawn=lambda *a, **k: context["started"].append(a))
    context["refused"] = str(refused.value)


@then("it is refused with the pad's reason, and no process was started")
def _t_window(context):
    assert "no copper on B.Cu under the pad" in context["refused"]
    assert context["started"] == []
