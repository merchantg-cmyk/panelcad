"""Regression tests for revision comparison of explicit wire spec changes."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.main import app as cli_app
from panelcad.core.geometry import Point
from panelcad.core.models import NetWireSpec, PhaseColors
from panelcad.gui.revision_dialog import CompareRevisionsDialog
from panelcad.render.print_package import extract_pdf_text
from panelcad.render.revision_report import _summary, display_cells, display_item


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _row(report: dict, **want: str) -> dict:
    for row in report["rows"]:
        if all(str(row.get(key) or "") == value for key, value in want.items()):
            return row
    raise AssertionError(f"no row matching {want} in {report['rows']}")


def _base_session(
    *,
    gauge: str = "14 AWG",
    color: str = "BK",
    wire_type: str = "THHN",
    number: str = "101",
) -> Session:
    s = Session.create("Sample Panel", sheet_id="main")
    s.set_title_block(
        company="Sample Controls",
        drawing_number="E-200",
        standard="IEC",
    )
    s.place("iec.contactors.coil", ref="K1", x=120, y=40, sheet_id="main")
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=40, sheet_id="main")
    s.wire("K1.A2", "H1.X1", sheet_id="main", number=number)
    s.set_wire_spec(
        frm="K1.A2",
        to="H1.X1",
        sheet_id="main",
        gauge=gauge,
        color=color,
        wire_type=wire_type,
    )
    s.issue_revision(
        description="Initial issue",
        date="2026-10-01",
        drawn="AB",
        checked="CD",
        approved="EF",
        auto_clouds=False,
    )
    return s


@pytest.mark.parametrize(
    ("field", "old_val", "new_val", "label"),
    [
        ("gauge", "14 AWG", "8 AWG", "gauge"),
        ("color", "BK", "BU", "color"),
        ("wire_type", "THHN", "MTW", "wire type"),
    ],
)
def test_individual_wire_spec_changes_report_summary_and_clouds(
    field: str,
    old_val: str,
    new_val: str,
    label: str,
) -> None:
    s = _base_session()
    s.set_wire_spec(frm="K1.A2", to="H1.X1", sheet_id="main", **{field: new_val})

    report = s.compare_revisions("A", "working")
    counts = report["counts"]
    assert counts["wires_changed"] == 1
    assert counts["wires_added"] == 0
    assert counts["wires_removed"] == 0
    assert counts["wires_renumbered"] == 0
    assert len(report["rows"]) == 1

    row = _row(report, section="wire", change="changed", sheet="main", field=field)
    assert row["before"] == old_val
    assert row["after"] == new_val
    assert row["detail"] == "K1.A2 -> H1.X1"
    assert _summary(report) == "wires changed 1"
    assert display_item(row) == f"K1.A2 → H1.X1 {label}"
    assert display_cells(row) == ["CHANGED", "main", f"K1.A2 → H1.X1 {label}", old_val, new_val]

    issued = s.issue_revision(description=f"Updated {label}", date="2026-10-02")
    assert issued["rev"] == "B"
    assert issued["changes"]["wires_changed"] == 1
    assert issued["clouds"] >= 1
    clouds = [c for c in s.project.revision_control.clouds if c.sheet == "main" and c.rev == "B"]
    assert len(clouds) >= 1


def test_combined_wire_spec_changes_csv_pdf_dialog_and_cli(tmp_path: Path) -> None:
    _app()
    s = _base_session()
    s.set_wire_spec(
        frm="K1.A2",
        to="H1.X1",
        sheet_id="main",
        gauge="8 AWG",
        color="BU",
        wire_type="MTW",
    )
    issued = s.issue_revision(description="Updated conductor spec", date="2026-10-02")
    assert issued["rev"] == "B"
    assert issued["clouds"] >= 1

    csv_path = tmp_path / "compare.csv"
    pdf_path = tmp_path / "compare.pdf"
    report = s.compare_revisions("A", "B", csv_path=csv_path, pdf_path=pdf_path)

    assert report["counts"]["wires_changed"] == 1
    assert len(report["rows"]) == 3
    assert _summary(report) == "wires changed 1"

    gauge_row = _row(report, section="wire", change="changed", field="gauge")
    color_row = _row(report, section="wire", change="changed", field="color")
    type_row = _row(report, section="wire", change="changed", field="wire_type")
    assert (gauge_row["before"], gauge_row["after"]) == ("14 AWG", "8 AWG")
    assert (color_row["before"], color_row["after"]) == ("BK", "BU")
    assert (type_row["before"], type_row["after"]) == ("THHN", "MTW")
    for row in (gauge_row, color_row, type_row):
        assert row["detail"] == "K1.A2 -> H1.X1"

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert len(csv_rows) == 3
    assert [(r["field"], r["before"], r["after"], r["detail"]) for r in csv_rows] == [
        ("gauge", "14 AWG", "8 AWG", "K1.A2 -> H1.X1"),
        ("color", "BK", "BU", "K1.A2 -> H1.X1"),
        ("wire_type", "THHN", "MTW", "K1.A2 -> H1.X1"),
    ]

    pdf_text = " ".join(extract_pdf_text(pdf_path).split())
    assert "REVISION COMPARE" in pdf_text
    assert "WIRES" in pdf_text
    assert "wires changed 1" in pdf_text
    for token in ("14 AWG", "8 AWG", "BK", "BU", "THHN", "MTW", "gauge", "color", "wire type"):
        assert token in pdf_text
    assert "…" not in pdf_text

    dialog = CompareRevisionsDialog(s)
    try:
        assert dialog.report is not None
        assert dialog.table.rowCount() == 3
        table_rows = [
            [dialog.table.item(r, c).text() for c in range(dialog.table.columnCount())]
            for r in range(dialog.table.rowCount())
        ]
        assert table_rows == [
            ["CHANGED", "main", "K1.A2 → H1.X1 gauge", "14 AWG", "8 AWG"],
            ["CHANGED", "main", "K1.A2 → H1.X1 color", "BK", "BU"],
            ["CHANGED", "main", "K1.A2 → H1.X1 wire type", "THHN", "MTW"],
        ]
        summary_text = dialog.summary.text()
        assert "0 renumbered, 1 changed" in summary_text
    finally:
        dialog.close()

    proj_path = tmp_path / "cli_spec.pcad.yaml"
    s.save(proj_path)
    runner = CliRunner()
    result = runner.invoke(cli_app, ["rev", "compare", str(proj_path), "A", "B"])
    assert result.exit_code == 0, result.output
    assert "wires +0 -0 renumbered 0 changed 1" in result.output


def test_simultaneous_wire_renumber_and_spec_change_both_visible() -> None:
    _app()
    s = _base_session()
    s.set_wire_spec(
        frm="K1.A2",
        to="H1.X1",
        sheet_id="main",
        number="202",
        gauge="10 AWG",
        color="RD",
    )

    report = s.compare_revisions("A", "working")
    counts = report["counts"]
    assert counts["wires_renumbered"] == 1
    assert counts["wires_changed"] == 1
    assert len(report["rows"]) == 3
    assert _summary(report) == "wires renumbered 1, changed 1"

    renumbered = _row(report, section="wire", change="renumbered", field="number")
    assert (renumbered["before"], renumbered["after"]) == ("101", "202")
    assert renumbered["detail"] == "K1.A2 -> H1.X1"

    gauge_row = _row(report, section="wire", change="changed", field="gauge")
    assert (gauge_row["before"], gauge_row["after"]) == ("14 AWG", "10 AWG")

    color_row = _row(report, section="wire", change="changed", field="color")
    assert (color_row["before"], color_row["after"]) == ("BK", "RD")

    dialog = CompareRevisionsDialog(s)
    try:
        assert dialog.table.rowCount() == 3
        items = [dialog.table.item(r, 2).text() for r in range(dialog.table.rowCount())]
        assert "K1.A2 → H1.X1 renumbered" in items
        assert "K1.A2 → H1.X1 gauge" in items
        assert "K1.A2 → H1.X1 color" in items
        assert "1 renumbered, 1 changed" in dialog.summary.text()
    finally:
        dialog.close()

    issued = s.issue_revision(description="Renumbered and resized", date="2026-10-02")
    assert issued["clouds"] >= 1
    assert issued["changes"]["wires_renumbered"] == 1
    assert issued["changes"]["wires_changed"] == 1


def test_fallback_endpoint_match_detects_wire_spec_and_renumber_changes() -> None:
    s = _base_session()
    original = s.find_wire(frm="K1.A2", to="H1.X1", sheet_id="main")
    old_id = original.id
    s.delete_wire(old_id, sheet_id="main")
    rebuilt = s.wire(
        "K1.A2",
        "H1.X1",
        sheet_id="main",
        number="202",
        gauge="8 AWG",
        color="BU",
        wire_type="MTW",
    )
    assert rebuilt.id != old_id

    report = s.compare_revisions("A", "working")
    counts = report["counts"]
    assert counts["wires_added"] == 0
    assert counts["wires_removed"] == 0
    assert counts["wires_renumbered"] == 1
    assert counts["wires_changed"] == 1
    assert len(report["rows"]) == 4

    renumbered = _row(report, section="wire", change="renumbered", field="number")
    assert (renumbered["before"], renumbered["after"]) == ("101", "202")
    assert (_row(report, section="wire", change="changed", field="gauge")["after"]) == "8 AWG"
    assert (_row(report, section="wire", change="changed", field="color")["after"]) == "BU"
    assert (_row(report, section="wire", change="changed", field="wire_type")["after"]) == "MTW"

    issued = s.issue_revision(description="Replaced wire with new spec", date="2026-10-02")
    assert issued["clouds"] >= 1


def test_unchanged_routing_only_blank_and_net_derived_specs_produce_no_diff() -> None:
    _app()
    s = Session.create("Sample Panel", sheet_id="main")
    s.place("iec.contactors.coil", ref="K1", x=120, y=40, sheet_id="main")
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=40, sheet_id="main")
    w_blank = s.wire("K1.A2", "H1.X1", sheet_id="main", net="L1", number="101")
    w_explicit = s.wire("K1.A1", "H1.X2", sheet_id="main", number="102")
    s.set_wire_spec(
        wire_id=w_explicit.id,
        sheet_id="main",
        gauge="14 AWG",
        color="BK",
        wire_type="THHN",
    )
    s.project.net_wire_specs["L1"] = NetWireSpec(size="10 AWG", color="BK", wire_type="THHN")
    s.project.phase_colors = PhaseColors(enabled=True)
    s.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)

    # Routing-only edits, blank vs whitespace explicit fields, and net/phase changes.
    w_blank.points = [Point(x=150, y=55), Point(x=175, y=55)]
    w_blank.from_at = Point(x=140, y=55)
    w_blank.to_at = Point(x=195, y=55)
    w_blank.gauge = "   "
    w_blank.color = " "
    w_blank.wire_type = ""

    w_explicit.points = [Point(x=150, y=75), Point(x=175, y=75)]
    w_explicit.gauge = " 14 AWG "
    w_explicit.color = " BK "
    w_explicit.wire_type = " THHN "

    s.project.net_wire_specs["L1"] = NetWireSpec(size="6 AWG", color="RD", wire_type="MTW")
    s.project.phase_colors = PhaseColors(enabled=False)

    report = s.compare_revisions("A", "working")
    assert report["rows"] == []
    assert all(count == 0 for count in report["counts"].values())
    assert _summary(report) == "No differences"

    dialog = CompareRevisionsDialog(s)
    try:
        assert dialog.table.rowCount() == 0
        assert "No differences" in dialog.summary.text()
    finally:
        dialog.close()

    issued = s.issue_revision(description="Routing only", date="2026-10-02")
    assert issued["clouds"] == 0
    assert len(s.project.revision_control.clouds) == 0


def test_save_and_reopen_preserves_wire_spec_comparison(tmp_path: Path) -> None:
    s = _base_session()
    s.set_wire_spec(
        frm="K1.A2",
        to="H1.X1",
        sheet_id="main",
        gauge="8 AWG",
        color="BU",
        wire_type="MTW",
    )
    s.issue_revision(description="Updated wire spec", date="2026-10-02")
    before_save = s.compare_revisions("A", "B")

    proj_path = tmp_path / "wire_specs.pcad.yaml"
    s.save(proj_path)
    reopened = Session.open(proj_path)

    after_ab = reopened.compare_revisions("A", "B")
    after_aw = reopened.compare_revisions("A", "working")
    assert after_ab["counts"] == before_save["counts"]
    assert after_ab["rows"] == before_save["rows"]
    assert after_aw["counts"] == before_save["counts"]
    assert after_aw["rows"] == before_save["rows"]
    clouds = [
        c for c in reopened.project.revision_control.clouds if c.sheet == "main" and c.rev == "B"
    ]
    assert len(clouds) >= 1

    # Clearing an explicit field also produces a change row after reopen.
    reopened.set_wire_spec(frm="K1.A2", to="H1.X1", sheet_id="main", gauge="")
    cleared = reopened.compare_revisions("B", "working")
    assert cleared["counts"]["wires_changed"] == 1
    row = _row(cleared, section="wire", change="changed", field="gauge")
    assert (row["before"], row["after"]) == ("8 AWG", "")
