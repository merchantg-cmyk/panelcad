"""Regression tests for grouped BOM note accumulation."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from panelcad import Session
from panelcad.core.models import Component, Project
from panelcad.io.bom import bom_for_panel, grouped_rows, instance_rows, read_bom_csv
from panelcad.quote.build import build_quote
from panelcad.render.print_package import extract_pdf_text, plan_print_package

_PANEL_MAIN_ENCLOSURE = "wall-20x12x8-n12"
_PANEL_REMOTE_ENCLOSURE = "wall-16x12x8-n12"


def _row_by_ref(rows: list[dict[str, str]], ref: str) -> dict[str, str]:
    matches = [row for row in rows if row.get("ref") == ref]
    assert len(matches) == 1, f"expected 1 row with ref {ref!r}, got {matches!r}"
    return matches[0]


def test_grouped_bom_first_copy_blank_second_copy_noted() -> None:
    session = Session.create("Blank then noted")
    session.place("iec.terminals.x_2p5", ref="X1", x=40, y=40)
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"notes": "Spare - do not wire"},
    )
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=40, y=80, properties={"notes": ""})
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q2",
        x=80,
        y=80,
        properties={"notes": "  Verify trip curve  "},
    )

    rows = grouped_rows(session.project, session.catalog)
    terminals = _row_by_ref(rows, "X1, X2")
    assert terminals["qty"] == "2"
    assert terminals["notes"] == "Spare - do not wire"

    breakers = _row_by_ref(rows, "Q1, Q2")
    assert breakers["qty"] == "2"
    assert breakers["notes"] == "Verify trip curve"


def test_grouped_bom_accumulates_two_distinct_notes() -> None:
    session = Session.create("Two distinct notes")
    session.place(
        "iec.terminals.x_2p5",
        ref="X1",
        x=40,
        y=40,
        properties={"notes": "Order with auxiliary contact"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"notes": "Use customer-supplied spare"},
    )
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q1",
        x=40,
        y=80,
        properties={"notes": "  Feed from main bus  "},
    )
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q2",
        x=80,
        y=80,
        properties={"notes": "  Label on door  "},
    )

    rows = grouped_rows(session.project, session.catalog)
    terminals = _row_by_ref(rows, "X1, X2")
    assert terminals["qty"] == "2"
    assert terminals["notes"] == "Order with auxiliary contact; Use customer-supplied spare"

    breakers = _row_by_ref(rows, "Q1, Q2")
    assert breakers["qty"] == "2"
    assert breakers["notes"] == "Feed from main bus; Label on door"


def test_grouped_bom_deduplicates_notes_preserving_first_seen_order() -> None:
    session = Session.create("Dedup order")
    session.place(
        "iec.terminals.x_2p5",
        ref="X1",
        x=40,
        y=40,
        properties={"notes": "Order with auxiliary contact"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"notes": "Use customer-supplied spare"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X3",
        x=80,
        y=40,
        properties={"notes": "  Order with auxiliary contact  "},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X4",
        x=100,
        y=40,
        properties={"notes": "Mount on left rail"},
    )
    session.place(
        "iec.relays.k_4co_24vdc",
        ref="K1",
        x=40,
        y=90,
        properties={"notes": "  Verify coil voltage  "},
    )
    session.place(
        "iec.relays.k_4co_24vdc",
        ref="K2",
        x=80,
        y=90,
        properties={"notes": "Verify coil voltage"},
    )

    rows = grouped_rows(session.project, session.catalog)
    terminals = _row_by_ref(rows, "X1, X2, X3, X4")
    assert terminals["qty"] == "4"
    assert terminals["notes"] == (
        "Order with auxiliary contact; Use customer-supplied spare; Mount on left rail"
    )

    relays = _row_by_ref(rows, "K1, K2")
    assert relays["qty"] == "2"
    assert relays["notes"] == "  Verify coil voltage  "


def test_grouped_bom_ignores_whitespace_only_notes() -> None:
    session = Session.create("Whitespace notes")
    session.place("iec.terminals.x_2p5", ref="X1", x=40, y=40, properties={"notes": "   "})
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"notes": "Spare - do not wire"},
    )
    session.place("iec.terminals.x_2p5", ref="X3", x=80, y=40, properties={"notes": "\t \n"})

    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=40, y=80, properties={"notes": "   "})
    session.place("iec.breakers.mcb_1p_16a", ref="Q2", x=80, y=80, properties={"notes": "\t  "})

    session.place("iec.relays.k_4co_24vdc", ref="K1", x=40, y=120, properties={"notes": ""})
    session.place("iec.relays.k_4co_24vdc", ref="K2", x=80, y=120, properties={"notes": "   "})

    session.place(
        "iec.contactors.ac3_9a",
        ref="KM1",
        x=40,
        y=160,
        properties={"notes": "  Keep surrounding spaces  "},
    )
    session.place("iec.contactors.ac3_9a", ref="KM2", x=80, y=160, properties={"notes": "   "})

    rows = grouped_rows(session.project, session.catalog)
    assert _row_by_ref(rows, "X1, X2, X3")["notes"] == "Spare - do not wire"
    assert _row_by_ref(rows, "Q1, Q2")["notes"] == "   "
    assert _row_by_ref(rows, "K1, K2")["notes"] == ""
    assert _row_by_ref(rows, "KM1, KM2")["notes"] == "  Keep surrounding spaces  "


def test_grouped_bom_single_copy_and_empty_note_groups_unchanged() -> None:
    session = Session.create("Single copy unchanged")
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q1",
        x=40,
        y=40,
        properties={"notes": "  Keep original padding  "},
    )
    session.place("iec.relays.k_4co_24vdc", ref="K1", x=80, y=40, properties={"notes": ""})
    session.place("iec.loads.solenoid", ref="Y1", x=120, y=40, properties={"notes": "   "})
    session.place("iec.terminals.x_2p5", ref="X1", x=40, y=80)
    session.place("iec.terminals.x_2p5", ref="X2", x=60, y=80)
    session.place(
        "iec.contactors.ac3_9a",
        ref="KM1",
        x=40,
        y=120,
        properties={"notes": "  First copy padded  "},
    )
    session.place("iec.contactors.ac3_9a", ref="KM2", x=80, y=120)

    grouped = grouped_rows(session.project, session.catalog)
    flat = instance_rows(session.project, session.catalog)

    assert _row_by_ref(grouped, "Q1")["notes"] == "  Keep original padding  "
    assert _row_by_ref(grouped, "Q1")["notes"] == _row_by_ref(flat, "Q1")["notes"]
    assert _row_by_ref(grouped, "K1")["notes"] == ""
    assert _row_by_ref(grouped, "K1")["notes"] == _row_by_ref(flat, "K1")["notes"]
    assert _row_by_ref(grouped, "Y1")["notes"] == "   "
    assert _row_by_ref(grouped, "Y1")["notes"] == _row_by_ref(flat, "Y1")["notes"]
    assert _row_by_ref(grouped, "X1, X2")["notes"] == ""
    assert _row_by_ref(grouped, "KM1, KM2")["notes"] == "  First copy padded  "


def test_grouped_bom_csv_json_and_render_export_consistency(tmp_path: Path) -> None:
    session = Session.create("Export consistency")
    session.place("iec.terminals.x_2p5", ref="X1", x=40, y=40)
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"notes": "Spare - do not wire"},
    )
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q1",
        x=40,
        y=80,
        properties={"notes": "Order with auxiliary contact"},
    )
    session.place(
        "iec.breakers.mcb_1p_16a",
        ref="Q2",
        x=80,
        y=80,
        properties={"notes": "Use customer-supplied spare"},
    )

    expected_notes = {
        "X1, X2": "Spare - do not wire",
        "Q1, Q2": "Order with auxiliary contact; Use customer-supplied spare",
    }

    direct = grouped_rows(session.project, session.catalog)
    for ref, want_note in expected_notes.items():
        row = _row_by_ref(direct, ref)
        assert row["qty"] == "2"
        assert row["notes"] == want_note

    # Grouped BOM CSV export
    csv_path = tmp_path / "bom_grouped.csv"
    session.export_bom(csv_path, grouped=True)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        raw_csv_rows = list(csv.DictReader(handle))
    parsed_csv_rows = read_bom_csv(csv_path)
    for csv_rows in (raw_csv_rows, parsed_csv_rows):
        for ref, want_note in expected_notes.items():
            row = _row_by_ref(csv_rows, ref)
            assert row["qty"] == "2"
            assert row["notes"] == want_note

    # JSON export and package export consistency
    json_path = tmp_path / "project.json"
    session.export_json(json_path)
    reloaded_project = Project.model_validate_json(json_path.read_text(encoding="utf-8"))
    from_json_rows = grouped_rows(reloaded_project, session.catalog)
    assert from_json_rows == direct
    roundtripped_json = json.loads(json.dumps(direct))
    assert roundtripped_json == direct

    pkg_dir = tmp_path / "pkg"
    session.export_package(pkg_dir, pdf=False)
    pkg_bom_rows = read_bom_csv(pkg_dir / "bom_grouped.csv")
    pkg_project = Project.model_validate_json((pkg_dir / "project.json").read_text(encoding="utf-8"))
    pkg_direct = grouped_rows(pkg_project, session.catalog)
    for ref, want_note in expected_notes.items():
        assert _row_by_ref(pkg_bom_rows, ref)["notes"] == want_note
        assert _row_by_ref(pkg_direct, ref)["notes"] == want_note

    # Render (print package) BOM report rows and PDF export consistency
    plan = plan_print_package(session, sections=["bom"])
    rendered_rows = plan._report_rows[("bom", "")]
    for ref, want_note in expected_notes.items():
        row = _row_by_ref(rendered_rows, ref)
        assert row["qty"] == "2"
        assert row["notes"] == want_note

    pdf_path = tmp_path / "bom.pdf"
    session.print_package(pdf_path, sections=["bom"])
    assert pdf_path.exists()
    pdf_text = extract_pdf_text(pdf_path)
    assert "X1, X2" in pdf_text
    assert "Q1, Q2" in pdf_text

    # Quote grouping remains consistent with grouped BOM
    quote = build_quote(session.project, session.catalog, session.parts)
    by_refs = {str(part["refs"]): int(part["qty"]) for part in quote["parts"]}
    assert by_refs["X1, X2"] == 2
    assert by_refs["Q1, Q2"] == 2


def test_grouped_bom_different_groups_and_panels_do_not_leak_notes() -> None:
    session = Session.create("Group isolation")
    session.place(
        "iec.terminals.x_2p5",
        ref="X1",
        x=40,
        y=40,
        properties={"part_number": "PN-A"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=60,
        y=40,
        properties={"part_number": "PN-A", "notes": "Group A note"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X3",
        x=80,
        y=40,
        properties={"part_number": "PN-B", "notes": "Group B first"},
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X4",
        x=100,
        y=40,
        properties={"part_number": "PN-B", "notes": "Group B second"},
    )
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=40, y=80)

    rows = grouped_rows(session.project, session.catalog)
    assert _row_by_ref(rows, "X1, X2")["notes"] == "Group A note"
    assert _row_by_ref(rows, "X3, X4")["notes"] == "Group B first; Group B second"
    assert _row_by_ref(rows, "Q1")["notes"] == ""

    multi = Session.create("Multi panel notes")
    multi.add_panel("CP1", name="Main", enclosure_id=_PANEL_MAIN_ENCLOSURE)
    multi.add_panel("RIO2", name="Remote", enclosure_id=_PANEL_REMOTE_ENCLOSURE)
    multi.place("iec.relays.k_4co_24vdc", ref="K1", x=40, y=40, sheet_id="main", panel="CP1")
    multi.place(
        "iec.relays.k_4co_24vdc",
        ref="K2",
        x=80,
        y=40,
        sheet_id="main",
        panel="CP1",
        properties={"notes": "CP1 spare relay"},
    )
    multi.place(
        "iec.relays.k_4co_24vdc",
        ref="K3",
        x=120,
        y=40,
        sheet_id="main",
        panel="RIO2",
        properties={"notes": "RIO2 field interface"},
    )
    multi.place(
        "iec.relays.k_4co_24vdc",
        ref="K4",
        x=160,
        y=40,
        sheet_id="main",
        panel="RIO2",
        properties={"notes": "RIO2 verify coil"},
    )

    split = grouped_rows(multi.project, multi.catalog)
    cp1_row = _row_by_ref(split, "K1, K2")
    rio2_row = _row_by_ref(split, "K3, K4")
    assert cp1_row["panel"] == "CP1"
    assert cp1_row["notes"] == "CP1 spare relay"
    assert "RIO2" not in cp1_row["notes"]
    assert rio2_row["panel"] == "RIO2"
    assert rio2_row["notes"] == "RIO2 field interface; RIO2 verify coil"
    assert "CP1" not in rio2_row["notes"]

    cp1_only = bom_for_panel(multi.project, multi.catalog, "CP1")
    rio2_only = bom_for_panel(multi.project, multi.catalog, "RIO2")
    assert _row_by_ref(cp1_only, "K1, K2")["notes"] == "CP1 spare relay"
    assert _row_by_ref(rio2_only, "K3, K4")["notes"] == "RIO2 field interface; RIO2 verify coil"

    rolled = grouped_rows(multi.project, multi.catalog, by_panel=False)
    all_relays = _row_by_ref(rolled, "K1, K2, K3, K4")
    assert all_relays["qty"] == "4"
    assert all_relays["panel"] == "CP1, RIO2"
    assert all_relays["notes"] == "CP1 spare relay; RIO2 field interface; RIO2 verify coil"


def test_grouped_bom_accumulates_accessory_and_jumper_notes() -> None:
    session = Session.create("Accessories and jumpers")
    session.place(
        "iec.relays.k_4co_24vdc",
        ref="A1",
        x=40,
        y=40,
        properties={
            "io_module": True,
            "manufacturer": "GenericMfr",
            "bom_accessories": [
                {"catalog": "ACC-RTB-18", "description": "Removable terminal block", "note": ""},
                {"catalog": "ACC-END-1", "description": "End clamp", "note": "Left side"},
            ],
        },
    )
    session.place(
        "iec.relays.k_4co_24vdc",
        ref="A2",
        x=80,
        y=40,
        properties={
            "io_module": True,
            "manufacturer": "GenericMfr",
            "bom_accessories": [
                {
                    "catalog": "ACC-RTB-18",
                    "description": "Removable terminal block",
                    "note": "Spare terminal block",
                },
                {"catalog": "ACC-END-1", "description": "End clamp", "note": "Right side"},
            ],
        },
    )

    for idx in range(1, 5):
        session.place("iec.terminals.phoenix_ut_2p5", ref=f"X1-{idx}", x=140, y=20 * idx)
    session.jumper_terminals(["X1-1", "X1-2"], group="J1")
    session.jumper_terminals(["X1-3", "X1-4"], group="J2")

    rows = grouped_rows(session.project, session.catalog)
    rtb = next(row for row in rows if row["catalog"] == "ACC-RTB-18")
    assert rtb["qty"] == "2"
    assert rtb["ref"] == "A1, A2"
    assert rtb["notes"] == "Spare terminal block"

    clamp = next(row for row in rows if row["catalog"] == "ACC-END-1")
    assert clamp["qty"] == "2"
    assert clamp["ref"] == "A1, A2"
    assert clamp["notes"] == "Left side; Right side"

    jumper = next(row for row in rows if row["category"] == "connection.jumper")
    assert jumper["qty"] == "2"
    assert jumper["ref"] == "J1, J2"
    assert "J1 on X1 X1-1–X1-2" in jumper["notes"]
    assert "J2 on X1 X1-3–X1-4" in jumper["notes"]
    assert jumper["notes"] == "J1 on X1 X1-1–X1-2; J2 on X1 X1-3–X1-4"


def test_grouped_bom_preserves_repeated_ref_bucket_and_occurrence_notes() -> None:
    session = Session.create("Repeated ref notes")
    session.place(
        "iec.terminals.x_2p5",
        ref="X1",
        x=40,
        y=40,
        properties={"notes": "Original note"},
    )
    session.sheet().components.append(
        Component(
            id="X1",
            library_id="iec.terminals.x_2p5",
            x=60,
            y=40,
            properties={
                "description": "Different description",
                "notes": "Layout note",
            },
        )
    )
    session.place(
        "iec.terminals.x_2p5",
        ref="X2",
        x=80,
        y=40,
        properties={"description": "Different description"},
    )

    session.place(
        "iec.relays.k_4co_24vdc",
        ref="K1",
        x=40,
        y=90,
        properties={"notes": "Schematic note"},
    )
    session.add_sheet("extra", kind="schematic")
    session.project.sheet("extra").components.append(
        Component(
            id="K1",
            library_id="iec.relays.k_4co_24vdc",
            x=40,
            y=90,
            properties={"notes": "Panel representation note"},
        )
    )

    rows = grouped_rows(session.project, session.catalog)
    x1_row = _row_by_ref(rows, "X1")
    assert x1_row["qty"] == "1"
    assert x1_row["notes"] == "Original note"

    x2_row = _row_by_ref(rows, "X2")
    assert x2_row["qty"] == "1"
    assert x2_row["description"] == "Different description"
    assert x2_row["notes"] == "Layout note"

    k1_row = _row_by_ref(rows, "K1")
    assert k1_row["qty"] == "1"
    assert k1_row["sheet"] == "main,extra"
    assert k1_row["notes"] == "Schematic note; Panel representation note"
