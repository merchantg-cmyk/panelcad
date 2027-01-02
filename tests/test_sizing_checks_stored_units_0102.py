"""Regression tests for unit-qualified stored motor sizing currents and phase text."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from panelcad import Session
from panelcad.core.checks import Finding, run_checks
from panelcad.core.sizing_checks import (
    SIZING_CHECKS,
    _requirements,
    _requirements_for_motor,
    real_amp_span,
)


def _build_motor_session(
    *,
    standard: str,
    motor_props: dict[str, Any],
    breaker_in: str = "32A",
    overload_props: dict[str, Any] | None = None,
    wire_gauge: str = "14 AWG",
) -> Session:
    """Create a minimal IEC or NEMA motor branch circuit for sizing check tests."""

    is_iec = standard.upper() == "IEC"
    session = Session.create(f"{standard} motor branch", sheet_id="power", title="Power")
    session.set_title_block(standard="IEC" if is_iec else "NEMA/ANSI")
    if is_iec:
        session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40, y=22, snap=False, sheet_id="power")
        session.place("iec.contactors.ac3_9a", ref="K1", x=38, y=82, snap=False, sheet_id="power")
        session.place(
            "iec.protection.overload_9a", ref="F1", x=40, y=154.5, snap=False, sheet_id="power"
        )
        session.place("iec.loads.motor_3ph", ref="M1", x=40, y=207.0, snap=False, sheet_id="power")
        breaker_ref, contactor_ref, overload_ref = "Q1", "K1", "F1"
        motor_pins = ("U1", "V1", "W1")
    else:
        session.place(
            "nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=22, snap=False, sheet_id="power"
        )
        session.place(
            "nema.contactors.ac3_9a", ref="M1C", x=40, y=82, snap=False, sheet_id="power"
        )
        session.place(
            "nema.protection.overload", ref="OL1", x=40, y=142, snap=False, sheet_id="power"
        )
        session.place("nema.loads.motor_3ph", ref="M1", x=40, y=202, snap=False, sheet_id="power")
        breaker_ref, contactor_ref, overload_ref = "CB1", "M1C", "OL1"
        motor_pins = ("T1", "T2", "T3")

    session.set_component_properties(breaker_ref, {"In": breaker_in}, sheet_id="power")
    ol_props: dict[str, Any] = {"range": "", "amps_min": 4, "amps_max": 10}
    if overload_props is not None:
        ol_props.update(overload_props)
    session.set_component_properties(overload_ref, ol_props, sheet_id="power")
    session.set_component_properties("M1", dict(motor_props), sheet_id="power")

    session.wire(f"{breaker_ref}.2", f"{contactor_ref}.L1", net="L1", sheet_id="power")
    session.wire(f"{breaker_ref}.4", f"{contactor_ref}.L2", net="L2", sheet_id="power")
    session.wire(f"{breaker_ref}.6", f"{contactor_ref}.L3", net="L3", sheet_id="power")
    session.wire(f"{contactor_ref}.T1", f"{overload_ref}.1", net="T1", sheet_id="power")
    session.wire(f"{contactor_ref}.T2", f"{overload_ref}.3", net="T2", sheet_id="power")
    session.wire(f"{contactor_ref}.T3", f"{overload_ref}.5", net="T3", sheet_id="power")
    session.wire(f"{overload_ref}.2", f"M1.{motor_pins[0]}", net="M1_1", sheet_id="power")
    session.wire(f"{overload_ref}.4", f"M1.{motor_pins[1]}", net="M1_2", sheet_id="power")
    session.wire(f"{overload_ref}.6", f"M1.{motor_pins[2]}", net="M1_3", sheet_id="power")

    power = session.sheet("power")
    for wire in power.wires:
        wire.gauge = wire_gauge
    return session


def _sizing_findings(session: Session) -> list[Finding]:
    return [f for f in run_checks(session.project, session.catalog) if f.check in SIZING_CHECKS]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (20, 20.0),
        (20.5, 20.5),
        (0, 0.0),
        (0.0, 0.0),
        ("20", 20.0),
        (" 20.5 ", 20.5),
        ("0", 0.0),
        ("20A", 20.0),
        ("20 A", 20.0),
        ("20a", 20.0),
        ("20 a", 20.0),
        (" 20 A ", 20.0),
        ("15000 mA", 15.0),
        ("15000mA", 15.0),
        ("15000 ma", 15.0),
        ("15000 MA", 15.0),
        ("500 mA", 0.5),
        ("500mA", 0.5),
        ("1/2 A", 0.5),
        ("1/2A", 0.5),
        ("1/2 a", 0.5),
        ("1-1/2 A", 1.5),
        ("1-1/2A", 1.5),
        ("1 1/2 A", 1.5),
        ("1/2", 0.5),
        ("1-1/2", 1.5),
        ("1 1/2", 1.5),
    ],
)
def test_sizing_current_parses_numeric_units_milliamps_and_fractions(
    raw: Any,
    expected: float,
) -> None:
    from panelcad.core.sizing_checks import _sizing_current

    parsed = _sizing_current(raw)
    assert isinstance(parsed, float)
    assert parsed == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "?",
        " ? ",
        "TBD",
        "unknown",
        "480 V",
        "65 kA",
        True,
        False,
        -1,
        -0.5,
        "-1",
        "-20 A",
        "-15000 mA",
        "-1/2 A",
        "-1-1/2 A",
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "inf",
        "-inf",
        ["20 A"],
        {"amps": 20},
    ],
)
def test_sizing_current_rejects_unreadable_boolean_negative_and_nonfinite(raw: Any) -> None:
    from panelcad.core.sizing_checks import _sizing_current

    assert _sizing_current(raw) is None


@pytest.mark.parametrize(
    ("props", "expected"),
    [
        ({"amps_min": 4, "amps_max": 10}, (4.0, 10.0)),
        ({"amps_min": "4", "amps_max": "10"}, (4.0, 10.0)),
        ({"amps_min": "4 A", "amps_max": "10 A"}, (4.0, 10.0)),
        ({"amps_min": "4A", "amps_max": "10a"}, (4.0, 10.0)),
        ({"amps_min": "4000 mA", "amps_max": "10000mA"}, (4.0, 10.0)),
        ({"amps_min": "1/2 A", "amps_max": "1-1/2 A"}, (0.5, 1.5)),
        ({"amps_min": "500 mA", "amps_max": "1 1/2 A"}, (0.5, 1.5)),
        ({"amps_min": "10 A", "amps_max": "4 A"}, (4.0, 10.0)),
        ({"amps_min": "1-1/2 A", "amps_max": "1/2 A"}, (0.5, 1.5)),
        ({"amps_min": "10 A", "amps_max": "10 A"}, None),
        ({"amps_min": "10000 mA", "amps_max": "10 A"}, None),
        ({"amps_min": "1/2 A", "amps_max": "500 mA"}, None),
        ({"amps_min": "?", "amps_max": "10 A"}, None),
        ({"amps_min": "4 A", "amps_max": "?"}, None),
        ({"amps_min": "?", "amps_max": "?"}, None),
        ({"amps_min": "-4 A", "amps_max": "10 A"}, None),
        ({"amps_min": True, "amps_max": 10}, None),
        ({"amps_min": float("nan"), "amps_max": 10}, None),
    ],
)
def test_real_amp_span_parses_units_reversed_equal_and_unreadable_ends(
    props: dict[str, Any],
    expected: tuple[float, float] | None,
) -> None:
    span = real_amp_span(props)
    if expected is None:
        assert span is None
    else:
        assert span is not None
        assert span[0] == pytest.approx(expected[0], abs=1e-12)
        assert span[1] == pytest.approx(expected[1], abs=1e-12)


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize(
    ("amps_min", "amps_max", "num_min", "num_max"),
    [
        ("4", "10", 4, 10),
        ("4 A", "10 A", 4, 10),
        ("4A", "10a", 4, 10),
        ("4000 mA", "10000mA", 4, 10),
        ("10 A", "4 A", 4, 10),
        ("1/2 A", "1-1/2 A", 0.5, 1.5),
        ("500 mA", "1 1/2 A", 0.5, 1.5),
    ],
)
def test_overload_amps_min_max_with_units_matches_numeric_findings(
    standard: str,
    amps_min: Any,
    amps_max: Any,
    num_min: float,
    num_max: float,
) -> None:
    motor_props = {"conductor_min_a": 20, "ocpd_max_a": 20, "table_flc": 15, "ol_fla": 15}
    baseline = _sizing_findings(
        _build_motor_session(
            standard=standard,
            motor_props=motor_props,
            overload_props={"range": "", "amps_min": num_min, "amps_max": num_max},
        )
    )
    actual = _sizing_findings(
        _build_motor_session(
            standard=standard,
            motor_props=motor_props,
            overload_props={"range": "", "amps_min": amps_min, "amps_max": amps_max},
        )
    )
    assert any(f.check == "overload_range_misses_fla" for f in baseline)
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("20", 20),
        ("20A", 20),
        ("20 A", 20),
        ("20a", 20),
        ("20000 mA", 20),
        ("20000mA", 20),
    ],
)
def test_stored_conductor_min_a_units_match_numeric(
    standard: str,
    raw_val: str,
    numeric_val: float,
) -> None:
    base_props = {"conductor_min_a": numeric_val, "ocpd_max_a": 20, "table_flc": 15, "ol_fla": 15}
    unit_props = {**base_props, "conductor_min_a": raw_val}
    baseline = _sizing_findings(_build_motor_session(standard=standard, motor_props=base_props))
    actual = _sizing_findings(_build_motor_session(standard=standard, motor_props=unit_props))
    assert Counter(f.check for f in baseline) == {
        "wire_undersized": 9,
        "protection_above_430_52": 1,
        "contactor_undersized": 1,
        "overload_range_misses_fla": 1,
    }
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("20", 20),
        ("20A", 20),
        ("20 A", 20),
        ("20000 mA", 20),
        ("1/2 A", 0.5),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
    ],
)
def test_stored_ocpd_max_a_units_match_numeric(
    standard: str,
    raw_val: str,
    numeric_val: float,
) -> None:
    base_props = {"conductor_min_a": 20, "ocpd_max_a": numeric_val, "table_flc": 15, "ol_fla": 15}
    unit_props = {**base_props, "ocpd_max_a": raw_val}
    baseline = _sizing_findings(_build_motor_session(standard=standard, motor_props=base_props))
    actual = _sizing_findings(_build_motor_session(standard=standard, motor_props=unit_props))
    assert any(f.check == "protection_above_430_52" for f in baseline)
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize("field", ["table_flc", "flc_a"])
@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("15", 15),
        ("15A", 15),
        ("15 A", 15),
        ("15000 mA", 15),
        ("15000mA", 15),
        ("1/2 A", 0.5),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
    ],
)
def test_stored_table_flc_and_flc_a_units_match_numeric(
    standard: str,
    field: str,
    raw_val: str,
    numeric_val: float,
) -> None:
    base_props: dict[str, Any] = {
        "conductor_min_a": 20,
        "ocpd_max_a": 20,
        field: numeric_val,
        "ol_fla": 15,
        "sizing_code": "NEC",
    }
    unit_props = {**base_props, field: raw_val}
    assert _requirements(unit_props) == _requirements(base_props)
    baseline = _sizing_findings(_build_motor_session(standard=standard, motor_props=base_props))
    actual = _sizing_findings(_build_motor_session(standard=standard, motor_props=unit_props))
    if numeric_val > 9:
        assert any(f.check == "contactor_undersized" for f in baseline)
    assert any(f.check == "overload_needs_nameplate" for f in baseline)
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize("field", ["ol_fla", "FLA", "fla"])
@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("15", 15),
        ("15A", 15),
        ("15 A", 15),
        ("15000 mA", 15),
        ("15000mA", 15),
        ("1/2 A", 0.5),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
    ],
)
def test_stored_overload_current_fields_with_units_match_numeric(
    standard: str,
    field: str,
    raw_val: str,
    numeric_val: float,
) -> None:
    base_props: dict[str, Any] = {
        "conductor_min_a": 20,
        "ocpd_max_a": 20,
        "table_flc": 15,
        field: numeric_val,
    }
    unit_props = {**base_props, field: raw_val}
    assert _requirements(unit_props) == _requirements(base_props)
    baseline = _sizing_findings(_build_motor_session(standard=standard, motor_props=base_props))
    actual = _sizing_findings(_build_motor_session(standard=standard, motor_props=unit_props))
    assert any(f.check == "overload_range_misses_fla" for f in baseline)
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("15", 15),
        ("15A", 15),
        ("15 A", 15),
        ("15000 mA", 15),
        ("15000mA", 15),
        ("1/2 A", 0.5),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
    ],
)
def test_nameplate_fla_supplied_to_size_motor_circuit_matches_numeric(
    standard: str,
    raw_val: str,
    numeric_val: float,
) -> None:
    base_props: dict[str, Any] = {
        "hp": 5,
        "voltage": 460,
        "phases": 3,
        "nameplate_fla": numeric_val,
    }
    unit_props = {**base_props, "nameplate_fla": raw_val}
    req_base = _requirements(base_props)
    req_unit = _requirements(unit_props)
    assert req_base is not None
    assert req_unit == req_base
    assert req_unit["overload_current_a"] == pytest.approx(numeric_val, abs=1e-9)

    baseline = _sizing_findings(_build_motor_session(standard=standard, motor_props=base_props))
    actual = _sizing_findings(_build_motor_session(standard=standard, motor_props=unit_props))
    assert any(f.check == "overload_range_misses_fla" for f in baseline)
    assert actual == baseline


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_all_stored_fields_together_with_units_match_numeric(standard: str) -> None:
    numeric_session = _build_motor_session(
        standard=standard,
        motor_props={
            "conductor_min_a": 20,
            "ocpd_max_a": 20,
            "table_flc": 15,
            "flc_a": 15,
            "ol_fla": 15,
        },
        overload_props={"range": "", "amps_min": 4, "amps_max": 10},
    )
    unit_session = _build_motor_session(
        standard=standard,
        motor_props={
            "conductor_min_a": "20 A",
            "ocpd_max_a": "20A",
            "table_flc": "15000 mA",
            "flc_a": "15 A",
            "ol_fla": "15000mA",
        },
        overload_props={"range": "", "amps_min": "4 A", "amps_max": "10 A"},
    )
    numeric_findings = _sizing_findings(numeric_session)
    unit_findings = _sizing_findings(unit_session)
    assert len(numeric_findings) == 12
    assert Counter(f.check for f in numeric_findings) == {
        "wire_undersized": 9,
        "protection_above_430_52": 1,
        "contactor_undersized": 1,
        "overload_range_misses_fla": 1,
    }
    assert unit_findings == numeric_findings


@pytest.mark.parametrize(
    ("raw_val", "numeric_val"),
    [
        ("1/2 A", 0.5),
        ("500 mA", 0.5),
        ("1-1/2 A", 1.5),
        ("1 1/2 A", 1.5),
        ("1500 mA", 1.5),
    ],
)
def test_fractional_and_milliamp_stored_conductor_min_a_matches_numeric(
    raw_val: str,
    numeric_val: float,
) -> None:
    base = _requirements({"conductor_min_a": numeric_val, "ocpd_max_a": numeric_val})
    actual = _requirements({"conductor_min_a": raw_val, "ocpd_max_a": raw_val})
    assert base is not None
    assert actual == base
    assert actual["conductor_min_a"] == pytest.approx(numeric_val, abs=1e-12)
    assert actual["ocpd_max_a"] == pytest.approx(numeric_val, abs=1e-12)


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_stored_requirements_with_units_override_hp_and_voltage(standard: str) -> None:
    props_with_hp_voltage = {
        "hp": 1,
        "voltage": 460,
        "phases": 3,
        "conductor_min_a": "20 A",
        "ocpd_max_a": "20 A",
        "table_flc": "15 A",
        "ol_fla": "15000 mA",
    }
    props_numeric_stored = {
        "conductor_min_a": 20,
        "ocpd_max_a": 20,
        "table_flc": 15,
        "ol_fla": 15,
    }
    req = _requirements(props_with_hp_voltage)
    assert req is not None
    assert req["conductor_min_a"] == 20.0
    assert req["ocpd_max_a"] == 20.0
    assert req["flc_a"] == 15.0
    assert req["overload_current_a"] == 15.0

    expected = _sizing_findings(
        _build_motor_session(standard=standard, motor_props=props_numeric_stored)
    )
    actual = _sizing_findings(
        _build_motor_session(standard=standard, motor_props=props_with_hp_voltage)
    )
    assert len(expected) == 12
    assert actual == expected

    # Stored unit-qualified conductor_min_a also overrides an invalid voltage string.
    bad_voltage_props = {**props_with_hp_voltage, "voltage": "230/460V"}
    req_bad_v, bad_v = _requirements_for_motor(bad_voltage_props)
    assert bad_v is None
    assert req_bad_v == req
    assert _sizing_findings(
        _build_motor_session(standard=standard, motor_props=bad_voltage_props)
    ) == expected


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_unreadable_question_mark_stays_unknown(standard: str) -> None:
    # Unreadable conductor_min_a stays unknown and does not fall back to hp/voltage.
    unreadable_cond = {
        "hp": 5,
        "voltage": 460,
        "phases": 3,
        "conductor_min_a": "?",
        "ocpd_max_a": "20 A",
        "table_flc": "15 A",
        "ol_fla": "15 A",
    }
    assert _requirements_for_motor(unreadable_cond) == (None, None)
    assert _sizing_findings(
        _build_motor_session(standard=standard, motor_props=unreadable_cond)
    ) == []

    # Unreadable secondary fields stay None without crashing or guessing.
    unreadable_secondary = {
        "conductor_min_a": "20 A",
        "ocpd_max_a": "?",
        "table_flc": "?",
        "ol_fla": "?",
        "sizing_code": "NEC",
    }
    req = _requirements(unreadable_secondary)
    assert req is not None
    assert req["conductor_min_a"] == 20.0
    assert req["ocpd_max_a"] is None
    assert req["flc_a"] is None
    assert req["overload_current_a"] is None

    findings = _sizing_findings(
        _build_motor_session(standard=standard, motor_props=unreadable_secondary)
    )
    checks = Counter(f.check for f in findings)
    assert checks == {"wire_undersized": 9, "overload_needs_nameplate": 1}
    nameplate_msg = next(f.message for f in findings if f.check == "overload_needs_nameplate")
    assert "the table" in nameplate_msg

    # Unreadable flc_a and FLA without table_flc/ol_fla also stay None.
    req_alt = _requirements({"conductor_min_a": "20 A", "flc_a": "?", "FLA": "?"})
    assert req_alt is not None
    assert req_alt["flc_a"] is None
    assert req_alt["overload_current_a"] is None

    # Unreadable nameplate_fla stays None (same as omitted nameplate).
    req_np_unknown = _requirements({"hp": 5, "voltage": 460, "phases": 3, "nameplate_fla": "?"})
    req_np_omitted = _requirements({"hp": 5, "voltage": 460, "phases": 3})
    assert req_np_unknown == req_np_omitted


@pytest.mark.parametrize(
    "phase_value",
    [
        1,
        "1",
        " 1 ",
        "1 phase",
        "1 Phase",
        " 1 phase ",
        "1-ph",
        "1-PH",
        " 1-ph ",
        "1ph",
        "1PH",
        "single phase",
        "Single Phase",
        "single-phase",
        "SINGLE-PHASE",
        " single-phase ",
    ],
)
def test_single_phase_text_forms_size_1hp_230v_motor(phase_value: Any) -> None:
    req = _requirements({"hp": 1, "voltage": 230, "phases": phase_value})
    assert req is not None
    assert req["flc_a"] == 8.0
    assert req["conductor_min_a"] == 10.0
    assert req["ocpd_max_a"] == 20.0
    assert req["overload_current_a"] == 8.0


@pytest.mark.parametrize(
    "phase_value",
    [
        3,
        "3",
        " 3 ",
        "3 phase",
        "3 Phase",
        " 3 phase ",
        "3-ph",
        "3-PH",
        " 3-ph ",
        "3ph",
        "3PH",
        "three phase",
        "Three Phase",
        "three-phase",
        "THREE-PHASE",
        " three-phase ",
        "",
        "   ",
        None,
    ],
)
def test_three_phase_text_forms_and_blank_default_size_1hp_230v_motor(phase_value: Any) -> None:
    props: dict[str, Any] = {"hp": 1, "voltage": 230}
    if phase_value is not None:
        props["phases"] = phase_value
    req = _requirements(props)
    assert req is not None
    assert req["flc_a"] == 4.2
    assert req["conductor_min_a"] == 5.25
    assert req["ocpd_max_a"] == 15.0
    assert req["overload_current_a"] == 4.2


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_single_phase_and_three_phase_text_forms_end_to_end_checks(standard: str) -> None:
    single_numeric = _sizing_findings(
        _build_motor_session(
            standard=standard,
            motor_props={"hp": 1, "voltage": 230, "phases": 1},
            breaker_in="20A",
            overload_props={"range": "", "amps_min": "4 A", "amps_max": "6 A"},
            wire_gauge="14 AWG",
        )
    )
    assert Counter(f.check for f in single_numeric) == {"overload_range_misses_fla": 1}
    for form in ("1 phase", "single-phase", "1-ph", "1ph", "Single Phase"):
        found = _sizing_findings(
            _build_motor_session(
                standard=standard,
                motor_props={"hp": 1, "voltage": 230, "phases": form},
                breaker_in="20A",
                overload_props={"range": "", "amps_min": "4 A", "amps_max": "6 A"},
                wire_gauge="14 AWG",
            )
        )
        assert found == single_numeric

    three_numeric = _sizing_findings(
        _build_motor_session(
            standard=standard,
            motor_props={"hp": 1, "voltage": 230, "phases": 3},
            breaker_in="20A",
            overload_props={"range": "", "amps_min": "4 A", "amps_max": "6 A"},
            wire_gauge="14 AWG",
        )
    )
    assert Counter(f.check for f in three_numeric) == {"protection_above_430_52": 1}
    for form in ("3 phase", "three-phase", "3-ph", "3ph", "", None):
        motor_props: dict[str, Any] = {"hp": 1, "voltage": 230}
        if form is not None:
            motor_props["phases"] = form
        found = _sizing_findings(
            _build_motor_session(
                standard=standard,
                motor_props=motor_props,
                breaker_in="20A",
                overload_props={"range": "", "amps_min": "4 A", "amps_max": "6 A"},
                wire_gauge="14 AWG",
            )
        )
        assert found == three_numeric


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
def test_save_and_reopen_round_trip_with_stored_units_matches_numeric(
    tmp_path: Path,
    standard: str,
) -> None:
    unit_session = _build_motor_session(
        standard=standard,
        motor_props={
            "conductor_min_a": "20 A",
            "ocpd_max_a": "20 A",
            "table_flc": "15000 mA",
            "ol_fla": "15 A",
        },
        overload_props={"range": "", "amps_min": "4 A", "amps_max": "10 A"},
    )
    numeric_session = _build_motor_session(
        standard=standard,
        motor_props={
            "conductor_min_a": 20,
            "ocpd_max_a": 20,
            "table_flc": 15,
            "ol_fla": 15,
        },
        overload_props={"range": "", "amps_min": 4, "amps_max": 10},
    )

    unit_path = tmp_path / f"{standard.lower()}_units.pcad.yaml"
    numeric_path = tmp_path / f"{standard.lower()}_numeric.pcad.yaml"
    unit_session.save(unit_path)
    numeric_session.save(numeric_path)

    reopened_unit = Session.open(unit_path)
    reopened_numeric = Session.open(numeric_path)
    assert reopened_unit.sheet("power").component("M1").properties["conductor_min_a"] == "20 A"

    unit_findings = _sizing_findings(reopened_unit)
    numeric_findings = _sizing_findings(reopened_numeric)
    assert len(unit_findings) == 12
    assert Counter(f.check for f in unit_findings) == {
        "wire_undersized": 9,
        "protection_above_430_52": 1,
        "contactor_undersized": 1,
        "overload_range_misses_fla": 1,
    }
    assert unit_findings == numeric_findings
