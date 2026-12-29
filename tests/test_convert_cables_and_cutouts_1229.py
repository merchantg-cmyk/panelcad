"""Regression tests for field-cable remapping and door-cutout parity during standard conversion."""

from __future__ import annotations

from pathlib import Path

import ezdxf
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
from panelcad.convert.table import counterpart
from panelcad.core.cables import FIELD_CUT_BACK, SPARE_END, termination_rows
from panelcad.core.checks import run_checks
from panelcad.core.cutout import load_cutout_library
from panelcad.core.models import Cable, CableConductor, Panel
from panelcad.examples.field_cables import (
    build_plc_hoa_analog_sample,
    build_reversing_motor_sample,
)
from panelcad.render.cable_schedule import write_cable_schedule_pdf
from panelcad.render.print_package import extract_pdf_text

REPO_ROOT = Path(__file__).resolve().parents[1]
EX_02 = REPO_ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"

_GROUND_SUFFIXES = (" PE / EMC shield clamp", " PE", " frame")
_NON_REF_TEXTS = frozenset(
    {
        SPARE_END,
        FIELD_CUT_BACK,
        "panel PE / EMC shield clamp",
        "panel chassis ground",
    }
)


def _schematic_components(session: Session) -> dict[str, tuple[str, object]]:
    found: dict[str, tuple[str, object]] = {}
    for sheet in session.project.sheets:
        if sheet.kind in {"panel_layout", "door_layout", "terminal"}:
            continue
        for comp in sheet.components:
            found.setdefault(comp.id, (sheet.id, comp))
    return found


def _known_strips(session: Session) -> set[str]:
    strips: set[str] = set()
    for sheet in session.project.sheets:
        if sheet.kind == "terminal" and str(sheet.strip or "").strip():
            strips.add(str(sheet.strip).strip())
        for comp in sheet.components:
            val = str(comp.properties.get("strip") or "").strip()
            if val:
                strips.add(val)
    return strips


def _assert_endpoint_resolves(
    session: Session,
    token: str,
    comps: dict[str, tuple[str, object]],
    *,
    allow_virtual_pe: bool = False,
) -> None:
    text = str(token or "").strip()
    assert text, "expected non-empty structured endpoint"
    if text in _NON_REF_TEXTS:
        return
    for suffix in _GROUND_SUFFIXES:
        if text.endswith(suffix):
            head = text[: -len(suffix)]
            assert head in comps, f"ground/shield ref {head!r} from {text!r} not in schematic components"
            return
    if "." in text:
        ref, pin = text.split(".", 1)
        assert ref in comps, f"endpoint ref {ref!r} from {text!r} not in schematic components"
        _sid, comp = comps[ref]
        device = session.catalog.get(comp.library_id)
        pin_ids = {p.id for p in device.pins}
        if allow_virtual_pe and pin == "PE":
            return
        assert pin in pin_ids, f"pin {pin!r} from {text!r} not on {comp.library_id} pins {sorted(pin_ids)}"
        return
    assert text in comps, f"terminal/device ref {text!r} not in schematic components"


def _assert_cables_resolve_against_project(session: Session) -> None:
    comps = _schematic_components(session)
    strips = _known_strips(session)
    wires_by_key = {
        (sh.id, w.id): w
        for sh in session.project.sheets
        for w in sh.wires
    }
    assert session.project.cables, "expected at least one cable"
    for cable in session.project.cables:
        if cable.from_strip:
            assert cable.from_strip in strips, f"cable {cable.tag} from_strip {cable.from_strip!r} not in {strips}"
        if cable.to_strip:
            assert cable.to_strip in strips, f"cable {cable.tag} to_strip {cable.to_strip!r} not in {strips}"
        if cable.from_device:
            assert cable.from_device in comps, f"cable {cable.tag} from_device {cable.from_device!r} missing"
        if cable.to_device:
            assert cable.to_device in comps, f"cable {cable.tag} to_device {cable.to_device!r} missing"
        for term in cable.from_terminals:
            _assert_endpoint_resolves(session, term, comps)
            if cable.from_strip:
                assert term.startswith(cable.from_strip + "-") or term.startswith(cable.from_strip + ":"), (
                    f"{term!r} does not match from_strip {cable.from_strip!r}"
                )
        for term in cable.to_terminals:
            _assert_endpoint_resolves(session, term, comps)
            if cable.to_strip:
                assert term.startswith(cable.to_strip + "-") or term.startswith(cable.to_strip + ":"), (
                    f"{term!r} does not match to_strip {cable.to_strip!r}"
                )
        for land in cable.assignments:
            if land.spare:
                continue
            if land.panel_terminal:
                _assert_endpoint_resolves(session, land.panel_terminal, comps)
            if land.field_terminal:
                _assert_endpoint_resolves(
                    session,
                    land.field_terminal,
                    comps,
                    allow_virtual_pe=(land.role == "ground"),
                )
            if land.wire_id:
                assert (land.sheet, land.wire_id) in wires_by_key, (
                    f"cable {cable.tag} conductor {land.id} wire ({land.sheet!r}, {land.wire_id!r}) missing"
                )
                wire = wires_by_key[(land.sheet, land.wire_id)]
                expected_num = str(wire.number or wire.net or "").strip()
                if expected_num:
                    assert land.wire_number == expected_num, (
                        f"cable {cable.tag} conductor {land.id} wire_number {land.wire_number!r} != wire {expected_num!r}"
                    )
                wire_ends = {str(wire.frm), str(wire.to)}
                wire_refs = {end.split(".", 1)[0] for end in wire_ends}
                for end_tok in (land.panel_terminal, land.field_terminal):
                    if "." in end_tok:
                        assert end_tok in wire_ends, (
                            f"cable {cable.tag} conductor {land.id} endpoint {end_tok!r} not in wire ends {wire_ends}"
                        )
                    else:
                        assert end_tok in wire_refs, (
                            f"cable {cable.tag} conductor {land.id} terminal {end_tok!r} not in wire refs {wire_refs}"
                        )


def _cable_snapshot(session: Session) -> list[dict]:
    return [c.model_dump(mode="json") for c in session.project.cables]


def test_reversing_motor_cables_nema_to_iec_and_roundtrip(tmp_path: Path) -> None:
    """Reversing motor sample remaps TB1/MTR1/T1-T3 to X1/M1/U1-W1 on NEMA->IEC and round-trips back."""

    session = build_reversing_motor_sample()
    orig_cables = _cable_snapshot(session)
    _assert_cables_resolve_against_project(session)

    session.convert_standard("IEC", out=tmp_path / "rev_iec.pcad.yaml")
    _assert_cables_resolve_against_project(session)

    assert len(session.project.cables) == 1
    cable = session.project.cables[0]
    assert cable.tag == "W101"
    assert cable.from_strip == "X1"
    assert cable.from_terminals == ["X1-1", "X1-2", "X1-3", "X1-G"]
    assert cable.to_device == "M1"
    assert cable.cable_type == "3C+G #14 TC-ER"
    assert cable.route == "TRAY-A"
    assert cable.length == 120.0
    assert cable.slack_pct == 10.0

    lands = {item.id: item for item in cable.assignments}
    assert (lands["1"].panel_terminal, lands["1"].field_terminal) == ("X1-1", "M1.U1")
    assert (lands["2"].panel_terminal, lands["2"].field_terminal) == ("X1-2", "M1.V1")
    assert (lands["3"].panel_terminal, lands["3"].field_terminal) == ("X1-3", "M1.W1")
    assert (lands["G"].panel_terminal, lands["G"].field_terminal) == ("X1-G", "M1.PE")

    pdf_path = write_cable_schedule_pdf(session, tmp_path / "rev_iec_cables.pdf")
    pdf_text = extract_pdf_text(pdf_path)
    assert "X1-1" in pdf_text
    assert "M1.U1" in pdf_text
    assert "TB1-1" not in pdf_text
    assert "MTR1.T1" not in pdf_text

    # Round-trip IEC -> NEMA restores original NEMA cable references.
    session.convert_standard("NEMA", out=tmp_path / "rev_nema_back.pcad.yaml")
    _assert_cables_resolve_against_project(session)
    assert _cable_snapshot(session) == orig_cables


def test_reversing_motor_cables_iec_to_nema_wire_numbers_and_keep_modes(tmp_path: Path) -> None:
    """IEC->NEMA updates strip, device, pins, and renumbered wire numbers, and respects wire_mode='keep'."""

    def _build_fresh_iec_reversing() -> Session:
        s = build_reversing_motor_sample()
        s.convert_standard("IEC", out=tmp_path / "seed_iec.pcad.yaml")
        # Clear conversion metadata so IEC -> NEMA runs as a fresh first-pass conversion.
        s.project.properties.pop("convert_standard", None)
        for idx, land in enumerate(s.project.cables[0].assignments, start=1):
            if not land.wire_id:
                continue
            wire = next(w for w in s.sheet(land.sheet).wires if w.id == land.wire_id)
            iec_num = f"1.{idx}"
            wire.number = iec_num
            land.wire_number = iec_num
        return s

    # Default line_ref wire renumbering: IEC -> NEMA -> IEC round-trip.
    s_renum = _build_fresh_iec_reversing()
    iec_orig = _cable_snapshot(s_renum)
    _assert_cables_resolve_against_project(s_renum)

    s_renum.convert_standard("NEMA", out=tmp_path / "iec_to_nema.pcad.yaml")
    _assert_cables_resolve_against_project(s_renum)

    cable = s_renum.project.cables[0]
    assert cable.from_strip == "TB1"
    assert cable.from_terminals == ["TB1-1", "TB1-2", "TB1-3", "TB1-G"]
    assert cable.to_device == "MTR1"
    lands = {item.id: item for item in cable.assignments}
    assert (lands["1"].panel_terminal, lands["1"].field_terminal) == ("TB1-1", "MTR1.T1")
    assert (lands["2"].panel_terminal, lands["2"].field_terminal) == ("TB1-2", "MTR1.T2")
    assert (lands["3"].panel_terminal, lands["3"].field_terminal) == ("TB1-3", "MTR1.T3")
    assert (lands["G"].panel_terminal, lands["G"].field_terminal) == ("TB1-G", "MTR1.PE")
    # Wire numbers followed the converted NEMA wires (1.1 -> 101, 1.2 -> 102, 1.3 -> 103).
    assert [lands["1"].wire_number, lands["2"].wire_number, lands["3"].wire_number] == [
        "101",
        "102",
        "103",
    ]

    s_renum.convert_standard("IEC", out=tmp_path / "iec_roundtrip_back.pcad.yaml")
    _assert_cables_resolve_against_project(s_renum)
    assert _cable_snapshot(s_renum) == iec_orig

    # wire_mode="keep" preserves IEC wire numbers on both wires and cable conductors.
    s_keep = _build_fresh_iec_reversing()
    s_keep.convert_standard("NEMA", out=tmp_path / "iec_to_nema_keep.pcad.yaml", wire_mode="keep")
    _assert_cables_resolve_against_project(s_keep)
    keep_lands = {item.id: item for item in s_keep.project.cables[0].assignments}
    assert [keep_lands["1"].wire_number, keep_lands["2"].wire_number, keep_lands["3"].wire_number] == [
        "1.1",
        "1.2",
        "1.3",
    ]


def test_plc_sample_cables_tag_collision_both_directions_and_roundtrip(tmp_path: Path) -> None:
    """PLC sample handles M1 contactor/motor tag-swap collision in both directions and preserves prose."""

    session = build_plc_hoa_analog_sample()
    orig_cables = _cable_snapshot(session)
    _assert_cables_resolve_against_project(session)

    # Confirm pre-conversion collision setup: M1 is a contactor and MTR1 is the motor.
    pre_comps = _schematic_components(session)
    assert pre_comps["M1"][1].library_id.startswith("nema.contactors.")
    assert pre_comps["MTR1"][1].library_id.startswith("nema.loads.motor")

    res_iec = session.convert_standard("IEC", out=tmp_path / "plc_iec.pcad.yaml")
    assert res_iec["tag_map"]["M1"] == "K1"
    assert res_iec["tag_map"]["MTR1"] == "M1"
    _assert_cables_resolve_against_project(session)

    by_tag = {c.tag: c for c in session.project.cables}
    w101 = by_tag["W101"]
    assert w101.from_strip == ""
    assert w101.from_device == "U1"
    assert w101.to_device == "M1"
    assert w101.from_terminals == ["U1.U", "U1.V", "U1.W"]
    assert w101.cable_type == "3C+G #12 VFD shielded"
    assert w101.route == "TRAY-A"
    assert "520-UM001" in w101.shield_note
    w101_lands = {item.id: item for item in w101.assignments}
    assert (w101_lands["1"].panel_terminal, w101_lands["1"].field_terminal) == ("U1.U", "M1.U1")
    assert (w101_lands["2"].panel_terminal, w101_lands["2"].field_terminal) == ("U1.V", "M1.V1")
    assert (w101_lands["3"].panel_terminal, w101_lands["3"].field_terminal) == ("U1.W", "M1.W1")
    assert (w101_lands["G"].panel_terminal, w101_lands["G"].field_terminal) == ("U1 PE", "M1 frame")
    assert (w101_lands["SH"].panel_terminal, w101_lands["SH"].field_terminal) == (
        "U1 PE / EMC shield clamp",
        "M1 frame",
    )

    w102 = by_tag["W102"]
    assert w102.from_strip == "X1"
    assert w102.from_device == ""
    assert w102.to_device == "TT1"
    assert w102.from_terminals == ["X1-1", "X1-2", "X1-G"]
    assert w102.cable_type == "2PR #18 shielded instrument"
    assert w102.route == "TRAY-A"
    assert "1756-IN063" in w102.shield_note
    w102_lands = {item.id: item for item in w102.assignments}
    assert (w102_lands["1A"].panel_terminal, w102_lands["1A"].field_terminal) == ("X1-1", "TT1.1")
    assert (w102_lands["1B"].panel_terminal, w102_lands["1B"].field_terminal) == ("X1-2", "TT1.2")
    assert (w102_lands["2A"].panel_terminal, w102_lands["2A"].field_terminal) == (SPARE_END, SPARE_END)
    assert (w102_lands["2B"].panel_terminal, w102_lands["2B"].field_terminal) == (SPARE_END, SPARE_END)
    assert (w102_lands["SH"].panel_terminal, w102_lands["SH"].field_terminal) == ("X1-G", FIELD_CUT_BACK)

    # Verify termination table rows reflect converted references.
    term_rows = termination_rows(session.project)
    assert any(r["panel_terminal"] == "U1.U" and r["field_terminal"] == "M1.U1" for r in term_rows)
    assert any(r["panel_terminal"] == "X1-1" and r["field_terminal"] == "TT1.1" for r in term_rows)
    assert not any("VFD1" in r["panel_terminal"] or "MTR1" in r["field_terminal"] for r in term_rows)
    assert not any("TB2" in r["panel_terminal"] for r in term_rows)

    # Round-trip back to NEMA restores exact original cables.
    session.convert_standard("NEMA", out=tmp_path / "plc_nema_back.pcad.yaml")
    _assert_cables_resolve_against_project(session)
    assert _cable_snapshot(session) == orig_cables

    # Also test keep_numbers=True: TB2 becomes X2 instead of X1.
    s_keep_num = build_plc_hoa_analog_sample()
    s_keep_num.convert_standard("IEC", out=tmp_path / "plc_iec_keep_num.pcad.yaml", keep_numbers=True)
    _assert_cables_resolve_against_project(s_keep_num)
    w102_keep = next(c for c in s_keep_num.project.cables if c.tag == "W102")
    assert w102_keep.from_strip == "X2"
    assert w102_keep.from_terminals == ["X2-1", "X2-2", "X2-G"]

    # Fresh IEC -> NEMA conversion (no stored inverse map): K1->M1 and M1->MTR1 tag-swap collision.
    s_fresh_iec = build_plc_hoa_analog_sample()
    s_fresh_iec.convert_standard("IEC", out=tmp_path / "plc_seed_iec.pcad.yaml")
    s_fresh_iec.project.properties.pop("convert_standard", None)
    fresh_iec_snap = _cable_snapshot(s_fresh_iec)

    res_nema = s_fresh_iec.convert_standard("NEMA", out=tmp_path / "plc_fresh_nema.pcad.yaml")
    assert res_nema["tag_map"]["K1"] == "M1"
    assert res_nema["tag_map"]["M1"] == "MTR1"
    _assert_cables_resolve_against_project(s_fresh_iec)
    fresh_w101 = next(c for c in s_fresh_iec.project.cables if c.tag == "W101")
    assert fresh_w101.from_device == "VFD1"
    assert fresh_w101.to_device == "MTR1"
    assert fresh_w101.from_terminals == ["VFD1.U", "VFD1.V", "VFD1.W"]
    fresh_lands = {item.id: item for item in fresh_w101.assignments}
    assert (fresh_lands["1"].panel_terminal, fresh_lands["1"].field_terminal) == ("VFD1.U", "MTR1.T1")
    assert (fresh_lands["G"].panel_terminal, fresh_lands["G"].field_terminal) == ("VFD1 PE", "MTR1 frame")

    # Round-trip back to IEC restores the fresh IEC cable state.
    s_fresh_iec.convert_standard("IEC", out=tmp_path / "plc_fresh_iec_back.pcad.yaml")
    _assert_cables_resolve_against_project(s_fresh_iec)
    assert _cable_snapshot(s_fresh_iec) == fresh_iec_snap


def test_interpanel_cables_and_free_text_preservation(tmp_path: Path) -> None:
    """Interpanel cable from_strip/to_strip/to_terminals remap both ways while prose notes stay verbatim."""

    session = Session.create("Interpanel")
    session.project.title_block.standard = "NEMA/ANSI"
    session.project.panels = [
        Panel(id="CP1", tag="CP1", name="Main panel"),
        Panel(id="CP2", tag="CP2", name="Remote panel"),
    ]
    for idx in (1, 2):
        session.place(
            "nema.terminals.x_2p5",
            ref=f"TB1-{idx}",
            x=60,
            y=40 + idx * 20,
            properties={"strip": "TB1", "terminal": str(idx)},
            snap=False,
        )
        session.place(
            "nema.terminals.x_2p5",
            ref=f"TB2-{idx}",
            x=180,
            y=40 + idx * 20,
            properties={"strip": "TB2", "terminal": str(idx)},
            snap=False,
        )
        session.wire(f"TB1-{idx}.B", f"TB2-{idx}.A", number=f"10{idx}")

    wires = {w.frm: w for w in session.sheet().wires}
    custom_note = "TB1 spare conductor, coiled and taped"
    session.project.cables.append(
        Cable(
            tag="W201",
            kind="interpanel",
            from_panel="CP1",
            to_panel="CP2",
            from_strip="TB1",
            to_strip="TB2",
            from_terminals=["TB1-1", "TB1-2"],
            to_terminals=["TB2-1", "TB2-2"],
            cable_type="3C #16 TC-ER",
            conductors=3,
            gauge="#16",
            route="CONDUIT-1",
            assignments=[
                CableConductor(
                    id="1",
                    panel_terminal="TB1-1",
                    field_terminal="TB2-1",
                    sheet="main",
                    wire_id=wires["TB1-1.B"].id,
                    wire_number="101",
                    role="signal",
                ),
                CableConductor(
                    id="2",
                    panel_terminal="TB1-2",
                    field_terminal="TB2-2",
                    sheet="main",
                    wire_id=wires["TB1-2.B"].id,
                    wire_number="102",
                    role="signal",
                ),
                CableConductor(
                    id="3",
                    panel_terminal=custom_note,
                    field_terminal=custom_note,
                    role="spare",
                    spare=True,
                ),
            ],
        )
    )
    orig = _cable_snapshot(session)
    _assert_cables_resolve_against_project(session)

    session.convert_standard("IEC", out=tmp_path / "inter_iec.pcad.yaml")
    _assert_cables_resolve_against_project(session)
    cable = session.project.cables[0]
    assert cable.from_panel == "CP1"
    assert cable.to_panel == "CP2"
    assert cable.from_strip == "X1"
    assert cable.to_strip == "X2"
    assert cable.from_terminals == ["X1-1", "X1-2"]
    assert cable.to_terminals == ["X2-1", "X2-2"]
    lands = {item.id: item for item in cable.assignments}
    assert (lands["1"].panel_terminal, lands["1"].field_terminal) == ("X1-1", "X2-1")
    assert (lands["2"].panel_terminal, lands["2"].field_terminal) == ("X1-2", "X2-2")
    assert (lands["3"].panel_terminal, lands["3"].field_terminal) == (custom_note, custom_note)
    assert cable.route == "CONDUIT-1"
    assert cable.cable_type == "3C #16 TC-ER"

    session.convert_standard("NEMA", out=tmp_path / "inter_nema_back.pcad.yaml")
    _assert_cables_resolve_against_project(session)
    assert _cable_snapshot(session) == orig


def test_stepwise_plan_next_rerun_revert_and_apply_keep_cables_consistent(tmp_path: Path) -> None:
    """Chunked conversion (plan/next/rerun/revert/apply) keeps cable records aligned at every step."""

    session = build_plc_hoa_analog_sample()
    orig = _cable_snapshot(session)

    planned = conversion_plan(
        session,
        "IEC",
        out=tmp_path / "step_plc_iec.pcad.yaml",
        workspace=tmp_path / "step_plc.convert.json",
    )
    ws = planned["workspace"]
    assert _cable_snapshot(session) == orig

    # Step 1: tags chunk renames devices/strips on both schematic and cables.
    step1 = next_chunk(session, ws)
    assert step1["chunk"]["id"] == "tags"
    w101 = next(c for c in session.project.cables if c.tag == "W101")
    w102 = next(c for c in session.project.cables if c.tag == "W102")
    assert w101.from_device == "U1" and w101.to_device == "M1"
    assert w101.assignments[0].field_terminal == "M1.T1"
    assert w102.from_strip == "X1" and w102.from_terminals == ["X1-1", "X1-2", "X1-G"]

    # Step 2: main:symbols remaps motor pins T1/T2/T3 -> U1/V1/W1 on cables too.
    step2 = next_chunk(session, ws)
    assert step2["chunk"]["id"] == "main:symbols"
    w101 = next(c for c in session.project.cables if c.tag == "W101")
    assert w101.assignments[0].field_terminal == "M1.U1"
    assert w101.assignments[1].field_terminal == "M1.V1"
    assert w101.assignments[2].field_terminal == "M1.W1"

    # Rerun main:symbols replays from source_project via _rebuild without corrupting cables.
    rerun_chunk(session, "main:symbols", ws)
    w101 = next(c for c in session.project.cables if c.tag == "W101")
    assert w101.to_device == "M1"
    assert [a.field_terminal for a in w101.assignments[:3]] == ["M1.U1", "M1.V1", "M1.W1"]

    # Revert main:symbols rebuilds with only tags applied -> pins revert cleanly to T1/T2/T3.
    revert_chunk(session, "main:symbols", ws)
    w101 = next(c for c in session.project.cables if c.tag == "W101")
    assert w101.to_device == "M1"
    assert [a.field_terminal for a in w101.assignments[:3]] == ["M1.T1", "M1.T2", "M1.T3"]

    # Re-run main:symbols and apply all remaining chunks to completion.
    rerun_chunk(session, "main:symbols", ws)
    apply_conversion(session, ws)
    _assert_cables_resolve_against_project(session)
    w101 = next(c for c in session.project.cables if c.tag == "W101")
    w102 = next(c for c in session.project.cables if c.tag == "W102")
    assert w101.from_device == "U1" and w101.to_device == "M1"
    assert [a.field_terminal for a in w101.assignments[:3]] == ["M1.U1", "M1.V1", "M1.W1"]
    assert w102.from_strip == "X1"


def test_vfd_plc_conveyor_door_estop_cutout_nema_and_roundtrip(tmp_path: Path) -> None:
    """02_vfd_plc_conveyor_panel keeps 22.3 mm E-stop cutout on IEC->NEMA and round-trip back to IEC."""

    session = Session.open(EX_02)
    s0 = session.sheet("door").component("S0")
    assert s0.library_id == "iec.operators.estop_2nc"
    assert not [f for f in run_checks(session.project, session.catalog) if f.check == "cutout_unknown"]

    # Capture original IEC door-layout hole center & diameter for S0.
    iec_door_dxf = session.export_dxf(tmp_path / "02_iec_door.dxf", sheet_id="door")
    iec_doc = ezdxf.readfile(str(iec_door_dxf))
    iec_circles = [
        e for e in iec_doc.modelspace().query("CIRCLE") if e.dxf.layer == "CUTOUTS"
    ]
    s0_circle = min(iec_circles, key=lambda c: float(c.dxf.center.x))
    s0_center = (float(s0_circle.dxf.center.x), float(s0_circle.dxf.center.y))
    assert float(s0_circle.dxf.radius) * 2.0 == pytest.approx(22.3, abs=0.02)

    # Convert to NEMA.
    session.convert_standard("NEMA", out=tmp_path / "02_nema.pcad.yaml")
    es1 = session.sheet("door").component("ES1")
    assert es1.library_id == "nema.operators.estop_2nc"

    unknown_nema = [
        f for f in run_checks(session.project, session.catalog) if f.check == "cutout_unknown"
    ]
    assert unknown_nema == [], f"unexpected cutout_unknown findings: {unknown_nema}"

    # Dedicated cutout DXF has ES1 22.3 +0.4/0 cutout geometry & text, never ES1 CUTOUT UNKNOWN.
    cutout_dxf_path = session.cutouts_export_dxf(
        tmp_path / "02_nema_cutout.dxf", {"surfaces": ["door"]}
    )["paths"][0]
    cut_doc = ezdxf.readfile(str(cutout_dxf_path))
    cut_texts = [e.dxf.text for e in cut_doc.modelspace().query("TEXT")]
    assert not any("CUTOUT UNKNOWN" in t for t in cut_texts), f"found unknown cutout text: {cut_texts}"
    assert "ES1" in cut_texts
    assert any("22.3 +0.4/0" in t for t in cut_texts), f"missing 22.3 +0.4/0 cutout text in {cut_texts}"
    cut_arcs = [e for e in cut_doc.modelspace().query("ARC") if e.dxf.layer == "CUT"]
    es1_arc = min(
        cut_arcs,
        key=lambda a: abs(float(a.dxf.center.x) - s0_center[0]) + abs(float(a.dxf.center.y) - s0_center[1]),
    )
    assert abs(float(es1_arc.dxf.center.x) - s0_center[0]) < 0.2
    assert abs(float(es1_arc.dxf.center.y) - s0_center[1]) < 0.2
    assert float(es1_arc.dxf.radius) * 2.0 == pytest.approx(22.3, abs=0.02)

    # Door-layout DXF retains the 22.3 mm hole at ES1 (does not shrink to 22.0 mm).
    nema_door_dxf = session.export_dxf(tmp_path / "02_nema_door.dxf", sheet_id="door")
    nema_doc = ezdxf.readfile(str(nema_door_dxf))
    nema_circles = [
        e for e in nema_doc.modelspace().query("CIRCLE") if e.dxf.layer == "CUTOUTS"
    ]
    es1_circle = min(
        nema_circles,
        key=lambda c: abs(float(c.dxf.center.x) - s0_center[0]) + abs(float(c.dxf.center.y) - s0_center[1]),
    )
    assert abs(float(es1_circle.dxf.center.x) - s0_center[0]) < 0.2
    assert abs(float(es1_circle.dxf.center.y) - s0_center[1]) < 0.2
    assert float(es1_circle.dxf.radius) * 2.0 == pytest.approx(22.3, abs=0.02)

    # Round-trip back to IEC preserves S0 and its 22.3 mm cutout with zero warnings.
    session.convert_standard("IEC", out=tmp_path / "02_iec_back.pcad.yaml")
    s0_back = session.sheet("door").component("S0")
    assert s0_back.library_id == "iec.operators.estop_2nc"
    assert not [f for f in run_checks(session.project, session.catalog) if f.check == "cutout_unknown"]
    back_cut_path = session.cutouts_export_dxf(
        tmp_path / "02_iec_back_cutout.dxf", {"surfaces": ["door"]}
    )["paths"][0]
    back_cut_texts = [e.dxf.text for e in ezdxf.readfile(str(back_cut_path)).modelspace().query("TEXT")]
    assert not any("CUTOUT UNKNOWN" in t for t in back_cut_texts)
    assert any("22.3 +0.4/0" in t for t in back_cut_texts)
    back_door_dxf = session.export_dxf(tmp_path / "02_iec_back_door.dxf", sheet_id="door")
    back_circles = [
        e for e in ezdxf.readfile(str(back_door_dxf)).modelspace().query("CIRCLE") if e.dxf.layer == "CUTOUTS"
    ]
    s0_back_circle = min(
        back_circles,
        key=lambda c: abs(float(c.dxf.center.x) - s0_center[0]) + abs(float(c.dxf.center.y) - s0_center[1]),
    )
    assert float(s0_back_circle.dxf.radius) * 2.0 == pytest.approx(22.3, abs=0.02)


def test_cutout_library_symbol_map_completeness_guardrail() -> None:
    """Every IEC<->NEMA symbol pair with a cutout record on one side has the matching record on the other."""

    cut_lib = load_cutout_library()
    missing_pairs: list[tuple[str, str, str]] = []
    mismatched_pairs: list[tuple[str, str, str]] = []

    for row in ENTRIES:
        iec_id = str(row["iec"])
        nema_id = str(row["nema"])
        assert counterpart(iec_id, "NEMA/ANSI") == nema_id
        assert counterpart(nema_id, "IEC") == iec_id
        iec_cut = cut_lib.by_library_id.get(iec_id)
        nema_cut = cut_lib.by_library_id.get(nema_id)
        if iec_cut is not None and nema_cut is None:
            missing_pairs.append((str(row["id"]), iec_id, nema_id))
        elif nema_cut is not None and iec_cut is None:
            missing_pairs.append((str(row["id"]), nema_id, iec_id))
        elif iec_cut is not None and nema_cut is not None:
            if iec_cut.to_dict() != nema_cut.to_dict():
                mismatched_pairs.append((str(row["id"]), iec_id, nema_id))

    assert missing_pairs == [], f"counterparts missing from cutouts.yaml: {missing_pairs}"
    assert mismatched_pairs == [], f"counterparts with differing cutouts: {mismatched_pairs}"

    for lid in (
        "iec.operators.estop_2nc",
        "nema.operators.estop_2nc",
        "iec.operators.estop_2nc_v",
        "nema.operators.estop_2nc_v",
        "iec.operators.estop_2nc_right",
        "nema.operators.estop_2nc_right",
    ):
        cut = cut_lib.by_library_id.get(lid)
        assert cut is not None, f"{lid} missing from cutouts.yaml"
        assert cut.unknown is False
        assert cut.shape == "d"
        assert cut.diameter_mm == pytest.approx(22.3)
        assert cut.diameter_plus_mm == pytest.approx(0.4)
        assert cut.diameter_minus_mm == pytest.approx(0.0)
