"""Regression tests for wire_through_symbol avoidance and long middle-phase label knockouts."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.convert.flags import sheet_flags
from panelcad.core.geometry import Point
from panelcad.examples.dol import build_dol
from panelcad.render.label_avoid import clear_resolved_labels, resolve_labels
from panelcad.render.page import paint_sheet
from panelcad.render.pdf import sheet_to_pdf
from panelcad.render.svg import sheet_to_svg
from panelcad.render.wire_labels import wire_label_knockout_box
from panelcad.render.wiring import component_obstacle, route_sheet_wires
from tests.test_convert_multipage import (
    build_multipage_conveyor_iec,
    build_multipage_reversing_hoist_iec,
)
from tests.test_convert_standard import _convert


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _build_long_mid_phase_session() -> Session:
    s = build_dol()
    sh = s.sheet("power")
    rename = {
        "101": "CV1-101",
        "102": "CV1-105",
        "103": "CV1-108",
        "104": "M1_104",
        "105": "M1_105",
        "106": "M1_106",
    }
    for w in sh.wires:
        if w.number in rename:
            w.number = rename[w.number]
    return s


def test_wire_label_knockout_box_for_long_middle_and_short_phase_labels() -> None:
    _app()
    # Long middle-phase label centered over its own vertical conductor gets a tight knockout.
    long_pts = [Point(x=58.0, y=135.0), Point(x=58.0, y=165.0)]
    kb_long = wire_label_knockout_box(58.0, 152.0, "CV1-105", "middle", long_pts)
    assert kb_long is not None
    assert 48.0 < kb_long[0] < 58.0 < kb_long[2] < 68.0
    assert kb_long[1] < 152.0 < kb_long[3]

    # Same check for underscore variant M1_105.
    kb_under = wire_label_knockout_box(58.0, 152.0, "M1_105", "middle", long_pts)
    assert kb_under is not None
    assert 48.0 < kb_under[0] < 58.0 < kb_under[2] < 68.0

    # Normal 3-digit phase labels seated beside their conductors return None (no knockout).
    for text, x, align in (("102", 50.8, "start"), ("105", 60.8, "start"), ("108", 70.8, "start")):
        pts = [Point(x=x - 2.8, y=135.0), Point(x=x - 2.8, y=165.0)]
        assert wire_label_knockout_box(x, 152.0, text, align, pts) is None


def test_long_middle_phase_label_knockout_pdf_canvas_svg_and_dxf(tmp_path: Path) -> None:
    from panelcad.render.dxf import DxfPainter, draw_sheet_body
    import ezdxf

    _app()
    session = _build_long_mid_phase_session()
    sheet = session.sheet("power")
    clear_resolved_labels()
    resolved = resolve_labels(session.project, session.catalog, sheet, ladder=False)
    wire = next(w for w in sheet.wires if w.number == "CV1-105")
    pts = resolved.routes[wire.id]
    mx, my, malign = resolved.marks[wire.id]
    kb = wire_label_knockout_box(mx, my, "CV1-105", malign, pts)
    assert kb is not None
    wire_x = pts[0].x

    # 1. Print/PDF bitmap render: conductor line is present above & below knockout,
    #    and cleared inside the knockout padding band just above the text glyphs.
    scale = 10.0
    w_mm, h_mm = sheet.page.dimensions()
    pdf_img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
    pdf_img.fill(QColor("#ffffff"))
    p = QPainter(pdf_img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(scale, scale)
    paint_sheet(p, session.project, sheet, session.catalog, sheet_index=0, sheet_count=1)
    p.end()

    def _is_paper(img: QImage, x_mm: float, y_mm: float, paper_rgb: tuple[int, int, int]) -> bool:
        c = img.pixelColor(int(round(x_mm * scale)), int(round(y_mm * scale)))
        return (
            abs(c.red() - paper_rgb[0]) <= 12
            and abs(c.green() - paper_rgb[1]) <= 12
            and abs(c.blue() - paper_rgb[2]) <= 12
        )

    above_y = kb[1] - 0.8
    below_y = kb[3] + 0.8
    inside_pad_y = kb[1] + 0.15
    assert not _is_paper(pdf_img, wire_x, above_y, (255, 255, 255))
    assert not _is_paper(pdf_img, wire_x, below_y, (255, 255, 255))
    assert _is_paper(pdf_img, wire_x, inside_pad_y, (255, 255, 255))

    # Neighboring conductors remain continuous at the same Y.
    assert not _is_paper(pdf_img, wire_x - 10.0, inside_pad_y, (255, 255, 255))
    assert not _is_paper(pdf_img, wire_x + 10.0, inside_pad_y, (255, 255, 255))

    # Actual PDF file writes cleanly.
    pdf_path = tmp_path / "long_mid_phase.pdf"
    sheet_to_pdf(sheet, session.catalog, pdf_path, project=session.project)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 1000

    # 2. Qt canvas render: knockout also breaks the conductor behind CV1-105.
    from panelcad.gui.canvas import SchematicView

    session.set_active_sheet("power")
    view = SchematicView(session)
    try:
        canvas_img = QImage(
            int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32
        )
        canvas_img.fill(QColor("#f7f4ea"))
        cp = QPainter(canvas_img)
        cp.setRenderHint(QPainter.RenderHint.Antialiasing)
        view.scene.render(
            cp,
            QRectF(0, 0, canvas_img.width(), canvas_img.height()),
            QRectF(0, 0, w_mm, h_mm),
            Qt.AspectRatioMode.IgnoreAspectRatio,
        )
        cp.end()
        assert not _is_paper(canvas_img, wire_x, above_y, (247, 244, 234))
        assert not _is_paper(canvas_img, wire_x, below_y, (247, 244, 234))
        assert _is_paper(canvas_img, wire_x, inside_pad_y, (247, 244, 234))
    finally:
        view.release_scenes()
        view.close()

    # 3. SVG emits borderless knockout rect for over-wire label; DXF skips knockout.
    svg = sheet_to_svg(sheet, session.catalog, project=session.project)
    assert 'fill="#f7f4ea" stroke="none"' in svg

    doc = ezdxf.new("R2010")
    dxf_painter = DxfPainter(doc, flip_height=h_mm)
    hatches_before = len([e for e in doc.modelspace() if e.dxftype() == "HATCH"])
    dxf_painter.knockout_rect(kb[0], kb[1], kb[2] - kb[0], kb[3] - kb[1])
    hatches_after = len([e for e in doc.modelspace() if e.dxftype() == "HATCH"])
    assert hatches_after == hatches_before
    draw_sheet_body(dxf_painter, sheet, session.catalog, project=session.project)


def test_normal_three_digit_phase_labels_have_no_knockout_and_keep_order() -> None:
    _app()
    s = build_dol()
    sh = s.sheet("power")
    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False)
    xs = []
    for num in ("101", "102", "103"):
        wire = next(w for w in sh.wires if w.number == num)
        mx, my, malign = resolved.marks[wire.id]
        pts = resolved.routes[wire.id]
        assert wire_label_knockout_box(mx, my, num, malign, pts) is None
        xs.append(mx)
    assert xs == sorted(xs)


def test_roundtrip_offpage_and_seal_in_avoid_wire_through_symbol(tmp_path: Path) -> None:
    from panelcad.render.wire_labels import boxes_overlap

    # Conveyor round-trip: OP2 clears S2 and w22 routes cleanly above S2.
    conv = build_multipage_conveyor_iec(include_power_sheet=True)
    _convert(conv, "nema", tmp_path, "conv-nema")
    _convert(conv, "iec", tmp_path, "conv-iec-rt")
    cs2 = conv.sheet("s2")
    op2_box = component_obstacle(cs2, conv.catalog, cs2.component("OP2"), pad=0.0)
    s2_box = component_obstacle(cs2, conv.catalog, cs2.component("S2"), pad=0.0)
    assert not boxes_overlap(op2_box, s2_box, pad=0.5), (op2_box, s2_box)
    assert sheet_flags(conv, "s2") == []
    w22_pts = route_sheet_wires(cs2, conv.catalog, conv.project)["w22"]
    assert all(p.y <= s2_box[1] + 0.1 or p.x >= s2_box[2] - 0.1 for p in w22_pts)

    # Hoist round-trip: OP2 clears S2 and w12 routes cleanly above S2.
    hoist = build_multipage_reversing_hoist_iec()
    _convert(hoist, "nema", tmp_path, "hoist-nema")
    _convert(hoist, "iec", tmp_path, "hoist-iec-rt")
    hs2 = hoist.sheet("s2")
    h_op2_box = component_obstacle(hs2, hoist.catalog, hs2.component("OP2"), pad=0.0)
    h_s2_box = component_obstacle(hs2, hoist.catalog, hs2.component("S2"), pad=0.0)
    assert not boxes_overlap(h_op2_box, h_s2_box, pad=0.5), (h_op2_box, h_s2_box)
    assert sheet_flags(hoist, "s2") == []

    # Parallel seal-in contact wider than start pushbutton routes outside both bodies.
    s = Session.create("WideSealIn")
    sh = s.sheet()
    sh.drawing_style = "iec"
    sh.rail_hot = "L+"
    sh.rail_return = "0V"
    s.place("iec.operators.pb_no", ref="S1", x=60, y=77, rotation=90)
    s.place("iec.contactors.aux_no", ref="K1-13", x=77, y=77, rotation=90)
    s.place("iec.contactors.coil", ref="K1", x=60, y=135, rotation=90)
    s.wire("L+", "S1.13", net="L+")
    s.wire("L+", "K1-13.13", net="L+")
    s.wire("S1.14", "K1.A1", net="N1")
    s.wire("K1-13.14", "S1.14", net="N1")
    s.wire("K1.A2", "0V", net="0V")
    assert sheet_flags(s, sh.id) == []
    _convert(s, "nema", tmp_path, "seal-nema")
    assert all(sheet_flags(s, page.id) == [] for page in s.project.sheets)
    _convert(s, "iec", tmp_path, "seal-iec")
    assert all(sheet_flags(s, page.id) == [] for page in s.project.sheets)


def test_clean_iec_roundtrip_routes_keep_default_corners(tmp_path: Path) -> None:
    """Clean contact-top and drop-then-branch routes must not be detoured."""
    from panelcad.core.pin_geometry import pin_world
    from panelcad.render.junctions import junction_points, sheet_wire_nets

    def _pts_xy(pts: list[Point]) -> list[tuple[float, float]]:
        return [(round(float(p.x), 1), round(float(p.y), 1)) for p in pts]

    # Conveyor round-trip: w24, w17 on s2 and w29 on s3 keep their clean default corners.
    conv = build_multipage_conveyor_iec(include_power_sheet=True)
    _convert(conv, "nema", tmp_path, "conv-clean-nema")
    _convert(conv, "iec", tmp_path, "conv-clean-iec")

    cs2 = conv.sheet("s2")
    cs2_routes = route_sheet_wires(cs2, conv.catalog, conv.project)
    assert _pts_xy(cs2_routes["w24"]) == [(165.0, 103.0), (165.0, 160.0), (224.0, 160.0)]
    assert _pts_xy(cs2_routes["w17"]) == [(46.0, 89.0), (46.0, 100.0), (95.0, 100.0)]

    cs2_pins = [
        (*pin_world(comp, pin), comp.id)
        for comp in cs2.components
        for pin in conv.catalog.get(comp.library_id).pins
    ]
    cs2_dots = junction_points(cs2_routes, cs2_pins, wire_nets=sheet_wire_nets(cs2))
    assert not any(abs(x - 165.0) <= 0.5 and abs(y - 103.0) <= 0.5 for x, y in cs2_dots)

    cs3 = conv.sheet("s3")
    cs3_routes = route_sheet_wires(cs3, conv.catalog, conv.project)
    assert _pts_xy(cs3_routes["w29"]) == [(64.0, 67.0), (64.0, 80.0), (150.0, 80.0)]

    # Hoist round-trip: w12 on s2 and w18 / w22 on s3 run straight across the contact tops.
    hoist = build_multipage_reversing_hoist_iec()
    _convert(hoist, "nema", tmp_path, "hoist-clean-nema")
    _convert(hoist, "iec", tmp_path, "hoist-clean-iec")

    hs2 = hoist.sheet("s2")
    hs2_routes = route_sheet_wires(hs2, hoist.catalog, hoist.project)
    assert _pts_xy(hs2_routes["w12"]) == [(64.0, 60.0), (64.0, 65.0), (146.0, 65.0)]

    hs3 = hoist.sheet("s3")
    hs3_routes = route_sheet_wires(hs3, hoist.catalog, hoist.project)
    assert _pts_xy(hs3_routes["w18"]) == [(64.0, 67.0), (64.0, 85.0), (100.0, 85.0)]
    assert _pts_xy(hs3_routes["w22"]) == [(64.0, 67.0), (64.0, 85.0), (165.0, 85.0)]
