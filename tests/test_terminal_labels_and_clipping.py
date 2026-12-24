"""Regression tests for left-margin terminal tag clipping and tight-pitch strip labels."""

from __future__ import annotations

import re

from panelcad import Session
from panelcad.core.ink import symbol_ink_box, text_box
from panelcad.core.layout import rects_overlap
from panelcad.core.models import Component
from panelcad.library.panel import display_footprint_size
from panelcad.render.label_avoid import covered_labels, resolve_labels
from panelcad.render.layout import plan_terminal_labels
from panelcad.render.qt_painter import text_advance_mm
from panelcad.render.sheet_labels import place_device_tags
from panelcad.render.svg import sheet_to_svg
from panelcad.render.titleblock import working_rect
from panelcad.render.wire_labels import boxes_overlap


def test_rotated_left_margin_terminal_tags_stay_inside_frame() -> None:
    s = Session.create("Left margin terminals")
    sheet = s.sheet()
    wx, wy, ww, wh = working_rect(sheet)

    t1 = s.place("iec.terminals.feed_through", ref="X2-1", x=25.0, y=21.0, rotation=90, snap=False)
    t2 = s.place("iec.terminals.feed_through", ref="X2-2", x=25.0, y=215.0, rotation=90, snap=False)
    s.place("iec.contactors.coil", ref="K1", x=160.0, y=50.0, snap=False)
    s.wire("X2-1.B", "K1.A1", number="24V")
    s.wire("K1.A2", "X2-2.B", number="0V")

    placed = place_device_tags(sheet, s.catalog, project=s.project)
    resolved = resolve_labels(s.project, s.catalog, sheet).tags

    for label, mapping in (("place_device_tags", placed), ("resolve_labels", resolved)):
        for comp in (t1, t2):
            layout = mapping.get(comp.id)
            assert layout is not None, f"{label}: missing tag for {comp.id}"
            box = text_box(layout[0], layout[1], comp.id, layout[3], layout[2])
            assert box is not None
            assert box[0] >= wx - 1e-6, f"{label}:{comp.id} clips left border: {box} vs wx={wx}"
            assert box[2] <= wx + ww + 1e-6, f"{label}:{comp.id} clips right border: {box}"
            assert box[1] >= wy - 1e-6, f"{label}:{comp.id} clips top border: {box}"
            assert box[3] <= wy + wh + 1e-6, f"{label}:{comp.id} clips bottom border: {box}"
            dev = s.catalog.get(comp.library_id)
            ink = symbol_ink_box(comp, dev)
            assert not boxes_overlap(box, ink), f"{label}:{comp.id} tag overlaps symbol ink: {box} vs {ink}"

    svg = sheet_to_svg(sheet, s.catalog, project=s.project)
    for ref in ("X2-1", "X2-2"):
        match = re.search(rf'<text x="([-0-9.]+)"[^>]*>{re.escape(ref)}</text>', svg)
        assert match is not None, f"expected SVG text for {ref}"
        assert float(match.group(1)) >= wx - 1e-6, f"SVG text for {ref} at x={match.group(1)} < wx={wx}"


def _build_strip_layout(
    name: str,
    scale: float,
    specs: list[tuple[str, str, float, float]],
) -> tuple[Session, str]:
    s = Session.create(name)
    sheet = s.add_sheet("layout", title="Layout", kind="panel_layout", make_active=True)
    cursor_x = 60.0
    pitch_gap = 1.0
    for ref, lib_id, w_mm, h_mm in specs:
        comp = Component(
            id=ref,
            library_id=lib_id,
            x=cursor_x,
            y=100.0,
            scale=scale,
            properties={
                "width_mm": w_mm,
                "height_mm": h_mm,
                "depth_mm": 36.0,
                "mount": "din_rail",
                "din_rail": True,
                "in_panel": True,
                "incabinet": True,
                "dim_source": "measured",
                "envelope_confirmed": True,
                "envelope_confirmed_width_mm": w_mm,
                "envelope_confirmed_height_mm": h_mm,
                "envelope_confirmed_depth_mm": 36.0,
                "envelope_confirmed_mount": "din_rail",
            },
        )
        sheet.components.append(comp)
        cursor_x += (w_mm + pitch_gap) * scale
    return s, sheet.id


def test_tight_pitch_terminal_strip_labels_complete_centered_and_clear_of_marker_border() -> None:
    from panelcad.render.panel_silhouettes import terminal_marker_inset_x

    # Layout A: 1:2.5 scale, 11 tight-pitch terminals at 6 mm pitch
    specs_a = [
        ("X0-1", "iec.terminals.feed_through", 5.0, 47.0),
        ("X0-2", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-1", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-2", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-3", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-4", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-5", "iec.terminals.feed_through", 5.0, 47.0),
        ("X1-6", "iec.terminals.feed_through", 5.0, 47.0),
        ("X0-PE", "iec.terminals.pe_4", 7.0, 58.0),
        ("X2-1", "iec.terminals.feed_through", 5.0, 47.0),
        ("X2-2", "iec.terminals.feed_through", 5.0, 47.0),
    ]
    sa, sid_a = _build_strip_layout("Strip 1:2.5", 0.4, specs_a)

    # Layout B: 1:4 scale, shorter 36 mm blocks with longer tags
    specs_b = [
        ("TB10-1", "iec.terminals.feed_through", 5.0, 36.0),
        ("TB10-2", "iec.terminals.feed_through", 5.0, 36.0),
        ("TB10-10", "iec.terminals.feed_through", 5.0, 36.0),
        ("TB10-12", "iec.terminals.feed_through", 5.0, 36.0),
        ("TB10-PE", "iec.terminals.pe_4", 6.2, 42.0),
    ]
    sb, sid_b = _build_strip_layout("Strip 1:4", 0.25, specs_b)

    for label, session, sid in (("1:2.5", sa, sid_a), ("1:4", sb, sid_b)):
        sheet = session.sheet(sid)
        labels = plan_terminal_labels(sheet, session.catalog)
        rects = []
        for comp in sheet.components:
            dev = session.catalog.get(comp.library_id)
            w, h = display_footprint_size(dev, comp)
            inset_x = terminal_marker_inset_x(w)
            strip = labels.get(comp.id)
            assert strip is not None, f"{label}: missing label for {comp.id}"
            assert strip.text == comp.id, f"{label}: truncated {comp.id!r} -> {strip.text!r}"
            assert "…" not in strip.text
            rx, ry, rw, rh = strip.rect
            assert rx >= comp.x + inset_x - 1e-6, (
                f"{label}:{comp.id} left {rx:.3f} < {comp.x + inset_x:.3f}"
            )
            assert rx + rw <= comp.x + w - inset_x + 1e-6, (
                f"{label}:{comp.id} right {rx + rw:.3f} > {comp.x + w - inset_x:.3f}"
            )
            assert ry >= comp.y - 1e-6 and ry + rh <= comp.y + h + 1e-6
            rects.append((comp.id, strip.rect))
        for i, (aid, ar) in enumerate(rects):
            for bid, br in rects[i + 1 :]:
                assert not rects_overlap(*ar, *br), f"{label}: {aid} overlaps {bid}"

    assert text_advance_mm("TB10-12", 0.55) == text_advance_mm("TB10-12", 0.90)
    assert text_advance_mm("TB10-12", 0.55, min_size_mm=0.45) < text_advance_mm("TB10-12", 0.90)


def test_short_stub_wire_number_avoids_adjacent_collinear_wire() -> None:
    """A wire number on a tight horizontal stub must not jump onto an adjacent wire."""
    s = Session.create("Tight stub wire mark")
    sheet = s.sheet()
    s.place("iec.operators.pb_nc", ref="PB1", x=155.0, y=93.5, snap=False)
    s.place("iec.operators.pb_no", ref="PB2", x=209.5, y=93.5, snap=False)
    s.place("iec.plc.compact_16dio", ref="PLC1", x=240.0, y=77.5, snap=False)
    s.wire("PB1.12", "PB2.13", number="CMD_A")
    s.wire("PB2.14", "PLC1.I0_1", number="CMD_B")

    resolved = resolve_labels(s.project, s.catalog, sheet)
    assert len(resolved.marks) == 2
    assert covered_labels(s.project, s.catalog, sheet) == []
