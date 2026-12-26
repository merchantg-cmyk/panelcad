"""Headless Qt tests for Task 4 dialog polish fixes."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QLineEdit

from panelcad.api.session import Session
from panelcad.examples.dol import build_dol
from panelcad.examples.field_cables import build_plc_hoa_analog_sample
from panelcad.gui.convert_dialog import ConvertDialog
from panelcad.gui.cutout_dialog import CutoutDialog
from panelcad.gui.docks import PropertiesDock
from panelcad.gui.library_editor import LibraryEditor
from panelcad.gui.package_dialog import PrintPackageDialog
from panelcad.gui.sccr_dialog import SccrDialog
from panelcad.gui.thermal_dialog import ThermalDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_convert_dialog_wire_numbering_follows_target_unless_overridden() -> None:
    """NEMA project defaults to IEC target with IEC wire numbering, and respects user overrides."""

    app = _app()
    nema_session = build_plc_hoa_analog_sample()
    dlg = ConvertDialog(nema_session)
    try:
        # NEMA project -> Target standard defaults to IEC.
        assert dlg.iec.isChecked() is True
        assert "iec" in dlg.wire_mode_combo.currentText().lower()
        assert "nema" not in dlg.wire_mode_combo.currentText().lower()

        # Toggling Target standard updates Wire numbering automatically before any override.
        dlg.nema.setChecked(True)
        app.processEvents()
        assert "nema" in dlg.wire_mode_combo.currentText().lower()

        dlg.iec.setChecked(True)
        app.processEvents()
        assert "iec" in dlg.wire_mode_combo.currentText().lower()

        # Explicit user override is preserved across subsequent Target toggles.
        keep_idx = dlg.wire_mode_combo.findData("keep")
        assert keep_idx >= 0
        dlg.wire_mode_combo.setCurrentIndex(keep_idx)
        app.processEvents()
        assert dlg.wire_mode() == "keep"

        dlg.nema.setChecked(True)
        app.processEvents()
        assert dlg.wire_mode() == "keep"
        assert "keep" in dlg.wire_mode_combo.currentText().lower()

        dlg.iec.setChecked(True)
        app.processEvents()
        assert dlg.wire_mode() == "keep"

        # Explicitly choosing the primary option is still an override of the index,
        # but option 0's label must keep following the target standard.
        dlg.wire_mode_combo.setCurrentIndex(0)
        app.processEvents()
        dlg.nema.setChecked(True)
        app.processEvents()
        assert dlg.wire_mode_combo.itemText(0) == "NEMA line-reference"
        dlg.iec.setChecked(True)
        app.processEvents()
        assert dlg.wire_mode_combo.itemText(0) == "IEC wire numbering"
        dlg.wire_mode_combo.setCurrentIndex(keep_idx)
        dlg.wire_mode_combo.setCurrentIndex(0)
        app.processEvents()
        dlg.nema.setChecked(True)
        app.processEvents()
        assert dlg.wire_mode_combo.itemText(0) == "NEMA line-reference"
    finally:
        dlg.close()
        app.processEvents()


def test_print_package_dialog_cursor_at_start_and_sheet_list_height() -> None:
    """PDF path starts at cursor 0 and sheet list comfortably displays 6-8 rows."""

    app = _app()
    session = build_dol()
    sheets = [(sh.id, sh.title) for sh in session.project.sheets]
    long_path = "/exports/panel_shop/very_long_submittal_folder/dol_motor_starter_package.pdf"
    dlg = PrintPackageDialog(suggested=long_path, sheets=sheets)
    dlg.show()
    app.processEvents()
    try:
        assert dlg.path.text() == long_path
        assert dlg.path.cursorPosition() == 0
        row_h = max(14, dlg.sheet_list.sizeHintForRow(0))
        visible_h = dlg.sheet_list.viewport().height()
        assert dlg.sheet_list.height() >= 110
        assert visible_h >= row_h * 6 - 4
        # Sheet list must not overlap the checkbox right below it.
        assert dlg.sheet_list.geometry().bottom() < dlg.checks["cutouts"].geometry().top()
    finally:
        dlg.close()
        app.processEvents()


def test_inspector_title_block_fields_reset_cursor_to_start() -> None:
    """Long title-block text fields open with cursor at position 0, not scrolled to end."""

    app = _app()
    session = Session.create("Very Long Panel Shop Control System Project Name")
    session.set_title_block(
        company="Panel shop industrial automation",
        address="100 Industrial Parkway, Building 4, Suite 200",
        customer="Municipal Water Treatment Plant North",
        location="Electrical Room MCC-14 Panel B",
        drawing_number="E-2026-00412-REV-A",
        description="Main motor control center schematic and power distribution",
    )
    dock = PropertiesDock()
    dock.show_project(session)
    dock.show()
    app.processEvents()
    try:
        edits = dock.form_host.findChildren(QLineEdit)
        populated = [edit for edit in edits if edit.text()]
        assert len(populated) >= 6
        for edit in populated:
            assert edit.cursorPosition() == 0, (edit.text(), edit.cursorPosition())
    finally:
        dock.close()
        app.processEvents()


def test_symbol_builder_help_text_wraps_without_clipping() -> None:
    """Symbol Builder help text enables word wrap and fits inside the dialog width."""

    app = _app()
    session = build_dol()
    dlg = LibraryEditor(session)
    dlg.show()
    app.processEvents()
    try:
        assert dlg.help_label.wordWrap() is True
        assert dlg.help_label.width() <= dlg.width()
        needed_h = dlg.help_label.heightForWidth(max(200, dlg.help_label.width()))
        assert dlg.help_label.height() >= needed_h - 4
    finally:
        dlg.close()
        app.processEvents()


def test_sccr_dialog_title_does_not_repeat_panel_sccr() -> None:
    """Incomplete SCCR headline must read 'Panel SCCR incomplete', not duplicated."""

    app = _app()
    session = build_plc_hoa_analog_sample()
    dlg = SccrDialog(session)
    dlg.show()
    app.processEvents()
    try:
        summary = dlg.summary.text()
        assert "Panel SCCR incomplete" in summary
        assert "Panel SCCR  Panel SCCR" not in summary
        assert "Panel SCCR Panel SCCR" not in summary
    finally:
        dlg.close()
        app.processEvents()


def test_thermal_dialog_table_columns_fit_without_clipping() -> None:
    """Thermal table fits headers and data columns cleanly without horizontal clipping."""

    app = _app()
    session = build_dol()
    dlg = ThermalDialog(session)
    dlg.resize(1160, 660)
    dlg.show()
    app.processEvents()
    try:
        table = dlg.table
        header = table.horizontalHeader()
        assert table.rowCount() >= 1
        for col in range(6):
            assert table.columnWidth(col) >= header.sectionSizeHint(col), (
                col,
                table.horizontalHeaderItem(col).text(),
                table.columnWidth(col),
                header.sectionSizeHint(col),
            )
            assert table.columnWidth(col) >= table.sizeHintForColumn(col), (
                col,
                table.horizontalHeaderItem(col).text(),
                table.columnWidth(col),
                table.sizeHintForColumn(col),
            )
        assert table.columnWidth(6) >= 120
        fixed_w = sum(table.columnWidth(c) for c in range(6))
        if table.viewport().width() >= fixed_w + 140:
            total_w = sum(table.columnWidth(c) for c in range(table.columnCount()))
            assert total_w <= table.viewport().width() + 2
    finally:
        dlg.close()
        app.processEvents()


def test_cutout_dialog_avoids_bogus_zero_by_zero_door_label() -> None:
    """Cutout preview derives door size from enclosure or shows fallback instead of 0 x 0 mm."""

    app = _app()
    # Project with a sized panel enclosure but no door layout outline.
    dol = build_dol()
    dlg_enc = CutoutDialog(dol)
    dlg_enc.show()
    app.processEvents()
    try:
        status = dlg_enc.status.text()
        assert "0 × 0 mm" not in status
        assert "0 x 0 mm" not in status
        assert "from enclosure" in status
    finally:
        dlg_enc.close()
        app.processEvents()

    # Project with no enclosure or door outline at all -> clean fallback label.
    bare = Session.create("Bare")
    dlg_bare = CutoutDialog(bare)
    dlg_bare.show()
    app.processEvents()
    try:
        status = dlg_bare.status.text()
        assert "0 × 0 mm" not in status
        assert "0 x 0 mm" not in status
        assert "dimensions not set" in status
    finally:
        dlg_bare.close()
        app.processEvents()
