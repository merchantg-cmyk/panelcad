"""Review flags for one converted chunk. Deterministic. Never raises into the conversion."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def suggest_cleanup(issues: list[dict[str, Any]]) -> str:
    """Plain notes for a flagged chunk. No network and no API key."""

    if not issues:
        return ""
    lines: list[str] = []
    for issue in issues:
        detail = str(issue.get("detail") or "").strip()
        if detail:
            lines.append(detail)
    if not lines:
        return ""
    lines.append("Accept this part, run it again, or put it back.")
    return "\n".join(lines)


def _issue(flag: str, detail: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"flag": flag, "detail": detail}
    row.update(extra)
    return row


def sheet_flags(session: Any, sheet_id: str) -> list[dict[str, Any]]:
    """Overflow, crossings, text overlap, component/rail collision, and collinear wire overlap."""

    try:
        sheet = session.sheet(sheet_id)
    except KeyError:
        return []
    found: list[dict[str, Any]] = []
    found.extend(_overflow(session, sheet))
    found.extend(_component_and_rail_collisions(session, sheet))
    found.extend(_wire_overlaps(session, sheet))
    found.extend(_wire_through_symbol(session, sheet))
    found.extend(_crossings(session, sheet))
    found.extend(_text_and_mirrors(session, sheet))
    found.extend(_wire_label_order(session, sheet))
    return found


def _overflow(session: Any, sheet: Any) -> list[dict[str, Any]]:
    from panelcad.core.ink import schematic_ink_rect
    from panelcad.render.titleblock import title_block_rect, working_rect
    from panelcad.render.wiring import component_obstacle, route_sheet_wires

    wx, wy, ww, wh = working_rect(sheet)
    tx, ty, tw, _th = title_block_rect(sheet)
    frame = (wx - 1.0, wy - 1.0, wx + ww + 1.0, wy + wh + 1.0)
    rows: list[dict[str, Any]] = []
    for comp in sheet.components:
        if str(comp.properties.get("role") or "") in {"to", "from"}:
            continue
        try:
            box = component_obstacle(sheet, session.catalog, comp, pad=0.0)
        except Exception:
            continue
        if box[0] < frame[0] or box[1] < frame[1] or box[2] > frame[2] or box[3] > frame[3]:
            rows.append(
                _issue(
                    "layout_overflow",
                    f"{comp.id} sits outside the sheet frame",
                    ref=comp.id,
                    sheet=sheet.id,
                )
            )
        try:
            dev = session.catalog.get(comp.library_id)
            ink = schematic_ink_rect(dev, comp.x, comp.y, comp.id, component=comp)
            if ink[3] > ty + 0.2 and ink[2] > tx + 0.2 and ink[0] < tx + tw - 0.2:
                rows.append(
                    _issue(
                        "title_block_overlap",
                        f"{comp.id} overlaps the title block",
                        ref=comp.id,
                        sheet=sheet.id,
                    )
                )
        except Exception:
            continue
    try:
        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
        for wire in sheet.wires:
            pts = routes.get(wire.id) or []
            if any(
                max(a.y, b.y) > ty + 0.2 and max(a.x, b.x) > tx + 0.2 and min(a.x, b.x) < tx + tw - 0.2
                for a, b in zip(pts, pts[1:])
            ):
                rows.append(
                    _issue(
                        "title_block_overlap",
                        f"{wire.id} enters the title block",
                        ref=wire.id,
                        sheet=sheet.id,
                    )
                )
    except Exception:
        pass
    return rows


def _wire_net_ids(sheet: Any) -> dict[str, str]:
    """Map each wire id on ``sheet`` to its connected electrical net id."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for w in sheet.wires:
        a, b = str(w.frm or ""), str(w.to or "")
        if a and b:
            union(a, b)
        key = str(w.net or w.number or "").strip()
        if key and a:
            union(f"net:{key}", a)

    return {w.id: find(str(w.frm or w.to or w.id)) for w in sheet.wires}


def _crossings(session: Any, sheet: Any) -> list[dict[str, Any]]:
    from math import hypot

    from panelcad.render.wiring import route_sheet_wires

    try:
        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    except Exception:
        return []
    net_ids = _wire_net_ids(sheet)
    segs: list[tuple[Any, str, Any, Any]] = []
    for wire in sheet.wires:
        pts = routes.get(wire.id) or []
        net_id = net_ids.get(wire.id, wire.id)
        for a, b in zip(pts, pts[1:]):
            if hypot(b.x - a.x, b.y - a.y) < 0.4:
                continue
            segs.append((wire, net_id, a, b))
    seen_points: set[tuple[float, float, frozenset[str]]] = set()
    for index, (wa, na, a1, a2) in enumerate(segs):
        for wb, nb, b1, b2 in segs[index + 1 :]:
            if wa.id == wb.id or na == nb:
                continue
            pt = _cross_point(a1, a2, b1, b2)
            if pt is not None:
                seen_points.add((round(pt[0], 1), round(pt[1], 1), frozenset((na, nb))))
    count = len(seen_points)
    limit = _crossing_limit(sheet)
    if count > limit:
        return [
            _issue(
                "crossings",
                f"{count} wire crossings (limit {limit})",
                sheet=sheet.id,
            )
        ]
    return []


def _crossing_limit(sheet: Any) -> int:
    roles = {str(comp.properties.get("role") or "") for comp in sheet.components}
    if "star" in roles and "delta" in roles:
        return 4
    if str(sheet.drawing_style or "") in {"ladder", "iec"} or str(sheet.kind or "") == "io":
        return 12
    return 8


def _cross_point(a1: Any, a2: Any, b1: Any, b2: Any) -> tuple[float, float] | None:
    denom = (a2.x - a1.x) * (b2.y - b1.y) - (a2.y - a1.y) * (b2.x - b1.x)
    if abs(denom) < 1e-6:
        return None
    t = ((b1.x - a1.x) * (b2.y - b1.y) - (b1.y - a1.y) * (b2.x - b1.x)) / denom
    u = ((b1.x - a1.x) * (a2.y - a1.y) - (b1.y - a1.y) * (a2.x - a1.x)) / denom
    if 0.04 < t < 0.96 and 0.04 < u < 0.96:
        return (a1.x + t * (a2.x - a1.x), a1.y + t * (a2.y - a1.y))
    return None


def _cross(a1: Any, a2: Any, b1: Any, b2: Any) -> bool:
    return _cross_point(a1, a2, b1, b2) is not None


def _text_and_mirrors(session: Any, sheet: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        from panelcad.core.ladder import is_iec_column_sheet, is_ladder_sheet
        from panelcad.render.titleblock import title_block_rect, working_rect
        from panelcad.render.wire_labels import boxes_overlap
        from panelcad.render.wiring import route_sheet_wires
        from panelcad.render.xref import annotation_box, place_xref_labels

        ladder = is_ladder_sheet(sheet) or is_iec_column_sheet(sheet)
        placed = place_xref_labels(session.project, session.catalog, sheet, ladder=ladder)
        wx, wy, ww, wh = working_rect(sheet)
        frame = (wx, wy, wx + ww, wy + wh)
        tx, ty, tw, th = title_block_rect(sheet)
        title = (tx, ty, tx + tw, ty + th)
        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
        wire_boxes: list[tuple[float, float, float, float]] = []
        for pts in routes.values():
            for a, b in zip(pts, pts[1:]):
                wire_boxes.append((min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)))
        mirrors: list[tuple[str, tuple[float, float, float, float]]] = []
        for ann, x, y, align in placed:
            if ann.kind != "mirror":
                continue
            box = annotation_box(ann, x, y, align)
            outside = box[0] < frame[0] - 0.2 or box[1] < frame[1] - 0.2 or box[2] > frame[2] + 0.2 or box[3] > frame[3] + 0.2
            stacked = any(boxes_overlap(box, other, pad=0.2) for _owner, other in mirrors)
            on_title = boxes_overlap(box, title, pad=0.2)
            on_wire = any(boxes_overlap(box, wire_box, pad=0.15) for wire_box in wire_boxes)
            if outside or stacked or on_title or on_wire:
                rows.append(
                    _issue(
                        "text_overlap",
                        f"contact mirror for {ann.owner} overlaps the frame, a wire, or another mirror",
                        ref=ann.owner,
                        sheet=sheet.id,
                    )
                )
            mirrors.append((ann.owner, box))
    except Exception:
        return rows
    return rows


def _component_and_rail_collisions(session: Any, sheet: Any) -> list[dict[str, Any]]:
    from panelcad.convert.layout_convert import is_power_sheet
    from panelcad.core.ladder import RAIL_INSET, is_ladder_sheet
    from panelcad.render.titleblock import working_rect
    from panelcad.render.wire_labels import boxes_overlap
    from panelcad.render.wiring import component_obstacle

    rows: list[dict[str, Any]] = []
    if str(getattr(sheet, "kind", "") or "") not in {"schematic", "io"}:
        return rows
    boxes: list[tuple[Any, tuple[float, float, float, float]]] = []
    for comp in sheet.components:
        if str(comp.properties.get("role") or "") in {"to", "from"}:
            continue
        if "offpage" in str(comp.library_id or "").lower():
            continue
        try:
            box = component_obstacle(sheet, session.catalog, comp, pad=0.0)
            boxes.append((comp, box))
        except Exception:
            continue

    for idx, (ca, ba) in enumerate(boxes):
        for cb, bb in boxes[idx + 1 :]:
            if boxes_overlap(ba, bb, pad=-0.5):
                rows.append(
                    _issue(
                        "component_overlap",
                        f"{ca.id} overlaps {cb.id}",
                        ref=ca.id,
                        target=cb.id,
                        sheet=sheet.id,
                    )
                )

    raw_style = str(getattr(sheet, "drawing_style", "") or "").strip().lower()
    if is_ladder_sheet(sheet, session.project) or (
        is_power_sheet(sheet) and raw_style == "ladder"
    ):
        wx, _wy, ww, _wh = working_rect(sheet)
        left_x = wx + RAIL_INSET
        right_x = wx + ww - RAIL_INSET
        for comp, box in boxes:
            if (box[0] < left_x - 0.5 and box[2] > left_x + 0.5) or (
                box[0] < right_x - 0.5 and box[2] > right_x + 0.5
            ):
                rows.append(
                    _issue(
                        "rail_collision",
                        f"{comp.id} collides with the vertical ladder rail",
                        ref=comp.id,
                        sheet=sheet.id,
                    )
                )
        if is_power_sheet(sheet) and not any(
            row.get("flag") == "rail_collision" for row in rows
        ):
            first_ref = boxes[0][0].id if boxes else sheet.id
            rows.append(
                _issue(
                    "rail_collision",
                    f"3-phase power sheet {sheet.id} has vertical control ladder rails",
                    ref=first_ref,
                    sheet=sheet.id,
                )
            )
    if is_power_sheet(sheet):
        rows.extend(_power_sheet_rail_issues(session, sheet, boxes))
    return rows


def _power_sheet_rail_issues(
    session: Any,
    sheet: Any,
    boxes: list[tuple[Any, tuple[float, float, float, float]]],
) -> list[dict[str, Any]]:
    import xml.etree.ElementTree as ET
    from panelcad.core.ladder import rail_geometry
    from panelcad.render.svg import sheet_to_svg
    from panelcad.render.titleblock import working_rect

    style = str(getattr(sheet, "drawing_style", "") or "").strip().lower()
    hot = str(getattr(sheet, "rail_hot", "") or "").strip().lower()
    ret = str(getattr(sheet, "rail_return", "") or "").strip().lower()
    model_has_rails = (
        style in {"ladder", "iec"}
        or hot not in {"", "none"}
        or ret not in {"", "none"}
        or rail_geometry(sheet, getattr(session, "project", None)) is not None
    )
    rendered_has_rails = False
    try:
        wx, wy, ww, wh = working_rect(sheet)
        svg = sheet_to_svg(sheet, session.catalog, project=session.project)
        root_el = ET.fromstring(svg)
        for el in root_el.iter():
            if not el.tag.endswith("line"):
                continue
            x1 = float(el.attrib.get("x1", "0"))
            y1 = float(el.attrib.get("y1", "0"))
            x2 = float(el.attrib.get("x2", "0"))
            y2 = float(el.attrib.get("y2", "0"))
            if (
                abs(y1 - y2) < 0.5
                and abs(x2 - x1) >= 0.7 * ww
                and wy + 2.0 <= y1 <= wy + wh - 2.0
            ):
                rendered_has_rails = True
                break
            if (
                abs(x1 - x2) < 0.5
                and abs(y2 - y1) >= 0.7 * wh
                and wx + 2.0 <= x1 <= wx + ww - 2.0
            ):
                rendered_has_rails = True
                break
    except Exception:
        pass

    issues: list[dict[str, Any]] = []
    if model_has_rails or rendered_has_rails:
        first_ref = boxes[0][0].id if boxes else sheet.id
        issues.append(
            _issue(
                "power_sheet_has_ladder_rails",
                f"3-phase power sheet {sheet.id} has single-phase L1/L2 or control ladder rails",
                ref=first_ref,
                sheet=sheet.id,
            )
        )
    try:
        from panelcad.render.phase_ink import line_side_callouts, line_side_runs

        runs = line_side_runs(session.project, sheet, session.catalog)
        if runs:
            callouts = line_side_callouts(session.project, sheet, session.catalog)
            callout_phases = {c.text for c in callouts}
            if not ({"L1", "L2", "L3"} <= callout_phases):
                first_ref = runs[0].ref.split(".")[0] if runs[0].ref else (boxes[0][0].id if boxes else sheet.id)
                issues.append(
                    _issue(
                        "missing_three_phase_supply_callouts",
                        f"3-phase power sheet {sheet.id} has unwired line-side stubs without L1/L2/L3 supply callouts",
                        ref=first_ref,
                        sheet=sheet.id,
                    )
                )
    except Exception:
        pass
    return issues


def _wire_overlaps(session: Any, sheet: Any) -> list[dict[str, Any]]:
    from panelcad.render.wiring import route_sheet_wires

    rows: list[dict[str, Any]] = []
    if str(getattr(sheet, "kind", "") or "") not in {"schematic", "io"}:
        return rows
    try:
        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    except Exception:
        return rows

    net_ids = _wire_net_ids(sheet)
    segs: list[tuple[Any, str, Any, Any]] = []
    for w in sheet.wires:
        pts = routes.get(w.id) or []
        net_id = net_ids.get(w.id, w.id)
        for p1, p2 in zip(pts, pts[1:]):
            segs.append((w, net_id, p1, p2))

    seen_pairs: set[tuple[str, str]] = set()
    for idx, (wa, na, a1, a2) in enumerate(segs):
        for wb, nb, b1, b2 in segs[idx + 1 :]:
            if wa.id == wb.id or na == nb:
                continue
            pair = (min(wa.id, wb.id), max(wa.id, wb.id))
            if pair in seen_pairs:
                continue
            if abs(a1.y - a2.y) < 0.2 and abs(b1.y - b2.y) < 0.2 and abs(a1.y - b1.y) < 0.5:
                ov = min(max(a1.x, a2.x), max(b1.x, b2.x)) - max(min(a1.x, a2.x), min(b1.x, b2.x))
                if ov > 2.0:
                    seen_pairs.add(pair)
                    rows.append(
                        _issue(
                            "wire_overlap",
                            f"{wa.id} and {wb.id} share a collinear horizontal segment ({ov:.1f} mm)",
                            ref=wa.id,
                            target=wb.id,
                            sheet=sheet.id,
                        )
                    )
            elif abs(a1.x - a2.x) < 0.2 and abs(b1.x - b2.x) < 0.2 and abs(a1.x - b1.x) < 0.5:
                ov = min(max(a1.y, a2.y), max(b1.y, b2.y)) - max(min(a1.y, a2.y), min(b1.y, b2.y))
                if ov > 2.0:
                    seen_pairs.add(pair)
                    rows.append(
                        _issue(
                            "wire_overlap",
                            f"{wa.id} and {wb.id} share a collinear vertical segment ({ov:.1f} mm)",
                            ref=wa.id,
                            target=wb.id,
                            sheet=sheet.id,
                        )
                    )
    return rows


def _wire_through_symbol(session: Any, sheet: Any) -> list[dict[str, Any]]:
    """Flag routed wires whose segments cut through a symbol body (including backward own-pin exits)."""
    from panelcad.core.route import _clean_ortho_points
    from panelcad.render.wiring import component_obstacle, route_sheet_wires

    rows: list[dict[str, Any]] = []
    if str(getattr(sheet, "kind", "") or "") not in {"schematic", "io"}:
        return rows
    try:
        routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    except Exception:
        log.debug("wire_through_symbol routing failed for sheet %s", sheet.id, exc_info=True)
        return rows

    boxes: dict[str, tuple[float, float, float, float]] = {}
    for comp in sheet.components:
        if "offpage" in str(comp.library_id or "").lower():
            continue
        try:
            boxes[comp.id] = component_obstacle(sheet, session.catalog, comp, pad=0.0)
        except Exception:
            log.debug(
                "wire_through_symbol obstacle lookup failed for %s on sheet %s",
                comp.id,
                sheet.id,
                exc_info=True,
            )
            continue

    seen: set[tuple[str, str]] = set()
    for wire in sheet.wires:
        pts = routes.get(wire.id) or []
        if len(pts) < 2:
            continue
        clean = _clean_ortho_points(pts)
        n_segs = len(clean) - 1
        ends = {str(wire.frm).split(".", 1)[0], str(wire.to).split(".", 1)[0]}
        for seg_idx, (a, b) in enumerate(zip(clean, clean[1:])):
            sx0, sx1 = sorted((float(a.x), float(b.x)))
            sy0, sy1 = sorted((float(a.y), float(b.y)))
            for cid, (x0, y0, x1, y1) in boxes.items():
                if (wire.id, cid) in seen:
                    continue
                if cid in ends:
                    ix0, iy0, ix1, iy1 = x0 + 1.5, y0 + 1.5, x1 - 1.5, y1 - 1.5
                    if ix0 >= ix1 or iy0 >= iy1:
                        continue
                    if sx0 < ix1 and sx1 > ix0 and sy0 < iy1 and sy1 > iy0:
                        inside = max(
                            min(sx1, ix1) - max(sx0, ix0),
                            min(sy1, iy1) - max(sy0, iy0),
                        )
                        if (0 < seg_idx < n_segs - 1) or inside > 2.0:
                            seen.add((wire.id, cid))
                            rows.append(
                                _issue(
                                    "wire_through_symbol",
                                    f"{wire.id} cuts through {cid}",
                                    ref=wire.id,
                                    target=cid,
                                    sheet=sheet.id,
                                )
                            )
                elif sx0 < x1 - 1.0 and sx1 > x0 + 1.0 and sy0 < y1 - 1.0 and sy1 > y0 + 1.0:
                    seen.add((wire.id, cid))
                    rows.append(
                        _issue(
                            "wire_through_symbol",
                            f"{wire.id} cuts through {cid}",
                            ref=wire.id,
                            target=cid,
                            sheet=sheet.id,
                        )
                    )
    return rows


def _wire_label_order(session: Any, sheet: Any) -> list[dict[str, Any]]:
    """Flag parallel vertical conductors whose resolved wire labels swap left-to-right order.

    When stacked 3-phase symbols leave too narrow a vertical gap, label avoidance can
    eject a middle-phase mark (L2/T2/V1) past the outer conductor (L3/T3/W1), printing
    'L1 | L3 | L2' or 'U1 | W1 | V1'.
    """
    from panelcad.core.ladder import is_iec_column_sheet, is_ladder_sheet
    from panelcad.render.label_avoid import resolve_labels
    from panelcad.render.wire_labels import mark_box

    rows: list[dict[str, Any]] = []
    if str(getattr(sheet, "kind", "") or "") not in {"schematic", "io"}:
        return rows
    ladder = is_ladder_sheet(sheet, session.project) or is_iec_column_sheet(sheet)
    try:
        resolved = resolve_labels(session.project, session.catalog, sheet, ladder=ladder)
    except (KeyError, ValueError, TypeError):
        return rows

    specs = resolved.specs or {}
    # Collect pure vertical wires with their resolved label centers.
    v_items: list[tuple[str, str, float, float, float, float, float]] = []
    for wire in sheet.wires:
        pts = resolved.routes.get(wire.id) or []
        mark = resolved.marks.get(wire.id)
        if len(pts) < 2 or mark is None:
            continue
        xs = [float(p.x) for p in pts]
        ys = [float(p.y) for p in pts]
        if max(xs) - min(xs) > 0.25:
            continue
        y_lo, y_hi = min(ys), max(ys)
        if y_hi - y_lo < 0.8:
            continue
        text = str(wire.drawn_mark(ladder=ladder) or "").strip()
        if not text:
            continue
        mx, my, align = mark
        box = mark_box(float(mx), float(my), text, align=str(align), spec=str(specs.get(wire.id) or ""))
        label_cx = (box[0] + box[2]) * 0.5
        label_cy = (box[1] + box[3]) * 0.5
        v_items.append((wire.id, text, (min(xs) + max(xs)) * 0.5, y_lo, y_hi, label_cx, label_cy))

    v_items.sort(key=lambda item: item[2])
    seen: set[tuple[str, str]] = set()
    for i, (id_a, txt_a, x_a, lo_a, hi_a, cx_a, cy_a) in enumerate(v_items):
        for id_b, txt_b, x_b, lo_b, hi_b, cx_b, cy_b in v_items[i + 1 :]:
            dx = x_b - x_a
            if dx < 3.0 or dx > 25.0:
                continue
            if min(hi_a, hi_b) - max(lo_a, lo_b) < 0.8:
                continue
            if abs(cy_a - cy_b) > 4.0:
                continue
            if cx_a > cx_b + 0.5:
                pair = (id_a, id_b)
                if pair in seen:
                    continue
                seen.add(pair)
                rows.append(
                    _issue(
                        "wire_label_order",
                        f"wire labels '{txt_a}' ({id_a}) and '{txt_b}' ({id_b}) are swapped left-to-right",
                        ref=id_a,
                        target=id_b,
                        sheet=sheet.id,
                    )
                )
    return rows

