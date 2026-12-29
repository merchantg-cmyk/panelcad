"""Qt Accessibility (QAccessibleInterface) and structured selection context for the Qt canvas.

Provides a single metadata source shared by:
1. ``QAccessible.installFactory`` interfaces for ``SchematicView`` and its viewport,
   exposing schematic and panel-layout ``QGraphicsItem`` objects as real child
   accessible objects for Qt Accessibility and Windows UI Automation.
2. One-click "Copy selection context" clipboard payloads for human and AI review.

Lifetime & safety:
- Never caches raw ``QGraphicsItem`` pointers across queries; every query resolves
  live items directly from ``view.scene`` after verifying Qt C++ object liveness.
- Each exposed item is backed by a lightweight ``QObject`` node parented to the
  ``SchematicView`` and paired with a ``QAccessibleObject`` subclass, so Qt's
  ``QAccessibleCache`` automatically removes and destroys the accessible interface
  on ``QObject::destroyed`` without double-frees or leaks.
- Zero work is performed during normal painting or reloads when accessibility is
  not queried.
"""

from __future__ import annotations

import json
import math
import weakref
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF
from PySide6.QtGui import QAccessible, QAccessibleInterface, QAccessibleObject
from PySide6.QtWidgets import QAccessibleWidget, QGraphicsItem, QWidget
from shiboken6 import isValid as _qt_is_valid

from panelcad.core.layout import is_layout_sheet, is_network_sheet
from panelcad.gui.canvas_items import (
    ComponentItem,
    FindingMarker,
    PinItem,
    WireItem,
    XrefLabelItem,
    _host_component,
    device_drawn_scene_bounds,
    group_finding_rows,
    wire_drawn_scene_bounds,
    wire_hit_radius_scene,
)
from panelcad.library.ports import effective_ports

if TYPE_CHECKING:
    from panelcad.gui.canvas import SchematicView

ItemKey = tuple[str, str, str, str]

_CANVAS_VIEW_CLS: type | None = None
_FACTORY_INSTALLED = False
_MAX_CACHED_NODES = 1500
_MIN_RECT_PX = 6


def _qt_alive(obj: object | None) -> bool:
    """True when *obj* is non-None and its underlying C++ Qt object still exists."""

    if obj is None:
        return False
    try:
        return bool(_qt_is_valid(obj))
    except (RuntimeError, TypeError):
        return False


def register_canvas_view_cls(cls: type) -> None:
    """Register ``SchematicView`` without creating a top-level import cycle."""

    global _CANVAS_VIEW_CLS
    _CANVAS_VIEW_CLS = cls


def _is_canvas_view(obj: object) -> bool:
    return _CANVAS_VIEW_CLS is not None and isinstance(obj, _CANVAS_VIEW_CLS)


class CanvasViewport(QWidget):
    """Dedicated viewport widget class so Qt Accessibility identifies it reliably.

    ``QGraphicsView`` creates a plain ``QWidget`` viewport inside its C++ base
    constructor before ``SchematicView.__init__`` finishes, which can cause
    ``QAccessibleCache`` to cache a generic ``QAccessibleWidget`` before the
    parent is recognized as ``SchematicView``. Installing ``CanvasViewport``
    keeps painting identical while allowing our accessibility factory to bind
    cleanly to both ``SchematicView`` and ``SchematicView.viewport()``.
    """


class _CanvasItemNode(QObject):
    """Lightweight QObject identity node backing one ``CanvasItemAccessible``.

    Stores only pure-Python identity keys and weak references to the view and
    owner widget—never raw ``QGraphicsItem`` pointers.
    """

    def __init__(
        self,
        key: ItemKey,
        view: SchematicView,
        owner_widget: QWidget,
    ) -> None:
        super().__init__(view)
        self.key: ItemKey = key
        self._view_ref = weakref.ref(view)
        self._owner_ref = weakref.ref(owner_widget)

    def view(self) -> SchematicView | None:
        v = self._view_ref()
        return v if _qt_alive(v) else None

    def owner_widget(self) -> QWidget | None:
        w = self._owner_ref()
        return w if _qt_alive(w) else None


# ---------------------------------------------------------------------------
# Shared live metadata extraction (single source of truth for Items 1 & 3)
# ---------------------------------------------------------------------------


def _format_endpoint(ref: str) -> str:
    raw = str(ref or "").strip()
    if "." in raw:
        comp, pin = raw.split(".", 1)
        return f"{comp}:{pin}"
    return raw


def _active_sheet(view: SchematicView):
    session = getattr(view, "session", None)
    if session is None:
        return None
    try:
        return session.sheet()
    except (KeyError, AttributeError):
        return None


def _project_path_text(view: SchematicView) -> str:
    session = getattr(view, "session", None)
    path = getattr(session, "path", None) if session is not None else None
    return str(path) if path else ""


def _device_catalog_info(comp, device) -> tuple[str, str]:
    props = getattr(comp, "properties", None) or {}
    dev_props = (getattr(device, "properties", None) or {}) if device is not None else {}
    part_number = str(
        props.get("catalog")
        or props.get("part_number")
        or dev_props.get("catalog")
        or dev_props.get("part_number")
        or ""
    ).strip()
    manufacturer = str(
        props.get("manufacturer")
        or dev_props.get("manufacturer")
        or ""
    ).strip()
    return part_number, manufacturer


def _wire_short_name(wire) -> str:
    return (
        str(getattr(wire, "number", "") or "").strip()
        or str(getattr(wire, "label", "") or "").strip()
        or str(getattr(wire, "net", "") or "").strip()
        or str(getattr(wire, "id", "") or "").strip()
    )


def _device_pins_and_wires(
    view: SchematicView,
    sheet,
    comp,
    device,
) -> tuple[list[str], list[str], list[dict[str, str]]]:
    """Return ``(connected_pins, unconnected_pins, connected_wires)`` for *comp*."""

    pin_ids: list[str] = []
    if device is not None:
        if is_network_sheet(sheet):
            pin_ids = [str(p.id) for p in effective_ports(device, comp)]
        else:
            hidden = {str(pid) for pid in ((comp.properties or {}).get("hidden_pins") or [])}
            coil_lib = f"{getattr(device, 'id', '')} {getattr(device, 'library_id', '')}".lower()
            skip_bottom = "coil" in coil_lib and "aux" not in coil_lib
            for pin in getattr(device, "pins", ()) or ():
                if skip_bottom and getattr(pin, "side", "") == "bottom":
                    continue
                if str(pin.id) in hidden:
                    continue
                pin_ids.append(str(pin.id))

    # On layout sheets wires live on schematic/io/network sheets; look there too.
    sheets_to_scan = [sheet]
    if is_layout_sheet(sheet):
        project = getattr(getattr(view, "session", None), "project", None)
        if project is not None:
            sheets_to_scan = [
                s for s in project.sheets if not is_layout_sheet(s) and s.kind != "terminal"
            ]

    comp_prefix = f"{comp.id}."
    connected_set: set[str] = set()
    connected_wires: list[dict[str, str]] = []
    seen_wires: set[tuple[str, str]] = set()
    for scan_sheet in sheets_to_scan:
        for wire in getattr(scan_sheet, "wires", ()) or ():
            frm = str(getattr(wire, "frm", "") or "")
            to = str(getattr(wire, "to", "") or "")
            hit = False
            if frm.startswith(comp_prefix):
                connected_set.add(frm[len(comp_prefix) :])
                hit = True
            if to.startswith(comp_prefix):
                connected_set.add(to[len(comp_prefix) :])
                hit = True
            if hit:
                wkey = (scan_sheet.id, str(wire.id))
                if wkey not in seen_wires:
                    seen_wires.add(wkey)
                    connected_wires.append(
                        {
                            "wire_id": str(wire.id),
                            "name": _wire_short_name(wire),
                            "net": str(getattr(wire, "net", "") or ""),
                            "endpoints": f"{_format_endpoint(frm)} -> {_format_endpoint(to)}",
                            "sheet_id": str(scan_sheet.id),
                        }
                    )

    connected_pins = [pid for pid in pin_ids if pid in connected_set]
    for extra in sorted(connected_set):
        if extra and extra not in connected_pins:
            connected_pins.append(extra)
    unconnected_pins = [pid for pid in pin_ids if pid not in connected_set]
    return connected_pins, unconnected_pins, connected_wires


def _sheet_findings_grouped(view: SchematicView, sheet) -> dict[tuple[str, str], list[dict[str, str]]]:
    """Group active findings on *sheet* identically to ``SchematicView._draw_finding_markers``."""

    raw_findings = list(getattr(view, "_findings", ()) or ())
    sheet_id = str(getattr(sheet, "id", "") or "")
    visible = [
        row
        for row in raw_findings
        if row.get("suppressed") != "yes" and str(row.get("sheet") or "") in {"", sheet_id}
    ]
    comp_ids = {str(c.id) for c in getattr(sheet, "components", ()) or ()}
    wire_ids = {str(w.id) for w in getattr(sheet, "wires", ()) or ()}
    hosts: dict[str, str] = {}
    for wire in getattr(sheet, "wires", ()) or ():
        ends = [_host_component(str(end), comp_ids) for end in (wire.frm, wire.to)]
        live = [end for end in ends if end]
        if len(live) == 1:
            hosts[wire.id] = live[0]
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for kind, ident, rows in group_finding_rows(visible, comp_ids, wire_ids, hosts=hosts):
        grouped[(kind, ident)] = rows
    return grouped


def _problems_from_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for row in rows:
        out.append(
            {
                "severity": str(row.get("severity") or ""),
                "code": str(row.get("check") or ""),
                "message": str(row.get("message") or ""),
            }
        )
    return out


def _format_finding_summary(
    anchor_ref: str,
    sheet_id: str,
    problems: list[dict[str, str]],
) -> tuple[str, str]:
    count = len(problems)
    noun = "finding" if count == 1 else "findings"
    target = anchor_ref or "sheet"
    header = f"{target} ({count} {noun} on {sheet_id})"
    details: list[str] = []
    for prob in problems:
        sev = prob["severity"] or "info"
        code = prob["code"]
        msg = prob["message"]
        head = f"{sev} {code}".strip()
        if msg:
            details.append(f"{head}: {msg}")
        elif head:
            details.append(head)
    description = f"{header}: {'; '.join(details)}" if details else header
    return header, description


def device_metadata(view: SchematicView, item: ComponentItem) -> dict[str, Any]:
    """Build shared metadata dict (plus accessible name & description) for a device."""

    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or getattr(item, "sheet_id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    tag = str(getattr(item, "component_id", "") or "")
    device = getattr(item, "device", None)
    comp = None
    if sheet is not None:
        try:
            comp = sheet.component(tag)
        except KeyError:
            comp = None
    symbol = str(getattr(device, "name", "") or "").strip()
    library_id = str(
        getattr(comp, "library_id", "") or getattr(device, "library_id", "") or ""
    ).strip()
    if not symbol:
        symbol = library_id or tag
    part_number, manufacturer = _device_catalog_info(comp, device)
    if sheet is not None and comp is not None:
        connected_pins, unconnected_pins, connected_wires = _device_pins_and_wires(
            view, sheet, comp, device
        )
        grouped = _sheet_findings_grouped(view, sheet)
        finding_rows = grouped.get(("comp", tag), [])
    else:
        connected_pins, unconnected_pins, connected_wires = [], [], []
        finding_rows = []
    problems = _problems_from_rows(finding_rows)
    finding_count = len(problems)

    name = f"{tag} ({symbol})" if symbol and symbol != tag else tag
    parts = [
        f"Device {tag}",
        f"symbol: {symbol}" + (f" ({library_id})" if library_id and library_id != symbol else ""),
        f"sheet: {sheet_id}",
    ]
    if part_number:
        cat_label = f"{manufacturer} {part_number}".strip() if manufacturer else part_number
        parts.append(f"catalog: {cat_label}")
    conn_txt = ", ".join(connected_pins) if connected_pins else "none"
    open_txt = ", ".join(unconnected_pins) if unconnected_pins else "none"
    parts.append(
        f"pins: {len(connected_pins)} connected ({conn_txt}), "
        f"{len(unconnected_pins)} open ({open_txt})"
    )
    parts.append(f"findings: {finding_count}")
    description = " | ".join(parts)

    return {
        "kind": "device",
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "tag": tag,
        "symbol": symbol,
        "library_id": library_id,
        "catalog_part": part_number,
        "manufacturer": manufacturer,
        "connected_pins": connected_pins,
        "unconnected_pins": unconnected_pins,
        "connected_wires": connected_wires,
        "finding_count": finding_count,
        "problems": problems,
        "name": name,
        "description": description,
    }


def finding_metadata(view: SchematicView, item: FindingMarker) -> dict[str, Any]:
    """Build shared metadata dict (plus accessible name & description) for a finding badge."""

    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    anchor_ref = str(getattr(item, "anchor_ref", "") or getattr(item, "row", {}).get("ref") or "")
    rows = list(getattr(item, "rows", None) or ([item.row] if getattr(item, "row", None) else []))
    problems = _problems_from_rows(rows)
    name, description = _format_finding_summary(anchor_ref, sheet_id, problems)

    payload: dict[str, Any] = {
        "kind": "finding_badge",
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "tag": anchor_ref,
        "finding_count": len(problems),
        "problems": problems,
        "name": name,
        "description": description,
    }

    # Include full target device context when the badge belongs to a component on this sheet.
    if sheet is not None and anchor_ref:
        try:
            comp = sheet.component(anchor_ref)
        except KeyError:
            comp = None
        if comp is not None:
            catalog = getattr(getattr(view, "session", None), "catalog", None)
            device = None
            if catalog is not None:
                try:
                    device = catalog.get(comp.library_id)
                except KeyError:
                    device = None
            part_number, manufacturer = _device_catalog_info(comp, device)
            connected_pins, unconnected_pins, connected_wires = _device_pins_and_wires(
                view, sheet, comp, device
            )
            payload.update(
                {
                    "symbol": str(getattr(device, "name", "") or comp.library_id),
                    "library_id": str(comp.library_id),
                    "catalog_part": part_number,
                    "manufacturer": manufacturer,
                    "connected_pins": connected_pins,
                    "unconnected_pins": unconnected_pins,
                    "connected_wires": connected_wires,
                }
            )
    return payload


def wire_metadata(view: SchematicView, item: WireItem) -> dict[str, Any]:
    """Build shared metadata dict (plus accessible name & description) for a wire."""

    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    wire_id = str(getattr(item, "wire_id", "") or "")
    wire = None
    if sheet is not None and wire_id:
        wire = next((w for w in sheet.wires if w.id == wire_id), None)

    number = str(getattr(wire, "number", "") or "").strip() if wire is not None else ""
    net = str(getattr(wire, "net", "") or "").strip() if wire is not None else ""
    label = str(getattr(wire, "label", "") or "").strip() if wire is not None else ""
    gauge = str(getattr(wire, "gauge", "") or "").strip() if wire is not None else ""
    color = str(getattr(wire, "color", "") or "").strip() if wire is not None else ""
    wire_type = str(getattr(wire, "wire_type", "") or "").strip() if wire is not None else ""
    frm = _format_endpoint(getattr(wire, "frm", "") if wire is not None else "")
    to = _format_endpoint(getattr(wire, "to", "") if wire is not None else "")
    endpoints = f"{frm} -> {to}" if (frm or to) else ""

    wire_name = number or label or net or wire_id or "wire"
    if net and net != wire_name:
        name = f"Wire {wire_name} [{net}]" + (f" ({endpoints})" if endpoints else "")
    else:
        name = f"Wire {wire_name}" + (f" ({endpoints})" if endpoints else "")

    parts = [f"Wire {wire_id or wire_name}"]
    if number:
        parts.append(f"number: {number}")
    if net:
        parts.append(f"net: {net}")
    if label and label not in {number, net}:
        parts.append(f"label: {label}")
    if endpoints:
        parts.append(f"endpoints: {endpoints}")
    parts.append(f"sheet: {sheet_id}")
    if gauge:
        parts.append(f"gauge: {gauge}")
    if color:
        parts.append(f"color: {color}")
    if wire_type:
        parts.append(f"type: {wire_type}")
    description = " | ".join(parts)

    return {
        "kind": "wire",
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "wire_id": wire_id,
        "wire_name": wire_name,
        "number": number,
        "net": net,
        "label": label,
        "from": frm,
        "to": to,
        "endpoints": endpoints,
        "gauge": gauge,
        "color": color,
        "wire_type": wire_type,
        "name": name,
        "description": description,
    }


def pin_metadata(view: SchematicView, item: PinItem) -> dict[str, Any]:
    """Build shared metadata dict (plus accessible name & description) for a pin."""

    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    comp_id = str(getattr(item, "component_id", "") or "")
    pin_id = str(getattr(item, "pin_id", "") or "")
    display_label = str(getattr(item, "display_label", "") or pin_id)
    pin_ref = f"{comp_id}:{pin_id}"
    dot_ref = f"{comp_id}.{pin_id}"

    connected_wires: list[dict[str, str]] = []
    if sheet is not None:
        for wire in getattr(sheet, "wires", ()) or ():
            if dot_ref in (wire.frm, wire.to):
                connected_wires.append(
                    {
                        "wire_id": str(wire.id),
                        "name": _wire_short_name(wire),
                        "net": str(getattr(wire, "net", "") or ""),
                        "endpoints": f"{_format_endpoint(wire.frm)} -> {_format_endpoint(wire.to)}",
                    }
                )
    connected = bool(connected_wires)
    state_text = "connected" if connected else "unconnected"

    name = f"{pin_ref} ({display_label})" if display_label and display_label != pin_id else pin_ref
    parts = [f"Pin {pin_ref}", f"state: {state_text}", f"sheet: {sheet_id}"]
    if connected_wires:
        wire_names = ", ".join(w["name"] or w["wire_id"] for w in connected_wires)
        parts.append(f"wires: {wire_names}")
    description = " | ".join(parts)

    return {
        "kind": "pin",
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "device": comp_id,
        "pin_id": pin_id,
        "display_label": display_label,
        "pin": pin_ref,
        "connected": connected,
        "state": state_text,
        "connected_wires": connected_wires,
        "name": name,
        "description": description,
    }


def xref_metadata(view: SchematicView, item: XrefLabelItem) -> dict[str, Any]:
    """Build shared metadata dict (plus accessible name & description) for an xref label."""

    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    ann = getattr(item, "ann", None)
    row = getattr(item, "row", None) or {}

    owner = str(getattr(ann, "owner", "") or "").strip()
    xref_kind = str(getattr(ann, "kind", "") or "xref").strip()
    target_device = str(getattr(ann, "jump_ref", "") or row.get("ref") or owner).strip()
    target_sheet = str(getattr(ann, "jump_sheet", "") or row.get("sheet") or "").strip()

    lines = [
        str(line).strip()
        for line in (getattr(ann, "lines", None) or ())
        if str(line).strip()
    ]
    mirror_rows = getattr(ann, "mirror_rows", None) or []
    mirror_locs = [
        " ".join(
            part
            for part in (
                str(mr.get("state") or "").strip(),
                str(mr.get("terminals") or "").strip(),
                str(mr.get("location") or "").strip(),
            )
            if part
        )
        for mr in mirror_rows
        if isinstance(mr, dict)
    ]
    location = ", ".join(lines or mirror_locs)
    if not location and ann is not None:
        jx = getattr(ann, "jump_x", None)
        jy = getattr(ann, "jump_y", None)
        if jx is not None and jy is not None:
            location = f"({float(jx):g}, {float(jy):g})"

    target_part = target_device or owner or "xref"
    dest_detail = " ".join(part for part in (target_sheet, location) if part)
    name = (
        f"Xref {owner or target_part} -> {target_part}"
        + (f" ({dest_detail})" if dest_detail else "")
    )
    parts = [f"Xref ({xref_kind})"]
    if owner:
        parts.append(f"owner: {owner}")
    if target_device:
        parts.append(f"target device: {target_device}")
    if target_sheet:
        parts.append(f"target sheet: {target_sheet}")
    if location:
        parts.append(f"location: {location}")
    parts.append(f"sheet: {sheet_id}")
    description = " | ".join(parts)

    return {
        "kind": "xref",
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "owner": owner,
        "xref_kind": xref_kind,
        "target_device": target_device,
        "target_sheet": target_sheet,
        "location": location,
        "lines": lines,
        "name": name,
        "description": description,
    }


def sheet_summary_metadata(view: SchematicView) -> dict[str, Any]:
    """Build shared metadata dict for the active sheet summary (empty selection / canvas desc)."""

    session = getattr(view, "session", None)
    project = getattr(session, "project", None) if session is not None else None
    project_name = str(getattr(project, "name", "") or "")
    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or "")
    sheet_title = str(getattr(sheet, "title", "") or "")
    sheet_kind = str(getattr(sheet, "kind", "") or "")
    device_count = len(getattr(sheet, "components", ()) or ()) if sheet is not None else 0
    wire_count = len(getattr(sheet, "wires", ()) or ()) if sheet is not None else 0

    counts = {"error": 0, "warning": 0, "info": 0}
    raw_findings = list(getattr(view, "_findings", ()) or ())
    for row in raw_findings:
        if row.get("suppressed") == "yes":
            continue
        row_sheet = str(row.get("sheet") or "")
        if sheet_id and row_sheet not in {"", sheet_id}:
            continue
        sev = str(row.get("severity") or "")
        if sev in counts:
            counts[sev] += 1
    total_problems = counts["error"] + counts["warning"] + counts["info"]
    problem_counts = {**counts, "total": total_problems}

    label = (
        f"{sheet_id} ({sheet_title})"
        if sheet_title and sheet_title.casefold() != sheet_id.casefold()
        else (sheet_id or sheet_title or "sheet")
    )
    name = f"PanelCAD Canvas — {label}"
    description = (
        f"Sheet {label} | kind: {sheet_kind or 'schematic'} | "
        f"devices: {device_count} | wires: {wire_count} | "
        f"problems: {counts['error']} error, {counts['warning']} warning, {counts['info']} info"
    )

    return {
        "kind": "sheet_summary",
        "project_name": project_name,
        "project_path": _project_path_text(view),
        "sheet_id": sheet_id,
        "sheet_title": sheet_title,
        "sheet_kind": sheet_kind,
        "device_count": device_count,
        "wire_count": wire_count,
        "problem_counts": problem_counts,
        "name": name,
        "description": description,
    }


def metadata_for_item(view: SchematicView, item: QGraphicsItem) -> dict[str, Any] | None:
    """Dispatch to the matching metadata builder for an exposed canvas item."""

    if not _qt_alive(item) or not _qt_alive(view):
        return None
    if isinstance(item, ComponentItem):
        return device_metadata(view, item)
    if isinstance(item, FindingMarker):
        return finding_metadata(view, item)
    if isinstance(item, WireItem) and item.wire_id:
        return wire_metadata(view, item)
    if isinstance(item, PinItem):
        return pin_metadata(view, item)
    if isinstance(item, XrefLabelItem):
        return xref_metadata(view, item)
    return None


# ---------------------------------------------------------------------------
# Live scene item lookup, geometry mapping, and hit-testing
# ---------------------------------------------------------------------------


def _item_sort_xy(item: QGraphicsItem) -> tuple[float, float]:
    try:
        pos = item.scenePos()
        return (round(float(pos.y()), 2), round(float(pos.x()), 2))
    except RuntimeError:
        return (0.0, 0.0)


def live_scene_items(view: SchematicView) -> list[tuple[ItemKey, QGraphicsItem]]:
    """Collect live exposed ``QGraphicsItem`` entries from ``view.scene`` in stable order.

    Returns ephemeral ``(key, item)`` tuples; callers must never retain the raw
    ``QGraphicsItem`` references across event turns.
    """

    if not _qt_alive(view):
        return []
    scene = getattr(view, "scene", None)
    if not _qt_alive(scene):
        return []
    sheet = _active_sheet(view)
    sheet_id = str(getattr(sheet, "id", "") or getattr(view, "_shown_sheet_id", "") or "")

    devices: list[ComponentItem] = []
    findings: list[FindingMarker] = []
    wires: list[WireItem] = []
    pins: list[PinItem] = []
    xrefs: list[XrefLabelItem] = []

    try:
        scene_items = list(scene.items())
    except RuntimeError:
        return []

    for item in scene_items:
        if not _qt_alive(item):
            continue
        try:
            if not item.isVisible():
                continue
        except RuntimeError:
            continue
        if isinstance(item, ComponentItem):
            devices.append(item)
        elif isinstance(item, FindingMarker):
            findings.append(item)
        elif isinstance(item, WireItem) and item.wire_id:
            wires.append(item)
        elif isinstance(item, PinItem):
            pins.append(item)
        elif isinstance(item, XrefLabelItem):
            xrefs.append(item)

    devices.sort(key=lambda i: (str(i.component_id), *_item_sort_xy(i)))
    findings.sort(key=lambda i: (str(i.anchor_ref), *_item_sort_xy(i)))
    wires.sort(key=lambda i: str(i.wire_id))
    pins.sort(key=lambda i: (str(i.component_id), str(i.pin_id)))
    xrefs.sort(
        key=lambda i: (
            str(getattr(i.ann, "owner", "") or ""),
            str(getattr(i.ann, "jump_sheet", "") or ""),
            str(getattr(i.ann, "jump_ref", "") or ""),
            *_item_sort_xy(i),
        )
    )

    out: list[tuple[ItemKey, QGraphicsItem]] = []
    seen_counts: dict[tuple[str, str, str, str], int] = {}

    def _emit(kind: str, primary: str, secondary: str, item: QGraphicsItem) -> None:
        base = (kind, sheet_id, primary, secondary)
        occ = seen_counts.get(base, 0)
        seen_counts[base] = occ + 1
        key = base if occ == 0 else (kind, sheet_id, primary, f"{secondary}#{occ}")
        out.append((key, item))

    for d in devices:
        _emit("device", str(d.component_id), "", d)
    for f in findings:
        _emit("finding", str(f.anchor_ref), "", f)
    for w in wires:
        _emit("wire", str(w.wire_id), "", w)
    for p in pins:
        _emit("pin", str(p.component_id), str(p.pin_id), p)
    for x in xrefs:
        ann = getattr(x, "ann", None)
        owner = str(getattr(ann, "owner", "") or "")
        target = str(getattr(ann, "jump_sheet", "") or "") + ":" + str(getattr(ann, "jump_ref", "") or "")
        _emit("xref", owner, target, x)

    return out


def find_live_item(view: SchematicView, key: ItemKey) -> QGraphicsItem | None:
    """Resolve *key* against the live scene, returning ``None`` if absent or stale."""

    for item_key, item in live_scene_items(view):
        if item_key == key:
            return item
    return None


def item_key_for_item(view: SchematicView, target: QGraphicsItem | None) -> ItemKey | None:
    """Return the stable ``ItemKey`` for live scene item *target*, or ``None``."""

    if not _qt_alive(target):
        return None
    for item_key, item in live_scene_items(view):
        if item is target:
            return item_key
    return None


def _item_scene_rect(item: QGraphicsItem) -> QRectF:
    """Tight visual bounding box of *item* in scene coordinates."""

    if isinstance(item, ComponentItem):
        rect = device_drawn_scene_bounds(item)
        if rect.isValid() and (rect.width() > 0.1 or rect.height() > 0.1):
            return rect
        return item.mapRectToScene(QRectF(0.0, 0.0, float(item._w), float(item._h)))
    if isinstance(item, WireItem):
        rect = wire_drawn_scene_bounds(item)
        if rect.isValid():
            return rect
        return item.sceneBoundingRect()
    if isinstance(item, PinItem):
        sp = item.scenePos()
        r = 2.2
        return QRectF(float(sp.x()) - r, float(sp.y()) - r, r * 2.0, r * 2.0)
    if isinstance(item, (FindingMarker, XrefLabelItem)):
        return item.mapRectToScene(item.boundingRect())
    return item.sceneBoundingRect()


def item_global_rect(view: SchematicView, item: QGraphicsItem) -> QRect:
    """Map *item*'s visual scene bounds to global screen coordinates."""

    if not _qt_alive(view) or not _qt_alive(item):
        return QRect()
    vp = view.viewport()
    if not _qt_alive(vp):
        return QRect()
    try:
        sr = _item_scene_rect(item)
        if not sr.isValid():
            return QRect()
        corners = (
            view.mapFromScene(QPointF(sr.left(), sr.top())),
            view.mapFromScene(QPointF(sr.right(), sr.top())),
            view.mapFromScene(QPointF(sr.right(), sr.bottom())),
            view.mapFromScene(QPointF(sr.left(), sr.bottom())),
        )
        xs = [c.x() for c in corners]
        ys = [c.y() for c in corners]
        left = min(xs)
        right = max(xs)
        top = min(ys)
        bottom = max(ys)
        w = max(1, right - left)
        h = max(1, bottom - top)
        if w < _MIN_RECT_PX:
            pad = (_MIN_RECT_PX - w) // 2
            left -= pad
            w = _MIN_RECT_PX
        if h < _MIN_RECT_PX:
            pad = (_MIN_RECT_PX - h) // 2
            top -= pad
            h = _MIN_RECT_PX
        tl = vp.mapToGlobal(QPoint(left, top))
        return QRect(tl.x(), tl.y(), w, h)
    except RuntimeError:
        return QRect()


def hit_test_exposed_item_at_global(
    view: SchematicView,
    gx: int,
    gy: int,
) -> tuple[ItemKey, QGraphicsItem] | None:
    """Hit-test exposed scene items at global screen coordinates ``(gx, gy)``."""

    if not _qt_alive(view):
        return None
    vp = view.viewport()
    if not _qt_alive(vp):
        return None
    entries = live_scene_items(view)
    if not entries:
        return None

    pt_global = QPoint(int(gx), int(gy))
    vp_pt = vp.mapFromGlobal(pt_global)
    if not vp.rect().contains(vp_pt):
        return None
    scene_pt = view.mapToScene(vp_pt)
    sx, sy = float(scene_pt.x()), float(scene_pt.y())

    # 1. Finding badges (topmost compact badges).
    for key, item in entries:
        if key[0] == "finding" and item_global_rect(view, item).contains(pt_global):
            return key, item

    # 2. Xref labels (compact clickable links).
    for key, item in entries:
        if key[0] == "xref" and item_global_rect(view, item).contains(pt_global):
            return key, item

    # 3. Pins (small terminals on device perimeters; closest pin wins).
    best_pin: tuple[float, ItemKey, QGraphicsItem] | None = None
    for key, item in entries:
        if key[0] != "pin":
            continue
        r = item_global_rect(view, item)
        if not r.contains(pt_global):
            continue
        c = r.center()
        d = math.hypot(pt_global.x() - c.x(), pt_global.y() - c.y())
        if best_pin is None or d < best_pin[0]:
            best_pin = (d, key, item)
    if best_pin is not None:
        return best_pin[1], best_pin[2]

    # Helper: true when scene_pt is strictly inside a device's symbol body (not tag/pin halo).
    def _in_any_device_body() -> bool:
        for k, it in entries:
            if k[0] != "device" or not isinstance(it, ComponentItem):
                continue
            try:
                local_pt = it.mapFromScene(scene_pt)
                body = QRectF(float(it._note_dx), float(it._note_dy), float(it._w), float(it._h))
                if body.contains(local_pt):
                    return True
            except RuntimeError:
                continue
        return False

    # 4. Wires by exact stroke proximity when outside device symbol bodies (so wires
    #    running near a device's tag or pin-halo bounds stay directly hit-testable).
    limit = wire_hit_radius_scene(view)
    best_wire: tuple[float, ItemKey, QGraphicsItem] | None = None
    for key, item in entries:
        if key[0] != "wire" or not isinstance(item, WireItem):
            continue
        try:
            d = float(item.distance_to_scene(sx, sy))
        except RuntimeError:
            continue
        if d <= limit + 1e-6 and (best_wire is None or d < best_wire[0]):
            best_wire = (d, key, item)
    if best_wire is not None and not _in_any_device_body():
        return best_wire[1], best_wire[2]

    # 5. Devices (smallest drawn rect wins if nested/overlapping).
    best_dev: tuple[int, ItemKey, QGraphicsItem] | None = None
    for key, item in entries:
        if key[0] != "device":
            continue
        r = item_global_rect(view, item)
        if not r.contains(pt_global):
            continue
        area = r.width() * r.height()
        if best_dev is None or area < best_dev[0]:
            best_dev = (area, key, item)
    if best_dev is not None:
        return best_dev[1], best_dev[2]

    # 6. Exact wire hit fallback if no device matched.
    if best_wire is not None:
        return best_wire[1], best_wire[2]

    # 7. Fallback: wire whose global bounding rect contains the point.
    best_wire_rect: tuple[float, ItemKey, QGraphicsItem] | None = None
    for key, item in entries:
        if key[0] != "wire" or not isinstance(item, WireItem):
            continue
        r = item_global_rect(view, item)
        if not r.contains(pt_global):
            continue
        try:
            d = float(item.distance_to_scene(sx, sy))
        except RuntimeError:
            d = 1e9
        if best_wire_rect is None or d < best_wire_rect[0]:
            best_wire_rect = (d, key, item)
    if best_wire_rect is not None:
        return best_wire_rect[1], best_wire_rect[2]

    return None


def hit_test_exposed_item_at_view(
    view: SchematicView,
    view_pos: QPoint | QPointF,
) -> QGraphicsItem | None:
    """Hit-test exposed items at viewport coordinates *view_pos*."""

    if not _qt_alive(view):
        return None
    vp = view.viewport()
    if not _qt_alive(vp):
        return None
    pt = view_pos.toPoint() if isinstance(view_pos, QPointF) else QPoint(view_pos)
    g = vp.mapToGlobal(pt)
    found = hit_test_exposed_item_at_global(view, g.x(), g.y())
    return found[1] if found is not None else None


# ---------------------------------------------------------------------------
# Node registry & QAccessibleInterface implementations
# ---------------------------------------------------------------------------


def _get_or_create_node(
    view: SchematicView,
    owner_widget: QWidget,
    key: ItemKey,
    live_keys: set[ItemKey],
) -> _CanvasItemNode:
    nodes: dict[tuple[int, ItemKey], _CanvasItemNode] = getattr(view, "_a11y_nodes", None)
    if nodes is None:
        nodes = {}
        view._a11y_nodes = nodes
    cache_key = (id(owner_widget), key)
    node = nodes.get(cache_key)
    if node is not None and _qt_alive(node):
        return node
    if len(nodes) >= _MAX_CACHED_NODES:
        stale = [k for k in nodes if k[1] not in live_keys or not _qt_alive(nodes[k])]
        for k in stale:
            old = nodes.pop(k, None)
            if _qt_alive(old):
                old.deleteLater()
    node = _CanvasItemNode(key, view, owner_widget)
    nodes[cache_key] = node
    return node


class CanvasItemAccessible(QAccessibleObject):
    """Accessible interface for a single exposed ``QGraphicsItem`` on ``SchematicView``."""

    _ROLES = {
        "device": QAccessible.Role.Graphic,
        "wire": QAccessible.Role.Graphic,
        "pin": QAccessible.Role.Indicator,
        "finding": QAccessible.Role.AlertMessage,
        "xref": QAccessible.Role.Link,
    }

    def __init__(self, node: _CanvasItemNode) -> None:
        super().__init__(node)
        self._node_ref = weakref.ref(node)

    def _node(self) -> _CanvasItemNode | None:
        node = self._node_ref()
        return node if _qt_alive(node) else None

    def _resolve(self) -> tuple[SchematicView, QGraphicsItem] | tuple[None, None]:
        node = self._node()
        if node is None:
            return None, None
        view = node.view()
        if view is None:
            return None, None
        item = find_live_item(view, node.key)
        if item is None:
            return None, None
        return view, item

    def isValid(self) -> bool:
        view, item = self._resolve()
        return view is not None and item is not None and super().isValid()

    def window(self):
        node = self._node()
        view = node.view() if node is not None else None
        if view is None:
            return None
        try:
            win = view.window()
            return win.windowHandle() if _qt_alive(win) else None
        except RuntimeError:
            return None

    def childCount(self) -> int:
        return 0

    def indexOfChild(self, child: QAccessibleInterface | None) -> int:
        del child
        return -1

    def parent(self) -> QAccessibleInterface | None:
        node = self._node()
        if node is None:
            return None
        owner = node.owner_widget()
        if owner is None:
            return None
        return QAccessible.queryAccessibleInterface(owner)

    def child(self, index: int) -> QAccessibleInterface | None:
        del index
        return None

    def childAt(self, x: int, y: int) -> QAccessibleInterface | None:
        del x, y
        return None

    def role(self) -> QAccessible.Role:
        node = self._node()
        kind = node.key[0] if node is not None else ""
        return self._ROLES.get(kind, QAccessible.Role.Graphic)

    def state(self) -> QAccessible.State:
        st = QAccessible.State()
        view, item = self._resolve()
        if view is None or item is None:
            st.invalid = True
            return st
        try:
            if isinstance(item, (ComponentItem, WireItem)):
                st.selectable = True
                st.selected = bool(item.isSelected())
            if not item.isVisible():
                st.invisible = True
        except RuntimeError:
            st.invalid = True
        return st

    def rect(self) -> QRect:
        view, item = self._resolve()
        if view is None or item is None:
            return QRect()
        return item_global_rect(view, item)

    def text(self, t: QAccessible.Text) -> str:
        view, item = self._resolve()
        if view is None or item is None:
            return ""
        meta = metadata_for_item(view, item)
        if meta is None:
            return ""
        if t == QAccessible.Text.Name:
            return str(meta.get("name") or "")
        if t == QAccessible.Text.Description:
            return str(meta.get("description") or "")
        if t == QAccessible.Text.Help:
            try:
                return str(item.toolTip() or "")
            except RuntimeError:
                return ""
        return ""

    def setText(self, t: QAccessible.Text, text: str) -> None:
        del t, text


class CanvasViewAccessible(QAccessibleWidget):
    """Accessible container for ``SchematicView`` (and its ``CanvasViewport``)."""

    def __init__(self, widget: QWidget, view: SchematicView) -> None:
        super().__init__(widget, QAccessible.Role.Canvas, "PanelCAD Canvas")
        self._widget_ref = weakref.ref(widget)
        self._view_ref = weakref.ref(view)

    def _widget(self) -> QWidget | None:
        w = self._widget_ref()
        return w if _qt_alive(w) else None

    def _view(self) -> SchematicView | None:
        v = self._view_ref()
        return v if _qt_alive(v) else None

    def isValid(self) -> bool:
        return self._widget() is not None and self._view() is not None and super().isValid()

    def role(self) -> QAccessible.Role:
        return QAccessible.Role.Canvas

    def text(self, t: QAccessible.Text) -> str:
        view = self._view()
        if view is None:
            return ""
        if t == QAccessible.Text.Name:
            return str(sheet_summary_metadata(view).get("name") or "PanelCAD Canvas")
        if t == QAccessible.Text.Description:
            return str(sheet_summary_metadata(view).get("description") or "")
        return super().text(t)

    def childCount(self) -> int:
        view = self._view()
        if view is None:
            return 0
        return len(live_scene_items(view))

    def child(self, index: int) -> QAccessibleInterface | None:
        view = self._view()
        widget = self._widget()
        if view is None or widget is None or index < 0:
            return None
        entries = live_scene_items(view)
        if index >= len(entries):
            return None
        key = entries[index][0]
        live_keys = {k for k, _item in entries}
        node = _get_or_create_node(view, widget, key, live_keys)
        return QAccessible.queryAccessibleInterface(node)

    def indexOfChild(self, child: QAccessibleInterface | None) -> int:
        if child is None:
            return -1
        view = self._view()
        widget = self._widget()
        if view is None or widget is None:
            return -1
        try:
            obj = child.object()
        except RuntimeError:
            return -1
        if not isinstance(obj, _CanvasItemNode) or not _qt_alive(obj):
            return -1
        if obj.owner_widget() is not widget:
            return -1
        entries = live_scene_items(view)
        for idx, (key, _item) in enumerate(entries):
            if key == obj.key:
                return idx
        return -1

    def childAt(self, x: int, y: int) -> QAccessibleInterface | None:
        view = self._view()
        widget = self._widget()
        if view is None or widget is None:
            return None
        found = hit_test_exposed_item_at_global(view, int(x), int(y))
        if found is None:
            return None
        key = found[0]
        entries = live_scene_items(view)
        live_keys = {k for k, _item in entries}
        node = _get_or_create_node(view, widget, key, live_keys)
        return QAccessible.queryAccessibleInterface(node)


def _canvas_accessible_factory(classname: str, obj: QObject) -> QAccessibleInterface | None:
    del classname
    if not _qt_alive(obj):
        return None
    if isinstance(obj, _CanvasItemNode):
        return CanvasItemAccessible(obj)
    if _is_canvas_view(obj):
        return CanvasViewAccessible(obj, obj)
    if isinstance(obj, CanvasViewport):
        parent = obj.parent()
        if _is_canvas_view(parent) and _qt_alive(parent):
            return CanvasViewAccessible(obj, parent)
    return None


def install_canvas_accessibility() -> None:
    """Install the canvas accessibility factory once per process."""

    global _FACTORY_INSTALLED
    if _FACTORY_INSTALLED:
        return
    QAccessible.installFactory(_canvas_accessible_factory)
    _FACTORY_INSTALLED = True


# ---------------------------------------------------------------------------
# Structured selection context payload builder (Item 3)
# ---------------------------------------------------------------------------


def _selected_context_item(view: SchematicView) -> QGraphicsItem | None:
    scene = getattr(view, "scene", None)
    if not _qt_alive(scene):
        return None
    try:
        selected = [item for item in scene.selectedItems() if _qt_alive(item)]
    except RuntimeError:
        return None
    for cls in (ComponentItem, WireItem, FindingMarker, XrefLabelItem, PinItem):
        for item in selected:
            if isinstance(item, cls):
                if isinstance(item, WireItem) and not item.wire_id:
                    continue
                return item
    return None


def _hovered_context_item(view: SchematicView) -> QGraphicsItem | None:
    """Resolve the currently hovered exposed item, if any."""

    last_pos = getattr(view, "_last_hover_view_pos", None)
    if last_pos is not None:
        hit = hit_test_exposed_item_at_view(view, last_pos)
        if hit is not None:
            return hit

    hover_wire = getattr(view, "_hover_wire", None)
    if _qt_alive(hover_wire) and isinstance(hover_wire, WireItem) and hover_wire.wire_id:
        return hover_wire

    hover_state = getattr(view, "hover_state", None)
    live = getattr(hover_state, "live", None) if hover_state is not None else None
    if live is None or getattr(live, "kind", "empty") == "empty":
        return None

    scene = getattr(view, "scene", None)
    if not _qt_alive(scene):
        return None
    obj_label = str(getattr(live, "object_label", "") or "")
    kind = str(getattr(live, "kind", "") or "")
    try:
        items = list(scene.items())
    except RuntimeError:
        return None
    if kind == "pin" and "." in obj_label:
        cid, pid = obj_label.split(".", 1)
        for item in items:
            if isinstance(item, PinItem) and item.component_id == cid and item.pin_id == pid:
                return item
    elif kind == "device" and obj_label:
        for item in items:
            if isinstance(item, ComponentItem) and item.component_id == obj_label:
                return item
    elif kind == "wire" and obj_label:
        sheet = _active_sheet(view)
        if sheet is not None:
            token = obj_label[5:].strip() if obj_label.lower().startswith("wire ") else obj_label
            matched = next(
                (w for w in sheet.wires if str(w.number or "").strip() == token or w.id == token),
                None,
            )
            if matched is not None:
                for item in items:
                    if isinstance(item, WireItem) and item.wire_id == matched.id:
                        return item
    return None


def hovered_non_ref_item(view: SchematicView) -> QGraphicsItem | None:
    """Return a hovered ``FindingMarker`` or ``XrefLabelItem`` (not tracked by ``HoverRefState``)."""

    last_pos = getattr(view, "_last_hover_view_pos", None)
    if last_pos is None:
        return None
    hit = hit_test_exposed_item_at_view(view, last_pos)
    if isinstance(hit, (FindingMarker, XrefLabelItem)):
        return hit
    return None


def has_selected_context_item(view: SchematicView) -> bool:
    """True when an exposed canvas item is currently selected."""

    return _selected_context_item(view) is not None


def build_selection_context_payload(
    view: SchematicView,
    *,
    view_pos: QPoint | QPointF | None = None,
    item_key: ItemKey | None = None,
) -> dict[str, Any]:
    """Build the structured selection-context dictionary using the shared metadata source.

    Precedence:
    1. Explicit canvas item resolved from *item_key* or *view_pos* (context menu).
    2. Currently selected canvas item.
    3. Currently hovered canvas item.
    4. Active sheet summary.
    """

    target: QGraphicsItem | None = None
    if item_key is not None:
        target = find_live_item(view, item_key)
    if target is None and view_pos is not None:
        target = hit_test_exposed_item_at_view(view, view_pos)
    if target is None:
        target = _selected_context_item(view)
    if target is None:
        target = _hovered_context_item(view)
    if target is not None:
        meta = metadata_for_item(view, target)
        if meta is not None:
            return meta
    return sheet_summary_metadata(view)


def format_selection_context(
    view: SchematicView,
    *,
    view_pos: QPoint | QPointF | None = None,
    item_key: ItemKey | None = None,
) -> str:
    """Return compact, structured JSON text for the current canvas selection/hover/sheet."""

    payload = build_selection_context_payload(view, view_pos=view_pos, item_key=item_key)
    return json.dumps(payload, indent=2, ensure_ascii=False)
