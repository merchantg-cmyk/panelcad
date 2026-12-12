"""Tests for Camera Check registration, occlusion fallback, and lens distortion."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from panelcad.camera_check.lens import validate_lens_profile
from panelcad.camera_check.models import CORNER_KEYS, Tap
from panelcad.camera_check.register import register_auto, register_with_taps
from panelcad.camera_check.service import run_camera_check
from panelcad.camera_check.source import StillImageSource
from panelcad.camera_check.spec import build_check_spec
from tests.camera_check_synth import (
    build_synthetic_panel_session,
    measure_registration_error_mm,
    render_synthetic_photo,
)


def _jittered_hole_taps(
    holes_px_true: dict[str, list[float]],
    radius_px: float,
    seed: int,
) -> list[Tap]:
    rng = np.random.default_rng(seed)
    taps: list[Tap] = []
    for corner in CORNER_KEYS:
        angle = float(rng.uniform(0.0, 2.0 * math.pi))
        hx, hy = holes_px_true[corner]
        taps.append(
            Tap(
                corner=corner,
                kind="hole",
                x_px=float(hx + radius_px * math.cos(angle)),
                y_px=float(hy + radius_px * math.sin(angle)),
            )
        )
    return taps


@pytest.fixture(scope="module")
def synth_bundle(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("cam_reg")
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1")

    renders: dict[str, dict[str, Any]] = {}
    cases = (
        ("clean", None, 0.0),
        ("duct_full", "duct_full", 0.0),
        ("wires", "wires", 0.0),
        ("glare", "glare", 0.0),
        ("single_hole", "single_hole", 0.0),
        ("barrel_k1", None, -0.15),
    )
    for key, occlusion, k1 in cases:
        out_path = root / f"{key}.png"
        meta = render_synthetic_photo(
            spec,
            out_path,
            occlusion=occlusion,
            k1=k1,
            seed=42,
        )
        renders[key] = meta

    clean_auto_reg = register_auto(renders["clean"]["image_bgr"], spec)
    assert clean_auto_reg.ok is True

    return {
        "session": session,
        "spec": spec,
        "renders": renders,
        "clean_auto_reg": clean_auto_reg,
    }


@pytest.mark.parametrize(
    ("case_key", "expected_failed"),
    [
        ("duct_full", {"TL", "TR"}),
        ("wires", {"TL", "BL", "BR"}),
        ("glare", {"TR"}),
    ],
)
def test_occluded_holes_refused_by_auto_registration(
    synth_bundle: dict[str, Any],
    case_key: str,
    expected_failed: set[str],
) -> None:
    session = synth_bundle["session"]
    spec = synth_bundle["spec"]
    meta = synth_bundle["renders"][case_key]

    reg = register_auto(meta["image_bgr"], spec)
    assert reg.ok is False
    assert reg.homography_mm_to_px is None
    assert set(reg.failed_corners) == expected_failed

    result = run_camera_check(session, "panel-1", StillImageSource(Path(meta["out_path"])))
    assert result.verdict == "NOT_REGISTERED"
    assert result.registration.ok is False
    assert result.registration.homography_mm_to_px is None
    assert result.devices == []
    assert set(result.registration.failed_corners) == expected_failed


def test_duct_full_tap_fallback_snaps_visible_and_falls_back_occluded(
    synth_bundle: dict[str, Any],
) -> None:
    session = synth_bundle["session"]
    spec = synth_bundle["spec"]
    clean_auto_reg = synth_bundle["clean_auto_reg"]
    meta = synth_bundle["renders"]["duct_full"]

    jitter_5px = {
        "TL": (3.0, 4.0),
        "TR": (-3.0, 4.0),
        "BR": (-3.0, -4.0),
        "BL": (3.0, -4.0),
    }
    taps = [
        Tap(
            corner=corner,
            kind="hole",
            x_px=float(meta["holes_px_true"][corner][0] + jitter_5px[corner][0]),
            y_px=float(meta["holes_px_true"][corner][1] + jitter_5px[corner][1]),
        )
        for corner in CORNER_KEYS
    ]
    reg = register_with_taps(meta["image_bgr"], spec, taps)
    assert reg.ok is True
    assert reg.quality == "manual"
    assert reg.method == "tap_mixed"
    assert reg.homography_mm_to_px is not None
    assert reg.uncertainty_mm is not None
    assert clean_auto_reg.uncertainty_mm is not None
    assert reg.uncertainty_mm > clean_auto_reg.uncertainty_mm

    sources = {p.corner: p.source for p in reg.points}
    assert sources["TL"] == "tapped"
    assert sources["TR"] == "tapped"
    assert sources["BR"] == "snapped"
    assert sources["BL"] == "snapped"

    result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(Path(meta["out_path"])),
        taps=taps,
    )
    assert result.verdict == "PASS"
    assert result.registration.ok is True
    assert result.registration.quality == "manual"
    assert len(result.devices) == len(spec.devices)
    assert all(d.status == "OK" for d in result.devices)


def test_plate_corner_taps_all_and_mixed_provenance(
    synth_bundle: dict[str, Any],
) -> None:
    session = synth_bundle["session"]
    spec = synth_bundle["spec"]

    clean_meta = synth_bundle["renders"]["clean"]
    all_corner_taps = [
        Tap(
            corner=corner,
            kind="plate_corner",
            x_px=float(clean_meta["plate_corners_px_true"][corner][0]),
            y_px=float(clean_meta["plate_corners_px_true"][corner][1]),
        )
        for corner in CORNER_KEYS
    ]
    all_result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(Path(clean_meta["out_path"])),
        taps=all_corner_taps,
    )
    assert all_result.verdict == "PASS"
    assert all_result.registration.ok is True
    assert all_result.registration.quality == "manual"
    assert all_result.registration.method == "tap_manual"
    assert all(p.source == "plate_corner_tap" for p in all_result.registration.points)
    assert len(all_result.devices) == len(spec.devices)
    assert all(d.status == "OK" for d in all_result.devices)

    single_meta = synth_bundle["renders"]["single_hole"]
    hole_taps = {
        t.corner: t
        for t in _jittered_hole_taps(single_meta["holes_px_true"], radius_px=5.0, seed=202)
    }
    mixed_taps = [
        hole_taps["TL"],
        Tap(
            corner="TR",
            kind="plate_corner",
            x_px=float(single_meta["plate_corners_px_true"]["TR"][0]),
            y_px=float(single_meta["plate_corners_px_true"]["TR"][1]),
        ),
        hole_taps["BR"],
        hole_taps["BL"],
    ]
    mixed_result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(Path(single_meta["out_path"])),
        taps=mixed_taps,
    )
    assert mixed_result.verdict == "PASS"
    assert mixed_result.registration.ok is True
    assert mixed_result.registration.quality == "manual"
    assert mixed_result.registration.method == "tap_mixed"
    mixed_sources = {p.corner: p.source for p in mixed_result.registration.points}
    assert mixed_sources == {
        "TL": "snapped",
        "TR": "plate_corner_tap",
        "BR": "snapped",
        "BL": "snapped",
    }
    assert len(mixed_result.devices) == len(spec.devices)
    assert all(d.status == "OK" for d in mixed_result.devices)


def test_clean_photo_jittered_hole_taps_snap_to_auto_precision(
    synth_bundle: dict[str, Any],
) -> None:
    spec = synth_bundle["spec"]
    meta = synth_bundle["renders"]["clean"]

    taps = _jittered_hole_taps(meta["holes_px_true"], radius_px=6.0, seed=303)
    reg = register_with_taps(meta["image_bgr"], spec, taps)
    assert reg.ok is True
    assert reg.quality == "auto"
    assert reg.method == "tap_snap"
    assert reg.homography_mm_to_px is not None
    assert all(p.source == "snapped" for p in reg.points)

    err = measure_registration_error_mm(
        reg.homography_mm_to_px,
        meta["H_plate_mm_to_photo_px"],
        spec.plate_width_mm,
        spec.plate_height_mm,
    )
    assert err["mean_mm"] < 0.5


def test_exactly_three_usable_points_refused(synth_bundle: dict[str, Any]) -> None:
    session = synth_bundle["session"]
    spec = synth_bundle["spec"]
    meta = synth_bundle["renders"]["single_hole"]

    reg = register_auto(meta["image_bgr"], spec)
    assert reg.ok is False
    assert reg.failed_corners == ["TR"]
    assert reg.homography_mm_to_px is None

    result = run_camera_check(session, "panel-1", StillImageSource(Path(meta["out_path"])))
    assert result.verdict == "NOT_REGISTERED"
    assert result.registration.ok is False
    assert result.registration.failed_corners == ["TR"]
    assert result.registration.homography_mm_to_px is None

    three_taps = _jittered_hole_taps(meta["holes_px_true"], radius_px=4.0, seed=404)[:3]
    with pytest.raises(ValueError):
        register_with_taps(meta["image_bgr"], spec, three_taps)
    with pytest.raises(ValueError):
        run_camera_check(
            session,
            "panel-1",
            StillImageSource(Path(meta["out_path"])),
            taps=three_taps,
        )


def test_lens_distortion_requires_profile_for_accurate_registration(
    synth_bundle: dict[str, Any],
) -> None:
    session = synth_bundle["session"]
    spec = synth_bundle["spec"]
    meta = synth_bundle["renders"]["barrel_k1"]
    photo_path = Path(meta["out_path"])

    uncalibrated = run_camera_check(session, "panel-1", StillImageSource(photo_path))
    assert uncalibrated.lens_applied is False
    assert any(
        "lens" in w.lower() or "distortion" in w.lower() for w in uncalibrated.warnings
    )
    assert uncalibrated.registration.ok is True
    assert uncalibrated.registration.homography_mm_to_px is not None
    err_uncal = measure_registration_error_mm(
        uncalibrated.registration.homography_mm_to_px,
        meta["H_plate_mm_to_photo_px"],
        spec.plate_width_mm,
        spec.plate_height_mm,
    )
    assert err_uncal["max_mm"] > 2.0

    profile = validate_lens_profile(meta["lens_profile"])
    calibrated = run_camera_check(
        session,
        "panel-1",
        StillImageSource(photo_path, lens_profile=profile),
    )
    assert calibrated.lens_applied is True
    assert calibrated.warnings == []
    assert calibrated.registration.ok is True
    assert calibrated.registration.homography_mm_to_px is not None
    err_cal = measure_registration_error_mm(
        calibrated.registration.homography_mm_to_px,
        meta["H_plate_mm_to_photo_px"],
        spec.plate_width_mm,
        spec.plate_height_mm,
    )
    assert err_cal["max_mm"] < 1.0
    assert calibrated.verdict == "PASS"
    assert len(calibrated.devices) == len(spec.devices)
    assert all(d.status == "OK" for d in calibrated.devices)
