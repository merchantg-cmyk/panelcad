"""Automated dimensional verification, overlap, containment, and Print Sanity tests."""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf
import pytest

from panelcad import Session
from panelcad.core.layout import enclosure_drawn_size, rail_aabb, rects_overlap, tray_aabb
from panelcad.examples.dol import build_dol
from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
from panelcad.library.panel import display_footprint_size, effective_footprint, is_layout_ready
from panelcad.library.vendor_import import import_verified_catalog
from panelcad.render.layout import (
    caption_width,
    draw_enclosure,
    draw_panel_device,
    draw_panel_sheet,
    draw_rail,
    draw_tray,
    enclosure_mounting_holes,
    plan_terminal_labels,
)
from panelcad.render.painter import Painter
from panelcad.render.panel_silhouettes import FILL_LABEL_BAND

FIX_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_vendor_cad"
FIX_JSON = FIX_DIR / "verified_dimensions.json"
FIX_CAD = FIX_DIR / "vendor_cad"


class MeasuringPainter(Painter):
    """Records exact drawn geometry bounding boxes and text boxes."""

    def __init__(self, *, true_scale: bool = False) -> None:
        self._true_scale = true_scale
        self.layer = "0"
        self._fill: str | None = None
        self.geom_boxes: list[tuple[float, float, float, float]] = []
        self.label_band_rects: list[tuple[float, float, float, float]] = []
        self.text_boxes: list[tuple[str, float, float, float, float]] = []
        self.primitive_count = 0

    def layout_is_true_scale(self) -> bool:
        return self._true_scale

    def set_layer(self, name: str) -> None:
        self.layer = name

    def set_stroke(self, color: str, width: float) -> None:
        return

    def set_fill(self, color: str | None) -> None:
        self._fill = color

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        self.geom_boxes.append((x, y, x + w, y + h))
        if self.layer == "DEVICES_DETAIL" and self._fill == FILL_LABEL_BAND:
            self.label_band_rects.append((x, y, x + w, y + h))
        self.primitive_count += 1

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.geom_boxes.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
        self.primitive_count += 1

    def circle(self, x: float, y: float, r: float) -> None:
        ar = abs(r)
        self.geom_boxes.append((x - ar, y - ar, x + ar, y + ar))
        self.primitive_count += 1

    def polyline(self, points: list[tuple[float, float]]) -> None:
        if not points:
            return
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        self.geom_boxes.append((min(xs), min(ys), max(xs), max(ys)))
        self.primitive_count += 1

    def polygon(self, points: list[tuple[float, float]]) -> None:
        self.polyline(points)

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
            # Rotated -90: runs upward from anchor y
            bx0 = x - h * 0.85
            bx1 = x + h * 0.15
            by0 = y - w
            by1 = y
        else:
            if align == "middle":
                bx0 = x - w / 2.0
            elif align == "end":
                bx0 = x - w
            else:
                bx0 = x
            bx1 = bx0 + w
            by0 = y - size * 0.85
            by1 = y + size * 0.25
        self.text_boxes.append((text, bx0, by0, bx1, by1))

    def drawn_bbox(self) -> tuple[float, float, float, float] | None:
        if not self.geom_boxes:
            return None
        return (
            min(b[0] for b in self.geom_boxes),
            min(b[1] for b in self.geom_boxes),
            max(b[2] for b in self.geom_boxes),
            max(b[3] for b in self.geom_boxes),
        )


def _build_demo_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    overlay_dir = tmp_path / "overlay"
    import_verified_catalog(FIX_JSON, cad_dir=FIX_CAD, out_overlay=overlay_dir / "verified_parts.yaml")
    monkeypatch.setenv("PANELCAD_LIBRARY_PATH", str(overlay_dir))

    s = Session.create("Quality Demo", sheet_id="power", title="Power")
    specs = [
        ("iec.breakers.mcb_3p_32a", "Q1", "SYN-MCB-3P-20", "SynBreaker"),
        ("iec.contactors.ac3_9a", "K1", "SYN-CNT-3P-12", "SynSwitch"),
        ("iec.protection.overload_9a", "F1", "SYN-OL-9A", "SynSwitch"),
        ("iec.power.psu_24v_5a", "G1", "SYN-PSU-24V-5A", "SynPower"),
        ("iec.plc.compact_16dio", "A1", "SYN-PLC-CPU16", "SynControl"),
        ("iec.plc.di16", "A2", "SYN-IO-DI16", "SynControl"),
        ("iec.relays.k_4co_24vdc", "K2", "SYN-RLY-4CO", "SynSwitch"),
        ("iec.protection.fuse", "FU1", "SYN-FUSE-1P", "SynProtect"),
        ("adc.durapulse.gs21_20p5", "U1", "SYN-VFD-1HP", "SynDrive"),
        ("iec.terminals.x_2p5", "X1-1", "SYN-TB-2P5", "SynConn"),
        ("iec.terminals.x_2p5", "X1-2", "SYN-TB-2P5", "SynConn"),
        ("iec.terminals.pe_4", "X1-PE", "SYN-TB-PE4", "SynConn"),
        ("iec.accessories.end_stop", "ES1", "SYN-END-STOP", "SynConn"),
        ("iec.accessories.end_plate", "EP1", "SYN-END-PLATE", "SynConn"),
    ]
    for i, (lib, ref, cat, mfr) in enumerate(specs):
        s.place(lib, ref=ref, x=30 + (i % 5) * 50, y=30 + (i // 5) * 60)
        s.assign_part(ref, cat, manufacturer=mfr)
    s.set_panel("F1", mount="din_rail", din_rail=True)
    s.add_sheet("enclosure", title="Enclosure", kind="panel_layout")
    rec = s.recommend_enclosure(sheet_id="enclosure")
    s.apply_enclosure(sheet_id="enclosure", place_parts=False, recommendation=rec)
    s.layout_from_schematic()
    return s


def _assert_sheet_quality(session: Session, sheet_id: str, label: str) -> None:
    sheet = session.project.sheet(sheet_id)
    enc = sheet.enclosure
    assert enc is not None
    dw, dh, scale = enclosure_drawn_size(enc)

    # 1. Dimensional verification per device: drawn bbox == footprint W x H within 0.1 mm
    strip_labels = plan_terminal_labels(sheet, session.catalog)
    boxes: list[tuple[str, float, float, float, float]] = []
    for comp in sheet.components:
        dev = session.catalog.get(comp.library_id)
        if not is_layout_ready(dev, comp):
            continue
        w, h = display_footprint_size(dev, comp)
        if w <= 0 or h <= 0:
            continue
        mp = MeasuringPainter()
        draw_panel_device(mp, dev, comp, strip_label=strip_labels.get(comp.id))
        bbox = mp.drawn_bbox()
        assert bbox is not None, f"{label}:{comp.id} drew nothing"
        bw = bbox[2] - bbox[0]
        bh = bbox[3] - bbox[1]
        # Verify in true mm (scaled back by draw_scale)
        true_w = w / scale if scale > 0 else w
        true_h = h / scale if scale > 0 else h
        drawn_true_w = bw / scale if scale > 0 else bw
        drawn_true_h = bh / scale if scale > 0 else bh
        assert abs(drawn_true_w - true_w) <= 0.1, (
            f"{label}:{comp.id} width dev {drawn_true_w:.3f} vs {true_w:.3f}"
        )
        assert abs(drawn_true_h - true_h) <= 0.1, (
            f"{label}:{comp.id} height dev {drawn_true_h:.3f} vs {true_h:.3f}"
        )
        # Detail check: every silhouette draws more than a single plain rectangle
        assert mp.primitive_count >= 3, f"{label}:{comp.id} too plain ({mp.primitive_count} prims)"
        # Nameplate containment: captions inside a silhouette nameplate must not cross its border
        if mp.label_band_rects and mp.text_boxes and comp.id not in strip_labels:
            lx0, ly0, lx1, ly1 = max(
                mp.label_band_rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])
            )
            for txt, tx0, ty0, tx1, ty1 in mp.text_boxes:
                if txt.startswith("panel mount"):
                    continue
                assert tx0 >= lx0 + 0.05 and tx1 <= lx1 - 0.05 and ty0 >= ly0 + 0.05 and ty1 <= ly1 - 0.05, (
                    f"{label}:{comp.id} caption {txt!r} {(tx0, ty0, tx1, ty1)} "
                    f"crosses nameplate border {(lx0, ly0, lx1, ly1)}"
                )
        boxes.append((comp.id, comp.x, comp.y, w, h))

    # 2. Zero overlapping parts
    for i, (aid, ax, ay, aw, ah) in enumerate(boxes):
        for bid, bx, by, bw, bh in boxes[i + 1 :]:
            assert not rects_overlap(ax, ay, aw, ah, bx, by, bw, bh), (
                f"{label}: {aid} overlaps {bid}"
            )

    # 3. Clean enclosure containment for every part, rail, and wire duct
    ex0, ey0, ex1, ey1 = enc.x, enc.y, enc.x + dw, enc.y + dh
    for aid, ax, ay, aw, ah in boxes:
        assert ax >= ex0 - 0.1 and ay >= ey0 - 0.1 and ax + aw <= ex1 + 0.1 and ay + ah <= ey1 + 0.1, (
            f"{label}: part {aid} outside enclosure"
        )
    for rail in sheet.rails:
        rx, ry, rw, rh = rail_aabb(rail)
        assert rx >= ex0 - 0.1 and ry >= ey0 - 0.1 and rx + rw <= ex1 + 0.1 and ry + rh <= ey1 + 0.1, (
            f"{label}: rail {rail.id} outside enclosure"
        )
    for tray in sheet.trays:
        tx, ty, tw, th = tray_aabb(tray)
        assert tx >= ex0 - 0.1 and ty >= ey0 - 0.1 and tx + tw <= ex1 + 0.1 and ty + th <= ey1 + 0.1, (
            f"{label}: tray {tray.id} outside enclosure"
        )

    # 4. Zero overlapping labels/tags across the whole rendered sheet
    full = MeasuringPainter()
    draw_panel_sheet(full, sheet, session.catalog, project=session.project)
    for i, (ta, ax0, ay0, ax1, ay1) in enumerate(full.text_boxes):
        for tb, bx0, by0, bx1, by1 in full.text_boxes[i + 1 :]:
            if ax0 < bx1 - 0.15 and ax1 > bx0 + 0.15 and ay0 < by1 - 0.15 and ay1 > by0 + 0.15:
                raise AssertionError(
                    f"{label}: overlapping labels {ta!r} {(ax0, ay0, ax1, ay1)} "
                    f"and {tb!r} {(bx0, by0, bx1, by1)}"
                )

    # 5. No header or caption text intersects any mounting hole circle + crosshair
    _assert_text_clear_of_mounting_holes(full, enc, label)


def _assert_text_clear_of_mounting_holes(painter: MeasuringPainter, enc, label: str) -> None:
    holes = enclosure_mounting_holes(enc)
    for text, tx0, ty0, tx1, ty1 in painter.text_boxes:
        for cx, cy, r, tick in holes:
            ext = max(r, tick)
            hx0, hy0, hx1, hy1 = cx - ext, cy - ext, cx + ext, cy + ext
            if tx0 < hx1 and tx1 > hx0 and ty0 < hy1 and ty1 > hy0:
                raise AssertionError(
                    f"{label}: text {text!r} {(tx0, ty0, tx1, ty1)} intersects "
                    f"mounting hole {(hx0, hy0, hx1, hy1)}"
                )


def test_panel_quality_dol_starter_yaml() -> None:
    s = Session.open(Path("examples/dol_starter.pcad.yaml"))
    _assert_sheet_quality(s, "enclosure", "dol_starter_yaml")


def test_enclosure_header_clear_of_mounting_holes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        ("dol_starter_yaml", Session.open(Path("examples/dol_starter.pcad.yaml"))),
        ("dol_starter_built", build_dol()),
        ("sample_catalog", Session.open(Path("examples/sample_catalog.pcad.yaml"))),
        ("demo_imported_catalog", _build_demo_session(tmp_path, monkeypatch)),
    ]
    for label, session in sessions:
        sheet = session.project.sheet("enclosure")
        assert sheet.enclosure is not None
        assert enclosure_mounting_holes(sheet.enclosure), f"{label}: expected corner mounting holes"
        mp = MeasuringPainter()
        draw_panel_sheet(mp, sheet, session.catalog, project=session.project)
        assert mp.text_boxes, f"{label}: expected header/caption text"
        _assert_text_clear_of_mounting_holes(mp, sheet.enclosure, label)

    # Also test no-subpanel enclosure (dol_starter_yaml) across every common scale
    base_enc = Session.open(Path("examples/dol_starter.pcad.yaml")).project.sheet("enclosure").enclosure
    assert base_enc is not None
    for sc in (0.25, 1.0 / 3.0, 0.4, 0.5, 1.0):
        enc_scaled = base_enc.model_copy(update={"draw_scale": sc})
        ep = MeasuringPainter()
        draw_enclosure(ep, enc_scaled)
        _assert_text_clear_of_mounting_holes(ep, enc_scaled, f"dol_starter_yaml@scale={sc:.3f}")


def test_terminal_block_labels_inside_bounds_at_small_and_default_scale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1:3 scale (demo_imported_catalog recommends a 36x30 NEMA 12 at draw_scale ~ 1/3)
    s_small = _build_demo_session(tmp_path, monkeypatch)
    sheet_small = s_small.project.sheet("enclosure")
    assert sheet_small.enclosure is not None
    assert float(sheet_small.enclosure.draw_scale) == pytest.approx(1.0 / 3.0, abs=0.05)

    # Default (1:1) scale sheet with narrow 5.2 mm and 6.2 mm terminal blocks
    s_default = Session.create("Default Scale Terminals")
    for idx, (ref, lib, cat) in enumerate(
        (
            ("X1-1", "iec.terminals.x_2p5", "SYN-TB-2P5"),
            ("X1-2", "iec.terminals.x_2p5", "SYN-TB-2P5"),
            ("X1-PE", "iec.terminals.pe_4", "SYN-TB-PE4"),
        )
    ):
        s_default.place(lib, ref=ref, x=20 + idx * 30, y=20)
        s_default.assign_part(ref, cat, manufacturer="SynConn")
    s_default.add_sheet("enclosure", title="Enclosure", kind="panel_layout")
    s_default.set_enclosure(width_mm=240, height_mm=220, depth_mm=150, sheet_id="enclosure")
    s_default.layout_from_schematic()
    sheet_default = s_default.project.sheet("enclosure")
    assert sheet_default.enclosure is not None
    assert float(sheet_default.enclosure.draw_scale or 1.0) == pytest.approx(1.0, abs=0.01)

    for label_name, session, sheet, min_size in (
        ("scale_1_3", s_small, sheet_small, 1.0),
        ("scale_default", s_default, sheet_default, 1.8),
    ):
        planned = plan_terminal_labels(sheet, session.catalog)
        term_comps = [
            c
            for c in sheet.components
            if (session.catalog.get(c.library_id).category or "").startswith("connection.terminal")
        ]
        assert len(term_comps) >= 3, f"{label_name}: expected terminal blocks"

        mp = MeasuringPainter()
        draw_panel_sheet(mp, sheet, session.catalog, project=session.project)
        by_text = {t: (bx0, by0, bx1, by1) for t, bx0, by0, bx1, by1 in mp.text_boxes}

        for comp in term_comps:
            dev = session.catalog.get(comp.library_id)
            w, h = display_footprint_size(dev, comp)
            x0, y0, x1, y1 = comp.x, comp.y, comp.x + w, comp.y + h

            strip = planned.get(comp.id)
            assert strip is not None, f"{label_name}: missing planned label for {comp.id}"
            assert strip.size >= min_size, f"{label_name}:{comp.id} size {strip.size} too small"
            rx, ry, rw, rh = strip.rect
            assert rx >= x0 - 1e-6 and rx + rw <= x1 + 1e-6, (
                f"{label_name}:{comp.id} StripLabel X {(rx, rx + rw)} outside {(x0, x1)}"
            )
            assert ry >= y0 - 1e-6 and ry + rh <= y1 + 1e-6, (
                f"{label_name}:{comp.id} StripLabel Y {(ry, ry + rh)} outside {(y0, y1)}"
            )

            shown = strip.text or comp.id
            assert shown in by_text, f"{label_name}: {shown!r} not drawn on sheet"
            tx0, ty0, tx1, ty1 = by_text[shown]
            assert tx0 >= x0 - 1e-6 and tx1 <= x1 + 1e-6, (
                f"{label_name}:{comp.id} drawn label X {(tx0, tx1)} outside {(x0, x1)}"
            )
            assert ty0 >= y0 - 1e-6 and ty1 <= y1 + 1e-6, (
                f"{label_name}:{comp.id} drawn label Y {(ty0, ty1)} outside {(y0, y1)}"
            )


def test_panel_quality_dol_starter_built() -> None:
    _assert_sheet_quality(build_dol(), "enclosure", "dol_starter_built")


def test_panel_quality_sample_catalog() -> None:
    s = Session.open(Path("examples/sample_catalog.pcad.yaml"))
    _assert_sheet_quality(s, "enclosure", "sample_catalog")


def test_panel_quality_demo_imported_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _build_demo_session(tmp_path, monkeypatch)
    _assert_sheet_quality(s, "enclosure", "demo_imported_catalog")

    # Verify true-scale DXF export bounding boxes match verified W x H within 0.1 mm
    dxf_path = tmp_path / "demo_enclosure.dxf"
    s.export_dxf(dxf_path, sheet_id="enclosure")
    doc = ezdxf.readfile(dxf_path)
    sheet = s.sheet("enclosure")
    boxes = []
    for entity in doc.modelspace().query("LWPOLYLINE"):
        if entity.dxf.layer != "DEVICES":
            continue
        pts = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
        if len(pts) < 4:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        boxes.append((max(xs) - min(xs), max(ys) - min(ys)))
    for comp in sheet.components:
        dev = s.catalog.get(comp.library_id)
        if not is_layout_ready(dev, comp):
            continue
        fp = effective_footprint(dev, comp)
        assert any(
            math.isclose(bw, fp.width_mm, abs_tol=0.1) and math.isclose(bh, fp.height_mm, abs_tol=0.1)
            for bw, bh in boxes
        ), f"DXF missing true-scale box for {comp.id} ({fp.width_mm}x{fp.height_mm})"


def test_panel_quality_demo_controls_backplate() -> None:
    _assert_sheet_quality(build_scan_ladder_demo(), "backplate", "demo_controls")


def test_enclosure_rail_and_duct_detail() -> None:
    s = build_dol()
    sheet = s.sheet("enclosure")
    enc = sheet.enclosure
    assert enc is not None

    ep = MeasuringPainter()
    draw_enclosure(ep, enc)
    # Outer wall + inner flange + subpanel + usable area + mounting holes + dimension arrows
    assert ep.primitive_count >= 18
    assert any("mm" in t[0] for t in ep.text_boxes)

    rp = MeasuringPainter()
    draw_rail(rp, sheet.rails[0], mm_scale=enc.draw_scale)
    # Outer flange + lip lines + web + slots + end clamps
    assert rp.primitive_count >= 10

    tp = MeasuringPainter()
    draw_tray(tp, sheet.trays[0], mm_scale=enc.draw_scale)
    # Outer box + finger ribs + longitudinal cover lines
    assert tp.primitive_count >= 12


def test_reversing_motor_enclosure_terminals_and_tray_a() -> None:
    """Reversing motor sample places all load-side TB1 terminals and keeps TRAY-A inside and clear."""

    from panelcad.core.checks import run_checks
    from panelcad.core.layout import footprint_size
    from panelcad.core.terminal_strip import reconcile_panel_strips
    from panelcad.examples.field_cables import build_reversing_motor_sample

    session = build_reversing_motor_sample()
    panel = next(sheet for sheet in session.project.sheets if sheet.kind == "panel_layout")
    enc = panel.enclosure
    assert enc is not None

    expected_terminals = {"TB1-1", "TB1-2", "TB1-3", "TB1-G"}
    placed_ids = {comp.id for comp in panel.components}
    assert expected_terminals <= placed_ids

    # Reconciling strips (as print_package / seated_project does) must keep all terminals.
    reconcile_panel_strips(session.project, session.catalog)
    assert expected_terminals <= {comp.id for comp in panel.components}

    # TRAY-A stays strictly inside the enclosure and clear of rails, other trays, and parts.
    tray_a = next((t for t in panel.trays if t.id == "TRAY-A"), None)
    assert tray_a is not None
    dw, dh, _scale = enclosure_drawn_size(enc)
    ex0, ey0, ex1, ey1 = enc.x, enc.y, enc.x + dw, enc.y + dh
    tx, ty, tw, th = tray_aabb(tray_a)
    assert tx >= ex0 - 0.1 and ty >= ey0 - 0.1 and tx + tw <= ex1 + 0.1 and ty + th <= ey1 + 0.1
    for rail in panel.rails:
        assert not rects_overlap(tx, ty, tw, th, *rail_aabb(rail)), f"TRAY-A overlaps rail {rail.id}"
    for other in panel.trays:
        if other is not tray_a:
            assert not rects_overlap(tx, ty, tw, th, *tray_aabb(other)), f"TRAY-A overlaps {other.id}"
    for comp in panel.components:
        dev = session.catalog.get(comp.library_id)
        cw, ch = footprint_size(dev, comp)
        if cw > 0 and ch > 0:
            assert not rects_overlap(tx, ty, tw, th, comp.x, comp.y, cw, ch), (
                f"TRAY-A overlaps part {comp.id}"
            )

    findings = run_checks(session.project, session.catalog)
    assert not [f for f in findings if f.check in {"device_overlap", "device_on_wire_duct"}]
    assert not [
        f for f in findings if f.check == "missing_panel" and any(t in f.message for t in expected_terminals)
    ]
    _assert_sheet_quality(session, panel.id, "reversing_motor_enclosure")

