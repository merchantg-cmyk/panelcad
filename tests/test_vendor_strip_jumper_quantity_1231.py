"""Regression tests for multi-quantity jumper rows in vendor terminal-strip exports."""

from __future__ import annotations

from collections import Counter
import csv
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import pytest

from panelcad import Session
from panelcad.core.jumper import jumper_bom_rows
from panelcad.core.terminal_strip import layout_terminal_strip
from panelcad.io.vendor_strip import export as vendor_export
from panelcad.io.vendor_strip.export import export_rows
from panelcad.io.vendor_strip.xmlcheck import (
    PHOENIX_NS,
    WAGO_NS,
    validate_phoenix_xml,
    validate_wago_xml,
)

_EXPECTED_CSV_HEADER = [
    "Strip",
    "Position",
    "Tag",
    "Article",
    "Internal",
    "External",
    "Jumper",
    "Accessory",
]

_EXPECTED_XML_ITEM_CHILDREN = {
    "Kind",
    "Article",
    "Designation",
    "Tag",
    "TerminalNumber",
    "InternalWire",
    "ExternalWire",
    "Jumper",
    "Accessory",
    "Spare",
    "LibraryId",
    "Mapped",
}


def _local_tag(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _build_jumpered_strip(
    terminal_count: int,
    jumper_spans: list[tuple[int, int]],
    *,
    library_id: str = "iec.terminals.phoenix_ut_2p5",
    strip: str = "X1",
) -> Session:
    session = Session.create("Jumper quantity strip")
    for idx in range(1, terminal_count + 1):
        session.place(library_id, ref=f"{strip}-{idx}", x=40, y=20 * idx)
    for start, end in jumper_spans:
        session.jumper_terminals([f"{strip}-{start}", f"{strip}-{end}"])
    session.open_terminal_strip(strip)
    return session


def _bom_jumper_summary(session: Session, strip: str) -> dict[str, tuple[str, int]]:
    rows = jumper_bom_rows(session.project, session.catalog, strip=strip)
    summary: dict[str, tuple[str, int]] = {}
    for row in rows:
        ref = row["ref"]
        article = row["catalog"] or row["part_number"] or row["library_id"]
        qty = int(row["qty"])
        if ref in summary:
            prev_article, prev_qty = summary[ref]
            assert prev_article == article
            summary[ref] = (article, prev_qty + qty)
        else:
            summary[ref] = (article, qty)
    return summary


def _assert_all_vendor_exports_match(
    session: Session,
    tmp_path: Path,
    strip: str,
    expected_sequence: list[tuple[str, str, int]],
    *,
    prefix: str,
) -> None:
    expected_by_id = {jid: (article, qty) for jid, article, qty in expected_sequence}
    assert _bom_jumper_summary(session, strip) == expected_by_id

    layout = layout_terminal_strip(session.project, session.catalog, strip)
    non_jumper_count = len(layout["items"])
    expected_jumper_rows: list[tuple[str, str]] = [
        (jid, article)
        for jid, article, qty in expected_sequence
        for _ in range(qty)
    ]
    total_expected_rows = non_jumper_count + len(expected_jumper_rows)
    expected_all_positions = [str(pos) for pos in range(1, total_expected_rows + 1)]
    expected_jumper_positions = [
        str(pos) for pos in range(non_jumper_count + 1, total_expected_rows + 1)
    ]

    phoenix_csv = tmp_path / f"{prefix}_phoenix.csv"
    phoenix_xml = tmp_path / f"{prefix}_phoenix.xml"
    wago_csv = tmp_path / f"{prefix}_wago.csv"
    wago_xml = tmp_path / f"{prefix}_wago.xml"
    wmc_csv = tmp_path / f"{prefix}_weidmueller.csv"

    phx_csv_res = session.export_terminal_strip(phoenix_csv, strip, "phoenix")
    phx_xml_res = session.export_terminal_strip(phoenix_xml, strip, "clipx")
    wago_csv_res = session.export_terminal_strip(wago_csv, strip, "wago")
    wago_xml_res = session.export_terminal_strip(wago_xml, strip, "wagoxml")
    wmc_csv_res = session.export_terminal_strip(wmc_csv, strip, "weidmueller")

    for name, res in (
        ("phoenix_csv", phx_csv_res),
        ("phoenix_xml", phx_xml_res),
        ("wago_csv", wago_csv_res),
        ("wago_xml", wago_xml_res),
        ("weidmueller_csv", wmc_csv_res),
    ):
        assert res["rows"] == total_expected_rows, name
        assert all(w["ref"] not in expected_by_id for w in res["warnings"]), (
            name,
            res["warnings"],
        )
    assert phx_csv_res["unmapped"] == 0, phx_csv_res["warnings"]
    assert phx_xml_res["unmapped"] == 0, phx_xml_res["warnings"]

    # Phoenix CSV and WAGO CSV share the documented 8-column rail-order schema.
    for csv_path in (phoenix_csv, wago_csv):
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            raw_rows = list(csv.reader(handle))
        assert raw_rows[0] == _EXPECTED_CSV_HEADER
        data_rows = raw_rows[1:]
        assert len(data_rows) == total_expected_rows
        assert [row[1] for row in data_rows] == expected_all_positions
        jumper_rows = [row for row in data_rows if row[7] == "jumper"]
        assert jumper_rows == data_rows[non_jumper_count:]
        assert [row[1] for row in jumper_rows] == expected_jumper_positions
        assert [(row[2], row[3]) for row in jumper_rows] == expected_jumper_rows
        for row, (jid, article) in zip(jumper_rows, expected_jumper_rows, strict=True):
            assert row[0] == strip
            assert row[2] == jid
            assert row[3] == article
            assert row[4] == ""
            assert row[5] == ""
            assert row[6] == jid
            assert row[7] == "jumper"

    # Phoenix XML and WAGO XML keep exact schema elements and pass xmlcheck.
    for xml_path, ns, validator in (
        (phoenix_xml, PHOENIX_NS, validate_phoenix_xml),
        (wago_xml, WAGO_NS, validate_wago_xml),
    ):
        assert validator(xml_path) == []
        root = ET.parse(xml_path).getroot()
        items = list(root.findall(f"{{{ns}}}TerminalStrip/{{{ns}}}Item"))
        assert len(items) == total_expected_rows
        assert [item.get("position") for item in items] == expected_all_positions
        for item in items:
            assert {_local_tag(child.tag) for child in item} == _EXPECTED_XML_ITEM_CHILDREN
        jumper_items = [
            item for item in items if (item.findtext(f"{{{ns}}}Kind") or "") == "jumper"
        ]
        assert jumper_items == items[non_jumper_count:]
        assert [item.get("position") for item in jumper_items] == expected_jumper_positions
        for item, (jid, article) in zip(jumper_items, expected_jumper_rows, strict=True):
            assert item.findtext(f"{{{ns}}}Kind") == "jumper"
            assert item.findtext(f"{{{ns}}}Article") == article
            assert item.findtext(f"{{{ns}}}Tag") == jid
            assert item.findtext(f"{{{ns}}}Jumper") == jid
            assert item.findtext(f"{{{ns}}}Accessory") == "jumper"
            assert item.findtext(f"{{{ns}}}Mapped") == "true"

    # Weidmueller WMC CSV stays 3-column semicolon-separated with no header.
    with wmc_csv.open("r", encoding="utf-8", newline="") as handle:
        wmc_rows = list(csv.reader(handle, delimiter=";"))
    assert len(wmc_rows) == total_expected_rows
    assert all(len(row) == 3 for row in wmc_rows)
    wmc_jumper_rows = wmc_rows[non_jumper_count:]
    assert wmc_jumper_rows == [[article, jid, jid] for jid, article in expected_jumper_rows]
    wmc_counts = Counter(row[1] for row in wmc_jumper_rows)
    assert dict(wmc_counts) == {jid: qty for jid, _article, qty in expected_sequence}


@pytest.mark.confirm_generic_layout
def test_twelve_bridged_terminals_emit_eleven_jumper_rows_across_all_vendors(
    tmp_path: Path,
) -> None:
    session = _build_jumpered_strip(12, [(1, 12)])
    _assert_all_vendor_exports_match(
        session,
        tmp_path,
        "X1",
        [("J1", "3030161", 11)],
        prefix="twelve_terminals",
    )


@pytest.mark.confirm_generic_layout
def test_three_bridged_terminals_still_emit_one_jumper_row(tmp_path: Path) -> None:
    session = _build_jumpered_strip(3, [(1, 3)])
    _assert_all_vendor_exports_match(
        session,
        tmp_path,
        "X1",
        [("J1", "3030174", 1)],
        prefix="three_terminals",
    )


@pytest.mark.confirm_generic_layout
def test_multiple_jumper_groups_on_same_strip_emit_exact_counts_and_positions(
    tmp_path: Path,
) -> None:
    session = _build_jumpered_strip(15, [(1, 3), (4, 15)])
    _assert_all_vendor_exports_match(
        session,
        tmp_path,
        "X1",
        [
            ("J1", "3030174", 1),
            ("J2", "3030161", 11),
        ],
        prefix="multi_group",
    )


@pytest.mark.parametrize(
    ("raw_qty", "include_key", "expected_count"),
    [
        (None, False, 1),
        (None, True, 1),
        (0, True, 1),
        (-1, True, 1),
        (-8, True, 1),
        (2.5, True, 1),
        (2.0, True, 1),
        ("abc", True, 1),
        ("3", True, 1),
        (True, True, 1),
        (False, True, 1),
        (1, True, 1),
        (4, True, 4),
    ],
)
def test_jumper_qty_defaults_to_one_when_missing_or_invalid(
    monkeypatch: pytest.MonkeyPatch,
    raw_qty: Any,
    include_key: bool,
    expected_count: int,
) -> None:
    session = Session.create("Jumper qty validation")
    session.place("iec.terminals.phoenix_ut_2p5", ref="X1-1", x=40, y=20)
    session.place("iec.terminals.phoenix_ut_2p5", ref="X1-2", x=40, y=50)
    real_layout = layout_terminal_strip(session.project, session.catalog, "X1")

    jumper_record: dict[str, Any] = {
        "id": "J1",
        "library_id": "iec.jumpers.phoenix_2p_5p2",
        "part_number": "FBS 2-5",
        "catalog": "3030161",
        "description": "Plug-in bridge 2-pole",
    }
    if include_key:
        jumper_record["qty"] = raw_qty

    patched_layout = {
        **real_layout,
        "jumpers": [jumper_record],
    }
    monkeypatch.setattr(
        vendor_export,
        "layout_terminal_strip",
        lambda _project, _catalog, _strip: patched_layout,
    )

    rows = export_rows(session.project, session.catalog, "X1", vendor="phoenix")
    non_jumper_count = len(real_layout["items"])
    assert len(rows) == non_jumper_count + expected_count
    assert [row["position"] for row in rows] == [str(i) for i in range(1, len(rows) + 1)]
    jumper_rows = [row for row in rows if row["accessory"] == "jumper"]
    assert len(jumper_rows) == expected_count
    assert [row["position"] for row in jumper_rows] == [
        str(i) for i in range(non_jumper_count + 1, non_jumper_count + expected_count + 1)
    ]
    assert all(row["tag"] == "J1" and row["jumper"] == "J1" for row in jumper_rows)
    assert all(row["article"] == "3030161" for row in jumper_rows)
