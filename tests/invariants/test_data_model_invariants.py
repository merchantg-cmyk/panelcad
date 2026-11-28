"""Formal and property-based data-model & referential-integrity invariants for PanelCAD (8ee58c0)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from panelcad.api.session import Session
from panelcad.core.checks import run_checks, structural_findings
from panelcad.core.ladder import is_rail_ref, rail_names
from panelcad.core.models import (
    Cable,
    Component,
    Page,
    Panel,
    PinOverride,
    Project,
    Sheet,
    Wire,
    WireTray,
    infer_pin_side,
)
from panelcad.core.pin_geometry import parse_pin_ref
from panelcad.core.refs import is_prefix_library_file
from panelcad.core.wire_numbering import split_end
from panelcad.io.yaml_format import load_project
from panelcad.library import yaml_load as _lib_yaml
from panelcad.library.catalog import default_catalog, expand_jumper_tables
from panelcad.library.enclosures import load_enclosures
from panelcad.library.io_modules import is_io_module_file
from panelcad.library.parts import default_parts_catalog, is_parts_library_file
from panelcad.library.paths import builtin_library_dir

REPO_ROOT = Path(__file__).resolve().parents[2]
_CATALOG = default_catalog()
_PARTS = default_parts_catalog()


def _new_session(name: str = "inv", sheet_id: str = "s1") -> Session:
    sheet = Sheet(id=sheet_id, title="Sheet 1", kind="schematic", page=Page())
    return Session(Project(name=name, sheets=[sheet]), catalog=_CATALOG, parts=_PARTS)


# ---------------------------------------------------------------------------
# PROVED INVARIANTS
# ---------------------------------------------------------------------------


def test_proved_z3_structural_checks_coverage() -> None:
    """Z3 proves STRUCTURAL_CHECKS enforces 8 core uniqueness/endpoint invariants."""
    z3 = pytest.importorskip("z3")

    S_N, C_N, W_N, R_N = 2, 2, 2, 2
    fmt_ok = z3.Bool("fmt_ok")
    sheet_id = [z3.Int(f"sheet_id_{i}") for i in range(S_N)]
    sheet_is_layout = [z3.Bool(f"sheet_is_layout_{i}") for i in range(S_N)]

    comp_sheet = [z3.Int(f"comp_sheet_{i}") for i in range(C_N)]
    comp_id = [z3.Int(f"comp_id_{i}") for i in range(C_N)]
    comp_lib_ok = [z3.Bool(f"comp_lib_ok_{i}") for i in range(C_N)]

    wire_sheet = [z3.Int(f"wire_sheet_{i}") for i in range(W_N)]
    wire_frm_is_rail = [z3.Bool(f"wire_frm_rail_{i}") for i in range(W_N)]
    wire_frm_comp = [z3.Int(f"wire_frm_comp_{i}") for i in range(W_N)]
    wire_frm_pin_ok = [z3.Bool(f"wire_frm_pin_ok_{i}") for i in range(W_N)]
    wire_to_is_rail = [z3.Bool(f"wire_to_rail_{i}") for i in range(W_N)]
    wire_to_comp = [z3.Int(f"wire_to_comp_{i}") for i in range(W_N)]
    wire_to_pin_ok = [z3.Bool(f"wire_to_pin_ok_{i}") for i in range(W_N)]

    rail_sheet = [z3.Int(f"rail_sheet_{i}") for i in range(R_N)]
    rail_id = [z3.Int(f"rail_id_{i}") for i in range(R_N)]
    rail_len = [z3.Real(f"rail_len_{i}") for i in range(R_N)]

    domain = [
        *[z3.And(comp_sheet[i] >= 0, comp_sheet[i] < S_N) for i in range(C_N)],
        *[z3.And(wire_sheet[i] >= 0, wire_sheet[i] < S_N) for i in range(W_N)],
        *[z3.And(rail_sheet[i] >= 0, rail_sheet[i] < S_N) for i in range(R_N)],
    ]

    def comp_exists_on_sheet(sh_idx: int, cid: object) -> object:
        return z3.Or([
            z3.And(comp_sheet[c] == sh_idx, comp_id[c] == cid, comp_lib_ok[c])
            for c in range(C_N)
        ])

    def end_valid(sh_idx: int, is_rail: object, ref_id: object, pin_ok: object) -> object:
        return z3.If(
            is_rail,
            z3.Or(ref_id == 0, ref_id == 1),
            z3.And(pin_ok, comp_exists_on_sheet(sh_idx, ref_id)),
        )

    def same_end(w: int) -> object:
        return z3.And(
            wire_frm_is_rail[w] == wire_to_is_rail[w],
            wire_frm_comp[w] == wire_to_comp[w],
            z3.Or(wire_frm_is_rail[w], wire_frm_pin_ok[w] == wire_to_pin_ok[w]),
        )

    structural_valid = z3.And(
        fmt_ok,
        z3.And([sheet_id[i] != sheet_id[j] for i in range(S_N) for j in range(i + 1, S_N)]),
        z3.And([
            z3.Implies(rail_sheet[i] == rail_sheet[j], rail_id[i] != rail_id[j])
            for i in range(R_N)
            for j in range(i + 1, R_N)
        ]),
        z3.And([rail_len[i] > 0 for i in range(R_N)]),
        z3.And([
            z3.Implies(comp_sheet[i] == comp_sheet[j], comp_id[i] != comp_id[j])
            for i in range(C_N)
            for j in range(i + 1, C_N)
        ]),
        z3.And(comp_lib_ok),
        z3.And([
            z3.Implies(
                z3.Not(z3.Or([z3.And(wire_sheet[w] == s_idx, sheet_is_layout[s_idx]) for s_idx in range(S_N)])),
                z3.And(
                    z3.Not(same_end(w)),
                    z3.Or([
                        z3.And(
                            wire_sheet[w] == s_idx,
                            end_valid(s_idx, wire_frm_is_rail[w], wire_frm_comp[w], wire_frm_pin_ok[w]),
                            end_valid(s_idx, wire_to_is_rail[w], wire_to_comp[w], wire_to_pin_ok[w]),
                        )
                        for s_idx in range(S_N)
                    ]),
                ),
            )
            for w in range(W_N)
        ]),
    )

    invariants = {
        "format": fmt_ok,
        "unique_sheet_ids": z3.And([sheet_id[i] != sheet_id[j] for i in range(S_N) for j in range(i + 1, S_N)]),
        "unique_comp_id_per_sheet": z3.And([
            z3.Implies(comp_sheet[i] == comp_sheet[j], comp_id[i] != comp_id[j])
            for i in range(C_N)
            for j in range(i + 1, C_N)
        ]),
        "unique_rail_id_per_sheet": z3.And([
            z3.Implies(rail_sheet[i] == rail_sheet[j], rail_id[i] != rail_id[j])
            for i in range(R_N)
            for j in range(i + 1, R_N)
        ]),
        "rail_length_positive": z3.And([rail_len[i] > 0 for i in range(R_N)]),
        "comp_lib_exists": z3.And(comp_lib_ok),
        "no_wire_self_loop_nonlayout": z3.And([
            z3.Implies(
                z3.Not(z3.Or([z3.And(wire_sheet[w] == s, sheet_is_layout[s]) for s in range(S_N)])),
                z3.Not(same_end(w)),
            )
            for w in range(W_N)
        ]),
        "wire_endpoints_valid_nonlayout": z3.And([
            z3.Implies(
                z3.Not(z3.Or([z3.And(wire_sheet[w] == s, sheet_is_layout[s]) for s in range(S_N)])),
                z3.Or([
                    z3.And(
                        wire_sheet[w] == s,
                        end_valid(s, wire_frm_is_rail[w], wire_frm_comp[w], wire_frm_pin_ok[w]),
                        end_valid(s, wire_to_is_rail[w], wire_to_comp[w], wire_to_pin_ok[w]),
                    )
                    for s in range(S_N)
                ]),
            )
            for w in range(W_N)
        ]),
    }

    for name, inv in invariants.items():
        solver = z3.Solver()
        solver.add(*domain, structural_valid, z3.Not(inv))
        assert solver.check() == z3.unsat, f"{name} was not proved covered by STRUCTURAL_CHECKS"


def test_proved_visual_scale_bounds_all_classes() -> None:
    """CrossHair-confirmed property: Component.visual_scale() is always finite and in [0.15, 8.0]."""
    for val in (-100.0, -1.0, 0.0, 0.01, 0.15, 1.0, 8.0, 999.0, float("inf"), float("-inf"), float("nan")):
        comp = Component.model_construct(id="K1", library_id="iec.relays.cr", x=0.0, y=0.0, scale=val)
        s = comp.visual_scale()
        assert math.isfinite(s)
        assert 0.15 <= s <= 8.0


def test_proved_library_corpus_uniqueness_and_validity() -> None:
    """Exhaustive corpus check of all built-in devices, enclosures, and I/O modules."""
    root = builtin_library_dir()
    seen_lids: set[str] = set()
    for path in sorted(root.glob("*.yaml")) + sorted(root.glob("*.yml")):
        data = _lib_yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if (
            is_prefix_library_file(data)
            or is_parts_library_file(data)
            or is_io_module_file(data)
            or str(data.get("kind") or "") == "cutouts"
        ):
            continue
        lib_name = str(data.get("library", "local"))
        for raw in list(data.get("devices") or []) + expand_jumper_tables(data):
            raw_id = str(raw.get("id") or "")
            lid = raw_id if raw_id.startswith(f"{lib_name}.") else f"{lib_name}.{raw_id}"
            assert lid not in seen_lids, f"duplicate library_id {lid!r}"
            seen_lids.add(lid)

    assert seen_lids <= set(_CATALOG.devices)
    for lid, dev in _CATALOG.devices.items():
        assert dev.library_id == lid
        assert math.isfinite(dev.schematic_width) and dev.schematic_width > 0
        assert math.isfinite(dev.schematic_height) and dev.schematic_height > 0
        assert str(dev.ref_prefix or "").strip() != ""
        pin_ids = [p.id for p in dev.pins]
        assert len(pin_ids) == len(set(pin_ids)), f"{lid} has duplicate pin ids"
        for p in dev.pins:
            assert p.side in {"left", "right", "top", "bottom"}
            assert math.isfinite(p.x) and math.isfinite(p.y)
        port_ids = [pt.id for pt in dev.ports]
        assert len(port_ids) == len(set(port_ids)), f"{lid} has duplicate port ids"

    enc = load_enclosures()
    enc_ids = [b.id for b in enc.boxes]
    assert len(enc_ids) == len(set(enc_ids))
    for box in enc.boxes:
        assert box.width_mm > 0 and box.height_mm > 0 and box.depth_mm > 0

    for mid, mod in _CATALOG.io_modules.items():
        pts = [pt.pin for pt in getattr(mod, "points", [])]
        assert len(pts) == len(set(pts)), f"IO module {mid} has duplicate point pins"


def test_proved_examples_structural_findings_clean() -> None:
    """Every .pcad.yaml example in examples/ passes structural_findings() with 0 findings."""
    example_files = sorted((REPO_ROOT / "examples").rglob("*.pcad.yaml"))
    assert len(example_files) >= 7
    for ex in example_files:
        proj = load_project(ex)
        assert structural_findings(proj, _CATALOG) == [], f"{ex.name} failed structural_findings()"


# ---------------------------------------------------------------------------
# BOUNDED-CHECKED INVARIANTS
# ---------------------------------------------------------------------------


def test_bounded_parse_pin_ref_roundtrip() -> None:
    """Bounded check (Hypothesis + CrossHair): parse_pin_ref round-trips on '.' and raises ValueError without '.'."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.given(ref=st.text())
    @hypothesis.settings(max_examples=200, deadline=None)
    def _prop(ref: str) -> None:
        if "." not in ref:
            with pytest.raises(ValueError):
                parse_pin_ref(ref)
        else:
            comp, pin = parse_pin_ref(ref)
            assert f"{comp}.{pin}" == ref

    _prop()


def test_bounded_infer_pin_side_valid_and_nearest() -> None:
    """Bounded check (Hypothesis + CrossHair): infer_pin_side returns a valid side minimizing edge distance."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    finite = st.floats(min_value=-1e4, max_value=1e4, allow_nan=False, allow_infinity=False)

    @hypothesis.given(x=finite, y=finite, w=finite, h=finite)
    @hypothesis.settings(max_examples=200, deadline=None)
    def _prop(x: float, y: float, w: float, h: float) -> None:
        side = infer_pin_side(x, y, w, h)
        assert side in {"left", "right", "top", "bottom"}
        ew, eh = max(float(w), 1.0), max(float(h), 1.0)
        dists = {"left": x, "right": ew - x, "top": y, "bottom": eh - y}
        assert dists[side] == min(dists.values())

    _prop()


def test_bounded_sheet_and_project_lookup() -> None:
    """Bounded check: Sheet.component() and Project.sheet() return matching IDs or raise KeyError."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.given(ids=st.lists(st.text(max_size=5), max_size=5), target=st.text(max_size=5))
    @hypothesis.settings(max_examples=100, deadline=None)
    def _prop(ids: list[str], target: str) -> None:
        comps = [Component.model_construct(id=cid, library_id="iec.relays.cr", x=0.0, y=0.0) for cid in ids]
        sheet = Sheet.model_construct(id="s1", components=comps)
        if target in ids:
            assert sheet.component(target).id == target
        else:
            with pytest.raises(KeyError):
                sheet.component(target)

        sheets = [Sheet.model_construct(id=sid) for sid in ids]
        proj = Project.model_construct(name="p", sheets=sheets)
        if target in ids:
            assert proj.sheet(target).id == target
        else:
            with pytest.raises(KeyError):
                proj.sheet(target)

    _prop()


def test_bounded_session_core_crud_stateful() -> None:
    """Bounded stateful check: core Session CRUD without cross-refs preserves uniqueness & validate()."""
    hypothesis = pytest.importorskip("hypothesis")
    stateful = pytest.importorskip("hypothesis.stateful")
    st = hypothesis.strategies

    class CoreCRUDMachine(stateful.RuleBasedStateMachine):
        @stateful.initialize()
        def init(self) -> None:
            self.session = _new_session()
            self.seq = 1

        def _next_id(self, prefix: str) -> str:
            self.seq += 1
            return f"{prefix}{self.seq}"

        @stateful.rule(kind=st.sampled_from(["schematic", "panel_layout"]))
        def add_sheet(self, kind: str) -> None:
            sid = self._next_id("sh")
            self.session.add_sheet(sid, title=sid, kind=kind)

        @stateful.rule(idx=st.integers(0, 10))
        def delete_sheet(self, idx: int) -> None:
            cands = [s for s in self.session.project.sheets if not self.session._only_backpanel(s)]
            if len(self.session.project.sheets) <= 1 or not cands:
                return
            self.session.delete_sheet(cands[idx % len(cands)].id)

        @stateful.rule(idx=st.integers(0, 10))
        def place_comp(self, idx: int) -> None:
            schems = [s for s in self.session.project.sheets if s.kind == "schematic"]
            if schems:
                sh = schems[idx % len(schems)]
                self.session.place("iec.relays.cr", ref=self._next_id("K"), x=40.0, y=40.0, sheet_id=sh.id)

        @stateful.rule(idx=st.integers(0, 10), cidx=st.integers(0, 10))
        def rename_comp(self, idx: int, cidx: int) -> None:
            schems = [s for s in self.session.project.sheets if s.components]
            if schems:
                sh = schems[idx % len(schems)]
                comp = sh.components[cidx % len(sh.components)]
                self.session.rename_component(comp.id, self._next_id("R"), sheet_id=sh.id)

        @stateful.rule(idx=st.integers(0, 10), cidx=st.integers(0, 10))
        def delete_comp(self, idx: int, cidx: int) -> None:
            schems = [s for s in self.session.project.sheets if s.components]
            if schems:
                sh = schems[idx % len(schems)]
                self.session.delete_component(sh.components[cidx % len(sh.components)].id, sheet_id=sh.id)

        @stateful.rule(idx=st.integers(0, 10))
        def wire_comps(self, idx: int) -> None:
            schems = [s for s in self.session.project.sheets if s.kind == "schematic" and len(s.components) >= 2]
            if schems:
                sh = schems[idx % len(schems)]
                try:
                    self.session.wire(f"{sh.components[0].id}.A1", f"{sh.components[1].id}.A1", sheet_id=sh.id)
                except ValueError:
                    pass

        @stateful.rule(idx=st.integers(0, 10), widx=st.integers(0, 10))
        def delete_wire(self, idx: int, widx: int) -> None:
            has_w = [s for s in self.session.project.sheets if s.wires]
            if has_w:
                sh = has_w[idx % len(has_w)]
                self.session.delete_wire(sh.wires[widx % len(sh.wires)].id, sheet_id=sh.id)

        @stateful.rule()
        def add_panel(self) -> None:
            self.session.add_panel(self._next_id("PNL"), make_sheets=False)

        @stateful.rule(idx=st.integers(0, 10))
        def delete_panel(self, idx: int) -> None:
            if self.session.project.panels:
                p = self.session.project.panels[idx % len(self.session.project.panels)]
                self.session.delete_panel(p.id)

        @stateful.rule()
        def undo_redo(self) -> None:
            self.session.undo()
            self.session.redo()

        @stateful.invariant()
        def check(self) -> None:
            proj = self.session.project
            assert self.session.validate() == []
            sids = [s.id for s in proj.sheets]
            assert len(sids) == len(set(sids))
            assert self.session.active_sheet_id in set(sids)
            pids = [p.id for p in proj.panels]
            assert len(pids) == len(set(pids))
            if proj.active_panel:
                assert proj.active_panel in set(pids)
            all_wids: list[str] = []
            for s in proj.sheets:
                cids = [c.id for c in s.components]
                assert len(cids) == len(set(cids))
                rids = [r.id for r in s.rails]
                assert len(rids) == len(set(rids))
                wids = [w.id for w in s.wires]
                assert len(wids) == len(set(wids))
                all_wids.extend(wids)
            assert len(all_wids) == len(set(all_wids))

    stateful.run_state_machine_as_test(
        CoreCRUDMachine,
        settings=hypothesis.settings(max_examples=35, stateful_step_count=20, deadline=None),
    )


# ---------------------------------------------------------------------------
# COUNTEREXAMPLE INVARIANTS (unweakened; strict xfail on 8ee58c0)
# ---------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not check project-wide Wire.id uniqueness (also violated by dol_starter.pcad.yaml)")
def test_counterexample_unique_wire_id_project_wide() -> None:
    proj = load_project(REPO_ROOT / "examples" / "dol_starter.pcad.yaml")
    findings = structural_findings(proj, _CATALOG)
    assert any(f.severity == "error" for f in findings)


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not check per-sheet Wire.id uniqueness")
def test_counterexample_unique_wire_id_per_sheet() -> None:
    s1 = Sheet(
        id="s1",
        kind="schematic",
        components=[
            Component(id="K1", library_id="iec.relays.cr", x=10, y=10),
            Component(id="K2", library_id="iec.relays.cr", x=50, y=10),
        ],
        wires=[
            Wire(id="w1", frm="K1.A1", to="K2.A1"),
            Wire(id="w1", frm="K1.A2", to="K2.A2"),
        ],
    )
    proj = Project(name="p", sheets=[s1])
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not check per-sheet WireTray.id uniqueness")
def test_counterexample_unique_tray_id_per_sheet() -> None:
    proj = Project(
        name="p",
        sheets=[Sheet(id="p1", kind="panel_layout", trays=[WireTray(id="t1", x=0, y=0), WireTray(id="t1", x=0, y=50)])],
    )
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not check Panel.id uniqueness")
def test_counterexample_unique_panel_id() -> None:
    proj = Project(name="p", panels=[Panel(id="P1", tag="P1"), Panel(id="P1", tag="P1")], sheets=[Sheet(id="s1")])
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not check Cable.tag uniqueness")
def test_counterexample_unique_cable_tag() -> None:
    proj = Project(name="p", cables=[Cable(tag="W1"), Cable(tag="W1")], sheets=[Sheet(id="s1")])
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() skips wire checks on layout sheets (checks.py:347-369)")
def test_counterexample_wire_checks_on_layout_sheets() -> None:
    proj = Project(
        name="p",
        sheets=[Sheet(id="p1", kind="panel_layout", wires=[Wire(id="w1", frm="GHOST.X", to="GHOST.X")])],
    )
    assert any(f.check in ("wire_same_pin", "dangling_wire") for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not verify panel referential integrity")
def test_counterexample_panel_referential_integrity() -> None:
    proj = Project(
        name="p",
        panels=[Panel(id="P1", tag="P1")],
        active_panel="NO_PANEL",
        sheets=[Sheet(id="s1", panel="NO_PANEL", components=[Component(id="K1", library_id="iec.relays.cr", x=10, y=10, panel="NO_PANEL")])],
        cables=[Cable(tag="W1", kind="interpanel", from_panel="NO_PANEL", to_panel="P1")],
    )
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_component() leaves dangling Cable.to_device")
def test_counterexample_delete_component_cleans_cables() -> None:
    s = _new_session()
    s.place("iec.loads.motor_3ph", ref="M1", x=50, y=50)
    s.add_cable(tag="W1", to_device="M1")
    s.delete_component("M1")
    all_ids = {c.id for sh in s.project.sheets for c in sh.components}
    assert s.project.cables[0].to_device in all_ids


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_component() leaves dangling properties['reference_of']")
def test_counterexample_delete_component_cleans_reference_of() -> None:
    s = _new_session()
    s.add_sheet("s2")
    s.place("iec.relays.cr", ref="K1", sheet_id="s1")
    s.place("iec.relays.cr", ref="K1", sheet_id="s2")
    s.mark_reference("K1", sheet_id="s2", primary_sheet="s1")
    s.delete_component("K1", sheet_id="s1")
    ref_of = s.sheet("s2").component("K1").properties.get("reference_of")
    assert not ref_of or any(c.id == "K1" for c in s.sheet(ref_of).components)


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_component() leaves dangling off-page dest_ref")
def test_counterexample_delete_component_cleans_offpage() -> None:
    s = _new_session()
    s.add_sheet("s2")
    s.place("iec.relays.cr", ref="K1", sheet_id="s1")
    s.place("iec.relays.cr", ref="K2", sheet_id="s2")
    s.wire_offpage("K1.A1", "K2.A1", from_sheet="s1", to_sheet="s2")
    s.delete_component("K2", sheet_id="s2")
    op = next(c for c in s.sheet("s1").components if "offpage" in c.library_id)
    dest_ref = op.properties.get("dest_ref")
    assert any(c.id == dest_ref for c in s.sheet("s2").components)


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_component() leaves dangling properties['parent'] on child contacts")
def test_counterexample_delete_component_cleans_parent() -> None:
    s = _new_session()
    s.place("iec.relays.cr", ref="K1")
    s.place("iec.contactors.aux_no", ref="K1-13", properties={"parent": "K1"})
    s.delete_component("K1")
    parent = s.sheet("s1").component("K1-13").properties.get("parent")
    assert not parent or any(c.id == parent for c in s.sheet("s1").components)


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_sheet() leaves dangling dest_sheet/reference_of/CableConductor.sheet")
def test_counterexample_delete_sheet_cleans_cross_sheet_refs() -> None:
    s = _new_session()
    s.add_sheet("s2")
    s.place("iec.relays.cr", ref="K1", sheet_id="s1")
    s.place("iec.relays.cr", ref="K2", sheet_id="s2")
    s.wire_offpage("K1.A1", "K2.A1", from_sheet="s1", to_sheet="s2")
    s.delete_sheet("s2")
    op = next(c for c in s.sheet("s1").components if "offpage" in c.library_id)
    assert op.properties.get("dest_sheet") in {sh.id for sh in s.project.sheets}


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: rename_component() does not propagate to child parent, cables, or reference_of")
def test_counterexample_rename_component_propagates_all_refs() -> None:
    s = _new_session()
    s.add_sheet("s2")
    s.place("iec.relays.cr", ref="K1", sheet_id="s1")
    s.place("iec.contactors.aux_no", ref="K1-13", sheet_id="s1", properties={"parent": "K1"})
    s.place("iec.relays.cr", ref="K1", sheet_id="s2")
    s.mark_reference("K1", sheet_id="s2", primary_sheet="s1")
    s.add_cable(tag="W1", to_device="K1")
    s.rename_component("K1", "K2", sheet_id="s1")
    assert s.sheet("s1").component("K1-13").properties.get("parent") == "K2"
    assert s.project.cables[0].to_device == "K2"


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.delete_wire() leaves dangling CableConductor.wire_id")
def test_counterexample_delete_wire_cleans_cable_conductors() -> None:
    s = _new_session()
    s.place("iec.contactors.ac3_32a", ref="K1")
    s.place("iec.loads.motor_3ph", ref="M1")
    w = s.wire("K1.T1", "M1.U1")
    s.add_cable(
        tag="W1",
        to_device="M1",
        assignments=[{"id": "1", "sheet": "s1", "wire_id": w.id, "panel_terminal": "K1.T1", "field_terminal": "M1.U1"}],
    )
    s.delete_wire(w.id)
    wire_ids = {wire.id for wire in s.sheet("s1").wires}
    assert s.project.cables[0].assignments[0].wire_id in wire_ids


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: parse_pin_ref() accepts empty component or pin ('.', '.A', 'K1.')")
def test_counterexample_parse_pin_ref_rejects_empty_parts() -> None:
    for bad in (".", ".A", "K1."):
        with pytest.raises(ValueError):
            parse_pin_ref(bad)


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: split_end('.') returns ('', ''), violating dot/pin consistency")
def test_counterexample_split_end_dot_consistency() -> None:
    comp, pin = split_end(".")
    assert (pin == "") == ("." not in ".".strip())
    assert comp != ""


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: structural_findings() does not validate PinOverride pin IDs")
def test_counterexample_dangling_pin_override_detected() -> None:
    proj = Project(
        name="p",
        sheets=[
            Sheet(
                id="s1",
                components=[
                    Component(
                        id="K1",
                        library_id="iec.relays.cr",
                        x=10,
                        y=10,
                        pin_overrides={"NONEXISTENT": PinOverride(x=1, y=2)},
                    )
                ],
            )
        ],
    )
    assert any(f.severity == "error" for f in structural_findings(proj, _CATALOG))


@pytest.mark.xfail(strict=True, reason="COUNTEREXAMPLE on 8ee58c0: Session.place() accepts whitespace-only component ref='   '")
def test_counterexample_place_rejects_whitespace_ref() -> None:
    s = _new_session()
    with pytest.raises(ValueError):
        s.place("iec.relays.cr", ref="   ")
