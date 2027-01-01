"""Motor sizing dock: the arithmetic for one branch, from the sheet or from typed values."""

from __future__ import annotations

import math
import re
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from panelcad.core.motor_sizing import parse_hp, size_motor_circuit
from panelcad.core.sizing_checks import _parse_motor_voltage

_HORIZ_WS = r"[ \t\u00a0]"
_UNSIGNED_NUM = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_KW_RE = re.compile(rf"^({_UNSIGNED_NUM}){_HORIZ_WS}*(kW|W)$", re.IGNORECASE)
_AMPS_RE = re.compile(rf"^({_UNSIGNED_NUM}){_HORIZ_WS}*(mA|ma|[Aa]|(?i:amps?))$")
_KILOAMPS_RE = re.compile(rf"^({_UNSIGNED_NUM}){_HORIZ_WS}*kA$", re.IGNORECASE)
_PHASE_ONE_RE = re.compile(
    rf"^(?:1(?:(?:{_HORIZ_WS}*[-\u2013]{_HORIZ_WS}*|{_HORIZ_WS}*)(?:ph\.?|phase))?"
    rf"|single(?:{_HORIZ_WS}*[-\u2013]{_HORIZ_WS}*|{_HORIZ_WS}+)phase)$",
    re.IGNORECASE,
)
_PHASE_THREE_RE = re.compile(
    rf"^(?:3(?:(?:{_HORIZ_WS}*[-\u2013]{_HORIZ_WS}*|{_HORIZ_WS}*)(?:ph\.?|phase))?"
    rf"|three(?:{_HORIZ_WS}*[-\u2013]{_HORIZ_WS}*|{_HORIZ_WS}+)phase)$",
    re.IGNORECASE,
)


class SizingPanel(QWidget):
    """Shows NEC 430 / UL 508A steps. The Size button does not write the project."""

    def __init__(self) -> None:
        super().__init__()
        self.hp = QLineEdit()
        self.hp.setPlaceholderText("5")
        self.kw = QLineEdit()
        self.kw.setPlaceholderText("optional")
        self.volts = QLineEdit()
        self.volts.setPlaceholderText("460")
        self.phases = QComboBox()
        self.phases.addItem("3-phase", 3)
        self.phases.addItem("1-phase", 1)
        self.phases.setPlaceholderText("Select phase")
        self.phases.setCurrentIndex(0)
        self._phase_error: str | None = None
        self.phases.currentIndexChanged.connect(self._on_phase_changed)
        self.nameplate = QLineEdit()
        self.nameplate.setPlaceholderText("nameplate FLA, optional")
        self.device = QComboBox()
        for label, key in (
            ("Inverse-time breaker", "inverse_time_breaker"),
            ("Dual-element fuse", "dual_element_fuse"),
            ("Nontime-delay fuse", "nontime_delay_fuse"),
            ("Instantaneous trip", "instantaneous_trip"),
        ):
            self.device.addItem(label, key)
        self.wire_table = QComboBox()
        self.wire_table.addItem("Automatic — UL 508A 29.6, not verified", "auto")
        self.wire_table.addItem("Terminations marked 75°C", "marked-75")
        self.wire_table.addItem("Terminations marked 60°C", "marked-60")
        self.standard = QComboBox()
        self.standard.addItem("NEMA/ANSI", "NEMA/ANSI")
        self.standard.addItem("IEC", "IEC")

        form = QFormLayout()
        form.addRow("hp", self.hp)
        form.addRow("kW", self.kw)
        form.addRow("Volts", self.volts)
        form.addRow("Phases", self.phases)
        form.addRow("Nameplate A", self.nameplate)
        form.addRow("Branch device", self.device)
        form.addRow("Terminations", self.wire_table)
        form.addRow("Standard", self.standard)

        button = QPushButton("Size")
        button.clicked.connect(self.calculate)
        row = QHBoxLayout()
        row.addWidget(button)
        row.addStretch(1)

        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setPlaceholderText("Motor circuit sizing")
        self.report.setMinimumHeight(80)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(row)
        layout.addWidget(self.report, 1)
        # The form's natural hint is about 500 px. Ignored lets this share the
        # BOM tab height instead of pushing the schematic canvas down.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.setMinimumHeight(100)

    def _on_phase_changed(self, index: int) -> None:
        if index >= 0 and self.phases.itemData(index) in (1, 3):
            self._phase_error = None

    def _fail(self, message: str) -> dict[str, Any]:
        self.report.setPlainText(message)
        return {"ok": False, "error": message, "steps": [message], "report": message}

    def calculate(self) -> dict[str, Any]:
        if self._phase_error:
            return self._fail(self._phase_error)
        phase_data = self.phases.currentData()
        if phase_data not in (1, 3):
            return self._fail("Invalid Phases selection: choose 1-phase or 3-phase.")
        try:
            hp = _parse_hp_field(self.hp.text())
            kw = _parse_kw(self.kw.text())
            volts = _parse_volts(self.volts.text())
            fla = _parse_nameplate_amps(self.nameplate.text())
            result = size_motor_circuit(
                hp=hp,
                kw=kw,
                volts=volts,
                phases=int(phase_data),
                fla=fla,
                standard=str(self.standard.currentData() or "NEMA/ANSI"),
                device=str(self.device.currentData() or "inverse_time_breaker"),
                wire_table=str(self.wire_table.currentData() or "auto"),
            )
        except (ValueError, TypeError, OverflowError) as exc:
            return self._fail(str(exc))
        self.report.setPlainText(str(result.get("report") or result.get("error") or ""))
        return result

    def load_project(self, session: Any) -> None:
        """Fill the form from the first schematic motor and show its stored sizing."""

        motor = _first_motor(session)
        if motor is None:
            return
        props = motor.properties
        self._set(self.hp, props.get("hp"))
        self._set(self.kw, props.get("kW"))
        self._set(self.volts, props.get("voltage"))
        self._set(self.nameplate, props.get("nameplate_fla"))
        had_phase_error = self._phase_error is not None
        try:
            phases = _parse_phases(props.get("phases"))
        except ValueError as exc:
            self._phase_error = str(exc)
            self.phases.setCurrentIndex(-1)
        else:
            self._phase_error = None
            index = self.phases.findData(phases)
            if index >= 0:
                self.phases.setCurrentIndex(index)
        rule = str(props.get("termination_rule") or "")
        if "marked 75" in rule:
            term_key = "marked-75"
        elif "marked 60" in rule:
            term_key = "marked-60"
        else:
            term_key = "auto"
        term_index = self.wire_table.findData(term_key)
        if term_index >= 0:
            self.wire_table.setCurrentIndex(term_index)
        code = str(props.get("sizing_code") or "")
        std_index = self.standard.findData("IEC" if code == "IEC" else "NEMA/ANSI")
        if std_index >= 0:
            self.standard.setCurrentIndex(std_index)
        if self._phase_error is not None:
            self.report.setPlainText(self._phase_error)
            return
        summary = str(props.get("sizing_summary") or "").strip()
        if summary:
            self.report.setPlainText(summary)
        elif had_phase_error:
            self.report.clear()

    def _set(self, box: QLineEdit, value: Any) -> None:
        if value in (None, ""):
            box.clear()
            return
        box.setText(str(value))


def _blank_float(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    return float(raw)


def _try_plain_float(raw: str, *, field: str) -> float | None:
    try:
        value = _blank_float(raw)
    except ValueError:
        return None
    if value is not None and not math.isfinite(value):
        raise ValueError(f"Invalid {field} value {raw!r}: must be a finite number.")
    return value


def _parse_hp_field(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        value = parse_hp(raw)
    except ValueError as exc:
        if "zero denominator" in str(exc):
            raise ValueError(f"Invalid hp value {raw!r}: zero denominator.") from exc
        raise ValueError(
            f"Invalid hp value {raw!r}: enter a horsepower such as 5, 7.5, 3/4, or 7-1/2 HP."
        ) from exc
    if value is None or not math.isfinite(value):
        raise ValueError(f"Invalid hp value {raw!r}: must be a finite number.")
    return value


def _parse_volts(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    volts = _parse_motor_voltage(raw)
    if volts is not None and math.isfinite(volts):
        return volts
    _try_plain_float(raw, field="Volts")
    raise ValueError(
        f"Invalid Volts value {raw!r}: enter one AC voltage in volts "
        "(a single value such as 460 or 480 V)."
    )


def _parse_kw(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    plain = _try_plain_float(raw, field="kW")
    if plain is not None:
        return plain
    match = _KW_RE.fullmatch(raw)
    if match is None:
        raise ValueError(
            f"Invalid kW value {raw!r}: enter a number in kW (for example 5.5, 5.5 kW, or 5500 W)."
        )
    value = float(match.group(1))
    if match.group(2).lower() == "w":
        value /= 1000.0
    if not math.isfinite(value):
        raise ValueError(f"Invalid kW value {raw!r}: must be a finite number.")
    return value


def _parse_nameplate_amps(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    plain = _try_plain_float(raw, field="Nameplate A")
    if plain is not None:
        return plain
    if _KILOAMPS_RE.fullmatch(raw) is not None:
        raise ValueError(
            f"Invalid Nameplate A value {raw!r}: kA is not accepted; "
            "enter motor current in A or mA."
        )
    match = _AMPS_RE.fullmatch(raw)
    if match is None:
        raise ValueError(
            f"Invalid Nameplate A value {raw!r}: enter a current in A or mA "
            "(for example 10.5, 10.5 A, or 500 mA)."
        )
    value = float(match.group(1))
    if match.group(2) in {"mA", "ma"}:
        value /= 1000.0
    if not math.isfinite(value):
        raise ValueError(f"Invalid Nameplate A value {raw!r}: must be a finite number.")
    return value


def _parse_phases(value: Any) -> int:
    if value is None:
        return 3
    if isinstance(value, bool):
        raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
    if isinstance(value, int):
        if value in (1, 3):
            return value
        raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
    if isinstance(value, float):
        if math.isfinite(value) and value in (1.0, 3.0):
            return int(value)
        raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
    if not isinstance(value, str):
        raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
    raw = value.strip()
    if not raw:
        return 3
    if _PHASE_ONE_RE.fullmatch(raw):
        return 1
    if _PHASE_THREE_RE.fullmatch(raw):
        return 3
    raise ValueError(f"Invalid Phases value {raw!r}: choose 1-phase or 3-phase.")


def _first_motor(session: Any) -> Any | None:
    for sheet in session.project.sheets:
        if sheet.kind in {"panel_layout", "door_layout", "terminal"}:
            continue
        for comp in sheet.components:
            role = str(comp.properties.get("role") or "")
            if role == "motor" or "motor" in str(comp.library_id or "").lower():
                if role == "motor" or "loads.motor" in str(comp.library_id or "").lower():
                    return comp
    return None
