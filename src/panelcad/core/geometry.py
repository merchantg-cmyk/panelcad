"""Millimetre geometry. Origin top-left, Y down, rotation clockwise."""

from __future__ import annotations

from collections.abc import Sequence
from math import hypot
from typing import Literal

from pydantic import BaseModel, ConfigDict

Rotation = Literal[0, 90, 180, 270]
Side = Literal["left", "right", "top", "bottom"]

# LETTER is ANSI A. TABLOID is ANSI B. C–E are the larger ANSI sheet sizes.
# ISO A-series stays available when the scan actually measures as that sheet.
PAGE_SIZES_MM = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "LETTER": (215.9, 279.4),
    "TABLOID": (279.4, 431.8),
    "ANSI_C": (431.8, 558.8),
    "ANSI_D": (558.8, 863.6),
    "ANSI_E": (863.6, 1117.6),
}


class Point(BaseModel):
    # Schema is built on first use. Importing geometry used to build it, and
    # that build is what walked Pydantic's plugin entry points.
    model_config = ConfigDict(defer_build=True)

    x: float
    y: float


class Page(BaseModel):
    model_config = ConfigDict(defer_build=True)

    size: str = "A3"
    orientation: Literal["landscape", "portrait"] = "landscape"
    width_mm: float | None = None
    height_mm: float | None = None

    def dimensions(self) -> tuple[float, float]:
        if self.size.lower() == "custom":
            if self.width_mm is None or self.height_mm is None:
                raise ValueError("custom page requires width_mm and height_mm")
            return (self.width_mm, self.height_mm)
        w, h = PAGE_SIZES_MM[self.size.upper()]
        if self.orientation == "landscape" and w < h:
            return (h, w)
        if self.orientation == "portrait" and w > h:
            return (h, w)
        return (w, h)


def match_page_size(width_mm: float, height_mm: float) -> tuple[str, str]:
    """Nearest named sheet, or custom when nothing is within 8 mm on both axes.

    An 11×17 scan is tabloid. It does not collapse to A3.
    """

    best_name = "custom"
    best_orient = "portrait" if height_mm >= width_mm else "landscape"
    best_err = 8.0
    for name, (short, long) in PAGE_SIZES_MM.items():
        for orient, page_w, page_h in (
            ("portrait", min(short, long), max(short, long)),
            ("landscape", max(short, long), min(short, long)),
        ):
            err = max(abs(page_w - width_mm), abs(page_h - height_mm))
            if err < best_err:
                best_err = err
                best_name = name
                best_orient = orient
    return best_name, best_orient


def rotate_point(x: float, y: float, rotation: int, ox: float = 0.0, oy: float = 0.0) -> tuple[float, float]:
    dx, dy = x - ox, y - oy
    r = rotation % 360
    if r == 0:
        return (ox + dx, oy + dy)
    if r == 90:
        return (ox - dy, oy + dx)
    if r == 180:
        return (ox - dx, oy - dy)
    if r == 270:
        return (ox + dy, oy - dx)
    raise ValueError(f"rotation must be 0/90/180/270, got {rotation}")


def stub_end(x: float, y: float, side: Side, stub: float) -> tuple[float, float]:
    if side == "left":
        return (x - stub, y)
    if side == "right":
        return (x + stub, y)
    if side == "top":
        return (x, y - stub)
    return (x, y + stub)


def manhattan_route(
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    stub: float = 8.0,
) -> list[Point]:
    """Orthogonal path from pin A to pin B with a short stub out of each pin."""

    # Stubs that pass each other reverse the stroke: down past the next pin, then back.
    # A motor a few millimetres under an overload was that hook. Stop at mid-gap.
    if (a_side == "bottom" and b_side == "top" and by >= ay) or (
        a_side == "top" and b_side == "bottom" and ay >= by
    ):
        gap = abs(by - ay)
        if stub > gap / 2.0:
            stub = gap / 2.0
    sx, sy = stub_end(ax, ay, a_side, stub)
    ex, ey = stub_end(bx, by, b_side, stub)
    pts = [Point(x=ax, y=ay), Point(x=sx, y=sy)]
    # Prefer a mid vertical or horizontal depending on remaining delta.
    if a_side in ("left", "right") and b_side in ("left", "right"):
        mid_x = (sx + ex) / 2.0
        pts.extend([Point(x=mid_x, y=sy), Point(x=mid_x, y=ey)])
    elif a_side in ("top", "bottom") and b_side in ("top", "bottom"):
        mid_y = (sy + ey) / 2.0
        pts.extend([Point(x=sx, y=mid_y), Point(x=ex, y=mid_y)])
    else:
        pts.append(Point(x=ex, y=sy))
    pts.extend([Point(x=ex, y=ey), Point(x=bx, y=by)])
    # Drop exact consecutive duplicates without dropping the endpoint or stub vertices.
    cleaned: list[Point] = []
    for p in pts:
        if cleaned and cleaned[-1].x == p.x and cleaned[-1].y == p.y:
            continue
        cleaned.append(p)
    return cleaned


def collapse_collinear(
    pts: Sequence[tuple[float, float]],
    *,
    tol: float = 0.05,
) -> list[tuple[float, float]]:
    """Drop near-duplicate vertices and axis-aligned collinear interior points."""

    if not pts:
        return []
    dedup: list[tuple[float, float]] = [pts[0]]
    last_idx = len(pts) - 1
    for idx in range(1, len(pts)):
        point = pts[idx]
        if hypot(point[0] - dedup[-1][0], point[1] - dedup[-1][1]) < tol:
            if idx == last_idx and len(dedup) >= 2:
                dedup[-1] = point
            continue
        dedup.append(point)
    if len(dedup) < 3:
        return dedup
    out: list[tuple[float, float]] = [dedup[0]]
    for idx in range(1, len(dedup) - 1):
        a, b, c = out[-1], dedup[idx], dedup[idx + 1]
        col_h = abs(a[1] - b[1]) <= tol and abs(b[1] - c[1]) <= tol
        col_v = abs(a[0] - b[0]) <= tol and abs(b[0] - c[0]) <= tol
        if col_h or col_v:
            continue
        out.append(b)
    out.append(dedup[-1])
    return out


def point_to_segment_dist(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    """Euclidean distance from ``(px, py)`` to the closed segment ``(x1, y1)-(x2, y2)``."""

    dx = x2 - x1
    dy = y2 - y1
    if dy == 0.0:
        if dx == 0.0 or dx * dx <= 1e-12:
            return hypot(px - x1, py - y1)
        if dx > 0.0:
            if px <= x1:
                return hypot(px - x1, py - y1)
            if px >= x2:
                return hypot(px - x2, py - y1)
            return abs(py - y1)
        if px <= x2:
            return hypot(px - x2, py - y1)
        if px >= x1:
            return hypot(px - x1, py - y1)
        return abs(py - y1)
    if dx == 0.0:
        if dy * dy <= 1e-12:
            return hypot(px - x1, py - y1)
        if dy > 0.0:
            if py <= y1:
                return hypot(px - x1, py - y1)
            if py >= y2:
                return hypot(px - x1, py - y2)
            return abs(px - x1)
        if py <= y2:
            return hypot(px - x1, py - y2)
        if py >= y1:
            return hypot(px - x1, py - y1)
        return abs(px - x1)
    len_sq = dx * dx + dy * dy
    rx = px - x1
    ry = py - y1
    if len_sq <= 1e-12:
        return hypot(rx, ry)
    dot = rx * dx + ry * dy
    if dot <= 0.0:
        return hypot(rx, ry)
    if dot >= len_sq:
        return hypot(px - x2, py - y2)
    t = dot / len_sq
    return hypot(rx - t * dx, ry - t * dy)
