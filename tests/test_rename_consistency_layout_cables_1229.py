"""Regression tests for rename consistency across layout footprints, BOM, audit, cables, and Undo/Redo."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.cables import FIELD_CUT_BACK, SPARE_END
from panelcad.core.electrical import _swap_end, rename_component
from panelcad.core.models import Component
from panelcad.examples.field_cables import build_plc_hoa_analog_sample
from panelcad.io.bom import grouped_rows, instance_rows

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_02 = REPO_ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"


def _project_dump(session: Session) -> dict:
    return session.project.model_dump(mode="python")


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.parametrize(
    ("standard", "drive_old", "motor_old", "estop_old", "pilot_old", "motor_pins", "cable_tag"),
    [
        ("IEC", "U1", "M1", "S0", "H1", ("U1", "V1", "W1"), "-W1"),
        ("NEMA", "VFD1", "MTR1", "ES1", "PL1", ("T1", "T2", "T3"), "W101"),
    ],
)
def test_rename_propagates_panel_door_bom_audit_cables_and_undo_redo(
    tmp_path: Path,
    standard: str,
    drive_old: str,
    motor_old: str,
    estop_old: str,
    pilot_old: str,
    motor_pins: tuple[str, str, str],
    cable_tag: str,
) -> None:
    session = Session.open(EX_02)
    if standard == "NEMA":
        session.convert_standard("NEMA", out=tmp_path / "02_nema.pcad.yaml")
    session.propose_cables()

    baseline_dump = _project_dump(session)
    baseline_enclosure_ids = [c.id for c in session.sheet("enclosure").components]
    baseline_door_ids = [c.id for c in session.sheet("door").components]
    baseline_term_csv = tmp_path / f"{standard.lower()}_before_terms.csv"
    session.export_cable_terminations(baseline_term_csv)
    baseline_term_rows = _read_csv_rows(baseline_term_csv)
    undo_depth_before = len(session._undo)

    assert session.audit_schematic_panel() == []

    session.rename_component(drive_old, "DRIVE99", sheet_id="power")
    after_drive_dump = _project_dump(session)
    session.rename_component(motor_old, "MOTOR99", sheet_id="power")
    session.rename_component(estop_old, "ESTOP99", sheet_id="control")
    session.rename_component(pilot_old, "PILOT99", sheet_id="control")

    after_all_dump = _project_dump(session)
    assert len(session._undo) == undo_depth_before + 4

    # Schematic tags updated
    power_ids = {c.id for c in session.sheet("power").components}
    assert {"DRIVE99", "MOTOR99"} <= power_ids
    assert drive_old not in power_ids
    assert motor_old not in power_ids
    control_ids = {c.id for c in session.sheet("control").components}
    assert {"ESTOP99", "PILOT99"} <= control_ids
    assert estop_old not in control_ids
    assert pilot_old not in control_ids

    # Panel and door layout footprints propagated
    enclosure_ids = [c.id for c in session.sheet("enclosure").components]
    assert "DRIVE99" in enclosure_ids
    assert drive_old not in enclosure_ids
    assert len(enclosure_ids) == len(baseline_enclosure_ids)

    door_ids = [c.id for c in session.sheet("door").components]
    assert "ESTOP99" in door_ids
    assert "PILOT99" in door_ids
    assert estop_old not in door_ids
    assert pilot_old not in door_ids
    assert len(door_ids) == len(baseline_door_ids)

    # BOM has 1 drive (DRIVE99), not 2, and no duplicate door operators
    drive_grouped = [
        row for row in grouped_rows(session.project, session.catalog)
        if row["part_number"] == "LSLV0040G100-4EOFN"
    ]
    assert len(drive_grouped) == 1
    assert drive_grouped[0]["qty"] == "1"
    assert drive_grouped[0]["ref"] == "DRIVE99"

    drive_instances = [
        row for row in instance_rows(session.project, session.catalog)
        if row["part_number"] == "LSLV0040G100-4EOFN"
    ]
    assert len(drive_instances) == 1
    assert drive_instances[0]["ref"] == "DRIVE99"

    bom_csv = tmp_path / f"{standard.lower()}_bom.csv"
    session.export_bom(bom_csv)
    bom_rows = _read_csv_rows(bom_csv)
    bom_drive_rows = [row for row in bom_rows if row["part_number"] == "LSLV0040G100-4EOFN"]
    assert len(bom_drive_rows) == 1
    assert bom_drive_rows[0]["ref"] == "DRIVE99"
    bom_refs = {row["ref"] for row in bom_rows}
    assert {"DRIVE99", "MOTOR99", "ESTOP99", "PILOT99"} <= bom_refs
    assert {drive_old, motor_old, estop_old, pilot_old}.isdisjoint(bom_refs)

    # Schematic-vs-panel audit has 0 missing_panel / missing_door / missing_schematic findings
    audit = session.audit_schematic_panel()
    assert audit == []

    # Exported cable schedule and cable terminations CSV reflect phase, PE, frame, and EMC clamp
    sched_csv = tmp_path / f"{standard.lower()}_cable_schedule.csv"
    term_csv = tmp_path / f"{standard.lower()}_cable_terminations.csv"
    session.export_cable_schedule(sched_csv)
    session.export_cable_terminations(term_csv)

    sched_rows = {row["cable"]: row for row in _read_csv_rows(sched_csv)}
    motor_sched = sched_rows[cable_tag]
    assert motor_sched["from_device"] == "DRIVE99"
    assert motor_sched["to_device"] == "MOTOR99"
    assert motor_sched["from_terminals"] == "DRIVE99.U,DRIVE99.V,DRIVE99.W"
    assert motor_sched["from"] == (
        "DRIVE99.U;DRIVE99.V;DRIVE99.W;DRIVE99 PE;DRIVE99 PE / EMC shield clamp"
    )
    assert motor_sched["to"] == (
        f"MOTOR99.{motor_pins[0]};MOTOR99.{motor_pins[1]};MOTOR99.{motor_pins[2]};"
        "MOTOR99 frame;MOTOR99 frame"
    )

    term_rows = _read_csv_rows(term_csv)
    motor_terms = {
        row["conductor"]: row for row in term_rows if row["cable"] == cable_tag
    }
    assert (motor_terms["1"]["panel_terminal"], motor_terms["1"]["field_terminal"]) == (
        "DRIVE99.U",
        f"MOTOR99.{motor_pins[0]}",
    )
    assert (motor_terms["2"]["panel_terminal"], motor_terms["2"]["field_terminal"]) == (
        "DRIVE99.V",
        f"MOTOR99.{motor_pins[1]}",
    )
    assert (motor_terms["3"]["panel_terminal"], motor_terms["3"]["field_terminal"]) == (
        "DRIVE99.W",
        f"MOTOR99.{motor_pins[2]}",
    )
    assert (motor_terms["G"]["panel_terminal"], motor_terms["G"]["field_terminal"]) == (
        "DRIVE99 PE",
        "MOTOR99 frame",
    )
    assert (motor_terms["SH"]["panel_terminal"], motor_terms["SH"]["field_terminal"]) == (
        "DRIVE99 PE / EMC shield clamp",
        "MOTOR99 frame",
    )
    assert all(row["field_device"] == "MOTOR99" for row in motor_terms.values())

    # Spare free-text notes on other cables remain untouched
    spare_rows = [row for row in term_rows if row["spare"] == "yes"]
    assert spare_rows
    for row in spare_rows:
        assert row["panel_terminal"] == SPARE_END
        assert row["field_terminal"] == SPARE_END

    # Undo all 4 steps and verify atomic restoration at intermediate and initial states
    assert session.undo()  # undo pilot rename
    assert pilot_old in {c.id for c in session.sheet("door").components}
    assert "PILOT99" not in {c.id for c in session.sheet("door").components}
    assert session.undo()  # undo estop rename
    assert estop_old in {c.id for c in session.sheet("door").components}
    assert session.undo()  # undo motor rename
    assert _project_dump(session) == after_drive_dump
    assert session.undo()  # undo drive rename
    assert _project_dump(session) == baseline_dump
    assert [c.id for c in session.sheet("enclosure").components] == baseline_enclosure_ids
    assert [c.id for c in session.sheet("door").components] == baseline_door_ids
    assert session.audit_schematic_panel() == []

    restored_drive_bom = [
        row for row in grouped_rows(session.project, session.catalog)
        if row["part_number"] == "LSLV0040G100-4EOFN"
    ]
    assert len(restored_drive_bom) == 1
    assert restored_drive_bom[0]["qty"] == "1"
    assert restored_drive_bom[0]["ref"] == drive_old

    restored_term_csv = tmp_path / f"{standard.lower()}_restored_terms.csv"
    session.export_cable_terminations(restored_term_csv)
    assert _read_csv_rows(restored_term_csv) == baseline_term_rows

    # Redo all 4 steps and verify full reapplication
    for _ in range(4):
        assert session.redo()
    assert _project_dump(session) == after_all_dump
    assert "DRIVE99" in {c.id for c in session.sheet("enclosure").components}
    assert {"ESTOP99", "PILOT99"} <= {c.id for c in session.sheet("door").components}
    assert session.audit_schematic_panel() == []
    redone_term_csv = tmp_path / f"{standard.lower()}_redone_terms.csv"
    session.export_cable_terminations(redone_term_csv)
    assert _read_csv_rows(redone_term_csv) == term_rows


def test_swap_end_and_cable_free_text_preservation(tmp_path: Path) -> None:
    assert _swap_end("U1", "U1", "DRIVE99") == "DRIVE99"
    assert _swap_end("U1.U", "U1", "DRIVE99") == "DRIVE99.U"
    assert _swap_end("U1 PE", "U1", "DRIVE99") == "DRIVE99 PE"
    assert _swap_end("U1 PE / EMC shield clamp", "U1", "DRIVE99") == "DRIVE99 PE / EMC shield clamp"
    assert _swap_end("M1 frame", "M1", "MOTOR99") == "MOTOR99 frame"
    assert _swap_end("U10 PE", "U1", "DRIVE99") == "U10 PE"
    assert _swap_end("M10 frame", "M1", "MOTOR99") == "M10 frame"
    assert _swap_end(SPARE_END, "spare", "X99") == SPARE_END
    assert _swap_end(FIELD_CUT_BACK, "cut", "X99") == FIELD_CUT_BACK
    assert _swap_end("U1 spare, coiled and taped", "U1", "DRIVE99") == "U1 spare, coiled and taped"
    assert _swap_end("M1 cut back and insulated", "M1", "MOTOR99") == "M1 cut back and insulated"

    session = build_plc_hoa_analog_sample()
    # Add a custom free-text spare note mentioning VFD1 to verify prose stays verbatim
    w102 = next(cable for cable in session.project.cables if cable.tag == "W102")
    w102.assignments[2].panel_terminal = "VFD1 spare, coiled and taped"
    w102.assignments[2].field_terminal = FIELD_CUT_BACK

    vfd_sheet = next(
        sh.id for sh in session.project.sheets if any(c.id == "VFD1" for c in sh.components)
    )
    mtr_sheet = next(
        sh.id for sh in session.project.sheets if any(c.id == "MTR1" for c in sh.components)
    )
    session.rename_component("VFD1", "DRIVE99", sheet_id=vfd_sheet)
    session.rename_component("MTR1", "MOTOR99", sheet_id=mtr_sheet)

    term_csv = tmp_path / "plc_terms.csv"
    session.export_cable_terminations(term_csv)
    rows = _read_csv_rows(term_csv)

    w101_rows = {row["conductor"]: row for row in rows if row["cable"] == "W101"}
    assert (w101_rows["G"]["panel_terminal"], w101_rows["G"]["field_terminal"]) == (
        "DRIVE99 PE",
        "MOTOR99 frame",
    )
    assert (w101_rows["SH"]["panel_terminal"], w101_rows["SH"]["field_terminal"]) == (
        "DRIVE99 PE / EMC shield clamp",
        "MOTOR99 frame",
    )

    w102_rows = {row["conductor"]: row for row in rows if row["cable"] == "W102"}
    assert w102_rows["2A"]["panel_terminal"] == "VFD1 spare, coiled and taped"
    assert w102_rows["2A"]["field_terminal"] == FIELD_CUT_BACK
    assert w102_rows["2B"]["panel_terminal"] == SPARE_END
    assert w102_rows["2B"]["field_terminal"] == SPARE_END
    assert w102_rows["SH"]["field_terminal"] == FIELD_CUT_BACK


@pytest.mark.parametrize(
    ("standard", "drive_old", "panel_collide", "door_old", "door_collide"),
    [
        ("IEC", "U1", "KS1", "S0", "P1"),
        ("NEMA", "VFD1", "SR1", "ES1", "HMI1"),
    ],
)
def test_rename_into_colliding_layout_tag_rejected_without_partial_mutation(
    tmp_path: Path,
    standard: str,
    drive_old: str,
    panel_collide: str,
    door_old: str,
    door_collide: str,
) -> None:
    session = Session.open(EX_02)
    if standard == "NEMA":
        session.convert_standard("NEMA", out=tmp_path / f"02_{standard.lower()}.pcad.yaml")
    session.propose_cables()

    # Confirm the collision target is NOT on the source schematic sheet, only on the layout sheet
    assert not any(c.id == panel_collide for c in session.sheet("power").components)
    assert any(c.id == panel_collide for c in session.sheet("enclosure").components)
    assert not any(c.id == door_collide for c in session.sheet("control").components)
    assert any(c.id == door_collide for c in session.sheet("door").components)

    before = _project_dump(session)
    undo_depth = len(session._undo)

    # Panel footprint collision via Session API
    with pytest.raises(ValueError, match=f"enclosure already has {panel_collide}"):
        session.rename_component(drive_old, panel_collide, sheet_id="power")
    assert _project_dump(session) == before
    assert len(session._undo) == undo_depth

    # Door footprint collision via Session API
    with pytest.raises(ValueError, match=f"door already has {door_collide}"):
        session.rename_component(door_old, door_collide, sheet_id="control")
    assert _project_dump(session) == before
    assert len(session._undo) == undo_depth

    # Direct core call (no Session rollback wrapper) must also leave zero partial mutation
    with pytest.raises(ValueError, match=f"enclosure already has {panel_collide}"):
        rename_component(session.project, session.sheet("power"), drive_old, panel_collide)
    assert _project_dump(session) == before


def test_multi_representation_rename_stays_conservative_and_child_parent_follows() -> None:
    # 1. Split contactor K1 exists on power, control, and enclosure.
    # Renaming only power's K1 must leave control's K1 and enclosure's K1 untouched.
    session = Session.open(EX_02)
    session.rename_component("K1", "K99", sheet_id="power")
    assert "K99" in {c.id for c in session.sheet("power").components}
    assert "K1" in {c.id for c in session.sheet("control").components}
    assert "K1" in {c.id for c in session.sheet("enclosure").components}
    assert "K99" not in {c.id for c in session.sheet("enclosure").components}

    # 2. Coil + child contact using parent property + layout footprint:
    # Renaming the unique coil K1 updates schematic K1, child parent, and layout footprint.
    simple = Session.create("CoilChild")
    simple.place("iec.contactors.coil", ref="K1", x=40, y=40, sheet_id="main")
    simple.assign_part("K1", "100-C09D10", manufacturer="Allen-Bradley")
    simple.place(
        "iec.contactors.aux_no",
        ref="K1-13",
        x=100,
        y=40,
        sheet_id="main",
        properties={"parent": "K1"},
    )
    simple.add_sheet("panel", title="Panel", kind="panel_layout", make_active=False)
    k1_props = dict(simple.sheet("main").component("K1").properties)
    simple.sheet("panel").components.append(
        Component(id="K1", library_id="iec.contactors.coil", x=50.0, y=50.0, properties=k1_props)
    )

    before = _project_dump(simple)
    simple.rename_component("K1", "KM9", sheet_id="main")
    assert "KM9" in {c.id for c in simple.sheet("main").components}
    assert simple.sheet("main").component("K1-13").properties.get("parent") == "KM9"
    assert "KM9" in {c.id for c in simple.sheet("panel").components}
    assert "K1" not in {c.id for c in simple.sheet("panel").components}
    assert simple.undo()
    assert _project_dump(simple) == before
    assert simple.redo()
    assert "KM9" in {c.id for c in simple.sheet("panel").components}


def test_gui_rename_device_and_undo_redo_updates_layout_bom_and_cables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

    from panelcad.gui.canvas_items import ComponentItem
    from panelcad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    session = Session.open(EX_02)
    session.propose_cables()
    session.set_active_sheet("power")
    baseline = _project_dump(session)

    window = MainWindow(session)
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    try:
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a, **_kw: ("DRIVE99", True)))
        window.rename_device("U1")
        app.processEvents()

        assert "DRIVE99" in {c.id for c in session.sheet("power").components}
        assert "DRIVE99" in {c.id for c in session.sheet("enclosure").components}
        assert "U1" not in {c.id for c in session.sheet("enclosure").components}
        assert session.audit_schematic_panel() == []

        w1 = next(c for c in session.project.cables if c.tag == "-W1")
        lands = {a.id: a for a in w1.assignments}
        assert lands["G"].panel_terminal == "DRIVE99 PE"
        assert lands["SH"].panel_terminal == "DRIVE99 PE / EMC shield clamp"

        # Switch to enclosure sheet and confirm rendered canvas items show DRIVE99
        window._switch_sheet("enclosure")
        app.processEvents()
        canvas_ids = {
            item.component_id
            for item in window.canvas.scene.items()
            if isinstance(item, ComponentItem)
        }
        assert "DRIVE99" in canvas_ids
        assert "U1" not in canvas_ids

        # Attempt colliding rename from power sheet; warning shown, zero mutation
        warnings: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            staticmethod(lambda _parent, _title, text: warnings.append(str(text))),
        )
        window._switch_sheet("power")
        app.processEvents()
        after_rename = _project_dump(session)
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a, **_kw: ("KS1", True)))
        window.rename_device("DRIVE99")
        app.processEvents()
        assert warnings and "enclosure already has KS1" in warnings[-1]
        assert _project_dump(session) == after_rename

        # GUI Undo restores schematic, layout, BOM, and cables atomically
        window.undo_edit()
        app.processEvents()
        assert _project_dump(session) == baseline
        assert "U1" in {c.id for c in session.sheet("enclosure").components}

        # GUI Redo reapplies schematic, layout, BOM, and cables atomically
        window.redo_edit()
        app.processEvents()
        assert _project_dump(session) == after_rename
        assert "DRIVE99" in {c.id for c in session.sheet("enclosure").components}
    finally:
        window.close()
        app.processEvents()
