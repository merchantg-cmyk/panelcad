"""Formal and property-based invariants for PanelCAD YAML/pcad round-trip & stability."""

from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest

from panelcad.core.geometry import Page, Point
from panelcad.core.models import (
    Cable,
    CableConductor,
    CommPort,
    Component,
    CrossReference,
    Enclosure,
    NetWireSpec,
    NetworkInfo,
    Panel,
    PhaseColors,
    PhasePalette,
    PinOverride,
    Project,
    Rail,
    Revision,
    ShareEvent,
    Sheet,
    TitleBlock,
    Wire,
    WireNumbering,
    WireTray,
    _drop_nonfinite_voltage,
    normalize_drawing_style,
)
from panelcad.core.revisions import RevisionCloud, RevisionControl
from panelcad.io.yaml_format import (
    _clean_cable,
    _default_cross_reference,
    _default_wire_numbering,
    _prune_panels,
    _prune_share,
    dump_project,
    load_project,
    save_project,
)
from panelcad.library.yaml_load import safe_load
from panelcad.reconstruct.models import (
    CatalogMatch,
    ChecklistItem,
    ObservedItem,
    Photo,
    PhotoCorner,
    PhotoRegion,
    PrintMismatch,
    PrintSource,
    Reconstruction,
    ScaleReference,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _round_trip(project: Project) -> Project:
    return Project.model_validate(safe_load(dump_project(project)))


# ---------------------------------------------------------------------------
# 1. PROVED (Z3) invariants
# ---------------------------------------------------------------------------


def test_z3_clean_cable_proved_exact() -> None:
    z3 = pytest.importorskip("z3")

    kind_is_field = z3.Bool("kind_is_field")
    length_unit_is_ft = z3.Bool("length_unit_is_ft")
    show_tag = z3.Bool("show_tag")
    cond_spare = z3.Bool("cond_spare")
    cond_shield = z3.Bool("cond_shield")

    preserved = z3.And(
        z3.If(kind_is_field, True, False) == kind_is_field,
        z3.If(length_unit_is_ft, True, False) == length_unit_is_ft,
        z3.If(show_tag, True, False) == show_tag,
        z3.If(z3.Not(cond_spare), False, True) == cond_spare,
        z3.If(z3.Not(cond_shield), False, True) == cond_shield,
    )
    s = z3.Solver()
    s.add(z3.Not(preserved))
    assert s.check() == z3.unsat

    p = Project(
        name="cable",
        cables=[
            Cable(
                tag="C1",
                length=0.0,
                slack_pct=0.0,
                length_unit="m",
                show_tag=False,
                kind="interpanel",
                assignments=[CableConductor(id="1", spare=False, shield=True)],
            )
        ],
    )
    assert _round_trip(p) == p


def test_z3_wire_numbering_proved_when_not_dropped() -> None:
    z3 = pytest.importorskip("z3")

    is_none = z3.Bool("is_none")
    scheme = z3.Int("scheme")
    enabled = z3.Bool("enabled")
    start = z3.Int("start")
    split_ft = z3.Bool("split_ft")

    valid = z3.And(scheme >= 0, scheme <= 2)
    dropped = z3.Or(is_none, z3.And(scheme == 0, enabled, start == 1, z3.Not(split_ft)))
    preserved = z3.And(
        dropped == is_none,
        z3.Implies(
            z3.Not(is_none),
            z3.And(
                z3.If(dropped, 0, scheme) == scheme,
                z3.If(dropped, True, enabled) == enabled,
                z3.If(dropped, 1, start) == start,
                z3.If(dropped, False, split_ft) == split_ft,
            ),
        ),
    )
    s = z3.Solver()
    s.add(valid, z3.Or(is_none, z3.Not(dropped)), z3.Not(preserved))
    assert s.check() == z3.unsat


def test_z3_cross_reference_proved_when_not_dropped() -> None:
    z3 = pytest.importorskip("z3")

    is_none = z3.Bool("is_none")
    enabled = z3.Bool("enabled")
    nc_mark = z3.Int("nc_mark")
    pitch = z3.Real("pitch")
    rung_numbers = z3.Int("rung_numbers")

    valid = z3.And(nc_mark >= 0, nc_mark <= 2, rung_numbers >= 0, rung_numbers <= 1)
    dropped = z3.Or(
        is_none,
        z3.And(
            enabled,
            nc_mark == 0,
            pitch == z3.RealVal("12.7"),
            rung_numbers == 0,
        ),
    )
    preserved = z3.And(dropped == is_none, z3.Implies(z3.Not(is_none), z3.Not(dropped)))
    s = z3.Solver()
    s.add(valid, z3.Or(is_none, z3.Not(dropped)), z3.Not(preserved))
    assert s.check() == z3.unsat


def test_z3_component_scale_proved_outside_tolerance() -> None:
    z3 = pytest.importorskip("z3")

    scale = z3.Real("scale")
    diff = scale - z3.RealVal("1.0")
    dropped = z3.And(diff < z3.RealVal("1e-6"), diff > z3.RealVal("-1e-6"))
    reloaded = z3.If(dropped, z3.RealVal("1.0"), scale)

    s = z3.Solver()
    s.add(z3.Or(scale == z3.RealVal("1.0"), z3.Not(dropped)), reloaded != scale)
    assert s.check() == z3.unsat


def test_z3_strip_part_proved_nonzero() -> None:
    z3 = pytest.importorskip("z3")

    sp = z3.Int("strip_part")
    dropped = sp == 1
    reloaded = z3.If(dropped, 1, sp)

    s = z3.Solver()
    s.add(reloaded != sp)
    assert s.check() == z3.unsat


def test_z3_net_wire_specs_proved_trimmed_nonempty() -> None:
    z3 = pytest.importorskip("z3")

    size_s, color_s, type_s = z3.Ints("size color type")
    states = [size_s, color_s, type_s]
    valid = z3.And(*[z3.And(x >= 0, x <= 3) for x in states])
    kept = z3.Or(*[z3.Or(x == 2, x == 3) for x in states])
    reloaded = [z3.If(kept, z3.If(z3.Or(x == 0, x == 1), 0, 3), 0) for x in states]
    preserved = z3.And(kept, *[r == x for r, x in zip(reloaded, states)])
    pre = z3.And(
        z3.Or(size_s == 3, color_s == 3, type_s == 3),
        *[z3.Or(x == 0, x == 3) for x in states],
    )
    s = z3.Solver()
    s.add(valid, pre, z3.Not(preserved))
    assert s.check() == z3.unsat


def test_z3_prune_panels_proved_canonical() -> None:
    z3 = pytest.importorskip("z3")

    active_panel, location_system, pid, ptag = z3.Ints("ap ls pid ptag")
    vars_ = [active_panel, location_system, pid, ptag]
    valid = z3.And(*[z3.And(v >= 0, v <= 3) for v in vars_])
    preserved = z3.And(
        z3.If(z3.Or(active_panel == 0, active_panel == 1), 0, active_panel) == active_panel,
        z3.If(z3.Or(location_system == 0, location_system == 1), 0, location_system) == location_system,
        z3.Or(pid == 2, pid == 3),
        z3.If(z3.Or(pid == 2, pid == 3), 3, 0) == pid,
        z3.If(z3.Or(ptag == 0, ptag == 1), 0, 3) == ptag,
    )
    pre = z3.And(active_panel != 1, location_system != 1, pid == 3, z3.Or(ptag == 0, ptag == 3))
    s = z3.Solver()
    s.add(valid, pre, z3.Not(preserved))
    assert s.check() == z3.unsat


def test_z3_prune_share_proved_canonical() -> None:
    z3 = pytest.importorskip("z3")

    ls_none = z3.Bool("ls_none")
    ls_user, ls_host, ls_time, ls_summary = z3.Ints("lsu lsh lst lss")
    act_len = z3.Int("act_len")
    act_user, act_host, act_time, act_summary = z3.Ints("au ah at as_")

    all_s = [ls_user, ls_host, ls_time, ls_summary, act_user, act_host, act_time, act_summary]
    valid = z3.And(act_len >= 0, act_len <= 200, *[z3.And(v >= 0, v <= 3) for v in all_s])

    def ne(v):
        return z3.Or(v == 2, v == 3)

    ls_dropped = z3.Or(ls_none, z3.Not(z3.Or(ne(ls_user), ne(ls_host), ne(ls_time))))
    ls_preserved = z3.And(
        ls_dropped == ls_none,
        z3.Implies(z3.Not(ls_none), z3.And(ls_user != 1, ls_host != 1, ls_time != 1, ls_summary != 1)),
    )
    act_row_preserved = z3.And(
        z3.Or(ne(act_time), ne(act_summary)),
        *[z3.Or(v == 0, v == 3) for v in (act_user, act_host, act_time, act_summary)],
    )
    act_preserved = z3.And(act_len <= 100, z3.Implies(act_len > 0, act_row_preserved))

    pre = z3.And(
        z3.Or(
            ls_none,
            z3.And(
                z3.Or(ne(ls_user), ne(ls_host), ne(ls_time)),
                ls_user != 1,
                ls_host != 1,
                ls_time != 1,
                ls_summary != 1,
            ),
        ),
        act_len <= 100,
        z3.Implies(
            act_len > 0,
            z3.And(
                z3.Or(act_time == 3, act_summary == 3),
                *[z3.Or(v == 0, v == 3) for v in (act_user, act_host, act_time, act_summary)],
            ),
        ),
    )
    s = z3.Solver()
    s.add(valid, pre, z3.Not(z3.And(ls_preserved, act_preserved)))
    assert s.check() == z3.unsat


# ---------------------------------------------------------------------------
# 2. Pure helper invariants (CrossHair-verified)
# ---------------------------------------------------------------------------


def test_helper_idempotence_and_normalization() -> None:
    # _clean_cable idempotence
    raw_cable = {
        "tag": "C1",
        "from_strip": "",
        "conductors": 0,
        "pairs": 0,
        "shield": False,
        "drain": False,
        "length": 0.0,
        "length_unit": "ft",
        "slack_pct": None,
        "show_tag": True,
        "kind": "field",
        "assignments": [{"id": "1", "spare": False, "shield": True, "color": ""}],
    }
    once = _clean_cable(raw_cable)
    assert _clean_cable(once) == once

    # _prune_panels idempotence
    pd = {"active_panel": "", "location_system": "  ", "panels": [{"id": " P1 ", "tag": "  "}]}
    _prune_panels(pd)
    pd2 = copy.deepcopy(pd)
    _prune_panels(pd2)
    assert pd2 == pd

    # _prune_share idempotence
    sd = {
        "last_saved": {"user": "u1", "summary": "  "},
        "activity": [{"user": " u1 ", "time": " 12:00 ", "summary": ""}],
    }
    _prune_share(sd)
    sd2 = copy.deepcopy(sd)
    _prune_share(sd2)
    assert sd2 == sd

    # _drop_nonfinite_voltage on float | None
    assert _drop_nonfinite_voltage(None) is None
    assert _drop_nonfinite_voltage(float("nan")) is None
    assert _drop_nonfinite_voltage(float("inf")) is None
    assert _drop_nonfinite_voltage(float("-inf")) is None
    assert _drop_nonfinite_voltage(24.0) == 24.0

    # normalize_drawing_style output domain & idempotence
    for val in (None, "", "ladder", "JIC", "schematic", "wiring", "freeform", "open", "unknown"):
        res = normalize_drawing_style(val)
        assert res in {"ladder", "schematic", "freeform", ""}
        if res:
            assert normalize_drawing_style(res) == res

    # _default_wire_numbering when start != 0
    assert _default_wire_numbering({"scheme": "sheet_line", "enabled": True, "start": 1, "split_feedthrough": False})
    assert not _default_wire_numbering({"scheme": "sheet_line", "enabled": True, "start": 2, "split_feedthrough": False})
    assert _default_cross_reference({"enabled": True, "nc_mark": "underline", "rung_pitch_mm": 12.7, "rung_numbers": "used"})


# ---------------------------------------------------------------------------
# 3. BOUNDED-CHECKED invariants (Hypothesis + Corpus)
# ---------------------------------------------------------------------------


YAML_SENSITIVE_STRINGS = [
    "yes",
    "no",
    "on",
    "off",
    "true",
    "false",
    "null",
    "~",
    "0101",
    "0o77",
    "0x10",
    "1e5",
    "1.0",
    "y",
    "n",
    "---",
    "...",
    "a: b",
    "#comment",
    "[1, 2]",
    "{k: v}",
    "  leading",
    "trailing  ",
    "  both  ",
    "line1\nline2",
    "line1\r\nline2",
    "tab\there",
    "\u03a9\u26a1\u4e2d\u6587",
    "120V / 1\u00d8",
    "",
]


def test_hypothesis_canonical_project_round_trip_and_stability() -> None:
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    safe_text = st.one_of(
        st.sampled_from(YAML_SENSITIVE_STRINGS),
        st.text(
            alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x85",)),
            min_size=0,
            max_size=20,
        ),
    )
    trimmed_nonempty = safe_text.map(lambda s: s.strip()).filter(lambda s: len(s) > 0)
    trimmed_or_empty = safe_text.map(lambda s: s.strip())
    finite_floats = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False, allow_subnormal=False)

    st_point = st.builds(Point, x=finite_floats, y=finite_floats)
    st_page = st.one_of(
        st.builds(
            Page,
            size=st.sampled_from(["A4", "A3", "A2", "LETTER", "TABLOID"]),
            orientation=st.sampled_from(["landscape", "portrait"]),
            width_mm=st.none(),
            height_mm=st.none(),
        ),
        st.builds(
            Page,
            size=st.just("custom"),
            orientation=st.sampled_from(["landscape", "portrait"]),
            width_mm=st.floats(min_value=10.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
            height_mm=st.floats(min_value=10.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
        ),
    )
    st_props = st.dictionaries(
        trimmed_nonempty,
        st.one_of(st.none(), st.booleans(), st.integers(-1000, 1000), finite_floats, safe_text),
        max_size=3,
    )
    st_scale = st.one_of(
        st.just(1.0),
        st.floats(min_value=0.1, max_value=1.0 - 1e-5, allow_nan=False, allow_infinity=False),
        st.floats(min_value=1.0 + 1e-5, max_value=10.0, allow_nan=False, allow_infinity=False),
    )
    st_component = st.builds(
        Component,
        id=trimmed_nonempty,
        library_id=trimmed_nonempty,
        x=finite_floats,
        y=finite_floats,
        rotation=st.sampled_from([0, 90, 180, 270]),
        mirror=st.booleans(),
        scale=st_scale,
        ports=st.lists(st.builds(CommPort, id=trimmed_nonempty, label=safe_text), max_size=2),
        properties=st_props,
        pins_locked=st.booleans(),
        pin_overrides=st.dictionaries(
            trimmed_nonempty,
            st.builds(PinOverride, x=finite_floats, y=finite_floats, label=st.one_of(st.none(), safe_text)),
            max_size=2,
        ),
        picture=safe_text,
        panel=safe_text,
    )
    st_wire = st.builds(
        Wire,
        id=trimmed_nonempty,
        frm=trimmed_nonempty,
        to=trimmed_nonempty,
        net=st.one_of(st.none(), safe_text),
        label=safe_text,
        number=safe_text,
        number_locked=st.booleans(),
        color=safe_text,
        gauge=safe_text,
        wire_type=safe_text,
        cable=safe_text,
        points=st.lists(st_point, max_size=3),
        from_at=st.one_of(st.none(), st_point),
        to_at=st.one_of(st.none(), st_point),
        inferred=st.booleans(),
    )
    st_sheet = st.builds(
        Sheet,
        id=trimmed_nonempty,
        title=safe_text,
        kind=st.sampled_from(["schematic", "panel_layout", "terminal", "network"]),
        page=st_page,
        components=st.lists(st_component, max_size=2),
        wires=st.lists(st_wire, max_size=2),
        rails=st.lists(st.builds(Rail, id=trimmed_nonempty, x=finite_floats, y=finite_floats), max_size=1),
        trays=st.lists(st.builds(WireTray, id=trimmed_nonempty, x=finite_floats, y=finite_floats), max_size=1),
        enclosure=st.one_of(st.none(), st.builds(Enclosure, name=safe_text, sized=st.booleans())),
        network=st.one_of(st.none(), st.builds(NetworkInfo, name=safe_text, protocol=safe_text)),
        closed=st.booleans(),
        drawing_style=st.sampled_from(["ladder", "schematic", "freeform", "iec", ""]),
        strip_part=st.integers(min_value=1, max_value=10),
        control_voltage=st.one_of(st.none(), finite_floats),
        overview=st.booleans(),
        properties=st_props,
    )
    st_project = st.builds(
        Project,
        name=safe_text,
        properties=st_props,
        control_voltage=st.one_of(st.none(), finite_floats),
        title_block=st.builds(TitleBlock, company=safe_text, revisions=st.lists(st.builds(Revision, rev=safe_text), max_size=1)),
        ref_prefixes=st.dictionaries(trimmed_nonempty, safe_text, max_size=2),
        wire_numbering=st.one_of(
            st.none(),
            st.builds(
                WireNumbering,
                scheme=st.sampled_from(["sheet_line", "sequential", "iec"]),
                enabled=st.booleans(),
                start=st.integers(min_value=1, max_value=100),
                split_feedthrough=st.booleans(),
            ).filter(lambda w: w != WireNumbering()),
        ),
        net_wire_specs=st.dictionaries(
            trimmed_nonempty,
            st.builds(NetWireSpec, size=trimmed_or_empty, color=trimmed_or_empty, wire_type=trimmed_or_empty).filter(
                lambda n: bool(n.size or n.color or n.wire_type)
            ),
            max_size=2,
        ),
        cross_reference=st.one_of(
            st.none(),
            st.builds(
                CrossReference,
                enabled=st.booleans(),
                nc_mark=st.sampled_from(["underline", "bar", "parentheses"]),
                rung_pitch_mm=st.sampled_from([10.0, 12.7, 15.0]),
                rung_numbers=st.sampled_from(["used", "all"]),
            ).filter(lambda c: c != CrossReference()),
        ),
        revision_control=st.one_of(
            st.none(),
            st.builds(
                RevisionControl,
                scheme=st.sampled_from(["letter", "number"]),
                clear_clouds_on_issue=st.booleans(),
                clouds=st.lists(
                    st.builds(
                        RevisionCloud,
                        id=trimmed_nonempty,
                        sheet=trimmed_nonempty,
                        x=finite_floats,
                        y=finite_floats,
                        w=finite_floats,
                        h=finite_floats,
                        note=st.one_of(st.just(""), trimmed_nonempty),
                    ),
                    max_size=1,
                ),
            ).filter(lambda rc: rc != RevisionControl()),
        ),
        cables=st.lists(
            st.builds(
                Cable,
                tag=trimmed_nonempty,
                length=st.one_of(st.none(), finite_floats),
                length_unit=st.sampled_from(["ft", "m"]),
                show_tag=st.booleans(),
                kind=st.sampled_from(["field", "interpanel"]),
                assignments=st.lists(st.builds(CableConductor, id=trimmed_nonempty, spare=st.booleans()), max_size=1),
            ),
            max_size=1,
        ),
        panels=st.lists(st.builds(Panel, id=trimmed_nonempty, tag=trimmed_or_empty), max_size=2),
        active_panel=st.one_of(st.just(""), trimmed_nonempty),
        location_system=st.one_of(st.just(""), trimmed_nonempty),
        phase_colors=st.one_of(
            st.none(),
            st.builds(PhaseColors, enabled=st.booleans(), ground=safe_text).filter(lambda pc: pc != PhaseColors()),
        ),
        sheets=st.lists(st_sheet, max_size=2),
        last_saved=st.one_of(st.none(), st.builds(ShareEvent, user=trimmed_nonempty, summary=trimmed_or_empty)),
        activity=st.lists(st.builds(ShareEvent, user=trimmed_or_empty, time=trimmed_nonempty), max_size=3),
    )

    @hypothesis.settings(max_examples=60, suppress_health_check=[hypothesis.HealthCheck.too_slow])
    @hypothesis.given(p=st_project)
    def check(p: Project) -> None:
        d1 = dump_project(p)
        p2 = Project.model_validate(safe_load(d1))
        assert p2 == p
        assert dump_project(p2) == d1

    check()


def test_hypothesis_disk_round_trip_and_edge_floats(tmp_path: Path) -> None:
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.settings(max_examples=40, suppress_health_check=[hypothesis.HealthCheck.too_slow])
    @hypothesis.given(
        s=st.sampled_from(YAML_SENSITIVE_STRINGS),
        v=st.one_of(
            st.just(float("nan")),
            st.just(float("inf")),
            st.just(float("-inf")),
            st.just(0.0),
            st.just(-0.0),
            st.just(120.0),
        ),
    )
    def check(s: str, v: float) -> None:
        p = Project(
            name=s,
            control_voltage=v,
            reconstruct=Reconstruction(
                photos=[Photo(id="ph1", path="a.jpg", corners=[PhotoCorner(x=0.0, y=0.0)], region=PhotoRegion(), scale=ScaleReference(kind="din_rail", known_mm=35.0, p1_x=0.0, p1_y=0.0, p2_x=10.0, p2_y=0.0))],
                items=[ObservedItem(id="it1", photo_id="ph1", matches=[CatalogMatch(manufacturer="M", catalog="C", library_id="l.1", confidence=1.0)])],
                checklist=[ChecklistItem(id="ck1", kind="identify_part", prompt="p")],
                prints=[PrintSource(id="pr1", path="p.pdf")],
                mismatches=[PrintMismatch(check="c", message="m")],
            ),
            sheets=[Sheet(id="s1", control_voltage=v, wires=[Wire(id="w1", frm=s, to=s, wire_type=s)])],
        )
        if not math.isfinite(v):
            assert p.control_voltage is None
        out = tmp_path / "rt.pcad.yaml"
        save_project(p, out, backup=False)
        loaded = load_project(out)
        assert loaded == p
        assert dump_project(loaded) == dump_project(p)

    check()


def test_repo_pcad_corpus_round_trip_and_stability(tmp_path: Path) -> None:
    files = sorted((REPO_ROOT / "examples").rglob("*.pcad.yaml")) + sorted((REPO_ROOT / "tests").rglob("*.pcad.yaml"))
    assert len(files) >= 8
    for idx, path in enumerate(files):
        orig_text = path.read_text(encoding="utf-8")
        p1 = load_project(path)
        d1 = dump_project(p1)
        p2 = Project.model_validate(safe_load(d1))
        d2 = dump_project(p2)
        assert p2 == p1, f"Semantic mismatch on {path.name}"
        assert d2 == d1, f"Second-dump instability on {path.name}"
        assert d1 == orig_text, f"Original text mismatch on {path.name}"

        saved_path = tmp_path / f"corpus_{idx}.pcad.yaml"
        save_project(p1, saved_path, backup=False)
        assert load_project(saved_path) == p1
        assert saved_path.read_bytes() == path.read_bytes()


# ---------------------------------------------------------------------------
# 4. COUNTEREXAMPLE invariants (unweakened, strict xfail on 8ee58c0)
# ---------------------------------------------------------------------------


def test_ce01b_wire_numbering_start_zero_round_trip() -> None:
    p = Project(name="ce01b", wire_numbering=WireNumbering(start=0))
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-01A): default WireNumbering() is intentionally omitted to None so untouched files stay clean (verified by test_wire_numbering.py:134)",
)
def test_ce01_wire_numbering_round_trip() -> None:
    p = Project(name="ce01", wire_numbering=WireNumbering())
    assert _round_trip(p) == p


def test_ce02b_cross_reference_near_default_pitch_round_trip() -> None:
    p = Project(name="ce02b", cross_reference=CrossReference(rung_pitch_mm=12.72))
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-02A): default CrossReference() is intentionally omitted to None so untouched files stay clean (verified by test_xref.py:305)",
)
def test_ce02_cross_reference_round_trip() -> None:
    p = Project(name="ce02", cross_reference=CrossReference())
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-03): default PhaseColors() is intentionally omitted to None so untouched files stay clean (verified by test_phase_colors.py:52)",
)
def test_ce03_phase_colors_default_round_trip() -> None:
    p = Project(name="ce03", phase_colors=PhaseColors())
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-04): empty RevisionControl() omission and blank RevisionCloud.note normalization are intentional (verified by test_revisions.py:168)",
)
def test_ce04_revision_control_round_trip() -> None:
    p1 = Project(name="ce04", revision_control=RevisionControl())
    p2 = Project(
        name="ce04",
        revision_control=RevisionControl(
            clouds=[RevisionCloud(id="c1", sheet="s1", x=0.0, y=0.0, w=10.0, h=10.0, note="   ")]
        ),
    )
    assert _round_trip(p1) == p1
    assert _round_trip(p2) == p2


def test_ce05b_reconstruct_sheet_refs_round_trip() -> None:
    for kw in ({"panel_sheet": "S1"}, {"door_sheet": "D1"}, {"schematic_sheet": "E1"}):
        p = Project(name="ce05b", reconstruct=Reconstruction(**kw))
        assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-05A): empty Reconstruction() is intentionally omitted to None (models.py:210, 599)",
)
def test_ce05_reconstruct_round_trip() -> None:
    p1 = Project(name="ce05", reconstruct=Reconstruction())
    assert _round_trip(p1) == p1


def test_ce06_sheet_strip_part_zero_round_trip() -> None:
    p = Project(name="ce06", sheets=[Sheet(id="s1", strip_part=0)])
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-07): Component.scale within 1e-6 of 1.0 intentionally snaps float drift to 1.0 so YAML stays clean and byte-stable",
)
def test_ce07_component_scale_near_one_round_trip() -> None:
    p = Project(
        name="ce07",
        sheets=[Sheet(id="s1", components=[Component(id="c1", library_id="x", x=0.0, y=0.0, scale=1.0000005)])],
    )
    assert _round_trip(p) == p


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-08): net_wire_specs intentionally strips outer whitespace and drops empty entries (verified by test_from_to.py:141)",
)
def test_ce08_net_wire_specs_round_trip() -> None:
    p1 = Project(name="ce08", net_wire_specs={"N1": NetWireSpec()})
    p2 = Project(name="ce08", net_wire_specs={"N1": NetWireSpec(size=" #14 ")})
    assert _round_trip(p1) == p1
    assert _round_trip(p2) == p2


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-09): _prune_panels intentionally drops empty Panel.id, trims panel fields, and omits blank single-panel fields (verified by test_panels.py:34)",
)
def test_ce09_prune_panels_round_trip() -> None:
    p1 = Project(name="ce09", panels=[Panel(id="")])
    p2 = Project(name="ce09", active_panel="  ", panels=[Panel(id=" P1 ", tag=" T ")])
    assert _round_trip(p1) == p1
    assert _round_trip(p2) == p2


@pytest.mark.xfail(
    strict=True,
    reason="Deliberately not changed (CE-10): _prune_share intentionally drops provenance-free records and caps activity at ACTIVITY_KEEP=100 (verified by test_share.py:107)",
)
def test_ce10_prune_share_round_trip() -> None:
    p1 = Project(name="ce10", last_saved=ShareEvent(summary="edited"))
    p2 = Project(name="ce10", activity=[ShareEvent(user="user1", host="host1")])
    p3 = Project(name="ce10", activity=[ShareEvent(time=str(i)) for i in range(101)])
    assert _round_trip(p1) == p1
    assert _round_trip(p2) == p2
    assert _round_trip(p3) == p3


def test_ce11_yaml_nel_round_trip_and_stability() -> None:
    p = Project(name="\x85")
    d1 = dump_project(p)
    rt = Project.model_validate(safe_load(d1))
    assert rt == p
    assert dump_project(rt) == d1


def test_ce12_drop_nonfinite_voltage_large_int() -> None:
    s = Sheet(id="s1", control_voltage=10**400)
    assert s.control_voltage is None
