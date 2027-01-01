"""Control power budget PDF: paginated loads, totals, warnings, and notes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from panelcad.core.power_budget import SupplyBudget
from panelcad.render.print_package import MARGIN_X, MARGIN_Y
from panelcad.render.qt_painter import QtPainter

PAGE_W = 215.9
PAGE_H = 279.4

_HEADER_ROW_H = 6.0
_LOAD_ROW_H = 6.2
_EMPTY_MSG_H = 8.0
_RULE_TOP_GAP = 4.0
_RULE_BOTTOM_GAP = 5.0
_NOTES_CONT_STEP = 4.2
_FOOTER_OFFSET = 4.0
_CONTENT_BOTTOM_OFFSET = 9.0

_COLUMNS = (
    ("Ref", 24.0),
    ("Sheet", 32.0),
    ("Kind", 22.0),
    ("Steady", 28.0),
    ("Inrush", 34.0),
    ("Source", 0.0),
)


@dataclass(frozen=True)
class PowerPageSpan:
    """One paginated page for a single supply budget."""

    row_start: int
    row_count: int
    include_summary: bool = False
    summary_start: int = 0
    summary_count: int = 0
    continued: bool = False


@dataclass(frozen=True)
class _HeaderLayout:
    title_lines: tuple[str, ...]
    supply_lines: tuple[str, ...]
    rating_lines: tuple[str, ...]
    method_lines: tuple[str, ...]
    bottom_y: float


@dataclass(frozen=True)
class _SummaryItem:
    kind: str  # "bar" or "text"
    text: str = ""
    size: float = 0.0
    advance: float = 0.0
    bottom_pad: float = 0.0


def power_spans(
    budget: SupplyBudget,
    width: float = PAGE_W,
    height: float = PAGE_H,
    *,
    title: str = "",
) -> list[PowerPageSpan]:
    """Return deterministic page spans for ``budget`` on a page of ``width`` × ``height`` mm."""

    _x0, _widths_list, text_width = _table_geometry(width)
    bottom_y = _content_bottom(height)
    first_header = _header_layout(budget, text_width, title, continued=False)
    cont_header = _header_layout(budget, text_width, title, continued=True)
    items = _summary_items(budget, text_width)
    total_items = len(items)
    n_loads = len(budget.loads)

    if n_loads == 0:
        summary_y = (
            first_header.bottom_y
            + _HEADER_ROW_H
            + _EMPTY_MSG_H
            + _RULE_TOP_GAP
            + _RULE_BOTTOM_GAP
        )
        if total_items == 0:
            return [
                PowerPageSpan(
                    row_start=0,
                    row_count=0,
                    include_summary=True,
                    summary_start=0,
                    summary_count=0,
                    continued=False,
                )
            ]
        take = _take_summary_items(items, 0, summary_y, bottom_y)
        if take >= total_items:
            return [
                PowerPageSpan(
                    row_start=0,
                    row_count=0,
                    include_summary=True,
                    summary_start=0,
                    summary_count=total_items,
                    continued=False,
                )
            ]
        if take == 0:
            spans = [
                PowerPageSpan(
                    row_start=0,
                    row_count=0,
                    include_summary=False,
                    continued=False,
                )
            ]
            spans.extend(_summary_only_spans(0, items, 0, cont_header.bottom_y, bottom_y))
            return spans
        spans = [
            PowerPageSpan(
                row_start=0,
                row_count=0,
                include_summary=True,
                summary_start=0,
                summary_count=take,
                continued=False,
            )
        ]
        spans.extend(_summary_only_spans(0, items, take, cont_header.bottom_y, bottom_y))
        return spans

    first_max_rows = _max_load_rows(first_header.bottom_y, bottom_y)
    first_with_sum = _max_rows_with_summary(first_header.bottom_y, items, bottom_y)
    cont_max_rows = _max_load_rows(cont_header.bottom_y, bottom_y)
    cont_with_sum = _max_rows_with_summary(cont_header.bottom_y, items, bottom_y)

    if n_loads <= first_with_sum:
        return [
            PowerPageSpan(
                row_start=0,
                row_count=n_loads,
                include_summary=True,
                summary_start=0,
                summary_count=total_items,
                continued=False,
            )
        ]

    spans: list[PowerPageSpan] = []
    pos = 0
    while pos < n_loads:
        continued = bool(spans)
        page_max = cont_max_rows if continued else first_max_rows
        page_with_sum = cont_with_sum if continued else first_with_sum
        remaining = n_loads - pos
        if remaining <= page_with_sum:
            spans.append(
                PowerPageSpan(
                    row_start=pos,
                    row_count=remaining,
                    include_summary=True,
                    summary_start=0,
                    summary_count=total_items,
                    continued=continued,
                )
            )
            pos = n_loads
            break
        if remaining <= page_max:
            if remaining > 1 and cont_with_sum >= 1:
                take = remaining - 1
                spans.append(
                    PowerPageSpan(
                        row_start=pos,
                        row_count=take,
                        include_summary=False,
                        continued=continued,
                    )
                )
                pos += take
                continue
            spans.append(
                PowerPageSpan(
                    row_start=pos,
                    row_count=remaining,
                    include_summary=False,
                    continued=continued,
                )
            )
            pos = n_loads
            spans.extend(_summary_only_spans(n_loads, items, 0, cont_header.bottom_y, bottom_y))
            break
        spans.append(
            PowerPageSpan(
                row_start=pos,
                row_count=page_max,
                include_summary=False,
                continued=continued,
            )
        )
        pos += page_max
    return spans


def write_power_budget_pdf(
    path: Path | str,
    budgets: list[SupplyBudget],
    *,
    title: str = "",
    width: float = PAGE_W,
    height: float = PAGE_H,
) -> Path:
    """Vector PDF. Paginated per control supply."""

    from PySide6.QtCore import QRectF

    from panelcad.render.page import PRINT_PAPER
    from panelcad.render.pdf import atomic_pdf_writer

    dest = Path(path)
    planned: list[tuple[SupplyBudget, PowerPageSpan]] = []
    for budget in list(budgets) or []:
        for span in power_spans(budget, width, height, title=title):
            planned.append((budget, span))
    total_pages = max(1, len(planned))
    with atomic_pdf_writer(
        dest,
        resolution=300,
        title=title or "Control power budget",
        width_mm=width,
        height_mm=height,
    ) as (writer, painter):
        if not planned:
            _blank(painter, title or "Control power budget", width=width, height=height)
        for index, (budget, span) in enumerate(planned):
            if index:
                writer.newPage()
            dpi_x = float(writer.logicalDpiX() or 72)
            dpi_y = float(writer.logicalDpiY() or 72)
            painter.resetTransform()
            painter.scale(dpi_x / 25.4, dpi_y / 25.4)
            painter.fillRect(QRectF(0, 0, width, height), PRINT_PAPER)
            paint_supply_page(
                QtPainter(painter, print_paper=True),
                budget,
                title=title,
                page_index=index,
                page_count=total_pages,
                width=width,
                height=height,
                span=span,
            )
    return dest


def paint_supply_page(
    qp: QtPainter,
    budget: SupplyBudget,
    *,
    title: str = "",
    page_index: int = 0,
    page_count: int = 1,
    width: float = PAGE_W,
    height: float = PAGE_H,
    row_start: int | None = None,
    row_count: int | None = None,
    span: PowerPageSpan | None = None,
    supply_page_index: int | None = None,
) -> None:
    x0, widths, text_width = _table_geometry(width)
    items = _summary_items(budget, text_width)
    active = _resolve_span(
        budget,
        width=width,
        height=height,
        title=title,
        items=items,
        row_start=row_start,
        row_count=row_count,
        span=span,
        supply_page_index=supply_page_index,
    )
    qp.rect(MARGIN_X, MARGIN_Y, width - 2 * MARGIN_X, height - 2 * MARGIN_Y)
    header = _header_layout(budget, text_width, title, continued=active.continued)
    y = _paint_header(qp, header, width, x0)

    window = budget.loads[active.row_start : active.row_start + active.row_count]
    show_table = bool(window) or (not budget.loads and not active.continued)
    if show_table:
        y = _header_row(qp, x0, y, widths)
        for load in window:
            y = _load_row(qp, x0, y, widths, load)
        if not budget.loads and not active.continued:
            qp.text(x0, y + 6.0, "No loads traced on this supply.", 2.4, align="start")
            y += _EMPTY_MSG_H

    if active.include_summary:
        if show_table:
            y += _RULE_TOP_GAP
        qp.line(x0, y, x0 + text_width, y)
        y += _RULE_BOTTOM_GAP
        if active.summary_start > 0:
            qp.text(x0, y, "Notes (continued)", 2.3, align="start")
            y += _NOTES_CONT_STEP
        summary_slice = items[active.summary_start : active.summary_start + active.summary_count]
        for item in summary_slice:
            if item.kind == "bar":
                y = _utilization_bar(qp, x0, y, min(90.0, text_width), budget)
            else:
                qp.text(x0, y, item.text, item.size, align="start")
                y += item.advance

    qp.text(width / 2.0, height - MARGIN_Y - _FOOTER_OFFSET, f"Page {page_index + 1} of {page_count}", 2.2)


def _resolve_span(
    budget: SupplyBudget,
    *,
    width: float,
    height: float,
    title: str,
    items: Sequence[_SummaryItem],
    row_start: int | None,
    row_count: int | None,
    span: PowerPageSpan | None,
    supply_page_index: int | None,
) -> PowerPageSpan:
    if span is not None:
        return span
    spans = power_spans(budget, width, height, title=title)
    if row_start is None and row_count is None and supply_page_index is None:
        return spans[0]
    if supply_page_index is not None and 0 <= supply_page_index < len(spans):
        candidate = spans[supply_page_index]
        if (row_start is None or candidate.row_start == row_start) and (
            row_count is None or candidate.row_count == row_count
        ):
            return candidate
    start = max(0, int(row_start or 0))
    if row_count is None:
        count = max(0, len(budget.loads) - start)
    else:
        count = max(0, int(row_count))
    for candidate in spans:
        if candidate.row_start == start and candidate.row_count == count:
            return candidate
    continued = start > 0
    is_end = (start + count) >= len(budget.loads)
    include_summary = is_end and (count > 0 or start >= len(budget.loads))
    summary_count = 0
    if include_summary and items:
        _x0, _widths_list, text_width = _table_geometry(width)
        header = _header_layout(budget, text_width, title, continued=continued)
        bottom_y = _content_bottom(height)
        if count > 0:
            summary_y = (
                header.bottom_y
                + _HEADER_ROW_H
                + count * _LOAD_ROW_H
                + _RULE_TOP_GAP
                + _RULE_BOTTOM_GAP
            )
        elif not budget.loads and not continued:
            summary_y = (
                header.bottom_y
                + _HEADER_ROW_H
                + _EMPTY_MSG_H
                + _RULE_TOP_GAP
                + _RULE_BOTTOM_GAP
            )
        else:
            summary_y = header.bottom_y + _RULE_BOTTOM_GAP
        summary_count = _take_summary_items(items, 0, summary_y, bottom_y)
    return PowerPageSpan(
        row_start=start,
        row_count=count,
        include_summary=include_summary,
        summary_start=0,
        summary_count=summary_count,
        continued=continued,
    )


def _table_geometry(width: float) -> tuple[float, list[float], float]:
    x0 = MARGIN_X + 4.0
    usable = max(60.0, width - 2 * MARGIN_X - 8.0)
    widths = _widths(usable)
    return x0, widths, sum(widths)


def _content_bottom(height: float) -> float:
    return height - MARGIN_Y - _CONTENT_BOTTOM_OFFSET


def _header_layout(
    budget: SupplyBudget,
    text_width: float,
    title: str,
    *,
    continued: bool,
) -> _HeaderLayout:
    wrap_w = max(20.0, text_width - 1.0)
    y = MARGIN_Y + 8.0
    y += 6.0  # "CONTROL POWER BUDGET"

    title_lines = tuple(_wrap_text(title, wrap_w, 2.6)) if title else ()
    if title_lines:
        y += (len(title_lines) - 1) * 4.1 + 5.0

    kind = "24 V DC supply" if budget.kind == "dc" else "AC control transformer"
    catalog = f"  {budget.catalog}" if budget.catalog else ""
    tag = f"{budget.ref} (continued)" if continued else budget.ref
    raw_supply = f"{tag}  {kind}{catalog}  sheet {budget.sheet}"
    supply_lines = tuple(_wrap_text(raw_supply, wrap_w, 2.8)) or (raw_supply,)
    y += (len(supply_lines) - 1) * 4.3 + 5.0

    raw_rating = _rating_line(budget)
    rating_lines = tuple(_wrap_text(raw_rating, wrap_w, 2.4)) or (raw_rating,)
    y += (len(rating_lines) - 1) * 3.9 + 4.5

    method_lines: tuple[str, ...] = ()
    if budget.kind == "ac" and budget.method_note:
        method_lines = tuple(_wrap_text(budget.method_note, wrap_w, 2.2))
        if method_lines:
            y += (len(method_lines) - 1) * 3.7 + 4.5

    y += 2.0
    return _HeaderLayout(
        title_lines=title_lines,
        supply_lines=supply_lines,
        rating_lines=rating_lines,
        method_lines=method_lines,
        bottom_y=y,
    )


def _paint_header(qp: QtPainter, layout: _HeaderLayout, width: float, x0: float) -> float:
    y = MARGIN_Y + 8.0
    qp.text(width / 2.0, y, "CONTROL POWER BUDGET", 4.2)
    y += 6.0
    for idx, line in enumerate(layout.title_lines):
        qp.text(width / 2.0, y, line, 2.6)
        y += 5.0 if idx == len(layout.title_lines) - 1 else 4.1
    for idx, line in enumerate(layout.supply_lines):
        qp.text(x0, y, line, 2.8, align="start")
        y += 5.0 if idx == len(layout.supply_lines) - 1 else 4.3
    for idx, line in enumerate(layout.rating_lines):
        qp.text(x0, y, line, 2.4, align="start")
        y += 4.5 if idx == len(layout.rating_lines) - 1 else 3.9
    for idx, line in enumerate(layout.method_lines):
        qp.text(x0, y, line, 2.2, align="start")
        y += 4.5 if idx == len(layout.method_lines) - 1 else 3.7
    y += 2.0
    return y


def _summary_items(budget: SupplyBudget, text_width: float) -> list[_SummaryItem]:
    from panelcad.core.power_budget import _loading

    wrap_w = max(20.0, text_width - 1.0)
    items: list[_SummaryItem] = []

    def add_wrapped(text: str, size: float, line_step: float, extra_after: float = 0.0) -> None:
        lines = _wrap_text(text, wrap_w, size)
        bottom_pad = max(0.8, size * 0.35)
        for idx, line in enumerate(lines):
            adv = line_step + (extra_after if idx == len(lines) - 1 else 0.0)
            items.append(
                _SummaryItem(
                    kind="text",
                    text=line,
                    size=size,
                    advance=adv,
                    bottom_pad=bottom_pad,
                )
            )

    add_wrapped(_totals_line(budget), 2.5, 4.0, extra_after=1.0)
    if _loading(budget) is not None:
        items.append(_SummaryItem(kind="bar", advance=6.6, bottom_pad=4.2))
    margin_pct = int(round(budget.margin * 100))
    state = "within" if budget.ok_margin else "OVER"
    add_wrapped(f"Steady load is {state} the {margin_pct}% margin.", 2.4, 3.9, extra_after=0.6)
    if budget.kind == "ac":
        if budget.inrush_limit_va is not None:
            flag = "within" if budget.ok_inrush else "OVER"
            add_wrapped(
                (
                    f"Simultaneous inrush {_num(budget.inrush_va)} VA is {flag} "
                    f"the chart limit {_num(budget.inrush_limit_va)} VA."
                ),
                2.3,
                3.8,
                extra_after=0.7,
            )
        elif budget.method_missing:
            add_wrapped(
                "No published inrush method for this transformer. Nameplate VA is not an inrush rating.",
                2.3,
                3.8,
                extra_after=0.7,
            )
    if budget.protection:
        for row in budget.protection:
            message = str(row.get("message") or "")
            if message.strip():
                add_wrapped(message, 2.2, 3.7)
    elif budget.protection_note:
        add_wrapped(budget.protection_note, 2.2, 3.7)
    if budget.boost_note:
        add_wrapped(budget.boost_note, 2.2, 3.7, extra_after=0.5)
    if budget.suggestion:
        suggestion_text = _suggestion_line(budget)
        if suggestion_text:
            add_wrapped(suggestion_text, 2.4, 3.9, extra_after=0.6)
    estimates = [load.ref for load in budget.loads if load.estimate]
    if estimates:
        add_wrapped(
            "Estimate (not a manufacturer rating): " + ", ".join(estimates),
            2.2,
            3.7,
        )
    return items


def _take_summary_items(
    items: Sequence[_SummaryItem],
    start: int,
    start_y: float,
    bottom_y: float,
) -> int:
    y = start_y
    count = 0
    for item in items[start:]:
        if y + item.bottom_pad > bottom_y + 1e-6:
            break
        y += item.advance
        count += 1
    return count


def _max_load_rows(header_y: float, bottom_y: float) -> int:
    rows_y = header_y + _HEADER_ROW_H
    available = max(0.0, bottom_y - rows_y)
    return max(1, int((available + 1e-6) // _LOAD_ROW_H))


def _max_rows_with_summary(
    header_y: float,
    items: Sequence[_SummaryItem],
    bottom_y: float,
) -> int:
    max_rows = _max_load_rows(header_y, bottom_y)
    total_items = len(items)
    for count in range(max_rows, 0, -1):
        table_bottom = header_y + _HEADER_ROW_H + count * _LOAD_ROW_H
        summary_y = table_bottom + _RULE_TOP_GAP + _RULE_BOTTOM_GAP
        if _take_summary_items(items, 0, summary_y, bottom_y) == total_items:
            return count
    return 0


def _summary_only_spans(
    n_loads: int,
    items: Sequence[_SummaryItem],
    start_idx: int,
    cont_header_y: float,
    bottom_y: float,
) -> list[PowerPageSpan]:
    total = len(items)
    if start_idx >= total:
        return []
    spans: list[PowerPageSpan] = []
    idx = start_idx
    while idx < total:
        item_start_y = cont_header_y + _RULE_BOTTOM_GAP
        if idx > 0:
            item_start_y += _NOTES_CONT_STEP
        take = _take_summary_items(items, idx, item_start_y, bottom_y)
        if take == 0:
            take = 1
        spans.append(
            PowerPageSpan(
                row_start=n_loads,
                row_count=0,
                include_summary=True,
                summary_start=idx,
                summary_count=take,
                continued=True,
            )
        )
        idx += take
    return spans


def _wrap_text(text: str, max_width_mm: float, size_mm: float) -> list[str]:
    from panelcad.render.qt_painter import text_advance_mm

    budget = max(10.0, float(max_width_mm))

    def width_of(chunk: str) -> float:
        return text_advance_mm(chunk, size_mm, bold=False)

    def split_token(word: str) -> list[str]:
        if width_of(word) <= budget:
            return [word]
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
    for raw in str(text or "").splitlines():
        if not raw.strip():
            continue
        if width_of(raw) <= budget:
            lines.append(raw)
            continue
        words = raw.split()
        current = ""
        for word in words:
            for piece in split_token(word):
                trial = f"{current} {piece}" if current else piece
                if width_of(trial) <= budget:
                    current = trial
                else:
                    if current:
                        lines.append(current)
                    current = piece
        if current:
            lines.append(current)
    return lines


def _blank(painter: Any, title: str, *, width: float = PAGE_W, height: float = PAGE_H) -> None:
    from PySide6.QtCore import QRectF

    from panelcad.render.page import PRINT_PAPER
    from panelcad.render.qt_painter import QtPainter

    dpi_x = 300.0
    dpi_y = 300.0
    painter.scale(dpi_x / 25.4, dpi_y / 25.4)
    painter.fillRect(QRectF(0, 0, width, height), PRINT_PAPER)
    qp = QtPainter(painter, print_paper=True)
    qp.text(width / 2.0, 40.0, title, 4.0)
    qp.text(width / 2.0, 50.0, "No control supply on this drawing.", 2.6)


def _rating_line(budget: SupplyBudget) -> str:
    bits = [f"{_num(budget.voltage)} V"]
    if budget.rating_w is not None:
        bits.append(f"{_num(budget.rating_w)} W")
    if budget.rating_a is not None:
        bits.append(f"{_num(budget.rating_a)} A")
    if budget.rating_va is not None:
        bits.append(f"{_num(budget.rating_va)} VA")
    limit = budget.limit_w if budget.kind == "dc" else budget.limit_va
    unit = "W" if budget.kind == "dc" else "VA"
    if limit is not None:
        bits.append(f"steady limit {_num(limit)} {unit} at {int(round(budget.margin * 100))}%")
    return "Rating  " + "   ".join(bits)


def _totals_line(budget: SupplyBudget) -> str:
    from panelcad.core.power_budget import utilization_text

    text = utilization_text(budget)
    loads = f"{len(budget.loads)} load" if len(budget.loads) == 1 else f"{len(budget.loads)} loads"
    if budget.kind == "dc":
        amps = f"   {_num(budget.steady_a)} A"
        return f"{text}{amps}   {loads}" if text else f"Total  {_num(budget.steady_w)} W{amps}   {loads}"
    sealed = f"{_num(budget.steady_va)} VA sealed"
    if text:
        return f"{text}   {sealed}   {loads}"
    return f"Total  {sealed}   {_num(budget.steady_w)} W   {loads}"


def _utilization_bar(qp: QtPainter, x: float, y: float, width: float, budget: SupplyBudget) -> float:
    from panelcad.core.power_budget import _loading

    fraction = _loading(budget)
    if fraction is None:
        return y
    track_h = 3.4
    qp.set_stroke("#222222", 0.25)
    qp.set_fill("#e6e6e6")
    qp.rect(x, y, width, track_h)
    used = max(0.0, min(1.0, float(fraction)))
    fill = "#8b1a1a" if float(fraction) > budget.margin + 1e-9 else "#1a1a1a"
    qp.set_fill(fill)
    qp.rect(x, y, max(0.4, used * width), track_h)
    tick = max(0.0, min(1.0, budget.margin)) * width
    qp.set_fill(None)
    qp.set_stroke("#1a1a1a", 0.45)
    qp.line(x + tick, y - 0.8, x + tick, y + track_h + 0.8)
    qp.set_stroke("#111111", 0.35)
    qp.set_fill(None)
    return y + track_h + 3.2


def _suggestion_line(budget: SupplyBudget) -> str:
    suggestion = budget.suggestion or {}
    catalog = str(suggestion.get("catalog") or "").strip()
    maker = str(suggestion.get("manufacturer") or "").strip()
    if catalog:
        return f"Next size up: {maker} {catalog}".strip()
    return str(suggestion.get("reason") or "")


def _widths(usable: float) -> list[float]:
    fixed = sum(width for _label, width in _COLUMNS if width)
    flex = usable - fixed
    if flex >= 24.0:
        return [flex if width == 0.0 else width for _label, width in _COLUMNS]
    raw = [24.0 if width == 0.0 else width for _label, width in _COLUMNS]
    scale = usable / sum(raw)
    return [width * scale for width in raw]


def _header_row(qp: QtPainter, x: float, y: float, widths: list[float]) -> float:
    cursor = x
    for (label, _width), width in zip(_COLUMNS, widths, strict=True):
        qp.rect(cursor, y, width, _HEADER_ROW_H)
        qp.text(cursor + 1.2, y + 4.0, label, 2.1, align="start")
        cursor += width
    return y + _HEADER_ROW_H


def _load_row(qp: QtPainter, x: float, y: float, widths: list[float], load: Any) -> float:
    if load.kind in {"coil", "relay"} and load.steady_va and load.estimate is False:
        steady = f"{_num(load.steady_va)} VA"
    else:
        steady = f"{_num(load.steady_w)} W"
    if load.inrush_published and load.inrush_va:
        inrush = f"{_num(load.inrush_va)} VA"
    else:
        inrush = load.inrush_note or "not published"
    source = "estimate" if load.estimate else (load.catalog or "catalog")
    values = [load.ref, load.sheet, load.kind, steady, inrush, source]
    cursor = x
    for value, width in zip(values, widths, strict=True):
        qp.rect(cursor, y, width, _LOAD_ROW_H)
        qp.text(cursor + 1.2, y + 4.1, str(value), 2.05, align="start")
        cursor += width
    return y + _LOAD_ROW_H


def _num(value: Any) -> str:
    if value is None or value == "":
        return "—"
    number = float(value)
    if abs(number) >= 100:
        return f"{number:.0f}"
    if abs(number) >= 10:
        return f"{number:.1f}"
    return f"{number:.3f}".rstrip("0").rstrip(".")
