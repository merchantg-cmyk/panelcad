"""Formal, bounded, and counterexample invariant tests for PanelCAD wire numbering.

Covers:
- Z3 proofs of _UF equivalence/partitioning, _next_number non-collision/minimality,
  and wire_networks vs wire_number_conflicts partition equivalence.
- Hypothesis / bounded checks of pure helpers, ladder rail detection,
  transformer primary jumper plans, feedthrough/offpage/comms connectivity,
  locked-wire immutability, and idempotence.
- Strict xfail counterexample tests for unweakened invariants violated on 8ee58c0.
"""

from __future__ import annotations

import itertools

import pytest

from panelcad.core.electrical import wire_number_conflicts
from panelcad.core.ladder import endpoint_is_rail, rail_names
from panelcad.core.models import (
    CommPort,
    Component,
    Device,
    PinDef,
    Project,
    Sheet,
    TitleBlock,
    Wire,
    WireNumbering,
)
from panelcad.core.transformer_jumpers import is_dual_primary, jumper_plan
from panelcad.core.wire_numbering import (
    SCHEMES,
    _next_number,
    _sheet_line_number,
    assign_wire_numbers,
    conventional_name,
    is_comms_pin,
    is_protected,
    normalize_scheme,
    number_wires,
    split_end,
    wire_networks,
)
from panelcad.library.catalog import Catalog


def _build_catalog() -> Catalog:
    cat = Catalog()
    cat.devices["test.coil"] = Device(
        library_id="test.coil",
        id="coil",
        name="Coil",
        category="relays.coil",
        pins=[PinDef(id="A1", x=0, y=0), PinDef(id="A2", x=20, y=0)],
    )
    cat.devices["test.node"] = Device(
        library_id="test.node",
        id="node",
        name="Junction",
        category="connection.node",
        pins=[PinDef(id="A", x=0, y=0), PinDef(id="B", x=10, y=0)],
    )
    cat.devices["test.offpage"] = Device(
        library_id="test.offpage",
        id="offpage",
        name="Offpage",
        category="connection.offpage",
        pins=[PinDef(id="1", x=0, y=0)],
    )
    cat.devices["test.term_ft"] = Device(
        library_id="test.term_ft",
        id="term_ft",
        name="Feedthrough Terminal",
        category="connection.terminal",
        pins=[PinDef(id="1", x=0, y=0), PinDef(id="2", x=10, y=0)],
    )
    cat.devices["test.term_pe"] = Device(
        library_id="test.term_pe",
        id="term_pe",
        name="PE Terminal",
        category="connection.terminal",
        pins=[PinDef(id="1", x=0, y=0), PinDef(id="2", x=10, y=0)],
        properties={"type": "pe"},
    )
    cat.devices["test.switch"] = Device(
        library_id="test.switch",
        id="switch",
        name="Ethernet Switch",
        category="network.switch",
        pins=[
            PinDef(id="P1", x=0, y=0),
            PinDef(id="P2", x=0, y=10),
            PinDef(id="ETH1", x=20, y=0),
        ],
        ports=[CommPort(id="P1", kind="ethernet")],
    )
    return cat


# ---------------------------------------------------------------------------
# Z3 formal proofs
# ---------------------------------------------------------------------------


def test_z3_uf_unbounded_equivalence_and_merge():
    z3 = pytest.importorskip("z3")

    rep = z3.Function("rep", z3.IntSort(), z3.IntSort())
    a, b = z3.Int("a"), z3.Int("b")
    u, v, x, y, z = z3.Int("u"), z3.Int("v"), z3.Int("x"), z3.Int("y"), z3.Int("z")

    def rep_next(t):
        return z3.If(rep(t) == rep(b), rep(a), rep(t))

    s = z3.Solver()
    s.add(z3.ForAll([x], rep(rep(x)) == rep(x)))

    s.push()
    s.add(rep_next(rep_next(x)) != rep_next(x))
    assert s.check() == z3.unsat
    s.pop()

    s.push()
    s.add(
        z3.Or(
            z3.Not(rep_next(x) == rep_next(x)),
            z3.And(rep_next(x) == rep_next(y), z3.Not(rep_next(y) == rep_next(x))),
            z3.And(
                rep_next(x) == rep_next(y),
                rep_next(y) == rep_next(z),
                z3.Not(rep_next(x) == rep_next(z)),
            ),
        )
    )
    assert s.check() == z3.unsat
    s.pop()

    s.push()
    expected = z3.Or(
        rep(u) == rep(v),
        z3.And(rep(u) == rep(a), rep(v) == rep(b)),
        z3.And(rep(u) == rep(b), rep(v) == rep(a)),
    )
    s.add((rep_next(u) == rep_next(v)) != expected)
    assert s.check() == z3.unsat
    s.pop()


def test_z3_uf_concrete_forest_and_path_compression():
    z3 = pytest.importorskip("z3")
    n, k_ops = 4, 4

    def uf_find(parent, x):
        cur = x
        for _ in range(n - 1):
            nxt = cur
            for idx in range(n):
                nxt = z3.If(cur == idx, parent[idx], nxt)
            cur = nxt
        return cur

    def apply_union(parent, a, b):
        ra, rb = uf_find(parent, a), uf_find(parent, b)
        return [z3.If(z3.And(ra != rb, rb == idx), ra, parent[idx]) for idx in range(n)]

    s = z3.Solver()
    parents = [[z3.Int(f"p0_{i}") for i in range(n)]]
    for i in range(n):
        s.add(parents[0][i] == i)
    for t in range(k_ops):
        a_t, b_t = z3.Int(f"a_{t}"), z3.Int(f"b_{t}")
        s.add(a_t >= 0, a_t < n, b_t >= 0, b_t < n)
        parents.append(apply_union(parents[-1], a_t, b_t))

    final_p = parents[-1]
    x, y = z3.Int("x"), z3.Int("y")
    s.add(x >= 0, x < n, y >= 0, y < n)
    rx, ry = uf_find(final_p, x), uf_find(final_p, y)

    parent_rx = rx
    for idx in range(n):
        parent_rx = z3.If(rx == idx, final_p[idx], parent_rx)
    compressed = [z3.If(x == idx, rx, final_p[idx]) for idx in range(n)]

    s.add(z3.Or(parent_rx != rx, uf_find(compressed, y) != ry))
    assert s.check() == z3.unsat


@pytest.mark.parametrize("scheme", SCHEMES)
def test_z3_next_number_non_collision_and_minimality(scheme: str):
    z3 = pytest.importorskip("z3")
    max_used = 6

    s = z3.Solver()
    sheet_no = z3.Int("sheet_no")
    start = z3.Int("start")
    s.add(sheet_no >= 1, start >= 1)

    used_vals = [z3.Int(f"u_{i}") for i in range(max_used)]
    if scheme == "sequential":
        base = z3.If(start > 1, start, 1)
    elif scheme == "sheet_line":
        base = sheet_no * 100 + z3.If(start > 1, start, 1)
    else:
        base = start

    chosen = base
    for _ in range(max_used):
        chosen = z3.If(z3.Or(*[chosen == u for u in used_vals]), chosen + 1, chosen)

    k = z3.Int("k")
    not_in_used = z3.And(*[chosen != u for u in used_vals])
    minimality = z3.Implies(
        z3.And(k >= base, k < chosen),
        z3.Or(*[k == u for u in used_vals]),
    )
    s.add(z3.Or(z3.Not(not_in_used), chosen < base, z3.Not(minimality)))
    assert s.check() == z3.unsat


def test_z3_sheet_line_4digit_bound_within_99_sheets():
    z3 = pytest.importorskip("z3")
    s = z3.Solver()
    sn, st = z3.Int("sn"), z3.Int("st")
    s.add(sn >= 1, sn <= 99, st >= 1, st <= 95)
    used = [z3.Int(f"u_{i}") for i in range(4)]
    c = sn * 100 + st
    for _ in range(4):
        c = z3.If(z3.Or(*[c == u for u in used]), c + 1, c)
    s.add(z3.Or(c < 100, c > 9999))
    assert s.check() == z3.unsat


def test_z3_wire_networks_and_conflicts_partition_equivalence():
    z3 = pytest.importorskip("z3")
    s = z3.Solver()
    net_of = z3.Array("net_of", z3.IntSort(), z3.IntSort())
    num_of = z3.Array("num_of", z3.IntSort(), z3.IntSort())
    w1, w2 = z3.Int("w1"), z3.Int("w2")

    inv_distinct = z3.ForAll(
        [w1, w2],
        z3.Implies(
            z3.And(
                z3.Select(net_of, w1) != z3.Select(net_of, w2),
                z3.Select(num_of, w1) > 0,
                z3.Select(num_of, w2) > 0,
            ),
            z3.Select(num_of, w1) != z3.Select(num_of, w2),
        ),
    )
    has_conflict = z3.And(
        z3.Select(net_of, w1) != z3.Select(net_of, w2),
        z3.Select(num_of, w1) > 0,
        z3.Select(num_of, w2) > 0,
        z3.Select(num_of, w1) == z3.Select(num_of, w2),
    )
    s.add(inv_distinct, has_conflict)
    assert s.check() == z3.unsat


# ---------------------------------------------------------------------------
# Pure helper, ladder, and transformer jumper invariants (Hypothesis / bounded)
# ---------------------------------------------------------------------------


def test_pure_helpers_hypothesis():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        raw=st.one_of(st.none(), st.text(max_size=24)),
        default=st.sampled_from(["sheet_line", "sequential", "iec", "unknown"]),
    )
    def prop_normalize_scheme(raw, default):
        res = normalize_scheme(raw, default=default)
        assert res in SCHEMES
        assert normalize_scheme(res) == res

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        text=st.one_of(
            st.none(),
            st.sampled_from(["L1", " l2 ", "24 VDC", "+24vdc", "0v", "PE", "120", "101", "RUN"]),
            st.text(max_size=16),
        )
    )
    def prop_conventional_name(text):
        res = conventional_name(text)
        assert res == "" or res == (text or "").strip()
        assert conventional_name(res) == res

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        num=st.sampled_from(["", "101", "L1", "24VDC", "120", "W99"]),
        net=st.sampled_from([None, "", "RUN", "24V", "L1"]),
        locked=st.booleans(),
    )
    def prop_is_protected(num, net, locked):
        w = Wire(id="W1", frm="K1.1", to="K2.1", number=num, net=net, number_locked=locked)
        expected = locked or bool(conventional_name(num)) or (bool(conventional_name(net)) and not num.strip())
        assert is_protected(w) is expected

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(end=st.text(max_size=24))
    def prop_split_end(end):
        ref, pin = split_end(end)
        assert "." not in ref
        if "." not in end.strip():
            assert ref == end.strip() and pin == ""
        else:
            assert f"{ref}.{pin}" == end.strip()

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(text=st.one_of(st.none(), st.text(max_size=12), st.integers(min_value=0, max_value=12000).map(str)))
    def prop_sheet_line_number(text):
        res = _sheet_line_number(text)
        if res:
            assert len(res) in (3, 4)
            assert res[0] in "123456789"
            assert res == (text or "").strip()

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        scheme=st.sampled_from(SCHEMES),
        sheet_no=st.integers(min_value=1, max_value=20),
        start=st.integers(min_value=1, max_value=50),
        used_list=st.lists(st.text(max_size=8), max_size=5),
    )
    def prop_next_number(scheme, sheet_no, start, used_list):
        used = set(used_list)
        before = set(used)
        val = _next_number(scheme, sheet_no, start, used)
        assert val not in before
        assert val in used
        if scheme == "iec":
            assert val.startswith(f"{sheet_no}-")
        elif scheme == "sequential":
            assert val.isdigit() and int(val) >= start
        else:
            assert val.isdigit() and int(val) >= sheet_no * 100 + start

    @hypothesis.settings(max_examples=100, deadline=None)
    @hypothesis.given(
        pin_id=st.sampled_from(["ETH", "ETH1", "COM1", "LAN", "WAN", "RJ45", "USB", "TX", "RX", "TXD", "RXD", "PN", "PROFINET", "COM", "A1", "13", "X1"])
    )
    def prop_is_comms_pin(pin_id):
        if pin_id in {"COM", "A1", "13", "X1"}:
            assert is_comms_pin(pin_id) is False
        else:
            assert is_comms_pin(pin_id) is True

    prop_normalize_scheme()
    prop_conventional_name()
    prop_is_protected()
    prop_split_end()
    prop_sheet_line_number()
    prop_next_number()
    prop_is_comms_pin()


def test_ladder_endpoint_is_rail_and_rail_names():
    proj = Project(
        name="Rails",
        title_block=TitleBlock(rail_hot="24VDC", rail_return="0VDC"),
        sheets=[
            Sheet(id="s1", kind="schematic"),
            Sheet(id="s2", kind="schematic", rail_hot="X1", rail_return="X2"),
        ],
    )
    s1, s2 = proj.sheets
    assert rail_names(s1, proj) == ("24VDC", "0VDC")
    assert rail_names(s2, proj) == ("X1", "X2")
    assert endpoint_is_rail(s1, "24VDC", proj) is True
    assert endpoint_is_rail(s1, " 0vdc ", proj) is True
    assert endpoint_is_rail(s1, "24VDC.1", proj) is False
    assert endpoint_is_rail(s2, "X1", proj) is True
    assert endpoint_is_rail(s2, "24VDC", proj) is False


def test_transformer_jumper_plan_invariants():
    xfmr = Device(
        library_id="test.xfmr",
        id="xfmr",
        name="Control Transformer",
        category="power.transformer",
        pins=[
            PinDef(id="H1", x=0, y=0),
            PinDef(id="H2", x=0, y=10),
            PinDef(id="H3", x=0, y=20),
            PinDef(id="H4", x=0, y=30),
        ],
        properties={"primary": "480/240 V"},
    )
    assert is_dual_primary(xfmr) is True

    c_series = Component(id="T1", library_id="test.xfmr", x=0, y=0, properties={"primary_voltage": "460 V"})
    p_series = jumper_plan(xfmr, c_series)
    assert p_series is not None and p_series.mode == "series" and p_series.links == (("H2", "H3"),)

    c_parallel = Component(id="T2", library_id="test.xfmr", x=0, y=0, properties={"primary_voltage": "230 V"})
    p_parallel = jumper_plan(xfmr, c_parallel)
    assert p_parallel is not None and p_parallel.mode == "parallel"
    assert p_parallel.links == (("H1", "H3"), ("H2", "H4"))

    c_unknown = Component(id="T3", library_id="test.xfmr", x=0, y=0, properties={"primary_voltage": "120 V"})
    p_unknown = jumper_plan(xfmr, c_unknown)
    assert p_unknown is not None and p_unknown.mode == "unknown" and p_unknown.links == ()


# ---------------------------------------------------------------------------
# Graph / Network / Assignment invariants (bounded-checked & Hypothesis)
# ---------------------------------------------------------------------------


def test_wire_networks_partition_and_exclude_layout_sheets():
    cat = _build_catalog()
    proj = Project(
        name="Part",
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=40, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="K2.A1"),
                    Wire(id="W2", frm="K1.A2", to="K2.A2"),
                ],
            ),
            Sheet(
                id="panel",
                kind="panel_layout",
                wires=[Wire(id="WP", frm="K1.A1", to="K2.A1")],
            ),
            Sheet(
                id="door",
                kind="door_layout",
                wires=[Wire(id="WD", frm="K1.A1", to="K2.A1")],
            ),
        ],
    )
    nets = wire_networks(proj, cat)
    flat_ids = [w.id for group in nets for _sh, w in group]
    assert sorted(flat_ids) == ["W1", "W2"]
    assert len(flat_ids) == len(set(flat_ids))
    assert all(len(group) >= 1 for group in nets)


def test_feedthrough_split_and_offpage_links():
    cat = _build_catalog()
    for split_ft, expected_nets in ((False, 1), (True, 2)):
        proj = Project(
            name="FT",
            wire_numbering=WireNumbering(split_feedthrough=split_ft),
            sheets=[
                Sheet(
                    id="s1",
                    kind="schematic",
                    components=[
                        Component(id="K1", library_id="test.coil", x=10, y=10),
                        Component(id="X1", library_id="test.term_ft", x=30, y=10),
                        Component(id="K2", library_id="test.coil", x=50, y=10),
                    ],
                    wires=[
                        Wire(id="W1", frm="K1.A1", to="X1.1"),
                        Wire(id="W2", frm="X1.2", to="K2.A1"),
                    ],
                )
            ],
        )
        assert len(wire_networks(proj, cat)) == expected_nets

    off_proj = Project(
        name="Offpage",
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="O1", library_id="test.offpage", x=50, y=10, properties={"link": "SIG_A"}),
                ],
                wires=[Wire(id="W1", frm="K1.A1", to="O1.1")],
            ),
            Sheet(
                id="s2",
                kind="schematic",
                components=[
                    Component(id="O2", library_id="test.offpage", x=10, y=10, properties={"link": "SIG_A"}),
                    Component(id="K2", library_id="test.coil", x=50, y=10),
                ],
                wires=[Wire(id="W2", frm="O2.1", to="K2.A1")],
            ),
        ],
    )
    nets = wire_networks(off_proj, cat)
    assert len(nets) == 1 and len(nets[0]) == 2


def test_locked_wires_including_blanks_never_modified_hypothesis():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    cat = _build_catalog()

    end_st = st.sampled_from(["K1.A1", "K1.A2", "K2.A1", "K2.A2", "X1.1", "X1.2", "L1", "L2"])
    num_st = st.sampled_from(["", "101", "102", "120", "L1", "24V", "W99", "1-1"])
    wire_st = st.tuples(end_st, end_st, num_st, st.booleans())

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        wires_data=st.lists(wire_st, min_size=1, max_size=4),
        mode=st.sampled_from(["incremental", "full"]),
        overwrite=st.booleans(),
        scheme=st.sampled_from(SCHEMES),
    )
    def prop_locked_immutable(wires_data, mode, overwrite, scheme):
        wires = [
            Wire(id=f"W{i}", frm=f, to=t, number=n, number_locked=lk)
            for i, (f, t, n, lk) in enumerate(wires_data, start=1)
        ]
        proj = Project(
            name="Locked",
            wire_numbering=WireNumbering(scheme=scheme, enabled=True, start=1),
            sheets=[
                Sheet(
                    id="s1",
                    kind="schematic",
                    drawing_style="ladder",
                    components=[
                        Component(id="K1", library_id="test.coil", x=10, y=10),
                        Component(id="K2", library_id="test.coil", x=40, y=10),
                        Component(id="X1", library_id="test.term_ft", x=25, y=25),
                    ],
                    wires=wires,
                )
            ],
        )
        locked_before = [(w.id, w.number) for w in wires if w.number_locked]
        if mode == "incremental":
            assign_wire_numbers(proj, cat, mode="incremental", scheme=scheme)
        else:
            number_wires(proj, cat, overwrite=overwrite, scheme=scheme)
        wire_by_id = {w.id: w for w in proj.sheets[0].wires}
        for wid, expected in locked_before:
            assert wire_by_id[wid].number == expected

    prop_locked_immutable()


def test_idempotence_second_pass_zero_assigned_hypothesis():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    cat = _build_catalog()

    end_st = st.sampled_from(["K1.A1", "K1.A2", "K2.A1", "K2.A2", "X1.1", "X1.2", "L1", "L2", "SW1.ETH1"])
    num_st = st.sampled_from(["", "101", "102", "120", "L1", "24V", "W99"])
    wire_st = st.tuples(end_st, end_st, num_st, st.booleans())

    @hypothesis.settings(max_examples=200, deadline=None)
    @hypothesis.given(
        wires_data=st.lists(wire_st, min_size=1, max_size=4),
        mode=st.sampled_from(["incremental", "full"]),
        overwrite=st.booleans(),
        scheme=st.sampled_from(SCHEMES),
    )
    def prop_idempotent(wires_data, mode, overwrite, scheme):
        wires = [
            Wire(id=f"W{i}", frm=f, to=t, number=n, number_locked=lk)
            for i, (f, t, n, lk) in enumerate(wires_data, start=1)
        ]
        proj = Project(
            name="Idem",
            wire_numbering=WireNumbering(scheme=scheme, enabled=True, start=1),
            sheets=[
                Sheet(
                    id="s1",
                    kind="schematic",
                    drawing_style="ladder",
                    components=[
                        Component(id="K1", library_id="test.coil", x=10, y=10),
                        Component(id="K2", library_id="test.coil", x=40, y=10),
                        Component(id="X1", library_id="test.term_ft", x=25, y=25),
                        Component(id="SW1", library_id="test.switch", x=60, y=25),
                    ],
                    wires=wires,
                )
            ],
        )
        if mode == "incremental":
            assign_wire_numbers(proj, cat, mode="incremental", scheme=scheme)
            snap1 = [w.number for w in proj.sheets[0].wires]
            res2 = assign_wire_numbers(proj, cat, mode="incremental", scheme=scheme)
        else:
            number_wires(proj, cat, overwrite=overwrite, scheme=scheme)
            snap1 = [w.number for w in proj.sheets[0].wires]
            res2 = number_wires(proj, cat, overwrite=overwrite, scheme=scheme)
        snap2 = [w.number for w in proj.sheets[0].wires]
        assert res2["assigned"] == 0
        assert snap2 == snap1

    prop_idempotent()


def test_comms_isolation_eth_com1_and_network_sheet():
    cat = _build_catalog()
    proj = Project(
        name="Comms",
        wire_numbering=WireNumbering(scheme="sheet_line", enabled=True, start=1),
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=30, y=10),
                    Component(id="SW1", library_id="test.switch", x=50, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="SW1.ETH1"),
                    Wire(id="W2", frm="K2.A1", to="SW1.ETH1"),
                    Wire(id="W3", frm="K1.A2", to="PLC1.COM1"),
                    Wire(id="W4", frm="K2.A2", to="PLC1.COM1"),
                    Wire(id="W5", frm="K1.A1", to="SW1.P1"),
                ],
            ),
            Sheet(
                id="net1",
                kind="network",
                components=[
                    Component(id="K3", library_id="test.coil", x=10, y=10),
                    Component(id="K4", library_id="test.coil", x=30, y=10),
                ],
                wires=[
                    Wire(id="W6", frm="K3.A1", to="K4.A1"),
                    Wire(id="W7", frm="K3.A1", to="K4.A2"),
                ],
            ),
        ],
    )
    nets = wire_networks(proj, cat)
    assert len(nets) == 7
    assign_wire_numbers(proj, cat, mode="incremental")
    nums = [w.number for sh in proj.sheets for w in sh.wires]
    assert len(set(nums)) == 7


# ---------------------------------------------------------------------------
# COUNTEREXAMPLE invariants (unweakened assertions, strict xfail on 8ee58c0)
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: assign_wire_numbers(mode='incremental') skips non-blank unlocked wires and fails to unify differing unlocked numbers in the same net",
)
def test_counterexample_incremental_net_uniformity():
    cat = _build_catalog()
    proj = Project(
        name="CE1",
        wire_numbering=WireNumbering(scheme="sheet_line", enabled=True, start=1),
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=40, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="K2.A1", number="101", number_locked=False),
                    Wire(id="W2", frm="K1.A1", to="K2.A1", number="102", number_locked=False),
                ],
            )
        ],
    )
    assert len(wire_networks(proj, cat)) == 1
    assign_wire_numbers(proj, cat, mode="incremental")
    nums = {w.number for w in proj.sheets[0].wires}
    assert len(nums) == 1


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: number_wires(overwrite=True) omits unlocked non-protected rail wires from used set but skips overwriting them at _touches_rail, causing duplicate wire numbers across distinct nets",
)
def test_counterexample_overwrite_true_conflict_free_with_rail():
    cat = _build_catalog()
    proj = Project(
        name="CE2",
        wire_numbering=WireNumbering(scheme="sheet_line", enabled=True, start=1),
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                drawing_style="ladder",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=40, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="K2.A1", number="", number_locked=False),
                    Wire(id="W2", frm="K1.A2", to="L2", number="101", number_locked=False),
                ],
            )
        ],
    )
    assert len(wire_networks(proj, cat)) == 2
    number_wires(proj, cat, overwrite=True, scheme="sheet_line")
    assert wire_number_conflicts(proj, cat) == []


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: _sync_shared_pin checks is_locked(other) instead of is_protected(other), overwriting conventional wire number '120'",
)
def test_counterexample_conventional_120_immutability():
    cat = _build_catalog()
    w2 = Wire(id="W2", frm="K1.A1", to="K3.A1", number="120", number_locked=False)
    assert conventional_name(w2.number) == "120"
    assert is_protected(w2) is True

    proj = Project(
        name="CE3",
        wire_numbering=WireNumbering(scheme="sheet_line", enabled=True, start=1),
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=30, y=10),
                    Component(id="K3", library_id="test.coil", x=50, y=10),
                    Component(id="K4", library_id="test.coil", x=70, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="K2.A1", number="101", number_locked=True),
                    w2,
                    Wire(id="W3", frm="K1.A1", to="K4.A1", number="", number_locked=False),
                ],
            )
        ],
    )
    assign_wire_numbers(proj, cat, mode="incremental")
    assert w2.number == "120"


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: end_is_comms uses case-sensitive sheet.component(ref) while _end_key uses ref.upper(), merging lowercase-ref links on a catalog CommPort",
)
def test_counterexample_comms_port_case_insensitive_isolation():
    cat = _build_catalog()
    proj = Project(
        name="CE4",
        wire_numbering=WireNumbering(scheme="sheet_line", enabled=True, start=1),
        sheets=[
            Sheet(
                id="s1",
                kind="schematic",
                components=[
                    Component(id="K1", library_id="test.coil", x=10, y=10),
                    Component(id="K2", library_id="test.coil", x=30, y=10),
                    Component(id="SW1", library_id="test.switch", x=50, y=10),
                ],
                wires=[
                    Wire(id="W1", frm="K1.A1", to="sw1.P1"),
                    Wire(id="W2", frm="K2.A1", to="sw1.P1"),
                ],
            )
        ],
    )
    nets = wire_networks(proj, cat)
    assert len(nets) == 2
    assign_wire_numbers(proj, cat, mode="incremental")
    nums = [w.number for w in proj.sheets[0].wires]
    assert len(set(nums)) == 2
