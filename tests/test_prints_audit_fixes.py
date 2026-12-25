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


def test_m1_wire_list_and_from_to_agree_on_color_and_no_gauge_inheritance():
    """Wire list and from-to agree on color and never silently invent gauges from sibling wires."""

    s = Session.create("Wire Spec Sync")
    s.place("iec.contactors.ac3_9a", ref="K1", x=20, y=20)
    s.place("iec.loads.motor_3ph", ref="M1", x=120, y=20)
    s.place("iec.power.psu_24v_5a", ref="PS1", x=20, y=100)
    s.place("iec.operators.pilot_light", ref="H1", x=100, y=100)
    s.place("iec.operators.pilot_light", ref="H2", x=180, y=100)
    w_pwr = s.wire("K1.T1", "M1.U1", net="T1", number="101", gauge="14 AWG")
    w_24_a = s.wire("PS1.plus", "H1.X1", net="24V", number="24V", gauge="16 AWG")
    w_24_b = s.wire("H1.X1", "H2.X1", net="24V", number="24V")  # blank gauge on same 24V net
    w_sig = s.wire("H1.X2", "H2.X2", net="SIG", number="401")  # unspecified AC/DC & gauge

    wl = s.wire_list_rows()
    assert all(row["color"] for row in wl)
    by_id_wl = {row["wire"]: row for row in wl}
    assert by_id_wl[w_pwr.id]["color"] == "BK"
    assert by_id_wl[w_24_a.id]["color"] == "BU"
    assert by_id_wl[w_24_b.id]["color"] == "BU"
    # Unspecified control wire (unknown AC/DC) resolves to TBD instead of BU.
    assert by_id_wl[w_sig.id]["color"] == "TBD"
    # Sibling wire on 24V does NOT inherit 16 AWG; only own gauge or explicit net_wire_specs fills gauge.
    assert by_id_wl[w_24_a.id]["gauge"] == "16 AWG"
    assert by_id_wl[w_24_b.id]["gauge"] == ""
    assert by_id_wl[w_sig.id]["gauge"] == ""

    ft_by_ends = {tuple(sorted((row["from"], row["to"]))): row for row in s.from_to_rows()}
    ft_pwr = ft_by_ends[tuple(sorted(("K1:T1", "M1:U1")))]
    ft_24_a = ft_by_ends[tuple(sorted(("PS1:plus", "H1:X1")))]
    ft_24_b = ft_by_ends[tuple(sorted(("H1:X1", "H2:X1")))]
    ft_sig = ft_by_ends[tuple(sorted(("H1:X2", "H2:X2")))]
    assert ft_pwr["color"] == "BK" and ft_pwr["size"] == "14"
    assert ft_24_a["color"] == "BU" and ft_24_a["size"] == "16"
    assert ft_24_b["color"] == "BU" and ft_24_b["size"] == "TBD"
    assert ft_sig["color"] == "TBD" and ft_sig["size"] == "TBD"

    # Explicit net_wire_specs entry fills the blank sibling in both reports.
    s.set_net_wire_spec("24V", size="16")
    by_id_wl2 = {row["wire"]: row for row in s.wire_list_rows()}
    assert by_id_wl2[w_24_b.id]["gauge"] == "16"
    ft_by_ends2 = {tuple(sorted((row["from"], row["to"]))): row for row in s.from_to_rows()}
    assert ft_by_ends2[tuple(sorted(("H1:X1", "H2:X1")))]["size"] == "16"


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


def test_iec_horizontal_rail_routes_stay_inside_supply_rails():
    """On IEC horizontal-rail sheets, routed wires never run above L+ or below 0V or cross rails."""

    from panelcad.core.ladder import endpoint_is_rail, iec_rail_ys, rail_geometry
    from panelcad.core.models import PinOverride
    from panelcad.render.wiring import route_sheet_wires

    s = Session.create("IEC Rail Corridor")
    s.set_title_block(standard="IEC")
    io = s.project.sheets[0]
    io.id = "plc-io"
    io.title = "PLC I/O"
    io.drawing_style = "iec"
    io.rail_hot = "L+"
    io.rail_return = "0V"
    io.standard = "IEC"

    a1 = s.place(
        "iec.plc.compact_16dio",
        ref="A1",
        x=139.8,
        y=69.0,
        sheet_id="plc-io",
        properties={
            "role": "plc",
            "ladder_card": True,
            "card_h": 80.0,
            "pin_labels": {
                "Lplus": "L+",
                "I0_0": "I0.0",
                "I0_1": "I0.1",
                "I0_2": "I0.2",
                "M": "M",
                "Q0_0": "Q0.0",
            },
        },
        snap=False,
    )
    a1.pin_overrides = {
        "Lplus": PinOverride(x=8.0, y=0.0, side="top"),
        "I0_0": PinOverride(x=32.0, y=0.0, side="top"),
        "I0_1": PinOverride(x=60.0, y=0.0, side="top"),
        "I0_2": PinOverride(x=88.0, y=0.0, side="top"),
        "M": PinOverride(x=8.0, y=80.0, side="bottom"),
        "Q0_0": PinOverride(x=90.0, y=33.6, side="right"),
    }
    k2 = s.place(
        "iec.relays.k_4co_24vdc",
        ref="K2",
        x=245.8,
        y=102.6,
        sheet_id="plc-io",
        properties={"role": "relay", "ladder_coil": True},
        snap=False,
    )
    k2.pin_overrides = {
        "A1": PinOverride(x=24.0, y=0.0, side="top"),
        "A2": PinOverride(x=24.0, y=55.0, side="bottom"),
    }
    s.place("iec.contactors.aux_no", ref="K1-14", x=181.8, y=38.0, rotation=90, sheet_id="plc-io", snap=False)
    s.place("iec.protection.ol_contact", ref="F1", x=215.8, y=38.0, rotation=90, sheet_id="plc-io", snap=False)
    s.place("iec.contactors.aux_no", ref="S3-14", x=237.8, y=38.0, rotation=90, sheet_id="plc-io", snap=False)
    s.place("iec.plc.analog_1ai_1ao", ref="PLC2", x=300.0, y=190.0, sheet_id="plc-io", snap=False)
    s.place("iec.loads.transmitter_2wire", ref="LT1", x=60.0, y=215.0, sheet_id="plc-io", snap=False)
    for idx in range(1, 7):
        s.place("iec.terminals.x_2p5", ref=f"TB1-{idx}", x=350.0, y=40.0 + idx * 16.0, sheet_id="plc-io", snap=False)
    s.place("iec.terminals.pe_4", ref="TB1-7", x=350.0, y=160.0, sheet_id="plc-io", snap=False)

    s.wire("L+", "A1.Lplus", net="L+", number="L+", sheet_id="plc-io")
    s.wire("A1.M", "0V", net="0V", number="0V", sheet_id="plc-io")
    s.wire("A1.Q0_0", "K2.A1", net="Q0_0", number="401", sheet_id="plc-io")
    s.wire("K2.A2", "0V", net="0V", number="0V", sheet_id="plc-io")
    s.wire("L+", "K1-14.13", net="L+", number="L+", sheet_id="plc-io")
    s.wire("K1-14.14", "A1.I0_0", net="RUN_FB", number="402", sheet_id="plc-io")
    s.wire("L+", "F1.95", net="L+", number="L+", sheet_id="plc-io")
    s.wire("F1.96", "A1.I0_1", net="OL_OK", number="403", sheet_id="plc-io")
    s.wire("L+", "S3-14.13", net="L+", number="L+", sheet_id="plc-io")
    s.wire("S3-14.14", "A1.I0_2", net="AUTO", number="404", sheet_id="plc-io")
    s.wire("LT1.SIG", "PLC2.AI0", number="405", sheet_id="plc-io")
    s.wire("PLC2.M", "0V", number="0V", sheet_id="plc-io")
    s.wire("LT1.PLUS", "L+", number="L+", sheet_id="plc-io")
    s.wire("PLC2.Lplus", "L+", number="L+", sheet_id="plc-io")
    s.wire("LT1.SIG", "TB1-1.A", number="405", sheet_id="plc-io")
    s.wire("TB1-1.B", "PLC2.AI0", number="405", sheet_id="plc-io")
    s.wire("PLC2.AO0", "TB1-2.A", number="406", sheet_id="plc-io")
    s.wire("TB1-3.A", "A1.I0_3", number="407", sheet_id="plc-io")
    s.wire("TB1-4.A", "A1.Q0_1", number="408", sheet_id="plc-io")

    rg = rail_geometry(io, s.project)
    assert rg is not None and rg.kind == "iec"
    top_rail, bot_rail = iec_rail_ys(io)
    assert (rg.top, rg.bottom) == (top_rail, bot_rail)

    routes = route_sheet_wires(io, s.catalog, s.project)
    violations: list[str] = []
    for w in io.wires:
        pts = routes[w.id]
        assert len(pts) >= 2
        a_is_rail = endpoint_is_rail(io, w.frm, s.project)
        b_is_rail = endpoint_is_rail(io, w.to, s.project)
        for p in pts:
            if p.y < top_rail - 1e-6:
                violations.append(f"{w.id} ({w.frm}->{w.to}) goes above L+ ({p.y} < {top_rail})")
            if p.y > bot_rail + 1e-6:
                violations.append(f"{w.id} ({w.frm}->{w.to}) goes below 0V ({p.y} > {bot_rail})")
        if not a_is_rail and not b_is_rail:
            for p in pts:
                if not (top_rail + 0.1 < p.y < bot_rail - 0.1):
                    violations.append(
                        f"non-rail wire {w.id} ({w.frm}->{w.to}) touches/escapes rail at y={p.y} "
                        f"(rails {top_rail}..{bot_rail})"
                    )
        else:
            for p in pts[1:-1]:
                if not (top_rail + 0.1 < p.y < bot_rail - 0.1):
                    violations.append(
                        f"rail-landing wire {w.id} ({w.frm}->{w.to}) interior vertex sits on/outside rail at y={p.y}"
                    )
    assert violations == []

    dnt = [f for f in print_sanity_findings(s.project, s.catalog, compute_routes=True) if f.check == "different_net_touch"]
    assert dnt == []


def test_wire_list_pe_conductors_get_green_yellow():
    """PE wires print GN/YE even under control/* specs, explicit wire color wins, and bare GND is not PE."""

    s = Session.create("PE Colors")
    s.set_title_block(standard="IEC")
    s.set_net_wire_spec("control", color="BU")
    s.set_net_wire_spec("*", color="BU")
    s.place("iec.power.psu_24v_5a", ref="G1", x=60, y=40)
    s.place("iec.connection.offpage_ref", ref="OP5", x=30, y=70, properties={"role": "supply_ref"})
    s.place("iec.terminals.pe_4", ref="TB1-7", x=140, y=70)
    s.place("iec.connection.ground", ref="PE1", x=180, y=70)
    s.place("iec.operators.pilot_light", ref="H1", x=60, y=130)
    s.place("iec.operators.pilot_light", ref="H2", x=140, y=130)
    s.place("iec.operators.pilot_light", ref="H3", x=220, y=130)

    w_pe_pin = s.wire("OP5.A", "G1.PE")
    w_pe_pin.number = ""
    w_pe_pin.number_locked = True
    w_pe_term = s.wire("G1.PE", "TB1-7.A", net="PE", number="PE")
    w_pe_gnd = s.wire("TB1-7.B", "PE1.A", number="409")  # blank net, numeric wire on PE terminal + ground
    w_pe_explicit = s.wire("H3.X1", "PE1.A", net="PE", color="BU")  # explicit wire color preserved on PE
    w_ctrl = s.wire("H1.X1", "H2.X1", net="SIG", number="401")
    w_override = s.wire("H1.X2", "H2.X2", net="GND", color="GN")

    by_id = {row["wire"]: row for row in s.wire_list_rows()}
    assert by_id[w_pe_pin.id]["color"] == "GN/YE"
    assert by_id[w_pe_term.id]["color"] == "GN/YE"
    assert by_id[w_pe_gnd.id]["color"] == "GN/YE"
    assert by_id[w_pe_explicit.id]["color"] == "BU"
    assert by_id[w_ctrl.id]["color"] == "BU"  # control=BU net_wire_spec applies to non-PE control
    assert by_id[w_override.id]["color"] == "GN"

    ft_by_ends = {tuple(sorted((row["from"], row["to"]))): row for row in s.from_to_rows()}
    assert ft_by_ends[tuple(sorted(("G1:PE", "TB1:7")))]["color"] == "GN/YE"
    assert ft_by_ends[tuple(sorted(("TB1:7", "PE1:A")))]["color"] == "GN/YE"
    assert ft_by_ends[tuple(sorted(("H3:X1", "PE1:A")))]["color"] == "BU"
    assert ft_by_ends[tuple(sorted(("H1:X1", "H2:X1")))]["color"] == "BU"

    # Without net_wire_specs, unspecified control and bare GND resolve to TBD (bare GND is NOT PE).
    s.project.net_wire_specs.clear()
    w_bare_gnd = s.wire("H2.X2", "H3.X2", net="GND", number="410")
    by_id2 = {row["wire"]: row for row in s.wire_list_rows()}
    assert by_id2[w_pe_term.id]["color"] == "GN/YE"
    assert by_id2[w_pe_gnd.id]["color"] == "GN/YE"
    assert by_id2[w_ctrl.id]["color"] == "TBD"
    assert by_id2[w_bare_gnd.id]["color"] == "TBD"
    ft_by_ends2 = {tuple(sorted((row["from"], row["to"]))): row for row in s.from_to_rows()}
    assert ft_by_ends2[tuple(sorted(("H1:X1", "H2:X1")))]["color"] == "TBD"
    assert ft_by_ends2[tuple(sorted(("H2:X2", "H3:X2")))]["color"] == "TBD"


def test_conductor_colors_neutral_0v_120vac_and_breaker_to_fuse():
    """Electrical-code colors for neutral N, DC 0V, 120 VAC control, and numeric-pin power vs aux contacts."""

    # 1. Grounded AC neutral: WH for NEMA, BU for IEC.
    for std, expected_n in (("NEMA/ANSI", "WH"), ("IEC", "BU")):
        sn = Session.create(f"Neutral {std}")
        sn.set_title_block(standard=std)
        sn.set_net_wire_spec("control", color="RD")
        prefix = "iec" if std == "IEC" else "nema"
        sn.place(f"{prefix}.power.psu_24v_5a", ref="PS1", x=40, y=40)
        sn.place(f"{prefix}.terminals.x_2p5", ref="TB1-1", x=140, y=40)
        sn.place(f"{prefix}.terminals.x_2p5", ref="TB1-2", x=140, y=80)
        w_n = sn.wire("TB1-1.A", "PS1.N", net="N", number="N")
        w_neut = sn.wire("TB1-2.A", "TB1-2.B", net="NEUTRAL", number="NEUT")
        by_id = {row["wire"]: row for row in sn.wire_list_rows()}
        assert by_id[w_n.id]["color"] == expected_n
        assert by_id[w_neut.id]["color"] == expected_n
        ft = {tuple(sorted((row["from"], row["to"]))): row for row in sn.from_to_rows()}
        assert ft[tuple(sorted(("PS1:N", "TB1:1")))]["color"] == expected_n

    # 2. DC 0V: TBD when grounding status unknown; WH/BU when explicitly grounded; BU when explicitly ungrounded.
    sdc = Session.create("DC 0V Grounding")
    sh = sdc.project.sheets[0]
    sh.rail_hot = "24V"
    sh.rail_return = "0V"
    sdc.place("nema.power.psu_24v_5a", ref="PS1", x=40, y=40)
    sdc.place("nema.operators.pilot_light", ref="PL1", x=140, y=40)
    w_24 = sdc.wire("PS1.plus", "PL1.X1", net="24V", number="24V")
    w_0v = sdc.wire("PS1.minus", "PL1.X2", net="0V", number="0V")
    wl_unknown = {row["wire"]: row for row in sdc.wire_list_rows()}
    assert wl_unknown[w_24.id]["color"] == "BU"
    assert wl_unknown[w_0v.id]["color"] == "TBD"
    ft_unknown = {row["wire_number"]: row for row in sdc.from_to_rows()}
    assert ft_unknown["24V"]["color"] == "BU"
    assert ft_unknown["0V"]["color"] == "TBD"

    # Explicitly ungrounded -> 0V is BU.
    sdc.project.properties["dc_grounded"] = False
    wl_ungrounded = {row["wire"]: row for row in sdc.wire_list_rows()}
    assert wl_ungrounded[w_0v.id]["color"] == "BU"
    ft_ungrounded = {row["wire_number"]: row for row in sdc.from_to_rows()}
    assert ft_ungrounded["0V"]["color"] == "BU"

    # Explicitly grounded via bond to connection.ground -> 0V is WH/BU, bond itself is GN/YE.
    sdc.project.properties.pop("dc_grounded", None)
    sdc.place("nema.connection.ground", ref="PE1", x=40, y=110)
    w_bond = sdc.wire("PS1.minus", "PE1.A", net="0V", number="0V")
    wl_grounded = {row["wire"]: row for row in sdc.wire_list_rows()}
    assert wl_grounded[w_24.id]["color"] == "BU"
    assert wl_grounded[w_0v.id]["color"] == "WH/BU"
    assert wl_grounded[w_bond.id]["color"] == "GN/YE"
    ft_grounded = {tuple(sorted((row["from"], row["to"]))): row for row in sdc.from_to_rows()}
    assert ft_grounded[tuple(sorted(("PS1:minus", "PL1:X2")))]["color"] == "WH/BU"
    assert ft_grounded[tuple(sorted(("PS1:minus", "PE1:A")))]["color"] == "GN/YE"

    # 3. Ungrounded 120 VAC control: RD for hot/switched, TBD for X2 when grounding unknown.
    sac = Session.create("120VAC Control")
    sac.set_title_block(standard="NEMA/ANSI")
    sac.insert_circuit(kind="dol", control="local", control_voltage=120)
    ctrl_wl = [row for row in sac.wire_list_rows() if row["sheet"] == "motor-control"]
    assert ctrl_wl
    for row in ctrl_wl:
        if row["number"] == "X2":
            assert row["color"] == "TBD", row
        else:
            assert row["color"] == "RD", row
    ctrl_ft = [row for row in sac.from_to_rows() if row["from_sheet"] == "motor-control"]
    assert ctrl_ft
    for row in ctrl_ft:
        if row["wire_number"] == "X2":
            assert row["color"] == "TBD", row
        else:
            assert row["color"] == "RD", row

    # 4. Breaker-to-fuse numeric pins 1-6 print BK; NEMA aux contacts, pushbuttons, selectors do NOT.
    sp = Session.create("Power Numeric Pins")
    sp.set_title_block(standard="NEMA/ANSI")
    sp.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=40)
    sp.place("nema.protection.fuse_3p", ref="FU1", x=40, y=120)
    sp.place("nema.contactors.contactor_4p", ref="M1", x=140, y=40)
    sp.place("nema.contactors.reversing_pair", ref="M2", x=220, y=40)
    sp.place("nema.contactors.aux_no", ref="M1-13", x=40, y=200)
    sp.place("nema.operators.pb_no", ref="PB1", x=100, y=200)
    sp.place("nema.operators.selector_3pos", ref="SEL1", x=160, y=200)
    w_cb_fu = sp.wire("CB1.2", "FU1.1", number="101")
    w_l4 = sp.wire("M1.L4", "M1.T4", number="102")
    w_rev = sp.wire("M2.F_L1", "M2.R_L3", number="103")
    w_aux_pb = sp.wire("M1-13.4", "PB1.3", number="201")
    w_pb_sel = sp.wire("PB1.4", "SEL1.2", number="202")
    wl_p = {row["wire"]: row for row in sp.wire_list_rows()}
    assert wl_p[w_cb_fu.id]["color"] == "BK"
    assert wl_p[w_l4.id]["color"] == "BK"
    assert wl_p[w_rev.id]["color"] == "BK"
    assert wl_p[w_aux_pb.id]["color"] == "TBD"
    assert wl_p[w_pb_sel.id]["color"] == "TBD"
    ft_p = {row["wire_number"]: row for row in sp.from_to_rows()}
    assert ft_p["101"]["color"] == "BK"
    assert ft_p["102"]["color"] == "BK"
    assert ft_p["103"]["color"] == "BK"
    assert ft_p["201"]["color"] == "TBD"
    assert ft_p["202"]["color"] == "TBD"


def test_thermal_reads_enclosure_sizing_and_parses_kw_watts():
    """60 W in 600x800x250 steel wall box saved in enclosure_sizing (45 C / 50 C) triggers heat warning, and kW values parse in watts."""

    s = Session.create("Thermal Sizing Fallback")
    s.project.properties["enclosure_sizing"] = {
        "ambient_c": 45.0,
        "max_internal_c": 50.0,
        "material": "steel",
        "nema": "12",
        "vfd_efficiency": 0.96,
    }
    s.place("iec.drives.vfd_1k5", ref="U1", x=40, y=40, properties={"watts": 60})
    s.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    s.set_enclosure(
        width_mm=600,
        height_mm=800,
        depth_mm=250,
        name="600x800x250",
        material="steel",
        mount="wall",
        nema_type="12",
        sheet_id="enclosure",
    )

    report = s.compute_heat_load()
    assert report["ambient_c"] == pytest.approx(45.0)
    assert report["max_internal_c"] == pytest.approx(50.0)
    assert report["allowed_rise_k"] == pytest.approx(5.0)
    assert report["watts_total"] == pytest.approx(60.0)
    assert report["rise_k"] == pytest.approx(8.78, abs=0.05)
    assert report["settings"]["vfd_efficiency"] == pytest.approx(0.96)

    heat = [f for f in run_checks(s.project, s.catalog) if f.check == "heat_rise_over_limit"]
    assert len(heat) == 1
    assert "5 K" in heat[0].message
    assert "45" in heat[0].message

    # Explicit project.properties["thermal"] overrides enclosure_sizing where set.
    s.set_ambient(ambient_c=35.0)
    rep_override = s.compute_heat_load()
    assert rep_override["ambient_c"] == pytest.approx(35.0)
    assert rep_override["max_internal_c"] == pytest.approx(50.0)
    assert rep_override["settings"]["vfd_efficiency"] == pytest.approx(0.96)
    assert not [f for f in run_checks(s.project, s.catalog) if f.check == "heat_rise_over_limit"]

    # parse_watts_value interprets "1.5 kW" as 1500 W, not 1.5 W.
    skw = Session.create("Thermal kW Parse")
    skw.place("iec.drives.vfd_1k5", ref="U1", x=40, y=40, properties={"watts": "1.5 kW"})
    skw.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    skw.set_enclosure(width_mm=600, height_mm=800, depth_mm=250, material="steel", mount="wall", sheet_id="enclosure")
    kw_rep = skw.compute_heat_load()
    u1_row = next(d for d in kw_rep["devices"] if d["ref"] == "U1")
    assert u1_row["watts"] == pytest.approx(1500.0)


def test_nema_to_iec_plc_io_routes_clear_analog_module_body(tmp_path: Path):
    """NEMA->IEC conversion does not stamp obstacle-cutting wire waypoints through the A2 analog module."""

    from panelcad.core.models import PinOverride
    from panelcad.core.route import path_hits_obstacles
    from panelcad.render.wiring import _body_interior, component_obstacle, route_sheet_wires

    nema = Session.create("NEMA PLC Convert")
    nema.set_title_block(standard="NEMA/ANSI")
    io = nema.project.sheets[0]
    io.id = "plc-io"
    io.title = "PLC I/O"
    io.drawing_style = "ladder"
    io.rail_hot = "24V"
    io.rail_return = "0V"

    plc1 = nema.place(
        "nema.plc.compact_16dio",
        ref="PLC1",
        x=151.0,
        y=29.0,
        sheet_id="plc-io",
        properties={"role": "plc", "ladder_card": True, "card_h": 202.0},
        snap=False,
    )
    plc1.pin_overrides = {
        "Lplus": PinOverride(x=0.0, y=16.0, side="left"),
        "M": PinOverride(x=90.0, y=16.0, side="right"),
        "I0_0": PinOverride(x=0.0, y=72.0, side="left"),
        "I0_1": PinOverride(x=0.0, y=108.0, side="left"),
        "I0_2": PinOverride(x=0.0, y=144.0, side="left"),
        "I0_3": PinOverride(x=0.0, y=180.0, side="left"),
        "Q0_0": PinOverride(x=90.0, y=72.0, side="right"),
        "Q0_1": PinOverride(x=90.0, y=108.0, side="right"),
    }
    cr1 = nema.place(
        "nema.relays.k_4co_24vdc",
        ref="CR1",
        x=269.0,
        y=73.5,
        sheet_id="plc-io",
        properties={"role": "relay", "ladder_coil": True},
        snap=False,
    )
    cr1.pin_overrides = {
        "A1": PinOverride(x=0.0, y=27.5, side="left"),
        "A2": PinOverride(x=48.0, y=27.5, side="right"),
    }
    nema.place("nema.contactors.aux_no", ref="M1-14", x=37.0, y=91.0, sheet_id="plc-io", properties={"role": "run_fb"}, snap=False)
    nema.place("nema.plc.analog_1ai_1ao", ref="PLC2", x=300.0, y=190.0, sheet_id="plc-io", snap=False)
    nema.place("nema.loads.transmitter_2wire", ref="LT1", x=60.0, y=215.0, sheet_id="plc-io", snap=False)
    for idx in range(1, 5):
        nema.place("nema.terminals.x_2p5", ref=f"TB1-{idx}", x=350.0, y=40.0 + idx * 16.0, sheet_id="plc-io", snap=False)

    nema.wire("24V", "PLC1.Lplus", net="24V", number="24V", sheet_id="plc-io")
    nema.wire("PLC1.M", "0V", net="0V", number="0V", sheet_id="plc-io")
    nema.wire("PLC1.Q0_0", "CR1.A1", net="Q0_0", number="401", sheet_id="plc-io")
    nema.wire("CR1.A2", "0V", net="0V", number="0V", sheet_id="plc-io")
    nema.wire("24V", "M1-14.3", net="24V", number="24V", sheet_id="plc-io")
    nema.wire("M1-14.4", "PLC1.I0_0", net="RUN_FB", number="402", sheet_id="plc-io")
    nema.wire("LT1.PLUS", "24V", number="24V", sheet_id="plc-io")
    nema.wire("LT1.SIG", "PLC2.AI0", number="405", sheet_id="plc-io")
    nema.wire("PLC2.Lplus", "24V", number="24V", sheet_id="plc-io")
    nema.wire("PLC2.M", "0V", number="0V", sheet_id="plc-io")
    nema.wire("LT1.SIG", "TB1-1.A", number="405", sheet_id="plc-io")
    nema.wire("TB1-1.B", "PLC2.AI0", number="405", sheet_id="plc-io")
    nema.wire("PLC2.AO0", "TB1-2.A", number="406", sheet_id="plc-io")
    nema.wire("TB1-3.A", "PLC1.I0_3", number="407", sheet_id="plc-io")
    nema.wire("TB1-4.A", "PLC1.Q0_1", number="408", sheet_id="plc-io")

    out_path = tmp_path / "nema_to_iec_plc.pcad.yaml"
    res = nema.convert_standard("iec", out=out_path)
    assert res["done"] is True
    assert res["same_netlist"] is True

    conv = Session.open(out_path)
    conv_io = conv.project.sheet("plc-io")
    routes = route_sheet_wires(conv_io, conv.catalog, conv.project)
    a2 = conv_io.component("A2")
    a2_interior = _body_interior(component_obstacle(conv_io, conv.catalog, a2, pad=0.0))
    for w in conv_io.wires:
        pts = routes[w.id]
        assert not path_hits_obstacles(pts, [a2_interior], skip_ends=False), (
            f"converted wire {w.id} ({w.frm}->{w.to}) cuts through A2 body"
        )
    dnt = [
        f
        for f in print_sanity_findings(conv.project, conv.catalog, compute_routes=True)
        if f.check == "different_net_touch" and f.sheet == "plc-io"
    ]
    assert dnt == []
