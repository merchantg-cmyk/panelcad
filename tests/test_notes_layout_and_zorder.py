"""Regression tests for note box sizing, frame clamping, z-order, and placement checks."""

from __future__ import annotations

from panelcad import Session
from panelcad.core.models import Component
from panelcad.render.painter import notes_box
from panelcad.render.svg import sheet_to_svg
from panelcad.render.titleblock import working_rect


def _note_findings(session: Session, check_id: str, ref: str = "") -> list[dict[str, str]]:
    return [
        row
        for row in session.design_checks()
        if row.get("check") == check_id and (not ref or row.get("ref") == ref)
    ]


def test_note_without_explicit_width_sizes_to_text_and_wraps() -> None:
    short = Component(
        id="N1",
        library_id="iec.notes.block",
        x=40.0,
        y=40.0,
        properties={"text": "Short line one.\nShort line two."},
    )
    w, h = notes_box(short)
    assert w < 150.0, f"expected fitted width < 150 mm, got {w}"
    assert h > 10.0

    long_text = " ".join(["Panel note token"] * 25)
    wrapped = Component(
        id="N2",
        library_id="iec.notes.block",
        x=40.0,
        y=40.0,
        properties={"text": long_text},
    )
    ww, wh = notes_box(wrapped)
    assert ww <= 140.0 + 1e-6, f"expected wrapped note width <= 140 mm, got {ww}"
    assert wh > h

    explicit = Component(
        id="N3",
        library_id="iec.notes.block",
        x=40.0,
        y=40.0,
        properties={"text": "Keep width.", "width": 200.0},
    )
    ew, _eh = notes_box(explicit)
    assert ew == 200.0


def test_note_clamps_inside_drawing_frame_when_no_explicit_size() -> None:
    from panelcad.render.painter import notes_rect

    s = Session.create("Note clamp")
    sheet = s.sheet()
    wx, wy, ww, wh = working_rect(sheet)

    note = s.place(
        "iec.notes.block",
        ref="N1",
        x=wx + ww - 20.0,
        y=wy + wh - 15.0,
        snap=False,
        properties={
            "text": "Line one with moderate length.\nLine two with moderate length.\nLine three."
        },
    )
    nx, ny, nw, nh = notes_rect(note, sheet=sheet)
    assert nx >= wx - 1e-6
    assert ny >= wy - 1e-6
    assert nx + nw <= wx + ww + 1e-6
    assert ny + nh <= wy + wh + 1e-6

    explicit = s.place(
        "iec.notes.block",
        ref="N2",
        x=wx + ww - 50.0,
        y=wy + 10.0,
        snap=False,
        properties={"text": "Author width.", "width": 120.0},
    )
    ex, ey, ew, _eh = notes_rect(explicit, sheet=sheet)
    assert ex == explicit.x
    assert ey == explicit.y
    assert ew == 120.0


def test_note_box_renders_behind_symbols_and_wires_in_svg() -> None:
    s = Session.create("Note z-order")
    sheet = s.sheet()
    s.place("iec.power.psu_24v_5a", ref="G1", x=100.0, y=60.0, snap=False)
    s.place("iec.terminals.feed_through", ref="X1", x=220.0, y=70.0, snap=False)
    s.wire("G1.plus", "X1.A", number="101")
    # Place the note AFTER the symbol and wire so naive draw order would paint over them.
    s.place(
        "iec.notes.block",
        ref="N1",
        x=90.0,
        y=55.0,
        snap=False,
        properties={"text": "Background note text readable."},
    )

    svg = sheet_to_svg(sheet, s.catalog, project=s.project)
    note_bg_idx = svg.find('<rect x="90.000" y="55.000"')
    note_text_idx = svg.find("Background note text readable.")
    symbol_poly_idx = svg.find("<polygon ")
    wire_idx = svg.find("<polyline ")

    assert note_bg_idx != -1, "expected note background rect in SVG"
    assert note_text_idx != -1, "expected note text in SVG"
    assert symbol_poly_idx != -1, "expected symbol polygon in SVG"
    assert wire_idx != -1, "expected wire polyline in SVG"
    assert note_bg_idx < symbol_poly_idx, "note background must draw behind symbols"
    assert note_bg_idx < wire_idx, "note background must draw behind wires"


def test_note_placement_checks_flag_overlap_and_outside_frame_without_false_positives() -> None:
    clean = Session.create("Clean note")
    clean.place("iec.power.psu_24v_5a", ref="G1", x=40.0, y=40.0, snap=False)
    clean.place("iec.terminals.feed_through", ref="X1", x=130.0, y=44.0, snap=False)
    clean.wire("G1.plus", "X1.A", number="101")
    clean.place(
        "iec.notes.block",
        ref="N1",
        x=200.0,
        y=160.0,
        snap=False,
        properties={"text": "Clear open space note."},
    )
    assert _note_findings(clean, "note_overlap", "N1") == []
    assert _note_findings(clean, "note_outside_frame", "N1") == []

    sym_hit = Session.create("Symbol overlap")
    sym_hit.place("iec.power.psu_24v_5a", ref="G1", x=100.0, y=80.0, snap=False)
    sym_hit.place(
        "iec.notes.block",
        ref="N1",
        x=110.0,
        y=90.0,
        snap=False,
        properties={"text": "Overlaps PSU symbol."},
    )
    hits = _note_findings(sym_hit, "note_overlap", "N1")
    assert any(row.get("target") == "G1" for row in hits), hits

    wire_hit = Session.create("Wire overlap")
    wire_hit.place("iec.terminals.feed_through", ref="X1", x=60.0, y=80.0, snap=False)
    wire_hit.place("iec.terminals.feed_through", ref="X2", x=220.0, y=80.0, snap=False)
    wire_hit.wire("X1.B", "X2.A", number="201")
    wire_hit.place(
        "iec.notes.block",
        ref="N1",
        x=110.0,
        y=75.0,
        snap=False,
        properties={"text": "Crosses wire."},
    )
    whits = _note_findings(wire_hit, "note_overlap", "N1")
    assert whits, "expected note_overlap finding for wire crossing"

    outside = Session.create("Outside frame")
    wx, wy, ww, _wh = working_rect(outside.sheet())
    outside.place(
        "iec.notes.block",
        ref="N1",
        x=wx + ww - 20.0,
        y=wy + 20.0,
        snap=False,
        properties={"text": "Note extending past right border.", "width": 80.0},
    )
    out_hits = _note_findings(outside, "note_outside_frame", "N1")
    assert out_hits, "expected note_outside_frame finding for explicit oversized note"

    clamped = Session.create("Clamped onto symbol")
    clamped.place("iec.operators.estop_2nc_right", ref="SF1", x=330.0, y=200.0, snap=False)
    clamped.place(
        "iec.notes.block",
        ref="N1",
        x=395.0,
        y=200.0,
        snap=False,
        properties={"text": "Note clamped inside frame onto E-stop."},
    )
    assert _note_findings(clamped, "note_outside_frame", "N1") == []
    clamp_overlaps = _note_findings(clamped, "note_overlap", "N1")
    assert any(row.get("target") == "SF1" for row in clamp_overlaps), clamp_overlaps
