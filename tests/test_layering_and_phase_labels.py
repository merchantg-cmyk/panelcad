"""Focused regression tests for core layering extractions and phase wire label order."""

from __future__ import annotations

from pathlib import Path

from panelcad.api.session import Session
from panelcad.convert.flags import sheet_flags
from panelcad.core.models import Component, Project, Sheet
from panelcad.core.notes_geometry import notes_rect as core_notes_rect
from panelcad.core.terminal_strip import family_strips as core_family_strips
from panelcad.core.zones import zone_grid
from panelcad.render.label_avoid import clear_resolved_labels, covered_labels, resolve_labels
from panelcad.render.painter import notes_rect as painter_notes_rect
from panelcad.render.terminal_strip import _family_strips as render_family_strips
from panelcad.render.wire_labels import mark_box
from tests.test_convert_multipage import build_multipage_conveyor_iec
from tests.test_convert_standard import _convert


def test_core_terminal_strip_family_strips_matches_render_reexport() -> None:
    assert render_family_strips is core_family_strips
    s = Session.create("StripFamily")
    sch = s.sheet()
    sch.components.append(
        Component(
            id="X1-1",
            library_id="iec.terminals.feed_through",
            x=40.0,
            y=40.0,
            properties={"strip": "X1", "terminal": "1"},
        )
    )
    sch.components.append(
        Component(
            id="X2-1",
            library_id="iec.terminals.feed_through",
            x=80.0,
            y=40.0,
            properties={"strip": "X2", "terminal": "1"},
        )
    )
    s.project.sheets.append(Sheet(id="t_x1", title="X1", kind="terminal", strip="X1", strip_part=1))
    assert core_family_strips(s.project, s.catalog, "X1") == ["X1", "X2"]


def test_core_notes_geometry_matches_painter_reexport_and_clamps() -> None:
    assert painter_notes_rect is core_notes_rect
    sheet = Sheet(id="s1", title="S1", kind="schematic")
    grid = zone_grid(sheet)
    auto_note = Component(
        id="N1",
        library_id="iec.notes.block",
        x=grid.wx + grid.ww - 5.0,
        y=grid.wy + grid.wh - 5.0,
        properties={"text": "Auto-sized note kept inside frame."},
    )
    nx, ny, nw, nh = core_notes_rect(auto_note, sheet=sheet)
    assert nx >= grid.wx - 1e-6
    assert ny >= grid.wy - 1e-6
    assert nx + nw <= grid.wx + grid.ww + 1e-6
    assert ny + nh <= grid.wy + grid.wh + 1e-6

    explicit = Component(
        id="N2",
        library_id="iec.notes.block",
        x=grid.wx + grid.ww - 20.0,
        y=grid.wy + 10.0,
        properties={"text": "Explicit width note.", "width": 120.0},
    )
    ex, ey, ew, _eh = core_notes_rect(explicit, sheet=sheet)
    assert ex == explicit.x
    assert ey == explicit.y
    assert ew == 120.0


def test_converted_power_sheet_phase_labels_preserve_left_to_right_order(tmp_path: Path) -> None:
    session = build_multipage_conveyor_iec(include_power_sheet=True)
    _convert(session, "nema", tmp_path, "phase-order")
    main_sheet = session.sheet("main")
    clear_resolved_labels()
    resolved = resolve_labels(session.project, session.catalog, main_sheet, ladder=False)
    specs = resolved.specs or {}

    assert sheet_flags(session, "main") == []
    assert covered_labels(session.project, session.catalog, main_sheet, ladder=False) == []

    by_num = {w.number: w for w in main_sheet.wires}
    for group in (("101", "104", "107"), ("102", "105", "108"), ("103", "106", "109")):
        centers: list[float] = []
        boxes: list[tuple[float, float, float, float]] = []
        wire_xs: list[float] = []
        for num in group:
            wire = by_num[num]
            pts = resolved.routes[wire.id]
            mark = resolved.marks[wire.id]
            box = mark_box(mark[0], mark[1], wire.drawn_mark(ladder=False), align=mark[2], spec=specs.get(wire.id, ""))
            centers.append((box[0] + box[2]) * 0.5)
            boxes.append(box)
            wire_xs.append(sum(p.x for p in pts) / len(pts))
        assert centers[0] < centers[1] < centers[2], (group, centers)
        assert boxes[1][0] > wire_xs[0] and boxes[1][2] < wire_xs[2], (group, boxes[1], wire_xs)


def test_tight_vertical_three_phase_wide_labels_stay_in_order() -> None:
    s = Session.create("TightWidePower")
    sh = s.sheet()
    sh.drawing_style = "freeform"
    s.place("iec.protection.overload_9a", ref="OL1", x=60.0, y=80.0, snap=False)
    s.place("nema.loads.motor_3ph", ref="MTR1", x=60.0, y=132.0, snap=False)
    w1 = s.wire("OL1.2", "MTR1.T1", number="M1_T1")
    w2 = s.wire("OL1.4", "MTR1.T2", number="M1_T2")
    w3 = s.wire("OL1.6", "MTR1.T3", number="M1_T3")
    proj = Project(name="TightWidePower", sheets=[sh])
    s.project = proj

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False)
    specs = resolved.specs or {}

    centers = []
    boxes = []
    wire_xs = []
    for wire in (w1, w2, w3):
        pts = resolved.routes[wire.id]
        mark = resolved.marks[wire.id]
        box = mark_box(mark[0], mark[1], wire.drawn_mark(ladder=False), align=mark[2], spec=specs.get(wire.id, ""))
        centers.append((box[0] + box[2]) * 0.5)
        boxes.append(box)
        wire_xs.append(sum(p.x for p in pts) / len(pts))

    assert centers[0] < centers[1] < centers[2], centers
    assert boxes[1][0] > wire_xs[0] and boxes[1][2] < wire_xs[2], (boxes[1], wire_xs)
    assert covered_labels(s.project, s.catalog, sh, ladder=False) == []
