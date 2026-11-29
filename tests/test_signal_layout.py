"""Tests for general port-aware signal-flow layout, phase alignment, and mirror-aware placement."""

from __future__ import annotations

from pathlib import Path

from panelcad.api.session import Session
from panelcad.core.checks import _label_covered, _on_title_block
from panelcad.core.sheet_quality import sheet_quality
from panelcad.core.signal_layout import (
    align_phase_pins_x,
    arrange_io_signal_flow,
    arrange_signal_flow,
    is_compact_io_signal_sheet,
    is_signal_flow_sheet,
)
from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends


def _wire_signature(sheet) -> list[tuple[str, str, str, str, str]]:
    return [
        (w.id, str(w.frm), str(w.to), str(w.number or ""), str(w.net or ""))
        for w in sheet.wires
    ]


def test_arrange_signal_flow_places_psu_inputs_plc_outputs_left_to_right():
    """Arbitrary scrambled PLC control sheet arranges PSU -> switches -> PLC -> loads with aligned rungs."""

    session = Session.create("Signal Flow Synth")
    sheet = session.sheet()
    # Intentionally scrambled layout (switches right of PLC, load on left, PSU on far right).
    session.place("iec.power.psu_24v_5a", ref="PS1", x=290, y=140)
    session.place("iec.plc.compact_16dio", ref="PLC1", x=100, y=110)
    session.place("iec.operators.pb_no", ref="PB1", x=240, y=35)
    session.place("iec.operators.pb_nc", ref="PB2", x=280, y=35)
    session.place("iec.operators.pilot_light", ref="LT1", x=40, y=140)
    session.place("iec.operators.pilot_light", ref="SPARE1", x=150, y=35)

    session.wire("PS1.plus", "PB2.11", net="24V")
    session.wire("PB2.12", "PB1.13", net="24V_RUN")
    session.wire("PB1.14", "PLC1.I0_0", net="START")
    session.wire("PLC1.Q0_0", "LT1.X1", net="RUN_LAMP")
    session.wire("LT1.X2", "PS1.minus", net="0V")
    session.wire("PLC1.M", "PS1.minus", net="0V")

    before_wires = _wire_signature(sheet)
    assert is_signal_flow_sheet(sheet, session.catalog)
    moved = arrange_signal_flow(sheet, session.catalog)
    assert moved >= 4
    assert _wire_signature(sheet) == before_wires

    # Strict left-to-right topological ordering: PS1 < PB2 < PB1 < PLC1 < LT1 < SPARE1.
    assert sheet.component("PS1").x < sheet.component("PB2").x
    assert sheet.component("PB2").x < sheet.component("PB1").x
    assert sheet.component("PB1").x < sheet.component("PLC1").x
    assert sheet.component("PLC1").x < sheet.component("LT1").x
    assert sheet.component("LT1").x < sheet.component("SPARE1").x

    # Connected horizontal rungs land exact with straight runs and zero covered labels.
    clear_route_cache()
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    for w in sheet.wires:
        pts = routes[w.id]
        ax, ay, _as, bx, by, _bs = wire_ends(sheet, session.catalog, w, session.project)
        assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
        assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
    assert _label_covered(session.project, session.catalog) == []
    assert _on_title_block(session.project, session.catalog) == []

    # Idempotent: running a second time makes zero further moves.
    assert arrange_signal_flow(sheet, session.catalog) == 0


def test_arrange_signal_flow_reduces_sample_catalog_control_crossings():
    """General cleanup on sample_catalog control sheet cuts crossings and shortens wires without changing connections."""

    sample_path = Path(__file__).resolve().parents[1] / "examples" / "sample_catalog.pcad.yaml"
    session = Session.open(sample_path)
    control = session.project.sheet("control")
    before_wires = _wire_signature(control)
    clear_route_cache()
    before_routes = route_sheet_wires(control, session.catalog, project=session.project)
    before_len = sum(
        abs(b.x - a.x) + abs(b.y - a.y)
        for pts in before_routes.values()
        for a, b in zip(pts, pts[1:])
    )
    before_q = sheet_quality(control, session.catalog, session.project)

    assert is_signal_flow_sheet(control, session.catalog)
    session.cleanup(sheet_id="control")
    assert _wire_signature(control) == before_wires

    clear_route_cache()
    after_routes = route_sheet_wires(control, session.catalog, project=session.project)
    after_len = sum(
        abs(b.x - a.x) + abs(b.y - a.y)
        for pts in after_routes.values()
        for a, b in zip(pts, pts[1:])
    )
    after_q = sheet_quality(control, session.catalog, session.project)
    assert after_q["crossings"] <= 1, (before_q, after_q)
    assert after_q["crossings"] < before_q["crossings"], (before_q, after_q)
    assert after_len < before_len, (before_len, after_len)
    assert _label_covered(session.project, session.catalog) == []


def test_compact_io_signal_flow_mirrors_backward_output_device():
    """Compact hand-drawn I/O sheet mirrors a downstream drive whose command pin is on its right side."""

    session = Session.create("Compact IO Synth")
    io_sheet = session.add_sheet("io", title="I/O", kind="io")
    session.set_active_sheet("io")
    session.place("adc.click.c2_03cpu", ref="IO1", x=200, y=50)
    session.place("iec.operators.pb_no", ref="SW1", x=300, y=140)
    session.place("adc.durapulse.gs21_20p5", ref="VFD1", x=40, y=120)

    session.wire("IO1.Lplus", "SW1.13", net="24V")
    session.wire("SW1.14", "IO1.X0", net="START_IN")
    session.wire("IO1.Y0", "VFD1.DI1", net="RUN_CMD")
    session.wire("VFD1.DCM", "IO1.M", net="0V")

    before_wires = _wire_signature(io_sheet)
    assert is_compact_io_signal_sheet(io_sheet, session.catalog)
    result = arrange_io_signal_flow(io_sheet, session.catalog)
    assert result["moved"] >= 1
    assert _wire_signature(io_sheet) == before_wires

    # Input switch left of card, output drive right of card and mirrored so DI1 faces left toward Y001.
    sw = io_sheet.component("SW1")
    card = io_sheet.component("IO1")
    vfd = io_sheet.component("VFD1")
    assert sw.x < card.x
    assert vfd.mirror is True
    vfd_dev = session.catalog.get(vfd.library_id)
    vfd_box_left = vfd.x - vfd_dev.schematic_width * vfd.visual_scale()
    assert vfd_box_left > card.x

    # Exact pin landing and zero covered labels.
    clear_route_cache()
    routes = route_sheet_wires(io_sheet, session.catalog, project=session.project)
    for w in io_sheet.wires:
        pts = routes[w.id]
        ax, ay, _as, bx, by, _bs = wire_ends(io_sheet, session.catalog, w, session.project)
        assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
        assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
    assert _label_covered(session.project, session.catalog) == []


def test_align_phase_pins_x_eliminates_phase_doglegs_without_rescaling():
    """align_phase_pins_x aligns vertical 3-pole phase chains while preserving scale=1.0 and Y."""

    session = Session.create("Power Align")
    sheet = session.sheet()
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40.0, y=30.0)
    session.place("iec.contactors.ac3_9a", ref="K1", x=42.5, y=90.0)
    session.place("iec.loads.motor_3ph", ref="M1", x=37.0, y=155.0)
    session.wire("Q1.2", "K1.L1", net="L1")
    session.wire("Q1.4", "K1.L2", net="L2")
    session.wire("Q1.6", "K1.L3", net="L3")
    session.wire("K1.T1", "M1.U1", net="U")
    session.wire("K1.T2", "M1.V1", net="V")
    session.wire("K1.T3", "M1.W1", net="W")

    moved = align_phase_pins_x(sheet, session.catalog)
    assert moved == 2
    for cid in ("Q1", "K1", "M1"):
        assert sheet.component(cid).visual_scale() == 1.0
    assert sheet.component("K1").y == 90.0
    assert sheet.component("M1").y == 155.0

    clear_route_cache()
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    for w in sheet.wires:
        pts = routes[w.id]
        assert max(p.x for p in pts) - min(p.x for p in pts) <= 1e-3, (w.id, pts)
