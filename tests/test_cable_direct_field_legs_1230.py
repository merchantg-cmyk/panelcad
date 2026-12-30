"""Regression tests for direct field-to-panel-device cable legs alongside terminal blocks."""

from __future__ import annotations

from pathlib import Path

from panelcad import Session
from panelcad.core.cables import FIELD_CUT_BACK, SPARE_END, schedule_row, termination_rows
from panelcad.core.checks import run_checks

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_03 = REPO_ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"


def _place_terminal(
    session: Session,
    ref: str,
    y: float,
    *,
    strip: str,
    terminal: str,
    sheet_id: str | None = None,
) -> None:
    library = "iec.terminals.pe_4" if terminal.upper() in {"G", "PE"} else "iec.terminals.x_2p5"
    session.place(
        library,
        ref=ref,
        x=120,
        y=y,
        sheet_id=sheet_id,
        properties={"strip": strip, "terminal": terminal},
        snap=False,
    )


def _assert_unique_wire_assignments(session: Session) -> None:
    seen: set[tuple[str, str]] = set()
    for cable in session.project.cables:
        for land in cable.assignments:
            if not land.wire_id:
                continue
            key = (land.sheet, land.wire_id)
            assert key not in seen, f"duplicate cable assignment for wire {key} on {cable.tag}"
            seen.add(key)


def test_example_03_iec_includes_direct_pt1_signal_leg() -> None:
    session = Session.open(EX_03)
    result = session.propose_cables()
    assert result["count"] == 1
    assert len(session.project.cables) == 1

    cable = session.project.cables[0]
    assert cable.tag == "-W1"
    assert cable.to_device == "PT1"
    assert cable.to_kind == "instrument"
    assert cable.from_strip == "X3"
    assert cable.from_device == ""
    assert cable.from_terminals == ["X3-1", "CR1.A1"]
    assert cable.cable_type == "2PR shielded instrument"
    assert cable.conductors == 4
    assert cable.pairs == 2
    assert cable.shield is True
    assert cable.drain is True
    assert cable.shield_bond == "panel"

    lands = {item.id: item for item in cable.assignments}
    assert set(lands) == {"1A", "1B", "2A", "2B", "SH"}

    pair1 = [lands["1A"], lands["1B"]]
    assert all(not item.spare for item in pair1)
    assert {(item.panel_terminal, item.field_terminal, item.wire_number, item.wire_id) for item in pair1} == {
        ("X3-1", "PT1.PLUS", "201", "w52"),
        ("CR1.A1", "PT1.SIG", "210", "w53"),
    }
    assert lands["1A"].panel_terminal == "X3-1"
    assert lands["1A"].field_terminal == "PT1.PLUS"
    assert lands["1B"].panel_terminal == "CR1.A1"
    assert lands["1B"].field_terminal == "PT1.SIG"

    for spare_id in ("2A", "2B"):
        assert lands[spare_id].spare is True
        assert lands[spare_id].panel_terminal == SPARE_END
        assert lands[spare_id].field_terminal == SPARE_END
        assert lands[spare_id].wire_id == ""

    assert lands["SH"].shield is True
    assert lands["SH"].panel_terminal == "panel chassis ground"
    assert lands["SH"].field_terminal == FIELD_CUT_BACK

    control_wires = {w.id: w for w in session.sheet("control").wires}
    assert control_wires["w52"].cable == "-W1"
    assert control_wires["w53"].cable == "-W1"
    assert schedule_row(cable)["count"] == "2"
    assert schedule_row(cable)["wire_numbers"] == "201,210"

    term_rows = {row["conductor"]: row for row in termination_rows(session.project)}
    assert term_rows["1A"]["panel_terminal"] == "X3-1"
    assert term_rows["1A"]["field_terminal"] == "PT1.PLUS"
    assert term_rows["1A"]["wire_number"] == "201"
    assert term_rows["1B"]["panel_terminal"] == "CR1.A1"
    assert term_rows["1B"]["field_terminal"] == "PT1.SIG"
    assert term_rows["1B"]["wire_number"] == "210"
    assert term_rows["2A"]["spare"] == "yes"
    assert term_rows["2B"]["spare"] == "yes"

    _assert_unique_wire_assignments(session)
    shield_findings = {
        f.check
        for f in run_checks(session.project, session.catalog)
        if f.check in {"shield_ungrounded", "instrument_shield_both_ends"}
    }
    assert shield_findings == set()

    # Remapping the cable preserves both the strip leg and the direct device leg.
    session.remap_cable("-W1")
    remapped = {item.id: item for item in session.project.cables[0].assignments}
    assert (remapped["1A"].panel_terminal, remapped["1A"].field_terminal, remapped["1A"].wire_number) == (
        "X3-1",
        "PT1.PLUS",
        "201",
    )
    assert (remapped["1B"].panel_terminal, remapped["1B"].field_terminal, remapped["1B"].wire_number) == (
        "CR1.A1",
        "PT1.SIG",
        "210",
    )
    assert remapped["2A"].spare is True and remapped["2B"].spare is True


def test_example_03_nema_includes_direct_pt1_signal_leg(tmp_path: Path) -> None:
    session = Session.open(EX_03)
    session.convert_standard("NEMA", out=tmp_path / "03_nema.pcad.yaml")
    result = session.propose_cables()
    assert result["count"] == 1
    assert len(session.project.cables) == 1

    cable = session.project.cables[0]
    assert cable.tag == "W101"
    assert cable.to_device == "PT1"
    assert cable.to_kind == "instrument"
    assert cable.from_strip == "TB4"
    assert cable.from_device == ""
    assert cable.from_terminals == ["TB4-1", "CR1.A1"]
    assert cable.cable_type == "2PR shielded instrument"
    assert cable.conductors == 4
    assert cable.pairs == 2
    assert cable.length_unit == "ft"

    lands = {item.id: item for item in cable.assignments}
    assert (lands["1A"].panel_terminal, lands["1A"].field_terminal, lands["1A"].wire_number, lands["1A"].wire_id) == (
        "TB4-1",
        "PT1.PLUS",
        "201",
        "w52",
    )
    assert (lands["1B"].panel_terminal, lands["1B"].field_terminal, lands["1B"].wire_number, lands["1B"].wire_id) == (
        "CR1.A1",
        "PT1.SIG",
        "210",
        "w53",
    )
    assert lands["1A"].spare is False and lands["1B"].spare is False
    assert lands["2A"].spare is True and lands["2B"].spare is True
    _assert_unique_wire_assignments(session)

    # Proposing in IEC first and converting to NEMA preserves both legs and remaps the strip end.
    proposed_first = Session.open(EX_03)
    proposed_first.propose_cables()
    proposed_first.convert_standard("NEMA", out=tmp_path / "03_proposed_then_nema.pcad.yaml")
    converted = proposed_first.project.cables[0]
    assert converted.from_strip == "TB4"
    assert converted.from_terminals == ["TB4-1", "CR1.A1"]
    conv_lands = {item.id: item for item in converted.assignments}
    assert (conv_lands["1A"].panel_terminal, conv_lands["1A"].field_terminal) == ("TB4-1", "PT1.PLUS")
    assert (conv_lands["1B"].panel_terminal, conv_lands["1B"].field_terminal) == ("CR1.A1", "PT1.SIG")


def test_mixed_terminal_plus_direct_general_devices_directions_and_split_device() -> None:
    session = Session.create("Mixed direct legs")
    session.project.title_block.standard = "IEC"

    # 1) 3-wire proximity sensor: 2 strip legs + 1 direct PLC input leg (field -> panel wire).
    session.place("iec.plc.compact_16dio", ref="A1", x=20, y=20, snap=False)
    _place_terminal(session, "X1-1", 30, strip="X1", terminal="1")
    _place_terminal(session, "X1-2", 46, strip="X1", terminal="2")
    session.place("iec.operators.prox_3wire", ref="PRX1", x=220, y=30, snap=False)
    session.wire("X1-1.B", "PRX1.BN", number="201", gauge="#18")
    session.wire("X1-2.B", "PRX1.BU", number="200", gauge="#18")
    session.wire("PRX1.BK", "A1.I0_0", number="301", gauge="#16")

    # 2) Solenoid valve: 1 strip leg + 1 direct relay leg (panel -> field wire).
    session.place("iec.relays.cr", ref="CR2", x=20, y=110, snap=False)
    _place_terminal(session, "X2-1", 110, strip="X2", terminal="1")
    session.place("iec.loads.solenoid", ref="Y1", x=220, y=110, snap=False)
    session.wire("X2-1.B", "Y1.A1", number="310")
    session.wire("CR2.A1", "Y1.A2", number="311")

    # 3) Limit switch: 1 strip leg + 1 direct VFD digital input leg (non-motor VFD pin).
    session.place("iec.drives.vfd_1k5", ref="U1", x=20, y=180, snap=False)
    _place_terminal(session, "X3-1", 180, strip="X3", terminal="1")
    session.place("iec.operators.limit_no", ref="LS1", x=220, y=180, snap=False)
    session.wire("X3-1.B", "LS1.13", number="401")
    session.wire("LS1.14", "U1.DI1", number="402")

    # 4) Split contactor K1 (power poles on sheet 1, coil on sheet 2) wired directly to field sensor.
    session.place("iec.contactors.ac3_9a", ref="K1", x=300, y=20, snap=False)
    session.add_sheet("ctrl", title="Control", kind="schematic", make_active=False)
    session.place("iec.contactors.coil", ref="K1", x=20, y=40, sheet_id="ctrl", snap=False)
    _place_terminal(session, "X4-1", 40, strip="X4", terminal="1", sheet_id="ctrl")
    session.place("iec.operators.limit_no", ref="LS2", x=220, y=40, sheet_id="ctrl", snap=False)
    session.wire("X4-1.B", "LS2.13", number="501", sheet_id="ctrl")
    session.wire("LS2.14", "K1.A1", number="502", sheet_id="ctrl")

    session.propose_cables()
    by_dev = {cable.to_device: cable for cable in session.project.cables}
    assert set(by_dev) == {"PRX1", "Y1", "LS1", "LS2"}

    prx = by_dev["PRX1"]
    assert prx.from_strip == "X1"
    assert prx.from_terminals == ["X1-1", "X1-2", "A1.I0_0"]
    assert prx.gauge == "#16"
    assert prx.cable_type == "4C #16 TC-ER"
    assert prx.conductors == 4
    prx_active = [item for item in prx.assignments if not item.spare]
    assert [(item.panel_terminal, item.field_terminal, item.wire_number) for item in prx_active] == [
        ("X1-1", "PRX1.BN", "201"),
        ("X1-2", "PRX1.BU", "200"),
        ("A1.I0_0", "PRX1.BK", "301"),
    ]

    valve = by_dev["Y1"]
    assert valve.from_strip == "X2"
    assert valve.from_terminals == ["X2-1", "CR2.A1"]
    assert valve.cable_type == "3C TC-ER"
    assert valve.conductors == 3
    valve_active = [item for item in valve.assignments if not item.spare]
    assert [(item.panel_terminal, item.field_terminal, item.wire_number) for item in valve_active] == [
        ("X2-1", "Y1.A1", "310"),
        ("CR2.A1", "Y1.A2", "311"),
    ]

    ls1 = by_dev["LS1"]
    assert ls1.from_strip == "X3"
    assert ls1.from_terminals == ["X3-1", "U1.DI1"]
    assert ls1.cable_type == "3C TC-ER"
    assert ls1.conductors == 3
    assert [item.panel_terminal for item in ls1.assignments if not item.spare] == ["X3-1", "U1.DI1"]

    ls2 = by_dev["LS2"]
    assert ls2.from_strip == "X4"
    assert ls2.from_terminals == ["X4-1", "K1.A1"]
    assert ls2.cable_type == "3C TC-ER"
    assert [item.panel_terminal for item in ls2.assignments if not item.spare] == ["X4-1", "K1.A1"]

    _assert_unique_wire_assignments(session)


def test_direct_legs_count_toward_cable_conductor_sizing() -> None:
    # 1) 4-wire instrument: 1 strip leg + 2 direct legs = 3 active conductors.
    inst = Session.create("Instrument sizing")
    inst.project.title_block.standard = "IEC"
    _place_terminal(inst, "X1-1", 30, strip="X1", terminal="1")
    inst.place("iec.power.psu_24v_5a", ref="G1", x=20, y=30, snap=False)
    inst.place("iec.relays.cr", ref="CR1", x=20, y=90, snap=False)
    inst.place("iec.loads.transmitter_4wire", ref="TT4", x=220, y=40, snap=False)
    inst.wire("X1-1.B", "TT4.PWR", number="201")
    inst.wire("G1.minus", "TT4.PWR0", number="200")
    inst.wire("TT4.SIG", "CR1.A1", number="210")

    inst.propose_cables()
    cable_default = inst.project.cables[0]
    assert cable_default.cable_type == "4PR shielded instrument"
    assert cable_default.pairs == 4
    assert cable_default.conductors == 8
    active_default = [item for item in cable_default.assignments if not item.spare and not item.shield]
    spare_default = [item for item in cable_default.assignments if item.spare]
    assert len(active_default) == 3
    assert len(spare_default) == 5

    inst.propose_cables(spares=0, replace=True)
    cable_zero = inst.project.cables[0]
    assert cable_zero.cable_type == "2PR shielded instrument"
    assert cable_zero.pairs == 2
    assert cable_zero.conductors == 4
    assert len([item for item in cable_zero.assignments if not item.spare and not item.shield]) == 3
    assert len([item for item in cable_zero.assignments if item.spare]) == 1

    # 2) Control sensor: 1 strip leg + 2 direct legs = 3 active conductors.
    ctrl = Session.create("Control sizing")
    ctrl.project.title_block.standard = "IEC"
    _place_terminal(ctrl, "X1-1", 30, strip="X1", terminal="1")
    ctrl.place("iec.power.psu_24v_5a", ref="G1", x=20, y=30, snap=False)
    ctrl.place("iec.plc.compact_16dio", ref="A1", x=20, y=100, snap=False)
    ctrl.place("iec.operators.prox_3wire", ref="PRX2", x=220, y=40, snap=False)
    ctrl.wire("X1-1.B", "PRX2.BN", number="201")
    ctrl.wire("G1.minus", "PRX2.BU", number="200")
    ctrl.wire("PRX2.BK", "A1.I0_0", number="301")

    ctrl.propose_cables()
    assert ctrl.project.cables[0].cable_type == "4C TC-ER"
    assert ctrl.project.cables[0].conductors == 4
    assert len([item for item in ctrl.project.cables[0].assignments if not item.spare]) == 3
    assert len([item for item in ctrl.project.cables[0].assignments if item.spare]) == 1

    ctrl.propose_cables(spares=0, replace=True)
    assert ctrl.project.cables[0].cable_type == "3C TC-ER"
    assert ctrl.project.cables[0].conductors == 3
    assert len([item for item in ctrl.project.cables[0].assignments if item.spare]) == 0

    # 3) Non-VFD motor with 2 strip legs + 1 direct overload leg stays TC-ER (not VFD shielded).
    motor = Session.create("Motor mixed sizing")
    motor.project.title_block.standard = "IEC"
    _place_terminal(motor, "X1-1", 30, strip="X1", terminal="1")
    _place_terminal(motor, "X1-2", 46, strip="X1", terminal="2")
    _place_terminal(motor, "X1-PE", 62, strip="X1", terminal="PE")
    motor.place("iec.protection.overload_9a", ref="F1", x=20, y=80, snap=False)
    motor.place("iec.loads.motor_3ph", ref="M1", x=220, y=40, snap=False)
    motor.wire("X1-1.B", "M1.U1", number="11", gauge="2.5")
    motor.wire("X1-2.B", "M1.V1", number="12", gauge="2.5")
    motor.wire("F1.6", "M1.W1", number="13", gauge="2.5")

    motor.propose_cables()
    mc = motor.project.cables[0]
    assert mc.cable_type == "3C+G 2.5 mm² TC-ER"
    assert mc.conductors == 4
    assert mc.shield is False
    assert mc.from_strip == "X1"
    assert mc.from_terminals == ["X1-1", "X1-2", "F1.6", "X1-PE"]


def test_synthetic_direct_only_devices_boundary_and_vfd_handling() -> None:
    # Direct-only non-VFD field devices with no terminal strip do not fabricate cables.
    direct_only = Session.create("Direct only non-VFD")
    direct_only.project.title_block.standard = "IEC"
    direct_only.place("iec.power.psu_24v_5a", ref="G1", x=20, y=20, snap=False)
    direct_only.place("iec.relays.cr", ref="CR1", x=20, y=80, snap=False)
    direct_only.place("iec.loads.transmitter_2wire", ref="PT1", x=200, y=40, snap=False)
    direct_only.wire("G1.plus", "PT1.PLUS", number="201")
    direct_only.wire("PT1.SIG", "CR1.A1", number="210")

    direct_only.place("iec.plc.compact_16dio", ref="A1", x=20, y=140, snap=False)
    direct_only.place("iec.operators.prox_3wire", ref="PRX1", x=200, y=140, snap=False)
    direct_only.wire("G1.plus", "PRX1.BN", number="201")
    direct_only.wire("PRX1.BK", "A1.I0_0", number="301")

    direct_only.place("iec.contactors.ac3_9a", ref="K1", x=20, y=220, snap=False)
    direct_only.place("iec.loads.motor_3ph", ref="M1", x=200, y=220, snap=False)
    direct_only.wire("K1.T1", "M1.U1", number="11")
    direct_only.wire("K1.T2", "M1.V1", number="12")
    direct_only.wire("K1.T3", "M1.W1", number="13")

    assert direct_only.propose_cables()["count"] == 0
    assert direct_only.project.cables == []

    # Direct-only VFD output -> motor keeps working and ignores non-output drive pins.
    vfd = Session.create("Direct only VFD")
    vfd.place("nema.drives.vfd_1k5", ref="VFD1", x=20, y=40, snap=False)
    vfd.place("nema.loads.motor_3ph", ref="MTR1", x=220, y=40, snap=False)
    vfd.wire("VFD1.U", "MTR1.T1", gauge="#12", number="101")
    vfd.wire("VFD1.V", "MTR1.T2", gauge="#12", number="102")
    vfd.wire("VFD1.W", "MTR1.T3", gauge="#12", number="103")
    vfd.wire("VFD1.L1", "MTR1.T1", gauge="#12", number="198")
    vfd.wire("VFD1.DI1", "MTR1.T2", number="199")

    vfd.propose_cables()
    assert len(vfd.project.cables) == 1
    cable = vfd.project.cables[0]
    assert cable.from_device == "VFD1"
    assert cable.from_strip == ""
    assert cable.from_terminals == ["VFD1.U", "VFD1.V", "VFD1.W"]
    assert cable.cable_type == "3C+G #12 VFD shielded"
    assert cable.conductors == 4
    _assert_unique_wire_assignments(vfd)

    # Adding strip legs for the motor lets the strip win without duplicating VFD drive legs.
    _place_terminal(vfd, "TB1-1", 20, strip="TB1", terminal="1")
    _place_terminal(vfd, "TB1-2", 36, strip="TB1", terminal="2")
    _place_terminal(vfd, "TB1-3", 52, strip="TB1", terminal="3")
    _place_terminal(vfd, "TB1-G", 68, strip="TB1", terminal="G")
    vfd.wire("VFD1.U", "TB1-1.A", gauge="#12")
    vfd.wire("TB1-1.B", "MTR1.T1", gauge="#12", number="201")
    vfd.wire("VFD1.V", "TB1-2.A", gauge="#12")
    vfd.wire("TB1-2.B", "MTR1.T2", gauge="#12", number="202")
    vfd.wire("VFD1.W", "TB1-3.A", gauge="#12")
    vfd.wire("TB1-3.B", "MTR1.T3", gauge="#12", number="203")

    vfd.propose_cables(replace=True)
    assert len(vfd.project.cables) == 1
    stripped = vfd.project.cables[0]
    assert stripped.from_strip == "TB1"
    assert stripped.from_device == ""
    assert stripped.from_terminals == ["TB1-1", "TB1-2", "TB1-3", "TB1-G"]
    assert stripped.cable_type == "3C+G #12 VFD shielded"
    assert stripped.conductors == 4
    _assert_unique_wire_assignments(vfd)


def test_no_duplicate_leg_assignment_and_ignores_non_panel_endpoints() -> None:
    session = Session.create("Dedup and non-panel")
    session.project.title_block.standard = "IEC"
    _place_terminal(session, "X3-1", 40, strip="X3", terminal="1")
    session.place("iec.power.psu_24v_5a", ref="G1", x=20, y=40, snap=False)
    session.place("iec.relays.cr", ref="CR1", x=20, y=110, snap=False)
    session.place("iec.connection.node", ref="N1", x=160, y=110, snap=False)
    session.place("iec.operators.limit_no", ref="LS1", x=260, y=110, snap=False)
    session.place("iec.loads.transmitter_2wire", ref="PT1", x=200, y=40, snap=False)

    # Strip leg on PT1.PLUS plus a redundant direct wire on the same field pin PT1.PLUS.
    session.wire("X3-1.B", "PT1.PLUS", number="201")
    session.wire("G1.plus", "PT1.PLUS", number="201")
    # Valid direct leg on uncovered field pin PT1.SIG.
    session.wire("PT1.SIG", "CR1.A1", number="210")
    # Non-panel endpoints connected to PT1.SIG (junction dot and another field device).
    session.wire("PT1.SIG", "N1.A", number="210")
    session.wire("PT1.SIG", "LS1.13", number="210")

    session.propose_cables()
    assert len(session.project.cables) == 1
    cable = session.project.cables[0]
    assert cable.to_device == "PT1"
    assert cable.from_strip == "X3"
    assert cable.from_terminals == ["X3-1", "CR1.A1"]

    active = [item for item in cable.assignments if not item.spare and not item.shield]
    assert len(active) == 2
    assert [(item.panel_terminal, item.field_terminal, item.wire_number) for item in active] == [
        ("X3-1", "PT1.PLUS", "201"),
        ("CR1.A1", "PT1.SIG", "210"),
    ]
    _assert_unique_wire_assignments(session)
