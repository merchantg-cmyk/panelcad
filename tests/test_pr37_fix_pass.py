"""Regression tests for PR #37 review fix pass (items 1-13)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.convert.table import role_prefix_for
from panelcad.core.checks import run_checks
from panelcad.core.models import Component, Project, Sheet, Wire
from panelcad.core.pin_ink import pin_gap
from panelcad.importer.symbols import resolve_symbol
from panelcad.library.catalog import default_catalog
from panelcad.render.painter import note_lines, notes_box, notes_rect
from panelcad.render.qt_painter import text_advance_mm
from panelcad.render.svg import sheet_to_svg


def _checks(project: Project, check_id: str, catalog=None):
    cat = catalog or default_catalog()
    return [f for f in run_checks(project, cat) if f.check == check_id]


def test_importer_prefers_3p_contactor_and_keeps_2p_when_asked():
    cat = default_catalog()
    generic = resolve_symbol(cat, tag="10M-G", type_text="contactor", standard="NEMA/ANSI")
    assert generic["library_id"] in {"nema.contactors.ac3_9a", "nema.contactors.ac3_32a"}

    two_pole = resolve_symbol(cat, tag="K1", type_text="contactor 2p", standard="NEMA/ANSI")
    assert two_pole["library_id"] == "nema.contactors.contactor_2p"

    iec_generic = resolve_symbol(cat, tag="K1", type_text="contactor", standard="IEC")
    assert iec_generic["library_id"] in {"iec.contactors.ac3_9a", "iec.contactors.ac3_32a"}

    iec_2p = resolve_symbol(cat, tag="K1", type_text="contactor 2p", standard="IEC")
    assert iec_2p["library_id"] == "iec.contactors.contactor_2p"


def test_canvas_clamps_notes_to_notes_rect_and_matches_hit_test():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from panelcad.gui.canvas import ComponentItem, SchematicView

    app = QApplication.instance() or QApplication([])
    s = Session.create("CanvasNoteClamp")
    s.set_title_block(standard="IEC")
    note = s.place(
        "iec.notes.block",
        ref="N1",
        x=395.0,
        y=200.0,
        snap=False,
        properties={"text": "Note placed past the right border clamps onto the sheet."},
    )
    nx, ny, nw, nh = notes_rect(note, sheet=s.sheet())
    assert nx < note.x

    view = SchematicView(s)
    try:
        view.resize(1200, 850)
        view.show()
        app.processEvents()
        item = next(
            i for i in view.scene.items() if isinstance(i, ComponentItem) and i.component_id == "N1"
        )
        # Visual and hit-test shape match the clamped rectangle in scene coords.
        clamped_center = QPointF(nx + nw / 2.0, ny + nh / 2.0)
        local_center = item.mapFromScene(clamped_center)
        assert item.shape().contains(local_center)
        assert item.boundingRect().contains(local_center)
        assert item.mapToScene(item._handle.pos()).x() == pytest.approx(nx + nw, abs=1e-3)
        assert item.mapToScene(item._handle.pos()).y() == pytest.approx(ny + nh, abs=1e-3)
        # Raw unclamped right edge outside the clamped box must not hit-test as the note.
        raw_far = item.mapFromScene(QPointF(note.x + nw + 10.0, note.y + nh / 2.0))
        assert not item.shape().contains(raw_far)
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


@pytest.mark.parametrize(
    "start_std,steps",
    [
        ("iec", ()),
        ("nema", ()),
        ("iec", ("nema", "iec")),
        ("nema", ("iec", "nema")),
    ],
)
def test_motion_controller_pin_labels_print_once_in_all_roundtrips(
    tmp_path: Path, start_std: str, steps: tuple[str, ...]
):
    s = Session.create(f"Motion_{start_std}_{len(steps)}")
    s.set_title_block(standard="IEC" if start_std == "iec" else "NEMA/ANSI")
    if start_std == "iec":
        s.place("iec.plc.motion_controller", ref="A1", x=60.0, y=50.0, snap=False)
        s.place("iec.drives.servo_drive", ref="U1", x=220.0, y=50.0, snap=False)
        s.wire("A1.M1_STEP", "U1.STEP", number="S1")
        s.wire("A1.M1_DIR", "U1.DIR", number="S2")
    else:
        s.place("nema.plc.motion_controller", ref="PLC1", x=60.0, y=50.0, snap=False)
        s.place("nema.drives.servo_drive", ref="DRV1", x=220.0, y=50.0, snap=False)
        s.wire("PLC1.M1_STEP", "DRV1.STEP", number="S1")
        s.wire("PLC1.M1_DIR", "DRV1.DIR", number="S2")

    for idx, tgt in enumerate(steps):
        s.convert_standard(
            tgt,
            out=tmp_path / f"rt_{idx}.pcad.yaml",
            workspace=tmp_path / f"rt_{idx}.convert.json",
        )

    svg = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
    texts = re.findall(r">([^<>]+)</text>", svg)
    for axis in ("M1", "M2", "M3"):
        for sig in ("STEP", "DIR", "EN", "HLFB"):
            assert texts.count(f"{axis} {sig}") == 1, (axis, sig, texts)
            assert f"{axis}_{sig}" not in texts, (axis, sig, texts)
    assert texts.count("24V") == 0
    assert texts.count("+24V") == 1
    assert _checks(s.project, "wire_end_off_pin", s.catalog) == []


@pytest.mark.parametrize("lib_id", ["iec.relays.safety_24vdc", "nema.relays.safety_24vdc"])
@pytest.mark.parametrize("ret_label", ["0V", "GND", "COM", "-24V"])
def test_safety_test_pulse_flags_return_rail_short_in_iec_and_nema(lib_id: str, ret_label: str):
    cat = default_catalog()
    proj = Project(
        name=f"SafetyRet_{ret_label}",
        sheets=[
            Sheet(
                id="safety",
                title="Safety",
                kind="schematic",
                components=[
                    Component(id="X1", library_id="iec.terminals.feed_through", x=20, y=40),
                    Component(id="KS1", library_id=lib_id, x=140, y=40),
                ],
                wires=[
                    Wire(id="w1", **{"from": "X1.B", "to": "KS1.S11"}, number=ret_label, net=ret_label),
                    Wire(id="w2", **{"from": "X1.B", "to": "KS1.S21"}, number=ret_label, net=ret_label),
                ],
            )
        ],
    )
    hits = _checks(proj, "safety_test_pulse", cat)
    targets = {f.target for f in hits}
    assert {"S11", "S21"} <= targets
    assert all(f.severity == "error" for f in hits)


@pytest.mark.parametrize("lib_id", ["iec.relays.safety_24vdc", "nema.relays.safety_24vdc"])
def test_safety_input_bypass_s12_s22_to_24v_flagged(lib_id: str):
    cat = default_catalog()
    proj = Project(
        name="SafetyBypass",
        sheets=[
            Sheet(
                id="safety",
                title="Safety",
                kind="schematic",
                components=[
                    Component(id="X1", library_id="iec.terminals.feed_through", x=20, y=40),
                    Component(id="KS1", library_id=lib_id, x=140, y=40),
                ],
                wires=[
                    Wire(id="w1", **{"from": "X1.B", "to": "KS1.S12"}, number="+24V", net="+24V"),
                    Wire(id="w2", **{"from": "X1.B", "to": "KS1.S22"}, number="+24V", net="+24V"),
                ],
            )
        ],
    )
    hits = _checks(proj, "safety_test_pulse", cat)
    targets = {f.target for f in hits}
    assert {"S12", "S22"} <= targets
    assert all(f.severity == "error" for f in hits)


@pytest.mark.parametrize(
    "lib_id,std",
    [
        ("iec.relays.safety_24vdc", "IEC"),
        ("nema.relays.safety_24vdc", "NEMA/ANSI"),
    ],
)
def test_safety_relay_renders_all_default_pin_labels_without_duplicates(lib_id: str, std: str):
    s = Session.create(f"SafetyLabels_{std}")
    s.set_title_block(standard=std)
    s.place(lib_id, ref="KS1", x=100.0, y=60.0, snap=False)
    svg = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
    # Count only text elements near the relay body (excluding A3 zone border digits like "13", "14").
    body_texts = [
        txt
        for x, y, txt in re.findall(r'<text x="([-0-9.]+)" y="([-0-9.]+)"[^>]*>([^<>]+)</text>', svg)
        if 95.0 <= float(x) <= 155.0 and 55.0 <= float(y) <= 140.0
    ]
    for pin_id in ("A1", "A2", "S11", "S12", "S21", "S22", "13", "14", "23", "24", "S33", "S34"):
        assert body_texts.count(pin_id) == 1, (lib_id, pin_id, body_texts)


def test_iec_estop_2nc_right_nc_blades_closed_no_stray_tails():
    cat = default_catalog()
    dev = cat.get("iec.operators.estop_2nc_right")
    comp = Component(id="SF1", library_id=dev.library_id, x=100.0, y=60.0)
    for pin in dev.pins:
        assert pin_gap(dev, comp, pin) == 0.0, f"pin {pin.id} has gap"
    # No stray vertical tails below contact 1 (y=20) or contact 2 (y=42) at x=24.
    stray = [
        p
        for p in dev.primitives
        if p.type == "line"
        and p.x == p.x2 == 24.0
        and ((min(p.y, p.y2) >= 20.0 and max(p.y, p.y2) <= 25.0) or max(p.y, p.y2) > 42.0)
    ]
    assert stray == []
    # Diagonal NC blades cross/meet fixed contact bar at y=13 and y=35.
    blades = [p for p in dev.primitives if p.type == "line" and p.x != p.x2 and p.y != p.y2]
    assert len(blades) == 2
    assert any(min(b.y, b.y2) <= 13.0 and max(b.y, b.y2) >= 18.0 for b in blades)
    assert any(min(b.y, b.y2) <= 35.0 and max(b.y, b.y2) >= 40.0 for b in blades)


def test_note_text_wraps_without_overflow_for_long_tokens_and_wide_caps():
    cases = [
        "PARTNUMBERWITHNOSPACES" * 4,
        "WWWWWWWWWWWW MMMMMMMMMMMM WWWWWWWWWWWW\nWWWWWWWWWWWWWWWWWWWW",
        "Normal sentence explaining the panel wiring standard.",
    ]
    for text in cases:
        comp = Component(id="N1", library_id="iec.notes.block", x=30.0, y=30.0, properties={"text": text})
        w, h = notes_box(comp, 1.0)
        usable = w - 8.0
        lines = note_lines(text, w, 2.6)
        assert lines
        assert h > 10.0
        for line in lines:
            assert text_advance_mm(line, 2.6) <= usable + 0.2, (line, text_advance_mm(line, 2.6), usable)
    normal = Component(
        id="N2",
        library_id="iec.notes.block",
        x=30.0,
        y=30.0,
        properties={"text": "Short note."},
    )
    nw, _nh = notes_box(normal, 1.0)
    assert nw < 60.0


def test_offpage_wire_number_mismatch_flagged_and_matching_clean():
    cat = default_catalog()
    s = Session.create("OffpageMismatch")
    s.set_title_block(standard="IEC")
    a = s.sheet()
    a.id = "sheet_a"
    s.active_sheet_id = "sheet_a"
    s.place("iec.terminals.feed_through", ref="X1-1", x=40.0, y=60.0, snap=False)
    s.place("iec.connection.offpage", ref="OP1", x=120.0, y=60.0, snap=False, properties={"role": "to", "dest_sheet": "sheet_b", "dest_ref": "OP2", "link": "sheet_a:X1-1.B|sheet_b:X2-1.A", "tag": "SIG1"})
    s.wire("X1-1.B", "OP1.A", number="501")

    s.add_sheet("sheet_b", title="Sheet B", make_active=True)
    s.place("iec.connection.offpage_from", ref="OP2", x=40.0, y=60.0, snap=False, properties={"role": "from", "dest_sheet": "sheet_a", "dest_ref": "OP1", "link": "sheet_a:X1-1.B|sheet_b:X2-1.A", "tag": "SIG1"})
    s.place("iec.terminals.feed_through", ref="X2-1", x=120.0, y=60.0, snap=False)
    w_b = s.wire("OP2.A", "X2-1.A", number="999")

    hits = _checks(s.project, "cross_sheet_wire_number", cat)
    assert len(hits) == 1
    assert hits[0].severity == "error"
    assert "501" in hits[0].message and "999" in hits[0].message

    w_b.number = "501"
    assert _checks(s.project, "cross_sheet_wire_number", cat) == []

    w_b.number = ""
    assert _checks(s.project, "cross_sheet_wire_number", cat) == []


def test_safety_relay_nema_conversion_uses_sr_prefix(tmp_path: Path):
    assert role_prefix_for("NEMA/ANSI", category="switching.safety", library_id="iec.relays.safety_24vdc") == "SR"
    s = Session.create("SafetyPrefix")
    s.set_title_block(standard="IEC")
    assert s.ref_prefix_for("iec.relays.safety_24vdc") == "K"
    s.place("iec.relays.safety_24vdc", ref="KS1", x=100.0, y=60.0, snap=False)
    res = s.convert_standard(
        "nema",
        out=tmp_path / "sr_nema.pcad.yaml",
        workspace=tmp_path / "sr_nema.convert.json",
    )
    assert res["tag_map"].get("KS1") == "SR1"
    assert any(c.id == "SR1" and c.library_id == "nema.relays.safety_24vdc" for c in s.sheet().components)


@pytest.mark.parametrize("std", ["IEC", "NEMA/ANSI"])
def test_controller_pin_label_matching_static_text_prints_once(std: str):
    from panelcad.core.models import Device, PinDef
    from panelcad.core.primitives import Primitive

    s = Session.create(f"ControllerPinLabel_{std}")
    s.set_title_block(standard=std)
    s.catalog.devices["synth.motion_3axis"] = Device(
        library_id="synth.motion_3axis",
        id="motion_3axis",
        name="Synthetic Motion Controller",
        category="control.controller",
        ref_prefix="A",
        schematic_width=90.0,
        schematic_height=40.0,
        pins=[
            PinDef(id="M1_STEP", label="M1 STEP", x=90.0, y=12.0, side="right"),
            PinDef(id="M1_DIR", label="M1 DIR", x=90.0, y=20.0, side="right"),
        ],
        primitives=[
            Primitive(type="rect", x=8.0, y=2.0, w=74.0, h=36.0),
            Primitive(type="line", x=82.0, y=12.0, x2=90.0, y2=12.0),
            Primitive(type="line", x=82.0, y=20.0, x2=90.0, y2=20.0),
            Primitive(type="text", x=79.0, y=13.2, text="M1 STEP", size=1.9),
            Primitive(type="text", x=79.0, y=21.2, text="M1 DIR", size=1.9),
        ],
    )
    s.place("synth.motion_3axis", ref="A1", x=60.0, y=60.0, snap=False)
    svg = sheet_to_svg(s.sheet(), s.catalog, project=s.project)
    texts = re.findall(r">([^<>]+)</text>", svg)
    assert texts.count("M1 STEP") == 1, texts
    assert texts.count("M1 DIR") == 1, texts
    assert "M1_STEP" not in texts
    assert "M1_DIR" not in texts
