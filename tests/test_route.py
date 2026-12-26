from panelcad import Session
from panelcad.core.route import coincident_run_length, path_hits_obstacles, set_run_channel
from panelcad.core.geometry import Point, point_to_segment_dist
from panelcad.render.sheet import iter_wire_points
from panelcad.render.wiring import component_obstacle, sheet_obstacles


def test_rails_alone_do_not_cut_through_a_symbol():
    """L1/L2 on a power sheet is not a ladder. The wire goes around the part."""

    s = Session.create("Power rails")
    s.set_title_block(rails="L1/L2")
    s.place("iec.operators.pb_no", ref="S1", x=30, y=40)
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=40)
    blocker = s.place("iec.relays.k_4co_24vdc", ref="K1", x=100, y=28)
    s.wire("S1.14", "H1.X1", net="RUN")
    pts = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    for a, b in zip(pts, pts[1:]):
        assert abs(a.x - b.x) < 0.8 or abs(a.y - b.y) < 0.8
    box = component_obstacle(s.sheet(), s.catalog, blocker)
    assert not path_hits_obstacles(pts, [box])


def test_stored_diagonal_midpoint_is_replaced():
    s = Session.create("Diagonal")
    s.place("iec.operators.pb_no", ref="S1", x=40, y=40)
    s.place("iec.operators.pilot_light", ref="H1", x=180, y=110)
    s.wire("S1.14", "H1.X1")
    wire = s.sheet().wires[0]
    ends = iter_wire_points(s.sheet(), s.catalog, wire)
    ax, ay, bx, by = ends[0].x, ends[0].y, ends[-1].x, ends[-1].y
    s.set_wire_route(wire.id, [{"x": (ax + bx) / 2.0, "y": (ay + by) / 2.0}])
    assert wire.points == []
    pts = iter_wire_points(s.sheet(), s.catalog, wire)
    for a, b in zip(pts, pts[1:]):
        assert abs(a.x - b.x) < 0.8 or abs(a.y - b.y) < 0.8, (a, b)


def test_wire_goes_around_middle_device():
    s = Session.create("Route")
    s.place("iec.operators.pb_no", ref="S1", x=30, y=40)
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=40)
    blocker = s.place("iec.relays.k_4co_24vdc", ref="K1", x=100, y=28)
    s.wire("S1.14", "H1.X1", net="RUN")
    wire = s.sheet().wires[0]
    pts = iter_wire_points(s.sheet(), s.catalog, wire)
    assert len(pts) >= 2
    assert len(pts) <= 8
    box = component_obstacle(s.sheet(), s.catalog, blocker)
    assert not path_hits_obstacles(pts, [box])


def test_title_block_is_an_obstacle():
    s = Session.create("Title")
    pw, ph = s.sheet().page.dimensions()
    s.place("iec.operators.pb_no", ref="S1", x=40, y=ph - 80)
    s.place("iec.operators.pilot_light", ref="H1", x=220, y=ph - 80)
    s.wire("S1.14", "H1.X1")
    pts = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    obstacles = sheet_obstacles(s.sheet(), s.catalog, skip={"S1", "H1"})
    title = obstacles[-1]
    assert title[3] > title[1]
    assert not path_hits_obstacles(pts, [title])


def test_wire_does_not_loop_around_its_own_symbol():
    s = Session.create("Self")
    s.place("iec.relays.k_4co_24vdc", ref="K1", x=40, y=40)
    s.place("iec.drives.vfd_1k5", ref="U1", x=140, y=36)
    s.wire("K1.14", "U1.DI1", net="EN")
    pts = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    assert len(pts) <= 8
    length = sum(abs(a.x - b.x) + abs(a.y - b.y) for a, b in zip(pts, pts[1:]))
    assert length < 250
    box = component_obstacle(s.sheet(), s.catalog, s.sheet().component("K1"))
    assert not path_hits_obstacles(pts, [box])
    u1 = component_obstacle(s.sheet(), s.catalog, s.sheet().component("U1"))
    assert not path_hits_obstacles(pts, [u1])


def test_stacked_power_pins_stay_local():
    """Fuse under a disconnect must not route over the top of the page."""
    s = Session.create("Power")
    s.place("iec.protection.disconnect_3p", ref="Q1", x=30, y=22)
    s.place("iec.protection.fuse_10a", ref="F1A", x=22, y=80)
    s.place("iec.protection.fuse_10a", ref="F1B", x=40, y=80)
    s.place("iec.protection.fuse_10a", ref="F1C", x=58, y=80)
    s.wire("Q1.2", "F1A.1", net="L1")
    s.wire("Q1.4", "F1B.1", net="L2")
    s.wire("Q1.6", "F1C.1", net="L3")
    for w in s.sheet().wires:
        pts = iter_wire_points(s.sheet(), s.catalog, w)
        ys = [p.y for p in pts]
        assert max(ys) < 90
        assert min(ys) > 50


def test_naive_clear_path_stays_simple():
    s = Session.create("Clear")
    s.place("iec.operators.pb_no", ref="S1", x=40, y=40)
    s.place("iec.operators.pilot_light", ref="H1", x=120, y=40)
    s.wire("S1.14", "H1.X1")
    pts = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    assert 2 <= len(pts) <= 8


def _interior_segs(pts):
    segs = list(zip(pts, pts[1:]))
    if len(segs) >= 3:
        segs = segs[1:-1]
    return {
        (round(a.x, 1), round(a.y, 1), round(b.x, 1), round(b.y, 1))
        for a, b in segs
    }


def test_set_run_channel_pulls_horizontal_keep_pins():
    pts = [
        Point(x=0, y=10),
        Point(x=8, y=10),
        Point(x=80, y=10),
        Point(x=90, y=10),
    ]
    out = set_run_channel(pts, 1, "h", 22)
    assert abs(out[0].y - 10) < 0.2
    assert abs(out[-1].y - 10) < 0.2
    ys = [p.y for p in out[1:-1]]
    assert any(abs(y - 22) < 0.8 for y in ys)


def test_parallel_runs_pulled_apart_even_without_shared_pin():
    """Two side-by-side nets on the same row must not share one horizontal."""

    s = Session.create("Pull")
    s.place("iec.operators.pb_no", ref="S1", x=40, y=40)
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=40)
    s.place("iec.operators.pb_no", ref="S2", x=40, y=40)
    s.place("iec.operators.pilot_light", ref="H2", x=200, y=40)
    s.wire("S1.14", "H1.X1", net="A")
    s.wire("S2.14", "H2.X1", net="B")
    p1 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    p2 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[1])
    assert coincident_run_length(p1, p2) < 8.0, (p1, p2, coincident_run_length(p1, p2))


def test_wires_may_cross():
    s = Session.create("Cross")
    s.place("iec.operators.pb_no", ref="S1", x=30, y=80)
    s.place("iec.operators.pilot_light", ref="H1", x=200, y=80)
    s.place("iec.operators.pb_no", ref="S2", x=110, y=20)
    s.place("iec.operators.pilot_light", ref="H2", x=110, y=150)
    s.wire("S1.14", "H1.X1", net="H")
    s.wire("S2.14", "H2.X1", net="V")
    p1 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    p2 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[1])
    assert coincident_run_length(p1, p2) < 8.0
    assert len(p1) <= 10
    assert len(p2) <= 10


def _retraces(pts) -> list[tuple[str, float]]:
    hits = []
    for index, (start, end) in enumerate(zip(pts, pts[1:])):
        for left, right in list(zip(pts, pts[1:]))[index + 1 :]:
            if abs(start.y - end.y) <= 0.4 and abs(left.y - right.y) <= 0.4 and abs(start.y - left.y) <= 0.4:
                a0, a1 = sorted((start.x, end.x))
                b0, b1 = sorted((left.x, right.x))
                share = min(a1, b1) - max(a0, b0)
                if share > 0.8:
                    hits.append(("H", share))
            if abs(start.x - end.x) <= 0.4 and abs(left.x - right.x) <= 0.4 and abs(start.x - left.x) <= 0.4:
                a0, a1 = sorted((start.y, end.y))
                b0, b1 = sorted((left.y, right.y))
                share = min(a1, b1) - max(a0, b0)
                if share > 0.8:
                    hits.append(("V", share))
    return hits


def test_short_drop_does_not_stroke_the_lead_twice():
    """A bottom pin a few millimetres from the next top pin leaves once.

    A 6 mm stub used to run past the other pin and come back, so the lead was drawn twice.
    """

    s = Session.create("Short drop")
    s.place("iec.protection.disconnect_3p", ref="Q1", x=40, y=20, snap=False)
    s.place("iec.protection.fuse_10a", ref="F1A", x=29, y=76, rotation=90, snap=False)
    s.place("iec.protection.fuse_10a", ref="F1B", x=66, y=76, rotation=90, snap=False)
    s.place("iec.protection.fuse_10a", ref="F1C", x=110, y=76, rotation=90, snap=False)
    s.wire("Q1.2", "F1A.1", number="L1")
    s.wire("Q1.4", "F1B.1", number="L2")
    s.wire("Q1.6", "F1C.1", number="L3")
    for wire in s.sheet().wires:
        pts = iter_wire_points(s.sheet(), s.catalog, wire)
        assert _retraces(pts) == [], (wire.frm, wire.to, pts)
        assert abs(pts[0].y - pts[1].y) > 0.5 or abs(pts[0].x - pts[1].x) > 0.5


def test_return_keeps_its_own_lane_beside_phase_leads():
    """Motor leads stay 4 mm apart. A return and an enable do not sit in that gap."""

    s = Session.create("Phase lanes")
    s.place("iec.drives.vfd_1k5", ref="U1", x=52, y=156, snap=False)
    s.place("iec.loads.motor_3ph", ref="M1", x=150, y=178, snap=False)
    s.place("iec.relays.k_4co_24vdc", ref="K1", x=150, y=108, snap=False)
    s.place("iec.power.psu_24v_5a", ref="G1", x=248, y=138, snap=False)
    s.wire("U1.U", "M1.U1", number="201")
    s.wire("U1.V", "M1.V1", number="202")
    s.wire("U1.W", "M1.W1", number="203")
    s.wire("K1.14", "U1.DI1", number="204")
    s.wire("U1.COM", "G1.minus", number="0V")
    sheet = s.sheet()
    routes = {
        wire.number: iter_wire_points(sheet, s.catalog, wire) for wire in sheet.wires
    }
    for number, pts in routes.items():
        assert _retraces(pts) == [], (number, pts)
    crowded = _parallel_closer_than(routes, gap=2.0, share=8.0)
    assert crowded == [], crowded


def _parallel_closer_than(routes: dict, *, gap: float, share: float) -> list[str]:
    segs = []
    for number, pts in routes.items():
        for start, end in zip(pts, pts[1:]):
            segs.append((str(number), start.x, start.y, end.x, end.y))
    hits = []
    for index, (num_a, ax, ay, bx, by) in enumerate(segs):
        for num_b, cx, cy, dx, dy in segs[index + 1 :]:
            if num_a == num_b:
                continue
            if abs(ay - by) <= 0.4 and abs(cy - dy) <= 0.4 and abs(ay - cy) < gap:
                a0, a1 = sorted((ax, bx))
                b0, b1 = sorted((cx, dx))
                span = min(a1, b1) - max(a0, b0)
                if span > share:
                    hits.append(f"H {num_a}/{num_b} dy={abs(ay - cy):.2f} share={span:.1f}")
            if abs(ax - bx) <= 0.4 and abs(cx - dx) <= 0.4 and abs(ax - cx) < gap:
                a0, a1 = sorted((ay, by))
                b0, b1 = sorted((cy, dy))
                span = min(a1, b1) - max(a0, b0)
                if span > share:
                    hits.append(f"V {num_a}/{num_b} dx={abs(ax - cx):.2f} share={span:.1f}")
    return hits


def test_near_parallel_wires_do_not_stack():
    s = Session.create("Chan")
    s.place("iec.operators.pb_no", ref="START", x=40, y=80)
    s.place("iec.protection.fuse_10a", ref="FU1", x=40, y=20)
    s.place("iec.contactors.coil", ref="K1", x=180, y=70)
    s.wire("FU1.2", "K1.A1", net="L1")
    s.wire("START.14", "K1.A1", net="L1")
    p1 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[0])
    p2 = iter_wire_points(s.sheet(), s.catalog, s.sheet().wires[1])
    shared = _interior_segs(p1) & _interior_segs(p2)
    assert not shared, shared


def test_two_wires_to_same_pin_use_different_channels():
    s = Session.create("Overlap")
    s.place("iec.operators.pb_nc", ref="STOP", x=40, y=80)
    s.place("iec.operators.pb_no", ref="START", x=110, y=80)
    s.place("iec.contactors.coil", ref="K1", x=180, y=70)
    s.place("iec.contactors.aux_no", ref="K13", x=110, y=110)
    s.place("iec.protection.fuse_10a", ref="FU1", x=40, y=20)
    s.wire("FU1.2", "STOP.11", net="L1")
    s.wire("STOP.12", "START.13", net="L1")
    s.wire("START.14", "K1.A1", net="L1")
    s.wire("K13.13", "START.13", net="L1")
    s.cleanup()
    sheet = s.sheet()
    hold = next(w for w in sheet.wires if w.frm.startswith("K13.") or w.to.startswith("K13."))
    series = next(w for w in sheet.wires if "START.14" in (w.frm, w.to) and "K1.A1" in (w.frm, w.to))
    hold_pts = iter_wire_points(sheet, s.catalog, hold)
    series_pts = iter_wire_points(sheet, s.catalog, series)
    shared = _interior_segs(hold_pts) & _interior_segs(series_pts)
    assert not shared, shared


def test_a_nudge_does_not_land_on_another_wire_number():
    """Pulling 105 off its neighbour must not drop it onto 104.

    Half a millimetre of shared channel is enough to count. The old check
    ignored anything shorter than 8 mm, so 7.3 mm on x=47 was accepted.
    """

    from panelcad.core.route import shared_lane_length
    from panelcad.examples.field_cables import build_plc_hoa_analog_sample
    from panelcad.render.wiring import route_sheet_wires

    session = build_plc_hoa_analog_sample()
    session.cleanup("main")
    sheet = session.project.sheet("main")
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    wire_104 = next(wire for wire in sheet.wires if wire.number == "104")
    wire_105 = next(wire for wire in sheet.wires if wire.number == "105")
    shared = shared_lane_length(routes[wire_105.id], [routes[wire_104.id]], min_len=0.5)
    assert shared <= 0.5, (shared, routes[wire_105.id])


def test_moving_off_a_lane_does_not_cut_the_start_contact():
    """A detour that would bridge S1's NO contact is refused. The wire goes around."""

    from pathlib import Path

    from panelcad.render.wiring import route_sheet_wires

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    session.cleanup("control")
    sheet = session.project.sheet("control")
    wire = next(item for item in sheet.wires if item.net == "START")
    pts = route_sheet_wires(sheet, session.catalog, project=session.project)[wire.id]
    box = component_obstacle(sheet, session.catalog, sheet.component("S1"))
    assert not path_hits_obstacles(pts, [box], skip_ends=True), pts


def test_routing_time_stays_near_the_plain_router():
    """Lane repair is a detour for the wires that overlap, not a second search of the sheet."""

    import statistics
    import time

    from panelcad.examples.field_cables import build_reversing_motor_sample
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    reversing = build_reversing_motor_sample()

    def median(route) -> float:
        samples = []
        for _ in range(5):
            clear_route_cache()
            started = time.perf_counter()
            route()
            samples.append(time.perf_counter() - started)
        return statistics.median(samples)

    reversing_s = median(
        lambda: [
            route_sheet_wires(sheet, reversing.catalog, project=reversing.project)
            for sheet in reversing.project.sheets
            if sheet.wires
        ]
    )
    # A full extra grid search was about 0.69 s on this sheet.
    assert reversing_s < 0.45, reversing_s


def test_manhattan_route_zero_gap_facing_pins_no_backtrack():
    """Touching top/bottom facing pins must not overshoot into backtracking spikes."""

    from panelcad.core.geometry import manhattan_route

    pts = manhattan_route(48.0, 205.0, "bottom", 50.5, 205.0, "top", stub=6.0)
    assert [(p.x, p.y) for p in pts] == [(48.0, 205.0), (50.5, 205.0)]
    pts_rev = manhattan_route(50.5, 205.0, "top", 48.0, 205.0, "bottom", stub=6.0)
    assert [(p.x, p.y) for p in pts_rev] == [(50.5, 205.0), (48.0, 205.0)]


def _apply_legacy_dol_control_coords(control) -> None:
    """Restore pre-signal-flow f4088b1 coordinates to exercise awkward-placement routing."""
    legacy = {
        "G1": (40.0, 25.0),
        "S0": (120.0, 30.0),
        "S2": (160.0, 30.0),
        "S1": (200.0, 30.0),
        "H1": (250.0, 30.0),
        "A1": (120.0, 100.0),
        "P1": (250.0, 110.0),
        "H2": (295.0, 30.0),
    }
    for cid, (x, y) in legacy.items():
        comp = control.component(cid)
        comp.x = x
        comp.y = y
        comp.mirror = False
    for wire in control.wires:
        wire.points = []


def test_dol_starter_power_and_control_routes_have_no_hairpins_or_backtracks():
    """dol_starter power drops are straight and control w16 exits without a stub hairpin."""

    from pathlib import Path

    from panelcad.core.route import _clean_ortho_points
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")

    power = session.project.sheet("power")
    clear_route_cache()
    p_routes = route_sheet_wires(power, session.catalog, project=session.project)
    for wid in ("w7", "w8", "w9"):
        pts = p_routes[wid]
        ys = [p.y for p in pts]
        assert ys == sorted(ys), (wid, pts)
        assert ys[-1] - ys[0] >= 3.0, (wid, pts)
        assert max(p.x for p in pts) - min(p.x for p in pts) <= 1e-3, (wid, pts)

    control = session.project.sheet("control")
    clear_route_cache()
    c_routes = route_sheet_wires(control, session.catalog, project=session.project)
    w16 = _clean_ortho_points(c_routes["w16"])
    assert len(w16) <= 8, w16
    for a, b in zip(w16, w16[1:]):
        assert abs(a.x - b.x) <= 1e-3 or abs(a.y - b.y) <= 1e-3, w16
    # First bend leaves H1.X2 vertically without folding back left parallel to the stub.
    assert w16[1].x > w16[0].x and abs(w16[2].x - w16[1].x) <= 1e-3, w16
    # Verify no wire on control has a 180-degree hairpin reversal.
    for wid, pts in c_routes.items():
        for a, b, c in zip(pts, pts[1:], pts[2:]):
            dx1, dy1 = b.x - a.x, b.y - a.y
            dx2, dy2 = c.x - b.x, c.y - b.y
            if abs(dx1) + abs(dy1) > 1e-3 and abs(dx2) + abs(dy2) > 1e-3:
                dot = dx1 * dx2 + dy1 * dy2
                assert dot >= -1e-3 or (abs(dx1 * dy2 - dy1 * dx2) > 1e-3), (wid, pts)


def test_control_return_exit_above_target_has_no_stub_hairpin():
    """When H1 sits above A1/G1 (legacy f4088b1 layout), w16 still exits up without a hairpin."""

    from pathlib import Path

    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    control = session.project.sheet("control")
    _apply_legacy_dol_control_coords(control)
    clear_route_cache()
    c_routes = route_sheet_wires(control, session.catalog, project=session.project)
    w16 = c_routes["w16"]
    assert len(w16) <= 8, w16
    for a, b in zip(w16, w16[1:]):
        assert abs(a.x - b.x) <= 1e-3 or abs(a.y - b.y) <= 1e-3, w16
    assert w16[1].x > w16[0].x and abs(w16[2].x - w16[1].x) <= 1e-3 and w16[2].y < w16[1].y, w16


def test_pull_path_separates_wide_overlap_without_collinear_share():
    """pull_path must nudge segments in the (ALIGN, LANE_GAP) wide-overlap band,
    not reject every candidate because collinear shared_lane_length is already 0,
    and still refuse landing on another foreign wire."""

    from panelcad.core.route import LANE_GAP, needs_separation, pull_path, shared_lane_length

    prior_a = [Point(x=10.0, y=10.0), Point(x=10.0, y=60.0)]
    prior_b = [Point(x=13.5, y=10.0), Point(x=13.5, y=60.0)]
    # Candidate vertical at x=11.0 is 1.0 mm from prior_a (ALIGN < 1.0 < LANE_GAP):
    # collinear share is 0.0, yet needs_separation is True. Stepping +2.5 lands on prior_b
    # (x=13.5) and must be rejected; stepping -2.5 (x=8.5) is still 1.5 mm from prior_a;
    # a clean lane clear of both must be chosen.
    cand = [
        Point(x=30.0, y=10.0),
        Point(x=11.0, y=10.0),
        Point(x=11.0, y=60.0),
        Point(x=30.0, y=60.0),
    ]
    assert shared_lane_length(cand, [prior_a, prior_b], min_len=0.5) == 0.0
    assert needs_separation(cand, [prior_a, prior_b])

    pulled = pull_path(cand, [prior_a, prior_b], keys=["A", "B"], own="C")
    assert not needs_separation(pulled, [prior_a, prior_b]), pulled
    assert shared_lane_length(pulled, [prior_a, prior_b], min_len=0.5) <= 0.05, pulled
    vert_xs = [a.x for a, b in zip(pulled, pulled[1:]) if abs(a.x - b.x) < 1e-3 and abs(a.y - b.y) > 10.0]
    assert vert_xs and all(abs(x - 10.0) >= LANE_GAP and abs(x - 13.5) >= LANE_GAP for x in vert_xs), pulled


def test_dol_starter_control_w13_routes_above_plc_without_bottom_wrap():
    """With legacy awkward placement (S1 above A1), START wire w13 routes cleanly above A1."""

    from pathlib import Path

    from panelcad.core.checks import _label_covered, _on_title_block
    from panelcad.core.route import needs_separation
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    control = session.project.sheet("control")
    _apply_legacy_dol_control_coords(control)
    clear_route_cache()
    routes = route_sheet_wires(control, session.catalog, project=session.project)

    w13 = next(w for w in control.wires if w.id == "w13")
    ax, ay, _as, bx, by, _bs = wire_ends(control, session.catalog, w13, session.project)
    pts = routes["w13"]

    # Exact pin landing
    assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6, pts
    assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6, pts
    # Orthogonal and minimal bends (<= 4 bends -> <= 6 vertices)
    assert len(pts) <= 6, pts
    for a, b in zip(pts, pts[1:]):
        assert abs(a.x - b.x) <= 1e-3 or abs(a.y - b.y) <= 1e-3, pts
    # Passes above A1 (y < A1.y = 100) and never wraps below A1.I0_1 (y = 140)
    a1 = control.component("A1")
    assert max(p.y for p in pts) <= by + 1e-3, pts
    assert any(
        abs(a.y - b.y) <= 1e-3 and abs(a.x - b.x) > 50.0 and a.y < a1.y
        for a, b in zip(pts, pts[1:])
    ), pts
    # Obstacle, lane-separation, label, and title-block cleanliness
    obstacles = sheet_obstacles(control, session.catalog, skip=set())
    assert not path_hits_obstacles(pts, obstacles, skip_ends=True), pts
    foreign = [routes[w.id] for w in control.wires if w.id != "w13"]
    assert not needs_separation(pts, foreign), pts
    assert _label_covered(session.project, session.catalog) == []
    assert _on_title_block(session.project, session.catalog) == []


def test_dol_starter_cleaned_sheets_have_direct_grid_routes():
    """Cleaned dol_starter power, control, and io sheets land exact, stay clear, and minimize crossings."""

    from pathlib import Path

    from panelcad.core.checks import _label_covered, _on_title_block
    from panelcad.core.route import needs_separation
    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    clear_route_cache()

    # Power sheet: all 9 phase drops run straight vertically (0 bends, 0 crossings).
    power = session.project.sheet("power")
    p_routes = route_sheet_wires(power, session.catalog, project=session.project)
    for wire in power.wires:
        pts = p_routes[wire.id]
        ax, ay, _as, bx, by, _bs = wire_ends(power, session.catalog, wire, session.project)
        assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
        assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
        assert max(p.x for p in pts) - min(p.x for p in pts) <= 1e-3, (wire.id, pts)

    # Control sheet: S1 is upstream left of A1 so w13 runs directly into A1.I0_1,
    # <= 2 crossings overall (planar minimum with both A1.Lplus and A1.M powered).
    control = session.project.sheet("control")
    c_routes = route_sheet_wires(control, session.catalog, project=session.project)
    assert control.component("S1").x < control.component("A1").x
    w13_pts = c_routes["w13"]
    w13_len = sum(abs(b.x - a.x) + abs(b.y - a.y) for a, b in zip(w13_pts, w13_pts[1:]))
    assert w13_len < 60.0, (w13_len, w13_pts)
    c_obs = sheet_obstacles(control, session.catalog, skip=set())
    for wire in control.wires:
        pts = c_routes[wire.id]
        ax, ay, _as, bx, by, _bs = wire_ends(control, session.catalog, wire, session.project)
        assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
        assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
        assert not path_hits_obstacles(pts, c_obs, skip_ends=True), (wire.id, pts)
        foreign = [c_routes[w.id] for w in control.wires if w.id != wire.id and (w.net or "") != (wire.net or "")]
        assert not needs_separation(pts, foreign), (wire.id, pts)
    c_q = sheet_quality(control, session.catalog, session.project)
    assert c_q["crossings"] <= 2, c_q
    assert c_q["overlaps"] == 0 and c_q["through"] == 0, c_q

    # I/O sheet: U1 mirrored to face A2, exact pin landing, <= 2 crossings, w28/w31 well separated.
    io_sheet = session.project.sheet("io")
    assert io_sheet.component("U1").mirror is True
    io_routes = route_sheet_wires(io_sheet, session.catalog, project=session.project)
    io_obs = sheet_obstacles(io_sheet, session.catalog, skip=set())
    for wire in io_sheet.wires:
        pts = io_routes[wire.id]
        ax, ay, _as, bx, by, _bs = wire_ends(io_sheet, session.catalog, wire, session.project)
        assert abs(pts[0].x - ax) <= 1e-6 and abs(pts[0].y - ay) <= 1e-6
        assert abs(pts[-1].x - bx) <= 1e-6 and abs(pts[-1].y - by) <= 1e-6
        assert not path_hits_obstacles(pts, io_obs, skip_ends=True), (wire.id, pts)
    assert not needs_separation(io_routes["w31"], [io_routes["w28"]])
    io_q = sheet_quality(io_sheet, session.catalog, session.project)
    assert io_q["crossings"] <= 2, io_q
    assert io_q["overlaps"] == 0 and io_q["through"] == 0, io_q

    # Global label & title-block cleanliness across entire project.
    assert _label_covered(session.project, session.catalog) == []
    assert _on_title_block(session.project, session.catalog) == []


def test_net_rails_no_bottom_wrap_and_clamped_supply_on_sample_catalog():
    """Cleaned sample_catalog control routes H1 return to right 0V rail and clamps 24V rail above 0V."""

    from pathlib import Path

    from panelcad.core.checks import _label_covered, _on_title_block
    from panelcad.core.net_rails import plan_net_rails
    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "sample_catalog.pcad.yaml")
    session.cleanup(sheet_id="control")
    control = session.project.sheet("control")

    clear_route_cache()
    plan = plan_net_rails(control, session.catalog, session.project)
    assert plan.draw_rails is True
    assert plan.supply is not None and plan.ret is not None

    routes = route_sheet_wires(control, session.catalog, project=session.project)
    # Supply vertical rail stops cleanly above horizontal 0V entry w8 (no visual rail tail crossing w8).
    w8 = routes["w8"]
    w8_h_ys = [a.y for a, b in zip(w8, w8[1:]) if abs(a.y - b.y) <= 0.1 and min(a.x, b.x) < plan.supply.x < max(a.x, b.x)]
    assert w8_h_ys and plan.supply.y_bot < min(w8_h_ys) - 1.0, (plan.supply, w8)

    # H1 return exits right onto right 0V rail and climbs up (no bottom wrap).
    w10 = routes["w10"]
    assert w10[1].x > w10[0].x and abs(w10[1].x - plan.ret.x) <= 0.1, w10
    assert max(p.y for p in w10) <= w10[0].y + 0.1, w10

    q = sheet_quality(control, session.catalog, session.project)
    assert q["crossings"] <= 1 and q["overlaps"] == 0 and q["through"] == 0, q
    assert _label_covered(session.project, session.catalog) == []
    assert _on_title_block(session.project, session.catalog) == []


def test_raw_sample_catalog_return_does_not_cross_above_the_supply():
    """The uncleaned catalog print keeps H1's return in the symbol band, not the top margin."""

    from pathlib import Path

    from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "sample_catalog.pcad.yaml")
    control = session.project.sheet("control")
    clear_route_cache()
    routes = route_sheet_wires(control, session.catalog, project=session.project)
    wire = next(item for item in control.wires if item.id == "w10")
    w10 = routes[wire.id]
    supply_top = control.component("G1").y
    assert min(p.y for p in w10) >= supply_top - 0.5, w10
    ax, ay, _as, bx, by, _bs = wire_ends(control, session.catalog, wire, session.project)
    assert abs(w10[0].x - ax) <= 1e-6 and abs(w10[0].y - ay) <= 1e-6
    assert abs(w10[-1].x - bx) <= 1e-6 and abs(w10[-1].y - by) <= 1e-6


def test_net_rail_rendering_emits_headers_in_svg():
    """SVG rendering emits painted 24V/0V net rail headers on cleaned signal-flow sheets."""

    from pathlib import Path

    from panelcad.render.svg import sheet_to_svg

    session = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    control = session.project.sheet("control")
    svg = sheet_to_svg(control, session.catalog, project=session.project, sheet_index=1)
    assert ">24V<" in svg and ">0V<" in svg
    assert "#c0392b" in svg and "#2c3e50" in svg


def _wire_net_groups(sheet) -> dict[str, str]:
    """Union-find electrical net IDs for wires sharing an endpoint, wire.net, or wire.number."""

    from panelcad.core.sheet_quality import _Nodes

    nodes = _Nodes()
    by_token: dict[str, str] = {}
    for wire in sheet.wires:
        wkey = f"w:{wire.id}"
        nodes.join(wkey, f"p:{str(wire.frm).strip()}")
        nodes.join(wkey, f"p:{str(wire.to).strip()}")
        for raw in (wire.net, wire.number):
            tok = str(raw or "").strip().upper()
            if not tok:
                continue
            if tok in by_token:
                nodes.join(wkey, by_token[tok])
            else:
                by_token[tok] = wkey
    return {wire.id: nodes.find(f"w:{wire.id}") for wire in sheet.wires}


def _sheet_pin_coords(sheet, catalog) -> list[tuple[str, str, float, float]]:
    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet
    from panelcad.render.io_ladder import io_pin_layout, is_io_module
    from panelcad.render.sheet import pin_world

    hand_io = is_io_sheet(sheet) and not is_generated_io_sheet(sheet)
    pins: list[tuple[str, str, float, float]] = []
    for comp in sheet.components:
        try:
            dev = catalog.get(comp.library_id)
        except KeyError:
            continue
        hidden = {str(pid) for pid in (comp.properties.get("hidden_pins") or [])}
        if hand_io and is_io_module(dev):
            laid = io_pin_layout(dev)
            scale = comp.visual_scale()
            for pid, (lx, ly) in laid.items():
                if pid in hidden:
                    continue
                pins.append((comp.id, pid, comp.x + lx * scale, comp.y + ly * scale))
        else:
            for pin in dev.pins:
                if pin.id in hidden:
                    continue
                px, py = pin_world(comp, pin)
                pins.append((comp.id, pin.id, px, py))
    return pins


def test_shipped_examples_have_no_false_junctions_or_foreign_pin_touches():
    """Different-net wires never share a drawn junction dot or touch a foreign pin/endpoint."""

    from pathlib import Path

    from panelcad.core.electrical import SCHEMATIC_KINDS
    from panelcad.core.route import _clean_ortho_points
    from panelcad.render.junctions import _point_on, junction_points
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    examples_dir = Path(__file__).resolve().parents[1] / "examples"
    example_files = sorted(examples_dir.rglob("*.pcad.yaml"))
    assert example_files

    violations: list[str] = []
    for path in example_files:
        session = Session.open(path)
        for sheet in session.project.sheets:
            if sheet.kind not in SCHEMATIC_KINDS or not sheet.wires:
                continue
            clear_route_cache()
            routes = route_sheet_wires(sheet, session.catalog, project=session.project)
            net_of = _wire_net_groups(sheet)
            pins = _sheet_pin_coords(sheet, session.catalog)
            pin_pts = [(px, py, cid) for cid, _pid, px, py in pins]
            cleaned = {wid: _clean_ortho_points(pts) for wid, pts in routes.items() if len(pts) >= 2}

            # 1. No drawn junction dot may sit on wires from >= 2 different electrical nets.
            for jx, jy in junction_points(routes, pin_pts):
                hit_nets: dict[str, list[str]] = {}
                for wid, pts in cleaned.items():
                    for a, b in zip(pts, pts[1:]):
                        if _point_on(jx, jy, a.x, a.y, b.x, b.y):
                            hit_nets.setdefault(net_of[wid], []).append(wid)
                            break
                if len(hit_nets) >= 2:
                    tag = f"{path.name}:{sheet.id}"
                    violations.append(
                        f"{tag}: false junction dot at ({jx:.2f}, {jy:.2f}) joining {hit_nets}"
                    )

            # 2. No wire vertex/endpoint may touch a different-net wire segment,
            #    and no wire may pass within 1.0 mm of a foreign wire endpoint.
            wids = sorted(cleaned)
            for i, wa in enumerate(wids):
                pts_a = cleaned[wa]
                for wb in wids[i + 1 :]:
                    if net_of[wa] == net_of[wb]:
                        continue
                    pts_b = cleaned[wb]
                    for src_id, src_pts, dst_id, dst_pts in (
                        (wa, pts_a, wb, pts_b),
                        (wb, pts_b, wa, pts_a),
                    ):
                        for vidx, pt in enumerate(src_pts):
                            is_end = vidx == 0 or vidx == len(src_pts) - 1
                            limit = 1.0 if is_end else 0.45
                            for a, b in zip(dst_pts, dst_pts[1:]):
                                if point_to_segment_dist(pt.x, pt.y, a.x, a.y, b.x, b.y) <= limit:
                                    kind = "endpoint" if is_end else "vertex"
                                    tag = f"{path.name}:{sheet.id}"
                                    violations.append(
                                        f"{tag}: {src_id} {kind} ({pt.x:.2f}, {pt.y:.2f}) "
                                        f"touches foreign wire {dst_id}"
                                    )
                                    break

            # 3. No wire may pass within 1.0 mm of a foreign component pin.
            net_pins: dict[str, set[str]] = {}
            for wire in sheet.wires:
                nid = net_of[wire.id]
                net_pins.setdefault(nid, set()).update((str(wire.frm), str(wire.to)))
            for wid, pts in cleaned.items():
                own = net_pins.get(net_of[wid], set())
                for cid, pid, px, py in pins:
                    ref = f"{cid}.{pid}"
                    if ref in own:
                        continue
                    for a, b in zip(pts, pts[1:]):
                        if point_to_segment_dist(px, py, a.x, a.y, b.x, b.y) <= 1.0:
                            tag = f"{path.name}:{sheet.id}"
                            violations.append(
                                f"{tag}: {wid} passes through foreign pin {ref} ({px:.2f}, {py:.2f})"
                            )
                            break

    assert violations == [], "\n".join(violations)


def test_route_orthogonal_avoids_false_junction_across_tight_channel() -> None:
    """Facing pins across a 9 mm channel on different nets must not collide on a shared grid stub."""

    from panelcad.core.geometry import Point
    from panelcad.core.print_sanity import print_sanity_findings
    from panelcad.core.route import route_orthogonal, touches_foreign
    from panelcad.examples.dol import build_dol

    # Existing foreign net enters (165.0, 48.0) from the left via (160.0, 48.0).
    foreign = [
        [
            Point(x=250.0, y=48.0),
            Point(x=245.0, y=48.0),
            Point(x=245.0, y=117.5),
            Point(x=160.0, y=117.5),
            Point(x=160.0, y=48.0),
            Point(x=165.0, y=48.0),
        ]
    ]
    obstacles = [
        (88.0, 32.0, 156.0, 120.0),
        (165.0, 32.0, 233.0, 120.0),
    ]
    routed = route_orthogonal(
        233.0,
        48.0,
        "right",
        156.0,
        48.0,
        "right",
        obstacles,
        bounds=(14.0, 14.0, 406.0, 248.0),
        foreign_paths=foreign,
    )
    assert not touches_foreign(routed, foreign), routed

    # End-to-end: build_dol() I/O sheet has zero different_net_touch false junctions.
    dol = build_dol()
    touches = [
        f
        for f in print_sanity_findings(dol.project, dol.catalog)
        if f.check == "different_net_touch"
    ]
    assert touches == [], touches


def _non_endpoint_box_hits(session, sheet_id: str) -> list[str]:
    from panelcad.core.route import path_hits_obstacles
    from panelcad.render.sheet import parse_pin_ref
    from panelcad.render.wiring import _body_interior, component_obstacle, route_sheet_wires

    sheet = session.sheet(sheet_id)
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    interiors = {}
    for comp in sheet.components:
        dev = session.catalog.get(comp.library_id)
        if (dev.category or "").lower().startswith("connection.notes"):
            continue
        interiors[comp.id] = _body_interior(
            component_obstacle(sheet, session.catalog, comp, pad=0.0), inset=0.6
        )
    hits: list[str] = []
    for wire in sheet.wires:
        pts = routes.get(wire.id, [])
        assert len(pts) >= 2, f"{sheet_id}:{wire.id} has no routed path"
        for a, b in zip(pts, pts[1:]):
            assert abs(a.x - b.x) <= 0.6 or abs(a.y - b.y) <= 0.6, (
                f"{sheet_id}:{wire.id} non-orthogonal segment {a} -> {b}"
            )
        ends: set[str] = set()
        for end in (wire.frm, wire.to):
            try:
                ends.add(parse_pin_ref(end)[0])
            except ValueError:
                pass
        for cid, rect in interiors.items():
            if cid in ends:
                continue
            if path_hits_obstacles(pts, [rect], skip_ends=False):
                hits.append(f"{sheet_id}:{wire.id} ({wire.frm} -> {wire.to}) hits {cid}")
    return hits


def test_plc_hoa_motor_control_wires_avoid_non_endpoint_devices() -> None:
    """24V/0V wires on PLC HOA and PLC HOA analog motor-control must not cut through device boxes."""

    from panelcad.examples.field_cables import build_plc_hoa_analog_sample
    from panelcad.examples.power_budget import build_plc_hoa
    from panelcad.render.wiring import clear_route_cache

    clear_route_cache()
    hoa = build_plc_hoa()
    assert _non_endpoint_box_hits(hoa, "motor-control") == []

    clear_route_cache()
    analog = build_plc_hoa_analog_sample()
    assert _non_endpoint_box_hits(analog, "motor-control") == []


def test_ladder_rail_router_detours_when_device_blocks_rail_landing() -> None:
    """Even if a box-style device overlaps the left rail, other 24V wires route around all boxes."""

    from panelcad.examples.power_budget import build_plc_hoa
    from panelcad.render.wiring import clear_route_cache

    clear_route_cache()
    session = build_plc_hoa()
    sheet = session.sheet("motor-control")
    sheet.component("DI1").x = 18.0
    sheet.component("DI1").y = 128.0
    sheet.component("HMI1").x = 88.0
    sheet.component("HMI1").y = 196.0
    sheet.component("PX1").x = 168.0
    sheet.component("PX1").y = 208.0
    sheet.component("FAN1").x = 214.0
    sheet.component("FAN1").y = 202.0
    clear_route_cache()
    assert _non_endpoint_box_hits(session, "motor-control") == []


def test_ladder_rail_router_keeps_shared_rung_landing_when_unblocked() -> None:
    """Detouring around a mid-rung device keeps the natural rail landing unless the landing itself is blocked."""

    from panelcad.core.ladder import rail_geometry
    from panelcad.render.sheet import iter_wire_points, pin_world
    from panelcad.render.wiring import clear_route_cache

    session = Session.create("SharedRailLanding")
    session.set_title_block(drawing_style="ladder", rails="L1/L2")
    session.place("nema.operators.pb_no", ref="PB1", x=90, y=70)
    session.place("nema.operators.pb_no", ref="PB2", x=150, y=70)
    w1 = session.wire("L1", "PB1.3", number="100")
    w2 = session.wire("L1", "PB2.3", number="100")
    sheet = session.sheet()
    geom = rail_geometry(sheet, session.project)
    assert geom is not None
    _px, pb2_y = pin_world(sheet.component("PB2"), session.catalog.get("nema.operators.pb_no").pin("3"))

    clear_route_cache()
    pts1 = iter_wire_points(sheet, session.catalog, w1, project=session.project)
    pts2 = iter_wire_points(sheet, session.catalog, w2, project=session.project)
    assert abs(pts1[0].x - geom.left) < 0.2
    assert abs(pts2[0].x - geom.left) < 0.2
    assert abs(pts1[0].y - pb2_y) < 0.2
    assert abs(pts2[0].y - pts1[0].y) < 0.2
    assert _non_endpoint_box_hits(session, sheet.id) == []

    # When PB1 actually overlaps the left rail at the natural landing, w2 slides clear along L1.
    sheet.component("PB1").x = geom.left - 5.0
    clear_route_cache()
    slid_pts2 = iter_wire_points(sheet, session.catalog, w2, project=session.project)
    assert abs(slid_pts2[0].x - geom.left) < 0.2
    assert abs(slid_pts2[0].y - pb2_y) > 2.0
    assert _non_endpoint_box_hits(session, sheet.id) == []


def test_ladder_rail_router_shared_rung_landing_is_order_independent() -> None:
    """Shared rung rail landings stay pinned together regardless of wire creation order."""

    from panelcad.core.ladder import rail_geometry
    from panelcad.render.sheet import iter_wire_points, pin_world
    from panelcad.render.wiring import clear_route_cache

    session = Session.create("SharedRailOrder")
    session.set_title_block(drawing_style="ladder", rails="L1/L2")
    session.place("nema.operators.pb_no", ref="PB1", x=90, y=70)
    session.place("nema.operators.pb_no", ref="PB2", x=150, y=70)
    session.place("nema.operators.pb_no", ref="PB3", x=210, y=70)
    # Create the detoured far wires before the direct near wire.
    w3 = session.wire("L1", "PB3.3", number="100")
    w2 = session.wire("L1", "PB2.3", number="100")
    w1 = session.wire("L1", "PB1.3", number="100")
    sheet = session.sheet()
    geom = rail_geometry(sheet, session.project)
    assert geom is not None
    _px, rung_y = pin_world(sheet.component("PB1"), session.catalog.get("nema.operators.pb_no").pin("3"))

    clear_route_cache()
    for w in (w1, w2, w3):
        pts = iter_wire_points(sheet, session.catalog, w, project=session.project)
        assert abs(pts[0].x - geom.left) < 0.2
        assert abs(pts[0].y - rung_y) < 0.2
    assert _non_endpoint_box_hits(session, sheet.id) == []


def test_plc_hoa_motor_control_rail_approaches_stay_straight() -> None:
    """Detouring non-shared ladder rail wires (PLC HOA w36..w42) land straight on the rail with no rail-side jog."""

    from panelcad.core.ladder import rail_geometry
    from panelcad.core.route import _clean_ortho_points
    from panelcad.examples.power_budget import build_plc_hoa
    from panelcad.render.wiring import clear_route_cache, route_sheet_wires

    expected_normal = {
        ("DI1.M", "0V"): ("right", 150.0),
        ("HMI1.Lplus", "24V"): ("left", 242.5),
        ("HMI1.M", "0V"): ("right", 240.0),
        ("PX1.Lplus", "24V"): ("left", 242.5),
        ("PX1.M", "0V"): ("right", 235.0),
        ("FAN1.Lplus", "24V"): ("left", 242.5),
        ("FAN1.M", "0V"): ("right", 235.0),
    }

    clear_route_cache()
    session = build_plc_hoa()
    sheet = session.sheet("motor-control")
    geom = rail_geometry(sheet, session.project)
    assert geom is not None
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    by_ends = {(w.frm, w.to): w for w in sheet.wires}

    for ends, (side, expected_y) in expected_normal.items():
        wire = by_ends[ends]
        clean = _clean_ortho_points(routes[wire.id])
        assert len(clean) >= 4, (wire.id, ends, clean)
        rail_x = geom.left if side == "left" else geom.right
        # Final approach segment is horizontal straight into the rail, with no rail-side vertical hook.
        assert abs(clean[-1].x - rail_x) < 0.2, (wire.id, ends, clean)
        assert abs(clean[-1].y - expected_y) < 0.2, (wire.id, ends, clean)
        assert abs(clean[-2].y - clean[-1].y) < 0.05, (wire.id, ends, clean)
        assert abs(clean[-1].x - clean[-2].x) > 50.0, (wire.id, ends, clean)
    assert _non_endpoint_box_hits(session, "motor-control") == []

    # Blocked variant: DI1 overlaps the left rail, while 0V approaches stay straight with no rail-side jog.
    sheet.component("DI1").x = 18.0
    sheet.component("DI1").y = 128.0
    sheet.component("HMI1").x = 88.0
    sheet.component("HMI1").y = 196.0
    sheet.component("PX1").x = 168.0
    sheet.component("PX1").y = 208.0
    sheet.component("FAN1").x = 214.0
    sheet.component("FAN1").y = 202.0
    clear_route_cache()
    blocked_routes = route_sheet_wires(sheet, session.catalog, project=session.project)
    expected_blocked = {
        ("DI1.M", "0V"): ("right", 150.0),
        ("PX1.M", "0V"): ("right", 242.5),
        ("FAN1.M", "0V"): ("right", 242.5),
    }
    for ends, (side, expected_y) in expected_blocked.items():
        wire = by_ends[ends]
        clean = _clean_ortho_points(blocked_routes[wire.id])
        assert len(clean) >= 4, (wire.id, ends, clean)
        rail_x = geom.left if side == "left" else geom.right
        assert abs(clean[-1].x - rail_x) < 0.2, (wire.id, ends, clean)
        assert abs(clean[-1].y - expected_y) < 0.2, (wire.id, ends, clean)
        assert abs(clean[-2].y - clean[-1].y) < 0.05, (wire.id, ends, clean)
        assert abs(clean[-1].x - clean[-2].x) > 50.0, (wire.id, ends, clean)
    assert _non_endpoint_box_hits(session, "motor-control") == []
