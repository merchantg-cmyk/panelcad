"""Regression tests for generic PLC I/O CSV tag persistence and idempotent reimport."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.render.print_package import extract_pdf_text

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "panels"


def _qt_app() -> None:
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


def _open_example(tmp_path: Path, filename: str, standard: str) -> tuple[Session, Path]:
    src = EXAMPLES_DIR / filename
    work_dir = tmp_path / f"{src.stem}-{standard}"
    work_dir.mkdir(parents=True, exist_ok=True)
    copied = work_dir / filename
    shutil.copy2(src, copied)
    session = Session.open(copied)
    if standard == "iec":
        return session, copied
    nema_path = work_dir / filename.replace(".pcad.yaml", "-nema.pcad.yaml")
    session.convert_standard("nema", out=nema_path)
    return Session.open(nema_path), nema_path


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def _write_csv_rows(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(rows)


def _studio5000_aliases(path: Path) -> dict[str, tuple[str, str]]:
    """Map Studio 5000 ALIAS specifier -> (name, description)."""

    aliases: dict[str, tuple[str, str]] = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle):
            if row and row[0] == "ALIAS" and len(row) >= 6:
                aliases[row[5]] = (row[2], row[3])
    return aliases


def _by_key(rows: list[dict[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
    return {(row["module"], row["address"]): row for row in rows}


@pytest.mark.parametrize(
    ("standard", "di_mod", "do_mod", "auto_di0", "auto_do0", "auto_do3"),
    [
        ("iec", "A2", "A3", "S4", "Y1", "Field_X4_4"),
        ("nema", "PLC2", "PLC3", "LS1", "SOL1", "Field_TB5_4"),
    ],
)
def test_generic_plc_custom_tags_roundtrip_iec_and_nema(
    tmp_path: Path,
    standard: str,
    di_mod: str,
    do_mod: str,
    auto_di0: str,
    auto_do0: str,
    auto_do3: str,
) -> None:
    _qt_app()
    session, project_path = _open_example(tmp_path, "02_vfd_plc_conveyor_panel.pcad.yaml", standard)
    before = _by_key(session.io_rows())
    assert before[(di_mod, "I0")]["tag"] == auto_di0
    assert before[(do_mod, "Q0")]["tag"] == auto_do0
    assert before[(do_mod, "Q3")]["tag"] == auto_do3
    assert before[(di_mod, "I4")]["tag"] == "Spare_I4"
    orig_di0_desc = before[(di_mod, "I0")]["description"]
    orig_do0_desc = before[(do_mod, "Q0")]["description"]

    csv_path = tmp_path / f"io-{standard}.csv"
    session.export_io_list(csv_path)
    fieldnames, rows = _read_csv_rows(csv_path)
    edits = {
        (di_mod, "I0"): "PE_INFEED",
        (do_mod, "Q0"): "SOL_DIVERT",
        (do_mod, "Q3"): "AUX_GATE_CMD",
        (di_mod, "I4"): "FUTURE_PHOTOEYE",
    }
    for row in rows:
        key = (row["module"], row["address"])
        if key in edits:
            row["tag"] = edits[key]
    _write_csv_rows(csv_path, fieldnames, rows)

    imported = session.import_io_list(csv_path)
    assert imported["errors"] == []
    assert len(imported["updated"]) == len(rows)

    io_sheet = session.project.sheet("io")
    di_comp = io_sheet.component(di_mod)
    do_comp = io_sheet.component(do_mod)
    assert di_comp.properties["io"]["I0"]["tag"] == "PE_INFEED"
    assert di_comp.properties["io"]["I4"]["tag"] == "FUTURE_PHOTOEYE"
    assert do_comp.properties["io"]["Q0"]["tag"] == "SOL_DIVERT"
    assert do_comp.properties["io"]["Q3"]["tag"] == "AUX_GATE_CMD"
    assert "I1" not in di_comp.properties["io"]
    assert not di_comp.properties.get("pin_labels")

    saved = project_path.with_name(f"saved-{standard}.pcad.yaml")
    session.save(saved)
    reopened = Session.open(saved)

    after = _by_key(reopened.io_rows())
    for key, custom_tag in edits.items():
        assert after[key]["tag"] == custom_tag
    assert after[(di_mod, "I0")]["description"] == orig_di0_desc
    assert after[(do_mod, "Q0")]["description"] == orig_do0_desc

    reexport_csv = tmp_path / f"io-after-{standard}.csv"
    reopened.export_io_list(reexport_csv)
    _hdr, exported_rows = _read_csv_rows(reexport_csv)
    exported_map = _by_key(exported_rows)
    for key, custom_tag in edits.items():
        assert exported_map[key]["tag"] == custom_tag
    assert exported_map[(di_mod, "I0")]["description"] == orig_di0_desc

    pdf_path = tmp_path / f"io-table-{standard}.pdf"
    reopened.print_package(pdf_path, sections=["plc_io"])
    pdf_text = extract_pdf_text(pdf_path, 0)
    for custom_tag in edits.values():
        assert custom_tag in pdf_text

    studio_path = tmp_path / f"studio5000-{standard}.csv"
    studio_info = reopened.export_plc_tags(studio_path, target="studio5000")
    assert studio_info["target"] == "studio5000"
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:2:I.Pt00.Data"][0] == "PE_INFEED"
    assert aliases["Local:2:I.Pt04.Data"][0] == "FUTURE_PHOTOEYE"
    assert aliases["Local:3:O.Pt00.Data"][0] == "SOL_DIVERT"
    assert aliases["Local:3:O.Pt03.Data"][0] == "AUX_GATE_CMD"
    assert aliases["Local:2:I.Pt00.Data"][1] == orig_di0_desc


@pytest.mark.parametrize(
    ("standard", "di_mod", "auto_di0"),
    [
        ("iec", "A2", "S4"),
        ("nema", "PLC2", "LS1"),
    ],
)
def test_generic_plc_clear_custom_tag_and_missing_tag_column(
    tmp_path: Path,
    standard: str,
    di_mod: str,
    auto_di0: str,
) -> None:
    session, project_path = _open_example(tmp_path, "02_vfd_plc_conveyor_panel.pcad.yaml", standard)

    set_csv = tmp_path / f"set-tags-{standard}.csv"
    set_csv.write_text(
        f"module,address,tag\n{di_mod},I0,PE_INFEED\n{di_mod},I4,FUTURE_SENSOR\n",
        encoding="utf-8",
    )
    imported = session.import_io_list(set_csv)
    assert imported["errors"] == []

    saved = project_path.with_name(f"tagged-{standard}.pcad.yaml")
    session.save(saved)
    session = Session.open(saved)
    rows = _by_key(session.io_rows())
    assert rows[(di_mod, "I0")]["tag"] == "PE_INFEED"
    assert rows[(di_mod, "I4")]["tag"] == "FUTURE_SENSOR"

    no_tag_col = tmp_path / f"no-tag-col-{standard}.csv"
    no_tag_col.write_text(
        f"module,address,description\n{di_mod},I0,Infeed photoeye\n",
        encoding="utf-8",
    )
    no_tag_result = session.import_io_list(no_tag_col)
    assert no_tag_result["errors"] == []
    rows = _by_key(session.io_rows())
    assert rows[(di_mod, "I0")]["tag"] == "PE_INFEED"
    assert "Infeed photoeye" in rows[(di_mod, "I0")]["description"]
    assert session.project.sheet("io").component(di_mod).properties["pin_labels"]["I0"] == "Infeed photoeye"

    exported_csv = tmp_path / f"clear-tags-{standard}.csv"
    session.export_io_list(exported_csv)
    fieldnames, csv_rows = _read_csv_rows(exported_csv)
    for row in csv_rows:
        if row["module"] == di_mod and row["address"] in {"I0", "I4"}:
            row["tag"] = ""
    _write_csv_rows(exported_csv, fieldnames, csv_rows)

    cleared = session.import_io_list(exported_csv)
    assert cleared["errors"] == []
    session.save(saved)
    reopened = Session.open(saved)
    rows = _by_key(reopened.io_rows())
    assert rows[(di_mod, "I0")]["tag"] == auto_di0
    assert rows[(di_mod, "I4")]["tag"] == "Spare_I4"
    assert "Infeed photoeye" in rows[(di_mod, "I0")]["description"]
    assert "tag" not in reopened.project.sheet("io").component(di_mod).properties["io"]["I0"]

    studio_path = tmp_path / f"studio-cleared-{standard}.csv"
    reopened.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:2:I.Pt00.Data"][0] == auto_di0
    assert aliases["Local:2:I.Pt04.Data"][0] == "Spare_I4"

    reapply_csv = tmp_path / f"reapply-and-reset-{standard}.csv"
    reapply_csv.write_text(f"module,address,tag\n{di_mod},I0,TEMP_TAG\n", encoding="utf-8")
    assert reopened.import_io_list(reapply_csv)["errors"] == []
    assert _by_key(reopened.io_rows())[(di_mod, "I0")]["tag"] == "TEMP_TAG"
    reset_csv = tmp_path / f"reset-auto-{standard}.csv"
    reset_csv.write_text(f"module,address,tag\n{di_mod},I0,{auto_di0}\n", encoding="utf-8")
    assert reopened.import_io_list(reset_csv)["errors"] == []
    assert _by_key(reopened.io_rows())[(di_mod, "I0")]["tag"] == auto_di0
    assert "tag" not in reopened.project.sheet("io").component(di_mod).properties["io"]["I0"]


@pytest.mark.parametrize(
    "filename",
    [
        "01_dol_motor_starter.pcad.yaml",
        "02_vfd_plc_conveyor_panel.pcad.yaml",
        "03_booster_pump_control_panel.pcad.yaml",
    ],
)
@pytest.mark.parametrize("standard", ["iec", "nema"])
def test_unmodified_export_reimport_idempotent_all_shipped_examples(
    tmp_path: Path,
    filename: str,
    standard: str,
) -> None:
    session, project_path = _open_example(tmp_path, filename, standard)
    baseline = session.io_rows()

    csv_path = tmp_path / f"{Path(filename).stem}-{standard}.csv"
    for _iteration in range(4):
        session.export_io_list(csv_path)
        imported = session.import_io_list(csv_path)
        assert imported["errors"] == []
        assert session.io_rows() == baseline

    saved = project_path.with_name(f"reimported-{standard}.pcad.yaml")
    session.save(saved)
    reopened = Session.open(saved)
    assert reopened.io_rows() == baseline

    if filename == "02_vfd_plc_conveyor_panel.pcad.yaml":
        by_key = _by_key(reopened.io_rows())
        di_mod = "A2" if standard == "iec" else "PLC2"
        do_mod = "A3" if standard == "iec" else "PLC3"
        di0_desc = by_key[(di_mod, "I0")]["description"]
        do0_desc = by_key[(do_mod, "Q0")]["description"]
        assert di0_desc.count("Limit switch NO") == 1
        assert di0_desc.count("wire 302") == 1
        assert di0_desc.count("sheet io line") == 1
        assert do0_desc.count("wire 311") == 1
        assert do0_desc.count("sheet io line") == 1
        io_sheet = reopened.project.sheet("io")
        for ref in ("A1", "A2", "A3") if standard == "iec" else ("PLC1", "PLC2", "PLC3"):
            comp = io_sheet.component(ref)
            assert not comp.properties.get("pin_labels")
            assert not comp.properties.get("io")


@pytest.mark.parametrize(
    ("standard", "di_mod"),
    [
        ("iec", "A2"),
        ("nema", "PLC2"),
    ],
)
def test_generic_plc_edited_description_kept_and_idempotent(
    tmp_path: Path,
    standard: str,
    di_mod: str,
) -> None:
    session, project_path = _open_example(tmp_path, "02_vfd_plc_conveyor_panel.pcad.yaml", standard)
    csv_path = tmp_path / f"edit-desc-{standard}.csv"
    session.export_io_list(csv_path)
    fieldnames, rows = _read_csv_rows(csv_path)

    for row in rows:
        if row["module"] != di_mod:
            continue
        if row["address"] == "I0":
            row["description"] = "Conveyor entry photoeye"
        elif row["address"] == "I1":
            head, sep, tail = row["description"].partition(", wire ")
            assert sep == ", wire "
            row["description"] = f"{head}, Midline jam switch, wire {tail}"
        elif row["address"] == "I4":
            row["description"] = "Future divert sensor"
    _write_csv_rows(csv_path, fieldnames, rows)

    imported = session.import_io_list(csv_path)
    assert imported["errors"] == []

    after_edit = session.io_rows()
    edited_map = _by_key(after_edit)
    assert edited_map[(di_mod, "I0")]["description"].count("Conveyor entry photoeye") == 1
    assert edited_map[(di_mod, "I0")]["description"].count("Limit switch NO") == 1
    assert edited_map[(di_mod, "I0")]["description"].count("wire 302") == 1
    assert edited_map[(di_mod, "I1")]["description"].count("Midline jam switch") == 1
    assert edited_map[(di_mod, "I1")]["description"].count("Limit switch NC") == 1
    assert edited_map[(di_mod, "I1")]["description"].count("wire 304") == 1
    assert edited_map[(di_mod, "I4")]["description"] == "Future divert sensor"
    assert edited_map[(di_mod, "I4")]["spare"] == "yes"

    comp = session.project.sheet("io").component(di_mod)
    assert comp.properties["pin_labels"]["I0"] == "Conveyor entry photoeye"
    assert comp.properties["pin_labels"]["I1"] == "Midline jam switch"
    assert comp.properties["pin_labels"]["I4"] == "Future divert sensor"

    saved = project_path.with_name(f"edited-desc-{standard}.pcad.yaml")
    session.save(saved)
    reopened = Session.open(saved)
    assert reopened.io_rows() == after_edit

    for _iteration in range(3):
        reopened.export_io_list(csv_path)
        again = reopened.import_io_list(csv_path)
        assert again["errors"] == []
        assert reopened.io_rows() == after_edit
        comp = reopened.project.sheet("io").component(di_mod)
        assert comp.properties["pin_labels"]["I0"] == "Conveyor entry photoeye"
        assert comp.properties["pin_labels"]["I1"] == "Midline jam switch"
        assert comp.properties["pin_labels"]["I4"] == "Future divert sensor"

    reopened.export_io_list(csv_path)
    fieldnames, clear_rows = _read_csv_rows(csv_path)
    for row in clear_rows:
        if row["module"] == di_mod and row["address"] == "I0":
            row["description"] = ""
        elif row["module"] == di_mod and row["address"] == "I4":
            row["description"] = "spare"
    _write_csv_rows(csv_path, fieldnames, clear_rows)
    assert reopened.import_io_list(csv_path)["errors"] == []
    reset_map = _by_key(reopened.io_rows())
    assert "Conveyor entry photoeye" not in reset_map[(di_mod, "I0")]["description"]
    assert reset_map[(di_mod, "I4")]["description"] == "spare"
    comp = reopened.project.sheet("io").component(di_mod)
    assert "I0" not in (comp.properties.get("pin_labels") or {})
    assert "I4" not in (comp.properties.get("pin_labels") or {})


@pytest.mark.confirm_generic_layout
def test_io_module_import_behavior_preserved(tmp_path: Path) -> None:
    session = Session.create("Logix IO Module")
    session.io_add_module("ab.5069_ib16", ref="IB1", slot=1)
    session.io_assign_point("IB1", "I00", tag="LS_DOOR", description="Door switch", field="limit_switch")
    session.io_generate_sheets()

    csv_path = tmp_path / "ib1.csv"
    session.export_io_list(csv_path)
    fieldnames, rows = _read_csv_rows(csv_path)
    for row in rows:
        if row["module"] == "IB1" and row["address"] == "I00":
            row["tag"] = "LS_GUARD"
            row["description"] = "Guard interlock"
        elif row["module"] == "IB1" and row["address"] == "I01":
            row["tag"] = "PX_HOME"
            row["description"] = "Home prox"
            row["field"] = "prox_3wire"
    _write_csv_rows(csv_path, fieldnames, rows)

    imported = session.import_io_list(csv_path)
    assert imported["errors"] == []

    saved = tmp_path / "ib1.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    by_key = _by_key(reopened.io_rows())
    assert by_key[("IB1", "I00")]["tag"] == "LS_GUARD"
    assert by_key[("IB1", "I00")]["description"] == "Guard interlock"
    assert by_key[("IB1", "I00")]["field"] == "limit_switch"
    assert by_key[("IB1", "I01")]["tag"] == "PX_HOME"
    assert by_key[("IB1", "I01")]["description"] == "Home prox"
    assert by_key[("IB1", "I01")]["field"] == "prox_3wire"

    studio_path = tmp_path / "ib1-studio5000.csv"
    reopened.export_plc_tags(studio_path, target="studio5000")
    aliases = _studio5000_aliases(studio_path)
    assert aliases["Local:1:I.Pt00.Data"][0] == "LS_GUARD"
    assert aliases["Local:1:I.Pt01.Data"][0] == "PX_HOME"

    snapshot = reopened.io_rows()
    reopened.export_io_list(csv_path)
    assert reopened.import_io_list(csv_path)["errors"] == []
    assert reopened.io_rows() == snapshot

    no_tag_csv = tmp_path / "ib1-no-tag.csv"
    no_tag_csv.write_text("module,address,description\nIB1,I00,Guard switch updated\n", encoding="utf-8")
    assert reopened.import_io_list(no_tag_csv)["errors"] == []
    updated_map = _by_key(reopened.io_rows())
    assert updated_map[("IB1", "I00")]["tag"] == "LS_GUARD"
    assert updated_map[("IB1", "I00")]["description"] == "Guard switch updated"

    blank_tag_csv = tmp_path / "ib1-blank-tag.csv"
    blank_tag_csv.write_text("module,address,tag,description\nIB1,I00,,Guard switch kept\n", encoding="utf-8")
    assert reopened.import_io_list(blank_tag_csv)["errors"] == []
    kept_map = _by_key(reopened.io_rows())
    assert kept_map[("IB1", "I00")]["tag"] == "LS_GUARD"
    assert kept_map[("IB1", "I00")]["description"] == "Guard switch kept"


def test_generic_plc_undo_redo_after_tag_import(tmp_path: Path) -> None:
    session, _path = _open_example(tmp_path, "02_vfd_plc_conveyor_panel.pcad.yaml", "iec")
    before = session.io_rows()

    csv_path = tmp_path / "undo-test.csv"
    csv_path.write_text("module,address,tag,description\nA2,I0,PE_INFEED,Entry sensor\n", encoding="utf-8")
    assert session.import_io_list(csv_path)["errors"] == []
    after = session.io_rows()
    assert _by_key(after)[("A2", "I0")]["tag"] == "PE_INFEED"
    assert "Entry sensor" in _by_key(after)[("A2", "I0")]["description"]

    assert session.undo()
    assert session.io_rows() == before
    assert session.redo()
    assert session.io_rows() == after
