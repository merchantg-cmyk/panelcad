"""Regression tests for unit-aware thermal rating parsing (fractions, kVA, mA, W/kW/mW)."""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.core.thermal import (
    HP_TO_KW,
    ThermalSettings,
    _efficiency_estimate,
    _num,
    _output_kw,
    settings_from,
)


def _thermal_panel(name: str = "Thermal Rating Test") -> Session:
    """Build a 400 x 500 x 200 mm wall-mount steel NEMA 12 enclosure at 40/50 C."""
    session = Session.create(name)
    session.add_sheet("panel", title="Enclosure", kind="panel_layout", make_active=False)
    session.set_enclosure(
        width_mm=400,
        height_mm=500,
        depth_mm=200,
        name="400x500x200",
        nema_type="12",
        material="steel",
        mount="wall",
        sheet_id="panel",
    )
    session.set_ambient(ambient_c=40, max_internal_c=50)
    return session


@pytest.mark.parametrize(
    ("rating", "expected_hp"),
    [
        ("1/2 HP", 0.5),
        ("1/2HP", 0.5),
        ("1/2 hp", 0.5),
        ("1 / 2 HP", 0.5),
        ("\u00bd HP", 0.5),
        ("\u00bdHP", 0.5),
        ("3/4 HP", 0.75),
        ("3/4hp", 0.75),
        ("\u00be HP", 0.75),
        ("1-1/2 HP", 1.5),
        ("1-1/2hp", 1.5),
        ("1 1/2 HP", 1.5),
        ("1 1/2hp", 1.5),
        ("1\u00bd HP", 1.5),
        ("1 \u00bd HP", 1.5),
        ("1-\u00bd HP", 1.5),
    ],
)
def test_fractional_hp_output_kw_matches_numeric_equivalent(rating: str, expected_hp: float) -> None:
    expected_kw = expected_hp * HP_TO_KW
    assert _output_kw({"Pn": rating}) == pytest.approx(expected_kw)
    assert _output_kw({"Pn": rating}) == pytest.approx(_output_kw({"Pn": f"{expected_hp} HP"}))
    assert _output_kw({"hp": rating}) == pytest.approx(expected_kw)
    assert _output_kw({"hp": rating}) == pytest.approx(_output_kw({"hp": expected_hp}))


@pytest.mark.parametrize(
    ("bare_fraction", "expected_hp"),
    [
        ("1/2", 0.5),
        ("3/4", 0.75),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
        ("\u00bd", 0.5),
        ("\u00be", 0.75),
        ("1\u00bd", 1.5),
    ],
)
def test_bare_fractional_hp_key_matches_numeric_equivalent(
    bare_fraction: str,
    expected_hp: float,
) -> None:
    assert _output_kw({"hp": bare_fraction}) == pytest.approx(expected_hp * HP_TO_KW)
    assert _output_kw({"HP": bare_fraction}) == pytest.approx(expected_hp * HP_TO_KW)
    assert _output_kw({"horsepower": bare_fraction}) == pytest.approx(expected_hp * HP_TO_KW)


@pytest.mark.parametrize(
    ("fractional_rating", "numeric_rating"),
    [
        ("1/2 HP", "0.5 HP"),
        ("3/4 HP", "0.75 HP"),
        ("1-1/2 HP", "1.5 HP"),
        ("1 1/2 HP", "1.5 HP"),
    ],
)
def test_fractional_hp_drive_heat_estimate_matches_numeric(
    fractional_rating: str,
    numeric_rating: str,
) -> None:
    one_hp_session = _thermal_panel("One HP Drive")
    one_hp_session.place("iec.drives.vfd_1k5", ref="U1", x=40, y=30, properties={"Pn": "1 HP"})
    one_hp_watts = one_hp_session.compute_heat_load()["devices"][0]["watts"]

    frac_session = _thermal_panel("Fractional HP Drive")
    frac_session.place(
        "iec.drives.vfd_1k5",
        ref="U1",
        x=40,
        y=30,
        properties={"Pn": fractional_rating},
    )
    frac_report = frac_session.compute_heat_load()

    num_session = _thermal_panel("Numeric HP Drive")
    num_session.place(
        "iec.drives.vfd_1k5",
        ref="U1",
        x=40,
        y=30,
        properties={"Pn": numeric_rating},
    )
    num_report = num_session.compute_heat_load()

    assert frac_report["devices"][0]["watts"] == pytest.approx(num_report["devices"][0]["watts"])
    assert frac_report["watts_total"] == pytest.approx(num_report["watts_total"])
    if fractional_rating == "1/2 HP":
        assert frac_report["devices"][0]["watts"] == pytest.approx(one_hp_watts * 0.5, abs=0.02)
    elif fractional_rating in {"1-1/2 HP", "1 1/2 HP"}:
        assert frac_report["devices"][0]["watts"] == pytest.approx(one_hp_watts * 1.5, abs=0.02)


@pytest.mark.parametrize(
    ("rating", "equivalent_va"),
    [
        ("1 kVA", 1000.0),
        ("1kVA", 1000.0),
        ("1 KVA", 1000.0),
        ("1 kva", 1000.0),
        ("1000 VA", 1000.0),
        ("1000VA", 1000.0),
        (1000, 1000.0),
        ("1000", 1000.0),
        ("1.5 kVA", 1500.0),
        ("1.5kVA", 1500.0),
        ("1-1/2 kVA", 1500.0),
        ("1 1/2 kVA", 1500.0),
        ("1500 VA", 1500.0),
        (1500, 1500.0),
        ("0.5 MVA", 500_000.0),
        ("0.5mva", 500_000.0),
    ],
)
def test_transformer_apparent_power_units_match_va(rating: object, equivalent_va: float) -> None:
    settings = ThermalSettings()
    got = _efficiency_estimate({"VA": rating}, "power.transformer", settings)
    expected = _efficiency_estimate({"VA": equivalent_va}, "power.transformer", settings)
    assert got is not None and expected is not None
    assert got[0] == pytest.approx(expected[0])


def test_transformer_1kva_and_1_5kva_project_heat_and_filter_fan_recommendation() -> None:
    expected_1kva_loss = 1000.0 * (1.0 / 0.95 - 1.0)
    expected_1_5kva_loss = 1500.0 * (1.0 / 0.95 - 1.0)

    reports_1kva = []
    for rating in ("1 kVA", "1kVA", 1000, "1000 VA"):
        session = _thermal_panel("Transformer 1kVA")
        session.place(
            "iec.power.control_transformer",
            ref="T1",
            x=40,
            y=30,
            properties={"VA": rating},
        )
        report = session.compute_heat_load()
        reports_1kva.append(report)
        row = next(item for item in report["devices"] if item["ref"] == "T1")
        assert row["watts"] == pytest.approx(expected_1kva_loss, abs=0.01)
        assert row["watts"] == pytest.approx(52.63, abs=0.01)
        assert report["recommendation"]["kind"] == "filter_fan"

    for report in reports_1kva[1:]:
        assert report["watts_total"] == pytest.approx(reports_1kva[0]["watts_total"])
        assert report["rise_k"] == pytest.approx(reports_1kva[0]["rise_k"])
        assert report["recommendation"]["kind"] == reports_1kva[0]["recommendation"]["kind"]

    reports_1_5kva = []
    for rating in ("1.5 kVA", "1.5kVA", 1500, "1500 VA"):
        session = _thermal_panel("Transformer 1.5kVA")
        session.place(
            "iec.power.control_transformer",
            ref="T1",
            x=40,
            y=30,
            properties={"VA": rating},
        )
        report = session.compute_heat_load()
        reports_1_5kva.append(report)
        row = next(item for item in report["devices"] if item["ref"] == "T1")
        assert row["watts"] == pytest.approx(expected_1_5kva_loss, abs=0.01)
        assert report["recommendation"]["kind"] == "filter_fan"

    for report in reports_1_5kva[1:]:
        assert report["watts_total"] == pytest.approx(reports_1_5kva[0]["watts_total"])


def test_supply_current_ma_and_a_units() -> None:
    settings = ThermalSettings()
    ref_half_a = _efficiency_estimate({"Vout": "24VDC", "Iout": "0.5 A"}, "power.supply", settings)
    ref_five_a = _efficiency_estimate({"Vout": "24VDC", "Iout": "5 A"}, "power.supply", settings)
    assert ref_half_a is not None and ref_five_a is not None

    for current in ("500 mA", "500mA", "500 ma", "500 MA", "0.5A", 0.5, "0.5"):
        got = _efficiency_estimate({"Vout": "24VDC", "Iout": current}, "power.supply", settings)
        assert got is not None
        assert got[0] == pytest.approx(ref_half_a[0])

    for current in ("5A", "5 a", "5000 mA", 5, "5"):
        got = _efficiency_estimate({"Vout": "24VDC", "Iout": current}, "power.supply", settings)
        assert got is not None
        assert got[0] == pytest.approx(ref_five_a[0])

    s_ma = _thermal_panel("PSU mA")
    s_ma.place("iec.power.psu_24v_5a", ref="G1", x=40, y=30, properties={"Iout": "500 mA"})
    s_a = _thermal_panel("PSU A")
    s_a.place("iec.power.psu_24v_5a", ref="G1", x=40, y=30, properties={"Iout": "0.5 A"})
    assert s_ma.compute_heat_load()["watts_total"] == pytest.approx(
        s_a.compute_heat_load()["watts_total"]
    )
    assert s_ma.compute_heat_load()["devices"][0]["watts"] == pytest.approx(
        12.0 * (1.0 / 0.88 - 1.0),
        abs=0.01,
    )


def test_power_w_kw_and_mw_units() -> None:
    for rating in ("500 W", "500W", "500 w", "0.5 kW", "0.5kW", "0.5 KW", "500000 mW", 0.5, "0.5"):
        assert _output_kw({"Pn": rating}) == pytest.approx(0.5)

    for rating in ("500 mW", "500mW", "500 mw"):
        assert _output_kw({"Pn": rating}) == pytest.approx(0.0005)

    s_w = _thermal_panel("Drive W")
    s_w.place("iec.drives.vfd_1k5", ref="U1", x=40, y=30, properties={"Pn": "500 W"})
    s_w_compact = _thermal_panel("Drive W compact")
    s_w_compact.place("iec.drives.vfd_1k5", ref="U1", x=40, y=30, properties={"Pn": "500W"})
    s_kw = _thermal_panel("Drive kW")
    s_kw.place("iec.drives.vfd_1k5", ref="U1", x=40, y=30, properties={"Pn": "0.5 kW"})
    assert s_w.compute_heat_load()["watts_total"] == pytest.approx(
        s_kw.compute_heat_load()["watts_total"]
    )
    assert s_w_compact.compute_heat_load()["watts_total"] == pytest.approx(
        s_kw.compute_heat_load()["watts_total"]
    )

    s_mw = _thermal_panel("Direct mW estimate")
    s_mw.place("iec.contactors.ac3_9a", ref="K1", x=40, y=30, properties={"watts": "500 mW"})
    s_mw_compact = _thermal_panel("Direct mW compact")
    s_mw_compact.place("iec.contactors.ac3_9a", ref="K1", x=40, y=30, properties={"watts": "500mW"})
    assert s_mw.compute_heat_load()["devices"][0]["watts"] == pytest.approx(0.5)
    assert s_mw_compact.compute_heat_load()["devices"][0]["watts"] == pytest.approx(0.5)

    s_neg_mw = _thermal_panel("Negative mW rejected")
    s_neg_mw.place("iec.contactors.ac3_9a", ref="K1", x=40, y=30, properties={"watts": "-500 mW"})
    assert s_neg_mw.compute_heat_load()["devices"][0]["watts"] == pytest.approx(4.0)

    settings = ThermalSettings()
    psu_w = _efficiency_estimate({"Pn": "500 W"}, "power.supply", settings)
    psu_kw = _efficiency_estimate({"Pn": "0.5 kW"}, "power.supply", settings)
    assert psu_w is not None and psu_kw is not None
    assert psu_w[0] == pytest.approx(psu_kw[0])

    assert _output_kw({"Pn": "230/460V 1/2 HP"}) == pytest.approx(0.5 * HP_TO_KW)
    tx_multi = _efficiency_estimate({"VA": "480VAC 1 kVA"}, "power.transformer", settings)
    assert tx_multi is not None
    assert tx_multi[0] == pytest.approx(1000.0 * (1.0 / 0.95 - 1.0))
    psu_multi = _efficiency_estimate(
        {"Vout": "24VDC", "Iout": "24VDC 500 mA"},
        "power.supply",
        settings,
    )
    assert psu_multi is not None
    assert psu_multi[0] == pytest.approx(12.0 * (1.0 / 0.88 - 1.0))


@pytest.mark.parametrize(
    "bad_fraction",
    [
        "1/0 HP",
        "0/0 HP",
        "1-1/0 HP",
        "1 1/0 HP",
        "1 / 0 HP",
        "1/0 kW",
        "1/0 W",
        "1/0 mW",
        "1/0 kVA",
        "1/0 VA",
        "1/0 mA",
        "1/0 A",
        "1/0",
        "1-1/0",
        "1 1/0",
    ],
)
def test_zero_denominator_fractions_do_not_crash(bad_fraction: str) -> None:
    settings = ThermalSettings()
    assert _output_kw({"Pn": bad_fraction}) is None
    assert _output_kw({"hp": bad_fraction}) is None
    assert _efficiency_estimate({"VA": bad_fraction}, "power.transformer", settings) is None
    assert (
        _efficiency_estimate({"Vout": "24VDC", "Iout": bad_fraction}, "power.supply", settings)
        is None
    )


def test_zero_denominator_fractions_project_fallback() -> None:
    session = _thermal_panel("Zero Denom")
    session.place("iec.drives.vfd_1k5", ref="U1", x=40, y=30, properties={"Pn": "1/0 HP"})
    session.place(
        "iec.power.control_transformer",
        ref="T1",
        x=120,
        y=30,
        properties={"VA": "1/0 kVA"},
    )
    report = session.compute_heat_load()
    by_ref = {row["ref"]: row for row in report["devices"]}
    assert by_ref["U1"]["watts"] == pytest.approx(25.0)
    assert by_ref["T1"]["watts"] == pytest.approx(8.0)


def test_plain_numeric_inputs_and_ambient_temperature_parsing_unchanged() -> None:
    settings = ThermalSettings()
    assert _output_kw({"kw": 2.5}) == pytest.approx(2.5)
    assert _output_kw({"Pn": "1.5"}) == pytest.approx(1.5)
    assert _output_kw({"hp": 2}) == pytest.approx(2.0 * HP_TO_KW)
    assert _output_kw({"hp": "0.5"}) == pytest.approx(0.5 * HP_TO_KW)

    tx = _efficiency_estimate({"VA": 150}, "power.transformer", settings)
    assert tx is not None
    assert tx[0] == pytest.approx(150.0 * (1.0 / 0.95 - 1.0))

    psu = _efficiency_estimate({"Vout": 24, "Iout": 5}, "power.supply", settings)
    assert psu is not None
    assert psu[0] == pytest.approx(120.0 * (1.0 / 0.88 - 1.0))

    assert _num(40) == pytest.approx(40.0)
    assert _num("40 C") == pytest.approx(40.0)
    assert _num("50 \u00b0C") == pytest.approx(50.0)
    assert _num("-10 C") == pytest.approx(-10.0)
    assert _num("\u221210 \u00b0C") == pytest.approx(-10.0)
    assert _num("24VDC") == pytest.approx(24.0)
    assert _num("nan") is None
    assert _num("inf") is None
    assert _num(True) is None
    assert _num(None) is None

    session = _thermal_panel("Ambient Parsing")
    session.project.properties["thermal"] = {
        "ambient_c": "45 C",
        "max_internal_c": "55 \u00b0C",
        "min_ambient_c": "-10 C",
        "component_max_c": "42 \u00b0C",
    }
    parsed = settings_from(session.project)
    assert parsed.ambient_c == pytest.approx(45.0)
    assert parsed.max_internal_c == pytest.approx(55.0)
    assert parsed.min_ambient_c == pytest.approx(-10.0)
    assert parsed.component_max_c == pytest.approx(42.0)

    session.place(
        "iec.plc.compact_16dio",
        ref="A1",
        x=40,
        y=30,
        properties={"max_ambient_c": "52 \u00b0C"},
    )
    report = session.compute_heat_load()
    assert report["devices"][0]["max_ambient_c"] == pytest.approx(52.0)
