"""Move tags, wire numbers, and cross-references that land on other ink.

The placers pick a first seat. This pass only moves a label that already
intersects another label or a symbol, and it leaves a clear label where it
is. A wire number stays beside its own conductor.
"""

from __future__ import annotations

import hashlib
import json
import marshal
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from math import hypot

from panelcad.core.geometry import Point, point_to_segment_dist
from panelcad.core.ink import text_box
from panelcad.core.models import Project, Sheet
from panelcad.core.primitives import Primitive
from panelcad.library.catalog import Catalog
from panelcad.render.sheet_labels import (
    caption_layouts,
    pin_caption_boxes,
    sheet_symbol_bodies,
    sheet_terminal_dots,
)
from panelcad.render.titleblock import title_block_rect, working_rect
from panelcad.render.wire_labels import (
    CHROME_RAIL_PAD,
    CHROME_RAIL_TOUCH_PAD,
    KNOCKOUT_LEAD_REACH,
    KNOCKOUT_MIN_LEN,
    KNOCKOUT_SHORT_STUB_MAX_SPAN,
    MARK_SIZE,
    SheetChromeObstacles,
    SheetKnockoutContext,
    _drawn_lead_segments,
    boxes_overlap,
    bundle_spec_plan,
    mark_box,
    sheet_chrome_obstacles,
    spec_origin,
    wire_label_hits_chrome,
)
from panelcad.memory import CountLRU, sheet_cache_limit
from panelcad.render.wiring import route_sheet_wires
from panelcad.render.xref import annotation_box

# A number this far from every segment of its wire is not on that wire.
ON_WIRE = 12.0

_CACHE: ContextVar[dict | None] = ContextVar("panelcad_resolved_labels", default=None)
# Survives a sheet switch. Keyed on the sheet, the project, and the library
# geometry those labels were built from. An edit, undo, redo, or import drops it.
# The key is a hash so the cache does not keep a second copy of the project.
_STORED: CountLRU[tuple, "ResolvedLabels"] = CountLRU(sheet_cache_limit)
_COMPUTES = 0


def label_cache_stats() -> tuple[int, int]:
    """(full computes, entries kept). A sheet switch that hits does not compute."""

    return _COMPUTES, len(_STORED)


def clear_resolved_labels() -> None:
    """Drop cached routes and marks. The next sheet paints from the model."""

    _STORED.clear()
    try:
        from panelcad.render.wiring import clear_route_cache

        clear_route_cache()
    except Exception:
        return


def _blob(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))


def _prim_tuple(prim: object) -> tuple:
    if isinstance(prim, Primitive):
        pts = prim.points
        return (
            prim.type,
            prim.x,
            prim.y,
            prim.w,
            prim.h,
            prim.x2,
            prim.y2,
            prim.r,
            prim.start,
            prim.sweep,
            prim.text,
            prim.size,
            prim.fill,
            tuple(pts) if pts else (),
        )
    if isinstance(prim, dict):
        return tuple(
            (
                k,
                tuple(tuple(pt) if isinstance(pt, (list, tuple)) else pt for pt in v)
                if isinstance(v, (list, tuple))
                else v,
            )
            for k, v in sorted(prim.items())
        )
    d = getattr(prim, "__dict__", None)
    if d is None:
        return (repr(prim),)
    pts = d.get("points")
    if pts is not None:
        return (
            d.get("type", d.get("kind")),
            tuple((p.x, p.y) if hasattr(p, "x") else tuple(p) for p in pts),
            d.get("closed"),
            d.get("stroke_width"),
            d.get("fill"),
            d.get("dashed"),
        )
    return (
        d.get("type", d.get("kind")),
        d.get("x1"),
        d.get("y1"),
        d.get("x2"),
        d.get("y2"),
        d.get("x"),
        d.get("y"),
        d.get("w"),
        d.get("h"),
        d.get("cx"),
        d.get("cy"),
        d.get("r"),
        d.get("rx"),
        d.get("ry"),
        d.get("start"),
        d.get("sweep"),
        d.get("start_deg"),
        d.get("span_deg"),
        d.get("d"),
        d.get("text"),
        d.get("size"),
        d.get("anchor"),
        d.get("stroke_width"),
        d.get("fill"),
        d.get("dashed"),
    )


def _device_key(device: object) -> str:
    dump_json = getattr(device, "model_dump_json", None)
    if callable(dump_json):
        return hashlib.blake2s(dump_json().encode("utf-8"), digest_size=16).hexdigest()
    if not hasattr(device, "pins") or not hasattr(device, "primitives"):
        dump = device.model_dump(mode="json") if hasattr(device, "model_dump") else repr(device)
        return _blob(dump)
    panel = getattr(device, "panel", None)
    panel_t = (
        (
            panel.width_mm,
            panel.height_mm,
            panel.depth_mm,
            panel.din_rail,
            panel.in_panel,
            panel.mount,
            panel.dim_source,
            panel.depth_from_generic,
        )
        if panel is not None and hasattr(panel, "width_mm")
        else None
    )
    props = getattr(device, "properties", None)
    props_t = tuple(sorted((str(k), repr(v)) for k, v in props.items())) if isinstance(props, dict) and props else ()
    attrs = getattr(device, "attributes", ())
    f_attrs = getattr(device, "footprint_attributes", ())
    ports = getattr(device, "ports", ())
    f_prims = getattr(device, "footprint_primitives", ())
    payload = (
        getattr(device, "library_id", None),
        getattr(device, "id", None),
        getattr(device, "name", None),
        getattr(device, "category", None),
        getattr(device, "ref_prefix", None),
        tuple(getattr(device, "tags", ()) or ()),
        getattr(device, "schematic_width", None),
        getattr(device, "schematic_height", None),
        getattr(device, "block_kind", None),
        getattr(device, "standard", None),
        panel_t,
        props_t,
        tuple((p.id, p.x, p.y, p.side, p.electrical, p.label, p.jumper) for p in device.pins),
        tuple((a.tag, a.x, a.y, a.h) for a in attrs) if attrs else (),
        tuple((a.tag, a.x, a.y, a.h) for a in f_attrs) if f_attrs else (),
        tuple((cp.id, cp.kind, cp.medium, cp.protocol, cp.connector, cp.side, cp.label) for cp in ports)
        if ports
        else (),
        tuple(_prim_tuple(pr) for pr in device.primitives),
        tuple(_prim_tuple(pr) for pr in f_prims) if f_prims else (),
    )
    return hashlib.blake2s(repr(payload).encode("utf-8"), digest_size=16).hexdigest()


def _library_key(project: Project, catalog: Catalog) -> tuple:
    ids: set[str] = set()
    for page in project.sheets:
        for comp in page.components:
            ids.add(comp.library_id)
    devices = getattr(catalog, "devices", None)
    shared = getattr(devices, "_shared", None)
    raw_data = getattr(devices, "_data", None)
    shared_keys = getattr(devices, "_shared_keys", None)
    rows: list[tuple[str, str]] = []
    for lib_id in sorted(ids):
        if shared is not None and raw_data is not None and lib_id in shared:
            # Read-only inspection of untouched shared entry avoids unnecessary cloning.
            if shared_keys is not None:
                key = shared_keys.get(lib_id)
                if key is None:
                    key = _device_key(raw_data[lib_id])
                    shared_keys[lib_id] = key
                rows.append((lib_id, key))
                continue
            device = raw_data[lib_id]
        else:
            try:
                device = catalog.get(lib_id)
            except KeyError:
                rows.append((lib_id, "missing"))
                continue
        rows.append((lib_id, _device_key(device)))
    return tuple(rows)


def _project_key(project: Project) -> str:
    """Other pages too: a cross-reference moves when a coil on another sheet moves."""

    hasher = hashlib.blake2s(digest_size=16)
    title_json = project.title_block.model_dump_json() if project.title_block is not None else "null"
    hasher.update(title_json.encode("utf-8"))
    hasher.update(b"\0")
    pages = tuple(
        (
            str(page.id),
            str(page.title),
            str(page.kind),
            str(page.drawing_style),
            str(getattr(page, "standard", "")),
            tuple(
                (
                    str(comp.id),
                    str(comp.library_id),
                    round(float(comp.x), 3),
                    round(float(comp.y), 3),
                    int(comp.rotation or 0),
                    round(float(comp.visual_scale() or 1.0), 4),
                )
                for comp in page.components
            ),
            tuple((str(wire.id), str(wire.frm), str(wire.to), str(wire.number)) for wire in page.wires),
        )
        for page in project.sheets
    )
    hasher.update(marshal.dumps((str(project.name), pages)))
    return hasher.hexdigest()


def _digest(value: object) -> str:
    """Short stable hash. The cache keeps this instead of the JSON it came from."""

    hasher = hashlib.blake2s(digest_size=16)
    hasher.update(_blob(value).encode())
    return hasher.hexdigest()


def project_drawing_stamp(project: Project, catalog: Catalog) -> str:
    """Changes when the drawing or the symbols on it change.

    Sheet scenes use this so a cached picture is dropped when the model moves,
    including a revision cloud or a library pin that the route key also sees.
    """

    return _digest((project.model_dump(mode="json"), _library_key(project, catalog)))


def drawing_key(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    *,
    ladder: bool,
    sheet_no: int,
) -> tuple:
    """Everything that moves a route, a wire number, or a tag on this sheet."""

    hasher = hashlib.blake2s(digest_size=16)
    hasher.update(sheet.id.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(b"1" if ladder else b"0")
    hasher.update(b"\0")
    hasher.update(str(int(sheet_no)).encode("ascii"))
    hasher.update(b"\0")
    hasher.update(sheet.model_dump_json().encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(_project_key(project).encode("utf-8"))
    hasher.update(b"\0")
    for lib_id, dev_hash in _library_key(project, catalog):
        hasher.update(lib_id.encode("utf-8"))
        hasher.update(b":")
        hasher.update(dev_hash.encode("utf-8"))
        hasher.update(b"\0")
    return (sheet.id, bool(ladder), int(sheet_no), hasher.hexdigest())


@contextmanager
def share_resolved_labels():
    if _CACHE.get() is not None:
        yield
        return
    token = _CACHE.set({})
    try:
        yield
    finally:
        _CACHE.reset(token)


@dataclass
class ResolvedLabels:
    tags: dict[str, tuple[float, float, str, float]]
    marks: dict[str, tuple[float, float, str]]
    xrefs: list
    routes: dict[str, list[Point]]
    specs: dict[str, str] | None = None


def resolve_labels(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    *,
    ladder: bool = False,
    sheet_no: int = 1,
    captions: bool = True,
    peek: bool = False,
) -> ResolvedLabels:
    """Tag, wire-number, and cross-reference seats after the collision pass.

    *peek* returns the stored result or None, never running the placers.

    *captions* False is the hand-drawn I/O page, which draws the tag alone.
    Reserving room for captions it never draws left no seat for the tag.
    """

    global _COMPUTES
    cache = _CACHE.get()
    key = drawing_key(project, catalog, sheet, ladder=ladder, sheet_no=sheet_no)
    if not captions:
        key = (*key, "no-captions")
    if peek:
        hit = cache.get(key) if cache is not None else None
        return hit if hit is not None else _STORED.get(key)
    if cache is not None and key in cache:
        return cache[key]
    stored = _STORED.get(key)
    if stored is not None:
        if cache is not None:
            cache[key] = stored
        return stored
    _COMPUTES += 1
    # Look the placers up on their modules so a test can replace them.
    import panelcad.render.sheet_labels as sheet_labels
    import panelcad.render.wire_labels as wire_labels
    import panelcad.render.xref as xref_mod

    with wire_labels.share_wire_marks():
        tags = dict(
            sheet_labels.place_device_tags(
                sheet, catalog, ladder=ladder, project=project, sheet_no=sheet_no
            )
        )
        # A missing pin or a rail that was renamed out from under a wire has to
        # raise. Swallowing it drew the sheet with no wires and no error.
        routes = route_sheet_wires(sheet, catalog, project=project)
        marks = dict(
            wire_labels.place_wire_marks(sheet, catalog, routes, ladder=ladder, project=project)
        )
        try:
            xrefs = list(xref_mod.place_xref_labels(project, catalog, sheet, ladder=ladder))
        except (KeyError, ValueError, IndexError):
            xrefs = []
    specs = bundle_spec_plan(sheet, routes, ladder=ladder)
    _avoid(
        sheet,
        catalog,
        project,
        tags,
        marks,
        xrefs,
        routes,
        ladder=ladder,
        sheet_no=sheet_no,
        captions=captions,
        specs=specs,
    )
    resolved = ResolvedLabels(tags=tags, marks=marks, xrefs=xrefs, routes=routes, specs=specs)
    _STORED[key] = resolved
    if cache is not None:
        cache[key] = resolved
    return resolved


def anchor_on_route(x: float, y: float, pts: list[Point], limit: float = ON_WIRE) -> bool:
    """True when (x, y) sits beside a segment of *pts*, not past its ends."""

    return _route_distance(x, y, pts) <= limit


def _avoid(
    sheet: Sheet,
    catalog: Catalog,
    project: Project,
    tags: dict[str, tuple[float, float, str, float]],
    marks: dict[str, tuple[float, float, str]],
    xrefs: list,
    routes: dict[str, list[Point]],
    *,
    ladder: bool,
    sheet_no: int,
    captions: bool = True,
    specs: dict[str, str] | None = None,
) -> None:
    from panelcad.render.sheet_labels import _line_number_boxes

    if specs is None:
        specs = bundle_spec_plan(sheet, routes, ladder=ladder)
    named_bodies = sheet_symbol_bodies(sheet, catalog)
    # Off-page arrows and junction nodes are not "bodies" for routing, but
    # their ink still covers text. A wire number keeps the right to sit on the
    # link its own wire ends on.
    links = _link_bodies(sheet, catalog)
    # I/O cards are solid bodies: text may not touch the card border.
    hand_io_cards = _hand_io_cards(sheet, catalog)
    cards = [(f"card:{cid}", box) for cid, box in hand_io_cards.items()]
    named_bodies = [*named_bodies, *cards, *links]
    bodies = [box for _name, box in named_bodies]
    body_of = {name.split(":", 1)[1]: box for name, box in named_bodies}
    # A wire number may overlap the frame of the device its wire lands on, not
    # the arrow of an off-page link: that arrow is drawn right through it.
    end_body_of = {name.split(":", 1)[1]: box for name, box in named_bodies if name.startswith("body:")}
    wx, wy, ww, wh = working_rect(sheet)
    bounds = (wx, wy, wx + ww, wy + wh)
    tx, ty, tw, th = title_block_rect(sheet)
    fixed = [box for _name, box in pin_caption_boxes(sheet, catalog, project=project)]
    fixed.extend(box for _name, box in _line_number_boxes(project, sheet, catalog, sheet_no=sheet_no))
    from panelcad.render.phase_ink import line_side_callouts

    for callout in line_side_callouts(project, sheet, catalog):
        cbox = text_box(callout.x, callout.y, callout.text, callout.size, callout.align)
        if cbox is not None:
            fixed.append(cbox)
    fixed.append((tx, ty, tx + tw, ty + th))
    fixed.extend(_rating_boxes(sheet, catalog))
    if not ladder:
        from panelcad.core.net_rails import plan_net_rails, rail_trunk_obstacles

        fixed.extend(rail_trunk_obstacles(plan_net_rails(sheet, catalog, project)))
    by_id = {wire.id: wire for wire in sheet.wires}

    def tag_boxes(cid: str, layout: tuple[float, float, str, float]) -> list[tuple[float, float, float, float]]:
        x, y, align, size = layout
        box = text_box(x, y, cid, size, align)
        boxes = [box] if box is not None else []
        comp = _comp(sheet, cid) if captions else None
        if comp is None:
            return boxes
        for cx, cy, calign, csize, line in caption_layouts(comp, layout):
            cbox = text_box(cx, cy, line, csize, calign)
            if cbox is not None:
                boxes.append(cbox)
        return boxes

    def mark_boxes(wid: str, at: tuple[float, float, str]) -> list[tuple[float, float, float, float]]:
        wire = by_id.get(wid)
        if wire is None:
            return []
        text = wire.drawn_mark(ladder=ladder)
        if not text:
            return []
        return [mark_box(at[0], at[1], text, align=at[2], spec=specs.get(wid, ""))]

    def xref_boxes() -> list[tuple[float, float, float, float]]:
        return [annotation_box(ann, x, y, align) for ann, x, y, align in xrefs]

    # Long bus lanes are not tag obstacles unless they are named here. A tag
    # parked above a breaker then sits on the phase lanes.
    conductors = _long_conductor_boxes(routes)
    # Every drawn conductor is an obstacle for text. Only long horizontal buses
    # were before, so a tag or wire number could sit on a lead or a riser.
    # Pin leads are ink the painter adds at the pin. Text may not sit on any
    # of them, the lead of its own wire included: the lead runs at right
    # angles into the body, through a number seated beside the pin.
    lead_routes = _lead_routes(sheet, catalog)
    wire_boxes = _wire_boxes({**routes, **lead_routes})
    all_wires = [box for boxes in wire_boxes.values() for box in boxes]
    # What makes a label move: a conductor or link arrow drawn through its
    # text. Air under WIRE_CLEAR is only a preference while searching, so a
    # label that already reads cleanly stays where it was drawn.
    crossing = _wire_boxes({**routes, **lead_routes}, clear=-TOUCH_DEPTH)
    link_names = {name for name, _box in links}
    plain_named = [(name, box) for name, box in named_bodies if name not in link_names]
    plain_bodies = [box for _name, box in plain_named]
    link_ink = [_shrink(box, 1.0 + TOUCH_DEPTH) for _name, box in links]
    from panelcad.core.electrical import symbol_role
    from panelcad.core.ink import symbol_ink_box
    from panelcad.core.layout import is_network_sheet

    use_ink_rivals = not is_network_sheet(sheet)

    ink_of: dict[str, tuple[float, float, float, float]] = {}
    solid_body_of: dict[str, tuple[float, float, float, float]] = {}
    terminal_ids: set[str] = set()
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        ink_of[comp.id] = symbol_ink_box(comp, device)
        if symbol_role(device) == "terminal":
            terminal_ids.add(comp.id)
        solid = _symbol_solid_box(comp, device)
        if solid is not None:
            solid_body_of[comp.id] = solid
        elif comp.id in body_of:
            solid_body_of[comp.id] = body_of[comp.id]
    # Detect vertically stacked terminal columns (2+ terminals sharing X within 4 mm
    # and spaced <= 26 mm vertically), where top-centered tags collide with the
    # neighbor terminal directly above.
    stacked_terminals: set[str] = set()
    term_comps = [c for c in sheet.components if c.id in terminal_ids]
    stacked_adj: dict[str, set[str]] = {}
    for i, a in enumerate(term_comps):
        for b in term_comps[i + 1 :]:
            if abs(float(a.x) - float(b.x)) <= 4.0 and abs(float(a.y) - float(b.y)) <= 26.0:
                stacked_terminals.add(a.id)
                stacked_terminals.add(b.id)
                stacked_adj.setdefault(a.id, set()).add(b.id)
                stacked_adj.setdefault(b.id, set()).add(a.id)
    term_by_id = {c.id: c for c in term_comps}
    stacked_columns: list[list[str]] = []
    seen_stack: set[str] = set()
    for comp in sorted(term_comps, key=lambda c: (float(c.x), float(c.y), c.id)):
        if comp.id not in stacked_terminals or comp.id in seen_stack:
            continue
        col: list[str] = []
        queue = [comp.id]
        seen_stack.add(comp.id)
        while queue:
            cur = queue.pop(0)
            col.append(cur)
            for nb in stacked_adj.get(cur, ()):
                if nb not in seen_stack:
                    seen_stack.add(nb)
                    queue.append(nb)
        col.sort(key=lambda tid: (float(term_by_id[tid].y), tid))
        stacked_columns.append(col)

    # Choose one consistent side (and uniform X offset when clear) per stacked
    # terminal column so every terminal in the column aligns on the same side
    # whenever space permits.
    stacked_dot_obstacles = (
        [box for _name, box in sheet_terminal_dots(sheet, catalog, ladder=False)]
        if (not ladder and stacked_columns)
        else []
    )
    stacked_pref: dict[str, tuple[str, float | None]] = {}
    for col in stacked_columns:
        col_set = set(col)
        side_scores: dict[str, int] = {"right": 0, "left": 0}
        clean_scores: dict[str, int] = {"right": 0, "left": 0}
        for side_name in ("right", "left"):
            for tid in col:
                tlayout = tags.get(tid)
                tink = ink_of.get(tid)
                if tlayout is None or tink is None:
                    continue
                t_bodies = [
                    (
                        ink_of[name.split(":", 1)[1]]
                        if (
                            name.startswith("body:")
                            and name.split(":", 1)[1] in ink_of
                            and (name == f"body:{tid}" or name.split(":", 1)[1] in terminal_ids)
                        )
                        else box
                    )
                    for name, box in named_bodies
                ]
                t_rivals = [
                    ink_of.get(name.split(":", 1)[1], box)
                    for name, box in named_bodies
                    if name.startswith("body:") and name.split(":", 1)[1] != tid
                ]
                t_others = _others(
                    [],
                    t_bodies,
                    fixed,
                    _all_tags(tags, tag_boxes, skip_ids=col_set),
                    _all_marks(marks, mark_boxes),
                    xref_boxes(),
                )
                t_others.extend(conductors)
                t_others.extend(all_wires)
                if stacked_dot_obstacles:
                    t_others.extend(stacked_dot_obstacles)
                t_size = float(tlayout[3])
                t_comp = _comp(sheet, tid) if captions else None

                def _t_boxes(px, py, palign, _tid=tid, _sz=t_size, _comp=t_comp):
                    trial = (px, py, palign, _sz)
                    own_b = []
                    b = text_box(px, py, _tid, _sz, palign)
                    if b is not None:
                        own_b.append(b)
                    if _comp is not None:
                        for cx, cy, calign, csize, line in caption_layouts(_comp, trial):
                            cb = text_box(cx, cy, line, csize, calign)
                            if cb is not None:
                                own_b.append(cb)
                    return own_b

                seat = _stacked_side_seat(
                    _t_boxes,
                    tink,
                    t_size,
                    t_others,
                    bounds,
                    t_rivals,
                    preferred_side=side_name,
                    only_side=True,
                    prefer_clear_offset=not ladder,
                )
                if seat is not None:
                    side_scores[side_name] += 1
                    if not ladder:
                        seat_dx = (seat[0] - tink[2]) if side_name == "right" else (tink[0] - seat[0])
                        if seat_dx >= 4.0:
                            clean_scores[side_name] += 1
        if not ladder:
            chosen_side = (
                "left"
                if (clean_scores["left"], side_scores["left"])
                > (clean_scores["right"], side_scores["right"])
                else "right"
            )
        else:
            chosen_side = "left" if side_scores["left"] > side_scores["right"] else "right"
        chosen_dx: float | None = None
        dx_candidates = (
            ((8.5, 12.0), (10.0, 12.0), (4.5, TAG_REACH))
            if not ladder
            else ((1.8, TAG_REACH), (2.6, TAG_REACH), (8.5, 12.0), (10.0, 12.0))
        )
        for cand_dx, cand_reach in dx_candidates:
            all_clear = True
            for tid in col:
                tlayout = tags.get(tid)
                tink = ink_of.get(tid)
                if tlayout is None or tink is None:
                    continue
                t_bodies = [
                    (
                        ink_of[name.split(":", 1)[1]]
                        if (
                            name.startswith("body:")
                            and name.split(":", 1)[1] in ink_of
                            and (name == f"body:{tid}" or name.split(":", 1)[1] in terminal_ids)
                        )
                        else box
                    )
                    for name, box in named_bodies
                ]
                t_rivals = [
                    ink_of.get(name.split(":", 1)[1], box)
                    for name, box in named_bodies
                    if name.startswith("body:") and name.split(":", 1)[1] != tid
                ]
                t_others = _others(
                    [],
                    t_bodies,
                    fixed,
                    _all_tags(tags, tag_boxes, skip_ids=col_set),
                    _all_marks(marks, mark_boxes),
                    xref_boxes(),
                )
                t_others.extend(conductors)
                t_others.extend(all_wires)
                if stacked_dot_obstacles:
                    t_others.extend(stacked_dot_obstacles)
                t_size = float(tlayout[3])
                x1, y1, x2, y2 = tink
                sx = x2 + cand_dx if chosen_side == "right" else x1 - cand_dx
                salign = "start" if chosen_side == "right" else "end"
                y_cands = _stacked_y_candidates(
                    y1, y2, t_size, prefer_clear_offset=not ladder
                )
                found_y = False
                for cand_y in y_cands:
                    tb_cand = tag_boxes(tid, (sx, cand_y, salign, t_size))
                    if (
                        tb_cand
                        and all(_inside(b, bounds) for b in tb_cand)
                        and not _hits(tb_cand, t_others)
                        and (not t_rivals or _reads_as_own(tb_cand[0], tink, t_rivals, reach=cand_reach))
                    ):
                        found_y = True
                        break
                if not found_y:
                    all_clear = False
                    break
            if all_clear:
                chosen_dx = cand_dx
                break
        for tid in col:
            stacked_pref[tid] = (chosen_side, chosen_dx)
    chrome = sheet_chrome_obstacles(sheet, catalog, project=project)
    solid_bodies = [
        solid_body_of.get(name.split(":", 1)[1], box)
        for name, box in plain_named
    ]
    knockout_ctx_cache: list[SheetKnockoutContext | None] = [None]
    extra_strokes_cache: list[dict[str, list[list[tuple[float, float]]]] | None] = [None]

    def _get_knockout_ctx() -> SheetKnockoutContext:
        if knockout_ctx_cache[0] is None:
            if extra_strokes_cache[0] is None:
                from panelcad.render.crossings import hop_routes
                from panelcad.render.overlap import ink_polylines

                extra_strokes_cache[0] = ink_polylines(hop_routes(routes))
            knockout_ctx_cache[0] = SheetKnockoutContext(
                sheet,
                catalog,
                routes,
                project=project,
                ladder=ladder,
                marks=marks,
                specs=specs,
                tags=tags,
                extra_strokes=extra_strokes_cache[0],
            )
        return knockout_ctx_cache[0]

    for _ in range(6):
        changed = False
        for cid, layout in list(tags.items()):
            own = tag_boxes(cid, layout)
            own_ink = ink_of.get(cid)
            is_stacked_term = cid in stacked_terminals
            # Test a tag against its own drawn ink (not empty frame padding above
            # the graphics). For stacked terminals, use drawn ink for neighbor
            # terminals too so empty frame padding does not falsely mark neighbors
            # as "covered" and allow a tag to land inside the adjacent terminal body.
            tag_plain_bodies = [
                (
                    ink_of[name.split(":", 1)[1]]
                    if (
                        name.startswith("body:")
                        and name.split(":", 1)[1] in ink_of
                        and (name == f"body:{cid}" or (is_stacked_term and name.split(":", 1)[1] in terminal_ids))
                    )
                    else box
                )
                for name, box in plain_named
            ]
            tag_all_bodies = [
                (
                    ink_of[name.split(":", 1)[1]]
                    if (
                        name.startswith("body:")
                        and name.split(":", 1)[1] in ink_of
                        and (name == f"body:{cid}" or (is_stacked_term and name.split(":", 1)[1] in terminal_ids))
                    )
                    else box
                )
                for name, box in named_bodies
            ]
            blocked_by = _others(
                own, tag_plain_bodies, fixed, _all_tags(tags, tag_boxes, skip=cid), _all_marks(marks, mark_boxes), xref_boxes()
            )
            blocked_by.extend(conductors)
            blocked_by.extend(box for boxes in crossing.values() for box in boxes)
            blocked_by.extend(link_ink)
            rival_inks = [
                ink_of.get(name.split(":", 1)[1], box)
                for name, box in named_bodies
                if name.startswith("body:") and name.split(":", 1)[1] != cid
            ]
            own_reach = TAG_REACH
            if is_stacked_term and own and own_ink is not None:
                tb = own[0]
                if tb[1] >= own_ink[1] - 1.5 and tb[3] <= own_ink[3] + 1.5 and (
                    tb[0] >= own_ink[2] + 0.5 or tb[2] <= own_ink[0] - 0.5
                ):
                    own_reach = 12.0
            off_own = (
                ladder
                and bool(own)
                and own_ink is not None
                and not _reads_as_own(own[0], own_ink, rival_inks, reach=own_reach)
            )
            # For stacked vertical terminal columns, prefer a clean side seat on
            # the column's chosen side when the tag sits above/below in the gap
            # or landed on the opposite side (or off-row in non-ladder mode)
            # while space permits.
            stacked_top_seat = False
            stacked_misaligned = False
            stacked_only_pref_side = False
            pref_side: str | None = None
            pref_dx: float | None = None
            if is_stacked_term and own and own_ink is not None:
                pref_side, pref_dx = stacked_pref.get(cid, ("right", None))
                tb = own[0]
                if tb[2] > own_ink[0] - 0.5 and tb[0] < own_ink[2] + 0.5:
                    stacked_top_seat = True
                elif not ladder:
                    on_pref_side = (
                        tb[0] >= own_ink[2] + 0.5
                        if pref_side == "right"
                        else tb[2] <= own_ink[0] - 0.5
                    )
                    in_y_band = tb[1] >= own_ink[1] - 1.5 and tb[3] <= own_ink[3] + 1.5
                    reads_own = _reads_as_own(tb, own_ink, rival_inks, reach=own_reach)
                    aligned_dx = True
                    if pref_dx is not None:
                        exp_x = (
                            own_ink[2] + pref_dx
                            if pref_side == "right"
                            else own_ink[0] - pref_dx
                        )
                        exp_align = "start" if pref_side == "right" else "end"
                        aligned_dx = (
                            abs(float(layout[0]) - exp_x) <= 0.5
                            and layout[2] == exp_align
                        )
                    else:
                        actual_dx = (
                            tb[0] - own_ink[2]
                            if pref_side == "right"
                            else own_ink[0] - tb[2]
                        )
                        aligned_dx = actual_dx >= 4.0
                    if not on_pref_side or not in_y_band or not reads_own or not aligned_dx:
                        stacked_misaligned = True
                        stacked_only_pref_side = in_y_band and reads_own
            out_of_bounds = any(not _inside(box, bounds) for box in own)
            hits_blocked = _hits(own, blocked_by)
            needs_normal = hits_blocked or off_own or out_of_bounds or stacked_top_seat
            only_oob = out_of_bounds and not hits_blocked and not off_own and not stacked_top_seat
            if not own or (not needs_normal and not stacked_misaligned):
                continue
            tag_ink = [*(box for boxes in crossing.values() for box in boxes), *link_ink]
            tag_fixed = (
                [*fixed, *stacked_dot_obstacles]
                if (is_stacked_term and not ladder and stacked_dot_obstacles)
                else fixed
            )
            search_rivals = (
                rival_inks
                if is_stacked_term
                else [
                    (
                        ink_of.get(other_id, box)
                        if (use_ink_rivals and name.startswith("body:") and other_id not in hand_io_cards)
                        else box
                    )
                    for name, box in named_bodies
                    if (other_id := name.split(":", 1)[1]) != cid
                ]
            )
            found = _search_tag(
                cid,
                layout,
                sheet,
                tag_all_bodies,
                tag_fixed,
                tags,
                tag_boxes,
                marks,
                mark_boxes,
                xref_boxes,
                bounds,
                conductors,
                own_ink if own_ink is not None else body_of.get(cid),
                captions=captions,
                wires=all_wires,
                rivals=search_rivals,
                ink=tag_ink,
                prefer_side=is_stacked_term,
                preferred_side=pref_side,
                preferred_dx=pref_dx,
                side_only=stacked_misaligned and not needs_normal,
                only_preferred_side=stacked_only_pref_side and not needs_normal,
                prefer_clear_offset=is_stacked_term and not ladder,
            )
            if found is not None and found != layout:
                if only_oob:
                    new_own = tag_boxes(cid, found)
                    if (
                        not new_own
                        or any(not _inside(box, bounds) for box in new_own)
                        or _hits(new_own, tag_ink)
                        or _hits(new_own, blocked_by)
                    ):
                        continue
                tags[cid] = found
                knockout_ctx_cache[0] = None
                changed = True
        for index, (ann, x, y, align) in enumerate(list(xrefs)):
            box = annotation_box(ann, x, y, align)
            others = _others([box], bodies, fixed, _all_tags(tags, tag_boxes), _all_marks(marks, mark_boxes), [b for i, b in enumerate(xref_boxes()) if i != index])
            if not _hits([box], others):
                continue
            found = _search_point(
                x,
                y,
                align,
                lambda px, py, palign: [annotation_box(ann, px, py, palign)],
                others,
                bounds,
            )
            if found is not None:
                xrefs[index] = (ann, found[0], found[1], found[2])
                changed = True
        phase_groups = _parallel_vertical_groups(routes, marks)
        ink_strokes_cache: list | None = None
        pin_leads_cache: list | None = None

        def _get_ink_strokes():
            nonlocal ink_strokes_cache
            if ink_strokes_cache is None:
                ink_strokes_cache = [_symbol_ink_strokes(sheet, catalog)]
            return ink_strokes_cache[0]

        def _get_pin_leads():
            nonlocal pin_leads_cache
            if pin_leads_cache is None:
                pin_leads_cache = [_drawn_lead_segments(sheet, catalog)]
            return pin_leads_cache[0]

        for wid, at in list(marks.items()):
            pts = routes.get(wid) or []
            own = mark_boxes(wid, at)
            far = bool(pts) and not anchor_on_route(at[0], at[1], pts)
            if not own:
                continue
            wire_obj = by_id.get(wid)
            mark_text = wire_obj.drawn_mark(ladder=ladder) if wire_obj is not None else ""
            spec_text = specs.get(wid, "")
            chrome_hit = bool(mark_text) and wire_label_hits_chrome(
                own[0],
                at[0],
                at[1],
                mark_text,
                at[2],
                pts,
                chrome,
                spec=spec_text,
                rail_pad=CHROME_RAIL_TOUCH_PAD,
            )
            on_rail_stub = bool(
                pts
                and chrome.rail_segments
                and any(
                    _point_on_segments(end, chrome.rail_segments, tol=1.0)
                    for end in (pts[0], pts[-1])
                )
            )
            others = _others(own, bodies, fixed, _all_tags(tags, tag_boxes), _all_marks(marks, mark_boxes, skip=wid), xref_boxes())
            mine = {wid}
            others.extend(box for other, boxes in wire_boxes.items() if other not in mine for box in boxes)
            non_body_others = [
                *(box for _name, box in links),
                *fixed,
                *_all_tags(tags, tag_boxes),
                *_all_marks(marks, mark_boxes, skip=wid),
                *xref_boxes(),
                *(box for other, boxes in wire_boxes.items() if other not in mine for box in boxes),
            ]
            ignore = _end_bodies(wire_obj, end_body_of)
            trigger = _others(
                own, plain_bodies, fixed, _all_tags(tags, tag_boxes), _all_marks(marks, mark_boxes, skip=wid), xref_boxes()
            )
            trigger.extend(box for other, boxes in crossing.items() if other not in mine for box in boxes)
            trigger.extend(link_ink)
            pinfo = phase_groups.get(wid)
            if pinfo is not None:
                x_own, x_left, x_right, sib_wids = pinfo
                solid_ignore = _end_bodies(wire_obj, solid_body_of)
                on_end_body = _overlap_area(own[0], solid_ignore) > 0.2
                corridor: tuple[float | None, float | None] | None = (x_left, x_right)
                out_of_corridor = not _corridor_ok(own[0], corridor)
                own_x_span = (min(float(p.x) for p in pts), max(float(p.x) for p in pts))
                gap_own_cur, gap_nbr_cur = _phase_edge_gaps(own[0], own_x_span, corridor)
                ambiguous_phase = gap_nbr_cur < gap_own_cur - 0.25
                sib_marks: list[tuple[float, float, float]] = []
                for swid in sib_wids:
                    sat = marks.get(swid)
                    if sat is None:
                        continue
                    sboxes = mark_boxes(swid, sat)
                    if not sboxes:
                        continue
                    sb = sboxes[0]
                    sib_marks.append((phase_groups[swid][0], (sb[0] + sb[2]) * 0.5, (sb[1] + sb[3]) * 0.5))
                order_swapped = not _phase_order_ok(own[0], x_own, sib_marks)
                is_middle = x_left is not None and x_right is not None
                long_middle = is_middle and len(mark_text.strip()) >= KNOCKOUT_MIN_LEN
                on_own_lead_ko = False
                blocked_knockout = False
                if long_middle and at[2] == "middle":
                    kctx_cur = _get_knockout_ctx()
                    if kctx_cur.knockout_box(wire_obj, at, mark_text, pts) is None:
                        blocked_knockout = True
                    elif far:
                        on_own_lead_ko = True
                if (
                    (not far or on_own_lead_ko)
                    and not chrome_hit
                    and not blocked_knockout
                    and not _hits(own, _without(trigger, ignore))
                    and not on_end_body
                    and not out_of_corridor
                    and not order_swapped
                    and not ambiguous_phase
                ):
                    continue
                search_others = [*_without(others, ignore), *solid_ignore]
                stub = False
                if pts:
                    span_x = max(p.x for p in pts) - min(p.x for p in pts)
                    span_y = max(p.y for p in pts) - min(p.y for p in pts)
                    stub = span_x < 8.0 and span_y < 8.0
                beside = (not is_middle) and (not chrome_hit) and (not on_rail_stub) and stub and (on_end_body or far)
                found = _search_on_wire(
                    wid,
                    at,
                    pts,
                    by_id,
                    specs,
                    ladder,
                    search_others,
                    bounds,
                    [],
                    route_limit=42.0 if beside else ON_WIRE,
                    beside_stub=beside,
                    end_bodies=solid_ignore,
                    corridor=corridor,
                    x_own=x_own,
                    own_x_span=own_x_span,
                    sibling_marks=sib_marks,
                    symbol_strokes=_get_ink_strokes(),
                    pin_leads=_get_pin_leads(),
                    chrome=chrome,
                    chrome_hit=chrome_hit,
                    non_body_others=non_body_others,
                    solid_bodies=solid_bodies,
                    knockout_ctx=_get_knockout_ctx() if long_middle else None,
                )
            else:
                # A number may graze its own terminals. Sitting on the symbol body
                # is still a collision. Keep the body as an obstacle on every pass
                # so a mark that just left the outline does not snap back onto it.
                on_end_body = _overlap_area(own[0], ignore) > 0.2
                if (
                    not far
                    and not chrome_hit
                    and not _hits(own, _without(trigger, ignore))
                    and not on_end_body
                ):
                    continue
                stub = False
                if pts:
                    span_x = max(p.x for p in pts) - min(p.x for p in pts)
                    span_y = max(p.y for p in pts) - min(p.y for p in pts)
                    stub = span_x < 8.0 and span_y < 8.0
                # Far column seats are only for millimetre-scale jumpers. A long
                # rung or a rail stub stays within ON_WIRE of the conductor.
                beside = (not chrome_hit) and (not on_rail_stub) and stub and (on_end_body or far)
                found = _search_on_wire(
                    wid,
                    at,
                    pts,
                    by_id,
                    specs,
                    ladder,
                    others,
                    bounds,
                    [],
                    route_limit=42.0 if beside else ON_WIRE,
                    beside_stub=beside,
                    end_bodies=ignore,
                    symbol_strokes=_get_ink_strokes(),
                    pin_leads=_get_pin_leads(),
                    chrome=chrome,
                    chrome_hit=chrome_hit,
                    non_body_others=non_body_others,
                    solid_bodies=solid_bodies,
                )
            if found is not None and found != at:
                marks[wid] = found
                if knockout_ctx_cache[0] is not None:
                    new_boxes = mark_boxes(wid, found)
                    knockout_ctx_cache[0].set_mark_box(wid, new_boxes[0] if new_boxes else None)
                changed = True
        if not changed:
            break


# Clear air between text and a conductor it does not belong to (mm).
WIRE_CLEAR = 0.4


def _lead_routes(sheet: Sheet, catalog: Catalog) -> dict[str, list[Point]]:
    """Pin leads as two-point routes keyed "lead:<comp>.<pin>"."""

    from panelcad.core.pin_ink import lead_segments

    out: dict[str, list[Point]] = {}
    cards = _hand_io_cards(sheet, catalog)
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None or not device.primitives or comp.id in cards:
            continue
        try:
            segs = lead_segments(device, comp)
        except (KeyError, ValueError):
            continue
        for pid, (x1, y1, x2, y2) in segs:
            out[f"lead:{comp.id}.{pid}"] = [Point(x=x1, y=y1), Point(x=x2, y=y2)]
    return out


# How far ink must reach into a text box before it counts as drawn through it.
TOUCH_DEPTH = 0.15


def _shrink(box, by: float):
    return (box[0] + by, box[1] + by, box[2] - by, box[3] - by)


def _wire_boxes(
    routes: dict[str, list[Point]], clear: float | None = None
) -> dict[str, list[tuple[float, float, float, float]]]:
    """One box per route segment, shrunk so _hits' 1 mm pad leaves WIRE_CLEAR.

    A conductor is a hairline. The full text pad around it pushed labels a
    millimetre further off every lead than they need to be.
    """

    shrink = 1.0 - (WIRE_CLEAR if clear is None else clear)
    out: dict[str, list[tuple[float, float, float, float]]] = {}
    for wid, pts in routes.items():
        boxes = []
        for a, b in zip(pts, pts[1:]):
            if hypot(b.x - a.x, b.y - a.y) < 0.05:
                continue
            boxes.append(
                (
                    min(a.x, b.x) + shrink,
                    min(a.y, b.y) + shrink,
                    max(a.x, b.x) - shrink,
                    max(a.y, b.y) - shrink,
                )
            )
        out[wid] = boxes
    return out


def _hand_io_cards(sheet: Sheet, catalog: Catalog) -> dict[str, tuple[float, float, float, float]]:
    """Drawn extent of each I/O card on a hand-drawn I/O page.

    draw_io_sheet paints the module as a card wider than its library symbol,
    with the pins on the card edge. The symbol box missed the strip between,
    so wire numbers were seated across the card border.
    """

    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet

    if not is_io_sheet(sheet) or is_generated_io_sheet(sheet):
        return {}
    from panelcad.render.io_ladder import io_card_size, is_io_module

    out = {}
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None or not is_io_module(device):
            continue
        w, h = io_card_size(device, comp)
        out[comp.id] = (comp.x, comp.y, comp.x + w, comp.y + h)
    return out


def _link_bodies(sheet: Sheet, catalog: Catalog) -> list[tuple[str, tuple[float, float, float, float]]]:
    from panelcad.render.sheet_labels import symbol_body_box

    out = []
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        cat = (device.category or "").lower()
        if not cat.startswith("connection.") or "terminal" in cat or cat.startswith("connection.notes"):
            continue
        if not device.primitives:
            continue
        out.append((f"link:{comp.id}", symbol_body_box(comp, device)))
    return out


def _long_conductor_boxes(routes: dict[str, list[Point]]) -> list[tuple[float, float, float, float]]:
    """Boxes around conductor runs long enough to be a bus, not a pin stub."""

    boxes = []
    half = 0.6
    for pts in routes.values():
        for start, end in zip(pts, pts[1:]):
            # Only a long horizontal bus. A column lead is vertical and must
            # not shove the device tag off the symbol.
            if abs(start.y - end.y) > 0.6 or hypot(end.x - start.x, end.y - start.y) < 18.0:
                continue
            boxes.append(
                (
                    min(start.x, end.x) - half,
                    min(start.y, end.y) - half,
                    max(start.x, end.x) + half,
                    max(start.y, end.y) + half,
                )
            )
    return boxes


def _search_tag(
    cid,
    layout,
    sheet,
    bodies,
    fixed,
    tags,
    tag_boxes,
    marks,
    mark_boxes,
    xref_boxes,
    bounds,
    conductors=None,
    owner_body=None,
    *,
    captions: bool = True,
    wires=None,
    rivals=None,
    ink=None,
    prefer_side: bool = False,
    preferred_side: str | None = None,
    preferred_dx: float | None = None,
    side_only: bool = False,
    only_preferred_side: bool = False,
    prefer_clear_offset: bool = False,
):
    x, y, align, size = layout
    comp = _comp(sheet, cid)
    caption_comp = comp if captions else None

    def boxes_at(px, py, palign):
        trial = (px, py, palign, size)
        own = []
        box = text_box(px, py, cid, size, palign)
        if box is not None:
            own.append(box)
        if caption_comp is not None:
            for cx, cy, calign, csize, line in caption_layouts(caption_comp, trial):
                cbox = text_box(cx, cy, line, csize, calign)
                if cbox is not None:
                    own.append(cbox)
        return own

    others = _others([], bodies, fixed, _all_tags(tags, tag_boxes, skip=cid), _all_marks(marks, mark_boxes), xref_boxes())
    others.extend(conductors or [])
    others.extend(wires or [])
    # The phase lanes run in the band above a feeder column, which is also
    # where the tag wants to sit. Only then try a seat beside the symbol.
    # Doing this for every blocked tag pulled F1 off the overload.
    current = boxes_at(x, y, align)
    if comp is not None and current and _hits(current, conductors or []):
        from panelcad.core.ink import TEXT_ADVANCE

        tag_w = size * TEXT_ADVANCE * max(1, len(cid))
        for baseline in (comp.y + 12.0, comp.y + 20.0, comp.y + 28.0):
            trial = (comp.x - tag_w / 2.0 - 1.8, baseline, "middle")
            boxes = boxes_at(*trial)
            if boxes and all(_inside(box, bounds) for box in boxes) and not _hits(boxes, others):
                return (trial[0], trial[1], trial[2], size)
    covered = None
    if owner_body is not None and not prefer_side:
        covered = {
            tuple(box)
            for box in bodies
            if tuple(box) != tuple(owner_body) and _rects_touch(owner_body, box)
        }
    if prefer_side and owner_body is not None:
        side_seat = _stacked_side_seat(
            boxes_at,
            owner_body,
            size,
            others,
            bounds,
            rivals or [],
            preferred_side=preferred_side,
            preferred_dx=preferred_dx,
            only_side=only_preferred_side,
            prefer_clear_offset=prefer_clear_offset,
        )
        if side_seat is not None:
            return (side_seat[0], side_seat[1], side_seat[2], size)
        if side_only:
            return None
    if ink is not None:
        # The seat the plain search has always picked stands when no wire or
        # link arrow is drawn through it and it still reads as this symbol's
        # tag. A seat that drifts away onto a neighbour falls through to
        # _beside_body so the tag stays attached to its own device.
        plain = [box for box in others if box not in (wires or [])] if wires else others
        first = _search_point(
            x, y, align, boxes_at, plain, bounds, prefer_up=True, owner_body=owner_body, covered_neighbors=covered
        )
        if first is not None:
            first_boxes = boxes_at(*first)
            if owner_body is None or not first_boxes:
                reads_own = True
            else:
                own_gap = _box_gap(first_boxes[0], owner_body)
                moved = hypot(first[0] - x, first[1] - y)
                reads_own = own_gap <= TAG_REACH and (
                    not rivals
                    or moved <= 4.0
                    or _reads_as_own(first_boxes[0], owner_body, rivals)
                )
            if reads_own and not _hits(first_boxes, ink):
                return (first[0], first[1], first[2], size)
    if owner_body is not None:
        seat = _beside_body(boxes_at, owner_body, size, others, bounds, rivals or [], covered)
        if seat is not None:
            return (seat[0], seat[1], seat[2], size)
    found = _search_point(
        x,
        y,
        align,
        boxes_at,
        others,
        bounds,
        prefer_up=True,
        owner_body=owner_body,
        covered_neighbors=covered,
        rivals=rivals,
    )
    if found is None and (wires or rivals):
        # Nothing clears every conductor and reads as this symbol's tag. Take
        # the seat the plain search finds rather than leave the tag where it
        # was blocked; the covered-label check reports what is still crossed.
        plain = [box for box in others if box not in (wires or [])] if wires else others
        found = _search_point(
            x, y, align, boxes_at, plain, bounds, prefer_up=True, owner_body=owner_body, covered_neighbors=covered
        )
    if found is None:
        return None
    return (found[0], found[1], found[2], size)


# A tag further than this from its own symbol no longer reads as its tag.
TAG_REACH = 6.0


def _box_gap(a, b) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return hypot(dx, dy)


def _reads_as_own(box, owner_body, rivals, *, reach: float = TAG_REACH) -> bool:
    """True when the tag is near its symbol and no other symbol is nearer."""

    own = _box_gap(box, owner_body)
    if own > reach:
        return False
    return all(_box_gap(box, other) > own + 0.2 for other in rivals)


def _stacked_y_candidates(
    y1: float,
    y2: float,
    size: float,
    *,
    prefer_clear_offset: bool = False,
) -> tuple[float, ...]:
    mid_y = (y1 + y2) * 0.5 + size * 0.35
    if prefer_clear_offset:
        step = max(3.6, size * 1.35)
        return (
            mid_y,
            mid_y - step,
            mid_y + step,
            y1 + size * 0.9,
            y2 - size * 0.25,
        )
    return (mid_y,)


def _stacked_side_seat(
    boxes_at,
    body,
    size,
    others,
    bounds,
    rivals,
    *,
    preferred_side: str | None = None,
    preferred_dx: float | None = None,
    only_side: bool = False,
    prefer_clear_offset: bool = False,
):
    """Side-aligned seats for vertically stacked terminals, clear of wires and bodies.

    Tries every valid seat on ``preferred_side`` (shared column offset first,
    then close seats within ``TAG_REACH``, then wide seats stepping cleanly
    past an adjacent vertical wire riser — or wide connection-dot-clearing
    offsets first when ``prefer_clear_offset`` is set for non-ladder sheets)
    before falling back to the opposite side when space on the preferred side
    is blocked.
    """

    x1, y1, x2, y2 = body
    mid_y = (y1 + y2) * 0.5 + size * 0.35
    if prefer_clear_offset:
        y_cands = _stacked_y_candidates(y1, y2, size, prefer_clear_offset=True)
        offsets = (
            (8.5, 12.0),
            (10.0, 12.0),
            (4.5, TAG_REACH),
            (2.6, TAG_REACH),
            (1.8, TAG_REACH),
        )
        right_seats: list[tuple[float, float, str, float]] = [
            (x2 + dx, sy, "start", reach)
            for dx, reach in offsets
            for sy in y_cands
        ]
        left_seats: list[tuple[float, float, str, float]] = [
            (x1 - dx, sy, "end", reach)
            for dx, reach in offsets
            for sy in y_cands
        ]
    else:
        right_seats = [
            (x2 + 1.8, mid_y, "start", TAG_REACH),
            (x2 + 2.6, mid_y, "start", TAG_REACH),
            (x2 + 1.8, y1 + size * 0.9, "start", TAG_REACH),
            (x2 + 1.8, y2 - size * 0.25, "start", TAG_REACH),
            (x2 + 8.5, mid_y, "start", 12.0),
            (x2 + 10.0, mid_y, "start", 12.0),
        ]
        left_seats = [
            (x1 - 1.8, mid_y, "end", TAG_REACH),
            (x1 - 2.6, mid_y, "end", TAG_REACH),
            (x1 - 1.8, y1 + size * 0.9, "end", TAG_REACH),
            (x1 - 1.8, y2 - size * 0.25, "end", TAG_REACH),
            (x1 - 8.5, mid_y, "end", 12.0),
            (x1 - 10.0, mid_y, "end", 12.0),
        ]
    primary = preferred_side or "right"
    if preferred_dx is not None:
        reach = TAG_REACH if preferred_dx <= TAG_REACH else 12.0
        pref_ys = _stacked_y_candidates(
            y1, y2, size, prefer_clear_offset=prefer_clear_offset
        )
        if primary == "right":
            right_seats = [
                *((x2 + preferred_dx, sy, "start", reach) for sy in pref_ys),
                *right_seats,
            ]
        else:
            left_seats = [
                *((x1 - preferred_dx, sy, "end", reach) for sy in pref_ys),
                *left_seats,
            ]
    ordered = (
        right_seats
        if (only_side and primary == "right")
        else left_seats
        if (only_side and primary == "left")
        else ([*right_seats, *left_seats] if primary == "right" else [*left_seats, *right_seats])
    )
    for sx, sy, align, reach in ordered:
        boxes = boxes_at(sx, sy, align)
        if not boxes or any(not _inside(box, bounds) for box in boxes):
            continue
        if _hits(boxes, others):
            continue
        if rivals and not _reads_as_own(boxes[0], body, rivals, reach=reach):
            continue
        return (sx, sy, align)
    return None


def _beside_body(boxes_at, body, size, others, bounds, rivals, covered=None):
    """Seats hugging the owner's body, nearest corners first.

    The generic ring search starts from the default seat. When the default
    sits between two stacked symbols every ring step lands nearer the
    neighbour, or far down the sheet, and the tag ends up beside the wrong
    device.
    """

    from panelcad.core.ink import TEXT_ASCENT, TEXT_DESCENT

    gap = 1.4
    up = size * TEXT_ASCENT
    down = size * TEXT_DESCENT
    x1, y1, x2, y2 = body
    height = y2 - y1
    mid_y = (y1 + y2) * 0.5 + size * 0.35
    if height >= 24.0:
        seats = [
            (x1, y1 - gap - down, "start"),
            (x1 - gap, y1 + up, "end"),
            (x2 + gap, y1 + up, "start"),
        ]
        for frac in (0.22, 0.35):
            sy = y1 + height * frac + size * 0.35
            seats.append((x1 - gap, sy, "end"))
            seats.append((x2 + gap, sy, "start"))
        seats.extend(
            (
                (x1 - gap, mid_y, "end"),
                (x2 + gap, mid_y, "start"),
            )
        )
        for frac in (0.65, 0.78):
            sy = y1 + height * frac + size * 0.35
            seats.append((x1 - gap, sy, "end"))
            seats.append((x2 + gap, sy, "start"))
        seats.extend(
            (
                (x1 - gap, y2 - down, "end"),
                (x2 + gap, y2 - down, "start"),
                ((x1 + x2) / 2.0, y2 + gap + up, "middle"),
                (x1, y2 + gap + up, "start"),
            )
        )
    else:
        seats = [
            (x1, y1 - gap - down, "start"),
            (x2 + gap, y1 + up, "start"),
            (x1 - gap, y1 + up, "end"),
            (x2 + gap, y2 - down, "start"),
            (x1 - gap, y2 - down, "end"),
            ((x1 + x2) / 2.0, y2 + gap + up, "middle"),
            (x1, y2 + gap + up, "start"),
            (x2 + gap, mid_y, "start"),
            (x1 - gap, mid_y, "end"),
        ]
    blocking = others
    if covered:
        blocking = [box for box in others if tuple(box) not in covered]
    for sx, sy, align in seats:
        boxes = boxes_at(sx, sy, align)
        if not boxes or any(not _inside(box, bounds) for box in boxes):
            continue
        if _hits(boxes, blocking):
            continue
        if not _reads_as_own(boxes[0], body, rivals):
            continue
        return (sx, sy, align)
    return None


def _symbol_solid_box(comp, device) -> tuple[float, float, float, float] | None:
    """World bounding box of symbol primitives excluding pin lead stems."""

    from panelcad.core.geometry import rotate_point

    prims = getattr(device, "primitives", None) or ()
    if not prims:
        return None
    pins = [(float(p.x), float(p.y)) for p in (getattr(device, "pins", None) or ())]
    scale = float(comp.visual_scale() or 1.0)
    rotation = int(comp.rotation or 0)
    mirror = bool(comp.mirror)

    def _world(lx: float, ly: float) -> tuple[float, float]:
        rx, ry = rotate_point(lx * scale, ly * scale, rotation)
        if mirror:
            rx = -rx
        return (comp.x + rx, comp.y + ry)

    xs: list[float] = []
    ys: list[float] = []

    def _add(lx: float, ly: float) -> None:
        wx, wy = _world(lx, ly)
        xs.append(wx)
        ys.append(wy)

    for prim in prims:
        kind = getattr(prim, "type", "")
        if kind == "rect":
            x0, y0 = float(prim.x), float(prim.y)
            x1, y1 = x0 + float(prim.w), y0 + float(prim.h)
            for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
                _add(cx, cy)
        elif kind == "circle":
            cx, cy, r = float(prim.x), float(prim.y), abs(float(prim.r))
            for lx, ly in ((cx - r, cy - r), (cx + r, cy + r)):
                _add(lx, ly)
        elif kind == "arc":
            cx, cy, r = float(prim.x), float(prim.y), abs(float(prim.r))
            for lx, ly in ((cx - r, cy - r), (cx + r, cy + r)):
                _add(lx, ly)
        elif kind == "line":
            x1, y1 = float(prim.x), float(prim.y)
            x2, y2 = float(prim.x2), float(prim.y2)
            if any(
                hypot(x1 - px, y1 - py) <= 0.9 or hypot(x2 - px, y2 - py) <= 0.9
                for px, py in pins
            ):
                continue
            _add(x1, y1)
            _add(x2, y2)
        elif kind == "polyline":
            for lx, ly in getattr(prim, "points", None) or ():
                _add(float(lx), float(ly))
        elif kind == "text":
            _add(float(prim.x), float(prim.y))
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _parallel_vertical_groups(
    routes: dict[str, list[Point]],
    marks: dict[str, tuple[float, float, str]],
) -> dict[str, tuple[float, float | None, float | None, tuple[str, ...]]]:
    """Group parallel vertical phase wires and compute each wire's x-corridor.

    Returns ``wid -> (x_mid, x_left_limit, x_right_limit, sibling_wids)``.
    """

    items: list[tuple[str, float, float, float, float, float]] = []
    for wid in marks:
        pts = routes.get(wid) or []
        if len(pts) < 2:
            continue
        xs = [float(p.x) for p in pts]
        ys = [float(p.y) for p in pts]
        x_min, x_max = min(xs), max(xs)
        y_lo, y_hi = min(ys), max(ys)
        dx = x_max - x_min
        dy = y_hi - y_lo
        if (dx <= 0.25 and dy >= 0.8) or (dx <= 3.0 and dy >= 1.5):
            items.append((wid, (x_min + x_max) * 0.5, x_min, x_max, y_lo, y_hi))
    if len(items) < 2:
        return {}
    items.sort(key=lambda it: it[1])
    n = len(items)
    parent = list(range(n))

    def _find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    for i in range(n):
        _wi, xm_a, _mn_a, _mx_a, lo_a, hi_a = items[i]
        for j in range(i + 1, n):
            _wj, xm_b, _mn_b, _mx_b, lo_b, hi_b = items[j]
            gap = xm_b - xm_a
            if gap > 25.0:
                break
            if gap < 3.0:
                continue
            if min(hi_a, hi_b) - max(lo_a, lo_b) < 0.8:
                continue
            ra, rb = _find(i), _find(j)
            if ra != rb:
                parent[rb] = ra

    clusters: dict[int, list[tuple[str, float, float, float, float, float]]] = {}
    for idx, entry in enumerate(items):
        clusters.setdefault(_find(idx), []).append(entry)

    out: dict[str, tuple[float, float | None, float | None, tuple[str, ...]]] = {}
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda it: it[1])
        wids = [m[0] for m in members]
        for idx, (wid, x_mid, _x_min, _x_max, _lo, _hi) in enumerate(members):
            x_left = max(m[3] for m in members[:idx]) if idx > 0 else None
            x_right = min(m[2] for m in members[idx + 1 :]) if idx + 1 < len(members) else None
            siblings = tuple(w for w in wids if w != wid)
            out[wid] = (x_mid, x_left, x_right, siblings)
    return out


def _corridor_ok(
    box: tuple[float, float, float, float],
    corridor: tuple[float | None, float | None] | None,
) -> bool:
    if corridor is None:
        return True
    x_left, x_right = corridor
    if x_left is not None and box[0] < x_left + 0.4:
        return False
    if x_right is not None and box[2] > x_right - 0.4:
        return False
    return True


def _phase_order_ok(
    box: tuple[float, float, float, float],
    x_own: float | None,
    sibling_marks: list[tuple[float, float, float]] | None,
) -> bool:
    if x_own is None or not sibling_marks:
        return True
    cx = (box[0] + box[2]) * 0.5
    cy = (box[1] + box[3]) * 0.5
    for sx, scx, scy in sibling_marks:
        if abs(cy - scy) > 4.5:
            continue
        if sx < x_own and cx <= scx + 0.5:
            return False
        if sx > x_own and cx >= scx - 0.5:
            return False
    return True


def _tight_phase_seats(pts: list[Point]) -> list[tuple[float, float, str]]:
    """Close-in left/right seats for tight parallel vertical phase bundles."""

    anchors: list[tuple[float, float]] = []
    for a, b in zip(pts, pts[1:]):
        if abs(a.x - b.x) <= 0.5 and abs(a.y - b.y) >= 0.8:
            for t in (0.5, 0.35, 0.65, 0.70, 0.25, 0.75):
                anchors.append((a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t))
    if not anchors and len(pts) >= 2:
        mx = (pts[0].x + pts[-1].x) * 0.5
        my = (pts[0].y + pts[-1].y) * 0.5
        anchors.append((mx, my))
    seats: list[tuple[float, float, str]] = []
    for mx, my in anchors:
        for d in (2.8, 2.0, 1.6, 1.3, 1.0):
            seats.append((mx + d, my, "start"))
            seats.append((mx - d, my, "end"))
    return seats


def _phase_edge_gaps(
    box: tuple[float, float, float, float],
    own_x_span: tuple[float, float] | None,
    corridor: tuple[float | None, float | None] | None,
) -> tuple[float, float]:
    """Return (gap_to_own_conductor, gap_to_nearest_neighbor_conductor)."""
    if own_x_span is None or corridor is None:
        return (0.0, 1.0e9)
    own_lo, own_hi = own_x_span
    gap_own = max(0.0, box[0] - own_hi, own_lo - box[2])
    x_left, x_right = corridor
    gap_nbr = 1.0e9
    if x_left is not None:
        gap_nbr = min(gap_nbr, box[0] - x_left)
    if x_right is not None:
        gap_nbr = min(gap_nbr, x_right - box[2])
    return (gap_own, gap_nbr)


def _symbol_ink_strokes(
    sheet: Sheet, catalog: Catalog
) -> tuple[
    list[tuple[Point, Point]],
    list[tuple[Point, Point]],
    list[tuple[float, float, float, float]],
]:
    """Drawn symbol outline edges, non-vertical feature strokes, and internal texts."""

    from panelcad.core.geometry import rotate_point
    from panelcad.core.ink import symbol_ink_box
    from panelcad.core.primitives import Primitive, arc_polyline
    from panelcad.render.painter import is_control_coil

    segs: list[tuple[Point, Point]] = []
    feature_segs: list[tuple[Point, Point]] = []
    texts: list[tuple[float, float, float, float]] = []
    cards = _hand_io_cards(sheet, catalog)

    def _add_rect_edges(x0: float, y0: float, x1: float, y1: float) -> None:
        p00 = Point(x=x0, y=y0)
        p10 = Point(x=x1, y=y0)
        p11 = Point(x=x1, y=y1)
        p01 = Point(x=x0, y=y1)
        edges = ((p00, p10), (p10, p11), (p11, p01), (p01, p00))
        segs.extend(edges)
        feature_segs.extend(edges)

    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        if comp.id in cards:
            _add_rect_edges(*cards[comp.id])
            continue
        scale = float(comp.visual_scale() or 1.0)
        s = scale if scale > 0 else 1.0
        rotation = int(comp.rotation or 0)
        mirror = bool(comp.mirror)
        cat = (device.category or "").lower()
        if (
            comp.properties.get("ladder_card")
            or comp.properties.get("ladder_coil")
            or cat.startswith("connection.notes")
            or is_control_coil(device, comp.library_id)
            or not device.primitives
        ):
            _add_rect_edges(*symbol_ink_box(comp, device))
            continue

        def _xf(lx: float, ly: float, _s: float = s, _r: int = rotation, _m: bool = mirror, _c=comp) -> Point:
            rx, ry = rotate_point(lx * _s, ly * _s, _r)
            if _m:
                rx = -rx
            return Point(x=_c.x + rx, y=_c.y + ry)

        for raw in device.primitives:
            prim = raw if isinstance(raw, Primitive) else Primitive.model_validate(raw)
            ptype = prim.type
            if ptype == "rect":
                c0 = _xf(prim.x, prim.y)
                c1 = _xf(prim.x + prim.w, prim.y)
                c2 = _xf(prim.x + prim.w, prim.y + prim.h)
                c3 = _xf(prim.x, prim.y + prim.h)
                edges = ((c0, c1), (c1, c2), (c2, c3), (c3, c0))
                segs.extend(edges)
                feature_segs.extend(edges)
            elif ptype == "line":
                a = _xf(prim.x, prim.y)
                b = _xf(prim.x2, prim.y2)
                if hypot(b.x - a.x, b.y - a.y) >= 0.15:
                    segs.append((a, b))
                    if abs(a.x - b.x) > 0.15:
                        feature_segs.append((a, b))
            elif ptype == "polyline" and len(prim.points) >= 2:
                wpts = [_xf(float(lx), float(ly)) for lx, ly in prim.points]
                for a, b in zip(wpts, wpts[1:]):
                    if hypot(b.x - a.x, b.y - a.y) >= 0.15:
                        segs.append((a, b))
                        feature_segs.append((a, b))
            elif ptype == "circle":
                wpts = [_xf(lx, ly) for lx, ly in arc_polyline(prim.x, prim.y, prim.r, 0.0, 360.0)]
                for a, b in zip(wpts, wpts[1:]):
                    segs.append((a, b))
                    feature_segs.append((a, b))
            elif ptype == "arc":
                wpts = [
                    _xf(lx, ly)
                    for lx, ly in arc_polyline(prim.x, prim.y, prim.r, prim.start, prim.sweep)
                ]
                for a, b in zip(wpts, wpts[1:]):
                    segs.append((a, b))
                    feature_segs.append((a, b))
            elif ptype == "text" and str(prim.text or "").strip():
                pt = _xf(prim.x, prim.y)
                tbox = text_box(pt.x, pt.y, str(prim.text), float(prim.size or 2.2) * s, "middle")
                if tbox is not None:
                    texts.append(tbox)
        from panelcad.core.pin_ink import lead_segments

        try:
            pin_leads = lead_segments(device, comp)
        except (KeyError, ValueError):
            pin_leads = []
        for _pid, (x1, y1, x2, y2) in pin_leads:
            if hypot(x2 - x1, y2 - y1) >= 0.15:
                seg = (Point(x=x1, y=y1), Point(x=x2, y=y2))
                segs.append(seg)
                feature_segs.append(seg)
    return segs, feature_segs, texts


def _point_on_segments(
    pt: Point,
    segs: tuple[tuple[Point, Point], ...] | list[tuple[Point, Point]],
    *,
    tol: float = 1.0,
) -> bool:
    return any(point_to_segment_dist(pt.x, pt.y, a.x, a.y, b.x, b.y) <= tol for a, b in segs)


def _count_segment_hits(
    box: tuple[float, float, float, float],
    segs: list[tuple[Point, Point]] | None,
    *,
    pad: float = 0.45,
) -> int:
    if not segs:
        return 0
    from panelcad.render.wire_labels import _segment_meets_box

    probe = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    return sum(1 for a, b in segs if _segment_meets_box(a, b, probe))


def _box_hits_own_route(
    box: tuple[float, float, float, float],
    pts: list[Point],
    *,
    pad: float = 0.35,
) -> bool:
    from panelcad.render.wire_labels import _segment_meets_box

    probe = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    return any(_segment_meets_box(a, b, probe) for a, b in zip(pts, pts[1:]))


def _count_stroke_hits(
    box: tuple[float, float, float, float],
    symbol_strokes: tuple[
        list[tuple[Point, Point]],
        list[tuple[Point, Point]],
        list[tuple[float, float, float, float]],
    ]
    | None,
    *,
    pad: float = 0.35,
    features_only: bool = False,
) -> int:
    if symbol_strokes is None:
        return 0
    from panelcad.render.wire_labels import _segment_meets_box

    all_segs, feature_segs, texts = symbol_strokes
    segs = feature_segs if features_only else all_segs
    probe = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    hits = sum(1 for a, b in segs if _segment_meets_box(a, b, probe))
    hits += sum(1 for tbox in texts if boxes_overlap(box, tbox, pad=pad))
    return hits


def _squeezed_seats(pts: list[Point]) -> list[tuple[float, float, str]]:
    """Closer off-wire and slid seats used when standard seats are boxed in by rails/symbols."""

    seats: list[tuple[float, float, str]] = []
    for a, b in zip(pts, pts[1:]):
        length = hypot(b.x - a.x, b.y - a.y)
        if length < 2.0:
            continue
        vertical = abs(a.x - b.x) <= abs(a.y - b.y)
        for t in (
            0.50,
            0.45,
            0.55,
            0.40,
            0.60,
            0.35,
            0.65,
            0.30,
            0.70,
            0.24,
            0.76,
            0.18,
            0.82,
            0.12,
            0.88,
        ):
            mx = a.x + (b.x - a.x) * t
            my = a.y + (b.y - a.y) * t
            if vertical:
                for d in (1.4, 1.8, 2.2, 2.8, 3.6):
                    seats.append((mx + d, my, "start"))
                    seats.append((mx - d, my, "end"))
            else:
                for d in (1.4, 1.8, 2.4, 3.2, 4.4):
                    for align in ("middle", "start", "end"):
                        seats.append((mx, my - d, align))
                        seats.append((mx, my + d + MARK_SIZE * 0.90, align))
    return seats


def _vertical_knockout_seats(
    wire: object,
    pts: list[Point],
    knockout_ctx: SheetKnockoutContext,
) -> list[tuple[float, float, str]]:
    """Centered candidate seats along a vertical wire and its endpoint pin-lead corridors."""

    if len(pts) < 2:
        return []
    seats: list[tuple[float, float, str]] = []
    seen: set[tuple[float, float]] = set()

    def _add(x: float, y: float) -> None:
        key = (round(x, 2), round(y, 2))
        if key not in seen:
            seen.add(key)
            seats.append((x, y, "middle"))

    xs = [float(p.x) for p in pts]
    ys = [float(p.y) for p in pts]
    y_min, y_max = min(ys), max(ys)
    x_span = max(xs) - min(xs)
    y_span = y_max - y_min

    # Sample merged vertical spans of the wire itself (including straight stubs split
    # into collinear sub-segments shorter than 2 mm).
    cols: dict[float, list[float]] = {}
    for a, b in zip(pts, pts[1:]):
        if abs(a.x - b.x) <= 0.4 and abs(b.y - a.y) >= 0.2:
            key_x = round((a.x + b.x) * 0.5, 2)
            lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            span = cols.get(key_x)
            if span is None:
                cols[key_x] = [lo, hi]
            else:
                span[0] = min(span[0], lo)
                span[1] = max(span[1], hi)
    for col_x, (lo, hi) in cols.items():
        length = hi - lo
        if length < 0.4:
            continue
        steps = max(4, min(40, int(round(length / 0.5))))
        for idx in range(steps + 1):
            _add(col_x, lo + length * idx / steps)

    # For short vertical inter-device stubs whose gap cannot hold a knockout clear
    # of both visible endpoint pin dots and captions, sample the wire's own
    # vertical endpoint pin leads within reach of the pins.
    if y_span <= KNOCKOUT_SHORT_STUB_MAX_SPAN and x_span <= 3.0:
        top_end = min(pts, key=lambda p: p.y)
        bot_end = max(pts, key=lambda p: p.y)
        for a, b in knockout_ctx.own_vertical_lead_segments(wire):
            lx = (a.x + b.x) * 0.5
            lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            if abs(lx - top_end.x) <= 0.6 and lo < top_end.y:
                seg_lo = max(lo, top_end.y - KNOCKOUT_LEAD_REACH)
                seg_hi = min(hi, top_end.y)
                if seg_hi > seg_lo + 0.2:
                    steps = max(4, int(round((seg_hi - seg_lo) / 0.25)))
                    for idx in range(steps + 1):
                        _add(lx, seg_hi - (seg_hi - seg_lo) * idx / steps)
            if abs(lx - bot_end.x) <= 0.6 and hi > bot_end.y:
                seg_lo = max(lo, bot_end.y)
                seg_hi = min(hi, bot_end.y + KNOCKOUT_LEAD_REACH)
                if seg_hi > seg_lo + 0.2:
                    steps = max(4, int(round((seg_hi - seg_lo) / 0.25)))
                    for idx in range(steps + 1):
                        _add(lx, seg_lo + (seg_hi - seg_lo) * idx / steps)
    return seats


def _search_on_wire(
    wid,
    at,
    pts,
    by_id,
    specs,
    ladder,
    others,
    bounds,
    ignore=None,
    route_limit: float = ON_WIRE,
    beside_stub: bool = False,
    end_bodies=None,
    corridor: tuple[float | None, float | None] | None = None,
    x_own: float | None = None,
    own_x_span: tuple[float, float] | None = None,
    sibling_marks: list[tuple[float, float, float]] | None = None,
    symbol_strokes: tuple[
        list[tuple[Point, Point]],
        list[tuple[Point, Point]],
        list[tuple[float, float, float, float]],
    ]
    | None = None,
    pin_leads: list[tuple[Point, Point]] | None = None,
    chrome: SheetChromeObstacles | None = None,
    chrome_hit: bool = False,
    non_body_others: list[tuple[float, float, float, float]] | None = None,
    solid_bodies: list[tuple[float, float, float, float]] | None = None,
    knockout_ctx: SheetKnockoutContext | None = None,
):
    """A seat on this wire. A blocked seat still beats a number left off the run."""

    wire = by_id.get(wid)
    if wire is None or len(pts) < 2:
        return None
    text = wire.drawn_mark(ladder=ladder)
    if not text:
        return None
    spec = specs.get(wid, "")
    obstacles = _without(others, ignore or [])
    seats = list(_seats(pts) or _short_seats(pts))
    if corridor is not None:
        seats.extend(_tight_phase_seats(pts))
    if knockout_ctx is not None:
        seats.extend(_vertical_knockout_seats(wire, pts, knockout_ctx))
    seats.append((at[0], at[1], at[2]))
    if beside_stub:
        # A 1 mm stub between two fat symbols has no on-wire seat that
        # clears the bodies. Park the number beside the column.
        extra = _body_clear_seats(pts)
        if corridor is not None:
            extra = [
                seat
                for seat in extra
                if _corridor_ok(mark_box(seat[0], seat[1], text, align=seat[2], spec=spec), corridor)
            ]
        seats.extend(extra)
    wire_mid_y = (min(p.y for p in pts) + max(p.y for p in pts)) * 0.5
    best_clear = None
    best_rank = 10**9
    best_knockout = None
    best_knockout_rank: tuple[int, float, float] | None = None
    best_clear_near = None
    best_clear_near_rank = 10**9
    best_clear_on_wire = None
    best_clear_on_wire_rank = 10**9
    best_overlap = None
    best_area = 10**9
    best_overlap_rank = 10**9
    chrome_blocked = bool(chrome_hit)
    if not chrome_blocked and chrome is not None:
        for sx, sy, align in seats:
            probe_box = mark_box(sx, sy, text, align=align, spec=spec)
            if not _inside(probe_box, bounds) or wire_label_hits_chrome(
                probe_box,
                sx,
                sy,
                text,
                align,
                pts,
                chrome,
                spec=spec,
                rail_pad=CHROME_RAIL_TOUCH_PAD,
            ):
                chrome_blocked = True
                break

    def _valid_knockout(
        sx: float, sy: float, align: str
    ) -> tuple[float, float, float, float] | None:
        if knockout_ctx is None or align != "middle" or len(text.strip()) < KNOCKOUT_MIN_LEN:
            return None
        kb = knockout_ctx.knockout_box(wire, (sx, sy, align), text, pts)
        if kb is None:
            return None
        if spec:
            spx, spy, spalign, spsize = spec_origin(sx, sy, text, spec, align)
            if (
                len(spec.strip()) >= KNOCKOUT_MIN_LEN
                and spalign == "middle"
                and knockout_ctx.knockout_box(wire, (spx, spy, spalign), spec, pts, size=spsize)
                is None
            ):
                return None
        return kb

    def _consider(candidates: list[tuple[float, float, str]]) -> None:
        nonlocal best_clear, best_rank, best_knockout, best_knockout_rank
        nonlocal best_clear_near, best_clear_near_rank
        nonlocal best_clear_on_wire, best_clear_on_wire_rank
        nonlocal best_overlap, best_area, best_overlap_rank, chrome_blocked
        for sx, sy, align in candidates:
            box = mark_box(sx, sy, text, align=align, spec=spec)
            in_corridor = _corridor_ok(box, corridor)
            in_order = _phase_order_ok(box, x_own, sibling_marks)
            gap_own, gap_nbr = _phase_edge_gaps(box, own_x_span, corridor)
            ambiguous_phase = corridor is not None and own_x_span is not None and (gap_nbr < gap_own + 0.5)
            kb = _valid_knockout(sx, sy, align)
            on_route = (
                kb is not None
                or (
                    _clamped_route_distance(sx, sy, pts) <= route_limit
                    if beside_stub
                    else anchor_on_route(sx, sy, pts, limit=route_limit)
                )
            )
            # Keep a millimetre-scale jumper's current seat even when it sits
            # beside the bodies. A long rung's current seat still has to lie
            # on the conductor; otherwise a far mark stays parked off the wire.
            is_current = (
                beside_stub
                and abs(sx - at[0]) < 0.05
                and abs(sy - at[1]) < 0.05
                and in_corridor
                and in_order
            )
            if not is_current and not on_route:
                continue
            on_own_wire = _box_hits_own_route(box, pts, pad=0.85)
            stroke_hits = _count_stroke_hits(box, symbol_strokes, pad=0.35)
            seat_inside = _inside(box, bounds)
            seat_chrome_touch = chrome is not None and wire_label_hits_chrome(
                box,
                sx,
                sy,
                text,
                align,
                pts,
                chrome,
                spec=spec,
                rail_pad=CHROME_RAIL_TOUCH_PAD,
            )
            seat_chrome_pad = chrome is not None and (
                seat_chrome_touch
                or wire_label_hits_chrome(
                    box,
                    sx,
                    sy,
                    text,
                    align,
                    pts,
                    chrome,
                    spec=spec,
                    rail_pad=CHROME_RAIL_PAD,
                )
            )
            chrome_reject = seat_chrome_pad if chrome_blocked else seat_chrome_touch
            rank = abs(sx - at[0]) + abs(sy - at[1]) + (0.0 if seat_inside else 30.0)
            if corridor is not None and own_x_span is not None and gap_own < 1.8:
                rank += (1.8 - gap_own) * 15.0
            if (
                kb is not None
                and seat_inside
                and not chrome_reject
                and in_corridor
                and in_order
                and not ambiguous_phase
            ):
                assert knockout_ctx is not None
                hits_obs = _hits([box], obstacles)
                on_route_direct = _box_hits_own_route(box, pts, pad=0.25)
                margin = knockout_ctx.clearance_margin(wire, kb)
                tier = (0 if on_route_direct else 1) + (0 if not hits_obs else 2)
                ko_rank = (tier, -round(min(margin, 1.5), 2), abs(sy - wire_mid_y))
                if best_knockout_rank is None or ko_rank < best_knockout_rank:
                    best_knockout = (sx, sy, align)
                    best_knockout_rank = ko_rank
                continue
            if (
                seat_inside
                and not chrome_reject
                and not _hits([box], obstacles)
                and in_corridor
                and in_order
                and not ambiguous_phase
            ):
                near_stroke = _count_stroke_hits(box, symbol_strokes, pad=0.80) > 0
                if not on_own_wire and not near_stroke:
                    if rank < best_rank:
                        best_clear = (sx, sy, align)
                        best_rank = rank
                    continue
                if not on_own_wire and stroke_hits == 0:
                    if rank < best_clear_near_rank:
                        best_clear_near = (sx, sy, align)
                        best_clear_near_rank = rank
                    continue
                if on_own_wire and not (
                    knockout_ctx is not None and align == "middle" and len(text.strip()) >= KNOCKOUT_MIN_LEN
                ):
                    if rank < best_clear_on_wire_rank:
                        best_clear_on_wire = (sx, sy, align)
                        best_clear_on_wire_rank = rank
                    continue
            # Crossing a foreign conductor or foreign body produces a covered-label
            # error, whereas grazing an own end body does not. When no completely
            # clear seat exists, strongly prefer seats free of rails/border/callouts,
            # pin leads, conductors, symbol outline strokes, solid device bodies,
            # and the wire's own stroke.
            wire_hits = sum(
                1 for other in obstacles if (other[0] > other[2] or other[1] > other[3]) and _hits([box], [other])
            )
            end_list = end_bodies or ()
            end_area = _overlap_area(box, end_list) if end_list else 0.0
            end_body_pen = 40.0 if end_area > 0.0 else 0.0
            own_wire_pen = 20.0 if on_own_wire else 0.0
            ambig_pen = 200.0 if ambiguous_phase else 0.0
            own_dist_pen = gap_own * 10.0 if (corridor is not None and own_x_span is not None) else 0.0
            feature_pen = (
                15.0 * _count_stroke_hits(box, symbol_strokes, pad=2.5, features_only=True)
                if end_area > 0.0
                else 0.0
            )
            solid_area = _overlap_area(box, solid_bodies) if solid_bodies else 0.0
            non_body_hits = (
                1 if (non_body_others is not None and _hits([box], non_body_others)) else 0
            )
            chrome_pen = (
                50000.0
                if seat_chrome_touch
                else (25000.0 if (chrome_blocked and seat_chrome_pad) else 0.0)
            )
            chrome_obstacle_pen = 0.0
            if chrome_blocked:
                lead_hits_touch = _count_segment_hits(box, pin_leads, pad=0.45)
                lead_hits_near = _count_segment_hits(box, pin_leads, pad=1.25)
                lead_hits_comfort = _count_segment_hits(box, pin_leads, pad=2.5)
                near_stroke_hits = _count_stroke_hits(box, symbol_strokes, pad=0.95)
                solid_pad_hit = (
                    any(boxes_overlap(box, sb, pad=0.6) for sb in solid_bodies)
                    if solid_bodies
                    else False
                )
                chrome_obstacle_pen = (
                    lead_hits_touch * 5000.0
                    + lead_hits_near * 1200.0
                    + lead_hits_comfort * 100.0
                    + stroke_hits * 2000.0
                    + near_stroke_hits * 600.0
                    + (4000.0 if solid_area > 0.0 else 0.0)
                    + solid_area * 200.0
                    + (400.0 if solid_pad_hit else 0.0)
                    + non_body_hits * 1000.0
                )
            total_area = _overlap_area(box, obstacles)
            foreign_area = max(0.0, total_area - end_area)
            area = (
                (100000.0 if not seat_inside else 0.0)
                + chrome_pen
                + wire_hits * 200.0
                + stroke_hits * 80.0
                + ambig_pen
                + end_body_pen
                + own_wire_pen
                + own_dist_pen
                + feature_pen
                + chrome_obstacle_pen
                + foreign_area * 10.0
                + end_area
                + (0.0 if in_corridor else 500.0)
                + (0.0 if in_order else 1000.0)
            )
            if area < best_area - 0.01 or (abs(area - best_area) <= 0.01 and rank < best_overlap_rank):
                best_overlap = (sx, sy, align)
                best_area = area
                best_overlap_rank = rank

    _consider(seats)
    if (
        chrome_blocked
        and best_clear is None
        and best_knockout is None
        and best_clear_on_wire is None
        and best_clear_near is None
    ):
        _consider(_squeezed_seats(pts))
    if best_clear is not None:
        return best_clear
    if best_knockout is not None:
        return best_knockout
    if best_clear_on_wire is not None:
        return best_clear_on_wire
    if best_clear_near is not None:
        return best_clear_near
    return best_overlap


def _end_bodies(wire, body_of: dict) -> list[tuple[float, float, float, float]]:
    if wire is None:
        return []
    from panelcad.render.sheet import parse_pin_ref

    found = []
    for end in (wire.frm, wire.to):
        try:
            ref, _pin = parse_pin_ref(end)
        except ValueError:
            continue
        box = body_of.get(ref)
        if box is not None:
            found.append(box)
    return found


def _without(others, ignore):
    if not ignore:
        return others
    kept = []
    for box in others:
        if any(_same_box(box, skip) for skip in ignore):
            continue
        kept.append(box)
    return kept


def _same_box(a, b) -> bool:
    return all(abs(float(a[i]) - float(b[i])) <= 0.05 for i in range(4))


def _overlap_area(box, others) -> float:
    total = 0.0
    for other in others:
        width = min(box[2], other[2]) - max(box[0], other[0])
        height = min(box[3], other[3]) - max(box[1], other[1])
        if width > 0.0 and height > 0.0:
            total += width * height
    return total


def _short_seats(pts: list[Point]) -> list[tuple[float, float, str]]:
    """Midpoint of a lead that is shorter than the normal host."""

    if len(pts) < 2:
        return []
    best = max(zip(pts, pts[1:]), key=lambda pair: hypot(pair[1].x - pair[0].x, pair[1].y - pair[0].y))
    a, b = best
    mx, my = (a.x + b.x) * 0.5, (a.y + b.y) * 0.5
    return _offset_seats(mx, my, abs(a.x - b.x) <= abs(a.y - b.y))


def _body_clear_seats(pts: list[Point]) -> list[tuple[float, float, str]]:
    """Seats far enough beside a fat symbol that a stub's number can leave the body."""

    if len(pts) < 2:
        return []
    span_x = max(p.x for p in pts) - min(p.x for p in pts)
    span_y = max(p.y for p in pts) - min(p.y for p in pts)
    vertical = span_y >= span_x
    # A millimetre-scale jumper between stacked devices may jog either way.
    # Offer both axes so L2 at the column centre can leave a 40 mm breaker.
    stub = span_x < 8.0 and span_y < 8.0
    anchors = [((a.x + b.x) * 0.5, (a.y + b.y) * 0.5) for a, b in zip(pts, pts[1:])]
    anchors.append((sum(p.x for p in pts) / len(pts), sum(p.y for p in pts) / len(pts)))
    seats: list[tuple[float, float, str]] = []
    for ax, ay in anchors:
        for d in (8.0, 12.0, 16.0, 22.0, 28.0, 34.0, 40.0):
            if vertical or stub:
                for dy in (0.0, -3.2, 3.2):
                    seats.append((ax - d, ay + dy, "end"))
                    seats.append((ax + d, ay + dy, "start"))
            if (not vertical) or stub:
                for align in ("middle", "end", "start"):
                    seats.append((ax, ay - d, align))
                for align in ("start", "middle", "end"):
                    seats.append((ax, ay + d, align))
    return seats


def _offset_seats(mx: float, my: float, vertical: bool) -> list[tuple[float, float, str]]:
    seats: list[tuple[float, float, str]] = []
    for d in (3.2, 5.5, 7.5, 9.5, 11.4):
        if vertical:
            seats.append((mx - d, my, "end"))
            seats.append((mx + d * 0.85, my, "start"))
        else:
            seats.append((mx, my - d, "middle"))
            seats.append((mx, my - d, "end"))
            seats.append((mx, my - d, "start"))
            seats.append((mx, my + d * 0.85, "start"))
            seats.append((mx, my + d * 0.85, "middle"))
            seats.append((mx, my + d * 0.85, "end"))
    seats.append((mx, my, "middle"))
    return seats


def _rects_touch(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _faces_away(box: tuple[float, float, float, float], anchor_x: float, body: tuple[float, float, float, float]) -> bool:
    """True when the text sits on the opposite side of the anchor from its symbol."""

    body_x = (body[0] + body[2]) / 2.0
    text_x = (box[0] + box[2]) / 2.0
    return (text_x - anchor_x) * (body_x - anchor_x) < -1.0


def _search_point(
    x,
    y,
    align,
    box_fn,
    others,
    bounds,
    *,
    prefer_up: bool = False,
    owner_body=None,
    covered_neighbors: set[tuple[float, float, float, float]] | None = None,
    rivals=None,
):
    best = None
    best_rank = 10**9
    offsets = [(0.0, 0.0)]
    for radius in (2.0, 4.0, 6.0, 9.0, 12.0, 16.0, 22.0, 30.0, 40.0):
        offsets.extend(
            (
                (0.0, -radius),
                (-radius, -radius * 0.4),
                (radius, -radius * 0.4),
                (-radius, 0.0),
                (radius, 0.0),
                (0.0, radius),
                (-radius, radius * 0.5),
                (radius, radius * 0.5),
            )
        )
    for dx, dy in offsets:
        for palign in (align, "start", "end", "middle"):
            boxes = box_fn(x + dx, y + dy, palign)
            if not boxes or any(not _inside(box, bounds) for box in boxes):
                continue
            if owner_body is not None and _faces_away(boxes[0], x, owner_body):
                continue
            if owner_body is not None and rivals is not None and not _reads_as_own(boxes[0], owner_body, rivals):
                continue
            # A symbol drawn on top of its neighbor (a lamp on a button) makes
            # the neighbor's box cover the lamp's own tag corner. That neighbor
            # is not a reason to flip the tag away from the lamp. The lamp's
            # own body still blocks the tag.
            blocking = others
            if owner_body is not None and covered_neighbors:
                blocking = [box for box in others if tuple(box) not in covered_neighbors]
            if _hits(boxes, blocking):
                continue
            rank = abs(dx) + abs(dy) + (0.0 if palign == align else 1.5)
            if prefer_up and dy > 0:
                rank += 4.0
            if rank < best_rank:
                best = (x + dx, y + dy, palign)
                best_rank = rank
    return best


def _seats(pts: list[Point]) -> list[tuple[float, float, str]]:
    seats: list[tuple[float, float, str]] = []
    for a, b in zip(pts, pts[1:]):
        length = hypot(b.x - a.x, b.y - a.y)
        if length < 2.0:
            continue
        vertical = abs(a.x - b.x) <= abs(a.y - b.y)
        for t in (0.5, 0.35, 0.65, 0.25, 0.75):
            mx = a.x + (b.x - a.x) * t
            my = a.y + (b.y - a.y) * t
            seats.extend(_offset_seats(mx, my, vertical))
    return seats


def _route_distance(x: float, y: float, pts: list[Point]) -> float:
    best = 10**9
    for a, b in zip(pts, pts[1:]):
        best = min(best, _segment_distance(x, y, a.x, a.y, b.x, b.y))
    return best


def _clamped_route_distance(x: float, y: float, pts: list[Point]) -> float:
    """Distance to the nearest point of the polyline, including the ends.

    A 1 mm stub between two symbols has almost no interior, so a number
    parked beside it must still count as on that wire.
    """

    best = 10**9
    for a, b in zip(pts, pts[1:]):
        best = min(best, point_to_segment_dist(x, y, a.x, a.y, b.x, b.y))
    return best


def _segment_distance(x: float, y: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    if length2 <= 1e-6:
        return hypot(x - x1, y - y1)
    t = ((x - x1) * dx + (y - y1) * dy) / length2
    if t < 0.0 or t > 1.0:
        return 10**6
    return hypot(x - (x1 + t * dx), y - (y1 + t * dy))


def _rating_boxes(sheet: Sheet, catalog: Catalog) -> list[tuple[float, float, float, float]]:
    from panelcad.core.pins import rating_caption_positions, terminal_status_caption

    boxes = []
    for comp in sheet.components:
        device = catalog.devices.get(comp.library_id)
        if device is None:
            continue
        scale = comp.visual_scale()
        for cx, cy, line in rating_caption_positions(comp, device.schematic_height, scale, device.schematic_width):
            box = text_box(cx, cy, line, 2.2, "start")
            if box is not None:
                boxes.append(box)
        tcap = terminal_status_caption(comp, device, scale)
        if tcap is not None:
            cx, cy, calign, csize, line = tcap
            box = text_box(cx, cy, line, csize, calign)
            if box is not None:
                boxes.append(box)
    return boxes


def _all_tags(
    tags,
    tag_boxes,
    *,
    skip: str = "",
    skip_ids: set[str] | frozenset[str] | None = None,
) -> list[tuple[float, float, float, float]]:
    out = []
    for cid, layout in tags.items():
        if cid == skip or (skip_ids is not None and cid in skip_ids):
            continue
        out.extend(tag_boxes(cid, layout))
    return out


def _all_marks(marks, mark_boxes, *, skip: str = "") -> list[tuple[float, float, float, float]]:
    out = []
    for wid, at in marks.items():
        if wid == skip:
            continue
        out.extend(mark_boxes(wid, at))
    return out


def _others(own, bodies, fixed, tags, marks, xrefs) -> list[tuple[float, float, float, float]]:
    return [*bodies, *fixed, *tags, *marks, *xrefs]


def _hits(own, others) -> bool:
    # One millimetre of air. The glyph is a little wider than the advance used
    # for the box, and a tag that only clears by a hair still reads as stacked.
    for box in own:
        for other in others:
            if boxes_overlap(box, other, pad=1.0):
                return True
    return False


def _inside(box, bounds) -> bool:
    return box[0] >= bounds[0] - 0.4 and box[1] >= bounds[1] - 0.4 and box[2] <= bounds[2] + 0.4 and box[3] <= bounds[3] + 0.4


def _comp(sheet: Sheet, cid: str):
    try:
        return sheet.component(cid)
    except KeyError:
        return None


@dataclass(frozen=True)
class CoveredLabel:
    kind: str  # "tag" or "mark"
    owner: str  # component id or wire id
    text: str
    x: float
    y: float
    by: tuple[str, ...]


def _segment_crosses_box(a: Point, b: Point, box, inset: float = 0.15) -> bool:
    x1, y1, x2, y2 = box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset
    if x1 >= x2 or y1 >= y2:
        return False
    # Routes are orthogonal. A diagonal is checked by its bounding box, which
    # can only over-report.
    return not (max(a.x, b.x) < x1 or min(a.x, b.x) > x2 or max(a.y, b.y) < y1 or min(a.y, b.y) > y2)


def _network_covered_labels(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
) -> list[CoveredLabel]:
    """Network labels ('SEE ...' and wire marks) overlapping labels, wires, or nodes."""

    from panelcad.render.network import network_node_bodies, place_network_see_marks
    from panelcad.render.wire_labels import place_wire_marks
    from panelcad.render.wiring import route_sheet_wires

    try:
        routes = route_sheet_wires(sheet, catalog, project=project)
    except (KeyError, ValueError, IndexError):
        routes = {}
    bodies = network_node_bodies(sheet, catalog)
    see_marks = place_network_see_marks(project, catalog, sheet, routes)
    wire_marks = place_wire_marks(sheet, catalog, routes, ladder=False, project=project)
    specs = bundle_spec_plan(sheet, routes, ladder=False)

    placed: list[tuple[str, str, str, float, float, tuple[float, float, float, float]]] = []
    for cid, (x, y, align, size, text) in see_marks.items():
        box = text_box(x, y, text, size, align)
        if box is not None:
            placed.append(("tag", cid, text, x, y, box))
    for wire in sheet.wires:
        at = wire_marks.get(wire.id)
        text = wire.drawn_mark(ladder=False)
        if not at or not text:
            continue
        spec = specs.get(wire.id, "")
        box = (
            mark_box(at[0], at[1], text, align=at[2], spec=spec)
            if spec
            else text_box(at[0], at[1], text, 2.3, at[2])
        )
        if box is not None:
            placed.append(("mark", wire.id, text, at[0], at[1], box))

    out: list[CoveredLabel] = []
    for idx, (kind, owner, text, x, y, box) in enumerate(placed):
        hits: list[str] = []
        for jdx, (_okind, _oowner, otext, _ox, _oy, obox) in enumerate(placed):
            if jdx == idx:
                continue
            if boxes_overlap(box, obox):
                hits.append(f"label '{otext}'")
        for wid, pts in routes.items():
            if any(_segment_crosses_box(a, b, box) for a, b in zip(pts, pts[1:])):
                hits.append(f"wire {wid}")
        inset = (box[0] + 0.1, box[1] + 0.1, box[2] - 0.1, box[3] - 0.1)
        for bname, body in bodies:
            if boxes_overlap(inset, body):
                hits.append(bname.replace(":", " "))
        if hits:
            out.append(CoveredLabel(kind, owner, text, x, y, tuple(hits)))
    return out


def covered_labels(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    *,
    ladder: bool = False,
    sheet_no: int = 1,
    captions: bool = True,
    peek: bool = False,
) -> list[CoveredLabel] | None:
    """Tags and wire numbers that a foreign conductor or symbol body still covers.

    The collision pass moves what it can. What is left here had no clear seat
    and is a drawing problem for a person to fix (move a device, open a gap).
    """

    if sheet.kind == "network":
        return _network_covered_labels(project, catalog, sheet)
    resolved = resolve_labels(project, catalog, sheet, ladder=ladder, sheet_no=sheet_no, captions=captions, peek=peek)
    if resolved is None:
        return None
    named = [*sheet_symbol_bodies(sheet, catalog), *_link_bodies(sheet, catalog)]
    body_of = {name.split(":", 1)[1]: box for name, box in named}
    by_id = {wire.id: wire for wire in sheet.wires}
    specs = bundle_spec_plan(sheet, resolved.routes, ladder=ladder)
    out: list[CoveredLabel] = []

    leads = _lead_routes(sheet, catalog)

    def crossers(box, *, skip_wire: str = "", skip_bodies: tuple = ()) -> list[str]:
        hits: list[str] = []
        for wid, pts in {**resolved.routes, **leads}.items():
            if wid == skip_wire:
                continue
            if any(_segment_crosses_box(a, b, box) for a, b in zip(pts, pts[1:])):
                hits.append(f"wire {wid}")
        for cid, body in body_of.items():
            if cid in skip_bodies:
                continue
            if boxes_overlap(
                (box[0] + 0.15, box[1] + 0.15, box[2] - 0.15, box[3] - 0.15), body
            ) and not _contains(body, box):
                hits.append(f"symbol {cid}")
        return hits

    for cid, (x, y, align, size) in resolved.tags.items():
        box = text_box(x, y, cid, size, align)
        if box is None:
            continue
        hits = crossers(box, skip_bodies=(cid,))
        if hits:
            out.append(CoveredLabel("tag", cid, cid, x, y, tuple(hits)))
    for wid, (x, y, align) in resolved.marks.items():
        wire = by_id.get(wid)
        if wire is None:
            continue
        text = wire.drawn_mark(ladder=ladder)
        if not text:
            continue
        box = mark_box(x, y, text, align=align, spec=specs.get(wid, ""))
        ends = []
        from panelcad.render.sheet import parse_pin_ref

        for end in (wire.frm, wire.to):
            try:
                ref = parse_pin_ref(end)[0]
            except ValueError:
                continue
            if ref in body_of and not any(name == f"link:{ref}" for name, _box in named):
                ends.append(ref)
        hits = crossers(box, skip_wire=wid, skip_bodies=tuple(ends))
        if hits:
            out.append(CoveredLabel("mark", wid, text, x, y, tuple(hits)))
    return out


def _contains(outer, inner) -> bool:
    """Text wholly inside a body is the body's own legend, not covered by it."""

    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]
