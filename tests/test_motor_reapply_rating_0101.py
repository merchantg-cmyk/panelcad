"""Regression tests for reapplying motor sizing to existing motor circuits."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.core import circuit_builder as cb
from panelcad.core.motor_apply import apply_sizing_to_motor
from panelcad.core.motor_sizing import size_motor_circuit
from panelcad.core.pins import rating_captions
from panelcad.render.svg import sheet_to_svg


def _motor_of(session: Session) -> tuple[Any, Any]:
    for sheet in session.project.sheets:
        if sheet.kind != "schematic":
            continue
        for comp in sheet.components:
            if comp.properties.get("role") == "motor":
                return sheet, comp
    raise AssertionError("no schematic motor found")


def _build_dol(
    *,
    hp: float | None = None,
    kw: float | None = None,
    voltage: float | None = None,
    standard: str = "NEMA",
    control: str = "local",
) -> tuple[Session, Any, Any]:
    session = Session.create("Motor Reapply Test")
    cb.build_motor_circuit(
        session,
        kind="dol",
        control=control,
        control_voltage=120,
        place_layout=False,
        hp=hp,
        kw=kw,
        voltage=voltage,
        standard=standard,
    )
    sheet, motor = _motor_of(session)
    return session, sheet, motor


def _apply_via_agent(session: Session, motor_ref: str, **kwargs: Any) -> dict[str, Any]:
    agent = Agent()
    agent.session = session
    msg = {
        "op": "size_motor_circuit",
        "phases": 3,
        "apply": True,
        "ref": motor_ref,
        **kwargs,
    }
    return agent.op_size_motor_circuit(msg)


def _svg_texts(session: Session, sheet: Any) -> list[str]:
    svg = sheet_to_svg(sheet, session.catalog, session.project)
    return [
        re.sub(r"<[^>]+>", "", match).strip()
        for match in re.findall(r"<text[^>]*>(.*?)</text>", svg, re.S)
    ]


def _motor_lead_wires(sheet: Any, motor_id: str) -> list[Any]:
    return [
        wire
        for wire in sheet.wires
        if wire.to.startswith(f"{motor_id}.") or wire.frm.startswith(f"{motor_id}.")
    ]


def _snapshot(session: Session) -> dict[str, Any]:
    return {
        sheet.id: {
            "components": [
                (comp.id, comp.library_id, copy.deepcopy(comp.properties))
                for comp in sheet.components
            ],
            "wires": [
                (wire.id, wire.frm, wire.to, wire.net, wire.gauge, wire.label)
                for wire in sheet.wires
            ],
        }
        for sheet in session.project.sheets
    }


def test_nema_upsize_and_downsize_updates_rating_captions_wires_and_svg() -> None:
    session, sheet, motor = _build_dol(hp=2, standard="NEMA")
    assert motor.properties["hp"] == 2.0
    assert motor.properties["voltage"] == 480
    assert type(motor.properties["voltage"]) is int
    assert rating_captions(motor) == ["2 hp 480 V", "FLA 3.4 A"]
    assert sheet.wires
    assert {wire.gauge for wire in sheet.wires} == {"14 AWG"}
    assert {wire.label for wire in sheet.wires} == {"14 AWG"}

    upsized = _apply_via_agent(session, motor.id, hp=25, volts=480)
    assert upsized["ok"] is True
    assert motor.properties["hp"] == 25.0
    assert "kW" not in motor.properties
    assert motor.properties["voltage"] == 480
    assert type(motor.properties["voltage"]) is int
    assert motor.properties["FLA"] == 34.0
    assert motor.properties["wire_gauge"] == "6 AWG"
    assert rating_captions(motor) == ["25 hp 480 V", "FLA 34 A"]
    assert {wire.gauge for wire in sheet.wires} == {"6 AWG"}
    assert {wire.label for wire in sheet.wires} == {"6 AWG"}

    upsized_svg = _svg_texts(session, sheet)
    assert "25 hp 480 V" in upsized_svg
    assert "FLA 34 A" in upsized_svg
    assert "90 A" in upsized_svg
    assert "34 A" in upsized_svg
    assert "2 hp 480 V" not in upsized_svg
    assert "FLA 3.4 A" not in upsized_svg

    downsized = _apply_via_agent(session, motor.id, hp=3, volts=480)
    assert downsized["ok"] is True
    assert motor.properties["hp"] == 3.0
    assert "kW" not in motor.properties
    assert motor.properties["voltage"] == 480
    assert type(motor.properties["voltage"]) is int
    assert motor.properties["FLA"] == 4.8
    assert motor.properties["wire_gauge"] == "14 AWG"
    assert rating_captions(motor) == ["3 hp 480 V", "FLA 4.8 A"]
    assert {wire.gauge for wire in sheet.wires} == {"14 AWG"}
    assert {wire.label for wire in sheet.wires} == {"14 AWG"}

    downsized_svg = _svg_texts(session, sheet)
    assert "3 hp 480 V" in downsized_svg
    assert "FLA 4.8 A" in downsized_svg
    assert "15 A" in downsized_svg
    assert "4.8 A" in downsized_svg
    assert "25 hp 480 V" not in downsized_svg
    assert "FLA 34 A" not in downsized_svg


def test_voltage_change_updates_voltage_and_clears_stale_voltage_label() -> None:
    session, sheet, motor = _build_dol(hp=5, standard="NEMA")
    motor.properties["voltage_label"] = "460/480"
    assert rating_captions(motor) == ["5 hp 460/480 V", "FLA 7.6 A"]

    same_voltage = _apply_via_agent(session, motor.id, hp=7.5, volts=480)
    assert same_voltage["ok"] is True
    assert motor.properties["hp"] == 7.5
    assert motor.properties["voltage"] == 480
    assert type(motor.properties["voltage"]) is int
    assert motor.properties["voltage_label"] == "460/480"
    assert rating_captions(motor) == ["7.5 hp 460/480 V", "FLA 11 A"]

    changed_voltage = _apply_via_agent(session, motor.id, hp=5, volts=230)
    assert changed_voltage["ok"] is True
    assert motor.properties["hp"] == 5.0
    assert motor.properties["voltage"] == 230
    assert type(motor.properties["voltage"]) is int
    assert "voltage_label" not in motor.properties
    assert motor.properties["FLA"] == 15.2
    assert motor.properties["wire_gauge"] == "12 AWG"
    assert rating_captions(motor) == ["5 hp 230 V", "FLA 15.2 A"]
    assert {wire.gauge for wire in sheet.wires} == {"12 AWG"}
    assert {wire.label for wire in sheet.wires} == {"12 AWG"}

    texts = _svg_texts(session, sheet)
    assert "5 hp 230 V" in texts
    assert "FLA 15.2 A" in texts
    assert "40 A" in texts
    assert "15.2 A" in texts
    assert "5 hp 480 V" not in texts
    assert "7.5 hp 460/480 V" not in texts
    assert not any("460/480" in text for text in texts)


def test_voltage_preserves_existing_representation_and_handles_fractional_volts() -> None:
    session_float, _sheet_f, motor_float = _build_dol(hp=5, voltage=460, standard="NEMA")
    assert motor_float.properties["voltage"] == 460.0
    assert type(motor_float.properties["voltage"]) is float

    _apply_via_agent(session_float, motor_float.id, hp=10, volts=460)
    assert motor_float.properties["voltage"] == 460.0
    assert type(motor_float.properties["voltage"]) is float

    session_str, sheet_s, motor_str = _build_dol(hp=5, standard="NEMA")
    motor_str.properties["voltage"] = "480"
    _apply_via_agent(session_str, motor_str.id, hp=10, volts=480)
    assert motor_str.properties["voltage"] == "480"

    _apply_via_agent(session_str, motor_str.id, hp=5, volts=208.5)
    assert motor_str.properties["voltage"] == 208.5
    assert type(motor_str.properties["voltage"]) is float
    assert rating_captions(motor_str) == ["5 hp 208.5 V", "FLA 16.7 A"]
    assert "5 hp 208.5 V" in _svg_texts(session_str, sheet_s)

    _apply_via_agent(session_str, motor_str.id, hp=5, volts=460)
    assert motor_str.properties["voltage"] == 460
    assert type(motor_str.properties["voltage"]) is int
    assert rating_captions(motor_str) == ["5 hp 460 V", "FLA 7.6 A"]


def test_kw_to_kw_kw_to_hp_and_hp_to_kw_transitions() -> None:
    session, sheet, motor = _build_dol(kw=1.5, standard="NEMA")
    assert motor.properties["kW"] == 1.5
    assert "hp" not in motor.properties
    assert rating_captions(motor) == ["1.5 kW 480 V", "FLA 3.4 A"]

    _apply_via_agent(session, motor.id, kw=7.5, volts=480, allow_nearest_hp=True)
    assert motor.properties["kW"] == 7.5
    assert "hp" not in motor.properties
    assert motor.properties["FLA"] == 14.0
    assert rating_captions(motor) == ["7.5 kW 480 V", "FLA 14 A"]
    assert {wire.gauge for wire in sheet.wires} == {"12 AWG"}
    assert {wire.label for wire in sheet.wires} == {"12 AWG"}
    kw_texts = _svg_texts(session, sheet)
    assert "7.5 kW 480 V" in kw_texts
    assert "1.5 kW 480 V" not in kw_texts

    _apply_via_agent(session, motor.id, hp=5, volts=480)
    assert motor.properties["hp"] == 5.0
    assert "kW" not in motor.properties
    assert motor.properties["FLA"] == 7.6
    assert rating_captions(motor) == ["5 hp 480 V", "FLA 7.6 A"]
    assert {wire.gauge for wire in sheet.wires} == {"14 AWG"}
    assert {wire.label for wire in sheet.wires} == {"14 AWG"}
    hp_texts = _svg_texts(session, sheet)
    assert "5 hp 480 V" in hp_texts
    assert "7.5 kW 480 V" not in hp_texts

    _apply_via_agent(session, motor.id, kw=15, volts=480, allow_nearest_hp=True)
    assert motor.properties["kW"] == 15.0
    assert "hp" not in motor.properties
    assert motor.properties["FLA"] == 27.0
    assert rating_captions(motor) == ["15 kW 480 V", "FLA 27 A"]
    assert {wire.gauge for wire in sheet.wires} == {"8 AWG"}
    assert {wire.label for wire in sheet.wires} == {"8 AWG"}
    back_to_kw_texts = _svg_texts(session, sheet)
    assert "15 kW 480 V" in back_to_kw_texts
    assert "5 hp 480 V" not in back_to_kw_texts


def test_snapped_requested_hp_preserved_and_missing_hp_requested_falls_back() -> None:
    session, sheet, motor = _build_dol(hp=5, standard="NEMA")
    snapped = _apply_via_agent(session, motor.id, hp=2.3, volts=480, allow_nearest_hp=True)
    assert snapped["ok"] is True
    assert snapped["hp"] == 2.0
    assert snapped["hp_requested"] == 2.3
    assert snapped["hp_snapped"] is True
    assert motor.properties["hp"] == 2.3
    assert "kW" not in motor.properties
    assert motor.properties["FLA"] == 3.4
    assert rating_captions(motor) == ["2.3 hp 480 V", "FLA 3.4 A"]

    texts = _svg_texts(session, sheet)
    assert "2.3 hp 480 V" in texts
    assert "FLA 3.4 A" in texts
    assert "5 hp 480 V" not in texts
    assert "2 hp 480 V" not in texts

    motor.properties["kW"] = 7.5
    fallback_sizing = size_motor_circuit(hp=10, volts=480)
    fallback_sizing.pop("hp_requested", None)
    apply_sizing_to_motor(session, motor.id, fallback_sizing)
    assert motor.properties["hp"] == 10.0
    assert "kW" not in motor.properties
    assert rating_captions(motor) == ["10 hp 480 V", "FLA 14 A"]


def test_iec_symbol_circuit_given_nec_sizing_updates_caption_voltage_and_wires() -> None:
    session, sheet, motor = _build_dol(kw=1.5, standard="IEC")
    assert motor.properties["kW"] == 1.5
    assert motor.properties["voltage"] == 400
    assert "FLA" not in motor.properties
    assert rating_captions(motor) == ["1.5 kW 400 V"]

    leads = _motor_lead_wires(sheet, motor.id)
    assert leads
    assert {wire.gauge for wire in leads} == {""}

    applied = _apply_via_agent(session, motor.id, kw=7.5, volts=480, allow_nearest_hp=True)
    assert applied["ok"] is True
    assert motor.properties["kW"] == 7.5
    assert "hp" not in motor.properties
    assert motor.properties["voltage"] == 480
    assert type(motor.properties["voltage"]) is int
    assert motor.properties["FLA"] == 14.0
    assert rating_captions(motor) == ["7.5 kW 480 V", "FLA 14 A"]
    assert {wire.gauge for wire in sheet.wires} == {"12 AWG"}
    assert {wire.label for wire in sheet.wires} == {"12 AWG"}

    texts_first = _svg_texts(session, sheet)
    assert "7.5 kW 480 V" in texts_first
    assert "FLA 14 A" in texts_first
    assert "35 A" in texts_first
    assert "14 A" in texts_first
    assert "1.5 kW 400 V" not in texts_first

    applied_hp = _apply_via_agent(session, motor.id, hp=25, volts=480)
    assert applied_hp["ok"] is True
    assert motor.properties["hp"] == 25.0
    assert "kW" not in motor.properties
    assert rating_captions(motor) == ["25 hp 480 V", "FLA 34 A"]
    assert {wire.gauge for wire in sheet.wires} == {"6 AWG"}
    assert {wire.label for wire in sheet.wires} == {"6 AWG"}

    texts_second = _svg_texts(session, sheet)
    assert "25 hp 480 V" in texts_second
    assert "FLA 34 A" in texts_second
    assert "90 A" in texts_second
    assert "7.5 kW 480 V" not in texts_second
    assert "FLA 14 A" not in texts_second


def test_repeated_application_of_same_sizing_is_idempotent() -> None:
    session, sheet, motor = _build_dol(hp=2, standard="NEMA")
    _apply_via_agent(session, motor.id, hp=25, volts=480)
    first_state = _snapshot(session)
    first_svg = _svg_texts(session, sheet)

    _apply_via_agent(session, motor.id, hp=25, volts=480)
    assert _snapshot(session) == first_state
    assert _svg_texts(session, sheet) == first_svg
    assert type(motor.properties["voltage"]) is int
    assert rating_captions(motor) == ["25 hp 480 V", "FLA 34 A"]


def test_wire_labels_preserve_custom_and_update_generated_blank_and_net_labels() -> None:
    session, power_sheet, motor = _build_dol(hp=2, standard="NEMA", control="local")
    assert len(power_sheet.wires) >= 4
    w_generated, w_custom, w_blank, w_net = power_sheet.wires[:4]
    w_generated.label = "14 AWG"
    w_custom.label = "FEED-L2"
    w_blank.label = ""
    w_net.net = w_net.net or "L1"
    w_net.label = w_net.net

    control_sheet = next(sh for sh in session.project.sheets if sh.id != power_sheet.id)
    assert len(control_sheet.wires) >= 2
    ctrl_generated, ctrl_custom = control_sheet.wires[:2]
    ctrl_generated.label = "16 AWG"
    ctrl_custom.label = "STOP-FEED"

    _apply_via_agent(session, motor.id, hp=25, volts=480)
    assert w_generated.gauge == "6 AWG"
    assert w_generated.label == "6 AWG"
    assert w_custom.gauge == "6 AWG"
    assert w_custom.label == "FEED-L2"
    assert w_blank.gauge == "6 AWG"
    assert w_blank.label == "6 AWG"
    assert w_net.gauge == "6 AWG"
    assert w_net.label == "6 AWG"
    assert ctrl_generated.gauge == "16 AWG"
    assert ctrl_generated.label == "16 AWG"
    assert ctrl_custom.gauge == "16 AWG"
    assert ctrl_custom.label == "STOP-FEED"

    for wire in power_sheet.wires:
        wire.number = ""
    upsized_svg = _svg_texts(session, power_sheet)
    assert "6 AWG" in upsized_svg
    assert "FEED-L2" in upsized_svg
    assert "14 AWG" not in upsized_svg

    _apply_via_agent(session, motor.id, hp=2, volts=480)
    assert w_generated.gauge == "14 AWG"
    assert w_generated.label == "14 AWG"
    assert w_custom.gauge == "14 AWG"
    assert w_custom.label == "FEED-L2"
    assert w_blank.gauge == "14 AWG"
    assert w_blank.label == "14 AWG"
    assert w_net.gauge == "14 AWG"
    assert w_net.label == "14 AWG"
    assert ctrl_custom.label == "STOP-FEED"
    downsized_svg = _svg_texts(session, power_sheet)
    assert "14 AWG" in downsized_svg
    assert "FEED-L2" in downsized_svg
    assert "6 AWG" not in downsized_svg


def test_failed_sizing_leaves_motor_devices_and_wires_unchanged() -> None:
    session, _sheet, motor = _build_dol(hp=2, standard="NEMA", control="local")
    before = _snapshot(session)

    agent = Agent()
    agent.session = session

    non_table_hp = agent.handle(
        {"op": "size_motor_circuit", "hp": 6, "volts": 480, "phases": 3, "apply": True, "ref": motor.id}
    )
    assert non_table_hp["ok"] is False
    assert _snapshot(session) == before

    bad_volts = agent.handle(
        {"op": "size_motor_circuit", "hp": 5, "volts": 400, "phases": 3, "apply": True, "ref": motor.id}
    )
    assert bad_volts["ok"] is False
    assert _snapshot(session) == before

    iec_sizing = size_motor_circuit(kw=7.5, volts=400, standard="IEC", fla=14)
    assert iec_sizing["ok"] is True
    assert iec_sizing["code"] == "IEC"
    with pytest.raises(ValueError, match="NEC"):
        apply_sizing_to_motor(session, motor.id, iec_sizing)
    assert _snapshot(session) == before

    valid_sizing = size_motor_circuit(hp=25, volts=480)
    with pytest.raises(ValueError, match="no component"):
        apply_sizing_to_motor(session, "NO_SUCH_MOTOR", valid_sizing)
    assert _snapshot(session) == before


def test_save_and_reopen_keeps_updated_rating_voltage_wire_labels_and_svg(tmp_path: Path) -> None:
    session, sheet, motor = _build_dol(hp=2, standard="NEMA", control="local")
    leads = _motor_lead_wires(sheet, motor.id)
    assert len(leads) == 3
    custom_wire_id = leads[2].id
    leads[2].label = "MOTOR-W"

    applied = _apply_via_agent(session, motor.id, hp=10, volts=230)
    assert applied["ok"] is True

    project_path = tmp_path / "motor_reapply.pcad.yaml"
    session.save(project_path)
    reopened = Session.open(project_path)
    reopened_sheet, reopened_motor = _motor_of(reopened)

    assert reopened_motor.properties["hp"] == 10.0
    assert "kW" not in reopened_motor.properties
    assert reopened_motor.properties["voltage"] == 230
    assert type(reopened_motor.properties["voltage"]) is int
    assert reopened_motor.properties["FLA"] == 28.0
    assert reopened_motor.properties["wire_gauge"] == "8 AWG"
    assert rating_captions(reopened_motor) == ["10 hp 230 V", "FLA 28 A"]

    reopened_leads = _motor_lead_wires(reopened_sheet, reopened_motor.id)
    assert len(reopened_leads) == 3
    for wire in reopened_leads:
        assert wire.gauge == "8 AWG"
        if wire.id == custom_wire_id:
            assert wire.label == "MOTOR-W"
        else:
            assert wire.label == "8 AWG"

    svg_path = tmp_path / "reopened.svg"
    reopened.export_svg(svg_path, sheet_id=reopened_sheet.id)
    svg_content = svg_path.read_text(encoding="utf-8")
    svg_texts = [
        re.sub(r"<[^>]+>", "", match).strip()
        for match in re.findall(r"<text[^>]*>(.*?)</text>", svg_content, re.S)
    ]
    assert "10 hp 230 V" in svg_texts
    assert "FLA 28 A" in svg_texts
    assert "70 A" in svg_texts
    assert "28 A" in svg_texts
    assert "2 hp 480 V" not in svg_texts
    assert "FLA 3.4 A" not in svg_texts
