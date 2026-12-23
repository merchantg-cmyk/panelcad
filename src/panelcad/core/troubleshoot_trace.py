"""Interactive net/path tracing and global search for Troubleshoot mode.

Read-only pure core module built on top of ``core.troubleshoot``,
``core.troubleshoot_guide``, ``core.xref_index``, and ``core.from_to``.
Does not import Qt or any upper layer and never mutates the project.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from panelcad.core.electrical import SCHEMATIC_KINDS, symbol_role, terminal_identity
from panelcad.core.from_to import from_to_rows
from panelcad.core.models import Component, Device, Project, Sheet
from panelcad.core.troubleshoot import (
    Graph,
    Net,
    build_graph,
    circuit_for,
    plc_point,
)
from panelcad.core.troubleshoot_guide import guide
from panelcad.core.wire_numbering import is_feedthrough_terminal, split_end
from panelcad.core.xref import component_location, is_offpage_component, xref_style
from panelcad.core.xref_index import QueryError, device_index_rows
from panelcad.core.zones import sheet_number
from panelcad.library.catalog import Catalog


def _device(catalog: Catalog, comp: Component) -> Device | None:
    return catalog.devices.get(comp.library_id)


def _sheet_meta(project: Project, sheet_id: str) -> dict[str, str]:
    try:
        sheet = project.sheet(sheet_id)
    except KeyError:
        return {"id": sheet_id, "number": "", "title": sheet_id}
    num = sheet_number(project.sheets, sheet.id)
    return {"id": sheet.id, "number": str(num or ""), "title": sheet.title or sheet.id}


def _default_symptom(comp: Component | None, device: Device | None, *, is_plc_in: bool = False, is_plc_out: bool = False) -> str:
    if is_plc_in:
        return "plc_input_not_seen"
    if is_plc_out:
        return "plc_output_on_load_off"
    if device is None:
        return "motor_wont_start"
    cat = (device.category or "").lower()
    lid = (device.library_id or "").lower()
    role = symbol_role(device)
    if cat.startswith("drive.") or role == "drive":
        return "vfd_faulted"
    if cat.startswith("power.supply") or cat.startswith("power.transformer") or "fuse" in cat or ".fuses." in lid:
        return "no_control_power"
    if role == "plc":
        return "plc_input_not_seen"
    return "motor_wont_start"


def _net_adjacency(graph: Graph) -> dict[str, set[str]]:
    """Build cross-sheet net adjacency through off-page links and feed-through terminals."""

    adj: dict[str, set[str]] = defaultdict(set)

    # 1. Explicit feed-through terminal edges already identified by build_graph.
    for edge in graph.edges:
        placed = graph.devices.get((edge.sheet_id, edge.ref.casefold()))
        is_term = edge.kind == "terminal"
        if not is_term and placed is not None:
            is_term = is_feedthrough_terminal(placed.comp, graph.catalog)
        if is_term:
            adj[edge.net_a].add(edge.net_b)
            adj[edge.net_b].add(edge.net_a)

    # 2. Off-page components sharing a non-empty ``link`` property across sheets,
    #    plus terminal blocks sharing the same strip:terminal identity.
    by_link: dict[str, set[str]] = defaultdict(set)
    by_terminal_id: dict[str, set[str]] = defaultdict(set)

    for (sheet_id, ref_cf, _pin_cf), net_key in graph.pin_net.items():
        placed = graph.devices.get((sheet_id, ref_cf))
        if placed is None:
            continue
        device = placed.device
        comp = placed.comp
        if device is not None and is_offpage_component(comp, device):
            link = str((comp.properties or {}).get("link") or "").strip().casefold()
            if link:
                by_link[link].add(net_key)
        if device is not None and symbol_role(device) == "terminal":
            ident = terminal_identity(comp, device)
            if ident is not None:
                strip, term = ident
                by_terminal_id[f"{strip.casefold()}:{term.casefold()}"].add(net_key)

    for group in (*by_link.values(), *by_terminal_id.values()):
        if len(group) < 2:
            continue
        items = list(group)
        head = items[0]
        for other in items[1:]:
            adj[head].add(other)
            adj[other].add(head)

    return adj


def _expand_nets(graph: Graph, start_keys: set[str]) -> set[str]:
    if not start_keys:
        return set()
    adj = _net_adjacency(graph)
    visited: set[str] = set()
    queue = deque(key for key in start_keys if key in graph.nets)
    while queue:
        key = queue.popleft()
        if key in visited:
            continue
        visited.add(key)
        for nxt in adj.get(key, ()):
            if nxt not in visited and nxt in graph.nets:
                queue.append(nxt)
    return visited


def _start_nets_for_wire(graph: Graph, wire_id: str, sheet_id: str) -> tuple[set[str], str, str, str]:
    found: set[str] = set()
    focus_wire = ""
    focus_sheet = sheet_id
    selected_net = ""
    for key, net in graph.nets.items():
        for sid, wire in net.wires:
            if wire.id == wire_id and (not sheet_id or sid == sheet_id):
                found.add(key)
                focus_wire = str(wire.number or "").strip()
                focus_sheet = sid
                selected_net = str(wire.net or "").strip()
    return found, focus_wire, focus_sheet, selected_net


def _start_nets_for_number(graph: Graph, wire_number: str) -> set[str]:
    want = wire_number.strip().casefold()
    found: set[str] = set()
    for key, net in graph.nets.items():
        for _sid, wire in net.wires:
            if str(wire.number or "").strip().casefold() == want:
                found.add(key)
    return found


def _start_nets_for_name(graph: Graph, net_name: str) -> set[str]:
    want = net_name.strip().casefold()
    found: set[str] = set()
    for key, net in graph.nets.items():
        for _sid, wire in net.wires:
            if str(wire.net or "").strip().casefold() == want:
                found.add(key)
    return found


def _start_nets_for_endpoint(graph: Graph, endpoint: str, sheet_id: str) -> set[str]:
    ref, pin = split_end(endpoint)
    found: set[str] = set()
    ref_cf = ref.casefold()
    pin_cf = pin.casefold()
    for (sid, r_cf, p_cf), net_key in graph.pin_net.items():
        if sheet_id and sid != sheet_id:
            continue
        if r_cf == ref_cf and (not pin_cf or p_cf == pin_cf):
            found.add(net_key)
    if not found and sheet_id:
        # Retry across all sheets if sheet_id did not match.
        for (_sid, r_cf, p_cf), net_key in graph.pin_net.items():
            if r_cf == ref_cf and (not pin_cf or p_cf == pin_cf):
                found.add(net_key)
    if not found and not pin:
        # Endpoint might be a rail name.
        want = ref.casefold()
        for key, net in graph.nets.items():
            for ep in net.endpoints:
                if ep.kind == "rail" and ep.ref.casefold() == want:
                    found.add(key)
    return found


def _endpoint_display(graph: Graph, sheet_id: str, ref: str, pin: str, kind: str) -> tuple[str, str, str, str]:
    """Return ``(display, zone, page_zone, location)`` for one endpoint."""

    if kind == "rail":
        return ref, "", "", f"{sheet_id} {ref}"
    placed = graph.devices.get((sheet_id, ref.casefold()))
    if placed is None:
        disp = f"{ref}:{pin}" if pin else ref
        return disp, "", "", disp
    display = f"{ref}:{pin}" if pin else ref
    if placed.device is not None and symbol_role(placed.device) == "terminal":
        ident = terminal_identity(placed.comp, placed.device)
        if ident is not None:
            display = f"{ident[0]}:{ident[1]}"
    loc = component_location(graph.project, placed.sheet, placed.comp, placed.device)
    style = xref_style(graph.project, placed.sheet)
    return display, loc.zone(), f"{loc.sheet_no}-{loc.zone()}", loc.display(style)


def _find_placed(project: Project, catalog: Catalog, ref: str, sheet_id: str = "") -> tuple[Sheet, Component, Device | None] | None:
    ref_cf = ref.strip().casefold()
    if not ref_cf:
        return None
    if sheet_id:
        try:
            sheet = project.sheet(sheet_id)
        except KeyError:
            sheet = None
        if sheet is not None:
            for comp in sheet.components:
                if comp.id.casefold() == ref_cf:
                    return sheet, comp, _device(catalog, comp)
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            if comp.id.casefold() == ref_cf:
                return sheet, comp, _device(catalog, comp)
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id.casefold() == ref_cf:
                return sheet, comp, _device(catalog, comp)
    return None


def _filter_from_to(
    project: Project,
    catalog: Catalog,
    *,
    wire_numbers: set[str],
    devices: set[str],
    endpoints: set[str],
) -> list[dict[str, str]]:
    wn_cf = {item.casefold() for item in wire_numbers if item}
    dev_cf = {item.casefold() for item in devices if item}
    ep_cf = {item.casefold() for item in endpoints if item}
    rows: list[dict[str, str]] = []
    for row in from_to_rows(project, catalog, sort="number"):
        num = str(row.get("wire_number") or "").strip().casefold()
        frm = str(row.get("from") or "").strip()
        to = str(row.get("to") or "").strip()
        frm_tag = frm.split(":", 1)[0].casefold()
        to_tag = to.split(":", 1)[0].casefold()
        if (
            (num and num in wn_cf)
            or (frm.casefold() in ep_cf)
            or (to.casefold() in ep_cf)
            or (not wn_cf and not ep_cf and (frm_tag in dev_cf or to_tag in dev_cf))
        ):
            rows.append(row)
    return rows


def _merge_csv_tokens(*values: str) -> str:
    seen: list[str] = []
    seen_cf: set[str] = set()
    for val in values:
        for raw in str(val or "").split(","):
            token = raw.strip()
            if token and token.casefold() not in seen_cf:
                seen_cf.add(token.casefold())
                seen.append(token)
    return ",".join(seen)


def _pick_merged_element(rows: list[dict[str, str]]) -> str:
    elements: list[str] = []
    for row in rows:
        elem = str(row.get("element") or row.get("role") or "").strip()
        if elem and elem not in elements:
            elements.append(elem)
    if len(elements) <= 1:
        return elements[0] if elements else ""
    elem_set = set(elements)
    if "operator" in elem_set:
        elements = [e for e in elements if e != "main_poles"]
    if "breaker" in elem_set or "disconnect" in elem_set:
        elements = [e for e in elements if e != "main_poles"]
    roles = {str(row.get("role") or "").strip() for row in rows}
    if "coil" in elements and "contactor" in elements:
        if "main_poles" in elements or "poles" in roles:
            elements = [e for e in elements if e != "coil"]
        else:
            elements = [e for e in elements if e != "contactor"]
    return ", ".join(elements)


def _dedup_xref_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Collapse duplicate rows for the same device/ref at the same sheet and zone."""

    grouped: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    order: list[tuple[str, str, str]] = []
    for row in rows:
        ref_key = str(row.get("ref") or row.get("device") or "").strip().casefold()
        sheet_key = str(row.get("sheet") or "").strip().casefold()
        zone_key = str(row.get("page_zone") or row.get("zone") or "").strip().casefold()
        key = (ref_key, sheet_key, zone_key)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)

    merged: list[dict[str, str]] = []
    for key in order:
        group = grouped[key]
        if len(group) == 1:
            merged.append(dict(group[0]))
            continue
        base = dict(group[0])
        base["element"] = _pick_merged_element(group)
        base["wires"] = _merge_csv_tokens(*(str(item.get("wires") or "") for item in group))
        best_terms = max((str(item.get("terminals") or "") for item in group), key=len, default="")
        if best_terms:
            base["terminals"] = best_terms
        for field in ("state", "contact_no", "address", "field_device", "see", "see_sheet"):
            if not base.get(field):
                for item in group[1:]:
                    if item.get(field):
                        base[field] = item[field]
                        break
        merged.append(base)
    return merged


def _filter_xrefs(project: Project, catalog: Catalog, devices: list[str]) -> list[dict[str, str]]:
    wanted = {item.casefold() for item in devices if item}
    if not wanted:
        return []
    rows: list[dict[str, str]] = []
    for row in device_index_rows(project, catalog):
        if row.get("device", "").casefold() in wanted or row.get("ref", "").casefold() in wanted:
            rows.append(row)
    return _dedup_xref_rows(rows)


def _matching_plc_io(
    graph: Graph,
    *,
    devices: set[str],
    wire_numbers: set[str],
    endpoints: set[str],
) -> list[dict[str, str]]:
    dev_cf = {item.casefold() for item in devices if item}
    wn_cf = {item.casefold() for item in wire_numbers if item}
    ep_cf = {item.casefold() for item in endpoints if item}
    matched: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in graph.io:
        module = str(row.get("module") or "")
        address = str(row.get("address") or row.get("point") or "")
        wire = str(row.get("wire") or "").strip()
        field_dev = str(row.get("device") or "")
        key = (module.casefold(), address.casefold())
        if key in seen:
            continue
        mod_pin = f"{module}:{address}".casefold()
        dot_pin = f"{module}.{address}".casefold()
        if (
            (wire and wire.casefold() in wn_cf)
            or (module and module.casefold() in dev_cf)
            or (field_dev and field_dev.casefold() in dev_cf)
            or mod_pin in ep_cf
            or dot_pin in ep_cf
        ):
            seen.add(key)
            matched.append(dict(row))
    return matched


def _safe_checklist(
    project: Project,
    catalog: Catalog,
    ref: str,
    symptom: str,
) -> dict[str, Any] | None:
    if not ref:
        return None
    try:
        return guide(project, catalog, ref, symptom)
    except QueryError:
        return None


def _pick_primary_device(graph: Graph, devices: list[str], preferred: str = "") -> tuple[str, Component | None, Device | None]:
    if preferred:
        placed_match = _find_placed(graph.project, graph.catalog, preferred)
        if placed_match is not None:
            _sh, comp, dev = placed_match
            if dev is None or (not is_offpage_component(comp, dev) and symbol_role(dev) != "terminal"):
                return comp.id, comp, dev
    for tag in devices:
        placed_match = _find_placed(graph.project, graph.catalog, tag)
        if placed_match is None:
            continue
        _sh, comp, dev = placed_match
        if dev is not None and (is_offpage_component(comp, dev) or symbol_role(dev) == "terminal"):
            continue
        return comp.id, comp, dev
    return "", None, None


def _assemble_net_payload(
    graph: Graph,
    net_keys: set[str],
    *,
    kind: str,
    selected: str,
    focus_device: str = "",
    focus_wire: str = "",
    focus_sheet: str = "",
    extra_devices: list[str] | None = None,
    symptom: str = "",
) -> dict[str, Any]:
    nets: list[Net] = [graph.nets[key] for key in sorted(net_keys) if key in graph.nets]
    wire_numbers_set: set[str] = set()
    net_names_set: set[str] = set()
    wire_ids: list[str] = []
    wire_ids_by_sheet: dict[str, list[str]] = defaultdict(list)
    seen_wid: set[str] = set()
    sheet_order: list[str] = []
    voltage: dict[str, Any] | None = None
    voltage_note = ""

    endpoints: list[dict[str, str]] = []
    seen_ep: set[tuple[str, str, str]] = set()
    device_list: list[str] = []
    seen_dev: set[str] = set()

    def _add_dev(tag: str) -> None:
        if tag and tag.casefold() not in seen_dev:
            seen_dev.add(tag.casefold())
            device_list.append(tag)

    for tag in extra_devices or ():
        _add_dev(tag)

    for net in nets:
        if voltage is None and net.voltage is not None:
            voltage = dict(net.voltage)
        if not voltage_note and net.voltage_note:
            voltage_note = net.voltage_note
        for sid, wire in net.wires:
            if sid not in sheet_order:
                sheet_order.append(sid)
            num = str(wire.number or "").strip()
            if num:
                wire_numbers_set.add(num)
            name = str(wire.net or "").strip()
            if name:
                net_names_set.add(name)
            if wire.id and wire.id not in seen_wid:
                seen_wid.add(wire.id)
                wire_ids.append(wire.id)
                wire_ids_by_sheet[sid].append(wire.id)
        for ep in net.endpoints:
            if ep.sheet_id not in sheet_order:
                sheet_order.append(ep.sheet_id)
            key = (ep.sheet_id, ep.ref.casefold(), ep.pin.casefold())
            if key in seen_ep:
                continue
            seen_ep.add(key)
            disp, zone, page_zone, location = _endpoint_display(graph, ep.sheet_id, ep.ref, ep.pin, ep.kind)
            endpoints.append(
                {
                    "ref": ep.ref,
                    "pin": ep.pin,
                    "display": disp,
                    "sheet": ep.sheet_id,
                    "sheet_no": str(sheet_number(graph.project.sheets, ep.sheet_id) or ""),
                    "zone": zone,
                    "page_zone": page_zone,
                    "location": location,
                    "kind": ep.kind,
                }
            )
            if ep.kind == "pin":
                _add_dev(ep.ref)

    if not focus_sheet and sheet_order:
        focus_sheet = sheet_order[0]
    wire_numbers = sorted(wire_numbers_set, key=lambda s: (0, int(s), "") if s.isdigit() else (1, 0, s.casefold()))
    if not focus_wire and wire_numbers:
        focus_wire = wire_numbers[0]

    ep_tokens = {row["display"] for row in endpoints if row.get("display")}
    ep_tokens.update(
        f"{row['ref']}.{row['pin']}" for row in endpoints if row.get("ref") and row.get("pin")
    )
    ep_tokens.update(
        f"{row['ref']}:{row['pin']}" for row in endpoints if row.get("ref") and row.get("pin")
    )
    dev_set = set(device_list)

    cross_refs = _filter_xrefs(graph.project, graph.catalog, device_list)
    from_to = _filter_from_to(
        graph.project,
        graph.catalog,
        wire_numbers=wire_numbers_set,
        devices=dev_set,
        endpoints=ep_tokens,
    )
    plc_io = _matching_plc_io(
        graph,
        devices=dev_set,
        wire_numbers=wire_numbers_set,
        endpoints=ep_tokens,
    )
    sheets = [_sheet_meta(graph.project, sid) for sid in sheet_order]

    primary_ref, primary_comp, primary_dev = _pick_primary_device(graph, device_list, preferred=focus_device)
    chosen_symptom = symptom.strip() if symptom else _default_symptom(
        primary_comp,
        primary_dev,
        is_plc_in=any(str(row.get("direction") or "").upper() in {"DI", "AI", "IN", "INPUT"} for row in plc_io),
        is_plc_out=any(str(row.get("direction") or "").upper() in {"DO", "AO", "OUT", "OUTPUT"} for row in plc_io),
    )
    checklist = _safe_checklist(graph.project, graph.catalog, primary_ref, chosen_symptom) if primary_ref else None

    if not focus_device and primary_ref:
        focus_device = primary_ref

    return {
        "kind": kind,
        "selected": selected,
        "focus_device": focus_device,
        "focus_wire": focus_wire,
        "focus_sheet": focus_sheet,
        "net_names": sorted(net_names_set),
        "wire_numbers": wire_numbers,
        "wire_ids": wire_ids,
        "wire_ids_by_sheet": dict(wire_ids_by_sheet),
        "voltage": voltage,
        "voltage_note": voltage_note,
        "sheets": sheets,
        "devices": device_list,
        "endpoints": endpoints,
        "cross_refs": cross_refs,
        "from_to": from_to,
        "plc_io": plc_io,
        "highlight": {
            "devices": list(device_list),
            "wires": list(wire_numbers),
            "wire_ids": list(wire_ids),
            "focus": focus_device,
            "focus_wire": focus_wire,
            # Empty sheet means keep highlights visible across every sheet in the net.
            "sheet": "",
        },
        "checklist": checklist,
        "checklist_ref": primary_ref,
        "checklist_symptom": chosen_symptom,
    }


def trace_net(
    project: Project,
    catalog: Catalog,
    *,
    wire_id: str = "",
    wire_number: str = "",
    net_name: str = "",
    endpoint: str = "",
    sheet_id: str = "",
    symptom: str = "",
) -> dict[str, Any]:
    """Trace an electrically connected net across sheets (following off-page refs and terminals)."""

    graph = build_graph(project, catalog)
    start_keys: set[str] = set()
    kind = "net"
    selected = ""
    focus_wire = ""
    focus_sheet = sheet_id
    focus_device = ""

    if wire_id:
        start_keys, focus_wire, focus_sheet, found_net = _start_nets_for_wire(graph, wire_id, sheet_id)
        kind = "wire"
        selected = f"Wire {focus_wire}" if focus_wire else (f"Net {found_net}" if found_net else f"Wire {wire_id}")
    elif wire_number:
        start_keys = _start_nets_for_number(graph, wire_number)
        focus_wire = wire_number.strip()
        kind = "wire"
        selected = f"Wire {focus_wire}"
    elif net_name:
        start_keys = _start_nets_for_name(graph, net_name)
        kind = "net"
        selected = f"Net {net_name.strip()}"
    elif endpoint:
        start_keys = _start_nets_for_endpoint(graph, endpoint, sheet_id)
        ref, pin = split_end(endpoint)
        focus_device = ref
        placed = _find_placed(project, catalog, ref, sheet_id)
        if placed is not None and placed[2] is not None and symbol_role(placed[2]) == "terminal":
            kind = "terminal"
            ident = terminal_identity(placed[1], placed[2])
            selected = f"{ident[0]}:{ident[1]}" if ident else endpoint
        else:
            kind = "pin"
            selected = f"{ref}.{pin}" if pin else ref

    expanded = _expand_nets(graph, start_keys)
    return _assemble_net_payload(
        graph,
        expanded,
        kind=kind,
        selected=selected or "(none)",
        focus_device=focus_device,
        focus_wire=focus_wire,
        focus_sheet=focus_sheet,
        symptom=symptom,
    )


def trace_component(
    project: Project,
    catalog: Catalog,
    ref: str,
    *,
    sheet_id: str = "",
    symptom: str = "",
) -> dict[str, Any]:
    """Trace a component (or terminal) and all nets/cross-references connected to it."""

    placed = _find_placed(project, catalog, ref, sheet_id)
    if placed is None:
        return trace_net(project, catalog, endpoint=ref, sheet_id=sheet_id, symptom=symptom)
    sheet, comp, device = placed
    if device is not None and (is_feedthrough_terminal(comp, catalog) or symbol_role(device) == "terminal"):
        ident = terminal_identity(comp, device)
        payload = trace_net(project, catalog, endpoint=comp.id, sheet_id=sheet.id, symptom=symptom)
        payload["kind"] = "terminal"
        payload["selected"] = f"{ident[0]}:{ident[1]}" if ident else comp.id
        payload["focus_device"] = comp.id
        payload["focus_sheet"] = sheet.id
        return payload

    graph = build_graph(project, catalog)
    start_keys = _start_nets_for_endpoint(graph, comp.id, sheet.id)
    if not start_keys:
        # Also include nets on any other placement with the same tag (e.g. coil + contacts across sheets).
        start_keys = _start_nets_for_endpoint(graph, comp.id, "")
    expanded = _expand_nets(graph, start_keys)
    extra_devices = [comp.id]
    try:
        circuit = circuit_for(project, catalog, comp.id)
        for section in (circuit.get("control") or {},):
            for seg in section.get("segments") or []:
                tag = str(seg.get("ref") or "").strip()
                if tag:
                    extra_devices.append(tag)
        for phase in (circuit.get("power") or {}).get("phases") or []:
            for seg in phase.get("segments") or []:
                tag = str(seg.get("ref") or "").strip()
                if tag:
                    extra_devices.append(tag)
    except QueryError:
        pass
    payload = _assemble_net_payload(
        graph,
        expanded,
        kind="component",
        selected=comp.id,
        focus_device=comp.id,
        focus_sheet=sheet.id,
        extra_devices=extra_devices,
        symptom=symptom,
    )
    if not payload["sheets"]:
        payload["sheets"] = [_sheet_meta(project, sheet.id)]
    if not payload["cross_refs"]:
        payload["cross_refs"] = _filter_xrefs(graph.project, graph.catalog, [comp.id])
    if comp.id not in payload["devices"]:
        payload["devices"].insert(0, comp.id)
        payload["highlight"]["devices"] = list(payload["devices"])
    return payload


def trace_plc_point(
    project: Project,
    catalog: Catalog,
    query: str,
    *,
    symptom: str = "",
) -> dict[str, Any]:
    """Trace a PLC I/O address, point label, or tag and its connected net across sheets."""

    info = plc_point(project, catalog, query)
    row = info.get("point") or {}
    module = str(row.get("module") or "")
    address = str(row.get("address") or row.get("point") or "")
    wire = str(row.get("wire") or "").strip()
    sheet_id = str(row.get("sheet") or "")
    direction = str(row.get("direction") or "").upper()
    chosen = symptom.strip() or (
        "plc_output_on_load_off" if direction in {"DO", "AO", "OUT", "OUTPUT"} else "plc_input_not_seen"
    )
    if module and address:
        payload = trace_net(
            project,
            catalog,
            endpoint=f"{module}.{address}",
            sheet_id=sheet_id,
            symptom=chosen,
        )
    elif wire:
        payload = trace_net(project, catalog, wire_number=wire, sheet_id=sheet_id, symptom=chosen)
    else:
        payload = trace_net(project, catalog, net_name=str(row.get("net") or ""), sheet_id=sheet_id, symptom=chosen)
    payload["kind"] = "plc"
    payload["selected"] = f"PLC {address or query}" + (f" ({row['tag']})" if row.get("tag") else "")
    payload["focus_device"] = module or str(row.get("device") or "")
    payload["focus_sheet"] = sheet_id or payload["focus_sheet"]
    if not any(
        str(existing.get("address") or "") == address and str(existing.get("module") or "") == module
        for existing in payload["plc_io"]
    ):
        payload["plc_io"].insert(0, dict(row))
    return payload


def _match_score(needle: str, candidate: str) -> int:
    """Lower is better. 0=exact, 1=prefix, 2=substring, 99=no match."""

    text = candidate.strip().casefold()
    if not needle or not text:
        return 99
    if text == needle:
        return 0
    if text.startswith(needle):
        return 1
    if needle in text:
        return 2
    return 99


def search_project(project: Project, catalog: Catalog, query: str) -> list[dict[str, Any]]:
    """Find wire numbers, net names, device tags, terminals, and PLC I/O addresses."""

    needle = str(query or "").strip().casefold()
    if not needle:
        return []
    hits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, target: str, label: str, sheet_id: str, zone: str, detail: str, score: int) -> None:
        if score >= 99:
            return
        key = (kind, target.casefold())
        if key in seen:
            return
        seen.add(key)
        hits.append(
            {
                "kind": kind,
                "target": target,
                "label": label,
                "sheet": sheet_id,
                "zone": zone,
                "detail": detail,
                "score": score,
            }
        )

    # 1. Wire numbers and net names
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for wire in sheet.wires:
            num = str(wire.number or "").strip()
            if num:
                sc = _match_score(needle, num)
                if sc < 99:
                    _add(
                        "wire_number",
                        num,
                        f"Wire {num}",
                        sheet.id,
                        "",
                        f"{wire.frm} → {wire.to}",
                        sc,
                    )
            net_name = str(wire.net or "").strip()
            if net_name:
                sc = _match_score(needle, net_name)
                if sc < 99:
                    _add(
                        "net",
                        net_name,
                        f"Net {net_name}",
                        sheet.id,
                        "",
                        f"{wire.frm} → {wire.to}",
                        sc,
                    )

    # 2. Device tags, terminals, and xref rows
    for row in device_index_rows(project, catalog):
        dev = str(row.get("device") or "")
        ref = str(row.get("ref") or "")
        elem = str(row.get("element") or "")
        sheet_id = str(row.get("sheet") or "")
        zone = str(row.get("page_zone") or row.get("zone") or "")
        if elem == "plc_io":
            addr = str(row.get("address") or "")
            sc = min(_match_score(needle, addr), _match_score(needle, ref))
            if sc < 99:
                _add(
                    "plc",
                    addr or ref,
                    f"PLC {addr or ref}",
                    sheet_id,
                    zone,
                    f"{dev} {row.get('field_device', '')}".strip(),
                    sc,
                )
        else:
            sc = min(_match_score(needle, dev), _match_score(needle, ref))
            if sc < 99:
                _add(
                    "component",
                    dev or ref,
                    dev or ref,
                    sheet_id,
                    zone,
                    f"{elem} {row.get('wires', '')}".strip(),
                    sc,
                )

    # 3. Direct component / terminal scan (catches items not in xref_families)
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is not None and symbol_role(device) == "terminal":
                ident = terminal_identity(comp, device)
                if ident is not None:
                    term_label = f"{ident[0]}:{ident[1]}"
                    sc = min(_match_score(needle, term_label), _match_score(needle, comp.id))
                    if sc < 99:
                        loc = component_location(project, sheet, comp, device)
                        _add(
                            "terminal",
                            comp.id,
                            f"Terminal {term_label}",
                            sheet.id,
                            f"{loc.sheet_no}-{loc.zone()}",
                            sheet.title or sheet.id,
                            sc,
                        )
            sc = _match_score(needle, comp.id)
            if sc < 99:
                loc = component_location(project, sheet, comp, device)
                _add(
                    "component",
                    comp.id,
                    comp.id,
                    sheet.id,
                    f"{loc.sheet_no}-{loc.zone()}",
                    device.name if device is not None else comp.library_id,
                    sc,
                )

    # 4. PLC I/O rows (address, tag, point)
    graph = build_graph(project, catalog)
    for row in graph.io:
        addr = str(row.get("address") or "").strip()
        tag = str(row.get("tag") or "").strip()
        point = str(row.get("point") or "").strip()
        sc = min(_match_score(needle, addr), _match_score(needle, tag), _match_score(needle, point))
        if sc < 99:
            target = addr or point or tag
            label = f"PLC {addr or point}" + (f" ({tag})" if tag else "")
            _add(
                "plc",
                target,
                label,
                str(row.get("sheet") or ""),
                "",
                str(row.get("module") or ""),
                sc,
            )

    kind_rank = {"wire_number": 0, "plc": 1, "component": 2, "terminal": 3, "net": 4}
    hits.sort(key=lambda item: (item["score"], kind_rank.get(item["kind"], 9), item["label"].casefold()))
    return hits


def trace_target(
    project: Project,
    catalog: Catalog,
    kind: str,
    target: str,
    *,
    sheet_id: str = "",
    symptom: str = "",
) -> dict[str, Any]:
    """Unified trace entry point for canvas clicks and global search hits."""

    norm = str(kind or "").strip().lower()
    if norm == "wire":
        return trace_net(project, catalog, wire_id=target, sheet_id=sheet_id, symptom=symptom)
    if norm == "wire_number":
        return trace_net(project, catalog, wire_number=target, sheet_id=sheet_id, symptom=symptom)
    if norm == "net":
        return trace_net(project, catalog, net_name=target, sheet_id=sheet_id, symptom=symptom)
    if norm == "pin":
        return trace_net(project, catalog, endpoint=target, sheet_id=sheet_id, symptom=symptom)
    if norm == "terminal":
        return trace_component(project, catalog, target, sheet_id=sheet_id, symptom=symptom)
    if norm == "plc":
        return trace_plc_point(project, catalog, target, symptom=symptom)
    if norm == "component":
        return trace_component(project, catalog, target, sheet_id=sheet_id, symptom=symptom)
    raise QueryError(f"Unknown trace kind {kind!r}")
