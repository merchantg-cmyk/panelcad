"""Unit, offscreen Qt GUI, and CLI tests for altered-reality Focus Views."""

from __future__ import annotations

import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QTableWidget
from typer.testing import CliRunner

from panelcad.api.session import Session
from panelcad.cli.main import app
from panelcad.core.focus_view import (
    FOCUS_MODE_ORDER,
    FOCUS_MODE_SPECS,
    UNKNOWN_TEXT,
    FocusMode,
    build_focus_plan,
    expand_device_tags,
    normalize_focus_mode,
    parent_device_tag,
)
from panelcad.core.layout import backplate_sheet_bounds
from panelcad.core.troubleshoot import prose_violations
from panelcad.core.xref_index import QueryError
from panelcad.examples.dol import build_dol
from panelcad.gui.canvas_items import FaultCalloutItem, TraceHalo
from panelcad.gui.main_window import MainWindow

ROOT = Path(__file__).resolve().parents[1]
SEAL = ROOT / "examples" / "xref_nema_seal_in.pcad.yaml"
runner = CliRunner()


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_focus_mode_specs_and_parent_tag() -> None:
    assert len(FOCUS_MODE_ORDER) == 4
    assert normalize_focus_mode("normal") is FocusMode.NORMAL
    assert normalize_focus_mode("Dim Others") is FocusMode.DIM_OTHERS
    assert normalize_focus_mode("isolate-circuit") is FocusMode.ISOLATE_CIRCUIT
    assert normalize_focus_mode("fault_path") is FocusMode.FAULT_PATH
    with pytest.raises(ValueError):
        normalize_focus_mode("bogus_mode")

    assert FOCUS_MODE_SPECS[FocusMode.NORMAL].non_focus_opacity == 1.0
    assert 0.05 < FOCUS_MODE_SPECS[FocusMode.DIM_OTHERS].non_focus_opacity < 0.4
    assert FOCUS_MODE_SPECS[FocusMode.ISOLATE_CIRCUIT].non_focus_opacity < FOCUS_MODE_SPECS[FocusMode.DIM_OTHERS].non_focus_opacity
    assert parent_device_tag("K1-13") == "K1"
    assert parent_device_tag("F1.95") == "F1"
    assert parent_device_tag("M1") == "M1"
    assert "K1" in expand_device_tags(["K1-13"])


def test_build_focus_plan_real_connectivity_and_no_banned_words() -> None:
    session = Session.open(SEAL)
    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="component",
        target="M1",
        symptom="motor_wont_start",
        mode=FocusMode.FAULT_PATH,
    )
    assert plan["mode"] == "fault_path"
    assert "M1" in plan["devices"]
    assert len(plan["wires"]) >= 1
    diag = plan["diagnosis"]
    assert diag["normal_logic"]
    assert diag["symptom"] == "motor_wont_start"
    assert diag["likely_fault"]
    assert len(diag["test_points"]) >= 1
    assert prose_violations(diag) == []
    # Unknown expected readings must use "?", never a guessed voltage.
    for tp in diag["test_points"]:
        assert tp["expected"]
        assert "guess" not in tp["expected"].lower()


def test_gui_focus_modes_dim_isolate_fault_and_inspector_logic() -> None:
    _app()
    session = Session.open(SEAL)
    window = MainWindow(session)
    try:
        window.resize(1400, 900)
        window.show()
        _app().processEvents()

        window.set_mode("troubleshoot")
        _app().processEvents()
        panel = window.troubleshoot_panel
        combo = panel.findChild(QComboBox, "troubleshootFocusMode")
        assert combo is not None
        assert combo.count() == 4
        assert panel.focus_mode() == "normal"

        # Trace a component with real connected wires
        payload = panel.trace_item("component", "M1", sheet_id=session.active_sheet_id, jump=False)
        assert payload is not None
        _app().processEvents()

        # Check Circuit Logic & What Went Wrong section is populated
        normal_lbl = panel.findChild(QLabel, "troubleshootNormalLogic")
        fault_lbl = panel.findChild(QLabel, "troubleshootLikelyFault")
        tp_tbl = panel.findChild(QTableWidget, "troubleshootTestPointsTable")
        assert normal_lbl is not None and len(normal_lbl.text()) > 5
        assert fault_lbl is not None and len(fault_lbl.text()) > 0
        assert tp_tbl is not None and tp_tbl.rowCount() >= 1

        # Normal mode keeps every opacity at 1.0
        op_normal = window.canvas.item_opacities()
        assert op_normal
        assert all(abs(val - 1.0) < 1e-6 for val in op_normal.values())

        # Dim Others dims non-focused items while keeping focused items at 1.0
        panel.set_focus_mode("dim_others")
        _app().processEvents()
        op_dim = window.canvas.item_opacities()
        assert op_dim.get("M1") == 1.0
        dimmed = [v for v in op_dim.values() if v < 0.99]
        if len(op_dim) > len(payload["devices"]) + len(payload["wire_ids"]):
            assert dimmed and all(v <= 0.25 for v in dimmed)

        # Isolate Circuit hides non-focused items more strongly than Dim Others
        panel.set_focus_mode("isolate_circuit")
        _app().processEvents()
        op_iso = window.canvas.item_opacities()
        assert op_iso.get("M1") == 1.0
        for k, v in op_iso.items():
            if v < 0.99:
                assert v <= 0.08

        # Fault Path creates fault halos and a FaultCalloutItem
        panel.set_focus_mode("fault_path")
        _app().processEvents()
        fault_halos = [
            it for it in window.canvas._items if isinstance(it, TraceHalo) and it.role == "fault"
        ]
        callouts = [it for it in window.canvas._items if isinstance(it, FaultCalloutItem)]
        assert fault_halos or callouts

        # Leaving Troubleshoot mode restores all opacities to 1.0
        window.set_mode("build")
        _app().processEvents()
        op_build = window.canvas.item_opacities()
        assert all(abs(val - 1.0) < 1e-6 for val in op_build.values())
    finally:
        window.close()


def test_cli_focus_view_schematic_layout_and_errors(tmp_path: Path) -> None:
    _app()
    proj = tmp_path / "dol.pcad.yaml"
    session = build_dol()
    session.save(proj)

    # Schematic focus view
    out_sch = tmp_path / "focus_sch.png"
    res = runner.invoke(
        app,
        [
            "focus-view",
            str(proj),
            "--device",
            "K1",
            "--fault",
            "motor_wont_start",
            "--mode",
            "fault_path",
            "--sheet",
            "power",
            "--out",
            str(out_sch),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["ok"] is True
    assert data["mode"] == "fault_path"
    assert data["background"] == "schematic"
    assert data["sheet"] == "power"
    assert "K1" in data["focused_devices"]
    assert "diagnosis" in data
    assert out_sch.is_file() and out_sch.stat().st_size > 5000

    # Panel layout focus view
    out_lay = tmp_path / "focus_layout.png"
    res_lay = runner.invoke(
        app,
        [
            "focus-view",
            str(proj),
            "--device",
            "K1",
            "--mode",
            "dim_others",
            "--sheet",
            "enclosure",
            "--out",
            str(out_lay),
            "--json",
        ],
    )
    assert res_lay.exit_code == 0, res_lay.output
    d_lay = json.loads(res_lay.output)
    assert d_lay["ok"] is True
    assert d_lay["background"] == "panel_layout"
    assert out_lay.is_file() and out_lay.stat().st_size > 5000

    # Bad arguments -> exit 2
    bad = runner.invoke(app, ["focus-view", str(proj), "--out", str(tmp_path / "x.png")])
    assert bad.exit_code == 2

    bad_mode = runner.invoke(
        app,
        ["focus-view", str(proj), "--device", "K1", "--mode", "nope", "--out", str(tmp_path / "x.png")],
    )
    assert bad_mode.exit_code == 2

    # Missing device -> exit 1
    miss = runner.invoke(
        app,
        ["focus-view", str(proj), "--device", "NO_SUCH_TAG", "--out", str(tmp_path / "x.png"), "--json"],
    )
    assert miss.exit_code == 1


def test_cli_focus_view_photo_overlay_registered(tmp_path: Path) -> None:
    _app()
    proj = tmp_path / "dol.pcad.yaml"
    session = build_dol()
    session.save(proj)

    enc_sheet = session.project.sheet("enclosure")
    enc = enc_sheet.enclosure
    assert enc is not None
    scale = float(enc.draw_scale or 1.0)
    bp_l, bp_t, bp_r, bp_b = backplate_sheet_bounds(enc)
    plate_w = (bp_r - bp_l) / scale
    plate_h = (bp_b - bp_t) / scale

    ppm = 2.5
    pad = 80
    img_w = int(round(plate_w * ppm)) + pad * 2
    img_h = int(round(plate_h * ppm)) + pad * 2
    photo = np.full((img_h, img_w, 3), 195, dtype=np.uint8)
    cv2.rectangle(photo, (pad, pad), (pad + int(round(plate_w * ppm)), pad + int(round(plate_h * ppm))), (220, 220, 222), -1)

    inset = 21.46
    r_px = max(6, int(round((19.05 / 2.0) * ppm)))
    corners = {
        "TL": (pad + inset * ppm, pad + inset * ppm),
        "TR": (pad + (plate_w - inset) * ppm, pad + inset * ppm),
        "BR": (pad + (plate_w - inset) * ppm, pad + (plate_h - inset) * ppm),
        "BL": (pad + inset * ppm, pad + (plate_h - inset) * ppm),
    }
    for cx, cy in corners.values():
        cv2.circle(photo, (int(round(cx)), int(round(cy))), r_px, (35, 35, 35), -1)

    photo_path = tmp_path / "plate.png"
    assert cv2.imwrite(str(photo_path), photo)
    taps = [
        {"corner": k, "kind": "hole", "x_px": float(x), "y_px": float(y)}
        for k, (x, y) in corners.items()
    ]
    taps_path = tmp_path / "taps.json"
    taps_path.write_text(json.dumps(taps), encoding="utf-8")

    out_png = tmp_path / "focus_photo.png"
    res = runner.invoke(
        app,
        [
            "focus-view",
            str(proj),
            "--device",
            "K1",
            "--fault",
            "motor_wont_start",
            "--mode",
            "fault_path",
            "--photo",
            str(photo_path),
            "--taps",
            str(taps_path),
            "--out",
            str(out_png),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["ok"] is True
    assert data["background"] == "photo_overlay"
    assert data["registration"]["ok"] is True
    assert out_png.is_file() and out_png.stat().st_size > 5000
    assert UNKNOWN_TEXT == "?"


def test_build_focus_plan_unknown_device_raises() -> None:
    session = Session.open(SEAL)
    with pytest.raises(QueryError):
        build_focus_plan(session.project, session.catalog, kind="component", target="NO_SUCH_XYZ")


def test_test_points_table_fits_without_horizontal_scrollbar() -> None:
    _app()
    session = Session.open(SEAL)
    window = MainWindow(session)
    try:
        window.resize(1400, 900)
        window.show()
        _app().processEvents()
        window.set_mode("troubleshoot")
        _app().processEvents()
        panel = window.troubleshoot_panel
        panel.trace_item("component", "M1", sheet_id=session.active_sheet_id, jump=False)
        _app().processEvents()
        tbl = panel.findChild(QTableWidget, "troubleshootTestPointsTable")
        assert tbl is not None
        assert tbl.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert tbl.wordWrap() is True
        total_w = sum(tbl.columnWidth(c) for c in range(tbl.columnCount()))
        assert total_w <= tbl.viewport().width() + 2
    finally:
        window.close()


def test_fault_callout_item_avoids_anchor_and_obstacles() -> None:
    _app()
    anchor = QRectF(100.0, 100.0, 28.0, 28.0)
    obstacles = [
        QRectF(100.0, 60.0, 30.0, 30.0),   # N
        QRectF(100.0, 138.0, 30.0, 30.0),  # S
    ]
    item = FaultCalloutItem(
        anchor,
        "FAULT PATH: Motor won't start — Check K1",
        scene_rect=QRectF(0.0, 0.0, 420.0, 297.0),
        avoid_rects=obstacles,
    )
    box = item.callout_rect()
    assert not box.intersects(anchor)
    for obs in obstacles:
        assert not box.intersects(obs)


def test_build_focus_plan_wire_104_includes_complete_coil_and_return_path() -> None:
    ex01 = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
    session = Session.open(ex01)
    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="wire_number",
        target="104",
        sheet_id="control",
        symptom="motor_wont_start",
        mode=FocusMode.FAULT_PATH,
    )
    ctrl_sheet = session.project.sheet("control")
    wire_by_id = {w.id: w for w in ctrl_sheet.wires}
    matched_wires = [wire_by_id[wid] for wid in plan["wire_ids"] if wid in wire_by_id]
    assert "K1" in plan["schematic_devices"]
    assert "X2-2" in plan["schematic_devices"]
    assert any(w.number == "105" for w in matched_wires), "missing K1 coil feed wire 105"
    assert any(
        ("K1" in w.frm and "X2-2" in w.to) or ("X2-2" in w.frm and "K1" in w.to)
        for w in matched_wires
    ), "missing K1 return wire to X2-2"
    assert "K1" in plan["banner_title"]


def test_pick_entry_duct_avoids_far_bottom_perimeter_duct() -> None:
    from panelcad.core.panel_wiring import PinLanding, _DuctChannel, _pick_entry_duct

    h_ducts = [
        _DuctChannel(id="wt-top", orientation="h", coord=20.0, span_min=0.0, span_max=200.0, width_mm=16.0),
        _DuctChannel(id="wt-bot", orientation="h", coord=260.0, span_min=0.0, span_max=200.0, width_mm=16.0),
    ]
    bottom_pin = PinLanding(ref="K1", pin="T1", x=60.0, y=58.0, z_mm=10.0, side="bottom")
    picked = _pick_entry_duct(bottom_pin, h_ducts)
    assert picked.id == "wt-top"
