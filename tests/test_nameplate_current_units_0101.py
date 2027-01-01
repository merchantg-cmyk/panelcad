"""Regression tests for unit-aware nameplate current and power parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.electrical.nameplate import (
    _explicit_load_amps,
    _va,
    _watts,
    build_nameplate,
)


def _panel_120v_1ph(name: str = "Unit parse check") -> Session:
    session = Session.create(name)
    session.set_title_block(
        company="Example Controls",
        drawing_number="E-101",
        standard="IEC",
        rev="A",
        date="2026-10-08",
        rev_description="Issue",
    )
    session.project.properties["voltage"] = 120
    session.project.properties["phases"] = 1
    session.project.properties["frequency"] = 60
    return session


def _place_heater(session: Session, ref: str = "EH1", **props: object) -> None:
    session.place("iec.loads.heater_1ph", ref=ref, x=60, y=60)
    session.set_component_properties(ref, props)


def _place_transformer(session: Session, ref: str = "T1", **props: object) -> None:
    session.place("nema.power.control_transformer", ref=ref, x=120, y=60)
    session.set_component_properties(ref, props)


@pytest.mark.parametrize(
    ("raw_fla", "expected_amps", "expected_text"),
    [
        ("500 mA", 0.5, "0.5 A"),
        ("250mA", 0.25, "0.25 A"),
        (".5 A", 0.5, "0.5 A"),
        (".5", 0.5, "0.5 A"),
        ("1.5 kA", 1500.0, "1500 A"),
        ("1.5kA", 1500.0, "1500 A"),
        ("2.5 FLA", 2.5, "2.5 A"),
        (".75 amps", 0.75, "0.75 A"),
        ("120VAC 500mA", 0.5, "0.5 A"),
        ("500mA 120VAC", 0.5, "0.5 A"),
        ("24VDC 250mA", 0.25, "0.25 A"),
        ("250mA 24VDC", 0.25, "0.25 A"),
        ("120V 60Hz 1PH 500mA", 0.5, "0.5 A"),
        ("500mA 60Hz 1PH 120VAC", 0.5, "0.5 A"),
        ("2", 2.0, "2 A"),
        (2, 2.0, "2 A"),
        ("0.5", 0.5, "0.5 A"),
        ("2 A", 2.0, "2 A"),
        (0, 0.0, "0 A"),
        ("0", 0.0, "0 A"),
        ("0 mA", 0.0, "0 A"),
    ],
)
def test_heater_fla_unit_parsing_through_build_nameplate(
    raw_fla: object,
    expected_amps: float,
    expected_text: str,
) -> None:
    session = _panel_120v_1ph()
    _place_heater(session, FLA=raw_fla, voltage="120 V")

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    largest = plate.field("largest_load")

    assert fla is not None
    assert fla.raw == pytest.approx(expected_amps)
    assert fla.value == expected_text
    assert largest is not None
    assert largest.raw == pytest.approx(expected_amps)
    assert largest.value == expected_text


def test_24vdc_compound_current_on_24v_supply() -> None:
    session = Session.create("Control supply panel")
    session.project.properties["voltage"] = 24
    session.project.properties["phases"] = 1
    session.project.properties["frequency"] = 60
    _place_heater(session, FLA="24VDC 250mA", voltage="24 V")

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")

    assert fla is not None
    assert fla.raw == pytest.approx(0.25)
    assert fla.value == "0.25 A"


@pytest.mark.parametrize(
    "invalid_fla",
    [
        "120 V",
        "120VAC",
        "24VDC",
        "120 AC",
        "120AC",
        "60 Hz",
        "1PH",
        "3-phase",
        "500 VA",
        "500 W",
        "500 mV",
        "500 mW",
        "500 mVA",
        "500 mAh",
        "10 max",
        "14 AWG",
        "500 foo",
        True,
        False,
        "",
        None,
    ],
)
def test_non_current_values_are_unknown_in_build_nameplate(invalid_fla: object) -> None:
    session = _panel_120v_1ph()
    _place_heater(session, FLA=invalid_fla, voltage="120 V")

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")

    assert fla is not None
    assert fla.value == ""
    assert fla.raw is None


@pytest.mark.parametrize(
    ("prop_key", "raw_watts", "expected_watts"),
    [
        ("watts", "500 mW", 0.5),
        ("watts", "1.2 kW", 1200.0),
        ("W", ".5 kW", 500.0),
        ("W", ".5 W", 0.5),
        ("power_w", ".5", 0.5),
        ("watts", "120VAC 60Hz 1PH 1.2 kW", 1200.0),
        ("watts", "1.2 kW 120VAC 60Hz 1PH", 1200.0),
        ("watts", "120VAC 500mW", 0.5),
        ("watts", 240, 240.0),
        ("watts", "240", 240.0),
        ("watts", 0, 0.0),
    ],
)
def test_watts_unit_parsing_through_build_nameplate(
    prop_key: str,
    raw_watts: object,
    expected_watts: float,
) -> None:
    session = _panel_120v_1ph()
    _place_heater(session, voltage="120 V", **{prop_key: raw_watts})

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    line = next(item for item in plate.lines if item.ref == "EH1")

    expected_amps = expected_watts / 120.0
    assert line.included is True
    assert line.amperes == pytest.approx(expected_amps)
    assert fla is not None
    assert fla.raw == pytest.approx(expected_amps)


@pytest.mark.parametrize(
    "invalid_watts",
    ["120 V", "120VAC", "60 Hz", "3PH", "500 VA", "10 A", "120 AC", "500 foo", True, False, ""],
)
def test_non_watt_values_are_unknown_in_build_nameplate(invalid_watts: object) -> None:
    session = _panel_120v_1ph()
    _place_heater(session, voltage="120 V", watts=invalid_watts)

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")

    assert fla is not None
    assert fla.value == ""
    assert fla.raw is None


@pytest.mark.parametrize(
    ("prop_key", "raw_va", "expected_va"),
    [
        ("VA", "1.5 kVA", 1500.0),
        ("VA", ".5 kVA", 500.0),
        ("VA", "500 mVA", 0.5),
        ("VA", "500mVA", 0.5),
        ("VA", "120VAC 60Hz 1PH 1.5 kVA", 1500.0),
        ("VA", "1.5 kVA 120VAC 60Hz 1PH", 1500.0),
        ("VA", "480 VA", 480.0),
        ("VA", ".5", 0.5),
        ("VA", 120, 120.0),
        ("kVA", 1.5, 1500.0),
        ("kva", "1.5", 1500.0),
        ("kva", ".5", 500.0),
        ("kVA", "1.5 kVA", 1500.0),
        ("kVA", ".5 kVA", 500.0),
        ("kVA", "500 VA", 500.0),
        ("kVA", "500 mVA", 0.5),
        ("kVA", "120VAC 60Hz 1.5 kVA", 1500.0),
        ("kVA", 0, 0.0),
    ],
)
def test_apparent_power_va_and_kva_parsing_through_build_nameplate(
    prop_key: str,
    raw_va: object,
    expected_va: float,
) -> None:
    session = _panel_120v_1ph()
    _place_transformer(session, primary="120 V", phases=1, **{prop_key: raw_va})

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    line = next(item for item in plate.lines if item.ref == "T1")

    expected_amps = expected_va / 120.0
    assert line.included is True
    assert line.amperes == pytest.approx(expected_amps)
    assert fla is not None
    assert fla.raw == pytest.approx(expected_amps)


@pytest.mark.parametrize(
    ("prop_key", "invalid_va"),
    [
        ("VA", "120 V"),
        ("VA", "120 VAC"),
        ("VA", "120VAC"),
        ("VA", "60 Hz"),
        ("VA", "3PH"),
        ("VA", "500 W"),
        ("VA", "10 A"),
        ("VA", "500 foo"),
        ("kVA", "120 V"),
        ("kVA", "120 VAC"),
        ("kVA", "60 Hz"),
        ("kVA", "500 W"),
        ("VA", True),
        ("VA", False),
    ],
)
def test_non_va_values_are_unknown_in_build_nameplate(prop_key: str, invalid_va: object) -> None:
    session = _panel_120v_1ph()
    _place_transformer(session, primary="120 V", phases=1, **{prop_key: invalid_va})

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")

    assert fla is not None
    assert fla.value == ""
    assert fla.raw is None


def test_milli_and_mega_prefixes_remain_case_distinct() -> None:
    assert _watts({"watts": "500 mW"}) == pytest.approx(0.5)
    assert _watts({"watts": "1 MW"}) == pytest.approx(1_000_000.0)
    assert _va({"VA": "500 mVA"}) == pytest.approx(0.5)
    assert _va({"VA": "1 MVA"}) == pytest.approx(1_000_000.0)
    assert _explicit_load_amps({"FLA": "500 mA"}) == (pytest.approx(0.5), "drawing FLA")
    mega_amps, _src = _explicit_load_amps({"FLA": "1 MA"})
    assert mega_amps != pytest.approx(0.001)
    assert mega_amps == pytest.approx(1_000_000.0)

    session = _panel_120v_1ph()
    _place_heater(session, ref="H1", voltage="120 V", watts="1 MW")
    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").raw == pytest.approx(1_000_000.0 / 120.0)

    session_mva = _panel_120v_1ph("Mega VA")
    _place_transformer(session_mva, ref="T1", primary="120 V", phases=1, VA="1 MVA")
    plate_mva = build_nameplate(session_mva.project, session_mva.catalog)
    assert plate_mva.field("fla").raw == pytest.approx(1_000_000.0 / 120.0)


@pytest.mark.parametrize(
    ("raw_in", "expected_ocpd"),
    [
        ("500 mA", 0.5),
        (".5 A", 0.5),
        ("1.5 kA", 1500.0),
        ("480VAC 100A", 100.0),
        ("100A 65kAIC", 100.0),
        ("65kAIC 100A", 100.0),
        ("480 V", None),
        ("60 Hz", None),
    ],
)
def test_main_ocpd_rating_parsing_through_build_nameplate(
    raw_in: str,
    expected_ocpd: float | None,
) -> None:
    session = _panel_120v_1ph()
    session.place("nema.breakers.mcb_3p_32a", ref="CB1", x=30, y=30)
    session.set_component_properties("CB1", {"main": "yes", "In": raw_in})

    plate = build_nameplate(session.project, session.catalog)
    ocpd = plate.field("max_ocpd")

    assert ocpd is not None
    if expected_ocpd is None:
        assert ocpd.raw is None
        assert ocpd.value == ""
    else:
        assert ocpd.raw == pytest.approx(expected_ocpd)


def test_ocpd_comparison_uses_scaled_current_units() -> None:
    low_load = _panel_120v_1ph("Milliamp under 1 A OCPD")
    _place_heater(low_load, FLA="500 mA", voltage="120 V")
    low_load.place("nema.breakers.mcb_3p_32a", ref="CB1", x=30, y=30)
    low_load.set_component_properties("CB1", {"main": "yes", "In": "1 A"})
    plate_low = build_nameplate(low_load.project, low_load.catalog)
    assert not any(issue["check"] == "nameplate_fla_above_ocpd" for issue in plate_low.issues)

    high_load = _panel_120v_1ph("Kiloamp over 100 A OCPD")
    _place_heater(high_load, FLA="1.5 kA", voltage="120 V")
    high_load.place("nema.breakers.mcb_3p_32a", ref="CB1", x=30, y=30)
    high_load.set_component_properties("CB1", {"main": "yes", "In": "100 A"})
    plate_high = build_nameplate(high_load.project, high_load.catalog)
    assert any(issue["check"] == "nameplate_fla_above_ocpd" for issue in plate_high.issues)


@pytest.mark.parametrize(
    ("raw_fla", "expected_text", "forbidden_text"),
    [
        ("500 mA", "0.5 A", "500 A"),
        ("250mA", "0.25 A", "250 A"),
        (".5 A", "0.5 A", "5 A"),
        ("1.5 kA", "1500 A", "1.5 A"),
        ("120VAC 500mA", "0.5 A", "120 A"),
        ("24VDC 250mA", "0.25 A", "24 A"),
    ],
)
def test_exported_nameplate_pdf_renders_unit_scaled_fla(
    tmp_path: Path,
    raw_fla: str,
    expected_text: str,
    forbidden_text: str,
) -> None:
    from panelcad.render.print_package import extract_pdf_text

    session = _panel_120v_1ph()
    _place_heater(session, FLA=raw_fla, voltage="120 V")

    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").value == expected_text

    pdf = tmp_path / "plate.pdf"
    session.nameplate_export(pdf=pdf)
    assert pdf.is_file()

    text = " ".join(extract_pdf_text(pdf, 0).split())
    assert f"FULL-LOAD CURRENT {expected_text}" in text
    assert f"FULL-LOAD CURRENT {forbidden_text}" not in text


def test_end_to_end_mixed_current_watts_and_kva_nameplate_pdf(tmp_path: Path) -> None:
    from panelcad.render.print_package import extract_pdf_text

    session = _panel_120v_1ph("Mixed units panel")
    _place_heater(session, ref="EH1", FLA="120VAC 500mA", voltage="120 V")
    _place_heater(session, ref="EH2", watts="1.2 kW", voltage="120 V")
    _place_transformer(session, ref="T1", kVA="1.5 kVA", primary="120 V", phases=1)

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    assert fla is not None
    assert fla.raw == pytest.approx(23.0)
    assert fla.value == "23 A"

    pdf = tmp_path / "mixed.pdf"
    session.nameplate_export(pdf=pdf)
    text = " ".join(extract_pdf_text(pdf, 0).split())
    assert "FULL-LOAD CURRENT 23 A" in text
    assert "LARGEST MOTOR OR LOAD 10 A" in text


def test_current_override_unit_parsing_and_ocpd_check() -> None:
    session = _panel_120v_1ph("Override units")
    session.place("nema.breakers.mcb_3p_32a", ref="CB1", x=30, y=30)
    session.set_component_properties("CB1", {"main": "yes", "In": "1 A"})

    session.nameplate_set(fla="500 mA")
    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").raw == pytest.approx(0.5)
    assert not any(issue["check"] == "nameplate_fla_above_ocpd" for issue in plate.issues)

    session.nameplate_set(fla=".5")
    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").value == "0.5 A"
    assert plate.field("fla").raw == pytest.approx(0.5)

    session.nameplate_set(fla="1.5 kA")
    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").raw == pytest.approx(1500.0)
    assert any(issue["check"] == "nameplate_fla_above_ocpd" for issue in plate.issues)

    session.nameplate_set(fla="120 V")
    plate = build_nameplate(session.project, session.catalog)
    assert plate.field("fla").raw == "120 V"
    assert not any(issue["check"] == "nameplate_fla_above_ocpd" for issue in plate.issues)


def test_shipped_example_nameplate_unchanged() -> None:
    example = (
        Path(__file__).resolve().parents[1]
        / "examples"
        / "panels"
        / "01_dol_motor_starter.pcad.yaml"
    )
    session = Session.open(example)
    plate = build_nameplate(session.project, session.catalog, include_marks=False)
    assert plate.field("fla").value == "7.6 A"
    assert plate.field("fla").raw == pytest.approx(7.6)
    assert plate.field("max_ocpd").value == "16 A"
    assert plate.field("max_ocpd").raw == pytest.approx(16.0)
    assert plate.field("largest_load").raw == pytest.approx(7.6)
    t1 = next(line for line in plate.lines if line.ref == "T1")
    assert t1.amperes == pytest.approx(100.0 / (3.0**0.5 * 480.0))
