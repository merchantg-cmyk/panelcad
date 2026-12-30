"""Regression tests for BOM accessory pricing in PanelCAD quotes."""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from panelcad.api.session import Session
from panelcad.examples.panels import example_panel_path
from panelcad.io.bom import grouped_rows, instance_rows
from panelcad.library.panel import needs_info_library_id
from panelcad.library.parts import CatalogPart
from panelcad.quote.build import build_quote
from panelcad.quote.export import customer_document

_TODAY = "2026-10-08"
_TODAY_DATE = date(2026, 10, 8)
_ROCKWELL_5069_SOURCE = (
    "https://literature.rockwellautomation.com/idc/groups/literature/documents/in/5069-in004_-en-p.pdf"
)
_SHIPPED_EXAMPLES = (
    "01_dol_motor_starter",
    "02_vfd_plc_conveyor_panel",
    "03_booster_pump_control_panel",
)


@pytest.fixture(autouse=True)
def _quote_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANELCAD_QUOTE_DIR", str(tmp_path / "quote-user"))


def _find_component(session: Session, ref: str):
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if comp.id == ref:
                return comp
    raise AssertionError(f"component {ref!r} not found")


def _row_by_catalog(
    rows: list[dict[str, Any]],
    catalog: str,
    *,
    library_id: str | None = None,
) -> dict[str, Any]:
    matches = [
        row
        for row in rows
        if str(row.get("catalog") or "") == catalog
        and (library_id is None or str(row.get("library_id") or "") == library_id)
    ]
    assert len(matches) == 1, f"expected 1 row for {(catalog, library_id)!r}, got {matches!r}"
    return matches[0]


def _make_5069_session(
    standard: str,
    *,
    unit_cost: object = 400.00,
    extra_props: dict[str, Any] | None = None,
) -> Session:
    session = Session.create(f"IO Panel {standard}")
    session.set_title_block(standard=standard)
    session.io_add_module("ab.5069_ib16", ref="IB1", slot=1)
    session.io_generate_sheets()
    comp = _find_component(session, "IB1")
    if unit_cost is not None:
        comp.properties["unit_cost"] = unit_cost
    if extra_props:
        comp.properties.update(extra_props)
    return session


def _write_price_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["catalog", "vendor", "cost", "date", "lead time"],
        )
        writer.writeheader()
        writer.writerows(rows)
    return path


def _add_catalog_part(
    session: Session,
    *,
    catalog: str,
    unit_cost: float,
    manufacturer: str = "Allen-Bradley",
    vendor: str = "Distributor A",
    lead_time: str = "5 days",
    price_date: str = "2026-10-01",
) -> CatalogPart:
    part = CatalogPart(
        manufacturer=manufacturer,
        catalog=catalog,
        library_id="iec.terminals.x_2p5",
        category="connection.terminal",
        description="Removable terminal block, 18 screw terminals",
        verified="partial",
        source=_ROCKWELL_5069_SOURCE,
        unit_cost=unit_cost,
        vendor=vendor,
        lead_time=lead_time,
        price_date=price_date,
    )
    session.parts.parts[part.key()] = part
    return part


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_parent_io_module_unit_cost_does_not_bill_bom_accessory(
    standard: str,
    tmp_path: Path,
) -> None:
    session = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={
            "vendor": "Module Vendor",
            "lead_time": "4 weeks",
            "price_date": "2026-10-01",
        },
    )

    bom = grouped_rows(session.project, session.catalog)
    parent_bom = _row_by_catalog(bom, "5069-IB16")
    accessory_bom = _row_by_catalog(bom, "5069-RTB18-SCREW")
    assert parent_bom["ref"] == "IB1"
    assert accessory_bom["ref"] == "IB1"
    assert accessory_bom["library_id"] == "accessory"

    quote = session.quote_build(today=_TODAY)
    parent = _row_by_catalog(quote["parts"], "5069-IB16")
    accessory = _row_by_catalog(quote["parts"], "5069-RTB18-SCREW", library_id="accessory")

    assert parent["unit_cost"] == Decimal("400.00")
    assert parent["extended_cost"] == Decimal("400.00")
    assert parent["extended_sell"] == Decimal("400.00")
    assert parent["missing_price"] is False
    assert parent["flag"] == ""
    assert parent["source"] == "library"
    assert parent["vendor"] == "Module Vendor"
    assert parent["lead_time"] == "4 weeks"
    assert parent["price_date"] == "2026-10-01"

    assert accessory["unit_cost"] is None
    assert accessory["extended_cost"] is None
    assert accessory["unit_sell"] is None
    assert accessory["extended_sell"] is None
    assert accessory["missing_price"] is True
    assert accessory["flag"] == "NO PRICE"
    assert accessory["source"] == "missing"
    assert accessory["vendor"] == ""
    assert accessory["lead_time"] == ""
    assert accessory["price_date"] == ""
    assert quote["totals"]["parts_cost"] == Decimal("400.00")
    assert quote["unpriced"] >= 1
    assert quote["incomplete"] is True

    customer = customer_document(quote)
    cust_parent = _row_by_catalog(customer["parts"], "5069-IB16")
    cust_acc = _row_by_catalog(customer["parts"], "5069-RTB18-SCREW")
    assert cust_parent["unit_price"] == "400.00"
    assert cust_parent["amount"] == "400.00"
    assert cust_acc["unit_price"] == "Pending"
    assert cust_acc["amount"] == ""
    assert customer["totals"]["parts"] == "400.00"

    # Alternate stored cost property key ("cost") must behave identically.
    comp = _find_component(session, "IB1")
    comp.properties.pop("unit_cost", None)
    comp.properties["cost"] = "400.00"
    alt_quote = session.quote_build(today=_TODAY)
    alt_parent = _row_by_catalog(alt_quote["parts"], "5069-IB16")
    alt_accessory = _row_by_catalog(alt_quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
    assert alt_parent["unit_cost"] == Decimal("400.00")
    assert alt_accessory["unit_cost"] is None
    assert alt_accessory["missing_price"] is True
    assert alt_accessory["flag"] == "NO PRICE"
    assert alt_quote["totals"]["parts_cost"] == Decimal("400.00")

    # Converting an IEC project with 5069-IB16 to NEMA preserves the fix end to end.
    if standard == "IEC":
        comp.properties.pop("cost", None)
        comp.properties["unit_cost"] = 400.00
        nema_path = tmp_path / "io_converted_nema.pcad.yaml"
        session.convert_standard("nema", out=nema_path)
        nema = Session.open(nema_path)
        nema_quote = nema.quote_build(today=_TODAY)
        nema_parent = _row_by_catalog(nema_quote["parts"], "5069-IB16")
        nema_acc = _row_by_catalog(nema_quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
        assert nema_parent["unit_cost"] == Decimal("400.00")
        assert nema_acc["unit_cost"] is None
        assert nema_acc["missing_price"] is True
        assert nema_acc["flag"] == "NO PRICE"
        assert nema_quote["totals"]["parts_cost"] == Decimal("400.00")


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_accessory_uses_separate_price_list_price(
    standard: str,
    tmp_path: Path,
) -> None:
    session = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    prices = _write_price_csv(
        tmp_path / f"prices_{standard.lower()}.csv",
        [
            {
                "catalog": "5069-RTB18-SCREW",
                "vendor": "Distributor A",
                "cost": "42.50",
                "date": "2026-10-01",
                "lead time": "3 days",
            }
        ],
    )
    imported = session.quote_import_prices(prices)
    assert imported["rows"] == 1

    quote = session.quote_build(today=_TODAY)
    parent = _row_by_catalog(quote["parts"], "5069-IB16")
    accessory = _row_by_catalog(quote["parts"], "5069-RTB18-SCREW", library_id="accessory")

    assert parent["unit_cost"] == Decimal("400.00")
    assert parent["extended_cost"] == Decimal("400.00")
    assert parent["source"] == "library"

    assert accessory["unit_cost"] == Decimal("42.50")
    assert accessory["extended_cost"] == Decimal("42.50")
    assert accessory["missing_price"] is False
    assert accessory["flag"] == ""
    assert accessory["source"] == "price_list"
    assert accessory["vendor"] == "Distributor A"
    assert accessory["lead_time"] == "3 days"
    assert accessory["price_date"] == "2026-10-01"
    assert quote["totals"]["parts_cost"] == Decimal("442.50")


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_bom_accessory_uses_separate_catalog_price_and_non_hardcoded_sku(
    standard: str,
) -> None:
    session = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    _add_catalog_part(
        session,
        catalog="5069-RTB18-SCREW",
        unit_cost=38.75,
        vendor="Catalog Vendor",
        lead_time="5 days",
        price_date="2026-09-20",
    )

    # Add a second distinct accessory entry on the I/O module to prove detection
    # is structural rather than hardcoded to 5069-RTB18-SCREW.
    comp = _find_component(session, "IB1")
    comp.properties["bom_accessories"] = [
        *list(comp.properties.get("bom_accessories") or []),
        {
            "catalog": "CUSTOM-RTB-24",
            "description": "Custom removable terminal block",
            "note": "Ordered separately",
        },
    ]

    quote = session.quote_build(today=_TODAY)
    parent = _row_by_catalog(quote["parts"], "5069-IB16")
    rtb = _row_by_catalog(quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
    custom_acc = _row_by_catalog(quote["parts"], "CUSTOM-RTB-24", library_id="accessory")

    assert parent["unit_cost"] == Decimal("400.00")
    assert parent["extended_cost"] == Decimal("400.00")
    assert parent["source"] == "library"

    assert rtb["unit_cost"] == Decimal("38.75")
    assert rtb["extended_cost"] == Decimal("38.75")
    assert rtb["missing_price"] is False
    assert rtb["flag"] == ""
    assert rtb["source"] == "library"
    assert rtb["vendor"] == "Catalog Vendor"
    assert rtb["lead_time"] == "5 days"
    assert rtb["price_date"] == "2026-09-20"

    assert custom_acc["unit_cost"] is None
    assert custom_acc["missing_price"] is True
    assert custom_acc["flag"] == "NO PRICE"
    assert quote["totals"]["parts_cost"] == Decimal("438.75")

    # Adding a catalog price for the custom accessory prices it independently too.
    _add_catalog_part(
        session,
        catalog="CUSTOM-RTB-24",
        unit_cost=19.25,
        vendor="Catalog Vendor",
        lead_time="2 days",
        price_date="2026-10-01",
    )
    quote_after = session.quote_build(today=_TODAY)
    custom_priced = _row_by_catalog(quote_after["parts"], "CUSTOM-RTB-24", library_id="accessory")
    assert custom_priced["unit_cost"] == Decimal("19.25")
    assert custom_priced["missing_price"] is False
    assert custom_priced["flag"] == ""
    assert quote_after["totals"]["parts_cost"] == Decimal("458.00")


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_zero_dollar_accessory_price_from_price_list_catalog_and_manual(
    standard: str,
    tmp_path: Path,
) -> None:
    # 1. Zero-dollar price-list entry.
    by_list = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    zero_csv = _write_price_csv(
        tmp_path / f"zero_{standard.lower()}.csv",
        [
            {
                "catalog": "5069-RTB18-SCREW",
                "vendor": "Distributor A",
                "cost": "0.00",
                "date": "2026-10-01",
                "lead time": "In stock",
            }
        ],
    )
    by_list.quote_import_prices(zero_csv)
    list_quote = by_list.quote_build(today=_TODAY)
    list_parent = _row_by_catalog(list_quote["parts"], "5069-IB16")
    list_acc = _row_by_catalog(list_quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
    assert list_parent["unit_cost"] == Decimal("400.00")
    assert list_acc["unit_cost"] == Decimal("0.00")
    assert list_acc["extended_cost"] == Decimal("0.00")
    assert list_acc["extended_sell"] == Decimal("0.00")
    assert list_acc["missing_price"] is False
    assert list_acc["flag"] == ""
    assert list_acc["source"] == "price_list"
    assert list_quote["totals"]["parts_cost"] == Decimal("400.00")

    # 2. Zero-dollar catalog part entry.
    by_catalog = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    _add_catalog_part(
        by_catalog,
        catalog="5069-RTB18-SCREW",
        unit_cost=0.0,
        vendor="Catalog Vendor",
        lead_time="Included",
        price_date="2026-10-01",
    )
    cat_quote = by_catalog.quote_build(today=_TODAY)
    cat_parent = _row_by_catalog(cat_quote["parts"], "5069-IB16")
    cat_acc = _row_by_catalog(cat_quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
    assert cat_parent["unit_cost"] == Decimal("400.00")
    assert cat_acc["unit_cost"] == Decimal("0.00")
    assert cat_acc["extended_cost"] == Decimal("0.00")
    assert cat_acc["missing_price"] is False
    assert cat_acc["flag"] == ""
    assert cat_acc["source"] == "library"
    assert cat_quote["totals"]["parts_cost"] == Decimal("400.00")

    # 3. Zero-dollar manual quote-grid entry.
    by_manual = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    initial_acc = _row_by_catalog(
        by_manual.quote_build(today=_TODAY)["parts"],
        "5069-RTB18-SCREW",
        library_id="accessory",
    )
    by_manual.quote_set_rates(
        manual={initial_acc["key"]: {"unit_cost": 0, "price_date": "2026-10-01"}}
    )
    man_quote = by_manual.quote_build(today=_TODAY)
    man_parent = _row_by_catalog(man_quote["parts"], "5069-IB16")
    man_acc = _row_by_catalog(man_quote["parts"], "5069-RTB18-SCREW", library_id="accessory")
    assert man_parent["unit_cost"] == Decimal("400.00")
    assert man_acc["unit_cost"] == Decimal("0.00")
    assert man_acc["extended_cost"] == Decimal("0.00")
    assert man_acc["missing_price"] is False
    assert man_acc["flag"] == ""
    assert man_acc["source"] == "manual"


@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_accessory_quantities_placed_accessories_and_component_overrides(
    standard: str,
) -> None:
    session = _make_5069_session(
        standard,
        unit_cost=400.00,
        extra_props={"price_date": "2026-10-01"},
    )
    # Second I/O module sharing the same separately ordered RTB accessory.
    session.io_add_module("ab.5069_ob16", ref="OB1", slot=2)
    session.io_generate_sheets()
    ob1 = _find_component(session, "OB1")
    ob1.properties["unit_cost"] = 450.00
    ob1.properties["price_date"] = "2026-10-01"

    # Unrelated non-accessory breaker components.
    prefix = "nema" if standard == "NEMA" else "iec"
    breaker_lib = f"{prefix}.breakers.mcb_3p_32a"
    aux_lib = f"{prefix}.breakers.mcb_1p_16a"
    term_lib = f"{prefix}.terminals.x_2p5"
    main_sheet = session.project.sheets[0].id
    session.place(
        breaker_lib,
        ref="Q1",
        x=30,
        y=30,
        sheet_id=main_sheet,
        properties={"unit_cost": 125.00, "price_date": "2026-10-01"},
    )
    session.place(
        aux_lib,
        ref="Q2",
        x=70,
        y=30,
        sheet_id=main_sheet,
        properties={"unit_cost": 62.50, "price_date": "2026-10-01"},
    )

    # Directly placed accessory components on a terminal strip (end stops / end plates).
    strip_name = "TB1" if standard == "NEMA" else "X1"
    session.open_terminal_strip(strip_name)
    end_stop_lib = f"{prefix}.accessories.end_stop"
    end_plate_lib = f"{prefix}.accessories.end_plate"
    placed_stops = [
        comp
        for sheet in session.project.sheets
        for comp in sheet.components
        if comp.library_id == end_stop_lib
    ]
    placed_plates = [
        comp
        for sheet in session.project.sheets
        for comp in sheet.components
        if comp.library_id == end_plate_lib
    ]
    assert placed_stops
    assert placed_plates
    for comp in placed_stops:
        comp.properties["unit_cost"] = 3.50
        comp.properties["price_date"] = "2026-10-01"
    for comp in placed_plates:
        comp.properties["unit_cost"] = 1.75
        comp.properties["price_date"] = "2026-10-01"

    # A normal placed component carrying the same catalog SKU keeps its own unit_cost.
    session.place(
        term_lib,
        ref="RTB_DIRECT",
        x=120,
        y=30,
        sheet_id=main_sheet,
        properties={
            "manufacturer": "Allen-Bradley",
            "catalog": "5069-RTB18-SCREW",
            "part_number": "5069-RTB18-SCREW",
            "unit_cost": 49.00,
            "price_date": "2026-10-01",
        },
    )

    quote_unpriced = session.quote_build(today=_TODAY)
    ib_row = _row_by_catalog(quote_unpriced["parts"], "5069-IB16")
    ob_row = _row_by_catalog(quote_unpriced["parts"], "5069-OB16")
    bom_acc_row = _row_by_catalog(
        quote_unpriced["parts"],
        "5069-RTB18-SCREW",
        library_id="accessory",
    )
    direct_acc_row = _row_by_catalog(
        quote_unpriced["parts"],
        "5069-RTB18-SCREW",
        library_id=term_lib,
    )
    q1_row = next(row for row in quote_unpriced["parts"] if row["refs"] == "Q1")
    q2_row = next(row for row in quote_unpriced["parts"] if row["refs"] == "Q2")
    stop_row = next(row for row in quote_unpriced["parts"] if row["library_id"] == end_stop_lib)
    plate_row = next(row for row in quote_unpriced["parts"] if row["library_id"] == end_plate_lib)

    assert ib_row["qty"] == 1
    assert ib_row["unit_cost"] == Decimal("400.00")
    assert ob_row["qty"] == 1
    assert ob_row["unit_cost"] == Decimal("450.00")

    assert bom_acc_row["qty"] == 2
    assert bom_acc_row["refs"] == "IB1, OB1"
    assert bom_acc_row["unit_cost"] is None
    assert bom_acc_row["extended_cost"] is None
    assert bom_acc_row["missing_price"] is True
    assert bom_acc_row["flag"] == "NO PRICE"

    assert direct_acc_row["qty"] == 1
    assert direct_acc_row["unit_cost"] == Decimal("49.00")
    assert direct_acc_row["missing_price"] is False

    assert q1_row["unit_cost"] == Decimal("125.00")
    assert q2_row["unit_cost"] == Decimal("62.50")
    assert q2_row["missing_price"] is False
    assert q2_row["flag"] == ""

    assert stop_row["qty"] == 2
    assert stop_row["unit_cost"] == Decimal("3.50")
    assert stop_row["extended_cost"] == Decimal("7.00")
    assert plate_row["qty"] == 2
    assert plate_row["unit_cost"] == Decimal("1.75")
    assert plate_row["extended_cost"] == Decimal("3.50")

    expected_before = (
        Decimal("400.00")
        + Decimal("450.00")
        + Decimal("125.00")
        + Decimal("62.50")
        + Decimal("7.00")
        + Decimal("3.50")
        + Decimal("49.00")
    )
    assert quote_unpriced["totals"]["parts_cost"] == expected_before

    # Adding a catalog price for 5069-RTB18-SCREW prices the qty-2 BOM accessory
    # row at 2 * 35.00 = 70.00 while the directly placed component keeps its 49.00 override.
    _add_catalog_part(
        session,
        catalog="5069-RTB18-SCREW",
        unit_cost=35.00,
        vendor="Catalog Vendor",
        lead_time="4 days",
        price_date="2026-10-01",
    )
    quote_priced = session.quote_build(today=_TODAY)
    bom_acc_priced = _row_by_catalog(
        quote_priced["parts"],
        "5069-RTB18-SCREW",
        library_id="accessory",
    )
    direct_acc_priced = _row_by_catalog(
        quote_priced["parts"],
        "5069-RTB18-SCREW",
        library_id=term_lib,
    )
    assert bom_acc_priced["qty"] == 2
    assert bom_acc_priced["unit_cost"] == Decimal("35.00")
    assert bom_acc_priced["extended_cost"] == Decimal("70.00")
    assert bom_acc_priced["missing_price"] is False
    assert bom_acc_priced["flag"] == ""
    assert direct_acc_priced["unit_cost"] == Decimal("49.00")
    assert quote_priced["totals"]["parts_cost"] == expected_before + Decimal("70.00")


@pytest.mark.parametrize("example_id", _SHIPPED_EXAMPLES)
@pytest.mark.parametrize("standard", ("IEC", "NEMA"))
def test_shipped_examples_bom_and_quote_unchanged(
    example_id: str,
    standard: str,
    tmp_path: Path,
) -> None:
    if standard == "IEC":
        session = Session.open(example_panel_path(example_id))
    else:
        nema_path = tmp_path / f"{example_id}_nema.pcad.yaml"
        Session.open(example_panel_path(example_id)).convert_standard("nema", out=nema_path)
        session = Session.open(nema_path)

    flat = instance_rows(session.project, session.catalog)
    grouped = grouped_rows(session.project, session.catalog)
    assert flat
    assert grouped
    assert all(str(row.get("library_id") or "") != "accessory" for row in grouped)

    expected_bom = [
        row
        for row in grouped
        if not needs_info_library_id(str(row.get("library_id") or ""))
        and " ".join(str(row.get("description") or "").split()).casefold() != "info needed"
    ]
    quote = build_quote(session.project, session.catalog, session.parts, today=_TODAY_DATE)
    assert quote["lines"] == len(expected_bom)
    assert quote["unpriced"] == len(expected_bom)
    assert quote["incomplete"] is True
    assert quote["totals"]["parts_cost"] == Decimal("0.00")
    assert quote["totals"]["parts_sell"] == Decimal("0.00")
    assert quote["totals"]["labor_hours"] > Decimal("0")
    assert quote["totals"]["labor_cost"] > Decimal("0")

    for bom_row, quote_row in zip(expected_bom, quote["parts"], strict=True):
        assert quote_row["item"] == str(bom_row["item"])
        assert quote_row["qty"] == int(float(bom_row["qty"]))
        assert quote_row["catalog"] == str(bom_row["catalog"])
        assert quote_row["part_number"] == str(bom_row["part_number"])
        assert quote_row["library_id"] == str(bom_row["library_id"])
        assert quote_row["description"] == str(bom_row["description"])
        assert quote_row["category"] == str(bom_row["category"])
        assert quote_row["unit_cost"] is None
        assert quote_row["missing_price"] is True
        assert quote_row["flag"] == "NO PRICE"

    # A normal component-level unit_cost override on any shipped example still
    # prices that line and leaves every other line unpriced.
    first_bom = expected_bom[0]
    first_ref = [part.strip() for part in str(first_bom["ref"]).split(",") if part.strip()][0]
    first_qty = int(float(first_bom["qty"]))
    first_comp = _find_component(session, first_ref)
    first_comp.properties["unit_cost"] = 77.50
    first_comp.properties["price_date"] = "2026-10-01"

    priced = session.quote_build(today=_TODAY)
    assert priced["lines"] == len(expected_bom)
    assert priced["unpriced"] == len(expected_bom) - 1
    assert priced["parts"][0]["unit_cost"] == Decimal("77.50")
    assert priced["parts"][0]["extended_cost"] == Decimal("77.50") * first_qty
    assert priced["parts"][0]["missing_price"] is False
    assert priced["parts"][0]["flag"] == ""
    assert priced["parts"][0]["source"] == "library"
    assert priced["totals"]["parts_cost"] == Decimal("77.50") * first_qty
    assert all(row["missing_price"] and row["flag"] == "NO PRICE" for row in priced["parts"][1:])
