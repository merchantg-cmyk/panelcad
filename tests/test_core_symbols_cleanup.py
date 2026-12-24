"""Focused tests for core NEMA/IEC symbol cleanups and newly added symbols."""

from __future__ import annotations

import math

import pytest

from panelcad.core.ink import device_ref_layout
from panelcad.core.models import Component
from panelcad.core.primitives import arc_polyline
from panelcad.importer.symbols import resolve_symbol
from panelcad.library.catalog import default_catalog
from panelcad.library.panel import GENERIC_BY_CATEGORY, NOT_IN_PANEL_CATEGORIES
from panelcad.render.painter import draw_device, is_control_coil
from panelcad.render.svg import SvgPainter

NEW_PAIRED_IDS = (
    "contactors.contactor_2p_1no",
    "contactors.contactor_4p",
    "contactors.reversing_pair",
    "protection.overload_1ph",
    "relays.contact_no",
    "relays.contact_nc",
    "relays.contact_co",
    "relays.latching",
    "operators.selector_key",
    "operators.pb_mushroom_maintained",
    "operators.limit_no_held",
    "operators.limit_nc_held",
    "operators.limit_no_nc",
    "sensors.prox_2wire",
    "sensors.photoelectric",
    "loads.heater_1ph",
    "loads.heater_3ph",
    "operators.beacon",
    "operators.buzzer",
    "loads.brake_coil",
    "loads.motor_dc",
    "loads.motor_1ph_pe",
    "loads.motor_3ph_pe",
    "protection.fuse_2p",
    "protection.fuse_holder",
    "protection.fuse_control",
    "protection.disconnect_1p",
    "protection.fused_disconnect_2p",
    "protection.fused_disconnect_3p",
)

NEW_NEMA_ONLY_IDS = (
    "operators.selector_2pos",
    "connection.ground",
)

ALL_NEW_LIBRARY_IDS = (
    tuple(f"nema.{suffix}" for suffix in NEW_PAIRED_IDS + NEW_NEMA_ONLY_IDS)
    + tuple(f"iec.{suffix}" for suffix in NEW_PAIRED_IDS)
)


def _point_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _pin_gap(device, pin) -> float:
    px, py = float(pin.x), float(pin.y)
    best = float("inf")
    for prim in device.primitives:
        if prim.type == "line":
            best = min(best, _point_seg_dist(px, py, prim.x, prim.y, prim.x2, prim.y2))
        elif prim.type == "rect":
            rx, ry, rw, rh = prim.x, prim.y, prim.w, prim.h
            for a, b in (
                ((rx, ry), (rx + rw, ry)),
                ((rx + rw, ry), (rx + rw, ry + rh)),
                ((rx + rw, ry + rh), (rx, ry + rh)),
                ((rx, ry + rh), (rx, ry)),
            ):
                best = min(best, _point_seg_dist(px, py, a[0], a[1], b[0], b[1]))
        elif prim.type == "circle":
            best = min(best, abs(math.hypot(px - prim.x, py - prim.y) - prim.r))
        elif prim.type == "arc":
            pts = arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep)
            for a, b in zip(pts, pts[1:]):
                best = min(best, _point_seg_dist(px, py, a[0], a[1], b[0], b[1]))
        elif prim.type == "polyline":
            for a, b in zip(prim.points, prim.points[1:]):
                best = min(best, _point_seg_dist(px, py, a[0], a[1], b[0], b[1]))
    return best


@pytest.mark.parametrize("library_id", ALL_NEW_LIBRARY_IDS)
def test_new_symbol_geometry_pins_and_render(library_id: str):
    cat = default_catalog()
    device = cat.get(library_id)
    expected_std = "NEMA/ANSI" if library_id.startswith("nema.") else "IEC"
    assert device.standard == expected_std
    assert device.schematic_width > 0
    assert device.schematic_height > 0
    assert device.primitives
    assert device.ref_prefix
    for pin in device.pins:
        assert _pin_gap(device, pin) <= 0.05, (library_id, pin.id)
    painter = SvgPainter()
    comp = Component(id=f"{device.ref_prefix}1", library_id=library_id, x=20.0, y=20.0)
    draw_device(painter, device, comp)
    assert painter.parts, library_id


def test_multipole_contactors_not_hijacked_as_single_control_coil():
    cat = default_catalog()
    for prefix in ("nema", "iec"):
        for suffix in (
            "contactors.contactor_2p_1no",
            "contactors.contactor_4p",
            "contactors.reversing_pair",
        ):
            lid = f"{prefix}.{suffix}"
            device = cat.get(lid)
            comp = Component(id="M1" if prefix == "nema" else "K1", library_id=lid, x=10.0, y=10.0)
            assert not is_control_coil(device, lid), lid
            assert device_ref_layout(device, comp) is not None, lid


def test_iec_coil_renders_rectangle_while_nema_renders_circle():
    cat = default_catalog()
    iec_coil = cat.get("iec.contactors.coil")
    assert any(p.type == "rect" for p in iec_coil.primitives)
    assert not any(p.type == "circle" for p in iec_coil.primitives)

    for rot in (0, 90):
        painter_iec = SvgPainter()
        draw_device(
            painter_iec,
            iec_coil,
            Component(id="K1", library_id="iec.contactors.coil", x=10.0, y=10.0, rotation=rot),
            coil_style="circle",
        )
        svg_iec = "\n".join(painter_iec.parts)
        assert "<rect " in svg_iec and "<circle " not in svg_iec, rot

        painter_nema = SvgPainter()
        draw_device(
            painter_nema,
            cat.get("nema.contactors.coil"),
            Component(id="M1", library_id="nema.contactors.coil", x=10.0, y=10.0, rotation=rot),
            coil_style="circle",
        )
        svg_nema = "\n".join(painter_nema.parts)
        assert "<circle " in svg_nema, rot


def test_mechanical_interlock_uses_dashed_link_and_triangle():
    cat = default_catalog()
    for lid in ("iec.contactors.mech_interlock", "nema.contactors.mech_interlock"):
        device = cat.get(lid)
        assert not any(p.type == "rect" for p in device.primitives), lid
        assert not any(p.type == "text" for p in device.primitives), lid
        polys = [p for p in device.primitives if p.type == "polyline"]
        assert len(polys) == 1 and len(polys[0].points) == 4, lid
        assert polys[0].points[0] == polys[0].points[-1], lid
        dashes = [p for p in device.primitives if p.type == "line"]
        assert len(dashes) >= 4, lid


def test_safety_relay_removes_baked_pin_texts_and_nema_uses_parallel_bars():
    cat = default_catalog()
    pin_ids = {"A1", "A2", "S11", "S12", "S21", "S22", "13", "14", "23", "24", "S33", "S34"}
    for lid in ("iec.relays.safety_24vdc", "nema.relays.safety_24vdc"):
        device = cat.get(lid)
        texts = {str(p.text).strip() for p in device.primitives if p.type == "text"}
        assert texts.isdisjoint(pin_ids), (lid, texts & pin_ids)
        assert {"CH1", "CH2", "RST"} <= texts, (lid, texts)

    nema_k4 = cat.get("nema.relays.k_4co_24vdc")
    bars = [p for p in nema_k4.primitives if p.type == "line" and p.x == p.x2 and p.x in (31.0, 34.5)]
    assert len(bars) == 8


def test_estop_variants_have_no_baked_pin_numbers_and_clean_heads():
    cat = default_catalog()
    pin_nums = {"11", "12", "21", "22"}
    for prefix in ("iec", "nema"):
        for suffix in ("operators.estop_2nc_v", "operators.estop_2nc_right"):
            lid = f"{prefix}.{suffix}"
            device = cat.get(lid)
            texts = {str(p.text).strip() for p in device.primitives if p.type == "text"}
            assert texts.isdisjoint(pin_nums), (lid, texts & pin_nums)
            arcs = [p for p in device.primitives if p.type == "arc"]
            assert arcs, lid


def test_nema_limits_and_process_switches_use_contact_circles():
    cat = default_catalog()
    suffixes = (
        "operators.limit_no",
        "operators.limit_nc",
        "operators.limit_no_held",
        "operators.limit_nc_held",
        "operators.limit_no_nc",
        "operators.float_no",
        "operators.float_nc",
        "operators.level_no",
        "operators.level_nc",
        "operators.pressure_no",
        "operators.pressure_nc",
        "operators.temperature_no",
        "operators.temperature_nc",
        "operators.flow_no",
        "operators.flow_nc",
        "operators.foot_no",
        "operators.foot_nc",
    )
    for suffix in suffixes:
        lid = f"nema.{suffix}"
        device = cat.get(lid)
        dots = [p for p in device.primitives if p.type == "circle" and abs(p.r - 1.2) < 1e-6]
        expected_min = 4 if suffix.endswith("_no_nc") else 2
        assert len(dots) >= expected_min, lid


def test_proximity_sensors_use_diamond_body():
    cat = default_catalog()
    for prefix in ("iec", "nema"):
        for suffix in ("operators.prox_3wire", "sensors.prox_24v", "sensors.prox_2wire", "sensors.photoelectric"):
            lid = f"{prefix}.{suffix}"
            device = cat.get(lid)
            diamonds = [
                p for p in device.primitives
                if p.type == "polyline" and len(p.points) == 5 and p.points[0] == p.points[-1]
            ]
            assert diamonds, lid


def test_loads_solenoid_fan_and_motor_6lead_cleanups():
    cat = default_catalog()
    iec_sol = cat.get("iec.loads.solenoid")
    polys = [
        p for p in iec_sol.primitives
        if p.type == "polyline" and len(p.points) == 5 and p.points[0] == p.points[-1]
    ]
    assert polys
    assert any(p.type == "line" and p.x != p.x2 and p.y != p.y2 for p in iec_sol.primitives)

    for lid in ("iec.loads.fan_24v", "nema.loads.fan_24v"):
        fan = cat.get(lid)
        assert len([p for p in fan.primitives if p.type == "arc"]) == 6, lid
        leads = [p for p in fan.primitives if p.type == "line" and p.x == 0]
        assert len(leads) == 2
        for lead in leads:
            assert math.hypot(lead.x2 - 22.0, lead.y2 - 18.0) == pytest.approx(12.0, abs=0.05)

    for lid in ("iec.loads.motor_3ph_6lead", "nema.loads.motor_3ph_6lead"):
        m6 = cat.get(lid)
        right_pins = sorted((p.y for p in m6.pins if p.side == "right"))
        assert right_pins == [23.0, 26.0, 29.0], lid


def test_iec_fuses_use_narrow_cartridges_and_differentiate_10a():
    cat = default_catalog()
    f3 = cat.get("iec.protection.fuse_3p")
    rects = [p for p in f3.primitives if p.type == "rect"]
    assert len(rects) == 3
    assert all(r.w < 6.0 for r in rects)
    f_std = cat.get("iec.protection.fuse")
    f_10a = cat.get("iec.protection.fuse_10a")
    assert not any(p.type == "text" for p in f_std.primitives)
    assert any(p.type == "text" and p.text == "10A" for p in f_10a.primitives)


def test_new_load_categories_and_importer_precedence():
    cat = default_catalog()
    assert "load.heater" in GENERIC_BY_CATEGORY
    assert "load.brake" in GENERIC_BY_CATEGORY
    assert "load.heater" in NOT_IN_PANEL_CATEGORIES
    assert "load.brake" in NOT_IN_PANEL_CATEGORIES
    assert cat.get("nema.loads.heater_1ph").ref_prefix == "HTR"
    assert cat.get("nema.loads.brake_coil").ref_prefix == "BRK"
    assert resolve_symbol(cat, tag="CR2", type_text="", standard="NEMA/ANSI")["library_id"] == "nema.relays.cr"
    assert resolve_symbol(cat, tag="S1", type_text="nc", standard="IEC")["library_id"] == "iec.operators.limit_nc"


ROUND2_UPGRADED_IDS = (
    "iec.contactors.ac3_9a",
    "iec.contactors.ac3_32a",
    "iec.contactors.aux_no",
    "iec.contactors.aux_nc",
    "iec.protection.ol_contact",
    "iec.relays.k_4co_24vdc",
    "nema.relays.k_4co_24vdc",
    "iec.timers.off_delay",
    "iec.relays.alternating",
    "nema.relays.alternating",
    "iec.breakers.mcb_1p_16a",
    "iec.breakers.mcb_2p",
    "iec.breakers.mcb_3p_32a",
    "iec.breakers.mccb_3p_100a",
    "iec.breakers.mpcb_3p",
    "iec.protection.disconnect_2p",
    "nema.protection.disconnect_2p",
    "iec.operators.estop",
    "iec.operators.estop_2nc",
    "iec.operators.estop_2nc_v",
    "iec.operators.estop_2nc_right",
    "nema.operators.estop",
    "nema.operators.estop_2nc",
    "nema.operators.estop_2nc_v",
    "nema.operators.estop_2nc_right",
    "iec.operators.pb_no",
    "iec.operators.pb_nc",
    "iec.operators.pb_illum",
    "iec.operators.selector_no",
    "iec.operators.selector_2pos",
    "iec.operators.selector_3pos",
    "nema.operators.selector_3pos",
    "iec.operators.limit_no",
    "iec.operators.limit_nc",
    "iec.operators.float_no",
    "iec.operators.float_nc",
    "iec.operators.pressure_no",
    "iec.operators.pressure_nc",
    "iec.operators.foot_no",
    "iec.operators.foot_nc",
)


@pytest.mark.parametrize("library_id", ROUND2_UPGRADED_IDS)
def test_round2_upgraded_symbols_pins_and_render(library_id: str):
    cat = default_catalog()
    device = cat.get(library_id)
    assert device.primitives
    for pin in device.pins:
        assert _pin_gap(device, pin) <= 0.05, (library_id, pin.id)
    painter = SvgPainter()
    comp = Component(id=f"{device.ref_prefix}1", library_id=library_id, x=20.0, y=20.0)
    draw_device(painter, device, comp)
    assert painter.parts, library_id


def test_iec_contactors_ac3_use_rectangle_coils():
    cat = default_catalog()
    for lid in ("iec.contactors.ac3_9a", "iec.contactors.ac3_32a"):
        dev = cat.get(lid)
        assert not any(p.type == "circle" for p in dev.primitives), lid
        rects = [p for p in dev.primitives if p.type == "rect"]
        assert len(rects) == 2, lid
        coil = min(rects, key=lambda r: r.w * r.h)
        assert coil.w < 10.0 and coil.h >= 6.0, (lid, coil)
        # Coil leads join top and bottom of the coil rectangle.
        cx = coil.x + coil.w / 2.0
        lines = [p for p in dev.primitives if p.type == "line"]
        ends = {(round(ln.x, 2), round(ln.y, 2)) for ln in lines} | {
            (round(ln.x2, 2), round(ln.y2, 2)) for ln in lines
        }
        assert (round(cx, 2), round(coil.y, 2)) in ends, (lid, coil)
        assert (round(cx, 2), round(coil.y + coil.h, 2)) in ends, (lid, coil)


def test_iec_off_delay_and_vertical_timers_use_iec_rectangle_coils():
    cat = default_catalog()
    tof = cat.get("iec.timers.off_delay")
    assert not any(p.type == "circle" for p in tof.primitives)
    rects = [p for p in tof.primitives if p.type == "rect"]
    assert len(rects) == 3
    assert any(r.fill for r in rects)
    texts = {p.text for p in tof.primitives if p.type == "text"}
    assert {"KT", "TOF"} <= texts

    for lid in ("iec.timers.on_delay", "iec.timers.off_delay"):
        dev = cat.get(lid)
        painter = SvgPainter()
        draw_device(
            painter,
            dev,
            Component(id="KT1", library_id=lid, x=40.0, y=40.0, rotation=90),
            captions=False,
        )
        svg = "\n".join(painter.parts)
        assert "<rect " in svg and "<circle " not in svg, lid

    nema_ton = cat.get("nema.timers.on_delay")
    painter_nema = SvgPainter()
    draw_device(
        painter_nema,
        nema_ton,
        Component(id="TR1", library_id="nema.timers.on_delay", x=40.0, y=40.0, rotation=90),
        captions=False,
    )
    assert "<circle " in "\n".join(painter_nema.parts)


def test_k_4co_24vdc_display_name_matches_two_changeover_poles():
    cat = default_catalog()
    expected_pins = {"A1", "A2", "11", "12", "14", "21", "22", "24"}
    for lid in ("iec.relays.k_4co_24vdc", "nema.relays.k_4co_24vdc"):
        dev = cat.get(lid)
        assert dev.name == "Relay 2 C/O 24VDC", lid
        assert dev.properties.get("contacts") == "2CO", lid
        assert {p.id for p in dev.pins} == expected_pins, lid


def test_iec_breakers_have_x_fixed_contact_marks():
    cat = default_catalog()
    cases = (
        ("iec.breakers.mcb_1p_16a", [(10.0, 14.0)]),
        ("iec.breakers.mcb_2p", [(8.0, 16.0), (18.0, 16.0)]),
        ("iec.breakers.mcb_3p_32a", [(8.0, 16.0), (18.0, 16.0), (28.0, 16.0)]),
        ("iec.breakers.mccb_3p_100a", [(9.0, 18.0), (21.0, 18.0), (33.0, 18.0)]),
        ("iec.breakers.mpcb_3p", [(8.0, 16.0), (18.0, 16.0), (28.0, 16.0)]),
    )
    for lid, contacts in cases:
        dev = cat.get(lid)
        lines = [p for p in dev.primitives if p.type == "line"]
        for cx, cy in contacts:
            # No horizontal disconnect bar at the fixed contact.
            assert not any(
                ln.y == ln.y2 == pytest.approx(cy) and min(ln.x, ln.x2) < cx < max(ln.x, ln.x2)
                for ln in lines
            ), (lid, cx, cy)
            # Two crossing short diagonals forming an 'x' centered at (cx, cy).
            crosses = [
                ln
                for ln in lines
                if abs((ln.x + ln.x2) / 2.0 - cx) <= 0.1
                and abs((ln.y + ln.y2) / 2.0 - cy) <= 0.1
                and 2.0 <= abs(ln.x2 - ln.x) <= 3.8
                and 2.0 <= abs(ln.y2 - ln.y) <= 3.8
            ]
            assert len(crosses) == 2, (lid, cx, cy, crosses)
            slopes = {(ln.y2 - ln.y) / (ln.x2 - ln.x) > 0 for ln in crosses}
            assert slopes == {True, False}, (lid, cx, cy)


def test_estop_symbols_have_maintained_latch_notch_clear_of_head_and_contacts():
    cat = default_catalog()
    for lid in (
        "iec.operators.estop",
        "iec.operators.estop_2nc",
        "nema.operators.estop",
        "nema.operators.estop_2nc",
    ):
        dev = cat.get(lid)
        notches = [p for p in dev.primitives if p.type == "polyline" and len(p.points) == 3]
        assert len(notches) == 1, lid
        pts = notches[0].points
        assert pts[0][0] == pytest.approx(14.0) and pts[2][0] == pytest.approx(14.0), lid
        assert pts[1][0] > 16.0, lid
        mid_y = pts[1][1]
        assert 14.0 < mid_y < 23.0, (lid, mid_y)
        pawls = [
            p
            for p in dev.primitives
            if p.type == "line" and p.y == p.y2 == pytest.approx(mid_y) and max(p.x, p.x2) < 14.0
        ]
        assert len(pawls) == 1, lid
        if lid.startswith("iec."):
            detent = next(p for p in dev.primitives if p.type == "circle")
            assert detent.y + detent.r < min(pt[1] for pt in pts) - 0.5, (lid, detent, pts)

    for lid in (
        "iec.operators.estop_2nc_v",
        "nema.operators.estop_2nc_v",
        "iec.operators.estop_2nc_right",
        "nema.operators.estop_2nc_right",
    ):
        dev = cat.get(lid)
        notches = [p for p in dev.primitives if p.type == "polyline" and len(p.points) == 3]
        assert len(notches) == 1, lid
        pts = notches[0].points
        assert pts[0][1] == pytest.approx(pts[2][1]) and pts[1][1] < pts[0][1] - 1.5, lid
        mid_x = pts[1][0]
        assert 8.5 < mid_x < 13.5, (lid, mid_x)
        pawls = [
            p
            for p in dev.primitives
            if p.type == "line" and p.x == p.x2 == pytest.approx(mid_x) and min(p.y, p.y2) > pts[0][1]
        ]
        assert len(pawls) == 1, lid


def test_round2_audit_upgrades_contacts_alternating_selectors_disconnects_and_process_switches():
    cat = default_catalog()

    # IEC contacts upgraded off old tall double vertical bars.
    for lid in (
        "iec.contactors.aux_no",
        "iec.contactors.aux_nc",
        "iec.protection.ol_contact",
        "iec.operators.pb_no",
        "iec.operators.pb_nc",
        "iec.operators.pb_illum",
        "iec.operators.selector_no",
        "iec.operators.limit_no",
        "iec.operators.limit_nc",
    ):
        dev = cat.get(lid)
        pin_y = dev.pins[0].y
        tall_bars = [
            p
            for p in dev.primitives
            if p.type == "line"
            and p.x == p.x2
            and min(p.y, p.y2) < pin_y - 0.5
            and max(p.y, p.y2) > pin_y + 0.5
        ]
        assert tall_bars == [], (lid, tall_bars)

    # Alternating relays match standard coil conventions.
    iec_alt = cat.get("iec.relays.alternating")
    alt_rect = next(p for p in iec_alt.primitives if p.type == "rect")
    assert alt_rect.w > alt_rect.h
    assert any(p.type == "polyline" and len(p.points) == 4 for p in iec_alt.primitives)

    nema_alt = cat.get("nema.relays.alternating")
    assert any(p.type == "circle" for p in nema_alt.primitives)
    assert not any(p.type == "rect" for p in nema_alt.primitives)

    # 2P disconnects use dashed mechanical gang lines.
    for lid in ("iec.protection.disconnect_2p", "nema.protection.disconnect_2p"):
        dev = cat.get(lid)
        gang_y = 26.0 if lid.startswith("iec.") else 21.0
        dashes = [
            p for p in dev.primitives if p.type == "line" and p.y == p.y2 == pytest.approx(gang_y)
        ]
        assert len(dashes) >= 3, (lid, dashes)
        assert all(abs(d.x2 - d.x) <= 4.0 for d in dashes), (lid, dashes)

    # Selectors have stationary contact ticks (IEC) or contact circles (NEMA).
    for lid in ("iec.operators.selector_2pos", "iec.operators.selector_3pos"):
        dev = cat.get(lid)
        ticks = [p for p in dev.primitives if p.type == "line" and p.x == p.x2 and p.x >= 20.0]
        assert len(ticks) == 2, (lid, ticks)
    nema_sel3 = cat.get("nema.operators.selector_3pos")
    right_dots = [p for p in nema_sel3.primitives if p.type == "circle" and p.x >= 20.0]
    assert len(right_dots) == 2

    # IEC pressure switches use IEC 60617 [P] square actuator; foot switches use angled pedal; floats meet blades.
    for lid in ("iec.operators.pressure_no", "iec.operators.pressure_nc"):
        dev = cat.get(lid)
        assert any(p.type == "rect" for p in dev.primitives), lid
        assert not any(p.type == "circle" for p in dev.primitives), lid
        assert any(p.type == "text" and p.text == "P" for p in dev.primitives), lid

    for lid in ("iec.operators.foot_no", "iec.operators.foot_nc"):
        dev = cat.get(lid)
        assert not any(p.type == "polyline" for p in dev.primitives), lid
        pedals = [p for p in dev.primitives if p.type == "line" and p.y < 10.0 and p.x != p.x2 and p.y != p.y2]
        assert len(pedals) == 1, lid

    for lid, expected_bot in (("iec.operators.float_no", 16.4), ("iec.operators.float_nc", 18.4)):
        dev = cat.get(lid)
        stem = next(p for p in dev.primitives if p.type == "line" and p.x == p.x2 == 14.0)
        assert max(stem.y, stem.y2) == pytest.approx(expected_bot, abs=0.05), lid
