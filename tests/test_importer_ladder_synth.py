from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from panelcad.api.session import Session
from panelcad.convert import (
    ImportDeviceEntry,
    ImportFromToRow,
    ImportFromToSchedule,
    apply_import_from_to_edits,
    check_converted_sheet_layout,
    extract_import_from_to,
    synthesize_imported_ladder,
    verify_imported_from_to,
)
from panelcad.importer import (
    ImportJob,
    Workspace,
    build_session,
)


def _make_degraded_scan_workspace(tmp_path: Path) -> Workspace:
    """Create a synthetic degraded scan workspace where raw coordinate snapping drops wires."""
    ws = Workspace(tmp_path / "degraded-scan.import")
    # Devices placed at jittered scan coordinates where raw pin snapping fails (0 raw wires),
    # plus a 3-phase breaker + contactor + motor on the same page.
    devices = [
        {
            "id": "dev-cb1",
            "tag": "CB1",
            "kind": "breaker_3p",
            "symbol_id": "breaker_3p",
            "page_id": "page-001",
            "tile_id": "tile-1",
            "bbox": {"x": 220, "y": 180, "w": 90, "h": 70},
            "confidence": 0.91,
        },
        {
            "id": "dev-m1-main",
            "tag": "M1_MAIN",
            "kind": "contactor_3p",
            "symbol_id": "contactor_3p",
            "page_id": "page-001",
            "tile_id": "tile-1",
            "bbox": {"x": 225, "y": 420, "w": 90, "h": 70},
            "confidence": 0.89,
        },
        {
            "id": "dev-mtr1",
            "tag": "MTR1",
            "kind": "motor_3ph",
            "symbol_id": "motor_3ph",
            "page_id": "page-001",
            "tile_id": "tile-1",
            "bbox": {"x": 228, "y": 720, "w": 95, "h": 95},
            "confidence": 0.93,
        },
        {
            "id": "dev-stop",
            "tag": "PB_STOP",
            "kind": "pushbutton_nc",
            "symbol_id": "pushbutton_nc",
            "page_id": "page-001",
            "tile_id": "tile-2",
            "bbox": {"x": 713, "y": 317, "w": 72, "h": 44},
            "confidence": 0.84,
        },
        {
            "id": "dev-start",
            "tag": "PB_START",
            "kind": "pushbutton_no",
            "symbol_id": "pushbutton_no",
            "page_id": "page-001",
            "tile_id": "tile-2",
            "bbox": {"x": 1041, "y": 323, "w": 74, "h": 44},
            "confidence": 0.76,
        },
        {
            "id": "dev-coil",
            "tag": "M1",
            "kind": "coil",
            "symbol_id": "coil",
            "page_id": "page-001",
            "tile_id": "tile-2",
            "bbox": {"x": 1589, "y": 319, "w": 68, "h": 52},
            "confidence": 0.92,
        },
    ]
    # Broken/unattached wire fragments with huge endpoint gaps so raw build_session snaps 0 wires
    wires = [
        {
            "id": "wire-frag-1",
            "page_id": "page-001",
            "tile_id": "tile-2",
            "points": [[400.0, 120.0], [410.0, 120.0]],
            "label": "101",
            "confidence": 0.55,
        }
    ]
    ws.write_json(
        {
            "pages": [
                {
                    "page_id": "page-001",
                    "index": 0,
                    "width": 2200,
                    "height": 1700,
                    "dpi": 200,
                    "kind": "schematic",
                    "title": "DEGRADED SCAN MOTOR STARTER",
                    "devices": devices,
                    "wires": wires,
                }
            ],
            "devices": devices,
            "wires": wires,
            "texts": [],
            "terminals": [],
            "xrefs": [],
            "notes": [],
        },
        "facts.json",
    )
    return ws


def test_a_terminal_strip_label_does_not_replace_printed_l1_l2() -> None:
    facts = {
        "title_block": {"standard": "NEMA/ANSI"},
        "devices": [
            {"tag": "L1"},
            {"tag": "L2"},
            {"tag": "X1"},
            {"tag": "X1-1", "library_id": "nema.terminals.feed_through", "symbol": "terminal"},
            {"tag": "X1-2", "library_id": "nema.terminals.feed_through", "symbol": "terminal"},
            {"tag": "PB1", "library_id": "nema.operators.pb_no", "symbol": "pb_no"},
            {"tag": "CR1", "library_id": "nema.contactors.coil", "symbol": "coil"},
        ],
        "wires": [
            {"from": "L1", "to": "PB1.3", "number": "101"},
            {"from": "PB1.4", "to": "CR1.A1", "number": "102"},
            {"from": "CR1.A2", "to": "L2", "number": "103"},
        ],
    }
    schedule = extract_import_from_to(facts)
    assert schedule.rail_hot == "L1"
    assert schedule.rail_return == "L2"


def test_degraded_scan_from_to_extraction_and_ladder_synthesis(tmp_path: Path) -> None:
    ws = _make_degraded_scan_workspace(tmp_path)

    # Preserve mode has 0 snapped wires because scan coordinates are jittered/fragmented
    preserved, _rep_prev = build_session(ws, layout_mode="preserve")
    raw_wire_count = sum(len(sh.wires) for sh in preserved.project.sheets)
    assert raw_wire_count == 0

    # Universal From-To extraction infers both 3-phase power connections and control rung connections
    schedule = extract_import_from_to(ws)
    assert isinstance(schedule, ImportFromToSchedule)
    assert len(schedule.devices) == 6
    assert len(schedule.from_to_rows) >= 6

    # Low-confidence inferred rows are flagged for review
    assert any(r.needs_review for r in schedule.from_to_rows)

    # Synthesize clean NEMA ladder via build_session(..., layout_mode="ladder")
    synth, rep_synth = build_session(ws, layout_mode="ladder")
    synth_wire_count = sum(len(sh.wires) for sh in synth.project.sheets)
    assert synth_wire_count >= len(schedule.from_to_rows)
    assert len(rep_synth["wires"]) == synth_wire_count

    # Zero validate() errors, zero design_checks() errors, zero layout audit flags
    assert synth.validate() == []
    dc_errors = [d for d in synth.design_checks() if (d.get("severity") if isinstance(d, dict) else getattr(d, "severity", "")) == "error"]
    assert dc_errors == []

    for sh in synth.project.sheets:
        assert check_converted_sheet_layout(sh) == []

    # Verify netlist round-trip against schedule
    ver = verify_imported_from_to(synth, schedule)
    assert ver["matched"] is True
    assert ver["missing_count"] == 0
    assert ver["dangling_wire_count"] == 0

    # Power devices should be separated onto a dedicated power sheet without control L1/L2 ladder rails,
    # while control devices sit on a control ladder sheet with L1/L2 rails and coil on the right.
    power_sheets = [
        sh
        for sh in synth.project.sheets
        if any(comp.id in {"CB1", "M1_MAIN", "MTR1"} for comp in sh.components)
    ]
    control_sheets = [
        sh
        for sh in synth.project.sheets
        if any(comp.id in {"PB_STOP", "PB_START", "M1"} for comp in sh.components)
    ]
    assert len(power_sheets) == 1
    assert len(control_sheets) == 1
    assert power_sheets[0].id != control_sheets[0].id

    ctrl_sh = control_sheets[0]
    by_tag = {comp.id: comp for comp in ctrl_sh.components}
    assert by_tag["PB_STOP"].x < by_tag["PB_START"].x < by_tag["M1"].x


def test_apply_import_from_to_edits_persistence_and_round_trip(tmp_path: Path) -> None:
    ws = _make_degraded_scan_workspace(tmp_path)
    schedule = extract_import_from_to(ws)

    # User edits the From-To schedule to add a pilot light LT1 rung.
    edited_rows = [r.to_dict() for r in schedule.from_to_rows]
    edited_rows.append(
        {
            "wire_number": "W90",
            "from": "L1",
            "to": "LT1.X1",
            "sheet_id": "page-001",
            "rung": 2,
            "confidence": 1.0,
            "source": "user_added",
            "needs_review": False,
        }
    )
    edited_rows.append(
        {
            "wire_number": "W91",
            "from": "LT1.X2",
            "to": "L2",
            "sheet_id": "page-001",
            "rung": 2,
            "confidence": 1.0,
            "source": "user_added",
            "needs_review": False,
        }
    )

    updated = apply_import_from_to_edits(ws, from_to_rows=edited_rows)
    assert any(r.to_tag == "LT1" for r in updated.from_to_rows)
    assert any(d.tag == "LT1" for d in updated.devices)

    # Re-reading from workspace preserves the user-edited schedule
    reloaded = extract_import_from_to(ws)
    assert len(reloaded.from_to_rows) == len(updated.from_to_rows)
    assert any(r.wire_number == "W90" and r.to_tag == "LT1" for r in reloaded.from_to_rows)

    # Synthesizing from the edited schedule places LT1 and wires all rows cleanly
    synth = synthesize_imported_ladder(ws, schedule=reloaded)
    assert synth.validate() == []
    assert [d for d in synth.design_checks() if (d.get("severity") if isinstance(d, dict) else getattr(d, "severity", "")) == "error"] == []
    for sh in synth.project.sheets:
        assert check_converted_sheet_layout(sh) == []
    ver = verify_imported_from_to(synth, reloaded)
    assert ver["matched"] is True


@pytest.mark.parametrize("example_name", ["dol_starter", "xref_nema_seal_in", "xref_iec_mirror"])
def test_example_projects_ladder_synth_zero_errors_and_zero_layout_flags(
    example_name: str, tmp_path: Path
) -> None:
    examples_dir = Path(__file__).resolve().parents[1] / "examples"
    src_session = Session.open(examples_dir / f"{example_name}.pcad.yaml")

    sched = extract_import_from_to(src_session)
    assert len(sched.from_to_rows) > 0

    synth = synthesize_imported_ladder(src_session, schedule=sched)
    assert synth.validate() == []
    dc_errors = [d for d in synth.design_checks() if (d.get("severity") if isinstance(d, dict) else getattr(d, "severity", "")) == "error"]
    assert dc_errors == []

    for sh in synth.project.sheets:
        assert check_converted_sheet_layout(sh) == []

    ver = verify_imported_from_to(synth, sched)
    assert ver["matched"] is True
    assert ver["missing_count"] == 0


def test_a_landed_contact_is_not_given_a_second_wire_to_the_coil() -> None:
    """CR1-13 already leaves to the off-page. It is not also tied to the coil."""

    src = Session.open(Path(__file__).resolve().parents[1] / "examples" / "xref_nema_seal_in.pcad.yaml")
    sched = extract_import_from_to(src)
    synth = synthesize_imported_ladder(src, schedule=sched)
    saved = synth.project.properties["print_import"]["from_to_schedule"]
    invented = [
        row
        for row in saved["from_to_rows"]
        if row.get("source") == "rung_inferred"
        and {row.get("from_tag"), row.get("to_tag")} == {"CR1", "CR1-13"}
    ]
    assert invented == []
    cr = next(comp for comp in synth.project.sheet("control").components if comp.id == "CR1")
    assert cr.library_id == "nema.relays.cr"
    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.core.ladder import rail_xs
    from panelcad.render.sheet import pin_world

    sheet = synth.project.sheet("control")
    assert elementary_layout_issues(synth, sheet) == []
    device = synth.catalog.get(cr.library_id)
    pin = next(item for item in device.pins if str(item.side) == "right")
    _left, right = rail_xs(sheet)
    assert right - pin_world(cr, pin)[0] <= 36.0


def test_import_review_panel_from_to_and_rebuild_clean_ladder(tmp_path: Path) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from panelcad.gui.import_review import ImportReviewPanel
    from panelcad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    ws = _make_degraded_scan_workspace(tmp_path)
    job = ImportJob.open(ws)

    panel = ImportReviewPanel()
    sched = job.from_to_schedule()
    panel.set_from_to_schedule(sched)

    initial_rows = panel.from_to_rows()
    assert len(initial_rows) == len(sched.from_to_rows)
    assert panel.layout_mode() == "ladder"

    # Switch to the From-To Wire Schedule tab and add a new pilot light rung via GUI controls
    panel.tabs.setCurrentWidget(panel.from_to_tab)
    r1 = panel.add_from_to_row(
        wire_number="W200",
        from_ep="L1",
        to_ep="LT_RUN.X1",
        sheet_rung="page-001:2",
        confidence=1.0,
    )
    r2 = panel.add_from_to_row(
        wire_number="W201",
        from_ep="LT_RUN.X2",
        to_ep="L2",
        sheet_rung="page-001:2",
        confidence=1.0,
    )
    assert r2 == r1 + 1
    assert len(panel.from_to_rows()) == len(initial_rows) + 2

    # Edit a cell in the From-To table and confirm confidence updates to 1.00 (user_edit)
    item = panel.from_to_table.item(0, 0)
    assert item is not None
    item.setText("W100_EDITED")
    updated_rows = panel.from_to_rows()
    assert updated_rows[0]["wire_number"] == "W100_EDITED"
    assert updated_rows[0]["confidence"] == 1.0
    assert updated_rows[0]["source"] == "user_edit"

    # Wire up MainWindow with this ImportJob and click Rebuild Clean Ladder via QTest
    win = MainWindow()
    win._import_job = job
    win._show_import_review(job)
    win.import_review.add_from_to_row(
        wire_number="W300",
        from_ep="L1",
        to_ep="LT_OK.X1",
        sheet_rung="page-001:2",
        confidence=1.0,
    )
    win.import_review.add_from_to_row(
        wire_number="W301",
        from_ep="LT_OK.X2",
        to_ep="L2",
        sheet_rung="page-001:2",
        confidence=1.0,
    )

    rebuild_signals: list[str] = []
    win.import_review.rebuild_clean_ladder_requested.connect(rebuild_signals.append)

    QTest.mouseClick(win.import_review.rebuild_clean_ladder_button, Qt.MouseButton.LeftButton)
    assert rebuild_signals == ["ladder"]
    assert win.import_review.layout_mode() == "ladder"

    # MainWindow session should now be rebuilt in clean ladder mode with LT_OK placed and wired
    assert win.session.validate() == []
    assert [d for d in win.session.design_checks() if (d.get("severity") if isinstance(d, dict) else getattr(d, "severity", "")) == "error"] == []
    all_tags = {comp.id for sh in win.session.project.sheets for comp in sh.components}
    assert "LT_OK" in all_tags
    for sh in win.session.project.sheets:
        assert check_converted_sheet_layout(sh) == []
    win.close()


def test_no_inferred_rail_return_for_ocr_wired_aux_contact() -> None:
    """M1-13 with OCR on both pins must not get an invented M1-13.4→L2 return."""

    from panelcad.importer.ladder_synth import _infer_sheet_control_rungs

    m113 = ImportDeviceEntry(
        tag="M1-13",
        library_id="nema.contactors.aux_no",
        pins=["3", "4"],
        sheet_id="elementary",
        x=120.0,
        y=117.0,
        role="control_contact",
        confidence=0.85,
    )
    existing = [
        ImportFromToRow(
            wire_number="106",
            from_tag="PB2",
            from_pin="2",
            to_tag="M1-13",
            to_pin="3",
            sheet_id="elementary",
            source="ocr",
            confidence=0.9,
        ),
        ImportFromToRow(
            wire_number="107",
            from_tag="PB1",
            from_pin="4",
            to_tag="M1-13",
            to_pin="4",
            sheet_id="elementary",
            source="ocr",
            confidence=0.9,
        ),
    ]
    inferred, _meta = _infer_sheet_control_rungs(
        sid="elementary",
        ctrl_devs=[m113],
        existing_rows=existing,
        wire_labels=[{"number": "104", "x": 200.0, "y": 120.0, "confidence": 0.5}],
        rail_hot="L1",
        rail_ret="L2",
        rung_band_mm=12.0,
        confidence_threshold=0.75,
    )
    bad = [
        row
        for row in inferred
        if row.source == "rung_inferred"
        and {row.from_tag, row.to_tag} & {"M1-13"}
        and ({row.from_tag, row.to_tag} & {"L1", "L2"})
    ]
    assert bad == [], [r.to_dict() for r in bad]


def test_seal_in_parallel_lands_on_parent_load_pin_not_coil() -> None:
    """Seal-in M1-13.4 must land on PB1.4 (107), not invent M1.A1 as the tip."""

    from panelcad.importer.ladder_synth import _infer_sheet_control_rungs

    pb2 = ImportDeviceEntry(
        tag="PB2",
        library_id="nema.operators.pb_nc",
        pins=["1", "2"],
        sheet_id="elementary",
        x=40.0,
        y=100.0,
        role="control_contact",
        confidence=0.9,
    )
    pb1 = ImportDeviceEntry(
        tag="PB1",
        library_id="nema.operators.pb_no",
        pins=["3", "4"],
        sheet_id="elementary",
        x=80.0,
        y=100.0,
        role="control_contact",
        confidence=0.9,
    )
    coil = ImportDeviceEntry(
        tag="M1",
        library_id="nema.contactors.coil",
        pins=["A1", "A2"],
        sheet_id="elementary",
        x=140.0,
        y=100.0,
        role="control_output",
        confidence=0.9,
    )
    seal = ImportDeviceEntry(
        tag="M1-13",
        library_id="nema.contactors.aux_no",
        pins=["3", "4"],
        sheet_id="elementary",
        x=80.0,
        y=118.0,
        role="control_contact",
        confidence=0.85,
    )
    existing = [
        ImportFromToRow(
            wire_number="106",
            from_tag="PB2",
            from_pin="2",
            to_tag="PB1",
            to_pin="3",
            sheet_id="elementary",
            source="ocr",
            confidence=0.9,
        ),
        ImportFromToRow(
            wire_number="106",
            from_tag="PB2",
            from_pin="2",
            to_tag="M1-13",
            to_pin="3",
            sheet_id="elementary",
            source="ocr",
            confidence=0.9,
        ),
        ImportFromToRow(
            wire_number="107",
            from_tag="PB1",
            from_pin="4",
            to_tag="M1",
            to_pin="A1",
            sheet_id="elementary",
            source="ocr",
            confidence=0.9,
        ),
    ]
    inferred, meta = _infer_sheet_control_rungs(
        sid="elementary",
        ctrl_devs=[pb2, pb1, coil, seal],
        existing_rows=existing,
        wire_labels=[{"number": "107", "x": 100.0, "y": 110.0, "confidence": 0.8}],
        rail_hot="L1",
        rail_ret="L2",
        rung_band_mm=12.0,
        confidence_threshold=0.75,
    )
    del meta
    seal_rows = [
        row
        for row in inferred
        if row.source == "rung_inferred" and {row.from_tag, row.to_tag} == {"M1-13", "PB1"}
    ]
    assert seal_rows, [r.to_dict() for r in inferred if "M1-13" in {r.from_tag, r.to_tag}]
    assert all(
        {row.from_pin, row.to_pin} == {"4"} or "4" in {row.from_pin, row.to_pin}
        for row in seal_rows
    ), [r.to_dict() for r in seal_rows]
    bad_coil = [
        row
        for row in inferred
        if row.source == "rung_inferred"
        and {row.from_tag, row.to_tag} == {"M1-13", "M1"}
    ]
    assert bad_coil == [], [r.to_dict() for r in bad_coil]


def test_second_coil_same_tag_is_dropped_not_m1_2() -> None:
    """A second M1 coil must not uniquify to M1_2 and get invented rails."""

    from panelcad.importer.ladder_synth import extract_import_from_to

    facts = {
        "standard": "NEMA",
        "devices": [
            {
                "tag": "M1",
                "library_id": "nema.contactors.coil",
                "type": "coil",
                "symbol": "coil",
                "x": 200.0,
                "y": 80.0,
                "page_id": "page-001",
                "confidence": 0.9,
                "pins": ["A1", "A2"],
            },
            {
                "tag": "M1",
                "library_id": "nema.contactors.coil",
                "type": "coil",
                "symbol": "coil",
                "x": 150.0,
                "y": 91.0,
                "page_id": "page-001",
                "confidence": 0.85,
                "pins": ["A1", "A2"],
            },
            {
                "tag": "ES1",
                "library_id": "nema.operators.estop",
                "type": "estop",
                "symbol": "estop",
                "x": 40.0,
                "y": 80.0,
                "page_id": "page-001",
                "confidence": 0.85,
                "pins": ["1", "2"],
            },
        ],
        "wires": [
            {
                "number": "102",
                "from_tag": "ES1",
                "from_pin": "1",
                "to_tag": "L1",
                "to_pin": "",
                "page_id": "page-001",
                "confidence": 0.9,
                "source": "ocr",
            },
            {
                "number": "105",
                "from_tag": "ES1",
                "from_pin": "2",
                "to_tag": "M1",
                "to_pin": "A1",
                "page_id": "page-001",
                "confidence": 0.9,
                "source": "ocr",
            },
        ],
    }
    sched = extract_import_from_to(facts)
    tags = {d.tag for d in sched.devices}
    assert "M1_2" not in tags
    assert "M1" in tags
    invented_ghost = [
        row
        for row in sched.from_to_rows
        if row.source == "rung_inferred" and "M1_2" in {row.from_tag, row.to_tag}
    ]
    assert invented_ghost == []


def _assert_zero_symbol_overlaps(session: Session) -> None:
    from panelcad.core.layout import rects_overlap

    cat = session.catalog
    for sh in session.project.sheets:
        boxes: list[tuple[str, float, float, float, float]] = []
        for comp in sh.components:
            dev = cat.get(comp.library_id)
            boxes.append((comp.id, float(comp.x), float(comp.y), float(dev.schematic_width), float(dev.schematic_height)))
        for i in range(len(boxes)):
            a_id, ax, ay, aw, ah = boxes[i]
            for j in range(i + 1, len(boxes)):
                b_id, bx, by, bw, bh = boxes[j]
                assert not rects_overlap(ax, ay, aw, ah, bx, by, bw, bh), (
                    f"{sh.id}: {a_id} ({ax},{ay},{aw},{ah}) overlaps {b_id} ({bx},{by},{bw},{bh})"
                )


def test_control_sheet_transformer_contacts_and_next_rung_have_zero_overlaps() -> None:
    """T1 must never overlap FU1/FU2/FU3/M1-33 on its rung or ES1 on the rung below."""

    from panelcad.core.models import Project
    from panelcad.importer.ladder_synth import _build_clean_control_ladder_sheets
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    project = Project(name="Transformer Layout")
    ctrl_devs = [
        ImportDeviceEntry(tag="FU1", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=40, y=30, role="control_contact"),
        ImportDeviceEntry(tag="FU2", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=80, y=30, role="control_contact"),
        ImportDeviceEntry(tag="FU3", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=160, y=30, role="control_contact"),
        ImportDeviceEntry(tag="M1-33", library_id="nema.contactors.aux_no", pins=["3", "4"], x=200, y=30, role="control_contact"),
        ImportDeviceEntry(tag="T1", library_id="nema.power.control_transformer", pins=["H1", "H2", "H3", "H4", "X1", "X2"], x=120, y=30, role="control_output"),
        ImportDeviceEntry(tag="ES1", library_id="nema.operators.estop", pins=["1", "2"], x=50, y=100, role="control_contact"),
        ImportDeviceEntry(tag="M1", library_id="nema.contactors.coil", pins=["A1", "A2"], x=300, y=100, role="control_output"),
    ]
    ctrl_rows = [
        ImportFromToRow(wire_number="103", from_tag="FU1", from_pin="2", to_tag="T1", to_pin="H1", rung=1),
        ImportFromToRow(wire_number="101", from_tag="FU2", from_pin="2", to_tag="T1", to_pin="H4", rung=1),
        ImportFromToRow(wire_number="100", from_tag="T1", from_pin="X1", to_tag="FU3", to_pin="1", rung=1),
        ImportFromToRow(wire_number="102", from_tag="FU3", from_pin="2", to_tag="M1-33", to_pin="3", rung=1),
        ImportFromToRow(wire_number="105", from_tag="ES1", from_pin="2", to_tag="M1", to_pin="A1", rung=2),
    ]
    _build_clean_control_ladder_sheets(
        project=project,
        base_sheet_id="page-001",
        base_sheet_name="Control",
        ctrl_devs=ctrl_devs,
        ctrl_rows=ctrl_rows,
        std="NEMA/ANSI",
        rail_hot="L1",
        rail_ret="L2",
        catalog=cat,
    )
    session = Session(project=project, catalog=cat)
    _assert_zero_symbol_overlaps(session)
    sh = project.sheets[0]
    t1 = sh.component("T1")
    es1 = sh.component("ES1")
    t1_w = float(cat.get("nema.power.control_transformer").schematic_width)
    t1_h = float(cat.get("nema.power.control_transformer").schematic_height)
    assert float(es1.y) > float(t1.y) + t1_h
    # Primary fuses FU1/FU2 stay left of T1; secondary fuse FU3 (wired to X1) sits right of T1.
    assert float(sh.component("FU1").x) < float(t1.x)
    assert float(sh.component("FU2").x) < float(t1.x)
    assert float(sh.component("FU3").x) >= float(t1.x) + t1_w + 10.0


def test_control_sheet_terminals_never_stack_and_left_xfmr_does_not_pollute_right_col() -> None:
    """Multi-terminal bottom rungs must paginate or keep pitch (never clamp-stack), and T1 must not push X1 down."""

    from panelcad.core.models import Project
    from panelcad.importer.ladder_synth import _build_clean_control_ladder_sheets
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()

    # Case 1: 4 normal rungs + bottom rung with 4 terminals (X1-1..X1-4) -> zero stacking, zero overlaps.
    project = Project(name="Multi Terminals")
    ctrl_devs: list[ImportDeviceEntry] = []
    ctrl_rows: list[ImportFromToRow] = []
    for r in range(1, 5):
        pb = f"PB{r}"
        cr = f"CR{r}"
        ctrl_devs.append(ImportDeviceEntry(tag=pb, library_id="nema.operators.pb_no", pins=["3", "4"], x=80, y=r * 35.0, role="control_contact"))
        ctrl_devs.append(ImportDeviceEntry(tag=cr, library_id="nema.relays.cr", pins=["A1", "A2"], x=300, y=r * 35.0, role="control_output"))
        ctrl_rows.append(ImportFromToRow(wire_number=f"{100 + r}", from_tag=pb, from_pin="4", to_tag=cr, to_pin="A1", rung=r))
    for idx in range(1, 5):
        ctrl_devs.append(
            ImportDeviceEntry(
                tag=f"X1-{idx}",
                library_id="nema.terminals.feed_through",
                pins=["A", "B"],
                x=320,
                y=190.0 + idx * 14.0,
                role="control_terminal",
            )
        )
    _build_clean_control_ladder_sheets(
        project=project,
        base_sheet_id="page-001",
        base_sheet_name="Control",
        ctrl_devs=ctrl_devs,
        ctrl_rows=ctrl_rows,
        std="NEMA/ANSI",
        rail_hot="L1",
        rail_ret="L2",
        catalog=cat,
    )
    session = Session(project=project, catalog=cat)
    _assert_zero_symbol_overlaps(session)
    term_coords = [
        (sh.id, round(float(c.x), 2), round(float(c.y), 2))
        for sh in project.sheets
        for c in sh.components
        if c.id.startswith("X1-")
    ]
    assert len(term_coords) == 4
    assert len(set(term_coords)) == 4, f"Stacked terminal coordinates: {term_coords}"
    # Every stacked pair in the same column must keep >= 6.0 mm clear gap (elementary cramped gate).
    term_h = float(cat.get("nema.terminals.feed_through").schematic_height)
    for sh in project.sheets:
        terms = sorted((c for c in sh.components if c.id.startswith("X1-")), key=lambda c: (round(c.x, 1), c.y))
        for a, b in zip(terms, terms[1:]):
            if abs(float(a.x) - float(b.x)) < 1.0:
                assert float(b.y) - (float(a.y) + term_h) >= 6.0 - 1e-6, (a.id, b.id, a.y, b.y)

    # Case 2: Left-column T1 (52 mm tall) must not pollute right-column output_bottom_y for X1-1.
    proj2 = Project(name="No Cross-Column Pollution")
    devs2 = [
        ImportDeviceEntry(tag="T1", library_id="nema.power.control_transformer", pins=["H1", "H2", "H3", "H4", "X1", "X2"], x=90, y=30, role="control_output"),
        ImportDeviceEntry(tag="CR1", library_id="nema.relays.cr", pins=["A1", "A2"], x=300, y=30, role="control_output"),
        ImportDeviceEntry(tag="X1-1", library_id="nema.terminals.feed_through", pins=["A", "B"], x=340, y=30, role="control_terminal"),
    ]
    rows2 = [
        ImportFromToRow(wire_number="102", from_tag="T1", from_pin="X1", to_tag="CR1", to_pin="A1", rung=1),
        ImportFromToRow(wire_number="104", from_tag="CR1", from_pin="A2", to_tag="X1-1", to_pin="A", rung=1),
    ]
    _build_clean_control_ladder_sheets(
        project=proj2,
        base_sheet_id="page-001",
        base_sheet_name="Control",
        ctrl_devs=devs2,
        ctrl_rows=rows2,
        std="NEMA/ANSI",
        rail_hot="L1",
        rail_ret="L2",
        catalog=cat,
    )
    sess2 = Session(project=proj2, catalog=cat)
    _assert_zero_symbol_overlaps(sess2)
    sh2 = proj2.sheets[0]
    t1_2 = sh2.component("T1")
    cr1_2 = sh2.component("CR1")
    x1_2 = sh2.component("X1-1")
    cr_h = float(cat.get("nema.relays.cr").schematic_height)
    t1_h = float(cat.get("nema.power.control_transformer").schematic_height)
    # X1-1 starts cleanly after CR1 (right column), NOT pushed past T1's 52 mm left-column body.
    assert float(x1_2.y) >= float(cr1_2.y) + cr_h
    assert float(x1_2.y) < float(t1_2.y) + t1_h


_PRINT_SANITY_CODES = {
    "seal_in_wiring",
    "incomplete_rung",
    "rail_to_rail_short",
    "open_ended_device",
}


def test_extra_props_round_trip_and_cleanup_secondary_scan_xy() -> None:
    """Device extra_props survive schedule round-trip and cleanup uses scan_xy."""

    from panelcad.importer.cleanup import apply_ocr_transformer_secondary_rails
    from panelcad.importer.ladder_synth import _make_synth_component
    from panelcad.library.catalog import default_catalog

    facts = {
        "standard": "NEMA/ANSI",
        "devices": [
            {
                "tag": "FU3",
                "library_id": "nema.protection.fuse_10a",
                "role": "secondary_fuse",
                "x": 160.0,
                "y": 30.0,
                "confidence": 0.95,
            },
            {
                "tag": "X1-1",
                "library_id": "nema.terminals.feed_through",
                "wire_top": "201",
                "wire_bottom": "301",
                "ground": True,
                "x": 300.0,
                "y": 140.0,
                "confidence": 0.95,
            },
        ],
        "wires": [],
    }
    sched = extract_import_from_to(facts)
    reloaded = ImportFromToSchedule.from_dict(sched.to_dict())
    by_tag = {d.tag: d for d in reloaded.devices}
    assert by_tag["FU3"].extra_props.get("role") == "secondary_fuse"
    assert by_tag["X1-1"].extra_props.get("wire_top") == "201"
    assert by_tag["X1-1"].extra_props.get("wire_bottom") == "301"
    assert by_tag["X1-1"].extra_props.get("ground") == "yes"

    cat = default_catalog()
    fu3_comp = _make_synth_component(by_tag["FU3"], 200.0, 30.0, cat)
    x1_comp = _make_synth_component(by_tag["X1-1"], 350.0, 140.0, cat)
    assert fu3_comp.properties.get("role") == "secondary_fuse"
    assert x1_comp.properties.get("wire_top") == "201"
    assert x1_comp.properties.get("wire_bottom") == "301"
    assert x1_comp.properties.get("ground") == "yes"

    # apply_ocr_transformer_secondary_rails matches OCR items in scan frame
    # even when T1 was moved by synth, and completes FU3.2 -> L1 when X1 -> FU3.1 exists.
    session = Session.create("Sec rails", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    sh = session.project.sheet("elementary")
    sh.drawing_style = "ladder"
    sh.rail_hot = "L1"
    sh.rail_return = "L2"
    t1 = session.place(
        "nema.power.control_transformer",
        ref="T1",
        x=260.0,
        y=30.0,
        snap=False,
        properties={"print_import_x": "60.0", "print_import_y": "20.0"},
    )
    session.place(
        "nema.protection.fuse_10a",
        ref="FU3",
        x=320.0,
        y=35.0,
        snap=False,
        properties={"role": "secondary_fuse", "print_import_x": "120.0", "print_import_y": "25.0"},
    )
    session.wire("T1.X1", "FU3.1", number="100")
    session.project.properties["print_import"] = {
        "items": [
            {"kind": "wire", "text": "104", "sheet": "elementary", "x": 100.0, "y": 68.0},
            {"kind": "wire", "text": "102", "sheet": "elementary", "x": 132.0, "y": 32.0},
        ]
    }
    assert t1.id == "T1"
    added = apply_ocr_transformer_secondary_rails(session)
    assert added >= 2
    edges = {frozenset({str(w.frm), str(w.to)}): str(w.number) for w in sh.wires}
    assert edges.get(frozenset({"T1.X2", "L2"})) == "104"
    assert edges.get(frozenset({"FU3.2", "L1"})) == "102"


def test_parallel_seal_in_with_jittered_x_stays_parallel_and_clean() -> None:
    """Jittered M1-13.x < PB1.x must stay parallel below PB1 and never bypass series logic."""

    from panelcad.core.checks import run_checks
    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.importer.ladder_synth import (
        _partition_rung_devices,
        _resolve_rung_wire_endpoints_and_points,
    )
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "devices": [
            {"tag": "ES1", "library_id": "nema.operators.estop", "x": 40.0, "y": 80.0},
            {"tag": "PB2", "library_id": "nema.operators.pb_nc", "x": 80.0, "y": 80.0},
            {"tag": "PB1", "library_id": "nema.operators.pb_no", "x": 117.0, "y": 80.0},
            {
                "tag": "M1-13",
                "library_id": "nema.contactors.aux_no",
                "x": 116.2,
                "y": 118.0,
            },
            {"tag": "M1", "library_id": "nema.contactors.coil", "x": 200.0, "y": 80.0},
            {"tag": "OL1", "library_id": "nema.protection.ol_contact", "x": 260.0, "y": 80.0},
        ],
        "wires": [
            {"from": "L1", "to": "ES1.1", "number": "102"},
            {"from": "ES1.2", "to": "PB2.1", "number": "105"},
            {"from": "PB2.2", "to": "PB1.3", "number": "106"},
            {"from": "PB2.2", "to": "M1-13.3", "number": "106"},
            {"from": "M1-13.4", "to": "PB1.4", "number": "107"},
            {"from": "PB1.4", "to": "M1.A1", "number": "107"},
            {"from": "M1.A2", "to": "OL1.95", "number": "108"},
            {"from": "OL1.96", "to": "L2", "number": "104"},
        ],
    }
    sched = extract_import_from_to(facts, catalog=cat)
    ctrl_devs = [d for d in sched.devices if d.sheet_id == "page-001"]
    main_contacts, parallel_map, _all, _xf, _loads, _rol, _terms = _partition_rung_devices(
        ctrl_devs, sched.from_to_rows, "L1", "L2"
    )
    assert [d.tag for d in main_contacts] == ["ES1", "PB2", "PB1"]
    assert "M1-13" in parallel_map and parallel_map["M1-13"].tag == "PB1"

    synth = synthesize_imported_ladder(facts, schedule=sched, catalog=cat)
    sh = synth.project.sheet("page-001")
    pb1 = sh.component("PB1")
    m13 = sh.component("M1-13")
    assert abs(float(m13.x) - float(pb1.x)) <= 8.0
    assert float(m13.y) > float(pb1.y)

    # Verify M1-13.4 -> PB1.4 routing exits right rather than cutting backwards through M1-13.
    seal_row = next(
        r for r in sched.from_to_rows if {r.from_tag, r.to_tag} == {"M1-13", "PB1"}
    )
    _frm, _to, pts = _resolve_rung_wire_endpoints_and_points(
        row=seal_row,
        comp_by_tag={c.id: c for c in sh.components},
        rail_hot="L1",
        rail_ret="L2",
        left_rail_x=38.0,
        right_rail_x=394.0,
        rung_y=float(pb1.y) + 24.0,
        parallel_tags={"M1-13"},
        catalog=cat,
    )
    assert len(pts) == 4
    m13_right = float(m13.x) + float(cat.get(m13.library_id).schematic_width)
    assert pts[1].x > m13_right - 1e-6

    assert elementary_layout_issues(synth, sh) == []
    codes = {f.code for f in run_checks(synth.project, synth.catalog)}
    assert not (codes & _PRINT_SANITY_CODES), codes


def test_cpt_secondary_hookup_ignores_noise_4448_and_never_lands_primary() -> None:
    """CPT T1 + FU1/FU2/FU3 + stray 4448 noise wires X1->FU3->L1 and X2->L2 cleanly."""

    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.importer.electrical_rules import validate_transformer_control_rules
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "devices": [
            {
                "tag": "FU1",
                "library_id": "nema.protection.fuse_10a",
                "x": 58.0,
                "y": 24.0,
                "confidence": 0.9,
            },
            {
                "tag": "FU2",
                "library_id": "nema.protection.fuse_10a",
                "x": 58.0,
                "y": 62.0,
                "confidence": 0.9,
            },
            {
                "tag": "T1",
                "library_id": "nema.power.control_transformer",
                "x": 100.0,
                "y": 20.0,
                "confidence": 0.9,
            },
            {
                "tag": "FU3",
                "library_id": "nema.protection.fuse_10a",
                "role": "secondary_fuse",
                "x": 160.0,
                "y": 28.0,
                "confidence": 0.9,
            },
            {"tag": "OFF1", "library_id": "iec.connection.offpage_ref", "x": 20.0, "y": 24.0},
            {"tag": "OFF2", "library_id": "iec.connection.offpage_ref", "x": 20.0, "y": 62.0},
            {"tag": "PB1", "library_id": "nema.operators.pb_no", "x": 80.0, "y": 110.0},
            {"tag": "M1", "library_id": "nema.contactors.coil", "x": 200.0, "y": 110.0},
        ],
        "wires": [
            {"from": "OFF1.A", "to": "FU1.1", "number": ""},
            {"from": "FU1.2", "to": "T1.H1", "number": "103"},
            {"from": "OFF2.A", "to": "FU2.1", "number": ""},
            {"from": "FU2.2", "to": "T1.H4", "number": "101"},
            {"number": "4448", "x": 135.0, "y": 65.0, "confidence": 0.55},
            {"from": "L1", "to": "PB1.3", "number": "102"},
            {"from": "PB1.4", "to": "M1.A1", "number": "107"},
            {"from": "M1.A2", "to": "L2", "number": "104"},
        ],
    }
    sched = extract_import_from_to(facts, catalog=cat)
    assert not any(str(r.wire_number) == "4448" for r in sched.from_to_rows)

    synth = synthesize_imported_ladder(facts, schedule=sched, catalog=cat)
    sh = synth.project.sheet("page-001")
    assert validate_transformer_control_rules(sh) == []
    assert elementary_layout_issues(synth, sh) == []

    edges = {frozenset({str(w.frm), str(w.to)}): str(w.number) for w in sh.wires}
    assert not any(str(w.number) == "4448" for w in sh.wires)
    assert frozenset({"T1.X1", "FU3.1"}) in edges
    assert edges.get(frozenset({"FU3.2", "L1"})) == "102"
    assert edges.get(frozenset({"T1.X2", "L2"})) == "104"
    # Primary pins and primary fuses never land on L1/L2.
    for w in sh.wires:
        ends = {str(w.frm), str(w.to)}
        assert not (ends & {"L1", "L2"} and ends & {"FU1.1", "FU1.2", "FU2.1", "FU2.2"})
        assert not (ends & {"L1", "L2"} and any(e.startswith("T1.H") for e in ends))


def test_multi_rung_sheet_all_rung_starts_land_on_l1() -> None:
    """ES1, M1-23, and CR1-13 with only output-side OCR wires all land cleanly on L1."""

    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "devices": [
            {"tag": "ES1", "library_id": "nema.operators.estop", "x": 40.0, "y": 40.0},
            {"tag": "M1", "library_id": "nema.contactors.coil", "x": 200.0, "y": 40.0},
            {"tag": "M1-23", "library_id": "nema.contactors.aux_no", "x": 40.0, "y": 90.0},
            {"tag": "CR1", "library_id": "nema.relays.cr", "x": 200.0, "y": 90.0},
            {"tag": "CR1-13", "library_id": "nema.contactors.aux_no", "x": 40.0, "y": 140.0},
            {"tag": "PL1", "library_id": "nema.operators.pilot_light", "x": 200.0, "y": 140.0},
        ],
        "wires": [
            {"number": "102", "x": 28.0, "y": 46.0, "confidence": 0.9},
            {"from": "ES1.2", "to": "M1.A1", "number": "105"},
            {"from": "M1.A2", "to": "L2", "number": "104"},
            {"from": "M1-23.4", "to": "CR1.A1", "number": "109"},
            {"from": "CR1.A2", "to": "L2", "number": "104"},
            {"from": "CR1-13.4", "to": "PL1.X1", "number": "110"},
            {"from": "PL1.X2", "to": "L2", "number": "104"},
        ],
    }
    synth = synthesize_imported_ladder(facts, catalog=cat)
    sh = synth.project.sheet("page-001")
    edges = {frozenset({str(w.frm), str(w.to)}): str(w.number) for w in sh.wires}
    assert edges.get(frozenset({"L1", "ES1.1"})) == "102"
    assert edges.get(frozenset({"L1", "M1-23.3"})) == "102"
    assert edges.get(frozenset({"L1", "CR1-13.3"})) == "102"
    assert elementary_layout_issues(synth, sh) == []


def test_full_demo_shape_synthetic_ladder_passes_print_sanity_checks() -> None:
    """Full CPT + FU1..FU3 + parallel M1-13 + CR1 + PL1 + X1 ladder passes all checks."""

    from panelcad.core.checks import run_checks
    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.importer.electrical_rules import validate_transformer_control_rules
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "devices": [
            {"tag": "FU1", "library_id": "nema.protection.fuse_10a", "x": 58.0, "y": 24.0},
            {"tag": "FU2", "library_id": "nema.protection.fuse_10a", "x": 58.0, "y": 62.0},
            {"tag": "T1", "library_id": "nema.power.control_transformer", "x": 100.0, "y": 20.0},
            {
                "tag": "FU3",
                "library_id": "nema.protection.fuse_10a",
                "role": "secondary_fuse",
                "x": 160.0,
                "y": 28.0,
            },
            {"tag": "OFF1", "library_id": "iec.connection.offpage_ref", "x": 20.0, "y": 24.0},
            {"tag": "OFF2", "library_id": "iec.connection.offpage_ref", "x": 20.0, "y": 62.0},
            {"tag": "ES1", "library_id": "nema.operators.estop", "x": 40.0, "y": 90.0},
            {"tag": "PB2", "library_id": "nema.operators.pb_nc", "x": 80.0, "y": 90.0},
            {"tag": "PB1", "library_id": "nema.operators.pb_no", "x": 117.0, "y": 90.0},
            {"tag": "M1-13", "library_id": "nema.contactors.aux_no", "x": 116.2, "y": 124.0},
            {"tag": "M1", "library_id": "nema.contactors.coil", "x": 200.0, "y": 90.0},
            {"tag": "OL1", "library_id": "nema.protection.ol_contact", "x": 260.0, "y": 90.0},
            {"tag": "M1-23", "library_id": "nema.contactors.aux_no", "x": 40.0, "y": 156.0},
            {"tag": "CR1", "library_id": "nema.relays.cr", "x": 200.0, "y": 156.0},
            {"tag": "CR1-13", "library_id": "nema.contactors.aux_no", "x": 40.0, "y": 190.0},
            {"tag": "PL1", "library_id": "nema.operators.pilot_light", "x": 200.0, "y": 190.0},
            {"tag": "M1-33", "library_id": "nema.contactors.aux_no", "x": 40.0, "y": 224.0},
            {
                "tag": "X1-1",
                "library_id": "nema.terminals.feed_through",
                "wire_top": "201",
                "x": 140.0,
                "y": 224.0,
            },
            {"tag": "CR2", "library_id": "nema.relays.cr", "x": 240.0, "y": 224.0},
        ],
        "wires": [
            {"from": "OFF1.A", "to": "FU1.1", "number": ""},
            {"from": "FU1.2", "to": "T1.H1", "number": "103"},
            {"from": "OFF2.A", "to": "FU2.1", "number": ""},
            {"from": "FU2.2", "to": "T1.H4", "number": "101"},
            {"number": "4448", "x": 135.0, "y": 65.0, "confidence": 0.55},
            {"number": "102", "x": 28.0, "y": 96.0, "confidence": 0.9},
            {"from": "ES1.2", "to": "PB2.1", "number": "105"},
            {"from": "PB2.2", "to": "PB1.3", "number": "106"},
            {"from": "PB2.2", "to": "M1-13.3", "number": "106"},
            {"from": "M1-13.4", "to": "PB1.4", "number": "107"},
            {"from": "PB1.4", "to": "M1.A1", "number": "107"},
            {"from": "M1.A2", "to": "OL1.95", "number": "108"},
            {"from": "OL1.96", "to": "L2", "number": "104"},
            {"from": "M1-23.4", "to": "CR1.A1", "number": "109"},
            {"from": "CR1.A2", "to": "L2", "number": "104"},
            {"from": "CR1-13.4", "to": "PL1.X1", "number": "110"},
            {"from": "PL1.X2", "to": "L2", "number": "104"},
            {"from": "M1-33.4", "to": "X1-1.A", "number": "201"},
            {"from": "X1-1.B", "to": "CR2.A1", "number": "202"},
            {"from": "CR2.A2", "to": "L2", "number": "104"},
        ],
    }
    synth = synthesize_imported_ladder(facts, catalog=cat)
    assert synth.validate() == []
    for sh in synth.project.sheets:
        assert validate_transformer_control_rules(sh) == []
        assert not any(str(w.number) == "4448" for w in sh.wires)
    assert elementary_layout_issues(synth, synth.project.sheet("page-001")) == []
    x1_wires = [
        w
        for sh in synth.project.sheets
        for w in sh.wires
        if "X1-1." in str(w.frm) or "X1-1." in str(w.to)
    ]
    assert len(x1_wires) >= 2
    codes = {f.code for f in run_checks(synth.project, synth.catalog)}
    assert not (codes & _PRINT_SANITY_CODES), codes


@pytest.mark.parametrize("variant", ["clean_300", "dpi_150"])
def test_scan_ladder_clean_300_and_dpi_150_placement_and_hookup(
    variant: str, tmp_path: Path
) -> None:
    """Scan rebuild keeps M1-13 parallel, primary off L1/L2, and no 4448 noise wire."""

    from panelcad.importer.electrical_rules import validate_transformer_control_rules
    from panelcad.ocr.backend import page_engine_ready

    if not page_engine_ready():
        pytest.skip("electrical OCR models not available")
    img = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "scan_ladder"
        / "schematic"
        / f"{variant}.png"
    )
    if not img.is_file():
        pytest.skip(f"missing scan_ladder fixture: {variant}.png")

    job = ImportJob.start([img], tmp_path / variant, backend="raster")
    built = job.build(layout_mode="ladder", target_standard="NEMA/ANSI")
    for sh in built.project.sheets:
        if sh.kind != "schematic":
            continue
        assert not any(str(w.number) == "4448" for w in sh.wires)
        assert validate_transformer_control_rules(sh) == []
        by_id = {c.id: c for c in sh.components}
        if "M1-13" in by_id and "PB1" in by_id:
            assert float(by_id["M1-13"].y) > float(by_id["PB1"].y)


def test_primary_fuses_stack_aligned_with_h1_h4_and_no_through_body_jog() -> None:
    """FU1/FU2 stack vertically on T1.H1/H4, terminals clear T1.X2, and CR1->X1-1 never cuts bodies."""

    from panelcad.core.elementary_layout import elementary_layout_issues
    from panelcad.core.models import Project
    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.importer.ladder_synth import _build_clean_control_ladder_sheets
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    project = Project(name="PrimaryFuseAndSafeJog")
    ctrl_devs = [
        ImportDeviceEntry(tag="FU1", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=60, y=28, role="control_contact"),
        ImportDeviceEntry(tag="FU2", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=60, y=66, role="control_contact"),
        ImportDeviceEntry(tag="T1", library_id="nema.power.control_transformer", pins=["H1", "H2", "H3", "H4", "X1", "X2"], x=100, y=22, role="control_output"),
        ImportDeviceEntry(tag="FU3", library_id="nema.protection.fuse_10a", pins=["1", "2"], x=155, y=28, role="control_contact"),
        ImportDeviceEntry(tag="X1-2", library_id="nema.terminals.feed_through", pins=["A", "B"], x=280, y=85, role="control_terminal"),
        ImportDeviceEntry(tag="X1-3", library_id="nema.terminals.feed_through", pins=["A", "B"], x=310, y=85, role="control_terminal"),
        ImportDeviceEntry(tag="M1-23", library_id="nema.contactors.aux_no", pins=["3", "4"], x=40, y=168, role="control_contact"),
        ImportDeviceEntry(tag="CR1", library_id="nema.relays.cr", pins=["A1", "A2"], x=360, y=164, role="control_output"),
        ImportDeviceEntry(tag="X1-1", library_id="nema.terminals.feed_through", pins=["A", "B"], x=360, y=195, role="control_terminal"),
    ]
    ctrl_rows = [
        ImportFromToRow(wire_number="103", from_tag="FU1", from_pin="2", to_tag="T1", to_pin="H1", rung=1),
        ImportFromToRow(wire_number="101", from_tag="T1", from_pin="H4", to_tag="FU2", to_pin="2", rung=1),
        ImportFromToRow(wire_number="100", from_tag="FU3", from_pin="1", to_tag="T1", to_pin="X1", rung=1),
        ImportFromToRow(wire_number="104", from_tag="T1", from_pin="X2", to_tag="L2", to_pin="", rung=1),
        ImportFromToRow(wire_number="102", from_tag="FU3", from_pin="2", to_tag="L1", to_pin="", rung=1),
        ImportFromToRow(wire_number="102", from_tag="M1-23", from_pin="3", to_tag="L1", to_pin="", rung=2),
        ImportFromToRow(wire_number="109", from_tag="M1-23", from_pin="4", to_tag="CR1", to_pin="A1", rung=2),
        ImportFromToRow(wire_number="105", from_tag="CR1", from_pin="A2", to_tag="X1-1", to_pin="A", rung=2),
    ]
    _build_clean_control_ladder_sheets(
        project=project,
        base_sheet_id="elementary",
        base_sheet_name="Elementary",
        ctrl_devs=ctrl_devs,
        ctrl_rows=ctrl_rows,
        std="NEMA/ANSI",
        rail_hot="L1",
        rail_ret="L2",
        catalog=cat,
    )
    session = Session(project=project, catalog=cat)
    sh = project.sheets[0]
    fu1, fu2, t1 = sh.component("FU1"), sh.component("FU2"), sh.component("T1")
    assert abs(float(fu1.x) - float(fu2.x)) < 0.5
    assert float(fu2.y) > float(fu1.y) + 20.0
    assert float(fu1.x) < float(t1.x)

    q = sheet_quality(sh, cat, project)
    assert q["overlaps"] == 0
    assert q["through"] == 0
    assert q["crossings"] == 0
    issues = elementary_layout_issues(session, sh)
    assert not any("runs through a symbol" in item for item in issues), issues
    assert not any("collides with a rung wire" in item for item in issues), issues
    flags = check_converted_sheet_layout(session, sh.id)
    assert not any(f.get("flag") == "wire_through_symbol" for f in flags), flags


def test_block_control_and_io_synth_preserves_nets_and_avoids_through_symbol() -> None:
    """Block/signal-flow and compact I/O rebuilds preserve named nets and route clear of symbols."""

    from panelcad.core.models import Component, Project, Sheet, Wire
    from panelcad.core.sheet_quality import sheet_quality
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    # Synthetic two-sheet PLC + compact I/O project using named nets (not ladder wire numbers).
    ctrl = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=30.0, y=30.0),
            Component(id="S1", library_id="iec.operators.pb_no", x=120.0, y=90.0),
            Component(id="A1", library_id="iec.plc.compact_16dio", x=220.0, y=80.0),
            Component(id="H1", library_id="iec.operators.pilot_light", x=340.0, y=90.0),
        ],
        wires=[
            Wire(id="w1", frm="G1.plus", to="S1.13", net="24V"),
            Wire(id="w2", frm="G1.plus", to="A1.Lplus", net="24V"),
            Wire(id="w3", frm="S1.14", to="A1.I0_0", net="START"),
            Wire(id="w4", frm="A1.Q0_0", to="H1.X1", net="RUN_LT"),
            Wire(id="w5", frm="H1.X2", to="G1.minus", net="0V"),
            Wire(id="w6", frm="G1.minus", to="A1.M", net="0V"),
        ],
    )
    io_sh = Sheet(
        id="io",
        title="I/O",
        kind="io",
        components=[
            Component(id="S4", library_id="iec.operators.estop", x=40.0, y=70.0),
            Component(id="A2", library_id="adc.click.c2_03cpu", x=120.0, y=50.0),
            Component(id="H3", library_id="iec.operators.pilot_light", x=260.0, y=90.0),
        ],
        wires=[
            Wire(id="w7", frm="A2.Lplus", to="S4.11", net="24V"),
            Wire(id="w8", frm="S4.12", to="A2.X1", net="ESTOP"),
            Wire(id="w9", frm="A2.Y1", to="H3.X1", net="RUN_LT"),
            Wire(id="w10", frm="H3.X2", to="A2.M", net="0V"),
        ],
    )
    src = Session(project=Project(name="Block IO Synth", sheets=[ctrl, io_sh]), catalog=cat)
    sched = extract_import_from_to(src)
    assert sched.sheet_kinds.get("io") == "io"
    assert any(r.net == "RUN_LT" for r in sched.from_to_rows)

    synth = synthesize_imported_ladder(src, schedule=sched)
    assert synth.validate() == []
    dc_errors = [
        d
        for d in synth.design_checks()
        if (d.get("severity") if isinstance(d, dict) else getattr(d, "severity", "")) == "error"
    ]
    assert dc_errors == []

    rebuilt_ctrl = synth.project.sheet("control")
    rebuilt_io = synth.project.sheet("io")
    assert rebuilt_io.kind == "io"
    assert rebuilt_ctrl.drawing_style != "iec"
    assert rebuilt_io.drawing_style != "iec"

    for sh in (rebuilt_ctrl, rebuilt_io):
        assert check_converted_sheet_layout(synth, sh.id) == []
        q = sheet_quality(sh, cat, synth.project)
        assert q["overlaps"] == 0, (sh.id, q)
        assert q["through"] == 0, (sh.id, q)
        for w in sh.wires:
            assert str(w.number or "") != "?", (sh.id, w.id, w.net, w.number)
            assert str(w.label or "") != "?", (sh.id, w.id, w.net, w.label)

    io_nets = {str(w.net or "") for w in rebuilt_io.wires}
    assert {"24V", "0V", "ESTOP", "RUN_LT"} <= io_nets

    # Also verify dol_starter rebuild preserves named nets with zero '?' labels and zero through hits.
    dol = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    dol_synth = synthesize_imported_ladder(dol)
    for sid in ("power", "control", "io"):
        sh = dol_synth.project.sheet(sid)
        assert check_converted_sheet_layout(dol_synth, sid) == []
        q = sheet_quality(sh, dol_synth.catalog, dol_synth.project)
        assert q["overlaps"] == 0 and q["through"] == 0, (sid, q)
        assert all(str(w.number or "") != "?" for w in sh.wires), sid
    assert dol_synth.project.sheet("io").kind == "io"
    assert {"24V", "0V", "ESTOP", "RUN_LT"} <= {
        str(w.net or "") for w in dol_synth.project.sheet("io").wires
    }


def test_flags_crossings_deduplicates_shared_net_bus_without_weakening_distinct_nets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Co-routed same-net bus wires at one point count as 1 crossing; >8 distinct crossings still flag."""

    from panelcad.convert.flags import _crossings
    from panelcad.core.models import Point, Project, Sheet, Wire
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    monkeypatch.setattr(
        "panelcad.render.wiring.route_sheet_wires",
        lambda sheet, _catalog, project=None: {w.id: list(w.points) for w in sheet.wires},
    )
    # 4 co-routed wires on net 24V crossing 4 co-routed wires on net 0V at (100, 100) = 1 crossing.
    bus_wires = [
        Wire(
            id=f"h{i}",
            frm=f"A.P{i}",
            to=f"B.P{i}",
            net="24V",
            points=[Point(x=40.0, y=100.0), Point(x=160.0, y=100.0)],
        )
        for i in range(4)
    ] + [
        Wire(
            id=f"v{i}",
            frm=f"C.P{i}",
            to=f"D.P{i}",
            net="0V",
            points=[Point(x=100.0, y=40.0), Point(x=100.0, y=160.0)],
        )
        for i in range(4)
    ]
    sh_bus = Sheet(id="bus", title="Bus", kind="schematic", wires=bus_wires)
    sess_bus = Session(project=Project(name="Bus", sheets=[sh_bus]), catalog=cat)
    assert _crossings(sess_bus, sh_bus) == []

    # 3 distinct horizontal nets crossing 3 distinct vertical nets = 9 crossings (> limit 8) MUST flag.
    grid_wires = [
        Wire(
            id=f"gh{i}",
            frm=f"H{i}.1",
            to=f"H{i}.2",
            net=f"HN{i}",
            points=[Point(x=40.0, y=60.0 + i * 20.0), Point(x=180.0, y=60.0 + i * 20.0)],
        )
        for i in range(3)
    ] + [
        Wire(
            id=f"gv{j}",
            frm=f"V{j}.1",
            to=f"V{j}.2",
            net=f"VN{j}",
            points=[Point(x=70.0 + j * 25.0, y=30.0), Point(x=70.0 + j * 25.0, y=140.0)],
        )
        for j in range(3)
    ]
    sh_grid = Sheet(id="grid", title="Grid", kind="schematic", wires=grid_wires)
    sess_grid = Session(project=Project(name="Grid", sheets=[sh_grid]), catalog=cat)
    grid_flags = _crossings(sess_grid, sh_grid)
    assert len(grid_flags) == 1
    assert grid_flags[0]["flag"] == "crossings"
    assert "9 wire crossings" in grid_flags[0]["detail"]


def test_power_sheet_synth_keeps_three_phase_labels_in_order_and_flags_swapped() -> None:
    """Stacked 3-phase power rebuilds keep L1/L2/L3, T1/T2/T3, U1/V1/W1 left-to-right and flag swaps."""

    from panelcad.render.label_avoid import resolve_labels
    from panelcad.render.wire_labels import mark_box

    dol = Session.open(Path(__file__).resolve().parents[1] / "examples" / "dol_starter.pcad.yaml")
    synth = synthesize_imported_ladder(dol)
    power = synth.project.sheet("power")
    assert check_converted_sheet_layout(synth, "power") == []

    resolved = resolve_labels(synth.project, synth.catalog, power, ladder=False)
    specs = resolved.specs or {}
    label_cx: dict[str, float] = {}
    for w in power.wires:
        mark = resolved.marks.get(w.id)
        txt = str(w.drawn_mark(ladder=False) or "").strip()
        if mark is not None and txt:
            box = mark_box(mark[0], mark[1], txt, align=mark[2], spec=str(specs.get(w.id) or ""))
            label_cx[txt] = (box[0] + box[2]) * 0.5
    for a, b, c in (("L1", "L2", "L3"), ("T1", "T2", "T3"), ("U1", "V1", "W1")):
        assert label_cx[a] < label_cx[b] < label_cx[c], (a, b, c, label_cx)

    # Squeezing the stack to 2 mm gaps: label avoidance keeps the phase labels in order.
    power.component("Q1").y = 22.0
    power.component("K1").y = 79.0
    power.component("F1").y = 151.0
    power.component("M1").y = 203.0
    flags = check_converted_sheet_layout(synth, "power")
    assert not any(f.get("flag") == "wire_label_order" for f in flags), flags

    resolved = resolve_labels(synth.project, synth.catalog, power, ladder=False)
    squeezed_cx: dict[str, float] = {}
    for w in power.wires:
        mark = resolved.marks.get(w.id)
        txt = str(w.drawn_mark(ladder=False) or "").strip()
        if mark is not None and txt:
            box = mark_box(mark[0], mark[1], txt, align=mark[2], spec=str(specs.get(w.id) or ""))
            squeezed_cx[txt] = (box[0] + box[2]) * 0.5
    for a, b, c in (("L1", "L2", "L3"), ("T1", "T2", "T3"), ("U1", "V1", "W1")):
        assert squeezed_cx[a] < squeezed_cx[b] < squeezed_cx[c], (a, b, c, squeezed_cx)

    # A genuine swap (middle-phase L2 drawn right of L3) must still raise wire_label_order.
    import dataclasses

    import panelcad.render.label_avoid as label_avoid

    by_text = {str(w.drawn_mark(ladder=False) or "").strip(): w.id for w in power.wires}
    real_resolve = label_avoid.resolve_labels

    def swapped_resolve(*args, **kwargs):
        res = real_resolve(*args, **kwargs)
        marks = dict(res.marks)
        l2, l3 = by_text["L2"], by_text["L3"]
        if l2 in marks and l3 in marks:
            x3, y3, _ = marks[l3]
            _, y2, align2 = marks[l2]
            marks[l2] = (x3 + 6.0, y2, "start")
        return dataclasses.replace(res, marks=marks)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(label_avoid, "resolve_labels", swapped_resolve)
        swap_flags = check_converted_sheet_layout(synth, "power")
    assert any(f.get("flag") == "wire_label_order" for f in swap_flags), swap_flags


def test_nema_seal_in_synth_preserves_offpage_links_wire_number_and_no_loop() -> None:
    """NEMA seal-in rebuild preserves off-page link/wire 107 and never duplicates the seal-in branch."""

    from panelcad.core.elementary_layout import elementary_layout_issues

    seal = Session.open(Path(__file__).resolve().parents[1] / "examples" / "xref_nema_seal_in.pcad.yaml")
    synth = synthesize_imported_ladder(seal)
    ctrl = synth.project.sheet("control")
    aux = synth.project.sheet("aux")

    op1 = ctrl.component("OP1")
    op2 = aux.component("OP2")
    assert op1.properties.get("dest_sheet") == "aux"
    assert op1.properties.get("dest_ref") == "CR1-21"
    assert op2.properties.get("dest_sheet") == "control"
    assert op2.properties.get("dest_ref") == "CR1-13"

    # Cross-sheet off-page conductor keeps wire number 107 on both sheets (never renumbered to 100).
    op1_wire = next(w for w in ctrl.wires if "OP1.A" in {w.frm, w.to})
    op2_wire = next(w for w in aux.wires if "OP2.A" in {w.frm, w.to})
    assert op1_wire.number == "107"
    assert op2_wire.number == "107"

    # No duplicate PB1.2 -> M1-13.3 closed-loop seal-in triangle.
    assert len(ctrl.wires) == 12
    for sh in (ctrl, aux):
        assert elementary_layout_issues(synth, sh) == []
        assert check_converted_sheet_layout(synth, sh.id) == []



