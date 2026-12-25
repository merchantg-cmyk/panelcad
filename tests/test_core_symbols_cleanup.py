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


def test_resolve_symbol_base_lookups_not_hijacked_by_specialized_symbols():
    """All 7 generic tag/type lookups match origin/main; specialized symbols still resolve explicitly."""

    cat = default_catalog()
    cases = (
        ("K1", "nc", "IEC", "iec.contactors.aux_nc", 0.84),
        ("K1", "no", "IEC", "iec.contactors.aux_no", 0.84),
        ("Y1", "coil", "IEC", "iec.contactors.coil", 0.84),
        ("PB1", "nc", "NEMA/ANSI", "nema.operators.pb_nc", 0.84),
        ("M1", "no", "NEMA/ANSI", "nema.contactors.aux_no", 0.84),
        ("K1", "relay", "IEC", "iec.relays.k_4co_24vdc", None),
        ("H1", "", "IEC", "iec.operators.pilot_light", None),
    )
    for tag, type_text, std, expected_lib, expected_conf in cases:
        res = resolve_symbol(cat, tag=tag, type_text=type_text, standard=std)
        assert res["library_id"] == expected_lib, (tag, type_text, std, res)
        if expected_conf is not None:
            assert res["confidence"] == pytest.approx(expected_conf, abs=1e-6), (tag, type_text, std, res)

    # Specialized symbols remain resolvable by explicit name or exact library_id.
    explicit_name_cases = (
        ("Y1", "brake", "IEC", "iec.loads.brake_coil"),
        ("BRK1", "", "NEMA/ANSI", "nema.loads.brake_coil"),
        ("K1", "latching", "IEC", "iec.relays.latching"),
        ("PB1", "mushroom", "NEMA/ANSI", "nema.operators.pb_mushroom_maintained"),
        ("H1", "beacon", "IEC", "iec.operators.beacon"),
        ("M1", "1no", "NEMA/ANSI", "nema.contactors.contactor_2p_1no"),
        ("CR1", "changeover", "NEMA/ANSI", "nema.relays.contact_co"),
    )
    for tag, type_text, std, expected_lib in explicit_name_cases:
        res = resolve_symbol(cat, tag=tag, type_text=type_text, standard=std)
        assert res["library_id"] == expected_lib, (tag, type_text, std, res)

    for suffix in (
        "loads.brake_coil",
        "relays.latching",
        "operators.pb_mushroom_maintained",
        "operators.beacon",
        "contactors.contactor_2p_1no",
        "relays.contact_no",
        "relays.contact_nc",
        "relays.contact_co",
    ):
        for prefix, std in (("iec", "IEC"), ("nema", "NEMA/ANSI")):
            lid = f"{prefix}.{suffix}"
            res = resolve_symbol(cat, tag="X1", library_id=lid, standard=std)
            assert res["library_id"] == lid, (lid, res)


def test_relay_contacts_role_shared_tag_and_seal_in_erc():
    """relays.contact_no/nc/co have role 'contact', share coil tags cleanly, and participate in seal-in."""

    from panelcad.core.checks import run_checks
    from panelcad.core.electrical import contact_state, symbol_role
    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import print_sanity_findings

    cat = default_catalog()
    for prefix in ("iec", "nema"):
        assert symbol_role(cat.get(f"{prefix}.relays.contact_no")) == "contact"
        assert symbol_role(cat.get(f"{prefix}.relays.contact_nc")) == "contact"
        assert symbol_role(cat.get(f"{prefix}.relays.contact_co")) == "contact"
        assert contact_state(cat.get(f"{prefix}.relays.contact_no")) == "NO"
        assert contact_state(cat.get(f"{prefix}.relays.contact_nc")) == "NC"

    # Shared CR1 tag across coil (sheet s1) and NO contact (sheet s2) must not raise duplicate_device_tag.
    s1 = Sheet(
        id="s1",
        name="Control 1",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="PB1", library_id="nema.operators.pb_nc", x=40.0, y=40.0),
            Component(id="PB2", library_id="nema.operators.pb_no", x=100.0, y=40.0),
            Component(id="CR1", library_id="nema.relays.cr", x=220.0, y=40.0),
            Component(id="CR1-3", library_id="nema.relays.contact_no", x=100.0, y=90.0),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="PB1.1", number="101"),
            Wire(id="w2", frm="PB1.2", to="PB2.3", number="102"),
            Wire(id="w3", frm="PB2.4", to="CR1.A1", number="103"),
            Wire(id="w4", frm="CR1.A2", to="L2", number="104"),
            # Seal-in intentionally bypasses NC stop PB1 to verify print_sanity sees relays.contact_no.
            Wire(id="w5", frm="L1", to="CR1-3.3", number="101"),
            Wire(id="w6", frm="CR1-3.4", to="CR1.A1", number="103"),
        ],
    )
    s2 = Sheet(
        id="s2",
        name="Control 2",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CR1", library_id="nema.relays.contact_no", x=60.0, y=40.0),
            Component(id="PL1", library_id="nema.operators.pilot_light", x=180.0, y=40.0),
        ],
        wires=[
            Wire(id="w7", frm="L1", to="CR1.3", number="201"),
            Wire(id="w8", frm="CR1.4", to="PL1.X1", number="202"),
            Wire(id="w9", frm="PL1.X2", to="L2", number="203"),
        ],
    )
    proj = Project(name="RelayContactERC", sheets=[s1, s2])
    findings = run_checks(proj, cat)
    dup_tags = [f for f in findings if f.code == "duplicate_device_tag" and f.ref == "CR1"]
    assert dup_tags == [], dup_tags

    sanity = print_sanity_findings(proj, cat)
    seal_in_hits = [f for f in sanity if f.code == "seal_in_wiring" and "bypasses_stop" in f.target]
    assert seal_in_hits, sanity


def test_reversing_pair_erc_role_coils_poles_trace_and_description():
    """contactors.reversing_pair participates in role, coil/pole ERC, trace, and documents interlock scope."""

    from panelcad.core.checks import run_checks
    from panelcad.core.electrical import is_power_pole_device, symbol_role
    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import print_sanity_findings
    from panelcad.core.troubleshoot import build_graph

    cat = default_catalog()
    for lid in ("iec.contactors.reversing_pair", "nema.contactors.reversing_pair"):
        dev = cat.get(lid)
        assert symbol_role(dev) == "parent", lid
        assert is_power_pole_device(dev), lid
        desc = str((dev.properties or {}).get("description") or "").lower()
        assert "mechanical interlock" in desc and "electrical" in desc, (lid, desc)

    # Half-wired forward pole (F_L2 without F_T2) and open reverse coil (R_A1/R_A2) must both be flagged.
    sheet = Sheet(
        id="pwr",
        name="Power",
        kind="schematic",
        standard="IEC",
        components=[
            Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="K1", library_id="iec.contactors.reversing_pair", x=40.0, y=100.0),
            Component(id="M1", library_id="iec.loads.motor_3ph", x=40.0, y=200.0),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="K1.F_L1", number="L1"),
            Wire(id="w2", frm="Q1.4", to="K1.F_L2", number="L2"),
            Wire(id="w3", frm="Q1.6", to="K1.F_L3", number="L3"),
            Wire(id="w4", frm="K1.F_T1", to="M1.U1", number="U1"),
            # Intentionally omit K1.F_T2 -> M1.V1 and leave R_A1/R_A2 unwired.
            Wire(id="w5", frm="K1.F_T3", to="M1.W1", number="W1"),
            Wire(id="w6", frm="L+", to="K1.F_A1", number="101"),
            Wire(id="w7", frm="K1.F_A2", to="0V", number="0V"),
        ],
    )
    proj = Project(name="RevERC", sheets=[sheet])
    unwired = [f for f in run_checks(proj, cat) if f.code == "unwired_coil" and f.ref == "K1"]
    assert any("R_A1" in f.target and "R_A2" in f.target for f in unwired), unwired

    sanity = [f for f in print_sanity_findings(proj, cat) if f.code == "open_ended_device" and f.ref == "K1"]
    assert any("F_T2" in f.target for f in sanity), sanity

    graph = build_graph(proj, cat)
    power_edges = [e for e in graph.edges if e.ref == "K1" and e.domain == "power"]
    assert any({e.pin_a, e.pin_b} == {"F_L1", "F_T1"} for e in power_edges), power_edges


def test_contactor_4p_l4_t4_erc():
    """contactors.contactor_4p checks the 4th pole L4/T4 in _POWER_POLE_PINS and print_sanity."""

    from panelcad.core.electrical import _POWER_POLE_PINS, is_power_pole_device
    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import print_sanity_findings

    cat = default_catalog()
    assert {"L4", "T4"} <= _POWER_POLE_PINS
    assert is_power_pole_device(cat.get("iec.contactors.contactor_4p"))
    assert is_power_pole_device(cat.get("nema.contactors.contactor_4p"))

    sheet = Sheet(
        id="pwr",
        name="Power",
        kind="schematic",
        standard="IEC",
        components=[
            Component(id="K1", library_id="iec.contactors.contactor_4p", x=40.0, y=80.0),
            Component(id="X1", library_id="iec.terminals.x_2p5", x=140.0, y=80.0),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="K1.L1", number="L1"),
            Wire(id="w2", frm="L2", to="K1.L2", number="L2"),
            Wire(id="w3", frm="L3", to="K1.L3", number="L3"),
            Wire(id="w4", frm="N", to="K1.L4", number="N"),
            Wire(id="w5", frm="K1.T1", to="X1.A", number="T1"),
            Wire(id="w6", frm="K1.T2", to="X1.A", number="T2"),
            Wire(id="w7", frm="K1.T3", to="X1.A", number="T3"),
            # Intentionally omit K1.T4
        ],
    )
    proj = Project(name="C4P", sheets=[sheet])
    sanity = [f for f in print_sanity_findings(proj, cat) if f.code == "open_ended_device" and f.ref == "K1"]
    assert any(f.target == "T4" for f in sanity), sanity


def test_nema_overloads_erc_and_overload_1ph_pins():
    """nema.protection.overload_1ph uses 1/3 line and 2/4 load; both NEMA overloads trace & check poles."""

    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import print_sanity_findings
    from panelcad.core.troubleshoot import build_graph

    cat = default_catalog()
    ol1 = cat.get("nema.protection.overload_1ph")
    top_pins = sorted(p.id for p in ol1.pins if p.side == "top")
    bot_pins = sorted(p.id for p in ol1.pins if p.side == "bottom")
    assert top_pins == ["1", "3"]
    assert bot_pins == ["2", "4"]

    # Missing load pin "4" on overload_1ph and missing load pin "4" on 3-phase NEMA overload (1/2, 3/4, 5/6).
    sheet = Sheet(
        id="pwr",
        name="Power",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=60.0),
            Component(id="OL2", library_id="nema.protection.overload_1ph", x=120.0, y=60.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=40.0, y=150.0),
            Component(id="MTR2", library_id="nema.loads.motor_1ph", x=120.0, y=150.0),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="OL1.1", number="101"),
            Wire(id="w2", frm="L2", to="OL1.3", number="102"),
            Wire(id="w3", frm="L3", to="OL1.5", number="103"),
            Wire(id="w4", frm="OL1.2", to="MTR1.T1", number="104"),
            # Omit OL1.4
            Wire(id="w5", frm="OL1.6", to="MTR1.T3", number="106"),
            Wire(id="w6", frm="L1", to="OL2.1", number="201"),
            Wire(id="w7", frm="L2", to="OL2.3", number="202"),
            Wire(id="w8", frm="OL2.2", to="MTR2.T1", number="203"),
            # Omit OL2.4
        ],
    )
    proj = Project(name="NemaOL", sheets=[sheet])
    sanity = print_sanity_findings(proj, cat)
    assert any(f.code == "open_ended_device" and f.ref == "OL1" and f.target == "4" for f in sanity), sanity
    assert any(f.code == "open_ended_device" and f.ref == "OL2" and f.target == "4" for f in sanity), sanity

    graph = build_graph(proj, cat)
    ol1_edges = [e for e in graph.edges if e.ref == "OL1" and e.domain == "power"]
    assert any({e.pin_a, e.pin_b} == {"1", "2"} for e in ol1_edges), ol1_edges
    ol2_edges = [e for e in graph.edges if e.ref == "OL2" and e.domain == "power"]
    assert any({e.pin_a, e.pin_b} == {"1", "2"} for e in ol2_edges), ol2_edges


def test_brake_coil_accepts_motor_hookup_and_reports_brake_open_lead():
    """loads.brake_coil is not a control coil; motor T1/T2 hookup is allowed and open leads say brake coil."""

    from panelcad.api.session import Session
    from panelcad.core.checks import run_checks
    from panelcad.core.circuit import control_power_conflict, is_coil_control_pin
    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import print_sanity_findings

    cat = default_catalog()
    for lid in ("nema.loads.brake_coil", "iec.loads.brake_coil"):
        assert not is_coil_control_pin(lid, "A1"), lid
        assert not is_coil_control_pin(lid, "A2"), lid
    assert control_power_conflict("nema.loads.motor_3ph", "T1", "nema.loads.brake_coil", "A1") is None
    assert control_power_conflict("iec.loads.motor_3ph", "U1", "iec.loads.brake_coil", "A1") is None

    # End-to-end Session.wire must accept wiring motor T1/T2 to BRK1.A1/A2.
    sess = Session(
        Project(
            name="BrakeTest",
            sheets=[Sheet(id="pwr", name="Power", kind="schematic", standard="NEMA/ANSI")],
        ),
        catalog=cat,
    )
    sess.place("nema.loads.motor_3ph", ref="MTR1", x=60.0, y=120.0)
    sess.place("nema.loads.brake_coil", ref="BRK1", x=140.0, y=120.0)
    sess.wire("MTR1.T1", "BRK1.A1")
    sess.wire("MTR1.T2", "BRK1.A2")

    # Open brake coil lead reports a brake-specific warning (never "contactor coil") without double-reporting.
    sheet = Sheet(
        id="pwr",
        name="Power",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=60.0, y=120.0),
            Component(id="BRK1", library_id="nema.loads.brake_coil", x=140.0, y=120.0),
        ],
        wires=[Wire(id="w1", frm="MTR1.T1", to="BRK1.A1", number="101")],
    )
    proj = Project(name="BrakeOpen", sheets=[sheet])
    unwired = [f for f in run_checks(proj, cat) if f.code == "unwired_coil" and f.ref == "BRK1"]
    assert len(unwired) == 1, unwired
    assert "brake coil" in unwired[0].message.lower()
    assert "contactor coil" not in unwired[0].message.lower()
    assert unwired[0].target == "A2"

    open_ended = [f for f in print_sanity_findings(proj, cat) if f.code == "open_ended_device" and f.ref == "BRK1"]
    assert open_ended == [], open_ended


def test_nema_process_and_foot_switches_use_jic_hinged_blades_and_lower_actuators():
    """All 12 NEMA process/foot switches use JIC hinged blades and actuators below the blade."""

    cat = default_catalog()
    for base in ("float", "level", "pressure", "temperature", "flow", "foot"):
        for state, expected_pins in (("no", ("3", "4")), ("nc", ("1", "2"))):
            lid = f"nema.operators.{base}_{state}"
            dev = cat.get(lid)
            assert tuple(p.id for p in dev.pins) == expected_pins, lid
            assert [(p.x, p.y) for p in dev.pins] == [(0.0, 20.0), (28.0, 20.0)], lid
            blades = [p for p in dev.primitives if p.type == "line" and p.x != p.x2 and p.y != p.y2]
            assert blades, (lid, "expected JIC angled hinged blade")
            # No old flat bridging bar above or below contacts spanning x=5.5..22.5.
            flat_bars = [
                p
                for p in dev.primitives
                if p.type == "line" and p.y == p.y2 and abs(p.x2 - p.x) >= 14.0
            ]
            assert flat_bars == [], (lid, flat_bars)
            # Vertical stem hangs down below contact row (y > 20).
            stems = [
                p
                for p in dev.primitives
                if p.type == "line" and p.x == p.x2 == pytest.approx(14.0) and max(p.y, p.y2) > 23.0
            ]
            assert len(stems) == 1, (lid, stems)

    # Pressure switch diaphragm arc hangs downward (below y=24), distinct from E-stop mushroom dome.
    for lid in ("nema.operators.pressure_no", "nema.operators.pressure_nc"):
        dev = cat.get(lid)
        arcs = [p for p in dev.primitives if p.type == "arc"]
        assert len(arcs) == 1 and arcs[0].y > 24.0 and arcs[0].start == pytest.approx(180.0), (lid, arcs)


def test_nema_limit_switches_distinguish_all_four_jic_states():
    """NEMA limit_no, limit_nc, limit_no_held, and limit_nc_held are all geometrically distinct per JIC."""

    cat = default_catalog()
    blades = {}
    for suffix in ("limit_no", "limit_nc", "limit_no_held", "limit_nc_held"):
        lid = f"nema.operators.{suffix}"
        dev = cat.get(lid)
        cams = [p for p in dev.primitives if p.type == "polyline"]
        assert len(cams) == 1, lid
        cam_top_y = min(pt[1] for pt in cams[0].points)
        assert cam_top_y > 20.0, (lid, cam_top_y)
        blade = max(
            (p for p in dev.primitives if p.type == "line" and p.x != p.x2 and p.y != p.y2),
            key=lambda p: abs(p.x2 - p.x),
        )
        stems = [
            p
            for p in dev.primitives
            if p.type == "line" and p.x == p.x2 and max(p.y, p.y2) == pytest.approx(cam_top_y)
        ]
        assert len(stems) == 1, lid
        t = (stems[0].x - blade.x) / (blade.x2 - blade.x)
        assert 0.0 < t < 1.0, lid
        assert min(stems[0].y, stems[0].y2) == pytest.approx(blade.y + t * (blade.y2 - blade.y), abs=0.05), lid
        blades[suffix] = (round(blade.x, 2), round(blade.y, 2), round(blade.x2, 2), round(blade.y2, 2))

    # All 4 blade endpoints are distinct and match JIC open/closed positions around contact dot (18, 18, r=1.2).
    assert len(set(blades.values())) == 4, blades
    assert blades["limit_no"][3] > 20.5  # NO: open below right dot
    assert 18.8 <= blades["limit_no_held"][3] <= 19.6  # NO held closed: touches bottom of right dot
    assert 16.4 <= blades["limit_nc"][3] <= 17.2  # NC: touches top of right dot
    assert blades["limit_nc_held"][3] < 14.0  # NC held open: lifted above right dot


def test_buzzer_leads_connect_cleanly_to_body_vertices():
    """Both NEMA and IEC operators.buzzer connect leads cleanly to bell body vertices with no through-wire."""

    cat = default_catalog()
    for lid in ("nema.operators.buzzer", "iec.operators.buzzer"):
        dev = cat.get(lid)
        lines = [p for p in dev.primitives if p.type == "line"]
        # No through-wire spanning full width.
        assert not any(min(ln.x, ln.x2) <= 0.1 and max(ln.x, ln.x2) >= dev.schematic_width - 0.1 for ln in lines), lid
        arc = next(p for p in dev.primitives if p.type == "arc")
        arc_pts = arc_polyline(arc.x, arc.y, arc.r, arc.start, arc.sweep)
        body_pts = [arc_pts[0], arc_pts[-1]]
        for ln in lines:
            if not (min(ln.x, ln.x2) <= 0.1 or max(ln.x, ln.x2) >= dev.schematic_width - 0.1):
                body_pts.extend([(ln.x, ln.y), (ln.x2, ln.y2)])

        for pin in dev.pins:
            lead = next(
                ln
                for ln in lines
                if math.hypot(ln.x - pin.x, ln.y - pin.y) <= 0.05
                or math.hypot(ln.x2 - pin.x, ln.y2 - pin.y) <= 0.05
            )
            inner = (
                (lead.x2, lead.y2)
                if math.hypot(lead.x - pin.x, lead.y - pin.y) <= 0.05
                else (lead.x, lead.y)
            )
            min_gap = min(math.hypot(inner[0] - bx, inner[1] - by) for bx, by in body_pts)
            assert min_gap <= 0.05, (lid, pin.id, inner, min_gap)


def test_standard_map_and_safety_relay_nonblocking_cleanups():
    """All 29 new pairs + heater/brake roles are mapped; mushroom PB is distinct from E-stop; safety relay has no Cat 4 claim."""

    from panelcad.convert.standard_map import ENTRIES, ROLE_TAG_TABLE
    from panelcad.convert.table import counterpart

    cat = default_catalog()
    by_id = {entry["id"]: entry for entry in ENTRIES}
    for suffix in NEW_PAIRED_IDS:
        assert suffix in by_id, suffix
        assert counterpart(f"nema.{suffix}", "IEC") == f"iec.{suffix}", suffix
        assert counterpart(f"iec.{suffix}", "NEMA/ANSI") == f"nema.{suffix}", suffix

    assert "not an emergency stop" in str(by_id["operators.pb_mushroom_maintained"].get("note") or "").lower()
    roles = {row["role"]: row for row in ROLE_TAG_TABLE}
    assert "mushroom" not in roles["estop"]["role_tokens"]
    assert roles["heater"]["iec_prefix"] == "E" and roles["heater"]["nema_prefix"] == "HTR"
    assert roles["brake"]["iec_prefix"] == "Y" and roles["brake"]["nema_prefix"] == "BRK"

    iec_sr = cat.get("iec.relays.safety_24vdc")
    assert "category" not in (iec_sr.properties or {})
    assert "standard" not in (iec_sr.properties or {})


def _protection_rows(session) -> list[dict[str, str]]:
    return [row for row in session.design_checks() if row["check"] == "protection_over_downstream"]


def test_nec_protection_reversing_pair_motor_branch_exempt():
    """Fix A (i): breaker -> reversing_pair -> overload -> motor is recognized under NEC 240.4(G)."""

    from panelcad import Session

    motor_rev = Session.create("MotorBranchReversing")
    motor_rev.place(
        "nema.breakers.mcb_3p_32a",
        ref="CB1",
        x=20,
        y=20,
        properties={"In": "25A", "sized_by": "nec-430", "ocpd_max_a": 30},
    )
    motor_rev.place("nema.contactors.reversing_pair", ref="M1", x=20, y=90)
    motor_rev.place("nema.protection.overload", ref="OL1", x=20, y=180)
    motor_rev.place("nema.loads.motor_3ph", ref="MTR1", x=20, y=250)
    motor_wires = [
        motor_rev.wire("CB1.2", "M1.F_L1", net="L1"),
        motor_rev.wire("M1.F_T1", "OL1.1", net="F_T1"),
        motor_rev.wire("OL1.2", "MTR1.T1", net="U1"),
        motor_rev.wire("CB1.6", "M1.R_L1", net="L3"),
        motor_rev.wire("M1.R_T1", "OL1.5", net="R_T1"),
        motor_rev.wire("OL1.6", "MTR1.T3", net="W1"),
    ]
    for wire in motor_wires:
        wire.gauge = "14 AWG"
    assert _protection_rows(motor_rev) == []

    # Undersized tap past the reversing_pair is caught while motor-branch wires remain exempt.
    motor_rev.place("nema.terminals.feed_through", ref="TB_TAP", x=160, y=140)
    w_tap = motor_rev.wire("M1.F_T1", "TB_TAP.A", net="TAP_REV")
    w_tap.gauge = "18 AWG"
    tap_rows = _protection_rows(motor_rev)
    assert len(tap_rows) == 1, tap_rows
    assert tap_rows[0]["ref"] == "CB1"
    assert tap_rows[0]["target"] == w_tap.id


def test_nec_protection_undersized_wire_past_reversing_pair():
    """Fix A (i): an undersized wire past reversing_pair poles (forward and reverse) is caught."""

    from panelcad import Session

    for line_pin, load_pin in (("F_L1", "F_T1"), ("R_L2", "R_T2")):
        rev_branch = Session.create(f"NonMotorReversing-{line_pin}")
        rev_branch.place("nema.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, properties={"In": "20A"})
        rev_branch.place("nema.contactors.reversing_pair", ref="M1", x=20, y=90)
        rev_branch.place("nema.terminals.feed_through", ref="TB1-1", x=20, y=180)
        w_in = rev_branch.wire("CB1.2", f"M1.{line_pin}", net="LINE")
        w_out = rev_branch.wire(f"M1.{load_pin}", "TB1-1.A", net="LOAD")
        w_in.gauge = "12 AWG"
        w_out.gauge = "14 AWG"
        rows = _protection_rows(rev_branch)
        assert len(rows) == 1, (line_pin, load_pin, rows)
        assert rows[0]["ref"] == "CB1"
        assert rows[0]["target"] == w_out.id


def test_nec_protection_contactor_4p_t4_undersized_wire():
    """Fix A (ii): an undersized wire on contactor_4p T4 is caught for both NEMA and IEC."""

    from panelcad import Session

    for prefix in ("nema", "iec"):
        c4p = Session.create(f"Contactor4P-{prefix}")
        c4p.place(f"{prefix}.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, properties={"In": "20A"})
        c4p.place(f"{prefix}.contactors.contactor_4p", ref="K1", x=20, y=90)
        c4p.place("nema.terminals.feed_through", ref="TB4-1", x=20, y=180)
        w_in = c4p.wire("CB1.2", "K1.L4", net="L4")
        w_out = c4p.wire("K1.T4", "TB4-1.A", net="T4")
        w_in.gauge = "12 AWG"
        w_out.gauge = "14 AWG"
        rows = _protection_rows(c4p)
        assert len(rows) == 1, (prefix, rows)
        assert rows[0]["ref"] == "CB1"
        assert rows[0]["target"] == w_out.id


def test_nema_overload_pairs_scoped_in_print_sanity():
    """Fix B (print_sanity): T2-4 not bridged on contactor_2p_1no; nema.protection.overload traces 1-2/3-4/5-6."""

    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.print_sanity import _build_context, _pass_through_pairs, _pin_node, print_sanity_findings

    cat = default_catalog()
    dev_2p = cat.get("nema.contactors.contactor_2p_1no")
    dev_ol = cat.get("nema.protection.overload")

    comp_2p = Component(id="M1", library_id="nema.contactors.contactor_2p_1no", x=60.0, y=40.0)
    pairs_2p = {frozenset(pair) for pair in _pass_through_pairs(dev_2p, comp_2p)}
    assert frozenset(("T2", "4")) not in pairs_2p
    assert {frozenset(("L1", "T1")), frozenset(("L2", "T2")), frozenset(("3", "4"))} <= pairs_2p

    comp_ol = Component(id="OL1", library_id="nema.protection.overload", x=60.0, y=40.0)
    pairs_ol = {frozenset(pair) for pair in _pass_through_pairs(dev_ol, comp_ol)}
    assert {frozenset(("1", "2")), frozenset(("3", "4")), frozenset(("5", "6"))} <= pairs_ol

    # End-to-end: L1 -> M1.L2 (power pole) and M1.4 -> L2 (aux) must NOT falsely report rail_to_rail_short.
    s_2p_ctrl = Sheet(
        id="ctrl",
        name="Control",
        kind="schematic",
        standard="NEMA/ANSI",
        drawing_style="ladder",
        components=[
            Component(id="M1", library_id="nema.contactors.contactor_2p_1no", x=80.0, y=60.0),
            Component(id="PL1", library_id="nema.operators.pilot_light", x=180.0, y=60.0),
            Component(id="PL2", library_id="nema.operators.pilot_light", x=180.0, y=120.0),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="M1.L2", number="101"),
            Wire(id="w2", frm="M1.T2", to="PL1.X1", number="102"),
            Wire(id="w3", frm="PL1.X2", to="L2", number="103"),
            Wire(id="w4", frm="L1", to="PL2.X1", number="101"),
            Wire(id="w5", frm="PL2.X2", to="M1.3", number="104"),
            Wire(id="w6", frm="M1.4", to="L2", number="105"),
        ],
    )
    proj_2p_ctrl = Project(name="NoFalseShort2P", sheets=[s_2p_ctrl])
    ctx_2p = _build_context(s_2p_ctrl, proj_2p_ctrl, cat, {c.id: c for c in s_2p_ctrl.components})
    assert ctx_2p.has_rails
    assert _pin_node("M1", "4") not in ctx_2p.pin_adj.get(_pin_node("M1", "T2"), ())
    shorts_2p = [
        f
        for f in print_sanity_findings(proj_2p_ctrl, cat)
        if f.code == "rail_to_rail_short"
    ]
    assert shorts_2p == [], shorts_2p

    # End-to-end: nema.protection.overload traces 1-2, 3-4, and 5-6 in graph and pole checks.
    s_ol_full = Sheet(
        id="ol_pwr",
        name="OL Power",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="OL1", library_id="nema.protection.overload", x=80.0, y=60.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=80.0, y=160.0),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="OL1.1", number="101"),
            Wire(id="w2", frm="L2", to="OL1.3", number="102"),
            Wire(id="w3", frm="L3", to="OL1.5", number="103"),
            Wire(id="w4", frm="OL1.2", to="MTR1.T1", number="104"),
            Wire(id="w5", frm="OL1.4", to="MTR1.T2", number="105"),
            Wire(id="w6", frm="OL1.6", to="MTR1.T3", number="106"),
        ],
    )
    proj_ol_full = Project(name="OLFull", sheets=[s_ol_full])
    ctx_ol = _build_context(s_ol_full, proj_ol_full, cat, {c.id: c for c in s_ol_full.components})
    for line_pin, load_pin in (("1", "2"), ("3", "4"), ("5", "6")):
        assert _pin_node("OL1", load_pin) in ctx_ol.pin_adj.get(_pin_node("OL1", line_pin), ()), (
            line_pin,
            load_pin,
        )

    for omit_wire_id, expected_pin in (("w4", "2"), ("w5", "4"), ("w6", "6")):
        s_ol_open = Sheet(
            id="ol_open",
            name="OL Open",
            kind="schematic",
            standard="NEMA/ANSI",
            components=list(s_ol_full.components),
            wires=[w for w in s_ol_full.wires if w.id != omit_wire_id],
        )
        open_hits = [
            f
            for f in print_sanity_findings(Project(name="OLOpen", sheets=[s_ol_open]), cat)
            if f.code == "open_ended_device" and f.ref == "OL1" and f.target == expected_pin
        ]
        assert open_hits, (omit_wire_id, expected_pin)


def test_nema_overload_pairs_scoped_in_troubleshoot():
    """Fix B (troubleshoot): T2-4 not bridged on contactor_2p_1no; nema.protection.overload traces 1-2/3-4/5-6."""

    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.troubleshoot import build_graph

    cat = default_catalog()
    s_2p = Sheet(
        id="pwr2p",
        name="Power 2P",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="M1", library_id="nema.contactors.contactor_2p_1no", x=40.0, y=100.0),
            Component(id="TB1", library_id="nema.terminals.feed_through", x=40.0, y=180.0),
            Component(id="TB2", library_id="nema.terminals.feed_through", x=90.0, y=180.0),
            Component(id="TB3", library_id="nema.terminals.feed_through", x=150.0, y=100.0),
            Component(id="TB4", library_id="nema.terminals.feed_through", x=150.0, y=180.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="M1.L1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="M1.L2", number="L2"),
            Wire(id="w3", frm="M1.T1", to="TB1.A", number="T1"),
            Wire(id="w4", frm="M1.T2", to="TB2.A", number="T2"),
            Wire(id="w5", frm="TB3.A", to="M1.3", number="AUX3"),
            Wire(id="w6", frm="M1.4", to="TB4.A", number="AUX4"),
        ],
    )
    g_2p = build_graph(Project(name="Contactor2P", sheets=[s_2p]), cat)
    m1_edges = [e for e in g_2p.edges if e.ref == "M1"]
    assert not any({e.pin_a, e.pin_b} == {"T2", "4"} for e in m1_edges), m1_edges
    assert any({e.pin_a, e.pin_b} == {"L1", "T1"} and e.domain == "power" for e in m1_edges), m1_edges
    assert any({e.pin_a, e.pin_b} == {"L2", "T2"} and e.domain == "power" for e in m1_edges), m1_edges
    assert any({e.pin_a, e.pin_b} == {"3", "4"} and e.domain == "control" for e in m1_edges), m1_edges

    s_ol = Sheet(
        id="pwrol",
        name="Power OL",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=100.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=40.0, y=190.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="OL1.1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="OL1.3", number="L2"),
            Wire(id="w3", frm="CB1.6", to="OL1.5", number="L3"),
            Wire(id="w4", frm="OL1.2", to="MTR1.T1", number="T1"),
            Wire(id="w5", frm="OL1.4", to="MTR1.T2", number="T2"),
            Wire(id="w6", frm="OL1.6", to="MTR1.T3", number="T3"),
        ],
    )
    g_ol = build_graph(Project(name="NemaOLTrace", sheets=[s_ol]), cat)
    ol_power = {frozenset((e.pin_a, e.pin_b)) for e in g_ol.edges if e.ref == "OL1" and e.domain == "power"}
    assert ol_power == {frozenset(("1", "2")), frozenset(("3", "4")), frozenset(("5", "6"))}, ol_power


def test_nema_overload_pairs_scoped_in_phase_color():
    """Fix B (phase_color): T2-4 not bridged on contactor_2p_1no; nema.protection.overload traces 1-2/3-4/5-6."""

    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.phase_color import pin_phase_map, wire_phase_pens

    cat = default_catalog()
    s_2p = Sheet(
        id="pwr2p",
        name="Power 2P",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="M1", library_id="nema.contactors.contactor_2p_1no", x=40.0, y=100.0),
            Component(id="TB1", library_id="nema.terminals.feed_through", x=40.0, y=180.0),
            Component(id="TB2", library_id="nema.terminals.feed_through", x=90.0, y=180.0),
            Component(id="TB3", library_id="nema.terminals.feed_through", x=150.0, y=100.0),
            Component(id="TB4", library_id="nema.terminals.feed_through", x=150.0, y=180.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="M1.L1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="M1.L2", number="L2"),
            Wire(id="w3", frm="M1.T1", to="TB1.A", number="T1"),
            Wire(id="w4", frm="M1.T2", to="TB2.A", number="T2"),
            Wire(id="w5", frm="TB3.A", to="M1.3", number="AUX3"),
            Wire(id="w6", frm="M1.4", to="TB4.A", number="AUX4"),
        ],
    )
    proj_2p = Project(name="Contactor2PPhase", sheets=[s_2p])
    pins_2p = pin_phase_map(s_2p, cat)
    pens_2p = wire_phase_pens(proj_2p, s_2p, cat)
    assert pins_2p.get("M1.T1") == "L1"
    assert pins_2p.get("M1.T2") == "L2"
    assert "M1.4" not in pins_2p, pins_2p
    assert "M1.3" not in pins_2p, pins_2p
    assert "w6" not in pens_2p, pens_2p
    assert "w5" not in pens_2p, pens_2p

    s_ol = Sheet(
        id="pwrol",
        name="Power OL",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=100.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=40.0, y=190.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="OL1.1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="OL1.3", number="L2"),
            Wire(id="w3", frm="CB1.6", to="OL1.5", number="L3"),
            Wire(id="w4", frm="OL1.2", to="MTR1.T1", number="T1"),
            Wire(id="w5", frm="OL1.4", to="MTR1.T2", number="T2"),
            Wire(id="w6", frm="OL1.6", to="MTR1.T3", number="T3"),
        ],
    )
    proj_ol = Project(name="NemaOLPhase", sheets=[s_ol])
    pins_ol = pin_phase_map(s_ol, cat)
    pens_ol = wire_phase_pens(proj_ol, s_ol, cat)
    assert pins_ol.get("OL1.2") == "L1"
    assert pins_ol.get("OL1.4") == "L2"
    assert pins_ol.get("OL1.6") == "L3"
    assert pens_ol["w4"].phase == "L1"
    assert pens_ol["w5"].phase == "L2"
    assert pens_ol["w6"].phase == "L3"


def test_phase_color_winding_pairs_restricted_to_motors_only():
    """Fix C: neutral on contactor_4p L4/T4 never inherits L1; motor winding pairs still propagate on motors."""

    from panelcad.core.models import Project, Sheet, Wire
    from panelcad.core.phase_color import pin_phase_map, wire_phase_pens

    cat = default_catalog()

    # Contactor 4P (both IEC and NEMA): neutral on L4/T4 must stay neutral, not inherit L1 via T1-T4.
    for prefix, std, term_lib in (
        ("iec", "IEC", "iec.terminals.x_2p5"),
        ("nema", "NEMA/ANSI", "nema.terminals.feed_through"),
    ):
        sheet = Sheet(
            id=f"pwr4p_{prefix}",
            name="Power 4P",
            kind="schematic",
            standard=std,
            components=[
                Component(id="Q1", library_id=f"{prefix}.breakers.mcb_3p_32a", x=40.0, y=20.0),
                Component(id="K1", library_id=f"{prefix}.contactors.contactor_4p", x=40.0, y=100.0),
                Component(id="X_L1", library_id=term_lib, x=40.0, y=190.0),
                Component(id="X_N_IN", library_id=term_lib, x=150.0, y=20.0),
                Component(id="X_N_OUT", library_id=term_lib, x=150.0, y=190.0),
            ],
            wires=[
                Wire(id="w_l1", frm="Q1.2", to="K1.L1", number="L1"),
                Wire(id="w_l2", frm="Q1.4", to="K1.L2", number="L2"),
                Wire(id="w_l3", frm="Q1.6", to="K1.L3", number="L3"),
                Wire(id="w_t1", frm="K1.T1", to="X_L1.A", number="T1"),
                Wire(id="w_n_in", frm="X_N_IN.B", to="K1.L4", net="N", number="N1"),
                Wire(id="w_n_out", frm="K1.T4", to="X_N_OUT.A", net="N", number="N2"),
            ],
        )
        proj = Project(name=f"Contactor4PNeutral-{prefix}", sheets=[sheet])
        pins = pin_phase_map(sheet, cat)
        pens = wire_phase_pens(proj, sheet, cat)
        assert pins.get("K1.L1") == "L1", (prefix, pins)
        assert pins.get("K1.T1") == "L1", (prefix, pins)
        assert "K1.L4" not in pins, (prefix, pins)
        assert "K1.T4" not in pins, (prefix, pins)
        assert pens["w_n_in"].phase == "N", (prefix, pens["w_n_in"])
        assert pens["w_n_out"].phase == "N", (prefix, pens["w_n_out"])

    # Motor winding pairs still propagate on both NEMA (T1-T4/T2-T5/T3-T6) and IEC (U1-U2/V1-V2/W1-W2) 6-lead motors.
    s_nema_m6 = Sheet(
        id="nema_m6",
        name="NEMA 6-Lead",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph_6lead", x=40.0, y=110.0),
            Component(id="TB4", library_id="nema.terminals.feed_through", x=140.0, y=110.0),
            Component(id="TB5", library_id="nema.terminals.feed_through", x=140.0, y=140.0),
            Component(id="TB6", library_id="nema.terminals.feed_through", x=140.0, y=170.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="MTR1.T1"),
            Wire(id="w2", frm="CB1.4", to="MTR1.T2"),
            Wire(id="w3", frm="CB1.6", to="MTR1.T3"),
            Wire(id="w4", frm="MTR1.T4", to="TB4.A"),
            Wire(id="w5", frm="MTR1.T5", to="TB5.A"),
            Wire(id="w6", frm="MTR1.T6", to="TB6.A"),
        ],
    )
    proj_nema_m6 = Project(name="NemaM6", sheets=[s_nema_m6])
    pins_nema_m6 = pin_phase_map(s_nema_m6, cat)
    pens_nema_m6 = wire_phase_pens(proj_nema_m6, s_nema_m6, cat)
    assert pins_nema_m6.get("MTR1.T4") == "L1"
    assert pins_nema_m6.get("MTR1.T5") == "L2"
    assert pins_nema_m6.get("MTR1.T6") == "L3"
    assert pens_nema_m6["w4"].phase == "L1"
    assert pens_nema_m6["w5"].phase == "L2"
    assert pens_nema_m6["w6"].phase == "L3"

    s_iec_m6 = Sheet(
        id="iec_m6",
        name="IEC 6-Lead",
        kind="schematic",
        standard="IEC",
        components=[
            Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="M1", library_id="iec.loads.motor_3ph_6lead", x=40.0, y=110.0),
            Component(id="X1", library_id="iec.terminals.x_2p5", x=140.0, y=110.0),
            Component(id="X2", library_id="iec.terminals.x_2p5", x=140.0, y=140.0),
            Component(id="X3", library_id="iec.terminals.x_2p5", x=140.0, y=170.0),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="M1.U1"),
            Wire(id="w2", frm="Q1.4", to="M1.V1"),
            Wire(id="w3", frm="Q1.6", to="M1.W1"),
            Wire(id="w4", frm="M1.U2", to="X1.A"),
            Wire(id="w5", frm="M1.V2", to="X2.A"),
            Wire(id="w6", frm="M1.W2", to="X3.A"),
        ],
    )
    proj_iec_m6 = Project(name="IecM6", sheets=[s_iec_m6])
    pins_iec_m6 = pin_phase_map(s_iec_m6, cat)
    pens_iec_m6 = wire_phase_pens(proj_iec_m6, s_iec_m6, cat)
    assert pins_iec_m6.get("M1.U2") == "L1"
    assert pins_iec_m6.get("M1.V2") == "L2"
    assert pins_iec_m6.get("M1.W2") == "L3"
    assert pens_iec_m6["w4"].phase == "L1"
    assert pens_iec_m6["w5"].phase == "L2"
    assert pens_iec_m6["w6"].phase == "L3"



def test_resolve_symbol_timer_contacts_not_demoted_by_relay_contact_rule():
    """Timer contacts (timers.contact_*) keep main's generic timer lookups; relay contacts stay specialized."""

    cat = default_catalog()
    timer_cases = (
        ("KT1", "", "IEC", "iec.timers.contact_nctc"),
        ("KT1", "timer", "IEC", "iec.timers.contact_nctc"),
        ("K1", "timer", "NEMA/ANSI", "nema.timers.contact_nctc"),
        ("KT1", "timer", "NEMA/ANSI", "nema.timers.contact_nctc"),
    )
    for tag, type_text, std, expected_lib in timer_cases:
        res = resolve_symbol(cat, tag=tag, type_text=type_text, standard=std)
        assert res["library_id"] == expected_lib, (tag, type_text, std, res)
        assert not res["library_id"].endswith("timers.off_delay"), (tag, type_text, std, res)

    # Relay contacts stay out of generic lookups unless named, and resolve when named or by exact id.
    for prefix, std in (("iec", "IEC"), ("nema", "NEMA/ANSI")):
        for kind in ("contact_no", "contact_nc", "contact_co"):
            lid = f"{prefix}.relays.{kind}"
            res = resolve_symbol(cat, tag="X1", library_id=lid, standard=std)
            assert res["library_id"] == lid, (lid, res)
        res = resolve_symbol(cat, tag="CR1", type_text="relay contact nc", standard=std)
        assert res["library_id"] == f"{prefix}.relays.contact_nc", (prefix, res)
        res = resolve_symbol(cat, tag="CR1", type_text="changeover", standard=std)
        assert res["library_id"] == f"{prefix}.relays.contact_co", (prefix, res)
    res = resolve_symbol(cat, tag="K1", type_text="nc", standard="IEC")
    assert res["library_id"] == "iec.contactors.aux_nc", res
    res = resolve_symbol(cat, tag="K1", type_text="relay", standard="IEC")
    assert res["library_id"] == "iec.relays.k_4co_24vdc", res


def _seg_hits_box_exact(
    x1: float, y1: float, x2: float, y2: float, box: tuple[float, float, float, float]
) -> bool:
    bx0, by0, bx1, by1 = box
    if bx0 <= x1 <= bx1 and by0 <= y1 <= by1:
        return True
    if bx0 <= x2 <= bx1 and by0 <= y2 <= by1:
        return True

    def _ccw(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    def _on(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> bool:
        return (
            min(ax, bx) - 1e-9 <= px <= max(ax, bx) + 1e-9
            and min(ay, by) - 1e-9 <= py <= max(ay, by) + 1e-9
        )

    for ex1, ey1, ex2, ey2 in (
        (bx0, by0, bx1, by0),
        (bx1, by0, bx1, by1),
        (bx1, by1, bx0, by1),
        (bx0, by1, bx0, by0),
    ):
        if max(x1, x2) < min(ex1, ex2) or max(ex1, ex2) < min(x1, x2):
            continue
        if max(y1, y2) < min(ey1, ey2) or max(ey1, ey2) < min(y1, y2):
            continue
        d1 = _ccw(ex1, ey1, ex2, ey2, x1, y1)
        d2 = _ccw(ex1, ey1, ex2, ey2, x2, y2)
        d3 = _ccw(x1, y1, x2, y2, ex1, ey1)
        d4 = _ccw(x1, y1, x2, y2, ex2, ey2)
        if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
            (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
        ):
            return True
        if abs(d1) < 1e-9 and _on(x1, y1, ex1, ey1, ex2, ey2):
            return True
        if abs(d2) < 1e-9 and _on(x2, y2, ex1, ey1, ex2, ey2):
            return True
        if abs(d3) < 1e-9 and _on(ex1, ey1, x1, y1, x2, y2):
            return True
        if abs(d4) < 1e-9 and _on(ex2, ey2, x1, y1, x2, y2):
            return True
    return False


def test_power_symbol_pin_captions_clear_own_symbol_ink():
    """Pin captions on contactors, breakers, protection, drives, and loads must not slash own ink."""

    from panelcad.core.ink import pin_label_anchor, text_box
    from panelcad.core.pin_geometry import pin_side_world, pin_world
    from panelcad.core.pins import pin_already_drawn, pin_caption, shadowed_terminal_texts

    cat = default_catalog()
    families = ("contactors.", "breakers.", "protection.", "drives.", "loads.", "relays.", "operators.", "sensors.")
    hits: list[tuple[str, str, str]] = []
    for lid, dev in sorted(cat.devices.items()):
        if not any(f".{fam}" in lid for fam in families):
            continue
        comp = Component(id="D1", library_id=lid, x=0.0, y=0.0)
        shadowed = shadowed_terminal_texts(dev, comp)
        segs: list[tuple[str, float, float, float, float]] = []
        for prim in dev.primitives or []:
            if prim.type == "line":
                segs.append(("line", prim.x, prim.y, prim.x2, prim.y2))
            elif prim.type == "rect":
                rx, ry, rw, rh = prim.x, prim.y, prim.w, prim.h
                segs.extend(
                    [
                        ("rect", rx, ry, rx + rw, ry),
                        ("rect", rx + rw, ry, rx + rw, ry + rh),
                        ("rect", rx + rw, ry + rh, rx, ry + rh),
                        ("rect", rx, ry + rh, rx, ry),
                    ]
                )
            elif prim.type == "polyline":
                for a, b in zip(prim.points, prim.points[1:]):
                    segs.append(("poly", a[0], a[1], b[0], b[1]))
            elif prim.type == "arc":
                pts = arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep)
                for a, b in zip(pts, pts[1:]):
                    segs.append(("arc", a[0], a[1], b[0], b[1]))
            elif prim.type == "circle":
                pts = arc_polyline(prim.x, prim.y, prim.r, 0.0, 360.0)
                for a, b in zip(pts, pts[1:]):
                    segs.append(("circle", a[0], a[1], b[0], b[1]))
        for pin in dev.pins:
            cap = pin_caption(pin, comp)
            if not cap or pin_already_drawn(dev, pin, cap, shadowed=shadowed):
                continue
            wx, wy = pin_world(comp, pin)
            side = pin_side_world(comp, pin)
            tx, ty, align = pin_label_anchor(wx, wy, side, ladder=False, column=False, caption=cap, tuck=False)
            box = text_box(tx, ty, cap, 1.9, align)
            if box is None:
                continue
            for pkind, x1, y1, x2, y2 in segs:
                if pkind == "line":
                    if math.hypot(x1 - wx, y1 - wy) < 0.2 or math.hypot(x2 - wx, y2 - wy) < 0.2:
                        if abs(x1 - x2) < 0.1 or abs(y1 - y2) < 0.1:
                            continue
                if _seg_hits_box_exact(x1, y1, x2, y2, box):
                    hits.append((lid, pin.id, f"{pkind}({x1:.1f},{y1:.1f}->{x2:.1f},{y2:.1f})"))
                    break
    assert hits == [], hits

    # Explicit skirt-wire and exterior checks for ac3_9a pin 14 and reversing_pair coils.
    ac3 = cat.get("iec.contactors.ac3_9a")
    p14 = ac3.pin("14")
    tx, ty, align = pin_label_anchor(p14.x, p14.y, "right", caption="14")
    b14 = text_box(tx, ty, "14", 1.9, align)
    assert b14 is not None
    assert b14[2] <= p14.x, f"pin 14 must stay inside x <= {p14.x} to clear vertical skirt wires: {b14}"
    assert b14[1] > p14.y + 0.7, f"pin 14 must sit below its lead/dot, clear of NO blade: {b14}"

    for lid in ("iec.contactors.reversing_pair", "nema.contactors.reversing_pair"):
        rev = cat.get(lid)
        for pid in ("F_A1", "F_A2"):
            pin = rev.pin(pid)
            tx, ty, align = pin_label_anchor(pin.x, pin.y, "left", caption=pid)
            box = text_box(tx, ty, pid, 1.9, align)
            assert box is not None and box[2] < pin.x, (lid, pid, box)
        for pid in ("R_A1", "R_A2"):
            pin = rev.pin(pid)
            tx, ty, align = pin_label_anchor(pin.x, pin.y, "right", caption=pid)
            box = text_box(tx, ty, pid, 1.9, align)
            assert box is not None and box[0] > pin.x, (lid, pid, box)

