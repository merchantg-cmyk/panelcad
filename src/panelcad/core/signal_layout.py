"""Port-aware signal-flow and pin-aligned placement for controller & I/O schematics.

Places PLC / controller / I/O anchors at the centre column (layer 0), input
chains upstream to the left (layers -1, -2, ...), power supplies leftmost,
output chains downstream to the right (layers +1, +2, ...), and unwired
ancillary devices in a clean right-hand column outside wire corridors.

Devices whose wired signal pins face backward are horizontally mirrored
(comp.mirror = True) when doing so strictly improves pin-facing direction,
and connected horizontal pairs are aligned onto exact pin-Y rungs.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Any

from panelcad.core.layout import is_generated_io_sheet, is_io_sheet, is_layout_sheet
from panelcad.core.models import Component, Device, PinDef, Sheet
from panelcad.core.pin_geometry import parse_pin_ref
from panelcad.core.route import GRID, Rect, component_aabb
from panelcad.library.catalog import Catalog
from panelcad.render.titleblock import title_block_rect, working_rect

_POWER_PIN_IDS = frozenset(
    {"lplus", "l+", "24v", "plus", "minus", "m", "com", "dcm", "c0", "c1", "pe", "gnd", "0v", "n", "l"}
)
_COMMON_PIN_IDS = frozenset(
    {"minus", "m", "com", "dcm", "0v", "gnd", "pe", "n", "x2", "a2"}
)
_RETURN_NETS = frozenset(
    {"0V", "COM", "GND", "PE", "DCM", "M", "L-", "DC-", "24V-", "0VDC", "COMMON"}
)
_SUPPLY_NETS = frozenset(
    {"24V", "+24V", "24VDC", "L+", "DC+", "120VAC", "24VAC", "L1"}
)


def _snap_grid(val: float, step: float = GRID) -> float:
    return round(val / step) * step


def _is_power_source(device: Device) -> bool:
    cat = (device.category or "").lower()
    return cat.startswith("power.supply") or cat.startswith("power.transformer")


def _is_controller_anchor(device: Device) -> bool:
    from panelcad.render.io_ladder import is_io_module

    cat = (device.category or "").lower()
    if cat.startswith("control.plc"):
        return True
    return is_io_module(device)


def _is_three_pole_power(device: Device) -> bool:
    tops = [p for p in device.pins if p.side == "top"]
    bots = [p for p in device.pins if p.side == "bottom"]
    if len(tops) >= 2 and len(bots) >= 2:
        return True
    cat = (device.category or "").lower()
    return len(tops) >= 2 and "motor" in cat


def _is_offpage(library_id: str) -> bool:
    return "connection.offpage" in (library_id or "").lower()


def _is_notes(device: Device) -> bool:
    return (device.category or "").lower().startswith("connection.notes")


def _comp_size(sheet: Sheet, catalog: Catalog, comp: Component, *, force_scale: float | None = None) -> tuple[float, float]:
    from panelcad.render.wiring import _symbol_size

    dev = catalog.get(comp.library_id)
    w, h = _symbol_size(sheet, catalog, comp, dev)
    s = comp.visual_scale() if force_scale is None else force_scale
    if int(comp.rotation or 0) % 180 != 0:
        return (h * s, w * s)
    return (w * s, h * s)


def _pin_local_offset(
    sheet: Sheet,
    catalog: Catalog,
    comp: Component,
    pin_id: str,
    *,
    mirror_override: bool | None = None,
    scale_override: float | None = None,
) -> tuple[float, float, str] | None:
    """Return (dx_from_box_left, dy_from_box_top, world_side) for a pin."""
    from panelcad.render.io_ladder import CARD_W, io_pin_layout, is_io_module
    from panelcad.render.sheet import resolve_pin

    dev = catalog.get(comp.library_id)
    s = comp.visual_scale() if scale_override is None else scale_override
    if is_io_sheet(sheet) and not is_generated_io_sheet(sheet) and is_io_module(dev):
        laid = io_pin_layout(dev)
        if pin_id not in laid:
            return None
        lx, ly = laid[pin_id]
        if ly < 1.0:
            side = "top"
        elif lx < 1.0:
            side = "left"
        elif lx >= CARD_W - 1.0:
            side = "right"
        else:
            side = "bottom"
        return (lx * s, ly * s, side)

    try:
        pin = resolve_pin(dev, comp, pin_id)
    except KeyError:
        return None
    mirror = bool(comp.mirror) if mirror_override is None else mirror_override
    w = float(dev.schematic_width) * s
    px = float(pin.x) * s
    py = float(pin.y) * s
    side = str(pin.side or "left")
    if mirror:
        px = w - px
        if side == "left":
            side = "right"
        elif side == "right":
            side = "left"
    return (px, py, side)


def _pin_def(device: Device, comp: Component, pin_id: str) -> PinDef | None:
    from panelcad.render.sheet import resolve_pin

    try:
        return resolve_pin(device, comp, pin_id)
    except KeyError:
        return None


def _is_power_pin(pin: PinDef | None, pin_id: str) -> bool:
    if pin is not None and pin.electrical == "power":
        return True
    return pin_id.lower() in _POWER_PIN_IDS


def _is_common_pin(pin: PinDef | None, pin_id: str) -> bool:
    return pin_id.lower() in _COMMON_PIN_IDS


def is_signal_flow_sheet(sheet: Sheet, catalog: Catalog) -> bool:
    """True when a freeform schematic sheet is a PLC/controller signal-flow page."""
    if sheet.kind != "schematic" or is_io_sheet(sheet) or is_layout_sheet(sheet):
        return False
    if len(sheet.components) < 2 or not sheet.wires:
        return False
    # Never hijack rail-wired ladder sheets.
    from panelcad.core.ladder import endpoint_is_rail

    if any(
        endpoint_is_rail(sheet, end)
        for wire in sheet.wires
        for end in (wire.frm, wire.to)
    ):
        return False
    anchors = 0
    for comp in sheet.components:
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        if _is_controller_anchor(dev):
            anchors += 1
    return anchors >= 1


def is_compact_io_signal_sheet(sheet: Sheet, catalog: Catalog) -> bool:
    """True when a hand-drawn I/O sheet has one small combo card that fits full-size devices."""
    from panelcad.render.io_ladder import io_channels, is_io_module

    if not (is_io_sheet(sheet) and not is_generated_io_sheet(sheet)):
        return False
    if not sheet.wires:
        return False
    # If any wire terminates on painted rails (+24V/0V), keep standard packed I/O layout.
    for wire in sheet.wires:
        if "." not in wire.frm or "." not in wire.to:
            return False
    modules: list[tuple[Component, Device]] = []
    field: list[tuple[Component, Device]] = []
    for comp in sheet.components:
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        if is_io_module(dev):
            modules.append((comp, dev))
        elif not _is_offpage(comp.library_id) and not _is_notes(dev):
            field.append((comp, dev))
    if len(modules) != 1 or not field:
        return False
    _mod_comp, mod_dev = modules[0]
    ins, outs, _pwr = io_channels(mod_dev)
    # Dense > 8-channel I/O cards (di16/do16/kv_b16) keep packed rung scaling.
    if max(len(ins), len(outs)) > 8 or not (ins and outs):
        return False
    # Check that full-size (scale=1.0) field devices fit vertically inside usable height.
    _wx, wy, _ww, wh = working_rect(sheet)
    _tx, ty, _tw, _th = title_block_rect(sheet)
    usable_h = min(wy + wh, ty) - wy - 32.0
    if max(float(dev.schematic_height) for _c, dev in field) > usable_h:
        return False
    # Ensure total heights of outputs/inputs won't overflow vertical space when layered.
    total_field_h = sum(float(dev.schematic_height) for _c, dev in field)
    return total_field_h <= usable_h * 2.4


def _set_box_left(comp: Component, box_left: float, width: float) -> None:
    if comp.mirror:
        comp.x = box_left + width
    else:
        comp.x = box_left


def _box_left(comp: Component, width: float) -> float:
    return (comp.x - width) if comp.mirror else comp.x


def _collect_edges(
    sheet: Sheet,
    catalog: Catalog,
    comp_by_id: dict[str, Component],
    dev_by_id: dict[str, Device],
    anchor_ids: set[str],
) -> tuple[
    list[tuple[str, str, str, str, str]],
    list[tuple[str, str, str, str, str]],
    list[tuple[str, str, str, str, str]],
    set[str],
]:
    """Classify wires into (directed_signal, undirected_signal, psu_feeds, wired_ids)."""
    from panelcad.render.io_ladder import io_pin_is_input, is_io_module

    directed: list[tuple[str, str, str, str, str]] = []
    undirected: list[tuple[str, str, str, str, str]] = []
    psu_feeds: list[tuple[str, str, str, str, str]] = []
    wired: set[str] = set()

    for wire in sheet.wires:
        try:
            a_id, a_pid = parse_pin_ref(wire.frm)
            b_id, b_pid = parse_pin_ref(wire.to)
        except ValueError:
            continue
        if a_id == b_id or a_id not in comp_by_id or b_id not in comp_by_id:
            continue
        wired.add(a_id)
        wired.add(b_id)
        a_comp, b_comp = comp_by_id[a_id], comp_by_id[b_id]
        a_dev, b_dev = dev_by_id[a_id], dev_by_id[b_id]
        a_pin = _pin_def(a_dev, a_comp, a_pid)
        b_pin = _pin_def(b_dev, b_comp, b_pid)
        a_off = _pin_local_offset(sheet, catalog, a_comp, a_pid, mirror_override=False)
        b_off = _pin_local_offset(sheet, catalog, b_comp, b_pid, mirror_override=False)
        if a_off is None or b_off is None:
            continue
        a_side = a_off[2]
        b_side = b_off[2]
        net_u = str(wire.net or "").strip().upper()

        # Skip pure common/return bus wires for topological signal layering.
        if net_u in _RETURN_NETS:
            continue
        if (_is_common_pin(a_pin, a_pid) and (_is_power_source(a_dev) or a_id in anchor_ids)) or (
            _is_common_pin(b_pin, b_pid) and (_is_power_source(b_dev) or b_id in anchor_ids)
        ):
            continue

        # Skip an I/O card's top power-supply pin feeding field switches (that's a power bus, not output flow).
        if (a_id in anchor_ids and a_side == "top" and _is_power_pin(a_pin, a_pid)) or (
            b_id in anchor_ids and b_side == "top" and _is_power_pin(b_pin, b_pid)
        ):
            continue

        # PSU positive/output supply feed: PSU is strictly upstream of whatever it feeds.
        if _is_power_source(a_dev) and not _is_power_source(b_dev):
            psu_feeds.append((a_id, a_pid, b_id, b_pid, net_u))
            continue
        if _is_power_source(b_dev) and not _is_power_source(a_dev):
            psu_feeds.append((b_id, b_pid, a_id, a_pid, net_u))
            continue

        # Anchor input/output classification from pin side or I/O channel role.
        if a_id in anchor_ids and b_id not in anchor_ids:
            is_in = io_pin_is_input(a_dev, a_pid) if is_io_module(a_dev) else None
            if is_in is True or (is_in is None and a_side == "left"):
                directed.append((b_id, b_pid, a_id, a_pid, net_u))
            elif is_in is False or (is_in is None and a_side == "right"):
                directed.append((a_id, a_pid, b_id, b_pid, net_u))
            else:
                undirected.append((a_id, a_pid, b_id, b_pid, net_u))
            continue
        if b_id in anchor_ids and a_id not in anchor_ids:
            is_in = io_pin_is_input(b_dev, b_pid) if is_io_module(b_dev) else None
            if is_in is True or (is_in is None and b_side == "left"):
                directed.append((a_id, a_pid, b_id, b_pid, net_u))
            elif is_in is False or (is_in is None and b_side == "right"):
                directed.append((b_id, b_pid, a_id, a_pid, net_u))
            else:
                undirected.append((a_id, a_pid, b_id, b_pid, net_u))
            continue

        # Non-anchor to non-anchor signal wire.
        if a_side == "right" and b_side == "left":
            directed.append((a_id, a_pid, b_id, b_pid, net_u))
        elif a_side == "left" and b_side == "right":
            directed.append((b_id, b_pid, a_id, a_pid, net_u))
        else:
            undirected.append((a_id, a_pid, b_id, b_pid, net_u))

    return directed, undirected, psu_feeds, wired


def _assign_layers(
    comp_by_id: dict[str, Component],
    dev_by_id: dict[str, Device],
    anchor_ids: set[str],
    directed: list[tuple[str, str, str, str, str]],
    undirected: list[tuple[str, str, str, str, str]],
    psu_feeds: list[tuple[str, str, str, str, str]],
    wired: set[str],
) -> tuple[dict[str, int], list[str]]:
    """Assign integer columns (anchor=0, inputs<0, outputs>0) and return (layers, ancillary_ids)."""
    layers: dict[str, int] = {aid: 0 for aid in anchor_ids}

    # Propagate backward for inputs and forward for outputs via BFS from anchor layer 0.
    in_adj: dict[str, list[str]] = {}
    out_adj: dict[str, list[str]] = {}
    for src, _sp, dst, _dp, _net in directed:
        out_adj.setdefault(src, []).append(dst)
        in_adj.setdefault(dst, []).append(src)
    undir_adj: dict[str, list[str]] = {}
    for u, _up, v, _vp, _net in undirected:
        undir_adj.setdefault(u, []).append(v)
        undir_adj.setdefault(v, []).append(u)

    # 1) Backward BFS from anchors along directed signal edges.
    q: deque[str] = deque(sorted(anchor_ids))
    while q:
        cur = q.popleft()
        cur_l = layers[cur]
        if cur_l > 0:
            continue
        for prev in sorted(in_adj.get(cur, ())):
            if prev in anchor_ids:
                continue
            want = cur_l - 1
            if prev not in layers or (layers[prev] < 0 and want < layers[prev] and want >= -5):
                layers[prev] = want
                q.append(prev)

    # 2) Forward BFS from anchors along directed signal edges.
    q = deque(sorted(anchor_ids))
    while q:
        cur = q.popleft()
        cur_l = layers[cur]
        if cur_l < 0:
            continue
        for nxt in sorted(out_adj.get(cur, ())):
            if nxt in anchor_ids:
                continue
            want = cur_l + 1
            if nxt not in layers or (layers[nxt] > 0 and want > layers[nxt] and want <= 5):
                layers[nxt] = want
                q.append(nxt)

    # 3) Propagate across same-side (unmirrored) signal links outward away from layer 0.
    for _ in range(8):
        progressed = False
        for u, v_list in sorted(undir_adj.items()):
            if u not in layers:
                continue
            ul = layers[u]
            for v in sorted(v_list):
                if v in layers:
                    continue
                if ul > 0:
                    layers[v] = ul + 1
                elif ul < 0:
                    layers[v] = ul - 1
                else:
                    cat = (dev_by_id[v].category or "").lower()
                    layers[v] = -1 if cat.startswith(("operator.switch", "operator.button", "protection")) else 1
                progressed = True
        # Also pick up directed edges whose one side just got layered.
        for src, _sp, dst, _dp, _net in directed:
            if src in layers and dst not in layers:
                layers[dst] = layers[src] + 1
                progressed = True
            elif dst in layers and src not in layers:
                layers[src] = layers[dst] - 1
                progressed = True
        if not progressed:
            break

    # 4) Place power supplies strictly to the left of everything they feed.
    for psu, _pp, target, _tp, _net in psu_feeds:
        target_l = layers.get(target, 0)
        want = min(target_l - 1, -1)
        if psu not in layers or want < layers[psu]:
            layers[psu] = want

    # 5) Place any remaining wired devices (e.g., connected only on power/return buses).
    for cid in sorted(wired):
        if cid in layers or cid not in dev_by_id:
            continue
        dev = dev_by_id[cid]
        if _is_power_source(dev):
            layers[cid] = min(layers.values(), default=0) - 1
        else:
            cat = (dev.category or "").lower()
            if cat.startswith(("operator.light", "load", "drive", "switching")) or "relay" in cat:
                layers[cid] = 1
            else:
                layers[cid] = -1

    # 6) Unwired ancillary devices go in a separate right-hand column.
    ancillary = [
        cid
        for cid in sorted(comp_by_id)
        if cid not in layers and not _is_offpage(comp_by_id[cid].library_id) and not _is_notes(dev_by_id[cid])
    ]
    return layers, ancillary


def _orient_signal_mirrors(
    sheet: Sheet,
    catalog: Catalog,
    comp_by_id: dict[str, Component],
    dev_by_id: dict[str, Device],
    anchor_ids: set[str],
    layers: dict[str, int],
    all_signal_edges: list[tuple[str, str, str, str, str]],
) -> None:
    """Flip comp.mirror when doing so strictly increases facing horizontal signal connections."""
    incident: dict[str, list[tuple[str, int]]] = {}
    for a_id, a_pid, b_id, b_pid, _net in all_signal_edges:
        if a_id not in layers or b_id not in layers:
            continue
        la, lb = layers[a_id], layers[b_id]
        if la == lb:
            continue
        incident.setdefault(a_id, []).append((a_pid, lb - la))
        incident.setdefault(b_id, []).append((b_pid, la - lb))

    # Never mirror a component that has wired top/bottom pins (e.g. 3-pole power phases L1/L2/L3).
    has_wired_tb: set[str] = set()
    for wire in sheet.wires:
        for end in (wire.frm, wire.to):
            try:
                cid, pid = parse_pin_ref(end)
            except ValueError:
                continue
            comp = comp_by_id.get(cid)
            if comp is None:
                continue
            off = _pin_local_offset(sheet, catalog, comp, pid, mirror_override=False)
            if off is not None and off[2] in ("top", "bottom"):
                has_wired_tb.add(cid)

    for cid, comp in comp_by_id.items():
        if cid in anchor_ids or cid not in layers or cid in has_wired_tb:
            continue
        dev = dev_by_id[cid]
        if int(comp.rotation or 0) != 0 or _is_power_source(dev):
            continue
        edges = incident.get(cid)
        if not edges:
            continue
        normal_ok = 0
        mirror_ok = 0
        for pid, delta_l in edges:
            want = "right" if delta_l > 0 else "left"
            off_n = _pin_local_offset(sheet, catalog, comp, pid, mirror_override=False)
            off_m = _pin_local_offset(sheet, catalog, comp, pid, mirror_override=True)
            if off_n is not None and off_n[2] == want:
                normal_ok += 1
            if off_m is not None and off_m[2] == want:
                mirror_ok += 1
        comp.mirror = mirror_ok > normal_ok


def _arrange_layered_sheet(
    sheet: Sheet,
    catalog: Catalog,
    *,
    is_io: bool,
    reset_scale: bool = False,
) -> int:
    """Core signal-flow + pin-Y-aligned placement engine for schematic & compact I/O sheets."""
    comp_by_id: dict[str, Component] = {}
    dev_by_id: dict[str, Device] = {}
    for comp in sheet.components:
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        comp_by_id[comp.id] = comp
        dev_by_id[comp.id] = dev

    anchor_ids = {cid for cid, dev in dev_by_id.items() if _is_controller_anchor(dev)}
    if not anchor_ids:
        return 0

    before_state = {
        cid: (comp.x, comp.y, bool(comp.mirror), comp.visual_scale())
        for cid, comp in comp_by_id.items()
    }

    if reset_scale:
        for cid, comp in comp_by_id.items():
            if not _is_offpage(comp.library_id):
                comp.scale = 1.0

    directed, undirected, psu_feeds, wired = _collect_edges(
        sheet, catalog, comp_by_id, dev_by_id, anchor_ids
    )
    layers, ancillary = _assign_layers(
        comp_by_id, dev_by_id, anchor_ids, directed, undirected, psu_feeds, wired
    )

    all_sig = [*directed, *undirected, *psu_feeds]
    _orient_signal_mirrors(sheet, catalog, comp_by_id, dev_by_id, anchor_ids, layers, all_sig)

    # Group wired components by layer column.
    col_order = sorted(set(layers.values()))
    cols: dict[int, list[str]] = {L: [] for L in col_order}
    for cid, L in layers.items():
        cols[L].append(cid)
    anc_layer = (max(col_order) + 1) if col_order else 1
    if ancillary:
        col_order.append(anc_layer)
        cols[anc_layer] = list(ancillary)

    # Measure column widths and heights.
    sizes: dict[str, tuple[float, float]] = {
        cid: _comp_size(sheet, catalog, comp) for cid, comp in comp_by_id.items()
    }
    col_w = {L: max(sizes[cid][0] for cid in cols[L]) for L in col_order}

    wx, wy, ww, wh = working_rect(sheet)
    _tx, ty, _tw, _th = title_block_rect(sheet)

    if is_io:
        from panelcad.render.io_ladder import LEFT_X, TOP_Y, io_bus_xs

        supply_x, zero_x = io_bus_xs()
        x_lo = max(LEFT_X + 2.0, supply_x + 14.5)
        x_hi = zero_x - 16.0
        y_top_min = TOP_Y + 13.0
    else:
        x_lo = wx + 10.0
        x_hi = wx + ww - 10.0
        y_top_min = wy + 35.0
    y_bot_max = min(wy + wh - 12.0, ty - 14.0)

    total_body_w = sum(col_w[L] for L in col_order)
    n_gaps = max(1, len(col_order) - 1)
    avail_w = x_hi - x_lo
    if len(col_order) > 1:
        raw_gutter = (avail_w - total_body_w) / float(n_gaps)
        gutter = max(15.0, min(32.5, math.floor(raw_gutter / GRID) * GRID))
        if total_body_w + gutter * n_gaps > avail_w:
            gutter = max(12.5, math.floor(((avail_w - total_body_w) / float(n_gaps)) / GRID) * GRID)
    else:
        gutter = 0.0

    used_w = total_body_w + gutter * max(0, len(col_order) - 1)
    slack_x = max(0.0, avail_w - used_w)
    start_x = _snap_grid(x_lo + min(20.0, slack_x * 0.35))

    col_left: dict[int, float] = {}
    cursor_x = start_x
    for L in col_order:
        col_left[L] = _snap_grid(cursor_x)
        cursor_x = col_left[L] + col_w[L] + gutter

    # Assign X positions (respecting comp.mirror so box left == col_left[L]).
    for L in col_order:
        for cid in cols[L]:
            comp = comp_by_id[cid]
            w, _h = sizes[cid]
            _set_box_left(comp, col_left[L], w)

    # Build adjacency map for exact pin-Y rung alignment.
    edge_pairs: list[tuple[str, str, str, str, bool]] = []
    for a_id, a_pid, b_id, b_pid, _net in directed + undirected:
        edge_pairs.append((a_id, a_pid, b_id, b_pid, True))
    for a_id, a_pid, b_id, b_pid, _net in psu_feeds:
        edge_pairs.append((a_id, a_pid, b_id, b_pid, False))

    placed_y: set[str] = set()
    v_gap = 16.0

    # Place anchor column (layer 0) first.
    anchor_col = sorted(cols.get(0, []), key=lambda cid: (before_state[cid][1], cid))
    ay = _snap_grid(y_top_min + (0.0 if is_io else 15.0))
    for cid in anchor_col:
        comp = comp_by_id[cid]
        comp.y = ay
        placed_y.add(cid)
        ay = _snap_grid(comp.y + sizes[cid][1] + v_gap)

    def _place_column_y(layer_idx: int) -> None:
        cids = cols.get(layer_idx, [])
        if not cids:
            return
        targets: dict[str, tuple[float, float]] = {}
        for cid in cids:
            comp = comp_by_id[cid]
            best_sig: list[tuple[int, float, float]] = []
            for a_id, a_pid, b_id, b_pid, is_sig in edge_pairs:
                if a_id == cid and b_id in placed_y:
                    my_pid, nbr_id, nbr_pid = a_pid, b_id, b_pid
                elif b_id == cid and a_id in placed_y:
                    my_pid, nbr_id, nbr_pid = b_pid, a_id, a_pid
                else:
                    continue
                nbr_comp = comp_by_id[nbr_id]
                my_off = _pin_local_offset(sheet, catalog, comp, my_pid)
                nbr_off = _pin_local_offset(sheet, catalog, nbr_comp, nbr_pid)
                if my_off is None or nbr_off is None:
                    continue
                nbr_py = nbr_comp.y + nbr_off[1]
                ideal_comp_y = nbr_py - my_off[1]
                # Prefer direct signal connections over power-feed edges, and topmost pin first.
                best_sig.append((0 if is_sig else 1, nbr_py, ideal_comp_y))
            if best_sig:
                best_sig.sort()
                _prio, pin_y, ideal_y = best_sig[0]
                targets[cid] = (pin_y, ideal_y)
            else:
                targets[cid] = (y_top_min + 20.0, _snap_grid(y_top_min))

        ordered = sorted(cids, key=lambda cid: (targets[cid][0], targets[cid][1], cid))
        # Place first device at its exact pin-aligned Y; subsequent devices stay pin-aligned
        # if they clear the previous symbol by v_gap, else stack cleanly below it.
        cur_bot: float | None = None
        for cid in ordered:
            comp = comp_by_id[cid]
            _pin_y, ideal_y = targets[cid]
            if cur_bot is None or ideal_y >= cur_bot + v_gap - 0.05:
                comp.y = ideal_y
            else:
                comp.y = _snap_grid(cur_bot + v_gap)
            cur_bot = comp.y + sizes[cid][1]
            placed_y.add(cid)

        # If bottom of this column exceeds y_bot_max, try tightening gaps down to 12 mm.
        last = comp_by_id[ordered[-1]]
        if last.y + sizes[ordered[-1]][1] > y_bot_max and len(ordered) > 1:
            tight_gap = 12.0
            cur_bot = None
            for cid in ordered:
                comp = comp_by_id[cid]
                _pin_y, ideal_y = targets[cid]
                if cur_bot is None or ideal_y >= cur_bot + tight_gap - 0.05:
                    comp.y = ideal_y
                else:
                    comp.y = _snap_grid(cur_bot + tight_gap)
                cur_bot = comp.y + sizes[cid][1]

    # Propagate outward from anchor layer 0: left first (-1, -2, ...), then right (+1, +2, ...).
    for L in sorted((lv for lv in col_order if lv < 0), reverse=True):
        _place_column_y(L)
    for L in sorted(lv for lv in col_order if lv > 0 and lv != anc_layer):
        _place_column_y(L)

    # Place unwired ancillary column cleanly on the right, smaller items above larger ones.
    if ancillary:
        anc_ordered = sorted(ancillary, key=lambda cid: (sizes[cid][1], cid))
        anchor_top = min((comp_by_id[cid].y for cid in anchor_col), default=y_top_min)
        cur_y = _snap_grid(anchor_top)
        for cid in anc_ordered:
            comp = comp_by_id[cid]
            comp.y = cur_y
            cur_y = _snap_grid(comp.y + sizes[cid][1] + 18.0)

    # Whole-diagram vertical shift so tags & top/bottom bus corridors fit inside [wy, ty].
    all_placed = [comp_by_id[cid] for L in col_order for cid in cols[L]]
    if all_placed:
        min_y = min(c.y for c in all_placed)
        max_y = max(c.y + sizes[c.id][1] for c in all_placed)
        # Keep >= 18 mm above topmost component for top tags + top bus corridor.
        min_allowed = wy + (18.0 if is_io else 22.0)
        dy = 0.0
        if min_y < min_allowed:
            dy = _snap_grid(min_allowed - min_y)
        if max_y + dy > y_bot_max:
            pull_up = _snap_grid((max_y + dy) - y_bot_max)
            dy -= min(pull_up, max(0.0, (min_y + dy) - (wy + 12.0)))
        if abs(dy) > 0.05:
            for c in all_placed:
                c.y += dy

    for w in sheet.wires:
        w.points = []

    moved = 0
    for cid, comp in comp_by_id.items():
        ox, oy, om, os_ = before_state[cid]
        if (
            abs(comp.x - ox) > 0.2
            or abs(comp.y - oy) > 0.2
            or bool(comp.mirror) != om
            or abs(comp.visual_scale() - os_) > 0.01
        ):
            moved += 1
    return moved


def align_phase_pins_x(sheet: Sheet, catalog: Catalog) -> int:
    """Align X positions of vertically stacked multi-pole phase devices without rescaling.

    Preserves each symbol's Y and scale=1.0 while eliminating horizontal phase-pin
    doglegs (e.g. 0.5 mm or 2.5 mm offsets between breaker, contactor, overload, motor).
    """
    from panelcad.core.power_layout import _chains, _is_phase_stack, _order_chain

    if sheet.kind != "schematic":
        return 0
    devices: dict[str, Device] = {}
    for comp in sheet.components:
        try:
            devices[comp.id] = catalog.get(comp.library_id)
        except KeyError:
            continue
    stacks = [c for c in sheet.components if c.id in devices and _is_phase_stack(devices[c.id], c)]
    if len(stacks) < 2:
        return 0
    chains = _chains(sheet, stacks, devices)
    moved = 0
    for group in chains:
        ordered = _order_chain(group, sheet, devices)
        if len(ordered) < 2:
            continue
        top_comp = ordered[0]
        top_dev = devices[top_comp.id]
        top_bots = sorted((p for p in top_dev.pins if p.side == "bottom"), key=lambda p: p.x)
        if not top_bots:
            continue
        ref_x = top_comp.x + float(top_bots[0].x) * top_comp.visual_scale()
        for comp in ordered[1:]:
            dev = devices[comp.id]
            tops = sorted((p for p in dev.pins if p.side == "top"), key=lambda p: p.x)
            if not tops:
                continue
            cur_x = comp.x + float(tops[0].x) * comp.visual_scale()
            dx = ref_x - cur_x
            if abs(dx) > 0.05:
                comp.x = round(comp.x + dx, 3)
                moved += 1
    if moved:
        for w in sheet.wires:
            w.points = []
    return moved


def arrange_signal_flow(sheet: Sheet, catalog: Catalog) -> int:
    """Arrange a PLC/controller schematic sheet in left-to-right pin-aligned signal flow."""
    if not is_signal_flow_sheet(sheet, catalog):
        return 0
    return _arrange_layered_sheet(sheet, catalog, is_io=False, reset_scale=False)


def arrange_io_signal_flow(sheet: Sheet, catalog: Catalog) -> dict[str, Any]:
    """Arrange a compact hand-drawn I/O sheet at full scale in left-to-right signal flow."""
    from panelcad.render.io_ladder import is_io_module

    moved = _arrange_layered_sheet(sheet, catalog, is_io=True, reset_scale=True)
    modules = sum(
        1 for c in sheet.components if is_io_module(catalog.get(c.library_id))
    )
    return {
        "modules": modules,
        "field": max(0, len(sheet.components) - modules),
        "scaled": 0,
        "moved": moved,
    }
