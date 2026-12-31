"""Regression tests for zero stored costs in PanelCAD quotes."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from panelcad.api.session import Session
from panelcad.quote.build import _stored_price
from panelcad.quote.export import customer_document

_TODAY = "2026-10-08"
_PRICE_DATE = "2026-10-01"
_BREAKER_LIB = "iec.breakers.mcb_3p_32a"
_BREAKER_CATALOG = "1489-M3C160"

_ZERO_COMPONENT_CASES = (
    ("unit_cost", 0),
    ("unit_cost", 0.0),
    ("unit_cost", Decimal("0")),
    ("unit_cost", Decimal("0.00")),
    ("unit_cost", "0"),
    ("unit_cost", "0.00"),
    ("cost", 0),
    ("cost", 0.0),
    ("cost", Decimal("0")),
    ("cost", "0"),
)

_ZERO_VALUES = (0, 0.0, Decimal("0"), Decimal("0.00"), "0", "0.00")
_MISSING_VALUES = (None, "", "   ", "\t\n ")
_REJECTED_COSTS = (
    -1,
    -0.01,
    Decimal("-0.01"),
    "-1",
    "-0.01",
    "(5.00)",
    "",
    "   ",
    "\t\n ",
    None,
    False,
    True,
    "not-a-cost",
    "1,234",
    float("nan"),
    float("inf"),
    float("-inf"),
    Decimal("NaN"),
    Decimal("Infinity"),
    [],
    {},
)


@pytest.fixture(autouse=True)
def _quote_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANELCAD_QUOTE_DIR", str(tmp_path / "quote-user"))


def _single_breaker_session(*, assign_catalog: bool = False) -> Session:
    session = Session.create("Zero Cost Panel")
    session.place(_BREAKER_LIB, ref="Q1", x=40, y=30)
    if assign_catalog:
        session.assign_part("Q1", _BREAKER_CATALOG)
    return session


def _only_part_row(quote: dict[str, Any]) -> dict[str, Any]:
    assert quote["lines"] == 1
    assert len(quote["parts"]) == 1
    return quote["parts"][0]


def _assert_priced_zero(
    quote: dict[str, Any],
    *,
    source: str = "library",
    flag: str = "",
    vendor: str = "",
    lead_time: str = "",
    price_date: str = _PRICE_DATE,
) -> dict[str, Any]:
    row = _only_part_row(quote)
    assert row["unit_cost"] == Decimal("0.00")
    assert row["extended_cost"] == Decimal("0.00")
    assert row["unit_sell"] == Decimal("0.00")
    assert row["extended_sell"] == Decimal("0.00")
    assert row["missing_price"] is False
    assert row["flag"] == flag
    assert row["source"] == source
    assert row["vendor"] == vendor
    assert row["lead_time"] == lead_time
    assert row["price_date"] == price_date
    assert quote["unpriced"] == 0
    assert quote["incomplete"] is False
    assert quote["total_label"] == "Total"
    assert quote["totals"]["parts_cost"] == Decimal("0.00")
    assert quote["totals"]["parts_sell"] == Decimal("0.00")
    assert quote["totals"]["unpriced"] == 0
    return row


def _assert_unpriced(quote: dict[str, Any]) -> dict[str, Any]:
    row = _only_part_row(quote)
    assert row["unit_cost"] is None
    assert row["extended_cost"] is None
    assert row["unit_sell"] is None
    assert row["extended_sell"] is None
    assert row["missing_price"] is True
    assert row["flag"] == "NO PRICE"
    assert row["source"] == "missing"
    assert quote["unpriced"] == 1
    assert quote["incomplete"] is True
    assert "INCOMPLETE" in quote["total_label"]
    assert quote["totals"]["parts_cost"] == Decimal("0.00")
    assert quote["totals"]["unpriced"] == 1
    return row


@pytest.mark.parametrize(("prop_key", "value"), _ZERO_COMPONENT_CASES)
def test_component_zero_cost_variants_match_string_zero(
    prop_key: str,
    value: object,
) -> None:
    baseline_session = _single_breaker_session()
    baseline_comp = baseline_session.project.sheets[0].component("Q1")
    baseline_comp.properties.update(
        {
            "unit_cost": "0",
            "vendor": "Bench",
            "lead_time": "In stock",
            "price_date": _PRICE_DATE,
        }
    )
    baseline_session.quote_set_rates(parts_markup_percent=20)
    baseline = baseline_session.quote_build(today=_TODAY)

    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties.update(
        {
            prop_key: value,
            "vendor": "Bench",
            "lead_time": "In stock",
            "price_date": _PRICE_DATE,
        }
    )
    session.quote_set_rates(parts_markup_percent=20)
    quote = session.quote_build(today=_TODAY)

    row = _assert_priced_zero(
        quote,
        vendor="Bench",
        lead_time="In stock",
        price_date=_PRICE_DATE,
    )
    assert row == _only_part_row(baseline)
    assert quote["incomplete"] == baseline["incomplete"]
    assert quote["unpriced"] == baseline["unpriced"]
    assert quote["total_label"] == baseline["total_label"]
    assert quote["totals"] == baseline["totals"]

    customer = customer_document(quote)
    assert customer["incomplete"] is False
    assert customer["unpriced"] == 0
    assert customer["total_label"] == "Total"
    assert customer["parts"][0]["unit_price"] == "0.00"
    assert customer["parts"][0]["amount"] == "0.00"
    assert customer["totals"]["parts"] == "0.00"


def test_component_zero_cost_without_date_is_date_unknown_not_no_price() -> None:
    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties["unit_cost"] = 0

    quote = session.quote_build(today=_TODAY)
    row = _assert_priced_zero(quote, flag="DATE UNKNOWN", price_date="")
    assert row["age_label"] == "date unknown"


@pytest.mark.parametrize("raw_cost", (0, 0.0))
def test_component_numeric_zero_cost_survives_yaml_round_trip(
    raw_cost: int | float,
    tmp_path: Path,
) -> None:
    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties["unit_cost"] = raw_cost
    comp.properties["price_date"] = _PRICE_DATE

    saved = tmp_path / "zero_cost.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)

    quote = reopened.quote_build(today=_TODAY)
    _assert_priced_zero(quote, price_date=_PRICE_DATE)


@pytest.mark.parametrize("zero_value", _ZERO_VALUES)
def test_unit_cost_zero_overrides_non_zero_cost(zero_value: object) -> None:
    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties.update(
        {
            "unit_cost": zero_value,
            "cost": 15,
            "price_date": _PRICE_DATE,
        }
    )

    quote = session.quote_build(today=_TODAY)
    _assert_priced_zero(quote, price_date=_PRICE_DATE)


@pytest.mark.parametrize("missing_value", _MISSING_VALUES)
def test_missing_unit_cost_falls_back_to_cost_key(missing_value: object) -> None:
    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties.update(
        {
            "unit_cost": missing_value,
            "cost": 15,
            "price_date": _PRICE_DATE,
        }
    )

    quote = session.quote_build(today=_TODAY)
    row = _only_part_row(quote)
    assert row["unit_cost"] == Decimal("15.00")
    assert row["extended_cost"] == Decimal("15.00")
    assert row["missing_price"] is False
    assert row["flag"] == ""
    assert quote["incomplete"] is False
    assert quote["total_label"] == "Total"

    comp.properties["cost"] = 0
    zero_quote = session.quote_build(today=_TODAY)
    _assert_priced_zero(zero_quote, price_date=_PRICE_DATE)


@pytest.mark.parametrize("invalid_value", (False, True, -5, "bad", float("nan")))
def test_invalid_unit_cost_does_not_silently_use_cost_key(invalid_value: object) -> None:
    props = {"unit_cost": invalid_value, "cost": 15, "price_date": _PRICE_DATE}
    assert _stored_price(props) is None

    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties.update(props)
    _assert_unpriced(session.quote_build(today=_TODAY))


@pytest.mark.parametrize("prop_key", ("unit_cost", "cost"))
@pytest.mark.parametrize("zero_value", _ZERO_VALUES)
def test_library_symbol_zero_cost_variants(
    prop_key: str,
    zero_value: object,
) -> None:
    session = _single_breaker_session()
    device = session.catalog.get(_BREAKER_LIB)
    previous = dict(device.properties)
    try:
        device.properties[prop_key] = zero_value
        device.properties["vendor"] = "Symbol Vendor"
        device.properties["price_date"] = _PRICE_DATE
        quote = session.quote_build(today=_TODAY)
    finally:
        device.properties.clear()
        device.properties.update(previous)

    _assert_priced_zero(quote, vendor="Symbol Vendor", price_date=_PRICE_DATE)


def test_library_symbol_unit_cost_zero_overrides_symbol_cost() -> None:
    session = _single_breaker_session()
    device = session.catalog.get(_BREAKER_LIB)
    previous = dict(device.properties)
    try:
        device.properties["unit_cost"] = 0
        device.properties["cost"] = 25
        device.properties["price_date"] = _PRICE_DATE
        quote = session.quote_build(today=_TODAY)
    finally:
        device.properties.clear()
        device.properties.update(previous)

    _assert_priced_zero(quote, price_date=_PRICE_DATE)


@pytest.mark.parametrize("zero_value", _ZERO_VALUES)
def test_catalog_part_zero_cost_variants(zero_value: object) -> None:
    session = _single_breaker_session(assign_catalog=True)
    part = session.parts.get(_BREAKER_CATALOG)
    previous_cost = part.unit_cost
    previous_vendor = part.vendor
    previous_date = part.price_date
    try:
        part.unit_cost = zero_value
        part.vendor = "Catalog Vendor"
        part.price_date = _PRICE_DATE
        quote = session.quote_build(today=_TODAY)
    finally:
        part.unit_cost = previous_cost
        part.vendor = previous_vendor
        part.price_date = previous_date

    _assert_priced_zero(quote, vendor="Catalog Vendor", price_date=_PRICE_DATE)


@pytest.mark.parametrize("bad_cost", _REJECTED_COSTS)
def test_rejected_component_and_stored_costs_produce_no_price(bad_cost: object) -> None:
    assert _stored_price({"unit_cost": bad_cost, "price_date": _PRICE_DATE}) is None
    assert _stored_price({"cost": bad_cost, "price_date": _PRICE_DATE}) is None

    session = _single_breaker_session()
    comp = session.project.sheets[0].component("Q1")
    comp.properties["unit_cost"] = bad_cost
    comp.properties["price_date"] = _PRICE_DATE

    _assert_unpriced(session.quote_build(today=_TODAY))


@pytest.mark.parametrize("bad_cost", _REJECTED_COSTS)
def test_rejected_catalog_part_costs_produce_no_price(bad_cost: object) -> None:
    session = _single_breaker_session(assign_catalog=True)
    part = session.parts.get(_BREAKER_CATALOG)
    previous_cost = part.unit_cost
    previous_date = part.price_date
    try:
        part.unit_cost = bad_cost
        part.price_date = _PRICE_DATE
        quote = session.quote_build(today=_TODAY)
    finally:
        part.unit_cost = previous_cost
        part.price_date = previous_date

    _assert_unpriced(quote)


@pytest.mark.parametrize("zero_value", _ZERO_VALUES)
def test_manual_zero_cost_variants_and_rejection(zero_value: object) -> None:
    session = _single_breaker_session(assign_catalog=True)
    key = _only_part_row(session.quote_build(today=_TODAY))["key"]
    session.quote_set_rates(
        manual={key: {"unit_cost": zero_value, "vendor": "Desk", "price_date": _PRICE_DATE}}
    )

    quote = session.quote_build(today=_TODAY)
    _assert_priced_zero(quote, source="manual", vendor="Desk", price_date=_PRICE_DATE)

    # Whitespace-only clears the manual zero cost and its associated date.
    session.quote_set_rates(manual={key: {"unit_cost": "   "}})
    _assert_unpriced(session.quote_build(today=_TODAY))


@pytest.mark.parametrize("bad_manual", (False, True, -1, -0.01, "bad", float("nan")))
def test_manual_rejects_booleans_negatives_and_invalid_costs(bad_manual: object) -> None:
    session = _single_breaker_session(assign_catalog=True)
    key = _only_part_row(session.quote_build(today=_TODAY))["key"]
    with pytest.raises(ValueError, match="unit_cost"):
        session.quote_set_rates(manual={key: {"unit_cost": bad_manual}})

    # Direct corrupted manual state also ignores rejected values instead of charging or crashing.
    session.project.properties.setdefault("quote", {})["manual"] = {
        key: {"unit_cost": bad_manual, "price_date": _PRICE_DATE}
    }
    _assert_unpriced(session.quote_build(today=_TODAY))


def test_missing_cost_fallback_hierarchy_and_zero_override() -> None:
    session = _single_breaker_session(assign_catalog=True)
    comp = session.project.sheets[0].component("Q1")
    device = session.catalog.get(_BREAKER_LIB)
    part = session.parts.get(_BREAKER_CATALOG)
    previous_device = dict(device.properties)
    previous_part_cost = part.unit_cost
    previous_part_vendor = part.vendor
    previous_part_date = part.price_date
    try:
        # 1. No price anywhere produces NO PRICE and INCOMPLETE.
        _assert_unpriced(session.quote_build(today=_TODAY))

        # 2. Missing component cost falls back to catalog part price.
        part.unit_cost = 18.25
        part.vendor = "Catalog Vendor"
        part.price_date = _PRICE_DATE
        comp.properties["unit_cost"] = "   "
        from_catalog = _only_part_row(session.quote_build(today=_TODAY))
        assert from_catalog["unit_cost"] == Decimal("18.25")
        assert from_catalog["vendor"] == "Catalog Vendor"
        assert from_catalog["missing_price"] is False
        assert from_catalog["flag"] == ""

        # 3. Missing component cost falls back to library symbol price (including zero).
        device.properties["unit_cost"] = 0
        device.properties["vendor"] = "Symbol Vendor"
        device.properties["price_date"] = _PRICE_DATE
        comp.properties["unit_cost"] = None
        _assert_priced_zero(
            session.quote_build(today=_TODAY),
            vendor="Symbol Vendor",
            price_date=_PRICE_DATE,
        )

        # 4. Component zero cost overrides non-zero library symbol and catalog part prices.
        device.properties["unit_cost"] = 25.0
        comp.properties["unit_cost"] = 0
        comp.properties["vendor"] = "Component Vendor"
        comp.properties["price_date"] = _PRICE_DATE
        _assert_priced_zero(
            session.quote_build(today=_TODAY),
            vendor="Component Vendor",
            price_date=_PRICE_DATE,
        )

        # 5. Clearing all stored costs returns to NO PRICE and INCOMPLETE.
        comp.properties.pop("unit_cost", None)
        comp.properties.pop("vendor", None)
        comp.properties.pop("price_date", None)
        device.properties.pop("unit_cost", None)
        device.properties.pop("vendor", None)
        device.properties.pop("price_date", None)
        part.unit_cost = None
        part.vendor = ""
        part.price_date = ""
        _assert_unpriced(session.quote_build(today=_TODAY))
    finally:
        device.properties.clear()
        device.properties.update(previous_device)
        part.unit_cost = previous_part_cost
        part.vendor = previous_part_vendor
        part.price_date = previous_part_date


def test_grouped_components_preserve_zero_cost_and_missing_fallback() -> None:
    session = Session.create("Grouped Zero Panel")
    session.place(_BREAKER_LIB, ref="Q1", x=40, y=30)
    session.place(_BREAKER_LIB, ref="Q2", x=90, y=30)
    q1 = session.project.sheets[0].component("Q1")
    q2 = session.project.sheets[0].component("Q2")

    q1.properties.update({"unit_cost": 0, "price_date": _PRICE_DATE})
    q2.properties.update({"unit_cost": 15, "price_date": _PRICE_DATE})
    zero_first = session.quote_build(today=_TODAY)
    row_first = _assert_priced_zero(zero_first, price_date=_PRICE_DATE)
    assert row_first["qty"] == 2

    q1.properties["unit_cost"] = "   "
    q2.properties["unit_cost"] = 0.0
    zero_second = session.quote_build(today=_TODAY)
    row_second = _assert_priced_zero(zero_second, price_date=_PRICE_DATE)
    assert row_second["qty"] == 2
