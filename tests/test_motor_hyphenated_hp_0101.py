"""Regression tests for hyphenated mixed-fraction motor horsepower parsing."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from panelcad.core.checks import Finding, run_checks
from panelcad.core.motor_sizing import (
    _TABLE_430_248,
    _TABLE_430_250,
    _hp_text,
    parse_hp,
    size_motor_circuit,
)
from panelcad.core.sizing_checks import SIZING_CHECKS
from panelcad.examples.dol import build_dol


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1-1/2", 1.5),
        ("1-1/2 HP", 1.5),
        ("1-1/2 hp", 1.5),
        ("1-1/2 Hp", 1.5),
        (" 1-1/2 HP ", 1.5),
        ("7-1/2", 7.5),
        ("7-1/2 HP", 7.5),
        ("7-1/2 hp", 7.5),
        ("1 - 1/2", 1.5),
        ("1 - 1 / 2", 1.5),
        ("10-1/2", 10.5),
        ("2-3/4", 2.75),
        ("1\u20131/2", 1.5),
        ("7\u20131/2 HP", 7.5),
        ("1 \u2013 1/2 hp", 1.5),
    ],
)
def test_parse_hp_hyphenated_mixed_fractions(raw: str, expected: float) -> None:
    assert parse_hp(raw) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\u00bd", 0.5),
        ("\u00be", 0.75),
        ("\u00be HP", 0.75),
        ("1\u00bd", 1.5),
        ("1 \u00bd", 1.5),
        ("1-\u00bd", 1.5),
        ("7\u00bd HP", 7.5),
    ],
)
def test_parse_hp_unicode_vulgar_fractions(raw: str, expected: float) -> None:
    assert parse_hp(raw) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1.5, 1.5),
        (7.5, 7.5),
        (5, 5.0),
        ("1.5", 1.5),
        ("7.5", 7.5),
        ("0.75", 0.75),
        ("1.5 HP", 1.5),
        ("1 1/2", 1.5),
        ("7 1/2 HP", 7.5),
        ("1/2", 0.5),
        ("3/4 HP", 0.75),
        ("1/6", 1.0 / 6.0),
        ("1/3", 1.0 / 3.0),
        ("5-10", 0.5),
        ("1-2", 0.5),
        (None, None),
        ("", None),
    ],
)
def test_parse_hp_preserves_existing_formats(raw: Any, expected: float | None) -> None:
    result = parse_hp(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(
    "raw",
    [
        "1-1/0",
        "1-1/0 HP",
        "1\u20131/0",
        "1/0",
        "1/0 HP",
        "1 1/0",
        "1 1/0 HP",
    ],
)
def test_parse_hp_zero_denominator_raises_value_error(raw: str) -> None:
    with pytest.raises(ValueError, match="zero denominator"):
        parse_hp(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "-1-1/2",
        "-7-1/2 HP",
        "-1 1/2",
        "-1\u20131/2",
        "-1/2",
        "-\u00bd",
        "-1\u00bd",
        "1-1/2-2",
        "1-1/2-3",
        "1-1/2 - 2-1/2",
        "1-1/2 to 2",
        "1-1/2 hp extra",
        "1-1/2 extra",
        "extra 1-1/2",
        "1\u00bd extra",
        "1--1/2",
        "1-1/",
        "1-/2",
        "1-1/2/3",
        "abc",
        "HP",
        "   ",
    ],
)
def test_parse_hp_rejects_negative_ranges_trailing_junk_and_malformed(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_hp(raw)


@pytest.mark.parametrize("hp_text", ["1-1/2", "1-1/2 HP", "1-1/2 hp", "1 - 1/2", "1\u20131/2 HP"])
def test_size_motor_circuit_1_5_hp_matches_numeric(hp_text: str) -> None:
    numeric = size_motor_circuit(hp=1.5, volts=460, phases=3)
    sized = size_motor_circuit(hp=hp_text, volts=460, phases=3)
    assert sized["ok"] is True
    assert sized["hp"] == 1.5
    assert sized["flc_a"] == 3.0
    assert sized["wire"]["gauge"] == "14 AWG"
    assert sized == numeric


@pytest.mark.parametrize("hp_text", ["7-1/2", "7-1/2 HP", "7-1/2 hp", "7\u20131/2 HP"])
def test_size_motor_circuit_7_5_hp_matches_numeric(hp_text: str) -> None:
    numeric = size_motor_circuit(hp=7.5, volts=460, phases=3)
    sized = size_motor_circuit(hp=hp_text, volts=460, phases=3)
    assert sized["ok"] is True
    assert sized["hp"] == 7.5
    assert sized["flc_a"] == 11.0
    assert sized["wire"]["gauge"] == "14 AWG"
    assert sized == numeric


def test_hp_text_round_trip_for_standard_table_horsepowers() -> None:
    table_hps = sorted({row[0] for row in _TABLE_430_248} | {row[0] for row in _TABLE_430_250})
    assert 1.5 in table_hps
    assert 7.5 in table_hps
    assert _hp_text(1.5) == "1-1/2"
    assert _hp_text(7.5) == "7-1/2"
    for hp in table_hps:
        formatted = _hp_text(hp)
        assert parse_hp(formatted) == pytest.approx(hp, abs=1e-9), (hp, formatted)
        assert parse_hp(f"{formatted} HP") == pytest.approx(hp, abs=1e-9), (hp, formatted)


def _dol_findings_for_hp(hp_value: Any) -> list[Finding]:
    session = build_dol()
    session.set_component_properties(
        "M1",
        {"hp": hp_value, "voltage": "480 V", "phases": 3},
        sheet_id="power",
    )
    power = session.sheet("power")
    for wire in power.wires:
        wire.gauge = "18 AWG"
    return run_checks(session.project, session.catalog)


def test_run_checks_dol_7_5_hp_hyphenated_matches_numeric() -> None:
    numeric_findings = _dol_findings_for_hp(7.5)
    hyphen_findings = _dol_findings_for_hp("7-1/2 HP")

    expected_sizing_counts = {
        "wire_undersized": 9,
        "contactor_undersized": 1,
        "overload_range_misses_fla": 1,
    }
    numeric_sizing = Counter(f.check for f in numeric_findings if f.check in SIZING_CHECKS)
    hyphen_sizing = Counter(f.check for f in hyphen_findings if f.check in SIZING_CHECKS)
    assert numeric_sizing == expected_sizing_counts
    assert hyphen_sizing == expected_sizing_counts
    assert len(hyphen_findings) == len(numeric_findings)
    assert hyphen_findings == numeric_findings
