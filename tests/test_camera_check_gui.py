"""Offscreen Qt GUI tests for CameraCheckDialog (visual overlay, verdict banner, table, manual corners)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtWidgets import QApplication

from panelcad.camera_check.spec import build_check_spec
from panelcad.gui.capture_panel import CameraCheckDialog
from tests.camera_check_synth import build_synthetic_panel_session, render_synthetic_photo


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_camera_check_dialog_clean_panel_shows_pass_overlay_and_seven_ok_rows(
    tmp_path: Path,
) -> None:
    _app()
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1")
    photo_path = tmp_path / "clean_panel.png"
    render_synthetic_photo(spec, photo_path, out_size=(1200, 900), seed=42)

    dlg = CameraCheckDialog(session)
    try:
        dlg.show()
        _app().processEvents()

        dlg.photo_edit.setText(str(photo_path))
        dlg.run_btn.click()
        _app().processEvents()

        assert dlg.verdict_pill.text() == "PASS"
        assert "OK: 7" in dlg.counts_label.text()
        assert "FAIL: 0" in dlg.counts_label.text()
        assert "+/-" in dlg.reg_meta_label.text()
        assert not dlg.overlay_pixmap().isNull()
        assert dlg.overlay_pixmap().width() >= 600
        assert dlg.save_overlay_btn.isEnabled()
        assert dlg.open_overlay_btn.isEnabled()

        assert dlg.device_table.rowCount() == 7
        statuses = [dlg.device_table.item(r, 1).text() for r in range(dlg.device_table.rowCount())]
        assert statuses == ["OK"] * 7

        assert dlg.tabs.tabText(0) == "Device Results"
        assert dlg.tabs.tabText(1) == "Raw JSON"
        payload = json.loads(dlg.output.toPlainText())
        assert payload["verdict"] == "PASS"
        assert payload["counts"]["OK"] == 7
        assert len(payload["devices"]) == 7

        saved = tmp_path / "saved_overlay.png"
        dlg.save_overlay_to_path(saved)
        assert saved.is_file()
        assert saved.stat().st_size > 10_000
    finally:
        dlg.close()


def test_camera_check_dialog_shifted_t1_shows_fail_overlay_and_t1_fail_row(
    tmp_path: Path,
) -> None:
    _app()
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1")
    photo_path = tmp_path / "shifted_t1.png"
    render_synthetic_photo(
        spec,
        photo_path,
        defects=[("move", "T1", 18.0, 0.0)],
        out_size=(1200, 900),
        seed=43,
    )

    dlg = CameraCheckDialog(session)
    try:
        dlg.show()
        _app().processEvents()

        dlg.photo_edit.setText(str(photo_path))
        dlg.run_btn.click()
        _app().processEvents()

        assert dlg.verdict_pill.text() == "FAIL"
        assert "FAIL: 1" in dlg.counts_label.text()
        assert not dlg.overlay_pixmap().isNull()

        rows_by_ref = {
            dlg.device_table.item(r, 0).text(): [
                dlg.device_table.item(r, c).text() for c in range(dlg.device_table.columnCount())
            ]
            for r in range(dlg.device_table.rowCount())
        }
        assert "T1" in rows_by_ref
        assert rows_by_ref["T1"][1] == "FAIL"
        assert float(rows_by_ref["T1"][4]) >= 10.0

        payload = json.loads(dlg.output.toPlainText())
        assert payload["verdict"] == "FAIL"
        assert payload["counts"]["FAIL"] == 1
        t1_json = next(d for d in payload["devices"] if d["ref"] == "T1")
        assert t1_json["status"] == "FAIL"
    finally:
        dlg.close()


def test_camera_check_dialog_manual_four_corner_alignment_recovers_occluded_panel(
    tmp_path: Path,
) -> None:
    _app()
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1")
    photo_path = tmp_path / "occluded_panel.png"
    gt = render_synthetic_photo(
        spec,
        photo_path,
        occlusion="duct_full",
        out_size=(1200, 900),
        seed=44,
    )

    dlg = CameraCheckDialog(session)
    try:
        dlg.show()
        _app().processEvents()

        dlg.photo_edit.setText(str(photo_path))
        dlg.run_btn.click()
        _app().processEvents()

        # Auto-registration fails on duct_full occlusion (TL/TR holes covered)
        assert dlg.verdict_pill.text() == "UNRESOLVED"
        assert "Manual 4-Corner Align" in dlg.warnings_label.text()

        # Switch to manual 4-corner alignment and click all 4 corners in TL, TR, BR, BL order
        dlg.manual_align_btn.setChecked(True)
        _app().processEvents()
        holes = gt["holes_px_true"]
        for corner in ("TL", "TR", "BR", "BL"):
            hx, hy = holes[corner]
            picked = dlg.overlay_view.simulate_click_photo_px(hx, hy)
            assert picked == corner

        assert len(dlg.manual_taps()) == 4
        dlg.run_btn.click()
        _app().processEvents()

        assert dlg.verdict_pill.text() == "PASS"
        assert not dlg.overlay_pixmap().isNull()
        assert dlg.device_table.rowCount() == 7
        payload = json.loads(dlg.output.toPlainText())
        assert payload["registration"]["ok"] is True
        assert payload["registration"]["method"].startswith("tap_")
    finally:
        dlg.close()
