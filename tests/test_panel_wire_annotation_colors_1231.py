"""Regression tests for resolved conductor colors in panel wire annotations and footprint notes."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

from panelcad import Session
from panelcad.convert import convert_standard
from panelcad.render.layout import footprint_wire_note

ROOT = Path(__file__).resolve().parents[1]
DOL_EXAMPLE = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"

EXPECTED_ANNOTATION_KEYS = [
    "sheet",
    "wire",
    "number",
    "color",
    "gauge",
    "cable",
    "from",
    "to",
    "from_panel",
    "from_x",
    "from_y",
    "to_panel",
    "to_x",
    "to_y",
]


def _color_gauge_map(rows: list[dict[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
    return {(row["sheet"], row["wire"]): (row["color"], row["gauge"]) for row in rows}


def test_panel_wire_annotations_matches_wire_list_on_dol_and_nema_copy(tmp_path: Path) -> None:
    session = Session.open(DOL_EXAMPLE)
    wire_rows = session.wire_list_rows()
    panel_rows = session.panel_wire_annotations()

    assert len(panel_rows) == len(wire_rows) == 35
    assert list(panel_rows[0].keys()) == EXPECTED_ANNOTATION_KEYS
    assert _color_gauge_map(panel_rows) == _color_gauge_map(wire_rows)

    wire_1 = next(row for row in panel_rows if row["number"] == "1")
    assert wire_1["color"] == "BK"

    pe_rows = [row for row in panel_rows if row["number"] == "PE"]
    assert pe_rows
    assert all(row["color"] == "GN/YE" for row in pe_rows)

    wire_201 = next(row for row in panel_rows if row["number"] == "201")
    assert wire_201["color"] == "BU"

    g1_neutral = next(
        row for row in panel_rows if row["number"] == "100N" and "G1.N" in (row["from"], row["to"])
    )
    assert g1_neutral["color"] == "BU"

    csv_path = tmp_path / "panel_wires.csv"
    session.export_panel_wires(csv_path)
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        exported = list(csv.DictReader(handle))
    assert len(exported) == 35
    assert list(exported[0].keys()) == EXPECTED_ANNOTATION_KEYS
    assert _color_gauge_map(exported) == _color_gauge_map(wire_rows)

    # Convert a temporary copy to NEMA/ANSI and verify full wire_list_rows parity.
    copy_path = tmp_path / "dol_copy.pcad.yaml"
    shutil.copy2(DOL_EXAMPLE, copy_path)
    nema_out = tmp_path / "dol_nema.pcad.yaml"
    ws_path = tmp_path / "dol_nema.convert.json"

    copy_session = Session.open(copy_path)
    result = convert_standard(copy_session, "NEMA/ANSI", out=nema_out, workspace=ws_path)
    assert result["done"] is True
    assert nema_out.is_file()

    nema_session = Session.open(nema_out)
    nema_wire_rows = nema_session.wire_list_rows()
    nema_panel_rows = nema_session.panel_wire_annotations()
    assert len(nema_panel_rows) == len(nema_wire_rows) == 35
    assert _color_gauge_map(nema_panel_rows) == _color_gauge_map(nema_wire_rows)

    nema_wire_1 = next(row for row in nema_panel_rows if row["number"] == "1")
    assert nema_wire_1["color"] == "BK"
    nema_pe = [row for row in nema_panel_rows if row["number"] == "PE"]
    assert nema_pe and all(row["color"] == "GN/YE" for row in nema_pe)
    nema_201 = next(row for row in nema_panel_rows if row["number"] == "201")
    assert nema_201["color"] == "BU"
    nema_neutral = next(
        row
        for row in nema_panel_rows
        if row["number"] == "100N" and any(end.endswith(".N") for end in (row["from"], row["to"]))
    )
    assert nema_neutral["color"] == "WH"


def test_footprint_wire_notes_and_panel_svg_include_resolved_colors_without_tbd(tmp_path: Path) -> None:
    session = Session.open(DOL_EXAMPLE)

    q1_note = footprint_wire_note(session.project, "Q1")
    g1_note = footprint_wire_note(session.project, "G1")
    pe_note = footprint_wire_note(session.project, "X1-PE")

    assert q1_note == "1 BK, 2 BK, 3 BK"
    assert g1_note == "100A BK, 100N BU, PE GN/YE"
    assert pe_note == "PE GN/YE"

    assert footprint_wire_note(session.project, "Q1", session.catalog) == q1_note
    assert footprint_wire_note(session.project, "G1", session.catalog) == g1_note
    assert footprint_wire_note(session.project, "X1-PE", session.catalog) == pe_note

    enclosure = session.sheet("enclosure")
    for comp in enclosure.components:
        note = footprint_wire_note(session.project, comp.id, session.catalog)
        tokens = [token for entry in note.split(",") for token in entry.split()]
        assert "TBD" not in {tok.upper() for tok in tokens}, (comp.id, note)
        if note:
            assert len(note.split(", ")) <= 3, (comp.id, note)

    # Wire 200 on X1-2 has unresolved DC return grounding, so TBD is omitted while number stays.
    assert footprint_wire_note(session.project, "X1-2", session.catalog) == "200"

    svg_path = tmp_path / "enclosure.svg"
    svg_text = session.export_svg(svg_path, sheet_id="enclosure").read_text(encoding="utf-8")
    assert "1 BK, 2 BK, 3 BK" in svg_text
    assert "100A BK" in svg_text
    assert "100N BU" in svg_text
    assert "PE GN/YE" in svg_text
    assert "TBD" not in svg_text


def test_explicit_wire_color_and_gauge_override_resolved_values(tmp_path: Path) -> None:
    copy_path = tmp_path / "dol_override.pcad.yaml"
    shutil.copy2(DOL_EXAMPLE, copy_path)
    session = Session.open(copy_path)

    session.set_wire_spec("w1", color="RD", gauge="12", sheet_id="power")
    session.set_wire_spec("w19", color="GN", gauge="10", sheet_id="power")
    session.set_wire_spec("w21", color="WH/BU", gauge="16", sheet_id="power")

    wire_rows = session.wire_list_rows()
    panel_rows = session.panel_wire_annotations()
    assert _color_gauge_map(panel_rows) == _color_gauge_map(wire_rows)

    by_id = {row["wire"]: row for row in panel_rows}
    assert (by_id["w1"]["color"], by_id["w1"]["gauge"]) == ("RD", "12")
    assert (by_id["w19"]["color"], by_id["w19"]["gauge"]) == ("GN", "10")
    assert (by_id["w21"]["color"], by_id["w21"]["gauge"]) == ("WH/BU", "16")

    assert footprint_wire_note(session.project, "Q1", session.catalog) == "1 RD 12, 2 BK, 3 BK"
    assert footprint_wire_note(session.project, "G1", session.catalog) == "100A BK, 100N BU, PE GN 10"
    assert footprint_wire_note(session.project, "X1-2", session.catalog) == "200 WH/BU 16"

    svg_text = session.export_svg(tmp_path / "override.svg", sheet_id="enclosure").read_text(encoding="utf-8")
    assert "1 RD 12, 2 BK, 3 BK" in svg_text
    assert "PE GN 10" in svg_text


def test_footprint_wire_note_edge_cases_dedup_tbd_and_limit() -> None:
    session = Session.create("Wire Note Edge Cases")
    session.place("iec.contactors.coil", ref="K1", x=30, y=30)
    session.place("iec.operators.pilot_light", ref="H1", x=100, y=30)
    session.place("iec.operators.pilot_light", ref="H2", x=100, y=70)
    session.place("iec.operators.pilot_light", ref="H3", x=100, y=110)

    # Unresolved domain color (TBD) with an explicit gauge keeps number and gauge, omitting TBD.
    session.wire("K1.A1", "H1.X1", net="SIG1", number="50", gauge="18")
    # Duplicate wire entry with identical formatted note is deduplicated.
    session.wire("K1.A2", "H1.X2", net="SIG1", number="50", gauge="18")
    # Resolved gauge matching resolved color text is not printed twice.
    session.wire("K1.A1", "H2.X1", net="SIG2", number="51", color="RD", gauge="RD")
    # Net wire spec propagates to both panel_wire_annotations() and footprint_wire_note().
    session.set_net_wire_spec("SIG3", size="16", color="OG")
    session.wire("K1.A2", "H2.X2", net="SIG3", number="52")
    # Fourth distinct conductor is excluded by the three-conductor limit.
    session.wire("K1.A1", "H3.X1", net="SIG4", number="53", color="YE", gauge="14")

    panel_rows = session.panel_wire_annotations()
    wire_rows = session.wire_list_rows()
    assert _color_gauge_map(panel_rows) == _color_gauge_map(wire_rows)

    sig3_row = next(row for row in panel_rows if row["number"] == "52")
    assert (sig3_row["color"], sig3_row["gauge"]) == ("OG", "16")

    note = footprint_wire_note(session.project, "K1", session.catalog)
    assert note == "50 18, 51 RD, 52 OG 16"
    assert "TBD" not in note.upper()
    assert "53" not in note
