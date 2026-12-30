"""Orthogonal wire routing that goes around symbols instead of through them."""

from __future__ import annotations

import heapq
import math
from typing import Iterable

from panelcad.core.geometry import Point, Side, manhattan_route, point_to_segment_dist, stub_end

GRID = 2.5
PAD = 2.5
STUB = 6.0
TURN = 2.0
CHANNEL_PAD = 4.0
CROSSING_COST = 120.0
SEPARATION_COST = 500.0
FOREIGN_TOUCH_COST = 800.0
ASTAR_CROSS_COST = 24.0
ASTAR_PARALLEL_COST = 10.0
RAIL_CLEAR = 1.5

Rect = tuple[float, float, float, float]


def _in_y_corridor(
    points: list[Point],
    y_bounds: tuple[float, float] | None,
    *,
    clear: float = RAIL_CLEAR,
) -> bool:
    """True when a route stays inside horizontal supply rails *(y_top, y_bot)*.

    No vertex may extend above ``y_top`` or below ``y_bot`` (unless an
    endpoint pin itself lies outside). Interior corners and horizontal
    segments stay at least ``clear`` inside the rails so only a genuine
    vertical rail landing touches a rail.
    """

    if y_bounds is None or len(points) < 2:
        return True
    y_top, y_bot = y_bounds
    if y_bot <= y_top:
        return True
    a_y, b_y = points[0].y, points[-1].y
    eps = 1e-4
    touch_eps = 0.4
    lo_hard = (y_top if y_top <= a_y else a_y)
    if b_y < lo_hard:
        lo_hard = b_y
    lo_hard -= eps
    hi_hard = (y_bot if y_bot >= a_y else a_y)
    if b_y > hi_hard:
        hi_hard = b_y
    hi_hard += eps
    for p in points:
        py = p.y
        if py < lo_hard or py > hi_hard:
            return False
    clean = _clean_ortho_xy(points)
    lo_in = y_top + clear - eps
    hi_in = y_bot - clear + eps
    a_near_top = y_top + touch_eps < a_y < lo_in
    b_near_top = y_top + touch_eps < b_y < lo_in
    a_near_bot = hi_in < a_y < y_bot - touch_eps
    b_near_bot = hi_in < b_y < y_bot - touch_eps
    for _px, py in clean[1:-1]:
        if py < lo_in:
            if not ((a_near_top and abs(py - a_y) <= 0.05) or (b_near_top and abs(py - b_y) <= 0.05)):
                return False
        if py > hi_in:
            if not ((a_near_bot and abs(py - a_y) <= 0.05) or (b_near_bot and abs(py - b_y) <= 0.05)):
                return False
    for (x0, y0), (x1, y1) in zip(clean, clean[1:]):
        if abs(y0 - y1) <= 0.2 and abs(x0 - x1) > 0.2:
            y = (y0 + y1) * 0.5
            if y <= y_top + touch_eps or y >= y_bot - touch_eps:
                return False
    return True


def component_aabb(x: float, y: float, width: float, height: float, rotation: int = 0, mirror: bool = False) -> Rect:
    """World AABB of a symbol rectangle [0,width]×[0,height] at (x,y)."""
    if rotation == 0 and not mirror:
        x0 = x + 0.0
        x1 = x + width
        y0 = y + 0.0
        y1 = y + height
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        return (x0, y0, x1, y1)
    r = rotation % 360
    mx = -1.0 if mirror else 1.0
    if r == 0:
        x0, x1 = x + 0.0, x + mx * width
        y0, y1 = y + 0.0, y + height
    elif r == 90:
        x0, x1 = x + 0.0, x - mx * height
        y0, y1 = y + 0.0, y + width
    elif r == 180:
        x0, x1 = x + 0.0, x - mx * width
        y0, y1 = y + 0.0, y - height
    elif r == 270:
        x0, x1 = x + 0.0, x + mx * height
        y0, y1 = y + 0.0, y - width
    else:
        raise ValueError(f"rotation must be 0/90/180/270, got {rotation}")
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return (x0, y0, x1, y1)


def expand_rect(rect: Rect, pad: float) -> Rect:
    x0, y0, x1, y1 = rect
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def _segment_hits_rect(x0: float, y0: float, x1: float, y1: float, rect: Rect) -> bool:
    eps = 0.15
    dy = y0 - y1
    if -eps <= dy <= eps:
        rx0, ry0, rx1, ry1 = rect
        if ry1 < ry0:
            ry0, ry1 = ry1, ry0
        if y0 < ry0 - eps or y0 > ry1 + eps:
            return False
        if rx1 < rx0:
            rx0, rx1 = rx1, rx0
        a, b = (x0, x1) if x0 <= x1 else (x1, x0)
        return b > rx0 + eps and a < rx1 - eps
    dx = x0 - x1
    if -eps <= dx <= eps:
        rx0, ry0, rx1, ry1 = rect
        if rx1 < rx0:
            rx0, rx1 = rx1, rx0
        if x0 < rx0 - eps or x0 > rx1 + eps:
            return False
        if ry1 < ry0:
            ry0, ry1 = ry1, ry0
        a, b = (y0, y1) if y0 <= y1 else (y1, y0)
        return b > ry0 + eps and a < ry1 - eps
    return False


def _is_stub_seg(a: Point, b: Point) -> bool:
    return abs(a.x - b.x) + abs(a.y - b.y) <= STUB + 1.5


def path_as_obstacles(
    points: list[Point],
    *,
    half: float = 1.4,
    skip_stubs: bool = True,
) -> list[Rect]:
    """Fatten path segments into thin rectangles so later wires can miss them."""

    if len(points) < 2:
        return []
    segs = list(zip(points, points[1:]))
    if skip_stubs and len(segs) >= 3:
        if _is_stub_seg(*segs[0]):
            segs = segs[1:]
        if segs and _is_stub_seg(*segs[-1]):
            segs = segs[:-1]
    rects: list[Rect] = []
    for a, b in segs:
        if abs(a.y - b.y) <= 0.2:
            x0, x1 = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
            rects.append((x0, a.y - half, x1, a.y + half))
        elif abs(a.x - b.x) <= 0.2:
            y0, y1 = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            rects.append((a.x - half, y0, a.x + half, y1))
        else:
            x0, x1 = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
            y0, y1 = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            rects.append((x0 - half, y0 - half, x1 + half, y1 + half))
    return rects


ALIGN = 0.75
MIN_RUN = 8.0
SEP = GRID
# Closer than this and a different number sits on the stroke. One grid step (2.5 mm) stays.
LANE_GAP = 2.0


def _seg_kind(a: Point, b: Point) -> str:
    if abs(a.y - b.y) <= ALIGN:
        return "h"
    if abs(a.x - b.x) <= ALIGN:
        return "v"
    return ""


def _runs(
    points: list[Point], *, skip_stubs: bool = True, min_run: float = MIN_RUN
) -> list[tuple[str, float, float, float, int]]:
    """Long axis-aligned runs: (kind, channel, lo, hi, seg_index)."""

    out: list[tuple[str, float, float, float, int]] = []
    n = len(points)
    for i in range(n - 1):
        a, b = points[i], points[i + 1]
        kind = _seg_kind(a, b)
        if not kind:
            continue
        if skip_stubs and n >= 3 and (i == 0 or i == n - 2) and _is_stub_seg(a, b):
            continue
        if kind == "h":
            lo, hi = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
            ch = (a.y + b.y) / 2.0
        else:
            lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            ch = (a.x + b.x) / 2.0
        if hi - lo >= min_run:
            out.append((kind, ch, lo, hi, i))
    return out


_Run = tuple[str, float, float, float, int]


def _coincident_run_length_runs(r1: list[_Run], r2: list[_Run]) -> float:
    total = 0.0
    for kind, ch, lo, hi, _i in r1:
        for okind, och, olo, ohi, _j in r2:
            if kind != okind or abs(ch - och) > ALIGN:
                continue
            total += max(0.0, min(hi, ohi) - max(lo, olo))
    return total


def coincident_run_length(p1: list[Point], p2: list[Point]) -> float:
    """How many millimetres two paths share a collinear stacked run. Crossings do not count."""

    return _coincident_run_length_runs(_runs(p1), _runs(p2))


def needs_separation(points: list[Point], others: list[list[Point]]) -> bool:
    """True when *points* sits on another number, or runs in its lane for a full run."""

    if not others:
        return False
    pts_05 = _runs(points, skip_stubs=False, min_run=0.5)
    others_05 = [_runs(other, skip_stubs=False, min_run=0.5) for other in others]
    if _shared_lane_length_runs(pts_05, others_05, min_len=0.5) > 0.5:
        return True
    pts_2 = _runs(points, min_run=2.0)
    return any(_wide_overlap_runs(pts_2, _runs(other, min_run=2.0)) > 0.0 for other in others)


def _shared_lane_length_runs(
    pts_runs: list[_Run], others_runs: list[list[_Run]], *, min_len: float = 0.5
) -> float:
    total = 0.0
    for kind, ch, lo, hi, _i in pts_runs:
        for oruns in others_runs:
            for okind, och, olo, ohi, _j in oruns:
                if kind != okind or abs(ch - och) > ALIGN:
                    continue
                span = min(hi, ohi) - max(lo, olo)
                if span > min_len:
                    total += span
    return total


def shared_lane_length(points: list[Point], others: list[list[Point]], *, min_len: float = 0.5) -> float:
    """Collinear overlap with *others* on the same channel. Any run longer than *min_len* counts."""

    return _shared_lane_length_runs(
        _runs(points, skip_stubs=False, min_run=min_len),
        [_runs(other, skip_stubs=False, min_run=min_len) for other in others],
        min_len=min_len,
    )


def _copy_pts(points: list[Point]) -> list[Point]:
    return [Point(x=p.x, y=p.y) for p in points]


def _dedupe_pts(points: list[Point]) -> list[Point]:
    if not points:
        return points
    p0 = points[0]
    px, py = p0.x, p0.y
    out = [Point(x=px, y=py)]
    for p in points[1:]:
        nx, ny = p.x, p.y
        dx = px - nx
        if -1e-6 < dx < 1e-6:
            dy = py - ny
            if -1e-6 < dy < 1e-6:
                continue
        out.append(Point(x=nx, y=ny))
        px, py = nx, ny
    return out


_ORTHO_TOL = 1e-3


def _clean_ortho_xy(
    points: list[Point], *, tol: float = _ORTHO_TOL
) -> list[tuple[float, float]]:
    """Read-only tuple equivalent of ``_clean_ortho_points`` with zero ``Point`` allocations."""

    if not points:
        return []
    p0 = points[0]
    a0 = (p0.x, p0.y)
    pn = points[-1]
    b0 = (pn.x, pn.y)
    px, py = a0
    pts: list[tuple[float, float]] = [a0]
    for p in points[1:]:
        nx, ny = p.x, p.y
        if -1e-6 < px - nx < 1e-6 and -1e-6 < py - ny < 1e-6:
            continue
        pts.append((nx, ny))
        px, py = nx, ny
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        simp: list[tuple[float, float]] = [pts[0]]
        ax, ay = pts[0]
        for nx, ny in pts[1:-1]:
            if -tol <= ax - nx <= tol and -tol <= ay - ny <= tol:
                changed = True
                continue
            simp.append((nx, ny))
            ax, ay = nx, ny
        lx, ly = pts[-1]
        if -tol <= ax - lx <= tol and -tol <= ay - ly <= tol and len(simp) >= 2:
            simp[-1] = pts[-1]
            changed = True
        else:
            simp.append(pts[-1])
        out: list[tuple[float, float]] = [simp[0]]
        n_simp = len(simp)
        for idx in range(1, n_simp - 1):
            ax, ay = out[-1]
            bx, by = simp[idx]
            cx, cy = simp[idx + 1]
            if (-tol <= ay - by <= tol and -tol <= by - cy <= tol) or (
                -tol <= ax - bx <= tol and -tol <= bx - cx <= tol
            ):
                changed = True
                continue
            out.append((bx, by))
        out.append(simp[-1])
        dedup: list[tuple[float, float]] = [out[0]]
        px, py = out[0]
        for nx, ny in out[1:]:
            if -1e-6 < px - nx < 1e-6 and -1e-6 < py - ny < 1e-6:
                continue
            dedup.append((nx, ny))
            px, py = nx, ny
        if len(dedup) != len(out):
            changed = True
        pts = dedup
    if pts:
        pts[0] = a0
        pts[-1] = b0
    return pts


def _restore_ortho(points: list[Point]) -> list[Point]:
    """Keep a pulled path orthogonal without moving the pin endpoints."""

    if len(points) < 2:
        return points
    last = points[-1]
    out = [Point(x=points[0].x, y=points[0].y)]
    for p in points[1:]:
        prev = out[-1]
        if abs(prev.x - p.x) < 1e-6 and abs(prev.y - p.y) < 1e-6:
            continue
        if abs(prev.x - p.x) < 1e-6 or abs(prev.y - p.y) < 1e-6:
            out.append(Point(x=p.x, y=p.y))
            continue
        arriving = abs(p.x - last.x) < 1e-6 and abs(p.y - last.y) < 1e-6
        if arriving:
            out.append(Point(x=prev.x, y=p.y))
            out.append(Point(x=p.x, y=p.y))
        else:
            out.append(Point(x=p.x, y=prev.y))
            out.append(Point(x=p.x, y=p.y))
    return _dedupe_pts(out)


def _nudge_seg(points: list[Point], i: int, kind: str, delta: float) -> list[Point] | None:
    n = len(points)
    if i < 0 or i >= n - 1:
        return None
    out = _copy_pts(points)
    a, b = out[i], out[i + 1]
    if kind == "h":
        ny = a.y + delta
        a.y = ny
        b.y = ny
    else:
        nx = a.x + delta
        a.x = nx
        b.x = nx
    # Pin ends stay put.
    out[0] = Point(x=points[0].x, y=points[0].y)
    out[-1] = Point(x=points[-1].x, y=points[-1].y)
    return _restore_ortho(out)


def nearest_run(points: list[Point], x: float, y: float, max_dist: float = 4.0) -> tuple[int, str] | None:
    """Index and kind of the closest H/V segment, or None if farther than max_dist."""

    best: tuple[int, str] | None = None
    best_d = max_dist
    for i, (a, b) in enumerate(zip(points, points[1:])):
        if abs(a.x - b.x) <= 1e-6 and abs(a.y - b.y) <= 1e-6:
            continue
        kind = _seg_kind(a, b)
        if not kind:
            continue
        d = point_to_segment_dist(x, y, a.x, a.y, b.x, b.y)
        if d < best_d:
            best_d = d
            best = (i, kind)
    return best


def _clean_ortho_points(points: list[Point], *, tol: float = _ORTHO_TOL) -> list[Point]:
    """Drop duplicate vertices and strictly collinear interior vertices."""

    if not points:
        return points
    return [Point(x=x, y=y) for x, y in _clean_ortho_xy(points, tol=tol)]


def nearest_corner(points: list[Point], x: float, y: float, max_dist: float = 4.0) -> int | None:
    """Index of the closest interior corner, or None if farther than max_dist."""

    best: int | None = None
    best_d = max_dist
    for i in range(1, len(points) - 1):
        p = points[i]
        d = ((x - p.x) ** 2 + (y - p.y) ** 2) ** 0.5
        if d < best_d:
            best_d = d
            best = i
    return best


def _pin_stub_len(span: float, stub: float, *, both_ends: bool = False) -> float:
    """Stub offset along a pin's exit side so jogs clear adjacent pins."""

    if stub <= 0.0 or span <= _ORTHO_TOL:
        return 0.0
    if both_ends:
        if span >= 2.0 * stub + 1.0:
            return stub
        return min(stub, span / 3.0)
    if span >= stub + 1.0:
        return stub
    return min(stub, span * 0.5)


def set_run_channel(
    points: list[Point],
    i: int,
    kind: str,
    channel: float,
    *,
    stub: float = STUB,
    slide_start: bool = False,
    slide_end: bool = False,
) -> list[Point]:
    """Pull one orthogonal run onto a new X (vertical) or Y (horizontal) channel.

    Pin-adjacent runs keep an exit stub of ``stub`` (default ``STUB``) along the
    pin side so the jog clears neighbouring terminals. Rail-attached runs pass
    ``slide_start=True`` or ``slide_end=True`` so the rail endpoint slides along
    the rail instead of jogging off it.
    """

    n = len(points)
    if n < 2 or i < 0 or i >= n - 1 or kind not in ("h", "v"):
        return _copy_pts(points)
    a, b = points[i], points[i + 1]
    cur = (a.y + b.y) / 2.0 if kind == "h" else (a.x + b.x) / 2.0
    if abs(channel - cur) <= _ORTHO_TOL:
        return _copy_pts(points)
    at_start = i == 0
    at_end = i + 1 == n - 1
    slide_a = at_start and slide_start
    slide_b = at_end and slide_end
    a0 = Point(x=points[0].x, y=points[0].y)
    b0 = Point(x=points[-1].x, y=points[-1].y)
    if slide_a:
        a0 = Point(x=a0.x, y=channel) if kind == "h" else Point(x=channel, y=a0.y)
    if slide_b:
        b0 = Point(x=b0.x, y=channel) if kind == "h" else Point(x=channel, y=b0.y)

    need_stub_a = at_start and not slide_a
    need_stub_b = at_end and not slide_b
    span = abs(b.x - a.x) if kind == "h" else abs(b.y - a.y)
    off = _pin_stub_len(span, stub, both_ends=(need_stub_a and need_stub_b))
    sa_off = off if need_stub_a else 0.0
    sb_off = off if need_stub_b else 0.0

    out: list[Point] = [a0] if at_start else _copy_pts(points[:i])
    if kind == "h":
        sign = 1.0 if b.x >= a.x else -1.0
        start_x = a.x + sign * sa_off
        end_x = b.x - sign * sb_off
        if need_stub_a and sa_off > _ORTHO_TOL:
            out.append(Point(x=start_x, y=a0.y))
        na = Point(x=start_x, y=channel)
        nb = Point(x=end_x, y=channel)
        if not at_start:
            prev = out[-1]
            if abs(prev.x - na.x) > _ORTHO_TOL and abs(prev.y - na.y) > _ORTHO_TOL:
                out.append(Point(x=na.x, y=prev.y))
        out.append(na)
        out.append(nb)
        if not at_end:
            nxt = points[i + 2]
            if abs(nb.x - nxt.x) > _ORTHO_TOL and abs(nb.y - nxt.y) > _ORTHO_TOL:
                out.append(Point(x=nb.x, y=nxt.y))
            out.extend(_copy_pts(points[i + 2 :]))
        else:
            if need_stub_b and sb_off > _ORTHO_TOL:
                out.append(Point(x=end_x, y=b0.y))
            out.append(b0)
    else:
        sign = 1.0 if b.y >= a.y else -1.0
        start_y = a.y + sign * sa_off
        end_y = b.y - sign * sb_off
        if need_stub_a and sa_off > _ORTHO_TOL:
            out.append(Point(x=a0.x, y=start_y))
        na = Point(x=channel, y=start_y)
        nb = Point(x=channel, y=end_y)
        if not at_start:
            prev = out[-1]
            if abs(prev.x - na.x) > _ORTHO_TOL and abs(prev.y - na.y) > _ORTHO_TOL:
                out.append(Point(x=prev.x, y=na.y))
        out.append(na)
        out.append(nb)
        if not at_end:
            nxt = points[i + 2]
            if abs(nb.x - nxt.x) > _ORTHO_TOL and abs(nb.y - nxt.y) > _ORTHO_TOL:
                out.append(Point(x=nxt.x, y=nb.y))
            out.extend(_copy_pts(points[i + 2 :]))
        else:
            if need_stub_b and sb_off > _ORTHO_TOL:
                out.append(Point(x=b0.x, y=end_y))
            out.append(b0)
    cleaned = _clean_ortho_points(out)
    cleaned[0] = a0
    cleaned[-1] = b0
    return cleaned


def move_wire_corner(
    points: list[Point],
    index: int,
    nx: float,
    ny: float,
    *,
    stub: float = STUB,
    slide_start: bool = False,
    slide_end: bool = False,
) -> list[Point]:
    """Move interior corner *index* to *(nx, ny)* keeping pin exits clear and segments orthogonal."""

    n = len(points)
    if n < 3 or index <= 0 or index >= n - 1:
        return _copy_pts(points)
    cur = points[index]
    if abs(cur.x - nx) <= _ORTHO_TOL and abs(cur.y - ny) <= _ORTHO_TOL:
        return _copy_pts(points)
    a0 = Point(x=points[0].x, y=points[0].y)
    b0 = Point(x=points[-1].x, y=points[-1].y)
    in_kind = _seg_kind(points[index - 1], cur)
    out_kind = _seg_kind(cur, points[index + 1])
    if not in_kind or not out_kind:
        pts = _copy_pts(points)
        pts[index] = Point(x=nx, y=ny)
        pts[0] = a0
        pts[-1] = b0
        return _clean_ortho_points(_restore_ortho(pts))

    pts = _copy_pts(points)

    # Pre-compute both endpoint stub clamps before constructing left/right or
    # sliding a0/b0 so both sides share the exact final (nx, ny) and stay orthogonal.
    for _ in range(2):
        prev_nx, prev_ny = nx, ny
        if index - 1 == 0 and not slide_start:
            if in_kind == "h":
                span_a = abs(cur.x - a0.x)
                sign_a = 1.0 if cur.x > a0.x else (-1.0 if cur.x < a0.x else (1.0 if nx >= a0.x else -1.0))
                if abs(ny - a0.y) <= _ORTHO_TOL:
                    min_keep = min(stub, span_a) if stub > 0.0 and span_a > _ORTHO_TOL else 0.0
                    if min_keep > _ORTHO_TOL and (nx - a0.x) * sign_a < min_keep:
                        nx = a0.x + sign_a * min_keep
            else:
                span_a = abs(cur.y - a0.y)
                sign_a = 1.0 if cur.y > a0.y else (-1.0 if cur.y < a0.y else (1.0 if ny >= a0.y else -1.0))
                if abs(nx - a0.x) <= _ORTHO_TOL:
                    min_keep = min(stub, span_a) if stub > 0.0 and span_a > _ORTHO_TOL else 0.0
                    if min_keep > _ORTHO_TOL and (ny - a0.y) * sign_a < min_keep:
                        ny = a0.y + sign_a * min_keep
        if index + 1 == n - 1 and not slide_end:
            if out_kind == "h":
                span_b = abs(cur.x - b0.x)
                sign_b = 1.0 if cur.x > b0.x else (-1.0 if cur.x < b0.x else (1.0 if nx >= b0.x else -1.0))
                if abs(ny - b0.y) <= _ORTHO_TOL:
                    min_keep = min(stub, span_b) if stub > 0.0 and span_b > _ORTHO_TOL else 0.0
                    if min_keep > _ORTHO_TOL and (nx - b0.x) * sign_b < min_keep:
                        nx = b0.x + sign_b * min_keep
            else:
                span_b = abs(cur.y - b0.y)
                sign_b = 1.0 if cur.y > b0.y else (-1.0 if cur.y < b0.y else (1.0 if ny >= b0.y else -1.0))
                if abs(nx - b0.x) <= _ORTHO_TOL:
                    min_keep = min(stub, span_b) if stub > 0.0 and span_b > _ORTHO_TOL else 0.0
                    if min_keep > _ORTHO_TOL and (ny - b0.y) * sign_b < min_keep:
                        ny = b0.y + sign_b * min_keep
        if abs(nx - prev_nx) <= _ORTHO_TOL and abs(ny - prev_ny) <= _ORTHO_TOL:
            break

    if abs(cur.x - nx) <= _ORTHO_TOL and abs(cur.y - ny) <= _ORTHO_TOL:
        return _copy_pts(points)

    if index - 1 == 0:
        if slide_start:
            if in_kind == "h":
                a0 = Point(x=a0.x, y=ny)
            else:
                a0 = Point(x=nx, y=a0.y)
            left = [a0]
        elif in_kind == "h":
            span_a = abs(cur.x - a0.x)
            sign = 1.0 if cur.x > a0.x else (-1.0 if cur.x < a0.x else (1.0 if nx >= a0.x else -1.0))
            if abs(ny - a0.y) <= _ORTHO_TOL:
                left = [a0]
            else:
                s_a = min(stub, max(span_a, abs(nx - a0.x))) if stub > 0.0 else 0.0
                if s_a > _ORTHO_TOL:
                    sx = a0.x + sign * s_a
                    left = [a0, Point(x=sx, y=a0.y), Point(x=sx, y=ny)]
                else:
                    left = [a0, Point(x=a0.x, y=ny)]
        else:
            span_a = abs(cur.y - a0.y)
            sign = 1.0 if cur.y > a0.y else (-1.0 if cur.y < a0.y else (1.0 if ny >= a0.y else -1.0))
            if abs(nx - a0.x) <= _ORTHO_TOL:
                left = [a0]
            else:
                s_a = min(stub, max(span_a, abs(ny - a0.y))) if stub > 0.0 else 0.0
                if s_a > _ORTHO_TOL:
                    sy = a0.y + sign * s_a
                    left = [a0, Point(x=a0.x, y=sy), Point(x=nx, y=sy)]
                else:
                    left = [a0, Point(x=nx, y=a0.y)]
    else:
        prev2 = pts[index - 2]
        prev1 = pts[index - 1]
        left = pts[: index - 1]
        if in_kind == "h":
            if _seg_kind(prev2, prev1) == "v":
                left.append(Point(x=prev1.x, y=ny))
            else:
                left.append(prev1)
                left.append(Point(x=prev1.x, y=ny))
        else:
            if _seg_kind(prev2, prev1) == "h":
                left.append(Point(x=nx, y=prev1.y))
            else:
                left.append(prev1)
                left.append(Point(x=nx, y=prev1.y))

    if index + 1 == n - 1:
        if slide_end:
            if out_kind == "h":
                b0 = Point(x=b0.x, y=ny)
            else:
                b0 = Point(x=nx, y=b0.y)
            right = [b0]
        elif out_kind == "h":
            span_b = abs(cur.x - b0.x)
            sign = 1.0 if cur.x > b0.x else (-1.0 if cur.x < b0.x else (1.0 if nx >= b0.x else -1.0))
            if abs(ny - b0.y) <= _ORTHO_TOL:
                right = [b0]
            else:
                s_b = min(stub, max(span_b, abs(nx - b0.x))) if stub > 0.0 else 0.0
                if s_b > _ORTHO_TOL:
                    ex = b0.x + sign * s_b
                    right = [Point(x=ex, y=ny), Point(x=ex, y=b0.y), b0]
                else:
                    right = [Point(x=b0.x, y=ny), b0]
        else:
            span_b = abs(cur.y - b0.y)
            sign = 1.0 if cur.y > b0.y else (-1.0 if cur.y < b0.y else (1.0 if ny >= b0.y else -1.0))
            if abs(nx - b0.x) <= _ORTHO_TOL:
                right = [b0]
            else:
                s_b = min(stub, max(span_b, abs(ny - b0.y))) if stub > 0.0 else 0.0
                if s_b > _ORTHO_TOL:
                    ey = b0.y + sign * s_b
                    right = [Point(x=nx, y=ey), Point(x=b0.x, y=ey), b0]
                else:
                    right = [Point(x=nx, y=b0.y), b0]
    else:
        nxt1 = pts[index + 1]
        nxt2 = pts[index + 2]
        if out_kind == "h":
            if _seg_kind(nxt1, nxt2) == "v":
                right = [Point(x=nxt1.x, y=ny), *pts[index + 2 :]]
            else:
                right = [Point(x=nxt1.x, y=ny), nxt1, *pts[index + 2 :]]
        else:
            if _seg_kind(nxt1, nxt2) == "h":
                right = [Point(x=nx, y=nxt1.y), *pts[index + 2 :]]
            else:
                right = [Point(x=nx, y=nxt1.y), nxt1, *pts[index + 2 :]]

    out = [*left, Point(x=nx, y=ny), *right]
    cleaned = _clean_ortho_points(out)
    cleaned[0] = a0
    cleaned[-1] = b0
    return cleaned


def _is_spike(a: Point, b: Point, c: Point) -> bool:
    """True when B runs past A–C and the stroke comes back along itself.

    A one-grid stub (2.5 mm) is left. The wire number sits on that stub. A
    longer hook, such as a 6 mm exit that passes the next pin, is removed.
    """

    col_h = abs(a.y - b.y) <= 0.05 and abs(b.y - c.y) <= 0.05
    col_v = abs(a.x - b.x) <= 0.05 and abs(b.x - c.x) <= 0.05
    if col_h:
        lo, hi = (a.x, c.x) if a.x <= c.x else (c.x, a.x)
        if b.x < lo:
            extra = lo - b.x
        elif b.x > hi:
            extra = b.x - hi
        else:
            return False
        return extra >= 2.0
    if col_v:
        lo, hi = (a.y, c.y) if a.y <= c.y else (c.y, a.y)
        if b.y < lo:
            extra = lo - b.y
        elif b.y > hi:
            extra = b.y - hi
        else:
            return False
        return extra >= 2.0
    return False


def drop_retraces(points: list[Point]) -> list[Point]:
    """Remove an out-and-back along one line. The lead was being stroked twice."""

    pts = _dedupe_pts(points)
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        out = [pts[0]]
        index = 1
        while index < len(pts) - 1:
            if _is_spike(out[-1], pts[index], pts[index + 1]):
                changed = True
                index += 1
                continue
            out.append(pts[index])
            index += 1
        out.append(pts[-1])
        pts = _dedupe_pts(out)
    return pts


def _covered_runs(points: list[Point]) -> tuple:
    """Union of horizontal and vertical ink, so a there-and-back compares equal."""

    horizontal: dict[float, list[list[float]]] = {}
    vertical: dict[float, list[list[float]]] = {}
    for start, end in zip(points, points[1:]):
        if abs(start.y - end.y) <= 0.05:
            key = round((start.y + end.y) / 2.0, 2)
            lo, hi = sorted((start.x, end.x))
            horizontal.setdefault(key, []).append([lo, hi])
        elif abs(start.x - end.x) <= 0.05:
            key = round((start.x + end.x) / 2.0, 2)
            lo, hi = sorted((start.y, end.y))
            vertical.setdefault(key, []).append([lo, hi])

    def merge(groups: dict[float, list[list[float]]]) -> tuple:
        found = []
        for key, spans in sorted(groups.items()):
            spans.sort()
            merged = [spans[0]]
            for lo, hi in spans[1:]:
                if lo <= merged[-1][1] + 0.05:
                    merged[-1][1] = max(merged[-1][1], hi)
                else:
                    merged.append([lo, hi])
            found.append((key, tuple((round(lo, 2), round(hi, 2)) for lo, hi in merged)))
        return tuple(found)

    return (merge(horizontal), merge(vertical))


def present_route(points: list[Point]) -> list[Point]:
    """Drop a hook that draws a second stroke. Keep a backtrack that adds no ink.

    A lead that runs past the next pin and returns on the same line covers the
    same pixels either way. Removing those vertices moves the wire number.
    A hook that leaves the column does draw a second stroke, and that one goes.
    """

    cleaned = drop_retraces(points)
    if _covered_runs(points) == _covered_runs(cleaned):
        return _dedupe_pts(points)
    return cleaned


def _wide_overlap_runs(r1: list[_Run], r2: list[_Run]) -> float:
    total = 0.0
    for kind, ch, lo, hi, _i in r1:
        for okind, och, olo, ohi, _j in r2:
            if kind != okind:
                continue
            gap = abs(ch - och)
            if gap >= LANE_GAP:
                continue
            overlap = min(hi, ohi) - max(lo, olo)
            if overlap >= MIN_RUN:
                total += overlap
    return total


def _wide_overlap(p1: list[Point], p2: list[Point]) -> float:
    """Shared length of different conductors that are closer than one lane."""

    return _wide_overlap_runs(_runs(p1, min_run=2.0), _runs(p2, min_run=2.0))


def _crowd_cost_runs(
    pts_8: list[_Run],
    pts_2: list[_Run],
    same_8: list[list[_Run]],
    other_8: list[list[_Run]],
    other_2: list[list[_Run]],
) -> float:
    tight = sum(_coincident_run_length_runs(pts_8, r) for r in same_8)
    tight += sum(_coincident_run_length_runs(pts_8, r) for r in other_8)
    wide = sum(_wide_overlap_runs(pts_2, r) for r in other_2)
    return tight + wide


def _crowd_cost(points: list[Point], same: list[list[Point]], other: list[list[Point]]) -> float:
    return _crowd_cost_runs(
        _runs(points),
        _runs(points, min_run=2.0),
        [_runs(p) for p in same],
        [_runs(p) for p in other],
        [_runs(p, min_run=2.0) for p in other],
    )


def _crowd_segment_runs(
    pts_8: list[_Run],
    pts_2: list[_Run],
    same_8: list[list[_Run]],
    other_2: list[list[_Run]],
) -> tuple[str, int] | None:
    found: tuple[float, str, int] | None = None

    def take(pts_runs: list[_Run], path_runs_list: list[list[_Run]], *, wide: bool) -> None:
        nonlocal found
        limit = LANE_GAP if wide else ALIGN + 1e-6
        for kind, ch, lo, hi, index in pts_runs:
            for path_runs in path_runs_list:
                for okind, och, olo, ohi, _j in path_runs:
                    if kind != okind:
                        continue
                    gap = abs(ch - och)
                    if gap >= limit:
                        continue
                    overlap = min(hi, ohi) - max(lo, olo)
                    # A different number on this channel counts at half a millimetre.
                    # A long near-miss still has to be a real run. The same number may share a trunk.
                    need = 0.5 if wide and gap <= ALIGN else MIN_RUN
                    if overlap <= need:
                        continue
                    if found is None or overlap > found[0]:
                        found = (overlap, kind, index)

    take(pts_8, same_8, wide=False)
    take(pts_2, other_2, wide=True)
    if found is None:
        return None
    return found[1], found[2]


def _crowd_segment(
    points: list[Point], same: list[list[Point]], other: list[list[Point]]
) -> tuple[str, int] | None:
    return _crowd_segment_runs(
        _runs(points, min_run=MIN_RUN),
        _runs(points, min_run=2.0),
        [_runs(p, min_run=MIN_RUN) for p in same],
        [_runs(p, min_run=2.0) for p in other],
    )


def pull_path(
    points: list[Point],
    prior: list[list[Point]],
    obstacles: Iterable[Rect] | None = None,
    *,
    keys: list[str] | None = None,
    own: str = "",
    y_bounds: tuple[float, float] | None = None,
) -> list[Point]:
    """Offset runs that sit on, or in the lane of, an earlier conductor.

    The same wire number may share a trunk. A different number gets its own
    lane, at least ``LANE_GAP`` away, so the two can be read apart. Crossings stay.
    """

    walls = list(obstacles or [])
    same: list[list[Point]] = []
    other: list[list[Point]] = []
    for index, path in enumerate(prior):
        key = keys[index] if keys is not None and index < len(keys) else ""
        if own and key == own:
            same.append(path)
        else:
            other.append(path)
    pts = present_route(points)
    if not same and not other:
        return pts
    same_8 = [_runs(p, min_run=MIN_RUN) for p in same]
    other_8 = [_runs(p, min_run=MIN_RUN) for p in other]
    other_2 = [_runs(p, min_run=2.0) for p in other]
    other_05 = [_runs(p, skip_stubs=False, min_run=0.5) for p in other]
    pts_8 = _runs(pts, min_run=MIN_RUN)
    pts_2 = _runs(pts, min_run=2.0)
    pts_05 = _runs(pts, skip_stubs=False, min_run=0.5)
    for _ in range(16):
        hit = _crowd_segment_runs(pts_8, pts_2, same_8, other_2)
        if hit is None:
            return pts
        kind, index = hit
        before = _crowd_cost_runs(pts_8, pts_2, same_8, other_8, other_2)
        before_share = _shared_lane_length_runs(pts_05, other_05, min_len=0.5)
        seg_share = _shared_lane_length_runs(
            _runs([pts[index], pts[index + 1]], skip_stubs=False, min_run=0.5),
            other_05,
            min_len=0.5,
        )
        best: tuple[int, list[Point], float, list[_Run], list[_Run], list[_Run]] | None = None
        for step in range(1, 10):
            for sign in (1, -1):
                cand = _nudge_seg(pts, index, kind, sign * step * GRID)
                if cand is None or len(cand) < 2:
                    continue
                if y_bounds is not None and not _in_y_corridor(cand, y_bounds):
                    continue
                # Any shared channel longer than half a millimetre still counts.
                # Landing on a different number does not clear the one we left;
                # when clearing a near-parallel (wide-overlap) segment whose
                # collinear share is already 0, forbid introducing any new share.
                cand_05 = _runs(cand, skip_stubs=False, min_run=0.5)
                share = _shared_lane_length_runs(cand_05, other_05, min_len=0.5)
                if seg_share > 0.05:
                    if share > before_share - 0.05:
                        continue
                elif share > before_share + 0.05:
                    continue
                if walls and path_hits_obstacles(cand, walls, skip_ends=True):
                    continue
                cand_8 = _runs(cand, min_run=MIN_RUN)
                cand_2 = _runs(cand, min_run=2.0)
                cost = _crowd_cost_runs(cand_8, cand_2, same_8, other_8, other_2) + share
                if cost >= before + before_share - 0.5:
                    continue
                if best is None or cost < best[2] - 0.5 or (
                    cost <= best[2] + 0.5 and step < best[0]
                ):
                    best = (step, cand, cost, cand_8, cand_2, cand_05)
            if best is not None and best[2] <= 0.5:
                break
        if best is None:
            return pts
        pts = best[1]
        pts_8 = best[3]
        pts_2 = best[4]
        pts_05 = best[5]
        if best[2] <= 0.5:
            return pts
    return pts


def _trim_end(points: list[Point], dist: float) -> list[Point]:
    if len(points) < 2 or dist <= 0:
        return points
    left = dist
    index = 0
    while index < len(points) - 1 and left > 1e-6:
        start, end = points[index], points[index + 1]
        span = abs(end.x - start.x) + abs(end.y - start.y)
        if span <= left + 1e-6:
            left -= span
            index += 1
            continue
        scale = left / span if span else 0.0
        cut = Point(
            x=start.x + (end.x - start.x) * scale,
            y=start.y + (end.y - start.y) * scale,
        )
        return [cut, *points[index + 1 :]]
    return points[index:]


def _trim_ends(points: list[Point], dist: float) -> list[Point]:
    trimmed = _trim_end(points, dist)
    flipped = _trim_end(list(reversed(trimmed)), dist)
    flipped.reverse()
    return flipped


def path_hits_obstacles(
    points: list[Point],
    obstacles: Iterable[Rect],
    *,
    skip_ends: bool = True,
    end_clearance: float = 0.0,
) -> bool:
    if end_clearance > 0:
        points = _trim_ends(points, end_clearance)
    n = len(points)
    if n < 2:
        return False
    start = 0
    end = n - 1
    if skip_ends and n >= 4:
        # Only the short pin stubs are exempt — a long first run through a body is a hit.
        if _is_stub_seg(points[0], points[1]):
            start = 1
        if end > start and _is_stub_seg(points[n - 2], points[n - 1]):
            end -= 1
    obs_list = obstacles if isinstance(obstacles, (list, tuple)) else list(obstacles)
    if not obs_list:
        return False
    eps = 0.15
    for idx in range(start, end):
        a = points[idx]
        b = points[idx + 1]
        ax, ay, bx, by = a.x, a.y, b.x, b.y
        dy = ay - by
        if -eps <= dy <= eps:
            lo, hi = (ax, bx) if ax <= bx else (bx, ax)
            for rx0, ry0, rx1, ry1 in obs_list:
                if ry1 < ry0:
                    ry0, ry1 = ry1, ry0
                if ay < ry0 - eps or ay > ry1 + eps:
                    continue
                if rx1 < rx0:
                    rx0, rx1 = rx1, rx0
                if hi > rx0 + eps and lo < rx1 - eps:
                    return True
        else:
            dx = ax - bx
            if -eps <= dx <= eps:
                lo, hi = (ay, by) if ay <= by else (by, ay)
                for rx0, ry0, rx1, ry1 in obs_list:
                    if rx1 < rx0:
                        rx0, rx1 = rx1, rx0
                    if ax < rx0 - eps or ax > rx1 + eps:
                        continue
                    if ry1 < ry0:
                        ry0, ry1 = ry1, ry0
                    if hi > ry0 + eps and lo < ry1 - eps:
                        return True
    return False


def _cell(x: float, y: float) -> tuple[int, int]:
    return (int(round(x / GRID)), int(round(y / GRID)))


def _xy(i: int, j: int) -> tuple[float, float]:
    return (i * GRID, j * GRID)


def _inside(x: float, y: float, rect: Rect) -> bool:
    x0, y0, x1, y1 = rect
    return x0 <= x <= x1 and y0 <= y <= y1


def _simplify(points: list[Point]) -> list[Point]:
    if len(points) < 3:
        return points
    out: list[Point] = [points[0]]
    for p in points[1:]:
        if abs(out[-1].x - p.x) < 1e-6 and abs(out[-1].y - p.y) < 1e-6:
            continue
        out.append(p)
    simp: list[Point] = [out[0]]
    for i in range(1, len(out) - 1):
        a, b, c = simp[-1], out[i], out[i + 1]
        col_h = abs(a.y - b.y) < 1e-6 and abs(b.y - c.y) < 1e-6
        col_v = abs(a.x - b.x) < 1e-6 and abs(b.x - c.x) < 1e-6
        if col_h or col_v:
            continue
        simp.append(b)
    simp.append(out[-1])
    # Drop 1-cell diagonal A* wobbles (both axes move by ≤ one grid).
    compact: list[Point] = [simp[0]]
    i = 1
    while i < len(simp) - 1:
        a, b, c = compact[-1], simp[i], simp[i + 1]
        dx, dy = abs(a.x - b.x), abs(a.y - b.y)
        ac_h = abs(a.y - c.y) < 1e-6
        ac_v = abs(a.x - c.x) < 1e-6
        if dx <= GRID + 0.2 and dy <= GRID + 0.2 and dx > 1e-6 and dy > 1e-6 and (ac_h or ac_v):
            i += 1
            continue
        compact.append(b)
        i += 1
    compact.append(simp[-1])
    return compact


def _path_cost(points: list[Point]) -> float:
    """Length plus corners, plus a penalty for running far off the pin-to-pin box."""
    if len(points) < 2:
        return 0.0
    dist = 0.0
    corners = 0
    for i in range(1, len(points)):
        dist += abs(points[i].x - points[i - 1].x) + abs(points[i].y - points[i - 1].y)
        if i >= 2:
            a, b, c = points[i - 2], points[i - 1], points[i]
            col_h = abs(a.y - b.y) < 1e-6 and abs(b.y - c.y) < 1e-6
            col_v = abs(a.x - b.x) < 1e-6 and abs(b.x - c.x) < 1e-6
            if not (col_h or col_v):
                corners += 1
    y0, y1 = points[0].y, points[-1].y
    x0, x1 = points[0].x, points[-1].x
    lo_y, hi_y = min(y0, y1) - 10.0, max(y0, y1) + 10.0
    lo_x, hi_x = min(x0, x1) - 10.0, max(x0, x1) + 10.0
    excursion = 0.0
    for p in points:
        if p.y < lo_y:
            excursion += lo_y - p.y
        elif p.y > hi_y:
            excursion += p.y - hi_y
        if p.x < lo_x:
            excursion += lo_x - p.x
        elif p.x > hi_x:
            excursion += p.x - hi_x
    return dist + corners * 8.0 + excursion * 1.6


def _snap_outward(value: float, direction: float, grid: float = GRID) -> float:
    """Snap *value* outward along *direction* onto the routing grid."""
    if direction < 0.0:
        return math.floor((value + 1e-6) / grid) * grid
    return math.ceil((value - 1e-6) / grid) * grid


def _grid_stub_end(
    x: float, y: float, side: Side, stub: float, obstacles: list[Rect]
) -> tuple[float, float]:
    """Stub endpoint snapped onto GRID when clear of foreign obstacles."""
    sx, sy = stub_end(x, y, side, stub)
    if stub < GRID:
        return (sx, sy)
    min_dist = max(GRID, stub - 1.5)
    if side == "left":
        cx = round(sx / GRID) * GRID
        if x - cx < min_dist - 1e-6:
            cx = math.floor((x - min_dist + 1e-6) / GRID) * GRID
        cand = (cx, sy)
    elif side == "right":
        cx = round(sx / GRID) * GRID
        if cx - x < min_dist - 1e-6:
            cx = math.ceil((x + min_dist - 1e-6) / GRID) * GRID
        cand = (cx, sy)
    elif side == "top":
        cy = round(sy / GRID) * GRID
        if y - cy < min_dist - 1e-6:
            cy = math.floor((y - min_dist + 1e-6) / GRID) * GRID
        cand = (sx, cy)
    else:
        cy = round(sy / GRID) * GRID
        if cy - y < min_dist - 1e-6:
            cy = math.ceil((y + min_dist - 1e-6) / GRID) * GRID
        cand = (sx, cy)
    cx, cy = cand
    for rect in obstacles:
        if _inside(x, y, rect):
            continue
        if _inside(cx, cy, rect) or _segment_hits_rect(x, y, cx, cy, rect):
            return (sx, sy)
    return cand


def touches_foreign(
    points: list[Point],
    foreign_paths: list[list[Point]] | None,
    *,
    tol: float = 0.45,
    end_tol: float = 1.0,
) -> bool:
    """True when any real vertex/endpoint of *points* or *foreign_paths* touches the other."""
    if not foreign_paths or len(points) < 2:
        return False
    clean_p = _clean_ortho_xy(points)
    if len(clean_p) < 2:
        return False
    pad = end_tol if end_tol >= tol else tol
    p_minx = min(pt[0] for pt in clean_p) - pad
    p_maxx = max(pt[0] for pt in clean_p) + pad
    p_miny = min(pt[1] for pt in clean_p) - pad
    p_maxy = max(pt[1] for pt in clean_p) + pad
    _p2s = point_to_segment_dist
    for other in foreign_paths:
        clean_o = _clean_ortho_xy(other)
        if len(clean_o) < 2:
            continue
        o_minx = min(pt[0] for pt in clean_o)
        o_maxx = max(pt[0] for pt in clean_o)
        if o_maxx < p_minx or o_minx > p_maxx:
            continue
        o_miny = min(pt[1] for pt in clean_o)
        o_maxy = max(pt[1] for pt in clean_o)
        if o_maxy < p_miny or o_miny > p_maxy:
            continue
        for src, dst in ((clean_p, clean_o), (clean_o, clean_p)):
            last_idx = len(src) - 1
            for idx, (px, py) in enumerate(src):
                limit = end_tol if (idx == 0 or idx == last_idx) else tol
                for (ax, ay), (bx, by) in zip(dst, dst[1:]):
                    sx0, sx1 = (ax, bx) if ax <= bx else (bx, ax)
                    if px < sx0 - limit or px > sx1 + limit:
                        continue
                    sy0, sy1 = (ay, by) if ay <= by else (by, ay)
                    if py < sy0 - limit or py > sy1 + limit:
                        continue
                    if _p2s(px, py, ax, ay, bx, by) <= limit:
                        return True
    return False


def _hits_foreign_pins(
    points: list[Point],
    foreign_pins: list[tuple[float, float]] | None,
    *,
    tol: float = 1.0,
) -> bool:
    """True when any segment of *points* passes within *tol* of a foreign pin."""
    if not foreign_pins or len(points) < 2:
        return False
    clean_p = _clean_ortho_xy(points)
    if len(clean_p) < 2:
        return False
    ax, ay = clean_p[0]
    bx, by = clean_p[-1]
    segs = [
        (x0, y0, x1, y1, (x0 if x0 <= x1 else x1) - tol, (x1 if x0 <= x1 else x0) + tol, (y0 if y0 <= y1 else y1) - tol, (y1 if y0 <= y1 else y0) + tol)
        for (x0, y0), (x1, y1) in zip(clean_p, clean_p[1:])
    ]
    p_minx = min(s[4] for s in segs)
    p_maxx = max(s[5] for s in segs)
    p_miny = min(s[6] for s in segs)
    p_maxy = max(s[7] for s in segs)
    _hypot = math.hypot
    _p2s = point_to_segment_dist
    for px, py in foreign_pins:
        if px < p_minx or px > p_maxx or py < p_miny or py > p_maxy:
            continue
        if _hypot(px - ax, py - ay) <= 0.25 or _hypot(px - bx, py - by) <= 0.25:
            continue
        for x0, y0, x1, y1, sx0, sx1, sy0, sy1 in segs:
            if px < sx0 or px > sx1 or py < sy0 or py > sy1:
                continue
            if _p2s(px, py, x0, y0, x1, y1) <= tol:
                return True
    return False


def _count_crossings(
    points: list[Point],
    foreign_paths: list[list[Point]] | None,
    same_paths: list[list[Point]] | None = None,
) -> int:
    """Proper perpendicular intersections between *points* and *foreign_paths*.

    Collinear interior stub vertices are collapsed first so artificial stub
    markers never create crossing blind spots. When *same_paths* is provided,
    crossings that fall on an existing same-net crossing point are not
    double-counted (matching sheet_quality deduplication).
    """
    if not foreign_paths or len(points) < 2:
        return 0
    clean_pts = _clean_ortho_xy(points)
    if len(clean_pts) < 2:
        return 0
    tol = 0.4
    my_h: list[tuple[float, float, float]] = []
    my_v: list[tuple[float, float, float]] = []
    for (ax, ay), (bx, by) in zip(clean_pts, clean_pts[1:]):
        if abs(ay - by) <= 0.05 and abs(ax - bx) > 0.05:
            my_h.append((ay, ax if ax <= bx else bx, bx if ax <= bx else ax))
        elif abs(ax - bx) <= 0.05 and abs(ay - by) > 0.05:
            my_v.append((ax, ay if ay <= by else by, by if ay <= by else ay))
    if not my_h and not my_v:
        return 0
    clean_foreign = [_clean_ortho_xy(other) for other in foreign_paths]
    existing: set[tuple[float, float]] = set()
    if same_paths:
        sh: list[tuple[float, float, float]] = []
        sv: list[tuple[float, float, float]] = []
        for sp in same_paths:
            clean_sp = _clean_ortho_xy(sp)
            for (ax, ay), (bx, by) in zip(clean_sp, clean_sp[1:]):
                if abs(ay - by) <= 0.05 and abs(ax - bx) > 0.05:
                    sh.append((ay, ax if ax <= bx else bx, bx if ax <= bx else ax))
                elif abs(ax - bx) <= 0.05 and abs(ay - by) > 0.05:
                    sv.append((ax, ay if ay <= by else by, by if ay <= by else ay))
        for other in clean_foreign:
            for (cx, cy), (dx, dy) in zip(other, other[1:]):
                if abs(cy - dy) <= 0.05 and abs(cx - dx) > 0.05:
                    ox0, ox1 = (cx, dx) if cx <= dx else (dx, cx)
                    for vx, vy0, vy1 in sv:
                        if ox0 + tol < vx < ox1 - tol and vy0 + tol < cy < vy1 - tol:
                            existing.add((round(vx, 1), round(cy, 1)))
                elif abs(cx - dx) <= 0.05 and abs(cy - dy) > 0.05:
                    oy0, oy1 = (cy, dy) if cy <= dy else (dy, cy)
                    for hy, hx0, hx1 in sh:
                        if hx0 + tol < cx < hx1 - tol and oy0 + tol < hy < oy1 - tol:
                            existing.add((round(cx, 1), round(hy, 1)))
    hits = 0
    for other in clean_foreign:
        if len(other) < 2:
            continue
        for (cx, cy), (dx, dy) in zip(other, other[1:]):
            if abs(cy - dy) <= 0.05 and abs(cx - dx) > 0.05:
                if my_v:
                    ox0, ox1 = (cx, dx) if cx <= dx else (dx, cx)
                    for vx, vy0, vy1 in my_v:
                        if ox0 + tol < vx < ox1 - tol and vy0 + tol < cy < vy1 - tol:
                            if not existing or (round(vx, 1), round(cy, 1)) not in existing:
                                hits += 1
            elif abs(cx - dx) <= 0.05 and abs(cy - dy) > 0.05:
                if my_h:
                    oy0, oy1 = (cy, dy) if cy <= dy else (dy, cy)
                    for hy, hx0, hx1 in my_h:
                        if hx0 + tol < cx < hx1 - tol and oy0 + tol < hy < oy1 - tol:
                            if not existing or (round(cx, 1), round(hy, 1)) not in existing:
                                hits += 1
    return hits


def _hug_penalty(points: list[Point], obstacles: list[Rect] | None) -> float:
    """Penalty when an interior segment hugs an obstacle closer than 2.5 mm."""
    if not obstacles or len(points) < 4:
        return 0.0
    pen = 0.0
    near = 2.4
    for i in range(1, len(points) - 2):
        a, b = points[i], points[i + 1]
        if abs(a.y - b.y) <= 0.05 and abs(a.x - b.x) > 2.0:
            y = a.y
            lo, hi = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
            for rx0, ry0, rx1, ry1 in obstacles:
                ov = min(hi, rx1) - max(lo, rx0)
                if ov <= 0.0:
                    continue
                if (0.0 <= ry0 - y < near) or (0.0 <= y - ry1 < near):
                    pen += 8.0 + ov * 0.8
                elif (
                    0.0 <= ry0 - y < 9.0
                    and (rx1 - rx0) < 200.0
                    and (ry1 - ry0) < 150.0
                ):
                    # Leave clear room for the device tag seated above symbol tops.
                    pen += 6.0 + ov * 0.5
        elif abs(a.x - b.x) <= 0.05 and abs(a.y - b.y) > 2.0:
            x = a.x
            lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            for rx0, ry0, rx1, ry1 in obstacles:
                ov = min(hi, ry1) - max(lo, ry0)
                if ov <= 0.0:
                    continue
                if (0.0 <= rx0 - x < near) or (0.0 <= x - rx1 < near):
                    pen += 8.0 + ov * 0.8
    return pen


def _pin_exit_ok(
    points: list[Point], a_side: Side, b_side: Side, *, min_stub: float = 0.8
) -> bool:
    """True when first and last segments exit/enter pins along their pin sides."""
    if len(points) < 2:
        return False
    a0, a1 = points[0], points[1]
    b1, b0 = points[-2], points[-1]
    need = 0.05 if len(points) == 2 else min_stub

    def _ok(p0: Point, p1: Point, side: Side) -> bool:
        if side == "right":
            return abs(p1.y - p0.y) <= 0.05 and (p1.x - p0.x) >= need - 1e-6
        if side == "left":
            return abs(p1.y - p0.y) <= 0.05 and (p0.x - p1.x) >= need - 1e-6
        if side == "bottom":
            return abs(p1.x - p0.x) <= 0.05 and (p1.y - p0.y) >= need - 1e-6
        return abs(p1.x - p0.x) <= 0.05 and (p0.y - p1.y) >= need - 1e-6

    return _ok(a0, a1, a_side) and _ok(b0, b1, b_side)


def _path_len(points: list[Point]) -> float:
    return sum(
        abs(b.x - a.x) + abs(b.y - a.y) for a, b in zip(points, points[1:])
    )


def _ensure_stub_vertices(
    points: list[Point], a_side: Side, b_side: Side, obstacles: list[Rect]
) -> list[Point]:
    """Ensure long or 2-point pin-exit segments carry a pad-clear stub marker."""
    if len(points) < 2 or not path_hits_obstacles(points, obstacles, skip_ends=True):
        return points
    out = _copy_pts(points)

    def _safe_step(pin_xy: tuple[float, float], side: Side, span: float) -> float:
        # Stay > PIN_KEEP_MM + eps (2.15 mm) so pull_path clears pin keepouts,
        # and stay >= 0.55 mm clear of any 2.5 mm grid line so a crossing wire
        # never approaches the collinear stub vertex.
        base = min(2.3, span * 0.30)
        if span >= 6.0:
            max_step = span * 0.40
            for cand in (2.3, 3.6, 3.3, 2.9, 1.35):
                if cand > max_step:
                    continue
                sx, sy = stub_end(pin_xy[0], pin_xy[1], side, cand)
                coord = sx if side in ("left", "right") else sy
                if abs(coord - round(coord / GRID) * GRID) >= 0.55:
                    return cand
        return base

    a0, a1 = out[0], out[1]
    span_a = abs(a1.x - a0.x) + abs(a1.y - a0.y)
    if (len(out) == 2 and span_a > 2.8) or span_a > STUB + 1.0:
        step = _safe_step((a0.x, a0.y), a_side, span_a)
        sx, sy = stub_end(a0.x, a0.y, a_side, step)
        if abs((a1.x - a0.x) * (sy - a0.y) - (a1.y - a0.y) * (sx - a0.x)) <= 1e-4:
            out.insert(1, Point(x=sx, y=sy))
    b1, b0 = out[-2], out[-1]
    span_b = abs(b0.x - b1.x) + abs(b0.y - b1.y)
    if (len(out) <= 3 and span_b > 2.8) or span_b > STUB + 1.0:
        step = _safe_step((b0.x, b0.y), b_side, span_b)
        ex, ey = stub_end(b0.x, b0.y, b_side, step)
        if abs((b1.x - b0.x) * (ey - b0.y) - (b1.y - b0.y) * (ex - b0.x)) <= 1e-4:
            out.insert(len(out) - 1, Point(x=ex, y=ey))
    return out


def _strip_interior_collinear(
    points: list[Point], a_side: Side, b_side: Side, obstacles: list[Rect]
) -> list[Point]:
    """Collapse mid-span collinear stub/midpoint vertices so crossings & labels see unbroken runs."""
    cleaned = _clean_ortho_points(points)
    with_stubs = _ensure_stub_vertices(cleaned, a_side, b_side, obstacles)
    if path_hits_obstacles(with_stubs, obstacles, skip_ends=True):
        return points
    return with_stubs


def _snap_stub_elbows(
    points: list[Point],
    a_side: Side,
    b_side: Side,
    obstacles: list[Rect],
    lanes: list[Rect],
    foreign_paths: list[list[Point]] | None,
    bounds: Rect | None,
    y_bounds: tuple[float, float] | None = None,
) -> list[Point]:
    """Remove tiny off-grid stub staircases right next to pin exits."""
    pts = _clean_ortho_points(points)
    if len(pts) < 4:
        return pts

    def _valid(cand: list[Point], ref: list[Point]) -> list[Point] | None:
        if len(cand) < 2:
            return None
        if abs(cand[0].x - ref[0].x) > 1e-6 or abs(cand[0].y - ref[0].y) > 1e-6:
            return None
        if abs(cand[-1].x - ref[-1].x) > 1e-6 or abs(cand[-1].y - ref[-1].y) > 1e-6:
            return None
        if not _pin_exit_ok(cand, a_side, b_side):
            return None
        if not _on_page(cand, bounds):
            return None
        if not _in_y_corridor(cand, y_bounds):
            return None
        cand = _ensure_stub_vertices(cand, a_side, b_side, obstacles)
        if path_hits_obstacles(cand, obstacles, skip_ends=True):
            return None
        if lanes and runs_along_lanes(cand, lanes):
            return None
        if foreign_paths and needs_separation(cand, foreign_paths) and not needs_separation(ref, foreign_paths):
            return None
        if foreign_paths and touches_foreign(cand, foreign_paths) and not touches_foreign(ref, foreign_paths):
            return None
        if _count_crossings(cand, foreign_paths) > _count_crossings(ref, foreign_paths):
            return None
        if len(cand) < len(ref) or (
            len(cand) == len(ref) and _path_len(cand) < _path_len(ref) - 0.1
        ):
            return cand
        return None

    def _start_cands(cur: list[Point], side: Side) -> list[list[Point]]:
        if len(cur) < 4:
            return []
        p0, p1, p2, p3 = cur[0], cur[1], cur[2], cur[3]
        cands: list[list[Point]] = []
        if side in ("left", "right"):
            if (
                abs(p0.y - p1.y) <= 0.05
                and abs(p1.x - p2.x) <= 0.05
                and abs(p2.y - p1.y) <= GRID + 0.5
                and abs(p2.y - p3.y) <= 0.05
            ):
                if len(cur) >= 5 and abs(p3.x - cur[4].x) <= 0.05:
                    cands.append(_clean_ortho_points([p0, Point(x=p3.x, y=p0.y), *cur[4:]]))
                cands.append(_clean_ortho_points([p0, Point(x=p3.x, y=p0.y), p3, *cur[4:]]))
        else:
            if (
                abs(p0.x - p1.x) <= 0.05
                and abs(p1.y - p2.y) <= 0.05
                and abs(p2.x - p1.x) <= GRID + 0.5
                and abs(p2.x - p3.x) <= 0.05
            ):
                if len(cur) >= 5 and abs(p3.y - cur[4].y) <= 0.05:
                    cands.append(_clean_ortho_points([p0, Point(x=p0.x, y=p3.y), *cur[4:]]))
                cands.append(_clean_ortho_points([p0, Point(x=p0.x, y=p3.y), p3, *cur[4:]]))
        return cands

    for _ in range(3):
        before = len(pts)
        for cand in _start_cands(pts, a_side):
            ok = _valid(cand, pts)
            if ok is not None:
                pts = ok
                break
        rev = list(reversed(pts))
        for rcand in _start_cands(rev, b_side):
            ok = _valid(list(reversed(rcand)), pts)
            if ok is not None:
                pts = ok
                break
        if len(pts) == before:
            break
    return pts


def _straighten_staircases(
    points: list[Point],
    a_side: Side,
    b_side: Side,
    obstacles: list[Rect],
    lanes: list[Rect],
    foreign_paths: list[list[Point]] | None,
    bounds: Rect | None,
    y_bounds: tuple[float, float] | None = None,
) -> list[Point]:
    """Collapse unnecessary H-V-H / V-H-V staircases when an L-bend is clear."""
    pts = _clean_ortho_points(points)
    pts = _ensure_stub_vertices(pts, a_side, b_side, obstacles)
    if len(pts) < 4:
        return pts
    for _ in range(12):
        improved = False
        base_cross = _count_crossings(pts, foreign_paths)
        base_sep = bool(foreign_paths and needs_separation(pts, foreign_paths))
        base_touch = bool(foreign_paths and touches_foreign(pts, foreign_paths))
        base_true = len(_clean_ortho_points(pts))
        for i in range(len(pts) - 3):
            p0, p1, p2, p3 = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
            h01 = abs(p0.y - p1.y) <= 0.05 and abs(p0.x - p1.x) > 0.05
            v01 = abs(p0.x - p1.x) <= 0.05 and abs(p0.y - p1.y) > 0.05
            h12 = abs(p1.y - p2.y) <= 0.05 and abs(p1.x - p2.x) > 0.05
            v12 = abs(p1.x - p2.x) <= 0.05 and abs(p1.y - p2.y) > 0.05
            h23 = abs(p2.y - p3.y) <= 0.05 and abs(p2.x - p3.x) > 0.05
            v23 = abs(p2.x - p3.x) <= 0.05 and abs(p2.y - p3.y) > 0.05
            corners: list[Point] = []
            if h01 and v12 and h23:
                corners = [Point(x=p3.x, y=p0.y), Point(x=p0.x, y=p3.y)]
            elif v01 and h12 and v23:
                corners = [Point(x=p0.x, y=p3.y), Point(x=p3.x, y=p0.y)]
            else:
                continue
            best_cand: list[Point] | None = None
            best_score: tuple[int, int, float] | None = None
            for corner in corners:
                raw_cand = _clean_ortho_points([*pts[: i + 1], corner, *pts[i + 3 :]])
                if len(raw_cand) >= base_true:
                    continue
                if abs(raw_cand[0].x - pts[0].x) > 1e-6 or abs(raw_cand[0].y - pts[0].y) > 1e-6:
                    continue
                if abs(raw_cand[-1].x - pts[-1].x) > 1e-6 or abs(raw_cand[-1].y - pts[-1].y) > 1e-6:
                    continue
                if not _pin_exit_ok(raw_cand, a_side, b_side):
                    continue
                if not _on_page(raw_cand, bounds):
                    continue
                if not _in_y_corridor(raw_cand, y_bounds):
                    continue
                cand = _ensure_stub_vertices(raw_cand, a_side, b_side, obstacles)
                if path_hits_obstacles(cand, obstacles, skip_ends=True):
                    continue
                if lanes and runs_along_lanes(cand, lanes):
                    continue
                if foreign_paths and not base_sep and needs_separation(cand, foreign_paths):
                    continue
                if foreign_paths and not base_touch and touches_foreign(cand, foreign_paths):
                    continue
                cross = _count_crossings(cand, foreign_paths)
                if cross > base_cross:
                    continue
                score = (cross, len(raw_cand), _path_len(cand))
                if best_score is None or score < best_score:
                    best_score = score
                    best_cand = cand
            if best_cand is not None:
                pts = best_cand
                improved = True
                break
        if not improved:
            break
    return pts


def _snap_clear_z_midpoint(
    points: list[Point],
    a_side: Side,
    b_side: Side,
    obstacles: list[Rect],
    lanes: list[Rect],
    foreign_paths: list[list[Point]] | None,
    bounds: Rect | None,
    y_bounds: tuple[float, float] | None = None,
) -> list[Point]:
    """Snap the middle jog of a clear Z-route onto GRID while keeping stub vertices."""
    if len(points) == 6:
        a, sa, m1, m2, eb, b = points
        base_cross = _count_crossings(points, foreign_paths)
        if abs(m1.x - m2.x) <= 0.05 and abs(sa.y - m1.y) <= 0.05 and abs(m2.y - eb.y) <= 0.05:
            lo, hi = min(sa.x, eb.x), max(sa.x, eb.x)
            if hi - lo < 0.5:
                return points
            mid = m1.x
            snap = round(mid / GRID) * GRID
            offsets = (
                [0.0]
                if base_cross == 0
                else [0.0, GRID, -GRID, 2.0 * GRID, -2.0 * GRID, 3.0 * GRID, -3.0 * GRID]
            )
            best = points
            best_c = base_cross
            snapped_once = False
            for off in offsets:
                cx = snap + off
                if cx < lo - 1e-6 or cx > hi + 1e-6:
                    continue
                cand = [a, sa, Point(x=cx, y=sa.y), Point(x=cx, y=eb.y), eb, b]
                if not _on_page(cand, bounds) or not _in_y_corridor(cand, y_bounds):
                    continue
                if path_hits_obstacles(cand, obstacles, skip_ends=True):
                    continue
                if lanes and runs_along_lanes(cand, lanes):
                    continue
                if foreign_paths and needs_separation(cand, foreign_paths) and not needs_separation(points, foreign_paths):
                    continue
                if foreign_paths and touches_foreign(cand, foreign_paths) and not touches_foreign(points, foreign_paths):
                    continue
                c = _count_crossings(cand, foreign_paths)
                if c < best_c or (c == best_c and not snapped_once and abs(mid - snap) > 0.05 and off == 0.0):
                    best = cand
                    best_c = c
                    snapped_once = True
            return best
        if abs(m1.y - m2.y) <= 0.05 and abs(sa.x - m1.x) <= 0.05 and abs(m2.x - eb.x) <= 0.05:
            lo, hi = min(sa.y, eb.y), max(sa.y, eb.y)
            if hi - lo < 0.5:
                return points
            mid = m1.y
            snap = round(mid / GRID) * GRID
            offsets = (
                [0.0]
                if base_cross == 0
                else [0.0, GRID, -GRID, 2.0 * GRID, -2.0 * GRID, 3.0 * GRID, -3.0 * GRID]
            )
            best = points
            best_c = base_cross
            snapped_once = False
            for off in offsets:
                cy = snap + off
                if cy < lo - 1e-6 or cy > hi + 1e-6:
                    continue
                cand = [a, sa, Point(x=sa.x, y=cy), Point(x=eb.x, y=cy), eb, b]
                if not _on_page(cand, bounds) or not _in_y_corridor(cand, y_bounds):
                    continue
                if path_hits_obstacles(cand, obstacles, skip_ends=True):
                    continue
                if lanes and runs_along_lanes(cand, lanes):
                    continue
                if foreign_paths and needs_separation(cand, foreign_paths) and not needs_separation(points, foreign_paths):
                    continue
                if foreign_paths and touches_foreign(cand, foreign_paths) and not touches_foreign(points, foreign_paths):
                    continue
                c = _count_crossings(cand, foreign_paths)
                if c < best_c or (c == best_c and not snapped_once and abs(mid - snap) > 0.05 and off == 0.0):
                    best = cand
                    best_c = c
                    snapped_once = True
            return best
    return points


def _path_cost_bounded(
    points: list[Point],
    bounds: Rect | None,
    *,
    foreign_paths: list[list[Point]] | None = None,
    obstacles: list[Rect] | None = None,
    same_paths: list[list[Point]] | None = None,
    foreign_pins: list[tuple[float, float]] | None = None,
) -> float:
    cost = _path_cost(points)
    if foreign_paths:
        cost += _count_crossings(points, foreign_paths, same_paths) * CROSSING_COST
        if needs_separation(points, foreign_paths):
            cost += SEPARATION_COST
        if touches_foreign(points, foreign_paths):
            cost += FOREIGN_TOUCH_COST
    if foreign_pins and _hits_foreign_pins(points, foreign_pins):
        cost += FOREIGN_TOUCH_COST
    if obstacles:
        cost += _hug_penalty(points, obstacles)
    if bounds is None or len(points) < 2:
        return cost
    top = bounds[1] + 10.0
    bot = bounds[3] - 6.0
    extra = 0.0
    for p in points:
        if p.y < top:
            extra += (top - p.y) * 6.0
        if p.y > bot:
            extra += (p.y - bot) * 6.0
    return cost + extra


def _channel_routes(
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    obstacles: list[Rect],
    stub: float,
    bounds: Rect | None = None,
    y_bounds: tuple[float, float] | None = None,
) -> list[list[Point]]:
    """3–4 corner paths that run entirely above / below / left / right of obstacles."""
    if not obstacles:
        return []
    sx, sy = _grid_stub_end(ax, ay, a_side, stub, obstacles)
    ex, ey = _grid_stub_end(bx, by, b_side, stub, obstacles)
    # Title block spans the sheet — do not park a channel under it.
    cluster = [r for r in obstacles if (r[2] - r[0]) < 200.0 and (r[3] - r[1]) < 120.0]
    if not cluster:
        cluster = list(obstacles)
    minx = min(r[0] for r in cluster)
    miny = min(r[1] for r in cluster)
    maxx = max(r[2] for r in cluster)
    maxy = max(r[3] for r in cluster)
    channels: list[tuple[str, float]] = []
    seen: set[tuple[str, float]] = set()
    for pad in (CHANNEL_PAD, 1.7, CHANNEL_PAD + GRID):
        for kind, raw, direction in (
            ("h", miny - pad, -1.0),
            ("h", maxy + pad, 1.0),
            ("v", minx - pad, -1.0),
            ("v", maxx + pad, 1.0),
        ):
            pos = _snap_outward(raw, direction)
            pos = _clip_channel_pos(kind, pos, bounds, y_bounds=y_bounds)
            key = (kind, round(pos, 3))
            if key in seen:
                continue
            seen.add(key)
            channels.append((kind, pos))
    out: list[list[Point]] = []
    for kind, pos in channels:
        if kind == "h":
            pts = [
                Point(x=ax, y=ay),
                Point(x=sx, y=sy),
                Point(x=sx, y=pos),
                Point(x=ex, y=pos),
                Point(x=ex, y=ey),
                Point(x=bx, y=by),
            ]
        else:
            pts = [
                Point(x=ax, y=ay),
                Point(x=sx, y=sy),
                Point(x=pos, y=sy),
                Point(x=pos, y=ey),
                Point(x=ex, y=ey),
                Point(x=bx, y=by),
            ]
        pts = _ensure_stub_vertices(_simplify(pts), a_side, b_side, obstacles)
        if not path_hits_obstacles(pts, obstacles) and _in_y_corridor(pts, y_bounds):
            out.append(pts)
    return out


def _clip_channel_pos(
    kind: str,
    pos: float,
    bounds: Rect | None,
    *,
    y_bounds: tuple[float, float] | None = None,
) -> float:
    if kind == "h" and y_bounds is not None:
        y_top, y_bot = y_bounds
        lo_grid = math.ceil((y_top + RAIL_CLEAR - 1e-9) / GRID) * GRID
        hi_grid = math.floor((y_bot - RAIL_CLEAR + 1e-9) / GRID) * GRID
        if lo_grid <= hi_grid:
            pos = min(max(pos, lo_grid), hi_grid)
        else:
            pos = min(max(pos, y_top + 0.5), y_bot - 0.5)
    if bounds is None:
        return pos
    x0, y0, x1, y1 = bounds
    if kind == "h":
        lo = y0 + 1.0
        hi = y1 - 1.0
        if y_bounds is not None:
            lo = max(lo, y_bounds[0] + RAIL_CLEAR)
            hi = min(hi, y_bounds[1] - RAIL_CLEAR)
        return min(max(pos, lo), hi) if lo <= hi else pos
    return min(max(pos, x0 + 1.0), x1 - 1.0)


def _local_detours(
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    obstacles: list[Rect],
    stub: float,
    *,
    y_bounds: tuple[float, float] | None = None,
) -> list[list[Point]]:
    """Walk around only the boxes the naive path actually hits — not the whole sheet."""
    naive = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=stub)
    hits = [r for r in obstacles if path_hits_obstacles(naive, [r])]
    if not hits:
        return []
    sx, sy = _grid_stub_end(ax, ay, a_side, stub, obstacles)
    ex, ey = _grid_stub_end(bx, by, b_side, stub, obstacles)
    out: list[list[Point]] = []
    boxes = list(hits)
    if len(hits) > 1:
        boxes.append(
            (
                min(r[0] for r in hits),
                min(r[1] for r in hits),
                max(r[2] for r in hits),
                max(r[3] for r in hits),
            )
        )
    seen: set[tuple[str, float]] = set()
    for x0, y0, x1, y1 in boxes:
        box_found = False
        for pad_group in ((CHANNEL_PAD, CHANNEL_PAD + GRID), (1.7,)):
            for pad in pad_group:
                options = [
                    ("h", _clip_channel_pos("h", _snap_outward(y0 - pad, -1.0), None, y_bounds=y_bounds)),
                    ("h", _clip_channel_pos("h", _snap_outward(y1 + pad, 1.0), None, y_bounds=y_bounds)),
                    ("v", _snap_outward(x0 - pad, -1.0)),
                    ("v", _snap_outward(x1 + pad, 1.0)),
                ]
                for kind, pos in options:
                    key = (kind, round(pos, 3))
                    if key in seen:
                        continue
                    seen.add(key)
                    if kind == "h":
                        pts = [
                            Point(x=ax, y=ay),
                            Point(x=sx, y=sy),
                            Point(x=sx, y=pos),
                            Point(x=ex, y=pos),
                            Point(x=ex, y=ey),
                            Point(x=bx, y=by),
                        ]
                    else:
                        pts = [
                            Point(x=ax, y=ay),
                            Point(x=sx, y=sy),
                            Point(x=pos, y=sy),
                            Point(x=pos, y=ey),
                            Point(x=ex, y=ey),
                            Point(x=bx, y=by),
                        ]
                    pts = _ensure_stub_vertices(_simplify(pts), a_side, b_side, obstacles)
                    if not path_hits_obstacles(pts, obstacles) and _in_y_corridor(pts, y_bounds):
                        out.append(pts)
                        box_found = True
            if box_found:
                break
    return out


def orthogonal_interior(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    points: list[Point],
) -> list[Point]:
    """Interior waypoints that stay on elbows.

    A single averaged midpoint is the old diagonal fallback. Drop it so the
    autorouter can run. Any other diagonal corner becomes an elbow.
    """

    if len(points) == 1:
        p = points[0]
        if abs(p.x - (ax + bx) / 2.0) <= 1.5 and abs(p.y - (ay + by) / 2.0) <= 1.5:
            return []
    full = [Point(x=ax, y=ay), *points, Point(x=bx, y=by)]
    out: list[Point] = [full[0]]
    for p in full[1:]:
        prev = out[-1]
        if abs(prev.x - p.x) <= 0.6 or abs(prev.y - p.y) <= 0.6:
            out.append(Point(x=p.x, y=p.y))
            continue
        out.append(Point(x=p.x, y=prev.y))
        out.append(Point(x=p.x, y=p.y))
    out = _dedupe_pts(out)
    if len(out) < 3:
        return []
    return out[1:-1]


def _open_stub(
    x: float,
    y: float,
    side: Side,
    obstacles: list[Rect],
    stub: float,
    *,
    y_bounds: tuple[float, float] | None = None,
) -> float:
    """Shorten a pin stub that would end inside a symbol the pin is not already in.

    A 6 mm stub out of a fuse whose neighbor is 2 mm away starts inside that
    neighbor, and every detour is then rejected. The wire is drawn through it.
    """

    length = stub
    if y_bounds is not None and side in ("top", "bottom"):
        y_top, y_bot = y_bounds
        if side == "top" and y > y_top + RAIL_CLEAR:
            length = min(length, max(1.0, y - (y_top + RAIL_CLEAR)))
        elif side == "bottom" and y < y_bot - RAIL_CLEAR:
            length = min(length, max(1.0, (y_bot - RAIL_CLEAR) - y))
    while length > 1.0:
        sx, sy = stub_end(x, y, side, length)
        blocked = False
        for rect in obstacles:
            if _inside(x, y, rect):
                continue
            if _inside(sx, sy, rect) or _segment_hits_rect(x, y, sx, sy, rect):
                blocked = True
                break
        if not blocked:
            return length
        length -= 1.0
    return 1.0


def runs_along_lanes(points: list[Point], lanes: list[Rect]) -> bool:
    """True when a run travels inside another conductor's lane, not across it."""

    for start, end in zip(points, points[1:]):
        horizontal = abs(start.y - end.y) <= ALIGN
        vertical = abs(start.x - end.x) <= ALIGN
        if not horizontal and not vertical:
            continue
        if horizontal:
            y = (start.y + end.y) / 2.0
            lo, hi = (start.x, end.x) if start.x <= end.x else (end.x, start.x)
            if hi - lo < MIN_RUN:
                continue
            for rect in lanes:
                if (rect[2] - rect[0]) < (rect[3] - rect[1]):
                    continue
                # The outer edge is a full gap away. Only the inside counts.
                if y <= rect[1] + 0.05 or y >= rect[3] - 0.05:
                    continue
                if min(hi, rect[2]) - max(lo, rect[0]) >= MIN_RUN:
                    return True
        else:
            x = (start.x + end.x) / 2.0
            lo, hi = (start.y, end.y) if start.y <= end.y else (end.y, start.y)
            if hi - lo < MIN_RUN:
                continue
            for rect in lanes:
                if (rect[2] - rect[0]) >= (rect[3] - rect[1]):
                    continue
                if x <= rect[0] + 0.05 or x >= rect[2] - 0.05:
                    continue
                if min(hi, rect[3]) - max(lo, rect[1]) >= MIN_RUN:
                    return True
    return False


def _on_page(points: list[Point], bounds: Rect | None) -> bool:
    if bounds is None:
        return True
    x0, y0, x1, y1 = bounds
    pad = 8.0
    return all(x0 - pad <= p.x <= x1 + pad and y0 - pad <= p.y <= y1 + pad for p in points)


def _short_drop_clear(points: list[Point], obstacles: list[Rect], lanes: list[Rect]) -> bool:
    """True when a facing drop only clips the pin pad, not another symbol or lane."""

    if lanes and runs_along_lanes(points, lanes):
        return False
    return not path_hits_obstacles(points, obstacles, skip_ends=True, end_clearance=1.2)


def route_orthogonal(
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    obstacles: list[Rect],
    bounds: Rect | None = None,
    stub: float = STUB,
    lanes: list[Rect] | None = None,
    allow_astar: bool = True,
    foreign_paths: list[list[Point]] | None = None,
    same_paths: list[list[Point]] | None = None,
    foreign_pins: list[tuple[float, float]] | None = None,
    y_bounds: tuple[float, float] | None = None,
) -> list[Point]:
    """Orthogonal path from pin A to pin B that walks around *obstacles*.

    ``lanes`` are earlier conductors. The path may cross one. It may not travel
    along it. ``foreign_paths`` lets the router prefer crossing-free detours.
    ``y_bounds`` is a hard horizontal-rail corridor ``(y_top, y_bot)`` that
    routed segments must stay strictly inside.
    """
    lane_boxes = list(lanes or [])
    stub = min(
        _open_stub(ax, ay, a_side, obstacles, stub, y_bounds=y_bounds),
        _open_stub(bx, by, b_side, obstacles, stub, y_bounds=y_bounds),
    )
    facing = (a_side == "bottom" and b_side == "top" and by > ay) or (
        a_side == "top" and b_side == "bottom" and ay > by
    )
    # The symbol pad sticks 0.8 mm past the pin. A straight drop starts on that
    # edge, so the ordinary hit test calls it a body crossing. Trim that pad.
    short_gap = facing and abs(by - ay) < 2.0 * STUB + 0.4

    def clear(pts: list[Point], *, allow_lane: bool = False) -> bool:
        # Same test the geometry check uses: a stub at the pin is exempt, a run through a body is not.
        if path_hits_obstacles(pts, obstacles, skip_ends=True):
            return False
        if not allow_lane and lane_boxes and runs_along_lanes(pts, lane_boxes):
            return False
        if foreign_pins and _hits_foreign_pins(pts, foreign_pins):
            return False
        return True

    def shown(pts: list[Point]) -> list[Point]:
        cleaned = present_route(pts)
        if cleaned is not pts and path_hits_obstacles(cleaned, obstacles, skip_ends=True):
            return pts
        return cleaned

    def polish(pts: list[Point]) -> list[Point]:
        p = _snap_stub_elbows(pts, a_side, b_side, obstacles, lane_boxes, foreign_paths, bounds, y_bounds)
        p = _straighten_staircases(p, a_side, b_side, obstacles, lane_boxes, foreign_paths, bounds, y_bounds)
        return shown(p)

    def on_sheet(pts: list[Point]) -> bool:
        if not _in_y_corridor(pts, y_bounds):
            return False
        if bounds is None:
            return True
        x0, y0, x1, y1 = bounds
        # A pin stub may stand just outside the working rect. A detour to y=-10 may not.
        pad = 8.0
        return all(x0 - pad <= p.x <= x1 + pad and y0 - pad <= p.y <= y1 + pad for p in pts)

    raw = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=stub)
    naive = shown(raw)
    if (
        short_gap
        and _short_drop_clear(naive, obstacles, lane_boxes)
        and _on_page(naive, bounds)
        and _in_y_corridor(naive, y_bounds)
    ):
        # Keep the stub vertices. A bare two-point segment reads as symbol ink to the
        # print importer and merges the wire into the overload pole beside it.
        return _dedupe_pts(naive)
    if clear(naive) and _in_y_corridor(naive, y_bounds):
        snapped = _snap_clear_z_midpoint(
            naive, a_side, b_side, obstacles, lane_boxes, foreign_paths, bounds, y_bounds
        )
        snapped = _strip_interior_collinear(snapped, a_side, b_side, obstacles)
        if (
            (
                not foreign_paths
                or (
                    _count_crossings(snapped, foreign_paths) == 0
                    and (
                        not touches_foreign(snapped, foreign_paths)
                        or needs_separation(snapped, foreign_paths)
                    )
                )
            )
            and not _hits_foreign_pins(snapped, foreign_pins)
            and _in_y_corridor(snapped, y_bounds)
        ):
            return snapped
        # If the naive Z/L crosses or touches a foreign wire, see if a quick local channel avoids it.
        alt_cands = [snapped]
        for pts in _channel_routes(
            ax, ay, a_side, bx, by, b_side, obstacles, stub, bounds=bounds, y_bounds=y_bounds
        ):
            if clear(pts) and on_sheet(pts):
                alt_cands.append(polish(pts))
        best_alt = min(
            alt_cands,
            key=lambda pts: _path_cost_bounded(
                pts,
                bounds,
                foreign_paths=foreign_paths,
                obstacles=obstacles,
                foreign_pins=foreign_pins,
            ),
        )
        if not foreign_paths or not touches_foreign(best_alt, foreign_paths) or stub <= 2.0 + 1e-6:
            return shown(best_alt)
        # Facing pins across a tight channel can snap to the exact same grid stub
        # on two different nets; fall through to evaluate shorter-stub detours.
        alt_fallback = [best_alt]
    else:
        alt_fallback = []
    short_stub = min(2.0, stub)
    if short_stub < stub - 0.2:
        short_raw = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=short_stub)
        short = shown(short_raw)
        if clear(short) and _in_y_corridor(short, y_bounds):
            res_short = _snap_clear_z_midpoint(
                short, a_side, b_side, obstacles, lane_boxes, foreign_paths, bounds, y_bounds
            )
            res_short = _strip_interior_collinear(res_short, a_side, b_side, obstacles)
            if (
                (not foreign_paths or not touches_foreign(res_short, foreign_paths))
                and _in_y_corridor(res_short, y_bounds)
            ):
                return res_short

    detours = _local_detours(ax, ay, a_side, bx, by, b_side, obstacles, stub, y_bounds=y_bounds)
    candidates = [polish(pts) for pts in detours if clear(pts) and on_sheet(pts)]
    # The grid search is the slow part. The lane repair asks for a detour only.
    if allow_astar:
        routed = _astar(
            ax,
            ay,
            a_side,
            bx,
            by,
            b_side,
            obstacles,
            bounds,
            stub,
            lanes=lane_boxes,
            foreign_paths=foreign_paths,
            same_paths=same_paths,
            foreign_pins=foreign_pins,
            y_bounds=y_bounds,
        )
        if routed and clear(routed) and on_sheet(routed):
            candidates.append(polish(routed))
    if not candidates and lane_boxes and allow_astar:
        # Going around the bundle left the page. Draw the crossing instead.
        return route_orthogonal(
            ax,
            ay,
            a_side,
            bx,
            by,
            b_side,
            obstacles,
            bounds=bounds,
            stub=stub,
            lanes=None,
            foreign_paths=foreign_paths,
            same_paths=same_paths,
            foreign_pins=foreign_pins,
            y_bounds=y_bounds,
        )
    if not candidates:
        candidates.extend(
            polish(pts) for pts in detours if clear(pts, allow_lane=True) and on_sheet(pts)
        )
    if not candidates:
        candidates.extend(
            polish(pts)
            for pts in _channel_routes(
                ax, ay, a_side, bx, by, b_side, obstacles, stub, bounds=bounds, y_bounds=y_bounds
            )
            if (clear(pts) or clear(pts, allow_lane=True)) and on_sheet(pts)
        )
    if alt_fallback:
        candidates.extend(alt_fallback)
    if not candidates and y_bounds is not None and allow_astar:
        # Never fall back to a rail-escaping naive route if an interior A* path exists.
        routed_fb = _astar(
            ax,
            ay,
            a_side,
            bx,
            by,
            b_side,
            obstacles,
            bounds,
            min(2.0, stub),
            lanes=None,
            foreign_paths=None,
            same_paths=same_paths,
            foreign_pins=foreign_pins,
            y_bounds=y_bounds,
        )
        if routed_fb and _in_y_corridor(routed_fb, y_bounds):
            candidates.append(shown(routed_fb))
    if not candidates:
        return naive

    def _route_score(pts: list[Point]) -> float:
        return _path_cost_bounded(
            pts,
            bounds,
            foreign_paths=foreign_paths,
            obstacles=obstacles,
            same_paths=same_paths,
            foreign_pins=foreign_pins,
        )

    best = min(candidates, key=_route_score)
    if (
        foreign_paths
        and (touches_foreign(best, foreign_paths) or (foreign_pins and _hits_foreign_pins(best, foreign_pins)))
        and stub > 2.0 + 1e-6
    ):
        # Two facing pins across a tight channel (e.g. 9 mm between I/O cards) can
        # snap their nominal stubs onto the exact same grid coordinate, creating a
        # false junction on different nets. Retry with shorter stubs to separate them.
        retry_stubs = [2.0] if stub <= 2.5 + 1e-6 else [2.0, 2.5]
        extra: list[list[Point]] = []
        for rstub in retry_stubs:
            for pts in _local_detours(ax, ay, a_side, bx, by, b_side, obstacles, rstub, y_bounds=y_bounds):
                if clear(pts) and on_sheet(pts):
                    extra.append(polish(pts))
            for pts in _channel_routes(
                ax, ay, a_side, bx, by, b_side, obstacles, rstub, bounds=bounds, y_bounds=y_bounds
            ):
                if clear(pts) and on_sheet(pts):
                    extra.append(polish(pts))
            if allow_astar:
                routed_s = _astar(
                    ax,
                    ay,
                    a_side,
                    bx,
                    by,
                    b_side,
                    obstacles,
                    bounds,
                    rstub,
                    lanes=lane_boxes,
                    foreign_paths=foreign_paths,
                    same_paths=same_paths,
                    foreign_pins=foreign_pins,
                    y_bounds=y_bounds,
                )
                if routed_s and clear(routed_s) and on_sheet(routed_s):
                    extra.append(polish(routed_s))
        if extra:
            best = min([best, *extra], key=_route_score)
    return shown(best)


def _astar(
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    obstacles: list[Rect],
    bounds: Rect | None,
    stub: float,
    lanes: list[Rect] | None = None,
    foreign_paths: list[list[Point]] | None = None,
    same_paths: list[list[Point]] | None = None,
    foreign_pins: list[tuple[float, float]] | None = None,
    y_bounds: tuple[float, float] | None = None,
) -> list[Point] | None:
    sx, sy = stub_end(ax, ay, a_side, stub)
    ex, ey = stub_end(bx, by, b_side, stub)
    if y_bounds is not None:
        y_top, y_bot = y_bounds
        if y_bot > y_top + 2.0 * RAIL_CLEAR:
            if a_side == "bottom" and ay <= y_top + 0.4 and sy < y_top + RAIL_CLEAR:
                sy = y_top + RAIL_CLEAR
            elif a_side == "top" and ay >= y_bot - 0.4 and sy > y_bot - RAIL_CLEAR:
                sy = y_bot - RAIL_CLEAR
            if b_side == "bottom" and by <= y_top + 0.4 and ey < y_top + RAIL_CLEAR:
                ey = y_top + RAIL_CLEAR
            elif b_side == "top" and by >= y_bot - 0.4 and ey > y_bot - RAIL_CLEAR:
                ey = y_bot - RAIL_CLEAR
    si, sj = _cell(sx, sy)
    ei, ej = _cell(ex, ey)

    if bounds is None:
        xs = [ax, bx, sx, ex]
        ys = [ay, by, sy, ey]
        for x0, y0, x1, y1 in obstacles:
            xs.extend((x0, x1))
            ys.extend((y0, y1))
        bounds = (min(xs) - 20.0, min(ys) - 20.0, max(xs) + 20.0, max(ys) + 20.0)
    i0, j0 = _cell(bounds[0], bounds[1])
    i1, j1 = _cell(bounds[2], bounds[3])
    if i1 < i0:
        i0, i1 = i1, i0
    if j1 < j0:
        j0, j1 = j1, j0
    i0 = min(i0, si, ei) - 6
    i1 = max(i1, si, ei) + 6
    if y_bounds is not None:
        y_top, y_bot = y_bounds
        hard_j0 = int(math.ceil((y_top + RAIL_CLEAR - 1e-9) / GRID))
        hard_j1 = int(math.floor((y_bot - RAIL_CLEAR + 1e-9) / GRID))
        if hard_j0 <= hard_j1:
            sj = min(max(sj, hard_j0), hard_j1)
            ej = min(max(ej, hard_j0), hard_j1)
            j0 = hard_j0
            j1 = hard_j1
        else:
            j0 = min(j0, sj, ej)
            j1 = max(j1, sj, ej)
    else:
        j0 = min(j0, sj, ej) - 6
        j1 = max(j1, sj, ej) + 6

    free = {_cell(ax, ay), _cell(bx, by), (si, sj), (ei, ej)}
    for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
        free.add((si + di, sj + dj))
        free.add((ei + di, ej + dj))

    lane_boxes = list(lanes or [])
    side_dir = {"right": 0, "left": 1, "bottom": 2, "top": 3}
    opp_dir = (1, 0, 3, 2)
    start_rev = opp_dir[side_dir[a_side]]
    end_rev = side_dir[b_side]
    sgx, sgy = _xy(si, sj)
    egx, egy = _xy(ei, ej)
    # Off-grid perpendicular offset means reversing 180° onto the stub creates a
    # parallel double-bar hairpin rather than shortening the stub collinearly.
    start_off_perp = (
        abs(sgy - sy) > 1e-6 if a_side in ("left", "right") else abs(sgx - sx) > 1e-6
    )
    end_off_perp = (
        abs(egy - ey) > 1e-6 if b_side in ("left", "right") else abs(egx - ex) > 1e-6
    )
    has_foreign = bool(foreign_paths)

    nx_cells = i1 - i0 + 1
    ny_cells = j1 - j0 + 1
    grid_size = nx_cells * ny_cells
    inv_grid = 1.0 / GRID
    _ceil = math.ceil
    _floor = math.floor
    _hypot = math.hypot
    _heappop = heapq.heappop
    _heappush = heapq.heappush

    if grid_size <= 2_000_000:
        # Bitmask cell flags:
        # 1=obs, 2=near_obs, 16=same_h, 32=same_v, 64=foreign_near_end, 128=free
        flags = bytearray(grid_size)
        cost_h = [1.0] * grid_size
        cost_v = [1.0] * grid_size
        for fi, fj in free:
            if i0 <= fi <= i1 and j0 <= fj <= j1:
                flags[(fi - i0) * ny_cells + (fj - j0)] = 128

        for x0, y0, x1, y1 in obstacles:
            ci0 = int(_ceil((x0 - 1e-9) * inv_grid))
            if ci0 < i0:
                ci0 = i0
            ci1 = int(_floor((x1 + 1e-9) * inv_grid))
            if ci1 > i1:
                ci1 = i1
            cj0 = int(_ceil((y0 - 1e-9) * inv_grid))
            if cj0 < j0:
                cj0 = j0
            cj1 = int(_floor((y1 + 1e-9) * inv_grid))
            if cj1 > j1:
                cj1 = j1
            if ci0 <= ci1 and cj0 <= cj1:
                rj0 = cj0 - j0
                rj1 = cj1 - j0 + 1
                for ri in range(ci0 - i0, ci1 - i0 + 1):
                    base = ri * ny_cells
                    for idx in range(base + rj0, base + rj1):
                        if not (flags[idx] & 128):
                            flags[idx] |= 1
                            cost_h[idx] = 0.0
                            cost_v[idx] = 0.0
                # Soft 1-cell clearance ring around each symbol (ignores full-sheet title block),
                # plus a 9 mm top tag band so horizontal detours leave room for device tags.
                if (x1 - x0) < 200.0 and (y1 - y0) < 120.0:
                    ni0 = ci0 - 1 if ci0 > i0 else i0
                    ni1 = ci1 + 1 if ci1 < i1 else i1
                    nj0 = cj0 - 1 if cj0 > j0 else j0
                    nj1 = cj1 + 1 if cj1 < j1 else j1
                    tag_j0 = int(_ceil((y0 - 9.0) * inv_grid))
                    if tag_j0 < j0:
                        tag_j0 = j0
                    rnj0 = nj0 - j0
                    rnj1 = nj1 - j0
                    for ri in range(ni0 - i0, ni1 - i0 + 1):
                        base = ri * ny_cells
                        idx_t = base + rnj0
                        if not (flags[idx_t] & 131):
                            flags[idx_t] |= 2
                            cost_h[idx_t] += 1.5
                            cost_v[idx_t] += 1.5
                        idx_b = base + rnj1
                        if not (flags[idx_b] & 131):
                            flags[idx_b] |= 2
                            cost_h[idx_b] += 1.5
                            cost_v[idx_b] += 1.5
                    if tag_j0 < cj0:
                        rtj0 = tag_j0 - j0
                        for ri in range(ci0 - i0, ci1 - i0 + 1):
                            base = ri * ny_cells
                            for idx in range(base + rtj0, base + rj0):
                                if not (flags[idx] & 131):
                                    flags[idx] |= 2
                                    cost_h[idx] += 1.5
                                    cost_v[idx] += 1.5
                    base_l = (ni0 - i0) * ny_cells
                    base_r = (ni1 - i0) * ny_cells
                    for rj in range(rnj0, rnj1 + 1):
                        idx_l = base_l + rj
                        if not (flags[idx_l] & 131):
                            flags[idx_l] |= 2
                            cost_h[idx_l] += 1.5
                            cost_v[idx_l] += 1.5
                        idx_r = base_r + rj
                        if not (flags[idx_r] & 131):
                            flags[idx_r] |= 2
                            cost_h[idx_r] += 1.5
                            cost_v[idx_r] += 1.5

        for x0, y0, x1, y1 in lane_boxes:
            ci0 = int(_ceil((x0 - 1e-9) * inv_grid))
            if ci0 < i0:
                ci0 = i0
            ci1 = int(_floor((x1 + 1e-9) * inv_grid))
            if ci1 > i1:
                ci1 = i1
            cj0 = int(_ceil((y0 - 1e-9) * inv_grid))
            if cj0 < j0:
                cj0 = j0
            cj1 = int(_floor((y1 + 1e-9) * inv_grid))
            if cj1 > j1:
                cj1 = j1
            if ci0 <= ci1 and cj0 <= cj1:
                target_cost = cost_h if (x1 - x0) >= (y1 - y0) else cost_v
                rj0 = cj0 - j0
                rj1 = cj1 - j0 + 1
                for ri in range(ci0 - i0, ci1 - i0 + 1):
                    base = ri * ny_cells
                    for idx in range(base + rj0, base + rj1):
                        if not (flags[idx] & 128):
                            target_cost[idx] = 0.0

        if same_paths:
            for raw_sp in same_paths:
                sp_xy = _clean_ortho_xy(raw_sp)
                for (pax, pay), (pbx, pby) in zip(sp_xy, sp_xy[1:]):
                    if abs(pay - pby) <= 0.1 and abs(pax - pbx) > 0.5:
                        cj = int(round(pay * inv_grid))
                        if j0 <= cj <= j1:
                            rj = cj - j0
                            ci0 = max(i0, int(round((pax if pax <= pbx else pbx) * inv_grid)))
                            ci1 = min(i1, int(round((pbx if pax <= pbx else pax) * inv_grid)))
                            for ci in range(ci0, ci1 + 1):
                                flags[(ci - i0) * ny_cells + rj] |= 16
                    elif abs(pax - pbx) <= 0.1 and abs(pay - pby) > 0.5:
                        ci = int(round(pax * inv_grid))
                        if i0 <= ci <= i1:
                            base = (ci - i0) * ny_cells
                            cj0 = max(j0, int(round((pay if pay <= pby else pby) * inv_grid)))
                            cj1 = min(j1, int(round((pby if pay <= pby else pay) * inv_grid)))
                            for cj in range(cj0, cj1 + 1):
                                flags[base + (cj - j0)] |= 32

        foreign_end_pts: list[tuple[float, float]] = list(foreign_pins or [])
        par_cost = ASTAR_PARALLEL_COST
        lane_gap_eps = LANE_GAP - 1e-6
        grid_step = GRID
        if foreign_paths:
            par_flags = bytearray(grid_size)
            for raw_path in foreign_paths:
                path_xy = _clean_ortho_xy(raw_path)
                if len(path_xy) < 2:
                    continue
                foreign_end_pts.append(path_xy[0])
                foreign_end_pts.append(path_xy[-1])
                for (pax, pay), (pbx, pby) in zip(path_xy, path_xy[1:]):
                    if abs(pax - pbx) <= 0.1 and abs(pay - pby) > 0.5:
                        fx = (pax + pbx) * 0.5
                        ci = int(round(fx * inv_grid))
                        y0, y1 = (pay, pby) if pay <= pby else (pby, pay)
                        if i0 <= ci <= i1:
                            y_lo = y0 - 0.15
                            y_hi = y1 + 0.15
                            cj0 = max(j0, int(_floor(y_lo * inv_grid)))
                            cj1 = min(j1, int(_ceil(y_hi * inv_grid)))
                            base = (ci - i0) * ny_cells
                            for cj in range(cj0, cj1 + 1):
                                ny_mm = cj * grid_step
                                if y_lo < ny_mm < y_hi:
                                    idx = base + (cj - j0)
                                    if cost_h[idx] and not (flags[idx] & 16):
                                        cost_h[idx] += ASTAR_CROSS_COST
                        lo_i = max(i0, int(_floor((fx - LANE_GAP) * inv_grid)))
                        hi_i = min(i1, int(_ceil((fx + LANE_GAP) * inv_grid)))
                        yp0 = y0 - 0.5
                        yp1 = y1 + 0.5
                        cj0_p = max(j0, int(_floor(yp0 * inv_grid)))
                        cj1_p = min(j1, int(_ceil(yp1 * inv_grid)))
                        for bi in range(lo_i, hi_i + 1):
                            if abs(bi * grid_step - fx) >= lane_gap_eps:
                                continue
                            base = (bi - i0) * ny_cells
                            for cj in range(cj0_p, cj1_p + 1):
                                ny_mm = cj * grid_step
                                if yp0 <= ny_mm <= yp1:
                                    idx = base + (cj - j0)
                                    if cost_v[idx] and not (par_flags[idx] & 2):
                                        par_flags[idx] |= 2
                                        cost_v[idx] += par_cost
                    elif abs(pay - pby) <= 0.1 and abs(pax - pbx) > 0.5:
                        fy = (pay + pby) * 0.5
                        cj = int(round(fy * inv_grid))
                        x0, x1 = (pax, pbx) if pax <= pbx else (pbx, pax)
                        if j0 <= cj <= j1:
                            x_lo = x0 - 0.15
                            x_hi = x1 + 0.15
                            ci0 = max(i0, int(_floor(x_lo * inv_grid)))
                            ci1 = min(i1, int(_ceil(x_hi * inv_grid)))
                            rj = cj - j0
                            for ci in range(ci0, ci1 + 1):
                                nx_mm = ci * grid_step
                                if x_lo < nx_mm < x_hi:
                                    idx = (ci - i0) * ny_cells + rj
                                    if cost_v[idx] and not (flags[idx] & 32):
                                        cost_v[idx] += ASTAR_CROSS_COST
                        lo_j = max(j0, int(_floor((fy - LANE_GAP) * inv_grid)))
                        hi_j = min(j1, int(_ceil((fy + LANE_GAP) * inv_grid)))
                        xp0 = x0 - 0.5
                        xp1 = x1 + 0.5
                        ci0_p = max(i0, int(_floor(xp0 * inv_grid)))
                        ci1_p = min(i1, int(_ceil(xp1 * inv_grid)))
                        for bj in range(lo_j, hi_j + 1):
                            if abs(bj * grid_step - fy) >= lane_gap_eps:
                                continue
                            rj = bj - j0
                            for ci in range(ci0_p, ci1_p + 1):
                                nx_mm = ci * grid_step
                                if xp0 <= nx_mm <= xp1:
                                    idx = (ci - i0) * ny_cells + rj
                                    if cost_h[idx] and not (par_flags[idx] & 1):
                                        par_flags[idx] |= 1
                                        cost_h[idx] += par_cost

        own_cells = {_cell(ax, ay), _cell(bx, by), (si, sj), (ei, ej)}
        for fx, fy in foreign_end_pts:
            if _hypot(fx - ax, fy - ay) <= 0.25 or _hypot(fx - bx, fy - by) <= 0.25:
                continue
            ci_lo = max(i0, int(_floor((fx - 2.6) * inv_grid)))
            ci_hi = min(i1, int(_ceil((fx + 2.6) * inv_grid)))
            cj_lo = max(j0, int(_floor((fy - 2.6) * inv_grid)))
            cj_hi = min(j1, int(_ceil((fy + 2.6) * inv_grid)))
            for ci in range(ci_lo, ci_hi + 1):
                base = (ci - i0) * ny_cells
                dx_mm = ci * grid_step - fx
                for cj in range(cj_lo, cj_hi + 1):
                    if (ci, cj) in own_cells:
                        continue
                    d = _hypot(dx_mm, cj * grid_step - fy)
                    idx = base + (cj - j0)
                    if d <= 1.6:
                        flags[idx] |= 1
                        cost_h[idx] = 0.0
                        cost_v[idx] = 0.0
                    elif d <= 2.6 and not (flags[idx] & 65):
                        flags[idx] |= 64
                        if cost_h[idx]:
                            cost_h[idx] += 16.0
                        if cost_v[idx]:
                            cost_v[idx] += 16.0

        sri, srj = si - i0, sj - j0
        eri, erj = ei - i0, ej - j0
        sidx = sri * ny_cells + srj
        eidx = eri * ny_cells + erj
        best_arr = [1e30] * grid_size
        best_arr[sidx] = 0.0
        came_arr = [-1] * grid_size
        turn_cost = TURN
        turn10 = TURN * 10.0
        nx_lim = nx_cells - 1
        ny_lim = ny_cells - 1
        eidx_pen = eidx if end_off_perp else -1
        found = sidx == eidx
        heap_f: list[tuple[float, float, int, int]] = []
        if not found:
            cur_h = (sri - eri if sri >= eri else eri - sri) + (srj - erj if srj >= erj else erj - srj)
            # Expand start cell once so pdir in the main loop is always in 0..3.
            if sri < nx_lim:
                nidx = sidx + ny_cells
                c = cost_h[nidx]
                if c:
                    ng = c + (turn10 if (start_off_perp and start_rev == 0) else 0.0)
                    if nidx == eidx_pen and end_rev == 0:
                        ng += turn10
                    best_arr[nidx] = ng
                    came_arr[nidx] = sidx
                    nh = cur_h + 1 if sri >= eri else cur_h - 1
                    _heappush(heap_f, (ng + nh, ng, nidx, 0))
            if sri > 0:
                nidx = sidx - ny_cells
                c = cost_h[nidx]
                if c:
                    ng = c + (turn10 if (start_off_perp and start_rev == 1) else 0.0)
                    if nidx == eidx_pen and end_rev == 1:
                        ng += turn10
                    best_arr[nidx] = ng
                    came_arr[nidx] = sidx
                    nh = cur_h - 1 if sri > eri else cur_h + 1
                    _heappush(heap_f, (ng + nh, ng, nidx, 1))
            if srj < ny_lim:
                nidx = sidx + 1
                c = cost_v[nidx]
                if c:
                    ng = c + (turn10 if (start_off_perp and start_rev == 2) else 0.0)
                    if nidx == eidx_pen and end_rev == 2:
                        ng += turn10
                    best_arr[nidx] = ng
                    came_arr[nidx] = sidx
                    nh = cur_h + 1 if srj >= erj else cur_h - 1
                    _heappush(heap_f, (ng + nh, ng, nidx, 2))
            if srj > 0:
                nidx = sidx - 1
                c = cost_v[nidx]
                if c:
                    ng = c + (turn10 if (start_off_perp and start_rev == 3) else 0.0)
                    if nidx == eidx_pen and end_rev == 3:
                        ng += turn10
                    best_arr[nidx] = ng
                    came_arr[nidx] = sidx
                    nh = cur_h - 1 if srj > erj else cur_h + 1
                    _heappush(heap_f, (ng + nh, ng, nidx, 3))

        while heap_f:
            _f, g, idx, pdir = _heappop(heap_f)
            if g > best_arr[idx] + 1e-9:
                continue
            if idx == eidx:
                found = True
                break
            ri = idx // ny_cells
            rj = idx - ri * ny_cells
            cur_h = (ri - eri if ri >= eri else eri - ri) + (rj - erj if rj >= erj else erj - rj)
            # Direction 0: (+1, 0)
            if pdir != 1 and ri < nx_lim:
                nidx = idx + ny_cells
                c = cost_h[nidx]
                if c:
                    ng = g + c if pdir == 0 else g + c + turn_cost
                    if nidx == eidx_pen and end_rev == 0:
                        ng += turn10
                    if ng < best_arr[nidx] - 1e-9:
                        best_arr[nidx] = ng
                        came_arr[nidx] = idx
                        nh = cur_h + 1 if ri >= eri else cur_h - 1
                        _heappush(heap_f, (ng + nh, ng, nidx, 0))
            # Direction 1: (-1, 0)
            if pdir != 0 and ri > 0:
                nidx = idx - ny_cells
                c = cost_h[nidx]
                if c:
                    ng = g + c if pdir == 1 else g + c + turn_cost
                    if nidx == eidx_pen and end_rev == 1:
                        ng += turn10
                    if ng < best_arr[nidx] - 1e-9:
                        best_arr[nidx] = ng
                        came_arr[nidx] = idx
                        nh = cur_h - 1 if ri > eri else cur_h + 1
                        _heappush(heap_f, (ng + nh, ng, nidx, 1))
            # Direction 2: (0, +1)
            if pdir != 3 and rj < ny_lim:
                nidx = idx + 1
                c = cost_v[nidx]
                if c:
                    ng = g + c if pdir == 2 else g + c + turn_cost
                    if nidx == eidx_pen and end_rev == 2:
                        ng += turn10
                    if ng < best_arr[nidx] - 1e-9:
                        best_arr[nidx] = ng
                        came_arr[nidx] = idx
                        nh = cur_h + 1 if rj >= erj else cur_h - 1
                        _heappush(heap_f, (ng + nh, ng, nidx, 2))
            # Direction 3: (0, -1)
            if pdir != 2 and rj > 0:
                nidx = idx - 1
                c = cost_v[nidx]
                if c:
                    ng = g + c if pdir == 3 else g + c + turn_cost
                    if nidx == eidx_pen and end_rev == 3:
                        ng += turn10
                    if ng < best_arr[nidx] - 1e-9:
                        best_arr[nidx] = ng
                        came_arr[nidx] = idx
                        nh = cur_h - 1 if rj > erj else cur_h + 1
                        _heappush(heap_f, (ng + nh, ng, nidx, 3))
        if not found:
            return None
        cells: list[tuple[int, int]] = []
        cur_idx = eidx
        while cur_idx != sidx:
            cri = cur_idx // ny_cells
            cells.append((cri + i0, cur_idx - cri * ny_cells + j0))
            cur_idx = came_arr[cur_idx]
        cells.append((si, sj))
        cells.reverse()
    else:
        obs_cells: set[tuple[int, int]] = set()
        near_obs_cells: set[tuple[int, int]] = set()
        for x0, y0, x1, y1 in obstacles:
            ci0 = max(i0, int(_ceil((x0 - 1e-9) * inv_grid)))
            ci1 = min(i1, int(_floor((x1 + 1e-9) * inv_grid)))
            cj0 = max(j0, int(_ceil((y0 - 1e-9) * inv_grid)))
            cj1 = min(j1, int(_floor((y1 + 1e-9) * inv_grid)))
            if ci0 <= ci1 and cj0 <= cj1:
                for ci in range(ci0, ci1 + 1):
                    for cj in range(cj0, cj1 + 1):
                        obs_cells.add((ci, cj))
                if (x1 - x0) < 200.0 and (y1 - y0) < 120.0:
                    n_i0, n_i1 = max(i0, ci0 - 1), min(i1, ci1 + 1)
                    n_j0, n_j1 = max(j0, cj0 - 1), min(j1, cj1 + 1)
                    tag_j0 = max(j0, int(_ceil((y0 - 9.0) * inv_grid)))
                    for ci in range(n_i0, n_i1 + 1):
                        near_obs_cells.add((ci, n_j0))
                        near_obs_cells.add((ci, n_j1))
                    for ci in range(ci0, ci1 + 1):
                        for cj in range(tag_j0, cj0):
                            near_obs_cells.add((ci, cj))
                    for cj in range(n_j0, n_j1 + 1):
                        near_obs_cells.add((n_i0, cj))
                        near_obs_cells.add((n_i1, cj))
        obs_cells -= free
        near_obs_cells -= obs_cells
        near_obs_cells -= free

        lane_h_cells: set[tuple[int, int]] = set()
        lane_v_cells: set[tuple[int, int]] = set()
        for x0, y0, x1, y1 in lane_boxes:
            ci0 = max(i0, int(_ceil((x0 - 1e-9) * inv_grid)))
            ci1 = min(i1, int(_floor((x1 + 1e-9) * inv_grid)))
            cj0 = max(j0, int(_ceil((y0 - 1e-9) * inv_grid)))
            cj1 = min(j1, int(_floor((y1 + 1e-9) * inv_grid)))
            if ci0 <= ci1 and cj0 <= cj1:
                target_set = lane_h_cells if (x1 - x0) >= (y1 - y0) else lane_v_cells
                for ci in range(ci0, ci1 + 1):
                    for cj in range(cj0, cj1 + 1):
                        target_set.add((ci, cj))
        lane_h_cells -= free
        lane_v_cells -= free

        foreign_v_at: dict[int, list[tuple[float, float]]] = {}
        foreign_h_at: dict[int, list[tuple[float, float]]] = {}
        foreign_v_near: dict[int, list[tuple[float, float, float]]] = {}
        foreign_h_near: dict[int, list[tuple[float, float, float]]] = {}
        foreign_end_pts_fb: list[tuple[float, float]] = list(foreign_pins or [])
        foreign_end_cells: set[tuple[int, int]] = set()
        foreign_near_end_cells: set[tuple[int, int]] = set()
        if foreign_paths:
            for raw_path in foreign_paths:
                path_xy = _clean_ortho_xy(raw_path)
                if len(path_xy) < 2:
                    continue
                foreign_end_pts_fb.append(path_xy[0])
                foreign_end_pts_fb.append(path_xy[-1])
                for (pax, pay), (pbx, pby) in zip(path_xy, path_xy[1:]):
                    if abs(pax - pbx) <= 0.1 and abs(pay - pby) > 0.5:
                        fx = (pax + pbx) * 0.5
                        ci = int(round(fx * inv_grid))
                        y0, y1 = (pay, pby) if pay <= pby else (pby, pay)
                        foreign_v_at.setdefault(ci, []).append((y0 - 0.15, y1 + 0.15))
                        for bi in range(int(_floor((fx - LANE_GAP) * inv_grid)), int(_ceil((fx + LANE_GAP) * inv_grid)) + 1):
                            foreign_v_near.setdefault(bi, []).append((fx, y0, y1))
                    elif abs(pay - pby) <= 0.1 and abs(pax - pbx) > 0.5:
                        fy = (pay + pby) * 0.5
                        cj = int(round(fy * inv_grid))
                        x0, x1 = (pax, pbx) if pax <= pbx else (pbx, pax)
                        foreign_h_at.setdefault(cj, []).append((x0 - 0.15, x1 + 0.15))
                        for bj in range(int(_floor((fy - LANE_GAP) * inv_grid)), int(_ceil((fy + LANE_GAP) * inv_grid)) + 1):
                            foreign_h_near.setdefault(bj, []).append((fy, x0, x1))

        own_cells = {_cell(ax, ay), _cell(bx, by), (si, sj), (ei, ej)}
        for fx, fy in foreign_end_pts_fb:
            if _hypot(fx - ax, fy - ay) <= 0.25 or _hypot(fx - bx, fy - by) <= 0.25:
                continue
            ci_lo = max(i0, int(_floor((fx - 2.6) * inv_grid)))
            ci_hi = min(i1, int(_ceil((fx + 2.6) * inv_grid)))
            cj_lo = max(j0, int(_floor((fy - 2.6) * inv_grid)))
            cj_hi = min(j1, int(_ceil((fy + 2.6) * inv_grid)))
            for ci in range(ci_lo, ci_hi + 1):
                for cj in range(cj_lo, cj_hi + 1):
                    if (ci, cj) in own_cells:
                        continue
                    d = _hypot(ci * GRID - fx, cj * GRID - fy)
                    if d <= 1.6:
                        foreign_end_cells.add((ci, cj))
                    elif d <= 2.6:
                        foreign_near_end_cells.add((ci, cj))
        obs_cells |= foreign_end_cells

        same_h_cells: set[tuple[int, int]] = set()
        same_v_cells: set[tuple[int, int]] = set()
        if same_paths:
            for raw_sp in same_paths:
                sp_xy = _clean_ortho_xy(raw_sp)
                for (pax, pay), (pbx, pby) in zip(sp_xy, sp_xy[1:]):
                    if abs(pay - pby) <= 0.1 and abs(pax - pbx) > 0.5:
                        cj = int(round(pay * inv_grid))
                        ci0 = max(i0, int(round(min(pax, pbx) * inv_grid)))
                        ci1 = min(i1, int(round(max(pax, pbx) * inv_grid)))
                        for ci in range(ci0, ci1 + 1):
                            same_h_cells.add((ci, cj))
                    elif abs(pax - pbx) <= 0.1 and abs(pay - pby) > 0.5:
                        ci = int(round(pax * inv_grid))
                        cj0 = max(j0, int(round(min(pay, pby) * inv_grid)))
                        cj1 = min(j1, int(round(max(pay, pby) * inv_grid)))
                        for cj in range(cj0, cj1 + 1):
                            same_v_cells.add((ci, cj))

        dirs = ((1, 0), (-1, 0), (0, 1), (0, -1))
        heap: list[tuple[float, float, int, int, int | None]] = [
            (float(abs(si - ei) + abs(sj - ej)), 0.0, si, sj, None)
        ]
        came: dict[tuple[int, int], tuple[int, int]] = {}
        best = {(si, sj): 0.0}
        found = False
        while heap:
            _f, g, i, j, pdir = _heappop(heap)
            if g > best.get((i, j), 1e9) + 1e-9:
                continue
            if i == ei and j == ej:
                found = True
                break
            for d, (di, dj) in enumerate(dirs):
                ni, nj = i + di, j + dj
                if ni < i0 or ni > i1 or nj < j0 or nj > j1:
                    continue
                ncell = (ni, nj)
                if ncell in obs_cells:
                    continue
                if dj == 0:
                    if lane_h_cells and ncell in lane_h_cells:
                        continue
                else:
                    if lane_v_cells and ncell in lane_v_cells:
                        continue
                step_turn = TURN if pdir is not None and pdir != d else 0.0
                if start_off_perp and pdir is None and d == start_rev:
                    step_turn += TURN * 10.0
                if end_off_perp and ni == ei and nj == ej and d == end_rev:
                    step_turn += TURN * 10.0
                step_cross = 0.0
                if has_foreign:
                    if dj == 0:
                        ny = nj * GRID
                        if not (same_h_cells and ncell in same_h_cells):
                            v_list = foreign_v_at.get(ni)
                            if v_list:
                                for lo, hi in v_list:
                                    if lo < ny < hi:
                                        step_cross += ASTAR_CROSS_COST
                        h_list = foreign_h_near.get(nj)
                        if h_list:
                            nx = ni * GRID
                            for fy, x0, x1 in h_list:
                                if abs(ny - fy) < LANE_GAP - 1e-6 and x0 - 0.5 <= nx <= x1 + 0.5:
                                    step_cross += ASTAR_PARALLEL_COST
                                    break
                    else:
                        nx = ni * GRID
                        if not (same_v_cells and ncell in same_v_cells):
                            h_list2 = foreign_h_at.get(nj)
                            if h_list2:
                                for lo, hi in h_list2:
                                    if lo < nx < hi:
                                        step_cross += ASTAR_CROSS_COST
                        v_list2 = foreign_v_near.get(ni)
                        if v_list2:
                            ny = nj * GRID
                            for fx, y0, y1 in v_list2:
                                if abs(nx - fx) < LANE_GAP - 1e-6 and y0 - 0.5 <= ny <= y1 + 0.5:
                                    step_cross += ASTAR_PARALLEL_COST
                                    break
                step_hug = 1.5 if ncell in near_obs_cells else 0.0
                if foreign_near_end_cells and ncell in foreign_near_end_cells:
                    step_hug += 16.0
                ng = g + 1.0 + step_turn + step_cross + step_hug
                prev = best.get(ncell)
                if prev is not None and ng >= prev - 1e-9:
                    continue
                best[ncell] = ng
                came[ncell] = (i, j)
                _heappush(heap, (ng + abs(ni - ei) + abs(nj - ej), ng, ni, nj, d))

        if not found:
            return None
        cells = [(ei, ej)]
        cur = (ei, ej)
        while cur != (si, sj):
            cur = came[cur]
            cells.append(cur)
        cells.reverse()
    gx0, gy0 = _xy(*cells[0])
    gx1, gy1 = _xy(*cells[-1])

    def _elbow(
        p0x: float,
        p0y: float,
        p1x: float,
        p1y: float,
        prefer_h_first: bool,
    ) -> Point | None:
        if abs(p0x - p1x) <= 1e-6 or abs(p0y - p1y) <= 1e-6:
            return None
        cand_a = Point(x=p1x, y=p0y) if prefer_h_first else Point(x=p0x, y=p1y)
        cand_b = Point(x=p0x, y=p1y) if prefer_h_first else Point(x=p1x, y=p0y)
        p0, p1 = Point(x=p0x, y=p0y), Point(x=p1x, y=p1y)
        if y_bounds is not None:
            y_top, y_bot = y_bounds
            a_ok = y_top + RAIL_CLEAR - 1e-4 <= cand_a.y <= y_bot - RAIL_CLEAR + 1e-4
            b_ok = y_top + RAIL_CLEAR - 1e-4 <= cand_b.y <= y_bot - RAIL_CLEAR + 1e-4
            if not a_ok and b_ok:
                cand_a, cand_b = cand_b, cand_a
        if not path_hits_obstacles([p0, cand_a, p1], obstacles, skip_ends=False):
            return cand_a
        if not path_hits_obstacles([p0, cand_b, p1], obstacles, skip_ends=False):
            return cand_b
        return cand_a

    pts = [Point(x=ax, y=ay), Point(x=sx, y=sy)]
    start_elbow = _elbow(sx, sy, gx0, gy0, a_side in ("top", "bottom"))
    if start_elbow is not None:
        pts.append(start_elbow)
    pts.extend(Point(x=x, y=y) for x, y in (_xy(i, j) for i, j in cells))
    end_elbow = _elbow(gx1, gy1, ex, ey, b_side in ("left", "right"))
    if end_elbow is not None:
        pts.append(end_elbow)
    pts.extend((Point(x=ex, y=ey), Point(x=bx, y=by)))
    return _ensure_stub_vertices(_simplify(pts), a_side, b_side, obstacles)
