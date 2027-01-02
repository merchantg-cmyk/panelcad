"""Regression tests for BOM import quantity validation and parsing."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from panelcad import Session
from panelcad.core.models import Component
from panelcad.io import bom as bom_mod
from panelcad.io.bom import apply_bom_rows, grouped_rows, read_bom_csv
from panelcad.library.panel import NEEDS_INFO_LIBRARY_ID
from panelcad.reconstruct.placeholder import is_needs_info_component

_INVALID_QTY_STRINGS = (
    "0",
    "-3",
    "2.5",
    "two",
    "?",
    "inf",
    "-inf",
    "nan",
    "1 2",
    "1,23",
)

_INVALID_QTY_EXTRA_STRINGS = (
    "0.0",
    "+0",
    "-0",
    "+inf",
    "Infinity",
    "NaN",
    "1,000.5",
    "1 000",
    "1, 000",
    "2.00000000000000001",
)

_INVALID_QTY_NUMERIC: tuple[Any, ...] = (
    0,
    0.0,
    -3,
    -3.0,
    2.5,
    float("inf"),
    float("-inf"),
    float("nan"),
    True,
    False,
    Decimal("0"),
    Decimal("-2"),
    Decimal("1.5"),
    Decimal("NaN"),
    Decimal("Infinity"),
    Decimal("-Infinity"),
)


def _write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


@pytest.mark.parametrize(
    ("raw_qty", "expected"),
    [
        ("2", 2),
        ("2.0", 2),
        ("", 1),
        ("   ", 1),
        ("+2", 2),
        ("+3.0", 3),
    ],
)
def test_library_import_valid_quantities_csv(
    tmp_path: Path,
    raw_qty: str,
    expected: int,
) -> None:
    session = Session.create("Valid library qty")
    csv_path = _write_csv(
        tmp_path / "lib.csv",
        ["qty", "library_id", "manufacturer", "part_number"],
        [[raw_qty, "iec.terminals.x_2p5", "GenericMaker", "TERM-2P5"]],
    )
    result = session.import_bom(csv_path)
    assert result["errors"] == []
    assert result["skipped"] == []
    assert len(result["created"]) == expected
    assert len(session.sheet().components) == expected
    for comp in session.sheet().components:
        assert comp.library_id == "iec.terminals.x_2p5"
        assert comp.properties["manufacturer"] == "GenericMaker"
        assert comp.properties["part_number"] == "TERM-2P5"


@pytest.mark.parametrize(
    ("raw_qty", "expected"),
    [
        ("2", 2),
        ("2.0", 2),
        ("", 1),
        ("   ", 1),
        ("+2", 2),
        ("+3.0", 3),
    ],
)
def test_vendor_import_valid_quantities_csv(
    tmp_path: Path,
    raw_qty: str,
    expected: int,
) -> None:
    session = Session.create("Valid vendor qty")
    csv_path = _write_csv(
        tmp_path / "vendor.csv",
        ["Part Number", "Description", "Qty", "Manufacturer"],
        [["SENSOR-100", "Optical sensor head", raw_qty, "GenericMaker"]],
    )
    result = session.import_bom(csv_path)
    assert result["errors"] == []
    assert result["skipped"] == []
    assert len(result["created"]) == expected
    assert len(session.sheet().components) == expected
    for comp in session.sheet().components:
        assert is_needs_info_component(comp)
        assert comp.properties["part_number"] == "SENSOR-100"
        assert comp.properties["manufacturer"] == "GenericMaker"


@pytest.mark.parametrize("kind", ("library", "vendor"))
@pytest.mark.parametrize(
    ("raw_qty", "expected"),
    [
        (2, 2),
        (2.0, 2),
        (Decimal("3"), 3),
        (Decimal("2.0"), 2),
        (None, 1),
        ("", 1),
        ("   ", 1),
        ("+2", 2),
    ],
)
def test_apply_bom_rows_valid_numeric_and_blank_inputs(
    kind: str,
    raw_qty: Any,
    expected: int,
) -> None:
    session = Session.create(f"Direct {kind}")
    row: dict[str, Any]
    if kind == "library":
        row = {"qty": raw_qty, "library_id": "iec.terminals.x_2p5", "part_number": "TERM-1"}
    else:
        row = {"qty": raw_qty, "part_number": "PART-1", "description": "Generic device"}
    result = apply_bom_rows(session, [row])
    assert result.errors == []
    assert result.skipped == []
    assert len(result.created) == expected
    assert len(session.sheet().components) == expected


@pytest.mark.parametrize("kind", ("library", "vendor"))
def test_apply_bom_rows_missing_qty_key_defaults_to_one(kind: str) -> None:
    session = Session.create(f"Missing qty key {kind}")
    if kind == "library":
        row = {"library_id": "iec.terminals.x_2p5", "part_number": "TERM-1"}
    else:
        row = {"part_number": "PART-1", "description": "Generic device"}
    result = apply_bom_rows(session, [row])
    assert result.errors == []
    assert len(result.created) == 1
    assert len(session.sheet().components) == 1


@pytest.mark.parametrize("raw_qty", ("1,000", "1,000.0", "+1,000"))
def test_grouped_quantity_1000_library_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_qty: str,
) -> None:
    session = Session.create("Grouped 1000 library")
    placed_calls: list[dict[str, Any]] = []

    def fake_place(
        library_id: str,
        *,
        ref: str | None = None,
        x: float = 0.0,
        y: float = 0.0,
        sheet_id: str | None = None,
    ) -> Component:
        idx = len(placed_calls) + 1
        placed_calls.append(
            {"library_id": library_id, "ref": ref, "x": x, "y": y, "sheet_id": sheet_id}
        )
        return Component(id=f"X{idx}", library_id=library_id, x=x, y=y)

    monkeypatch.setattr(session, "place", fake_place)
    monkeypatch.setattr(bom_mod, "_apply_props", lambda _s, _c, _r: [])

    csv_path = _write_csv(
        tmp_path / "lib_1000.csv",
        ["qty", "library_id", "manufacturer", "part_number"],
        [[raw_qty, "iec.terminals.x_2p5", "GenericMaker", "TERM-1000"]],
    )
    result = session.import_bom(csv_path)
    assert result["errors"] == []
    assert result["skipped"] == []
    assert len(placed_calls) == 1000
    assert len(result["created"]) == 1000
    assert all(call["library_id"] == "iec.terminals.x_2p5" for call in placed_calls)
    assert all(call["ref"] is None for call in placed_calls)
    assert session.sheet().components == []


@pytest.mark.parametrize("raw_qty", ("1,000", "1,000.0", "+1,000"))
def test_grouped_quantity_1000_vendor_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_qty: str,
) -> None:
    from panelcad import needs_info as needs_info_mod

    session = Session.create("Grouped 1000 vendor")
    placed_calls: list[dict[str, Any]] = []

    def fake_place_vendor(
        _session: Any,
        row: dict[str, str],
        ref: str,
        sheet_id: str,
        x: float,
        y: float,
    ) -> Component:
        placed_calls.append(
            {"part_number": row.get("part_number"), "ref": ref, "sheet_id": sheet_id}
        )
        return Component(id=ref, library_id=NEEDS_INFO_LIBRARY_ID, x=x, y=y)

    monkeypatch.setattr(needs_info_mod, "try_place_exact_catalog", lambda *a, **kw: None)
    monkeypatch.setattr(bom_mod, "_next_needs_info_ref", lambda _s, _sid: f"U{len(placed_calls) + 1}")
    monkeypatch.setattr(bom_mod, "_place_vendor_needs_info", fake_place_vendor)

    csv_path = _write_csv(
        tmp_path / "vendor_1000.csv",
        ["Part Number", "Description", "Qty", "Manufacturer"],
        [["SENSOR-1000", "Bulk sensor", raw_qty, "GenericMaker"]],
    )
    result = session.import_bom(csv_path)
    assert result["errors"] == []
    assert result["skipped"] == []
    assert len(placed_calls) == 1000
    assert len(result["created"]) == 1000
    assert all(call["part_number"] == "SENSOR-1000" for call in placed_calls)
    assert session.sheet().components == []


@pytest.mark.parametrize("bad_qty", (*_INVALID_QTY_STRINGS, *_INVALID_QTY_EXTRA_STRINGS))
def test_invalid_quantities_rejected_library_csv(tmp_path: Path, bad_qty: str) -> None:
    session = Session.create("Invalid library qty")
    csv_path = _write_csv(
        tmp_path / "bad_lib.csv",
        ["qty", "library_id", "manufacturer", "part_number"],
        [[bad_qty, "iec.terminals.x_2p5", "GenericMaker", "TERM-BAD"]],
    )
    result = session.import_bom(csv_path)
    assert result["created"] == []
    assert result["updated"] == []
    assert session.sheet().components == []
    assert len(result["errors"]) == 1
    assert "row 2" in result["errors"][0]
    assert bad_qty in result["errors"][0]


@pytest.mark.parametrize("bad_qty", (*_INVALID_QTY_STRINGS, *_INVALID_QTY_EXTRA_STRINGS))
def test_invalid_quantities_rejected_vendor_csv(tmp_path: Path, bad_qty: str) -> None:
    session = Session.create("Invalid vendor qty")
    csv_path = _write_csv(
        tmp_path / "bad_vendor.csv",
        ["Part Number", "Description", "Qty", "Manufacturer"],
        [["SENSOR-BAD", "Optical sensor head", bad_qty, "GenericMaker"]],
    )
    result = session.import_bom(csv_path)
    assert result["created"] == []
    assert result["updated"] == []
    assert session.sheet().components == []
    assert len(result["errors"]) == 1
    assert "row 2" in result["errors"][0]
    assert bad_qty in result["errors"][0]


@pytest.mark.parametrize("kind", ("library", "vendor"))
@pytest.mark.parametrize("bad_qty", _INVALID_QTY_NUMERIC)
def test_invalid_numeric_quantities_rejected_direct_rows(kind: str, bad_qty: Any) -> None:
    session = Session.create(f"Invalid numeric {kind}")
    row: dict[str, Any]
    if kind == "library":
        row = {"qty": bad_qty, "library_id": "iec.terminals.x_2p5", "part_number": "TERM-BAD"}
    else:
        row = {"qty": bad_qty, "part_number": "PART-BAD", "description": "Generic device"}
    result = apply_bom_rows(session, [row])
    assert result.created == []
    assert session.sheet().components == []
    assert len(result.errors) == 1
    assert "row 2" in result.errors[0]
    assert str(bad_qty) in result.errors[0]


def test_mixed_library_csv_continues_after_invalid_rows(tmp_path: Path) -> None:
    session = Session.create("Mixed library")
    csv_path = _write_csv(
        tmp_path / "mixed_lib.csv",
        ["qty", "library_id", "manufacturer", "part_number"],
        [
            ["inf", "iec.terminals.x_2p5", "GenericMaker", "BAD-INF"],
            ["0", "iec.terminals.x_2p5", "GenericMaker", "BAD-ZERO"],
            ["2.5", "iec.terminals.x_2p5", "GenericMaker", "BAD-FRAC"],
            ["1,23", "iec.terminals.x_2p5", "GenericMaker", "BAD-COMMA"],
            ["3", "iec.terminals.x_2p5", "GenericMaker", "GOOD-TERM"],
        ],
    )
    result = session.import_bom(csv_path)
    assert len(result["errors"]) == 4
    assert "row 2" in result["errors"][0] and "inf" in result["errors"][0]
    assert "row 3" in result["errors"][1] and "0" in result["errors"][1]
    assert "row 4" in result["errors"][2] and "2.5" in result["errors"][2]
    assert "row 5" in result["errors"][3] and "1,23" in result["errors"][3]
    assert len(result["created"]) == 3
    assert len(session.sheet().components) == 3
    assert all(comp.properties.get("part_number") == "GOOD-TERM" for comp in session.sheet().components)


def test_mixed_vendor_csv_continues_after_invalid_rows(tmp_path: Path) -> None:
    session = Session.create("Mixed vendor")
    csv_path = _write_csv(
        tmp_path / "mixed_vendor.csv",
        ["Part Number", "Description", "Qty", "Manufacturer"],
        [
            ["BAD-QMARK", "Unknown qty part", "?", "GenericMaker"],
            ["BAD-NEG", "Negative qty part", "-3", "GenericMaker"],
            ["BAD-INF", "Infinite qty part", "inf", "GenericMaker"],
            ["BAD-SPACE", "Spaced qty part", "1 2", "GenericMaker"],
            ["GOOD-SENS", "Valid sensor", "2", "GenericMaker"],
        ],
    )
    result = session.import_bom(csv_path)
    assert len(result["errors"]) == 4
    assert "row 2" in result["errors"][0] and "?" in result["errors"][0]
    assert "row 3" in result["errors"][1] and "-3" in result["errors"][1]
    assert "row 4" in result["errors"][2] and "inf" in result["errors"][2]
    assert "row 5" in result["errors"][3] and "1 2" in result["errors"][3]
    assert len(result["created"]) == 2
    assert len(session.sheet().components) == 2
    assert all(comp.properties.get("part_number") == "GOOD-SENS" for comp in session.sheet().components)


@pytest.mark.parametrize("bad_qty", ("0", "-3", "2.5", "two", "?", "inf", "-inf", "nan", "1 2", "1,23"))
def test_existing_referenced_row_ignores_invalid_quantity(tmp_path: Path, bad_qty: str) -> None:
    session = Session.create("Existing ref")
    session.place("iec.breakers.mcb_1p_16a", ref="Q1", x=40, y=40)
    csv_path = _write_csv(
        tmp_path / "existing_ref.csv",
        ["ref", "qty", "library_id", "manufacturer", "part_number"],
        [["Q1", bad_qty, "iec.breakers.mcb_1p_16a", "GenericMaker", "BRK-16A"]],
    )
    result = session.import_bom(csv_path)
    assert result["errors"] == []
    assert result["created"] == []
    assert result["updated"] == ["Q1"]
    comp = session.sheet().component("Q1")
    assert comp.properties["manufacturer"] == "GenericMaker"
    assert comp.properties["part_number"] == "BRK-16A"


@pytest.mark.parametrize("bad_qty", ("0", "-3", "2.5", "two", "?", "inf", "-inf", "nan", "1 2", "1,23"))
def test_new_referenced_library_row_places_by_refs_despite_invalid_quantity(
    tmp_path: Path,
    bad_qty: str,
) -> None:
    session = Session.create("New ref library")
    csv_path = _write_csv(
        tmp_path / "new_ref_lib.csv",
        ["ref", "qty", "library_id", "manufacturer", "part_number"],
        [["X1, X2", bad_qty, "iec.terminals.x_2p5", "GenericMaker", "TERM-REF"]],
    )
    result = session.import_bom(csv_path, place_missing=True)
    assert result["errors"] == []
    assert result["created"] == ["X1", "X2"]
    assert {comp.id for comp in session.sheet().components} == {"X1", "X2"}


@pytest.mark.parametrize("bad_qty", ("0", "-3", "2.5", "?", "inf", "nan"))
def test_new_referenced_vendor_row_places_by_refs_despite_invalid_quantity(
    tmp_path: Path,
    bad_qty: str,
) -> None:
    session = Session.create("New ref vendor")
    csv_path = _write_csv(
        tmp_path / "new_ref_vendor.csv",
        ["Tag", "Part Number", "Description", "Qty", "Manufacturer"],
        [["S1, S2", "SENSOR-REF", "Optical sensor head", bad_qty, "GenericMaker"]],
    )
    result = session.import_bom(csv_path, place_missing=True)
    assert result["errors"] == []
    assert result["created"] == ["S1", "S2"]
    assert {comp.id for comp in session.sheet().components} == {"S1", "S2"}
    assert all(is_needs_info_component(comp) for comp in session.sheet().components)


def test_place_missing_false_preserves_skip_behavior_even_with_invalid_qty(tmp_path: Path) -> None:
    session = Session.create("No place")
    csv_path = _write_csv(
        tmp_path / "no_place.csv",
        ["ref", "qty", "library_id", "part_number", "description"],
        [
            ["", "0", "iec.terminals.x_2p5", "TERM-1", ""],
            ["", "inf", "iec.terminals.x_2p5", "TERM-2", ""],
            ["", "two", "", "SENSOR-1", "Optical sensor"],
            ["", "?", "", "SENSOR-2", "Laser sensor"],
            ["X9", "inf", "iec.terminals.x_2p5", "TERM-9", ""],
        ],
    )
    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert result["created"] == []
    assert result["updated"] == []
    assert session.sheet().components == []
    assert result["skipped"] == [
        "row 2 (iec.terminals.x_2p5): not placed",
        "row 3 (iec.terminals.x_2p5): not placed",
        "row 4 (SENSOR-1): needs Tag/Ref to update an existing part or library_id to place one",
        "row 5 (SENSOR-2): needs Tag/Ref to update an existing part or library_id to place one",
        "row 6 (X9): not on the drawing (TERM-9)",
    ]


def test_row_without_identity_or_library_preserves_skip_behavior(tmp_path: Path) -> None:
    session = Session.create("No identity")
    csv_path = _write_csv(
        tmp_path / "qty_only.csv",
        ["qty"],
        [["0"], ["inf"], ["two"]],
    )
    result = session.import_bom(csv_path, place_missing=True)
    assert result["errors"] == []
    assert result["created"] == []
    assert session.sheet().components == []
    assert result["skipped"] == [
        "row 2: no Tag/Ref, library_id, part number, or description",
        "row 3: no Tag/Ref, library_id, part number, or description",
        "row 4: no Tag/Ref, library_id, part number, or description",
    ]


def test_valid_import_save_reopen_and_grouped_bom_export(tmp_path: Path) -> None:
    session = Session.create("Save reopen grouped BOM")
    in_csv = _write_csv(
        tmp_path / "import.csv",
        ["qty", "library_id", "manufacturer", "part_number"],
        [
            ["2", "iec.terminals.x_2p5", "GenericMaker", "TERM-2P5"],
            ["+3", "iec.terminals.x_2p5", "GenericMaker", "TERM-2P5"],
            ["2.0", "iec.breakers.mcb_1p_16a", "GenericMaker", "BRK-16A"],
            ["", "iec.relays.k_4co_24vdc", "GenericMaker", "RLY-24V"],
        ],
    )
    result = session.import_bom(in_csv, place_missing=True)
    assert result["errors"] == []
    assert result["skipped"] == []
    assert len(result["created"]) == 8

    saved_path = tmp_path / "imported.pcad.yaml"
    session.save(saved_path)
    reopened = Session.open(saved_path)

    grouped = grouped_rows(reopened.project, reopened.catalog)
    qty_by_part = {row["part_number"]: row["qty"] for row in grouped}
    assert qty_by_part == {
        "TERM-2P5": "5",
        "BRK-16A": "2",
        "RLY-24V": "1",
    }

    out_csv = tmp_path / "bom_grouped.csv"
    reopened.export_bom(out_csv, grouped=True)
    exported_rows = read_bom_csv(out_csv)
    exported_qty_by_part = {row["part_number"]: row["qty"] for row in exported_rows}
    assert exported_qty_by_part == {
        "TERM-2P5": "5",
        "BRK-16A": "2",
        "RLY-24V": "1",
    }
