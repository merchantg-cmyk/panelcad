"""Regression tests for fractional and unit-qualified fields in the Motor Sizing dock."""

from __future__ import annotations

import copy
import sys
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from panelcad.examples.dol import build_dol
from panelcad.gui import sizing_panel as sizing_panel_mod
from panelcad.gui.sizing_panel import SizingPanel


@pytest.fixture
def qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(qt_app: QApplication):
    widget = SizingPanel()
    widget.show()
    qt_app.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


def _size_button(panel: SizingPanel) -> QPushButton:
    buttons = [btn for btn in panel.findChildren(QPushButton) if btn.text() == "Size"]
    assert len(buttons) == 1
    return buttons[0]


def _click_size(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, list[BaseException]]:
    caught: list[BaseException] = []

    def _capture_hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        _exc_tb: Any,
    ) -> None:
        caught.append(exc_value)

    monkeypatch.setattr(sys, "excepthook", _capture_hook)
    button = _size_button(panel)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    qt_app.processEvents()
    return panel.report.toPlainText(), caught


def _dol_with_motor_props(**props: Any):
    session = build_dol()
    motor = session.sheet("power").component("M1")
    for key in (
        "hp",
        "kW",
        "voltage",
        "phases",
        "nameplate_fla",
        "sizing_code",
        "sizing_summary",
        "termination_rule",
    ):
        motor.properties.pop(key, None)
    session.set_component_properties("M1", props, sheet_id="power")
    return session, motor


def _seed_valid_report(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    session, _motor = _dol_with_motor_props(hp=7.5, voltage=480, phases=3)
    panel.load_project(session)
    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" in report
    return report


@pytest.mark.parametrize(
    ("raw_hp", "numeric_hp"),
    [
        ("7-1/2 HP", 7.5),
        ("1-1/2 HP", 1.5),
        ("3/4", 0.75),
        ("7\u00bd HP", 7.5),
        ("5 HP", 5),
    ],
)
def test_fractional_and_unit_hp_button_click_matches_numeric(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    raw_hp: str,
    numeric_hp: float,
) -> None:
    numeric_session, _ = _dol_with_motor_props(hp=numeric_hp, voltage=480, phases=3)
    panel.load_project(numeric_session)
    expected_report, caught_num = _click_size(panel, qt_app, monkeypatch)
    assert caught_num == []
    assert "Full-load current" in expected_report

    unit_session, motor = _dol_with_motor_props(hp=raw_hp, voltage=480, phases=3)
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(unit_session)
    assert panel.hp.text() == raw_hp

    actual_report, caught_unit = _click_size(panel, qt_app, monkeypatch)
    assert caught_unit == []
    assert actual_report == expected_report
    if numeric_hp == 7.5:
        assert "Full-load current 11 A" in actual_report
    assert panel.hp.text() == raw_hp
    assert motor.properties == before_props


@pytest.mark.parametrize(
    ("raw_volts", "numeric_volts"),
    [
        ("480 V", 480),
        ("480 V 3Ph", 480),
        ("480 VAC", 480),
        ("480V 3-phase 60Hz", 480),
        ("230 V", 230),
    ],
)
def test_unit_qualified_voltage_matches_numeric(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    raw_volts: str,
    numeric_volts: int,
) -> None:
    numeric_session, _ = _dol_with_motor_props(hp=7.5, voltage=numeric_volts, phases=3)
    panel.load_project(numeric_session)
    expected_report, caught_num = _click_size(panel, qt_app, monkeypatch)
    assert caught_num == []

    unit_session, motor = _dol_with_motor_props(hp=7.5, voltage=raw_volts, phases=3)
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(unit_session)
    assert panel.volts.text() == raw_volts

    actual_report, caught_unit = _click_size(panel, qt_app, monkeypatch)
    assert caught_unit == []
    assert actual_report == expected_report
    if numeric_volts == 480:
        assert "Full-load current 11 A" in actual_report
    assert panel.volts.text() == raw_volts
    assert motor.properties == before_props


@pytest.mark.parametrize(
    ("raw_fla", "numeric_fla"),
    [
        ("10.5 A", 10.5),
        ("10.5A", 10.5),
        ("10.5 amps", 10.5),
        ("10500 mA", 10.5),
        ("500 mA", 0.5),
    ],
)
def test_nameplate_amps_and_milliamps_match_numeric(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    raw_fla: str,
    numeric_fla: float,
) -> None:
    numeric_session, _ = _dol_with_motor_props(
        hp=7.5,
        voltage=480,
        phases=3,
        nameplate_fla=numeric_fla,
    )
    panel.load_project(numeric_session)
    expected_report, caught_num = _click_size(panel, qt_app, monkeypatch)
    assert caught_num == []

    unit_session, motor = _dol_with_motor_props(
        hp=7.5,
        voltage=480,
        phases=3,
        nameplate_fla=raw_fla,
    )
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(unit_session)
    assert panel.nameplate.text() == raw_fla

    actual_report, caught_unit = _click_size(panel, qt_app, monkeypatch)
    assert caught_unit == []
    assert actual_report == expected_report
    assert panel.nameplate.text() == raw_fla
    assert motor.properties == before_props


@pytest.mark.parametrize(
    ("raw_kw", "numeric_kw", "standard", "volts", "fla"),
    [
        ("5.5 kW", 5.5, "IEC", "400 V", "10.5 A"),
        ("5.5 kW", 5.5, "IEC", "400 V 3Ph", "10.5 A"),
        ("5.5kw", 5.5, "IEC", "400 V", "10.5 A"),
        ("5500 W", 5.5, "IEC", "400 V", "10.5 A"),
        ("5.5 kW", 5.5, "NEMA/ANSI", "480 V", ""),
        ("3.73 kW", 3.73, "NEMA/ANSI", "480 V", ""),
        ("3730 W", 3.73, "NEMA/ANSI", "480 V", ""),
    ],
)
def test_kw_units_and_kw_only_motor_match_numeric(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    raw_kw: str,
    numeric_kw: float,
    standard: str,
    volts: str,
    fla: str,
) -> None:
    numeric_volts = 400 if standard == "IEC" else 480
    numeric_fla = 10.5 if fla else ""
    code = "IEC" if standard == "IEC" else "NEC"

    numeric_session, _ = _dol_with_motor_props(
        kW=numeric_kw,
        voltage=numeric_volts,
        phases=3,
        nameplate_fla=numeric_fla,
        sizing_code=code,
    )
    panel.load_project(numeric_session)
    assert panel.hp.text() == ""
    expected_report, caught_num = _click_size(panel, qt_app, monkeypatch)
    assert caught_num == []

    unit_session, motor = _dol_with_motor_props(
        kW=raw_kw,
        voltage=volts,
        phases=3,
        nameplate_fla=fla,
        sizing_code=code,
    )
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(unit_session)
    assert panel.hp.text() == ""
    assert panel.kw.text() == raw_kw

    actual_report, caught_unit = _click_size(panel, qt_app, monkeypatch)
    assert caught_unit == []
    assert actual_report == expected_report
    if standard == "IEC":
        assert "5.5 kW" in actual_report
        assert "10.5 A" in actual_report
    elif numeric_kw == 3.73:
        assert "Full-load current 7.6 A" in actual_report
    assert panel.kw.text() == raw_kw
    assert motor.properties == before_props


def test_plain_numeric_leading_decimal_and_negative_preserved(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel.hp.setText("0.5")
    panel.kw.setText("0.75")
    panel.volts.setText("480")
    panel.nameplate.setText("0.9")
    expected_report, caught_std = _click_size(panel, qt_app, monkeypatch)
    assert caught_std == []

    panel.hp.setText(".5")
    panel.kw.setText(".75")
    panel.volts.setText("480")
    panel.nameplate.setText(".9")
    leading_report, caught_lead = _click_size(panel, qt_app, monkeypatch)
    assert caught_lead == []
    assert leading_report == expected_report

    panel.hp.setText("-5")
    panel.kw.setText("")
    panel.volts.setText("480")
    panel.nameplate.setText("")
    neg_report, caught_neg = _click_size(panel, qt_app, monkeypatch)
    assert caught_neg == []
    assert "no published cell" in neg_report

    panel.standard.setCurrentIndex(panel.standard.findData("IEC"))
    panel.hp.setText("")
    panel.kw.setText("-5.5")
    panel.volts.setText("400")
    panel.nameplate.setText("-10.5")
    iec_neg_report, caught_iec = _click_size(panel, qt_app, monkeypatch)
    assert caught_iec == []
    assert "-5.5 kW" in iec_neg_report
    assert "-10.5 A" in iec_neg_report


@pytest.mark.parametrize(
    ("stored_phases", "expected_phases"),
    [
        (3, 3),
        ("3", 3),
        (" 3 ", 3),
        ("3Ph", 3),
        (" 3ph ", 3),
        ("3-phase", 3),
        ("3-Phase", 3),
        ("three phase", 3),
        (" THREE PHASE ", 3),
        (1, 1),
        ("1", 1),
        (" 1 ", 1),
        ("1Ph", 1),
        (" 1PH ", 1),
        ("1-phase", 1),
        ("1-Phase", 1),
        ("single phase", 1),
        (" Single Phase ", 1),
    ],
)
def test_load_project_parses_phase_variants(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    stored_phases: Any,
    expected_phases: int,
) -> None:
    # Start on the opposite phase so we verify load_project actively selects it.
    opposite = 1 if expected_phases == 3 else 3
    panel.phases.setCurrentIndex(panel.phases.findData(opposite))
    assert panel.phases.currentData() == opposite

    volts = 480 if expected_phases == 3 else 230
    session, motor = _dol_with_motor_props(hp="5 HP", voltage=f"{volts} V", phases=stored_phases)
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(session)

    assert panel.phases.currentData() == expected_phases
    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    if expected_phases == 1:
        assert "single-phase" in report
        assert "Full-load current 28 A" in report
    else:
        assert "3-phase" in report
        assert "Full-load current 7.6 A" in report
    assert motor.properties == before_props


@pytest.mark.parametrize("bad_phases", ["2Ph", "two phase", "TBD", 0, 2, True])
def test_unrecognized_stored_phases_requires_explicit_selection(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    bad_phases: Any,
) -> None:
    # First load and size a valid 1-phase motor.
    first_session, _ = _dol_with_motor_props(hp=5, voltage=230, phases=1)
    panel.load_project(first_session)
    first_report, caught_first = _click_size(panel, qt_app, monkeypatch)
    assert caught_first == []
    assert "single-phase" in first_report
    assert "Full-load current 28 A" in first_report

    # Now load a motor with unrecognized phases.
    bad_session, motor = _dol_with_motor_props(
        hp="7-1/2 HP",
        voltage="480 V",
        phases=bad_phases,
        sizing_summary="stale summary that must not hide the phase error",
    )
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(bad_session)

    assert panel.phases.currentIndex() == -1
    assert panel.phases.currentData() is None
    loaded_msg = panel.report.toPlainText()
    assert "phase" in loaded_msg.lower()
    assert "stale summary" not in loaded_msg
    assert "Full-load current 28 A" not in loaded_msg

    # Clicking Size without picking a phase must not silently use 1-phase or 3-phase.
    clicked_msg, caught_bad = _click_size(panel, qt_app, monkeypatch)
    assert caught_bad == []
    assert "phase" in clicked_msg.lower()
    assert "Full-load current" not in clicked_msg

    direct = panel.calculate()
    assert direct["ok"] is False
    assert "phase" in str(direct.get("error") or "").lower()

    # Selecting 1-phase (even though previous motor was 1-phase) clears the block.
    panel.volts.setText("230 V")
    panel.phases.setCurrentIndex(panel.phases.findData(1))
    one_ph_report, caught_1ph = _click_size(panel, qt_app, monkeypatch)
    assert caught_1ph == []
    assert "single-phase" in one_ph_report
    assert "Full-load current 40 A" in one_ph_report

    # Re-load the bad phase motor, then select 3-phase and proceed.
    panel.load_project(bad_session)
    assert panel.phases.currentIndex() == -1
    panel.phases.setCurrentIndex(panel.phases.findData(3))
    three_ph_report, caught_3ph = _click_size(panel, qt_app, monkeypatch)
    assert caught_3ph == []
    assert "3-phase" in three_ph_report
    assert "Full-load current 11 A" in three_ph_report
    assert motor.properties == before_props

    # Loading a valid motor with no stored summary clears the phase error state.
    panel.load_project(bad_session)
    assert panel.phases.currentIndex() == -1
    valid_session, _ = _dol_with_motor_props(hp="7-1/2 HP", voltage="480 V", phases="3Ph")
    panel.load_project(valid_session)
    assert panel.phases.currentData() == 3
    assert panel.report.toPlainText() == ""
    cleared_report, caught_cleared = _click_size(panel, qt_app, monkeypatch)
    assert caught_cleared == []
    assert "Full-load current 11 A" in cleared_report


@pytest.mark.parametrize("bad_hp", ["1/0", "1-1/0 HP", "TBD", "5 HP extra", "HP"])
@pytest.mark.parametrize("via", ["loaded", "typed"])
def test_invalid_hp_replaces_previous_report_without_raising(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    bad_hp: str,
    via: str,
) -> None:
    _seed_valid_report(panel, qt_app, monkeypatch)

    motor = None
    before_props = None
    if via == "loaded":
        session, motor = _dol_with_motor_props(hp=bad_hp, voltage="480 V", phases=3)
        before_props = copy.deepcopy(motor.properties)
        panel.load_project(session)
    else:
        panel.hp.setText(bad_hp)

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" not in report
    assert "hp" in report.lower()
    assert bad_hp in report
    assert panel.hp.text() == bad_hp

    result = panel.calculate()
    assert result["ok"] is False
    assert "hp" in str(result.get("error") or "").lower()
    if motor is not None:
        assert motor.properties == before_props


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_field_word"),
    [
        ("kw", "500 mW", "kw"),
        ("kw", "5 MW", "kw"),
        ("kw", "5.5 kW extra", "kw"),
        ("kw", "5 kVA", "kw"),
        ("kw", "TBD", "kw"),
        ("volts", "24 VDC", "volts"),
        ("volts", "208-230 V", "volts"),
        ("volts", "480Y/277V", "volts"),
        ("volts", "0.48 kV", "volts"),
        ("volts", "480 V extra", "volts"),
        ("volts", "TBD", "volts"),
        ("nameplate", "10 kA", "nameplate"),
        ("nameplate", "500 MA", "nameplate"),
        ("nameplate", "10.5 A extra", "nameplate"),
        ("nameplate", "10.5 V", "nameplate"),
        ("nameplate", "TBD", "nameplate"),
    ],
)
def test_invalid_kw_volts_and_nameplate_replaces_report_without_raising(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    bad_value: str,
    expected_field_word: str,
) -> None:
    _seed_valid_report(panel, qt_app, monkeypatch)

    line_edit = getattr(panel, field)
    line_edit.setText(bad_value)

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" not in report
    assert expected_field_word in report.lower()
    assert bad_value in report
    if bad_value == "10 kA":
        assert "ka" in report.lower()
    assert line_edit.text() == bad_value

    result = panel.calculate()
    assert result["ok"] is False
    assert expected_field_word in str(result.get("error") or "").lower()


@pytest.mark.parametrize("dual_volts", ["230/460 V", "230/460V"])
@pytest.mark.parametrize("standard", ["NEMA/ANSI", "IEC"])
def test_dual_voltage_shows_error_asking_for_one_voltage(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    dual_volts: str,
    standard: str,
) -> None:
    _seed_valid_report(panel, qt_app, monkeypatch)

    code = "IEC" if standard == "IEC" else "NEC"
    session, motor = _dol_with_motor_props(
        hp="7-1/2 HP",
        kW="5.5 kW" if standard == "IEC" else "",
        voltage=dual_volts,
        phases="3Ph",
        nameplate_fla="10.5 A" if standard == "IEC" else "",
        sizing_code=code,
    )
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(session)

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" not in report
    lower = report.lower()
    assert "volts" in lower
    assert dual_volts in report
    assert "one" in lower or "single" in lower
    assert panel.volts.text() == dual_volts
    assert motor.properties == before_props

    result = panel.calculate()
    assert result["ok"] is False
    assert "volts" in str(result.get("error") or "").lower()


@pytest.mark.parametrize(
    ("field", "nonfinite_value", "expected_field_word"),
    [
        ("hp", "nan", "hp"),
        ("hp", "inf", "hp"),
        ("hp", "-inf", "hp"),
        ("hp", "nan HP", "hp"),
        ("hp", "inf HP", "hp"),
        ("hp", "1e309", "hp"),
        ("kw", "nan", "kw"),
        ("kw", "inf", "kw"),
        ("kw", "-inf", "kw"),
        ("kw", "1e309", "kw"),
        ("volts", "nan", "volts"),
        ("volts", "inf", "volts"),
        ("volts", "-inf", "volts"),
        ("volts", "1e309", "volts"),
        ("nameplate", "nan", "nameplate"),
        ("nameplate", "inf", "nameplate"),
        ("nameplate", "-inf", "nameplate"),
        ("nameplate", "1e309", "nameplate"),
    ],
)
def test_nonfinite_values_rejected_with_field_message(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    nonfinite_value: str,
    expected_field_word: str,
) -> None:
    _seed_valid_report(panel, qt_app, monkeypatch)

    line_edit = getattr(panel, field)
    line_edit.setText(nonfinite_value)

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" not in report
    assert expected_field_word in report.lower()
    assert "finite" in report.lower()
    assert line_edit.text() == nonfinite_value

    result = panel.calculate()
    assert result["ok"] is False
    assert expected_field_word in str(result.get("error") or "").lower()


def test_blank_optional_fields_still_size_in_nema_and_iec(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # NEMA 3-phase with blank kW and blank nameplate.
    panel.standard.setCurrentIndex(panel.standard.findData("NEMA/ANSI"))
    panel.hp.setText("7-1/2 HP")
    panel.kw.setText("")
    panel.volts.setText("480 V")
    panel.phases.setCurrentIndex(panel.phases.findData(3))
    panel.nameplate.setText("")
    nema_3ph, caught_3 = _click_size(panel, qt_app, monkeypatch)
    assert caught_3 == []
    assert "Full-load current 11 A" in nema_3ph

    # NEMA single-phase with blank kW and blank nameplate.
    panel.hp.setText("1-1/2 HP")
    panel.kw.setText("   ")
    panel.volts.setText("230 V")
    panel.phases.setCurrentIndex(panel.phases.findData(1))
    panel.nameplate.setText("   ")
    nema_1ph, caught_1 = _click_size(panel, qt_app, monkeypatch)
    assert caught_1 == []
    assert "single-phase" in nema_1ph
    assert "Full-load current 10 A" in nema_1ph

    # IEC kW-only with blank hp and blank volts.
    panel.standard.setCurrentIndex(panel.standard.findData("IEC"))
    panel.hp.setText("")
    panel.kw.setText("5.5 kW")
    panel.volts.setText("")
    panel.phases.setCurrentIndex(panel.phases.findData(3))
    panel.nameplate.setText("10.5 A")
    iec_report, caught_iec = _click_size(panel, qt_app, monkeypatch)
    assert caught_iec == []
    assert "IEC motor: 5.5 kW, 3-phase." in iec_report
    assert "Design current 10.5 A" in iec_report
    assert panel.calculate()["ok"] is True


def test_size_motor_circuit_value_error_is_caught_by_button_callback(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_valid_report(panel, qt_app, monkeypatch)

    def _boom(**_kwargs: Any) -> dict[str, Any]:
        raise ValueError("simulated motor sizing failure")

    monkeypatch.setattr(sizing_panel_mod, "size_motor_circuit", _boom)

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert report == "simulated motor sizing failure"
    result = panel.calculate()
    assert result["ok"] is False
    assert result["error"] == "simulated motor sizing failure"


def test_size_button_leaves_project_and_displayed_text_unchanged(
    panel: SizingPanel,
    qt_app: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, motor = _dol_with_motor_props(
        hp="7-1/2 HP",
        kW="5.5 kW",
        voltage="480 V 3Ph",
        phases="3Ph",
        nameplate_fla="10.5 A",
    )
    before_props = copy.deepcopy(motor.properties)
    panel.load_project(session)

    expected_texts = {
        "hp": "7-1/2 HP",
        "kw": "5.5 kW",
        "volts": "480 V 3Ph",
        "nameplate": "10.5 A",
    }
    for attr, expected in expected_texts.items():
        assert getattr(panel, attr).text() == expected

    report, caught = _click_size(panel, qt_app, monkeypatch)
    assert caught == []
    assert "Full-load current 11 A" in report
    assert "Nameplate 10.5 A" in report

    for attr, expected in expected_texts.items():
        assert getattr(panel, attr).text() == expected
    assert motor.properties == before_props
