"""Regression tests for fractional current and power ratings on nameplates."""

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


def _panel_120v_1ph(
    name: str = "Fractional rating check",
    *,
    standard: str = "IEC",
) -> Session:
    session = Session.create(name)
    session.set_title_block(
        company="Example Controls",
        drawing_number="E-102",
        standard=standard,
        rev="A",
        date="2027-01-02",
        rev_description="Issue",
    )
    session.project.properties["voltage"] = 120
    session.project.properties["phases"] = 1
    session.project.properties["frequency"] = 60
    return session


def _place_heater(session: Session, ref: str = "EH1", **props: object) -> None:
    session.place("iec.loads.heater_1ph", ref=ref, x=60, y=60)
    session.set_component_properties(ref, props)


def _place_nema_motor_1ph(session: Session, ref: str = "M1", **props: object) -> None:
    session.place("nema.loads.motor_1ph", ref=ref, x=60, y=60)
    session.set_component_properties(ref, props)


def _place_transformer(session: Session, ref: str = "T1", **props: object) -> None:
    session.place("nema.power.control_transformer", ref=ref, x=120, y=60)
    session.set_component_properties(ref, props)


def _mark_texts(plate) -> list[str]:
    return [mark.text for mark in plate.marks if mark.kind == "text"]


@pytest.mark.parametrize(
    ("raw_fla", "expected_amps", "expected_text"),
    [
        # Simple fractions with A (ASCII and Unicode fraction slash, spaced and attached)
        ("1/2 A", 0.5, "0.5 A"),
        ("1/2A", 0.5, "0.5 A"),
        ("1\u20442 A", 0.5, "0.5 A"),
        ("1\u20442A", 0.5, "0.5 A"),
        ("1/3 A", 1.0 / 3.0, "0.33 A"),
        ("2/3 A", 2.0 / 3.0, "0.67 A"),
        ("1/4 A", 0.25, "0.25 A"),
        ("3/4 A", 0.75, "0.75 A"),
        ("1/5 A", 0.2, "0.2 A"),
        ("4/5 A", 0.8, "0.8 A"),
        ("1/6 A", 1.0 / 6.0, "0.17 A"),
        ("5/6 A", 5.0 / 6.0, "0.83 A"),
        ("1/8 A", 0.125, "0.12 A"),
        ("3/8 A", 0.375, "0.38 A"),
        ("5/8 A", 0.625, "0.62 A"),
        ("7/8 A", 0.875, "0.88 A"),
        ("1/16 A", 1.0 / 16.0, "0.06 A"),
        ("3/16 A", 3.0 / 16.0, "0.19 A"),
        ("5/16 A", 5.0 / 16.0, "0.31 A"),
        ("9/16 A", 9.0 / 16.0, "0.56 A"),
        # Mixed fractions: hyphen and space separators, ASCII and U+2044, attached and spaced
        ("1-1/2 A", 1.5, "1.5 A"),
        ("1-1/2A", 1.5, "1.5 A"),
        ("1 1/2 A", 1.5, "1.5 A"),
        ("1 1/2A", 1.5, "1.5 A"),
        ("2-1/2 A", 2.5, "2.5 A"),
        ("2 3/4 A", 2.75, "2.75 A"),
        ("1-1\u20442 A", 1.5, "1.5 A"),
        ("1 1\u20442 A", 1.5, "1.5 A"),
        ("2-1\u20442A", 2.5, "2.5 A"),
        ("2 3\u20444A", 2.75, "2.75 A"),
        # Milliamp, kiloamp, FLA, amps, and case-insensitive units
        ("1/2 mA", 0.0005, "0 A"),
        ("1/2mA", 0.0005, "0 A"),
        ("12-1/2 mA", 0.0125, "0.01 A"),
        ("1-1/2 mA", 0.0015, "0 A"),
        ("1 1/2 mA", 0.0015, "0 A"),
        ("1\u20442 mA", 0.0005, "0 A"),
        ("1/2 milliamps", 0.0005, "0 A"),
        ("1/2 kA", 500.0, "500 A"),
        ("1-1/2 kA", 1500.0, "1500 A"),
        ("1/2 fla", 0.5, "0.5 A"),
        ("1-1/2 FLA", 1.5, "1.5 A"),
        ("2 1/2 amps", 2.5, "2.5 A"),
        ("1/2 AAC", 0.5, "0.5 A"),
        ("1/2 ADC", 0.5, "0.5 A"),
        ("3/4 a", 0.75, "0.75 A"),
        # Bare fractional values using the field default unit (A)
        ("1/2", 0.5, "0.5 A"),
        ("1-1/2", 1.5, "1.5 A"),
        ("1 1/2", 1.5, "1.5 A"),
        ("2-1/2", 2.5, "2.5 A"),
        ("2 3/4", 2.75, "2.75 A"),
        ("1\u20442", 0.5, "0.5 A"),
        ("1-1\u20442", 1.5, "1.5 A"),
        ("1 1\u20442", 1.5, "1.5 A"),
        # Fraction directly after a compound unit-letter slash separator
        ("24VDC/1/2A", 0.5, "0.5 A"),
        ("24VDC/1-1/2A", 1.5, "1.5 A"),
        ("24VDC/1 1/2 A", 1.5, "1.5 A"),
        ("120VAC 1/2 A", 0.5, "0.5 A"),
    ],
)
def test_fractional_current_ratings_through_build_nameplate(
    raw_fla: str,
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
    assert expected_text in _mark_texts(plate)


@pytest.mark.parametrize(
    ("prop_key", "raw_va", "expected_va"),
    [
        # VA and kVA with simple, mixed-hyphen, and mixed-space fractions
        ("VA", "1/2 VA", 0.5),
        ("VA", "1/2VA", 0.5),
        ("VA", "1-1/2 VA", 1.5),
        ("VA", "1 1/2 VA", 1.5),
        ("VA", "1\u20442 VA", 0.5),
        ("VA", "1-1\u20442VA", 1.5),
        ("VA", "1/2 kVA", 500.0),
        ("VA", "1/2kVA", 500.0),
        ("VA", "1-1/2 kVA", 1500.0),
        ("VA", "1-1/2kVA", 1500.0),
        ("VA", "1 1/2 kVA", 1500.0),
        ("VA", "2-1/2 kVA", 2500.0),
        ("VA", "2 3/4 kVA", 2750.0),
        ("VA", "1\u20442 kVA", 500.0),
        ("VA", "1-1\u20442 kva", 1500.0),
        ("VA", "2 3\u20444 KVA", 2750.0),
        ("VA", "1/2 mVA", 0.0005),
        ("VA", "1/2 MVA", 500_000.0),
        ("VA", "480/120V, 1/2 kVA", 500.0),
        # Bare fractions using the VA field default unit
        ("VA", "1/2", 0.5),
        ("VA", "1-1/2", 1.5),
        ("VA", "1 1/2", 1.5),
        ("VA", "1\u20442", 0.5),
        # Bare fractions using the kva field default unit (1000 VA scale)
        ("kva", "1/2", 500.0),
        ("kva", "1-1/2", 1500.0),
        ("kva", "1 1/2", 1500.0),
        ("kva", "2-1/2", 2500.0),
        ("kva", "2 3/4", 2750.0),
        ("kVA", "1\u20442", 500.0),
        ("kVA", "1-1\u20442", 1500.0),
        ("kVA", "1 1\u20442", 1500.0),
        # Unit-qualified values inside the kVA field
        ("kVA", "1/2 kVA", 500.0),
        ("kVA", "1-1/2 kVA", 1500.0),
        ("kVA", "1/2 VA", 0.5),
    ],
)
def test_fractional_apparent_power_va_and_kva_through_build_nameplate(
    prop_key: str,
    raw_va: str,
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
    ("prop_key", "raw_watts", "expected_watts"),
    [
        ("watts", "1/2 W", 0.5),
        ("watts", "1/2W", 0.5),
        ("watts", "1-1/2 W", 1.5),
        ("watts", "1 1/2 W", 1.5),
        ("watts", "1\u20442 W", 0.5),
        ("watts", "1-1\u20442W", 1.5),
        ("watts", "1/2 kW", 500.0),
        ("watts", "1/2kW", 500.0),
        ("watts", "1-1/2 kW", 1500.0),
        ("watts", "1-1/2kW", 1500.0),
        ("watts", "1 1/2 kW", 1500.0),
        ("watts", "2-1/2 kW", 2500.0),
        ("watts", "2 3/4 kW", 2750.0),
        ("watts", "1\u20442 kW", 500.0),
        ("watts", "1-1\u20442 kw", 1500.0),
        ("watts", "2 3\u20444 KW", 2750.0),
        ("watts", "1/2 mW", 0.0005),
        ("watts", "1/2 MW", 500_000.0),
        ("watts", "1/2 milliwatts", 0.0005),
        ("watts", "1/2 megawatts", 500_000.0),
        ("watts", "1/2 kilowatts", 500.0),
        ("watts", "2-1/2 watts", 2.5),
        ("W", "1/2", 0.5),
        ("power_w", "1-1/2", 1.5),
        ("watts", "1 1/2", 1.5),
        ("watts", "1\u20442", 0.5),
    ],
)
def test_fractional_real_power_watts_and_kw_through_build_nameplate(
    prop_key: str,
    raw_watts: str,
    expected_watts: float,
) -> None:
    session = _panel_120v_1ph()
    _place_heater(session, voltage="120 V", **{prop_key: raw_watts})

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    largest = plate.field("largest_load")
    line = next(item for item in plate.lines if item.ref == "EH1")

    expected_amps = expected_watts / 120.0
    assert line.included is True
    assert line.amperes == pytest.approx(expected_amps)
    assert fla is not None
    assert fla.raw == pytest.approx(expected_amps)
    assert largest is not None
    assert largest.raw == pytest.approx(expected_amps)


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_half_kw_at_120v_single_phase_gives_4_17_a_not_16_67_a(standard: str) -> None:
    session = _panel_120v_1ph(f"Half kW {standard}", standard=standard)
    _place_heater(session, ref="EH1", watts="1/2 kW", voltage="120 V", phases=1)

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    largest = plate.field("largest_load")
    marks = _mark_texts(plate)

    expected = 500.0 / 120.0
    assert fla is not None
    assert fla.raw == pytest.approx(expected, rel=1e-4)
    assert fla.value == "4.17 A"
    assert fla.value != "16.67 A"
    assert largest is not None
    assert largest.raw == pytest.approx(expected, rel=1e-4)
    assert largest.value == "4.17 A"
    assert "4.17 A" in marks
    assert "16.67 A" not in marks


@pytest.mark.parametrize(
    "invalid_rating",
    [
        # Zero denominators
        "1/0 A",
        "2/0 A",
        "1-1/0 A",
        "1 1/0 A",
        "1\u20440 A",
        "1/0",
        "2/0",
        "1-1/0",
        # Negative fractions
        "-1/2 A",
        "-2-1/2 A",
        "-1 1/2 A",
        "\u22121/2 A",
        "-1\u20442 A",
        "-1/2",
        "-2-1/2",
        "-1 1/2",
        # Chained fractions
        "1/2/3 A",
        "1-1/2/3 A",
        "1\u20442\u20443 A",
        "24VDC/1/2/3A",
        "1/2/3",
        # Malformed fractions
        "1/2.5 A",
        "1.5-1/2 A",
        "1.5 1/2 A",
        "1.5/2 A",
        "1/ A",
        "/2 A",
        "1/ 2 A",
        "1-2-1/2 A",
        "1/2-3/4 A",
        "1/2.5",
        "1.5-1/2",
        "1/",
        "/2",
        # Improper, zero-numerator, non-reduced, multi-digit numerator, or unsupported denominator
        "3/2 A",
        "2/2 A",
        "2/4 A",
        "0/2 A",
        "1-3/2 A",
        "1-2/4 A",
        "1 0/2 A",
        "11/16 A",
        "1/7 A",
        "1/10 A",
        "01/2 A",
        "1/02 A",
        "3/2",
        "2/2",
        "2/4",
        "0/2",
        # Ambiguous slash-separated dual ratings
        "10/20 A",
        "15/30 A",
        "20/40 A",
        "120/240 V",
        "10/20",
        "15/30",
    ],
)
def test_rejected_fractional_current_values_stay_unknown(invalid_rating: str) -> None:
    amps, _src = _explicit_load_amps({"FLA": invalid_rating})
    assert amps is None

    session = _panel_120v_1ph()
    _place_heater(session, FLA=invalid_rating, voltage="120 V")

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    largest = plate.field("largest_load")

    assert fla is not None
    assert fla.raw is None
    assert fla.value == ""
    assert largest is not None
    assert largest.raw is None
    assert largest.value == ""


@pytest.mark.parametrize(
    "invalid_power",
    [
        "1/0 W",
        "2/0 kW",
        "1-1/0 kW",
        "-1/2 kW",
        "-2-1/2 W",
        "-1 1/2 kW",
        "1/2/3 kW",
        "1/2.5 kW",
        "1.5-1/2 kW",
        "1/ W",
        "/2 W",
        "3/2 kW",
        "2/2 W",
        "2/4 kW",
        "0/2 kW",
        "10/20 kW",
        "15/30 W",
        "120/240 V",
        "1/0",
        "10/20",
    ],
)
def test_rejected_fractional_watts_values_stay_unknown(invalid_power: str) -> None:
    assert _watts({"watts": invalid_power}) is None

    session = _panel_120v_1ph()
    _place_heater(session, watts=invalid_power, voltage="120 V")

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    assert fla is not None
    assert fla.raw is None
    assert fla.value == ""


@pytest.mark.parametrize(
    ("prop_key", "invalid_va"),
    [
        ("VA", "1/0 VA"),
        ("VA", "2/0 kVA"),
        ("VA", "1-1/0 kVA"),
        ("VA", "-1/2 kVA"),
        ("VA", "-2-1/2 VA"),
        ("VA", "-1 1/2 kVA"),
        ("VA", "1/2/3 VA"),
        ("VA", "1/2.5 kVA"),
        ("VA", "1.5-1/2 kVA"),
        ("VA", "1/ VA"),
        ("VA", "/2 VA"),
        ("VA", "3/2 kVA"),
        ("VA", "2/2 VA"),
        ("VA", "2/4 kVA"),
        ("VA", "0/2 kVA"),
        ("VA", "10/20 VA"),
        ("VA", "15/30 kVA"),
        ("VA", "120/240 V"),
        ("kva", "1/0"),
        ("kva", "-1/2"),
        ("kva", "10/20"),
        ("kva", "2/4"),
    ],
)
def test_rejected_fractional_va_values_stay_unknown(prop_key: str, invalid_va: str) -> None:
    assert _va({prop_key: invalid_va}) is None

    session = _panel_120v_1ph()
    _place_transformer(session, primary="120 V", phases=1, **{prop_key: invalid_va})

    plate = build_nameplate(session.project, session.catalog)
    fla = plate.field("fla")
    assert fla is not None
    assert fla.raw is None
    assert fla.value == ""


def test_existing_decimals_thousands_compound_negative_and_question_mark_unchanged() -> None:
    assert _explicit_load_amps({"FLA": "24VDC/2500mA"})[0] == pytest.approx(2.5)
    assert _explicit_load_amps({"FLA": "24VDC/500mA"})[0] == pytest.approx(0.5)
    assert _explicit_load_amps({"FLA": "120VAC 500mA"})[0] == pytest.approx(0.5)
    assert _explicit_load_amps({"FLA": ".5 A"})[0] == pytest.approx(0.5)
    assert _explicit_load_amps({"FLA": "1.5 kA"})[0] == pytest.approx(1500.0)
    assert _explicit_load_amps({"FLA": "-5 A"})[0] is None
    assert _explicit_load_amps({"FLA": "?"})[0] is None
    assert _explicit_load_amps({"FLA": "1,23 A"})[0] is None
    assert _explicit_load_amps({"FLA": "1,0000 A"})[0] is None
    assert _explicit_load_amps({"FLA": 0})[0] == pytest.approx(0.0)
    assert _explicit_load_amps({"FLA": True})[0] is None

    assert _va({"VA": "480/120V, 500VA"}) == pytest.approx(500.0)
    assert _va({"VA": "480/120V,500VA"}) == pytest.approx(500.0)
    assert _va({"VA": "1,000 VA"}) == pytest.approx(1000.0)
    assert _va({"VA": "1,200.5 VA"}) == pytest.approx(1200.5)
    assert _va({"VA": "-500 VA"}) is None
    assert _va({"VA": "?"}) is None

    session = _panel_120v_1ph("Compound preservation check")
    _place_heater(session, ref="EH1", FLA="24VDC/500mA", voltage="120 V")
    _place_heater(session, ref="EH2", FLA="24VDC/2500mA", voltage="120 V")
    _place_transformer(session, ref="T1", VA="480/120V, 500VA", primary="120 V", phases=1)

    plate = build_nameplate(session.project, session.catalog)
    expected_total = 0.5 + 2.5 + (500.0 / 120.0)
    assert plate.field("fla").raw == pytest.approx(expected_total)
    assert plate.field("largest_load").raw == pytest.approx(2.5)


def test_iec_and_nema_drawings_compute_fields_and_printed_marks() -> None:
    iec_session = _panel_120v_1ph("IEC fractional panel", standard="IEC")
    _place_heater(iec_session, ref="EH1", FLA="1-1/2 A", voltage="120 V")
    _place_heater(iec_session, ref="EH2", watts="1/2 kW", voltage="120 V")
    _place_transformer(iec_session, ref="T1", kva="1/2", primary="120 V", phases=1)

    iec_plate = build_nameplate(iec_session.project, iec_session.catalog)
    iec_expected_fla = 1.5 + (500.0 / 120.0) + (500.0 / 120.0)
    iec_expected_largest = 500.0 / 120.0
    assert iec_plate.field("fla").raw == pytest.approx(iec_expected_fla)
    assert iec_plate.field("fla").value == "9.83 A"
    assert iec_plate.field("largest_load").raw == pytest.approx(iec_expected_largest)
    assert iec_plate.field("largest_load").value == "4.17 A"
    iec_marks = _mark_texts(iec_plate)
    assert "9.83 A" in iec_marks
    assert "4.17 A" in iec_marks

    nema_session = _panel_120v_1ph("NEMA fractional panel", standard="NEMA/ANSI")
    _place_nema_motor_1ph(nema_session, ref="M1", FLA="2-1/2 A", voltage="120 V", phases=1)
    _place_heater(nema_session, ref="EH1", watts="1/2 kW", voltage="120 V", phases=1)
    _place_transformer(nema_session, ref="T1", kVA="1 1/2", primary="120 V", phases=1)

    nema_plate = build_nameplate(nema_session.project, nema_session.catalog)
    nema_expected_fla = 2.5 + (500.0 / 120.0) + (1500.0 / 120.0)
    nema_expected_largest = 500.0 / 120.0
    assert nema_plate.field("fla").raw == pytest.approx(nema_expected_fla)
    assert nema_plate.field("fla").value == "19.17 A"
    assert nema_plate.field("largest_load").raw == pytest.approx(nema_expected_largest)
    assert nema_plate.field("largest_load").value == "4.17 A"
    nema_marks = _mark_texts(nema_plate)
    assert "19.17 A" in nema_marks
    assert "4.17 A" in nema_marks


@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
def test_session_save_and_reopen_round_trip_preserves_fractional_nameplate(
    tmp_path: Path,
    standard: str,
) -> None:
    session = _panel_120v_1ph(f"Round trip {standard}", standard=standard)
    if standard == "IEC":
        _place_heater(session, ref="EH1", FLA="2-1/2 A", voltage="120 V")
    else:
        _place_nema_motor_1ph(session, ref="M1", FLA="2-1/2 A", voltage="120 V", phases=1)
    _place_heater(session, ref="EH2", FLA="1\u20442 A", voltage="120 V")
    _place_heater(session, ref="EH3", watts="1/2 kW", voltage="120 V", phases=1)
    _place_transformer(session, ref="T1", kva="1 1/2", primary="120 V", phases=1)

    before = build_nameplate(session.project, session.catalog)
    dest = tmp_path / f"fractional_{standard.lower().replace('/', '_')}.pcad.yaml"
    session.save(dest)

    reopened = Session.open(dest)
    after = build_nameplate(reopened.project, reopened.catalog)

    expected_fla = 2.5 + 0.5 + (500.0 / 120.0) + (1500.0 / 120.0)
    assert before.field("fla").raw == pytest.approx(expected_fla)
    assert after.field("fla").raw == pytest.approx(before.field("fla").raw)
    assert after.field("fla").value == before.field("fla").value == "19.67 A"
    assert after.field("largest_load").raw == pytest.approx(before.field("largest_load").raw)
    assert after.field("largest_load").value == before.field("largest_load").value == "4.17 A"
    assert _mark_texts(after) == _mark_texts(before)
