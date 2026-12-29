"""Enclosure thermal report page. Letter PDF, and the print-package section.

The painter reads a report from ``compute_heat_load``. It does not resize
the enclosure.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from panelcad.core.models import Project
from panelcad.version import __version__


@dataclass(frozen=True)
class _ThermalLayout:
    header_h: float
    row_h: float
    line_h: float
    row_pad: float
    text_size: float
    table_measured: bool
    assume_gap: float
    assume_title_size: float
    assume_title_dy: float
    assume_title_step: float
    assume_size: float
    assume_step: float
    assume_measured: bool
    assume_cols: int = 1
    assume_col_gap: float = 6.0


def _metrics():
    from panelcad.render.print_package import (
        LINE_H,
        MARGIN_X,
        MARGIN_Y,
        ROW_H,
        ROW_PAD,
        TITLE_H,
        wrap_lines,
        wrapped_row_height,
    )

    return {
        "LINE_H": LINE_H,
        "MARGIN_X": MARGIN_X,
        "MARGIN_Y": MARGIN_Y,
        "ROW_H": ROW_H,
        "ROW_PAD": ROW_PAD,
        "TITLE_H": TITLE_H,
        "wrap_lines": wrap_lines,
        "wrapped_row_height": wrapped_row_height,
    }


TEXT_SIZE = 2.15


def _standard_layout() -> _ThermalLayout:
    m = _metrics()
    return _ThermalLayout(
        header_h=m["ROW_H"],
        row_h=m["ROW_H"],
        line_h=m["LINE_H"],
        row_pad=m["ROW_PAD"],
        text_size=TEXT_SIZE,
        table_measured=False,
        assume_gap=3.0,
        assume_title_size=2.8,
        assume_title_dy=4.0,
        assume_title_step=7.0,
        assume_size=2.25,
        assume_step=3.35,
        assume_measured=False,
        assume_cols=1,
    )


def _one_page_layouts() -> tuple[_ThermalLayout, ...]:
    std = _standard_layout()
    compact_assumptions = _ThermalLayout(
        header_h=std.header_h,
        row_h=std.row_h,
        line_h=std.line_h,
        row_pad=std.row_pad,
        text_size=std.text_size,
        table_measured=False,
        assume_gap=2.5,
        assume_title_size=2.6,
        assume_title_dy=3.6,
        assume_title_step=6.6,
        assume_size=1.95,
        assume_step=2.75,
        assume_measured=True,
        assume_cols=1,
    )
    compact_one_page = _ThermalLayout(
        header_h=5.4,
        row_h=5.2,
        line_h=3.0,
        row_pad=1.8,
        text_size=2.0,
        table_measured=True,
        assume_gap=2.2,
        assume_title_size=2.5,
        assume_title_dy=3.5,
        assume_title_step=6.4,
        assume_size=1.90,
        assume_step=2.65,
        assume_measured=True,
        assume_cols=1,
    )
    compact_two_col = _ThermalLayout(
        header_h=5.2,
        row_h=5.0,
        line_h=2.9,
        row_pad=1.6,
        text_size=1.95,
        table_measured=True,
        assume_gap=2.0,
        assume_title_size=2.4,
        assume_title_dy=3.3,
        assume_title_step=6.0,
        assume_size=1.85,
        assume_step=2.55,
        assume_measured=True,
        assume_cols=2,
        assume_col_gap=6.0,
    )
    return (std, compact_assumptions, compact_one_page, compact_two_col)


def _wrap_measured_text(text: str, max_width_mm: float, size_mm: float) -> list[str]:
    """Word-wrap using actual regular-font advance so measurement and painting agree."""

    from panelcad.render.qt_painter import text_advance_mm

    raw = " ".join(str(text or "").split())
    if not raw:
        return [""]
    budget = max(4.0, float(max_width_mm))

    def width_of(token: str) -> float:
        return text_advance_mm(token, size_mm, bold=False)

    def split_token(word: str) -> list[str]:
        parts: list[str] = []
        while word and width_of(word) > budget:
            lo, hi, best = 1, len(word), 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if width_of(word[:mid]) <= budget:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            parts.append(word[:best])
            word = word[best:]
        if word:
            parts.append(word)
        return parts or [""]

    lines: list[str] = []
    current = ""
    for word in raw.split():
        for piece in split_token(word):
            trial = f"{current} {piece}".strip() if current else piece
            if width_of(trial) <= budget:
                current = trial
                continue
            if current:
                lines.append(current)
            current = piece
    if current:
        lines.append(current)
    return lines or [""]


def _wrap_cell(text: str, col_w: float, layout: _ThermalLayout) -> list[str]:
    if layout.table_measured:
        return _wrap_measured_text(text, max(4.0, col_w - 2.8), layout.text_size)
    return _metrics()["wrap_lines"](text, col_w, layout.text_size)


def _cell_row_height(values: Sequence[str], widths: Sequence[float], layout: _ThermalLayout) -> float:
    if not layout.table_measured:
        m = _metrics()
        if (
            layout.row_h == m["ROW_H"]
            and layout.line_h == m["LINE_H"]
            and layout.row_pad == m["ROW_PAD"]
        ):
            return m["wrapped_row_height"](values, widths, layout.text_size)
    n = max(len(_wrap_cell(str(val or ""), w, layout)) for val, w in zip(values, widths, strict=True))
    return max(layout.row_h, n * layout.line_h + layout.row_pad)


def _content_top() -> float:
    m = _metrics()
    return m["MARGIN_Y"] + m["TITLE_H"] + 4.0


def _content_bottom(page_h: float) -> float:
    m = _metrics()
    return page_h - m["MARGIN_Y"] - 8.0


def _widths(page_w: float) -> list[float]:
    m = _metrics()
    usable = page_w - 2 * m["MARGIN_X"]
    fixed = [14.0, 30.0, 14.0, 20.0, 16.0, 18.0]
    flex = max(28.0, usable - sum(fixed))
    return [14.0, flex, 30.0, 14.0, 20.0, 16.0, 18.0]


def _headers() -> list[str]:
    return ["REF", "DESCRIPTION", "CATALOG", "W", "BASIS", "MAX °C", "MARGIN"]


def _cell_note(row: dict[str, Any]) -> str:
    limit = row.get("max_ambient_c")
    if limit is None:
        return ""
    if row.get("max_ambient_basis") == "published":
        return f"{float(limit):g}"
    return f"{float(limit):g} user"


def _margin_text(row: dict[str, Any]) -> str:
    from panelcad.core.thermal import format_margin

    margin = row.get("margin_k")
    if margin is None:
        return ""
    return format_margin(float(margin))


def _row_colors(row: dict[str, Any]) -> list[str | None]:
    colors: list[str | None] = [None, None, None, None, None, None, None]
    margin = row.get("margin_k")
    if margin is not None and float(margin) < 0:
        colors[6] = "#9b1c1c"
    return colors


def _row_values(row: dict[str, Any]) -> list[str]:
    return [
        str(row.get("ref") or ""),
        str(row.get("description") or ""),
        str(row.get("catalog") or ""),
        f"{float(row.get('watts') or 0):.2f}",
        str(row.get("source_label") or ""),
        _cell_note(row),
        _margin_text(row),
    ]


def _row_heights(
    report: dict[str, Any],
    page_w: float,
    layout: _ThermalLayout | None = None,
) -> list[float]:
    active = _standard_layout() if layout is None else layout
    widths = _widths(page_w)
    heights: list[float] = []
    for row in report.get("devices") or []:
        heights.append(_cell_row_height(_row_values(row), widths, active))
    return heights


def _box_line(report: dict[str, Any]) -> str:
    enc = report.get("enclosure") or {}
    if not enc:
        return "Enclosure not sized, heat not checked. No enclosure size is set; a page outline is not used."
    rating = enc.get("nema") or "—"
    rating_text = rating if str(rating).startswith("IP") else f"NEMA {rating}"
    return (
        f"{float(enc.get('width_mm') or 0):g} × {float(enc.get('height_mm') or 0):g} × "
        f"{float(enc.get('depth_mm') or 0):g} mm"
        f"    {enc.get('material_label') or enc.get('material') or ''}"
        f"    mount {enc.get('mount') or ''}"
        f"    {rating_text}"
    )


def _summary_columns(report: dict[str, Any]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    left = [
        ("Total", _fmt(report.get("watts_total"), " W")),
        ("Published", _fmt(report.get("watts_published"), " W")),
        ("Estimated", _fmt(report.get("watts_estimate"), " W")),
        ("Area", _fmt(report.get("surface_m2"), " m²", 3)),
        ("k", _fmt(report.get("k_w_m2k"), " W/m²K", 1)),
    ]
    right = [
        ("Ambient", _fmt(report.get("ambient_c"), " °C", 1)),
        ("Max internal", _fmt(report.get("max_internal_c"), " °C", 1)),
        ("Rise", _fmt(report.get("rise_k"), " K", 1)),
        ("Uncontrolled", _fmt(report.get("internal_c"), " °C", 1)),
        ("Design", _fmt(report.get("design_c"), " °C", 1)),
    ]
    return left, right


_PAIR_H = 4.3
_REC_SIZE = 2.55
_REC_STEP = 4.4


def _summary_height(report: dict[str, Any], page_w: float) -> float:
    m = _metrics()
    width = page_w - 2 * m["MARGIN_X"]
    wrap = m["wrap_lines"]
    height = 2.0
    height += max(1, len(wrap(_box_line(report), width, 2.4))) * 4.2 + 1.2
    height += 5 * _PAIR_H + 1.6
    rec = str((report.get("recommendation") or {}).get("summary") or "")
    height += max(1, len(wrap(rec, width, _REC_SIZE, bold=True))) * _REC_STEP + 1.0
    findings = list(report.get("findings") or [])[:4]
    if findings:
        height += 4.4
        for item in findings:
            height += max(1, len(wrap(str(item.get("message") or ""), width, 2.2))) * 3.6
    return height + 2.0


def _assumption_columns(
    report: dict[str, Any],
    page_w: float,
    layout: _ThermalLayout | None = None,
) -> list[list[str]]:
    active = _standard_layout() if layout is None else layout
    m = _metrics()
    width = page_w - 2 * m["MARGIN_X"]
    col_w = width if active.assume_cols <= 1 else (width - active.assume_col_gap) / 2.0
    paragraphs: list[list[str]] = []
    for line in report.get("assumptions") or []:
        if active.assume_measured:
            wrapped = _wrap_measured_text(str(line), max(12.0, col_w - 1.5), active.assume_size)
        else:
            wrapped = m["wrap_lines"](str(line), col_w, active.assume_size)
        paragraphs.append(wrapped or [""])
    flat = [item for para in paragraphs for item in para]
    if active.assume_cols <= 1 or len(flat) <= 1:
        return [flat]
    total = len(flat)
    mid = (total + 1) // 2
    best_cut: int | None = None
    best_height = mid + 2
    running = 0
    for para in paragraphs[:-1]:
        running += len(para)
        col_h = max(running, total - running)
        if col_h <= mid + 1 and col_h < best_height:
            best_height = col_h
            best_cut = running
    cut = mid if best_cut is None else best_cut
    return [flat[:cut], flat[cut:]]


def _assumption_height(
    report: dict[str, Any],
    page_w: float,
    layout: _ThermalLayout | None = None,
) -> float:
    active = _standard_layout() if layout is None else layout
    cols = _assumption_columns(report, page_w, active)
    max_lines = max((len(col) for col in cols), default=0)
    pad = 0.0 if not active.assume_measured else 1.0
    return active.assume_gap + active.assume_title_step + max_lines * active.assume_step + pad


def _plan_thermal_layout(
    report: dict[str, Any],
    page_w: float,
    page_h: float,
) -> tuple[_ThermalLayout, list[tuple[int, int]], _ThermalLayout]:
    """Choose layout tier and (start, count) row windows with guaranteed assumptions room."""

    devices = list(report.get("devices") or [])
    n = len(devices)
    top = _content_top()
    bottom = _content_bottom(page_h)
    usable = max(0.0, bottom - top)
    summary_h = _summary_height(report, page_w)
    candidates = _one_page_layouts()

    for layout in candidates:
        assume = _assumption_height(report, page_w, layout)
        if n == 0:
            if summary_h + layout.header_h + 8.0 + assume <= usable + 1e-6:
                return layout, [(0, 0)], layout
            continue
        heights = _row_heights(report, page_w, layout)
        one_budget = usable - summary_h - layout.header_h - assume
        if sum(heights) <= one_budget + 1e-6:
            return layout, [(0, n)], layout

    if n == 0:
        fallback = candidates[-1]
        return fallback, [(0, 0)], fallback

    layout = candidates[0]
    assume_layout = candidates[0]
    assume = _assumption_height(report, page_w, assume_layout)
    if assume > usable + 1e-6:
        for cand in candidates[1:]:
            cand_h = _assumption_height(report, page_w, cand)
            assume_layout = cand
            assume = cand_h
            if cand_h <= usable + 1e-6:
                break

    heights = _row_heights(report, page_w, layout)
    first_budget = usable - summary_h - layout.header_h
    full_budget = usable - layout.header_h
    last_budget = full_budget - assume

    def take_fitting(start: int, budget: float) -> int:
        used = 0.0
        index = start
        while index < n and used + heights[index] <= budget + 1e-6:
            used += heights[index]
            index += 1
        if index == start and start < n:
            index = start + 1
        return index

    pages: list[tuple[int, int]] = []
    end = take_fitting(0, first_budget)
    if end >= n:
        if n > 1 and heights[n - 1] <= last_budget + 1e-6:
            end = n - 1
            pages.append((0, end))
        else:
            pages.append((0, n))
            pages.append((n, n))
            return layout, [(start, stop - start) for start, stop in pages], assume_layout
    else:
        pages.append((0, end))

    while end < n:
        remaining = sum(heights[end:])
        if remaining <= last_budget + 1e-6:
            pages.append((end, n))
            break
        nxt = take_fitting(end, full_budget)
        if nxt >= n:
            if n - end > 1 and heights[n - 1] <= last_budget + 1e-6:
                nxt = take_fitting(end, last_budget)
                if nxt >= n:
                    nxt = n - 1
                pages.append((end, nxt))
                end = nxt
                continue
            pages.append((end, n))
            pages.append((n, n))
            break
        pages.append((end, nxt))
        end = nxt
    return layout, [(start, stop - start) for start, stop in pages], assume_layout


def thermal_spans(report: dict[str, Any], page_w: float, page_h: float) -> list[tuple[int, int]]:
    """(start, count) row windows. The last window keeps room for assumptions."""

    _layout, spans, _assume_layout = _plan_thermal_layout(report, page_w, page_h)
    return spans


def _fmt(value: Any, suffix: str = "", digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}f}{suffix}"


def _paint_thermal_row(
    qp,
    x: float,
    y: float,
    widths: list[float],
    h: float,
    values: Sequence[str],
    *,
    header: bool,
    layout: _ThermalLayout,
    colors: Sequence[str | None] | None = None,
) -> None:
    from panelcad.render.print_package import CELL, HEADER, _outline, _row_cells

    if layout == _standard_layout():
        _row_cells(qp, x, y, widths, h, values, header=header, colors=colors)
        return
    cx = x
    size = 1.85 if header else layout.text_size
    for index, (w, val) in enumerate(zip(widths, values, strict=True)):
        _outline(qp, cx, y, w, h, HEADER if header else CELL)
        color = None if not colors or index >= len(colors) else colors[index]
        if header:
            qp.text(cx + 1.4, y + h / 2.0 + 0.75, str(val or ""), size, align="start", color=color)
        else:
            lines = _wrap_cell(str(val or ""), w, layout)
            if len(lines) == 1:
                qp.text(
                    cx + 1.4,
                    y + h / 2.0 + size * 0.35,
                    lines[0],
                    size,
                    align="start",
                    color=color,
                )
            else:
                ty = y + layout.line_h + layout.row_pad * 0.15
                for line in lines:
                    qp.text(cx + 1.4, ty, line, size, align="start", color=color)
                    ty += layout.line_h
        cx += w


def paint_thermal_page(
    qp,
    project: Project,
    report: dict[str, Any],
    *,
    page_w: float,
    page_h: float,
    page_index: int,
    page_count: int,
    row_start: int,
    row_count: int,
) -> None:
    """Draw one thermal page. ``qp`` is a ``QtPainter`` in millimetres."""

    from panelcad.render.print_package import (
        PackagePage,
        _footer,
        _frame,
        _header,
        _resolved_widths,
    )

    page = PackagePage("thermal", "Enclosure Thermal", page_w, page_h, report="thermal")
    _frame(qp, page_w, page_h)
    y = _header(qp, "ENCLOSURE THERMAL", project, page, page_index, page_count)
    devices = list(report.get("devices") or [])
    layout, spans, assume_layout = _plan_thermal_layout(report, page_w, page_h)
    if (row_start, row_count) in spans:
        last = (row_start, row_count) == spans[-1]
    else:
        last = row_start + row_count >= len(devices)
    if row_start == 0:
        y = _paint_summary(qp, report, y, page_w)
    widths = _resolved_widths(_widths(page_w), page_w)
    x = _metrics()["MARGIN_X"]
    window = devices[row_start : row_start + row_count]
    has_table = bool(window) or row_start == 0
    if has_table:
        _paint_thermal_row(qp, x, y, widths, layout.header_h, _headers(), header=True, layout=layout)
        y += layout.header_h
        if not window and row_start == 0:
            qp.text(x, y + 6.0, "No in-cabinet watt loss.", 2.4, align="start")
            y += 8.0
        for row in window:
            values = _row_values(row)
            height = _cell_row_height(values, widths, layout)
            _paint_thermal_row(
                qp,
                x,
                y,
                widths,
                height,
                values,
                header=False,
                layout=layout,
                colors=_row_colors(row),
            )
            y += height
    if last:
        if has_table:
            y += assume_layout.assume_gap
        qp.text(
            x,
            y + assume_layout.assume_title_dy,
            "Assumptions",
            assume_layout.assume_title_size,
            align="start",
        )
        col_top = y + assume_layout.assume_title_step
        width = page_w - 2 * _metrics()["MARGIN_X"]
        cols = _assumption_columns(report, page_w, assume_layout)
        col_w = (
            width
            if assume_layout.assume_cols <= 1
            else (width - assume_layout.assume_col_gap) / 2.0
        )
        limit_y = _content_bottom(page_h) - 0.5
        for col_idx, col_lines in enumerate(cols):
            cx = x + col_idx * (col_w + assume_layout.assume_col_gap)
            cy = col_top
            for wrapped in col_lines:
                if cy > limit_y:
                    break
                qp.text(cx, cy, wrapped, assume_layout.assume_size, align="start")
                cy += assume_layout.assume_step
    _footer(qp, project, page, page_index, page_count)


def _paint_summary(qp, report: dict[str, Any], y: float, page_w: float) -> float:
    from panelcad.render.print_package import wrap_lines

    m = _metrics()
    x = m["MARGIN_X"]
    width = page_w - 2 * m["MARGIN_X"]
    for wrapped in wrap_lines(_box_line(report), width, 2.4):
        qp.text(x, y + 3.2, wrapped, 2.4, align="start")
        y += 4.2
    y += 1.2
    left, right = _summary_columns(report)
    col_w = width / 2.0
    label_w = 28.0
    top = y
    for index, (label, value) in enumerate(left):
        yy = top + index * _PAIR_H
        qp.text(x, yy + 3.2, label, 2.35, align="start")
        qp.text(x + label_w, yy + 3.2, value, 2.35, align="start")
    for index, (label, value) in enumerate(right):
        yy = top + index * _PAIR_H
        qp.text(x + col_w, yy + 3.2, label, 2.35, align="start")
        qp.text(x + col_w + label_w, yy + 3.2, value, 2.35, align="start")
    y = top + max(len(left), len(right)) * _PAIR_H + 1.6
    rec = str((report.get("recommendation") or {}).get("summary") or "")
    for wrapped in wrap_lines(rec, width, _REC_SIZE, bold=True):
        qp.text(x, y + 3.4, wrapped, _REC_SIZE, align="start", bold=True)
        y += _REC_STEP
    y += 1.0
    findings = report.get("findings") or []
    if findings:
        qp.text(x, y + 3.2, f"Design checks: {len(findings)}", 2.45, align="start")
        y += 4.4
        for item in findings[:4]:
            for wrapped in wrap_lines(str(item.get("message") or ""), width, 2.2):
                qp.text(x, y + 3.0, wrapped, 2.2, align="start")
                y += 3.6
    return y + 2.0


def write_thermal_pdf(session: Any, path: Path | str, report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Standalone letter PDF of the thermal report."""

    from panelcad.core.thermal import compute_heat_load
    from panelcad.render.pdf import atomic_pdf_writer
    from panelcad.render.print_package import PAPER_SIZES_MM
    from panelcad.render.qt_painter import QtPainter

    if report is None:
        report = compute_heat_load(session.project, session.catalog, getattr(session, "parts", None))
    page_w, page_h = PAPER_SIZES_MM["letter"]
    spans = thermal_spans(report, page_w, page_h)
    dest = Path(path)
    with atomic_pdf_writer(
        dest,
        resolution=300,
        title=f"{session.project.name or 'PanelCAD'} enclosure thermal",
        creator=f"PanelCAD {__version__}",
        width_mm=page_w,
        height_mm=page_h,
    ) as (writer, painter):
        for index, (start, count) in enumerate(spans):
            if index:
                writer.newPage()
            dpi_x = float(writer.logicalDpiX() or 72)
            dpi_y = float(writer.logicalDpiY() or 72)
            painter.resetTransform()
            painter.scale(dpi_x / 25.4, dpi_y / 25.4)
            from PySide6.QtCore import QRectF

            from panelcad.render.page import PRINT_PAPER

            painter.fillRect(QRectF(0, 0, page_w, page_h), PRINT_PAPER)
            qp = QtPainter(painter, print_paper=True)
            paint_thermal_page(
                qp,
                session.project,
                report,
                page_w=page_w,
                page_h=page_h,
                page_index=index,
                page_count=len(spans),
                row_start=start,
                row_count=count,
            )
    out = dict(report)
    out["path"] = str(dest)
    out["pages"] = len(spans)
    return out
