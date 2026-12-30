"""Regression tests for elementary tag-gate diagnostics and stacked-rung tag ownership."""

from __future__ import annotations

from pathlib import Path

from panelcad.api.session import Session
from panelcad.core.elementary_layout import elementary_layout_issues
from panelcad.core.ink import symbol_ink_box, text_box
from panelcad.core.ladder import is_ladder_sheet
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.core.zones import sheet_number
from panelcad.examples.scan_ladder_demo import build_scan_ladder_demo
from panelcad.importer.pipeline import ImportJob
from panelcad.render.label_avoid import resolve_labels
from panelcad.render.sheet_labels import symbol_body_box
from panelcad.render.wire_labels import boxes_overlap


def test_elementary_gate_reports_off_symbol_even_when_tag_overlaps_neighbor() -> None:
    """Overlapping a neighbor body must not hide off-symbol or closer-to-neighbor tag defects."""

    s_float = build_scan_ladder_demo()
    sh = s_float.project.sheet("elementary")
    sh.component("PL1").properties["ref_dy"] = -4.5
    issues = elementary_layout_issues(s_float, sh)
    assert any("PL1" in item and "overlaps CR1" in item for item in issues), issues
    assert any(
        "PL1" in item and ("closer to CR1" in item or "placed off its own symbol" in item)
        for item in issues
    ), issues

    # Collision avoidance still rescues the rendered tag cleanly onto PL1's own symbol.
    res = resolve_labels(s_float.project, s_float.catalog, sh, ladder=True, sheet_no=1)
    pl1 = sh.component("PL1")
    pl1_ink = symbol_ink_box(pl1, s_float.catalog.get(pl1.library_id))
    pl1_tag = res.tags["PL1"]
    pl1_box = text_box(pl1_tag[0], pl1_tag[1], "PL1", pl1_tag[3], pl1_tag[2])
    assert pl1_box is not None
    assert 0.5 <= pl1_ink[1] - pl1_box[3] <= 3.0, (pl1_ink, pl1_box)

    # Moving CR1 within 0.5 mm of a properly anchored PL1 tag reports proximity, not detachment.
    s_close = build_scan_ladder_demo()
    sh_c = s_close.project.sheet("elementary")
    res_c = resolve_labels(s_close.project, s_close.catalog, sh_c, ladder=True, sheet_no=1)
    clean_tag = res_c.tags["PL1"]
    clean_box = text_box(clean_tag[0], clean_tag[1], "PL1", clean_tag[3], clean_tag[2])
    assert clean_box is not None
    cr1_c = sh_c.component("CR1")
    cr1_dev = s_close.catalog.get(cr1_c.library_id)
    cr1_c.y = clean_box[1] - 0.5 - float(cr1_dev.schematic_height)
    issues_c = elementary_layout_issues(s_close, sh_c)
    assert any("PL1" in item and "within 1 mm" in item for item in issues_c), issues_c
    assert not any("placed off its own symbol" in item for item in issues_c), issues_c


def test_stacked_rung_ol_contact_tag_stays_above_own_ink_and_roundtrips(tmp_path: Path) -> None:
    """Empty frame padding below PB1 must not kick OL1's tag off its top seat or break round-trip."""

    session = Session.create("rungs", sheet_id="control", title="Control")
    session.set_title_block(drawing_number="P3", standard="NEMA/ANSI", description="ladder")
    session.place("nema.operators.pb_no", ref="PB1", x=40, y=40)
    session.place("nema.operators.pb_nc", ref="PB2", x=100, y=40)
    session.place("nema.protection.ol_contact", ref="OL1", x=40, y=73.4)
    session.place("nema.operators.pilot_light", ref="PL1", x=110, y=77.4)
    session.place("nema.contactors.coil", ref="M1", x=160, y=50)
    session.wire("PB1.4", "PB2.1", number="1")
    session.wire("OL1.95", "PL1.X1", number="2")
    session.wire("PB2.2", "M1.A1", number="3")

    sheet = session.project.sheet("control")
    sno = sheet_number(session.project.sheets, "control")
    ladder = is_ladder_sheet(sheet, session.project)
    resolved = resolve_labels(session.project, session.catalog, sheet, ladder=ladder, sheet_no=sno)

    ol1 = sheet.component("OL1")
    pb1 = sheet.component("PB1")
    ol1_ink = symbol_ink_box(ol1, session.catalog.get(ol1.library_id))
    pb1_body = symbol_body_box(pb1, session.catalog.get(pb1.library_id))
    pb1_ink = symbol_ink_box(pb1, session.catalog.get(pb1.library_id))

    ol1_tag = resolved.tags["OL1"]
    ol1_box = text_box(ol1_tag[0], ol1_tag[1], "OL1", ol1_tag[3], ol1_tag[2])
    assert ol1_box is not None
    # Seated directly above OL1's drawn ink, clear of PB1's full frame and drawn ink.
    assert ol1_ink[0] - 1.0 <= ol1_box[0] and ol1_box[2] <= ol1_ink[2] + 1.0, (ol1_ink, ol1_box)
    assert 0.5 <= ol1_ink[1] - ol1_box[3] <= 3.0, (ol1_ink, ol1_box)
    assert not boxes_overlap(ol1_box, pb1_body, pad=0.5), (ol1_box, pb1_body)
    assert not boxes_overlap(ol1_box, pb1_ink, pad=0.5), (ol1_box, pb1_ink)
    non_open_findings = [
        f
        for f in print_sanity_findings(session.project, session.catalog)
        if f.check != "open_ended_device"
    ]
    assert non_open_findings == [], non_open_findings

    for fmt in ("pdf", "dxf", "svg"):
        path = tmp_path / f"rungs.{fmt}"
        getattr(session, f"export_{fmt}")(path)
        built = ImportJob.start([path], tmp_path / f"ws-{fmt}", backend="external").build()
        libs = {c.id: c.library_id for sh in built.project.sheets for c in sh.components}
        ends = {
            tuple(sorted((w.frm.replace(":", "-"), w.to.replace(":", "-"))))
            for sh in built.project.sheets
            for w in sh.wires
        }
        assert libs["OL1"].endswith("ol_contact"), (fmt, libs["OL1"])
        assert ("OL1.95", "PL1.X1") in ends, (fmt, ends)
