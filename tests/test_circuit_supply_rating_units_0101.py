"""Regression tests for unit-aware control supply capacity parsing in Circuit Builder."""

from __future__ import annotations

from typing import Any

import pytest

from panelcad import Session
from panelcad.core.circuit_builder import (
    _Part,
    _supply_capacity_w,
    _supply_load_warning,
    build_motor_circuit,
    supply_load_warning,
)
from panelcad.library.catalog import default_catalog

_NEMA_XFMR = "nema.power.control_transformer"
_IEC_XFMR = "iec.power.control_transformer"
_NEMA_PSU = "nema.power.psu_24v_5a"
_IEC_PSU = "iec.power.psu_24v_5a"


def _session(standard: str = "NEMA/ANSI") -> Session:
    session = Session.create("Supply Rating Test")
    session.set_title_block(standard=standard)
    return session


def _part(
    library_id: str,
    role: str,
    properties: dict[str, Any] | None = None,
    ref: str = "",
) -> _Part:
    return _Part(
        library_id=library_id,
        role=role,
        x=0.0,
        y=0.0,
        ref=ref,
        properties=dict(properties or {}),
    )


def _place_coils(session: Session, count: int) -> None:
    """Place ``count`` independent contactor coils on the active schematic sheet."""

    for idx in range(1, count + 1):
        session.place(
            "nema.contactors.ac3_9a",
            ref=f"M{idx}",
            x=20.0 + idx * 10.0,
            y=20.0,
            properties={"role": "contactor"},
            snap=False,
        )


def _find_supply(session: Session) -> tuple[str, Any]:
    for sheet in session.project.sheets:
        if sheet.kind not in {"schematic", "io"}:
            continue
        for comp in sheet.components:
            if str(comp.properties.get("role") or "") in {"psu", "transformer"}:
                return sheet.id, comp
    raise AssertionError("No control supply component found on schematic sheets")


@pytest.mark.parametrize(
    ("library_id", "role", "props", "expected_w", "expect_warning", "expected_text_w"),
    [
        (_NEMA_XFMR, "transformer", {"VA": 500}, 500.0, False, None),
        (_NEMA_XFMR, "transformer", {"VA": "0.5 kVA"}, 500.0, False, None),
        (_NEMA_XFMR, "transformer", {"VA": "480/120V, 500 VA"}, 500.0, False, None),
        (_NEMA_XFMR, "transformer", {"VA": "60 Hz, 500 VA"}, 500.0, False, None),
        (_NEMA_XFMR, "transformer", {"VA": "1,000 VA"}, 1000.0, False, None),
        (_NEMA_XFMR, "transformer", {"VA": "480/120V, 50 VA"}, 50.0, True, "50 W"),
        (_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "5A"}, 120.0, False, None),
        (_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "500mA"}, 12.0, True, "12 W"),
        (_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "1/2 A"}, 12.0, True, "12 W"),
    ],
)
def test_observed_supply_capacity_and_seven_coil_warnings(
    library_id: str,
    role: str,
    props: dict[str, Any],
    expected_w: float,
    expect_warning: bool,
    expected_text_w: str | None,
) -> None:
    session = _session()
    _place_coils(session, 7)
    ref = "T1" if role == "transformer" else "PS1"
    supply = _part(library_id, role, props, ref=ref)

    capacity = _supply_capacity_w(session, supply)
    assert capacity == pytest.approx(expected_w, abs=1e-9)

    warning = _supply_load_warning(session, {"supply_part": supply})
    if not expect_warning:
        assert warning is None
    else:
        assert warning is not None
        assert expected_text_w is not None
        assert warning == (
            f"Estimated coil load 49 W (7 coils \u00d7 7 W, estimate) "
            f"is over 80% of {ref} ({expected_text_w})."
        )


@pytest.mark.parametrize(
    ("raw_va", "expected_w"),
    [
        # Plain numbers and leading decimals
        (150, 150.0),
        (500.0, 500.0),
        ("500", 500.0),
        ("150.5", 150.5),
        (".5", 0.5),
        ("1,000", 1000.0),
        ("1,250.5", 1250.5),
        # VA and kVA with leading decimals, comma thousands, and case variants
        ("500 VA", 500.0),
        ("500VA", 500.0),
        ("500 va", 500.0),
        ("0.5 kVA", 500.0),
        ("0.5kVA", 500.0),
        ("0.5 kva", 500.0),
        ("0.5 KVA", 500.0),
        (".5 kVA", 500.0),
        (".5kVA", 500.0),
        (".25 kVA", 250.0),
        ("1.5 kVA", 1500.0),
        ("1,000 VA", 1000.0),
        ("1,000VA", 1000.0),
        ("1,500 VA", 1500.0),
        ("1,250.5 VA", 1250.5),
        # Simple, mixed, and unicode fractions
        ("1/2 kVA", 500.0),
        ("1/4 kVA", 250.0),
        ("3/4 kVA", 750.0),
        ("1 / 2 kVA", 500.0),
        ("1\u20442 kVA", 500.0),
        ("1-1/2 kVA", 1500.0),
        ("1 1/2 kVA", 1500.0),
        ("1\u20131/2 kVA", 1500.0),
        ("\u00bd kVA", 500.0),
        ("\u00bc kVA", 250.0),
        ("\u00be kVA", 750.0),
        ("1\u00bd kVA", 1500.0),
        ("1-\u00bd kVA", 1500.0),
        ("1 \u00bd kVA", 1500.0),
        # Compound voltage and frequency prefixes
        ("480/120V, 150 VA", 150.0),
        ("50/60 Hz, 150 VA", 150.0),
        ("480/240V, 50/60 Hz, 500 VA", 500.0),
        ("480/120V, 50/60Hz, .5 kVA", 500.0),
        ("480/120V, 60 Hz, 1,000 VA", 1000.0),
        ("480/120V - 500 VA", 500.0),
        ("60 Hz - 1/2 kVA", 500.0),
        ("480/120V,500VA", 500.0),
        ("500 VA @ 480/120V 60 Hz", 500.0),
        ("0.5 kVA (500 VA)", 500.0),
    ],
)
def test_va_unit_and_notation_variants(raw_va: Any, expected_w: float) -> None:
    session = _session()
    supply = _part(_NEMA_XFMR, "transformer", {"VA": raw_va})
    assert _supply_capacity_w(session, supply) == pytest.approx(expected_w, abs=1e-9)


@pytest.mark.parametrize(
    ("vout", "iout", "expected_w"),
    [
        # Voltage forms (V, VAC, VDC, spaced, case, numeric)
        ("24VDC", "5A", 120.0),
        ("24 VDC", "5 A", 120.0),
        ("24 V DC", "5 A", 120.0),
        ("24V DC", "5A", 120.0),
        ("24 v dc", "5 a", 120.0),
        ("24V", "5A", 120.0),
        ("24 V", "5 A", 120.0),
        ("120VAC", "1A", 120.0),
        ("120 V AC", "1 A", 120.0),
        ("+24 VDC", "5A", 120.0),
        (24, 5, 120.0),
        ("24", "5", 120.0),
        ("24.5 VDC", "2 A", 49.0),
        ("12-1/2 VDC", "2 A", 25.0),
        ("12\u00bd VDC", "2 A", 25.0),
        # Milliamp forms and case consistency
        ("24VDC", "500mA", 12.0),
        ("24VDC", "500 mA", 12.0),
        ("24VDC", "500ma", 12.0),
        ("24VDC", "500 ma", 12.0),
        ("24VDC", "500MA", 12.0),
        ("24VDC", "500 Ma", 12.0),
        ("24VDC", "500mADC", 12.0),
        ("24VDC", "500 mA DC", 12.0),
        ("24VDC", "1,000 mA", 24.0),
        ("24VDC", "250 mA", 6.0),
        # Leading decimals, simple/mixed/unicode fractions, comma thousands
        ("24VDC", ".5 A", 12.0),
        ("24VDC", ".5A", 12.0),
        ("24VDC", ".5", 12.0),
        ("24VDC", "1/2 A", 12.0),
        ("24VDC", "1/2A", 12.0),
        ("24VDC", "1 / 2 A", 12.0),
        ("24VDC", "1\u20442 A", 12.0),
        ("24VDC", "1/4 A", 6.0),
        ("24VDC", "3/4 A", 18.0),
        ("24VDC", "1-1/2 A", 36.0),
        ("24VDC", "1-1/2A", 36.0),
        ("24VDC", "1 1/2 A", 36.0),
        ("24VDC", "1\u20131/2 A", 36.0),
        ("24VDC", "2-3/4 A", 66.0),
        ("24VDC", "\u00bd A", 12.0),
        ("24VDC", "\u00bdA", 12.0),
        ("24VDC", "\u00bc A", 6.0),
        ("24VDC", "\u00be A", 18.0),
        ("24VDC", "1\u00bd A", 36.0),
        ("24VDC", "1-\u00bd A", 36.0),
        ("24VDC", "1 \u00bd A", 36.0),
        ("24VDC", "\u00bd mA", 0.012),
        ("24VDC", "1/2 mA", 0.012),
        ("12 V DC", "1,000 A", 12000.0),
        # Compound strings with non-conflicting context
        ("24 V DC @ 60 Hz", "65 kA, 5 A", 120.0),
        ("24VDC / 500mA", "24VDC / 500mA", 12.0),
        ("24 VDC", "500 mA (0.5 A)", 12.0),
    ],
)
def test_psu_voltage_and_current_variants(
    vout: Any,
    iout: Any,
    expected_w: float,
) -> None:
    session = _session()
    supply = _part(_NEMA_PSU, "psu", {"Vout": vout, "Iout": iout})
    assert _supply_capacity_w(session, supply) == pytest.approx(expected_w, abs=1e-9)


@pytest.mark.parametrize(
    "bad_va",
    [
        # Voltage or frequency only (no VA unit)
        "480/120V",
        "120VAC",
        "24 VDC",
        "60 Hz",
        "50/60 Hz",
        "5A",
        "500 mA",
        # Dual or conflicting VA values
        "100 VA / 200 VA",
        "150 VA, 300 VA",
        "0.5 kVA / 1 kVA",
        "150/50 VA",
        "50/100 VA",
        "100/150 VA",
        "100-150 VA",
        "100 - 150 VA",
        "100 to 150 VA",
        "100 or 150 VA",
        # Negative, zero, zero-denominator, nonfinite, malformed, unreadable
        "-150 VA",
        "\u2212150 VA",
        "-0.5 kVA",
        "-.5 kVA",
        "480/120V, -150 VA",
        -150,
        0,
        0.0,
        "0",
        "0 VA",
        "0 kVA",
        "1/0 VA",
        "1/0 kVA",
        "0/2 kVA",
        "1-1/0 kVA",
        "1/2/4 kVA",
        "1,00 VA",
        "1,0000 VA",
        "0,500 VA",
        "1.2.3 VA",
        "..5 kVA",
        "1e-3 VA",
        "1e+3 VA",
        "TBD",
        "N/A",
        "?",
        "nan",
        "inf",
        "-inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
    ],
)
def test_invalid_va_returns_unknown_and_invents_no_warning(bad_va: Any) -> None:
    session = _session()
    _place_coils(session, 7)
    supply = _part(_NEMA_XFMR, "transformer", {"VA": bad_va}, ref="T1")
    assert _supply_capacity_w(session, supply) is None
    assert _supply_load_warning(session, {"supply_part": supply}) is None


@pytest.mark.parametrize(
    "bad_vout",
    [
        "24/12 VDC",
        "12/24 VDC",
        "5/24 VDC",
        "120/240 VAC",
        "277/480 VAC",
        "24VDC / 12VDC",
        "24 V, 12 V",
        "12-24 VDC",
        "100-240VAC",
        "12 to 24 VDC",
        "\u00b124 VDC",
        "+/- 24 VDC",
        "-24 VDC",
        "\u221224 VDC",
        -24,
        0,
        "0 VDC",
        "1/0 V",
        "24/12/6 VDC",
        "500 VA",
        "60 Hz",
        "5A",
        "TBD",
        "nan",
        "inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
    ],
)
def test_invalid_voltage_returns_unknown(bad_vout: Any) -> None:
    session = _session()
    _place_coils(session, 7)
    supply = _part(_NEMA_PSU, "psu", {"Vout": bad_vout, "Iout": "5A"}, ref="PS1")
    assert _supply_capacity_w(session, supply) is None
    assert _supply_load_warning(session, {"supply_part": supply}) is None


@pytest.mark.parametrize(
    "bad_iout",
    [
        "10/2A",
        "10/2 A",
        "10/5 A",
        "5/10 A",
        "5/5 A",
        "3/2 A",
        "4.8/2.4 A",
        "1/2/4 A",
        "1 / 2 / 4 A",
        "5A / 10A",
        "5 A, 10 A",
        "500 mA / 1 A",
        "5-10 A",
        "1-1/2-2-1/2 A",
        "1/0 A",
        "0/2 A",
        "1-1/0 A",
        "0-1/2 A",
        "-5 A",
        "-500mA",
        "-1-1/2 A",
        "\u22125 A",
        -5,
        0,
        "0 A",
        "0 mA",
        "1,00 A",
        "1,0000 mA",
        "0,500 A",
        "1.2.3 A",
        "..5 A",
        "65 kA",
        "1e-3 A",
        "24 VDC",
        "500 VA",
        "60 Hz",
        "TBD",
        "nan",
        "inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
    ],
)
def test_invalid_current_returns_unknown(bad_iout: Any) -> None:
    session = _session()
    _place_coils(session, 7)
    supply = _part(_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": bad_iout}, ref="PS1")
    assert _supply_capacity_w(session, supply) is None
    assert _supply_load_warning(session, {"supply_part": supply}) is None


def test_precedence_and_va_fallback_when_voltage_or_current_is_invalid() -> None:
    session = _session()

    # Library < part < schematic component properties precedence
    session.place(
        _NEMA_XFMR,
        ref="T1",
        x=40.0,
        y=40.0,
        properties={"role": "transformer", "VA": "1,000 VA"},
        snap=False,
    )
    assert _supply_capacity_w(session, _part(_NEMA_XFMR, "transformer")) == pytest.approx(150.0)
    assert _supply_capacity_w(
        session, _part(_NEMA_XFMR, "transformer", {"VA": "0.5 kVA"})
    ) == pytest.approx(500.0)
    assert _supply_capacity_w(
        session, _part(_NEMA_XFMR, "transformer", {"VA": "0.5 kVA"}, ref="T1")
    ) == pytest.approx(1000.0)

    # Voltage * current takes precedence over VA, then VA > va > rating_va
    assert _supply_capacity_w(
        session, _part(_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "5A", "VA": "500 VA"})
    ) == pytest.approx(120.0)
    assert _supply_capacity_w(
        session, _part(_NEMA_XFMR, "transformer", {"VA": "", "va": "250 VA", "rating_va": "500 VA"})
    ) == pytest.approx(250.0)
    assert _supply_capacity_w(
        session, _part(_NEMA_XFMR, "transformer", {"VA": None, "va": "", "rating_va": "0.75 kVA"})
    ) == pytest.approx(750.0)

    # V and current aliases when Vout / Iout are blank or absent
    assert _supply_capacity_w(
        session,
        _part(_NEMA_PSU, "psu", {"Vout": "", "V": "24 V DC", "Iout": "", "current": "500mA"}),
    ) == pytest.approx(12.0)

    # Invalid explicit Vout or Iout must not guess from V or current aliases
    assert (
        _supply_capacity_w(
            session,
            _part(_NEMA_PSU, "psu", {"Vout": "24/12 VDC", "V": "24VDC", "Iout": "5A"}),
        )
        is None
    )
    assert (
        _supply_capacity_w(
            session,
            _part(_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "10/2A", "current": "5A"}),
        )
        is None
    )

    # Independently valid VA rating acts as fallback when voltage or current is invalid
    assert _supply_capacity_w(
        session,
        _part(_NEMA_PSU, "psu", {"Vout": "24/12 VDC", "Iout": "5A", "VA": "150 VA"}),
    ) == pytest.approx(150.0)
    assert _supply_capacity_w(
        session,
        _part(_NEMA_PSU, "psu", {"Vout": "24VDC", "Iout": "10/2A", "VA": "0.5 kVA"}),
    ) == pytest.approx(500.0)
    assert _supply_capacity_w(
        session,
        _part(_NEMA_PSU, "psu", {"Vout": "24/12 VDC", "Iout": "1/0 A", "rating_va": "480/120V, 200 VA"}),
    ) == pytest.approx(200.0)
    assert (
        _supply_capacity_w(
            session,
            _part(_NEMA_PSU, "psu", {"Vout": "24/12 VDC", "Iout": "10/2A", "VA": "480/120V"}),
        )
        is None
    )


def test_supply_load_warning_threshold_and_text_format() -> None:
    # 7 coils * 7 W = 49 W; 80% of 61.25 W is exactly 49 W (no warning)
    assert supply_load_warning(61.25, 7, "T1") is None
    assert supply_load_warning(500.0, 7, "T1") is None
    assert supply_load_warning(120.0, 7, "PS1") is None

    over_xfmr = supply_load_warning(50.0, 7, "T1")
    assert over_xfmr == "Estimated coil load 49 W (7 coils \u00d7 7 W, estimate) is over 80% of T1 (50 W)."

    over_psu = supply_load_warning(12.0, 7, "PS1")
    assert over_psu == "Estimated coil load 49 W (7 coils \u00d7 7 W, estimate) is over 80% of PS1 (12 W)."

    over_two = supply_load_warning(12.0, 2, "PS1")
    assert over_two == "Estimated coil load 14 W (2 coils \u00d7 7 W, estimate) is over 80% of PS1 (12 W)."


@pytest.mark.parametrize("standard", ["NEMA/ANSI", "IEC"])
@pytest.mark.parametrize(
    ("iout", "expect_warning"),
    [
        ("500mA", True),
        ("5A", False),
    ],
)
def test_build_motor_circuit_reused_24v_supply_warning(
    standard: str,
    iout: str,
    expect_warning: bool,
) -> None:
    session = _session(standard)
    first = build_motor_circuit(
        session,
        kind="dol",
        control="local",
        control_voltage=24,
        standard=standard,
    )
    assert first["standard"] == standard

    supply_sheet_id, supply_comp = _find_supply(session)
    session.set_component_properties(
        supply_comp.id,
        {"Vout": "24VDC", "Iout": iout},
        sheet_id=supply_sheet_id,
    )

    second = build_motor_circuit(
        session,
        kind="dol",
        control="local",
        control_voltage=24,
        standard=standard,
    )
    assert second["shared_supply"] == supply_comp.id

    load_warnings = [
        msg for msg in second["warnings"] if "Estimated coil load" in str(msg)
    ]
    layout_load_warnings = [
        msg for msg in second["layout"].get("warnings", []) if "Estimated coil load" in str(msg)
    ]
    if expect_warning:
        expected_msg = (
            f"Estimated coil load 14 W (2 coils \u00d7 7 W, estimate) "
            f"is over 80% of {supply_comp.id} (12 W)."
        )
        assert load_warnings == [expected_msg]
        assert layout_load_warnings == [expected_msg]
    else:
        assert load_warnings == []
        assert layout_load_warnings == []


def test_all_builtin_library_supplies_and_transformers_preserve_base_capacities() -> None:
    session = _session()
    catalog = default_catalog()
    supplies = sorted(
        (
            device
            for device in catalog.devices.values()
            if device.category in {"power.transformer", "power.supply"}
        ),
        key=lambda dev: dev.library_id,
    )
    expected_base_capacities = {
        _IEC_XFMR: 100.0,
        _IEC_PSU: 120.0,
        _NEMA_XFMR: 150.0,
        _NEMA_PSU: 120.0,
    }
    assert {dev.library_id for dev in supplies} == set(expected_base_capacities)
    for device in supplies:
        role = "transformer" if device.category == "power.transformer" else "psu"
        actual = _supply_capacity_w(session, _part(device.library_id, role))
        assert actual == pytest.approx(expected_base_capacities[device.library_id], abs=1e-9), (
            device.library_id,
            device.properties,
            actual,
        )
