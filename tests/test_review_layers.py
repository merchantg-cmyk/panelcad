"""Unit and offscreen Qt GUI tests for quick review layer visibility toggles."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.gui.canvas_items import ComponentItem, PinItem, WireItem
from panelcad.gui.main_window import MainWindow
from panelcad.gui.review_layers import LAYER_KEYS, ReviewLayerState, collect_review_obstacles
from panelcad.io.yaml_format import dump_project
from panelcad.render.dxf import sheet_to_dxf
from panelcad.render.page import paint_sheet
from panelcad.render.sheet_labels import pin_caption_boxes, sheet_symbol_bodies
from panelcad.render.svg import sheet_to_svg


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _build_nema_dol_session() -> Session:
    session = Session.create("NEMA DOL Review", sheet_id="power", title="Power")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    session.insert_circuit("dol", control="local")
    session.number_wires(overwrite=True)
    session.set_active_sheet("power")
    return session


def _render_canvas_scene(canvas, *, scale: float = 4.0) -> bytes:
    sheet = canvas.session.sheet()
    w_mm, h_mm = sheet.page.dimensions()
    img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
    img.fill(QColor(247, 244, 234))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    canvas.scene.render(
        painter,
        QRectF(0.0, 0.0, img.width(), img.height()),
        QRectF(0.0, 0.0, w_mm, h_mm),
        Qt.AspectRatioMode.IgnoreAspectRatio,
    )
    painter.end()
    return img.constBits().tobytes()


def _render_print_sheet(session: Session, *, scale: float = 4.0) -> bytes:
    sheet = session.sheet()
    w_mm, h_mm = sheet.page.dimensions()
    img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
    img.fill(QColor(255, 255, 255))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(scale, scale)
    paint_sheet(
        painter,
        session.project,
        sheet,
        session.catalog,
        sheet_index=session.sheet_index(),
        sheet_count=len(session.project.sheets),
    )
    painter.end()
    return img.constBits().tobytes()


def _settled_canvas_scene(canvas, app, *, timeout_ms: int = 15000) -> bytes:
    """Render the scene once delayed painting (finding markers arrive ~0.5 s after open) has settled."""

    waited = 0
    previous = _render_canvas_scene(canvas)
    stable = 0
    while waited < timeout_ms:
        QTest.qWait(250)
        app.processEvents()
        waited += 250
        current = _render_canvas_scene(canvas)
        if current == previous:
            stable += 1
            if stable >= 3:
                return current
        else:
            stable = 0
        previous = current
    raise AssertionError("viewport scene did not settle before the baseline capture")


def test_review_layer_state_defaults_and_real_obstacles() -> None:
    state = ReviewLayerState()
    assert state.as_dict() == {
        "wires": True,
        "wire_numbers": True,
        "pin_captions": True,
        "obstacles": False,
    }

    session = _build_nema_dol_session()
    sheet = session.sheet("power")
    before_yaml = dump_project(session.project)

    obs = collect_review_obstacles(sheet, session.catalog, session.project)
    expected_bodies = sheet_symbol_bodies(sheet, session.catalog)
    expected_pins = pin_caption_boxes(sheet, session.catalog, project=session.project)

    assert obs.symbol_boxes == tuple(expected_bodies)
    assert obs.pin_caption_boxes == tuple(expected_pins)
    assert len(obs.symbol_boxes) >= 4
    assert len(obs.pin_caption_boxes) >= 10
    assert len(obs.wire_mark_obstacles) >= 4
    assert dump_project(session.project) == before_yaml


def test_all_four_review_toggles_change_viewport_without_mutating_project_or_exports(
    tmp_path,
) -> None:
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

        # Verify default button & menu states.
        assert canvas.review_layers.as_dict() == {
            "wires": True,
            "wire_numbers": True,
            "pin_captions": True,
            "obstacles": False,
        }
        for key in LAYER_KEYS:
            btn = window.review_layers_bar.button(key)
            act = window._review_layer_actions[key]
            assert btn.isCheckable()
            assert btn.isChecked() is canvas.review_layer(key)
            assert act.isChecked() is canvas.review_layer(key)

        # Baseline project serialization, dirty snapshot, viewport image, and exports.
        yaml_before = dump_project(session.project)
        saved_snapshot_before = window._saved_snapshot
        sheet = session.sheet("power")
        svg_before = sheet_to_svg(sheet, session.catalog, project=session.project)
        print_before = _render_print_sheet(session)
        dxf_before = tmp_path / "before.dxf"
        sheet_to_dxf(dxf_before, sheet, session.catalog, project=session.project)

        baseline_viewport = _settled_canvas_scene(canvas, app)

        # 1. Wires OFF changes painted viewport.
        window.review_layers_bar.button("wires").click()
        app.processEvents()
        assert canvas.review_layer("wires") is False
        assert window._review_layer_actions["wires"].isChecked() is False
        wires_off_viewport = _render_canvas_scene(canvas)
        assert wires_off_viewport != baseline_viewport

        window.review_layers_bar.button("wires").click()
        app.processEvents()
        assert _render_canvas_scene(canvas) == baseline_viewport

        # 2. Wire Numbers OFF changes painted viewport.
        window.review_layers_bar.button("wire_numbers").click()
        app.processEvents()
        assert canvas.review_layer("wire_numbers") is False
        wire_nums_off_viewport = _render_canvas_scene(canvas)
        assert wire_nums_off_viewport != baseline_viewport
        assert wire_nums_off_viewport != wires_off_viewport

        window.review_layers_bar.button("wire_numbers").click()
        app.processEvents()
        assert _render_canvas_scene(canvas) == baseline_viewport

        # 3. Pin Captions OFF changes painted viewport.
        window.review_layers_bar.button("pin_captions").click()
        app.processEvents()
        assert canvas.review_layer("pin_captions") is False
        pin_caps_off_viewport = _render_canvas_scene(canvas)
        assert pin_caps_off_viewport != baseline_viewport

        window.review_layers_bar.button("pin_captions").click()
        app.processEvents()
        assert _render_canvas_scene(canvas) == baseline_viewport

        # 4. Bounding Boxes / Obstacles ON changes painted viewport.
        window.review_layers_bar.button("obstacles").click()
        app.processEvents()
        assert canvas.review_layer("obstacles") is True
        obstacles_on_viewport = _render_canvas_scene(canvas)
        assert obstacles_on_viewport != baseline_viewport

        # Flip ALL four toggles away from defaults simultaneously, then verify
        # project data and print/SVG/DXF exports remain 100% identical.
        window.review_layers_bar.button("wires").click()
        window.review_layers_bar.button("wire_numbers").click()
        window.review_layers_bar.button("pin_captions").click()
        app.processEvents()
        assert canvas.review_layers.as_dict() == {
            "wires": False,
            "wire_numbers": False,
            "pin_captions": False,
            "obstacles": True,
        }

        assert dump_project(session.project) == yaml_before
        assert window._saved_snapshot == saved_snapshot_before
        assert sheet_to_svg(sheet, session.catalog, project=session.project) == svg_before
        assert _render_print_sheet(session) == print_before
        dxf_after = tmp_path / "after.dxf"
        sheet_to_dxf(dxf_after, sheet, session.catalog, project=session.project)
        # Compare the entire DXF ENTITIES section (HEADER/OBJECTS contain timestamps/GUIDs).
        ent_before = (
            dxf_before.read_text(encoding="utf-8").split("ENTITIES", 1)[1].split("ENDSEC", 1)[0]
        )
        ent_after = (
            dxf_after.read_text(encoding="utf-8").split("ENTITIES", 1)[1].split("ENDSEC", 1)[0]
        )
        assert ent_after == ent_before
    finally:
        window.close()
        app.processEvents()


def test_review_toggles_do_not_break_selection_dragging_or_wire_mode() -> None:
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

        # Select a wire, then hide Wires and Wire Numbers while selected — must not crash.
        wire_item = next(
            item for item in canvas.scene.items() if isinstance(item, WireItem) and item.wire_id
        )
        wire_item.setSelected(True)
        app.processEvents()
        window.set_review_layer("wires", False)
        window.set_review_layer("wire_numbers", False)
        window.set_review_layer("pin_captions", False)
        window.set_review_layer("obstacles", True)
        app.processEvents()
        assert canvas._wire_handles == []

        # Clicking a device selects it cleanly even with layers toggled.
        comp_item = next(
            item
            for item in canvas.scene.items()
            if isinstance(item, ComponentItem) and item.component_id == "M1"
        )
        center_scene = comp_item.mapToScene(QPointF(comp_item._w * 0.5, comp_item._h * 0.5))
        view_pt = canvas.mapFromScene(center_scene)
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=view_pt)
        app.processEvents()
        assert "M1" in canvas.selected_refs()

        # Wire drawing mode still starts cleanly on a pin while layers are toggled.
        canvas.set_wire_mode()
        pin = next(
            item
            for item in canvas.scene.items()
            if isinstance(item, PinItem) and item.component_id == "M1" and item.pin_id == "A1"
        )
        pin_view = canvas.mapFromScene(pin.scenePos())
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=pin_view)
        app.processEvents()
        assert canvas.wire_from == "M1.A1"
        canvas.cancel_wire()
    finally:
        window.close()
        app.processEvents()
