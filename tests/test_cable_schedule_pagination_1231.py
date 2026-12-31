"""Regression tests for multi-page cable schedule PDF pagination."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from panelcad import Session
from panelcad.core.cables import (
    INSTRUMENT_SHIELD_SOURCE,
    VFD_SHIELD_SOURCE,
    pull_rows,
    termination_rows,
)
from panelcad.core.models import Cable, CableConductor
from panelcad.render.cable_schedule import (
    HEADER_H,
    MARGIN_X,
    MARGIN_Y,
    PAGE_H,
    PAGE_W,
    ROW_H,
    write_cable_schedule_pdf,
)

_SCHEDULE_HEADERS = (
    "TAG",
    "FROM",
    "TO",
    "CABLE TYPE",
    "CND",
    "GAUGE",
    "SHIELD",
    "LENGTH",
    "GLAND",
    "ROUTE",
)
_PULL_HEADERS = ("CABLE TYPE", "GAUGE", "CABLES", "RUN", "PULL", "UNIT", "MISSING")
_TERM_HEADERS = (
    "CABLE",
    "COND",
    "COLOR",
    "WIRE",
    "PANEL TERMINAL",
    "FIELD TERMINAL",
    "ROLE",
    "SPARE",
)
_CONTENT_TOP = MARGIN_Y + HEADER_H
_FOOTER_RULE_Y = PAGE_H - MARGIN_Y - 1.5 - 3.2


def _qt_app() -> None:
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


def _inspect_pdf(pdf_path: Path) -> list[dict]:
    """Return per-page geometry, text spans, and drawn table-cell rects in mm."""

    pt_to_mm = 25.4 / 72.0
    pages: list[dict] = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            spans: list[dict[str, float | str]] = []
            data = page.get_text("dict")
            for block in data.get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = str(span.get("text") or "").strip()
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
            cell_rects: list[tuple[float, float, float, float]] = []
            for drawing in page.get_drawings():
                rect = drawing.get("rect")
                if rect is None:
                    continue
                x0 = rect.x0 * pt_to_mm
                y0 = rect.y0 * pt_to_mm
                x1 = rect.x1 * pt_to_mm
                y1 = rect.y1 * pt_to_mm
                w = x1 - x0
                h = y1 - y0
                if abs(h - ROW_H) <= 1.2 and 5.0 <= w <= PAGE_W - 20.0:
                    cell_rects.append((x0, y0, x1, y1))
            pages.append(
                {
                    "width_mm": float(page.rect.width) * pt_to_mm,
                    "height_mm": float(page.rect.height) * pt_to_mm,
                    "text": page.get_text("text"),
                    "spans": spans,
                    "cell_rects": cell_rects,
                }
            )
    return pages


def _spans_in_band(page: dict, y_min: float, y_max: float) -> list[dict[str, float | str]]:
    return [
        span
        for span in page["spans"]
        if float(span["y0"]) >= y_min and float(span["y1"]) <= y_max
    ]


def _assert_headers_present(page: dict, headers: tuple[str, ...]) -> None:
    """Assert every column header label appears inside the table body area."""

    body_texts = {
        str(span["text"])
        for span in page["spans"]
        if float(span["y0"]) >= _CONTENT_TOP - 0.5 and float(span["y1"]) < _FOOTER_RULE_Y
    }
    for name in headers:
        assert name in body_texts, f"missing column header {name!r}; found {sorted(body_texts)}"


def _assert_page_clean(
    page: dict,
    *,
    page_num: int,
    total_pages: int,
    has_notes: bool,
    has_cite: bool = False,
) -> None:
    """Assert page numbers, page bounds, and clear separation above notes and footer."""

    assert page["width_mm"] == pytest.approx(PAGE_W, abs=0.5)
    assert page["height_mm"] == pytest.approx(PAGE_H, abs=0.5)

    header_spans = _spans_in_band(page, 6.0, _CONTENT_TOP + 0.5)
    expected_header_page = f"{page_num} of {total_pages}"
    assert any(expected_header_page in str(s["text"]) for s in header_spans), (
        f"page {page_num}: missing header page marker {expected_header_page!r}"
    )

    footer_spans = _spans_in_band(page, _FOOTER_RULE_Y, PAGE_H - 6.0)
    expected_footer_page = f"{page_num} / {total_pages}"
    assert any(str(s["text"]) == expected_footer_page for s in footer_spans), (
        f"page {page_num}: missing footer page marker {expected_footer_page!r}"
    )
    footer_top_y = min(float(s["y0"]) for s in footer_spans)
    assert footer_top_y > _FOOTER_RULE_Y

    bottom_ceiling = _FOOTER_RULE_Y
    note_spans: list[dict[str, float | str]] = []
    if has_notes:
        note_hits = [
            s
            for s in page["spans"]
            if "Pull length is the entered length plus slack." in str(s["text"])
        ]
        assert len(note_hits) == 1, f"page {page_num}: expected pull-length note"
        note_span = note_hits[0]
        assert float(note_span["y1"]) < _FOOTER_RULE_Y - 0.5
        note_spans.append(note_span)
        bottom_ceiling = float(note_span["y0"])

        if has_cite:
            cite_hits = [
                s for s in page["spans"] if "Rockwell" in str(s["text"]) and "shield:" in str(s["text"])
            ]
            assert len(cite_hits) == 1, f"page {page_num}: expected shield citation note"
            cite_span = cite_hits[0]
            assert float(cite_span["y1"]) < float(note_span["y0"])
            note_spans.append(cite_span)
            bottom_ceiling = float(cite_span["y0"])

    # Every body text span must stay inside horizontal margins and cleanly above notes/footer.
    note_ids = {id(s) for s in note_spans}
    footer_ids = {id(s) for s in footer_spans}
    header_ids = {id(s) for s in header_spans}
    for span in page["spans"]:
        if id(span) in note_ids or id(span) in footer_ids or id(span) in header_ids:
            continue
        assert float(span["x0"]) >= MARGIN_X - 0.5, f"page {page_num}: span left of margin: {span}"
        assert float(span["x1"]) <= PAGE_W - MARGIN_X + 0.5, (
            f"page {page_num}: span right of margin: {span}"
        )
        assert float(span["y0"]) >= _CONTENT_TOP - 0.5, (
            f"page {page_num}: span above content top: {span}"
        )
        assert float(span["y1"]) < bottom_ceiling - 1.0, (
            f"page {page_num}: span {span['text']!r} (y1={span['y1']:.2f}) "
            f"encroaches on notes/footer ceiling ({bottom_ceiling:.2f})"
        )

    # Every drawn table-cell border must also stay cleanly inside margins and above notes/footer.
    assert page["cell_rects"], f"page {page_num}: expected drawn table cell rectangles"
    for x0, y0, x1, y1 in page["cell_rects"]:
        assert x0 >= MARGIN_X - 0.5
        assert x1 <= PAGE_W - MARGIN_X + 0.5
        assert y0 >= _CONTENT_TOP - 0.5
        assert y1 < bottom_ceiling - 1.0, (
            f"page {page_num}: table row rect bottom y1={y1:.2f} "
            f"overlaps notes/footer ceiling ({bottom_ceiling:.2f})"
        )


def _make_cable(
    idx: int,
    *,
    cable_type: str = "3C+G #14 TC-ER",
    gauge: str = "#14",
    conductors: int = 4,
    shield: bool = False,
    shield_bond: str = "",
    shield_source: str = "",
    to_kind: str = "motor",
    length: float = 50.0,
    with_assignments: int = 0,
) -> Cable:
    assignments: list[CableConductor] = []
    for cond_idx in range(1, with_assignments + 1):
        assignments.append(
            CableConductor(
                id=str(cond_idx),
                panel_terminal=f"TB1-{idx}-{cond_idx}",
                field_terminal=f"M{idx}.T{cond_idx}",
                wire_number=f"{idx:02d}{cond_idx}",
                role="phase",
            )
        )
    return Cable(
        tag=f"C{idx}",
        from_strip="TB1" if shield_bond != "both" else "",
        from_device="VFD1" if shield_bond == "both" else "",
        from_terminals=(
            ["VFD1.U", "VFD1.V", "VFD1.W"] if shield_bond == "both" else [f"TB1-{idx}"]
        ),
        to_device=f"TT{idx}" if to_kind == "instrument" else f"M{idx}",
        to_kind=to_kind,
        cable_type=cable_type,
        conductors=conductors,
        gauge=gauge,
        shield=shield,
        drain=shield,
        shield_bond=shield_bond,
        shield_source=shield_source,
        length=length,
        slack_pct=10,
        length_unit="ft",
        route=f"TRAY-{(idx % 3) + 1}",
        assignments=assignments,
    )


def test_empty_cable_schedule_preserves_single_page_layout(tmp_path: Path) -> None:
    _qt_app()
    session = Session.create("Empty Schedule")
    session.set_title_block(drawing_number="E-000", standard="NEMA/ANSI")

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "empty.pdf")
    pages = _inspect_pdf(pdf_path)

    assert len(pages) == 1
    page = pages[0]
    assert "CABLE SCHEDULE" in page["text"]
    assert "CONTINUED" not in page["text"]
    assert "No field cables" in page["text"]
    assert "PULL LIST" not in page["text"]
    _assert_headers_present(page, _SCHEDULE_HEADERS)
    _assert_page_clean(page, page_num=1, total_pages=1, has_notes=True, has_cite=False)


def test_small_three_cable_schedule_stays_single_page_with_pull_list(tmp_path: Path) -> None:
    _qt_app()
    session = Session.create("Small Job")
    session.set_title_block(drawing_number="E-003", standard="NEMA/ANSI")
    session.project.cables.extend(
        [
            _make_cable(1, cable_type="3C+G #14 TC-ER", gauge="#14", length=30.0),
            _make_cable(
                2,
                cable_type="3C+G #12 VFD shielded",
                gauge="#12",
                shield=True,
                shield_bond="both",
                shield_source=VFD_SHIELD_SOURCE,
                length=45.0,
            ),
            _make_cable(
                3,
                cable_type="2PR #18 shielded instrument",
                gauge="#18",
                shield=True,
                shield_bond="panel",
                shield_source=INSTRUMENT_SHIELD_SOURCE,
                to_kind="instrument",
                length=60.0,
            ),
        ]
    )

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "three_cables.pdf")
    pages = _inspect_pdf(pdf_path)

    assert len(pages) == 1
    page = pages[0]
    assert "CABLE SCHEDULE" in page["text"]
    assert "CONTINUED" not in page["text"]
    assert "PULL LIST" in page["text"]
    for tag in ("C1", "C2", "C3"):
        assert tag in page["text"]
    _assert_headers_present(page, _SCHEDULE_HEADERS)
    _assert_headers_present(page, _PULL_HEADERS)
    _assert_page_clean(page, page_num=1, total_pages=1, has_notes=True, has_cite=True)

    c3_y = max(float(s["y1"]) for s in page["spans"] if s["text"] == "C3")
    pull_title_y = min(float(s["y0"]) for s in page["spans"] if s["text"] == "PULL LIST")
    assert pull_title_y > c3_y


def test_thirty_cables_paginate_cleanly_above_notes_and_footer(tmp_path: Path) -> None:
    _qt_app()
    session = Session.create("Thirty Cable Panel")
    session.set_title_block(drawing_number="E-030", standard="NEMA/ANSI")
    for idx in range(1, 31):
        if idx % 5 == 0:
            cable = _make_cable(
                idx,
                cable_type="3C+G #12 VFD shielded",
                gauge="#12",
                shield=True,
                shield_bond="both",
                shield_source=VFD_SHIELD_SOURCE,
                length=20.0 + idx * 5.0,
            )
        elif idx % 7 == 0:
            cable = _make_cable(
                idx,
                cable_type="2PR #18 shielded instrument",
                gauge="#18",
                shield=True,
                shield_bond="panel",
                shield_source=INSTRUMENT_SHIELD_SOURCE,
                to_kind="instrument",
                length=20.0 + idx * 5.0,
            )
        else:
            cable = _make_cable(
                idx,
                cable_type="3C+G #14 TC-ER",
                gauge="#14",
                length=20.0 + idx * 5.0,
            )
        session.project.cables.append(cable)

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "thirty_cables.pdf")
    pages = _inspect_pdf(pdf_path)

    assert len(pages) >= 2
    assert "CABLE SCHEDULE" in pages[0]["text"]
    assert "CONTINUED" not in pages[0]["text"]

    schedule_pages = [p for p in pages if "CABLE SCHEDULE" in p["text"]]
    assert len(schedule_pages) >= 2
    for cont_page in schedule_pages[1:]:
        assert "CABLE SCHEDULE (CONTINUED)" in cont_page["text"]
        _assert_headers_present(cont_page, _SCHEDULE_HEADERS)

    # Every tag C1..C30 must appear exactly once in the TAG column across schedule pages in order.
    found_tags: list[str] = []
    for p in schedule_pages:
        tag_spans = [
            s
            for s in p["spans"]
            if MARGIN_X <= float(s["x0"]) <= MARGIN_X + 14.0
            and str(s["text"]).startswith("C")
            and str(s["text"])[1:].isdigit()
        ]
        tag_spans.sort(key=lambda s: float(s["y0"]))
        found_tags.extend(str(s["text"]) for s in tag_spans)
    assert found_tags == [f"C{i}" for i in range(1, 31)]

    # PULL LIST must appear with all grouped pull rows.
    pull_pages = [p for p in pages if "PULL LIST" in p["text"]]
    assert len(pull_pages) >= 1
    pull_text = "\n".join(p["text"] for p in pull_pages)
    for row in pull_rows(session.project):
        assert row["cable_type"] in pull_text
        assert row["run_length"] in pull_text
        assert row["pull_length"] in pull_text
    for p in pull_pages:
        _assert_headers_present(p, _PULL_HEADERS)

    for idx, page in enumerate(pages, start=1):
        is_schedule = "CABLE SCHEDULE" in page["text"]
        _assert_page_clean(
            page,
            page_num=idx,
            total_pages=len(pages),
            has_notes=True,
            has_cite=is_schedule,
        )

    # Raster check: confirm a clean pure-white band separates the table from notes on every page.
    mm_per_inch = 25.4
    dpi = 150
    with pymupdf.open(str(pdf_path)) as doc:
        for page_info, raw_page in zip(pages, doc):
            pix = raw_page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            max_cell_y1 = max(r[3] for r in page_info["cell_rects"])
            note_tops = [
                float(s["y0"])
                for s in page_info["spans"]
                if "Pull length is the entered length plus slack." in str(s["text"])
                or ("Rockwell" in str(s["text"]) and "shield:" in str(s["text"]))
            ]
            ceiling_y = min(note_tops)
            y_px_start = int((max_cell_y1 + 0.8) / mm_per_inch * dpi)
            y_px_end = int((ceiling_y - 0.8) / mm_per_inch * dpi)
            x_px_start = int(MARGIN_X / mm_per_inch * dpi)
            x_px_end = int((PAGE_W - MARGIN_X) / mm_per_inch * dpi)
            assert y_px_end > y_px_start
            samples = pix.samples
            stride = pix.stride
            for py in range(y_px_start, y_px_end):
                row_off = py * stride
                row_slice = samples[row_off + x_px_start * 3 : row_off + x_px_end * 3]
                assert min(row_slice) == 255, f"unexpected ink in separation band at y_px={py}"


def test_pull_list_inline_fit_and_overflow_boundaries(tmp_path: Path) -> None:
    _qt_app()
    # 17 cables + 2 pull rows fits cleanly inline on page 1 above shield cite, note, and footer.
    fit_session = Session.create("Tight Inline Fit")
    fit_session.set_title_block(drawing_number="E-017", standard="NEMA/ANSI")
    for idx in range(1, 18):
        is_vfd = idx == 17
        fit_session.project.cables.append(
            _make_cable(
                idx,
                cable_type="3C+G #12 VFD shielded" if is_vfd else "3C+G #14 TC-ER",
                gauge="#12" if is_vfd else "#14",
                shield=is_vfd,
                shield_bond="both" if is_vfd else "",
                shield_source=VFD_SHIELD_SOURCE if is_vfd else "",
                length=35.0,
            )
        )
    fit_pages = _inspect_pdf(write_cable_schedule_pdf(fit_session, tmp_path / "boundary_fit.pdf"))
    assert len(fit_pages) == 1
    assert "PULL LIST" in fit_pages[0]["text"]
    _assert_headers_present(fit_pages[0], _SCHEDULE_HEADERS)
    _assert_headers_present(fit_pages[0], _PULL_HEADERS)
    _assert_page_clean(fit_pages[0], page_num=1, total_pages=1, has_notes=True, has_cite=True)

    # 18 cables + 2 pull rows would exceed the bottom margin if kept inline, so pull list moves.
    overflow_session = Session.create("Boundary Panel")
    overflow_session.set_title_block(drawing_number="E-018", standard="NEMA/ANSI")
    for idx in range(1, 19):
        is_vfd = idx == 18
        overflow_session.project.cables.append(
            _make_cable(
                idx,
                cable_type="3C+G #12 VFD shielded" if is_vfd else "3C+G #14 TC-ER",
                gauge="#12" if is_vfd else "#14",
                shield=is_vfd,
                shield_bond="both" if is_vfd else "",
                shield_source=VFD_SHIELD_SOURCE if is_vfd else "",
                length=35.0,
            )
        )

    pdf_path = write_cable_schedule_pdf(overflow_session, tmp_path / "boundary_overflow.pdf")
    pages = _inspect_pdf(pdf_path)

    assert len(pages) == 2
    assert "CABLE SCHEDULE" in pages[0]["text"]
    assert "PULL LIST" not in pages[0]["text"]
    assert "C18" in pages[0]["text"]

    assert "PULL LIST" in pages[1]["text"]
    assert "CABLE SCHEDULE" not in pages[1]["text"]
    _assert_headers_present(pages[1], _PULL_HEADERS)
    for row in pull_rows(overflow_session.project):
        assert row["cable_type"] in pages[1]["text"]
        assert row["pull_length"] in pages[1]["text"]

    _assert_page_clean(pages[0], page_num=1, total_pages=2, has_notes=True, has_cite=True)
    _assert_page_clean(pages[1], page_num=2, total_pages=2, has_notes=True, has_cite=False)

    # 21 cables exactly fills page 1; pull list moves cleanly to page 2.
    full_session = Session.create("Exact Page Schedule")
    full_session.set_title_block(drawing_number="E-021", standard="NEMA/ANSI")
    for idx in range(1, 22):
        full_session.project.cables.append(_make_cable(idx, length=25.0))
    full_pages = _inspect_pdf(write_cable_schedule_pdf(full_session, tmp_path / "exact_21.pdf"))
    assert len(full_pages) == 2
    assert "C21" in full_pages[0]["text"] and "PULL LIST" not in full_pages[0]["text"]
    assert "PULL LIST" in full_pages[1]["text"] and "CABLE SCHEDULE" not in full_pages[1]["text"]
    _assert_headers_present(full_pages[1], _PULL_HEADERS)
    _assert_page_clean(full_pages[0], page_num=1, total_pages=2, has_notes=True, has_cite=False)
    _assert_page_clean(full_pages[1], page_num=2, total_pages=2, has_notes=True, has_cite=False)


def test_long_pull_list_paginates_across_pages_with_repeated_headers(tmp_path: Path) -> None:
    _qt_app()
    session = Session.create("Long Pull List")
    session.set_title_block(drawing_number="E-028", standard="NEMA/ANSI")
    for idx in range(1, 29):
        session.project.cables.append(
            _make_cable(
                idx,
                cable_type=f"SPEC-{idx:02d} TC-ER",
                gauge="#14",
                length=10.0 + idx,
            )
        )

    expected_pulls = pull_rows(session.project)
    assert len(expected_pulls) == 28

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "long_pull_list.pdf")
    pages = _inspect_pdf(pdf_path)

    schedule_pages = [p for p in pages if "CABLE SCHEDULE" in p["text"]]
    pull_pages = [
        p for p in pages if "PULL LIST" in p["text"] and "CABLE SCHEDULE" not in p["text"]
    ]
    assert len(schedule_pages) == 2
    assert len(pull_pages) == 2
    assert len(pages) == 4

    assert "PULL LIST" in pull_pages[0]["text"]
    assert "CONTINUED" not in pull_pages[0]["text"]
    assert "PULL LIST (CONTINUED)" in pull_pages[1]["text"]

    found_specs: list[str] = []
    for p in pull_pages:
        _assert_headers_present(p, _PULL_HEADERS)
        spec_spans = [
            s
            for s in p["spans"]
            if MARGIN_X <= float(s["x0"]) <= MARGIN_X + 88.0
            and str(s["text"]).startswith("SPEC-")
        ]
        spec_spans.sort(key=lambda s: float(s["y0"]))
        found_specs.extend(str(s["text"]) for s in spec_spans)
    assert found_specs == [f"SPEC-{i:02d} TC-ER" for i in range(1, 29)]

    for idx, page in enumerate(pages, start=1):
        _assert_page_clean(page, page_num=idx, total_pages=len(pages), has_notes=True, has_cite=False)


def test_schedule_pull_list_and_terminations_order_and_page_numbering(tmp_path: Path) -> None:
    _qt_app()
    session = Session.create("Full Package")
    session.set_title_block(drawing_number="E-900", standard="NEMA/ANSI")
    for idx in range(1, 26):
        session.project.cables.append(
            _make_cable(
                idx,
                cable_type=f"TYPE-{idx:02d} #14 TC-ER",
                gauge="#14",
                shield=(idx == 1),
                shield_bond="both" if idx == 1 else "",
                shield_source=VFD_SHIELD_SOURCE if idx == 1 else "",
                length=15.0 + idx * 2.0,
                with_assignments=2,
            )
        )

    assert len(pull_rows(session.project)) == 25
    assert len(termination_rows(session.project)) == 50

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "full_with_terms.pdf")
    pages = _inspect_pdf(pdf_path)

    # 2 schedule pages (21 + 4) + 2 pull-list pages (21 + 4) + 3 termination pages (22 + 22 + 6) = 7
    assert len(pages) == 7

    assert "CABLE SCHEDULE" in pages[0]["text"] and "CONTINUED" not in pages[0]["text"]
    assert "CABLE SCHEDULE (CONTINUED)" in pages[1]["text"]
    assert "PULL LIST" in pages[2]["text"] and "CONTINUED" not in pages[2]["text"]
    assert "PULL LIST (CONTINUED)" in pages[3]["text"]
    for term_page in pages[4:]:
        assert "CABLE TERMINATIONS" in term_page["text"]
        _assert_headers_present(term_page, _TERM_HEADERS)

    # Every termination row appears across the termination pages.
    term_text = "\n".join(p["text"] for p in pages[4:])
    for idx in range(1, 26):
        assert f"TB1-{idx}-1" in term_text
        assert f"M{idx}.T2" in term_text

    # Every single page has accurate overall header/footer numbering and clean margins.
    for idx, page in enumerate(pages, start=1):
        is_schedule = idx in {1, 2}
        is_pull = idx in {3, 4}
        _assert_page_clean(
            page,
            page_num=idx,
            total_pages=len(pages),
            has_notes=is_schedule or is_pull,
            has_cite=is_schedule,
        )
