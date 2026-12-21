"""Facts go in. The engine draws the ladder. The gate rejects the old mess."""

from panelcad.api.session import Session
from panelcad.core.ansi_drafting import ansi_drafting_issues
from panelcad.core.elementary_layout import elementary_layout_issues, issue_elementary, layout_elementary
from panelcad.core.route import component_aabb
from panelcad.examples.scan_ladder_demo import _elementary_facts
from panelcad.render.sheet import pin_world
from panelcad.render.titleblock import working_rect


def _facts() -> Session:
    session = Session.create("Harness", sheet_id="elementary", title="Elementary")
    session.set_title_block(
        company="Demo Controls",
        drawing_number="E-100",
        standard="NEMA/ANSI",
        drawing_style="ladder",
        drawn_by="Demo",
    )
    session.project.sheets[0].page.size = "TABLOID"
    session.project.sheets[0].page.orientation = "landscape"
    _elementary_facts(session)
    return session


def _pin(session, sheet, ref: str) -> tuple[float, float]:
    comp = sheet.component(ref)
    device = session.catalog.get(comp.library_id)
    pin = next((item for item in device.pins if str(item.side) == "left"), device.pins[0])
    return pin_world(comp, pin)


def test_a_piled_elementary_fails_the_gate():
    session = _facts()
    sheet = session.project.sheet("elementary")
    for index, comp in enumerate(sheet.components):
        comp.x = 30.0 + (index % 4) * 18.0
        comp.y = 40.0 + (index % 3) * 8.0
    issues = elementary_layout_issues(session, sheet)
    assert issues, "the old piled elementary must not pass"
    assert any("rung" in item or "wander" in item or "jog" in item or "diagonal" in item or "title" in item for item in issues)


def test_the_engine_issues_a_clean_ladder_from_scrambled_facts():
    session = _facts()
    sheet = session.project.sheet("elementary")
    for comp in sheet.components:
        comp.x, comp.y = 6.0, 6.0
    assert elementary_layout_issues(session, sheet)
    layout_elementary(session, sheet)
    session.number_wires(overwrite=True)
    assert elementary_layout_issues(session, sheet) == []
    assert ansi_drafting_issues(session.project, session.catalog) == []

    _wx, wy, _ww, wh = working_rect(sheet)
    limit = wy + wh - 4.0
    ys = {}
    for comp in sheet.components:
        device = session.catalog.get(comp.library_id)
        box = component_aabb(comp.x, comp.y, device.schematic_width, device.schematic_height)
        assert box[3] <= limit + 0.2, comp.id
        ys[comp.id] = _pin(session, sheet, comp.id)[1]
    assert ys["ES1"] == ys["PB1"] == ys["M1"]
    assert ys["M1-13"] > ys["PB1"]
    assert abs(_pin(session, sheet, "M1-13")[0] - _pin(session, sheet, "PB1")[0]) < 1.0
    assert ys["CR1"] != ys["M1"]
    assert ys["PL1"] not in {ys["M1"], ys["CR1"], ys["M1-33"]}
    assert abs(ys["X1-1"] - ys["M1-33"]) < 1.0
    assert abs(ys["X1-1"] - ys["X1-2"]) < 1.0
    assert abs(ys["X1-2"] - ys["X1-4"]) < 1.0
    assert _pin(session, sheet, "X1-1")[0] < _pin(session, sheet, "X1-4")[0]
    assert _pin(session, sheet, "PB1")[0] < _pin(session, sheet, "M1")[0] < _pin(session, sheet, "OL1")[0]
    assert _pin(session, sheet, "M1-23")[0] < _pin(session, sheet, "CR1")[0]
    assert _pin(session, sheet, "CR1-13")[0] < _pin(session, sheet, "PL1")[0]
    from panelcad.core.ladder import rail_xs

    _left, right = rail_xs(sheet)
    for ref in ("OL1", "CR1", "PL1"):
        assert right - _pin(session, sheet, ref)[0] < 50.0, ref
    assert ys["M1"] < ys["CR1"] < ys["PL1"]


def test_a_two_digit_ocr_mark_stays_unreadable():
    from panelcad.core.elementary_layout import scrub_illegal_wire_numbers

    session = _facts()
    sheet = session.project.sheet("elementary")
    sheet.wires[0].number = "07"
    sheet.wires[0].label = "07"
    assert scrub_illegal_wire_numbers(session) == 1
    assert sheet.wires[0].number == "?"
    assert sheet.wires[0].label == "?"


def test_a_terminal_arch_nest_fails():
    from panelcad.core.models import Point
    from panelcad.render.wiring import wire_ends

    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    wire = session.wire("X1-2.B", "L2", number="302", sheet_id="elementary")
    ax, ay, _aside, bx, by, _bside = wire_ends(sheet, session.catalog, wire, session.project)
    wire.points = [
        Point(x=ax, y=ay - 14),
        Point(x=bx - 30, y=ay - 14),
        Point(x=bx - 30, y=ay + 14),
        Point(x=bx, y=ay + 14),
    ]
    issues = elementary_layout_issues(session, sheet)
    assert any("arches over the terminals" in item for item in issues)


def test_a_coil_left_in_the_middle_fails():
    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    sheet.component("CR1").x = 70.0
    issues = elementary_layout_issues(session, sheet)
    assert any("CR1" in item and "L2" in item for item in issues)


def test_spare_terminals_in_the_gap_fail():
    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    starter = _pin(session, sheet, "M1")[1]
    seal = _pin(session, sheet, "M1-13")[1]
    mid = (starter + seal) / 2.0
    for ref in ("X1-2", "X1-3", "X1-4"):
        comp = sheet.component(ref)
        comp.y = mid - 12.0
    issues = elementary_layout_issues(session, sheet)
    assert any("floats between rungs" in item for item in issues)


def test_a_relay_or_timer_coil_mid_sheet_fails_and_the_engine_parks_it_at_l2():
    """A CR circle and a timer coil are loads. A timer contact is not."""

    session = Session.create("Relay", sheet_id="elementary", title="Elementary")
    session.set_title_block(
        company="Demo Controls",
        drawing_number="E-200",
        standard="NEMA/ANSI",
        drawing_style="ladder",
        drawn_by="Demo",
    )
    session.project.sheets[0].page.size = "TABLOID"
    session.project.sheets[0].page.orientation = "landscape"
    session.project.sheets[0].drawing_style = "ladder"
    session.place("nema.operators.pb_no", ref="PB1", x=40, y=50, snap=False)
    session.place("nema.relays.cr", ref="CR9", x=120, y=50, snap=False)
    session.place("nema.operators.pb_no", ref="PB2", x=40, y=110, snap=False)
    session.place("nema.timers.on_delay", ref="TR1", x=140, y=110, snap=False)
    session.place("nema.timers.contact_notc", ref="TR1-1", x=40, y=170, snap=False)
    session.place("nema.operators.pilot_light", ref="PL1", x=360, y=170, snap=False)
    session.wire("L1", "PB1.3")
    session.wire("PB1.4", "CR9.A1")
    session.wire("CR9.A2", "L2")
    session.wire("L1", "PB2.3")
    session.wire("PB2.4", "TR1.A1")
    session.wire("TR1.A2", "L2")
    session.wire("L1", "TR1-1.3")
    session.wire("TR1-1.4", "PL1.X1")
    session.wire("PL1.X2", "L2")
    sheet = session.project.sheet("elementary")
    issues = elementary_layout_issues(session, sheet)
    assert any("CR9" in item and "L2" in item for item in issues)
    assert any("TR1" in item and "L2" in item for item in issues)
    assert not any("TR1-1" in item and "L2" in item for item in issues)
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == [], elementary_layout_issues(session, sheet)
    from panelcad.core.ladder import rail_xs
    from panelcad.render.sheet import pin_world

    def _right_pin(ref: str) -> float:
        comp = sheet.component(ref)
        device = session.catalog.get(comp.library_id)
        pin = next((item for item in device.pins if str(item.side) == "right"), device.pins[-1])
        return pin_world(comp, pin)[0]

    _left, right = rail_xs(sheet)
    for ref in ("CR9", "TR1", "PL1"):
        assert right - _right_pin(ref) <= 36.0, ref
    assert _pin(session, sheet, "PB1")[0] < _pin(session, sheet, "CR9")[0]
    assert _pin(session, sheet, "PB2")[0] < _pin(session, sheet, "TR1")[0]
    assert _pin(session, sheet, "TR1-1")[0] < _pin(session, sheet, "PL1")[0]


def test_a_rail_wire_is_not_moved_onto_the_primary_pin():
    """FU2.1 already goes to L2, and FU2.2 already carries 101 to H4.

    Facing the rail would put both wires on FU2.2 and tie the primary to L2.
    The return wires on the control rungs are then refused for that new finding.
    """

    session = Session.create("Primary", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    session.place("nema.power.control_transformer", ref="T1", x=100, y=20, snap=False)
    session.place("nema.protection.fuse_10a", ref="FU2", x=70, y=40, snap=False)
    session.place("nema.relays.cr", ref="CR1", x=300, y=160, snap=False)
    session.place("nema.operators.pilot_light", ref="PL1", x=300, y=200, snap=False)
    session.wire("T1.H4", "FU2.2", number="101")
    session.wire("FU2.1", "L2", number="104")
    session.wire("CR1.A2", "L2", number="104")
    session.wire("PL1.X2", "L2", number="104")
    layout_elementary(session, sheet)
    ends = {(wire.frm, wire.to) for wire in sheet.wires}
    assert ("FU2.1", "L2") in ends or ("L2", "FU2.1") in ends
    assert not any("ties the primary" in item for item in elementary_layout_issues(session, sheet))


def test_two_numbers_on_one_net_or_a_primary_on_the_return_cannot_issue():
    session = Session.create("Short", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    sheet.rail_return = "X2"
    session.place("nema.protection.fuse_10a", ref="FU2", x=40, y=40, snap=False)
    session.place("nema.power.control_transformer", ref="T1", x=100, y=40, snap=False)
    session.wire("L1", "FU2.1", number="100", sheet_id=sheet.id)
    session.wire("FU2.2", "T1.H4", number="101", sheet_id=sheet.id)
    session.wire("T1.H4", "X2", number="104", sheet_id=sheet.id)
    text = " ".join(elementary_layout_issues(session, sheet))
    assert "two wire numbers on one net" in text
    assert "ties the primary to X2" in text
    assert issue_elementary(session, sheet, force=True) is False


def test_a_line_through_a_symbol_fails_and_is_not_issued():
    from panelcad.core.elementary_layout import issue_elementary
    from panelcad.core.models import Wire

    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    sheet.wires.append(Wire(id="through", frm="ES1.1", to="ES1.2", number="?"))
    issues = elementary_layout_issues(session, sheet)
    assert any("through connects ES1's own pins" in item for item in issues), issues
    assert issue_elementary(session, sheet, force=True) is False
    assert any(wire.frm == "ES1.1" and wire.to == "ES1.2" for wire in sheet.wires)


def test_a_pin_beside_the_rail_without_a_landing_fails():
    from panelcad.core.elementary_layout import issue_elementary

    session = Session.create("Gap", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    session.project.sheets[0].page.size = "TABLOID"
    session.project.sheets[0].page.orientation = "landscape"
    session.project.sheets[0].drawing_style = "ladder"
    session.place("nema.operators.estop", ref="ES1", x=41, y=80, snap=False)
    session.place("nema.contactors.coil", ref="M1", x=300, y=80, snap=False)
    session.wire("ES1.2", "M1.A1")
    session.wire("M1.A2", "L2")
    sheet = session.project.sheet("elementary")
    issues = elementary_layout_issues(session, sheet)
    assert any("ES1" in item and "does not land on L1" in item for item in issues), issues
    assert issue_elementary(session, sheet, force=True) is True
    assert elementary_layout_issues(session, sheet) == []
    from panelcad.core.ladder import rail_xs

    left, _right = rail_xs(sheet)
    assert _pin(session, sheet, "ES1")[0] - left > 42.0


def test_a_relay_circle_is_a_catalog_coil():
    from panelcad.render.painter import is_control_coil

    session = Session.create("CR")
    device = session.catalog.get("nema.relays.cr")
    assert device.primitives
    assert is_control_coil(device, "nema.relays.cr")
    for library_id in (
        "nema.operators.estop",
        "nema.protection.fuse_10a",
        "nema.operators.pb_nc",
        "nema.operators.pb_no",
        "nema.operators.pilot_light",
        "nema.contactors.aux_no",
        "nema.protection.ol_contact",
        "nema.power.control_transformer",
    ):
        symbol = session.catalog.get(library_id)
        assert symbol.primitives, library_id


def test_a_contacts_only_run_to_l2_fails_and_the_starter_rung_passes():
    session = Session.create("Dead rung", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    session.project.sheets[0].page.size = "TABLOID"
    session.project.sheets[0].page.orientation = "landscape"
    session.project.sheets[0].drawing_style = "ladder"
    session.place("nema.operators.estop", ref="ES1", x=40, y=40, snap=False)
    session.place("nema.operators.pb_nc", ref="PB2", x=80, y=40, snap=False)
    session.place("nema.operators.pb_no", ref="PB1", x=120, y=40, snap=False)
    session.wire("L1", "ES1.1")
    session.wire("ES1.2", "PB2.1")
    session.wire("PB2.2", "PB1.3")
    session.wire("PB1.4", "L2")
    sheet = session.project.sheet("elementary")
    issues = elementary_layout_issues(session, sheet)
    assert any("ES1, PB2, PB1" in item and "no load" in item for item in issues), issues
    from panelcad.core.elementary_layout import issue_elementary

    assert issue_elementary(session, sheet, force=True) is False
    assert any("no load" in item for item in elementary_layout_issues(session, sheet))

    good = _facts()
    good_sheet = good.project.sheet("elementary")
    layout_elementary(good, good_sheet)
    assert elementary_layout_issues(good, good_sheet) == []
    assert _pin(good, good_sheet, "PB2")[0] < _pin(good, good_sheet, "PB1")[0] < _pin(good, good_sheet, "M1")[0]
    assert _pin(good, good_sheet, "M1-13")[0] == _pin(good, good_sheet, "PB1")[0]
    assert _pin(good, good_sheet, "M1-13")[1] > _pin(good, good_sheet, "PB1")[1]


def test_a_fuse_from_rail_to_rail_and_a_terminal_self_short_cannot_issue():
    from panelcad.core.elementary_layout import issue_elementary
    from panelcad.importer.cleanup import remaining_gaps

    session = Session.create("Rail fuse", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheets[0]
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    sheet.rail_hot = "L1"
    sheet.rail_return = "X2"
    session.place("nema.protection.fuse_10a", ref="FU1", x=40, y=40, snap=False)
    session.place("nema.terminals.feed_through", ref="X1-3", x=200, y=40, snap=False)
    session.place("nema.contactors.aux_no", ref="M1-13", x=80, y=80, snap=False)
    session.place("nema.contactors.aux_no", ref="M1-23", x=80, y=120, snap=False)
    session.wire("L1", "FU1.1", number="102")
    session.wire("FU1.2", "X2", number="103")
    session.wire("X1-3.A", "X1-3.B", number="222")
    session.wire("L1", "M1-13.3", number="115")
    session.wire("M1-13.4", "X2", number="106")
    session.wire("L1", "M1-23.3", number="113")
    session.wire("M1-23.4", "X2", number="114")
    issues = elementary_layout_issues(session, sheet)
    text = "\n".join(issues)
    assert "FU1 is a fuse from L1 to X2" in text, issues
    assert "connects X1-3's own pins" in text, issues
    assert "M1-13" in text and "no load" in text
    assert "M1-23" in text and "no load" in text
    assert issue_elementary(session, sheet, force=True) is False
    kinds = {gap["kind"] for gap in remaining_gaps(session)}
    assert {"fuse_rail", "self_wire", "contacts_only"} <= kinds


def test_an_unwired_holding_contact_sits_under_the_start():
    session = Session.create("Seal-in spot", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    session.project.sheets[0].page.size = "TABLOID"
    session.project.sheets[0].page.orientation = "landscape"
    session.project.sheets[0].drawing_style = "ladder"
    session.place("nema.operators.pb_nc", ref="PB2", x=40, y=40, snap=False)
    session.place("nema.operators.pb_no", ref="PB1", x=90, y=40, snap=False)
    session.place("nema.contactors.aux_no", ref="M1-13", x=200, y=40, snap=False)
    session.place("nema.contactors.coil", ref="M1", x=280, y=40, snap=False)
    session.wire("L1", "PB2.1")
    session.wire("PB2.2", "PB1.3")
    session.wire("PB1.4", "M1.A1")
    session.wire("M1.A2", "L2")
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == [], elementary_layout_issues(session, sheet)
    assert abs(_pin(session, sheet, "M1-13")[0] - _pin(session, sheet, "PB1")[0]) < 1.0
    assert _pin(session, sheet, "M1-13")[1] > _pin(session, sheet, "PB1")[1]
    assert not any(wire.frm.startswith("M1-13") or wire.to.startswith("M1-13") for wire in sheet.wires)


def test_a_read_nc_stop_stays_nc():
    from panelcad.importer.ladder_synth import _classify_device_role_and_library

    catalog = Session.create("PB").catalog
    _role, lid, pins = _classify_device_role_and_library(
        "PB2", "pushbutton", "pushbutton", "nema.operators.pb_nc", [], "NEMA/ANSI", catalog
    )
    assert lid == "nema.operators.pb_nc"
    assert pins == ["1", "2"]
    _role, start, _pins = _classify_device_role_and_library(
        "PB2", "pushbutton", "pushbutton", "nema.operators.pb_no", [], "NEMA/ANSI", catalog
    )
    assert start == "nema.operators.pb_no"
    _role, unread, _pins = _classify_device_role_and_library(
        "PB2", "pushbutton", "pushbutton", "", [], "NEMA/ANSI", catalog
    )
    assert unread == "nema.operators.pb_no"


def test_a_read_transformer_tag_is_not_redrawn_as_a_timer():
    from panelcad.importer.ladder_synth import _classify_device_role_and_library

    catalog = Session.create("T").catalog
    _role, lid, pins = _classify_device_role_and_library(
        "T1",
        "transformer",
        "transformer",
        "nema.power.control_transformer",
        ["H1", "H4", "X1", "X2"],
        "NEMA/ANSI",
        catalog,
    )
    assert lid == "nema.power.control_transformer"
    assert "H1" in pins and "X1" in pins
    bare_role, bare_lid, _bare_pins = _classify_device_role_and_library(
        "T1", "", "", "", [], "NEMA/ANSI", catalog
    )
    assert "transformer" in bare_lid
    assert "on_delay" not in bare_lid
    assert not bare_role.startswith("control_block")
    _timer_role, timer_lid, _timer_pins = _classify_device_role_and_library(
        "TR1", "", "", "", [], "NEMA/ANSI", catalog
    )
    assert timer_lid == "nema.timers.on_delay"


def test_a_terminal_on_a_foreign_rung_fails():
    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    _mx, my = _pin(session, sheet, "M1")
    sheet.component("X1-2").y = my + 5.0 - 12.0
    issues = elementary_layout_issues(session, sheet)
    assert any("X1-2" in item and "rung" in item for item in issues)


def test_a_far_fuse_pin_to_the_return_rail_draws_outside_the_body():
    """Phone T1/FU2: FU2.2 faces the transformer; FU2.1 reaches L2 outside the body.

    The channel leaves the pin on its open side and runs under the block.
    """

    session = Session.create("Far pin", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    session.place("nema.protection.fuse_10a", ref="FU1", x=40, y=40, snap=False)
    session.place("nema.power.control_transformer", ref="T1", x=100, y=40, snap=False)
    session.place("nema.protection.fuse_10a", ref="FU2", x=40, y=80, snap=False)
    session.wire("L1", "FU1.1", number="102")
    session.wire("FU1.2", "T1.H1", number="103")
    session.wire("T1.H4", "FU2.2", number="101")
    session.wire("FU2.1", "L2", number="104")
    layout_elementary(session, sheet)
    issues = elementary_layout_issues(session, sheet)
    assert not any("runs through a symbol" in item or "jogs through" in item for item in issues), issues
    ends = {(wire.frm, wire.to) for wire in sheet.wires}
    assert ("FU2.1", "L2") in ends or ("L2", "FU2.1") in ends


def test_transformer_to_far_fuse_pin_runs_through_symbol_and_is_retargeted():
    """Pack geometry: T1.H4→FU2.1 with fuses left of T1 cuts through the fuse body.

    The checker must flag the through-body hop, and layout must retarget onto
    facing FU2.2 (pin 1 stays free for the rail return).
    """

    session = Session.create("Through fuse", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    # Pack-like positions: fuses at x=61, T1 far right.
    session.place("nema.protection.fuse_10a", ref="FU1", x=61, y=42, snap=False)
    session.place("nema.protection.fuse_10a", ref="FU2", x=61, y=62, snap=False)
    session.place("nema.power.control_transformer", ref="T1", x=347, y=37, snap=False)
    session.wire("L1", "FU1.1", number="102")
    session.wire("FU1.2", "T1.H1", number="103")
    bad = session.wire("T1.H4", "FU2.1", number="101")
    # Before layout repair: through-body must be visible to the checker.
    from panelcad.render.wiring import route_sheet_wires
    from panelcad.core.elementary_layout import _crosses_own_body

    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    pts = routes.get(bad.id) or []
    assert pts, "expected a routed path for the through-body hop"
    assert _crosses_own_body(sheet, session.catalog, bad, pts), "T1.H4→FU2.1 must cross FU2"
    assert any("runs through a symbol" in item for item in elementary_layout_issues(session, sheet))

    layout_elementary(session, sheet)
    ends = {(str(w.frm), str(w.to)) for w in sheet.wires} | {(str(w.to), str(w.frm)) for w in sheet.wires}
    assert ("T1.H4", "FU2.2") in ends, ends
    assert ("T1.H4", "FU2.1") not in ends
    # Facing pin alone still leaves the rail-side stub — must not issue.
    assert any("dangling stub" in item for item in elementary_layout_issues(session, sheet))
    # Rail return on the far pin still draws cleanly outside the body.
    session.wire("FU2.1", "L2", number="104")
    layout_elementary(session, sheet)
    issues = elementary_layout_issues(session, sheet)
    assert not any("runs through a symbol" in item for item in issues), issues
    assert not any("dangling stub" in item for item in issues), issues


def test_a_seal_in_that_lands_on_the_coil_sits_under_the_start():
    """Phone M1: M1-13.4 to M1.A1 is the seal-in across the start button."""

    session = Session.create("Seal-in", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    for lib, ref in (
        ("nema.operators.estop", "ES1"),
        ("nema.operators.pb_nc", "PB2"),
        ("nema.operators.pb_no", "PB1"),
        ("nema.contactors.aux_no", "M1-13"),
        ("nema.contactors.coil", "M1"),
        ("nema.protection.ol_contact", "OL1"),
    ):
        session.place(lib, ref=ref, x=40, y=40, snap=False)
    session.wire("L1", "ES1.1", number="102")
    session.wire("ES1.2", "PB2.1", number="105")
    session.wire("PB2.2", "PB1.3", number="106")
    session.wire("PB2.2", "M1-13.3", number="106")
    session.wire("PB1.4", "M1.A1", number="107")
    session.wire("M1-13.4", "M1.A1", number="107")
    session.wire("M1.A2", "OL1.95", number="108")
    session.wire("OL1.96", "L2", number="104")
    layout_elementary(session, sheet)
    issues = elementary_layout_issues(session, sheet)
    assert not any("runs through a symbol" in item for item in issues), issues
    assert abs(sheet.component("M1-13").x - sheet.component("PB1").x) < 1.0


def test_seal_in_stays_on_coil_rung_clear_of_pilot():
    """M1-13 under PB1 must not pack onto the CR1-13→PL1 rung after squeeze."""

    session = _facts()
    sheet = session.project.sheet("elementary")
    for comp in sheet.components:
        comp.x, comp.y = 6.0, 6.0
    layout_elementary(session, sheet)
    assert elementary_layout_issues(session, sheet) == []
    pb1 = sheet.component("PB1")
    m13 = sheet.component("M1-13")
    cr13 = sheet.component("CR1-13")
    pl1 = sheet.component("PL1")
    m13_dev = session.catalog.get(m13.library_id)
    # Parallel with the start on the M1 rung.
    assert abs(m13.x - pb1.x) < 1.0
    assert _pin(session, sheet, "M1-13")[1] > _pin(session, sheet, "PB1")[1]
    assert abs(_pin(session, sheet, "M1-13")[1] - _pin(session, sheet, "M1")[1]) <= 36.0
    # Body clears the pilot series — not visually on CR1-13→PL1.
    m13_bottom = float(m13.y) + float(m13_dev.schematic_height)
    assert float(cr13.y) >= m13_bottom + 3.5, (m13.y, cr13.y, pl1.y)
    assert float(pl1.y) >= m13_bottom + 3.5, (m13.y, cr13.y, pl1.y)
    assert _pin(session, sheet, "CR1-13")[1] > _pin(session, sheet, "M1-13")[1] + 8.0
    # Wire 109 must not run through the "M1-13" tag (preserve squeeze regression).
    assert not any("runs through device label" in item for item in elementary_layout_issues(session, sheet))


def test_wire_through_device_label_is_flagged(monkeypatch):
    """A conductor that crosses another device's tag text must fail the layout gate."""

    from panelcad.core.elementary_layout import _wires_cross_device_labels
    from panelcad.core.ink import text_box
    from panelcad.core.ladder import is_ladder_sheet
    from panelcad.core.models import Point
    from panelcad.render.sheet_labels import place_device_tags
    from panelcad.render import wiring as wiring_mod

    session = _facts()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    assert not any(
        "runs through device label" in item for item in elementary_layout_issues(session, sheet)
    )
    layouts = place_device_tags(
        sheet,
        session.catalog,
        ladder=is_ladder_sheet(sheet, session.project),
        project=session.project,
        sheet_no=1,
    )
    layout = layouts["M1-13"]
    box = text_box(layout[0], layout[1], "M1-13", layout[3], layout[2])
    assert box is not None
    left, top, right, bottom = box
    mid_y = 0.5 * (top + bottom)
    real = wiring_mod.route_sheet_wires

    def _forced(sheet_arg, catalog, project=None):
        routes_map = dict(real(sheet_arg, catalog, project=project))
        # Synthetic hop that is not incident on M1-13 — must still flag the tag hit.
        routes_map["w_label_hit"] = [
            Point(x=left - 4.0, y=mid_y),
            Point(x=right + 4.0, y=mid_y),
        ]
        return routes_map

    monkeypatch.setattr(wiring_mod, "route_sheet_wires", _forced)
    # Ensure the synthetic wire id exists so the checker iterates it.
    from panelcad.core.models import Wire

    sheet.wires.append(Wire(id="w_label_hit", frm="L1", to="L2", number="999"))
    issues = _wires_cross_device_labels(session, sheet, session.catalog)
    assert any("runs through device label M1-13" in item for item in issues), issues


def test_a_fuse_wired_only_to_the_rail_is_not_a_clean_sheet():
    """FU2 to L2, with no transformer on that path, must not issue."""

    session = Session.create("Rail fuse", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sheet = session.project.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    session.place("nema.protection.fuse_10a", ref="FU2", x=80, y=40, snap=False)
    session.place("nema.operators.pilot_light", ref="PL1", x=200, y=80, snap=False)
    session.wire("FU2.1", "L2", number="104")
    session.wire("PL1.X1", "L1", number="102")
    session.wire("PL1.X2", "L2", number="104")
    text = "\n".join(elementary_layout_issues(session, sheet))
    assert "FU2 is wired to L2 with no path through a load" in text
    session.place("nema.power.control_transformer", ref="T1", x=140, y=40, snap=False)
    session.wire("FU2.2", "T1.H4", number="101")
    session.wire("T1.H1", "L1", number="103")
    layout_elementary(session, sheet)
    text = "\n".join(elementary_layout_issues(session, sheet))
    assert "no path through a load" not in text
    assert "ties the primary" not in text
    ends = {(wire.frm, wire.to) for wire in sheet.wires}
    assert ("FU2.1", "L2") in ends or ("L2", "FU2.1") in ends
    assert ("FU2.2", "T1.H4") in ends or ("T1.H4", "FU2.2") in ends


def test_coil_left_mid_sheet_on_overload_rung_fails_elementary_gate():
    """Moving coil M1 mid-sheet while OL1 remains next to L2 must fail _loads_on_the_right."""

    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo

    session = build_scan_ladder_demo()
    sheet = session.project.sheet("elementary")
    assert elementary_layout_issues(session, sheet) == []
    m1 = sheet.component("M1")
    m1.x = 180.0
    issues = elementary_layout_issues(session, sheet)
    assert any("M1 is not next to L2" in item for item in issues), issues


def test_control_transformer_primary_on_rail_and_x1_direct_to_l1_fail_elementary_gate():
    """T1 primary on L1/L2 (directly or through a fuse) and X1 direct to L1 must fail."""

    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo

    # X1 wired straight to L1 without secondary fuse FU3
    s_direct = build_scan_ladder_demo()
    sh = s_direct.project.sheet("elementary")
    sh.components = [c for c in sh.components if c.id != "FU3"]
    sh.wires = [w for w in sh.wires if "FU3" not in str(w.frm) and "FU3" not in str(w.to)]
    s_direct.wire("T1.X1", "L1", number="102", sheet_id="elementary")
    issues = elementary_layout_issues(s_direct, sh)
    assert any("secondary fuse" in item for item in issues), issues

    # Primary H1 wired straight to L1
    s_prim = build_scan_ladder_demo()
    sh_p = s_prim.project.sheet("elementary")
    s_prim.wire("T1.H1", "L1", number="100", sheet_id="elementary")
    issues_p = elementary_layout_issues(s_prim, sh_p)
    assert any("primary" in item.lower() and "L1" in item for item in issues_p), issues_p

    # Primary fuse FU1 landing on control rail L1 instead of off-page
    s_pfuse = build_scan_ladder_demo()
    sh_pf = s_pfuse.project.sheet("elementary")
    for w in sh_pf.wires:
        if "OFF1" in str(w.frm):
            w.frm = "L1"
        elif "OFF1" in str(w.to):
            w.to = "L1"
    issues_pf = elementary_layout_issues(s_pfuse, sh_pf)
    assert any("primary" in item.lower() and "FU1" in item and "L1" in item for item in issues_pf), issues_pf

    # Primary through a circuit breaker (CB1) landing on L1 must fail.
    s_pcb = build_scan_ladder_demo()
    sh_pcb = s_pcb.project.sheet("elementary")
    s_pcb.place("nema.breakers.mcb_1p_16a", ref="CB1", x=60, y=40, snap=False, sheet_id="elementary")
    s_pcb.wire("T1.H2", "CB1.1", number="101", sheet_id="elementary")
    s_pcb.wire("CB1.2", "L1", number="102", sheet_id="elementary")
    issues_pcb = elementary_layout_issues(s_pcb, sh_pcb)
    assert any("primary" in item.lower() and "CB1" in item and "L1" in item for item in issues_pcb), issues_pcb

    # Primary multi-hop through fuse + terminal block landing on L2 must fail.
    s_pmulti = build_scan_ladder_demo()
    sh_pm = s_pmulti.project.sheet("elementary")
    s_pmulti.place("nema.terminals.feed_through", ref="X9-1", x=30, y=40, snap=False, sheet_id="elementary")
    for w in sh_pm.wires:
        if "OFF2" in str(w.frm):
            w.frm = "X9-1.A"
        elif "OFF2" in str(w.to):
            w.to = "X9-1.A"
    s_pmulti.wire("X9-1.B", "L2", number="104", sheet_id="elementary")
    issues_pm = elementary_layout_issues(s_pmulti, sh_pm)
    assert any("primary" in item.lower() and "FU2" in item and "X9-1" in item and "L2" in item for item in issues_pm), issues_pm

    # Secondary X1 wired to L2 (return rail) must fail.
    s_x1_l2 = build_scan_ladder_demo()
    sh_x1_l2 = s_x1_l2.project.sheet("elementary")
    sh_x1_l2.components = [c for c in sh_x1_l2.components if c.id != "FU3"]
    sh_x1_l2.wires = [w for w in sh_x1_l2.wires if "FU3" not in str(w.frm) and "FU3" not in str(w.to)]
    s_x1_l2.wire("T1.X1", "L2", number="104", sheet_id="elementary")
    issues_x1_l2 = elementary_layout_issues(s_x1_l2, sh_x1_l2)
    assert any("X1" in item and "L2" in item for item in issues_x1_l2), issues_x1_l2

    # Secondary X1 reaching L1 only through a terminal block (no fuse/breaker) must fail.
    s_x1_tb = build_scan_ladder_demo()
    sh_x1_tb = s_x1_tb.project.sheet("elementary")
    sh_x1_tb.components = [c for c in sh_x1_tb.components if c.id != "FU3"]
    sh_x1_tb.wires = [w for w in sh_x1_tb.wires if "FU3" not in str(w.frm) and "FU3" not in str(w.to)]
    s_x1_tb.place("nema.terminals.feed_through", ref="X9-2", x=180, y=50, snap=False, sheet_id="elementary")
    s_x1_tb.wire("T1.X1", "X9-2.A", number="100", sheet_id="elementary")
    s_x1_tb.wire("X9-2.B", "L1", number="102", sheet_id="elementary")
    issues_x1_tb = elementary_layout_issues(s_x1_tb, sh_x1_tb)
    assert any("X1" in item and "X9-2" in item and "secondary fuse or breaker" in item for item in issues_x1_tb), issues_x1_tb

    # Secondary X1 wired straight to a load (bypassing fuse/breaker) must fail.
    s_x1_load = build_scan_ladder_demo()
    sh_x1_load = s_x1_load.project.sheet("elementary")
    sh_x1_load.components = [c for c in sh_x1_load.components if c.id != "FU3"]
    sh_x1_load.wires = [w for w in sh_x1_load.wires if "FU3" not in str(w.frm) and "FU3" not in str(w.to)]
    s_x1_load.wire("T1.X1", "CR1.A1", number="109", sheet_id="elementary")
    issues_x1_load = elementary_layout_issues(s_x1_load, sh_x1_load)
    assert any("X1" in item and "secondary fuse or breaker" in item for item in issues_x1_load), issues_x1_load

    # Secondary X1 through a 1P circuit breaker (CB3) to L1 is valid OCPD protection.
    s_x1_cb = build_scan_ladder_demo()
    sh_x1_cb = s_x1_cb.project.sheet("elementary")
    sh_x1_cb.components = [c for c in sh_x1_cb.components if c.id != "FU3"]
    sh_x1_cb.wires = [w for w in sh_x1_cb.wires if "FU3" not in str(w.frm) and "FU3" not in str(w.to)]
    s_x1_cb.place("nema.breakers.mcb_1p_16a", ref="CB3", x=180, y=50, snap=False, sheet_id="elementary")
    s_x1_cb.wire("T1.X1", "CB3.1", number="100", sheet_id="elementary")
    s_x1_cb.wire("CB3.2", "L1", number="102", sheet_id="elementary")
    from panelcad.importer.electrical_rules import validate_transformer_control_rules

    assert validate_transformer_control_rules(sh_x1_cb) == []


def test_transformer_top_tag_keeps_extra_clearance_below_working_rect() -> None:
    """_place_power reserves +2.5 mm extra top clearance so T1's tag never clips the sheet border."""

    from panelcad.core.ink import TAG_DY, TAG_SIZE, TEXT_ASCENT
    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
    from panelcad.render.titleblock import working_rect

    session = build_scan_ladder_demo()
    sheet = session.project.sheet("elementary")
    layout_elementary(session, sheet)
    t1 = sheet.component("T1")
    _wx, wy, _ww, _wh = working_rect(sheet)
    tag_top = float(t1.y) - float(TAG_DY) - float(TAG_SIZE) * float(TEXT_ASCENT)
    assert tag_top >= float(wy) + 2.5 - 1e-6, (t1.y, wy, tag_top)


def test_device_label_overlapping_adjacent_symbol_body_fails_elementary_gate() -> None:
    """Issued Demo Controls must keep PL1's tag clear of CR1's body, and squeezing them must fail."""

    from panelcad.core.ink import text_box
    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
    from panelcad.render.sheet_labels import place_device_tags

    session = build_scan_ladder_demo()
    sheet = session.project.sheet("elementary")
    assert elementary_layout_issues(session, sheet) == []

    cr1 = sheet.component("CR1")
    cr1_dev = session.catalog.get(cr1.library_id)
    cr1_bot = float(cr1.y) + float(cr1_dev.schematic_height)
    tags = place_device_tags(sheet, session.catalog, ladder=True, project=session.project, sheet_no=1)
    pl1_tag = tags["PL1"]
    pl1_tbox = text_box(pl1_tag[0], pl1_tag[1], "PL1", pl1_tag[3], pl1_tag[2])
    assert pl1_tbox is not None
    assert pl1_tbox[1] >= cr1_bot - 0.1, (cr1_bot, pl1_tbox)

    # Shoving CR1 down so PL1's tag sits inside CR1's body must fail the elementary gate.
    cr1.y = float(sheet.component("PL1").y) - float(cr1_dev.schematic_height) + 0.1
    issues = elementary_layout_issues(session, sheet)
    assert any("device label PL1 overlaps CR1" in item for item in issues), issues


def test_contact_right_of_leftmost_load_fails_elementary_gate() -> None:
    """A contact sitting between M1 and OL1 or right of PL1 must fail _loads_on_the_right."""

    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo

    # Contact moved immediately right of PL1 (just past PL1's left edge / right pin)
    s1 = build_scan_ladder_demo()
    sh1 = s1.project.sheet("elementary")
    sh1.component("CR1-13").x = float(sh1.component("PL1").x) + 24.2
    issues1 = elementary_layout_issues(s1, sh1)
    assert any("CR1-13 sits to the right of the coil" in item for item in issues1), issues1

    # Contact moved between M1 (leftmost load) and OL1 (rightmost load)
    s2 = build_scan_ladder_demo()
    sh2 = s2.project.sheet("elementary")
    sh2.component("PB1").x = float(sh2.component("M1").x) + 30.0
    issues2 = elementary_layout_issues(s2, sh2)
    assert any("PB1 sits to the right of the coil" in item for item in issues2), issues2


def test_wire_through_terminal_body_fails_and_series_terminals_stay_broken_segments() -> None:
    """Any wire passing through a terminal box (foreign or own) must fail; series stays pin-to-pin."""

    from panelcad.core.models import Point
    from panelcad.core.route import path_hits_obstacles
    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
    from panelcad.render.wiring import _body_interior, component_obstacle, route_sheet_wires, wire_ends

    # 1. Issued Demo Controls must have zero wires crossing any symbol body (terminals included).
    s = build_scan_ladder_demo()
    sh = s.project.sheet("elementary")
    assert elementary_layout_issues(s, sh) == []
    routes = route_sheet_wires(sh, s.catalog, project=s.project)
    for w in sh.wires:
        pts = routes[w.id]
        ends = {str(w.frm).split(".")[0], str(w.to).split(".")[0]}
        for comp in sh.components:
            if "offpage" in comp.library_id.lower():
                continue
            if comp.id in ends:
                rect = _body_interior(component_obstacle(sh, s.catalog, comp, pad=0.0))
                assert not path_hits_obstacles(pts, [rect], skip_ends=False), (w.id, comp.id, pts)
            else:
                rect = component_obstacle(sh, s.catalog, comp)
                assert not path_hits_obstacles(pts, [rect], skip_ends=False), (w.id, comp.id, pts)

    # 2. Forcing a straight horizontal wire through a foreign terminal box (X1-1.B -> L2 through X1-2..X1-4) must fail.
    s_foreign = build_scan_ladder_demo()
    sh_f = s_foreign.project.sheet("elementary")
    w_rail = s_foreign.wire("X1-1.B", "L2", number="301", sheet_id="elementary")
    ax, ay, _as, bx, by, _bs = wire_ends(sh_f, s_foreign.catalog, w_rail, s_foreign.project)
    w_rail.points = [Point(x=(ax + bx) * 0.5, y=ay)]
    issues_f = elementary_layout_issues(s_foreign, sh_f)
    assert any(f"{w_rail.id} runs through a symbol" in item for item in issues_f), issues_f

    # 3. Forcing a straight horizontal jumper through its own terminal box (X1-2.A -> X1-3.A through X1-2) must fail.
    s_own = build_scan_ladder_demo()
    sh_o = s_own.project.sheet("elementary")
    w_jmp = s_own.wire("X1-2.A", "X1-3.A", number="202", sheet_id="elementary")
    ax, ay, _as, bx, by, _bs = wire_ends(sh_o, s_own.catalog, w_jmp, s_own.project)
    w_jmp.points = [Point(x=(ax + bx) * 0.5, y=ay)]
    issues_o = elementary_layout_issues(s_own, sh_o)
    assert any(f"{w_jmp.id} runs through a symbol" in item for item in issues_o), issues_o

    # 4. Terminals wired in series on a rung must draw as broken horizontal segments ending on pins.
    s_ser = Session.create("Series terminals", sheet_id="elementary", title="Elementary")
    s_ser.set_title_block(standard="NEMA/ANSI", drawing_style="ladder", coil_style="circle", drawn_by="Demo")
    sh_ser = s_ser.project.sheet("elementary")
    sh_ser.page.size = "TABLOID"
    sh_ser.page.orientation = "landscape"
    sh_ser.drawing_style = "ladder"
    s_ser.place("nema.operators.pb_no", ref="PB1", x=0, y=0, snap=False)
    s_ser.place("nema.contactors.coil", ref="M1", x=0, y=0, snap=False)
    s_ser.place("nema.contactors.aux_no", ref="M1-13", x=0, y=0, snap=False)
    for tag in ("X1-1", "X1-2", "X1-3"):
        s_ser.place("iec.terminals.phoenix_ut_2p5", ref=tag, x=0, y=0, snap=False)
    s_ser.wire("L1", "PB1.3", number="102")
    s_ser.wire("PB1.4", "M1.A1", number="105")
    s_ser.wire("M1.A2", "L2", number="104")
    s_ser.wire("L1", "M1-13.3", number="102")
    s_ser.wire("M1-13.4", "X1-1.A", number="201")
    w_s1 = s_ser.wire("X1-1.B", "X1-2.A", number="202")
    w_s2 = s_ser.wire("X1-2.B", "X1-3.A", number="203")
    w_s3 = s_ser.wire("X1-3.B", "L2", number="204")
    layout_elementary(s_ser, sh_ser)
    assert elementary_layout_issues(s_ser, sh_ser) == []
    ser_routes = route_sheet_wires(sh_ser, s_ser.catalog, project=s_ser.project)
    for w in (w_s1, w_s2, w_s3):
        pts = ser_routes[w.id]
        assert len(pts) == 2 and abs(pts[0].y - pts[1].y) < 0.1, (w.id, pts)


def test_device_tag_within_1mm_or_off_own_symbol_fails_elementary_gate() -> None:
    """Device tags must stay >= 1 mm clear of other bodies and anchored cleanly over their own symbol."""

    from panelcad.core.ink import symbol_ink_box, text_box
    from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
    from panelcad.render.label_avoid import resolve_labels

    s = build_scan_ladder_demo()
    sh = s.project.sheet("elementary")
    assert elementary_layout_issues(s, sh) == []

    # Clean PL1 tag sits centered directly above PL1's drawn lamp circle, far clear of CR1.
    res = resolve_labels(s.project, s.catalog, sh, ladder=True, sheet_no=1)
    pl1 = sh.component("PL1")
    cr1 = sh.component("CR1")
    pl1_ink = symbol_ink_box(pl1, s.catalog.get(pl1.library_id))
    cr1_dev = s.catalog.get(cr1.library_id)
    cr1_bot = float(cr1.y) + float(cr1_dev.schematic_height)
    pl1_tag = res.tags["PL1"]
    pl1_box = text_box(pl1_tag[0], pl1_tag[1], "PL1", pl1_tag[3], pl1_tag[2])
    assert pl1_box is not None
    assert 1.0 <= pl1_ink[1] - pl1_box[3] <= 4.0, (pl1_ink, pl1_box)
    assert pl1_box[1] - cr1_bot >= 4.0, (cr1_bot, pl1_box)
    assert abs((pl1_box[0] + pl1_box[2]) * 0.5 - (pl1_ink[0] + pl1_ink[2]) * 0.5) < 0.5

    # 1. Tag within 1 mm of another symbol's body (0.5 mm clear, not overlapping) must fail.
    s_close = build_scan_ladder_demo()
    sh_c = s_close.project.sheet("elementary")
    cr1_c = sh_c.component("CR1")
    cr1_c_dev = s_close.catalog.get(cr1_c.library_id)
    cr1_c.y = pl1_box[1] - 0.5 - float(cr1_c_dev.schematic_height)
    issues_c = elementary_layout_issues(s_close, sh_c)
    assert any("PL1" in item and ("within 1 mm" in item or "overlaps CR1" in item) for item in issues_c), issues_c

    # 2. Tag floating off its own symbol (up toward CR1, closer to CR1 than PL1) must fail.
    s_float = build_scan_ladder_demo()
    sh_fl = s_float.project.sheet("elementary")
    sh_fl.component("PL1").properties["ref_dy"] = -4.5
    issues_fl = elementary_layout_issues(s_float, sh_fl)
    assert any("PL1" in item and ("closer to CR1" in item or "placed off its own symbol" in item) for item in issues_fl), issues_fl

    # 3. Tag shifted horizontally off its own symbol must fail.
    s_off = build_scan_ladder_demo()
    sh_of = s_off.project.sheet("elementary")
    sh_of.component("PL1").properties["ref_dx"] = -25.0
    issues_of = elementary_layout_issues(s_off, sh_of)
    assert any("PL1" in item and "placed off its own symbol" in item for item in issues_of), issues_of


def test_redundant_closed_loop_wire_cycle_fails_gate() -> None:
    """A 3-pin closed wire cycle (looping jumper triangle) on a ladder node must fail the gate."""

    from panelcad.examples.xref_demo import build_nema_seal_in

    s = build_nema_seal_in()
    sh = s.project.sheet("control")
    layout_elementary(s, sh)
    assert elementary_layout_issues(s, sh) == []
    # Add redundant PB1.2 -> M1-13.3 on top of existing PB1.2 -> PB2.3 and PB2.3 -> M1-13.3.
    s.wire("PB1.2", "M1-13.3", number="102", sheet_id="control")
    issues = elementary_layout_issues(s, sh)
    assert any("redundant closed-loop wire cycle" in item for item in issues), issues

