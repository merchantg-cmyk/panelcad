"""Headless altered-reality Focus View PNG renderer.

Supports both CAD sheets (schematic, panel_layout, door_layout, io) and
registered physical panel photos (via ``panelcad.camera_check``). Renders a
crisp dimmed/isolated background, high-contrast traced devices and wire paths,
terminal landing rings, non-overlapping callout labels, and a dark-slate Fault
Diagnosis Banner showing normal logic, likely fault cause, and first meter test
point.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)

from panelcad.core.focus_view import (
    FOCUS_MODE_SPECS,
    UNKNOWN_TEXT,
    FocusMode,
    build_focus_plan,
    expand_device_tags,
    normalize_focus_mode,
)
from panelcad.core.ink import device_ref_layout, symbol_ink_box, text_box
from panelcad.core.layout import backplate_sheet_bounds, footprint_size, is_layout_sheet
from panelcad.core.models import Project, Sheet
from panelcad.core.panel_wiring import route_panel_wires
from panelcad.core.pin_geometry import pin_world, resolve_pin
from panelcad.library.catalog import Catalog
from panelcad.library.panel import display_footprint_size
from panelcad.qt_app import ensure_qt_app
from panelcad.render.contents import draw_sheet_body
from panelcad.render.layout import draw_panel_device
from panelcad.render.painter import draw_device
from panelcad.render.qt_painter import QtPainter, _font_family
from panelcad.render.titleblock import (
    draw_sheet_chrome,
    draw_sheet_frame,
    draw_title_block_only,
    title_block_rect,
    working_rect,
)
from panelcad.render.wiring import route_sheet_wires

_BANNER_BG = QColor("#0f172a")
_BANNER_BORDER = QColor("#334155")
_TEXT_PRIMARY = QColor("#f8fafc")
_TEXT_SECONDARY = QColor("#cbd5e1")
_COLOR_FOCUS = QColor("#0284c7")
_COLOR_FAULT = QColor("#dc2626")
_COLOR_NORMAL = QColor("#2563eb")
_TOKEN_BREAK_CHARS = frozenset("/-_,;:.)]}")


@dataclass(frozen=True)
class BannerLineLayout:
    """Single wrapped line positioned inside the Focus View diagnosis banner."""

    entry: str
    text: str
    rect: QRectF
    baseline_y: float
    font: QFont
    color: QColor


@dataclass(frozen=True)
class DiagnosisBannerLayout:
    """Complete non-overlapping geometry for the Focus View diagnosis banner."""

    width_px: int
    banner_h: int
    badge_rect: QRectF
    badge_font: QFont
    badge_color: QColor
    badge_text: str
    text_x: float
    max_text_width: float
    entries: dict[str, str]
    lines: tuple[BannerLineLayout, ...]


def _atomic_save_png(image: QImage, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".png", dir=str(out_path.parent))
    os.close(fd)
    tmp = Path(raw)
    try:
        if not image.save(str(tmp), "PNG") or not tmp.is_file() or tmp.stat().st_size == 0:
            raise OSError(f"Failed to write focus view PNG: {out_path}")
        os.replace(tmp, out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out_path


def _make_font(pixel_size: int, *, bold: bool = False, min_px: int = 10) -> QFont:
    font = QFont(_font_family())
    font.setPixelSize(max(int(min_px), int(pixel_size)))
    font.setBold(bold)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def _make_pill_font(scale_px_mm: float, *, max_px: int | None = None) -> QFont:
    """Build a Focus View pill font with consistent physical width/height across font families and DPIs."""
    target_px = max(10, min(21, int(round(scale_px_mm * 3.2))))
    if max_px is not None:
        target_px = min(target_px, int(max_px))
    min_px = max(8, min(target_px, int(round(scale_px_mm * 1.45))))
    sample = "M00-0 · FOCUS"
    max_sample_w = 22.0 * scale_px_mm
    max_h = 3.95 * scale_px_mm
    chosen = _make_font(min_px, bold=True, min_px=8)
    for cand_px in range(target_px, min_px - 1, -1):
        font = _make_font(cand_px, bold=True, min_px=8)
        fm = QFontMetricsF(font)
        if _text_width(fm, sample) <= max_sample_w and fm.height() <= max_h:
            chosen = font
            break
    return chosen


def _wire_clearance_pad_px(
    scale_px_mm: float,
    *,
    is_fault: bool,
    layout_mode: bool = False,
) -> float:
    """Exclusion radius in px from wire centerline to pill rect edge (painted halo + border + gap)."""
    if layout_mode:
        halo_half_mm = 1.5 if is_fault else 1.2
        return max(5.0, halo_half_mm * scale_px_mm + 2.0)
    halo_half_mm = 1.25 if is_fault else 1.0
    return halo_half_mm * scale_px_mm + 1.0 + max(3.0, 0.65 * scale_px_mm)


def _text_width(fm: QFontMetricsF, text: str) -> float:
    if not text:
        return 0.0
    br = fm.boundingRect(text)
    return float(max(fm.horizontalAdvance(text), br.width(), br.right()))


def _split_long_token(token: str, fm: QFontMetricsF, max_width: float) -> list[str]:
    """Break a single overlong token cleanly on natural separators before character wrap."""
    if not token or max_width <= 0.0 or _text_width(fm, token) <= max_width:
        return [token]

    segments: list[str] = []
    start = 0
    for idx, ch in enumerate(token):
        if ch in _TOKEN_BREAK_CHARS:
            segments.append(token[start : idx + 1])
            start = idx + 1
    if start < len(token):
        segments.append(token[start:])

    packed: list[str] = []
    cur = ""
    for seg in segments:
        if cur and _text_width(fm, cur + seg) <= max_width:
            cur += seg
            continue
        if cur:
            packed.append(cur)
            cur = ""
        if _text_width(fm, seg) <= max_width:
            cur = seg
            continue
        # Fallback for an indivisible run wider than max_width: break on char boundary
        # without dropping characters or inserting an ellipsis.
        rem = seg
        while rem:
            if _text_width(fm, rem) <= max_width:
                cur = rem
                break
            lo, hi = 1, len(rem)
            best = 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if _text_width(fm, rem[:mid]) <= max_width:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            packed.append(rem[:best])
            rem = rem[best:]
    if cur:
        packed.append(cur)
    return packed or [token]


def _wrap_banner_text(text: str, font: QFont, max_width: float) -> list[str]:
    """Word-wrap banner text cleanly so every line fits inside ``max_width`` without ellipsis."""
    cleaned = " ".join(str(text or "").splitlines()).replace("\t", " ").strip()
    if not cleaned:
        return [""]
    fm = QFontMetricsF(font)
    if max_width <= 0.0 or _text_width(fm, cleaned) <= max_width:
        return [cleaned]

    words = cleaned.split()
    lines: list[str] = []
    current = ""

    for word in words:
        if _text_width(fm, word) > max_width:
            if current:
                if current.endswith(" |") and len(current) > 2:
                    lines.append(current[:-2])
                    current = "|"
                else:
                    lines.append(current)
                    current = ""
            parts = _split_long_token(word, fm, max_width)
            if current:
                first_cand = f"{current} {parts[0]}"
                if _text_width(fm, first_cand) <= max_width:
                    parts[0] = first_cand
                else:
                    lines.append(current)
                current = ""
            lines.extend(parts[:-1])
            current = parts[-1]
            continue

        if not current:
            current = word
            continue

        candidate = f"{current} {word}"
        if _text_width(fm, candidate) <= max_width:
            current = candidate
            continue

        # Keep separator '|' attached to the following segment rather than stranding it at EOL.
        if current.endswith(" |") and len(current) > 2:
            trimmed = current[:-2]
            next_cand = f"| {word}"
            if _text_width(fm, next_cand) <= max_width:
                lines.append(trimmed)
                current = next_cand
                continue

        lines.append(current)
        current = word

    if current:
        lines.append(current)
    return lines or [cleaned]


def _base_banner_height(width_px: int, *, height_ratio: float = 0.068) -> int:
    return max(124, min(168, int(round(width_px * height_ratio))))


def _build_banner_entries(
    plan: dict[str, Any],
    *,
    sheet_label: str,
    background_label: str,
) -> dict[str, str]:
    diag = dict(plan.get("diagnosis") or {})
    title_text = (
        f"{plan.get('banner_title') or plan.get('selected') or UNKNOWN_TEXT}"
        f"   |   {sheet_label}   |   {background_label}"
    )
    normal_text = f"Normal logic: {diag.get('normal_logic') or UNKNOWN_TEXT}"
    symptom_title = diag.get("symptom_title") or UNKNOWN_TEXT
    likely_fault = diag.get("likely_fault") or UNKNOWN_TEXT
    fault_text = f"What went wrong ({symptom_title}): {likely_fault}"

    tps = list(diag.get("test_points") or [])
    if tps:
        tp = tps[0]
        dev = tp.get("device") or UNKNOWN_TEXT
        term = tp.get("terminal") or ""
        wire = tp.get("wire") or ""
        loc = f"{dev}.{term}" if term and term != UNKNOWN_TEXT else dev
        if wire and wire != UNKNOWN_TEXT:
            loc = f"{loc} (wire {wire})"
        check_text = (
            f"First check [{tp.get('energized') or UNKNOWN_TEXT}]: {loc}  |  "
            f"Leads: {tp.get('meter_leads') or UNKNOWN_TEXT}  |  "
            f"Expected: {tp.get('expected') or UNKNOWN_TEXT}"
        )
    else:
        check_text = f"First check: {UNKNOWN_TEXT}"

    return {
        "title": title_text,
        "normal_logic": normal_text,
        "fault": fault_text,
        "first_check": check_text,
    }


def layout_diagnosis_banner(
    width_px: int,
    plan: dict[str, Any],
    *,
    sheet_label: str,
    background_label: str,
    height_ratio: float = 0.068,
    min_banner_h: int | None = None,
) -> DiagnosisBannerLayout:
    """Compute wrapped, non-overlapping geometry and dynamic height for the diagnosis banner."""
    mode = normalize_focus_mode(plan.get("mode"))
    spec = FOCUS_MODE_SPECS[mode]
    entries = _build_banner_entries(
        plan,
        sheet_label=sheet_label,
        background_label=background_label,
    )

    base_h = _base_banner_height(width_px, height_ratio=height_ratio)
    pad_left = 20.0 if width_px >= 1000 else max(12.0, round(width_px * 0.02))
    pad_right = 22.0 if width_px >= 1000 else max(12.0, round(width_px * 0.02))
    badge_gap = 22.0 if width_px >= 1000 else max(14.0, round(width_px * 0.022))

    badge_color = (
        _COLOR_FAULT
        if mode is FocusMode.FAULT_PATH
        else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
    )
    badge_text = spec.label.upper()

    base_badge_px = max(18, int(base_h * 0.17))
    badge_px = (
        base_badge_px
        if width_px >= 1000
        else max(13, min(base_badge_px, int(round(width_px * 0.022))))
    )
    badge_pad_x = 34.0 if width_px >= 1000 else max(20.0, round(badge_px * 1.4))
    min_badge_w = 140.0 if width_px >= 1000 else 104.0
    max_single_row_w = max(80.0, float(width_px) - pad_left - pad_right)

    while True:
        badge_font = _make_font(badge_px, bold=True)
        fm_b = QFontMetricsF(badge_font)
        badge_w = max(min_badge_w, _text_width(fm_b, badge_text) + badge_pad_x)
        avail_beside = float(width_px) - (pad_left + badge_w + badge_gap + pad_right)
        if (avail_beside >= 260.0 and badge_w <= max_single_row_w) or badge_px <= 11:
            break
        badge_px -= 1
        badge_pad_x = max(16.0, round(badge_px * 1.3))

    badge_h = max(
        36.0 if width_px < 1000 else 40.0,
        min(base_h * 0.36, fm_b.height() + 20.0) if width_px < 1000 else base_h * 0.36,
    )
    stacked = (float(width_px) - (pad_left + badge_w + badge_gap + pad_right)) < 200.0
    if stacked:
        badge_w = min(badge_w, max_single_row_w)
        tx = pad_left
        max_tw = max(80.0, float(width_px) - pad_left - pad_right)
    else:
        tx = pad_left + badge_w + badge_gap
        max_tw = float(width_px) - tx - pad_right

    base_title_px = max(18, int(base_h * 0.165))
    base_body_px = max(13, int(base_h * 0.115))
    if width_px < 1100:
        w_scale = max(0.75, min(1.0, width_px / 1100.0))
        title_px = max(14, int(round(base_title_px * w_scale)))
        body_px = max(12, int(round(base_body_px * w_scale)))
    else:
        title_px = base_title_px
        body_px = base_body_px

    min_title_px = max(14, int(round(title_px * 0.78)))
    min_body_px = max(12, int(round(body_px * 0.85)))

    title_text = entries["title"]
    normal_text = entries["normal_logic"]
    fault_text = entries["fault"]
    check_text = entries["first_check"]

    # Responsive title sizing: gently reduce within readable bounds to fit on one line
    # when close, otherwise keep a prominent heading size and wrap cleanly.
    title_font = _make_font(title_px, bold=True)
    if _text_width(QFontMetricsF(title_font), title_text) > max_tw:
        floor_title = max(min_title_px, body_px + 2)
        fitted_title_px: int | None = None
        for cand_px in range(title_px - 1, floor_title - 1, -1):
            cand_font = _make_font(cand_px, bold=True)
            if _text_width(QFontMetricsF(cand_font), title_text) <= max_tw:
                fitted_title_px = cand_px
                break
        if fitted_title_px is not None:
            title_px = fitted_title_px
        else:
            title_px = max(floor_title, int(round(title_px * 0.88)))
        title_font = _make_font(title_px, bold=True)

    # Uniform responsive body sizing across normal_logic, fault, and first_check.
    body_texts = (normal_text, fault_text, check_text)
    body_font = _make_font(body_px, bold=False)
    if any(_text_width(QFontMetricsF(body_font), t) > max_tw for t in body_texts):
        for cand_px in range(body_px - 1, min_body_px - 1, -1):
            cand_font = _make_font(cand_px, bold=False)
            cand_fm = QFontMetricsF(cand_font)
            if all(_text_width(cand_fm, t) <= max_tw for t in body_texts):
                body_px = cand_px
                body_font = cand_font
                break

    title_fm = QFontMetricsF(title_font)
    body_fm = QFontMetricsF(body_font)

    grouped_entries: list[tuple[str, QFont, QFontMetricsF, QColor, list[str]]] = [
        ("title", title_font, title_fm, _TEXT_PRIMARY, _wrap_banner_text(title_text, title_font, max_tw)),
        ("normal_logic", body_font, body_fm, _TEXT_SECONDARY, _wrap_banner_text(normal_text, body_font, max_tw)),
        (
            "fault",
            body_font,
            body_fm,
            QColor("#fca5a5") if mode is FocusMode.FAULT_PATH else _TEXT_PRIMARY,
            _wrap_banner_text(fault_text, body_font, max_tw),
        ),
        ("first_check", body_font, body_fm, QColor("#7dd3fc"), _wrap_banner_text(check_text, body_font, max_tw)),
    ]

    pad_top = max(12.0, round(base_h * 0.10))
    pad_bottom = pad_top + 2.0  # Reserve 2px for the bottom banner border line.
    intra_gap_title = max(2.0, round(title_fm.height() * 0.12))
    intra_gap_body = max(3.0, round(body_fm.height() * 0.18))
    gap_after_title = max(8.0, round(title_fm.height() * 0.35))
    gap_between_body = max(6.0, round(body_fm.height() * 0.38))

    # Measure total text block height before finalizing vertical placement.
    content_h = 0.0
    for idx, (entry_name, _font, fm, _color, wrapped) in enumerate(grouped_entries):
        line_h = float(fm.height())
        intra = intra_gap_title if entry_name == "title" else intra_gap_body
        content_h += len(wrapped) * line_h + max(0, len(wrapped) - 1) * intra
        if idx < len(grouped_entries) - 1:
            content_h += gap_after_title if entry_name == "title" else gap_between_body

    floor_h = max(base_h, int(min_banner_h or 0))
    if stacked:
        text_top = pad_top + badge_h + 10.0
        needed_h = int(math.ceil(text_top + content_h + pad_bottom))
        banner_h = max(floor_h, needed_h)
        badge_rect = QRectF(pad_left, pad_top, badge_w, badge_h)
        y_cursor = text_top
    else:
        needed_h = int(math.ceil(pad_top + content_h + pad_bottom))
        banner_h = max(floor_h, needed_h)
        badge_rect = QRectF(pad_left, (banner_h - badge_h) / 2.0, badge_w, badge_h)
        interior_h = float(banner_h) - 2.0
        if needed_h <= floor_h:
            y_cursor = max(pad_top, (interior_h - content_h) / 2.0)
        else:
            y_cursor = pad_top

    laid_out: list[BannerLineLayout] = []
    for idx, (entry_name, font, fm, color, wrapped) in enumerate(grouped_entries):
        line_h = float(fm.height())
        ascent = float(fm.ascent())
        intra = intra_gap_title if entry_name == "title" else intra_gap_body
        for line_idx, text in enumerate(wrapped):
            lw = _text_width(fm, text)
            rect = QRectF(tx, y_cursor, lw, line_h)
            laid_out.append(
                BannerLineLayout(
                    entry=entry_name,
                    text=text,
                    rect=rect,
                    baseline_y=y_cursor + ascent,
                    font=font,
                    color=color,
                )
            )
            y_cursor += line_h
            if line_idx < len(wrapped) - 1:
                y_cursor += intra
        if idx < len(grouped_entries) - 1:
            y_cursor += gap_after_title if entry_name == "title" else gap_between_body

    return DiagnosisBannerLayout(
        width_px=int(width_px),
        banner_h=int(banner_h),
        badge_rect=badge_rect,
        badge_font=badge_font,
        badge_color=badge_color,
        badge_text=badge_text,
        text_x=tx,
        max_text_width=max_tw,
        entries=entries,
        lines=tuple(laid_out),
    )


def _draw_diagnosis_banner(
    painter: QPainter,
    width_px: int,
    banner_h: int,
    plan: dict[str, Any],
    *,
    sheet_label: str,
    background_label: str,
    height_ratio: float = 0.068,
    layout: DiagnosisBannerLayout | None = None,
) -> DiagnosisBannerLayout:
    if layout is None:
        layout = layout_diagnosis_banner(
            width_px,
            plan,
            sheet_label=sheet_label,
            background_label=background_label,
            height_ratio=height_ratio,
            min_banner_h=banner_h,
        )
    draw_h = max(int(banner_h), layout.banner_h)

    painter.save()
    painter.fillRect(0, 0, width_px, draw_h, _BANNER_BG)
    painter.setPen(QPen(_BANNER_BORDER, 2))
    painter.drawLine(0, draw_h - 1, width_px, draw_h - 1)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(layout.badge_color))
    painter.drawRoundedRect(layout.badge_rect, 8.0, 8.0)
    painter.setPen(QColor("#ffffff"))
    painter.setFont(layout.badge_font)
    painter.drawText(layout.badge_rect, int(Qt.AlignmentFlag.AlignCenter), layout.badge_text)

    for line in layout.lines:
        painter.setFont(line.font)
        painter.setPen(line.color)
        painter.drawText(QPointF(line.rect.left(), line.baseline_y), line.text)

    painter.restore()
    return layout


def _rect_edge_distance(a: QRectF, b: QRectF) -> float:
    dx = max(0.0, max(b.left() - a.right(), a.left() - b.right()))
    dy = max(0.0, max(b.top() - a.bottom(), a.top() - b.bottom()))
    return math.hypot(dx, dy)


def _point_rect_distance(pt: QPointF, rect: QRectF) -> float:
    dx = max(0.0, max(rect.left() - pt.x(), pt.x() - rect.right()))
    dy = max(0.0, max(rect.top() - pt.y(), pt.y() - rect.bottom()))
    return math.hypot(dx, dy)


def _segment_intersects_rect(p1: QPointF, p2: QPointF, rect: QRectF) -> bool:
    x0, y0 = p1.x(), p1.y()
    dx = p2.x() - x0
    dy = p2.y() - y0
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x0 - rect.left()),
        (dx, rect.right() - x0),
        (-dy, y0 - rect.top()),
        (dy, rect.bottom() - y0),
    ):
        if abs(p) < 1e-9:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _leader_endpoints(pill_rect: QRectF, halo_rect: QRectF) -> tuple[QPointF, QPointF]:
    pc = pill_rect.center()
    hx = max(halo_rect.left(), min(pc.x(), halo_rect.right()))
    hy = max(halo_rect.top(), min(pc.y(), halo_rect.bottom()))
    px_edge = max(pill_rect.left(), min(hx, pill_rect.right()))
    py_edge = max(pill_rect.top(), min(hy, pill_rect.bottom()))
    return (QPointF(px_edge, py_edge), QPointF(hx, hy))


def _is_cardinal_aligned(cand: QRectF, anchor: QRectF) -> bool:
    if cand.bottom() <= anchor.top() + 0.5 or cand.top() >= anchor.bottom() - 0.5:
        ov_x = min(cand.right(), anchor.right()) - max(cand.left(), anchor.left())
        return ov_x >= min(cand.width(), anchor.width()) * 0.35
    if cand.left() >= anchor.right() - 0.5 or cand.right() <= anchor.left() + 0.5:
        ov_y = min(cand.bottom(), anchor.bottom()) - max(cand.top(), anchor.top())
        return ov_y >= min(cand.height(), anchor.height()) * 0.5
    return False


def _best_pill_placement(
    preferred_x: float,
    preferred_y: float,
    pill_w: float,
    pill_h: float,
    bounds: QRectF,
    occupied: list[QRectF],
    *,
    anchor_rect: QRectF | None = None,
    own_tag_rect: QRectF | None = None,
    soft_occupied: list[QRectF] | None = None,
    other_focused_bodies: list[QRectF] | None = None,
    other_all_bodies: list[QRectF] | None = None,
    other_tags: list[QRectF] | None = None,
    barrier_rects: list[QRectF] | None = None,
) -> tuple[QRectF, tuple[float, int, int, float, float, float, float, float]]:
    candidates: list[tuple[float, float, float]] = []
    seen_xy: set[tuple[int, int]] = set()
    soft = soft_occupied or []

    def _add(cx: float, cy: float, rank: float) -> None:
        key = (int(round(cx * 2.0)), int(round(cy * 2.0)))
        if key not in seen_xy:
            seen_xy.add(key)
            candidates.append((cx, cy, rank))

    if anchor_rect is not None:
        acx = anchor_rect.center().x()
        acy = anchor_rect.center().y()
        local_band = anchor_rect.adjusted(
            -(pill_w + 48.0), -(pill_h + 48.0), pill_w + 48.0, pill_h + 48.0
        )
        local_obs = [o for o in occupied if o.intersects(local_band)]
        local_obs.extend(o for o in soft if o.intersects(local_band))

        def _add_row_nudges(row_y: float, base_rank: float) -> None:
            row_top = row_y
            row_bot = row_y + pill_h
            for obs in local_obs:
                if obs.bottom() <= row_top or obs.top() >= row_bot:
                    continue
                for nx in (obs.right() + 1.0, obs.left() - pill_w - 1.0):
                    if _is_cardinal_aligned(QRectF(nx, row_y, pill_w, pill_h), anchor_rect):
                        _add(nx, row_y, base_rank + 0.35)

        def _add_col_nudges(col_x: float, base_rank: float) -> None:
            col_left = col_x
            col_right = col_x + pill_w
            for obs in local_obs:
                if obs.right() <= col_left or obs.left() >= col_right:
                    continue
                for ny in (obs.top() - pill_h - 1.0, obs.bottom() + 1.0):
                    if _is_cardinal_aligned(QRectF(col_x, ny, pill_w, pill_h), anchor_rect):
                        _add(col_x, ny, base_rank + 0.25)

        # 1. Directly above anchor along top cardinal face (preferred first)
        _add(preferred_x, preferred_y, 0.0)
        for gap_idx, gap in enumerate((10.0, 6.0, 18.0)):
            ty = anchor_rect.top() - pill_h - gap
            base_r = 0.0 if gap_idx == 0 else (0.2 if gap_idx == 1 else 0.4)
            _add(acx - pill_w / 2.0, ty, base_r)
            _add(anchor_rect.left(), ty, 1.0 + base_r)
            _add(anchor_rect.right() - pill_w, ty, 1.0 + base_r)
            _add(acx, ty, 1.1 + base_r)
            _add(acx - pill_w, ty, 1.1 + base_r)
            if gap_idx < 2:
                _add_row_nudges(ty, 1.0 + base_r)
        # 1b. Snugly above own ref tag (schematics where tag sits directly above halo)
        if own_tag_rect is not None:
            for gap_idx, gap in enumerate((6.0, 10.0)):
                tag_ty = own_tag_rect.top() - pill_h - gap
                base_r = 0.72 + gap_idx * 0.12
                _add(acx - pill_w / 2.0, tag_ty, base_r)
                _add(anchor_rect.left(), tag_ty, base_r + 0.12)
                _add(anchor_rect.right() - pill_w, tag_ty, base_r + 0.12)
                _add(acx, tag_ty, base_r + 0.18)
                _add(acx - pill_w, tag_ty, base_r + 0.18)
                if gap_idx == 0:
                    _add_row_nudges(tag_ty, base_r + 0.18)
        # 2. Directly below anchor along bottom cardinal face
        for gap_idx, gap in enumerate((10.0, 6.0, 18.0)):
            by = anchor_rect.bottom() + gap
            base_r = 0.8 + gap_idx * 0.2
            _add(acx - pill_w / 2.0, by, base_r)
            _add(anchor_rect.left(), by, 1.2 + gap_idx * 0.2)
            _add(anchor_rect.right() - pill_w, by, 1.2 + gap_idx * 0.2)
            _add(acx, by, 1.3 + gap_idx * 0.2)
            _add(acx - pill_w, by, 1.3 + gap_idx * 0.2)
            if gap_idx < 2:
                _add_row_nudges(by, 1.2 + gap_idx * 0.2)
        # 3. Directly beside anchor (right then left) strictly within anchor's vertical span
        mid_y = acy - pill_h / 2.0
        side_ys: list[tuple[float, float]] = [(mid_y, 0.0)]
        if anchor_rect.height() >= pill_h:
            span = anchor_rect.height() - pill_h
            side_ys.extend(
                [
                    (anchor_rect.top(), 0.12),
                    (anchor_rect.bottom() - pill_h, 0.12),
                    (anchor_rect.top() + span * 0.25, 0.22),
                    (anchor_rect.top() + span * 0.75, 0.22),
                ]
            )
        for gap_idx, gap in enumerate((10.0, 6.0, 2.5)):
            rx = anchor_rect.right() + gap
            lx = anchor_rect.left() - pill_w - gap
            gap_r = 0.95 + gap_idx * 0.35
            for sy, sy_r in side_ys:
                _add(rx, sy, gap_r + sy_r)
                _add(lx, sy, gap_r + sy_r + 0.05)
            if gap_idx < 2:
                _add_col_nudges(rx, gap_r)
                _add_col_nudges(lx, gap_r + 0.05)
        # 4. Stepped rows directly above / below (symmetric so pills choose the nearest clear
        #    side instead of vaulting over wire ducts; handles stacked/narrow DIN rail terminals).
        narrow = anchor_rect.width() < pill_w * 0.65
        step_offsets = (
            pill_h + 10.0,
            pill_h + 22.0,
            2.0 * (pill_h + 10.0),
            3.0 * (pill_h + 10.0),
            4.0 * (pill_h + 10.0),
        )
        for step_idx, dy_step in enumerate(step_offsets):
            row_r = 2.0 + step_idx * 0.6
            ty = anchor_rect.top() - pill_h - 10.0 - dy_step
            by = anchor_rect.bottom() + 10.0 + dy_step
            xs = [
                (acx - pill_w / 2.0, 0.0),
                (anchor_rect.left(), 0.25),
                (anchor_rect.right() - pill_w, 0.25),
            ]
            if narrow:
                xs.extend([(acx, 0.35), (acx - pill_w, 0.35)])
            for cx, xr in xs:
                _add(cx, ty, row_r + xr)
                _add(cx, by, row_r + xr + 0.05)
    else:
        offsets = (
            (0.0, 0.0),
            (0.0, -pill_h - 10.0),
            (0.0, pill_h + 10.0),
            (pill_w * 0.65, 0.0),
            (-pill_w * 0.65, 0.0),
            (pill_w * 0.65, -pill_h - 10.0),
            (-pill_w * 0.65, -pill_h - 10.0),
            (pill_w * 0.65, pill_h + 10.0),
            (-pill_w * 0.65, pill_h + 10.0),
            (0.0, -2.0 * (pill_h + 10.0)),
            (0.0, 2.0 * (pill_h + 10.0)),
            (pill_w * 0.9, -2.0 * (pill_h + 10.0)),
            (-pill_w * 0.9, -2.0 * (pill_h + 10.0)),
            (pill_w * 0.9, 2.0 * (pill_h + 10.0)),
            (-pill_w * 0.9, 2.0 * (pill_h + 10.0)),
            (0.0, -3.0 * (pill_h + 10.0)),
            (0.0, 3.0 * (pill_h + 10.0)),
        )
        for idx_o, (dx, dy) in enumerate(offsets):
            _add(preferred_x + dx, preferred_y + dy, 0.0 if idx_o == 0 else 1.0)

    anchor_pt = (
        anchor_rect.center()
        if anchor_rect is not None
        else QPointF(preferred_x + pill_w / 2.0, preferred_y + pill_h / 2.0)
    )
    foc_bodies = other_focused_bodies or []
    all_bodies = other_all_bodies or []
    tags_other = other_tags or []
    barriers = barrier_rects or []
    margin = 6.0

    best = QRectF(preferred_x, preferred_y, pill_w, pill_h)
    best_score: tuple[float, int, int, float, float, float, float, float] = (
        1e18,
        999,
        9,
        1e18,
        1e18,
        1e18,
        1e18,
        1e18,
    )
    for cx, cy, rank in candidates:
        cand = QRectF(cx, cy, pill_w, pill_h)
        sx = 0.0
        sy = 0.0
        if cand.left() < bounds.left() + margin:
            sx = bounds.left() + margin - cand.left()
        elif cand.right() > bounds.right() - margin:
            sx = bounds.right() - margin - cand.right()
        if cand.top() < bounds.top() + margin:
            sy = bounds.top() + margin - cand.top()
        elif cand.bottom() > bounds.bottom() - margin:
            sy = bounds.bottom() - margin - cand.bottom()
        cand.translate(sx, sy)

        hard_pen = 0.0
        for occ in occupied:
            if cand.intersects(occ):
                inter = cand.intersected(occ)
                hard_pen += inter.width() * inter.height()

        wrong_owner = 0
        d_own = 0.0
        crowd_pen = 0.0
        cc = cand.center()
        if anchor_rect is not None:
            d_own = _rect_edge_distance(cand, anchor_rect)
            d_ctr_own = _point_rect_distance(cc, anchor_rect)
            min_foc_body = min((_rect_edge_distance(cand, ob) for ob in foc_bodies), default=1e9)
            min_foc_ctr = min((_point_rect_distance(cc, ob) for ob in foc_bodies), default=1e9)
            min_any_body = min((_rect_edge_distance(cand, ob) for ob in all_bodies), default=1e9)
            if d_own >= min_foc_body:
                wrong_owner += 4
            if d_ctr_own >= min_foc_ctr:
                wrong_owner += 4
            if not _is_cardinal_aligned(cand, anchor_rect):
                wrong_owner += 2
            if d_own >= min_any_body - 0.5 and min_any_body < 12.0:
                wrong_owner += 2
            own_x_span = anchor_rect.left() <= cc.x() <= anchor_rect.right()
            own_y_span = anchor_rect.top() <= cc.y() <= anchor_rect.bottom()
            cand_above_or_below = cand.bottom() <= anchor_rect.top() + 0.5 or cand.top() >= anchor_rect.bottom() - 0.5
            cand_left_or_right = cand.right() <= anchor_rect.left() + 0.5 or cand.left() >= anchor_rect.right() - 0.5
            for ob in all_bodies:
                d_ob = _rect_edge_distance(cand, ob)
                if d_ob >= 60.0:
                    continue
                if cand_above_or_below and ob.left() <= cc.x() <= ob.right() and not own_x_span:
                    wrong_owner += 2
                    break
                if cand_left_or_right and ob.top() <= cc.y() <= ob.bottom() and not own_y_span:
                    wrong_owner += 2
                    break
            if barriers:
                p_pill, p_halo = _leader_endpoints(cand, anchor_rect)
                if math.hypot(p_halo.x() - p_pill.x(), p_halo.y() - p_pill.y()) > 2.0:
                    for br in barriers:
                        shrunk = br.adjusted(1.0, 1.0, -1.0, -1.0)
                        if (
                            shrunk.width() > 0.0
                            and shrunk.height() > 0.0
                            and _segment_intersects_rect(p_pill, p_halo, shrunk)
                        ):
                            wrong_owner += 3
                            break
            if min_any_body < 24.0:
                crowd_pen += 24.0 - min_any_body
            if tags_other:
                min_ot = min(_rect_edge_distance(cand, ot) for ot in tags_other)
                if min_ot < 16.0:
                    crowd_pen += (16.0 - min_ot) * 0.5

        soft_pen = 0.0
        if hard_pen == 0.0 and soft:
            min_soft = 1e9
            for socc in soft:
                if cand.intersects(socc):
                    inter = cand.intersected(socc)
                    soft_pen += inter.width() * inter.height()
                    min_soft = 0.0
                elif soft_pen == 0.0:
                    ds = _rect_edge_distance(cand, socc)
                    if ds < min_soft:
                        min_soft = ds
            if soft_pen == 0.0 and min_soft < 10.0:
                crowd_pen += (10.0 - min_soft) * 0.5

        has_soft = 1 if soft_pen > 0.0 else 0
        center_dist = math.hypot(cc.x() - anchor_pt.x(), cc.y() - anchor_pt.y())
        score = (
            round(hard_pen, 2),
            wrong_owner,
            has_soft,
            float(rank),
            round(d_own, 1),
            round(soft_pen, 2),
            round(crowd_pen, 2),
            round(center_dist, 1),
        )
        if score < best_score:
            best_score = score
            best = cand
    return best, best_score


def _place_pill_rect(
    preferred_x: float,
    preferred_y: float,
    pill_w: float,
    pill_h: float,
    bounds: QRectF,
    occupied: list[QRectF],
    *,
    anchor_rect: QRectF | None = None,
    own_tag_rect: QRectF | None = None,
    soft_occupied: list[QRectF] | None = None,
    other_focused_bodies: list[QRectF] | None = None,
    other_all_bodies: list[QRectF] | None = None,
    other_tags: list[QRectF] | None = None,
    barrier_rects: list[QRectF] | None = None,
) -> QRectF:
    best, _best_score = _best_pill_placement(
        preferred_x,
        preferred_y,
        pill_w,
        pill_h,
        bounds,
        occupied,
        anchor_rect=anchor_rect,
        own_tag_rect=own_tag_rect,
        soft_occupied=soft_occupied,
        other_focused_bodies=other_focused_bodies,
        other_all_bodies=other_all_bodies,
        other_tags=other_tags,
        barrier_rects=barrier_rects,
    )
    occupied.append(best.adjusted(-3.0, -3.0, 3.0, 3.0))
    return best


def _draw_pill_px(
    painter: QPainter,
    rect: QRectF,
    text: str,
    border_color: QColor,
    font: QFont,
) -> None:
    painter.save()
    painter.setPen(QPen(border_color, 2.0))
    painter.setBrush(QBrush(QColor(15, 23, 42, 236)))
    painter.drawRoundedRect(rect, 5.0, 5.0)
    painter.setFont(font)
    painter.setPen(QColor("#f8fafc"))
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
    painter.restore()


def _pt_xy(pt: Any) -> tuple[float, float]:
    if hasattr(pt, "x") and hasattr(pt, "y"):
        return (float(pt.x), float(pt.y))
    return (float(pt[0]), float(pt[1]))


def _component_sheet_rect(sheet: Sheet, catalog: Catalog, comp) -> QRectF:
    dev = catalog.get(comp.library_id)
    if is_layout_sheet(sheet):
        w, h = display_footprint_size(dev, comp)
        if w <= 0 or h <= 0:
            w, h = footprint_size(dev, comp)
        return QRectF(comp.x, comp.y, max(w, 2.0), max(h, 2.0))
    minx, miny, maxx, maxy = symbol_ink_box(comp, dev)
    hidden_pins = {str(pid) for pid in ((comp.properties or {}).get("hidden_pins") or [])}
    for pin in dev.pins:
        if str(pin.id) in hidden_pins:
            continue
        px, py = pin_world(comp, pin)
        minx = min(minx, px)
        miny = min(miny, py)
        maxx = max(maxx, px)
        maxy = max(maxy, py)
    w = maxx - minx
    h = maxy - miny
    if w < 4.0:
        minx -= (4.0 - w) * 0.5
        w = 4.0
    if h < 4.0:
        miny -= (4.0 - h) * 0.5
        h = 4.0
    return QRectF(minx, miny, w, h)


@dataclass(frozen=True)
class _SchematicTagSpec:
    """Resolved external schematic base tag text, anchor, and ink box in sheet mm."""

    text: str
    x: float
    y: float
    align: str
    size_mm: float
    box_mm: QRectF


def _drawn_schematic_tag_spec(
    project: Project,
    sheet: Sheet,
    comp,
    dev,
    *,
    tag_at: dict[str, tuple[float, float, str, float]] | None,
    elementary: bool,
) -> _SchematicTagSpec | None:
    """Exact sheet-mm placement and ink box of an external schematic tag drawn by ``draw_device``."""
    from panelcad.core.block import has_tag_attribute
    from panelcad.core.ladder import is_aux_library
    from panelcad.core.panels import schematic_tag_text
    from panelcad.render.painter import is_control_coil
    from panelcad.render.qt_painter import text_advance_mm

    if comp.properties.get("ladder_card") or comp.properties.get("ladder_coil"):
        return None
    cat = (dev.category or "").lower()
    if cat.startswith("connection.notes") or cat.startswith("connection.node"):
        return None
    if bool(comp.properties.get("hide_tag")) or has_tag_attribute(dev):
        return None
    if is_control_coil(dev, comp.library_id):
        return None
    if "timer" in cat and int(comp.rotation or 0) in {90, 270}:
        return None

    ref_align = "middle" if elementary else "start"
    resolved = tag_at.get(comp.id) if tag_at else None
    s = comp.visual_scale()
    if comp.rotation:
        layout = resolved if resolved is not None else device_ref_layout(dev, comp, ref_align=ref_align)
    elif is_aux_library(comp.library_id) or comp.properties.get("tag_below"):
        if resolved is not None and resolved[1] < comp.y + dev.schematic_height * s * 0.5:
            layout = resolved
        else:
            layout = (
                comp.x + dev.schematic_width * s * 0.5,
                comp.y + dev.schematic_height * s + 3.2 * s,
                "middle",
                2.6,
            )
    else:
        layout = resolved if resolved is not None else device_ref_layout(dev, comp, ref_align=ref_align)
    if layout is None:
        return None

    rx, ry, ralign, rsize = layout
    shown = schematic_tag_text(project, sheet, comp) or comp.id
    if not shown:
        return None
    width = max(0.5, text_advance_mm(shown, float(rsize)))
    if ralign == "middle":
        x0, x1 = rx - width * 0.5, rx + width * 0.5
    elif ralign == "end":
        x0, x1 = rx - width, rx
    else:
        x0, x1 = rx, rx + width
    ascent = float(rsize) * 0.82
    has_descender = any(ch in "gjpqy,;" for ch in shown)
    descent = float(rsize) * 0.24 if has_descender else 0.0
    return _SchematicTagSpec(
        text=shown,
        x=float(rx),
        y=float(ry),
        align=str(ralign),
        size_mm=float(rsize),
        box_mm=QRectF(x0, ry - ascent, x1 - x0, ascent + descent),
    )


def _halo_border_overlaps_rect(
    halo_mm: QRectF,
    stroke_w: float,
    rect: QRectF,
    *,
    clearance: float = 0.05,
) -> bool:
    """Return True if ``rect`` intersects or touches the halo border stroke."""
    reach = stroke_w * 0.5 + clearance
    outer = halo_mm.adjusted(-reach, -reach, reach, reach)
    if not rect.intersects(outer):
        return False
    inner = halo_mm.adjusted(reach, reach, -reach, -reach)
    if inner.width() > 0.0 and inner.height() > 0.0 and inner.contains(rect):
        return False
    return True


def _draw_haloed_world_text(
    qp: QPainter,
    x: float,
    y: float,
    text: str,
    size_mm: float,
    align: str = "middle",
    *,
    halo_radius_mm: float = 0.22,
    ink_color: str = "#111111",
    halo_color: str = "#ffffff",
) -> None:
    """Draw crisp world-space text with a thin glyph-following paper halo."""
    if not text:
        return
    from panelcad.render.qt_painter import (
        _GLYPH_PX,
        _gui_advance_px,
        _gui_font_metrics,
        _make_font as _make_world_font,
        _on_gui_thread,
    )

    eff_size = max(0.9, float(size_mm))
    family = _font_family()
    scale = eff_size / float(_GLYPH_PX)
    if _on_gui_thread():
        font, fm = _gui_font_metrics(family, False)
        advance = _gui_advance_px(family, False, text, fm) * scale
    else:
        font = _make_world_font(family, False)
        fm = QFontMetricsF(font)
        advance = float(fm.horizontalAdvance(text)) * scale

    local_x = 0.0
    if align == "middle":
        local_x = -advance / 2.0
    elif align == "end":
        local_x = -advance

    path = QPainterPath()
    path.addText(QPointF(0.0, 0.0), font, text)

    qp.save()
    qp.translate(x, y)
    qp.translate(local_x, 0.0)
    qp.scale(scale, scale)
    if halo_radius_mm > 0.0:
        halo_pen = QPen(QColor(halo_color), (2.0 * halo_radius_mm) / scale)
        halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        halo_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        qp.strokePath(path, halo_pen)
    qp.fillPath(path, QColor(ink_color))
    qp.restore()


def _component_ref_label_rect(
    catalog: Catalog,
    comp,
    *,
    tag_layout: tuple[float, float, str, float] | None = None,
    tag_text: str | None = None,
) -> QRectF | None:
    if tag_layout is not None:
        rx, ry, ralign, rsize = tag_layout
    else:
        dev = catalog.get(comp.library_id)
        ref_loc = device_ref_layout(dev, comp, ref_align="start")
        if ref_loc is None:
            return None
        rx, ry, ralign, rsize = ref_loc
    tbox = text_box(rx, ry, tag_text or comp.id, rsize, ralign)
    if tbox is None:
        return None
    return QRectF(tbox[0], tbox[1], tbox[2] - tbox[0], tbox[3] - tbox[1])


def _resolve_schematic_tags(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    *,
    style: str,
    sheet_no: int,
) -> tuple[dict[str, tuple[float, float, str, float]], bool]:
    """Match ``draw_sheet_body`` tag placement so Focus View foreground never doubles tags."""
    from panelcad.core.layout import is_generated_io_sheet

    generated_io = is_generated_io_sheet(sheet)
    ladder = style == "ladder" and (sheet.kind == "schematic" or generated_io)
    column = style == "iec" and sheet.kind == "schematic"
    elementary = ladder or column
    tag_at: dict[str, tuple[float, float, str, float]] = {}
    if sheet.kind == "schematic":
        from panelcad.render.label_avoid import resolve_labels

        try:
            resolved = resolve_labels(
                project, catalog, sheet, ladder=elementary, sheet_no=sheet_no
            )
            tag_at = dict(resolved.tags or {})
        except (KeyError, ValueError, IndexError):
            from panelcad.render.sheet_labels import place_device_tags

            tag_at = dict(
                place_device_tags(
                    sheet, catalog, ladder=elementary, project=project, sheet_no=sheet_no
                )
                or {}
            )
    return tag_at, elementary


def _wire_segment_rects_px(
    pts: list[Any],
    scale_px_mm: float,
    *,
    pad_px: float = 4.0,
) -> list[QRectF]:
    rects: list[QRectF] = []
    for a, b in zip(pts, pts[1:]):
        ax, ay = _pt_xy(a)
        bx, by = _pt_xy(b)
        x0 = min(ax, bx) * scale_px_mm - pad_px
        y0 = min(ay, by) * scale_px_mm - pad_px
        x1 = max(ax, bx) * scale_px_mm + pad_px
        y1 = max(ay, by) * scale_px_mm + pad_px
        rects.append(QRectF(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)))
    return rects


def _place_sheet_focus_pills(
    sheet: Sheet,
    catalog: Catalog,
    focused_boxes_px: list[tuple[str, QRectF, bool]],
    *,
    sheet_w_px: int,
    sheet_h_px: int,
    scale_px_mm: float,
    pill_font: QFont,
    tag_at: dict[str, tuple[float, float, str, float]] | None = None,
    focused_wire_rects_px: list[QRectF] | None = None,
    extra_occupied_px: list[QRectF] | None = None,
    pill_fonts_out: dict[str, QFont] | None = None,
) -> list[tuple[str, QRectF, QRectF, bool, str]]:
    from panelcad.core.layout import rail_aabb, tray_aabb
    from panelcad.render.layout import layout_label_avoid, plan_rail_label

    layout_mode = is_layout_sheet(sheet)
    occupied: list[QRectF] = []
    # Keep pills strictly inside the sheet working frame (clear of outer zone numbers/borders).
    wx, wy, ww, wh = working_rect(sheet)
    sheet_bounds_px = QRectF(
        max(8.0, wx * scale_px_mm),
        max(8.0, wy * scale_px_mm),
        min(sheet_w_px - 16.0, ww * scale_px_mm),
        min(sheet_h_px - 16.0, wh * scale_px_mm),
    )
    # Keep pills off the title block, every component symbol, focused halo, ref label,
    # DIN rail body/label, and wire duct.
    tb_x, tb_y, tb_w, tb_h = title_block_rect(sheet)
    occupied.append(
        QRectF(
            tb_x * scale_px_mm,
            tb_y * scale_px_mm,
            tb_w * scale_px_mm,
            tb_h * scale_px_mm,
        ).adjusted(-4.0, -4.0, 4.0, 4.0)
    )
    if extra_occupied_px:
        occupied.extend(extra_occupied_px)
    tray_rects_px: list[QRectF] = []
    if layout_mode:
        enc_scale = float(sheet.enclosure.draw_scale or 1.0) if sheet.enclosure is not None else 1.0
        rail_avoid = layout_label_avoid(sheet, catalog, "rail") if sheet.rails else []
        for tray in sheet.trays:
            tx, ty, tw, th = tray_aabb(tray)
            trect = QRectF(tx * scale_px_mm, ty * scale_px_mm, tw * scale_px_mm, th * scale_px_mm)
            tray_rects_px.append(trect)
            occupied.append(trect.adjusted(-2.0, -2.0, 2.0, 2.0))
        for rail in sheet.rails:
            rx, ry, rw, rh = rail_aabb(rail)
            rrect = QRectF(rx * scale_px_mm, ry * scale_px_mm, rw * scale_px_mm, rh * scale_px_mm)
            occupied.append(rrect.adjusted(-2.0, -2.0, 2.0, 2.0))
            if sheet.enclosure is not None:
                lx, ly, lw, lh = plan_rail_label(rail, enc_scale, rail_avoid).rect
                occupied.append(
                    QRectF(
                        lx * scale_px_mm,
                        ly * scale_px_mm,
                        lw * scale_px_mm,
                        lh * scale_px_mm,
                    ).adjusted(-3.0, -3.0, 3.0, 3.0)
                )
    focused_tags = {tag for tag, _rpx, _is_fault in focused_boxes_px}
    for _tag, rpx, _is_fault in focused_boxes_px:
        occupied.append(rpx.adjusted(-2.0, -2.0, 2.0, 2.0))
    body_by_id: dict[str, QRectF] = {}
    tag_rect_by_id: dict[str, QRectF] = {}
    for comp in sheet.components:
        rmm = _component_sheet_rect(sheet, catalog, comp)
        brect = QRectF(
            rmm.left() * scale_px_mm,
            rmm.top() * scale_px_mm,
            rmm.width() * scale_px_mm,
            rmm.height() * scale_px_mm,
        )
        body_by_id[comp.id] = brect
        occupied.append(brect.adjusted(-2.0, -2.0, 2.0, 2.0))
        if not layout_mode:
            resolved_loc = tag_at.get(comp.id) if tag_at else None
            ref_mm = _component_ref_label_rect(catalog, comp, tag_layout=resolved_loc)
            if ref_mm is not None:
                trect = QRectF(
                    ref_mm.left() * scale_px_mm,
                    ref_mm.top() * scale_px_mm,
                    ref_mm.width() * scale_px_mm,
                    ref_mm.height() * scale_px_mm,
                )
                tag_rect_by_id[comp.id] = trect
                occupied.append(trect.adjusted(-4.0, -4.0, 4.0, 4.0))
    # Place fault pills first, then left-to-right / top-to-bottom so adjacent
    # devices claim their own local space without leapfrogging neighbors.
    ordered = sorted(
        focused_boxes_px,
        key=lambda row: (0 if row[2] else 1, round(row[1].left(), 1), round(row[1].top(), 1), row[0]),
    )
    placed: list[tuple[str, QRectF, QRectF, bool, str]] = []
    base_px = max(8, int(pill_font.pixelSize() or 13))
    min_px = max(8, min(base_px, int(round(scale_px_mm * 1.45))))
    for tag, rpx, is_fault in ordered:
        label = f"{tag} · SUSPECT" if is_fault else f"{tag} · FOCUS"
        other_foc_bodies = [body_by_id[t] for t in focused_tags if t != tag and t in body_by_id]
        other_all_bodies = [b for cid, b in body_by_id.items() if cid != tag]
        other_tags = [tr for cid, tr in tag_rect_by_id.items() if cid != tag]
        barriers = [*tray_rects_px, *other_all_bodies]

        best_rect: QRectF | None = None
        best_font = pill_font
        best_rank_key: tuple[float, int, int, float, int, tuple[float, int, int, float, float, float, float, float]] | None = None
        for cand_px in range(base_px, min_px - 1, -1):
            if cand_px == base_px:
                cand_font = pill_font
                pad_x = max(8.0, round(cand_px * 0.65))
                pad_y = max(5.0, round(cand_px * 0.36))
            else:
                cand_font = QFont(pill_font)
                cand_font.setPixelSize(cand_px)
                pad_x = max(6.0, round(cand_px * 0.48))
                pad_y = max(4.0, round(cand_px * 0.26))
            fm_c = QFontMetricsF(cand_font)
            pw_px = _text_width(fm_c, label) + pad_x
            ph_px = fm_c.height() + pad_y
            cand_rect, cand_score = _best_pill_placement(
                rpx.center().x() - pw_px / 2.0,
                rpx.top() - ph_px - (18.0 if not layout_mode else 10.0),
                pw_px,
                ph_px,
                sheet_bounds_px,
                occupied,
                anchor_rect=rpx,
                own_tag_rect=tag_rect_by_id.get(tag),
                soft_occupied=focused_wire_rects_px,
                other_focused_bodies=other_foc_bodies,
                other_all_bodies=other_all_bodies,
                other_tags=other_tags,
                barrier_rects=barriers,
            )
            hard_pen, wrong_owner, has_soft = cand_score[0], cand_score[1], cand_score[2]
            rank_key = (
                hard_pen,
                wrong_owner,
                0 if layout_mode else has_soft,
                0.0 if layout_mode else cand_score[5],
                -cand_px,
                cand_score,
            )
            if best_rank_key is None or rank_key < best_rank_key:
                best_rank_key = rank_key
                best_rect = cand_rect
                best_font = cand_font
            if hard_pen == 0.0 and wrong_owner == 0 and (layout_mode or has_soft == 0):
                break
        assert best_rect is not None
        pill_pad = 3.0 if layout_mode else 10.0
        occupied.append(best_rect.adjusted(-pill_pad, -pill_pad, pill_pad, pill_pad))
        if pill_fonts_out is not None:
            pill_fonts_out[tag] = best_font
        placed.append((tag, rpx, best_rect, is_fault, label))
    return placed


def _render_sheet_base(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    width_px: int,
    height_px: int,
    scale_px_mm: float,
    sheet_index: int,
    sheet_count: int,
    base_dir: Path | None,
) -> QImage:
    img = QImage(width_px, height_px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#ffffff"))
    qp = QPainter(img)
    try:
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        qp.scale(scale_px_mm, scale_px_mm)
        painter = QtPainter(qp, print_paper=True)
        draw_sheet_frame(
            painter,
            project,
            sheet,
            sheet_index=sheet_index,
            sheet_count=sheet_count,
            base_dir=base_dir,
            catalog=catalog,
        )
        from panelcad.core.ladder import sheet_drawing_style

        coil = getattr(project.title_block, "coil_style", "circle") or "circle"
        style = sheet_drawing_style(sheet, project)
        draw_sheet_body(
            painter,
            sheet,
            catalog,
            base_dir=base_dir,
            coil_style=coil,
            drawing_style=style,
            project=project,
            sheet_no=sheet_index + 1,
        )
    finally:
        if qp.isActive():
            qp.end()
    return img


def _render_sheet_focus_view(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    plan: dict[str, Any],
    *,
    dpi: int,
    base_dir: Path | None,
) -> tuple[QImage, int, int]:
    from panelcad.core.ladder import sheet_drawing_style

    mode = normalize_focus_mode(plan.get("mode"))
    spec = FOCUS_MODE_SPECS[mode]
    pw, ph = sheet.page.dimensions()
    eff_dpi = max(96, min(300, int(dpi)))
    scale_px_mm = eff_dpi / 25.4
    # Keep high resolution while capping oversized pages cleanly.
    if pw * scale_px_mm > 2600:
        scale_px_mm = 2600.0 / pw
    sheet_w_px = max(640, int(round(pw * scale_px_mm)))
    sheet_h_px = max(480, int(round(ph * scale_px_mm)))
    sheet_label = f"Sheet: {sheet.title or sheet.id}"
    background_label = "Panel Layout Focus" if is_layout_sheet(sheet) else "Schematic Focus"
    banner_layout = layout_diagnosis_banner(
        sheet_w_px,
        plan,
        sheet_label=sheet_label,
        background_label=background_label,
        height_ratio=0.068,
    )
    banner_h = banner_layout.banner_h

    sheet_ids = [s.id for s in project.sheets]
    sheet_index = sheet_ids.index(sheet.id) if sheet.id in sheet_ids else 0
    sheet_count = max(1, len(sheet_ids))
    style = sheet_drawing_style(sheet, project)

    base_img = _render_sheet_base(
        project,
        catalog,
        sheet,
        sheet_w_px,
        sheet_h_px,
        scale_px_mm,
        sheet_index,
        sheet_count,
        base_dir,
    )

    out = QImage(sheet_w_px, sheet_h_px + banner_h, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(QColor("#ffffff"))
    qp = QPainter(out)
    qp.setRenderHint(QPainter.RenderHint.Antialiasing)
    qp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    try:
        return _paint_sheet_focus_content(
            qp,
            out,
            project,
            catalog,
            sheet,
            plan,
            base_img=base_img,
            sheet_w_px=sheet_w_px,
            sheet_h_px=sheet_h_px,
            banner_h=banner_h,
            banner_layout=banner_layout,
            scale_px_mm=scale_px_mm,
            sheet_index=sheet_index,
            sheet_count=sheet_count,
            style=style,
            base_dir=base_dir,
        )
    finally:
        if qp.isActive():
            qp.end()


def _paint_sheet_focus_content(
    qp: QPainter,
    out: QImage,
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    plan: dict[str, Any],
    *,
    base_img: QImage,
    sheet_w_px: int,
    sheet_h_px: int,
    banner_h: int,
    banner_layout: DiagnosisBannerLayout | None = None,
    scale_px_mm: float,
    sheet_index: int,
    sheet_count: int,
    style: str,
    base_dir: Path | None,
) -> tuple[QImage, int, int]:
    mode = normalize_focus_mode(plan.get("mode"))
    spec = FOCUS_MODE_SPECS[mode]

    # Top diagnosis banner
    _draw_diagnosis_banner(
        qp,
        sheet_w_px,
        banner_h,
        plan,
        sheet_label=f"Sheet: {sheet.title or sheet.id}",
        background_label="Panel Layout Focus" if is_layout_sheet(sheet) else "Schematic Focus",
        layout=banner_layout,
    )

    qp.save()
    qp.translate(0.0, float(banner_h))

    if mode is FocusMode.NORMAL:
        qp.drawImage(0, 0, base_img)
    else:
        # Ghosted sheet body first, crisp frame & title block on top afterwards.
        qp.save()
        qp.setOpacity(spec.non_focus_opacity)
        qp.drawImage(0, 0, base_img)
        qp.restore()

        # Faint enclosure/furniture context on layout sheets.
        if is_layout_sheet(sheet) and sheet.enclosure is not None:
            qp.save()
            qp.setOpacity(spec.enclosure_opacity)
            qp.scale(scale_px_mm, scale_px_mm)
            enc_p = QtPainter(qp, print_paper=True)
            from panelcad.render.layout import (
                draw_enclosure,
                draw_rail,
                draw_tray,
                layout_label_avoid,
            )

            draw_enclosure(enc_p, sheet.enclosure, page_bounds=working_rect(sheet))
            enc_scale = float(sheet.enclosure.draw_scale or 1.0)
            rail_avoid = layout_label_avoid(sheet, catalog, "rail")
            tray_avoid = layout_label_avoid(sheet, catalog, "tray")
            qp.setOpacity(spec.furniture_opacity)
            for tray in sheet.trays:
                draw_tray(enc_p, tray, mm_scale=enc_scale, avoid=tray_avoid)
            for rail in sheet.rails:
                draw_rail(enc_p, rail, mm_scale=enc_scale, avoid=rail_avoid)
            qp.restore()

        # Crisp frame + title block regardless of isolation opacity.
        qp.save()
        qp.scale(scale_px_mm, scale_px_mm)
        frame_p = QtPainter(qp, print_paper=True)
        draw_sheet_chrome(frame_p, sheet, drawing_style=style, catalog=catalog, project=project, sheet_index=sheet_index)
        draw_title_block_only(
            frame_p, project, sheet, sheet_index=sheet_index, sheet_count=sheet_count, base_dir=base_dir, catalog=catalog
        )
        qp.restore()

    # Focused overlay (devices, wires, halos, terminal landings, callouts).
    layout_mode = is_layout_sheet(sheet)
    raw_sch = list(plan.get("schematic_devices") or [])
    if not layout_mode and raw_sch:
        devices_set = {t.casefold() for t in raw_sch}
    else:
        devices_set = {t.casefold() for t in expand_device_tags(list(plan.get("devices") or []))}
    suspect_set = {t.casefold() for t in expand_device_tags(list(plan.get("suspect_devices") or []))}
    wire_nums = {str(w) for w in plan.get("wires") or [] if w}
    wire_ids = {str(w) for w in plan.get("wire_ids") or [] if w}
    suspect_wires = {str(w) for w in plan.get("suspect_wires") or [] if w}

    tag_at: dict[str, tuple[float, float, str, float]] = {}
    elementary = False
    coil_style = getattr(project.title_block, "coil_style", "circle") or "circle"
    strip_labels: dict[str, Any] = {}
    if not layout_mode:
        tag_at, elementary = _resolve_schematic_tags(
            project, catalog, sheet, style=style, sheet_no=sheet_index + 1
        )
    else:
        from panelcad.render.layout import footprint_wire_note, legacy_footprint_wire_note, plan_terminal_labels

        strip_labels = plan_terminal_labels(sheet, catalog)

    qp.save()
    qp.scale(scale_px_mm, scale_px_mm)
    fg_p = QtPainter(qp, print_paper=True)

    # Focused wires
    focused_wire_rects_px: list[QRectF] = []
    if not layout_mode:
        routes = route_sheet_wires(sheet, catalog, project=project)
        for wire in sheet.wires:
            wn = str(wire.number or "").strip()
            wid = str(wire.id or "").strip()
            is_match = (wn and wn in wire_nums) or (wid and wid in wire_ids)
            is_fault = mode is FocusMode.FAULT_PATH and bool(wn and wn in suspect_wires)
            if not (is_match or is_fault):
                continue
            pts = routes.get(wire.id) or []
            if len(pts) < 2:
                continue
            focused_wire_rects_px.extend(
                _wire_segment_rects_px(
                    pts,
                    scale_px_mm,
                    pad_px=_wire_clearance_pad_px(scale_px_mm, is_fault=is_fault, layout_mode=False),
                )
            )
            path = QPainterPath()
            p0x, p0y = _pt_xy(pts[0])
            path.moveTo(p0x, p0y)
            for pt in pts[1:]:
                px, py = _pt_xy(pt)
                path.lineTo(px, py)
            col = _COLOR_FAULT if is_fault else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
            halo_col = QColor(col.red(), col.green(), col.blue(), 65)
            qp.setBrush(Qt.BrushStyle.NoBrush)
            halo_pen = QPen(halo_col, 2.5 if is_fault else 2.0)
            halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            halo_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            qp.setPen(halo_pen)
            qp.drawPath(path)
            core_pen = QPen(col, 1.05 if is_fault else 0.85)
            core_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            core_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            qp.setPen(core_pen)
            qp.drawPath(path)
    else:
        try:
            panel_routes = route_panel_wires(project, sheet_id=sheet.id, catalog=catalog)
        except (KeyError, ValueError):
            panel_routes = []
        for rt in panel_routes:
            wn = str(rt.wire_number or "").strip()
            wid = str(rt.wire_id or "").strip()
            is_match = (wn and wn in wire_nums) or (wid and wid in wire_ids)
            is_fault = mode is FocusMode.FAULT_PATH and bool(wn and wn in suspect_wires)
            if not (is_match or is_fault) or len(rt.points) < 2:
                continue
            focused_wire_rects_px.extend(
                _wire_segment_rects_px(
                    rt.points,
                    scale_px_mm,
                    pad_px=_wire_clearance_pad_px(scale_px_mm, is_fault=is_fault, layout_mode=True),
                )
            )
            path = QPainterPath()
            path.moveTo(rt.points[0][0], rt.points[0][1])
            for px, py in rt.points[1:]:
                path.lineTo(px, py)
            col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
            qp.setBrush(Qt.BrushStyle.NoBrush)
            qp.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 75), 3.0 if is_fault else 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            qp.drawPath(path)
            qp.setPen(QPen(col, 1.25 if is_fault else 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            qp.drawPath(path)

    # Focused devices redrawn crisp at full opacity + halo
    from panelcad.core.panels import schematic_location_caption, schematic_tag_text

    focused_boxes_px: list[tuple[str, QRectF, bool]] = []
    if not layout_mode:
        schematic_items: list[tuple[Any, Any, QRectF, QColor, bool, _SchematicTagSpec | None]] = []
        for comp in sheet.components:
            cid_cf = comp.id.casefold()
            is_fault = mode is FocusMode.FAULT_PATH and cid_cf in suspect_set
            is_match = cid_cf in devices_set or is_fault
            if not is_match:
                continue
            dev = catalog.get(comp.library_id)
            rect_mm = _component_sheet_rect(sheet, catalog, comp)
            pad = 2.4 if is_fault else 1.8
            halo_mm = rect_mm.adjusted(-pad, -pad, pad, pad)
            col = _COLOR_FAULT if is_fault else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
            tag_spec = _drawn_schematic_tag_spec(
                project,
                sheet,
                comp,
                dev,
                tag_at=tag_at,
                elementary=elementary,
            )
            schematic_items.append((comp, dev, halo_mm, col, is_fault, tag_spec))
            rect_px = QRectF(
                halo_mm.left() * scale_px_mm,
                halo_mm.top() * scale_px_mm,
                halo_mm.width() * scale_px_mm,
                halo_mm.height() * scale_px_mm,
            )
            focused_boxes_px.append((comp.id, rect_px, is_fault))

        # Pass 1: draw every highlight halo as a complete, continuous, closed rectangle
        # behind crisp foreground symbols and tags (no rectangular holes clipped in borders).
        qp.save()
        for _comp, _dev, halo_mm, col, is_fault, _tag_spec in schematic_items:
            qp.setPen(QPen(col, 0.9 if is_fault else 0.7))
            qp.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 34 if is_fault else 20)))
            qp.drawRect(halo_mm)
        qp.restore()

        # Pass 2: crisp foreground schematic symbols & resolved tags on top of all halos.
        if mode is not FocusMode.NORMAL:
            for comp, dev, _halo_mm, _col, _is_fault, _tag_spec in schematic_items:
                fg_p.set_fill(None)
                fg_p.set_stroke("#111111", 0.45)
                draw_device(
                    fg_p,
                    dev,
                    comp,
                    coil_style=coil_style,
                    ref_align="middle" if elementary else "start",
                    tag_at=tag_at.get(comp.id),
                    tag_text=schematic_tag_text(project, sheet, comp),
                    location_text=schematic_location_caption(project, sheet, comp),
                )

        # Pass 3: redraw colliding focused base tags on top of all halos in every mode
        # (including normal mode) with crisp dark ink and a thin glyph-following paper halo
        # so the characters read clearly while every highlight border stays continuous.
        halo_strokes = [
            (other_halo, 0.9 if other_fault else 0.7)
            for _oc, _od, other_halo, _ocol, other_fault, _ots in schematic_items
        ]
        for _comp, _dev, _halo_mm, _col, _is_fault, tag_spec in schematic_items:
            if tag_spec is None:
                continue
            if any(
                _halo_border_overlaps_rect(other_halo, stroke_w, tag_spec.box_mm)
                for other_halo, stroke_w in halo_strokes
            ):
                _draw_haloed_world_text(
                    qp,
                    tag_spec.x,
                    tag_spec.y,
                    tag_spec.text,
                    tag_spec.size_mm,
                    tag_spec.align,
                )
    else:
        for comp in sheet.components:
            cid_cf = comp.id.casefold()
            is_fault = mode is FocusMode.FAULT_PATH and cid_cf in suspect_set
            is_match = cid_cf in devices_set or is_fault
            if not is_match:
                continue
            dev = catalog.get(comp.library_id)
            rect_mm = _component_sheet_rect(sheet, catalog, comp)
            pad = 2.4 if is_fault else 1.8
            halo_mm = rect_mm.adjusted(-pad, -pad, pad, pad)
            col = _COLOR_FAULT if is_fault else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
            if mode is not FocusMode.NORMAL:
                draw_panel_device(
                    fg_p,
                    dev,
                    comp,
                    base_dir=base_dir,
                    wire_note=footprint_wire_note(project, comp.id),
                    legacy_wire_note=legacy_footprint_wire_note(project, comp.id),
                    strip_label=strip_labels.get(comp.id),
                )
            qp.save()
            qp.setPen(QPen(col, 0.9 if is_fault else 0.7))
            qp.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 34 if is_fault else 20)))
            qp.drawRect(halo_mm)
            qp.restore()
            rect_px = QRectF(
                halo_mm.left() * scale_px_mm,
                halo_mm.top() * scale_px_mm,
                halo_mm.width() * scale_px_mm,
                halo_mm.height() * scale_px_mm,
            )
            focused_boxes_px.append((comp.id, rect_px, is_fault))

    # Terminal landing rings on schematic sheets
    if not layout_mode and mode is not FocusMode.NORMAL:
        comp_by_cf = {comp.id.casefold(): comp for comp in sheet.components}
        seen_dots: set[tuple[str, str]] = set()
        for ep in plan.get("endpoints") or []:
            if not isinstance(ep, dict) or str(ep.get("sheet") or "") != sheet.id:
                continue
            ref = str(ep.get("ref") or "").strip()
            pin_id = str(ep.get("pin") or "").strip()
            if not ref or not pin_id:
                continue
            key = (ref.casefold(), pin_id.casefold())
            if key in seen_dots:
                continue
            comp = comp_by_cf.get(ref.casefold())
            if comp is None:
                continue
            try:
                dev = catalog.get(comp.library_id)
                pin_obj = resolve_pin(dev, comp, pin_id)
            except KeyError:
                continue
            seen_dots.add(key)
            px, py = pin_world(comp, pin_obj)
            col = _COLOR_FAULT if (mode is FocusMode.FAULT_PATH and ref.casefold() in suspect_set) else _COLOR_FOCUS
            qp.setPen(QPen(col, 0.55))
            qp.setBrush(QBrush(QColor("#ffffff")))
            qp.drawEllipse(QPointF(px, py), 1.45, 1.45)
            qp.setPen(Qt.PenStyle.NoPen)
            qp.setBrush(QBrush(col))
            qp.drawEllipse(QPointF(px, py), 0.7, 0.7)

    qp.restore()

    # Non-overlapping status pills for suspect/focused devices
    pill_font = _make_pill_font(scale_px_mm)
    if mode is not FocusMode.NORMAL:
        pill_fonts: dict[str, QFont] = {}
        placed_pills = _place_sheet_focus_pills(
            sheet,
            catalog,
            focused_boxes_px,
            sheet_w_px=sheet_w_px,
            sheet_h_px=sheet_h_px,
            scale_px_mm=scale_px_mm,
            pill_font=pill_font,
            tag_at=tag_at,
            focused_wire_rects_px=focused_wire_rects_px,
            pill_fonts_out=pill_fonts,
        )
        # Draw all leader ticks behind pills so a leader never cuts across another pill's label.
        for _tag, rpx, pill_rect, is_fault, _label in placed_pills:
            col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
            p_pill, p_halo = _leader_endpoints(pill_rect, rpx)
            if math.hypot(p_halo.x() - p_pill.x(), p_halo.y() - p_pill.y()) > 12.0:
                qp.save()
                qp.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 210), 1.8))
                qp.drawLine(p_pill, p_halo)
                qp.setPen(Qt.PenStyle.NoPen)
                qp.setBrush(QBrush(col))
                qp.drawEllipse(p_halo, 2.6, 2.6)
                qp.restore()
        for tag, _rpx, pill_rect, is_fault, label in placed_pills:
            col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
            _draw_pill_px(qp, pill_rect, label, col, pill_fonts.get(tag, pill_font))

    qp.restore()
    return out, out.width(), out.height()


def _load_taps_or_homography(taps_path: Path | None) -> tuple[list[dict[str, Any]] | None, Any]:
    if taps_path is None:
        return None, None
    raw = json.loads(taps_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw, None
    if isinstance(raw, dict):
        if "homography_mm_to_px" in raw:
            return None, raw["homography_mm_to_px"]
        if isinstance(raw.get("taps"), list):
            return raw["taps"], None
    raise ValueError(
        f"Registration file {taps_path.name} must contain a taps list, "
        '{"taps": [...]}, or {"homography_mm_to_px": [[...]]}'
    )


def _render_photo_focus_view(
    session: Any,
    sheet: Sheet,
    plan: dict[str, Any],
    *,
    photo_path: Path,
    taps_path: Path | None,
    lens_path: Path | None,
    hole_inset_mm: float,
    hole_dia_mm: float,
) -> tuple[QImage, int, int, dict[str, Any]]:
    import cv2
    import numpy as np

    from panelcad.camera_check.lens import load_lens_profile
    from panelcad.camera_check.render import _map_pts
    from panelcad.camera_check.service import _acquire_and_register
    from panelcad.camera_check.source import StillImageSource
    from panelcad.camera_check.spec import build_check_spec

    mode = normalize_focus_mode(plan.get("mode"))
    taps_list, direct_H = _load_taps_or_homography(taps_path)
    lens_profile = load_lens_profile(lens_path) if lens_path is not None else None
    source = StillImageSource(photo_path, lens_profile=lens_profile)

    if direct_H is not None:
        frame = source.acquire()
        work_img = frame.image_bgr.copy()
        spec = build_check_spec(
            session,
            sheet.id,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
            stage="after",
        )
        H = np.asarray(direct_H, dtype=np.float64).reshape(3, 3)
        reg_summary = {
            "ok": True,
            "method": "provided_homography",
            "quality": "provided",
            "uncertainty_mm": 0.0,
            "warnings": [],
        }
    else:
        spec, _frame, work_img, _lens_applied, _lens_name, reg, warnings = _acquire_and_register(
            session,
            sheet.id,
            source,
            taps=taps_list,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
        )
        if not reg.ok or reg.homography_mm_to_px is None:
            raise ValueError(f"Photo registration failed: {reg.reason or 'unknown error'}")
        H = np.asarray(reg.homography_mm_to_px, dtype=np.float64).reshape(3, 3)
        reg_summary = {
            "ok": True,
            "method": reg.method,
            "quality": reg.quality,
            "uncertainty_mm": reg.uncertainty_mm,
            "warnings": list(warnings),
        }

    orig_rgb = cv2.cvtColor(work_img, cv2.COLOR_BGR2RGB)
    img_h, img_w = orig_rgb.shape[:2]

    # Build dimmed/desaturated background for altered-reality spotlight effect.
    if mode is FocusMode.NORMAL:
        bg_rgb = orig_rgb.copy()
    else:
        gray = cv2.cvtColor(work_img, cv2.COLOR_BGR2GRAY)
        gray_rgb = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
        if mode is FocusMode.ISOLATE_CIRCUIT:
            bg_rgb = np.clip(gray_rgb.astype(np.float32) * 0.18 + 8.0, 0, 255).astype(np.uint8)
        else:
            blend = cv2.addWeighted(orig_rgb, 0.28, gray_rgb, 0.72, 0.0)
            bg_rgb = np.clip(blend.astype(np.float32) * 0.42 + 6.0, 0, 255).astype(np.uint8)

    devices_set = {t.casefold() for t in expand_device_tags(list(plan.get("devices") or []))}
    suspect_set = {t.casefold() for t in expand_device_tags(list(plan.get("suspect_devices") or []))}
    wire_nums = {str(w) for w in plan.get("wires") or [] if w}
    wire_ids = {str(w) for w in plan.get("wire_ids") or [] if w}
    suspect_wires = {str(w) for w in plan.get("suspect_wires") or [] if w}

    # Restore crisp full-brightness photo pixels inside focused device polygons.
    spotlight_items: list[tuple[Any, np.ndarray, bool]] = []
    mask = np.zeros((img_h, img_w), dtype=np.uint8)
    for dev_spec in spec.devices:
        tag_cf = dev_spec.ref.casefold()
        is_fault = mode is FocusMode.FAULT_PATH and tag_cf in suspect_set
        is_match = tag_cf in devices_set or is_fault
        if not is_match:
            continue
        corners_mm = [
            (dev_spec.x_mm, dev_spec.y_mm),
            (dev_spec.x_mm + dev_spec.width_mm, dev_spec.y_mm),
            (dev_spec.x_mm + dev_spec.width_mm, dev_spec.y_mm + dev_spec.height_mm),
            (dev_spec.x_mm, dev_spec.y_mm + dev_spec.height_mm),
        ]
        poly = np.round(_map_pts(H, corners_mm, 1.0, 0)).astype(np.int32)
        cv2.fillPoly(mask, [poly], 255)
        spotlight_items.append((dev_spec, poly, is_fault))

    comp_rgb = np.where(mask[:, :, None] > 0, orig_rgb, bg_rgb)
    # Convert numpy RGB buffer cleanly into QImage (copying bytes).
    photo_qimg = QImage(
        comp_rgb.data,
        img_w,
        img_h,
        int(comp_rgb.strides[0]),
        QImage.Format.Format_RGB888,
    ).copy()

    sheet_label = f"Sheet: {sheet.title or sheet.id}"
    background_label = f"Photo Overlay ({photo_path.name})"
    banner_layout = layout_diagnosis_banner(
        img_w,
        plan,
        sheet_label=sheet_label,
        background_label=background_label,
        height_ratio=0.085,
    )
    banner_h = banner_layout.banner_h
    out = QImage(img_w, img_h + banner_h, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(QColor("#0f172a"))

    qp = QPainter(out)
    qp.setRenderHint(QPainter.RenderHint.Antialiasing)
    qp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    _draw_diagnosis_banner(
        qp,
        img_w,
        banner_h,
        plan,
        sheet_label=sheet_label,
        background_label=background_label,
        height_ratio=0.085,
        layout=banner_layout,
    )
    qp.save()
    qp.translate(0.0, float(banner_h))
    qp.drawImage(0, 0, photo_qimg)

    # Project faint backplate border + rails onto photo for spatial grounding.
    bp_pts = _map_pts(
        H,
        [
            (0.0, 0.0),
            (spec.plate_width_mm, 0.0),
            (spec.plate_width_mm, spec.plate_height_mm),
            (0.0, spec.plate_height_mm),
        ],
        1.0,
        0,
    )
    bp_poly = QPainterPath()
    bp_poly.moveTo(float(bp_pts[0, 0]), float(bp_pts[0, 1]))
    for pt in bp_pts[1:]:
        bp_poly.lineTo(float(pt[0]), float(pt[1]))
    bp_poly.closeSubpath()
    qp.setBrush(Qt.BrushStyle.NoBrush)
    qp.setPen(QPen(QColor(56, 189, 248, 120), 2.0, Qt.PenStyle.DashLine))
    qp.drawPath(bp_poly)

    # Project traced backpanel wire routes onto photo.
    enc = sheet.enclosure
    if enc is not None:
        draw_scale = float(enc.draw_scale) if enc.draw_scale and enc.draw_scale > 1e-12 else 1.0
        bp_left, bp_top, _bp_right, _bp_bottom = backplate_sheet_bounds(enc)
        try:
            panel_routes = route_panel_wires(session.project, sheet_id=sheet.id, catalog=session.catalog)
        except (KeyError, ValueError):
            panel_routes = []
        for rt in panel_routes:
            wn = str(rt.wire_number or "").strip()
            wid = str(rt.wire_id or "").strip()
            is_match = (wn and wn in wire_nums) or (wid and wid in wire_ids)
            is_fault = mode is FocusMode.FAULT_PATH and bool(wn and wn in suspect_wires)
            if not (is_match or is_fault) or len(rt.points) < 2:
                continue
            pts_mm = [((x - bp_left) / draw_scale, (y - bp_top) / draw_scale) for x, y in rt.points]
            pts_px = _map_pts(H, pts_mm, 1.0, 0)
            path = QPainterPath()
            path.moveTo(float(pts_px[0, 0]), float(pts_px[0, 1]))
            for pt in pts_px[1:]:
                path.lineTo(float(pt[0]), float(pt[1]))
            col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
            qp.setPen(
                QPen(
                    QColor(col.red(), col.green(), col.blue(), 110),
                    9.0 if is_fault else 7.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            qp.drawPath(path)
            qp.setPen(
                QPen(
                    col,
                    3.6 if is_fault else 2.8,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            qp.drawPath(path)

    # Device borders and non-overlapping callout pills.
    pill_font = _make_font(max(13, int(round(img_w * 0.0105))), bold=True)
    fm_p = QFontMetricsF(pill_font)
    occupied: list[QRectF] = []
    photo_bounds = QRectF(8.0, 8.0, img_w - 16.0, img_h - 16.0)
    ordered = sorted(spotlight_items, key=lambda row: (0 if row[2] else 1, row[0].ref))
    for dev_spec, poly, is_fault in ordered:
        col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
        path = QPainterPath()
        path.moveTo(float(poly[0, 0]), float(poly[0, 1]))
        for pt in poly[1:]:
            path.lineTo(float(pt[0]), float(pt[1]))
        path.closeSubpath()
        qp.setPen(QPen(col, 4.0 if is_fault else 3.0))
        qp.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 26 if is_fault else 14)))
        qp.drawPath(path)

        tag_txt = f"{dev_spec.ref} · SUSPECT" if is_fault else f"{dev_spec.ref} · FOCUS"
        pw_px = fm_p.horizontalAdvance(tag_txt) + 18.0
        ph_px = fm_p.height() + 8.0
        cx = float(poly[:, 0].mean())
        top_y = float(poly[:, 1].min())
        pill_rect = _place_pill_rect(
            cx - pw_px / 2.0,
            top_y - ph_px - 8.0,
            pw_px,
            ph_px,
            photo_bounds,
            occupied,
        )
        _draw_pill_px(qp, pill_rect, tag_txt, col, pill_font)

    qp.restore()
    qp.end()
    return out, out.width(), out.height(), reg_summary


def render_focus_view(
    session: Any,
    out_path: Path | str,
    *,
    kind: str,
    target: str,
    mode: FocusMode | str = FocusMode.DIM_OTHERS,
    sheet_id: str = "",
    symptom: str = "",
    readings: list[dict[str, Any]] | None = None,
    photo_path: Path | str | None = None,
    taps_path: Path | str | None = None,
    lens_path: Path | str | None = None,
    hole_inset_mm: float = 21.46,
    hole_dia_mm: float = 19.05,
    dpi: int = 200,
) -> dict[str, Any]:
    """Render an altered-reality focus view PNG and return its JSON summary."""

    ensure_qt_app()
    dest = Path(out_path)
    chosen_sheet_id = str(sheet_id or "").strip()
    if photo_path is not None and not chosen_sheet_id:
        layout_sheet = next(
            (s for s in session.project.sheets if is_layout_sheet(s) and s.enclosure is not None),
            None,
        )
        if layout_sheet is None:
            raise ValueError("Project has no panel_layout sheet with an enclosure for photo overlay.")
        chosen_sheet_id = layout_sheet.id

    plan = build_focus_plan(
        session.project,
        session.catalog,
        kind=kind,
        target=target,
        sheet_id=chosen_sheet_id,
        symptom=symptom,
        readings=readings,
        mode=mode,
    )
    target_sheet = session.project.sheet(plan["sheet_id"]) if plan["sheet_id"] else session.sheet()
    base_dir = Path(session.path).parent if getattr(session, "path", None) else None

    reg_summary: dict[str, Any] | None = None
    if photo_path is not None:
        img, width_px, height_px, reg_summary = _render_photo_focus_view(
            session,
            target_sheet,
            plan,
            photo_path=Path(photo_path),
            taps_path=Path(taps_path) if taps_path is not None else None,
            lens_path=Path(lens_path) if lens_path is not None else None,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
        )
        background = "photo_overlay"
    else:
        img, width_px, height_px = _render_sheet_focus_view(
            session.project,
            session.catalog,
            target_sheet,
            plan,
            dpi=dpi,
            base_dir=base_dir,
        )
        background = "panel_layout" if is_layout_sheet(target_sheet) else "schematic"

    saved = _atomic_save_png(img, dest)
    diag = plan["diagnosis"]
    summary: dict[str, Any] = {
        "ok": True,
        "mode": plan["mode"],
        "mode_label": plan["mode_label"],
        "background": background,
        "sheet": target_sheet.id,
        "kind": plan["kind"],
        "target": plan["target"],
        "selected": plan["selected"],
        "symptom": diag.get("symptom", UNKNOWN_TEXT),
        "symptom_title": diag.get("symptom_title", UNKNOWN_TEXT),
        "focused_devices": list(plan["devices"]),
        "focused_wires": list(plan["wires"]),
        "suspect_devices": list(plan["suspect_devices"]),
        "suspect_wires": list(plan["suspect_wires"]),
        "endpoints": [str(ep.get("display") or "") for ep in plan["endpoints"] if isinstance(ep, dict)],
        "terminals": list(plan["terminals"]),
        "fault_callout": plan["fault_callout"],
        "diagnosis": diag,
        "output_path": str(saved),
        "width_px": int(width_px),
        "height_px": int(height_px),
        "size_bytes": int(saved.stat().st_size),
    }
    if reg_summary is not None:
        summary["registration"] = reg_summary
    return summary
