"""Regression tests for schematic wire-to-pin, wire-to-junction, and hop continuity."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path

import ezdxf
import pytest

from panelcad.api.session import Session
from panelcad.core.geometry import Point, collapse_collinear, point_to_segment_dist
from panelcad.core.ladder import (
    is_iec_column_sheet,
    is_ladder_sheet,
    rail_geometry,
    sheet_drawing_style,
)
from panelcad.core.layout import (
    is_generated_io_sheet,
    is_io_sheet,
    is_layout_sheet,
    is_network_sheet,
    is_wire_by_wire_sheet,
)
from panelcad.core.models import Component, Device, PinDef
from panelcad.core.pin_geometry import parse_pin_ref, pin_world
from panelcad.core.pin_ink import pin_gap, pin_lead
from panelcad.core.primitives import Primitive
from panelcad.render.contents import draw_sheet_body
from panelcad.render.crossings import hop_routes
from panelcad.render.dxf import sheet_to_dxf
from panelcad.render.hops import _split_gaps, _Gap, rendered_wire_paths
from panelcad.render.io_ladder import io_endpoint, is_io_module
from panelcad.render.overlap import ink_polylines
from panelcad.render.painter import Painter, draw_device
from panelcad.render.svg import sheet_to_svg
from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PANELS = EXAMPLES / "panels"

FLUSH_TOL_MM = 0.05


def _segments(strokes: list[list[tuple[float, float]]]) -> list[tuple[float, float, float, float]]:
    return [(a[0], a[1], b[0], b[1]) for st in strokes for a, b in zip(st, st[1:])]


def _min_seg_dist(px: float, py: float, segs: list[tuple[float, float, float, float]]) -> float:
    if not segs:
        return 999.0
    return min(point_to_segment_dist(px, py, *seg) for seg in segs)


def _assert_sheet_wire_continuity(session: Session, sheet, label: str) -> None:
    """Assert every connected wire end and rendered stroke meets its target within 0.05 mm."""

    generated_io = is_generated_io_sheet(sheet)
    hand_io = is_io_sheet(sheet) and not generated_io
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    if generated_io:
        paths = rendered_wire_paths(sheet, session.catalog, routes, project=session.project)
        visible = {
            wid: [[(float(p.x), float(p.y)) for p in sub] for sub in subs]
            for wid, subs in paths.items()
        }
    else:
        visible = ink_polylines(hop_routes(routes))

    vis_by_wire = {wid: _segments(sts) for wid, sts in visible.items()}
    all_vis_segs = [seg for segs in vis_by_wire.values() for seg in segs]

    for wire in sheet.wires:
        pts = routes.get(wire.id) or []
        assert len(pts) >= 2, f"{label} {sheet.id} {wire.id}: missing routed polyline"
        ax, ay, _, bx, by, _ = wire_ends(sheet, session.catalog, wire, session.project)
        for which, ref, rpt, (tx, ty) in (
            ("from", str(wire.frm), pts[0], (ax, ay)),
            ("to", str(wire.to), pts[-1], (bx, by)),
        ):
            if "." in ref:
                cid, pid = parse_pin_ref(ref)
                comp = sheet.component(cid)
                dev = session.catalog.get(comp.library_id)
                if hand_io and is_io_module(dev):
                    tx, ty = io_endpoint(sheet, session.catalog, ref)
                else:
                    tx, ty = pin_world(comp, dev.pin(pid))
            route_gap = math.hypot(rpt.x - tx, rpt.y - ty)
            assert route_gap <= FLUSH_TOL_MM, (
                f"{label} {sheet.id} {wire.id} ({wire.number}) {which}={ref}: "
                f"route endpoint gap {route_gap:.4f} mm > {FLUSH_TOL_MM} mm"
            )
            ink_gap = _min_seg_dist(tx, ty, all_vis_segs)
            assert ink_gap <= FLUSH_TOL_MM, (
                f"{label} {sheet.id} {wire.id} ({wire.number}) {which}={ref}: "
                f"rendered ink gap {ink_gap:.4f} mm > {FLUSH_TOL_MM} mm"
            )

        strokes = visible.get(wire.id) or []
        other_segs = [seg for oid, segs in vis_by_wire.items() if oid != wire.id for seg in segs]
        for si, stroke in enumerate(strokes):
            same_other = [
                seg
                for sj, other_st in enumerate(strokes)
                if sj != si
                for seg in _segments([other_st])
            ]
            for ep in (stroke[0], stroke[-1]):
                end_dist = min(
                    math.hypot(ep[0] - pts[0].x, ep[1] - pts[0].y),
                    math.hypot(ep[0] - pts[-1].x, ep[1] - pts[-1].y),
                )
                if end_dist <= FLUSH_TOL_MM:
                    continue
                meet_gap = min(
                    _min_seg_dist(ep[0], ep[1], other_segs),
                    _min_seg_dist(ep[0], ep[1], same_other),
                )
                assert meet_gap <= FLUSH_TOL_MM, (
                    f"{label} {sheet.id} {wire.id} ({wire.number}) stroke[{si}] end "
                    f"({ep[0]:.3f}, {ep[1]:.3f}) disconnected by {meet_gap:.4f} mm"
                )


def _assert_project_schematics_clean(session: Session, label: str) -> None:
    checked = 0
    for sheet in session.project.sheets:
        if (
            is_layout_sheet(sheet)
            or is_wire_by_wire_sheet(sheet)
            or is_network_sheet(sheet)
            or sheet.kind == "terminal"
            or not sheet.wires
        ):
            continue
        _assert_sheet_wire_continuity(session, sheet, label)
        checked += 1
    assert checked > 0, f"{label}: expected at least one wired schematic/io sheet"


@pytest.mark.parametrize(
    "filename",
    [
        "01_dol_motor_starter.pcad.yaml",
        "02_vfd_plc_conveyor_panel.pcad.yaml",
        "03_booster_pump_control_panel.pcad.yaml",
    ],
)
def test_example_panels_iec_and_nema_have_no_wire_micro_gaps(filename: str, tmp_path: Path) -> None:
    clear_route_cache()
    src = PANELS / filename
    iec_session = Session.open(src)
    _assert_project_schematics_clean(iec_session, f"{filename}[IEC]")

    nema_out = tmp_path / filename.replace(".pcad.yaml", "_nema.pcad.yaml")
    iec_session.convert_standard("nema", out=nema_out)
    clear_route_cache()
    nema_session = Session.open(nema_out)
    _assert_project_schematics_clean(nema_session, f"{filename}[NEMA]")


@pytest.mark.parametrize(
    "rel_path",
    [
        "dol_starter.pcad.yaml",
        "from-print-fig-p2.pcad.yaml",
        "scan_ladder_demo.pcad.yaml",
        "xref_iec_mirror.pcad.yaml",
        "xref_nema_seal_in.pcad.yaml",
        "vendor_strip/strip_sample.pcad.yaml",
        "sample_catalog.pcad.yaml",
    ],
)
def test_other_shipped_examples_have_no_wire_micro_gaps(rel_path: str) -> None:
    clear_route_cache()
    session = Session.open(EXAMPLES / rel_path)
    _assert_project_schematics_clean(session, rel_path)


def test_overlap_preserves_crossing_hop_arcs_at_standard_and_min_radius() -> None:
    """Crossing hop semicircles stay continuous polylines with zero micro-gaps."""

    # Standard HOP_R=1.05 crossing.
    routes_std = {
        "h": [Point(x=10.0, y=50.0), Point(x=90.0, y=50.0)],
        "v": [Point(x=50.0, y=20.0), Point(x=50.0, y=80.0)],
    }
    vis_std = ink_polylines(hop_routes(routes_std))
    assert len(vis_std["h"]) == 1, f"hop shattered into {len(vis_std['h'])} disconnected pieces"
    h_pts = vis_std["h"][0]
    assert len(h_pts) == 7
    assert math.hypot(h_pts[0][0] - 10.0, h_pts[0][1] - 50.0) <= 1e-6
    assert math.hypot(h_pts[-1][0] - 90.0, h_pts[-1][1] - 50.0) <= 1e-6
    assert any(y < 49.2 for _x, y in h_pts)

    # Tight lane above forces radius down to _MIN_R=0.48 (previously deleted whole arc).
    routes_tight = {
        "h_top": [Point(x=10.0, y=49.2), Point(x=90.0, y=49.2)],
        "h_bot": [Point(x=10.0, y=50.0), Point(x=90.0, y=50.0)],
        "v": [Point(x=50.0, y=20.0), Point(x=50.0, y=80.0)],
    }
    vis_tight = ink_polylines(hop_routes(routes_tight))
    assert len(vis_tight["h_bot"]) == 1, (
        f"tight hop broken into {len(vis_tight['h_bot'])} pieces: {vis_tight['h_bot']}"
    )
    bot_pts = vis_tight["h_bot"][0]
    assert len(bot_pts) == 7
    assert math.hypot(bot_pts[0][0] - 10.0, bot_pts[0][1] - 50.0) <= 1e-6
    assert math.hypot(bot_pts[-1][0] - 90.0, bot_pts[-1][1] - 50.0) <= 1e-6


def test_overlap_keeps_short_stubs_tails_and_parallel_tracks_flush() -> None:
    """Short alignment stubs, uncovered tails, and nearby parallel runs never drop into gaps."""

    # 1. Uncovered 0.30 mm endpoint tail past a longer overlapping wire.
    routes_tail = {
        "long": [Point(x=0.0, y=40.0), Point(x=99.7, y=40.0)],
        "short": [Point(x=20.0, y=40.0), Point(x=100.0, y=40.0)],
    }
    vis_tail = ink_polylines(routes_tail)
    all_tail_segs = _segments(vis_tail["long"]) + _segments(vis_tail["short"])
    assert _min_seg_dist(100.0, 40.0, all_tail_segs) <= FLUSH_TOL_MM
    assert len(vis_tail["short"]) == 1
    assert vis_tail["short"][0] == [(99.7, 40.0), (100.0, 40.0)]

    # 2. Short 0.25 mm alignment stub into a pin is preserved.
    routes_stub = {
        "w": [Point(x=10.0, y=20.0), Point(x=50.0, y=20.0), Point(x=50.0, y=20.25)],
    }
    vis_stub = ink_polylines(routes_stub)
    assert len(vis_stub["w"]) == 1
    assert math.hypot(vis_stub["w"][0][-1][0] - 50.0, vis_stub["w"][0][-1][1] - 20.25) <= 1e-6

    # 3. Parallel track offset laterally by 0.25 mm is NOT erased by a longer neighbor.
    routes_par = {
        "long": [Point(x=0.0, y=30.25), Point(x=100.0, y=30.25)],
        "short": [Point(x=20.0, y=30.0), Point(x=60.0, y=30.0)],
    }
    vis_par = ink_polylines(routes_par)
    assert len(vis_par["short"]) == 1
    assert vis_par["short"][0] == [(20.0, 30.0), (60.0, 30.0)]


def test_svg_dxf_and_painter_output_stay_consistent_on_hopped_sheet(tmp_path: Path) -> None:
    """SVG, DXF, and Painter draw the same unbroken hop geometry on 03 control sheet."""

    clear_route_cache()
    session = Session.open(PANELS / "03_booster_pump_control_panel.pcad.yaml")
    sheet = session.project.sheet("control")
    _, page_h = sheet.page.dimensions()

    # 1. Recording painter check.
    wire_polys: list[list[tuple[float, float]]] = []

    class _SpyPainter(Painter):
        def __init__(self) -> None:
            self.layer = ""
            self.stroke = ""

        def set_layer(self, name: str) -> None:
            self.layer = name

        def set_stroke(self, color: str, width: float = 0.35) -> None:
            self.stroke = color

        def set_fill(self, color: str | None) -> None:
            pass

        def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
            if self.layer == "WIRES":
                wire_polys.append([(x1, y1), (x2, y2)])

        def polyline(self, points: list[tuple[float, float]]) -> None:
            if self.layer == "WIRES" and len(points) >= 2:
                wire_polys.append(list(points))

        def rect(self, x: float, y: float, w: float, h: float) -> None:
            pass

        def circle(self, cx: float, cy: float, r: float) -> None:
            pass

        def text(
            self,
            x: float,
            y: float,
            text: str,
            size: float = 2.5,
            align: str = "start",
            rotate: float = 0.0,
            *,
            bold: bool = False,
        ) -> None:
            pass

    draw_sheet_body(
        _SpyPainter(),
        sheet,
        session.catalog,
        coil_style=session.project.title_block.coil_style or "circle",
        drawing_style=sheet_drawing_style(sheet, session.project),
        project=session.project,
        sheet_no=2,
    )
    hop_polys = [p for p in wire_polys if any(abs(y - 78.95) < 0.2 and 361.0 < x < 364.0 for x, y in p)]
    assert len(hop_polys) == 1 and len(hop_polys[0]) >= 7

    # 2. SVG contains that exact unbroken polyline.
    svg = sheet_to_svg(sheet, session.catalog, project=session.project, sheet_index=1, sheet_count=4)
    root = ET.fromstring(svg)
    svg_hop_polys = []
    for elem in root.iter():
        if elem.tag.split("}")[-1] != "polyline":
            continue
        pts = [
            tuple(float(v) for v in tok.split(","))
            for tok in (elem.attrib.get("points") or "").split()
            if "," in tok
        ]
        if any(abs(y - 78.95) < 0.2 and 361.0 < x < 364.0 for x, y in pts):
            svg_hop_polys.append(pts)
    assert len(svg_hop_polys) == 1 and len(svg_hop_polys[0]) == len(hop_polys[0])

    # 3. DXF contains the matching unbroken LWPOLYLINE on WIRES.
    dxf_path = tmp_path / "control.dxf"
    sheet_to_dxf(dxf_path, sheet, session.catalog, project=session.project, sheet_index=1, sheet_count=4)
    doc = ezdxf.readfile(str(dxf_path))
    dxf_hop_polys = []
    for ent in doc.modelspace():
        if ent.dxf.layer != "WIRES" or ent.dxftype() != "LWPOLYLINE":
            continue
        pts = [(pt[0], page_h - pt[1]) for pt in ent.get_points()]
        if any(abs(y - 78.95) < 0.2 and 361.0 < x < 364.0 for x, y in pts):
            dxf_hop_polys.append(pts)
    assert len(dxf_hop_polys) == 1 and len(dxf_hop_polys[0]) == len(hop_polys[0])


def test_pin_lead_closes_sub_035_mm_symbol_inset_micro_gap() -> None:
    """A symbol whose body stops 0.25 mm short of its pin gets a flush lead."""

    dev = Device(
        library_id="test.micro_inset",
        id="test.micro_inset",
        name="Micro inset",
        category="control.relay",
        ref_prefix="K",
        schematic_width=20.0,
        schematic_height=20.0,
        pins=[
            PinDef(id="1", x=0.0, y=10.0, side="left"),
            PinDef(id="2", x=20.0, y=10.0, side="right"),
        ],
        primitives=[Primitive(type="rect", x=0.25, y=2.0, w=19.5, h=16.0)],
    )
    comp = Component(id="K1", library_id=dev.library_id, x=50.0, y=50.0)
    assert pin_lead(dev, comp, dev.pins[0]) == (0.25, 10.0)
    assert pin_lead(dev, comp, dev.pins[1]) == (19.75, 10.0)
    assert pin_gap(dev, comp, dev.pins[0]) == 0.0
    assert pin_gap(dev, comp, dev.pins[1]) == 0.0


def test_rotated_and_mirrored_control_coils_land_flush_on_pin_world() -> None:
    """Control coil leads meet pin_world for rotation=0/180 and mirror=False/True."""

    session = Session.create("CoilOrientation")
    for lib_id in ("iec.contactors.coil", "nema.contactors.coil"):
        dev = session.catalog.get(lib_id)
        for rotation in (0, 180):
            for mirror in (False, True):
                comp = Component(
                    id="K1",
                    library_id=lib_id,
                    x=120.0,
                    y=80.0,
                    rotation=rotation,
                    mirror=mirror,
                )
                drawn_segs: list[tuple[float, float, float, float]] = []

                class _SegSpy(Painter):
                    def set_stroke(self, color: str, width: float = 0.35) -> None:
                        pass

                    def set_fill(self, color: str | None) -> None:
                        pass

                    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
                        drawn_segs.append((x1, y1, x2, y2))

                    def polyline(self, points: list[tuple[float, float]]) -> None:
                        for a, b in zip(points, points[1:]):
                            drawn_segs.append((a[0], a[1], b[0], b[1]))

                    def rect(self, x: float, y: float, w: float, h: float) -> None:
                        pass

                    def circle(self, cx: float, cy: float, r: float) -> None:
                        pass

                    def text(
                        self,
                        x: float,
                        y: float,
                        text: str,
                        size: float = 2.5,
                        align: str = "start",
                        rotate: float = 0.0,
                        *,
                        bold: bool = False,
                    ) -> None:
                        pass

                draw_device(_SegSpy(), dev, comp, captions=False)
                for pin in dev.pins:
                    px, py = pin_world(comp, pin)
                    dist = _min_seg_dist(px, py, drawn_segs)
                    assert dist <= FLUSH_TOL_MM, (
                        f"{lib_id}.{pin.id} rot={rotation} mirror={mirror}: gap={dist:.4f} mm"
                    )


def test_dedup_and_io_hop_split_preserve_exact_pin_endpoints() -> None:
    """Exact final coordinates and short pin-side tails survive dedup and I/O hop splitting."""

    collapsed = collapse_collinear([(0.0, 10.0), (20.0, 10.0), (20.04, 10.0)])
    assert collapsed[0] == (0.0, 10.0)
    assert collapsed[-1] == (20.04, 10.0)

    hopped = hop_routes({"w": [(0.0, 10.0), (20.0, 10.0), (20.04, 10.0)]})
    assert hopped["w"][-1] == (20.04, 10.0)

    # Generated I/O crossing 1.10 mm before pin leaves a 0.20 mm tail (1.10 - 0.90).
    subs = _split_gaps(
        [Point(x=0.0, y=50.0), Point(x=20.0, y=50.0)],
        [_Gap(x=18.9, y=50.0, half=0.9)],
    )
    segs = [(a.x, a.y, b.x, b.y) for sub in subs for a, b in zip(sub, sub[1:])]
    assert _min_seg_dist(20.0, 50.0, segs) <= FLUSH_TOL_MM


def test_clamped_rail_override_and_unconnected_offpage_not_snapped() -> None:
    """Explicit rail overrides clamp onto painted rails; off-page ends never snap to foreign pins."""

    clear_route_cache()
    s = Session.create("RailClampAndOffpage")
    sh = s.sheet()
    sh.drawing_style = "ladder"
    sh.rail_hot = "L1"
    sh.rail_return = "L2"
    s.place("nema.operators.pb_no", ref="PB1", x=80.0, y=60.0, snap=False)
    s.place("iec.connection.offpage", ref="OP1", x=160.0, y=60.0, snap=False)
    s.place("nema.contactors.coil", ref="M1", x=190.0, y=60.0, snap=False)

    w_rail = s.wire("L1", "PB1.3")
    w_rail.from_at = Point(x=23.0, y=2.0)  # Intentionally above painted rail top.
    w_off = s.wire("PB1.4", "OP1.A")

    clear_route_cache()
    routes = route_sheet_wires(sh, s.catalog, project=s.project)
    geom = rail_geometry(sh, s.project)
    assert geom is not None and is_ladder_sheet(sh, s.project) and not is_iec_column_sheet(sh, s.project)

    # Rail wire lands flush ON the painted vertical rail span [geom.top, geom.bottom].
    rail_start = routes[w_rail.id][0]
    assert abs(rail_start.x - geom.left) <= FLUSH_TOL_MM
    assert geom.top - FLUSH_TOL_MM <= rail_start.y <= geom.bottom + FLUSH_TOL_MM

    # Off-page wire lands strictly on OP1.A, NOT snapped toward nearby M1.A1.
    op1 = sh.component("OP1")
    op1_pin = pin_world(op1, s.catalog.get(op1.library_id).pin("A"))
    m1 = sh.component("M1")
    m1_pin = pin_world(m1, s.catalog.get(m1.library_id).pin("A1"))
    off_end = routes[w_off.id][-1]
    assert math.hypot(off_end.x - op1_pin[0], off_end.y - op1_pin[1]) <= FLUSH_TOL_MM
    assert math.hypot(off_end.x - m1_pin[0], off_end.y - m1_pin[1]) > 5.0
