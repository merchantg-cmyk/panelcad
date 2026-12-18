"""Regression tests for honest orphan and misread handling in scan rebuilds."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from panelcad.convert import check_converted_sheet_layout, synthesize_imported_ladder
from panelcad.core.ansi_drafting import ansi_drafting_issues
from panelcad.core.elementary_layout import elementary_layout_issues
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.importer.pipeline import ImportJob
from panelcad.importer.raster import (
    _dedupe_same_symbol_peaks,
    _dedupe_tokens,
    _port_rail_runs,
    _recover_prefix_mismatch_tags,
    _stacked_coil_xref,
    _detect_terminal_statuses,
    detect_frame_insets,
)
from panelcad.library.catalog import default_catalog
from panelcad.ocr.backend import page_engine_ready

ROOT = Path(__file__).resolve().parents[1]
SCHEMATIC_FIXTURES = ROOT / "tests" / "fixtures" / "scan_ladder" / "schematic"


def test_detect_frame_insets_double_border_preserves_top_rung_symbols() -> None:
    """Double border + bottom title-block rules must not push top inset past top-rung devices."""

    width_mm, height_mm = 420.0, 297.0
    ppm = 5.0
    h_px, w_px = int(round(height_mm * ppm)), int(round(width_mm * ppm))
    binary = np.zeros((h_px, w_px), dtype=np.uint8)

    def hline(y_mm: float) -> None:
        y = int(round(y_mm * ppm))
        binary[max(0, y - 1) : min(h_px, y + 2), int(8 * ppm) : int((width_mm - 8) * ppm)] = 1

    def vline(x_mm: float) -> None:
        x = int(round(x_mm * ppm))
        binary[int(8 * ppm) : int((height_mm - 8) * ppm), max(0, x - 1) : min(w_px, x + 2)] = 1

    # Outer border at 8 mm, inner zone border at 15 mm, plus a bottom title-block rule at 24 mm from bottom.
    vline(8.0)
    vline(width_mm - 8.0)
    vline(15.0)
    vline(width_mm - 15.0)
    hline(8.0)
    hline(height_mm - 8.0)
    hline(15.0)
    hline(height_mm - 15.0)
    hline(height_mm - 24.0)

    insets = detect_frame_insets(binary, width_mm, height_mm)
    assert insets is not None
    left, top, right, bottom = insets
    assert left <= 20.0
    assert right <= 20.0
    # Top-rung devices (FU1/T1) sit around y=23..27 mm and must remain inside the working area.
    assert top <= 20.0
    assert bottom >= 54.0


def test_dedupe_tokens_and_peaks_suppress_colocated_phantom_tags() -> None:
    """Co-located OCR misreads (ES1/ES3, M1-33/M1-23) must collapse to one physical device."""

    cat = default_catalog()
    tokens = [
        {"text": "ES1", "x": 50.0, "y": 130.0, "w": 6.0, "h": 2.5, "confidence": 0.80, "source": "ocr"},
        {"text": "ES3", "x": 50.2, "y": 130.1, "w": 6.0, "h": 2.5, "confidence": 0.62, "source": "ocr"},
        {"text": "M1-33", "x": 50.0, "y": 95.0, "w": 9.0, "h": 2.5, "confidence": 0.78, "source": "ocr"},
        {"text": "M1-23", "x": 50.1, "y": 95.2, "w": 9.0, "h": 2.5, "confidence": 0.78, "source": "ocr"},
        {"text": "M1-23", "x": 50.0, "y": 210.0, "w": 9.0, "h": 2.5, "confidence": 0.80, "source": "ocr"},
    ]
    deduped = _dedupe_tokens(tokens, 420.0, 297.0, catalog=cat)
    texts = [tok["text"] for tok in deduped]
    assert "ES1" in texts
    assert "ES3" not in texts
    assert "M1-33" in texts
    assert texts.count("M1-23") == 1

    # Also verify same-peak symbol dedupe collapses duplicate symbol hits on one peak.
    devices = [
        {
            "tag": "ES1",
            "library_id": "nema.operators.estop",
            "x": 41.0,
            "y": 132.0,
            "source": "symbol",
            "confidence": 0.88,
            "guess": False,
        },
        {
            "tag": "ES3",
            "library_id": "nema.operators.estop",
            "x": 41.2,
            "y": 132.1,
            "source": "symbol",
            "confidence": 0.62,
            "guess": True,
        },
    ]
    _dedupe_same_symbol_peaks(devices, None, 6.0, cat, allow_ocr=False)
    assert [d["tag"] for d in devices] == ["ES1"]


def test_recover_prefix_mismatch_marks_unrecoverable_garble_as_unreadable() -> None:
    """An unrecoverable prefix-mismatch garble (e.g. 17D on pilot_light) becomes '?', not a phantom tag."""

    cat = default_catalog()
    devices = [
        {
            "tag": "17D",
            "library_id": "nema.operators.pilot_light",
            "x": 359.0,
            "y": 57.0,
            "source": "symbol",
            "guess": True,
            "needs_review": True,
            "review_note": "the letters do not match the symbol prefix",
            "confidence": 0.75,
        }
    ]
    _recover_prefix_mismatch_tags(devices, None, 6.0, cat, allow_ocr=False)
    assert devices[0]["tag"] == "?"
    assert devices[0]["unreadable"] is True
    assert devices[0]["ocr_raw_tag"] == "17D"


def test_port_rail_runs_tolerates_step_overshoot_at_return_rail() -> None:
    """Horizontal walk overshooting L2 rail center by 1 step must still connect CR1.A2 -> L2."""

    width_mm, height_mm = 420.0, 297.0
    ppm = 6.0
    mask = np.zeros((int(round(height_mm * ppm)), int(round(width_mm * ppm))), dtype=np.uint8)
    # Vertical L2 rail at x=408.8 mm.
    rx = int(round(408.8 * ppm))
    cv2.line(mask, (rx, int(20 * ppm)), (rx, int(240 * ppm)), 1, 2)
    # Horizontal wire from CR1.A2 (370.0, 210.0) ending slightly past rail center at 409.5 mm.
    py = int(round(210.0 * ppm))
    cv2.line(mask, (int(370.0 * ppm), py), (int(409.5 * ppm), py), 1, 2)

    pins = [("CR1", "A2", 370.0, 210.0)]
    found = _port_rail_runs([], pins, mask, ppm, width_mm)
    assert len(found) == 1
    assert found[0][0] == ("CR1", "A2")
    assert found[0][1] == ("L2", "L2")


def test_stacked_coil_xref_keeps_rung_wire_and_drops_garbled_4digit_xref() -> None:
    """Rung wire 108 next to coil M1 stays a wire; garbled 4-digit coil xref 3018 is dropped."""

    cat = default_catalog()
    coil = cat.get("nema.contactors.coil")
    bx, by = 317.0, 144.0
    bw, bh = float(coil.schematic_width), float(coil.schematic_height)
    devices = [
        {"tag": "M1", "library_id": "nema.contactors.coil", "x": bx, "y": by, "source": "symbol"}
    ]
    # Wire 108 sits on the coil's rung band (above coil bottom), while xref entries sit below the coil.
    rung_y = by + bh * 0.5 - 1.5
    xref_y1 = by + bh + 4.0
    xref_y2 = by + bh + 9.0
    numbers = [
        {"text": "108", "x": bx + bw + 6.0, "y": rung_y},
        {"text": "1-2", "x": bx + bw + 4.0, "y": xref_y1},
        {"text": "3-4", "x": bx + 4.0, "y": xref_y2},
        {"text": "3018", "x": bx + 11.0, "y": xref_y2},
    ]
    assert _stacked_coil_xref("108", bx + bw + 6.0, rung_y, numbers, devices, cat) is False
    assert _stacked_coil_xref("3018", bx + 11.0, xref_y2, numbers, devices, cat) is True


def test_terminal_spare_and_pe_propagation_and_horizontal_strip_layout() -> None:
    """Verified SPARE/PE terminal captions propagate and lay out cleanly without floating orphans."""

    cat = default_catalog()
    devices = [
        {"tag": "X1-1", "library_id": "nema.terminals.feed_through", "x": 140.0, "y": 97.0, "source": "symbol"},
        {"tag": "X1-2", "library_id": "nema.terminals.feed_through", "x": 200.0, "y": 97.0, "source": "symbol"},
        {"tag": "X1-3", "library_id": "nema.terminals.feed_through", "x": 230.0, "y": 97.0, "source": "symbol"},
        {"tag": "X1-4", "library_id": "nema.terminals.feed_through", "x": 260.0, "y": 97.0, "source": "symbol"},
    ]
    wires = [
        {"number": "201", "from_tag": "M1-33", "from_pin": "4", "to_tag": "X1-1", "to_pin": "A", "ambiguous": False},
        {"number": "PE", "from_tag": "", "from_pin": "", "to_tag": "", "to_pin": "", "x": 266.0, "y": 116.0, "ambiguous": True},
    ]
    tokens = [
        {"text": "SPARE", "x": 206.0, "y": 116.0},
        {"text": "SPARE", "x": 236.0, "y": 116.0},
        {"text": "PE", "x": 266.0, "y": 116.0},
    ]
    _detect_terminal_statuses(None, devices, wires, tokens, 6.0, cat, allow_ocr=False)

    by_tag = {d["tag"]: d for d in devices}
    assert by_tag["X1-2"]["properties"]["spare"] == "true"
    assert by_tag["X1-2"]["properties"]["label"] == "SPARE"
    assert by_tag["X1-3"]["properties"]["spare"] == "true"
    assert by_tag["X1-4"]["properties"]["type"] == "PE"
    assert all(w["number"] != "PE" for w in wires)

    # Synthesize a ladder containing T1 + terminal strip + starter rung and confirm X1-1..4 sit cleanly.
    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "sheets": [
            {
                "id": "elementary",
                "kind": "schematic",
                "width_mm": 420.0,
                "height_mm": 297.0,
                "devices": [
                    {"tag": "OFF1", "library_id": "iec.connection.offpage_ref", "x": 46.0, "y": 32.0, "properties": {"role": "primary_feed", "hide_tag": "true", "callout": "EXT"}},
                    {"tag": "FU1", "library_id": "nema.protection.fuse_10a", "x": 59.0, "y": 28.0},
                    {"tag": "OFF2", "library_id": "iec.connection.offpage_ref", "x": 46.0, "y": 70.0, "properties": {"role": "primary_feed", "hide_tag": "true", "callout": "EXT"}},
                    {"tag": "FU2", "library_id": "nema.protection.fuse_10a", "x": 59.0, "y": 66.0},
                    {"tag": "T1", "library_id": "nema.power.control_transformer", "x": 101.0, "y": 23.0},
                    {"tag": "FU3", "library_id": "nema.protection.fuse_10a", "x": 155.0, "y": 28.0, "properties": {"role": "secondary_fuse"}},
                    {"tag": "M1-33", "library_id": "nema.contactors.aux_no", "x": 41.0, "y": 97.0},
                    by_tag["X1-1"],
                    {"tag": "OFF3", "library_id": "iec.connection.offpage", "x": 185.0, "y": 101.0, "properties": {"role": "to", "hide_tag": "true", "callout": "REMOTE RUN"}},
                    by_tag["X1-2"],
                    by_tag["X1-3"],
                    by_tag["X1-4"],
                    {"tag": "ES1", "library_id": "nema.operators.estop", "x": 41.0, "y": 132.0},
                    {"tag": "PB2", "library_id": "nema.operators.pb_nc", "x": 81.0, "y": 134.0},
                    {"tag": "PB1", "library_id": "nema.operators.pb_no", "x": 117.0, "y": 134.0},
                    {"tag": "M1", "library_id": "nema.contactors.coil", "x": 317.0, "y": 144.0},
                    {"tag": "OL1", "library_id": "nema.protection.ol_contact", "x": 355.0, "y": 142.0},
                ],
                "wires": [
                    {"number": "", "from_tag": "OFF1", "from_pin": "A", "to_tag": "FU1", "to_pin": "1"},
                    {"number": "", "from_tag": "OFF2", "from_pin": "A", "to_tag": "FU2", "to_pin": "1"},
                    {"number": "103", "from_tag": "FU1", "from_pin": "2", "to_tag": "T1", "to_pin": "H1"},
                    {"number": "101", "from_tag": "FU2", "from_pin": "2", "to_tag": "T1", "to_pin": "H4"},
                    {"number": "100", "from_tag": "T1", "from_pin": "X1", "to_tag": "FU3", "to_pin": "1"},
                    {"number": "102", "from_tag": "FU3", "from_pin": "2", "to_tag": "L1", "to_pin": ""},
                    {"number": "104", "from_tag": "T1", "from_pin": "X2", "to_tag": "L2", "to_pin": ""},
                    {"number": "102", "from_tag": "L1", "from_pin": "", "to_tag": "M1-33", "to_pin": "3"},
                    {"number": "201", "from_tag": "M1-33", "from_pin": "4", "to_tag": "X1-1", "to_pin": "A"},
                    {"number": "301", "from_tag": "X1-1", "from_pin": "B", "to_tag": "OFF3", "to_pin": "A"},
                    {"number": "102", "from_tag": "L1", "from_pin": "", "to_tag": "ES1", "to_pin": "1"},
                    {"number": "105", "from_tag": "ES1", "from_pin": "2", "to_tag": "PB2", "to_pin": "1"},
                    {"number": "106", "from_tag": "PB2", "from_pin": "2", "to_tag": "PB1", "to_pin": "3"},
                    {"number": "107", "from_tag": "PB1", "from_pin": "4", "to_tag": "M1", "to_pin": "A1"},
                    {"number": "108", "from_tag": "M1", "from_pin": "A2", "to_tag": "OL1", "to_pin": "95"},
                    {"number": "104", "from_tag": "OL1", "from_pin": "96", "to_tag": "L2", "to_pin": ""},
                ],
            }
        ],
    }
    session = synthesize_imported_ladder(facts, target_standard="NEMA/ANSI", catalog=cat)
    sheet = session.project.sheets[0]
    comps = {c.id: c for c in sheet.components}
    assert comps["X1-2"].properties.get("spare") is True
    assert comps["X1-2"].properties.get("label") == "SPARE"
    assert comps["X1-3"].properties.get("spare") is True
    assert comps["X1-4"].properties.get("type") == "PE"
    for term_id in ("X1-2", "X1-3", "X1-4"):
        assert abs(float(comps[term_id].y) - float(comps["X1-1"].y)) <= 1.0
    # Primary feed wires stay blank (never scrubbed to '?').
    off1_w = next(w for w in sheet.wires if {"OFF1.A", "FU1.1"} == {w.frm, w.to})
    assert off1_w.number == ""
    assert elementary_layout_issues(session, sheet) == []
    assert check_converted_sheet_layout(session, sheet.id) == []


@pytest.mark.parametrize("variant", ["dpi_150", "clean_300"])
def test_scan_rebuilds_honest_no_phantoms_or_orphans(variant: str, tmp_path: Path) -> None:
    """dpi_150 and clean_300 rebuilds must have zero phantom tags, zero orphans, and clean Print Sanity."""

    if not page_engine_ready():
        pytest.skip("bundled electrical OCR weights not present")
    img = SCHEMATIC_FIXTURES / f"{variant}.png"
    assert img.is_file(), f"missing fixture {img}"

    job = ImportJob.start([img], tmp_path / variant, backend="raster")
    built = job.build(layout_mode="ladder", target_standard="NEMA/ANSI")

    all_comps = {c.id: (sh.id, c) for sh in built.project.sheets for c in sh.components}
    all_wire_nums = {str(w.number or "").strip() for sh in built.project.sheets for w in sh.wires}

    # No phantom misread tags or garbled wire numbers.
    for phantom in ("ES3", "M1-23-3", "17D", "170"):
        assert phantom not in all_comps, f"{variant} emitted phantom device {phantom}"
    for bad_wire in ("901", "3018", "L01", "60L"):
        assert bad_wire not in all_wire_nums, f"{variant} emitted garbled wire {bad_wire}"

    # Every real circuit device is recovered and T1/FU1/FU2/FU3 stay together on page 1.
    expected_tags = {
        "FU1", "FU2", "FU3", "T1",
        "M1-33", "X1-1", "X1-2", "X1-3", "X1-4",
        "ES1", "PB2", "PB1", "M1-13", "M1", "OL1",
        "M1-23", "CR1", "CR1-13", "PL1",
    }
    assert expected_tags <= set(all_comps), f"missing: {sorted(expected_tags - set(all_comps))}"
    p1_id = built.project.sheets[0].id
    for pwr_tag in ("FU1", "FU2", "FU3", "T1"):
        assert all_comps[pwr_tag][0] == p1_id, f"{pwr_tag} orphaned off page 1"

    # Unwired terminals carry honest SPARE / PE labels rather than unexplained floating symbols.
    assert all_comps["X1-2"][1].properties.get("spare") is True
    assert all_comps["X1-2"][1].properties.get("label") == "SPARE"
    assert all_comps["X1-3"][1].properties.get("spare") is True
    assert all_comps["X1-3"][1].properties.get("label") == "SPARE"
    assert all_comps["X1-4"][1].properties.get("type") == "PE"

    # CR1.A2 reaches L2 (wire 104), and X1-1.B connects to REMOTE RUN off-page arrow (wire 301).
    p1 = built.project.sheets[0]
    cr1_l2 = [w for w in p1.wires if {"CR1.A2", "L2"} == {w.frm, w.to}]
    assert cr1_l2 and cr1_l2[0].number == "104"
    x1_out = [w for w in p1.wires if "X1-1.B" in {w.frm, w.to}]
    assert x1_out and x1_out[0].number == "301"
    off3_id = x1_out[0].to.split(".")[0] if x1_out[0].frm == "X1-1.B" else x1_out[0].frm.split(".")[0]
    assert all_comps[off3_id][1].properties.get("callout") == "REMOTE RUN"

    # Full validation, ANSI drafting, Print Sanity, layout flags, and elementary layout checks are clean.
    assert built.validate() == []
    assert ansi_drafting_issues(built.project, built.catalog) == []
    assert print_sanity_findings(built.project, built.catalog) == []
    for sh in built.project.sheets:
        assert check_converted_sheet_layout(built, sh.id) == []
        assert elementary_layout_issues(built, sh) == []
