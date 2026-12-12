"""End-to-end orchestration for PanelCAD Camera Check."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from panelcad.camera_check.compare import compare_devices, compute_verdict
from panelcad.camera_check.lens import undistort_image, undistort_point
from panelcad.camera_check.models import (
    DEFAULT_HOLE_DIA_MM,
    DEFAULT_HOLE_INSET_MM,
    CheckResult,
    CheckSpec,
    CompareThresholds,
    Frame,
    Registration,
    Tap,
)
from panelcad.camera_check.register import (
    parse_taps,
    register_auto,
    register_with_taps,
    validate_taps_geometry,
)
from panelcad.camera_check.render import save_overlay_png
from panelcad.camera_check.source import FrameSource
from panelcad.camera_check.spec import build_check_spec
from panelcad.camera_check.summary import write_summary_json

_UNCALIBRATED_LENS_WARNING = (
    "No lens calibration profile supplied; uncalibrated barrel/pincushion distortion "
    "may degrade accuracy."
)


def _validate_thresholds(tol: CompareThresholds) -> CompareThresholds:
    for label, val in (
        ("ok_max_mm", tol.ok_max_mm),
        ("warn_max_mm", tol.warn_max_mm),
    ):
        if isinstance(val, bool) or not math.isfinite(float(val)) or float(val) < 0.0:
            raise ValueError(f"{label} must be a non-negative finite number")
    if float(tol.warn_max_mm) < float(tol.ok_max_mm):
        raise ValueError("warn_max_mm must be >= ok_max_mm")
    return tol


def _acquire_and_register(
    session: Any,
    sheet_id: str,
    source: FrameSource,
    *,
    stage: str = "before",
    taps: list[dict[str, Any] | Tap] | None = None,
    hole_inset_mm: float = DEFAULT_HOLE_INSET_MM,
    hole_dia_mm: float = DEFAULT_HOLE_DIA_MM,
) -> tuple[CheckSpec, Frame, Any, bool, str, Registration, list[str]]:
    spec = build_check_spec(
        session,
        sheet_id,
        hole_inset_mm=hole_inset_mm,
        hole_dia_mm=hole_dia_mm,
        stage=stage,
    )
    frame = source.acquire()

    active_taps: list[Tap] | None = None
    if taps is not None:
        parsed_taps = parse_taps(taps)
        active_taps = validate_taps_geometry(parsed_taps, frame.width_px, frame.height_px)

    warnings: list[str] = []
    if frame.lens_profile is not None:
        work_img = undistort_image(frame.image_bgr, frame.lens_profile)
        lens_applied = True
        lens_name = frame.lens_profile.name
        if active_taps is not None:
            undistorted_taps: list[Tap] = []
            for t in active_taps:
                ux, uy = undistort_point(t.x_px, t.y_px, frame.lens_profile)
                undistorted_taps.append(
                    Tap(corner=t.corner, kind=t.kind, x_px=ux, y_px=uy)
                )
            active_taps = undistorted_taps
    else:
        work_img = frame.image_bgr
        lens_applied = False
        lens_name = ""
        warnings.append(_UNCALIBRATED_LENS_WARNING)

    if active_taps is not None:
        reg = register_with_taps(work_img, spec, active_taps)
    else:
        reg = register_auto(work_img, spec)

    return spec, frame, work_img, lens_applied, lens_name, reg, warnings


def run_camera_check(
    session: Any,
    sheet_id: str,
    source: FrameSource,
    out_dir: Path | str | None = None,
    *,
    stage: str = "before",
    taps: list[dict[str, Any] | Tap] | None = None,
    hole_inset_mm: float = DEFAULT_HOLE_INSET_MM,
    hole_dia_mm: float = DEFAULT_HOLE_DIA_MM,
    thresholds: CompareThresholds | None = None,
) -> CheckResult:
    """Run an end-to-end camera check against a panel_layout sheet."""

    tol = _validate_thresholds(thresholds or CompareThresholds())
    spec, frame, work_img, lens_applied, lens_name, reg, warnings = _acquire_and_register(
        session,
        sheet_id,
        source,
        stage=stage,
        taps=taps,
        hole_inset_mm=hole_inset_mm,
        hole_dia_mm=hole_dia_mm,
    )

    if reg.ok:
        devices = compare_devices(work_img, reg, spec, tol)
    else:
        devices = []
        if reg.reason:
            warnings.append(reg.reason)

    verdict = compute_verdict(reg, devices)
    result = CheckResult(
        spec=spec,
        photo_name=frame.name,
        photo_sha256=frame.sha256,
        stage=spec.stage,
        lens_applied=lens_applied,
        lens_name=lens_name,
        registration=reg,
        thresholds=tol,
        devices=devices,
        verdict=verdict,
        warnings=warnings,
    )

    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        result.overlay_filename = "overlay.png"
        result.summary_filename = "summary.json"
        save_overlay_png(work_img, result, out_path / "overlay.png")
        write_summary_json(result, out_path / "summary.json")

    return result


def register_photo_only(
    session: Any,
    sheet_id: str,
    source: FrameSource,
    *,
    taps: list[dict[str, Any] | Tap] | None = None,
    hole_inset_mm: float = DEFAULT_HOLE_INSET_MM,
    hole_dia_mm: float = DEFAULT_HOLE_DIA_MM,
) -> tuple[Registration, bool, list[str]]:
    """Acquire a frame, apply optional lens undistortion, and register the backplate."""

    _spec, _frame, _work_img, lens_applied, _lens_name, reg, warnings = _acquire_and_register(
        session,
        sheet_id,
        source,
        taps=taps,
        hole_inset_mm=hole_inset_mm,
        hole_dia_mm=hole_dia_mm,
    )
    return reg, lens_applied, warnings
