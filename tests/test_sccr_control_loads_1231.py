"""Regression tests for excluding control-circuit loads from UL 508A SB SCCR."""

from __future__ import annotations

from pathlib import Path

from panelcad.core.models import Component, Wire
from panelcad.electrical.sccr import compute_sccr
from panelcad.io.yaml_format import load_project
from panelcad.library import default_catalog
from panelcad.library.catalog import _device_from_raw

REPO_ROOT = Path(__file__).resolve().parents[1]
PANELS_DIR = REPO_ROOT / "examples" / "panels"
EX_01 = PANELS_DIR / "01_dol_motor_starter.pcad.yaml"
EX_02 = PANELS_DIR / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = PANELS_DIR / "03_booster_pump_control_panel.pcad.yaml"


def _add_component(project, sheet_id: str, comp_id: str, library_id: str, **properties: object) -> None:
    sheet = project.sheet(sheet_id)
    sheet.components.append(
        Component(
            id=comp_id,
            library_id=library_id,
            x=340.0,
            y=180.0,
            properties=dict(properties),
        )
    )


def _add_wire(project, sheet_id: str, wire_id: str, frm: str, to: str, net: str = "") -> None:
    sheet = project.sheet(sheet_id)
    sheet.wires.append(
        Wire(
            id=wire_id,
            frm=frm,
            to=to,
            net=net,
            label=net,
        )
    )


def test_example_01_dol_baseline_remains_5ka_complete() -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    result = compute_sccr(project, catalog)

    assert result.panel_sccr_ka == 5.0
    assert result.incomplete is False
    assert set(result.limiting_refs) == {"K1", "F1"}


def test_example_03_booster_pump_excludes_24vdc_transmitter_and_computes_sccr() -> None:
    catalog = default_catalog()
    project = load_project(EX_03)
    result = compute_sccr(project, catalog)

    assert result.panel_sccr_ka == 5.0
    assert result.incomplete is False
    assert set(result.limiting_refs) == {"K1", "F1", "K2", "F2"}
    assert "PT1" not in result.limiting_refs
    pt1_parts = [part for part in result.components if part.ref == "PT1"]
    assert not pt1_parts or all(part.exempt and not part.limits for part in pt1_parts)


def test_adding_24v_panel_fan_to_example_01_preserves_5ka_sccr() -> None:
    catalog = default_catalog()

    unwired = load_project(EX_01)
    _add_component(unwired, "power", "FAN1", "iec.loads.fan_24v")
    res_unwired = compute_sccr(unwired, catalog)
    assert res_unwired.panel_sccr_ka == 5.0
    assert res_unwired.incomplete is False
    assert set(res_unwired.limiting_refs) == {"K1", "F1"}
    assert "FAN1" not in res_unwired.limiting_refs

    wired = load_project(EX_01)
    _add_component(wired, "control", "FAN1", "iec.loads.fan_24v")
    _add_wire(wired, "control", "w_fan_p", "X2-1.B", "FAN1.Lplus", net="24VDC")
    _add_wire(wired, "control", "w_fan_m", "FAN1.M", "X2-2.A", net="0VDC")
    res_wired = compute_sccr(wired, catalog)
    assert res_wired.panel_sccr_ka == 5.0
    assert res_wired.incomplete is False
    assert set(res_wired.limiting_refs) == {"K1", "F1"}
    assert "FAN1" not in res_wired.limiting_refs

    nema_fan = load_project(EX_01)
    _add_component(nema_fan, "control", "FAN2", "nema.loads.fan_24v")
    res_nema = compute_sccr(nema_fan, catalog)
    assert res_nema.panel_sccr_ka == 5.0
    assert res_nema.incomplete is False
    assert "FAN2" not in res_nema.limiting_refs


def test_adding_24vdc_transmitters_and_control_loads_to_example_01_preserves_5ka_sccr() -> None:
    catalog = default_catalog()

    project = load_project(EX_01)
    _add_component(project, "control", "PT1", "iec.loads.transmitter_2wire")
    _add_wire(project, "control", "w_pt1_p", "X2-1.B", "PT1.PLUS", net="24VDC")
    _add_component(project, "control", "PT2", "iec.loads.transmitter_4wire")
    _add_component(project, "control", "SW1", "iec.power.eth_24v")
    _add_component(project, "control", "PX1", "iec.sensors.prox_24v")
    result = compute_sccr(project, catalog)

    assert result.panel_sccr_ka == 5.0
    assert result.incomplete is False
    assert set(result.limiting_refs) == {"K1", "F1"}
    for ref in ("PT1", "PT2", "SW1", "PX1"):
        assert ref not in result.limiting_refs


def test_unwired_2wire_transmitter_on_example_01_preserves_5ka_sccr() -> None:
    catalog = default_catalog()
    project = load_project(EX_01)
    _add_component(project, "power", "PT1", "iec.loads.transmitter_2wire")
    result = compute_sccr(project, catalog)

    assert result.panel_sccr_ka == 5.0
    assert result.incomplete is False
    assert set(result.limiting_refs) == {"K1", "F1"}
    assert "PT1" not in result.limiting_refs


def test_unrated_vfd_still_marks_panel_incomplete() -> None:
    catalog = default_catalog()

    ex02 = load_project(EX_02)
    res_ex02 = compute_sccr(ex02, catalog)
    assert res_ex02.panel_sccr_ka is None
    assert res_ex02.incomplete is True
    assert res_ex02.limiting_refs == ["U1"]

    ex01_vfd = load_project(EX_01)
    _add_component(ex01_vfd, "power", "U1", "iec.drives.vfd_1k5")
    res_vfd = compute_sccr(ex01_vfd, catalog)
    assert res_vfd.panel_sccr_ka is None
    assert res_vfd.incomplete is True
    assert "U1" in res_vfd.limiting_refs


def test_line_voltage_and_power_circuit_loads_still_affect_panel_sccr() -> None:
    catalog = default_catalog()

    # Instance line-voltage override on a fan symbol must stay in the power circuit.
    line_fan = load_project(EX_01)
    _add_component(line_fan, "power", "FAN1", "iec.loads.fan_24v", voltage=120)
    res_line_fan = compute_sccr(line_fan, catalog)
    assert res_line_fan.panel_sccr_ka is None
    assert res_line_fan.incomplete is True
    assert "FAN1" in res_line_fan.limiting_refs

    # Supply line-voltage override also keeps the load in the power circuit,
    # and a marked SCCR governs the panel minimum when lower than 5 kA.
    rated_line_fan = load_project(EX_01)
    _add_component(rated_line_fan, "power", "FAN1", "iec.loads.fan_24v", supply="240VAC", sccr_ka=2)
    res_rated_fan = compute_sccr(rated_line_fan, catalog)
    assert res_rated_fan.panel_sccr_ka == 2.0
    assert res_rated_fan.incomplete is False
    assert res_rated_fan.limiting_refs == ["FAN1"]

    # Explicit circuit="power" on a fan or transmitter must not be exempted.
    explicit_power_fan = load_project(EX_01)
    _add_component(explicit_power_fan, "power", "FAN1", "iec.loads.fan_24v", circuit="power")
    res_power_fan = compute_sccr(explicit_power_fan, catalog)
    assert res_power_fan.panel_sccr_ka is None
    assert res_power_fan.incomplete is True
    assert "FAN1" in res_power_fan.limiting_refs

    explicit_power_tx = load_project(EX_01)
    _add_component(explicit_power_tx, "power", "PT1", "iec.loads.transmitter_4wire", voltage="120VAC")
    res_power_tx = compute_sccr(explicit_power_tx, catalog)
    assert res_power_tx.panel_sccr_ka is None
    assert res_power_tx.incomplete is True
    assert "PT1" in res_power_tx.limiting_refs

    # Wiring a load onto a line-voltage / three-phase power net keeps it rated.
    wired_power_fan = load_project(EX_01)
    _add_component(wired_power_fan, "power", "FAN1", "iec.loads.fan_24v")
    _add_wire(wired_power_fan, "power", "w_fan_480", "Q1.2", "FAN1.Lplus", net="480V_L1")
    res_wired_power = compute_sccr(wired_power_fan, catalog)
    assert res_wired_power.panel_sccr_ka is None
    assert res_wired_power.incomplete is True
    assert "FAN1" in res_wired_power.limiting_refs

    # Standard Table SB4.1 line-voltage devices (GFCI receptacle = 2 kA) still limit the panel.
    with_gfci = load_project(EX_01)
    _add_component(with_gfci, "power", "REC1", "iec.power.receptacle", gfci=True)
    res_gfci = compute_sccr(with_gfci, catalog)
    assert res_gfci.panel_sccr_ka == 2.0
    assert res_gfci.incomplete is False
    assert res_gfci.limiting_refs == ["REC1"]


def test_untyped_load_is_kept_when_unwired_but_exempted_when_fed_by_24v_psu() -> None:
    catalog = default_catalog()
    custom_load = _device_from_raw(
        "local",
        {
            "id": "loads.auxiliary_unit",
            "name": "Auxiliary load unit",
            "category": "load.auxiliary",
            "ref_prefix": "L",
            "schematic": {
                "width": 20,
                "height": 20,
                "pins": [
                    {"id": "1", "x": 0, "y": 6, "side": "left", "electrical": "power"},
                    {"id": "2", "x": 0, "y": 14, "side": "left", "electrical": "power"},
                ],
                "draw": [{"rect": [2, 2, 16, 16]}],
            },
        },
    )
    catalog.devices[custom_load.library_id] = custom_load

    unwired = load_project(EX_01)
    _add_component(unwired, "power", "AUX1", custom_load.library_id)
    res_unwired = compute_sccr(unwired, catalog)
    assert res_unwired.panel_sccr_ka is None
    assert res_unwired.incomplete is True
    assert "AUX1" in res_unwired.limiting_refs

    fed_by_psu = load_project(EX_01)
    _add_component(fed_by_psu, "power", "AUX1", custom_load.library_id)
    _add_wire(fed_by_psu, "power", "w_aux_p", "G1.plus", "AUX1.1")
    _add_wire(fed_by_psu, "power", "w_aux_m", "G1.minus", "AUX1.2")
    res_psu = compute_sccr(fed_by_psu, catalog)
    assert res_psu.panel_sccr_ka == 5.0
    assert res_psu.incomplete is False
    assert "AUX1" not in res_psu.limiting_refs
