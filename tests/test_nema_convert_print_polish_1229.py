"""Regression tests for NEMA conversion and cross-reference print polish."""

from __future__ import annotations

import math
import unicodedata
from pathlib import Path

from panelcad.api.session import Session
from panelcad.core.ladder import RAIL_INSET, is_ladder_sheet
from panelcad.core.models import Component, Wire
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.core.route import component_aabb
from panelcad.core.zones import zone_grid
from panelcad.render.io_ladder import io_bus_spans, io_bus_xs
from panelcad.render.print_package import extract_pdf_text
from panelcad.render.sheet_labels import (
    _line_number_boxes,
    colliding_sheet_labels,
    sheet_conductor_boxes,
)
from panelcad.render.titleblock import working_rect
from panelcad.render.wire_labels import boxes_overlap
from panelcad.render.wiring import route_sheet_wires
from panelcad.render.xref import annotation_box, place_xref_labels

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PANELS = EXAMPLES / "panels"


def _normalize_pdf_text(text: str) -> str:
    """Normalize PDF ligatures (fi, fl, ffi, etc.) across Windows/Linux fonts."""

    return unicodedata.normalize("NFKC", text or "")


def _box_gap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


def test_convert_01_and_03_panels_to_nema_validate_sanity_and_render_print_package(
    tmp_path: Path,
) -> None:
    """Panels 01 and 03 convert cleanly to NEMA without broken E-stop pins or print crashes."""

    for filename in (
        "01_dol_motor_starter.pcad.yaml",
        "03_booster_pump_control_panel.pcad.yaml",
    ):
        src = PANELS / filename
        out_yaml = tmp_path / f"{src.stem}_nema.pcad.yaml"
        s = Session.open(src)
        s.convert_standard("nema", out=out_yaml)

        converted = Session.open(out_yaml)
        assert converted.validate() == [], filename
        assert print_sanity_findings(converted.project, converted.catalog) == [], filename

        control = converted.project.sheet("control")
        es1 = control.component("ES1")
        assert es1.library_id == "nema.operators.estop_2nc", (filename, es1.library_id)

        pkg_pdf = tmp_path / f"{src.stem}_nema_package.pdf"
        res = converted.print_package(pkg_pdf, paper="mixed")
        assert pkg_pdf.is_file() and pkg_pdf.stat().st_size > 0
        assert res["pages"] >= 10
        text = _normalize_pdf_text(extract_pdf_text(pkg_pdf))
        assert "NEMA/ANSI" in text
        assert "ES1" in text


def test_cross_sheet_blocked_symbol_keeps_other_sheet_wires_intact(tmp_path: Path) -> None:
    """Swapping an unwired layout copy must not rewrite wires on another sheet whose copy stayed."""

    s = Session.create("CrossSheetScope")
    s.set_title_block(standard="IEC")
    ctrl = s.sheet()
    ctrl.id = "control"
    s.place("iec.operators.pb_nc", ref="S1", x=60, y=60, sheet_id="control", snap=False)
    s.assign_part("S1", "GCX1101")
    s.place("iec.contactors.coil", ref="K1", x=140, y=60, sheet_id="control", snap=False)
    s.wire("S1.12", "K1.A1", sheet_id="control", net="CTRL")
    # Wire an unmapped extra pin on control so S1 on control stays as iec.operators.pb_nc.
    ctrl.wires.append(Wire.model_validate({"id": "W_EXTRA", "from": "S1.99", "to": "K1.A2"}))

    # Matching door copy has zero wires, so its door_layout swap succeeds.
    s.add_sheet("door", title="Door", kind="door_layout")
    s.project.sheet("door").components.append(
        Component(
            id="S1",
            library_id="iec.operators.pb_nc",
            x=100.0,
            y=100.0,
            properties=dict(ctrl.component("S1").properties),
        )
    )

    out_yaml = tmp_path / "cross_sheet_nema.pcad.yaml"
    s.convert_standard("nema", out=out_yaml)

    ctrl_after = s.project.sheet("control")
    pb_ctrl = ctrl_after.component("PB1")
    assert pb_ctrl.library_id == "iec.operators.pb_nc"
    ends = {w.frm for w in ctrl_after.wires} | {w.to for w in ctrl_after.wires}
    assert "PB1.12" in ends
    assert "PB1.2" not in ends


def test_convert_dol_starter_dual_channel_estops_become_nema_2nc(tmp_path: Path) -> None:
    """Dual-channel IEC E-stops in dol_starter convert to NEMA 2NC instead of staying IEC."""

    out_yaml = tmp_path / "dol_starter_nema.pcad.yaml"
    s = Session.open(EXAMPLES / "dol_starter.pcad.yaml")
    s.convert_standard("nema", out=out_yaml)

    converted = Session.open(out_yaml)
    assert converted.validate() == []
    assert converted.project.sheet("control").component("ES1").library_id == "nema.operators.estop_2nc"
    assert converted.project.sheet("io").component("ES2").library_id == "nema.operators.estop_2nc"

    for sid in ("control", "io"):
        svg_path = tmp_path / f"dol_{sid}.svg"
        converted.export_svg(svg_path, sheet_id=sid)
        assert svg_path.is_file() and svg_path.stat().st_size > 0


def test_nema_three_phase_power_sheet_omits_ladder_rung_numbers(tmp_path: Path) -> None:
    """3-phase vertical power schematics do not draw left-margin ladder rung numbers over feeders."""

    out_yaml = tmp_path / "03_nema.pcad.yaml"
    s = Session.open(PANELS / "03_booster_pump_control_panel.pcad.yaml")
    s.convert_standard("nema", out=out_yaml)

    converted = Session.open(out_yaml)
    power = converted.project.sheet("power")
    assert _line_number_boxes(converted.project, power, converted.catalog, sheet_no=1) == []

    svg_path = tmp_path / "03_power.svg"
    converted.export_svg(svg_path, sheet_id="power")
    import xml.etree.ElementTree as ET

    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    wx = working_rect(power)[0]
    left_margin_rungs = [
        (float(el.attrib.get("x", "999")), (el.text or "").strip())
        for el in root.iter()
        if el.tag.endswith("text")
        and (el.text or "").strip() in {"101", "102", "103", "104", "105", "111", "112", "116"}
        and wx <= float(el.attrib.get("x", "999")) <= wx + RAIL_INSET
    ]
    assert left_margin_rungs == [], left_margin_rungs


def test_nema_panel_02_io_rung_numbers_clear_vertical_wire_bundle(tmp_path: Path) -> None:
    """Converted Panel 02 I/O sheet keeps left-margin rung numbers clear of the 24V wire bundle."""

    out_02 = tmp_path / "02_nema.pcad.yaml"
    s02 = Session.open(PANELS / "02_vfd_plc_conveyor_panel.pcad.yaml")
    s02.convert_standard("nema", out=out_02)
    c02 = Session.open(out_02)
    io_02 = c02.project.sheet("io")
    rung_boxes_02 = _line_number_boxes(c02.project, io_02, c02.catalog, sheet_no=3)
    assert rung_boxes_02
    cond_boxes_02 = sheet_conductor_boxes(io_02, c02.catalog, project=c02.project)
    for rname, rbox in rung_boxes_02:
        for cname, cbox in cond_boxes_02:
            assert not boxes_overlap(rbox, cbox, pad=0.0), (rname, rbox, cname, cbox)


def test_nema_dol_starter_io_rung_numbers_clear_painted_24v_bus(tmp_path: Path) -> None:
    """Converted dol_starter I/O sheet keeps rung numbers clear of the painted 24V bus and wires."""

    out_dol = tmp_path / "dol_nema.pcad.yaml"
    sdol = Session.open(EXAMPLES / "dol_starter.pcad.yaml")
    sdol.convert_standard("nema", out=out_dol)
    cdol = Session.open(out_dol)
    io_dol = cdol.project.sheet("io")
    rung_boxes_dol = _line_number_boxes(cdol.project, io_dol, cdol.catalog, sheet_no=3)
    assert rung_boxes_dol
    routes_dol = route_sheet_wires(io_dol, cdol.catalog, project=cdol.project)
    supply_x, _zero_x = io_bus_xs()
    (sup_top, sup_bot), _ret_span = io_bus_spans(
        io_dol, cdol.catalog, project=cdol.project, routes=routes_dol
    )
    bus_box = (supply_x - 0.5, sup_top, supply_x + 0.5, sup_bot)
    cond_boxes_dol = sheet_conductor_boxes(io_dol, cdol.catalog, project=cdol.project)
    for rname, rbox in rung_boxes_dol:
        assert not boxes_overlap(rbox, bus_box, pad=0.0), (rname, rbox, bus_box)
        for cname, cbox in cond_boxes_dol:
            assert not boxes_overlap(rbox, cbox, pad=0.0), (rname, rbox, cname, cbox)


def test_nema_seal_in_cr1_xref_stays_adjacent_to_coil_and_clear_of_rail() -> None:
    """CR1's NEMA cross-reference stays beside CR1 instead of detaching across the sheet."""

    s = Session.open(EXAMPLES / "xref_nema_seal_in.pcad.yaml")
    sheet = s.project.sheet("control")
    placed = place_xref_labels(s.project, s.catalog, sheet, ladder=True)

    cr1_hit = [item for item in placed if item[0].owner == "CR1" and item[0].kind == "coil"]
    assert len(cr1_hit) == 1
    ann, x, y, align = cr1_hit[0]
    xref_box = annotation_box(ann, x, y, align)

    cr1 = sheet.component("CR1")
    dev = s.catalog.get(cr1.library_id)
    scale = cr1.visual_scale()
    coil_box = component_aabb(
        cr1.x,
        cr1.y,
        dev.schematic_width * scale,
        dev.schematic_height * scale,
        int(cr1.rotation or 0),
        bool(cr1.mirror),
    )

    # CR1's cross-reference must stay visually attached to CR1 (gap <= 8 mm),
    # not detached 30+ mm away down-left.
    assert _box_gap(coil_box, xref_box) <= 8.0, (coil_box, xref_box)
    assert not boxes_overlap(coil_box, xref_box, pad=0.0), (coil_box, xref_box)

    wx, wy, ww, wh = working_rect(sheet)
    right_rail_x = wx + ww - RAIL_INSET
    rail_box = (right_rail_x - 0.5, wy + 8.0, right_rail_x + 0.5, wy + wh - 6.0)
    assert not boxes_overlap(xref_box, rail_box, pad=0.2), (xref_box, rail_box)

    grid = zone_grid(sheet)
    assert xref_box[0] >= grid.wx and xref_box[2] <= grid.wx + grid.ww
    assert (
        colliding_sheet_labels(
            s.project,
            s.catalog,
            sheet,
            ladder=is_ladder_sheet(sheet, s.project),
            sheet_no=1,
        )
        == []
    )
