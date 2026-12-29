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
from panelcad.core.route import GRID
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


def _snap_up(val: float, step: float = GRID) -> float:
    return math.ceil((val - 1e-9) / step) * step


def _is_inline_contact(device: Device) -> bool:
    """Narrow horizontal operator/contact switch suitable for inline rung alignment."""
    if _is_power_source(device) or _is_controller_anchor(device):
        return False
    cat = (device.category or "").lower()
    lib = (device.library_id or "").lower()
    if not (
        cat.startswith(
            (
                "operator.pushbutton",
                "operator.switch",
                "operator.estop",
                "operator.selector",
                "operator.limit",
                "operator.button",
            )
        )
        or "contact" in cat
        or any(tok in lib for tok in ("pb_nc", "pb_no", "estop", "selector", "limit", "aux_no", "aux_nc"))
    ):
        return False
    if float(device.schematic_width) > 36.0:
        return False
    has_l = any(p.side == "left" for p in device.pins)
    has_r = any(p.side == "right" for p in device.pins)
    return has_l and has_r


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
    from panelcad.core.pin_geometry import resolve_pin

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
    from panelcad.core.pin_geometry import resolve_pin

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
            if cat.startswith("control.hmi"):
                layers[cid] = 0
            elif cat.startswith(("operator.light", "load", "drive", "switching")) or "relay" in cat:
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


def _out_of_bounds_count(
    sheet: Sheet,
    catalog: Catalog,
    comp_by_id: dict[str, Component],
) -> int:
    """Count components protruding outside working_rect or intersecting the title block."""
    wx, wy, ww, wh = working_rect(sheet)
    tx, ty, tw, th = title_block_rect(sheet)
    tol = 0.5
    count = 0
    for comp in comp_by_id.values():
        w, h = _comp_size(sheet, catalog, comp)
        x0 = _box_left(comp, w)
        y0 = float(comp.y)
        x1 = x0 + w
        y1 = y0 + h
        outside_work = (
            x0 < wx - tol
            or y0 < wy - tol
            or x1 > wx + ww + tol
            or y1 > wy + wh + tol
        )
        hits_title = (
            x0 < tx + tw - tol
            and x1 > tx + tol
            and y0 < ty + th - tol
            and y1 > ty + tol
        )
        if outside_work or hits_title:
            count += 1
    return count


def _arrange_layered_sheet(
    sheet: Sheet,
    catalog: Catalog,
    *,
    is_io: bool,
    reset_scale: bool = False,
    project: Any = None,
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

    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.render.wiring import clear_route_cache

    before_state = {
        cid: (comp.x, comp.y, bool(comp.mirror), comp.visual_scale(), comp.scale)
        for cid, comp in comp_by_id.items()
    }
    before_wire_points = [(w, list(w.points)) for w in sheet.wires]
    before_oob = _out_of_bounds_count(sheet, catalog, comp_by_id)
    clear_route_cache()
    before_q = sheet_quality(sheet, catalog, project=project)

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

    # Measure sizes after orientation/scale.
    sizes: dict[str, tuple[float, float]] = {
        cid: _comp_size(sheet, catalog, comp) for cid, comp in comp_by_id.items()
    }

    wx, wy, ww, wh = working_rect(sheet)
    _tx, ty, _tw, _th = title_block_rect(sheet)

    # ------------------------------------------------------------------
    # General inline rung alignment for closely-spaced input contacts:
    # When multiple horizontal operator contacts (e.g. STOP + START) feed
    # closely-spaced PLC inputs on the same anchor (pin pitch < symbol height),
    # stacking them vertically in layer -1 shoves the second switch way down
    # into a separate lower row off its rung. Instead, expand them inline on
    # the SAME horizontal rung in standard ladder order (E-Stop -> STOP -> START).
    # ------------------------------------------------------------------
    inline_group: set[str] = set()
    inline_anchor_target: tuple[str, str] | None = None
    if not is_io:
        from panelcad.core.cleanup import _rung_rank

        in_adj_sig: dict[str, list[str]] = {}
        anchor_pin_for: dict[str, tuple[str, str, float]] = {}
        for src, _sp, dst, dp, _net in directed:
            in_adj_sig.setdefault(dst, []).append(src)
            if dst in anchor_ids and src not in anchor_ids:
                off = _pin_local_offset(sheet, catalog, comp_by_id[dst], dp)
                if off is not None:
                    anchor_pin_for[src] = (dst, dp, off[1])

        layer_m1 = [cid for cid, lv in layers.items() if lv == -1]
        contacts_m1 = [
            cid
            for cid in layer_m1
            if _is_inline_contact(dev_by_id[cid]) and cid in anchor_pin_for
        ]
        # Group by the anchor they feed.
        by_anchor: dict[str, list[str]] = {}
        for cid in contacts_m1:
            by_anchor.setdefault(anchor_pin_for[cid][0], []).append(cid)
        for aid, c_list in sorted(by_anchor.items()):
            if len(c_list) < 2:
                continue
            pin_ys = [anchor_pin_for[c][2] for c in c_list]
            min_h = min(sizes[c][1] for c in c_list)
            if max(pin_ys) - min(pin_ys) >= min_h + 4.0:
                continue
            # Check horizontal width budget before expanding inline.
            extra_w = sum(sizes[c][0] for c in c_list[1:]) + 15.0 * (len(c_list) - 1)
            cur_cols_w = sum(
                max(sizes[cid][0] for cid, lv in layers.items() if lv == L)
                for L in set(layers.values())
            )
            if cur_cols_w + extra_w + 15.0 * len(set(layers.values())) > (ww - 24.0):
                continue

            # Order left-to-right: standard contact rank (E-Stop/STOP NC < START NO),
            # chained contacts left of leaf contacts, then top-to-bottom anchor pin.
            def _has_non_psu_upstream(cid: str) -> bool:
                return any(
                    not _is_power_source(dev_by_id[u]) for u in in_adj_sig.get(cid, ()) if u in dev_by_id
                )

            ordered_c = sorted(
                c_list,
                key=lambda cid: (
                    _rung_rank(dev_by_id[cid].library_id),
                    0 if _has_non_psu_upstream(cid) else 1,
                    anchor_pin_for[cid][2],
                    cid,
                ),
            )
            # Assign rightmost contact layer -1, next -2, etc., shifting each contact's
            # upstream non-PSU chain by the same delta so series pairs stay adjacent.
            n_c = len(ordered_c)
            for idx_c, cid in enumerate(ordered_c):
                new_layer = -(n_c - idx_c)
                delta = new_layer - layers[cid]
                # Collect cid and its upstream non-PSU chain.
                chain = [cid]
                q_up: deque[str] = deque([cid])
                seen_up = {cid}
                while q_up:
                    cur = q_up.popleft()
                    for prev in in_adj_sig.get(cur, ()):
                        if prev in seen_up or prev in anchor_ids or prev not in layers:
                            continue
                        if _is_power_source(dev_by_id[prev]):
                            continue
                        seen_up.add(prev)
                        chain.append(prev)
                        q_up.append(prev)
                for member in chain:
                    layers[member] = layers[member] + delta
                    inline_group.add(member)
            # Align the inline rung onto the rightmost contact's anchor pin so it runs
            # 0-bend straight into the PLC while earlier contacts step cleanly over it.
            rightmost = ordered_c[-1]
            inline_anchor_target = (anchor_pin_for[rightmost][0], anchor_pin_for[rightmost][1])
            # Keep power supplies strictly left of the shifted input columns.
            min_non_psu = min(
                (lv for cid, lv in layers.items() if not _is_power_source(dev_by_id[cid])),
                default=0,
            )
            for cid in list(layers):
                if _is_power_source(dev_by_id[cid]) and layers[cid] >= min_non_psu:
                    layers[cid] = min_non_psu - 1
            break

    # ------------------------------------------------------------------
    # Top-band power supply detection (general):
    # On schematic signal-flow pages with a PSU feeding a common return net
    # (0V/COM/GND) to at least one downstream load right of the controller,
    # seat the PSU in a top-left supply band above the control rungs so its
    # + feeds the left vertical 24V rail and its - feeds the top 0V trunk to
    # the right vertical 0V rail without wrapping back across the bottom.
    # ------------------------------------------------------------------
    psu_ids = [cid for cid in sorted(layers) if _is_power_source(dev_by_id[cid])]
    has_right_return_load = False
    anchor_stacked_pwr = False
    if not is_io and psu_ids:
        psu_set = set(psu_ids)
        anchor_sup_ys: dict[str, list[float]] = {}
        anchor_ret_ys: dict[str, list[float]] = {}
        for wire in sheet.wires:
            try:
                a_id, a_pid = parse_pin_ref(wire.frm)
                b_id, b_pid = parse_pin_ref(wire.to)
            except ValueError:
                continue
            if a_id not in dev_by_id or b_id not in dev_by_id:
                continue
            net_u = str(wire.net or wire.number or "").strip().upper()
            if net_u in _RETURN_NETS:
                if (a_id in psu_set and layers.get(b_id, 0) > 0) or (
                    b_id in psu_set and layers.get(a_id, 0) > 0
                ):
                    has_right_return_load = True
                for aid_c, apid_c in ((a_id, a_pid), (b_id, b_pid)):
                    if aid_c in anchor_ids:
                        off = _pin_local_offset(sheet, catalog, comp_by_id[aid_c], apid_c)
                        if off is not None and off[2] == "left":
                            anchor_ret_ys.setdefault(aid_c, []).append(off[1])
            elif net_u in _SUPPLY_NETS:
                for aid_c, apid_c in ((a_id, a_pid), (b_id, b_pid)):
                    if aid_c in anchor_ids:
                        off = _pin_local_offset(sheet, catalog, comp_by_id[aid_c], apid_c)
                        if off is not None and off[2] == "left":
                            anchor_sup_ys.setdefault(aid_c, []).append(off[1])
        for aid_c, s_ys in anchor_sup_ys.items():
            r_ys = anchor_ret_ys.get(aid_c) or []
            if any(sy < ry - 1.0 for sy in s_ys for ry in r_ys):
                anchor_stacked_pwr = True

    top_band_psu = (not is_io) and bool(psu_ids) and has_right_return_load

    # Group wired components by layer column (excluding top-band PSUs from rung columns).
    rung_layers = {cid: lv for cid, lv in layers.items() if not (top_band_psu and cid in psu_ids)}
    col_order = sorted(set(rung_layers.values()))
    cols: dict[int, list[str]] = {L: [] for L in col_order}
    for cid, L in rung_layers.items():
        cols[L].append(cid)

    # Measure column widths for wired rung columns.
    col_w = {L: max(sizes[cid][0] for cid in cols[L]) for L in col_order}

    # Partition ancillary devices on top-band PSU sheets into narrow spares that can sit
    # right of the 0V return rail vs wide spares (e.g. HMIs) parked in a lower spare row.
    narrow_anc = [cid for cid in ancillary if sizes[cid][0] <= 36.0] if top_band_psu else []
    wide_anc = [cid for cid in ancillary if sizes[cid][0] > 36.0] if top_band_psu else []

    if is_io:
        from panelcad.render.io_ladder import LEFT_X, TOP_Y, io_bus_xs

        supply_x, zero_x = io_bus_xs()
        x_lo = max(LEFT_X + 2.0, supply_x + 14.5)
        x_hi = zero_x - 16.0
        y_top_min = TOP_Y + 13.0
    elif top_band_psu:
        psu_left = _snap_grid(wx + 12.5)
        psu_w_max = max(sizes[cid][0] for cid in psu_ids)
        # Reserve clean left vertical supply-rail gutter right of PSU.
        rail_gutter = 32.5 if anchor_stacked_pwr else (17.5 if narrow_anc else 20.0)
        x_lo = _snap_up(psu_left + psu_w_max + rail_gutter)
        x_hi = wx + ww - 22.5  # Reserve room on right for vertical 0V return rail.
        if narrow_anc:
            narrow_w = max(sizes[cid][0] for cid in narrow_anc)
            # Reserve right-of-rail spare column when wired columns still fit comfortably.
            reserved_x_hi = math.floor((wx + ww - 6.0 - narrow_w - 15.0) / GRID) * GRID
            wired_min_w = sum(col_w[L] for L in col_order) + 15.0 * max(0, len(col_order) - 1)
            if reserved_x_hi - x_lo >= wired_min_w:
                x_hi = min(x_hi, reserved_x_hi)
        y_top_min = wy + 60.0
    else:
        x_lo = wx + 10.0
        x_hi = wx + ww - 10.0
        y_top_min = wy + 35.0
    y_bot_max = min(wy + wh - 12.0, ty - 14.0)

    # When not top_band_psu and ancillary exists, keep ancillary as a rightmost column.
    anc_layer = (max(col_order) + 1) if col_order else 1
    anc_inline_col = bool(ancillary) and not top_band_psu
    if anc_inline_col:
        col_order.append(anc_layer)
        cols[anc_layer] = list(ancillary)
        col_w[anc_layer] = max(sizes[cid][0] for cid in ancillary)

    total_body_w = sum(col_w[L] for L in col_order)
    n_gaps = max(1, len(col_order) - 1)
    avail_w = x_hi - x_lo
    # When inline contacts precede the anchor, give the gutter before layer 0 >= 27.5 mm
    # (when sheet width permits) so the bypassed contact wire, PLC 0V drop, and input
    # wire labels keep generous breathing room even under layout perturbations.
    anchor_pre_gutter = 27.5 if (inline_group and -1 in cols and 0 in cols) else 0.0
    if len(col_order) > 1:
        if top_band_psu:
            base_cap = 20.0
            extra_pre = max(0.0, anchor_pre_gutter - 15.0)
            raw_gutter = (avail_w - total_body_w - max(0.0, anchor_pre_gutter - base_cap)) / float(n_gaps)
            gutter = max(12.5, min(base_cap, math.floor(raw_gutter / GRID) * GRID))
            # Re-solve gutter cleanly when anchor_pre_gutter > gutter.
            if total_body_w + gutter * n_gaps + max(0.0, anchor_pre_gutter - gutter) > avail_w:
                rem = avail_w - total_body_w - anchor_pre_gutter
                if n_gaps > 1 and rem >= 15.0 * (n_gaps - 1):
                    gutter = max(15.0, min(base_cap, math.floor((rem / float(n_gaps - 1)) / GRID) * GRID))
                else:
                    anchor_pre_gutter = min(anchor_pre_gutter, 20.0)
                    gutter = max(12.5, math.floor(((avail_w - total_body_w - max(0.0, anchor_pre_gutter - 15.0)) / float(n_gaps)) / GRID) * GRID)
        else:
            extra_pre = max(0.0, anchor_pre_gutter - 15.0)
            raw_gutter = (avail_w - total_body_w - extra_pre) / float(n_gaps)
            gutter = max(15.0, min(32.5, math.floor(raw_gutter / GRID) * GRID))
        if total_body_w + gutter * n_gaps + max(0.0, anchor_pre_gutter - gutter) > avail_w:
            gutter = max(12.5, math.floor(((avail_w - total_body_w) / float(n_gaps)) / GRID) * GRID)
            anchor_pre_gutter = min(anchor_pre_gutter, max(gutter, avail_w - total_body_w - gutter * (n_gaps - 1)))
    else:
        gutter = 0.0

    def _gap_after(layer_idx: int) -> float:
        if layer_idx == -1 and anchor_pre_gutter > gutter:
            return anchor_pre_gutter
        return gutter

    gap_after: dict[int, float] = {L: _gap_after(L) for L in col_order[:-1]}
    if (not top_band_psu) and (not is_io) and len(col_order) > 1:
        from panelcad.render.wire_labels import MARK_SIZE, _text_w

        # Widen wired inter-layer gutters when descriptive wire marks exceed the
        # uniform gutter, borrowing from unused sheet slack and unwired spare gaps.
        layer_of = {cid: L for L in col_order for cid in cols[L]}
        gap_max_w: dict[int, float] = {}
        gap_wired: dict[int, bool] = {}
        idx_of = {L: i for i, L in enumerate(col_order)}
        for wire in sheet.wires:
            try:
                a_id, _ = parse_pin_ref(wire.frm)
                b_id, _ = parse_pin_ref(wire.to)
            except ValueError:
                continue
            la = layer_of.get(a_id)
            lb = layer_of.get(b_id)
            if la is None or lb is None or la == lb:
                continue
            ia, ib = idx_of[la], idx_of[lb]
            if abs(ia - ib) != 1:
                continue
            left_layer = col_order[min(ia, ib)]
            gap_wired[left_layer] = True
            mark = str(wire.drawn_mark(ladder=False) or "").strip()
            if mark:
                lw = _text_w(mark, MARK_SIZE)
                if lw > gap_max_w.get(left_layer, 0.0):
                    gap_max_w[left_layer] = lw

        needy = [
            (gap_max_w[L], L)
            for L in col_order[:-1]
            if gap_max_w.get(L, 0.0) > gap_after[L] - 2.0
        ]
        if needy:
            needy.sort(reverse=True)
            # Only shrink an unwired ancillary gap when wired gaps need the room.
            if anc_inline_col and len(col_order) >= 2:
                anc_prev = col_order[-2]
                if not gap_wired.get(anc_prev, False) and gap_after[anc_prev] > 15.0:
                    gap_after[anc_prev] = 15.0
            free_w = max(0.0, avail_w - total_body_w - sum(gap_after.values()))
            free_grid = math.floor(free_w / GRID) * GRID
            for max_w, L in needy:
                if free_grid < GRID:
                    break
                want = min(50.0, _snap_up(max_w + 15.0))
                need = max(0.0, want - gap_after[L])
                add = min(free_grid, need)
                if add >= GRID:
                    gap_after[L] += add
                    free_grid -= add

    used_w = total_body_w + sum(gap_after[L] for L in col_order[:-1])
    slack_x = max(0.0, avail_w - used_w)
    if top_band_psu:
        start_x = _snap_grid(x_lo)
    else:
        start_x = _snap_grid(x_lo + min(20.0, slack_x * 0.35))

    col_left: dict[int, float] = {}
    cursor_x = start_x
    for L in col_order:
        col_left[L] = _snap_grid(cursor_x)
        cursor_x = col_left[L] + col_w[L] + gap_after.get(L, 0.0)

    # Assign X positions (respecting comp.mirror so box left == col_left[L]).
    for L in col_order:
        for cid in cols[L]:
            comp = comp_by_id[cid]
            w, _h = sizes[cid]
            _set_box_left(comp, col_left[L], w)

    # Place top-band PSUs cleanly at top-left, snapping minus pin onto 2.5 mm grid.
    placed_y: set[str] = set()
    psu_bottom_max = wy + 22.0
    target_minus_y = _snap_grid(wy + 37.5)
    if top_band_psu:
        psu_left = _snap_grid(wx + 12.5)
        for idx_p, cid in enumerate(psu_ids):
            comp = comp_by_id[cid]
            w, h = sizes[cid]
            _set_box_left(comp, psu_left, w)
            dev = dev_by_id[cid]
            minus_pin = next(
                (
                    p
                    for p in dev.pins
                    if p.side == "right" and p.id.lower() in ("minus", "m", "com", "0v")
                ),
                None,
            ) or next(
                (p for p in dev.pins if p.id.lower() in ("minus", "m", "com", "0v")),
                None,
            )
            if idx_p == 0 and minus_pin is not None:
                comp.y = target_minus_y - float(minus_pin.y) * comp.visual_scale()
            else:
                comp.y = _snap_up(psu_bottom_max + 10.0)
            psu_bottom_max = max(psu_bottom_max, comp.y + h)
            placed_y.add(cid)

    # Build adjacency map for exact pin-Y rung alignment.
    edge_pairs: list[tuple[str, str, str, str, bool]] = []
    for a_id, a_pid, b_id, b_pid, _net in directed + undirected:
        edge_pairs.append((a_id, a_pid, b_id, b_pid, True))
    for a_id, a_pid, b_id, b_pid, _net in psu_feeds:
        edge_pairs.append((a_id, a_pid, b_id, b_pid, False))

    v_gap = 16.0

    # Place anchor column (layer 0) first.
    anchor_col = sorted(cols.get(0, []), key=lambda cid: (before_state[cid][1], cid))
    if top_band_psu:
        ay = _snap_up(psu_bottom_max + 7.5)
    else:
        ay = _snap_grid(y_top_min + (0.0 if is_io else 15.0))
    for cid in anchor_col:
        comp = comp_by_id[cid]
        comp.y = ay
        placed_y.add(cid)
        ay = _snap_grid(comp.y + sizes[cid][1] + v_gap)

    inline_rung_y: float | None = None
    if inline_anchor_target is not None:
        t_aid, t_apid = inline_anchor_target
        t_off = _pin_local_offset(sheet, catalog, comp_by_id[t_aid], t_apid)
        if t_off is not None:
            inline_rung_y = comp_by_id[t_aid].y + t_off[1]

    def _place_column_y(layer_idx: int) -> None:
        cids = cols.get(layer_idx, [])
        if not cids:
            return
        targets: dict[str, tuple[float, float]] = {}
        for cid in cids:
            comp = comp_by_id[cid]
            # Inline-rung contacts share one horizontal pin line with no separate lower device.
            if cid in inline_group and inline_rung_y is not None:
                dev = dev_by_id[cid]
                hpins = [p for p in dev.pins if p.side in ("left", "right")]
                if hpins:
                    pin_off = float(hpins[0].y) * comp.visual_scale()
                    targets[cid] = (inline_rung_y, inline_rung_y - pin_off)
                    continue
            best_sig: list[tuple[int, int, float, float]] = []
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
                # Prefer direct signal connections, adjacent upstream/downstream neighbors,
                # and topmost pin first.
                adj_rank = 0 if (layer_idx < 0 and layers.get(nbr_id) == layer_idx + 1) else 1
                best_sig.append((0 if is_sig else 1, adj_rank, nbr_py, ideal_comp_y))
            if best_sig:
                best_sig.sort()
                _prio, _adj_rank, pin_y, ideal_y = best_sig[0]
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

        # When 3+ output devices stack downward from the top pin, center the middle device
        # on its target pin so top/middle/bottom outputs fan cleanly without collinear drops.
        if (
            layer_idx > 0
            and len(ordered) >= 3
            and all(comp_by_id[c].y > targets[c][1] + 1.0 for c in ordered[1:])
        ):
            min_top = (target_minus_y + 10.0) if top_band_psu else y_top_min
            mid = len(ordered) // 2
            mid_cid = ordered[mid]
            for gap_try in (v_gap, 12.0):
                cand_ys: dict[str, float] = {mid_cid: targets[mid_cid][1]}
                for idx_u in range(mid - 1, -1, -1):
                    up_cid = ordered[idx_u]
                    below_cid = ordered[idx_u + 1]
                    cand_ys[up_cid] = _snap_grid(
                        cand_ys[below_cid] - gap_try - sizes[up_cid][1]
                    )
                for idx_d in range(mid + 1, len(ordered)):
                    dn_cid = ordered[idx_d]
                    above_cid = ordered[idx_d - 1]
                    cand_ys[dn_cid] = _snap_grid(
                        cand_ys[above_cid] + sizes[above_cid][1] + gap_try
                    )
                top_y = cand_ys[ordered[0]]
                bot_y = cand_ys[ordered[-1]] + sizes[ordered[-1]][1]
                if top_y >= min_top - 0.1 and bot_y <= y_bot_max + 0.1:
                    for cid in ordered:
                        comp_by_id[cid].y = cand_ys[cid]
                    break

    # Propagate outward from anchor layer 0: left first (-1, -2, ...), then right (+1, +2, ...).
    for L in sorted((lv for lv in col_order if lv < 0), reverse=True):
        _place_column_y(L)
    for L in sorted(lv for lv in col_order if lv > 0 and (not anc_inline_col or lv != anc_layer)):
        _place_column_y(L)

    # Clear downstream return corridors for stacked output loads (general):
    # If a stacked load in column L > 0 has a right-facing return pin (0V/COM) that sits
    # in the vertical shadow of a further-right column L' > L (e.g. H3 below K2 beside U1),
    # nudge it down so its return wire clears column L' by >= 10 mm straight to the 0V rail.
    pos_cols = [L for L in col_order if L > 0 and (not anc_inline_col or L != anc_layer)]
    if len(pos_cols) >= 2:
        right_ret_pin: dict[str, str] = {}
        for wire in sheet.wires:
            net_u = str(wire.net or wire.number or "").strip().upper()
            if net_u not in _RETURN_NETS:
                continue
            for end in (wire.frm, wire.to):
                try:
                    ecid, epid = parse_pin_ref(end)
                except ValueError:
                    continue
                if ecid in comp_by_id:
                    off = _pin_local_offset(sheet, catalog, comp_by_id[ecid], epid)
                    if off is not None and off[2] == "right":
                        right_ret_pin[ecid] = epid
        for L in pos_cols[:-1]:
            cids_l = sorted(cols[L], key=lambda c: comp_by_id[c].y)
            if len(cids_l) < 2:
                continue
            further_bots = [
                (comp_by_id[oc].y, comp_by_id[oc].y + sizes[oc][1])
                for L2 in pos_cols
                if L2 > L
                for oc in cols[L2]
            ]
            if not further_bots:
                continue
            for cid in cids_l[1:]:
                if cid not in right_ret_pin:
                    continue
                comp = comp_by_id[cid]
                off = _pin_local_offset(sheet, catalog, comp, right_ret_pin[cid])
                if off is None:
                    continue
                pin_y = comp.y + off[1]
                block_bot = max(
                    (b for t, b in further_bots if t - 5.0 <= pin_y <= b + 9.5),
                    default=None,
                )
                if block_bot is not None:
                    want_pin_y = _snap_up(block_bot + 10.0)
                    new_y = want_pin_y - off[1]
                    if new_y > comp.y and new_y + sizes[cid][1] <= y_bot_max:
                        comp.y = new_y

    # Place unwired ancillary devices cleanly out of all wire & rail corridors.
    if ancillary:
        anc_ordered = sorted(ancillary, key=lambda cid: (sizes[cid][1], cid))
        if anc_inline_col:
            anchor_top = min((comp_by_id[cid].y for cid in anchor_col), default=y_top_min)
            cur_y = _snap_grid(anchor_top)
            for cid in anc_ordered:
                comp = comp_by_id[cid]
                comp.y = cur_y
                cur_y = _snap_grid(comp.y + sizes[cid][1] + 18.0)
        else:
            wired_cids = [cid for L in col_order for cid in cols[L]] + (psu_ids if top_band_psu else [])
            wired_right = max(
                (_box_left(comp_by_id[cid], sizes[cid][0]) + sizes[cid][0] for cid in wired_cids),
                default=start_x,
            )
            wired_bot = max(
                (comp_by_id[cid].y + sizes[cid][1] for cid in wired_cids),
                default=y_top_min + 60.0,
            )
            ret_x_est = _snap_up(wired_right + 5.0)
            max_anc_w = max(sizes[cid][0] for cid in anc_ordered)
            right_col_x = _snap_up(ret_x_est + 10.0)
            # If all ancillary devices fit right of the 0V return rail, park them in a neat right column.
            if right_col_x + max_anc_w <= wx + ww - 6.0:
                anchor_top = min((comp_by_id[cid].y for cid in anchor_col), default=y_top_min)
                cur_y = _snap_grid(anchor_top)
                for cid in anc_ordered:
                    comp = comp_by_id[cid]
                    _set_box_left(comp, right_col_x, sizes[cid][0])
                    comp.y = cur_y
                    cur_y = _snap_grid(comp.y + sizes[cid][1] + 18.0)
            else:
                # Park wide ancillary devices in a clean spare row below active rungs
                # (clear of both rails and the title block), and narrow spares right of
                # the 0V return rail when they fit inside the working width.
                row_y = _snap_up(wired_bot + 17.5)
                row_h = max(sizes[cid][1] for cid in anc_ordered)
                if row_y + row_h > y_bot_max:
                    row_y = max(_snap_up(wired_bot + 12.5), _snap_grid(y_bot_max - row_h))
                narrow_fit = [
                    cid for cid in anc_ordered if cid in narrow_anc and right_col_x + sizes[cid][0] <= wx + ww - 4.0
                ]
                row_items = [cid for cid in anc_ordered if cid not in narrow_fit]
                row_items.sort(key=lambda cid: (-sizes[cid][0], cid))
                row_gap = 15.0
                if row_items:
                    anchor_left = min((col_left[L] for L in col_order if L == 0), default=x_lo)
                    row_total_w = sum(sizes[cid][0] for cid in row_items) + row_gap * max(0, len(row_items) - 1)
                    rx = _snap_grid(min(anchor_left, max(x_lo, ret_x_est - 5.0 - row_total_w)))
                    for cid in row_items:
                        comp = comp_by_id[cid]
                        _set_box_left(comp, rx, sizes[cid][0])
                        comp.y = row_y
                        rx = _snap_grid(rx + sizes[cid][0] + row_gap)
                cur_ry = row_y
                for cid in narrow_fit:
                    comp = comp_by_id[cid]
                    _set_box_left(comp, right_col_x, sizes[cid][0])
                    comp.y = cur_ry
                    cur_ry = _snap_grid(comp.y + sizes[cid][1] + 15.0)

    # Whole-diagram vertical shift so tags & top/bottom bus corridors fit inside [wy, ty].
    all_placed = [comp_by_id[cid] for cid in comp_by_id if cid in layers or cid in ancillary]
    if all_placed:
        min_y = min(c.y for c in all_placed)
        max_y = max(c.y + sizes[c.id][1] for c in all_placed)
        # Keep >= 18 mm above topmost component for top tags + top bus corridor
        # (top-band PSUs sit cleanly at wy + 7.0 with tags above).
        min_allowed = wy + (7.0 if top_band_psu else (18.0 if is_io else 22.0))
        dy = 0.0
        if min_y < min_allowed:
            dy = _snap_grid(min_allowed - min_y)
        if max_y + dy > y_bot_max:
            pull_up = _snap_grid((max_y + dy) - y_bot_max)
            dy -= min(pull_up, max(0.0, (min_y + dy) - (wy + 7.0)))
        if abs(dy) > 0.05:
            for c in all_placed:
                c.y += dy

    _seat_direct_rungs(
        sheet,
        catalog,
        comp_by_id,
        dev_by_id,
        sizes,
        anchor_ids,
        directed,
        wx,
        wy,
        ww,
        y_bot_max,
        project=project,
    )

    for w in sheet.wires:
        w.points = []

    moved = 0
    for cid, comp in comp_by_id.items():
        ox, oy, om, os_, _raw_s = before_state[cid]
        if (
            abs(comp.x - ox) > 0.2
            or abs(comp.y - oy) > 0.2
            or bool(comp.mirror) != om
            or abs(comp.visual_scale() - os_) > 0.01
        ):
            moved += 1
    if moved > 0:
        after_oob = _out_of_bounds_count(sheet, catalog, comp_by_id)
        clear_route_cache()
        after_q = sheet_quality(sheet, catalog, project=project)
        regressed = (
            after_oob > before_oob
            or after_q["overlaps"] > before_q["overlaps"]
            or after_q["through"] > before_q["through"]
            or (
                before_oob == 0
                and before_q["overlaps"] == 0
                and before_q["through"] == 0
                and after_q["crossings"] > before_q["crossings"]
            )
        )
        if regressed:
            for cid, comp in comp_by_id.items():
                ox, oy, om, _os, raw_s = before_state[cid]
                comp.x = ox
                comp.y = oy
                comp.mirror = om
                comp.scale = raw_s
            for w, pts in before_wire_points:
                w.points = pts
            clear_route_cache()
            return 0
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


def _seat_direct_rungs(
    sheet: Sheet,
    catalog: Catalog,
    comp_by_id: dict[str, Component],
    dev_by_id: dict[str, Device],
    sizes: dict[str, tuple[float, float]],
    anchor_ids: set[str],
    directed: list[tuple[str, str, str, str, str]],
    wx: float,
    wy: float,
    ww: float,
    y_bot_max: float,
    *,
    project: Any = None,
) -> None:
    """Put a load on the horizontal rung of the pin that feeds it.

    A tall sibling stacked in the same column must not force that wire down
    around the sibling when the load can sit on its own pin line and the
    sibling can slide right, still on its own rung.
    """

    # Wide enough that a sibling's return can drop in the gutter beside the
    # load instead of being squeezed into a crossing or off the return rail.
    gap = 10.0
    pad = 0.8
    x_lo = wx + 6.0
    x_hi = wx + ww - 6.0
    y_lo = wy + 8.0

    def _box(cid: str) -> tuple[float, float, float, float]:
        comp = comp_by_id[cid]
        width, height = sizes[cid]
        left = _box_left(comp, width)
        return (left, comp.y, left + width, comp.y + height)

    def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], gutter: float) -> bool:
        return not (a[2] + gutter <= b[0] or b[2] + gutter <= a[0] or a[3] + gutter <= b[1] or b[3] + gutter <= a[1])

    def _h_hits(x0: float, x1: float, y: float, box: tuple[float, float, float, float]) -> bool:
        lo, hi = (x0, x1) if x0 <= x1 else (x1, x0)
        if hi - lo < 0.5:
            return False
        return not (hi <= box[0] - pad or lo >= box[2] + pad or y < box[1] - pad or y > box[3] + pad)

    def _pin(cid: str, pid: str) -> tuple[float, float, tuple[float, float, str]] | None:
        comp = comp_by_id[cid]
        off = _pin_local_offset(sheet, catalog, comp, pid)
        if off is None:
            return None
        left = _box_left(comp, sizes[cid][0])
        return (left + off[0], comp.y + off[1], off)

    feeds: dict[str, tuple[str, str, str]] = {}
    for src, sp, dst, dp, _net in directed:
        if dst in anchor_ids or dst not in comp_by_id or src not in comp_by_id:
            continue
        prev = feeds.get(dst)
        if prev is None or (src in anchor_ids and prev[0] not in anchor_ids):
            feeds[dst] = (src, sp, dp)

    todo: list[tuple[float, str, str, str, str]] = []
    for dst, (src, sp, dp) in feeds.items():
        src_pin = _pin(src, sp)
        dst_pin = _pin(dst, dp)
        if src_pin is None or dst_pin is None:
            continue
        delta = abs(dst_pin[1] - src_pin[1])
        if delta <= 2.0:
            continue
        todo.append((delta, dst, src, sp, dp))
    todo.sort(reverse=True)
    if not todo:
        return

    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    def _quality() -> dict[str, int]:
        clear_route_cache()
        return sheet_quality(sheet, catalog, project)

    def _feed_yspan(src_id: str, src_pid: str, dst_id: str, dst_pid: str) -> float:
        clear_route_cache()
        routes = route_sheet_wires(sheet, catalog, project=project)
        ends = {f"{src_id}.{src_pid}", f"{dst_id}.{dst_pid}"}
        for wire in sheet.wires:
            if {str(wire.frm), str(wire.to)} != ends:
                continue
            pts = routes.get(wire.id) or []
            if len(pts) < 2:
                return 999.0
            return max(p.y for p in pts) - min(p.y for p in pts)
        return 999.0

    before_q = _quality()

    for _delta, dst, src, sp, dp in todo:
        src_pin = _pin(src, sp)
        dst_pin = _pin(dst, dp)
        if src_pin is None or dst_pin is None or abs(dst_pin[1] - src_pin[1]) <= 2.0:
            continue
        src_x, src_y, src_off = src_pin
        _dst_x, _dst_y, dst_off = dst_pin
        if src_off[2] not in ("left", "right"):
            continue
        ideal_y = src_y - dst_off[1]
        width, height = sizes[dst]
        pin_dx = dst_off[0]
        going_right = src_off[2] == "right"
        pin_xs: list[float] = []
        # Leave the pin dots and a short net mark on the rung. END_KEEP is the
        # clearance wire_labels keeps off each end; the mark is six characters
        # at the printed size.
        from panelcad.render.wire_labels import END_KEEP, MARK_SIZE, _text_w

        lead = END_KEEP * 2.0 + _text_w("000000", MARK_SIZE)
        if going_right:
            x = src_x + lead
            limit = x_hi - (width - pin_dx)
            while x < limit:
                pin_xs.append(x)
                x += GRID
        else:
            x = src_x - lead
            limit = x_lo + pin_dx
            while x > limit:
                pin_xs.append(x)
                x -= GRID

        def _try(pin_x: float) -> dict[str, float] | None:
            box_left = pin_x - pin_dx
            new_box = (box_left, ideal_y, box_left + width, ideal_y + height)
            if new_box[0] < x_lo or new_box[2] > x_hi or new_box[1] < y_lo or new_box[3] > y_bot_max:
                return None
            boxes = {cid: _box(cid) for cid in comp_by_id if cid != dst}
            boxes[dst] = new_box

            def _blocked(x0: float, x1: float, y: float, ignore: set[str]) -> list[str]:
                return [cid for cid, box in boxes.items() if cid not in ignore and _h_hits(x0, x1, y, box)]

            blockers = _blocked(src_x, pin_x, src_y, {src, dst})
            for cid, box in boxes.items():
                if cid != dst and _overlap(new_box, box, gap) and cid not in blockers:
                    blockers.append(cid)
            if not going_right:
                return None
            movable: list[str] = []
            for cid in blockers:
                if cid in anchor_ids or cid == src or _is_power_source(dev_by_id[cid]):
                    return None
                feed = feeds.get(cid)
                if feed is None:
                    return None
                feed_src = _pin(feed[0], feed[1])
                feed_dst = _pin(cid, feed[2])
                if feed_src is None or feed_dst is None or abs(feed_src[1] - feed_dst[1]) > 2.0:
                    return None
                movable.append(cid)
            movable.sort(key=lambda cid: boxes[cid][0])
            cursor = new_box[2] + gap
            shifts: dict[str, float] = {dst: box_left}
            for cid in movable:
                box = boxes[cid]
                body_w = box[2] - box[0]
                left = max(box[0], cursor)
                moved_box = (left, box[1], left + body_w, box[3])
                if moved_box[2] > x_hi:
                    return None
                boxes[cid] = moved_box
                shifts[cid] = left
                feed = feeds[cid]
                feed_src = _pin(feed[0], feed[1])
                feed_dst = _pin(cid, feed[2])
                old_left = _box(cid)[0]
                new_pin_x = left + (feed_dst[0] - old_left)
                if feed_src is None or feed_dst is None:
                    return None
                if _blocked(feed_src[0], new_pin_x, feed_src[1], {feed[0], cid}):
                    return None
                cursor = moved_box[2] + gap
            for cid, box in boxes.items():
                if cid != dst and _overlap(new_box, box, gap - 0.1):
                    return None
            for cid in movable:
                for other, box in boxes.items():
                    if other != cid and _overlap(boxes[cid], box, gap - 0.1):
                        return None
            if _blocked(src_x, pin_x, src_y, {src, dst}):
                return None
            return shifts

        saved = {cid: (comp.x, comp.y) for cid, comp in comp_by_id.items()}
        seated = False
        for pin_x in pin_xs:
            chosen = _try(pin_x)
            if chosen is None:
                continue
            for cid, left in chosen.items():
                comp = comp_by_id[cid]
                _set_box_left(comp, left, sizes[cid][0])
                if cid == dst:
                    comp.y = ideal_y
            quality = _quality()
            straight = _feed_yspan(src, sp, dst, dp) <= 1.0
            if (
                straight
                and quality["through"] <= before_q["through"]
                and quality["overlaps"] <= before_q["overlaps"]
                and quality["crossings"] <= before_q["crossings"]
            ):
                before_q = quality
                seated = True
                break
            for cid, (old_x, old_y) in saved.items():
                comp_by_id[cid].x = old_x
                comp_by_id[cid].y = old_y
        if not seated:
            continue


def _issue_signal_project(project: Any, catalog: Catalog) -> int:
    """Seat signal sheets on ``project``. Connections are not rewritten."""

    moved = 0
    for sheet in project.sheets:
        if is_compact_io_signal_sheet(sheet, catalog):
            moved += int(arrange_io_signal_flow(sheet, catalog, project=project).get("moved") or 0)
        elif is_signal_flow_sheet(sheet, catalog):
            moved += arrange_signal_flow(sheet, catalog, project=project)
    return moved


def issue_signal_sheets(session: Any) -> int:
    """Seat signal-flow and compact I/O sheets on this session.

    Same placement cleanup already uses. A sheet that is already on its rungs
    does not move.
    """

    return _issue_signal_project(session.project, session.catalog)


def seated_project(project: Any, catalog: Catalog) -> Any:
    """A copy with signal sheets seated for the page. ``project`` stays put."""

    from panelcad.core.terminal_strip import reconcile_panel_strips

    printed = project.model_copy(deep=True)
    reconcile_panel_strips(printed, catalog)
    _issue_signal_project(printed, catalog)
    return printed


def arrange_signal_flow(sheet: Sheet, catalog: Catalog, project: Any = None) -> int:
    """Arrange a PLC/controller schematic sheet in left-to-right pin-aligned signal flow."""
    if not is_signal_flow_sheet(sheet, catalog):
        return 0
    return _arrange_layered_sheet(sheet, catalog, is_io=False, reset_scale=False, project=project)


def arrange_io_signal_flow(sheet: Sheet, catalog: Catalog, project: Any = None) -> dict[str, Any]:
    """Arrange a compact hand-drawn I/O sheet at full scale in left-to-right signal flow."""
    from panelcad.render.io_ladder import is_io_module

    moved = _arrange_layered_sheet(sheet, catalog, is_io=True, reset_scale=True, project=project)
    modules = sum(
        1 for c in sheet.components if is_io_module(catalog.get(c.library_id))
    )
    return {
        "modules": modules,
        "field": max(0, len(sheet.components) - modules),
        "scaled": 0,
        "moved": moved,
    }
