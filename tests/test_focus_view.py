"""Unit, offscreen Qt GUI, and CLI tests for altered-reality Focus Views."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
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
        assert dimmed, "expected fixture to have non-focused dimmed items"
        assert all(v <= 0.25 for v in dimmed)

        # Isolate Circuit hides non-focused items more strongly than Dim Others
        panel.set_focus_mode("isolate_circuit")
        _app().processEvents()
        op_iso = window.canvas.item_opacities()
        assert op_iso.get("M1") == 1.0
        isolated = [v for v in op_iso.values() if v < 0.99]
        assert isolated, "expected fixture to have non-focused isolated items"
        assert all(v <= 0.08 for v in isolated)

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


def _expected_transformed_symbol_rect(comp, dev) -> QRectF:
    from panelcad.core.geometry import rotate_point
    from panelcad.core.pin_geometry import pin_world
    from panelcad.core.primitives import Primitive, arc_polyline

    s = comp.visual_scale()
    rot = int(comp.rotation or 0)
    mirror = bool(comp.mirror)

    def xf(lx: float, ly: float) -> tuple[float, float]:
        rx, ry = rotate_point(lx * s, ly * s, rot)
        if mirror:
            rx = -rx
        return (comp.x + rx, comp.y + ry)

    xs: list[float] = []
    ys: list[float] = []
    for raw in dev.primitives:
        prim = raw if isinstance(raw, Primitive) else Primitive.model_validate(raw)
        if prim.type == "rect":
            for lx, ly in (
                (prim.x, prim.y),
                (prim.x + prim.w, prim.y),
                (prim.x + prim.w, prim.y + prim.h),
                (prim.x, prim.y + prim.h),
            ):
                px, py = xf(lx, ly)
                xs.append(px)
                ys.append(py)
        elif prim.type == "line":
            for lx, ly in ((prim.x, prim.y), (prim.x2, prim.y2)):
                px, py = xf(lx, ly)
                xs.append(px)
                ys.append(py)
        elif prim.type == "circle":
            cx, cy = xf(prim.x, prim.y)
            r = abs(float(prim.r)) * s
            xs.extend((cx - r, cx + r))
            ys.extend((cy - r, cy + r))
        elif prim.type == "arc":
            for lx, ly in arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep):
                px, py = xf(lx, ly)
                xs.append(px)
                ys.append(py)
        elif prim.type == "polyline":
            for lx, ly in prim.points or []:
                px, py = xf(lx, ly)
                xs.append(px)
                ys.append(py)
    for pin in dev.pins:
        px, py = pin_world(comp, pin)
        xs.append(px)
        ys.append(py)
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def test_focus_view_rotated_and_mirrored_bounds_and_m1_pill() -> None:
    from panelcad.core.models import Component
    from panelcad.core.pin_geometry import pin_world
    from panelcad.gui.canvas_items import ComponentItem, device_drawn_scene_bounds
    from panelcad.render.focus_view import (
        _component_ref_label_rect,
        _component_sheet_rect,
        _make_font,
        _place_sheet_focus_pills,
    )
    from panelcad.render.titleblock import title_block_rect

    _app()

    # 1. 01_dol_motor_starter power sheet: 270-degree rotated breakers FU1/FU2/FU3
    ex01 = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
    s1 = Session.open(ex01)
    power1 = s1.project.sheet("power")
    for ref in ("FU1", "FU2", "FU3"):
        comp = power1.component(ref)
        assert comp.rotation == 270
        dev = s1.catalog.get(comp.library_id)
        rect = _component_sheet_rect(power1, s1.catalog, comp)
        halo = rect.adjusted(-2.4, -2.4, 2.4, 2.4)
        expected = _expected_transformed_symbol_rect(comp, dev)
        canvas_bounds = device_drawn_scene_bounds(ComponentItem(comp, dev))

        assert rect.width() > rect.height(), f"{ref} rect must be wider than tall: {rect}"
        assert halo.width() > halo.height(), f"{ref} halo must be wider than tall: {halo}"
        assert canvas_bounds.width() > canvas_bounds.height()
        assert abs(rect.left() - expected.left()) < 0.5
        assert abs(rect.top() - expected.top()) < 0.5
        assert abs(rect.right() - expected.right()) < 0.5
        assert abs(rect.bottom() - expected.bottom()) < 0.5
        # Focus rect must enclose all rotated pins and align tightly with canvas drawn symbol.
        for pin in dev.pins:
            px, py = pin_world(comp, pin)
            assert rect.left() - 1e-6 <= px <= rect.right() + 1e-6
            assert rect.top() - 1e-6 <= py <= rect.bottom() + 1e-6
        assert canvas_bounds.intersects(rect)
        assert abs(rect.center().y() - canvas_bounds.center().y()) < 3.0

    # Verify all rotation + mirror combinations match scale -> rotate -> mirror.
    breaker_dev = s1.catalog.get("iec.breakers.mcb_1p_16a")
    for rot in (0, 90, 180, 270):
        for mirror in (False, True):
            probe = Component(
                id="Q_PROBE",
                library_id="iec.breakers.mcb_1p_16a",
                x=150.0,
                y=120.0,
                rotation=rot,
                mirror=mirror,
            )
            rect = _component_sheet_rect(power1, s1.catalog, probe)
            expected = _expected_transformed_symbol_rect(probe, breaker_dev)
            assert abs(rect.left() - expected.left()) < 0.5
            assert abs(rect.top() - expected.top()) < 0.5
            assert abs(rect.right() - expected.right()) < 0.5
            assert abs(rect.bottom() - expected.bottom()) < 0.5

    # 2. 02_vfd_plc_conveyor_panel power sheet: 270-degree rotated motor M1
    ex02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
    s2 = Session.open(ex02)
    power2 = s2.project.sheet("power")
    m1 = power2.component("M1")
    assert m1.rotation == 270
    m1_dev = s2.catalog.get(m1.library_id)
    m1_rect = _component_sheet_rect(power2, s2.catalog, m1)
    m1_halo = m1_rect.adjusted(-1.8, -1.8, 1.8, 1.8)
    m1_expected = _expected_transformed_symbol_rect(m1, m1_dev)
    m1_canvas = device_drawn_scene_bounds(ComponentItem(m1, m1_dev))
    tb_x, tb_y, tb_w, tb_h = title_block_rect(power2)

    assert m1_rect.width() > m1_rect.height(), f"M1 rect must be wider than tall: {m1_rect}"
    assert m1_halo.width() > m1_halo.height(), f"M1 halo must be wider than tall: {m1_halo}"
    assert m1_canvas.width() > m1_canvas.height()
    assert abs(m1_rect.left() - m1_expected.left()) < 0.5
    assert abs(m1_rect.top() - m1_expected.top()) < 0.5
    assert abs(m1_rect.right() - m1_expected.right()) < 0.5
    assert abs(m1_rect.bottom() - m1_expected.bottom()) < 0.5
    assert m1_halo.bottom() < tb_y, f"M1 halo {m1_halo} crosses title block top y={tb_y}"

    # Verify M1 FOCUS pill avoids the motor circle, halo, M1 ref label, and title block.
    plan2 = build_focus_plan(
        s2.project,
        s2.catalog,
        kind="component",
        target="U1",
        sheet_id="power",
        symptom="vfd_faulted",
        mode=FocusMode.FAULT_PATH,
    )
    pw_mm, ph_mm = power2.page.dimensions()
    scale_px_mm = min(200.0 / 25.4, 2600.0 / pw_mm)
    sheet_w_px = int(round(pw_mm * scale_px_mm))
    sheet_h_px = int(round(ph_mm * scale_px_mm))
    devices_set = {t.casefold() for t in (plan2.get("schematic_devices") or plan2["devices"])}
    suspect_set = {t.casefold() for t in plan2["suspect_devices"]}
    focused_boxes_px: list[tuple[str, QRectF, bool]] = []
    for comp in power2.components:
        cid_cf = comp.id.casefold()
        is_fault = cid_cf in suspect_set
        if cid_cf not in devices_set and not is_fault:
            continue
        rmm = _component_sheet_rect(power2, s2.catalog, comp)
        pad = 2.4 if is_fault else 1.8
        hmm = rmm.adjusted(-pad, -pad, pad, pad)
        focused_boxes_px.append(
            (
                comp.id,
                QRectF(
                    hmm.left() * scale_px_mm,
                    hmm.top() * scale_px_mm,
                    hmm.width() * scale_px_mm,
                    hmm.height() * scale_px_mm,
                ),
                is_fault,
            )
        )
    pill_font = _make_font(max(13, int(round(sheet_w_px * 0.0082))), bold=True)
    placed = _place_sheet_focus_pills(
        power2,
        s2.catalog,
        focused_boxes_px,
        sheet_w_px=sheet_w_px,
        sheet_h_px=sheet_h_px,
        scale_px_mm=scale_px_mm,
        pill_font=pill_font,
    )
    m1_pills = [row for row in placed if row[0] == "M1"]
    assert len(m1_pills) == 1
    _tag, m1_halo_px, m1_pill_px, _is_fault, _lbl = m1_pills[0]
    m1_sym_px = QRectF(
        m1_rect.left() * scale_px_mm,
        m1_rect.top() * scale_px_mm,
        m1_rect.width() * scale_px_mm,
        m1_rect.height() * scale_px_mm,
    )
    m1_ref_mm = _component_ref_label_rect(s2.catalog, m1)
    assert m1_ref_mm is not None
    m1_ref_px = QRectF(
        m1_ref_mm.left() * scale_px_mm,
        m1_ref_mm.top() * scale_px_mm,
        m1_ref_mm.width() * scale_px_mm,
        m1_ref_mm.height() * scale_px_mm,
    )
    tb_px = QRectF(
        tb_x * scale_px_mm,
        tb_y * scale_px_mm,
        tb_w * scale_px_mm,
        tb_h * scale_px_mm,
    )
    assert not m1_pill_px.intersects(m1_sym_px), f"M1 pill {m1_pill_px} overlaps motor {m1_sym_px}"
    assert not m1_pill_px.intersects(m1_halo_px), f"M1 pill {m1_pill_px} overlaps halo {m1_halo_px}"
    assert not m1_pill_px.intersects(m1_ref_px), f"M1 pill {m1_pill_px} overlaps label {m1_ref_px}"
    assert not m1_pill_px.intersects(tb_px), f"M1 pill {m1_pill_px} overlaps title block {tb_px}"


def test_terminal_landing_dots_resolve_reconstructed_named_pins(tmp_path: Path) -> None:
    from panelcad.core.models import Component
    from panelcad.core.pin_geometry import pin_world, resolve_pin
    from panelcad.gui.canvas_items import TraceTerminalDot
    from panelcad.render.focus_view import _render_sheet_focus_view

    _app()
    session = Session.open(SEAL)
    sheet = session.sheet()
    comp = Component(
        id="ENV1",
        library_id="reconstruct.measured_envelope",
        x=120.0,
        y=80.0,
        properties={"reconstruct_named_pins": "24V,0V"},
    )
    sheet.components.append(comp)
    dev = session.catalog.get(comp.library_id)
    expected_x, expected_y = pin_world(comp, resolve_pin(dev, comp, "24V"))

    window = MainWindow(session)
    try:
        window.resize(1400, 900)
        window.show()
        _app().processEvents()
        window.canvas.highlight_trace(
            ["ENV1"],
            [],
            wire_ids=[],
            schematic_devices=["ENV1"],
            focus="ENV1",
            focus_mode="dim_others",
            endpoints=[
                {"sheet": sheet.id, "ref": "ENV1", "pin": "24V", "display": "ENV1:24V"},
                {"sheet": sheet.id, "ref": "ENV1", "pin": "NO_SUCH_PIN", "display": "ENV1:NO_SUCH_PIN"},
            ],
        )
        _app().processEvents()
        dots = [it for it in window.canvas._items if isinstance(it, TraceTerminalDot)]
        assert len(dots) == 1
        assert abs(dots[0]._x - expected_x) < 1e-6
        assert abs(dots[0]._y - expected_y) < 1e-6
    finally:
        window.close()

    # Headless focus renderer must also resolve the named pin and skip missing pins cleanly.
    plan = {
        "mode": "dim_others",
        "selected": "ENV1",
        "banner_title": "ENV1",
        "devices": ["ENV1"],
        "schematic_devices": ["ENV1"],
        "suspect_devices": [],
        "wires": [],
        "wire_ids": [],
        "suspect_wires": [],
        "endpoints": [
            {"sheet": sheet.id, "ref": "ENV1", "pin": "24V", "display": "ENV1:24V"},
            {"sheet": sheet.id, "ref": "ENV1", "pin": "NO_SUCH_PIN", "display": "ENV1:NO_SUCH_PIN"},
        ],
        "diagnosis": {},
    }
    img, w_px, h_px = _render_sheet_focus_view(
        session.project,
        session.catalog,
        sheet,
        plan,
        dpi=150,
        base_dir=tmp_path,
    )
    assert w_px > 0 and h_px > 0 and not img.isNull()


def test_example_02_twin_manifest_plc_scenario_has_real_checks() -> None:
    from panelcad.core.digital_twin import build_digital_twin_manifest

    ex02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
    session = Session.open(ex02)
    manifest = build_digital_twin_manifest(
        session.project,
        session.catalog,
        example_id="02_vfd_plc_conveyor_panel",
    )
    plc_scenarios = [
        row for row in manifest["fault_checklists"] if row["symptom"] == "plc_input_not_seen"
    ]
    assert len(plc_scenarios) == 1
    scen = plc_scenarios[0]
    assert scen["ref"] == "A2"
    assert len(scen["checks"]) >= 8
    assert scen["likely_fault"] != UNKNOWN_TEXT
    assert "A2" in scen["suspect_devices"]


class _BannerRecordingPainter:
    """Proxy around a real QPainter capturing badge and text draw calls."""

    def __init__(self, painter: QPainter) -> None:
        self._painter = painter
        self.badge_rects: list[QRectF] = []
        self.drawn_texts: list[tuple[str, QRectF, QFont, bool]] = []

    def drawRoundedRect(self, *args, **kwargs):
        if args and isinstance(args[0], QRectF):
            self.badge_rects.append(QRectF(args[0]))
        return self._painter.drawRoundedRect(*args, **kwargs)

    def drawText(self, *args, **kwargs):
        font = QFont(self._painter.font())
        fm = QFontMetricsF(font)
        if len(args) == 2 and isinstance(args[0], QPointF) and isinstance(args[1], str):
            pt, text = args
            br = fm.boundingRect(text)
            w = max(fm.horizontalAdvance(text), br.width(), br.right())
            rect = QRectF(pt.x(), pt.y() - fm.ascent(), w, fm.ascent() + fm.descent())
            self.drawn_texts.append((text, rect, font, False))
        elif len(args) == 3 and isinstance(args[0], QRectF) and isinstance(args[2], str):
            rect, _flags, text = args
            is_badge = any(rect == b for b in self.badge_rects)
            self.drawn_texts.append((text, QRectF(rect), font, is_badge))
        return self._painter.drawText(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._painter, name)


def _expected_banner_entries(
    plan: dict,
    *,
    sheet_label: str,
    background_label: str,
) -> list[str]:
    diag = dict(plan.get("diagnosis") or {})
    title = (
        f"{plan.get('banner_title') or plan.get('selected') or UNKNOWN_TEXT}"
        f"   |   {sheet_label}   |   {background_label}"
    )
    normal = f"Normal logic: {diag.get('normal_logic') or UNKNOWN_TEXT}"
    symptom_title = diag.get("symptom_title") or UNKNOWN_TEXT
    likely_fault = diag.get("likely_fault") or UNKNOWN_TEXT
    fault = f"What went wrong ({symptom_title}): {likely_fault}"

    tps = list(diag.get("test_points") or [])
    if tps:
        tp = tps[0]
        dev = tp.get("device") or UNKNOWN_TEXT
        term = tp.get("terminal") or ""
        wire = tp.get("wire") or ""
        loc = f"{dev}.{term}" if term and term != UNKNOWN_TEXT else dev
        if wire and wire != UNKNOWN_TEXT:
            loc = f"{loc} (wire {wire})"
        check = (
            f"First check [{tp.get('energized') or UNKNOWN_TEXT}]: {loc}  |  "
            f"Leads: {tp.get('meter_leads') or UNKNOWN_TEXT}  |  "
            f"Expected: {tp.get('expected') or UNKNOWN_TEXT}"
        )
    else:
        check = f"First check: {UNKNOWN_TEXT}"
    return [title, normal, fault, check]


def _assert_recorded_banner_clean(
    recorder: _BannerRecordingPainter,
    *,
    width_px: int,
    banner_h: int,
    expected_entries: list[str],
) -> list[tuple[str, QRectF, QFont]]:
    assert len(recorder.badge_rects) == 1
    badge = recorder.badge_rects[0]
    assert badge.left() >= 0.0
    assert badge.top() >= 0.0
    assert badge.right() <= width_px
    assert badge.bottom() <= banner_h

    body_lines = [
        (text, rect, font)
        for text, rect, font, is_badge in recorder.drawn_texts
        if not is_badge
    ]
    assert len(body_lines) >= len(expected_entries)

    # Full text of every entry must appear in order with no truncation or ellipsis.
    combined_norm = " ".join(" ".join(text for text, _r, _f in body_lines).split())
    search_pos = 0
    for entry in expected_entries:
        entry_norm = " ".join(entry.split())
        found_at = combined_norm.find(entry_norm, search_pos)
        assert found_at >= 0, (
            f"Banner text was truncated or missing.\n"
            f"Expected entry: {entry_norm!r}\n"
            f"Drawn combined: {combined_norm!r}"
        )
        search_pos = found_at + len(entry_norm)

    source_has_ellipsis = any(("…" in e or "..." in e) for e in expected_entries)
    left_xs = [rect.left() for _t, rect, _f in body_lines]
    assert max(left_xs) - min(left_xs) <= 1e-3, f"Inconsistent left alignment: {left_xs}"

    for text, rect, _font in body_lines:
        if not source_has_ellipsis:
            assert "…" not in text, f"Unexpected ellipsis truncation in line: {text!r}"
            assert "..." not in text, f"Unexpected ellipsis truncation in line: {text!r}"
        assert rect.left() >= 0.0, f"Line clipped on left: {rect} ({text!r})"
        assert rect.right() <= width_px - 6.0, (
            f"Line overflows available width {width_px}: right={rect.right():.1f} ({text!r})"
        )
        assert rect.top() >= 0.0, f"Line clipped on top: {rect} ({text!r})"
        assert rect.bottom() <= banner_h - 1.0, (
            f"Line overflows banner height {banner_h}: bottom={rect.bottom():.1f} ({text!r})"
        )
        assert not rect.intersects(badge), (
            f"Banner text {rect} overlaps mode badge {badge} ({text!r})"
        )

    for idx in range(len(body_lines) - 1):
        t_cur, r_cur, _ = body_lines[idx]
        t_nxt, r_nxt, _ = body_lines[idx + 1]
        assert not r_cur.intersects(r_nxt), (
            f"Banner lines overlap: {r_cur} ({t_cur!r}) vs {r_nxt} ({t_nxt!r})"
        )
        assert r_cur.bottom() <= r_nxt.top(), (
            f"Banner lines not strictly stacked: {r_cur} ({t_cur!r}) vs {r_nxt} ({t_nxt!r})"
        )

    return body_lines


def _render_sheet_capturing_banner(
    monkeypatch: pytest.MonkeyPatch,
    project,
    catalog,
    sheet,
    plan: dict,
    *,
    dpi: int,
    base_dir: Path,
):
    from panelcad.render import focus_view as fv

    orig_draw = fv._draw_diagnosis_banner
    captured: dict = {}

    def _spy(painter, width_px, banner_h, plan_arg, **kwargs):
        rec = _BannerRecordingPainter(painter)
        captured["recorder"] = rec
        captured["width_px"] = int(width_px)
        captured["banner_h"] = int(banner_h)
        captured["sheet_label"] = kwargs["sheet_label"]
        captured["background_label"] = kwargs["background_label"]
        return orig_draw(rec, width_px, banner_h, plan_arg, **kwargs)

    monkeypatch.setattr(fv, "_draw_diagnosis_banner", _spy)
    img, w_px, h_px = fv._render_sheet_focus_view(
        project,
        catalog,
        sheet,
        plan,
        dpi=dpi,
        base_dir=base_dir,
    )
    return img, w_px, h_px, captured


def test_diagnosis_banner_no_truncation_or_overlap_on_example_02_a2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _app()
    ex02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
    cases = [
        ("enclosure", FocusMode.DIM_OTHERS, 200, None),
        ("enclosure", FocusMode.FAULT_PATH, 200, None),
        ("io", FocusMode.FAULT_PATH, 200, None),
        ("enclosure", FocusMode.FAULT_PATH, 96, None),
        ("enclosure", FocusMode.ISOLATE_CIRCUIT, 96, ("A4", "portrait")),
    ]
    for sheet_id, mode, dpi, page_override in cases:
        session = Session.open(ex02)
        sheet = session.project.sheet(sheet_id)
        if page_override is not None:
            sheet.page.size, sheet.page.orientation = page_override
        plan = build_focus_plan(
            session.project,
            session.catalog,
            kind="component",
            target="A2",
            sheet_id=sheet_id,
            symptom="plc_input_not_seen",
            mode=mode,
        )
        img, w_px, h_px, cap = _render_sheet_capturing_banner(
            monkeypatch,
            session.project,
            session.catalog,
            sheet,
            plan,
            dpi=dpi,
            base_dir=tmp_path,
        )
        expected = _expected_banner_entries(
            plan,
            sheet_label=cap["sheet_label"],
            background_label=cap["background_label"],
        )
        _assert_recorded_banner_clean(
            cap["recorder"],
            width_px=cap["width_px"],
            banner_h=cap["banner_h"],
            expected_entries=expected,
        )

        # Verify sheet content starts cleanly below the real banner height (nothing covered).
        pw, ph = sheet.page.dimensions()
        scale = min(max(96, min(300, dpi)) / 25.4, 2600.0 / pw)
        sheet_h_px = max(480, int(round(ph * scale)))
        assert w_px == cap["width_px"]
        assert h_px == sheet_h_px + cap["banner_h"]
        border_px = QColor(img.pixel(w_px // 2, cap["banner_h"] - 1))
        sheet_top_px = QColor(img.pixel(w_px // 2, cap["banner_h"]))
        assert border_px.name() == "#334155"
        assert sheet_top_px.name() == "#ffffff"


def test_diagnosis_banner_long_title_and_checkpoint_at_narrow_widths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from panelcad.render import focus_view as fv

    _app()
    ex01 = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
    session = Session.open(ex01)

    # 1. Short banner stays compact on 4 single lines at standard width.
    power_sheet = session.project.sheet("power")
    short_plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="component",
        target="K1",
        sheet_id="power",
        symptom="motor_wont_start",
        mode=FocusMode.FAULT_PATH,
    )
    _img_s, _ws, _hs, cap_s = _render_sheet_capturing_banner(
        monkeypatch,
        session.project,
        session.catalog,
        power_sheet,
        short_plan,
        dpi=200,
        base_dir=tmp_path,
    )
    short_lines = _assert_recorded_banner_clean(
        cap_s["recorder"],
        width_px=cap_s["width_px"],
        banner_h=cap_s["banner_h"],
        expected_entries=_expected_banner_entries(
            short_plan,
            sheet_label=cap_s["sheet_label"],
            background_label=cap_s["background_label"],
        ),
    )
    assert cap_s["banner_h"] == 168
    assert len(short_lines) == 4

    # 2. Long title, normal logic, fault summary, and checkpoint at minimum sheet width (640px).
    long_plan = {
        "mode": "isolate_circuit",
        "selected": "Control Circuit K1 Main Contactor Enable Interlock Loop",
        "banner_title": "Control Circuit K1 Main Contactor Enable Interlock Loop (via Wire 104 and Safety Relay KS1)",
        "devices": ["K1"],
        "schematic_devices": ["K1"],
        "suspect_devices": ["K1"],
        "wires": ["104"],
        "wire_ids": [],
        "suspect_wires": ["104"],
        "endpoints": [],
        "diagnosis": {
            "normal_logic": (
                "Control path: X2-1 -> S0 -> KS1 -> S2 -> S1 -> K1-13 -> F1-95 -> K1 -> X2-2. "
                "Power path: Q1 -> K1 -> F1 -> M1. Supply voltage: 24 VDC control / 480 VAC power."
            ),
            "symptom": "motor_wont_start",
            "symptom_title": "Motor won't start after safety reset and start command",
            "likely_fault": (
                "Overload auxiliary contact F1-95 terminals 95 and 96 may be open, "
                "emergency stop chain S0 may be latched open, or contactor coil K1 terminals A1 and A2 "
                "may have lost 24 VDC return reference on terminal block X2-2."
            ),
            "test_points": [
                {
                    "order": 1,
                    "energized": "DE-ENERGIZED",
                    "device": "F1-95",
                    "terminal": "95-96",
                    "wire": "104-CTRL-INTERLOCK",
                    "meter_leads": "F1-95 terminal 95 to F1-95 terminal 96 across overload contact",
                    "expected": "continuity less than 1 ohm with overload reset",
                }
            ],
        },
    }
    narrow_sheet = session.project.sheet("control")
    narrow_sheet.page.size = "custom"
    narrow_sheet.page.width_mm = 160.0
    narrow_sheet.page.height_mm = 220.0
    img_n, w_n, h_n, cap_n = _render_sheet_capturing_banner(
        monkeypatch,
        session.project,
        session.catalog,
        narrow_sheet,
        long_plan,
        dpi=96,
        base_dir=tmp_path,
    )
    assert w_n == 640
    assert cap_n["banner_h"] > 124
    _assert_recorded_banner_clean(
        cap_n["recorder"],
        width_px=cap_n["width_px"],
        banner_h=cap_n["banner_h"],
        expected_entries=_expected_banner_entries(
            long_plan,
            sheet_label=cap_n["sheet_label"],
            background_label=cap_n["background_label"],
        ),
    )
    assert QColor(img_n.pixel(w_n // 2, cap_n["banner_h"])).name() == "#ffffff"

    # 3. Ultra-narrow photo overlay (480px wide) expands banner cleanly with zero overlap.
    enc_sheet = session.project.sheet("enclosure")
    photo_w, photo_h = 480, 360
    photo = np.full((photo_h, photo_w, 3), 210, dtype=np.uint8)
    photo_path = tmp_path / "narrow_plate.png"
    assert cv2.imwrite(str(photo_path), photo)
    homography_path = tmp_path / "homography.json"
    homography_path.write_text(
        json.dumps({"homography_mm_to_px": [[0.5, 0.0, 20.0], [0.0, 0.5, 20.0], [0.0, 0.0, 1.0]]}),
        encoding="utf-8",
    )

    orig_draw = fv._draw_diagnosis_banner
    photo_cap: dict = {}

    def _photo_spy(painter, width_px, banner_h, plan_arg, **kwargs):
        rec = _BannerRecordingPainter(painter)
        photo_cap["recorder"] = rec
        photo_cap["width_px"] = int(width_px)
        photo_cap["banner_h"] = int(banner_h)
        photo_cap["sheet_label"] = kwargs["sheet_label"]
        photo_cap["background_label"] = kwargs["background_label"]
        return orig_draw(rec, width_px, banner_h, plan_arg, **kwargs)

    monkeypatch.setattr(fv, "_draw_diagnosis_banner", _photo_spy)
    p_img, pw_px, ph_px, _reg = fv._render_photo_focus_view(
        session,
        enc_sheet,
        long_plan,
        photo_path=photo_path,
        taps_path=homography_path,
        lens_path=None,
        hole_inset_mm=21.46,
        hole_dia_mm=19.05,
    )
    assert pw_px == photo_w
    assert ph_px == photo_h + photo_cap["banner_h"]
    assert not p_img.isNull()
    _assert_recorded_banner_clean(
        photo_cap["recorder"],
        width_px=photo_cap["width_px"],
        banner_h=photo_cap["banner_h"],
        expected_entries=_expected_banner_entries(
            long_plan,
            sheet_label=photo_cap["sheet_label"],
            background_label=photo_cap["background_label"],
        ),
    )


def _extract_walkthrough_sections(doc_path: Path) -> list[tuple[str, list[tuple[int, str]]]]:
    sections: list[tuple[str, list[tuple[int, str]]]] = []
    current_title = "Walkthrough"
    current_cmds: list[tuple[int, str]] = []
    in_bash = False
    for line_no, raw in enumerate(doc_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("## "):
            if current_cmds:
                sections.append((current_title, current_cmds))
                current_cmds = []
            current_title = stripped[3:].strip()
            continue
        if stripped.startswith("```"):
            if not in_bash and stripped in ("```bash", "```sh", "```shell"):
                in_bash = True
            elif in_bash:
                in_bash = False
            continue
        if in_bash and stripped.startswith("python -m panelcad"):
            current_cmds.append((line_no, stripped))
    if current_cmds:
        sections.append((current_title, current_cmds))
    return sections


def test_walkthroughs_doc_cli_commands_end_to_end(tmp_path: Path) -> None:
    import panelcad

    pkg_root = Path(panelcad.__file__).resolve().parents[2]
    doc_path = pkg_root / "docs" / "WALKTHROUGHS.md"
    if not doc_path.is_file():
        doc_path = ROOT / "docs" / "WALKTHROUGHS.md"
    assert doc_path.is_file()

    sections = _extract_walkthrough_sections(doc_path)
    total_cmds = sum(len(cmds) for _title, cmds in sections)
    assert len(sections) == 3, f"Expected 3 walkthrough sections, found {len(sections)}"
    assert total_cmds >= 30, f"Expected >= 30 walkthrough CLI commands, found {total_cmds}"

    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("PYTHONPATH", str(Path(panelcad.__file__).resolve().parents[1]))
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PANELCAD_BUG_REPORTS"] = "off"
    env["PANELCAD_WEB_ACCESS"] = "off"

    def _run_section(section: tuple[str, list[tuple[int, str]]]) -> None:
        title, cmds = section
        for line_no, cmd_str in cmds:
            tokens = shlex.split(cmd_str)
            assert tokens[0] == "python"
            proc = subprocess.run(
                [sys.executable, *tokens[1:]],
                cwd=str(tmp_path),
                env=env,
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 0, (
                f"[{title} L{line_no}] exited {proc.returncode}: {cmd_str}\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )

            # Verify every referenced output file exists and is non-empty.
            out_targets: list[Path] = []
            for idx, tok in enumerate(tokens):
                if tok in ("--out", "--pdf") and idx + 1 < len(tokens):
                    out_file = tmp_path / tokens[idx + 1]
                    assert out_file.is_file() and out_file.stat().st_size > 0, (
                        f"[{title} L{line_no}] missing or empty output {out_file} for: {cmd_str}"
                    )
                    out_targets.append(out_file)

            subcmd = tokens[3] if len(tokens) > 3 else ""
            if "--json" in tokens:
                payload = json.loads(proc.stdout)
                assert payload.get("ok") is True, f"[{title} L{line_no}] ok != True: {payload}"
                if subcmd == "check":
                    assert payload.get("errors") == [], f"[{title} L{line_no}] check errors: {payload}"
                if subcmd == "focus-view":
                    diag = payload.get("diagnosis") or {}
                    assert payload.get("focused_devices"), (
                        f"[{title} L{line_no}] empty focused_devices for: {cmd_str}"
                    )
                    assert payload.get("suspect_devices"), (
                        f"[{title} L{line_no}] empty suspect_devices (silent fallback) for: {cmd_str}"
                    )
                    assert diag.get("likely_fault") not in ("", None, UNKNOWN_TEXT), (
                        f"[{title} L{line_no}] fallback likely_fault={diag.get('likely_fault')!r} for: {cmd_str}"
                    )
                    assert len(diag.get("test_points") or []) >= 1, (
                        f"[{title} L{line_no}] zero test_points (silent fallback) for: {cmd_str}"
                    )
                if subcmd == "twin-manifest":
                    manifest = json.loads(out_targets[0].read_text(encoding="utf-8"))
                    fcs = manifest.get("fault_checklists") or []
                    assert fcs, f"[{title} L{line_no}] empty fault_checklists"
                    for fc in fcs:
                        assert len(fc.get("checks") or []) >= 1, f"[{title} L{line_no}] empty checks: {fc}"
                        assert fc.get("likely_fault") not in ("", None, UNKNOWN_TEXT)
            elif subcmd == "camera-check":
                spec_data = json.loads(proc.stdout)
                assert len(spec_data.get("devices") or []) >= 1
            elif subcmd == "electrical" and len(tokens) > 5 and tokens[4] == "troubleshoot":
                ts_action = tokens[5]
                ts_data = json.loads(proc.stdout)
                if ts_action == "circuit":
                    ctrl = ts_data.get("control") or {}
                    pwr = ts_data.get("power") or {}
                    assert ctrl.get("present") or pwr.get("present")
                elif ts_action == "guide":
                    assert len(ts_data.get("causes") or []) >= 1
                    assert len(ts_data.get("checks") or []) >= 1
                elif ts_action == "checkpoints":
                    assert len(ts_data.get("checks") or []) >= 1

    with ThreadPoolExecutor(max_workers=len(sections)) as pool:
        futures = [pool.submit(_run_section, sec) for sec in sections]
        for fut in futures:
            fut.result()
