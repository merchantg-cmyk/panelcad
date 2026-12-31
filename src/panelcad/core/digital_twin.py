"""Digital-twin JSON manifest exporter (``panelcad-digital-twin`` schema 1.0).

Pure Python core module with zero Qt imports and zero external connector code.
Produces a plain, documented JSON file containing devices (with verified part
numbers and positions), terminals, wires (with From-To and voltage), and fault
checklists derived from the drawing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from panelcad.core.electrical import SCHEMATIC_KINDS, symbol_role, terminal_identity
from panelcad.core.focus_view import UNKNOWN_TEXT, build_circuit_diagnosis
from panelcad.core.from_to import from_to_rows
from panelcad.core.layout import is_layout_sheet
from panelcad.core.models import Component, Device, Project
from panelcad.core.troubleshoot import build_graph, safety_block
from panelcad.core.troubleshoot_guide import guide
from panelcad.core.troubleshoot_trace import trace_component
from panelcad.core.xref_index import QueryError
from panelcad.library.catalog import Catalog
from panelcad.library.panel import display_footprint_size, effective_footprint
from panelcad.version import __version__

DIGITAL_TWIN_FORMAT = "panelcad-digital-twin"
DIGITAL_TWIN_SCHEMA = "1.0"


def _device_panel_positions(project: Project, catalog: Catalog) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for sheet in project.sheets:
        if sheet.kind not in {"panel_layout", "layout", "door_layout", "door"}:
            continue
        for comp in sheet.components:
            try:
                dev = catalog.get(comp.library_id)
            except KeyError:
                continue
            w, h = display_footprint_size(dev, comp)
            row = {
                "sheet": sheet.id,
                "sheet_kind": sheet.kind,
                "x_mm": round(float(comp.x), 2),
                "y_mm": round(float(comp.y), 2),
                "drawn_w_mm": round(float(w), 2),
                "drawn_h_mm": round(float(h), 2),
                "rotation_deg": float(comp.rotation or 0.0),
            }
            out.setdefault(comp.id.casefold(), []).append(row)
    return out


def _default_fault_scenarios(project: Project, catalog: Catalog) -> list[tuple[str, str]]:
    """Derive sensible default fault scenarios from devices present on the schematic."""

    scenarios: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(ref: str, symptom: str) -> None:
        key = (ref.casefold(), symptom)
        if key not in seen:
            seen.add(key)
            scenarios.append((ref, symptom))

    plc_candidates: list[str] = []
    plc_seen: set[str] = set()
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            try:
                dev = catalog.get(comp.library_id)
            except KeyError:
                continue
            cat = str(dev.category or "").lower()
            if cat.startswith("load.motor"):
                _add(comp.id, "motor_wont_start")
                _add(comp.id, "motor_trips")
            elif cat.startswith("drive."):
                _add(comp.id, "vfd_faulted")
            elif cat.startswith("power.supply") or cat.startswith("power.transformer"):
                _add(comp.id, "no_control_power")
            elif cat.startswith("control.plc"):
                cid_cf = comp.id.casefold()
                if cid_cf not in plc_seen:
                    plc_seen.add(cid_cf)
                    plc_candidates.append(comp.id)

    if plc_candidates:
        chosen_plc = plc_candidates[0]
        first_nonempty: str | None = None
        for ref in plc_candidates:
            try:
                checks = list(guide(project, catalog, ref, "plc_input_not_seen").get("checks") or [])
            except QueryError:
                continue
            if not checks:
                continue
            if first_nonempty is None:
                first_nonempty = ref
            if any(c.get("kind") == "plc_input" for c in checks):
                chosen_plc = ref
                break
        else:
            if first_nonempty is not None:
                chosen_plc = first_nonempty
        _add(chosen_plc, "plc_input_not_seen")
    return scenarios


def _enclosure_info(project: Project) -> dict[str, Any] | None:
    for sheet in project.sheets:
        if is_layout_sheet(sheet) and sheet.enclosure is not None:
            enc = sheet.enclosure
            return {
                "sheet": sheet.id,
                "name": enc.name,
                "width_mm": float(enc.width_mm),
                "height_mm": float(enc.height_mm),
                "depth_mm": float(enc.depth_mm),
                "panel_width_mm": float(getattr(enc, "panel_width_mm", 0.0) or 0.0),
                "panel_height_mm": float(getattr(enc, "panel_height_mm", 0.0) or 0.0),
                "draw_scale": float(getattr(enc, "draw_scale", 1.0) or 1.0),
                "rails": len(sheet.rails),
                "wire_ducts": len(sheet.trays),
            }
    return None


def _wire_voltage_map(project: Project, catalog: Catalog) -> dict[str, str]:
    graph = build_graph(project, catalog)
    volt_by_wire: dict[str, str] = {}
    for net in graph.nets.values():
        v_txt = ""
        if isinstance(net.voltage, dict):
            v_txt = str(net.voltage.get("text") or net.voltage.get("value") or "").strip()
        if not v_txt:
            continue
        for _sid, wire in net.wires:
            wn = str(wire.number or "").strip()
            if wn and wn not in volt_by_wire:
                volt_by_wire[wn] = v_txt
    return volt_by_wire


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _part_number_from_props(props: dict[str, Any]) -> str:
    for field in ("part_number", "catalog"):
        val = _clean_text(props.get(field))
        if val:
            return val
    return ""


def _wire_sort_key(text: str) -> tuple[int, int, int, str, str]:
    raw = str(text or "").strip()
    if raw.isdigit():
        return (0, int(raw), 0, raw.casefold(), raw)
    head, sep, tail = raw.partition("-")
    if sep and head.isdigit() and tail.isdigit():
        return (1, int(head), int(tail), raw.casefold(), raw)
    return (2, 0, 0, raw.casefold(), raw)


def _wires_by_component_key(project: Project) -> dict[str, list[str]]:
    """Collect deduplicated, deterministically ordered wire numbers per component tag."""

    raw_by_key: dict[str, set[str]] = {}
    for sheet in project.sheets:
        for wire in sheet.wires:
            wn = _clean_text(wire.number)
            if not wn:
                continue
            for end in (wire.frm, wire.to):
                ref_key = _clean_text(end).split(".", 1)[0].casefold()
                if ref_key:
                    raw_by_key.setdefault(ref_key, set()).add(wn)
    return {
        key: sorted(numbers, key=_wire_sort_key)
        for key, numbers in raw_by_key.items()
    }


def _id_has_terminal_suffix(comp_id: str, term_num: str) -> bool:
    if not term_num:
        return False
    body = comp_id[1:] if comp_id.startswith("-") else comp_id
    body_cf = body.casefold()
    term_cf = term_num.casefold()
    return any(
        body_cf.endswith(f"{sep}{term_cf}") and len(body) > len(term_num) + 1
        for sep in ("-", ".", ":")
    )


def _terminal_fields(comp: Component, dev: Device) -> tuple[str, str, bool, bool]:
    """Return ``(strip, terminal, has_strip, has_terminal)`` for one terminal occurrence."""

    props = comp.properties or {}
    explicit_strip = _clean_text(props.get("strip"))
    explicit_term = _clean_text(props.get("terminal"))
    ident = terminal_identity(comp, dev)
    if ident:
        strip_name, term_num = ident
    else:
        strip_name, term_num = (comp.id.split("-", 1)[0], comp.id)
    has_strip = bool(explicit_strip) or strip_name != comp.id
    has_term = bool(explicit_term) or _id_has_terminal_suffix(comp.id, term_num)
    return strip_name, term_num, has_strip, has_term


def build_digital_twin_manifest(
    project: Project,
    catalog: Catalog,
    *,
    example_id: str = "",
    fault_scenarios: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Build a ``panelcad-digital-twin`` schema 1.0 manifest dictionary."""

    panel_positions = _device_panel_positions(project, catalog)
    volt_by_wire = _wire_voltage_map(project, catalog)
    wires_by_key = _wires_by_component_key(project)

    devices_by_tag: dict[str, dict[str, Any]] = {}
    device_has_description: set[str] = set()
    terminals_by_key: dict[str, dict[str, Any]] = {}
    terminal_has_schematic_sheet: set[str] = set()
    terminal_has_strip: set[str] = set()
    terminal_has_number: set[str] = set()

    for sheet in project.sheets:
        is_schematic = sheet.kind in SCHEMATIC_KINDS
        for comp in sheet.components:
            try:
                dev = catalog.get(comp.library_id)
            except KeyError:
                continue
            props = dict(comp.properties or {})
            key = comp.id.casefold()
            desc = _clean_text(props.get("description"))
            mfg = _clean_text(props.get("manufacturer"))
            part_num = _part_number_from_props(props)
            fp = effective_footprint(dev, comp)
            fp_source = str(fp.dim_source or "generic")

            if key not in devices_by_tag:
                devices_by_tag[key] = {
                    "tag": comp.id,
                    "name": desc or str(dev.name or comp.id),
                    "category": str(dev.category or ""),
                    "library_id": str(comp.library_id),
                    "manufacturer": mfg,
                    "part_number": part_num,
                    "dim_source": fp_source,
                    "mounting": str(fp.mount or ""),
                    "footprint_mm": {
                        "width": float(fp.width_mm) if fp.width_mm else None,
                        "height": float(fp.height_mm) if fp.height_mm else None,
                        "depth": float(fp.depth_mm) if fp.depth_mm else None,
                    },
                    "schematic_locations": [],
                    "panel_positions": panel_positions.get(key, []),
                }
                if desc:
                    device_has_description.add(key)
            else:
                entry = devices_by_tag[key]
                if key not in device_has_description and desc:
                    entry["name"] = desc
                    device_has_description.add(key)
                if not entry["category"] and dev.category:
                    entry["category"] = str(dev.category)
                if not entry["manufacturer"] and mfg:
                    entry["manufacturer"] = mfg
                if not entry["part_number"] and part_num:
                    entry["part_number"] = part_num
                if entry["dim_source"] == "generic" and fp_source in {"catalog", "measured"}:
                    entry["dim_source"] = fp_source
                    if fp.mount:
                        entry["mounting"] = str(fp.mount)
                    entry["footprint_mm"] = {
                        "width": float(fp.width_mm) if fp.width_mm else entry["footprint_mm"]["width"],
                        "height": float(fp.height_mm) if fp.height_mm else entry["footprint_mm"]["height"],
                        "depth": float(fp.depth_mm) if fp.depth_mm else entry["footprint_mm"]["depth"],
                    }
                else:
                    if not entry["mounting"] and fp.mount:
                        entry["mounting"] = str(fp.mount)
                    fp_mm = entry["footprint_mm"]
                    if fp_mm["width"] is None and fp.width_mm:
                        fp_mm["width"] = float(fp.width_mm)
                    if fp_mm["height"] is None and fp.height_mm:
                        fp_mm["height"] = float(fp.height_mm)
                    if fp_mm["depth"] is None and fp.depth_mm:
                        fp_mm["depth"] = float(fp.depth_mm)

            if is_schematic:
                loc = {
                    "sheet": sheet.id,
                    "x_mm": round(float(comp.x), 2),
                    "y_mm": round(float(comp.y), 2),
                }
                if loc not in devices_by_tag[key]["schematic_locations"]:
                    devices_by_tag[key]["schematic_locations"].append(loc)

            if symbol_role(dev) == "terminal":
                strip_name, term_num, has_strip, has_term = _terminal_fields(comp, dev)
                if key not in terminals_by_key:
                    terminals_by_key[key] = {
                        "id": comp.id,
                        "strip": strip_name,
                        "terminal": term_num,
                        "sheet": sheet.id,
                        "part_number": part_num,
                        "wires": list(wires_by_key.get(key, ())),
                    }
                    if is_schematic:
                        terminal_has_schematic_sheet.add(key)
                    if has_strip:
                        terminal_has_strip.add(key)
                    if has_term:
                        terminal_has_number.add(key)
                else:
                    term_entry = terminals_by_key[key]
                    if key not in terminal_has_schematic_sheet and is_schematic:
                        term_entry["sheet"] = sheet.id
                        terminal_has_schematic_sheet.add(key)
                    if key not in terminal_has_strip and has_strip:
                        term_entry["strip"] = strip_name
                        terminal_has_strip.add(key)
                    if key not in terminal_has_number and has_term:
                        term_entry["terminal"] = term_num
                        terminal_has_number.add(key)
                    if not term_entry["part_number"] and part_num:
                        term_entry["part_number"] = part_num

    wires: list[dict[str, Any]] = []
    for row in from_to_rows(project, catalog, sort="number"):
        wn = str(row.get("wire_number") or "").strip()
        wires.append(
            {
                "wire_number": wn,
                "net": str(row.get("net") or ""),
                "from": str(row.get("from") or ""),
                "to": str(row.get("to") or ""),
                "from_sheet": str(row.get("from_sheet") or ""),
                "to_sheet": str(row.get("to_sheet") or ""),
                "crossing": str(row.get("crossing") or ""),
                "voltage": volt_by_wire.get(wn) or UNKNOWN_TEXT,
            }
        )

    scenarios = fault_scenarios if fault_scenarios is not None else _default_fault_scenarios(project, catalog)
    fault_checklists: list[dict[str, Any]] = []
    for ref, symptom in scenarios:
        try:
            g = guide(project, catalog, ref, symptom)
            tr = trace_component(project, catalog, ref, symptom=symptom)
            diag = build_circuit_diagnosis(project, catalog, tr, symptom=symptom)
        except QueryError:
            continue
        fault_checklists.append(
            {
                "id": f"{ref}:{symptom}",
                "ref": ref,
                "symptom": symptom,
                "symptom_title": str(g.get("symptom_title") or symptom),
                "normal_logic": diag.get("normal_logic", UNKNOWN_TEXT),
                "likely_fault": diag.get("likely_fault", UNKNOWN_TEXT),
                "suspect_devices": list(diag.get("suspect_devices") or []),
                "fault_callout": diag.get("fault_callout", ""),
                "path": str(g.get("path") or ""),
                "checks": list(diag.get("test_points") or []),
            }
        )

    tb = project.title_block
    return {
        "format": DIGITAL_TWIN_FORMAT,
        "schema": DIGITAL_TWIN_SCHEMA,
        "generator": f"panelcad/{__version__}",
        "example_id": example_id,
        "project": {
            "name": project.name,
            "drawing_number": str(getattr(tb, "drawing_number", "") or ""),
            "revision": str(getattr(tb, "rev", "") or ""),
            "standard": str(getattr(tb, "standard", "") or ""),
            "description": str(getattr(tb, "description", "") or ""),
            "sheets": [
                {"id": s.id, "title": s.title or s.id, "kind": s.kind}
                for s in project.sheets
            ],
        },
        "safety": safety_block(),
        "enclosure": _enclosure_info(project),
        "devices": sorted(devices_by_tag.values(), key=lambda d: d["tag"].casefold()),
        "terminals": sorted(
            terminals_by_key.values(),
            key=lambda t: (t["strip"].casefold(), t["id"].casefold()),
        ),
        "wires": wires,
        "fault_checklists": fault_checklists,
    }


def write_digital_twin_manifest(
    project: Project,
    catalog: Catalog,
    out_path: Path | str,
    *,
    example_id: str = "",
    fault_scenarios: list[tuple[str, str]] | None = None,
) -> Path:
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    manifest = build_digital_twin_manifest(
        project,
        catalog,
        example_id=example_id,
        fault_scenarios=fault_scenarios,
    )
    dest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest
