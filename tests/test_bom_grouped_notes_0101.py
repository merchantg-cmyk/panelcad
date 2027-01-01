"""Regression tests for grouped BOM note accumulation."""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path
from typing import Any

import pytest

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


def _edit_csv_rows(
    path: Path,
    predicate: Any,
    updates: dict[str, str],
) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames is not None
        fieldnames = list(reader.fieldnames)
        rows = list(reader)
    edited = 0
    for row in rows:
        if predicate(row):
            for key, value in updates.items():
                assert key in fieldnames, f"missing column {key!r} in {fieldnames!r}"
                row[key] = value
            edited += 1
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(rows)
    return edited


def _all_component_properties(session: Session) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (sheet.id, comp.id): copy.deepcopy(comp.properties)
        for sheet in session.project.sheets
        for comp in sheet.components
    }


def _relay_spec(standard: str) -> tuple[str, str]:
    if standard == "NEMA":
        return "nema.relays.k_4co_24vdc", "CR"
    return "iec.relays.k_4co_24vdc", "K"


def _breaker_spec(standard: str) -> tuple[str, str]:
    if standard == "NEMA":
        return "nema.breakers.mcb_3p_32a", "CB"
    return "iec.breakers.mcb_3p_32a", "Q"


def _make_three_copy_relay_session(
    standard: str,
    *,
    explicit_empty_first: bool = False,
    shared_props: dict[str, Any] | None = None,
) -> tuple[Session, tuple[str, str, str]]:
    library_id, prefix = _relay_spec(standard)
    refs = (f"{prefix}1", f"{prefix}2", f"{prefix}3")
    session = Session.create(f"Three copy notes {standard}")
    session.set_title_block(standard=standard)
    base = dict(shared_props or {})
    first_props = {**base, "notes": ""} if explicit_empty_first else dict(base)
    session.place(library_id, ref=refs[0], x=40, y=40, properties=first_props or None)
    session.place(
        library_id,
        ref=refs[1],
        x=80,
        y=40,
        properties={**base, "notes": "Customer supplied"},
    )
    session.place(
        library_id,
        ref=refs[2],
        x=120,
        y=40,
        properties={**base, "notes": "Verify 24VDC coil"},
    )
    return session, refs


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize("explicit_empty_first", (False, True))
def test_grouped_bom_roundtrip_three_copies_preserves_per_copy_notes(
    standard: str,
    explicit_empty_first: bool,
    tmp_path: Path,
) -> None:
    session, (ref1, ref2, ref3) = _make_three_copy_relay_session(
        standard,
        explicit_empty_first=explicit_empty_first,
    )
    project_path = tmp_path / f"three_copies_{standard.lower()}_{explicit_empty_first}.pcad.yaml"
    session.save(project_path)

    before_props = _all_component_properties(session)
    before_flat = instance_rows(session.project, session.catalog)
    before_grouped = grouped_rows(session.project, session.catalog)
    undo_before = list(session.undo_command_names())

    csv_path = tmp_path / f"grouped_three_{standard.lower()}_{explicit_empty_first}.csv"
    session.export_bom(csv_path, grouped=True)
    exported = _row_by_ref(read_bom_csv(csv_path), f"{ref1}, {ref2}, {ref3}")
    assert exported["qty"] == "3"
    assert exported["notes"] == "Customer supplied; Verify 24VDC coil"

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert result["created"] == []
    assert result["skipped"] == []

    sheet = session.sheet()
    if explicit_empty_first:
        assert sheet.component(ref1).properties["notes"] == ""
    else:
        assert "notes" not in sheet.component(ref1).properties
    assert sheet.component(ref2).properties["notes"] == "Customer supplied"
    assert sheet.component(ref3).properties["notes"] == "Verify 24VDC coil"

    assert _all_component_properties(session) == before_props
    assert instance_rows(session.project, session.catalog) == before_flat
    assert grouped_rows(session.project, session.catalog) == before_grouped
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_grouped_bom_roundtrip_two_copies_preserves_distinct_notes(
    standard: str,
    tmp_path: Path,
) -> None:
    library_id, prefix = _relay_spec(standard)
    ref1, ref2 = f"{prefix}1", f"{prefix}2"
    session = Session.create(f"Two copy notes {standard}")
    session.set_title_block(standard=standard)
    session.place(library_id, ref=ref1, x=40, y=40, properties={"notes": "Note 1"})
    session.place(library_id, ref=ref2, x=80, y=40, properties={"notes": "Note 2"})

    project_path = tmp_path / f"two_copies_{standard.lower()}.pcad.yaml"
    session.save(project_path)
    before_props = _all_component_properties(session)
    undo_before = list(session.undo_command_names())

    csv_path = tmp_path / f"grouped_two_{standard.lower()}.csv"
    session.export_bom(csv_path, grouped=True)
    exported = _row_by_ref(read_bom_csv(csv_path), f"{ref1}, {ref2}")
    assert exported["qty"] == "2"
    assert exported["notes"] == "Note 1; Note 2"

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert result["created"] == []
    assert result["skipped"] == []

    sheet = session.sheet()
    assert sheet.component(ref1).properties["notes"] == "Note 1"
    assert sheet.component(ref2).properties["notes"] == "Note 2"
    assert _all_component_properties(session) == before_props
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_grouped_bom_roundtrip_edited_notes_applies_to_group(
    standard: str,
    tmp_path: Path,
) -> None:
    session, (ref1, ref2, ref3) = _make_three_copy_relay_session(standard)
    project_path = tmp_path / f"edited_notes_{standard.lower()}.pcad.yaml"
    session.save(project_path)
    undo_before = list(session.undo_command_names())

    csv_path = tmp_path / f"grouped_edit_notes_{standard.lower()}.csv"
    session.export_bom(csv_path, grouped=True)
    assert (
        _edit_csv_rows(
            csv_path,
            lambda row: row["ref"] == f"{ref1}, {ref2}, {ref3}",
            {"notes": "Use UL listed spare"},
        )
        == 1
    )

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert result["created"] == []
    assert result["skipped"] == []

    sheet = session.sheet()
    for ref in (ref1, ref2, ref3):
        assert sheet.component(ref).properties["notes"] == "Use UL listed spare"
    grouped = _row_by_ref(grouped_rows(session.project, session.catalog), f"{ref1}, {ref2}, {ref3}")
    assert grouped["notes"] == "Use UL listed spare"
    assert list(session.undo_command_names()) == [*undo_before, "import_bom"]
    assert "Use UL listed spare" in session.preview_diff()


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize(
    ("edited_field", "new_value"),
    (
        ("part_number", "PN-UPDATED-24V"),
        ("manufacturer", "GenericMaker"),
    ),
)
def test_grouped_bom_roundtrip_other_column_edit_preserves_per_copy_notes(
    standard: str,
    edited_field: str,
    new_value: str,
    tmp_path: Path,
) -> None:
    session, (ref1, ref2, ref3) = _make_three_copy_relay_session(
        standard,
        shared_props={"manufacturer": "InitialMaker", "part_number": "PN-ORIG-24V"},
    )
    project_path = tmp_path / f"other_col_{standard.lower()}_{edited_field}.pcad.yaml"
    session.save(project_path)
    undo_before = list(session.undo_command_names())

    csv_path = tmp_path / f"grouped_other_{standard.lower()}_{edited_field}.csv"
    session.export_bom(csv_path, grouped=True)
    exported = _row_by_ref(read_bom_csv(csv_path), f"{ref1}, {ref2}, {ref3}")
    assert exported["notes"] == "Customer supplied; Verify 24VDC coil"

    assert (
        _edit_csv_rows(
            csv_path,
            lambda row: row["ref"] == f"{ref1}, {ref2}, {ref3}",
            {edited_field: new_value},
        )
        == 1
    )

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert result["created"] == []
    assert result["skipped"] == []

    sheet = session.sheet()
    for ref in (ref1, ref2, ref3):
        assert sheet.component(ref).properties[edited_field] == new_value
    assert "notes" not in sheet.component(ref1).properties
    assert sheet.component(ref2).properties["notes"] == "Customer supplied"
    assert sheet.component(ref3).properties["notes"] == "Verify 24VDC coil"

    assert list(session.undo_command_names()) == [*undo_before, "import_bom"]
    diff_lines = [
        line
        for line in session.preview_diff().splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    assert any(new_value in line for line in diff_lines)
    assert not any("notes:" in line for line in diff_lines)


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize(
    ("updates", "expected_part", "expected_mfr", "expect_catalog_key"),
    (
        (
            {"part_number": "1489-M3C200"},
            "1489-M3C200",
            "Allen-Bradley",
            "Allen-Bradley|1489-m3c200",
        ),
        (
            {"manufacturer": "CustomMaker"},
            "1489-M3C160",
            "CustomMaker",
            None,
        ),
    ),
)
def test_grouped_bom_roundtrip_catalog_substitution_preserves_per_copy_notes(
    standard: str,
    updates: dict[str, str],
    expected_part: str,
    expected_mfr: str,
    expect_catalog_key: str | None,
    tmp_path: Path,
) -> None:
    library_id, prefix = _breaker_spec(standard)
    ref1, ref2, ref3 = f"{prefix}1", f"{prefix}2", f"{prefix}3"
    session = Session.create(f"Grouped catalog sub {standard}")
    session.set_title_block(standard=standard)
    session.place(library_id, ref=ref1, x=40, y=40)
    session.place(library_id, ref=ref2, x=80, y=40, properties={"notes": "Customer supplied"})
    session.place(library_id, ref=ref3, x=120, y=40, properties={"notes": "Verify 24VDC coil"})
    for ref in (ref1, ref2, ref3):
        session.assign_part(ref, "1489-M3C160", manufacturer="Allen-Bradley")

    project_path = tmp_path / f"sub_{standard.lower()}_{expected_mfr}.pcad.yaml"
    session.save(project_path)

    csv_path = tmp_path / f"sub_{standard.lower()}_{expected_mfr}.csv"
    session.export_bom(csv_path, grouped=True)
    exported = _row_by_ref(read_bom_csv(csv_path), f"{ref1}, {ref2}, {ref3}")
    assert exported["notes"] == "Customer supplied; Verify 24VDC coil"

    assert (
        _edit_csv_rows(
            csv_path,
            lambda row: row["ref"] == f"{ref1}, {ref2}, {ref3}",
            updates,
        )
        == 1
    )

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []

    sheet = session.sheet()
    for ref in (ref1, ref2, ref3):
        props = sheet.component(ref).properties
        assert props["part_number"] == expected_part
        assert props["manufacturer"] == expected_mfr
        if expect_catalog_key is None:
            assert "catalog_key" not in props
        else:
            assert props["catalog_key"] == expect_catalog_key
    assert "notes" not in sheet.component(ref1).properties
    assert sheet.component(ref2).properties["notes"] == "Customer supplied"
    assert sheet.component(ref3).properties["notes"] == "Verify 24VDC coil"

    diff_lines = [
        line
        for line in session.preview_diff().splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    assert not any("notes:" in line for line in diff_lines)


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_grouped_bom_roundtrip_single_ref_and_blank_incoming_notes(
    standard: str,
    tmp_path: Path,
) -> None:
    relay_id, relay_prefix = _relay_spec(standard)
    breaker_id, breaker_prefix = _breaker_spec(standard)
    single_noted = f"{breaker_prefix}1"
    single_blank = f"{breaker_prefix}2"
    grp_a, grp_b = f"{relay_prefix}1", f"{relay_prefix}2"

    session = Session.create(f"Single and blank {standard}")
    session.set_title_block(standard=standard)
    session.place(
        breaker_id,
        ref=single_noted,
        x=40,
        y=40,
        properties={"part_number": "PN-SINGLE-1", "notes": "Single copy note"},
    )
    session.place(
        breaker_id,
        ref=single_blank,
        x=80,
        y=40,
        properties={"part_number": "PN-SINGLE-2"},
    )
    session.place(relay_id, ref=grp_a, x=40, y=90)
    session.place(relay_id, ref=grp_b, x=80, y=90, properties={"notes": "Customer supplied"})

    project_path = tmp_path / f"single_blank_{standard.lower()}.pcad.yaml"
    session.save(project_path)
    before_props = _all_component_properties(session)
    undo_before = list(session.undo_command_names())

    # 1. Unedited grouped round-trip preserves single-ref and one-noted-in-pair notes without changes.
    csv_path = tmp_path / f"single_blank_{standard.lower()}.csv"
    session.export_bom(csv_path, grouped=True)
    assert _row_by_ref(read_bom_csv(csv_path), f"{grp_a}, {grp_b}")["notes"] == "Customer supplied"

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert _all_component_properties(session) == before_props
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."

    # 2. Blank incoming notes cell preserves existing notes on both single-ref and multi-ref rows.
    blank_csv = tmp_path / f"blank_notes_{standard.lower()}.csv"
    session.export_bom(blank_csv, grouped=True)
    assert _edit_csv_rows(blank_csv, lambda _row: True, {"notes": ""}) == 3
    blank_res = session.import_bom(blank_csv, place_missing=False)
    assert blank_res["errors"] == []
    assert blank_res["warnings"] == []
    assert _all_component_properties(session) == before_props
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."

    # 3. Editing single-ref notes (both existing note and previously blank note) applies normally.
    edit_csv = tmp_path / f"edit_single_{standard.lower()}.csv"
    session.export_bom(edit_csv, grouped=True)
    assert (
        _edit_csv_rows(
            edit_csv,
            lambda row: row["ref"] == single_noted,
            {"notes": "Updated single note"},
        )
        == 1
    )
    assert (
        _edit_csv_rows(
            edit_csv,
            lambda row: row["ref"] == single_blank,
            {"notes": "Added single note"},
        )
        == 1
    )
    edit_res = session.import_bom(edit_csv, place_missing=False)
    assert edit_res["errors"] == []
    assert edit_res["warnings"] == []
    sheet = session.sheet()
    assert sheet.component(single_noted).properties["notes"] == "Updated single note"
    assert sheet.component(single_blank).properties["notes"] == "Added single note"
    assert "notes" not in sheet.component(grp_a).properties
    assert sheet.component(grp_b).properties["notes"] == "Customer supplied"


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_grouped_bom_roundtrip_repeated_multisymbol_representations_and_placeholders(
    standard: str,
    tmp_path: Path,
) -> None:
    relay_id, relay_prefix = _relay_spec(standard)
    breaker_id, breaker_prefix = _breaker_spec(standard)
    single_rep = f"{breaker_prefix}1"
    grp1, grp2 = f"{relay_prefix}1", f"{relay_prefix}2"
    ph1, ph2 = f"{relay_prefix}10", f"{relay_prefix}11"

    session = Session.create(f"Multi symbol roundtrip {standard}")
    session.set_title_block(standard=standard)
    session.place(
        breaker_id,
        ref=single_rep,
        x=40,
        y=40,
        properties={"manufacturer": "InitialMaker", "notes": "Schematic note"},
    )
    session.place(
        relay_id,
        ref=grp1,
        x=80,
        y=40,
        properties={"part_number": "PN-MS-1"},
    )
    session.place(
        relay_id,
        ref=grp2,
        x=120,
        y=40,
        properties={"part_number": "PN-MS-1", "notes": "Customer supplied"},
    )
    session.place(
        relay_id,
        ref=ph1,
        x=40,
        y=100,
        properties={"part_number": "PN-PH-1", "placeholder_footprint": True},
    )
    session.place(
        relay_id,
        ref=ph2,
        x=80,
        y=100,
        properties={
            "part_number": "PN-PH-1",
            "placeholder_footprint": True,
            "notes": "Customer supplied",
        },
    )

    session.add_sheet("extra", kind="schematic")
    extra = session.project.sheet("extra")
    extra.components.append(
        Component(
            id=single_rep,
            library_id=breaker_id,
            x=40,
            y=40,
            properties={"manufacturer": "InitialMaker", "notes": "Panel representation note"},
        )
    )
    extra.components.append(
        Component(
            id=grp1,
            library_id=relay_id,
            x=80,
            y=40,
            properties={"part_number": "PN-MS-1", "notes": "Panel layout note"},
        )
    )
    extra.components.append(
        Component(
            id=grp2,
            library_id=relay_id,
            x=120,
            y=40,
            properties={"part_number": "PN-MS-1", "notes": "Verify 24VDC coil"},
        )
    )

    project_path = tmp_path / f"multisymbol_{standard.lower()}.pcad.yaml"
    session.save(project_path)
    before_props = _all_component_properties(session)
    undo_before = list(session.undo_command_names())

    # 1. Unedited grouped round-trip preserves repeated-representation and placeholder notes.
    csv_path = tmp_path / f"multisymbol_{standard.lower()}.csv"
    session.export_bom(csv_path, grouped=True)
    parsed = read_bom_csv(csv_path)
    assert _row_by_ref(parsed, single_rep)["notes"] == "Schematic note; Panel representation note"
    assert (
        _row_by_ref(parsed, f"{grp1}, {grp2}")["notes"]
        == "Customer supplied; Panel layout note; Verify 24VDC coil"
    )
    assert (
        _row_by_ref(parsed, f"{ph1}, {ph2}")["notes"]
        == "PLACEHOLDER footprint; Customer supplied PLACEHOLDER footprint"
    )

    res = session.import_bom(csv_path, place_missing=False)
    assert res["errors"] == []
    assert res["warnings"] == []
    assert _all_component_properties(session) == before_props
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."

    # 2. Editing part_number/manufacturer preserves individual multi-symbol notes.
    sub_csv = tmp_path / f"multisymbol_sub_{standard.lower()}.csv"
    session.export_bom(sub_csv, grouped=True)
    assert (
        _edit_csv_rows(
            sub_csv,
            lambda row: row["ref"] == single_rep,
            {"manufacturer": "UpdatedMaker"},
        )
        == 1
    )
    assert (
        _edit_csv_rows(
            sub_csv,
            lambda row: row["ref"] == f"{grp1}, {grp2}",
            {"part_number": "PN-MS-2"},
        )
        == 1
    )
    sub_res = session.import_bom(sub_csv, place_missing=False)
    assert sub_res["errors"] == []
    assert sub_res["warnings"] == []

    main_sheet = session.project.sheet("main")
    assert main_sheet.component(single_rep).properties["manufacturer"] == "UpdatedMaker"
    assert extra.component(single_rep).properties["manufacturer"] == "UpdatedMaker"
    assert main_sheet.component(single_rep).properties["notes"] == "Schematic note"
    assert extra.component(single_rep).properties["notes"] == "Panel representation note"

    for ref in (grp1, grp2):
        assert main_sheet.component(ref).properties["part_number"] == "PN-MS-2"
        assert extra.component(ref).properties["part_number"] == "PN-MS-2"
    assert "notes" not in main_sheet.component(grp1).properties
    assert main_sheet.component(grp2).properties["notes"] == "Customer supplied"
    assert extra.component(grp1).properties["notes"] == "Panel layout note"
    assert extra.component(grp2).properties["notes"] == "Verify 24VDC coil"
    assert "notes" not in main_sheet.component(ph1).properties
    assert main_sheet.component(ph2).properties["notes"] == "Customer supplied"

    # 3. Explicitly editing notes on multi-symbol and placeholder rows updates all copies.
    edit_csv = tmp_path / f"multisymbol_edit_{standard.lower()}.csv"
    session.export_bom(edit_csv, grouped=True)
    assert (
        _edit_csv_rows(
            edit_csv,
            lambda row: row["ref"] in {single_rep, f"{ph1}, {ph2}"},
            {"notes": "Use UL listed spare"},
        )
        == 2
    )
    edit_res = session.import_bom(edit_csv, place_missing=False)
    assert edit_res["errors"] == []
    assert edit_res["warnings"] == []
    assert main_sheet.component(single_rep).properties["notes"] == "Use UL listed spare"
    assert extra.component(single_rep).properties["notes"] == "Use UL listed spare"
    assert main_sheet.component(ph1).properties["notes"] == "Use UL listed spare"
    assert main_sheet.component(ph2).properties["notes"] == "Use UL listed spare"


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_grouped_bom_roundtrip_with_panel_layout_sheet_representations(
    standard: str,
    tmp_path: Path,
) -> None:
    library_id, prefix = _breaker_spec(standard)
    ref1, ref2 = f"{prefix}1", f"{prefix}2"
    session = Session.create(f"Layout sheet roundtrip {standard}")
    session.set_title_block(standard=standard)
    session.place(library_id, ref=ref1, x=40, y=40)
    session.place(library_id, ref=ref2, x=80, y=40)
    for ref in (ref1, ref2):
        session.assign_part(ref, "1489-M3C160", manufacturer="Allen-Bradley")

    session.add_sheet("enclosure", kind="panel_layout")
    session.set_enclosure(width_mm=600, height_mm=800, depth_mm=250, sheet_id="enclosure")
    session.layout_from_schematic("enclosure")

    main_sheet = session.project.sheet("main")
    layout_sheet = session.project.sheet("enclosure")
    main_sheet.component(ref1).properties["notes"] = "Customer supplied"
    main_sheet.component(ref2).properties["notes"] = "Verify 24VDC coil"
    layout_sheet.component(ref2).properties["notes"] = "Mount top rail"

    project_path = tmp_path / f"layout_roundtrip_{standard.lower()}.pcad.yaml"
    session.save(project_path)
    before_props = _all_component_properties(session)
    undo_before = list(session.undo_command_names())

    csv_path = tmp_path / f"layout_roundtrip_{standard.lower()}.csv"
    session.export_bom(csv_path, grouped=True)
    exported = _row_by_ref(read_bom_csv(csv_path), f"{ref1}, {ref2}")
    assert exported["notes"] == "Customer supplied; Verify 24VDC coil; Mount top rail"

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []
    assert _all_component_properties(session) == before_props
    assert list(session.undo_command_names()) == undo_before
    assert session.preview_diff() == "No text difference."

    # Substitute to another valid catalog SKU while leaving joined notes unchanged.
    sub_csv = tmp_path / f"layout_sub_{standard.lower()}.csv"
    session.export_bom(sub_csv, grouped=True)
    assert (
        _edit_csv_rows(
            sub_csv,
            lambda row: row["ref"] == f"{ref1}, {ref2}",
            {"part_number": "1489-M3C200"},
        )
        == 1
    )
    sub_res = session.import_bom(sub_csv, place_missing=False)
    assert sub_res["errors"] == []
    assert sub_res["warnings"] == []
    for sheet in (main_sheet, layout_sheet):
        for ref in (ref1, ref2):
            assert sheet.component(ref).properties["part_number"] == "1489-M3C200"
            assert sheet.component(ref).properties["catalog_key"] == "Allen-Bradley|1489-m3c200"
    assert main_sheet.component(ref1).properties["notes"] == "Customer supplied"
    assert "notes" not in layout_sheet.component(ref1).properties
    assert main_sheet.component(ref2).properties["notes"] == "Verify 24VDC coil"
    assert layout_sheet.component(ref2).properties["notes"] == "Mount top rail"
