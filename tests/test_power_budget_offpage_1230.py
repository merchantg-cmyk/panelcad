"""Cross-sheet off-page connectivity regression tests for control power budget."""

from __future__ import annotations

import pytest

from panelcad import Session


def _new_session(title: str, standard: str) -> Session:
    session = Session.create(title)
    style = "iec" if standard == "IEC" else "ladder"
    session.set_title_block(standard=standard, drawing_style=style)
    return session


def _ids_for(standard: str) -> dict[str, str]:
    if standard == "IEC":
        return {
            "psu": "iec.power.psu_24v_5a",
            "xfmr": "iec.power.control_transformer",
            "breaker": "iec.breakers.mcb_1p_16a",
            "fan": "iec.loads.fan_24v",
            "sensor": "iec.sensors.prox_24v",
            "coil": "iec.contactors.coil",
            "terminal": "iec.terminals.feed_through",
        }
    return {
        "psu": "nema.power.psu_24v_5a",
        "xfmr": "nema.power.control_transformer",
        "breaker": "nema.breakers.mcb_1p_16a",
        "fan": "nema.loads.fan_24v",
        "sensor": "nema.sensors.prox_24v",
        "coil": "nema.contactors.coil",
        "terminal": "nema.terminals.feed_through",
    }


def _supply_by_ref(report: dict, ref: str) -> dict:
    return next(row for row in report["supplies"] if row["ref"] == ref)


def _check_ids_for_ref(session: Session, ref: str) -> set[str]:
    return {
        row["check"]
        for row in session.design_checks()
        if row["ref"] == ref and str(row["check"]).startswith("control_power_")
    }


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_single_load_on_second_sheet_via_offpage_arrows(standard: str) -> None:
    lib = _ids_for(standard)
    session = _new_session(f"Single offpage load ({standard})", standard)
    session.add_sheet("loads", "Remote Loads", kind="schematic")

    session.place(lib["psu"], ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place(lib["breaker"], ref="Q1", x=110.0, y=30.0, sheet_id="main", snap=False)
    session.place(lib["sensor"], ref="PX1", x=180.0, y=80.0, sheet_id="main", snap=False)
    session.place(lib["fan"], ref="FAN1", x=160.0, y=40.0, sheet_id="loads", snap=False)

    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    session.wire("Q1.2", "PX1.Lplus", net="24V", sheet_id="main")
    session.wire("PS1.minus", "PX1.M", net="0V", sheet_id="main")
    session.wire("Q1.2", "FAN1.Lplus", net="24V", sheet_id="main", to_sheet="loads")
    session.wire("PS1.minus", "FAN1.M", net="0V", sheet_id="main", to_sheet="loads")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("PX1", power_w=50.0, sheet_id="main")
    session.set_power_estimate("FAN1", power_w=50.0, sheet_id="loads")

    report = session.power_budget()
    assert report["failed"] is True
    supply = _supply_by_ref(report, "PS1")
    assert supply["kind"] == "dc"
    assert supply["rating_w"] == pytest.approx(120.0)
    assert supply["margin"] == pytest.approx(0.8)
    assert supply["limit_w"] == pytest.approx(96.0)
    assert supply["steady_w"] == pytest.approx(100.0)
    assert supply["steady_a"] == pytest.approx(100.0 / 24.0, rel=1e-3)
    assert supply["ok_margin"] is False
    assert supply["ok_protection"] is False
    assert supply["suggestion"]["catalog"] == "1606-XLE240E"

    loads_by_ref = {row["ref"]: row for row in supply["loads"]}
    assert set(loads_by_ref) == {"PX1", "FAN1"}
    assert loads_by_ref["PX1"]["sheet"] == "main"
    assert loads_by_ref["PX1"]["steady_w"] == pytest.approx(50.0)
    assert loads_by_ref["FAN1"]["sheet"] == "loads"
    assert loads_by_ref["FAN1"]["steady_w"] == pytest.approx(50.0)

    prot = next(row for row in supply["protection"] if row["ref"] == "Q1")
    assert prot["ok"] is False
    assert prot["current_a"] == pytest.approx(100.0 / 24.0, rel=1e-3)
    assert "FAN1" in prot["message"]
    assert "PX1" in prot["message"]

    checks = _check_ids_for_ref(session, "PS1")
    assert "control_power_margin" in checks
    assert "control_power_protection" in checks


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_all_loads_on_second_sheet_via_offpage_arrows(standard: str) -> None:
    lib = _ids_for(standard)
    session = _new_session(f"All loads on second sheet ({standard})", standard)
    session.add_sheet("loads", "Remote Loads", kind="schematic")

    session.place(lib["psu"], ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place(lib["breaker"], ref="Q1", x=110.0, y=30.0, sheet_id="main", snap=False)
    session.place(lib["fan"], ref="FAN1", x=160.0, y=40.0, sheet_id="loads", snap=False)
    session.place(lib["sensor"], ref="PX1", x=160.0, y=100.0, sheet_id="loads", snap=False)

    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    session.wire("Q1.2", "FAN1.Lplus", net="24V", sheet_id="main", to_sheet="loads")
    session.wire("PS1.minus", "FAN1.M", net="0V", sheet_id="main", to_sheet="loads")
    session.wire("Q1.2", "PX1.Lplus", net="24V", sheet_id="main", to_sheet="loads")
    session.wire("PS1.minus", "PX1.M", net="0V", sheet_id="main", to_sheet="loads")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("FAN1", power_w=60.0, sheet_id="loads")
    session.set_power_estimate("PX1", power_w=60.0, sheet_id="loads")

    report = session.power_budget()
    assert report["failed"] is True
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(120.0)
    assert supply["steady_a"] == pytest.approx(5.0)
    assert supply["margin"] == pytest.approx(0.8)
    assert supply["limit_w"] == pytest.approx(96.0)
    assert supply["ok_margin"] is False
    assert supply["ok_protection"] is False
    assert supply["suggestion"]["catalog"] == "1606-XLE240E"

    loads_by_ref = {row["ref"]: row for row in supply["loads"]}
    assert set(loads_by_ref) == {"FAN1", "PX1"}
    assert all(row["sheet"] == "loads" for row in loads_by_ref.values())

    prot = next(row for row in supply["protection"] if row["ref"] == "Q1")
    assert prot["ok"] is False
    assert prot["current_a"] == pytest.approx(5.0)

    checks = _check_ids_for_ref(session, "PS1")
    assert "control_power_margin" in checks
    assert "control_power_protection" in checks


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_three_sheet_chained_offpage_links_with_intermediate_hop(standard: str) -> None:
    lib = _ids_for(standard)
    session = _new_session(f"Three-sheet chain ({standard})", standard)
    session.add_sheet("mid", "Distribution", kind="schematic")
    session.add_sheet("far", "Field Loads", kind="schematic")

    session.place(lib["psu"], ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place(lib["breaker"], ref="Q1", x=110.0, y=30.0, sheet_id="main", snap=False)
    session.place(lib["terminal"], ref="X1", x=120.0, y=40.0, sheet_id="mid", snap=False)
    session.place(lib["terminal"], ref="X2", x=120.0, y=90.0, sheet_id="mid", snap=False)
    session.place(lib["sensor"], ref="PX1", x=200.0, y=40.0, sheet_id="mid", snap=False)
    session.place(lib["fan"], ref="FAN1", x=160.0, y=40.0, sheet_id="far", snap=False)

    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    # Hop 1: main -> mid
    session.wire("Q1.2", "X1.A", net="24V", sheet_id="main", to_sheet="mid")
    session.wire("PS1.minus", "X2.A", net="0V", sheet_id="main", to_sheet="mid")
    # Mid-sheet local load
    session.wire("X1.B", "PX1.Lplus", net="24V", sheet_id="mid")
    session.wire("X2.B", "PX1.M", net="0V", sheet_id="mid")
    # Hop 2: mid -> far (distinct link pair)
    session.wire("X1.B", "FAN1.Lplus", net="24V", sheet_id="mid", to_sheet="far")
    session.wire("X2.B", "FAN1.M", net="0V", sheet_id="mid", to_sheet="far")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("PX1", power_w=35.0, sheet_id="mid")
    session.set_power_estimate("FAN1", power_w=65.0, sheet_id="far")

    report = session.power_budget()
    assert report["failed"] is True
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(100.0)
    assert supply["steady_a"] == pytest.approx(100.0 / 24.0, rel=1e-3)
    assert supply["margin"] == pytest.approx(0.8)
    assert supply["ok_margin"] is False
    assert supply["ok_protection"] is False

    loads_by_ref = {row["ref"]: row for row in supply["loads"]}
    assert set(loads_by_ref) == {"PX1", "FAN1"}
    assert loads_by_ref["PX1"]["sheet"] == "mid"
    assert loads_by_ref["FAN1"]["sheet"] == "far"

    prot = next(row for row in supply["protection"] if row["ref"] == "Q1")
    assert prot["ok"] is False
    assert prot["current_a"] == pytest.approx(100.0 / 24.0, rel=1e-3)

    checks = _check_ids_for_ref(session, "PS1")
    assert "control_power_margin" in checks
    assert "control_power_protection" in checks


def test_three_sheet_chain_through_junction_and_shared_link() -> None:
    session = _new_session("Three-sheet junction and shared link", "IEC")
    session.add_sheet("mid", "Relay Sheet", kind="schematic")
    session.add_sheet("far", "End Sheet", kind="schematic")

    session.place("iec.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=100.0, y=30.0, sheet_id="main", snap=False)
    session.place(
        "iec.connection.offpage",
        ref="OP1",
        x=200.0,
        y=30.0,
        sheet_id="main",
        snap=False,
        properties={"link": "chain-hop-1-hot", "role": "to", "dest_sheet": "mid"},
    )
    session.place(
        "iec.connection.offpage",
        ref="OP2",
        x=200.0,
        y=70.0,
        sheet_id="main",
        snap=False,
        properties={"link": "chain-shared-ret", "role": "to", "dest_sheet": "mid"},
    )
    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    session.wire("Q1.2", "OP1.A", net="24V", sheet_id="main")
    session.wire("PS1.minus", "OP2.A", net="0V", sheet_id="main")

    # Middle sheet relays hot through a junction to a second link, and shares the return link.
    session.place(
        "iec.connection.offpage_from",
        ref="OP1",
        x=40.0,
        y=30.0,
        sheet_id="mid",
        snap=False,
        properties={"link": "chain-hop-1-hot", "role": "from", "dest_sheet": "main"},
    )
    session.place("iec.connection.junction", ref="J1", x=120.0, y=33.0, sheet_id="mid", snap=False)
    session.place(
        "iec.connection.offpage",
        ref="OP3",
        x=200.0,
        y=30.0,
        sheet_id="mid",
        snap=False,
        properties={"link": "chain-hop-2-hot", "role": "to", "dest_sheet": "far"},
    )
    session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=40.0,
        y=80.0,
        sheet_id="mid",
        snap=False,
        properties={"link": "chain-shared-ret", "role": "from", "dest_sheet": "main"},
    )
    session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=70.0, sheet_id="mid", snap=False)
    session.wire("OP1.A", "J1.W", net="24V", sheet_id="mid")
    session.wire("J1.E", "OP3.A", net="24V", sheet_id="mid")
    session.wire("J1.S", "FAN1.Lplus", net="24V", sheet_id="mid")
    session.wire("OP2.A", "FAN1.M", net="0V", sheet_id="mid")

    # Third sheet receives hop-2 hot and the same shared return link across all three sheets.
    session.place(
        "iec.connection.offpage_from",
        ref="OP1",
        x=40.0,
        y=30.0,
        sheet_id="far",
        snap=False,
        properties={"link": "chain-hop-2-hot", "role": "from", "dest_sheet": "mid"},
    )
    session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=40.0,
        y=80.0,
        sheet_id="far",
        snap=False,
        properties={"link": "chain-shared-ret", "role": "from", "dest_sheet": "main"},
    )
    session.place("iec.loads.fan_24v", ref="FAN2", x=140.0, y=40.0, sheet_id="far", snap=False)
    session.wire("OP1.A", "FAN2.Lplus", net="24V", sheet_id="far")
    session.wire("OP2.A", "FAN2.M", net="0V", sheet_id="far")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("FAN1", power_w=45.0, sheet_id="mid")
    session.set_power_estimate("FAN2", power_w=55.0, sheet_id="far")

    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(100.0)
    assert supply["ok_margin"] is False
    assert supply["ok_protection"] is False
    assert {(row["ref"], row["sheet"]) for row in supply["loads"]} == {
        ("FAN1", "mid"),
        ("FAN2", "far"),
    }
    checks = _check_ids_for_ref(session, "PS1")
    assert "control_power_margin" in checks
    assert "control_power_protection" in checks


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_ac_transformer_inrush_and_steady_across_sheets(standard: str) -> None:
    lib = _ids_for(standard)
    session = _new_session(f"AC transformer offpage inrush ({standard})", standard)
    session.add_sheet("coils", "Control Coils", kind="schematic")

    session.place(lib["xfmr"], ref="T1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.assign_part("T1", "9070T100D23")

    for idx in range(7):
        ref = f"K{idx + 1}"
        session.place(lib["coil"], ref=ref, x=140.0, y=20.0 + idx * 18.0, sheet_id="coils", snap=False)
        session.assign_part(ref, "100-C09KJ10")

    session.wire("T1.X1", "K1.A1", net="120V", sheet_id="main", to_sheet="coils")
    session.wire("T1.X2", "K1.A2", net="120V_N", sheet_id="main", to_sheet="coils")
    for idx in range(1, 7):
        prev_ref = f"K{idx}"
        curr_ref = f"K{idx + 1}"
        session.wire(f"{prev_ref}.A1", f"{curr_ref}.A1", net="120V", sheet_id="coils")
        session.wire(f"{prev_ref}.A2", f"{curr_ref}.A2", net="120V_N", sheet_id="coils")

    report = session.power_budget()
    assert report["failed"] is True
    supply = _supply_by_ref(report, "T1")
    assert supply["kind"] == "ac"
    assert supply["rating_va"] == pytest.approx(100.0)
    assert supply["steady_va"] == pytest.approx(66.5)
    assert supply["steady_w"] == pytest.approx(18.9)
    assert supply["inrush_va"] == pytest.approx(525.0)
    assert supply["inrush_limit_va"] == pytest.approx(499.0)
    assert supply["margin"] == pytest.approx(0.8)
    assert supply["ok_margin"] is True
    assert supply["ok_inrush"] is False
    assert supply["suggestion"]["catalog"] == "9070T150D23"
    assert len(supply["loads"]) == 7
    assert all(row["sheet"] == "coils" for row in supply["loads"])

    checks = _check_ids_for_ref(session, "T1")
    assert "control_power_inrush" in checks
    assert "control_power_margin" not in checks


def test_non_matching_offpage_links_do_not_bridge_unrelated_sheets() -> None:
    session = _new_session("Mismatched offpage links", "IEC")
    session.add_sheet("other", "Unrelated Sheet", kind="schematic")

    session.place("iec.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=100.0, y=30.0, sheet_id="main", snap=False)
    session.place("iec.sensors.prox_24v", ref="PX1", x=150.0, y=90.0, sheet_id="main", snap=False)
    session.place(
        "iec.connection.offpage",
        ref="OP1",
        x=220.0,
        y=30.0,
        sheet_id="main",
        snap=False,
        properties={"link": "circuit-a-hot", "tag": "24V", "role": "to"},
    )
    session.place(
        "iec.connection.offpage",
        ref="OP2",
        x=220.0,
        y=70.0,
        sheet_id="main",
        snap=False,
        properties={"link": "circuit-a-ret", "tag": "0V", "role": "to"},
    )
    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    session.wire("Q1.2", "PX1.Lplus", net="24V", sheet_id="main")
    session.wire("PS1.minus", "PX1.M", net="0V", sheet_id="main")
    session.wire("Q1.2", "OP1.A", net="24V", sheet_id="main")
    session.wire("PS1.minus", "OP2.A", net="0V", sheet_id="main")

    # Same ref ids, same net names, same tags, same symbol types, but DIFFERENT links.
    session.place(
        "iec.connection.offpage_from",
        ref="OP1",
        x=40.0,
        y=30.0,
        sheet_id="other",
        snap=False,
        properties={"link": "circuit-b-hot", "tag": "24V", "role": "from"},
    )
    session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=40.0,
        y=70.0,
        sheet_id="other",
        snap=False,
        properties={"link": "circuit-b-ret", "tag": "0V", "role": "from"},
    )
    session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=40.0, sheet_id="other", snap=False)
    session.wire("OP1.A", "FAN1.Lplus", net="24V", sheet_id="other")
    session.wire("OP2.A", "FAN1.M", net="0V", sheet_id="other")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("PX1", power_w=20.0, sheet_id="main")
    session.set_power_estimate("FAN1", power_w=90.0, sheet_id="other")

    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(20.0)
    assert supply["ok_margin"] is True
    assert supply["ok_protection"] is True
    assert [row["ref"] for row in supply["loads"]] == ["PX1"]
    assert _check_ids_for_ref(session, "PS1") == set()


def test_unlinked_offpage_arrows_do_not_bridge_unrelated_sheets() -> None:
    session = _new_session("Unlinked offpage arrows", "NEMA/ANSI")
    session.add_sheet("other", "Unrelated Sheet", kind="schematic")

    session.place("nema.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place("nema.breakers.mcb_1p_16a", ref="Q1", x=100.0, y=30.0, sheet_id="main", snap=False)
    session.place(
        "iec.connection.offpage_ref",
        ref="OP1",
        x=200.0,
        y=30.0,
        sheet_id="main",
        snap=False,
        properties={"tag": "24V", "callout": "24V"},
    )
    session.place(
        "iec.connection.offpage",
        ref="OP2",
        x=200.0,
        y=70.0,
        sheet_id="main",
        snap=False,
        properties={"link": "", "tag": "0V", "callout": "0V"},
    )
    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    session.wire("Q1.2", "OP1.A", net="24V", sheet_id="main")
    session.wire("PS1.minus", "OP2.A", net="0V", sheet_id="main")

    session.place(
        "iec.connection.offpage_ref",
        ref="OP1",
        x=40.0,
        y=30.0,
        sheet_id="other",
        snap=False,
        properties={"tag": "24V", "callout": "24V"},
    )
    session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=40.0,
        y=70.0,
        sheet_id="other",
        snap=False,
        properties={"link": "   ", "tag": "0V", "callout": "0V"},
    )
    session.place("nema.loads.fan_24v", ref="FAN1", x=140.0, y=40.0, sheet_id="other", snap=False)
    session.wire("OP1.A", "FAN1.Lplus", net="24V", sheet_id="other")
    session.wire("OP2.A", "FAN1.M", net="0V", sheet_id="other")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("FAN1", power_w=100.0, sheet_id="other")

    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(0.0)
    assert supply["ok_margin"] is True
    assert supply["ok_protection"] is True
    assert supply["loads"] == []
    assert _check_ids_for_ref(session, "PS1") == set()


def test_separate_supplies_with_distinct_offpage_links_stay_isolated() -> None:
    session = _new_session("Two isolated offpage circuits", "IEC")
    session.add_sheet("s2", "Branch A", kind="schematic")
    session.add_sheet("s3", "Supply B", kind="schematic")
    session.add_sheet("s4", "Branch B", kind="schematic")

    # Circuit A: PS1 (120 W) -> FAN1 (30 W) on s2 -> healthy
    session.place("iec.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=40.0, sheet_id="s2", snap=False)
    session.wire("PS1.plus", "FAN1.Lplus", net="24V", sheet_id="main", to_sheet="s2")
    session.wire("PS1.minus", "FAN1.M", net="0V", sheet_id="main", to_sheet="s2")
    session.assign_part("PS1", "1606-XLE120E")
    session.set_power_estimate("FAN1", power_w=30.0, sheet_id="s2")

    # Circuit B: PS2 (120 W) -> FAN2 (100 W) on s4 -> overloaded
    session.place("iec.power.psu_24v_5a", ref="PS2", x=40.0, y=40.0, sheet_id="s3", snap=False)
    session.place("iec.loads.fan_24v", ref="FAN2", x=140.0, y=40.0, sheet_id="s4", snap=False)
    session.wire("PS2.plus", "FAN2.Lplus", net="24V", sheet_id="s3", to_sheet="s4")
    session.wire("PS2.minus", "FAN2.M", net="0V", sheet_id="s3", to_sheet="s4")
    session.assign_part("PS2", "1606-XLE120E")
    session.set_power_estimate("FAN2", power_w=100.0, sheet_id="s4")

    report = session.power_budget()
    ps1 = _supply_by_ref(report, "PS1")
    ps2 = _supply_by_ref(report, "PS2")

    assert ps1["steady_w"] == pytest.approx(30.0)
    assert ps1["ok_margin"] is True
    assert [(row["ref"], row["sheet"]) for row in ps1["loads"]] == [("FAN1", "s2")]
    assert _check_ids_for_ref(session, "PS1") == set()

    assert ps2["steady_w"] == pytest.approx(100.0)
    assert ps2["ok_margin"] is False
    assert [(row["ref"], row["sheet"]) for row in ps2["loads"]] == [("FAN2", "s4")]
    assert "control_power_margin" in _check_ids_for_ref(session, "PS2")


def test_partial_offpage_link_with_mismatched_return_does_not_count_load() -> None:
    session = _new_session("Partial offpage link", "IEC")
    session.add_sheet("loads", "Loads", kind="schematic")

    session.place("iec.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0, sheet_id="main", snap=False)
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=100.0, y=30.0, sheet_id="main", snap=False)
    session.place("iec.loads.fan_24v", ref="FAN1", x=160.0, y=40.0, sheet_id="loads", snap=False)

    session.wire("PS1.plus", "Q1.1", net="24V", sheet_id="main")
    # Hot path matches via standard off-page arrows.
    session.wire("Q1.2", "FAN1.Lplus", net="24V", sheet_id="main", to_sheet="loads")
    # Return path uses mismatched link values and must remain open.
    session.place(
        "iec.connection.offpage",
        ref="OP9",
        x=220.0,
        y=80.0,
        sheet_id="main",
        snap=False,
        properties={"link": "ret-side-a", "tag": "0V", "role": "to"},
    )
    session.place(
        "iec.connection.offpage_from",
        ref="OP9",
        x=40.0,
        y=80.0,
        sheet_id="loads",
        snap=False,
        properties={"link": "ret-side-b", "tag": "0V", "role": "from"},
    )
    session.wire("PS1.minus", "OP9.A", net="0V", sheet_id="main")
    session.wire("OP9.A", "FAN1.M", net="0V", sheet_id="loads")

    session.assign_part("PS1", "1606-XLE120E")
    session.assign_part("Q1", "1489-M1C010")
    session.set_power_estimate("FAN1", power_w=100.0, sheet_id="loads")

    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")
    assert supply["steady_w"] == pytest.approx(0.0)
    assert supply["ok_margin"] is True
    assert supply["ok_protection"] is True
    assert supply["loads"] == []
    assert _check_ids_for_ref(session, "PS1") == set()

