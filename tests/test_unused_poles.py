"""Unit tests for the shared unused-pole suppression helper."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from panelcad.api.session import Session
from panelcad.core.models import Component, PinDef, Sheet, Wire
from panelcad.library.catalog import default_catalog
from panelcad.render.label_avoid import clear_resolved_labels
from panelcad.render.sheet import pin_world
from panelcad.render.sheet_labels import pin_caption_boxes
from panelcad.render.svg import sheet_to_svg
from panelcad.render.unused_poles import (
    has_unused_poles_ok,
    is_suppressed_unused_power_pin,
)


@pytest.mark.parametrize(
    "raw_value",
    [True, 1, "1", "true", "TRUE", " True ", "yes", "YES", "y", "Y", "on", "ON"],
)
def test_has_unused_poles_ok_truthy_values(raw_value: object) -> None:
    comp = Component(
        id="M1",
        library_id="nema.contactors.ac3_9a",
        x=0.0,
        y=0.0,
        properties={"unused_poles_ok": raw_value},
    )
    assert has_unused_poles_ok(comp) is True


@pytest.mark.parametrize(
    "raw_value",
    [False, 0, "", "  ", "0", "false", "FALSE", "no", "n", "off", "OFF", None, "maybe"],
)
def test_has_unused_poles_ok_falsy_values(raw_value: object) -> None:
    comp = Component(
        id="M1",
        library_id="nema.contactors.ac3_9a",
        x=0.0,
        y=0.0,
        properties={"unused_poles_ok": raw_value},
    )
    assert has_unused_poles_ok(comp) is False


def test_has_unused_poles_ok_missing_property() -> None:
    comp = Component(id="M1", library_id="nema.contactors.ac3_9a", x=0.0, y=0.0)
    assert has_unused_poles_ok(comp) is False


def test_is_suppressed_unused_power_pin_cases() -> None:
    wired_ends = {"M1.L1", "M1.L2", "M1.T1", "M1.T2"}
    power_l1 = PinDef(id="L1", x=10, y=0, side="top", electrical="power")
    power_l3 = PinDef(id="L3", x=30, y=0, side="top", electrical="power")
    non_power_pins = [
        PinDef(id="A1", x=0, y=20, side="left", electrical="input"),
        PinDef(id="95", x=34, y=22, side="right", electrical="output"),
        PinDef(id="13", x=34, y=10, side="right", electrical="passive"),
        PinDef(id="14", x=34, y=30, side="right", electrical="unspecified"),
    ]

    # Component with unused_poles_ok suppresses unwired power pins only.
    cont_ok = Component(
        id="M1",
        library_id="nema.contactors.ac3_9a",
        x=0.0,
        y=0.0,
        properties={"unused_poles_ok": True},
    )
    assert is_suppressed_unused_power_pin(cont_ok, power_l3, wired_ends) is True
    # Wired power pin is NOT suppressed.
    assert is_suppressed_unused_power_pin(cont_ok, power_l1, wired_ends) is False
    # Unwired non-power pins are NOT suppressed.
    for pin in non_power_pins:
        assert is_suppressed_unused_power_pin(cont_ok, pin, wired_ends) is False

    # Breaker without unused_poles_ok keeps its unwired power pins.
    breaker = Component(
        id="CB1",
        library_id="nema.breakers.mcb_3p_32a",
        x=0.0,
        y=0.0,
    )
    pin_5 = PinDef(id="5", x=28, y=0, side="top", electrical="power")
    assert is_suppressed_unused_power_pin(breaker, pin_5, {"CB1.1", "CB1.3"}) is False


def test_breaker_without_unused_poles_ok_keeps_unwired_pin_captions() -> None:
    cat = default_catalog()
    sheet = Sheet(
        id="pwr",
        title="Power",
        kind="schematic",
        standard="NEMA/ANSI",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="M1", library_id="nema.contactors.ac3_9a", x=40.0, y=90.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="M1.L1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="M1.L2", number="L2"),
        ],
    )
    names = {name for name, _box in pin_caption_boxes(sheet, cat)}
    assert {"pin:CB1:1", "pin:CB1:3", "pin:CB1:5", "pin:CB1:2", "pin:CB1:4", "pin:CB1:6"} <= names


def test_single_phase_vfd_unused_poles_ok_suppresses_third_pole_everywhere() -> None:
    s = Session.create("1Ph VFD Unused Pole")
    s.set_title_block(standard="NEMA/ANSI")
    res = s.insert_circuit(kind="vfd", drive="gs20_0p5", branch="breaker", control="local")
    sheet = s.sheet(res["sheet"])
    cont_id = next(c["id"] for c in res["components"] if c["role"] == "contactor")
    cont = sheet.component(cont_id)
    cont_dev = s.catalog.get(cont.library_id)

    assert has_unused_poles_ok(cont) is True

    wired_ends = {w.frm for w in sheet.wires} | {w.to for w in sheet.wires}
    assert is_suppressed_unused_power_pin(cont, cont_dev.pin("L3"), wired_ends) is True
    assert is_suppressed_unused_power_pin(cont, cont_dev.pin("T3"), wired_ends) is True
    assert is_suppressed_unused_power_pin(cont, cont_dev.pin("L1"), wired_ends) is False
    assert is_suppressed_unused_power_pin(cont, cont_dev.pin("T1"), wired_ends) is False
    assert is_suppressed_unused_power_pin(cont, cont_dev.pin("A1"), wired_ends) is False

    # pin_caption_boxes omits unwired L3/T3 and keeps wired L1/L2/T1/T2 and non-power A1/A2.
    box_names = {name for name, _box in pin_caption_boxes(sheet, s.catalog, project=s.project)}
    assert f"pin:{cont_id}:L3" not in box_names
    assert f"pin:{cont_id}:T3" not in box_names
    for kept in ("L1", "L2", "T1", "T2", "A1", "A2"):
        assert f"pin:{cont_id}:{kept}" in box_names, (kept, box_names)

    # Rendered SVG omits L3/T3 text near the suppressed third pole.
    clear_resolved_labels()
    svg = sheet_to_svg(sheet, s.catalog, project=s.project)
    root = ET.fromstring(svg)
    texts = [
        (float(el.get("x") or 0.0), float(el.get("y") or 0.0), "".join(el.itertext()).strip())
        for el in root.iter()
        if el.tag.endswith("text") and "".join(el.itertext()).strip()
    ]
    for suppressed in ("L3", "T3"):
        wx, wy = pin_world(cont, cont_dev.pin(suppressed))
        near = [t for x, y, t in texts if t == suppressed and abs(x - wx) <= 5.0 and abs(y - wy) <= 5.0]
        assert near == [], (suppressed, near)
