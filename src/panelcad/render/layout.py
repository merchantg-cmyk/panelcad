"""Draw panel_layout / door_layout sheets: enclosure, DIN rails, footprints."""

from __future__ import annotations

from pathlib import Path

from dataclasses import dataclass

from panelcad.core.layout import (
    NAME_STRIP_MM,
    RAIL_HEIGHT_MM,
    enclosure_drawn_size,
    footprint_size,
    format_draw_ratio,
    heading_rect,
    legend_plate_rect,
    legend_text_size,
    rail_aabb,
    rail_height,
    rects_overlap,
    tray_aabb,
)
from panelcad.library.panel import display_footprint_size, effective_footprint
from panelcad.core.models import Component, Device, Enclosure, Rail, Sheet, WireTray
from panelcad.library.catalog import Catalog
from panelcad.render.painter import Painter
from panelcad.render.panel_silhouettes import (
    FINE_LW,
    INK_DETAIL,
    INK_FINE,
    INK_OUTLINE,
    body_fill_for,
    draw_cad_footprint,
    draw_category_silhouette,
    draw_operator_silhouette,
    draw_overall_dimensions,
    resolve_part_footprint_draw,
    silhouette_label_band,
)
from panelcad.render.titleblock import resolve_logo

_FILL = {
    "protection": "#eef0f3",
    "switching": "#edf1f5",
    "control": "#e9eef2",
    "power": "#edf0f3",
    "operator": "#e9edf1",
    "hmi": "#dce2e8",
    "plc": "#e9eef2",
    "drive": "#e6eaef",
    "terminal": "#eef1f4",
    "load": "#eeeeee",
}


def _fill_for(device: Device) -> str:
    return body_fill_for(device)


def _on_screen(painter: Painter) -> bool:
    return getattr(painter, "qp", None) is not None and not getattr(painter, "_print_paper", True)


def _screen_scale(painter: Painter) -> float | None:
    """Pixels per millimetre, or None on a print painter."""

    if not _on_screen(painter):
        return None
    try:
        scale = abs(float(painter.qp.transform().m11()))
    except (AttributeError, TypeError, ValueError):
        return None
    return scale or None


def _draw_mounting_hole(painter: Painter, cx: float, cy: float, r: float) -> None:
    """Corner mounting hole with subtle crosshair center marks."""
    if r < 0.35:
        return
    painter.set_fill("#ffffff" if not _on_screen(painter) else None)
    painter.set_stroke(INK_DETAIL, 0.22)
    painter.circle(cx, cy, r)
    painter.set_fill(None)
    painter.set_stroke(INK_FINE, 0.14)
    tick = r * 1.45
    painter.line(cx - tick, cy, cx + tick, cy)
    painter.line(cx, cy - tick, cx, cy + tick)


def draw_enclosure(
    painter: Painter,
    enc: Enclosure,
    *,
    page_bounds: tuple[float, float, float, float] | None = None,
) -> None:
    dw, dh, scale = enclosure_drawn_size(enc)
    on_screen = _on_screen(painter)
    painter.set_layer("OUTLINE")
    label_color = None
    dim_color = "#38414b"
    if on_screen:
        from panelcad.theme import canvas_hex, get_canvas

        mode = get_canvas()
        painter.set_fill(canvas_hex("enclosure_backplate", mode))
        painter.set_stroke(canvas_hex("enclosure_wall", mode), 0.75)
        label_color = canvas_hex("ink", mode)
        dim_color = canvas_hex("ink", mode)
    else:
        painter.set_fill("#f3f1ea")
        painter.set_stroke("#1e2329", 0.75)
    # Outer enclosure wall (heaviest weight in hierarchy)
    painter.rect(enc.x, enc.y, dw, dh)

    # Inner enclosure flange line (tight so top header strip stays completely clear)
    flange = min(1.0, max(0.55, min(dw, dh) * 0.005))
    painter.set_fill(None)
    painter.set_stroke("#7a838e", 0.16)
    if dw > flange * 6.0 and dh > flange * 6.0:
        painter.rect(enc.x + flange, enc.y + flange, dw - 2.0 * flange, dh - 2.0 * flange)

    panel_w = float(getattr(enc, "panel_width_mm", 0.0) or 0.0) * scale
    panel_h = float(getattr(enc, "panel_height_mm", 0.0) or 0.0) * scale
    has_subpanel = (
        panel_w > 1.0 and panel_h > 1.0 and (panel_w < dw - 0.5 or panel_h < dh - 0.5)
    )
    if has_subpanel:
        # Subpanel / backplate at true size, centered inside the enclosure.
        sx = enc.x + (dw - panel_w) / 2.0
        sy = enc.y + (dh - panel_h) / 2.0
        painter.set_fill("#faf9f5" if not on_screen else None)
        painter.set_stroke("#2c3238", 0.55)
        painter.rect(sx, sy, panel_w, panel_h)
        # Subtle usable-area line inset inside subpanel
        u_ins = min(3.2, max(1.0, min(panel_w, panel_h) * 0.018))
        painter.set_fill(None)
        painter.set_stroke("#9aa3ad", 0.16)
        if panel_w > u_ins * 4.0 and panel_h > u_ins * 4.0:
            painter.rect(sx + u_ins, sy + u_ins, panel_w - 2.0 * u_ins, panel_h - 2.0 * u_ins)
        # Corner mounting studs / holes on subpanel
        mh_ins = min(4.0, max(1.8, min(panel_w, panel_h) * 0.025))
        mh_r = min(1.4, max(0.55, min(panel_w, panel_h) * 0.006))
        for cx, cy in (
            (sx + mh_ins, sy + mh_ins),
            (sx + panel_w - mh_ins, sy + mh_ins),
            (sx + mh_ins, sy + panel_h - mh_ins),
            (sx + panel_w - mh_ins, sy + panel_h - mh_ins),
        ):
            _draw_mounting_hole(painter, cx, cy, mh_r)
    elif dw >= 30.0 and dh >= 30.0:
        # Unfilled usable-area inset + corner mounting holes (preserves center fill sample)
        u_ins = min(4.0, max(1.8, min(dw, dh) * 0.022))
        painter.set_fill(None)
        painter.set_stroke("#9aa3ad", 0.16)
        painter.rect(enc.x + u_ins, enc.y + u_ins, dw - 2.0 * u_ins, dh - 2.0 * u_ins)
        mh_ins = min(3.5, max(1.6, min(dw, dh) * 0.02))
        mh_r = min(1.2, max(0.5, min(dw, dh) * 0.0055))
        for cx, cy in (
            (enc.x + mh_ins, enc.y + mh_ins),
            (enc.x + dw - mh_ins, enc.y + mh_ins),
            (enc.x + mh_ins, enc.y + dh - mh_ins),
            (enc.x + dw - mh_ins, enc.y + dh - mh_ins),
        ):
            _draw_mounting_hole(painter, cx, cy, mh_r)

    # Overall dimension arrows (width above, height right)
    draw_overall_dimensions(
        painter,
        enc.x,
        enc.y,
        dw,
        dh,
        float(enc.width_mm),
        float(enc.height_mm),
        page_bounds=page_bounds,
        color=dim_color,
    )

    painter.set_fill(None)
    painter.set_layer("TEXT")
    label = enc.name or f"{enc.width_mm:.0f} × {enc.height_mm:.0f} × {enc.depth_mm:.0f} mm"
    if scale < 0.999 and not painter.layout_is_true_scale():
        label = f"{label}  (drawn {format_draw_ratio(scale)})"
    strip = NAME_STRIP_MM * scale
    extras = {"color": label_color} if label_color and hasattr(painter, "qp") else {}
    txt_size = min(2.8, max(1.85, strip * 0.36))
    text_y = enc.y + max(3.6, min(5.4, strip * 0.66))
    # Ensure text top sits cleanly below the inner flange line
    text_y = max(text_y, enc.y + flange + txt_size + 0.6)
    # Keep header neatly clipped to enclosure inner width
    max_lbl_w = max(20.0, dw - 8.0)
    shown_lbl = _clip_line(label, max_lbl_w, txt_size) or label
    try:
        painter.text(
            enc.x + 3.5,
            text_y,
            shown_lbl,
            txt_size,
            align="start",
            bold=True,
            **extras,
        )
    except TypeError:
        painter.text(enc.x + 3.5, text_y, shown_lbl, txt_size, align="start", **extras)


def _tray_label_mm(painter: Painter, nominal: float) -> float:
    """Keep a duct label at least ~10 px on screen. Print stays at the millimetre size."""

    scale = _screen_scale(painter)
    if scale is None:
        return nominal
    return max(nominal, min(6.0, 10.0 / scale))


def draw_tray(
    painter: Painter,
    tray: WireTray,
    mm_scale: float = 1.0,
    avoid: list[tuple[float, float, float, float]] | None = None,
) -> None:
    """Slotted wiring duct with side fingers, slot recesses, and central snap cover band.

    Uses only set_layer/set_fill/set_stroke/rect/line/text so minimal painters work.
    """
    painter.set_layer("DUCT")
    on_screen = getattr(painter, "qp", None) is not None and not getattr(painter, "_print_paper", True)
    label_color = None
    slot_color = "#7a838d"
    cover_color = "#8c95a0"
    finger_fill = "#cfd5dc"
    if on_screen:
        from panelcad.theme import canvas_hex, get_canvas

        mode = get_canvas()
        painter.set_fill(canvas_hex("enclosure_duct", mode))
        painter.set_stroke(canvas_hex("enclosure_duct_edge", mode), 0.40)
        if mode == "dark":
            label_color = canvas_hex("ink", "dark")
            slot_color = "#68707c"
            cover_color = "#767f8c"
            finger_fill = "#3f4550"
    else:
        painter.set_fill("#e3e7ec")
        painter.set_stroke("#495057", 0.40)

    tw = float(tray.width_mm)
    tl = float(tray.length_mm)
    finger_d = max(1.6, min(tw * 0.23, 5.2))
    scale = mm_scale if mm_scale > 1e-9 else 1.0
    pitch = max(3.6, min(8.0, 9.0 * scale))
    slot_w = pitch * 0.38

    if tray.orientation == "v":
        # Outer duct body
        painter.rect(tray.x, tray.y, tw, tl)
        # Side finger ribs along left & right walls (leaving central cover band clean)
        painter.set_fill(finger_fill)
        painter.set_stroke(slot_color, 0.16)
        y = tray.y + 2.0
        while y + slot_w < tray.y + tl - 1.5:
            painter.rect(tray.x + 0.25, y, finger_d - 0.25, slot_w)
            painter.rect(tray.x + tw - finger_d, y, finger_d - 0.25, slot_w)
            y += pitch
        # Longitudinal cover seam lines framing the unobstructed label channel
        painter.set_fill(None)
        painter.set_stroke(cover_color, 0.22)
        painter.line(tray.x + finger_d, tray.y, tray.x + finger_d, tray.y + tl)
        painter.line(tray.x + tw - finger_d, tray.y, tray.x + tw - finger_d, tray.y + tl)
    else:
        painter.rect(tray.x, tray.y, tl, tw)
        painter.set_fill(finger_fill)
        painter.set_stroke(slot_color, 0.16)
        x = tray.x + 2.0
        while x + slot_w < tray.x + tl - 1.5:
            painter.rect(x, tray.y + 0.25, slot_w, finger_d - 0.25)
            painter.rect(x, tray.y + tw - finger_d, slot_w, finger_d - 0.25)
            x += pitch
        painter.set_fill(None)
        painter.set_stroke(cover_color, 0.22)
        painter.line(tray.x, tray.y + finger_d, tray.x + tl, tray.y + finger_d)
        painter.line(tray.x, tray.y + tw - finger_d, tray.x + tl, tray.y + tw - finger_d)

    label = plan_tray_label(tray, mm_scale, avoid or [])
    painter.set_layer("TEXT")
    size = _tray_label_mm(painter, label.size) if on_screen else label.size
    painter.text(
        label.x,
        label.y,
        label.text,
        size,
        align=label.align,
        rotate=label.rotate,
        **({"color": label_color} if label_color else {}),
    )


def draw_rail(
    painter: Painter,
    rail: Rail,
    mm_scale: float = 1.0,
    avoid: list[tuple[float, float, float, float]] | None = None,
) -> None:
    """Realistic TS35 DIN rail with folded flange lips, mounting slots, and end clamps."""
    rh = rail_height(rail)
    half = rh / 2.0
    hat = max(1.0, rh * (15.0 / RAIL_HEIGHT_MM))
    lip = max(0.8, (rh - hat) * 0.22)
    scale = mm_scale if mm_scale > 1e-9 else 1.0

    painter.set_layer("RAIL")
    # Outer steel flange profile
    painter.set_fill("#e4e8ec")
    painter.set_stroke("#495057", 0.40)
    painter.rect(rail.x, rail.y - half, rail.length_mm, rh)

    # Top and bottom folded edge lips
    painter.set_fill(None)
    painter.set_stroke("#737d87", 0.20)
    painter.line(rail.x, rail.y - half + lip, rail.x + rail.length_mm, rail.y - half + lip)
    painter.line(rail.x, rail.y + half - lip, rail.x + rail.length_mm, rail.y + half - lip)

    # Recessed inner web channel
    painter.set_fill("#cfd5dc")
    painter.set_stroke("#5c6570", 0.28)
    painter.rect(rail.x, rail.y - hat / 2.0, rail.length_mm, hat)

    # Repeated elongated mounting slots along centerline (strictly inside end clamps)
    clamp_w = min(6.0 * scale, max(2.2, rail.length_mm * 0.035))
    slot_h = max(1.0, min(hat * 0.46, rh * 0.19))
    slot_l = max(3.0, min(15.0 * scale, 9.0))
    pitch = max(slot_l + 2.8, 25.0 * scale)
    sx = rail.x + clamp_w + 3.0
    sx_max = rail.x + rail.length_mm - clamp_w - 3.0
    painter.set_fill("#ffffff")
    painter.set_stroke("#6c7682", FINE_LW)
    while sx + slot_l <= sx_max:
        painter.rect(sx, rail.y - slot_h / 2.0, slot_l, slot_h)
        sx += pitch

    # End clamps at both ends (strictly inside rail bounds)
    if rail.length_mm > clamp_w * 3.5:
        for ex in (rail.x, rail.x + rail.length_mm - clamp_w):
            painter.set_fill("#b8c0c9")
            painter.set_stroke("#38414b", 0.30)
            painter.rect(ex, rail.y - half, clamp_w, rh)
            sr = min(clamp_w * 0.30, rh * 0.14, 1.3)
            if sr >= 0.4:
                painter.set_fill("#eef1f4")
                painter.set_stroke(INK_DETAIL, FINE_LW)
                painter.circle(ex + clamp_w / 2.0, rail.y, sr)

    painter.set_fill(None)
    painter.set_layer("TEXT")
    label = plan_rail_label(rail, mm_scale, avoid or [])
    painter.text(label.x, label.y, label.text, label.size, align=label.align, rotate=label.rotate)


@dataclass(frozen=True)
class FurnitureLabel:
    """A rail or duct caption and the rectangle it occupies on the sheet."""

    x: float
    y: float
    text: str
    size: float
    align: str
    rotate: float
    rect: tuple[float, float, float, float]


def _caption_rect(x: float, baseline: float, width: float, size: float) -> tuple[float, float, float, float]:
    """Axis-aligned box for start-aligned text whose baseline is `baseline`."""

    return (x, baseline - size * 0.92, width, size * 1.2)


def rail_label_text(rail: Rail, mm_scale: float) -> str:
    scale = mm_scale if mm_scale > 1e-9 else 1.0
    return f"{rail.id}  TS35  {rail.length_mm / scale:.0f} mm"


def plan_rail_label(
    rail: Rail,
    mm_scale: float,
    avoid: list[tuple[float, float, float, float]] | None = None,
) -> FurnitureLabel:
    """Rail name at the open right end, above the rail and off parts and ducts."""

    text = rail_label_text(rail, mm_scale)
    size = 2.6
    x = _rail_label_x(rail, text, size, avoid or [])
    baseline = rail.y - rail_height(rail) / 2.0 - 1.5
    rect = _caption_rect(x, baseline, caption_width(text, size), size)
    return FurnitureLabel(x, baseline, text, size, "start", 0.0, rect)


def plan_tray_label(
    tray: WireTray,
    mm_scale: float,
    avoid: list[tuple[float, float, float, float]] | None = None,
) -> FurnitureLabel:
    """Duct name inside the duct, running along its length."""

    blocked = avoid or []
    scale = mm_scale if mm_scale > 1e-9 else 1.0
    true_w = tray.width_mm / scale
    bx, by, bw, bh = tray_aabb(tray)
    if tray.orientation == "v":
        text = f"{tray.id}  {true_w:.0f} mm"
        size = 2.0
        while size > 1.25 and caption_width(text, size) > bh - 3.0:
            size -= 0.15
        width = caption_width(text, size)
        thick = size * 1.2
        anchor_x = bx + bw / 2.0
        y_lo = by + 0.8 + width
        y_hi = by + bh - 0.8

        def rect_at(anchor_y: float) -> tuple[float, float, float, float]:
            # rotate=-90 sends the caption up the duct. Thickness stays across the duct.
            return (anchor_x - thick / 2.0, anchor_y - width, thick, width)

        def clear(anchor_y: float) -> bool:
            rect = rect_at(anchor_y)
            inside = (
                rect[0] >= bx + 0.25
                and rect[1] >= by + 0.25
                and rect[0] + rect[2] <= bx + bw - 0.25
                and rect[1] + rect[3] <= by + bh - 0.25
            )
            if not inside:
                return False
            return not any(rects_overlap(*rect, *other) for other in blocked)

        anchor_y = (y_lo + y_hi) / 2.0 if y_lo <= y_hi else by + bh - 0.8
        if not clear(anchor_y) and y_lo <= y_hi:
            trial = y_lo
            while trial <= y_hi + 0.01:
                if clear(trial):
                    anchor_y = trial
                    break
                trial += 4.0
        return FurnitureLabel(anchor_x, anchor_y, text, size, "start", -90.0, rect_at(anchor_y))
    text = f"{tray.id}  {true_w:.0f} mm duct"
    size = 2.2
    while size > 1.25 and caption_width(text, size) > bw - 3.0:
        size -= 0.15
    width = caption_width(text, size)
    baseline = by + bh / 2.0 + 0.32 * size

    def hrect(x: float) -> tuple[float, float, float, float]:
        return _caption_rect(x, baseline, width, size)

    def hclear(x: float) -> bool:
        rect = hrect(x)
        inside = (
            rect[0] >= bx + 0.25
            and rect[1] >= by + 0.15
            and rect[0] + rect[2] <= bx + bw - 0.25
            and rect[1] + rect[3] <= by + bh - 0.15
        )
        if not inside:
            return False
        return not any(rects_overlap(*rect, *other) for other in blocked)

    x = bx + max(1.0, (bw - width) / 2.0)
    if not hclear(x):
        trial = bx + 1.5
        while trial + width <= bx + bw - 0.3:
            if hclear(trial):
                x = trial
                break
            trial += 4.0
    return FurnitureLabel(x, baseline, text, size, "start", 0.0, hrect(x))


def layout_label_avoid(
    sheet: Sheet,
    catalog: Catalog,
    kind: str,
) -> list[tuple[float, float, float, float]]:
    """Rectangles a rail or duct caption must miss. Duct captions may sit in a duct."""

    parts: list[tuple[float, float, float, float]] = []
    for comp in sheet.components:
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        width, height = display_footprint_size(device, comp)
        if width > 0.0 and height > 0.0:
            parts.append((comp.x, comp.y, width, height))
    rails = [rail_aabb(rail) for rail in sheet.rails]
    ducts = [tray_aabb(tray) for tray in sheet.trays]
    terminals = [label.rect for label in plan_terminal_labels(sheet, catalog).values()]
    if kind == "tray":
        return parts + rails + terminals
    return parts + rails + ducts + terminals


def _rail_label_x(
    rail: Rail,
    label: str,
    size: float,
    avoid: list[tuple[float, float, float, float]],
) -> float:
    """Park the rail name at the right end, then slide left until it is clear."""

    rh = rail_height(rail)
    baseline = rail.y - rh / 2.0 - 1.5
    width = caption_width(label, size)
    rail_box = rail_aabb(rail)

    def hits(x: float) -> bool:
        rect = _caption_rect(x, baseline, width, size)
        if rects_overlap(*rect, *rail_box):
            return True
        return any(rects_overlap(*rect, *other) for other in avoid)

    left = rail.x + 2.0
    right = rail.x + rail.length_mm - 2.0 - width
    x = right if right >= left else left
    guard = 0
    while x >= left - 0.01 and guard < 80:
        if not hits(x):
            return x
        x -= max(3.0, width * 0.2)
        guard += 1
    # A short terminal rail is narrower than its caption. Park the name in the
    # open field just past the modules so it does not cross the numbers.
    past = rail.x + rail.length_mm + 1.6
    if not hits(past):
        return past
    if not hits(left):
        return left
    return right if right >= left else left


# Conservative Arial advance (em) so captions stay inside a footprint in AutoCAD.
_CHAR_EM = 0.62


def caption_width(text: str, size: float) -> float:
    return max(0.0, len(text or "") * float(size) * _CHAR_EM)


def _clip_line(text: str, width: float, size: float) -> str:
    """Keep one caption line inside ``width``. A long word is ellipsized, not spilled."""

    raw = " ".join((text or "").split())
    if not raw or width <= 0:
        return ""
    if caption_width(raw, size) <= width + 0.05:
        return raw
    kept = raw
    while kept and caption_width(kept + "…", size) > width + 0.05:
        kept = kept[:-1]
    return (kept + "…") if kept else ""


def _wrap_caption(text: str, width: float, size: float) -> list[str]:
    raw = " ".join((text or "").split())
    if not raw:
        return []
    if caption_width(raw, size) <= width:
        return [raw]
    lines: list[str] = []
    current = ""
    for word in raw.split():
        piece = word
        if caption_width(piece, size) > width:
            if current:
                lines.append(_clip_line(current, width, size))
                current = ""
            lines.append(_clip_line(piece, width, size))
            continue
        trial = (current + " " + word).strip()
        if caption_width(trial, size) <= width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(_clip_line(current, width, size))
    return [line for line in lines if line]


def fit_footprint_caption(
    text: str,
    width: float,
    max_height: float,
    *,
    size: float = 1.8,
    min_size: float = 1.2,
    max_lines: int = 2,
) -> tuple[list[str], float]:
    """Wrap and shrink caption text so it stays inside width × max_height."""
    raw = " ".join((text or "").split())
    if not raw or width < 2.0 or max_height < min_size:
        return [], size
    s = float(size)
    while s >= min_size - 1e-9:
        lines = _wrap_caption(raw, width, s)
        too_wide = any(caption_width(line, s) > width + 0.05 for line in lines)
        too_tall = len(lines) * s * 1.2 > max_height + 0.05
        too_many = len(lines) > max_lines
        if not too_wide and not too_tall and not too_many:
            return lines, s
        s -= 0.1
    clipped = _clip_line(raw, width, min_size)
    return ([clipped], min_size) if clipped else ([], min_size)


def _fit_size(text: str, width: float, size: float, min_size: float = 1.15) -> float:
    if not text or width <= 0:
        return min_size
    if caption_width(text, size) <= width:
        return size
    fitted = width / max(len(text) * _CHAR_EM, 0.5)
    return max(0.7, min(float(size), fitted))


def should_draw_din_clip(device: Device, component: Component, width: float, height: float) -> bool:
    """TS35 clip across a rail module. Plug-on parts have no clip of their own."""

    from panelcad.core.enclosure import is_plug_on_overload

    if is_plug_on_overload(device, component):
        return False
    mounting = str(component.properties.get("mounting") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if mounting in {"plug_on", "plugon"}:
        return False
    return bool(device.panel.din_rail) and height >= 12 and width >= 8


def operator_tag_origin(x: float, y: float, width: float, height: float) -> tuple[float, float]:
    """Device tag baseline, outside the operator circle and clear of the legend plate."""

    return (x + width + 1.6, y + max(2.2, min(height * 0.38, height - 1.2)))


def _is_operator_face(device: Device) -> bool:
    cat = (device.category or "").lower()
    return cat.startswith("operator.") or cat.startswith("control.hmi")


def _ink_hits_clip(baseline: float, size: float, clip_y: float | None) -> bool:
    if clip_y is None:
        return False
    top = baseline - size * 0.92
    bot = baseline + size * 0.25
    return not (bot < clip_y - 1.05 or top > clip_y + 1.05)


def caption_baseline(
    baseline: float,
    size: float,
    *,
    clip_y: float | None,
    body_top: float,
    body_bot: float,
) -> float | None:
    """A baseline whose ink stays in the body and off the DIN clip. None if it cannot."""

    def fits(y: float) -> bool:
        if y - size * 0.92 < body_top - 0.05 or y > body_bot + 0.05:
            return False
        return not _ink_hits_clip(y, size, clip_y)

    if fits(baseline):
        return baseline
    if clip_y is not None:
        below = clip_y + 1.15 + size * 0.92
        if fits(below):
            return below
        above = clip_y - 1.15
        if fits(above):
            return above
    clamped = min(max(baseline, body_top + size * 0.92), body_bot)
    if fits(clamped):
        return clamped
    return None


def _draw_item_balloon(painter: Painter, component: Component, width: float, *, outside: bool = False) -> None:
    item = str(component.properties.get("item") or "").strip()
    if not item:
        return
    if outside:
        bx, by = operator_tag_origin(component.x, component.y, width, 8.0)
        bx += 6.0
    else:
        bx = component.x + width - 2.4
        by = component.y + 2.6
    painter.set_stroke("#1b1b1b", 0.25)
    painter.set_fill(None)
    painter.circle(bx, by, 2.0)
    painter.text(bx, by + 0.6, item, 1.6, align="middle")


def footprint_wire_note(project, ref: str) -> str:
    """Wire number, color, and gauge for conductors that land on this tag."""
    notes: list[str] = []
    for sheet in project.sheets:
        if sheet.kind in {"panel_layout", "door_layout"}:
            continue
        for wire in sheet.wires:
            ends = (str(wire.frm).split(".", 1)[0], str(wire.to).split(".", 1)[0])
            if ref not in ends:
                continue
            text = " ".join(part for part in (wire.number, wire.color, wire.gauge) if str(part).strip())
            if text and text not in notes:
                notes.append(text)
    return ", ".join(notes[:3])


def _draw_operator_body(
    painter: Painter,
    device: Device,
    component: Component,
    width: float,
    height: float,
) -> bool:
    """22 mm operators and 40 mm E-stop with metallic bezels and caps."""

    return draw_operator_silhouette(painter, device, component, component.x, component.y, width, height)


def _draw_device_detail(
    painter: Painter,
    device: Device,
    component: Component,
    w: float,
    h: float,
    *,
    base_dir: Path | None = None,
) -> bool:
    """Draw CAD footprint primitives if present, otherwise rich category silhouette.

    Returns True when custom CAD geometry was rendered (vs parametric silhouette).
    """
    fp = effective_footprint(device, component)
    true_w = float(fp.width_mm) or w
    true_h = float(fp.height_mm) or h
    if device.footprint_primitives:
        if draw_cad_footprint(painter, device.footprint_primitives, component.x, component.y, w, h, true_w, true_h):
            return True
    part_draw = resolve_part_footprint_draw(component, base_dir=base_dir)
    if part_draw is not None:
        prims, pw, ph = part_draw
        if draw_cad_footprint(painter, prims, component.x, component.y, w, h, pw, ph):
            return True
    draw_category_silhouette(painter, device, component, component.x, component.y, w, h)
    return False


def draw_panel_device(
    painter: Painter,
    device: Device,
    component: Component,
    *,
    base_dir: Path | None = None,
    wire_note: str = "",
    strip_label: StripLabel | None = None,
) -> None:
    w, h = display_footprint_size(device, component)
    if w <= 0 or h <= 0:
        w, h = footprint_size(device, component)
    from panelcad.library.panel import is_info_needed_placeholder

    if is_info_needed_placeholder(component, device):
        from panelcad.reconstruct.placeholder import PLACEHOLDER_MARK_H, PLACEHOLDER_MARK_W

        _draw_needs_info(painter, component, PLACEHOLDER_MARK_W, PLACEHOLDER_MARK_H)
        return
    if w <= 0 or h <= 0:
        return
    if painter.layout_is_true_scale():
        from panelcad.library.panel import is_layout_ready, occupies_panel_layout

        if occupies_panel_layout(device, component) and not is_layout_ready(device, component):
            return
    painter.set_layer("DEVICES")
    painter.set_stroke(INK_OUTLINE, 0.42)
    poles = 0
    try:
        poles = int(component.properties.get("pole_count") or 0)
    except (TypeError, ValueError):
        poles = 0
    if poles > 1:
        painter.set_fill(body_fill_for(device, component))
        try:
            gap = float(component.properties.get("pole_gap_mm") or 0) * component.visual_scale()
        except (TypeError, ValueError):
            gap = 0.0
        span = w - gap * max(0, poles - 1)
        pw = span / poles if poles else w
        label = str(component.properties.get("pole_label") or "").strip()
        x = component.x
        for _pole in range(poles):
            painter.rect(x, component.y, max(pw, 0.1), h)
            if label and pw >= 8.0 and h >= 12.0:
                painter.set_layer("TEXT")
                painter.text(
                    x + pw / 2.0,
                    component.y + h / 2.0,
                    label,
                    _fit_size(label, max(1.0, pw - 1.4), 1.8),
                    align="middle",
                )
                painter.set_layer("DEVICES")
                painter.set_fill(body_fill_for(device, component))
            x += pw + gap
        painter.set_fill(None)
        painter.set_stroke(INK_OUTLINE, 0.35)
        _draw_footprint_captions(painter, device, component, w, h, wire_note=wire_note)
        _draw_item_balloon(painter, component, w, outside=_is_operator_face(device))
        return

    is_op = _draw_operator_body(painter, device, component, w, h)
    if not is_op:
        # ALWAYS draw the exact outer (w, h) footprint rect FIRST so DXF layer
        # queries pick the true device bounding box before any inner detail rects.
        painter.set_fill(body_fill_for(device, component))
        painter.set_stroke(INK_OUTLINE, 0.42)
        painter.rect(component.x, component.y, w, h)
        painter.set_fill(None)

    used_cad = False
    if not is_op:
        used_cad = _draw_device_detail(painter, device, component, w, h, base_dir=base_dir)
        # Re-stroke outer outline crisp on top of internal detail lines
        painter.set_layer("DEVICES")
        painter.set_fill(None)
        painter.set_stroke(INK_OUTLINE, 0.42)
        painter.rect(component.x, component.y, w, h)

    if device.footprint_attributes:
        from panelcad.core.block import attribute_value

        for attr in device.footprint_attributes:
            text = attribute_value(attr.tag, device, component)
            if text:
                painter.set_layer("TEXT")
                painter.text(component.x + attr.x, component.y + attr.y, text, max(1.6, attr.h))
                painter.set_layer("DEVICES")
    pic = resolve_logo(component.picture, base_dir)
    if pic is not None:
        inset = 1.2 if min(w, h) > 8 else 0.4
        painter.image(str(pic), component.x + inset, component.y + inset, w - 2 * inset, h - 2 * inset)
        painter.set_stroke(INK_OUTLINE, 0.35)
        _draw_panel_mount(painter, device, component, w, h)
        _draw_footprint_captions(
            painter, device, component, w, h, wire_note=wire_note, strip_label=strip_label
        )
        _draw_item_balloon(painter, component, w, outside=_is_operator_face(device))
        _draw_legend_plate(painter, component, w, h)
        _draw_motor_heading(painter, component, w, h)
        return
    # For custom CAD footprints, place captions on a crisp white nameplate badge
    # so CAD vectors never strike through the device tag or catalog text.
    painter.set_stroke(INK_OUTLINE, 0.35)
    _draw_panel_mount(painter, device, component, w, h)
    _draw_footprint_captions(
        painter,
        device,
        component,
        w,
        h,
        wire_note=wire_note,
        strip_label=strip_label,
        clip_y=None,
        use_label_band=not is_op and not used_cad,
        cad_badge=used_cad,
    )
    _draw_item_balloon(painter, component, w, outside=_is_operator_face(device))
    _draw_legend_plate(painter, component, w, h)
    _draw_motor_heading(painter, component, w, h)


@dataclass(frozen=True)
class StripLabel:
    """Rotated terminal number, clear of the block and of its neighbours."""

    x: float
    y: float
    size: float
    rotate: float
    rect: tuple[float, float, float, float]


def _rail_stop_id(component: Component) -> bool:
    """Generated rail stops. The block is the mark; the long id is not a shop tag."""

    return str(component.id).startswith("ES-") and str(component.properties.get("accessory") or "") == "end_stop"


def _is_strip_block(device: Device, component: Component) -> bool:
    """Terminal blocks and end stops. Other narrow parts (interlocks, aux) stay put."""

    if effective_footprint(device, component).width_mm > 12.0:
        return False
    return (device.category or "").startswith("connection.")


def plan_terminal_labels(sheet: Sheet, catalog: Catalog) -> dict[str, StripLabel]:
    """One legible number per terminal, alternating above and below the strip.

    A 5 mm block is narrower than a digit once the enclosure is scaled onto the
    sheet, so a horizontal tag overprints its neighbour. Even blocks are labeled
    above the strip and odd blocks below, in the duct gap, so the numbers do not
    share ink.
    """

    blocks: list[tuple[Component, float, float]] = []
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        if _rail_stop_id(comp):
            continue
        if not _is_strip_block(device, comp):
            continue
        width, height = display_footprint_size(device, comp)
        if width <= 0 or height <= 0:
            continue
        blocks.append((comp, width, height))
    if not blocks:
        return {}
    blocks.sort(key=lambda item: (round(item[0].y, 1), item[0].x))
    rows: list[list[tuple[Component, float, float]]] = []
    for item in blocks:
        if rows and abs(item[0].y - rows[-1][0][0].y) <= 3.0:
            rows[-1].append(item)
        else:
            rows.append([item])
    planned: dict[str, StripLabel] = {}
    for row in rows:
        row.sort(key=lambda item: item[0].x)
        planned.update(_plan_strip_row(sheet, row))
    return planned


# Clearance from the terminal body to the start of a rotated tag.
_STRIP_GAP_MM = 1.6


def _plan_strip_row(sheet: Sheet, row: list[tuple[Component, float, float]]) -> dict[str, StripLabel]:
    top = min(comp.y for comp, _w, _h in row)
    bot = max(comp.y + height for comp, _w, height in row)
    left = min(comp.x for comp, _w, _h in row) - 1.0
    right = max(comp.x + width for comp, width, _h in row) + 1.0
    ceiling = top - 36.0
    floor = bot + 36.0
    if sheet.enclosure is not None:
        _drawn_w, drawn_h, _scale = enclosure_drawn_size(sheet.enclosure)
        ceiling = float(sheet.enclosure.y)
        floor = float(sheet.enclosure.y) + drawn_h
    for tray in sheet.trays:
        x, y, width, height = tray_aabb(tray)
        if x + width < left or x > right:
            continue
        if y + height <= top + 0.4:
            ceiling = max(ceiling, y + height)
        if y >= bot - 0.4:
            floor = min(floor, y)
    gap_above = max(0.0, top - ceiling)
    gap_below = max(0.0, floor - bot)
    # The tag starts _STRIP_GAP_MM off the body. The rest of the gap has to
    # hold the rotated ink, or the number runs into the duct.
    room_above = gap_above - _STRIP_GAP_MM - 0.45
    room_below = gap_below - _STRIP_GAP_MM - 0.45
    above = [item for index, item in enumerate(row) if index % 2 == 0]
    below = [item for index, item in enumerate(row) if index % 2 == 1]
    if room_above >= 1.6 and room_below >= 1.6 and below:
        size = min(
            _strip_size([comp.id for comp, _w, _h in above], room_above, _pitch(above)),
            _strip_size([comp.id for comp, _w, _h in below], room_below, _pitch(below)),
        )
        planned = {
            comp.id: _strip_label(comp, width, top, bot, size, above=index % 2 == 0)
            for index, (comp, width, _height) in enumerate(row)
        }
        return _pull_labels_off_trays(sheet, planned)
    side_above = room_above >= room_below
    room = room_above if side_above else room_below
    tags = [comp.id for comp, _w, _h in row]
    size = _strip_size(tags, max(1.2, room / 2.0), _pitch(above if side_above else below or above))
    planned: dict[str, StripLabel] = {}
    for index, (comp, width, _height) in enumerate(row):
        lane = index % 2
        adv = _ink_advance(comp.id, size)
        extra = lane * (adv + 0.35)
        planned[comp.id] = _strip_label(comp, width, top, bot, size, above=side_above, extra=extra)
    return _pull_labels_off_trays(sheet, planned)


def _pull_labels_off_trays(sheet: Sheet, planned: dict[str, StripLabel]) -> dict[str, StripLabel]:
    """Shrink any tag whose ink still meets a duct, from the duct side."""

    ducts = [tray_aabb(tray) for tray in sheet.trays]
    if not ducts:
        return planned
    pulled: dict[str, StripLabel] = {}
    for ident, label in planned.items():
        size = label.size
        current = label
        guard = 0
        while guard < 28:
            hit = next((duct for duct in ducts if rects_overlap(*current.rect, *duct)), None)
            if hit is None or size <= 1.05:
                break
            guard += 1
            size = max(1.05, size - 0.08)
            advance = _ink_advance(ident, size)
            half = size * 0.5
            rect = current.rect
            top = rect[1]
            bottom = rect[1] + rect[3]
            duct_mid = hit[1] + hit[3] / 2.0
            if duct_mid < (top + bottom) / 2.0:
                anchor = bottom
                new_rect = (current.x - half, anchor - advance, half * 2.0, advance)
                current = StripLabel(current.x, anchor, size, current.rotate, new_rect)
            else:
                new_rect = (current.x - half, top, half * 2.0, advance)
                current = StripLabel(current.x, top + advance, size, current.rotate, new_rect)
        pulled[ident] = current
    return pulled


def _pitch(items: list[tuple[Component, float, float]]) -> float:
    centers = sorted(comp.x + width / 2.0 for comp, width, _h in items)
    if len(centers) < 2:
        return 30.0
    return min(right - left for left, right in zip(centers, centers[1:]))


def _ink_advance(text: str, size: float) -> float:
    """Rotated-tag length. The drawn font can be wider than the 0.62 em estimate."""

    estimate = caption_width(text, size)
    try:
        from panelcad.render.qt_painter import text_advance_mm

        drawn = text_advance_mm(text, size)
    except Exception:
        drawn = estimate
    return max(estimate, drawn)


def _strip_size(tags: list[str], room: float, pitch: float) -> float:
    longest = max(tags, key=len) if tags else "X"
    size = min(2.8, max(1.5, pitch * 0.72))
    limit = max(1.2, room - 0.2)
    while size > 1.15 and _ink_advance(longest, size) > limit:
        size -= 0.05
    return size


def _strip_label(
    comp: Component,
    width: float,
    top: float,
    bot: float,
    size: float,
    *,
    above: bool,
    extra: float = 0.0,
) -> StripLabel:
    """Both sides use rotate -90 so every number reads the same way.

    Above the strip the first character sits against the block and the rest
    runs upward. Below the strip the same rotation is used, with the anchor
    dropped by the text length so the ink stays under the block.
    """

    cx = comp.x + width / 2.0
    advance = _ink_advance(comp.id, size)
    # Rotated ink is about one em wide. Keep the box on the block so an end
    # stop hard against the side duct does not paint into the duct.
    half = size * 0.5
    # Clear the DIN-rail edge, which sits just above the terminal body.
    gap = 1.6 + extra
    if above:
        anchor_y = top - gap
        rect = (cx - half, anchor_y - advance, half * 2.0, advance)
        return StripLabel(cx, anchor_y, size, -90.0, rect)
    anchor_y = bot + gap + advance
    rect = (cx - half, bot + gap, half * 2.0, advance)
    return StripLabel(cx, anchor_y, size, -90.0, rect)


def _draw_footprint_captions(
    painter: Painter,
    device: Device,
    component: Component,
    width: float,
    height: float,
    *,
    wire_note: str = "",
    strip_label: StripLabel | None = None,
    clip_y: float | None = None,
    use_label_band: bool = False,
    cad_badge: bool = False,
) -> None:
    """Tag, optional description, and size — inside the clean nameplate band and off detail."""

    if _rail_stop_id(component):
        return
    cat_lower = (device.category or "").lower()
    if cat_lower.startswith("connection.accessory"):
        return
    painter.set_layer("TEXT")
    inner = max(0.0, width - 2.4)
    cx = component.x + width / 2.0
    tag = component.id
    fp = effective_footprint(device, component)
    if _is_operator_face(device) and strip_label is None:
        tx, ty = operator_tag_origin(component.x, component.y, width, height)
        painter.text(tx, ty, tag, min(2.2, max(1.5, height * 0.16)), align="start", bold=True)
        return
    if strip_label is not None:
        # rotate -90 on both sides, so a reader turns the sheet once.
        painter.text(
            strip_label.x,
            strip_label.y,
            tag,
            strip_label.size,
            align="start",
            rotate=strip_label.rotate,
        )
        return

    if cad_badge:
        # Clean crisp white nameplate badge over the middle band of imported CAD geometry
        b_top_f, b_bot_f = silhouette_label_band(device, component, width, height)
        body_top = component.y + height * max(0.22, b_top_f) + 0.4
        body_bot = component.y + height * min(0.68, max(b_bot_f, 0.56)) - 0.4
        if width >= 8.0 and (body_bot - body_top) >= 5.0:
            bx = component.x + 1.1
            bw = width - 2.2
            painter.set_layer("DEVICES")
            painter.set_fill("#ffffff")
            painter.set_stroke("#8c95a0", FINE_LW)
            painter.rect(bx, body_top, bw, body_bot - body_top)
            painter.set_fill(None)
            painter.set_layer("TEXT")
            inner = max(0.0, bw - 1.2)
        body_top += 0.5
        body_bot -= 0.5
    elif use_label_band:
        b_top_f, b_bot_f = silhouette_label_band(device, component, width, height)
        body_top = component.y + height * b_top_f + 0.6
        body_bot = component.y + height * b_bot_f - 0.8
    else:
        body_top = component.y + 0.6
        body_bot = component.y + height - 0.8

    band_h = max(0.0, body_bot - body_top)
    if inner < 2.0 or band_h < 1.5:
        return

    tag_size = _fit_size(tag, inner, min(2.6, max(1.7, band_h * 0.24)))
    screen = _screen_scale(painter)
    if screen is not None:
        floor = 10.5 / screen
        room = min(height * 0.45, max(tag_size, band_h * 0.45))
        if floor > room:
            return
        tag_size = min(max(tag_size, floor), room)
    tag_draw = _clip_line(tag, inner, tag_size) or tag
    if caption_width(tag_draw, tag_size) > inner + 0.05:
        tag_size = _fit_size(tag_draw, inner, tag_size, min_size=0.7)

    # Size text sits neatly above the bottom border of the clean label band.
    size_text = ""
    is_backplate_mount = (not fp.din_rail and fp.mount == "backplate" and width >= 18 and height >= 16)
    if height >= 32 and band_h >= 10.0 and not is_backplate_mount and not cad_badge:
        from panelcad.library.panel import is_layout_ready

        if is_layout_ready(device, component):
            size_text = f"{fp.width_mm:.0f}×{fp.height_mm:.0f}"

    size_h = 1.45 if size_text else 0.0
    y_size = body_bot - 0.95

    y_tag = body_top + tag_size + 0.55
    placed = caption_baseline(
        y_tag, tag_size, clip_y=clip_y, body_top=body_top, body_bot=body_bot
    )
    if placed is None and tag_size > 1.0:
        tag_size = max(0.9, tag_size * 0.75)
        placed = caption_baseline(
            y_tag, tag_size, clip_y=clip_y, body_top=body_top, body_bot=body_bot
        )
    if placed is not None:
        painter.text(cx, placed, tag_draw, tag_size, align="middle", bold=True)
        y_tag = placed

    y_cursor = y_tag + tag_size * 0.35

    def _paint(line: str, size: float, y: float) -> float | None:
        fitted = _clip_line(line, inner, size)
        if not fitted:
            return y
        baseline = caption_baseline(y, size, clip_y=clip_y, body_top=body_top, body_bot=body_bot)
        if baseline is None:
            return None
        painter.text(cx, baseline, fitted, size, align="middle")
        return baseline

    placeholder = bool(component.properties.get("placeholder_footprint")) or (
        (component.properties.get("io_module") or component.properties.get("io_module_ref"))
        and str(getattr(fp, "dim_source", "") or "") != "catalog"
    )
    if placeholder and band_h >= 7.0 and inner >= 8:
        ph_size = _fit_size("PLACEHOLDER", inner, 1.9, min_size=1.4)
        y_ph = min(y_tag + tag_size + 1.4, body_bot - ph_size - 0.8)
        painted = _paint("PLACEHOLDER", ph_size, y_ph)
        if painted is not None:
            y_cursor = max(y_cursor, painted + ph_size * 0.35)

    avail_mid_bot = (y_size - size_h - 0.75) if size_text else (body_bot - 0.6)

    if wire_note and inner >= 5.0 and (avail_mid_bot - y_cursor) >= 2.1:
        note_lines, note_size = fit_footprint_caption(
            wire_note, inner, max(1.6, min(3.4, (avail_mid_bot - y_cursor) * 0.42)), size=1.3, min_size=0.95, max_lines=1
        )
        for line in note_lines:
            next_y = y_cursor + note_size * 1.15
            if next_y > avail_mid_bot:
                break
            painted = _paint(line, note_size, next_y)
            if painted is None:
                break
            y_cursor = painted

    xref = str(component.properties.get("xref_io") or "").strip()
    if xref and height >= 22 and inner >= 8.0 and (avail_mid_bot - y_cursor) >= 2.2:
        see = f"SEE {xref}"
        see_size = _fit_size(see, inner, 1.35)
        y_see = y_cursor + see_size * 1.15
        if y_see < avail_mid_bot:
            painter.text(cx, y_see, see, see_size, align="middle")
            y_cursor = y_see

    cat = str(component.properties.get("catalog") or component.properties.get("tag") or device.name)
    room = avail_mid_bot - y_cursor
    if cat and cat != tag and inner >= 5.5 and room >= 1.9:
        lines, cap_size = fit_footprint_caption(
            cat, inner, room, size=1.6, min_size=1.0, max_lines=3 if room >= 5.5 else 2
        )
        for line in lines:
            y_cursor += cap_size * 1.18
            if y_cursor > avail_mid_bot + 0.05:
                break
            painted = _paint(line, cap_size, y_cursor)
            if painted is None:
                break
            y_cursor = painted

    if size_text and y_size > y_cursor + size_h * 0.85:
        size_h_draw = _fit_size(size_text, inner, 1.45)
        _paint(size_text, size_h_draw, y_size)


def _draw_panel_mount(
    painter: Painter,
    device: Device,
    component: Component,
    width: float,
    height: float,
) -> None:
    """Corner marks and compact footer caption on a backplate device (non-DIN)."""

    fp = effective_footprint(device, component)
    if fp.din_rail or fp.mount != "backplate" or width < 8 or height < 8:
        return
    inset = min(2.2, width * 0.12, height * 0.08)
    radius = min(0.9, width * 0.06, height * 0.05)
    painter.set_stroke(INK_OUTLINE, 0.30)
    painter.set_fill("#ffffff")
    for cx, cy in (
        (component.x + inset, component.y + inset),
        (component.x + width - inset, component.y + inset),
        (component.x + inset, component.y + height - inset),
        (component.x + width - inset, component.y + height - inset),
    ):
        painter.circle(cx, cy, max(0.35, radius))
    painter.set_fill(None)
    if height >= 16 and width >= 18:
        from panelcad.library.panel import is_layout_ready

        note = "panel mount"
        if is_layout_ready(device, component):
            note = f"panel mount  {fp.width_mm:.0f}×{fp.height_mm:.0f}"
        painter.set_layer("TEXT")
        painter.text(
            component.x + width / 2.0,
            component.y + height - 2.3,
            note,
            _fit_size(note, max(4.0, width - 8.0), 1.45),
            align="middle",
        )
        painter.set_layer("DEVICES")


def _draw_motor_heading(painter: Painter, component: Component, width: float, height: float) -> None:
    heading = str(component.properties.get("layout_heading") or "").strip()
    if not heading:
        return
    _hx, hy, _hw, hh = heading_rect(component.x, component.y, width, height, heading)
    painter.set_layer("TEXT")
    painter.text(
        component.x + width / 2.0,
        hy + hh * 0.78,
        heading,
        max(1.7, min(2.6, hh * 0.78)),
        align="middle",
    )


def _legend_lines(legend: str, plate_w: float, plate_h: float) -> tuple[list[str], float]:
    """Legend copy with a margin inside the plate. Long words shrink before they touch the edge."""

    margin = max(1.3, min(2.2, plate_w * 0.08))
    limit = max(1.0, plate_w - 2.0 * margin)
    size = legend_text_size(plate_h * (22.0 / 10.0))
    parts = [part for part in legend.split("-") if part]
    chunks = [legend]
    if len(parts) >= 2 and plate_h >= size * 2.1:
        chunks = ["-".join(parts[:-1]), parts[-1]] if len(parts) >= 3 else parts
    while size > 1.05 and any(caption_width(line, size) > limit for line in chunks):
        size -= 0.05
    if len(chunks) > 1 and all(caption_width(line, size) <= limit + 0.05 for line in chunks):
        return chunks, size
    line = _clip_line(legend, limit, size) or legend
    return [line], size


def _draw_legend_plate(painter: Painter, component: Component, width: float, height: float) -> None:
    """Legend plate under a door operator, using the device function text."""

    legend = str(component.properties.get("legend") or "").strip()
    if not legend:
        return
    px, py, plate_w, plate_h = legend_plate_rect(component.x, component.y, width, height, legend)
    role = str(component.properties.get("role") or "")
    estop = role == "estop" or legend.upper().replace(" ", "") in {"E-STOP", "ESTOP"}
    painter.set_layer("DEVICES")
    painter.set_fill("#f6d326" if estop else "#f7f4ea")
    painter.set_stroke("#1b1b1b", 0.3)
    painter.rect(px, py, plate_w, plate_h)
    painter.set_fill(None)
    painter.set_layer("TEXT")
    lines, size = _legend_lines(legend, plate_w, plate_h)
    cx = component.x + width / 2.0
    if len(lines) == 1:
        painter.text(cx, py + plate_h * 0.72, lines[0], size, align="middle")
        return
    painter.text(cx, py + plate_h * 0.40, lines[0], size, align="middle")
    painter.text(cx, py + plate_h * 0.82, lines[1], size, align="middle")


def draw_panel_sheet(
    painter: Painter,
    sheet: Sheet,
    catalog: Catalog,
    *,
    base_dir: Path | None = None,
    project=None,
) -> None:
    from panelcad.render.titleblock import working_rect

    mm_scale = 1.0
    if sheet.enclosure is not None:
        draw_enclosure(painter, sheet.enclosure, page_bounds=working_rect(sheet))
        if sheet.enclosure.draw_scale and sheet.enclosure.draw_scale > 0:
            mm_scale = float(sheet.enclosure.draw_scale)
    labels = plan_terminal_labels(sheet, catalog)
    rail_avoid = layout_label_avoid(sheet, catalog, "rail")
    tray_avoid = layout_label_avoid(sheet, catalog, "tray")
    for tray in sheet.trays:
        draw_tray(painter, tray, mm_scale=mm_scale, avoid=tray_avoid)
    for rail in sheet.rails:
        draw_rail(painter, rail, mm_scale=mm_scale, avoid=rail_avoid)
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        note = footprint_wire_note(project, comp.id) if project is not None else ""
        _draw_keepout(painter, device, comp)
        draw_panel_device(
            painter,
            device,
            comp,
            base_dir=base_dir,
            wire_note=note,
            strip_label=labels.get(comp.id),
        )
    from panelcad.render.panel_wiring_render import draw_panel_wiring_overlay

    draw_panel_wiring_overlay(painter, sheet, catalog, project)


def _draw_keepout(painter: Painter, device: Device, component: Component) -> None:
    """Installation clearance around a backplate device. Values are true millimetres."""

    props = component.properties
    try:
        left = float(props.get("keepout_left_mm") or 0)
        right = float(props.get("keepout_right_mm") or 0)
        top = float(props.get("keepout_top_mm") or 0)
        bottom = float(props.get("keepout_bottom_mm") or 0)
    except (TypeError, ValueError):
        return
    if max(left, right, top, bottom) <= 0:
        return
    w, h = display_footprint_size(device, component)
    if w <= 0 or h <= 0:
        return
    scale = component.visual_scale()
    x = component.x - left * scale
    y = component.y - top * scale
    painter.set_layer("OUTLINE")
    painter.set_fill(None)
    painter.set_stroke("#1f6f8b", 0.35)
    painter.rect(x, y, w + (left + right) * scale, h + (top + bottom) * scale)
    note = str(props.get("keepout_note") or "").strip()
    if note:
        painter.set_layer("TEXT")
        painter.text(x + 1.2, y + min(4.0, top * scale * 0.45), note, 2.0, align="start")


def _draw_needs_info(painter: Painter, component: Component, width: float, height: float) -> None:
    """Hatched INFO NEEDED box. Never looks like a catalog part."""

    painter.set_layer("DEVICES")
    painter.set_fill("#ffe3b3")
    painter.set_stroke("#c45c00", 0.7)
    painter.rect(component.x, component.y, width, height)
    painter.set_fill(None)
    painter.set_stroke("#c45c00", 0.28)
    step = max(3.0, min(width, height) / 5.0)
    x0, y0 = component.x, component.y
    offset = 0.0
    while offset < width + height:
        x1 = x0 + max(0.0, offset - height)
        y1 = y0 + min(height, offset)
        x2 = x0 + min(width, offset)
        y2 = y0 + max(0.0, offset - width)
        painter.line(x1, y1, x2, y2)
        offset += step
    painter.set_layer("TEXT")
    painter.set_stroke("#8a3b00", 0.2)
    props = component.properties or {}
    label = str(props.get("marker_label") or props.get("part_number") or props.get("label_text") or "").strip()
    headline = label or str(component.id or "")
    painter.text(component.x + width / 2.0, component.y + height * 0.38, headline, min(3.4, height * 0.22), align="middle")
    painter.text(component.x + width / 2.0, component.y + height * 0.64, "INFO NEEDED", min(3.0, height * 0.2), align="middle")
