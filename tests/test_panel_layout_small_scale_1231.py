"""Regression tests for small component and enclosure drawing scales."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import ezdxf
import pytest

from panelcad import Session
from panelcad.core.checks import run_checks
from panelcad.core.geometry import Page
from panelcad.core.layout import (
    backplate_sheet_bounds,
    body_inside,
    fit_standard_enclosure_scale,
    footprint_overlaps_tray,
    footprint_size,
    rects_overlap,
    sits_fully_on_a_rail,
)
from panelcad.core.models import (
    MAX_COMPONENT_SCALE,
    MIN_COMPONENT_SCALE,
    Component,
    Sheet,
    clamp_component_scale,
)
from panelcad.library.enclosures import load_enclosures
from panelcad.library.panel import apply_confirmed_envelope, display_footprint_size
from panelcad.render.titleblock import working_rect

SMALL_VALID_SCALES = (
    0.125,
    0.10,
    259.0 / 3000.0,
    0.05,
    259.0 / 6000.0,
    MIN_COMPONENT_SCALE,
)

DEGENERATE_SCALES: tuple[Any, ...] = (
    0,
    0.0,
    -0.0,
    -0.15,
    -100.0,
    None,
    "not-a-number",
    "",
    True,
    False,
    float("nan"),
    float("inf"),
    float("-inf"),
)


@pytest.mark.parametrize("scale", SMALL_VALID_SCALES)
def test_visual_scale_preserves_small_valid_draw_scales(scale: float) -> None:
    comp = Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=0.0, y=0.0, scale=scale)
    assert comp.visual_scale() == pytest.approx(scale)
    assert clamp_component_scale(scale) == pytest.approx(scale)


@pytest.mark.parametrize("tiny_scale", (1e-6, 0.001, 0.01, MIN_COMPONENT_SCALE - 1e-4))
def test_visual_scale_clamps_positive_values_below_minimum_bound(tiny_scale: float) -> None:
    comp = Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=0.0, y=0.0, scale=tiny_scale)
    assert comp.visual_scale() == pytest.approx(MIN_COMPONENT_SCALE)
    assert clamp_component_scale(tiny_scale) == pytest.approx(MIN_COMPONENT_SCALE)


@pytest.mark.parametrize("scale", SMALL_VALID_SCALES)
def test_footprint_size_keeps_true_dimensions_at_small_scales(scale: float) -> None:
    session = Session.create("FootprintScale")
    device = session.catalog.get("iec.contactors.ac3_9a")
    comp = Component(id="K1", library_id=device.library_id, x=10.0, y=20.0, scale=scale)
    apply_confirmed_envelope(
        comp,
        width_mm=45.0,
        height_mm=100.0,
        depth_mm=70.0,
        mount="din_rail",
        confirmed_by="test",
    )
    drawn_w, drawn_h = footprint_size(device, comp)
    assert drawn_w == pytest.approx(45.0 * scale)
    assert drawn_h == pytest.approx(100.0 * scale)
    assert drawn_w / scale == pytest.approx(45.0)
    assert drawn_h / scale == pytest.approx(100.0)

    disp_w, disp_h = display_footprint_size(device, comp)
    assert disp_w / scale == pytest.approx(45.0)
    assert disp_h / scale == pytest.approx(100.0)


def test_session_set_scale_stores_small_valid_scales_and_roundtrips(tmp_path: Path) -> None:
    session = Session.create("SetScaleSmall")
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40.0, y=40.0)
    for scale in SMALL_VALID_SCALES:
        comp = session.set_scale("Q1", scale)
        assert comp.scale == pytest.approx(scale)
        assert comp.visual_scale() == pytest.approx(scale)

    clamped = session.set_scale("Q1", 0.005)
    assert clamped.scale == pytest.approx(MIN_COMPONENT_SCALE)
    assert clamped.visual_scale() == pytest.approx(MIN_COMPONENT_SCALE)

    session.set_scale("Q1", 0.10)
    path = tmp_path / "small_scale.pcad.yaml"
    session.save(path)
    reloaded = Session.open(path)
    assert reloaded.sheet().component("Q1").scale == pytest.approx(0.10)
    assert reloaded.sheet().component("Q1").visual_scale() == pytest.approx(0.10)


def test_canvas_apply_scale_keeps_small_valid_scales_offscreen_qt() -> None:
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from panelcad.gui.canvas import ComponentItem
    from panelcad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    session = Session.create("CanvasSmallScale")
    comp = session.place("iec.contactors.ac3_9a", ref="K1", x=40.0, y=40.0)
    apply_confirmed_envelope(
        comp,
        width_mm=45.0,
        height_mm=100.0,
        depth_mm=70.0,
        mount="din_rail",
        confirmed_by="test",
    )
    session.add_sheet("enclosure", title="Enclosure", kind="panel_layout")
    session.set_enclosure(width_mm=1800.0, height_mm=900.0, depth_mm=300.0, sheet_id="enclosure")
    result = session.layout_from_schematic(sheet_id="enclosure")
    assert result["unplaced"] == []
    session.set_active_sheet("enclosure")

    win = MainWindow(session)
    try:
        win.show()
        app.processEvents()
        item = next(
            entry
            for entry in win.canvas.scene.items()
            if isinstance(entry, ComponentItem) and entry.component_id == "K1"
        )
        assert item._scale == pytest.approx(0.125)
        assert item._w == pytest.approx(45.0 * 0.125)
        assert item._h == pytest.approx(100.0 * 0.125)

        for scale in SMALL_VALID_SCALES:
            item.apply_scale(scale)
            assert item._scale == pytest.approx(scale)
            assert item._w == pytest.approx(45.0 * scale)
            assert item._h == pytest.approx(100.0 * scale)

        item.apply_scale(0.086)
        item.commit_scale()
        assert session.sheet("enclosure").component("K1").scale == pytest.approx(0.086)

        item.resize_to_local(QPointF(0.0, 0.0))
        assert item._scale == pytest.approx(MIN_COMPONENT_SCALE)

        for bad in DEGENERATE_SCALES:
            item.apply_scale(bad)
            assert math.isfinite(item._scale)
            assert item._scale == pytest.approx(1.0)

        item.apply_scale(12.0)
        assert item._scale == pytest.approx(MAX_COMPONENT_SCALE)
    finally:
        win.close()
        app.processEvents()


@pytest.mark.parametrize("standard", ("IEC", "NEMA/ANSI"))
@pytest.mark.parametrize(
    ("width_mm", "height_mm", "expected_scale"),
    (
        (1800.0, 900.0, 0.125),
        (2400.0, 1200.0, 0.10),
        (3000.0, 1500.0, None),
    ),
)
def test_large_enclosure_panel_layout_places_modules_at_true_size(
    standard: str,
    width_mm: float,
    height_mm: float,
    expected_scale: float | None,
    tmp_path: Path,
) -> None:
    session = Session.create(f"LargePanel_{standard}_{int(width_mm)}x{int(height_mm)}")
    session.project.title_block.standard = standard
    if standard == "IEC":
        specs = (
            ("iec.breakers.mcb_3p_32a", "Q1"),
            ("iec.contactors.ac3_9a", "K1"),
            ("iec.relays.k_4co_24vdc", "K2"),
        )
    else:
        specs = (
            ("nema.breakers.mcb_3p_32a", "CB1"),
            ("nema.contactors.ac3_9a", "M1"),
            ("nema.contactors.coil", "CR1"),
        )

    for idx, (library_id, ref) in enumerate(specs):
        comp = session.place(library_id, ref=ref, x=40.0 + idx * 50.0, y=40.0)
        apply_confirmed_envelope(
            comp,
            width_mm=45.0,
            height_mm=100.0,
            depth_mm=70.0,
            mount="din_rail",
            confirmed_by="test",
        )

    session.add_sheet("enclosure", title="Enclosure", kind="panel_layout")
    session.set_enclosure(width_mm=width_mm, height_mm=height_mm, depth_mm=300.0, sheet_id="enclosure")
    result = session.layout_from_schematic(sheet_id="enclosure")

    assert result["unplaced"] == []
    assert result["din"] == len(specs)
    assert "layout_unplaced" not in session.project.properties

    sheet = session.sheet("enclosure")
    enc = sheet.enclosure
    assert enc is not None
    draw_scale = float(enc.draw_scale)
    if expected_scale is not None:
        assert draw_scale == pytest.approx(expected_scale)
    else:
        assert MIN_COMPONENT_SCALE <= draw_scale < 0.10

    plate = backplate_sheet_bounds(enc)
    placed_refs = {comp.id for comp in sheet.components}
    assert placed_refs == {ref for _lib, ref in specs}

    boxes: list[tuple[str, float, float, float, float]] = []
    for comp in sheet.components:
        device = session.catalog.get(comp.library_id)
        assert comp.scale == pytest.approx(draw_scale)
        assert comp.visual_scale() == pytest.approx(draw_scale)
        fw, fh = footprint_size(device, comp)
        assert fw / draw_scale == pytest.approx(45.0, abs=1e-6)
        assert fh / draw_scale == pytest.approx(100.0, abs=1e-6)
        assert body_inside(comp.x, comp.y, fw, fh, plate)
        assert not footprint_overlaps_tray(comp.x, comp.y, fw, fh, sheet.trays)
        assert sits_fully_on_a_rail(comp, device, sheet.rails)
        boxes.append((comp.id, comp.x, comp.y, fw, fh))

    for i, (aid, ax, ay, aw, ah) in enumerate(boxes):
        for bid, bx, by, bw, bh in boxes[i + 1 :]:
            assert not rects_overlap(ax, ay, aw, ah, bx, by, bw, bh), f"{aid} overlaps {bid}"

    layout_findings = [
        finding
        for finding in run_checks(session.project, session.catalog)
        if finding.sheet == "enclosure"
        and finding.check in {"device_overlap", "device_on_wire_duct", "device_off_din_rail", "panel_enclosure_tight"}
    ]
    assert layout_findings == []

    dxf_path = tmp_path / f"{standard.replace('/', '_')}_{int(width_mm)}x{int(height_mm)}.dxf"
    session.export_dxf(dxf_path, sheet_id="enclosure")
    doc = ezdxf.readfile(dxf_path)
    device_boxes: list[tuple[float, float]] = []
    for entity in doc.modelspace().query("LWPOLYLINE"):
        if entity.dxf.layer != "DEVICES":
            continue
        pts = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
        if len(pts) >= 4:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            device_boxes.append((max(xs) - min(xs), max(ys) - min(ys)))
    matching = [
        box
        for box in device_boxes
        if math.isclose(box[0], 45.0, abs_tol=0.1) and math.isclose(box[1], 100.0, abs_tol=0.1)
    ]
    assert len(matching) >= len(specs)


@pytest.mark.parametrize("bad_scale", DEGENERATE_SCALES)
def test_degenerate_and_invalid_scales_fall_back_safely(bad_scale: Any) -> None:
    comp = Component.model_construct(
        id="Q1",
        library_id="iec.breakers.mcb_3p_32a",
        x=0.0,
        y=0.0,
        scale=bad_scale,
    )
    resolved = comp.visual_scale()
    assert math.isfinite(resolved)
    assert resolved == pytest.approx(1.0)
    assert MIN_COMPONENT_SCALE <= resolved <= MAX_COMPONENT_SCALE

    session = Session.create("DegenerateScale")
    session.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40.0, y=40.0)
    updated = session.set_scale("Q1", bad_scale)
    assert math.isfinite(updated.scale)
    assert updated.scale == pytest.approx(1.0)
    assert updated.visual_scale() == pytest.approx(1.0)


@pytest.mark.parametrize("scale", (0.15, 0.20, 0.25, 0.5, 1.0, 1.5, 4.0, 8.0))
def test_normal_scales_at_or_above_015_unchanged(scale: float) -> None:
    comp = Component(id="S1", library_id="iec.operators.pb_no", x=0.0, y=0.0, scale=scale)
    assert comp.visual_scale() == pytest.approx(scale)

    session = Session.create("NormalScale")
    session.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0)
    updated = session.set_scale("S1", scale)
    assert updated.scale == pytest.approx(scale)
    assert updated.visual_scale() == pytest.approx(scale)


@pytest.mark.parametrize("high_scale", (8.01, 12.0, 999.0))
def test_upper_scale_clamp_preserved_at_8(high_scale: float) -> None:
    comp = Component(id="S1", library_id="iec.operators.pb_no", x=0.0, y=0.0, scale=high_scale)
    assert comp.visual_scale() == pytest.approx(MAX_COMPONENT_SCALE)

    session = Session.create("UpperScale")
    session.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0)
    updated = session.set_scale("S1", high_scale)
    assert updated.scale == pytest.approx(MAX_COMPONENT_SCALE)
    assert updated.visual_scale() == pytest.approx(MAX_COMPONENT_SCALE)


def test_builtin_and_large_enclosure_draw_scales_exceed_min_bound() -> None:
    catalog_boxes = load_enclosures().boxes
    test_dims = [(float(box.width_mm), float(box.height_mm)) for box in catalog_boxes]
    test_dims.extend([(1800.0, 900.0), (2400.0, 1200.0), (3000.0, 1500.0), (6000.0, 2400.0)])

    for size in ("A4", "LETTER", "A3", "TABLOID"):
        for orientation in ("portrait", "landscape"):
            sheet = Sheet(id="p", kind="panel_layout", page=Page(size=size, orientation=orientation))
            _wx, _wy, ww, wh = working_rect(sheet)
            avail_w = max(20.0, ww - 8.0)
            avail_h = max(20.0, wh - 12.0)
            for width_mm, height_mm in test_dims:
                draw_scale = fit_standard_enclosure_scale(width_mm, height_mm, avail_w, avail_h)
                assert draw_scale >= MIN_COMPONENT_SCALE, (
                    f"{size} {orientation} {width_mm}x{height_mm} -> {draw_scale}"
                )
                comp = Component(
                    id="Q1",
                    library_id="iec.breakers.mcb_3p_32a",
                    x=0.0,
                    y=0.0,
                    scale=draw_scale,
                )
                assert comp.visual_scale() == pytest.approx(draw_scale)
