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


def _is_blue_border_pixel(c) -> bool:
    return (c.blue() - c.red() > 50) and (c.red() < 85)


def _is_dark_ink_pixel(c) -> bool:
    return c.red() < 70 and c.green() < 70 and c.blue() < 70


def _is_paper_halo_pixel(c) -> bool:
    return c.red() > 195 and c.green() > 195 and c.blue() > 195


def _tag_legibility_stats(
    img: QImage,
    *,
    pw_mm: float,
    ph_mm: float,
    tag_at: tuple[float, float, str, float],
    text: str,
    border_x_mm: float,
) -> tuple[int, int, int]:
    """Return (left_dark_px, right_dark_px, border_halo_px) for a base tag crossing a halo border."""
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
    gy0, gy1 = ry - float(rsize) * 0.78, ry + 0.05

    px0 = max(0, int(round(gx0 * sc)))
    px1 = min(img.width() - 1, int(round(gx1 * sc)))
    py0 = max(0, int(round(banner_h + gy0 * sc)))
    py1 = min(img.height() - 1, int(round(banner_h + gy1 * sc)))
    mid_x = (px0 + px1) // 2

    bx0 = max(0, int(round((border_x_mm - 0.40) * sc)))
    bx1 = min(img.width() - 1, int(round((border_x_mm + 0.40) * sc)))

    left_dark_px = 0
    right_dark_px = 0
    border_halo_px = 0
    for y in range(py0, py1 + 1):
        for x in range(px0, px1 + 1):
            c = img.pixelColor(x, y)
            if _is_dark_ink_pixel(c):
                if x <= mid_x:
                    left_dark_px += 1
                else:
                    right_dark_px += 1
            if bx0 <= x <= bx1 and _is_paper_halo_pixel(c):
                near_dark = any(
                    _is_dark_ink_pixel(img.pixelColor(nx, ny))
                    for dy in (-2, -1, 0, 1, 2)
                    for dx in (-2, -1, 0, 1, 2)
                    if px0 <= (nx := x + dx) <= px1 and py0 <= (ny := y + dy) <= py1
                )
                if near_dark:
                    border_halo_px += 1
    return left_dark_px, right_dark_px, border_halo_px


def _assert_vertical_border_continuous(
    img: QImage,
    *,
    pw_mm: float,
    ph_mm: float,
    x_mm: float,
    y0_mm: float,
    y1_mm: float,
    label: str,
) -> None:
    sc = img.width() / pw_mm
    banner_h = img.height() - int(round(ph_mm * sc))
    cx = int(round(x_mm * sc))
    py0 = int(round(banner_h + y0_mm * sc))
    py1 = int(round(banner_h + y1_mm * sc))
    assert py1 >= py0
    missing = [
        y
        for y in range(py0, py1 + 1)
        if not any(_is_blue_border_pixel(img.pixelColor(cx + dx, y)) for dx in (-1, 0, 1))
    ]
    assert not missing, f"{label}: vertical highlight border has gap at y rows {missing[:8]}"


def _assert_horizontal_border_continuous(
    img: QImage,
    *,
    pw_mm: float,
    ph_mm: float,
    y_mm: float,
    x0_mm: float,
    x1_mm: float,
    label: str,
) -> None:
    sc = img.width() / pw_mm
    banner_h = img.height() - int(round(ph_mm * sc))
    cy = int(round(banner_h + y_mm * sc))
    px0 = int(round(x0_mm * sc))
    px1 = int(round(x1_mm * sc))
    assert px1 >= px0
    missing = [
        x
        for x in range(px0, px1 + 1)
        if not any(_is_blue_border_pixel(img.pixelColor(x, cy + dy)) for dy in (-1, 0, 1))
    ]
    assert not missing, f"{label}: horizontal highlight border has gap at x cols {missing[:8]}"


def _assert_halo_corners_closed(
    img: QImage,
    *,
    pw_mm: float,
    ph_mm: float,
    halo,
    label: str,
) -> None:
    sc = img.width() / pw_mm
    banner_h = img.height() - int(round(ph_mm * sc))
    for corner_name, cx_mm, cy_mm in (
        ("top-left", halo.left(), halo.top()),
        ("top-right", halo.right(), halo.top()),
        ("bottom-left", halo.left(), halo.bottom()),
        ("bottom-right", halo.right(), halo.bottom()),
    ):
        px = int(round(cx_mm * sc))
        py = int(round(banner_h + cy_mm * sc))
        closed = any(
            _is_blue_border_pixel(img.pixelColor(px + dx, py + dy))
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
        )
        assert closed, f"{label}: {corner_name} highlight corner is open"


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
    """On 02 U1 Focus View, M1's base tag is crisp and legible while M1's border stays continuous."""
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
    m1_comp = sheet.component("M1")
    m1_halo = _component_sheet_rect(sheet, session.catalog, m1_comp).adjusted(-1.8, -1.8, 1.8, 1.8)

    left_dark, right_dark, border_halo = _tag_legibility_stats(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        tag_at=m1_tag,
        text="M1",
        border_x_mm=m1_halo.left(),
    )
    assert left_dark >= 10, f"mode={mode.value}: 'M' ink too faint ({left_dark} dark px)"
    assert right_dark >= 6, f"mode={mode.value}: '1' ink too faint ({right_dark} dark px)"
    assert border_halo >= 6, (
        f"mode={mode.value}: '1' lacks glyph-following paper contrast against blue border "
        f"({border_halo} halo px)"
    )

    # Confirm M1's highlight rectangle stays continuous on both sides of the tag with closed corners.
    m1_tag_top = m1_tag[1] - float(m1_tag[3]) * 0.75
    _assert_vertical_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        x_mm=m1_halo.left(),
        y0_mm=214.0,
        y1_mm=m1_tag_top - 0.35,
        label=f"02 U1 mode={mode.value} M1 left border above tag",
    )
    _assert_vertical_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        x_mm=m1_halo.left(),
        y0_mm=m1_tag[1] + 0.38,
        y1_mm=221.2,
        label=f"02 U1 mode={mode.value} M1 left border directly below tag",
    )
    _assert_vertical_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        x_mm=m1_halo.left(),
        y0_mm=224.0,
        y1_mm=230.0,
        label=f"02 U1 mode={mode.value} M1 left border lower span",
    )
    _assert_halo_corners_closed(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        halo=m1_halo,
        label=f"02 U1 mode={mode.value} M1 halo",
    )


@pytest.mark.parametrize("mode", [FocusMode.FAULT_PATH, FocusMode.NORMAL])
def test_focus_view_03_k1_f1_base_tag_clears_highlight_borders(mode: FocusMode) -> None:
    """On 03 K1 power Focus View, F1's base tag is crisp while K1 and F1 borders/corners stay closed."""
    _qt_app()
    session = Session.open(EX_03)
    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind="component",
        target="K1",
        sheet_id="power",
        symptom="motor_wont_start",
        mode=mode,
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
    k1_halo = _component_sheet_rect(sheet, session.catalog, sheet.component("K1")).adjusted(-1.8, -1.8, 1.8, 1.8)
    f1_halo = _component_sheet_rect(sheet, session.catalog, sheet.component("F1")).adjusted(-1.8, -1.8, 1.8, 1.8)

    left_dark, right_dark, border_halo = _tag_legibility_stats(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        tag_at=f1_tag,
        text="F1",
        border_x_mm=f1_halo.left(),
    )
    assert left_dark >= 10, f"mode={mode.value}: 'F' ink too faint ({left_dark} dark px)"
    assert right_dark >= 8, f"mode={mode.value}: '1' ink too faint ({right_dark} dark px)"
    assert border_halo >= 6, (
        f"mode={mode.value}: '1' lacks glyph-following paper contrast against blue border "
        f"({border_halo} halo px)"
    )

    # Confirm K1 bottom border & bottom-left corner and F1 top-left corner & left border stay closed.
    _assert_horizontal_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        y_mm=k1_halo.bottom(),
        x0_mm=k1_halo.left(),
        x1_mm=k1_halo.left() + 10.0,
        label=f"03 K1 mode={mode.value} K1 bottom border",
    )
    f1_tag_top = f1_tag[1] - float(f1_tag[3]) * 0.75
    _assert_vertical_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        x_mm=f1_halo.left(),
        y0_mm=f1_halo.top(),
        y1_mm=f1_tag_top - 0.35,
        label=f"03 K1 mode={mode.value} F1 left border above tag",
    )
    _assert_vertical_border_continuous(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        x_mm=f1_halo.left(),
        y0_mm=f1_tag[1] + 0.45,
        y1_mm=f1_halo.bottom(),
        label=f"03 K1 mode={mode.value} F1 left border below tag",
    )
    _assert_halo_corners_closed(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        halo=k1_halo,
        label=f"03 K1 mode={mode.value} K1 halo",
    )
    _assert_halo_corners_closed(
        img,
        pw_mm=pw_mm,
        ph_mm=ph_mm,
        halo=f1_halo,
        label=f"03 K1 mode={mode.value} F1 halo",
    )
