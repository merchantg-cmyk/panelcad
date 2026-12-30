"""Regression tests for synchronizing cable conductor wire numbers with wire edits."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.core.cables import COLOR_UNSET, SPARE_END, termination_rows
from panelcad.core.models import Cable, CableConductor
from panelcad.core.wire_numbering import assign_wire_numbers
from panelcad.render.print_package import extract_pdf_text

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_02 = REPO_ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"


def _project_dump(session: Session) -> dict:
    return session.project.model_dump(mode="python")


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _cable_by_tag(session: Session, tag: str) -> Cable:
    return next(cable for cable in session.project.cables if cable.tag == tag)


@pytest.mark.parametrize(
    ("standard", "motor_tag", "ctrl_tag"),
    [
        ("IEC", "-W1", "-W2"),
        ("NEMA", "W101", "W102"),
    ],
)
def test_set_wire_spec_syncs_motor_and_control_cables_iec_and_nema(
    tmp_path: Path,
    standard: str,
    motor_tag: str,
    ctrl_tag: str,
) -> None:
    session = Session.open(EX_02)
    if standard == "NEMA":
        session.convert_standard("nema", out=tmp_path / "02_nema.pcad.yaml")
    session.propose_cables()

    baseline_dump = _project_dump(session)
    undo_depth = len(session._undo)
    unrelated_before = {
        cable.tag: cable.model_dump(mode="python")
        for cable in session.project.cables
        if cable.tag not in {motor_tag, ctrl_tag}
    }
    motor_before = _cable_by_tag(session, motor_tag)
    motor_lands_before = {land.id: land.model_dump(mode="python") for land in motor_before.assignments}
    ctrl_before = _cable_by_tag(session, ctrl_tag)
    ctrl_lands_before = {land.id: land.model_dump(mode="python") for land in ctrl_before.assignments}

    assert motor_lands_before["1"]["wire_id"] == "w7"
    assert motor_lands_before["1"]["wire_number"] == "7"
    assert ctrl_lands_before["2"]["wire_id"] == "w44"
    assert ctrl_lands_before["2"]["wire_number"] == "301"

    session.set_wire_spec("w7", sheet_id="power", number="77")
    after_motor_dump = _project_dump(session)
    session.set_wire_spec("w44", sheet_id="io", number="901")
    after_both_dump = _project_dump(session)

    assert len(session._undo) == undo_depth + 2

    motor_after = _cable_by_tag(session, motor_tag)
    motor_lands = {land.id: land for land in motor_after.assignments}
    assert motor_lands["1"].wire_number == "77"
    assert motor_lands["2"].wire_number == "8"
    assert motor_lands["3"].wire_number == "9"
    assert motor_lands["1"].panel_terminal == motor_lands_before["1"]["panel_terminal"]
    assert motor_lands["1"].field_terminal == motor_lands_before["1"]["field_terminal"]
    assert motor_lands["G"].model_dump(mode="python") == motor_lands_before["G"]
    assert motor_lands["SH"].model_dump(mode="python") == motor_lands_before["SH"]

    ctrl_after = _cable_by_tag(session, ctrl_tag)
    ctrl_lands = {land.id: land for land in ctrl_after.assignments}
    assert ctrl_lands["1"].wire_number == "201"
    assert ctrl_lands["2"].wire_number == "901"
    assert ctrl_lands["2"].panel_terminal == ctrl_lands_before["2"]["panel_terminal"]
    assert ctrl_lands["2"].field_terminal == ctrl_lands_before["2"]["field_terminal"]
    assert ctrl_lands["3"].model_dump(mode="python") == ctrl_lands_before["3"]
    assert ctrl_lands["3"].spare is True
    assert ctrl_lands["3"].panel_terminal == SPARE_END
    assert ctrl_lands["3"].field_terminal == SPARE_END
    assert ctrl_lands["3"].wire_number == ""

    # Unrelated cables stay completely unchanged
    unrelated_after = {
        cable.tag: cable.model_dump(mode="python")
        for cable in session.project.cables
        if cable.tag not in {motor_tag, ctrl_tag}
    }
    assert unrelated_after == unrelated_before

    # Exported cable schedule CSV reflects updated wire numbers
    sched_csv = tmp_path / f"{standard.lower()}_cable_schedule.csv"
    session.export_cable_schedule(sched_csv)
    sched_rows = {row["cable"]: row for row in _read_csv_rows(sched_csv)}
    assert sched_rows[motor_tag]["wire_numbers"] == "77,8,9"
    assert sched_rows[ctrl_tag]["wire_numbers"] == "201,901"

    # Termination rows and exported CSV reflect updated wire numbers and intact spares
    term_rows = termination_rows(session.project)
    motor_term_1 = next(
        row for row in term_rows if row["cable"] == motor_tag and row["conductor"] == "1"
    )
    ctrl_term_2 = next(
        row for row in term_rows if row["cable"] == ctrl_tag and row["conductor"] == "2"
    )
    assert motor_term_1["wire_number"] == "77"
    assert ctrl_term_2["wire_number"] == "901"
    spare_rows = [row for row in term_rows if row["spare"] == "yes"]
    assert spare_rows
    for row in spare_rows:
        assert row["panel_terminal"] == SPARE_END
        assert row["field_terminal"] == SPARE_END
        assert row["wire_number"] == ""

    term_csv = tmp_path / f"{standard.lower()}_terminations.csv"
    session.export_cable_terminations(term_csv)
    assert _read_csv_rows(term_csv) == term_rows

    # Cable schedule PDF export succeeds and contains the updated numbers
    pdf_path = tmp_path / f"{standard.lower()}_cable_schedule.pdf"
    session.export_cable_schedule_pdf(pdf_path)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 0
    pdf_text = extract_pdf_text(pdf_path)
    assert "77" in pdf_text
    assert "901" in pdf_text
    assert "301" not in pdf_text

    # Undo/Redo round trip restores exact prior and edited serializations
    assert session.undo()
    assert _project_dump(session) == after_motor_dump
    assert _cable_by_tag(session, ctrl_tag).assignments[1].wire_number == "301"
    assert _cable_by_tag(session, motor_tag).assignments[0].wire_number == "77"

    assert session.undo()
    assert _project_dump(session) == baseline_dump
    restored_csv = tmp_path / f"{standard.lower()}_restored_schedule.csv"
    session.export_cable_schedule(restored_csv)
    restored_rows = {row["cable"]: row for row in _read_csv_rows(restored_csv)}
    assert restored_rows[motor_tag]["wire_numbers"] == "7,8,9"
    assert restored_rows[ctrl_tag]["wire_numbers"] == "201,301"

    assert session.redo()
    assert _project_dump(session) == after_motor_dump
    assert session.redo()
    assert _project_dump(session) == after_both_dump


def test_number_wires_overwrite_split_feedthrough_and_direct_assign_sync_cables() -> None:
    session = Session.open(EX_02)
    session.propose_cables()

    session.set_wire_spec("w7", sheet_id="power", locked=False)
    session.set_wire_spec("w44", sheet_id="io", locked=False)
    assert _cable_by_tag(session, "-W1").assignments[0].wire_number == "7"
    assert _cable_by_tag(session, "-W2").assignments[1].wire_number == "301"

    before_renumber = _project_dump(session)
    undo_depth = len(session._undo)
    result = session.number_wires(overwrite=True)
    assert result["assigned"] >= 2
    assert len(session._undo) == undo_depth + 1

    w7_new = session.find_wire(wire_id="w7", sheet_id="power").number
    w44_new = session.find_wire(wire_id="w44", sheet_id="io").number
    assert w7_new == "101"
    assert w44_new == "302"
    assert _cable_by_tag(session, "-W1").assignments[0].wire_number == "101"
    assert _cable_by_tag(session, "-W1").assignments[1].wire_number == "8"
    assert _cable_by_tag(session, "-W1").assignments[2].wire_number == "9"
    assert _cable_by_tag(session, "-W2").assignments[1].wire_number == "302"

    after_renumber = _project_dump(session)
    assert session.undo()
    assert _project_dump(session) == before_renumber
    assert session.redo()
    assert _project_dump(session) == after_renumber

    # set_wire_numbering(split_feedthrough=True) releases and renumbers feed-through wires
    split_session = Session.open(EX_02)
    split_session.propose_cables()
    split_session.set_wire_spec("w44", sheet_id="io", locked=False)
    before_split = _project_dump(split_session)
    split_session.set_wire_numbering(split_feedthrough=True)
    assert split_session.find_wire(wire_id="w44", sheet_id="io").number == "302"
    assert _cable_by_tag(split_session, "-W2").assignments[1].wire_number == "302"
    assert split_session.undo()
    assert _project_dump(split_session) == before_split

    # Direct core assign_wire_numbers call also synchronizes cable conductors
    direct = Session.open(EX_02)
    direct.propose_cables()
    direct.find_wire(wire_id="w7", sheet_id="power").number_locked = False
    assign_wire_numbers(direct.project, direct.catalog, mode="full", overwrite=True)
    assert direct.find_wire(wire_id="w7", sheet_id="power").number == "101"
    assert _cable_by_tag(direct, "-W1").assignments[0].wire_number == "101"


def test_clear_wire_number_auto_renumber_and_net_fallback_sync_cables(tmp_path: Path) -> None:
    session = Session.open(EX_02)
    session.propose_cables()

    before_clear = _project_dump(session)
    undo_depth = len(session._undo)
    cleared = session.set_wire_spec("w8", sheet_id="power", number="")
    assert cleared.number == "101"
    assert cleared.number_locked is False
    assert len(session._undo) == undo_depth + 1
    assert _cable_by_tag(session, "-W1").assignments[1].wire_number == "101"

    sched_csv = tmp_path / "cleared_schedule.csv"
    session.export_cable_schedule(sched_csv)
    sched_rows = {row["cable"]: row for row in _read_csv_rows(sched_csv)}
    assert sched_rows["-W1"]["wire_numbers"] == "7,101,9"

    after_clear = _project_dump(session)
    assert session.undo()
    assert _project_dump(session) == before_clear
    assert session.redo()
    assert _project_dump(session) == after_clear

    # Clearing while locked blank falls back to wire.net, then follows a later number edit
    session.set_wire_spec("w9", sheet_id="power", number="", locked=True)
    w9 = session.find_wire(wire_id="w9", sheet_id="power")
    assert w9.number == ""
    assert w9.net == "VFD_W"
    assert _cable_by_tag(session, "-W1").assignments[2].wire_number == "VFD_W"

    session.set_wire_spec("w9", sheet_id="power", number="99")
    assert _cable_by_tag(session, "-W1").assignments[2].wire_number == "99"


def test_customized_conductor_isolation_color_gauge_and_empty_sheet_matching() -> None:
    session = Session.open(EX_02)
    session.propose_cables()

    w1 = _cable_by_tag(session, "-W1")
    orig_gauge = w1.gauge
    custom_rows = [land.model_dump(mode="python") for land in w1.assignments]
    # Customize cond 1 to an arbitrary label, and cond 2 to match w8.net ("VFD_V")
    custom_rows[0]["wire_number"] = "CUSTOM-U"
    custom_rows[1]["wire_number"] = "VFD_V"
    session.assign_cable_conductors("-W1", custom_rows)

    # Editing w7 leaves customized cond 1 alone
    session.set_wire_spec("w7", sheet_id="power", number="77")
    assert _cable_by_tag(session, "-W1").assignments[0].wire_number == "CUSTOM-U"

    # Clearing w8 (auto-numbering assigns "101") must NOT clobber customized "VFD_V"
    w8 = session.set_wire_spec("w8", sheet_id="power", number="")
    assert w8.number == "101"
    assert _cable_by_tag(session, "-W1").assignments[1].wire_number == "VFD_V"

    # Uncustomized cond 3 still follows w9
    session.set_wire_spec("w9", sheet_id="power", number="99")
    assert _cable_by_tag(session, "-W1").assignments[2].wire_number == "99"

    # Color and gauge edits on a cable wire do NOT overwrite conductor color or cable gauge
    session.set_wire_spec("w9", sheet_id="power", color="BLK", gauge="#10")
    w1_after = _cable_by_tag(session, "-W1")
    assert w1_after.gauge == orig_gauge
    assert w1_after.assignments[2].color == ""
    row_w1 = next(row for row in session.cable_rows() if row["cable"] == "-W1")
    assert row_w1["color"] == COLOR_UNSET

    # Failed set_wire_spec call leaves no partial changes and pushes no undo step
    before_fail = _project_dump(session)
    undo_depth = len(session._undo)
    with pytest.raises(KeyError):
        session.set_wire_spec("w9999", sheet_id="power", number="555")
    assert _project_dump(session) == before_fail
    assert len(session._undo) == undo_depth

    # Empty land.sheet matches only when wire_id is unique across the project
    s_unique = Session.create("SheetMatch")
    s_unique.place("iec.terminals.x_2p5", ref="X1-1", x=40, y=40, properties={"strip": "X1", "terminal": "1"}, snap=False)
    s_unique.place("iec.operators.limit_no", ref="S1", x=160, y=40, snap=False)
    wire_a = s_unique.wire("X1-1.B", "S1.13", wire_id="w_shared", number="10")
    s_unique.project.cables.append(
        Cable(
            tag="-W1",
            to_device="S1",
            assignments=[
                CableConductor(
                    id="1",
                    panel_terminal="X1-1",
                    field_terminal="S1.13",
                    sheet="",
                    wire_id="w_shared",
                    wire_number="10",
                    role="signal",
                )
            ],
        )
    )
    assert wire_a.id == "w_shared"
    s_unique.set_wire_spec("w_shared", sheet_id="main", number="20")
    assert s_unique.project.cables[0].assignments[0].wire_number == "20"

    # Now introduce a duplicate wire_id on a second sheet: empty land.sheet must NOT match
    s_unique.add_sheet("extra", title="Extra", kind="schematic", make_active=False)
    s_unique.place("iec.terminals.x_2p5", ref="X2-1", x=40, y=40, sheet_id="extra", properties={"strip": "X2", "terminal": "1"}, snap=False)
    s_unique.place("iec.operators.limit_no", ref="S2", x=160, y=40, sheet_id="extra", snap=False)
    wire_b = s_unique.wire("X2-1.B", "S2.13", sheet_id="extra", number="20")
    wire_b.id = "w_shared"

    s_unique.set_wire_spec("w_shared", sheet_id="main", number="30")
    assert s_unique.project.cables[0].assignments[0].wire_number == "20"

    # When land.sheet is explicitly set, exact (sheet, wire_id) still matches only that sheet
    s_unique.project.cables[0].assignments[0].sheet = "main"
    s_unique.project.cables[0].assignments[0].wire_number = "30"
    s_unique.set_wire_spec("w_shared", sheet_id="extra", number="40")
    assert s_unique.project.cables[0].assignments[0].wire_number == "30"
    s_unique.set_wire_spec("w_shared", sheet_id="main", number="50")
    assert s_unique.project.cables[0].assignments[0].wire_number == "50"


def test_agent_cli_and_gui_wire_number_edits_sync_cables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QApplication, QInputDialog
    from typer.testing import CliRunner

    from panelcad.cli.main import app as cli_app
    from panelcad.gui.main_window import MainWindow

    # 1. JSONL Agent API
    session = Session.open(EX_02)
    session.propose_cables()
    agent = Agent()
    agent.session = session

    res = agent.handle(
        {"id": 1, "op": "set_wire_spec", "wire_id": "w7", "sheet": "power", "number": "77"}
    )
    assert res["ok"], res
    sched = agent.handle({"id": 2, "op": "cable_schedule"})
    assert sched["ok"], sched
    w1_row = next(row for row in sched["result"]["rows"] if row["cable"] == "-W1")
    assert w1_row["wire_numbers"] == "77,8,9"

    # 2. CLI electrical set-wire
    proj_path = tmp_path / "cli_job.pcad.yaml"
    session.save(proj_path)
    cli_res = CliRunner().invoke(
        cli_app,
        ["electrical", "set-wire", str(proj_path), "--id", "w44", "--sheet", "io", "--number", "901"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    reloaded = Session.open(proj_path)
    assert _cable_by_tag(reloaded, "-W2").assignments[1].wire_number == "901"

    # 3. GUI edit_wire_number + Undo/Redo
    app = QApplication.instance() or QApplication([])
    gui_session = Session.open(EX_02)
    gui_session.propose_cables()
    gui_session.set_active_sheet("power")
    baseline = _project_dump(gui_session)

    window = MainWindow(gui_session)
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    try:
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a, **_kw: ("77", True)))
        window.edit_wire_number("w7")
        app.processEvents()

        assert gui_session.find_wire(wire_id="w7", sheet_id="power").number == "77"
        assert _cable_by_tag(gui_session, "-W1").assignments[0].wire_number == "77"
        after_edit = _project_dump(gui_session)

        window.undo_edit()
        app.processEvents()
        assert _project_dump(gui_session) == baseline
        assert _cable_by_tag(gui_session, "-W1").assignments[0].wire_number == "7"

        window.redo_edit()
        app.processEvents()
        assert _project_dump(gui_session) == after_edit
        assert _cable_by_tag(gui_session, "-W1").assignments[0].wire_number == "77"
    finally:
        window.close()
        app.processEvents()
