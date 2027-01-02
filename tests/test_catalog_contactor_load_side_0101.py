"""Regression tests for load-side contactor current matching on shared supplies."""

from __future__ import annotations

from pathlib import Path

from panelcad import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOSTER_EXAMPLE = REPO_ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"


def _current_rows(session: Session) -> list[dict[str, str]]:
    return [row for row in session.design_checks() if row["check"] == "catalog_current"]


def _build_nema_two_starters(*, second_fla: str | None = "4A", second_part: str = "100-C23D10") -> Session:
    session = Session.create("NEMA starters")
    for idx, fla in enumerate(("15A", second_fla), start=1):
        x = 40 + (idx - 1) * 120
        session.place("nema.breakers.mcb_3p_32a", ref=f"CB{idx}", x=x, y=10)
        session.place("nema.contactors.ac3_9a", ref=f"M{idx}", x=x, y=50)
        session.place("nema.protection.overload", ref=f"OL{idx}", x=x, y=100)
        session.place("nema.loads.motor_3ph", ref=f"MTR{idx}", x=x, y=150)
        if fla is not None:
            session.set_component_properties(f"MTR{idx}", {"FLA": fla})
        session.wire(f"CB{idx}.2", f"M{idx}.L1")
        session.wire(f"M{idx}.T1", f"OL{idx}.1")
        session.wire(f"OL{idx}.2", f"MTR{idx}.T1")
    session.assign_part("M1", "XTCE007B10A")
    session.assign_part("M2", second_part)
    return session


def _build_iec_two_starters(*, second_fla: str | None = "4A", second_part: str = "100-C12EJ10") -> Session:
    session = Session.create("IEC starters")
    session.set_title_block(standard="IEC")
    for idx, fla in enumerate(("15A", second_fla), start=1):
        x = 40 + (idx - 1) * 120
        session.place("iec.breakers.mcb_3p_32a", ref=f"Q{idx}", x=x, y=10)
        session.place("iec.contactors.ac3_9a", ref=f"K{idx}", x=x, y=50)
        session.place("iec.protection.overload_9a", ref=f"F{idx}", x=x, y=100)
        session.place("iec.loads.motor_3ph", ref=f"M{idx}", x=x, y=150)
        if fla is not None:
            session.set_component_properties(f"M{idx}", {"FLA": fla})
        session.wire(f"Q{idx}.2", f"K{idx}.L1")
        session.wire(f"K{idx}.T1", f"F{idx}.1")
        session.wire(f"F{idx}.2", f"M{idx}.U1")
    session.assign_part("K1", "XTCE007B10A")
    session.assign_part("K2", second_part)
    return session


def test_nema_separate_and_shared_supply_branches():
    session = _build_nema_two_starters(second_fla="4A", second_part="100-C23D10")
    separate = _current_rows(session)
    assert len(separate) == 1
    assert separate[0]["ref"] == "M1"
    assert "15 A" in separate[0]["message"]
    assert "7 A" in separate[0]["message"]
    assert "XTCE007B10A" in separate[0]["message"]

    session.wire("CB1.1", "CB2.1")
    shared = _current_rows(session)
    assert len(shared) == 1
    assert shared[0]["ref"] == "M1"
    assert "15 A" in shared[0]["message"]
    assert "7 A" in shared[0]["message"]

    no_second_fla = _build_nema_two_starters(second_fla=None, second_part="100-C12EJ10")
    no_second_fla.wire("CB1.1", "CB2.1")
    rows = _current_rows(no_second_fla)
    assert [row["ref"] for row in rows] == ["M1"]
    assert "15 A" in rows[0]["message"] and "7 A" in rows[0]["message"]


def test_iec_separate_and_shared_supply_branches():
    session = _build_iec_two_starters(second_fla="4A", second_part="100-C12EJ10")
    separate = _current_rows(session)
    assert [row["ref"] for row in separate] == ["K1"]
    assert "15 A" in separate[0]["message"] and "7 A" in separate[0]["message"]

    session.wire("Q1.1", "Q2.1")
    shared_both = _current_rows(session)
    assert [row["ref"] for row in shared_both] == ["K1"]
    assert "15 A" in shared_both[0]["message"] and "7 A" in shared_both[0]["message"]

    no_second = _build_iec_two_starters(second_fla=None, second_part="100-C12EJ10")
    no_second.wire("Q1.1", "Q2.1")
    shared_one = _current_rows(no_second)
    assert [row["ref"] for row in shared_one] == ["K1"]
    assert "15 A" in shared_one[0]["message"] and "7 A" in shared_one[0]["message"]


def test_overload_terminal_and_junction_between_contactor_and_motor():
    session = Session.create("Terminals and junctions")
    session.set_title_block(standard="IEC")
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40, y=10)
    session.place("iec.contactors.ac3_9a", ref="K1", x=40, y=50)
    session.place("iec.protection.overload_9a", ref="F1", x=40, y=95)
    session.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=140)
    session.place("iec.connection.junction", ref="J1", x=40, y=170)
    session.place("iec.loads.motor_3ph", ref="M1", x=40, y=200)
    session.set_component_properties("M1", {"FLA": "15A"})

    session.place("iec.breakers.mcb_3p_32a", ref="Q2", x=180, y=10)
    session.place("iec.contactors.ac3_9a", ref="K2", x=180, y=50)
    session.place("iec.protection.overload_9a", ref="F2", x=180, y=95)
    session.place("iec.terminals.x_2p5", ref="X1-2", x=180, y=140)
    session.place("iec.loads.motor_3ph", ref="M2", x=180, y=200)
    session.set_component_properties("M2", {"FLA": "4A"})

    session.wire("Q1.1", "Q2.1")
    session.wire("Q1.2", "K1.L1")
    session.wire("K1.T1", "F1.1")
    session.wire("F1.2", "X1-1.A")
    session.wire("X1-1.B", "J1.N")
    session.wire("J1.S", "M1.U1")

    session.wire("Q2.2", "K2.L1")
    session.wire("K2.T1", "F2.1")
    session.wire("F2.2", "X1-2.A")
    session.wire("X1-2.B", "M2.U1")

    # Shared coil, auxiliary, and overload-control wires must not cross branches.
    session.wire("K1.A1", "K2.A1")
    session.wire("K1.13", "K2.13")
    session.wire("F1.95", "F2.95")

    session.assign_part("K1", "XTCE007B10A")
    session.assign_part("K2", "100-C23D10")

    rows = _current_rows(session)
    assert [row["ref"] for row in rows] == ["K1"]
    assert "15 A" in rows[0]["message"] and "7 A" in rows[0]["message"]

    nema = Session.create("NEMA terminals")
    nema.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=10)
    nema.place("nema.contactors.ac3_9a", ref="M1", x=40, y=50)
    nema.place("nema.protection.overload", ref="OL1", x=40, y=95)
    nema.place("nema.terminals.x_2p5", ref="TB1-1", x=40, y=140)
    nema.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=185)
    nema.set_component_properties("MTR1", {"FLA": "15A"})

    nema.place("nema.breakers.mcb_3p_32a", ref="CB2", x=180, y=10)
    nema.place("nema.contactors.ac3_9a", ref="M2", x=180, y=50)
    nema.place("nema.protection.overload", ref="OL2", x=180, y=95)
    nema.place("nema.terminals.x_2p5", ref="TB1-2", x=180, y=140)
    nema.place("nema.loads.motor_3ph", ref="MTR2", x=180, y=185)
    nema.set_component_properties("MTR2", {"FLA": "4A"})

    nema.wire("CB1.1", "CB2.1")
    nema.wire("CB1.2", "M1.L1")
    nema.wire("M1.T1", "OL1.1")
    nema.wire("OL1.2", "TB1-1.A")
    nema.wire("TB1-1.B", "MTR1.T1")
    nema.wire("CB2.2", "M2.L1")
    nema.wire("M2.T1", "OL2.1")
    nema.wire("OL2.2", "TB1-2.A")
    nema.wire("TB1-2.B", "MTR2.T1")
    nema.wire("OL1.95", "OL2.95")

    nema.assign_part("M1", "XTCE007B10A")
    nema.assign_part("M2", "100-C23D10")

    nema_rows = _current_rows(nema)
    assert [row["ref"] for row in nema_rows] == ["M1"]
    assert "15 A" in nema_rows[0]["message"] and "7 A" in nema_rows[0]["message"]


def test_reversing_starters_sharing_overload_on_shared_supply():
    session = Session.create("Reversing on shared supply")
    session.set_title_block(standard="IEC")
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40, y=10)
    session.place("iec.contactors.ac3_9a", ref="K1", x=40, y=55)
    session.place("iec.contactors.ac3_9a", ref="K2", x=100, y=55)
    session.place("iec.protection.overload_9a", ref="F1", x=40, y=115)
    session.place("iec.loads.motor_3ph", ref="M1", x=40, y=170)
    session.set_component_properties("M1", {"FLA": "15A"})

    session.place("iec.breakers.mcb_3p_32a", ref="Q2", x=220, y=10)
    session.place("iec.contactors.ac3_9a", ref="K3", x=220, y=55)
    session.place("iec.protection.overload_9a", ref="F2", x=220, y=115)
    session.place("iec.loads.motor_3ph", ref="M2", x=220, y=170)
    session.set_component_properties("M2", {"FLA": "4A"})

    session.wire("Q1.1", "Q2.1")
    session.wire("Q1.2", "K1.L1")
    session.wire("Q1.4", "K1.L2")
    session.wire("Q1.6", "K1.L3")
    session.wire("Q1.2", "K2.L3")
    session.wire("Q1.4", "K2.L2")
    session.wire("Q1.6", "K2.L1")
    session.wire("K1.T1", "F1.1")
    session.wire("K1.T2", "F1.3")
    session.wire("K1.T3", "F1.5")
    session.wire("K2.T1", "F1.1")
    session.wire("K2.T2", "F1.3")
    session.wire("K2.T3", "F1.5")
    session.wire("F1.2", "M1.U1")
    session.wire("F1.4", "M1.V1")
    session.wire("F1.6", "M1.W1")

    session.wire("Q2.2", "K3.L1")
    session.wire("K3.T1", "F2.1")
    session.wire("F2.2", "M2.U1")

    session.assign_part("K1", "XTCE007B10A")
    session.assign_part("K2", "XTCE007B10A")
    session.assign_part("K3", "100-C12EJ10")

    rows = _current_rows(session)
    assert sorted(row["ref"] for row in rows) == ["K1", "K2"]
    for row in rows:
        assert "15 A" in row["message"] and "7 A" in row["message"]


def test_reversing_pair_symbol_load_pins_on_shared_supply():
    session = Session.create("Reversing pair symbol")
    session.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=10)
    session.place("nema.contactors.reversing_pair", ref="M1", x=40, y=55)
    session.place("nema.protection.overload", ref="OL1", x=40, y=115)
    session.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=170)
    session.set_component_properties("MTR1", {"FLA": "15A"})

    session.place("nema.breakers.mcb_3p_32a", ref="CB2", x=220, y=10)
    session.place("nema.contactors.ac3_9a", ref="M2", x=220, y=55)
    session.place("nema.protection.overload", ref="OL2", x=220, y=115)
    session.place("nema.loads.motor_3ph", ref="MTR2", x=220, y=170)
    session.set_component_properties("MTR2", {"FLA": "4A"})

    session.wire("CB1.1", "CB2.1")
    session.wire("CB1.2", "M1.F_L1")
    session.wire("CB1.2", "M1.R_L3")
    session.wire("M1.F_T1", "OL1.1")
    session.wire("M1.R_T1", "OL1.1")
    session.wire("OL1.2", "MTR1.T1")

    session.wire("CB2.2", "M2.L1")
    session.wire("M2.T1", "OL2.1")
    session.wire("OL2.2", "MTR2.T1")

    session.assign_part("M1", "XTCE007B10A")
    session.assign_part("M2", "100-C23D10")

    rows = _current_rows(session)
    assert [row["ref"] for row in rows] == ["M1"]
    assert "15 A" in rows[0]["message"] and "7 A" in rows[0]["message"]


def test_series_downstream_contactor_continues_through_load_side():
    session = Session.create("Series contactors")
    session.set_title_block(standard="IEC")
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40, y=10)
    session.place("iec.contactors.ac3_9a", ref="K0", x=40, y=50)
    session.place("iec.contactors.ac3_9a", ref="K1", x=40, y=95)
    session.place("iec.protection.overload_9a", ref="F1", x=40, y=140)
    session.place("iec.loads.motor_3ph", ref="M1", x=40, y=190)
    session.set_component_properties("M1", {"FLA": "15A"})

    session.place("iec.breakers.mcb_3p_32a", ref="Q2", x=180, y=10)
    session.place("iec.contactors.ac3_9a", ref="K2", x=180, y=50)
    session.place("iec.protection.overload_9a", ref="F2", x=180, y=100)
    session.place("iec.loads.motor_3ph", ref="M2", x=180, y=150)
    session.set_component_properties("M2", {"FLA": "4A"})

    session.wire("Q1.1", "Q2.1")
    session.wire("Q1.2", "K0.L1")
    session.wire("K0.T1", "K1.L1")
    session.wire("K1.T1", "F1.1")
    session.wire("F1.2", "M1.U1")

    session.wire("Q2.2", "K2.L1")
    session.wire("K2.T1", "F2.1")
    session.wire("F2.2", "M2.U1")

    session.assign_part("K0", "XTCE007B10A")
    session.assign_part("K1", "100-C23D10")
    session.assign_part("K2", "100-C23D10")

    rows = _current_rows(session)
    assert [row["ref"] for row in rows] == ["K0"]
    assert "15 A" in rows[0]["message"] and "7 A" in rows[0]["message"]


def test_star_delta_contactors_connected_on_line_side_fallback():
    for standard in ("IEC", "NEMA/ANSI"):
        session = Session.create(f"Star-delta {standard}")
        session.set_title_block(standard=standard)
        result = session.insert_circuit(kind="star_delta", control="none", hp=10, voltage=480)
        sheet = session.sheet(result["sheet"])
        contactor_refs: list[str] = []
        for comp in sheet.components:
            comp.properties.pop("sizing_group", None)
            if comp.properties.get("role") == "motor":
                comp.properties["FLA"] = "15A"
            if comp.properties.get("role") in {"main", "delta", "star"}:
                contactor_refs.append(comp.id)
        for ref in contactor_refs:
            session.assign_part(ref, "XTCE007B10A", sheet_id=sheet.id)

        rows = _current_rows(session)
        assert sorted(row["ref"] for row in rows) == sorted(contactor_refs)
        for row in rows:
            assert "15 A" in row["message"] and "7 A" in row["message"]

    # Also confirm L-pin-only connections for both star and delta fall back cleanly.
    manual = Session.create("Star-delta L-side only")
    manual.set_title_block(standard="IEC")
    manual.place("iec.contactors.ac3_9a", ref="K2", x=40, y=50)
    manual.place("iec.contactors.ac3_9a", ref="K3", x=120, y=50)
    manual.place("iec.loads.motor_3ph_6lead", ref="M1", x=40, y=140)
    manual.set_component_properties("M1", {"FLA": "15A"})
    manual.wire("M1.W2", "K2.L1")
    manual.wire("M1.W2", "K3.L1")
    manual.wire("K3.T1", "K3.T2")
    manual.wire("K3.T2", "K3.T3")
    manual.assign_part("K2", "XTCE007B10A")
    manual.assign_part("K3", "XTCE007B10A")

    manual_rows = _current_rows(manual)
    assert sorted(row["ref"] for row in manual_rows) == ["K2", "K3"]
    for row in manual_rows:
        assert "15 A" in row["message"] and "7 A" in row["message"]


def test_shared_protective_earth_between_starters():
    nema = Session.create("NEMA shared PE")
    for idx, fla in enumerate(("15A", "4A"), start=1):
        x = 40 + (idx - 1) * 120
        nema.place("nema.breakers.mcb_3p_32a", ref=f"CB{idx}", x=x, y=10)
        nema.place("nema.contactors.ac3_9a", ref=f"M{idx}", x=x, y=50)
        nema.place("nema.protection.overload", ref=f"OL{idx}", x=x, y=100)
        nema.place("nema.loads.motor_3ph_pe", ref=f"MTR{idx}", x=x, y=150)
        nema.set_component_properties(f"MTR{idx}", {"FLA": fla})
        nema.wire(f"CB{idx}.2", f"M{idx}.L1")
        nema.wire(f"M{idx}.T1", f"OL{idx}.1")
        nema.wire(f"OL{idx}.2", f"MTR{idx}.T1")
    nema.place("nema.terminals.pe", ref="X1-PE", x=100, y=210)
    nema.place("nema.connection.ground", ref="PE1", x=100, y=240)
    nema.wire("MTR1.PE", "X1-PE.A")
    nema.wire("MTR2.PE", "X1-PE.A")
    nema.wire("X1-PE.B", "PE1.A")
    nema.assign_part("M1", "XTCE007B10A")
    nema.assign_part("M2", "100-C23D10")

    nema_rows = _current_rows(nema)
    assert [row["ref"] for row in nema_rows] == ["M1"]
    assert "15 A" in nema_rows[0]["message"] and "7 A" in nema_rows[0]["message"]

    iec = Session.create("IEC shared PE")
    iec.set_title_block(standard="IEC")
    for idx, fla in enumerate(("15A", None), start=1):
        x = 40 + (idx - 1) * 120
        iec.place("iec.breakers.mcb_3p_32a", ref=f"Q{idx}", x=x, y=10)
        iec.place("iec.contactors.ac3_9a", ref=f"K{idx}", x=x, y=50)
        iec.place("iec.protection.overload_9a", ref=f"F{idx}", x=x, y=100)
        iec.place("iec.loads.motor_3ph_pe", ref=f"M{idx}", x=x, y=150)
        if fla is not None:
            iec.set_component_properties(f"M{idx}", {"FLA": fla})
        iec.wire(f"Q{idx}.2", f"K{idx}.L1")
        iec.wire(f"K{idx}.T1", f"F{idx}.1")
        iec.wire(f"F{idx}.2", f"M{idx}.U1")
    iec.place("iec.terminals.pe_4", ref="X1-PE", x=100, y=210)
    iec.place("iec.connection.ground", ref="PE1", x=100, y=240)
    iec.wire("M1.PE", "X1-PE.A")
    iec.wire("M2.PE", "X1-PE.A")
    iec.wire("X1-PE.B", "PE1.A")
    iec.assign_part("K1", "XTCE007B10A")
    iec.assign_part("K2", "100-C12EJ10")

    iec_rows = _current_rows(iec)
    assert [row["ref"] for row in iec_rows] == ["K1"]
    assert "15 A" in iec_rows[0]["message"] and "7 A" in iec_rows[0]["message"]


def test_one_contactor_feeding_two_motors_remains_ambiguous():
    session = Session.create("One contactor two motors")
    session.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=10)
    session.place("nema.contactors.ac3_9a", ref="M1", x=40, y=50)
    session.place("nema.loads.motor_3ph", ref="MTR1", x=20, y=140)
    session.place("nema.loads.motor_3ph", ref="MTR2", x=120, y=140)
    session.set_component_properties("MTR1", {"FLA": "15A"})
    session.set_component_properties("MTR2", {"FLA": "4A"})
    session.wire("CB1.2", "M1.L1")
    session.wire("M1.T1", "MTR1.T1")
    session.wire("M1.T1", "MTR2.T1")
    session.assign_part("M1", "XTCE007B10A")

    assert _current_rows(session) == []


def test_explicit_sizing_group_takes_priority():
    session = Session.create("Explicit sizing group")
    session.place("nema.contactors.ac3_9a", ref="M1", x=40, y=50)
    session.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=140)
    session.place("nema.loads.motor_3ph", ref="MTR2", x=160, y=140)
    session.set_component_properties("MTR1", {"FLA": "4A"})
    session.set_component_properties("MTR2", {"FLA": "15A"})
    session.set_component_properties("M1", {"sizing_group": "MTR2"})
    session.wire("M1.T1", "MTR1.T1")
    session.assign_part("M1", "XTCE007B10A")

    rows = _current_rows(session)
    assert [row["ref"] for row in rows] == ["M1"]
    assert "15 A" in rows[0]["message"] and "7 A" in rows[0]["message"]

    override_low = Session.create("Explicit sizing group lower")
    override_low.place("nema.contactors.ac3_9a", ref="M1", x=40, y=50)
    override_low.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=140)
    override_low.place("nema.loads.motor_3ph", ref="MTR2", x=160, y=140)
    override_low.set_component_properties("MTR1", {"FLA": "15A"})
    override_low.set_component_properties("MTR2", {"FLA": "4A"})
    override_low.set_component_properties("M1", {"sizing_group": "MTR2"})
    override_low.wire("M1.T1", "MTR1.T1")
    override_low.assign_part("M1", "XTCE007B10A")

    assert _current_rows(override_low) == []


def test_booster_pump_example_shared_supply_with_and_without_m2_fla():
    session = Session.open(BOOSTER_EXAMPLE)
    session.set_component_properties("M1", {"FLA": "15A"}, sheet_id="power")
    session.assign_part("K1", "XTCE007B10A", sheet_id="power")
    session.sheet("power").component("M2").properties.pop("FLA", None)

    separate = _current_rows(session)
    assert [row["ref"] for row in separate] == ["K1"]
    assert "15 A" in separate[0]["message"] and "7 A" in separate[0]["message"]

    session.wire("Q1.1", "Q2.1", sheet_id="power")
    shared_no_m2 = _current_rows(session)
    assert [row["ref"] for row in shared_no_m2] == ["K1"]
    assert "15 A" in shared_no_m2[0]["message"] and "7 A" in shared_no_m2[0]["message"]

    session.set_component_properties("M2", {"FLA": "4A"}, sheet_id="power")
    shared_with_m2 = _current_rows(session)
    assert [row["ref"] for row in shared_with_m2] == ["K1"]
    assert "15 A" in shared_with_m2[0]["message"] and "7 A" in shared_with_m2[0]["message"]


def test_shared_supply_persists_across_save_and_reopen(tmp_path):
    nema = _build_nema_two_starters(second_fla="4A", second_part="100-C23D10")
    nema.wire("CB1.1", "CB2.1")
    nema_path = tmp_path / "nema_shared.pcad.yaml"
    nema.save(nema_path)
    reopened_nema = Session.open(nema_path)
    nema_rows = _current_rows(reopened_nema)
    assert [row["ref"] for row in nema_rows] == ["M1"]
    assert "15 A" in nema_rows[0]["message"] and "7 A" in nema_rows[0]["message"]

    booster = Session.open(BOOSTER_EXAMPLE)
    booster.set_component_properties("M1", {"FLA": "15A"}, sheet_id="power")
    booster.assign_part("K1", "XTCE007B10A", sheet_id="power")
    booster.sheet("power").component("M2").properties.pop("FLA", None)
    booster.wire("Q1.1", "Q2.1", sheet_id="power")
    booster_path = tmp_path / "booster_shared.pcad.yaml"
    booster.save(booster_path)
    reopened_booster = Session.open(booster_path)
    booster_rows = _current_rows(reopened_booster)
    assert [row["ref"] for row in booster_rows] == ["K1"]
    assert "15 A" in booster_rows[0]["message"] and "7 A" in booster_rows[0]["message"]
