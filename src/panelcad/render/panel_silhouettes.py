"""High-detail front-elevation silhouettes and CAD footprint drawing for panel layouts.

Every primitive drawn by this module stays strictly inside the component's
footprint rectangle ``[x, x + w] x [y, y + h]`` so the rendered bounding box
matches the verified catalog / footprint dimensions to 0.000 mm.

Lineweight hierarchy (millimetres on sheet):
  - Enclosure outer wall:  0.75 mm
  - Subpanel / backplate:  0.55 mm
  - Device outer outline:  0.42 mm (drawn by layout.py BEFORE these details)
  - Duct & rail outline:   0.40 mm
  - Detail / internal:     0.18 - 0.24 mm
  - Dimension / guides:    0.16 - 0.20 mm
"""

from __future__ import annotations

import math
from typing import Any

from panelcad.core.models import Component, Device
from panelcad.core.primitives import Primitive
from panelcad.render.painter import Painter

# Engineering drafting palette — muted, high-contrast, shop-print friendly.
INK_OUTLINE = "#1b2026"
INK_DETAIL = "#4e5966"
INK_FINE = "#6c7682"
INK_DIM = "#38414b"
FILL_HOUSING_LIGHT = "#f2f4f7"
FILL_HOUSING_ALT = "#e9edf2"
FILL_HOUSING_DARK = "#c9d0d8"
FILL_LABEL_BAND = "#ffffff"
FILL_SCREEN = "#e3ebf3"
FILL_BEZEL = "#2a333d"
FILL_PE = "#d9ecc0"
FILL_ESTOP_YELLOW = "#f5d328"
FILL_ESTOP_RED = "#cf2626"
FILL_LED_GREEN = "#2d9f4e"
FILL_LED_AMBER = "#d98c1c"
FILL_LED_RED = "#cf2f2f"
FILL_RESET_BLUE = "#2b6cb0"
FILL_SWITCH = "#36404a"

DETAIL_LW = 0.20
FINE_LW = 0.16
MED_DETAIL_LW = 0.26

# Clean architectural body fills per category (subtle, never garish pastels).
_BODY_FILL: dict[str, str] = {
    "protection.breaker": "#eef0f3",
    "protection.mpcb": "#eef0f3",
    "protection.fuse": "#eceff2",
    "protection.overload": "#f0eff1",
    "switching.contactor": "#edf1f5",
    "switching.relay": "#eef2f6",
    "switching.safety": "#f6eed8",
    "timing.timer": "#f0f2f4",
    "control.plc": "#e9eef2",
    "control.hmi": "#dce2e8",
    "power.supply": "#edf0f3",
    "power.transformer": "#e8ecef",
    "drive.vfd": "#e6eaef",
    "drive.servo": "#e6eaef",
    "drive.softstarter": "#e6eaef",
    "switching.softstarter": "#e6eaef",
    "connection.terminal": "#eef1f4",
    "connection.accessory": "#d2d8df",
    "operator.pushbutton": "#e9edf1",
    "operator.light": "#e9edf1",
    "operator.selector": "#e9edf1",
    "operator.estop": "#f5d328",
}


def body_fill_for(device: Device, component: Component | None = None) -> str:
    """Muted drafting fill for a device housing."""
    cat = (device.category or "").lower()
    lid = (device.library_id or "").lower()
    ref = (component.id if component is not None else "").lower()
    if cat.startswith("connection.terminal") and (
        ".pe" in lid or "_pe" in lid or ref.endswith("-pe") or "ground" in (device.name or "").lower()
    ):
        return FILL_PE
    if cat.startswith("connection.accessory"):
        acc = str((component.properties if component else {}).get("accessory") or "").lower()
        if "end_stop" in acc or "end_stop" in lid:
            return FILL_HOUSING_DARK
        return "#d5dbe2"
    if cat in _BODY_FILL:
        return _BODY_FILL[cat]
    for key, color in _BODY_FILL.items():
        prefix = key.split(".", 1)[0]
        if cat.startswith(prefix + "."):
            return color
    return FILL_HOUSING_LIGHT


def _cx(val: float, x: float, w: float) -> float:
    return max(x, min(x + w, val))


def _cy(val: float, y: float, h: float) -> float:
    return max(y, min(y + h, val))


def _safe_rect(
    painter: Painter,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    x: float,
    y: float,
    w: float,
    h: float,
) -> None:
    x0 = _cx(rx, x, w)
    y0 = _cy(ry, y, h)
    x1 = _cx(rx + rw, x, w)
    y1 = _cy(ry + rh, y, h)
    if x1 - x0 > 0.08 and y1 - y0 > 0.08:
        painter.rect(x0, y0, x1 - x0, y1 - y0)


def _safe_line(
    painter: Painter,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    x: float,
    y: float,
    w: float,
    h: float,
) -> None:
    ax, ay = _cx(x1, x, w), _cy(y1, y, h)
    bx, by = _cx(x2, x, w), _cy(y2, y, h)
    if abs(bx - ax) > 0.02 or abs(by - ay) > 0.02:
        painter.line(ax, ay, bx, by)


def _safe_circle(
    painter: Painter,
    cx: float,
    cy: float,
    r: float,
    x: float,
    y: float,
    w: float,
    h: float,
) -> None:
    if r <= 0.08:
        return
    max_r = min(cx - x, (x + w) - cx, cy - y, (y + h) - cy)
    rr = min(r, max_r)
    if rr > 0.08:
        painter.circle(cx, cy, rr)


def _screw(
    painter: Painter,
    cx: float,
    cy: float,
    r: float,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill: str = "#dfe4ea",
) -> None:
    """Slotted terminal screw head strictly contained in the footprint."""
    max_r = min(cx - x, (x + w) - cx, cy - y, (y + h) - cy)
    rr = min(r, max_r)
    if rr < 0.25:
        return
    painter.set_fill(fill)
    painter.set_stroke(INK_DETAIL, FINE_LW)
    painter.circle(cx, cy, rr)
    d = rr * 0.62
    painter.set_fill(None)
    _safe_line(painter, cx - d, cy - d * 0.55, cx + d, cy + d * 0.55, x, y, w, h)


def _terminal_row(
    painter: Painter,
    bx: float,
    by: float,
    bw: float,
    bh: float,
    count: int,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    screws: bool = True,
) -> None:
    """Recessed row of insulating terminal pockets with optional slotted screws."""
    if count < 1 or bw < 1.5 or bh < 1.2:
        return
    painter.set_fill("#e3e7ec")
    painter.set_stroke(INK_DETAIL, FINE_LW)
    _safe_rect(painter, bx, by, bw, bh, x, y, w, h)
    pitch = bw / float(count)
    painter.set_fill(None)
    for i in range(1, count):
        sx = bx + i * pitch
        _safe_line(painter, sx, by, sx, by + bh, x, y, w, h)
    if screws and pitch >= 1.4 and bh >= 1.4:
        sr = min(pitch * 0.29, bh * 0.34, 1.35)
        for i in range(count):
            _screw(painter, bx + (i + 0.5) * pitch, by + bh * 0.5, sr, x, y, w, h, fill="#f7f9fb")


def _infer_poles(device: Device, component: Component, w: float, h: float) -> int:
    for key in ("poles", "pole_count"):
        raw = component.properties.get(key) or device.properties.get(key)
        if raw:
            try:
                p = int(raw)
                if 1 <= p <= 6:
                    return p
            except (TypeError, ValueError):
                pass
    ratio = w / max(h, 1.0)
    if ratio >= 0.42:
        return 3
    if ratio >= 0.28:
        return 2
    return 1


def _label_zone_rect(
    painter: Painter,
    lx: float,
    ly: float,
    lw: float,
    lh: float,
    x: float,
    y: float,
    w: float,
    h: float,
) -> None:
    """Crisp white nameplate area inside the silhouette for device tags & catalogs."""
    if lw < 2.0 or lh < 2.0:
        return
    painter.set_fill(FILL_LABEL_BAND)
    painter.set_stroke(INK_FINE, FINE_LW)
    _safe_rect(painter, lx, ly, lw, lh, x, y, w, h)
    painter.set_fill(None)


def _psu_label_band_fracs(
    device: Device,
    component: Component,
    w: float,
    h: float,
) -> tuple[float, float]:
    """Exact nameplate ``(top_frac, bot_frac)`` for DIN and backplate PSUs/transformers."""
    from panelcad.library.panel import effective_footprint

    fp = effective_footprint(device, component)
    is_backplate = not fp.din_rail and fp.mount == "backplate" and w >= 8 and h >= 8
    if not is_backplate or h <= 1e-6:
        return (0.24, 0.72)
    term_h = max(2.2, min(h * 0.14, 6.8))
    mh_inset = min(2.2, w * 0.12, h * 0.08)
    mh_r = max(0.35, min(0.9, w * 0.06, h * 0.05))
    bot_margin = max(4.6, mh_inset + mh_r + 1.2)
    bot_rel = max(h * 0.66, h - term_h - bot_margin)
    band_bot_rel = min(h * 0.66, bot_rel - 1.0)
    top_rel = h * 0.24
    actual_bot_rel = max(top_rel + 4.0, band_bot_rel)
    return (0.24, min(0.88, actual_bot_rel / h))


def silhouette_label_band(
    device: Device,
    component: Component,
    w: float,
    h: float,
) -> tuple[float, float]:
    """Return ``(top_frac, bot_frac)`` of the clean central label band (0..1 of height).

    Every silhouette's ``_label_zone_rect`` reads its vertical span from this
    function so drawn nameplate borders and text placement never drift apart.
    """
    cat = (device.category or "").lower()
    if cat.startswith("drive.") or "softstarter" in cat:
        return (0.34, 0.72)
    if cat.startswith("protection.breaker") or cat.startswith("protection.mpcb"):
        return (0.18, 0.48)
    if cat.startswith("protection.fuse"):
        return (0.17, 0.45)
    if cat.startswith("protection.overload"):
        return (0.14, 0.41)
    if cat.startswith("switching.contactor"):
        return (0.25, 0.67)
    if cat.startswith("switching.relay") or cat.startswith("switching.safety") or cat.startswith("timing."):
        return (0.20, 0.64)
    if cat.startswith("control.plc"):
        return (0.23, 0.65)
    if cat.startswith("power.supply") or cat.startswith("power.transformer"):
        return _psu_label_band_fracs(device, component, w, h)
    if cat.startswith("control.hmi"):
        return (0.18, 0.82)
    return (0.12, 0.88)


def silhouette_label_inset_x(device: Device, w: float) -> float:
    """Horizontal inset (mm) from device edge to the silhouette nameplate border."""
    cat = (device.category or "").lower()
    if cat.startswith("switching.contactor"):
        return max(0.4, min(1.5, w * 0.05)) * 1.6
    if cat.startswith("drive.") or "softstarter" in cat:
        return max(0.5, min(2.0, w * 0.06))
    if cat.startswith("protection.fuse"):
        return max(0.35, min(1.2, w * 0.06))
    if cat.startswith("switching.relay") or cat.startswith("switching.safety") or cat.startswith("timing."):
        return max(0.35, min(1.2, w * 0.07))
    if cat.startswith("protection.overload"):
        return max(0.4, min(1.4, w * 0.05))
    if cat.startswith("power.supply") or cat.startswith("power.transformer"):
        return max(0.4, min(1.5, w * 0.05))
    return max(0.35, min(1.4, w * 0.05))


def _draw_breaker(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """MCB / MCCB / MPCB front elevation with pole dividers, screws, and toggle/dial."""
    cat = (device.category or "").lower()
    poles = _infer_poles(device, component, w, h)
    pad = max(0.35, min(1.4, w * 0.05))
    term_h = max(2.2, min(h * 0.135, 7.5))

    # Top & bottom terminal bays
    _terminal_row(painter, x + pad, y + pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h)
    _terminal_row(
        painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h
    )

    # Vertical pole seam lines (subtle, spanning body between terminals)
    body_top = y + term_h + pad * 0.7
    body_bot = y + h - term_h - pad * 0.7
    painter.set_stroke("#b6bec7", FINE_LW)
    painter.set_fill(None)
    if poles > 1:
        for i in range(1, poles):
            px = x + (w * i) / float(poles)
            _safe_line(painter, px, body_top, px, body_bot, x, y, w, h)

    # Clean upper nameplate zone for bold tag & catalog
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    if cat.startswith("protection.mpcb"):
        # MPCB rotary handle dial + trip-setting wheel
        dial_cx = x + w * 0.5
        dial_cy = y + h * 0.65
        dial_r = min(w * 0.30, h * 0.145)
        painter.set_fill("#d5dce3")
        painter.set_stroke(INK_DETAIL, MED_DETAIL_LW)
        _safe_circle(painter, dial_cx, dial_cy, dial_r, x, y, w, h)
        # Rotary bar
        bar_w = dial_r * 1.65
        bar_h = max(1.1, dial_r * 0.42)
        painter.set_fill(FILL_SWITCH)
        painter.set_stroke(INK_OUTLINE, FINE_LW)
        _safe_rect(painter, dial_cx - bar_w / 2.0, dial_cy - bar_h / 2.0, bar_w, bar_h, x, y, w, h)
        # Small FLA dial window below right
        if w >= 12.0 and h >= 28.0:
            small_r = min(w * 0.10, h * 0.04)
            painter.set_fill(FILL_LABEL_BAND)
            painter.set_stroke(INK_DETAIL, FINE_LW)
            _safe_circle(painter, x + w * 0.72, y + h * 0.79, small_r, x, y, w, h)
    else:
        # MCB / MCCB toggle recess & linked handle bar
        rec_x = x + pad * 1.15
        rec_w = w - pad * 2.3
        rec_y = y + h * 0.54
        rec_h = h * 0.24
        painter.set_fill("#dde2e8")
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_rect(painter, rec_x, rec_y, rec_w, rec_h, x, y, w, h)
        # Inner toggle slot vertical lines per pole
        painter.set_stroke("#9aa3ad", FINE_LW)
        for i in range(poles):
            pcx = x + (i + 0.5) * (w / float(poles))
            _safe_line(painter, pcx, rec_y + 0.4, pcx, rec_y + rec_h - 0.4, x, y, w, h)
        # Dark horizontal toggle bar spanning all poles
        bar_y = rec_y + rec_h * 0.30
        bar_h = max(1.2, rec_h * 0.40)
        painter.set_fill(FILL_SWITCH)
        painter.set_stroke(INK_OUTLINE, FINE_LW)
        _safe_rect(painter, rec_x + pad * 0.4, bar_y, rec_w - pad * 0.8, bar_h, x, y, w, h)
        # ON/OFF green-red status pip
        pip_w = min(2.4, max(0.8, w * 0.14))
        pip_h = max(0.7, min(1.5, h * 0.03))
        painter.set_fill(FILL_LED_RED)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_rect(painter, x + w * 0.5 - pip_w / 2.0, rec_y - pip_h - 0.5, pip_w, pip_h, x, y, w, h)
    painter.set_fill(None)


def _draw_fuse_holder(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """Pull-out fuse holder with ribbed tab, terminals, and blown-fuse LED."""
    poles = _infer_poles(device, component, w, h)
    pad = max(0.35, min(1.2, w * 0.06))
    term_h = max(2.0, min(h * 0.13, 6.5))
    _terminal_row(painter, x + pad, y + pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h)
    _terminal_row(
        painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h
    )
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)
    # Pull-out fuse carrier block with grip ribs
    car_y = y + h * 0.50
    car_h = h * 0.30
    painter.set_fill("#d6dce3")
    painter.set_stroke(INK_DETAIL, MED_DETAIL_LW)
    _safe_rect(painter, x + pad, car_y, w - 2 * pad, car_h, x, y, w, h)
    painter.set_stroke(INK_FINE, FINE_LW)
    for k in range(1, 5):
        ry = car_y + car_h * (k / 5.0)
        _safe_line(painter, x + pad * 1.4, ry, x + w - pad * 1.4, ry, x, y, w, h)
    # Blown fuse indicator dot
    painter.set_fill(FILL_LED_AMBER)
    painter.set_stroke(INK_DETAIL, FINE_LW)
    _safe_circle(painter, x + w * 0.5, y + h * 0.83, min(w * 0.11, 0.9), x, y, w, h)
    painter.set_fill(None)


def _draw_contactor(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """IEC/NEMA contactor front elevation: 3-pole lugs, barrier ribs, faceplate, status flag."""
    poles = max(3, _infer_poles(device, component, w, h)) if w >= 16.0 else _infer_poles(device, component, w, h)
    pad = max(0.4, min(1.5, w * 0.05))
    term_h = max(2.6, min(h * 0.17, 8.5))
    _terminal_row(painter, x + pad, y + pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h)
    _terminal_row(
        painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, poles, x, y, w, h
    )
    # Central arc-chute recessed frame
    mid_y = y + h * 0.22
    mid_h = h * 0.56
    painter.set_fill("#e4e9ee")
    painter.set_stroke(INK_DETAIL, DETAIL_LW)
    _safe_rect(painter, x + pad, mid_y, w - 2 * pad, mid_h, x, y, w, h)
    # Clean crisp nameplate band
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(
        painter, x + pad * 1.6, y + h * b_top, w - 3.2 * pad, h * (b_bot - b_top), x, y, w, h
    )
    # Bottom mechanical indicator window (plunger flag)
    win_w = min(w * 0.36, 7.5)
    win_h = max(1.4, min(h * 0.06, 3.0))
    painter.set_fill("#3a4450")
    painter.set_stroke(INK_OUTLINE, FINE_LW)
    _safe_rect(painter, x + (w - win_w) / 2.0, y + h * 0.70, win_w, win_h, x, y, w, h)
    painter.set_fill(None)


def _draw_relay_or_timer(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """Slim control relay, safety relay, or timer with LED and optional rotary time dial."""
    cat = (device.category or "").lower()
    pad = max(0.35, min(1.2, w * 0.07))
    cols = max(2, min(4, int(round(w / 4.5))))
    term_h = max(2.2, min(h * 0.145, 7.0))
    _terminal_row(painter, x + pad, y + pad * 0.7, w - 2 * pad, term_h, cols, x, y, w, h)
    _terminal_row(
        painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, cols, x, y, w, h
    )
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    if cat.startswith("timing."):
        # Rotary time-range dial
        dr = min(w * 0.26, h * 0.095)
        dcx, dcy = x + w * 0.5, y + h * 0.74
        painter.set_fill(FILL_LABEL_BAND)
        painter.set_stroke(INK_DETAIL, DETAIL_LW)
        _safe_circle(painter, dcx, dcy, dr, x, y, w, h)
        _safe_line(painter, dcx, dcy, dcx + dr * 0.65, dcy - dr * 0.55, x, y, w, h)
    else:
        # Status LED indicators
        led_r = min(w * 0.07, h * 0.022, 0.9)
        led_y = y + h * 0.74
        painter.set_fill(FILL_LED_GREEN)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_circle(painter, x + w * 0.35, led_y, led_r, x, y, w, h)
        if cat.startswith("switching.safety"):
            painter.set_fill(FILL_LED_AMBER)
            _safe_circle(painter, x + w * 0.65, led_y, led_r, x, y, w, h)
    painter.set_fill(None)


def _draw_overload(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """Thermal overload relay: plug-on stabs, FLA dial, blue RESET, red STOP, bottom lugs."""
    _ = device, component
    pad = max(0.4, min(1.4, w * 0.05))
    # Upper stab/bar indicator
    stab_h = max(1.6, min(h * 0.08, 4.0))
    painter.set_fill("#cfd6dd")
    painter.set_stroke(INK_DETAIL, FINE_LW)
    for i in range(3):
        sx = x + w * (0.18 + i * 0.25)
        sw = max(1.0, w * 0.14)
        _safe_rect(painter, sx, y + 0.5, sw, stab_h, x, y, w, h)

    # Bottom terminal row (T1/T2/T3 + aux)
    term_h = max(2.4, min(h * 0.16, 7.5))
    _terminal_row(painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, 4, x, y, w, h)

    # Upper clean label band
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    # Control deck frame: FLA current dial + RESET (blue) + STOP (red)
    deck_y = y + h * 0.45
    deck_h = h * 0.30
    painter.set_fill("#e4e8ec")
    painter.set_stroke(INK_DETAIL, DETAIL_LW)
    _safe_rect(painter, x + pad, deck_y, w - 2 * pad, deck_h, x, y, w, h)

    # Circular FLA dial on left
    dial_r = min(w * 0.18, deck_h * 0.36)
    dial_cx = x + w * 0.30
    dial_cy = deck_y + deck_h * 0.50
    painter.set_fill(FILL_LABEL_BAND)
    painter.set_stroke(INK_DETAIL, DETAIL_LW)
    _safe_circle(painter, dial_cx, dial_cy, dial_r, x, y, w, h)
    _safe_line(painter, dial_cx, dial_cy, dial_cx + dial_r * 0.65, dial_cy - dial_r * 0.5, x, y, w, h)

    # Blue RESET button (round)
    btn_r = min(w * 0.10, deck_h * 0.22)
    painter.set_fill(FILL_RESET_BLUE)
    painter.set_stroke(INK_OUTLINE, FINE_LW)
    _safe_circle(painter, x + w * 0.68, deck_y + deck_h * 0.34, btn_r, x, y, w, h)

    # Red STOP/TEST button (rectangular)
    sw = max(1.8, w * 0.18)
    sh = max(1.4, deck_h * 0.28)
    painter.set_fill(FILL_LED_RED)
    painter.set_stroke(INK_OUTLINE, FINE_LW)
    _safe_rect(painter, x + w * 0.59, deck_y + deck_h * 0.60, sw, sh, x, y, w, h)
    painter.set_fill(None)


def _draw_plc(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """PLC CPU or narrow I/O module: terminal strips, LED array, RUN switch, RJ45/USB ports."""
    pad = max(0.35, min(1.4, w * 0.05))
    term_h = max(2.4, min(h * 0.145, 7.2))
    scale = component.visual_scale()
    is_wide = (w / max(scale, 1e-6)) >= 38.0 or bool(device.ports)
    n_terms = max(3, min(10, int(round(w / 3.2)))) if is_wide else max(3, min(6, int(round(w / 2.6))))

    _terminal_row(painter, x + pad, y + pad * 0.7, w - 2 * pad, term_h, n_terms, x, y, w, h)
    _terminal_row(
        painter, x + pad, y + h - term_h - pad * 0.7, w - 2 * pad, term_h, n_terms, x, y, w, h
    )

    # Clean nameplate area
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    if is_wide:
        # Status LED bar above the label band (PWR / RUN / ERR / TX / RX)
        led_y = y + h * 0.185
        led_r = min(w * 0.025, h * 0.015, 0.75)
        led_colors = (FILL_LED_GREEN, FILL_LED_GREEN, FILL_LED_AMBER, FILL_LED_AMBER, FILL_LED_RED)
        for i, col in enumerate(led_colors):
            lx = x + pad * 2.0 + i * (led_r * 3.6)
            if lx + led_r > x + w - pad:
                break
            painter.set_fill(col)
            painter.set_stroke(INK_DETAIL, FINE_LW)
            _safe_circle(painter, lx, led_y, led_r, x, y, w, h)

        # Lower front communication & mode-switch bay
        bay_y = y + h * 0.69
        bay_h = h * 0.13
        painter.set_fill("#dce2e8")
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_rect(painter, x + pad, bay_y, w - 2 * pad, bay_h, x, y, w, h)

        # RJ45 Ethernet port outline
        pj_w = min(w * 0.22, bay_h * 1.15)
        pj_h = min(bay_h * 0.72, 4.8)
        pj_x = x + pad * 1.8
        pj_y = bay_y + (bay_h - pj_h) / 2.0
        painter.set_fill(FILL_BEZEL)
        painter.set_stroke(INK_OUTLINE, FINE_LW)
        _safe_rect(painter, pj_x, pj_y, pj_w, pj_h, x, y, w, h)
        # Latch tab cutout notch
        painter.set_fill(FILL_LABEL_BAND)
        _safe_rect(painter, pj_x + pj_w * 0.30, pj_y, pj_w * 0.40, pj_h * 0.28, x, y, w, h)

        # USB / Serial port outline
        ux = pj_x + pj_w + pad * 1.4
        uw = min(w * 0.15, bay_h * 0.85)
        uh = pj_h * 0.70
        if ux + uw < x + w * 0.72:
            painter.set_fill(FILL_BEZEL)
            _safe_rect(painter, ux, bay_y + (bay_h - uh) / 2.0, uw, uh, x, y, w, h)

        # RUN / TERM / STOP slide switch on right
        sw_w = min(w * 0.16, 4.5)
        sw_h = min(bay_h * 0.62, 3.6)
        sw_x = x + w - pad * 1.8 - sw_w
        sw_y = bay_y + (bay_h - sw_h) / 2.0
        painter.set_fill(FILL_LABEL_BAND)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_rect(painter, sw_x, sw_y, sw_w, sw_h, x, y, w, h)
        painter.set_fill(FILL_SWITCH)
        _safe_rect(painter, sw_x + 0.25, sw_y + 0.25, sw_w * 0.45, sw_h - 0.5, x, y, w, h)
    else:
        # Narrow I/O card: vertical LED indicator column along lower strip
        led_r = min(w * 0.055, h * 0.015, 0.7)
        y_start = y + h * 0.69
        y_end = y + h - term_h - pad * 1.6
        if y_end - y_start >= 3.0:
            rows = 4
            cols_led = 2 if w >= 9.0 else 1
            for r in range(rows):
                ly = y_start + (r + 0.5) * ((y_end - y_start) / float(rows))
                for c in range(cols_led):
                    lx = x + w * (0.34 + c * 0.32) if cols_led == 2 else x + w * 0.5
                    painter.set_fill(FILL_LED_GREEN if (r + c) % 3 == 0 else FILL_LABEL_BAND)
                    painter.set_stroke(INK_DETAIL, FINE_LW)
                    _safe_circle(painter, lx, ly, led_r, x, y, w, h)
    painter.set_fill(None)


def _draw_vfd(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """VFD / soft starter: heatsink louvers, keypad & LCD screen, clean label band, terminals."""
    _ = device, component
    pad = max(0.5, min(2.0, w * 0.06))
    # Top ventilation / heatsink louvers
    painter.set_stroke("#9aa3ad", FINE_LW)
    painter.set_fill(None)
    vent_count = max(4, min(10, int(w / 3.2)))
    vent_top = y + pad * 0.8
    vent_bot = y + h * 0.085
    if vent_bot - vent_top >= 1.2:
        for i in range(vent_count):
            vx = x + pad * 1.2 + i * ((w - 2.4 * pad) / max(vent_count - 1, 1))
            _safe_line(painter, vx, vent_top, vx, vent_bot, x, y, w, h)

    # Integrated keypad & LCD bezel
    kp_y = y + h * 0.11
    kp_h = h * 0.20
    painter.set_fill("#dce2e8")
    painter.set_stroke(INK_DETAIL, DETAIL_LW)
    _safe_rect(painter, x + pad, kp_y, w - 2 * pad, kp_h, x, y, w, h)
    # Dark LCD screen window
    scr_w = (w - 2.8 * pad) * 0.78
    scr_h = kp_h * 0.44
    scr_x = x + (w - scr_w) / 2.0
    scr_y = kp_y + kp_h * 0.12
    painter.set_fill(FILL_BEZEL)
    painter.set_stroke(INK_OUTLINE, FINE_LW)
    _safe_rect(painter, scr_x, scr_y, scr_w, scr_h, x, y, w, h)
    # Small tactile keypad buttons (4 dots/squares)
    btn_w = max(1.0, scr_w / 5.2)
    btn_h = max(0.9, kp_h * 0.20)
    btn_y = scr_y + scr_h + kp_h * 0.12
    for i in range(4):
        bx = scr_x + i * (scr_w - btn_w) / 3.0
        col = FILL_LED_GREEN if i == 0 else (FILL_LED_RED if i == 3 else "#b5bec8")
        painter.set_fill(col)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_rect(painter, bx, btn_y, btn_w, btn_h, x, y, w, h)

    # Clean middle label band for tag / wire note / catalog
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    _label_zone_rect(painter, x + pad, y + h * b_top, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    # Lower terminal cover seam & power/control terminals
    term_y = y + h * 0.76
    term_h = min(h * 0.10, 6.5)
    _terminal_row(painter, x + pad, term_y, w - 2 * pad, term_h, 6, x, y, w, h)
    painter.set_fill(None)


def _draw_psu(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """DIN-rail power supply / control transformer: vents, screw rows, DC OK LED, Vadj pot."""
    from panelcad.library.panel import effective_footprint

    cat = (device.category or "").lower()
    fp = effective_footprint(device, component)
    is_transformer = cat.startswith("power.transformer")
    is_backplate = not fp.din_rail and fp.mount == "backplate" and w >= 8 and h >= 8

    pad = max(0.4, min(1.5, w * 0.05))
    term_h = max(2.2, min(h * 0.14, 6.8))
    if is_backplate:
        mh_inset = min(2.2, w * 0.12, h * 0.08)
        mh_r = max(0.35, min(0.9, w * 0.06, h * 0.05))
        side_pad = max(pad, mh_inset + mh_r + 1.0)
        top_y = y + pad * 0.7
        bot_margin = max(4.6, mh_inset + mh_r + 1.2)
        bot_y = max(y + h * 0.66, y + h - term_h - bot_margin)
        term_x = x + side_pad
        term_w = max(4.0, w - 2.0 * side_pad)
        band_bot_y = min(y + h * 0.66, bot_y - 1.0)
    else:
        top_y = y + pad * 0.7
        bot_y = y + h - term_h - pad * 0.7
        term_x = x + pad
        term_w = w - 2.0 * pad
        band_bot_y = y + h * 0.72

    n_top = max(3, min(6, int(round(term_w / 5.5))))
    n_bot = max(3, min(5, int(round(term_w / 6.5))))

    _terminal_row(painter, term_x, top_y, term_w, term_h, n_top, x, y, w, h)
    _terminal_row(painter, term_x, bot_y, term_w, term_h, n_bot, x, y, w, h)

    # Clean central nameplate band
    b_top, b_bot = silhouette_label_band(device, component, w, h)
    band_top_y = y + h * b_top
    band_bot_y_actual = y + h * b_bot

    # Locate DC OK LED + Vadj slotted trim-pot on the front bezel strip outside the
    # white nameplate band so they never overlap the ref tag at any scale (1:1..1:4).
    led_r = min(w * 0.04, h * 0.025, 0.85)
    pot_r = min(w * 0.055, h * 0.032, 1.15)
    led_cx = x + w - pad * 2.2 - pot_r * 3.0
    pot_cx = x + w - pad * 2.0 - pot_r
    ctrl_y: float | None = None
    ctrl_in_lower = False
    ctrl_in_upper = False
    if not is_transformer:
        lower_strip = bot_y - band_bot_y_actual
        upper_strip = band_top_y - (top_y + term_h)
        if lower_strip >= pot_r * 2.2 + 0.4:
            ctrl_y = band_bot_y_actual + lower_strip * 0.5
            ctrl_in_lower = True
        elif upper_strip >= pot_r * 2.2 + 0.4:
            ctrl_y = top_y + term_h + upper_strip * 0.5
            ctrl_in_upper = True
        else:
            ctrl_y = y + h * 0.29

    # Subtle vertical chassis vent slots (or core lamination lines) on upper/lower flanks
    painter.set_stroke("#b8c0c8", FINE_LW)
    painter.set_fill(None)
    vent_n = max(4, min(12, int(w / 2.8)))
    ctrl_left = led_cx - led_r - 0.45
    for i in range(vent_n):
        vx = x + pad * 1.4 + i * ((w - 2.8 * pad) / max(vent_n - 1, 1))
        if not (ctrl_in_upper and vx >= ctrl_left):
            _safe_line(painter, vx, top_y + term_h + 0.4, vx, y + h * 0.23, x, y, w, h)
        if bot_y > band_bot_y + 0.8 and not (ctrl_in_lower and vx >= ctrl_left):
            _safe_line(painter, vx, band_bot_y + 0.3, vx, bot_y - 0.3, x, y, w, h)

    _label_zone_rect(painter, x + pad, band_top_y, w - 2 * pad, h * (b_bot - b_top), x, y, w, h)

    # DC OK LED + Vadj slotted trim-pot for switching power supplies (not passive AC transformers)
    if not is_transformer and ctrl_y is not None:
        painter.set_fill(FILL_LED_GREEN)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        _safe_circle(painter, led_cx, ctrl_y, led_r, x, y, w, h)
        _screw(painter, pot_cx, ctrl_y, pot_r, x, y, w, h, fill="#e5e9ee")
    painter.set_fill(None)


def terminal_marker_inset_x(w: float) -> float:
    """Horizontal inset of a terminal block's white center marker strip."""

    return min(0.20, w * 0.08)


def _draw_terminal_block(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """DIN terminal block, PE ground block, end plate, or end stop."""
    cat = (device.category or "").lower()
    lid = (device.library_id or "").lower()
    acc = str((component.properties or {}).get("accessory") or "").lower()
    is_stop = "end_stop" in acc or "end_stop" in lid
    is_plate = "end_plate" in acc or "partition" in acc or "end_plate" in lid

    if is_plate:
        painter.set_stroke(INK_DETAIL, FINE_LW)
        painter.set_fill(None)
        _safe_line(painter, x + w * 0.5, y + 0.6, x + w * 0.5, y + h - 0.6, x, y, w, h)
        _safe_line(painter, x + 0.15, y + h * 0.22, x + w - 0.15, y + h * 0.22, x, y, w, h)
        _safe_line(painter, x + 0.15, y + h * 0.78, x + w - 0.15, y + h * 0.78, x, y, w, h)
        return

    if is_stop:
        # Clamp end stop with center tightening screw
        painter.set_stroke(INK_DETAIL, DETAIL_LW)
        painter.set_fill(None)
        _safe_line(painter, x + 0.3, y + h * 0.24, x + w - 0.3, y + h * 0.24, x, y, w, h)
        _safe_line(painter, x + 0.3, y + h * 0.76, x + w - 0.3, y + h * 0.76, x, y, w, h)
        _screw(painter, x + w * 0.5, y + h * 0.5, min(w * 0.34, 1.3), x, y, w, h, fill="#e5e9ee")
        return

    # Feed-through or PE ground block
    cx = x + w * 0.5
    term_h = min(h * 0.16, max(1.8, w * 1.4))
    painter.set_stroke(INK_DETAIL, FINE_LW)
    painter.set_fill("#e2e6eb" if not cat.endswith("pe") else "#cbe3a8")
    _safe_rect(painter, x + 0.25, y + 0.3, w - 0.5, term_h, x, y, w, h)
    _safe_rect(painter, x + 0.25, y + h - term_h - 0.3, w - 0.5, term_h, x, y, w, h)
    sr = min(w * 0.32, term_h * 0.35, 1.1)
    _screw(painter, cx, y + 0.3 + term_h * 0.5, sr, x, y, w, h)
    _screw(painter, cx, y + h - 0.3 - term_h * 0.5, sr, x, y, w, h)
    # Center snap-in marker strip between the top and bottom screw cages
    marker_top = y + 0.3 + term_h + 0.45
    marker_bot = y + h - 0.3 - term_h - 0.45
    marker_h = marker_bot - marker_top
    if marker_h >= 2.0 and w >= 1.0:
        inset_x = terminal_marker_inset_x(w)
        painter.set_fill(FILL_LABEL_BAND)
        painter.set_stroke("#b8c0c8", FINE_LW)
        _safe_rect(painter, x + inset_x, marker_top, w - 2.0 * inset_x, marker_h, x, y, w, h)
    painter.set_fill(None)


def _draw_hmi(
    painter: Painter, device: Device, component: Component, x: float, y: float, w: float, h: float
) -> None:
    """Door-mount HMI panel with flange, dark bezel, tinted display, and status LED."""
    _ = device, component
    flange = max(1.0, min(w, h) * 0.06)
    bezel = max(1.2, min(w, h) * 0.08)
    # Outer bezel inside mounting flange
    painter.set_fill(FILL_BEZEL)
    painter.set_stroke(INK_OUTLINE, DETAIL_LW)
    _safe_rect(painter, x + flange, y + flange, w - 2 * flange, h - 2 * flange, x, y, w, h)
    # Inner screen display
    sx = x + flange + bezel * 0.65
    sy = y + flange + bezel * 0.65
    sw = w - 2 * (flange + bezel * 0.65)
    sh = h - 2 * (flange + bezel * 0.85)
    painter.set_fill(FILL_SCREEN)
    painter.set_stroke("#64748b", FINE_LW)
    _safe_rect(painter, sx, sy, sw, sh, x, y, w, h)
    # Status LED on lower bezel
    led_r = min(bezel * 0.25, 0.9)
    painter.set_fill(FILL_LED_GREEN)
    painter.set_stroke(INK_DETAIL, FINE_LW)
    _safe_circle(painter, x + w - flange - bezel, y + h - flange - bezel * 0.35, led_r, x, y, w, h)
    painter.set_fill(None)


def draw_operator_silhouette(
    painter: Painter,
    device: Device,
    component: Component,
    x: float,
    y: float,
    w: float,
    h: float,
) -> bool:
    """22 mm operators and 40 mm E-stop with metallic bezels, actuator caps, and levers."""
    cat = (device.category or "").lower()
    role = str((component.properties or {}).get("role") or "").lower()
    lid = (device.library_id or "").lower()
    if not cat.startswith("operator.") or min(w, h) < 4.0:
        return False
    cx = x + w / 2.0
    cy = y + h / 2.0
    r = min(w, h) / 2.0

    if cat.startswith("operator.estop") or role == "estop":
        painter.set_layer("DEVICES")
        painter.set_fill(FILL_ESTOP_YELLOW)
        painter.set_stroke(INK_OUTLINE, 0.42)
        painter.rect(x, y, w, h)
        # Outer black collar + red mushroom cap + inner turn-release ring
        painter.set_layer("DEVICES_DETAIL")
        painter.set_fill("#2e343b")
        painter.circle(cx, cy, r * 0.92)
        painter.set_fill(FILL_ESTOP_RED)
        painter.set_stroke(INK_OUTLINE, 0.35)
        painter.circle(cx, cy, r * 0.84)
        painter.set_fill(None)
        painter.set_stroke("#f8c4c4", FINE_LW)
        painter.circle(cx, cy, r * 0.54)
        return True

    # Metallic outer bezel ring
    painter.set_layer("DEVICES")
    painter.set_fill("#d5dce3")
    painter.set_stroke(INK_OUTLINE, 0.38)
    painter.circle(cx, cy, r)
    painter.set_layer("DEVICES_DETAIL")

    if cat.startswith("operator.selector"):
        painter.set_fill("#2b323a")
        painter.set_stroke(INK_OUTLINE, FINE_LW)
        painter.circle(cx, cy, r * 0.72)
        # Angled rotary handle bar
        bar_w = r * 0.34
        bar_h = r * 1.48
        painter.set_fill("#4b5563")
        painter.polygon(
            [
                (cx - bar_w * 0.5, cy - bar_h * 0.5),
                (cx + bar_w * 0.5, cy - bar_h * 0.5),
                (cx + bar_w * 0.5, cy + bar_h * 0.5),
                (cx - bar_w * 0.5, cy + bar_h * 0.5),
            ]
        )
        painter.set_fill(None)
        return True

    if cat.startswith("operator.light") or "pilot" in lid:
        lens = "#38a169" if "grn" in lid or "green" in str(component.properties.get("description") or "").lower() else "#e5b833"
        painter.set_fill(lens)
        painter.set_stroke(INK_DETAIL, FINE_LW)
        painter.circle(cx, cy, r * 0.72)
        painter.set_fill(None)
        painter.set_stroke("#ffffff", FINE_LW)
        painter.circle(cx, cy, r * 0.44)
        return True

    # Pushbutton (red for NC/stop, green for NO/start)
    cap_color = "#c53030" if ("_nc" in lid or role == "stop") else "#2f855a"
    painter.set_fill(cap_color)
    painter.set_stroke(INK_DETAIL, FINE_LW)
    painter.circle(cx, cy, r * 0.72)
    painter.set_fill(None)
    painter.set_stroke("#e5e9ee", FINE_LW)
    painter.circle(cx, cy, r * 0.52)
    return True


def draw_category_silhouette(
    painter: Painter,
    device: Device,
    component: Component,
    x: float,
    y: float,
    w: float,
    h: float,
) -> bool:
    """Draw rich parametric front-elevation detail inside ``[x, x+w] x [y, y+h]``."""
    if w < 0.5 or h < 2.0:
        return False
    painter.set_layer("DEVICES_DETAIL")
    cat = (device.category or "").lower()
    if cat.startswith("protection.fuse"):
        _draw_fuse_holder(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("protection.breaker") or cat.startswith("protection.mpcb"):
        _draw_breaker(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("protection.overload"):
        _draw_overload(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("switching.contactor"):
        _draw_contactor(painter, device, component, x, y, w, h)
        return True
    if (
        cat.startswith("switching.relay")
        or cat.startswith("switching.safety")
        or cat.startswith("timing.")
    ):
        _draw_relay_or_timer(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("control.plc"):
        _draw_plc(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("control.hmi"):
        _draw_hmi(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("drive.") or "softstarter" in cat:
        _draw_vfd(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("power.supply") or cat.startswith("power.transformer"):
        _draw_psu(painter, device, component, x, y, w, h)
        return True
    if cat.startswith("connection.terminal") or cat.startswith("connection.accessory"):
        _draw_terminal_block(painter, device, component, x, y, w, h)
        return True
    return False


def draw_cad_footprint(
    painter: Painter,
    primitives: list[Any],
    x: float,
    y: float,
    w: float,
    h: float,
    true_w: float,
    true_h: float,
) -> bool:
    """Render normalized CAD vector primitives strictly inside ``[x, x+w] x [y, y+h]``.

    Returns True if at least one primitive was drawn.
    """
    if not primitives or w <= 0 or h <= 0 or true_w <= 0 or true_h <= 0:
        return False
    sx = w / true_w
    sy = h / true_h
    drawn = False
    painter.set_layer("DEVICES_DETAIL")
    painter.set_stroke(INK_DETAIL, DETAIL_LW)
    painter.set_fill(None)

    for raw in primitives:
        if isinstance(raw, Primitive):
            prim = raw
        elif isinstance(raw, dict):
            if "type" in raw:
                prim = Primitive.model_validate(raw)
            else:
                from panelcad.core.primitives import expand_draw_item

                prim = expand_draw_item(raw)
        else:
            continue

        if prim.type == "line":
            _safe_line(
                painter,
                x + prim.x * sx,
                y + prim.y * sy,
                x + prim.x2 * sx,
                y + prim.y2 * sy,
                x,
                y,
                w,
                h,
            )
            drawn = True
        elif prim.type == "rect":
            if prim.fill:
                painter.set_fill(FILL_HOUSING_ALT)
            else:
                painter.set_fill(None)
            _safe_rect(
                painter,
                x + prim.x * sx,
                y + prim.y * sy,
                prim.w * sx,
                prim.h * sy,
                x,
                y,
                w,
                h,
            )
            painter.set_fill(None)
            drawn = True
        elif prim.type == "circle":
            painter.set_fill(FILL_HOUSING_ALT if prim.fill else None)
            _safe_circle(
                painter,
                x + prim.x * sx,
                y + prim.y * sy,
                prim.r * min(sx, sy),
                x,
                y,
                w,
                h,
            )
            painter.set_fill(None)
            drawn = True
        elif prim.type == "polyline" and len(prim.points) >= 2:
            pts = [(_cx(x + px * sx, x, w), _cy(y + py * sy, y, h)) for px, py in prim.points]
            painter.polyline(pts)
            drawn = True
        elif prim.type == "arc" and prim.r > 0 and abs(prim.sweep) > 1e-6:
            from panelcad.core.primitives import arc_polyline

            pts = [
                (_cx(x + px * sx, x, w), _cy(y + py * sy, y, h))
                for px, py in arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep)
            ]
            if len(pts) >= 2:
                painter.polyline(pts)
                drawn = True
    return drawn


def resolve_part_footprint_draw(
    component: Component,
    base_dir: Any = None,
) -> tuple[list[Any], float, float] | None:
    """Look up ``footprint_draw`` from the component's assigned ``CatalogPart``, if any."""
    props = component.properties or {}
    key = str(props.get("catalog_key") or "").strip()
    if not key:
        return None
    from pathlib import Path

    from panelcad.library.parts import default_parts_catalog

    pdir = Path(base_dir) if base_dir else None
    part = default_parts_catalog(pdir).parts.get(key)
    if part is None:
        return None
    draw = getattr(part, "footprint_draw", None) or []
    if not draw or not part.has_footprint():
        return None
    return (list(draw), float(part.width_mm or 0.0), float(part.height_mm or 0.0))


def _dim_arrow(
    painter: Painter,
    tip_x: float,
    tip_y: float,
    dx: float,
    dy: float,
    size: float = 1.6,
) -> None:
    """Draw a crisp open engineering arrowhead pointing toward ``(tip_x, tip_y)``."""
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    wx = tip_x - ux * size
    wy = tip_y - uy * size
    half = size * 0.36
    painter.line(tip_x, tip_y, wx + px * half, wy + py * half)
    painter.line(tip_x, tip_y, wx - px * half, wy - py * half)


def draw_overall_dimensions(
    painter: Painter,
    x: float,
    y: float,
    dw: float,
    dh: float,
    true_w: float,
    true_h: float,
    *,
    page_bounds: tuple[float, float, float, float] | None = None,
    color: str = INK_DIM,
) -> None:
    """Overall width (above) and height (right) dimension arrows with mm values."""
    if dw < 24.0 or dh < 24.0 or true_w <= 0 or true_h <= 0:
        return
    # Skip external dims on tiny zero-origin test boxes with no room
    if page_bounds is None and (y < 9.0 or x < 3.0):
        return
    if page_bounds is not None:
        bx, by, bw, bh = page_bounds
        room_top = y - by
        room_right = (bx + bw) - (x + dw)
    else:
        room_top = y
        room_right = 20.0

    painter.set_layer("OUTLINE")
    painter.set_fill(None)
    painter.set_stroke(color, FINE_LW)

    dim_txt_size = 2.3
    arrow_sz = 1.8

    # Width dimension above top wall
    if room_top >= 8.0:
        off_y = min(5.5, max(3.2, room_top - 3.0))
        dy = y - off_y
        # Extension lines
        painter.line(x, y - 0.8, x, dy - 1.2)
        painter.line(x + dw, y - 0.8, x + dw, dy - 1.2)
        # Dimension line with centered break for text
        label = f"{true_w:.0f} mm"
        gap = max(12.0, len(label) * dim_txt_size * 0.66 + 2.4)
        mid_x = x + dw / 2.0
        if dw > gap + 6.0:
            painter.line(x, dy, mid_x - gap / 2.0, dy)
            painter.line(mid_x + gap / 2.0, dy, x + dw, dy)
        else:
            painter.line(x, dy, x + dw, dy)
        _dim_arrow(painter, x, dy, -1.0, 0.0, arrow_sz)
        _dim_arrow(painter, x + dw, dy, 1.0, 0.0, arrow_sz)
        painter.set_layer("TEXT")
        painter.text(mid_x, dy + dim_txt_size * 0.34, label, dim_txt_size, align="middle")
        painter.set_layer("OUTLINE")

    # Height dimension along right wall (fits even inside tight 6.5 mm sheet margin)
    if room_right >= 5.0:
        off_x = min(5.0, max(3.0, room_right - 2.2))
        dx = x + dw + off_x
        painter.set_stroke(color, FINE_LW)
        painter.line(x + dw + 0.8, y, dx + 1.1, y)
        painter.line(x + dw + 0.8, y + dh, dx + 1.1, y + dh)
        label = f"{true_h:.0f} mm"
        gap = max(12.0, len(label) * dim_txt_size * 0.66 + 2.4)
        mid_y = y + dh / 2.0
        if dh > gap + 6.0:
            painter.line(dx, y, dx, mid_y - gap / 2.0)
            painter.line(dx, mid_y + gap / 2.0, dx, y + dh)
        else:
            painter.line(dx, y, dx, y + dh)
        _dim_arrow(painter, dx, y, 0.0, -1.0, arrow_sz)
        _dim_arrow(painter, dx, y + dh, 0.0, 1.0, arrow_sz)
        painter.set_layer("TEXT")
        # Rotated -90 reads bottom-to-top, centered inside the break
        txt_len = len(label) * dim_txt_size * 0.62
        painter.text(
            dx + dim_txt_size * 0.32,
            mid_y + txt_len / 2.0,
            label,
            dim_txt_size,
            align="start",
            rotate=-90.0,
        )
        painter.set_layer("OUTLINE")
