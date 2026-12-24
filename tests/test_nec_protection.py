"""NEC protection_over_downstream checks: 310.16 ampacity, 240.4(D)/(G), pole traversal."""

from __future__ import annotations

from panelcad import Session
from panelcad.gui.problems import check_label


def _protection_rows(session: Session) -> list[dict[str, str]]:
    return [
        row
        for row in session.design_checks()
        if row["check"] == "protection_over_downstream"
    ]


def _branch_session(
    amps: str,
    gauge: str,
    *,
    wire_type: str = "",
    breaker_props: dict | None = None,
    project_props: dict | None = None,
    breaker_lib: str = "nema.breakers.mcb_1p_16a",
    ref: str = "CB1",
) -> Session:
    s = Session.create("NEC Branch")
    if project_props:
        s.project.properties.update(project_props)
    props = {"In": amps}
    if breaker_props:
        props.update(breaker_props)
    s.place(breaker_lib, ref=ref, x=20, y=20, properties=props)
    s.place("nema.terminals.feed_through", ref="TB1-1", x=20, y=100)
    wire = s.wire(f"{ref}.2", "TB1-1.A", net="L1")
    wire.gauge = gauge
    if wire_type:
        wire.wire_type = wire_type
    return s


def test_protection_over_downstream_label_text() -> None:
    assert check_label("protection_over_downstream") == "Breaker too large for wire"


def test_small_conductor_240_4_d_limits() -> None:
    # 14 AWG: 15 A limit (20 A flags, 15 A passes).
    bad_14 = _branch_session("20A", "14 AWG")
    rows = _protection_rows(bad_14)
    assert len(rows) == 1
    assert rows[0]["severity"] == "warning"
    assert rows[0]["ref"] == "CB1"
    assert "CB1 (20 A)" in rows[0]["message"]
    assert "15 A" in rows[0]["message"]
    assert "14 AWG" in rows[0]["message"]

    ok_14 = _branch_session("15A", "14 AWG")
    assert _protection_rows(ok_14) == []

    # 12 AWG: 20 A limit (20 A passes, 25 A flags).
    assert _protection_rows(_branch_session("20A", "12 AWG")) == []
    assert _protection_rows(_branch_session("25A", "12 AWG"))

    # 10 AWG: 30 A limit (30 A passes, 35 A flags).
    assert _protection_rows(_branch_session("30A", "10 AWG")) == []
    bad_10 = _protection_rows(_branch_session("35A", "10 AWG"))
    assert len(bad_10) == 1
    assert "30 A" in bad_10[0]["message"]

    # 18 AWG: 7 A limit (7 A passes, 10 A flags).
    assert _protection_rows(_branch_session("7A", "18 AWG")) == []
    bad_18 = _protection_rows(_branch_session("10A", "18 AWG"))
    assert len(bad_18) == 1
    assert "7 A" in bad_18[0]["message"]

    # 16 AWG: 10 A limit (10 A passes, 15 A flags).
    assert _protection_rows(_branch_session("10A", "16 AWG")) == []
    bad_16 = _protection_rows(_branch_session("15A", "16 AWG"))
    assert len(bad_16) == 1
    assert "10 A" in bad_16[0]["message"]


def test_60c_default_and_75c_marked_terminations() -> None:
    # 8 AWG copper: 40 A at 60 C (default for <= 100 A), 50 A at 75 C.
    assert _protection_rows(_branch_session("40A", "8 AWG")) == []
    default_50 = _protection_rows(_branch_session("50A", "8 AWG"))
    assert len(default_50) == 1
    assert "40 A" in default_50[0]["message"]

    # Wire insulation text ("THWN 75C") is NOT an equipment termination rating:
    # unmarked breaker <= 100 A still uses the 60 C column and flags.
    wire_75 = _branch_session("50A", "8 AWG", wire_type="THWN 75C")
    wire_75_rows = _protection_rows(wire_75)
    assert len(wire_75_rows) == 1
    assert "40 A" in wire_75_rows[0]["message"]

    # Plain THHN without explicit 75 C equipment termination mark also stays at 60 C.
    plain_thhn = _branch_session("50A", "8 AWG", wire_type="THHN")
    assert len(_protection_rows(plain_thhn)) == 1

    # OCPD explicitly marked 75 C permits 50 A on 8 AWG, still flags 60 A.
    dev_75_ok = _branch_session("50A", "8 AWG", breaker_props={"termination_c": 75})
    assert _protection_rows(dev_75_ok) == []
    dev_75_rating = _branch_session("50A", "8 AWG", breaker_props={"temp_rating": "75C"})
    assert _protection_rows(dev_75_rating) == []
    dev_dual_rating = _branch_session("50A", "8 AWG", breaker_props={"temp_rating": "60/75°C"})
    assert _protection_rows(dev_dual_rating) == []
    dev_75_bad = _protection_rows(
        _branch_session("60A", "8 AWG", breaker_props={"termination_c": 75})
    )
    assert len(dev_75_bad) == 1
    assert "50 A" in dev_75_bad[0]["message"]

    # Project-level equipment termination marking permits 50 A on 8 AWG,
    # unless the OCPD itself is marked 60 C. Conductor-named project keys do not.
    proj_75 = _branch_session("50A", "8 AWG", project_props={"termination_c": 75})
    assert _protection_rows(proj_75) == []
    proj_wire_only = _branch_session("50A", "8 AWG", project_props={"wire_temp_c": 75})
    assert len(_protection_rows(proj_wire_only)) == 1
    dev_60_override = _branch_session(
        "50A",
        "8 AWG",
        project_props={"termination_c": 75},
        breaker_props={"termination_c": 60},
    )
    assert len(_protection_rows(dev_60_override)) == 1

    # 240.4(D) still caps 14/12/10 AWG regardless of 75 C marking or > 100 A rating.
    marked_14 = _branch_session("20A", "14 AWG", breaker_props={"termination_c": 75})
    rows_14 = _protection_rows(marked_14)
    assert len(rows_14) == 1
    assert "15 A" in rows_14[0]["message"]
    over100_10 = _branch_session("110A", "10 AWG")
    rows_10 = _protection_rows(over100_10)
    assert len(rows_10) == 1
    assert "30 A" in rows_10[0]["message"]


def test_large_conductors_and_mm2_covered() -> None:
    from panelcad.core.checks import _protection_temp_c

    # <= 100 A on 3 AWG (85 A @ 60 C, 100 A @ 75 C): unmarked uses 60 C.
    assert _protection_rows(_branch_session("85A", "3 AWG")) == []
    assert len(_protection_rows(_branch_session("100A", "3 AWG"))) == 1
    assert _protection_rows(_branch_session("100A", "3 AWG", breaker_props={"termination_c": 75})) == []

    # <= 100 A on 2 AWG (95 A @ 60 C -> 240.4(B) next size 100 A, 115 A @ 75 C -> 125 A).
    # > 100 A on 2 AWG uses 75 C per NEC 110.14(C)(1)(b) unless marked 60 C.
    assert _protection_rows(_branch_session("95A", "2 AWG")) == []
    assert _protection_rows(_branch_session("100A", "2 AWG")) == []
    assert len(_protection_rows(_branch_session("110A", "2 AWG", breaker_props={"termination_c": 60}))) == 1
    assert _protection_rows(_branch_session("110A", "2 AWG")) == []
    assert _protection_rows(_branch_session("125A", "2 AWG")) == []
    assert len(_protection_rows(_branch_session("150A", "2 AWG"))) == 1

    # Circuit rated > 100 A on 1 AWG (110 A @ 60 C, 130 A @ 75 C -> 240.4(B) next size 150 A).
    assert _protection_rows(_branch_session("125A", "1 AWG")) == []
    assert _protection_rows(_branch_session("150A", "1 AWG")) == []
    bad_1 = _protection_rows(_branch_session("175A", "1 AWG"))
    assert len(bad_1) == 1
    assert "150 A" in bad_1[0]["message"]
    marked_60_1 = _protection_rows(_branch_session("125A", "1 AWG", breaker_props={"termination_c": 60}))
    assert len(marked_60_1) == 1
    assert "110 A" in marked_60_1[0]["message"]

    # Conductors larger than 1 AWG (1/0 and up) use 75 C per NEC 110.14(C)(1)(b) unless marked 60 C.
    s_1_0 = _branch_session("90A", "1/0 AWG")
    cb_1_0 = s_1_0.sheet().component("CB1")
    dev_1_0 = s_1_0.catalog.get(cb_1_0.library_id)
    assert _protection_temp_c(s_1_0.project, cb_1_0, dev_1_0, 90.0, larger_than_1_awg=True) == 75
    assert _protection_rows(_branch_session("150A", "1/0 AWG")) == []
    bad_1_0 = _protection_rows(_branch_session("175A", "1/0 AWG"))
    assert len(bad_1_0) == 1
    assert "150 A" in bad_1_0[0]["message"]
    marked_60_1_0 = _protection_rows(
        _branch_session("150A", "1/0 AWG", breaker_props={"termination_c": 60})
    )
    assert len(marked_60_1_0) == 1
    assert "125 A" in marked_60_1_0[0]["message"]

    # 4/0 AWG (230 A @ 75 C -> 250 A, 195 A @ 60 C -> 200 A) and
    # 250 kcmil (255 A @ 75 C -> 300 A, 215 A @ 60 C -> 225 A) per NEC 240.4(B).
    assert _protection_rows(_branch_session("225A", "4/0 AWG")) == []
    assert _protection_rows(_branch_session("250A", "4/0 AWG")) == []
    assert len(_protection_rows(_branch_session("300A", "4/0 AWG"))) == 1
    assert _protection_rows(_branch_session("200A", "4/0 AWG", breaker_props={"termination_c": 60})) == []
    assert len(_protection_rows(_branch_session("225A", "4/0 AWG", breaker_props={"termination_c": 60}))) == 1
    assert _protection_rows(_branch_session("250A", "250 kcmil")) == []
    assert _protection_rows(_branch_session("300A", "250 kcmil")) == []
    assert len(_protection_rows(_branch_session("350A", "250 kcmil"))) == 1
    assert _protection_rows(_branch_session("225A", "250 kcmil", breaker_props={"termination_c": 60})) == []
    assert len(_protection_rows(_branch_session("250A", "250 kcmil", breaker_props={"termination_c": 60}))) == 1

    # Existing mm2 gauges keep working.
    assert _protection_rows(_branch_session("16A", "1.5 mm2")) == []
    assert len(_protection_rows(_branch_session("20A", "1.5 mm2"))) == 1
    assert _protection_rows(_branch_session("20A", "2.5 mm²")) == []
    assert len(_protection_rows(_branch_session("32A", "2.5 mm²"))) == 1


def test_nec_240_4_b_next_standard_size_up() -> None:
    # 6 AWG Cu @ 60 C = 55 A -> next standard 240.6(A) size is 60 A (legal); 70 A fails.
    assert _protection_rows(_branch_session("60A", "6 AWG")) == []
    bad_6_60c = _protection_rows(_branch_session("70A", "6 AWG"))
    assert len(bad_6_60c) == 1
    assert "60 A" in bad_6_60c[0]["message"]

    # 6 AWG Cu @ 75 C = 65 A -> next standard 240.6(A) size is 70 A (legal); 80 A fails.
    assert _protection_rows(_branch_session("70A", "6 AWG", breaker_props={"termination_c": 75})) == []
    assert len(_protection_rows(_branch_session("80A", "6 AWG", breaker_props={"termination_c": 75}))) == 1

    # 8 AWG Cu: 40 A @ 60 C and 50 A @ 75 C already match standard 240.6(A) ratings
    # (no bump to 45 A or 60 A); 4 AWG @ 75 C (85 A -> 90 A) and 3 AWG @ 60 C (85 A -> 90 A) do round up.
    assert _protection_rows(_branch_session("40A", "8 AWG")) == []
    assert len(_protection_rows(_branch_session("45A", "8 AWG"))) == 1
    assert _protection_rows(_branch_session("50A", "8 AWG", breaker_props={"termination_c": 75})) == []
    assert len(_protection_rows(_branch_session("60A", "8 AWG", breaker_props={"termination_c": 75}))) == 1
    assert _protection_rows(_branch_session("90A", "4 AWG", breaker_props={"termination_c": 75})) == []
    assert len(_protection_rows(_branch_session("100A", "4 AWG", breaker_props={"termination_c": 75}))) == 1
    assert _protection_rows(_branch_session("90A", "3 AWG")) == []
    assert len(_protection_rows(_branch_session("100A", "3 AWG"))) == 1

    # 10 AWG never rounds up under NEC 240.4(D), even at 75 C (35 A table ampacity).
    assert _protection_rows(_branch_session("30A", "10 AWG")) == []
    assert len(_protection_rows(_branch_session("35A", "10 AWG"))) == 1
    assert len(_protection_rows(_branch_session("35A", "10 AWG", breaker_props={"termination_c": 75}))) == 1


def test_nec_240_4_g_motor_branch_exempt_but_ordinary_branch_checked() -> None:
    # A sized_by=nec-430 tag alone on a non-motor branch does NOT blanket-exempt the breaker.
    sized = _branch_session("20A", "14 AWG", breaker_props={"sized_by": "nec-430"})
    assert len(_protection_rows(sized)) == 1

    # Motor branch circuit through contactor + overload feeding a motor is exempt per Art. 430.
    motor_branch = Session.create("Motor Branch")
    motor_branch.place(
        "nema.breakers.mcb_3p_32a",
        ref="CB1",
        x=20,
        y=20,
        properties={"In": "25A", "sized_by": "nec-430", "ocpd_max_a": 30},
    )
    motor_branch.place("nema.contactors.ac3_9a", ref="M1", x=20, y=90)
    motor_branch.place("nema.protection.overload", ref="OL1", x=20, y=180)
    motor_branch.place("nema.loads.motor_3ph", ref="MTR1", x=20, y=250)
    w1 = motor_branch.wire("CB1.2", "M1.L1", net="L1")
    w2 = motor_branch.wire("M1.T1", "OL1.T1", net="T1")
    w3 = motor_branch.wire("OL1.2", "MTR1.T1", net="U1")
    for w in (w1, w2, w3):
        w.gauge = "14 AWG"
    assert _protection_rows(motor_branch) == []

    # Ordinary switched branch circuit (breaker -> contactor -> load, no overload/Art. 430) IS checked.
    ordinary = Session.create("Ordinary Contactor")
    ordinary.place("nema.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, properties={"In": "20A"})
    ordinary.place("nema.contactors.ac3_9a", ref="M1", x=20, y=90)
    ordinary.place("nema.terminals.feed_through", ref="TB1-1", x=20, y=180)
    w_in = ordinary.wire("CB1.2", "M1.L1", net="L1")
    w_out = ordinary.wire("M1.T1", "TB1-1.A", net="T1")
    w_in.gauge = "12 AWG"
    w_out.gauge = "14 AWG"
    rows = _protection_rows(ordinary)
    assert len(rows) == 1
    assert rows[0]["ref"] == "CB1"
    assert rows[0]["target"] == w_out.id


def test_pole_pair_traversal_through_terminal_disconnect_contactor_overload() -> None:
    # Chain: CB1 (20 A) -> TB1 (A->B) -> DISC1 (L1->T1) -> K1 (L1->T1) -> OL1 (T1->2) -> TB2 (non-motor).
    # Upstream wires are 12 AWG (OK for 20 A); final wire past all devices is 14 AWG (15 A -> flags!).
    s = Session.create("Chain")
    s.place("nema.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, properties={"In": "20A"})
    s.place("nema.terminals.feed_through", ref="TB1-1", x=80, y=20)
    s.place("nema.protection.disconnect_3p", ref="DISC1", x=140, y=20)
    s.place("nema.contactors.ac3_9a", ref="K1", x=200, y=20)
    s.place("nema.protection.overload", ref="OL1", x=260, y=20)
    s.place("nema.terminals.feed_through", ref="TB2-1", x=320, y=20)
    w1 = s.wire("CB1.2", "TB1-1.A", net="L1A")
    w2 = s.wire("TB1-1.B", "DISC1.L1", net="L1B")
    w3 = s.wire("DISC1.T1", "K1.L1", net="L1C")
    w4 = s.wire("K1.T1", "OL1.T1", net="L1D")
    w5 = s.wire("OL1.2", "TB2-1.A", net="L1E")
    for w in (w1, w2, w3, w4):
        w.gauge = "12 AWG"
    w5.gauge = "14 AWG"
    rows = _protection_rows(s)
    assert len(rows) == 1
    assert rows[0]["ref"] == "CB1"
    assert rows[0]["target"] == w5.id

    # Wire past a terminal block alone is checked.
    tb = Session.create("TerminalOnly")
    tb.place("nema.breakers.mcb_1p_16a", ref="CB1", x=20, y=20, properties={"In": "20A"})
    tb.place("iec.terminals.feed_through", ref="X1-1", x=20, y=90)
    tb.place("iec.terminals.feed_through", ref="X1-2", x=20, y=150)
    wa = tb.wire("CB1.2", "X1-1.A", net="L1")
    wb = tb.wire("X1-1.B", "X1-2.A", net="L1B")
    wa.gauge = "12 AWG"
    wb.gauge = "14 AWG"
    tb_rows = _protection_rows(tb)
    assert len(tb_rows) == 1
    assert tb_rows[0]["ref"] == "CB1"
    assert tb_rows[0]["target"] == wb.id


def test_traversal_does_not_cross_poles() -> None:
    # CB1 (20 A) feeds pole 1 of K1 (L1->T1, 12 AWG).
    # CB2 (15 A) feeds pole 2 of K1 (L2->T2, 14 AWG).
    # Neither should flag because pole 1 (20 A) must not cross into pole 2 (14 AWG).
    s = Session.create("NoCrossPole")
    s.place("nema.breakers.mcb_1p_16a", ref="CB1", x=20, y=20, properties={"In": "20A"})
    s.place("nema.breakers.mcb_1p_16a", ref="CB2", x=60, y=20, properties={"In": "15A"})
    s.place("nema.contactors.ac3_9a", ref="K1", x=20, y=100)
    s.place("nema.terminals.feed_through", ref="TB1-1", x=20, y=200)
    s.place("nema.terminals.feed_through", ref="TB1-2", x=60, y=200)
    w1 = s.wire("CB1.2", "K1.L1", net="L1")
    w2 = s.wire("K1.T1", "TB1-1.A", net="T1")
    w3 = s.wire("CB2.2", "K1.L2", net="L2")
    w4 = s.wire("K1.T2", "TB1-2.A", net="T2")
    w1.gauge = "12 AWG"
    w2.gauge = "12 AWG"
    w3.gauge = "14 AWG"
    w4.gauge = "14 AWG"
    assert _protection_rows(s) == []


def test_traversal_stops_at_next_ocpd() -> None:
    # Upstream CB1 (60 A) -> 4 AWG -> downstream CB2 (15 A) -> 14 AWG -> TB1.
    # CB1 must stop at CB2 and must NOT flag the 14 AWG wire or CB2 itself.
    s = Session.create("StopAtNextOCPD")
    s.place("nema.breakers.mccb_3p_100a", ref="CB1", x=20, y=20, properties={"In": "60A"})
    s.place("nema.breakers.mcb_1p_16a", ref="CB2", x=20, y=100, properties={"In": "15A"})
    s.place("nema.terminals.feed_through", ref="TB1-1", x=20, y=180)
    w_feeder = s.wire("CB1.2", "CB2.1", net="FEED")
    w_branch = s.wire("CB2.2", "TB1-1.A", net="BR")
    w_feeder.gauge = "4 AWG"
    w_branch.gauge = "14 AWG"
    assert _protection_rows(s) == []

    # Now make CB2 20 A on that same 14 AWG branch wire: ONLY CB2 should flag w_branch.
    s.set_component_properties("CB2", {"In": "20A"})
    rows = _protection_rows(s)
    assert len(rows) == 1
    assert rows[0]["ref"] == "CB2"
    assert rows[0]["target"] == w_branch.id

    # A breaker ahead of a VFD or PSU must not compare breaker rating against drive/PSU Iout.
    vfd_s = Session.create("BreakerAheadOfVFD")
    vfd_s.place("nema.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, properties={"In": "20A"})
    vfd_s.place("nema.drives.vfd_1k5", ref="VFD1", x=20, y=100)
    w_vfd = vfd_s.wire("CB1.2", "VFD1.L1", net="L1")
    w_vfd.gauge = "12 AWG"
    assert _protection_rows(vfd_s) == []


def _motor_branch_with_breaker(amps: str = "25A") -> tuple[Session, tuple[str, str, str]]:
    s = Session.create("MotorBranchTaps")
    s.place(
        "nema.breakers.mcb_3p_32a",
        ref="CB1",
        x=20,
        y=20,
        properties={"In": amps, "sized_by": "nec-430", "ocpd_max_a": 30},
    )
    s.place("nema.contactors.ac3_9a", ref="M1", x=20, y=90)
    s.place("nema.protection.overload", ref="OL1", x=20, y=180)
    s.place("nema.loads.motor_3ph", ref="MTR1", x=20, y=250)
    w1 = s.wire("CB1.2", "M1.L1", net="L1")
    w2 = s.wire("M1.T1", "OL1.T1", net="T1")
    w3 = s.wire("OL1.2", "MTR1.T1", net="U1")
    for w in (w1, w2, w3):
        w.gauge = "14 AWG"
    return s, (w1.id, w2.id, w3.id)


def test_motor_exemption_flags_taps_and_second_loads_not_motor_path() -> None:
    # (4) Clean motor branch path stays exempt.
    clean, _m_ids = _motor_branch_with_breaker("25A")
    assert _protection_rows(clean) == []

    # (1) 18 AWG tap at contactor M1.L1 is flagged; motor branch wires remain exempt.
    tap_m1, m_ids = _motor_branch_with_breaker("25A")
    tap_m1.place("nema.terminals.feed_through", ref="TB_TAP", x=120, y=90)
    w_tap_m1 = tap_m1.wire("M1.L1", "TB_TAP.A", net="TAP1")
    w_tap_m1.gauge = "18 AWG"
    rows = _protection_rows(tap_m1)
    assert len(rows) == 1
    assert rows[0]["ref"] == "CB1"
    assert rows[0]["target"] == w_tap_m1.id
    assert rows[0]["target"] not in m_ids

    # Control-circuit tap at M1.L1 to contactor coil (NEC 430.72(B)): 18 AWG on 25 A is flagged.
    ctrl_tap_18, _ = _motor_branch_with_breaker("25A")
    w_ctrl_18 = ctrl_tap_18.wire("M1.L1", "M1.A1", net="CTRL_TAP")
    w_ctrl_18.gauge = "18 AWG"
    rows_ctrl_18 = _protection_rows(ctrl_tap_18)
    assert len(rows_ctrl_18) == 1
    assert rows_ctrl_18[0]["target"] == w_ctrl_18.id
    assert "430.72" in rows_ctrl_18[0]["message"]

    # Control-circuit tap at M1.L1: 14 AWG on 50 A motor breaker exceeds 430.72(B) Col C (45 A).
    ctrl_tap_14, _ = _motor_branch_with_breaker("50A")
    w_ctrl_14 = ctrl_tap_14.wire("M1.L1", "M1.A1", net="CTRL_TAP")
    w_ctrl_14.gauge = "14 AWG"
    rows_ctrl_14 = _protection_rows(ctrl_tap_14)
    assert len(rows_ctrl_14) == 1
    assert rows_ctrl_14[0]["target"] == w_ctrl_14.id
    assert "430.72" in rows_ctrl_14[0]["message"]

    # (2) 18 AWG tap at the overload (line side OL1.T1 and load side OL1.2) is flagged.
    tap_ol_in, _ = _motor_branch_with_breaker("25A")
    tap_ol_in.place("nema.terminals.feed_through", ref="TB_OL1", x=120, y=180)
    w_ol_in = tap_ol_in.wire("OL1.T1", "TB_OL1.A", net="TAP_OL_IN")
    w_ol_in.gauge = "18 AWG"
    rows_ol_in = _protection_rows(tap_ol_in)
    assert len(rows_ol_in) == 1
    assert rows_ol_in[0]["target"] == w_ol_in.id

    tap_ol_out, _ = _motor_branch_with_breaker("25A")
    tap_ol_out.place("nema.terminals.feed_through", ref="TB_OL2", x=120, y=210)
    w_ol_out = tap_ol_out.wire("OL1.2", "TB_OL2.A", net="TAP_OL_OUT")
    w_ol_out.gauge = "18 AWG"
    rows_ol_out = _protection_rows(tap_ol_out)
    assert len(rows_ol_out) == 1
    assert rows_ol_out[0]["target"] == w_ol_out.id

    # (3) Second non-motor load on the same breaker is flagged when undersized.
    second_load, m_ids2 = _motor_branch_with_breaker("25A")
    second_load.place("nema.terminals.feed_through", ref="TB_AUX", x=140, y=60)
    w_second = second_load.wire("CB1.4", "TB_AUX.A", net="AUX_L2")
    w_second.gauge = "14 AWG"
    rows_second = _protection_rows(second_load)
    assert len(rows_second) == 1
    assert rows_second[0]["ref"] == "CB1"
    assert rows_second[0]["target"] == w_second.id
    assert rows_second[0]["target"] not in m_ids2


def test_parse_nec_gauge_suffixed_copper_strings() -> None:
    # Suffixed copper gauge strings parse cleanly instead of reporting unknown.
    assert _protection_rows(_branch_session("15A", "14 AWG Cu")) == []
    bad_14_cu = _protection_rows(_branch_session("20A", "14 AWG Cu"))
    assert len(bad_14_cu) == 1
    assert bad_14_cu[0]["severity"] == "warning"
    assert "15 A" in bad_14_cu[0]["message"]

    assert _protection_rows(_branch_session("20A", "12 AWG THHN")) == []
    bad_12_thhn = _protection_rows(_branch_session("25A", "12 AWG THHN"))
    assert len(bad_12_thhn) == 1
    assert bad_12_thhn[0]["severity"] == "warning"
    assert "20 A" in bad_12_thhn[0]["message"]

    assert _protection_rows(_branch_session("30A", "10 AWG Cu THWN-2")) == []
    assert len(_protection_rows(_branch_session("35A", "10 AWG Cu THWN-2"))) == 1

    assert _protection_rows(_branch_session("60A", "6 AWG Cu THHN")) == []
    assert len(_protection_rows(_branch_session("70A", "6 AWG Cu THHN"))) == 1

    assert _protection_rows(_branch_session("250A", "4/0 AWG Cu")) == []
    assert _protection_rows(_branch_session("300A", "250 kcmil THHN")) == []

    # Aluminum strings must not be silently evaluated with copper ampacities.
    al_rows = _protection_rows(_branch_session("20A", "12 AWG Al"))
    assert len(al_rows) == 1
    assert al_rows[0]["severity"] == "info"
    assert "not evaluated" in al_rows[0]["message"].lower()


def test_unknown_and_unset_wire_gauges() -> None:
    # No gauge set -> no finding.
    unset = _branch_session("20A", "")
    assert _protection_rows(unset) == []

    # Present but unparsed gauge -> info finding "not evaluated".
    unknown = _branch_session("20A", "TBD-custom")
    rows = _protection_rows(unknown)
    assert len(rows) == 1
    assert rows[0]["severity"] == "info"
    assert rows[0]["ref"] == "CB1"
    assert "not evaluated" in rows[0]["message"].lower()
    assert "TBD-custom" in rows[0]["message"]

    # Out-of-table numeric AWG -> info finding "not evaluated".
    bad_awg = _branch_session("20A", "99 AWG")
    rows_awg = _protection_rows(bad_awg)
    assert len(rows_awg) == 1
    assert rows_awg[0]["severity"] == "info"
    assert "not evaluated" in rows_awg[0]["message"].lower()
