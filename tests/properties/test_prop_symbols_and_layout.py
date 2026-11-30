"""Property-based tests for schematic symbols, drafting rules, and panel/strip layout.

Covers BUG-042 through BUG-051 from the PanelCAD bug catalog using Hypothesis
against real PanelCAD models, catalogs, layout engines, and renderers.
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from panelcad.api.session import Session
from panelcad.core.ansi_drafting import (
    ANSI_PAGE_NAMES,
    JIC_PREFIXES,
    ansi_drafting_issues,
    jic_prefix,
)
from panelcad.core.checks import run_checks
from panelcad.core.enclosure import recommend_enclosure
from panelcad.core.geometry import PAGE_SIZES_MM, rotate_point
from panelcad.core.jumper import _text_width, jumper_runs, pick_jumper
from panelcad.core.layout import (
    backplate_sheet_bounds,
    body_inside,
    clip_offset,
    footprint_overlaps_tray,
    footprint_size,
    rail_aabb,
    rails_holding_parts,
    rects_overlap as layout_rects_overlap,
    reseat_din_modules,
    sits_fully_on_a_rail,
    symbol_body_size,
    tray_aabb,
)
from panelcad.core.models import Component, Device, Enclosure, PinDef, Rail
from panelcad.core.pin_geometry import pin_world
from panelcad.core.power_layout import (
    has_rotated_phase_stacks,
    layout_power_sheet,
    power_column_overflow,
)
from panelcad.core.primitives import (
    MAX_ARC_CHORD_MM,
    MIN_ARC_STEPS_PER_QUARTER,
    Primitive,
    arc_point,
    arc_polyline,
    arc_steps,
    chord_sagitta,
    expand_draw_item,
    land_leads_on_circle,
)
from panelcad.core.terminal_strip import layout_terminal_strip
from panelcad.core.transformer_jumpers import jumper_plan, jumper_primitives
from panelcad.electrical.nameplate import build_nameplate
from panelcad.examples.xref_demo import build_nema_seal_in
from panelcad.io.bom import grouped_rows
from panelcad.library.catalog import Catalog, default_catalog
from panelcad.library.panel import resolve_panel
from panelcad.render.painter import Painter, draw_device, draw_primitive
from panelcad.render.terminal_strip import (
    MIN_TAG_MM,
    TAG_SIZE,
    drawn_block_refs,
    layout_physical_pages,
    model_block_refs,
    physical_scene_for_sheet,
    rects_overlap as strip_rects_overlap,
    text_rects,
)
from panelcad.render.titleblock import (
    MARGIN,
    SCHEMATIC_SNAP_MM,
    TITLE_H,
    body_hits_title_block,
    draw_sheet_frame,
)
from tests.properties.strategies import enclosure_dims_mm

_CATALOG = default_catalog()
_ALL_LIBRARY_IDS = tuple(sorted(_CATALOG.devices))
_NEMA_LIBRARY_IDS = tuple(lid for lid in _ALL_LIBRARY_IDS if lid.startswith("nema."))
_IEC_LIBRARY_IDS = tuple(lid for lid in _ALL_LIBRARY_IDS if lid.startswith("iec."))
_SYMBOL_ONLY_IDS = tuple(
    lid
    for lid, dev in sorted(_CATALOG.devices.items())
    if not dev.panel.in_panel and dev.panel.width_mm == 0.0 and dev.panel.height_mm == 0.0
)

_ROTATIONS = (0, 90, 180, 270)


class _RecordingPainter(Painter):
    """Lightweight painter capturing drawn geometry and text coordinates."""

    def __init__(self) -> None:
        self.rects: list[tuple[float, float, float, float]] = []
        self.lines: list[tuple[float, float, float, float]] = []
        self.circles: list[tuple[float, float, float]] = []
        self.arcs: list[tuple[float, float, float, float, float]] = []
        self.polylines: list[list[tuple[float, float]]] = []
        self.polygons: list[list[tuple[float, float]]] = []
        self.texts: list[tuple[float, float, str, float, str, float]] = []

    def set_stroke(self, color: str, width: float) -> None:
        pass

    def set_fill(self, color: str | None) -> None:
        pass

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        self.rects.append((x, y, w, h))

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.lines.append((x1, y1, x2, y2))

    def circle(self, x: float, y: float, r: float) -> None:
        self.circles.append((x, y, r))

    def arc(self, cx: float, cy: float, radius: float, start_deg: float, sweep_deg: float) -> None:
        self.arcs.append((cx, cy, radius, start_deg, sweep_deg))

    def polyline(self, points: list[tuple[float, float]]) -> None:
        self.polylines.append(list(points))

    def polygon(self, points: list[tuple[float, float]]) -> None:
        self.polygons.append(list(points))

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        align: str = "middle",
        rotate: float = 0,
    ) -> None:
        self.texts.append((x, y, str(text), float(size), align, float(rotate)))


def _xf_point(
    x: float, y: float, ox: float, oy: float, rotation: int, scale: float, mirror: bool
) -> tuple[float, float]:
    s = scale if scale > 0 else 1.0
    rx, ry = rotate_point(x * s, y * s, rotation)
    if mirror:
        rx = -rx
    return (ox + rx, oy + ry)


def _confirm_din(session: Session, ref: str, w: float, h: float, d: float = 60.0) -> None:
    session.confirm_envelope(
        ref,
        width_mm=w,
        height_mm=h,
        depth_mm=d,
        mount="din_rail",
        confirmed_by="prop_test",
    )


# ---------------------------------------------------------------------------
# BUG-042: Catalog symbol geometry & pin clearance across all 225 devices
# ---------------------------------------------------------------------------


@settings(max_examples=100)
@given(
    library_id=st.sampled_from(_ALL_LIBRARY_IDS),
    rotation=st.sampled_from(_ROTATIONS),
    mirror=st.booleans(),
)
def test_prop_all_catalog_symbols_have_valid_geometry_and_clear_pins(
    library_id: str,
    rotation: int,
    mirror: bool,
) -> None:
    """BUG-042 (5b8ac20, CHANGELOG 0.5.30, test_symbol_quality.py):

    Every catalog symbol across all 225 devices has valid positive dimensions,
    distinct pins with valid sides, non-degenerate primitives, sagitta-bounded
    arcs, clean rendering under rotation/mirror, and family-specific geometry.
    """
    dev = _CATALOG.get(library_id)
    assert math.isfinite(dev.schematic_width) and dev.schematic_width > 0.0
    assert math.isfinite(dev.schematic_height) and dev.schematic_height > 0.0

    pin_ids = [pin.id for pin in dev.pins]
    assert len(pin_ids) == len(set(pin_ids)), f"{library_id} duplicate pin ids"
    for pin in dev.pins:
        assert math.isfinite(pin.x) and math.isfinite(pin.y)
        assert pin.side in {"left", "right", "top", "bottom"}

    for prim in dev.primitives:
        if prim.type == "line":
            assert (prim.x, prim.y) != (prim.x2, prim.y2), f"{library_id} zero-length line"
        elif prim.type == "arc":
            assert prim.r > 0.0 and abs(prim.sweep) > 0.0
            pts = arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep)
            expected_min = max(1, int(math.ceil(abs(prim.sweep) / 90.0 * MIN_ARC_STEPS_PER_QUARTER)))
            assert len(pts) - 1 >= min(expected_min, arc_steps(prim.r, prim.sweep))
            assert chord_sagitta(pts, prim.x, prim.y, prim.r) <= MAX_ARC_CHORD_MM + 1e-6

    comp = Component(id="U1", library_id=library_id, x=120.0, y=120.0, rotation=rotation, mirror=mirror)
    painter = _RecordingPainter()
    draw_device(painter, dev, comp, captions=True)
    for px, py in ((pin_world(comp, pin)) for pin in dev.pins):
        assert math.isfinite(px) and math.isfinite(py)

    # Family-specific checks from the 29 repaired symbol views (BUG-042).
    if library_id in ("nema.protection.fuse_10a", "nema.protection.fuse", "nema.protection.fuse_3p"):
        rects = [(i, p) for i, p in enumerate(dev.primitives) if p.type == "rect"]
        assert rects
        for r_idx, rect in rects:
            rx1, rx2 = rect.x, rect.x + rect.w
            ry1, ry2 = rect.y, rect.y + rect.h
            for p_idx, prim in enumerate(dev.primitives):
                if prim.type == "arc" and rx1 <= prim.x <= rx2 and ry1 <= prim.y <= ry2:
                    assert r_idx < p_idx
    elif library_id in ("iec.terminals.x_2p5", "iec.terminals.phoenix_ut_2p5"):
        rect = next(p for p in dev.primitives if p.type == "rect")
        txt = next(p for p in dev.primitives if p.type == "text" and p.text == "X")
        assert rect.x < txt.x < rect.x + rect.w
        assert rect.y + txt.size <= txt.y <= rect.y + rect.h
    elif library_id == "iec.operators.selector_3pos" and rotation == 90 and not mirror:
        hx, _ = pin_world(comp, dev.pin("12"))
        ax, _ = pin_world(comp, dev.pin("14"))
        lo_x, hi_x = min(hx, ax), max(hx, ax)
        by_label = {txt: x for x, _y, txt, _sz, _al, _rot in painter.texts}
        assert "Hand" in by_label and "Auto" in by_label
        assert by_label["Hand"] < lo_x or by_label["Hand"] > hi_x
        assert by_label["Auto"] < lo_x or by_label["Auto"] > hi_x


# ---------------------------------------------------------------------------
# BUG-043: Mirror primitive/arc reflection, motor leads, OL heaters, CPT jumpers
# ---------------------------------------------------------------------------


@given(
    library_id=st.sampled_from(_ALL_LIBRARY_IDS),
    rotation=st.sampled_from(_ROTATIONS),
    scale=st.floats(min_value=0.5, max_value=2.0, allow_nan=False, allow_infinity=False),
    ox=st.floats(min_value=20.0, max_value=300.0, allow_nan=False, allow_infinity=False),
    oy=st.floats(min_value=20.0, max_value=250.0, allow_nan=False, allow_infinity=False),
)
def test_prop_mirrored_primitives_reflect_geometry_and_arcs_consistently(
    library_id: str,
    rotation: int,
    scale: float,
    ox: float,
    oy: float,
) -> None:
    """BUG-043 (d24c26c, 074f8b6, 8af6c0a, test_wire_endpoints.py):

    Mirroring a component reflects every primitive (lines, rects, polylines,
    circles, and arcs) about ox in the exact same (scale, rotate, mirror) frame
    used by pin_world, preserving arc start/end world coordinates.
    """
    dev = _CATALOG.get(library_id)
    unmirrored = Component(id="D1", library_id=library_id, x=ox, y=oy, rotation=rotation, scale=scale, mirror=False)
    mirrored = Component(id="D1", library_id=library_id, x=ox, y=oy, rotation=rotation, scale=scale, mirror=True)

    for pin in dev.pins:
        ux, uy = pin_world(unmirrored, pin)
        mx, my = pin_world(mirrored, pin)
        assert mx == pytest.approx(2.0 * ox - ux, abs=1e-6)
        assert my == pytest.approx(uy, abs=1e-6)

    for prim in dev.primitives:
        p_norm = _RecordingPainter()
        p_mir = _RecordingPainter()
        draw_primitive(p_norm, prim, ox, oy, rotation=rotation, scale=scale, mirror=False)
        draw_primitive(p_mir, prim, ox, oy, rotation=rotation, scale=scale, mirror=True)

        for (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) in zip(p_norm.lines, p_mir.lines, strict=True):
            assert bx1 == pytest.approx(2.0 * ox - ax1, abs=1e-6)
            assert by1 == pytest.approx(ay1, abs=1e-6)
            assert bx2 == pytest.approx(2.0 * ox - ax2, abs=1e-6)
            assert by2 == pytest.approx(ay2, abs=1e-6)

        for (acx, acy, ar, astart, asweep), (bcx, bcy, br, bstart, bsweep) in zip(
            p_norm.arcs, p_mir.arcs, strict=True
        ):
            assert bcx == pytest.approx(2.0 * ox - acx, abs=1e-6)
            assert bcy == pytest.approx(acy, abs=1e-6)
            assert br == pytest.approx(ar, abs=1e-6)
            assert bsweep == pytest.approx(-asweep, abs=1e-6)
            # Reflected arc start/end points match transforming the local arc endpoints.
            local_s = arc_point(prim.x, prim.y, prim.r, prim.start)
            local_e = arc_point(prim.x, prim.y, prim.r, prim.start + prim.sweep)
            exp_s = _xf_point(local_s[0], local_s[1], ox, oy, rotation, scale, True)
            exp_e = _xf_point(local_e[0], local_e[1], ox, oy, rotation, scale, True)
            got_s = arc_point(bcx, bcy, br, bstart)
            got_e = arc_point(bcx, bcy, br, bstart + bsweep)
            assert got_s == pytest.approx(exp_s, abs=1e-5)
            assert got_e == pytest.approx(exp_e, abs=1e-5)


@given(
    cx=st.floats(min_value=18.0, max_value=30.0, allow_nan=False, allow_infinity=False),
    cy=st.floats(min_value=20.0, max_value=35.0, allow_nan=False, allow_infinity=False),
    r=st.floats(min_value=6.0, max_value=12.0, allow_nan=False, allow_infinity=False),
    shortfall=st.floats(min_value=-3.0, max_value=4.0, allow_nan=False, allow_infinity=False),
    ol_id=st.sampled_from(
        ("iec.protection.overload_9a", "nema.protection.overload", "iec.breakers.mpcb_3p", "nema.breakers.mpcb_3p")
    ),
    rated_pair=st.sampled_from((("480/240 V", 480.0, 240.0), ("460/230 V", 460.0, 230.0), ("240/120 V", 240.0, 120.0))),
    supply_mode=st.sampled_from(("high", "low", "mismatch", "missing")),
)
def test_prop_mirrored_primitives_motor_leads_and_transformer_jumpers(
    cx: float,
    cy: float,
    r: float,
    shortfall: float,
    ol_id: str,
    rated_pair: tuple[str, float, float],
    supply_mode: str,
) -> None:
    """BUG-043 (d24c26c, 074f8b6, 8af6c0a, test_power_symbol_geometry.py, test_transformer_jumpers.py):

    Motor leads snap onto the motor circle; OL heaters use smooth semicircle
    waves with identical pole geometry; dual-primary control transformers pick
    series/parallel/unknown jumpers from rated vs applied primary voltage.
    """
    # 1. Motor lead landing on circle
    pin_y = 0.0
    assume(cy - r > 2.0)
    assume(shortfall < r - 0.5)
    lead_end_y = (cy - r) - shortfall
    assume(lead_end_y > pin_y + 0.5)
    pins = [PinDef(id="U1", x=cx, y=pin_y, side="top")]
    prims = [
        expand_draw_item({"circle": [cx, cy, r]}),
        expand_draw_item({"line": [cx, pin_y, cx, lead_end_y]}),
    ]
    landed = land_leads_on_circle("load.motor", pins, prims)
    lead = next(p for p in landed if p.type == "line")
    assert abs(math.hypot(lead.x2 - cx, lead.y2 - cy) - r) <= 0.06
    assert land_leads_on_circle("switching.contactor", pins, prims) is prims

    # 2. Overload heater arcs are continuous alternating semicircles across 3 poles
    ol_dev = _CATALOG.get(ol_id)
    arcs = [p for p in ol_dev.primitives if p.type == "arc"]
    by_x: dict[float, list[Primitive]] = {}
    for arc in arcs:
        by_x.setdefault(round(arc.x, 2), []).append(arc)
    assert len(by_x) >= 3
    pole_shapes = []
    for group in sorted(by_x.values(), key=lambda g: g[0].x):
        assert len(group) >= 4
        for arc in group:
            assert abs(abs(arc.sweep) - 180.0) < 0.1
        pole_shapes.append([(round(a.y - group[0].y, 2), round(a.sweep, 1)) for a in group])
    assert pole_shapes[0] == pole_shapes[1] == pole_shapes[2]

    # 3. Control transformer primary jumpers & nameplate FLA
    session = Session.create("CPTProp")
    rated_str, high_v, low_v = rated_pair
    props: dict[str, Any] = {"primary": rated_str}
    if supply_mode == "high":
        props["primary_voltage"] = f"{high_v:g} V"
    elif supply_mode == "low":
        props["primary_voltage"] = f"{low_v:g} V"
    elif supply_mode == "mismatch":
        props["primary_voltage"] = "208 V"
    comp = session.place("nema.power.control_transformer", ref="T1", x=80.0, y=80.0, properties=props)
    cpt_dev = _CATALOG.get("nema.power.control_transformer")
    plan = jumper_plan(cpt_dev, comp)
    assert plan is not None
    if supply_mode == "high":
        assert plan.mode == "series"
        assert {frozenset(pair) for pair in plan.links} == {frozenset({"H2", "H3"})}
        assert len(jumper_primitives(cpt_dev, comp)) >= 3
    elif supply_mode == "low":
        assert plan.mode == "parallel"
        assert {frozenset(pair) for pair in plan.links} == {frozenset({"H1", "H3"}), frozenset({"H2", "H4"})}
        assert len(jumper_primitives(cpt_dev, comp)) >= 6
    else:
        assert plan.mode == "unknown"
        assert jumper_primitives(cpt_dev, comp) == []
        assert any(f.check == "transformer_jumpers_unknown" and f.ref == "T1" for f in run_checks(session.project, session.catalog))

    # Nameplate FLA on dual-primary transformer built into a 480 V circuit
    np_sess = Session.create("CPTNameplate")
    np_sess.insert_circuit(kind="dol", hp=5, voltage=480, control="local", control_voltage=120)
    xfmr_line = next(line for line in build_nameplate(np_sess.project, np_sess.catalog).lines if line.kind == "transformer")
    assert xfmr_line.included and xfmr_line.amperes == pytest.approx(150 / (3**0.5 * 480), abs=0.01)


# ---------------------------------------------------------------------------
# BUG-044: NEMA ICS 19 border clearance, schematic-only sizes, JIC-on-IEC
# ---------------------------------------------------------------------------


_NEMA_ENCLOSURE_BOX_IDS = (
    "nema.protection.overload",
    "nema.breakers.mcb_1p_16a",
    "nema.breakers.mcb_3p_32a",
    "nema.breakers.mccb_3p_100a",
    "nema.breakers.mpcb_3p",
    "nema.contactors.ac3_9a",
    "nema.contactors.ac3_32a",
    "nema.protection.disconnect_3p",
    "nema.protection.fuse_10a",
    "nema.protection.fuse",
)


@given(
    nema_box_id=st.sampled_from(_NEMA_ENCLOSURE_BOX_IDS),
    sym_only_id=st.sampled_from(_SYMBOL_ONLY_IDS),
    raw_w=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    raw_h=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    jic_prefix_tok=st.sampled_from(JIC_PREFIXES),
    iec_id=st.sampled_from(_IEC_LIBRARY_IDS),
)
def test_prop_ansi_nema_symbol_rules_and_schematic_only_sizes(
    nema_box_id: str,
    sym_only_id: str,
    raw_w: float,
    raw_h: float,
    jic_prefix_tok: str,
    iec_id: str,
) -> None:
    """BUG-044 (CHANGELOG 0.5.16/0.5.7, test_ansi_drafting.py, test_power_symbol_geometry.py):

    NEMA ICS 19 enclosed power devices keep internal primitives >= 1.5 mm from
    enclosing box walls; schematic-only symbols carry 0 mm physical footprint;
    JIC prefixes are never split and JIC tags on IEC symbols are rejected.
    """
    # 1. NEMA ICS 19 interior border clearance (>= 1.5 mm)
    dev = _CATALOG.get(nema_box_id)
    rects = [p for p in dev.primitives if p.type == "rect"]
    assert rects
    outer = max(rects, key=lambda r: r.w * r.h)
    bx1, by1, bx2, by2 = outer.x, outer.y, outer.x + outer.w, outer.y + outer.h
    for p in dev.primitives:
        if p is outer or p.type == "text":
            continue
        if p.type == "arc":
            assert p.x - p.r - bx1 >= 1.5 - 1e-6
            assert bx2 - (p.x + p.r) >= 1.5 - 1e-6
            assert p.y - p.r - by1 >= 1.5 - 1e-6
            assert by2 - (p.y + p.r) >= 1.5 - 1e-6
        elif p.type == "line":
            lx1, lx2 = min(p.x, p.x2), max(p.x, p.x2)
            ly1, ly2 = min(p.y, p.y2), max(p.y, p.y2)
            if ly1 < by1 or ly2 > by2 or lx1 < bx1 or lx2 > bx2:
                continue
            assert lx1 - bx1 >= 1.5 - 1e-6
            assert bx2 - lx2 >= 1.5 - 1e-6

    # 2. Schematic-only symbols carry 0 mm physical dimensions
    sym_dev = _CATALOG.get(sym_only_id)
    assert sym_dev.panel.width_mm == 0.0
    assert sym_dev.panel.height_mm == 0.0
    assert sym_dev.panel.depth_mm == 0.0
    assert sym_dev.panel.in_panel is False
    assert sym_dev.panel.din_rail is False
    assert sym_dev.panel.mount in {"none", "field"}

    resolved = resolve_panel("switching.relay", {"symbol_only": True, "w": raw_w, "h": raw_h, "din": True})
    assert resolved.width_mm == 0.0 and resolved.height_mm == 0.0 and resolved.depth_mm == 0.0
    assert resolved.in_panel is False and resolved.din_rail is False and resolved.mount == "none"

    # 3. JIC prefix integrity & JIC-on-IEC rejection
    tag = f"{jic_prefix_tok}1"
    assert jic_prefix(tag) == jic_prefix_tok
    assume("offpage" not in iec_id and "connection.node" not in iec_id and "needs_info" not in iec_id and "notes" not in iec_id)
    session = build_nema_seal_in()
    sheet = session.project.sheet("control")
    sheet.components[0].id = tag
    sheet.components[0].library_id = iec_id
    issues = ansi_drafting_issues(session.project, session.catalog)
    assert any(tag in item and iec_id in item for item in issues), issues


# ---------------------------------------------------------------------------
# BUG-045: Title block NEMA/ANSI fit on narrow sheets & bottom ink unclipped
# ---------------------------------------------------------------------------


_ALL_PAGE_SIZES = tuple(sorted(PAGE_SIZES_MM))


@settings(max_examples=8)
@given(
    page_size=st.sampled_from(_ALL_PAGE_SIZES),
    orientation=st.sampled_from(("portrait", "landscape")),
)
def test_prop_titleblock_fits_standard_and_keeps_ink_in_page(
    page_size: str,
    orientation: str,
) -> None:
    """BUG-045 (3cf8de7, test_pdf.py, test_ansi_drafting.py):

    Across all ANSI and ISO sheet sizes/orientations, the title block keeps
    'NEMA/ANSI' untruncated in its cell and bottom title-block ink is never
    clipped off the rendered page.
    """
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from panelcad.render.page import paint_sheet

    if QApplication.instance() is None:
        QApplication([])

    session = build_nema_seal_in()
    sheet = session.project.sheets[0]
    sheet.page.size = page_size
    sheet.page.orientation = orientation

    probe = _RecordingPainter()
    draw_sheet_frame(probe, session.project, sheet, sheet_index=0, sheet_count=1, catalog=session.catalog)
    texts = [t for _x, _y, t, _sz, _al, _rot in probe.texts]
    assert "NEMA/ANSI" in texts, (page_size, orientation, texts)
    assert not any(t.startswith("NEMA/") and "…" in t for t in texts)

    width, height = sheet.page.dimensions()
    scale = 2.0
    img = QImage(int(width * scale), int(height * scale), QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))
    painter = QPainter(img)
    painter.scale(scale, scale)
    paint_sheet(painter, session.project, sheet, session.catalog, sheet_index=0, sheet_count=1)
    painter.end()

    y_top_rule = height - MARGIN - TITLE_H
    top_sample = img.pixelColor(int((MARGIN + 20) * scale), int(y_top_rule * scale))
    assert top_sample.lightness() < 200, (page_size, orientation, top_sample.getRgb())
    bottom_sample = img.pixelColor(int((width / 2.0) * scale), int((height - MARGIN) * scale))
    assert bottom_sample.lightness() < 200, (page_size, orientation, bottom_sample.getRgb())


# ---------------------------------------------------------------------------
# BUG-046: Reflowed I/O rack modules seat on DIN rails & YAML mtime caching
# ---------------------------------------------------------------------------


_DIN_CATALOG_IO_MODULES = ("brx.bx_08nd3", "brx.bx_12nd3", "siemens.sm1221_di16")


@settings(max_examples=8)
@given(
    modules=st.lists(st.sampled_from(_DIN_CATALOG_IO_MODULES), min_size=1, max_size=4),
    enc_w=st.floats(min_value=260.0, max_value=600.0, allow_nan=False, allow_infinity=False),
    enc_h=st.floats(min_value=300.0, max_value=600.0, allow_nan=False, allow_infinity=False),
)
def test_prop_rack_modules_seat_on_din_rails_and_catalog_cache_validates(
    modules: list[str],
    enc_w: float,
    enc_h: float,
) -> None:
    """BUG-046 (a4b1d9e, CHANGELOG 0.5.30/0.5.22):

    Reflowed DIN-mounted I/O rack modules seat cleanly on TS35 rails inside the
    enclosure; catalog YAML mtime caching invalidates on disk updates and
    detaches per caller.
    """
    session = Session.create("IORackProp")
    for idx, mod_id in enumerate(modules, start=1):
        session.io_add_module(mod_id, ref=f"IO{idx}")
    session.io_generate_sheets()

    racks = [sh for sh in session.project.sheets if sh.kind == "panel_layout"]
    assert racks
    for rack in racks:
        enc = rack.enclosure
        assert enc is not None
        for comp in rack.components:
            if not (comp.properties.get("io_module_ref") or comp.properties.get("io_module")):
                continue
            dev = session.catalog.get(comp.library_id)
            assert sits_fully_on_a_rail(comp, dev, rack.rails), (comp.id, rack.id)
            w, h = footprint_size(dev, comp)
            assert enc.x - 0.1 <= comp.x and comp.x + w <= enc.x + enc.width_mm + 0.1
            assert enc.y - 0.1 <= comp.y and comp.y + h <= enc.y + enc.height_mm + 0.1

    # Also test reseat_din_modules directly on an explicit enclosure & module list
    enc_obj = Enclosure(x=20.0, y=20.0, width_mm=round(enc_w, 1), height_mm=round(enc_h, 1), depth_mm=150.0, sized=True)
    rails = [Rail(id="r1", x=30.0, y=80.0, length_mm=round(enc_w - 20.0, 1))]
    comps = [
        Component(id=f"M{i}", library_id="io.siemens.sm1221_di16", x=5.0 + i * 2.0, y=5.0)
        for i in range(1, 4)
    ]
    reseat_din_modules(comps, rails, [], enc_obj, lambda c: _CATALOG.get(c.library_id))
    for comp in comps:
        dev = _CATALOG.get(comp.library_id)
        assert sits_fully_on_a_rail(comp, dev, rails)

    # Catalog YAML mtime caching & detachment
    with tempfile.TemporaryDirectory() as tmp:
        proj_dir = Path(tmp)
        lib_dir = proj_dir / "library"
        lib_dir.mkdir()
        yaml_path = lib_dir / "custom_prop.yaml"
        yaml_path.write_text(
            "library: custom\n"
            "devices:\n"
            "  - id: relays.test_r1\n"
            "    name: First Version\n"
            "    category: switching.relay\n"
            "    schematic: { width: 20, height: 20, pins: [] }\n",
            encoding="utf-8",
        )
        cat1 = default_catalog(proj_dir)
        assert cat1.get("custom.relays.test_r1").name == "First Version"
        # Mutating returned catalog must not poison the cache
        cat1.devices.pop("custom.relays.test_r1")
        cat1b = default_catalog(proj_dir)
        assert "custom.relays.test_r1" in cat1b.devices

        # Rewrite file with different size/mtime -> cache misses & reloads
        yaml_path.write_text(
            "library: custom\n"
            "devices:\n"
            "  - id: relays.test_r1\n"
            "    name: Second Updated Version\n"
            "    category: switching.relay\n"
            "    schematic: { width: 20, height: 20, pins: [] }\n",
            encoding="utf-8",
        )
        cat2 = default_catalog(proj_dir)
        assert cat2.get("custom.relays.test_r1").name == "Second Updated Version"


# ---------------------------------------------------------------------------
# BUG-047: Sized enclosure requirement, no generic invention, non-mutating recommend
# ---------------------------------------------------------------------------


@settings(max_examples=8)
@given(
    mode=st.sampled_from(("none", "default_outline", "invented_name")),
    dims=enclosure_dims_mm(),
    n_parts=st.integers(min_value=1, max_value=4),
)
def test_prop_layout_requires_sized_enclosure_and_never_invents_generic(
    mode: str,
    dims: tuple[float, float, float],
    n_parts: int,
) -> None:
    """BUG-047 (CHANGELOG 0.5.7/0.4.0, test_bugs_a.py, test_enclosure.py):

    Building a panel layout without a sized enclosure (None, default page-outline,
    or legacy invented name) refuses with needs_info=True and places nothing;
    recommend_enclosure never mutates the project and its fitted box covers packed parts.
    """
    session = Session.create("UnsizedProp")
    for i in range(1, n_parts + 1):
        ref = f"FU{i}"
        session.place("nema.protection.fuse_10a", ref=ref, x=40.0 + i * 20.0, y=40.0)
        _confirm_din(session, ref, 18.0, 80.0, 60.0)
    session.add_sheet("panel", kind="panel_layout")
    panel = session.sheet("panel")

    if mode == "none":
        panel.enclosure = None
        panel.rails = []
    elif mode == "invented_name":
        w, h, d = dims
        iw, ih, id_ = int(round(w)), int(round(h)), int(round(d))
        enc = panel.enclosure
        assert enc is not None
        enc.name = f"Enclosure {iw} × {ih} × {id_} mm, {n_parts} BOM items in cabinet"
        enc.width_mm = float(iw)
        enc.height_mm = float(ih)
        enc.depth_mm = float(id_)
        enc.catalog = ""
        enc.manufacturer = ""
        enc.sized = False

    res = session.layout_from_schematic("panel")
    assert res["needs_info"] is True
    assert res["din"] == 0
    assert panel.components == []

    # recommend_enclosure never mutates project and fits packed dimensions
    before_dump = session.project.model_dump()
    rec = recommend_enclosure(session.project, session.catalog)
    assert session.project.model_dump() == before_dump
    assert rec["applied"] is False
    if rec["fit"] and rec["enclosure"] is not None:
        box = rec["enclosure"]
        assert box["panel_width_mm"] + 1e-6 >= rec["needed"]["packed_width_mm"]
        assert box["panel_height_mm"] + 1e-6 >= rec["needed"]["packed_height_mm"]
        assert box["depth_mm"] + 1e-6 >= rec["needed"]["depth_mm"]


# ---------------------------------------------------------------------------
# BUG-048: Packed panel parts stay inside enclosure, off ducts, non-overlapping, on rails
# ---------------------------------------------------------------------------


@settings(max_examples=15)
@given(
    enc_w=st.floats(min_value=180.0, max_value=800.0, allow_nan=False, allow_infinity=False),
    enc_h=st.floats(min_value=220.0, max_value=900.0, allow_nan=False, allow_infinity=False),
    n_fuses=st.integers(min_value=1, max_value=12),
    n_stops=st.integers(min_value=0, max_value=3),
    include_vfd=st.booleans(),
)
def test_prop_packed_panel_parts_stay_inside_nonoverlapping_and_on_rails(
    enc_w: float,
    enc_h: float,
    n_fuses: int,
    n_stops: int,
    include_vfd: bool,
) -> None:
    """BUG-048 (CHANGELOG 0.5.7/0.4.0, test_bugs_a.py, test_layout.py):

    Packed parts stay inside backplate bounds, never overlap each other or
    wire ducts, DIN parts sit fully on rails without touching adjacent rails,
    rails stay inside the enclosure and clear of side ducts, and cleanup never
    knocks DIN parts off their rails.
    """
    session = Session.create("PackProp")
    all_refs: set[str] = set()
    for i in range(1, n_fuses + 1):
        ref = f"FU{i}"
        session.place("nema.protection.fuse_10a", ref=ref, x=40.0, y=40.0)
        _confirm_din(session, ref, 18.0, 80.0, 60.0)
        all_refs.add(ref)
    for i in range(1, n_stops + 1):
        ref = f"XS{i}"
        session.place("iec.accessories.end_stop", ref=ref, x=70.0, y=40.0)
        _confirm_din(session, ref, 9.5, 47.0, 48.0)
        all_refs.add(ref)
    if include_vfd:
        session.place("iec.drives.vfd_1k5", ref="VFD1", x=100.0, y=40.0)
        session.confirm_envelope(
            "VFD1",
            width_mm=72.0,
            height_mm=130.0,
            depth_mm=150.0,
            mount="backplate",
            din_rail=False,
            confirmed_by="prop_test",
        )
        all_refs.add("VFD1")

    session.add_sheet("panel", kind="panel_layout")
    session.set_enclosure(width_mm=round(enc_w, 1), height_mm=round(enc_h, 1), depth_mm=200.0, sheet_id="panel")
    res = session.layout_from_schematic("panel")
    assert res["needs_info"] is False

    sheet = session.sheet("panel")
    enc = sheet.enclosure
    assert enc is not None
    bounds = backplate_sheet_bounds(enc)

    placed = {comp.id for comp in sheet.components}
    unplaced = {row["ref"] for row in res["unplaced"]}
    assert placed.isdisjoint(unplaced)
    assert placed | unplaced == all_refs

    boxes: list[tuple[str, tuple[float, float, float, float]]] = []
    for comp in sheet.components:
        dev = session.catalog.get(comp.library_id)
        w, h = footprint_size(dev, comp)
        assert body_inside(comp.x, comp.y, w, h, bounds), (comp.id, comp.x, comp.y, w, h, bounds)
        assert not footprint_overlaps_tray(comp.x, comp.y, w, h, sheet.trays), comp.id
        if dev.panel.din_rail:
            assert sits_fully_on_a_rail(comp, dev, sheet.rails), comp.id
        boxes.append((comp.id, (comp.x, comp.y, w, h)))

    for idx, (ref_a, box_a) in enumerate(boxes):
        for ref_b, box_b in boxes[idx + 1 :]:
            assert not layout_rects_overlap(*box_a, *box_b), (ref_a, ref_b, box_a, box_b)

    for rail in sheet.rails:
        raabb = rail_aabb(rail)
        assert body_inside(*raabb, bounds), (rail.id, raabb, bounds)
        for tray in sheet.trays:
            assert not layout_rects_overlap(*raabb, *tray_aabb(tray)), (rail.id, tray.id)

    # No empty DIN rails left behind when parts are placed.
    if sheet.components:
        holding = {
            r.id
            for r in rails_holding_parts(
                sheet.rails,
                sheet.components,
                lambda c: session.catalog.get(c.library_id),
            )
        }
        assert holding == {r.id for r in sheet.rails}

    # Cleanup must not knock placed DIN parts off their rails.
    if sheet.components:
        before_din = {
            c.id: (c.x, c.y)
            for c in sheet.components
            if session.catalog.get(c.library_id).panel.din_rail
        }
        session.cleanup(sheet_id="panel")
        for ref, pos in before_din.items():
            comp = session.sheet("panel").component(ref)
            dev = session.catalog.get(comp.library_id)
            assert (comp.x, comp.y) == pos
            assert sits_fully_on_a_rail(comp, dev, session.sheet("panel").rails)


# ---------------------------------------------------------------------------
# BUG-049: Lifting only the edited symbol off the title block onto 2.5 mm grid
# ---------------------------------------------------------------------------


@given(
    edited_lib=st.sampled_from(("iec.operators.pilot_light", "iec.operators.pb_no", "iec.protection.overload_9a")),
    edited_x=st.floats(min_value=40.0, max_value=320.0, allow_nan=False, allow_infinity=False),
    edited_y=st.floats(min_value=228.0, max_value=250.0, allow_nan=False, allow_infinity=False),
    untouched_y=st.floats(min_value=228.0, max_value=250.0, allow_nan=False, allow_infinity=False),
)
def test_prop_titleblock_lift_moves_only_edited_symbol_onto_grid(
    edited_lib: str,
    edited_x: float,
    edited_y: float,
    untouched_y: float,
) -> None:
    """BUG-049 (CHANGELOG 0.5.7, test_bugs_a.py):

    lift_symbols_off_title_block lifts only the explicitly passed ref(s) onto
    the 2.5 mm snap grid above the title block, leaving untouched symbols (even
    those resting on the title block) completely unmoved.
    """
    session = Session.create("LiftProp")
    sheet = session.sheet()
    edited = session.place(edited_lib, ref="ED1", x=round(edited_x, 2), y=round(edited_y, 2), snap=False)
    untouched_hit = session.place("iec.operators.pilot_light", ref="UH1", x=180.0, y=round(untouched_y, 2), snap=False)
    safe = session.place("iec.operators.pb_no", ref="OK1", x=40.0, y=40.0, snap=False)

    ed_dev = session.catalog.get(edited_lib)
    ed_w, ed_h = symbol_body_size(sheet, ed_dev, edited)
    assume(body_hits_title_block(sheet, edited.x, edited.y, ed_w, ed_h))

    uh_before = (untouched_hit.x, untouched_hit.y)
    ok_before = (safe.x, safe.y)
    ed_before = (edited.x, edited.y)

    assert session.lift_symbols_off_title_block([]) == []
    assert (sheet.component("ED1").x, sheet.component("ED1").y) == ed_before
    assert (sheet.component("UH1").x, sheet.component("UH1").y) == uh_before

    moved = session.lift_symbols_off_title_block(["ED1"])
    assert moved == ["ED1"]
    assert (sheet.component("UH1").x, sheet.component("UH1").y) == uh_before
    assert (sheet.component("OK1").x, sheet.component("OK1").y) == ok_before

    ed_after = sheet.component("ED1")
    assert not body_hits_title_block(sheet, ed_after.x, ed_after.y, ed_w, ed_h)
    assert ed_after.y == pytest.approx(round(ed_after.y / SCHEMATIC_SNAP_MM) * SCHEMATIC_SNAP_MM, abs=1e-6)
    assert ed_after.y < ed_before[1]


# ---------------------------------------------------------------------------
# BUG-050: Physical terminal strip parity, non-overlap, >= 2 mm tags, jumpers
# ---------------------------------------------------------------------------


_JUMPER_TERMINAL_LIBS = (
    "iec.terminals.x_2p5",
    "iec.terminals.phoenix_ut_2p5",
    "iec.terminals.wago_2002_1201",
    "iec.terminals.weidmueller_wdu_2p5",
    "iec.terminals.adc_dn_t10",
)


@pytest.mark.confirm_generic_layout
@settings(max_examples=10)
@given(
    term_lib=st.sampled_from(_JUMPER_TERMINAL_LIBS),
    count=st.integers(min_value=3, max_value=22),
    jumper_len=st.integers(min_value=2, max_value=5),
    page_w=st.floats(min_value=110.0, max_value=420.0, allow_nan=False, allow_infinity=False),
)
def test_prop_physical_terminal_strip_parity_nonoverlap_and_jumpers(
    term_lib: str,
    count: int,
    jumper_len: int,
    page_w: float,
) -> None:
    """BUG-050 (CHANGELOG 0.5.21/0.3.0, test_terminal_strip_physical.py, test_jumpers.py):

    Physical terminal strip drawings match the model block-for-block across
    continuation pages, keep tags >= MIN_TAG_MM (2.0 mm), keep text and jumper
    labels non-overlapping, and derive matching catalog jumper BOM entries.
    """
    session = Session.create("StripProp")
    for idx in range(1, count + 1):
        session.place(term_lib, ref=f"X1-{idx}", x=40.0, y=20.0 + idx * 12.0)

    span_end = min(count, jumper_len)
    session.jumper_terminals([f"X1-{i}" for i in range(1, span_end + 1)])

    opened = session.open_terminal_strip("X1")
    first_sheet = session.project.sheet(opened["sheet"])
    first_sheet.page.size = "custom"
    first_sheet.page.width_mm = round(page_w, 1)
    first_sheet.page.height_mm = 220.0
    opened = session.open_terminal_strip("X1")

    model_refs = model_block_refs(session.project, session.catalog)
    drawn_refs = drawn_block_refs(session.project, session.catalog)
    expected_terms = {f"X1-{idx}" for idx in range(1, count + 1)}
    assert expected_terms <= set(model_refs)
    assert len(model_refs) >= count
    assert sorted(drawn_refs) == sorted(model_refs)
    assert len(drawn_refs) == len(set(drawn_refs)) == len(model_refs)

    pages = layout_physical_pages(session.project, session.catalog, first_sheet, fit_pages=None)
    for page in pages:
        assert float(page["scale"]) * TAG_SIZE >= MIN_TAG_MM - 1e-4

    for sheet in session.project.sheets:
        if sheet.kind != "terminal" or sheet.strip != "X1":
            continue
        scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
        rects = text_rects(scene)
        for i, left in enumerate(rects):
            for right in rects[i + 1 :]:
                assert not strip_rects_overlap(left, right, gap=0.02), (left, right)

    runs = jumper_runs(session.project, session.catalog, "X1")
    assert len(runs) == 1
    assert runs[0]["poles"] == span_end
    assert runs[0]["part_number"]
    assert runs[0]["qty"] >= 1
    by_ref = {item["ref"]: item for item in opened["items"] if item["kind"] == "terminal"}
    for j in opened["jumpers"]:
        blk = by_ref[j["refs"][0]]
        radius = min(1.05, float(blk["w"]) * 0.16)
        dot_y = float(blk["y"]) + min(8.0, float(blk["h"]) * 0.18)
        bar_y = float(j["y"])
        bottom = float(j["label_y"])
        size = float(j["label_size"])
        width = _text_width(str(j["label"]), size)
        assert width > 0.0
        assert bottom <= dot_y - radius - 1.5
        assert bottom <= bar_y - 1.5
    bom_jumpers = [r for r in grouped_rows(session.project, session.catalog) if r["category"] == "connection.jumper"]
    assert bom_jumpers
    picked = pick_jumper(session.catalog, [session.project.sheets[0].component(f"X1-{i}") for i in range(1, span_end + 1)])
    assert picked["part_number"] == runs[0]["part_number"]


# ---------------------------------------------------------------------------
# BUG-051: Power layout column scaling >= 0.62 & rotated/sideways starters
# ---------------------------------------------------------------------------


@settings(max_examples=8)
@given(
    n_branches=st.integers(min_value=2, max_value=4),
    page_size=st.sampled_from(("TABLOID", "A3")),
    sideways_count=st.integers(min_value=1, max_value=3),
)
def test_prop_power_layout_column_scale_within_rails(
    n_branches: int,
    page_size: str,
    sideways_count: int,
) -> None:
    """BUG-051 (CHANGELOG 0.5.9, test_schematic_quality.py):

    Power columns scale down to at least 0.62 and remain idempotent across
    repeated cleanups; rotated (sideways) starter rows are recognized and
    never restacked into vertical columns.
    """
    # Part A: Vertical feeder + branch columns scale >= 0.62 and stabilize
    s = Session.create("PowerColProp")
    s.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", rails="L1/L2")
    sh = s.sheet()
    sh.drawing_style = "ladder"
    sh.page.size = page_size
    sh.page.orientation = "landscape"

    s.place("nema.breakers.mcb_3p_32a", ref="CB0", x=45.0, y=40.0, snap=False)
    for b in range(1, n_branches + 1):
        bx = 100.0 + b * 60.0
        s.place("nema.contactors.ac3_9a", ref=f"M{b}", x=bx, y=60.0, snap=False)
        s.place("nema.protection.overload", ref=f"OL{b}", x=bx, y=130.0, snap=False)
        s.place("nema.loads.motor_3ph", ref=f"MTR{b}", x=bx, y=200.0, snap=False)
        s.wire("CB0.2", f"M{b}.L1", number=f"{b}1")
        s.wire("CB0.4", f"M{b}.L2", number=f"{b}2")
        s.wire("CB0.6", f"M{b}.L3", number=f"{b}3")
        s.wire(f"M{b}.T1", f"OL{b}.T1", number=f"{b}4")
        s.wire(f"M{b}.T2", f"OL{b}.T2", number=f"{b}5")
        s.wire(f"M{b}.T3", f"OL{b}.T3", number=f"{b}6")
        s.wire(f"OL{b}.2", f"MTR{b}.T1", number=f"{b}7")
        s.wire(f"OL{b}.4", f"MTR{b}.T2", number=f"{b}8")
        s.wire(f"OL{b}.6", f"MTR{b}.T3", number=f"{b}9")

    layout_power_sheet(sh, s.catalog)
    for comp in sh.components:
        assert comp.visual_scale() >= 0.62 - 1e-6

    first_pose = {c.id: (round(c.x, 3), round(c.y, 3), round(c.visual_scale(), 4)) for c in sh.components}
    s.cleanup()
    second_pose = {c.id: (round(c.x, 3), round(c.y, 3), round(c.visual_scale(), 4)) for c in sh.components}
    s.cleanup()
    third_pose = {c.id: (round(c.x, 3), round(c.y, 3), round(c.visual_scale(), 4)) for c in sh.components}
    assert second_pose == first_pose
    assert third_pose == first_pose
    assert min(row[2] for row in third_pose.values()) >= 0.62 - 1e-6
    assert isinstance(power_column_overflow(), dict)

    # Part B: Rotated sideways starters are detected and never restacked
    sw = Session.create("SidewaysProp")
    sw.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", rails="L1/L2")
    sw_sh = sw.sheet()
    sw_sh.drawing_style = "ladder"
    for idx in range(1, sideways_count + 1):
        y = 40.0 + (idx - 1) * 70.0
        sw.place("nema.loads.motor_3ph", ref=f"{idx}MTR", x=40.0, y=y, rotation=90, snap=False)
        sw.place("nema.protection.overload", ref=f"{idx}OL", x=100.0, y=y, rotation=90, snap=False)
        sw.place("nema.contactors.ac3_9a", ref=f"{idx}M", x=170.0, y=y, rotation=90, snap=False)
        sw.wire(f"{idx}MTR.T1", f"{idx}OL.T1", number=f"{idx}0T1")
        sw.wire(f"{idx}MTR.T2", f"{idx}OL.T2", number=f"{idx}0T2")
        sw.wire(f"{idx}MTR.T3", f"{idx}OL.T3", number=f"{idx}0T3")
        sw.wire(f"{idx}OL.2", f"{idx}M.L1", number=f"{idx}02")
        sw.wire(f"{idx}OL.4", f"{idx}M.L2", number=f"{idx}04")
        sw.wire(f"{idx}OL.6", f"{idx}M.L3", number=f"{idx}06")

    assert has_rotated_phase_stacks(sw_sh, sw.catalog) is True
    sw.cleanup()
    # Each starter row stays horizontal (all 3 devices on the same row y, not vertically stacked)
    for idx in range(1, sideways_count + 1):
        ys = {round(sw_sh.component(f"{idx}{sfx}").y, 2) for sfx in ("MTR", "OL", "M")}
        assert len(ys) == 1, (idx, ys)
    sw_pose1 = {c.id: (round(c.x, 3), round(c.y, 3), c.rotation) for c in sw_sh.components}
    sw.cleanup()
    sw_pose2 = {c.id: (round(c.x, 3), round(c.y, 3), c.rotation) for c in sw_sh.components}
    assert sw_pose2 == sw_pose1
