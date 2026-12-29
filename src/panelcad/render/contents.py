"""Shared schematic / panel body drawing used by SVG, PDF, DXF, and print."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from panelcad.core.layout import is_generated_io_sheet, is_io_sheet, is_layout_sheet, is_network_sheet
from panelcad.core.models import Sheet
from panelcad.library.catalog import Catalog
from panelcad.render.io_ladder import draw_io_sheet
from panelcad.render.layout import draw_panel_sheet
from panelcad.render.network import draw_network_sheet
from panelcad.render.painter import Painter, draw_device
from panelcad.render.sheet import pin_world
from panelcad.render.unused_poles import (
    has_unused_poles_ok,
    is_suppressed_unused_power_pin,
)


def resolve_sheet_numbering(
    sheet: Sheet,
    project: Any,
    sheet_index: int | None,
    sheet_count: int | None,
) -> tuple[int, int]:
    """Resolve 0-based sheet index and total sheet count from ``project`` when omitted."""

    idx = sheet_index
    count = sheet_count
    sheets = list(getattr(project, "sheets", None) or []) if project is not None else []
    if sheets:
        if idx is None:
            for i, candidate in enumerate(sheets):
                if candidate is sheet:
                    idx = i
                    break
            if idx is None:
                for i, candidate in enumerate(sheets):
                    if candidate.id == sheet.id:
                        idx = i
                        break
        if count is None:
            count = len(sheets)
    return (0 if idx is None else int(idx), 1 if count is None else int(count))


def draw_sheet_body(
    painter: Painter,
    sheet: Sheet,
    catalog: Catalog,
    *,
    base_dir: Path | None = None,
    coil_style: str = "circle",
    drawing_style: str = "",
    project=None,
    sheet_no: int = 1,
) -> None:
    from panelcad.core.layout import is_wire_by_wire_sheet

    if is_wire_by_wire_sheet(sheet):
        from panelcad.render.panel_wiring_render import draw_wire_by_wire_sheet

        draw_wire_by_wire_sheet(painter, sheet, catalog, project)
        return
    if is_layout_sheet(sheet):
        draw_panel_sheet(painter, sheet, catalog, base_dir=base_dir, project=project)
        return
    if is_network_sheet(sheet):
        draw_network_sheet(painter, sheet, catalog, project=project)
        return
    # A generated I/O sheet is a ladder diagram (kind io, style ladder). The
    # older card painter is only for a hand-drawn I/O page.
    generated_io = is_generated_io_sheet(sheet)
    if is_io_sheet(sheet) and not generated_io:
        draw_io_sheet(
            painter,
            sheet,
            catalog,
            coil_style=coil_style,
            project=project,
            sheet_no=sheet_no,
        )
        return
    if sheet.kind == "terminal":
        from panelcad.render.terminal_strip import draw_terminal_sheet

        draw_terminal_sheet(painter, sheet, project, catalog)
        return
    if (
        sheet.kind == "schematic"
        and not sheet.components
        and not sheet.wires
        and project is not None
        and len(project.sheets) > 1
        and str(sheet.title or "").strip().lower() in {"cover", "cover sheet", "title sheet"}
    ):
        _draw_cover_sheet(painter, sheet, project)
        return
    from panelcad.core.pins import pin_already_drawn, pin_caption, shadowed_terminal_texts
    from panelcad.render.sheet import pin_side_world
    from panelcad.render.titleblock import INK

    from panelcad.core.ladder import is_three_phase_power_sheet

    ladder = drawing_style == "ladder" and (sheet.kind == "schematic" or generated_io)
    column = drawing_style == "iec" and sheet.kind == "schematic"
    elementary = ladder or column
    iec_numbers = column or str(getattr(sheet, "standard", "") or "") == "IEC"
    power_numbers = (not elementary) and is_three_phase_power_sheet(sheet)
    from panelcad.core.ink import stacked_power_tuck

    tag_at: dict = {}
    resolved = None
    if sheet.kind == "schematic" and project is not None:
        from panelcad.render.label_avoid import resolve_labels

        try:
            resolved = resolve_labels(
                project, catalog, sheet, ladder=elementary, sheet_no=sheet_no
            )
        except (KeyError, ValueError, IndexError):
            resolved = None
    if resolved is not None:
        tag_at = resolved.tags
    elif sheet.kind == "schematic":
        from panelcad.render.sheet_labels import place_device_tags

        tag_at = place_device_tags(
            sheet, catalog, ladder=elementary, project=project, sheet_no=sheet_no
        )
    from panelcad.render.sheet_labels import power_tuck_pins

    side_runs = None
    if project is not None:
        from panelcad.render.phase_ink import line_side_runs

        side_runs = line_side_runs(project, sheet, catalog)
    power_pins = (
        power_tuck_pins(sheet, catalog, project=project, side_runs=side_runs)
        if not elementary
        else []
    )

    from panelcad.core.panels import schematic_location_caption, schematic_tag_text

    note_comps = []
    other_comps = []
    for comp in sheet.components:
        device = catalog.get(comp.library_id)
        if (device.category or "").lower().startswith("connection.notes"):
            note_comps.append((comp, device))
        else:
            other_comps.append((comp, device))

    # Pass 1: note background boxes behind all symbols, pins, and wires.
    for comp, device in note_comps:
        painter.set_layer("DEVICES")
        draw_device(painter, device, comp, sheet=sheet, note_pass="box")

    wired_ends = {wire.frm for wire in sheet.wires} | {wire.to for wire in sheet.wires}
    drawn_pin_dots: list[tuple[float, float]] = []
    # Pass 2: schematic symbols, pin dots, and pin captions.
    for comp, device in other_comps:
        painter.set_layer("DEVICES")
        tag_text = schematic_tag_text(project, sheet, comp) if project is not None else None
        location_text = schematic_location_caption(project, sheet, comp) if project is not None else ""
        draw_device(
            painter,
            device,
            comp,
            coil_style=coil_style,
            ref_align="middle" if elementary else "start",
            tag_at=tag_at.get(comp.id),
            tag_text=tag_text,
            location_text=location_text,
        )
        if comp.properties.get("ladder_card") or comp.properties.get("ladder_coil"):
            continue
        hidden_pins = {str(pin_id) for pin_id in (comp.properties.get("hidden_pins") or [])}
        unused_poles_ok = has_unused_poles_ok(comp)
        shadowed = shadowed_terminal_texts(device, comp)
        selector = "selector" in (device.category or "").lower()
        for pin in device.pins:
            if pin.id in hidden_pins:
                continue
            if is_suppressed_unused_power_pin(
                comp, pin, wired_ends, unused_poles_ok=unused_poles_ok
            ):
                continue
            cap = pin_caption(pin, comp)
            if not cap or pin_already_drawn(device, pin, cap, shadowed=shadowed):
                continue
            override = cap != pin.id
            show_id = (
                iec_numbers
                or power_numbers
                or (device.category or "").lower() == "switching.safety"
            ) and cap == pin.id
            if column and selector and cap in {"H", "A"}:
                continue
            if ladder and not override:
                continue
            if cap == pin.id and not show_id:
                continue
            wx, wy = pin_world(comp, pin)
            if not elementary:
                drawn_pin_dots.append((wx, wy))
            side = pin_side_world(comp, pin)
            painter.set_layer("TEXT")
            painter.set_stroke("#111111", 0.3)
            painter.set_fill("#111111")
            size = 3.2 if ladder else 1.9
            from panelcad.core.ink import pin_label_anchor

            tuck = (not elementary) and stacked_power_tuck(side, wx, wy, power_pins)
            tx, ty, align = pin_label_anchor(
                wx, wy, side, ladder=ladder, column=column, caption=cap, tuck=tuck
            )
            painter.text(tx, ty, cap, size, align=align)
            painter.set_fill(None)

    # Pass 3: note text without opaque background fill so text remains readable.
    for comp, device in note_comps:
        draw_device(painter, device, comp, sheet=sheet, note_pass="text")
    painter.set_layer("WIRES")
    painter.set_fill(None)
    from panelcad.core.phase_color import wire_phase_pens
    from panelcad.render.painter import draw_wire_caption
    from panelcad.render.wire_labels import SheetKnockoutContext, bundle_spec_plan, place_wire_marks
    from panelcad.render.wiring import route_sheet_wires

    routes = resolved.routes if resolved is not None else route_sheet_wires(sheet, catalog, project=project)
    if generated_io:
        from panelcad.render.hops import label_routes, rendered_wire_paths

        paths = rendered_wire_paths(sheet, catalog, routes, project=project)
        mark_routes = label_routes(routes, paths)
    else:
        paths = None
        mark_routes = routes
    marks = (
        resolved.marks
        if resolved is not None
        else place_wire_marks(sheet, catalog, mark_routes, ladder=elementary, project=project)
    )
    specs = (
        resolved.specs
        if (resolved is not None and not generated_io and resolved.specs is not None)
        else bundle_spec_plan(sheet, mark_routes, ladder=elementary)
    )
    default_stroke = INK if elementary else "#0b4ea2"
    default_width = 0.55 if elementary else 0.45
    pens = wire_phase_pens(project, sheet, catalog) if project is not None else {}
    if project is not None:
        from panelcad.render.phase_ink import line_side_callouts, pole_runs

        # Paper under the phase color hides the black symbol ink: the supply
        # lead, and each pole's own blade, heater, and load lead. The trip bar
        # is not in this list.
        runs = [*side_runs, *pole_runs(project, sheet, catalog)]
        # All paper first. A run's paper laid after its neighbour's colour cut a
        # white seam into every joint of a heater drawn as arcs.
        # Draw on DEVICES so symbol-internal pole overlays never pollute the DXF WIRES layer.
        undercoat = painter.paper_color()
        if undercoat:
            painter.set_layer("DEVICES")
            for run in runs:
                painter.set_stroke(undercoat, 0.75)
                painter.polyline(run.points)
        for run in runs:
            painter.set_layer("DEVICES")
            if run.pen.outline:
                painter.set_stroke(run.pen.outline, run.pen.outline_width)
                painter.polyline(run.points)
            painter.set_stroke(run.pen.stroke, run.pen.width)
            painter.polyline(run.points)
        for callout in line_side_callouts(project, sheet, catalog, runs=side_runs):
            painter.set_layer("WIRES")
            if callout.cap is not None:
                if callout.pen.outline:
                    painter.set_stroke(callout.pen.outline, callout.pen.outline_width)
                    painter.polyline(list(callout.cap))
                painter.set_stroke(callout.pen.stroke, callout.pen.width)
                painter.polyline(list(callout.cap))
            c_color = callout.pen.stroke if not callout.pen.outline else INK
            painter.set_stroke(c_color, 0.3)
            painter.set_fill(c_color)
            painter.text(
                callout.x,
                callout.y,
                callout.text,
                size=callout.size,
                align=callout.align,
            )
            painter.set_fill(None)
    if generated_io:
        io_strokes = {
            wid: [[(p.x, p.y) for p in seg] for seg in segs]
            for wid, segs in (paths or {}).items()
        }
        knockout_ctx = SheetKnockoutContext(
            sheet,
            catalog,
            routes,
            project=project,
            ladder=elementary,
            marks=marks,
            specs=specs,
            tags=tag_at,
            extra_strokes=io_strokes,
        )
        for wire in sheet.wires:
            subs = (paths or {}).get(wire.id) or []
            painter.set_layer("WIRES")
            pen = pens.get(wire.id)
            for pts in subs:
                drawn = [(p.x, p.y) for p in pts]
                if pen is not None and pen.outline:
                    painter.set_stroke(pen.outline, pen.outline_width)
                    painter.polyline(drawn)
                painter.set_stroke(
                    pen.stroke if pen is not None else default_stroke,
                    pen.width if pen is not None else default_width,
                )
                _stroke_wire(painter, drawn, inferred=getattr(wire, "inferred", False))
            host = routes.get(wire.id) or (subs[0] if subs else [])
            draw_wire_caption(
                painter,
                wire,
                host,
                ladder=elementary,
                at=marks.get(wire.id),
                spec=specs.get(wire.id, ""),
                knockout_ctx=knockout_ctx,
            )
    else:
        from panelcad.render.crossings import hop_routes

        hopped = hop_routes(routes)
        from panelcad.render.overlap import ink_polylines

        # A swap that ends on another phase's drop does not repaint that drop.
        visible = ink_polylines(hopped)
        knockout_ctx = SheetKnockoutContext(
            sheet,
            catalog,
            routes,
            project=project,
            ladder=elementary,
            marks=marks,
            specs=specs,
            tags=tag_at,
            extra_strokes=visible,
        )
        for wire in sheet.wires:
            pts = routes.get(wire.id) or []
            strokes = visible.get(wire.id) or []
            # Captions switch to WIRE_NUMBERS. Put the conductor back on WIRES
            # so each phase stays a wire entity with its own color.
            painter.set_layer("WIRES")
            pen = pens.get(wire.id)
            for drawn in strokes:
                if pen is not None and pen.outline:
                    painter.set_stroke(pen.outline, pen.outline_width)
                    painter.polyline(drawn)
                painter.set_stroke(
                    pen.stroke if pen is not None else default_stroke,
                    pen.width if pen is not None else default_width,
                )
                _stroke_wire(painter, drawn, inferred=getattr(wire, "inferred", False))
            draw_wire_caption(
                painter,
                wire,
                pts,
                ladder=elementary,
                at=marks.get(wire.id),
                spec=specs.get(wire.id, ""),
                knockout_ctx=knockout_ctx,
            )
    if drawn_pin_dots:
        # Paint terminal dots after phase-run white undercoats and wire strokes
        # so the 0.75 mm undercoat never slices power pin dots into crescents.
        painter.set_layer("DEVICES")
        painter.set_stroke("#111111", 0.2)
        painter.set_fill("#111111")
        for wx, wy in drawn_pin_dots:
            painter.circle(wx, wy, 0.7)
        painter.set_fill(None)
    from panelcad.core.net_rails import (
        RAIL_LABEL_SIZE,
        RAIL_STROKE_WIDTH,
        plan_net_rails,
    )

    net_rail_plan = None if (elementary or generated_io) else plan_net_rails(sheet, catalog, project)
    if net_rail_plan is not None and net_rail_plan.draw_rails:
        for trunk in (net_rail_plan.supply, net_rail_plan.ret):
            if trunk is None:
                continue
            painter.set_layer("WIRES")
            painter.set_stroke(trunk.color, RAIL_STROKE_WIDTH)
            painter.set_fill(None)
            painter.line(trunk.x, trunk.y_top, trunk.x, trunk.y_bot)
            painter.set_layer("TEXT")
            painter.set_stroke(trunk.color, 0.25)
            painter.set_fill(trunk.color)
            painter.text(trunk.x, trunk.y_top - 3.0, trunk.net_label, RAIL_LABEL_SIZE, align="middle")
            painter.set_fill(None)
    from panelcad.render.junctions import junction_points, sheet_wire_nets

    pin_pts: list[tuple[float, float, str]] = []
    for comp in sheet.components:
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        hidden_pins = {str(pin_id) for pin_id in (comp.properties.get("hidden_pins") or [])}
        for pin in device.pins:
            if pin.id in hidden_pins:
                continue
            px, py = pin_world(comp, pin)
            pin_pts.append((px, py, comp.id))
    painter.set_layer("WIRES")
    painter.set_stroke("#111111", 0.2)
    painter.set_fill("#111111")
    dots = list(junction_points(routes, pin_pts, wire_nets=sheet_wire_nets(sheet)))
    for jx, jy in dots:
        painter.circle(jx, jy, 0.8)
    from panelcad.core.ladder import rail_landing_points

    for jx, jy in rail_landing_points(sheet, routes, project):
        if any(abs(jx - x) <= 0.45 and abs(jy - y) <= 0.45 for x, y in dots):
            continue
        dots.append((jx, jy))
        painter.circle(jx, jy, 0.8)
    if net_rail_plan is not None and net_rail_plan.draw_rails:
        for trunk in (net_rail_plan.supply, net_rail_plan.ret):
            if trunk is None:
                continue
            for jx, jy in trunk.landings:
                # Only interior T-junctions get a dot; top/bottom rail corners stay clean bends.
                if not (trunk.y_top + 0.45 < jy < trunk.y_bot - 0.45):
                    continue
                if any(abs(jx - x) <= 0.45 and abs(jy - y) <= 0.45 for x, y in dots):
                    continue
                dots.append((jx, jy))
                painter.circle(jx, jy, 0.8)
    painter.set_fill(None)
    if resolved is not None:
        from panelcad.render.xref import draw_annotation

        painter.set_layer("XREF")
        painter.set_stroke("#111111", 0.25)
        painter.set_fill(None)
        for ann, x, y, align in resolved.xrefs:
            draw_annotation(painter, ann, x, y, align)
    elif project is not None and sheet.kind in {"schematic", "io"}:
        from panelcad.render.xref import draw_cross_references

        draw_cross_references(painter, project, sheet, catalog, ladder=elementary)
    if project is not None and sheet.kind in {"schematic", "io"}:
        from panelcad.render.xref import draw_reference_marks

        draw_reference_marks(painter, project, sheet, catalog)


def _stroke_wire(painter: Painter, points: list[tuple[float, float]], *, inferred: bool) -> None:
    if not inferred or len(points) < 2:
        painter.polyline(points)
        return
    dash, gap = 3.2, 2.2
    for i in range(len(points) - 1):
        x0, y0 = points[i]
        x1, y1 = points[i + 1]
        dx, dy = x1 - x0, y1 - y0
        length = (dx * dx + dy * dy) ** 0.5
        if length <= 0:
            continue
        ux, uy = dx / length, dy / length
        walked = 0.0
        draw = True
        while walked < length:
            take = min(dash if draw else gap, length - walked)
            if draw:
                sx, sy = x0 + ux * walked, y0 + uy * walked
                ex, ey = x0 + ux * (walked + take), y0 + uy * (walked + take)
                painter.line(sx, sy, ex, ey)
            walked += take
            draw = not draw


def _cover_rev_rank(token: str) -> tuple[int, Any, Any] | None:
    """Comparable rank for common engineering revision labels (A<B<AA, 0<1<10, 1.0<1.2, R1<R2)."""

    import re

    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return (1, int(text), "")
    if text.isalpha() and len(text) <= 2:
        up = text.upper()
        return (2, len(up), up)
    if re.fullmatch(r"\d+(?:\.\d+)+", text):
        return (3, tuple(int(part) for part in text.split(".")), "")
    match = re.fullmatch(r"([A-Za-z]{1,3})[-_ ]?(\d+)", text)
    if match:
        return (4, match.group(1).upper(), int(match.group(2)))
    return None


def _cover_date_key(value: str) -> str:
    """Normalize ISO (YYYY-MM-DD) and US (M/D/YYYY, MM/DD/YYYY) dates to YYYY-MM-DD."""

    from datetime import date
    import re

    text = str(value or "").strip()
    if not text:
        return ""
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        year, month, day = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return ""
    slash = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if slash:
        month, day, year = int(slash.group(1)), int(slash.group(2)), int(slash.group(3))
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return ""
    return ""


def _latest_cover_revision(project) -> tuple[str, str]:
    """Return (rev, date) for the latest revision regardless of list order."""

    tb = project.title_block
    items = [
        item
        for item in (getattr(tb, "revisions", ()) or ())
        if str(getattr(item, "rev", "") or "").strip()
    ]
    store = getattr(project, "revision_control", None)
    issued = list(getattr(store, "issued", ()) or ()) if store is not None else []
    if not items:
        if issued:
            last = issued[-1]
            return str(getattr(last, "rev", "") or "").strip(), str(getattr(last, "date", "") or "").strip()
        return "", ""
    if len(items) == 1:
        only = items[0]
        return str(only.rev).strip(), str(only.date or "").strip()

    ranks = [_cover_rev_rank(str(item.rev)) for item in items]
    rank_kinds = {r[0] for r in ranks if r is not None}
    uniform_ranks = all(r is not None for r in ranks) and len(rank_kinds) == 1
    if uniform_ranks and 4 in rank_kinds:
        uniform_ranks = len({r[1] for r in ranks if r is not None}) == 1
    if uniform_ranks:
        best_idx = max(
            range(len(items)),
            key=lambda i: (ranks[i], _cover_date_key(str(items[i].date or "")), -i),
        )
        chosen = items[best_idx]
        return str(chosen.rev).strip(), str(chosen.date or "").strip()

    dates = [_cover_date_key(str(item.date or "")) for item in items]
    max_date = max(dates) if any(dates) else ""
    if issued:
        last_rev = str(getattr(issued[-1], "rev", "") or "").strip().lower()
        for idx, item in enumerate(items):
            if str(item.rev).strip().lower() == last_rev:
                if not max_date or not dates[idx] or dates[idx] >= max_date:
                    return str(item.rev).strip(), str(item.date or "").strip()
                break
    if max_date:
        best_idx = max(range(len(items)), key=lambda i: (dates[i], -i))
        chosen = items[best_idx]
        return str(chosen.rev).strip(), str(chosen.date or "").strip()
    chosen = items[0]
    return str(chosen.rev).strip(), str(chosen.date or "").strip()


def _estimate_cover_text_w(text: str, size_mm: float) -> float:
    return len(text) * max(size_mm, 1.0) * 0.60


def _wrap_cover_words(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip() if cur else word
        if len(trial) <= max_chars:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        while len(word) > max_chars:
            lines.append(word[:max_chars])
            word = word[max_chars:]
        cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def _fit_cover_title(title: str, max_width_mm: float) -> tuple[list[str], float]:
    """Auto-shrink and/or wrap a cover title so it never overflows ``max_width_mm``."""

    raw = " ".join(str(title or "Control Panel").split()) or "Control Panel"
    budget = max(40.0, float(max_width_mm))
    # Prefer a single crisp line when shrinking down to 5.2 mm keeps it readable.
    for size in (8.0, 7.2, 6.4, 5.8, 5.2):
        if _estimate_cover_text_w(raw, size) <= budget:
            return [raw], size
    # Longer titles (typically > 80 chars) wrap cleanly across 2–3 lines.
    for size in (6.0, 5.4, 4.8, 4.4, 4.0, 3.6):
        max_chars = max(12, int(budget / (size * 0.60)))
        lines = _wrap_cover_words(raw, max_chars)
        if len(lines) <= 2 and all(_estimate_cover_text_w(line, size) <= budget for line in lines):
            return lines, size
    for size in (4.8, 4.4, 4.0, 3.6, 3.2):
        max_chars = max(12, int(budget / (size * 0.60)))
        lines = _wrap_cover_words(raw, max_chars)
        if len(lines) <= 3 and all(_estimate_cover_text_w(line, size) <= budget for line in lines):
            return lines, size
    size = 3.0
    max_chars = max(12, int(budget / (size * 0.60)))
    wrapped = _wrap_cover_words(raw, max_chars)
    if len(wrapped) <= 4:
        return wrapped, size
    kept = list(wrapped[:4])
    ellipsis = "..."
    last = kept[-1].rstrip()
    avail = max(1, max_chars - len(ellipsis))
    if len(last) > avail:
        cut = last[:avail]
        if not last[avail].isspace() and " " in cut:
            sp = cut.rfind(" ")
            if sp >= max(1, avail // 2):
                cut = cut[:sp]
        last = cut.rstrip()
    last = last.rstrip(" .,;:-") or last
    kept[-1] = f"{last}{ellipsis}"
    while _estimate_cover_text_w(kept[-1], size) > budget and len(last) > 1:
        last = last[:-1].rstrip()
        kept[-1] = f"{last}{ellipsis}"
    return kept, size


def _fit_single_line(text: str, max_width_mm: float, start_size: float, min_size: float = 2.0) -> tuple[str, float]:
    raw = " ".join(str(text or "").split())
    if not raw:
        return "", start_size
    size = start_size
    while size > min_size + 1e-6 and _estimate_cover_text_w(raw, size) > max_width_mm:
        size = round(max(min_size, size - 0.2), 2)
    max_chars = max(6, int(max_width_mm / (size * 0.60)))
    if len(raw) > max_chars:
        raw = raw[: max(1, max_chars - 1)].rstrip() + "…"
    return raw, size


def _draw_cover_sheet(painter: Painter, sheet: Sheet, project) -> None:
    """Render an engineering title/index layout on an empty project Cover sheet."""

    from panelcad.render.titleblock import CELL, HEADER, INK, RULE, working_rect

    wx, wy, ww, wh = working_rect(sheet)
    tb = project.title_block
    rev, date_s = _latest_cover_revision(project)
    cx = wx + ww * 0.5
    max_text_w = max(60.0, ww - 24.0)
    top = wy + min(22.0, wh * 0.10)

    painter.set_layer("TEXT")
    painter.set_stroke(INK, 0.3)
    painter.set_fill(INK)
    if str(tb.company or "").strip():
        comp_txt, comp_sz = _fit_single_line(str(tb.company).strip(), max_text_w, 4.2, 2.4)
        painter.text(cx, top, comp_txt, comp_sz, align="middle")
        top += 10.0

    title_lines, title_size = _fit_cover_title(str(project.name or "Control Panel"), max_text_w)
    title_step = title_size * 1.35
    y_cursor = top + title_size * 0.6
    for line in title_lines:
        painter.text(cx, y_cursor, line, title_size, align="middle")
        y_cursor += title_step

    subtitle = str(project.properties.get("description") or "").strip()
    if not subtitle:
        subtitle = f"{len(project.sheets)}-Sheet Electrical Drawing Set"
    sub_txt, sub_sz = _fit_single_line(subtitle, max_text_w, 3.4, 2.2)
    y_cursor += 2.5
    painter.text(cx, y_cursor, sub_txt, sub_sz, align="middle")
    y_cursor += 7.5

    meta = "   |   ".join(
        part
        for part in (
            f"DWG: {tb.drawing_number}" if str(tb.drawing_number or "").strip() else "",
            f"REV: {rev}" if rev else "",
            f"DATE: {date_s}" if date_s else "",
            f"STANDARD: {tb.standard}" if str(tb.standard or "").strip() else "",
        )
        if part
    )
    if meta:
        meta_txt, meta_sz = _fit_single_line(meta, max_text_w, 2.6, 1.9)
        painter.text(cx, y_cursor, meta_txt, meta_sz, align="middle")
        y_cursor += 5.5
    painter.set_fill(None)

    painter.set_layer("OUTLINE")
    painter.set_stroke(RULE, 0.35)
    rule_w = min(ww * 0.72, 220.0)
    painter.line(cx - rule_w * 0.5, y_cursor, cx + rule_w * 0.5, y_cursor)

    # Sheet index table centered below the title block header.
    ty = y_cursor + 7.5
    row_h = 7.2
    max_rows = max(1, int((wy + wh - 8.0 - ty - row_h) // row_h))
    all_entries = [
        (str(idx), str(sh.title or sh.id).strip(), str(sh.kind or "schematic").replace("_", " "))
        for idx, sh in enumerate(project.sheets, 1)
    ]

    two_col = len(all_entries) > max_rows and ww >= 310.0
    col_gap = 10.0
    if two_col:
        table_w = min((ww - 24.0 - col_gap) * 0.5, 180.0)
        total_w = table_w * 2.0 + col_gap
        starts = [cx - total_w * 0.5, cx + col_gap * 0.5]
        capacity = max_rows * 2
    else:
        table_w = min(ww - 24.0, 210.0)
        starts = [cx - table_w * 0.5]
        capacity = max_rows

    if len(all_entries) > capacity:
        keep = max(0, capacity - 1)
        remaining = len(all_entries) - keep
        shown = [*all_entries[:keep], ("", f"... (+{remaining} more sheets)", "")]
    else:
        shown = all_entries

    if two_col:
        split = min(max_rows, (len(shown) + 1) // 2)
        groups = [shown[:split], shown[split:]]
    else:
        groups = [shown]

    col_no = 18.0 if two_col else 22.0
    col_kind = 38.0 if two_col else 44.0
    col_title = max(56.0, table_w - col_no - col_kind)

    def _draw_row(x_left: float, y_pos: float, cells: tuple[str, str, str], *, is_header: bool) -> None:
        widths = (col_no, col_title, col_kind)
        x_cur = x_left
        painter.set_layer("OUTLINE")
        painter.set_stroke(RULE, 0.28)
        painter.set_fill(HEADER if is_header else CELL)
        for w_col in widths:
            painter.rect(x_cur, y_pos, w_col, row_h)
            x_cur += w_col
        painter.set_fill(None)
        painter.set_layer("TEXT")
        painter.set_stroke(INK, 0.25)
        painter.set_fill(INK)
        x_cur = x_left
        fsize = 2.3 if is_header else 2.4
        for w_col, text_val in zip(widths, cells, strict=True):
            fitted, sz = _fit_single_line(text_val, max(8.0, w_col - 4.4), fsize, 1.8)
            painter.text(x_cur + 2.2, y_pos + row_h * 0.68, fitted, sz, align="start")
            x_cur += w_col
        painter.set_fill(None)

    for tx, group in zip(starts, groups, strict=True):
        if not group:
            continue
        _draw_row(tx, ty, ("SHEET", "TITLE", "TYPE"), is_header=True)
        y_cur = ty + row_h
        for row_cells in group:
            _draw_row(tx, y_cur, row_cells, is_header=False)
            y_cur += row_h
