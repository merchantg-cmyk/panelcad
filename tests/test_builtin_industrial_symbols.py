"""Tests for generic built-in IEC/NEMA industrial symbols and standard conversion."""

from __future__ import annotations

from pathlib import Path

from panelcad.api.session import Session
from panelcad.convert.table import counterpart
from panelcad.core.models import Component
from panelcad.core.pin_ink import pin_gap
from panelcad.library.catalog import default_catalog
from panelcad.render.svg import sheet_to_svg

NEW_PAIRS = [
    ("iec.protection.disconnect_2p", "nema.protection.disconnect_2p"),
    ("iec.contactors.contactor_2p", "nema.contactors.contactor_2p"),
    ("iec.operators.estop_2nc_v", "nema.operators.estop_2nc_v"),
    ("iec.operators.estop_2nc_right", "nema.operators.estop_2nc_right"),
    ("iec.plc.motion_controller", "nema.plc.motion_controller"),
    ("iec.drives.servo_drive", "nema.drives.servo_drive"),
    ("iec.plc.io_block_8dio", "nema.plc.io_block_8dio"),
]

EXISTING_PAIRS = [
    ("iec.breakers.mcb_2p", "nema.breakers.mcb_2p"),
    ("iec.relays.safety_24vdc", "nema.relays.safety_24vdc"),
    ("iec.operators.estop_2nc", "nema.operators.estop_2nc"),
]


def test_builtin_industrial_pairs_exist_have_zero_pin_gap_and_map_both_ways():
    cat = default_catalog()
    for iec_id, nema_id in NEW_PAIRS + EXISTING_PAIRS:
        iec = cat.get(iec_id)
        nema = cat.get(nema_id)
        assert counterpart(iec_id, "nema") == nema_id
        assert counterpart(nema_id, "iec") == iec_id
        for dev in (iec, nema):
            comp = Component(id="T1", library_id=dev.library_id, x=50.0, y=50.0)
            for pin in dev.pins:
                assert pin_gap(dev, comp, pin) == 0.0, f"{dev.library_id}.{pin.id} has ink gap"


def test_new_symbols_render_to_svg_and_roundtrip_standard_conversion(tmp_path: Path):
    s = Session.create("IndustrialSymbols")
    s.set_title_block(standard="IEC")
    sheet = s.sheet()
    s.place("iec.protection.disconnect_2p", ref="Q1", x=30.0, y=30.0, snap=False)
    s.place("iec.contactors.contactor_2p", ref="K1", x=30.0, y=100.0, snap=False)
    s.place("iec.breakers.mcb_2p", ref="Q2", x=90.0, y=30.0, snap=False)
    s.place("iec.operators.estop_2nc_v", ref="SF1", x=90.0, y=100.0, snap=False)
    s.place("iec.operators.estop_2nc_right", ref="SF2", x=150.0, y=30.0, snap=False)
    s.place("iec.relays.safety_24vdc", ref="KS1", x=210.0, y=30.0, snap=False)
    s.place("iec.plc.motion_controller", ref="A1", x=30.0, y=170.0, snap=False)
    s.place("iec.drives.servo_drive", ref="U1", x=160.0, y=170.0, snap=False)
    s.place("iec.plc.io_block_8dio", ref="A2", x=260.0, y=140.0, snap=False)

    s.wire("Q1.2", "K1.L1", number="L11")
    s.wire("Q1.4", "K1.L2", number="L21")
    s.wire("K1.T1", "Q2.1", number="L12")
    s.wire("K1.T2", "Q2.3", number="L22")
    s.wire("Q2.2", "U1.L1", number="L13")
    s.wire("Q2.4", "U1.L2", number="L23")
    s.wire("A1.M1_STEP", "U1.STEP", number="S1")
    s.wire("A1.M1_DIR", "U1.DIR", number="S2")

    svg = sheet_to_svg(sheet, s.catalog, project=s.project)
    assert "SERVO" in svg
    assert "MOTION" in svg
    assert "I/O BLOCK" in svg

    mid = s.convert_standard(
        "nema",
        out=tmp_path / "nema.pcad.yaml",
        workspace=tmp_path / "nema.convert.json",
    )
    assert s.project.title_block.standard == "NEMA/ANSI"
    assert not [row for row in mid.get("unmapped", []) if row.get("flag") == "unmapped_symbol"]
    lids = {c.library_id for c in s.sheet().components}
    for _iec_id, nema_id in NEW_PAIRS:
        assert nema_id in lids

    svg_nema = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
    assert "SERVO" in svg_nema

    back = s.convert_standard(
        "iec",
        out=tmp_path / "iec_back.pcad.yaml",
        workspace=tmp_path / "iec_back.convert.json",
    )
    assert s.project.title_block.standard == "IEC"
    assert not [row for row in back.get("unmapped", []) if row.get("flag") == "unmapped_symbol"]
    lids_back = {c.library_id for c in s.sheet().components}
    for iec_id, _nema_id in NEW_PAIRS:
        assert iec_id in lids_back
