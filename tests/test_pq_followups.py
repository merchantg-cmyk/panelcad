"""Regression tests for note check labels, vertical IEC E-stop NC blades, and off-sheet note drags."""

from __future__ import annotations

import os

import pytest

from panelcad import Session
from panelcad.core.models import Component
from panelcad.core.pin_ink import pin_gap
from panelcad.library.catalog import default_catalog
from panelcad.render.painter import notes_rect
from panelcad.render.svg import sheet_to_svg
from panelcad.render.titleblock import working_rect


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _note_item(canvas, ref: str):
    from panelcad.gui.canvas import ComponentItem

    return next(
        item
        for item in canvas.scene.items()
        if isinstance(item, ComponentItem) and item.component_id == ref
    )


def _drag_scene(canvas, app, start_scene, end_scene) -> None:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    mid = QPointF((start_scene.x() + end_scene.x()) / 2.0, (start_scene.y() + end_scene.y()) / 2.0)
    canvas.centerOn(mid)
    app.processEvents()
    p_start = canvas.mapFromScene(start_scene)
    p_end = canvas.mapFromScene(end_scene)
    rect = canvas.viewport().rect()
    if not (rect.contains(p_start) and rect.contains(p_end)):
        canvas.fit_page()
        app.processEvents()
        p_start = canvas.mapFromScene(start_scene)
        p_end = canvas.mapFromScene(end_scene)
    assert rect.contains(p_start) and rect.contains(p_end), (p_start, p_end, rect)
    vp = canvas.viewport()
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p_start)
    app.processEvents()
    mid_pt = QPoint((p_start.x() + p_end.x()) // 2, (p_start.y() + p_end.y()) // 2)
    QTest.mouseMove(vp, mid_pt)
    app.processEvents()
    QTest.mouseMove(vp, p_end)
    app.processEvents()
    QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p_end)
    app.processEvents()


def test_note_check_ids_have_plain_problems_panel_labels() -> None:
    from panelcad.gui.problems import _CHECK_LABELS, check_label

    for check_id in ("note_outside_frame", "note_overlap"):
        assert check_id in _CHECK_LABELS
        label = check_label(check_id)
        assert label != check_id
        assert "_" not in label
        assert label.strip()

    s = Session.create("NoteLabels")
    sheet = s.sheet()
    wx, wy, ww, _wh = working_rect(sheet)
    s.place("iec.power.psu_24v_5a", ref="G1", x=100.0, y=80.0, snap=False)
    s.place(
        "iec.notes.block",
        ref="N_OVERLAP",
        x=108.0,
        y=88.0,
        snap=False,
        properties={"text": "Overlaps PSU."},
    )
    s.place(
        "iec.notes.block",
        ref="N_OUTSIDE",
        x=wx + ww - 20.0,
        y=wy + 20.0,
        snap=False,
        properties={"text": "Extends outside frame.", "width": 80.0},
    )
    findings = s.design_checks()
    seen = {row.get("check") for row in findings}
    assert {"note_overlap", "note_outside_frame"} <= seen
    for check_id in ("note_overlap", "note_outside_frame"):
        assert check_label(check_id) == _CHECK_LABELS[check_id]


def test_iec_vertical_estop_nc_blades_meet_both_contacts() -> None:
    cat = default_catalog()
    dev = cat.get("iec.operators.estop_2nc_v")

    assert dev.schematic_width == pytest.approx(44.0)
    assert dev.schematic_height == pytest.approx(48.0)
    pins_by_id = {p.id: (p.x, p.y, p.side) for p in dev.pins}
    assert pins_by_id == {
        "11": (18.0, 0.0, "top"),
        "12": (18.0, 48.0, "bottom"),
        "21": (36.0, 0.0, "top"),
        "22": (36.0, 48.0, "bottom"),
    }

    comp = Component(id="SF1", library_id=dev.library_id, x=80.0, y=60.0)
    for pin in dev.pins:
        assert pin_gap(dev, comp, pin) == 0.0, f"pin {pin.id} has ink gap"

    lines = [p for p in dev.primitives if p.type == "line"]
    blades = [p for p in lines if p.x != p.x2 and p.y != p.y2]
    assert len(blades) == 2

    for pole_x in (18.0, 36.0):
        # Upper and lower stems must reach the contact zone.
        upper_stems = [
            p for p in lines if p.x == p.x2 == pole_x and min(p.y, p.y2) == 0.0 and max(p.y, p.y2) == 18.0
        ]
        lower_stems = [
            p for p in lines if p.x == p.x2 == pole_x and min(p.y, p.y2) == 30.0 and max(p.y, p.y2) == 48.0
        ]
        assert upper_stems, f"missing upper stem at x={pole_x}"
        assert lower_stems, f"missing lower stem at x={pole_x}"

        # Upper fixed contact lug at y=18.
        upper_bars = [
            p
            for p in lines
            if p.y == p.y2 == 18.0 and min(p.x, p.x2) <= pole_x <= max(p.x, p.x2) and p.x != p.x2
        ]
        assert upper_bars, f"missing upper fixed contact bar at x={pole_x}, y=18"
        bar = upper_bars[0]
        bar_min_x, bar_max_x = min(bar.x, bar.x2), max(bar.x, bar.x2)

        # Find this pole's diagonal blade.
        pole_blades = [b for b in blades if min(b.x, b.x2) >= pole_x - 5.0 and max(b.x, b.x2) <= pole_x + 8.0]
        assert len(pole_blades) == 1
        blade = pole_blades[0]

        # Blade must reach the lower contact at y=30 (no open gap at y=28).
        assert max(blade.y, blade.y2) == pytest.approx(30.0)
        # Blade must meet/cross the upper fixed contact bar at y=18.
        assert min(blade.y, blade.y2) <= 18.0
        t_upper = (18.0 - blade.y) / (blade.y2 - blade.y)
        assert 0.0 <= t_upper <= 1.0
        x_at_upper = blade.x + t_upper * (blade.x2 - blade.x)
        assert bar_min_x <= x_at_upper <= bar_max_x

        t_lower = (30.0 - blade.y) / (blade.y2 - blade.y)
        assert 0.0 <= t_lower <= 1.0
        x_at_lower = blade.x + t_lower * (blade.x2 - blade.x)
        # Lower fixed contact bar at y=30 must exist, and the blade must land on it.
        lower_bars = [
            p
            for p in lines
            if p.y == p.y2 == 30.0 and min(p.x, p.x2) <= pole_x <= max(p.x, p.x2) and p.x != p.x2
        ]
        assert lower_bars, f"missing lower fixed contact bar at x={pole_x}, y=30"
        low = lower_bars[0]
        assert min(low.x, low.x2) <= x_at_lower <= max(low.x, low.x2)

    # Renders cleanly to SVG.
    s = Session.create("VerticalEstop")
    s.place("iec.operators.estop_2nc_v", ref="SF1", x=80.0, y=60.0, snap=False)
    svg = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
    assert "<line " in svg


@pytest.mark.parametrize(
    "start_x,start_y,drag_dx,drag_dy",
    [
        (650.0, 120.0, -24.0, 0.0),
        (-200.0, 100.0, 24.0, 0.0),
    ],
)
def test_off_sheet_note_inward_drag_moves_immediately_and_undoes_cleanly(
    start_x: float,
    start_y: float,
    drag_dx: float,
    drag_dy: float,
) -> None:
    from PySide6.QtCore import QPointF

    from panelcad.gui.canvas import SchematicView

    app = _app()
    s = Session.create("OffSheetNoteDrag")
    s.set_title_block(standard="IEC")
    note = s.place(
        "iec.notes.block",
        ref="N1",
        x=start_x,
        y=start_y,
        snap=False,
        properties={"text": "Off-sheet note clamped inside frame."},
    )
    s._undo.clear()
    s._undo_tip = None
    s._redo.clear()
    s._redo_tip = None

    nx0, ny0, nw0, nh0 = notes_rect(note, sheet=s.sheet())
    assert abs(nx0 - start_x) > 50.0, "test precondition: note must start clamped far off-sheet"

    view = SchematicView(s)
    try:
        view.resize(1300, 900)
        view.show()
        app.processEvents()
        view.fit_page()
        view.set_select_mode()
        app.processEvents()

        # Small inward drag starting at the center of the clamped rendered box.
        center0 = QPointF(nx0 + nw0 / 2.0, ny0 + nh0 / 2.0)
        target = QPointF(center0.x() + drag_dx, center0.y() + drag_dy)
        _drag_scene(view, app, center0, target)

        comp = s.sheet().component("N1")
        nx1, ny1, nw1, nh1 = notes_rect(comp, sheet=s.sheet())
        if drag_dx < 0:
            assert nx1 < nx0 - 12.0, f"expected immediate leftward move from {nx0}, got {nx1} (comp.x={comp.x})"
        else:
            assert nx1 > nx0 + 12.0, f"expected immediate rightward move from {nx0}, got {nx1} (comp.x={comp.x})"
        assert abs(nx1 - (nx0 + drag_dx)) <= 4.0

        # Hit-test shape and SVG output match the moved notes_rect.
        item = _note_item(view, "N1")
        center1 = QPointF(nx1 + nw1 / 2.0, ny1 + nh1 / 2.0)
        assert item.shape().contains(item.mapFromScene(center1))
        svg_moved = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
        assert f'<rect x="{nx1:.3f}" y="{ny1:.3f}"' in svg_moved

        # Single Undo restores the original off-sheet stored coordinates and clamped render.
        assert len(s._undo) == 1
        assert s.undo() is True
        view._resync_items_from_model()
        app.processEvents()

        restored = s.sheet().component("N1")
        assert restored.x == pytest.approx(start_x)
        assert restored.y == pytest.approx(start_y)
        assert notes_rect(restored, sheet=s.sheet())[:2] == pytest.approx((nx0, ny0))
        assert item.shape().contains(item.mapFromScene(center0))

        # Redo moves it right back.
        assert s.redo() is True
        view._resync_items_from_model()
        app.processEvents()

        redone = s.sheet().component("N1")
        assert notes_rect(redone, sheet=s.sheet())[:2] == pytest.approx((nx1, ny1))
        assert item.shape().contains(item.mapFromScene(center1))
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_off_sheet_note_plain_click_selects_without_mutating_or_pushing_undo() -> None:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    from panelcad.gui.canvas import SchematicView

    app = _app()
    s = Session.create("OffSheetNoteClick")
    s.set_title_block(standard="IEC")
    note = s.place(
        "iec.notes.block",
        ref="N1",
        x=650.0,
        y=120.0,
        snap=False,
        properties={"text": "Click only note."},
    )
    s._undo.clear()
    s._undo_tip = None
    nx0, ny0, nw0, nh0 = notes_rect(note, sheet=s.sheet())

    view = SchematicView(s)
    try:
        view.resize(1300, 900)
        view.show()
        app.processEvents()
        view.fit_page()
        view.set_select_mode()
        app.processEvents()

        center = QPointF(nx0 + nw0 / 2.0, ny0 + nh0 / 2.0)
        pt = view.mapFromScene(center)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        app.processEvents()

        comp = s.sheet().component("N1")
        assert comp.x == pytest.approx(650.0)
        assert comp.y == pytest.approx(120.0)
        assert not s.can_undo()
        item = _note_item(view, "N1")
        assert item.isSelected()
        assert item.shape().contains(item.mapFromScene(center))
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_in_frame_note_drags_normally_with_undo_and_redo() -> None:
    from PySide6.QtCore import QPointF

    from panelcad.gui.canvas import SchematicView

    app = _app()
    s = Session.create("InFrameNoteDrag")
    s.set_title_block(standard="IEC")
    note = s.place(
        "iec.notes.block",
        ref="N1",
        x=100.0,
        y=80.0,
        snap=False,
        properties={"text": "Normal inside-frame note."},
    )
    s._undo.clear()
    s._undo_tip = None
    nx0, ny0, nw0, nh0 = notes_rect(note, sheet=s.sheet())
    assert nx0 == pytest.approx(100.0)
    assert ny0 == pytest.approx(80.0)

    view = SchematicView(s)
    try:
        view.resize(1300, 900)
        view.show()
        app.processEvents()
        view.fit_page()
        view.set_select_mode()
        app.processEvents()

        start = QPointF(nx0 + nw0 / 2.0, ny0 + nh0 / 2.0)
        end = QPointF(start.x() + 20.0, start.y() + 14.0)
        _drag_scene(view, app, start, end)

        comp = s.sheet().component("N1")
        assert comp.x == pytest.approx(120.0, abs=2.0)
        assert comp.y == pytest.approx(94.0, abs=2.0)
        moved_xy = (comp.x, comp.y)
        assert len(s._undo) == 1

        assert s.undo() is True
        assert (s.sheet().component("N1").x, s.sheet().component("N1").y) == pytest.approx((100.0, 80.0))

        assert s.redo() is True
        assert (s.sheet().component("N1").x, s.sheet().component("N1").y) == pytest.approx(moved_xy)
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()
