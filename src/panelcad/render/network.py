"""Communications / network sheet drawing."""

from __future__ import annotations

from typing import Any

from panelcad.core.geometry import rotate_point
from panelcad.core.models import CommPort, Component, Device, Sheet
from panelcad.library.catalog import Catalog
from panelcad.library.ports import effective_ports, network_node_caption
from panelcad.render.painter import Painter
from panelcad.render.sheet import parse_pin_ref

NODE_W = 72.0
NODE_H = 42.0
NETWORK_SEE_DY = 3.5
NETWORK_SEE_SIZE = 2.0

_KIND_FILL = {
    "ethernet": "#c8e6c9",
    "serial": "#ffe0b2",
    "usb": "#e1bee7",
    "can": "#b3e5fc",
    "fieldbus": "#d1c4e9",
    "other": "#eceff1",
}
_KIND_INK = {
    "ethernet": "#1b5e20",
    "serial": "#e65100",
    "usb": "#6a1b9a",
    "mixed": "#0b4ea2",
}


def node_size(n_ports: int, has_address: bool = True) -> tuple[float, float]:
    h = max(NODE_H, 22.0 + 8.0 * max(n_ports, 1))
    if has_address:
        h += 10.0
    return (NODE_W, h)


def port_local(port: CommPort, index_on_side: int, count_on_side: int, w: float, h: float) -> tuple[float, float]:
    n = max(count_on_side, 1)
    t = (index_on_side + 1) / (n + 1)
    if port.side == "left":
        return (0.0, h * t)
    if port.side == "top":
        return (w * t, 0.0)
    if port.side == "bottom":
        return (w * t, h)
    return (w, h * t)


def port_layout(ports: list[CommPort], w: float, h: float) -> dict[str, tuple[float, float]]:
    by_side: dict[str, list[CommPort]] = {"left": [], "right": [], "top": [], "bottom": []}
    for p in ports:
        by_side.get(p.side, by_side["right"]).append(p)
    out: dict[str, tuple[float, float]] = {}
    for side, plist in by_side.items():
        for i, p in enumerate(plist):
            out[p.id] = port_local(p, i, len(plist), w, h)
    return out


def port_world(component: Component, port: CommPort, ports: list[CommPort] | None = None) -> tuple[float, float]:
    group = ports or [port]
    w, h = node_size(len(group))
    s = component.visual_scale()
    ov = component.pin_overrides.get(port.id)
    if ov is not None:
        lx, ly = ov.x * s, ov.y * s
    else:
        layout = port_layout(group, w, h)
        lx, ly = layout.get(port.id, (w, h / 2.0))
        lx, ly = lx * s, ly * s
    rx, ry = rotate_point(lx, ly, component.rotation)
    return (component.x + rx, component.y + ry)


def network_endpoint(sheet: Sheet, catalog: Catalog, ref: str) -> tuple[float, float]:
    from panelcad.render.sheet import pin_world

    cid, pid = parse_pin_ref(ref)
    comp = sheet.component(cid)
    device = catalog.get(comp.library_id)
    ports = effective_ports(device, comp)
    for p in ports:
        if p.id == pid:
            return port_world(comp, p, ports)
    try:
        return pin_world(comp, device.pin(pid))
    except KeyError:
        w, h = node_size(len(ports))
        return (comp.x + w, comp.y + h / 2.0)


def network_see_origin(
    device: Device,
    component: Component,
    ports: list[CommPort] | None = None,
) -> tuple[float, float, float, str]:
    """Baseline (x, y, size, align) for a network node's SEE footer."""

    group = effective_ports(device, component) if ports is None else ports
    w, h = node_size(len(group))
    s = component.visual_scale()
    w, h = w * s, h * s
    return (component.x + w / 2.0, component.y + h + NETWORK_SEE_DY, NETWORK_SEE_SIZE, "middle")


def network_node_bodies(
    sheet: Sheet, catalog: Catalog
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Node rectangles and circular port markers drawn on a network sheet."""

    out: list[tuple[str, tuple[float, float, float, float]]] = []
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        ports = effective_ports(device, comp)
        w, h = node_size(len(ports))
        s = comp.visual_scale()
        w, h = w * s, h * s
        out.append((f"body:{comp.id}", (comp.x, comp.y, comp.x + w, comp.y + h)))
        layout = port_layout(ports, w, h)
        for p in ports:
            lx, ly = layout[p.id]
            px, py = comp.x + lx, comp.y + ly
            out.append((f"port:{comp.id}:{p.id}", (px - 2.0, py - 2.0, px + 2.0, py + 2.0)))
    return out


def place_network_see_marks(
    project: Any,
    catalog: Catalog,
    sheet: Sheet,
    routes: dict[str, list[Any]] | None = None,
) -> dict[str, tuple[float, float, str, float, str]]:
    """Anchor ``(x, y, align, size, text)`` for each node's ``SEE`` pointer.

    Seats stay next to their node while clearing node bodies, port circles,
    routed cables, and other reference marks.
    """

    if project is None:
        return {}
    from panelcad.core.ink import text_box
    from panelcad.render.titleblock import working_rect
    from panelcad.render.wire_labels import boxes_overlap
    from panelcad.render.xref import reference_marks

    marks = reference_marks(project, sheet, catalog)
    if not marks:
        return {}
    if routes is None:
        from panelcad.render.wiring import route_sheet_wires

        try:
            routes = route_sheet_wires(sheet, catalog, project=project)
        except (KeyError, ValueError, IndexError):
            routes = {}

    bodies = [box for _name, box in network_node_bodies(sheet, catalog)]
    wire_boxes: list[tuple[float, float, float, float]] = []
    for pts in (routes or {}).values():
        for a, b in zip(pts, pts[1:]):
            if abs(a.x - b.x) <= 1e-6 and abs(a.y - b.y) <= 1e-6:
                continue
            wire_boxes.append(
                (
                    min(a.x, b.x) - 0.35,
                    min(a.y, b.y) - 0.35,
                    max(a.x, b.x) + 0.35,
                    max(a.y, b.y) + 0.35,
                )
            )
    wx, wy, ww, wh = working_rect(sheet)
    frame = (wx + 1.0, wy + 1.0, wx + ww - 1.0, wy + wh - 1.0)

    def _inside(box: tuple[float, float, float, float]) -> bool:
        return (
            box[0] >= frame[0]
            and box[1] >= frame[1]
            and box[2] <= frame[2]
            and box[3] <= frame[3]
        )

    placed_boxes: list[tuple[float, float, float, float]] = []
    out: dict[str, tuple[float, float, str, float, str]] = {}
    for comp in sheet.components:
        text = marks.get(comp.id, "")
        if not text:
            continue
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        ports = effective_ports(device, comp)
        w, h = node_size(len(ports))
        s = comp.visual_scale()
        w, h = w * s, h * s
        x0, y0, x1, y1 = comp.x, comp.y, comp.x + w, comp.y + h
        cx = x0 + w / 2.0
        sx0, sy0, size, align0 = network_see_origin(device, comp, ports)
        candidates = (
            (sx0, sy0, align0),
            (x0 + 2.0, y1 + NETWORK_SEE_DY, "start"),
            (x1 - 2.0, y1 + NETWORK_SEE_DY, "end"),
            (cx, y0 - 1.8, "middle"),
            (x0 + 2.0, y0 - 1.8, "start"),
            (x1 - 2.0, y0 - 1.8, "end"),
            (cx, y1 + 6.0, "middle"),
            (x0 + 2.0, y1 + 6.0, "start"),
            (x1 - 2.0, y1 + 6.0, "end"),
            (cx, y0 - 4.2, "middle"),
        )
        best: tuple[float, float, str] = candidates[0]
        best_score: tuple[int, int, int, int, int] = (10**6, 10**6, 10**6, 10**6, 10**6)
        best_box: tuple[float, float, float, float] | None = None
        for rank, (tx, ty, align) in enumerate(candidates):
            box = text_box(tx, ty, text, size, align)
            if box is None:
                continue
            off_sheet = 0 if _inside(box) else 1
            body_hits = sum(1 for ob in bodies if boxes_overlap(box, ob, pad=0.6))
            wire_hits = sum(1 for wb in wire_boxes if boxes_overlap(box, wb, pad=0.9))
            label_hits = sum(1 for lb in placed_boxes if boxes_overlap(box, lb, pad=0.8))
            score = (off_sheet, body_hits + label_hits, wire_hits, rank, 0)
            if score < best_score:
                best_score = score
                best = (tx, ty, align)
                best_box = box
                if off_sheet == 0 and body_hits == 0 and wire_hits == 0 and label_hits == 0:
                    break
        out[comp.id] = (best[0], best[1], best[2], size, text)
        if best_box is not None:
            placed_boxes.append(best_box)
    return out


def network_see_footer_boxes(
    sheet: Sheet,
    catalog: Catalog,
    project: Any = None,
    *,
    routes: dict[str, list[Any]] | None = None,
) -> list[tuple[float, float, float, float]]:
    """Painted SEE footer text boxes on a network sheet (empty unless network + project)."""

    from panelcad.core.ink import text_box
    from panelcad.core.layout import is_network_sheet

    if project is None or not is_network_sheet(sheet):
        return []
    boxes: list[tuple[float, float, float, float]] = []
    for _cid, (sx, sy, align, size, see) in place_network_see_marks(
        project, catalog, sheet, routes
    ).items():
        box = text_box(sx, sy, see, size, align)
        if box is not None:
            boxes.append(box)
    return boxes


def network_sheet_header(sheet: Sheet) -> str:
    """Heading for a network sheet without duplicating matching name and protocol."""

    if sheet.network is None:
        return ""
    title = str(sheet.network.name or sheet.title or "").strip()
    proto = str(sheet.network.protocol or "").strip()
    if title and proto and title.casefold() != proto.casefold():
        return f"{title}  ·  {proto}"
    return title or proto


def _card_line_budget(
    ports: list[CommPort],
    layout: dict[str, tuple[float, float]],
    w: float,
    y_rel: float,
) -> float:
    """Available width (mm) for centered text at ``y_rel`` inside a node card."""

    from panelcad.render.titleblock import _measure_text_mm

    side_pad = 4.0
    for p in ports:
        if p.side not in {"left", "right"}:
            continue
        _lx, ly = layout[p.id]
        if abs(ly - y_rel) < 4.5:
            label = p.label or p.id
            side_pad = max(side_pad, 4.0 + _measure_text_mm(label, 2.0) + 2.5)
    return max(12.0, w - 2.0 * side_pad)


def draw_network_node(
    painter: Painter,
    device: Device,
    component: Component,
    medium: str = "",
    see: str = "",
    *,
    see_at: tuple[float, float, str, float, str] | None = None,
) -> None:
    from panelcad.render.titleblock import _fit_cell_text

    ports = effective_ports(device, component)
    w, h = node_size(len(ports))
    s = component.visual_scale()
    w, h = w * s, h * s
    layout = port_layout(ports, w, h)
    fill = _KIND_FILL.get(medium if medium != "mixed" else "", "#e3f2fd")
    painter.set_layer("DEVICES")
    painter.set_fill(fill)
    painter.set_stroke("#1b1b1b", 0.45)
    painter.rect(component.x, component.y, w, h)
    painter.set_fill(None)
    painter.set_layer("TEXT")
    painter.text(component.x + w / 2.0, component.y + 8.0, component.id, 3.2, align="middle")
    name = str(component.properties.get("tag") or component.properties.get("catalog") or device.name)
    name_lines, name_size = _fit_cell_text(
        name,
        _card_line_budget(ports, layout, w, 16.0),
        2.1,
        min_single=1.5,
        max_lines=1,
    )
    if name_lines:
        painter.text(component.x + w / 2.0, component.y + 16.0, name_lines[0], name_size, align="middle")
    addr = network_node_caption(component, ports) or "TBD"
    addr_lines, addr_size = _fit_cell_text(
        addr,
        _card_line_budget(ports, layout, w, 25.0),
        2.2,
        min_single=1.5,
        max_lines=1,
    )
    if addr_lines:
        painter.text(
            component.x + w / 2.0,
            component.y + 25.0,
            addr_lines[0],
            addr_size,
            align="middle",
        )
    if see_at is not None:
        sx, sy, salign, ssize, stext = see_at
        painter.set_layer("XREF")
        painter.text(sx, sy, stext, ssize, align=salign)
    elif see:
        sx, sy, size, align = network_see_origin(device, component, ports)
        painter.set_layer("XREF")
        painter.text(sx, sy, see, size, align=align)
    for p in ports:
        lx, ly = layout[p.id]
        px, py = component.x + lx, component.y + ly
        painter.set_layer("DEVICES_DETAIL")
        painter.set_stroke("#1b1b1b", 0.45)
        painter.set_fill(_KIND_FILL.get(p.kind, "#eceff1"))
        painter.circle(px, py, 2.0)
        painter.set_fill(None)
        painter.set_layer("TEXT")
        label = (p.label or p.id)
        if p.side == "left":
            painter.text(px + 4, py + 1.2, label, 2.0, align="start")
        elif p.side == "right":
            painter.text(px - 4, py + 1.2, label, 2.0, align="end")
        else:
            painter.text(px, py - 3.5, label, 2.0, align="middle")


def draw_network_sheet(painter: Painter, sheet: Sheet, catalog: Catalog, project: Any = None) -> None:
    medium = ""
    if sheet.network is not None:
        medium = sheet.network.medium
        header = network_sheet_header(sheet)
        if header:
            painter.set_layer("TEXT")
            painter.text(20, 22, header, 4.0, align="start")
    from panelcad.render.painter import draw_wire_caption
    from panelcad.render.wire_labels import bundle_spec_plan, place_wire_marks
    from panelcad.render.wiring import route_sheet_wires

    try:
        routes = route_sheet_wires(sheet, catalog, project=project)
    except (KeyError, ValueError):
        routes = {}
    see_layouts = place_network_see_marks(project, catalog, sheet, routes)
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        draw_network_node(painter, device, comp, medium, see_at=see_layouts.get(comp.id))
    color = _KIND_INK.get(medium, "#0b4ea2")
    marks = place_wire_marks(sheet, catalog, routes, ladder=False, project=project)
    specs = bundle_spec_plan(sheet, routes, ladder=False)
    for wire in sheet.wires:
        pts = routes.get(wire.id) or []
        if not pts:
            continue
        painter.set_layer("WIRES")
        painter.set_stroke(color, 0.55)
        painter.set_fill(None)
        painter.polyline([(p.x, p.y) for p in pts])
        draw_wire_caption(
            painter,
            wire,
            pts,
            ladder=False,
            at=marks.get(wire.id),
            spec=specs.get(wire.id, ""),
            allow_knockout=False,
        )
