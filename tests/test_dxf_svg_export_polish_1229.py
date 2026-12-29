"""Regression tests for DXF and SVG export polish.

Covers:
1. DXF TEXT cap-height scaling so rail labels, device captions, wire numbers,
   and schematic tags match CAD geometry without overflowing boxes or colliding.
2. SVG small/fractional text rendering parity under Qt QSvgRenderer without
   integer font-size truncation while preserving SVG vector import roundtrip.
3. DXF door-layout CUTOUTS layer accuracy for round pilot lights, dual-NC
   E-stops, verified rectangular HMI cutouts (with corner radii), and unknown
   cutout gating.
"""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf
from ezdxf import units as dxf_units
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.pyqt import PyQtBackend
from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QGraphicsScene

from panelcad import Session
from panelcad.core.models import Component, Enclosure
from panelcad.importer.svg import read_svg
from panelcad.render.svg import SvgPainter

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_01 = REPO_ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
EX_02 = REPO_ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = REPO_ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"


def _qt_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _dxf_lw_boxes(doc: ezdxf.document.Drawing, layer: str) -> list[tuple[float, float, float, float]]:
    boxes: list[tuple[float, float, float, float]] = []
    for entity in doc.modelspace().query("LWPOLYLINE"):
        if entity.dxf.layer != layer:
            continue
        pts = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
        if len(pts) < 4:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes


def _rendered_dxf_text_boxes(
    doc: ezdxf.document.Drawing,
) -> list[tuple[str, str, tuple[float, float, float, float]]]:
    """Measure each DXF TEXT entity's rendered bounds via ezdxf's Qt drawing backend."""
    _qt_app()
    ctx = RenderContext(doc)
    out: list[tuple[str, str, tuple[float, float, float, float]]] = []
    for entity in doc.modelspace().query("TEXT"):
        scene = QGraphicsScene()
        backend = PyQtBackend()
        backend.set_scene(scene)
        frontend = Frontend(ctx, backend)
        frontend.draw_entity(entity, ctx.resolve_all(entity))
        rect = scene.itemsBoundingRect()
        out.append((entity.dxf.layer, entity.dxf.text, (rect.left(), rect.top(), rect.right(), rect.bottom())))
    return out


def _render_svg_to_image(svg_bytes: bytes, dpi: float = 200.0) -> QImage:
    _qt_app()
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    assert renderer.isValid()
    vb = renderer.viewBoxF()
    w_mm = vb.width() if vb.width() > 0 else 420.0
    h_mm = vb.height() if vb.height() > 0 else 297.0
    px_per_mm = dpi / 25.4
    w_px = max(1, int(round(w_mm * px_per_mm)))
    h_px = max(1, int(round(h_mm * px_per_mm)))
    img = QImage(w_px, h_px, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    renderer.render(painter, QRectF(0.0, 0.0, float(w_px), float(h_px)))
    painter.end()
    return img


def _dark_ink_bbox(img: QImage, x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    xs: list[int] = []
    ys: list[int] = []
    for y in range(max(0, y0), min(img.height(), y1)):
        for x in range(max(0, x0), min(img.width(), x1)):
            c = img.pixelColor(x, y)
            if c.red() < 160 and c.green() < 160 and c.blue() < 160:
                xs.append(x)
                ys.append(y)
    assert xs and ys, f"no dark ink found in ({x0}, {y0}, {x1}, {y1})"
    return (min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


# ---------------------------------------------------------------------------
# Defect 1: DXF TEXT cap-height scaling (rail/device/wire/frame non-overlap)
# ---------------------------------------------------------------------------


def test_dxf_enclosure_rail_label_and_device_captions_clear_boxes(tmp_path: Path) -> None:
    """True-scale panel DXF text fits inside device boxes and clears neighboring terminals."""
    s1 = Session.open(EX_01)
    dxf1 = s1.export_dxf(tmp_path / "01_enclosure.dxf", sheet_id="enclosure")
    doc1 = ezdxf.readfile(str(dxf1))
    assert int(doc1.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc1.audit().errors == []

    dev_boxes1 = _dxf_lw_boxes(doc1, "DEVICES")
    text_boxes1 = _rendered_dxf_text_boxes(doc1)

    # First narrow terminal block on the right of G1 (width ~5.2 mm).
    term_boxes1 = [b for b in dev_boxes1 if (b[2] - b[0]) < 8.0]
    assert term_boxes1
    first_term_left = min(b[0] for b in term_boxes1)

    rail_labels = [box for layer, txt, box in text_boxes1 if layer == "TEXT" and txt.startswith("r1")]
    assert len(rail_labels) == 1
    assert rail_labels[0][2] < first_term_left - 1.0, (
        f"DXF rail label right edge {rail_labels[0][2]:.2f} crashes into terminal strip at {first_term_left:.2f}"
    )

    # 02_vfd_plc enclosure: every horizontal caption stays inside its host device width.
    s2 = Session.open(EX_02)
    dxf2 = s2.export_dxf(tmp_path / "02_enclosure.dxf", sheet_id="enclosure")
    doc2 = ezdxf.readfile(str(dxf2))
    assert doc2.audit().errors == []
    dev_boxes2 = _dxf_lw_boxes(doc2, "DEVICES")
    text_boxes2 = _rendered_dxf_text_boxes(doc2)
    checked = 0
    for layer, txt, (tx0, ty0, tx1, ty1) in text_boxes2:
        if layer != "TEXT" or txt not in ("1489-M3C160", "3RT2027-1BB40", "LH5946-48-", "BX-DM1E-M-D"):
            continue
        tcx = (tx0 + tx1) / 2.0
        tcy = (ty0 + ty1) / 2.0
        host = next(
            (b for b in dev_boxes2 if b[0] <= tcx <= b[2] and b[1] <= tcy <= b[3]),
            None,
        )
        assert host is not None, f"no host DEVICES box for {txt!r}"
        assert tx0 >= host[0] - 0.2 and tx1 <= host[2] + 0.2, (
            f"DXF caption {txt!r} [{tx0:.2f}, {tx1:.2f}] overflows device box [{host[0]:.2f}, {host[2]:.2f}]"
        )
        checked += 1
    assert checked == 4


def test_dxf_schematic_wire_numbers_and_frame_stay_non_overlapping(tmp_path: Path) -> None:
    """Schematic DXF wire numbers do not collide and top tags stay inside the working frame."""
    # 02_vfd_plc control: wire marks 203 and 202 must stay separated.
    s2 = Session.open(EX_02)
    dxf2 = s2.export_dxf(tmp_path / "02_control.dxf", sheet_id="control")
    doc2 = ezdxf.readfile(str(dxf2))
    assert doc2.audit().errors == []
    marks2 = {
        txt: box
        for layer, txt, box in _rendered_dxf_text_boxes(doc2)
        if layer == "WIRE_NUMBERS" and txt in {"202", "203"}
    }
    assert set(marks2) == {"202", "203"}
    assert marks2["203"][2] < marks2["202"][0], (
        f"DXF wire numbers 203 and 202 collide: {marks2['203']} vs {marks2['202']}"
    )

    # 03_booster power: wire marks 14 and 15 must stay separated.
    s3 = Session.open(EX_03)
    dxf3_pwr = s3.export_dxf(tmp_path / "03_power.dxf", sheet_id="power")
    doc3_pwr = ezdxf.readfile(str(dxf3_pwr))
    assert doc3_pwr.audit().errors == []
    marks3 = {
        txt: box
        for layer, txt, box in _rendered_dxf_text_boxes(doc3_pwr)
        if layer == "WIRE_NUMBERS" and txt in {"14", "15"}
    }
    assert set(marks3) == {"14", "15"}
    assert marks3["14"][2] < marks3["15"][0], (
        f"DXF wire numbers 14 and 15 collide: {marks3['14']} vs {marks3['15']}"
    )

    # 03_booster control: S0 tag must not cross the inner working-frame top border.
    dxf3_ctrl = s3.export_dxf(tmp_path / "03_control.dxf", sheet_id="control")
    doc3_ctrl = ezdxf.readfile(str(dxf3_ctrl))
    assert doc3_ctrl.audit().errors == []
    # Working frame top on A3 landscape (297 mm high, MARGIN=8, ZONE=7) sits at Y = 282.0 in DXF Y-up.
    s0_entity = next(
        e for e in doc3_ctrl.modelspace().query("TEXT") if e.dxf.layer == "TEXT" and e.dxf.text == "S0"
    )
    ins = s0_entity.dxf.align_point if int(getattr(s0_entity.dxf, "halign", 0) or 0) else s0_entity.dxf.insert
    cap_top = float(ins[1]) + float(s0_entity.dxf.height)
    assert cap_top < 282.0, f"DXF S0 tag top {cap_top:.2f} crosses working-frame border at 282.0"


# ---------------------------------------------------------------------------
# Defect 2: SVG fractional / sub-2 mm text renders proportionally in QSvgRenderer
# ---------------------------------------------------------------------------


def test_svg_rendered_small_text_scales_proportionally_without_truncation(tmp_path: Path) -> None:
    """QSvgRenderer renders fractional/sub-2 mm SVG text linearly without int truncation."""
    painter = SvgPainter()
    painter.text(10.0, 12.0, "S2", 1.30, align="start")
    painter.text(25.0, 12.0, "S2", 1.90, align="start")
    painter.text(40.0, 12.0, "S2", 2.00, align="start")
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="20mm" viewBox="0 0 60 20">\n'
        + "\n".join(painter.parts)
        + "\n</svg>\n"
    )
    img = _render_svg_to_image(svg.encode("utf-8"), dpi=254.0)  # 10 px/mm
    _w13, h13 = _dark_ink_bbox(img, 80, 40, 220, 180)[2:]
    _w19, h19 = _dark_ink_bbox(img, 230, 40, 370, 180)[2:]
    _w20, h20 = _dark_ink_bbox(img, 380, 40, 560, 180)[2:]

    assert h19 > h13 * 1.25, f"1.9 mm text ({h19}px) collapsed toward 1.3 mm ({h13}px)"
    assert h19 >= h20 * 0.85, f"1.9 mm text ({h19}px) truncated sharply below 2.0 mm ({h20}px)"

    # Real shipped door sheet: S2 (~1.69 mm) should render at ~77% of S0 (2.2 mm), not ~50%.
    session = Session.open(EX_01)
    svg_path = session.export_svg(tmp_path / "door.svg", sheet_id="door")
    door_img = _render_svg_to_image(svg_path.read_bytes(), dpi=200.0)
    px_per_mm = 200.0 / 25.4
    # Tag anchors from 01_dol door layout (S0 at x=174.8, y=82.0; S2 at x=218.7, y=82.4).
    _, _, _, s0_h = _dark_ink_bbox(
        door_img,
        int(174.0 * px_per_mm),
        int(78.0 * px_per_mm),
        int(182.0 * px_per_mm),
        int(84.0 * px_per_mm),
    )
    _, _, _, s2_h = _dark_ink_bbox(
        door_img,
        int(218.0 * px_per_mm),
        int(78.0 * px_per_mm),
        int(226.0 * px_per_mm),
        int(84.5 * px_per_mm),
    )
    ratio = s2_h / float(max(1, s0_h))
    assert 0.68 <= ratio <= 0.88, f"door SVG S2/S0 rendered height ratio {ratio:.2f} (s2={s2_h}px, s0={s0_h}px)"

    # Vector SVG importer still extracts the exact door operator tags cleanly.
    tokens, _strokes, _meta = read_svg(svg_path)
    found = {str(tok.get("text") or "") for tok in tokens}
    assert {"S0", "S1", "S2", "H1", "H2"} <= found


# ---------------------------------------------------------------------------
# Defect 3: Door-layout DXF CUTOUTS geometry parity
# ---------------------------------------------------------------------------


def test_dxf_door_layout_pilot_lights_emit_round_cutouts(tmp_path: Path) -> None:
    """Round 22 mm door pilot lights emit circular CUTOUTS, never rectangular bezel boxes."""
    for path, expected_count in ((EX_01, 5), (EX_03, 7)):
        session = Session.open(path)
        dest = session.export_dxf(tmp_path / f"{path.stem}_door.dxf", sheet_id="door")
        doc = ezdxf.readfile(str(dest))
        assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
        assert doc.audit().errors == []
        cutout_entities = [e for e in doc.modelspace() if e.dxf.layer == "CUTOUTS"]
        circles = [e for e in cutout_entities if e.dxftype() == "CIRCLE"]
        polys = [e for e in cutout_entities if e.dxftype() == "LWPOLYLINE"]
        assert polys == [], f"{path.name} emitted rectangular CUTOUTS for round operators: {len(polys)}"
        assert len(circles) == expected_count
        for circle in circles:
            diam = float(circle.dxf.radius) * 2.0
            assert 21.5 <= diam <= 23.0, f"unexpected round cutout diameter {diam:.2f} mm"


def test_dxf_door_layout_hmi_uses_true_panel_cutout_not_outer_bezel(tmp_path: Path) -> None:
    """02_vfd_plc door DXF emits P1's verified 189.5x140 R3 opening and round holes for S0/H1/H2."""
    session = Session.open(EX_02)
    dest = session.export_dxf(tmp_path / "02_door.dxf", sheet_id="door")
    doc = ezdxf.readfile(str(dest))
    assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc.audit().errors == []

    cutout_entities = [e for e in doc.modelspace() if e.dxf.layer == "CUTOUTS"]
    circles = [e for e in cutout_entities if e.dxftype() == "CIRCLE"]
    polys = [e for e in cutout_entities if e.dxftype() == "LWPOLYLINE"]

    # S0 (dual-NC E-stop), S2, S1, S3, H1, H2 are all round 22 mm operators.
    assert len(circles) == 6, f"expected 6 round operator cutouts, got {len(circles)}"
    for circle in circles:
        diam = float(circle.dxf.radius) * 2.0
        assert 21.5 <= diam <= 23.0, f"unexpected operator cutout diameter {diam:.2f} mm"

    # P1 HMI uses its verified 189.5 x 140.0 mm R3 opening, not its 205.2 x 155.8 mm bezel.
    assert len(polys) == 1, f"expected 1 rectangular cutout (P1), got {len(polys)}"
    p1_poly = polys[0]
    pts = list(p1_poly.get_points("xyb"))
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    w_mm = max(xs) - min(xs)
    h_mm = max(ys) - min(ys)
    assert abs(w_mm - 189.5) < 0.25, f"P1 cutout width {w_mm:.2f} mm != 189.5 mm"
    assert abs(h_mm - 140.0) < 0.25, f"P1 cutout height {h_mm:.2f} mm != 140.0 mm"
    bulges = [float(p[2]) for p in pts if abs(float(p[2])) > 1e-4]
    assert len(bulges) == 4, f"expected 4 rounded R3 corner bulges on P1 cutout, got {len(bulges)}"
    expected_bulge = math.tan(math.pi / 8.0)
    assert all(abs(abs(b) - expected_bulge) < 1e-3 for b in bulges)


def test_dxf_door_layout_unknown_cutout_marks_unresolved_without_bezel_rect(tmp_path: Path) -> None:
    """A door HMI with an unknown cutout spec is flagged UNRESOLVED instead of inventing a bezel cut."""
    session = Session.create("Unknown HMI Cutout")
    session.add_sheet("door", kind="door_layout")
    door = session.sheet("door")
    door.enclosure = Enclosure(x=0.0, y=0.0, width_mm=600.0, height_mm=600.0, depth_mm=20.0, draw_scale=1.0)
    door.components.append(
        Component(
            id="P1",
            library_id="iec.hmi.panel_7in",
            x=150.0,
            y=120.0,
            properties={
                "width_mm": 205.2,
                "height_mm": 155.8,
                "depth_mm": 48.0,
                "mount": "door",
                "din_rail": False,
                "in_panel": True,
                "dim_source": "measured",
                "envelope_confirmed": True,
                "envelope_confirmed_width_mm": 205.2,
                "envelope_confirmed_height_mm": 155.8,
                "envelope_confirmed_depth_mm": 48.0,
                "envelope_confirmed_mount": "door",
            },
        )
    )
    dest = session.export_dxf(tmp_path / "unknown_hmi.dxf", sheet_id="door")
    doc = ezdxf.readfile(str(dest))
    assert doc.audit().errors == []
    cutout_entities = [e for e in doc.modelspace() if e.dxf.layer == "CUTOUTS"]
    assert cutout_entities == [], f"must not invent cutout for unknown HMI spec, got {cutout_entities}"
    texts = [e.dxf.text for e in doc.modelspace().query("TEXT") if e.dxf.layer == "TEXT"]
    assert any("UNRESOLVED" in t and "P1" in t for t in texts)
