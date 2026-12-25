"""Regression tests ensuring place_wire_marks callers pass project."""

from __future__ import annotations

from panelcad.api.session import Session
from panelcad.examples.dol import build_dol
from panelcad.examples.power_budget import build_plc_hoa
from panelcad.importer import geometry as importer_geometry
from panelcad.render import label_avoid, wire_labels, wiring
from panelcad.render.io_ladder import draw_io_sheet
from panelcad.render.network import draw_network_sheet
from panelcad.render.painter import Painter
from panelcad.render.sheet_labels import pin_caption_boxes
from panelcad.render.wire_labels import place_wire_marks
from panelcad.render.wiring import route_sheet_wires


class _RecordingPainter(Painter):
    def __init__(self) -> None:
        self.texts: list[tuple[float, float, str, str]] = []

    def set_stroke(self, color: str, width: float) -> None:
        return None

    def set_fill(self, color: str | None) -> None:
        return None

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        return None

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        return None

    def circle(self, x: float, y: float, r: float) -> None:
        return None

    def polyline(self, points: list[tuple[float, float]]) -> None:
        return None

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        align: str = "middle",
        rotate: float = 0,
        *,
        bold: bool = False,
    ) -> None:
        self.texts.append((x, y, text, align))


def _make_unstamped_sheet(kind: str, *, wire_number: str) -> tuple[Session, object, object]:
    session = Session.create("Unstamped Ladder Marks")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    session.add_sheet("target", title="Target", kind=kind)
    sheet = session.sheet("target")
    sheet.drawing_style = ""
    session.place("nema.power.psu_24v_5a", ref="PS1", x=60.0, y=60.0, sheet_id="target", snap=False)
    if kind == "io":
        session.place("adc.click.c0_16nd3", ref="A1", x=220.0, y=40.0, sheet_id="target", snap=False)
    session.place(
        "iec.terminals.feed_through", ref="X1", x=111.0, y=66.0, sheet_id="target", snap=False
    )
    wire = session.wire("PS1.plus", "X1.A", number=wire_number, sheet_id="target")
    return session, sheet, wire


def test_draw_network_sheet_passes_project_to_place_wire_marks(monkeypatch) -> None:
    session, sheet, wire = _make_unstamped_sheet("network", wire_number="101")

    assert sheet.drawing_style == ""
    assert session.project.title_block.drawing_style == "ladder"

    caps_with = pin_caption_boxes(sheet, session.catalog, project=session.project)
    caps_without = pin_caption_boxes(sheet, session.catalog)
    assert caps_with
    assert caps_with != caps_without

    routes = route_sheet_wires(sheet, session.catalog)
    expected_with = place_wire_marks(
        sheet, session.catalog, routes, ladder=False, project=session.project
    )
    expected_without = place_wire_marks(sheet, session.catalog, routes, ladder=False)
    assert expected_with != expected_without

    seen: list[tuple[bool, object, dict[str, tuple[float, float, str]]]] = []
    real_place = wire_labels.place_wire_marks

    def _spy(sh, cat, rts, *, ladder=False, project=None):
        result = real_place(sh, cat, rts, ladder=ladder, project=project)
        seen.append((ladder, project, result))
        return result

    monkeypatch.setattr(wire_labels, "place_wire_marks", _spy)

    painter_with = _RecordingPainter()
    draw_network_sheet(painter_with, sheet, session.catalog, project=session.project)

    assert len(seen) == 1
    assert seen[0][0] is False
    assert seen[0][1] is session.project
    assert seen[0][2] == expected_with
    mx, my, malign = expected_with[wire.id]
    nx, ny, nalign = expected_without[wire.id]
    assert (mx, my, "101", malign) in painter_with.texts
    assert (nx, ny, "101", nalign) not in painter_with.texts

    painter_without = _RecordingPainter()
    draw_network_sheet(painter_without, sheet, session.catalog)

    assert len(seen) == 2
    assert seen[1][0] is False
    assert seen[1][1] is None
    assert seen[1][2] == expected_without
    assert (nx, ny, "101", nalign) in painter_without.texts


def test_draw_io_sheet_fallback_passes_project_to_place_wire_marks(monkeypatch) -> None:
    session, sheet, wire = _make_unstamped_sheet("io", wire_number="24V-1")

    assert sheet.drawing_style == ""
    assert session.project.title_block.drawing_style == "ladder"

    caps_with = pin_caption_boxes(sheet, session.catalog, project=session.project)
    caps_without = pin_caption_boxes(sheet, session.catalog)
    assert caps_with
    assert caps_with != caps_without

    routes_with = route_sheet_wires(sheet, session.catalog, project=session.project)
    routes_without = route_sheet_wires(sheet, session.catalog)
    expected_with = place_wire_marks(
        sheet, session.catalog, routes_with, ladder=False, project=session.project
    )
    expected_same_routes_without = place_wire_marks(
        sheet, session.catalog, routes_with, ladder=False
    )
    expected_without = place_wire_marks(sheet, session.catalog, routes_without, ladder=False)
    assert expected_with != expected_same_routes_without
    assert expected_with != expected_without

    seen: list[tuple[bool, object, dict[str, tuple[float, float, str]]]] = []
    real_place = wire_labels.place_wire_marks

    def _spy(sh, cat, rts, *, ladder=False, project=None):
        result = real_place(sh, cat, rts, ladder=ladder, project=project)
        seen.append((ladder, project, result))
        return result

    def _fail_resolve(*args, **kwargs):
        raise ValueError("force fallback placement")

    monkeypatch.setattr(label_avoid, "resolve_labels", _fail_resolve)
    monkeypatch.setattr(wire_labels, "place_wire_marks", _spy)

    painter_with = _RecordingPainter()
    draw_io_sheet(painter_with, sheet, session.catalog, project=session.project)

    assert len(seen) == 1
    assert seen[0][0] is False
    assert seen[0][1] is session.project
    assert seen[0][2] == expected_with
    mx, my, malign = expected_with[wire.id]
    nx, ny, nalign = expected_without[wire.id]
    assert (mx, my, "24V-1", malign) in painter_with.texts
    assert (nx, ny, "24V-1", nalign) not in painter_with.texts

    painter_without = _RecordingPainter()
    draw_io_sheet(painter_without, sheet, session.catalog)

    assert len(seen) == 2
    assert seen[1][0] is False
    assert seen[1][1] is None
    assert seen[1][2] == expected_without
    assert (nx, ny, "24V-1", nalign) in painter_without.texts


def test_geometry_problems_passes_project_to_place_wire_marks(monkeypatch) -> None:
    session = build_plc_hoa()
    session.project.title_block.drawing_style = "ladder"
    sheet = session.sheet("motor-control")
    sheet.drawing_style = ""
    # Make a short rail stub label wide enough that knowing the vertical ladder
    # rail (from project.title_block.drawing_style) moves its mark off the rail.
    rail_wire = next(w for w in sheet.wires if w.frm == "24V" and w.to == "ES1.1")
    rail_wire.number = "24VDC-SUPPLY"

    assert sheet.drawing_style == ""
    assert session.project.title_block.drawing_style == "ladder"

    caps_with = pin_caption_boxes(sheet, session.catalog, project=session.project)
    caps_without = pin_caption_boxes(sheet, session.catalog)
    assert caps_with
    assert caps_with != caps_without

    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    expected_with = place_wire_marks(
        sheet, session.catalog, routes, ladder=True, project=session.project
    )
    expected_ladder_without = place_wire_marks(sheet, session.catalog, routes, ladder=True)
    expected_without = place_wire_marks(sheet, session.catalog, routes, ladder=False)
    assert expected_with != expected_ladder_without
    assert expected_with != expected_without

    seen: list[tuple[str, bool, object, dict[str, tuple[float, float, str]]]] = []
    real_place = importer_geometry.place_wire_marks

    def _spy(sh, cat, rts, *, ladder=False, project=None):
        result = real_place(sh, cat, rts, ladder=ladder, project=project)
        seen.append((sh.id, ladder, project, result))
        return result

    monkeypatch.setattr(importer_geometry, "place_wire_marks", _spy)

    problems = importer_geometry.geometry_problems(session.project, session.catalog)
    assert isinstance(problems, list)

    control_calls = [row for row in seen if row[0] == "motor-control"]
    assert len(control_calls) == 1
    assert control_calls[0][1] is True
    assert control_calls[0][2] is session.project
    assert control_calls[0][3] == expected_with
    assert control_calls[0][3] != expected_ladder_without
    assert control_calls[0][3] != expected_without

    # Backwards compatibility: omitting project on _text_on_wire keeps no-project behavior.
    seen.clear()
    no_proj_problems = importer_geometry._text_on_wire(sheet, session.catalog, routes)
    assert isinstance(no_proj_problems, list)
    assert len(seen) == 1
    assert seen[0][1] is False
    assert seen[0][2] is None
    assert seen[0][3] == expected_without

    # Stamped ladder sheets preserve ladder=True while still threading project.
    seen.clear()
    sheet.drawing_style = "ladder"
    stamped_problems = importer_geometry.geometry_problems(session.project, session.catalog)
    assert isinstance(stamped_problems, list)
    stamped_calls = [row for row in seen if row[0] == "motor-control"]
    assert len(stamped_calls) == 1
    assert stamped_calls[0][1] is True
    assert stamped_calls[0][2] is session.project


def test_draw_network_sheet_passes_project_to_route_sheet_wires(monkeypatch) -> None:
    session = build_dol()
    sheet = session.sheet("ethernet")

    unset = object()
    seen: list[tuple[str, object]] = []
    real_route = wiring.route_sheet_wires

    def _spy(sh, cat, *, project=unset):
        assert project is not unset
        seen.append((sh.id, project))
        return real_route(sh, cat, project=project)

    monkeypatch.setattr(wiring, "route_sheet_wires", _spy)

    draw_network_sheet(_RecordingPainter(), sheet, session.catalog, project=session.project)
    assert seen == [("ethernet", session.project)]

    draw_network_sheet(_RecordingPainter(), sheet, session.catalog)
    assert seen == [("ethernet", session.project), ("ethernet", None)]


def test_geometry_problems_passes_project_to_route_sheet_wires(monkeypatch) -> None:
    session = build_plc_hoa()
    session.project.title_block.drawing_style = "ladder"
    sheet = session.sheet("motor-control")
    sheet.drawing_style = ""

    unset = object()
    seen: list[tuple[str, object]] = []
    real_route = importer_geometry.route_sheet_wires

    def _spy(sh, cat, *, project=unset):
        assert project is not unset
        seen.append((sh.id, project))
        return real_route(sh, cat, project=project)

    monkeypatch.setattr(importer_geometry, "route_sheet_wires", _spy)

    problems = importer_geometry.geometry_problems(session.project, session.catalog)
    assert isinstance(problems, list)
    expected_ids = [
        sh.id
        for sh in session.project.sheets
        if sh.kind not in {"panel_layout", "door_layout"}
    ]
    assert [row[0] for row in seen] == expected_ids
    assert all(proj is session.project for _sid, proj in seen)
    assert ("motor-control", session.project) in seen
