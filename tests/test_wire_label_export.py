"""Wire-label job, vendor CSV layouts, and the sleeve PDF."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.io.wire_labels import (
    BRADY_DOC_URLS,
    DYMO_DOC_URLS,
    EPSON_DOC_URLS,
    PTOUCH_DOC_URLS,
    build_wire_label_job,
    classify_wire_number,
    export_wire_labels,
)


def _drawing() -> Session:
    session = Session.create("Labels")
    session.set_wire_numbering(enabled=False)
    session.place("iec.contactors.coil", ref="K1", x=30, y=40)
    session.place("iec.operators.pilot_light", ref="H1", x=90, y=40)
    session.place("iec.operators.pilot_light", ref="H2", x=150, y=40)
    session.place("iec.operators.pilot_light", ref="H3", x=210, y=40)
    session.place("iec.operators.pilot_light", ref="H4", x=30, y=100)
    session.place("iec.operators.pilot_light", ref="H5", x=90, y=100)
    session.wire("K1.A1", "H1.X1", number="10")
    session.wire("K1.A2", "H1.X2", number="2")
    session.wire("H2.X1", "H3.X1", number="10")
    session.wire("H2.X2", "H3.X2", net="RUN")
    session.wire("H4.X1", "H5.X1", number="?9Z")
    return session


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    raw = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    return raw.replace("\t", " ").replace("ﬂ", "fl")


def _rows(path: Path) -> list[list[str]]:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    assert "\r\n" in text
    return list(csv.reader(text.splitlines()))


def test_unknown_and_unreadable_stay_question_mark() -> None:
    assert classify_wire_number("") == ("?", "unknown")
    assert classify_wire_number("  ") == ("?", "unknown")
    assert classify_wire_number("?") == ("?", "unreadable")
    assert classify_wire_number("?9Z") == ("?", "unreadable")
    assert classify_wire_number("101") == ("101", "")


def test_job_follows_the_wire_list_and_does_not_invent() -> None:
    session = _drawing()
    rows = session.wire_list_rows()
    job = build_wire_label_job(
        session.project,
        dedupe=False,
        sort=False,
        include_from_to=True,
    )
    assert job.source_rows == len(rows) == 5
    for row, label in zip(rows, job.labels, strict=True):
        printed, flag = classify_wire_number(row["number"])
        assert label.number == printed
        assert label.flag == flag
        assert label.from_text == row["from"]
        assert label.to_text == row["to"]
        assert label.wire_ids == (row["wire"],)
    numbers = [label.number for label in job.labels]
    assert numbers == ["10", "2", "10", "?", "?"]
    flags = [label.flag for label in job.labels]
    assert flags == ["", "", "", "unknown", "unreadable"]
    assert "RUN" not in numbers
    assert "9Z" not in "".join(numbers)


def test_sort_dedupe_per_end_and_copies() -> None:
    session = _drawing()
    plain = build_wire_label_job(session.project)
    assert [label.number for label in plain.labels] == ["2", "10", "?", "?"]
    merged = next(label for label in plain.labels if label.number == "10")
    assert len(merged.wire_ids) == 2
    assert plain.flagged == 2
    assert all(label.copies == 1 for label in plain.labels)

    unsorted = build_wire_label_job(session.project, sort=False, dedupe=False)
    assert [label.number for label in unsorted.labels] == ["10", "2", "10", "?", "?"]

    paired = build_wire_label_job(session.project, per_end=True, copies=3)
    assert paired.physical == 4 * 6
    assert all(label.copies == 6 for label in paired.labels)

    routed = build_wire_label_job(session.project, include_from_to=True)
    tens = [label for label in routed.labels if label.number == "10"]
    assert len(tens) == 2
    assert {label.from_text for label in tens} == {"K1.A1", "H2.X1"}


def test_flagged_question_marks_are_not_deduped() -> None:
    session = _drawing()
    job = build_wire_label_job(session.project, dedupe=True)
    flagged = [label for label in job.labels if label.flagged]
    assert len(flagged) == 2
    assert [label.flag for label in flagged] == ["unknown", "unreadable"]
    assert flagged[0].wire_ids != flagged[1].wire_ids


def test_rejects_bad_options() -> None:
    session = _drawing()
    with pytest.raises(ValueError, match="1 to 99"):
        build_wire_label_job(session.project, copies=0)
    with pytest.raises(ValueError, match="1 to 99"):
        build_wire_label_job(session.project, copies=100)
    with pytest.raises(ValueError, match="target"):
        export_wire_labels(session.project, "labels.csv", target="zebra")


@pytest.mark.parametrize(
    ("target", "header"),
    [
        ("generic", ["wire_number", "from", "to", "copies", "flag"]),
        ("brady", ["Wire Number", "From", "To"]),
        ("ptouch", ["Text", "FromTo"]),
        ("dymo", ["Label", "Detail"]),
        ("epson", ["Text1", "Text2"]),
    ],
)
def test_each_csv_layout(tmp_path: Path, target: str, header: list[str]) -> None:
    session = _drawing()
    dest = tmp_path / f"{target}.csv"
    result = export_wire_labels(
        session.project,
        dest,
        target=target,
        per_end=True,
        include_from_to=True,
        copies=1,
        dedupe=False,
        sort=True,
    )
    table = _rows(dest)
    assert table[0] == header
    # Five wires, two sleeves each, sorted: 2, 10, 10, ?, ?.
    assert len(table) == 1 + (5 if target == "generic" else 10)
    assert result["file_rows"] == len(table) - 1
    body = table[1:]
    if target == "generic":
        assert body[0] == ["2", "K1.A2", "H1.X2", "2", ""]
        assert body[-1][0] == "?"
        assert body[-1][4] == "unreadable"
        assert "9Z" not in dest.read_text(encoding="utf-8")
        assert "RUN" not in dest.read_text(encoding="utf-8")
    elif target == "brady":
        assert body[0] == ["2", "K1.A2", "H1.X2"]
        assert body[1] == ["2", "K1.A2", "H1.X2"]
        assert "unknown" not in dest.read_text(encoding="utf-8")
        assert "unreadable" not in dest.read_text(encoding="utf-8")
    else:
        assert body[0] == ["2", "K1.A2 -> H1.X2"]
        assert body[1][0] == "2"
        assert all(row[0] != "9Z" for row in body)
        question = [row for row in body if row[0] == "?"]
        assert len(question) == 4


def test_pdf_cells_and_flagged_footer(tmp_path: Path) -> None:
    from pypdf import PdfReader

    session = _drawing()
    dest = tmp_path / "labels.pdf"
    result = export_wire_labels(
        session.project,
        dest,
        fmt="pdf",
        preset="12mm",
        per_end=True,
        dedupe=True,
    )
    assert result["preset"] == "12mm"
    assert result["width_mm"] == 12.0
    assert result["length_mm"] == 50.8
    assert result["pages"] >= 1
    assert result["file_rows"] == result["physical"]
    reader = PdfReader(str(dest))
    assert len(reader.pages) == result["pages"]
    width = float(reader.pages[0].mediabox.width)
    height = float(reader.pages[0].mediabox.height)
    assert abs(width - 612) < 3
    assert abs(height - 792) < 3
    text = _pdf_text(dest)
    assert "Wire labels" in text
    assert "10" in text
    assert "2" in text
    assert "?" in text
    assert "9Z" not in text
    assert "flagged" in text
    assert "RUN" not in text


def test_pdf_page_count_follows_the_cell_size(tmp_path: Path) -> None:
    from pypdf import PdfReader

    session = _drawing()
    dest = tmp_path / "tall.pdf"
    result = export_wire_labels(
        session.project,
        dest,
        fmt="pdf",
        width_mm=100,
        length_mm=130,
        dedupe=False,
        sort=False,
    )
    assert result["preset"] == "custom"
    assert result["columns_on_page"] == 1
    assert result["rows_on_page"] == 1
    assert result["pages"] == 5
    assert len(PdfReader(str(dest)).pages) == 5


def test_pdf_rejects_a_cell_that_does_not_fit(tmp_path: Path) -> None:
    session = _drawing()
    with pytest.raises(ValueError, match="letter page"):
        export_wire_labels(session.project, tmp_path / "big.pdf", fmt="pdf", width_mm=200)


def test_empty_job_writes_a_header_and_a_blank_sheet(tmp_path: Path) -> None:
    session = Session.create("Empty")
    csv_path = tmp_path / "empty.csv"
    export_wire_labels(session.project, csv_path, target="generic")
    assert _rows(csv_path) == [["wire_number", "from", "to", "copies", "flag"]]
    pdf_path = tmp_path / "empty.pdf"
    result = export_wire_labels(session.project, pdf_path, fmt="pdf", preset="6mm")
    assert result["pages"] == 1
    assert result["file_rows"] == 0
    text = _pdf_text(pdf_path)
    assert "0 labels" in text
    assert "?" not in text


def test_doc_lists_the_vendor_pages() -> None:
    text = (Path(__file__).resolve().parents[1] / "docs" / "wire-labels.md").read_text(encoding="utf-8")
    for url in (*BRADY_DOC_URLS, *PTOUCH_DOC_URLS, *DYMO_DOC_URLS, *EPSON_DOC_URLS):
        assert url in text


def test_cli_wire_labels(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from panelcad.cli.main import app

    session = _drawing()
    job = tmp_path / "job.pcad.yaml"
    session.save(job)
    runner = CliRunner()
    dest = tmp_path / "out.csv"
    done = runner.invoke(
        app,
        ["electrical", "wire-labels", str(job), "--out", str(dest), "--target", "dymo", "--no-dedupe"],
    )
    assert done.exit_code == 0, done.output
    assert _rows(dest)[0] == ["Label", "Detail"]
    assert "flagged 2" in done.output
    bad = runner.invoke(
        app,
        ["electrical", "wire-labels", str(job), "--out", str(tmp_path / "no.csv"), "--target", "zebra"],
    )
    assert bad.exit_code == 1
    assert "unknown wire-label target" in bad.output


def test_dialog_and_export_menu(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication, QDialog

    from panelcad.gui.main_window import MainWindow
    from panelcad.gui.wire_label_dialog import WireLabelDialog, labels_doc_path

    app = QApplication.instance() or QApplication([])
    window = MainWindow(Session.create("Menus"))
    window.show()
    app.processEvents()
    export = None
    for action in window.menuBar().actions():
        child = action.menu()
        if child is None:
            continue
        for item in child.actions():
            menu = item.menu()
            if menu is not None and item.text().replace("&", "") == "Export":
                export = menu
    assert export is not None
    titles = [action.text().replace("&", "") for action in export.actions()]
    assert "Wire Labels…" in titles

    dialog = WireLabelDialog(suggested="wire_labels.csv")
    assert "http" not in dialog.summary.text()
    assert "?" in dialog.summary.text()
    dialog.target.setCurrentIndex(dialog.target.findData("epson"))
    dialog.per_end.setChecked(True)
    dialog.from_to.setChecked(True)
    dialog.copies.setValue(2)
    dialog.dedupe.setChecked(False)
    vals = dialog.values()
    assert vals["format"] == "csv"
    assert vals["target"] == "epson"
    assert vals["per_end"] is True
    assert vals["include_from_to"] is True
    assert vals["copies"] == 2
    assert vals["dedupe"] is False
    assert str(vals["path"]).endswith(".csv")
    dialog.format.setCurrentIndex(dialog.format.findData("pdf"))
    assert dialog.values()["format"] == "pdf"
    assert str(dialog.values()["path"]).endswith(".pdf")
    assert dialog.preset.currentData() == "12mm"
    doc = labels_doc_path()
    assert doc is not None and doc.is_file()
    dialog.close()

    session = _drawing()
    window.session = session
    out = tmp_path / "menu.csv"

    def accept(self):
        self.path.setText(str(out))
        self.target.setCurrentIndex(self.target.findData("brady"))
        self.dedupe.setChecked(True)
        self.per_end.setChecked(False)
        self.sort.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(WireLabelDialog, "exec", accept)
    window.export_wire_labels()
    table = _rows(out)
    assert table[0] == ["Wire Number", "From", "To"]
    assert table[1][0] == "2"
    assert "flagged 2" in window.statusBar().currentMessage()
    window.close()
