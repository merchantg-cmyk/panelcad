"""Regression tests for grouped-thousands and fraction parsing in control power budgets."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.power_budget import (
    _bare_number,
    _parse_current,
    _parse_power,
    _parse_va,
    _parse_voltage_field,
    _parse_volts,
)
from panelcad.examples.power_budget import build_overloaded
from panelcad.render.print_package import extract_pdf_text


def _supply_by_ref(report: dict, ref: str) -> dict:
    return next(row for row in report["supplies"] if row["ref"] == ref)


def _check_ids_for_ref(session: Session, ref: str) -> set[str]:
    return {
        row["check"]
        for row in session.design_checks()
        if row["ref"] == ref and str(row["check"]).startswith("control_power_")
    }


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _ac_transformer_coil_session(
    *,
    title: str,
    supply_props: dict,
    coil_props: dict,
) -> Session:
    session = Session.create(title)
    session.place("nema.power.control_transformer", ref="T1", x=30.0, y=30.0)
    session.place("nema.contactors.coil", ref="K1", x=100.0, y=30.0)
    session.wire("T1.X1", "K1.A1")
    session.wire("K1.A2", "T1.X2")
    sheet = session.project.sheets[0]
    t1 = sheet.component("T1")
    t1.properties.clear()
    t1.properties.update(supply_props)
    k1 = sheet.component("K1")
    k1.properties.clear()
    k1.properties.update(coil_props)
    return session


def _dc_supply_load_session(
    *,
    title: str,
    supply_props: dict,
    load_props: dict,
    load_library_id: str = "iec.loads.fan_24v",
    load_ref: str = "FAN1",
    breaker_props: dict | None = None,
) -> Session:
    session = Session.create(title)
    session.place("nema.power.psu_24v_5a", ref="PS1", x=30.0, y=30.0)
    session.place(load_library_id, ref=load_ref, x=170.0, y=30.0)
    if breaker_props is not None:
        session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=100.0, y=30.0)
        session.wire("PS1.plus", "Q1.1", net="24V")
        session.wire("Q1.2", f"{load_ref}.Lplus", net="24V")
        session.wire("PS1.minus", f"{load_ref}.M", net="0V")
        q1 = session.project.sheets[0].component("Q1")
        q1.properties.clear()
        q1.properties.update(breaker_props)
    else:
        session.wire("PS1.plus", f"{load_ref}.Lplus", net="24V")
        session.wire("PS1.minus", f"{load_ref}.M", net="0V")
    sheet = session.project.sheets[0]
    ps1 = sheet.component("PS1")
    ps1.properties.clear()
    ps1.properties.update(supply_props)
    load = sheet.component(load_ref)
    load.properties.clear()
    load.properties.update(load_props)
    return session


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,000", 1000.0),
        (" 1,000 ", 1000.0),
        ("+1,000", 1000.0),
        ("1,200.5", 1200.5),
        ("12,345", 12345.0),
        ("123,456.75", 123456.75),
        ("1,000,000", 1000000.0),
        ("1000", 1000.0),
        ("0.5", 0.5),
        (".5", 0.5),
        (1000, 1000.0),
        (1200.5, 1200.5),
    ],
)
def test_bare_number_accepts_properly_grouped_thousands_and_decimals(
    raw: object,
    expected: float,
) -> None:
    assert _bare_number(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("raw", "expected_va"),
    [
        ("1,200 VA", 1200.0),
        ("1,200VA", 1200.0),
        ("1,000 VA", 1000.0),
        ("1,200.5 VA", 1200.5),
        ("1,000", 1000.0),
        ("1,200.5", 1200.5),
        ("1,000 kVA", 1000000.0),
        ("1.5 kVA", 1500.0),
        ("1/2 VA", 0.5),
        ("1-1/2 VA", 1.5),
        ("1 1/2 VA", 1.5),
        ("1/2 kVA", 500.0),
        ("1-1/2 kVA", 1500.0),
        ("1 1/2 kVA", 1500.0),
        ("1,000-1/2 VA", 1000.5),
        ("1,000 1/2 VA", 1000.5),
        ("1/2", 0.5),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
        (1200, 1200.0),
    ],
)
def test_parse_va_grouped_thousands_and_fractions(raw: object, expected_va: float) -> None:
    assert _parse_va(raw) == pytest.approx(expected_va)


@pytest.mark.parametrize(
    ("raw", "expected_w"),
    [
        ("1,000 W", 1000.0),
        ("1,200.5 W", 1200.5),
        ("1,000", 1000.0),
        ("1,500 mW", 1.5),
        ("1,000 kW", 1000000.0),
        ("0.06 kW", 60.0),
        ("1/2 W", 0.5),
        ("1-1/2 W", 1.5),
        ("1 1/2 W", 1.5),
        ("1/2 kW", 500.0),
        ("3/4 kW", 750.0),
        ("1-1/2 kW", 1500.0),
        ("1 1/2 kW", 1500.0),
        ("1/2 mW", 0.0005),
        ("1/2", 0.5),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
        (1000, 1000.0),
    ],
)
def test_parse_power_grouped_thousands_and_fractions(raw: object, expected_w: float) -> None:
    assert _parse_power(raw) == pytest.approx(expected_w)


@pytest.mark.parametrize(
    ("raw", "expected_a"),
    [
        ("1,000 A", 1000.0),
        ("1,200 mA", 1.2),
        ("2,500 mA", 2.5),
        ("2,500mA", 2.5),
        ("1,200.5 mA", 1.2005),
        ("1,000", 1000.0),
        ("1/2 A", 0.5),
        ("1/2A", 0.5),
        ("3/4 A", 0.75),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
        ("2-3/4 A", 2.75),
        ("1/2 mA", 0.0005),
        ("1-1/2 mA", 0.0015),
        ("1 1/2 mA", 0.0015),
        ("1,000-1/2 mA", 1.0005),
        ("1,000 1/2 mA", 1.0005),
        ("1/2", 0.5),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
        (2.5, 2.5),
    ],
)
def test_parse_current_grouped_thousands_and_fractions(raw: object, expected_a: float) -> None:
    assert _parse_current(raw) == pytest.approx(expected_a)


def test_voltage_parsing_supports_grouped_thousands_and_preserves_secondary_slash() -> None:
    assert _parse_volts("1,000 V") == (1000.0, "")
    assert _parse_volts("1,200.5 V AC") == (1200.5, "AC")
    assert _parse_volts("1,000 kV") == (1000000.0, "")
    assert _parse_volts("1,000") == (None, "")
    assert _parse_voltage_field("1,000") == (1000.0, "")
    assert _parse_voltage_field("1,200.5") == (1200.5, "")

    # Secondary selection stays unchanged and fractions are NOT added to voltage parsing.
    assert _parse_volts("480/120 V") == (120.0, "")
    assert _parse_volts("480/120 VAC") == (120.0, "AC")
    assert _parse_volts("480/240V") == (240.0, "")
    assert _parse_volts("1,200/120 V") == (120.0, "")
    assert _parse_volts("480/1,200 V") == (1200.0, "")
    assert _parse_volts("1/2 V") == (2.0, "")
    assert _parse_voltage_field("480/120 V") == (120.0, "")
    assert _parse_voltage_field("480/120") == (None, "")
    assert _parse_voltage_field("1/2") == (None, "")
    assert _bare_number("480/120") is None
    assert _bare_number("1/2") is None
    assert _bare_number("1-1/2") is None
    assert _bare_number("1 1/2") is None


def test_comma_lists_and_compound_descriptions_are_preserved() -> None:
    assert _parse_volts("24 V, 50 VA") == (24.0, "")
    assert _parse_va("24 V, 50 VA") == pytest.approx(50.0)
    assert _parse_current("24 V, 50 VA") is None
    assert _parse_power("24 V, 50 VA") is None

    assert _parse_volts("24 V, 1,200 VA") == (24.0, "")
    assert _parse_va("24 V, 1,200 VA") == pytest.approx(1200.0)

    assert _parse_volts("1,000 V, 50 VA") == (1000.0, "")
    assert _parse_va("1,000 V, 50 VA") == pytest.approx(50.0)

    assert _parse_volts("480/120 V, 1,000 VA") == (120.0, "")
    assert _parse_va("480/120 V, 1,000 VA") == pytest.approx(1000.0)

    assert _parse_volts("24 VDC / 2500 mA") == (24.0, "DC")
    assert _parse_current("24 VDC / 2500 mA") == pytest.approx(2.5)
    assert _parse_current("24 VDC / 2,500 mA") == pytest.approx(2.5)
    assert _parse_current("24 VDC / 1/2 A") == pytest.approx(0.5)
    assert _parse_current("24 VDC / 1-1/2 A") == pytest.approx(1.5)
    assert _parse_current("24 VDC / 1 1/2 A") == pytest.approx(1.5)

    assert _parse_volts("120 VAC, 1,000 W") == (120.0, "AC")
    assert _parse_power("120 VAC, 1,000 W") == pytest.approx(1000.0)


@pytest.mark.parametrize(
    "bad_group",
    [
        "1,23",
        "1,0000",
        "0,500",
        "01,000",
        "1000,000",
        "1,200,34",
        "1,23,456",
        "1,,000",
        ",500",
        "1,000.",
        "1,000.5,6",
        "1.5,000",
    ],
)
def test_malformed_grouped_numbers_do_not_extract_fragments(bad_group: str) -> None:
    assert _bare_number(bad_group) is None
    assert _parse_volts(f"{bad_group} V") == (None, "")
    assert _parse_voltage_field(bad_group) == (None, "")
    assert _parse_voltage_field(f"{bad_group} V") == (None, "")
    assert _parse_current(bad_group) is None
    assert _parse_current(f"{bad_group} A") is None
    assert _parse_current(f"{bad_group}A") is None
    assert _parse_current(f"{bad_group} mA") is None
    assert _parse_power(bad_group) is None
    assert _parse_power(f"{bad_group} W") is None
    assert _parse_power(f"{bad_group}W") is None
    assert _parse_power(f"{bad_group} kW") is None
    assert _parse_va(bad_group) is None
    assert _parse_va(f"{bad_group} VA") is None
    assert _parse_va(f"{bad_group}VA") is None
    assert _parse_va(f"{bad_group} kVA") is None


@pytest.mark.parametrize(
    "bad_fraction",
    [
        "1/0",
        "1-1/0",
        "1 1/0",
        "0/0",
        "1/00",
        "1,23-1/2",
        "1,23 1/2",
        "1,0000-1/2",
        "1,0000 1/2",
        "1.5-1/2",
        "1.5 1/2",
        "1/2/3",
        "1-2-1/2",
    ],
)
def test_zero_denominator_and_malformed_fractions_return_none(bad_fraction: str) -> None:
    assert _parse_current(bad_fraction) is None
    assert _parse_current(f"{bad_fraction} A") is None
    assert _parse_current(f"{bad_fraction} mA") is None
    assert _parse_power(bad_fraction) is None
    assert _parse_power(f"{bad_fraction} W") is None
    assert _parse_power(f"{bad_fraction} kW") is None
    assert _parse_va(bad_fraction) is None
    assert _parse_va(f"{bad_fraction} VA") is None
    assert _parse_va(f"{bad_fraction} kVA") is None


def test_malformed_grouped_secondary_voltage_does_not_extract_fragment() -> None:
    assert _parse_volts("480/1,23 V") == (None, "")
    assert _parse_volts("480/1,0000 V") == (None, "")
    assert _parse_volts("480/0,120 V") == (None, "")


def test_e2e_1000va_transformer_with_1200va_sealed_1800va_inrush_reports_overload_csv_and_pdf(
    tmp_path: Path,
) -> None:
    session = _ac_transformer_coil_session(
        title="Grouped Coil Overload",
        supply_props={
            "VA": "1000 VA",
            "secondary": "480/120 V",
        },
        coil_props={
            "power_origin": "catalog",
            "power_source": "https://example.invalid/coil-1200va",
            "coil_va_sealed": "1,200 VA",
            "coil_va_inrush": "1,800 VA",
        },
    )

    report = session.power_budget()
    assert report["failed"] is True
    supply = _supply_by_ref(report, "T1")
    assert supply["kind"] == "ac"
    assert supply["voltage"] == pytest.approx(120.0)
    assert supply["rating_va"] == pytest.approx(1000.0)
    assert supply["limit_va"] == pytest.approx(800.0)
    assert supply["steady_va"] == pytest.approx(1200.0)
    assert supply["inrush_va"] == pytest.approx(1800.0)
    assert supply["ok_margin"] is False
    assert "control_power_margin" in _check_ids_for_ref(session, "T1")

    csv_path = tmp_path / "overload_ac.csv"
    session.export_power_budget(csv_path)
    rows = _read_csv_rows(csv_path)
    assert len(rows) == 1
    assert rows[0]["supply"] == "T1"
    assert rows[0]["voltage"] == "120"
    assert rows[0]["rating_va"] == "1000"
    assert rows[0]["steady_va"] == "1200"
    assert rows[0]["inrush_va"] == "1800"
    assert rows[0]["ok_margin"] == "no"
    assert rows[0]["load"] == "K1"
    assert rows[0]["load_va"] == "1200"
    assert rows[0]["load_inrush_va"] == "1800"

    pdf_path = tmp_path / "overload_ac.pdf"
    session.export_power_budget_pdf(pdf_path)
    pdf_text = " ".join(extract_pdf_text(pdf_path).split())
    assert "120 V" in pdf_text
    assert "1000 VA" in pdf_text
    assert "1200 VA" in pdf_text
    assert "1800 VA" in pdf_text
    assert "OVER the 80% margin" in pdf_text


def test_e2e_1000va_grouped_transformer_with_600va_sealed_900va_inrush_has_no_false_overload(
    tmp_path: Path,
) -> None:
    session = _ac_transformer_coil_session(
        title="Grouped Transformer Within Limit",
        supply_props={
            "VA": "1,000 VA",
            "secondary": "480/120 V",
            "inrush_method": "schneider_9070_type_t",
        },
        coil_props={
            "power_origin": "catalog",
            "power_source": "https://example.invalid/coil-600va",
            "coil_va_sealed": "600 VA",
            "coil_va_inrush": "900 VA",
        },
    )

    report = session.power_budget()
    assert report["failed"] is False
    supply = _supply_by_ref(report, "T1")
    assert supply["kind"] == "ac"
    assert supply["voltage"] == pytest.approx(120.0)
    assert supply["rating_va"] == pytest.approx(1000.0)
    assert supply["limit_va"] == pytest.approx(800.0)
    assert supply["steady_va"] == pytest.approx(600.0)
    assert supply["inrush_va"] == pytest.approx(900.0)
    assert supply["inrush_limit_va"] == pytest.approx(9079.0)
    assert supply["ok_margin"] is True
    assert supply["ok_inrush"] is True
    assert supply["method_missing"] is False
    assert _check_ids_for_ref(session, "T1") == set()

    csv_path = tmp_path / "healthy_ac.csv"
    session.export_power_budget(csv_path)
    rows = _read_csv_rows(csv_path)
    assert len(rows) == 1
    assert rows[0]["voltage"] == "120"
    assert rows[0]["rating_va"] == "1000"
    assert rows[0]["steady_va"] == "600"
    assert rows[0]["inrush_va"] == "900"
    assert rows[0]["ok_margin"] == "yes"
    assert rows[0]["ok_inrush"] == "yes"

    pdf_path = tmp_path / "healthy_ac.pdf"
    session.export_power_budget_pdf(pdf_path)
    pdf_text = " ".join(extract_pdf_text(pdf_path).split())
    assert "120 V" in pdf_text
    assert "1000 VA" in pdf_text
    assert "600 VA" in pdf_text
    assert "900 VA" in pdf_text
    assert "within the 80% margin" in pdf_text


@pytest.mark.parametrize(
    ("supply_va", "expected_rating_va", "expected_ok_margin"),
    [
        ("1,000", 1000.0, True),
        ("1,000 VA", 1000.0, True),
        ("1-1/2 kVA", 1500.0, True),
        ("1 1/2 kVA", 1500.0, True),
        ("1/2 kVA", 500.0, False),
        ("24 V, 50 VA", 50.0, False),
    ],
)
def test_e2e_ac_supply_bare_grouped_fractional_kva_and_comma_list(
    supply_va: str,
    expected_rating_va: float,
    expected_ok_margin: bool,
) -> None:
    session = _ac_transformer_coil_session(
        title="AC Rating Variants",
        supply_props={"VA": supply_va, "secondary": "480/120 V"},
        coil_props={
            "power_origin": "estimate",
            "coil_va_sealed": "600 VA",
            "coil_va_inrush": "900 VA",
        },
    )
    supply = _supply_by_ref(session.power_budget(), "T1")
    assert supply["voltage"] == pytest.approx(120.0)
    assert supply["rating_va"] == pytest.approx(expected_rating_va)
    assert supply["steady_va"] == pytest.approx(600.0)
    assert supply["ok_margin"] is expected_ok_margin
    checks = _check_ids_for_ref(session, "T1")
    assert ("control_power_margin" in checks) is (not expected_ok_margin)


def test_e2e_dc_supply_and_loads_grouped_thousands_fractions_csv_and_pdf(tmp_path: Path) -> None:
    # Supply rated 1,000 W (limit 800 W) at 24 VDC feeding a 1,200 mA load and a 1-1/2 kW check.
    session = Session.create("DC Comma and Fractions")
    session.place("nema.power.psu_24v_5a", ref="PS1", x=30.0, y=30.0)
    session.place("iec.loads.fan_24v", ref="FAN1", x=150.0, y=20.0)
    session.place("iec.loads.fan_24v", ref="FAN2", x=150.0, y=60.0)
    session.place("iec.loads.fan_24v", ref="FAN3", x=150.0, y=100.0)
    session.place("iec.hmi.panel_7in", ref="HMI1", x=150.0, y=140.0)
    for ref in ("FAN1", "FAN2", "FAN3", "HMI1"):
        session.wire("PS1.plus", f"{ref}.Lplus", net="24V")
        session.wire("PS1.minus", f"{ref}.M", net="0V")

    sheet = session.project.sheets[0]
    ps1 = sheet.component("PS1")
    ps1.properties.clear()
    ps1.properties.update({"Vout": "24 VDC", "Iout": "", "power_w": "1,000 W"})
    sheet.component("FAN1").properties.update({"power_origin": "estimate", "current_a": "1/2 A"})
    sheet.component("FAN2").properties.update({"power_origin": "estimate", "current_a": "1-1/2 A"})
    sheet.component("FAN3").properties.update({"power_origin": "estimate", "current_a": "1 1/2 A"})
    sheet.component("HMI1").properties.update({"power_origin": "estimate", "power_w": "1/2 kW"})

    report = session.power_budget()
    supply = _supply_by_ref(report, "PS1")
    loads = {row["ref"]: row for row in supply["loads"]}

    assert supply["kind"] == "dc"
    assert supply["voltage"] == pytest.approx(24.0)
    assert supply["rating_w"] == pytest.approx(1000.0)
    assert supply["limit_w"] == pytest.approx(800.0)
    assert loads["FAN1"]["current_a"] == pytest.approx(0.5)
    assert loads["FAN1"]["steady_w"] == pytest.approx(12.0)
    assert loads["FAN2"]["current_a"] == pytest.approx(1.5)
    assert loads["FAN2"]["steady_w"] == pytest.approx(36.0)
    assert loads["FAN3"]["current_a"] == pytest.approx(1.5)
    assert loads["FAN3"]["steady_w"] == pytest.approx(36.0)
    assert loads["HMI1"]["steady_w"] == pytest.approx(500.0)
    assert supply["steady_w"] == pytest.approx(584.0)
    assert supply["ok_margin"] is True
    assert "control_power_margin" not in _check_ids_for_ref(session, "PS1")

    csv_path = tmp_path / "dc_within.csv"
    session.export_power_budget(csv_path)
    rows = _read_csv_rows(csv_path)
    assert len(rows) == 4
    assert all(row["rating_w"] == "1000" for row in rows)
    assert all(row["steady_w"] == "584" for row in rows)
    assert all(row["ok_margin"] == "yes" for row in rows)

    pdf_path = tmp_path / "dc_within.pdf"
    session.export_power_budget_pdf(pdf_path)
    pdf_text = " ".join(extract_pdf_text(pdf_path).split())
    assert "1000 W" in pdf_text
    assert "584 W" in pdf_text
    assert "within the 80% margin" in pdf_text

    # Now overload the 1,000 W supply with a 1,200 W load.
    sheet.component("HMI1").properties["power_w"] = "1,200 W"
    over = _supply_by_ref(session.power_budget(), "PS1")
    assert over["steady_w"] == pytest.approx(1284.0)
    assert over["ok_margin"] is False
    assert "control_power_margin" in _check_ids_for_ref(session, "PS1")


@pytest.mark.parametrize(
    ("supply_props", "expected_v", "expected_w", "expected_a"),
    [
        ({"Vout": "24 VDC", "Iout": "", "power_w": "1,000"}, 24.0, 1000.0, 1000.0 / 24.0),
        ({"Vout": "1,000 V", "current_a": "1-1/2 A"}, 1000.0, 1500.0, 1.5),
        ({"Vout": "1,000", "Iout": "", "power_w": "1-1/2 kW"}, 1000.0, 1500.0, 1.5),
        ({"Vout": "24 VDC / 2500 mA", "current_a": "24 VDC / 2500 mA"}, 24.0, 60.0, 2.5),
        ({"Vout": "24 VDC", "current_a": "24 VDC / 2,500 mA"}, 24.0, 60.0, 2.5),
        ({"Vout": "24 VDC", "current_a": "1/2 A"}, 24.0, 12.0, 0.5),
        ({"Vout": "24 VDC", "current_a": "1 1/2 A"}, 24.0, 36.0, 1.5),
        ({"Vout": "24 VDC", "Iout": "1,500 mA"}, 24.0, 36.0, 1.5),
    ],
)
def test_e2e_dc_supply_rating_variants(
    supply_props: dict,
    expected_v: float,
    expected_w: float,
    expected_a: float,
) -> None:
    session = _dc_supply_load_session(
        title="DC Supply Variants",
        supply_props=supply_props,
        load_props={"power_origin": "estimate", "power_w": "6 W"},
    )
    supply = _supply_by_ref(session.power_budget(), "PS1")
    assert supply["kind"] == "dc"
    assert supply["voltage"] == pytest.approx(expected_v)
    assert supply["rating_w"] == pytest.approx(expected_w)
    assert supply["rating_a"] == pytest.approx(expected_a, abs=1e-3)


@pytest.mark.parametrize(
    ("breaker_rating", "load_current", "expected_rating_a", "expected_ok"),
    [
        ("1/2 A", "250 mA", 0.5, True),
        ("1/2 A", "750 mA", 0.5, False),
        ("1-1/2 A", "1,200 mA", 1.5, True),
        ("1-1/2 A", "1,800 mA", 1.5, False),
        ("1 1/2 A", "1,200 mA", 1.5, True),
        ("1 1/2 A", "1,800 mA", 1.5, False),
    ],
)
def test_e2e_downstream_breaker_fractional_and_grouped_ma_ratings(
    breaker_rating: str,
    load_current: str,
    expected_rating_a: float,
    expected_ok: bool,
) -> None:
    session = _dc_supply_load_session(
        title="Fractional Breaker Ratings",
        supply_props={"Vout": "24 VDC", "power_w": "1,000 W"},
        load_props={"power_origin": "estimate", "current_a": load_current},
        breaker_props={"In": breaker_rating},
    )
    supply = _supply_by_ref(session.power_budget(), "PS1")
    prot = supply["protection"][0]
    assert prot["rating_a"] == pytest.approx(expected_rating_a)
    assert prot["ok"] is expected_ok
    checks = _check_ids_for_ref(session, "PS1")
    assert ("control_power_protection" in checks) is (not expected_ok)


def test_e2e_malformed_grouped_and_zero_denominator_values_use_fallbacks() -> None:
    # Transformer with malformed VA falls back to device default (150 VA),
    # and coil with malformed sealed/inrush VA falls back to default estimate (10 VA / 0 VA inrush).
    ac_session = _ac_transformer_coil_session(
        title="Malformed AC Fallbacks",
        supply_props={"VA": "1,23 VA"},
        coil_props={
            "power_origin": "estimate",
            "coil_va_sealed": "1,23 VA",
            "coil_va_inrush": "1,0000 VA",
        },
    )
    ac_supply = _supply_by_ref(ac_session.power_budget(), "T1")
    assert ac_supply["rating_va"] == pytest.approx(150.0)
    assert ac_supply["steady_va"] == pytest.approx(10.0)
    assert ac_supply["inrush_va"] == pytest.approx(0.0)
    assert ac_supply["loads"][0]["inrush_published"] is False
    assert ac_supply["ok_margin"] is True

    ac_zero_den = _ac_transformer_coil_session(
        title="Zero Denominator AC Fallbacks",
        supply_props={"VA": "1/0 VA"},
        coil_props={
            "power_origin": "estimate",
            "coil_va_sealed": "1-1/0 VA",
            "coil_va_inrush": "1 1/0 VA",
        },
    )
    ac_zero_supply = _supply_by_ref(ac_zero_den.power_budget(), "T1")
    assert ac_zero_supply["rating_va"] == pytest.approx(150.0)
    assert ac_zero_supply["steady_va"] == pytest.approx(10.0)
    assert ac_zero_supply["inrush_va"] == pytest.approx(0.0)

    # DC supply with malformed Vout / power_w and load with zero-denominator / malformed current.
    dc_session = _dc_supply_load_session(
        title="Malformed DC Fallbacks",
        supply_props={"Vout": "1,23 V", "power_w": "1,0000 W"},
        load_props={"power_origin": "estimate", "current_a": "1/0 A"},
        breaker_props={"In": "1/0 A"},
    )
    dc_supply = _supply_by_ref(dc_session.power_budget(), "PS1")
    assert dc_supply["voltage"] == pytest.approx(24.0)
    # Device default for nema.power.psu_24v_5a is 5 A (120 W).
    assert dc_supply["rating_a"] == pytest.approx(5.0)
    assert dc_supply["rating_w"] == pytest.approx(120.0)
    # Default estimate for fan is 8 W.
    assert dc_supply["steady_w"] == pytest.approx(8.0)
    # Device default for iec.breakers.mcb_1p_16a is 16 A.
    assert dc_supply["protection"][0]["rating_a"] == pytest.approx(16.0)

    # Verify a malformed rating on an overloaded PS1 does not override the 24 V default.
    over_session = build_overloaded()
    comp = over_session.project.sheets[0].component("PS1")
    comp.properties.clear()
    comp.properties.update({"Vout": "1,0000 V", "current_a": "1,23 A"})
    over_supply = _supply_by_ref(over_session.power_budget(), "PS1")
    assert over_supply["voltage"] == pytest.approx(24.0)
    assert over_supply["rating_a"] == pytest.approx(5.0)
    assert over_supply["rating_w"] == pytest.approx(120.0)

    # On a device with no default VA/In, malformed grouped and zero-denominator ratings stay unknown (None).
    blank_session = Session.create("Blank Device Malformed Ratings")
    base_xf = blank_session.catalog.devices["nema.power.control_transformer"]
    blank_xf_id = "test.power.xf_blank_va"
    base_mcb = blank_session.catalog.devices["iec.breakers.mcb_1p_16a"]
    blank_mcb_id = "test.protection.mcb_blank_in"
    blank_session.catalog.devices[blank_xf_id] = base_xf.model_copy(
        update={"library_id": blank_xf_id, "properties": {}}
    )
    blank_session.catalog.devices[blank_mcb_id] = base_mcb.model_copy(
        update={"library_id": blank_mcb_id, "properties": {}}
    )
    try:
        blank_session.place(blank_xf_id, ref="T1", x=30.0, y=30.0)
        blank_session.place(blank_mcb_id, ref="Q1", x=90.0, y=30.0)
        blank_session.place("nema.contactors.coil", ref="K1", x=160.0, y=30.0)
        blank_session.wire("T1.X1", "Q1.1")
        blank_session.wire("Q1.2", "K1.A1")
        blank_session.wire("K1.A2", "T1.X2")
        sheet = blank_session.project.sheets[0]
        sheet.component("T1").properties["VA"] = "1,23 VA"
        sheet.component("Q1").properties["In"] = "1/0 A"
        blank_supply = _supply_by_ref(blank_session.power_budget(), "T1")
        assert blank_supply["rating_va"] is None
        assert blank_supply["protection"][0]["rating_a"] is None
        assert blank_supply["protection"][0]["ok"] is False
    finally:
        blank_session.catalog.devices.pop(blank_xf_id, None)
        blank_session.catalog.devices.pop(blank_mcb_id, None)


@pytest.mark.parametrize(
    ("raw", "expected_a"),
    [
        ("24VDC/2500mA", 2.5),
        ("24 VDC/2500 mA", 2.5),
        ("24 V DC/2500 mA", 2.5),
        ("24VDC /2500mA", 2.5),
        ("24VDC/ 2500mA", 2.5),
        ("24VDC / 2500mA", 2.5),
        ("480V/20A", 20.0),
        ("480/120V/20A", 20.0),
        ("24VDC/1/2 A", 0.5),
        ("24VDC/1/2A", 0.5),
        ("24VDC /1/2 A", 0.5),
        ("24VDC,1/2 A", 0.5),
        ("24VDC/1-1/2 A", 1.5),
        ("24VDC/1-1/2A", 1.5),
        ("24VDC/1 1/2 A", 1.5),
        ("24VDC,1-1/2 A", 1.5),
        ("24VDC/2,500 mA", 2.5),
        ("24VDC/2,500mA", 2.5),
        ("24VDC,2,500 mA", 2.5),
        ("24VDC/1,200-1/2 mA", 1.2005),
        ("24V,2A", 2.0),
        ("60Hz,20A", 20.0),
    ],
)
def test_unspaced_compound_separators_parse_current(raw: str, expected_a: float) -> None:
    assert _parse_current(raw) == pytest.approx(expected_a)


@pytest.mark.parametrize(
    ("raw", "expected_va"),
    [
        ("480/120V,500VA", 500.0),
        ("480/120 V,500 VA", 500.0),
        ("480/120V ,500VA", 500.0),
        ("480/120V/500VA", 500.0),
        ("24V,50VA", 50.0),
        ("24 V,50 VA", 50.0),
        ("24V ,50VA", 50.0),
        ("24V/50VA", 50.0),
        ("60Hz,500VA", 500.0),
        ("60 Hz,500 VA", 500.0),
        ("50/60Hz,500VA", 500.0),
        ("60Hz/500VA", 500.0),
        ("480/120V,1,000VA", 1000.0),
        ("480/120V,1/2 kVA", 500.0),
        ("480/120V,1-1/2 kVA", 1500.0),
        ("480/120V,1 1/2 kVA", 1500.0),
        ("60Hz/1-1/2 kVA", 1500.0),
    ],
)
def test_unspaced_compound_separators_parse_va(raw: str, expected_va: float) -> None:
    assert _parse_va(raw) == pytest.approx(expected_va)


@pytest.mark.parametrize(
    ("raw", "expected_w"),
    [
        ("24VDC/60W", 60.0),
        ("24 VDC/60 W", 60.0),
        ("24VDC /60W", 60.0),
        ("24V,50W", 50.0),
        ("24V ,50W", 50.0),
        ("60Hz,500W", 500.0),
        ("24VDC/1/2 W", 0.5),
        ("24VDC/1-1/2 W", 1.5),
        ("24VDC/1 1/2 W", 1.5),
        ("24VDC/1,500 mW", 1.5),
        ("120VAC,1,000W", 1000.0),
        ("120VAC,1/2 kW", 500.0),
        ("120VAC/1-1/2 kW", 1500.0),
    ],
)
def test_unspaced_compound_separators_parse_power(raw: str, expected_w: float) -> None:
    assert _parse_power(raw) == pytest.approx(expected_w)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2A,24V", (24.0, "")),
        ("2 A,24 V", (24.0, "")),
        ("2A ,24V", (24.0, "")),
        ("2A, 24V", (24.0, "")),
        ("2A/24V", (24.0, "")),
        ("2500mA,24VDC", (24.0, "DC")),
        ("2500mA/24VDC", (24.0, "DC")),
        ("60Hz,120VAC", (120.0, "AC")),
        ("500VA,480/120V", (120.0, "")),
        ("2A,1,000V", (1000.0, "")),
        ("480/120V,500VA", (120.0, "")),
        ("24VDC/2500mA", (24.0, "DC")),
        ("480V/20A", (480.0, "")),
    ],
)
def test_unspaced_compound_separators_parse_voltage(
    raw: str,
    expected: tuple[float, str],
) -> None:
    assert _parse_volts(raw) == expected
    assert _parse_voltage_field(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "480/120V,1,23 VA",
        "480/120V, 1,23 VA",
        "480/120V,1,0000 VA",
        "480/120V,0,500 VA",
        "480/120V,,500 VA",
        "480/120V,1,,000 VA",
        "480/120V/,500 VA",
        "480/120V//500 VA",
        "480/120V,1/0 VA",
        "480/120V,1-1/0 VA",
        "480/120V,1 1/0 VA",
        "480/120V,1/2/3 VA",
        "60Hz,1,23 VA",
        "24V,,50VA",
        "24,50VA",
        "/500 VA",
    ],
)
def test_malformed_va_after_compound_separators_remains_none(raw: str) -> None:
    assert _parse_va(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "24VDC/1/0 A",
        "24VDC /1/0 A",
        "24VDC/ 1/0 A",
        "24VDC/1-1/0 A",
        "24VDC/1 1/0 A",
        "24VDC/1/2/3 A",
        "24VDC/1-1/2/3 A",
        "24VDC/1,23 A",
        "24VDC/1,0000 mA",
        "24VDC/0,500 mA",
        "24VDC/,500 mA",
        "24VDC//500 mA",
        "24VDC/1,,000 mA",
        "24VDC/1,23-1/2 A",
        "24VDC/1,23 1/2 A",
        "24VDC/1.5 1/2 A",
        "24VDC/1-2-1/2 A",
        "480V/1/0 A",
        "24V,1,23 A",
        "24,50A",
        "/500 A",
    ],
)
def test_malformed_current_after_compound_separators_remains_none(raw: str) -> None:
    assert _parse_current(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "24VDC/1,23 W",
        "24VDC/1,0000 W",
        "24VDC/1/0 W",
        "24VDC/1-1/0 W",
        "24VDC/1 1/0 W",
        "24VDC/1/2/3 W",
        "24VDC/,50 W",
        "24VDC//50 W",
        "24V,,50W",
        "24,50W",
        "/500 W",
    ],
)
def test_malformed_power_after_compound_separators_remains_none(raw: str) -> None:
    assert _parse_power(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "2A,1,23 V",
        "2A,1,0000 V",
        "2A,,24V",
        "2A,1,,000 V",
        "500VA,480/1,23 V",
        "100,24V",
        ",24V",
    ],
)
def test_malformed_voltage_after_compound_separators_remains_none(raw: str) -> None:
    assert _parse_volts(raw) == (None, "")
    assert _parse_voltage_field(raw) == (None, "")


def test_e2e_unspaced_compound_ratings_preserve_overload_detection() -> None:
    # Unspaced compound DC supply ratings must still be read so an overload is not hidden.
    for vout, current_raw, expected_a, expected_w in (
        ("24VDC/2500mA", "24VDC/2500mA", 2.5, 60.0),
        ("24 VDC/2500 mA", "24 VDC/2500 mA", 2.5, 60.0),
        ("2A,24V", "24VDC/2,500 mA", 2.5, 60.0),
        ("24VDC", "24VDC/1/2 A", 0.5, 12.0),
        ("24VDC", "24VDC/1-1/2 A", 1.5, 36.0),
    ):
        session = _dc_supply_load_session(
            title="Unspaced DC Compound Rating",
            supply_props={"Vout": vout, "current_a": current_raw},
            load_props={"power_origin": "estimate", "power_w": "55 W"},
        )
        supply = _supply_by_ref(session.power_budget(), "PS1")
        assert supply["voltage"] == pytest.approx(24.0)
        assert supply["rating_a"] == pytest.approx(expected_a)
        assert supply["rating_w"] == pytest.approx(expected_w)
        assert supply["ok_margin"] is False
        assert "control_power_margin" in _check_ids_for_ref(session, "PS1")

    # Unspaced compound AC transformer ratings must still detect steady-state VA overload.
    for va_raw, expected_va in (
        ("480/120V,500VA", 500.0),
        ("24V,50VA", 50.0),
        ("60Hz,500VA", 500.0),
    ):
        ac_session = _ac_transformer_coil_session(
            title="Unspaced AC Compound Rating",
            supply_props={"VA": va_raw, "secondary": "480/120V,500VA"},
            coil_props={"power_origin": "estimate", "coil_va_sealed": "450 VA"},
        )
        ac_supply = _supply_by_ref(ac_session.power_budget(), "T1")
        assert ac_supply["voltage"] == pytest.approx(120.0)
        assert ac_supply["rating_va"] == pytest.approx(expected_va)
        assert ac_supply["ok_margin"] is False
        assert "control_power_margin" in _check_ids_for_ref(ac_session, "T1")

    # Unspaced breaker rating and malformed values after unspaced compound separators.
    blank_session = Session.create("Unspaced Compound Breaker and Malformed")
    base_xf = blank_session.catalog.devices["nema.power.control_transformer"]
    blank_xf_id = "test.power.xf_blank_va_compound"
    base_mcb = blank_session.catalog.devices["iec.breakers.mcb_1p_16a"]
    blank_mcb_id = "test.protection.mcb_blank_in_compound"
    blank_session.catalog.devices[blank_xf_id] = base_xf.model_copy(
        update={"library_id": blank_xf_id, "properties": {}}
    )
    blank_session.catalog.devices[blank_mcb_id] = base_mcb.model_copy(
        update={"library_id": blank_mcb_id, "properties": {}}
    )
    try:
        blank_session.place(blank_xf_id, ref="T1", x=30.0, y=30.0)
        blank_session.place(blank_mcb_id, ref="Q1", x=90.0, y=30.0)
        blank_session.place("nema.contactors.coil", ref="K1", x=160.0, y=30.0)
        blank_session.wire("T1.X1", "Q1.1")
        blank_session.wire("Q1.2", "K1.A1")
        blank_session.wire("K1.A2", "T1.X2")
        sheet = blank_session.project.sheets[0]

        sheet.component("T1").properties.update({"secondary": "480/120V,500VA", "VA": "480/120V,500VA"})
        sheet.component("Q1").properties["In"] = "480V/20A"
        valid_supply = _supply_by_ref(blank_session.power_budget(), "T1")
        assert valid_supply["voltage"] == pytest.approx(120.0)
        assert valid_supply["rating_va"] == pytest.approx(500.0)
        assert valid_supply["protection"][0]["rating_a"] == pytest.approx(20.0)

        sheet.component("T1").properties["VA"] = "480/120V,1,23 VA"
        sheet.component("Q1").properties["In"] = "24VDC/1/0 A"
        bad_supply = _supply_by_ref(blank_session.power_budget(), "T1")
        assert bad_supply["rating_va"] is None
        assert bad_supply["protection"][0]["rating_a"] is None
        assert bad_supply["protection"][0]["ok"] is False
    finally:
        blank_session.catalog.devices.pop(blank_xf_id, None)
        blank_session.catalog.devices.pop(blank_mcb_id, None)
