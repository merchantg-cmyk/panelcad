"""Regression tests for price-list cost-header quantity bases."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from panelcad.api.session import Session
from panelcad.quote.prices import read_price_list
from panelcad.quote.xlsx_io import write_xlsx

ROOT = Path(__file__).resolve().parents[1]
BOOSTER_PUMP_PROJECT = ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"
TERMINAL_CATALOG = "2002-1201"
_TODAY = "2026-10-08"
_PRICE_DATE = "2026-10-01"


@pytest.fixture(autouse=True)
def _quote_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANELCAD_QUOTE_DIR", str(tmp_path / "quote-user"))


def _write_csv(path: Path, rows: list[list[object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


def _write_xlsx_rows(path: Path, rows: list[list[object]]) -> Path:
    return write_xlsx(path, {"Prices": rows})


def _write_openpyxl_rows(path: Path, rows: list[list[object]]) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(list(row))
    workbook.save(path)
    return path


def _booster_session() -> Session:
    return Session.open(BOOSTER_PUMP_PROJECT)


def _part_row(quote: dict, catalog: str) -> dict:
    return next(row for row in quote["parts"] if str(row.get("catalog")) == catalog)


@pytest.mark.parametrize(
    ("header", "raw_price", "expected_cost"),
    [
        ("Price (per 1)", "50.00", 50.0),
        ("Price (per 10)", "50.00", 5.0),
        ("Price (per 100)", "50.00", 0.5),
        ("Cost (per 1000)", "500.00", 0.5),
        ("Price (per dozen)", "6.00", 0.5),
        ("Price (USD per 100)", "50.00", 0.5),
        ("Price (per 100 USD)", "50.00", 0.5),
        ("Price (/100)", "50.00", 0.5),
        ("Price (/ 100)", "50.00", 0.5),
        ("Price (per 1,000)", "500.00", 0.5),
        ("Price (per 100 pcs)", "50.00", 0.5),
        ("Price (per 100 pieces)", "50.00", 0.5),
        ("Price (  USD   PER   1,000   PIECES  )", "500.00", 0.5),
        ("Price (  per   100   pcs   usd  )", "50.00", 0.5),
        ("Price ($/100)", "50.00", 0.5),
        ("Price (USD/100)", "50.00", 0.5),
        ("Price ($ per 100)", "50.00", 0.5),
        ("Price (per 100 $)", "50.00", 0.5),
        ("Price (/100 USD)", "50.00", 0.5),
        ("Price (USD per dozen)", "6.00", 0.5),
        ("Price (per dozen USD)", "6.00", 0.5),
        ("Price (/dozen)", "6.00", 0.5),
        ("Price (USD) (per 100)", "50.00", 0.5),
        ("Price (per 100) (USD)", "50.00", 0.5),
        ("Price (net) (per 100)", "50.00", 0.5),
        ("Price (per 100) (list)", "50.00", 0.5),
        ("Price (ex VAT) (USD) (per 100)", "50.00", 0.5),
        ("Price (as of 01/01/2026) (per 100)", "50.00", 0.5),
        ("Price (2026) (per dozen)", "6.00", 0.5),
        ("  Unit Cost ( PER 100 )  ", "50.00", 0.5),
    ],
)
def test_quantity_basis_headers_csv_and_xlsx(
    tmp_path: Path,
    header: str,
    raw_price: str,
    expected_cost: float,
) -> None:
    csv_path = _write_csv(
        tmp_path / "prices.csv",
        [
            ["Catalog", "Vendor", header, "Date"],
            [TERMINAL_CATALOG, "Vendor A", raw_price, _PRICE_DATE],
        ],
    )
    csv_rows, csv_skipped, csv_encoding = read_price_list(csv_path)
    assert csv_encoding == "utf-8"
    assert csv_skipped == []
    assert len(csv_rows) == 1
    assert csv_rows[0]["cost"] == expected_cost

    xlsx_path = _write_xlsx_rows(
        tmp_path / "prices.xlsx",
        [
            ["Catalog", "Vendor", header, "Date"],
            [TERMINAL_CATALOG, "Vendor A", float(raw_price), _PRICE_DATE],
        ],
    )
    xlsx_rows, xlsx_skipped, xlsx_encoding = read_price_list(xlsx_path)
    assert xlsx_encoding == "xlsx"
    assert xlsx_skipped == []
    assert len(xlsx_rows) == 1
    assert xlsx_rows[0]["cost"] == expected_cost


@pytest.mark.parametrize(
    "header",
    [
        "Price",
        "Cost",
        "Unit Price",
        "Price Each",
        "Price (USD)",
        "Price (usd)",
        "Price ($)",
        "Unit Price ($)",
        "Price (EUR)",
        "Price (each)",
        "Price (  EACH  )",
        "Price (per unit)",
        "Price (  PER   UNIT  )",
        "Price (USD each)",
        "Price (each USD)",
        "Price (USD per unit)",
        "Price (per unit USD)",
        "Price ($/unit)",
        "Price (USD/each)",
        "Price (per 1)",
        "Price (per 1 pc)",
        "Price (per 1 piece)",
    ],
)
def test_ordinary_unit_headers_keep_price_unchanged(
    tmp_path: Path,
    header: str,
) -> None:
    csv_path = _write_csv(
        tmp_path / "ordinary.csv",
        [
            [
                "Catalog (primary)",
                "Vendor (preferred)",
                header,
                "Date (YYYY-MM-DD)",
                "Lead Time (days)",
            ],
            [TERMINAL_CATALOG, "Vendor A", "50.00", _PRICE_DATE, "5 days"],
        ],
    )
    rows, skipped, encoding = read_price_list(csv_path)
    assert encoding == "utf-8"
    assert skipped == []
    assert len(rows) == 1
    assert rows[0]["catalog"] == TERMINAL_CATALOG
    assert rows[0]["vendor"] == "Vendor A"
    assert rows[0]["cost"] == 50.0
    assert rows[0]["date"] == _PRICE_DATE
    assert rows[0]["lead_time"] == "5 days"


@pytest.mark.parametrize(
    "header",
    [
        "Price (net)",
        "Price (list)",
        "Price (ex VAT)",
        "Price (2026)",
        "Price (USD)",
        "Price ($)",
        "Price (each)",
        "Price (per unit)",
        "Price (super)",
        "Price (copper)",
        "Price (as of 01/01/2026)",
        "Price (net/list)",
        "Price (w/o VAT)",
        "Price (2025/2026)",
        "Price (USD/CAD)",
        "Price (USD, net)",
        "Price (box)",
        "Price (100)",
        "Price (net) (2026)",
        "Price (net) (each)",
        "Price ()",
    ],
)
def test_descriptive_parenthetical_headers_import_as_unit_prices_csv_and_xlsx(
    tmp_path: Path,
    header: str,
) -> None:
    csv_path = _write_csv(
        tmp_path / "descriptive.csv",
        [
            ["Catalog", "Vendor", header, "Date"],
            [TERMINAL_CATALOG, "Vendor A", "50.00", _PRICE_DATE],
        ],
    )
    csv_rows, csv_skipped, csv_encoding = read_price_list(csv_path)
    assert csv_encoding == "utf-8"
    assert csv_skipped == []
    assert len(csv_rows) == 1
    assert csv_rows[0]["cost"] == 50.0

    xlsx_path = _write_xlsx_rows(
        tmp_path / "descriptive.xlsx",
        [
            ["Catalog", "Vendor", header, "Date"],
            [TERMINAL_CATALOG, "Vendor A", 50.0, _PRICE_DATE],
        ],
    )
    xlsx_rows, xlsx_skipped, xlsx_encoding = read_price_list(xlsx_path)
    assert xlsx_encoding == "xlsx"
    assert xlsx_skipped == []
    assert len(xlsx_rows) == 1
    assert xlsx_rows[0]["cost"] == 50.0


@pytest.mark.parametrize("header", ["Price (net)", "Price (list)", "Price (ex VAT)", "Price (2026)"])
@pytest.mark.parametrize("kind", ("csv", "xlsx"))
def test_descriptive_parenthetical_headers_quote_import_end_to_end(
    tmp_path: Path,
    header: str,
    kind: str,
) -> None:
    session = _booster_session()
    if kind == "csv":
        price_file = _write_csv(
            tmp_path / "vendor_prices.csv",
            [
                ["Catalog", "Vendor", header, "Date"],
                [TERMINAL_CATALOG, "Vendor A", "12.50", _PRICE_DATE],
            ],
        )
    else:
        price_file = _write_xlsx_rows(
            tmp_path / "vendor_prices.xlsx",
            [
                ["Catalog", "Vendor", header, "Date"],
                [TERMINAL_CATALOG, "Vendor A", 12.5, _PRICE_DATE],
            ],
        )
    imported = session.quote_import_prices(price_file)
    assert imported["rows"] == 1
    assert imported["skipped"] == []
    row = _part_row(session.quote_build(today=_TODAY), TERMINAL_CATALOG)
    assert row["qty"] == 9
    assert row["unit_cost"] == Decimal("12.50")
    assert row["extended_cost"] == Decimal("112.50")


@pytest.mark.parametrize(
    ("header", "raw_price", "expected_cost"),
    [
        ("Price (per 100)", "1.50", 0.02),
        ("Price (per 100)", "0.50", 0.01),
        ("Price (per 100)", "1.49", 0.01),
        ("Price (per 1000)", "15.00", 0.02),
        ("Price (per 1000)", "12.50", 0.01),
        ("Price (per 1000)", "5.00", 0.01),
        ("Price (per dozen)", "10.00", 0.83),
        ("Price (per dozen)", "10.14", 0.85),
        ("Price (per dozen)", "0.06", 0.01),
        ("Price (per 10)", "0.15", 0.02),
        ("Price (per 10)", "0.14", 0.01),
    ],
)
def test_cent_rounding_of_converted_prices(
    tmp_path: Path,
    header: str,
    raw_price: str,
    expected_cost: float,
) -> None:
    csv_path = _write_csv(
        tmp_path / "rounding.csv",
        [
            ["Catalog", header],
            [TERMINAL_CATALOG, raw_price],
        ],
    )
    rows, skipped, _encoding = read_price_list(csv_path)
    assert skipped == []
    assert rows[0]["cost"] == expected_cost


def test_currency_formatted_values_and_openpyxl_workbook(tmp_path: Path) -> None:
    csv_path = _write_csv(
        tmp_path / "formatted_values.csv",
        [
            ["Catalog", "Price (per 100)"],
            ["PART-1", "$50.00"],
            ["PART-2", "50.00 USD"],
            ["PART-3", "50,00"],
            ["PART-4", "1,250.00"],
        ],
    )
    rows, skipped, _encoding = read_price_list(csv_path)
    assert skipped == []
    assert {row["catalog"]: row["cost"] for row in rows} == {
        "PART-1": 0.5,
        "PART-2": 0.5,
        "PART-3": 0.5,
        "PART-4": 12.5,
    }

    xlsx_path = _write_openpyxl_rows(
        tmp_path / "openpyxl_prices.xlsx",
        [
            ["Catalog", "Vendor", "Price (per 100)", "Date"],
            [TERMINAL_CATALOG, "Vendor A", 50, _PRICE_DATE],
        ],
    )
    session = _booster_session()
    imported = session.quote_import_prices(xlsx_path)
    assert imported["encoding"] == "xlsx"
    assert imported["rows"] == 1
    assert imported["skipped"] == []
    row = _part_row(session.quote_build(today=_TODAY), TERMINAL_CATALOG)
    assert row["qty"] == 9
    assert row["unit_cost"] == Decimal("0.50")
    assert row["extended_cost"] == Decimal("4.50")


def test_zero_negative_blank_ambiguous_and_sub_cent_prices(tmp_path: Path) -> None:
    csv_path = _write_csv(
        tmp_path / "edge_rows.csv",
        [
            ["Catalog", "Vendor", "Price (per 100)", "Date"],
            [TERMINAL_CATALOG, "Vendor A", "50.00", _PRICE_DATE],
            ["FREE-1", "Vendor A", "0.00", _PRICE_DATE],
            ["FREE-2", "Vendor A", "0", _PRICE_DATE],
            ["NEG-1", "Vendor A", "-50.00", _PRICE_DATE],
            ["BLANK-1", "Vendor A", "", _PRICE_DATE],
            ["AMBIG-1", "Vendor A", "1,234", _PRICE_DATE],
            ["TINY-1", "Vendor A", "0.49", _PRICE_DATE],
            ["EDGE-1", "Vendor A", "0.50", _PRICE_DATE],
        ],
    )
    rows, skipped, encoding = read_price_list(csv_path)
    assert encoding == "utf-8"
    by_cat = {row["catalog"]: row["cost"] for row in rows}
    assert by_cat == {
        TERMINAL_CATALOG: 0.5,
        "FREE-1": 0.0,
        "FREE-2": 0.0,
        "EDGE-1": 0.01,
    }
    assert any("row 5:" in msg and "NEG-1" in msg and "negative" in msg for msg in skipped)
    assert any("row 6:" in msg and "BLANK-1" in msg and "has no cost" in msg for msg in skipped)
    assert any("row 7:" in msg and "AMBIG-1" in msg and "ambiguous" in msg for msg in skipped)
    assert any(
        "row 8:" in msg and "TINY-1" in msg and "below one cent" in msg for msg in skipped
    )
    assert len(skipped) == 4

    xlsx_path = _write_xlsx_rows(
        tmp_path / "edge_rows.xlsx",
        [
            ["Catalog", "Vendor", "Price (per 100)", "Date"],
            [TERMINAL_CATALOG, "Vendor A", 50, _PRICE_DATE],
            ["FREE-1", "Vendor A", 0, _PRICE_DATE],
            ["NEG-1", "Vendor A", -5, _PRICE_DATE],
            ["BLANK-1", "Vendor A", "", _PRICE_DATE],
            ["AMBIG-1", "Vendor A", "1,234", _PRICE_DATE],
            ["TINY-1", "Vendor A", 0.4, _PRICE_DATE],
        ],
    )
    xlsx_rows, xlsx_skipped, xlsx_encoding = read_price_list(xlsx_path)
    assert xlsx_encoding == "xlsx"
    assert {row["catalog"]: row["cost"] for row in xlsx_rows} == {
        TERMINAL_CATALOG: 0.5,
        "FREE-1": 0.0,
    }
    assert any("NEG-1" in msg and "negative" in msg for msg in xlsx_skipped)
    assert any("BLANK-1" in msg and "has no cost" in msg for msg in xlsx_skipped)
    assert any("AMBIG-1" in msg and "ambiguous" in msg for msg in xlsx_skipped)
    assert any("TINY-1" in msg and "below one cent" in msg for msg in xlsx_skipped)


def test_only_sub_cent_rows_raise_no_usable_rows_with_warning(tmp_path: Path) -> None:
    csv_path = _write_csv(
        tmp_path / "all_tiny.csv",
        [
            ["Catalog", "Price (per 1000)"],
            [TERMINAL_CATALOG, "4.99"],
        ],
    )
    with pytest.raises(ValueError, match="below one cent"):
        read_price_list(csv_path)


def test_zero_price_with_quantity_basis_quotes_as_free_part(tmp_path: Path) -> None:
    session = _booster_session()
    csv_path = _write_csv(
        tmp_path / "free_per_100.csv",
        [
            ["Catalog", "Vendor", "Price (per 100)", "Date"],
            [TERMINAL_CATALOG, "Vendor A", "0.00", _PRICE_DATE],
        ],
    )
    imported = session.quote_import_prices(csv_path)
    assert imported["rows"] == 1
    assert imported["skipped"] == []

    quote = session.quote_build(today=_TODAY)
    row = _part_row(quote, TERMINAL_CATALOG)
    assert row["qty"] == 9
    assert row["unit_cost"] == Decimal("0.00")
    assert row["extended_cost"] == Decimal("0.00")
    assert row["missing_price"] is False
    assert row["flag"] == ""
    assert row["source"] == "price_list"


@pytest.mark.parametrize(
    "bad_header",
    [
        "Price (per 0)",
        "Price (per box)",
        "Price (per pack)",
        "Cost (per 0 pcs)",
        "Price (/0)",
        "Price (/box)",
        "Price (/pack)",
        "Price (per -5)",
        "Price (per -10)",
        "Price (per 1.5)",
        "Price (per 1,00)",
        "Price (per 100 boxes)",
        "Price (per 100 ft)",
        "Price (USD per 0)",
        "Price (USD per box)",
        "Price (USD per reel)",
        "Price (per box USD)",
        "Price (USD per 100 EUR)",
        "Price ($/box)",
        "Price (USD/reel)",
        "Price (net /box)",
        "Price (net, /100)",
        "Price (net) (per box)",
        "Price (per 10) (per 100)",
        "Price (each) (per 100)",
        "Price (net) (per 10) (per 100)",
    ],
)
def test_unsupported_or_invalid_basis_raises_and_preserves_existing_prices(
    tmp_path: Path,
    bad_header: str,
) -> None:
    session = _booster_session()
    good_csv = _write_csv(
        tmp_path / "good.csv",
        [
            ["Catalog", "Vendor", "Price (USD)", "Date"],
            [TERMINAL_CATALOG, "Vendor A", "1.25", _PRICE_DATE],
        ],
    )
    session.quote_import_prices(good_csv)
    before_prices = list(session.project.properties["quote"]["prices"])
    before_undo_depth = len(session._undo)

    bad_csv = _write_csv(
        tmp_path / "bad.csv",
        [
            ["Catalog", "Vendor", bad_header, "Date"],
            [TERMINAL_CATALOG, "Vendor B", "50.00", _PRICE_DATE],
        ],
    )
    with pytest.raises(ValueError) as csv_exc:
        session.quote_import_prices(bad_csv)
    assert bad_header in str(csv_exc.value)
    assert session.project.properties["quote"]["prices"] == before_prices
    assert len(session._undo) == before_undo_depth

    bad_xlsx = _write_xlsx_rows(
        tmp_path / "bad.xlsx",
        [
            ["Catalog", "Vendor", bad_header, "Date"],
            [TERMINAL_CATALOG, "Vendor B", 50, _PRICE_DATE],
        ],
    )
    with pytest.raises(ValueError) as xlsx_exc:
        session.quote_import_prices(bad_xlsx)
    assert bad_header in str(xlsx_exc.value)
    assert session.project.properties["quote"]["prices"] == before_prices
    assert len(session._undo) == before_undo_depth


def test_multiple_price_columns_apply_first_matching_column_basis(tmp_path: Path) -> None:
    first_per_100 = _write_csv(
        tmp_path / "first_per_100.csv",
        [
            ["Catalog", "Price (per 100)", "Cost (USD)"],
            [TERMINAL_CATALOG, "50.00", "99.00"],
        ],
    )
    rows, skipped, _enc = read_price_list(first_per_100)
    assert skipped == []
    assert rows[0]["cost"] == 0.5

    first_plain = _write_csv(
        tmp_path / "first_plain.csv",
        [
            ["Catalog", "Price (USD)", "Cost (per 100)"],
            [TERMINAL_CATALOG, "50.00", "99.00"],
        ],
    )
    rows, skipped, _enc = read_price_list(first_plain)
    assert skipped == []
    assert rows[0]["cost"] == 50.0

    unselected_invalid = _write_csv(
        tmp_path / "unselected_invalid.csv",
        [
            ["Catalog", "Price (USD)", "Cost (per box)"],
            [TERMINAL_CATALOG, "12.00", "99.00"],
        ],
    )
    rows, skipped, _enc = read_price_list(unselected_invalid)
    assert skipped == []
    assert rows[0]["cost"] == 12.0

    selected_invalid = _write_csv(
        tmp_path / "selected_invalid.csv",
        [
            ["Catalog", "Price (per box)", "Cost (USD)"],
            [TERMINAL_CATALOG, "12.00", "99.00"],
        ],
    )
    with pytest.raises(ValueError, match="Price \\(per box\\)"):
        read_price_list(selected_invalid)


@pytest.mark.parametrize("kind", ("csv", "xlsx"))
def test_booster_pump_quote_extended_cost_undo_and_save_reopen(
    tmp_path: Path,
    kind: str,
) -> None:
    session = _booster_session()
    before_quote = session.quote_build(today=_TODAY)
    before_row = _part_row(before_quote, TERMINAL_CATALOG)
    assert before_row["qty"] == 9
    assert before_row["unit_cost"] is None
    assert before_row["missing_price"] is True

    if kind == "csv":
        price_file = _write_csv(
            tmp_path / "booster_prices.csv",
            [
                ["Catalog", "Vendor", "Price (per 100)", "Date"],
                [TERMINAL_CATALOG, "Vendor A", "50.00", _PRICE_DATE],
            ],
        )
    else:
        price_file = _write_xlsx_rows(
            tmp_path / "booster_prices.xlsx",
            [
                ["Catalog", "Vendor", "Price (per 100)", "Date"],
                [TERMINAL_CATALOG, "Vendor A", 50, _PRICE_DATE],
            ],
        )

    imported = session.quote_import_prices(price_file)
    assert imported["rows"] == 1
    assert imported["skipped"] == []

    quote = session.quote_build(today=_TODAY)
    row = _part_row(quote, TERMINAL_CATALOG)
    assert row["qty"] == 9
    assert row["unit_cost"] == Decimal("0.50")
    assert row["extended_cost"] == Decimal("4.50")
    assert quote["totals"]["parts_cost"] == Decimal("4.50")

    # Save and reopen preserves the converted per-unit cost and extended total.
    saved = tmp_path / f"booster_{kind}.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    reopened_quote = reopened.quote_build(today=_TODAY)
    reopened_row = _part_row(reopened_quote, TERMINAL_CATALOG)
    assert reopened_row["qty"] == 9
    assert reopened_row["unit_cost"] == Decimal("0.50")
    assert reopened_row["extended_cost"] == Decimal("4.50")
    assert reopened_quote["totals"]["parts_cost"] == Decimal("4.50")

    # Undo restores the pre-import unpriced state; redo restores the converted import.
    assert session.can_undo()
    session.undo()
    undone_quote = session.quote_build(today=_TODAY)
    undone_row = _part_row(undone_quote, TERMINAL_CATALOG)
    assert undone_row["unit_cost"] is None
    assert undone_row["missing_price"] is True
    assert undone_quote["totals"]["parts_cost"] == Decimal("0.00")

    assert session.can_redo()
    session.redo()
    redone_quote = session.quote_build(today=_TODAY)
    redone_row = _part_row(redone_quote, TERMINAL_CATALOG)
    assert redone_row["unit_cost"] == Decimal("0.50")
    assert redone_row["extended_cost"] == Decimal("4.50")
    assert redone_quote["totals"]["parts_cost"] == Decimal("4.50")
