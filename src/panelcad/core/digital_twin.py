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
from panelcad.core.models import Project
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

    devices_by_tag: dict[str, dict[str, Any]] = {}
    terminals: list[dict[str, Any]] = []
    seen_terms: set[str] = set()

    for sheet in project.sheets:
        for comp in sheet.components:
            try:
                dev = catalog.get(comp.library_id)
            except KeyError:
                continue
            props = dict(comp.properties or {})
            key = comp.id.casefold()
            if key not in devices_by_tag:
                fp = effective_footprint(dev, comp)
                devices_by_tag[key] = {
                    "tag": comp.id,
                    "name": str(props.get("description") or dev.name or comp.id),
                    "category": str(dev.category or ""),
                    "library_id": str(comp.library_id),
                    "manufacturer": str(props.get("manufacturer") or ""),
                    "part_number": str(props.get("part_number") or props.get("catalog") or ""),
                    "dim_source": str(fp.dim_source or "generic"),
                    "mounting": str(fp.mount or ""),
                    "footprint_mm": {
                        "width": float(fp.width_mm) if fp.width_mm else None,
                        "height": float(fp.height_mm) if fp.height_mm else None,
                        "depth": float(fp.depth_mm) if fp.depth_mm else None,
                    },
                    "schematic_locations": [],
                    "panel_positions": panel_positions.get(key, []),
                }
            if sheet.kind in SCHEMATIC_KINDS:
                loc = {
                    "sheet": sheet.id,
                    "x_mm": round(float(comp.x), 2),
                    "y_mm": round(float(comp.y), 2),
                }
                if loc not in devices_by_tag[key]["schematic_locations"]:
                    devices_by_tag[key]["schematic_locations"].append(loc)

            if symbol_role(dev) == "terminal" and key not in seen_terms:
                seen_terms.add(key)
                ident = terminal_identity(comp, dev)
                strip_name, term_num = ident if ident else (comp.id.split("-", 1)[0], comp.id)
                connected_wires: list[str] = []
                for w in sheet.wires:
                    if w.frm.split(".", 1)[0].casefold() == key or w.to.split(".", 1)[0].casefold() == key:
                        wn = str(w.number or "").strip()
                        if wn and wn not in connected_wires:
                            connected_wires.append(wn)
                terminals.append(
                    {
                        "id": comp.id,
                        "strip": strip_name,
                        "terminal": term_num,
                        "sheet": sheet.id,
                        "part_number": str(props.get("part_number") or props.get("catalog") or ""),
                        "wires": connected_wires,
                    }
                )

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
        "terminals": sorted(terminals, key=lambda t: (t["strip"].casefold(), t["id"].casefold())),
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
