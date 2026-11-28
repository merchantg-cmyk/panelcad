"""Formal & property-based invariants for PanelCAD undo/redo and compact history."""

from __future__ import annotations

import copy
import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import pytest

from panelcad.api.history import FULL_EVERY, apply_value, diff_value
from panelcad.api.session import Session
from panelcad.core.models import Page, Project, Sheet
from panelcad.library.catalog import default_catalog
from panelcad.library.parts import default_parts_catalog

_SHARED_CATALOG = default_catalog()
_SHARED_PARTS = default_parts_catalog()


def _new_session(name: str = "Inv") -> Session:
    project = Project(
        name=name,
        sheets=[Sheet(id="main", title="Sheet 1", kind="schematic", page=Page())],
    )
    return Session(project, catalog=_SHARED_CATALOG, parts=_SHARED_PARTS)


def _session_full_state(s: Session) -> dict[str, Any]:
    return {
        "project": s.project.model_dump(mode="python"),
        "active_sheet_id": s.active_sheet_id,
        "wire_seq": s._wire_seq,
        "path": str(s.path) if s.path else "",
        "catalog_id": id(s.catalog),
    }


def _exact_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) and math.isnan(b):
            return True
        if a == 0.0 and b == 0.0:
            return math.copysign(1.0, a) == math.copysign(1.0, b)
        return a == b
    if isinstance(a, dict):
        if len(a) != len(b):
            return False
        a_items = sorted(((type(k).__name__, repr(k), k, v) for k, v in a.items()), key=lambda t: (t[0], t[1]))
        b_items = sorted(((type(k).__name__, repr(k), k, v) for k, v in b.items()), key=lambda t: (t[0], t[1]))
        return all(
            _exact_equal(ka, kb) and _exact_equal(va, vb)
            for (_, _, ka, va), (_, _, kb, vb) in zip(a_items, b_items, strict=True)
        )
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(_exact_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


# ---------------------------------------------------------------------------
# 1. PROVED (Z3 SMT) invariants on history.py
# ---------------------------------------------------------------------------


def test_z3_proved_homogeneous_scalar_type_preserving_roundtrip() -> None:
    """PROVED (Z3): when old and new share scalar type tag, diff/apply preserves value and type."""
    z3 = pytest.importorskip("z3")

    ValTag, (T_INT, T_BOOL, T_REAL) = z3.EnumSort("ValTag", ("T_INT", "T_BOOL", "T_REAL"))
    s = z3.Solver()
    old_tag = z3.Const("old_tag", ValTag)
    new_tag = z3.Const("new_tag", ValTag)
    old_num = z3.Real("old_num")
    new_num = z3.Real("new_num")
    old_int = z3.Int("old_int")
    new_int = z3.Int("new_int")

    s.add(z3.Implies(old_tag == T_INT, old_num == z3.ToReal(old_int)))
    s.add(z3.Implies(new_tag == T_INT, new_num == z3.ToReal(new_int)))
    s.add(z3.Implies(old_tag == T_BOOL, z3.Or(old_num == 0, old_num == 1)))
    s.add(z3.Implies(new_tag == T_BOOL, z3.Or(new_num == 0, new_num == 1)))

    py_eq = old_num == new_num
    res_tag = z3.If(py_eq, old_tag, new_tag)
    res_num = z3.If(py_eq, old_num, new_num)

    s.add(old_tag == new_tag)
    s.add(z3.Not(z3.And(res_tag == new_tag, res_num == new_num)))
    assert s.check() == z3.unsat


def test_z3_proved_bounded_dict_and_id_list_roundtrip() -> None:
    """PROVED (Z3): bounded 2-key dict and 2-element distinct-ID list patches round-trip."""
    z3 = pytest.importorskip("z3")

    s = z3.Solver()
    op0, op1 = z3.Bools("op0 op1")
    np0, np1 = z3.Bools("np0 np1")
    ov0, ov1 = z3.Ints("ov0 ov1")
    nv0, nv1 = z3.Ints("nv0 nv1")

    def apply_key(op: Any, ov: Any, np_: Any, nv: Any) -> tuple[Any, Any]:
        res_p = z3.If(z3.And(op, z3.Not(np_)), False, z3.If(z3.And(z3.Not(op), np_), True, op))
        res_v = z3.If(z3.And(z3.Not(op), np_), nv, z3.If(z3.And(op, np_, ov != nv), nv, ov))
        return res_p, res_v

    rp0, rv0 = apply_key(op0, ov0, np0, nv0)
    rp1, rv1 = apply_key(op1, ov1, np1, nv1)
    s.push()
    s.add(z3.Or(rp0 != np0, z3.And(np0, rv0 != nv0), rp1 != np1, z3.And(np1, rv1 != nv1)))
    assert s.check() == z3.unsat
    s.pop()

    len_o, len_n = z3.Ints("len_o len_n")
    oid0, oid1 = z3.Ints("oid0 oid1")
    nid0, nid1 = z3.Ints("nid0 nid1")
    oval0, oval1 = z3.Ints("oval0 oval1")
    nval0, nval1 = z3.Ints("nval0 nval1")

    s.add(len_o >= 0, len_o <= 2, len_n >= 0, len_n <= 2)
    s.add(oid0 >= 0, oid0 <= 2, oid1 >= 0, oid1 <= 2)
    s.add(nid0 >= 0, nid0 <= 2, nid1 >= 0, nid1 <= 2)
    s.add(z3.Implies(len_o == 2, oid0 != oid1))
    s.add(z3.Implies(len_n == 2, nid0 != nid1))

    def apply_id_slot(target_id: Any, target_val: Any) -> Any:
        in0 = z3.And(len_o >= 1, oid0 == target_id)
        in1 = z3.And(len_o >= 2, oid1 == target_id)
        found = z3.Or(in0, in1)
        old_v = z3.If(in0, oval0, oval1)
        return z3.If(z3.Not(found), target_val, z3.If(old_v == target_val, old_v, target_val))

    rv_id0 = apply_id_slot(nid0, nval0)
    rv_id1 = apply_id_slot(nid1, nval1)
    s.add(z3.Or(z3.And(len_n >= 1, rv_id0 != nval0), z3.And(len_n >= 2, rv_id1 != nval1)))
    assert s.check() == z3.unsat


# ---------------------------------------------------------------------------
# 2. BOUNDED-CHECKED invariants (BFS finite-state model & Hypothesis Session)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _MCState:
    cur: int
    undo: tuple[tuple[Any, ...], ...]
    redo: tuple[tuple[Any, ...], ...]
    undo_tip: int | None
    redo_tip: int | None
    lock: int
    cmd_before: int | None


def _mc_materialize(stack: tuple[tuple[Any, ...], ...], idx: int) -> int | None:
    if idx < 0 or idx >= len(stack):
        return None
    full_at = idx
    while full_at >= 0 and stack[full_at][0] != "snap":
        full_at -= 1
    if full_at < 0:
        return None
    current = stack[full_at][1]
    for cursor in range(full_at + 1, idx + 1):
        entry = stack[cursor]
        if entry[0] == "snap":
            current = entry[1]
        else:
            _, expected_from, target = entry
            assert current == expected_from
            current = target
    return current


def _mc_store(
    stack: tuple[tuple[Any, ...], ...], tip: int | None, snap: int, full_every: int
) -> tuple[tuple[tuple[Any, ...], ...], int]:
    use_full = (not stack) or (tip is None) or (len(stack) % full_every == 0)
    entry: tuple[Any, ...] = ("snap", snap) if (use_full or tip == snap) else ("patch", tip, snap)
    return stack + (entry,), snap


def _mc_trim(stack: tuple[tuple[Any, ...], ...], max_undo: int) -> tuple[tuple[Any, ...], ...]:
    extra = len(stack) - max_undo
    if extra <= 0:
        return stack
    head_val = _mc_materialize(stack, extra)
    assert head_val is not None
    return (("snap", head_val),) + stack[extra + 1 :]


def _mc_sync_tip(stack: tuple[tuple[Any, ...], ...]) -> int | None:
    if not stack:
        return None
    if stack[-1][0] == "snap":
        return stack[-1][1]
    return _mc_materialize(stack, len(stack) - 1)


def _mc_obs(s: _MCState) -> tuple[Any, ...]:
    return (
        s.cur,
        tuple(_mc_materialize(s.undo, i) for i in range(len(s.undo))),
        tuple(_mc_materialize(s.redo, i) for i in range(len(s.redo))),
        s.undo_tip,
        s.redo_tip,
        s.lock,
        s.cmd_before,
    )


def _mc_undo(s: _MCState, full_every: int, max_undo: int) -> _MCState:
    base_cur = s.cmd_before if (s.lock > 0 and s.cmd_before is not None) else s.cur
    if not s.undo:
        return _MCState(base_cur, s.undo, s.redo, s.undo_tip, s.redo_tip, 0, None)
    restore = s.undo_tip if s.undo_tip is not None else _mc_materialize(s.undo, len(s.undo) - 1)
    assert restore is not None
    popped = s.undo[:-1]
    stored_redo, new_redo_tip = _mc_store(s.redo, s.redo_tip, base_cur, full_every)
    return _MCState(
        restore,
        popped,
        _mc_trim(stored_redo, max_undo),
        _mc_sync_tip(popped),
        new_redo_tip,
        0,
        None,
    )


def _mc_redo(s: _MCState, full_every: int, max_undo: int) -> _MCState:
    base_cur = s.cmd_before if (s.lock > 0 and s.cmd_before is not None) else s.cur
    if not s.redo:
        return _MCState(base_cur, s.undo, s.redo, s.undo_tip, s.redo_tip, 0, None)
    restore = s.redo_tip if s.redo_tip is not None else _mc_materialize(s.redo, len(s.redo) - 1)
    assert restore is not None
    popped = s.redo[:-1]
    stored_undo, new_undo_tip = _mc_store(s.undo, s.undo_tip, base_cur, full_every)
    return _MCState(
        restore,
        _mc_trim(stored_undo, max_undo),
        popped,
        new_undo_tip,
        _mc_sync_tip(popped),
        0,
        None,
    )


def test_bfs_compact_history_model_invariants() -> None:
    """BOUNDED-CHECKED: exact BFS over TLA+ model (|States|=3, FULL_EVERY=2, MAX_UNDO=4, MaxLock=2)."""
    states = (0, 1, 2)
    full_every = 2
    max_undo = 4
    max_lock = 2

    visited: set[_MCState] = set()
    queue: deque[_MCState] = deque()
    for d in states:
        s0 = _MCState(d, (), (), None, None, 0, None)
        visited.add(s0)
        queue.append(s0)

    while queue:
        s = queue.popleft()
        assert len(s.undo) <= max_undo
        assert len(s.redo) <= max_undo
        assert len(s.undo) + len(s.redo) <= max_undo
        if not s.undo:
            assert s.undo_tip is None
        else:
            assert s.undo_tip == _mc_materialize(s.undo, len(s.undo) - 1)
            assert any(e[0] == "snap" for e in s.undo[:1])
        if not s.redo:
            assert s.redo_tip is None
        else:
            assert s.redo_tip == _mc_materialize(s.redo, len(s.redo) - 1)
            assert any(e[0] == "snap" for e in s.redo[:1])

        if s.lock == 0:
            if s.redo:
                assert _mc_obs(_mc_undo(_mc_redo(s, full_every, max_undo), full_every, max_undo)) == _mc_obs(s)
            if s.undo:
                assert _mc_obs(_mc_redo(_mc_undo(s, full_every, max_undo), full_every, max_undo)) == _mc_obs(s)

        nexts: list[_MCState] = []
        if s.lock == 0:
            for d in states:
                if d != s.cur:
                    stored, new_tip = _mc_store(s.undo, s.undo_tip, s.cur, full_every)
                    ns = _MCState(d, _mc_trim(stored, max_undo), (), new_tip, None, 0, None)
                    assert ns.redo == () and ns.redo_tip is None
                    nexts.append(ns)
        if s.lock < max_lock:
            nexts.append(
                _MCState(s.cur, s.undo, s.redo, s.undo_tip, s.redo_tip, s.lock + 1, s.cur if s.lock == 0 else s.cmd_before)
            )
        if s.lock > 0:
            for d in states:
                nexts.append(_MCState(d, s.undo, s.redo, s.undo_tip, s.redo_tip, s.lock, s.cmd_before))
            if s.lock > 1:
                nexts.append(_MCState(s.cur, s.undo, s.redo, s.undo_tip, s.redo_tip, s.lock - 1, s.cmd_before))
                nexts.append(_MCState(s.cur, s.undo, s.redo, s.undo_tip, s.redo_tip, s.lock - 1, s.cmd_before))
            else:
                if s.cmd_before is not None and s.cmd_before != s.cur:
                    stored, new_tip = _mc_store(s.undo, s.undo_tip, s.cmd_before, full_every)
                    nexts.append(_MCState(s.cur, _mc_trim(stored, max_undo), (), new_tip, None, 0, None))
                else:
                    nexts.append(_MCState(s.cur, s.undo, s.redo, s.undo_tip, s.redo_tip, 0, None))
                restored_cur = s.cmd_before if s.cmd_before is not None else s.cur
                nexts.append(_MCState(restored_cur, s.undo, s.redo, s.undo_tip, s.redo_tip, 0, None))
            restored_cur = s.cmd_before if s.cmd_before is not None else s.cur
            nexts.append(_MCState(restored_cur, s.undo, s.redo, s.undo_tip, s.redo_tip, 0, None))
        nexts.append(_mc_undo(s, full_every, max_undo))
        nexts.append(_mc_redo(s, full_every, max_undo))

        for nxt in nexts:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)

    assert len(visited) == 6741


def test_history_duplicate_ids_and_tuple_values() -> None:
    """BOUNDED-CHECKED: duplicate IDs fallback and tuple values round-trip in history.py."""
    old_dup = [{"id": "a", "x": 1}, {"id": "a", "x": 2}]
    new_dup = [{"id": "a", "x": 1}]
    assert _exact_equal(apply_value(old_dup, diff_value(old_dup, new_dup)), new_dup)

    old_tup = {"pt": (1, 2), "t": ("set", 3)}
    new_tup = {"pt": (1, 4), "t": ("set", 5)}
    assert _exact_equal(apply_value(old_tup, diff_value(old_tup, new_tup)), new_tup)


def test_session_boundary_crossing_full_every_and_max_undo() -> None:
    """BOUNDED-CHECKED: 95 moves cross FULL_EVERY=16 and MAX_UNDO=80 with exact undo/redo."""
    assert FULL_EVERY == 16
    s = _new_session("Boundary80")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=10.0, snap=False)
    states: list[dict[str, Any]] = []
    for i in range(95):
        states.append(_session_full_state(s))
        s.move("S1", float(20 + i), float(10 + (i % 7)), snap=False)
        assert len(s._undo) <= s.MAX_UNDO
        assert isinstance(s._undo[0].get("snap"), dict)
        assert s._undo_tip == s._materialize(s._undo, len(s._undo) - 1, None)

    assert len(s._undo) == s.MAX_UNDO == 80
    final = _session_full_state(s)
    for idx, expected_pre in enumerate(reversed(states[-80:])):
        cur_before = _session_full_state(s)
        assert s.undo()
        assert _session_full_state(s) == expected_pre
        if idx in (0, 1, 15, 16, 17, 78, 79):
            assert s.redo()
            assert _session_full_state(s) == cur_before
            assert s.undo()
            assert _session_full_state(s) == expected_pre
    assert not s.undo()
    for _ in range(80):
        assert s.redo()
    assert _session_full_state(s) == final
    assert not s.can_redo()


def test_hypothesis_stateful_session_undo_redo() -> None:
    """BOUNDED-CHECKED: Hypothesis stateful machine across tracked Session edits, nested command, trim, undo/redo."""
    pytest.importorskip("hypothesis")
    from hypothesis import HealthCheck, settings
    from hypothesis import strategies as st
    from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

    def stack_sig(stack: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for entry in stack:
            item = {"name": entry.get("name")}
            if "snap" in entry:
                item["snap"] = {k: (id(v) if k == "catalog" else copy.deepcopy(v)) for k, v in entry["snap"].items()}
            if "patch" in entry:
                item["patch"] = copy.deepcopy(entry["patch"])
            out.append(item)
        return out

    class Machine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            self.session = _new_session("Hypo")
            self.session.MAX_UNDO = 18
            self.seq = 0

        def _check_post_edit(self, before: dict[str, Any]) -> None:
            assert not self.session.can_redo()
            assert self.session._redo_tip is None
            assert self.session.undo()
            assert _session_full_state(self.session) == before
            assert self.session.redo()

        @rule(
            lib=st.sampled_from(["iec.operators.pb_no", "iec.operators.pb_nc", "iec.contactors.coil"]),
            x=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
            y=st.floats(min_value=10.0, max_value=150.0, allow_nan=False, allow_infinity=False),
        )
        def place(self, lib: str, x: float, y: float) -> None:
            before = _session_full_state(self.session)
            self.session.place(lib, x=round(x, 2), y=round(y, 2), snap=False)
            self._check_post_edit(before)

        @rule(idx=st.integers(min_value=0, max_value=20), dx=st.integers(min_value=1, max_value=25))
        def move(self, idx: int, dx: int) -> None:
            comps = self.session.sheet().components
            if not comps:
                return
            c = comps[idx % len(comps)]
            before = _session_full_state(self.session)
            self.session.move(c.id, round(c.x + dx, 2), round(c.y + 3.0, 2), snap=False)
            self._check_post_edit(before)

        @rule(idx=st.integers(min_value=0, max_value=20))
        def delete_comp(self, idx: int) -> None:
            comps = self.session.sheet().components
            if not comps:
                return
            c = comps[idx % len(comps)]
            before = _session_full_state(self.session)
            self.session.delete_component(c.id)
            self._check_post_edit(before)

        @rule(i=st.integers(min_value=0, max_value=20), j=st.integers(min_value=0, max_value=20))
        def wire(self, i: int, j: int) -> None:
            comps = self.session.sheet().components
            if len(comps) < 2:
                return
            c1, c2 = comps[i % len(comps)], comps[j % len(comps)]
            if c1.id == c2.id:
                return
            d1, d2 = self.session.catalog.get(c1.library_id), self.session.catalog.get(c2.library_id)
            if not d1.pins or not d2.pins:
                return
            before = _session_full_state(self.session)
            try:
                self.session.wire(f"{c1.id}.{d1.pins[0].id}", f"{c2.id}.{d2.pins[0].id}")
            except Exception:
                return
            self._check_post_edit(before)

        @rule()
        def nested_cmd(self) -> None:
            before = _session_full_state(self.session)
            with self.session.command("outer"):
                c = self.session.place("iec.operators.pb_no", x=45.0, y=45.0, snap=False)
                with self.session.command("inner"):
                    self.session.move(c.id, 60.0, 60.0, snap=False)
            self._check_post_edit(before)

        @rule()
        def failing_top_level_undoable(self) -> None:
            before = _session_full_state(self.session)
            undo_b = stack_sig(self.session._undo)
            redo_b = stack_sig(self.session._redo)

            def boom() -> None:
                self.session.project.sheets[0].title = "BROKEN"
                raise RuntimeError("boom")

            try:
                self.session._undoable("boom", "boom", boom)
            except RuntimeError:
                pass
            assert _session_full_state(self.session) == before
            assert stack_sig(self.session._undo) == undo_b
            assert stack_sig(self.session._redo) == redo_b

        @rule()
        def switch_or_add_sheet(self) -> None:
            ids = [sh.id for sh in self.session.project.sheets]
            if len(ids) < 3:
                self.seq += 1
                sid = f"sh{self.seq}"
                if sid in ids:
                    return
                before = _session_full_state(self.session)
                self.session.add_sheet(sid, title=f"S {self.seq}")
                self._check_post_edit(before)
            else:
                target = ids[self.seq % len(ids)]
                self.seq += 1
                if target != self.session.active_sheet_id:
                    depth = len(self.session._undo)
                    self.session.set_active_sheet(target)
                    assert len(self.session._undo) == depth

        @rule()
        def undo_step(self) -> None:
            if not self.session.can_undo():
                assert not self.session.undo()
                return
            before = _session_full_state(self.session)
            assert self.session.undo()
            after_u = _session_full_state(self.session)
            assert self.session.redo()
            assert _session_full_state(self.session) == before
            assert self.session.undo()
            assert _session_full_state(self.session) == after_u

        @rule()
        def redo_step(self) -> None:
            if not self.session.can_redo():
                assert not self.session.redo()
                return
            before = _session_full_state(self.session)
            assert self.session.redo()
            after_r = _session_full_state(self.session)
            assert self.session.undo()
            assert _session_full_state(self.session) == before
            assert self.session.redo()
            assert _session_full_state(self.session) == after_r

        @invariant()
        def check_stacks(self) -> None:
            s = self.session
            assert len(s._undo) <= s.MAX_UNDO
            assert len(s._redo) <= s.MAX_UNDO
            assert len(s._undo) + len(s._redo) <= s.MAX_UNDO
            assert s._history_lock == 0
            assert not s._restoring
            for stack, tip in ((s._undo, s._undo_tip), (s._redo, s._redo_tip)):
                if not stack:
                    assert tip is None
                else:
                    assert isinstance(stack[0].get("snap"), dict)
                    assert tip == s._materialize(stack, len(stack) - 1, None)

    TestMachine = Machine.TestCase
    TestMachine.settings = settings(
        max_examples=20,
        stateful_step_count=25,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )
    TestMachine().runTest()


# ---------------------------------------------------------------------------
# 3. COUNTEREXAMPLE invariants (strict xfail on 8ee58c0)
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: diff_value/apply_value conflates bool/int/float and signed zero via ==",
)
def test_ce1_history_preserves_exact_python_types_and_signed_zero() -> None:
    """diff_value/apply_value must preserve bool vs int, float vs int, and -0.0 vs 0.0."""
    cases: list[tuple[Any, Any]] = [
        ({"flag": 1}, {"flag": True}),
        ({"count": 0}, {"count": 0.0}),
        ({"z": 0.0}, {"z": -0.0}),
        ([{"id": "a", "val": 1}, {"id": "b", "val": 2}], [{"id": "a", "val": True}, {"id": "b", "val": 3}]),
    ]
    for old, new in cases:
        res = apply_value(old, diff_value(old, new))
        assert _exact_equal(res, new)


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: Session.set_component_properties(1 -> True) skips undo due to 1 == True",
)
def test_ce1b_session_properties_bool_vs_int_pushes_undo() -> None:
    """Changing a component property from int 1 to bool True must record an undo step."""
    s = _new_session("PropType")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=10.0, snap=False)
    s.sheet().component("S1").properties["flag"] = 1
    s.checkpoint("before_bool")
    depth = len(s._undo)
    s.set_component_properties("S1", {"flag": True})
    assert len(s._undo) == depth + 1


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: diff_value/apply_value shares mutable references without copying",
)
def test_ce2_history_patch_and_applied_value_are_mutation_isolated() -> None:
    """Mutating `new` after diff_value must not corrupt apply_value(old, patch)."""
    old = {"a": 1}
    new: dict[str, Any] = {"a": 1, "nested": {"k": 10}}
    expected = copy.deepcopy(new)
    patch = diff_value(old, new)
    new["nested"]["k"] = 999
    assert apply_value(old, patch) == expected


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: diff_value(nan1, nan2) is not None and == fails for NaN",
)
def test_ce3_history_nan_reflexivity() -> None:
    """diff_value on equal NaN structures should be None (reflexive)."""
    assert diff_value({"x": float("nan")}, {"x": float("nan")}) is None


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: failing Session.place appends component before panel check and commits in finally",
)
def test_ce4_failed_place_rolls_back_and_preserves_redo() -> None:
    """A failing Session.place must roll back partial mutation, skip undo push, and keep _redo."""
    s = _new_session("PlaceFail")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=10.0, snap=False)
    s.place("iec.operators.pb_nc", ref="S2", x=20.0, y=20.0, snap=False)
    assert s.undo()
    assert s.can_redo()
    undo_len = len(s._undo)
    with pytest.raises(ValueError):
        s.place("iec.operators.pb_no", ref="S3", x=30.0, y=30.0, panel="NONEXISTENT_PANEL")
    assert all(c.id != "S3" for c in s.sheet().components)
    assert len(s._undo) == undo_len
    assert s.can_redo()


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: drop_wire_routes mutates project without pushing an undo step",
)
def test_ce5_untracked_mutator_drop_wire_routes_records_undo() -> None:
    """Public mutating Session methods like drop_wire_routes must record an undo step."""
    s = _new_session("Untracked")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=10.0, snap=False)
    s.place("iec.contactors.coil", ref="K1", x=40.0, y=10.0, snap=False)
    w = s.wire("S1.14", "K1.A1")
    s.set_wire_route(w.id, [(15.0, 10.0), (35.0, 10.0)])
    depth = len(s._undo)
    assert s.drop_wire_routes() == 1
    assert len(s._undo) == depth + 1
    assert s.undo()
    assert s.find_wire(wire_id=w.id).points == [(15.0, 10.0), (35.0, 10.0)]


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: _cancel_command skips _restore_history when only active_sheet_id/_wire_seq changed",
)
def test_ce6_failed_undoable_restores_active_sheet_and_wire_seq() -> None:
    """A failed _undoable must restore active_sheet_id and _wire_seq even if project is unchanged."""
    s = _new_session("CancelSeq")
    s.add_sheet("s2", title="Sheet 2")
    s.set_active_sheet("main")
    s._wire_seq = 5

    def fail() -> None:
        s.active_sheet_id = "s2"
        s._wire_seq = 99
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        s._undoable("fail", "fail", fail)
    assert s.active_sheet_id == "main"
    assert s._wire_seq == 5


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: nested failing _undoable calls end_command instead of rolling back",
)
def test_ce7_nested_failing_undoable_rolls_back_inner_mutation() -> None:
    """A failing _undoable must roll back its partial mutation even inside an outer command."""
    s = _new_session("NestedFail")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=10.0, snap=False)

    def partial_boom() -> None:
        s.sheet().component("S1").x = 999.0
        raise RuntimeError("inner fail")

    with s.command("outer"):
        with pytest.raises(RuntimeError):
            s._undoable("inner", "inner", partial_boom)
        assert s.sheet().component("S1").x == 10.0


@pytest.mark.xfail(
    strict=True,
    reason="COUNTEREXAMPLE on 8ee58c0: _entry_snap uses stack.index(entry) equality instead of identity",
)
def test_ce8_entry_snap_matches_materialize_on_duplicate_patch_entries() -> None:
    """_entry_snap(stack[i]) must equal _materialize(stack, i, None) even when patches repeat."""
    s = _new_session("Collision")
    s.place("iec.operators.pb_no", ref="S1", x=10.0, y=0.0, snap=False)
    s.move("S1", 20.0, 0.0, snap=False)
    s.move("S1", 20.0, 5.0, snap=False)
    s.move("S1", 10.0, 5.0, snap=False)
    s.move("S1", 20.0, 5.0, snap=False)
    s.move("S1", 10.0, 5.0, snap=False)
    assert s._undo[2] == s._undo[5]
    assert s._entry_snap(s._undo[5]) == s._materialize(s._undo, 5, None)
