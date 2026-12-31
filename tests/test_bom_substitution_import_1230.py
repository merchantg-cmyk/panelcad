"""Regression tests for BOM import part substitution and unmodified round-trip parity."""

from __future__ import annotations

import copy
import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from panelcad.api.session import Session
from panelcad.examples.panels import example_panel_path
from panelcad.io.bom import grouped_rows, instance_rows
from panelcad.library.panel import is_layout_ready
from panelcad.quote.build import build_quote
from panelcad.quote.export import customer_document

_TODAY = "2026-10-08"
_TODAY_DATE = date(2026, 10, 8)
_SHIPPED_EXAMPLES = (
    "01_dol_motor_starter",
    "02_vfd_plc_conveyor_panel",
    "03_booster_pump_control_panel",
)


@pytest.fixture(autouse=True)
def _quote_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANELCAD_QUOTE_DIR", str(tmp_path / "quote-user"))


def _components_by_ref(session: Session, ref: str) -> list[Any]:
    found: list[Any] = []
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if comp.id == ref:
                found.append(comp)
    assert found, f"component {ref!r} not found"
    return found


def _write_price_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["catalog", "vendor", "cost", "date", "lead time"],
        )
        writer.writeheader()
        writer.writerows(rows)
    return path


def _edit_csv_rows(
    path: Path,
    predicate: Any,
    updates: dict[str, str],
    *,
    extra_columns: dict[str, str] | None = None,
) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames is not None
        fieldnames = list(reader.fieldnames)
        rows = list(reader)
    if extra_columns:
        for col in extra_columns:
            if col not in fieldnames:
                fieldnames.append(col)
    edited = 0
    for row in rows:
        if extra_columns:
            for col, default in extra_columns.items():
                row.setdefault(col, default)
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


def _make_breaker_session(
    standard: str,
    *,
    include_second_breaker: bool = False,
    with_layout: bool = False,
) -> tuple[Session, str, str]:
    prefix = "nema" if standard == "NEMA" else "iec"
    breaker_ref = "CB1" if standard == "NEMA" else "Q1"
    contactor_ref = "M1" if standard == "NEMA" else "K1"
    session = Session.create(f"BOM Substitution {standard}")
    session.set_title_block(standard=standard)
    session.place(f"{prefix}.breakers.mcb_3p_32a", ref=breaker_ref, x=30, y=30)
    session.assign_part(breaker_ref, "1489-M3C160", manufacturer="Allen-Bradley")
    if include_second_breaker:
        second_ref = "CB2" if standard == "NEMA" else "Q2"
        session.place(f"{prefix}.breakers.mcb_3p_32a", ref=second_ref, x=70, y=30)
        session.assign_part(second_ref, "1489-M3C160", manufacturer="Allen-Bradley")
    session.place(f"{prefix}.contactors.ac3_9a", ref=contactor_ref, x=110, y=30)
    session.assign_part(contactor_ref, "100-C12EJ10", manufacturer="Allen-Bradley")
    if with_layout:
        session.add_sheet("enclosure", kind="panel_layout")
        session.set_enclosure(width_mm=600, height_mm=800, depth_mm=250, sheet_id="enclosure")
        session.layout_from_schematic("enclosure")
    return session, breaker_ref, contactor_ref


def _open_example(example_id: str, standard: str, tmp_path: Path) -> Session:
    if standard == "IEC":
        return Session.open(example_panel_path(example_id))
    out = tmp_path / f"{example_id}_nema.pcad.yaml"
    Session.open(example_panel_path(example_id)).convert_standard("nema", out=out)
    return Session.open(out)


def _quote_row_for_ref(quote: dict[str, Any], ref: str) -> dict[str, Any]:
    matches = [
        row
        for row in quote["parts"]
        if ref in [token.strip() for token in str(row.get("refs") or "").split(",") if token.strip()]
    ]
    assert len(matches) == 1, f"expected 1 quote row for {ref!r}, got {matches!r}"
    return matches[0]


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_substitution_catalog_part_number_manufacturer_with_stale_catalog_key(
    standard: str,
    tmp_path: Path,
) -> None:
    session, ref, other_ref = _make_breaker_session(standard)
    prices_csv = _write_price_csv(
        tmp_path / f"prices_{standard.lower()}.csv",
        [
            {
                "catalog": "1489-M3C160",
                "vendor": "VendorA",
                "cost": "55.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            },
            {
                "catalog": "CUSTOM-32A",
                "vendor": "VendorB",
                "cost": "82.50",
                "date": "2026-10-01",
                "lead time": "7 days",
            },
            {
                "catalog": "100-C12EJ10",
                "vendor": "VendorA",
                "cost": "40.00",
                "date": "2026-10-01",
                "lead time": "2 days",
            },
        ],
    )
    session.quote_import_prices(prices_csv)
    session.quote_set_rates(parts_markup_percent=20)

    bom_path = tmp_path / f"bom_{standard.lower()}.csv"
    session.export_bom(bom_path, grouped=False)
    with bom_path.open("r", encoding="utf-8-sig", newline="") as handle:
        exported_rows = list(csv.DictReader(handle))
    breaker_export = next(row for row in exported_rows if row["ref"] == ref)
    assert breaker_export["catalog"] == "1489-M3C160"
    assert breaker_export["part_number"] == "1489-M3C160"
    assert breaker_export["manufacturer"] == "Allen-Bradley"
    assert breaker_export["catalog_key"] == "Allen-Bradley|1489-m3c160"

    edited_count = _edit_csv_rows(
        bom_path,
        lambda row: row["ref"] == ref,
        {
            "catalog": "CUSTOM-32A",
            "part_number": "CUSTOM-32A",
            "manufacturer": "CustomCo",
        },
    )
    assert edited_count == 1

    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert ref in result["updated"]

    saved_path = tmp_path / f"substituted_{standard.lower()}.pcad.yaml"
    session.save(saved_path)
    reopened = Session.open(saved_path)

    for comp in _components_by_ref(reopened, ref):
        assert comp.properties["catalog"] == "CUSTOM-32A"
        assert comp.properties["part_number"] == "CUSTOM-32A"
        assert comp.properties["manufacturer"] == "CustomCo"
        assert "catalog_key" not in comp.properties
        assert "catalog_verified" not in comp.properties
        assert "catalog_source" not in comp.properties
        assert comp.properties.get("dim_source") != "catalog"

    other = _components_by_ref(reopened, other_ref)[0]
    assert other.properties["catalog"] == "100-C12EJ10"
    assert other.properties["catalog_key"] == "Allen-Bradley|100-c12ej10"

    quote = reopened.quote_build(today=_TODAY)
    line = _quote_row_for_ref(quote, ref)
    assert line["catalog"] == "CUSTOM-32A"
    assert line["part_number"] == "CUSTOM-32A"
    assert line["manufacturer"] == "CustomCo"
    assert line["key"] == "cat:custom32a"
    assert line["unit_cost"] == Decimal("82.50")
    assert line["extended_cost"] == Decimal("82.50")
    assert line["extended_sell"] == Decimal("99.00")
    assert line["missing_price"] is False

    customer_json_path = tmp_path / f"customer_{standard.lower()}.json"
    exported = reopened.quote_export(customer_json_path, fmt="json", view="customer", today=_TODAY)
    assert exported["incomplete"] is False
    customer_doc = json.loads(customer_json_path.read_text(encoding="utf-8"))
    customer_catalogs = [row["catalog"] for row in customer_doc["parts"]]
    assert "CUSTOM-32A" in customer_catalogs
    assert "1489-M3C160" not in customer_catalogs
    custom_line = next(row for row in customer_doc["parts"] if row["catalog"] == "CUSTOM-32A")
    assert custom_line["unit_price"] == "99.00"
    assert custom_line["amount"] == "99.00"

    # When CUSTOM-32A is not in the price list, the quote must not fall back to 1489-M3C160's price.
    old_only_prices = _write_price_csv(
        tmp_path / f"old_only_{standard.lower()}.csv",
        [
            {
                "catalog": "1489-M3C160",
                "vendor": "VendorA",
                "cost": "55.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            }
        ],
    )
    reopened.quote_import_prices(old_only_prices)
    unpriced_quote = reopened.quote_build(today=_TODAY)
    unpriced_line = _quote_row_for_ref(unpriced_quote, ref)
    assert unpriced_line["catalog"] == "CUSTOM-32A"
    assert unpriced_line["unit_cost"] is None
    assert unpriced_line["missing_price"] is True
    assert unpriced_line["flag"] == "NO PRICE"


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize("edited_field", ("catalog", "part_number"))
def test_bom_substitution_single_field_edit_with_stale_catalog_key(
    standard: str,
    edited_field: str,
    tmp_path: Path,
) -> None:
    session, ref, _other_ref = _make_breaker_session(standard)
    prices_csv = _write_price_csv(
        tmp_path / f"prices_{standard.lower()}_{edited_field}.csv",
        [
            {
                "catalog": "1489-M3C160",
                "vendor": "VendorA",
                "cost": "55.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            }
        ],
    )
    session.quote_import_prices(prices_csv)

    bom_path = tmp_path / f"bom_{standard.lower()}_{edited_field}.csv"
    session.export_bom(bom_path, grouped=False)
    assert _edit_csv_rows(bom_path, lambda row: row["ref"] == ref, {edited_field: "CUSTOM-32A"}) == 1

    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert ref in result["updated"]

    saved_path = tmp_path / f"single_{standard.lower()}_{edited_field}.pcad.yaml"
    session.save(saved_path)
    reopened = Session.open(saved_path)

    comp = _components_by_ref(reopened, ref)[0]
    assert comp.properties["catalog"] == "CUSTOM-32A"
    assert comp.properties["part_number"] == "CUSTOM-32A"
    assert comp.properties["manufacturer"] == "Allen-Bradley"
    assert "catalog_key" not in comp.properties
    assert "catalog_verified" not in comp.properties
    assert "catalog_source" not in comp.properties

    quote = reopened.quote_build(today=_TODAY)
    line = _quote_row_for_ref(quote, ref)
    assert line["catalog"] == "CUSTOM-32A"
    assert line["part_number"] == "CUSTOM-32A"
    assert line["key"] == "cat:custom32a"
    assert line["unit_cost"] is None
    assert line["missing_price"] is True
    assert line["flag"] == "NO PRICE"

    cust_path = tmp_path / f"cust_{standard.lower()}_{edited_field}.json"
    reopened.quote_export(cust_path, fmt="json", view="customer", today=_TODAY)
    cust_doc = json.loads(cust_path.read_text(encoding="utf-8"))
    cust_catalogs = [row["catalog"] for row in cust_doc["parts"]]
    assert "CUSTOM-32A" in cust_catalogs
    assert "1489-M3C160" not in cust_catalogs


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_substitution_to_different_valid_catalog_part(
    standard: str,
    tmp_path: Path,
) -> None:
    # 1. Substitute catalog, part_number, and manufacturer to a different vendor SKU with
    # different published dimensions while leaving stale catalog_key, dimensions, and source.
    session, ref, _other_ref = _make_breaker_session(standard, with_layout=True)
    prices_csv = _write_price_csv(
        tmp_path / f"valid_prices_{standard.lower()}.csv",
        [
            {
                "catalog": "1489-M3C160",
                "vendor": "VendorA",
                "cost": "55.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            },
            {
                "catalog": "FAZ-C6-3-NA-L",
                "vendor": "VendorB",
                "cost": "41.25",
                "date": "2026-10-01",
                "lead time": "2 days",
            },
        ],
    )
    session.quote_import_prices(prices_csv)
    old_source = _components_by_ref(session, ref)[0].properties["catalog_source"]

    bom_path = tmp_path / f"valid_sub_{standard.lower()}.csv"
    session.export_bom(bom_path, grouped=False)
    assert (
        _edit_csv_rows(
            bom_path,
            lambda row: row["ref"] == ref,
            {
                "catalog": "FAZ-C6-3-NA-L",
                "part_number": "FAZ-C6-3-NA-L",
                "manufacturer": "AutomationDirect",
            },
        )
        == 1
    )

    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []

    saved = tmp_path / f"valid_sub_{standard.lower()}.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    device = reopened.catalog.get(_components_by_ref(reopened, ref)[0].library_id)
    for comp in _components_by_ref(reopened, ref):
        assert comp.properties["catalog"] == "FAZ-C6-3-NA-L"
        assert comp.properties["part_number"] == "FAZ-C6-3-NA-L"
        assert comp.properties["manufacturer"] == "AutomationDirect"
        assert comp.properties["catalog_key"] == "AutomationDirect|faz-c6-3-na-l"
        assert comp.properties["catalog_verified"] == "partial"
        assert comp.properties["catalog_source"] != old_source
        assert comp.properties["amps"] == pytest.approx(6.0)
        assert comp.properties["In"] == "6A"
        assert comp.properties["width_mm"] == pytest.approx(53.1)
        assert comp.properties["height_mm"] == pytest.approx(105.0)
        assert comp.properties["depth_mm"] == pytest.approx(60.0)
        assert comp.properties["dim_source"] == "catalog"
        assert is_layout_ready(device, comp, parts=reopened.parts) is True

    quote = reopened.quote_build(today=_TODAY)
    line = _quote_row_for_ref(quote, ref)
    assert line["catalog"] == "FAZ-C6-3-NA-L"
    assert line["manufacturer"] == "AutomationDirect"
    assert line["unit_cost"] == Decimal("41.25")

    cust_json = tmp_path / f"valid_sub_cust_{standard.lower()}.json"
    reopened.quote_export(cust_json, fmt="json", view="customer", today=_TODAY)
    cust_doc = json.loads(cust_json.read_text(encoding="utf-8"))
    assert any(row["catalog"] == "FAZ-C6-3-NA-L" and row["amount"] == "41.25" for row in cust_doc["parts"])
    assert all(row["catalog"] != "1489-M3C160" for row in cust_doc["parts"])

    # 2. Edit only catalog to another valid SKU (same manufacturer), leaving stale part_number & catalog_key.
    session_cat, ref_cat, _ = _make_breaker_session(standard)
    bom_cat = tmp_path / f"only_cat_valid_{standard.lower()}.csv"
    session_cat.export_bom(bom_cat, grouped=False)
    assert _edit_csv_rows(bom_cat, lambda row: row["ref"] == ref_cat, {"catalog": "1489-M3C200"}) == 1
    assert session_cat.import_bom(bom_cat, place_missing=False)["errors"] == []
    comp_cat = _components_by_ref(session_cat, ref_cat)[0]
    assert comp_cat.properties["catalog"] == "1489-M3C200"
    assert comp_cat.properties["part_number"] == "1489-M3C200"
    assert comp_cat.properties["manufacturer"] == "Allen-Bradley"
    assert comp_cat.properties["catalog_key"] == "Allen-Bradley|1489-m3c200"

    # 3. Edit only part_number to another valid SKU (different manufacturer), leaving stale catalog, mfr & catalog_key.
    session_pn, ref_pn, _ = _make_breaker_session(standard)
    bom_pn = tmp_path / f"only_pn_valid_{standard.lower()}.csv"
    session_pn.export_bom(bom_pn, grouped=False)
    assert _edit_csv_rows(bom_pn, lambda row: row["ref"] == ref_pn, {"part_number": "FAZ-C6-3-NA-L"}) == 1
    assert session_pn.import_bom(bom_pn, place_missing=False)["errors"] == []
    comp_pn = _components_by_ref(session_pn, ref_pn)[0]
    assert comp_pn.properties["catalog"] == "FAZ-C6-3-NA-L"
    assert comp_pn.properties["part_number"] == "FAZ-C6-3-NA-L"
    assert comp_pn.properties["manufacturer"] == "AutomationDirect"
    assert comp_pn.properties["catalog_key"] == "AutomationDirect|faz-c6-3-na-l"

    # 4. Edit manufacturer + catalog (leaving part_number and catalog_key untouched).
    session_mc, ref_mc, _ = _make_breaker_session(standard)
    bom_mc = tmp_path / f"mfr_cat_custom_{standard.lower()}.csv"
    session_mc.export_bom(bom_mc, grouped=False)
    assert (
        _edit_csv_rows(
            bom_mc,
            lambda row: row["ref"] == ref_mc,
            {"catalog": "CUSTOM-40A", "manufacturer": "CustomCo"},
        )
        == 1
    )
    assert session_mc.import_bom(bom_mc, place_missing=False)["errors"] == []
    comp_mc = _components_by_ref(session_mc, ref_mc)[0]
    assert comp_mc.properties["catalog"] == "CUSTOM-40A"
    assert comp_mc.properties["part_number"] == "CUSTOM-40A"
    assert comp_mc.properties["manufacturer"] == "CustomCo"
    assert "catalog_key" not in comp_mc.properties
    assert "catalog_verified" not in comp_mc.properties
    assert "catalog_source" not in comp_mc.properties


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_intentional_catalog_key_change_with_exported_catalog_untouched(
    standard: str,
    tmp_path: Path,
) -> None:
    session, ref, _other_ref = _make_breaker_session(standard, with_layout=True)
    bom_path = tmp_path / f"key_change_{standard.lower()}.csv"
    session.export_bom(bom_path, grouped=False)

    assert (
        _edit_csv_rows(
            bom_path,
            lambda row: row["ref"] == ref,
            {"catalog_key": "AutomationDirect|faz-c6-3-na-l"},
        )
        == 1
    )
    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []

    saved = tmp_path / f"key_change_{standard.lower()}.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    device = reopened.catalog.get(_components_by_ref(reopened, ref)[0].library_id)
    for comp in _components_by_ref(reopened, ref):
        assert comp.properties["catalog"] == "FAZ-C6-3-NA-L"
        assert comp.properties["part_number"] == "FAZ-C6-3-NA-L"
        assert comp.properties["manufacturer"] == "AutomationDirect"
        assert comp.properties["catalog_key"] == "AutomationDirect|faz-c6-3-na-l"
        assert comp.properties["width_mm"] == pytest.approx(53.1)
        assert comp.properties["height_mm"] == pytest.approx(105.0)
        assert comp.properties["depth_mm"] == pytest.approx(60.0)
        assert is_layout_ready(device, comp, parts=reopened.parts) is True

    # Also test changing catalog_key within the same manufacturer.
    bom_same_mfr = tmp_path / f"key_change_same_mfr_{standard.lower()}.csv"
    reopened.export_bom(bom_same_mfr, grouped=False)
    assert (
        _edit_csv_rows(
            bom_same_mfr,
            lambda row: row["ref"] == ref,
            {"catalog_key": "Allen-Bradley|1489-m3c200"},
        )
        == 1
    )
    assert reopened.import_bom(bom_same_mfr, place_missing=False)["errors"] == []
    updated = _components_by_ref(reopened, ref)[0]
    assert updated.properties["catalog"] == "1489-M3C200"
    assert updated.properties["part_number"] == "1489-M3C200"
    assert updated.properties["manufacturer"] == "Allen-Bradley"
    assert updated.properties["catalog_key"] == "Allen-Bradley|1489-m3c200"


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_grouped_rows_and_minimal_columns_substitution(
    standard: str,
    tmp_path: Path,
) -> None:
    session, ref1, _other = _make_breaker_session(
        standard,
        include_second_breaker=True,
        with_layout=True,
    )
    ref2 = "CB2" if standard == "NEMA" else "Q2"

    # 1. Grouped BOM row listing both refs, substituted to another valid catalog SKU with stale catalog_key.
    grouped_csv = tmp_path / f"grouped_valid_{standard.lower()}.csv"
    session.export_bom(grouped_csv, grouped=True)
    assert (
        _edit_csv_rows(
            grouped_csv,
            lambda row: ref1 in row["ref"] and ref2 in row["ref"],
            {"catalog": "1489-M3C200", "part_number": "1489-M3C200"},
            extra_columns={"catalog_key": "Allen-Bradley|1489-m3c160"},
        )
        == 1
    )
    res_valid = session.import_bom(grouped_csv, place_missing=False)
    assert res_valid["errors"] == []
    assert ref1 in res_valid["updated"] and ref2 in res_valid["updated"]
    for ref in (ref1, ref2):
        for comp in _components_by_ref(session, ref):
            assert comp.properties["catalog"] == "1489-M3C200"
            assert comp.properties["part_number"] == "1489-M3C200"
            assert comp.properties["catalog_key"] == "Allen-Bradley|1489-m3c200"

    # 2. Grouped BOM row substituted to an unknown custom part with stale catalog_key.
    grouped_custom = tmp_path / f"grouped_custom_{standard.lower()}.csv"
    session.export_bom(grouped_custom, grouped=True)
    assert (
        _edit_csv_rows(
            grouped_custom,
            lambda row: ref1 in row["ref"] and ref2 in row["ref"],
            {
                "catalog": "CUSTOM-32A",
                "part_number": "CUSTOM-32A",
                "manufacturer": "CustomCo",
            },
            extra_columns={"catalog_key": "Allen-Bradley|1489-m3c200"},
        )
        == 1
    )
    res_custom = session.import_bom(grouped_custom, place_missing=False)
    assert res_custom["errors"] == []
    for ref in (ref1, ref2):
        for comp in _components_by_ref(session, ref):
            assert comp.properties["catalog"] == "CUSTOM-32A"
            assert comp.properties["part_number"] == "CUSTOM-32A"
            assert comp.properties["manufacturer"] == "CustomCo"
            assert "catalog_key" not in comp.properties
            assert "catalog_verified" not in comp.properties
            assert "catalog_source" not in comp.properties
    quote = session.quote_build(today=_TODAY)
    row = _quote_row_for_ref(quote, ref1)
    assert row["qty"] == 2
    assert row["catalog"] == "CUSTOM-32A"
    assert row["manufacturer"] == "CustomCo"

    # 3. Minimal CSV carrying only part_number, and minimal CSV carrying only catalog.
    minimal_pn = tmp_path / f"minimal_pn_{standard.lower()}.csv"
    minimal_pn.write_text(
        f"ref,part_number\n{ref1},CUSTOM-PN-ONLY\n",
        encoding="utf-8-sig",
    )
    assert session.import_bom(minimal_pn, place_missing=False)["errors"] == []
    comp1 = _components_by_ref(session, ref1)[0]
    assert comp1.properties["part_number"] == "CUSTOM-PN-ONLY"
    assert comp1.properties["catalog"] == "CUSTOM-PN-ONLY"

    minimal_cat = tmp_path / f"minimal_cat_{standard.lower()}.csv"
    minimal_cat.write_text(
        f"ref,catalog\n{ref2},CUSTOM-CAT-ONLY\n",
        encoding="utf-8-sig",
    )
    assert session.import_bom(minimal_cat, place_missing=False)["errors"] == []
    comp2 = _components_by_ref(session, ref2)[0]
    assert comp2.properties["catalog"] == "CUSTOM-CAT-ONLY"
    assert comp2.properties["part_number"] == "CUSTOM-CAT-ONLY"


def test_bom_manufacturer_only_change_drops_stale_catalog_key(tmp_path: Path) -> None:
    session, ref, _other = _make_breaker_session("IEC")
    bom_path = tmp_path / "mfr_change.csv"
    session.export_bom(bom_path, grouped=False)
    assert _edit_csv_rows(bom_path, lambda row: row["ref"] == ref, {"manufacturer": "CustomCo"}) == 1

    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    comp = _components_by_ref(session, ref)[0]
    assert comp.properties["manufacturer"] == "CustomCo"
    assert comp.properties["catalog"] == "1489-M3C160"
    assert "catalog_key" not in comp.properties
    assert "catalog_verified" not in comp.properties
    assert "catalog_source" not in comp.properties


@pytest.mark.parametrize("example_id", _SHIPPED_EXAMPLES)
@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize("grouped", (False, True))
def test_shipped_examples_unmodified_bom_roundtrip_preserves_bom_and_quote(
    example_id: str,
    standard: str,
    grouped: bool,
    tmp_path: Path,
) -> None:
    session = _open_example(example_id, standard, tmp_path)
    flat_before = instance_rows(session.project, session.catalog)
    grouped_before = grouped_rows(session.project, session.catalog)
    quote_before = build_quote(session.project, session.catalog, session.parts, today=_TODAY_DATE)
    customer_before = customer_document(quote_before)

    bom_path = tmp_path / f"{example_id}_{standard.lower()}_{grouped}.csv"
    session.export_bom(bom_path, grouped=grouped)
    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []

    flat_after = instance_rows(session.project, session.catalog)
    grouped_after = grouped_rows(session.project, session.catalog)
    quote_after = build_quote(session.project, session.catalog, session.parts, today=_TODAY_DATE)
    customer_after = customer_document(quote_after)

    assert flat_after == flat_before
    assert grouped_after == grouped_before
    assert quote_after == quote_before
    assert customer_after == customer_before


@pytest.mark.parametrize("example_id", ("01_dol_motor_starter", "02_vfd_plc_conveyor_panel"))
@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_shipped_example_bom_substitution_roundtrip_and_quote(
    example_id: str,
    standard: str,
    tmp_path: Path,
) -> None:
    ref = "CB1" if standard == "NEMA" else "Q1"

    # 1. Valid catalog substitution on shipped example (with customer quote export).
    session = _open_example(example_id, standard, tmp_path)
    prices = _write_price_csv(
        tmp_path / f"{example_id}_{standard.lower()}_prices.csv",
        [
            {
                "catalog": "1489-M3C160",
                "vendor": "VendorA",
                "cost": "55.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            },
            {
                "catalog": "1489-M3C200",
                "vendor": "VendorA",
                "cost": "68.00",
                "date": "2026-10-01",
                "lead time": "3 days",
            },
            {
                "catalog": "CUSTOM-32A",
                "vendor": "VendorB",
                "cost": "91.00",
                "date": "2026-10-01",
                "lead time": "5 days",
            },
        ],
    )
    session.quote_import_prices(prices)

    bom_valid = tmp_path / f"{example_id}_{standard.lower()}_valid.csv"
    session.export_bom(bom_valid, grouped=False)
    assert (
        _edit_csv_rows(
            bom_valid,
            lambda row: row["ref"] == ref,
            {"catalog": "1489-M3C200", "part_number": "1489-M3C200"},
        )
        == 1
    )
    assert session.import_bom(bom_valid, place_missing=False)["errors"] == []

    saved_valid = tmp_path / f"{example_id}_{standard.lower()}_valid.pcad.yaml"
    session.save(saved_valid)
    reopened_valid = Session.open(saved_valid)
    for comp in _components_by_ref(reopened_valid, ref):
        assert comp.properties["catalog"] == "1489-M3C200"
        assert comp.properties["part_number"] == "1489-M3C200"
        assert comp.properties["catalog_key"] == "Allen-Bradley|1489-m3c200"
    valid_quote = reopened_valid.quote_build(today=_TODAY)
    valid_line = _quote_row_for_ref(valid_quote, ref)
    assert valid_line["catalog"] == "1489-M3C200"
    assert valid_line["unit_cost"] == Decimal("68.00")
    cust_json = tmp_path / f"{example_id}_{standard.lower()}_valid_customer.json"
    reopened_valid.quote_export(cust_json, fmt="json", view="customer", today=_TODAY)
    cust_doc = json.loads(cust_json.read_text(encoding="utf-8"))
    assert any(row["catalog"] == "1489-M3C200" and row["amount"] == "68.00" for row in cust_doc["parts"])
    assert all(row["catalog"] != "1489-M3C160" for row in cust_doc["parts"])

    # 2. Custom part substitution on shipped example (including 02_vfd_plc_conveyor_panel which has Pn column).
    bom_custom = tmp_path / f"{example_id}_{standard.lower()}_custom.csv"
    reopened_valid.export_bom(bom_custom, grouped=False)
    assert (
        _edit_csv_rows(
            bom_custom,
            lambda row: row["ref"] == ref,
            {
                "catalog": "CUSTOM-32A",
                "part_number": "CUSTOM-32A",
                "manufacturer": "CustomCo",
            },
        )
        == 1
    )
    assert reopened_valid.import_bom(bom_custom, place_missing=False)["errors"] == []

    saved_custom = tmp_path / f"{example_id}_{standard.lower()}_custom.pcad.yaml"
    reopened_valid.save(saved_custom)
    reopened_custom = Session.open(saved_custom)
    for comp in _components_by_ref(reopened_custom, ref):
        assert comp.properties["catalog"] == "CUSTOM-32A"
        assert comp.properties["part_number"] == "CUSTOM-32A"
        assert comp.properties["manufacturer"] == "CustomCo"
        assert "catalog_key" not in comp.properties
        assert "catalog_verified" not in comp.properties
        assert "catalog_source" not in comp.properties
    custom_quote = reopened_custom.quote_build(today=_TODAY)
    custom_line = _quote_row_for_ref(custom_quote, ref)
    assert custom_line["catalog"] == "CUSTOM-32A"
    assert custom_line["part_number"] == "CUSTOM-32A"
    assert custom_line["manufacturer"] == "CustomCo"
    assert custom_line["unit_cost"] == Decimal("91.00")
    custom_customer = customer_document(custom_quote)
    assert any(row["catalog"] == "CUSTOM-32A" and row["amount"] == "91.00" for row in custom_customer["parts"])
    assert all(row["catalog"] != "1489-M3C200" for row in custom_customer["parts"])

    # 3. Editing only part_number on a shipped example (including 02_vfd_plc_conveyor_panel
    # with its extra Pn column) must not be clobbered by header aliasing or stale catalog_key.
    session_pn = _open_example(example_id, standard, tmp_path)
    bom_pn = tmp_path / f"{example_id}_{standard.lower()}_pn_only.csv"
    session_pn.export_bom(bom_pn, grouped=False)
    assert _edit_csv_rows(bom_pn, lambda row: row["ref"] == ref, {"part_number": "CUSTOM-PN-32A"}) == 1
    assert session_pn.import_bom(bom_pn, place_missing=False)["errors"] == []
    for comp in _components_by_ref(session_pn, ref):
        assert comp.properties["part_number"] == "CUSTOM-PN-32A"
        assert comp.properties["catalog"] == "CUSTOM-PN-32A"
        assert "catalog_key" not in comp.properties
        assert "catalog_verified" not in comp.properties
        assert "catalog_source" not in comp.properties


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
@pytest.mark.parametrize(
    ("variant", "header", "row_fields"),
    (
        (
            "catalog_and_manufacturer",
            "ref,catalog,manufacturer",
            "1489-M3C160,Allen-Bradley",
        ),
        (
            "catalog_only",
            "ref,catalog",
            "1489-M3C160",
        ),
        (
            "part_number_only",
            "ref,part_number",
            "1489-M3C160",
        ),
        (
            "catalog_key_only",
            "ref,catalog_key",
            "Allen-Bradley|1489-m3c160",
        ),
        (
            "catalog_and_key",
            "ref,catalog,manufacturer,catalog_key",
            "1489-M3C160,Allen-Bradley,Allen-Bradley|1489-m3c160",
        ),
    ),
)
def test_bom_unchanged_identity_assigns_unassigned_part(
    standard: str,
    variant: str,
    header: str,
    row_fields: str,
    tmp_path: Path,
) -> None:
    prefix = "nema" if standard == "NEMA" else "iec"
    ref = "CB1" if standard == "NEMA" else "Q1"
    session = Session.create(f"Unassigned {standard} {variant}")
    session.set_title_block(standard=standard)
    session.place(f"{prefix}.breakers.mcb_3p_32a", ref=ref, x=30, y=30)
    comp = _components_by_ref(session, ref)[0]
    comp.properties.update(
        {
            "catalog": "1489-M3C160",
            "part_number": "1489-M3C160",
            "manufacturer": "Allen-Bradley",
        }
    )
    device = session.catalog.get(comp.library_id)
    assert "catalog_key" not in comp.properties
    assert is_layout_ready(device, comp, parts=session.parts) is False

    csv_path = tmp_path / f"unassigned_{standard.lower()}_{variant}.csv"
    csv_path.write_text(f"{header}\n{ref},{row_fields}\n", encoding="utf-8-sig")

    result = session.import_bom(csv_path, place_missing=False)
    assert result["errors"] == []
    assert ref in result["updated"]
    assert comp.properties["catalog_key"] == "Allen-Bradley|1489-m3c160"
    assert comp.properties["catalog"] == "1489-M3C160"
    assert comp.properties["part_number"] == "1489-M3C160"
    assert comp.properties["manufacturer"] == "Allen-Bradley"
    assert comp.properties["catalog_verified"] == "full"
    assert comp.properties["dim_source"] == "catalog"
    assert comp.properties["width_mm"] == pytest.approx(52.5)
    assert is_layout_ready(device, comp, parts=session.parts) is True


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_unchanged_identity_already_assigned_is_noop(
    standard: str,
    tmp_path: Path,
) -> None:
    session, ref, _other_ref = _make_breaker_session(standard)
    comp = _components_by_ref(session, ref)[0]
    comp.properties["description"] = "Main feeder breaker"
    before = copy.deepcopy(comp.properties)

    for name, body in (
        ("cat_mfr", f"ref,catalog,manufacturer\n{ref},1489-M3C160,Allen-Bradley\n"),
        ("cat_only", f"ref,catalog\n{ref},1489-M3C160\n"),
        ("key_only", f"ref,catalog_key\n{ref},Allen-Bradley|1489-m3c160\n"),
    ):
        csv_path = tmp_path / f"noop_{standard.lower()}_{name}.csv"
        csv_path.write_text(body, encoding="utf-8-sig")
        result = session.import_bom(csv_path, place_missing=False)
        assert result["errors"] == []
        assert comp.properties == before


@pytest.mark.parametrize("example_id", _SHIPPED_EXAMPLES)
@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_shipped_examples_unmodified_flat_bom_preserves_sibling_properties(
    example_id: str,
    standard: str,
    tmp_path: Path,
) -> None:
    session = _open_example(example_id, standard, tmp_path)
    before = {
        (sheet.id, comp.id): copy.deepcopy(comp.properties)
        for sheet in session.project.sheets
        for comp in sheet.components
    }

    bom_path = tmp_path / f"{example_id}_{standard.lower()}_flat_props.csv"
    session.export_bom(bom_path, grouped=False)
    result = session.import_bom(bom_path, place_missing=False)
    assert result["errors"] == []
    assert result["warnings"] == []

    after = {
        (sheet.id, comp.id): comp.properties
        for sheet in session.project.sheets
        for comp in sheet.components
    }
    assert after == before

    if standard == "IEC":
        assert "hidden_pins" in session.project.sheet("power").component("T1").properties
        assert "hidden_pins" not in session.project.sheet("enclosure").component("T1").properties
    else:
        assert "xref" not in session.project.sheet("enclosure").component("M1").properties
        assert (
            session.project.sheet("control").component("M1").properties.get("xref")
            == before[("control", "M1")].get("xref")
        )
        if example_id in ("01_dol_motor_starter", "03_booster_pump_control_panel"):
            assert "xref" not in session.project.sheet("enclosure").component("OL1").properties
        if example_id == "03_booster_pump_control_panel":
            assert "xref" not in session.project.sheet("enclosure").component("M2").properties
            assert "xref" not in session.project.sheet("enclosure").component("OL2").properties
            assert (
                session.project.sheet("control").component("M2").properties.get("xref")
                == before[("control", "M2")].get("xref")
            )


def test_bom_flat_reimport_allows_genuine_edits_to_sibling_extra_properties(
    tmp_path: Path,
) -> None:
    # Genuine edit to hidden_pins on IEC T1 is not blocked.
    iec_session = _open_example("01_dol_motor_starter", "IEC", tmp_path)
    iec_bom = tmp_path / "iec_edit_hidden_pins.csv"
    iec_session.export_bom(iec_bom, grouped=False)
    assert (
        _edit_csv_rows(
            iec_bom,
            lambda row: row["ref"] == "T1",
            {"hidden_pins": "['1', '2']"},
        )
        == 1
    )
    iec_res = iec_session.import_bom(iec_bom, place_missing=False)
    assert iec_res["errors"] == []
    assert iec_session.project.sheet("power").component("T1").properties["hidden_pins"] == "['1', '2']"

    # Genuine edit to xref on NEMA M1 is not blocked.
    nema_session = _open_example("01_dol_motor_starter", "NEMA", tmp_path)
    nema_bom = tmp_path / "nema_edit_xref.csv"
    nema_session.export_bom(nema_bom, grouped=False)
    assert (
        _edit_csv_rows(
            nema_bom,
            lambda row: row["ref"] == "M1",
            {"xref": "299"},
        )
        == 1
    )
    nema_res = nema_session.import_bom(nema_bom, place_missing=False)
    assert nema_res["errors"] == []
    for comp in _components_by_ref(nema_session, "M1"):
        assert comp.properties["xref"] == "299"
