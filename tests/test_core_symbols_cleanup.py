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
