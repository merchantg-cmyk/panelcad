"""Property-based tests for import, scan, and reconstruct invariants (BUG-061..BUG-074)."""

from __future__ import annotations

import logging
import math
import re
import tempfile
from pathlib import Path
from typing import Any

import cv2
import ezdxf
import numpy as np
import pymupdf
import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw
from PySide6.QtCore import QRectF

from panelcad.api.session import Session
from panelcad.convert import (
    ImportDeviceEntry,
    ImportFromToRow,
    ImportFromToSchedule,
    check_converted_sheet_layout,
    extract_import_from_to,
    synthesize_imported_ladder,
)
from panelcad.core.models import Component, Project, Sheet, Wire
from panelcad.examples.xref_demo import build_iec_mirror
from panelcad.importer.agent_questions import questions_for
from panelcad.importer.build import build_session
from panelcad.importer.cleanup import (
    _PRESERVE_SCAN_BLOCK,
    _completion_issues,
    _issue,
    _open_stub_pins,
    remaining_gaps,
    review_cleanup,
    wrap_up_scan,
)
from panelcad.importer.electrical_rules import validate_transformer_control_rules
from panelcad.importer.imageutil import (
    _apply_quarter_turns,
    _axis_tied,
    choose_quarter,
    despeckle_preserving_strokes,
)
from panelcad.importer.ladder_synth import _classify_device_role_and_library
from panelcad.importer.leftover_questions import (
    _REMOVE_DEVICE,
    _normalize_action,
    apply_answer,
)
from panelcad.importer.leftover_questions import questions_for as leftover_questions_for
from panelcad.importer.pipeline import ImportJob
from panelcad.importer.preprocess import _detect_border_frame_quad
from panelcad.importer.raster import (
    _drop_device_hops_off_rail_landers,
    _drop_ocr_ghosts_on_transformers,
    _fix_token,
    _fuse_transformer_cross_winding,
    _fuse_transformer_wrong_pin,
    _pin_links,
    _preferred_fuse_pin_for_transformer,
)
from panelcad.importer import raster as raster_mod
from panelcad.importer import scan_dispatch, tesseract_runtime
from panelcad.importer.read import (
    SheetGlyph,
    classify_text,
    detect_drawing_standard,
    iec_product_tag,
    is_device_tag,
    is_wire_label,
    label_tokens,
    read_title_block,
    sheet_fields_from_text,
    sheet_from_glyphs,
)
from panelcad.importer.svg import read_svg
from panelcad.importer.tile import merge_extractions
from panelcad.importer.vectors import _choose_contact, _contact_symbols, _line_reference_keys
from panelcad.library.catalog import default_catalog
from panelcad.library.panel import (
    LayoutNotReadyError,
    apply_confirmed_envelope,
    is_layout_ready,
    require_explicit_envelope,
    sanitize_caller_properties,
)
from panelcad.ocr import backend as ocr_backend
from panelcad.ocr import ppocr, weights
from panelcad.ocr.ppocr import OcrRuntimeError
from panelcad.ocr.tesseract_runtime import TesseractMissing
from panelcad.reconstruct.feedback import place_callout_card
from panelcad.reconstruct.geometry import scale_payload
from panelcad.reconstruct.models import Photo, ScaleReference, ensure_reconstruction
from panelcad.reconstruct.placeholder import NEEDS_INFO_LIBRARY_ID
from panelcad.reconstruct.prints import load_print_index
from tests.properties.strategies import NON_FINITE_FLOATS, QUESTION_MARK_TAGS

_CATALOG = default_catalog()


# ---------------------------------------------------------------------------
# BUG-061
# ---------------------------------------------------------------------------


@given(
    raw_tag=st.one_of(
        QUESTION_MARK_TAGS,
        st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789- ", max_size=5).map(
            lambda s: "?" + s
        ),
        st.text(alphabet=" \t", max_size=4),
    ),
    hints=st.sampled_from(
        [
            ("", "", "", []),
            ("pushbutton", "pb_no", "nema.operators.pb_no", ["3", "4"]),
            ("coil", "coil", "", ["A1", "A2"]),
            ("", "", "", ["95", "96"]),
        ]
    ),
    standard=st.sampled_from(["NEMA/ANSI", "IEC"]),
    q_tags=st.lists(
        st.sampled_from(["?", "??", "?1", "?PB1", "?K2", "???"]),
        min_size=1,
        max_size=3,
        unique=True,
    ),
)
@settings(max_examples=8)
def test_prop_question_mark_tags_always_quarantined(
    raw_tag: str,
    hints: tuple[str, str, str, list[str]],
    standard: str,
    q_tags: list[str],
) -> None:
    """BUG-061 (test_h1_scan_pipeline.py, test_elementary_layout.py):
    Empty or ?-prefixed tags must always classify as unresolved/reconstruct.needs_info,
    never fall through to pb_no, and stay quarantined (never deduplicated or DEV*-renamed).
    """
    raw_type, raw_sym, raw_lid, pins = hints
    role, lid, dp = _classify_device_role_and_library(
        raw_tag, raw_type, raw_sym, raw_lid, pins, standard, _CATALOG
    )
    assert role == "unresolved"
    assert lid == NEEDS_INFO_LIBRARY_ID
    assert dp == []

    devices: list[dict[str, Any]] = [
        {
            "tag": "PB1",
            "library_id": "nema.operators.pb_no",
            "type": "pushbutton",
            "symbol": "pushbutton",
            "x": 90.0,
            "y": 110.0,
            "confidence": 0.9,
        },
        {
            "tag": "M1",
            "library_id": "nema.contactors.coil",
            "type": "coil",
            "symbol": "coil",
            "x": 300.0,
            "y": 110.0,
            "confidence": 0.9,
        },
    ]
    for idx, qtag in enumerate(q_tags):
        devices.append(
            {
                "tag": qtag,
                "library_id": "",
                "type": "",
                "symbol": "",
                "source": "ocr",
                "unconfirmed": True,
                "x": 120.0 + idx * 25.0,
                "y": 40.0,
                "confidence": 0.35,
            }
        )

    facts = {
        "title_block": {"standard": "NEMA/ANSI", "rail_hot": "L1", "rail_return": "L2"},
        "devices": devices,
        "wires": [
            {"from": "L1", "to": "PB1.3", "number": "102"},
            {"from": "PB1.4", "to": "M1.A1", "number": "107"},
            {"from": "M1.A2", "to": "L2", "number": "104"},
        ],
    }

    sched = extract_import_from_to(facts, catalog=_CATALOG)
    unresolved = [d for d in sched.devices if d.role == "unresolved"]
    assert {d.tag for d in unresolved} == set(q_tags)
    assert all(d.library_id == NEEDS_INFO_LIBRARY_ID for d in unresolved)
    assert not any(d.tag.startswith("DEV") for d in sched.devices)

    synth = synthesize_imported_ladder(facts, target_standard="NEMA/ANSI", catalog=_CATALOG)
    placed_tags = {c.id for sh in synth.project.sheets for c in sh.components}
    assert placed_tags == {"PB1", "M1"}
    for sh in synth.project.sheets:
        for w in sh.wires:
            assert not str(w.frm).startswith("?") and not str(w.to).startswith("?")
    pi_items = (synth.project.properties.get("print_import") or {}).get("items") or []
    pi_tags = {
        str(it.get("tag") or it.get("text") or "")
        for it in pi_items
        if isinstance(it, dict) and it.get("reason") == "needs_info"
    }
    assert set(q_tags) <= pi_tags
    q_refs = {str(q.get("ref") or "").upper() for q in questions_for(synth)}
    # agent_questions._qid maps all pure-punctuation tags ("?", "??", "???") to the same slug,
    # so verify every alphanumeric slug is present and at least one "?" ref when any pure-? tag exists.
    norm_q = {re.sub(r"[^A-Z0-9]+", "", r) for r in q_refs}
    for qt in q_tags:
        slug = re.sub(r"[^A-Z0-9]+", "", qt.upper())
        assert slug in norm_q
        if not slug:
            assert any(r.startswith("?") for r in q_refs)


# ---------------------------------------------------------------------------
# BUG-062
# ---------------------------------------------------------------------------


@given(
    fu3_scan_x=st.floats(min_value=20.0, max_value=220.0, allow_nan=False, allow_infinity=False),
    t1_scan_x=st.floats(min_value=80.0, max_value=160.0, allow_nan=False, allow_infinity=False),
    load_tag=st.sampled_from(["CR1", "M1", "CR2"]),
    w_sec=st.sampled_from(["100", "101", "102A"]),
    w_ctrl=st.sampled_from(["102", "103", "105"]),
)
@settings(max_examples=5)
def test_prop_scan_secondary_fuse_lands_on_transformer_secondary(
    fu3_scan_x: float,
    t1_scan_x: float,
    load_tag: str,
    w_sec: str,
    w_ctrl: str,
) -> None:
    """BUG-062 (test_importer_ladder_synth.py):
    A secondary fuse wired to T1.X1 must always be placed right of T1 (on the X1 secondary side),
    never on T1's primary/left even when raw scan coordinates put FU3 left of T1.
    """
    assume(w_sec != w_ctrl)
    project = Project(name="Transformer Secondary Fuse")
    schedule = ImportFromToSchedule(
        devices=[
            ImportDeviceEntry(
                tag="FU1",
                library_id="nema.protection.fuse_10a",
                pins=["1", "2"],
                x=40.0,
                y=30.0,
                role="control_contact",
            ),
            ImportDeviceEntry(
                tag="FU2",
                library_id="nema.protection.fuse_10a",
                pins=["1", "2"],
                x=70.0,
                y=30.0,
                role="control_contact",
            ),
            ImportDeviceEntry(
                tag="FU3",
                library_id="nema.protection.fuse_10a",
                pins=["1", "2"],
                x=fu3_scan_x,
                y=30.0,
                role="control_contact",
            ),
            ImportDeviceEntry(
                tag="T1",
                library_id="nema.power.control_transformer",
                pins=["H1", "H2", "H3", "H4", "X1", "X2"],
                x=t1_scan_x,
                y=30.0,
                role="control_output",
            ),
            ImportDeviceEntry(
                tag=load_tag,
                library_id="nema.contactors.coil",
                pins=["A1", "A2"],
                x=260.0,
                y=80.0,
                role="control_output",
            ),
        ],
        from_to_rows=[
            ImportFromToRow(wire_number="L1A", from_tag="FU1", from_pin="2", to_tag="T1", to_pin="H1", rung=1),
            ImportFromToRow(wire_number="L2A", from_tag="FU2", from_pin="2", to_tag="T1", to_pin="H4", rung=1),
            ImportFromToRow(wire_number=w_sec, from_tag="T1", from_pin="X1", to_tag="FU3", to_pin="1", rung=1),
            ImportFromToRow(wire_number=w_ctrl, from_tag="FU3", from_pin="2", to_tag="L1", to_pin="", rung=1),
            ImportFromToRow(wire_number="104", from_tag="T1", from_pin="X2", to_tag="L2", to_pin="", rung=1),
            ImportFromToRow(wire_number=w_ctrl, from_tag="L1", from_pin="", to_tag=load_tag, to_pin="A1", rung=2),
            ImportFromToRow(wire_number="104", from_tag=load_tag, from_pin="A2", to_tag="L2", to_pin="", rung=2),
        ],
        standard="NEMA/ANSI",
    )
    sess = Session(project=project, catalog=_CATALOG)
    synth = synthesize_imported_ladder(sess, schedule=schedule, target_standard="NEMA/ANSI", catalog=_CATALOG)
    sh = synth.project.sheets[0]
    t1 = sh.component("T1")
    fu3 = sh.component("FU3")
    fu1 = sh.component("FU1")
    fu2 = sh.component("FU2")
    t1_w = float(_CATALOG.get("nema.power.control_transformer").schematic_width)
    assert float(fu3.x) >= float(t1.x) + t1_w
    assert float(fu1.x) < float(t1.x)
    assert float(fu2.x) < float(t1.x)
    assert check_converted_sheet_layout(sh) == []
    assert validate_transformer_control_rules(sh) == []


# ---------------------------------------------------------------------------
# BUG-063
# ---------------------------------------------------------------------------


@given(
    base=st.floats(min_value=100.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
    delta_upright=st.floats(min_value=-0.014, max_value=0.014, allow_nan=False, allow_infinity=False),
    delta_side=st.floats(min_value=-0.014, max_value=0.014, allow_nan=False, allow_infinity=False),
    side_ratio=st.floats(min_value=0.55, max_value=0.95, allow_nan=False, allow_infinity=False),
    glyph=st.integers(min_value=0, max_value=3),
    rot=st.integers(min_value=0, max_value=3),
)
def test_prop_orientation_quarter_tie_break_and_rotation_equivariance(
    base: float,
    delta_upright: float,
    delta_side: float,
    side_ratio: float,
    glyph: int,
    rot: int,
) -> None:
    """BUG-063 (test_importer.py, test_h1_scan_pipeline.py, test_panel_variants.py):
    Quarter-score tie-break with 1.5% tolerance, 2x axis dominance, and glyph shape
    keeps upright pages upright and behaves equivariantly under 90-deg rotations.
    """
    # Below threshold -> None
    assert choose_quarter([10.0, 20.0, 30.0, 79.9], glyph) is None

    # 1.5% axis tie on both axes -> glyph breaks the tie when glyph quarter >= 80
    tied = [
        base,
        base * side_ratio,
        base * (1.0 + delta_upright),
        base * side_ratio * (1.0 + delta_side),
    ]
    if tied[glyph] >= 80.0 and _axis_tied(tied[0], tied[2]) and _axis_tied(tied[1], tied[3]):
        assert choose_quarter(tied, glyph) == glyph

    # 2x axis dominance -> winner beats glyph override and rotates equivariantly
    dom = [base * 2.5, base * 0.8, base * 1.1, base * 0.9]
    rotated_dom = [dom[(i - rot) % 4] for i in range(4)]
    assert choose_quarter(rotated_dom, glyph) == rot

    # Symmetric axis confirmation: glyph is strongest and both quarters on glyph's axis beat perpendiculars
    sym = [base * 1.2, base * 0.7, base * 1.15, base * 0.65]
    # Rotate sym so glyph=0 maps to rot
    rotated_sym = [sym[(i - rot) % 4] for i in range(4)]
    assert choose_quarter(rotated_sym, rot) == rot

    # _apply_quarter_turns roundtrip on an asymmetric RGB image
    arr = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    img = Image.fromarray(arr, mode="RGB")
    turned, turns = _apply_quarter_turns(img, rot)
    assert turns == rot % 4
    restored, _ = _apply_quarter_turns(turned, (4 - turns) % 4)
    assert np.array_equal(np.asarray(restored), arr)


# ---------------------------------------------------------------------------
# BUG-064
# ---------------------------------------------------------------------------


@given(
    h_tag=st.sampled_from(["H1", "H2", "H3", "H4"]),
    fuse_x=st.floats(min_value=10.0, max_value=250.0, allow_nan=False, allow_infinity=False),
    xfmr_x=st.floats(min_value=50.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    ghost_tag=st.sampled_from(["M1", "1M", "H1", "H4"]),
)
def test_prop_transformer_pin_tags_ghost_drop_and_facing_fuse_pins(
    h_tag: str,
    fuse_x: float,
    xfmr_x: float,
    ghost_tag: str,
) -> None:
    """BUG-064 (test_h1_scan_pipeline.py, test_raster_fuse_transformer_pin.py):
    NEMA H1-H4 stay unresolved (never pilot_light/pb_no), facing fuse pins pick the near side,
    cross-winding FU3->H* is forbidden, and OCR ghosts on T1 are dropped without touching real coils.
    """
    assume(abs(fuse_x - xfmr_x) >= 5.0)

    # 1. NEMA H1-H4 never become pilot_light or pb_no; IEC H1..H4 can be pilot_light
    role_nema, lid_nema, pins_nema = _classify_device_role_and_library(
        h_tag, "", "", "", [], "NEMA/ANSI", _CATALOG
    )
    assert role_nema == "unresolved"
    assert lid_nema == NEEDS_INFO_LIBRARY_ID
    assert pins_nema == []

    role_iec, lid_iec, _ = _classify_device_role_and_library(
        h_tag, "", "", "", [], "IEC", _CATALOG
    )
    assert "pilot_light" in lid_iec and role_iec != "unresolved"

    # 2. Facing fuse pin selection & wrong-pin detection (outer primary H1/H4 and secondary X1/X2)
    expected_pin = ("2" if fuse_x < xfmr_x else "1") if h_tag in {"H1", "H4"} else None
    assert _preferred_fuse_pin_for_transformer(h_tag, fuse_x=fuse_x, xfmr_x=xfmr_x) == expected_pin
    assert _preferred_fuse_pin_for_transformer("X1", fuse_x=200.0, xfmr_x=100.0) == "1"

    roles = {"FU2": "fuse", "FU3": "fuse", "T1": "transformer"}
    assert _fuse_transformer_wrong_pin(("FU2", "1"), ("T1", "H4"), roles) is True
    assert _fuse_transformer_wrong_pin(("FU2", "2"), ("T1", "H4"), roles) is False

    # 3. Cross-winding FU3 -> H* never links even on solid white ink mask
    assert _fuse_transformer_cross_winding(("FU3", "2", 155.0, 24.0), ("T1", h_tag, 100.0, 24.0)) is True
    assert _fuse_transformer_cross_winding(("FU3", "1", 155.0, 24.0), ("T1", "X1", 130.0, 24.0)) is False
    mask = np.ones((200, 400), dtype=np.uint8) * 255
    pins = [
        ("FU3", "1", 150.0, 24.0),
        ("FU3", "2", 165.0, 24.0),
        ("T1", h_tag, 100.0, 24.0),
        ("T1", "X1", 130.0, 24.0),
    ]
    links = _pin_links(pins, mask, 2.0, roles=roles)
    ends = {(a, b) for a, b, _s, _e in links} | {(b, a) for a, b, _s, _e in links}
    assert (("FU3", "1"), ("T1", h_tag)) not in ends
    assert (("FU3", "2"), ("T1", h_tag)) not in ends

    # 4. OCR ghosts on NEMA T1 dropped while real M1 coil survives
    devices = [
        {
            "tag": "T1",
            "library_id": "nema.power.control_transformer",
            "source": "symbol",
            "x": 100.0,
            "y": 20.0,
            "confidence": 0.9,
        },
        {
            "tag": ghost_tag,
            "library_id": "",
            "source": "ocr",
            "x": 105.0,
            "y": 32.0,
            "confidence": 0.45,
            "unconfirmed": True,
            "guess": True,
        },
        {
            "tag": "M1",
            "library_id": "nema.contactors.coil",
            "source": "symbol",
            "x": 320.0,
            "y": 115.0,
            "confidence": 0.88,
            "type": "coil",
            "symbol": "coil",
        },
    ]
    _drop_ocr_ghosts_on_transformers(devices, standard="NEMA/ANSI")
    assert [d["tag"] for d in devices] == ["T1", "M1"]
    assert devices[1]["library_id"] == "nema.contactors.coil"


# ---------------------------------------------------------------------------
# BUG-065
# ---------------------------------------------------------------------------


@given(
    w=st.integers(min_value=16, max_value=48),
    h=st.integers(min_value=16, max_value=48),
    mode=st.sampled_from(["2d", "1ch", "3ch", "4ch"]),
    page_kind=st.sampled_from(["panel_layout", "door_layout", "terminal_plan", "schematic_control"]),
)
@settings(max_examples=4)
def test_prop_scan_dispatch_routing_rgb_and_error_surfacing(
    w: int,
    h: int,
    mode: str,
    page_kind: str,
) -> None:
    """BUG-065 (test_h1_scan_pipeline.py, test_scan_panel_terminal_routing.py):
    _reader_image always yields 3-channel HxWx3; scan_dispatch falls back to electrical
    when Tesseract is absent, enforces explicit tesseract, and never swallows ONNX errors.
    """
    if mode == "2d":
        arr = np.full((h, w), 240, dtype=np.uint8)
    elif mode == "1ch":
        arr = np.full((h, w, 1), 240, dtype=np.uint8)
    elif mode == "3ch":
        arr = np.full((h, w, 3), 240, dtype=np.uint8)
    else:
        arr = np.full((h, w, 4), 240, dtype=np.uint8)
    out = ppocr._reader_image(arr)
    assert out.ndim == 3
    assert out.shape == (h, w, 3)

    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(tesseract_runtime, "find_tesseract", lambda: None)
        mp.setattr(ocr_backend, "page_engine_ready", lambda: True)
        mp.setattr(scan_dispatch, "peek_layout_page_kind", lambda *_a, **_k: page_kind)
        dummy = Image.new("RGB", (200, 120), "white")
        route = scan_dispatch.route_scan_page(dummy, 200.0, 120.0)
        if page_kind == "terminal_plan":
            assert (route.reader_kind, route.layout_mode, route.ocr_backend) == ("terminal", "preserve", "electrical")
        elif page_kind in {"panel_layout", "door_layout"}:
            assert (route.reader_kind, route.layout_mode, route.ocr_backend) == ("panel", "preserve", "electrical")
        else:
            assert (route.reader_kind, route.layout_mode, route.ocr_backend) == ("schematic", "ladder", None)

        # Explicit tesseract without binary raises TesseractMissing
        with pytest.raises(TesseractMissing):
            scan_dispatch.dispatch_scan_read(
                dummy, width_mm=200.0, height_mm=120.0, catalog=None, ocr_backend="tesseract"
            )

        # Simulated ONNX crash surfaces loudly or sets ocr_error + ocr_skipped
        mp.setattr(ppocr, "available", lambda: True)
        mp.setattr(weights, "weights_ready", lambda: True)

        def _boom():
            raise RuntimeError("onnx init boom")

        mp.setattr(ppocr, "_page", _boom)
        big = Image.new("RGB", (950, 950), "white")
        with pytest.raises(OcrRuntimeError, match="onnx init boom"):
            scan_dispatch.read_panel_scan(big, width_mm=200.0, height_mm=200.0, catalog=_CATALOG)
        facts = scan_dispatch.read_terminal_scan(
            big, width_mm=200.0, height_mm=200.0, catalog=_CATALOG, allow_missing_ocr=True
        )
        assert "onnx init boom" in str(facts.get("ocr_error") or "")
        assert facts.get("ocr_skipped") is True
    finally:
        mp.undo()


# ---------------------------------------------------------------------------
# BUG-066
# ---------------------------------------------------------------------------


@given(
    speckle_count=st.integers(min_value=6100, max_value=7200),
    tilt_y=st.floats(min_value=20.0, max_value=70.0, allow_nan=False, allow_infinity=False),
    tiny_w=st.integers(min_value=0, max_value=4),
)
@settings(max_examples=5)
def test_prop_preprocess_border_quad_fine_crops_and_despeckle(
    speckle_count: int,
    tilt_y: float,
    tiny_w: int,
) -> None:
    """BUG-066 (test_h1_scan_pipeline.py, test_panel_variants.py, test_importer_preprocess.py):
    Border quad resists title-block inward shift; _fine_crops survives >6000 dust speckles
    and finds the densest exact 720x500 window; despeckle leaves clean thin strokes untouched.
    """
    # 1. Despeckle contract: clean thin stroke untouched, tiny invalid arrays unchanged
    tiny = np.zeros((max(1, tiny_w), 4, 3), dtype=np.uint8)
    out_tiny, changed_tiny = despeckle_preserving_strokes(tiny)
    assert changed_tiny is False
    assert out_tiny is tiny

    clean = np.full((240, 320, 3), 255, dtype=np.uint8)
    cv2.line(clean, (20, 120), (300, 120), (0, 0, 0), 1)
    out_clean, changed_clean = despeckle_preserving_strokes(clean)
    assert changed_clean is False
    assert np.array_equal(out_clean, clean)

    # 2. _fine_crops handles >6000 speckles and picks dense glyph cluster
    rng = np.random.default_rng(123)
    img = np.full((1400, 2000, 3), 255, dtype=np.uint8)
    ys = rng.integers(10, 1380, size=speckle_count)
    xs = rng.integers(10, 1980, size=speckle_count)
    img[ys, xs] = 0
    for row in range(6):
        for col in range(12):
            x0 = 160 + col * 14
            y0 = 140 + row * 22
            cv2.rectangle(img, (x0, y0), (x0 + 4, y0 + 10), (0, 0, 0), -1)
    crops = ppocr._fine_crops(img)
    assert len(crops) >= 1
    (ox, oy), enlarged, scale = crops[0]
    assert ox <= 160 and oy <= 140
    assert enlarged.size > 0 and scale > 1.0

    # 3. Border-frame quad detection with inner title-block box/text
    w, h = 1400, 1000
    frame_img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(frame_img)
    expected = [(100.0, 90.0), (1300.0, 90.0 - tilt_y), (1330.0, 910.0), (80.0, 890.0)]
    draw.polygon(expected, outline=(0, 0, 0), width=4)
    # Title-block inner border in bottom-right must not hijack the outer frame corners
    draw.rectangle((860, 740, 1300, 890), outline=(0, 0, 0), width=2)
    gray = cv2.cvtColor(np.asarray(frame_img, dtype=np.uint8), cv2.COLOR_RGB2GRAY)
    res = _detect_border_frame_quad(gray)
    assert res is not None
    det_quad, _metrics = res
    for (dx, dy), (ex, ey) in zip(det_quad, expected):
        assert math.hypot(dx - ex, dy - ey) < 40.0


# ---------------------------------------------------------------------------
# BUG-067
# ---------------------------------------------------------------------------


@given(
    tag_a=st.sampled_from(["M1-23", "K1-14", "PB1", "ES1"]),
    tag_b=st.sampled_from(["CR1-13", "M2-21", "PB2", "LT1"]),
    x=st.floats(min_value=20.0, max_value=350.0, allow_nan=False, allow_infinity=False),
    y=st.floats(min_value=20.0, max_value=240.0, allow_nan=False, allow_infinity=False),
    conf_hi=st.floats(min_value=0.80, max_value=0.99, allow_nan=False, allow_infinity=False),
    conf_lo=st.floats(min_value=0.40, max_value=0.75, allow_nan=False, allow_infinity=False),
)
def test_prop_tile_merge_preserves_distinct_tags_on_same_box(
    tag_a: str,
    tag_b: str,
    x: float,
    y: float,
    conf_hi: float,
    conf_lo: float,
) -> None:
    """BUG-067 (test_tile_collide_tags.py):
    merge_extractions must keep distinct device tags at identical (x, y) coordinates,
    nudge them apart, and flag the lower-confidence one with needs_info=True.
    """
    assume(tag_a != tag_b)
    merged = merge_extractions(
        [
            {
                "devices": [
                    {
                        "tag": tag_a,
                        "library_id": "nema.contactors.aux_no",
                        "type": "contactor",
                        "symbol": "contactor",
                        "x": x,
                        "y": y,
                        "confidence": conf_hi,
                        "tile_id": "tile_01",
                        "page_id": "page_001",
                    },
                    {
                        "tag": tag_b,
                        "library_id": "nema.contactors.aux_no",
                        "type": "contactor",
                        "symbol": "contactor",
                        "x": x,
                        "y": y,
                        "confidence": conf_lo,
                        "tile_id": "tile_01",
                        "page_id": "page_001",
                    },
                ],
                "wires": [],
            }
        ]
    )
    by_tag = {str(d["tag"]): d for d in merged["devices"]}
    assert set(by_tag.keys()) == {tag_a, tag_b}
    assert (by_tag[tag_a]["x"], by_tag[tag_a]["y"]) != (
        by_tag[tag_b]["x"],
        by_tag[tag_b]["y"],
    )
    assert by_tag[tag_b].get("needs_info") is True
    assert by_tag[tag_b].get("reconstruct_needs_info") is True


# ---------------------------------------------------------------------------
# BUG-068
# ---------------------------------------------------------------------------


def _make_cleanup_session(*, reverse_order: bool = False) -> Session:
    session = Session.create("CleanupProp", sheet_id="elementary", title="Elementary")
    session.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    sh = session.project.sheets[0]
    sh.drawing_style = "ladder"
    sh.rail_hot = "L1"
    sh.rail_return = "L2"
    session.project.properties["print_import"] = {"items": [], "cleanup": {"issued": False}}
    comps = [
        ("nema.operators.estop", "ES1", 40.0, 100.0),
        ("nema.operators.pb_nc", "PB2", 80.0, 100.0),
        ("nema.operators.pb_no", "PB1", 120.0, 100.0),
        ("nema.contactors.coil", "M1", 220.0, 100.0),
    ]
    if reverse_order:
        comps = list(reversed(comps))
    for lib, ref, x, y in comps:
        c = session.place(lib, ref=ref, x=x, y=y, snap=False)
        c.properties["print_import_source"] = "ocr"
        c.properties["print_import_confidence"] = "0.9"
    wires = [
        ("L1", "ES1.1", "102"),
        ("ES1.2", "PB2.1", "105"),
        ("PB2.2", "PB1.3", "106"),
        ("PB1.4", "M1.A1", "?"),
        ("M1.A2", "L2", "104"),
    ]
    for idx, (frm, to, num) in enumerate(wires, start=1):
        session.wire(frm, to, number=num, wire_id=f"w{idx}")
    return session


@given(
    bad_number=st.sampled_from(["107", "201"]),
    invented_tag=st.sampled_from(["CR99", "K99", "Z9"]),
    from_scan=st.sampled_from(["yes", "no"]),
)
@settings(max_examples=3)
def test_prop_cleanup_harness_gap_ids_ordering_and_rollback(
    bad_number: str,
    invented_tag: str,
    from_scan: str,
) -> None:
    """BUG-068 (test_leftover_questions.py, test_grok_cleanup.py):
    Gap IDs/ordering are deterministic; review_cleanup rejects invented connections,
    flipped NC/NO, invented tags, and redraw replies; pinless needs_info blocks without
    IndexError; preserve scan-reader blocks issue; wrap_up_scan rolls back on checker failure.
    """
    s1 = _make_cleanup_session(reverse_order=False)
    s2 = _make_cleanup_session(reverse_order=True)
    g1 = remaining_gaps(s1)
    g2 = remaining_gaps(s2)
    assert [(g["id"], g["kind"]) for g in g1] == [(g["id"], g["kind"]) for g in g2]

    # review_cleanup rejections
    bad_reply = {
        "devices": [
            {"tag": "PB2", "library_id": "nema.operators.pb_no", "confidence": 0.95},
            {"tag": "PB1", "library_id": "nema.operators.pb_nc", "confidence": 0.95},
            {"tag": invented_tag, "library_id": "nema.contactors.coil", "confidence": 0.95},
            {"tag": "CR1", "library_id": "nema.contactors.coil", "confidence": 0.2},
        ],
        "wires": [
            {"gap": "wire:w999", "number": bad_number, "confidence": 0.95},
            {"gap": "wire:w1", "number": bad_number, "confidence": 0.95},
        ],
        "draw": [],
    }
    stale_gaps = list(g1) + [
        {"id": "wire:w1", "kind": "wire_number", "sheet": "elementary", "wire_id": "w1", "from": "L1", "to": "ES1.1", "number": "?"}
    ]
    accepted, dropped = review_cleanup(s1, bad_reply, stale_gaps)
    assert accepted == []
    reasons = {d["reason"] for d in dropped}
    assert "redraw" in reasons
    assert "flipped contact sense" in reasons
    assert "invented connection" in reasons
    assert "overwritten wire number" in reasons

    # Preserve-mode scan block applies iff from_scan == "yes"
    s_pres = _make_cleanup_session()
    pi = s_pres.project.properties["print_import"]
    pi["layout_mode"] = "preserve"
    pi["from_scan"] = from_scan
    if from_scan == "yes":
        assert any(_PRESERVE_SCAN_BLOCK in item for item in _completion_issues(s_pres))
    else:
        assert not any(_PRESERVE_SCAN_BLOCK in item for item in _completion_issues(s_pres))

    # Pinless needs_info component never crashes _issue or leftover_questions_for
    s_pinless = _make_cleanup_session()
    w4 = next(w for w in s_pinless.project.sheets[0].wires if w.id == "w4")
    w4.number = "107"
    ni = s_pinless.place(NEEDS_INFO_LIBRARY_ID, ref="?", x=120.0, y=140.0, snap=False, allow_needs_info=True)
    ni.properties.update({"print_import_source": "ocr", "reconstruct_needs_info": "yes"})
    assert _issue(s_pinless) is False
    qs = leftover_questions_for(s_pinless, write_crops=False)
    unread = next(q for q in qs if q["kind"] == "unread_device")
    for ch in unread.get("choices") or []:
        assert _normalize_action(unread, ch) is not None
    res = apply_answer(s_pinless, unread["id"], _REMOVE_DEVICE)
    assert res["applied"] is True

    # wrap_up_scan rollback when vision returns unapplicable/checker-failing fill
    class _FailingBackend:
        def available(self) -> bool:
            return True

        def extract(self, _work: dict[str, Any]) -> dict[str, Any]:
            return {
                "devices": [],
                "wires": [{"gap": "wire:w4", "number": "BAD!", "confidence": 0.99}],
                "connections": [],
            }

    with tempfile.TemporaryDirectory() as td:
        img_path = Path(td) / "scan.png"
        Image.new("RGB", (64, 64), "white").save(img_path)
        before_wires = [(w.id, w.frm, w.to, w.number) for w in s1.project.sheets[0].wires]
        out = wrap_up_scan(s1, image=str(img_path), backend=_FailingBackend())
        assert out["issued"] is False
        after_wires = [(w.id, w.frm, w.to, w.number) for w in s1.project.sheets[0].wires]
        assert after_wires == before_wires


# ---------------------------------------------------------------------------
# BUG-069
# ---------------------------------------------------------------------------


@given(
    digit_wire=st.sampled_from(["O06", "O12", "I05", "S02"]),
)
@example(digit_wire="O06")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "FOUND BUG: _fix_token returns device tag 'O06' instead of wire number '006' "
        "because is_device_tag() short-circuits before digit-confusion translation; "
        "minimal counterexample: digit_wire='O06'"
    ),
)
def test_prop_fix_token_digit_confusion_becomes_wire(digit_wire: str) -> None:
    """BUG-069 (src/panelcad/importer/raster.py::_fix_token):
    Digit-confused OCR wire tokens like 'O06' must translate to numeric wire numbers ('006'),
    not short-circuit as device tags.
    """
    fixed = _fix_token(digit_wire)
    assert fixed.isdigit() and len(fixed) == len(digit_wire)


@given(
    xref=st.sampled_from(["[9B34]", "[1A2]", "[12C4]", "[4D10]"]),
    include_tip_wire=st.booleans(),
)
@settings(max_examples=8)
def test_prop_open_stubs_token_filtering_and_device_identity_preserved(
    xref: str,
    include_tip_wire: bool,
) -> None:
    """BUG-069 (test_preserve_seal_in.py, test_scan_reader.py):
    _fix_token rejects bracketed cross-references; confirmed NC PB and T1 transformer are
    not rewritten; _pin_links never shorts a device's own pins; open stubs close only with
    wire evidence and otherwise remain open/blocked.
    """
    assert _fix_token(xref) == ""
    assert _fix_token("3-4") == "3-4"

    # Confirmed NC pushbutton and T1 transformer preserve their identity
    _r1, lid_nc, _ = _classify_device_role_and_library(
        "PB2", "pushbutton", "pushbutton", "nema.operators.pb_nc", [], "NEMA/ANSI", _CATALOG
    )
    assert lid_nc.endswith("pb_nc")
    _r2, lid_t1, _ = _classify_device_role_and_library(
        "T1", "transformer", "transformer", "nema.power.control_transformer", [], "NEMA/ANSI", _CATALOG
    )
    assert "transformer" in lid_t1

    # _pin_links never connects a device's own pins; _drop_device_hops_off_rail_landers drops spurious rail-lander tees
    mask = np.zeros((200, 300), dtype=np.uint8)
    cv2.line(mask, (40, 80), (160, 80), 1, 2)
    pins = [("ES1", "1", 10.0, 20.0), ("ES1", "2", 40.0, 20.0)]
    links = _pin_links(pins, mask, 4.0)
    assert all(a[0] != b[0] for a, b, _p, _q in links)

    ghost = [
        (("L1", "L1"), ("ES1", "1"), (10.0, 40.0), (40.0, 40.0)),
        (("ES1", "1"), ("M1-13", "3"), (40.0, 40.0), (40.0, 68.0)),
    ]
    cleaned = _drop_device_hops_off_rail_landers(ghost)
    pairs = {(a, b) for a, b, _p, _q in cleaned}
    assert (("L1", "L1"), ("ES1", "1")) in pairs
    assert (("ES1", "1"), ("M1-13", "3")) not in pairs

    # Open stub vs wired seal-in tip
    wires = [
        {"number": "105", "from_tag": "ES1", "from_pin": "2", "to_tag": "PB2", "to_pin": "1", "confidence": 0.9, "source": "ocr"},
        {"number": "106", "from_tag": "PB2", "from_pin": "2", "to_tag": "PB1", "to_pin": "3", "confidence": 0.9, "source": "ocr"},
        {"number": "106", "from_tag": "PB2", "from_pin": "2", "to_tag": "M1-13", "to_pin": "3", "confidence": 0.9, "source": "ocr"},
        {"number": "108", "from_tag": "M1", "from_pin": "A2", "to_tag": "OL1", "to_pin": "95", "confidence": 0.9, "source": "ocr"},
        {"number": "104", "from_tag": "OL1", "from_pin": "96", "to_tag": "L2", "to_pin": "", "confidence": 0.9, "source": "ocr"},
    ]
    if include_tip_wire:
        wires.append(
            {"number": "107", "from_tag": "PB1", "from_pin": "4", "to_tag": "M1", "to_pin": "A1", "confidence": 0.9, "source": "ocr"}
        )
    stitch = {
        "title_block": {"standard": "NEMA/ANSI", "drawing_style": "ladder"},
        "standard": "NEMA/ANSI",
        "drawing_style": "ladder",
        "sheets": [
            {
                "id": "elementary",
                "kind": "schematic",
                "width_mm": 431.8,
                "height_mm": 279.4,
                "devices": [
                    {"tag": "ES1", "library_id": "nema.operators.estop", "type": "estop", "x": 40.0, "y": 100.0, "confidence": 0.9, "pins": ["1", "2"]},
                    {"tag": "PB2", "library_id": "nema.operators.pb_nc", "type": "pushbutton", "x": 80.0, "y": 100.0, "confidence": 0.9, "pins": ["1", "2"]},
                    {"tag": "PB1", "library_id": "nema.operators.pb_no", "type": "pushbutton", "x": 120.0, "y": 100.0, "confidence": 0.9, "pins": ["3", "4"]},
                    {"tag": "M1", "library_id": "nema.contactors.coil", "type": "coil", "x": 200.0, "y": 100.0, "confidence": 0.9, "pins": ["A1", "A2"]},
                    {"tag": "M1-13", "library_id": "nema.contactors.aux_no", "type": "contact", "x": 120.0, "y": 136.0, "confidence": 0.85, "pins": ["3", "4"], "open_stubs": ["4"]},
                    {"tag": "OL1", "library_id": "nema.protection.ol_contact", "type": "ol", "x": 260.0, "y": 100.0, "confidence": 0.9, "pins": ["95", "96"]},
                ],
                "wires": wires,
            }
        ],
    }
    built, _ = build_session(stitch, catalog=_CATALOG, layout_mode="preserve")
    m13 = next(c for c in built.project.sheets[0].components if c.id == "M1-13")
    if include_tip_wire:
        assert _open_stub_pins(m13) == set()
        assert any({"M1-13.4", "PB1.4"} == {str(w.frm), str(w.to)} for w in built.project.sheets[0].wires)
    else:
        assert not any({"M1-13.4", "PB1.4"} == {str(w.frm), str(w.to)} for w in built.project.sheets[0].wires)
        assert any(g.get("kind") == "open_pin" and g.get("tag") == "M1-13" for g in remaining_gaps(built)) or any(
            "M1-13" in item for item in _completion_issues(built)
        )


# ---------------------------------------------------------------------------
# BUG-070
# ---------------------------------------------------------------------------


@given(
    layout_title=st.sampled_from(
        [
            "PANEL LAYOUT",
            "BACKPANEL ARRANGEMENT",
            "ENCLOSURE ELEVATION",
            "SUBPANEL LAYOUT",
            "FRONT VIEW",
        ]
    ),
    door_title=st.sampled_from(["DOOR LAYOUT", "DOOR ELEVATION", "DEVICES ON DOOR", "DOOR CUTOUTS"]),
    xref_title=st.sampled_from(["SEE DOOR LAYOUT", "SEE PANEL LAYOUT", "REFER TO PANEL LAYOUT E-002"]),
    mm_dim=st.floats(min_value=1.0, max_value=999.0, allow_nan=False, allow_infinity=False).map(
        lambda v: f"{round(v, 1):g}mm"
    ),
    layout_mark=st.sampled_from(["r1", "r2", "wt-top", "wt-a"]),
)
@settings(max_examples=15)
def test_prop_sheet_title_kind_classification_and_dimension_filter(
    layout_title: str,
    door_title: str,
    xref_title: str,
    mm_dim: str,
    layout_mark: str,
) -> None:
    """BUG-070 (test_import_b_fixes.py, test_vision_page_filter.py):
    Layout/arrangement/elevation titles win over rail text; SEE/REFER and schematic titles
    never become layout kinds; DRAWING TITLE beats PROJECT TITLE; mm dimensions are not
    device tags; lowercase r1/wt-* are layout labels on panel_layout and needs_info on schematic.
    """
    rails = "L1 L2 L3 600 400"
    assert classify_text(layout_title, rails) == "panel_layout"
    assert classify_text(door_title, rails) == "door_layout"
    assert classify_text(xref_title, rails) not in {"panel_layout", "door_layout"}
    assert classify_text("DOOR INTERLOCK SCHEMATIC", "PB1 101 CR1\n" + rails) not in {"panel_layout", "door_layout"}

    # DRAWING TITLE beats PROJECT TITLE
    tb = read_title_block(
        [
            {"text": "PROJECT", "x": 20.0, "y": 380.0, "w": 20.0, "h": 2.4},
            {"text": "TITLE", "x": 42.0, "y": 380.0, "w": 16.0, "h": 2.4},
            {"text": "PLANT EXPANSION", "x": 20.0, "y": 387.0, "w": 45.0, "h": 2.8},
            {"text": "DRAWING", "x": 20.0, "y": 396.0, "w": 24.0, "h": 2.4},
            {"text": "TITLE", "x": 46.0, "y": 396.0, "w": 16.0, "h": 2.4},
            {"text": layout_title, "x": 20.0, "y": 403.0, "w": 55.0, "h": 3.0},
        ],
        420.0,
    )
    assert tb["title"] == layout_title

    # mm dimensions are never device tags
    assert is_device_tag(mm_dim) is False
    assert is_device_tag(mm_dim.upper()) is False

    # Lowercase r1 / wt-top filtered as layout_label on panel_layout, kept as needs_info on schematic
    panel_sess, panel_rep = build_session(
        {
            "standard": "NEMA/ANSI",
            "sheets": [
                {
                    "id": "panel",
                    "kind": "panel_layout",
                    "page_kind": "panel_layout",
                    "title": "Panel Layout",
                    "width_mm": 420.0,
                    "height_mm": 297.0,
                    "devices": [{"tag": layout_mark, "x": 40.0, "y": 80.0, "source": "vector"}],
                    "wires": [],
                }
            ],
        },
        catalog=_CATALOG,
    )
    assert panel_sess.project.sheets[0].components == []
    assert {(r["tag"], r["reason"]) for r in panel_rep["skipped"]} == {(layout_mark, "layout_label")}

    schem_sess, schem_rep = build_session(
        {
            "standard": "NEMA/ANSI",
            "sheets": [
                {
                    "id": "ctrl",
                    "kind": "schematic",
                    "page_kind": "schematic_control",
                    "title": "Control",
                    "width_mm": 420.0,
                    "height_mm": 297.0,
                    "devices": [{"tag": layout_mark, "x": 40.0, "y": 80.0, "source": "vector"}],
                    "wires": [],
                }
            ],
        },
        catalog=_CATALOG,
    )
    assert {c.id for c in schem_sess.project.sheets[0].components} == {layout_mark}
    assert schem_sess.project.sheets[0].components[0].library_id == NEEDS_INFO_LIBRARY_ID
    assert (layout_mark, "needs_info") in {(r["tag"], r["reason"]) for r in schem_rep["skipped"]}


# ---------------------------------------------------------------------------
# BUG-071
# ---------------------------------------------------------------------------


@given(
    n=st.integers(min_value=1, max_value=12),
    m=st.integers(min_value=2, max_value=20),
)
def test_prop_sheet_number_of_m_and_fraction_geometry(n: int, m: int) -> None:
    """BUG-071 (test_bugs_d.py):
    N OF M requires N on the same row as OF M (distant/above digits become needs_info);
    scale ratios, dates, REV/JOB/MOTOR fractions, and out-of-title-block fractions are rejected.
    """
    assume(n <= m)
    of_word = SheetGlyph("OF", 0.96, 200, 40, 30, 20)
    count = SheetGlyph(str(m), 0.96, 236, 40, 28, 20)

    same_line = sheet_from_glyphs(
        [SheetGlyph(str(n), 0.95, 160, 40, 16, 20), of_word, count],
        in_title_block=True,
    )
    assert same_line["sheet_number"] == str(n)
    assert same_line["sheet_count"] == str(m)
    assert same_line["sheet_number_needs_info"] is False

    above_line = sheet_from_glyphs(
        [
            SheetGlyph("PUMP", 0.95, 20, 8, 70, 18),
            SheetGlyph(str(n), 0.95, 210, 8, 14, 18),
            of_word,
            count,
        ],
        in_title_block=True,
    )
    assert above_line["sheet_number"] == ""
    assert above_line["sheet_count"] == str(m)
    assert above_line["sheet_number_needs_info"] is True

    # Outside title block -> never extracted
    outside = sheet_fields_from_text(f"{n}/{m}", in_title_block=False)
    assert outside["sheet_number"] == "" and outside["sheet_number_needs_info"] is False

    # Context fractions (scale, rev, job, motor, dates) are not sheet numbers
    for noise in (
        f"SCALE {n}/{m}",
        f"REV A {n}/{m}",
        f"JOB {n}/{m}",
        f"MOTOR 1/{m} HP",
        "DATE: 10/17/2026",
        "DATE: 10/17",
    ):
        found = sheet_fields_from_text(noise, in_title_block=True)
        assert found["sheet_number"] == "" and found["sheet_number_needs_info"] is False

    # Explicit SHEET/PAGE overrides surrounding SCALE/DATE noise
    explicit = sheet_fields_from_text(f"DATE 10/17  SCALE 1/2  SHEET {n} OF {m}", in_title_block=True)
    assert explicit["sheet_number"] == str(n)
    assert explicit["sheet_count"] == str(m)
    assert explicit["sheet_number_needs_info"] is False


# ---------------------------------------------------------------------------
# BUG-072
# ---------------------------------------------------------------------------


@given(
    shared_rails=st.sampled_from([["L1", "L2"], ["L1", "L2", "L3"], ["+24V", "0V"], ["24V", "0V"]]),
    gap_y=st.floats(min_value=140.0, max_value=240.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=10)
def test_prop_page_standard_detection_and_adjacent_rung_joining(
    shared_rails: list[str],
    gap_y: float,
) -> None:
    """BUG-072 (test_nema_print_import.py):
    Shared rail names (L1/L2/L3/24V/0V) never override -K1/-Q2 IEC tags or explicit title
    standards; wire numbers join only single-gap adjacent devices and never jump across distant rungs.
    """
    iec_devs = [{"tag": "-K1"}, {"tag": "-Q2"}, {"tag": "-S3"}]
    assert detect_drawing_standard(devices=iec_devs, rails=shared_rails) == "IEC"

    nema_devs = [
        {"tag": "CR1", "symbol": "coil"},
        {"tag": "PB2", "symbol": "pushbutton"},
        {"tag": "FU1", "symbol": "fuse"},
    ]
    assert detect_drawing_standard(devices=nema_devs, rails=shared_rails) == "NEMA/ANSI"
    assert detect_drawing_standard(title_standard="NEMA/ANSI", rails=["L1", "X1"]) == "NEMA/ANSI"

    # Distant devices on separate rungs must not be joined by a single wire number between them
    sheet_data = {
        "standard": "NEMA/ANSI",
        "sheets": [
            {
                "id": "power",
                "kind": "schematic",
                "width_mm": 431.8,
                "height_mm": 279.4,
                "devices": [
                    {"tag": "PB2", "library_id": "nema.operators.pb_no", "x": 40.0, "y": 50.0, "w": 28, "h": 18, "confidence": 0.93, "source": "model"},
                    {"tag": "CR1", "library_id": "nema.contactors.coil", "x": 160.0, "y": 50.0, "w": 28, "h": 18, "confidence": 0.93, "source": "model"},
                    {"tag": "M1", "library_id": "nema.contactors.ac3_9a", "symbol": "contactor", "type": "contactor", "x": 340.0, "y": 40.0, "w": 28, "h": 18, "confidence": 0.93, "source": "model"},
                    {"tag": "M2", "library_id": "nema.contactors.ac3_9a", "symbol": "contactor", "type": "contactor", "x": 340.0, "y": 40.0 + gap_y, "w": 28, "h": 18, "confidence": 0.93, "source": "model"},
                ],
                "wires": [
                    {"number": "107", "x": 100.0, "y": 50.0, "confidence": 0.9},
                    {"number": "501", "x": 340.0, "y": 40.0 + gap_y * 0.5, "confidence": 0.9},
                ],
            }
        ],
    }
    sess, rep = build_session(sheet_data, catalog=_CATALOG)
    sh = sess.project.sheet("power")
    pairs = {frozenset({str(w.frm).upper(), str(w.to).upper()}) for w in sh.wires}
    assert frozenset({"PB2.4", "CR1.A1"}) in pairs
    assert not any("M1." in "".join(p) and "M2." in "".join(p) for p in pairs)
    unresolved = {str(r.get("number") or ""): str(r.get("reason") or "") for r in rep["unresolved_wires"]}
    assert unresolved.get("501") == "needs_info"


# ---------------------------------------------------------------------------
# BUG-073
# ---------------------------------------------------------------------------


@given(
    scale=st.sampled_from([1.0, 2.5]),
    letter_frac=st.sampled_from([0.0, 0.1, 0.15]),
    iec_tag=st.sampled_from(["K1:14", "K1:21", "-X2-4", "=A1-K1"]),
    lineref_xs=st.lists(
        st.floats(min_value=17.5, max_value=18.5, allow_nan=False, allow_infinity=False),
        min_size=4,
        max_size=4,
    ),
)
@settings(max_examples=3)
def test_prop_vector_dxf_svg_extraction_nc_blades_and_wire_tags(
    scale: float,
    letter_frac: float,
    iec_tag: str,
    lineref_xs: list[float],
) -> None:
    """BUG-073 (test_foreign_print_wires.py, test_print_wire_roundtrip.py, test_svg_import.py):
    NC diagonal blade intersection distinguishes NC from NO; IEC colon/aspect tags stay device tags;
    line-reference columns are separated from wire labels; SVG box glyphs split only on word gaps;
    and DXF/PDF roundtrip preserves IEC colon/hyphen connectivity.
    """
    # 1. NC blade vs NO
    candidates = _contact_symbols(_CATALOG, "NEMA/ANSI", "7")

    def _ink(pts: list[tuple[tuple[float, float], tuple[float, float]]]) -> list[dict[str, Any]]:
        return [{"kind": "line", "role": "ink", "a": [a[0], a[1]], "b": [b[0], b[1]]} for a, b in pts]

    body = [
        ((80.0, 70.0), (88.0, 70.0)),
        ((100.0, 70.0), (108.0, 70.0)),
        ((88.0, 67.0), (88.0, 73.0)),
        ((100.0, 67.0), (100.0, 73.0)),
    ]
    opened = _ink(body + [((88.0, 70.0), (96.0, 64.0))])
    closed = _ink(body + [((88.0, 70.0), (100.0, 67.0))])
    no_choice = _choose_contact(
        candidates, 78.0, 50.0, opened, [], "NEMA/ANSI", center=(90.0, 64.0), wide_lines=opened, terminal="7"
    )
    nc_choice = _choose_contact(
        candidates, 78.0, 50.0, closed, [], "NEMA/ANSI", center=(90.0, 64.0), wide_lines=closed, terminal="7"
    )
    assert no_choice not in (None, "uncertain") and str(no_choice[1].library_id).endswith("aux_no")
    assert nc_choice not in (None, "uncertain") and str(nc_choice[1].library_id).endswith("aux_nc")

    # 2. IEC colon/aspect tags
    assert is_device_tag(iec_tag, _CATALOG) is True
    assert is_wire_label(iec_tag, _CATALOG) is False
    assert iec_product_tag("=A1-K1") == "K1"

    # 3. Line reference column vs wire labels
    tokens = [
        {"text": str(102 + i * 2), "x": lineref_xs[i], "y": 40.0 + i * 20.0, "h": 2.5}
        for i in range(4)
    ]
    tokens.append({"text": "101", "x": 60.0, "y": 40.0, "h": 2.5})
    rail = [{"a": [28.0, 20.0], "b": [28.0, 140.0], "role": "wire"}]
    marked = _line_reference_keys(tokens, rail, 420.0, 297.0)
    assert len(marked) == 4
    assert all(k[2] != "101" for k in marked)

    # 4. SVG glyph advances split only on word spaces
    height = 4.0 * scale
    glyph_w = 2.0 * scale
    letter_gap = letter_frac * height
    word_gap = 0.50 * height
    glyph = f"M0 0 L{glyph_w} 0 L{glyph_w} {height}"

    def _svg_line(text: str, x: float, y: float) -> str:
        parts: list[str] = []
        cursor = x
        for idx, ch in enumerate(text):
            if ch == " ":
                continue
            parts.append(
                f'<use data-text="{ch}" xlink:href="#g1" transform="matrix(1 0 0 1 {cursor:.3f} {y:.3f})"/>'
            )
            adv = word_gap if idx + 1 < len(text) and text[idx + 1] == " " else letter_gap
            cursor += glyph_w + adv
        return "\n".join(parts)

    svg_doc = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'width="500mm" height="200mm" viewBox="0 0 500 200">'
        f'<defs><path id="g1" d="{glyph}" fill="#000" stroke="none"/></defs>'
        f'{_svg_line("POWER DISTRIBUTION", 10, 20)}'
        f'{_svg_line("CR 411", 10, 40 + 16 * scale)}'
        "</svg>"
    )
    with tempfile.TemporaryDirectory() as td:
        svg_path = Path(td) / "glyphs.svg"
        svg_path.write_text(svg_doc, encoding="utf-8")
        svg_tokens, svg_strokes, _meta = read_svg(svg_path)
        assert {t.get("text") for t in svg_tokens} == {"POWER", "DISTRIBUTION", "CR", "411"}
        assert svg_strokes == []

        # 5. DXF export/import roundtrip with IEC colon tags keeps tags & wire edges
        iec = build_iec_mirror()
        colon_dxf = Path(td) / "colon.dxf"
        iec.export_dxf(colon_dxf, sheet_id="main")
        doc = ezdxf.readfile(str(colon_dxf))
        for ent in doc.modelspace():
            if ent.dxftype() == "TEXT" and str(ent.dxf.text or "") in {"K1-14", "K1-21"}:
                ent.dxf.text = str(ent.dxf.text).replace("-", ":")
        doc.saveas(str(colon_dxf))
        built = ImportJob.start([colon_dxf], Path(td) / "ws", backend="external").build()
        ids = {c.id for sh in built.project.sheets for c in sh.components}
        assert {"K1:14", "K1:21"} <= ids


# ---------------------------------------------------------------------------
# BUG-074
# ---------------------------------------------------------------------------


@given(
    bad_dim=NON_FINITE_FLOATS,
    relative=st.floats(min_value=0.0, max_value=0.25, allow_nan=False, allow_infinity=False),
    scale_kind=st.sampled_from(["face", "enclosure", "backpanel"]),
    n_boxes=st.integers(min_value=2, max_value=5),
)
@settings(max_examples=5)
def test_prop_reconstruct_scale_layout_ready_and_feedback_invariants(
    bad_dim: Any,
    relative: float,
    scale_kind: str,
    n_boxes: int,
) -> None:
    """BUG-074 (test_layout_ready.py, test_reconstruct_*.py, test_photo_feedback.py):
    Caller trust laundering cannot forge layout_ready; non-finite envelopes are rejected;
    2-axis scale obeys 8mm / 12% bounds; face_is_backpanel only set on backpanel/enclosure;
    place_callout_card avoids card and device-box overlaps; blank raster prints never forge extracted=True.
    """
    # 1. Forging & NaN/Inf guards on layout_ready
    s = Session.create("LayoutGuard")
    q1 = s.place("iec.breakers.mcb_1p_16a", ref="Q1", x=20.0, y=20.0)
    dev = s.catalog.get(q1.library_id)
    assert is_layout_ready(dev, q1) is False

    forged = sanitize_caller_properties(
        {"envelope_confirmed": True, "dim_source": "catalog", "catalog_key": "fake", "width_mm": 18.0}
    )
    assert "envelope_confirmed" not in forged
    assert "dim_source" not in forged
    assert "catalog_key" not in forged

    with pytest.raises(LayoutNotReadyError):
        require_explicit_envelope(bad_dim, 80.0, 70.0, "din_rail")
    with pytest.raises(LayoutNotReadyError):
        apply_confirmed_envelope(q1, width_mm=bad_dim, height_mm=80.0, depth_mm=70.0, mount="din_rail")  # type: ignore[arg-type]
    assert is_layout_ready(dev, q1) is False

    # 2. 2-axis scale 8mm / 12% bounds
    span = 800.0
    photo = Photo(id="p1", path="p.jpg", width_px=800, height_px=600)
    photo.scale = ScaleReference(
        kind="measured", known_mm=max(1.0, (1.0 - relative) * span), p1_x=0.0, p1_y=100.0, p2_x=span, p2_y=100.0
    )
    photo.scale_b = ScaleReference(
        kind="measured", known_mm=600.0, p1_x=100.0, p1_y=0.0, p2_x=100.0, p2_y=600.0
    )
    payload = scale_payload(photo)
    err = float(payload["error_mm"])
    if err <= 8.0 + 1e-9:
        assert payload["scaled"] is True
        assert payload["message"] == ""
    elif relative <= 0.12 + 1e-9:
        assert payload["scaled"] is True
        assert "differ by" in payload["message"]
    else:
        assert payload["scaled"] is False
        assert "disagree" in payload["message"].lower()

    # 3. face_is_backpanel only set on enclosure/backpanel
    with tempfile.TemporaryDirectory() as td:
        img_path = Path(td) / "panel.png"
        Image.new("RGB", (400, 300), (220, 220, 220)).save(img_path)
        rs = Session.create("BackpanelFace")
        rs.reconstruct_add_photos([img_path], role="backpanel")
        pid = rs.reconstruct_list_photos()["photos"][0]["id"]
        rs.reconstruct_set_corners(pid, [(0, 0), (400, 0), (400, 300), (0, 300)])
        rs.reconstruct_set_scale(pid, scale_kind, (0, 0), (400, 0), face_width_mm=400.0, face_height_mm=300.0)
        st_photo = ensure_reconstruction(rs.project).photos[0]
        if scale_kind == "face":
            assert st_photo.face_is_backpanel is False
        else:
            assert st_photo.face_is_backpanel is True

        # 5. Raster print indexing when OCR skipped never returns extracted=True
        from panelcad.importer import pipeline as pipeline_mod

        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(
                pipeline_mod,
                "extract_print",
                lambda p, **_k: {"kind": "scan", "path": str(p), "tags": [], "wires": [], "ocr_skipped": True},
            )
            idx = load_print_index(img_path)
            assert idx["extracted"] is False
        finally:
            mp.undo()

    # 4. Callout card placement avoids other cards and device boxes when room exists
    boxes = [QRectF(100.0 + i * 135.0, 220.0, 120.0, 160.0) for i in range(n_boxes)]
    cards: list[QRectF] = []
    for box in boxes:
        card = place_callout_card(
            box, 140.0, 36.0, min_y=0.0, max_y=800.0, max_x=1000.0, boxes=boxes, labels=cards
        )
        assert not any(card.intersects(c) for c in cards)
        assert not any(card.intersects(b) for b in boxes)
        cards.append(card)
