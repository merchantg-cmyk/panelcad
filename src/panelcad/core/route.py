"""Orthogonal wire routing that goes around symbols instead of through them."""

from __future__ import annotations

import heapq
import math
from typing import Iterable

from panelcad.core.geometry import Point, Side, manhattan_route, rotate_point

GRID = 2.5
PAD = 2.5
STUB = 6.0
TURN = 2.0
CHANNEL_PAD = 4.0

Rect = tuple[float, float, float, float]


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
    w = -width if mirror else width
    if r == 0:
        x0, x1 = x + 0.0, x + w
        y0, y1 = y + 0.0, y + height
    elif r == 90:
        x0, x1 = x + 0.0, x - height
        y0, y1 = y + 0.0, y + w
    elif r == 180:
        x0, x1 = x + 0.0, x - w
        y0, y1 = y + 0.0, y - height
    elif r == 270:
        x0, x1 = x + 0.0, x + height
        y0, y1 = y + 0.0, y - w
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
    rx0, ry0, rx1, ry1 = rect
    if rx1 < rx0:
        rx0, rx1 = rx1, rx0
    if ry1 < ry0:
        ry0, ry1 = ry1, ry0
    eps = 0.15
    if abs(y0 - y1) <= eps:
        y = y0
        if y < ry0 - eps or y > ry1 + eps:
            return False
        a, b = (x0, x1) if x0 <= x1 else (x1, x0)
        return not (b <= rx0 + eps or a >= rx1 - eps)
    if abs(x0 - x1) <= eps:
        x = x0
        if x < rx0 - eps or x > rx1 + eps:
            return False
        a, b = (y0, y1) if y0 <= y1 else (y1, y0)
        return not (b <= ry0 + eps or a >= ry1 - eps)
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
    out = [Point(x=points[0].x, y=points[0].y)]
    for p in points[1:]:
        prev = out[-1]
        if abs(prev.x - p.x) < 1e-6 and abs(prev.y - p.y) < 1e-6:
            continue
        out.append(Point(x=p.x, y=p.y))
    return out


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
        d = _point_seg_dist(x, y, a, b)
        if d < best_d:
            best_d = d
            best = (i, kind)
    return best


def _point_seg_dist(x: float, y: float, a: Point, b: Point) -> float:
    dx, dy = b.x - a.x, b.y - a.y
    len2 = dx * dx + dy * dy
    if len2 < 1e-9:
        return ((x - a.x) ** 2 + (y - a.y) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((x - a.x) * dx + (y - a.y) * dy) / len2))
    px, py = a.x + t * dx, a.y + t * dy
    return ((x - px) ** 2 + (y - py) ** 2) ** 0.5


_ORTHO_TOL = 1e-3


def _clean_ortho_points(points: list[Point], *, tol: float = _ORTHO_TOL) -> list[Point]:
    """Drop duplicate vertices and strictly collinear interior vertices."""

    if not points:
        return points
    a0 = Point(x=points[0].x, y=points[0].y)
    b0 = Point(x=points[-1].x, y=points[-1].y)
    pts = _dedupe_pts(points)
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        simp: list[Point] = [pts[0]]
        for p in pts[1:-1]:
            a = simp[-1]
            if abs(a.x - p.x) <= tol and abs(a.y - p.y) <= tol:
                changed = True
                continue
            simp.append(p)
        if abs(simp[-1].x - pts[-1].x) <= tol and abs(simp[-1].y - pts[-1].y) <= tol and len(simp) >= 2:
            simp[-1] = pts[-1]
            changed = True
        else:
            simp.append(pts[-1])
        out: list[Point] = [simp[0]]
        for idx in range(1, len(simp) - 1):
            a, b, c = out[-1], simp[idx], simp[idx + 1]
            col_h = abs(a.y - b.y) <= tol and abs(b.y - c.y) <= tol
            col_v = abs(a.x - b.x) <= tol and abs(b.x - c.x) <= tol
            if col_h or col_v:
                changed = True
                continue
            out.append(b)
        out.append(simp[-1])
        pts = _dedupe_pts(out)
        if len(pts) != len(out):
            changed = True
    if pts:
        pts[0] = a0
        pts[-1] = b0
    return pts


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
        best: tuple[int, list[Point], float, list[_Run], list[_Run], list[_Run]] | None = None
        for step in range(1, 10):
            for sign in (1, -1):
                cand = _nudge_seg(pts, index, kind, sign * step * GRID)
                if cand is None or len(cand) < 2:
                    continue
                # Any shared channel longer than half a millimetre still counts.
                # Landing on a different number does not clear the one we left.
                cand_05 = _runs(cand, skip_stubs=False, min_run=0.5)
                share = _shared_lane_length_runs(cand_05, other_05, min_len=0.5)
                if share > before_share - 0.05:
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
    for idx in range(start, end):
        a = points[idx]
        b = points[idx + 1]
        ax, ay, bx, by = a.x, a.y, b.x, b.y
        for rect in obstacles:
            if _segment_hits_rect(ax, ay, bx, by, rect):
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


def _stub_end(x: float, y: float, side: Side, stub: float) -> tuple[float, float]:
    if side == "left":
        return (x - stub, y)
    if side == "right":
        return (x + stub, y)
    if side == "top":
        return (x, y - stub)
    return (x, y + stub)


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


def _path_cost_bounded(points: list[Point], bounds: Rect | None) -> float:
    cost = _path_cost(points)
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
) -> list[list[Point]]:
    """3–4 corner paths that run entirely above / below / left / right of obstacles."""
    if not obstacles:
        return []
    sx, sy = _stub_end(ax, ay, a_side, stub)
    ex, ey = _stub_end(bx, by, b_side, stub)
    # Title block spans the sheet — do not park a channel under it.
    cluster = [r for r in obstacles if (r[2] - r[0]) < 200.0 and (r[3] - r[1]) < 120.0]
    if not cluster:
        cluster = list(obstacles)
    minx = min(r[0] for r in cluster)
    miny = min(r[1] for r in cluster)
    maxx = max(r[2] for r in cluster)
    maxy = max(r[3] for r in cluster)
    pad = CHANNEL_PAD
    channels: list[tuple[str, float]] = [
        ("h", miny - pad),
        ("h", maxy + pad),
        ("v", minx - pad),
        ("v", maxx + pad),
    ]
    out: list[list[Point]] = []
    for kind, pos in channels:
        pos = _clip_channel_pos(kind, pos, bounds)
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
        pts = _simplify(pts)
        if not path_hits_obstacles(pts, obstacles):
            out.append(pts)
    return out


def _clip_channel_pos(kind: str, pos: float, bounds: Rect | None) -> float:
    if bounds is None:
        return pos
    x0, y0, x1, y1 = bounds
    if kind == "h":
        return min(max(pos, y0 + 1.0), y1 - 1.0)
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
) -> list[list[Point]]:
    """Walk around only the boxes the naive path actually hits — not the whole sheet."""
    naive = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=stub)
    hits = [r for r in obstacles if path_hits_obstacles(naive, [r])]
    if not hits:
        return []
    sx, sy = _stub_end(ax, ay, a_side, stub)
    ex, ey = _stub_end(bx, by, b_side, stub)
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
    for x0, y0, x1, y1 in boxes:
        pad = CHANNEL_PAD
        options = [
            ("h", y0 - pad),
            ("h", y1 + pad),
            ("v", x0 - pad),
            ("v", x1 + pad),
        ]
        for kind, pos in options:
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
            pts = _simplify(pts)
            if not path_hits_obstacles(pts, obstacles):
                out.append(pts)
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


def _open_stub(x: float, y: float, side: Side, obstacles: list[Rect], stub: float) -> float:
    """Shorten a pin stub that would end inside a symbol the pin is not already in.

    A 6 mm stub out of a fuse whose neighbor is 2 mm away starts inside that
    neighbor, and every detour is then rejected. The wire is drawn through it.
    """

    length = stub
    while length > 1.0:
        sx, sy = _stub_end(x, y, side, length)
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
) -> list[Point]:
    """Orthogonal path from pin A to pin B that walks around *obstacles*.

    ``lanes`` are earlier conductors. The path may cross one. It may not travel
    along it.
    """
    lane_boxes = list(lanes or [])
    stub = min(
        _open_stub(ax, ay, a_side, obstacles, stub),
        _open_stub(bx, by, b_side, obstacles, stub),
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
        return True

    def shown(pts: list[Point]) -> list[Point]:
        cleaned = present_route(pts)
        if cleaned is not pts and path_hits_obstacles(cleaned, obstacles, skip_ends=True):
            return pts
        return cleaned

    raw = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=stub)
    naive = shown(raw)
    if short_gap and _short_drop_clear(naive, obstacles, lane_boxes) and _on_page(naive, bounds):
        # Keep the stub vertices. A bare two-point segment reads as symbol ink to the
        # print importer and merges the wire into the overload pole beside it.
        return _dedupe_pts(naive)
    if clear(naive):
        return naive
    short_stub = min(2.0, stub)
    if short_stub < stub - 0.2:
        short_raw = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=short_stub)
        short = shown(short_raw)
        if clear(short):
            return short
    def on_sheet(pts: list[Point]) -> bool:
        if bounds is None:
            return True
        x0, y0, x1, y1 = bounds
        # A pin stub may stand just outside the working rect. A detour to y=-10 may not.
        pad = 8.0
        return all(x0 - pad <= p.x <= x1 + pad and y0 - pad <= p.y <= y1 + pad for p in pts)

    detours = _local_detours(ax, ay, a_side, bx, by, b_side, obstacles, stub)
    candidates = [pts for pts in detours if clear(pts) and on_sheet(pts)]
    # The grid search is the slow part. The lane repair asks for a detour only.
    if allow_astar:
        routed = _astar(ax, ay, a_side, bx, by, b_side, obstacles, bounds, stub, lanes=lane_boxes)
        if routed and clear(routed) and on_sheet(routed):
            candidates.append(routed)
    if not candidates and lane_boxes and allow_astar:
        # Going around the bundle left the page. Draw the crossing instead.
        return route_orthogonal(
            ax, ay, a_side, bx, by, b_side, obstacles, bounds=bounds, stub=stub, lanes=None
        )
    if not candidates:
        candidates.extend(pts for pts in detours if clear(pts, allow_lane=True) and on_sheet(pts))
    if not candidates:
        candidates.extend(
            pts
            for pts in _channel_routes(ax, ay, a_side, bx, by, b_side, obstacles, stub, bounds=bounds)
            if (clear(pts) or clear(pts, allow_lane=True)) and on_sheet(pts)
        )
    if not candidates:
        return naive
    return shown(min(candidates, key=lambda pts: _path_cost_bounded(pts, bounds)))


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
) -> list[Point] | None:
    sx, sy = _stub_end(ax, ay, a_side, stub)
    ex, ey = _stub_end(bx, by, b_side, stub)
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
    j0 = min(j0, sj, ej) - 6
    j1 = max(j1, sj, ej) + 6

    free = {_cell(ax, ay), _cell(bx, by), (si, sj), (ei, ej)}
    for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
        free.add((si + di, sj + dj))
        free.add((ei + di, ej + dj))

    lane_boxes = list(lanes or [])

    w = i1 - i0 + 1
    h = j1 - j0 + 1
    total = w * h
    if total <= 400_000:
        grid = bytearray(total)

        def _rasterize(rect: Rect, mask: int) -> None:
            x0, y0, x1, y1 = rect
            if x1 < x0 or y1 < y0:
                return
            ci0 = max(i0, math.ceil(x0 / GRID) - 1)
            ci1 = min(i1, math.floor(x1 / GRID) + 1)
            while ci0 <= ci1 and ci0 * GRID < x0:
                ci0 += 1
            while ci1 >= ci0 and ci1 * GRID > x1:
                ci1 -= 1
            if ci0 > ci1:
                return
            cj0 = max(j0, math.ceil(y0 / GRID) - 1)
            cj1 = min(j1, math.floor(y1 / GRID) + 1)
            while cj0 <= cj1 and cj0 * GRID < y0:
                cj0 += 1
            while cj1 >= cj0 and cj1 * GRID > y1:
                cj1 -= 1
            if cj0 > cj1:
                return
            span = ci1 - ci0 + 1
            row_off = (cj0 - j0) * w + (ci0 - i0)
            for _j in range(cj0, cj1 + 1):
                for k in range(span):
                    grid[row_off + k] |= mask
                row_off += w

        for r in obstacles:
            _rasterize(r, 1)
        for rect in lane_boxes:
            _rasterize(rect, 2 if (rect[2] - rect[0]) >= (rect[3] - rect[1]) else 4)
        for fi, fj in free:
            if i0 <= fi <= i1 and j0 <= fj <= j1:
                grid[(fj - j0) * w + (fi - i0)] = 0

        sidx = (sj - j0) * w + (si - i0)
        eidx = (ej - j0) * w + (ei - i0)
        best_arr = [1e18] * total
        came_arr = [-1] * total
        best_arr[sidx] = 0.0
        heap: list[tuple[float, float, int, int, int | None]] = [
            (abs(si - ei) + abs(sj - ej), 0.0, si, sj, None)
        ]
        dirs_mask = ((1, 0, 3), (-1, 0, 3), (0, 1, 5), (0, -1, 5))
        found = False
        while heap:
            _f, g, i, j, pdir = heapq.heappop(heap)
            idx = (j - j0) * w + (i - i0)
            if g > best_arr[idx] + 1e-9:
                continue
            if idx == eidx:
                found = True
                break
            for d, (di, dj, bmask) in enumerate(dirs_mask):
                ni, nj = i + di, j + dj
                if ni < i0 or ni > i1 or nj < j0 or nj > j1:
                    continue
                nidx = idx + di + dj * w
                if grid[nidx] & bmask:
                    continue
                ng = g + 1.0 + (TURN if pdir is not None and pdir != d else 0.0)
                if ng >= best_arr[nidx] - 1e-9:
                    continue
                best_arr[nidx] = ng
                came_arr[nidx] = idx
                heapq.heappush(heap, (ng + abs(ni - ei) + abs(nj - ej), ng, ni, nj, d))

        if not found:
            return None
        cells = [(ei, ej)]
        cur = eidx
        while cur != sidx:
            cur = came_arr[cur]
            cells.append((i0 + cur % w, j0 + cur // w))
        cells.reverse()
        pts = [Point(x=ax, y=ay), Point(x=sx, y=sy)]
        pts.extend(Point(x=ci * GRID, y=cj * GRID) for ci, cj in cells)
        pts.extend((Point(x=ex, y=ey), Point(x=bx, y=by)))
        return _simplify(pts)

    def blocked(i: int, j: int, di: int = 0, dj: int = 0) -> bool:
        if i < i0 or i > i1 or j < j0 or j > j1:
            return True
        # The pin neighbourhood stays open so the run can arrive. A long
        # stretch of someone else's lane does not.
        if (i, j) in free:
            return False
        x, y = _xy(i, j)
        if any(_inside(x, y, r) for r in obstacles):
            return True
        for rect in lane_boxes:
            if not _inside(x, y, rect):
                continue
            horizontal = (rect[2] - rect[0]) >= (rect[3] - rect[1])
            if horizontal and dj == 0 and di != 0:
                return True
            if not horizontal and di == 0 and dj != 0:
                return True
        return False

    def heur(i: int, j: int) -> float:
        return abs(i - ei) + abs(j - ej)

    heap: list[tuple[float, float, int, int, int | None]] = [(heur(si, sj), 0.0, si, sj, None)]
    came: dict[tuple[int, int], tuple[int, int]] = {}
    best = {(si, sj): 0.0}
    dirs = ((1, 0), (-1, 0), (0, 1), (0, -1))
    found = False
    while heap:
        _f, g, i, j, pdir = heapq.heappop(heap)
        if g > best.get((i, j), 1e9) + 1e-9:
            continue
        if (i, j) == (ei, ej):
            found = True
            break
        for d, (di, dj) in enumerate(dirs):
            ni, nj = i + di, j + dj
            if blocked(ni, nj, di, dj):
                continue
            ng = g + 1.0 + (TURN if pdir is not None and pdir != d else 0.0)
            prev = best.get((ni, nj))
            if prev is not None and ng >= prev - 1e-9:
                continue
            best[(ni, nj)] = ng
            came[(ni, nj)] = (i, j)
            heapq.heappush(heap, (ng + heur(ni, nj), ng, ni, nj, d))

    if not found:
        return None
    cells = [(ei, ej)]
    cur = (ei, ej)
    while cur != (si, sj):
        cur = came[cur]
        cells.append(cur)
    cells.reverse()
    pts = [Point(x=ax, y=ay), Point(x=sx, y=sy)]
    pts.extend(Point(x=x, y=y) for x, y in (_xy(i, j) for i, j in cells))
    pts.extend((Point(x=ex, y=ey), Point(x=bx, y=by)))
    return _simplify(pts)
