"""Regression tests for compound, leading-decimal, and ambiguous SCCR ratings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from panelcad.core.models import Component
from panelcad.electrical.sccr import compute_sccr, parse_ka
from panelcad.io.yaml_format import load_project
from panelcad.library import default_catalog

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_01 = REPO_ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"


def _comp(project, sheet_id: str, ref: str) -> Component:
    sheet = project.sheet(sheet_id)
    return next(comp for comp in sheet.components if comp.id == ref)


def _rated_part(result, ref: str):
    return next(part for part in result.components if part.ref == ref)


def _add_vfd(project, ref: str, **properties: Any) -> None:
    sheet = project.sheet("power")
    sheet.components.append(
        Component(
            id=ref,
            library_id="iec.drives.vfd_1k5",
            x=340.0,
            y=180.0,
            properties=dict(properties),
        )
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("480 VAC, 5 kA", 5.0),
        ("480V 5000A", 5.0),
        ("480Y/277V 10 kA", 10.0),
        ("480V AC, 5 kA", 5.0),
        ("480V AC 10,000 A", 10.0),
        ("600V 10 kA", 10.0),
        ("480Y/277V, 5,000A", 5.0),
        ("50/60Hz, 480 VAC, 5 kA", 5.0),
        ("480V, 50/60Hz, 5 kA", 5.0),
        ("480V/5kA", 5.0),
        ("480V - 5 kA", 5.0),
        ("5 kA @ 480 VAC", 5.0),
        ("10kA @ 600V", 10.0),
        ("5 kA at 480Y/277V", 5.0),
        ("10,000 A @ 480 VAC", 10.0),
        ("5,000A @ 480V, 50/60Hz", 5.0),
        ("5 HP, 480 VAC, 10 kA", 10.0),
        ("UL 508A, 480 VAC, 5 kA", 5.0),
        ("5 kA (UL 508A)", 5.0),
    ],
)
def test_parse_ka_voltage_before_and_after_current(raw: str, expected: float) -> None:
    assert parse_ka(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5 kA", 5.0),
        ("5kA", 5.0),
        ("5 kAIC", 5.0),
        ("5kAIC", 5.0),
        ("5 kAIR", 5.0),
        ("5kAIR", 5.0),
        ("5 kA rms", 5.0),
        ("5 kA sym", 5.0),
        ("5 kA rms sym", 5.0),
        ("5 kArms", 5.0),
        ("5 kAsym", 5.0),
        ("480 VAC, 5 kAIC", 5.0),
        ("480 VAC, 5 kAIR", 5.0),
        ("480 VAC, 5 kA rms", 5.0),
        ("480 VAC, 5 kA sym", 5.0),
        ("10,000 A", 10.0),
        ("5,000A", 5.0),
        ("10000A", 10.0),
        ("500 A", 0.5),
        ("200 A", 0.2),
        ("10,000 AIC", 10.0),
        ("5,000 AIR", 5.0),
        ("10,000 A rms", 10.0),
        ("5,000 A sym", 5.0),
        ("5,000 A rms sym", 5.0),
        ("480V, 10,000 AIC", 10.0),
        ("480V, 5,000 AIR", 5.0),
        ("480V, 5,000 A rms", 5.0),
        ("480V, 5,000 A sym", 5.0),
        ("100,000 A", 100.0),
        ("5,500 A", 5.5),
        ("5 ka", 5.0),
        ("5000 a", 5.0),
    ],
)
def test_parse_ka_units_suffixes_and_comma_grouped_amps(raw: str, expected: float) -> None:
    assert parse_ka(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (".5 kA", 0.5),
        (".5kA", 0.5),
        (".5", 0.5),
        (" .5 ", 0.5),
        ("480V .5 kA", 0.5),
        ("480 VAC, .2 kA", 0.2),
        ("0.5 kA", 0.5),
        ("0.5", 0.5),
        ("500 A", 0.5),
        (5, 5.0),
        (5.0, 5.0),
        (0.5, 0.5),
        ("5", 5.0),
        ("10", 10.0),
        ("65", 65.0),
        (" 65.5 ", 65.5),
    ],
)
def test_parse_ka_leading_decimals_numeric_and_bare_values(raw: Any, expected: float) -> None:
    assert parse_ka(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", [None, "", "   ", True, False])
def test_parse_ka_empty_none_and_bool(raw: Any) -> None:
    assert parse_ka(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "480V",
        "480 V",
        "480 VAC",
        "480V AC",
        "480 V AC",
        "480 AC",
        "480 A.C.",
        "600V",
        "480Y/277V",
        "24VDC",
        "60Hz",
        "60 Hz",
        "50/60Hz",
        "50/60 Hz",
        "5 HP",
        "10hp",
        "10 kW",
        "100 VA",
        "10 kVA",
        "500 mA",
        "480 at 60 Hz",
        "100 and 200",
        "480 approx",
        "UL 508A",
        "UL508A",
        "10A1",
        "TBD",
        "-5",
        "-5 kA",
    ],
)
def test_parse_ka_rejects_voltage_only_and_non_current_strings(raw: str) -> None:
    assert parse_ka(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "65kA @ 240V / 35kA @ 480V",
        "100 kA at 240 V, 65 kA at 480Y/277 V, 25 kA at 600Y/347 V",
        "65 kA / 35 kA",
        "65/35 kA",
        "100/65/25 kAIC",
        "5-10 kA",
        "10,000 A @ 240V / 5,000 A @ 480V",
        "10 kA / 5,000 A",
    ],
)
def test_parse_ka_rejects_conflicting_multi_ratings(raw: str) -> None:
    assert parse_ka(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5 kA / 5 kA", 5.0),
        ("5 kA @ 240V / 5 kA @ 480V", 5.0),
        ("5 kA (5,000 A)", 5.0),
        (".5 kA / 500 A", 0.5),
    ],
)
def test_parse_ka_accepts_repeated_identical_ratings(raw: str, expected: float) -> None:
    assert parse_ka(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("rating", "expected_k1_ka", "expected_panel_ka"),
    [
        ("480 VAC, 5 kA", 5.0, 5.0),
        ("480V 5000A", 5.0, 5.0),
        ("480Y/277V 10 kA", 10.0, 10.0),
        (".5 kA", 0.5, 0.5),
        ("5 kA @ 480 VAC", 5.0, 5.0),
        ("5 kAIR", 5.0, 5.0),
        ("10,000 A", 10.0, 10.0),
        ("5", 5.0, 5.0),
    ],
)
def test_dol_end_to_end_contactor_sccr_compound_and_existing_formats(
    rating: str,
    expected_k1_ka: float,
    expected_panel_ka: float,
) -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    _comp(project, "power", "K1").properties["sccr"] = rating
    _comp(project, "power", "F1").properties["sccr"] = "10kA @ 600V"

    result = compute_sccr(project, catalog)
    k1 = _rated_part(result, "K1")

    assert k1.base_ka == pytest.approx(expected_k1_ka)
    assert k1.effective_ka == pytest.approx(expected_k1_ka)
    assert result.incomplete is False
    assert result.panel_sccr_ka == pytest.approx(expected_panel_ka)
    if expected_k1_ka < 10.0:
        assert result.limiting_refs == ["K1"]


@pytest.mark.parametrize(
    "ambiguous_or_voltage_only",
    [
        "480V",
        "480 VAC",
        "65kA @ 240V / 35kA @ 480V",
        "100 kA at 240 V, 65 kA at 480Y/277 V, 25 kA at 600Y/347 V",
    ],
)
def test_dol_end_to_end_contactor_falls_back_conservatively_on_voltage_or_multi_rating(
    ambiguous_or_voltage_only: str,
) -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    _comp(project, "power", "K1").properties["sccr"] = ambiguous_or_voltage_only
    _comp(project, "power", "F1").properties["sccr"] = "10kA @ 600V"

    result = compute_sccr(project, catalog)
    k1 = _rated_part(result, "K1")

    assert k1.base_ka == pytest.approx(5.0)
    assert "Table SB4.1" in k1.base_source
    assert result.panel_sccr_ka == pytest.approx(5.0)
    assert result.limiting_refs == ["K1"]


@pytest.mark.parametrize(
    ("rating", "expected_vfd_ka", "expected_panel_ka"),
    [
        ("480 VAC, 5 kA", 5.0, 5.0),
        ("480V 5000A", 5.0, 5.0),
        (".5 kA", 0.5, 0.5),
        ("10,000 A", 10.0, 5.0),
        ("5 kA @ 480 VAC", 5.0, 5.0),
    ],
)
def test_dol_end_to_end_vfd_compound_ratings(
    rating: str,
    expected_vfd_ka: float,
    expected_panel_ka: float,
) -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    _add_vfd(project, "U1", sccr=rating)

    result = compute_sccr(project, catalog)
    vfd = _rated_part(result, "U1")

    assert vfd.base_ka == pytest.approx(expected_vfd_ka)
    assert result.incomplete is False
    assert result.panel_sccr_ka == pytest.approx(expected_panel_ka)
    if expected_vfd_ka < 5.0:
        assert result.limiting_refs == ["U1"]


@pytest.mark.parametrize(
    "unrated_string",
    [
        "480V",
        "480 VAC",
        "65kA @ 240V / 35kA @ 480V",
    ],
)
def test_dol_end_to_end_vfd_stays_unrated_on_voltage_only_or_multi_rating(
    unrated_string: str,
) -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    _add_vfd(project, "U1", sccr=unrated_string)

    result = compute_sccr(project, catalog)
    vfd = _rated_part(result, "U1")

    assert vfd.base_ka is None
    assert result.incomplete is True
    assert result.panel_sccr_ka is None
    assert "U1" in result.limiting_refs


def test_dol_end_to_end_breaker_ir_flows_through_parse_ka() -> None:
    catalog = default_catalog()

    project_amps = load_project(EX_01)
    _comp(project_amps, "power", "Q1").properties["ir_ka"] = "480V 5000A"
    res_amps = compute_sccr(project_amps, catalog)
    assert _rated_part(res_amps, "Q1").base_ka == pytest.approx(5.0)
    assert _rated_part(res_amps, "Q1").ir_ka == pytest.approx(5.0)

    project_decimal = load_project(EX_01)
    _comp(project_decimal, "power", "Q1").properties["sccr"] = ".5 kA"
    res_decimal = compute_sccr(project_decimal, catalog)
    assert _rated_part(res_decimal, "Q1").base_ka == pytest.approx(0.5)
    assert res_decimal.panel_sccr_ka == pytest.approx(0.5)
    assert res_decimal.limiting_refs == ["Q1"]
