"""Draw panel_layout / door_layout sheets: enclosure, DIN rails, footprints."""

from __future__ import annotations

from pathlib import Path
import re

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
from panelcad.core.conductor import (
    ProjectConductorContext,
    make_wire_ends,
    resolve_conductor_spec,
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
    terminal_marker_inset_x,
    silhouette_label_inset_x,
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


_DRAWN_SCALE_SUFFIX_RE = re.compile(r"(?:\s*\(\s*drawn\s+[^()]*\))+\s*$", re.IGNORECASE)


def enclosure_header_label(enc: Enclosure, scale: float, *, true_scale: bool = False) -> str:
    """Header text for an enclosure/door drawing with at most one `(drawn ...)` suffix."""
    raw = (enc.name or "").strip()
    base = _DRAWN_SCALE_SUFFIX_RE.sub("", raw).rstrip() if raw else ""
    if not base:
        base = f"{enc.width_mm:.0f} × {enc.height_mm:.0f} × {enc.depth_mm:.0f} mm"
    if scale < 0.999 and not true_scale:
        return f"{base}  (drawn {format_draw_ratio(scale)})"
    return base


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


_MOUNTING_HOLE_CROSSHAIR_RATIO = 1.45


def enclosure_mounting_holes(enc: Enclosure) -> list[tuple[float, float, float, float]]:
    """Return ``(cx, cy, radius, crosshair_tick)`` for each drawn corner mounting hole."""
    dw, dh, scale = enclosure_drawn_size(enc)
    panel_w = float(getattr(enc, "panel_width_mm", 0.0) or 0.0) * scale
    panel_h = float(getattr(enc, "panel_height_mm", 0.0) or 0.0) * scale
    has_subpanel = (
        panel_w > 1.0 and panel_h > 1.0 and (panel_w < dw - 0.5 or panel_h < dh - 0.5)
    )
    if has_subpanel:
        sx = enc.x + (dw - panel_w) / 2.0
        sy = enc.y + (dh - panel_h) / 2.0
        mh_ins = min(4.0, max(1.8, min(panel_w, panel_h) * 0.025))
        mh_r = min(1.4, max(0.55, min(panel_w, panel_h) * 0.006))
        centers = (
            (sx + mh_ins, sy + mh_ins),
            (sx + panel_w - mh_ins, sy + mh_ins),
            (sx + mh_ins, sy + panel_h - mh_ins),
            (sx + panel_w - mh_ins, sy + panel_h - mh_ins),
        )
    elif dw >= 30.0 and dh >= 30.0:
        mh_ins = min(3.5, max(1.6, min(dw, dh) * 0.02))
        mh_r = min(1.2, max(0.5, min(dw, dh) * 0.0055))
        centers = (
            (enc.x + mh_ins, enc.y + mh_ins),
            (enc.x + dw - mh_ins, enc.y + mh_ins),
            (enc.x + mh_ins, enc.y + dh - mh_ins),
            (enc.x + dw - mh_ins, enc.y + dh - mh_ins),
        )
    else:
        return []
    if mh_r < 0.35:
        return []
    tick = mh_r * _MOUNTING_HOLE_CROSSHAIR_RATIO
    return [(cx, cy, mh_r, tick) for cx, cy in centers]


def _draw_mounting_hole(painter: Painter, cx: float, cy: float, r: float) -> None:
    """Corner mounting hole with subtle crosshair center marks."""
    if r < 0.35:
        return
    painter.set_fill("#ffffff" if not _on_screen(painter) else None)
    painter.set_stroke(INK_DETAIL, 0.22)
    painter.circle(cx, cy, r)
    painter.set_fill(None)
    painter.set_stroke(INK_FINE, 0.14)
    tick = r * _MOUNTING_HOLE_CROSSHAIR_RATIO
    painter.line(cx - tick, cy, cx + tick, cy)
    painter.line(cx, cy - tick, cx, cy + tick)


def omitted_unconfirmed_layout_refs(sheet: Sheet, catalog: Catalog) -> list[str]:
    """Component tags omitted on a true-scale layout because their sizes are unconfirmed."""

    from panelcad.core.layout import is_layout_sheet
    from panelcad.library.panel import (
        is_info_needed_placeholder,
        is_layout_ready,
        occupies_panel_layout,
    )

    if not (is_layout_sheet(sheet) and sheet.enclosure is not None):
        return []
    omitted: list[str] = []
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        if is_info_needed_placeholder(comp, device):
            continue
        w, h = display_footprint_size(device, comp)
        if w <= 0 or h <= 0:
            w, h = footprint_size(device, comp)
        if w <= 0 or h <= 0:
            continue
        if occupies_panel_layout(device, comp) and not is_layout_ready(device, comp):
            omitted.append(comp.id)
    return omitted


def draw_enclosure(
    painter: Painter,
    enc: Enclosure,
    *,
    page_bounds: tuple[float, float, float, float] | None = None,
    omitted_refs: list[str] | None = None,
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
    holes = enclosure_mounting_holes(enc)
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
    elif dw >= 30.0 and dh >= 30.0:
        # Unfilled usable-area inset + corner mounting holes (preserves center fill sample)
        u_ins = min(4.0, max(1.8, min(dw, dh) * 0.022))
        painter.set_fill(None)
        painter.set_stroke("#9aa3ad", 0.16)
        painter.rect(enc.x + u_ins, enc.y + u_ins, dw - 2.0 * u_ins, dh - 2.0 * u_ins)
    for cx, cy, mh_r, _tick in holes:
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
    label = enclosure_header_label(enc, scale, true_scale=painter.layout_is_true_scale())
    if omitted_refs and painter.layout_is_true_scale():
        tags = ", ".join(omitted_refs)
        label = f"{label} ({len(omitted_refs)} unconfirmed omitted: {tags})"
    strip = NAME_STRIP_MM * scale
    extras = {"color": label_color} if label_color and hasattr(painter, "qp") else {}
    txt_size = min(2.8, max(1.85, strip * 0.36))
    text_y = enc.y + max(3.6, min(5.4, strip * 0.66))
    # Ensure text top sits cleanly below the inner flange line
    text_y = max(text_y, enc.y + flange + txt_size + 0.6)
    # Offset header cleanly past any top mounting hole circle + crosshair
    text_x = enc.x + 3.5
    text_right = enc.x + dw - 3.5
    hdr_top = text_y - txt_size * 0.95
    hdr_bot = text_y + txt_size * 0.30
    mid_x = enc.x + dw * 0.5
    for cx, cy, _mh_r, tick in holes:
        if cy + tick >= hdr_top - 0.6 and cy - tick <= hdr_bot + 0.6:
            if cx < mid_x:
                text_x = max(text_x, cx + tick + 1.8)
            else:
                text_right = min(text_right, cx - tick - 1.8)
    # Keep header neatly clipped inside clear top-strip width
    max_lbl_w = max(12.0, text_right - text_x)
    shown_lbl = _clip_line(label, max_lbl_w, txt_size) or label
    try:
        painter.text(
            text_x,
            text_y,
            shown_lbl,
            txt_size,
            align="start",
            bold=True,
            **extras,
        )
    except TypeError:
        painter.text(text_x, text_y, shown_lbl, txt_size, align="start", **extras)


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


def _split_hyphen_word(word: str, width: float, size: float) -> list[str]:
    """Split an overlong hyphenated part number at '-' boundaries so it stays legible."""
    if "-" not in word or caption_width(word, size) <= width:
        return [_clip_line(word, width, size)]
    raw_parts = word.split("-")
    tokens = [f"{p}-" for p in raw_parts[:-1]] + [raw_parts[-1]]
    out: list[str] = []
    cur = ""
    for tok in tokens:
        if not tok:
            continue
        trial = cur + tok
        if cur and caption_width(trial, size) > width:
            out.append(_clip_line(cur, width, size))
            cur = tok
        else:
            cur = trial
    if cur:
        out.append(_clip_line(cur, width, size))
    return [line for line in out if line]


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
            lines.extend(_split_hyphen_word(piece, width, size))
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


def _wrap_wire_note(text: str, width: float, size: float) -> list[str]:
    """Wrap a comma-separated wire note on conductor boundaries before breaking words."""
    raw = " ".join((text or "").split())
    if not raw:
        return []
    if caption_width(raw, size) <= width + 0.05:
        return [raw]
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if len(items) <= 1:
        return _wrap_caption(raw, width, size)
    lines: list[str] = []
    current = ""
    for idx, item in enumerate(items):
        token = f"{item}," if idx < len(items) - 1 else item
        trial = f"{current} {token}" if current else token
        if caption_width(trial, size) <= width + 0.05:
            current = trial
        else:
            if current:
                lines.append(current)
                if caption_width(token, size) <= width + 0.05:
                    current = token
                else:
                    lines.extend(_wrap_caption(token, width, size))
                    current = ""
            else:
                lines.extend(_wrap_caption(token, width, size))
                current = ""
    if current:
        lines.append(current)
    return lines


def _fit_wire_note(
    text: str,
    width: float,
    max_height: float,
    *,
    size: float = 1.3,
    min_size: float = 0.95,
    max_lines: int = 2,
    wrap_height: float | None = None,
) -> tuple[list[str], float]:
    """Fit a wire note on one line when possible, else wrap on conductor boundaries.

    ``max_height`` bounds the compact one-line and two-line fit. When the note
    would otherwise be ellipsized, ``wrap_height`` (the full band left below the
    tag) lets the note wrap onto one line per conductor instead of losing text.
    """
    raw = " ".join((text or "").split())
    if not raw or width < 2.0 or max_height < min_size:
        return [], size
    s = float(size)
    while s >= min_size - 1e-9:
        if caption_width(raw, s) <= width + 0.05 and s * 1.2 <= max_height + 0.05:
            return [raw], s
        s = round(s - 0.05, 4)
    if max_lines > 1:
        s = float(size)
        while s >= min_size - 1e-9:
            lines = _wrap_wire_note(raw, width, s)
            too_wide = any(caption_width(line, s) > width + 0.05 for line in lines)
            too_tall = len(lines) * s * 1.2 > max_height + 0.05
            too_many = len(lines) > max_lines
            if not too_wide and not too_tall and not too_many:
                return lines, s
            s = round(s - 0.05, 4)
        # A narrow nameplate may still hold the whole note on one slightly smaller line.
        s = round(min_size - 0.05, 4)
        while s >= 0.75 - 1e-9:
            if caption_width(raw, s) <= width + 0.05 and s * 1.2 <= max_height + 0.05:
                return [raw], s
            s = round(s - 0.05, 4)
    if wrap_height is not None and wrap_height > max_height:
        items = [part.strip() for part in raw.split(",") if part.strip()]
        s = float(size)
        while s >= min_size - 1e-9:
            lines = _wrap_wire_note(raw, width, s)
            too_wide = any(caption_width(line, s) > width + 0.05 for line in lines)
            too_tall = len(lines) * s * 1.2 > wrap_height + 0.05
            if not too_wide and not too_tall and len(lines) <= max(max_lines, len(items)):
                return lines, s
            s = round(s - 0.05, 4)
    return fit_footprint_caption(raw, width, max_height, size=size, min_size=min_size, max_lines=1)


def _footprint_wire_tokens(number: str, color: str, gauge: str) -> str:
    """Format one conductor entry for a footprint wire note."""
    parts: list[str] = []
    num_tok = str(number or "").strip()
    if num_tok:
        parts.append(num_tok)
    color_tok = str(color or "").strip()
    if color_tok and color_tok.upper() != "TBD":
        parts.append(color_tok)
    else:
        color_tok = ""
    gauge_tok = str(gauge or "").strip()
    if gauge_tok and gauge_tok.upper() != "TBD":
        if not color_tok or gauge_tok.casefold() != color_tok.casefold():
            parts.append(gauge_tok)
    return " ".join(parts)


def legacy_footprint_wire_note(project, ref: str) -> str:
    """Footprint wire note as built from the raw wire number, color, and gauge fields."""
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


def footprint_wire_note(
    project,
    ref: str,
    catalog: Catalog | None = None,
    *,
    conductor_ctx: ProjectConductorContext | None = None,
) -> str:
    """Wire number, resolved color, and gauge for conductors that land on this tag."""
    ctx = conductor_ctx if conductor_ctx is not None else ProjectConductorContext(project, catalog)
    notes: list[str] = []
    for sheet in project.sheets:
        if sheet.kind in {"panel_layout", "door_layout"}:
            continue
        comps_by_id = ctx.comps_by_sheet.get(sheet.id, {})
        for wire in sheet.wires:
            wire_refs = (str(wire.frm).split(".", 1)[0], str(wire.to).split(".", 1)[0])
            if ref not in wire_refs:
                continue
            net_raw = str(wire.net or "").strip()
            num_raw = str(wire.number or "").strip()
            ends = make_wire_ends(sheet, project, wire, ctx.catalog, comps_by_id)
            gauge, color, _wire_type, _cls = resolve_conductor_spec(
                ctx,
                sheet,
                explicit_color=str(wire.color or ""),
                explicit_gauge=str(wire.gauge or ""),
                explicit_type=str(getattr(wire, "wire_type", "") or ""),
                net=net_raw,
                number=num_raw,
                ends=ends,
                wires=[wire],
                blank_gauge=wire.gauge,
            )
            text = _footprint_wire_tokens(wire.number, color, gauge)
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
    painter.set_layer("DEVICES_DETAIL")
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
    legacy_wire_note: str | None = None,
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
        _draw_footprint_captions(painter, device, component, w, h, wire_note=wire_note, legacy_wire_note=legacy_wire_note)
        _draw_item_balloon(painter, component, w, outside=_is_operator_face(device))
        return

    is_op = _draw_operator_body(painter, device, component, w, h)
    if not is_op:
        # Fill the housing background on DEVICES_DETAIL before drawing inner
        # architectural details; the exact outer (w, h) footprint rect is
        # stroked once on DEVICES after details so DXF layer DEVICES holds
        # exactly one 4-point outer footprint polyline per device.
        painter.set_layer("DEVICES_DETAIL")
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
            painter, device, component, w, h, wire_note=wire_note, legacy_wire_note=legacy_wire_note, strip_label=strip_label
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
        legacy_wire_note=legacy_wire_note,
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
    """Rotated terminal number fitted strictly inside the terminal block bounds."""

    x: float
    y: float
    size: float
    rotate: float
    rect: tuple[float, float, float, float]
    text: str = ""


def _rail_stop_id(component: Component) -> bool:
    """Generated rail stops. The block is the mark; the long id is not a shop tag."""

    return str(component.id).startswith("ES-") and str(component.properties.get("accessory") or "") == "end_stop"


def _is_strip_block(device: Device, component: Component) -> bool:
    """Terminal blocks and end stops. Other narrow parts (interlocks, aux) stay put."""

    if effective_footprint(device, component).width_mm > 12.0:
        return False
    return (device.category or "").startswith("connection.")


def plan_terminal_labels(sheet: Sheet, catalog: Catalog) -> dict[str, StripLabel]:
    """One legible rotated tag per terminal, fitted strictly inside the terminal block.

    Rotated -90 degrees along the block's vertical axis so narrow 5 mm blocks stay
    legible at every scale (1:1, 1:2, 1:3) without protruding into adjacent wire ducts
    or neighbouring devices.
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


def _plan_strip_row(sheet: Sheet, row: list[tuple[Component, float, float]]) -> dict[str, StripLabel]:
    _ = sheet
    planned: dict[str, StripLabel] = {}
    for comp, width, height in row:
        planned[comp.id] = _strip_label_inside(comp, width, height)
    return planned


def _ink_advance(text: str, size: float) -> float:
    """Rotated-tag length. The drawn font can be wider than the 0.62 em estimate."""

    estimate = caption_width(text, size)
    try:
        from panelcad.render.qt_painter import text_advance_mm

        drawn = text_advance_mm(text, size, min_size_mm=0.45)
    except Exception:
        drawn = estimate
    return max(estimate, drawn)


def _clip_ink_advance(text: str, max_len: float, size: float) -> str:
    raw = str(text or "").strip()
    if not raw or max_len <= 0:
        return ""
    if _ink_advance(raw, size) <= max_len + 1e-6:
        return raw
    kept = raw
    while len(kept) > 1 and _ink_advance(kept + "…", size) > max_len + 1e-6:
        kept = kept[:-1]
    if _ink_advance(kept + "…", size) <= max_len + 1e-6:
        return kept + "…"
    while kept and _ink_advance(kept, size) > max_len + 1e-6:
        kept = kept[:-1]
    return kept


def _strip_label_inside(
    comp: Component,
    width: float,
    height: float,
) -> StripLabel:
    """Fit a rotate=-90 tag strictly inside the terminal block's marker strip."""

    tag = str(comp.id or "").strip()
    inset_x = terminal_marker_inset_x(width)
    avail_w = max(0.3, width - 2.0 * inset_x - 0.14)
    # Rotated -90 text box width across the terminal block is size * 1.15.
    max_size_w = min(2.6, avail_w / 1.15)
    size = max(0.48, max_size_w)

    # Prefer the central marker band between top and bottom screw cages.
    term_h = min(height * 0.16, max(1.8, width * 1.4))
    inner_pad_y = min(height * 0.22, 0.3 + term_h + 0.35)
    center_h = max(height * 0.50, height - 2.0 * inner_pad_y)
    outer_pad_y = min(0.45, height * 0.03)
    full_h = max(0.8, height - 2.0 * outer_pad_y)

    # Fit vertically inside the center marker zone first, then full height down to 0.48 mm.
    min_legible = min(1.0, size)
    while size > min_legible + 1e-6 and _ink_advance(tag, size) > center_h:
        size = max(min_legible, size - 0.05)
    while size > 0.48 + 1e-6 and _ink_advance(tag, size) > full_h:
        size = max(0.48, size - 0.04)

    # Guarantee horizontal containment inside the marker strip interior.
    inner_limit = max(0.25, width - 2.0 * inset_x - 0.04)
    if size * 1.15 > inner_limit:
        size = max(0.45, inner_limit / 1.15)

    shown = _clip_ink_advance(tag, full_h, size) or tag[:1]
    adv = min(full_h, max(caption_width(shown, size), _ink_advance(shown, size)))
    box_w = size * 1.15
    cx = comp.x + width / 2.0
    cy = comp.y + height / 2.0
    # Center the rotated bounding box [x - 0.90*size, x + 0.25*size] symmetrically on cx.
    anchor_x = cx + size * 0.325
    anchor_y = cy + adv / 2.0
    rect = (anchor_x - size * 0.90, anchor_y - adv, box_w, adv)
    return StripLabel(anchor_x, anchor_y, size, -90.0, rect, text=shown)


def _draw_footprint_captions(
    painter: Painter,
    device: Device,
    component: Component,
    width: float,
    height: float,
    *,
    wire_note: str = "",
    legacy_wire_note: str | None = None,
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
        # Rotated -90 tag fitted strictly inside the terminal block bounds.
        shown = strip_label.text or tag
        try:
            painter.text(
                strip_label.x,
                strip_label.y,
                shown,
                strip_label.size,
                align="start",
                rotate=strip_label.rotate,
                min_size_mm=0.45,
            )
        except TypeError:
            painter.text(
                strip_label.x,
                strip_label.y,
                shown,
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
            painter.set_layer("DEVICES_DETAIL")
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
        band_inset = silhouette_label_inset_x(device, width)
        if width < 7.0:
            # Narrow scaled DIN modules (e.g. 18 mm 1P breakers at 1:4 = 4.3-4.5 mm)
            # still have a crisp white nameplate band; use its true interior width
            # instead of the fixed 2.4 mm wide-body margin so ref tags never vanish.
            inner = max(0.0, width - 2.0 * (band_inset + 0.25))
        else:
            inner = min(inner, max(0.0, width - 2.0 * (band_inset + 0.4)))
    else:
        body_top = component.y + 0.6
        body_bot = component.y + height - 0.8

    band_h = max(0.0, body_bot - body_top)
    if inner < 1.4 or band_h < 1.5:
        return

    tag_size = _fit_size(tag, inner, min(2.6, max(1.7, band_h * 0.24)))
    screen = _screen_scale(painter)
    if screen is not None:
        floor = 10.5 / screen
        room = min(height * 0.45, max(tag_size, band_h * 0.45))
        if floor > room:
            return
        tag_size = min(max(tag_size, floor), room)
    if use_label_band and width < 7.0:
        # Respect actual bold glyph advance on narrow nameplates so tags never touch borders.
        while tag_size > 0.85 + 1e-6 and max(caption_width(tag, tag_size), _ink_advance(tag, tag_size) * 1.06) > inner + 0.02:
            tag_size = max(0.85, tag_size - 0.08)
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
    cat = str(component.properties.get("catalog") or component.properties.get("tag") or device.name)
    # Keep room for one catalog line so a wrapped wire note never pushes it off the nameplate.
    note_wrap_height = avail_mid_bot - y_cursor
    if cat and cat != tag and inner >= 5.5:
        note_wrap_height -= 2.0

    # A resolved color can add a wire note where the raw fields drew none. Such a
    # note goes below the catalog text so the tag and catalog keep their places.
    note_below_catalog = (
        legacy_wire_note is not None and not legacy_wire_note.strip() and bool(wire_note.strip())
    )
    note_top = y_cursor

    def _draw_wire_note(below: bool) -> bool:
        nonlocal y_cursor
        if not (wire_note and inner >= 5.0 and (avail_mid_bot - y_cursor) >= 2.1):
            return False
        drew = False
        note_lines, note_size = _fit_wire_note(
            wire_note,
            inner,
            max(1.6, min(3.4, (avail_mid_bot - y_cursor) * 0.42)),
            size=1.3,
            min_size=0.95,
            max_lines=2,
            wrap_height=note_wrap_height,
        )
        for line in note_lines:
            next_y = y_cursor + note_size * 1.18
            if next_y > avail_mid_bot:
                break
            painted = _paint(line, note_size, next_y)
            if painted is None:
                break
            y_cursor = painted
            drew = True
        if below or legacy_wire_note is None or not legacy_wire_note.strip():
            return drew
        # Longer resolved notes shrink to fit the width. Keep the vertical slot the
        # raw-field note used so the catalog text below keeps its size and line breaks.
        legacy_lines, legacy_size = fit_footprint_caption(
            legacy_wire_note,
            inner,
            max(1.6, min(3.4, (avail_mid_bot - note_top) * 0.42)),
            size=1.3,
            min_size=0.95,
            max_lines=1,
        )
        if not legacy_lines:
            return drew
        legacy_y = note_top + legacy_size * 1.15
        if legacy_y > y_cursor and legacy_y <= avail_mid_bot:
            y_cursor = legacy_y
        return drew

    if not note_below_catalog:
        _draw_wire_note(False)

    xref = str(component.properties.get("xref_io") or "").strip()
    if xref and height >= 22 and inner >= 8.0 and (avail_mid_bot - y_cursor) >= 2.2:
        see = f"SEE {xref}"
        see_size = _fit_size(see, inner, 1.35)
        y_see = y_cursor + see_size * 1.15
        if y_see < avail_mid_bot:
            painter.text(cx, y_see, see, see_size, align="middle")
            y_cursor = y_see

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

    if note_below_catalog and not _draw_wire_note(True):
        # No room under the catalog text: keep the resolved note beside the tag
        # on the tag line so the catalog text stays where it was.
        side_size = 1.0
        tag_half = caption_width(tag_draw, tag_size) / 2.0
        note_w = caption_width(wire_note, side_size)
        right_limit = cx + inner / 2.0 - 0.3
        if note_w + tag_half + 0.8 <= inner / 2.0:
            painter.text(right_limit, y_tag, wire_note, side_size, align="end")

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
    painter.set_layer("DEVICES_DETAIL")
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
    painter.set_layer("DEVICES_DETAIL")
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
        omitted = omitted_unconfirmed_layout_refs(sheet, catalog) if painter.layout_is_true_scale() else []
        draw_enclosure(
            painter,
            sheet.enclosure,
            page_bounds=working_rect(sheet),
            omitted_refs=omitted,
        )
        if sheet.enclosure.draw_scale and sheet.enclosure.draw_scale > 0:
            mm_scale = float(sheet.enclosure.draw_scale)
    labels = plan_terminal_labels(sheet, catalog)
    rail_avoid = layout_label_avoid(sheet, catalog, "rail")
    tray_avoid = layout_label_avoid(sheet, catalog, "tray")
    for tray in sheet.trays:
        draw_tray(painter, tray, mm_scale=mm_scale, avoid=tray_avoid)
    for rail in sheet.rails:
        draw_rail(painter, rail, mm_scale=mm_scale, avoid=rail_avoid)
    conductor_ctx = ProjectConductorContext(project, catalog) if project is not None else None
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        note = (
            footprint_wire_note(project, comp.id, catalog=catalog, conductor_ctx=conductor_ctx)
            if project is not None
            else ""
        )
        legacy_note = legacy_footprint_wire_note(project, comp.id) if project is not None else ""
        _draw_keepout(painter, device, comp)
        draw_panel_device(
            painter,
            device,
            comp,
            base_dir=base_dir,
            wire_note=note,
            legacy_wire_note=legacy_note,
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
    painter.set_layer("DEVICES_DETAIL")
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
