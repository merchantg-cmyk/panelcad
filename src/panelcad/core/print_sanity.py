"""Print sanity checks for schematic and I/O sheets.

Pure core graph checks built strictly from explicit wire endpoints (never
grouped by ``wire.net``). Designed for linear O(V + E) time per sheet and
conservative zero-false-positive behavior on clean projects.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import re
from typing import TYPE_CHECKING

from panelcad.core.circuit import is_coil_control_pin, is_motor_library
from panelcad.core.electrical import (
    SCHEMATIC_KINDS,
    contact_state,
    family_key,
    is_coil_only_device,
    is_drawing_only_mark,
    symbol_role,
)
from panelcad.core.geometry import point_to_segment_dist
from panelcad.core.ladder import (
    is_iec_column_sheet,
    is_ladder_sheet,
    is_lamp_library,
    is_rail_ref,
    is_three_phase_power_sheet,
    rail_names,
)
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.core.pin_geometry import parse_pin_ref
from panelcad.library.catalog import Catalog

if TYPE_CHECKING:
    from panelcad.core.checks import Finding

Node = tuple[str, ...]

_CONTACT_POLE_PAIRS: tuple[tuple[str, str], ...] = (
    ("1", "2"),
    ("3", "4"),
    ("5", "6"),
    ("11", "12"),
    ("13", "14"),
    ("21", "22"),
    ("23", "24"),
    ("31", "32"),
    ("33", "34"),
    ("41", "42"),
    ("43", "44"),
    ("51", "52"),
    ("53", "54"),
    ("61", "62"),
    ("63", "64"),
    ("71", "72"),
    ("73", "74"),
    ("81", "82"),
    ("83", "84"),
    ("95", "96"),
    ("97", "98"),
    ("11", "14"),
    ("21", "24"),
    ("31", "34"),
    ("41", "44"),
    ("15", "16"),
    ("15", "18"),
    ("25", "26"),
    ("25", "28"),
    ("L1", "T1"),
    ("L2", "T2"),
    ("L3", "T3"),
    ("L4", "T4"),
    ("F_L1", "F_T1"),
    ("F_L2", "F_T2"),
    ("F_L3", "F_T3"),
    ("R_L1", "R_T1"),
    ("R_L2", "R_T2"),
    ("R_L3", "R_T3"),
)

_CHANGEOVER_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("11", "12", "14"),
    ("21", "22", "24"),
    ("31", "32", "34"),
    ("41", "42", "44"),
    ("15", "16", "18"),
    ("25", "26", "28"),
)

_AUX_CONTACT_PAIRS: tuple[tuple[str, str], ...] = (
    ("13", "14"),
    ("23", "24"),
    ("33", "34"),
    ("43", "44"),
    ("11", "12"),
    ("21", "22"),
    ("31", "32"),
    ("41", "42"),
    ("53", "54"),
    ("63", "64"),
    ("73", "74"),
    ("83", "84"),
    ("51", "52"),
    ("61", "62"),
    ("71", "72"),
    ("81", "82"),
    ("95", "96"),
    ("97", "98"),
    ("15", "16"),
    ("15", "18"),
)

_MULTI_CONTACT_CATEGORIES = (
    "switching.",
    "timing.",
    "protection.",
    "operator.selector",
    "operator.estop",
)

_POWER_POLE_CATEGORIES = (
    "protection.disconnect",
    "protection.breaker",
    "protection.mpcb",
    "protection.fuse",
    "protection.overload",
    "switching.contactor",
)

_NUMERIC_POWER_POLES: tuple[tuple[str, str], ...] = (("1", "2"), ("3", "4"), ("5", "6"))
_LETTER_POWER_POLES: tuple[tuple[str, str], ...] = (("L1", "T1"), ("L2", "T2"), ("L3", "T3"), ("L4", "T4"))
_REVERSING_POWER_POLES: tuple[tuple[str, str], ...] = (
    ("F_L1", "F_T1"),
    ("F_L2", "F_T2"),
    ("F_L3", "F_T3"),
    ("R_L1", "R_T1"),
    ("R_L2", "R_T2"),
    ("R_L3", "R_T3"),
)
# Current nema.protection.overload uses 1/3/5 -> 2/4/6 (covered by _NUMERIC_POWER_POLES).
# Retained for backward compatibility with legacy symbols/data using T1/T2/T3 -> 2/4/6.
_NEMA_OL_POWER_POLES: tuple[tuple[str, str], ...] = (("T1", "2"), ("T2", "4"), ("T3", "6"))

_POS_SUPPLY_RE = re.compile(r"^(?:\+?24\s*V(?:DC|AC)?|\+24|24V\+|L\+)$", re.IGNORECASE)
_RET_SUPPLY_RE = re.compile(
    r"^(?:0\s*V(?:DC)?|-24\s*V(?:DC)?|24\s*V-|GND|COM|COMMON|DC\s*-|V-)$",
    re.IGNORECASE,
)
_TRUTHY_FLAG = frozenset({"1", "true", "yes", "y", "spare"})


def _is_intentional_spare_or_excluded(comp: Component, dev: Device) -> bool:
    """True for intentional spares, test points, and ground symbols."""

    props = comp.properties or {}
    if str(props.get("spare") or "").strip().lower() in _TRUTHY_FLAG:
        return True
    cat = (dev.category or "").lower()
    lib = (comp.library_id or dev.library_id or "").lower()
    tags = {str(t).lower() for t in (dev.tags or ())}
    if "spare" in lib or "spare" in tags:
        return True
    if cat.startswith("connection.test") or "test_point" in lib or "testpoint" in lib or "test_point" in tags:
        return True
    if cat == "connection.ground":
        return True
    return False


def _has_control_rails(sheet: Sheet, project: Project) -> tuple[bool, str, str]:
    """Return ``(active, hot_name, return_name)`` for 2-rail control sheets."""

    if is_three_phase_power_sheet(sheet):
        return (False, "", "")
    hot, ret = rail_names(sheet, project)
    hot_clean = str(hot or "").strip()
    ret_clean = str(ret or "").strip()
    if (
        not hot_clean
        or not ret_clean
        or hot_clean.lower() == "none"
        or ret_clean.lower() == "none"
        or hot_clean.upper() == ret_clean.upper()
    ):
        return (False, "", "")
    if is_ladder_sheet(sheet, project) or is_iec_column_sheet(sheet, project):
        return (True, hot_clean, ret_clean)
    for wire in sheet.wires:
        if is_rail_ref(wire.frm, hot_clean, ret_clean) or is_rail_ref(
            wire.to, hot_clean, ret_clean
        ):
            return (True, hot_clean, ret_clean)
    return (False, "", "")


def _is_supply(device: Device | None) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    return cat.startswith(("power.transformer", "power.supply"))


def _is_load_device(device: Device | None, comp: Component) -> bool:
    if device is None or _is_supply(device):
        return False
    cat = (device.category or "").lower()
    lib = (comp.library_id or device.library_id or "").lower()
    if cat.startswith(
        (
            "load.",
            "power.load",
            "power.device",
            "power.receptacle",
            "control.plc",
            "control.hmi",
            "drive.",
            "sensor.",
            "operator.light",
            "operator.horn",
        )
    ):
        return True
    if is_lamp_library(lib) or is_motor_library(lib):
        return True
    if any(tok in lib for tok in ("horn", "solenoid", "heater", "fan", "transmitter")):
        return True
    pin_ids = {p.id for p in device.pins}
    if len(device.pins) == 2 and pin_ids == {"A1", "A2"} and is_coil_control_pin(lib, "A1"):
        return True
    return is_coil_only_device(device)


def _is_passive_interconnect(device: Device | None, comp: Component) -> bool:
    """True for feed-through terminals and schematic junction nodes."""

    if device is None:
        return False
    cat = (device.category or "").lower()
    if cat == "connection.node":
        return len(device.pins) >= 2
    return symbol_role(device) == "terminal" and len(device.pins) == 2


def _is_nema_overload(device: Device | None, pin_ids: set[str]) -> bool:
    """True for legacy 3-phase NEMA overload symbols that map line T1/T2/T3 to load 2/4/6.

    Current ``nema.protection.overload`` uses 1/3/5 line and 2/4/6 load, which
    are traced and checked via ``_NUMERIC_POWER_POLES`` / ``_CONTACT_POLE_PAIRS``.
    """

    if device is None or symbol_role(device) == "contact":
        return False
    cat = (device.category or "").lower()
    lid = (device.library_id or "").lower()
    is_ol = cat.startswith("protection.overload") or "overload" in lid
    return (
        is_ol
        and "T1" in pin_ids
        and "2" in pin_ids
        and "L1" not in pin_ids
        and "1" not in pin_ids
    )


def _pass_through_pairs(device: Device | None, comp: Component) -> list[tuple[str, str]]:
    """Undirected internal conductance pairs for one component."""

    if device is None or _is_supply(device) or _is_load_device(device, comp):
        return []
    cat = (device.category or "").lower()
    if cat == "connection.node":
        if len(device.pins) < 2:
            return []
        first = device.pins[0].id
        return [(first, p.id) for p in device.pins[1:]]
    if is_drawing_only_mark(device, comp):
        return []
    if symbol_role(device) == "terminal" and len(device.pins) == 2:
        return [(device.pins[0].id, device.pins[1].id)]
    pin_ids = {p.id for p in device.pins}
    if len(device.pins) == 2 and pin_ids in ({"1", "3"}, {"2", "4"}):
        return [("1", "3")] if "1" in pin_ids else [("2", "4")]
    pairs = (
        (*_CONTACT_POLE_PAIRS, *_NEMA_OL_POWER_POLES)
        if _is_nema_overload(device, pin_ids)
        else _CONTACT_POLE_PAIRS
    )
    return [(a, b) for a, b in pairs if a in pin_ids and b in pin_ids]


def _offpage_flags(device: Device | None, comp: Component) -> tuple[bool, bool]:
    """Return ``(provides_hot_from, accepts_return_to)`` for offpage symbols."""

    cat = (device.category or "").lower() if device is not None else ""
    lib = (comp.library_id or "").lower()
    if "offpage" not in cat and "offpage" not in lib:
        return (False, False)
    dev_role = (device.properties or {}).get("role") if device is not None else ""
    role = str(comp.properties.get("role") or dev_role or "").strip().lower()
    if role == "from" or "offpage_from" in lib:
        return (True, False)
    if role == "to" or "offpage_to" in lib:
        return (False, True)
    if not role:
        return (True, True)
    return (False, False)


def _family_tag(comp: Component, device: Device | None) -> str | None:
    key = family_key(comp, device)
    if key == comp.id and "-" in comp.id and symbol_role(device) == "contact":
        return comp.id.split("-", 1)[0]
    return key


def _is_nc_stop_or_ol(comp: Component, device: Device | None) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lib = (comp.library_id or device.library_id or "").lower()
    if cat == "operator.estop" or "estop" in lib:
        return True
    if cat.startswith("protection.overload") or "ol_contact" in lib:
        return contact_state(device) == "NC" or "ol_contact" in lib
    if cat == "operator.pushbutton" or "pb_nc" in lib:
        return contact_state(device) == "NC" or "pb_nc" in lib
    return False


def _rail_node(name: str) -> Node:
    return ("RAIL", name.strip().upper())


def _pin_node(cid: str, pid: str) -> Node:
    return ("PIN", cid, pid)


@dataclass
class _SheetContext:
    sheet: Sheet
    project: Project
    catalog: Catalog
    has_rails: bool
    hot: str
    ret: str
    hot_up: str
    ret_up: str
    comp_map: dict[str, Component]
    dev_map: dict[str, Device | None]
    wired_pins: dict[str, set[str]]
    pin_adj: dict[Node, list[Node]]
    passive_adj: dict[Node, list[Node]]
    comp_adj: dict[str, set[str]]
    comp_group: dict[str, int] = field(default_factory=dict)
    groups: list[list[Component]] = field(default_factory=list)
    rail_touches: dict[str, tuple[bool, bool]] = field(default_factory=dict)
    hot_wires: list[tuple[Wire, Node]] = field(default_factory=list)
    direct_shorts: list[Wire] = field(default_factory=list)


def _endpoint_node(end: str, hot: str, ret: str) -> Node | None:
    text = str(end or "").strip()
    if not text:
        return None
    if hot and ret and is_rail_ref(text, hot, ret):
        return _rail_node(text)
    if "." not in text:
        return None
    try:
        cid, pid = parse_pin_ref(text)
    except ValueError:
        return None
    return _pin_node(cid, pid)


def _build_context(
    sheet: Sheet,
    project: Project,
    catalog: Catalog,
    comp_map: dict[str, Component],
) -> _SheetContext:
    has_rails, hot, ret = _has_control_rails(sheet, project)
    hot_up = hot.upper() if has_rails else ""
    ret_up = ret.upper() if has_rails else ""
    hot_node = ("RAIL", hot_up) if hot_up else ()
    ret_node = ("RAIL", ret_up) if ret_up else ()

    dev_map: dict[str, Device | None] = {
        comp.id: catalog.devices.get(comp.library_id) for comp in sheet.components
    }
    wired_pins: dict[str, set[str]] = {}
    pin_adj: dict[Node, list[Node]] = {}
    passive_adj: dict[Node, list[Node]] = {}
    comp_adj: dict[str, set[str]] = {}
    touches_hot: set[str] = set()
    touches_ret: set[str] = set()
    hot_wires: list[tuple[Wire, Node]] = []
    direct_shorts: list[Wire] = []

    for comp in sheet.components:
        dev = dev_map[comp.id]
        pairs = _pass_through_pairs(dev, comp)
        if not pairs:
            continue
        is_passive = _is_passive_interconnect(dev, comp)
        for p1, p2 in pairs:
            n1 = _pin_node(comp.id, p1)
            n2 = _pin_node(comp.id, p2)
            pin_adj.setdefault(n1, []).append(n2)
            pin_adj.setdefault(n2, []).append(n1)
            if is_passive:
                passive_adj.setdefault(n1, []).append(n2)
                passive_adj.setdefault(n2, []).append(n1)

    for wire in sheet.wires:
        na = _endpoint_node(wire.frm, hot, ret)
        nb = _endpoint_node(wire.to, hot, ret)
        # Always record component pin endpoints even if the opposite end is a bare
        # rail/bus name on a non-rail sheet (e.g., freeform or 3-phase power sheet).
        if na is None and "." in str(wire.frm or ""):
            na = _endpoint_node(wire.frm, "", "")
        if nb is None and "." in str(wire.to or ""):
            nb = _endpoint_node(wire.to, "", "")
        if na is not None and na[0] == "PIN":
            wired_pins.setdefault(na[1], set()).add(na[2])
            if na[1] in comp_map:
                comp_adj.setdefault(na[1], set())
        if nb is not None and nb[0] == "PIN":
            wired_pins.setdefault(nb[1], set()).add(nb[2])
            if nb[1] in comp_map:
                comp_adj.setdefault(nb[1], set())
        if na is None or nb is None:
            continue

        if has_rails:
            if (na == hot_node and nb == ret_node) or (na == ret_node and nb == hot_node):
                direct_shorts.append(wire)
            elif na == hot_node and nb[0] == "PIN":
                hot_wires.append((wire, nb))
                touches_hot.add(nb[1])
            elif nb == hot_node and na[0] == "PIN":
                hot_wires.append((wire, na))
                touches_hot.add(na[1])
            elif na == ret_node and nb[0] == "PIN":
                touches_ret.add(nb[1])
            elif nb == ret_node and na[0] == "PIN":
                touches_ret.add(na[1])

        if na != nb:
            pin_adj.setdefault(na, []).append(nb)
            pin_adj.setdefault(nb, []).append(na)
            passive_adj.setdefault(na, []).append(nb)
            passive_adj.setdefault(nb, []).append(na)

        if na[0] == "PIN" and nb[0] == "PIN":
            ca, cb = na[1], nb[1]
            if ca in comp_map and cb in comp_map and ca != cb:
                comp_adj.setdefault(ca, set()).add(cb)
                comp_adj.setdefault(cb, set()).add(ca)

    comp_group: dict[str, int] = {}
    groups: list[list[Component]] = []
    for comp in sheet.components:
        cid = comp.id
        if cid not in comp_adj or cid in comp_group:
            continue
        gid = len(groups)
        group_members: list[Component] = []
        queue: deque[str] = deque([cid])
        comp_group[cid] = gid
        while queue:
            cur = queue.popleft()
            member = comp_map.get(cur)
            if member is not None:
                group_members.append(member)
            for nxt in comp_adj.get(cur, ()):
                if nxt not in comp_group:
                    comp_group[nxt] = gid
                    queue.append(nxt)
        groups.append(group_members)

    rail_touches = {
        cid: (cid in touches_hot, cid in touches_ret) for cid in comp_adj
    }

    return _SheetContext(
        sheet=sheet,
        project=project,
        catalog=catalog,
        has_rails=has_rails,
        hot=hot,
        ret=ret,
        hot_up=hot_up,
        ret_up=ret_up,
        comp_map=comp_map,
        dev_map=dev_map,
        wired_pins=wired_pins,
        pin_adj=pin_adj,
        passive_adj=passive_adj,
        comp_adj=comp_adj,
        comp_group=comp_group,
        groups=groups,
        rail_touches=rail_touches,
        hot_wires=hot_wires,
        direct_shorts=direct_shorts,
    )


def _format_short_path(path: list[Node], hot: str, ret: str) -> tuple[str, str]:
    """Return ``(first_component_id, human_path_string)``."""

    parts: list[str] = []
    first_comp = ""
    for node in path:
        if node[0] == "RAIL":
            label = hot if node[1] == hot.upper() else ret
        else:
            label = node[1]
            if not first_comp:
                first_comp = node[1]
        if not parts or parts[-1] != label:
            parts.append(label)
    return first_comp, " -> ".join(parts)


def _check_rail_to_rail_short(ctx: _SheetContext) -> list[Finding]:
    from panelcad.core.checks import Finding, _wire_xy

    if not ctx.has_rails:
        return []
    findings: list[Finding] = []
    hot_node = ("RAIL", ctx.hot_up)
    ret_node = ("RAIL", ctx.ret_up)

    for wire in ctx.direct_shorts:
        wx, wy = _wire_xy(ctx.sheet, ctx.catalog, wire, comp_map=ctx.comp_map)
        findings.append(
            Finding(
                "rail_to_rail_short",
                "error",
                f"{ctx.sheet.id}: direct wire {wire.id} shorts {ctx.hot} to {ctx.ret}",
                sheet=ctx.sheet.id,
                ref=wire.id,
                target=f"{ctx.hot}->{ctx.ret}",
                x=wx,
                y=wy,
            )
        )

    visited: set[Node] = {hot_node}
    for wire, start in ctx.hot_wires:
        if start in visited or start == ret_node:
            continue
        parent: dict[Node, Node | None] = {start: hot_node}
        queue: deque[Node] = deque([start])
        visited.add(start)
        found_ret = False
        while queue:
            cur = queue.popleft()
            if cur == ret_node:
                found_ret = True
                break
            for nxt in ctx.pin_adj.get(cur, ()):
                if nxt == hot_node:
                    continue
                if nxt == ret_node:
                    parent[ret_node] = cur
                    found_ret = True
                    queue.clear()
                    break
                if nxt not in visited:
                    visited.add(nxt)
                    parent[nxt] = cur
                    queue.append(nxt)
        if not found_ret:
            continue
        rev_path: list[Node] = [ret_node]
        step = parent.get(ret_node)
        while step is not None:
            rev_path.append(step)
            step = parent.get(step)
        rev_path.reverse()
        first_cid, path_str = _format_short_path(rev_path, ctx.hot, ctx.ret)
        anchor = ctx.comp_map.get(first_cid)
        if anchor is not None:
            ref = anchor.id
            ax, ay = anchor.x, anchor.y
        else:
            ref = wire.id
            ax, ay = _wire_xy(ctx.sheet, ctx.catalog, wire, comp_map=ctx.comp_map)
        findings.append(
            Finding(
                "rail_to_rail_short",
                "error",
                f"{ctx.sheet.id}: rail-to-rail short {path_str}",
                sheet=ctx.sheet.id,
                ref=ref,
                target=wire.id,
                x=ax,
                y=ay,
            )
        )
    return findings


def _check_open_ended_devices(ctx: _SheetContext) -> list[Finding]:
    from panelcad.core.checks import Finding

    findings: list[Finding] = []
    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if dev is None or is_drawing_only_mark(dev, comp):
            continue
        if symbol_role(dev) == "terminal":
            continue
        if _is_intentional_spare_or_excluded(comp, dev):
            continue
        wired = ctx.wired_pins.get(comp.id)
        if not wired:
            continue
        cat = (dev.category or "").lower()
        lib = (comp.library_id or dev.library_id or "").lower()
        pin_ids = {p.id for p in dev.pins}
        wired_known = wired & pin_ids
        if not wired_known:
            continue

        if len(dev.pins) == 2:
            if pin_ids == {"A1", "A2"} and (
                is_coil_control_pin(lib, "A1") or cat == "load.brake" or "brake_coil" in lib
            ):
                continue
            if len(wired_known) == 1:
                missing = next(p.id for p in dev.pins if p.id not in wired_known)
                findings.append(
                    Finding(
                        "open_ended_device",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} has only 1 of 2 pins wired "
                        f"(pin {missing} is open)",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target=missing,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            continue

        # Multi-pin loads, motors, and integrated servo drives: flag single-wire stubs
        # and partial 3-phase motor winding leads.
        if cat.startswith(("load.", "power.load")) or is_motor_library(lib) or cat == "drive.servo":
            non_pe = [
                p.id
                for p in dev.pins
                if p.id.upper() not in {"PE", "GND", "EARTH", "SH", "SHIELD"}
            ]
            wired_non_pe = [pid for pid in non_pe if pid in wired_known]
            if len(non_pe) >= 2 and len(wired_non_pe) == 1:
                open_pins = [pid for pid in non_pe if pid not in wired_known]
                findings.append(
                    Finding(
                        "open_ended_device",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} has only 1 pin wired ({wired_non_pe[0]}); "
                        f"remaining lead(s) open: {', '.join(open_pins)}",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target=",".join(open_pins)[:32],
                        x=comp.x,
                        y=comp.y,
                    )
                )
            elif is_motor_library(lib) or cat.startswith("load.motor"):
                for phase_set in (("U1", "V1", "W1"), ("T1", "T2", "T3")):
                    if all(pid in pin_ids for pid in phase_set):
                        phase_wired = [pid for pid in phase_set if pid in wired_known]
                        phase_open = [pid for pid in phase_set if pid not in wired_known]
                        if 0 < len(phase_wired) < len(phase_set):
                            findings.append(
                                Finding(
                                    "open_ended_device",
                                    "warning",
                                    f"{ctx.sheet.id}:{comp.id} motor is missing phase lead(s) "
                                    f"{', '.join(phase_open)}",
                                    sheet=ctx.sheet.id,
                                    ref=comp.id,
                                    target=",".join(phase_open),
                                    x=comp.x,
                                    y=comp.y,
                                )
                            )
                        break

        # Drives with explicit STO metadata must have STO channels and common wired.
        from panelcad.core.circuit import sto_metadata_for_device

        sto_meta = sto_metadata_for_device(dev)
        if sto_meta is not None:
            ch1, ch2 = sto_meta["channels"]
            sto_pins = list(dict.fromkeys((str(ch1), str(ch2), str(sto_meta["source"]), str(sto_meta["common"]))))
            missing_sto = [pid for pid in sto_pins if pid not in wired_known]
            if missing_sto:
                findings.append(
                    Finding(
                        "open_ended_device",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} STO terminal(s) {', '.join(missing_sto)} "
                        "are unwired (wire certified STO or install factory jumper)",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target=",".join(missing_sto),
                        x=comp.x,
                        y=comp.y,
                    )
                )

        # Unused or half-wired power poles on multi-pole devices.
        if cat.startswith(_POWER_POLE_CATEGORIES):
            unused_ok = str((comp.properties or {}).get("unused_poles_ok") or "").strip().lower() in _TRUTHY_FLAG
            pole_sets = (
                _NUMERIC_POWER_POLES,
                _LETTER_POWER_POLES,
                _REVERSING_POWER_POLES,
                *((_NEMA_OL_POWER_POLES,) if _is_nema_overload(dev, pin_ids) else ()),
            )
            for pole_set in pole_sets:
                present = [(a, b) for a, b in pole_set if a in pin_ids and b in pin_ids]
                if len(present) < 2:
                    continue
                any_pole_wired = any((a in wired_known or b in wired_known) for a, b in present)
                if not any_pole_wired:
                    continue
                # Symmetric supply-entry (all line pins open, all load pins wired) or
                # outgoing-exit (all line pins wired, all load pins open) power chains
                # represent implied feeder/motor terminals rather than half-wired poles.
                all_line_open = all(a not in wired_known for a, _b in present)
                all_load_wired = all(b in wired_known for _a, b in present)
                all_line_wired = all(a in wired_known for a, _b in present)
                all_load_open = all(b not in wired_known for _a, b in present)
                if (all_line_open and all_load_wired) or (all_line_wired and all_load_open):
                    break
                for a, b in present:
                    pw = wired_known & {a, b}
                    if len(pw) == 1:
                        missing = b if a in pw else a
                        findings.append(
                            Finding(
                                "open_ended_device",
                                "warning",
                                f"{ctx.sheet.id}:{comp.id} pole {a}/{b} is missing pin {missing}",
                                sheet=ctx.sheet.id,
                                ref=comp.id,
                                target=missing,
                                x=comp.x,
                                y=comp.y,
                            )
                        )
                    elif len(pw) == 0 and not unused_ok:
                        findings.append(
                            Finding(
                                "open_ended_device",
                                "warning",
                                f"{ctx.sheet.id}:{comp.id} has unused power pole {a}/{b} "
                                f"on a {len(present)}-pole device",
                                sheet=ctx.sheet.id,
                                ref=comp.id,
                                target=f"{a},{b}",
                                x=comp.x,
                                y=comp.y,
                            )
                        )
                break

        is_estop = cat == "operator.estop" or "estop" in lib
        estop_pins_checked: set[str] = set()
        if is_estop and {"11", "12", "21", "22"} <= pin_ids:
            ch1 = wired_known & {"11", "12"}
            ch2 = wired_known & {"21", "22"}
            if ch1 and not ch2:
                findings.append(
                    Finding(
                        "open_ended_device",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} dual-channel E-stop has channel 21,22 unwired",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target="21,22",
                        x=comp.x,
                        y=comp.y,
                    )
                )
            elif ch2 and not ch1:
                findings.append(
                    Finding(
                        "open_ended_device",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} dual-channel E-stop has channel 11,12 unwired",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target="11,12",
                        x=comp.x,
                        y=comp.y,
                    )
                )
            for a, b in (("11", "12"), ("21", "22")):
                ch = wired_known & {a, b}
                if len(ch) == 1:
                    missing = b if a in ch else a
                    findings.append(
                        Finding(
                            "open_ended_device",
                            "warning",
                            f"{ctx.sheet.id}:{comp.id} contact {a}/{b} is missing pin {missing}",
                            sheet=ctx.sheet.id,
                            ref=comp.id,
                            target=missing,
                            x=comp.x,
                            y=comp.y,
                        )
                    )
            estop_pins_checked = {"11", "12", "21", "22"}

        if not cat.startswith(_MULTI_CONTACT_CATEGORIES):
            continue

        used_in_co: set[str] = set(estop_pins_checked)
        for com, nc, no in _CHANGEOVER_GROUPS:
            if {com, nc, no} <= pin_ids:
                used_in_co.update((com, nc, no))
                has_com = com in wired_known
                has_branch = (nc in wired_known) or (no in wired_known)
                if has_branch and not has_com:
                    findings.append(
                        Finding(
                            "open_ended_device",
                            "warning",
                            f"{ctx.sheet.id}:{comp.id} contact {com}/{nc}/{no} "
                            f"missing common pin {com}",
                            sheet=ctx.sheet.id,
                            ref=comp.id,
                            target=com,
                            x=comp.x,
                            y=comp.y,
                        )
                    )
                elif has_com and not has_branch:
                    findings.append(
                        Finding(
                            "open_ended_device",
                            "warning",
                            f"{ctx.sheet.id}:{comp.id} contact common {com} has no "
                            f"{nc}/{no} wire",
                            sheet=ctx.sheet.id,
                            ref=comp.id,
                            target=f"{nc},{no}",
                            x=comp.x,
                            y=comp.y,
                        )
                    )

        for a, b in _AUX_CONTACT_PAIRS:
            if a in used_in_co or b in used_in_co:
                continue
            if a in pin_ids and b in pin_ids:
                pair_wired = wired_known & {a, b}
                if len(pair_wired) == 1:
                    missing = b if a in pair_wired else a
                    findings.append(
                        Finding(
                            "open_ended_device",
                            "warning",
                            f"{ctx.sheet.id}:{comp.id} contact {a}/{b} is missing pin {missing}",
                            sheet=ctx.sheet.id,
                            ref=comp.id,
                            target=missing,
                            x=comp.x,
                            y=comp.y,
                        )
                    )
    return findings


def _check_incomplete_rungs(ctx: _SheetContext) -> list[Finding]:
    from panelcad.core.checks import Finding
    from panelcad.core.layout import is_generated_io_sheet

    if not ctx.has_rails:
        return []
    gen_io = is_generated_io_sheet(ctx.sheet)
    findings: list[Finding] = []
    hot_node = ("RAIL", ctx.hot_up)
    ret_node = ("RAIL", ctx.ret_up)
    emitted_groups: set[tuple[int, str]] = set()

    for gid, members in enumerate(ctx.groups):
        if any(_is_supply(ctx.dev_map.get(c.id)) for c in members):
            continue
        non_passive = [
            c
            for c in members
            if symbol_role(ctx.dev_map.get(c.id)) != "terminal"
            and not is_drawing_only_mark(ctx.dev_map.get(c.id), c)
        ]
        if not non_passive:
            continue
        if gen_io and all(bool((c.properties or {}).get("io_module")) for c in non_passive):
            continue
        has_hot = False
        has_ret = False
        has_off_from = False
        has_off_to = False
        for c in members:
            th, tr = ctx.rail_touches.get(c.id, (False, False))
            has_hot = has_hot or th
            has_ret = has_ret or tr
            of_from, of_to = _offpage_flags(ctx.dev_map.get(c.id), c)
            has_off_from = has_off_from or of_from
            has_off_to = has_off_to or of_to

        anchor = next(
            (
                c
                for c in non_passive
                if (dev := ctx.dev_map.get(c.id)) is not None
                and len(dev.pins) == 2
                and _is_load_device(dev, c)
            ),
            non_passive[0],
        )
        if not (has_hot or has_off_from):
            emitted_groups.add((gid, "missing_hot"))
            findings.append(
                Finding(
                    "incomplete_rung",
                    "warning",
                    f"{ctx.sheet.id}:{anchor.id} rung has no path to {ctx.hot}",
                    sheet=ctx.sheet.id,
                    ref=anchor.id,
                    target="missing_hot",
                    x=anchor.x,
                    y=anchor.y,
                )
            )
        if not (has_ret or has_off_to):
            emitted_groups.add((gid, "missing_return"))
            findings.append(
                Finding(
                    "incomplete_rung",
                    "warning",
                    f"{ctx.sheet.id}:{anchor.id} rung has no path to {ctx.ret}",
                    sheet=ctx.sheet.id,
                    ref=anchor.id,
                    target="missing_return",
                    x=anchor.x,
                    y=anchor.y,
                )
            )

    # Pin-level pass-through segments (no crossing loads, supplies, or rails)
    # catch branched sub-rungs that stop short even when a sibling branch completes.
    seg_of: dict[Node, int] = {}
    seg_hot: list[bool] = []
    seg_ret: list[bool] = []
    seg_off_from: list[bool] = []
    seg_off_to: list[bool] = []
    seg_supply: list[bool] = []

    for node in ctx.pin_adj:
        if node[0] != "PIN" or node in seg_of:
            continue
        sid = len(seg_hot)
        s_hot = False
        s_ret = False
        s_off_from = False
        s_off_to = False
        s_sup = False
        queue: deque[Node] = deque([node])
        seg_of[node] = sid
        while queue:
            cur = queue.popleft()
            cid = cur[1]
            comp = ctx.comp_map.get(cid)
            dev = ctx.dev_map.get(cid)
            if _is_supply(dev):
                s_sup = True
            if comp is not None:
                of_f, of_t = _offpage_flags(dev, comp)
                s_off_from = s_off_from or of_f
                s_off_to = s_off_to or of_t
            for nxt in ctx.pin_adj.get(cur, ()):
                if nxt == hot_node:
                    s_hot = True
                elif nxt == ret_node:
                    s_ret = True
                elif nxt[0] == "PIN" and nxt not in seg_of:
                    seg_of[nxt] = sid
                    queue.append(nxt)
        seg_hot.append(s_hot)
        seg_ret.append(s_ret)
        seg_off_from.append(s_off_from)
        seg_off_to.append(s_off_to)
        seg_supply.append(s_sup)

    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if dev is None or len(dev.pins) != 2 or not _is_load_device(dev, comp):
            continue
        wired = ctx.wired_pins.get(comp.id)
        if not wired:
            continue
        n1 = _pin_node(comp.id, dev.pins[0].id)
        n2 = _pin_node(comp.id, dev.pins[1].id)
        s1 = seg_of.get(n1)
        s2 = seg_of.get(n2)
        if (s1 is not None and seg_supply[s1]) or (s2 is not None and seg_supply[s2]):
            continue
        s1_hot = s1 is not None and (seg_hot[s1] or seg_off_from[s1])
        s1_ret = s1 is not None and (seg_ret[s1] or seg_off_to[s1])
        s2_hot = s2 is not None and (seg_hot[s2] or seg_off_from[s2])
        s2_ret = s2 is not None and (seg_ret[s2] or seg_off_to[s2])
        if (s1_hot and s2_ret) or (s2_hot and s1_ret):
            continue
        gid = ctx.comp_group.get(comp.id, -1)
        if not (s1_hot or s2_hot):
            if (gid, "missing_hot") not in emitted_groups:
                findings.append(
                    Finding(
                        "incomplete_rung",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} branch has no path to {ctx.hot}",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target="missing_hot",
                        x=comp.x,
                        y=comp.y,
                    )
                )
        if not (s1_ret or s2_ret):
            if (gid, "missing_return") not in emitted_groups:
                findings.append(
                    Finding(
                        "incomplete_rung",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} branch has no path to {ctx.ret}",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target="missing_return",
                        x=comp.x,
                        y=comp.y,
                    )
                )
        elif (s1_hot or s2_hot) and (s1_ret or s2_ret):
            missing_target = "missing_hot" if (s2_ret and not s1_hot) else "missing_return"
            if (gid, missing_target) not in emitted_groups:
                rail_label = ctx.ret if missing_target == "missing_return" else ctx.hot
                findings.append(
                    Finding(
                        "incomplete_rung",
                        "warning",
                        f"{ctx.sheet.id}:{comp.id} branch has no path to {rail_label}",
                        sheet=ctx.sheet.id,
                        ref=comp.id,
                        target=missing_target,
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _coil_energizable(
    ctx: _SheetContext,
    coil_id: str,
    *,
    blocked_comps: set[str] | None = None,
) -> bool:
    """True when ``coil_id`` A1/A2 reach opposite rails in pass-through graph."""

    hot_node = ("RAIL", ctx.hot_up)
    ret_node = ("RAIL", ctx.ret_up)
    blocked = blocked_comps or set()

    def _reach_rails(start: Node) -> tuple[bool, bool]:
        seen: set[Node] = {start}
        queue: deque[Node] = deque([start])
        got_hot = False
        got_ret = False
        while queue:
            cur = queue.popleft()
            for nxt in ctx.pin_adj.get(cur, ()):
                if nxt == hot_node:
                    got_hot = True
                    continue
                if nxt == ret_node:
                    got_ret = True
                    continue
                if cur[0] == "PIN" and nxt[0] == "PIN" and cur[1] == nxt[1] and cur[1] in blocked:
                    continue
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        return (got_hot, got_ret)

    a1_hot, a1_ret = _reach_rails(_pin_node(coil_id, "A1"))
    a2_hot, a2_ret = _reach_rails(_pin_node(coil_id, "A2"))
    return (a1_hot and a2_ret) or (a1_ret and a2_hot)


def _passive_net_map(ctx: _SheetContext) -> dict[Node, int]:
    """Connected component IDs in the wire + terminal + node graph (no switches)."""

    net_of: dict[Node, int] = {}
    hot_node = ("RAIL", ctx.hot_up)
    ret_node = ("RAIL", ctx.ret_up)
    for node in ctx.passive_adj:
        if node in net_of or node == hot_node or node == ret_node:
            continue
        nid = len(net_of) + 1
        queue: deque[Node] = deque([node])
        net_of[node] = nid
        while queue:
            cur = queue.popleft()
            for nxt in ctx.passive_adj.get(cur, ()):
                if nxt == hot_node or nxt == ret_node:
                    continue
                if nxt not in net_of:
                    net_of[nxt] = nid
                    queue.append(nxt)
    return net_of


def _check_seal_in_wiring(ctx: _SheetContext) -> list[Finding]:
    from panelcad.core.checks import Finding

    if not ctx.has_rails:
        return []
    findings: list[Finding] = []
    coils: list[tuple[Component, Device, str]] = []
    no_contacts_by_fam: dict[str, list[tuple[Component, str, str]]] = {}
    nc_stops_by_gid: dict[int, list[Component]] = {}

    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if dev is None:
            continue
        wired = ctx.wired_pins.get(comp.id) or set()
        gid = ctx.comp_group.get(comp.id, -1)
        pin_ids = {p.id for p in dev.pins}
        if (
            is_coil_control_pin(comp.library_id, "A1")
            and {"A1", "A2"} <= pin_ids
            and {"A1", "A2"} <= wired
        ):
            fam = _family_tag(comp, dev)
            if fam:
                coils.append((comp, dev, fam))
        if (
            symbol_role(dev) == "contact"
            and contact_state(dev) == "NO"
            and len(dev.pins) == 2
            and {dev.pins[0].id, dev.pins[1].id} <= wired
        ):
            fam = _family_tag(comp, dev)
            if fam:
                no_contacts_by_fam.setdefault(fam, []).append(
                    (comp, dev.pins[0].id, dev.pins[1].id)
                )
        if gid >= 0 and _is_nc_stop_or_ol(comp, dev) and wired:
            nc_stops_by_gid.setdefault(gid, []).append(comp)

    if not coils or not no_contacts_by_fam:
        return []
    passive_nets = _passive_net_map(ctx)

    for coil, _cdev, fam in coils:
        cgid = ctx.comp_group.get(coil.id, -1)
        if cgid < 0:
            continue
        matches = [
            item
            for item in no_contacts_by_fam.get(fam, ())
            if ctx.comp_group.get(item[0].id, -2) == cgid
        ]
        if not matches:
            continue
        net_a1 = passive_nets.get(_pin_node(coil.id, "A1"))
        net_a2 = passive_nets.get(_pin_node(coil.id, "A2"))
        stops = nc_stops_by_gid.get(cgid, ())

        for contact, kp1, kp2 in matches:
            nk1 = passive_nets.get(_pin_node(contact.id, kp1))
            nk2 = passive_nets.get(_pin_node(contact.id, kp2))
            energ_closed = _coil_energizable(ctx, coil.id)
            energ_open = _coil_energizable(ctx, coil.id, blocked_comps={contact.id})

            if energ_closed and not energ_open:
                findings.append(
                    Finding(
                        "seal_in_wiring",
                        "error",
                        f"{ctx.sheet.id}:{contact.id} is in series with {coil.id} "
                        "(coil cannot energize to close its own seal-in)",
                        sheet=ctx.sheet.id,
                        ref=coil.id,
                        target=f"{contact.id}:series",
                        x=contact.x,
                        y=contact.y,
                    )
                )

            if nk1 is not None and nk1 == nk2:
                findings.append(
                    Finding(
                        "seal_in_wiring",
                        "error",
                        f"{ctx.sheet.id}:{contact.id} ({coil.id}) is directly shorted "
                        "by wire/terminal",
                        sheet=ctx.sheet.id,
                        ref=coil.id,
                        target=f"{contact.id}:bypassed",
                        x=contact.x,
                        y=contact.y,
                    )
                )

            if (
                net_a1 is not None
                and net_a2 is not None
                and net_a1 != net_a2
                and nk1 is not None
                and nk2 is not None
                and ((nk1 == net_a1 and nk2 == net_a2) or (nk1 == net_a2 and nk2 == net_a1))
            ):
                findings.append(
                    Finding(
                        "seal_in_wiring",
                        "error",
                        f"{ctx.sheet.id}:{contact.id} is wired across {coil.id} coil",
                        sheet=ctx.sheet.id,
                        ref=coil.id,
                        target=f"{contact.id}:across_coil",
                        x=contact.x,
                        y=contact.y,
                    )
                )

            if energ_closed and energ_open:
                for stop in stops:
                    if stop.id == contact.id:
                        continue
                    energ_no_stop_k_open = _coil_energizable(
                        ctx, coil.id, blocked_comps={contact.id, stop.id}
                    )
                    energ_no_stop_k_closed = _coil_energizable(
                        ctx, coil.id, blocked_comps={stop.id}
                    )
                    if not energ_no_stop_k_open and energ_no_stop_k_closed:
                        findings.append(
                            Finding(
                                "seal_in_wiring",
                                "error",
                                f"{ctx.sheet.id}:{contact.id} seal-in bypasses "
                                f"NC stop/overload {stop.id} for {coil.id}",
                                sheet=ctx.sheet.id,
                                ref=coil.id,
                                target=f"{contact.id}:bypasses_stop",
                                x=contact.x,
                                y=contact.y,
                            )
                        )
                        break
    return findings


def _check_different_net_touches(
    ctx: _SheetContext, *, compute_routes: bool = True
) -> list[Finding]:
    """Flag routed wires on different nets that share a dot or touch a foreign pin/endpoint."""

    from panelcad.core.checks import Finding
    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet
    from panelcad.core.pin_geometry import pin_world
    from panelcad.core.route import _clean_ortho_points
    from panelcad.render.io_ladder import io_pin_layout, is_io_module
    from panelcad.render.junctions import _point_on, junction_points, sheet_wire_nets
    from panelcad.render.wiring import _ROUTE_CACHE, _route_key, route_sheet_wires

    if not ctx.sheet.wires:
        return []
    if compute_routes:
        try:
            routes = route_sheet_wires(ctx.sheet, ctx.catalog, ctx.project)
        except (KeyError, ValueError):
            return []
    else:
        routes = _ROUTE_CACHE.get(_route_key(ctx.sheet, ctx.project, ctx.catalog)) or {}
    if not routes:
        return []

    net_of = sheet_wire_nets(ctx.sheet)
    cleaned = {
        wid: _clean_ortho_points(pts)
        for wid, pts in routes.items()
        if len(pts) >= 2
    }
    if not cleaned:
        return []

    hand_io = is_io_sheet(ctx.sheet) and not is_generated_io_sheet(ctx.sheet)
    pins: list[tuple[str, str, float, float]] = []
    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if dev is None:
            continue
        hidden = {str(pid) for pid in (comp.properties.get("hidden_pins") or [])}
        if hand_io and is_io_module(dev):
            laid = io_pin_layout(dev)
            scale = comp.visual_scale()
            for pid, (lx, ly) in laid.items():
                if pid not in hidden:
                    pins.append((comp.id, pid, comp.x + lx * scale, comp.y + ly * scale))
        else:
            for pin in dev.pins:
                if pin.id not in hidden:
                    px, py = pin_world(comp, pin)
                    pins.append((comp.id, pin.id, px, py))

    findings: list[Finding] = []
    seen_pairs: set[tuple[str, str]] = set()
    pin_pts = [(px, py, cid) for cid, _pid, px, py in pins]

    # 1. Geometric junction dots (unfiltered by net) touching >= 2 distinct electrical nets.
    for jx, jy in junction_points(routes, pin_pts):
        hit_nets: dict[str, list[str]] = {}
        for wid, pts in cleaned.items():
            for a, b in zip(pts, pts[1:]):
                if _point_on(jx, jy, a.x, a.y, b.x, b.y):
                    hit_nets.setdefault(net_of.get(wid, wid), []).append(wid)
                    break
        if len(hit_nets) >= 2:
            wlist = sorted(w for ws in hit_nets.values() for w in ws)
            pair = (wlist[0], wlist[1])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                findings.append(
                    Finding(
                        "different_net_touch",
                        "error",
                        f"{ctx.sheet.id}: wires {pair[0]} and {pair[1]} on different nets "
                        f"meet at false junction ({jx:.1f}, {jy:.1f})",
                        sheet=ctx.sheet.id,
                        ref=pair[0],
                        target=pair[1],
                        x=jx,
                        y=jy,
                    )
                )

    # 2. Wire endpoints or real bend vertices touching a different-net wire.
    wids = sorted(cleaned)
    for i, wa in enumerate(wids):
        pts_a = cleaned[wa]
        na = net_of.get(wa, wa)
        for wb in wids[i + 1 :]:
            if na == net_of.get(wb, wb):
                continue
            pair = (wa, wb)
            if pair in seen_pairs:
                continue
            pts_b = cleaned[wb]
            hit_xy: tuple[float, float] | None = None
            for src_pts, dst_pts in ((pts_a, pts_b), (pts_b, pts_a)):
                last_idx = len(src_pts) - 1
                for idx, pt in enumerate(src_pts):
                    limit = 1.0 if (idx == 0 or idx == last_idx) else 0.45
                    for a, b in zip(dst_pts, dst_pts[1:]):
                        if point_to_segment_dist(pt.x, pt.y, a.x, a.y, b.x, b.y) <= limit:
                            hit_xy = (pt.x, pt.y)
                            break
                    if hit_xy is not None:
                        break
                if hit_xy is not None:
                    break
            if hit_xy is not None:
                seen_pairs.add(pair)
                findings.append(
                    Finding(
                        "different_net_touch",
                        "error",
                        f"{ctx.sheet.id}: wires {wa} and {wb} on different nets "
                        f"touch at ({hit_xy[0]:.1f}, {hit_xy[1]:.1f})",
                        sheet=ctx.sheet.id,
                        ref=wa,
                        target=wb,
                        x=hit_xy[0],
                        y=hit_xy[1],
                    )
                )

    # 3. Wire passing through a foreign component pin.
    net_pins: dict[str, set[str]] = {}
    for wire in ctx.sheet.wires:
        nid = net_of.get(wire.id, wire.id)
        net_pins.setdefault(nid, set()).update((str(wire.frm), str(wire.to)))
    pin_pos: dict[str, tuple[str, float, float]] = {
        f"{cid}.{pid}": (cid, px, py) for cid, pid, px, py in pins
    }
    net_pin_locs: dict[str, set[tuple[str, float, float]]] = {}
    for nid, refs in net_pins.items():
        locs: set[tuple[str, float, float]] = set()
        for ref in refs:
            pos = pin_pos.get(ref)
            if pos is not None:
                locs.add((pos[0], round(pos[1], 4), round(pos[2], 4)))
        net_pin_locs[nid] = locs
    for wid, pts in cleaned.items():
        nid = net_of.get(wid, wid)
        own = net_pins.get(nid, set())
        own_locs = net_pin_locs.get(nid, set())
        for cid, pid, px, py in pins:
            ref = f"{cid}.{pid}"
            if ref in own:
                continue
            # Co-located alias pins on the same component (e.g. T1.1 / T1.H1) share one terminal.
            if (cid, round(px, 4), round(py, 4)) in own_locs:
                continue
            for a, b in zip(pts, pts[1:]):
                if point_to_segment_dist(px, py, a.x, a.y, b.x, b.y) <= 1.0:
                    findings.append(
                        Finding(
                            "different_net_touch",
                            "error",
                            f"{ctx.sheet.id}: wire {wid} passes through foreign pin {ref}",
                            sheet=ctx.sheet.id,
                            ref=wid,
                            target=ref,
                            x=px,
                            y=py,
                        )
                    )
                    break

    return findings


def _segment_intersects_box(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> bool:
    """True when line segment (a, b) intersects axis-aligned box [x0, x1] x [y0, y1]."""

    if x0 >= x1 or y0 >= y1:
        return False
    # Quick AABB reject
    if max(ax, bx) < x0 or min(ax, bx) > x1 or max(ay, by) < y0 or min(ay, by) > y1:
        return False
    # Orthogonal fast path
    if abs(ax - bx) <= 1e-6 or abs(ay - by) <= 1e-6:
        return True
    # Liang-Barsky clip for diagonal segments
    dx = bx - ax
    dy = by - ay
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
        if abs(p) <= 1e-12:
            if q < 0.0:
                return False
            continue
        t = q / p
        if p < 0.0:
            if t > t1:
                return False
            if t > t0:
                t0 = t
        else:
            if t < t0:
                return False
            if t < t1:
                t1 = t
    return t0 <= t1


def note_placement_findings(
    project: Project,
    catalog: Catalog,
    *,
    compute_routes: bool = True,
) -> list[Finding]:
    """Report note boxes that overlap symbols/wires or extend outside the drawing frame."""

    from panelcad.core.checks import Finding
    from panelcad.core.layout import is_notes_device
    from panelcad.core.route import component_aabb
    from panelcad.core.zones import zone_grid
    from panelcad.core.notes_geometry import notes_rect
    from panelcad.render.wiring import route_sheet_wires

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        notes = []
        for comp in sheet.components:
            dev = catalog.devices.get(comp.library_id)
            if dev is not None and is_notes_device(dev):
                notes.append((comp, dev))
        if not notes:
            continue

        grid = zone_grid(sheet)
        fx0, fy0, fx1, fy1 = grid.wx, grid.wy, grid.wx + grid.ww, grid.wy + grid.wh

        other_bodies: list[tuple[str, tuple[float, float, float, float]]] = []
        for comp in sheet.components:
            dev = catalog.devices.get(comp.library_id)
            if dev is None or is_notes_device(dev):
                continue
            cat = (dev.category or "").lower()
            if cat.startswith("connection.") and "terminal" not in cat:
                continue
            s = comp.visual_scale()
            ow = float(dev.schematic_width) * s
            oh = float(dev.schematic_height) * s
            other_bodies.append(
                (comp.id, component_aabb(comp.x, comp.y, ow, oh, int(comp.rotation or 0), bool(comp.mirror)))
            )

        routes: dict[str, list] = {}
        if compute_routes and sheet.wires:
            try:
                routes = route_sheet_wires(sheet, catalog, project=project)
            except (KeyError, ValueError, IndexError):
                routes = {}

        for comp, dev in notes:
            nx, ny, nw, nh = notes_rect(comp, sheet=sheet)
            px0, py0, px1, py1 = nx, ny, nx + nw, ny + nh
            if px0 < fx0 - 0.6 or py0 < fy0 - 0.6 or px1 > fx1 + 0.6 or py1 > fy1 + 0.6:
                findings.append(
                    Finding(
                        "note_outside_frame",
                        "warning",
                        f"{sheet.id}:{comp.id} note box extends outside the drawing frame",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=nx,
                        y=ny,
                    )
                )
            for oid, (ox0, oy0, ox1, oy1) in other_bodies:
                if min(px1, ox1) - max(px0, ox0) > 0.6 and min(py1, oy1) - max(py0, oy0) > 0.6:
                    findings.append(
                        Finding(
                            "note_overlap",
                            "warning",
                            f"{sheet.id}:{comp.id} note box overlaps symbol {oid}",
                            sheet=sheet.id,
                            ref=comp.id,
                            target=oid,
                            x=nx,
                            y=ny,
                        )
                    )
            if routes:
                ix0, iy0, ix1, iy1 = px0 + 0.6, py0 + 0.6, px1 - 0.6, py1 - 0.6
                hit_wires: list[str] = []
                for wire in sheet.wires:
                    pts = routes.get(wire.id) or []
                    if any(
                        _segment_intersects_box(a.x, a.y, b.x, b.y, ix0, iy0, ix1, iy1)
                        for a, b in zip(pts, pts[1:])
                    ):
                        hit_wires.append(str(wire.number or wire.label or wire.id))
                if hit_wires:
                    shown = ", ".join(hit_wires[:4])
                    extra = f" (+{len(hit_wires) - 4} more)" if len(hit_wires) > 4 else ""
                    findings.append(
                        Finding(
                            "note_overlap",
                            "warning",
                            f"{sheet.id}:{comp.id} note box overlaps wire(s) {shown}{extra}",
                            sheet=sheet.id,
                            ref=comp.id,
                            target="wires",
                            x=nx,
                            y=ny,
                        )
                    )
    return findings


def _is_safety_relay_device(comp: Component, dev: Device | None) -> bool:
    if dev is None:
        return False
    cat = (dev.category or "").lower()
    lib = (comp.library_id or dev.library_id or "").lower()
    pin_upper = {p.id.upper() for p in dev.pins}
    return cat.startswith("switching.safety") or "safety_relay" in lib or {"S11", "S12"} <= pin_upper


def _check_safety_test_pulse(ctx: _SheetContext) -> list[Finding]:
    """Flag safety-relay test-pulse outputs tied to +24V/0V, input bypasses, bridges, or cross-shorts.

    Checks S11, S21 (dual-channel E-stop test pulses) and S33 (monitored reset
    pulse output) against +24V supply shorts, S11/S21 against 0V/GND/COM/-24V
    return shorts, and safety inputs S12/S22 against direct +24V bypasses.
    Safety output contacts (13/14, 23/24, 33/34) are never flagged.
    """

    from panelcad.core.checks import Finding

    safety_relays: list[tuple[Component, Device]] = []
    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if _is_safety_relay_device(comp, dev) and dev is not None:
            safety_relays.append((comp, dev))
    if not safety_relays:
        return []

    passive_nets = _passive_net_map(ctx)
    hot_node: Node | None = ("RAIL", ctx.hot_up) if ctx.has_rails and ctx.hot_up else None
    ret_node: Node | None = ("RAIL", ctx.ret_up) if ctx.has_rails and ctx.ret_up else None

    # Gather passive nets connected to a positive DC control supply or DC return rail.
    supply_nets: set[int] = set()
    return_nets: set[int] = set()
    if hot_node is not None:
        for nxt in ctx.passive_adj.get(hot_node, ()):
            nid = passive_nets.get(nxt)
            if nid is not None:
                supply_nets.add(nid)
    if ret_node is not None:
        for nxt in ctx.passive_adj.get(ret_node, ()):
            nid = passive_nets.get(nxt)
            if nid is not None:
                return_nets.add(nid)

    for comp in ctx.sheet.components:
        dev = ctx.dev_map.get(comp.id)
        if dev is None:
            continue
        cat = (dev.category or "").lower()
        if cat.startswith("power.supply"):
            for pin in dev.pins:
                pid_low = pin.id.lower()
                if pid_low in {"plus", "+24v", "24v", "v+", "+"}:
                    nid = passive_nets.get(_pin_node(comp.id, pin.id))
                    if nid is not None:
                        supply_nets.add(nid)
                elif pid_low in {"minus", "-24v", "0v", "v-", "-", "com", "gnd"}:
                    nid = passive_nets.get(_pin_node(comp.id, pin.id))
                    if nid is not None:
                        return_nets.add(nid)
        elif cat == "connection.ground":
            for pin in dev.pins:
                nid = passive_nets.get(_pin_node(comp.id, pin.id))
                if nid is not None:
                    return_nets.add(nid)

    for wire in ctx.sheet.wires:
        vals = [str(val or "").strip() for val in (wire.number, wire.net, wire.label) if str(val or "").strip()]
        is_pos = any(_POS_SUPPLY_RE.match(v) for v in vals)
        is_ret = any(_RET_SUPPLY_RE.match(v) for v in vals)
        if not is_pos and not is_ret:
            continue
        for end in (wire.frm, wire.to):
            node = _endpoint_node(end, ctx.hot, ctx.ret)
            if node is None and "." in str(end or ""):
                node = _endpoint_node(end, "", "")
            if node is not None:
                nid = passive_nets.get(node)
                if nid is not None:
                    if is_pos:
                        supply_nets.add(nid)
                    if is_ret:
                        return_nets.add(nid)

    findings: list[Finding] = []
    for ks, dev in safety_relays:
        pin_lookup = {p.id.upper(): p.id for p in dev.pins}
        wired = ctx.wired_pins.get(ks.id) or set()

        ks_supply_nets = set(supply_nets)
        a1_id = pin_lookup.get("A1")
        if a1_id and a1_id in wired:
            a1_nid = passive_nets.get(_pin_node(ks.id, a1_id))
            if a1_nid is not None:
                ks_supply_nets.add(a1_nid)

        ks_return_nets = set(return_nets)
        a2_id = pin_lookup.get("A2")
        if a2_id and a2_id in wired:
            a2_nid = passive_nets.get(_pin_node(ks.id, a2_id))
            if a2_nid is not None:
                ks_return_nets.add(a2_nid)

        def _pin_net(upper_id: str) -> tuple[str | None, int | None, bool, bool]:
            actual = pin_lookup.get(upper_id)
            if not actual or actual not in wired:
                return (actual, None, False, False)
            pnode = _pin_node(ks.id, actual)
            nid = passive_nets.get(pnode)
            on_hot = hot_node is not None and hot_node in ctx.passive_adj.get(pnode, ())
            on_ret = ret_node is not None and ret_node in ctx.passive_adj.get(pnode, ())
            return (actual, nid, on_hot, on_ret)

        flagged_supply: set[str] = set()
        flagged_return: set[str] = set()
        for pulse_key, msg_tail in (
            ("S11", "test-pulse output S11 is tied directly to +24V supply (defeats dual-channel cross-short monitoring)"),
            ("S21", "test-pulse output S21 is tied directly to +24V supply (defeats dual-channel cross-short monitoring)"),
            ("S33", "start/reset pulse output S33 is tied directly to +24V supply (defeats monitored reset)"),
        ):
            actual, nid, on_hot, _on_ret = _pin_net(pulse_key)
            if not actual:
                continue
            if on_hot or (nid is not None and nid in ks_supply_nets):
                flagged_supply.add(pulse_key)
                findings.append(
                    Finding(
                        "safety_test_pulse",
                        "error",
                        f"{ctx.sheet.id}:{ks.id} {msg_tail}",
                        sheet=ctx.sheet.id,
                        ref=ks.id,
                        target=actual,
                        x=ks.x,
                        y=ks.y,
                    )
                )

        # Test-pulse outputs shorted to 0V / GND / COM / -24V return rail.
        for pulse_key in ("S11", "S21"):
            actual, nid, _on_hot, on_ret = _pin_net(pulse_key)
            if not actual:
                continue
            if on_ret or (nid is not None and nid in ks_return_nets):
                flagged_return.add(pulse_key)
                findings.append(
                    Finding(
                        "safety_test_pulse",
                        "error",
                        f"{ctx.sheet.id}:{ks.id} test-pulse output {actual} is shorted to 0V/return rail",
                        sheet=ctx.sheet.id,
                        ref=ks.id,
                        target=actual,
                        x=ks.x,
                        y=ks.y,
                    )
                )

        # Safety inputs tied directly to +24V bypass the E-stop / test-pulse channel.
        for in_key in ("S12", "S22"):
            actual, nid, on_hot, _on_ret = _pin_net(in_key)
            if not actual:
                continue
            if on_hot or (nid is not None and nid in ks_supply_nets):
                flagged_supply.add(in_key)
                findings.append(
                    Finding(
                        "safety_test_pulse",
                        "error",
                        f"{ctx.sheet.id}:{ks.id} safety input {actual} is tied directly to +24V supply (bypasses E-stop / test-pulse channel)",
                        sheet=ctx.sheet.id,
                        ref=ks.id,
                        target=actual,
                        x=ks.x,
                        y=ks.y,
                    )
                )

        # Direct bypass/bridge across E-stop channels.
        for p_out_k, p_in_k in (("S11", "S12"), ("S21", "S22")):
            a_out, n_out, _, _ = _pin_net(p_out_k)
            a_in, n_in, _, _ = _pin_net(p_in_k)
            if a_out and a_in and n_out is not None and n_out == n_in:
                findings.append(
                    Finding(
                        "safety_test_pulse",
                        "error",
                        f"{ctx.sheet.id}:{ks.id} safety channel {a_out}/{a_in} is bridged/bypassed",
                        sheet=ctx.sheet.id,
                        ref=ks.id,
                        target=f"{a_out}-{a_in}",
                        x=ks.x,
                        y=ks.y,
                    )
                )

        # Reset contact bridged in parallel (S33 and S34 share the same passive net).
        a33, n33, _, _ = _pin_net("S33")
        a34, n34, _, _ = _pin_net("S34")
        if a33 and a34 and n33 is not None and n33 == n34:
            findings.append(
                Finding(
                    "safety_test_pulse",
                    "error",
                    f"{ctx.sheet.id}:{ks.id} reset circuit {a33}/{a34} is bridged/bypassed",
                    sheet=ctx.sheet.id,
                    ref=ks.id,
                    target=f"{a33}-{a34}",
                    x=ks.x,
                    y=ks.y,
                )
            )

        # Cross-channel short between S11/S21 or S12/S22.
        for k1, k2 in (("S11", "S21"), ("S12", "S22")):
            if (k1 in flagged_supply and k2 in flagged_supply) or (
                k1 in flagged_return and k2 in flagged_return
            ):
                continue
            a1, n1, _, _ = _pin_net(k1)
            a2, n2, _, _ = _pin_net(k2)
            if a1 and a2 and n1 is not None and n1 == n2:
                findings.append(
                    Finding(
                        "safety_test_pulse",
                        "error",
                        f"{ctx.sheet.id}:{ks.id} cross-channel short between {a1} and {a2}",
                        sheet=ctx.sheet.id,
                        ref=ks.id,
                        target=f"{a1}-{a2}",
                        x=ks.x,
                        y=ks.y,
                    )
                )

    return findings


def print_sanity_findings(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    compute_routes: bool = True,
) -> list[Finding]:
    """Run print-sanity circuit checks across all schematic and I/O sheets."""

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        cmap = (
            comp_by_id[id(sheet)]
            if comp_by_id is not None and id(sheet) in comp_by_id
            else {comp.id: comp for comp in sheet.components}
        )
        ctx = _build_context(sheet, project, catalog, cmap)
        findings.extend(_check_rail_to_rail_short(ctx))
        findings.extend(_check_open_ended_devices(ctx))
        findings.extend(_check_safety_test_pulse(ctx))
        findings.extend(_check_incomplete_rungs(ctx))
        findings.extend(_check_seal_in_wiring(ctx))
        findings.extend(_check_different_net_touches(ctx, compute_routes=compute_routes))
    return findings
