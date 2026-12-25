"""Sheet-zone coordinate readout, hit-test target formatting, and Copy Ref pinning.

Pure geometry and state logic live here without top-level Qt imports so unit
tests can exercise zone math, hit-test precedence, reference formatting, and
pinning transitions without a display.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from panelcad.core.layout import is_layout_sheet
from panelcad.core.models import Sheet, Wire
from panelcad.core.zones import zone_at, zone_grid
from panelcad.render.titleblock import MARGIN, ZONE, ZONE_LABEL_MM

SEPARATOR = " \u00b7 "
HoverKind = Literal["pin", "device", "wire", "empty"]


@dataclass(frozen=True)
class HoverTarget:
    """Resolved reference for a point on a sheet."""

    sheet_label: str
    zone: str
    row_letter: str
    col: int
    row_index: int
    kind: HoverKind
    object_label: str
    text: str


@dataclass(frozen=True)
class BorderZoneLabel:
    """One zone coordinate label positioned in sheet millimetres."""

    x: float
    y: float
    text: str
    size_mm: float
    edge: Literal["top", "bottom", "left", "right"]


@dataclass(frozen=True)
class BorderZoneTick:
    """One border zone divider tick in sheet millimetres."""

    x1: float
    y1: float
    x2: float
    y2: float
    edge: Literal["top", "bottom", "left", "right"]


@dataclass(frozen=True)
class BorderZoneLayout:
    """Viewport border zone geometry matching ``render.titleblock._draw_zones`` 1:1."""

    wx: float
    wy: float
    ww: float
    wh: float
    cols: int
    rows: int
    cw: float
    rh: float
    page_w: float
    page_h: float
    bottom_band_y: float
    labels: tuple[BorderZoneLabel, ...]
    ticks: tuple[BorderZoneTick, ...]


def sheet_display_name(sheet: Sheet) -> str:
    """Stable short identifier for the sheet readout (id, falling back to title)."""

    return str(getattr(sheet, "id", "") or getattr(sheet, "title", "") or "").strip()


def format_zone(sheet: Sheet, x: float, y: float) -> tuple[str, str, int, int]:
    """Return ``(zone_text, row_letter, col, row_index)`` using ``core.zones.zone_at``."""

    row_letter, col, row_index = zone_at(sheet, float(x), float(y))
    return (f"{row_letter}{col}", row_letter, col, row_index)


def zone_cell_rect(sheet: Sheet, row_index: int, col: int) -> tuple[float, float, float, float]:
    """Return ``(x0, y0, x1, y1)`` in sheet mm for a 1-based zone cell."""

    grid = zone_grid(sheet)
    c = max(1, min(grid.cols, int(col)))
    r = max(1, min(grid.rows, int(row_index)))
    x0 = grid.wx + (c - 1) * grid.cw
    y0 = grid.wy + (r - 1) * grid.rh
    return (x0, y0, x0 + grid.cw, y0 + grid.rh)


def border_zone_layout(sheet: Sheet) -> BorderZoneLayout:
    """Compute top, bottom, left, and right border zone ticks and labels.

    Uses ``zone_grid(sheet)`` so every column centre and row centre matches
    ``render.titleblock._draw_zones`` 1:1. Top, left, and right labels sit in
    the exact same border coordinates painted by ``_draw_zones``; the viewport
    bottom band sits directly below the title-block outer frame in the bottom
    page margin ``[ph - MARGIN, ph - MARGIN + ZONE]`` so bottom column numbers
    stay visible alongside the title block.
    """

    grid = zone_grid(sheet)
    pw, ph = sheet.page.dimensions()
    bottom_y = ph - MARGIN
    labels: list[BorderZoneLabel] = []
    ticks: list[BorderZoneTick] = []

    for i in range(1, grid.cols):
        x = grid.wx + i * grid.cw
        ticks.append(BorderZoneTick(x, grid.wy - ZONE, x, grid.wy, "top"))
        ticks.append(BorderZoneTick(x, bottom_y, x, bottom_y + ZONE, "bottom"))

    for j in range(1, grid.rows):
        y = grid.wy + j * grid.rh
        ticks.append(BorderZoneTick(grid.wx - ZONE, y, grid.wx, y, "left"))
        ticks.append(BorderZoneTick(grid.wx + grid.ww, y, grid.wx + grid.ww + ZONE, y, "right"))

    for i in range(grid.cols):
        label = str(i + 1)
        cx = grid.col_center_x(i + 1)
        labels.append(BorderZoneLabel(cx, grid.wy - 2.2, label, ZONE_LABEL_MM, "top"))
        labels.append(BorderZoneLabel(cx, bottom_y + 4.8, label, ZONE_LABEL_MM, "bottom"))

    for j in range(grid.rows):
        letter = grid.row_letter(j + 1)
        cy = grid.wy + (j + 0.5) * grid.rh + 1.0
        labels.append(BorderZoneLabel(grid.wx - ZONE / 2.0, cy, letter, ZONE_LABEL_MM, "left"))
        labels.append(
            BorderZoneLabel(grid.wx + grid.ww + ZONE / 2.0, cy, letter, ZONE_LABEL_MM, "right")
        )

    return BorderZoneLayout(
        wx=grid.wx,
        wy=grid.wy,
        ww=grid.ww,
        wh=grid.wh,
        cols=grid.cols,
        rows=grid.rows,
        cw=grid.cw,
        rh=grid.rh,
        page_w=pw,
        page_h=ph,
        bottom_band_y=bottom_y,
        labels=tuple(labels),
        ticks=tuple(ticks),
    )


def point_on_sheet(sheet: Sheet, x: float, y: float) -> bool:
    """True when ``(x, y)`` lies inside the sheet page bounds ``[0, pw] x [0, ph]``."""

    pw, ph = sheet.page.dimensions()
    fx, fy = float(x), float(y)
    return 0.0 <= fx <= float(pw) and 0.0 <= fy <= float(ph)


def wire_display_label(wire: Wire | None, wire_id: str = "") -> str:
    """Format a hovered wire as ``Wire N`` (number when set, else stable id)."""

    number = str(getattr(wire, "number", "") or "").strip() if wire is not None else ""
    if number:
        return f"Wire {number}"
    ident = str(getattr(wire, "id", "") or wire_id or "").strip()
    if not ident:
        return "Wire"
    if ident.lower().startswith("wire "):
        return ident
    return f"Wire {ident}"


def format_hover_ref(sheet_name: str, zone: str, object_label: str = "") -> str:
    """Join ``Sheet``, ``Zone``, and optional ``Object`` with ``' · '``."""

    parts = [part for part in (str(sheet_name or "").strip(), str(zone or "").strip()) if part]
    obj = str(object_label or "").strip()
    if obj:
        parts.append(obj)
    return SEPARATOR.join(parts)


def resolve_hover_target(
    sheet: Sheet,
    x: float,
    y: float,
    *,
    pin_hit: tuple[str, str] | None = None,
    device_hit: str | None = None,
    wire_hit: Wire | str | None = None,
) -> HoverTarget:
    """Build a ``HoverTarget`` with strict precedence: pin > device > wire > empty."""

    sheet_name = sheet_display_name(sheet)
    zone_text, row_letter, col, row_index = format_zone(sheet, x, y)

    kind: HoverKind
    object_label: str
    if pin_hit is not None and pin_hit[0] and pin_hit[1]:
        kind = "pin"
        object_label = f"{pin_hit[0]}.{pin_hit[1]}"
    elif device_hit:
        kind = "device"
        object_label = str(device_hit).strip()
    elif wire_hit is not None:
        kind = "wire"
        if isinstance(wire_hit, str):
            found = next((w for w in sheet.wires if w.id == wire_hit), None)
            object_label = wire_display_label(found, wire_hit)
        else:
            object_label = wire_display_label(wire_hit)
    else:
        kind = "empty"
        object_label = ""

    return HoverTarget(
        sheet_label=sheet_name,
        zone=zone_text,
        row_letter=row_letter,
        col=col,
        row_index=row_index,
        kind=kind,
        object_label=object_label,
        text=format_hover_ref(sheet_name, zone_text, object_label),
    )


class HoverRefState:
    """Pinning state machine for live hover readouts and one-click Copy Ref.

    Rules:
    - While ``over_badge`` is True, hover updates are ignored so moving onto the
      badge or Copy Ref button never overwrites the target.
    - Hovering a non-empty object (pin, device, wire) updates the pinned target
      unless explicitly click-locked.
    - Moving from a hovered object across empty sheet space preserves the last
      hovered object as the pinned target so clicking Copy Ref copies the object
      the user moved away from.
    - Clicking on the sheet (on an object or empty space) explicitly locks that
      target as the pinned reference until another click, unpin, or sheet reset.
    - Triggering the Copy Ref shortcut pins and locks the active copy target.
    """

    def __init__(self) -> None:
        self.live: HoverTarget | None = None
        self.pinned: HoverTarget | None = None
        self.locked: bool = False
        self.over_badge: bool = False

    def reset(self) -> None:
        self.live = None
        self.pinned = None
        self.locked = False
        self.over_badge = False

    def set_over_badge(self, inside: bool) -> None:
        self.over_badge = bool(inside)

    def on_hover(self, target: HoverTarget) -> None:
        if self.over_badge:
            return
        self.live = target
        if self.locked:
            return
        if target.kind != "empty":
            self.pinned = target
        elif self.pinned is None or self.pinned.kind == "empty":
            self.pinned = target

    def on_click(self, target: HoverTarget) -> None:
        self.live = target
        self.pinned = target
        self.locked = True

    def on_copy_shortcut(self) -> HoverTarget | None:
        target = self.copy_target()
        if target is not None:
            self.pinned = target
            self.locked = True
        return target

    def unpin(self) -> None:
        self.locked = False
        if self.live is not None:
            self.pinned = self.live

    def copy_target(self) -> HoverTarget | None:
        if self.pinned is not None:
            return self.pinned
        return self.live

    def copy_text(self) -> str:
        target = self.copy_target()
        return target.text if target is not None else ""

    def has_distinct_pin(self) -> bool:
        return (
            self.pinned is not None
            and self.live is not None
            and self.pinned.text != self.live.text
        )


def hit_test_view(view, view_pos) -> HoverTarget | None:
    """Hit-test real scene items at viewport coordinates ``view_pos``.

    Maps viewport pixels to sheet millimetres through ``view.mapToScene`` so
    zoom and pan stay exact. Precedence is pins -> device bodies -> wires ->
    empty sheet space. Returns ``None`` when the cursor is outside the sheet
    page bounds.
    """

    try:
        sheet = view.session.sheet()
    except (KeyError, AttributeError):
        return None
    pt = view._to_point(view_pos)
    scene_pos = view.mapToScene(pt)
    x = float(scene_pos.x())
    y = float(scene_pos.y())
    if not point_on_sheet(sheet, x, y):
        return None

    layout = is_layout_sheet(sheet)
    pin = None if layout else view._pin_at(pt)
    if pin is not None:
        return resolve_hover_target(
            sheet,
            x,
            y,
            pin_hit=(str(pin.component_id), str(pin.pin_id)),
        )

    device = view._device_at(pt)
    if device is not None:
        tag = str(getattr(device, "component_id", "") or "").strip()
        if tag:
            return resolve_hover_target(sheet, x, y, device_hit=tag)

    wire_item = None if layout else view._wire_at(pt)
    if wire_item is not None and getattr(wire_item, "wire_id", ""):
        wid = str(wire_item.wire_id)
        wire_obj = next((w for w in sheet.wires if w.id == wid), None)
        return resolve_hover_target(sheet, x, y, wire_hit=wire_obj or wid)

    return resolve_hover_target(sheet, x, y)
