"""Common-potential supply and return rail trunks derived from existing sheet nets.

On PLC/controller schematics and hand-drawn I/O sheets whose wires connect
point-to-point on common-potential nets (such as ``24V`` / ``0V``), loads
(coils, pilot lights, solenoids, drive commons) should return straight right or
down-and-right onto a dedicated right-side return rail (0V bus) with clean
T-junctions rather than wrapping back left around devices or across the sheet
bottom to reach the source minus pin.

All rails and routes are derived strictly from existing wires and nets: no new
wires, wire IDs, wire numbers, nets, or connections are invented, and every
routed wire still starts and ends on its exact device pins.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from panelcad.core.geometry import Point, Side
from panelcad.core.layout import (
    is_generated_io_sheet,
    is_io_sheet,
    is_layout_sheet,
    is_network_sheet,
)
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.core.pin_geometry import parse_pin_ref
from panelcad.core.route import (
    GRID,
    Rect,
    _clean_ortho_points,
    _ensure_stub_vertices,
    _on_page,
    _pin_exit_ok,
    _segment_hits_rect,
    path_hits_obstacles,
)
from panelcad.library.catalog import Catalog
from panelcad.render.titleblock import working_rect

_RETURN_NETS = frozenset(
    {"0V", "0VDC", "COM", "COMMON", "GND", "M", "DCM", "L-", "DC-", "24V-", "N", "L2"}
)
_SUPPLY_NETS = frozenset(
    {"24V", "+24V", "24VDC", "L+", "DC+", "120VAC", "24VAC", "L1"}
)
_RETURN_PIN_IDS = frozenset({"minus", "m", "com", "0v", "gnd", "n", "dcm"})
_SUPPLY_PIN_IDS = frozenset({"plus", "lplus", "l+", "24v", "l"})

SUPPLY_RAIL_COLOR = "#c0392b"
RETURN_RAIL_COLOR = "#2c3e50"
RAIL_STROKE_WIDTH = 0.75
RAIL_LABEL_SIZE = 2.4


@dataclass(frozen=True)
class NetRailTrunk:
    """One painted vertical common-potential rail derived from existing nets."""

    role: Literal["supply", "return"]
    net_label: str
    x: float
    y_top: float
    y_bot: float
    header_y: float
    color: str
    landings: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class NetRailPlan:
    """Planned vertical common-potential rails and obstacle-safe wire routes."""

    supply: NetRailTrunk | None
    ret: NetRailTrunk | None
    routes: dict[str, list[Point]]
    draw_rails: bool


EMPTY_RAIL_PLAN = NetRailPlan(supply=None, ret=None, routes={}, draw_rails=False)


def _snap_grid(val: float, step: float = GRID) -> float:
    return round(val / step) * step


def _snap_up(val: float, step: float = GRID) -> float:
    return math.ceil((val - 1e-9) / step) * step


def _snap_down(val: float, step: float = GRID) -> float:
    return math.floor((val + 1e-9) / step) * step


def _is_power_source(device: Device) -> bool:
    cat = (device.category or "").lower()
    return cat.startswith("power.supply") or cat.startswith("power.transformer")


def _is_controller_anchor(device: Device) -> bool:
    from panelcad.render.io_ladder import is_io_module

    cat = (device.category or "").lower()
    if cat.startswith("control.plc"):
        return True
    return is_io_module(device)


def _seg_clear(x0: float, y0: float, x1: float, y1: float, obstacles: list[Rect]) -> bool:
    if abs(x0 - x1) < 1e-6 and abs(y0 - y1) < 1e-6:
        return True
    return not any(_segment_hits_rect(x0, y0, x1, y1, obs) for obs in obstacles)


def _path_ok(
    pts: list[Point],
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    obstacles: list[Rect],
    bounds: Rect,
) -> list[Point] | None:
    if len(pts) < 2:
        return None
    clean = _clean_ortho_points(pts)
    if len(clean) < 2:
        return None
    if abs(clean[0].x - ax) > 1e-3 or abs(clean[0].y - ay) > 1e-3:
        return None
    if abs(clean[-1].x - bx) > 1e-3 or abs(clean[-1].y - by) > 1e-3:
        return None
    for a, b in zip(clean, clean[1:]):
        if abs(a.x - b.x) > 1e-3 and abs(a.y - b.y) > 1e-3:
            return None
    if not _pin_exit_ok(clean, a_side, b_side):
        return None
    if not _on_page(clean, bounds):
        return None
    cand = _ensure_stub_vertices(clean, a_side, b_side, obstacles)
    if path_hits_obstacles(cand, obstacles, skip_ends=True):
        return None
    return cand


def _dedupe_landings(points: list[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    out: list[tuple[float, float]] = []
    for x, y in points:
        if any(abs(x - ox) <= 0.4 and abs(y - oy) <= 0.4 for ox, oy in out):
            continue
        out.append((round(x, 3), round(y, 3)))
    return tuple(out)


def _wire_net_key(wire: Wire) -> tuple[str, str]:
    raw = str(wire.net or wire.number or "").strip()
    return raw.upper(), raw


def _is_manual_ortho(
    sheet: Sheet, catalog: Catalog, wire: Wire, project: Project | None
) -> bool:
    if not wire.points:
        return False
    from panelcad.render.wiring import _orthogonal, wire_ends

    try:
        ax, ay, _as, bx, by, _bs = wire_ends(sheet, catalog, wire, project)
    except (KeyError, ValueError):
        return False
    return _orthogonal([Point(x=ax, y=ay), *list(wire.points), Point(x=bx, y=by)])


@dataclass
class _WireInfo:
    wire: Wire
    net_key: str
    net_label: str
    a_cid: str
    a_pid: str
    ax: float
    ay: float
    a_side: Side
    b_cid: str
    b_pid: str
    bx: float
    by: float
    b_side: Side


def _choose_clear_vertical(
    candidates: list[float],
    y0: float,
    y1: float,
    obstacles: list[Rect],
    x_min: float,
    x_max: float,
) -> float | None:
    lo, hi = (y0, y1) if y0 <= y1 else (y1, y0)
    seen: set[int] = set()
    for x in candidates:
        rx = round(x, 3)
        key = int(round(rx * 100))
        if key in seen:
            continue
        seen.add(key)
        if rx < x_min or rx > x_max:
            continue
        if _seg_clear(rx, lo, rx, hi, obstacles):
            return rx
    return None


def _choose_clear_horizontal(
    candidates: list[float],
    x0: float,
    x1: float,
    obstacles: list[Rect],
    y_min: float,
    y_max: float,
) -> float | None:
    lo, hi = (x0, x1) if x0 <= x1 else (x1, x0)
    seen: set[int] = set()
    for y in candidates:
        ry = round(y, 3)
        key = int(round(ry * 100))
        if key in seen:
            continue
        seen.add(key)
        if ry < y_min or ry > y_max:
            continue
        if _seg_clear(lo, ry, hi, ry, obstacles):
            return ry
    return None


def plan_net_rails(
    sheet: Sheet,
    catalog: Catalog,
    project: Project | None = None,
) -> NetRailPlan:
    """Compute common-potential left supply / right return rail plan from existing nets."""

    from panelcad.core.ladder import (
        endpoint_is_rail,
        is_iec_column_sheet,
        is_ladder_sheet,
    )
    from panelcad.core.signal_layout import is_signal_flow_sheet
    from panelcad.render.wiring import component_obstacle, sheet_obstacles, wire_ends

    if (
        sheet.kind not in ("schematic", "io")
        or is_layout_sheet(sheet)
        or is_network_sheet(sheet)
        or is_generated_io_sheet(sheet)
        or is_ladder_sheet(sheet, project)
        or is_iec_column_sheet(sheet, project)
    ):
        return EMPTY_RAIL_PLAN
    if len(sheet.components) < 2 or not sheet.wires:
        return EMPTY_RAIL_PLAN

    # Sheets with explicit bare rail endpoints keep standard rail routing.
    for wire in sheet.wires:
        if (
            "." not in str(wire.frm)
            or "." not in str(wire.to)
            or endpoint_is_rail(sheet, wire.frm, project)
            or endpoint_is_rail(sheet, wire.to, project)
        ):
            return EMPTY_RAIL_PLAN

    hand_io = is_io_sheet(sheet) and not is_generated_io_sheet(sheet)
    if not hand_io and not is_signal_flow_sheet(sheet, catalog):
        return EMPTY_RAIL_PLAN

    comp_by_id: dict[str, Component] = {}
    dev_by_id: dict[str, Device] = {}
    comp_boxes: dict[str, Rect] = {}
    for comp in sheet.components:
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        comp_by_id[comp.id] = comp
        dev_by_id[comp.id] = dev
        comp_boxes[comp.id] = component_obstacle(sheet, catalog, comp, pad=0.0)

    anchor_ids = {cid for cid, dev in dev_by_id.items() if _is_controller_anchor(dev)}
    psu_ids = {cid for cid, dev in dev_by_id.items() if _is_power_source(dev)}
    if not anchor_ids:
        return EMPTY_RAIL_PLAN

    infos: list[_WireInfo] = []
    wired_ids: set[str] = set()
    for wire in sheet.wires:
        if _is_manual_ortho(sheet, catalog, wire, project):
            continue
        try:
            a_cid, a_pid = parse_pin_ref(wire.frm)
            b_cid, b_pid = parse_pin_ref(wire.to)
            if a_cid not in comp_by_id or b_cid not in comp_by_id or a_cid == b_cid:
                continue
            ax, ay, a_side, bx, by, b_side = wire_ends(sheet, catalog, wire, project)
        except (KeyError, ValueError):
            continue
        wired_ids.add(a_cid)
        wired_ids.add(b_cid)
        nkey, nlabel = _wire_net_key(wire)
        infos.append(
            _WireInfo(
                wire=wire,
                net_key=nkey,
                net_label=nlabel,
                a_cid=a_cid,
                a_pid=a_pid,
                ax=ax,
                ay=ay,
                a_side=a_side,
                b_cid=b_cid,
                b_pid=b_pid,
                bx=bx,
                by=by,
                b_side=b_side,
            )
        )

    if not infos:
        return EMPTY_RAIL_PLAN

    def _source_rank(cid: str, pid: str, role: Literal["supply", "return"]) -> int:
        pl = pid.lower()
        if role == "return":
            if cid in psu_ids and pl in _RETURN_PIN_IDS:
                return 0
            if cid in anchor_ids and pl in _RETURN_PIN_IDS:
                return 1
            return 99
        if cid in psu_ids and pl in _SUPPLY_PIN_IDS:
            return 0
        if cid in anchor_ids and pl in _SUPPLY_PIN_IDS:
            return 1
        return 99

    # Identify return net and its source pin + non-source return wires.
    ret_candidates: dict[str, list[_WireInfo]] = {}
    sup_candidates: dict[str, list[_WireInfo]] = {}
    for info in infos:
        if info.net_key in _RETURN_NETS or (
            info.net_key not in _SUPPLY_NETS
            and (
                _source_rank(info.a_cid, info.a_pid, "return") < 99
                or _source_rank(info.b_cid, info.b_pid, "return") < 99
            )
        ):
            if info.net_key not in _SUPPLY_NETS:
                ret_candidates.setdefault(info.net_key or "0V", []).append(info)
        if info.net_key in _SUPPLY_NETS or (
            info.net_key not in _RETURN_NETS
            and (
                _source_rank(info.a_cid, info.a_pid, "supply") < 99
                or _source_rank(info.b_cid, info.b_pid, "supply") < 99
            )
        ):
            if info.net_key not in _RETURN_NETS:
                sup_candidates.setdefault(info.net_key or "24V", []).append(info)

    ret_key: str | None = None
    ret_wires: list[_WireInfo] = []
    ret_src: tuple[str, str, float, float, Side] | None = None
    best_ret_score = (-1, 99)
    for nkey, wlist in sorted(ret_candidates.items()):
        # Find best return source pin across wires in this net.
        src_best: tuple[int, str, str, float, float, Side] | None = None
        for info in wlist:
            for cid, pid, x, y, side in (
                (info.a_cid, info.a_pid, info.ax, info.ay, info.a_side),
                (info.b_cid, info.b_pid, info.bx, info.by, info.b_side),
            ):
                rk = _source_rank(cid, pid, "return")
                if rk < 99 and (src_best is None or rk < src_best[0]):
                    src_best = (rk, cid, pid, x, y, side)
        if src_best is None:
            continue
        score = (len(wlist), -src_best[0])
        if score > best_ret_score:
            best_ret_score = score
            ret_key = nkey
            ret_wires = wlist
            ret_src = src_best[1:]

    if ret_src is None or not ret_wires:
        return EMPTY_RAIL_PLAN

    ret_src_cid, ret_src_pid, rsx, rsy, rs_side = ret_src
    ret_label = next((w.net_label for w in ret_wires if w.net_label), ret_key or "0V")

    # Classify each return wire endpoint as (source, other).
    ret_entries: list[tuple[_WireInfo, bool, str, str, float, float, Side]] = []
    for info in ret_wires:
        if info.a_cid == ret_src_cid and info.a_pid == ret_src_pid:
            ret_entries.append((info, True, info.b_cid, info.b_pid, info.bx, info.by, info.b_side))
        elif info.b_cid == ret_src_cid and info.b_pid == ret_src_pid:
            ret_entries.append((info, False, info.a_cid, info.a_pid, info.ax, info.ay, info.a_side))

    if not ret_entries:
        return EMPTY_RAIL_PLAN

    # Activate only when at least one non-source return pin belongs to a downstream load
    # (on schematic, to the right of the return source / anchor).
    right_loads = [
        e
        for e in ret_entries
        if e[2] not in anchor_ids
        and e[2] not in psu_ids
        and (hand_io or e[4] > rsx + 35.0)
    ]
    if not right_loads:
        return EMPTY_RAIL_PLAN

    # Identify supply net & source pin (if present).
    sup_key: str | None = None
    sup_wires: list[_WireInfo] = []
    sup_src: tuple[str, str, float, float, Side] | None = None
    for nkey, wlist in sorted(sup_candidates.items()):
        if nkey == ret_key:
            continue
        src_best = None
        for info in wlist:
            for cid, pid, x, y, side in (
                (info.a_cid, info.a_pid, info.ax, info.ay, info.a_side),
                (info.b_cid, info.b_pid, info.bx, info.by, info.b_side),
            ):
                rk = _source_rank(cid, pid, "supply")
                if rk < 99 and (src_best is None or rk < src_best[0]):
                    src_best = (rk, cid, pid, x, y, side)
        if src_best is not None:
            sup_key = nkey
            sup_wires = wlist
            sup_src = src_best[1:]
            break

    sup_entries: list[tuple[_WireInfo, bool, str, str, float, float, Side]] = []
    sup_label = ""
    if sup_src is not None and sup_wires:
        sup_src_cid, sup_src_pid, ssx, ssy, ss_side = sup_src
        sup_label = next((w.net_label for w in sup_wires if w.net_label), sup_key or "24V")
        for info in sup_wires:
            if info.a_cid == sup_src_cid and info.a_pid == sup_src_pid:
                sup_entries.append((info, True, info.b_cid, info.b_pid, info.bx, info.by, info.b_side))
            elif info.b_cid == sup_src_cid and info.b_pid == sup_src_pid:
                sup_entries.append((info, False, info.a_cid, info.a_pid, info.ax, info.ay, info.a_side))

    wx, wy, ww, wh = working_rect(sheet)
    bounds: Rect = (wx + 1.0, wy + 4.0, wx + ww - 1.0, wy + wh - 2.0)
    obstacles = sheet_obstacles(sheet, catalog, skip=set())
    x_min_page = wx + 3.0
    x_max_page = wx + ww - 3.0
    y_min_page = wy + 5.0
    y_max_page = bounds[3] - 2.0

    # Determine whether this schematic is in clean top-band supply geometry
    # (PSU strictly above downstream load pins).
    min_right_load_y = min(e[5] for e in right_loads)
    top_band_psu = (not hand_io) and (ret_src_cid in psu_ids) and (rsy < min_right_load_y - 10.0)

    # Check if an anchor has BOTH a wired supply pin above a wired return pin on its left face
    # (e.g. sample_catalog: A1.Lplus above A1.M).
    anchor_stacked_pwr = False
    if top_band_psu and sup_entries:
        for _wi, _sf, r_cid, _r_pid, _rx, r_y, r_side in ret_entries:
            if r_cid in anchor_ids and r_side == "left":
                for _swi, _ssf, s_cid, _s_pid, _sx, s_y, s_side in sup_entries:
                    if s_cid == r_cid and s_side == "left" and s_y < r_y - 1.0:
                        anchor_stacked_pwr = True

    # ------------------------------------------------------------------
    # 1. Choose Right Vertical Return Rail X and Top Return Header Y
    # ------------------------------------------------------------------
    wired_boxes = [comp_boxes[cid] for cid in wired_ids if cid in comp_boxes]
    max_wired_right = max((b[2] for b in wired_boxes), default=rsx + 40.0)
    max_load_right = max((comp_boxes[e[2]][2] for e in right_loads if e[2] in comp_boxes), default=max_wired_right)
    max_load_bot = max((comp_boxes[e[2]][3] for e in right_loads if e[2] in comp_boxes), default=rsy + 40.0)

    if hand_io:
        from panelcad.render.io_ladder import io_bus_xs

        io_sup_x, io_zero_x = io_bus_xs()
        ret_x_cands = [io_zero_x]
        for step in range(1, 10):
            ret_x_cands.append(_snap_grid(io_zero_x + step * GRID))
            ret_x_cands.append(_snap_grid(io_zero_x - step * GRID))
        y_top_cands = [
            _snap_down(rsy - 7.5),
            _snap_down(rsy - 5.0),
            _snap_down(rsy - 10.0),
            _snap_down(rsy - 12.5),
            _snap_down(rsy - 15.0),
        ]
    else:
        # Seat the right return rail crisply 5–7 mm right of the rightmost wired load
        # (matching NEMA/IEC ladder outputs close to the return rail, on the 2.5 mm grid).
        base_ret = min(_snap_down(x_max_page - 7.5), _snap_up(max_wired_right + 5.0))
        ret_x_cands = [base_ret]
        for delta in (2.5, 5.0, 7.5, 10.0, 15.0, 20.0):
            cand = _snap_grid(base_ret + delta)
            if cand >= max_load_right + 5.0:
                ret_x_cands.append(cand)
        for delta in (5.0, 7.5, 10.0, 12.5):
            cand = _snap_up(max_load_right + delta)
            ret_x_cands.append(cand)
        ret_x_cands.append(_snap_down(x_max_page - 7.5))

        # Straight out of the source pin first, then a gap between symbols
        # (the load's own rung). A channel above every symbol is only the last
        # resort — that path reads as a wire over the top of the sheet.
        y_top_cands = []
        if rs_side == "right":
            y_top_cands.append(rsy)
        min_all_top = min((b[1] for b in wired_boxes), default=wy + 20.0)
        gap_ys: list[float] = []
        for box in wired_boxes:
            for pad in (4.5, 7.5, 5.0, 10.0, 12.5):
                below = _snap_up(box[3] + pad)
                above = _snap_down(box[1] - pad)
                # Keep the rung at or below the highest symbol, not in the margin.
                if y_min_page <= below <= y_max_page and below >= min_all_top - 0.5:
                    gap_ys.append(below)
                if y_min_page <= above <= y_max_page and above >= min_all_top - 0.5:
                    gap_ys.append(above)
        # Prefer a rung above the source pin that still sits in the symbol band
        # (the exit leaves upward, with no stub hairpin) before a rung below it.
        # Both stay at or below the highest symbol; the margin above the sheet
        # is only the fallback after these.
        gap_ys.sort(key=lambda y: (0 if y <= rsy + 0.5 else 1, abs(y - rsy), y))
        y_top_cands.extend(gap_ys)
        for off in (7.5, 10.0, 5.0, 12.5, 15.0):
            y_top_cands.append(_snap_down(min_all_top - off))
        for yv in (20.0, 22.5, 17.5):
            y_top_cands.append(yv)

    # Pick first (ret_x, y_ret_top) pair where top horizontal and right vertical rail are obstacle-free.
    ret_x: float | None = None
    y_ret_top: float | None = None
    ret_src_stub_x: float | None = None

    for ry_cand in y_top_cands:
        if ry_cand < y_min_page or ry_cand > y_max_page:
            continue
        # Check exit from return source pin to y_ret_top.
        if rs_side == "top":
            if ry_cand >= rsy - 2.0:
                continue
            if not _seg_clear(rsx, rsy - 1.0, rsx, ry_cand, obstacles):
                continue
            h_start_x = rsx
            stub_x = None
        elif rs_side == "right":
            if abs(ry_cand - rsy) <= 0.05:
                h_start_x = rsx + 1.0
                stub_x = None
            else:
                sx_cand = _choose_clear_vertical(
                    [_snap_grid(rsx + d) for d in (7.5, 5.0, 10.0, 12.5)],
                    rsy,
                    ry_cand,
                    obstacles,
                    x_min_page,
                    x_max_page,
                )
                if sx_cand is None or not _seg_clear(rsx + 1.0, rsy, sx_cand, rsy, obstacles):
                    continue
                h_start_x = sx_cand
                stub_x = sx_cand
        else:
            continue

        for rx_cand in ret_x_cands:
            if rx_cand <= h_start_x + 10.0 or rx_cand > x_max_page:
                continue
            if not _seg_clear(h_start_x, ry_cand, rx_cand, ry_cand, obstacles):
                continue
            # Check vertical rail from y_ret_top down to at least the lowest right-load pin.
            check_bot = max(e[5] for e in right_loads)
            if not _seg_clear(rx_cand, ry_cand, rx_cand, check_bot, obstacles):
                continue
            ret_x = rx_cand
            y_ret_top = ry_cand
            ret_src_stub_x = stub_x
            break
        if ret_x is not None:
            break

    if ret_x is None or y_ret_top is None:
        return EMPTY_RAIL_PLAN

    # ------------------------------------------------------------------
    # 2. Plan Left Supply Rail X (if active)
    # ------------------------------------------------------------------
    routes: dict[str, list[Point]] = {}
    sup_landings: list[tuple[float, float]] = []
    sup_drop_xs: list[float] = []
    sup_trunk: NetRailTrunk | None = None
    hot_x: float | None = None
    y_hot_top: float | None = None

    if sup_src is not None and sup_entries:
        sup_src_cid, _sup_src_pid, ssx, ssy, ss_side = sup_src
        if hand_io:
            from panelcad.render.io_ladder import io_bus_xs

            io_sup_x, _io_zero_x = io_bus_xs()
            hot_x_cands = [io_sup_x] + [
                _snap_grid(io_sup_x + s * GRID) for s in (1, -1, 2, -2)
            ]
            hy_cands = [y_ret_top, _snap_down(ssy - 7.5), _snap_down(ssy - 5.0), _snap_down(ssy - 10.0)]
            for hy in hy_cands:
                if hy < y_min_page or hy >= ssy - 2.0:
                    continue
                if not _seg_clear(ssx, ssy - 1.0, ssx, hy, obstacles):
                    continue
                for hx in hot_x_cands:
                    if hx < x_min_page or hx >= ssx - 5.0:
                        continue
                    if not _seg_clear(hx, hy, ssx, hy, obstacles):
                        continue
                    max_sy = max(e[5] for e in sup_entries)
                    if not _seg_clear(hx, hy, hx, max_sy, obstacles):
                        continue
                    hot_x = hx
                    y_hot_top = hy
                    break
                if hot_x is not None:
                    break

            if hot_x is not None and y_hot_top is not None:
                sup_landings.append((hot_x, y_hot_top))
                for info, src_is_from, t_cid, _t_pid, tx, ty, t_side in sup_entries:
                    if t_side != "left" or tx <= hot_x + 2.0:
                        continue
                    if not _seg_clear(hot_x, ty, tx - 1.0, ty, obstacles):
                        continue
                    pts_src_to_t = [
                        Point(x=ssx, y=ssy),
                        Point(x=ssx, y=y_hot_top),
                        Point(x=hot_x, y=y_hot_top),
                        Point(x=hot_x, y=ty),
                        Point(x=tx, y=ty),
                    ]
                    pts = pts_src_to_t if src_is_from else list(reversed(pts_src_to_t))
                    ok = _path_ok(
                        pts, info.ax, info.ay, info.a_side, info.bx, info.by, info.b_side, obstacles, bounds
                    )
                    if ok is not None:
                        routes[info.wire.id] = ok
                        sup_landings.append((hot_x, ty))

        elif top_band_psu and ss_side == "right":
            # Left vertical 24V rail right beside the top-band PSU.
            pref_off = 17.5 if anchor_stacked_pwr else 7.5
            hot_x_cands = [_snap_grid(ssx + pref_off)] + [
                _snap_grid(ssx + off) for off in (7.5, 10.0, 12.5, 15.0, 17.5, 5.0)
            ]
            max_ty = max(e[5] for e in sup_entries)
            min_ty = min(ssy, min(e[5] for e in sup_entries))
            for hx in hot_x_cands:
                if hx <= ssx + 2.0 or hx >= min(e[4] for e in sup_entries) - 2.0:
                    continue
                if not _seg_clear(ssx + 1.0, ssy, hx, ssy, obstacles):
                    continue
                if not _seg_clear(hx, min_ty, hx, max_ty, obstacles):
                    continue
                hot_x = hx
                y_hot_top = ssy
                break

            if hot_x is not None and y_hot_top is not None:
                sup_landings.append((hot_x, ssy))
                for info, src_is_from, t_cid, _t_pid, tx, ty, t_side in sup_entries:
                    if t_side != "left" or tx <= hot_x + 2.0:
                        continue
                    # Check if a straight horizontal run at ty would skim through the device-tag
                    # band (within 9 mm above the top edge) of any intermediate symbol.
                    inter_tops = [
                        obox[1]
                        for ocid, obox in comp_boxes.items()
                        if ocid not in (t_cid, sup_src_cid)
                        and obox[2] > hot_x + 1.0
                        and obox[0] < tx - 1.0
                        and 0.0 <= obox[1] - ty < 9.0
                    ]
                    if inter_tops:
                        min_top = min(inter_tops)
                        y_hi_cands = [
                            _snap_down(min_top - d)
                            for d in (22.5, 20.0, 17.5, 15.0, 12.5)
                        ]
                        y_lo_limit = max(y_min_page, y_ret_top + 10.0) if y_ret_top < ty - 20.0 else y_min_page
                        y_hi = _choose_clear_horizontal(
                            y_hi_cands,
                            hot_x,
                            tx - 2.0,
                            obstacles,
                            y_lo_limit,
                            min_top - 10.0,
                        )
                        drop_x = (
                            _choose_clear_vertical(
                                [_snap_down(tx - d) for d in (5.0, 7.5, 10.0)],
                                y_hi,
                                ty,
                                obstacles,
                                hot_x + 5.0,
                                tx - 2.0,
                            )
                            if y_hi is not None
                            else None
                        )
                        if (
                            y_hi is not None
                            and drop_x is not None
                            and _seg_clear(hot_x, y_hi, drop_x, y_hi, obstacles)
                            and _seg_clear(drop_x, y_hi, drop_x, ty, obstacles)
                            and _seg_clear(drop_x, ty, tx - 1.0, ty, obstacles)
                        ):
                            pts_src_to_t = [
                                Point(x=ssx, y=ssy),
                                Point(x=hot_x, y=ssy),
                                Point(x=hot_x, y=y_hi),
                                Point(x=drop_x, y=y_hi),
                                Point(x=drop_x, y=ty),
                                Point(x=tx, y=ty),
                            ]
                            pts = pts_src_to_t if src_is_from else list(reversed(pts_src_to_t))
                            ok = _path_ok(
                                pts,
                                info.ax,
                                info.ay,
                                info.a_side,
                                info.bx,
                                info.by,
                                info.b_side,
                                obstacles,
                                bounds,
                            )
                            if ok is not None:
                                routes[info.wire.id] = ok
                                sup_landings.append((hot_x, y_hi))
                                sup_drop_xs.append(drop_x)
                                continue
                    if not _seg_clear(hot_x, ty, tx - 1.0, ty, obstacles):
                        continue
                    pts_src_to_t = [
                        Point(x=ssx, y=ssy),
                        Point(x=hot_x, y=ssy),
                        Point(x=hot_x, y=ty),
                        Point(x=tx, y=ty),
                    ]
                    pts = pts_src_to_t if src_is_from else list(reversed(pts_src_to_t))
                    ok = _path_ok(
                        pts, info.ax, info.ay, info.a_side, info.bx, info.by, info.b_side, obstacles, bounds
                    )
                    if ok is not None:
                        routes[info.wire.id] = ok
                        sup_landings.append((hot_x, ty))

    # ------------------------------------------------------------------
    # 3. Route Return Wires onto the Right-Side 0V Rail (and Top 0V Trunk)
    # ------------------------------------------------------------------
    ret_landings: list[tuple[float, float]] = [(ret_x, y_ret_top)]
    # Horizontal return buses going right to ret_x: list of (x_start, y_bus)
    horiz_ret_buses: list[tuple[float, float]] = []
    # Vertical downward return trunks joining a horizontal return bus: list of (trunk_x, y_top, y_bot)
    vert_ret_trunks: list[tuple[float, float, float]] = []

    def _source_tail_from_top_bus(start_x: float) -> list[Point]:
        """Path from (start_x, y_ret_top) back to return source pin (rsx, rsy)."""
        pts: list[Point] = [Point(x=start_x, y=y_ret_top)]
        if rs_side == "top":
            pts.append(Point(x=rsx, y=y_ret_top))
            pts.append(Point(x=rsx, y=rsy))
        else:
            if ret_src_stub_x is not None:
                pts.append(Point(x=ret_src_stub_x, y=y_ret_top))
                pts.append(Point(x=ret_src_stub_x, y=rsy))
            pts.append(Point(x=rsx, y=rsy))
        return pts

    def _finish_return_wire(
        info: _WireInfo,
        src_is_from: bool,
        pts_load_to_src: list[Point],
    ) -> list[Point] | None:
        pts = list(reversed(pts_load_to_src)) if src_is_from else pts_load_to_src
        return _path_ok(
            pts, info.ax, info.ay, info.a_side, info.bx, info.by, info.b_side, obstacles, bounds
        )

    # Order return entries:
    # 1) Right-facing loads first (straight horizontal to right rail -> defines clean collector Ys)
    # 2) Left-facing loads from rightmost to leftmost (each drops down and T-junctions right)
    # 3) Anchor/controller common pins on left face (e.g. A1.M)
    right_facing_loads = [
        e for e in ret_entries if e[2] not in anchor_ids and e[6] == "right"
    ]
    left_facing_loads = sorted(
        (e for e in ret_entries if e[2] not in anchor_ids and e[6] == "left"),
        key=lambda e: (-e[4], e[5]),
    )
    anchor_commons = [e for e in ret_entries if e[2] in anchor_ids]
    other_returns = [
        e
        for e in ret_entries
        if e not in right_facing_loads and e not in left_facing_loads and e not in anchor_commons
    ]

    # Precompute non-return horizontal wire spans so upward risers never cross signal rungs.
    non_ret_h_spans: list[tuple[float, float, float]] = []
    for wi in infos:
        if wi.net_key == ret_key:
            continue
        if abs(wi.ay - wi.by) <= 2.0:
            non_ret_h_spans.append((min(wi.ax, wi.bx), max(wi.ax, wi.bx), (wi.ay + wi.by) * 0.5))

    def _riser_clear_of_signals(rx: float, y_top: float, y_bot: float) -> bool:
        lo, hi = (y_top, y_bot) if y_top <= y_bot else (y_bot, y_top)
        for sx0, sx1, sy in non_ret_h_spans:
            if sx0 - 1.0 <= rx <= sx1 + 1.0 and lo < sy < hi:
                return False
        return True

    # 3a) Right-facing loads: go straight right, rise cleanly into top 0V trunk when
    # blocked right and clear above, or step down below blocker then straight right to ret_x.
    for info, src_is_from, cid, _pid, lx, ly, l_side in right_facing_loads:
        if lx < ret_x - 2.0 and _seg_clear(lx + 1.0, ly, ret_x, ly, obstacles) and _seg_clear(
            ret_x, min(ly, y_ret_top), ret_x, max(ly, y_ret_top), obstacles
        ):
            pts_l2s = [
                Point(x=lx, y=ly),
                Point(x=ret_x, y=ly),
                *_source_tail_from_top_bus(ret_x),
            ]
            ok = _finish_return_wire(info, src_is_from, pts_l2s)
            if ok is not None:
                routes[info.wire.id] = ok
                ret_landings.append((ret_x, ly))
                horiz_ret_buses.append((lx, ly))
                continue
        # If blocked right but clear straight up into the top 0V trunk (and above any signal
        # wires on the same component), rise straight into the top trunk with zero crossings.
        if y_ret_top < ly - 2.0 and lx < ret_x - 2.0:
            up_x = _choose_clear_vertical(
                [_snap_grid(lx + d) for d in (5.0, 7.5, 2.5, 10.0)],
                y_ret_top,
                ly,
                obstacles,
                lx + 2.0,
                ret_x - 2.5,
            )
            if (
                up_x is not None
                and _seg_clear(lx + 1.0, ly, up_x, ly, obstacles)
                and _seg_clear(
                    rsx + 1.0 if (rs_side != "top" and ret_src_stub_x is None) else (rsx if rs_side == "top" else ret_src_stub_x),
                    y_ret_top,
                    up_x,
                    y_ret_top,
                    obstacles,
                )
                and _riser_clear_of_signals(up_x, y_ret_top, ly)
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=up_x, y=ly),
                    *_source_tail_from_top_bus(up_x),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    continue
        # If an obstacle sits right of (lx, ly), step right and drop below blocker to reach ret_x.
        stub_x = _choose_clear_vertical(
            [_snap_grid(lx + d) for d in (5.0, 7.5, 10.0)],
            ly,
            min(y_max_page, max_load_bot + 10.0),
            obstacles,
            x_min_page,
            ret_x - 2.5,
        )
        if stub_x is not None and _seg_clear(lx + 1.0, ly, stub_x, ly, obstacles):
            own_bot = comp_boxes[cid][3] if cid in comp_boxes else ly + 10.0
            y_below = _choose_clear_horizontal(
                [_snap_up(max(own_bot, max_load_bot) + d) for d in (7.5, 10.0, 5.0, 12.5, 15.0)],
                stub_x,
                ret_x,
                obstacles,
                ly + 2.5,
                y_max_page,
            )
            if (
                y_below is not None
                and _seg_clear(stub_x, ly, stub_x, y_below, obstacles)
                and _seg_clear(ret_x, min(y_below, y_ret_top), ret_x, max(y_below, y_ret_top), obstacles)
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=stub_x, y=ly),
                    Point(x=stub_x, y=y_below),
                    Point(x=ret_x, y=y_below),
                    *_source_tail_from_top_bus(ret_x),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    ret_landings.append((ret_x, y_below))
                    horiz_ret_buses.append((stub_x, y_below))
                    vert_ret_trunks.append((stub_x, ly, y_below))

    # 3b) Left-facing loads:
    # - On top-band PSU sheets, a left-facing 0V pin sitting strictly below the left 24V rail
    #   (e.g. an HMI stacked under the PLC whose L+ is the bottommost 24V tap) drops straight
    #   down from G1.minus left of the 24V rail with zero crossings and no bottom wrap.
    # - Otherwise (right of anchor, e.g. K2.A2, mirrored U1.DCM): step left, drop DOWN, and
    #   T-junction right onto ret_x.
    sup_max_y = max((y for _x, y in sup_landings), default=-1e9)
    stacked_sup_by_cid: dict[str, list[float]] = {}
    for _swi, _ssf, s_cid, _s_pid, _sx, s_y, s_side in sup_entries:
        if s_side == "left":
            stacked_sup_by_cid.setdefault(s_cid, []).append(s_y)
    for info, src_is_from, cid, _pid, lx, ly, l_side in left_facing_loads:
        has_own_sup_above = any(sy < ly - 1.0 for sy in stacked_sup_by_cid.get(cid, ()))
        if (
            top_band_psu
            and hot_x is not None
            and rs_side == "right"
            and sup_landings
            and has_own_sup_above
            and ly > sup_max_y + 2.0
            and lx > hot_x + 2.0
        ):
            left_drop_x = _choose_clear_vertical(
                [_snap_grid(rsx + d) for d in (5.0, 7.5, 10.0)],
                rsy,
                ly,
                obstacles,
                rsx + 2.0,
                hot_x - 2.5,
            )
            if (
                left_drop_x is not None
                and _seg_clear(rsx + 1.0, rsy, left_drop_x, rsy, obstacles)
                and _seg_clear(left_drop_x, ly, lx - 1.0, ly, obstacles)
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=left_drop_x, y=ly),
                    Point(x=left_drop_x, y=rsy),
                    Point(x=rsx, y=rsy),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    continue
        own_box = comp_boxes.get(cid)
        own_bot = own_box[3] if own_box is not None else ly + 15.0
        # Pick a clean vertical drop track 5–7.5 mm left of the pin (clear of own body & neighbors).
        # If a same-net vertical return trunk already drops cleanly right beside this pin, tap it
        # directly instead of crossing past it to open a duplicate parallel drop.
        existing_trunks = [
            tx
            for tx, ty0, ty1 in sorted(vert_ret_trunks, key=lambda t: abs(lx - t[0]))
            if lx - 10.5 <= tx <= lx - 2.5 and ty0 <= ly <= ty1
        ]
        drop_cands = existing_trunks + [_snap_down(lx - 7.5), _snap_down(lx - 5.0), _snap_down(lx - 10.0)]
        routed_this = False

        for drop_x in drop_cands:
            if drop_x < x_min_page or drop_x >= lx - 2.0:
                continue
            if not _seg_clear(lx - 1.0, ly, drop_x, ly, obstacles):
                continue

            # Priority 1: drop straight down into an existing horizontal return bus (e.g. H3.X2 -> 0V).
            for bus_x0, bus_y in sorted(horiz_ret_buses, key=lambda b: abs(b[1] - ly)):
                if bus_y <= ly + 2.0 or drop_x < bus_x0 - 0.5 or drop_x >= ret_x - 2.0:
                    continue
                if (
                    _seg_clear(drop_x, ly, drop_x, bus_y, obstacles)
                    and _seg_clear(drop_x, bus_y, ret_x, bus_y, obstacles)
                    and _seg_clear(ret_x, min(bus_y, y_ret_top), ret_x, max(bus_y, y_ret_top), obstacles)
                ):
                    pts_l2s = [
                        Point(x=lx, y=ly),
                        Point(x=drop_x, y=ly),
                        Point(x=drop_x, y=bus_y),
                        Point(x=ret_x, y=bus_y),
                        *_source_tail_from_top_bus(ret_x),
                    ]
                    ok = _finish_return_wire(info, src_is_from, pts_l2s)
                    if ok is not None:
                        routes[info.wire.id] = ok
                        ret_landings.append((ret_x, bus_y))
                        vert_ret_trunks.append((drop_x, ly, bus_y))
                        routed_this = True
                        break
            if routed_this:
                break

            # Priority 2: drop below own body and go straight right to join an existing downward return trunk.
            mid_ys = [_snap_up(own_bot + d) for d in (7.5, 5.0, 10.0, 12.5)]
            for mid_y in mid_ys:
                if mid_y <= ly + 2.0 or mid_y > y_max_page:
                    continue
                if not _seg_clear(drop_x, ly, drop_x, mid_y, obstacles):
                    continue
                for tx, ty0, ty1 in sorted(vert_ret_trunks, key=lambda t: t[0]):
                    if tx <= drop_x + 5.0 or not (ty0 + 2.0 <= mid_y <= ty1 - 2.0):
                        continue
                    if not _seg_clear(drop_x, mid_y, tx, mid_y, obstacles):
                        continue
                    # Follow the trunk down to ty1 and right to ret_x.
                    if (
                        _seg_clear(tx, mid_y, tx, ty1, obstacles)
                        and _seg_clear(tx, ty1, ret_x, ty1, obstacles)
                        and _seg_clear(ret_x, min(ty1, y_ret_top), ret_x, max(ty1, y_ret_top), obstacles)
                    ):
                        pts_l2s = [
                            Point(x=lx, y=ly),
                            Point(x=drop_x, y=ly),
                            Point(x=drop_x, y=mid_y),
                            Point(x=tx, y=mid_y),
                            Point(x=tx, y=ty1),
                            Point(x=ret_x, y=ty1),
                            *_source_tail_from_top_bus(ret_x),
                        ]
                        ok = _finish_return_wire(info, src_is_from, pts_l2s)
                        if ok is not None:
                            routes[info.wire.id] = ok
                            ret_landings.append((ret_x, ty1))
                            vert_ret_trunks.append((drop_x, ly, mid_y))
                            routed_this = True
                            break
                if routed_this:
                    break
            if routed_this:
                break

            # Priority 3: drop below all blocking bodies to the right and run straight right to ret_x.
            block_bot = own_bot
            for ocid, obox in comp_boxes.items():
                if obox[2] > drop_x - 1.0 and obox[0] < ret_x + 1.0 and obox[3] > ly:
                    block_bot = max(block_bot, obox[3])
            y_below = _choose_clear_horizontal(
                [_snap_up(block_bot + d) for d in (7.5, 10.0, 5.0, 12.5, 15.0)],
                drop_x,
                ret_x,
                obstacles,
                ly + 2.5,
                y_max_page,
            )
            if (
                y_below is not None
                and _seg_clear(drop_x, ly, drop_x, y_below, obstacles)
                and _seg_clear(ret_x, min(y_below, y_ret_top), ret_x, max(y_below, y_ret_top), obstacles)
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=drop_x, y=ly),
                    Point(x=drop_x, y=y_below),
                    Point(x=ret_x, y=y_below),
                    *_source_tail_from_top_bus(ret_x),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    ret_landings.append((ret_x, y_below))
                    horiz_ret_buses.append((drop_x, y_below))
                    vert_ret_trunks.append((drop_x, ly, y_below))
                    routed_this = True
                    break

    # 3c) Anchor/controller common pins on left face (e.g. A1.M -> top 0V bus or PSU.minus).
    for info, src_is_from, cid, _pid, lx, ly, l_side in anchor_commons:
        if l_side != "left":
            continue
        if anchor_stacked_pwr and hot_x is not None and rs_side == "right":
            # Route down LEFT of hot_x so 24V (ending at Lplus above M) and 0V never cross at A1!
            drop_x = _choose_clear_vertical(
                [_snap_grid(rsx + d) for d in (7.5, 5.0, 10.0)],
                rsy,
                ly,
                obstacles,
                rsx + 2.0,
                hot_x - 2.5,
            )
            if (
                drop_x is not None
                and _seg_clear(rsx + 1.0, rsy, drop_x, rsy, obstacles)
                and _seg_clear(drop_x, ly, lx - 1.0, ly, obstacles)
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=drop_x, y=ly),
                    Point(x=drop_x, y=rsy),
                    Point(x=rsx, y=rsy),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    continue
        if (top_band_psu or (ret_src_stub_x is not None and ly < rsy)) and y_ret_top < ly - 2.0:
            # Tap straight UP right beside A1 into the top 0V trunk, staying clear of any
            # supply vertical drop lane beside the same face.
            raw_cands = [_snap_down(lx - d) for d in (5.0, 7.5, 10.0, 12.5, 2.5)]
            far_cands = [
                cx for cx in raw_cands if all(abs(cx - sx) >= 4.5 for sx in sup_drop_xs)
            ]
            mid_cands = [
                cx for cx in raw_cands if all(abs(cx - sx) >= 2.4 for sx in sup_drop_xs)
            ]
            drop_x = _choose_clear_vertical(
                [*far_cands, *mid_cands, *raw_cands],
                y_ret_top,
                ly,
                obstacles,
                rsx + 5.0,
                lx - 2.0,
            )
            if (
                drop_x is not None
                and _seg_clear(drop_x, ly, lx - 1.0, ly, obstacles)
                and _seg_clear(
                    rsx + 1.0 if ret_src_stub_x is None else ret_src_stub_x,
                    y_ret_top,
                    drop_x,
                    y_ret_top,
                    obstacles,
                )
            ):
                pts_l2s = [
                    Point(x=lx, y=ly),
                    Point(x=drop_x, y=ly),
                    *_source_tail_from_top_bus(drop_x),
                ]
                ok = _finish_return_wire(info, src_is_from, pts_l2s)
                if ok is not None:
                    routes[info.wire.id] = ok
                    continue

    # Ignore unused other_returns (normal router handles them).
    del other_returns

    # Must have routed at least one right-side load onto the return rail to emit rails.
    if not any(e[0].wire.id in routes for e in right_loads):
        return EMPTY_RAIL_PLAN

    # Compute vertical extents of the painted rails strictly from each rail's own taps
    # so neither rail hangs past its top or bottom landing.
    ret_dedup = _dedupe_landings(ret_landings)
    ret_ys = [y for _x, y in ret_dedup]

    # Ensure rail extents stay clear of symbols and never cross foreign wires past landings.
    ret_wire_ids = {e[0].wire.id for e in ret_entries}
    sup_wire_ids = {e[0].wire.id for e in sup_entries}

    def _clamp_rail_span(
        rx: float,
        top_y: float,
        bot_y: float,
        req_ys: list[float],
        own_wire_ids: set[str],
    ) -> tuple[float, float]:
        req_lo = min(req_ys)
        req_hi = max(req_ys)
        t, b = max(top_y, req_lo), min(bot_y, req_hi)
        for ox0, oy0, ox1, oy1 in obstacles:
            if ox0 <= rx <= ox1:
                if oy1 <= req_lo:
                    t = max(t, oy1 + 2.0)
                elif oy0 >= req_hi:
                    b = min(b, oy0 - 2.0)
        for wid, pts in routes.items():
            if wid in own_wire_ids:
                continue
            for p0, p1 in zip(pts, pts[1:], strict=False):
                if abs(p0.y - p1.y) <= 0.1:
                    x0, x1 = min(p0.x, p1.x), max(p0.x, p1.x)
                    if x0 + 0.1 < rx < x1 - 0.1:
                        wy_seg = p0.y
                        if wy_seg < req_lo - 0.1:
                            t = max(t, req_lo if req_lo - wy_seg <= 15.0 else wy_seg + 5.0)
                        elif wy_seg > req_hi + 0.1:
                            b = min(b, req_hi if wy_seg - req_hi <= 15.0 else wy_seg - 5.0)
        return (min(t, req_lo), max(b, req_hi))

    r_top, r_bot = _clamp_rail_span(ret_x, min(ret_ys), max(ret_ys), ret_ys, ret_wire_ids)
    ret_trunk = NetRailTrunk(
        role="return",
        net_label=ret_label,
        x=ret_x,
        y_top=r_top,
        y_bot=r_bot,
        header_y=y_ret_top,
        color=RETURN_RAIL_COLOR,
        landings=ret_dedup,
    )

    if hot_x is not None and y_hot_top is not None and len(sup_landings) >= 2:
        sup_dedup = _dedupe_landings(sup_landings)
        s_ys = [y for _x, y in sup_dedup]
        s_top, s_bot = _clamp_rail_span(hot_x, min(s_ys), max(s_ys), s_ys, sup_wire_ids)
        sup_trunk = NetRailTrunk(
            role="supply",
            net_label=sup_label or "24V",
            x=hot_x,
            y_top=s_top,
            y_bot=s_bot,
            header_y=y_hot_top,
            color=SUPPLY_RAIL_COLOR,
            landings=sup_dedup,
        )

    # Only draw schematic rails when the layout has clean top-band supply geometry
    # (avoids drawing rail headers across messy uncleaned sheets or random perturbations).
    draw_rails = (not hand_io) and top_band_psu
    return NetRailPlan(
        supply=sup_trunk,
        ret=ret_trunk,
        routes=routes,
        draw_rails=draw_rails,
    )


def rail_trunk_obstacles(
    plan: NetRailPlan,
) -> list[tuple[float, float, float, float]]:
    """Bounding boxes of painted schematic rail bars and headers for label avoidance."""

    from panelcad.core.ink import text_box

    if not plan.draw_rails:
        return []
    boxes: list[tuple[float, float, float, float]] = []
    for trunk in (plan.supply, plan.ret):
        if trunk is None:
            continue
        boxes.append((trunk.x - 0.6, trunk.y_top, trunk.x + 0.6, trunk.y_bot))
        tbox = text_box(
            trunk.x,
            trunk.y_top - 3.0,
            trunk.net_label,
            RAIL_LABEL_SIZE,
            "middle",
        )
        if tbox is not None:
            boxes.append(tbox)
    return boxes


def net_rail_issues(
    sheet: Sheet,
    catalog: Catalog,
    project: Project | None = None,
    *,
    plan: NetRailPlan | None = None,
    marks: dict[str, tuple[float, float, str]] | None = None,
) -> list[str]:
    """Report hanging rail tails and stacked/duplicate rail labels on a schematic or I/O sheet."""

    from panelcad.render.io_ladder import io_bus_spans, io_bus_xs
    from panelcad.render.wire_labels import place_wire_marks
    from panelcad.render.wiring import route_sheet_wires

    issues: list[str] = []
    hand_io = is_io_sheet(sheet) and not is_generated_io_sheet(sheet)
    active_plan = plan if plan is not None else plan_net_rails(sheet, catalog, project)

    # 1. Painted NetRailTrunk tails extending past first/last landing.
    if active_plan.draw_rails or hand_io:
        for trunk in (active_plan.supply, active_plan.ret):
            if trunk is None or not trunk.landings:
                continue
            ys = [y for _x, y in trunk.landings]
            lo, hi = min(ys), max(ys)
            if trunk.y_top < lo - 0.5:
                issues.append(
                    f"{sheet.id}: {trunk.net_label} rail extends {lo - trunk.y_top:.1f} mm above top tap"
                )
            if trunk.y_bot > hi + 0.5:
                issues.append(
                    f"{sheet.id}: {trunk.net_label} rail tail hangs {trunk.y_bot - hi:.1f} mm past last tap"
                )

    routes = route_sheet_wires(sheet, catalog, project=project)

    # 2. Hand-drawn I/O bus spans extending past active taps.
    if hand_io:
        supply_x, zero_x = io_bus_xs()
        (sup_top, sup_bot), (ret_top, ret_bot) = io_bus_spans(
            sheet, catalog, project=project, routes=routes, net_rail_plan=active_plan
        )
        for label, bx, y0, y1 in (("24V", supply_x, sup_top, sup_bot), ("0V", zero_x, ret_top, ret_bot)):
            tap_ys = [
                p.y
                for pts in routes.values()
                for p in pts
                if abs(p.x - bx) <= 0.45
            ]
            if len(tap_ys) >= 2:
                lo, hi = min(tap_ys), max(tap_ys)
                if y0 < lo - 0.5:
                    issues.append(
                        f"{sheet.id}: {label} I/O bus extends {lo - y0:.1f} mm above top tap"
                    )
                if y1 > hi + 0.5:
                    issues.append(
                        f"{sheet.id}: {label} I/O bus tail hangs {y1 - hi:.1f} mm past last tap"
                    )

    # 3. Duplicate rail header labels & stacked identical rail-net wire labels.
    wire_marks = (
        marks
        if marks is not None
        else place_wire_marks(sheet, catalog, routes, ladder=False, project=project)
    )
    painted_labels: set[str] = set()
    if active_plan.draw_rails:
        for trunk in (active_plan.supply, active_plan.ret):
            if trunk is not None and trunk.net_label:
                painted_labels.add(trunk.net_label.strip().upper())
    elif hand_io:
        painted_labels.update({"24V", "0V"})

    rail_label_seats: dict[str, list[tuple[str, float, float]]] = {}
    for wire in sheet.wires:
        at = wire_marks.get(wire.id)
        if at is None:
            continue
        tok = str(wire.drawn_mark(ladder=False) or "").strip().upper()
        if not tok:
            continue
        if tok in painted_labels and wire.id in active_plan.routes:
            issues.append(
                f"{sheet.id}: wire {wire.id} repeats painted rail label '{tok}'"
            )
        if tok in _RETURN_NETS or tok in _SUPPLY_NETS:
            rail_label_seats.setdefault(tok, []).append((wire.id, at[0], at[1]))

    for tok, seats in rail_label_seats.items():
        for i, (wid_a, ax, ay) in enumerate(seats):
            for wid_b, bx, by in seats[i + 1 :]:
                if math.hypot(ax - bx, ay - by) < 15.0:
                    issues.append(
                        f"{sheet.id}: stacked duplicate rail label '{tok}' on {wid_a} and {wid_b}"
                    )

    return issues
