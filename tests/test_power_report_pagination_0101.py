"""Regression tests for control power budget PDF and print-package pagination."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QApplication

from panelcad import Session
from panelcad.core.power_budget import LoadLine, SupplyBudget, analyze
from panelcad.examples.power_budget import build_overloaded
from panelcad.render.power_report import (
    PAGE_H,
    PAGE_W,
    paint_supply_page,
    write_power_budget_pdf,
)
from panelcad.render.print_package import MARGIN_X, MARGIN_Y, PAPER_SIZES_MM, plan_print_package

_COLUMN_HEADERS = ("Ref", "Sheet", "Kind", "Steady", "Inrush", "Source")


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _build_ac_project(
    load_count: int,
    *,
    title: str = "Control Power Pagination",
    rated_parts: bool = False,
) -> Session:
    """Real wired 150 VA control transformer T1 feeding contactor coils K1..Kn."""

    session = Session.create(title)
    session.place("nema.power.control_transformer", ref="T1", x=20.0, y=20.0)
    if rated_parts:
        session.assign_part("T1", "9070T150D23")
    if load_count == 0:
        session.place("iec.terminals.x_2p5", ref="TB1", x=90.0, y=20.0)
        session.wire("T1.X1", "TB1.A")
        return session
    for idx in range(1, load_count + 1):
        ref = f"K{idx}"
        col = (idx - 1) // 25
        row = (idx - 1) % 25
        session.place("nema.contactors.coil", ref=ref, x=80.0 + col * 50.0, y=20.0 + row * 10.0)
        if rated_parts:
            session.assign_part(ref, "100-C09KJ10")
        session.wire("T1.X1", f"{ref}.A1")
        session.wire(f"{ref}.A2", "T1.X2")
    return session


def _build_dc_project(load_count: int, *, title: str = "DC Control Power") -> Session:
    """Real wired 24 V DC supply PS1 feeding proximity sensors PX1..PXn."""

    session = Session.create(title)
    session.place("nema.power.psu_24v_5a", ref="PS1", x=20.0, y=20.0)
    session.assign_part("PS1", "1606-XLE120E")
    if load_count == 0:
        session.place("iec.terminals.x_2p5", ref="TB1", x=90.0, y=20.0)
        session.wire("PS1.plus", "TB1.A")
        return session
    for idx in range(1, load_count + 1):
        ref = f"PX{idx}"
        col = (idx - 1) // 25
        row = (idx - 1) % 25
        session.place("iec.sensors.prox_24v", ref=ref, x=80.0 + col * 50.0, y=20.0 + row * 10.0)
        session.wire("PS1.plus", f"{ref}.Lplus", net="24V")
        session.wire("PS1.minus", f"{ref}.M", net="0V")
    return session


def _build_multi_supply_project(
    *,
    ac_loads: int = 45,
    dc_loads: int = 3,
    include_empty_ac: bool = False,
    rated_ac: bool = True,
) -> Session:
    """Real wired project mixing a paginating AC supply and a single-page DC supply."""

    session = Session.create("Multi Supply Panel")
    session.place("nema.power.control_transformer", ref="T1", x=20.0, y=20.0)
    if rated_ac:
        session.assign_part("T1", "9070T150D23")
    for idx in range(1, ac_loads + 1):
        ref = f"K{idx}"
        col = (idx - 1) // 25
        row = (idx - 1) % 25
        session.place("nema.contactors.coil", ref=ref, x=80.0 + col * 40.0, y=20.0 + row * 10.0)
        if rated_ac:
            session.assign_part(ref, "100-C09KJ10")
        session.wire("T1.X1", f"{ref}.A1")
        session.wire(f"{ref}.A2", "T1.X2")

    session.add_sheet("dc", title="24V DC Control", kind="schematic", make_active=False)
    session.place("nema.power.psu_24v_5a", ref="PS1", x=20.0, y=20.0, sheet_id="dc")
    session.assign_part("PS1", "1606-XLE120E")
    for idx in range(1, dc_loads + 1):
        ref = f"PX{idx}"
        session.place(
            "iec.sensors.prox_24v",
            ref=ref,
            x=90.0,
            y=20.0 + idx * 14.0,
            sheet_id="dc",
        )
        session.wire("PS1.plus", f"{ref}.Lplus", net="24V", sheet_id="dc")
        session.wire("PS1.minus", f"{ref}.M", net="0V", sheet_id="dc")

    if include_empty_ac:
        session.add_sheet("spare", title="Spare Transformer", kind="schematic", make_active=False)
        session.place("nema.power.control_transformer", ref="T2", x=20.0, y=20.0, sheet_id="spare")
        session.place("iec.terminals.x_2p5", ref="TB2", x=90.0, y=20.0, sheet_id="spare")
        session.wire("T2.X1", "TB2.A", sheet_id="spare")
    return session


_PDF_LIGATURES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
    }
)


def _normalize_pdf_text(text: str) -> str:
    """Expand typographic ligatures that Linux PDF text extraction can emit."""

    return text.translate(_PDF_LIGATURES)


def _extract_pages(pdf_path: Path) -> list[dict[str, Any]]:
    """Return per-page text, dimensions (mm), and span bboxes (mm) using PyMuPDF."""

    pt_to_mm = 25.4 / 72.0
    pages: list[dict[str, Any]] = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            rect = page.rect
            spans: list[dict[str, Any]] = []
            data = page.get_text("dict")
            for block in data.get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = _normalize_pdf_text(str(span.get("text") or "")).strip()
                        if not text:
                            continue
                        x0, y0, x1, y1 = span["bbox"]
                        spans.append(
                            {
                                "text": text,
                                "x0": x0 * pt_to_mm,
                                "y0": y0 * pt_to_mm,
                                "x1": x1 * pt_to_mm,
                                "y1": y1 * pt_to_mm,
                            }
                        )
            pages.append(
                {
                    "text": _normalize_pdf_text(page.get_text("text") or ""),
                    "width_mm": rect.width * pt_to_mm,
                    "height_mm": rect.height * pt_to_mm,
                    "spans": spans,
                }
            )
    return pages


def _qt_pdf_page_count(pdf_path: Path) -> int:
    _qt_app()
    doc = QPdfDocument()
    assert doc.load(str(pdf_path)) == QPdfDocument.Error.None_
    return int(doc.pageCount())


def _table_refs_on_page(page: dict[str, Any]) -> list[str]:
    """Read load Ref column entries in visual top-to-bottom order from a power report page."""

    spans = page["spans"]
    ref_headers = [sp for sp in spans if sp["text"] == "Ref" and sp["x0"] < MARGIN_X + 16.0]
    if not ref_headers:
        return []
    header = ref_headers[0]
    header_bottom = float(header["y1"])
    col_left = MARGIN_X + 3.0
    col_right = MARGIN_X + 28.0

    # Stop before the summary section (the "Total" / utilization / "No loads" line or footer).
    summary_y = float(page["height_mm"]) - MARGIN_Y - 6.0
    for sp in spans:
        if float(sp["y0"]) <= header_bottom + 1.0:
            continue
        text = str(sp["text"])
        if (
            "Steady load is " in text
            or "No loads traced" in text
            or " VA of " in text
            or " W of " in text
            or " A of " in text
            or text.startswith("Total  ")
            or text.startswith("Page ")
        ):
            summary_y = min(summary_y, float(sp["y0"]))

    rows: list[tuple[float, str]] = []
    for sp in spans:
        y0 = float(sp["y0"])
        if y0 <= header_bottom + 1.0 or y0 >= summary_y - 1.0:
            continue
        if col_left <= float(sp["x0"]) <= col_right:
            rows.append((y0, str(sp["text"])))
    rows.sort(key=lambda item: item[0])
    return [ref for _y, ref in rows]


def _assert_clean_bounds_and_footer(
    pages: list[dict[str, Any]],
    *,
    expected_total_pages: int | None = None,
    start_page_number: int = 1,
) -> None:
    """Assert every page stays inside borders, clears the footer, and has accurate page numbers."""

    total = len(pages) if expected_total_pages is None else expected_total_pages
    for offset, page in enumerate(pages):
        width = float(page["width_mm"])
        height = float(page["height_mm"])
        footer_text = f"Page {start_page_number + offset} of {total}"
        footer_spans = [sp for sp in page["spans"] if sp["text"] == footer_text]
        assert len(footer_spans) == 1, (footer_text, [sp["text"] for sp in page["spans"][-5:]])
        footer = footer_spans[0]
        footer_top = float(footer["y0"])
        assert float(footer["y1"]) <= height - MARGIN_Y + 0.2

        for sp in page["spans"]:
            assert float(sp["x0"]) >= MARGIN_X - 0.5, f"Left border overflow: {sp}"
            assert float(sp["x1"]) <= width - MARGIN_X + 0.5, f"Right border overflow: {sp}"
            assert float(sp["y0"]) >= MARGIN_Y - 0.5, f"Top border overflow: {sp}"
            assert float(sp["y1"]) <= height - MARGIN_Y + 0.5, f"Bottom border overflow: {sp}"
            if sp is not footer:
                assert float(sp["y1"]) < footer_top - 0.5, (
                    f"Content overlaps footer ({footer_top:.2f}): {sp}"
                )


def _assert_headers_and_supply_tag(
    page: dict[str, Any],
    *,
    supply_ref: str,
    title: str,
    continued: bool,
    expect_table_headers: bool = True,
) -> None:
    text = page["text"]
    assert "CONTROL POWER BUDGET" in text
    if title:
        assert title in text
    if continued:
        assert f"{supply_ref} (continued)" in text
    else:
        assert supply_ref in text
        assert f"{supply_ref} (continued)" not in text
    if expect_table_headers:
        for header in _COLUMN_HEADERS:
            assert header in text


def test_zero_load_supply_stays_one_page_standalone_and_package(tmp_path: Path) -> None:
    _qt_app()
    session = _build_ac_project(0, title="Zero Load Panel")
    budgets = analyze(session.project, session.catalog, session.parts)
    assert len(budgets) == 1
    assert budgets[0].loads == []

    standalone = tmp_path / "zero_standalone.pdf"
    session.export_power_budget_pdf(standalone)
    assert _qt_pdf_page_count(standalone) == 1
    pages = _extract_pages(standalone)
    assert len(pages) == 1
    assert "No loads traced on this supply." in pages[0]["text"]
    assert "0 loads" in pages[0]["text"]
    _assert_headers_and_supply_tag(pages[0], supply_ref="T1", title="Zero Load Panel", continued=False)
    _assert_clean_bounds_and_footer(pages)

    pkg_pdf = tmp_path / "zero_pkg.pdf"
    result = session.print_package(pkg_pdf, sections=["power"])
    assert result["pages"] == 1
    assert _qt_pdf_page_count(pkg_pdf) == 1
    pkg_pages = _extract_pages(pkg_pdf)
    assert "No loads traced on this supply." in pkg_pages[0]["text"]
    _assert_clean_bounds_and_footer(pkg_pages)


def test_three_loads_remain_single_page_standalone_and_package(tmp_path: Path) -> None:
    _qt_app()
    session = _build_ac_project(3, title="Small AC Panel")
    budget = analyze(session.project, session.catalog, session.parts)[0]
    expected_refs = [load.ref for load in budget.loads]
    assert expected_refs == ["K1", "K2", "K3"]

    standalone = tmp_path / "three_standalone.pdf"
    session.export_power_budget_pdf(standalone)
    pages = _extract_pages(standalone)
    assert len(pages) == 1
    assert _table_refs_on_page(pages[0]) == expected_refs
    assert "3 loads" in pages[0]["text"]
    assert "within the 80% margin" in pages[0]["text"]
    assert "Estimate (not a manufacturer rating):" in pages[0]["text"]
    _assert_headers_and_supply_tag(pages[0], supply_ref="T1", title="Small AC Panel", continued=False)
    _assert_clean_bounds_and_footer(pages)

    pkg_pdf = tmp_path / "three_pkg.pdf"
    result = session.print_package(pkg_pdf, sections=["power"])
    assert result["pages"] == 1
    pkg_pages = _extract_pages(pkg_pdf)
    assert _table_refs_on_page(pkg_pages[0]) == expected_refs
    _assert_clean_bounds_and_footer(pkg_pages)


@pytest.mark.parametrize("load_count", [30, 45])
@pytest.mark.parametrize("rated_parts", [False, True])
def test_ac_thirty_and_forty_five_loads_paginate_without_omissions(
    tmp_path: Path,
    load_count: int,
    rated_parts: bool,
) -> None:
    _qt_app()
    title = f"AC {load_count} {'Rated' if rated_parts else 'Estimated'}"
    session = _build_ac_project(load_count, title=title, rated_parts=rated_parts)
    budget = analyze(session.project, session.catalog, session.parts)[0]
    expected_refs = [load.ref for load in budget.loads]
    assert len(expected_refs) == load_count

    # Standalone PDF
    standalone = tmp_path / f"ac_{load_count}_{int(rated_parts)}.pdf"
    session.export_power_budget_pdf(standalone)
    pages = _extract_pages(standalone)
    assert len(pages) >= 2
    assert _qt_pdf_page_count(standalone) == len(pages)

    found_refs: list[str] = []
    for idx, page in enumerate(pages):
        _assert_headers_and_supply_tag(
            page,
            supply_ref="T1",
            title=title,
            continued=idx > 0,
            expect_table_headers=True,
        )
        found_refs.extend(_table_refs_on_page(page))
    assert found_refs == expected_refs
    _assert_clean_bounds_and_footer(pages)

    # Totals, warnings, and notes appear once at the end.
    for earlier in pages[:-1]:
        assert "Steady load is " not in earlier["text"]
        assert "Estimate (not a manufacturer rating):" not in earlier["text"]
    last_norm = " ".join(pages[-1]["text"].split())
    assert f"{load_count} loads" in last_norm
    assert "Steady load is OVER the 80% margin." in last_norm
    assert "No output fuse or breaker on this supply" in last_norm
    if rated_parts:
        assert "Schneider 9070 Type T" in pages[0]["text"]
        assert "Schneider 9070 Type T" in pages[-1]["text"]
        assert "Simultaneous inrush" in last_norm
        assert "OVER the chart limit 893 VA" in last_norm
        assert "9070T" in last_norm or "Next size up:" in last_norm or "chart step" in last_norm
    else:
        assert "Peak/boost capability was not checked" in last_norm
        assert "Estimate (not a manufacturer rating):" in last_norm
        for ref in expected_refs:
            assert ref in last_norm.split("Estimate (not a manufacturer rating):", 1)[1]

    # Print package power section
    pkg_pdf = tmp_path / f"ac_pkg_{load_count}_{int(rated_parts)}.pdf"
    result = session.print_package(pkg_pdf, sections=["index", "power"], paper="letter")
    assert result["pages"] == _qt_pdf_page_count(pkg_pdf)
    pkg_pages = _extract_pages(pkg_pdf)
    power_indices = [i for i, sec in enumerate(result["order"]) if sec == "power"]
    assert len(power_indices) == len(pages)
    power_pages = [pkg_pages[i] for i in power_indices]
    pkg_refs: list[str] = []
    for sub_idx, page in enumerate(power_pages):
        _assert_headers_and_supply_tag(
            page,
            supply_ref="T1",
            title=title,
            continued=sub_idx > 0,
            expect_table_headers=True,
        )
        pkg_refs.extend(_table_refs_on_page(page))
    assert pkg_refs == expected_refs
    _assert_clean_bounds_and_footer(
        power_pages,
        expected_total_pages=result["pages"],
        start_page_number=power_indices[0] + 1,
    )
    index_entry = next(row for row in result["index"] if row["title"] == "Control power T1")
    assert index_entry["page"] == power_indices[0] + 1


def test_boundary_counts_around_single_and_full_page_limits(tmp_path: Path) -> None:
    """Cover load counts just below, at, and just above single-page and full-page row limits."""

    from panelcad.render.power_report import power_spans

    _qt_app()
    # Discover the exact single-page limit empirically.
    single_limit = 0
    for count in range(18, 36):
        session = _build_ac_project(count, title="Boundary Probe", rated_parts=True)
        budget = analyze(session.project, session.catalog, session.parts)[0]
        if len(power_spans(budget, PAGE_W, PAGE_H, title=session.project.name)) == 1:
            single_limit = count
        else:
            break
    assert single_limit >= 20, f"Unexpectedly small single-page limit: {single_limit}"

    # Full-page limit on page 1 when multi-page.
    probe_45 = _build_ac_project(45, title="Boundary Probe", rated_parts=True)
    budget_45 = analyze(probe_45.project, probe_45.catalog, probe_45.parts)[0]
    full_limit = power_spans(budget_45, PAGE_W, PAGE_H, title=probe_45.project.name)[0].row_count
    assert full_limit > single_limit

    for count in sorted({single_limit - 1, single_limit, single_limit + 1, full_limit, full_limit + 1}):
        session = _build_ac_project(count, title="Boundary Probe", rated_parts=True)
        budget = analyze(session.project, session.catalog, session.parts)[0]
        expected_refs = [load.ref for load in budget.loads]
        spans = power_spans(budget, PAGE_W, PAGE_H, title=session.project.name)
        if count <= single_limit:
            assert len(spans) == 1, count
        else:
            assert len(spans) == 2, count
        assert sum(s.row_count for s in spans) == count

        pdf = tmp_path / f"boundary_{count}.pdf"
        session.export_power_budget_pdf(pdf)
        pages = _extract_pages(pdf)
        assert len(pages) == len(spans)
        found: list[str] = []
        for idx, page in enumerate(pages):
            _assert_headers_and_supply_tag(
                page,
                supply_ref="T1",
                title="Boundary Probe",
                continued=idx > 0,
                expect_table_headers=True,
            )
            found.extend(_table_refs_on_page(page))
        assert found == expected_refs
        _assert_clean_bounds_and_footer(pages)
        last_norm = " ".join(pages[-1]["text"].split())
        assert f"{count} loads" in last_norm
        assert "Simultaneous inrush" in last_norm


def test_dc_supply_paginates_and_overloaded_dc_keeps_full_advice(tmp_path: Path) -> None:
    _qt_app()
    session = _build_dc_project(40, title="Large DC Panel")
    budget = analyze(session.project, session.catalog, session.parts)[0]
    assert budget.kind == "dc"
    expected_refs = [load.ref for load in budget.loads]
    assert len(expected_refs) == 40

    pdf = tmp_path / "dc_40.pdf"
    session.export_power_budget_pdf(pdf)
    pages = _extract_pages(pdf)
    assert len(pages) >= 2
    found: list[str] = []
    for idx, page in enumerate(pages):
        _assert_headers_and_supply_tag(
            page,
            supply_ref="PS1",
            title="Large DC Panel",
            continued=idx > 0,
            expect_table_headers=True,
        )
        assert "24 V DC supply" in page["text"]
        assert "Simultaneous inrush" not in page["text"]
        found.extend(_table_refs_on_page(page))
    assert found == expected_refs
    _assert_clean_bounds_and_footer(pages)
    last_norm = " ".join(pages[-1]["text"].split())
    assert "40 loads" in last_norm
    assert "Steady load is within the 80% margin." in last_norm

    # Overloaded DC supply with long protection advice still fits cleanly without clipping.
    hot = build_overloaded()
    hot_pdf = tmp_path / "dc_hot.pdf"
    hot.export_power_budget_pdf(hot_pdf)
    hot_pages = _extract_pages(hot_pdf)
    assert len(hot_pages) == 1
    _assert_clean_bounds_and_footer(hot_pages)
    hot_norm = " ".join(hot_pages[0]["text"].split())
    assert "Split the 24 V loads into separately protected branches." in hot_norm
    assert "Next size up: Allen-Bradley 1606-XLE240E" in hot_norm


def test_multiple_supplies_mix_paginated_single_and_empty(tmp_path: Path) -> None:
    _qt_app()
    session = _build_multi_supply_project(ac_loads=45, dc_loads=3, include_empty_ac=True)
    budgets = analyze(session.project, session.catalog, session.parts)
    by_ref = {item.ref: item for item in budgets}
    assert set(by_ref) == {"T1", "PS1", "T2"}
    assert len(by_ref["T1"].loads) == 45
    assert len(by_ref["PS1"].loads) == 3
    assert len(by_ref["T2"].loads) == 0

    # Standalone PDF: T1 (2+ pages) + PS1 (1 page) + T2 (1 page).
    standalone = tmp_path / "multi_standalone.pdf"
    session.export_power_budget_pdf(standalone)
    pages = _extract_pages(standalone)
    t1_pages = [p for p in pages if "T1" in p["text"] and "AC control transformer" in p["text"]]
    ps1_pages = [p for p in pages if "PS1" in p["text"] and "24 V DC supply" in p["text"]]
    t2_pages = [p for p in pages if "T2" in p["text"] and "AC control transformer" in p["text"]]
    assert len(t1_pages) >= 2
    assert len(ps1_pages) == 1
    assert len(t2_pages) == 1
    assert len(pages) == len(t1_pages) + len(ps1_pages) + len(t2_pages)
    _assert_clean_bounds_and_footer(pages)

    cursor = 0
    t1_refs: list[str] = []
    for sub in range(len(t1_pages)):
        page = pages[cursor]
        _assert_headers_and_supply_tag(
            page,
            supply_ref="T1",
            title=session.project.name,
            continued=sub > 0,
            expect_table_headers=True,
        )
        t1_refs.extend(_table_refs_on_page(page))
        cursor += 1
    assert t1_refs == [load.ref for load in by_ref["T1"].loads]

    ps1_page = pages[cursor]
    _assert_headers_and_supply_tag(
        ps1_page,
        supply_ref="PS1",
        title=session.project.name,
        continued=False,
        expect_table_headers=True,
    )
    assert _table_refs_on_page(ps1_page) == [load.ref for load in by_ref["PS1"].loads]
    cursor += 1

    t2_page = pages[cursor]
    _assert_headers_and_supply_tag(
        t2_page,
        supply_ref="T2",
        title=session.project.name,
        continued=False,
        expect_table_headers=True,
    )
    assert "No loads traced on this supply." in t2_page["text"]

    # Print package with index and bookmarks
    plan = plan_print_package(session, sections=["index", "power"])
    power_pages_plan = [p for p in plan.pages if p.section == "power"]
    assert len(power_pages_plan) == len(pages)
    assert [p.sheet_id for p in power_pages_plan] == (
        ["T1"] * len(t1_pages) + ["PS1"] + ["T2"]
    )
    bookmark_titles = [bm.title for bm in plan.bookmarks]
    assert "Control power T1" in bookmark_titles
    assert "Control power PS1" in bookmark_titles
    assert "Control power T2" in bookmark_titles
    index_map = {row.title: row.pdf_page for row in plan.index_rows}
    assert index_map["Control power T1"] == 2
    assert index_map["Control power PS1"] == 2 + len(t1_pages)
    assert index_map["Control power T2"] == 2 + len(t1_pages) + 1

    pkg_pdf = tmp_path / "multi_pkg.pdf"
    result = session.print_package(pkg_pdf, sections=["index", "power"])
    assert result["pages"] == len(plan.pages)
    pkg_pages = _extract_pages(pkg_pdf)
    _assert_clean_bounds_and_footer(
        pkg_pages[1:],
        expected_total_pages=result["pages"],
        start_page_number=2,
    )
    pkg_t1_refs: list[str] = []
    for sub in range(len(t1_pages)):
        pkg_t1_refs.extend(_table_refs_on_page(pkg_pages[1 + sub]))
    assert pkg_t1_refs == [load.ref for load in by_ref["T1"].loads]
    assert _table_refs_on_page(pkg_pages[1 + len(t1_pages)]) == [
        load.ref for load in by_ref["PS1"].loads
    ]
    assert "No loads traced on this supply." in pkg_pages[2 + len(t1_pages)]["text"]


@pytest.mark.parametrize(
    ("paper", "load_count", "min_pages"),
    [
        ("letter", 45, 2),
        ("a4", 45, 2),
        ("tabloid", 45, 1),
        ("a3", 45, 1),
        ("tabloid", 65, 2),
        ("a3", 65, 2),
    ],
)
def test_print_package_paper_sizes_letter_a4_tabloid_a3(
    tmp_path: Path,
    paper: str,
    load_count: int,
    min_pages: int,
) -> None:
    _qt_app()
    title = f"Paper {paper.upper()} {load_count}"
    session = _build_ac_project(load_count, title=title, rated_parts=False)
    budget = analyze(session.project, session.catalog, session.parts)[0]
    expected_refs = [load.ref for load in budget.loads]

    pdf = tmp_path / f"pkg_{paper}_{load_count}.pdf"
    result = session.print_package(pdf, sections=["power"], paper=paper)
    assert result["pages"] >= min_pages
    assert result["pages"] == _qt_pdf_page_count(pdf)

    pages = _extract_pages(pdf)
    exp_w, exp_h = PAPER_SIZES_MM[paper]
    found: list[str] = []
    for idx, page in enumerate(pages):
        assert page["width_mm"] == pytest.approx(exp_w, abs=2.0)
        assert page["height_mm"] == pytest.approx(exp_h, abs=2.0)
        _assert_headers_and_supply_tag(
            page,
            supply_ref="T1",
            title=title,
            continued=idx > 0,
            expect_table_headers=True,
        )
        found.extend(_table_refs_on_page(page))
    assert found == expected_refs
    _assert_clean_bounds_and_footer(pages)
    last_norm = " ".join(pages[-1]["text"].split())
    assert f"{load_count} loads" in last_norm
    assert "Steady load is OVER the 80% margin." in last_norm
    assert "Estimate (not a manufacturer rating):" in last_norm


def test_long_notes_continue_across_summary_pages_without_dropping_warnings(tmp_path: Path) -> None:
    """When notes exceed remaining space (or a full page), summary-only pages continue every line."""

    from panelcad.render.power_report import power_spans

    _qt_app()
    warning_paragraphs = [
        f"Protection warning {i:02d}: Verify branch breaker trip curve, conductor ampacity, and loop impedance for circuit {i:02d} before energizing."
        for i in range(1, 71)
    ]
    loads = [
        LoadLine(
            ref=f"K{i}",
            sheet="main",
            kind="coil",
            steady_w=2.7,
            steady_va=9.5,
            inrush_va=75.0,
            current_a=0.08,
            estimate=False,
            catalog="100-C09KJ10",
            inrush_published=True,
        )
        for i in range(1, 4)
    ]
    budget = SupplyBudget(
        ref="T9",
        sheet="main",
        kind="ac",
        voltage=120.0,
        rating_w=None,
        rating_a=None,
        rating_va=150.0,
        steady_w=8.1,
        steady_va=28.5,
        steady_a=0.24,
        inrush_va=225.0,
        margin=0.80,
        limit_w=None,
        limit_va=120.0,
        inrush_limit_va=893.0,
        method="schneider_9070_type_t",
        method_note="Schneider 9070 Type T, 90% secondary, 20% power factor",
        ok_margin=True,
        ok_inrush=True,
        ok_protection=False,
        method_missing=False,
        catalog="9070T150D23",
        source="",
        loads=loads,
        protection=[{"ok": False, "message": "\n".join(warning_paragraphs)}],
        boost_note="Long boost note explaining coil pickup verification requirements across all branches.",
        suggestion={"manufacturer": "Square D", "catalog": "9070T250D23"},
    )

    spans = power_spans(budget, PAGE_W, PAGE_H, title="Long Warnings")
    assert len(spans) >= 3
    assert spans[0].row_start == 0 and spans[0].row_count == 3 and spans[0].include_summary is False
    assert all(
        s.row_start == 3 and s.row_count == 0 and s.include_summary and s.continued
        for s in spans[1:]
    )

    pdf = tmp_path / "long_notes.pdf"
    write_power_budget_pdf(pdf, [budget], title="Long Warnings")
    pages = _extract_pages(pdf)
    assert len(pages) == len(spans)
    _assert_clean_bounds_and_footer(pages)

    # Loads appear ONLY on page 1; summary-only pages must NOT re-paint loads or say "No loads traced".
    assert _table_refs_on_page(pages[0]) == ["K1", "K2", "K3"]
    for cont_page in pages[1:]:
        _assert_headers_and_supply_tag(
            cont_page,
            supply_ref="T9",
            title="Long Warnings",
            continued=True,
            expect_table_headers=False,
        )
        assert "No loads traced on this supply." not in cont_page["text"]
        assert _table_refs_on_page(cont_page) == []

    combined_notes = " ".join(" ".join(p["text"].split()) for p in pages[1:])
    for i in range(1, 71):
        assert f"Protection warning {i:02d}:" in combined_notes
    assert "Long boost note explaining coil pickup verification" in combined_notes
    assert "Next size up: Square D 9070T250D23" in combined_notes
    assert "Notes (continued)" in pages[-1]["text"]


def test_single_load_with_tall_summary_uses_summary_only_continuation_page(tmp_path: Path) -> None:
    """When 1 load + summary overflows page 1, page 2 is a clean summary-only continuation page."""

    from panelcad.render.power_report import power_spans

    _qt_app()
    # 46 single-line warnings (~170 mm) + totals/bar/margin/inrush (~21 mm):
    # fits on a summary-only continuation page (~199 mm available) but NOT with 1 load + table header (~181 mm).
    warnings = [
        f"Branch check {i:02d}: confirm breaker trip rating for branch {i:02d}."
        for i in range(1, 47)
    ]
    budget = SupplyBudget(
        ref="T8",
        sheet="main",
        kind="ac",
        voltage=120.0,
        rating_w=None,
        rating_a=None,
        rating_va=150.0,
        steady_w=2.7,
        steady_va=9.5,
        steady_a=0.08,
        inrush_va=75.0,
        margin=0.80,
        limit_w=None,
        limit_va=120.0,
        inrush_limit_va=893.0,
        method="schneider_9070_type_t",
        method_note="Schneider 9070 Type T, 90% secondary, 20% power factor",
        ok_margin=True,
        ok_inrush=True,
        ok_protection=False,
        method_missing=False,
        catalog="9070T150D23",
        source="",
        loads=[
            LoadLine(
                ref="K1",
                sheet="main",
                kind="coil",
                steady_w=2.7,
                steady_va=9.5,
                inrush_va=75.0,
                current_a=0.08,
                estimate=False,
                catalog="100-C09KJ10",
                inrush_published=True,
            )
        ],
        protection=[{"ok": False, "message": "\n".join(warnings)}],
    )
    spans = power_spans(budget, PAGE_W, PAGE_H, title="Summary Only Page")
    assert len(spans) == 2
    assert spans[0].row_start == 0 and spans[0].row_count == 1 and spans[0].include_summary is False
    assert spans[1].row_start == 1 and spans[1].row_count == 0 and spans[1].include_summary is True
    assert spans[1].continued is True

    pdf = tmp_path / "summary_only_2p.pdf"
    write_power_budget_pdf(pdf, [budget], title="Summary Only Page")
    pages = _extract_pages(pdf)
    assert len(pages) == 2
    _assert_clean_bounds_and_footer(pages)
    assert _table_refs_on_page(pages[0]) == ["K1"]
    assert _table_refs_on_page(pages[1]) == []
    assert "No loads traced on this supply." not in pages[1]["text"]
    assert "T8 (continued)" in pages[1]["text"]
    for i in range(1, 47):
        assert f"Branch check {i:02d}:" in pages[1]["text"]


def test_print_package_handles_multi_page_notes_continuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Print package _paint_power renders multiple summary-only continuation pages cleanly."""

    import panelcad.core.power_budget as power_budget_mod

    _qt_app()
    session = _build_ac_project(3, title="Package Long Notes", rated_parts=True)
    real_budget = analyze(session.project, session.catalog, session.parts)[0]
    real_budget.protection = [
        {
            "ok": False,
            "message": "\n".join(
                f"Package warning {i:02d}: check breaker coordination and wire size for branch {i:02d}."
                for i in range(1, 71)
            ),
        }
    ]
    monkeypatch.setattr(power_budget_mod, "analyze", lambda *_a, **_kw: [real_budget])

    pdf = tmp_path / "pkg_long_notes.pdf"
    result = session.print_package(pdf, sections=["index", "power"], paper="letter")
    assert result["pages"] >= 4  # 1 index + 1 load page + >=2 summary/notes pages
    pages = _extract_pages(pdf)
    assert len(pages) == result["pages"]
    _assert_clean_bounds_and_footer(
        pages[1:],
        expected_total_pages=result["pages"],
        start_page_number=2,
    )
    assert _table_refs_on_page(pages[1]) == ["K1", "K2", "K3"]
    for note_page in pages[2:]:
        assert _table_refs_on_page(note_page) == []
        assert "No loads traced on this supply." not in note_page["text"]
    combined = " ".join(" ".join(p["text"].split()) for p in pages[2:])
    for i in range(1, 71):
        assert f"Package warning {i:02d}:" in combined
    assert "Notes (continued)" in pages[-1]["text"]


def test_paint_supply_page_default_compat_and_budget_immutability(tmp_path: Path) -> None:
    """Default paint_supply_page works for 1-page budgets, summary-only span does not repaint loads, and budget is unmutated."""

    from PySide6.QtCore import QRectF

    from panelcad.render.page import PRINT_PAPER
    from panelcad.render.pdf import atomic_pdf_writer
    from panelcad.render.qt_painter import QtPainter

    _qt_app()
    session_small = _build_ac_project(3, title="Compat Check")
    budget_small = analyze(session_small.project, session_small.catalog, session_small.parts)[0]
    snapshot_small = copy.deepcopy(budget_small)
    snapshot_small_dict = budget_small.to_dict()

    default_pdf = tmp_path / "default_compat.pdf"
    with atomic_pdf_writer(default_pdf, resolution=300, width_mm=PAGE_W, height_mm=PAGE_H) as (
        writer,
        painter,
    ):
        dpi_x = float(writer.logicalDpiX() or 72)
        dpi_y = float(writer.logicalDpiY() or 72)
        painter.scale(dpi_x / 25.4, dpi_y / 25.4)
        painter.fillRect(QRectF(0, 0, PAGE_W, PAGE_H), PRINT_PAPER)
        paint_supply_page(QtPainter(painter, print_paper=True), budget_small, title="Compat Check")

    pages = _extract_pages(default_pdf)
    assert len(pages) == 1
    assert _table_refs_on_page(pages[0]) == ["K1", "K2", "K3"]
    assert "3 loads" in pages[0]["text"]
    assert budget_small == snapshot_small
    assert budget_small.to_dict() == snapshot_small_dict

    # Calling paint_supply_page with row_start=len(loads), row_count=0 must NOT paint all loads.
    session_45 = _build_ac_project(45, title="Summary Only Guard")
    budget_45 = analyze(session_45.project, session_45.catalog, session_45.parts)[0]
    snapshot_45 = copy.deepcopy(budget_45)
    snapshot_45_dict = budget_45.to_dict()

    summary_only_pdf = tmp_path / "summary_only_direct.pdf"
    with atomic_pdf_writer(
        summary_only_pdf, resolution=300, width_mm=PAGE_W, height_mm=PAGE_H
    ) as (writer, painter):
        dpi_x = float(writer.logicalDpiX() or 72)
        dpi_y = float(writer.logicalDpiY() or 72)
        painter.scale(dpi_x / 25.4, dpi_y / 25.4)
        painter.fillRect(QRectF(0, 0, PAGE_W, PAGE_H), PRINT_PAPER)
        paint_supply_page(
            QtPainter(painter, print_paper=True),
            budget_45,
            title="Summary Only Guard",
            page_index=1,
            page_count=2,
            row_start=len(budget_45.loads),
            row_count=0,
        )

    summary_pages = _extract_pages(summary_only_pdf)
    assert len(summary_pages) == 1
    assert _table_refs_on_page(summary_pages[0]) == []
    assert "No loads traced on this supply." not in summary_pages[0]["text"]
    assert "T1 (continued)" in summary_pages[0]["text"]
    assert "45 loads" in summary_pages[0]["text"]
    assert budget_45 == snapshot_45
    assert budget_45.to_dict() == snapshot_45_dict

    # Full render of 45-load budget also does not mutate the budget.
    write_power_budget_pdf(tmp_path / "immut_45.pdf", [budget_45], title="Summary Only Guard")
    assert budget_45 == snapshot_45
    assert budget_45.to_dict() == snapshot_45_dict
