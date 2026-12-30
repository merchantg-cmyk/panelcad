"""Regression and guardrail tests for door cutout diameter parity and operator conversion parity."""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf
from ezdxf import units as dxf_units
import pytest

from panelcad import Session
from panelcad.convert.engine import (
    apply_conversion,
    conversion_plan,
    next_chunk,
    rerun_chunk,
    revert_chunk,
)
from panelcad.convert.standard_map import ENTRIES
from panelcad.convert.table import counterpart, extra_pins, pin_map
from panelcad.core.checks import run_checks
from panelcad.core.models import Component, Device, Enclosure, PanelFootprint, PinDef
from panelcad.core.primitives import Primitive
from panelcad.library.catalog import default_catalog
from panelcad.library.panel import display_footprint_size

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_01 = REPO_ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
EX_02 = REPO_ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = REPO_ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"

# Explicit allowlist for any IEC/NEMA operator pair with identical base IDs
# that genuinely has incompatible pins or contact semantics (base_id -> reason).
# Currently empty: all 35 matching iec.operators.* / nema.operators.* pairs
# have compatible pin positions and contact semantics and are mapped both ways.
INCOMPATIBLE_OPERATOR_PAIR_ALLOWLIST: dict[str, str] = {}

_TWENTY_TWO_MM_OPERATORS = frozenset(
    {
        "iec.operators.pb_no",
        "iec.operators.pb_nc",
        "iec.operators.pb_illum",
        "iec.operators.pb_mushroom_maintained",
        "iec.operators.estop",
        "iec.operators.estop_2nc",
        "iec.operators.estop_2nc_v",
        "iec.operators.estop_2nc_right",
        "iec.operators.pilot_light",
        "iec.operators.selector_no",
        "iec.operators.selector_key",
        "iec.operators.selector_2pos",
        "iec.operators.selector_3pos",
        "nema.operators.pb_no",
        "nema.operators.pb_nc",
        "nema.operators.pb_illum",
        "nema.operators.pb_mushroom_maintained",
        "nema.operators.estop",
        "nema.operators.estop_2nc",
        "nema.operators.estop_2nc_v",
        "nema.operators.estop_2nc_right",
        "nema.operators.pilot_light",
        "nema.operators.selector_no",
        "nema.operators.selector_key",
        "nema.operators.selector_2pos",
        "nema.operators.selector_3pos",
    }
)


def _expected_door_center_dxf(session: Session, sheet_id: str, comp: Component) -> tuple[float, float]:
    sheet = session.sheet(sheet_id)
    enc = sheet.enclosure
    assert enc is not None
    device = session.catalog.get(comp.library_id)
    width, height = display_footprint_size(device, comp)
    cx_sheet = float(comp.x) + width / 2.0
    cy_sheet = float(comp.y) + height / 2.0
    scale = float(enc.draw_scale) if enc.draw_scale and enc.draw_scale > 1e-12 else 1.0
    tx = (cx_sheet - float(enc.x)) / scale
    ty = float(enc.height_mm) - (cy_sheet - float(enc.y)) / scale
    return (tx, ty)


def _nearest_round_cut(
    entities: list[object],
    target_xy: tuple[float, float],
) -> tuple[float, tuple[float, float], float]:
    assert entities, "expected circular/arc cutout entities in DXF"
    best = min(
        entities,
        key=lambda e: math.hypot(
            float(e.dxf.center.x) - target_xy[0],
            float(e.dxf.center.y) - target_xy[1],
        ),
    )
    center = (float(best.dxf.center.x), float(best.dxf.center.y))
    dist = math.hypot(center[0] - target_xy[0], center[1] - target_xy[1])
    diameter = float(best.dxf.radius) * 2.0
    return dist, center, diameter


def _assert_door_and_dedicated_dxf_parity(
    session: Session,
    tmp_path: Path,
    stem: str,
    *,
    expected_22mm_refs: set[str] | None = None,
) -> dict[str, tuple[float, float]]:
    door_dxf = session.export_dxf(tmp_path / f"{stem}_door.dxf", sheet_id="door")
    cut_result = session.cutouts_export_dxf(tmp_path / f"{stem}_cutout", {"surfaces": ["door"]})
    cut_dxf = Path(cut_result["paths"][0])

    door_doc = ezdxf.readfile(str(door_dxf))
    cut_doc = ezdxf.readfile(str(cut_dxf))

    assert int(door_doc.header["$INSUNITS"]) == int(dxf_units.MM)
    assert int(cut_doc.header["$INSUNITS"]) == int(dxf_units.MM)
    assert door_doc.audit().errors == []
    assert cut_doc.audit().errors == []

    door_circles = [
        e for e in door_doc.modelspace().query("CIRCLE") if e.dxf.layer == "CUTOUTS"
    ]
    cut_round = [
        e
        for e in cut_doc.modelspace()
        if e.dxf.layer == "CUT" and e.dxftype() in {"CIRCLE", "ARC"}
    ]

    door_sheet = session.sheet("door")
    ops = [c for c in door_sheet.components if c.library_id in _TWENTY_TWO_MM_OPERATORS]
    assert ops, f"{stem}: expected at least one 22 mm door operator"
    if expected_22mm_refs is not None:
        assert {c.id for c in ops} == expected_22mm_refs
    assert len(door_circles) == len(ops)
    assert len(cut_round) == len(ops)

    measured: dict[str, tuple[float, float]] = {}
    for comp in ops:
        target_xy = _expected_door_center_dxf(session, "door", comp)
        d_dist, _d_xy, d_diam = _nearest_round_cut(door_circles, target_xy)
        c_dist, _c_xy, c_diam = _nearest_round_cut(cut_round, target_xy)
        assert d_dist < 0.2, f"{stem} {comp.id}: door CUTOUTS circle offset {d_dist:.3f} mm"
        assert c_dist < 0.2, f"{stem} {comp.id}: dedicated CUT arc/circle offset {c_dist:.3f} mm"
        assert d_diam == pytest.approx(22.3, abs=0.01), (
            f"{stem} {comp.id} ({comp.library_id}): door-layout CUTOUTS diameter {d_diam:.3f} mm != 22.300 mm"
        )
        assert c_diam == pytest.approx(22.3, abs=0.01), (
            f"{stem} {comp.id} ({comp.library_id}): dedicated cutout DXF diameter {c_diam:.3f} mm != 22.300 mm"
        )
        assert abs(d_diam - c_diam) < 0.01, (
            f"{stem} {comp.id}: door-layout {d_diam:.3f} mm != dedicated {c_diam:.3f} mm"
        )
        measured[comp.id] = (d_diam, c_diam)
    return measured


def _assert_hmi_rect_parity(
    session: Session,
    tmp_path: Path,
    stem: str,
    expected_w: float = 189.5,
    expected_h: float = 140.0,
) -> None:
    door_dxf = session.export_dxf(tmp_path / f"{stem}_hmi_door.dxf", sheet_id="door")
    cut_dxf = Path(session.cutouts_export_dxf(tmp_path / f"{stem}_hmi_cut", {"surfaces": ["door"]})["paths"][0])
    for label, path, layer in (
        ("door-layout", door_dxf, "CUTOUTS"),
        ("dedicated", cut_dxf, "CUT"),
    ):
        doc = ezdxf.readfile(str(path))
        assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
        assert doc.audit().errors == []
        polys = [e for e in doc.modelspace().query("LWPOLYLINE") if e.dxf.layer == layer]
        assert len(polys) == 1, f"{stem} {label}: expected 1 HMI LWPOLYLINE on {layer}, got {len(polys)}"
        pts = list(polys[0].get_points("xyb"))
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        assert (max(xs) - min(xs)) == pytest.approx(expected_w, abs=0.25)
        assert (max(ys) - min(ys)) == pytest.approx(expected_h, abs=0.25)


def _add_door_operator(
    session: Session,
    ref: str,
    library_id: str,
    x: float,
    y: float,
    *,
    width_mm: float = 40.0,
    height_mm: float = 29.8,
) -> None:
    door = session.sheet("door")
    scale = float(door.enclosure.draw_scale) if door.enclosure and door.enclosure.draw_scale else 1.0
    door.components.append(
        Component(
            id=ref,
            library_id=library_id,
            x=x,
            y=y,
            scale=scale,
            properties={
                "width_mm": width_mm,
                "height_mm": height_mm,
                "depth_mm": 51.0,
                "mount": "door",
                "dim_source": "measured",
                "din_rail": False,
                "in_panel": True,
                "incabinet": False,
                "envelope_confirmed": True,
                "envelope_confirmed_width_mm": width_mm,
                "envelope_confirmed_height_mm": height_mm,
                "envelope_confirmed_depth_mm": 51.0,
                "envelope_confirmed_mount": "door",
            },
        )
    )


def _assert_all_wire_pins_valid(session: Session) -> None:
    for sheet in session.project.sheets:
        if sheet.kind in {"panel_layout", "door_layout", "terminal"}:
            continue
        comps = {c.id: c for c in sheet.components}
        for wire in sheet.wires:
            for endpoint in (wire.frm, wire.to):
                if "." not in str(endpoint):
                    continue
                ref, pid = str(endpoint).split(".", 1)
                if ref not in comps:
                    continue
                dev = session.catalog.get(comps[ref].library_id)
                valid_pins = {p.id for p in dev.pins}
                assert pid in valid_pins, (
                    f"sheet {sheet.id} wire {wire.id}: invalid pin {ref}.{pid} "
                    f"on {comps[ref].library_id} (pins={sorted(valid_pins)})"
                )


def test_02_vfd_plc_door_cutout_diameter_parity_iec_and_nema(tmp_path: Path) -> None:
    """Every 22 mm operator and HMI on IEC and NEMA 02 panel matches 22.300 mm across both DXFs."""

    # 1. IEC original 02 panel
    s_iec = Session.open(EX_02)
    _assert_door_and_dedicated_dxf_parity(
        s_iec,
        tmp_path,
        "02_iec",
        expected_22mm_refs={"S0", "S1", "S2", "S3", "H1", "H2"},
    )
    _assert_hmi_rect_parity(s_iec, tmp_path, "02_iec")

    # 2. NEMA-converted 02 panel (HMI1, ES1, PB1, PB2, PB3, PL1, PL2)
    s_nema = Session.open(EX_02)
    s_nema.convert_standard("NEMA", out=tmp_path / "02_nema.pcad.yaml")
    assert s_nema.sheet("door").component("HMI1").library_id == "iec.hmi.panel_7in"
    _assert_door_and_dedicated_dxf_parity(
        s_nema,
        tmp_path,
        "02_nema",
        expected_22mm_refs={"ES1", "PB1", "PB2", "PB3", "PL1", "PL2"},
    )
    _assert_hmi_rect_parity(s_nema, tmp_path, "02_nema")

    # 3. Round-trip NEMA -> IEC retains exact 22.300 mm parity
    s_nema.convert_standard("IEC", out=tmp_path / "02_iec_back.pcad.yaml")
    _assert_door_and_dedicated_dxf_parity(
        s_nema,
        tmp_path,
        "02_iec_back",
        expected_22mm_refs={"S0", "S1", "S2", "S3", "H1", "H2"},
    )


def test_all_example_panels_and_door_selectors_cutout_diameter_parity(tmp_path: Path) -> None:
    """01/03 examples and door-mounted selector/mushroom operators all match 22.300 mm in both DXFs."""

    for label, path in (("01_dol", EX_01), ("03_booster", EX_03)):
        s_iec = Session.open(path)
        _assert_door_and_dedicated_dxf_parity(s_iec, tmp_path, f"{label}_iec")
        s_nema = Session.open(path)
        s_nema.convert_standard("NEMA", out=tmp_path / f"{label}_nema.pcad.yaml")
        _assert_door_and_dedicated_dxf_parity(s_nema, tmp_path, f"{label}_nema")

    # 02 panel with additional door operators: selector_2pos, selector_3pos, selector_no, selector_key, pb_illum, pb_mushroom_maintained
    s_extra = Session.open(EX_02)
    extra_ops = [
        ("S8", "iec.operators.selector_2pos", 148.4, 175.76),
        ("S9", "iec.operators.selector_3pos", 262.0, 175.76),
        ("S10", "iec.operators.selector_no", 148.4, 210.0),
        ("S11", "iec.operators.selector_key", 183.332, 210.0),
        ("S12", "iec.operators.pb_illum", 218.26, 210.0),
        ("S13", "iec.operators.pb_mushroom_maintained", 253.188, 210.0),
    ]
    for ref, lid, x, y in extra_ops:
        _add_door_operator(s_extra, ref, lid, x, y)
    _assert_door_and_dedicated_dxf_parity(s_extra, tmp_path, "02_extra_iec")

    res = s_extra.convert_standard("NEMA", out=tmp_path / "02_extra_nema.pcad.yaml")
    door_by_id = {c.id: c.library_id for c in s_extra.sheet("door").components}
    for mapped_ref in ("SEL1", "SEL2", "SEL3", "SEL4"):
        assert mapped_ref in door_by_id, f"missing converted selector {mapped_ref} in {door_by_id}"
        assert door_by_id[mapped_ref].startswith("nema.operators."), door_by_id[mapped_ref]
    assert not any(
        row.get("library_id", "").startswith("iec.operators.") for row in (res.get("unmapped") or [])
    )
    _assert_door_and_dedicated_dxf_parity(s_extra, tmp_path, "02_extra_nema")


def test_non_cutouts_yaml_operator_keeps_fallback_and_explicit_override(tmp_path: Path) -> None:
    """Operators without a cutouts.yaml entry keep mounting fallback; explicit cutout_mm overrides."""

    session = Session.create("Fallback and override")
    custom_id = "custom.operators.pilot_30mm"
    session.catalog.devices[custom_id] = Device(
        library_id=custom_id,
        id="operators.pilot_30mm",
        name="Custom 30mm pilot",
        category="operator.light",
        ref_prefix="H",
        pins=[PinDef(id="X1", x=0, y=10, side="left"), PinDef(id="X2", x=20, y=10, side="right")],
        primitives=[Primitive(type="circle", x=10, y=10, r=6)],
        panel=PanelFootprint(width_mm=36, height_mm=36, depth_mm=45, din_rail=False, in_panel=True, mount="door"),
        properties={"mounting": "30mm"},
    )
    session.add_sheet("door", kind="door_layout")
    door = session.sheet("door")
    door.enclosure = Enclosure(x=0.0, y=0.0, width_mm=400.0, height_mm=400.0, depth_mm=200.0, draw_scale=1.0)
    door.components.append(
        Component(
            id="H9",
            library_id=custom_id,
            x=60.0,
            y=60.0,
            properties={
                "width_mm": 36.0,
                "height_mm": 36.0,
                "depth_mm": 45.0,
                "mount": "door",
                "dim_source": "measured",
                "envelope_confirmed": True,
                "envelope_confirmed_width_mm": 36.0,
                "envelope_confirmed_height_mm": 36.0,
                "envelope_confirmed_depth_mm": 45.0,
                "envelope_confirmed_mount": "door",
            },
        )
    )
    door.components.append(
        Component(
            id="S1",
            library_id="iec.operators.pb_no",
            x=180.0,
            y=60.0,
            properties={
                "cutout_mm": 25.0,
                "width_mm": 40.0,
                "height_mm": 40.0,
                "depth_mm": 50.0,
                "mount": "door",
                "dim_source": "measured",
                "envelope_confirmed": True,
                "envelope_confirmed_width_mm": 40.0,
                "envelope_confirmed_height_mm": 40.0,
                "envelope_confirmed_depth_mm": 50.0,
                "envelope_confirmed_mount": "door",
            },
        )
    )
    dxf_path = session.export_dxf(tmp_path / "fallback.dxf", sheet_id="door")
    doc = ezdxf.readfile(str(dxf_path))
    assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc.audit().errors == []
    circles = [e for e in doc.modelspace().query("CIRCLE") if e.dxf.layer == "CUTOUTS"]
    assert len(circles) == 2
    diams = sorted(round(float(c.dxf.radius) * 2.0, 3) for c in circles)
    assert diams == [pytest.approx(25.0, abs=0.01), pytest.approx(30.0, abs=0.01)]


def test_selector_2pos_converts_cleanly_on_02_panel_and_roundtrips(tmp_path: Path) -> None:
    """iec.operators.selector_2pos on 02 panel converts cleanly to NEMA and round-trips to IEC."""

    session = Session.open(EX_02)
    ctrl = session.sheet("control")
    ctrl.components.append(
        Component(
            id="S8",
            library_id="iec.operators.selector_2pos",
            x=212.0,
            y=188.0,
            properties={"description": "Hand/Auto mode selector"},
        )
    )
    session.wire("X2-1.B", "S8.11", net="24VDC", sheet_id="control")
    session.wire("S8.12", "H1.X1", net="MODE_HAND", sheet_id="control")
    session.wire("S8.14", "H2.X1", net="MODE_AUTO", sheet_id="control")
    _add_door_operator(session, "S8", "iec.operators.selector_2pos", 148.404, 175.76)

    # Convert IEC -> NEMA
    to_nema = session.convert_standard("NEMA", out=tmp_path / "02_sel_nema.pcad.yaml")
    assert to_nema["connection_check"]["ok"] is True
    _assert_all_wire_pins_valid(session)

    nema_ref = to_nema["tag_map"].get("S8", "S8")
    assert nema_ref.startswith("SEL"), f"expected SEL prefix for selector_2pos, got {nema_ref}"
    assert session.sheet("control").component(nema_ref).library_id == "nema.operators.selector_2pos"
    assert session.sheet("door").component(nema_ref).library_id == "nema.operators.selector_2pos"

    # Zero unmapped/review warnings involving the selector
    selector_unmapped = [
        row
        for row in (to_nema.get("unmapped") or [])
        if row.get("ref") in {"S8", nema_ref} or "selector_2pos" in str(row.get("library_id") or "")
    ]
    assert selector_unmapped == [], f"unexpected unmapped selector entries: {selector_unmapped}"
    selector_decisions = [
        dec
        for dec in (to_nema.get("decisions") or [])
        if dec.get("needs_review") and dec.get("component_id") in {"S8", nema_ref}
    ]
    assert selector_decisions == [], f"unexpected review warnings for selector: {selector_decisions}"

    # Verify all 3 pins remapped: 11->1, 12->2, 14->3
    ctrl_ends = {
        str(end)
        for w in session.sheet("control").wires
        for end in (w.frm, w.to)
        if str(end).startswith(f"{nema_ref}.")
    }
    assert ctrl_ends == {f"{nema_ref}.1", f"{nema_ref}.2", f"{nema_ref}.3"}

    # Door cutout parity holds on the converted selector too
    _assert_door_and_dedicated_dxf_parity(session, tmp_path, "02_sel_nema")
    assert not [f for f in run_checks(session.project, session.catalog) if f.check == "cutout_unknown"]

    # Round-trip NEMA -> IEC
    to_iec = session.convert_standard("IEC", out=tmp_path / "02_sel_iec_back.pcad.yaml")
    assert to_iec["connection_check"]["ok"] is True
    _assert_all_wire_pins_valid(session)
    assert session.sheet("control").component("S8").library_id == "iec.operators.selector_2pos"
    assert session.sheet("door").component("S8").library_id == "iec.operators.selector_2pos"
    back_ends = {
        str(end)
        for w in session.sheet("control").wires
        for end in (w.frm, w.to)
        if str(end).startswith("S8.")
    }
    assert back_ends == {"S8.11", "S8.12", "S8.14"}


def _build_newly_mapped_operators_session(standard: str) -> Session:
    is_iec = standard == "IEC"
    pref = "iec" if is_iec else "nema"
    session = Session.create(f"Newly mapped operators ({standard})")
    session.project.title_block.standard = standard
    sel_ref = "S1" if is_iec else "SEL1"
    prox_ref = "PRX1" if is_iec else "LS1"
    t1 = "X1-1" if is_iec else "TB1-1"
    t2 = "X1-2" if is_iec else "TB1-2"
    h1 = "H1" if is_iec else "PL1"
    h2 = "H2" if is_iec else "PL2"

    session.place(f"{pref}.terminals.x_2p5", ref=t1, x=20, y=40, snap=False)
    session.place(f"{pref}.terminals.x_2p5", ref=t2, x=20, y=120, snap=False)
    session.place(f"{pref}.operators.selector_2pos", ref=sel_ref, x=80, y=40, snap=False)
    session.place(f"{pref}.operators.prox_3wire", ref=prox_ref, x=150, y=90, snap=False)
    session.place(f"{pref}.operators.pilot_light", ref=h1, x=240, y=40, snap=False)
    session.place(f"{pref}.operators.pilot_light", ref=h2, x=240, y=100, snap=False)

    p_com, p_a, p_b = ("11", "12", "14") if is_iec else ("1", "2", "3")
    session.wire(f"{t1}.B", f"{sel_ref}.{p_com}", net="24V")
    session.wire(f"{sel_ref}.{p_a}", f"{h1}.X1", net="SEL_A")
    session.wire(f"{sel_ref}.{p_b}", f"{h2}.X1", net="SEL_B")
    session.wire(f"{t1}.B", f"{prox_ref}.BN", net="24V")
    session.wire(f"{t2}.B", f"{prox_ref}.BU", net="0V")
    session.wire(f"{prox_ref}.BK", f"{h2}.X2", net="PROX_OUT")
    session.wire(f"{h1}.X2", f"{t2}.B", net="0V")
    return session


@pytest.mark.parametrize(
    ("start_std", "mid_std", "expected_mid_prefix"),
    [
        ("IEC", "NEMA", "nema"),
        ("NEMA/ANSI", "IEC", "iec"),
    ],
)
def test_newly_mapped_operators_roundtrip_both_directions(
    tmp_path: Path,
    start_std: str,
    mid_std: str,
    expected_mid_prefix: str,
) -> None:
    """selector_2pos and prox_3wire convert cleanly both ways with 0 review warnings and exact round-trip."""

    session = _build_newly_mapped_operators_session(start_std)
    orig_libs = {c.id: c.library_id for c in session.sheet("main").components}
    orig_ends = sorted((w.frm, w.to) for w in session.sheet("main").wires)

    mid = session.convert_standard(mid_std, out=tmp_path / f"mid_{expected_mid_prefix}.pcad.yaml")
    assert mid["unmapped"] == []
    assert [d for d in (mid.get("decisions") or []) if d.get("needs_review")] == []
    assert mid["connection_check"]["ok"] is True
    _assert_all_wire_pins_valid(session)

    mid_libs = {c.id: c.library_id for c in session.sheet("main").components}
    assert f"{expected_mid_prefix}.operators.selector_2pos" in mid_libs.values()
    assert f"{expected_mid_prefix}.operators.prox_3wire" in mid_libs.values()

    back_std = "IEC" if mid_std == "NEMA" else "NEMA"
    back = session.convert_standard(back_std, out=tmp_path / f"back_{expected_mid_prefix}.pcad.yaml")
    assert back["unmapped"] == []
    assert [d for d in (back.get("decisions") or []) if d.get("needs_review")] == []
    assert back["connection_check"]["ok"] is True
    _assert_all_wire_pins_valid(session)

    back_libs = {c.id: c.library_id for c in session.sheet("main").components}
    assert back_libs == orig_libs
    assert sorted((w.frm, w.to) for w in session.sheet("main").wires) == orig_ends


def test_stepwise_chunked_conversion_handles_selector_2pos_and_prox_3wire(tmp_path: Path) -> None:
    """Stepwise plan/next/rerun/revert/apply preserves selector_2pos and prox_3wire pin wiring."""

    session = _build_newly_mapped_operators_session("IEC")
    planned = conversion_plan(
        session,
        "NEMA",
        out=tmp_path / "step_ops.pcad.yaml",
        workspace=tmp_path / "step_ops.convert.json",
    )
    ws = planned["workspace"]
    assert planned["unmapped_preview"] == []

    # Step 1: tags chunk
    step1 = next_chunk(session, ws)
    assert step1["chunk"]["id"] == "tags"
    sel_ref = step1["tag_map"]["S1"]
    prox_ref = step1["tag_map"]["PRX1"]

    # Step 2: main:symbols swaps symbols and remaps selector_2pos pins 11/12/14 -> 1/2/3
    step2 = next_chunk(session, ws)
    assert step2["chunk"]["id"] == "main:symbols"
    assert session.sheet("main").component(sel_ref).library_id == "nema.operators.selector_2pos"
    assert session.sheet("main").component(prox_ref).library_id == "nema.operators.prox_3wire"
    _assert_all_wire_pins_valid(session)

    # Revert main:symbols restores IEC symbols and 11/12/14 pins cleanly
    revert_chunk(session, "main:symbols", ws)
    assert session.sheet("main").component(sel_ref).library_id == "iec.operators.selector_2pos"
    assert session.sheet("main").component(prox_ref).library_id == "iec.operators.prox_3wire"
    _assert_all_wire_pins_valid(session)

    # Rerun and apply to completion
    rerun_chunk(session, "main:symbols", ws)
    done = apply_conversion(session, ws)
    assert done["done"] is True
    assert done["unmapped"] == []
    assert done["connection_check"]["ok"] is True
    assert session.sheet("main").component(sel_ref).library_id == "nema.operators.selector_2pos"
    assert session.sheet("main").component(prox_ref).library_id == "nema.operators.prox_3wire"
    _assert_all_wire_pins_valid(session)


def test_all_matching_iec_nema_operator_pairs_mapped_bidirectionally() -> None:
    """Completeness guardrail: every matching iec.operators.* / nema.operators.* pair is mapped both ways."""

    catalog = default_catalog()
    iec_ops = {
        lid.split(".", 1)[1]: lid
        for lid in catalog.devices
        if lid.startswith("iec.operators.")
    }
    nema_ops = {
        lid.split(".", 1)[1]: lid
        for lid in catalog.devices
        if lid.startswith("nema.operators.")
    }
    shared_bases = sorted(set(iec_ops) & set(nema_ops))
    assert len(shared_bases) >= 35

    mapped_iec = {str(row["iec"]): row for row in ENTRIES}
    mapped_nema = {str(row["nema"]): row for row in ENTRIES}

    # Allowlist entries must document a non-empty reason and refer to genuinely unmapped pairs.
    for base, reason in INCOMPATIBLE_OPERATOR_PAIR_ALLOWLIST.items():
        assert reason.strip(), f"allowlist entry {base} must document a reason"
        assert base in shared_bases, f"stale allowlist entry {base} not in shared operator pairs"
        assert iec_ops[base] not in mapped_iec, f"stale allowlist entry {base} is already mapped"

    missing: list[str] = []
    for base in shared_bases:
        if base in INCOMPATIBLE_OPERATOR_PAIR_ALLOWLIST:
            continue
        iec_id = iec_ops[base]
        nema_id = nema_ops[base]
        if iec_id not in mapped_iec or nema_id not in mapped_nema:
            missing.append(base)
            continue
        assert counterpart(iec_id, "NEMA/ANSI") == nema_id
        assert counterpart(nema_id, "IEC") == iec_id

        iec_dev = catalog.get(iec_id)
        nema_dev = catalog.get(nema_id)
        assert iec_dev.category == nema_dev.category, (
            f"{base}: category mismatch {iec_dev.category!r} vs {nema_dev.category!r}"
        )

        # Verify bidirectional pin mapping consistency and coordinate parity.
        n2i = pin_map(nema_id, "IEC")
        i2n = pin_map(iec_id, "NEMA/ANSI")
        assert {v: k for k, v in n2i.items()} == i2n, f"{base}: pin_map not inverse"

        iec_pins = {p.id: p for p in iec_dev.pins}
        nema_pins = {p.id: p for p in nema_dev.pins}
        nema_only = extra_pins(nema_id, "IEC")
        iec_only = extra_pins(iec_id, "NEMA/ANSI")

        for np in nema_dev.pins:
            if np.id in nema_only:
                continue
            target_pin_id = n2i.get(np.id, np.id)
            assert target_pin_id in iec_pins, f"{base}: NEMA pin {np.id} -> missing IEC pin {target_pin_id}"
            ip = iec_pins[target_pin_id]
            assert abs(np.x - ip.x) < 0.2 and abs(np.y - ip.y) < 0.2, (
                f"{base}: pin {np.id}->{target_pin_id} coords ({np.x},{np.y}) != ({ip.x},{ip.y})"
            )
            assert np.side == ip.side, f"{base}: pin {np.id}->{target_pin_id} side {np.side} != {ip.side}"

        for ip in iec_dev.pins:
            if ip.id in iec_only:
                continue
            target_pin_id = i2n.get(ip.id, ip.id)
            assert target_pin_id in nema_pins, f"{base}: IEC pin {ip.id} -> missing NEMA pin {target_pin_id}"

    assert missing == [], f"unmapped matching IEC/NEMA operator pairs: {missing}"

    ai_doc = (REPO_ROOT / "docs" / "AI_INTERFACE.md").read_text(encoding="utf-8")
    for row in ENTRIES:
        if str(row["id"]).startswith("operators."):
            assert row["id"] in ai_doc, f"docs/AI_INTERFACE.md missing {row['id']}"
