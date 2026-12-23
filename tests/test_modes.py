"""Unit tests for workspace modes, cross-sheet tracing, search, and OCR engine hook."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from panelcad.api.session import Session
from panelcad.core.modes import (
    DEFAULT_MODE,
    MODE_ORDER,
    MODE_SPECS,
    ModeController,
    WorkspaceMode,
    normalize_mode,
)
from panelcad.core.troubleshoot_trace import (
    search_project,
    trace_component,
    trace_net,
    trace_plc_point,
    trace_target,
)
from panelcad.examples.plc_io import build_plc_motor_io
from panelcad.ocr.backend import (
    active_backend,
    normalize_backend,
    ocr_scope,
    register_ocr_engine,
    registered_ocr_engines,
    tesseract_required,
    unregister_ocr_engine,
)
from panelcad.ocr.dispatch import get_engine, image_to_data, image_to_string
from panelcad.ocr.types import OcrSpan

ROOT = Path(__file__).resolve().parents[1]
SEAL = ROOT / "examples" / "xref_nema_seal_in.pcad.yaml"
DOL = ROOT / "examples" / "dol_starter.pcad.yaml"


def test_mode_enum_specs_and_normalize() -> None:
    assert DEFAULT_MODE is WorkspaceMode.BUILD
    assert MODE_ORDER == (
        WorkspaceMode.BUILD,
        WorkspaceMode.CAPTURE,
        WorkspaceMode.TROUBLESHOOT,
    )
    assert MODE_SPECS[WorkspaceMode.BUILD].read_only is False
    assert MODE_SPECS[WorkspaceMode.CAPTURE].read_only is False
    assert MODE_SPECS[WorkspaceMode.TROUBLESHOOT].read_only is True
    assert normalize_mode("build") is WorkspaceMode.BUILD
    assert normalize_mode("CAPTURE") is WorkspaceMode.CAPTURE
    assert normalize_mode(WorkspaceMode.TROUBLESHOOT) is WorkspaceMode.TROUBLESHOOT
    with pytest.raises(ValueError, match="Unknown workspace mode"):
        normalize_mode("design")


def test_mode_controller_notifications_and_unsubscribe() -> None:
    ctrl = ModeController()
    seen: list[tuple[WorkspaceMode, WorkspaceMode]] = []

    def listener(old: WorkspaceMode, new: WorkspaceMode) -> None:
        seen.append((old, new))

    ctrl.subscribe(listener)
    assert ctrl.mode is WorkspaceMode.BUILD
    assert ctrl.is_read_only is False
    assert ctrl.set_mode("build") is False
    assert seen == []

    assert ctrl.set_mode("capture") is True
    assert ctrl.mode is WorkspaceMode.CAPTURE
    assert ctrl.set_mode(WorkspaceMode.TROUBLESHOOT) is True
    assert ctrl.is_read_only is True
    assert seen == [
        (WorkspaceMode.BUILD, WorkspaceMode.CAPTURE),
        (WorkspaceMode.CAPTURE, WorkspaceMode.TROUBLESHOOT),
    ]

    ctrl.unsubscribe(listener)
    assert ctrl.set_mode("build") is True
    assert len(seen) == 2


def test_trace_wire_and_component_on_seal_in() -> None:
    session = Session.open(SEAL)
    wire_res = trace_net(session.project, session.catalog, wire_number="103")
    assert wire_res["kind"] == "wire"
    assert "103" in wire_res["wire_numbers"]
    assert wire_res["devices"]
    assert wire_res["endpoints"]
    assert wire_res["cross_refs"]
    assert wire_res["from_to"]
    assert wire_res["highlight"]["sheet"] == ""
    assert "103" in wire_res["highlight"]["wires"]

    comp_res = trace_component(session.project, session.catalog, "M1")
    assert comp_res["kind"] == "component"
    assert "M1" in comp_res["devices"]
    assert comp_res["cross_refs"]
    assert comp_res["checklist"] is not None
    assert comp_res["checklist"]["checks"]


def test_trace_net_follows_offpage_dest_and_feedthrough_terminal() -> None:
    session = Session.create("Cross Sheet Trace")
    s1 = session.sheet()
    s1.title = "Page 1"
    s2 = session.add_sheet("s2", title="Page 2", kind="schematic")

    # Sheet 1: PB1.2 -> XT1.1 (feedthrough) -> XT1.2 -> OP1.1 (offpage -> OP2.1)
    session.set_active_sheet(s1.id)
    pb1 = session.place("nema.operators.pb_no", x=40, y=40, ref="PB1")
    xt1 = session.place("iec.terminals.x_2p5", x=90, y=40, ref="X1-1")
    op1 = session.place("iec.connection.offpage", x=140, y=40, ref="OP1")
    xt1.properties["strip"] = "X1"
    xt1.properties["terminal"] = "1"
    op1.properties["dest_sheet"] = s2.id
    op1.properties["dest_ref"] = "OP2"
    op1.properties["dest_pin"] = "1"

    pb_pins = [p.id for p in session.catalog.get(pb1.library_id).pins]
    xt_pins = [p.id for p in session.catalog.get(xt1.library_id).pins]
    op1_pins = [p.id for p in session.catalog.get(op1.library_id).pins]
    session.wire(f"PB1.{pb_pins[-1]}", f"X1-1.{xt_pins[0]}", number="101")
    session.wire(f"X1-1.{xt_pins[-1]}", f"OP1.{op1_pins[0]}", number="101")

    # Sheet 2: OP2.1 -> K1.A1
    session.set_active_sheet(s2.id)
    op2 = session.place("iec.connection.offpage", x=40, y=40, ref="OP2")
    op2.properties["link"] = "RUN_CMD"
    k1 = session.place("iec.contactors.coil", x=110, y=40, ref="K1")
    op1.properties["link"] = "RUN_CMD"
    op2_pins = [p.id for p in session.catalog.get(op2.library_id).pins]
    k1_pins = [p.id for p in session.catalog.get(k1.library_id).pins]
    session.wire(f"OP2.{op2_pins[0]}", f"K1.{k1_pins[0]}", number="101")

    result = trace_net(session.project, session.catalog, endpoint=f"PB1.{pb_pins[-1]}", sheet_id=s1.id)
    sheet_ids = {row["id"] for row in result["sheets"]}
    assert {s1.id, s2.id} <= sheet_ids
    assert "PB1" in result["devices"]
    assert "K1" in result["devices"]
    assert "X1-1" in result["devices"]
    assert result["highlight"]["sheet"] == ""

    term_result = trace_target(session.project, session.catalog, "terminal", "X1-1", sheet_id=s1.id)
    assert term_result["kind"] == "terminal"
    assert "PB1" in term_result["devices"]
    assert "K1" in term_result["devices"]


def test_trace_net_follows_shared_offpage_link_only() -> None:
    session = Session.create("Link Only Trace")
    s1 = session.sheet()
    s2 = session.add_sheet("s2", title="Page 2", kind="schematic")

    session.set_active_sheet(s1.id)
    pb = session.place("nema.operators.pb_no", x=40, y=40, ref="PB1")
    op1 = session.place("iec.connection.offpage", x=110, y=40, ref="OPA")
    op1.properties["link"] = "SHARED_LINK"
    pb_pin = session.catalog.get(pb.library_id).pins[-1].id
    op1_pin = session.catalog.get(op1.library_id).pins[0].id
    session.wire(f"PB1.{pb_pin}", f"OPA.{op1_pin}", number="201")

    session.set_active_sheet(s2.id)
    op2 = session.place("iec.connection.offpage", x=40, y=40, ref="OPB")
    op2.properties["link"] = "SHARED_LINK"
    lamp = session.place("iec.operators.pilot_light", x=110, y=40, ref="H1")
    op2_pin = session.catalog.get(op2.library_id).pins[0].id
    lamp_pin = session.catalog.get(lamp.library_id).pins[0].id
    session.wire(f"OPB.{op2_pin}", f"H1.{lamp_pin}", number="202")

    res = trace_net(session.project, session.catalog, wire_number="201")
    assert {row["id"] for row in res["sheets"]} >= {s1.id, s2.id}
    assert "PB1" in res["devices"]
    assert "H1" in res["devices"]
    assert {"201", "202"} <= set(res["wire_numbers"])


def test_search_project_and_plc_point_trace() -> None:
    seal = Session.open(SEAL)
    wire_hits = search_project(seal.project, seal.catalog, "103")
    assert wire_hits
    assert wire_hits[0]["kind"] == "wire_number"
    assert wire_hits[0]["target"] == "103"

    tag_hits = search_project(seal.project, seal.catalog, "M1")
    assert tag_hits
    assert any(hit["kind"] == "component" and hit["target"] == "M1" for hit in tag_hits)

    plc_session = build_plc_motor_io()
    from panelcad.core.troubleshoot import build_graph

    io_rows = build_graph(plc_session.project, plc_session.catalog).io
    assert io_rows
    addr = io_rows[0]["address"]
    plc_hits = search_project(plc_session.project, plc_session.catalog, addr)
    assert any(hit["kind"] == "plc" and hit["target"] == addr for hit in plc_hits)

    traced = trace_plc_point(plc_session.project, plc_session.catalog, addr)
    assert traced["kind"] == "plc"
    assert traced["plc_io"]
    assert traced["highlight"]["devices"]


def test_ocr_registration_hook_and_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    class StubOcr:
        name = "stub_partner"

        def available(self) -> bool:
            return True

        def recognize(
            self,
            image: np.ndarray,
            *,
            psm: int = 6,
            whitelist: str | None = None,
            rotations: tuple[int, ...] = (0,),
        ) -> list[OcrSpan]:
            del image, psm, whitelist, rotations
            return [
                OcrSpan(
                    text="K42",
                    left=5,
                    top=6,
                    width=20,
                    height=12,
                    confidence=0.91,
                    rotation=0,
                    source=self.name,
                )
            ]

    monkeypatch.delenv("PANELCAD_OCR_BACKEND", raising=False)
    assert active_backend() == "electrical"
    assert "electrical" in registered_ocr_engines()
    assert "tesseract" in registered_ocr_engines()

    with pytest.raises(ValueError, match="built-in"):
        register_ocr_engine("electrical", StubOcr)
    with pytest.raises(ValueError, match="built-in"):
        unregister_ocr_engine("tesseract")

    registered = register_ocr_engine("stub_partner", StubOcr, aliases=("stubocr",))
    try:
        assert registered == "stub_partner"
        assert "stub_partner" in registered_ocr_engines()
        assert normalize_backend("stubocr") == "stub_partner"

        with pytest.raises(ValueError, match="already registered"):
            register_ocr_engine("stub_partner", StubOcr)
        assert register_ocr_engine("stub_partner", StubOcr, overwrite=True) == "stub_partner"

        img = np.full((32, 64, 3), 255, dtype=np.uint8)
        monkeypatch.setenv("PANELCAD_OCR_BACKEND", "stub_partner")
        assert active_backend() == "stub_partner"
        assert tesseract_required() is False
        assert get_engine().name == "stub_partner"

        data = image_to_data(img, config="--psm 7")
        assert data["text"] == ["K42"]
        assert data["conf"] == [91.0]
        assert data["left"] == [5]
        assert image_to_string(img, config="--psm 8") == "K42"

        with ocr_scope("electrical"):
            assert active_backend() == "electrical"
            assert get_engine().name == "electrical"
        assert active_backend() == "stub_partner"
    finally:
        assert unregister_ocr_engine("stub_partner") is True
        assert unregister_ocr_engine("stub_partner") is False
    monkeypatch.delenv("PANELCAD_OCR_BACKEND", raising=False)
    assert active_backend() == "electrical"
    assert "stub_partner" not in registered_ocr_engines()
    with pytest.raises(ValueError, match="electrical"):
        normalize_backend("stub_partner")


def test_trace_on_dol_starter() -> None:
    dol = Session.open(DOL)
    res = trace_component(dol.project, dol.catalog, "M1")
    assert "M1" in res["devices"]
    assert res["cross_refs"]


def test_troubleshoot_cross_refs_deduplicate_same_sheet_zone_and_keep_distinct_locations() -> None:
    seal = Session.open(SEAL)
    res = trace_component(seal.project, seal.catalog, "M1")
    xrefs = res["cross_refs"]

    # M1 at control 1-A12 should appear once (not twice as coil + contactor)
    m1_a12 = [
        row
        for row in xrefs
        if row.get("ref") == "M1" and row.get("sheet") == "control" and row.get("page_zone") == "1-A12"
    ]
    assert len(m1_a12) == 1
    assert m1_a12[0]["element"] == "coil"

    # No duplicate (ref, sheet, page_zone) entries anywhere in cross_refs
    keys = [
        (row.get("ref"), row.get("sheet"), row.get("page_zone") or row.get("zone"))
        for row in xrefs
    ]
    assert len(keys) == len(set(keys))

    # Separate contacts at different zones still list separately
    m1_refs = {row.get("ref") for row in xrefs if row.get("device") == "M1"}
    assert {"M1", "M1-13", "M1-23"} <= m1_refs

    # Same device tag across genuinely different sheets/zones (DOL K1 on power + control) stays separate
    dol = Session.open(DOL)
    k1_res = trace_component(dol.project, dol.catalog, "K1")
    k1_rows = [row for row in k1_res["cross_refs"] if row.get("ref") == "K1"]
    k1_locations = {(row.get("sheet"), row.get("page_zone")) for row in k1_rows}
    assert len(k1_rows) == len(k1_locations)
    assert len(k1_locations) >= 2


def test_capture_ocr_bridge_reads_scan_fixture_and_photo_crop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cv2

    from panelcad.importer.capture_ocr import capture_read_crop, capture_read_page
    from panelcad.ocr import to_ocr_spans

    scan_fixture = ROOT / "tests" / "fixtures" / "scan_ladder" / "schematic" / "clean_300.png"
    if not scan_fixture.is_file():
        pytest.skip(f"scan fixture missing: {scan_fixture}")

    monkeypatch.delenv("PANELCAD_OCR_BACKEND", raising=False)
    assert active_backend() == "electrical"

    # Full-page Capture read on real scan fixture via panelcad.ocr.capture.read_capture_page
    page_read = capture_read_page(scan_fixture, page_kind="schematic")
    assert page_read.result.spans
    assert len(page_read.ocr_spans) == len(page_read.result.spans)
    assert list(page_read.ocr_spans) == to_ocr_spans(page_read.result.spans)
    assert all(span.rotation_deg in {0, 90, 180, 270} for span in page_read.result.spans)
    assert all(
        ocr_s.rotation == cap_s.rotation_deg
        for ocr_s, cap_s in zip(page_read.ocr_spans, page_read.result.spans, strict=True)
    )
    assert sum(page_read.rotation_counts.values()) == len(page_read.result.spans)
    assert page_read.result.backend in {"electrical", "tesseract"}
    review_items = page_read.to_review_items(source_path=str(scan_fixture))
    assert len(review_items) == len(page_read.result.spans)
    assert all("rotation_deg" in item["payload"] for item in review_items)

    # Photo-crop read (upright + 90-degree rotated) via panelcad.ocr.capture.read_photo_crop
    crop_img = np.full((60, 140, 3), 255, dtype=np.uint8)
    cv2.putText(crop_img, "K1", (16, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 2)
    turned = cv2.rotate(crop_img, cv2.ROTATE_90_CLOCKWISE)
    crop_read = capture_read_crop(turned, kind="device_tag", deskew=False)
    assert crop_read.result.spans
    assert list(crop_read.ocr_spans) == to_ocr_spans(crop_read.result.spans)
    assert all(span.rotation_deg in {0, 90, 180, 270} for span in crop_read.result.spans)

    # Custom registered OCR engine still hooks cleanly into Capture OCR when selected
    class CaptureStubEngine:
        name = "capture_stub"

        def available(self) -> bool:
            return True

        def recognize(
            self,
            image: np.ndarray,
            *,
            psm: int = 6,
            whitelist: str | None = None,
            rotations: tuple[int, ...] = (0,),
        ) -> list[OcrSpan]:
            del image, psm, whitelist, rotations
            return [OcrSpan("TB1", 4, 6, 30, 14, 0.94, rotation=90, source=self.name)]

    register_ocr_engine("capture_stub", CaptureStubEngine)
    try:
        monkeypatch.setenv("PANELCAD_OCR_BACKEND", "capture_stub")
        custom_read = capture_read_crop(crop_img, kind="terminal_label", deskew=False)
        assert custom_read.result.backend == "capture_stub"
        assert custom_read.result.spans[0].text == "TB1"
        assert custom_read.result.spans[0].rotation_deg == 90
        assert custom_read.ocr_spans[0].rotation == 90
    finally:
        unregister_ocr_engine("capture_stub")
