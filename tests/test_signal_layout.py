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


def test_inline_contact_rung_alignment_and_return_rail_on_synthetic_multi_load():
    """Closely-spaced E-Stop/STOP/START contacts align on one rung and loads return on right 0V rail."""

    from panelcad.core.net_rails import plan_net_rails
    from panelcad.render.sheet import pin_world, resolve_pin

    session = Session.create("Multi-Load Return Rail Synth")
    sheet = session.sheet()
    session.place("iec.power.psu_24v_5a", ref="G1", x=280, y=150)
    session.place("iec.operators.estop", ref="S0", x=40, y=150)
    session.place("iec.operators.pb_nc", ref="S2", x=90, y=40)
    session.place("iec.operators.pb_no", ref="S1", x=90, y=140)
    session.place("iec.plc.compact_16dio", ref="A1", x=180, y=90)
    session.place("iec.operators.pilot_light", ref="H1", x=330, y=40)
    session.place("iec.relays.k_4co_24vdc", ref="K1", x=330, y=140)

    session.wire("G1.plus", "S0.11", net="24V")
    session.wire("S0.12", "S2.11", net="ES")
    session.wire("S2.12", "A1.I0_0", net="STOP")
    session.wire("S1.14", "A1.I0_1", net="START")
    session.wire("G1.minus", "A1.M", net="0V")
    session.wire("A1.Q0_0", "H1.X1", net="RUN_LT")
    session.wire("H1.X2", "G1.minus", net="0V")
    session.wire("A1.Q0_1", "K1.A1", net="RUN_COIL")
    session.wire("K1.A2", "G1.minus", net="0V")

    before_wires = _wire_signature(sheet)
    arrange_signal_flow(sheet, session.catalog)
    assert _wire_signature(sheet) == before_wires

    # S0 -> S2 -> S1 -> A1 -> loads all ordered left-to-right; all 3 contacts on one horizontal rung.
    s0, s2, s1, a1, h1, k1 = (sheet.component(cid) for cid in ("S0", "S2", "S1", "A1", "H1", "K1"))
    assert s0.x < s2.x < s1.x < a1.x < min(h1.x, k1.x)

    def _py(cid: str, pid: str) -> float:
        comp = sheet.component(cid)
        dev = session.catalog.get(comp.library_id)
        return pin_world(comp, resolve_pin(dev, comp, pid))[1]

    y_s0 = _py("S0", "12")
    y_s2 = _py("S2", "12")
    y_s1 = _py("S1", "14")
    y_i1 = _py("A1", "I0_1")
    assert abs(y_s0 - y_s2) <= 0.1
    assert abs(y_s2 - y_s1) <= 0.1
    assert abs(y_s1 - y_i1) <= 0.1

    clear_route_cache()
    plan = plan_net_rails(sheet, session.catalog, session.project)
    assert plan.draw_rails is True
    assert plan.supply is not None and plan.ret is not None
    assert plan.ret.x > max(h1.x, k1.x)

    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    # Neither load return wraps back left below the PLC/contacts to reach G1.minus.
    for wid in ("w7", "w9"):
        pts = routes[wid]
        assert any(abs(p.x - plan.ret.x) <= 0.2 for p in pts), (wid, pts)
        # No horizontal bottom return segment runs leftward under A1.
        for pa, pb in zip(pts, pts[1:]):
            if abs(pa.y - pb.y) <= 0.1 and pb.x < pa.x - 10.0:
                assert pa.y < a1.y, (wid, pa, pb, a1.y)

    q = sheet_quality(sheet, session.catalog, session.project)
    assert q["overlaps"] == 0 and q["through"] == 0, q
    assert _label_covered(session.project, session.catalog) == []
    assert _on_title_block(session.project, session.catalog) == []
    assert arrange_signal_flow(sheet, session.catalog) == 0


def test_dol_starter_control_inline_rung_and_return_rails():
    """dol_starter control aligns S0/S2/S1/A1/H1 on one rung with right 0V rail; io hits 0 crossings."""

    from panelcad.core.net_rails import plan_net_rails
    from panelcad.core.route import _clean_ortho_points
    from panelcad.render.io_ladder import io_bus_xs
    from panelcad.render.sheet import pin_world, resolve_pin

    dol_path = Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml"
    session = Session.open(dol_path)
    control = session.project.sheet("control")

    # Control devices and pins are properly wired.
    ctrl_ends = {end for w in control.wires for end in (w.frm, w.to)}
    assert {
        "H2.X1",
        "H2.X2",
        "S1.13",
        "P1.Lplus",
        "P1.M",
        "K1.A1",
        "K1.A2",
        "S0.21",
        "S0.22",
    } <= ctrl_ends

    def _py(sheet, cid: str, pid: str) -> float:
        comp = sheet.component(cid)
        dev = session.catalog.get(comp.library_id)
        return pin_world(comp, resolve_pin(dev, comp, pid))[1]

    # S0, S2 (STOP), S1 (START), A1.I0_1, A1.Q0_1, H1.X1, H1.X2 sit on one horizontal rung.
    rung_ys = [
        _py(control, "S0", "11"),
        _py(control, "S2", "11"),
        _py(control, "S1", "14"),
        _py(control, "A1", "I0_1"),
        _py(control, "A1", "Q0_1"),
        _py(control, "H1", "X1"),
        _py(control, "H1", "X2"),
    ]
    assert max(rung_ys) - min(rung_ys) <= 0.1, rung_ys
    assert (
        control.component("S0").x
        < control.component("S2").x
        < control.component("S1").x
        < control.component("A1").x
        < control.component("H1").x
    )

    clear_route_cache()
    plan = plan_net_rails(control, session.catalog, session.project)
    assert plan.draw_rails is True
    assert plan.supply is not None and plan.ret is not None
    routes = route_sheet_wires(control, session.catalog, project=session.project)
    w16 = _clean_ortho_points(routes["w16"])
    h1_y = _py(control, "H1", "X2")
    # H1 return exits straight right onto the right 0V rail and rises — never wraps below H1.
    assert w16[1].x > w16[0].x and abs(w16[1].x - plan.ret.x) <= 0.1, w16
    assert max(p.y for p in w16) <= h1_y + 0.1, w16

    # I/O sheet: <= 1 crossing, all 0V load returns land on right 0V bus, S4 fed from left 24V bus.
    io_sheet = session.project.sheet("io")
    supply_x, zero_x = io_bus_xs()
    io_routes = route_sheet_wires(io_sheet, session.catalog, project=session.project)
    io_q = sheet_quality(io_sheet, session.catalog, session.project)
    assert io_q["crossings"] <= 1, io_q
    assert io_q["overlaps"] == 0 and io_q["through"] == 0, io_q
    assert any(abs(p.x - supply_x) <= 0.1 for p in io_routes["w28"]), io_routes["w28"]
    for wid in ("w21", "w26", "w31"):
        pts = io_routes[wid]
        assert any(abs(p.x - zero_x) <= 0.1 for p in pts), (wid, pts)
        # Never wraps back left below A2 to reach A2.M.
        a2 = io_sheet.component("A2")
        for pa, pb in zip(pts, pts[1:]):
            if abs(pa.y - pb.y) <= 0.1 and pb.x < pa.x - 10.0:
                assert pa.y < a2.y, (wid, pa, pb, a2.y)


def test_net_rails_have_no_hanging_tails_or_duplicate_rail_labels():
    """Issued net rails and I/O buses stop at their last tap and never stack duplicate rail labels."""

    from dataclasses import replace

    from panelcad.core.net_rails import net_rail_issues, plan_net_rails

    dol_path = Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml"
    session = Session.open(dol_path)
    control = session.project.sheet("control")
    io_sheet = session.project.sheet("io")

    clear_route_cache()
    assert net_rail_issues(control, session.catalog, session.project) == []
    assert net_rail_issues(io_sheet, session.catalog, session.project) == []

    # Cleaned sample_catalog control also has zero rail-tail or duplicate-label issues.
    sample_path = Path(__file__).resolve().parents[1] / "examples" / "sample_catalog.pcad.yaml"
    sample = Session.open(sample_path)
    sample.cleanup(sheet_id="control")
    clear_route_cache()
    assert net_rail_issues(sample.project.sheet("control"), sample.catalog, sample.project) == []

    # Tightened checker must reject a hanging rail tail past the last tap.
    plan = plan_net_rails(control, session.catalog, session.project)
    assert plan.ret is not None and plan.supply is not None
    bad_tail = replace(plan, ret=replace(plan.ret, y_bot=plan.ret.y_bot + 15.0))
    tail_issues = net_rail_issues(control, session.catalog, session.project, plan=bad_tail)
    assert any("rail tail hangs" in msg for msg in tail_issues), tail_issues

    # Tightened checker must reject a rail extending above its top tap.
    bad_horn = replace(plan, supply=replace(plan.supply, y_top=plan.supply.y_top - 6.0))
    horn_issues = net_rail_issues(control, session.catalog, session.project, plan=bad_horn)
    assert any("extends" in msg and "above top tap" in msg for msg in horn_issues), horn_issues

    # Tightened checker must reject duplicate rail label on a rail-routed wire or stacked labels.
    bad_marks = {"w10": (87.8, 79.0, "start"), "w14": (152.4, 49.7, "middle"), "w16": (152.4, 55.0, "middle")}
    label_issues = net_rail_issues(control, session.catalog, session.project, plan=plan, marks=bad_marks)
    assert any("repeats painted rail label" in msg for msg in label_issues), label_issues
    assert any("stacked duplicate rail label" in msg for msg in label_issues), label_issues


def test_pilot_fed_beside_a_taller_output_keeps_a_direct_rung():
    """A lamp on the next PLC output sits on that pin's rung, not under the relay."""

    from panelcad.render.io_ladder import io_bus_xs

    session = Session.create("Direct pilot rung")
    sheet = session.add_sheet("io", title="I/O", kind="io")
    session.set_active_sheet("io")
    session.place("adc.click.c2_03cpu", ref="A2", x=100, y=40, snap=False)
    session.place("iec.relays.k_4co_24vdc", ref="K2", x=40, y=40, snap=False)
    session.place("iec.operators.pilot_light", ref="H3", x=40, y=160, snap=False)
    session.wire("A2.Y1", "K2.A1", net="RUN_COIL")
    session.wire("K2.A2", "A2.M", net="0V")
    session.wire("A2.Y2", "H3.X1", net="RUN_LT")
    session.wire("H3.X2", "A2.M", net="0V")

    assert is_compact_io_signal_sheet(sheet, session.catalog)
    arrange_io_signal_flow(sheet, session.catalog)
    assert arrange_io_signal_flow(sheet, session.catalog)["moved"] == 0

    clear_route_cache()
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    run = next(w for w in sheet.wires if w.net == "RUN_LT")
    ax, ay, _as, bx, by, _bs = wire_ends(sheet, session.catalog, run, session.project)
    assert abs(ay - by) <= 0.2, (ay, by)
    pts = routes[run.id]
    assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
    assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
    assert max(p.y for p in pts) - min(p.y for p in pts) <= 0.2, pts
    q = sheet_quality(sheet, session.catalog, session.project)
    assert q["crossings"] == 0 and q["overlaps"] == 0 and q["through"] == 0, q
    _supply_x, zero_x = io_bus_xs()
    # The relay return still reaches the right 0V bus.
    assert any(
        w.net == "0V" and str(w.frm).startswith("K2.") and any(abs(p.x - zero_x) <= 0.2 for p in routes[w.id])
        for w in sheet.wires
    )
    assert _label_covered(session.project, session.catalog) == []


def test_print_and_pdf_leave_device_positions_unchanged(tmp_path: Path):
    """File > Print and Export PDF seat a copy. The open drawing stays put."""

    from PySide6.QtGui import QPageLayout, QPageSize
    from PySide6.QtPrintSupport import QPrinter
    from PySide6.QtWidgets import QApplication

    from panelcad.core.signal_layout import seated_project
    from panelcad.render.page import paint_project_on_device

    if QApplication.instance() is None:
        QApplication([])

    dol_path = Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml"
    session = Session.open(dol_path)
    io_sheet = session.project.sheet("io")
    # Off the rung, so seating would move it if print wrote the live session.
    io_sheet.component("H3").x = 40.0
    io_sheet.component("H3").y = 170.0
    wires = _wire_signature(io_sheet)
    positions = [
        (sheet.id, comp.id, comp.x, comp.y)
        for sheet in session.project.sheets
        for comp in sheet.components
    ]

    printed = seated_project(session.project, session.catalog)
    assert printed.sheet("io").component("H3").y != 170.0
    run = next(wire for wire in printed.sheet("io").wires if wire.net == "RUN_LT")
    ax, ay, _a_side, bx, by, _b_side = wire_ends(printed.sheet("io"), session.catalog, run, printed)
    assert abs(ay - by) <= 0.2
    # The rung is long enough for a short net mark between the pin dots.
    assert abs(bx - ax) >= 16.0
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(tmp_path / "print.pdf"))
    printer.setPageSize(QPageSize(QPageSize.PageSizeId.Letter))
    printer.setPageOrientation(QPageLayout.Orientation.Landscape)
    paint_project_on_device(
        printer,
        printed,
        session.catalog,
        fit_to_page=True,
        base_dir=dol_path.parent,
    )
    assert (tmp_path / "print.pdf").stat().st_size > 0

    session.export_pdf(tmp_path / "export.pdf", sheet_id="io")
    assert (tmp_path / "export.pdf").stat().st_size > 0

    assert [
        (sheet.id, comp.id, comp.x, comp.y)
        for sheet in session.project.sheets
        for comp in sheet.components
    ] == positions
    assert _wire_signature(session.project.sheet("io")) == wires


def test_issue_signal_sheets_puts_raw_catalog_pilot_on_its_output_rung():
    """Printing seats a stranded pilot on the output rung without adding wires."""

    from panelcad.core.signal_layout import issue_signal_sheets
    from panelcad.render.sheet import pin_world, resolve_pin

    sample_path = Path(__file__).resolve().parents[1] / "examples" / "sample_catalog.pcad.yaml"
    session = Session.open(sample_path)
    control = session.project.sheet("control")
    before = _wire_signature(control)
    issue_signal_sheets(session)
    assert _wire_signature(control) == before

    def _py(cid: str, pid: str) -> float:
        comp = control.component(cid)
        dev = session.catalog.get(comp.library_id)
        return pin_world(comp, resolve_pin(dev, comp, pid))[1]

    assert abs(_py("H1", "X1") - _py("A1", "Q0_1")) <= 0.2
    clear_route_cache()
    routes = route_sheet_wires(control, session.catalog, project=session.project)
    run = next(w for w in control.wires if w.net == "RUN_LT")
    pts = routes[run.id]
    assert max(p.y for p in pts) - min(p.y for p in pts) <= 0.2, pts
    assert _label_covered(session.project, session.catalog) == []
