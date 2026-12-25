"""Regression tests for PanelCAD audit polish items 1-6."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.main import app
from panelcad.core.checks import run_checks
from panelcad.core.enclosure import SizingOptions, device_heat, parse_watts_value
from panelcad.core.ink import symbol_ink_box, text_box
from panelcad.core.models import Rail, Revision, WireTray
from panelcad.core.thermal import compute_heat_load, settings_from
from panelcad.render.contents import _fit_cover_title, _latest_cover_revision
from panelcad.render.label_avoid import clear_resolved_labels, resolve_labels
from panelcad.render.print_package import (
    _report_spec,
    _resolved_widths,
    extract_pdf_text,
    wrap_lines,
)
from panelcad.render.svg import sheet_to_svg
from panelcad.render.wire_labels import boxes_overlap


def _qt_app():
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


# ---------------------------------------------------------------------------
# 1. Terminal-strip check alignment and nema.yaml footprint
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "std,term_lib,pe_lib,stop_refs",
    [
        ("NEMA/ANSI", "nema.terminals.x_2p5", "nema.terminals.pe", ("XS1", "XS2")),
        ("IEC", "iec.terminals.x_2p5", "iec.terminals.pe_4", ("XS3", "XS4")),
    ],
)
def test_electrical_checks_reconciles_stale_terminal_strips_like_check_and_validate(
    tmp_path: Path,
    std: str,
    term_lib: str,
    pe_lib: str,
    stop_refs: tuple[str, str],
):
    """panelcad electrical checks runs the same strip layout repair as check and validate."""

    s = Session.create("Strip Pipeline")
    s.set_title_block(standard=std)
    s.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    for idx in range(1, 7):
        s.place(term_lib, ref=f"TB1-{idx}", x=350, y=40 + idx * 16, sheet_id="plc-io", snap=False)
    s.place(pe_lib, ref="TB1-7", x=350, y=160, sheet_id="plc-io", snap=False)

    enc = s.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    enc.rails = [
        Rail(id="r1", x=38.0, y=68.0, length_mm=221.0, height_mm=35.0),
        Rail(id="r2", x=38.0, y=157.0, length_mm=221.0, height_mm=35.0),
    ]
    enc.trays = [WireTray(id="wt1", x=38.0, y=101.5, length_mm=221.0, width_mm=22.0, orientation="h")]
    # Simulate stale collapsed strip sync on r1 (y=56.25 hitting wt1 at y=101.5).
    s.place(
        "iec.accessories.end_stop",
        ref=stop_refs[0],
        x=38.0,
        y=56.25,
        sheet_id="enclosure",
        properties={"strip": "TB1", "accessory": "end_stop", "end": "left"},
        snap=False,
    )
    s.place(
        "iec.accessories.end_stop",
        ref=stop_refs[1],
        x=47.5,
        y=56.25,
        sheet_id="enclosure",
        properties={"strip": "TB1", "accessory": "end_stop", "end": "right"},
        snap=False,
    )
    path = tmp_path / f"{std.lower().replace('/', '_')}.pcad.yaml"
    s.save(path)

    runner = CliRunner()
    elec_res = runner.invoke(app, ["electrical", "checks", str(path), "--json"])
    chk_res = runner.invoke(app, ["check", str(path), "--json"])
    val_res = runner.invoke(app, ["validate", str(path), "--design", "--json"])

    elec_data = json.loads(elec_res.output)
    chk_data = json.loads(chk_res.output)
    val_data = json.loads(val_res.output)

    for label, rows in (
        ("electrical checks", elec_data["problems"]),
        ("check", chk_data["problems"]),
        ("validate --design", val_data["design"]),
    ):
        duct = [r for r in rows if r["check"] == "device_on_wire_duct"]
        assert duct == [], f"{label} reported stale wire-duct findings: {duct}"

    elec_keys = {(r["check"], r["ref"], r["sheet"]) for r in elec_data["problems"]}
    chk_keys = {(r["check"], r["ref"], r["sheet"]) for r in chk_data["problems"]}
    assert elec_keys == chk_keys


def test_nema_x_2p5_footprint_is_real_din_terminal_block():
    """nema.terminals.x_2p5 has the real 5.2 x 47 mm DIN-rail footprint, matching IEC."""

    s = Session.create("Footprint Check")
    nema_dev = s.catalog.get("nema.terminals.x_2p5")
    iec_dev = s.catalog.get("iec.terminals.x_2p5")

    assert nema_dev.panel.width_mm == pytest.approx(5.2)
    assert nema_dev.panel.height_mm == pytest.approx(47.0)
    assert nema_dev.panel.depth_mm == pytest.approx(48.0)
    assert nema_dev.panel.din_rail is True
    assert nema_dev.panel.in_panel is True
    assert nema_dev.panel.mount == "din_rail"
    assert (nema_dev.panel.width_mm, nema_dev.panel.height_mm, nema_dev.panel.depth_mm) == (
        iec_dev.panel.width_mm,
        iec_dev.panel.height_mm,
        iec_dev.panel.depth_mm,
    )


# ---------------------------------------------------------------------------
# 2. wires.csv unknown gauges
# ---------------------------------------------------------------------------


def test_wires_csv_exports_unknown_gauges_as_tbd_and_roundtrips(tmp_path: Path):
    """Unknown wire gauges export as TBD in wires.csv and do not stamp literal TBD on re-import."""

    s = Session.create("Wires CSV TBD")
    s.place("iec.contactors.ac3_9a", ref="K1", x=20, y=20)
    s.place("iec.loads.motor_3ph", ref="M1", x=120, y=20)
    s.place("iec.operators.pilot_light", ref="H1", x=20, y=90)
    s.place("iec.operators.pilot_light", ref="H2", x=120, y=90)
    w_known = s.wire("K1.T1", "M1.U1", net="T1", number="101", gauge="14 AWG")
    w_blank = s.wire("K1.T2", "M1.V1", net="T2", number="102")
    w_space = s.wire("H1.X1", "H2.X1", net="SIG", number="201")
    w_space.gauge = "   "

    csv_path = tmp_path / "wires.csv"
    s.export_wire_list(csv_path)
    by_id = {row["wire"]: row for row in csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines())}
    assert by_id[w_known.id]["gauge"] == "14 AWG"
    assert by_id[w_blank.id]["gauge"] == "TBD"
    assert by_id[w_space.id]["gauge"] == "TBD"

    pack = tmp_path / "pack"
    s.export_package(pack, pdf=False)
    pack_by_id = {
        row["wire"]: row
        for row in csv.DictReader((pack / "wires.csv").read_text(encoding="utf-8").splitlines())
    }
    assert pack_by_id[w_known.id]["gauge"] == "14 AWG"
    assert pack_by_id[w_blank.id]["gauge"] == "TBD"
    assert pack_by_id[w_space.id]["gauge"] == "TBD"

    # Re-importing wires.csv into a fresh sheet keeps TBD gauges blank on the wire model.
    fresh = Session.create("Reimport")
    fresh.place("iec.contactors.ac3_9a", ref="K1", x=20, y=20)
    fresh.place("iec.loads.motor_3ph", ref="M1", x=120, y=20)
    fresh.place("iec.operators.pilot_light", ref="H1", x=20, y=90)
    fresh.place("iec.operators.pilot_light", ref="H2", x=120, y=90)
    imp = fresh.import_wires(csv_path)
    assert imp["errors"] == []
    assert len(imp["added"]) == 3
    by_num = {w.number: w for w in fresh.sheet().wires}
    assert by_num["101"].gauge == "14 AWG"
    assert by_num["102"].gauge == ""
    assert by_num["201"].gauge == ""
    assert by_num["201"].color == ""


# ---------------------------------------------------------------------------
# 3. I/O list column widths and wrapping
# ---------------------------------------------------------------------------


def test_io_list_columns_and_wrapping_keep_field_via_terminal_clean(tmp_path: Path):
    """I/O list table keeps 'Field (via TB1-3)', 'Field (via X1-3)', and terminals on single lines."""

    _qt_app()
    s = Session.create("IO Table Widths")
    s.place("nema.plc.analog_1ai_1ao", ref="PLC2", x=280, y=80, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-3", x=160, y=80, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-12", x=160, y=120, snap=False)
    s.wire("PLC2.AI0", "TB1-3.A", number="405")
    s.wire("PLC2.AO0", "TB1-12.A", number="406")

    rows = s.io_rows()
    keys, labels, raw_widths = _report_spec("plc_io", rows)
    assert "terminal" in keys and "TERMINAL" in labels
    widths = _resolved_widths(raw_widths, 215.9)
    dev_w = widths[keys.index("device")]
    term_w = widths[keys.index("terminal")]

    assert wrap_lines("Field (via TB1-3)", dev_w, 2.15) == ["Field (via TB1-3)"]
    assert wrap_lines("Field (via X1-3)", dev_w, 2.15) == ["Field (via X1-3)"]
    assert wrap_lines("Field (via TB1-12)", dev_w, 2.15) == ["Field (via TB1-12)"]
    assert wrap_lines("TB1-12", term_w, 2.15) == ["TB1-12"]
    assert wrap_lines("X1-12", term_w, 2.15) == ["X1-12"]

    # Even in a deliberately narrow cell, parenthetical "(via TB1-3)" stays intact on one line.
    narrow = wrap_lines("Field (via TB1-3)", 16.0, 2.15)
    assert narrow == ["Field", "(via TB1-3)"]

    pdf = tmp_path / "io_report.pdf"
    s.print_package(pdf, sections=["plc_io"])
    text = extract_pdf_text(pdf, 0)
    assert "Field (via TB1-3)" in text
    assert "TB1-3" in text
    assert "TERMINAL" in text


# ---------------------------------------------------------------------------
# 4. Thermal and enclosure input hardening
# ---------------------------------------------------------------------------


def test_unsized_enclosure_emits_heat_not_checked_note_and_info_finding(tmp_path: Path):
    """Unsized enclosure emits an info finding and report note instead of silently omitting heat."""

    _qt_app()
    s = Session.create("Unsized Thermal")
    s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20)
    s.place("iec.power.psu_24v_5a", ref="G1", x=100, y=20)
    s.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)

    report = s.compute_heat_load()
    assert report["needs_info"] is True
    assert "Enclosure not sized, heat not checked" in report["recommendation"]["summary"]
    assert any(
        item["check"] == "heat_not_checked"
        and item["severity"] == "info"
        and "Enclosure not sized, heat not checked" in item["message"]
        for item in report["findings"]
    )

    findings = run_checks(s.project, s.catalog)
    info_hits = [f for f in findings if f.check == "heat_not_checked"]
    assert len(info_hits) == 1
    assert info_hits[0].severity == "info"
    assert "Enclosure not sized, heat not checked" in info_hits[0].message
    assert not [f for f in findings if f.check == "heat_rise_over_limit"]

    pdf = tmp_path / "thermal_unsized.pdf"
    s.compute_heat_load(path=pdf)
    pdf_text = extract_pdf_text(pdf, 0)
    assert "Enclosure not sized, heat not checked" in pdf_text

    # Once sized, heat_not_checked clears cleanly.
    s.set_enclosure(width_mm=600, height_mm=800, depth_mm=250, sheet_id="enclosure")
    sized_findings = run_checks(s.project, s.catalog)
    assert not [f for f in sized_findings if f.check == "heat_not_checked"]


@pytest.mark.parametrize(
    "bad_val",
    [
        -5,
        -5.0,
        "-5",
        "-5 W",
        "-0.5kW",
        "-0.5 kW",
        "\u22125 W",
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "inf",
        "-inf",
        "NaN W",
        "inf kW",
    ],
)
def test_negative_nan_and_infinite_watts_fall_back_to_estimate(bad_val):
    """Invalid negative, NaN, or infinite watts are rejected and fall back to estimates."""

    assert parse_watts_value(bad_val) is None

    s = Session.create("Bad Watts")
    s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20, properties={"watts": bad_val})
    s.place("iec.breakers.mcb_3p_32a", ref="Q1", x=120, y=20, properties={"heat_w": bad_val})
    s.add_sheet("panel", title="Enclosure", kind="panel_layout", make_active=False)
    s.set_enclosure(width_mm=600, height_mm=800, depth_mm=250, sheet_id="panel")

    # enclosure.device_heat rejects bad watts and falls back to the VFD estimate.
    u1_comp = s.sheet().component("U1")
    u1_dev = s.catalog.get(u1_comp.library_id)
    est_w, src = device_heat(u1_dev, u1_comp, SizingOptions())
    assert src == "vfd_estimate"
    assert est_w is not None and est_w > 0

    # thermal.compute_heat_load also rejects bad watts and falls back to estimates.
    report = compute_heat_load(s.project, s.catalog, s.parts)
    by_ref = {row["ref"]: row for row in report["devices"]}
    assert by_ref["U1"]["basis"] == "estimate"
    assert by_ref["U1"]["watts"] == pytest.approx(est_w, abs=0.05)
    assert by_ref["Q1"]["basis"] == "estimate"
    assert by_ref["Q1"]["watts"] == pytest.approx(4.0)


def test_parse_watts_value_accepts_valid_nonnegative_values():
    assert parse_watts_value(0) == 0.0
    assert parse_watts_value("0 W") == 0.0
    assert parse_watts_value("12.5 W") == pytest.approx(12.5)
    assert parse_watts_value("1.5 kW") == pytest.approx(1500.0)


def test_thermal_settings_from_parses_strings_safely_without_value_error():
    """settings_from parses unit strings like '45 C' and safely defaults invalid strings."""

    s = Session.create("Settings Parse")
    s.project.properties["enclosure_sizing"] = {
        "ambient_c": "45 C",
        "max_internal_c": "55 °C",
        "vfd_efficiency": "96%",
    }
    parsed = settings_from(s.project)
    assert parsed.ambient_c == pytest.approx(45.0)
    assert parsed.max_internal_c == pytest.approx(55.0)
    assert parsed.vfd_efficiency == pytest.approx(0.96)

    s.project.properties["enclosure_sizing"] = {
        "ambient_c": "not-a-number",
        "max_internal_c": "inf",
        "vfd_efficiency": "invalid",
        "psu_efficiency": float("nan"),
        "transformer_efficiency": -0.5,
    }
    s.project.properties["thermal"] = {
        "min_internal_c": "bad",
        "min_ambient_c": "-10 C",
    }
    fallback = settings_from(s.project)
    assert fallback.ambient_c == pytest.approx(40.0)
    assert fallback.max_internal_c == pytest.approx(50.0)
    assert fallback.vfd_efficiency == pytest.approx(0.97)
    assert fallback.psu_efficiency == pytest.approx(0.88)
    assert fallback.transformer_efficiency == pytest.approx(0.95)
    assert fallback.min_internal_c is None
    assert fallback.min_ambient_c == pytest.approx(-10.0)


# ---------------------------------------------------------------------------
# 5. Cover sheet polish
# ---------------------------------------------------------------------------


def test_cover_sheet_wraps_long_title_handles_many_sheets_and_picks_latest_revision():
    """Cover sheet wraps long titles, never silently clips >19 sheets, and selects latest rev."""

    long_title = (
        "Automated Multi-Zone Industrial Pump Station Variable Frequency Drive "
        "Motor Control Center and Telemetry Integration Panel Assembly"
    )
    assert len(long_title) > 110
    lines, size = _fit_cover_title(long_title, 366.0)
    assert len(lines) >= 2
    assert all(len(line) * size * 0.60 <= 366.0 + 1e-6 for line in lines)
    assert " ".join(lines) == long_title

    s = Session.create(long_title)
    s.set_title_block(drawing_number="E-500", standard="NEMA/ANSI")
    s.project.sheets[0].title = "Cover"
    # Chronological oldest-first revisions: latest must be C.
    s.project.title_block.revisions = [
        Revision(rev="A", date="2026-01-05", description="Draft"),
        Revision(rev="B", date="2026-04-10", description="Review"),
        Revision(rev="C", date="2026-09-20", description="Construction"),
    ]
    assert _latest_cover_revision(s.project) == ("C", "2026-09-20")

    # Newest-first revisions (issue_revision order): latest must still be C.
    s.project.title_block.revisions = list(reversed(s.project.title_block.revisions))
    assert _latest_cover_revision(s.project) == ("C", "2026-09-20")

    # Numeric chronological revisions: latest must be 2.
    s.project.title_block.revisions = [
        Revision(rev="0", date="2026-01-01"),
        Revision(rev="1", date="2026-02-01"),
        Revision(rev="2", date="2026-03-01"),
    ]
    assert _latest_cover_revision(s.project) == ("2", "2026-03-01")

    # Non-monotonic labels with dates: latest date wins.
    s.project.title_block.revisions = [
        Revision(rev="PRELIM", date="2026-01-01"),
        Revision(rev="IFC", date="2026-05-01"),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "2026-05-01")

    # 24 sheets on A3: 2-column layout lists every sheet with zero silent clipping.
    s.project.title_block.revisions = [
        Revision(rev="A", date="2026-01-05"),
        Revision(rev="C", date="2026-09-20"),
    ]
    for i in range(2, 25):
        s.add_sheet(f"s-{i:02d}", title=f"Feeder Sheet {i:02d}", kind="schematic", make_active=False)
    svg_24 = sheet_to_svg(s.project.sheets[0], s.catalog, s.project)
    assert "REV: C" in svg_24
    assert "DATE: 2026-09-20" in svg_24
    assert "Feeder Sheet 24" in svg_24

    # 46 sheets on A3: exceeds 2-column capacity and renders a clear continuation indicator.
    for i in range(25, 47):
        s.add_sheet(f"s-{i:02d}", title=f"Feeder Sheet {i:02d}", kind="schematic", make_active=False)
    svg_46 = sheet_to_svg(s.project.sheets[0], s.catalog, s.project)
    assert "... (+" in svg_46 and "more sheets)" in svg_46


# ---------------------------------------------------------------------------
# 6. Conversion and label polish
# ---------------------------------------------------------------------------


def test_iec_to_nema_no_self_collision_warning_when_tag_keeps_name(tmp_path: Path):
    """Keeping a valid tag name (XS3 -> XS3) does not emit a self-collision warning."""

    iec = Session.create("No Self Collision")
    iec.set_title_block(standard="IEC")
    io_sh = iec.add_sheet("plc-io", title="PLC I/O", kind="schematic")
    io_sh.drawing_style = "iec"
    iec.place("iec.terminals.x_2p5", ref="TB1-1", x=350, y=56, sheet_id="plc-io", snap=False)
    iec.place("iec.terminals.x_2p5", ref="TB1-2", x=350, y=72, sheet_id="plc-io", snap=False)

    enc = iec.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    enc.rails = [
        Rail(id="r1", x=38.0, y=68.0, length_mm=221.0, height_mm=35.0),
        Rail(id="r2", x=38.0, y=157.0, length_mm=221.0, height_mm=35.0),
    ]
    # Stale layout furniture XS1/XS2 plus real strip end stops XS3/XS4.
    iec.place(
        "iec.accessories.end_stop",
        ref="XS1",
        x=38.0,
        y=145.25,
        sheet_id="enclosure",
        properties={"role": "end_stop", "layout_furniture": True, "layout_band": "terminal"},
        snap=False,
    )
    iec.place(
        "iec.accessories.end_stop",
        ref="XS2",
        x=74.3,
        y=145.25,
        sheet_id="enclosure",
        properties={"role": "end_stop", "layout_furniture": True, "layout_band": "terminal"},
        snap=False,
    )
    iec.place(
        "iec.accessories.end_stop",
        ref="XS3",
        x=38.0,
        y=56.25,
        sheet_id="enclosure",
        properties={"strip": "TB1", "accessory": "end_stop", "end": "left"},
        snap=False,
    )
    iec.place(
        "iec.accessories.end_stop",
        ref="XS4",
        x=47.5,
        y=56.25,
        sheet_id="enclosure",
        properties={"strip": "TB1", "accessory": "end_stop", "end": "right"},
        snap=False,
    )

    out_path = tmp_path / "no_self_collision.pcad.yaml"
    res = iec.convert_standard("nema", out=out_path)
    assert res["done"] is True
    for ch in res.get("chunks") or []:
        for iss in ch.get("issues") or []:
            assert iss.get("flag") != "tag_collision", iss
        for dec in ch.get("decisions") or []:
            assert dec.get("reason_code") != "tag_collision", dec


def test_isa_multiletter_transmitter_prefixes_preserved_only_for_transmitters(tmp_path: Path):
    """Multi-letter ISA-5.1 transmitter prefixes persist on transmitters only, leaving other devices alone."""

    s = Session.create("ISA Transmitters")
    s.set_title_block(standard="IEC")
    prefixes = ("AIT", "LIT", "PIT", "PDT", "FIT", "TIT", "DPI")
    for idx, pfx in enumerate(prefixes):
        lib = "iec.loads.transmitter_4wire" if idx % 2 else "iec.loads.transmitter_2wire"
        s.place(lib, ref=f"{pfx}1", x=40 + idx * 42, y=60, snap=False)
    # Generic IEC sensor prefix B1 still converts to NEMA TT1.
    s.place("iec.loads.transmitter_2wire", ref="B1", x=40, y=140, snap=False)
    # Non-transmitters with the same letter prefixes must NOT be gated as transmitters.
    s.place("iec.operators.pilot_light", ref="LIT2", x=120, y=140, snap=False)
    s.place("iec.relays.k_4co_24vdc", ref="FIT2", x=200, y=140, snap=False)
    s.place("iec.breakers.mcb_3p_32a", ref="DPI2", x=280, y=140, snap=False)

    out_nema = tmp_path / "isa_nema.pcad.yaml"
    res = s.convert_standard("nema", out=out_nema)
    assert res["done"] is True
    conv = Session.open(out_nema)
    comps = {c.id: c.library_id for c in conv.project.sheets[0].components}

    for idx, pfx in enumerate(prefixes):
        expected_lib = "nema.loads.transmitter_4wire" if idx % 2 else "nema.loads.transmitter_2wire"
        assert comps.get(f"{pfx}1") == expected_lib, (pfx, comps)

    assert comps.get("TT1") == "nema.loads.transmitter_2wire"
    assert "B1" not in comps
    # Non-transmitters converted to their normal NEMA prefixes (PL, CR, CB).
    assert "LIT2" not in comps
    assert "FIT2" not in comps
    assert "DPI2" not in comps
    assert comps.get("PL1") == "nema.operators.pilot_light"
    assert comps.get("CR1") == "nema.relays.k_4co_24vdc"
    assert comps.get("CB1") == "nema.breakers.mcb_3p_32a"


def test_stacked_plc_io_terminal_labels_keep_consistent_side():
    """TB1-6 and TB1-7 align on the same side as TB1-1..TB1-5 when space permits."""

    s = Session.create("Stacked Consistency")
    sh = s.project.sheets[0]
    sh.drawing_style = "ladder"
    sh.rail_hot = "24V"
    sh.rail_return = "0V"
    s.place("nema.plc.analog_1ai_1ao", ref="PLC2", x=290, y=190, snap=False)
    s.place("nema.loads.transmitter_2wire", ref="LT1", x=60, y=215, snap=False)
    for idx in range(1, 7):
        s.place("nema.terminals.x_2p5", ref=f"TB1-{idx}", x=350, y=40 + idx * 16, snap=False)
    s.place("nema.terminals.pe", ref="TB1-7", x=350, y=160, snap=False)
    # Wires on left and right of TB1-1..TB1-5 only; TB1-6 and TB1-7 are unwired on the left.
    s.wire("LT1.SIG", "TB1-1.A", number="405")
    s.wire("TB1-1.B", "PLC2.AI0", number="405")
    s.wire("PLC2.AO0", "TB1-2.A", number="406")
    s.wire("24V", "TB1-3.A", number="24V")
    s.wire("24V", "TB1-4.A", number="24V")
    s.wire("24V", "TB1-5.A", number="24V")

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=True, sheet_no=4)
    sides: dict[str, str] = {}
    boxes: dict[str, tuple[float, float, float, float]] = {}
    inks: dict[str, tuple[float, float, float, float]] = {}
    for idx in range(1, 8):
        cid = f"TB1-{idx}"
        comp = sh.component(cid)
        ink = symbol_ink_box(comp, s.catalog.get(comp.library_id))
        inks[cid] = ink
        x, y, align, size = resolved.tags[cid]
        box = text_box(x, y, cid, size, align)
        assert box is not None
        boxes[cid] = box
        if x >= ink[2]:
            sides[cid] = "right"
        elif x <= ink[0]:
            sides[cid] = "left"
        else:
            sides[cid] = "center"

    assert len(set(sides.values())) == 1, f"Inconsistent terminal label sides: {sides}"
    assert sides["TB1-6"] == sides["TB1-1"]
    assert sides["TB1-7"] == sides["TB1-1"]
    for cid, box in boxes.items():
        for other_id, ink in inks.items():
            assert not boxes_overlap(box, ink, pad=0.0), f"{cid} overlaps {other_id}"


def test_label_avoid_comment_matches_26mm_threshold():
    """The stacked-terminal threshold comment in label_avoid.py matches the 26.0 mm check."""

    src_path = Path(__file__).resolve().parents[1] / "src" / "panelcad" / "render" / "label_avoid.py"
    text = src_path.read_text(encoding="utf-8")
    assert "spaced <= 26 mm vertically" in text
    assert "spaced <= 24 mm vertically" not in text
    assert "abs(float(a.y) - float(b.y)) <= 26.0" in text
