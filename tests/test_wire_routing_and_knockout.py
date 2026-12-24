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


def _render_pdf_bitmap(session: Session, sheet, scale: float = 10.0) -> QImage:
    w_mm, h_mm = sheet.page.dimensions()
    img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(scale, scale)
    paint_sheet(p, session.project, sheet, session.catalog, sheet_index=0, sheet_count=1)
    p.end()
    return img


def _render_canvas_bitmap(session: Session, sheet_id: str, *, mode: str = "paper", scale: float = 10.0) -> QImage:
    from panelcad.gui.canvas import SchematicView
    from panelcad.theme import canvas_hex, get_canvas, push_screen_ink, reset_screen_ink, set_canvas

    orig = get_canvas()
    set_canvas(mode)
    try:
        session.set_active_sheet(sheet_id)
        sheet = session.sheet(sheet_id)
        w_mm, h_mm = sheet.page.dimensions()
        view = SchematicView(session)
        try:
            img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
            img.fill(QColor(str(canvas_hex("paper", mode))))
            cp = QPainter(img)
            cp.setRenderHint(QPainter.RenderHint.Antialiasing)
            tok = push_screen_ink(canvas_hex("ink", mode))
            try:
                view.scene.render(
                    cp,
                    QRectF(0, 0, img.width(), img.height()),
                    QRectF(0, 0, w_mm, h_mm),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                )
            finally:
                reset_screen_ink(tok)
            cp.end()
            return img
        finally:
            view.release_scenes()
            view.close()
    finally:
        set_canvas(orig)


def _pixel_is_paper(img: QImage, x_mm: float, y_mm: float, paper_rgb: tuple[int, int, int], scale: float = 10.0) -> bool:
    c = img.pixelColor(int(round(x_mm * scale)), int(round(y_mm * scale)))
    return (
        abs(c.red() - paper_rgb[0]) <= 12
        and abs(c.green() - paper_rgb[1]) <= 12
        and abs(c.blue() - paper_rgb[2]) <= 12
    )


def _has_ink_near(
    img: QImage,
    x_mm: float,
    y_mm: float,
    paper_rgb: tuple[int, int, int],
    *,
    radius_px: int = 2,
    scale: float = 10.0,
) -> bool:
    cx = int(round(x_mm * scale))
    cy = int(round(y_mm * scale))
    for dx in range(-radius_px, radius_px + 1):
        for dy in range(-radius_px, radius_px + 1):
            px, py = cx + dx, cy + dy
            if 0 <= px < img.width() and 0 <= py < img.height():
                c = img.pixelColor(px, py)
                if (
                    abs(c.red() - paper_rgb[0]) > 20
                    or abs(c.green() - paper_rgb[1]) > 20
                    or abs(c.blue() - paper_rgb[2]) > 20
                ):
                    return True
    return False


def test_short_t2_mark_near_symbol_border_never_erases_outline_or_wire() -> None:
    """Short terminal mark T2 near M1/OL1 borders never punches a gap in symbol outlines or phase wires."""
    from panelcad.render.painter import Painter, draw_wire_caption
    from panelcad.render.wire_labels import SheetKnockoutContext, mark_box

    _app()
    s = Session.create("ShortMarkNearBorder")
    sh = s.sheet()
    sh.drawing_style = "freeform"
    s.place("iec.contactors.ac3_9a", ref="M1", x=40.0, y=120.0, snap=False)
    s.place("iec.protection.overload_9a", ref="OL1", x=40.0, y=175.0, snap=False)
    s.wire("M1.T1", "OL1.1", number="T1")
    w_t2 = s.wire("M1.T2", "OL1.3", number="T2")
    s.wire("M1.T3", "OL1.5", number="T3")

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False)
    pts_t2 = resolved.routes[w_t2.id]
    at_t2 = resolved.marks[w_t2.id]

    # Short marks like T2 must never qualify for a knockout even when forced on-wire.
    assert wire_label_knockout_box(59.5, 182.5, "T2", "middle", pts_t2) is None
    assert wire_label_knockout_box(at_t2[0], at_t2[1], "T2", at_t2[2], pts_t2) is None

    # Placement keeps T2 off both M1's bottom border (y=182) and OL1's top border (y=183),
    # outside OL1's heater coil area (y=189..201), and unambiguously closer to its own
    # middle conductor (x in [58, 60]) than to either adjacent phase (50 or 68).
    t2_box = mark_box(at_t2[0], at_t2[1], "T2", align=at_t2[2])
    assert t2_box[3] < 181.8 or t2_box[1] > 183.2, (at_t2, t2_box)
    assert t2_box[3] < 188.5 or t2_box[1] > 201.5, (at_t2, t2_box)
    gap_own = max(0.0, t2_box[0] - 60.0, 58.0 - t2_box[2])
    gap_nbr = min(t2_box[0] - 50.0, 68.0 - t2_box[2])
    assert gap_own + 1.5 < gap_nbr, (at_t2, t2_box, gap_own, gap_nbr)

    # Real PDF bitmap render: M1 bottom border (y=182) and OL1 top border (y=183) stay continuous,
    # and all vertical phase leads at y=182.5 stay unbroken.
    pdf_img = _render_pdf_bitmap(s, sh, scale=10.0)
    for sample_x in (56.0, 57.5, 58.5, 59.5, 60.5, 61.5, 63.0):
        assert _has_ink_near(pdf_img, sample_x, 182.0, (255, 255, 255), radius_px=2), (
            f"M1 bottom border erased at x={sample_x}"
        )
        assert _has_ink_near(pdf_img, sample_x, 183.0, (255, 255, 255), radius_px=2), (
            f"OL1 top border erased at x={sample_x}"
        )
    for wire_x in (48.0, 50.0, 58.0, 60.0, 68.0, 70.0):
        assert _has_ink_near(pdf_img, wire_x, 182.5, (255, 255, 255), radius_px=2), (
            f"phase conductor erased at x={wire_x}"
        )

    # Real SVG output emits zero knockout rectangles.
    svg = sheet_to_svg(sh, s.catalog, project=s.project)
    assert 'fill="#f7f4ea" stroke="none"' not in svg

    # Real Qt canvas output preserves both borders and phase conductors across all themes.
    canvas_img = _render_canvas_bitmap(s, sh.id, mode="paper", scale=10.0)
    for sample_x in (56.0, 58.0, 59.5, 61.0, 63.0):
        assert _has_ink_near(canvas_img, sample_x, 182.0, (247, 244, 234), radius_px=2)
        assert _has_ink_near(canvas_img, sample_x, 183.0, (247, 244, 234), radius_px=2)

    # Defense-in-depth: even forcing draw_wire_caption directly onto the border emits zero knockouts.
    knockouts: list[tuple[float, float, float, float]] = []

    class _SpyPainter(Painter):
        def set_stroke(self, color: str, width: float) -> None: ...
        def set_fill(self, color: str | None) -> None: ...
        def rect(self, x: float, y: float, w: float, h: float) -> None: ...
        def line(self, x1: float, y1: float, x2: float, y2: float) -> None: ...
        def circle(self, x: float, y: float, r: float) -> None: ...
        def polyline(self, points: list[tuple[float, float]]) -> None: ...
        def text(self, x: float, y: float, text: str, size: float, align: str = "middle", rotate: float = 0, *, bold: bool = False) -> None: ...
        def knockout_rect(self, x: float, y: float, w: float, h: float) -> None:
            knockouts.append((x, y, w, h))

    kctx = SheetKnockoutContext(sh, s.catalog, resolved.routes, project=s.project, ladder=False)
    draw_wire_caption(_SpyPainter(), w_t2, pts_t2, at=(59.5, 182.5, "middle"), spec="", knockout_ctx=kctx)
    assert knockouts == []


def test_wide_safety_label_near_adjacent_wire_and_block_border_never_erases_ink() -> None:
    """Wide SAFETY_OUT_CH2 near an adjacent wire and PLC1 block border never knocks out either."""
    from panelcad.render.wire_labels import SheetKnockoutContext

    _app()
    s = Session.create("WideSafetyLabel")
    sh = s.sheet()
    sh.drawing_style = "freeform"
    s.place("iec.relays.safety_24vdc", ref="CR1", x=100.0, y=70.0, snap=False)
    s.place("iec.plc.compact_16dio", ref="PLC1", x=190.0, y=60.0, snap=False)
    # PLC1 outer border rect is at local x=8 (world x=198), y=6..74 (world y=66..134).
    s.wire("CR1.13", "PLC1.I0_0", number="SAFETY_OUT_CH1")
    w_ch2 = s.wire("CR1.23", "PLC1.I0_1", number="SAFETY_OUT_CH2")
    # Adjacent vertical-branch wire running right in the gap next to SAFETY_OUT_CH2.
    w_adj = s.wire("CR1.24", "PLC1.I0_3", number="AUX_RET")

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False)
    pts_ch2 = resolved.routes[w_ch2.id]
    pts_adj = resolved.routes[w_adj.id]

    # Context-aware knockout check blocks any knockout overlapping PLC1 border or the adjacent wire,
    # even if forced directly over a vertical segment right next to PLC1's left border (x=198).
    kctx = SheetKnockoutContext(
        sh,
        s.catalog,
        resolved.routes,
        project=s.project,
        ladder=False,
        marks=resolved.marks,
        tags=resolved.tags,
    )
    assert kctx.knockout_box(w_ch2, resolved.marks[w_ch2.id], "SAFETY_OUT_CH2", pts_ch2) is None
    forced_vert = [Point(x=185.0, y=80.0), Point(x=185.0, y=125.0)]
    # Centered at (188, 104), SAFETY_OUT_CH2 (~21 mm wide) reaches x=198.5 (PLC1 left border at 198).
    assert kctx.knockout_box(w_ch2, (188.0, 104.0, "middle"), "SAFETY_OUT_CH2", forced_vert) is None
    # Centered over a vertical segment next to the adjacent wire (away from PLC1) is also blocked.
    adj_vert_x = next(
        (a.x + b.x) * 0.5
        for a, b in zip(pts_adj, pts_adj[1:])
        if abs(a.x - b.x) <= 0.4 and abs(b.y - a.y) >= 4.0
    )
    adj_mid_y = next(
        (a.y + b.y) * 0.5
        for a, b in zip(pts_adj, pts_adj[1:])
        if abs(a.x - b.x) <= 0.4 and abs(b.y - a.y) >= 4.0
    )
    nearby_vert = [Point(x=adj_vert_x - 3.0, y=adj_mid_y - 20.0), Point(x=adj_vert_x - 3.0, y=adj_mid_y + 20.0)]
    assert (
        kctx.knockout_box(w_ch2, (adj_vert_x - 3.0, adj_mid_y, "middle"), "SAFETY_OUT_CH2", nearby_vert)
        is None
    )

    # SVG emits zero knockout rects on this sheet.
    svg = sheet_to_svg(sh, s.catalog, project=s.project)
    assert 'fill="#f7f4ea" stroke="none"' not in svg

    # Real PDF bitmap render: PLC1's black left border (x=198, y=70..130) and the adjacent
    # vertical segment of w_adj stay 100% continuous with zero erased gaps.
    pdf_img = _render_pdf_bitmap(s, sh, scale=10.0)
    for sample_y in range(72, 130, 3):
        assert _has_ink_near(pdf_img, 198.0, float(sample_y), (255, 255, 255), radius_px=2), (
            f"PLC1 left border erased at y={sample_y}"
        )
    adj_vert = next(
        (a, b) for a, b in zip(pts_adj, pts_adj[1:]) if abs(a.x - b.x) <= 0.4 and abs(b.y - a.y) >= 4.0
    )
    vx = (adj_vert[0].x + adj_vert[1].x) * 0.5
    vy0, vy1 = min(adj_vert[0].y, adj_vert[1].y), max(adj_vert[0].y, adj_vert[1].y)
    for step in range(1, 8):
        sy = vy0 + (vy1 - vy0) * step / 8.0
        assert _has_ink_near(pdf_img, vx, sy, (255, 255, 255), radius_px=2), (
            f"Adjacent wire erased at ({vx}, {sy})"
        )

    # Real Qt canvas render also keeps PLC1 border and adjacent wire intact.
    canvas_img = _render_canvas_bitmap(s, sh.id, mode="paper", scale=10.0)
    for sample_y in range(72, 130, 6):
        assert _has_ink_near(canvas_img, 198.0, float(sample_y), (247, 244, 234), radius_px=2)
    for step in range(1, 8):
        sy = vy0 + (vy1 - vy0) * step / 8.0
        assert _has_ink_near(canvas_img, vx, sy, (247, 244, 234), radius_px=2)


def test_long_middle_phase_labels_cv1_105_and_m1_105_across_themes_pdf_and_svg() -> None:
    """CV1-105 and M1_105 stay readable with safe knockouts across PDF, SVG, and paper/white/dark canvas."""
    _app()
    session = _build_long_mid_phase_session()
    sheet = session.sheet("power")
    clear_resolved_labels()
    resolved = resolve_labels(session.project, session.catalog, sheet, ladder=False)

    targets = []
    for num in ("CV1-105", "M1_105"):
        wire = next(w for w in sheet.wires if w.number == num)
        pts = resolved.routes[wire.id]
        mx, my, malign = resolved.marks[wire.id]
        kb = wire_label_knockout_box(mx, my, num, malign, pts)
        assert kb is not None, (num, (mx, my, malign))
        targets.append((num, wire, pts, (mx, my, malign), kb))

    # SVG emits exactly two borderless knockout rects (CV1-105 and M1_105 only).
    svg = sheet_to_svg(sheet, session.catalog, project=session.project)
    assert svg.count('fill="#f7f4ea" stroke="none"') == 2

    # PDF bitmap: both CV1-105 and M1_105 clear their own conductor, have readable glyph ink,
    # and keep neighbouring phase conductors (wire_x +/- 10) unbroken.
    pdf_img = _render_pdf_bitmap(session, sheet, scale=10.0)
    for num, _wire, pts, (mx, my, _malign), kb in targets:
        top_x = pts[0].x
        bot_x = pts[-1].x
        inside_top_y = kb[1] + 0.15
        inside_bot_y = kb[3] - 0.15
        assert _pixel_is_paper(pdf_img, top_x, inside_top_y, (255, 255, 255)), num
        assert _pixel_is_paper(pdf_img, bot_x, inside_bot_y, (255, 255, 255)), num
        assert not _pixel_is_paper(pdf_img, top_x - 10.0, inside_top_y, (255, 255, 255)), num
        assert not _pixel_is_paper(pdf_img, top_x + 10.0, inside_top_y, (255, 255, 255)), num
        assert not _pixel_is_paper(pdf_img, bot_x - 10.0, inside_bot_y, (255, 255, 255)), num
        assert not _pixel_is_paper(pdf_img, bot_x + 10.0, inside_bot_y, (255, 255, 255)), num
        # Glyph ink is visibly painted inside the label text band.
        assert any(
            _has_ink_near(pdf_img, mx + dx, my - 0.8, (255, 255, 255), radius_px=1)
            for dx in (-2.5, -1.0, 0.0, 1.0, 2.5)
        ), f"Missing readable glyph ink for {num}"

    # Qt canvas across paper, white, and dark themes: knockouts match sheet paper color,
    # break only the middle phase, keep neighbours continuous, and render readable text ink.
    theme_papers = {
        "paper": (247, 244, 234),
        "white": (255, 255, 255),
        "dark": (42, 46, 52),
    }
    for mode, paper_rgb in theme_papers.items():
        c_img = _render_canvas_bitmap(session, "power", mode=mode, scale=10.0)
        for num, _wire, pts, (mx, my, _malign), kb in targets:
            top_x = pts[0].x
            bot_x = pts[-1].x
            inside_top_y = kb[1] + 0.15
            inside_bot_y = kb[3] - 0.15
            assert _pixel_is_paper(c_img, top_x, inside_top_y, paper_rgb), (mode, num)
            assert _pixel_is_paper(c_img, bot_x, inside_bot_y, paper_rgb), (mode, num)
            assert _has_ink_near(c_img, top_x - 10.0, inside_top_y, paper_rgb, radius_px=1), (mode, num)
            assert _has_ink_near(c_img, top_x + 10.0, inside_top_y, paper_rgb, radius_px=1), (mode, num)
            assert _has_ink_near(c_img, bot_x - 10.0, inside_bot_y, paper_rgb, radius_px=1), (mode, num)
            assert _has_ink_near(c_img, bot_x + 10.0, inside_bot_y, paper_rgb, radius_px=1), (mode, num)
            assert any(
                _has_ink_near(c_img, mx + dx, my - 0.8, paper_rgb, radius_px=1)
                for dx in (-2.5, -1.0, 0.0, 1.0, 2.5)
            ), (mode, num)


def test_cli_pdf_print_path_wide_safety_label_clears_adjacent_wire_and_block_border(
    tmp_path: Path,
) -> None:
    """Real CLI/PDF print path (seated_project) seats wide safety CH2 clearly without erasing wire or border."""
    import pymupdf

    from panelcad.core.signal_layout import seated_project
    from panelcad.render.wire_labels import SheetKnockoutContext, boxes_overlap, mark_box

    _app()
    s = Session.create("SafetyPrintPath")
    sh = s.sheet()
    sh.page.size = "TABLOID"
    sh.page.orientation = "landscape"
    s.place("iec.power.psu_24v_5a", ref="PS1", x=30.0, y=25.0, snap=False)
    s.place("iec.operators.estop_2nc", ref="ES1", x=40.0, y=80.0, snap=False)
    s.place("iec.operators.estop_2nc_v", ref="ES2", x=40.0, y=150.0, snap=False)
    s.place("iec.relays.safety_24vdc", ref="CR1", x=140.0, y=70.0, snap=False)
    s.place("iec.plc.compact_16dio", ref="PLC1", x=250.0, y=60.0, snap=False)
    s.place("iec.connection.ground", ref="PE1", x=120.0, y=220.0, snap=False)

    s.wire("PS1.plus", "ES1.11", number="SAFE_IN_CH1")
    s.wire("ES1.12", "CR1.S12", number="SAFE_IN_CH1_RET")
    s.wire("PS1.plus", "ES1.21", number="SAFE_IN_CH2")
    s.wire("ES1.22", "CR1.S22", number="SAFE_IN_CH2_RET")
    s.wire("CR1.13", "PLC1.I0_0", number="SAFETY_OUT_CH1_LONG")
    w_ch2 = s.wire("CR1.23", "PLC1.I0_1", number="SAFETY_OUT_CH2_LONG")
    w_ret = s.wire("PS1.minus", "CR1.A2", number="0VDC")
    s.wire("PS1.PE", "PE1.A", number="PE")

    # Exercise the real CLI export_pdf path (which runs seated_project).
    pdf_path = tmp_path / "safety_cli.pdf"
    s.export_pdf(pdf_path)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 1000

    printed = seated_project(s.project, s.catalog)
    psh = printed.sheets[0]
    clear_resolved_labels()
    resolved = resolve_labels(printed, s.catalog, psh, ladder=False, sheet_no=1)
    at_ch2 = resolved.marks[w_ch2.id]
    pts_ch2 = resolved.routes[w_ch2.id]
    pts_ret = resolved.routes[w_ret.id]
    ch2_box = mark_box(at_ch2[0], at_ch2[1], "SAFETY_OUT_CH2_LONG", align=at_ch2[2])

    # Zero knockouts emitted for w_ch2 (horizontal/Z signal route and clear seat).
    kctx = SheetKnockoutContext(
        psh,
        s.catalog,
        resolved.routes,
        project=printed,
        ladder=False,
        marks=resolved.marks,
        specs=resolved.specs or {},
        tags=resolved.tags,
    )
    assert kctx.knockout_box(w_ch2, at_ch2, "SAFETY_OUT_CH2_LONG", pts_ch2) is None

    # CH2 label clears the PLC1 block border and any adjacent vertical return wire.
    plc1 = psh.component("PLC1")
    plc1_left_border_x = plc1.x + 8.0
    assert ch2_box[2] < plc1_left_border_x - 0.5, (at_ch2, ch2_box, plc1_left_border_x)
    for a, b in zip(pts_ret, pts_ret[1:]):
        if abs(a.x - b.x) <= 0.4 and abs(b.y - a.y) >= 10.0:
            seg_box = (min(a.x, b.x) - 0.3, min(a.y, b.y), max(a.x, b.x) + 0.3, max(a.y, b.y))
            assert not boxes_overlap(ch2_box, seg_box), (at_ch2, ch2_box, (a, b))

    # Rasterize the real CLI PDF with PyMuPDF and verify PLC1 left border and adjacent wire are continuous.
    doc = pymupdf.open(str(pdf_path))
    try:
        pix = doc[0].get_pixmap(dpi=300)
        px_per_mm = 300.0 / 25.4
        pdf_img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
    finally:
        doc.close()

    plc_y0 = plc1.y + 8.0
    plc_y1 = plc1.y + 72.0
    for step in range(1, 20):
        sy = plc_y0 + (plc_y1 - plc_y0) * step / 20.0
        assert _has_ink_near(pdf_img, plc1_left_border_x, sy, (255, 255, 255), radius_px=3, scale=px_per_mm), (
            f"PLC1 left border erased in CLI PDF at y={sy}"
        )

    # SVG and Qt canvas on the seated sheet also emit zero knockouts and keep PLC1 border continuous.
    svg = sheet_to_svg(psh, s.catalog, project=printed)
    assert 'fill="#f7f4ea" stroke="none"' not in svg
    seated_sess = Session(printed, s.catalog)
    canvas_img = _render_canvas_bitmap(seated_sess, psh.id, mode="paper", scale=10.0)
    for step in range(1, 15):
        sy = plc_y0 + (plc_y1 - plc_y0) * step / 15.0
        assert _has_ink_near(canvas_img, plc1_left_border_x, sy, (247, 244, 234), radius_px=2)


def test_original_hoist_s2_w12_keeps_clean_default_route() -> None:
    """Original (unconverted) hoist IEC s2 w12 keeps its clean 3-point route without 1 mm end jogs."""
    from panelcad.render.wiring import clear_route_cache

    clear_route_cache()
    hoist = build_multipage_reversing_hoist_iec()
    hs2 = hoist.sheet("s2")
    routes = route_sheet_wires(hs2, hoist.catalog, hoist.project)
    pts = [(round(float(p.x), 1), round(float(p.y), 1)) for p in routes["w12"]]
    assert pts == [(64.0, 67.0), (64.0, 65.0), (146.0, 65.0)], pts


def test_clear_offpage_overlaps_avoids_colliding_with_other_offpage_arrow() -> None:
    """Nudging an off-page arrow clear of a symbol must never land it on another off-page arrow."""
    from panelcad.convert.layout_convert import _clear_offpage_overlaps
    from panelcad.render.wire_labels import boxes_overlap

    s = Session.create("OffpageNoCollide")
    sh = s.sheet()
    sh.drawing_style = "iec"
    sh.rail_hot = "L+"
    sh.rail_return = "0V"

    # Place S2 at y=90..114, OP1 overlapping S2 at y=62..94 (ideal upward nudge: y=53..85),
    # and OP2 cleanly above OP1 at y=26..58 so OP1 and OP2 do NOT overlap initially,
    # yet nudging OP1 into y=53..85 WOULD collide with OP2 if OP2 were excluded from other_boxes.
    s.place("iec.operators.pb_no", ref="S2", x=70.0, y=90.0, rotation=90, snap=False)
    op1 = s.place("iec.connection.offpage_from", ref="OP1", x=70.0, y=62.0, rotation=90, snap=False)
    op2 = s.place("iec.connection.offpage_from", ref="OP2", x=70.0, y=26.0, rotation=90, snap=False)
    s.wire("OP1.A", "S2.13", net="N1")

    op1_box_before = component_obstacle(sh, s.catalog, op1, pad=0.0)
    op2_box_before = component_obstacle(sh, s.catalog, op2, pad=0.0)
    assert not boxes_overlap(op1_box_before, op2_box_before, pad=0.5), (op1_box_before, op2_box_before)

    _clear_offpage_overlaps(s, sh)
    op1_box_after = component_obstacle(sh, s.catalog, op1, pad=0.0)
    op2_box_after = component_obstacle(sh, s.catalog, op2, pad=0.0)
    assert not boxes_overlap(op1_box_after, op2_box_after, pad=0.0), (
        op1_box_after,
        op2_box_after,
    )

    # When OP2 is shifted aside horizontally, OP1 nudges cleanly clear of S2 without hitting OP2.
    s2 = Session.create("OffpageClearAside")
    sh2 = s2.sheet()
    sh2.drawing_style = "iec"
    sh2.rail_hot = "L+"
    sh2.rail_return = "0V"
    s2.place("iec.operators.pb_no", ref="S2", x=70.0, y=65.0, rotation=90, snap=False)
    op1b = s2.place("iec.connection.offpage_from", ref="OP1", x=70.0, y=35.0, rotation=90, snap=False)
    op2b = s2.place("iec.connection.offpage_from", ref="OP2", x=120.0, y=28.0, rotation=90, snap=False)
    s2.wire("OP1.A", "S2.13", net="N1")
    _clear_offpage_overlaps(s2, sh2)
    s2_box = component_obstacle(sh2, s2.catalog, sh2.component("S2"), pad=0.0)
    op1b_box = component_obstacle(sh2, s2.catalog, op1b, pad=0.0)
    op2b_box = component_obstacle(sh2, s2.catalog, op2b, pad=0.0)
    assert not boxes_overlap(op1b_box, s2_box, pad=0.5), (op1b_box, s2_box)
    assert not boxes_overlap(op1b_box, op2b_box, pad=0.1), (op1b_box, op2b_box)


def test_canvas_and_print_knockout_geometry_match_near_wire_hop() -> None:
    """Qt canvas WireItem and print/SVG draw_sheet_body compute identical knockouts even with a crossing hop."""
    from panelcad.gui.canvas import SchematicView
    from panelcad.gui.canvas_items import WireItem
    from panelcad.render.contents import draw_sheet_body
    from panelcad.render.crossings import hop_routes
    from panelcad.render.painter import Painter

    _app()

    def _collect_print_and_canvas_knockouts(
        sess: Session, sheet_id: str
    ) -> tuple[list[tuple[float, float, float, float]], list[tuple[float, float, float, float]]]:
        sh = sess.sheet(sheet_id)
        clear_resolved_labels()
        print_knockouts: list[tuple[float, float, float, float]] = []

        class _SpyPainter(Painter):
            def set_stroke(self, color: str, width: float) -> None: ...
            def set_fill(self, color: str | None) -> None: ...
            def rect(self, x: float, y: float, w: float, h: float) -> None: ...
            def line(self, x1: float, y1: float, x2: float, y2: float) -> None: ...
            def circle(self, x: float, y: float, r: float) -> None: ...
            def polyline(self, points: list[tuple[float, float]]) -> None: ...
            def text(self, x: float, y: float, text: str, size: float, align: str = "middle", rotate: float = 0, *, bold: bool = False) -> None: ...
            def knockout_rect(self, x: float, y: float, w: float, h: float) -> None:
                print_knockouts.append((round(x, 4), round(y, 4), round(x + w, 4), round(y + h, 4)))

        draw_sheet_body(_SpyPainter(), sh, sess.catalog, project=sess.project)

        sess.set_active_sheet(sheet_id)
        view = SchematicView(sess)
        try:
            canvas_knockouts: list[tuple[float, float, float, float]] = []
            for item in view.scene.items():
                if isinstance(item, WireItem):
                    rect = item._label_knockout_rect()
                    if rect is not None:
                        canvas_knockouts.append(
                            (
                                round(rect.left(), 4),
                                round(rect.top(), 4),
                                round(rect.right(), 4),
                                round(rect.bottom(), 4),
                            )
                        )
        finally:
            view.release_scenes()
            view.close()
        return sorted(print_knockouts), sorted(canvas_knockouts)

    # 1. Long middle-phase labels (CV1-105, M1_105) have exact knockout parity between print/SVG and canvas.
    dol_sess = _build_long_mid_phase_session()
    p_dol, c_dol = _collect_print_and_canvas_knockouts(dol_sess, "power")
    assert len(p_dol) == 2
    assert c_dol == p_dol, (c_dol, p_dol)

    # 2. Synthetic 3-phase run with a real horizontal crossing hop right across the vertical column.
    s = Session.create("HopParity")
    sh = s.sheet()
    sh.drawing_style = "freeform"
    s.place("iec.contactors.ac3_9a", ref="K1", x=40.0, y=40.0, snap=False)
    s.place("iec.loads.motor_3ph", ref="MTR1", x=42.0, y=150.0, snap=False)
    s.wire("K1.T1", "MTR1.U1", number="MTR1_104")
    s.wire("K1.T2", "MTR1.V1", number="MTR1_105")
    s.wire("K1.T3", "MTR1.W1", number="MTR1_106")
    s.place("iec.terminals.feed_through", ref="X1", x=20.0, y=120.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X2", x=100.0, y=120.0, snap=False)
    w_hop = s.wire("X1.B", "X2.A", number="AUX_HOP")
    w_hop.points = [Point(x=35.0, y=130.0), Point(x=95.0, y=130.0)]
    clear_resolved_labels()

    routes_hop = route_sheet_wires(sh, s.catalog, project=s.project)
    hopped = hop_routes(routes_hop)
    assert any(
        len(hopped.get(wid) or []) > len(pts)
        for wid, pts in routes_hop.items()
    ), "expected at least one crossing hop on sheet"

    p_hop, c_hop = _collect_print_and_canvas_knockouts(s, sh.id)
    assert c_hop == p_hop, (c_hop, p_hop)


def test_wire_spec_knockout_does_not_erase_wire_number_descenders() -> None:
    """When a vertical wire draws both a mark and a spec with knockouts, knockouts paint before both texts."""
    _app()
    s = Session.create("SpecKnockoutOrder")
    s.set_title_block(standard="IEC")
    sh = s.sheet()
    sh.title = "Power"
    s.place("iec.breakers.mcb_3p_32a", ref="Q1", x=60.0, y=30.0, snap=False)
    s.place("iec.contactors.ac3_9a", ref="K1", x=60.0, y=130.0, snap=False)
    s.wire("Q1.2", "K1.L1", number="CV1_101", gauge="14 AWG", color="BLK")
    w2 = s.wire("Q1.4", "K1.L2", number="M1_105", gauge="12 AWG", color="RED")
    s.wire("Q1.6", "K1.L3", number="CV1_103", gauge="14 AWG", color="BLU")

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False)
    mx, my, malign = resolved.marks[w2.id]
    assert malign == "middle"
    assert (resolved.specs or {}).get(w2.id) == "RED 12 AWG"

    # 1. SVG order: neither knockout rect may be emitted after the mark text.
    svg = sheet_to_svg(sh, s.catalog, project=s.project)
    idx_mark = svg.find(">M1_105</text>")
    idx_spec = svg.find(">RED 12 AWG</text>")
    assert idx_mark != -1 and idx_spec != -1
    assert 'fill="#f7f4ea" stroke="none" />' not in svg[idx_mark:idx_spec]

    # 2. PDF/print render: underscore descender pixels of M1_105 must remain intact.
    def _count_descender_ink(session: Session) -> int:
        clear_resolved_labels()
        res = resolve_labels(session.project, session.catalog, session.sheet(), ladder=False)
        x0, y0, _align = res.marks[w2.id]
        scale = 20.0
        w_mm, h_mm = session.sheet().page.dimensions()
        img = QImage(int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32)
        img.fill(QColor("#ffffff"))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(scale, scale)
        paint_sheet(painter, session.project, session.sheet(), session.catalog, sheet_index=0, sheet_count=1)
        painter.end()
        dark = 0
        for y_px in range(int(round((y0 + 0.22) * scale)), int(round((y0 + 0.55) * scale)) + 1):
            for x_px in range(int(round((x0 - 4.0) * scale)), int(round((x0 + 4.0) * scale)) + 1):
                c = img.pixelColor(x_px, y_px)
                if c.red() < 200 or c.green() < 200 or c.blue() < 200:
                    dark += 1
        return dark

    dark_with_spec = _count_descender_ink(s)
    w2.gauge = ""
    w2.color = ""
    dark_without_spec = _count_descender_ink(s)
    assert dark_without_spec > 20
    assert dark_with_spec >= int(dark_without_spec * 0.8), (
        f"spec knockout erased wire-number descenders: with_spec={dark_with_spec}, without_spec={dark_without_spec}"
    )


def test_wire_label_knockout_does_not_erase_ladder_or_iec_rails() -> None:
    """Wire-label knockouts must never erase painted ladder (L1/L2) or IEC (L+/L-) power rails,
    and labels must relocate so rail ink never overlaps label text.
    """
    import re

    from panelcad.core.ladder import rail_geometry
    from panelcad.render.label_avoid import anchor_on_route
    from panelcad.render.titleblock import RAIL_STROKE, working_rect
    from panelcad.render.wire_labels import (
        SheetKnockoutContext,
        boxes_overlap,
        drawn_mark_box,
        mark_box,
    )

    _app()
    half_rail = RAIL_STROKE * 0.5

    def _render_at_scale(sess: Session, target_sheet, *, scale: float = 10.0) -> QImage:
        w_mm, h_mm = target_sheet.page.dimensions()
        out_img = QImage(
            int(round(w_mm * scale)), int(round(h_mm * scale)), QImage.Format.Format_ARGB32
        )
        out_img.fill(QColor("#ffffff"))
        pt = QPainter(out_img)
        pt.setRenderHint(QPainter.RenderHint.Antialiasing)
        pt.scale(scale, scale)
        paint_sheet(pt, sess.project, target_sheet, sess.catalog, sheet_index=0, sheet_count=1)
        pt.end()
        return out_img

    def _count_dark_pixels(
        image: QImage, box: tuple[float, float, float, float], *, scale: float = 10.0
    ) -> int:
        x0 = max(0, int(round(box[0] * scale)))
        y0 = max(0, int(round(box[1] * scale)))
        x1 = min(image.width() - 1, int(round(box[2] * scale)))
        y1 = min(image.height() - 1, int(round(box[3] * scale)))
        dark = 0
        for py in range(y0, y1 + 1):
            for px in range(x0, x1 + 1):
                c = image.pixelColor(px, py)
                if c.red() < 220 or c.green() < 220 or c.blue() < 220:
                    dark += 1
        return dark

    # 1. Ladder sheet: vertical wire 3 mm beside L1 squeezed by a controller body on the right.
    s = Session.create("LadderRailGuard")
    s.set_title_block(standard="NEMA/ANSI")
    sh = s.sheet()
    sh.drawing_style = "ladder"
    rg = rail_geometry(sh, s.project)
    assert rg is not None and rg.kind == "ladder"
    s.place("nema.terminals.feed_through", ref="X1A", x=rg.left + 3.0, y=60.0, snap=False)
    s.place("nema.terminals.feed_through", ref="X1B", x=rg.left + 3.0, y=140.0, snap=False)
    s.place("nema.plc.motion_controller", ref="PLC1", x=rg.left + 10.0, y=75.0, snap=False)
    w = s.wire("X1A.A", "X1B.A", number="CTRL-101")
    clear_resolved_labels()

    routes = route_sheet_wires(sh, s.catalog, project=s.project)
    pts = routes[w.id]
    mid_x = pts[0].x
    mid_y = (pts[0].y + pts[-1].y) * 0.5
    ctx = SheetKnockoutContext(sh, s.catalog, routes, project=s.project, ladder=True)
    assert ctx.knockout_box(w, (mid_x, mid_y, "middle"), "CTRL-101", pts) is None

    svg = sheet_to_svg(sh, s.catalog, project=s.project)
    ko_rects = re.findall(
        r'<rect x="([^"]+)" y="([^"]+)" width="([^"]+)" height="([^"]+)" fill="#f7f4ea" stroke="none" />',
        svg,
    )
    for rx, _ry, rw, _rh in ko_rects:
        assert not (float(rx) - 0.7 <= rg.left <= float(rx) + float(rw) + 0.7), ko_rects

    # Resolved CTRL-101 label must stay beside its wire, inside working_rect, and clear of L1/L2 rail bands.
    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=True)
    at = resolved.marks[w.id]
    label_box = drawn_mark_box(at[0], at[1], "CTRL-101", at[2])
    full_box = mark_box(at[0], at[1], "CTRL-101", align=at[2])
    l1_band = (rg.left - half_rail, rg.top, rg.left + half_rail, rg.bottom)
    l2_band = (rg.right - half_rail, rg.top, rg.right + half_rail, rg.bottom)
    assert not boxes_overlap(label_box, l1_band, pad=0.25), (at, label_box, l1_band)
    assert not boxes_overlap(full_box, l1_band, pad=0.25), (at, full_box, l1_band)
    assert not boxes_overlap(label_box, l2_band, pad=0.25), (at, label_box, l2_band)
    wx, wy, ww, wh = working_rect(sh)
    assert wx + 0.2 <= label_box[0] and label_box[2] <= wx + ww - 0.2, (label_box, (wx, wy, ww, wh))
    assert wy + 0.2 <= label_box[1] and label_box[3] <= wy + wh - 0.2, (label_box, (wx, wy, ww, wh))
    assert anchor_on_route(at[0], at[1], pts), (at, pts)

    # Print/PDF bitmap render: L1 rail must stay dark ink all along the label band,
    # AND CTRL-101 text ink must sit on clean white paper with zero rail/wire/symbol ink behind it.
    scale = 10.0
    img = _render_at_scale(s, sh, scale=scale)
    sample_ys = (
        104.0,
        108.0,
        109.0,
        110.0,
        label_box[1],
        (label_box[1] + label_box[3]) * 0.5,
        label_box[3],
    )
    for y_mm in sample_ys:
        c = img.pixelColor(int(round(rg.left * scale)), int(round(y_mm * scale)))
        assert c.red() < 80 and c.green() < 80 and c.blue() < 80, (
            f"L1 rail erased at y={y_mm}: rgb=({c.red()},{c.green()},{c.blue()})"
        )
    # Render identical sheet without the CTRL-101 label text: zero dark ink may lie inside label_box.
    saved_num = w.number
    try:
        w.number = ""
        clear_resolved_labels()
        img_bg = _render_at_scale(s, sh, scale=scale)
    finally:
        w.number = saved_num
        clear_resolved_labels()
    bg_dark = _count_dark_pixels(img_bg, label_box, scale=scale)
    fg_dark = _count_dark_pixels(img, label_box, scale=scale)
    assert bg_dark == 0, f"Rail/wire/symbol ink overlaps CTRL-101 label box {label_box}: bg_dark={bg_dark}"
    assert fg_dark >= 60, f"CTRL-101 glyph ink missing inside {label_box}: fg_dark={fg_dark}"

    # 2. IEC column sheet: knockout must not cross horizontal top L+ rail, and CTRL-201 stays clear of L+.
    s_iec = Session.create("IecRailGuard")
    s_iec.set_title_block(standard="IEC")
    sh_iec = s_iec.sheet()
    sh_iec.drawing_style = "iec"
    rg_iec = rail_geometry(sh_iec, s_iec.project)
    assert rg_iec is not None and rg_iec.kind == "iec"
    s_iec.place("iec.terminals.feed_through", ref="X1", x=100.0, y=rg_iec.top + 14.0, snap=False)
    w_iec = s_iec.wire(rg_iec.hot, "X1.A", number="CTRL-201")
    routes_iec = route_sheet_wires(sh_iec, s_iec.catalog, project=s_iec.project)
    pts_iec = routes_iec[w_iec.id]
    ctx_iec = SheetKnockoutContext(sh_iec, s_iec.catalog, routes_iec, project=s_iec.project, ladder=True)
    # Candidate centered 1 mm below top rail would cross rg_iec.top.
    assert ctx_iec.knockout_box(w_iec, (pts_iec[0].x, rg_iec.top + 1.0, "middle"), "CTRL-201", pts_iec) is None

    clear_resolved_labels()
    res_iec = resolve_labels(s_iec.project, s_iec.catalog, sh_iec, ladder=True)
    at_iec = res_iec.marks[w_iec.id]
    box_iec = drawn_mark_box(at_iec[0], at_iec[1], "CTRL-201", at_iec[2])
    top_band = (rg_iec.left, rg_iec.top - half_rail, rg_iec.right, rg_iec.top + half_rail)
    assert not boxes_overlap(box_iec, top_band, pad=0.25), (at_iec, box_iec, top_band)
    img_iec = _render_at_scale(s_iec, sh_iec, scale=scale)
    for x_mm in (pts_iec[0].x - 5.0, pts_iec[0].x, pts_iec[0].x + 5.0):
        c = img_iec.pixelColor(int(round(x_mm * scale)), int(round(rg_iec.top * scale)))
        assert c.red() < 80 and c.green() < 80 and c.blue() < 80, (
            f"IEC top rail erased at x={x_mm}: rgb=({c.red()},{c.green()},{c.blue()})"
        )

    # 3. IEC column sheet squeezed horizontal run 3 mm above bottom return rail:
    #    CTRL-202 must relocate above its wire rather than printing across the heavy bottom rail.
    s_bot = Session.create("IecBottomRailLabel")
    s_bot.set_title_block(standard="IEC")
    sh_bot = s_bot.sheet()
    sh_bot.drawing_style = "iec"
    rg_bot = rail_geometry(sh_bot, s_bot.project)
    assert rg_bot is not None and rg_bot.kind == "iec"
    s_bot.place("iec.terminals.feed_through", ref="X1A", x=80.0, y=rg_bot.bottom - 24.0, snap=False)
    s_bot.place("iec.terminals.feed_through", ref="X1B", x=140.0, y=rg_bot.bottom - 24.0, snap=False)
    w_bot = s_bot.wire("X1A.B", "X1B.A", number="CTRL-202")
    w_bot.points = [Point(x=96.0, y=rg_bot.bottom - 3.0), Point(x=140.0, y=rg_bot.bottom - 3.0)]
    clear_resolved_labels()
    res_bot = resolve_labels(s_bot.project, s_bot.catalog, sh_bot, ladder=True)
    at_bot = res_bot.marks[w_bot.id]
    box_bot = drawn_mark_box(at_bot[0], at_bot[1], "CTRL-202", at_bot[2])
    bot_band = (rg_bot.left, rg_bot.bottom - half_rail, rg_bot.right, rg_bot.bottom + half_rail)
    assert not boxes_overlap(box_bot, bot_band, pad=0.25), (at_bot, box_bot, bot_band)
    assert anchor_on_route(at_bot[0], at_bot[1], res_bot.routes[w_bot.id]), at_bot

    img_bot = _render_at_scale(s_bot, sh_bot, scale=scale)
    for x_mm in (box_bot[0], (box_bot[0] + box_bot[2]) * 0.5, box_bot[2]):
        c = img_bot.pixelColor(int(round(x_mm * scale)), int(round(rg_bot.bottom * scale)))
        assert c.red() < 80 and c.green() < 80 and c.blue() < 80, (
            f"IEC bottom rail erased at x={x_mm}: rgb=({c.red()},{c.green()},{c.blue()})"
        )
    w_bot.number = ""
    clear_resolved_labels()
    img_bot_bg = _render_at_scale(s_bot, sh_bot, scale=scale)
    w_bot.number = "CTRL-202"
    clear_resolved_labels()
    assert _count_dark_pixels(img_bot_bg, box_bot, scale=scale) == 0, (
        f"IEC bottom rail or wire ink overlaps CTRL-202 label box {box_bot}"
    )
    assert _count_dark_pixels(img_bot, box_bot, scale=scale) >= 60


def test_wire_label_relocates_clear_of_right_rail_frame_border_and_callouts() -> None:
    """Wire labels squeezed near L2 rail, frame border, or line-side callouts relocate cleanly."""
    from panelcad.core.ink import text_box
    from panelcad.core.ladder import rail_geometry
    from panelcad.render.label_avoid import anchor_on_route
    from panelcad.render.phase_ink import line_side_callouts
    from panelcad.render.titleblock import RAIL_STROKE, working_rect
    from panelcad.render.wire_labels import boxes_overlap, drawn_mark_box

    _app()
    half_rail = RAIL_STROKE * 0.5

    # 1. Ladder right rail (L2): vertical wire 3 mm left of L2, squeezed on the left by PLC1.
    s_r = Session.create("LadderRightRailGuard")
    s_r.set_title_block(standard="NEMA/ANSI")
    sh_r = s_r.sheet()
    sh_r.drawing_style = "ladder"
    rg_r = rail_geometry(sh_r, s_r.project)
    assert rg_r is not None and rg_r.kind == "ladder"
    s_r.place("nema.terminals.feed_through", ref="X1A", x=rg_r.right - 19.0, y=60.0, snap=False)
    s_r.place("nema.terminals.feed_through", ref="X1B", x=rg_r.right - 19.0, y=140.0, snap=False)
    s_r.place("nema.plc.motion_controller", ref="PLC1", x=rg_r.right - 106.0, y=75.0, snap=False)
    w_r = s_r.wire("X1A.B", "X1B.B", number="CTRL-102")
    clear_resolved_labels()
    res_r = resolve_labels(s_r.project, s_r.catalog, sh_r, ladder=True)
    at_r = res_r.marks[w_r.id]
    box_r = drawn_mark_box(at_r[0], at_r[1], "CTRL-102", at_r[2])
    l2_band = (rg_r.right - half_rail, rg_r.top, rg_r.right + half_rail, rg_r.bottom)
    assert not boxes_overlap(box_r, l2_band, pad=0.25), (at_r, box_r, l2_band)
    assert anchor_on_route(at_r[0], at_r[1], res_r.routes[w_r.id]), at_r

    # 2. Frame border: vertical wire 3 mm inside left working border, squeezed on right by PLC1.
    s_b = Session.create("FrameBorderGuard")
    sh_b = s_b.sheet()
    sh_b.drawing_style = "freeform"
    wx, wy, ww, wh = working_rect(sh_b)
    s_b.place("nema.terminals.feed_through", ref="X1A", x=wx + 3.0, y=60.0, snap=False)
    s_b.place("nema.terminals.feed_through", ref="X1B", x=wx + 3.0, y=140.0, snap=False)
    s_b.place("nema.plc.motion_controller", ref="PLC1", x=wx + 10.0, y=75.0, snap=False)
    w_b = s_b.wire("X1A.A", "X1B.A", number="CTRL-301")
    clear_resolved_labels()
    res_b = resolve_labels(s_b.project, s_b.catalog, sh_b, ladder=False)
    at_b = res_b.marks[w_b.id]
    box_b = drawn_mark_box(at_b[0], at_b[1], "CTRL-301", at_b[2])
    assert wx + 0.2 <= box_b[0] and box_b[2] <= wx + ww - 0.2, (at_b, box_b, (wx, wy, ww, wh))
    assert wy + 0.2 <= box_b[1] and box_b[3] <= wy + wh - 0.2, (at_b, box_b, (wx, wy, ww, wh))
    assert anchor_on_route(at_b[0], at_b[1], res_b.routes[w_b.id]), at_b

    # 3. Line-side callouts: horizontal wire near unwired breaker L1/L2/L3 callouts clears all callouts & caps.
    s_c = Session.create("CalloutClearGuard")
    sh_c = s_c.sheet()
    sh_c.title = "Power"
    s_c.place("iec.breakers.mcb_3p_32a", ref="Q1", x=80.0, y=40.0, snap=False)
    s_c.place("iec.contactors.ac3_9a", ref="K1", x=80.0, y=110.0, snap=False)
    s_c.wire("Q1.2", "K1.L1", number="101")
    s_c.wire("Q1.4", "K1.L2", number="102")
    s_c.wire("Q1.6", "K1.L3", number="103")
    callouts = line_side_callouts(s_c.project, sh_c, s_c.catalog)
    assert callouts
    cy = callouts[0].y
    s_c.place("iec.terminals.feed_through", ref="X1", x=40.0, y=cy - 12.0, snap=False)
    s_c.place("iec.terminals.feed_through", ref="X2", x=140.0, y=cy - 12.0, snap=False)
    w_c = s_c.wire("X1.B", "X2.A", number="AUX-401")
    w_c.points = [Point(x=56.0, y=cy + 3.0), Point(x=140.0, y=cy + 3.0)]
    clear_resolved_labels()
    res_c = resolve_labels(s_c.project, s_c.catalog, sh_c, ladder=False)
    at_c = res_c.marks[w_c.id]
    box_c = drawn_mark_box(at_c[0], at_c[1], "AUX-401", at_c[2])
    for callout in callouts:
        cbox = text_box(callout.x, callout.y, callout.text, callout.size, callout.align)
        assert cbox is not None
        assert not boxes_overlap(box_c, cbox, pad=0.2), (at_c, box_c, cbox)
        if callout.cap is not None:
            xs = [pt[0] for pt in callout.cap]
            ys = [pt[1] for pt in callout.cap]
            cap_box = (min(xs) - 0.35, min(ys) - 0.35, max(xs) + 0.35, max(ys) + 0.35)
            assert not boxes_overlap(box_c, cap_box, pad=0.15), (at_c, box_c, cap_box)


def test_l2_squeezed_ctrl_102_clears_rail_and_plc_pin_leads() -> None:
    """L2-squeezed CTRL-102 must clear both L2 rail AND PLC1 pin leads/stubs/strokes while staying on route."""
    from panelcad.core.ladder import rail_geometry
    from panelcad.core.pin_ink import lead_segments
    from panelcad.render.label_avoid import _count_stroke_hits, _symbol_ink_strokes, anchor_on_route
    from panelcad.render.titleblock import RAIL_STROKE, working_rect
    from panelcad.render.wire_labels import (
        _axis_box_distance,
        _drawn_lead_segments,
        boxes_overlap,
        drawn_mark_box,
        mark_box,
    )

    _app()
    half_rail = RAIL_STROKE * 0.5
    s = Session.create("LadderRightRailPinClear")
    s.set_title_block(standard="NEMA/ANSI")
    sh = s.sheet()
    sh.drawing_style = "ladder"
    rg = rail_geometry(sh, s.project)
    assert rg is not None and rg.kind == "ladder"
    s.place("nema.terminals.feed_through", ref="X1A", x=rg.right - 19.0, y=60.0, snap=False)
    s.place("nema.terminals.feed_through", ref="X1B", x=rg.right - 19.0, y=140.0, snap=False)
    plc = s.place("nema.plc.motion_controller", ref="PLC1", x=rg.right - 106.0, y=75.0, snap=False)
    w = s.wire("X1A.B", "X1B.B", number="CTRL-102")

    clear_resolved_labels()
    res = resolve_labels(s.project, s.catalog, sh, ladder=True)
    at = res.marks[w.id]
    pts = res.routes[w.id]
    dbox = drawn_mark_box(at[0], at[1], "CTRL-102", at[2])
    fbox = mark_box(at[0], at[1], "CTRL-102", align=at[2])

    # 1. Clears L2 rail band and stays inside working_rect and on its own wire.
    l2_band = (rg.right - half_rail, rg.top, rg.right + half_rail, rg.bottom)
    assert not boxes_overlap(dbox, l2_band, pad=0.25), (at, dbox, l2_band)
    assert not boxes_overlap(fbox, l2_band, pad=0.25), (at, fbox, l2_band)
    wx, wy, ww, wh = working_rect(sh)
    assert wx + 0.2 <= dbox[0] and dbox[2] <= wx + ww - 0.2, (dbox, (wx, wy, ww, wh))
    assert wy + 0.2 <= dbox[1] and dbox[3] <= wy + wh - 0.2, (dbox, (wx, wy, ww, wh))
    assert anchor_on_route(at[0], at[1], pts), (at, pts)

    # 2. Clears every PLC1 pin lead / stub and every symbol stroke with real air.
    plc_leads = list(_drawn_lead_segments(sh, s.catalog))
    for _pid, (x1, y1, x2, y2) in lead_segments(s.catalog.get(plc.library_id), plc):
        plc_leads.append((Point(x=x1, y=y1), Point(x=x2, y=y2)))
    for a, b in plc_leads:
        dist_d = _axis_box_distance(dbox, a, b)
        dist_f = _axis_box_distance(fbox, a, b)
        assert dist_d >= 0.65, f"CTRL-102 drawn box {dbox} overlaps/grazes pin lead {(a, b)} (dist={dist_d:.3f})"
        assert dist_f >= 0.65, f"CTRL-102 mark box {fbox} overlaps/grazes pin lead {(a, b)} (dist={dist_f:.3f})"

    strokes = _symbol_ink_strokes(sh, s.catalog)
    assert _count_stroke_hits(dbox, strokes, pad=0.65) == 0, (at, dbox)
    assert _count_stroke_hits(fbox, strokes, pad=0.65) == 0, (at, fbox)

    # 3. Rendered bitmap: zero background ink inside label box padded by 0.5 mm, L2 rail continuous.
    scale = 10.0
    img = _render_pdf_bitmap(s, sh, scale=scale)
    for y_mm in (dbox[1], (dbox[1] + dbox[3]) * 0.5, dbox[3]):
        c = img.pixelColor(int(round(rg.right * scale)), int(round(y_mm * scale)))
        assert c.red() < 80 and c.green() < 80 and c.blue() < 80, f"L2 rail erased at y={y_mm}"

    w.number = ""
    clear_resolved_labels()
    img_bg = _render_pdf_bitmap(s, sh, scale=scale)
    w.number = "CTRL-102"
    clear_resolved_labels()

    padded = (dbox[0] - 0.5, dbox[1] - 0.5, dbox[2] + 0.5, dbox[3] + 0.5)
    bg_dark = 0
    for py in range(int(round(padded[1] * scale)), int(round(padded[3] * scale)) + 1):
        for px in range(int(round(padded[0] * scale)), int(round(padded[2] * scale)) + 1):
            c = img_bg.pixelColor(px, py)
            if c.red() < 220 or c.green() < 220 or c.blue() < 220:
                bg_dark += 1
    assert bg_dark == 0, f"Background ink (pin lead/body/rail) inside padded CTRL-102 box {padded}: {bg_dark}"


def test_ladder_0v_labels_near_l2_stay_on_wire_and_near_main(tmp_path: Path) -> None:
    """0V labels beside L2 on NEMA ladder sheets stay on their own wire and within 1 mm of main 9608fc6."""
    from math import hypot

    from panelcad.core.ladder import is_ladder_sheet
    from panelcad.render.label_avoid import anchor_on_route
    from tests.test_convert_multipage import build_multipage_duplex_pump_iec

    _app()

    # 1. Multipage IEC->NEMA ladder sheets (Safety & Supply, Hoist Permissive, Duplex Pump Level Sensing).
    cases = [
        ("conveyor_iec", lambda: build_multipage_conveyor_iec(include_power_sheet=False)),
        ("conveyor_iec_pw", lambda: build_multipage_conveyor_iec(include_power_sheet=True)),
        ("hoist_permissive", build_multipage_reversing_hoist_iec),
        ("duplex_level_sensing", build_multipage_duplex_pump_iec),
    ]
    checked_0v = 0
    for slug, builder in cases:
        sess = builder()
        _convert(sess, "nema", tmp_path, f"ov_{slug}")
        for idx, sh in enumerate(sess.project.sheets, start=1):
            if not sh.wires or not is_ladder_sheet(sh, sess.project):
                continue
            clear_resolved_labels()
            res = resolve_labels(sess.project, sess.catalog, sh, ladder=True, sheet_no=idx)
            by_id = {w.id: w for w in sh.wires}
            for wid, at in res.marks.items():
                wire = by_id[wid]
                if wire.drawn_mark(ladder=True) != "0V":
                    continue
                pts = res.routes.get(wid) or []
                assert pts, (slug, sh.id, wid)
                checked_0v += 1
                assert anchor_on_route(at[0], at[1], pts), (
                    f"{slug} {sh.title} {wid} displaced off its own wire: at={at} pts={pts}"
                )
                # On main 9608fc6 every 0V on a horizontal stub into L2 sat at (mid_x, wire_y - 2.8).
                mid_x = (pts[0].x + pts[-1].x) * 0.5
                expected_y = pts[0].y - 2.8
                delta = hypot(at[0] - mid_x, at[1] - expected_y)
                assert delta <= 1.0, (
                    f"{slug} {sh.title} {wid} moved {delta:.2f} mm from main ({mid_x}, {expected_y}) to {at}"
                )
    assert checked_0v == 21, f"Expected 21 0V labels across the 4 NEMA ladder sheets, checked {checked_0v}"

    # 2. Read-only check across examples/*.pcad.yaml ladder sheets: no L2/0V wire label displaced off route.
    examples_dir = Path(__file__).resolve().parents[1] / "examples"
    for yaml_path in sorted(examples_dir.rglob("*.pcad.yaml")):
        sess = Session.open(yaml_path)
        for idx, sh in enumerate(sess.project.sheets, start=1):
            if not sh.wires or not is_ladder_sheet(sh, sess.project):
                continue
            clear_resolved_labels()
            res = resolve_labels(sess.project, sess.catalog, sh, ladder=True, sheet_no=idx)
            for wid, at in res.marks.items():
                pts = res.routes.get(wid) or []
                if pts:
                    assert anchor_on_route(at[0], at[1], pts), (
                        f"{yaml_path.name} {sh.id} {wid} off route: at={at}"
                    )
