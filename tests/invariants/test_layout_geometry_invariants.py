"""Formal and bounded invariants for PanelCAD layout geometry and drafting rules.

Covers:
- Z3 proofs for rotate_point C4 group & isometry, pin_world/pin_side_world D4
  consistency, manhattan_route raw geometry, rects_overlap symmetry,
  body_inside monotonicity, nema_line strict monotonicity, and control
  transformer domain safety.
- Bounded & Hypothesis checks for wire endpoints, obstacle avoidance, label
  clearance, rung ordering, terminal strip ink clearance, panel layout, and
  control-transformer graph equivalence.
- Strict xfail tests for counterexamples observed on base commit 8ee58c0.
"""

from __future__ import annotations

import itertools
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from panelcad.api.session import Session
from panelcad.core.checks import _label_covered, _on_title_block
from panelcad.core.circuit_builder import build_motor_circuit
from panelcad.core.elementary_layout import elementary_layout_issues
from panelcad.core.geometry import PAGE_SIZES_MM, Page, Point, manhattan_route, match_page_size, rotate_point
from panelcad.core.ladder import (
    endpoint_is_rail,
    is_ladder_sheet,
    ladder_rail_ys,
    series_rung_ys,
)
from panelcad.core.layout import (
    clip_from_body_top,
    footprint_overlaps_tray,
    footprint_size,
    nudge_components_apart,
    pack_din,
    rects_overlap,
    sits_fully_on_a_rail,
    snap_mm,
)
from panelcad.core.models import Component, Device, PanelFootprint, PinDef, Project, Rail, Sheet, Wire
from panelcad.core.models import WireTray
from panelcad.core.pin_geometry import pin_side_world, pin_world
from panelcad.core.route import (
    ASTAR_CROSS_COST,
    ASTAR_PARALLEL_COST,
    CROSSING_COST,
    FOREIGN_TOUCH_COST,
    SEPARATION_COST,
    GRID,
    STUB,
    _astar,
    component_aabb,
    path_hits_obstacles,
    route_orthogonal,
)
from panelcad.core.sheet_quality import sheet_quality
from panelcad.core.zones import MAX_RUNG_INDEX, ZoneGrid, nema_line_from_index, rung_y, zone_axes, zone_grid
from panelcad.importer.electrical_rules import validate_transformer_control_rules
from panelcad.io.yaml_format import load_project
from panelcad.library.catalog import default_catalog
from panelcad.render.terminal_strip import (
    layout_physical_pages,
    physical_scene_for_sheet,
    rects_overlap as strip_rects_overlap,
)
from panelcad.render.wiring import clear_route_cache, route_sheet_wires, wire_ends

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = REPO_ROOT / "examples"


def _z3_rotate(z3, x, y, r, ox, oy):
    dx, dy = x - ox, y - oy
    rx = z3.If(r == 0, ox + dx, z3.If(r == 90, ox - dy, z3.If(r == 180, ox - dx, ox + dy)))
    ry = z3.If(r == 0, oy + dy, z3.If(r == 90, oy + dx, z3.If(r == 180, oy - dy, oy - dx)))
    return rx, ry


# ---------------------------------------------------------------------------
# PROVED (Z3 & exhaustive pure-helper checks)
# ---------------------------------------------------------------------------


def test_z3_rotate_point_c4_and_isometry():
    z3 = pytest.importorskip("z3")
    x, y, ox, oy = z3.Reals("x y ox oy")
    x2, y2 = z3.Reals("x2 y2")

    # rot^4 == id
    for r in (0, 90, 180, 270):
        s = z3.Solver()
        px, py = x, y
        for _ in range(4):
            px, py = _z3_rotate(z3, px, py, z3.IntVal(r), ox, oy)
        s.add(z3.Or(px != x, py != y))
        assert s.check() == z3.unsat

    # Composition: rot(r2) o rot(r1) == rot((r1 + r2) % 360)
    for r1 in (0, 90, 180, 270):
        for r2 in (0, 90, 180, 270):
            s = z3.Solver()
            ax, ay = _z3_rotate(z3, x, y, z3.IntVal(r1), ox, oy)
            bx, by = _z3_rotate(z3, ax, ay, z3.IntVal(r2), ox, oy)
            cx, cy = _z3_rotate(z3, x, y, z3.IntVal((r1 + r2) % 360), ox, oy)
            s.add(z3.Or(bx != cx, by != cy))
            assert s.check() == z3.unsat

    # Squared Euclidean distance preservation (from pivot and pairwise)
    for r in (0, 90, 180, 270):
        s = z3.Solver()
        rx1, ry1 = _z3_rotate(z3, x, y, z3.IntVal(r), ox, oy)
        rx2, ry2 = _z3_rotate(z3, x2, y2, z3.IntVal(r), ox, oy)
        s.add(
            z3.Or(
                (x - ox) ** 2 + (y - oy) ** 2 != (rx1 - ox) ** 2 + (ry1 - oy) ** 2,
                (x - x2) ** 2 + (y - y2) ** 2 != (rx1 - rx2) ** 2 + (ry1 - ry2) ** 2,
            )
        )
        assert s.check() == z3.unsat


def test_z3_pin_world_and_pin_side_world_d4_consistent():
    z3 = pytest.importorskip("z3")
    W, H, s_val, cx, cy, px, py = z3.Reals("W H s cx cy px py")

    for rot_val in (0, 90, 180, 270):
        for mir_val in (False, True):
            for side_val in (0, 1, 2, 3):
                rot = z3.IntVal(rot_val)
                corners = [(z3.RealVal(0), z3.RealVal(0)), (W, z3.RealVal(0)), (W, H), (z3.RealVal(0), H)]
                wc = []
                for ux, uy in corners:
                    rx, ry = _z3_rotate(z3, ux * s_val, uy * s_val, rot, z3.RealVal(0), z3.RealVal(0))
                    if mir_val:
                        rx = -rx
                    wc.append((cx + rx, cy + ry))
                min_x, max_x = wc[0][0], wc[0][0]
                min_y, max_y = wc[0][1], wc[0][1]
                for wx, wy in wc[1:]:
                    min_x = z3.If(wx < min_x, wx, min_x)
                    max_x = z3.If(wx > max_x, wx, max_x)
                    min_y = z3.If(wy < min_y, wy, min_y)
                    max_y = z3.If(wy > max_y, wy, max_y)

                rxp, ryp = _z3_rotate(z3, px * s_val, py * s_val, rot, z3.RealVal(0), z3.RealVal(0))
                if mir_val:
                    rxp = -rxp
                pin_x, pin_y = cx + rxp, cy + ryp

                idx_val = (side_val + rot_val // 90) % 4
                if mir_val and idx_val in (0, 2):
                    idx_val = (idx_val + 2) % 4

                if idx_val == 0:
                    on_edge = z3.And(pin_x == min_x, min_y < pin_y, pin_y < max_y)
                elif idx_val == 1:
                    on_edge = z3.And(pin_y == min_y, min_x < pin_x, pin_x < max_x)
                elif idx_val == 2:
                    on_edge = z3.And(pin_x == max_x, min_y < pin_y, pin_y < max_y)
                else:
                    on_edge = z3.And(pin_y == max_y, min_x < pin_x, pin_x < max_x)

                s = z3.Solver()
                s.add(W > 0, H > 0, s_val > 0)
                if side_val == 0:
                    s.add(px == 0, 0 < py, py < H)
                elif side_val == 1:
                    s.add(py == 0, 0 < px, px < W)
                elif side_val == 2:
                    s.add(px == W, 0 < py, py < H)
                else:
                    s.add(py == H, 0 < px, px < W)
                s.add(z3.Not(on_edge))
                assert s.check() == z3.unsat

    # Verify actual Python functions match on all 8 D4 transforms x 4 sides
    sides = ("left", "top", "right", "bottom")
    for rot_val in (0, 90, 180, 270):
        for mir_val in (False, True):
            for sname in sides:
                px_v, py_v = {"left": (0.0, 20.0), "top": (10.0, 0.0), "right": (20.0, 20.0), "bottom": (10.0, 40.0)}[sname]
                comp = Component(id="K1", library_id="x", x=100.0, y=50.0, rotation=rot_val, mirror=mir_val)
                pin = PinDef(id="1", x=px_v, y=py_v, side=sname)
                wx, wy = pin_world(comp, pin)
                wside = pin_side_world(comp, pin)
                c_pts = []
                for ux, uy in ((0.0, 0.0), (20.0, 0.0), (20.0, 40.0), (0.0, 40.0)):
                    rx, ry = rotate_point(ux, uy, rot_val)
                    if mir_val:
                        rx = -rx
                    c_pts.append((100.0 + rx, 50.0 + ry))
                if wside == "left":
                    assert wx == min(p[0] for p in c_pts)
                elif wside == "right":
                    assert wx == max(p[0] for p in c_pts)
                elif wside == "top":
                    assert wy == min(p[1] for p in c_pts)
                else:
                    assert wy == max(p[1] for p in c_pts)


def test_z3_manhattan_route_raw_and_nonzero_segments():
    z3 = pytest.importorskip("z3")
    ax, ay, bx, by, stub_in = z3.Reals("ax ay bx by stub_in")
    a_side, b_side = z3.Ints("a_side b_side")

    gap = z3.If(by >= ay, by - ay, ay - by)
    clamp = z3.Or(
        z3.And(a_side == 3, b_side == 2, by > ay),
        z3.And(a_side == 2, b_side == 3, ay > by),
    )
    stub = z3.If(z3.And(clamp, stub_in > gap / 2), gap / 2, stub_in)

    def stub_end(x, y, side):
        return (
            z3.If(side == 0, x - stub, z3.If(side == 1, x + stub, x)),
            z3.If(side == 2, y - stub, z3.If(side == 3, y + stub, y)),
        )

    sx, sy = stub_end(ax, ay, a_side)
    ex, ey = stub_end(bx, by, b_side)
    a_lr = z3.Or(a_side == 0, a_side == 1)
    b_lr = z3.Or(b_side == 0, b_side == 1)
    a_tb = z3.Or(a_side == 2, a_side == 3)
    b_tb = z3.Or(b_side == 2, b_side == 3)
    mid_x, mid_y = (sx + ex) / 2, (sy + ey) / 2

    pts = [
        (ax, ay),
        (sx, sy),
        (z3.If(z3.And(a_lr, b_lr), mid_x, z3.If(z3.And(a_tb, b_tb), sx, ex)),
         z3.If(z3.And(a_lr, b_lr), sy, z3.If(z3.And(a_tb, b_tb), mid_y, sy))),
        (z3.If(z3.And(a_lr, b_lr), mid_x, ex),
         z3.If(z3.And(a_lr, b_lr), ey, z3.If(z3.And(a_tb, b_tb), mid_y, ey))),
        (ex, ey),
        (bx, by),
    ]

    s = z3.Solver()
    s.add(0 <= a_side, a_side <= 3, 0 <= b_side, b_side <= 3)
    ortho_raw = z3.And(*[z3.Or(pts[i][0] == pts[i + 1][0], pts[i][1] == pts[i + 1][1]) for i in range(5)])
    s.add(z3.Not(z3.And(pts[0][0] == ax, pts[0][1] == ay, pts[-1][0] == bx, pts[-1][1] == by, ortho_raw)))
    assert s.check() == z3.unsat

    # Non-zero segment length after 1e-6 dedup
    tol = z3.RealVal("1e-6")
    abs_z = lambda v: z3.If(v >= 0, v, -v)
    last_x, last_y = [pts[0][0]], [pts[0][1]]
    kept = [z3.BoolVal(True)]
    for i in range(1, 6):
        skip = z3.And(abs_z(last_x[-1] - pts[i][0]) < tol, abs_z(last_y[-1] - pts[i][1]) < tol)
        kept.append(z3.Not(skip))
        last_x.append(z3.If(skip, last_x[-1], pts[i][0]))
        last_y.append(z3.If(skip, last_y[-1], pts[i][1]))

    s2 = z3.Solver()
    s2.add(0 <= a_side, a_side <= 3, 0 <= b_side, b_side <= 3)
    zero_seg = z3.Or(
        *[
            z3.And(kept[i], abs_z(last_x[i - 1] - pts[i][0]) < tol, abs_z(last_y[i - 1] - pts[i][1]) < tol)
            for i in range(1, 6)
        ]
    )
    s2.add(zero_seg)
    assert s2.check() == z3.unsat


def test_z3_rects_symmetry_body_inside_and_nema_line_monotonicity():
    z3 = pytest.importorskip("z3")
    ax, ay, aw, ah, bx, by, bw, bh, tol = z3.Reals("ax ay aw ah bx by bw bh tol")
    z_ov = lambda x1, y1, w1, h1, x2, y2, w2, h2, t: z3.And(
        x1 + t < x2 + w2, x1 + w1 > x2 + t, y1 + t < y2 + h2, y1 + h1 > y2 + t
    )

    s = z3.Solver()
    s.add(z_ov(ax, ay, aw, ah, bx, by, bw, bh, tol) != z_ov(bx, by, bw, bh, ax, ay, aw, ah, tol))
    assert s.check() == z3.unsat

    l1, t1, r1, b1, l2, t2, r2, b2 = z3.Reals("l1 t1 r1 b1 l2 t2 r2 b2")
    z_in = lambda x, y, w, h, l, t, r, b, tv: z3.And(x >= l - tv, y >= t - tv, x + w <= r + tv, y + h <= b + tv)
    s2 = z3.Solver()
    s2.add(z_in(ax, ay, aw, ah, l1, t1, r1, b1, tol))
    s2.add(l2 <= l1, t2 <= t1, r2 >= r1, b2 >= b1)
    s2.add(z3.Not(z_in(ax, ay, aw, ah, l2, t2, r2, b2, tol)))
    assert s2.check() == z3.unsat

    s1, s2_i, i1, i2 = z3.Ints("s1 s2_i i1 i2")
    z_nema = lambda sh, ix: z3.If(sh < 1, 1, sh) * 100 + z3.If(ix < 1, 1, z3.If(ix > MAX_RUNG_INDEX, MAX_RUNG_INDEX, ix))
    s3 = z3.Solver()
    s3.add(s1 >= 1, s2_i >= 1, 1 <= i1, i1 <= MAX_RUNG_INDEX, 1 <= i2, i2 <= MAX_RUNG_INDEX)
    s3.add(z3.Or(s1 < s2_i, z3.And(s1 == s2_i, i1 < i2)))
    s3.add(z_nema(s1, i1) >= z_nema(s2_i, i2))
    assert s3.check() == z3.unsat


def test_z3_transformer_domain_safety():
    z3 = pytest.importorskip("z3")
    N = 7  # 0=H1, 1=X1, 2=X2, 3=OCPD_in, 4=OCPD_out, 5=L1, 6=L2
    s = z3.Solver()
    adj = [[z3.Bool(f"e_{i}_{j}") for j in range(N)] for i in range(N)]
    for i in range(N):
        s.add(z3.Not(adj[i][i]))
        for j in range(i + 1, N):
            s.add(adj[i][j] == adj[j][i])

    R0 = [[z3.BoolVal(i == j) for j in range(N)] for i in range(N)]
    R1 = [[z3.BoolVal(False) for j in range(N)] for i in range(N)]
    for _ in range(N):
        nR0 = [[R0[i][j] for j in range(N)] for i in range(N)]
        nR1 = [[R1[i][j] for j in range(N)] for i in range(N)]
        for i in range(N):
            for j in range(N):
                step0 = [z3.And(R0[i][k], adj[k][j]) for k in range(N) if k not in (5, 6)]
                step1 = [z3.And(R1[i][k], adj[k][j]) for k in range(N) if k not in (5, 6)]
                if j == 4:
                    step1.append(z3.Or(R0[i][3], R1[i][3]))
                if j == 3:
                    step1.append(z3.Or(R0[i][4], R1[i][4]))
                nR0[i][j] = z3.Or(R0[i][j], *step0)
                nR1[i][j] = z3.Or(R1[i][j], *step1)
        R0, R1 = nR0, nR1

    for j in range(1, N):
        s.add(z3.Not(adj[0][j]))
    s.add(adj[1][3], adj[4][5], adj[2][6])
    for i in range(N):
        for j in range(i + 1, N):
            if (i, j) not in {(1, 3), (4, 5), (2, 6)}:
                s.add(z3.Not(adj[i][j]))

    s.add(
        z3.Or(
            R0[0][5], R1[0][5], R0[0][6], R1[0][6],
            R0[1][6], R1[1][6],
            R0[1][5],
            z3.Not(R1[1][5]),
            R0[2][5], R1[2][5],
        )
    )
    assert s.check() == z3.unsat


def test_page_dimensions_and_match_page_size_roundtrip():
    for name in PAGE_SIZES_MM:
        for orient in ("portrait", "landscape"):
            w, h = Page(size=name, orientation=orient).dimensions()
            assert w > 0.0 and h > 0.0
            assert (w <= h) if orient == "portrait" else (w >= h)
            matched_name, matched_orient = match_page_size(w, h)
            assert (matched_name, matched_orient) == (name, orient)


def test_zone_grid_and_layout_pure_bounds():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.settings(max_examples=50, deadline=None)
    @hypothesis.given(
        ww=st.floats(min_value=10.0, max_value=2000.0),
        wh=st.floats(min_value=10.0, max_value=2000.0),
        x=st.floats(min_value=-5000.0, max_value=5000.0),
        y=st.floats(min_value=-5000.0, max_value=5000.0),
        h=st.floats(min_value=-500.0, max_value=500.0),
        val=st.floats(min_value=-5000.0, max_value=5000.0),
        step=st.floats(min_value=0.1, max_value=50.0),
    )
    def _check(ww, wh, x, y, h, val, step):
        cols, rows, cw, rh = zone_axes(ww, wh)
        grid = ZoneGrid(wx=10.0, wy=10.0, ww=ww, wh=wh, cols=cols, rows=rows, cw=cw, rh=rh)
        assert 1 <= grid.col_at(x) <= cols
        assert 1 <= grid.row_index_at(y) <= rows
        assert 0.0 <= clip_from_body_top(h) <= 15.0
        assert abs(snap_mm(val, step) - val) <= step * 0.5 + 1e-9

    _check()


# ---------------------------------------------------------------------------
# BOUNDED-CHECKED
# ---------------------------------------------------------------------------


def test_bounded_transformer_rules_graph_equivalence():
    comps = [
        SimpleNamespace(id="T1", library_id="nema.power.control_transformer"),
        SimpleNamespace(id="FU3", library_id="nema.protection.fuse"),
        SimpleNamespace(id="TB1", library_id="nema.terminals.x_2p5"),
        SimpleNamespace(id="K1", library_id="nema.relays.cr"),
        SimpleNamespace(id="OFF1", library_id="nema.connection.offpage"),
    ]
    candidate_edges = [
        ("T1.H1", "L1"), ("T1.H1", "L2"), ("T1.H1", "OFF1.A"), ("T1.H1", "TB1.A"),
        ("T1.X1", "FU3.1"), ("T1.X1", "L1"), ("T1.X1", "L2"), ("T1.X1", "TB1.A"), ("T1.X1", "K1.A1"),
        ("FU3.2", "L1"), ("FU3.2", "L2"), ("FU3.2", "TB1.A"), ("FU3.2", "K1.A1"),
        ("TB1.B", "L1"), ("TB1.B", "L2"), ("TB1.B", "FU3.1"),
        ("T1.X2", "L2"), ("T1.X2", "L1"), ("T1.X2", "TB1.A"), ("K1.A2", "L2"),
    ]

    def spec_ok(edges):
        adj: dict[str, set[str]] = {}
        for u, v in edges:
            adj.setdefault(u, set()).add(v)
            adj.setdefault(v, set()).add(u)

        def nbs(node):
            out = [(nb, False) for nb in adj.get(node, ())]
            if node == "FU3.1":
                out.append(("FU3.2", True))
            elif node == "FU3.2":
                out.append(("FU3.1", True))
            elif node == "TB1.A":
                out.append(("TB1.B", False))
            elif node == "TB1.B":
                out.append(("TB1.A", False))
            return out

        def reach(start):
            q, seen = [(start, False)], {(start, False)}
            while q:
                cur, ocpd = q.pop(0)
                if cur in ("L1", "L2") or cur.startswith("OFF1.") or cur.startswith("K1."):
                    continue
                for nxt, is_ocpd in nbs(cur):
                    st = (nxt, ocpd or is_ocpd)
                    if st not in seen:
                        seen.add(st)
                        q.append(st)
            return seen

        if any(n in ("L1", "L2") for n, _ in reach("T1.H1")):
            return False
        if adj.get("T1.X1"):
            r = reach("T1.X1")
            if any(n == "L2" for n, _ in r):
                return False
            if any(n == "L1" and not o for n, o in r):
                return False
            if any(n.startswith("K1.") and not o for n, o in r):
                return False
            if not any(n == "L1" and o for n, o in r):
                return False
        if any(n == "L1" for n, _ in reach("T1.X2")):
            return False
        return True

    for k in range(1, 5):
        for combo in itertools.combinations(candidate_edges, k):
            wires = [SimpleNamespace(id=f"w{i}", frm=u, to=v) for i, (u, v) in enumerate(combo, 1)]
            sheet = SimpleNamespace(components=comps, wires=wires)
            impl = validate_transformer_control_rules(sheet, hot_rail="L1", return_rail="L2")
            assert (len(impl) == 0) == spec_ok(combo), (combo, impl)


def _all_examples_and_builders():
    projects = [(str(p.relative_to(EXAMPLES_DIR)), load_project(p)) for p in sorted(EXAMPLES_DIR.rglob("*.pcad.yaml"))]
    for name, kw in [
        ("dol_nema_local", dict(kind="dol", control="local", standard="NEMA/ANSI")),
        ("dol_iec_local", dict(kind="dol", control="local", standard="IEC")),
        ("vfd_nema", dict(kind="vfd", drive="generic_1k5", control="local", standard="NEMA/ANSI")),
        ("reversing_nema", dict(kind="reversing", control="local", standard="NEMA/ANSI")),
        ("star_delta_nema", dict(kind="star_delta", control="local", standard="NEMA/ANSI")),
        ("soft_starter_nema", dict(kind="soft_starter", control="local", standard="NEMA/ANSI")),
        ("plc_motor_nema", dict(kind="plc_motor", control="local", standard="NEMA/ANSI")),
    ]:
        sess = Session.create(name)
        build_motor_circuit(sess, **kw)
        projects.append((f"builder:{name}", sess.project))
    return projects


def test_bounded_wires_land_on_connection_points():
    cat = default_catalog()
    for label, proj in _all_examples_and_builders():
        for sheet in proj.sheets:
            if sheet.kind not in ("schematic", "io"):
                continue
            clear_route_cache()
            routes = route_sheet_wires(sheet, cat, project=proj)
            for wire in sheet.wires:
                pts = routes.get(wire.id) or []
                assert len(pts) >= 2, (label, sheet.id, wire.id)
                ax, ay, _as, bx, by, _bs = wire_ends(sheet, cat, wire, proj)
                if endpoint_is_rail(sheet, wire.frm, proj) and is_ladder_sheet(sheet, proj):
                    top_y, bot_y = ladder_rail_ys(sheet, proj)
                    assert abs(pts[0].x - ax) <= 0.5 and (top_y - 0.5 <= pts[0].y <= bot_y + 0.5)
                else:
                    assert math.hypot(pts[0].x - ax, pts[0].y - ay) <= 0.5
                if endpoint_is_rail(sheet, wire.to, proj) and is_ladder_sheet(sheet, proj):
                    top_y, bot_y = ladder_rail_ys(sheet, proj)
                    assert abs(pts[-1].x - bx) <= 0.5 and (top_y - 0.5 <= pts[-1].y <= bot_y + 0.5)
                else:
                    assert math.hypot(pts[-1].x - bx, pts[-1].y - by) <= 0.5


def test_hypothesis_route_orthogonal_avoids_obstacle():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.settings(max_examples=40, deadline=None)
    @hypothesis.given(
        ax=st.floats(min_value=20.0, max_value=80.0),
        ay=st.floats(min_value=30.0, max_value=150.0),
        bx=st.floats(min_value=160.0, max_value=240.0),
        by=st.floats(min_value=30.0, max_value=150.0),
        obs_y=st.floats(min_value=40.0, max_value=140.0),
    )
    def _check(ax, ay, bx, by, obs_y):
        obs = [(105.0, obs_y - 12.0, 135.0, obs_y + 12.0)]
        pts = route_orthogonal(ax, ay, "right", bx, by, "left", obs, bounds=(15.0, 20.0, 380.0, 240.0))
        assert not path_hits_obstacles(pts, obs, skip_ends=True)

    _check()


def test_bounded_labels_not_covered_examples_builders_and_perturbed():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    cat = default_catalog()

    for label, proj in _all_examples_and_builders():
        clear_route_cache()
        findings = _label_covered(proj, cat, compute=True)
        assert not findings, (label, [f.message for f in findings])

    dol = load_project(EXAMPLES_DIR / "dol_starter.pcad.yaml")

    @hypothesis.settings(max_examples=20, deadline=None)
    @hypothesis.given(
        dx=st.floats(min_value=-15.0, max_value=15.0),
        dy=st.floats(min_value=-15.0, max_value=15.0),
        idx=st.integers(min_value=0, max_value=7),
    )
    def _check_perturbed(dx, dy, idx):
        p_copy = dol.model_copy(deep=True)
        ctrl = p_copy.sheets[1]
        if idx < len(ctrl.components):
            ctrl.components[idx].x += dx
            ctrl.components[idx].y += dy
        clear_route_cache()
        assert not _label_covered(p_copy, cat, compute=True)

    _check_perturbed()


def test_bounded_rung_ordering_monotonic():
    cat = default_catalog()
    for label, proj in _all_examples_and_builders():
        for sheet_no, sheet in enumerate(proj.sheets, start=1):
            if not is_ladder_sheet(sheet, proj):
                continue
            max_idx = zone_grid(sheet).max_rung_index()
            ys = [rung_y(sheet, i) for i in range(1, max_idx + 1)]
            lines = [nema_line_from_index(sheet_no, i) for i in range(1, max_idx + 1)]
            assert all(a < b for a, b in zip(ys, ys[1:])), (label, sheet.id)
            assert all(a < b for a, b in zip(lines, lines[1:])), (label, sheet.id)
            s_ys = series_rung_ys(sheet, cat)
            assert all(a < b for a, b in zip(s_ys, s_ys[1:])), (label, sheet.id)


def test_bounded_terminal_tags_clear_of_ink():
    cat = default_catalog()
    scenes = []
    for fname in ("scan_ladder_demo.pcad.yaml", "vendor_strip/strip_sample.pcad.yaml"):
        proj = load_project(EXAMPLES_DIR / fname)
        for sheet in proj.sheets:
            if sheet.kind == "terminal":
                scenes.append(physical_scene_for_sheet(proj, cat, sheet))

    # Plus synthetic 30-terminal strip with PE blocks and wire numbers
    comps, wires = [], []
    for i in range(1, 31):
        lib = "nema.terminals.pe" if i % 10 == 0 else "nema.terminals.x_2p5"
        comps.append(Component(id=f"X1-{i}", library_id=lib, x=20.0 + i * 10.0, y=80.0))
        wires.append(Wire(id=f"wi{i}", **{"from": f"K1.{i}", "to": f"X1-{i}.A"}, number=f"{100 + i}"))
        wires.append(Wire(id=f"we{i}", **{"from": f"X1-{i}.B", "to": f"M1.{i}"}, number=f"M{100 + i}"))
    s_sch = Sheet(id="s1", title="S1", kind="schematic", components=comps, wires=wires)
    s_term = Sheet(id="t1", title="T1", kind="terminal", strip="X1")
    scenes.extend(layout_physical_pages(Project(name="strip_stress", sheets=[s_sch, s_term]), cat, s_term, fit_pages=None))

    for scene in scenes:
        texts = scene.get("texts") or []
        blocks = scene.get("blocks") or []
        rails = scene.get("rails") or []
        for i, t1 in enumerate(texts):
            r1 = tuple(t1["rect"])
            for t2 in texts[i + 1 :]:
                assert not strip_rects_overlap(r1, tuple(t2["rect"]), gap=0.0)
        for t in texts:
            if t.get("role") != "tag":
                continue
            tr = tuple(t["rect"])
            for blk in blocks:
                if blk["ref"] == t["text"]:
                    assert blk["x"] - 0.1 <= tr[0] and tr[0] + tr[2] <= blk["x"] + blk["w"] + 0.1
                    assert blk["y"] - 0.1 <= tr[1] and tr[1] + tr[3] <= blk["y"] + blk["h"] + 0.1
                    for sx, sy, sr in blk.get("screws") or []:
                        assert not strip_rects_overlap(tr, (sx - sr, sy - sr, 2 * sr, 2 * sr), gap=0.0)
                    for x1, y1, x2, y2 in blk.get("ground") or []:
                        gx, gy = min(x1, x2), min(y1, y2)
                        gw, gh = max(abs(x2 - x1), 0.4), max(abs(y2 - y1), 0.4)
                        assert not strip_rects_overlap(tr, (gx, gy, gw, gh), gap=0.0)
            for rail in rails:
                rr = (rail["x"], rail["y"] - rail.get("lip", 0.0), rail["w"], rail["h"] + 2 * rail.get("lip", 0.0))
                assert not strip_rects_overlap(tr, rr, gap=0.0)


def test_bounded_panel_layout_and_hypothesis_pack_nudge():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    cat = default_catalog()

    for label, proj in _all_examples_and_builders():
        for sheet in proj.sheets:
            if sheet.kind != "panel_layout":
                continue
            placed = []
            for comp in sheet.components:
                dev = cat.get(comp.library_id)
                w, h = footprint_size(dev, comp)
                if w <= 0 or h <= 0:
                    continue
                placed.append((comp, w, h))
                assert sits_fully_on_a_rail(comp, dev, sheet.rails), (label, sheet.id, comp.id)
                assert not footprint_overlaps_tray(comp.x, comp.y, w, h, sheet.trays), (label, sheet.id, comp.id)
            for i, (c1, w1, h1) in enumerate(placed):
                for c2, w2, h2 in placed[i + 1 :]:
                    assert not rects_overlap(c1.x, c1.y, w1, h1, c2.x, c2.y, w2, h2), (label, sheet.id, c1.id, c2.id)

    @hypothesis.settings(max_examples=25, deadline=None)
    @hypothesis.given(
        widths=st.lists(st.floats(min_value=12.0, max_value=60.0), min_size=1, max_size=8),
        heights=st.lists(st.floats(min_value=35.0, max_value=110.0), min_size=1, max_size=8),
        rail_len=st.floats(min_value=80.0, max_value=300.0),
    )
    def _hyp_pack(widths, heights, rail_len):
        n = min(len(widths), len(heights))
        devs, items = {}, []
        for i in range(n):
            lid = f"test.din_{i}"
            dev = Device(
                library_id=lid,
                id=f"d{i}",
                name=f"D{i}",
                category="switching.contactor",
                panel=PanelFootprint(
                    width_mm=widths[i], height_mm=heights[i], din_rail=True, in_panel=True, mount="din_rail", dim_source="catalog"
                ),
            )
            devs[lid] = dev
            items.append((f"K{i}", dev))
        trays = [WireTray(id="wt-top", x=10.0, y=15.0, length_mm=400.0, width_mm=30.0, orientation="h")]
        placed, live = pack_din(items, [Rail(id="r1", x=50.0, y=100.0, length_mm=rail_len)], trays=trays)
        rects = []
        for ref, x, y in placed:
            dev = devs[f"test.din_{int(ref[1:])}"]
            w, h = footprint_size(dev, None)
            assert sits_fully_on_a_rail(Component(id=ref, library_id=dev.library_id, x=x, y=y), dev, live)
            assert not footprint_overlaps_tray(x, y, w, h, trays)
            for ox, oy, ow, oh in rects:
                assert not rects_overlap(x, y, w, h, ox, oy, ow, oh)
            rects.append((x, y, w, h))

    _hyp_pack()

    @hypothesis.settings(max_examples=25, deadline=None)
    @hypothesis.given(
        coords=st.lists(
            st.tuples(
                st.floats(min_value=20.0, max_value=120.0),
                st.floats(min_value=20.0, max_value=120.0),
                st.floats(min_value=15.0, max_value=40.0),
                st.floats(min_value=30.0, max_value=60.0),
            ),
            min_size=2,
            max_size=6,
        )
    )
    def _hyp_nudge(coords):
        comps, devs = [], {}
        for i, (cx, cy, w, h) in enumerate(coords):
            lid = f"test.field_{i}"
            devs[lid] = Device(
                library_id=lid,
                id=f"f{i}",
                name=f"F{i}",
                category="power.supply",
                panel=PanelFootprint(width_mm=w, height_mm=h, din_rail=False, in_panel=True, mount="backplate", dim_source="catalog"),
            )
            comps.append(Component(id=f"PS{i}", library_id=lid, x=cx, y=cy))
        unresolved = nudge_components_apart(comps, lambda c: devs[c.library_id], bounds=(10.0, 10.0, 500.0, 500.0))
        if not unresolved:
            for i, c1 in enumerate(comps):
                w1, h1 = footprint_size(devs[c1.library_id], c1)
                for c2 in comps[i + 1 :]:
                    w2, h2 = footprint_size(devs[c2.library_id], c2)
                    assert not rects_overlap(c1.x, c1.y, w1, h1, c2.x, c2.y, w2, h2, tol=0.2)

    _hyp_nudge()


# Sheets whose routed crossings are not zero. A lower count has to lower this
# number. Every other schematic or I/O sheet in the examples and builders is 0.
ROUTE_CROSSINGS = {
    ("dol_starter.pcad.yaml", "control"): 2,
    ("sample_catalog.pcad.yaml", "control"): 3,
    ("scan_ladder_demo.pcad.yaml", "elementary"): 1,
    ("builder:reversing_nema", "main"): 6,
    ("builder:star_delta_nema", "main"): 9,
}


def _dedupe_consecutive(points) -> list:
    """Drop a vertex that repeats the previous one. Keep every real corner."""

    kept: list = []
    for point in points:
        if kept and abs(kept[-1].x - point.x) <= 1e-3 and abs(kept[-1].y - point.y) <= 1e-3:
            continue
        kept.append(point)
    return kept


def _hairpin_and_stub(points) -> tuple[int, int]:
    """Count 180° reversals and off-grid parallel double-bar stubs.

    Raw points only. ``_clean_ortho_points`` drops the interior vertex of a
    collinear reversal, which is the hairpin this check has to see.
    """

    pts = _dedupe_consecutive(points)
    hairpins = 0
    stubs = 0
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        dx1, dy1 = b.x - a.x, b.y - a.y
        dx2, dy2 = c.x - b.x, c.y - b.y
        leg1 = abs(dx1) + abs(dy1)
        leg2 = abs(dx2) + abs(dy2)
        if leg1 <= 1e-3 or leg2 <= 1e-3:
            continue
        dot = dx1 * dx2 + dy1 * dy2
        cross = abs(dx1 * dy2 - dy1 * dx2)
        if dot < -1e-3 and cross <= 1e-3:
            hairpins += 1
            if min(leg1, leg2) <= STUB:
                stubs += 1
    # Off-grid stub: a leg, a perpendicular snap of at most one grid step,
    # then an immediate reversal onto a parallel track.
    for a, b, c, d in zip(pts, pts[1:], pts[2:], pts[3:]):
        dx1, dy1 = b.x - a.x, b.y - a.y
        dx2, dy2 = c.x - b.x, c.y - b.y
        dx3, dy3 = d.x - c.x, d.y - c.y
        leg1 = abs(dx1) + abs(dy1)
        offset = abs(dx2) + abs(dy2)
        leg3 = abs(dx3) + abs(dy3)
        if leg1 <= 1e-3 or leg3 <= 1e-3 or offset <= 1e-3 or offset > GRID:
            continue
        horizontal = abs(dy1) <= 1e-3 and abs(dx1) > 1e-3 and abs(dx2) <= 1e-3 and abs(dy3) <= 1e-3
        vertical = abs(dx1) <= 1e-3 and abs(dy1) > 1e-3 and abs(dy2) <= 1e-3 and abs(dx3) <= 1e-3
        reversed_parallel = (horizontal and dx1 * dx3 < 0) or (vertical and dy1 * dy3 < 0)
        if reversed_parallel:
            hairpins += 1
            if min(leg1, leg3) <= STUB:
                stubs += 1
    return hairpins, stubs


def test_hairpin_detector_sees_the_pre_217587e_zero_gap_path():
    """The pre-217587e facing-pin path reverses on the stub. Cleaning must not hide it."""

    path = [
        Point(x=48.0, y=205.0),
        Point(x=48.0, y=211.0),
        Point(x=48.0, y=205.0),
        Point(x=50.5, y=205.0),
        Point(x=50.5, y=199.0),
        Point(x=50.5, y=205.0),
    ]
    hairpins, stubs = _hairpin_and_stub(path)
    assert hairpins == 2, (hairpins, stubs, path)
    assert stubs == 2, (hairpins, stubs, path)


def test_hairpin_detector_sees_a_parallel_double_bar_stub():
    """217587e: an off-grid stub that snaps sideways and reverses is a double-bar hairpin."""

    path = [
        Point(x=0.0, y=0.0),
        Point(x=4.0, y=0.0),
        Point(x=4.0, y=1.0),
        Point(x=0.0, y=1.0),
    ]
    hairpins, stubs = _hairpin_and_stub(path)
    assert hairpins >= 1, (hairpins, stubs, path)
    assert stubs >= 1, (hairpins, stubs, path)


def test_example_routes_have_no_hairpin_and_crossings_match_baseline():
    """217587e clamped a zero-gap facing stub. f53ec38, fc28ad6, be97f81, and 3e0f601
    kept dol_starter free of hairpins. The same rules hold on every example and builder.
    """

    straight = manhattan_route(48.0, 205.0, "bottom", 50.5, 205.0, "top", stub=6.0)
    assert [(p.x, p.y) for p in straight] == [(48.0, 205.0), (50.5, 205.0)]
    assert _hairpin_and_stub(straight) == (0, 0)

    cat = default_catalog()
    measured: dict[tuple[str, str], int] = {}
    for label, proj in _all_examples_and_builders():
        for sheet in proj.sheets:
            if sheet.kind not in ("schematic", "io") or not sheet.wires:
                continue
            clear_route_cache()
            routes = route_sheet_wires(sheet, cat, project=proj)
            for wid, points in routes.items():
                hairpins, stubs = _hairpin_and_stub(points)
                assert hairpins == 0, (label, sheet.id, wid, points)
                assert stubs == 0, (label, sheet.id, wid, points)
            measured[(label, sheet.id)] = sheet_quality(sheet, cat, proj)["crossings"]
    nonzero = {key: count for key, count in measured.items() if count}
    assert nonzero == ROUTE_CROSSINGS


def test_routing_penalties_are_the_named_constants():
    """3e0f601 raised the crossing penalties in place (65 -> 120, 16 -> 24)."""

    text = (REPO_ROOT / "src" / "panelcad" / "core" / "route.py").read_text(encoding="utf-8")
    assert "* 120.0" not in text
    assert "cross_cost = " not in text
    assert "parallel_cost = " not in text
    assert (CROSSING_COST, SEPARATION_COST, FOREIGN_TOUCH_COST, ASTAR_CROSS_COST, ASTAR_PARALLEL_COST) == (
        120.0,
        500.0,
        800.0,
        24.0,
        10.0,
    )


# ---------------------------------------------------------------------------
# COUNTEREXAMPLES on base commit 8ee58c0 (strict xfail, unweakened assertions)
# ---------------------------------------------------------------------------


def test_ce_component_aabb_consistent_with_pin_world_d4():
    comp = Component(id="K1", library_id="test", x=0.0, y=0.0, rotation=90, mirror=True)
    pin = PinDef(id="1", x=20.0, y=10.0, side="right")
    wx, wy = pin_world(comp, pin)
    x0, y0, x1, y1 = component_aabb(comp.x, comp.y, 20.0, 40.0, comp.rotation, comp.mirror)
    assert x0 <= wx <= x1 and y0 <= wy <= y1


def test_ce_manhattan_route_cleaned_ortho_and_exact_endpoint():
    bx, by = 10.0, 1e-7
    pts = manhattan_route(0.0, 0.0, "bottom", bx, by, "top", stub=8.0)
    assert pts[-1].x == bx and pts[-1].y == by
    for a, b in zip(pts, pts[1:]):
        assert a.x == b.x or a.y == b.y


def test_ce_rects_overlap_zero_area_and_reflexive():
    assert not rects_overlap(1.05, 1.05, 0.0, 0.0, 0.0, 0.0, 2.1, 2.1)
    assert rects_overlap(0.0, 0.0, 0.05, 0.05, 0.0, 0.0, 0.05, 0.05)


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed: Page(size='custom') intentionally honors explicit (width_mm, height_mm) over default orientation='landscape' (relied on by test_terminal_strip.py:310 and test_terminal_strip_physical.py:221, 432)",
)
def test_ce_custom_page_respects_orientation():
    w, h = Page(size="custom", orientation="landscape", width_mm=10.0, height_mm=11.0).dimensions()
    assert w >= h


def test_ce_routed_wires_strictly_orthogonal():
    apts = _astar(
        274.0, 42.0, "right", 90.0, 53.0, "right",
        [(150.0, 20.0, 210.0, 80.0)],
        bounds=(15.0, 15.0, 400.0, 250.0),
        stub=6.0,
    )
    assert apts is not None
    for a, b in zip(apts, apts[1:]):
        assert abs(a.x - b.x) <= 1e-3 or abs(a.y - b.y) <= 1e-3

    cat = default_catalog()
    dol = load_project(EXAMPLES_DIR / "dol_starter.pcad.yaml")
    clear_route_cache()
    routes = route_sheet_wires(dol.sheets[1], cat, project=dol)
    for a, b in zip(routes["w16"], routes["w16"][1:]):
        assert abs(a.x - b.x) <= 1e-3 or abs(a.y - b.y) <= 1e-3


def test_ce_120v_builder_transformer_x1_protected():
    sess = Session.create("ce_120v")
    build_motor_circuit(sess, kind="dol", control="local", control_voltage=120, standard="NEMA/ANSI")
    mc = sess.project.sheets[1]
    assert validate_transformer_control_rules(mc, hot_rail=mc.rail_hot, return_rail=mc.rail_return) == []
    assert elementary_layout_issues(sess, mc) == []


def test_ce_24v_builder_passes_elementary_layout_issues():
    sess = Session.create("ce_24v")
    build_motor_circuit(sess, kind="dol", control="local", standard="NEMA/ANSI")
    assert elementary_layout_issues(sess, sess.project.sheets[1]) == []
    sess_plc = Session.create("ce_plc")
    build_motor_circuit(sess_plc, kind="plc_motor", control="local", standard="NEMA/ANSI")
    assert not any("w22 runs through a symbol" in msg for msg in elementary_layout_issues(sess_plc, sess_plc.project.sheets[1]))


def test_ce_pack_din_gap0_and_wide_device():
    d = Device(
        library_id="test.term", id="t", name="T", category="connection.terminal",
        panel=PanelFootprint(width_mm=17.4, height_mm=50.0, din_rail=True, in_panel=True, mount="din_rail", dim_source="catalog"),
    )
    placed, _ = pack_din([("X1", d), ("X2", d)], [Rail(id="r1", x=50.0, y=100.0, length_mm=200.0)], gap=0.0)
    assert not rects_overlap(placed[0][1], placed[0][2], 17.4, 50.0, placed[1][1], placed[1][2], 17.4, 50.0)

    d_wide = Device(
        library_id="test.wide", id="w", name="W", category="switching.contactor",
        panel=PanelFootprint(width_mm=120.0, height_mm=80.0, din_rail=True, in_panel=True, mount="din_rail", dim_source="catalog"),
    )
    placed_w, live_w = pack_din([("K1", d_wide)], [Rail(id="r1", x=50.0, y=100.0, length_mm=80.0)])
    for ref, x, y in placed_w:
        assert sits_fully_on_a_rail(Component(id=ref, library_id="test.wide", x=x, y=y), d_wide, live_w)


def test_ce_examples_no_through_body_or_title_block_hit():
    cat = default_catalog()
    dol = load_project(EXAMPLES_DIR / "dol_starter.pcad.yaml")
    for sh in dol.sheets:
        if sh.kind in ("schematic", "io"):
            clear_route_cache()
            assert sheet_quality(sh, cat, dol)["through"] == 0
    assert not _on_title_block(dol, cat)

    scan = load_project(EXAMPLES_DIR / "scan_ladder_demo.pcad.yaml")
    assert elementary_layout_issues(Session(project=scan, catalog=cat), scan.sheets[0]) == []
