"""Regression tests for 2-pole MCB symbols and dual-channel/reset safety relay pins."""

from __future__ import annotations

import os

import pytest

from panelcad import Session
from panelcad.convert.netlist import same_netlist, sheet_edges
from panelcad.core.models import Component
from panelcad.core.pin_ink import pin_gap
from panelcad.library.catalog import default_catalog
from panelcad.render.svg import sheet_to_svg


def _slanted_blades(device):
    return [
        p
        for p in device.primitives
        if p.type == "line" and abs(p.x - p.x2) >= 2.0 and abs(p.y - p.y2) >= 4.0
    ]


def test_mcb_2p_iec_and_nema_exist_with_expected_pins_footprint_and_catalog_search() -> None:
    cat = default_catalog()

    # IEC 2-pole MCB
    iec = cat.get("iec.breakers.mcb_2p")
    assert iec.standard == "IEC"
    assert iec.category == "protection.breaker"
    assert iec.ref_prefix == "Q"
    assert {p.id for p in iec.pins} == {"1", "2", "3", "4"}
    assert iec.pin("1").side == "top"
    assert iec.pin("3").side == "top"
    assert iec.pin("2").side == "bottom"
    assert iec.pin("4").side == "bottom"
    assert iec.panel.width_mm == pytest.approx(36.0, abs=1.0)
    assert iec.panel.din_rail is True
    assert iec.properties.get("poles") == 2
    assert len(_slanted_blades(iec)) == 2
    # Mechanical link bar joins the two blade tips without crossing vertical poles.
    assert any(
        p.type == "line" and p.y == p.y2 and abs(p.x - p.x2) >= 8.0 for p in iec.primitives
    )

    # NEMA 2-pole MCB
    nema = cat.get("nema.breakers.mcb_2p")
    assert nema.standard == "NEMA/ANSI"
    assert nema.category == "protection.breaker"
    assert nema.ref_prefix == "CB"
    assert {p.id for p in nema.pins} == {"1", "2", "3", "4"}
    for pid in ("1", "2", "3", "4"):
        assert (nema.pin(pid).x, nema.pin(pid).y, nema.pin(pid).side) == (
            iec.pin(pid).x,
            iec.pin(pid).y,
            iec.pin(pid).side,
        )
    assert nema.panel.width_mm == pytest.approx(36.0, abs=1.0)
    assert nema.panel.din_rail is True
    assert nema.properties.get("poles") == 2
    cb_arcs = [p for p in nema.primitives if p.type == "arc" and p.r >= 2.5 and abs(p.sweep) == 180]
    assert len(cb_arcs) == 2
    assert any(
        p.type == "line" and p.y == p.y2 and abs(p.x - p.x2) >= 8.0 for p in nema.primitives
    )

    # Existing 1-pole MCB stays unchanged.
    mcb1 = cat.get("iec.breakers.mcb_1p_16a")
    assert {p.id for p in mcb1.pins} == {"1", "2"}
    assert mcb1.panel.width_mm == pytest.approx(18.0, abs=0.1)

    # Catalog search exposes both 2-pole MCBs.
    mcb_hits = {d.library_id for d in cat.search("mcb")}
    two_p_hits = {d.library_id for d in cat.search("2p")}
    assert "iec.breakers.mcb_2p" in mcb_hits
    assert "nema.breakers.mcb_2p" in mcb_hits
    assert "iec.breakers.mcb_2p" in two_p_hits
    assert "nema.breakers.mcb_2p" in two_p_hits

    # LibraryDock shows both under Breakers.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from panelcad.gui.docks import LibraryDock

    _app = QApplication.instance() or QApplication([])
    dock = LibraryDock(cat)
    found_ids: set[str] = set()
    for i in range(dock.tree.topLevelItemCount()):
        parent = dock.tree.topLevelItem(i)
        if parent.text(0) == "Breakers":
            for j in range(parent.childCount()):
                found_ids.add(str(parent.child(j).data(0, 0x0100)))  # Qt.ItemDataRole.UserRole
    assert "iec.breakers.mcb_2p" in found_ids
    assert "nema.breakers.mcb_2p" in found_ids


def test_mcb_2p_iec_nema_conversion_roundtrip(tmp_path) -> None:
    s = Session.create("MCB 2P roundtrip")
    s.set_title_block(standard="IEC")
    s.place("iec.breakers.mcb_2p", ref="Q1", x=60.0, y=40.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X1", x=60.0, y=120.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X2", x=100.0, y=120.0, snap=False)
    s.wire("Q1.2", "X1.A", number="101")
    s.wire("Q1.4", "X2.A", number="102")
    before = sheet_edges(s.project)

    mid = s.convert_standard(
        "nema",
        out=tmp_path / "mcb2p-nema.pcad.yaml",
        workspace=tmp_path / "mcb2p-nema.convert.json",
    )
    assert same_netlist(
        before,
        sheet_edges(s.project),
        tag_map=mid["tag_map"],
        pin_rewrites=mid["pin_rewrites"],
        rail_map=mid["rail_map"],
    )
    assert any(c.library_id == "nema.breakers.mcb_2p" for c in s.sheet().components)

    s.convert_standard(
        "iec",
        out=tmp_path / "mcb2p-iec.pcad.yaml",
        workspace=tmp_path / "mcb2p-iec.convert.json",
    )
    assert sheet_edges(s.project) == before
    assert any(c.library_id == "iec.breakers.mcb_2p" for c in s.sheet().components)


def test_safety_relay_has_dual_channel_and_reset_pins_preserving_existing() -> None:
    cat = default_catalog()
    existing_coords = {
        "A1": (0.0, 16.0, "left"),
        "A2": (0.0, 28.0, "left"),
        "S11": (0.0, 40.0, "left"),
        "S12": (0.0, 48.0, "left"),
        "13": (50.0, 16.0, "right"),
        "14": (50.0, 24.0, "right"),
        "23": (50.0, 32.0, "right"),
        "24": (50.0, 40.0, "right"),
    }
    for lib_id in ("iec.relays.safety_24vdc", "nema.relays.safety_24vdc"):
        dev = cat.get(lib_id)
        for pid, (px, py, side) in existing_coords.items():
            pin = dev.pin(pid)
            assert (pin.x, pin.y, pin.side) == (px, py, side), (lib_id, pid, pin)
        for pid, side in (("S21", "left"), ("S22", "left"), ("S33", "right"), ("S34", "right")):
            pin = dev.pin(pid)
            assert pin.side == side, (lib_id, pid)
            assert pin.electrical == "input", (lib_id, pid)
            comp = Component(id="KS1", library_id=lib_id, x=100.0, y=50.0)
            assert pin_gap(dev, comp, pin) <= 0.1, (lib_id, pid, pin_gap(dev, comp, pin))

    # Existing 1-channel wiring stays valid with no open_ended_device or wire_end_off_pin warnings.
    legacy = Session.create("Legacy 1-ch safety")
    legacy.place("iec.relays.safety_24vdc", ref="KS1", x=120.0, y=40.0, snap=False)
    legacy.place("iec.terminals.feed_through", ref="X1", x=40.0, y=46.0, snap=False)
    legacy.place("iec.terminals.feed_through", ref="X2", x=40.0, y=68.0, snap=False)
    legacy.place("iec.operators.estop", ref="ES1", x=60.0, y=60.0, snap=False)
    legacy.place("iec.contactors.coil", ref="K1", x=220.0, y=42.0, snap=False)
    legacy.wire("X1.B", "KS1.A1", number="24V")
    legacy.wire("X2.B", "KS1.A2", number="0V")
    legacy.wire("X1.B", "KS1.S11", number="24V")
    legacy.wire("ES1.12", "KS1.S12", number="201")
    legacy.wire("KS1.13", "K1.A1", number="202")
    legacy.wire("K1.A2", "X2.B", number="0V")
    legacy.wire("KS1.14", "X1.B", number="24V")
    legacy.wire("KS1.23", "X1.B", number="24V")
    legacy.wire("KS1.24", "X2.B", number="0V")
    assert legacy.validate() == []
    legacy_checks = legacy.design_checks()
    assert not any(r["check"] == "wire_end_off_pin" and "KS1" in r["message"] for r in legacy_checks)
    assert not any(r["check"] == "open_ended_device" and r["ref"] == "KS1" for r in legacy_checks)

    # New 2-channel + manual reset wiring routes cleanly and labels appear in SVG.
    dual = Session.create("Dual-ch safety")
    dual.place("iec.relays.safety_24vdc", ref="KS1", x=140.0, y=40.0, snap=False)
    dual.place("iec.operators.estop_2nc", ref="ES1", x=50.0, y=50.0, snap=False)
    dual.place("iec.operators.pb_no", ref="S1", x=240.0, y=85.0, snap=False)
    dual.place("iec.contactors.coil", ref="K1", x=240.0, y=40.0, snap=False)
    dual.wire("ES1.12", "KS1.S12", number="201")
    dual.wire("ES1.22", "KS1.S22", number="202")
    dual.wire("KS1.S33", "S1.13", number="203")
    dual.wire("S1.14", "KS1.S34", number="204")
    dual.wire("KS1.13", "K1.A1", number="205")
    assert dual.validate() == []

    svg = sheet_to_svg(dual.sheet(), dual.catalog, project=dual.project)
    for token in ("S21", "S22", "S33", "S34", "RST"):
        assert token in svg, f"expected {token!r} in rendered SVG"
