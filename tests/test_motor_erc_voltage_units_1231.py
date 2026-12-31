"""Regression tests for motor ERC voltage unit normalization and diagnostics."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from panelcad import Session
from panelcad.core.checks import Finding, run_checks
from panelcad.core.sizing_checks import SIZING_CHECKS
from panelcad.examples.dol import build_dol


def _dol_40hp_findings(voltage: Any) -> tuple[list[Finding], list[Finding]]:
    """Run all design checks on the 40 HP DOL repro with 14 AWG power wires."""

    session = build_dol()
    session.set_component_properties(
        "M1",
        {"hp": 40, "voltage": voltage, "phases": 3, "nameplate_fla": 52},
        sheet_id="power",
    )
    power = session.sheet("power")
    for wire in power.wires:
        wire.gauge = "14 AWG"
    all_findings = run_checks(session.project, session.catalog)
    sizing = [finding for finding in all_findings if finding.check in SIZING_CHECKS]
    return all_findings, sizing


def test_dol_40hp_numeric_460_baseline_counts() -> None:
    _, sizing = _dol_40hp_findings(460)
    counts = Counter(finding.check for finding in sizing)
    assert counts == {
        "wire_undersized": 9,
        "contactor_undersized": 1,
        "overload_range_misses_fla": 1,
    }


@pytest.mark.parametrize(
    ("unit_voltage", "numeric_voltage"),
    [
        ("460 V", 460),
        ("460V", 460),
        ("460 v", 460),
        ("460 volts", 460),
        ("480VAC", 480),
        ("480 VAC", 480),
        ("480vac", 480),
        ("480 vac", 480),
        ("480 V AC", 480),
        ("480V AC", 480),
        ("230 V", 230),
        ("230V", 230),
        ("230 v", 230),
        ("208VAC", 208),
        ("208 V AC", 208),
        ("208 v ac", 208),
        ("575 VAC", 575),
        ("575 vac", 575),
    ],
)
def test_unit_suffix_voltages_match_numeric_sizing_findings(
    unit_voltage: str,
    numeric_voltage: int,
) -> None:
    _, unit_sizing = _dol_40hp_findings(unit_voltage)
    _, numeric_sizing = _dol_40hp_findings(numeric_voltage)
    assert unit_sizing
    assert unit_sizing == numeric_sizing


def test_480_unit_suffix_maps_to_460_nec_column() -> None:
    _, base_460 = _dol_40hp_findings(460)
    for variant in ("480VAC", "480 VAC", "480 vac", "480 V AC"):
        _, found = _dol_40hp_findings(variant)
        assert found == base_460


@pytest.mark.parametrize(
    ("voltage_text", "numeric_voltage"),
    [
        ("460", 460),
        ("460.0", 460),
        (" 460 ", 460),
        ("480", 480),
        ("230", 230),
        ("208", 208),
    ],
)
def test_numeric_string_voltages_preserve_numeric_behavior(
    voltage_text: str,
    numeric_voltage: int,
) -> None:
    _, text_sizing = _dol_40hp_findings(voltage_text)
    _, numeric_sizing = _dol_40hp_findings(numeric_voltage)
    assert text_sizing
    assert text_sizing == numeric_sizing


@pytest.mark.parametrize(
    ("unit_voltage", "numeric_voltage"),
    [
        ("400 V", 400),
        ("400VAC", 400),
        ("400 VAC", 400),
        ("400 v ac", 400),
        ("400", 400),
        ("690 VAC", 690),
    ],
)
def test_unsupported_voltage_with_units_matches_numeric_rejection(
    unit_voltage: str,
    numeric_voltage: int,
) -> None:
    unit_all, unit_sizing = _dol_40hp_findings(unit_voltage)
    numeric_all, numeric_sizing = _dol_40hp_findings(numeric_voltage)
    assert unit_sizing == []
    assert numeric_sizing == []
    assert unit_all == numeric_all


@pytest.mark.parametrize(
    "bad_voltage",
    [
        "230/460V",
        "230/460 V",
        "208-230/460V",
        "208-230 V",
        "480Y/277V",
        "abc",
        "V",
        "VAC",
        "230 VDC",
        ["230", "460"],
        True,
        float("nan"),
        float("inf"),
    ],
)
def test_ambiguous_or_unparseable_voltage_emits_diagnostic_without_crashing(
    bad_voltage: Any,
) -> None:
    baseline_all, baseline_sizing = _dol_40hp_findings(400)
    assert baseline_sizing == []

    all_findings, sizing = _dol_40hp_findings(bad_voltage)
    assert len(sizing) == 1
    diag = sizing[0]
    assert diag.check == "motor_voltage_invalid"
    assert diag.severity == "warning"
    assert diag.sheet == "power"
    assert diag.ref == "M1"
    assert diag.target == "voltage"
    assert "M1" in diag.message
    expected_token = bad_voltage.strip() if isinstance(bad_voltage, str) else repr(bad_voltage)
    assert expected_token in diag.message
    assert "single voltage" in diag.message.lower()

    non_sizing = [finding for finding in all_findings if finding.check not in SIZING_CHECKS]
    extra = [finding for finding in non_sizing if finding not in baseline_all]
    missing = [finding for finding in baseline_all if finding not in non_sizing]
    assert missing == []
    assert all(
        finding.check == "nameplate_missing_field" and finding.target == "voltage"
        for finding in extra
    )
    assert any(finding.check.startswith("nameplate_") for finding in non_sizing)


@pytest.mark.parametrize("bad_voltage", ["230/460V", "208-230/460V", "abc", "V"])
def test_bad_voltage_on_one_motor_does_not_abort_other_motors_or_devices(
    bad_voltage: str,
) -> None:
    session = build_dol()
    session.set_component_properties(
        "M1",
        {"hp": 40, "voltage": bad_voltage, "phases": 3, "nameplate_fla": 52},
        sheet_id="power",
    )
    power = session.sheet("power")
    session.place("iec.breakers.mcb_3p_32a", ref="Q2", x=160, y=22, snap=False, sheet_id="power")
    session.place("iec.contactors.ac3_9a", ref="K2", x=158, y=82, snap=False, sheet_id="power")
    session.place(
        "iec.protection.overload_9a",
        ref="F2",
        x=160,
        y=154.5,
        snap=False,
        sheet_id="power",
    )
    session.set_component_properties("F2", {"range": "6-9A"}, sheet_id="power")
    session.place(
        "iec.loads.motor_3ph",
        ref="M2",
        x=160,
        y=207.0,
        snap=False,
        sheet_id="power",
    )
    session.set_component_properties(
        "M2",
        {"hp": 40, "voltage": "480 VAC", "phases": 3, "nameplate_fla": 52},
        sheet_id="power",
    )
    session.wire("Q2.2", "K2.L1", net="M2_L1", sheet_id="power")
    session.wire("Q2.4", "K2.L2", net="M2_L2", sheet_id="power")
    session.wire("Q2.6", "K2.L3", net="M2_L3", sheet_id="power")
    session.wire("K2.T1", "F2.1", net="M2_T1", sheet_id="power")
    session.wire("K2.T2", "F2.3", net="M2_T2", sheet_id="power")
    session.wire("K2.T3", "F2.5", net="M2_T3", sheet_id="power")
    session.wire("F2.2", "M2.U1", net="M2_U1", sheet_id="power")
    session.wire("F2.4", "M2.V1", net="M2_V1", sheet_id="power")
    session.wire("F2.6", "M2.W1", net="M2_W1", sheet_id="power")
    # Add an unrelated unconnected device to confirm non-sizing ERC checks run.
    session.place("iec.operators.pb_no", ref="S99", x=240, y=22, snap=False, sheet_id="power")
    for wire in power.wires:
        wire.gauge = "14 AWG"

    findings = run_checks(session.project, session.catalog)
    m1_diag = [
        finding
        for finding in findings
        if finding.check == "motor_voltage_invalid" and finding.ref == "M1"
    ]
    assert len(m1_diag) == 1
    assert m1_diag[0].severity == "warning"
    assert bad_voltage in m1_diag[0].message

    m2_wires = [
        finding
        for finding in findings
        if finding.check == "wire_undersized" and finding.ref == "M2"
    ]
    k2_contactor = [
        finding
        for finding in findings
        if finding.check == "contactor_undersized" and finding.ref == "K2"
    ]
    f2_overload = [
        finding
        for finding in findings
        if finding.check == "overload_range_misses_fla" and finding.ref == "F2"
    ]
    s99_unconnected = [
        finding
        for finding in findings
        if finding.check == "unconnected_device" and finding.ref == "S99"
    ]
    assert len(m2_wires) == 9
    assert len(k2_contactor) == 1
    assert len(f2_overload) == 1
    assert len(s99_unconnected) == 1


def test_stored_sizing_takes_precedence_over_voltage_text() -> None:
    session = Session.create("Stored sizing")
    result = session.insert_circuit(kind="dol", hp=5, voltage=460)
    sheet = session.sheet(result["sheet"])
    motor_id = next(item["id"] for item in result["components"] if item["role"] == "motor")
    motor = sheet.component(motor_id)
    assert motor.properties.get("conductor_min_a") == 9.5

    baseline = [f for f in run_checks(session.project, session.catalog) if f.check in SIZING_CHECKS]
    assert [f.check for f in baseline] == ["overload_needs_nameplate"]

    for value in ("460 V", "230/460V", "abc"):
        motor.properties["voltage"] = value
        found = [f for f in run_checks(session.project, session.catalog) if f.check in SIZING_CHECKS]
        assert found == baseline

    sheet.wires[0].gauge = "18 AWG"
    motor.properties["voltage"] = "230/460V"
    found = [f for f in run_checks(session.project, session.catalog) if f.check in SIZING_CHECKS]
    assert {f.check for f in found} == {"overload_needs_nameplate", "wire_undersized"}


def test_missing_hp_or_blank_voltage_emits_no_voltage_diagnostic() -> None:
    for props in (
        {"voltage": "230/460V"},
        {"voltage": "abc"},
        {"hp": "", "voltage": "230/460V"},
        {"hp": "   ", "voltage": "abc"},
        {"hp": 40, "voltage": ""},
        {"hp": 40, "voltage": "   "},
        {"hp": 40, "voltage": None},
    ):
        session = build_dol()
        session.set_component_properties("M1", props, sheet_id="power")
        findings = run_checks(session.project, session.catalog)
        sizing = [finding for finding in findings if finding.check in SIZING_CHECKS]
        assert sizing == []


def test_single_phase_motor_unit_suffix_matches_numeric() -> None:
    def _single_phase_sizing(voltage: Any) -> list[Finding]:
        session = Session.create("Single phase")
        session.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=22, snap=False)
        session.place("nema.contactors.ac3_9a", ref="M1C", x=40, y=82, snap=False)
        session.place("nema.loads.motor_3ph", ref="M1", x=40, y=150, snap=False)
        session.set_component_properties(
            "M1",
            {"hp": 5, "voltage": voltage, "phases": 1, "nameplate_fla": 28},
        )
        session.wire("CB1.2", "M1C.L1", net="L1")
        session.wire("M1C.T1", "M1.T1", net="T1")
        for wire in session.sheet().wires:
            wire.gauge = "14 AWG"
        return [f for f in run_checks(session.project, session.catalog) if f.check in SIZING_CHECKS]

    base_230 = _single_phase_sizing(230)
    assert base_230
    assert _single_phase_sizing("230 V") == base_230
    assert _single_phase_sizing("230VAC") == base_230
    assert _single_phase_sizing("230 v ac") == base_230
