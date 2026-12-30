"""Sheet-aware wire endpoints and obstacle-avoiding routes."""

from __future__ import annotations

from dataclasses import dataclass

from panelcad.core.geometry import Point, Side
from panelcad.core.layout import is_generated_io_sheet, is_io_sheet, is_layout_sheet, is_network_sheet
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.core.route import (
    GRID,
    LANE_GAP,
    STUB,
    Rect,
    _clean_ortho_points,
    _copy_pts,
    _count_crossings,
    _ensure_stub_vertices,
    _hits_foreign_pins,
    _in_y_corridor,
    _on_page,
    _open_stub,
    _path_cost,
    _pin_exit_ok,
    _seg_kind,
    _segment_hits_rect,
    _snap_clear_z_midpoint,
    _snap_outward,
    _strip_interior_collinear,
    component_aabb,
    present_route,
    expand_rect,
    path_as_obstacles,
    path_hits_obstacles,
    needs_separation,
    pull_path,
    route_orthogonal,
    runs_along_lanes,
    shared_lane_length,
    touches_foreign,
)
from panelcad.library.catalog import Catalog
from panelcad.memory import CountLRU, sheet_cache_limit
from panelcad.render.sheet import parse_pin_ref, pin_side_world, pin_world, resolve_pin
from panelcad.render.titleblock import title_block_rect, working_rect
from panelcad.render.wire_labels import boxes_overlap


def _symbol_size(sheet: Sheet, catalog: Catalog, comp: Component, device: Device) -> tuple[float, float]:
    """Unscaled local symbol size (then multiplied by visual_scale)."""
    if comp.properties.get("ladder_card"):
        return (
            float(comp.properties.get("card_w") or device.schematic_width),
            float(comp.properties.get("card_h") or device.schematic_height),
        )
    if is_layout_sheet(sheet):
        return (max(8.0, device.panel.width_mm), max(8.0, device.panel.height_mm))
    if is_io_sheet(sheet) and not is_generated_io_sheet(sheet):
        from panelcad.render.io_ladder import io_card_size, is_io_module

        if is_io_module(device):
            return io_card_size(device, None)
    if (device.category or "").lower().startswith("connection.notes"):
        from panelcad.render.painter import notes_box

        return notes_box(comp, 1.0)
    if is_network_sheet(sheet):
        from panelcad.library.ports import effective_ports
        from panelcad.render.network import node_size

        return node_size(len(effective_ports(device, comp)))
    return (device.schematic_width, device.schematic_height)


def _supply_interiors(sheet: Sheet, catalog: Catalog) -> list[Rect]:
    """Supply and transformer bodies a straight rung must not cross.

    Phase lanes and contact-to-contact rungs stay on the ladder route. A
    supply drop that would run through the PSU is sent around the body.
    """

    boxes: list[Rect] = []
    for comp in sheet.components:
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        if not _is_supply_category(device.category):
            continue
        boxes.append(_interior_box(component_obstacle(sheet, catalog, comp, pad=0.0)))
    return boxes


def _terminal_end(sheet: Sheet, catalog: Catalog, refs: set[str]) -> bool:
    """A terminal jumper has to stay straight. A jog is a loop around the row."""

    return _any_category(sheet, catalog, refs, ("terminal",))


def _power_lane(sheet: Sheet, catalog: Catalog, refs: set[str]) -> bool:
    """Phase and starter buses stay on their own straight lane."""

    return _any_category(sheet, catalog, refs, ("load.motor", "protection.overload", "switching.contactor", "connection.offpage"))


def _any_category(sheet: Sheet, catalog: Catalog, refs: set[str], prefixes: tuple[str, ...]) -> bool:
    for comp in sheet.components:
        if comp.id not in refs:
            continue
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        cat = (device.category or "").lower()
        if any(cat.startswith(prefix) or prefix in cat for prefix in prefixes):
            return True
    return False


def _is_supply_category(category: str) -> bool:
    """Power supply and control transformer, by library category, not by id text."""

    cat = str(category or "").lower()
    return cat.startswith("power.supply") or cat.startswith("power.transformer")


def _interior_box(rect: Rect, inset: float = 1.4) -> Rect:
    """Shrink a symbol so a wire on the pin edge is not 'through' the body."""

    x0, y0, x1, y1 = rect
    if x1 - x0 <= inset * 2.2 or y1 - y0 <= inset * 2.2:
        return rect
    return (x0 + inset, y0 + inset, x1 - inset, y1 - inset)


def component_obstacle(sheet: Sheet, catalog: Catalog, comp: Component, *, pad: float = 0.8) -> Rect:
    device = catalog.get(comp.library_id)
    w, h = _symbol_size(sheet, catalog, comp, device)
    s = comp.visual_scale()
    rot = 0 if is_layout_sheet(sheet) else comp.rotation
    box = component_aabb(comp.x, comp.y, w * s, h * s, rot, comp.mirror)
    return expand_rect(box, pad)


def sheet_obstacles(
    sheet: Sheet, catalog: Catalog, skip: set[str] | None = None, *, pad: float | None = None
) -> list[Rect]:
    ignore = skip or set()
    rects: list[Rect] = []
    for comp in sheet.components:
        if comp.id in ignore:
            continue
        device = catalog.get(comp.library_id)
        if (device.category or "").lower().startswith("connection.notes"):
            continue
        rects.append(
            component_obstacle(sheet, catalog, comp)
            if pad is None
            else component_obstacle(sheet, catalog, comp, pad=pad)
        )
    tx, ty, tw, th = title_block_rect(sheet)
    rects.append((tx, ty, tx + tw, ty + th))
    return rects


def _side_from_port(sheet: Sheet, catalog: Catalog, ref: str) -> Side | None:
    cid, pid = parse_pin_ref(ref)
    comp = sheet.component(cid)
    device = catalog.get(comp.library_id)
    if is_network_sheet(sheet):
        from panelcad.library.ports import effective_ports

        for p in effective_ports(device, comp):
            if p.id == pid:
                return p.side  # type: ignore[return-value]
    if is_io_sheet(sheet) and not is_generated_io_sheet(sheet):
        from panelcad.render.io_ladder import io_pin_layout, is_io_module

        if is_io_module(device):
            from panelcad.render.io_ladder import CARD_W

            laid = io_pin_layout(device)
            lx, ly = laid.get(pid, (0.0, 0.0))
            if ly < 1.0:
                return "top"
            if lx < 1.0:
                return "left"
            if lx >= CARD_W - 1.0:
                return "right"
            return "bottom"
        try:
            return pin_side_world(comp, resolve_pin(device, comp, pid))  # type: ignore[return-value]
        except KeyError:
            return None
    try:
        return pin_side_world(comp, resolve_pin(device, comp, pid))  # type: ignore[return-value]
    except KeyError:
        return None


def _rail_end(
    sheet: Sheet,
    ref: str,
    along: float,
    hot: str,
    ret: str,
    stored,
    *,
    iec: bool,
    project: Project | None = None,
) -> tuple[float, float, Side]:
    """Rail landing. A stored click overrides the free axis (Y on a ladder, X on IEC)."""

    from panelcad.core.ladder import iec_rail_point, rail_geometry, rail_point

    geom = rail_geometry(sheet, project) if stored is not None else None
    if iec:
        x, y, side = iec_rail_point(sheet, ref, along, hot, ret)
        if stored is not None:
            x = float(stored.x)
            if geom is not None and geom.kind == "iec":
                x = min(max(x, geom.left), geom.right)
        return x, y, side
    x, y, side = rail_point(sheet, ref, along, hot, ret)
    hand_io = is_io_sheet(sheet) and not is_generated_io_sheet(sheet)
    if hand_io:
        # A packed I/O sheet paints its own supply and 0V buses, not the ladder
        # rails at the border. Land on the bus that is drawn.
        from panelcad.render.io_ladder import io_bus_xs

        supply_x, zero_x = io_bus_xs()
        x = supply_x if side == "right" else zero_x
    if stored is not None:
        y = float(stored.y)
        if geom is not None and geom.kind == "ladder" and not hand_io:
            y = min(max(y, geom.top), geom.bottom)
    return x, y, side


def wire_ends(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    project: Project | None = None,
) -> tuple[float, float, Side, float, float, Side]:
    from panelcad.core.ladder import endpoint_is_rail, is_iec_column_sheet, rail_names

    hot, ret = rail_names(sheet, project)
    a_rail = endpoint_is_rail(sheet, wire.frm, project)
    b_rail = endpoint_is_rail(sheet, wire.to, project)
    if (a_rail or b_rail) and is_iec_column_sheet(sheet, project):
        if a_rail and b_rail:
            ax, ay, a_side = _rail_end(sheet, wire.frm, 40.0, hot, ret, wire.from_at, iec=True, project=project)
            bx, by, b_side = _rail_end(sheet, wire.to, 80.0, hot, ret, wire.to_at, iec=True, project=project)
            return ax, ay, a_side, bx, by, b_side
        device_ref = wire.to if a_rail else wire.frm
        cid, pid = parse_pin_ref(device_ref)
        comp = sheet.component(cid)
        dev = catalog.get(comp.library_id)
        px, py = pin_world(comp, resolve_pin(dev, comp, pid))
        side = _side_from_port(sheet, catalog, device_ref) or "top"
        rail_x = px
        if wire.points:
            # A stored riser lands the rail on its own X so plus and minus
            # are not the same vertical (that shorted L+ to 0V).
            rail_x = wire.points[0].x if a_rail else wire.points[-1].x
        if a_rail:
            ax, ay, a_side = _rail_end(sheet, wire.frm, rail_x, hot, ret, wire.from_at, iec=True, project=project)
            return ax, ay, a_side, px, py, side
        bx, by, b_side = _rail_end(sheet, wire.to, rail_x, hot, ret, wire.to_at, iec=True, project=project)
        return px, py, side, bx, by, b_side
    if a_rail or b_rail:
        if a_rail and b_rail:
            ax, ay, a_side = _rail_end(sheet, wire.frm, 40.0, hot, ret, wire.from_at, iec=False, project=project)
            bx, by, b_side = _rail_end(sheet, wire.to, 40.0, hot, ret, wire.to_at, iec=False, project=project)
            return ax, ay, a_side, bx, by, b_side
        device_ref = wire.to if a_rail else wire.frm
        cid, pid = parse_pin_ref(device_ref)
        comp = sheet.component(cid)
        dev = catalog.get(comp.library_id)
        px, py = pin_world(comp, resolve_pin(dev, comp, pid))
        side = _side_from_port(sheet, catalog, device_ref) or "left"
        if a_rail:
            ax, ay, a_side = _rail_end(sheet, wire.frm, py, hot, ret, wire.from_at, iec=False, project=project)
            return ax, ay, a_side, px, py, side
        bx, by, b_side = _rail_end(sheet, wire.to, py, hot, ret, wire.to_at, iec=False, project=project)
        return px, py, side, bx, by, b_side
    try:
        cid_a, _ = parse_pin_ref(wire.frm)
        cid_b, _ = parse_pin_ref(wire.to)
    except ValueError:
        # A saved end that is not a pin and not a rail name still has to draw.
        y = 40.0
        ax, ay, a_side = _rail_end(sheet, wire.frm, y, hot, ret, wire.from_at, iec=False, project=project)
        bx, by, b_side = _rail_end(sheet, wire.to, y, hot, ret, wire.to_at, iec=False, project=project)
        return ax, ay, a_side, bx, by, b_side
    if is_network_sheet(sheet):
        from panelcad.render.network import network_endpoint

        ax, ay = network_endpoint(sheet, catalog, wire.frm)
        bx, by = network_endpoint(sheet, catalog, wire.to)
    elif is_io_sheet(sheet) and not is_generated_io_sheet(sheet):
        from panelcad.render.io_ladder import io_endpoint

        ax, ay = io_endpoint(sheet, catalog, wire.frm)
        bx, by = io_endpoint(sheet, catalog, wire.to)
    else:
        a_comp = sheet.component(cid_a)
        b_comp = sheet.component(cid_b)
        a_dev = catalog.get(a_comp.library_id)
        b_dev = catalog.get(b_comp.library_id)
        a_pin = resolve_pin(a_dev, a_comp, parse_pin_ref(wire.frm)[1])
        b_pin = resolve_pin(b_dev, b_comp, parse_pin_ref(wire.to)[1])
        ax, ay = pin_world(a_comp, a_pin)
        bx, by = pin_world(b_comp, b_pin)
    a_side = _side_from_port(sheet, catalog, wire.frm) or ("left" if ax <= bx else "right")
    b_side = _side_from_port(sheet, catalog, wire.to) or ("right" if ax <= bx else "left")
    return ax, ay, a_side, bx, by, b_side


# One lane per phase beside a feeder. Closer than this and L1/L2/L3 read as one wire.
_PHASE_LANE = 4.0
# A smaller gap is a pin-pitch jog inside one column, not a hop to another branch.
_PHASE_HOP = 16.0


def _beside_phase_route(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    sx: float,
    sy: float,
    dx: float,
    dy: float,
    index: int,
    forward: bool,
) -> list[Point] | None:
    """One lane per phase across the gap when the load is beside the source."""

    lane_y = sy + _PHASE_LANE * (index + 1)
    gutter = _gutter_x(sheet, catalog, wire, sx, dx, index)
    above = dy - 2.0 - index * _PHASE_LANE
    raw = [(sx, sy), (sx, lane_y), (gutter, lane_y), (gutter, above), (dx, above), (dx, dy)]
    if not forward:
        raw = list(reversed(raw))
    points = [Point(x=raw[0][0], y=raw[0][1])]
    for x, y in raw[1:]:
        if abs(x - points[-1].x) < 0.05 and abs(y - points[-1].y) < 0.05:
            continue
        points.append(Point(x=x, y=y))
    if _phase_path_blocked(sheet, catalog, wire, points):
        return None
    return points


def _phase_link_route(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    ax: float,
    ay: float,
    a_side: str,
    bx: float,
    by: float,
    b_side: str,
) -> list[Point] | None:
    """Route a branch hop so the phases do not share one line or climb back over the feeder.

    A motor lead a couple of millimetres off the overload stays on the normal
    router. A feeder that supplies another column drops each phase into its own
    lane under the load pins, rises in the gutter beside the feeder, and enters
    the branch from above. If that lane would cross some other device, the
    normal router draws the hop instead.
    """

    ends = _phase_ends(sheet, catalog, wire)
    if ends is None:
        return None
    a_index, b_index = ends
    if abs(ax - bx) < _PHASE_HOP:
        return None
    if a_side == "bottom" and b_side == "top":
        sx, sy, dx, dy, index, forward = ax, ay, bx, by, a_index, True
    elif b_side == "bottom" and a_side == "top":
        sx, sy, dx, dy, index, forward = bx, by, ax, ay, b_index, False
    else:
        return None
    # The downward gutter is a hop to the next column. A device beside the
    # load pin keeps each phase on its own lane in the gap, so the leads do
    # not share one vertical along the symbol.
    if dy < sy + 8.0:
        return _beside_phase_route(sheet, catalog, wire, sx, sy, dx, dy, index, forward)
    # Leave the load pin downward, cross in that phase's lane, rise in the
    # gutter beside the feeder (not up its phases), then enter the branch
    # from above its line pin. Each phase keeps its own x and its own y.
    lane = sy + _PHASE_LANE + index * _PHASE_LANE
    gutter = _gutter_x(sheet, catalog, wire, sx, dx, index)
    above = dy - 2.0 - (2 - min(index, 2)) * _PHASE_LANE
    if above >= dy - 1.0:
        above = dy - 2.0 - index * _PHASE_LANE
    raw = [(sx, sy), (sx, lane), (gutter, lane), (gutter, above), (dx, above), (dx, dy)]
    if not forward:
        raw = list(reversed(raw))
    points = [Point(x=raw[0][0], y=raw[0][1])]
    for x, y in raw[1:]:
        if abs(x - points[-1].x) < 0.05 and abs(y - points[-1].y) < 0.05:
            continue
        points.append(Point(x=x, y=y))
    if _phase_path_blocked(sheet, catalog, wire, points):
        return None
    return points


def _rotated_bus_route(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    ax: float,
    ay: float,
    a_side: str,
    bx: float,
    by: float,
    b_side: str,
) -> list[Point] | None:
    """Give each phase of a rotated starter bus its own vertical lane.

    Several sideways contactors tapping one off-page column used to elbow on
    the same x, so L1, L2 and L3 read as one conductor.
    """

    del a_side, b_side
    a_index = _rotated_phase_index(sheet, catalog, wire.frm)
    b_index = _rotated_phase_index(sheet, catalog, wire.to)
    if a_index is None and b_index is None:
        return None
    a_off = _is_offpage_end(sheet, wire.frm)
    b_off = _is_offpage_end(sheet, wire.to)
    if a_index is not None and (b_index is None or b_off):
        sx, sy, dx, dy, index, forward = ax, ay, bx, by, a_index, True
    elif b_index is not None and (a_index is None or a_off):
        sx, sy, dx, dy, index, forward = bx, by, ax, ay, b_index, False
    elif a_index is not None and b_index is not None:
        if ax <= bx:
            sx, sy, dx, dy, index, forward = ax, ay, bx, by, a_index, True
        else:
            sx, sy, dx, dy, index, forward = bx, by, ax, ay, b_index, False
    else:
        return None
    # A lead along one starter row is already on its own y. Keep it on that
    # straight/L phase lane even on freeform 3-phase power sheets so rotated
    # overload/contactor leads do not fold back onto the incoming bus stub.
    if a_index is not None and b_index is not None and abs(sy - dy) < 8.0:
        from panelcad.core.ladder import ladder_route

        return ladder_route(ax, ay, bx, by)
    if abs(sy - dy) < 8.0 or abs(sx - dx) < 8.0:
        return None
    # The marker may sit on either side of the starter. Try the gap beside
    # its body first, then the other side, each phase 4 mm from the next.
    # Falling back to one shared elbow is what tied 101, 103 and 105 together.
    bus_left, bus_right = _body_x_span(sheet, catalog, wire, dx)
    toward = 1.0 if sx >= dx else -1.0
    lanes: list[float] = []
    for direction in (toward, -toward):
        edge = bus_right if direction > 0 else bus_left
        for step in range(0, 5):
            lanes.append(edge + direction * _PHASE_LANE * (index + 1 + step))
    seen: set[int] = set()
    ordered: list[float] = []
    for lane_x in lanes:
        key = round(lane_x * 10)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(lane_x)
    fallback: list[Point] | None = None
    for lane_x in ordered:
        raw = [(sx, sy), (lane_x, sy), (lane_x, dy), (dx, dy)]
        if not forward:
            raw = list(reversed(raw))
        points = [Point(x=raw[0][0], y=raw[0][1])]
        for x, y in raw[1:]:
            if abs(x - points[-1].x) < 0.05 and abs(y - points[-1].y) < 0.05:
                continue
            points.append(Point(x=x, y=y))
        if fallback is None:
            fallback = points
        if not _phase_path_blocked(sheet, catalog, wire, points):
            return points
    return fallback


def _body_x_span(sheet: Sheet, catalog: Catalog, wire: Wire, pin_x: float) -> tuple[float, float]:
    """Left and right of the symbol the bus pin belongs to."""

    from panelcad.core.route import component_aabb

    for ref in (wire.frm, wire.to):
        try:
            comp_id, _pin = parse_pin_ref(ref)
            comp = sheet.component(comp_id)
            device = catalog.get(comp.library_id)
        except (ValueError, KeyError):
            continue
        scale = comp.visual_scale()
        box = component_aabb(
            comp.x,
            comp.y,
            float(device.schematic_width) * scale,
            float(device.schematic_height) * scale,
            int(comp.rotation or 0),
            bool(comp.mirror),
        )
        if box[0] - 2.0 <= pin_x <= box[2] + 2.0:
            return box[0], box[2]
    return pin_x, pin_x


def _rotated_phase_index(sheet: Sheet, catalog: Catalog, ref: str) -> int | None:
    try:
        comp_id, pin_id = parse_pin_ref(ref)
        comp = sheet.component(comp_id)
        device = catalog.get(comp.library_id)
    except (ValueError, KeyError):
        return None
    if int(comp.rotation or 0) % 180 == 0:
        return None
    tops = [pin for pin in device.pins if pin.side == "top"]
    bots = [pin for pin in device.pins if pin.side == "bottom"]
    if not (len(tops) >= 2 and len(bots) >= 2):
        blob = f"{device.category} {comp.library_id}".lower()
        if not (len(tops) >= 2 and "motor" in blob):
            return None
    return _phase_index(device, pin_id)


def _is_offpage_end(sheet: Sheet, ref: str) -> bool:
    try:
        comp_id, _pin = parse_pin_ref(ref)
        comp = sheet.component(comp_id)
    except (ValueError, KeyError):
        return False
    return "offpage" in comp.library_id


def _phase_path_blocked(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    points: list[Point],
) -> bool:
    """True when the lane crosses a device that is not one of the wire's ends."""

    from panelcad.core.route import path_hits_obstacles

    try:
        skip = {parse_pin_ref(wire.frm)[0], parse_pin_ref(wire.to)[0]}
    except ValueError:
        skip = set()
    return path_hits_obstacles(points, sheet_obstacles(sheet, catalog, skip=skip), skip_ends=False)


def _gutter_x(sheet: Sheet, catalog: Catalog, wire: Wire, sx: float, dx: float, index: int) -> float:
    """A riser just past the feeder body, one lane per phase, clear of the branch."""

    from panelcad.render.sheet import parse_pin_ref

    left_id, right_id = (wire.frm, wire.to) if sx <= dx else (wire.to, wire.frm)
    try:
        src = sheet.component(parse_pin_ref(left_id)[0])
        dst = sheet.component(parse_pin_ref(right_id)[0])
        src_dev = catalog.get(src.library_id)
        src_right = src.x + float(src_dev.schematic_width) * src.visual_scale()
        dst_left = dst.x
    except (ValueError, KeyError):
        src_right = min(sx, dx)
        dst_left = max(sx, dx)
    lane_x = src_right + _PHASE_LANE + index * _PHASE_LANE
    if lane_x >= dst_left - 2.0:
        span = max(_PHASE_LANE, dst_left - src_right)
        lane_x = src_right + span * (index + 1) / 4.0
    return lane_x


def _phase_ends(sheet: Sheet, catalog: Catalog, wire: Wire) -> tuple[int, int] | None:
    from panelcad.render.sheet import parse_pin_ref

    try:
        a_ref, a_pin = parse_pin_ref(wire.frm)
        b_ref, b_pin = parse_pin_ref(wire.to)
        a_comp = sheet.component(a_ref)
        b_comp = sheet.component(b_ref)
        a_dev = catalog.get(a_comp.library_id)
        b_dev = catalog.get(b_comp.library_id)
    except (ValueError, KeyError):
        return None
    if not _upright_phase_device(a_comp, a_dev) or not _upright_phase_device(b_comp, b_dev):
        return None
    a_index = _phase_index(a_dev, a_pin)
    b_index = _phase_index(b_dev, b_pin)
    if a_index is None or b_index is None:
        return None
    return a_index, b_index


def _upright_phase_device(comp: Component, device: Device) -> bool:
    if int(comp.rotation or 0) % 180 != 0:
        return False
    tops = [pin for pin in device.pins if pin.side == "top"]
    bots = [pin for pin in device.pins if pin.side == "bottom"]
    if len(tops) >= 2 and len(bots) >= 2:
        return True
    blob = f"{device.category} {comp.library_id}".lower()
    return len(tops) >= 2 and "motor" in blob


def _phase_index(device: Device, pin_id: str) -> int | None:
    for side in ("bottom", "top"):
        pins = sorted((pin for pin in device.pins if pin.side == side), key=lambda pin: pin.x)
        for index, pin in enumerate(pins):
            if pin.id == pin_id:
                return index
    return None


def _orthogonal(points: list[Point], tol: float = 0.6) -> bool:
    return all(
        abs(a.x - b.x) <= tol or abs(a.y - b.y) <= tol for a, b in zip(points, points[1:])
    )


def _is_terminal_comp(comp: Component, device: Device) -> bool:
    cat = (device.category or "").lower()
    lib = (comp.library_id or "").lower()
    return "terminal" in cat or "terminal" in lib


def _body_interior(rect: Rect, inset: float = 0.6) -> Rect:
    """Strict interior of a symbol box so a pin on the edge does not count as inside."""

    x0, y0, x1, y1 = rect
    dx = min(inset, max(0.0, (x1 - x0) * 0.25))
    dy = min(inset, max(0.0, (y1 - y0) * 0.25))
    return (x0 + dx, y0 + dy, x1 - dx, y1 - dy)


def _path_enters_own_body(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    points: list[Point],
    *,
    base_aabbs: dict[str, Rect] | None = None,
) -> bool:
    """True when a route cuts across the interior of one of its own endpoint symbols."""

    if len(points) < 2:
        return False
    for end in (wire.frm, wire.to):
        try:
            ref, _pin = parse_pin_ref(end)
            comp = sheet.component(ref)
            device = catalog.get(comp.library_id)
        except (ValueError, KeyError):
            continue
        if "offpage" in (comp.library_id or "").lower():
            continue
        if (device.category or "").lower().startswith("connection.notes"):
            continue
        box = (
            base_aabbs[ref]
            if base_aabbs is not None and ref in base_aabbs
            else component_obstacle(sheet, catalog, comp, pad=0.0)
        )
        interior = _body_interior(box, inset=0.6)
        if path_hits_obstacles(points, [interior], skip_ends=False):
            return True
    return False


def _terminal_row_routes(
    sheet: Sheet,
    catalog: Catalog,
    project: Project | None = None,
) -> dict[str, list[Point]]:
    """Planar obstacle-clearing routes for horizontal terminal rows on ladder sheets.

    Unblocked series hops (``X1-1.B -> X1-2.A``, ``M1-33.4 -> X1-1.A``,
    ``X1-4.B -> L2``) stay straight horizontal segments on the pin line.
    Blocked terminal-to-rail leads step cleanly into nested horizontal channels
    above the terminal row and land directly on the rail; blocked same-row
    jumpers (e.g. ``X1-2.A -> X1-3.A``, ``X1-4.A -> X1-2.A``) share a clean
    channel below the row. No wire passes through any terminal box or tag.
    """

    from panelcad.core.ink import device_ref_layout, text_box
    from panelcad.core.ladder import endpoint_is_rail, is_ladder_sheet, ladder_route

    if not is_ladder_sheet(sheet, project):
        return {}
    by_id = {comp.id: comp for comp in sheet.components}
    devs: dict[str, Device] = {}
    for comp in sheet.components:
        try:
            devs[comp.id] = catalog.get(comp.library_id)
        except KeyError:
            continue
    term_comps: list[tuple[Component, float]] = []
    for comp in sheet.components:
        dev = devs.get(comp.id)
        if dev is None or not _is_terminal_comp(comp, dev):
            continue
        if int(comp.rotation or 0) % 180 != 0:
            continue
        lpins = [p for p in dev.pins if str(p.side) == "left"]
        rpins = [p for p in dev.pins if str(p.side) == "right"]
        if not lpins or not rpins:
            continue
        _px, py = pin_world(comp, lpins[0])
        term_comps.append((comp, py))
    if not term_comps:
        return {}

    # Cluster terminals sharing a horizontal pin row.
    term_comps.sort(key=lambda item: (item[1], item[0].x))
    rows: list[list[tuple[Component, float]]] = []
    for comp, py in term_comps:
        if rows and abs(rows[-1][0][1] - py) <= 2.0:
            rows[-1].append((comp, py))
        else:
            rows.append([(comp, py)])

    wx, wy, ww, wh = working_rect(sheet)
    tx, ty, tw, th = title_block_rect(sheet)
    title_top = ty
    title_rect: Rect = (tx, ty, tx + tw, ty + th)

    # Precompute component obstacles and device tags for corridor discovery.
    base_boxes: dict[str, Rect] = {}
    comp_boxes: dict[str, Rect] = {}
    tag_boxes: dict[str, Rect] = {}
    for comp in sheet.components:
        dev = devs.get(comp.id)
        if dev is None or (dev.category or "").lower().startswith("connection.notes"):
            continue
        base_box = component_obstacle(sheet, catalog, comp, pad=0.0)
        base_boxes[comp.id] = base_box
        comp_boxes[comp.id] = expand_rect(base_box, 0.8)
        layout = device_ref_layout(dev, comp, ref_align="middle")
        if layout is not None:
            tbox = text_box(layout[0], layout[1], comp.id, layout[3], layout[2])
            if tbox is not None:
                tag_boxes[comp.id] = tbox

    # Straight horizontal non-terminal wires provide horizontal ceilings/floors.
    other_h_wires: list[tuple[float, float, float]] = []
    for w in sheet.wires:
        ends: set[str] = set()
        for end in (w.frm, w.to):
            try:
                ends.add(parse_pin_ref(end)[0])
            except ValueError:
                pass
        if any(cid in devs and _is_terminal_comp(by_id[cid], devs[cid]) for cid in ends if cid in by_id):
            continue
        try:
            ax, ay, _as, bx, by, _bs = wire_ends(sheet, catalog, w, project)
        except (KeyError, ValueError):
            continue
        if abs(ay - by) <= 0.8 and not w.points:
            other_h_wires.append((min(ax, bx), max(ax, bx), (ay + by) * 0.5))

    def _end_ref(end: str) -> str:
        try:
            return parse_pin_ref(end)[0]
        except ValueError:
            return str(end).split(".")[0]

    def _clear_exit_x(
        cid: str,
        px: float,
        side: str,
        *,
        going_up: bool,
        row_ids: set[str],
    ) -> float:
        """Pick a stub X outside the pin's own obstacle and clear of neighboring bodies/tags."""
        sign = 1.0 if side == "right" else -1.0
        default = px + sign * 2.5
        own = comp_boxes.get(cid)
        min_edge = (own[2] + 0.4) if (own is not None and sign > 0) else ((own[0] - 0.4) if own is not None else px + sign * 1.2)
        limit: float | None = None
        for oid in row_ids:
            if oid == cid:
                continue
            checks = [comp_boxes[oid]] if oid in comp_boxes else []
            # Terminal tags sit near the top of the block (above the pin line),
            # so they only constrain upward risers, not downward drops.
            if going_up and oid in tag_boxes:
                checks.append(tag_boxes[oid])
            for box in checks:
                if sign > 0 and box[0] > px - 0.2:
                    cand = box[0] - 0.6
                    limit = cand if limit is None else min(limit, cand)
                elif sign < 0 and box[2] < px + 0.2:
                    cand = box[2] + 0.6
                    limit = cand if limit is None else max(limit, cand)
        if sign > 0:
            x = max(default, min_edge)
            if limit is not None and x > limit:
                x = max(min_edge, min(limit, (min_edge + limit) * 0.5))
            return x
        x = min(default, min_edge)
        if limit is not None and x < limit:
            x = min(min_edge, max(limit, (min_edge + limit) * 0.5))
        return x

    def _space_lanes(
        lo: float,
        hi: float,
        count: int,
        *,
        prefer_pitch: float = 2.6,
        pack: str = "center",
    ) -> list[float]:
        if count <= 0:
            return []
        if count == 1:
            return [(lo + hi) * 0.5]
        span = hi - lo
        if span <= 0.1:
            return [lo] * count
        pitch = min(prefer_pitch, span / float(count - 1))
        total = pitch * float(count - 1)
        if pack == "lo":
            start = lo
        elif pack == "hi":
            start = hi - total
        else:
            start = lo + (span - total) * 0.5
        return [start + idx * pitch for idx in range(count)]

    out: dict[str, list[Point]] = {}
    for row in rows:
        row.sort(key=lambda item: item[0].x)
        row_ids = {comp.id for comp, _py in row}
        row_y = sum(py for _comp, py in row) / float(len(row))
        row_top = min(comp_boxes[cid][1] for cid in row_ids if cid in comp_boxes)
        row_bot = max(comp_boxes[cid][3] for cid in row_ids if cid in comp_boxes)
        for cid in row_ids:
            if cid in tag_boxes:
                row_top = min(row_top, tag_boxes[cid][1] - 0.5)
                row_bot = max(row_bot, tag_boxes[cid][3] + 0.5)

        rail_wires: list[tuple[Wire, float, float, str, float, float, str, bool]] = []
        jumper_wires: list[tuple[Wire, float, float, str, float, float, str]] = []
        span_xs: list[float] = []

        for wire in sheet.wires:
            if wire.points:
                try:
                    ax0, ay0, _as0, bx0, by0, _bs0 = wire_ends(sheet, catalog, wire, project)
                    stored = [Point(x=ax0, y=ay0), *list(wire.points), Point(x=bx0, y=by0)]
                    if _orthogonal(stored):
                        continue
                except (KeyError, ValueError):
                    pass
            a_ref = _end_ref(wire.frm)
            b_ref = _end_ref(wire.to)
            if not ({a_ref, b_ref} & row_ids):
                continue
            if a_ref == b_ref:
                continue
            try:
                ax, ay, a_side, bx, by, b_side = wire_ends(sheet, catalog, wire, project)
            except (KeyError, ValueError):
                continue
            # Only handle horizontal-row wires whose endpoints share this terminal row's Y.
            if abs(ay - row_y) > 2.0 or abs(by - row_y) > 2.0:
                continue
            plain = ladder_route(ax, ay, bx, by)
            skip = {ref for ref in (a_ref, b_ref) if ref in by_id}
            walls = [box for cid, box in comp_boxes.items() if cid not in skip]
            walls.append(title_rect)
            blocked = path_hits_obstacles(plain, walls, skip_ends=False) or _path_enters_own_body(
                sheet, catalog, wire, plain, base_aabbs=base_boxes
            )
            if not blocked:
                continue
            a_rail = endpoint_is_rail(sheet, wire.frm, project)
            b_rail = endpoint_is_rail(sheet, wire.to, project)
            if a_rail ^ b_rail:
                rail_wires.append((wire, ax, ay, a_side, bx, by, b_side, a_rail))
                span_xs.extend((ax, bx))
            elif a_ref in row_ids or b_ref in row_ids:
                jumper_wires.append((wire, ax, ay, a_side, bx, by, b_side))
                span_xs.extend((ax, bx))

        if not rail_wires and not jumper_wires:
            continue

        x_lo = min(span_xs) - 4.0
        x_hi = max(span_xs) + 4.0

        # Compute open horizontal corridor ABOVE the terminal row.
        above_ceil = wy + 4.0
        for cid, box in comp_boxes.items():
            if cid in row_ids:
                continue
            if box[2] < x_lo or box[0] > x_hi:
                continue
            if box[3] <= row_top + 0.5:
                above_ceil = max(above_ceil, box[3] + 1.5)
        for cid, tbox in tag_boxes.items():
            if cid in row_ids:
                continue
            if tbox[2] < x_lo or tbox[0] > x_hi:
                continue
            if tbox[3] <= row_top + 0.5:
                above_ceil = max(above_ceil, tbox[3] + 1.5)
        for w_lo, w_hi, w_y in other_h_wires:
            if w_hi < x_lo or w_lo > x_hi:
                continue
            if w_y <= row_top + 0.5:
                above_ceil = max(above_ceil, w_y + 2.4)
        above_floor = row_top - 1.5

        # Compute open horizontal corridor BELOW the terminal row.
        below_ceil = row_bot + 1.5
        below_floor = min(wy + wh - 4.0, title_top - 2.0)
        for cid, box in comp_boxes.items():
            if cid in row_ids:
                continue
            if box[2] < x_lo or box[0] > x_hi:
                continue
            if box[1] >= row_bot - 0.5:
                below_floor = min(below_floor, box[1] - 1.5)
        for cid, tbox in tag_boxes.items():
            if cid in row_ids:
                continue
            if tbox[2] < x_lo or tbox[0] > x_hi:
                continue
            if tbox[1] >= row_bot - 0.5:
                below_floor = min(below_floor, tbox[1] - 1.5)
        for w_lo, w_hi, w_y in other_h_wires:
            if w_hi < x_lo or w_lo > x_hi:
                continue
            if w_y >= row_bot - 0.5:
                below_floor = min(below_floor, w_y - 2.4)

        above_room = above_floor - above_ceil
        below_room = below_floor - below_ceil
        rails_above = above_room >= 2.0 or above_room >= below_room

        # Route blocked terminal-to-rail wires into nested non-crossing lanes.
        if rail_wires:
            # Sort longest horizontal span first so outermost lane goes furthest from row.
            rail_wires.sort(key=lambda item: (-abs(item[1] - item[4]), item[0].id))
            ordered_keys: list[str] = []
            for item in rail_wires:
                key = _conductor_key(item[0])
                if key not in ordered_keys:
                    ordered_keys.append(key)
            if rails_above:
                # Pack toward the upper ceiling so the bottommost channel keeps
                # generous room for wire numbers above the terminal row.
                lanes_y = _space_lanes(
                    above_ceil, max(above_ceil, above_floor), len(ordered_keys), pack="lo"
                )
                # Outermost (longest span) takes smallest Y (topmost), shortest takes bottommost.
                key_to_y = dict(zip(ordered_keys, lanes_y))
            else:
                lanes_y = _space_lanes(
                    below_ceil, max(below_ceil, below_floor), len(ordered_keys), pack="hi"
                )
                # Outermost (longest span) takes largest Y (bottommost).
                key_to_y = dict(zip(ordered_keys, reversed(lanes_y)))
            for wire, ax, ay, a_side, bx, by, b_side, a_rail in rail_wires:
                lane_y = key_to_y[_conductor_key(wire)]
                going_up = lane_y < row_y
                if a_rail:
                    dev_ref = _end_ref(wire.to)
                    exit_x = _clear_exit_x(dev_ref, bx, b_side, going_up=going_up, row_ids=row_ids)
                    pts = [
                        Point(x=ax, y=lane_y),
                        Point(x=exit_x, y=lane_y),
                        Point(x=exit_x, y=by),
                        Point(x=bx, y=by),
                    ]
                else:
                    dev_ref = _end_ref(wire.frm)
                    exit_x = _clear_exit_x(dev_ref, ax, a_side, going_up=going_up, row_ids=row_ids)
                    pts = [
                        Point(x=ax, y=ay),
                        Point(x=exit_x, y=ay),
                        Point(x=exit_x, y=lane_y),
                        Point(x=bx, y=lane_y),
                    ]
                out[wire.id] = present_route(pts)

        # Route blocked terminal-to-terminal jumpers into the opposite clean corridor.
        if jumper_wires:
            jumpers_below = rails_above and below_room >= 0.5
            if not rails_above and above_room >= 0.5:
                jumpers_below = False
            elif not rail_wires:
                jumpers_below = below_room >= above_room
            # Group by conductor key so shared-net jumpers (e.g. 202) share one clean bus.
            key_span: dict[str, float] = {}
            key_tie: dict[str, str] = {}
            for item in jumper_wires:
                key = _conductor_key(item[0])
                key_span[key] = max(key_span.get(key, 0.0), abs(item[1] - item[4]))
                wire_id = str(item[0].id)
                prev = key_tie.get(key)
                if prev is None or wire_id < prev:
                    key_tie[key] = wire_id
            # Shortest span closest to the row, widest span outermost (zero crossings).
            # Equal spans stay in wire-id order, so editing a number does not swap lanes.
            ordered_keys = sorted(key_span, key=lambda k: (key_span[k], key_tie[k]))
            if jumpers_below:
                lo, hi = below_ceil, max(below_ceil, below_floor)
                if len(ordered_keys) == 1:
                    lanes_y = [min(lo + 2.0, (lo + hi) * 0.5)]
                else:
                    lanes_y = _space_lanes(lo, hi, len(ordered_keys))
                key_to_y = dict(zip(ordered_keys, lanes_y))
            else:
                lo, hi = above_ceil, max(above_ceil, above_floor)
                if len(ordered_keys) == 1:
                    lanes_y = [max(hi - 2.0, (lo + hi) * 0.5)]
                else:
                    lanes_y = list(reversed(_space_lanes(lo, hi, len(ordered_keys))))
                key_to_y = dict(zip(ordered_keys, lanes_y))
            for wire, ax, ay, a_side, bx, by, b_side in jumper_wires:
                lane_y = key_to_y[_conductor_key(wire)]
                going_up = lane_y < row_y
                a_ref = _end_ref(wire.frm)
                b_ref = _end_ref(wire.to)
                exit_a = _clear_exit_x(a_ref, ax, a_side, going_up=going_up, row_ids=row_ids)
                exit_b = _clear_exit_x(b_ref, bx, b_side, going_up=going_up, row_ids=row_ids)
                pts = [
                    Point(x=ax, y=ay),
                    Point(x=exit_a, y=ay),
                    Point(x=exit_a, y=lane_y),
                    Point(x=exit_b, y=lane_y),
                    Point(x=exit_b, y=by),
                    Point(x=bx, y=by),
                ]
                out[wire.id] = present_route(pts)
    return out


@dataclass(frozen=True)
class _SheetRouteCtx:
    base_aabbs: dict[str, Rect]
    walls_08: dict[str, Rect]
    walls_neg05: dict[str, Rect]
    supply_interiors: list[Rect]
    title_rect: Rect
    work_bounds: Rect
    rail_y_bounds: tuple[float, float] | None
    is_io: bool
    is_gen_io: bool
    is_ladder: bool
    is_iec_col: bool
    comp_by_id: dict[str, Component]
    devs: dict[str, Device]


def _iec_rail_y_bounds(sheet: Sheet, project: Project | None) -> tuple[float, float] | None:
    """Horizontal supply rail Y bounds *(top, bottom)* on IEC column sheets."""

    from panelcad.core.ladder import rail_geometry

    rg = rail_geometry(sheet, project)
    if rg is not None and rg.kind == "iec":
        return (rg.top, rg.bottom)
    return None


def _build_route_ctx(sheet: Sheet, catalog: Catalog, project: Project | None) -> _SheetRouteCtx:
    from panelcad.core.ladder import is_iec_column_sheet, is_ladder_sheet

    is_io = is_io_sheet(sheet)
    is_gen_io = is_generated_io_sheet(sheet)
    is_layout = is_layout_sheet(sheet)
    is_ladder = is_ladder_sheet(sheet, project)
    is_iec_col = is_iec_column_sheet(sheet, project)
    rail_y_bounds = _iec_rail_y_bounds(sheet, project)

    comp_by_id: dict[str, Component] = {}
    devs: dict[str, Device] = {}
    base_aabbs: dict[str, Rect] = {}
    walls_08: dict[str, Rect] = {}
    walls_neg05: dict[str, Rect] = {}
    supply_interiors: list[Rect] = []
    for comp in sheet.components:
        comp_by_id[comp.id] = comp
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        devs[comp.id] = dev
        w, h = _symbol_size(sheet, catalog, comp, dev)
        s = comp.visual_scale()
        rot = 0 if is_layout else comp.rotation
        aabb = component_aabb(comp.x, comp.y, w * s, h * s, rot, comp.mirror)
        base_aabbs[comp.id] = aabb
        cat = dev.category or ""
        if not cat.lower().startswith("connection.notes"):
            walls_08[comp.id] = expand_rect(aabb, 0.8)
            walls_neg05[comp.id] = expand_rect(aabb, -0.5)
        if _is_supply_category(cat):
            supply_interiors.append(_interior_box(aabb))
    tx, ty, tw, th = title_block_rect(sheet)
    wx, wy, ww, wh = working_rect(sheet)
    work_bounds = (
        (wx, rail_y_bounds[0], wx + ww, rail_y_bounds[1])
        if rail_y_bounds is not None
        else (wx, wy + 4.0, wx + ww, wy + wh - 2.0)
    )
    return _SheetRouteCtx(
        base_aabbs=base_aabbs,
        walls_08=walls_08,
        walls_neg05=walls_neg05,
        supply_interiors=supply_interiors,
        title_rect=(tx, ty, tx + tw, ty + th),
        work_bounds=work_bounds,
        rail_y_bounds=rail_y_bounds,
        is_io=is_io,
        is_gen_io=is_gen_io,
        is_ladder=is_ladder,
        is_iec_col=is_iec_col,
        comp_by_id=comp_by_id,
        devs=devs,
    )


def _devs_have_category(devs: dict[str, Device], refs: set[str], prefixes: tuple[str, ...]) -> bool:
    for ref in refs:
        dev = devs.get(ref)
        if dev is None:
            continue
        cat = (dev.category or "").lower()
        if any(cat.startswith(prefix) or prefix in cat for prefix in prefixes):
            return True
    return False


def _simplify_ladder_rail_approach(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    points: list[Point],
    *,
    rail_at_start: bool,
    rail_x: float,
    rail_top: float,
    rail_bot: float,
    a_side: Side,
    b_side: Side,
    walls: list[Rect],
    body_walls: list[Rect],
    obs: list[Rect],
    base_aabbs: dict[str, Rect] | None,
    is_power_pair: bool,
    foreign_paths: list[list[Point]] | None,
    foreign_pins: list[tuple[float, float]] | None,
) -> list[Point]:
    """Extend a ladder rail wire's final horizontal run straight onto the rail when clear."""

    clean = _clean_ortho_points(points)
    if len(clean) < 4:
        return points
    if rail_at_start:
        p0, p1, p2, p3 = clean[0], clean[1], clean[2], clean[3]
        h01 = abs(p0.y - p1.y) <= 0.1
        v12 = abs(p1.x - p2.x) <= 0.1 and abs(p1.y - p2.y) > 0.5
        h23 = abs(p2.y - p3.y) <= 0.1 and abs(p2.x - p3.x) > 0.5
        if not (h01 and v12 and h23):
            return points
        cy = (p2.y + p3.y) * 0.5
        if not (rail_top + 1.0 <= cy <= rail_bot - 0.5):
            return points
        cand = _clean_ortho_points([Point(x=rail_x, y=cy), *clean[3:]])
        if len(cand) < 2:
            return points
        rail_seg = (cand[0], cand[1])
    else:
        p3, p2, p1, p0 = clean[-4], clean[-3], clean[-2], clean[-1]
        h32 = abs(p3.y - p2.y) <= 0.1 and abs(p3.x - p2.x) > 0.5
        v21 = abs(p2.x - p1.x) <= 0.1 and abs(p2.y - p1.y) > 0.5
        h10 = abs(p1.y - p0.y) <= 0.1
        if not (h32 and v21 and h10):
            return points
        cy = (p3.y + p2.y) * 0.5
        if not (rail_top + 1.0 <= cy <= rail_bot - 0.5):
            return points
        cand = _clean_ortho_points([*clean[:-3], Point(x=rail_x, y=cy)])
        if len(cand) < 2:
            return points
        rail_seg = (cand[-2], cand[-1])
    if not _pin_exit_ok(cand, a_side, b_side):
        return points
    cand = _ensure_stub_vertices(cand, a_side, b_side, obs)
    if any(
        _segment_hits_rect(rail_seg[0].x, rail_seg[0].y, rail_seg[1].x, rail_seg[1].y, rect)
        for rect in walls
    ):
        return points
    if body_walls and path_hits_obstacles(cand, body_walls, skip_ends=False):
        return points
    if path_hits_obstacles(cand, obs, skip_ends=True):
        return points
    if not is_power_pair and _path_enters_own_body(sheet, catalog, wire, cand, base_aabbs=base_aabbs):
        return points
    if foreign_pins and _hits_foreign_pins(cand, foreign_pins, tol=1.05):
        return points
    if foreign_paths and (
        _touches_foreign(cand, foreign_paths) or shared_lane_length(cand, foreign_paths) > 0.5
    ):
        return points
    if _count_crossings(cand, foreign_paths) > _count_crossings(points, foreign_paths):
        return points
    return present_route(cand)


def _has_shared_ladder_rail_landing(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    *,
    project: Project | None,
    rail_x: float,
    rail_y: float,
    foreign_pins: list[tuple[float, float]] | None = None,
    ctx: _SheetRouteCtx | None = None,
) -> bool:
    """True when another wire on *sheet* is anchored to this ladder rail at *rail_y*.

    An anchored landing is a manual orthogonal route, a stored rail override, a
    rail-to-rail wire, or an unobstructed straight rung landing at *(rail_x, rail_y)*.
    Detouring wires whose straight rung is blocked do not anchor *rail_y*, so they
    still simplify away rail-side hooks and vertical bypass runs.
    """

    from panelcad.core.ladder import endpoint_is_rail, ladder_route

    tol = 0.45
    blocks = ctx.supply_interiors if ctx is not None else _supply_interiors(sheet, catalog)
    base_aabbs = ctx.base_aabbs if ctx is not None else None
    for other in sheet.wires:
        if other.id == wire.id:
            continue
        o_a_rail = endpoint_is_rail(sheet, other.frm, project)
        o_b_rail = endpoint_is_rail(sheet, other.to, project)
        if not (o_a_rail or o_b_rail):
            continue
        try:
            o_ax, o_ay, _o_as, o_bx, o_by, _o_bs = wire_ends(sheet, catalog, other, project)
        except (KeyError, ValueError):
            continue
        if o_a_rail and abs(o_ax - rail_x) <= tol and abs(o_ay - rail_y) <= tol:
            stored_rail = other.from_at
            dev_x, dev_y = o_bx, o_by
        elif o_b_rail and abs(o_bx - rail_x) <= tol and abs(o_by - rail_y) <= tol:
            stored_rail = other.to_at
            dev_x, dev_y = o_ax, o_ay
        else:
            continue
        if other.points:
            stored_pts = [Point(x=o_ax, y=o_ay), *list(other.points), Point(x=o_bx, y=o_by)]
            if _orthogonal(stored_pts):
                return True
        if stored_rail is not None or (o_a_rail and o_b_rail):
            return True
        plain = ladder_route(o_ax, o_ay, o_bx, o_by)
        if blocks and path_hits_obstacles(plain, blocks, skip_ends=True):
            continue
        if foreign_pins:
            o_foreign_pins = [
                pt for pt in foreign_pins if abs(pt[0] - dev_x) + abs(pt[1] - dev_y) > 1.5
            ]
            if o_foreign_pins and _hits_foreign_pins(plain, o_foreign_pins, tol=1.05):
                continue
        o_ends: set[str] = set()
        for end in (other.frm, other.to):
            try:
                ref, _pin = parse_pin_ref(end)
            except ValueError:
                ref = str(end).split(".")[0]
            if ref:
                o_ends.add(ref)
        if ctx is not None:
            o_is_terminal = _devs_have_category(ctx.devs, o_ends, ("terminal",))
            o_is_power_pair = _devs_have_category(
                ctx.devs, o_ends, ("protection.fuse", "power.transformer")
            )
            o_is_power_lane = _devs_have_category(
                ctx.devs,
                o_ends,
                ("load.motor", "protection.overload", "switching.contactor", "connection.offpage"),
            )
        else:
            o_is_terminal = _terminal_end(sheet, catalog, o_ends)
            o_is_power_pair = _any_category(
                sheet, catalog, o_ends, ("protection.fuse", "power.transformer")
            )
            o_is_power_lane = _power_lane(sheet, catalog, o_ends)
        if o_is_terminal:
            if ctx is not None:
                o_walls = [r for cid, r in ctx.walls_08.items() if cid not in o_ends]
                o_walls.append(ctx.title_rect)
            else:
                o_walls = sheet_obstacles(sheet, catalog, skip=o_ends)
            if path_hits_obstacles(plain, o_walls, skip_ends=False) or _path_enters_own_body(
                sheet, catalog, other, plain, base_aabbs=base_aabbs
            ):
                continue
            return True
        if not o_is_power_lane:
            if ctx is not None:
                o_body_walls = [r for cid, r in ctx.walls_neg05.items() if cid not in o_ends]
                o_body_walls.append(ctx.title_rect)
            else:
                o_body_walls = sheet_obstacles(sheet, catalog, skip=o_ends, pad=-0.5)
            if o_body_walls and path_hits_obstacles(plain, o_body_walls, skip_ends=True):
                continue
            if not o_is_power_pair and _path_enters_own_body(
                sheet, catalog, other, plain, base_aabbs=base_aabbs
            ):
                continue
        return True
    return False


def _reroute_sliding_ladder_rail(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    routed: list[Point],
    *,
    project: Project | None = None,
    ax: float,
    ay: float,
    a_side: Side,
    bx: float,
    by: float,
    b_side: Side,
    rail_at_start: bool,
    rail_top: float,
    rail_bot: float,
    walls: list[Rect],
    body_walls: list[Rect],
    obs: list[Rect],
    bounds: Rect,
    lanes: list[Rect] | None,
    foreign_paths: list[list[Point]] | None,
    foreign_pins: list[tuple[float, float]] | None,
    y_bounds: tuple[float, float] | None,
    base_aabbs: dict[str, Rect] | None,
    is_power_pair: bool,
    ctx: _SheetRouteCtx | None = None,
) -> list[Point]:
    """Slide a vertical ladder rail landing when the default rung Y is blocked by a device box."""

    rail_x = ax if rail_at_start else bx
    rail_y = ay if rail_at_start else by
    r_side = a_side if rail_at_start else b_side
    dev_y = by if rail_at_start else ay

    def _rail_exit_blocked(pts: list[Point]) -> bool:
        if len(pts) < 2 or not walls:
            return False
        rs0, rs1 = (pts[0], pts[1]) if rail_at_start else (pts[-2], pts[-1])
        return any(
            _segment_hits_rect(rs0.x, rs0.y, rs1.x, rs1.y, rect) for rect in walls
        )

    def _score(pts: list[Point]) -> tuple[int, int, int, int, int, int, int, float]:
        non_end = int(bool(body_walls and path_hits_obstacles(pts, body_walls, skip_ends=False)))
        own = int(
            (not is_power_pair)
            and _path_enters_own_body(sheet, catalog, wire, pts, base_aabbs=base_aabbs)
        )
        rail_hit = int(_rail_exit_blocked(pts))
        mid_obs = int(path_hits_obstacles(pts, obs, skip_ends=True))
        pins = int(bool(foreign_pins and _hits_foreign_pins(pts, foreign_pins, tol=1.05)))
        f_bad = int(
            bool(
                foreign_paths
                and (_touches_foreign(pts, foreign_paths) or shared_lane_length(pts, foreign_paths) > 0.5)
            )
        )
        cross = _count_crossings(pts, foreign_paths)
        return (non_end, own, rail_hit, mid_obs, pins, f_bad, cross, _path_cost(pts))

    best = routed
    default_score = _score(best)
    best_score = default_score
    simplified = _simplify_ladder_rail_approach(
        sheet,
        catalog,
        wire,
        routed,
        rail_at_start=rail_at_start,
        rail_x=rail_x,
        rail_top=rail_top,
        rail_bot=rail_bot,
        a_side=a_side,
        b_side=b_side,
        walls=walls,
        body_walls=body_walls,
        obs=obs,
        base_aabbs=base_aabbs,
        is_power_pair=is_power_pair,
        foreign_paths=foreign_paths,
        foreign_pins=foreign_pins,
    )
    simplified_score = _score(simplified)
    if default_score[:6] == (0, 0, 0, 0, 0, 0):
        # Preserve an unobstructed natural rung landing when another wire is anchored
        # at this rail Y so sibling wires share one junction dot; otherwise straighten
        # the rail approach to eliminate rail-side hooks and vertical bypass runs.
        moved_landing = bool(simplified) and abs(
            (simplified[0].y if rail_at_start else simplified[-1].y) - rail_y
        ) > 0.2
        if (
            simplified_score[:6] == (0, 0, 0, 0, 0, 0)
            and simplified_score < default_score
            and not (
                moved_landing
                and _has_shared_ladder_rail_landing(
                    sheet,
                    catalog,
                    wire,
                    project=project,
                    rail_x=rail_x,
                    rail_y=rail_y,
                    foreign_pins=foreign_pins,
                    ctx=ctx,
                )
            )
        ):
            return simplified
        return best

    if simplified_score[:6] < default_score[:6]:
        best = simplified
        best_score = simplified_score
        if best_score[:6] == (0, 0, 0, 0, 0, 0):
            return best

    y_lo = rail_top + 2.5
    y_hi = rail_bot - 1.0
    if y_hi <= y_lo:
        return best
    raw_ys: list[float] = []
    for rx0, ry0, rx1, ry1 in obs:
        if (rx1 - rx0) > 300.0 and (ry1 - ry0) > 150.0:
            continue
        if (rx1 - rx0) > 250.0:
            for pad in (2.5, 5.0, 7.5):
                raw_ys.append(_snap_outward(ry0 - pad, -1.0))
        else:
            for pad in (2.5, 5.0, 7.5, 10.0):
                raw_ys.append(_snap_outward(ry0 - pad, -1.0))
                raw_ys.append(_snap_outward(ry1 + pad, 1.0))
    y_sweep = _snap_outward(y_lo, 1.0)
    while y_sweep <= y_hi:
        raw_ys.append(y_sweep)
        y_sweep += 5.0

    stub_dx = 2.5 if r_side == "right" else -2.5
    seen: set[int] = set()
    cand_ys: list[float] = []
    for cy in raw_ys:
        if cy < y_lo or cy > y_hi:
            continue
        key = int(round(cy * 10.0))
        if key in seen:
            continue
        seen.add(key)
        if any(_segment_hits_rect(rail_x, cy, rail_x + stub_dx, cy, rect) for rect in obs):
            continue
        if foreign_pins and any(
            abs(px - rail_x) <= 1.5 and abs(py - cy) <= 1.5 for px, py in foreign_pins
        ):
            continue
        cand_ys.append(cy)
    cand_ys.sort(key=lambda y: (abs(y - dev_y), y))

    clean_found = 0
    for cy in cand_ys[:16]:
        if rail_at_start:
            c_ax, c_ay, c_bx, c_by = rail_x, cy, bx, by
        else:
            c_ax, c_ay, c_bx, c_by = ax, ay, rail_x, cy
        cand = present_route(
            route_orthogonal(
                c_ax,
                c_ay,
                a_side,
                c_bx,
                c_by,
                b_side,
                obs,
                bounds=bounds,
                lanes=lanes,
                foreign_paths=foreign_paths,
                foreign_pins=foreign_pins,
                y_bounds=y_bounds,
            )
        )
        cand = _simplify_ladder_rail_approach(
            sheet,
            catalog,
            wire,
            cand,
            rail_at_start=rail_at_start,
            rail_x=rail_x,
            rail_top=rail_top,
            rail_bot=rail_bot,
            a_side=a_side,
            b_side=b_side,
            walls=walls,
            body_walls=body_walls,
            obs=obs,
            base_aabbs=base_aabbs,
            is_power_pair=is_power_pair,
            foreign_paths=foreign_paths,
            foreign_pins=foreign_pins,
        )
        sc = _score(cand)
        if sc[:6] < default_score[:6] and sc < best_score:
            best = cand
            best_score = sc
        if sc[:6] == (0, 0, 0, 0, 0, 0):
            clean_found += 1
            if clean_found >= 4:
                break
    return best


def route_wire(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    extra_obstacles: list[Rect] | None = None,
    project: Project | None = None,
    lanes: list[Rect] | None = None,
    foreign_paths: list[list[Point]] | None = None,
    same_paths: list[list[Point]] | None = None,
    foreign_pins: list[tuple[float, float]] | None = None,
    *,
    check_terminal: bool = True,
    _ctx: _SheetRouteCtx | None = None,
) -> list[Point]:
    ax, ay, a_side, bx, by, b_side = wire_ends(sheet, catalog, wire, project)
    # A stored diagonal (the old midpoint fallback) is not a route.
    if wire.points:
        stored = [Point(x=ax, y=ay), *list(wire.points), Point(x=bx, y=by)]
        if _orthogonal(stored):
            return stored
    phased = _phase_link_route(sheet, catalog, wire, ax, ay, a_side, bx, by, b_side)
    if phased is not None and not _crosses_foreign(phased, lanes):
        return present_route(phased)
    bused = _rotated_bus_route(sheet, catalog, wire, ax, ay, a_side, bx, by, b_side)
    if bused is not None and not _crosses_foreign(bused, lanes):
        return present_route(bused)
    y_bounds = _ctx.rail_y_bounds if _ctx is not None else _iec_rail_y_bounds(sheet, project)
    is_io = _ctx.is_io if _ctx is not None else is_io_sheet(sheet)
    is_gen_io = _ctx.is_gen_io if _ctx is not None else is_generated_io_sheet(sheet)
    if is_io and not is_gen_io:
        from panelcad.core.geometry import manhattan_route

        if _ctx is not None:
            io_walls = [*_ctx.walls_08.values(), _ctx.title_rect]
            bounds = _ctx.work_bounds
        else:
            io_walls = sheet_obstacles(sheet, catalog, skip=set())
            wx, wy, ww, wh = working_rect(sheet)
            bounds = (wx, wy + 4.0, wx + ww, wy + wh - 2.0)
        if extra_obstacles:
            io_walls = [*io_walls, *extra_obstacles]
        clear_a = _open_stub(ax, ay, a_side, io_walls, 2.0 * STUB)
        clear_b = _open_stub(bx, by, b_side, io_walls, 2.0 * STUB)
        min_clear = min(clear_a, clear_b)
        facing_h = (a_side == "right" and b_side == "left" and bx > ax) or (
            a_side == "left" and b_side == "right" and ax > bx
        )
        facing_v = (a_side == "bottom" and b_side == "top" and by > ay) or (
            a_side == "top" and b_side == "bottom" and ay > by
        )
        can_wide_stub = min_clear >= 5.0 and (
            (not facing_h or abs(bx - ax) >= 12.0) and (not facing_v or abs(by - ay) >= 12.0)
        )
        for cand_stub in ((5.0, 2.0) if can_wide_stub else (2.0,)):
            naive = manhattan_route(ax, ay, a_side, bx, by, b_side, stub=cand_stub)
            if not (io_walls and path_hits_obstacles(naive, io_walls, skip_ends=True)):
                if not (lanes and runs_along_lanes(naive, lanes)):
                    snapped = _snap_clear_z_midpoint(
                        naive, a_side, b_side, io_walls, list(lanes or []), foreign_paths, bounds
                    )
                    snapped = _strip_interior_collinear(snapped, a_side, b_side, io_walls)
                    if (
                        not (foreign_pins and _hits_foreign_pins(snapped, foreign_pins))
                        and not (foreign_paths and touches_foreign(snapped, foreign_paths))
                    ):
                        return snapped
        io_stub = 2.0 if min_clear < 4.5 else (5.0 if min_clear < 10.0 else STUB)
        plain = route_orthogonal(
            ax,
            ay,
            a_side,
            bx,
            by,
            b_side,
            io_walls,
            bounds=bounds,
            stub=io_stub,
            foreign_paths=foreign_paths,
            same_paths=same_paths,
            foreign_pins=foreign_pins,
        )
        if lanes and runs_along_lanes(plain, lanes):
            return route_orthogonal(
                ax,
                ay,
                a_side,
                bx,
                by,
                b_side,
                io_walls,
                bounds=bounds,
                stub=io_stub,
                lanes=lanes,
                foreign_paths=foreign_paths,
                same_paths=same_paths,
                foreign_pins=foreign_pins,
            )
        return plain
    from panelcad.core.ladder import is_iec_column_sheet, is_ladder_sheet, ladder_route

    is_ladder = _ctx.is_ladder if _ctx is not None else is_ladder_sheet(sheet, project)
    is_iec_col = _ctx.is_iec_col if _ctx is not None else is_iec_column_sheet(sheet, project)
    if is_ladder or is_gen_io or is_iec_col:
        plain = ladder_route(ax, ay, bx, by)
        ends: set[str] = set()
        for end in (wire.frm, wire.to):
            try:
                ref, _pin = parse_pin_ref(end)
            except ValueError:
                ref = str(end).split(".")[0]
            if ref:
                ends.add(ref)
        if check_terminal and is_ladder and (
            _devs_have_category(_ctx.devs, ends, ("terminal",))
            if _ctx is not None
            else _terminal_end(sheet, catalog, ends)
        ):
            planned = _terminal_row_routes(sheet, catalog, project).get(wire.id)
            if planned is not None:
                return planned
        # A supply body on a rung is always walked around. Any other straight
        # rung that cuts a symbol (including terminal boxes or its own body) is
        # walked around too; only a phase lane stays on its pin.
        blocks = _ctx.supply_interiors if _ctx is not None else _supply_interiors(sheet, catalog)
        around = bool(blocks and path_hits_obstacles(plain, blocks, skip_ends=True))
        if _ctx is not None:
            walls = [r for cid, r in _ctx.walls_08.items() if cid not in ends]
            walls.append(_ctx.title_rect)
            body_walls = [r for cid, r in _ctx.walls_neg05.items() if cid not in ends]
            body_walls.append(_ctx.title_rect)
            is_power_pair = _devs_have_category(_ctx.devs, ends, ("protection.fuse", "power.transformer"))
            is_power_lane = _devs_have_category(
                _ctx.devs,
                ends,
                ("load.motor", "protection.overload", "switching.contactor", "connection.offpage"),
            )
            base_aabbs = _ctx.base_aabbs
        else:
            walls = sheet_obstacles(sheet, catalog, skip=ends)
            # Check strict symbol body interiors (pad=-0.5) so a horizontal bus sharing
            # a pin Y along a neighbor's top/bottom edge (e.g. IEC column branches) stays
            # straight instead of ducking through adjacent terminal labels.
            body_walls = sheet_obstacles(sheet, catalog, skip=ends, pad=-0.5)
            is_power_pair = _any_category(sheet, catalog, ends, ("protection.fuse", "power.transformer"))
            is_power_lane = _power_lane(sheet, catalog, ends)
            base_aabbs = None
        plain_hits_pins = bool(foreign_pins and _hits_foreign_pins(plain, foreign_pins, tol=1.05))
        plain_hits_foreign_path = bool(
            foreign_paths
            and not is_power_lane
            and (_touches_foreign(plain, foreign_paths) or shared_lane_length(plain, foreign_paths) > 0.5)
        )
        plain_outside_rails = bool(y_bounds is not None and not _in_y_corridor(plain, y_bounds))
        if len(plain) == 3:
            alt = [Point(x=ax, y=ay), Point(x=bx, y=ay), Point(x=bx, y=by)]
            # Only switch away from the default L-corner when it actually cuts
            # through a strict symbol interior (body_walls uses pad=-0.5 so
            # clean horizontal buses along contact tops stay unchanged), or hits
            # a foreign pin or foreign conductor or horizontal supply rail.
            plain_hits_foreign = bool(
                body_walls and path_hits_obstacles(plain, body_walls, skip_ends=False)
            )
            plain_hits_own = (
                not is_power_pair
                and _path_enters_own_body(sheet, catalog, wire, plain, base_aabbs=base_aabbs)
            )
            plain_hits_supply = around
            if (
                plain_hits_foreign
                or plain_hits_own
                or plain_hits_supply
                or plain_hits_pins
                or plain_hits_foreign_path
                or plain_outside_rails
            ):
                alt_hits_foreign = bool(
                    body_walls and path_hits_obstacles(alt, body_walls, skip_ends=False)
                )
                alt_hits_own = (
                    not is_power_pair
                    and _path_enters_own_body(sheet, catalog, wire, alt, base_aabbs=base_aabbs)
                )
                alt_hits_supply = bool(blocks and path_hits_obstacles(alt, blocks, skip_ends=True))
                alt_hits_pins = bool(foreign_pins and _hits_foreign_pins(alt, foreign_pins, tol=1.05))
                alt_hits_fpath = bool(
                    foreign_paths
                    and not is_power_lane
                    and (_touches_foreign(alt, foreign_paths) or shared_lane_length(alt, foreign_paths) > 0.5)
                )
                alt_outside_rails = bool(y_bounds is not None and not _in_y_corridor(alt, y_bounds))
                if (
                    not alt_hits_foreign
                    and not alt_hits_own
                    and not alt_hits_supply
                    and not alt_hits_pins
                    and not alt_hits_fpath
                    and not alt_outside_rails
                ):
                    plain = alt
                    around = False
                    plain_hits_pins = False
                    plain_hits_foreign_path = False
                    plain_outside_rails = False
        is_offpage_end = (
            _devs_have_category(_ctx.devs, ends, ("connection.offpage",))
            if _ctx is not None
            else _any_category(sheet, catalog, ends, ("connection.offpage",))
        )
        offpage_power_walk = False
        if (
            not around
            and (
                plain_hits_pins
                or plain_hits_foreign_path
                or plain_outside_rails
                or (
                    (not is_power_lane or (is_iec_col and is_offpage_end))
                    and (
                        (body_walls and path_hits_obstacles(plain, body_walls, skip_ends=True))
                        or (
                            is_ladder
                            and not is_power_pair
                            and _path_enters_own_body(sheet, catalog, wire, plain, base_aabbs=base_aabbs)
                        )
                    )
                )
            )
        ):
            around = True
            offpage_power_walk = bool(
                is_power_lane and is_iec_col and is_offpage_end and not plain_hits_pins and not plain_outside_rails
            )
        if around:
            # The wire's own symbol is not a wall above, so a far pin can jog
            # through that body on the way to the rail. Put the body back when
            # the straight run enters it or grazes a foreign pin.
            own_walls: list[Rect] = []
            for ref in ends:
                if _ctx is not None:
                    aabb = _ctx.base_aabbs.get(ref)
                    if aabb is None:
                        continue
                    wall = _ctx.walls_08.get(ref) or expand_rect(aabb, 0.8)
                    base_box = aabb
                else:
                    comp = next((item for item in sheet.components if item.id == ref), None)
                    if comp is None:
                        continue
                    wall = component_obstacle(sheet, catalog, comp)
                    base_box = component_obstacle(sheet, catalog, comp, pad=0.0)
                if (
                    plain_hits_pins
                    or plain_hits_foreign_path
                    or plain_outside_rails
                    or path_hits_obstacles(plain, [wall], skip_ends=True)
                    or path_hits_obstacles(plain, [_body_interior(base_box)], skip_ends=False)
                ):
                    own_walls.append(wall)
            if _ctx is not None:
                bounds = _ctx.work_bounds
            else:
                wx, wy, ww, wh = working_rect(sheet)
                bounds = (
                    (wx, y_bounds[0], wx + ww, y_bounds[1])
                    if y_bounds is not None
                    else (wx, wy + 4.0, wx + ww, wy + wh - 2.0)
                )
            obs = [*walls, *own_walls]
            ladder_rg = None
            if is_ladder:
                from panelcad.core.ladder import endpoint_is_rail, rail_geometry

                ladder_rg = rail_geometry(sheet, project)
                if ladder_rg is not None and ladder_rg.kind == "ladder":
                    b_x0, b_y0, b_x1, b_y1 = bounds
                    if min(ax, bx) >= ladder_rg.left - 0.1:
                        obs.append((b_x0 - 40.0, b_y0 - 40.0, ladder_rg.left - 0.4, b_y1 + 40.0))
                    if max(ax, bx) <= ladder_rg.right + 0.1:
                        obs.append((ladder_rg.right + 0.4, b_y0 - 40.0, b_x1 + 40.0, b_y1 + 40.0))
            routed = present_route(
                route_orthogonal(
                    ax,
                    ay,
                    a_side,
                    bx,
                    by,
                    b_side,
                    obs,
                    bounds=bounds,
                    lanes=lanes,
                    foreign_paths=foreign_paths,
                    foreign_pins=foreign_pins,
                    y_bounds=y_bounds,
                )
            )
            still_bad_pins = bool(foreign_pins and _hits_foreign_pins(routed, foreign_pins, tol=1.05))
            still_bad_foreign = bool(
                foreign_paths
                and (_touches_foreign(routed, foreign_paths) or shared_lane_length(routed, foreign_paths) > 0.5)
            )
            if still_bad_pins or still_bad_foreign:
                extra_pin_obs: list[Rect] = []
                if foreign_pins:
                    for px, py in foreign_pins:
                        if abs(px - ax) + abs(py - ay) > 1.5 and abs(px - bx) + abs(py - by) > 1.5:
                            extra_pin_obs.append((px - 1.35, py - 1.35, px + 1.35, py + 1.35))
                corridors = lanes if lanes is not None else (_lane_corridors(foreign_paths) if foreign_paths else None)
                retry = present_route(
                    route_orthogonal(
                        ax,
                        ay,
                        a_side,
                        bx,
                        by,
                        b_side,
                        [*obs, *extra_pin_obs],
                        bounds=bounds,
                        lanes=corridors,
                        foreign_paths=foreign_paths,
                        foreign_pins=foreign_pins,
                        y_bounds=y_bounds,
                    )
                )
                r_out = int(bool(y_bounds is not None and not _in_y_corridor(retry, y_bounds)))
                o_out = int(bool(y_bounds is not None and not _in_y_corridor(routed, y_bounds)))
                r_pins = int(bool(foreign_pins and _hits_foreign_pins(retry, foreign_pins, tol=1.05)))
                r_for = int(
                    bool(
                        foreign_paths
                        and (_touches_foreign(retry, foreign_paths) or shared_lane_length(retry, foreign_paths) > 0.5)
                    )
                )
                o_pins = int(still_bad_pins)
                o_for = int(still_bad_foreign)
                if (r_out, r_pins, r_for) < (o_out, o_pins, o_for):
                    routed = retry
            if ladder_rg is not None and ladder_rg.kind == "ladder":
                a_is_rail = endpoint_is_rail(sheet, wire.frm, project)
                b_is_rail = endpoint_is_rail(sheet, wire.to, project)
                if (a_is_rail ^ b_is_rail) and (
                    (wire.from_at is None) if a_is_rail else (wire.to_at is None)
                ):
                    routed = _reroute_sliding_ladder_rail(
                        sheet,
                        catalog,
                        wire,
                        routed,
                        project=project,
                        ax=ax,
                        ay=ay,
                        a_side=a_side,
                        bx=bx,
                        by=by,
                        b_side=b_side,
                        rail_at_start=a_is_rail,
                        rail_top=ladder_rg.top,
                        rail_bot=ladder_rg.bottom,
                        walls=walls,
                        body_walls=body_walls,
                        obs=obs,
                        bounds=bounds,
                        lanes=lanes,
                        foreign_paths=foreign_paths,
                        foreign_pins=foreign_pins,
                        y_bounds=y_bounds,
                        base_aabbs=base_aabbs,
                        is_power_pair=is_power_pair,
                        ctx=_ctx,
                    )
            if offpage_power_walk and body_walls:
                plain_hits = sum(
                    1 for wall in body_walls if path_hits_obstacles(plain, [wall], skip_ends=False)
                )
                routed_hits = sum(
                    1 for wall in body_walls if path_hits_obstacles(routed, [wall], skip_ends=False)
                )
                if routed_hits >= plain_hits:
                    return present_route(plain)
            return routed
        return present_route(plain)
    # Every symbol is an obstacle, including the two this wire lands on.
    # Stubs out of the pin are ignored (path_hits skip_ends); the body is not.
    if _ctx is not None:
        obstacles = [*_ctx.walls_08.values(), _ctx.title_rect]
        bounds = _ctx.work_bounds
    else:
        obstacles = sheet_obstacles(sheet, catalog, skip=set())
        wx, wy, ww, wh = working_rect(sheet)
        bounds = (
            (wx, y_bounds[0], wx + ww, y_bounds[1])
            if y_bounds is not None
            else (wx, wy + 4.0, wx + ww, wy + wh - 2.0)
        )
    if extra_obstacles:
        obstacles = [*obstacles, *extra_obstacles]
    # Keep a route that already clears other conductors. Only a wire that sits
    # on one of them is sent around that lane.
    plain = route_orthogonal(
        ax,
        ay,
        a_side,
        bx,
        by,
        b_side,
        obstacles,
        bounds=bounds,
        foreign_paths=foreign_paths,
        foreign_pins=foreign_pins,
        y_bounds=y_bounds,
    )
    if lanes and runs_along_lanes(plain, lanes):
        return route_orthogonal(
            ax,
            ay,
            a_side,
            bx,
            by,
            b_side,
            obstacles,
            bounds=bounds,
            lanes=lanes,
            foreign_paths=foreign_paths,
            foreign_pins=foreign_pins,
            y_bounds=y_bounds,
        )
    return plain


_ROUTE_CACHE: CountLRU[tuple, dict[str, list[Point]]] = CountLRU(sheet_cache_limit)
_IN_ROUTE = False


def clear_route_cache() -> None:
    global _IN_ROUTE
    _ROUTE_CACHE.clear()
    _IN_ROUTE = False


def _route_key(sheet: Sheet, project: Project | None, catalog: Catalog | None) -> tuple:
    """Same facts as the label cache, so a moved pin cannot reuse the previous trace."""

    if project is None or catalog is None:
        return (
            "bare",
            id(sheet),
            tuple(
                (comp.id, round(comp.x, 3), round(comp.y, 3), comp.rotation, bool(comp.mirror), round(comp.visual_scale(), 4))
                for comp in sheet.components
            ),
            tuple((wire.id, wire.frm, wire.to, len(wire.points or [])) for wire in sheet.wires),
        )
    from panelcad.render.label_avoid import drawing_key

    return ("route", drawing_key(project, catalog, sheet, ladder=False, sheet_no=0))


# Pin dots are drawn at 0.7 mm radius with a 0.45 mm wire stroke. A pulled run
# that sits on the symbol pad (0.8 mm) lands inside that dot. Keep the trace
# center at least this far from every pin so it does not read as a short.
PIN_KEEP_MM = 2.0


def pin_keepouts(sheet: Sheet, catalog: Catalog) -> list[Rect]:
    """Small boxes around connection dots. Pull must not drag a trace through them."""

    rects: list[Rect] = []
    for comp in sheet.components:
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        for pin in device.pins:
            wx, wy = pin_world(comp, pin)
            rects.append(
                (wx - PIN_KEEP_MM, wy - PIN_KEEP_MM, wx + PIN_KEEP_MM, wy + PIN_KEEP_MM)
            )
    return rects


def _straight_routes(
    sheet: Sheet, catalog: Catalog, project: Project | None = None
) -> dict[str, list[Point]]:
    prior: list[list[Point]] = []
    prior_keys: list[str] = []
    out: dict[str, list[Point]] = {}
    from panelcad.core.ladder import is_iec_column_sheet, is_ladder_sheet

    ctx = _build_route_ctx(sheet, catalog, project)
    hand_io = ctx.is_io and not ctx.is_gen_io
    skip_pull = (
        hand_io
        or is_layout_sheet(sheet)
        or is_ladder_sheet(sheet)
        or is_iec_column_sheet(sheet)
    )
    io_symbols = [*ctx.walls_08.values(), ctx.title_rect] if hand_io else []
    io_walls = [*io_symbols, *pin_keepouts(sheet, catalog)] if hand_io else []
    symbols = [] if skip_pull else [*ctx.walls_08.values(), ctx.title_rect]
    walls = [] if skip_pull else [*symbols, *pin_keepouts(sheet, catalog)]
    terminal_planned = (
        _terminal_row_routes(sheet, catalog, project)
        if ctx.is_ladder
        else {}
    )
    rail_planned: dict[str, list[Point]] = {}
    if hand_io or not skip_pull:
        from panelcad.core.net_rails import plan_net_rails

        rail_planned = dict(plan_net_rails(sheet, catalog, project).routes)
    manual_ids: set[str] = set(rail_planned)
    wire_keys: dict[str, str] = {}
    wire_sides: dict[str, tuple[Side, Side]] = {}
    need_foreign = not is_layout_sheet(sheet)
    elem_sheet = (ctx.is_ladder or ctx.is_iec_col) and not hand_io
    elem_symbols = [*ctx.walls_08.values(), ctx.title_rect] if elem_sheet else []
    elem_walls = [*elem_symbols, *pin_keepouts(sheet, catalog)] if elem_sheet else []
    all_sheet_pins: list[tuple[str, float, float]] = []
    wire_net_of: dict[str, str] = {}
    net_own_pins: dict[str, set[str]] = {}
    if need_foreign:
        from panelcad.render.io_ladder import io_pin_layout, is_io_module
        from panelcad.render.junctions import sheet_wire_nets

        wire_net_of = sheet_wire_nets(sheet)
        for w in sheet.wires:
            nid = wire_net_of.get(str(w.id), str(w.id))
            net_own_pins.setdefault(nid, set()).update((str(w.frm).strip(), str(w.to).strip()))
        for comp in sheet.components:
            dev = ctx.devs.get(comp.id)
            if dev is None:
                continue
            hidden = {str(pid) for pid in (comp.properties.get("hidden_pins") or [])}
            if hand_io and is_io_module(dev):
                laid = io_pin_layout(dev)
                sc = comp.visual_scale()
                for pid, (lx, ly) in laid.items():
                    if pid not in hidden:
                        all_sheet_pins.append((f"{comp.id}.{pid}", comp.x + lx * sc, comp.y + ly * sc))
            else:
                for pin in dev.pins:
                    if pin.id not in hidden:
                        px, py = pin_world(comp, pin)
                        all_sheet_pins.append((f"{comp.id}.{pin.id}", px, py))
    # Pre-seed common-potential rail routes so subsequent signal wires route around
    # rail trunks and drops without crossing or crowding them.
    for wire in sheet.wires:
        if wire.id not in rail_planned:
            continue
        key = _conductor_key(wire)
        pts = rail_planned[wire.id]
        wire_keys[wire.id] = key
        out[wire.id] = pts
        prior.append(pts)
        prior_keys.append(key)
        try:
            _ax, _ay, a_side, _bx, _by, b_side = wire_ends(sheet, catalog, wire, project)
            wire_sides[wire.id] = (a_side, b_side)
        except (KeyError, ValueError):
            pass
    # Route unblocked direct 0-bend rung/column wires before detoured wires so
    # detours (e.g. a bypassed contact wire hopping over an inline sibling) see
    # direct straight runs as foreign conductors and avoid crossing them.
    active_obs = io_symbols if hand_io else symbols

    def _is_direct_straight(w: Wire) -> bool:
        if w.points or w.id in terminal_planned:
            return False
        try:
            ax, ay, a_side, bx, by, b_side = wire_ends(sheet, catalog, w, project)
        except (KeyError, ValueError):
            return False
        horiz = abs(ay - by) <= 0.1 and (
            (a_side == "right" and b_side == "left" and bx > ax + 1.0)
            or (a_side == "left" and b_side == "right" and ax > bx + 1.0)
        )
        vert = abs(ax - bx) <= 0.1 and (
            (a_side == "bottom" and b_side == "top" and by > ay + 1.0)
            or (a_side == "top" and b_side == "bottom" and ay > by + 1.0)
        )
        if not (horiz or vert):
            return False
        cand = _ensure_stub_vertices([Point(x=ax, y=ay), Point(x=bx, y=by)], a_side, b_side, active_obs)
        return not path_hits_obstacles(cand, active_obs, skip_ends=True)

    remaining_wires = [w for w in sheet.wires if w.id not in rail_planned]
    if (hand_io or not skip_pull) and len(remaining_wires) >= 2:
        remaining_wires.sort(key=lambda w: 0 if _is_direct_straight(w) else 1)

    for wire in remaining_wires:
        key = _conductor_key(wire)
        net_key = wire_net_of.get(str(wire.id), key) if elem_sheet else key
        wire_keys[wire.id] = net_key
        foreign = (
            [path for path, prior_key in zip(prior, prior_keys) if prior_key != net_key]
            if need_foreign
            else []
        )
        same_net = (
            [path for path, prior_key in zip(prior, prior_keys) if prior_key == key]
            if hand_io
            else None
        )
        own_refs = net_own_pins.get(wire_net_of.get(str(wire.id), str(wire.id)), set())
        foreign_pins = (
            [(px, py) for ref, px, py in all_sheet_pins if ref not in own_refs]
            if need_foreign
            else None
        )
        if wire.id in terminal_planned:
            pts = terminal_planned[wire.id]
        else:
            pts = route_wire(
                sheet,
                catalog,
                wire,
                project=project,
                foreign_paths=foreign,
                same_paths=same_net,
                foreign_pins=foreign_pins,
                check_terminal=False,
                _ctx=ctx,
            )
        manual = False
        if wire.points and len(pts) >= 2 and _orthogonal(pts):
            manual = True
            manual_ids.add(wire.id)
        try:
            _ax, _ay, a_side, _bx, _by, b_side = wire_ends(sheet, catalog, wire, project)
            wire_sides[wire.id] = (a_side, b_side)
        except (KeyError, ValueError):
            pass
        if hand_io and not manual and foreign and _io_route_clashes(pts, foreign):
            pts = _io_shift_mid(pts, foreign)
        if hand_io and not manual and foreign and _io_route_clashes(pts, foreign):
            pulled = pull_path(pts, foreign, io_walls, keys=[""] * len(foreign), own=key)
            if _cuts_symbol(pulled, io_symbols) and not _cuts_symbol(pts, io_symbols):
                pulled = pts
            if _io_route_clashes(pulled, foreign):
                corridors = _lane_corridors(foreign)
                repaired = route_wire(
                    sheet,
                    catalog,
                    wire,
                    project=project,
                    lanes=corridors,
                    foreign_paths=foreign,
                    foreign_pins=foreign_pins,
                    check_terminal=False,
                    _ctx=ctx,
                )
                if (
                    not _cuts_symbol(repaired, io_symbols)
                    and not _io_route_clashes(repaired, foreign)
                ):
                    pts = repaired
                else:
                    pts = pulled
            else:
                pts = pulled
        if (
            not skip_pull
            and prior
            and not manual
            and (needs_separation(pts, foreign) or _touches_foreign(pts, foreign))
        ):
            pulled = pull_path(
                pts, prior, walls, keys=prior_keys, own=key, y_bounds=ctx.rail_y_bounds
            )
            # Moving off a shared lane through a symbol is worse than the share.
            if _cuts_symbol(pulled, symbols) and not _cuts_symbol(pts, symbols):
                pulled = pts
            if needs_separation(pulled, foreign) or _touches_foreign(pulled, foreign):
                # Detours only, so every earlier conductor can be a lane without
                # a grid search. A path that still sits on one is refused below.
                corridors = _lane_corridors(foreign)
                ax, ay, a_side, bx, by, b_side = wire_ends(sheet, catalog, wire, project)
                repaired = route_orthogonal(
                    ax,
                    ay,
                    a_side,
                    bx,
                    by,
                    b_side,
                    symbols,
                    bounds=ctx.work_bounds,
                    lanes=corridors,
                    allow_astar=False,
                    foreign_paths=foreign,
                    foreign_pins=foreign_pins,
                    y_bounds=ctx.rail_y_bounds,
                )
                if (
                    not _cuts_symbol(repaired, symbols)
                    and not needs_separation(repaired, foreign)
                    and not _touches_foreign(repaired, foreign)
                ):
                    pts = repaired
                else:
                    pts = pulled
            else:
                pts = pulled
        if (
            elem_sheet
            and prior
            and not manual
            and foreign
            and len(pts) >= 4
            and (_touches_foreign(pts, foreign) or shared_lane_length(pts, foreign) > 0.5)
        ):
            pulled = pull_path(
                pts, prior, elem_walls, keys=prior_keys, own=net_key, y_bounds=ctx.rail_y_bounds
            )
            if (
                not _cuts_symbol(pulled, elem_symbols)
                and _in_y_corridor(pulled, ctx.rail_y_bounds)
                and not (foreign_pins and _hits_foreign_pins(pulled, foreign_pins, tol=1.05))
                and not _touches_foreign(pulled, foreign)
                and shared_lane_length(pulled, foreign) <= 0.5
            ):
                pts = pulled
            elif _touches_foreign(pts, foreign) or shared_lane_length(pts, foreign) > 0.5:
                corridors = _lane_corridors(foreign)
                repaired = route_wire(
                    sheet,
                    catalog,
                    wire,
                    project=project,
                    lanes=corridors,
                    foreign_paths=foreign,
                    foreign_pins=foreign_pins,
                    check_terminal=False,
                    _ctx=ctx,
                )
                if (
                    not _cuts_symbol(repaired, elem_symbols)
                    and _in_y_corridor(repaired, ctx.rail_y_bounds)
                    and not (foreign_pins and _hits_foreign_pins(repaired, foreign_pins, tol=1.05))
                    and not _touches_foreign(repaired, foreign)
                    and shared_lane_length(repaired, foreign) <= 0.5
                ):
                    pts = repaired
        out[wire.id] = pts
        prior.append(pts)
        prior_keys.append(net_key)
    if (hand_io or not skip_pull) and len(out) >= 1:
        active_symbols = io_symbols if hand_io else symbols
        active_walls = io_walls if hand_io else walls
        _nudge_corridors(
            sheet,
            catalog,
            out,
            wire_keys=wire_keys,
            wire_sides=wire_sides,
            manual_ids=manual_ids,
            symbols=active_symbols,
            walls=active_walls,
            bounds=ctx.work_bounds,
            hand_io=hand_io,
            y_bounds=ctx.rail_y_bounds,
        )
    return out


def _move_interior_run(
    points: list[Point], seg_idx: int, kind: str, target: float
) -> list[Point]:
    out = _copy_pts(points)
    if kind == "h":
        out[seg_idx].y = target
        out[seg_idx + 1].y = target
    else:
        out[seg_idx].x = target
        out[seg_idx + 1].x = target
    return out


def _parallel_min_gap(
    kind: str,
    channel: float,
    lo: float,
    hi: float,
    others: list[list[Point]],
    *,
    min_overlap: float = 4.0,
) -> float:
    best = 1e9
    for path in others:
        for a, b in zip(path, path[1:]):
            okind = _seg_kind(a, b)
            if okind != kind:
                continue
            if kind == "h":
                olo, ohi = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
                och = (a.y + b.y) * 0.5
            else:
                olo, ohi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
                och = (a.x + b.x) * 0.5
            if min(hi, ohi) - max(lo, olo) >= min_overlap:
                d = abs(channel - och)
                if d < best:
                    best = d
    return best


def _min_seg_obstacle_dist(
    kind: str, channel: float, lo: float, hi: float, symbols: list[Rect]
) -> float:
    best = 1e9
    for rx0, ry0, rx1, ry1 in symbols:
        if kind == "h":
            if hi <= rx0 or lo >= rx1:
                continue
            d = (ry0 - channel) if channel <= ry0 else ((channel - ry1) if channel >= ry1 else 0.0)
        else:
            if hi <= ry0 or lo >= ry1:
                continue
            d = (rx0 - channel) if channel <= rx0 else ((channel - rx1) if channel >= rx1 else 0.0)
        if d < best:
            best = d
    return best


def _nudge_corridors(
    sheet: Sheet,
    catalog: Catalog,
    routes: dict[str, list[Point]],
    *,
    wire_keys: dict[str, str],
    wire_sides: dict[str, tuple[Side, Side]],
    manual_ids: set[str],
    symbols: list[Rect],
    walls: list[Rect],
    bounds: Rect,
    hand_io: bool,
    y_bounds: tuple[float, float] | None = None,
) -> None:
    """Snap interior runs onto 2.5 mm grid and open tight parallel pairs to 5.0 mm when free."""

    target_gap = 2.0 * GRID  # 5.0 mm preferred parallel spacing
    phase_ids = {w.id for w in sheet.wires if _phase_ends(sheet, catalog, w) is not None}

    def _try_move(
        wid: str,
        clean: list[Point],
        seg_idx: int,
        kind: str,
        target: float,
        a_side: Side,
        b_side: Side,
        foreign: list[list[Point]],
        same: list[list[Point]],
        base_cross: int,
    ) -> list[Point] | None:
        raw = _move_interior_run(clean, seg_idx, kind, target)
        simp = _clean_ortho_points(raw)
        if len(simp) > len(clean):
            return None
        if abs(simp[0].x - clean[0].x) > 1e-6 or abs(simp[0].y - clean[0].y) > 1e-6:
            return None
        if abs(simp[-1].x - clean[-1].x) > 1e-6 or abs(simp[-1].y - clean[-1].y) > 1e-6:
            return None
        if not _pin_exit_ok(simp, a_side, b_side) or not _on_page(simp, bounds):
            return None
        if not _in_y_corridor(simp, y_bounds):
            return None
        cand = _ensure_stub_vertices(simp, a_side, b_side, symbols)
        if path_hits_obstacles(cand, walls, skip_ends=True):
            return None
        if _cuts_symbol(cand, symbols):
            return None
        if foreign:
            if shared_lane_length(cand, foreign, min_len=0.5) > 0.05:
                return None
            if needs_separation(cand, foreign):
                return None
            if _touches_foreign(cand, foreign):
                return None
            if _count_crossings(cand, foreign) > base_cross:
                return None
        if same and any(
            shared_lane_length(cand, [sp], min_len=8.0) > 8.0 for sp in same
        ):
            return None
        return cand

    # Pass 1: Snap off-grid interior channels onto 2.5 mm grid.
    for wire in sheet.wires:
        wid = wire.id
        if wid in manual_ids or wid in phase_ids or wid not in wire_sides:
            continue
        pts = routes.get(wid)
        if not pts or len(pts) < 4:
            continue
        a_side, b_side = wire_sides[wid]
        if a_side in ("top", "bottom") and b_side in ("top", "bottom") and abs(pts[-1].y - pts[0].y) < 2.0 * STUB + 0.4:
            continue
        clean = _clean_ortho_points(pts)
        if len(clean) < 4:
            continue
        key = wire_keys.get(wid, "")
        foreign = [p for oid, p in routes.items() if oid != wid and wire_keys.get(oid, "") != key]
        same = [p for oid, p in routes.items() if oid != wid and wire_keys.get(oid, "") == key]
        for i in range(1, len(clean) - 2):
            a, b = clean[i], clean[i + 1]
            kind = _seg_kind(a, b)
            if not kind:
                continue
            ch = (a.y + b.y) * 0.5 if kind == "h" else (a.x + b.x) * 0.5
            nearest = round(ch / GRID) * GRID
            if abs(ch - nearest) <= 0.05:
                continue
            base_cross = _count_crossings(routes[wid], foreign)
            for target in (nearest, nearest - GRID, nearest + GRID):
                if abs(target - ch) > GRID + 0.05:
                    continue
                cand = _try_move(wid, clean, i, kind, target, a_side, b_side, foreign, same, base_cross)
                if cand is not None:
                    routes[wid] = cand
                    clean = _clean_ortho_points(cand)
                    break

    # Pass 2: Open tight parallel foreign corridors (< 5.0 mm) to 5.0 mm on grid when room exists.
    for _ in range(2):
        changed = False
        for wire in sheet.wires:
            wid = wire.id
            if wid in manual_ids or wid in phase_ids or wid not in wire_sides:
                continue
            pts = routes.get(wid)
            if not pts or len(pts) < 4:
                continue
            a_side, b_side = wire_sides[wid]
            if a_side in ("top", "bottom") and b_side in ("top", "bottom") and abs(pts[-1].y - pts[0].y) < 2.0 * STUB + 0.4:
                continue
            clean = _clean_ortho_points(pts)
            if len(clean) < 4:
                continue
            key = wire_keys.get(wid, "")
            foreign = [p for oid, p in routes.items() if oid != wid and wire_keys.get(oid, "") != key]
            if not foreign:
                continue
            same = [p for oid, p in routes.items() if oid != wid and wire_keys.get(oid, "") == key]
            for i in range(1, len(clean) - 2):
                a, b = clean[i], clean[i + 1]
                kind = _seg_kind(a, b)
                if not kind:
                    continue
                if kind == "h":
                    ch = (a.y + b.y) * 0.5
                    lo, hi = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
                else:
                    ch = (a.x + b.x) * 0.5
                    lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
                if hi - lo < 4.0:
                    continue
                cur_gap = _parallel_min_gap(kind, ch, lo, hi, foreign)
                if cur_gap >= target_gap - 0.05:
                    continue
                cur_obs = _min_seg_obstacle_dist(kind, ch, lo, hi, symbols)
                base_cross = _count_crossings(routes[wid], foreign)
                base_grid = round(ch / GRID) * GRID
                best_cand: list[Point] | None = None
                best_key: tuple[int, float, float] | None = None
                for step in (GRID, -GRID, 2.0 * GRID, -2.0 * GRID):
                    target = base_grid + step
                    if abs(target - ch) <= 0.05:
                        continue
                    new_gap = _parallel_min_gap(kind, target, lo, hi, foreign)
                    if new_gap <= cur_gap + 0.1:
                        continue
                    new_obs = _min_seg_obstacle_dist(kind, target, lo, hi, symbols)
                    if new_obs < min(2.2, cur_obs - 0.1):
                        continue
                    cand = _try_move(wid, clean, i, kind, target, a_side, b_side, foreign, same, base_cross)
                    if cand is None:
                        continue
                    reached = 0 if new_gap >= target_gap - 0.05 else 1
                    score = (reached, -min(new_gap, target_gap), abs(target - ch))
                    if best_key is None or score < best_key:
                        best_key = score
                        best_cand = cand
                if best_cand is not None:
                    routes[wid] = best_cand
                    clean = _clean_ortho_points(best_cand)
                    changed = True
                    break
        if not changed:
            break


def _touches_foreign(points: list[Point], others: list[list[Point]]) -> bool:
    """True when a real corner or endpoint of one route touches another route.

    The junction painter puts a dot there, so two unrelated numbers would read
    as tied together.
    """

    return touches_foreign(points, others)


def _io_route_clashes(points: list[Point], others: list[list[Point]]) -> bool:
    return needs_separation(points, others) or _touches_foreign(points, others)


def _io_shift_mid(points: list[Point], others: list[list[Point]]) -> list[Point]:
    """Move the middle jog of a packed I/O route off other numbers' runs.

    ``manhattan_route`` puts every jog at the midpoint between the two stubs,
    so neighbouring channels with staggered pins share one vertical (or
    horizontal) and get junction dots where they meet. Step the jog sideways on
    the 2.5 mm grid, inside the gap between the stubs, until it is clear. The
    ends and stubs stay on their pins. No clear slot keeps the route as it was.
    """

    clean = _clean_ortho_points(points)
    if len(clean) != 4:
        return points
    a, m1, m2, b = clean
    vertical = abs(m1.x - m2.x) <= 0.01 and abs(a.y - m1.y) <= 0.01 and abs(m2.y - b.y) <= 0.01
    horizontal = abs(m1.y - m2.y) <= 0.01 and abs(a.x - m1.x) <= 0.01 and abs(m2.x - b.x) <= 0.01
    if not (vertical or horizontal):
        return points
    lo, hi = (min(a.x, b.x) + 2.0, max(a.x, b.x) - 2.0) if vertical else (min(a.y, b.y) + 2.0, max(a.y, b.y) - 2.0)
    mid = m1.x if vertical else m1.y
    base = round(mid / GRID) * GRID
    for step in (2.0 * GRID, GRID):
        k = 1
        while True:
            moved = False
            for sign in (1.0, -1.0):
                c = base + sign * k * step
                if not (lo + LANE_GAP <= c <= hi - LANE_GAP):
                    continue
                moved = True
                if vertical:
                    cand = [a, Point(x=c, y=a.y), Point(x=c, y=b.y), b]
                else:
                    cand = [a, Point(x=a.x, y=c), Point(x=b.x, y=c), b]
                if not _io_route_clashes(cand, others):
                    return cand
            if not moved:
                break
            k += 1
    return points


def _cuts_symbol(points: list[Point], walls: list[Rect]) -> bool:
    """True when the stroke runs through a symbol. A short pin stub does not count."""

    from panelcad.core.route import path_hits_obstacles

    return path_hits_obstacles(points, walls, skip_ends=True)


def _lane_corridors(paths: list[list[Point]]) -> list[Rect]:
    """Keep the next centerline a lane away from wires that are already drawn."""

    rects: list[Rect] = []
    for path in paths:
        rects.extend(path_as_obstacles(path, half=LANE_GAP, skip_stubs=True))
    return rects


def _crosses_foreign(points: list[Point], corridors: list[Rect] | None) -> bool:
    if not corridors:
        return False
    from panelcad.core.route import runs_along_lanes

    return runs_along_lanes(points, corridors)


def _conductor_key(wire: Wire) -> str:
    """Same number is one conductor. A blank number falls back to the net name."""

    number = str(wire.number or "").strip()
    if number:
        return number
    net = str(wire.net or wire.label or "").strip()
    return net or str(wire.id)


def _collapse_points(points: list[Point]) -> list[Point]:
    if not points:
        return points
    out = [points[0]]
    last_idx = len(points) - 1
    for idx in range(1, len(points)):
        point = points[idx]
        prev = out[-1]
        if abs(point.x - prev.x) < 0.05 and abs(point.y - prev.y) < 0.05:
            if idx == last_idx and len(out) >= 2:
                out[-1] = point
            continue
        out.append(point)
    return out


def _mirror_bands(
    x: float,
    y0: float,
    y1: float,
    mirrors: list[tuple[float, float, float, float]],
) -> list[list[tuple[float, float, float, float]]]:
    """Contact tables this vertical run actually crosses, merged when they stack."""

    lo, hi = (y0, y1) if y0 <= y1 else (y1, y0)
    hits = [
        box
        for box in mirrors
        if box[0] - 0.2 <= x <= box[2] + 0.2 and hi > box[1] + 0.05 and lo < box[3] - 0.05
    ]
    hits.sort(key=lambda box: box[1])
    bands: list[list[tuple[float, float, float, float]]] = []
    for box in hits:
        if bands and box[1] <= max(item[3] for item in bands[-1]) + 2.0:
            bands[-1].append(box)
        else:
            bands.append([box])
    return bands


def _detour_clear(
    x: float,
    side: float,
    y_out: float,
    y_back: float,
    obstacles: list[tuple[float, float, float, float]],
) -> bool:
    spans = (
        (min(x, side) - 0.15, y_out - 0.15, max(x, side) + 0.15, y_out + 0.15),
        (side - 0.15, min(y_out, y_back), side + 0.15, max(y_out, y_back)),
        (min(x, side) - 0.15, y_back - 0.15, max(x, side) + 0.15, y_back + 0.15),
    )
    return not any(boxes_overlap(span, obs, pad=0.2) for span in spans for obs in obstacles)


def _fit_table_detour(
    x: float,
    cursor_y: float,
    end_y: float,
    boxes: list[tuple[float, float, float, float]],
    obstacles: list[tuple[float, float, float, float]],
    *,
    downward: bool,
    x_lo: float,
    x_hi: float,
) -> tuple[float, float, float] | None:
    """Leave the drop, pass the table, and come back. None when no side is open."""

    top = min(box[1] for box in boxes)
    bot = max(box[3] for box in boxes)
    left = min(box[0] for box in boxes)
    right = max(box[2] for box in boxes)
    for gap in (1.0, 1.6, 2.4):
        if downward:
            y_out = top - gap
            y_back = bot + gap
            if y_out < cursor_y + 0.45:
                y_out = cursor_y + 0.55
            if y_back > end_y - 0.45:
                y_back = end_y - 0.55
            if y_back <= y_out + 0.8 or y_out > top - 0.45:
                continue
        else:
            y_out = bot + gap
            y_back = top - gap
            if y_out > cursor_y - 0.45:
                y_out = cursor_y - 0.55
            if y_back < end_y + 0.45:
                y_back = end_y + 0.55
            if y_back >= y_out - 0.8 or y_out < bot + 0.45:
                continue
        found: list[float] = []
        for extra in (1.2, 2.6, 4.5, 7.0):
            for side in (left - extra, right + extra):
                if side <= x_lo or side >= x_hi:
                    continue
                if _detour_clear(x, side, y_out, y_back, obstacles):
                    found.append(side)
            if found:
                side = min(found, key=lambda value: abs(value - x))
                return (y_out, side, y_back)
    return None


def _divert_vertical(
    start: Point,
    end: Point,
    mirrors: list[tuple[float, float, float, float]],
    obstacles: list[tuple[float, float, float, float]],
    *,
    x_lo: float,
    x_hi: float,
) -> list[Point]:
    bands = _mirror_bands(start.x, start.y, end.y, mirrors)
    if not bands:
        return [end]
    downward = end.y >= start.y
    if not downward:
        bands = list(reversed(bands))
    cursor_y = start.y
    points: list[Point] = []
    for boxes in bands:
        fitted = _fit_table_detour(
            start.x,
            cursor_y,
            end.y,
            boxes,
            obstacles,
            downward=downward,
            x_lo=x_lo,
            x_hi=x_hi,
        )
        if fitted is None:
            continue
        y_out, side, y_back = fitted
        if abs(y_out - cursor_y) > 0.05:
            points.append(Point(x=start.x, y=y_out))
        points.append(Point(x=side, y=y_out))
        points.append(Point(x=side, y=y_back))
        points.append(Point(x=start.x, y=y_back))
        cursor_y = y_back
    points.append(end)
    return points


def _divert_polyline(
    points: list[Point],
    mirrors: list[tuple[float, float, float, float]],
    obstacles: list[tuple[float, float, float, float]],
    *,
    x_lo: float,
    x_hi: float,
) -> list[Point]:
    if len(points) < 2:
        return points
    built = [points[0]]
    for nxt in points[1:]:
        prev = built[-1]
        if abs(prev.x - nxt.x) > 0.6:
            built.append(nxt)
            continue
        built.extend(
            _divert_vertical(prev, nxt, mirrors, obstacles, x_lo=x_lo, x_hi=x_hi)
        )
    return _collapse_points(built)


def _jog_around_mirrors(
    sheet: Sheet,
    catalog: Catalog,
    project: Project,
    routes: dict[str, list[Point]],
) -> dict[str, list[Point]]:
    """Step an IEC drop around a contact table that has to sit on that drop.

    The table stays in the coil's header column. A 20 mm table cannot also
    clear the drop and the next column's table, so the drop leaves the column
    centre for the height of the table and comes back.
    """

    from panelcad.render.xref import annotation_box, place_xref_labels

    try:
        placed = place_xref_labels(project, catalog, sheet, ladder=True)
    except (KeyError, ValueError, IndexError):
        return routes
    mirrors: list[tuple[float, float, float, float]] = []
    obstacles = [*sheet_obstacles(sheet, catalog), *pin_keepouts(sheet, catalog)]
    tx, ty, tw, th = title_block_rect(sheet)
    obstacles.append((tx, ty, tx + tw, ty + th))
    for ann, x, y, align in placed:
        box = annotation_box(ann, x, y, align)
        obstacles.append(box)
        if ann.kind == "mirror" and ann.mirror_rows:
            mirrors.append(box)
    if not mirrors:
        return routes
    wx, _wy, ww, _wh = working_rect(sheet)
    manual: set[str] = set()
    for wire in sheet.wires:
        pts = routes.get(wire.id)
        if wire.points and pts and len(pts) >= 2 and _orthogonal(pts):
            manual.add(wire.id)
    out: dict[str, list[Point]] = {}
    for wire_id, pts in routes.items():
        if wire_id in manual or len(pts) < 2:
            out[wire_id] = pts
            continue
        out[wire_id] = _divert_polyline(
            pts, mirrors, obstacles, x_lo=wx + 1.5, x_hi=wx + ww - 1.5
        )
    return out


def route_sheet_wires(
    sheet: Sheet,
    catalog: Catalog,
    project: Project | None = None,
) -> dict[str, list[Point]]:
    """Route around symbols, then pull stacked runs off earlier traces. Crossings stay.

    On an IEC column sheet, *project* lets a coil's return drop step around
    that coil's contact table. The placement call sees the straight drop, so
    a re-entry here returns those straight runs and does not jog again.
    """

    global _IN_ROUTE
    from panelcad.core.ladder import is_iec_column_sheet

    if _IN_ROUTE:
        return _straight_routes(sheet, catalog, project)
    key = _route_key(sheet, project, catalog)
    cached = _ROUTE_CACHE.get(key)
    if cached is not None:
        return cached
    straight = _straight_routes(sheet, catalog, project)
    routed = straight
    if project is not None and is_iec_column_sheet(sheet):
        _IN_ROUTE = True
        try:
            routed = _jog_around_mirrors(sheet, catalog, project, straight)
        finally:
            _IN_ROUTE = False
    _ROUTE_CACHE[key] = routed
    return routed
