"""Regression tests for NEMA power device tags, solenoid conversion, and wire 15 clearance."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path

from panelcad.api.session import Session
from panelcad.convert.standard_map import ENTRIES
from panelcad.core.ink import symbol_ink_box, text_box
from panelcad.core.ladder import is_ladder_sheet
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.core.zones import sheet_number
from panelcad.render.label_avoid import resolve_labels
from panelcad.render.sheet_labels import sheet_conductor_boxes, symbol_body_box
from panelcad.render.titleblock import working_rect
from panelcad.render.wire_labels import MARK_SIZE, boxes_overlap, mark_box

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PANELS = EXAMPLES / "panels"


def _box_gap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


def _inside_rect(
    box: tuple[float, float, float, float],
    rect: tuple[float, float, float, float],
    *,
    tol: float = 0.5,
) -> bool:
    wx, wy, ww, wh = rect
    return (
        box[0] >= wx - tol
        and box[1] >= wy - tol
        and box[2] <= wx + ww + tol
        and box[3] <= wy + wh + tol
    )


def _min_vertical_conductor_gap(
    mbox: tuple[float, float, float, float],
    sheet,
    routes: dict[str, list],
) -> float:
    best = 9999.0
    for wire in sheet.wires:
        pts = routes.get(wire.id) or []
        for a, b in zip(pts, pts[1:]):
            if abs(a.x - b.x) < 1e-4 and abs(a.y - b.y) > 0.5:
                seg_box = (a.x - 0.23, min(a.y, b.y), a.x + 0.23, max(a.y, b.y))
                best = min(best, _box_gap(mbox, seg_box))
    return best


def test_nema_03_power_tags_stay_adjacent_to_own_devices_without_overlap(
    tmp_path: Path,
) -> None:
    """Every pump-column tag on NEMA 03 power sits next to its own device with zero overlap."""

    out_yaml = tmp_path / "03_nema.pcad.yaml"
    src_session = Session.open(PANELS / "03_booster_pump_control_panel.pcad.yaml")
    src_session.convert_standard("nema", out=out_yaml)

    converted = Session.open(out_yaml)
    assert converted.validate() == []
    assert print_sanity_findings(converted.project, converted.catalog) == []

    power = converted.project.sheet("power")
    sno = sheet_number(converted.project.sheets, "power")
    ladder = is_ladder_sheet(power, converted.project)
    resolved = resolve_labels(converted.project, converted.catalog, power, ladder=ladder, sheet_no=sno)
    wrect = working_rect(power)
    conds = sheet_conductor_boxes(power, converted.catalog, project=converted.project)

    bodies = {
        comp.id: symbol_body_box(comp, converted.catalog.devices[comp.library_id])
        for comp in power.components
        if comp.library_id in converted.catalog.devices
    }
    inks = {
        comp.id: symbol_ink_box(comp, converted.catalog.devices[comp.library_id])
        for comp in power.components
        if comp.library_id in converted.catalog.devices
    }
    tag_boxes: dict[str, tuple[float, float, float, float]] = {}
    for cid, layout in resolved.tags.items():
        tbox = text_box(layout[0], layout[1], cid, layout[3], layout[2])
        if tbox is not None:
            tag_boxes[cid] = tbox

    pump_refs = ("CB1", "M1", "OL1", "MTR1", "CB2", "M2", "OL2", "MTR2")
    for ref in pump_refs:
        assert ref in tag_boxes, f"Missing tag for {ref}"
        tbox = tag_boxes[ref]
        assert _inside_rect(tbox, wrect), (ref, tbox, wrect)

        body_gap = _box_gap(tbox, bodies[ref])
        assert body_gap <= 3.0, (ref, body_gap, tbox, bodies[ref])

        for other_id, other_ink in inks.items():
            assert not boxes_overlap(tbox, other_ink, pad=0.0), (ref, other_id, tbox, other_ink)
        for other_id, other_tbox in tag_boxes.items():
            if other_id != ref:
                assert not boxes_overlap(tbox, other_tbox, pad=0.0), (ref, other_id, tbox, other_tbox)
        for cname, cbox in conds:
            assert not boxes_overlap(tbox, cbox, pad=0.0), (ref, cname, tbox, cbox)

    for ref in ("CB1", "M1", "OL1", "MTR1", "CB2", "M2", "OL2"):
        own_ink_gap = _box_gap(tag_boxes[ref], inks[ref])
        nearest_other_ink = min(
            _box_gap(tag_boxes[ref], oink) for oid, oink in inks.items() if oid != ref
        )
        assert own_ink_gap <= 3.0, (ref, own_ink_gap)
        assert own_ink_gap < nearest_other_ink, (ref, own_ink_gap, nearest_other_ink)


def test_sibling_nema_power_sheets_keep_device_tags_adjacent_and_clear(
    tmp_path: Path,
) -> None:
    """Sibling NEMA power sheets (01, 02, dol_starter) keep all feeder tags adjacent and clear."""

    cases = (
        (PANELS / "01_dol_motor_starter.pcad.yaml", ("CB1", "M1", "OL1", "MTR1")),
        (PANELS / "02_vfd_plc_conveyor_panel.pcad.yaml", ("CB1", "M1", "VFD1", "MTR1")),
        (EXAMPLES / "dol_starter.pcad.yaml", ("CB1", "M1", "OL1", "MTR1")),
    )
    for src, feeder_refs in cases:
        out_yaml = tmp_path / f"{src.stem}_nema.pcad.yaml"
        s = Session.open(src)
        s.convert_standard("nema", out=out_yaml)

        converted = Session.open(out_yaml)
        assert converted.validate() == [], src.name
        assert print_sanity_findings(converted.project, converted.catalog) == [], src.name

        power = converted.project.sheet("power")
        sno = sheet_number(converted.project.sheets, "power")
        ladder = is_ladder_sheet(power, converted.project)
        resolved = resolve_labels(converted.project, converted.catalog, power, ladder=ladder, sheet_no=sno)
        wrect = working_rect(power)
        conds = sheet_conductor_boxes(power, converted.catalog, project=converted.project)

        bodies = {
            comp.id: symbol_body_box(comp, converted.catalog.devices[comp.library_id])
            for comp in power.components
            if comp.library_id in converted.catalog.devices
        }
        inks = {
            comp.id: symbol_ink_box(comp, converted.catalog.devices[comp.library_id])
            for comp in power.components
            if comp.library_id in converted.catalog.devices
        }
        tag_boxes = {
            cid: tbox
            for cid, layout in resolved.tags.items()
            if (tbox := text_box(layout[0], layout[1], cid, layout[3], layout[2])) is not None
        }

        for ref in feeder_refs:
            tbox = tag_boxes[ref]
            assert _inside_rect(tbox, wrect), (src.name, ref, tbox, wrect)
            body_gap = _box_gap(tbox, bodies[ref])
            assert body_gap <= 3.0, (src.name, ref, body_gap, tbox, bodies[ref])
            for other_id, other_ink in inks.items():
                assert not boxes_overlap(tbox, other_ink, pad=0.0), (src.name, ref, other_id)
            for other_id, other_tbox in tag_boxes.items():
                if other_id != ref:
                    assert not boxes_overlap(tbox, other_tbox, pad=0.0), (src.name, ref, other_id)
            for cname, cbox in conds:
                assert not boxes_overlap(tbox, cbox, pad=0.0), (src.name, ref, cname)


def test_03_power_wire_15_and_siblings_keep_clear_vertical_wire_gap(
    tmp_path: Path,
) -> None:
    """Wire number 15 (and sibling inter-device feeder marks) clear vertical wires in IEC and NEMA."""

    iec_session = Session.open(PANELS / "03_booster_pump_control_panel.pcad.yaml")
    nema_yaml = tmp_path / "03_nema_wire15.pcad.yaml"
    Session.open(PANELS / "03_booster_pump_control_panel.pcad.yaml").convert_standard("nema", out=nema_yaml)
    nema_session = Session.open(nema_yaml)

    for label, session in (("iec", iec_session), ("nema", nema_session)):
        power = session.project.sheet("power")
        sno = sheet_number(session.project.sheets, "power")
        ladder = is_ladder_sheet(power, session.project)
        resolved = resolve_labels(session.project, session.catalog, power, ladder=ladder, sheet_no=sno)
        specs = resolved.specs or {}

        inks = {
            comp.id: symbol_ink_box(comp, session.catalog.devices[comp.library_id])
            for comp in power.components
            if comp.library_id in session.catalog.devices
        }
        tag_boxes = {
            cid: tbox
            for cid, layout in resolved.tags.items()
            if (tbox := text_box(layout[0], layout[1], cid, layout[3], layout[2])) is not None
        }

        by_mark: dict[str, tuple[str, tuple[float, float, float, float]]] = {}
        for wire in power.wires:
            at = resolved.marks.get(wire.id)
            if not at:
                continue
            mark = wire.drawn_mark(ladder=ladder)
            if mark in {"14", "15", "16", "24", "25", "26"}:
                mbox = mark_box(at[0], at[1], mark, align=at[2], spec=specs.get(wire.id, ""), size=MARK_SIZE)
                by_mark[mark] = (wire.id, mbox)

        assert set(by_mark) == {"14", "15", "16", "24", "25", "26"}, (label, sorted(by_mark))

        for mark in ("15", "14", "16", "24", "25", "26"):
            _wid, mbox = by_mark[mark]
            v_gap = _min_vertical_conductor_gap(mbox, power, resolved.routes)
            assert v_gap >= 2.0, (label, mark, v_gap, mbox)
            for cid, ibox in inks.items():
                assert not boxes_overlap(mbox, ibox, pad=0.0), (label, mark, cid, mbox, ibox)
            for cid, tbox in tag_boxes.items():
                assert not boxes_overlap(mbox, tbox, pad=0.0), (label, mark, cid, mbox, tbox)

        for triplet in (("14", "15", "16"), ("24", "25", "26")):
            boxes = [by_mark[m][1] for m in triplet]
            centers = [(b[0] + b[2]) * 0.5 for b in boxes]
            assert centers[0] < centers[1] < centers[2], (label, triplet, centers)
            for i in range(len(boxes)):
                for j in range(i + 1, len(boxes)):
                    assert not boxes_overlap(boxes[i], boxes[j], pad=0.0), (label, triplet[i], triplet[j])


def test_iec_to_nema_solenoid_conversion_maps_02_panel_cleanly(tmp_path: Path) -> None:
    """SOL1 and SOL2 on 02_vfd_plc_conveyor_panel convert to nema.loads.solenoid with zero review warnings."""

    solenoid_entries = [row for row in ENTRIES if row["id"] == "loads.solenoid"]
    assert len(solenoid_entries) == 1
    assert solenoid_entries[0]["iec"] == "iec.loads.solenoid"
    assert solenoid_entries[0]["nema"] == "nema.loads.solenoid"

    out_yaml = tmp_path / "02_nema.pcad.yaml"
    src_session = Session.open(PANELS / "02_vfd_plc_conveyor_panel.pcad.yaml")
    src_session.convert_standard("nema", out=out_yaml)

    converted = Session.open(out_yaml)
    assert converted.validate() == []
    assert print_sanity_findings(converted.project, converted.catalog) == []

    io_sheet = converted.project.sheet("io")
    for ref in ("SOL1", "SOL2"):
        comp = io_sheet.component(ref)
        assert comp.library_id == "nema.loads.solenoid", (ref, comp.library_id)

    sol_needs_review = [
        finding
        for finding in converted.design_checks()
        if finding.get("check") == "convert.needs_review"
        and finding.get("ref") in {"SOL1", "SOL2"}
    ]
    assert sol_needs_review == [], sol_needs_review

    svg_path = tmp_path / "02_io_nema.svg"
    converted.export_svg(svg_path, sheet_id="io")
    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    texts = {(el.text or "").strip() for el in root.iter() if el.tag.endswith("text")}
    assert "SOL1" in texts and "SOL2" in texts


def test_solenoid_control_ladder_roundtrips_iec_nema_iec_without_review_warnings(
    tmp_path: Path,
) -> None:
    """A dual-solenoid control ladder converts IEC -> NEMA -> IEC cleanly with intact pins and print sanity."""

    s = Session.create("DualSolenoidLadder")
    s.set_title_block(standard="IEC")
    ctrl = s.sheet()
    ctrl.id = "control"
    s.place("iec.terminals.x_2p5", ref="X1-1", x=30, y=50, sheet_id="control", snap=False)
    s.place("iec.terminals.x_2p5", ref="X1-2", x=330, y=50, sheet_id="control", snap=False)
    s.place("iec.operators.pb_no", ref="S1", x=110, y=50, sheet_id="control", snap=False)
    s.place("iec.loads.solenoid", ref="Y1", x=230, y=50, sheet_id="control", snap=False)
    s.place("iec.operators.pb_no", ref="S2", x=110, y=100, sheet_id="control", snap=False)
    s.place("iec.loads.solenoid", ref="Y2", x=230, y=100, sheet_id="control", snap=False)
    s.wire("X1-1.B", "S1.13", sheet_id="control", number="201")
    s.wire("X1-1.B", "S2.13", sheet_id="control", number="201")
    s.wire("S1.14", "Y1.A1", sheet_id="control", number="101")
    s.wire("S2.14", "Y2.A1", sheet_id="control", number="102")
    s.wire("Y1.A2", "X1-2.A", sheet_id="control", number="200")
    s.wire("Y2.A2", "X1-2.A", sheet_id="control", number="200")

    nema_yaml = tmp_path / "sol_ladder_nema.pcad.yaml"
    s.convert_standard("nema", out=nema_yaml)
    nema_session = Session.open(nema_yaml)
    assert nema_session.validate() == []
    assert print_sanity_findings(nema_session.project, nema_session.catalog) == []

    nema_ctrl = nema_session.project.sheet("control")
    for ref in ("SOL1", "SOL2"):
        assert nema_ctrl.component(ref).library_id == "nema.loads.solenoid"
    nema_reviews = [
        f
        for f in nema_session.design_checks()
        if f.get("check") == "convert.needs_review" and f.get("ref") in {"SOL1", "SOL2"}
    ]
    assert nema_reviews == [], nema_reviews

    nema_ends = {w.frm for w in nema_ctrl.wires} | {w.to for w in nema_ctrl.wires}
    assert {"SOL1.A1", "SOL1.A2", "SOL2.A1", "SOL2.A2"}.issubset(nema_ends)

    iec_yaml = tmp_path / "sol_ladder_iec_rt.pcad.yaml"
    nema_session.convert_standard("iec", out=iec_yaml)
    rt_session = Session.open(iec_yaml)
    assert rt_session.validate() == []
    rt_ctrl = rt_session.project.sheet("control")
    for ref in ("Y1", "Y2"):
        assert rt_ctrl.component(ref).library_id == "iec.loads.solenoid"
    rt_reviews = [
        f
        for f in rt_session.design_checks()
        if f.get("check") == "convert.needs_review" and f.get("ref") in {"Y1", "Y2"}
    ]
    assert rt_reviews == [], rt_reviews
