"""Regression tests for cleaning up orphaned jumper IDs when terminals are deleted."""

from __future__ import annotations

import csv
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from PySide6.QtWidgets import QApplication

from panelcad import Session
from panelcad.core.jumper import jumper_runs
from panelcad.core.terminal_strip import layout_terminal_strip, remove_strip_component
from panelcad.gui.main_window import MainWindow
from panelcad.gui.strip_canvas import StripBlockItem
from panelcad.io.bom import grouped_rows, instance_rows
from panelcad.io.vendor_strip.xmlcheck import (
    PHOENIX_NS,
    WAGO_NS,
    validate_phoenix_xml,
    validate_wago_xml,
)
from panelcad.io.yaml_format import dump_project


def _qt_app() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def _bom_jumper_rows(session: Session) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    grouped = [
        row
        for row in grouped_rows(session.project, session.catalog)
        if row["category"] == "connection.jumper"
    ]
    instances = [
        row
        for row in instance_rows(session.project, session.catalog)
        if row["category"] == "connection.jumper"
    ]
    return grouped, instances


def _assert_model_and_bom_jumpers(
    session: Session,
    strip: str,
    expected_terminal_jumpers: dict[str, str],
    expected_jumper_ids: set[str],
    *,
    expected_bom_jumper_ids: set[str] | None = None,
) -> None:
    expected_bom = expected_jumper_ids if expected_bom_jumper_ids is None else expected_bom_jumper_ids
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if comp.id not in expected_terminal_jumpers:
                continue
            want = expected_terminal_jumpers[comp.id]
            if want:
                assert comp.properties.get("jumper") == want, (sheet.id, comp.id, comp.properties)
            else:
                assert "jumper" not in comp.properties, (sheet.id, comp.id, comp.properties)

    strip_rows = [row for row in session.terminal_strip_rows() if row["strip"] == strip]
    assert {row["ref"]: row["jumper"] for row in strip_rows} == expected_terminal_jumpers

    layout = layout_terminal_strip(session.project, session.catalog, strip)
    term_items = [item for item in layout["items"] if item["kind"] == "terminal"]
    assert {item["ref"]: item["jumper"] for item in term_items} == expected_terminal_jumpers
    assert {jumper["id"] for jumper in layout["jumpers"]} == expected_jumper_ids

    runs = jumper_runs(session.project, session.catalog, strip)
    assert {run["id"] for run in runs} == expected_jumper_ids

    grouped, instances = _bom_jumper_rows(session)
    assert {row["ref"] for row in instances} == expected_bom
    if not expected_bom:
        assert grouped == []
    else:
        assert grouped


def _assert_vendor_exports(
    session: Session,
    tmp_path: Path,
    strip: str,
    expected_terminal_jumpers: dict[str, str],
    expected_jumper_ids: set[str],
    *,
    prefix: str,
    forbidden_jumper_ids: set[str] = frozenset(),
) -> dict[str, Path]:
    phoenix_csv = tmp_path / f"{prefix}_{strip}_phoenix.csv"
    phoenix_xml = tmp_path / f"{prefix}_{strip}_phoenix.xml"
    wago_csv = tmp_path / f"{prefix}_{strip}_wago.csv"
    wago_xml = tmp_path / f"{prefix}_{strip}_wago.xml"
    wmc_csv = tmp_path / f"{prefix}_{strip}_weidmueller.csv"

    session.export_terminal_strip(phoenix_csv, strip, "phoenix")
    session.export_terminal_strip(phoenix_xml, strip, "clipx")
    session.export_terminal_strip(wago_csv, strip, "wago")
    session.export_terminal_strip(wago_xml, strip, "wago")
    session.export_terminal_strip(wmc_csv, strip, "weidmueller")

    for csv_path in (phoenix_csv, wago_csv):
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        term_rows = {row["Tag"]: row for row in rows if row["Accessory"] == ""}
        assert set(term_rows) == set(expected_terminal_jumpers)
        for tag, want in expected_terminal_jumpers.items():
            assert term_rows[tag]["Jumper"] == want, (csv_path.name, tag, term_rows[tag])
        jumper_rows = [row for row in rows if row["Accessory"] == "jumper"]
        assert {row["Tag"] for row in jumper_rows} == expected_jumper_ids
        assert {row["Jumper"] for row in jumper_rows} == expected_jumper_ids
        for forbidden in forbidden_jumper_ids:
            assert all(row["Jumper"] != forbidden for row in rows), (csv_path.name, rows)
            assert all(row["Tag"] != forbidden for row in jumper_rows), (csv_path.name, rows)

    for xml_path, ns, validator in (
        (phoenix_xml, PHOENIX_NS, validate_phoenix_xml),
        (wago_xml, WAGO_NS, validate_wago_xml),
    ):
        assert validator(xml_path) == []
        root = ET.parse(xml_path).getroot()
        items = list(root.findall(f"{{{ns}}}TerminalStrip/{{{ns}}}Item"))
        term_jumpers: dict[str, str] = {}
        xml_jumper_tags: set[str] = set()
        for item in items:
            kind = item.findtext(f"{{{ns}}}Kind") or ""
            tag = item.findtext(f"{{{ns}}}Tag") or ""
            jumper_text = item.findtext(f"{{{ns}}}Jumper") or ""
            if kind == "terminal":
                term_jumpers[tag] = jumper_text
            elif kind == "jumper":
                xml_jumper_tags.add(tag)
                assert jumper_text == tag
            for forbidden in forbidden_jumper_ids:
                assert jumper_text != forbidden, (xml_path.name, tag, jumper_text)
        assert term_jumpers == expected_terminal_jumpers
        assert xml_jumper_tags == expected_jumper_ids

    with wmc_csv.open("r", encoding="utf-8", newline="") as handle:
        wmc_rows = list(csv.reader(handle, delimiter=";"))
    by_tag = {row[1]: row for row in wmc_rows}
    for tag, want in expected_terminal_jumpers.items():
        assert tag in by_tag
        tokens = by_tag[tag][2].split()
        if want:
            assert want in tokens, (wmc_csv.name, tag, by_tag[tag])
        for forbidden in forbidden_jumper_ids:
            assert forbidden not in tokens, (wmc_csv.name, tag, by_tag[tag])
    for jid in expected_jumper_ids:
        assert jid in by_tag, (wmc_csv.name, jid, wmc_rows)
    for forbidden in forbidden_jumper_ids:
        assert forbidden not in by_tag, (wmc_csv.name, forbidden, wmc_rows)

    return {
        "phoenix_csv": phoenix_csv,
        "phoenix_xml": phoenix_xml,
        "wago_csv": wago_csv,
        "wago_xml": wago_xml,
        "wmc_csv": wmc_csv,
    }


def _make_two_terminal_session(
    standard: str,
    strip: str,
    library_id: str,
    *,
    open_strip: bool = False,
    with_panel: bool = False,
) -> Session:
    session = Session.create(f"Two terminal {standard} {strip}")
    session.set_title_block(standard=standard)
    session.place(library_id, ref=f"{strip}-1", x=40.0, y=20.0, snap=False)
    session.place(library_id, ref=f"{strip}-2", x=40.0, y=50.0, snap=False)
    pb_lib = "iec.operators.pb_no" if standard == "IEC" else "nema.operators.pb_no"
    pb_pin = "14" if standard == "IEC" else "4"
    session.place(pb_lib, ref="S1", x=10.0, y=20.0, snap=False)
    session.set_wire_numbering(enabled=False)
    session.wire(f"S1.{pb_pin}", f"{strip}-1.A", number="201")
    session.jumper_terminals([f"{strip}-1", f"{strip}-2"])
    if with_panel:
        session.add_sheet("panel", title="Panel", kind="panel_layout", make_active=False)
    if open_strip:
        session.open_terminal_strip(strip)
    return session


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("standard", "strip", "library_id", "open_strip"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5", False),
        ("IEC", "X1", "iec.terminals.phoenix_ut_2p5", True),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5", False),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5", True),
    ],
)
def test_delete_strip_component_clears_orphan_jumper_with_single_step_undo_redo(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
    open_strip: bool,
) -> None:
    session = _make_two_terminal_session(standard, strip, library_id, open_strip=open_strip)
    t1, t2 = f"{strip}-1", f"{strip}-2"

    # Before deletion, J1 is live in the model, BOM, and all vendor exports.
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    _assert_vendor_exports(session, tmp_path, strip, {t1: "J1", t2: "J1"}, {"J1"}, prefix="before")

    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())

    removed = session.delete_strip_component(t2)
    assert removed["ref"] == t2
    assert len(session.undo_command_names()) == undo_depth + 1
    assert all(comp.id != t2 for sheet in session.project.sheets for comp in sheet.components)

    # Orphan J1 is gone from model, BOM, and all Phoenix/WAGO/Weidmuller CSV and XML exports.
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    exports = _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="after",
        forbidden_jumper_ids={"J1"},
    )
    phoenix_lines = exports["phoenix_csv"].read_text(encoding="utf-8").splitlines()
    t1_line = next(line for line in phoenix_lines if f",{t1}," in line)
    if library_id in {"iec.terminals.x_2p5", "nema.terminals.x_2p5"}:
        assert t1_line.endswith(f",{t1},3044076,201,,,")
    else:
        assert t1_line.endswith(",201,,,")

    after_yaml = dump_project(session.project)

    # Single-step Undo restores both the deleted terminal and the J1 jumper everywhere.
    assert session.undo() is True
    assert len(session.undo_command_names()) == undo_depth
    assert dump_project(session.project) == before_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    _assert_vendor_exports(session, tmp_path, strip, {t1: "J1", t2: "J1"}, {"J1"}, prefix="undo")

    # Single-step Redo deletes the terminal and clears the orphan J1 again.
    assert session.redo() is True
    assert len(session.undo_command_names()) == undo_depth + 1
    assert dump_project(session.project) == after_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="redo",
        forbidden_jumper_ids={"J1"},
    )


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("standard", "strip", "library_id"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5"),
    ],
)
def test_delete_first_terminal_of_pair_clears_orphan_on_second(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
) -> None:
    session = _make_two_terminal_session(standard, strip, library_id, open_strip=True)
    t1, t2 = f"{strip}-1", f"{strip}-2"

    undo_depth = len(session.undo_command_names())
    session.delete_strip_component(t1)
    assert len(session.undo_command_names()) == undo_depth + 1
    _assert_model_and_bom_jumpers(session, strip, {t2: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t2: ""},
        set(),
        prefix="del_first",
        forbidden_jumper_ids={"J1"},
    )

    assert session.undo() is True
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    assert session.redo() is True
    _assert_model_and_bom_jumpers(session, strip, {t2: ""}, set())


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("standard", "strip", "library_id"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5"),
    ],
)
def test_core_remove_strip_component_clears_orphan_jumper(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
) -> None:
    session = _make_two_terminal_session(standard, strip, library_id, open_strip=True)
    t1, t2 = f"{strip}-1", f"{strip}-2"
    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())

    with session.command(f"remove {t2}"):
        remove_strip_component(session, t2)

    assert len(session.undo_command_names()) == undo_depth + 1
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="core_remove",
        forbidden_jumper_ids={"J1"},
    )

    assert session.undo() is True
    assert dump_project(session.project) == before_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    _assert_vendor_exports(session, tmp_path, strip, {t1: "J1", t2: "J1"}, {"J1"}, prefix="core_undo")

    assert session.redo() is True
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="core_redo",
        forbidden_jumper_ids={"J1"},
    )


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("standard", "strip", "library_id"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5"),
    ],
)
def test_session_delete_component_clears_orphan_and_preserves_panel_copy_delete(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
) -> None:
    session = _make_two_terminal_session(
        standard,
        strip,
        library_id,
        open_strip=True,
        with_panel=True,
    )
    t1, t2 = f"{strip}-1", f"{strip}-2"

    # Deleting only the panel footprint copy must not disturb the schematic jumper.
    panel = next(sheet for sheet in session.project.sheets if sheet.kind == "panel_layout")
    session.delete_component(t2, sheet_id=panel.id)
    assert session.project.sheet("main").component(t1).properties.get("jumper") == "J1"
    assert session.project.sheet("main").component(t2).properties.get("jumper") == "J1"
    assert session.undo() is True

    # Deleting the schematic terminal clears orphan J1 on schematic and panel copies.
    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())
    session.delete_component(t2, sheet_id="main")
    assert len(session.undo_command_names()) == undo_depth + 1
    assert all(comp.id != t2 for comp in session.project.sheet("main").components)

    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    assert "jumper" not in session.project.sheet(panel.id).component(t1).properties
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="del_comp",
        forbidden_jumper_ids={"J1"},
    )
    after_yaml = dump_project(session.project)

    assert session.undo() is True
    assert len(session.undo_command_names()) == undo_depth
    assert dump_project(session.project) == before_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    _assert_vendor_exports(session, tmp_path, strip, {t1: "J1", t2: "J1"}, {"J1"}, prefix="del_comp_undo")

    assert session.redo() is True
    assert len(session.undo_command_names()) == undo_depth + 1
    assert dump_project(session.project) == after_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="del_comp_redo",
        forbidden_jumper_ids={"J1"},
    )


@pytest.mark.parametrize(
    ("standard", "strip", "library_id"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5"),
    ],
)
def test_delete_sheet_clears_cross_sheet_orphan_jumper_with_undo_redo(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
) -> None:
    session = Session.create(f"Cross sheet {standard} {strip}")
    session.set_title_block(standard=standard)
    session.add_sheet("sheet2", title="Page 2", kind="schematic", make_active=False)
    t1, t2 = f"{strip}-1", f"{strip}-2"
    session.place(library_id, ref=t1, x=40.0, y=20.0, sheet_id="main", snap=False)
    session.place(library_id, ref=t2, x=40.0, y=20.0, sheet_id="sheet2", snap=False)
    session.jumper_terminals([t1, t2])

    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())

    session.delete_sheet("sheet2")
    assert len(session.undo_command_names()) == undo_depth + 1
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="del_sheet",
        forbidden_jumper_ids={"J1"},
    )
    after_yaml = dump_project(session.project)

    assert session.undo() is True
    assert dump_project(session.project) == before_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: "J1", t2: "J1"}, {"J1"})
    _assert_vendor_exports(session, tmp_path, strip, {t1: "J1", t2: "J1"}, {"J1"}, prefix="del_sheet_undo")

    assert session.redo() is True
    assert dump_project(session.project) == after_yaml
    _assert_model_and_bom_jumpers(session, strip, {t1: ""}, set())
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {t1: ""},
        set(),
        prefix="del_sheet_redo",
        forbidden_jumper_ids={"J1"},
    )


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("standard", "strip", "library_id", "delete_index", "via"),
    [
        ("IEC", "X1", "iec.terminals.phoenix_ut_2p5", 3, "delete_strip_component"),
        ("IEC", "X1", "iec.terminals.phoenix_ut_2p5", 2, "delete_component"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5", 3, "delete_strip_component"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5", 2, "delete_component"),
    ],
)
def test_three_terminal_jumper_keeps_valid_jumper_when_one_deleted(
    tmp_path: Path,
    standard: str,
    strip: str,
    library_id: str,
    delete_index: int,
    via: str,
) -> None:
    session = Session.create(f"Three terminal {standard} {strip}")
    session.set_title_block(standard=standard)
    refs = [f"{strip}-1", f"{strip}-2", f"{strip}-3"]
    for idx, ref in enumerate(refs, start=1):
        session.place(library_id, ref=ref, x=40.0, y=20.0 * idx, snap=False)
    session.jumper_terminals([refs[0], refs[-1]])
    session.open_terminal_strip(strip)

    initial_runs = jumper_runs(session.project, session.catalog, strip)
    assert len(initial_runs) == 1
    assert initial_runs[0]["poles"] == 3
    if library_id == "iec.terminals.phoenix_ut_2p5":
        assert initial_runs[0]["part_number"] == "FBS 3-5"
        assert initial_runs[0]["catalog"] == "3030174"

    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())
    target = f"{strip}-{delete_index}"
    remaining = [ref for ref in refs if ref != target]

    if via == "delete_strip_component":
        session.delete_strip_component(target)
    else:
        session.delete_component(target, sheet_id="main")

    assert len(session.undo_command_names()) == undo_depth + 1
    expected_after = {ref: "J1" for ref in remaining}
    _assert_model_and_bom_jumpers(session, strip, expected_after, {"J1"})
    after_runs = jumper_runs(session.project, session.catalog, strip)
    assert len(after_runs) == 1
    assert after_runs[0]["poles"] == 2
    assert after_runs[0]["refs"] == remaining
    if library_id == "iec.terminals.phoenix_ut_2p5":
        assert after_runs[0]["part_number"] == "FBS 2-5"
        assert after_runs[0]["catalog"] == "3030161"
        grouped, _instances = _bom_jumper_rows(session)
        assert grouped[0]["part_number"] == "FBS 2-5"
        assert grouped[0]["catalog"] == "3030161"

    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        expected_after,
        {"J1"},
        prefix=f"three_{via}_{delete_index}",
    )

    # Single-step Undo restores all 3 terminals and the 3-pole jumper.
    assert session.undo() is True
    assert dump_project(session.project) == before_yaml
    restored_runs = jumper_runs(session.project, session.catalog, strip)
    assert len(restored_runs) == 1 and restored_runs[0]["poles"] == 3
    _assert_model_and_bom_jumpers(session, strip, {ref: "J1" for ref in refs}, {"J1"})
    _assert_vendor_exports(
        session,
        tmp_path,
        strip,
        {ref: "J1" for ref in refs},
        {"J1"},
        prefix=f"three_undo_{via}_{delete_index}",
    )

    # Single-step Redo returns to the 2-terminal valid jumper.
    assert session.redo() is True
    _assert_model_and_bom_jumpers(session, strip, expected_after, {"J1"})
    redo_runs = jumper_runs(session.project, session.catalog, strip)
    assert len(redo_runs) == 1 and redo_runs[0]["poles"] == 2


@pytest.mark.confirm_generic_layout
def test_batch_delete_clears_orphan_and_preserves_unrelated_jumpers_same_and_other_strip(
    tmp_path: Path,
) -> None:
    session = Session.create("Batch and multi-strip")
    session.set_title_block(standard="IEC")
    for idx in range(1, 6):
        session.place("iec.terminals.x_2p5", ref=f"X1-{idx}", x=40.0, y=20.0 * idx, snap=False)
    for idx in range(1, 3):
        session.place("iec.terminals.x_2p5", ref=f"X2-{idx}", x=100.0, y=20.0 * idx, snap=False)
    session.jumper_terminals(["X1-1", "X1-3"], group="J1")
    session.jumper_terminals(["X1-4", "X1-5"], group="J2")
    session.jumper_terminals(["X2-1", "X2-2"], group="J1")

    before_yaml = dump_project(session.project)
    undo_depth = len(session.undo_command_names())

    # Delete two terminals from X1's 3-terminal J1 in a single command.
    with session.command("delete selected terminals"):
        session.delete_component("X1-2", sheet_id="main")
        session.delete_component("X1-3", sheet_id="main")

    assert len(session.undo_command_names()) == undo_depth + 1

    # X1-1 loses orphan J1; X1-4/X1-5 keep J2; X2-1/X2-2 keep their own valid J1.
    _assert_model_and_bom_jumpers(
        session,
        "X1",
        {"X1-1": "", "X1-4": "J2", "X1-5": "J2"},
        {"J2"},
        expected_bom_jumper_ids={"J1", "J2"},
    )
    _assert_model_and_bom_jumpers(
        session,
        "X2",
        {"X2-1": "J1", "X2-2": "J1"},
        {"J1"},
        expected_bom_jumper_ids={"J1", "J2"},
    )
    _assert_vendor_exports(
        session,
        tmp_path,
        "X1",
        {"X1-1": "", "X1-4": "J2", "X1-5": "J2"},
        {"J2"},
        prefix="batch_x1",
        forbidden_jumper_ids={"J1"},
    )
    _assert_vendor_exports(
        session,
        tmp_path,
        "X2",
        {"X2-1": "J1", "X2-2": "J1"},
        {"J1"},
        prefix="batch_x2",
    )

    after_yaml = dump_project(session.project)

    # Single-step Undo restores both deleted terminals and X1's 3-terminal J1.
    assert session.undo() is True
    assert dump_project(session.project) == before_yaml
    _assert_model_and_bom_jumpers(
        session,
        "X1",
        {"X1-1": "J1", "X1-2": "J1", "X1-3": "J1", "X1-4": "J2", "X1-5": "J2"},
        {"J1", "J2"},
        expected_bom_jumper_ids={"J1", "J2"},
    )

    # Single-step Redo returns to the cleaned state.
    assert session.redo() is True
    assert dump_project(session.project) == after_yaml
    _assert_vendor_exports(
        session,
        tmp_path,
        "X1",
        {"X1-1": "", "X1-4": "J2", "X1-5": "J2"},
        {"J2"},
        prefix="batch_x1_redo",
        forbidden_jumper_ids={"J1"},
    )


@pytest.mark.confirm_generic_layout
def test_gui_multi_select_strip_delete_clears_orphan_in_single_undo_step(tmp_path: Path) -> None:
    app = _qt_app()
    session = Session.create("GUI multi strip delete")
    session.set_title_block(standard="NEMA/ANSI")
    for idx in range(1, 6):
        session.place("nema.terminals.x_2p5", ref=f"TB1-{idx}", x=40.0, y=20.0 * idx, snap=False)
    session.jumper_terminals(["TB1-1", "TB1-3"], group="J1")
    session.jumper_terminals(["TB1-4", "TB1-5"], group="J2")
    session.open_terminal_strip("TB1")

    window = MainWindow(session)
    try:
        window.show()
        window._refresh_from_session(fit=True)
        app.processEvents()

        before_yaml = dump_project(session.project)
        undo_depth = len(session.undo_command_names())

        for item in window.canvas.scene.items():
            if isinstance(item, StripBlockItem) and item.component_id in {"TB1-2", "TB1-3"}:
                item.setSelected(True)
        window.canvas._delete_selected()
        app.processEvents()

        assert len(session.undo_command_names()) == undo_depth + 1
        _assert_model_and_bom_jumpers(
            session,
            "TB1",
            {"TB1-1": "", "TB1-4": "J2", "TB1-5": "J2"},
            {"J2"},
        )
        _assert_vendor_exports(
            session,
            tmp_path,
            "TB1",
            {"TB1-1": "", "TB1-4": "J2", "TB1-5": "J2"},
            {"J2"},
            prefix="gui_multi",
            forbidden_jumper_ids={"J1"},
        )

        assert session.undo() is True
        assert dump_project(session.project) == before_yaml
        _assert_model_and_bom_jumpers(
            session,
            "TB1",
            {"TB1-1": "J1", "TB1-2": "J1", "TB1-3": "J1", "TB1-4": "J2", "TB1-5": "J2"},
            {"J1", "J2"},
        )

        assert session.redo() is True
        _assert_model_and_bom_jumpers(
            session,
            "TB1",
            {"TB1-1": "", "TB1-4": "J2", "TB1-5": "J2"},
            {"J2"},
        )
    finally:
        window.close()
