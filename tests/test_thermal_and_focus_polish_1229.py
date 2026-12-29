"""Regression tests for enclosure thermal assumptions fit/pagination and Focus View base tag clarity."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.core.focus_view import FocusMode, build_focus_plan
from panelcad.core.ladder import sheet_drawing_style
from panelcad.core.thermal import compute_heat_load
from panelcad.render.focus_view import (
    _component_sheet_rect,
    _render_sheet_focus_view,
    _resolve_schematic_tags,
)
from panelcad.render.print_package import (
    MARGIN_X,
    MARGIN_Y,
    PAPER_SIZES_MM,
    plan_print_package,
    write_print_package,
)
from panelcad.render.qt_painter import text_advance_mm
from panelcad.render.thermal_page import thermal_spans, write_thermal_pdf

ROOT = Path(__file__).resolve().parents[1]
EX_01 = ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
EX_02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"
EX_DOL = ROOT / "examples" / "dol_starter.pcad.yaml"


def _qt_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _norm_pdf_text(text: str) -> str:
    """Normalize PDF text so ligatures (U+FB01, U+FB02, etc.) and whitespace compare cleanly."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _pdf_page_text_and_bounds_mm(pdf_path: Path, page_index: int) -> tuple[str, float, float]:
    """Return (NFKC-normalized page text, max y1 above footer rule, max x1 above footer rule)."""
    pt_to_mm = 25.4 / 72.0
    _pw, page_h = PAPER_SIZES_MM["letter"]
    footer_rule_y = page_h - MARGIN_Y + 2.0 - 4.2
    with pymupdf.open(str(pdf_path)) as doc:
        page = doc[page_index]
        text = _norm_pdf_text(page.get_text("text"))
        max_y1 = 0.0
        max_x1 = 0.0
        data = page.get_text("dict")
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    raw = str(span.get("text") or "").strip()
                    if not raw:
                        continue
                    _x0, y0, x1, y1 = (coord * pt_to_mm for coord in span["bbox"])
                    if y0 < footer_rule_y - 0.5:
                        max_y1 = max(max_y1, y1)
                        max_x1 = max(max_x1, x1)
    return text, max_y1, max_x1


def _assert_all_assumptions_present(pdf_text: str, assumptions: list[str]) -> None:
    norm_page = _norm_pdf_text(pdf_text)
    for idx, line in enumerate(assumptions):
        norm_line = _norm_pdf_text(str(line))
        assert norm_line in norm_page, f"Assumption [{idx}] missing or truncated: {line!r}"


# ---------------------------------------------------------------------------
# Defect 1: Enclosure Thermal Assumptions fit & multi-page pagination
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("project_path", "expected_page_1based"),
    [
        (EX_01, 18),
        (EX_DOL, 22),
    ],
)
def test_print_package_thermal_assumptions_complete_on_single_page_for_01_and_dol(
    tmp_path: Path,
    project_path: Path,
    expected_page_1based: int,
) -> None:
    """01_dol_motor_starter p.18 and dol_starter p.22 fit every assumption sentence on 1 page."""
    _qt_app()
    session = Session.open(project_path)
    report = compute_heat_load(session.project, session.catalog, getattr(session, "parts", None))
    assumptions = list(report.get("assumptions") or [])
    assert assumptions

    pkg_pdf = tmp_path / f"{project_path.stem}_package.pdf"
    write_print_package(session, pkg_pdf)
    plan = plan_print_package(session)
    thermal_indices = [i for i, page in enumerate(plan.pages) if page.section == "thermal"]
    assert len(thermal_indices) == 1
    assert thermal_indices[0] + 1 == expected_page_1based

    page_w, page_h = PAPER_SIZES_MM["letter"]
    footer_rule_y = page_h - MARGIN_Y + 2.0 - 4.2
    page_text, max_y1, max_x1 = _pdf_page_text_and_bounds_mm(pkg_pdf, thermal_indices[0])
    _assert_all_assumptions_present(page_text, assumptions)
    assert max_y1 <= footer_rule_y - 4.0, (
        f"{project_path.name}: thermal content y1={max_y1:.2f} too close to footer {footer_rule_y:.2f}"
    )
    assert max_x1 <= page_w - MARGIN_X + 0.5, (
        f"{project_path.name}: thermal content x1={max_x1:.2f} crosses right margin {page_w - MARGIN_X:.2f}"
    )

    standalone_pdf = tmp_path / f"{project_path.stem}_thermal.pdf"
    res = write_thermal_pdf(session, standalone_pdf, report=report)
    assert res["pages"] == 1
    s_text, s_max_y1, s_max_x1 = _pdf_page_text_and_bounds_mm(standalone_pdf, 0)
    _assert_all_assumptions_present(s_text, assumptions)
    assert s_max_y1 <= footer_rule_y - 4.0
    assert s_max_x1 <= page_w - MARGIN_X + 0.5


@pytest.mark.parametrize("project_path", [EX_01, EX_DOL])
def test_thermal_compact_single_page_fits_under_wider_linux_font_metrics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    project_path: Path,
) -> None:
    """Compact 1-page thermal layout still fits every assumption sentence under wider metrics."""
    import panelcad.render.qt_painter as qp_mod

    _qt_app()
    orig_advance = qp_mod.text_advance_mm
    monkeypatch.setattr(
        qp_mod,
        "text_advance_mm",
        lambda text, size_mm, bold=False, min_size_mm=0.9: (
            orig_advance(text, size_mm, bold=bold, min_size_mm=min_size_mm) * 1.18
        ),
    )

    session = Session.open(project_path)
    report = compute_heat_load(session.project, session.catalog, getattr(session, "parts", None))
    pdf_path = tmp_path / f"{project_path.stem}_wide_thermal.pdf"
    res = write_thermal_pdf(session, pdf_path, report=report)
    assert res["pages"] == 1

    _page_w, page_h = PAPER_SIZES_MM["letter"]
    footer_rule_y = page_h - MARGIN_Y + 2.0 - 4.2
    text, max_y1, _max_x1 = _pdf_page_text_and_bounds_mm(pdf_path, 0)
    _assert_all_assumptions_present(text, list(report.get("assumptions") or []))
    assert max_y1 <= footer_rule_y - 4.0


def test_thermal_spans_paginates_overflowing_first_and_last_pages_without_truncation(
    tmp_path: Path,
) -> None:
    """Overflowing 1-page and tall-last-row multi-page thermal reports never truncate assumptions."""
    _qt_app()
    session = Session.open(EX_01)
    base_report = compute_heat_load(session.project, session.catalog, getattr(session, "parts", None))
    page_w, page_h = PAPER_SIZES_MM["letter"]

    # Case A: rows fit inside first_budget (24 single-line rows = 153.6 mm < 175.1 mm),
    # but extra assumption notes make even the compact 1-page layout overflow.
    report_a = dict(base_report)
    report_a["devices"] = [
        {
            "ref": f"K{i}",
            "description": f"Control relay module {i} for auxiliary interlock",
            "catalog": f"REL-{i:03d}",
            "watts": 1.5,
            "source_label": "ESTIMATE",
            "max_ambient_c": None,
            "max_ambient_basis": "",
            "margin_k": None,
        }
        for i in range(1, 26)
    ]
    extra_notes = [
        f"Supplemental verification note {i}: confirm ambient clearance, airflow path, and final enclosure rating before release."
        for i in range(1, 10)
    ]
    report_a["assumptions"] = [*list(base_report["assumptions"]), *extra_notes]

    spans_a = thermal_spans(report_a, page_w, page_h)
    assert len(spans_a) >= 2
    assert sum(count for _start, count in spans_a) == len(report_a["devices"])

    pdf_a = tmp_path / "thermal_overflow_page1.pdf"
    res_a = write_thermal_pdf(session, pdf_a, report=report_a)
    assert res_a["pages"] == len(spans_a)
    with pymupdf.open(str(pdf_a)) as doc:
        last_text_a = _norm_pdf_text(doc[-1].get_text("text"))
        first_text_a = _norm_pdf_text(doc[0].get_text("text"))
    _assert_all_assumptions_present(last_text_a, list(report_a["assumptions"]))
    assert "Assumptions" not in first_text_a

    # Case B: multi-page report whose final single row is very tall (exceeds last_budget,
    # fits in full_budget). Must add a clean continuation page for Assumptions instead of truncating.
    report_b = dict(base_report)
    normal_rows = [
        {
            "ref": f"D{i}",
            "description": f"DIN module {i}",
            "catalog": f"MOD-{i:02d}",
            "watts": 1.0,
            "source_label": "ESTIMATE",
            "max_ambient_c": None,
            "max_ambient_basis": "",
            "margin_k": None,
        }
        for i in range(1, 28)
    ]
    tall_last_row = {
        "ref": "Z1",
        "description": " ".join(f"ThermalInterfaceBlockSection{i:02d}" for i in range(1, 80)),
        "catalog": "TIB-999",
        "watts": 12.0,
        "source_label": "ESTIMATE",
        "max_ambient_c": 50.0,
        "max_ambient_basis": "published",
        "margin_k": 2.9,
    }
    report_b["devices"] = [*normal_rows, tall_last_row]
    report_b["assumptions"] = list(base_report["assumptions"])

    spans_b = thermal_spans(report_b, page_w, page_h)
    assert len(spans_b) >= 3
    assert sum(count for _start, count in spans_b) == len(report_b["devices"])

    pdf_b = tmp_path / "thermal_overflow_last_row.pdf"
    res_b = write_thermal_pdf(session, pdf_b, report=report_b)
    assert res_b["pages"] == len(spans_b)
    with pymupdf.open(str(pdf_b)) as doc:
        page_texts_b = [_norm_pdf_text(page.get_text("text")) for page in doc]
    _assert_all_assumptions_present(page_texts_b[-1], list(report_b["assumptions"]))
    assert all("Assumptions" not in text for text in page_texts_b[:-1])


# ---------------------------------------------------------------------------
# Defect 2: Focus View base tag visibility near highlight borders
# ---------------------------------------------------------------------------


def _tag_pixel_stats(
    img: QImage,
    *,
    pw_mm: float,
    ph_mm: float,
    tag_at: tuple[float, float, str, float],
    text: str,
) -> tuple[int, int, int, int]:
    """Return (blue_border_px, left_dark_ink_px, right_dark_ink_px, white_bg_px) in tag ink box."""
    sc = img.width() / pw_mm
    banner_h = img.height() - int(round(ph_mm * sc))
    rx, ry, ralign, rsize = tag_at
    adv = text_advance_mm(text, float(rsize))
    if ralign == "end":
        gx0, gx1 = rx - adv, rx
    elif ralign == "middle":
        gx0, gx1 = rx - adv * 0.5, rx + adv * 0.5
    else:
        gx0, gx1 = rx, rx + adv
    gy0, gy1 = ry - float(rsize) * 0.80, ry + 0.05

    px0 = max(0, int(round(gx0 * sc)))
    px1 = min(img.width() - 1, int(round(gx1 * sc)))
    py0 = max(0, int(round(banner_h + gy0 * sc)))
    py1 = min(img.height() - 1, int(round(banner_h + gy1 * sc)))
    mid_x = (px0 + px1) // 2

    blue_border_px = 0
    left_dark_px = 0
    right_dark_px = 0
    white_bg_px = 0
    for y in range(py0, py1 + 1):
        for x in range(px0, px1 + 1):
            c = img.pixelColor(x, y)
            r, g, b = c.red(), c.green(), c.blue()
            if b - r > 50 and r < 85:
                blue_border_px += 1
            if r < 65 and g < 65 and b < 65:
                if x <= mid_x:
                    left_dark_px += 1
                else:
                    right_dark_px += 1
            if r > 240 and g > 240 and b > 240:
                white_bg_px += 1
    return blue_border_px, left_dark_px, right_dark_px, white_bg_px


@pytest.mark.parametrize(
    "mode",
    [
        FocusMode.ISOLATE_CIRCUIT,
        FocusMode.FAULT_PATH,
        FocusMode.DIM_OTHERS,
        FocusMode.NORMAL,
    ],
)
def test_focus_view_02_u1_m1_base_tag_clears_highlight_border_in_all_modes(
    mode: FocusMode,
) -> None:
    """On 02 U1 Focus View, M1's base tag (both 'M' and '1') renders crisp with no border slice."""
    _qt_app()
    session = Session.open(EX_02)
    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="component",
        target="U1",
        sheet_id="power",
        symptom="vfd_faulted",
        mode=mode,
    )
    sheet = session.project.sheet("power")
    img, _w, _h = _render_sheet_focus_view(
        session.project,
        session.catalog,
        sheet,
        plan,
        dpi=200,
        base_dir=EX_02.parent,
    )
    pw_mm, ph_mm = sheet.page.dimensions()
    style = sheet_drawing_style(sheet, session.project)
    tags, _elem = _resolve_schematic_tags(
        session.project,
        session.catalog,
        sheet,
        style=style,
        sheet_no=1,
    )
    m1_tag = tags["M1"]
    blue_px, left_dark, right_dark, white_px = _tag_pixel_stats(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        tag_at=m1_tag,
        text="M1",
    )
    assert blue_px == 0, f"mode={mode.value}: halo border slices M1 base tag ({blue_px} blue px)"
    assert left_dark >= 10, f"mode={mode.value}: 'M' ink too faint ({left_dark} dark px)"
    assert right_dark >= 6, f"mode={mode.value}: '1' ink too faint ({right_dark} dark px)"
    assert white_px >= 40, f"mode={mode.value}: expected clean paper background behind M1"

    # Confirm the highlight halo border itself remains intact away from the M1 tag.
    sc = img.width() / pw_mm
    banner_h = img.height() - int(round(ph_mm * sc))
    m1_comp = sheet.component("M1")
    m1_halo = _component_sheet_rect(sheet, session.catalog, m1_comp).adjusted(-1.8, -1.8, 1.8, 1.8)
    border_x = int(round(m1_halo.left() * sc))
    sample_y_above = int(round(banner_h + (m1_halo.top() + 2.0) * sc))
    sample_y_below = int(round(banner_h + (m1_halo.bottom() - 2.0) * sc))
    for sample_y in (sample_y_above, sample_y_below):
        c = img.pixelColor(border_x, sample_y)
        assert c.blue() - c.red() > 50, (
            f"mode={mode.value}: M1 left halo border missing at y={sample_y}: rgb=({c.red()},{c.green()},{c.blue()})"
        )


def test_focus_view_03_k1_f1_base_tag_clears_highlight_borders() -> None:
    """On 03 K1 power Focus View, F1's base tag renders crisp without halo border slicing '1'."""
    _qt_app()
    session = Session.open(EX_03)
    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="component",
        target="K1",
        sheet_id="power",
        symptom="motor_wont_start",
        mode=FocusMode.FAULT_PATH,
    )
    sheet = session.project.sheet("power")
    img, _w, _h = _render_sheet_focus_view(
        session.project,
        session.catalog,
        sheet,
        plan,
        dpi=200,
        base_dir=EX_03.parent,
    )
    pw_mm, ph_mm = sheet.page.dimensions()
    style = sheet_drawing_style(sheet, session.project)
    tags, _elem = _resolve_schematic_tags(
        session.project,
        session.catalog,
        sheet,
        style=style,
        sheet_no=1,
    )
    f1_tag = tags["F1"]
    blue_px, left_dark, right_dark, white_px = _tag_pixel_stats(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        tag_at=f1_tag,
        text="F1",
    )
    assert blue_px == 0, f"Halo border slices F1 base tag ({blue_px} blue px)"
    assert left_dark >= 10, f"'F' ink too faint ({left_dark} dark px)"
    assert right_dark >= 8, f"'1' ink too faint ({right_dark} dark px)"
    assert white_px >= 50, "Expected clean paper background behind F1"
