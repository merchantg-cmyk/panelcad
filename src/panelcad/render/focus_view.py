"""Headless altered-reality Focus View PNG renderer.

Supports both CAD sheets (schematic, panel_layout, door_layout, io) and
registered physical panel photos (via ``panelcad.camera_check``). Renders a
crisp dimmed/isolated background, high-contrast traced devices and wire paths,
terminal landing rings, non-overlapping callout labels, and a dark-slate Fault
Diagnosis Banner showing normal logic, likely fault cause, and first meter test
point.
"""

from __future__ import annotations

import json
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
)
from panelcad.render.wiring import route_sheet_wires

_BANNER_BG = QColor("#0f172a")
_BANNER_BORDER = QColor("#334155")
_TEXT_PRIMARY = QColor("#f8fafc")
_TEXT_SECONDARY = QColor("#cbd5e1")
_COLOR_FOCUS = QColor("#0284c7")
_COLOR_FAULT = QColor("#dc2626")
_COLOR_NORMAL = QColor("#2563eb")


def _clip_line(text: str, max_chars: int = 128) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_chars:
        return clean
    return clean[: max_chars - 1].rstrip() + "…"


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


def _make_font(pixel_size: int, *, bold: bool = False) -> QFont:
    font = QFont(_font_family())
    font.setPixelSize(max(10, int(pixel_size)))
    font.setBold(bold)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def _draw_diagnosis_banner(
    painter: QPainter,
    width_px: int,
    banner_h: int,
    plan: dict[str, Any],
    *,
    sheet_label: str,
    background_label: str,
) -> None:
    mode = normalize_focus_mode(plan.get("mode"))
    spec = FOCUS_MODE_SPECS[mode]
    diag = dict(plan.get("diagnosis") or {})

    painter.save()
    painter.fillRect(0, 0, width_px, banner_h, _BANNER_BG)
    painter.setPen(QPen(_BANNER_BORDER, 2))
    painter.drawLine(0, banner_h - 1, width_px, banner_h - 1)

    badge_color = (
        _COLOR_FAULT
        if mode is FocusMode.FAULT_PATH
        else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
    )
    badge_text = spec.label.upper()
    badge_font = _make_font(max(18, int(banner_h * 0.17)), bold=True)
    fm_b = QFontMetricsF(badge_font)
    badge_w = max(140.0, fm_b.horizontalAdvance(badge_text) + 34.0)
    badge_h = max(40.0, banner_h * 0.36)
    badge_rect = QRectF(20.0, (banner_h - badge_h) / 2.0, badge_w, badge_h)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(badge_color))
    painter.drawRoundedRect(badge_rect, 8.0, 8.0)
    painter.setPen(QColor("#ffffff"))
    painter.setFont(badge_font)
    painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter), badge_text)

    tx = badge_rect.right() + 22.0
    max_tw = max(200.0, width_px - tx - 22.0)

    title_font = _make_font(max(18, int(banner_h * 0.165)), bold=True)
    body_font = _make_font(max(13, int(banner_h * 0.115)), bold=False)

    def _fit(font: QFont, text: str) -> str:
        fm = QFontMetricsF(font)
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, max_tw)

    line1 = f"{plan.get('banner_title') or plan.get('selected') or UNKNOWN_TEXT}   |   {sheet_label}   |   {background_label}"
    line2 = f"Normal logic: {diag.get('normal_logic') or UNKNOWN_TEXT}"
    symptom_title = diag.get("symptom_title") or UNKNOWN_TEXT
    likely_fault = diag.get("likely_fault") or UNKNOWN_TEXT
    line3 = f"What went wrong ({symptom_title}): {likely_fault}"

    tps = list(diag.get("test_points") or [])
    if tps:
        tp = tps[0]
        dev = tp.get("device") or UNKNOWN_TEXT
        term = tp.get("terminal") or ""
        wire = tp.get("wire") or ""
        loc = f"{dev}.{term}" if term and term != UNKNOWN_TEXT else dev
        if wire and wire != UNKNOWN_TEXT:
            loc = f"{loc} (wire {wire})"
        line4 = (
            f"First check [{tp.get('energized') or UNKNOWN_TEXT}]: {loc}  |  "
            f"Leads: {tp.get('meter_leads') or UNKNOWN_TEXT}  |  "
            f"Expected: {tp.get('expected') or UNKNOWN_TEXT}"
        )
    else:
        line4 = f"First check: {UNKNOWN_TEXT}"

    y1 = banner_h * 0.25
    y2 = banner_h * 0.49
    y3 = banner_h * 0.70
    y4 = banner_h * 0.89

    painter.setFont(title_font)
    painter.setPen(_TEXT_PRIMARY)
    painter.drawText(QPointF(tx, y1), _fit(title_font, line1))

    painter.setFont(body_font)
    painter.setPen(_TEXT_SECONDARY)
    painter.drawText(QPointF(tx, y2), _fit(body_font, line2))

    painter.setPen(QColor("#fca5a5") if mode is FocusMode.FAULT_PATH else _TEXT_PRIMARY)
    painter.drawText(QPointF(tx, y3), _fit(body_font, line3))

    painter.setPen(QColor("#7dd3fc"))
    painter.drawText(QPointF(tx, y4), _fit(body_font, line4))
    painter.restore()


def _place_pill_rect(
    preferred_x: float,
    preferred_y: float,
    pill_w: float,
    pill_h: float,
    bounds: QRectF,
    occupied: list[QRectF],
) -> QRectF:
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
    best = QRectF(preferred_x, preferred_y, pill_w, pill_h)
    best_pen = 1e12
    for dx, dy in offsets:
        cand = QRectF(preferred_x + dx, preferred_y + dy, pill_w, pill_h)
        sx = 0.0
        sy = 0.0
        if cand.left() < bounds.left() + 6.0:
            sx = bounds.left() + 6.0 - cand.left()
        elif cand.right() > bounds.right() - 6.0:
            sx = bounds.right() - 6.0 - cand.right()
        if cand.top() < bounds.top() + 6.0:
            sy = bounds.top() + 6.0 - cand.top()
        elif cand.bottom() > bounds.bottom() - 6.0:
            sy = bounds.bottom() - 6.0 - cand.bottom()
        cand.translate(sx, sy)
        pen = 0.0
        for occ in occupied:
            if cand.intersects(occ):
                inter = cand.intersected(occ)
                pen += inter.width() * inter.height()
        if pen < best_pen:
            best_pen = pen
            best = cand
            if pen == 0.0:
                break
    occupied.append(best)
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


def _component_ref_label_rect(catalog: Catalog, comp) -> QRectF | None:
    dev = catalog.get(comp.library_id)
    ref_loc = device_ref_layout(dev, comp, ref_align="start")
    if ref_loc is None:
        return None
    rx, ry, ralign, rsize = ref_loc
    tbox = text_box(rx, ry, comp.id, rsize, ralign)
    if tbox is None:
        return None
    return QRectF(tbox[0], tbox[1], tbox[2] - tbox[0], tbox[3] - tbox[1])


def _place_sheet_focus_pills(
    sheet: Sheet,
    catalog: Catalog,
    focused_boxes_px: list[tuple[str, QRectF, bool]],
    *,
    sheet_w_px: int,
    sheet_h_px: int,
    scale_px_mm: float,
    pill_font: QFont,
) -> list[tuple[str, QRectF, QRectF, bool, str]]:
    layout_mode = is_layout_sheet(sheet)
    fm_p = QFontMetricsF(pill_font)
    occupied: list[QRectF] = []
    sheet_bounds_px = QRectF(8.0, 8.0, sheet_w_px - 16.0, sheet_h_px - 16.0)
    # Keep pills off the title block, every component symbol, focused halo, and ref label.
    tb_x, tb_y, tb_w, tb_h = title_block_rect(sheet)
    occupied.append(
        QRectF(
            tb_x * scale_px_mm,
            tb_y * scale_px_mm,
            tb_w * scale_px_mm,
            tb_h * scale_px_mm,
        ).adjusted(-4.0, -4.0, 4.0, 4.0)
    )
    for _tag, rpx, _is_fault in focused_boxes_px:
        occupied.append(rpx.adjusted(-4.0, -4.0, 4.0, 4.0))
    for comp in sheet.components:
        rmm = _component_sheet_rect(sheet, catalog, comp)
        occupied.append(
            QRectF(
                rmm.left() * scale_px_mm,
                rmm.top() * scale_px_mm,
                rmm.width() * scale_px_mm,
                rmm.height() * scale_px_mm,
            ).adjusted(-2.0, -2.0, 2.0, 2.0)
        )
        if not layout_mode:
            ref_mm = _component_ref_label_rect(catalog, comp)
            if ref_mm is not None:
                occupied.append(
                    QRectF(
                        ref_mm.left() * scale_px_mm,
                        ref_mm.top() * scale_px_mm,
                        ref_mm.width() * scale_px_mm,
                        ref_mm.height() * scale_px_mm,
                    ).adjusted(-6.0, -6.0, 6.0, 6.0)
                )
    # Place fault pills first so they claim optimal positions.
    ordered = sorted(focused_boxes_px, key=lambda row: (0 if row[2] else 1, row[0]))
    placed: list[tuple[str, QRectF, QRectF, bool, str]] = []
    for tag, rpx, is_fault in ordered:
        label = f"{tag} · SUSPECT" if is_fault else f"{tag} · FOCUS"
        pw_px = fm_p.horizontalAdvance(label) + 18.0
        ph_px = fm_p.height() + 8.0
        pill_rect = _place_pill_rect(
            rpx.center().x() - pw_px / 2.0,
            rpx.top() - ph_px - (18.0 if not layout_mode else 10.0),
            pw_px,
            ph_px,
            sheet_bounds_px,
            occupied,
        )
        placed.append((tag, rpx, pill_rect, is_fault, label))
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

        style = sheet_drawing_style(sheet, project)
        draw_sheet_body(
            painter,
            sheet,
            catalog,
            base_dir=base_dir,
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
    banner_h = max(124, min(168, int(round(sheet_w_px * 0.068))))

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
            from panelcad.render.layout import draw_enclosure, draw_rail, draw_tray

            draw_enclosure(enc_p, sheet.enclosure)
            enc_scale = float(sheet.enclosure.draw_scale or 1.0)
            qp.setOpacity(spec.furniture_opacity)
            for tray in sheet.trays:
                draw_tray(enc_p, tray, mm_scale=enc_scale)
            for rail in sheet.rails:
                draw_rail(enc_p, rail, mm_scale=enc_scale)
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

    qp.save()
    qp.scale(scale_px_mm, scale_px_mm)
    fg_p = QtPainter(qp, print_paper=True)

    # Focused wires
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
    focused_boxes_px: list[tuple[str, QRectF, bool]] = []
    for comp in sheet.components:
        cid_cf = comp.id.casefold()
        is_fault = mode is FocusMode.FAULT_PATH and cid_cf in suspect_set
        is_match = cid_cf in devices_set or is_fault
        if not is_match:
            continue
        dev = catalog.get(comp.library_id)
        if mode is not FocusMode.NORMAL:
            if layout_mode:
                draw_panel_device(fg_p, dev, comp, base_dir=base_dir)
            else:
                draw_device(fg_p, dev, comp, ref_align="start")
        rect_mm = _component_sheet_rect(sheet, catalog, comp)
        pad = 2.4 if is_fault else 1.8
        halo_mm = rect_mm.adjusted(-pad, -pad, pad, pad)
        col = _COLOR_FAULT if is_fault else (_COLOR_NORMAL if mode is FocusMode.NORMAL else _COLOR_FOCUS)
        qp.setPen(QPen(col, 0.9 if is_fault else 0.7))
        qp.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 34 if is_fault else 20)))
        qp.drawRect(halo_mm)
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
    pill_font = _make_font(max(13, int(round(sheet_w_px * 0.0082))), bold=True)
    if mode is not FocusMode.NORMAL:
        placed_pills = _place_sheet_focus_pills(
            sheet,
            catalog,
            focused_boxes_px,
            sheet_w_px=sheet_w_px,
            sheet_h_px=sheet_h_px,
            scale_px_mm=scale_px_mm,
            pill_font=pill_font,
        )
        for _tag, rpx, pill_rect, is_fault, label in placed_pills:
            col = _COLOR_FAULT if is_fault else _COLOR_FOCUS
            # Draw a subtle leader tick if the pill was pushed clear of the halo.
            pc = pill_rect.center()
            hx = max(rpx.left(), min(pc.x(), rpx.right()))
            hy = max(rpx.top(), min(pc.y(), rpx.bottom()))
            px_edge = max(pill_rect.left(), min(hx, pill_rect.right()))
            py_edge = max(pill_rect.top(), min(hy, pill_rect.bottom()))
            if ((hx - px_edge) ** 2 + (hy - py_edge) ** 2) ** 0.5 > 12.0:
                qp.save()
                qp.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 190), 1.5))
                qp.drawLine(QPointF(px_edge, py_edge), QPointF(hx, hy))
                qp.restore()
            _draw_pill_px(qp, pill_rect, label, col, pill_font)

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

    banner_h = max(124, min(168, int(round(img_w * 0.085))))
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
        sheet_label=f"Sheet: {sheet.title or sheet.id}",
        background_label=f"Photo Overlay ({photo_path.name})",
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
