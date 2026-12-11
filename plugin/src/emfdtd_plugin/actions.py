"""The two KiCAD actions' logic (the entry scripts are thin): both export the open board, read-only."""

import subprocess
from pathlib import Path

from kipy import KiCad
from kipy.board_types import Pad

from emfdtd_plugin import drc, geometry, kicad_reader, launcher
from emfdtd_plugin.units import nm_to_m

# How long the plugin waits for one answer of KiCad's, ms. kipy's own 2 s is too short for the open board as
# text: an 83 MB board takes 2.3 s (2026-12-11); KiCad answers "busy" at once rather than making it wait.
REPLY_MS = 60_000


def pad_box(snapshot, board_pad, refs):
    """Bounding box and layer of a selected pad's copper in the snapshot."""
    owner = refs.get(board_pad.parent.value, "") if board_pad.parent else ""
    cx, cy = nm_to_m(board_pad.position.x), nm_to_m(board_pad.position.y)
    for shape in snapshot["copper"]:
        if shape["owner"] == owner and shape["net"] == board_pad.net.name:
            x0, y0, x1, y1 = geometry.bbox(shape["polygon"])
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return (x0, y0, x1, y1), shape["layer"]
    raise RuntimeError(f"pad {owner}:{board_pad.number} has no copper in the snapshot")


def pad_place(board_pad, refs):
    """A selected pad as (footprint reference, net, x, y), its centre in metres like the snapshot's copper."""
    owner = refs.get(board_pad.parent.value, "") if board_pad.parent else ""
    return owner, board_pad.net.name, nm_to_m(board_pad.position.x), nm_to_m(board_pad.position.y)


def empty_zones(board):
    """The open board's copper zones (not rule areas) as [{name, layers}], with the copper layers on which
    each holds no fill polygon; [] if they cannot be read (the list only sharpens a one-pad refusal's reason).

    Not kicad_reader.check_inputs' unfilled list: a generated board saved with `(fill yes)` and no fill
    opens as filled with no polygons (2026-12-09), which that list rightly lets pass (a filled zone may be
    empty), but under a pad it is what the user has to fix."""
    try:
        found = []
        for zone in board.get_zones():
            if zone.is_rule_area():
                continue
            polys = {kicad_reader.layer_name(k): v for k, v in zone.filled_polygons.items()}
            bare = [
                n for n in map(kicad_reader.layer_name, zone.layers) if n.endswith(".Cu") and not polys.get(n)
            ]
            if bare:
                found.append({"name": zone.name or zone.net.name, "layers": bare})
        return found
    except Exception:  # noqa: BLE001 - an older KiCad or a stand-in board: the plain reason still holds
        return []


def port_from_selection(board, snapshot):
    """The port the selected pads make (docs/ux.md, Port definition): one pad, a thin vertical port to the
    copper under it; two pads, a port across the gap between them; none, None. Raises geometry.PortError,
    naming the reason, for more than two pads or a pad that cannot make a port."""
    pads = [item for item in board.get_selection() if isinstance(item, Pad)]
    if not pads:
        return None
    if len(pads) > 2:
        raise geometry.PortError(
            f"{len(pads)} pads are selected: select one pad (a port to the copper under it) or two pads "
            "(a port across the gap between them, RF pad first)"
        )
    refs = {fp.id.value: fp.reference_field.text.value for fp in board.get_footprints()}
    if len(pads) == 1:
        place = pad_place(pads[0], refs)
        return geometry.vertical_port_at(snapshot, *place, empty_zones=empty_zones(board))
    (box_a, layer), (box_b, _) = pad_box(snapshot, pads[0], refs), pad_box(snapshot, pads[1], refs)
    # the nets are the pads': the port's ends are on the pads' bounding boxes and may lie off their copper
    nets = {"net_a": pads[0].net.name, "net_b": pads[1].net.name}
    return {**geometry.port_between(box_a, box_b, layer), **nets}


def add_check(snapshot, kicad, board, project_dir, plugin_dir, spawn=subprocess.Popen):
    """Starts KiCad's own checks on the open board in the background (as KiCad hands it over, with its unsaved
    edits and fill; the saved file if this KiCad cannot, with the reason) and writes into the snapshot which
    result belongs to it, and the zones without fill, which need no check to be known. Nothing that goes wrong
    here stops the export: the window then says that there was no check."""
    project_dir = Path(project_dir)
    work = project_dir / "em-fdtd"
    try:
        nets, snapshot["unfilled_zones"], filled = kicad_reader.check_inputs(board)
        try:
            cli = kicad.get_kicad_binary_path("kicad-cli")
        except Exception:  # noqa: BLE001 - not installed or not told: the check says so itself
            cli = ""
        worker = Path(plugin_dir) / "drc_worker.py"
        tool = str(snapshot.get("board", {}).get("kicad_version", ""))  # a new KiCad may find other things
        board_path = project_dir / board.name
        try:
            text, problem = board.get_as_string(), ""
        except Exception as e:  # noqa: BLE001 - an older KiCad, a board too big for the wait: the saved file
            text, problem = None, f"{type(e).__name__}: {e}"
        found = (filled, text, problem)
        snapshot["drc_key"] = drc.start(board_path, work, cli, nets, worker, spawn, tool, *found)
    except Exception as e:  # noqa: BLE001 - an older KiCad, a full disk: the simulation is what was asked for
        snapshot["drc_key"] = drc.failed(work, drc.unexpected(e))


def run(plugin_dir, require_port, request=None, spawn=subprocess.Popen):
    """Simulate: needs a port from the selected pads (one or two) and starts the run. Open window: shows the
    preview with the selected pads' port, else keeps the previous port. A selection that cannot make a port is
    refused in both, with the reason (raises SystemExit before any check or window starts), so a wrong pad is
    never replaced silently by an old port."""
    kicad = KiCad(timeout_ms=REPLY_MS)
    board = kicad.get_board()
    snapshot = kicad_reader.read_board(kicad)
    try:
        port = port_from_selection(board, snapshot)
    except geometry.PortError as e:
        raise SystemExit(f"No port: {e}.") from None
    if port is None and require_port:
        raise SystemExit(
            "Select one pad (a port to the copper under it) or two pads (a port across the gap between them, "
            "RF pad first), then run the action again."
        )
    project_dir = board.get_project().path  # the folder holding the .kicad_pro
    snapshot["ports"] = [port] if port else launcher.previous_ports(project_dir)
    # before publish: the window looks for the check's result as soon as it reads the snapshot
    add_check(snapshot, kicad, board, project_dir, plugin_dir, spawn)
    launcher.publish(
        snapshot, project_dir, plugin_dir, spawn, request or ("run" if require_port else "preview")
    )
