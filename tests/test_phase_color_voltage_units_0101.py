"""Regression tests for unit-qualified voltage parsing in phase color selection."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.phase_color import _infer_voltage, palette_for, wire_phase_pens

REPO_ROOT = Path(__file__).resolve().parents[1]
DOL_EXAMPLE = REPO_ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"

NEMA_LOW_STROKES = {"L1": "#111111", "L2": "#c42020", "L3": "#1d4e9e"}
NEMA_HIGH_STROKES = {"L1": "#6b3e23", "L2": "#e06a12", "L3": "#c9a000"}
IEC_STROKES = {"L1": "#6b3e23", "L2": "#111111", "L3": "#7f7f7f"}
GROUND_STROKE = "#1e8a34"
NEMA_NEUTRAL_STROKE = "#a6a6a6"

L1_WIRES = ("w1", "w4", "w7")
L2_WIRES = ("w2", "w5", "w8")
L3_WIRES = ("w3", "w6", "w9")
PE_WIRES = ("w18", "w19")


def _open_dol_project(*, standard: str = "NEMA/ANSI") -> tuple[Session, object]:
    session = Session.open(DOL_EXAMPLE)
    session.set_title_block(standard=standard)
    for sheet in session.project.sheets:
        for comp in sheet.components:
            comp.properties.pop("voltage", None)
    power = session.project.sheet("power")
    return session, power


def _assert_phase_strokes(
    session: Session,
    sheet: object,
    expected_strokes: dict[str, str],
    *,
    ground_outline: str | None = None,
) -> None:
    pens = wire_phase_pens(session.project, sheet, session.catalog)
    for wire_id in L1_WIRES:
        assert pens[wire_id].phase == "L1"
        assert pens[wire_id].stroke == expected_strokes["L1"]
    for wire_id in L2_WIRES:
        assert pens[wire_id].phase == "L2"
        assert pens[wire_id].stroke == expected_strokes["L2"]
    for wire_id in L3_WIRES:
        assert pens[wire_id].phase == "L3"
        assert pens[wire_id].stroke == expected_strokes["L3"]
    for wire_id in PE_WIRES:
        assert pens[wire_id].phase == "PE"
        assert pens[wire_id].stroke == GROUND_STROKE
        assert pens[wire_id].outline == ground_outline


@pytest.mark.parametrize(
    ("raw_voltage", "expected_volts"),
    [
        (208, 208.0),
        ("208", 208.0),
        ("208 V", 208.0),
        ("208VAC", 208.0),
        ("208 V AC", 208.0),
        ("240V 3Ph", 240.0),
        ("240 V 3-phase", 240.0),
        ("230 VAC", 230.0),
        ("230 volts", 230.0),
        ("60 Hz, 230 VAC", 230.0),
        ("50/60 Hz, 208 VAC", 208.0),
        ("230 VAC, 50/60Hz 1Ph", 230.0),
        ("24VDC", 24.0),
        ("24 VAC/DC", 24.0),
        ("220-240 VAC", 240.0),
        ("208Y/120V", 208.0),
        ("208Y/120 V 3-phase 60Hz", 208.0),
    ],
)
def test_nema_low_voltage_formats_select_low_palette_and_wire_strokes(
    raw_voltage: object,
    expected_volts: float,
) -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("M1").properties["voltage"] = raw_voltage

    assert _infer_voltage(session.project, power) == expected_volts
    chosen = palette_for(session.project, power)
    assert chosen is not None
    assert chosen[0] == "nema_low"
    _assert_phase_strokes(session, power, NEMA_LOW_STROKES)
    assert power.component("M1").properties["voltage"] == raw_voltage


@pytest.mark.parametrize(
    ("raw_voltage", "expected_volts"),
    [
        (480, 480.0),
        ("480.5", 480.5),
        ("460 V", 460.0),
        ("480 V", 480.0),
        ("480VAC", 480.0),
        ("480 V 3-phase 50/60 Hz", 480.0),
        ("440-480 VAC", 480.0),
        ("480Y/277V", 480.0),
        ("480Y/277 V", 480.0),
    ],
)
def test_nema_high_voltage_formats_select_high_palette_and_wire_strokes(
    raw_voltage: object,
    expected_volts: float,
) -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("M1").properties["voltage"] = raw_voltage

    assert _infer_voltage(session.project, power) == expected_volts
    chosen = palette_for(session.project, power)
    assert chosen is not None
    assert chosen[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)


def test_unit_qualified_high_voltage_motor_beats_numeric_low_voltage_control_device() -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("G1").properties["voltage"] = 24
    power.component("M1").properties["voltage"] = "480 V"

    assert _infer_voltage(session.project, power) == 480.0
    chosen = palette_for(session.project, power)
    assert chosen is not None
    assert chosen[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)

    power.component("M1").properties["voltage"] = "480Y/277V"
    assert _infer_voltage(session.project, power) == 480.0
    chosen_wye = palette_for(session.project, power)
    assert chosen_wye is not None
    assert chosen_wye[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)


def test_range_voltage_uses_upper_bound() -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("M1").properties["voltage"] = "220-240 VAC"

    assert _infer_voltage(session.project, power) == 240.0
    assert palette_for(session.project, power)[0] == "nema_low"

    session.set_phase_colors(nema_high_voltage=235)
    assert palette_for(session.project, power)[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)


@pytest.mark.parametrize(
    "raw_voltage",
    [
        "230/460V",
        "230/460 VAC",
        "208-230/460V",
        "230V/460V",
        "480/240V",
        "60 Hz",
        "50/60 Hz",
        "120 VA",
        "208Y/120VA",
        "10 A",
        "4.16 kV",
        "240-220 VAC",
        "-208 V",
        "-24VDC",
        "TBD",
        "nan",
        "inf",
        "-inf",
        float("nan"),
        float("inf"),
    ],
)
def test_unrecognized_values_keep_fallback_and_do_not_override_known_voltage(
    raw_voltage: object,
) -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("M1").properties["voltage"] = raw_voltage

    assert _infer_voltage(session.project, power) == 480.0
    chosen = palette_for(session.project, power)
    assert chosen is not None
    assert chosen[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)

    # With a recognized 24 V device present, unrecognized text must be ignored
    # rather than returning a bogus parsed value or nonfinite float.
    power.component("G1").properties["voltage"] = 24
    assert _infer_voltage(session.project, power) == 24.0
    chosen_low = palette_for(session.project, power)
    assert chosen_low is not None
    assert chosen_low[0] == "nema_low"
    _assert_phase_strokes(session, power, NEMA_LOW_STROKES)


def test_explicit_system_voltage_takes_precedence_over_component_voltage() -> None:
    session, power = _open_dol_project(standard="NEMA/ANSI")
    power.component("M1").properties["voltage"] = "480 V"
    session.set_phase_colors(system_voltage=208)

    assert _infer_voltage(session.project, power) == 208.0
    assert palette_for(session.project, power)[0] == "nema_low"
    _assert_phase_strokes(session, power, NEMA_LOW_STROKES)

    power.component("M1").properties["voltage"] = "208 V"
    assert _infer_voltage(session.project, power) == 208.0
    assert palette_for(session.project, power)[0] == "nema_low"

    session.set_phase_colors(system_voltage=480)
    assert _infer_voltage(session.project, power) == 480.0
    assert palette_for(session.project, power)[0] == "nema_high"
    _assert_phase_strokes(session, power, NEMA_HIGH_STROKES)


def test_iec_palette_neutral_ground_and_disabled_phase_colors_unchanged() -> None:
    iec_session, iec_power = _open_dol_project(standard="IEC")
    for raw in ("208 V", "480 V", "230/460V"):
        iec_power.component("M1").properties["voltage"] = raw
        chosen = palette_for(iec_session.project, iec_power)
        assert chosen is not None
        assert chosen[0] == "iec"
        _assert_phase_strokes(iec_session, iec_power, IEC_STROKES, ground_outline="#a68400")

    nema_session, nema_power = _open_dol_project(standard="NEMA/ANSI")
    nema_power.component("M1").properties["voltage"] = "208 V"
    nema_session.set_phase_colors(enabled=False)
    assert palette_for(nema_session.project, nema_power) is None
    assert wire_phase_pens(nema_session.project, nema_power, nema_session.catalog) == {}

    neutral_session = Session.create("NEMA Neutral Check")
    neutral_session.set_title_block(standard="NEMA/ANSI")
    neutral_session.place("nema.contactors.coil", ref="M1", x=40, y=40)
    neutral_session.place("nema.contactors.coil", ref="M2", x=110, y=40)
    sheet = neutral_session.sheet()
    sheet.component("M1").properties["voltage"] = "208 V"
    neutral_wire = neutral_session.wire("M1.A1", "M2.A2", net="N")
    ground_wire = neutral_session.wire("M1.A2", "M2.A1", net="PE")
    pens = wire_phase_pens(neutral_session.project, sheet, neutral_session.catalog)
    assert pens[neutral_wire.id].stroke == NEMA_NEUTRAL_STROKE
    assert pens[ground_wire.id].stroke == GROUND_STROKE
    assert pens[ground_wire.id].outline is None
