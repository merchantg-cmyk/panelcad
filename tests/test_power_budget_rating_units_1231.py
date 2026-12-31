"""Regression tests for unit-aware rating parsing in control power budgets."""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.core.power_budget import _parse_volts
from panelcad.examples.power_budget import build_overloaded
from panelcad.library.parts import CatalogPart


def _supply_by_ref(report: dict, ref: str) -> dict:
    return next(row for row in report["supplies"] if row["ref"] == ref)


def _check_ids_for_ref(session: Session, ref: str) -> set[str]:
    return {
        row["check"]
        for row in session.design_checks()
        if row["ref"] == ref and str(row["check"]).startswith("control_power_")
    }


def _generic_ps1_overloaded(props: dict) -> Session:
    session = build_overloaded()
    comp = session.project.sheets[0].component("PS1")
    comp.properties.clear()
    comp.properties.update(props)
    return session


@pytest.mark.parametrize(
    ("rating_props", "expected_amps"),
    [
        ({"current_a": "2500 mA"}, 2.5),
        ({"current_a": "2500mA"}, 2.5),
        ({"current_a": "2500 MA"}, 2.5),
        ({"current_a": "24 VDC 2.5 A"}, 2.5),
        ({"current_a": "24vdc 2.5a"}, 2.5),
        ({"current_a": "24 VDC / 2500 mA"}, 2.5),
        ({"power_w": "0.06 kW"}, None),
        ({"power_w": "0.06kW"}, None),
        ({"power_w": "0.06 KW"}, None),
        ({"power_w": "24 VDC 0.06 kW"}, None),
        ({"power_w": "60 W"}, None),
        ({"power_w": 60}, None),
        ({"current_a": 2.5}, 2.5),
        ({"current_a": "2.5 A"}, 2.5),
        ({"Iout": "2500 mA"}, 2.5),
        ({"amps": "2500 mA"}, 2.5),
    ],
)
def test_overloaded_ps1_rating_variants_compute_60w_and_emit_margin_warning(
    rating_props: dict,
    expected_amps: float | None,
) -> None:
    session = _generic_ps1_overloaded({"Vout": "24 VDC", **rating_props})
    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")

    assert supply["kind"] == "dc"
    assert supply["voltage"] == pytest.approx(24.0)
    assert supply["rating_w"] == pytest.approx(60.0)
    assert supply["limit_w"] == pytest.approx(48.0)
    assert supply["steady_w"] == pytest.approx(100.0)
    assert supply["ok_margin"] is False
    if expected_amps is not None:
        assert supply["rating_a"] == pytest.approx(expected_amps)

    checks = _check_ids_for_ref(session, "PS1")
    assert "control_power_margin" in checks


def test_kw_supply_rating_passes_margin_when_load_is_under_limit() -> None:
    session = _generic_ps1_overloaded({"Vout": "24 VDC", "power_w": "0.06 kW"})
    session.set_power_estimate("FAN1", power_w=20.0)
    session.set_power_estimate("HMI1", power_w=20.0)

    supply = _supply_by_ref(session.power_budget(), "PS1")
    assert supply["rating_w"] == pytest.approx(60.0)
    assert supply["limit_w"] == pytest.approx(48.0)
    assert supply["steady_w"] == pytest.approx(40.0)
    assert supply["ok_margin"] is True
    assert "control_power_margin" not in _check_ids_for_ref(session, "PS1")


@pytest.mark.parametrize(
    ("prop_key", "prop_val"),
    [
        ("VA", "1 kVA"),
        ("va", "1kVA"),
        ("VA", "1 kva"),
        ("VA", "120 VAC 1 kVA"),
        ("VA", 1000),
        ("va", "1000"),
    ],
)
def test_transformer_kva_and_va_ratings_equal_1000_va(prop_key: str, prop_val: object) -> None:
    session = Session.create("Transformer VA units")
    session.place("nema.power.control_transformer", ref="T1", x=30.0, y=30.0)
    session.place("nema.contactors.coil", ref="K1", x=90.0, y=30.0)
    session.wire("T1.X1", "K1.A1")
    session.wire("K1.A2", "T1.X2")
    comp = session.project.sheets[0].component("T1")
    comp.properties.clear()
    comp.properties[prop_key] = prop_val

    supply = _supply_by_ref(session.power_budget(), "T1")
    assert supply["kind"] == "ac"
    assert supply["rating_va"] == pytest.approx(1000.0)
    assert supply["limit_va"] == pytest.approx(800.0)


def test_ac_supply_kva_rating_equals_1000_va() -> None:
    session = _generic_ps1_overloaded({"Vout": "120 VAC", "va": "1 kVA"})
    supply = _supply_by_ref(session.power_budget(), "PS1")
    assert supply["kind"] == "ac"
    assert supply["voltage"] == pytest.approx(120.0)
    assert supply["rating_va"] == pytest.approx(1000.0)
    assert supply["limit_va"] == pytest.approx(800.0)


def test_load_ratings_parse_mw_kw_ma_and_compound_strings() -> None:
    session = Session.create("Load rating units")
    session.place("nema.power.psu_24v_5a", ref="PS1", x=40.0, y=40.0)
    session.place("iec.sensors.prox_24v", ref="PX1", x=140.0, y=20.0)
    session.place("iec.sensors.prox_24v", ref="PX2", x=140.0, y=50.0)
    session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=80.0)
    session.place("iec.loads.fan_24v", ref="FAN2", x=140.0, y=110.0)
    session.place("iec.hmi.panel_7in", ref="HMI1", x=140.0, y=150.0)

    for ref in ("PX1", "PX2", "FAN1", "FAN2", "HMI1"):
        session.wire("PS1.plus", f"{ref}.Lplus", net="24V")
        session.wire("PS1.minus", f"{ref}.M", net="0V")

    sheet = session.project.sheets[0]
    sheet.component("PX1").properties.update({"power_origin": "estimate", "power_w": "500 mW"})
    sheet.component("PX2").properties.update({"power_origin": "estimate", "power_w": "500mW"})
    sheet.component("FAN1").properties.update({"power_origin": "estimate", "current_a": "250 mA"})
    sheet.component("FAN2").properties.update({"power_origin": "estimate", "current_a": "24 VDC 250mA"})
    sheet.component("HMI1").properties.update({"power_origin": "estimate", "power_w": "0.012 kW"})

    supply = _supply_by_ref(session.power_budget(), "PS1")
    loads = {row["ref"]: row for row in supply["loads"]}

    assert loads["PX1"]["steady_w"] == pytest.approx(0.5)
    assert loads["PX1"]["current_a"] == pytest.approx(0.5 / 24.0, abs=1e-4)
    assert loads["PX2"]["steady_w"] == pytest.approx(0.5)
    assert loads["FAN1"]["current_a"] == pytest.approx(0.25)
    assert loads["FAN1"]["steady_w"] == pytest.approx(6.0)
    assert loads["FAN2"]["current_a"] == pytest.approx(0.25)
    assert loads["FAN2"]["steady_w"] == pytest.approx(6.0)
    assert loads["HMI1"]["steady_w"] == pytest.approx(12.0)
    assert loads["HMI1"]["current_a"] == pytest.approx(0.5)
    assert supply["steady_w"] == pytest.approx(25.0)


def test_coil_va_and_protection_ratings_parse_units() -> None:
    ac_session = Session.create("AC coil kVA units")
    ac_session.place("nema.power.control_transformer", ref="T1", x=30.0, y=30.0)
    ac_session.place("nema.contactors.coil", ref="K1", x=100.0, y=30.0)
    ac_session.wire("T1.X1", "K1.A1")
    ac_session.wire("K1.A2", "T1.X2")
    ac_session.project.sheets[0].component("K1").properties.update(
        {
            "power_origin": "estimate",
            "coil_va_sealed": "0.05 kVA",
            "coil_va_inrush": "0.5 kVA",
        }
    )
    ac_supply = _supply_by_ref(ac_session.power_budget(), "T1")
    assert ac_supply["steady_va"] == pytest.approx(50.0)
    assert ac_supply["inrush_va"] == pytest.approx(500.0)

    dc_session = Session.create("Breaker mA units")
    dc_session.place("nema.power.psu_24v_5a", ref="PS1", x=30.0, y=30.0)
    dc_session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=90.0, y=30.0)
    dc_session.place("iec.loads.fan_24v", ref="FAN1", x=160.0, y=30.0)
    dc_session.wire("PS1.plus", "Q1.1")
    dc_session.wire("Q1.2", "FAN1.Lplus")
    dc_session.wire("PS1.minus", "FAN1.M")
    sheet = dc_session.project.sheets[0]
    sheet.component("Q1").properties["In"] = "500 mA"
    sheet.component("FAN1").properties.update({"power_origin": "estimate", "current_a": "250 mA"})

    dc_supply = _supply_by_ref(dc_session.power_budget(), "PS1")
    prot = dc_supply["protection"][0]
    assert prot["rating_a"] == pytest.approx(0.5)
    assert prot["current_a"] == pytest.approx(0.25)
    assert prot["ok"] is True

    sheet.component("Q1").properties["In"] = "24 VDC 200 mA"
    dc_supply_over = _supply_by_ref(dc_session.power_budget(), "PS1")
    prot_over = dc_supply_over["protection"][0]
    assert prot_over["rating_a"] == pytest.approx(0.2)
    assert prot_over["ok"] is False


@pytest.mark.parametrize(
    "vout_value",
    [12, 12.0, "12", " 12 ", "12 VDC", "12V DC", "12vdc", "0.012 kV DC", "2.5 A 12 VDC"],
)
def test_bare_and_unit_vout_compute_12v_and_8_3333_a(vout_value: object) -> None:
    session = _generic_ps1_overloaded({"Vout": vout_value, "power_w": 60})
    supply = _supply_by_ref(session.power_budget(), "PS1")

    assert supply["kind"] == "dc"
    assert supply["voltage"] == pytest.approx(12.0)
    assert supply["steady_w"] == pytest.approx(100.0)
    assert supply["steady_a"] == pytest.approx(8.3333)


@pytest.mark.parametrize(
    ("field_name", "field_value", "expected_voltage", "expected_kind"),
    [
        ("Vout", 12, 12.0, "dc"),
        ("Vout", "12", 12.0, "dc"),
        ("Vout", "1 kV", 1000.0, "dc"),
        ("secondary", 48, 48.0, "dc"),
        ("secondary", "0.12 kV AC", 120.0, "ac"),
        ("voltage", 48, 48.0, "dc"),
        ("voltage", "48", 48.0, "dc"),
        ("supply", 12, 12.0, "dc"),
        ("supply", "12", 12.0, "dc"),
    ],
)
def test_dedicated_voltage_fields_accept_bare_numbers_and_kv(
    field_name: str,
    field_value: object,
    expected_voltage: float,
    expected_kind: str,
) -> None:
    session = Session.create("Dedicated voltage fields")
    base_dev = session.catalog.devices["nema.power.psu_24v_5a"]
    blank_id = "test.power.psu_blank_voltage"
    session.catalog.devices[blank_id] = base_dev.model_copy(
        update={"library_id": blank_id, "properties": {}}
    )
    try:
        session.place(blank_id, ref="PS1", x=40.0, y=40.0)
        session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=40.0)
        session.wire("PS1.plus", "FAN1.Lplus")
        session.wire("PS1.minus", "FAN1.M")
        session.project.sheets[0].component("PS1").properties[field_name] = field_value
        session.set_power_estimate("FAN1", power_w=24.0)

        supply = _supply_by_ref(session.power_budget(), "PS1")
        assert supply["voltage"] == pytest.approx(expected_voltage)
        assert supply["kind"] == expected_kind
    finally:
        session.catalog.devices.pop(blank_id, None)


def test_catalog_descriptions_do_not_extract_bare_numbers_as_voltages() -> None:
    assert _parse_volts("12") == (None, "")
    assert _parse_volts("Series 4800 power module, 12 slots") == (None, "")
    assert _parse_volts("100 VA control supply") == (None, "")
    assert _parse_volts("1 kVA transformer") == (None, "")
    assert _parse_volts("Series 4800 power module, 12 VDC 5 A") == (12.0, "DC")
    assert _parse_volts("100 VA, 24 V secondary") == (24.0, "")
    assert _parse_volts("0.48 kV AC") == (480.0, "AC")

    session = Session.create("Free-text description guard")
    base_dev = session.catalog.devices["nema.power.psu_24v_5a"]
    blank_id = "test.power.psu_desc_only"
    session.catalog.devices[blank_id] = base_dev.model_copy(
        update={"library_id": blank_id, "properties": {}}
    )
    try:
        session.place(blank_id, ref="PS1", x=40.0, y=40.0)
        session.place("iec.loads.fan_24v", ref="FAN1", x=140.0, y=40.0)
        session.wire("PS1.plus", "FAN1.Lplus")
        session.wire("PS1.minus", "FAN1.M")
        session.set_power_estimate("FAN1", power_w=24.0)

        bare_desc_part = CatalogPart(
            manufacturer="Generic",
            catalog="PSU-BARE-12",
            library_id=blank_id,
            category="power.supply",
            description="Series 4800 industrial supply, 12 slots",
            verified="partial",
            source="https://example.invalid/psu-bare-12",
            power_w=60.0,
        )
        pure_num_desc_part = CatalogPart(
            manufacturer="Generic",
            catalog="PSU-NUM-12",
            library_id=blank_id,
            category="power.supply",
            description="12",
            verified="partial",
            source="https://example.invalid/psu-num-12",
            power_w=60.0,
        )
        unit_desc_part = CatalogPart(
            manufacturer="Generic",
            catalog="PSU-UNIT-12",
            library_id=blank_id,
            category="power.supply",
            description="Series 4800 industrial supply, 12 VDC 5 A",
            verified="partial",
            source="https://example.invalid/psu-unit-12",
            power_w=60.0,
        )
        session.parts.parts[bare_desc_part.key()] = bare_desc_part
        session.parts.parts[pure_num_desc_part.key()] = pure_num_desc_part
        session.parts.parts[unit_desc_part.key()] = unit_desc_part

        session.assign_part("PS1", "PSU-BARE-12")
        bare_supply = _supply_by_ref(session.power_budget(), "PS1")
        assert bare_supply["voltage"] == pytest.approx(24.0)
        assert bare_supply["steady_a"] == pytest.approx(1.0)

        session.assign_part("PS1", "PSU-NUM-12")
        num_supply = _supply_by_ref(session.power_budget(), "PS1")
        assert num_supply["voltage"] == pytest.approx(24.0)
        assert num_supply["steady_a"] == pytest.approx(1.0)

        session.assign_part("PS1", "PSU-UNIT-12")
        unit_supply = _supply_by_ref(session.power_budget(), "PS1")
        assert unit_supply["voltage"] == pytest.approx(12.0)
        assert unit_supply["steady_a"] == pytest.approx(2.0)
    finally:
        session.catalog.devices.pop(blank_id, None)


def test_mismatched_units_in_rating_fields_are_ignored() -> None:
    session_a = _generic_ps1_overloaded({"Vout": "24 VDC", "current_a": "60 W"})
    supply_a = _supply_by_ref(session_a.power_budget(), "PS1")
    assert supply_a["rating_a"] == pytest.approx(5.0)
    assert supply_a["rating_w"] == pytest.approx(120.0)

    session_v = _generic_ps1_overloaded({"Vout": "1 kVA", "power_w": 60})
    supply_v = _supply_by_ref(session_v.power_budget(), "PS1")
    assert supply_v["voltage"] == pytest.approx(24.0)

    session_va = Session.create("Mismatched VA field")
    session_va.place("nema.power.control_transformer", ref="T1", x=30.0, y=30.0)
    session_va.place("nema.contactors.coil", ref="K1", x=90.0, y=30.0)
    session_va.wire("T1.X1", "K1.A1")
    session_va.wire("K1.A2", "T1.X2")
    session_va.project.sheets[0].component("T1").properties["VA"] = "120 VAC"
    supply_va = _supply_by_ref(session_va.power_budget(), "T1")
    assert supply_va["rating_va"] == pytest.approx(150.0)
