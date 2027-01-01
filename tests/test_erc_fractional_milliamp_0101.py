"""Regression tests for fractional, leading-decimal, and milliamp current parsing in ERC checks."""

from __future__ import annotations

from typing import Any

import pytest

from panelcad.core.checks import (
    _NUM_RE,
    Finding,
    parse_amp_range,
    parse_amps,
    parse_volts,
    run_checks,
)
from panelcad.examples.dol import build_dol


def _dol_overload_findings(
    m1_fla: Any,
    f1_setting: Any,
    f1_range: Any,
) -> list[Finding]:
    """Run design checks on the DOL example with custom M1 FLA and F1 setting/range."""

    session = build_dol()
    session.set_component_properties("M1", {"FLA": m1_fla}, sheet_id="power")
    session.set_component_properties(
        "F1",
        {"setting": f1_setting, "range": f1_range},
        sheet_id="power",
    )
    findings = run_checks(session.project, session.catalog)
    return [
        finding
        for finding in findings
        if "overload" in finding.check and finding.ref in {"F1", "M1"}
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Simple fractions
        ("1/2 A", 0.5),
        ("1/2A", 0.5),
        ("1/4 A", 0.25),
        ("3/4 A", 0.75),
        ("1/8 A", 0.125),
        ("1 / 2 A", 0.5),
        ("1\u20442 A", 0.5),
        ("1/2 mA", 0.0005),
        ("1/2", 0.5),
        ("1/4", 0.25),
        # Mixed fractions: hyphen, space, and en dash
        ("1-1/2 A", 1.5),
        ("1-1/2A", 1.5),
        ("1 1/2 A", 1.5),
        ("1\u20131/2 A", 1.5),
        ("1 - 1/2 A", 1.5),
        ("1 \u2013 1/2 A", 1.5),
        ("2-3/4 A", 2.75),
        ("1-1/2 mA", 0.0015),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
        ("1\u20131/2", 1.5),
        # Unicode vulgar fractions
        ("\u00bd A", 0.5),
        ("\u00bdA", 0.5),
        ("\u00bc A", 0.25),
        ("\u00be A", 0.75),
        ("1\u00bd A", 1.5),
        ("1\u00bdA", 1.5),
        ("1 \u00bd A", 1.5),
        ("1-\u00bd A", 1.5),
        ("1\u2013\u00bd A", 1.5),
        ("\u00bd mA", 0.0005),
        ("\u00bd", 0.5),
        ("1\u00bd", 1.5),
        # Leading decimals and standard decimals
        (".5 A", 0.5),
        (".5A", 0.5),
        (".25 A", 0.25),
        (".5 mA", 0.0005),
        (".5", 0.5),
        ("0.5 A", 0.5),
        ("0.5", 0.5),
    ],
)
def test_parse_amps_fractions_and_leading_decimals(raw: str, expected: float) -> None:
    result = parse_amps(raw)
    assert result == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("500 mA", 0.5),
        ("500mA", 0.5),
        ("250mA", 0.25),
        ("250 mA", 0.25),
        ("250 ma", 0.25),
        ("250 MA", 0.25),
        ("250 Ma", 0.25),
        ("160 mA", 0.16),
        ("1.5 mA", 0.0015),
        ("24 VDC 500 mA", 0.5),
        ("500 mA @ 24 VDC", 0.5),
    ],
)
def test_parse_amps_milliamps(raw: str, expected: float) -> None:
    result = parse_amps(raw)
    assert result == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("65kA", None),
        ("65 kA", None),
        ("65 KA", None),
        ("100 kA at 240 V, 65 kA at 480Y/277 V, 25 kA at 600Y/347 V", None),
        ("1/2 kA", None),
        ("65kA, 20 A", 20.0),
        ("65 kA, 20 A", 20.0),
        ("65kA,20A", 20.0),
        ("65kA, 500 mA", 0.5),
        ("65kA, 1/2 A", 0.5),
        ("10/5 kA, 20 A", 20.0),
    ],
)
def test_parse_amps_skips_ka_ratings(raw: str, expected: float | None) -> None:
    result = parse_amps(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    "raw",
    [
        # Zero denominators
        "1/0 A",
        "0/0 A",
        "1-1/0 A",
        "1 1/0 A",
        "1\u20131/0 A",
        "1/0 mA",
        "1/0",
        "1-1/0",
        # Improper slash pairs (e.g. dual-voltage nameplate currents)
        "10/5 A",
        "10/5A",
        "10/5 mA",
        "20/10 A",
        "5/5 A",
        "3/2 A",
        "1-3/2 A",
        "4.8/2.4 A",
        "10/5",
        "1/2/4 A",
        "1 / 2 / 4 A",
    ],
)
def test_parse_amps_rejects_zero_denominators_and_improper_slash_pairs(raw: str) -> None:
    assert parse_amps(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("20A/480V", 20.0),
        ("20 A/480 V", 20.0),
        ("20 A / 480 V", 20.0),
        ("500mA/24V", 0.5),
        ("1/2A/480V", 0.5),
        ("480V/20A", 20.0),
    ],
)
def test_parse_amps_preserves_unit_attached_before_slash(raw: str, expected: float) -> None:
    assert parse_amps(raw) == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,000 A", 1000.0),
        ("1,000A", 1000.0),
        ("1,250.5 A", 1250.5),
        ("1,000 mA", 1.0),
        ("1,000", 1000.0),
        ("1,00 A", None),
        ("1,0000 A", None),
        ("0,500 A", None),
        ("1.2.3 A", None),
        ("..5 A", None),
        ("-5 A", None),
        ("-1-1/2 A", None),
        ("M1A", None),
    ],
)
def test_parse_amps_grouped_thousands_and_malformed_tokens(
    raw: str,
    expected: float | None,
) -> None:
    result = parse_amps(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10 A", 10.0),
        ("10A", 10.0),
        ("10a", 10.0),
        ("10", 10.0),
        (10, 10.0),
        (0.5, 0.5),
        ("24 VAC 10 A", 10.0),
        ("65kA, 20 A", 20.0),
        ("2 A @ 24 VDC", 2.0),
        # Hyphenated ranges must not be treated as negative numbers
        ("10-20 A", 20.0),
        ("10\u201320 A", 20.0),
        ("6-9A", 9.0),
        ("1.6-10A", 10.0),
        ("160-250 mA", 0.25),
        (".16-.25 A", 0.25),
        ("1/2-3/4 A", 0.75),
        ("1-1/2-2-1/2 A", 2.5),
        # Context prefixes that must not interfere
        ("1/0 AWG 10 A", 10.0),
        ("230/460V 10 A", 10.0),
        ("Form C 1A", 1.0),
        ("M1 1/2 A", 0.5),
        # Non-current / empty values
        (None, None),
        ("", None),
        ("   ", None),
        ("24 VAC", None),
        ("10-20", None),
        (False, None),
        (True, None),
        (0, None),
    ],
)
def test_parse_amps_preserves_existing_behavior(raw: Any, expected: float | None) -> None:
    result = parse_amps(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Shared trailing unit
        ("160-250 mA", (0.16, 0.25)),
        ("160-250mA", (0.16, 0.25)),
        ("160 - 250 mA", (0.16, 0.25)),
        ("160\u2013250 mA", (0.16, 0.25)),
        ("160-250 MA", (0.16, 0.25)),
        (".16-.25 A", (0.16, 0.25)),
        (".16-.25A", (0.16, 0.25)),
        ("0.16-0.25 A", (0.16, 0.25)),
        ("6-9 A", (6.0, 9.0)),
        ("6-9A", (6.0, 9.0)),
        ("1.6-10A", (1.6, 10.0)),
        ("6-9", (6.0, 9.0)),
        (".16-.25", (0.16, 0.25)),
        # Per-end units
        ("500 mA - 1 A", (0.5, 1.0)),
        ("500mA-1A", (0.5, 1.0)),
        ("500 mA \u2013 1.5 A", (0.5, 1.5)),
        ("1 A - 500 mA", (0.5, 1.0)),
        ("250 mA - 500 mA", (0.25, 0.5)),
        ("250 mA - .5 A", (0.25, 0.5)),
        ("500 mA - 1-1/2 A", (0.5, 1.5)),
        # Fractional, Unicode vulgar, and grouped-thousand ranges
        ("1/4-1/2 A", (0.25, 0.5)),
        ("1/4 - 1/2 A", (0.25, 0.5)),
        ("1/2 - 1-1/2 A", (0.5, 1.5)),
        ("1-1/2 - 2-1/2 A", (1.5, 2.5)),
        ("1-1/2-2-1/2 A", (1.5, 2.5)),
        ("\u00bc-\u00bd A", (0.25, 0.5)),
        ("1\u00bd - 2\u00bd A", (1.5, 2.5)),
        ("1,000-2,000 mA", (1.0, 2.0)),
        # kA prefix skipped before valid range
        ("10-20 kA, 1.6-2.5 A", (1.6, 2.5)),
        ("65 kA, 160-250 mA", (0.16, 0.25)),
    ],
)
def test_parse_amp_range_shared_and_per_end_units(
    raw: str,
    expected: tuple[float, float],
) -> None:
    result = parse_amp_range(raw)
    assert result is not None
    assert result[0] == pytest.approx(expected[0], abs=1e-12)
    assert result[1] == pytest.approx(expected[1], abs=1e-12)


@pytest.mark.parametrize(
    "raw",
    [
        # Mixed fractions must not be split into ranges
        "1-1/2 A",
        "1-1/2",
        "1\u20131/2 A",
        "1-\u00bd A",
        # kA ranges skipped
        "10-20 kA",
        "10 kA - 20 kA",
        "65 kA - 20 A",
        # Zero denominators and improper slash pairs
        "1/0-2 A",
        "1-2/0 A",
        "10/5-20 A",
        "1-10/5 A",
        # Non-current / malformed strings
        "12-24VDC",
        "100-240VAC",
        "10-20-30 A",
        "-1-5 A",
        "1,00-2,00 A",
        "20A/480V",
        "",
        None,
    ],
)
def test_parse_amp_range_rejects_invalid_and_non_ranges(raw: Any) -> None:
    assert parse_amp_range(raw) is None


def test_num_re_and_parse_volts_preserved() -> None:
    assert _NUM_RE.fullmatch("2.5") is not None
    assert _NUM_RE.fullmatch(".5") is None
    assert parse_volts("24 VDC") == (24.0, "dc")
    assert parse_volts("480 VAC") == (480.0, "ac")


@pytest.mark.parametrize("f1_setting,f1_range", [("2 A", "1.6-2.5 A"), ("6 A", "6-9 A")])
@pytest.mark.parametrize("m1_fla", ["0.5 A", "1/2 A", "500 mA", ".5 A", "\u00bd A"])
def test_dol_half_amp_motor_flags_oversized_overload_across_notations(
    m1_fla: str,
    f1_setting: str,
    f1_range: str,
) -> None:
    baseline = _dol_overload_findings("0.5 A", f1_setting, f1_range)
    findings = _dol_overload_findings(m1_fla, f1_setting, f1_range)

    assert any(
        finding.check == "overload_outside_fla" and finding.ref == "F1" and finding.target == "M1"
        for finding in findings
    ), findings
    assert [(f.check, f.ref, f.target, f.message) for f in findings] == [
        (f.check, f.ref, f.target, f.message) for f in baseline
    ]


@pytest.mark.parametrize(
    ("m1_fla", "f1_setting", "f1_range"),
    [
        ("0.5 A", "0.5 A", "0.4-0.6 A"),
        ("0.5 A", "1/2 A", "0.4-0.6 A"),
        ("1/2 A", "500 mA", "400-630 mA"),
        ("500 mA", ".5 A", ".4-.63 A"),
        ("\u00bd A", "500mA", "400 mA - 0.63 A"),
        ("0.2 A", "0.2 A", "160-250 mA"),
        ("0.2 A", "200 mA", ".16-.25 A"),
        ("0.2 A", "0.2 A", "0.16-0.25 A"),
        ("1-1/2 A", "1.5 A", "1.0-1.6 A"),
        ("1 1/2 A", "1\u20131/2 A", "1-1/4 - 1-3/4 A"),
    ],
)
def test_dol_equivalent_settings_and_ranges_produce_no_false_overload_warning(
    m1_fla: str,
    f1_setting: str,
    f1_range: str,
) -> None:
    findings = _dol_overload_findings(m1_fla, f1_setting, f1_range)
    assert findings == [], findings


def test_dol_milliamp_range_flags_mismatched_setting() -> None:
    findings = _dol_overload_findings("200 mA", "0.5 A", "160-250 mA")
    assert any(
        finding.check == "overload_outside_fla" and finding.ref == "F1" and finding.target == "M1"
        for finding in findings
    ), findings
