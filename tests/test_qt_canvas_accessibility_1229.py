"""Tests for Qt canvas accessibility, active sheet window title, and Copy Selection Context."""

from __future__ import annotations

import gc
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from panelcad.api.session import Session
from panelcad.gui.canvas_items import (
    ComponentItem,
    FindingMarker,
    PinItem,
    WireItem,
    XrefLabelItem,
)
from panelcad.gui.main_window import MainWindow
from panelcad.gui.splash import ensure_application

REPO_ROOT = Path(__file__).resolve().parents[1]
DOL_EXAMPLE = REPO_ROOT / "examples" / "dol_starter.pcad.yaml"
XREF_EXAMPLE = REPO_ROOT / "examples" / "xref_nema_seal_in.pcad.yaml"


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _restore_accessibility_active():
    prev = QAccessible.isActive()
    try:
        yield
    finally:
        QAccessible.setActive(prev)


def _wait_checks(win: MainWindow, app: QApplication, tick: int, timeout_ms: int = 5000) -> None:
    timer = QElapsedTimer()
    timer.start()
    while win._checks_tick <= tick and timer.elapsed() < timeout_ms:
        app.processEvents()
    assert win._checks_tick > tick


def _dispose(win: MainWindow, app: QApplication) -> None:
    win.close()
    for _ in range(3):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    gc.collect()


def _children_of(iface) -> list:
    out = []
    for i in range(iface.childCount()):
        ch = iface.child(i)
        assert ch is not None
        assert iface.indexOfChild(ch) == i
        assert ch.parent() == iface
        out.append(ch)
    return out


def _find_child(children: list, *, role=None, name_contains: str = "", desc_contains: str = ""):
    for ch in children:
        if role is not None and ch.role() != role:
            continue
        name = ch.text(QAccessible.Text.Name)
        desc = ch.text(QAccessible.Text.Description)
        if name_contains and name_contains not in name:
            continue
        if desc_contains and desc_contains not in desc:
            continue
        return ch
    return None


def _global_for_scene(canvas, pt: QPointF) -> QPoint:
    vp_pt = canvas.mapFromScene(pt)
    return canvas.viewport().mapToGlobal(vp_pt)


def _wire_free_global_point(canvas, wire_item: WireItem) -> tuple[QPoint, QPoint]:
    """Return ``(view_pt, global_pt)`` on *wire_item* clear of pins and devices."""

    path = wire_item.path()
    for frac in (0.5, 0.35, 0.65, 0.25, 0.75, 0.45, 0.55):
        sp = path.pointAtPercent(frac)
        vp_pt = canvas.mapFromScene(sp)
        if canvas._pin_at(vp_pt) is not None or canvas._device_at(vp_pt) is not None:
            continue
        if canvas._wire_at(vp_pt) is wire_item:
            return vp_pt, canvas.viewport().mapToGlobal(vp_pt)
    sp = path.pointAtPercent(0.5)
    vp_pt = canvas.mapFromScene(sp)
    return vp_pt, canvas.viewport().mapToGlobal(vp_pt)


# ---------------------------------------------------------------------------
# 1. Qt Accessibility (QAccessibleInterface) on canvas view & viewport
# ---------------------------------------------------------------------------


def test_canvas_accessibility_exposes_device_wire_pin_finding_and_viewport() -> None:
    app = _app()
    QAccessible.setActive(True)
    session = Session.open(DOL_EXAMPLE)
    win = MainWindow(session)
    try:
        win.resize(1440, 900)
        win.show()
        app.processEvents()

        # Run live checks and switch to the I/O sheet where K2 has 3 findings.
        tick = win._checks_tick
        win._check_runner.run_now()
        _wait_checks(win, app, tick)

        win._switch_sheet("io")
        app.processEvents()

        # Set explicit gauge & color on wire w25 (A2.Y1 -> K2.A1) to verify wire spec metadata.
        win.session.set_wire_spec("w25", gauge="18 AWG", color="blue")
        win.canvas.reload()
        win.canvas.fit_page()
        app.processEvents()

        # Both the canvas view and its viewport expose the real scene item tree.
        for widget in (win.canvas, win.canvas.viewport()):
            iface = QAccessible.queryAccessibleInterface(widget)
            assert iface is not None
            assert iface.isValid()
            assert iface.role() == QAccessible.Role.Canvas
            assert "io" in iface.text(QAccessible.Text.Name)
            assert "io" in iface.text(QAccessible.Text.Description)

            children = _children_of(iface)
            assert len(children) >= 30

            # Device A2: tag, symbol, sheet ID, catalog part, connected/open pins, findings.
            a2 = _find_child(children, role=QAccessible.Role.Graphic, name_contains="A2 (")
            assert a2 is not None
            a2_desc = a2.text(QAccessible.Text.Description)
            assert "Device A2" in a2_desc
            assert "CLICK PLUS" in a2_desc
            assert "sheet: io" in a2_desc
            assert "C2-03CPU" in a2_desc
            assert "connected" in a2_desc
            assert "open" in a2_desc
            assert "findings: 0" in a2_desc
            a2_rect = a2.rect()
            assert a2_rect.isValid() and a2_rect.width() > 10 and a2_rect.height() > 10
            hit_a2 = iface.childAt(a2_rect.center().x(), a2_rect.center().y())
            assert hit_a2 is not None
            assert hit_a2.text(QAccessible.Text.Name) == a2.text(QAccessible.Text.Name)

            # Device K2: tag, symbol, sheet ID, connected/open pins, and 3 findings.
            k2 = _find_child(children, role=QAccessible.Role.Graphic, name_contains="K2 (")
            assert k2 is not None
            k2_desc = k2.text(QAccessible.Text.Description)
            assert "Device K2" in k2_desc
            assert "sheet: io" in k2_desc
            assert "4 connected" in k2_desc
            assert "4 open" in k2_desc
            assert "findings: 3" in k2_desc

            # Finding badge for K2: exact count, sheet, severities, codes, and messages.
            k2_badge = _find_child(
                children, role=QAccessible.Role.AlertMessage, name_contains="K2 ("
            )
            assert k2_badge is not None
            badge_name = k2_badge.text(QAccessible.Text.Name)
            badge_desc = k2_badge.text(QAccessible.Text.Description)
            assert badge_name == "K2 (3 findings on io)"
            assert badge_desc.startswith("K2 (3 findings on io):")
            assert "error layout_not_ready" in badge_desc
            assert "info missing_part_number" in badge_desc
            assert "info missing_footprint" in badge_desc
            badge_rect = k2_badge.rect()
            assert badge_rect.isValid() and not badge_rect.isEmpty()
            hit_badge = iface.childAt(badge_rect.center().x(), badge_rect.center().y())
            assert hit_badge is not None
            assert hit_badge.text(QAccessible.Text.Name) == badge_name

            # Wire w25: net name, endpoints A2:Y1 -> K2:A1, sheet ID, gauge, color.
            w25 = _find_child(children, role=QAccessible.Role.Graphic, desc_contains="Wire w25")
            assert w25 is not None
            w25_name = w25.text(QAccessible.Text.Name)
            w25_desc = w25.text(QAccessible.Text.Description)
            assert "RUN_COIL" in w25_name or "RUN_COIL" in w25_desc
            assert "A2:Y1 -> K2:A1" in w25_name
            assert "A2:Y1 -> K2:A1" in w25_desc
            assert "sheet: io" in w25_desc
            assert "gauge: 18 AWG" in w25_desc
            assert "color: blue" in w25_desc
            w25_rect = w25.rect()
            assert w25_rect.isValid() and not w25_rect.isEmpty()
            wire_item = next(
                item
                for item in win.canvas.scene.items()
                if isinstance(item, WireItem) and item.wire_id == "w25"
            )
            _vp_pt, wire_global = _wire_free_global_point(win.canvas, wire_item)
            hit_wire = iface.childAt(wire_global.x(), wire_global.y())
            assert hit_wire is not None
            assert "Wire w25" in hit_wire.text(QAccessible.Text.Description)

            # Pins: connected pin A2:Y1 and unconnected pin A2:ETH.
            pin_conn = _find_child(
                children, role=QAccessible.Role.Indicator, name_contains="A2:Y1"
            )
            assert pin_conn is not None
            pin_conn_desc = pin_conn.text(QAccessible.Text.Description)
            assert "Pin A2:Y1" in pin_conn_desc
            assert "state: connected" in pin_conn_desc
            assert "sheet: io" in pin_conn_desc

            pin_open = _find_child(
                children, role=QAccessible.Role.Indicator, name_contains="A2:ETH"
            )
            assert pin_open is not None
            pin_open_desc = pin_open.text(QAccessible.Text.Description)
            assert "Pin A2:ETH" in pin_open_desc
            assert "state: unconnected" in pin_open_desc
            assert "sheet: io" in pin_open_desc
            pin_rect = pin_open.rect()
            assert pin_rect.isValid() and not pin_rect.isEmpty()
            hit_pin = iface.childAt(pin_rect.center().x(), pin_rect.center().y())
            assert hit_pin is not None
            assert hit_pin.text(QAccessible.Text.Name) == pin_open.text(QAccessible.Text.Name)

        # Panel layout sheet also exposes ComponentItem devices with catalog metadata.
        win._switch_sheet("enclosure")
        app.processEvents()
        enc_iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert enc_iface is not None
        enc_children = _children_of(enc_iface)
        enc_a2 = _find_child(enc_children, role=QAccessible.Role.Graphic, name_contains="A2 (")
        assert enc_a2 is not None
        assert "sheet: enclosure" in enc_a2.text(QAccessible.Text.Description)
        assert "C2-03CPU" in enc_a2.text(QAccessible.Text.Description)
    finally:
        _dispose(win, app)


def test_canvas_accessibility_exposes_xref_labels_and_hit_testing() -> None:
    app = _app()
    QAccessible.setActive(True)
    session = Session.open(XREF_EXAMPLE)
    win = MainWindow(session)
    try:
        win.resize(1440, 900)
        win.show()
        app.processEvents()
        win.canvas.fit_page()
        app.processEvents()

        xref_items = [
            item for item in win.canvas.scene.items() if isinstance(item, XrefLabelItem)
        ]
        assert xref_items, "expected cross-reference labels on xref_nema_seal_in"

        iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert iface is not None
        children = _children_of(iface)
        xref_children = [ch for ch in children if ch.role() == QAccessible.Role.Link]
        assert len(xref_children) == len(xref_items)

        first = xref_children[0]
        name = first.text(QAccessible.Text.Name)
        desc = first.text(QAccessible.Text.Description)
        assert name.startswith("Xref ")
        assert "target device:" in desc
        assert "target sheet:" in desc
        assert "location:" in desc
        rect = first.rect()
        assert rect.isValid() and not rect.isEmpty()

        hit = iface.childAt(rect.center().x(), rect.center().y())
        assert hit is not None
        assert hit.role() == QAccessible.Role.Link
        assert hit.text(QAccessible.Text.Name) == name
        assert iface.indexOfChild(hit) == iface.indexOfChild(first)
    finally:
        _dispose(win, app)


def test_canvas_accessibility_safe_across_sheet_switches_reloads_and_close() -> None:
    app = _app()
    QAccessible.setActive(True)
    win1 = MainWindow(Session.open(DOL_EXAMPLE))
    try:
        win1.resize(1440, 900)
        win1.show()
        app.processEvents()
        win1.canvas.fit_page()
        app.processEvents()

        iface = QAccessible.queryAccessibleInterface(win1.canvas)
        assert iface is not None
        initial_count = iface.childCount()
        assert initial_count > 0
        old_child = iface.child(0)
        assert old_child is not None
        assert old_child.isValid()
        # Exercise QAccessibleCache uniqueId registration just like Windows UIA.
        old_uid = QAccessible.uniqueId(old_child)
        assert old_uid != 0

        # Rapid sheet switches and reloads must not crash or leak dangling pointers.
        for sheet_id in ("control", "io", "enclosure", "ethernet", "power"):
            win1._switch_sheet(sheet_id)
            app.processEvents()
            win1.canvas.reload()
            app.processEvents()
            assert iface.childCount() > 0
            c0 = iface.child(0)
            assert c0 is not None and c0.isValid()
            assert c0.text(QAccessible.Text.Name)
            assert c0.text(QAccessible.Text.Description)
            assert c0.rect().isValid()

        # On another sheet, an earlier child reference stays crash-safe.
        win1._switch_sheet("io")
        app.processEvents()
        assert old_child.isValid() is False
        assert old_child.text(QAccessible.Text.Name) == ""
        assert old_child.rect().isEmpty()
        assert iface.indexOfChild(old_child) == -1

        # Opening a different project in the same window keeps queries valid.
        win1.open_path(str(XREF_EXAMPLE))
        app.processEvents()
        assert iface.childCount() > 0
        assert iface.child(0) is not None
        assert old_child.isValid() is False

        del old_child, c0, iface
    finally:
        _dispose(win1, app)

    # Opening a new window after full close + GC continues to expose items cleanly.
    win2 = MainWindow(Session.open(DOL_EXAMPLE))
    try:
        win2.resize(1440, 900)
        win2.show()
        app.processEvents()
        win2.canvas.fit_page()
        app.processEvents()

        iface2 = QAccessible.queryAccessibleInterface(win2.canvas)
        assert iface2 is not None
        assert iface2.isValid()
        assert iface2.childCount() > 0
        first2 = iface2.child(0)
        assert first2 is not None and first2.isValid()
        assert "power" in first2.text(QAccessible.Text.Description)
    finally:
        _dispose(win2, app)


# ---------------------------------------------------------------------------
# 2. Active sheet in window title + application display name
# ---------------------------------------------------------------------------


def test_window_title_active_sheet_and_app_display_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = ensure_application()
    assert app.applicationName() == "PanelCAD"
    assert app.applicationDisplayName() == "PanelCAD"

    # Start page omits active sheet from window title.
    win_start = MainWindow(show_start=True)
    try:
        assert "[" not in win_start.windowTitle()
        copied = tmp_path / "dol_copy.pcad.yaml"
        Session.open(DOL_EXAMPLE).save(copied)

        # Opening a project leaves the start page and adds the active sheet ID.
        win_start.open_path(str(copied))
        app.processEvents()
        title_power = win_start.windowTitle()
        assert "DOL Motor Starter" in title_power
        assert "[power]" in title_power
        assert str(copied) in title_power

        # Switching to a sheet whose title differs includes both sheet ID and title.
        win_start._switch_sheet("io")
        app.processEvents()
        title_io = win_start.windowTitle()
        assert "[io: PLC I/O and VFD]" in title_io
        assert str(copied) in title_io

        # Next/prev sheet updates the title.
        win_start.next_sheet()
        app.processEvents()
        assert "[enclosure]" in win_start.windowTitle()
        win_start.prev_sheet()
        app.processEvents()
        assert "[io: PLC I/O and VFD]" in win_start.windowTitle()

        # Adding a sheet updates the title; undo and redo update the title back and forth.
        monkeypatch.setattr(
            QInputDialog,
            "getItem",
            staticmethod(lambda *_a, **_kw: ("Schematic", True)),
        )
        monkeypatch.setattr(
            QInputDialog,
            "getText",
            staticmethod(lambda *_a, **_kw: ("Safety Relays", True)),
        )
        win_start.new_sheet()
        app.processEvents()
        assert "[safety-relays: Safety Relays]" in win_start.windowTitle()

        win_start.undo_edit()
        app.processEvents()
        assert "[io: PLC I/O and VFD]" in win_start.windowTitle()

        win_start.redo_edit()
        app.processEvents()
        assert "[safety-relays: Safety Relays]" in win_start.windowTitle()

        # Renaming the active sheet updates the title immediately.
        monkeypatch.setattr(
            QInputDialog,
            "getText",
            staticmethod(lambda *_a, **_kw: ("Safety Interlocks", True)),
        )
        win_start.rename_sheet()
        app.processEvents()
        assert "[safety-relays: Safety Interlocks]" in win_start.windowTitle()

        # Deleting the active sheet updates the title to the newly active sheet.
        monkeypatch.setattr(
            QMessageBox,
            "exec",
            lambda _self: QMessageBox.StandardButton.Yes,
        )
        win_start.delete_sheet()
        app.processEvents()
        assert "safety-relays" not in win_start.windowTitle()
        active_id = win_start.session.active_sheet_id
        assert f"[{active_id}" in win_start.windowTitle()

        # Save-as updates path while preserving active sheet ID.
        saved_as = tmp_path / "dol_renamed.pcad.yaml"
        assert win_start._commit_save(str(saved_as)) is True
        app.processEvents()
        assert str(saved_as) in win_start.windowTitle()
        assert f"[{active_id}" in win_start.windowTitle()
    finally:
        _dispose(win_start, app)

    # Unsaved new project shows sheet ID without a path, then adds path on save.
    unsaved = MainWindow(Session.create("Unsaved Panel", sheet_id="s1", title="Main"))
    try:
        t0 = unsaved.windowTitle()
        assert "Unsaved Panel" in t0
        assert "[s1: Main]" in t0
        assert ".pcad.yaml" not in t0

        # Recovered and read-only markers still appear cleanly alongside the sheet ID.
        unsaved.session.recovered = True
        unsaved.session.read_only = True
        unsaved._sync_window_title()
        t_flags = unsaved.windowTitle()
        assert "[s1: Main]" in t_flags
        assert "recovered" in t_flags
        assert "read-only" in t_flags

        unsaved.session.recovered = False
        unsaved.session.read_only = False
        dest = tmp_path / "unsaved_now_saved.pcad.yaml"
        assert unsaved._commit_save(str(dest)) is True
        t_saved = unsaved.windowTitle()
        assert "[s1: Main]" in t_saved
        assert str(dest) in t_saved
    finally:
        _dispose(unsaved, app)


# ---------------------------------------------------------------------------
# 3. One-click "Copy Selection Context" (Edit menu, context menu, Ctrl+Shift+C)
# ---------------------------------------------------------------------------


def test_copy_selection_context_edit_menu_context_menu_and_shortcut() -> None:
    app = _app()
    QAccessible.setActive(True)
    session = Session.open(DOL_EXAMPLE)
    win = MainWindow(session)
    try:
        win.resize(1440, 900)
        win.show()
        app.processEvents()

        # Verify Edit menu action exists with NO shortcut so Ctrl+Shift+C has zero conflict.
        edit_menu = next(
            act.menu()
            for act in win.menuBar().actions()
            if act.text().replace("&", "").strip() == "Edit"
        )
        edit_actions = {
            act.text().replace("&", "").strip(): act
            for act in edit_menu.actions()
            if not act.isSeparator()
        }
        assert "Copy selection context" in edit_actions
        copy_ctx_act = edit_actions["Copy selection context"]
        assert copy_ctx_act.shortcut().isEmpty()
        assert "Copy reference" in edit_actions
        assert edit_actions["Copy reference"].shortcut().toString().lower() == "ctrl+shift+c"

        tick = win._checks_tick
        win._check_runner.run_now()
        _wait_checks(win, app, tick)

        win._switch_sheet("io")
        app.processEvents()
        win.session.set_wire_spec("w25", gauge="18 AWG", color="blue")
        win.canvas.reload()
        win.canvas.fit_page()
        app.processEvents()

        iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert iface is not None

        # A. Empty selection via Edit menu -> active sheet summary.
        win.canvas.scene.clearSelection()
        win.canvas._last_hover_view_pos = None
        copy_ctx_act.trigger()
        app.processEvents()
        empty_payload = json.loads(QApplication.clipboard().text())
        assert empty_payload["kind"] == "sheet_summary"
        assert empty_payload["project_path"].endswith("dol_starter.pcad.yaml")
        assert empty_payload["sheet_id"] == "io"
        assert empty_payload["sheet_title"] == "PLC I/O and VFD"
        assert empty_payload["device_count"] == 5
        assert empty_payload["wire_count"] == 11
        assert empty_payload["problem_counts"]["error"] >= 1
        assert empty_payload["problem_counts"]["info"] >= 1

        # Empty selection via canvas context menu on empty sheet paper.
        empty_menu = QMenu()
        empty_pt = win.canvas.mapFromScene(QPointF(18.0, 18.0))
        win.canvas.fill_context_menu(empty_menu, empty_pt)
        empty_ctx_act = next(
            a for a in empty_menu.actions() if a.text() == "Copy selection context"
        )
        assert empty_ctx_act.shortcut().isEmpty()
        QApplication.clipboard().setText("")
        empty_ctx_act.trigger()
        app.processEvents()
        assert json.loads(QApplication.clipboard().text())["kind"] == "sheet_summary"

        # Empty selection with no hover/pin via Ctrl+Shift+C -> active sheet summary.
        win.canvas._reset_hover_for_sheet()
        QApplication.clipboard().setText("")
        win._copy_ref_action.trigger()
        app.processEvents()
        assert json.loads(QApplication.clipboard().text())["kind"] == "sheet_summary"

        # B. Selected device K2 via Edit menu AND via Ctrl+Shift+C key press.
        win.canvas.select_ref("K2")
        app.processEvents()
        copy_ctx_act.trigger()
        app.processEvents()
        k2_payload = json.loads(QApplication.clipboard().text())
        assert k2_payload["kind"] == "device"
        assert k2_payload["tag"] == "K2"
        assert k2_payload["sheet_id"] == "io"
        assert k2_payload["symbol"]
        assert set(k2_payload["connected_pins"]) >= {"A1", "A2", "11", "14"}
        assert set(k2_payload["unconnected_pins"]) >= {"12", "21", "22", "24"}
        assert any(w["endpoints"] == "A2:Y1 -> K2:A1" for w in k2_payload["connected_wires"])
        codes = {(p["severity"], p["code"]) for p in k2_payload["problems"]}
        assert ("error", "layout_not_ready") in codes
        assert ("info", "missing_part_number") in codes
        assert ("info", "missing_footprint") in codes
        # Shared metadata source: clipboard description matches QAccessible description.
        iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert iface is not None
        k2_a11y = _find_child(
            _children_of(iface), role=QAccessible.Role.Graphic, name_contains="K2 ("
        )
        assert k2_a11y is not None
        assert k2_payload["description"] == k2_a11y.text(QAccessible.Text.Description)

        # Real Ctrl+Shift+C key press with A2 selected -> copies device context with catalog SKU.
        win.canvas.select_ref("A2")
        win.canvas.setFocus()
        app.processEvents()
        QApplication.clipboard().setText("")
        QTest.keyClick(
            win.canvas,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        app.processEvents()
        a2_payload = json.loads(QApplication.clipboard().text())
        assert a2_payload["kind"] == "device"
        assert a2_payload["tag"] == "A2"
        assert a2_payload["catalog_part"] == "C2-03CPU"

        # C. Wire w25 via canvas context menu AND via Ctrl+Shift+C when selected.
        wire_item = next(
            item
            for item in win.canvas.scene.items()
            if isinstance(item, WireItem) and item.wire_id == "w25"
        )
        wire_vp_pt, _wire_global = _wire_free_global_point(win.canvas, wire_item)
        wire_menu = QMenu()
        win.canvas.fill_context_menu(wire_menu, wire_vp_pt)
        wire_ctx_act = next(
            a for a in wire_menu.actions() if a.text() == "Copy selection context"
        )
        assert wire_ctx_act.shortcut().isEmpty()
        QApplication.clipboard().setText("")
        wire_ctx_act.trigger()
        app.processEvents()
        w25_payload = json.loads(QApplication.clipboard().text())
        assert w25_payload["kind"] == "wire"
        assert w25_payload["wire_id"] == "w25"
        assert w25_payload["net"] == "RUN_COIL"
        assert w25_payload["endpoints"] == "A2:Y1 -> K2:A1"
        assert w25_payload["sheet_id"] == "io"
        assert w25_payload["gauge"] == "18 AWG"
        assert w25_payload["color"] == "blue"
        iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert iface is not None
        w25_a11y = _find_child(
            _children_of(iface), role=QAccessible.Role.Graphic, desc_contains="Wire w25"
        )
        assert w25_a11y is not None
        assert w25_payload["description"] == w25_a11y.text(QAccessible.Text.Description)

        win.canvas.scene.clearSelection()
        wire_item.setSelected(True)
        app.processEvents()
        QApplication.clipboard().setText("")
        QTest.keyClick(
            win.canvas,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        app.processEvents()
        assert json.loads(QApplication.clipboard().text())["wire_id"] == "w25"

        # D. Finding badge for K2 via canvas context menu AND hovered Ctrl+Shift+C.
        win.canvas.scene.clearSelection()
        k2_marker = next(
            item
            for item in win.canvas.scene.items()
            if isinstance(item, FindingMarker) and item.anchor_ref == "K2"
        )
        badge_scene = k2_marker.mapRectToScene(k2_marker.boundingRect()).center()
        badge_vp_pt = win.canvas.mapFromScene(badge_scene)
        badge_menu = QMenu()
        win.canvas.fill_context_menu(badge_menu, badge_vp_pt)
        badge_ctx_act = next(
            a for a in badge_menu.actions() if a.text() == "Copy selection context"
        )
        QApplication.clipboard().setText("")
        badge_ctx_act.trigger()
        app.processEvents()
        badge_payload = json.loads(QApplication.clipboard().text())
        assert badge_payload["kind"] == "finding_badge"
        assert badge_payload["tag"] == "K2"
        assert badge_payload["sheet_id"] == "io"
        assert badge_payload["symbol"]
        assert badge_payload["finding_count"] == 3
        badge_codes = {(p["severity"], p["code"]) for p in badge_payload["problems"]}
        assert ("error", "layout_not_ready") in badge_codes
        assert ("info", "missing_part_number") in badge_codes
        assert ("info", "missing_footprint") in badge_codes
        iface = QAccessible.queryAccessibleInterface(win.canvas)
        assert iface is not None
        badge_a11y = _find_child(
            _children_of(iface), role=QAccessible.Role.AlertMessage, name_contains="K2 ("
        )
        assert badge_a11y is not None
        assert badge_payload["description"] == badge_a11y.text(QAccessible.Text.Description)

        # Hovering the K2 finding badge with nothing selected + Ctrl+Shift+C copies badge context.
        win.canvas.scene.clearSelection()
        win.canvas._last_hover_view_pos = badge_vp_pt
        QApplication.clipboard().setText("")
        win._copy_ref_action.trigger()
        app.processEvents()
        hovered_badge = json.loads(QApplication.clipboard().text())
        assert hovered_badge["kind"] == "finding_badge"
        assert hovered_badge["tag"] == "K2"

        # E. Pin via canvas context menu.
        pin_item = next(
            item
            for item in win.canvas.scene.items()
            if isinstance(item, PinItem) and item.component_id == "A2" and item.pin_id == "ETH"
        )
        pin_vp_pt = win.canvas.mapFromScene(pin_item.scenePos())
        pin_menu = QMenu()
        win.canvas.fill_context_menu(pin_menu, pin_vp_pt)
        pin_ctx_act = next(
            a for a in pin_menu.actions() if a.text() == "Copy selection context"
        )
        QApplication.clipboard().setText("")
        pin_ctx_act.trigger()
        app.processEvents()
        pin_payload = json.loads(QApplication.clipboard().text())
        assert pin_payload["kind"] == "pin"
        assert pin_payload["pin"] == "A2:ETH"
        assert pin_payload["state"] == "unconnected"
        assert pin_payload["sheet_id"] == "io"
    finally:
        _dispose(win, app)

    # F. Xref label via canvas context menu.
    win_xref = MainWindow(Session.open(XREF_EXAMPLE))
    try:
        win_xref.resize(1440, 900)
        win_xref.show()
        app.processEvents()
        win_xref.canvas.fit_page()
        app.processEvents()

        xref_item = next(
            item for item in win_xref.canvas.scene.items() if isinstance(item, XrefLabelItem)
        )
        xref_scene = xref_item.mapRectToScene(xref_item.boundingRect()).center()
        xref_vp_pt = win_xref.canvas.mapFromScene(xref_scene)
        xref_menu = QMenu()
        win_xref.canvas.fill_context_menu(xref_menu, xref_vp_pt)
        xref_ctx_act = next(
            a for a in xref_menu.actions() if a.text() == "Copy selection context"
        )
        QApplication.clipboard().setText("")
        xref_ctx_act.trigger()
        app.processEvents()
        xref_payload = json.loads(QApplication.clipboard().text())
        assert xref_payload["kind"] == "xref"
        assert xref_payload["target_device"]
        assert xref_payload["target_sheet"]
        assert xref_payload["location"]
    finally:
        _dispose(win_xref, app)


def test_copy_selection_context_hovered_items_and_no_ambiguous_shortcut() -> None:
    from PySide6.QtCore import qInstallMessageHandler

    app = _app()
    QAccessible.setActive(True)
    win = MainWindow(Session.open(DOL_EXAMPLE))
    warnings_seen: list[str] = []
    previous_handler = None

    def _capture(mode, context, message) -> None:
        warnings_seen.append(str(message or ""))
        if previous_handler is not None:
            previous_handler(mode, context, message)

    try:
        win.resize(1440, 900)
        win.show()
        app.processEvents()
        win._switch_sheet("io")
        app.processEvents()
        win.canvas.fit_page()
        app.processEvents()

        # Hover device A2 with nothing selected -> Edit > Copy selection context copies A2.
        win.canvas.scene.clearSelection()
        a2_item = next(
            item
            for item in win.canvas.scene.items()
            if isinstance(item, ComponentItem) and item.component_id == "A2"
        )
        a2_center_vp = win.canvas.mapFromScene(
            a2_item.mapToScene(QPointF(a2_item._w * 0.5, a2_item._h * 0.5))
        )
        win.canvas.update_hover_at(a2_center_vp)
        QApplication.clipboard().setText("")
        win._copy_context_action.trigger()
        app.processEvents()
        hovered_dev = json.loads(QApplication.clipboard().text())
        assert hovered_dev["kind"] == "device"
        assert hovered_dev["tag"] == "A2"
        assert hovered_dev["catalog_part"] == "C2-03CPU"

        # Hover wire w25 with nothing selected -> Edit > Copy selection context copies w25.
        w25_item = next(
            item
            for item in win.canvas.scene.items()
            if isinstance(item, WireItem) and item.wire_id == "w25"
        )
        w25_vp, _w25_global = _wire_free_global_point(win.canvas, w25_item)
        win.canvas.update_hover_at(w25_vp)
        QApplication.clipboard().setText("")
        win._copy_context_action.trigger()
        app.processEvents()
        hovered_wire = json.loads(QApplication.clipboard().text())
        assert hovered_wire["kind"] == "wire"
        assert hovered_wire["wire_id"] == "w25"
        assert hovered_wire["endpoints"] == "A2:Y1 -> K2:A1"

        # Pressing Ctrl+Shift+C must never trigger a Qt ambiguous-shortcut warning.
        win.canvas.select_ref("A2")
        win.canvas.setFocus()
        app.processEvents()
        previous_handler = qInstallMessageHandler(_capture)
        try:
            QApplication.clipboard().setText("")
            QTest.keyClick(
                win.canvas,
                Qt.Key.Key_C,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            )
            app.processEvents()
        finally:
            qInstallMessageHandler(previous_handler)
        assert not any("ambiguous shortcut" in msg.lower() for msg in warnings_seen)
        assert json.loads(QApplication.clipboard().text())["tag"] == "A2"

        # Context copy remains available in read-only Troubleshoot mode.
        win.set_mode("troubleshoot")
        app.processEvents()
        assert win._copy_context_action.isEnabled() is True
        ro_menu = QMenu()
        win.canvas.fill_context_menu(ro_menu, a2_center_vp)
        ro_act = next(
            a for a in ro_menu.actions() if a.text() == "Copy selection context"
        )
        QApplication.clipboard().setText("")
        ro_act.trigger()
        app.processEvents()
        assert json.loads(QApplication.clipboard().text())["tag"] == "A2"
    finally:
        _dispose(win, app)
