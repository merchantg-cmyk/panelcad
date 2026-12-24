"""Tests for print polish: deduplicated enclosure scale captions and terminal strip labels."""

from __future__ import annotations

from panelcad.api.session import Session
from panelcad.core.layout import rects_overlap
from panelcad.core.models import Component, Enclosure
from panelcad.render.layout import enclosure_header_label, plan_terminal_labels
from panelcad.render.svg import sheet_to_svg
from panelcad.render.titleblock import working_rect


def test_enclosure_header_label_deduplicates_drawn_suffix() -> None:
    enc_plain = Enclosure(name="Main Enclosure", width_mm=600.0, height_mm=600.0, depth_mm=200.0)
    assert enclosure_header_label(enc_plain, 0.4) == "Main Enclosure  (drawn 1:2.5)"
    assert enclosure_header_label(enc_plain, 0.4, true_scale=True) == "Main Enclosure"
    assert enclosure_header_label(enc_plain, 1.0) == "Main Enclosure"

    enc_once = Enclosure(
        name="Main Door (drawn 1:2.5)",
        width_mm=600.0,
        height_mm=600.0,
        depth_mm=200.0,
    )
    assert enclosure_header_label(enc_once, 0.4) == "Main Door  (drawn 1:2.5)"
    assert enc_once.name == "Main Door (drawn 1:2.5)"

    enc_twice = Enclosure(
        name="Main Door (drawn 1:2.5) (drawn 1:2.5)",
        width_mm=600.0,
        height_mm=600.0,
        depth_mm=200.0,
    )
    assert enclosure_header_label(enc_twice, 0.4) == "Main Door  (drawn 1:2.5)"
    assert enc_twice.name == "Main Door (drawn 1:2.5) (drawn 1:2.5)"

    enc_blank = Enclosure(name="", width_mm=400.0, height_mm=500.0, depth_mm=200.0)
    assert enclosure_header_label(enc_blank, 0.5) == "400 × 500 × 200 mm  (drawn 1:2)"


def test_door_and_layout_svg_render_single_drawn_scale_without_mutating_name() -> None:
    s = Session.create("ScaleHeaderTest")
    for sid, kind, title, name in (
        ("layout", "panel_layout", "Panel Layout", "Backplate (drawn 1:2.5)"),
        ("door", "door_layout", "Door Layout", "Enclosure Door (drawn 1:2.5) (drawn 1:2.5)"),
    ):
        sh = s.add_sheet(sid, title=title, kind=kind, make_active=True)
        sh.enclosure = Enclosure(
            name=name,
            x=40.0,
            y=30.0,
            width_mm=500.0,
            height_mm=500.0,
            depth_mm=200.0,
            draw_scale=0.4,
        )
        svg = sheet_to_svg(sh, s.catalog, project=s.project)
        assert svg.count("(drawn 1:2.5)") == 1, f"{sid} should render scale suffix once"
        assert sh.enclosure.name == name


def test_multisheet_terminal_strip_labels_do_not_overlap_or_clip() -> None:
    s = Session.create("PolishMultiSheet")
    pwr = s.sheet()
    s.place("iec.terminals.feed_through", ref="X1-1", x=50.0, y=50.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X1-2", x=50.0, y=75.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X1-3", x=50.0, y=100.0, snap=False)
    s.place("iec.contactors.coil", ref="K1", x=140.0, y=50.0, snap=False)
    s.wire("X1-1.B", "K1.A1", number="24V")
    s.wire("K1.A2", "X1-2.B", number="0V")
    s.wire("X1-2.A", "X1-3.A", number="101")

    layout = s.add_sheet("layout", title="Layout", kind="panel_layout", make_active=True)
    layout.enclosure = Enclosure(
        name="Control Cabinet (drawn 1:2.5)",
        x=40.0,
        y=30.0,
        width_mm=500.0,
        height_mm=500.0,
        depth_mm=200.0,
        draw_scale=0.4,
    )
    cursor_x = 60.0
    for idx in range(1, 7):
        layout.components.append(
            Component(
                id=f"X1-{idx}",
                library_id="iec.terminals.feed_through",
                x=cursor_x,
                y=100.0,
                scale=0.4,
                properties={
                    "width_mm": 5.0,
                    "height_mm": 47.0,
                    "depth_mm": 36.0,
                    "mount": "din_rail",
                    "din_rail": True,
                    "in_panel": True,
                    "incabinet": True,
                    "dim_source": "measured",
                },
            )
        )
        cursor_x += 2.4

    door = s.add_sheet("door", title="Door", kind="door_layout", make_active=True)
    door.enclosure = Enclosure(
        name="Front Door (drawn 1:2.5)",
        x=40.0,
        y=30.0,
        width_mm=500.0,
        height_mm=500.0,
        depth_mm=200.0,
        draw_scale=0.4,
    )

    from panelcad.render.terminal_strip import ensure_terminal_pages

    ensure_terminal_pages(s.project, s.catalog)
    labels = plan_terminal_labels(layout, s.catalog)
    wx, wy, ww, wh = working_rect(layout)
    rects = list(labels.items())
    for i, (aid, alab) in enumerate(rects):
        assert alab.text == aid
        ax, ay, aw, ah = alab.rect
        assert ax >= wx and ax + aw <= wx + ww
        assert ay >= wy and ay + ah <= wy + wh
        for bid, blab in rects[i + 1 :]:
            assert not rects_overlap(*alab.rect, *blab.rect), f"{aid} overlaps {bid}"

    for sh in (pwr, layout, door):
        svg = sheet_to_svg(sh, s.catalog, project=s.project)
        assert "<svg" in svg
        if sh.kind in ("panel_layout", "door_layout"):
            assert svg.count("(drawn 1:2.5)") == 1
