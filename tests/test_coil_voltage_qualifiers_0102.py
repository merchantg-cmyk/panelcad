"""Regression tests for coil-only voltage qualifier and universal coil ERC checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from panelcad import Session
from panelcad.core.checks import Finding, parse_volts, run_checks

DOL_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml"
_DOL_TEMPLATE = Session.open(DOL_EXAMPLE)


def _dol_k1_coil_findings(coil_props: dict[str, Any], net: str) -> list[Finding]:
    """Run public ERC checks on dol_starter sheet 1 (control), K1, wire w36."""

    project = _DOL_TEMPLATE.project.model_copy(deep=True)
    sheet = project.sheets[1]
    assert sheet.id == "control"
    k1 = sheet.component("K1")
    assert k1.library_id == "iec.contactors.coil"
    w36 = next(wire for wire in sheet.wires if wire.id == "w36")
    w36.net = net
    k1.properties.clear()
    k1.properties.update(coil_props)
    findings = run_checks(project, _DOL_TEMPLATE.catalog)
    return [
        finding
        for finding in findings
        if finding.check == "coil_voltage_mismatch" and finding.ref == "K1"
    ]


@pytest.mark.parametrize(
    ("coil_text", "net", "should_warn"),
    [
        ("24 VAC", "24VDC", True),
        ("24 VDC", "24VDC", False),
        ("24 V, AC", "24VDC", True),
        ("AC 24V", "24VDC", True),
        ("24 V AC", "24VDC", True),
        ("24 V (AC)", "24VDC", True),
        ("DC 24V", "24VAC", True),
        ("24 V, DC", "24VAC", True),
        ("24 VAC/DC", "24VDC", False),
        ("24 VAC/DC", "24VAC", False),
        ("24 V AC/DC", "24VAC", False),
        ("50 VA, 24 VDC", "24VDC", False),
        ("24 VAC", "24 VAC/DC", False),
        ("120 VAC", "120VDC", True),
        ("120 V, AC", "120VDC", True),
        ("120 VAC/DC", "24VDC", True),
        ("24 V", "24VDC", False),
        ("24 VAC", "24VAC", False),
    ],
)
def test_reproduced_dol_starter_coil_voltage_cases(
    coil_text: str,
    net: str,
    should_warn: bool,
) -> None:
    findings = _dol_k1_coil_findings({"coil": coil_text}, net)
    assert bool(findings) is should_warn, (coil_text, net, findings)
    if should_warn:
        assert all(finding.severity == "warning" for finding in findings)
        assert all(finding.sheet == "control" for finding in findings)


@pytest.mark.parametrize(
    ("coil_text", "net", "should_warn"),
    [
        # AC coils on DC circuits (mismatch)
        ("24 V, AC", "24VDC", True),
        ("24V,AC", "24VDC", True),
        ("24 V (AC)", "24VDC", True),
        ("24V(AC)", "24VDC", True),
        ("24 V ( AC )", "24VDC", True),
        ("24 V (AC, 50/60 Hz)", "24VDC", True),
        ("AC 24V", "24VDC", True),
        ("AC 24 V", "24VDC", True),
        ("AC, 24V", "24VDC", True),
        ("(AC) 24V", "24VDC", True),
        ("ac 24v", "24VDC", True),
        ("120 V (AC)", "120VDC", True),
        ("AC 120V", "120VDC", True),
        # DC coils on AC circuits (mismatch)
        ("24 VDC", "24VAC", True),
        ("24 V DC", "24VAC", True),
        ("24 V, DC", "24VAC", True),
        ("24V,DC", "24VAC", True),
        ("24 V (DC)", "24VAC", True),
        ("DC 24V", "24VAC", True),
        ("DC 24 V", "24VAC", True),
        ("DC, 24V", "24VAC", True),
        ("(DC) 24V", "24VAC", True),
        ("dc 24v", "24VAC", True),
        ("120 V, DC", "120VAC", True),
        ("DC 120V", "120VAC", True),
        # Matching AC on AC
        ("24 V, AC", "24VAC", False),
        ("24 V (AC)", "24VAC", False),
        ("AC 24V", "24VAC", False),
        ("120 V, AC", "120VAC", False),
        # Matching DC on DC
        ("24 V, DC", "24VDC", False),
        ("24 V (DC)", "24VDC", False),
        ("DC 24V", "24VDC", False),
        ("120 V, DC", "120VDC", False),
    ],
)
def test_coil_qualifier_mismatch_directions_and_matches(
    coil_text: str,
    net: str,
    should_warn: bool,
) -> None:
    findings = _dol_k1_coil_findings({"coil": coil_text}, net)
    assert bool(findings) is should_warn, (coil_text, net, findings)


@pytest.mark.parametrize(
    "coil_text",
    [
        "24 VAC/DC",
        "24 V AC/DC",
        "24 VDC/AC",
        "24 V DC/AC",
        "24 V, AC/DC",
        "24 V, DC/AC",
        "24 V (AC/DC)",
        "24 V (DC/AC)",
        "24 V AC / DC",
        "24 V DC / AC",
        "AC/DC 24V",
        "DC/AC 24 V",
        "24 vac/dc",
        "24 vdc/ac",
    ],
)
@pytest.mark.parametrize("net", ["24VDC", "24VAC"])
def test_universal_coil_matches_both_ac_and_dc_at_same_voltage(
    coil_text: str,
    net: str,
) -> None:
    findings = _dol_k1_coil_findings({"coil": coil_text}, net)
    assert findings == [], (coil_text, net, findings)


@pytest.mark.parametrize(
    "coil_text",
    [
        "120 VAC/DC",
        "120 V AC/DC",
        "120 VDC/AC",
        "120 V DC/AC",
        "120 V, AC/DC",
        "120 V (DC/AC)",
        "AC/DC 120V",
    ],
)
@pytest.mark.parametrize("net", ["24VDC", "24VAC"])
def test_universal_coil_warns_when_voltage_magnitude_differs(
    coil_text: str,
    net: str,
) -> None:
    findings = _dol_k1_coil_findings({"coil": coil_text}, net)
    assert len(findings) == 1, (coil_text, net, findings)
    assert "120VAC/DC" in findings[0].message


@pytest.mark.parametrize(
    ("coil_text", "net", "should_warn"),
    [
        # Apparent power before voltage
        ("50 VA, 24 VDC", "24VDC", False),
        ("50 VA, 24 VDC", "24VAC", True),
        ("50VA, 24VDC", "24VDC", False),
        ("50VA, 24VDC", "24VAC", True),
        ("50 va, 24 v, ac", "24VDC", True),
        ("50 va, 24 v, ac", "24VAC", False),
        ("0.5 kVA, 24 VDC", "24VDC", False),
        ("0.5 kVA, 24 VDC", "24VAC", True),
        ("1.5 KVA, 24 V, AC", "24VDC", True),
        ("1.5 KVA, 24 V, AC", "24VAC", False),
        ("1-1/2 kVA, 24 VDC", "24VDC", False),
        ("1-1/2 kVA, 24 VDC", "24VAC", True),
        ("50 VA, AC 24V", "24VDC", True),
        ("50 VA, AC 24V", "24VAC", False),
        ("50 VA, 24 VAC/DC", "24VDC", False),
        ("50 VA, 24 VAC/DC", "24VAC", False),
        # Apparent power after voltage
        ("24 VDC, 50 VA", "24VDC", False),
        ("24 VDC, 50 VA", "24VAC", True),
        ("24 V, AC, 50 VA", "24VDC", True),
        ("24 V, AC, 50 VA", "24VAC", False),
        ("24 V (AC), 50 va", "24VDC", True),
        ("24 V (AC), 50 va", "24VAC", False),
        ("24 VDC, 0.5 kVA", "24VDC", False),
        ("24 VDC, 0.5 kVA", "24VAC", True),
        ("24 V, 50 VA", "24VDC", False),
        ("24 V, 50 VA", "120VAC", True),
        ("24 V (50 VA)", "24VDC", False),
        ("24 V (50 VA)", "24VAC", False),
        ("24 VAC/DC, 50 VA", "24VDC", False),
        ("24 VAC/DC, 50 VA", "24VAC", False),
        # Apparent power only (no coil voltage present)
        ("50 VA", "24VDC", False),
        ("1.5 kVA", "24VAC", False),
    ],
)
def test_apparent_power_skipped_before_and_after_coil_voltage(
    coil_text: str,
    net: str,
    should_warn: bool,
) -> None:
    findings = _dol_k1_coil_findings({"coil": coil_text}, net)
    assert bool(findings) is should_warn, (coil_text, net, findings)


@pytest.mark.parametrize(
    "coil_text",
    [
        # Trailing words that contain "ac" or "dc" as substrings, not whole words
        "24 V actuator",
        "24 V, actuator",
        "24 V (actuator)",
        "24 V active",
        "24 V contact",
        "24 V contactor",
        "24 V backpack",
        "24 V feedback",
        "24 V dcmotor",
        "24 V, dcmotor",
        "24 V (dcmotor)",
        "24 V ac3",
        "24 V AC-3",
        "24 V DC-13",
        "24 V hvac",
        "24 V adc",
        # Leading words that contain "ac" or "dc" as substrings, not whole words
        "HVAC 24V",
        "TRIAC 24V",
        "ADC 24V",
        "type-ac 24V",
        "AC1 24V",
    ],
)
def test_unrelated_words_containing_ac_or_dc_are_not_qualifiers(coil_text: str) -> None:
    assert _dol_k1_coil_findings({"coil": coil_text}, "24VDC") == []
    assert _dol_k1_coil_findings({"coil": coil_text}, "24VAC") == []
    # Voltage magnitude is still parsed, so a different voltage circuit still warns.
    assert len(_dol_k1_coil_findings({"coil": coil_text}, "120VAC")) == 1


@pytest.mark.parametrize("coil_text", ["24 V", "24V"])
def test_bare_coil_voltage_compatible_with_ac_or_dc_and_warns_on_other_voltage(
    coil_text: str,
) -> None:
    assert _dol_k1_coil_findings({"coil": coil_text}, "24VDC") == []
    assert _dol_k1_coil_findings({"coil": coil_text}, "24VAC") == []
    assert len(_dol_k1_coil_findings({"coil": coil_text}, "120VDC")) == 1
    assert len(_dol_k1_coil_findings({"coil": coil_text}, "120VAC")) == 1


@pytest.mark.parametrize("coil_text", ["?", "TBD", "unknown", "-24 VDC"])
@pytest.mark.parametrize("net", ["24VDC", "24VAC", "120VAC"])
def test_unreadable_coil_voltage_produces_no_finding(coil_text: str, net: str) -> None:
    assert _dol_k1_coil_findings({"coil": coil_text}, net) == []


@pytest.mark.parametrize(
    ("coil_props", "net", "should_warn"),
    [
        # coil takes precedence over voltage and Un
        ({"coil": "24 V, AC", "voltage": "24 VDC", "Un": "24 VDC"}, "24VDC", True),
        ({"coil": "24 VDC", "voltage": "24 V, AC", "Un": "120 VAC"}, "24VDC", False),
        # blank coil falls back to voltage before Un
        ({"coil": "", "voltage": "24 V, AC", "Un": "24 VDC"}, "24VDC", True),
        ({"coil": "", "voltage": "24 VDC", "Un": "24 V, AC"}, "24VDC", False),
        # blank coil and voltage fall back to Un
        ({"coil": "", "voltage": "", "Un": "24 V, AC"}, "24VDC", True),
        ({"coil": "", "voltage": "", "Un": "24 VAC/DC"}, "24VDC", False),
        ({"coil": "", "voltage": "", "Un": "50 VA, 24 VDC"}, "24VDC", False),
        # unreadable coil stays unknown and does not fall back to voltage or Un
        ({"coil": "?", "voltage": "24 V, AC", "Un": "120 VAC"}, "24VDC", False),
    ],
)
def test_coil_property_fallback_order(
    coil_props: dict[str, Any],
    net: str,
    should_warn: bool,
) -> None:
    findings = _dol_k1_coil_findings(coil_props, net)
    assert bool(findings) is should_warn, (coil_props, net, findings)


@pytest.mark.parametrize(
    ("relay_props", "net", "should_warn"),
    [
        ({"coil": "24 V, AC", "voltage": "24 VDC", "Un": "24 VDC"}, "24VDC", True),
        ({"voltage": "24 V, AC", "Un": "24 VDC"}, "24VDC", True),
        ({"voltage": "24 VDC", "Un": "24 V, AC"}, "24VDC", False),
        ({"Un": "24 V, AC"}, "24VDC", True),
        ({"Un": "24 VAC/DC"}, "24VDC", False),
        ({"Un": "50 VA, 24 VDC"}, "24VDC", False),
        ({"coil": "?", "voltage": "24 V, AC", "Un": "120 VAC"}, "24VDC", False),
    ],
)
def test_coil_property_fallback_order_when_keys_absent(
    relay_props: dict[str, Any],
    net: str,
    should_warn: bool,
) -> None:
    session = Session.create("Relay fallback")
    session.place("iec.relays.cr", ref="CR1", x=40.0, y=40.0)
    session.wire("CR1.A1", "CR1.A2", net=net)
    session.set_component_properties("CR1", relay_props)
    findings = [
        finding
        for finding in run_checks(session.project, session.catalog)
        if finding.check == "coil_voltage_mismatch" and finding.ref == "CR1"
    ]
    assert bool(findings) is should_warn, (relay_props, net, findings)


@pytest.mark.parametrize(
    ("coil_text", "net", "should_warn"),
    [
        ("24 V, AC", "24VDC", True),
        ("AC 24V", "24VDC", True),
        ("24 V, DC", "24VAC", True),
        ("24 VAC/DC", "24VDC", False),
        ("50 VA, 24 VDC", "24VDC", False),
        ("?", "24VDC", False),
    ],
)
def test_save_and_reopen_preserves_coil_voltage_findings(
    tmp_path: Path,
    coil_text: str,
    net: str,
    should_warn: bool,
) -> None:
    session = Session.open(DOL_EXAMPLE)
    sheet = session.project.sheets[1]
    k1 = sheet.component("K1")
    w36 = next(wire for wire in sheet.wires if wire.id == "w36")
    k1.properties["coil"] = coil_text
    w36.net = net

    before = [
        finding
        for finding in run_checks(session.project, session.catalog)
        if finding.check == "coil_voltage_mismatch" and finding.ref == "K1"
    ]
    assert bool(before) is should_warn

    saved_path = tmp_path / "coil_voltage_roundtrip.pcad.yaml"
    session.save(saved_path)
    reopened = Session.open(saved_path)

    after = [
        finding
        for finding in run_checks(reopened.project, reopened.catalog)
        if finding.check == "coil_voltage_mismatch" and finding.ref == "K1"
    ]
    assert bool(after) is should_warn
    assert [(f.check, f.sheet, f.ref, f.message) for f in after] == [
        (f.check, f.sheet, f.ref, f.message) for f in before
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24 VDC", (24.0, "dc")),
        ("24 VAC", (24.0, "ac")),
        ("24 V AC", (24.0, "ac")),
        ("24 V, AC", (24.0, "")),
        ("AC 24V", (24.0, "")),
        ("24 V (AC)", (24.0, "")),
        ("24 VAC/DC", (24.0, "ac")),
        ("50 VA, 24 VDC", (50.0, "")),
        ("24 V", (24.0, "")),
        ("?", None),
    ],
)
def test_shared_parse_volts_behavior_unchanged(
    raw: str,
    expected: tuple[float, str] | None,
) -> None:
    assert parse_volts(raw) == expected
