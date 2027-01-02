"""Regression tests for unit-aware transformer and voltage parsing in UL 508A SCCR."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from panelcad import Session
from panelcad.electrical.sccr import compute_sccr, nameplate_text, sccr_findings
from panelcad.io.yaml_format import load_project
from panelcad.library import default_catalog

REPO_ROOT = Path(__file__).resolve().parents[1]


def _part(result: dict[str, Any], ref: str) -> dict[str, Any]:
    return next(item for item in result["components"] if item["ref"] == ref)


def _xfmr_circuit(
    *,
    k1_sccr_ka: float | str | None = 2,
    available_ka: float | None = 18,
    available_v: Any = 480,
    sccr_voltage: Any = None,
    motor_props: dict[str, Any] | None = None,
    **t1_props: Any,
) -> Session:
    """Build CB1 (65 kA) -> T1 -> K1 with optional motor and 18 kA @ 480 V available fault."""

    session = Session.create("XFMR Unit SCCR")
    session.place(
        "nema.breakers.mcb_3p_32a",
        ref="CB1",
        x=20,
        y=10,
        properties={"ir_ka": 65},
        snap=False,
    )
    session.place(
        "nema.power.control_transformer",
        ref="T1",
        x=20,
        y=70,
        properties=t1_props or None,
        snap=False,
    )
    k1_props = {} if k1_sccr_ka is None else {"sccr_ka": k1_sccr_ka}
    session.place(
        "nema.contactors.ac3_9a",
        ref="K1",
        x=20,
        y=140,
        properties=k1_props or None,
        snap=False,
    )
    session.wire("CB1.2", "T1.H1")
    session.wire("T1.X1", "K1.L1")
    if motor_props is not None:
        session.place(
            "nema.loads.motor_3ph",
            ref="MTR1",
            x=20,
            y=210,
            properties={"role": "motor", **motor_props},
            snap=False,
        )
        session.wire("K1.T1", "MTR1.T1")
    if available_ka is not None:
        numeric_v = available_v if isinstance(available_v, (int, float)) else None
        session.set_available_fault(available_ka, voltage=numeric_v)
        if available_v is not None:
            session.project.properties["available_fault_voltage"] = available_v
    if sccr_voltage is not None:
        session.project.properties["sccr_voltage"] = sccr_voltage
    return session


def _fault_warnings(session: Session) -> list[Any]:
    return [
        finding
        for finding in sccr_findings(session.project, session.catalog, session.parts)
        if finding.check == "sccr_below_available"
    ]


@pytest.mark.parametrize(
    "rating_props",
    [
        {"VA": "25000 VA"},
        {"VA": "25 kVA"},
        {"VA": "25,000 VA"},
        {"VA": "25,000"},
        {"VA": 25000},
        {"kva": 25},
        {"kVA": "25 kVA"},
        {"kVA": "25,000 VA"},
    ],
)
def test_va_25000_va_and_25_kva_match_in_formula_mode_and_warn(
    rating_props: dict[str, Any],
) -> None:
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        **rating_props,
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated["limiting_refs"] == ["K1"]
    assert rated["below_available"] is True
    assert "9.921 kA" in _part(rated, "T1")["base_source"]
    assert any("below 9.921 kA" in flag for flag in _part(rated, "T1")["flags"])
    assert nameplate_text(session.project, session.catalog) == "SCCR 2 kA @ 480 V"

    warnings = _fault_warnings(session)
    assert len(warnings) == 1
    assert warnings[0].severity == "warning"
    assert "2 kA" in warnings[0].message
    assert "18 kA" in warnings[0].message


@pytest.mark.parametrize(
    "rating_props",
    [
        {"VA": "25000 VA"},
        {"VA": "25 kVA"},
        {"VA": "25,000 VA"},
        {"VA": 25000},
    ],
)
def test_va_25_kva_does_not_trigger_sb431_screen_and_keeps_warning(
    rating_props: dict[str, Any],
) -> None:
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage_ceiling=120,
        **rating_props,
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated["below_available"] is True
    assert any("above 10" in flag for flag in _part(rated, "T1")["flags"])
    assert any("Enter kVA" in flag for flag in _part(rated, "T1")["flags"])
    assert nameplate_text(session.project, session.catalog) == "SCCR 2 kA @ 480 V"
    assert len(_fault_warnings(session)) == 1


@pytest.mark.parametrize(
    "rating_props",
    [
        {"VA": "50000"},
        {"VA": "50 kVA"},
        {"VA": "50,000 VA"},
        {"VA": 50000},
        {"kVA": "50,000 VA"},
    ],
)
def test_va_50000_and_50_kva_match_in_three_phase_and_single_phase_formula_and_screen(
    rating_props: dict[str, Any],
) -> None:
    three_ph_low = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=480,
        phases=3,
        **rating_props,
    )
    rated_3p_low = three_ph_low.compute_sccr()
    assert rated_3p_low["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_3p_low, "K1")["effective_ka"] == pytest.approx(2.0)
    assert "2.864 kA" in _part(rated_3p_low, "T1")["base_source"]
    assert rated_3p_low["below_available"] is True
    assert len(_fault_warnings(three_ph_low)) == 1

    three_ph_ok = _xfmr_circuit(
        k1_sccr_ka=5,
        secondary_voltage=480,
        phases=3,
        **rating_props,
    )
    rated_3p_ok = three_ph_ok.compute_sccr()
    assert rated_3p_ok["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_3p_ok, "K1")["effective_ka"] == pytest.approx(65.0)
    assert rated_3p_ok["below_available"] is False
    assert _fault_warnings(three_ph_ok) == []

    one_ph = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=480,
        phases=1,
        **rating_props,
    )
    rated_1p = one_ph.compute_sccr()
    assert rated_1p["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_1p, "K1")["effective_ka"] == pytest.approx(2.0)
    assert "4.96 kA" in _part(rated_1p, "T1")["base_source"]
    assert rated_1p["below_available"] is True

    screened = _xfmr_circuit(k1_sccr_ka=None, **rating_props)
    rated_screen = screened.compute_sccr()
    assert rated_screen["panel_sccr_ka"] == pytest.approx(5.0)
    assert _part(rated_screen, "K1")["effective_ka"] == pytest.approx(5.0)
    assert rated_screen["below_available"] is True


@pytest.mark.parametrize(
    "rating_props",
    [
        {"kVA": "2500 VA"},
        {"kVA": "2,500 VA"},
        {"kva": "2500 VA"},
        {"VA": "2500"},
        {"VA": "2,500"},
        {"VA": 2500},
        {"kva": 2.5},
    ],
)
def test_kva_2500_va_matches_va_2500_in_formula_and_screen_modes(
    rating_props: dict[str, Any],
) -> None:
    formula = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        **rating_props,
    )
    rated_formula = formula.compute_sccr()
    assert rated_formula["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_formula, "K1")["effective_ka"] == pytest.approx(65.0)
    assert "0.992 kA" in _part(rated_formula, "T1")["base_source"]
    assert rated_formula["below_available"] is False
    assert _fault_warnings(formula) == []
    assert nameplate_text(formula.project, formula.catalog) == "SCCR 65 kA @ 480 V"

    screen = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage_ceiling=120,
        **rating_props,
    )
    rated_screen = screen.compute_sccr()
    assert rated_screen["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_screen, "K1")["effective_ka"] == pytest.approx(65.0)
    assert "SB4.3.1 screen" in _part(rated_screen, "T1")["base_source"]
    assert rated_screen["below_available"] is False
    assert _fault_warnings(screen) == []


def test_bare_kva_stays_kva_and_field_priority_is_preserved() -> None:
    bare_kva = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        kVA="2500",
    )
    rated_bare = bare_kva.compute_sccr()
    assert rated_bare["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_bare, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated_bare["below_available"] is True

    # Priority: kva > kVA > VA.
    prio_lower = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        kva="2,500 VA",
        kVA=25,
        VA=50000,
    )
    assert prio_lower.compute_sccr()["panel_sccr_ka"] == pytest.approx(65.0)

    prio_upper = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        kva="",
        kVA="2500 VA",
        VA=50000,
    )
    assert prio_upper.compute_sccr()["panel_sccr_ka"] == pytest.approx(65.0)


@pytest.mark.parametrize(
    ("sec_key", "sec_val"),
    [
        ("secondary_voltage", "60 Hz, 120 VAC"),
        ("secondary_v", "60 Hz, 120 VAC"),
        ("secondary_voltage", "1 Ph, 120 V"),
        ("secondary_voltage", "120"),
        ("secondary_voltage", 120),
    ],
)
def test_secondary_voltage_with_leading_frequency_or_phase_single_phase(
    sec_key: str,
    sec_val: Any,
) -> None:
    # 5 kVA, 1-ph, 120 V, Z=2.1% -> ISC = 1.984 kA <= 2 kA (raises K1 to 65 kA).
    # Reading 60 Hz as 60 V would double ISC to 3.968 kA and leave K1 at 2 kA.
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=5,
        phases=1,
        **{sec_key: sec_val},
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(65.0)
    assert "1.984 kA" in _part(rated, "T1")["base_source"]
    assert rated["below_available"] is False


@pytest.mark.parametrize("sec_val", ["60 Hz, 480 VAC", "3 Ph, 480 V", "3 Ph, 60 Hz, 480 VAC"])
def test_secondary_voltage_with_leading_frequency_or_phase_three_phase(sec_val: str) -> None:
    # 15 kVA, 3-ph, 480 V, Z=2.1% -> ISC = 0.859 kA <= 2 kA (raises K1 to 65 kA).
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=15,
        phases=3,
        secondary_voltage=sec_val,
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(65.0)
    assert "0.859 kA" in _part(rated, "T1")["base_source"]
    assert rated["below_available"] is False


def test_secondary_voltage_ceiling_with_leading_frequency_phase_and_dual_voltages() -> None:
    ok_120 = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=5,
        secondary_voltage_ceiling="60 Hz, 120 VAC",
    )
    rated_120 = ok_120.compute_sccr()
    assert rated_120["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_120, "K1")["effective_ka"] == pytest.approx(65.0)
    assert "≤120 V" in _part(rated_120, "T1")["base_source"]

    # 60 Hz, 240 VAC must read 240 V (> 120 V), so the 2 kA screen does NOT apply.
    high_240 = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=5,
        secondary_voltage_ceiling="60 Hz, 240 VAC",
    )
    rated_240 = high_240.compute_sccr()
    assert rated_240["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_240, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated_240["below_available"] is True
    assert len(_fault_warnings(high_240)) == 1

    # Dual ceiling 120/240 VAC conservatively uses upper voltage (240 V > 120 V) and flags it.
    dual_ceiling = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=5,
        secondary_voltage_ceiling="120/240 VAC",
    )
    rated_dual = dual_ceiling.compute_sccr()
    assert rated_dual["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_dual, "K1")["effective_ka"] == pytest.approx(2.0)
    assert any("Multiple secondary voltage ceilings" in flag for flag in _part(rated_dual, "T1")["flags"])


@pytest.mark.parametrize("dual_sec", ["120/240 VAC", "240/120 VAC", "240 V / 120 V"])
def test_dual_transformer_secondary_voltage_uses_lowest_voltage_conservatively(
    dual_sec: str,
) -> None:
    # 10 kVA, 1-ph: at 240 V ISC=1.984 kA (would raise 2 kA K1); at 120 V ISC=3.968 kA (holds 2 kA K1).
    held = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=10,
        phases=1,
        secondary_voltage=dual_sec,
    )
    rated_held = held.compute_sccr()
    assert rated_held["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_held, "K1")["effective_ka"] == pytest.approx(2.0)
    assert "3.968 kA" in _part(rated_held, "T1")["base_source"]
    assert any("Multiple secondary voltages" in flag and "120 V" in flag for flag in _part(rated_held, "T1")["flags"])
    assert rated_held["below_available"] is True
    assert len(_fault_warnings(held)) == 1

    # A 5 kA contactor still clears the conservative 3.968 kA threshold and keeps the multi-voltage flag.
    raised = _xfmr_circuit(
        k1_sccr_ka=5,
        kva=10,
        phases=1,
        secondary_voltage=dual_sec,
    )
    rated_raised = raised.compute_sccr()
    assert rated_raised["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_raised, "K1")["effective_ka"] == pytest.approx(65.0)
    assert any("Multiple secondary voltages" in flag for flag in rated_raised["flags"])


def test_dual_three_phase_secondary_voltage_wye_uses_lowest_voltage() -> None:
    # 10 kVA, 3-ph, 208Y/120 VAC: at 208 V ISC=1.322 kA; at 120 V ISC=2.291 kA > 2 kA.
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        kva=10,
        phases=3,
        secondary_voltage="208Y/120 VAC",
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(2.0)
    assert "2.291 kA" in _part(rated, "T1")["base_source"]
    assert any("Multiple secondary voltages" in flag and "120 V" in flag for flag in rated["flags"])


@pytest.mark.parametrize(
    ("raw_v", "expected_v", "expect_multi_flag"),
    [
        ("60 Hz, 480 VAC", 480.0, False),
        ("3 Ph, 480 V", 480.0, False),
        ("480", 480.0, False),
        (480, 480.0, False),
        ("1,200 V", 1200.0, False),
        ("230/460 VAC", 460.0, True),
        ("480Y/277 VAC", 480.0, True),
    ],
)
def test_panel_voltage_from_sccr_voltage_and_motor_voltage(
    raw_v: Any,
    expected_v: float,
    expect_multi_flag: bool,
) -> None:
    # Project sccr_voltage.
    proj_session = _xfmr_circuit(
        k1_sccr_ka=2,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        sccr_voltage=raw_v,
    )
    rated_proj = proj_session.compute_sccr()
    assert rated_proj["voltage"] == pytest.approx(expected_v)
    assert rated_proj["voltage_source"] == "project sccr_voltage"
    expected_label = f"SCCR 2 kA @ {int(expected_v)} V"
    assert nameplate_text(proj_session.project, proj_session.catalog) == expected_label
    has_multi = any("Multiple voltages declared" in flag for flag in rated_proj["flags"])
    assert has_multi is expect_multi_flag

    # Motor nameplate voltage (voltage and volts properties).
    for motor_key in ("voltage", "volts"):
        motor_session = _xfmr_circuit(
            k1_sccr_ka=5,
            VA="25 kVA",
            secondary_voltage=120,
            phases=1,
            motor_props={motor_key: raw_v},
        )
        rated_motor = motor_session.compute_sccr()
        assert rated_motor["voltage"] == pytest.approx(expected_v)
        assert rated_motor["voltage_source"] == "motor nameplate voltage"
        assert nameplate_text(motor_session.project, motor_session.catalog) == (
            f"SCCR 5 kA @ {int(expected_v)} V"
        )
        has_motor_multi = any("Multiple voltages declared" in flag for flag in rated_motor["flags"])
        assert has_motor_multi is expect_multi_flag


def test_available_fault_voltage_unit_parsing_dual_and_unreadable() -> None:
    # Leading frequency must parse 480 V (matching panel 480 V), not 60 V.
    same_v = _xfmr_circuit(
        k1_sccr_ka=2,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        sccr_voltage=480,
        available_v="60 Hz, 480 VAC",
    )
    rated_same = same_v.compute_sccr()
    assert rated_same["available_fault_voltage"] == pytest.approx(480.0)
    warnings_same = _fault_warnings(same_v)
    assert len(warnings_same) == 1
    assert "60 V" not in warnings_same[0].message
    assert "Available fault is entered at" not in warnings_same[0].message

    # Leading phase must parse 240 V, not 3 V.
    diff_v = _xfmr_circuit(
        k1_sccr_ka=2,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        sccr_voltage=480,
        available_v="3 Ph, 240 V",
    )
    rated_diff = diff_v.compute_sccr()
    assert rated_diff["available_fault_voltage"] == pytest.approx(240.0)
    warnings_diff = _fault_warnings(diff_v)
    assert len(warnings_diff) == 1
    assert "Available fault is entered at 240 V." in warnings_diff[0].message

    # Dual available_fault_voltage uses upper bound and adds a flag.
    dual_v = _xfmr_circuit(
        k1_sccr_ka=2,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        sccr_voltage=480,
        available_v="230/460 VAC",
    )
    rated_dual = dual_v.compute_sccr()
    assert rated_dual["available_fault_voltage"] == pytest.approx(460.0)
    assert any(
        "Multiple voltages declared in available_fault_voltage" in flag
        for flag in rated_dual["flags"]
    )

    # Unreadable/negative/wrong-unit available_fault_voltage leaves it None and warns cleanly.
    for bad_v in ("60 Hz", "-480 V", -480, 0, "18 kA", "TBD"):
        bad_session = _xfmr_circuit(
            k1_sccr_ka=2,
            VA="25 kVA",
            secondary_voltage=120,
            phases=1,
            sccr_voltage=480,
            available_v=bad_v,
        )
        rated_bad = bad_session.compute_sccr()
        assert rated_bad["available_fault_voltage"] is None
        assert rated_bad["below_available"] is True
        assert any("available_fault_voltage" in flag and "could not be read" in flag for flag in rated_bad["flags"])
        warnings_bad = _fault_warnings(bad_session)
        assert len(warnings_bad) == 1
        assert "Available fault is entered at" not in warnings_bad[0].message


@pytest.mark.parametrize(
    ("key", "bad_val"),
    [
        ("kVA", "25 kW"),
        ("kVA", "120 VAC"),
        ("kVA", "60 Hz"),
        ("kVA", "-5"),
        ("kVA", -5),
        ("kVA", "-5 kVA"),
        ("kVA", 0),
        ("kVA", "0 kVA"),
        ("kVA", "TBD"),
        ("kVA", "10/25 kVA"),
        ("VA", "25 kW"),
        ("VA", "-5000"),
        ("VA", "-5000 VA"),
        ("VA", "60 Hz"),
        ("VA", "25,05 VA"),
        ("kva", "unreadable"),
    ],
)
def test_unreadable_negative_or_wrong_unit_transformer_kva_does_not_raise_rating(
    key: str,
    bad_val: Any,
) -> None:
    session = _xfmr_circuit(
        k1_sccr_ka=2,
        secondary_voltage=120,
        phases=1,
        **{key: bad_val},
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated["below_available"] is True
    t1_flags = _part(rated, "T1")["flags"]
    assert any("could not be read" in flag for flag in t1_flags)
    assert any("Enter kVA, secondary_voltage, and phases, or transformer_isc_ka." in flag for flag in t1_flags)
    assert len(_fault_warnings(session)) == 1


def test_unreadable_kva_does_not_fall_through_to_va() -> None:
    for bad_props in (
        {"kVA": "25 kW", "VA": 2500},
        {"kVA": "-5", "VA": "2500 VA"},
        {"kVA": "TBD", "VA": 2500},
        {"kva": "bad", "kVA": 2.5, "VA": 2500},
    ):
        session = _xfmr_circuit(
            k1_sccr_ka=2,
            secondary_voltage_ceiling=120,
            **bad_props,
        )
        rated = session.compute_sccr()
        assert rated["panel_sccr_ka"] == pytest.approx(2.0)
        assert _part(rated, "K1")["effective_ka"] == pytest.approx(2.0)
        assert rated["below_available"] is True
        t1_flags = _part(rated, "T1")["flags"]
        assert any("could not be read" in flag for flag in t1_flags)
        assert any("Enter kVA, secondary_voltage, and phases, or transformer_isc_ka." in flag for flag in t1_flags)


@pytest.mark.parametrize(
    "bad_voltage",
    ["60 Hz", "25 kVA", "-120 V", -120, 0, "0 V", "TBD", "120/240"],
)
def test_present_unreadable_secondary_voltage_blocks_sb431_screen(bad_voltage: Any) -> None:
    # With kva=5 and K1=5 kA, a truly missing secondary_voltage would trigger the <=10 kVA screen
    # and raise K1 to 65 kA. A present but unreadable secondary_voltage must NOT allow the screen.
    session = _xfmr_circuit(
        k1_sccr_ka=5,
        kva=5,
        phases=1,
        secondary_voltage=bad_voltage,
    )
    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == pytest.approx(5.0)
    assert _part(rated, "K1")["effective_ka"] == pytest.approx(5.0)
    assert rated["below_available"] is True
    t1_flags = _part(rated, "T1")["flags"]
    assert any("secondary_voltage" in flag and "could not be read" in flag for flag in t1_flags)
    assert any("Enter kVA, secondary_voltage, and phases, or transformer_isc_ka." in flag for flag in t1_flags)
    assert len(_fault_warnings(session)) == 1

    # Present unreadable secondary_voltage also must not fall through to secondary_v.
    no_fallthrough = _xfmr_circuit(
        k1_sccr_ka=5,
        kva=5,
        phases=1,
        secondary_voltage=bad_voltage,
        secondary_v=120,
    )
    rated_nf = no_fallthrough.compute_sccr()
    assert rated_nf["panel_sccr_ka"] == pytest.approx(5.0)
    assert _part(rated_nf, "K1")["effective_ka"] == pytest.approx(5.0)

    # Present unreadable secondary_voltage_ceiling must also not raise K1 via screen.
    bad_ceil = _xfmr_circuit(
        k1_sccr_ka=5,
        kva=5,
        secondary_voltage_ceiling=bad_voltage,
    )
    rated_ceil = bad_ceil.compute_sccr()
    assert rated_ceil["panel_sccr_ka"] == pytest.approx(5.0)
    assert _part(rated_ceil, "K1")["effective_ka"] == pytest.approx(5.0)
    assert any("secondary_voltage_ceiling" in flag and "could not be read" in flag for flag in _part(rated_ceil, "T1")["flags"])
    assert any("Enter kVA, secondary_voltage, and phases, or transformer_isc_ka." in flag for flag in _part(rated_ceil, "T1")["flags"])


@pytest.mark.parametrize("bad_voltage", ["60 Hz", "25 kVA", "-480 V", -480, 0, "TBD"])
def test_unreadable_panel_and_motor_voltage_falls_back_to_assumed_with_flags(
    bad_voltage: Any,
) -> None:
    proj_session = _xfmr_circuit(
        k1_sccr_ka=2,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        sccr_voltage=bad_voltage,
    )
    rated_proj = proj_session.compute_sccr()
    assert rated_proj["voltage"] == pytest.approx(480.0)
    assert rated_proj["voltage_source"] == "assumed 480 V"
    assert any("sccr_voltage" in flag and "could not be read" in flag for flag in rated_proj["flags"])
    assert any("Enter sccr_voltage." in flag for flag in rated_proj["flags"])

    motor_session = _xfmr_circuit(
        k1_sccr_ka=5,
        VA="25 kVA",
        secondary_voltage=120,
        phases=1,
        motor_props={"voltage": bad_voltage},
    )
    rated_motor = motor_session.compute_sccr()
    assert rated_motor["voltage"] == pytest.approx(480.0)
    assert rated_motor["voltage_source"] == "assumed 480 V"
    assert any("could not be read" in flag for flag in rated_motor["flags"])
    assert any("Enter sccr_voltage." in flag for flag in rated_motor["flags"])


def test_user_transformer_isc_ka_still_wins_when_kva_or_voltage_is_unreadable() -> None:
    raised = _xfmr_circuit(
        k1_sccr_ka=2,
        kVA="not a rating",
        secondary_voltage="60 Hz",
        transformer_isc_ka=1.5,
    )
    rated_raised = raised.compute_sccr()
    assert rated_raised["panel_sccr_ka"] == pytest.approx(65.0)
    assert _part(rated_raised, "K1")["effective_ka"] == pytest.approx(65.0)
    assert _part(rated_raised, "T1")["base_source"] == "user transformer_isc_ka"
    assert rated_raised["below_available"] is False
    assert _fault_warnings(raised) == []

    held = _xfmr_circuit(
        k1_sccr_ka=2,
        kVA="25 kW",
        transformer_isc_ka="5,000 A",
    )
    rated_held = held.compute_sccr()
    assert rated_held["panel_sccr_ka"] == pytest.approx(2.0)
    assert _part(rated_held, "K1")["effective_ka"] == pytest.approx(2.0)
    assert rated_held["below_available"] is True
    assert len(_fault_warnings(held)) == 1


# Default SCCR results captured from the base commit across every shipped examples/**/*.pcad.yaml.
_BASE_EXAMPLE_SCCR: dict[str, dict[str, Any]] = {
    "examples/dol_starter.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["U1"],
        "incomplete": True,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/from-print-fig-p2.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": None,
        "limiting_refs": [],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/panels/01_dol_motor_starter.pcad.yaml": {
        "panel_sccr_ka": 5.0,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["K1", "F1"],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "SCCR 5 kA @ 480 V",
    },
    "examples/panels/02_vfd_plc_conveyor_panel.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["U1"],
        "incomplete": True,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/panels/03_booster_pump_control_panel.pcad.yaml": {
        "panel_sccr_ka": 5.0,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["K1", "F1", "K2", "F2"],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "SCCR 5 kA @ 480 V",
    },
    "examples/sample_catalog.pcad.yaml": {
        "panel_sccr_ka": 5.0,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["K1", "F1"],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "SCCR 5 kA @ 480 V",
    },
    "examples/scan_ladder_demo.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": 5.0,
        "limiting_refs": ["FU2", "FU3"],
        "incomplete": True,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/vendor_strip/strip_sample.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": None,
        "limiting_refs": [],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/xref_iec_mirror.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": None,
        "limiting_refs": [],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
    "examples/xref_nema_seal_in.pcad.yaml": {
        "panel_sccr_ka": None,
        "voltage": 480.0,
        "voltage_source": "assumed 480 V",
        "known_minimum_ka": None,
        "limiting_refs": [],
        "incomplete": False,
        "below_available": False,
        "available_fault_ka": None,
        "available_fault_voltage": None,
        "nameplate_text": "",
    },
}


def test_every_shipped_example_keeps_its_base_default_sccr_result() -> None:
    catalog = default_catalog()
    discovered = {
        path.relative_to(REPO_ROOT).as_posix(): path
        for path in sorted(REPO_ROOT.glob("examples/**/*.pcad.yaml"))
    }
    assert set(discovered) == set(_BASE_EXAMPLE_SCCR)
    for rel, expected in _BASE_EXAMPLE_SCCR.items():
        project = load_project(discovered[rel])
        result = compute_sccr(project, catalog)
        assert result.panel_sccr_ka == expected["panel_sccr_ka"], rel
        assert result.voltage == expected["voltage"], rel
        assert result.voltage_source == expected["voltage_source"], rel
        assert result.known_minimum_ka == expected["known_minimum_ka"], rel
        assert result.limiting_refs == expected["limiting_refs"], rel
        assert result.incomplete == expected["incomplete"], rel
        assert result.below_available == expected["below_available"], rel
        assert result.available_fault_ka == expected["available_fault_ka"], rel
        assert result.available_fault_voltage == expected["available_fault_voltage"], rel
        assert nameplate_text(project, catalog) == expected["nameplate_text"], rel
