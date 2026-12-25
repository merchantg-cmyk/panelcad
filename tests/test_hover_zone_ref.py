"""Unit and offscreen Qt GUI tests for sheet-zone hover readout and Copy Ref pinning."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.core.geometry import Page
from panelcad.core.models import Sheet
from panelcad.core.zones import zone_at, zone_grid
from panelcad.gui.canvas_items import ComponentItem, PinItem, SheetZoneOverlayItem, WireItem
from panelcad.gui.hover_ref import (
    SEPARATOR,
    HoverRefState,
    border_zone_layout,
    format_hover_ref,
    format_zone,
    resolve_hover_target,
    wire_display_label,
)
from panelcad.gui.main_window import MainWindow
from panelcad.render.painter import Painter
from panelcad.render.titleblock import _draw_zones, working_rect


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _build_nema_dol_session() -> Session:
    session = Session.create("NEMA DOL Test", sheet_id="power", title="Power")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    session.insert_circuit("dol", control="local")
    session.number_wires(overwrite=True)
    session.set_active_sheet("power")
    return session


class _RecordingPainter(Painter):
    """Minimal Painter implementation to verify _draw_zones coordinates 1:1."""

    def __init__(self) -> None:
        self.texts: list[tuple[float, float, str, float]] = []
        self.lines: list[tuple[float, float, float, float]] = []

    def set_stroke(self, color: str, width: float) -> None:
        return

    def set_fill(self, color: str | None) -> None:
        return

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        return

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.lines.append((x1, y1, x2, y2))

    def circle(self, x: float, y: float, r: float) -> None:
        return

    def polyline(self, points: list[tuple[float, float]]) -> None:
        return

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
        self.texts.append((x, y, text, size))


# ---------------------------------------------------------------------------
# Pure unit tests (no Qt display required)
# ---------------------------------------------------------------------------


def test_zone_corners_centers_and_printed_border_match_1_to_1() -> None:
    """Cell corners/centers map to A1..last cell and match printed _draw_zones 1:1."""

    for size, orient in (("A3", "landscape"), ("A4", "landscape"), ("A4", "portrait")):
        sheet = Sheet(
            id="s1",
            title="Sheet 1",
            page=Page(size=size, orientation=orient),
        )
        grid = zone_grid(sheet)
        layout = border_zone_layout(sheet)

        # Top-left corner is A1; bottom-right corner is last row letter + last column number.
        top_left_zone, tl_row, tl_col, tl_ri = format_zone(sheet, grid.wx + 0.1, grid.wy + 0.1)
        assert (top_left_zone, tl_row, tl_col, tl_ri) == ("A1", "A", 1, 1)

        last_letter = grid.row_letter(grid.rows)
        br_zone, br_row, br_col, br_ri = format_zone(
            sheet, grid.wx + grid.ww - 0.1, grid.wy + grid.wh - 0.1
        )
        assert br_zone == f"{last_letter}{grid.cols}"
        assert (br_row, br_col, br_ri) == (last_letter, grid.cols, grid.rows)

        # Every cell center matches the column/row labels from border_zone_layout.
        top_labels = [lbl for lbl in layout.labels if lbl.edge == "top"]
        bottom_labels = [lbl for lbl in layout.labels if lbl.edge == "bottom"]
        left_labels = [lbl for lbl in layout.labels if lbl.edge == "left"]
        right_labels = [lbl for lbl in layout.labels if lbl.edge == "right"]
        assert [lbl.text for lbl in top_labels] == [str(i) for i in range(1, grid.cols + 1)]
        assert [lbl.text for lbl in bottom_labels] == [str(i) for i in range(1, grid.cols + 1)]
        assert [lbl.text for lbl in left_labels] == [
            grid.row_letter(j) for j in range(1, grid.rows + 1)
        ]
        assert [lbl.text for lbl in right_labels] == [
            grid.row_letter(j) for j in range(1, grid.rows + 1)
        ]
        # Top and bottom column x-centers match identically.
        for t_lbl, b_lbl in zip(top_labels, bottom_labels, strict=True):
            assert abs(t_lbl.x - b_lbl.x) < 1e-6

        # Sample points across all cells match the border label positions.
        for j, row_lbl in enumerate(left_labels, start=1):
            for i, col_lbl in enumerate(top_labels, start=1):
                cx = grid.wx + (i - 0.5) * grid.cw
                cy = grid.wy + (j - 0.5) * grid.rh
                z_text, r_letter, c_num, _ri = format_zone(sheet, cx, cy)
                assert abs(col_lbl.x - cx) < 1e-6
                assert r_letter == row_lbl.text
                assert str(c_num) == col_lbl.text
                assert z_text == f"{row_lbl.text}{col_lbl.text}"

        # Compare top, left, and right positions directly against _draw_zones output.
        rec = _RecordingPainter()
        wx, wy, ww, wh = working_rect(sheet)
        _draw_zones(rec, wx, wy, ww, wh)
        printed_by_xy = {(round(x, 4), round(y, 4)): text for x, y, text, _sz in rec.texts}
        for lbl in (*top_labels, *left_labels, *right_labels):
            key = (round(lbl.x, 4), round(lbl.y, 4))
            assert printed_by_xy.get(key) == lbl.text


def test_hover_reference_formatting_and_precedence() -> None:
    session = _build_nema_dol_session()
    sheet = session.sheet("power")
    grid = zone_grid(sheet)
    x = grid.wx + 3.5 * grid.cw
    y = grid.wy + 1.5 * grid.rh
    expected_zone = f"{zone_at(sheet, x, y)[0]}{zone_at(sheet, x, y)[1]}"
    assert expected_zone == "B4"

    numbered_wire = next(w for w in sheet.wires if str(w.number).isdigit())
    # Pin wins over device and wire.
    t_pin = resolve_hover_target(
        sheet, x, y, pin_hit=("M1", "T1"), device_hit="M1", wire_hit=numbered_wire
    )
    assert t_pin.kind == "pin"
    assert t_pin.text == f"power{SEPARATOR}B4{SEPARATOR}M1.T1"

    # Device wins over wire when no pin is hit.
    t_dev = resolve_hover_target(sheet, x, y, device_hit="M1", wire_hit=numbered_wire)
    assert t_dev.kind == "device"
    assert t_dev.text == f"power{SEPARATOR}B4{SEPARATOR}M1"

    # Numbered wire formats as "Wire N".
    t_wire = resolve_hover_target(sheet, x, y, wire_hit=numbered_wire)
    assert t_wire.kind == "wire"
    assert t_wire.text == f"power{SEPARATOR}B4{SEPARATOR}Wire {numbered_wire.number}"

    # Unnumbered wire falls back to stable wire id.
    unnumbered = numbered_wire.model_copy(update={"number": ""})
    assert wire_display_label(unnumbered) == f"Wire {unnumbered.id}"
    t_unnum = resolve_hover_target(sheet, x, y, wire_hit=unnumbered)
    assert t_unnum.text == f"power{SEPARATOR}B4{SEPARATOR}Wire {unnumbered.id}"

    # Empty space omits object segment.
    t_empty = resolve_hover_target(sheet, x, y)
    assert t_empty.kind == "empty"
    assert t_empty.text == f"power{SEPARATOR}B4"
    assert format_hover_ref("control", "C3", "Wire 105") == "control · C3 · Wire 105"


def test_hover_ref_pinning_state_machine() -> None:
    session = _build_nema_dol_session()
    sheet = session.sheet("power")
    grid = zone_grid(sheet)
    t_pin = resolve_hover_target(
        sheet, grid.wx + 3.5 * grid.cw, grid.wy + 1.5 * grid.rh, pin_hit=("M1", "T1")
    )
    t_empty = resolve_hover_target(sheet, grid.wx + 0.5 * grid.cw, grid.wy + 0.5 * grid.rh)
    t_dev = resolve_hover_target(
        sheet, grid.wx + 7.5 * grid.cw, grid.wy + 2.5 * grid.rh, device_hit="OL1"
    )

    state = HoverRefState()
    # Hovering an object pins it as the last hovered target.
    state.on_hover(t_pin)
    assert state.copy_text() == t_pin.text
    assert not state.has_distinct_pin()

    # Moving across empty space toward the Copy Ref button keeps the pinned object.
    state.on_hover(t_empty)
    assert state.live == t_empty
    assert state.copy_text() == t_pin.text
    assert state.has_distinct_pin()

    # Entering the badge freezes updates completely.
    state.set_over_badge(True)
    state.on_hover(t_dev)
    assert state.live == t_empty
    assert state.copy_text() == t_pin.text
    state.set_over_badge(False)

    # Clicking locks the clicked target even if cursor moves over another device.
    state.on_click(t_pin)
    assert state.locked is True
    state.on_hover(t_dev)
    assert state.live == t_dev
    assert state.copy_text() == t_pin.text

    # Unpinning resumes live hover.
    state.unpin()
    assert state.locked is False
    assert state.copy_text() == t_dev.text

    # Shortcut pins and locks the active reference.
    copied = state.on_copy_shortcut()
    assert copied == t_dev
    assert state.locked is True


# ---------------------------------------------------------------------------
# Offscreen Qt GUI tests
# ---------------------------------------------------------------------------


def _view_pt_for_scene(canvas, sx: float, sy: float) -> QPoint:
    return canvas.mapFromScene(QPointF(sx, sy))


def test_gui_hover_hit_testing_zoom_pan_and_copy_ref() -> None:
    app = _app()
    session = _build_nema_dol_session()
    window = MainWindow(session)
    try:
        window.resize(1440, 900)
        window.show()
        app.processEvents()
        canvas = window.canvas
        canvas.fit_page()
        app.processEvents()

        sheet = session.sheet("power")
        assert any(isinstance(i, SheetZoneOverlayItem) for i in canvas.scene.items())

        # 1. Hover a real pin (M1.T1).
        pin_item = next(
            item
            for item in canvas.scene.items()
            if isinstance(item, PinItem) and item.component_id == "M1" and item.pin_id == "T1"
        )
        pin_scene = pin_item.scenePos()
        pin_zone = format_zone(sheet, pin_scene.x(), pin_scene.y())[0]
        target = canvas.update_hover_at(_view_pt_for_scene(canvas, pin_scene.x(), pin_scene.y()))
        assert target is not None
        assert target.text == f"power · {pin_zone} · M1.T1"
        assert canvas.hover_badge.current_ref_text() == f"power · {pin_zone} · M1.T1"

        # 2. Move cursor across empty space toward the Copy Ref button, then into the badge:
        #    pinned target MUST remain M1.T1 and Copy Ref must copy M1.T1.
        empty_scene = QPointF(25.0, 25.0)
        canvas.update_hover_at(_view_pt_for_scene(canvas, empty_scene.x(), empty_scene.y()))
        assert canvas.hover_state.copy_text() == f"power · {pin_zone} · M1.T1"
        assert canvas.hover_badge.pin_tag.isVisible()

        # Simulate moving onto the badge/button area — must not replace the pinned ref.
        badge_center = canvas.hover_badge.geometry().center()
        canvas._on_hover_badge_entered(True)
        canvas.update_hover_at(badge_center)
        assert canvas.hover_state.copy_text() == f"power · {pin_zone} · M1.T1"

        # Click the Copy Ref button -> clipboard gets exact ref and "Copied" appears.
        canvas.hover_badge.copy_button.click()
        app.processEvents()
        assert QApplication.clipboard().text() == f"power · {pin_zone} · M1.T1"
        assert canvas.hover_badge.is_showing_copied()
        assert canvas.hover_badge.copy_button.text() == "Copied"
        canvas._on_hover_badge_entered(False)

        # 3. Hover a device body (M1 center, away from pins) under zoomed & panned view.
        canvas.zoom_by(1.8)
        comp_item = next(
            item
            for item in canvas.scene.items()
            if isinstance(item, ComponentItem) and item.component_id == "M1"
        )
        body_scene = comp_item.mapToScene(QPointF(comp_item._w * 0.65, comp_item._h * 0.5))
        canvas.centerOn(body_scene + QPointF(20.0, -10.0))
        app.processEvents()
        body_view = _view_pt_for_scene(canvas, body_scene.x(), body_scene.y())
        mapped_body = canvas.mapToScene(body_view)
        body_zone = format_zone(sheet, mapped_body.x(), mapped_body.y())[0]
        target_dev = canvas.update_hover_at(body_view)
        assert target_dev is not None
        assert target_dev.text == f"power · {body_zone} · M1"

        # 4. Switch to the ladder control sheet and hover a long numbered wire (w13 -> Wire 201).
        window._switch_sheet("motor-control")
        app.processEvents()
        ctrl_sheet = session.sheet("motor-control")
        wire_item = next(
            item
            for item in canvas.scene.items()
            if isinstance(item, WireItem) and item.wire_id == "w13"
        )
        wire_obj = next(w for w in ctrl_sheet.wires if w.id == "w13")
        wire_mid = wire_item.path().pointAtPercent(0.5)
        canvas.zoom_by(1.5)
        canvas.centerOn(wire_mid)
        app.processEvents()
        wire_view = _view_pt_for_scene(canvas, wire_mid.x(), wire_mid.y())
        mapped_wire = canvas.mapToScene(wire_view)
        wire_zone = format_zone(ctrl_sheet, mapped_wire.x(), mapped_wire.y())[0]
        target_wire = canvas.update_hover_at(wire_view)
        assert target_wire is not None
        assert target_wire.text == f"motor-control · {wire_zone} · Wire {wire_obj.number}"

        # Trigger Copy Ref shortcut action -> copies exact wire ref and pins it.
        window._copy_ref_action.trigger()
        app.processEvents()
        assert (
            QApplication.clipboard().text()
            == f"motor-control · {wire_zone} · Wire {wire_obj.number}"
        )
        assert canvas.hover_state.locked is True
        assert canvas.hover_badge.is_showing_copied()

        # 5. Click on empty sheet space -> pins empty-space "Sheet · Zone".
        canvas.fit_page()
        app.processEvents()
        empty_view_pt = _view_pt_for_scene(canvas, 35.0, 200.0)
        mapped_empty = canvas.mapToScene(empty_view_pt)
        empty_zone = format_zone(ctrl_sheet, mapped_empty.x(), mapped_empty.y())[0]
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=empty_view_pt)
        app.processEvents()
        assert canvas.hover_state.copy_text() == f"motor-control · {empty_zone}"
        assert canvas.hover_state.locked is True

        # Copy Ref now copies the pinned empty-space ref.
        canvas.hover_badge.copy_button.click()
        app.processEvents()
        assert QApplication.clipboard().text() == f"motor-control · {empty_zone}"
    finally:
        window.close()
        app.processEvents()


def test_copy_ref_shortcut_has_no_clash_in_main_window_menus() -> None:
    app = _app()
    session = _build_nema_dol_session()
    window = MainWindow(session)
    try:
        from panelcad.gui.shortcuts_dialog import _shortcut_rows

        rows = _shortcut_rows(window)
        matches = [row for row in rows if row[2].lower() == "ctrl+shift+c"]
        assert len(matches) == 1
        assert "copy reference" in matches[0][1].lower()
    finally:
        window.close()
        app.processEvents()


def test_viewport_zone_overlay_renders_bottom_labels_and_active_highlight() -> None:
    app = _app()
    session = _build_nema_dol_session()
    window = MainWindow(session)
    try:
        window.resize(1440, 900)
        window.show()
        app.processEvents()
        canvas = window.canvas
        canvas.fit_page()
        app.processEvents()

        sheet = session.sheet("power")
        layout = border_zone_layout(sheet)
        w_mm, h_mm = sheet.page.dimensions()
        scale = 4.0

        def _render_scene() -> QImage:
            img = QImage(int(w_mm * scale), int(h_mm * scale), QImage.Format.Format_ARGB32)
            img.fill(QColor(247, 244, 234))
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            canvas.scene.render(p)
            p.end()
            return img

        img_idle = _render_scene()
        # Bottom border band below title block has drawn ink (ticks + column numbers 1..15).
        by_px0 = int((layout.bottom_band_y + 0.5) * scale)
        by_px1 = int((layout.bottom_band_y + 6.5) * scale)
        bx_px0 = int(layout.wx * scale)
        bx_px1 = int((layout.wx + layout.ww) * scale)
        paper = QColor(247, 244, 234)
        bottom_ink = 0
        for y in range(by_px0, by_px1):
            for x in range(bx_px0, bx_px1, 2):
                c = img_idle.pixelColor(x, y)
                if (
                    abs(c.red() - paper.red())
                    + abs(c.green() - paper.green())
                    + abs(c.blue() - paper.blue())
                    > 20
                ):
                    bottom_ink += 1
        assert bottom_ink > 100

        # Hovering a cell activates border zone highlighting.
        canvas.update_hover_at(_view_pt_for_scene(canvas, layout.wx + 10.0, layout.wy + 10.0))
        app.processEvents()
        assert canvas.active_hover_zone() == (1, 1)
        img_active = _render_scene()
        assert img_active.constBits().tobytes() != img_idle.constBits().tobytes()
    finally:
        window.close()
        app.processEvents()
