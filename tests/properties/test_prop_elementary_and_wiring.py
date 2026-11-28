"""Property-based tests for BUG-001..BUG-023: elementary layout, cleanup, routing, and wiring.

Every `@given` property uses the deterministic ``panelcad_ci`` Hypothesis profile
registered in ``tests/properties/conftest.py`` and real PanelCAD APIs.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from typing import Any

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from panelcad.api.session import Session
from panelcad.core.checks import _end_voltage, run_checks
from panelcad.core.cleanup import OUTPUT_RAIL_GAP, seat_outputs_at_rail
from panelcad.core.elementary_layout import (
    _crosses_own_body,
    _pin_named,
    elementary_layout_issues,
    issue_elementary,
    layout_elementary,
)
from panelcad.core.geometry import Point
from panelcad.core.ink import TAG_DY, TAG_SIZE, TEXT_ASCENT, symbol_ink_box, text_box
from panelcad.core.ladder import endpoint_is_rail, is_ladder_sheet, rail_geometry, rail_xs
from panelcad.core.models import Component, Device, Enclosure, PinDef, Project, Rail, Sheet, Wire
from panelcad.core.panel_wiring import (
    PanelWireRoute,
    add_zip_tie_waypoint,
    max_turn_angle_deg,
    route_panel_wires,
    verify_routes_inside_trays,
)
from panelcad.core.pin_ink import pin_gap, pin_lead
from panelcad.core.primitives import Primitive
from panelcad.core.route import (
    STUB,
    _clean_ortho_points,
    coincident_run_length,
    move_wire_corner,
    nearest_corner,
    nearest_run,
    path_hits_obstacles,
    set_run_channel,
)
from panelcad.core.sheet_quality import CROSSING_ALLOWANCE, PRIMARY, sheet_quality
from panelcad.core.wire_numbering import _end_key, wire_networks
from panelcad.importer.cleanup import remaining_gaps
from panelcad.importer.ladder_synth import check_converted_sheet_layout
from panelcad.render.io_ladder import io_bus_xs, io_card_size
from panelcad.render.junctions import junction_points
from panelcad.render.label_avoid import _hand_io_cards, covered_labels, resolve_labels
from panelcad.render.painter import draw_device
from panelcad.render.phase_ink import line_side_callouts
from panelcad.render.sheet import iter_wire_points, pin_world
from panelcad.render.sheet_labels import (
    place_device_tags,
    sheet_conductor_boxes,
    sheet_symbol_bodies,
)
from panelcad.render.svg import SvgPainter, sheet_to_svg
from panelcad.render.titleblock import working_rect
from panelcad.render.wire_labels import boxes_overlap, mark_box, place_wire_marks
from panelcad.render.wiring import (
    _body_interior,
    _conductor_key,
    component_obstacle,
    route_sheet_wires,
    wire_ends,
)
from tests.properties.strategies import (
    NEMA_CONTACTS,
    NEMA_LOADS,
    RAIL_NAME_TAGS,
    WIRE_NUMBERS,
    nema_ladder_spec,
)


# ---------------------------------------------------------------------------
# Shared test builders & geometry helpers (using real PanelCAD types)
# ---------------------------------------------------------------------------


def _new_ladder_session(
    name: str = "PropElem",
    *,
    hot: str = "L1",
    ret: str = "L2",
    size: str = "TABLOID",
) -> tuple[Session, Sheet]:
    session = Session.create(name, sheet_id="elementary", title="Elementary")
    session.set_title_block(
        company="Demo Controls",
        drawing_number="E-100",
        standard="NEMA/ANSI",
        drawing_style="ladder",
        coil_style="circle",
        rails=f"{hot}/{ret}",
        drawn_by="PropTest",
    )
    sheet = session.project.sheet("elementary")
    sheet.page.size = size
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    sheet.rail_hot = hot
    sheet.rail_return = ret
    return session, sheet


def _build_clean_ladder(spec: dict[str, Any], *, scramble: bool = False) -> tuple[Session, Sheet]:
    """Materialize a clean NEMA ladder Session from ``nema_ladder_spec``."""
    session, sheet = _new_ladder_session("CleanLadder")
    counts: dict[str, int] = {}
    coil_refs: list[str] = []

    def next_ref(prefix: str) -> str:
        counts[prefix] = counts.get(prefix, 0) + 1
        return f"{prefix}{counts[prefix]}"

    for r_idx, rung in enumerate(spec["rungs"]):
        y = 12.0 if scramble else 42.0 + r_idx * 40.0
        x = 12.0 if scramble else 55.0
        rung_contacts: list[tuple[str, str, str]] = []
        for lib_id, p_l, p_r in rung["contacts"]:
            prefix = "PB" if "pb" in lib_id else "ES" if "estop" in lib_id else "TR" if "timer" in lib_id else "CR"
            ref = next_ref(prefix)
            session.place(lib_id, ref=ref, x=x, y=y, snap=False, sheet_id=sheet.id)
            rung_contacts.append((ref, p_l, p_r))
            if not scramble:
                x += 45.0

        load_lib, l_l, l_r = rung["load"]
        l_prefix = "PL" if "pilot" in load_lib else "TR" if "timer" in load_lib else "M" if "contactor" in load_lib else "CR"
        load_ref = next_ref(l_prefix)
        coil_refs.append(load_ref)
        session.place(load_lib, ref=load_ref, x=(12.0 if scramble else 320.0), y=y, snap=False, sheet_id=sheet.id)

        first_ref, first_l, first_r = rung_contacts[0]
        session.wire("L1", f"{first_ref}.{first_l}", sheet_id=sheet.id)
        for i in range(len(rung_contacts) - 1):
            a_ref, _, a_r = rung_contacts[i]
            b_ref, b_l, _ = rung_contacts[i + 1]
            session.wire(f"{a_ref}.{a_r}", f"{b_ref}.{b_l}", sheet_id=sheet.id)
        last_ref, _, last_r = rung_contacts[-1]
        session.wire(f"{last_ref}.{last_r}", f"{load_ref}.{l_l}", sheet_id=sheet.id)
        session.wire(f"{load_ref}.{l_r}", "L2", sheet_id=sheet.id)

        if rung.get("seal_in"):
            seal_ref = f"{load_ref}-13"
            session.place(
                "nema.contactors.aux_no",
                ref=seal_ref,
                x=(12.0 if scramble else 55.0),
                y=(12.0 if scramble else y + 18.0),
                snap=False,
                sheet_id=sheet.id,
            )
            session.wire("L1", f"{seal_ref}.3", sheet_id=sheet.id)
            session.wire(f"{seal_ref}.4", f"{first_ref}.{first_r}", sheet_id=sheet.id)

    session.number_wires(overwrite=True)
    return session, sheet


def _pin_xy(session: Session, sheet: Sheet, ref: str, side: str = "left") -> tuple[float, float]:
    comp = sheet.component(ref)
    dev = session.catalog.get(comp.library_id)
    pin = next((p for p in dev.pins if str(p.side) == side), dev.pins[0])
    return pin_world(comp, pin)


def _segs(pts: list[Point]) -> list[tuple[Point, Point]]:
    return list(zip(pts, pts[1:]))


def _collinear_seg_overlap(a: tuple[Point, Point], b: tuple[Point, Point], min_span: float = 0.5) -> bool:
    (p1, p2), (q1, q2) = a, b
    if abs(p1.x - p2.x) < 0.05 and abs(q1.x - q2.x) < 0.05 and abs(p1.x - q1.x) < 0.5:
        lo = max(min(p1.y, p2.y), min(q1.y, q2.y))
        hi = min(max(p1.y, p2.y), max(q1.y, q2.y))
        return hi - lo > min_span
    if abs(p1.y - p2.y) < 0.05 and abs(q1.y - q2.y) < 0.05 and abs(p1.y - q1.y) < 0.5:
        lo = max(min(p1.x, p2.x), min(q1.x, q2.x))
        hi = min(max(p1.x, p2.x), max(q1.x, q2.x))
        return hi - lo > min_span
    return False


# ===========================================================================
# BUG-001: Return-rail wire shorting a pin carrying a different wire number
# ===========================================================================


@settings(max_examples=12)
@given(
    load=st.sampled_from(NEMA_LOADS),
    ret_rail=st.sampled_from(["L2", "X2", "0V"]),
    existing_num=st.sampled_from(["101", "105", "207"]),
    return_num=st.sampled_from(["104", "109", "210"]),
)
def test_prop_return_pin_short_fails_elementary_gate(
    load: tuple[str, str, str],
    ret_rail: str,
    existing_num: str,
    return_num: str,
) -> None:
    """BUG-001 (8ee58c0, CHANGELOG 0.5.31): Return-rail wire shorting a pin that already carries a different wire number must fail elementary_layout_issues and block issue."""
    assume(existing_num != return_num)
    load_lib, l_in, l_out = load
    session, sheet = _new_ladder_session("ReturnShort", ret=ret_rail)
    session.place("nema.operators.pb_no", ref="PB1", x=60.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.place(load_lib, ref="LD1", x=300.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB1.3", number="100", sheet_id=sheet.id)
    session.wire("PB1.4", f"LD1.{l_in}", number=existing_num, sheet_id=sheet.id)
    session.wire(f"LD1.{l_out}", ret_rail, number=return_num, sheet_id=sheet.id)

    layout_elementary(session, sheet)
    assert not any("shorts" in item for item in elementary_layout_issues(session, sheet))

    # Land a return-rail wire onto LD1.<l_in> which already carries existing_num != return_num.
    bad = session.wire(f"LD1.{l_in}", ret_rail, number=return_num, sheet_id=sheet.id)
    issues = elementary_layout_issues(session, sheet)
    assert any(
        bad.id in item and f"shorts LD1.{l_in} to {ret_rail}" in item for item in issues
    ), issues
    assert issue_elementary(session, sheet, force=True) is False


# ===========================================================================
# BUG-002: Terminal-row wires looping through boxes or swapping lanes
# ===========================================================================


@settings(max_examples=10)
@given(
    n_terms=st.integers(min_value=3, max_value=5),
    num_a=WIRE_NUMBERS,
    num_b=WIRE_NUMBERS,
    edited_num=WIRE_NUMBERS,
)
def test_prop_terminal_row_wires_avoid_boxes_and_keep_lane_order(
    n_terms: int,
    num_a: str,
    num_b: str,
    edited_num: str,
) -> None:
    """BUG-002 (155695b, 8ee58c0, test_elementary_layout.py): Terminal-row wires stay outside terminal boxes, keep equal-span lane order across wire-number edits, and arch loops fail the gate."""
    assume(len({num_a, num_b, edited_num}) == 3)
    session, sheet = _new_ladder_session("TerminalRow")
    session.place("nema.operators.pb_no", ref="PB1", x=60.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.place("nema.contactors.coil", ref="M1", x=300.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB1.3", number="100", sheet_id=sheet.id)
    session.wire("PB1.4", "M1.A1", number="101", sheet_id=sheet.id)
    session.wire("M1.A2", "L2", number="102", sheet_id=sheet.id)

    for idx in range(1, n_terms + 1):
        session.place(
            "iec.terminals.phoenix_ut_2p5",
            ref=f"X1-{idx}",
            x=90.0 + idx * 35.0,
            y=130.0,
            snap=False,
            sheet_id=sheet.id,
        )
    # Feed into X1-1 and out of X1-n, with two equal-span (1-step) jumpers on separate nets.
    session.wire("L1", "X1-1.A", number="100", sheet_id=sheet.id)
    j1 = session.wire("X1-1.B", "X1-2.B", number=num_a, sheet_id=sheet.id)
    j2 = session.wire("X1-2.A", "X1-3.A", number=num_b, sheet_id=sheet.id)
    session.wire(f"X1-{n_terms}.B", "L2", number="102", sheet_id=sheet.id)

    layout_elementary(session, sheet)
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    for w in sheet.wires:
        pts = routes[w.id]
        ends = {str(w.frm).split(".")[0], str(w.to).split(".")[0]}
        for comp in sheet.components:
            if comp.id in ends:
                rect = _body_interior(component_obstacle(sheet, session.catalog, comp, pad=0.0))
            else:
                rect = component_obstacle(sheet, session.catalog, comp)
            assert not path_hits_obstacles(pts, [rect], skip_ends=False), (w.id, comp.id, pts)

    ys_before = (
        [round(p.y, 3) for p in routes[j1.id]],
        [round(p.y, 3) for p in routes[j2.id]],
    )
    # Edit wire number on equal-span jumper j1 -> lane Y order must not swap.
    j1.number = edited_num
    j1.label = edited_num
    routes_after = route_sheet_wires(sheet, session.catalog, project=session.project)
    ys_after = (
        [round(p.y, 3) for p in routes_after[j1.id]],
        [round(p.y, 3) for p in routes_after[j2.id]],
    )
    assert ys_after == ys_before

    # Synthetic arch looping over terminal X1-2 must fail elementary_layout_issues.
    ax, ay, _, bx, by, _ = wire_ends(sheet, session.catalog, j1, session.project)
    j1.points = [
        Point(x=ax, y=ay - 14.0),
        Point(x=bx - 30.0, y=ay - 14.0),
        Point(x=bx - 30.0, y=ay + 14.0),
        Point(x=bx, y=ay + 14.0),
    ]
    issues = elementary_layout_issues(session, sheet)
    assert any(
        "arches over the terminals" in item
        or "loops around the terminals" in item
        or "runs through a symbol" in item
        for item in issues
    ), issues


# ===========================================================================
# BUG-003: Elementary device tags colliding with symbol bodies during squeeze
# ===========================================================================


@settings(max_examples=8)
@given(spec=nema_ladder_spec(min_rungs=2, max_rungs=4))
def test_prop_elementary_tags_clear_symbol_bodies(spec: dict[str, Any]) -> None:
    """BUG-003 (3231c5c, test_elementary_layout.py): Issued elementary layout keeps every device tag clear of other symbol bodies and working border, and squeezing a body into a tag fails the gate."""
    session, sheet = _build_clean_ladder(spec, scramble=True)
    layout_elementary(session, sheet)
    issues = elementary_layout_issues(session, sheet)
    assert not any("device label" in item and ("overlaps" in item or "within 1 mm" in item) for item in issues), issues

    _wx, wy, _ww, _wh = working_rect(sheet)
    tags = place_device_tags(sheet, session.catalog, ladder=True, project=session.project, sheet_no=1)
    bodies = dict(sheet_symbol_bodies(sheet, session.catalog))
    for comp in sheet.components:
        layout = tags.get(comp.id)
        if layout is None:
            continue
        tbox = text_box(layout[0], layout[1], comp.id, layout[3], layout[2])
        if tbox is None:
            continue
        assert tbox[1] >= wy - 0.1, (comp.id, tbox, wy)
        for bname, bbox in bodies.items():
            if bname == f"body:{comp.id}":
                continue
            assert not boxes_overlap(tbox, bbox, pad=0.0), (comp.id, bname, tbox, bbox)

    # Shoving rung 1's load down onto rung 2's load tag must fail the elementary gate.
    loads = [
        c
        for c in sheet.components
        if c.library_id in {lib for lib, _, _ in NEMA_LOADS}
    ]
    if len(loads) >= 2:
        loads.sort(key=lambda c: c.y)
        upper, lower = loads[0], loads[1]
        lower_tag = tags.get(lower.id)
        if lower_tag is not None:
            upper_dev = session.catalog.get(upper.library_id)
            upper.y = float(lower.y) - float(upper_dev.schematic_height) + 0.1
            squeezed = elementary_layout_issues(session, sheet)
            assert any("device label" in item for item in squeezed), squeezed


# ===========================================================================
# BUG-004: Contact right-side placement gate and load ordering
# ===========================================================================


@settings(max_examples=10)
@given(
    contact=st.sampled_from(NEMA_CONTACTS),
    load=st.sampled_from(NEMA_LOADS),
    with_overload=st.booleans(),
    shift_dx=st.floats(min_value=26.0, max_value=70.0, allow_nan=False, allow_infinity=False),
)
def test_prop_right_side_contacts_and_loads_gate(
    contact: tuple[str, str, str],
    load: tuple[str, str, str],
    with_overload: bool,
    shift_dx: float,
) -> None:
    """BUG-004 (3231c5c, test_elementary_layout.py): Contacts stay left of loads, loads sit at L2, and moving a contact right of the leftmost load fails the elementary gate."""
    c_lib, c_in, c_out = contact
    l_lib, l_in, l_out = load
    session, sheet = _new_ladder_session("RightGate")
    session.place(c_lib, ref="PB1", x=60.0, y=60.0, snap=False, sheet_id=sheet.id)
    session.place(l_lib, ref="M1", x=200.0, y=60.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", f"PB1.{c_in}", number="101", sheet_id=sheet.id)
    session.wire(f"PB1.{c_out}", f"M1.{l_in}", number="102", sheet_id=sheet.id)
    if with_overload:
        session.place("nema.protection.ol_contact", ref="OL1", x=260.0, y=60.0, snap=False, sheet_id=sheet.id)
        session.wire(f"M1.{l_out}", "OL1.95", number="103", sheet_id=sheet.id)
        session.wire("OL1.96", "L2", number="104", sheet_id=sheet.id)
    else:
        session.wire(f"M1.{l_out}", "L2", number="104", sheet_id=sheet.id)

    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    _left, right = rail_xs(sheet)
    assert _pin_xy(session, sheet, "PB1", "left")[0] < _pin_xy(session, sheet, "M1", "left")[0]
    if with_overload:
        assert _pin_xy(session, sheet, "M1", "left")[0] < _pin_xy(session, sheet, "OL1", "left")[0]
        assert right - _pin_xy(session, sheet, "OL1", "right")[0] <= 40.0
    else:
        assert right - _pin_xy(session, sheet, "M1", "right")[0] <= 40.0

    # Moving the contact right of the leftmost load M1 must fail _loads_on_the_right.
    sheet.component("PB1").x = float(sheet.component("M1").x) + shift_dx
    issues = elementary_layout_issues(session, sheet)
    assert any("PB1 sits to the right of the coil" in item or "not next to L2" in item for item in issues), issues


# ===========================================================================
# BUG-005: Drawn-ink tags and wire labels clearing terminal tags
# ===========================================================================


@settings(max_examples=8)
@given(
    load=st.sampled_from(NEMA_LOADS),
    n_terms=st.integers(min_value=2, max_value=4),
    ref_dx=st.floats(min_value=-35.0, max_value=-18.0, allow_nan=False, allow_infinity=False),
    ref_dy=st.floats(min_value=-8.0, max_value=-4.0, allow_nan=False, allow_infinity=False),
)
def test_prop_drawn_ink_tags_and_wire_labels_clear_terminal_tags(
    load: tuple[str, str, str],
    n_terms: int,
    ref_dx: float,
    ref_dy: float,
) -> None:
    """BUG-005 (155695b, test_elementary_layout.py): Tags anchor directly on their drawn symbol ink without colliding with rival ink or wire labels overlapping terminal tags; floating tags fail the gate."""
    l_lib, l_in, l_out = load
    session, sheet = _new_ladder_session("DrawnInk")
    session.place("nema.operators.pb_no", ref="PB1", x=10.0, y=10.0, snap=False, sheet_id=sheet.id)
    session.place(l_lib, ref="LD1", x=10.0, y=10.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB1.3", number="101", sheet_id=sheet.id)
    session.wire("PB1.4", f"LD1.{l_in}", number="102", sheet_id=sheet.id)
    session.wire(f"LD1.{l_out}", "L2", number="103", sheet_id=sheet.id)

    for i in range(1, n_terms + 1):
        session.place("iec.terminals.phoenix_ut_2p5", ref=f"X1-{i}", x=10.0, y=10.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "X1-1.A", number="101", sheet_id=sheet.id)
    for i in range(1, n_terms):
        session.wire(f"X1-{i}.B", f"X1-{i + 1}.A", number=str(200 + i), sheet_id=sheet.id)
    session.wire(f"X1-{n_terms}.B", "L2", number="103", sheet_id=sheet.id)

    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []

    res = resolve_labels(session.project, session.catalog, sheet, ladder=True, sheet_no=1)
    ld1 = sheet.component("LD1")
    if "LD1" in res.tags:
        ld1_ink = symbol_ink_box(ld1, session.catalog.get(ld1.library_id))
        ld1_tag = res.tags["LD1"]
        ld1_box = text_box(ld1_tag[0], ld1_tag[1], "LD1", ld1_tag[3], ld1_tag[2])
        assert ld1_box is not None
        assert 0.8 <= ld1_ink[1] - ld1_box[3] <= 4.5, (ld1_ink, ld1_box)
        assert abs((ld1_box[0] + ld1_box[2]) * 0.5 - (ld1_ink[0] + ld1_ink[2]) * 0.5) < 1.0

    # Wire labels must not overlap terminal tags.
    term_boxes = [
        text_box(res.tags[f"X1-{i}"][0], res.tags[f"X1-{i}"][1], f"X1-{i}", res.tags[f"X1-{i}"][3], res.tags[f"X1-{i}"][2])
        for i in range(1, n_terms + 1)
        if f"X1-{i}" in res.tags
    ]
    for w in sheet.wires:
        at = res.marks.get(w.id)
        if not at:
            continue
        mbox = mark_box(at[0], at[1], w.drawn_mark(ladder=True), align=at[2])
        for tbox in term_boxes:
            if tbox is not None:
                assert not boxes_overlap(mbox, tbox), (w.id, mbox, tbox)

    # Displacing an externally-tagged symbol's tag off its own body must fail elementary_layout_issues.
    if "LD1" in res.tags:
        ld1.properties["ref_dx"] = ref_dx
        ld1.properties["ref_dy"] = ref_dy
        issues = elementary_layout_issues(session, sheet)
        assert any("LD1" in item and "placed off its own symbol" in item for item in issues), issues


# ===========================================================================
# BUG-006: Coils and loads sit at L2, contacts stay left
# ===========================================================================


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FOUND BUG: layout_elementary + _flip_aux_off_conductors places a flipped aux_no tag at "
        "comp.y - 2.5 instead of ink_top - 2.5, failing elementary_layout_issues with "
        "'device label CR2 is placed off its own symbol'; minimal counterexample: "
        "2-rung NEMA ladder with aux_no contacts and seal_in=True"
    ),
)
@example(
    spec={
        "standard": "NEMA/ANSI",
        "rungs": [
            {
                "index": 1,
                "contacts": [("nema.contactors.aux_no", "3", "4")],
                "load": ("nema.operators.pilot_light", "X1", "X2"),
                "seal_in": False,
            },
            {
                "index": 2,
                "contacts": [("nema.contactors.aux_no", "3", "4")],
                "load": ("nema.contactors.coil", "A1", "A2"),
                "seal_in": True,
            },
        ],
    }
)
@settings(max_examples=8)
@given(spec=nema_ladder_spec(min_rungs=2, max_rungs=4))
def test_prop_coils_and_loads_sit_at_l2_contacts_left(spec: dict[str, Any]) -> None:
    """BUG-006 (7a86d69, test_elementary_layout.py): From scrambled coordinates, layout_elementary seats all loads near L2 and contacts left; moving any load mid-sheet fails the gate."""
    session, sheet = _build_clean_ladder(spec, scramble=True)
    assert elementary_layout_issues(session, sheet)
    layout_elementary(session, sheet)

    _left, right = rail_xs(sheet)
    load_libs = {lib for lib, _, _ in NEMA_LOADS}
    contact_libs = {lib for lib, _, _ in NEMA_CONTACTS}

    loads = [c for c in sheet.components if c.library_id in load_libs]
    contacts = [c for c in sheet.components if c.library_id in contact_libs]
    assert loads and contacts

    for lc in loads:
        rpin_x = _pin_xy(session, sheet, lc.id, "right")[0]
        assert right - rpin_x <= 40.0, (lc.id, right, rpin_x)
    min_load_left = min(_pin_xy(session, sheet, lc.id, "left")[0] for lc in loads)
    for cc in contacts:
        assert _pin_xy(session, sheet, cc.id, "right")[0] < min_load_left

    assert elementary_layout_issues(session, sheet) == []

    # Moving the first load mid-sheet must fail elementary_layout_issues.
    loads[0].x = 120.0
    issues = elementary_layout_issues(session, sheet)
    assert any(loads[0].id in item and "L2" in item for item in issues), issues


# ===========================================================================
# BUG-007: Inset symbol leads, rotated tags, and I/O label avoidance
# ===========================================================================


@settings(max_examples=8)
@given(
    inset=st.floats(min_value=1.0, max_value=4.0, allow_nan=False, allow_infinity=False),
    rotation=st.sampled_from([0, 90, 180, 270]),
    pitch=st.floats(min_value=12.0, max_value=18.0, allow_nan=False, allow_infinity=False),
    n_lights=st.integers(min_value=2, max_value=4),
)
def test_prop_wires_land_on_pins_and_labels_avoid_wires(
    inset: float,
    rotation: int,
    pitch: float,
    n_lights: int,
) -> None:
    """BUG-007 (074f8b6, test_wire_endpoints.py, test_wire_labels.py): Inset bodies get pin leads to pin_world; unreachable floating pins fail wire_end_off_pin; rotated symbols honor tag_at; I/O sheets resolve labels clear of cards and neighbors."""
    dev = Device(
        library_id="test.inset_prop",
        id="test.inset_prop",
        name="Inset box",
        category="control.relay",
        ref_prefix="K",
        schematic_width=20.0,
        schematic_height=20.0,
        pins=[
            PinDef(id="1", x=0.0, y=10.0, side="left"),
            PinDef(id="2", x=20.0, y=10.0, side="right"),
        ],
        primitives=[Primitive(type="rect", x=inset, y=inset, w=20.0 - 2.0 * inset, h=20.0 - 2.0 * inset)],
    )
    comp = Component(id="K1", library_id=dev.library_id, x=50.0, y=50.0, rotation=rotation)
    lead = pin_lead(dev, comp, dev.pins[0])
    assert lead is not None and abs(lead[0] - inset) < 1e-6
    assert pin_gap(dev, comp, dev.pins[0]) == 0.0

    painter = SvgPainter()
    draw_device(painter, dev, comp, tag_at=(115.0, 72.0, "start", 2.5))
    svg_out = "".join(painter.parts)
    assert ">K1<" in svg_out and "115.000" in svg_out

    # Unreachable floating pin (-15 mm) must be caught by wire_end_off_pin.
    s_bad = Session.create("OffPin")
    bad_dev = Device(
        library_id="test.float_prop",
        id="test.float_prop",
        name="Float box",
        category="control.relay",
        ref_prefix="K",
        schematic_width=20.0,
        schematic_height=20.0,
        pins=[
            PinDef(id="1", x=-15.0, y=10.0, side="left"),
            PinDef(id="2", x=20.0, y=10.0, side="right"),
        ],
        primitives=[Primitive(type="rect", x=inset, y=inset, w=20.0 - 2.0 * inset, h=20.0 - 2.0 * inset)],
    )
    s_bad.catalog.devices[bad_dev.library_id] = bad_dev
    sh_bad = s_bad.sheet()
    sh_bad.components.append(Component(id="KX1", library_id=bad_dev.library_id, x=60.0, y=60.0))
    sh_bad.components.append(Component(id="KX2", library_id=bad_dev.library_id, x=140.0, y=60.0))
    sh_bad.wires.append(Wire(id="wx1", frm="KX1.2", to="KX2.1"))
    hits = [f for f in run_checks(s_bad.project, s_bad.catalog) if f.check == "wire_end_off_pin"]
    assert [f.target for f in hits] == ["KX2.1"]

    # I/O sheet label avoidance clears card bounds and stacked neighbor bodies.
    s_io = Session.create("IOSeatProp")
    s_io.set_title_block(rail_hot="+24V", rail_return="0V")
    s_io.add_sheet("out", "Outputs", kind="io")
    s_io.place("oem.keyence.kv_b16tc", ref="A1", x=88.0, y=32.0, sheet_id="out", snap=False)
    for i in range(n_lights):
        s_io.place(
            "nema.operators.pilot_light",
            ref=f"LT{i + 1}",
            x=172.0,
            y=40.0 + i * pitch,
            sheet_id="out",
            snap=False,
        )
        s_io.wire(f"A1.Q{i}", f"LT{i + 1}.X1", sheet_id="out", number=f"Q40.{i}R")
    io_sheet = s_io.project.sheet("out")
    cards = _hand_io_cards(io_sheet, s_io.catalog)
    a1 = io_sheet.component("A1")
    cw, ch = io_card_size(s_io.catalog.get(a1.library_id), a1)
    assert cards["A1"] == (88.0, 32.0, 88.0 + cw, 32.0 + ch)

    res = resolve_labels(s_io.project, s_io.catalog, io_sheet, ladder=False, captions=False)
    for w in io_sheet.wires:
        at = res.marks.get(w.id)
        assert at is not None
        mbox = mark_box(at[0], at[1], w.drawn_mark(ladder=False), align=at[2])
        assert not boxes_overlap(mbox, cards["A1"]), (w.id, mbox, cards["A1"])
    bodies = dict(sheet_symbol_bodies(io_sheet, s_io.catalog))
    for i in range(n_lights - 1):
        tx, ty, talign, tsize = res.tags[f"LT{i + 1}"]
        tbox = text_box(tx, ty, f"LT{i + 1}", tsize, talign)
        assert tbox is not None
        assert not boxes_overlap(tbox, bodies[f"body:LT{i + 2}"]), (i, tbox)


# ===========================================================================
# BUG-008: Aux tag_below labels colliding with ladder conductors
# ===========================================================================


@settings(max_examples=8)
@given(
    aux_lib=st.sampled_from(["nema.contactors.aux_no", "nema.contactors.aux_nc"]),
    branch_dy=st.floats(min_value=32.0, max_value=40.0, allow_nan=False, allow_infinity=False),
)
def test_prop_aux_tags_do_not_overlap_ladder_conductors(aux_lib: str, branch_dy: float) -> None:
    """BUG-008 (de9395f): On ladder sheets, aux/tag_below labels flip above the symbol whenever their below-body seat would intersect a ladder conductor."""
    session, sheet = _new_ladder_session("AuxFlip")
    # Rung 1: PB1 -> M1; Rung 2 (branch_dy below): aux contact M1-13 -> M1.A1; Rung 3: wire passing through M1-13's below-body tag band.
    session.place("nema.operators.pb_no", ref="PB1", x=60.0, y=40.0, snap=False, sheet_id=sheet.id)
    session.place("nema.contactors.coil", ref="M1", x=300.0, y=40.0, snap=False, sheet_id=sheet.id)
    aux_y = 40.0 + branch_dy
    session.place(aux_lib, ref="M1-13", x=130.0, y=aux_y, snap=False, sheet_id=sheet.id)
    aux_pins = [p.id for p in session.catalog.get(aux_lib).pins]
    session.wire("L1", "PB1.3", number="101", sheet_id=sheet.id)
    session.wire("PB1.4", "M1.A1", number="102", sheet_id=sheet.id)
    session.wire("M1.A2", "L2", number="103", sheet_id=sheet.id)
    session.wire("L1", f"M1-13.{aux_pins[0]}", number="101", sheet_id=sheet.id)
    session.wire(f"M1-13.{aux_pins[1]}", "M1.A1", number="102", sheet_id=sheet.id)

    # Place a second rung whose conductor passes through M1-13's below-body tag seat while leaving M1-13's above-body seat clear.
    aux_dev = session.catalog.get(aux_lib)
    below_wire_y = aux_y + float(aux_dev.schematic_height) + 3.5
    pb_pin_y = float(session.catalog.get("nema.operators.pb_no").pin("3").y)
    pl_pin_y = float(session.catalog.get("nema.operators.pilot_light").pin("X1").y)
    session.place("nema.operators.pb_no", ref="PB2", x=60.0, y=below_wire_y - pb_pin_y, snap=False, sheet_id=sheet.id)
    session.place("nema.operators.pilot_light", ref="PL1", x=300.0, y=below_wire_y - pl_pin_y, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB2.3", number="101", sheet_id=sheet.id)
    session.wire("PB2.4", "PL1.X1", number="109", sheet_id=sheet.id)
    session.wire("PL1.X2", "L2", number="103", sheet_id=sheet.id)

    tags = place_device_tags(sheet, session.catalog, ladder=True, project=session.project, sheet_no=1)
    assert "M1-13" in tags
    tx, ty, talign, tsize = tags["M1-13"]
    tbox = text_box(tx, ty, "M1-13", tsize, talign)
    assert tbox is not None
    cond_boxes = [box for _name, box in sheet_conductor_boxes(sheet, session.catalog, session.project)]
    # Above-body seat is free, so M1-13's tag must not overlap any conductor box.
    assert not any(boxes_overlap(tbox, cbox, pad=0.0) for cbox in cond_boxes), (tbox, cond_boxes)


# ===========================================================================
# BUG-009: Pinless reconstruct.needs_info placeholder never crashes checks
# ===========================================================================


@settings(max_examples=8)
@given(
    n_placeholders=st.integers(min_value=1, max_value=3),
    px=st.floats(min_value=40.0, max_value=300.0, allow_nan=False, allow_infinity=False),
    py=st.floats(min_value=30.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    with_valid_rung=st.booleans(),
)
def test_prop_pinless_needs_info_blocks_without_crashing(
    n_placeholders: int,
    px: float,
    py: float,
    with_valid_rung: bool,
) -> None:
    """BUG-009 (de9395f, CHANGELOG 0.5.28): Pinless reconstruct.needs_info placeholders return None from _pin_named, never crash layout_elementary / elementary_layout_issues / remaining_gaps, and block issue_elementary."""
    session, sheet = _new_ladder_session("NeedsInfo")
    if with_valid_rung:
        session.place("nema.operators.pb_no", ref="PB1", x=60.0, y=50.0, snap=False, sheet_id=sheet.id)
        session.place("nema.contactors.coil", ref="M1", x=300.0, y=50.0, snap=False, sheet_id=sheet.id)
        session.wire("L1", "PB1.3", number="101", sheet_id=sheet.id)
        session.wire("PB1.4", "M1.A1", number="102", sheet_id=sheet.id)
        session.wire("M1.A2", "L2", number="103", sheet_id=sheet.id)

    for i in range(n_placeholders):
        session.place(
            "reconstruct.needs_info",
            ref=f"NI{i + 1}",
            x=px + i * 20.0,
            y=py,
            snap=False,
            allow_needs_info=True,
            sheet_id=sheet.id,
        )

    from panelcad.importer.cleanup import _issue as importer_issue

    ni_dev = session.catalog.get("reconstruct.needs_info")
    assert _pin_named(ni_dev, "", "left") is None
    assert _pin_named(ni_dev, "1", "right") is None

    issues = elementary_layout_issues(session, sheet)
    assert isinstance(issues, list)
    layout_elementary(session, sheet)
    gaps = remaining_gaps(session)
    assert gaps, "needs_info placeholder must produce unresolved cleanup gaps"
    assert importer_issue(session) is False
    if not with_valid_rung:
        assert issue_elementary(session, sheet, force=True) is False


# ===========================================================================
# BUG-010: Self-shorting wires and wires crossing symbol bodies
# ===========================================================================


@settings(max_examples=10)
@given(
    dev_pair=st.sampled_from(
        NEMA_CONTACTS + NEMA_LOADS + (("nema.terminals.feed_through", "A", "B"),)
    )
)
def test_prop_no_wire_through_symbol_body_or_self_short(dev_pair: tuple[str, str, str]) -> None:
    """BUG-010 (a51b85b, test_elementary_layout.py): A wire connecting a device's own pins fails elementary_layout_issues and cannot be issued; a clean ladder never routes a wire through any symbol body."""
    lib_id, pin_a, pin_b = dev_pair
    session, sheet = _new_ladder_session("SelfShort")
    session.place("nema.operators.pb_no", ref="PB9", x=60.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.place("nema.contactors.coil", ref="M9", x=300.0, y=50.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB9.3", number="101", sheet_id=sheet.id)
    session.wire("PB9.4", "M9.A1", number="102", sheet_id=sheet.id)
    session.wire("M9.A2", "L2", number="103", sheet_id=sheet.id)

    session.place(lib_id, ref="DUT1", x=180.0, y=110.0, snap=False, sheet_id=sheet.id)
    layout_elementary(session, sheet)

    # Clean routes on valid wires never hit foreign bodies.
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    for w in sheet.wires:
        pts = routes[w.id]
        ends = {str(w.frm).split(".")[0], str(w.to).split(".")[0]}
        for comp in sheet.components:
            if comp.id in ends:
                rect = _body_interior(component_obstacle(sheet, session.catalog, comp, pad=0.0))
            else:
                rect = component_obstacle(sheet, session.catalog, comp)
            assert not path_hits_obstacles(pts, [rect], skip_ends=False)

    # Self-short wire between DUT1's own pins must fail and block issue without being deleted.
    sheet.wires.append(Wire(id="self_w", frm=f"DUT1.{pin_a}", to=f"DUT1.{pin_b}", number="?"))
    issues = elementary_layout_issues(session, sheet)
    assert any("connects DUT1's own pins" in item for item in issues), issues
    assert issue_elementary(session, sheet, force=True) is False
    assert any(w.id == "self_w" for w in sheet.wires)


# ===========================================================================
# BUG-011: Invalid rung topologies (contacts-only, rail fuse, floating pin, open pin)
# ===========================================================================


@settings(max_examples=10)
@given(
    mode=st.sampled_from(["contacts_only", "rail_fuse", "floating_rail_pin", "open_pin"]),
    n_contacts=st.integers(min_value=1, max_value=3),
    ret_rail=st.sampled_from(["L2", "X2"]),
)
def test_prop_invalid_rung_topologies_fail_elementary_gate(
    mode: str,
    n_contacts: int,
    ret_rail: str,
) -> None:
    """BUG-011 (a51b85b, test_elementary_layout.py): Rail-to-rail contacts-only rungs, rail-to-rail fuses, pins floating beside the rail, and open pins all fail elementary_layout_issues and block issue."""
    session, sheet = _new_ladder_session("InvalidRung", ret=ret_rail)

    if mode == "contacts_only":
        refs = []
        for i in range(n_contacts):
            lib_id, p_in, p_out = NEMA_CONTACTS[i % len(NEMA_CONTACTS)]
            ref = f"K{i + 1}"
            session.place(lib_id, ref=ref, x=50.0 + i * 45.0, y=60.0, snap=False, sheet_id=sheet.id)
            refs.append((ref, p_in, p_out))
        session.wire("L1", f"{refs[0][0]}.{refs[0][1]}", number="101", sheet_id=sheet.id)
        for i in range(len(refs) - 1):
            session.wire(f"{refs[i][0]}.{refs[i][2]}", f"{refs[i + 1][0]}.{refs[i + 1][1]}", number=str(102 + i), sheet_id=sheet.id)
        session.wire(f"{refs[-1][0]}.{refs[-1][2]}", ret_rail, number="110", sheet_id=sheet.id)
        issues = elementary_layout_issues(session, sheet)
        assert any("no load" in item for item in issues), issues
        assert issue_elementary(session, sheet, force=True) is False

    elif mode == "rail_fuse":
        session.place("nema.protection.fuse_10a", ref="FU1", x=60.0, y=60.0, snap=False, sheet_id=sheet.id)
        session.wire("L1", "FU1.1", number="101", sheet_id=sheet.id)
        session.wire("FU1.2", ret_rail, number="102", sheet_id=sheet.id)
        issues = elementary_layout_issues(session, sheet)
        assert any("FU1 is a fuse from L1 to" in item for item in issues), issues
        assert issue_elementary(session, sheet, force=True) is False

    elif mode == "floating_rail_pin":
        left, _right = rail_xs(sheet)
        session.place("nema.operators.estop", ref="ES1", x=left + 5.0, y=80.0, snap=False, sheet_id=sheet.id)
        session.place("nema.contactors.coil", ref="M1", x=300.0, y=80.0, snap=False, sheet_id=sheet.id)
        session.wire("ES1.2", "M1.A1", number="105", sheet_id=sheet.id)
        session.wire("M1.A2", ret_rail, number="106", sheet_id=sheet.id)
        issues = elementary_layout_issues(session, sheet)
        assert any("ES1" in item and "does not land on L1" in item for item in issues), issues

    else:  # open_pin
        session.place("nema.operators.pb_no", ref="PB1", x=80.0, y=60.0, snap=False, sheet_id=sheet.id)
        session.place("nema.contactors.coil", ref="M1", x=300.0, y=60.0, snap=False, sheet_id=sheet.id)
        session.wire("L1", "PB1.3", number="101", sheet_id=sheet.id)
        session.wire("M1.A2", ret_rail, number="103", sheet_id=sheet.id)
        # PB1.4 and M1.A1 are left open.
        issues = elementary_layout_issues(session, sheet)
        assert issues, "open pins must fail elementary_layout_issues"
        assert issue_elementary(session, sheet, force=True) is False


# ===========================================================================
# BUG-012: Unwired holding contacts park under the start pushbutton
# ===========================================================================


@settings(max_examples=8)
@given(
    coil_num=st.integers(min_value=1, max_value=4),
    hold_x=st.floats(min_value=120.0, max_value=260.0, allow_nan=False, allow_infinity=False),
    hold_y=st.floats(min_value=20.0, max_value=140.0, allow_nan=False, allow_infinity=False),
)
def test_prop_unwired_holding_contact_parks_under_start(
    coil_num: int,
    hold_x: float,
    hold_y: float,
) -> None:
    """BUG-012 (a51b85b, test_elementary_layout.py): An unwired holding contact (<M>-13) parks vertically aligned under the start pushbutton instead of getting a separate rung."""
    session, sheet = _new_ladder_session("UnwiredHold")
    coil_ref = f"M{coil_num}"
    hold_ref = f"{coil_ref}-13"
    session.place("nema.operators.pb_nc", ref="PB2", x=40.0, y=40.0, snap=False, sheet_id=sheet.id)
    session.place("nema.operators.pb_no", ref="PB1", x=90.0, y=40.0, snap=False, sheet_id=sheet.id)
    session.place("nema.contactors.aux_no", ref=hold_ref, x=hold_x, y=hold_y, snap=False, sheet_id=sheet.id)
    session.place("nema.contactors.coil", ref=coil_ref, x=280.0, y=40.0, snap=False, sheet_id=sheet.id)
    session.wire("L1", "PB2.1", number="101", sheet_id=sheet.id)
    session.wire("PB2.2", "PB1.3", number="102", sheet_id=sheet.id)
    session.wire("PB1.4", f"{coil_ref}.A1", number="103", sheet_id=sheet.id)
    session.wire(f"{coil_ref}.A2", "L2", number="104", sheet_id=sheet.id)

    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    pb1_x, pb1_y = _pin_xy(session, sheet, "PB1", "left")
    h_x, h_y = _pin_xy(session, sheet, hold_ref, "left")
    assert abs(h_x - pb1_x) < 1.0, (h_x, pb1_x)
    assert h_y > pb1_y, (h_y, pb1_y)
    assert not any(w.frm.startswith(hold_ref) or w.to.startswith(hold_ref) for w in sheet.wires)


# ===========================================================================
# BUG-013: I/O wires land on 24V/0V bus columns and keep separate lanes
# ===========================================================================


@settings(max_examples=8)
@given(
    card_x=st.floats(min_value=165.0, max_value=255.0, allow_nan=False, allow_infinity=False),
    pitch=st.floats(min_value=10.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    n_channels=st.integers(min_value=2, max_value=6),
    is_output=st.booleans(),
)
def test_prop_io_wires_land_on_bus_and_keep_separate_lanes(
    card_x: float,
    pitch: float,
    n_channels: int,
    is_output: bool,
) -> None:
    """BUG-013 (14bc48a, da4fa80, test_io_bus_landing.py, test_io_route_lanes.py): I/O rail wires land on the painted +24V/0V bus columns, distinct conductors never stack collinearly, and junction dots belong to a single net."""
    s = Session.create("IOLanes")
    s.set_title_block(rail_hot="+24V", rail_return="0V")
    supply, zero = io_bus_xs()

    if not is_output:
        s.add_sheet("in", "Inputs", kind="io")
        card = "oem.keyence.kv_b16xc"
        s.place(card, ref="A1", x=card_x, y=32.0, sheet_id="in", snap=False)
        pins = [p.id for p in s.catalog.get(card).pins if p.id.upper().startswith(("X", "I"))][:n_channels]
        pb_pins = s.catalog.get("nema.operators.pb_no").pins
        for i, pin in enumerate(pins):
            s.place("nema.operators.pb_no", ref=f"PB{i + 1}", x=28.0, y=46.0 + pitch * i, sheet_id="in", snap=False)
            s.wire(f"PB{i + 1}.{pb_pins[1].id}", f"A1.{pin}", sheet_id="in", number=f"1{i:02d}")
            s.wire("+24V", f"PB{i + 1}.{pb_pins[0].id}", sheet_id="in", net="+24V")
        sheet = s.project.sheet("in")
    else:
        s.add_sheet("out", "Outputs", kind="io")
        card = "oem.keyence.kv_b16tc"
        s.place(card, ref="A2", x=88.0, y=32.0, sheet_id="out", snap=False)
        outs = [p.id for p in s.catalog.get(card).pins if p.id.upper().startswith(("Y", "Q"))][:n_channels]
        for i, q in enumerate(outs):
            s.place("nema.operators.pilot_light", ref=f"LT{i + 1}", x=328.0, y=46.0 + pitch * i, sheet_id="out", snap=False)
            s.wire(f"A2.{q}", f"LT{i + 1}.X1", sheet_id="out", number=f"Q{i}")
            s.wire(f"LT{i + 1}.X2", "0V", sheet_id="out", net="0V")
        sheet = s.project.sheet("out")

    routes = route_sheet_wires(sheet, s.catalog, project=s.project)
    wires = {w.id: w for w in sheet.wires}
    ids = list(routes)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            if _conductor_key(wires[a]) == _conductor_key(wires[b]):
                continue
            assert not any(
                _collinear_seg_overlap(p, q) for p in _segs(routes[a]) for q in _segs(routes[b])
            ), (card_x, pitch, a, b)

    pins_world = [
        (*pin_world(c, p), c.id)
        for c in sheet.components
        for p in s.catalog.get(c.library_id).pins
    ]
    for jx, jy in junction_points(routes, pins_world):
        keys = {
            _conductor_key(wires[wid])
            for wid, pts in routes.items()
            for p, q in _segs(pts)
            if min(p.x, q.x) - 0.5 <= jx <= max(p.x, q.x) + 0.5
            and min(p.y, q.y) - 0.5 <= jy <= max(p.y, q.y) + 0.5
        }
        assert len(keys) == 1, (jx, jy, keys)

    for w in sheet.wires:
        if w.frm == "+24V":
            assert abs(routes[w.id][0].x - supply) < 0.05
        if w.to == "0V":
            assert abs(routes[w.id][-1].x - zero) < 0.05


# ===========================================================================
# BUG-014: Cleanup preserves rungs, seats outputs at 14mm, keeps offpage feeds, is idempotent
# ===========================================================================


@settings(max_examples=8)
@given(
    n_rungs=st.integers(min_value=2, max_value=4),
    style=st.sampled_from(["ladder", ""]),
    offpage_feed=st.booleans(),
)
def test_prop_cleanup_preserves_rungs_seats_outputs_and_is_idempotent(
    n_rungs: int,
    style: str,
    offpage_feed: bool,
) -> None:
    """BUG-014 (2192e17, 83174b3, 14bc48a, e2e97fd, test_cleanup*.py): cleanup() seats rung outputs within OUTPUT_RAIL_GAP (14 mm) of L2, never worsens sheet_quality, keeps offpage-fed rungs free of invented L1 wires or 'L1' wire numbers, and is idempotent on repeat."""
    s = Session.create("PropCleanup")
    s.set_title_block(rail_hot="L1", rail_return="L2", drawing_style=style or "ladder")
    sheet = s.project.sheets[0]
    sheet.drawing_style = style or "ladder"
    sheet.rail_hot = "L1"
    sheet.rail_return = "L2"

    y = 40.0
    load_refs: list[str] = []
    for idx in range(n_rungs):
        c_lib, c_in, c_out = NEMA_CONTACTS[idx % len(NEMA_CONTACTS)]
        l_lib, l_in, l_out = NEMA_LOADS[idx % len(NEMA_LOADS)]
        c_ref = f"PB{idx + 1}"
        l_ref = f"LD{idx + 1}"
        load_refs.append(l_ref)
        if offpage_feed and idx == n_rungs - 1:
            s.place("iec.connection.offpage_from", ref="OP1", x=200.0, y=180.0, snap=False, sheet_id=sheet.id)
            s.place(c_lib, ref=c_ref, x=110.0, y=y, snap=False, sheet_id=sheet.id)
            s.place(l_lib, ref=l_ref, x=160.0, y=y, snap=False, sheet_id=sheet.id)
            s.wire("OP1.A", f"{c_ref}.{c_in}", number=str(300 + idx), sheet_id=sheet.id)
            s.wire(f"{c_ref}.{c_out}", f"{l_ref}.{l_in}", number=str(310 + idx), sheet_id=sheet.id)
            s.wire(f"{l_ref}.{l_out}", "L2", number="104", sheet_id=sheet.id)
        else:
            s.place(c_lib, ref=c_ref, x=50.0, y=y, snap=False, sheet_id=sheet.id)
            s.place(l_lib, ref=l_ref, x=110.0, y=y, snap=False, sheet_id=sheet.id)
            s.wire("L1", f"{c_ref}.{c_in}", number="101", sheet_id=sheet.id)
            s.wire(f"{c_ref}.{c_out}", f"{l_ref}.{l_in}", number=str(200 + idx), sheet_id=sheet.id)
            s.wire(f"{l_ref}.{l_out}", "L2", number="104", sheet_id=sheet.id)
        y += 32.0

    before_q = sheet_quality(sheet, s.catalog, s.project)
    s.cleanup()
    sheet = s.sheet(sheet.id)
    after_q = sheet_quality(sheet, s.catalog, s.project)

    assert after_q["overlaps"] <= before_q["overlaps"]
    assert after_q["through"] <= before_q["through"]
    allowance = CROSSING_ALLOWANCE if after_q["overlaps"] < before_q["overlaps"] else 0
    assert after_q["crossings"] <= before_q["crossings"] + allowance * max(1, before_q["overlaps"])

    _, right_rail = rail_xs(sheet)
    for l_ref in load_refs:
        comp = sheet.component(l_ref)
        dev = s.catalog.get(comp.library_id)
        body_right = float(comp.x) + float(dev.schematic_width) * comp.visual_scale()
        assert abs((right_rail - body_right) - OUTPUT_RAIL_GAP) <= 0.8, (l_ref, right_rail - body_right)

    if offpage_feed:
        op_x, op_y = _pin_xy(s, sheet, "OP1", "left")
        c_x, c_y = _pin_xy(s, sheet, f"PB{n_rungs}", "left")
        assert abs(op_y - c_y) < 0.8
        assert op_x <= c_x + 0.1
        # Offpage-fed rung wires keep their number and are never turned into "L1".
        for w in sheet.wires:
            if f"PB{n_rungs}." in (w.frm, w.to) or f"LD{n_rungs}." in (w.frm, w.to):
                assert w.number != "L1"

    # Second cleanup is idempotent.
    pose_1 = [(c.id, round(c.x, 2), round(c.y, 2)) for c in sheet.components]
    s.cleanup()
    pose_2 = [(c.id, round(c.x, 2), round(c.y, 2)) for c in s.sheet(sheet.id).components]
    assert pose_2 == pose_1


# ===========================================================================
# BUG-015: 3-phase power sheets never draw single-phase L1/L2 ladder rails
# ===========================================================================


@settings(max_examples=8)
@given(
    kind=st.sampled_from(["dol", "reversing", "soft_starter"]),
    standard=st.sampled_from(["IEC", "NEMA/ANSI"]),
    forced_hot=st.sampled_from(["L1", "L+"]),
    forced_ret=st.sampled_from(["L2", "0V"]),
)
def test_prop_three_phase_power_sheet_never_has_ladder_rails(
    kind: str,
    standard: str,
    forced_hot: str,
    forced_ret: str,
) -> None:
    """BUG-015 (6e188af, a3046bb, 493b21a, test_reconstruct_ladder.py): 3-phase power sheets never draw L1/L2 or L+/0V ladder rails, emit L1/L2/L3 supply T-caps, and flag forced ladder rails."""
    s = Session.create("ThreePhase")
    s.set_title_block(standard=standard)
    res = s.insert_circuit(kind=kind, control="local")
    pwr = s.sheet(res["sheet"])

    assert rail_geometry(pwr, s.project) is None
    wx, wy, ww, wh = working_rect(pwr)
    callouts = line_side_callouts(s.project, pwr, s.catalog)
    assert [c.text for c in callouts] == ["L1", "L2", "L3"]
    from panelcad.render.phase_ink import line_side_runs

    runs = line_side_runs(s.project, pwr, s.catalog)
    for callout, run in zip(callouts, runs):
        if run.points[0][1] >= wy + 3.4:
            assert callout.cap is not None
    svg = sheet_to_svg(pwr, s.catalog, project=s.project)
    root = ET.fromstring(svg)
    for el in root.iter():
        if el.tag.endswith("line"):
            x1 = float(el.attrib.get("x1", "0"))
            y1 = float(el.attrib.get("y1", "0"))
            x2 = float(el.attrib.get("x2", "0"))
            y2 = float(el.attrib.get("y2", "0"))
            assert not (
                abs(y1 - y2) < 0.5
                and abs(x2 - x1) >= 0.7 * ww
                and wy + 2.0 <= y1 <= wy + wh - 2.0
            ), f"Unexpected horizontal rail line in 3-phase SVG: ({x1},{y1})->({x2},{y2})"
            assert not (
                abs(x1 - x2) < 0.5
                and abs(y2 - y1) >= 0.7 * wh
                and wx + 2.0 <= x1 <= wx + ww - 2.0
            ), f"Unexpected vertical rail line in 3-phase SVG: ({x1},{y1})->({x2},{y2})"

    # Before forcing rails, there must be zero rail or missing-3ph-supply flags.
    rail_flags = {"power_sheet_has_ladder_rails", "rail_collision", "missing_three_phase_supply_callouts"}
    assert not [
        f
        for f in check_converted_sheet_layout(s)
        if f.get("sheet") == pwr.id and f.get("flag") in rail_flags
    ]
    pwr.drawing_style = "ladder"
    pwr.rail_hot = forced_hot
    pwr.rail_return = forced_ret
    findings = [
        f
        for f in check_converted_sheet_layout(s)
        if f.get("sheet") == pwr.id and f.get("flag") == "power_sheet_has_ladder_rails"
    ]
    assert findings, "Forced ladder rails on 3-phase power sheet must be flagged"


# ===========================================================================
# BUG-016: Orthogonal router stub clamping, collinear vertices, nearest_run, short-drop
# ===========================================================================


@settings(max_examples=15)
@given(
    span=st.floats(min_value=4.0, max_value=120.0, allow_nan=False, allow_infinity=False),
    channel=st.floats(min_value=10.0, max_value=90.0, allow_nan=False, allow_infinity=False),
    corner_dx=st.floats(min_value=-25.0, max_value=40.0, allow_nan=False, allow_infinity=False),
    corner_dy=st.floats(min_value=-25.0, max_value=40.0, allow_nan=False, allow_infinity=False),
    drop_dy=st.floats(min_value=4.0, max_value=12.0, allow_nan=False, allow_infinity=False),
)
def test_prop_orthogonal_route_endpoints_and_stub_clamping(
    span: float,
    channel: float,
    corner_dx: float,
    corner_dy: float,
    drop_dy: float,
) -> None:
    """BUG-016 (d24c26c, d1bf2c6, test_route.py, test_wire_drag_gui.py): Orthogonal route helpers preserve endpoints, maintain orthogonality, skip zero-length segments in nearest_run, keep stub clamping, and avoid short-drop double strokes."""
    # 1. set_run_channel preserves endpoints and stays strictly orthogonal.
    h2 = [Point(x=10.0, y=30.0), Point(x=10.0 + span, y=30.0)]
    pulled = set_run_channel(h2, 0, "h", channel)
    assert (pulled[0].x, pulled[0].y) == (10.0, 30.0)
    assert (pulled[-1].x, pulled[-1].y) == (10.0 + span, 30.0)
    for a, b in _segs(pulled):
        assert abs(a.x - b.x) < 1e-3 or abs(a.y - b.y) < 1e-3

    # 2. nearest_run ignores zero-length segments and returns valid H/V segments.
    with_zero = [
        Point(x=0.0, y=0.0),
        Point(x=0.0, y=0.0),
        Point(x=50.0, y=0.0),
        Point(x=50.0, y=50.0),
    ]
    hit = nearest_run(with_zero, 25.0, 1.0, max_dist=4.0)
    assert hit == (1, "h")

    # 3. _clean_ortho_points preserves endpoints and removes strictly collinear duplicates.
    collinear = [
        Point(x=0.0, y=0.0),
        Point(x=20.0, y=0.0),
        Point(x=20.0, y=0.0),
        Point(x=20.0 + span, y=0.0),
        Point(x=20.0 + span, y=40.0),
    ]
    cleaned = _clean_ortho_points(collinear)
    assert (cleaned[0].x, cleaned[0].y) == (0.0, 0.0)
    assert (cleaned[-1].x, cleaned[-1].y) == (20.0 + span, 40.0)
    assert len(cleaned) == 3

    # 4. move_wire_corner preserves endpoints and orthogonality and clamps stub on pin-adjacent L-bend.
    l3 = [Point(x=0.0, y=0.0), Point(x=40.0, y=0.0), Point(x=40.0, y=40.0)]
    assert nearest_corner(l3, 40.5, 0.5) == 1
    assert nearest_corner(l3, 0.1, 0.1) is None
    moved = move_wire_corner(l3, 1, 40.0 + corner_dx, 20.0 + corner_dy)
    assert (moved[0].x, moved[0].y) == (0.0, 0.0)
    assert (moved[-1].x, moved[-1].y) == (40.0, 40.0)
    for a, b in _segs(moved):
        assert abs(a.x - b.x) < 1e-3 or abs(a.y - b.y) < 1e-3
    # When corner moves vertically off y=0 while span >= STUB+1, first horizontal stub must stay >= STUB.
    if abs(20.0 + corner_dy) > 1.0 and len(moved) >= 3 and abs(moved[1].y - moved[0].y) < 1e-3:
        assert abs(moved[1].x - moved[0].x) >= min(STUB, 40.0) - 1e-3

    # 5. Short-drop power pins do not retrace/double-stroke the lead.
    s = Session.create("ShortDropProp")
    s.place("iec.protection.disconnect_3p", ref="Q1", x=40.0, y=20.0, snap=False)
    q1_bot = pin_world(s.sheet().component("Q1"), s.catalog.get("iec.protection.disconnect_3p").pin("2"))[1]
    s.place("iec.protection.fuse_10a", ref="F1A", x=29.0, y=q1_bot + drop_dy, rotation=90, snap=False)
    s.place("iec.protection.fuse_10a", ref="F1B", x=66.0, y=q1_bot + drop_dy, rotation=90, snap=False)
    s.place("iec.protection.fuse_10a", ref="F1C", x=110.0, y=q1_bot + drop_dy, rotation=90, snap=False)
    s.wire("Q1.2", "F1A.1", number="L1")
    s.wire("Q1.4", "F1B.1", number="L2")
    s.wire("Q1.6", "F1C.1", number="L3")
    for w in s.sheet().wires:
        pts = iter_wire_points(s.sheet(), s.catalog, w)
        for idx, (s1, e1) in enumerate(_segs(pts)):
            for s2, e2 in _segs(pts)[idx + 1 :]:
                assert not _collinear_seg_overlap((s1, e1), (s2, e2), min_span=0.8), (w.id, pts)


# ===========================================================================
# BUG-017: Backpanel wire routes stay inside trays with smooth radii (< 25 deg)
# ===========================================================================


@settings(max_examples=8)
@given(
    cb_x=st.floats(min_value=52.0, max_value=68.0, allow_nan=False, allow_infinity=False),
    k1_x=st.floats(min_value=95.0, max_value=115.0, allow_nan=False, allow_infinity=False),
    f1_x=st.floats(min_value=140.0, max_value=155.0, allow_nan=False, allow_infinity=False),
    with_zip_tie=st.booleans(),
)
def test_prop_backpanel_routes_stay_inside_trays_with_smooth_radii(
    cb_x: float,
    k1_x: float,
    f1_x: float,
    with_zip_tie: bool,
) -> None:
    """BUG-017 (b20c6d6, 238cae9, 7739049, test_panel_wire_routing.py): Backpanel wires stay strictly inside wire trays with smooth step angles (< 25 deg) and monotonic rounded cut lengths."""
    sch = Sheet(
        id="s1",
        title="Main Schematic",
        kind="schematic",
        components=[
            Component(id="CB1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=40.0),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=100.0, y=40.0),
            Component(id="F1", library_id="iec.protection.overload_9a", x=160.0, y=40.0),
        ],
        wires=[
            Wire(id="w1", number="101", gauge="14 AWG", color="BK", type="MTW", frm="CB1.2", to="K1.L1"),
            Wire(id="w2", number="102", gauge="14 AWG", color="RD", type="MTW", frm="CB1.4", to="K1.L2"),
            Wire(id="w3", number="103", gauge="14 AWG", color="BU", type="MTW", frm="CB1.6", to="K1.L3"),
            Wire(id="w4", number="201", gauge="18 AWG", color="WH", type="MTW", frm="K1.T1", to="F1.1"),
        ],
    )
    lay = Sheet(
        id="layout1",
        title="Backpanel Layout",
        kind="layout",
        enclosure=Enclosure(x=20.0, y=60.0, width_mm=400.0, height_mm=400.0, depth_mm=200.0, draw_scale=0.5),
        rails=[Rail(id="din1", x=40.0, y=120.0, length_mm=160.0, height_mm=14.0)],
        properties={
            "layout_items": [
                {"id": "wt-top", "kind": "duct", "x": 30.0, "y": 80.0, "length_mm": 180.0, "width_mm": 16.0, "orientation": "h"},
                {"id": "wt-mid", "kind": "duct", "x": 30.0, "y": 170.0, "length_mm": 180.0, "width_mm": 16.0, "orientation": "h"},
                {"id": "wt-left", "kind": "duct", "x": 30.0, "y": 80.0, "length_mm": 110.0, "width_mm": 16.0, "orientation": "v"},
                {"id": "wt-right", "kind": "duct", "x": 194.0, "y": 80.0, "length_mm": 110.0, "width_mm": 16.0, "orientation": "v"},
                {"ref": "CB1", "kind": "device", "device": "iec.breakers.mcb_3p_32a", "x": cb_x, "y": 110.0, "scale": 0.5},
                {"ref": "K1", "kind": "device", "device": "iec.contactors.ac3_9a", "x": k1_x, "y": 110.0, "scale": 0.5},
                {"ref": "F1", "kind": "device", "device": "iec.protection.overload_9a", "x": f1_x, "y": 110.0, "scale": 0.5},
            ]
        },
    )
    session = Session(Project(name="PropBackpanel", sheets=[sch, lay]))
    if with_zip_tie:
        add_zip_tie_waypoint(session, "layout1", 80.0, 88.0, wire_numbers=["101", "102", "103"])

    routes = route_panel_wires(session, "layout1")
    assert len(routes) == 4
    for r in routes:
        assert isinstance(r, PanelWireRoute)
        assert max_turn_angle_deg(r.points) < 25.0, (r.wire_number, max_turn_angle_deg(r.points))
        assert r.cut_length_mm >= r.path_2d_mm
        assert math.isclose(r.cut_length_mm % 10.0, 0.0, abs_tol=1e-6)
        assert math.isclose(r.cut_length_in * 2.0, round(r.cut_length_in * 2.0), abs_tol=1e-6)

    chk = verify_routes_inside_trays(session, "layout1")
    assert chk["ok"], chk["violations"]
    for w_chk in chk["wires"]:
        assert w_chk["outside_tray_points"] == 0
        assert w_chk["max_turn_angle_deg"] < 25.0


# ===========================================================================
# BUG-018: Device tags matching a rail name resolve to device pins, not rails
# ===========================================================================


@settings(max_examples=12)
@given(
    rail_tag=RAIL_NAME_TAGS,
    style=st.sampled_from(["ladder", "power", "freeform"]),
    dev_x=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    dev_y=st.floats(min_value=40.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)
def test_prop_device_tag_matching_rail_resolves_to_pin(
    rail_tag: str,
    style: str,
    dev_x: float,
    dev_y: float,
) -> None:
    """BUG-018 (CHANGELOG 0.5.7, test_device_rail_name.py): A pin reference on a device whose tag matches a rail name (e.g. L1.X2) resolves as a component pin in routing, wire numbering, and voltage checks, never as the sheet rail."""
    other_tag = "H1" if rail_tag != "H1" else "H2"
    session = Session.create("RailTagProp")
    if style == "ladder":
        session.set_title_block(drawing_style="ladder", rails="120VAC/N")
    session.sheet().drawing_style = style  # type: ignore[assignment]
    session.place("nema.operators.pilot_light", ref=rail_tag, x=dev_x, y=dev_y, snap=False)
    session.place("nema.operators.pilot_light", ref=other_tag, x=dev_x + 90.0, y=dev_y, snap=False)

    made = session.wire(f"{rail_tag}.X2", f"{other_tag}.X1")
    sheet = session.sheet()

    assert not endpoint_is_rail(sheet, f"{rail_tag}.X2", session.project)
    assert _end_key(sheet, session.project, f"{rail_tag}.X2")[0] == "pin"

    comp = sheet.component(rail_tag)
    dev = session.catalog.get(comp.library_id)
    ax, ay = pin_world(comp, dev.pin("X2"))
    pts = route_sheet_wires(sheet, session.catalog, session.project)[made.id]
    assert abs(pts[0].x - ax) < 0.8 and abs(pts[0].y - ay) < 0.8

    if style == "ladder":
        assert _end_voltage(sheet, session.project, f"{rail_tag}.X2", made) != (120.0, "ac")
        session.place("nema.operators.pb_nc", ref="PB1", x=60.0, y=dev_y + 40.0, snap=False)
        rail_w = session.wire("PB1.1", "120VAC")
        assert endpoint_is_rail(sheet, "120VAC", session.project)
        assert _end_key(sheet, session.project, "120VAC")[0] == "rail"
        assert _end_voltage(sheet, session.project, "120VAC", rail_w) == (120.0, "ac")


# ===========================================================================
# BUG-019: Direct hot-to-return rail wire refused on rail sheets, allowed on rail-less sheets
# ===========================================================================


@settings(max_examples=10)
@given(
    rail_pair=st.sampled_from([("L1", "L2", "ladder"), ("L+", "0V", "iec"), ("24V", "0V", "iec")]),
    reverse=st.booleans(),
    railless_style=st.sampled_from(["power", "freeform"]),
)
def test_prop_direct_hot_to_return_rail_wire_refused(
    rail_pair: tuple[str, str, str],
    reverse: bool,
    railless_style: str,
) -> None:
    """BUG-019 (CHANGELOG 0.5.7, test_rail_wire_gui.py): Wiring hot rail directly to return rail is refused with ValueError on ladder/IEC rail sheets while allowed on rail-less power/freeform sheets."""
    hot, ret, rail_style = rail_pair
    frm, to = (ret, hot) if reverse else (hot, ret)

    s_rail = Session.create("ShortRail")
    s_rail.set_title_block(
        standard="IEC" if rail_style == "iec" else "NEMA/ANSI",
        drawing_style=rail_style,
        rails=f"{hot}/{ret}",
    )
    s_rail.sheet().drawing_style = rail_style  # type: ignore[assignment]
    s_rail.sheet().rail_hot = hot
    s_rail.sheet().rail_return = ret
    with pytest.raises(ValueError, match="would short the rails"):
        s_rail.wire(frm, to)
    assert s_rail.sheet().wires == []

    s_open = Session.create("NoRail")
    s_open.sheet().drawing_style = railless_style  # type: ignore[assignment]
    open_frm, open_to = ("L2", "L1") if reverse else ("L1", "L2")
    made = s_open.wire(open_frm, open_to)
    assert made.frm == open_frm and made.to == open_to


# ===========================================================================
# BUG-020: Power sheet single-pole fuses and multi-branch feeder lanes stay isolated
# ===========================================================================


@settings(max_examples=6)
@given(
    branches=st.integers(min_value=2, max_value=5),
    style=st.sampled_from(["ladder", ""]),
    fuse_spacing=st.floats(min_value=38.0, max_value=48.0, allow_nan=False, allow_infinity=False),
)
def test_prop_power_sheet_fuses_and_branch_lanes_stay_isolated(
    branches: int,
    style: str,
    fuse_spacing: float,
) -> None:
    """BUG-020 (CHANGELOG 0.5.9, test_schematic_quality.py): Multi-branch feeders keep each branch in its own non-overlapping column with separate phase lanes and scale >= 0.62; single-pole fuses between multi-pole devices stay preserved rather than piled together."""
    # 1. Multi-branch feeder columns & phase isolation.
    s = Session.create("FeederProp")
    s.set_title_block(standard="NEMA/ANSI", drawing_style=style or "ladder", rails="L1/L2")
    if style:
        s.sheet().drawing_style = style  # type: ignore[assignment]
    s.place("nema.protection.disconnect_3p", ref="DISC1", x=36.0, y=30.0, snap=False)
    s.place("nema.protection.fuse_3p", ref="FU1", x=36.0, y=100.0, snap=False)
    for idx in range(1, branches + 1):
        ox = 80.0 + idx * 70.0
        s.place("nema.breakers.mcb_3p_32a", ref=f"CB{idx}", x=ox, y=30.0, snap=False)
        s.place("nema.contactors.ac3_9a", ref=f"M{idx}", x=ox - 2.0, y=90.0, snap=False)
        s.place("nema.protection.overload", ref=f"OL{idx}", x=ox, y=170.0, snap=False)
        s.place("nema.loads.motor_3ph", ref=f"MTR{idx}", x=ox, y=230.0, snap=False)
    s.wire("DISC1.T1", "FU1.1")
    s.wire("DISC1.T2", "FU1.3")
    s.wire("DISC1.T3", "FU1.5")
    for idx in range(1, branches + 1):
        s.wire("FU1.2", f"CB{idx}.1")
        s.wire("FU1.4", f"CB{idx}.3")
        s.wire("FU1.6", f"CB{idx}.5")
        s.wire(f"CB{idx}.2", f"M{idx}.L1")
        s.wire(f"CB{idx}.4", f"M{idx}.L2")
        s.wire(f"CB{idx}.6", f"M{idx}.L3")
        s.wire(f"M{idx}.T1", f"OL{idx}.T1")
        s.wire(f"M{idx}.T2", f"OL{idx}.T2")
        s.wire(f"M{idx}.T3", f"OL{idx}.T3")
        s.wire(f"OL{idx}.2", f"MTR{idx}.T1")
        s.wire(f"OL{idx}.4", f"MTR{idx}.T2")
        s.wire(f"OL{idx}.6", f"MTR{idx}.T3")
    s.cleanup()
    sh = s.sheet()
    for comp in sh.components:
        assert comp.visual_scale() >= 0.62
    bodies = sheet_symbol_bodies(sh, s.catalog)
    for i, (n1, b1) in enumerate(bodies):
        for n2, b2 in bodies[i + 1 :]:
            assert not boxes_overlap(b1, b2), (n1, n2, b1, b2)

    routes = route_sheet_wires(sh, s.catalog, project=s.project)
    wires_by_id = {w.id: w for w in sh.wires}
    wids = list(routes)
    for i, wa in enumerate(wids):
        for wb in wids[i + 1 :]:
            na = str(wires_by_id[wa].number or wa)
            nb = str(wires_by_id[wb].number or wb)
            if na == nb:
                continue
            assert not any(
                _collinear_seg_overlap(p, q, min_span=1.0)
                for p in _segs(routes[wa])
                for q in _segs(routes[wb])
            ), (na, nb)

    # 2. Rotated single-pole fuses between multi-pole devices stay preserved (not piled together).
    s_fuse = Session.create("DenseFuses")
    s_fuse.set_title_block(standard="IEC", drawing_style="")
    s_fuse.place("iec.protection.disconnect_3p", ref="Q1", x=40.0, y=20.0, snap=False)
    for i, ref in enumerate(("F1A", "F1B", "F1C")):
        s_fuse.place("iec.protection.fuse_10a", ref=ref, x=22.0 + i * fuse_spacing, y=76.0, rotation=90, snap=False)
    for i, ref in enumerate(("F2A", "F2B", "F2C")):
        s_fuse.place("iec.protection.fuse_10a", ref=ref, x=22.0 + i * fuse_spacing, y=116.0, rotation=90, snap=False)
    s_fuse.place("iec.drives.vfd_1k5", ref="U1", x=52.0, y=156.0, snap=False)
    s_fuse.place("iec.loads.motor_3ph", ref="M1", x=150.0, y=178.0, snap=False)
    s_fuse.wire("Q1.2", "F1A.1", number="L1")
    s_fuse.wire("Q1.4", "F1B.1", number="L2")
    s_fuse.wire("Q1.6", "F1C.1", number="L3")
    s_fuse.wire("F1A.2", "F2A.1", number="L1")
    s_fuse.wire("F1B.2", "F2B.1", number="L2")
    s_fuse.wire("F1C.2", "F2C.1", number="L3")
    s_fuse.wire("F2A.2", "U1.L1", number="L1")
    s_fuse.wire("F2B.2", "U1.L2", number="L2")
    s_fuse.wire("F2C.2", "U1.L3", number="L3")
    s_fuse.wire("U1.U", "M1.U1", number="201")
    s_fuse.wire("U1.V", "M1.V1", number="202")
    s_fuse.wire("U1.W", "M1.W1", number="203")
    s_fuse.cleanup()
    f_sh = s_fuse.sheet()
    xs_after = [f_sh.component(r).x for r in ("F1A", "F1B", "F1C")]
    assert max(xs_after) - min(xs_after) >= fuse_spacing * 1.5
    for ref in ("F1A", "F1B", "F1C", "F2A", "F2B", "F2C"):
        assert f_sh.component(ref).rotation == 90


# ===========================================================================
# BUG-021: Circuit Builder splits control rung nets and power phases
# ===========================================================================


@settings(max_examples=8)
@given(
    kind=st.sampled_from(["dol", "reversing", "star_delta", "soft_starter", "plc_motor"]),
    standard=st.sampled_from(["NEMA/ANSI", "IEC"]),
)
def test_prop_circuit_builder_splits_rung_nets_and_phases(kind: str, standard: str) -> None:
    """BUG-021 (CHANGELOG 0.4.0, test_circuit_builder.py): Circuit Builder breaks wire numbers across every control contact/PB/OL pin pair and assigns unique numbers per separate net and phase."""
    session = Session.create(f"CB-{kind}-{standard}")
    session.set_title_block(standard=standard)
    result = session.insert_circuit(kind=kind, control="local")

    sheet_ids = [result["sheet"]]
    if result.get("control_sheet"):
        sheet_ids.append(result["control_sheet"])
    if result.get("io_sheet"):
        sheet_ids.append(result["io_sheet"])

    contact_pairs = (("11", "12"), ("13", "14"), ("21", "22"), ("1", "2"), ("3", "4"), ("95", "96"), ("X1", "X2"))
    rail_nums = {"24V", "+24V", "0V", "L+", "L-", "L1", "L2", "L3", "N", "PE", "GND"}

    for sid in sheet_ids:
        page = session.sheet(sid)
        # 1. Separate electrical networks on control/IO/ladder sheets never share a non-rail wire number.
        is_ctrl = sid == result.get("control_sheet") or sid == result.get("io_sheet") or getattr(page, "drawing_style", "") == "ladder"
        if is_ctrl:
            owners: dict[str, set[int]] = {}
            for idx, items in enumerate(wire_networks(session.project, session.catalog)):
                for net_sh, w in items:
                    if net_sh.id != sid:
                        continue
                    num = str(w.number or "").strip()
                    if not num or num in rail_nums:
                        continue
                    owners.setdefault(num, set()).add(idx)
            for num, found in owners.items():
                assert len(found) == 1, (sid, num, found)

        # 2. Breaking control contacts never share the same wire number on both pins of a contact pair.
        pin_nums: dict[tuple[str, str], set[str]] = {}
        for w in page.wires:
            num = str(w.number or "").strip()
            if not num:
                continue
            for end in (w.frm, w.to):
                if "." in end:
                    ref, pid = end.split(".", 1)
                    pin_nums.setdefault((ref, pid), set()).add(num)

        for comp in page.components:
            lid = comp.library_id.lower()
            if not any(k in lid for k in ("pb_", "aux_", "ol_contact", "selector", "estop", "limit", "contact_")):
                continue
            for pa, pb in contact_pairs:
                na = pin_nums.get((comp.id, pa), set())
                nb = pin_nums.get((comp.id, pb), set())
                if na and nb:
                    assert not (na & nb), (sid, comp.id, pa, pb, na, nb)

    # 3. Power sheet phases keep distinct wire numbers per phase on load leads.
    pwr = session.sheet(result["sheet"])
    phase_nums: dict[str, set[str]] = {}
    for w in pwr.wires:
        if w.net in {"T1", "T2", "T3", "U1", "V1", "W1"} and w.number:
            phase_nums.setdefault(w.net, set()).add(w.number)
    if {"T1", "T2", "T3"} <= set(phase_nums):
        assert len(phase_nums["T1"] | phase_nums["T2"] | phase_nums["T3"]) >= 3


# ===========================================================================
# BUG-022: Primary return keeps left fuse straight and uses free pin
# ===========================================================================


@settings(max_examples=8)
@given(
    n_ctrl=st.integers(min_value=1, max_value=3),
    t1_x=st.floats(min_value=120.0, max_value=350.0, allow_nan=False, allow_infinity=False),
    far_pin_initially=st.booleans(),
)
def test_prop_primary_return_keeps_left_fuse_straight_and_uses_free_pin(
    n_ctrl: int,
    t1_x: float,
    far_pin_initially: bool,
) -> None:
    """BUG-022 (CHANGELOG 0.5.27, test_elementary_layout.py): Control transformer primary return (T1.H4 -> FU2) uses the free facing pin (FU2.2) without routing through FU2's body or moving L2 onto the occupied primary pin."""
    session, sheet = _new_ladder_session("PrimaryFuse")
    session.place("nema.protection.fuse_10a", ref="FU1", x=60.0, y=40.0, snap=False, sheet_id=sheet.id)
    session.place("nema.protection.fuse_10a", ref="FU2", x=60.0, y=62.0, snap=False, sheet_id=sheet.id)
    session.place("nema.power.control_transformer", ref="T1", x=t1_x, y=38.0, snap=False, sheet_id=sheet.id)

    session.wire("L1", "FU1.1", number="100", sheet_id=sheet.id)
    session.wire("FU1.2", "T1.H1", number="101", sheet_id=sheet.id)
    if far_pin_initially:
        # Initially wired to far pin FU2.1 (would cross FU2 body): layout_elementary retargets to FU2.2.
        session.wire("T1.H4", "FU2.1", number="102", sheet_id=sheet.id)
    else:
        session.wire("T1.H4", "FU2.2", number="102", sheet_id=sheet.id)
        session.wire("FU2.1", "L2", number="104", sheet_id=sheet.id)

    for i in range(n_ctrl):
        session.place("nema.operators.pb_no", ref=f"PB{i + 1}", x=80.0, y=120.0 + i * 36.0, snap=False, sheet_id=sheet.id)
        session.place("nema.relays.cr", ref=f"CR{i + 1}", x=280.0, y=120.0 + i * 36.0, snap=False, sheet_id=sheet.id)
        session.wire("L1", f"PB{i + 1}.3", number="100", sheet_id=sheet.id)
        session.wire(f"PB{i + 1}.4", f"CR{i + 1}.A1", number=str(110 + i), sheet_id=sheet.id)
        session.wire(f"CR{i + 1}.A2", "L2", number="104", sheet_id=sheet.id)

    layout_elementary(session, sheet)
    ends = {(str(w.frm), str(w.to)) for w in sheet.wires} | {(str(w.to), str(w.frm)) for w in sheet.wires}
    assert ("T1.H4", "FU2.2") in ends, ends
    if not far_pin_initially:
        assert ("FU2.1", "L2") in ends, ends
        assert not any("ties the primary" in item for item in elementary_layout_issues(session, sheet))
        assert not any("runs through a symbol" in item for item in elementary_layout_issues(session, sheet))


# ===========================================================================
# BUG-023: IEC horizontal rail drag follows pin column, not stale riser
# ===========================================================================


@settings(max_examples=5)
@given(
    start_x=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    start_y=st.floats(min_value=60.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    stale_x=st.floats(min_value=30.0, max_value=55.0, allow_nan=False, allow_infinity=False),
    dx=st.integers(min_value=18, max_value=42),
    dy=st.integers(min_value=10, max_value=26),
)
def test_prop_wire_to_rail_endpoint_follows_rail_axis(
    start_x: float,
    start_y: float,
    stale_x: float,
    dx: int,
    dy: int,
) -> None:
    """BUG-023 (CHANGELOG 0.5.11/0.5.9, test_drag_wire_routes.py): While dragging a device wired to an IEC horizontal rail, the preview rail endpoint follows the pin's current column along the rail axis instead of jumping to a stale stored riser X."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from panelcad.gui.canvas import ComponentItem, WireItem
    from panelcad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    session = Session.create("IECDragRail")
    session.set_title_block(standard="IEC", rails="L+/0V")
    session.sheet().drawing_style = "iec"
    session.place("iec.operators.pb_no", ref="S1", x=start_x, y=start_y, snap=False)
    wire = session.wire("L+", "S1.13")
    wire.points = [Point(x=stale_x, y=30.0), Point(x=stale_x, y=start_y)]

    win = MainWindow(session)
    try:
        win.resize(1200, 800)
        win.show()
        app.processEvents()
        view = win.canvas
        view.fit_page()
        app.processEvents()
        view.set_select_mode()
        app.processEvents()

        item = next(i for i in view._items if isinstance(i, ComponentItem) and i.component_id == "S1")
        center = view.mapFromScene(item.sceneBoundingRect().center())
        p_start = QPoint(int(center.x()), int(center.y()))
        p_end = QPoint(p_start.x() + dx, p_start.y() + dy)
        QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p_start, 0)
        QTest.mouseMove(view.viewport(), p_end, 0)
        app.processEvents()

        sheet = session.sheet()
        live_wire = session.find_wire(wire_id=wire.id)
        saved_pts = list(live_wire.points)
        live_wire.points = []
        try:
            ax, ay, _, bx, by, _ = wire_ends(sheet, session.catalog, live_wire, session.project)
        finally:
            live_wire.points = saved_pts

        wire_item = next(i for i in view._items if isinstance(i, WireItem) and i.wire_id == wire.id)
        path = wire_item.path()
        assert path.elementCount() == 2
        e0 = path.elementAt(0)
        e1 = path.elementAt(1)
        assert abs(e0.x - ax) < 1.0 and abs(e0.y - ay) < 1.0
        assert abs(e1.x - bx) < 1.0 and abs(e1.y - by) < 1.0
        assert abs(e0.x - stale_x) > 5.0

        QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p_end, 0)
        app.processEvents()
        assert live_wire.points == []
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
