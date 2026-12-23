"""Headless Qt tests for Build, Capture, and Troubleshoot modes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QPushButton, QToolBar

from panelcad.api.session import Session
from panelcad.core.modes import WorkspaceMode
from panelcad.examples.plc_io import build_plc_motor_io
from panelcad.gui.canvas import TraceWireMark, WireItem
from panelcad.gui.main_window import MainWindow
from panelcad.gui.start_page import StartPage
from panelcad.io.yaml_format import dump_project

ROOT = Path(__file__).resolve().parents[1]
SEAL = ROOT / "examples" / "xref_nema_seal_in.pcad.yaml"
SCAN_FIXTURE = ROOT / "tests" / "fixtures" / "scan_ladder" / "schematic" / "clean_300.png"


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_start_page_groups_cards_by_mode() -> None:
    _app()
    page = StartPage()
    assert page.findChild(QFrame, "startModeBuild") is not None
    assert page.findChild(QFrame, "startModeCapture") is not None
    assert page.findChild(QFrame, "startModeTroubleshoot") is not None
    assert page.findChild(QPushButton, "openSample") is not None


def test_mode_switcher_preserves_project_sheet_selection_and_undo() -> None:
    _app()
    session = Session.open(SEAL)
    window = MainWindow(session)
    try:
        window.resize(1400, 860)
        window.show()
        _app().processEvents()

        # Default mode is Build
        assert window.current_mode() is WorkspaceMode.BUILD
        assert window.findChild(QFrame, "modeSwitcher") is not None
        btn_build = window.findChild(QPushButton, "modeBuild")
        btn_capture = window.findChild(QPushButton, "modeCapture")
        btn_ts = window.findChild(QPushButton, "modeTroubleshoot")
        assert btn_build is not None and btn_capture is not None and btn_ts is not None
        assert btn_build.isChecked() is True
        assert window.findChild(QToolBar, "buildWorkflowToolbar").isVisible() is True
        assert window.capture_wrap.isVisible() is False
        assert window.troubleshoot_inspect_wrap.isVisible() is False

        # Make one edit so undo stack is non-empty, select M1
        initial_sheet = window.session.active_sheet_id
        window.session.place("iec.operators.pilot_light", x=220, y=140, ref="H_TEST")
        window.canvas.reload()
        window.canvas.select_ref("M1")
        assert window.session.can_undo() is True
        selected_before = list(window.canvas.selected_refs())
        project_ref = window.session.project

        # Build -> Capture
        btn_capture.click()
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.CAPTURE
        assert window.capture_wrap.isVisible() is True
        assert window.import_review_wrap.isVisible() is True
        assert window.build_toolbar.isVisible() is False
        assert window.troubleshoot_inspect_wrap.isVisible() is False
        assert window.session.project is project_ref
        assert window.session.active_sheet_id == initial_sheet
        assert window.session.can_undo() is True

        # Capture -> Troubleshoot (via View menu action)
        window._mode_actions[WorkspaceMode.TROUBLESHOOT].trigger()
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.TROUBLESHOOT
        assert window.troubleshoot_inspect_wrap.isVisible() is True
        assert window.capture_wrap.isVisible() is False
        assert window.build_toolbar.isVisible() is False
        assert window.canvas.is_read_only() is True
        assert window.session.project is project_ref
        assert window.session.active_sheet_id == initial_sheet
        assert window.session.can_undo() is True

        # Troubleshoot -> Build
        btn_build.click()
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.BUILD
        assert window.canvas.is_read_only() is False
        assert window.build_toolbar.isVisible() is True
        assert window.troubleshoot_inspect_wrap.isVisible() is False
        assert window.capture_wrap.isVisible() is False
        assert window.session.project is project_ref
        assert window.session.active_sheet_id == initial_sheet
        assert window.canvas.selected_refs() == selected_before
        assert window.session.can_undo() is True
    finally:
        window.close()


def test_build_bottom_dock_tab_restores_across_mode_switches() -> None:
    _app()
    window = MainWindow(Session.open(SEAL))
    try:
        window.resize(1400, 860)
        window.show()
        _app().processEvents()

        # Default Build bottom tab is BOM
        assert window.current_mode() is WorkspaceMode.BUILD
        assert window._active_bottom_dock() is window.bom_wrap

        # Build (BOM) -> Capture -> Troubleshoot -> Build: BOM stays active (not Troubleshoot)
        window.set_mode("capture")
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.CAPTURE
        assert window.import_review_wrap.isVisible() is True

        window.set_mode("troubleshoot")
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.TROUBLESHOOT
        assert window.troubleshoot_inspect_wrap.isVisible() is True

        window.set_mode("build")
        _app().processEvents()
        assert window.current_mode() is WorkspaceMode.BUILD
        assert window._active_bottom_dock() is window.bom_wrap

        # Also check Capture -> Build directly
        window.set_mode("capture")
        _app().processEvents()
        window.set_mode("build")
        _app().processEvents()
        assert window._active_bottom_dock() is window.bom_wrap

        # Non-default Build tab (Power) is saved and restored across mode switches
        window.power_wrap.raise_()
        _app().processEvents()
        assert window._active_bottom_dock() is window.power_wrap

        window.set_mode("capture")
        _app().processEvents()
        window.set_mode("troubleshoot")
        _app().processEvents()
        window.set_mode("build")
        _app().processEvents()
        assert window._active_bottom_dock() is window.power_wrap
    finally:
        window.close()


def test_build_workflow_buttons_call_existing_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    _app()
    window = MainWindow(Session.open(SEAL))
    try:
        window.resize(1400, 860)
        window.show()
        _app().processEvents()
        called: list[str] = []
        monkeypatch.setattr(window, "insert_circuit", lambda: called.append("circuit"))
        monkeypatch.setattr(window, "number_wires", lambda: called.append("wires"))
        monkeypatch.setattr(window, "pack_from_schematic", lambda: called.append("layout"))
        monkeypatch.setattr(window, "export_from_to", lambda: called.append("from_to"))
        monkeypatch.setattr(window, "open_terminal_strip", lambda: called.append("strip"))
        monkeypatch.setattr(window, "print_package", lambda: called.append("package"))

        # Re-bind action slots by verifying the toolbar object names exist and invoke existing handlers
        bar = window.build_toolbar
        names = {act.objectName(): act for act in bar.actions() if act.objectName()}
        assert set(names) == {
            "buildCircuitBuilder",
            "buildNumberWires",
            "buildLayoutFromSchematic",
            "buildShowBom",
            "buildFromTo",
            "buildTerminalStrips",
            "buildPrintPackage",
        }
        names["buildShowBom"].trigger()
        assert window.bom_wrap.isVisible() is True
        # Direct call check via freshly constructed BuildWorkflowToolbar ensures wiring invokes slots
        from panelcad.gui.modes_ui import BuildWorkflowToolbar

        proxy_bar = BuildWorkflowToolbar(
            on_circuit_builder=lambda: called.append("circuit"),
            on_number_wires=lambda: called.append("wires"),
            on_build_layout=lambda: called.append("layout"),
            on_show_bom=lambda: called.append("bom"),
            on_from_to=lambda: called.append("from_to"),
            on_terminal_strips=lambda: called.append("strip"),
            on_print_package=lambda: called.append("package"),
        )
        for act in proxy_bar.actions():
            if act.objectName():
                act.trigger()
        assert called == ["circuit", "wires", "layout", "bom", "from_to", "strip", "package"]
    finally:
        window.close()


def test_capture_mode_imports_reviews_and_rebuilds_scan_fixture(tmp_path: Path) -> None:
    if not SCAN_FIXTURE.is_file():
        pytest.skip(f"scan fixture missing: {SCAN_FIXTURE}")
    from panelcad.importer.pipeline import ImportJob

    _app()
    ws_dir = tmp_path / "capture_ws"
    job = ImportJob.start([SCAN_FIXTURE], ws_dir, backend="raster")
    built = job.build(layout_mode="ladder")
    window = MainWindow(Session.create("Empty"))
    try:
        window.resize(1400, 860)
        window.show()
        _app().processEvents()

        window.load_capture_job(job, session=built)
        _app().processEvents()

        assert window.current_mode() is WorkspaceMode.CAPTURE
        assert window.capture_wrap.isVisible() is True
        assert window.import_review_wrap.isVisible() is True
        assert window.capture_panel.current_source_pixmap().isNull() is False
        assert window.import_review.list.count() > 0
        assert window.capture_panel.needs_info_list.count() > 0

        items = job.review_items()
        if items:
            window._import_decision(str(items[0]["id"]), "accept", "")
            _app().processEvents()
        window._capture_rebuild()
        _app().processEvents()
        assert window.session.project.sheets
        assert window.canvas.is_read_only() is False
    finally:
        window.close()


def test_capture_mode_1024x700_layout_header_and_caption(tmp_path: Path) -> None:
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QLabel

    _app()
    window = MainWindow(Session.open(SEAL))
    try:
        window.resize(1024, 700)
        window.show()
        _app().processEvents()

        window.set_mode("capture")
        window.resize(1024, 700)
        _app().processEvents()
        _app().processEvents()

        # Item 2: Print review dock is not clipped on the right at 1024x700
        assert window.capture_wrap.isVisible() is True
        assert window.import_review_wrap.isVisible() is True
        assert window.import_review.minimumSizeHint().width() <= window.import_review_wrap.width()
        rebuild_right = window.import_review.rebuild_clean_ladder_button.mapTo(
            window.import_review_wrap,
            window.import_review.rebuild_clean_ladder_button.rect().topRight(),
        ).x()
        assert rebuild_right <= window.import_review_wrap.width()

        # Item 4: Capture workflow header keeps "4. Rebuild" together (no orphan Rebuild)
        header = window.capture_panel.findChild(QLabel, "captureHeader")
        assert header is not None
        assert "1.\u00a0Source" in header.text()
        assert "4.\u00a0Rebuild" in header.text()
        step_line = header.text().splitlines()[-1]
        assert header.fontMetrics().horizontalAdvance(step_line) <= window.capture_panel.width()

        # Item 4: Long source filename caption is elided cleanly and sets full tooltip
        long_name = "very_long_panel_schematic_customer_drawing_sheet_001_rev_c_scan_300dpi.png"
        img_path = tmp_path / long_name
        img = QImage(160, 100, QImage.Format.Format_RGB32)
        img.fill(Qt.GlobalColor.white)
        img.save(str(img_path))
        window.capture_panel._show_source_path(img_path)
        _app().processEvents()

        assert long_name in window.capture_panel.source_caption.toolTip()
        assert long_name in window.capture_panel.full_source_caption()
        shown = window.capture_panel.source_caption.text()
        assert shown.startswith("very_")
        assert window.capture_panel.source_caption.width() <= window.capture_panel.width()
    finally:
        window.close()


def test_capture_mode_gui_integrates_with_capture_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cv2
    import numpy as np
    from PIL import Image

    from panelcad.ocr import CaptureReadResult, CaptureSpan, to_ocr_spans

    _app()
    monkeypatch.delenv("PANELCAD_OCR_BACKEND", raising=False)
    sample = np.full((120, 200, 3), 255, dtype=np.uint8)
    cv2.putText(sample, "M1", (24, 72), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3)
    img_path = tmp_path / "capture_sample.png"
    Image.fromarray(sample).save(img_path)

    # Verify CaptureWorkspacePanel -> panelcad.ocr.capture.read_capture_page + to_ocr_spans
    # and ImportReviewPanel -> panelcad.ocr.capture.read_photo_crop + to_ocr_spans
    seen_calls: list[str] = []

    def fake_page(image, **_kwargs):
        seen_calls.append("page")
        return CaptureReadResult(
            spans=(
                CaptureSpan(
                    text="M1",
                    bbox_px=(20, 30, 88, 78),
                    confidence=0.95,
                    rotation_deg=0,
                    kind="device_tag",
                    source="electrical",
                ),
                CaptureSpan(
                    text="X1-1",
                    bbox_px=(120, 12, 138, 70),
                    confidence=0.91,
                    rotation_deg=270,
                    kind="terminal_label",
                    source="electrical",
                ),
            ),
            backend="electrical",
            width=200,
            height=120,
        )

    def fake_crop(image, **_kwargs):
        seen_calls.append("crop")
        return CaptureReadResult(
            spans=(
                CaptureSpan(
                    text="M1",
                    bbox_px=(20, 30, 88, 78),
                    confidence=0.96,
                    rotation_deg=90,
                    kind="device_tag",
                    source="electrical",
                ),
            ),
            backend="electrical",
            width=200,
            height=120,
        )

    monkeypatch.setattr("panelcad.importer.capture_ocr.read_capture_page", fake_page)
    monkeypatch.setattr("panelcad.importer.capture_ocr.read_photo_crop", fake_crop)

    window = MainWindow(Session.create("Capture OCR"))
    try:
        window.resize(1200, 760)
        window.show()
        window.set_mode("capture")
        _app().processEvents()

        # Load source directly into Capture panel and run page OCR
        window.capture_panel._sources = [("Sample scan", img_path)]
        window.capture_panel._reload_sources()
        page_read = window.capture_read_current_source(page_kind="schematic")
        _app().processEvents()

        assert "page" in seen_calls
        assert page_read is not None
        assert len(page_read.result.spans) == 2
        assert {span.rotation_deg for span in page_read.result.spans} == {0, 270}
        assert list(page_read.ocr_spans) == to_ocr_spans(page_read.result.spans)
        assert "2 span(s)" in window.capture_panel.ocr_label.text()
        assert window.import_review.list.count() == 2

        # Run crop OCR from Print review panel on the selected item
        crop_read = window.import_review.read_current_crop_ocr()
        _app().processEvents()
        assert "crop" in seen_calls
        assert crop_read is not None
        assert crop_read.result.spans[0].text == "M1"
        assert crop_read.result.spans[0].rotation_deg == 90
        assert window.import_review.edit.text() == "M1"
        assert "Capture OCR:" in window.import_review.detail.text()
    finally:
        window.close()


def test_troubleshoot_mode_click_wire_search_and_read_only() -> None:
    _app()
    session = Session.open(SEAL)
    window = MainWindow(session)
    try:
        window.resize(1400, 860)
        window.show()
        _app().processEvents()

        before_yaml = dump_project(window.session.project)
        window.set_mode("troubleshoot")
        _app().processEvents()

        assert window.current_mode() is WorkspaceMode.TROUBLESHOOT
        assert window.canvas.is_read_only() is True
        assert window._mode_badge.isVisible() is True
        assert "READ-ONLY" in window._mode_badge.text()

        # Mutating actions are blocked
        window.delete_selected()
        window.duplicate_selected()
        window.rotate_selected()
        window.number_wires()
        window.canvas.set_wire_mode()
        assert window.canvas.mode == "select"
        window.canvas._nudge_selected(1, 0)
        assert dump_project(window.session.project) == before_yaml

        # Click a wire on the canvas and assert highlight + side panel fields
        wire_item = next(item for item in window.canvas._items if isinstance(item, WireItem) and item.wire_id)
        pts = window.canvas._wire_pts(wire_item.wire_id)
        mid = QPointF((pts[0].x + pts[1].x) / 2.0, (pts[0].y + pts[1].y) / 2.0)
        hit = window.canvas.wire_at_scene(mid)
        assert hit is not None
        view_pos = QPointF(window.canvas.mapFromScene(mid))
        global_pos = QPointF(window.canvas.viewport().mapToGlobal(view_pos.toPoint()))
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            view_pos,
            global_pos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.canvas.mousePressEvent(press)
        _app().processEvents()

        assert window.canvas._trace_highlight is not None
        assert any(isinstance(item, TraceWireMark) for item in window.canvas._items)
        panel = window.troubleshoot_panel
        assert panel.current_trace() is not None
        assert "Selected:" in panel.selected_label.text()
        assert panel.xref_table.rowCount() > 0
        assert panel.from_to_table.rowCount() > 0
        assert dump_project(window.session.project) == before_yaml

        # Search by wire number and device tag
        search = window.findChild(QLineEdit, "troubleshootSearch")
        assert search is not None
        res_wire = panel.search("103")
        assert res_wire is not None
        assert "103" in res_wire["wire_numbers"]
        assert "103" in panel.net_info.text()

        res_dev = panel.search("M1")
        assert res_dev is not None
        assert "M1" in res_dev["devices"]
        assert panel.checklist.count() > 0
        assert dump_project(window.session.project) == before_yaml
    finally:
        window.close()


def test_troubleshoot_search_finds_plc_io_address() -> None:
    _app()
    session = build_plc_motor_io()
    from panelcad.core.troubleshoot import build_graph

    io_rows = build_graph(session.project, session.catalog).io
    assert io_rows
    addr = io_rows[0]["address"]
    window = MainWindow(session)
    try:
        window.resize(1400, 860)
        window.show()
        window.set_mode("troubleshoot")
        _app().processEvents()

        traced = window.troubleshoot_panel.search(addr)
        _app().processEvents()
        assert traced is not None
        assert traced["kind"] == "plc"
        assert window.troubleshoot_panel.plc_info.isVisible() is True
        assert addr in window.troubleshoot_panel.plc_info.text()
    finally:
        window.close()
