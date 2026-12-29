"""Regression tests for print-sanity fixes: signal-flow bounds guard, narrow DIN
breaker tags / PSU bezel controls, and Focus View tag/pill/diagnosis quality.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.core.focus_view import FocusMode, build_focus_plan, expand_device_tags
from panelcad.core.layout import is_layout_sheet, rail_aabb, rects_overlap, tray_aabb
from panelcad.core.sheet_quality import sheet_quality
from panelcad.core.signal_layout import arrange_signal_flow, seated_project
from panelcad.core.troubleshoot import prose_violations
from panelcad.library.panel import display_footprint_size
from panelcad.render.focus_view import (
    _component_sheet_rect,
    _render_sheet_focus_view,
)
from panelcad.render.layout import (
    caption_width,
    draw_panel_device,
    draw_panel_sheet,
    layout_label_avoid,
    plan_rail_label,
    plan_terminal_labels,
)
from panelcad.render.painter import Painter
from panelcad.render.panel_silhouettes import FILL_LABEL_BAND
from panelcad.render.sheet_labels import sheet_symbol_bodies
from panelcad.render.titleblock import title_block_rect, working_rect
from panelcad.render.wiring import clear_route_cache, route_sheet_wires

ROOT = Path(__file__).resolve().parents[1]
EX_01 = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
EX_02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class _CapturePainter(Painter):
    """Records label-band rects, circles, and text boxes in sheet mm."""

    def __init__(self) -> None:
        self.layer = "0"
        self._fill: str | None = None
        self.label_band_rects: list[tuple[float, float, float, float]] = []
        self.circles: list[tuple[str, str | None, float, float, float]] = []
        self.text_boxes: list[tuple[str, float, float, float, float]] = []

    def set_layer(self, name: str) -> None:
        self.layer = name

    def set_stroke(self, color: str, width: float) -> None:
        return

    def set_fill(self, color: str | None) -> None:
        self._fill = color

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        if self.layer == "DEVICES_DETAIL" and self._fill == FILL_LABEL_BAND:
            self.label_band_rects.append((x, y, x + w, y + h))

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        return

    def circle(self, x: float, y: float, r: float) -> None:
        self.circles.append((self.layer, self._fill, x, y, abs(r)))

    def polyline(self, points: list[tuple[float, float]]) -> None:
        return

    def polygon(self, points: list[tuple[float, float]]) -> None:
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
        _ = bold
        if not text:
            return
        w = caption_width(text, size)
        h = size * 1.15
        if abs(rotate) > 45.0:
            bx0, bx1 = x - h * 0.85, x + h * 0.15
            by0, by1 = y - w, y
        else:
            if align == "middle":
                bx0 = x - w / 2.0
            elif align == "end":
                bx0 = x - w
            else:
                bx0 = x
            bx1 = bx0 + w
            by0, by1 = y - size * 0.85, y + size * 0.25
        self.text_boxes.append((text, bx0, by0, bx1, by1))


# ---------------------------------------------------------------------------
# Defect 1: signal_layout bounds & quality guard
# ---------------------------------------------------------------------------


def test_seated_project_keeps_multi_anchor_io_sheet_in_bounds_and_clean() -> None:
    """Printing a multi-anchor PLC I/O schematic must never shove devices onto the title block."""
    session = Session.open(EX_02)
    printed = seated_project(session.project, session.catalog)
    io_sheet = printed.sheet("io")

    wx, wy, ww, wh = working_rect(io_sheet)
    tx, ty, tw, th = title_block_rect(io_sheet)
    for cname, (x0, y0, x1, y1) in sheet_symbol_bodies(io_sheet, session.catalog):
        assert x0 >= wx - 0.5 and y0 >= wy - 0.5 and x1 <= wx + ww + 0.5 and y1 <= wy + wh + 0.5, (
            f"{cname} outside working_rect: {(x0, y0, x1, y1)} vs {(wx, wy, wx + ww, wy + wh)}"
        )
        hits_title = x0 < tx + tw - 0.5 and x1 > tx + 0.5 and y0 < ty + th - 0.5 and y1 > ty + 0.5
        assert not hits_title, f"{cname} overlaps title block: {(x0, y0, x1, y1)}"

    clear_route_cache()
    routes = route_sheet_wires(io_sheet, session.catalog, project=printed)
    for wire in io_sheet.wires:
        for pt in routes.get(wire.id) or []:
            assert wx - 0.5 <= pt.x <= wx + ww + 0.5 and wy - 0.5 <= pt.y <= wy + wh + 0.5, (
                f"wire {wire.number or wire.id} out of bounds at {(pt.x, pt.y)}"
            )

    q = sheet_quality(io_sheet, session.catalog, project=printed)
    assert q["overlaps"] == 0 and q["through"] == 0 and q["crossings"] == 0, q


def test_arrange_signal_flow_rolls_back_when_multi_anchor_stack_overflows_page() -> None:
    """A clean multi-anchor schematic whose single-column stack exceeds page height stays intact."""
    session = Session.create("Multi-Anchor Synth")
    sheet = session.sheet()
    session.place("iec.plc.compact_16dio", ref="A1", x=60, y=22, snap=False)
    session.place("iec.plc.di16", ref="A2", x=120, y=105, snap=False)
    session.place("iec.plc.do16", ref="A3", x=220, y=105, snap=False)
    session.place("iec.operators.pb_no", ref="S1", x=40, y=125, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=310, y=125, snap=False)
    session.wire("S1.14", "A2.I0", net="IN0")
    session.wire("A3.Q0", "H1.X1", net="OUT0")

    before_xy = {c.id: (c.x, c.y) for c in sheet.components}
    moved = arrange_signal_flow(sheet, session.catalog, project=session.project)
    assert moved == 0
    assert {c.id: (c.x, c.y) for c in sheet.components} == before_xy

    wx, wy, ww, wh = working_rect(sheet)
    for cname, (x0, y0, x1, y1) in sheet_symbol_bodies(sheet, session.catalog):
        assert x0 >= wx - 0.5 and y0 >= wy - 0.5 and x1 <= wx + ww + 0.5 and y1 <= wy + wh + 0.5, cname


# ---------------------------------------------------------------------------
# Defect 2: narrow DIN breaker ref tags & PSU bezel LED/pot clearance
# ---------------------------------------------------------------------------


def test_narrow_din_breakers_keep_ref_tags_at_quarter_scale() -> None:
    """1-pole 18 mm DIN breakers drawn at 1:4 scale must render legible ref tags inside their nameplate."""
    session = Session.open(EX_02)
    sheet = session.project.sheet("enclosure")
    strip_labels = plan_terminal_labels(sheet, session.catalog)

    for ref in ("Q2", "Q3", "Q4"):
        comp = sheet.component(ref)
        dev = session.catalog.get(comp.library_id)
        cp = _CapturePainter()
        draw_panel_device(cp, dev, comp, strip_label=strip_labels.get(comp.id))
        tags = [txt for txt, *_ in cp.text_boxes]
        assert ref in tags, f"Missing ref tag for narrow DIN breaker {ref}; got {tags}"
        assert cp.label_band_rects, f"Expected nameplate band on {ref}"
        lx0, ly0, lx1, ly1 = max(
            cp.label_band_rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])
        )
        for txt, tx0, ty0, tx1, ty1 in cp.text_boxes:
            assert tx0 >= lx0 + 0.05 and tx1 <= lx1 - 0.05 and ty0 >= ly0 + 0.05 and ty1 <= ly1 - 0.05, (
                f"{ref} caption {txt!r} {(tx0, ty0, tx1, ty1)} crosses nameplate {(lx0, ly0, lx1, ly1)}"
            )

    # Confirm zero label overlaps across the full rendered sheet.
    full = _CapturePainter()
    draw_panel_sheet(full, sheet, session.catalog, project=session.project)
    for i, (ta, ax0, ay0, ax1, ay1) in enumerate(full.text_boxes):
        for tb, bx0, by0, bx1, by1 in full.text_boxes[i + 1 :]:
            assert not (
                ax0 < bx1 - 0.15 and ax1 > bx0 + 0.15 and ay0 < by1 - 0.15 and ay1 > by0 + 0.15
            ), f"Overlapping labels {ta!r} and {tb!r}"


def test_psu_led_and_trimpot_stay_clear_of_nameplate_band() -> None:
    """PSU DC OK LED and Vadj trim-pot must sit clear of the white nameplate band at all scales."""
    for path in (EX_01, EX_02, EX_03):
        session = Session.open(path)
        sheet = session.project.sheet("enclosure")
        comp = sheet.component("G1")
        dev = session.catalog.get(comp.library_id)
        w, h = display_footprint_size(dev, comp)
        assert w > 0 and h > 0
        cp = _CapturePainter()
        draw_panel_device(cp, dev, comp)
        assert cp.label_band_rects, f"Expected nameplate band on G1 in {path.name}"
        lx0, ly0, lx1, ly1 = max(
            cp.label_band_rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])
        )
        # Green DC OK LED (#2d9f4e) and trimpot (#e5e9ee) must stay outside the white nameplate rect.
        bezel_circles = [
            (cx, cy, r)
            for _layer, fill, cx, cy, r in cp.circles
            if fill in {"#2d9f4e", "#e5e9ee"}
        ]
        assert len(bezel_circles) >= 2, f"Expected DC OK LED + trimpot on G1 in {path.name}"
        for cx, cy, r in bezel_circles:
            overlaps_band = rects_overlap(
                cx - r, cy - r, 2 * r, 2 * r, lx0, ly0, lx1 - lx0, ly1 - ly0
            )
            assert not overlaps_band, (
                f"PSU indicator {(cx, cy, r)} overlaps nameplate {(lx0, ly0, lx1, ly1)} in {path.name}"
            )


# ---------------------------------------------------------------------------
# Defect 3 (+ bonus 3c): Focus View pills, resolved tags, diagnosis prose
# ---------------------------------------------------------------------------


def test_focus_view_pills_stay_inside_working_frame_and_clear_obstacles(monkeypatch) -> None:
    """Focus pills stay inside working_rect and clear halos, focused wires, and rail labels."""
    import panelcad.render.focus_view as fv_mod

    _app()

    def _capture_rendered_pills(session: Session, sheet_id: str, plan: dict, base_dir: Path):
        captured: list[tuple[str, QRectF]] = []
        orig_draw_pill = fv_mod._draw_pill_px

        def _spy(painter, rect, text, border_color, font):
            captured.append((str(text), QRectF(rect)))
            return orig_draw_pill(painter, rect, text, border_color, font)

        monkeypatch.setattr(fv_mod, "_draw_pill_px", _spy)
        sheet = session.project.sheet(sheet_id)
        pw, ph = sheet.page.dimensions()
        sc = min(150.0 / 25.4, 2600.0 / pw)
        _render_sheet_focus_view(session.project, session.catalog, sheet, plan, dpi=150, base_dir=base_dir)
        monkeypatch.setattr(fv_mod, "_draw_pill_px", orig_draw_pill)
        return captured, sc

    # 1. Power schematic: Q1 / K1 / F1 pills stay strictly inside working_rect (off top zone border).
    s1 = Session.open(EX_01)
    sh1 = s1.project.sheet("power")
    plan1 = build_focus_plan(
        s1.project, s1.catalog, kind="component", target="K1", symptom="motor_wont_start", mode=FocusMode.FAULT_PATH
    )
    pills1, sc1 = _capture_rendered_pills(s1, "power", plan1, EX_01.parent)
    assert pills1, "Expected rendered focus pills on power sheet"
    wx1, wy1, ww1, wh1 = working_rect(sh1)
    work_px1 = QRectF(wx1 * sc1, wy1 * sc1, ww1 * sc1, wh1 * sc1)
    devs1 = {t.casefold() for t in (plan1.get("schematic_devices") or plan1["devices"])}
    susp1 = {t.casefold() for t in plan1["suspect_devices"]}
    halos1 = []
    for comp in sh1.components:
        cf = comp.id.casefold()
        is_f = cf in susp1
        if cf not in devs1 and not is_f:
            continue
        rmm = _component_sheet_rect(sh1, s1.catalog, comp).adjusted(
            -2.4 if is_f else -1.8, -2.4 if is_f else -1.8, 2.4 if is_f else 1.8, 2.4 if is_f else 1.8
        )
        halos1.append((comp.id, QRectF(rmm.left() * sc1, rmm.top() * sc1, rmm.width() * sc1, rmm.height() * sc1)))
    for label, pill in pills1:
        assert work_px1.contains(pill), f"{label} pill {pill} escapes working_rect {work_px1}"
        for other_tag, other_halo in halos1:
            assert not pill.intersects(other_halo), f"{label} pill {pill} overlaps {other_tag} halo {other_halo}"

    # 2. Dense PLC I/O schematic: pills clear every focused wire segment.
    s2 = Session.open(EX_02)
    sh2 = s2.project.sheet("io")
    plan2 = build_focus_plan(
        s2.project, s2.catalog, kind="component", target="A2", symptom="plc_input_not_seen", mode=FocusMode.FAULT_PATH
    )
    pills2, sc2 = _capture_rendered_pills(s2, "io", plan2, EX_02.parent)
    assert pills2, "Expected rendered focus pills on io sheet"
    routes2 = route_sheet_wires(sh2, s2.catalog, project=s2.project)
    wnums2 = {str(w) for w in plan2.get("wires") or [] if w}
    wids2 = {str(w) for w in plan2.get("wire_ids") or [] if w}
    wire_rects2: list[tuple[str, QRectF]] = []
    for wire in sh2.wires:
        if str(wire.number or "") not in wnums2 and str(wire.id or "") not in wids2:
            continue
        pts = routes2.get(wire.id) or []
        for a, b in zip(pts, pts[1:]):
            x0, x1 = sorted((float(a.x), float(b.x)))
            y0, y1 = sorted((float(a.y), float(b.y)))
            wire_rects2.append(
                (
                    str(wire.number or wire.id),
                    QRectF(x0 * sc2 - 1.0, y0 * sc2 - 1.0, max(2.0, (x1 - x0) * sc2 + 2.0), max(2.0, (y1 - y0) * sc2 + 2.0)),
                )
            )
    for label, pill in pills2:
        for wlbl, wrect in wire_rects2:
            assert not pill.intersects(wrect), f"{label} pill {pill} overlaps focused wire {wlbl} {wrect}"

    # 3. Panel layout: pills clear DIN rail label (r1 TS35 ...).
    s3 = Session.open(EX_03)
    sh3 = s3.project.sheet("enclosure")
    plan3 = build_focus_plan(
        s3.project, s3.catalog, kind="component", target="K1", sheet_id="enclosure", mode=FocusMode.DIM_OTHERS
    )
    pills3, sc3 = _capture_rendered_pills(s3, "enclosure", plan3, EX_03.parent)
    assert pills3, "Expected rendered focus pills on enclosure sheet"
    assert sh3.enclosure is not None
    enc_scale = float(sh3.enclosure.draw_scale or 1.0)
    rail_avoid = layout_label_avoid(sh3, s3.catalog, "rail")
    rail_rects_px = []
    for rail in sh3.rails:
        rx, ry, rw, rh = plan_rail_label(rail, enc_scale, rail_avoid).rect
        rail_rects_px.append(QRectF(rx * sc3, ry * sc3, rw * sc3, rh * sc3))
    for label, pill in pills3:
        for rrect in rail_rects_px:
            assert not pill.intersects(rrect), f"{label} pill {pill} overlaps rail label {rrect}"


def test_focus_view_foreground_uses_resolved_tags_and_terminal_strip_labels(monkeypatch) -> None:
    """Focus View foreground must pass resolved tag_at on schematics and strip_label on layouts."""
    import panelcad.render.focus_view as fv_mod
    from panelcad.render.label_avoid import resolve_labels

    _app()

    # Schematic: foreground draw_device calls receive the exact tag_at from resolve_labels.
    s1 = Session.open(EX_01)
    sh1 = s1.project.sheet("power")
    expected_tags = resolve_labels(s1.project, s1.catalog, sh1, ladder=False, sheet_no=1).tags
    seen_sch: list[tuple[str, object]] = []
    orig_draw_device = fv_mod.draw_device

    def _spy_draw_device(painter, device, component, *args, **kwargs):
        seen_sch.append((component.id, kwargs.get("tag_at")))
        return orig_draw_device(painter, device, component, *args, **kwargs)

    monkeypatch.setattr(fv_mod, "draw_device", _spy_draw_device)
    plan1 = build_focus_plan(
        s1.project, s1.catalog, kind="component", target="K1", symptom="motor_wont_start", mode=FocusMode.FAULT_PATH
    )
    _render_sheet_focus_view(s1.project, s1.catalog, sh1, plan1, dpi=150, base_dir=EX_01.parent)
    assert seen_sch, "Expected focused schematic devices to be redrawn"
    for cid, passed_tag_at in seen_sch:
        assert passed_tag_at == expected_tags.get(cid), (
            f"{cid} received tag_at={passed_tag_at!r}, expected resolved {expected_tags.get(cid)!r}"
        )

    # Panel layout: foreground draw_panel_device calls receive strip_label for focused terminals.
    s3 = Session.open(EX_03)
    sh3 = s3.project.sheet("enclosure")
    expected_strips = plan_terminal_labels(sh3, s3.catalog)
    seen_panel: list[tuple[str, object]] = []
    orig_draw_panel = fv_mod.draw_panel_device

    def _spy_draw_panel(painter, device, component, *args, **kwargs):
        seen_panel.append((component.id, kwargs.get("strip_label")))
        return orig_draw_panel(painter, device, component, *args, **kwargs)

    monkeypatch.setattr(fv_mod, "draw_panel_device", _spy_draw_panel)
    plan3 = build_focus_plan(
        s3.project, s3.catalog, kind="component", target="K1", sheet_id="enclosure", mode=FocusMode.DIM_OTHERS
    )
    _render_sheet_focus_view(s3.project, s3.catalog, sh3, plan3, dpi=150, base_dir=EX_03.parent)
    checked_terms = [(cid, sl) for cid, sl in seen_panel if cid in expected_strips]
    assert checked_terms, "Expected focused terminal blocks to be redrawn"
    for cid, sl in checked_terms:
        assert sl == expected_strips[cid], f"Terminal {cid} lost strip_label in Focus View"


def test_focus_view_diagnosis_deduplicates_repeated_sentences_and_three_phase_hops() -> None:
    """Focus View diagnosis deduplicates repeated boilerplate sentences and 3-phase bounce loops."""
    s2 = Session.open(EX_02)

    # A2 PLC input not seen: repeated "Confirm the field device and the conductor." appears once.
    plan_a2 = build_focus_plan(
        s2.project, s2.catalog, kind="component", target="A2", symptom="plc_input_not_seen", mode=FocusMode.FAULT_PATH
    )
    diag_a2 = plan_a2["diagnosis"]
    likely_a2 = diag_a2["likely_fault"]
    assert likely_a2.count("Confirm the field device and the conductor.") == 1, likely_a2
    assert "I0" in likely_a2 and "I1" in likely_a2 and "I2" in likely_a2
    assert prose_violations(diag_a2) == []

    # U1 VFD faulted: repeated reset guidance appears once, and 3-phase bounce collapses cleanly.
    plan_u1 = build_focus_plan(
        s2.project, s2.catalog, kind="component", target="U1", symptom="vfd_faulted", mode=FocusMode.FAULT_PATH
    )
    diag_u1 = plan_u1["diagnosis"]
    likely_u1 = diag_u1["likely_fault"]
    normal_u1 = diag_u1["normal_logic"]
    assert likely_u1.count("Read the fault and reset per the machine's procedure.") == 1, likely_u1
    assert "L1" in likely_u1 and "L2" in likely_u1 and "L3" in likely_u1
    assert "U1 -> K1 -> U1 -> K1" not in normal_u1, normal_u1
    assert "U1 -> M1 -> U1 -> M1" not in normal_u1, normal_u1
    assert "U1 -> K1 -> U1 -> M1" in normal_u1, normal_u1
    assert prose_violations(diag_u1) == []


@pytest.mark.parametrize(
    ("case_name", "proj_path", "plan_kwargs"),
    [
        (
            "02_A2_io_fault",
            EX_02,
            {"kind": "component", "target": "A2", "symptom": "plc_input_not_seen", "mode": FocusMode.FAULT_PATH},
        ),
        (
            "02_A2_io_dim",
            EX_02,
            {"kind": "component", "target": "A2", "mode": FocusMode.DIM_OTHERS},
        ),
        (
            "03_K1_panel",
            EX_03,
            {"kind": "component", "target": "K1", "sheet_id": "enclosure", "mode": FocusMode.DIM_OTHERS},
        ),
        (
            "01_K1_panel",
            EX_01,
            {
                "kind": "component",
                "target": "K1",
                "symptom": "motor_wont_start",
                "sheet_id": "enclosure",
                "mode": FocusMode.FAULT_PATH,
            },
        ),
        (
            "02_A2_panel",
            EX_02,
            {"kind": "component", "target": "A2", "sheet_id": "enclosure", "mode": FocusMode.DIM_OTHERS},
        ),
    ],
)
def test_focus_view_pills_belong_to_own_device_and_clear_din_rails(
    monkeypatch, case_name: str, proj_path: Path, plan_kwargs: dict
) -> None:
    """Every Focus View pill must sit closest to its own device halo and off other bodies/rails/ducts."""
    import panelcad.render.focus_view as fv_mod

    _app()

    def _rect_dist(a: QRectF, b: QRectF) -> float:
        dx = max(0.0, max(b.left() - a.right(), a.left() - b.right()))
        dy = max(0.0, max(b.top() - a.bottom(), a.top() - b.bottom()))
        return math.hypot(dx, dy)

    def _pt_rect_dist(pt: QPointF, rect: QRectF) -> float:
        dx = max(0.0, max(rect.left() - pt.x(), pt.x() - rect.right()))
        dy = max(0.0, max(rect.top() - pt.y(), pt.y() - rect.bottom()))
        return math.hypot(dx, dy)

    session = Session.open(proj_path)
    plan = build_focus_plan(session.project, session.catalog, **plan_kwargs)
    sheet = session.project.sheet(plan["sheet_id"])
    layout_mode = is_layout_sheet(sheet)

    captured: list[tuple[str, QRectF]] = []
    orig_draw_pill = fv_mod._draw_pill_px

    def _spy(painter, rect, text, border_color, font):
        captured.append((str(text), QRectF(rect)))
        return orig_draw_pill(painter, rect, text, border_color, font)

    monkeypatch.setattr(fv_mod, "_draw_pill_px", _spy)
    pw_mm, _ph_mm = sheet.page.dimensions()
    sc = min(200.0 / 25.4, 2600.0 / pw_mm)
    _render_sheet_focus_view(
        session.project, session.catalog, sheet, plan, dpi=200, base_dir=proj_path.parent
    )
    monkeypatch.setattr(fv_mod, "_draw_pill_px", orig_draw_pill)
    assert captured, f"{case_name}: expected rendered focus pills"

    raw_sch = list(plan.get("schematic_devices") or [])
    if not layout_mode and raw_sch:
        devices_set = {t.casefold() for t in raw_sch}
    else:
        devices_set = {t.casefold() for t in expand_device_tags(list(plan.get("devices") or []))}
    suspect_set = {t.casefold() for t in expand_device_tags(list(plan.get("suspect_devices") or []))}
    mode = plan_kwargs["mode"]

    body_px: dict[str, QRectF] = {}
    halo_px: dict[str, QRectF] = {}
    for comp in sheet.components:
        rmm = _component_sheet_rect(sheet, session.catalog, comp)
        body_px[comp.id] = QRectF(
            rmm.left() * sc, rmm.top() * sc, rmm.width() * sc, rmm.height() * sc
        )
        cf = comp.id.casefold()
        is_fault = mode is FocusMode.FAULT_PATH and cf in suspect_set
        if cf in devices_set or is_fault:
            pad = 2.4 if is_fault else 1.8
            hmm = rmm.adjusted(-pad, -pad, pad, pad)
            halo_px[comp.id] = QRectF(
                hmm.left() * sc, hmm.top() * sc, hmm.width() * sc, hmm.height() * sc
            )

    rail_rects_px = [
        QRectF(rx * sc, ry * sc, rw * sc, rh * sc)
        for rail in sheet.rails
        for (rx, ry, rw, rh) in [rail_aabb(rail)]
    ]
    tray_rects_px = [
        QRectF(tx * sc, ty * sc, tw * sc, th * sc)
        for tray in sheet.trays
        for (tx, ty, tw, th) in [tray_aabb(tray)]
    ]

    for label, pill in captured:
        tag = label.split("·")[0].strip()
        assert tag in halo_px, f"{case_name}: unexpected pill tag {tag!r} in {label!r}"
        own_halo = halo_px[tag]
        d_edge_own = _rect_dist(pill, own_halo)
        d_ctr_own = _pt_rect_dist(pill.center(), own_halo)

        for other_id, other_body in body_px.items():
            if other_id == tag:
                continue
            assert not pill.intersects(other_body), (
                f"{case_name}: {label!r} pill {pill} intersects {other_id} body {other_body}"
            )
        for other_foc in halo_px:
            if other_foc == tag:
                continue
            other_body = body_px[other_foc]
            d_edge_other = _rect_dist(pill, other_body)
            d_ctr_other = _pt_rect_dist(pill.center(), other_body)
            assert d_edge_own < d_edge_other, (
                f"{case_name}: {label!r} pill {pill} edge distance to own halo ({d_edge_own:.1f}) "
                f">= distance to {other_foc} body ({d_edge_other:.1f})"
            )
            assert d_ctr_own < d_ctr_other, (
                f"{case_name}: {label!r} pill center {pill.center()} distance to own halo "
                f"({d_ctr_own:.1f}) >= distance to {other_foc} body ({d_ctr_other:.1f})"
            )
        for rrect in rail_rects_px:
            assert not pill.intersects(rrect), (
                f"{case_name}: {label!r} pill {pill} intersects DIN rail {rrect}"
            )
        for trect in tray_rects_px:
            assert not pill.intersects(trect), (
                f"{case_name}: {label!r} pill {pill} intersects wire duct {trect}"
            )


@pytest.mark.parametrize(
    ("dpi", "w_scale", "h_scale"),
    [
        (96, 1.0, 1.0),
        (150, 1.0, 1.0),
        (200, 1.0, 1.0),
        (150, 1.15, 1.06),
        (200, 1.15, 1.06),
        (150, 1.30, 1.15),
    ],
)
def test_focus_view_pills_clear_wires_with_margin_across_dpis_and_wider_fonts(
    monkeypatch, dpi: int, w_scale: float, h_scale: float
) -> None:
    """Focus View pills must clear focused wire halos with real margin across DPIs and wider fonts."""
    from PySide6.QtGui import QFont, QFontMetricsF

    import panelcad.render.focus_view as fv_mod

    _app()

    orig_qfm = fv_mod.QFontMetricsF

    class _ScaledFontMetrics:
        def __init__(self, real_fm: QFontMetricsF) -> None:
            self._fm = real_fm

        def horizontalAdvance(self, text: str) -> float:
            return self._fm.horizontalAdvance(text) * w_scale

        def boundingRect(self, text: str) -> QRectF:
            br = self._fm.boundingRect(text)
            return QRectF(
                br.left() * w_scale,
                br.top() * h_scale,
                br.width() * w_scale,
                br.height() * h_scale,
            )

        def height(self) -> float:
            return self._fm.height() * h_scale

        def __getattr__(self, name: str):
            return getattr(self._fm, name)

    def _rect_dist(a: QRectF, b: QRectF) -> float:
        dx = max(0.0, max(b.left() - a.right(), a.left() - b.right()))
        dy = max(0.0, max(b.top() - a.bottom(), a.top() - b.bottom()))
        return math.hypot(dx, dy)

    def _pt_rect_dist(pt: QPointF, rect: QRectF) -> float:
        dx = max(0.0, max(rect.left() - pt.x(), pt.x() - rect.right()))
        dy = max(0.0, max(rect.top() - pt.y(), pt.y() - rect.bottom()))
        return math.hypot(dx, dy)

    if (w_scale, h_scale) != (1.0, 1.0):
        monkeypatch.setattr(fv_mod, "QFontMetricsF", lambda font: _ScaledFontMetrics(orig_qfm(font)))

    cases = [
        (
            "02_A2_io_fault",
            EX_02,
            {"kind": "component", "target": "A2", "symptom": "plc_input_not_seen", "mode": FocusMode.FAULT_PATH},
        ),
        (
            "03_K1_power_fault",
            EX_03,
            {"kind": "component", "target": "K1", "symptom": "motor_wont_start", "mode": FocusMode.FAULT_PATH},
        ),
    ]

    for case_name, proj_path, plan_kwargs in cases:
        session = Session.open(proj_path)
        plan = build_focus_plan(session.project, session.catalog, **plan_kwargs)
        sheet = session.project.sheet(plan["sheet_id"])

        captured: list[tuple[str, QRectF, QFont]] = []
        orig_draw_pill = fv_mod._draw_pill_px

        def _spy(painter, rect, text, border_color, font):
            captured.append((str(text), QRectF(rect), QFont(font)))
            return orig_draw_pill(painter, rect, text, border_color, font)

        monkeypatch.setattr(fv_mod, "_draw_pill_px", _spy)
        pw_mm, _ph_mm = sheet.page.dimensions()
        sc = min(float(dpi) / 25.4, 2600.0 / pw_mm)
        _render_sheet_focus_view(
            session.project, session.catalog, sheet, plan, dpi=dpi, base_dir=proj_path.parent
        )
        monkeypatch.setattr(fv_mod, "_draw_pill_px", orig_draw_pill)
        assert captured, f"{case_name} @ {dpi}dpi: expected rendered focus pills"

        wx, wy, ww, wh = working_rect(sheet)
        work_px = QRectF(wx * sc, wy * sc, ww * sc, wh * sc)

        raw_sch = list(plan.get("schematic_devices") or [])
        devices_set = {
            t.casefold() for t in (raw_sch or expand_device_tags(list(plan.get("devices") or [])))
        }
        suspect_set = {t.casefold() for t in expand_device_tags(list(plan.get("suspect_devices") or []))}

        body_px: dict[str, QRectF] = {}
        halo_px: dict[str, QRectF] = {}
        for comp in sheet.components:
            rmm = _component_sheet_rect(sheet, session.catalog, comp)
            body_px[comp.id] = QRectF(
                rmm.left() * sc, rmm.top() * sc, rmm.width() * sc, rmm.height() * sc
            )
            cf = comp.id.casefold()
            is_fault = cf in suspect_set
            if cf in devices_set or is_fault:
                pad = 2.4 if is_fault else 1.8
                hmm = rmm.adjusted(-pad, -pad, pad, pad)
                halo_px[comp.id] = QRectF(
                    hmm.left() * sc, hmm.top() * sc, hmm.width() * sc, hmm.height() * sc
                )

        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
        wnums = {str(w) for w in plan.get("wires") or [] if w}
        wids = {str(w) for w in plan.get("wire_ids") or [] if w}
        sws = {str(w) for w in plan.get("suspect_wires") or [] if w}
        wire_halo_rects: list[tuple[str, QRectF]] = []
        for wire in sheet.wires:
            wn = str(wire.number or "").strip()
            wid = str(wire.id or "").strip()
            is_fault_w = bool(wn and wn in sws)
            if wn not in wnums and wid not in wids and not is_fault_w:
                continue
            # Painted wire halo half-width (1.25mm fault / 1.0mm focus) + 2px real visual clearance.
            halo_pad = (1.25 if is_fault_w else 1.0) * sc + 2.0
            pts = routes.get(wire.id) or []
            for a, b in zip(pts, pts[1:]):
                x0, x1 = sorted((float(a.x), float(b.x)))
                y0, y1 = sorted((float(a.y), float(b.y)))
                wire_halo_rects.append(
                    (
                        wn or wid,
                        QRectF(
                            x0 * sc - halo_pad,
                            y0 * sc - halo_pad,
                            max(1.0, (x1 - x0) * sc + 2.0 * halo_pad),
                            max(1.0, (y1 - y0) * sc + 2.0 * halo_pad),
                        ),
                    )
                )

        for label, pill, font in captured:
            tag = label.split("·")[0].strip()
            assert tag in halo_px, f"{case_name}: unexpected pill tag {tag!r}"
            assert work_px.contains(pill), (
                f"{case_name} ({dpi}dpi {w_scale}x): {label!r} pill {pill} escapes {work_px}"
            )
            assert font.pixelSize() >= 8, f"{case_name}: {label!r} font too small ({font.pixelSize()}px)"
            fm_check = (
                _ScaledFontMetrics(orig_qfm(font)) if (w_scale, h_scale) != (1.0, 1.0) else orig_qfm(font)
            )
            br = fm_check.boundingRect(label)
            text_w = max(fm_check.horizontalAdvance(label), br.width(), br.right())
            assert text_w + 4.0 <= pill.width() and fm_check.height() + 2.0 <= pill.height(), (
                f"{case_name} ({dpi}dpi {w_scale}x): {label!r} text ({text_w:.1f}x{fm_check.height():.1f}) "
                f"does not fit inside pill ({pill.width():.1f}x{pill.height():.1f})"
            )
            for wlbl, wrect in wire_halo_rects:
                assert not pill.intersects(wrect), (
                    f"{case_name} ({dpi}dpi {w_scale}x): {label!r} pill {pill} encroaches on "
                    f"focused wire {wlbl} halo clearance rect {wrect}"
                )
            own_halo = halo_px[tag]
            d_edge_own = _rect_dist(pill, own_halo)
            d_ctr_own = _pt_rect_dist(pill.center(), own_halo)
            for other_id, other_body in body_px.items():
                if other_id == tag:
                    continue
                assert not pill.intersects(other_body), (
                    f"{case_name} ({dpi}dpi {w_scale}x): {label!r} pill {pill} intersects {other_id} {other_body}"
                )
            for other_foc in halo_px:
                if other_foc == tag:
                    continue
                other_body = body_px[other_foc]
                assert d_edge_own < _rect_dist(pill, other_body), (
                    f"{case_name} ({dpi}dpi {w_scale}x): {label!r} edge closer to {other_foc} than own halo"
                )
                assert d_ctr_own < _pt_rect_dist(pill.center(), other_body), (
                    f"{case_name} ({dpi}dpi {w_scale}x): {label!r} center closer to {other_foc} than own halo"
                )
