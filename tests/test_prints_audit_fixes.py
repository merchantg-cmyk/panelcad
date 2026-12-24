"""Regression tests for print-shop audit fixes (H1-H4, M1-M5, L1-L3)."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from panelcad import Session
from panelcad.core.checks import _label_covered, run_checks
from panelcad.core.ink import symbol_ink_box, text_box
from panelcad.core.models import Rail, WireTray
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.core.terminal_strip import reconcile_panel_strips
from panelcad.io.bom import grouped_rows
from panelcad.render.label_avoid import resolve_labels
from panelcad.render.print_package import extract_pdf_text
from panelcad.render.svg import sheet_to_svg
from panelcad.render.wire_labels import boxes_overlap


def _qt_app():
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


def test_h1_h2_l2_tb1_panel_layout_reconcile_bom_and_nema_accessories(tmp_path: Path):
    """TB1 syncs all 7 terminals onto a duct-clear rail, purges stale furniture, and uses NEMA accessories."""

    s = Session.create("Strip Audit")
    s.set_title_block(standard="NEMA/ANSI")
    s.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    for idx in range(1, 7):
        s.place("nema.terminals.x_2p5", ref=f"TB1-{idx}", x=350, y=40 + idx * 16, sheet_id="plc-io", snap=False)
    s.place("nema.terminals.pe", ref="TB1-7", x=350, y=160, sheet_id="plc-io", snap=False)

    enc = s.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    enc.rails = [
        Rail(id="r1", x=38.0, y=68.0, length_mm=185.0, height_mm=35.0),
        Rail(id="r2", x=38.0, y=157.0, length_mm=185.0, height_mm=35.0),
    ]
    # Wire duct directly under r1 (overlaps 47 mm block centered on r1, clears r2).
    enc.trays = [WireTray(id="wt1", x=20.0, y=101.5, length_mm=221.0, width_mm=22.0, orientation="h")]
    # Simulate stale circuit-layout terminal furniture that caused BOM double-counting.
    for idx in range(1, 4):
        s.place(
            "iec.terminals.x_2p5",
            ref=f"X{idx}",
            x=40 + idx * 6,
            y=145.0,
            sheet_id="enclosure",
            properties={"layout_furniture": True, "layout_band": "terminal", "layout_circuit": "plc_motor"},
            snap=False,
        )
    s.place(
        "iec.accessories.end_stop",
        ref="XS9",
        x=30.0,
        y=145.0,
        sheet_id="enclosure",
        properties={"layout_furniture": True, "layout_band": "terminal", "layout_circuit": "plc_motor"},
        snap=False,
    )

    s.open_terminal_strip("TB1")
    panel_ids = {c.id for c in enc.components}
    assert {f"TB1-{i}" for i in range(1, 8)} <= panel_ids
    assert "X1" not in panel_ids and "XS9" not in panel_ids

    # All strip blocks sit on r2 (y around 157 - 11.75 = 145.25), strictly clear of wt1 and non-overlapping.
    tb_comps = [c for c in enc.components if c.id.startswith("TB1-")]
    assert len(tb_comps) == 7
    assert all(c.y > 125.0 for c in tb_comps)
    xs = sorted(c.x for c in tb_comps)
    assert all(b - a >= 5.0 for a, b in zip(xs, xs[1:]))

    # No overlap or wire-duct collision findings.
    findings = run_checks(s.project, s.catalog)
    assert not [f for f in findings if f.check in {"device_overlap", "device_on_wire_duct"}]

    # BOM counts exactly 6 feed-through + 1 PE + 2 end stops + 2 end plates, all NEMA library IDs.
    bom = {row["library_id"]: int(row["qty"]) for row in grouped_rows(s.project, s.catalog)}
    assert bom.get("nema.terminals.x_2p5") == 6
    assert bom.get("nema.terminals.pe") == 1
    assert bom.get("nema.accessories.end_stop") == 2
    assert bom.get("nema.accessories.end_plate") == 2
    assert not any(k.startswith("iec.accessories.") for k in bom)

    # Simulate legacy collapsed stack on r1 and confirm reconcile_panel_strips repairs it cleanly.
    for c in enc.components:
        if c.id.startswith("TB1-"):
            c.x = 47.5
            c.y = 68.0
            c.properties.pop("width_mm", None)
            c.properties.pop("height_mm", None)
    enc.components = [c for c in enc.components if c.id != "TB1-7"]
    assert reconcile_panel_strips(s.project, s.catalog) is True
    assert {f"TB1-{i}" for i in range(1, 8)} <= {c.id for c in enc.components}
    assert not [f for f in run_checks(s.project, s.catalog) if f.check in {"device_overlap", "device_on_wire_duct"}]


def test_h3_m5_standard_conversion_preserves_strip_transmitter_and_accessories(tmp_path: Path):
    """NEMA<->IEC conversion preserves LT1, avoids colon strip tags & REC mangling, and prints cleanly."""

    _qt_app()
    # 1. NEMA -> IEC
    nema = Session.create("NEMA Job")
    nema.set_title_block(standard="NEMA/ANSI")
    io_sh = nema.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    io_sh.drawing_style = "ladder"
    nema.place("nema.plc.analog_1ai_1ao", ref="PLC2", x=280, y=160, sheet_id="plc-io", snap=False)
    nema.place("nema.loads.transmitter_2wire", ref="LT1", x=60, y=180, sheet_id="plc-io", snap=False)
    nema.place("nema.terminals.x_2p5", ref="TB1-1", x=350, y=56, sheet_id="plc-io", snap=False)
    nema.place("nema.terminals.x_2p5", ref="TB1-2", x=350, y=72, sheet_id="plc-io", snap=False)
    nema.place("nema.terminals.pe", ref="TB1-3", x=350, y=96, sheet_id="plc-io", snap=False)
    nema.wire("LT1.SIG", "TB1-1.A", sheet_id="plc-io", number="405")
    nema.wire("TB1-1.B", "PLC2.AI0", sheet_id="plc-io", number="405")
    nema.wire("PLC2.AO0", "TB1-2.A", sheet_id="plc-io", number="406")
    enc = nema.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    enc.rails = [
        Rail(id="r1", x=38.0, y=68.0, length_mm=185.0, height_mm=35.0),
        Rail(id="r2", x=38.0, y=157.0, length_mm=185.0, height_mm=35.0),
    ]
    enc.trays = [WireTray(id="wt1", x=20.0, y=101.5, length_mm=221.0, width_mm=22.0, orientation="h")]
    nema.open_terminal_strip("TB1")

    n2i_path = tmp_path / "n2i.pcad.yaml"
    res = nema.convert_standard("iec", out=n2i_path)
    assert res["done"] is True
    assert res["unmapped"] == []
    assert res["same_netlist"] is True

    converted_iec = Session.open(n2i_path)
    assert converted_iec.validate() == []
    io_ids = {c.id: c.library_id for c in converted_iec.project.sheet("plc-io").components}
    assert io_ids["LT1"] == "iec.loads.transmitter_2wire"
    assert {"X1-1", "X1-2", "X1-3"} <= set(io_ids)
    assert not any(":" in cid for cid in io_ids)
    strip_sheet = next(sh for sh in converted_iec.project.sheets if sh.kind == "terminal")
    assert strip_sheet.strip == "X1"
    pdf_n2i = tmp_path / "n2i-pkg.pdf"
    pkg_res = converted_iec.print_package(pdf_n2i)
    assert pdf_n2i.is_file() and pkg_res["pages"] > 0

    # 2. IEC -> NEMA with stale terminal furniture on enclosure
    iec = Session.create("IEC Job")
    iec.set_title_block(standard="IEC")
    io_iec = iec.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    io_iec.drawing_style = "iec"
    iec.place("iec.plc.analog_1ai_1ao", ref="PLC2", x=280, y=160, sheet_id="plc-io", snap=False)
    iec.place("iec.loads.transmitter_2wire", ref="LT1", x=60, y=180, sheet_id="plc-io", snap=False)
    iec.place("iec.terminals.x_2p5", ref="TB1-1", x=350, y=56, sheet_id="plc-io", snap=False)
    iec.place("iec.terminals.x_2p5", ref="TB1-2", x=350, y=72, sheet_id="plc-io", snap=False)
    iec.place("iec.terminals.pe_4", ref="TB1-3", x=350, y=96, sheet_id="plc-io", snap=False)
    iec.wire("LT1.SIG", "TB1-1.A", sheet_id="plc-io", number="405")
    iec.wire("TB1-1.B", "PLC2.AI0", sheet_id="plc-io", number="405")
    iec.wire("PLC2.AO0", "TB1-2.A", sheet_id="plc-io", number="406")
    enc_i = iec.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    enc_i.rails = [
        Rail(id="r1", x=38.0, y=68.0, length_mm=185.0, height_mm=35.0),
        Rail(id="r2", x=38.0, y=157.0, length_mm=185.0, height_mm=35.0),
    ]
    enc_i.trays = [WireTray(id="wt1", x=20.0, y=101.5, length_mm=221.0, width_mm=22.0, orientation="h")]
    # Add stale furniture like an older saved circuit layout.
    iec.place(
        "iec.terminals.x_2p5",
        ref="X1",
        x=48.0,
        y=145.0,
        sheet_id="enclosure",
        properties={"layout_furniture": True, "layout_band": "terminal", "layout_circuit": "plc_motor"},
        snap=False,
    )
    iec.place(
        "iec.accessories.end_stop",
        ref="XS1",
        x=38.0,
        y=145.0,
        sheet_id="enclosure",
        properties={"role": "end_stop", "layout_furniture": True, "layout_band": "terminal", "layout_circuit": "plc_motor"},
        snap=False,
    )
    iec.open_terminal_strip("TB1")

    i2n_path = tmp_path / "i2n.pcad.yaml"
    res2 = iec.convert_standard("nema", out=i2n_path)
    assert res2["done"] is True
    assert res2["unmapped"] == []
    assert res2["same_netlist"] is True

    converted_nema = Session.open(i2n_path)
    assert converted_nema.validate() == []
    all_ids = {c.id for sh in converted_nema.project.sheets for c in sh.components}
    assert "LT1" in all_ids and "TT1" not in all_ids
    assert {"TB1-1", "TB1-2", "TB1-3"} <= all_ids
    assert not any(cid.startswith("REC") for cid in all_ids)
    assert not any(cid in {"TB2", "TB3", "TB4", "TB5"} for cid in all_ids)
    lt_comp = converted_nema.project.sheet("plc-io").component("LT1")
    assert lt_comp.library_id == "nema.loads.transmitter_2wire"


@pytest.mark.parametrize("style,term_lib", [("ladder", "nema.terminals.x_2p5"), ("iec", "iec.terminals.x_2p5")])
def test_h4_stacked_plc_io_terminal_tags_clear_bodies_and_wires(style: str, term_lib: str):
    """Vertically stacked terminal tags on PLC I/O sheets sit clear of bodies, wires, and neighbors."""

    s = Session.create("Stacked Tags")
    sh = s.project.sheets[0]
    sh.drawing_style = style
    sh.rail_hot = "24V" if style == "ladder" else "L+"
    sh.rail_return = "0V"
    plc_lib = "nema.plc.analog_1ai_1ao" if style == "ladder" else "iec.plc.analog_1ai_1ao"
    tx_lib = "nema.loads.transmitter_2wire" if style == "ladder" else "iec.loads.transmitter_2wire"
    s.place(plc_lib, ref="PLC2", x=300, y=190, snap=False)
    s.place(tx_lib, ref="LT1", x=60, y=215, snap=False)
    for idx in range(1, 7):
        s.place(term_lib, ref=f"TB1-{idx}", x=350, y=40 + idx * 16, snap=False)
    s.wire("LT1.SIG", "TB1-1.A", number="405")
    s.wire("TB1-1.B", "PLC2.AI0", number="405")
    s.wire("PLC2.AO0", "TB1-2.A", number="406")

    resolved = resolve_labels(s.project, s.catalog, sh, ladder=True, sheet_no=1)
    tb_ids = [f"TB1-{i}" for i in range(1, 7)]
    inks = {cid: symbol_ink_box(sh.component(cid), s.catalog.get(sh.component(cid).library_id)) for cid in tb_ids}
    tag_boxes = {}
    for cid in tb_ids:
        x, y, align, size = resolved.tags[cid]
        box = text_box(x, y, cid, size, align)
        assert box is not None
        tag_boxes[cid] = box
        for other_id, ink in inks.items():
            assert not boxes_overlap(box, ink, pad=0.0), f"{cid} tag overlaps {other_id} body"
    for i, cid_a in enumerate(tb_ids):
        for cid_b in tb_ids[i + 1 :]:
            assert not boxes_overlap(tag_boxes[cid_a], tag_boxes[cid_b], pad=0.0), f"{cid_a} overlaps {cid_b}"
    covered = [f for f in _label_covered(s.project, s.catalog, compute=True) if f.ref in set(tb_ids)]
    assert covered == []


def test_m1_wire_list_and_from_to_agree_on_color_and_net_gauge():
    """Wire list resolves COLOR matching from-to and inherits known net gauges."""

    s = Session.create("Wire Spec Sync")
    s.place("iec.contactors.ac3_9a", ref="K1", x=20, y=20)
    s.place("iec.loads.motor_3ph", ref="M1", x=120, y=20)
    s.place("iec.power.psu_24v_5a", ref="PS1", x=20, y=100)
    s.place("iec.operators.pilot_light", ref="H1", x=100, y=100)
    s.place("iec.operators.pilot_light", ref="H2", x=180, y=100)
    s.wire("K1.T1", "M1.U1", net="T1", number="101", gauge="14 AWG")
    s.wire("PS1.plus", "H1.X1", net="24V", number="24V", gauge="16 AWG")
    s.wire("H1.X1", "H2.X1", net="24V", number="24V")  # blank gauge on same 24V net
    s.wire("H1.X2", "H2.X2", net="SIG", number="401")  # unspecified gauge

    wl = s.wire_list_rows()
    assert all(row["color"] for row in wl)
    by_num_wl = {row["number"]: row for row in wl}
    assert by_num_wl["101"]["color"] == "BK"
    assert by_num_wl["24V"]["color"] == "BU"
    assert by_num_wl["401"]["color"] == "BU"
    # Sibling wire on 24V inherits 16 AWG while truly unspecified 401 remains blank in wire_list_rows / TBD in from_to.
    twenty_four = [row for row in wl if row["number"] == "24V"]
    assert all(row["gauge"] == "16 AWG" for row in twenty_four)
    assert by_num_wl["401"]["gauge"] == ""

    ft = {row["wire_number"]: row for row in s.from_to_rows()}
    assert ft["101"]["color"] == "BK" and ft["101"]["size"] == "14"
    assert ft["24V"]["color"] == "BU" and ft["24V"]["size"] == "16"
    assert ft["401"]["color"] == "BU" and ft["401"]["size"] == "TBD"


def test_m2_thermal_and_design_checks_agree_on_watts_and_enclosure_sizing():
    """Design checks and thermal report share one watt total and respect sized vs page-outline enclosures."""

    s = Session.create("Thermal Sync")
    s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20)
    s.place("iec.power.psu_24v_5a", ref="G1", x=100, y=20)
    s.place("iec.breakers.mcb_3p_32a", ref="Q1", x=180, y=20)
    s.place("iec.plc.analog_1ai_1ao", ref="A2", x=260, y=20)
    s.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)

    # Unsized A3 page outline: thermal reports needs_info and checks do not emit a conflicting rise warning.
    report_unsized = s.compute_heat_load()
    assert report_unsized["needs_info"] is True
    assert any(d["ref"] == "A2" and d["watts"] == pytest.approx(5.0) for d in report_unsized["devices"])
    assert not [f for f in run_checks(s.project, s.catalog) if f.check == "heat_rise_over_limit"]

    # Sized enclosure: thermal report and heat_rise_over_limit agree on exact watts and rise.
    s.set_enclosure(width_mm=260, height_mm=340, depth_mm=200, sheet_id="enclosure")
    report_sized = s.compute_heat_load()
    assert report_sized["needs_info"] is False
    heat_checks = [f for f in run_checks(s.project, s.catalog) if f.check == "heat_rise_over_limit"]
    assert len(heat_checks) == 1
    assert f"{report_sized['watts_total']:g} W" in heat_checks[0].message
    assert f"{report_sized['rise_k']:g} K" in heat_checks[0].message


def test_m3_elementary_router_avoids_foreign_pins_and_false_junctions():
    """IEC column / ladder sheets route around aligned foreign pins without different_net_touch findings."""

    s = Session.create("IEC Route Hygiene")
    s.set_title_block(standard="IEC")
    mc = s.project.sheets[0]
    mc.drawing_style = "iec"
    mc.rail_hot = "L+"
    mc.rail_return = "0V"
    s.place("iec.operators.selector_3pos", ref="S3", x=147.0, y=93.0, rotation=90, snap=False)
    s.place("iec.operators.pb_no", ref="S4", x=163.0, y=128.0, rotation=90, snap=False)
    s.place("iec.contactors.aux_no", ref="K2-13", x=182.0, y=123.0, rotation=90, snap=False)
    s.wire("S3.12", "S4.13", net="HAND:3", number="303")
    s.wire("S3.14", "K2-13.13", net="AUTO:1", number="305")

    io = s.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    io.drawing_style = "iec"
    io.rail_hot = "L+"
    io.rail_return = "0V"
    s.place("iec.plc.analog_1ai_1ao", ref="PLC2", x=300, y=190, sheet_id="plc-io", snap=False)
    s.place("iec.loads.transmitter_2wire", ref="LT1", x=60, y=215, sheet_id="plc-io", snap=False)
    for idx in range(1, 6):
        s.place("iec.terminals.x_2p5", ref=f"TB1-{idx}", x=350, y=40 + idx * 16, sheet_id="plc-io", snap=False)
    s.wire("LT1.PLUS", "L+", sheet_id="plc-io", number="L+")
    s.wire("PLC2.Lplus", "L+", sheet_id="plc-io", number="L+")
    s.wire("PLC2.M", "0V", sheet_id="plc-io", number="0V")
    s.wire("LT1.SIG", "TB1-1.A", sheet_id="plc-io", number="405")
    s.wire("TB1-1.B", "PLC2.AI0", sheet_id="plc-io", number="405")
    s.wire("PLC2.AO0", "TB1-2.A", sheet_id="plc-io", number="406")

    dnt = [f for f in print_sanity_findings(s.project, s.catalog, compute_routes=True) if f.check == "different_net_touch"]
    assert dnt == []


def test_m4_plc_io_follows_through_terminals_to_field_device():
    """I/O list traverses terminal blocks to field devices and labels open field terminals clearly."""

    s = Session.create("IO Through TB")
    s.place("nema.plc.analog_1ai_1ao", ref="PLC2", x=280, y=80, snap=False)
    s.place("nema.loads.transmitter_2wire", ref="LT1", x=40, y=80, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-1", x=160, y=80, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-2", x=160, y=120, snap=False)
    s.wire("LT1.SIG", "TB1-1.A", number="405")
    s.wire("TB1-1.B", "PLC2.AI0", number="405")
    s.wire("PLC2.AO0", "TB1-2.A", number="406")

    rows = {r["address"]: r for r in s.io_rows()}
    ai = rows["AI0"]
    assert ai["device"] == "LT1"
    assert ai["tag"] == "LT1"
    assert ai["terminal"] == "TB1-1"
    assert "via TB1-1" in ai["description"]

    ao = rows["AO0"]
    assert ao["spare"] == "no"
    assert ao["device"] == "Field (via TB1-2)"
    assert ao["terminal"] == "TB1-2"
    assert ao["tag"] == "Field_TB1_2"
    assert "Terminal 2.5" not in ao["description"]


def test_l1_terminal_strip_dxf_uses_semantic_layers(tmp_path: Path):
    """Terminal strip DXF puts rail, blocks, jumpers, wire numbers, and text on their own layers."""

    s = Session.create("Strip DXF Layers")
    s.place("iec.terminals.x_2p5", ref="TB1-1", x=40, y=40, snap=False)
    s.place("iec.terminals.x_2p5", ref="TB1-2", x=40, y=70, snap=False)
    s.wire("TB1-1.A", "TB1-2.A", number="101")
    s.jumper_terminals(["TB1-1", "TB1-2"])
    s.open_terminal_strip("TB1")

    dxf_path = tmp_path / "strip-tb1.dxf"
    s.export_dxf(dxf_path, sheet_id="strip-tb1")
    doc = ezdxf.readfile(str(dxf_path))
    layers = {ent.dxf.layer for ent in doc.modelspace()}
    assert {"RAIL", "DEVICES", "TEXT", "WIRES", "WIRE_NUMBERS"} <= layers


def test_l3_empty_cover_sheet_renders_title_and_sheet_index(tmp_path: Path):
    """Multi-sheet empty Cover sheet renders project title and sheet index; single empty sheet stays bare."""

    _qt_app()
    s = Session.create("Motor Control Panel")
    s.set_title_block(drawing_number="E-100", rev="A", standard="NEMA/ANSI")
    s.project.sheets[0].title = "Cover"
    s.add_sheet("power", title="Motor power", kind="schematic", make_active=False)
    s.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=40, sheet_id="power")

    svg = sheet_to_svg(s.project.sheets[0], s.catalog, s.project)
    assert "Motor Control Panel" in svg
    assert "Motor power" in svg
    assert "Electrical Drawing Set" in svg

    pdf_path = tmp_path / "cover.pdf"
    s.export_pdf(pdf_path, sheet_id="main")
    text = extract_pdf_text(pdf_path, 0)
    assert "Motor Control Panel" in text
    assert "Motor power" in text

    # A single-sheet empty schematic named Sheet 1 is untouched.
    bare = Session.create("Bare")
    bare_svg = sheet_to_svg(bare.project.sheets[0], bare.catalog, bare.project)
    assert "Electrical Drawing Set" not in bare_svg
