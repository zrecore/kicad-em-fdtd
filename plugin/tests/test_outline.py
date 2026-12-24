import math
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin import kicad_reader, outline

scenarios("features/outline.feature")

MM = 1_000_000.0


def _rect_lines(w=20, h=10):
    p = [(0, 0), (w * MM, 0), (w * MM, h * MM), (0, h * MM)]
    return [("line", p[i], p[(i + 1) % 4]) for i in range(4)]


@pytest.fixture
def context():
    return {}


@given("Edge.Cuts with a 20 mm by 10 mm rectangle drawn as four lines")
def _g_rect(context):
    context["items"] = _rect_lines()


@given("Edge.Cuts with a 20 mm by 10 mm rectangle whose top right corner is an arc of radius 3 mm")
def _g_round(context):
    r = 3 * MM
    w, h = 20 * MM, 10 * MM
    c = (w - r, h - r)
    mid = (c[0] + r * math.cos(math.radians(45)), c[1] + r * math.sin(math.radians(45)))
    context["items"] = [
        ("line", (0, 0), (w, 0)),
        ("line", (w, 0), (w, h - r)),
        ("arc", (w, h - r), mid, (w - r, h)),
        ("line", (w - r, h), (0, h)),
        ("line", (0, h), (0, 0)),
    ]


@given("Edge.Cuts with a 20 mm by 10 mm rectangle and a circle of radius 2 mm inside it")
def _g_circle(context):
    context["items"] = _rect_lines() + [("circle", (10 * MM, 5 * MM), 2 * MM)]


@given("Edge.Cuts with a 20 mm by 10 mm rectangle and a stray line")
def _g_stray(context):
    context["items"] = _rect_lines() + [("line", (30 * MM, 0), (31 * MM, 5 * MM))]


@when("the outline is read")
def _w_read(context):
    context["outer"], context["cuts"], context["notes"] = outline.board_and_cutouts(context["items"])


@then(parsers.parse("the board is a ring of {n:d} points with an area of {a:d} square mm"))
def _t_ring(context, n, a):
    assert len(context["outer"]) == n
    assert outline.area(context["outer"]) / MM**2 == pytest.approx(a)


@then("there are no cutouts")
def _t_nocuts(context):
    assert context["cuts"] == []


@then(parsers.parse("the board area is less than 200 square mm by about {d:f} square mm"))
def _t_round(context, d):
    assert 200 - outline.area(context["outer"]) / MM**2 == pytest.approx(d, abs=0.03)


@then("the board is the rectangle")
def _t_rect(context):
    assert outline.area(context["outer"]) / MM**2 == pytest.approx(200)


@then(parsers.parse("there is {n:d} cutout of area about {a:f} square mm"))
def _t_cut(context, n, a):
    assert len(context["cuts"]) == n
    assert outline.area(context["cuts"][0]) / MM**2 == pytest.approx(a, rel=0.01)


@then(parsers.parse("the notes mention {n:d} piece that does not close"))
def _t_notes(context, n):
    assert any(f"{n} Edge.Cuts piece" in note for note in context["notes"])


def _panel_items():
    """60 x 40 mm frame, a 40 x 20 mm board centerd, four 1.6 mm slots just outside its edges that stop 2 mm
    short of the corners (the tabs)."""
    s, g = 1.6 * MM, 2 * MM
    x0, x1, y0, y1 = 10 * MM, 50 * MM, 10 * MM, 30 * MM
    items = [("poly", [(0, 0), (60 * MM, 0), (60 * MM, 40 * MM), (0, 40 * MM)])]
    for a, b, c, d in (
        (x0 + g, y0 - s, x1 - g, y0),
        (x0 + g, y1, x1 - g, y1 + s),
        (x0 - s, y0 + g, x0, y1 - g),
        (x1, y0 + g, x1 + s, y1 - g),
    ):
        items.append(("poly", [(a, b), (c, b), (c, d), (a, d)]))
    return items


@given("a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four corner tabs across 1.6 mm slots")
def _g_panel(context):
    context["items"] = _panel_items()


@when("the panel frame is excluded around the board center")
def _w_panel(context):
    """Runs the panel check around the scenario's board center (default 30, 20 mm), with its holes, if any."""
    outer, cuts, _ = outline.board_and_cutouts(context["items"])
    context["notes"] = []
    center = context.get("center", (30 * MM, 20 * MM))
    context["result"] = outline.board_proper(
        outer, cuts, center, mm=MM, holes=context.get("holes", ()), notes=context["notes"]
    )


@then(parsers.parse("the board is about {w:d} mm by {h:d} mm and holds {n:d} slots"))
def _t_proper(context, w, h, n):
    ring, rest, _ = context["result"]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    assert (max(xs) - min(xs)) / MM == pytest.approx(w, abs=0.01)
    assert (max(ys) - min(ys)) / MM == pytest.approx(h, abs=0.01)
    assert len(rest) == n


@then("the notes mention the panel frame")
def _t_panel_note(context):
    assert any("panel frame found" in n for n in context["result"][2])


@then("no panel is found")
def _t_nopanel(context):
    assert context["result"] is None


BOARD = (10 * MM, 50 * MM, 10 * MM, 30 * MM)  # x0, x1, y0, y1 of the 40 x 20 mm board in the 60 x 40 mm panel


def _frame(w=60, h=40):
    """The panel's outer edge as one closed polygon item (mm sizes)."""
    return [("poly", [(0, 0), (w * MM, 0), (w * MM, h * MM), (0, h * MM)])]


def _l_slot_items(gap, s=1.6 * MM):
    """Four L-shaped slots of width `s` wrapping the board's corners, leaving a tab `gap` wide at the middle
    of each edge. Each slot is one closed six-point ring: along half of one edge, around the corner, along
    half of the next edge."""
    x0, x1, y0, y1 = BOARD
    xm, ym, g = (x0 + x1) / 2, (y0 + y1) / 2, gap / 2
    items = []
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):  # corner signs: which corner of the board
        cx, cy = (x0, x1)[sx > 0], (y0, y1)[sy > 0]
        ex, ey = xm + sx * g, ym + sy * g  # slot ends near the mid-edge tabs
        items.append(
            (
                "poly",
                [
                    (ex, cy + sy * s),
                    (cx + sx * s, cy + sy * s),
                    (cx + sx * s, ey),
                    (cx, ey),
                    (cx, cy),
                    (ex, cy),
                ],
            )
        )
    return items


def _tab_rows(pitch=1.0 * MM, n=7, inset=0.4 * MM):
    """Centers of an n-hole perforation row across each mid-edge tab, `inset` inside the board edge."""
    x0, x1, y0, y1 = BOARD
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    off = [(k - (n - 1) / 2) * pitch for k in range(n)]
    rows = [[(xm + o, y0 + inset) for o in off], [(xm + o, y1 - inset) for o in off]]
    rows += [[(x0 + inset, ym + o) for o in off], [(x1 - inset, ym + o) for o in off]]
    return [p for row in rows for p in row]


@given(
    "a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between "
    "L-shaped slots around its corners"
)
def _g_l_slots(context):
    context["items"] = _frame() + _l_slot_items(2 * MM)


@given(
    "a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 8 mm wide between "
    "L-shaped slots around its corners"
)
def _g_l_slots_wide(context):
    context["items"] = _frame() + _l_slot_items(8 * MM)


@given("a row of seven 0.5 mm holes at 1 mm pitch across each tab, just inside the board edge")
def _g_rows(context):
    context["holes"] = [(c, 0.25 * MM) for c in _tab_rows()]


@given("a row of seven 0.5 mm circles at 1 mm pitch on Edge.Cuts across each tab, just inside the board edge")
def _g_rows_cut(context):
    context["items"] += [("circle", c, 0.25 * MM) for c in _tab_rows()]


@given(
    "a 60 mm by 40 mm panel with a round board of radius 15 mm held by four tabs 2 mm wide between arc slots "
    "1.6 mm wide"
)
def _g_arcs(context):
    cx, cy, r, s = 30 * MM, 20 * MM, 15 * MM, 1.6 * MM
    half_tab = math.asin(1.0 / 15.0)  # a 2 mm chord at the board's radius
    items = _frame()
    for q in range(4):
        a0, a1 = q * math.pi / 2 + half_tab, (q + 1) * math.pi / 2 - half_tab
        am = (a0 + a1) / 2

        def at(rad, ang):
            """A point at radius `rad` and angle `ang` around the board center."""
            return (cx + rad * math.cos(ang), cy + rad * math.sin(ang))

        items += [
            ("arc", at(r, a0), at(r, am), at(r, a1)),
            ("line", at(r, a1), at(r + s, a1)),
            ("arc", at(r + s, a1), at(r + s, am), at(r + s, a0)),
            ("line", at(r + s, a0), at(r, a0)),
        ]
    context["items"] = items


@given(
    "a 20 mm by 20 mm panel with a 12 mm by 12 mm board held by four corner tabs across slots 2 mm wide "
    "and 7 mm long"
)
def _g_short_slots(context):
    s, x0, x1, y0, y1 = 2 * MM, 4 * MM, 16 * MM, 4 * MM, 16 * MM
    g = 2.5 * MM  # 12 mm edge - 7 mm slot, split between the two corner tabs
    items = _frame(20, 20)
    for a, b, c, d in (
        (x0 + g, y0 - s, x1 - g, y0),
        (x0 + g, y1, x1 - g, y1 + s),
        (x0 - s, y0 + g, x0, y1 - g),
        (x1, y0 + g, x1 + s, y1 - g),
    ):
        items.append(("poly", [(a, b), (c, b), (c, d), (a, d)]))
    context["items"] = items
    context["center"] = (10 * MM, 10 * MM)


@given(
    "a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four corner tabs across 1.6 mm slots and "
    "a 3 mm by 5 mm cutout inside the board"
)
def _g_grip(context):
    context["items"] = _panel_items() + [("rect", (20 * MM, 15 * MM), (23 * MM, 20 * MM))]


@given("a row of seven 0.5 mm holes at 1 mm pitch across the middle of the board")
def _g_row_plain(context):
    context["holes"] = [((k * MM + 7 * MM, 5 * MM), 0.25 * MM) for k in range(7)]
    context["center"] = (10 * MM, 5 * MM)


@then(parsers.parse("the notes say {n:d} tabs were bridged"))
def _t_tabs(context, n):
    assert context["result"] is not None, context["notes"]
    assert any(f"{n} tabs bridged" in note for note in context["result"][2]), context["result"][2]


@then(parsers.parse("the board area is about {a:d} square mm within 1 percent"))
def _t_area(context, a):
    assert context["result"] is not None, context["notes"]
    assert outline.area(context["result"][0]) / MM**2 == pytest.approx(a, rel=0.01)


@then(parsers.parse("the miss note names {n:d} slot-like cutouts and the tabs that could not be bridged"))
def _t_miss(context, n):
    text = " ".join(context["notes"])
    assert "panel frame not found" in text and f"{n} slot-like cutout" in text and "tab" in text, text


@then(parsers.parse("the miss note names {n:d} perforation row"))
def _t_miss_row(context, n):
    text = " ".join(context["notes"])
    assert "panel frame not found" in text and f"{n} perforation row" in text, text


@then("there is no panel note")
def _t_no_note(context):
    assert context["notes"] == []


def _pad(drill, kind=4):
    """A stand-in kipy pad at (1, 2) mm with the given drill (None: an API without one); kind 4 is unplated
    (PT_NPTH), 1 plated (PT_PTH)."""
    return types.SimpleNamespace(
        position=types.SimpleNamespace(x=1 * MM, y=2 * MM),
        padstack=types.SimpleNamespace(drill=drill),
        pad_type=kind,
    )


@given(
    "unplated pads with a round 0.5 mm drill, a round 3 mm drill and an oval drill, a plated pad with a "
    "round 0.65 mm drill, and a pad with no drill"
)
def _g_pads(context):
    def drill(dx, dy):
        """A stand-in drill of diameters dx by dy mm."""
        return types.SimpleNamespace(diameter=types.SimpleNamespace(x=dx * MM, y=dy * MM))

    context["pads"] = [
        _pad(drill(0.5, 0.5)),
        _pad(drill(3, 3)),
        _pad(drill(1, 2)),
        _pad(drill(0.65, 0.65), kind=1),
        _pad(drill(0, 0)),
        _pad(None),
    ]


@when("the perforation holes are read from the pads")
def _w_holes(context):
    context["notes"] = []
    context["holes"] = kicad_reader.drill_holes(context["pads"], context["notes"])


@then("2 holes are found, of 0.5 mm and 3 mm")
def _t_holes(context):
    assert sorted(round(2 * r / MM, 3) for _, r in context["holes"]) == [0.5, 3.0]


@then(parsers.parse("the notes say the drill of {n:d} unplated pad could not be read"))
def _t_unread(context, n):
    text = " ".join(context["notes"])
    assert f"the drill of {n} unplated pad(s) could not be read" in text, text


@given(
    "a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between "
    "L-shaped slots whose outer edges are drawn as many short pieces near one end"
)
def _g_l_slots_dense_outer(context):
    items = []
    for kind, ring in _l_slot_items(2 * MM):
        a, b = ring[0], ring[1]  # the outer edge from the end near the tab toward the outer corner
        dense = [(a[0] + (b[0] - a[0]) * t / 100, a[1] + (b[1] - a[1]) * t / 100) for t in range(1, 30)]
        items.append((kind, [a, *dense, *ring[1:]]))
    context["items"] = _frame() + items


@given(
    "a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between "
    "L-shaped slots 3.5 mm wide around its corners"
)
def _g_l_slots_too_wide(context):
    context["items"] = _frame() + _l_slot_items(2 * MM, s=3.5 * MM)


@then(parsers.parse("the miss note names {n:d} slot-like cutouts, {w:d} wider than 3 mm"))
def _t_miss_wide(context, n, w):
    text = " ".join(context["notes"])
    assert "panel frame not found" in text and f"{n} slot-like cutout" in text, text
    assert f"{w} wider than 3 mm" in text, text


@given(
    "a 40 mm by 20 mm board with no frame and two thin slots 10 mm long whose ends are 3 mm apart, both "
    "above its middle"
)
def _g_isolation(context):
    slots = [((6.5, 14), (16.5, 15)), ((19.5, 14), (29.5, 15))]  # 1 mm wide, 3 mm between the facing ends
    context["items"] = _rect_lines(40, 20) + [
        ("rect", (a[0] * MM, a[1] * MM), (b[0] * MM, b[1] * MM)) for a, b in slots
    ]
    context["center"] = (20 * MM, 10 * MM)


class BoardPolygon:
    """Stand-in for kipy's BoardPolygon on Edge.Cuts (kicad_reader dispatches on the class name)."""

    def __init__(self, points):
        from kipy.proto.board.board_types_pb2 import BoardLayer

        self.layer = BoardLayer.BL_Edge_Cuts
        node = lambda p: types.SimpleNamespace(has_point=True, point=types.SimpleNamespace(x=p[0], y=p[1]))  # noqa: E731
        self.polygons = [
            types.SimpleNamespace(outline=types.SimpleNamespace(nodes=[node(p) for p in points]))
        ]


class _OpenBoard:
    """Stand-in for an open kipy board: Edge.Cuts polygons, footprints at the board's middle, and pads."""

    name = "panel-fixture"

    def __init__(self, items, pads=()):
        self._shapes = [BoardPolygon(item[1]) for item in items]
        self._pads = list(pads)

    def get_shapes(self):
        """The Edge.Cuts shapes."""
        return self._shapes

    def get_footprints(self):
        """Three footprints at the board's middle (the exporter's seed is their median)."""
        return [types.SimpleNamespace(position=types.SimpleNamespace(x=30 * MM, y=20 * MM))] * 3

    def get_pads(self):
        """The footprints' pads."""
        return self._pads


@given(
    "an open KiCad board drawn as a panel with tabs 8 mm wide between L-shaped slots and no perforation holes"
)
def _g_open_board(context):
    context["board_items"] = _frame() + _l_slot_items(8 * MM)
    context["pads"] = []


@given("footprints on it with rows of unplated 0.5 mm holes across each tab")
def _g_open_pads(context):
    from kipy.proto.board.board_types_pb2 import PadType

    context["pads"] = [
        types.SimpleNamespace(
            pad_type=PadType.PT_NPTH,
            position=types.SimpleNamespace(x=c[0], y=c[1]),
            padstack=types.SimpleNamespace(
                drill=types.SimpleNamespace(diameter=types.SimpleNamespace(x=0.5 * MM, y=0.5 * MM))
            ),
        )
        for c in _tab_rows()
    ]


@when("the open board is exported")
def _w_export(context, monkeypatch):
    """Runs kicad_reader.read_board on the stand-in board; only the stackup, copper, via and part readers are
    replaced (minimal valid data), so the outline, the drill holes and the snapshot are the real code."""
    board = _OpenBoard(context["board_items"], context["pads"])
    kicad = types.SimpleNamespace(get_board=lambda: board, get_version=lambda: "9.0.0")
    stack = [
        {"name": "F.Cu", "kind": "copper", "thickness": 35e-6},
        {"name": "core", "kind": "dielectric", "thickness": 1.5e-3, "epsilon_r": 4.4, "loss_tangent": 0.02},
    ]
    monkeypatch.setattr(kicad_reader, "read_stackup", lambda b, d, n: stack)
    monkeypatch.setattr(kicad_reader, "read_copper", lambda b, layers, n: [])
    monkeypatch.setattr(kicad_reader, "read_vias", lambda b: [])
    monkeypatch.setattr(kicad_reader, "read_components", lambda b, n: [])
    context["snap"] = kicad_reader.read_board(kicad, defaults={})


@then("the snapshot has no board proper")
def _t_no_proper(context):
    assert "board_proper" not in context["snap"]


@then("the snapshot's notes say the panel frame was not found")
def _t_snap_miss(context):
    assert any("panel frame not found" in n for n in context["snap"]["notes"]), context["snap"]["notes"]


@then("the snapshot has a board proper about 40 mm by 20 mm")
def _t_snap_proper(context):
    ring = context["snap"]["board_proper"]["outline"]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    assert (max(xs) - min(xs)) * 1e3 == pytest.approx(40, abs=0.01)
    assert (max(ys) - min(ys)) * 1e3 == pytest.approx(20, abs=0.01)


@then(parsers.parse("the snapshot's notes say {n:d} tabs were bridged"))
def _t_snap_tabs(context, n):
    assert any(f"{n} tabs bridged" in note for note in context["snap"]["notes"]), context["snap"]["notes"]
