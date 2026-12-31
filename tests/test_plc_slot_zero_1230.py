"""Regression tests for PLC I/O rack/chassis slot 0 preservation."""

from __future__ import annotations

import csv
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from panelcad.api.session import Session
from panelcad.cli.agent import Agent
from panelcad.core.electrical import parse_io_slot
from panelcad.render.print_package import extract_pdf_text

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "panels"


def _qt_app() -> None:
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


def _new_session(name: str, standard: str) -> Session:
    session = Session.create(name)
    session.project.title_block.standard = standard
    session.project.sheets[0].standard = standard
    return session


def _open_example_copy(tmp_path: Path, filename: str, standard: str) -> tuple[Session, Path]:
    src = EXAMPLES_DIR / filename
    work_dir = tmp_path / f"{src.stem}-{standard}"
    work_dir.mkdir(parents=True, exist_ok=True)
    copied = work_dir / filename
    shutil.copy2(src, copied)
    session = Session.open(copied)
    if standard == "iec":
        return session, copied
    converted = work_dir / filename.replace(".pcad.yaml", "-nema.pcad.yaml")
    session.convert_standard("nema", out=converted)
    return Session.open(converted), converted


def _find_comp(session: Session, ref: str):
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if comp.id == ref and not comp.properties.get("io_continuation"):
                if comp.properties.get("io_module") or sheet.kind in {"schematic", "io"}:
                    return comp
    raise AssertionError(f"component {ref} not found")


def _by_key(rows: list[dict[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
    return {(row["module"], row["address"]): row for row in rows}


def _studio5000_aliases(path: Path) -> dict[str, tuple[str, str]]:
    aliases: dict[str, tuple[str, str]] = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle):
            if row and row[0] == "ALIAS" and len(row) >= 6:
                aliases[row[5]] = (row[2], row[3])
    return aliases


def _all_pdf_text(path: Path, page_count: int) -> str:
    raw = "\n".join(extract_pdf_text(path, index) for index in range(page_count))
    return re.sub(r"\.\s+", ".", raw)


def _rewrite_saved_slot(yaml_path: Path, ref: str, value: Any, *, remove: bool = False) -> None:
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    found = False
    for sheet in data.get("sheets") or []:
        if sheet.get("kind") not in {"schematic", "io"}:
            continue
        for comp in sheet.get("components") or []:
            if comp.get("id") != ref:
                continue
            props = comp.setdefault("properties", {})
            if props.get("io_continuation"):
                continue
            if remove:
                props.pop("slot", None)
            else:
                props["slot"] = value
            found = True
    assert found, f"component {ref} not found in {yaml_path}"
    yaml_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("raw_slot", [0, "0"])
def test_apply_io_wizard_and_io_add_module_preserve_slot_zero(
    tmp_path: Path,
    standard: str,
    raw_slot: int | str,
) -> None:
    _qt_app()
    session = _new_session("Wizard Slot Zero", standard)
    result = session.apply_io_wizard(
        [
            {"module": "ab.5069_ib16", "ref": "IB0", "slot": raw_slot},
            {"module": "ab.5069_ob16", "ref": "OB2", "slot": 2},
        ],
        [
            {"module": "IB0", "pin": "I00", "tag": "PB_START", "description": "Start", "field": "pushbutton"},
            {"module": "IB0", "pin": "I08", "tag": "PX_GATE", "description": "Gate", "field": "prox_3wire"},
            {"module": "OB2", "pin": "Q0", "tag": "SOL_CLAMP", "description": "Clamp", "field": "solenoid"},
        ],
    )
    assert result["added"][0]["slot"] == 0
    assert result["added"][0]["points"][0]["address"] == "Local:0:I.Pt00.Data"
    assert result["added"][0]["points"][8]["address"] == "Local:0:I.Pt08.Data"
    assert result["added"][1]["slot"] == 2
    assert result["added"][1]["points"][0]["address"] == "Local:2:O.Pt00.Data"

    ib0 = _find_comp(session, "IB0")
    assert ib0.properties["slot"] == "0"
    assert ib0.properties["pin_labels"]["I00"] == "Local:0:I.Pt00.Data"
    assert ib0.properties["pin_labels"]["I08"] == "Local:0:I.Pt08.Data"

    rows = _by_key(session.io_rows())
    assert rows[("IB0", "I00")]["slot"] == "0"
    assert rows[("IB0", "I00")]["point"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I00")]["sheet_address"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I08")]["slot"] == "0"
    assert rows[("IB0", "I08")]["point"] == "Local:0:I.Pt08.Data"
    assert rows[("IB0", "I08")]["sheet_address"] == "Local:0:I.Pt08.Data"
    assert rows[("OB2", "Q0")]["slot"] == "2"
    assert rows[("OB2", "Q0")]["point"] == "Local:2:O.Pt00.Data"

    pdf_path = tmp_path / f"wizard-{standard.replace('/', '-')}-{type(raw_slot).__name__}.pdf"
    plan = session.plan_print_package(sections=["plc_io"])
    session.print_package(pdf_path, sections=["plc_io"])
    pdf_text = _all_pdf_text(pdf_path, int(plan["pages"]))
    assert "Local:0:I.Pt00.Data" in pdf_text
    assert "Local:0:I.Pt08.Data" in pdf_text
    assert "Local:2:O.Pt00.Data" in pdf_text
    assert "Local:1:I.Pt00.Data" not in pdf_text

    studio_path = tmp_path / f"wizard-{standard.replace('/', '-')}-{type(raw_slot).__name__}.csv"
    session.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:0:I.Pt00.Data"][0] == "PB_START"
    assert aliases["Local:0:I.Pt08.Data"][0] == "PX_GATE"
    assert aliases["Local:2:O.Pt00.Data"][0] == "SOL_CLAMP"
    assert not any(spec.startswith("Local:1:") for spec in aliases)

    direct = _new_session("Direct Slot Zero", standard)
    added_di = direct.io_add_module("ab.5069_ib16", ref="IB0", slot=raw_slot)
    added_ai = direct.io_add_module("ab.5069_if8", ref="AI3", slot=3)
    assert added_di["slot"] == 0
    assert added_di["points"][0]["address"] == "Local:0:I.Pt00.Data"
    assert added_ai["slot"] == 3
    assert added_ai["points"][0]["address"] == "Local:3:I.Ch00.Data"
    direct.io_assign_point("IB0", "I00", tag="LS_HOME", description="Home", field="limit_switch")
    direct.io_assign_point("AI3", "AI0", tag="PT_MAIN", description="Pressure", field="transmitter_2wire")
    direct.io_generate_sheets()

    direct_rows = _by_key(direct.io_rows())
    assert direct_rows[("IB0", "I00")]["slot"] == "0"
    assert direct_rows[("IB0", "I00")]["point"] == "Local:0:I.Pt00.Data"
    assert direct_rows[("IB0", "I00")]["sheet_address"] == "Local:0:I.Pt00.Data"
    assert direct_rows[("AI3", "AI0")]["slot"] == "3"
    assert direct_rows[("AI3", "AI0")]["sheet_address"] == "Local:3:I.Ch00.Data"

    direct_studio = tmp_path / f"direct-{standard.replace('/', '-')}-{type(raw_slot).__name__}.csv"
    direct.export_plc_tags(direct_studio, target="studio5000")
    direct_aliases = _studio5000_aliases(direct_studio)
    assert direct_aliases["Local:0:I.Pt00.Data"][0] == "LS_HOME"
    assert direct_aliases["Local:3:I.Ch00.Data"][0] == "PT_MAIN"
    assert not any(spec.startswith("Local:1:") for spec in direct_aliases)


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize("raw_slot", [0, "0"])
def test_agent_op_io_add_module_preserves_slot_zero(tmp_path: Path, raw_slot: int | str) -> None:
    agent = Agent()
    assert agent.handle({"id": 1, "op": "create_project", "name": "Agent Slot Zero"})["ok"]
    added_zero = agent.handle(
        {"id": 2, "op": "io_add_module", "module": "ab.5069_ib16", "ref": "IB0", "slot": raw_slot}
    )
    assert added_zero["ok"], added_zero
    assert added_zero["result"]["slot"] == 0
    assert added_zero["result"]["points"][0]["address"] == "Local:0:I.Pt00.Data"

    added_two = agent.handle(
        {"id": 3, "op": "io_add_module", "module": "ab.5069_ob16", "ref": "OB2", "slot": 2}
    )
    assert added_two["ok"], added_two
    assert added_two["result"]["slot"] == 2

    assigned = agent.handle(
        {
            "id": 4,
            "op": "io_assign_point",
            "module": "IB0",
            "pin": "I00",
            "tag": "LS_DOOR",
            "description": "Door closed",
            "field": "limit_switch",
        }
    )
    assert assigned["ok"], assigned
    drawn = agent.handle({"id": 5, "op": "io_generate_sheets"})
    assert drawn["ok"], drawn

    listed = agent.handle({"id": 6, "op": "plc_io_list"})
    assert listed["ok"], listed
    rows = _by_key(listed["result"]["rows"])
    assert rows[("IB0", "I00")]["slot"] == "0"
    assert rows[("IB0", "I00")]["point"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I00")]["sheet_address"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I15")]["slot"] == "0"
    assert rows[("IB0", "I15")]["sheet_address"] == "Local:0:I.Pt15.Data"
    assert rows[("OB2", "Q0")]["slot"] == "2"
    assert rows[("OB2", "Q0")]["sheet_address"] == "Local:2:O.Pt00.Data"

    studio_path = tmp_path / f"agent-slot0-{type(raw_slot).__name__}.csv"
    exported = agent.handle(
        {"id": 7, "op": "export_plc_tags", "path": str(studio_path), "target": "studio5000"}
    )
    assert exported["ok"], exported
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:0:I.Pt00.Data"][0] == "LS_DOOR"
    assert "Local:0:I.Pt15.Data" in aliases
    assert "Local:2:O.Pt00.Data" in aliases
    assert not any(spec.startswith("Local:1:") for spec in aliases)


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize("standard", ["IEC", "NEMA/ANSI"])
@pytest.mark.parametrize("saved_slot", [0, "0"])
def test_saved_io_module_numeric_and_string_slot_zero_roundtrip(
    tmp_path: Path,
    standard: str,
    saved_slot: int | str,
) -> None:
    _qt_app()
    session = _new_session("Saved Module Slot Zero", standard)
    session.io_add_module("ab.5069_ib16", ref="IB0", slot=0)
    session.io_add_module("ab.5069_ob16", ref="OB2", slot=2)
    session.io_assign_point("IB0", "I00", tag="PB_START", description="Start push", field="pushbutton")
    session.io_assign_point("IB0", "I08", tag="PX_HOME", description="Home sensor", field="prox_3wire")
    session.io_assign_point("OB2", "Q0", tag="SOL_RUN", description="Run valve", field="solenoid")
    session.io_generate_sheets()

    tag = f"{standard.replace('/', '-')}-{type(saved_slot).__name__}"
    saved_path = tmp_path / f"module-slot0-{tag}.pcad.yaml"
    session.save(saved_path)
    _rewrite_saved_slot(saved_path, "IB0", saved_slot)

    reopened = Session.open(saved_path)
    ib0 = _find_comp(reopened, "IB0")
    assert ib0.properties["slot"] == saved_slot
    assert type(ib0.properties["slot"]) is type(saved_slot)

    rows = _by_key(reopened.io_rows())
    assert rows[("IB0", "I00")]["slot"] == "0"
    assert rows[("IB0", "I00")]["point"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I00")]["sheet_address"] == "Local:0:I.Pt00.Data"
    assert rows[("IB0", "I08")]["slot"] == "0"
    assert rows[("IB0", "I08")]["point"] == "Local:0:I.Pt08.Data"
    assert rows[("IB0", "I08")]["sheet_address"] == "Local:0:I.Pt08.Data"
    assert rows[("OB2", "Q0")]["slot"] == "2"
    assert rows[("OB2", "Q0")]["sheet_address"] == "Local:2:O.Pt00.Data"

    pdf_path = tmp_path / f"saved-io-table-{tag}.pdf"
    plan = reopened.plan_print_package(sections=["plc_io"])
    reopened.print_package(pdf_path, sections=["plc_io"])
    pdf_text = _all_pdf_text(pdf_path, int(plan["pages"]))
    assert "Local:0:I.Pt00.Data" in pdf_text
    assert "Local:0:I.Pt08.Data" in pdf_text
    assert "Local:2:O.Pt00.Data" in pdf_text
    assert "Local:1:I.Pt00.Data" not in pdf_text

    studio_path = tmp_path / f"saved-studio-{tag}.csv"
    reopened.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:0:I.Pt00.Data"][0] == "PB_START"
    assert aliases["Local:0:I.Pt08.Data"][0] == "PX_HOME"
    assert aliases["Local:2:O.Pt00.Data"][0] == "SOL_RUN"
    assert not any(spec.startswith("Local:1:") for spec in aliases)


@pytest.mark.parametrize(
    ("standard", "di_ref", "expected_di0_tag"),
    [
        ("iec", "A2", "S4"),
        ("nema", "PLC2", "LS1"),
    ],
)
@pytest.mark.parametrize("saved_slot", [0, "0"])
def test_saved_generic_plc_numeric_and_string_slot_zero_iec_and_nema(
    tmp_path: Path,
    standard: str,
    di_ref: str,
    expected_di0_tag: str,
    saved_slot: int | str,
) -> None:
    _qt_app()
    session, project_path = _open_example_copy(
        tmp_path, "02_vfd_plc_conveyor_panel.pcad.yaml", standard
    )
    saved_path = project_path.with_name(f"generic-slot0-{standard}-{type(saved_slot).__name__}.pcad.yaml")
    session.save(saved_path)
    _rewrite_saved_slot(saved_path, di_ref, saved_slot)

    reopened = Session.open(saved_path)
    comp = reopened.project.sheet("io").component(di_ref)
    assert comp.properties["slot"] == saved_slot
    assert type(comp.properties["slot"]) is type(saved_slot)

    rows = _by_key(reopened.io_rows())
    assert rows[(di_ref, "I0")]["slot"] == "0"
    assert rows[(di_ref, "I0")]["tag"] == expected_di0_tag

    studio_path = tmp_path / f"generic-studio-{standard}-{type(saved_slot).__name__}.csv"
    reopened.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:0:I.Pt00.Data"][0] == expected_di0_tag

    pdf_path = tmp_path / f"generic-table-{standard}-{type(saved_slot).__name__}.pdf"
    plan = reopened.plan_print_package(sections=["plc_io"])
    reopened.print_package(pdf_path, sections=["plc_io"])
    pdf_text = _all_pdf_text(pdf_path, int(plan["pages"]))
    assert expected_di0_tag in pdf_text


@pytest.mark.confirm_generic_layout
def test_missing_none_blank_whitespace_default_to_one_and_normal_slots_unchanged(
    tmp_path: Path,
) -> None:
    assert parse_io_slot(None) == 1
    assert parse_io_slot("") == 1
    assert parse_io_slot("   ") == 1
    assert parse_io_slot("\t\n") == 1
    assert parse_io_slot(0) == 0
    assert parse_io_slot("0") == 0
    assert parse_io_slot(" 0 ") == 0
    assert parse_io_slot(1) == 1
    assert parse_io_slot("2") == 2
    assert parse_io_slot(3) == 3

    default_cases: list[tuple[str, dict[str, Any]]] = [
        ("missing", {}),
        ("none", {"slot": None}),
        ("empty", {"slot": ""}),
        ("spaces", {"slot": "   "}),
    ]
    for label, extra in default_cases:
        sess = Session.create(f"Wizard-{label}")
        wiz = sess.apply_io_wizard([{"module": "ab.5069_ib16", "ref": "IB1", **extra}])
        assert wiz["added"][0]["slot"] == 1
        assert wiz["added"][0]["points"][0]["address"] == "Local:1:I.Pt00.Data"
        row = _by_key(sess.io_rows())[("IB1", "I00")]
        assert row["slot"] == "1"
        assert row["sheet_address"] == "Local:1:I.Pt00.Data"

        direct = Session.create(f"Direct-{label}")
        added = (
            direct.io_add_module("ab.5069_ib16", ref="IB1")
            if "slot" not in extra
            else direct.io_add_module("ab.5069_ib16", ref="IB1", slot=extra["slot"])
        )
        assert added["slot"] == 1
        assert added["points"][0]["address"] == "Local:1:I.Pt00.Data"

        agent = Agent()
        assert agent.handle({"id": 1, "op": "create_project", "name": f"Agent-{label}"})["ok"]
        req: dict[str, Any] = {"id": 2, "op": "io_add_module", "module": "ab.5069_ib16", "ref": "IB1"}
        req.update(extra)
        resp = agent.handle(req)
        assert resp["ok"], resp
        assert resp["result"]["slot"] == 1
        assert resp["result"]["points"][0]["address"] == "Local:1:I.Pt00.Data"

        saved_path = tmp_path / f"saved-default-{label}.pcad.yaml"
        sess.save(saved_path)
        _rewrite_saved_slot(
            saved_path,
            "IB1",
            extra.get("slot"),
            remove=("slot" not in extra),
        )
        reopened = Session.open(saved_path)
        reopened_row = _by_key(reopened.io_rows())[("IB1", "I00")]
        assert reopened_row["sheet_address"] == "Local:1:I.Pt00.Data"
        assert reopened_row["point"] == "Local:1:I.Pt00.Data"
        studio_path = tmp_path / f"studio-default-{label}.csv"
        reopened.export_plc_tags(studio_path, target="studio5000")
        aliases = _studio5000_aliases(studio_path)
        assert "Local:1:I.Pt00.Data" in aliases
        assert not any(spec.startswith("Local:0:") for spec in aliases)

    normal = Session.create("Normal Slots")
    normal_res = normal.apply_io_wizard(
        [
            {"module": "ab.5069_ib16", "ref": "IB1", "slot": 1},
            {"module": "ab.5069_ob16", "ref": "OB2", "slot": "2"},
            {"module": "ab.5069_if8", "ref": "AI3", "slot": 3},
        ]
    )
    assert [item["slot"] for item in normal_res["added"]] == [1, 2, 3]
    normal_rows = _by_key(normal.io_rows())
    assert normal_rows[("IB1", "I00")]["slot"] == "1"
    assert normal_rows[("IB1", "I00")]["sheet_address"] == "Local:1:I.Pt00.Data"
    assert normal_rows[("OB2", "Q0")]["slot"] == "2"
    assert normal_rows[("OB2", "Q0")]["sheet_address"] == "Local:2:O.Pt00.Data"
    assert normal_rows[("AI3", "AI0")]["slot"] == "3"
    assert normal_rows[("AI3", "AI0")]["sheet_address"] == "Local:3:I.Ch00.Data"

    normal_studio = tmp_path / "normal-slots.csv"
    normal.export_plc_tags(normal_studio, target="studio5000")
    normal_aliases = _studio5000_aliases(normal_studio)
    assert "Local:1:I.Pt00.Data" in normal_aliases
    assert "Local:2:O.Pt00.Data" in normal_aliases
    assert "Local:3:I.Ch00.Data" in normal_aliases


@pytest.mark.confirm_generic_layout
def test_gui_io_wizard_dialog_slot_zero_roundtrip(tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    from panelcad.gui.io_wizard import IoWizard

    _qt_app()
    session = Session.create("GUI Wizard Slot Zero")
    dialog = IoWizard(session)
    dialog.slot.setValue(0)
    checked = False
    for row in range(dialog.modules.count()):
        item = dialog.modules.item(row)
        if item.text().startswith("5069-IB16"):
            item.setCheckState(Qt.CheckState.Checked)
            checked = True
            break
    assert checked
    dialog._fill_points()
    assert dialog.points.item(0, 2).text() == "Local:0:I.Pt00.Data"

    result = dialog.generate()
    dialog.close()
    assert result["added"][0]["slot"] == 0
    assert result["added"][0]["points"][0]["address"] == "Local:0:I.Pt00.Data"

    rows = _by_key(session.io_rows())
    mod_ref = result["added"][0]["ref"]
    assert rows[(mod_ref, "I00")]["slot"] == "0"
    assert rows[(mod_ref, "I00")]["point"] == "Local:0:I.Pt00.Data"
    assert rows[(mod_ref, "I00")]["sheet_address"] == "Local:0:I.Pt00.Data"

    studio_path = tmp_path / "gui-wizard-slot0.csv"
    session.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert "Local:0:I.Pt00.Data" in aliases
    assert not any(spec.startswith("Local:1:") for spec in aliases)
