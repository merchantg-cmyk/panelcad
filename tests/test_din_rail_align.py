"""Tests for DIN rail centering, clip-offset resolution, persistence, and GUI actions."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QPushButton

from panelcad.api.session import Session
from panelcad.core.checks import run_checks
from panelcad.core.enclosure import recommend_enclosure
from panelcad.core.layout import (
    clip_from_body_top,
    clip_offset,
    default_clip_offset_mm,
    din_rail_alignment_targets,
    finish_rails,
    footprint_size,
    is_din_rail_device,
    is_terminal_rail_device,
    rail_aabb,
    rects_overlap,
    reseat_din_modules,
    resolved_clip_offset_mm,
    sits_fully_on_a_rail,
    tray_aabb,
)
from panelcad.core.models import Component, Device, PanelFootprint, Rail
from panelcad.core.terminal_strip import reconcile_panel_strips, sync_strip_panel
from panelcad.examples.dol import build_dol
from panelcad.examples.field_cables import build_reversing_motor_sample
from panelcad.gui.canvas_items import ComponentItem, RailItem
from panelcad.gui.main_window import MainWindow
from panelcad.io.yaml_format import dump_project, load_project
from panelcad.library.catalog import Catalog, _device_from_raw
from panelcad.render.svg import sheet_to_svg


def _qt_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _layout_menu_actions(win: MainWindow) -> tuple[object, object]:
    layout_menu = next(
        (act.menu() for act in win.menuBar().actions() if act.text().replace("&", "") == "Layout"),
        None,
    )
    assert layout_menu is not None, "Layout menu missing from menuBar"
    by_label = {act.text().replace("&", ""): act for act in layout_menu.actions() if not act.isSeparator()}
    assert "Center on DIN Rail" in by_label
    assert "Snap to DIN Rail" in by_label
    return by_label["Center on DIN Rail"], by_label["Snap to DIN Rail"]


def _scene_item_for_ref(win: MainWindow, ref: str) -> ComponentItem:
    for item in win.canvas.scene.items():
        if isinstance(item, ComponentItem) and item.component_id == ref:
            return item
    raise AssertionError(f"ComponentItem not found for {ref}")


def _scene_rail_for_id(win: MainWindow, rail_id: str) -> RailItem:
    for item in win.canvas.scene.items():
        if isinstance(item, RailItem) and item.rail.id == rail_id:
            return item
    raise AssertionError(f"RailItem not found for {rail_id}")


def _view_center_of(win: MainWindow, item) -> QPoint:
    scene_center = item.mapToScene(item.boundingRect().center())
    return win.canvas.mapFromScene(scene_center)


def _panel_session_with_devices() -> tuple[Session, str]:
    """Create a deterministic panel layout session with two rails and two DIN devices."""

    s = Session.create("DIN Align Test")
    panel = s.add_sheet("panel", title="Panel", kind="panel_layout")
    panel.rails = [
        Rail(id="r1", x=30.0, y=90.0, length_mm=220.0, height_mm=35.0),
        Rail(id="r2", x=30.0, y=190.0, length_mm=220.0, height_mm=35.0),
    ]
    panel.trays = []
    # K1 overlaps r1 (y=90, rail spans 72.5..107.5); K1 is 45x80 at y=75 (top-biased generic clip=15)
    k1 = Component(
        id="K1",
        library_id="iec.contactors.ac3_9a",
        x=50.0,
        y=75.0,
        scale=1.0,
        properties={
            "width_mm": 45.0,
            "height_mm": 80.0,
            "depth_mm": 85.0,
            "din_rail": True,
            "in_panel": True,
            "mount": "din_rail",
            "dim_source": "measured",
            "envelope_confirmed": True,
            "envelope_confirmed_width_mm": 45.0,
            "envelope_confirmed_height_mm": 80.0,
            "envelope_confirmed_depth_mm": 85.0,
            "envelope_confirmed_mount": "din_rail",
        },
    )
    # Q1 is placed far away from any rail (y=250, rail r2 bottom is 207.5)
    q1 = Component(
        id="Q1",
        library_id="iec.breakers.mcb_3p_32a",
        x=120.0,
        y=250.0,
        scale=1.0,
        properties={
            "width_mm": 54.0,
            "height_mm": 80.0,
            "depth_mm": 70.0,
            "din_rail": True,
            "in_panel": True,
            "mount": "din_rail",
            "dim_source": "measured",
            "envelope_confirmed": True,
            "envelope_confirmed_width_mm": 54.0,
            "envelope_confirmed_height_mm": 80.0,
            "envelope_confirmed_depth_mm": 70.0,
            "envelope_confirmed_mount": "din_rail",
        },
    )
    # U1 is a backplate-mounted drive (non-DIN)
    u1 = Component(
        id="U1",
        library_id="adc.durapulse.gs21_20p5",
        x=185.0,
        y=230.0,
        scale=1.0,
    )
    panel.components.extend([k1, q1, u1])
    return s, panel.id


def test_default_terminal_centering_and_non_terminal_unchanged() -> None:
    """Task 5.1: TB1-1..TB1-G sit centered on r2; DOL non-terminal clips stay unchanged."""

    rev = build_reversing_motor_sample()
    panel = next(sh for sh in rev.project.sheets if sh.kind == "panel_layout")
    r2 = panel.rail("r2")
    for ref in ("TB1-1", "TB1-2", "TB1-3", "TB1-G"):
        comp = panel.component(ref)
        dev = rev.catalog.get(comp.library_id)
        assert is_terminal_rail_device(dev, comp) is True
        w, h = footprint_size(dev, comp)
        assert h == pytest.approx(47.0, abs=0.1)
        assert clip_offset(dev, comp) == pytest.approx(h / 2.0, abs=0.05)
        center_y = comp.y + h / 2.0
        assert abs(center_y - r2.y) <= 0.1, f"{ref} center_y={center_y} != r2.y={r2.y}"
        assert sits_fully_on_a_rail(comp, dev, panel.rails)
        for tray in panel.trays:
            assert not rects_overlap(comp.x, comp.y, w, h, *tray_aabb(tray)), (ref, tray.id)

    findings = run_checks(rev.project, rev.catalog)
    assert not [
        f for f in findings if f.check in {"device_overlap", "device_on_wire_duct", "device_off_din_rail"}
    ]

    # Non-terminal DIN devices in DOL keep generic clip_from_body_top behavior.
    dol = build_dol()
    enc = dol.sheet("enclosure")
    for ref in ("Q1", "K1", "F1", "G1", "A1", "A2", "A3", "A4"):
        comp = enc.component(ref)
        dev = dol.catalog.get(comp.library_id)
        assert is_terminal_rail_device(dev, comp) is False
        _w, h = footprint_size(dev, comp)
        scale = comp.visual_scale()
        expected = clip_from_body_top(h / scale) * scale
        assert clip_offset(dev, comp) == pytest.approx(expected, abs=1e-6)
        assert clip_offset(dev, comp) == pytest.approx(7.5, abs=0.05)


def test_terminal_detection_resolution_order_and_library_yaml_roundtrip(tmp_path: Path) -> None:
    """Detection uses category/block_kind/flags; resolution order is instance > catalog > default."""

    cat = Catalog.load_builtin()
    # Custom terminal detected via block_kind="terminal" even with non-terminal library_id/category.
    custom_term = Device(
        library_id="local.custom_block",
        id="custom_block",
        name="Custom feed-through block",
        category="misc",
        block_kind="terminal",
        panel=PanelFootprint(width_mm=6.0, height_mm=50.0, depth_mm=45.0, din_rail=True),
    )
    assert is_terminal_rail_device(custom_term) is True
    assert default_clip_offset_mm(custom_term) == pytest.approx(25.0)
    assert clip_offset(custom_term) == pytest.approx(25.0)

    # Terminal accessories (end_stop, end_plate, partition) also default to center.
    stop_dev = cat.get("iec.accessories.end_stop")
    assert is_terminal_rail_device(stop_dev) is True
    assert clip_offset(stop_dev) == pytest.approx(23.5)

    # Non-terminal with catalog clip_offset_mm, overridden by instance clip_offset_mm, including 0.0.
    raw = {
        "id": "relays.offset_relay",
        "name": "Offset DIN Relay",
        "category": "switching.relay",
        "ref_prefix": "CR",
        "tags": ["relay"],
        "schematic": {"width": 20, "height": 30, "pins": [], "draw": [{"rect": [2, 2, 16, 26]}]},
        "panel": {"w": 22.5, "h": 80.0, "d": 70.0, "din": True, "dims": "catalog", "clip_offset_mm": 27.5},
    }
    dev = _device_from_raw("local", raw)
    assert dev.panel.clip_offset_mm == pytest.approx(27.5)
    assert is_terminal_rail_device(dev) is False
    assert resolved_clip_offset_mm(dev) == pytest.approx(27.5)
    assert clip_offset(dev) == pytest.approx(27.5)

    # Round-trip catalog clip_offset_mm through library YAML file.
    lib_file = tmp_path / "custom_relays.yaml"
    cat.save_device(dev, lib_file)
    reloaded_cat = Catalog()
    reloaded_cat.load_file(lib_file)
    loaded_dev = reloaded_cat.get("local.relays.offset_relay")
    assert loaded_dev.panel.clip_offset_mm == pytest.approx(27.5)

    # Instance overrides catalog (including exact 0.0).
    comp = Component(id="CR1", library_id=dev.library_id, x=40.0, y=40.0, scale=0.5, clip_offset_mm=40.0)
    assert resolved_clip_offset_mm(dev, comp) == pytest.approx(40.0)
    assert clip_offset(dev, comp) == pytest.approx(20.0)

    comp.clip_offset_mm = 0.0
    assert resolved_clip_offset_mm(dev, comp) == pytest.approx(0.0)
    assert clip_offset(dev, comp) == pytest.approx(0.0)

    # Clearing instance returns to catalog.
    comp.clip_offset_mm = None
    assert resolved_clip_offset_mm(dev, comp) == pytest.approx(27.5)
    assert clip_offset(dev, comp) == pytest.approx(13.75)

    # Enclosure _place_din centers terminal rails around terminal bodies.
    s = Session.create("Enclosure terminal centering")
    s.place("iec.terminals.phoenix_ut_2p5", ref="X1-1", x=40, y=40)
    s.place("iec.terminals.phoenix_ut_2p5", ref="X1-2", x=40, y=70)
    rec = recommend_enclosure(s.project, s.catalog)
    items = (rec.get("arrangement") or {}).get("items") or []
    term_rail = next((item for item in items if item.get("kind") == "rail" and item.get("role") == "terminal"), None)
    term_dev = next((item for item in items if item.get("kind") == "device" and item.get("role") == "terminal"), None)
    assert term_rail is not None and term_dev is not None
    rail_center_y = float(term_rail["y"]) + float(term_rail["h"]) / 2.0
    dev_center_y = float(term_dev["y"]) + float(term_dev["h"]) / 2.0
    assert rail_center_y == pytest.approx(dev_center_y, abs=0.1)


def test_old_yaml_without_clip_offset_loads_unchanged(tmp_path: Path) -> None:
    """Project YAML files without clip_offset_mm load cleanly with None."""

    s = Session.create("Legacy")
    panel = s.add_sheet("panel", kind="panel_layout")
    panel.components.append(Component(id="K1", library_id="iec.contactors.ac3_9a", x=40.0, y=50.0))
    yaml_text = dump_project(s.project)
    assert "clip_offset_mm" not in yaml_text
    path = tmp_path / "legacy.pcad.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    loaded = load_project(path)
    k1 = loaded.sheet("panel").component("K1")
    assert k1.clip_offset_mm is None
    assert k1.x == 40.0 and k1.y == 50.0


def test_gui_center_on_din_rail_action_undo_redo_and_selected_rail() -> None:
    """Task 5.2: Center on DIN Rail via GUI action, status bar counts, selected rail, undo & redo."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    win = MainWindow(s)
    try:
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()

        center_act, _snap_act = _layout_menu_actions(win)
        k1_item = _scene_item_for_ref(win, "K1")
        q1_item = _scene_item_for_ref(win, "Q1")
        r1 = win.session.sheet(panel_id).rail("r1")
        r2 = win.session.sheet(panel_id).rail("r2")

        orig_k1_x, orig_k1_y = win.session.sheet(panel_id).component("K1").x, win.session.sheet(panel_id).component("K1").y
        orig_q1_x, orig_q1_y = win.session.sheet(panel_id).component("Q1").x, win.session.sheet(panel_id).component("Q1").y

        # Select both K1 (over r1) and Q1 (not over any rail); no rail selected.
        win.canvas.scene.clearSelection()
        k1_item.setSelected(True)
        q1_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is True

        center_act.trigger()
        app.processEvents()

        k1 = win.session.sheet(panel_id).component("K1")
        q1 = win.session.sheet(panel_id).component("Q1")
        assert k1.x == pytest.approx(orig_k1_x)
        assert k1.y == pytest.approx(r1.y - 40.0, abs=0.05)  # 80 mm height / 2 = 40
        assert k1.clip_offset_mm == pytest.approx(40.0, abs=0.05)
        # Q1 was skipped (not overlapping any rail)
        assert q1.x == pytest.approx(orig_q1_x)
        assert q1.y == pytest.approx(orig_q1_y)
        assert q1.clip_offset_mm is None
        status_msg = win.statusBar().currentMessage()
        assert "1" in status_msg and "1 skipped" in status_msg

        # Live Qt canvas item matches model y coordinate.
        assert _scene_item_for_ref(win, "K1").pos().y() == pytest.approx(k1.y, abs=0.05)

        # Undo restores both y and clip_offset_mm in one step.
        assert win._undo_action.isEnabled()
        win._undo_action.trigger()
        app.processEvents()
        k1_after_undo = win.session.sheet(panel_id).component("K1")
        assert k1_after_undo.y == pytest.approx(orig_k1_y, abs=0.05)
        assert k1_after_undo.clip_offset_mm is None

        # Redo reapplies both y and clip_offset_mm in one step.
        assert win._redo_action.isEnabled()
        win._redo_action.trigger()
        app.processEvents()
        k1_after_redo = win.session.sheet(panel_id).component("K1")
        assert k1_after_redo.y == pytest.approx(r1.y - 40.0, abs=0.05)
        assert k1_after_redo.clip_offset_mm == pytest.approx(40.0, abs=0.05)

        # Selecting non-overlapping Q1 PLUS rail r2 aligns Q1 onto r2!
        q1_item = _scene_item_for_ref(win, "Q1")
        r2_item = _scene_rail_for_id(win, "r2")
        win.canvas.scene.clearSelection()
        q1_item.setSelected(True)
        r2_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is True
        center_act.trigger()
        app.processEvents()
        q1_centered = win.session.sheet(panel_id).component("Q1")
        assert q1_centered.x == pytest.approx(orig_q1_x)
        assert q1_centered.y == pytest.approx(r2.y - 40.0, abs=0.05)
        assert q1_centered.clip_offset_mm == pytest.approx(40.0, abs=0.05)
    finally:
        win.close()


def test_gui_snap_to_din_rail_with_custom_clip_offset_undo_redo() -> None:
    """Task 5.3: Snap to DIN Rail uses custom off-center instance clip_offset, with undo/redo."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    # Give K1 a custom off-center clip offset (26 mm from top of 80 mm body) and shift it off the line.
    s.set_clip_offset("K1", 26.0, sheet_id=panel_id)
    k1_start_x = s.sheet(panel_id).component("K1").x
    s.sheet(panel_id).component("K1").y = 82.0  # overlaps r1 (72.5..107.5), not at 90-26=64
    orig_y = 82.0

    win = MainWindow(s)
    try:
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()

        _center_act, snap_act = _layout_menu_actions(win)
        k1_item = _scene_item_for_ref(win, "K1")
        r1 = win.session.sheet(panel_id).rail("r1")

        win.canvas.scene.clearSelection()
        k1_item.setSelected(True)
        app.processEvents()
        assert snap_act.isEnabled() is True

        snap_act.trigger()
        app.processEvents()

        k1 = win.session.sheet(panel_id).component("K1")
        dev = win.session.catalog.get(k1.library_id)
        assert k1.x == pytest.approx(k1_start_x)
        assert k1.clip_offset_mm == pytest.approx(26.0)
        assert k1.y == pytest.approx(r1.y - 26.0, abs=0.05)
        assert k1.y + clip_offset(dev, k1) == pytest.approx(r1.y, abs=0.05)
        assert sits_fully_on_a_rail(k1, dev, win.session.sheet(panel_id).rails)

        # Undo restores previous y in one step while keeping custom clip_offset_mm.
        win._undo_action.trigger()
        app.processEvents()
        k1_undo = win.session.sheet(panel_id).component("K1")
        assert k1_undo.y == pytest.approx(orig_y, abs=0.05)
        assert k1_undo.clip_offset_mm == pytest.approx(26.0)

        # Redo re-snaps to rail.y - 26.0.
        win._redo_action.trigger()
        app.processEvents()
        k1_redo = win.session.sheet(panel_id).component("K1")
        assert k1_redo.y == pytest.approx(r1.y - 26.0, abs=0.05)
        assert k1_redo.clip_offset_mm == pytest.approx(26.0)

        # Canvas item and exported SVG use identical model coordinates.
        assert _scene_item_for_ref(win, "K1").pos().y() == pytest.approx(k1_redo.y, abs=0.05)
        svg = sheet_to_svg(win.session.sheet(panel_id), win.session.catalog, project=win.session.project)
        assert f'x="{k1_redo.x:.3f}" y="{k1_redo.y:.3f}"' in svg
    finally:
        win.close()


def test_inspector_clip_offset_edit_clear_undo_and_yaml_persistence(tmp_path: Path) -> None:
    """Task 5.4: Properties panel edits clip_offset_mm with undo, clear-to-default, and YAML round-trip."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    # Add a schematic component to confirm Inspector hides the field off panel layouts.
    s.place("iec.contactors.ac3_9a", ref="K_SCHEM", x=40, y=40, sheet_id="main", snap=False)

    win = MainWindow(s)
    try:
        # On schematic sheet, selecting K_SCHEM does not show clipOffsetEdit.
        win.session.set_active_sheet("main")
        win.canvas.reload()
        app.processEvents()
        win.props.show_component(win.session, "K_SCHEM")
        assert win.props.findChild(QLineEdit, "clipOffsetEdit") is None

        # On panel layout sheet, non-DIN backplate drive U1 does not show clipOffsetEdit.
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()
        win.props.show_component(win.session, "U1")
        assert win.props.findChild(QLineEdit, "clipOffsetEdit") is None

        # Select DIN-mounted K1 on panel layout -> clipOffsetEdit appears.
        k1_item = _scene_item_for_ref(win, "K1")
        win.canvas.scene.clearSelection()
        k1_item.setSelected(True)
        app.processEvents()
        edit = win.props.findChild(QLineEdit, "clipOffsetEdit")
        reset_btn = win.props.findChild(QPushButton, "clipOffsetReset")
        assert edit is not None and reset_btn is not None
        assert edit.text() == ""
        assert "15" in edit.placeholderText()
        assert reset_btn.isEnabled() is False

        # Edit to 31.5 mm via real QLineEdit + editingFinished.
        edit.setText("31.5")
        edit.editingFinished.emit()
        app.processEvents()

        k1 = win.session.sheet(panel_id).component("K1")
        dev = win.session.catalog.get(k1.library_id)
        assert k1.clip_offset_mm == pytest.approx(31.5)
        assert clip_offset(dev, k1) == pytest.approx(31.5)
        assert reset_btn.isEnabled() is True

        # Save and reload project YAML -> clip_offset_mm persists.
        saved = tmp_path / "clip_persist.pcad.yaml"
        win.session.save(saved)
        text = saved.read_text(encoding="utf-8")
        assert "clip_offset_mm: 31.5" in text
        reopened = Session.open(saved)
        reopened_k1 = reopened.sheet(panel_id).component("K1")
        assert reopened_k1.clip_offset_mm == pytest.approx(31.5)
        assert clip_offset(reopened.catalog.get(reopened_k1.library_id), reopened_k1) == pytest.approx(31.5)

        # Undo via GUI reverts clip_offset_mm to None; Redo restores 31.5.
        win._undo_action.trigger()
        app.processEvents()
        assert win.session.sheet(panel_id).component("K1").clip_offset_mm is None

        win._redo_action.trigger()
        app.processEvents()
        assert win.session.sheet(panel_id).component("K1").clip_offset_mm == pytest.approx(31.5)

        # Clearing the field returns to default (None).
        win.props.show_component(win.session, "K1")
        edit2 = win.props.findChild(QLineEdit, "clipOffsetEdit")
        assert edit2 is not None and edit2.text() == "31.5"
        edit2.clear()
        edit2.editingFinished.emit()
        app.processEvents()
        assert win.session.sheet(panel_id).component("K1").clip_offset_mm is None
        assert clip_offset(dev, win.session.sheet(panel_id).component("K1")) == pytest.approx(15.0)
    finally:
        win.close()


def test_reconcile_and_save_reload_preserve_centered_and_custom_placement(tmp_path: Path) -> None:
    """Task 5.5: reconcile_panel_strips, rail finishing, and save/reload preserve centered & custom offsets."""

    rev = build_reversing_motor_sample()
    panel = next(sh for sh in rev.project.sheets if sh.kind == "panel_layout")
    r2 = panel.rail("r2")

    # Customize TB1-1 with a non-default clip_offset_mm and snap it; leave TB1-2..TB1-G centered.
    rev.set_clip_offset("TB1-1", 18.0, sheet_id=panel.id)
    rev.snap_to_din_rail(["TB1-1"], sheet_id=panel.id)
    assert panel.component("TB1-1").y == pytest.approx(r2.y - 18.0, abs=0.05)

    # Also add a manually placed DIN breaker well off any rail and verify reconcile leaves it alone.
    panel.components.append(
        Component(
            id="K_MANUAL",
            library_id="iec.contactors.ac3_9a",
            x=170.0,
            y=250.0,
            scale=1.0,
            properties={"width_mm": 45.0, "height_mm": 80.0, "depth_mm": 85.0, "din_rail": True, "in_panel": True},
        )
    )

    # Run reconcile_panel_strips -> nothing snaps back to 11.75 mm; manual part stays put.
    reconcile_panel_strips(rev.project, rev.catalog)
    assert panel.component("TB1-1").clip_offset_mm == pytest.approx(18.0)
    assert panel.component("TB1-1").y == pytest.approx(r2.y - 18.0, abs=0.05)
    for ref in ("TB1-2", "TB1-3", "TB1-G"):
        comp = panel.component(ref)
        dev = rev.catalog.get(comp.library_id)
        _w, h = footprint_size(dev, comp)
        assert comp.y + h / 2.0 == pytest.approx(r2.y, abs=0.1)
    assert (panel.component("K_MANUAL").x, panel.component("K_MANUAL").y) == (170.0, 250.0)

    # Even explicit sync_strip_panel preserves TB1-1's custom clip_offset_mm and keeps others centered.
    sync_strip_panel(rev, "TB1")
    assert panel.component("TB1-1").clip_offset_mm == pytest.approx(18.0)
    assert panel.component("TB1-1").y == pytest.approx(r2.y - 18.0, abs=0.05)
    for ref in ("TB1-2", "TB1-3", "TB1-G"):
        comp = panel.component(ref)
        dev = rev.catalog.get(comp.library_id)
        _w, h = footprint_size(dev, comp)
        assert comp.y + h / 2.0 == pytest.approx(r2.y, abs=0.1)

    # finish_rails & reseat_din_modules also respect centered non-terminals and custom offsets.
    s2, pid = _panel_session_with_devices()
    sh2 = s2.sheet(pid)
    r1 = sh2.rail("r1")
    s2.center_on_din_rail(["K1"], sheet_id=pid)
    assert sh2.component("K1").y == pytest.approx(r1.y - 40.0, abs=0.05)
    finish_rails(sh2.components, sh2.rails, sh2.trays, sh2.enclosure, lambda c: s2.catalog.get(c.library_id))
    assert sh2.component("K1").y == pytest.approx(r1.y - 40.0, abs=0.05)
    assert sh2.component("Q1").y == pytest.approx(250.0, abs=0.05)  # manual off-rail kept by finish_rails

    reseat_din_modules(
        [sh2.component("K1")],
        [r1],
        sh2.trays,
        sh2.enclosure,
        lambda c: s2.catalog.get(c.library_id),
    )
    assert sh2.component("K1").y == pytest.approx(r1.y - 40.0, abs=0.05)

    # Save and reload preserves both centered and custom clip-offset placement.
    dest = tmp_path / "reversing_aligned.pcad.yaml"
    rev.save(dest)
    reopened = Session.open(dest)
    reopened_panel = next(sh for sh in reopened.project.sheets if sh.kind == "panel_layout")
    reopened_r2 = reopened_panel.rail("r2")
    assert reopened_panel.component("TB1-1").clip_offset_mm == pytest.approx(18.0)
    assert reopened_panel.component("TB1-1").y == pytest.approx(reopened_r2.y - 18.0, abs=0.05)
    for ref in ("TB1-2", "TB1-3", "TB1-G"):
        comp = reopened_panel.component(ref)
        dev = reopened.catalog.get(comp.library_id)
        _w, h = footprint_size(dev, comp)
        assert comp.y + h / 2.0 == pytest.approx(reopened_r2.y, abs=0.1)


def test_menus_and_context_menu_enablement_rules() -> None:
    """Task 5.6: Layout menu and context menu actions exist and enable only on qualifying panel selections."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    s.place("iec.contactors.ac3_9a", ref="K_SCHEM", x=60, y=60, sheet_id="main", snap=False)
    door = s.add_sheet("door", title="Door", kind="door_layout", make_active=False)
    door.components.append(Component(id="PB1", library_id="iec.operators.pb_no", x=60, y=60))

    win = MainWindow(s)
    try:
        center_act, snap_act = _layout_menu_actions(win)

        # 1. Schematic sheet with selected component -> disabled; context menu omits DIN actions.
        win.session.set_active_sheet("main")
        win.canvas.reload()
        app.processEvents()
        schem_item = _scene_item_for_ref(win, "K_SCHEM")
        schem_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False
        schem_menu = QMenu()
        win.canvas.fill_context_menu(schem_menu, _view_center_of(win, schem_item))
        schem_labels = [a.text() for a in schem_menu.actions() if not a.isSeparator()]
        assert "Center on DIN Rail" not in schem_labels
        assert "Snap to DIN Rail" not in schem_labels

        # 2. Door layout sheet -> disabled.
        win.session.set_active_sheet("door")
        win.canvas.reload()
        app.processEvents()
        pb_item = _scene_item_for_ref(win, "PB1")
        pb_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False

        # 3. Panel layout with nothing selected -> disabled.
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()
        win.canvas.scene.clearSelection()
        app.processEvents()
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False

        # 4. Panel layout with non-overlapping Q1 only -> disabled in Layout menu and context menu.
        q1_item = _scene_item_for_ref(win, "Q1")
        q1_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False
        q1_menu = QMenu()
        win.canvas.fill_context_menu(q1_menu, _view_center_of(win, q1_item))
        q1_acts = {a.text(): a for a in q1_menu.actions() if not a.isSeparator()}
        assert "Center on DIN Rail" in q1_acts and q1_acts["Center on DIN Rail"].isEnabled() is False
        assert "Snap to DIN Rail" in q1_acts and q1_acts["Snap to DIN Rail"].isEnabled() is False

        # 5. Panel layout with overlapping K1 selected -> enabled in both menus, and context menu triggers!
        k1_item = _scene_item_for_ref(win, "K1")
        win.canvas.scene.clearSelection()
        k1_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is True
        assert snap_act.isEnabled() is True
        k1_menu = QMenu()
        win.canvas.fill_context_menu(k1_menu, _view_center_of(win, k1_item))
        k1_acts = {a.text(): a for a in k1_menu.actions() if not a.isSeparator()}
        assert k1_acts["Center on DIN Rail"].isEnabled() is True
        assert k1_acts["Snap to DIN Rail"].isEnabled() is True

        # Trigger Center on DIN Rail directly from context menu action.
        k1_acts["Center on DIN Rail"].trigger()
        app.processEvents()
        r1 = win.session.sheet(panel_id).rail("r1")
        assert win.session.sheet(panel_id).component("K1").y == pytest.approx(r1.y - 40.0, abs=0.05)

        # 6. Panel layout with non-overlapping Q1 + selected RailItem r2 -> enabled in both menus!
        q1_item = _scene_item_for_ref(win, "Q1")
        r2_item = _scene_rail_for_id(win, "r2")
        win.canvas.scene.clearSelection()
        q1_item.setSelected(True)
        r2_item.setSelected(True)
        app.processEvents()
        assert center_act.isEnabled() is True
        assert snap_act.isEnabled() is True
        multi_menu = QMenu()
        win.canvas.fill_context_menu(multi_menu, _view_center_of(win, q1_item))
        multi_acts = {a.text(): a for a in multi_menu.actions() if not a.isSeparator()}
        assert multi_acts["Center on DIN Rail"].isEnabled() is True
        assert multi_acts["Snap to DIN Rail"].isEnabled() is True
        # Multi-selection was preserved on right-clicking the already-selected Q1!
        assert q1_item.isSelected() and r2_item.isSelected()
    finally:
        win.close()


def test_reversing_live_canvas_and_svg_parity() -> None:
    """Task 5: Live Qt panel canvas and SVG export share identical coordinates for centered terminals."""

    app = _qt_app()
    rev = build_reversing_motor_sample()
    panel = next(sh for sh in rev.project.sheets if sh.kind == "panel_layout")
    win = MainWindow(rev)
    try:
        win.session.set_active_sheet(panel.id)
        win.canvas.reload()
        app.processEvents()
        r2 = panel.rail("r2")
        svg = sheet_to_svg(panel, rev.catalog, project=rev.project)
        for ref in ("TB1-1", "TB1-2", "TB1-3", "TB1-G"):
            comp = panel.component(ref)
            item = _scene_item_for_ref(win, ref)
            assert item.pos().x() == pytest.approx(comp.x, abs=0.01)
            assert item.pos().y() == pytest.approx(comp.y, abs=0.01)
            assert comp.y + 47.0 / 2.0 == pytest.approx(r2.y, abs=0.05)
            assert f'x="{comp.x:.3f}" y="{comp.y:.3f}"' in svg
            # Rail bounds appear cleanly in rail_aabb
            _rx, ry, _rw, rh = rail_aabb(r2)
            assert ry + rh / 2.0 == pytest.approx(r2.y, abs=0.01)
    finally:
        win.close()


def test_non_din_devices_skipped_by_alignment_targets_actions_and_gui() -> None:
    """Backplate, panel-mount, door, field, and none-mount devices never align to DIN rails."""

    app = _qt_app()
    s = Session.create("DIN Mount Guard Test")
    panel = s.add_sheet("panel", title="Panel", kind="panel_layout")
    panel.rails = [
        Rail(id="r1", x=20.0, y=90.0, length_mm=340.0, height_mm=35.0),
        Rail(id="r2", x=20.0, y=220.0, length_mm=340.0, height_mm=35.0),
    ]
    panel.trays = []

    # Every device below overlaps rail r1 (y=90, spans 72.5..107.5).
    vfd = Component(id="U1", library_id="iec.drives.ga500", x=30.0, y=50.0, scale=1.0)
    panel_mnt = Component(
        id="P1",
        library_id="iec.contactors.ac3_9a",
        x=110.0,
        y=75.0,
        scale=1.0,
        properties={"mount": "panel"},
    )
    door_hmi = Component(id="H1", library_id="iec.hmi.panel_7in", x=160.0, y=40.0, scale=1.0)
    field_beacon = Component(id="B1", library_id="iec.operators.beacon", x=220.0, y=70.0, scale=1.0)
    jumper = Component(id="J1", library_id="iec.jumpers.generic_2p_5p2", x=280.0, y=88.0, scale=1.0)
    # Eligible DIN devices: contactor (no explicit mount in YAML), terminal block, and end stop.
    k1 = Component(id="K1", library_id="iec.contactors.ac3_9a", x=30.0, y=80.0, scale=1.0)
    tb1 = Component(id="TB1-1", library_id="iec.terminals.phoenix_ut_2p5", x=90.0, y=80.0, scale=1.0)
    xs1 = Component(id="XS1", library_id="iec.accessories.end_stop", x=100.0, y=80.0, scale=1.0)
    panel.components.extend([vfd, panel_mnt, door_hmi, field_beacon, jumper, k1, tb1, xs1])

    def _dev_of(comp: Component) -> Device | None:
        return s.catalog.devices.get(comp.library_id)

    for non_din in (vfd, panel_mnt, door_hmi, field_beacon, jumper):
        assert is_din_rail_device(_dev_of(non_din), non_din) is False
    for din_comp in (k1, tb1, xs1):
        assert is_din_rail_device(_dev_of(din_comp), din_comp) is True

    all_refs = ["U1", "P1", "H1", "B1", "J1", "K1", "TB1-1", "XS1"]
    non_din_refs = ["U1", "P1", "H1", "B1", "J1"]
    din_refs = ["K1", "TB1-1", "XS1"]

    # Overlap mode and selected-rail mode both skip all non-DIN devices.
    targets_ov, skipped_ov = din_rail_alignment_targets(panel, _dev_of, all_refs)
    assert [c.id for c, _d, _r in targets_ov] == din_refs
    assert skipped_ov == non_din_refs

    targets_sel, skipped_sel = din_rail_alignment_targets(panel, _dev_of, all_refs, ["r2"])
    assert [c.id for c, _d, _r in targets_sel] == din_refs
    assert all(r.id == "r2" for _c, _d, r in targets_sel)
    assert skipped_sel == non_din_refs

    orig_pos = {ref: (panel.component(ref).x, panel.component(ref).y) for ref in non_din_refs}

    # Session center_on_din_rail aligns DIN devices and leaves non-DIN untouched with no clip_offset_mm.
    res_center = s.center_on_din_rail(all_refs, sheet_id=panel.id)
    assert res_center["aligned"] == din_refs
    assert res_center["skipped"] == non_din_refs
    assert res_center["aligned_count"] == 3
    assert res_center["skipped_count"] == 5
    for ref in non_din_refs:
        comp = panel.component(ref)
        assert (comp.x, comp.y) == orig_pos[ref]
        assert comp.clip_offset_mm is None

    # Session snap_to_din_rail with explicit rail_id still skips the backplate VFD.
    res_snap = s.snap_to_din_rail(["U1", "K1"], rail_id="r2", sheet_id=panel.id)
    assert res_snap["aligned"] == ["K1"]
    assert res_snap["skipped"] == ["U1"]
    assert (panel.component("U1").x, panel.component("U1").y) == orig_pos["U1"]
    assert panel.component("U1").clip_offset_mm is None
    assert panel.component("K1").y == pytest.approx(220.0 - clip_offset(s.catalog.get("iec.contactors.ac3_9a"), panel.component("K1")), abs=0.05)

    # GUI enablement: selecting only U1 (alone or with r2) disables both actions.
    win = MainWindow(s)
    try:
        win.session.set_active_sheet(panel.id)
        win.canvas.reload()
        app.processEvents()
        center_act, snap_act = _layout_menu_actions(win)
        u1_item = _scene_item_for_ref(win, "U1")
        r2_item = _scene_rail_for_id(win, "r2")

        win.canvas.scene.clearSelection()
        u1_item.setSelected(True)
        app.processEvents()
        assert win.canvas.can_align_to_din_rail() is False
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False

        r2_item.setSelected(True)
        app.processEvents()
        assert win.canvas.can_align_to_din_rail() is False
        assert center_act.isEnabled() is False
        assert snap_act.isEnabled() is False

        # Mixed selection (U1 + K1) enables alignment and counts U1 in status bar skipped count.
        k1_item = _scene_item_for_ref(win, "K1")
        win.canvas.scene.clearSelection()
        u1_item.setSelected(True)
        k1_item.setSelected(True)
        r2_item.setSelected(True)
        app.processEvents()
        assert win.canvas.can_align_to_din_rail() is True
        center_act.trigger()
        app.processEvents()
        assert "1" in win.statusBar().currentMessage()
        assert "1 skipped" in win.statusBar().currentMessage()
        assert win.session.sheet(panel.id).component("U1").clip_offset_mm is None
        assert (
            win.session.sheet(panel.id).component("U1").x,
            win.session.sheet(panel.id).component("U1").y,
        ) == orig_pos["U1"]
    finally:
        win.close()


def test_set_clip_offset_height_cap_zero_and_save_reload(tmp_path: Path) -> None:
    """set_clip_offset caps at device true height, accepts 0.0 and height, and preserves 0.0 on reload."""

    s, panel_id = _panel_session_with_devices()
    panel = s.sheet(panel_id)
    # Add a scaled DIN device (true height 80 mm, visual scale 0.5 -> drawn height 40 mm).
    k2 = Component(
        id="K2",
        library_id="iec.contactors.ac3_9a",
        x=110.0,
        y=75.0,
        scale=0.5,
        properties={"width_mm": 45.0, "height_mm": 80.0, "depth_mm": 85.0, "din_rail": True, "mount": "din_rail"},
    )
    panel.components.append(k2)
    undo_before = list(s.undo_command_names())

    # Rejecting a value larger than the 80 mm body height raises ValueError naming the limit,
    # leaves the component unchanged, and pushes no undo step.
    for too_large in (500.0, 80.01, "81 mm"):
        with pytest.raises(ValueError, match="80"):
            s.set_clip_offset("K1", too_large, sheet_id=panel_id)
        assert panel.component("K1").clip_offset_mm is None
        assert s.undo_command_names() == undo_before

    # Scaled device uses true body height (80 mm), not drawn height (40 mm).
    s.set_clip_offset("K2", 80.0, sheet_id=panel_id)
    assert panel.component("K2").clip_offset_mm == pytest.approx(80.0)
    assert clip_offset(s.catalog.get("iec.contactors.ac3_9a"), panel.component("K2")) == pytest.approx(40.0)
    with pytest.raises(ValueError, match="80"):
        s.set_clip_offset("K2", 80.1, sheet_id=panel_id)
    assert panel.component("K2").clip_offset_mm == pytest.approx(80.0)

    # Boundary values: equal to height and exact 0.0 (non-falsy).
    s.set_clip_offset("K1", 80.0, sheet_id=panel_id)
    assert panel.component("K1").clip_offset_mm == pytest.approx(80.0)

    s.set_clip_offset("K1", 0.0, sheet_id=panel_id)
    k1 = panel.component("K1")
    dev_k1 = s.catalog.get(k1.library_id)
    assert k1.clip_offset_mm == 0.0
    assert k1.clip_offset_mm is not None
    assert resolved_clip_offset_mm(dev_k1, k1) == 0.0
    assert clip_offset(dev_k1, k1) == 0.0

    # Save and reload preserves 0.0 as an explicit non-falsy value (not None / default 15 mm).
    dest = tmp_path / "clip_zero.pcad.yaml"
    s.save(dest)
    yaml_text = dest.read_text(encoding="utf-8")
    assert "clip_offset_mm: 0.0" in yaml_text
    reopened = Session.open(dest)
    reopened_k1 = reopened.sheet(panel_id).component("K1")
    assert reopened_k1.clip_offset_mm == 0.0
    assert reopened_k1.clip_offset_mm is not None
    assert clip_offset(reopened.catalog.get(reopened_k1.library_id), reopened_k1) == 0.0

    # Clearing still returns to None.
    reopened.set_clip_offset("K1", None, sheet_id=panel_id)
    assert reopened.sheet(panel_id).component("K1").clip_offset_mm is None

    # Legacy project YAML with an out-of-range clip_offset_mm still loads without failing.
    legacy_path = tmp_path / "legacy_large_clip.pcad.yaml"
    legacy_path.write_text(yaml_text.replace("clip_offset_mm: 0.0", "clip_offset_mm: 250.0", 1), encoding="utf-8")
    legacy_proj = load_project(legacy_path)
    assert legacy_proj.sheet(panel_id).component("K1").clip_offset_mm == pytest.approx(250.0)


def test_inspector_invalid_clip_offset_resets_to_properties_and_reports_status() -> None:
    """Invalid Inspector clip-offset input restores properties-stored offset and emits status message."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    k1 = s.sheet(panel_id).component("K1")
    k1.clip_offset_mm = None
    k1.properties["clip_offset_mm"] = 24.5

    q1 = s.sheet(panel_id).component("Q1")
    q1.clip_offset_mm = None
    q1.properties["clip_offset"] = 19.0

    win = MainWindow(s)
    emitted: list[str] = []
    win.props.status_message.connect(emitted.append)
    try:
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()

        win.props.show_component(win.session, "K1")
        edit = win.props.findChild(QLineEdit, "clipOffsetEdit")
        reset_btn = win.props.findChild(QPushButton, "clipOffsetReset")
        assert edit is not None and reset_btn is not None
        assert edit.text() == "24.5"
        assert reset_btn.isEnabled() is True

        for bad in ("not-a-number", "-5", "nan", "inf", "500"):
            emitted.clear()
            win.statusBar().clearMessage()
            undo_before = len(win.session.undo_command_names())

            edit.setText(bad)
            edit.editingFinished.emit()
            app.processEvents()

            assert edit.text() == "24.5", f"input {bad!r} wiped field to {edit.text()!r}"
            assert reset_btn.isEnabled() is True
            live_k1 = win.session.sheet(panel_id).component("K1")
            assert live_k1.clip_offset_mm is None
            assert live_k1.properties["clip_offset_mm"] == pytest.approx(24.5)
            assert len(win.session.undo_command_names()) == undo_before
            assert len(emitted) == 1, f"expected status_message for {bad!r}"
            assert "80" in emitted[0]
            assert win.statusBar().currentMessage() == emitted[0]

        # Also verify fallback to legacy comp.properties["clip_offset"] alias.
        win.props.show_component(win.session, "Q1")
        edit_q = win.props.findChild(QLineEdit, "clipOffsetEdit")
        assert edit_q is not None and edit_q.text() == "19"
        emitted.clear()
        edit_q.setText("999")
        edit_q.editingFinished.emit()
        app.processEvents()
        assert edit_q.text() == "19"
        assert win.session.sheet(panel_id).component("Q1").clip_offset_mm is None
        assert win.session.sheet(panel_id).component("Q1").properties["clip_offset"] == pytest.approx(19.0)
        assert len(emitted) == 1 and win.statusBar().currentMessage() == emitted[0]
    finally:
        win.close()


def test_rail_right_click_preserves_selection_on_dismiss_and_targets_rail_on_action() -> None:
    """Right-clicking an unselected rail does not alter selection on dismiss, yet targets it on action."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    win = MainWindow(s)
    try:
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()

        k1_item = _scene_item_for_ref(win, "K1")
        q1_item = _scene_item_for_ref(win, "Q1")
        r1_item = _scene_rail_for_id(win, "r1")
        r2_item = _scene_rail_for_id(win, "r2")
        r1 = win.session.sheet(panel_id).rail("r1")
        r2 = win.session.sheet(panel_id).rail("r2")

        orig_k1_y = win.session.sheet(panel_id).component("K1").y
        orig_q1_y = win.session.sheet(panel_id).component("Q1").y

        # Multi-select K1 and Q1; neither rail is selected.
        win.canvas.scene.clearSelection()
        k1_item.setSelected(True)
        q1_item.setSelected(True)
        app.processEvents()
        assert r1_item.isSelected() is False
        assert r2_item.isSelected() is False

        # Open context menu on unselected rail r2 and dismiss without triggering an action.
        dismiss_menu = QMenu()
        win.canvas.fill_context_menu(dismiss_menu, _view_center_of(win, r2_item))
        dismiss_acts = {a.text(): a for a in dismiss_menu.actions() if not a.isSeparator()}
        assert dismiss_menu.property("din_rail_id") == "r2"
        assert dismiss_acts["Center on DIN Rail"].data() == "r2"
        assert dismiss_acts["Snap to DIN Rail"].data() == "r2"
        assert dismiss_acts["Center on DIN Rail"].isEnabled() is True
        assert dismiss_acts["Snap to DIN Rail"].isEnabled() is True
        dismiss_menu.close()
        app.processEvents()

        # Selection and positions are completely unchanged after dismissing the menu.
        refs_after, rails_after = win.canvas.selected_din_align_selection()
        assert set(refs_after) == {"K1", "Q1"}
        assert rails_after == []
        assert r2_item.isSelected() is False
        assert win.session.sheet(panel_id).component("K1").y == pytest.approx(orig_k1_y)
        assert win.session.sheet(panel_id).component("Q1").y == pytest.approx(orig_q1_y)

        # Open context menu on unselected rail r2 and run Center on DIN Rail -> targets r2!
        run_menu = QMenu()
        win.canvas.fill_context_menu(run_menu, _view_center_of(win, r2_item))
        run_acts = {a.text(): a for a in run_menu.actions() if not a.isSeparator()}
        run_acts["Center on DIN Rail"].trigger()
        app.processEvents()

        assert win.session.sheet(panel_id).component("K1").y == pytest.approx(r2.y - 40.0, abs=0.05)
        assert win.session.sheet(panel_id).component("Q1").y == pytest.approx(r2.y - 40.0, abs=0.05)
        # Multi-selection of K1 and Q1 stays intact; r2 stays unselected.
        refs_post, rails_post = win.canvas.selected_din_align_selection()
        assert set(refs_post) == {"K1", "Q1"}
        assert rails_post == []

        # Snap to DIN Rail from unselected rail r1 menu targets r1 with custom clip offset.
        win.session.set_clip_offset("Q1", 22.0, sheet_id=panel_id)
        win.canvas.reload()
        app.processEvents()
        q1_item = _scene_item_for_ref(win, "Q1")
        r1_item = _scene_rail_for_id(win, "r1")
        win.canvas.scene.clearSelection()
        q1_item.setSelected(True)
        app.processEvents()

        snap_menu = QMenu()
        win.canvas.fill_context_menu(snap_menu, _view_center_of(win, r1_item))
        snap_acts = {a.text(): a for a in snap_menu.actions() if not a.isSeparator()}
        assert snap_acts["Snap to DIN Rail"].data() == "r1"
        snap_acts["Snap to DIN Rail"].trigger()
        app.processEvents()
        assert win.session.sheet(panel_id).component("Q1").y == pytest.approx(r1.y - 22.0, abs=0.05)
        assert win.canvas.selected_din_align_selection() == (["Q1"], [])

        # Existing behavior preserved when the rail was already selected.
        q1_item = _scene_item_for_ref(win, "Q1")
        r2_item = _scene_rail_for_id(win, "r2")
        win.canvas.scene.clearSelection()
        q1_item.setSelected(True)
        r2_item.setSelected(True)
        app.processEvents()
        sel_menu = QMenu()
        win.canvas.fill_context_menu(sel_menu, _view_center_of(win, r2_item))
        sel_menu.close()
        app.processEvents()
        assert win.canvas.selected_din_align_selection() == (["Q1"], ["r2"])
    finally:
        win.close()


def test_din_rail_command_state_fallback_on_missing_or_empty_sheet() -> None:
    """_refresh_command_state disables DIN rail actions cleanly when Session.sheet raises KeyError or ValueError."""

    app = _qt_app()
    s, panel_id = _panel_session_with_devices()
    win = MainWindow(s)
    try:
        win.session.set_active_sheet(panel_id)
        win.canvas.reload()
        app.processEvents()
        center_act, snap_act = _layout_menu_actions(win)

        # Missing active_sheet_id -> Project.sheet raises KeyError.
        saved_id = win.session.active_sheet_id
        saved_sheets = list(win.session.project.sheets)
        try:
            win.session.active_sheet_id = "nonexistent-sheet"
            win._refresh_command_state()
            for act in (center_act, snap_act):
                assert act.isEnabled() is False
                assert "panel layout sheet" in str(act.toolTip()).lower()

            # Empty sheets list -> Project.default_sheet raises ValueError.
            win.session.active_sheet_id = ""
            win.session.project.sheets = []
            win._refresh_command_state()
            for act in (center_act, snap_act):
                assert act.isEnabled() is False
                assert "panel layout sheet" in str(act.toolTip()).lower()
        finally:
            win.session.project.sheets = saved_sheets
            win.session.active_sheet_id = saved_id
    finally:
        win.close()
