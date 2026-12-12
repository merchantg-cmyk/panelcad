"""Tests for CheckSpec extraction, lens profile validation, and tap validation."""

from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import ezdxf
import numpy as np
import pytest

from panelcad.api.session import Session
from panelcad.camera_check.lens import (
    load_lens_profile,
    undistort_image,
    undistort_point,
    validate_lens_profile,
)
from panelcad.camera_check.models import (
    CORNER_KEYS,
    DEFAULT_HOLE_DIA_MM,
    DEFAULT_HOLE_INSET_MM,
    LENS_SCHEMA,
    Tap,
)
from panelcad.camera_check.register import parse_taps, validate_taps_geometry
from panelcad.camera_check.service import run_camera_check
from panelcad.camera_check.source import StillImageSource
from panelcad.camera_check.spec import build_check_spec, check_spec_to_dict
from panelcad.core.layout import backplate_sheet_bounds
from panelcad.core.models import Project, Sheet
from panelcad.render.dxf import sheet_to_dxf
from tests.camera_check_synth import build_synthetic_panel_session


def _valid_lens_dict() -> dict[str, object]:
    return {
        "schema": LENS_SCHEMA,
        "name": "bench_cam",
        "image_size": [640, 480],
        "K": [
            [550.0, 0.0, 320.0],
            [0.0, 550.0, 240.0],
            [0.0, 0.0, 1.0],
        ],
        "dist": [-0.12, 0.02, 0.0, 0.0, 0.0],
    }


def _valid_taps() -> list[dict[str, object]]:
    return [
        {"corner": "TL", "kind": "hole", "x_px": 200.0, "y_px": 150.0},
        {"corner": "TR", "kind": "hole", "x_px": 1800.0, "y_px": 170.0},
        {"corner": "BR", "kind": "hole", "x_px": 1850.0, "y_px": 1400.0},
        {"corner": "BL", "kind": "hole", "x_px": 180.0, "y_px": 1380.0},
    ]


def test_check_spec_hole_patterns_and_determinism() -> None:
    session = build_synthetic_panel_session()

    default_spec = build_check_spec(session, "panel-1")
    assert default_spec.plate_width_mm == pytest.approx(800.0)
    assert default_spec.plate_height_mm == pytest.approx(600.0)
    assert default_spec.hole_inset_mm == pytest.approx(DEFAULT_HOLE_INSET_MM)
    assert default_spec.hole_dia_mm == pytest.approx(DEFAULT_HOLE_DIA_MM)
    assert default_spec.hole_inset_mm == pytest.approx(21.46)
    assert default_spec.hole_dia_mm == pytest.approx(19.05)

    expected_default = {
        "TL": (21.46, 21.46),
        "TR": (800.0 - 21.46, 21.46),
        "BR": (800.0 - 21.46, 600.0 - 21.46),
        "BL": (21.46, 600.0 - 21.46),
    }
    assert [h.corner for h in default_spec.corner_holes] == list(CORNER_KEYS)
    for hole in default_spec.corner_holes:
        ex, ey = expected_default[hole.corner]
        assert hole.x_mm == pytest.approx(ex)
        assert hole.y_mm == pytest.approx(ey)
        assert hole.dia_mm == pytest.approx(19.05)

    repeat_spec = build_check_spec(session, "panel-1")
    assert len(default_spec.sha256) == 64
    assert default_spec.sha256 == repeat_spec.sha256
    assert check_spec_to_dict(default_spec)["sha256"] == default_spec.sha256

    custom_spec = build_check_spec(
        session,
        "panel-1",
        hole_inset_mm=25.0,
        hole_dia_mm=16.0,
        stage="after",
    )
    assert custom_spec.stage == "after"
    assert custom_spec.hole_inset_mm == pytest.approx(25.0)
    assert custom_spec.hole_dia_mm == pytest.approx(16.0)
    assert custom_spec.sha256 != default_spec.sha256

    expected_custom = {
        "TL": (25.0, 25.0),
        "TR": (775.0, 25.0),
        "BR": (775.0, 575.0),
        "BL": (25.0, 575.0),
    }
    for hole in custom_spec.corner_holes:
        ex, ey = expected_custom[hole.corner]
        assert hole.x_mm == pytest.approx(ex)
        assert hole.y_mm == pytest.approx(ey)
        assert hole.dia_mm == pytest.approx(16.0)


def test_check_spec_matches_dxf_devices_true_mm(tmp_path: Path) -> None:
    session = build_synthetic_panel_session()
    sheet = session.sheet("panel-1")
    enc = sheet.enclosure
    assert enc is not None
    assert enc.draw_scale == pytest.approx(0.5)

    spec = build_check_spec(session, "panel-1")
    assert spec.plate_width_mm == pytest.approx(800.0)
    assert spec.plate_height_mm == pytest.approx(600.0)

    dxf_path = tmp_path / "panel.dxf"
    sheet_to_dxf(dxf_path, sheet, session.catalog, session.project)
    doc = ezdxf.readfile(dxf_path)

    bp_left, bp_top, _, _ = backplate_sheet_bounds(enc)
    subpanel_left_mm = (bp_left - float(enc.x)) / float(enc.draw_scale)
    subpanel_top_mm = (bp_top - float(enc.y)) / float(enc.draw_scale)
    flip_height = float(enc.height_mm)

    dxf_rects: list[tuple[float, float, float, float]] = []
    for entity in doc.modelspace():
        if entity.dxf.layer != "DEVICES" or entity.dxftype() != "LWPOLYLINE":
            continue
        pts = list(entity.get_points("xy"))
        if len(pts) != 4:
            continue
        sub_pts = [
            (float(px) - subpanel_left_mm, (flip_height - float(py)) - subpanel_top_mm)
            for px, py in pts
        ]
        xs = [pt[0] for pt in sub_pts]
        ys = [pt[1] for pt in sub_pts]
        dxf_rects.append((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)))

    assert len(dxf_rects) == len(spec.devices)
    for dev, dxf_rect in zip(spec.devices, dxf_rects):
        assert dev.x_mm == pytest.approx(dxf_rect[0], abs=1e-6)
        assert dev.y_mm == pytest.approx(dxf_rect[1], abs=1e-6)
        assert dev.width_mm == pytest.approx(dxf_rect[2], abs=1e-6)
        assert dev.height_mm == pytest.approx(dxf_rect[3], abs=1e-6)


def test_check_spec_excludes_unready_and_door_devices_and_includes_rails_ducts() -> None:
    session = build_synthetic_panel_session(include_unready=True)
    spec = build_check_spec(session, "panel-1")

    device_refs = {d.ref for d in spec.devices}
    assert "U_GEN" not in device_refs
    assert "PB_DOOR" not in device_refs

    excluded_by_ref = {e.ref: e.reason for e in spec.excluded}
    assert excluded_by_ref["U_GEN"] == "not_layout_ready"
    assert excluded_by_ref["PB_DOOR"] == "mount_door"

    rail_ids = {r.id for r in spec.rails}
    duct_ids = {d.id for d in spec.ducts}
    assert rail_ids == {"rail-1", "rail-2"}
    assert duct_ids == {"duct-top", "duct-bot", "duct-left", "duct-right", "duct-mid"}
    assert all(r.kind == "rail" and r.width_mm > 0.0 and r.height_mm > 0.0 for r in spec.rails)
    assert all(d.kind == "duct" and d.width_mm > 0.0 and d.height_mm > 0.0 for d in spec.ducts)


def test_check_spec_rejects_invalid_inputs() -> None:
    session = build_synthetic_panel_session()

    for bad_stage in ("", "during", "middle", "unknown"):
        with pytest.raises(ValueError):
            build_check_spec(session, "panel-1", stage=bad_stage)

    for bad_inset in (0.0, -5.0, float("nan"), float("inf"), True, 300.0):
        with pytest.raises(ValueError):
            build_check_spec(session, "panel-1", hole_inset_mm=bad_inset)  # type: ignore[arg-type]

    for bad_dia in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            build_check_spec(session, "panel-1", hole_dia_mm=bad_dia)  # type: ignore[arg-type]

    with pytest.raises(KeyError):
        build_check_spec(session, "missing-sheet")

    sch_sheet = Sheet(id="sch-1", title="Schematic", kind="schematic")
    no_enc_layout = Sheet(
        id="lay-no-enc",
        title="No Enclosure",
        kind="panel_layout",
        enclosure=None,
    )
    bad_session = Session(Project(name="Bad", sheets=[sch_sheet, no_enc_layout]))
    with pytest.raises(ValueError):
        build_check_spec(bad_session, "sch-1")
    with pytest.raises(ValueError):
        build_check_spec(bad_session, "lay-no-enc")


def test_lens_profile_load_and_undistort(tmp_path: Path) -> None:
    payload = _valid_lens_dict()
    profile_path = tmp_path / "lens.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    profile = load_lens_profile(profile_path)
    assert profile.schema == LENS_SCHEMA
    assert profile.image_size == (640, 480)
    assert profile.name == "bench_cam"
    assert profile.dist == pytest.approx([-0.12, 0.02, 0.0, 0.0, 0.0])

    img = np.full((480, 640, 3), 180, dtype=np.uint8)
    cv2.rectangle(img, (120, 90), (520, 390), (30, 40, 50), 3)
    undistorted = undistort_image(img, profile)
    assert undistorted.shape == img.shape
    assert undistorted.dtype == np.uint8

    cx, cy = undistort_point(320.0, 240.0, profile)
    assert cx == pytest.approx(320.0, abs=1e-4)
    assert cy == pytest.approx(240.0, abs=1e-4)

    ux, uy = undistort_point(500.0, 360.0, profile)
    assert math.isfinite(ux) and math.isfinite(uy)
    assert math.hypot(ux - 320.0, uy - 240.0) > math.hypot(500.0 - 320.0, 360.0 - 240.0)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update({"schema": "other.lens/1"}),
        lambda d: d.pop("schema"),
        lambda d: d.update({"image_size": [-640, 480]}),
        lambda d: d.update({"image_size": [640.0, 480]}),
        lambda d: d.update({"image_size": [True, 480]}),
        lambda d: d.update({"image_size": [640]}),
        lambda d: d.update({"image_size": [640, 480, 3]}),
        lambda d: d.update({"K": [[550.0, 0.0, 320.0], [0.0, 550.0, 240.0]]}),
        lambda d: d.update({"K": [[550.0, 0.0], [0.0, 550.0], [0.0, 0.0, 1.0]]}),
        lambda d: d.update({"K": [[0.0, 0.0, 320.0], [0.0, 550.0, 240.0], [0.0, 0.0, 1.0]]}),
        lambda d: d.update({"K": [[550.0, 0.0, 320.0], [0.0, -5.0, 240.0], [0.0, 0.0, 1.0]]}),
        lambda d: d.update({"K": [[550.0, 0.0, 320.0], [0.0, 550.0, 240.0], [0.0, 0.0, 2.0]]}),
        lambda d: d.update({"K": [[550.0, 0.0, 320.0], [0.0, 550.0, 240.0], [0.01, 0.0, 1.0]]}),
        lambda d: d.update({"K": [[550.0, 0.0, 320.0], [0.0, 550.0, 240.0], [0.0, 0.01, 1.0]]}),
        lambda d: d.update({"dist": [-0.1, float("nan"), 0.0, 0.0, 0.0]}),
        lambda d: d.update({"dist": [-0.1, float("inf"), 0.0, 0.0, 0.0]}),
        lambda d: d.update({"dist": [-0.1, 0.0, 0.0]}),
    ],
)
def test_lens_profile_rejects_invalid_fields(mutator: object) -> None:
    data = _valid_lens_dict()
    mutator(data)  # type: ignore[operator]
    with pytest.raises(ValueError):
        validate_lens_profile(data)


def test_lens_profile_load_errors_and_image_dimension_mismatch(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_lens_profile(tmp_path / "does_not_exist.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_lens_profile(bad_json)

    profile = validate_lens_profile(_valid_lens_dict())
    wrong_shape_img = np.zeros((400, 640, 3), dtype=np.uint8)
    with pytest.raises(ValueError):
        undistort_image(wrong_shape_img, profile)


def test_tap_validation_rejects_bad_inputs_and_geometry(tmp_path: Path) -> None:
    taps_4 = _valid_taps()
    parsed = parse_taps(taps_4)
    assert [t.corner for t in parsed] == ["TL", "TR", "BR", "BL"]
    validated = validate_taps_geometry(parsed, 2400, 1800)
    assert len(validated) == 4

    # Fewer than 4 points
    with pytest.raises(ValueError):
        parse_taps(taps_4[:3])

    # Duplicate corner
    dup_taps = list(taps_4[:3]) + [{"corner": "TL", "kind": "hole", "x_px": 190.0, "y_px": 1400.0}]
    with pytest.raises(ValueError):
        parse_taps(dup_taps)

    # Unknown corner
    bad_corner = list(taps_4[:3]) + [
        {"corner": "CENTER", "kind": "hole", "x_px": 900.0, "y_px": 800.0}
    ]
    with pytest.raises(ValueError):
        parse_taps(bad_corner)

    # Unknown kind
    bad_kind = list(taps_4[:3]) + [
        {"corner": "BL", "kind": "fiducial", "x_px": 180.0, "y_px": 1380.0}
    ]
    with pytest.raises(ValueError):
        parse_taps(bad_kind)

    # Non-convex quad (BR pulled inside triangle TL-TR-BL)
    non_convex = [
        Tap("TL", "hole", 200.0, 200.0),
        Tap("TR", "hole", 1800.0, 200.0),
        Tap("BR", "hole", 450.0, 450.0),
        Tap("BL", "hole", 200.0, 1400.0),
    ]
    with pytest.raises(ValueError):
        validate_taps_geometry(non_convex, 2400, 1800)

    # Crossing edges (bowtie: BR and BL swapped)
    crossing = [
        Tap("TL", "hole", 200.0, 200.0),
        Tap("TR", "hole", 1800.0, 200.0),
        Tap("BR", "hole", 200.0, 1400.0),
        Tap("BL", "hole", 1800.0, 1400.0),
    ]
    with pytest.raises(ValueError):
        validate_taps_geometry(crossing, 2400, 1800)

    # Wrong corner order (swapped TL and TR)
    swapped_tl_tr = [
        Tap("TL", "hole", 1800.0, 200.0),
        Tap("TR", "hole", 200.0, 200.0),
        Tap("BR", "hole", 1800.0, 1400.0),
        Tap("BL", "hole", 200.0, 1400.0),
    ]
    with pytest.raises(ValueError):
        validate_taps_geometry(swapped_tl_tr, 2400, 1800)

    # Outside photo bounds
    out_of_bounds = [
        Tap("TL", "hole", -25.0, 200.0),
        Tap("TR", "hole", 1800.0, 200.0),
        Tap("BR", "hole", 1800.0, 1400.0),
        Tap("BL", "hole", 200.0, 1400.0),
    ]
    with pytest.raises(ValueError):
        validate_taps_geometry(out_of_bounds, 2400, 1800)

    # End-to-end run_camera_check refuses bad taps without guessing
    session = build_synthetic_panel_session()
    photo_path = tmp_path / "blank.png"
    cv2.imwrite(str(photo_path), np.full((1800, 2400, 3), 128, dtype=np.uint8))
    source = StillImageSource(photo_path)
    for invalid_taps in (taps_4[:3], swapped_tl_tr, out_of_bounds):
        with pytest.raises(ValueError):
            run_camera_check(session, "panel-1", source, taps=invalid_taps)
