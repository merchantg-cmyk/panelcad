"""Backplate plane registration from corner mounting holes and operator taps."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from panelcad.camera_check.holes import detect_hole, estimate_plate_quad
from panelcad.camera_check.models import (
    CORNER_KEYS,
    VALID_TAP_KINDS,
    CheckSpec,
    HoleSpec,
    Registration,
    RegPoint,
    Tap,
)
from panelcad.reconstruct.geometry import apply_homography, homography, validate_corners

if TYPE_CHECKING:
    from panelcad.reconstruct.models import PhotoCorner


def _parse_finite_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite number, not bool")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite")
    return num


def parse_taps(raw_taps: list[dict[str, Any] | Tap]) -> list[Tap]:
    """Validate and normalize 4 corner taps into [TL, TR, BR, BL] order."""

    if not isinstance(raw_taps, (list, tuple)):
        raise ValueError("taps must be a list or tuple of 4 corner taps")

    by_corner: dict[str, Tap] = {}
    for item in raw_taps:
        if isinstance(item, Tap):
            corner = item.corner
            kind = item.kind
            x_px = _parse_finite_float(item.x_px, "x_px")
            y_px = _parse_finite_float(item.y_px, "y_px")
        elif isinstance(item, dict):
            missing = [k for k in ("corner", "kind", "x_px", "y_px") if k not in item]
            if missing:
                raise ValueError(f"tap missing required keys: {', '.join(missing)}")
            corner = str(item["corner"])
            kind = str(item["kind"])
            x_px = _parse_finite_float(item["x_px"], "x_px")
            y_px = _parse_finite_float(item["y_px"], "y_px")
        else:
            raise ValueError("each tap must be a Tap or dict")

        if corner not in CORNER_KEYS:
            raise ValueError(f"invalid tap corner '{corner}'; expected one of {CORNER_KEYS}")
        if kind not in VALID_TAP_KINDS:
            raise ValueError(f"invalid tap kind '{kind}'; expected one of {VALID_TAP_KINDS}")
        if corner in by_corner:
            raise ValueError(f"duplicate tap for corner '{corner}'")
        by_corner[corner] = Tap(corner=corner, kind=kind, x_px=x_px, y_px=y_px)

    if len(by_corner) != 4:
        raise ValueError(
            f"registration requires all 4 corners (TL, TR, BR, BL); got {len(by_corner)}"
        )
    return [by_corner[k] for k in CORNER_KEYS]


def validate_taps_geometry(taps: list[Tap], width_px: int, height_px: int) -> list[Tap]:
    """Order taps as [TL, TR, BR, BL] and validate convex quad geometry in photo bounds."""

    ordered = parse_taps(taps)
    validate_corners([(t.x_px, t.y_px) for t in ordered], width_px, height_px)
    return ordered


def _plate_corners_mm(spec: CheckSpec) -> dict[str, tuple[float, float]]:
    w = float(spec.plate_width_mm)
    h = float(spec.plate_height_mm)
    return {
        "TL": (0.0, 0.0),
        "TR": (w, 0.0),
        "BR": (w, h),
        "BL": (0.0, h),
    }


def _holes_by_corner(spec: CheckSpec) -> dict[str, HoleSpec]:
    holes = {h.corner: h for h in spec.corner_holes}
    missing = [k for k in CORNER_KEYS if k not in holes]
    if missing:
        raise ValueError(f"CheckSpec missing corner holes: {', '.join(missing)}")
    return holes


def _local_ppm(H: list[list[float]], mm_xy: tuple[float, float]) -> float:
    x, y = mm_xy
    p0 = apply_homography(H, x, y)
    px = apply_homography(H, x + 10.0, y)
    py = apply_homography(H, x, y + 10.0)
    d_x = math.hypot(px[0] - p0[0], px[1] - p0[1])
    d_y = math.hypot(py[0] - p0[0], py[1] - p0[1])
    return max(0.05, 0.5 * (d_x + d_y) / 10.0)


def _to_gray(image_bgr: np.ndarray) -> np.ndarray:
    if image_bgr.ndim == 3:
        return cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    return image_bgr


def _rms_uncertainty_mm(
    points: list[RegPoint],
    H: list[list[float]],
) -> float:
    errs: list[float] = []
    for p in points:
        ppm = _local_ppm(H, p.mm_xy)
        err_px = max(0.35, float(p.ellipse_rms_px or 0.5)) if p.source == "snapped" else 4.0
        errs.append(err_px / ppm)
    return round(math.sqrt(sum(e * e for e in errs) / len(errs)), 3)


def register_auto(image_bgr: np.ndarray, spec: CheckSpec) -> Registration:
    """Register backplate automatically via coarse outline quad + all 4 corner holes."""

    h_img, w_img = image_bgr.shape[:2]
    gray = _to_gray(image_bgr)
    plate_mm = _plate_corners_mm(spec)
    holes = _holes_by_corner(spec)

    quad = estimate_plate_quad(gray)
    valid_quad: list[tuple[float, float]] | None = None
    if quad is not None:
        try:
            valid_quad = validate_corners(quad, w_img, h_img)
        except ValueError:
            valid_quad = None

    if valid_quad is None:
        return Registration(
            ok=False,
            method="auto",
            quality="auto",
            points=[
                RegPoint(
                    corner=k,
                    kind="hole",
                    source="failed",
                    ok=False,
                    mm_xy=(float(holes[k].x_mm), float(holes[k].y_mm)),
                    photo_xy=None,
                    reason="backplate outline not detected",
                )
                for k in CORNER_KEYS
            ],
            reason="could not locate backplate outline",
            failed_corners=list(CORNER_KEYS),
        )

    H_coarse = homography([plate_mm[k] for k in CORNER_KEYS], valid_quad)
    points: list[RegPoint] = []
    for k in CORNER_KEYS:
        hole = holes[k]
        mm_xy = (float(hole.x_mm), float(hole.y_mm))
        seed_xy = apply_homography(H_coarse, mm_xy[0], mm_xy[1])
        ppm = _local_ppm(H_coarse, mm_xy)
        res = detect_hole(
            gray,
            seed_xy,
            search_r_px=max(45.0, 2.5 * hole.dia_mm) * ppm,
            r_nom_px=(hole.dia_mm / 2.0) * ppm,
        )
        if res["accepted"]:
            points.append(
                RegPoint(
                    corner=k,
                    kind="hole",
                    source="snapped",
                    ok=True,
                    mm_xy=mm_xy,
                    photo_xy=(float(res["cx"]), float(res["cy"])),
                    visible_frac=res["visible_frac"],
                    rim_contrast=res["rim_contrast"],
                    inverted_frac=res["inverted_frac"],
                    ellipse_rms_px=res["rms_px"],
                )
            )
        else:
            fallback_xy = (
                (float(res["cx"]), float(res["cy"]))
                if res["cx"] is not None and res["cy"] is not None
                else (float(seed_xy[0]), float(seed_xy[1]))
            )
            points.append(
                RegPoint(
                    corner=k,
                    kind="hole",
                    source="failed",
                    ok=False,
                    mm_xy=mm_xy,
                    photo_xy=fallback_xy,
                    visible_frac=res["visible_frac"],
                    rim_contrast=res["rim_contrast"],
                    inverted_frac=res["inverted_frac"],
                    ellipse_rms_px=res["rms_px"],
                    reason=str(res["reject_reason"]),
                )
            )

    failed = [p.corner for p in points if not p.ok]
    if failed:
        return Registration(
            ok=False,
            method="auto",
            quality="auto",
            points=points,
            homography_mm_to_px=None,
            reason=f"{4 - len(failed)} of 4 corner holes found; failed: {', '.join(failed)}",
            failed_corners=failed,
        )

    photo_pts = [p.photo_xy for p in points if p.photo_xy is not None]
    try:
        validate_corners(photo_pts, w_img, h_img)
        H = homography([p.mm_xy for p in points], photo_pts)
    except ValueError as exc:
        return Registration(
            ok=False,
            method="auto",
            quality="auto",
            points=points,
            homography_mm_to_px=None,
            reason=str(exc),
            failed_corners=list(CORNER_KEYS),
        )

    return Registration(
        ok=True,
        method="auto",
        quality="auto",
        points=points,
        homography_mm_to_px=H,
        uncertainty_mm=_rms_uncertainty_mm(points, H),
    )


def register_with_taps(
    image_bgr: np.ndarray,
    spec: CheckSpec,
    taps: list[Tap],
    *,
    search_mm: float = 30.0,
) -> Registration:
    """Register backplate using 4 operator taps, snapping hole taps to sub-pixel bore rims."""

    h_img, w_img = image_bgr.shape[:2]
    ordered = validate_taps_geometry(taps, w_img, h_img)
    plate_mm = _plate_corners_mm(spec)
    holes = _holes_by_corner(spec)

    src_guess = [
        (float(holes[t.corner].x_mm), float(holes[t.corner].y_mm))
        if t.kind == "hole"
        else plate_mm[t.corner]
        for t in ordered
    ]
    H_guess = homography(src_guess, [(t.x_px, t.y_px) for t in ordered])

    gray = _to_gray(image_bgr)
    points: list[RegPoint] = []
    for tap in ordered:
        if tap.kind == "plate_corner":
            points.append(
                RegPoint(
                    corner=tap.corner,
                    kind="plate_corner",
                    source="plate_corner_tap",
                    ok=True,
                    mm_xy=plate_mm[tap.corner],
                    photo_xy=(float(tap.x_px), float(tap.y_px)),
                    reason="operator plate-corner tap",
                )
            )
            continue

        hole = holes[tap.corner]
        mm_xy = (float(hole.x_mm), float(hole.y_mm))
        ppm = _local_ppm(H_guess, mm_xy)
        res = detect_hole(
            gray,
            (tap.x_px, tap.y_px),
            search_r_px=float(search_mm) * ppm,
            r_nom_px=(hole.dia_mm / 2.0) * ppm,
        )
        if res["accepted"]:
            points.append(
                RegPoint(
                    corner=tap.corner,
                    kind="hole",
                    source="snapped",
                    ok=True,
                    mm_xy=mm_xy,
                    photo_xy=(float(res["cx"]), float(res["cy"])),
                    visible_frac=res["visible_frac"],
                    rim_contrast=res["rim_contrast"],
                    inverted_frac=res["inverted_frac"],
                    ellipse_rms_px=res["rms_px"],
                )
            )
        else:
            points.append(
                RegPoint(
                    corner=tap.corner,
                    kind="hole",
                    source="tapped",
                    ok=True,
                    mm_xy=mm_xy,
                    photo_xy=(float(tap.x_px), float(tap.y_px)),
                    visible_frac=res["visible_frac"],
                    rim_contrast=res["rim_contrast"],
                    inverted_frac=res["inverted_frac"],
                    ellipse_rms_px=res["rms_px"],
                    reason=f"hole snap failed ({res['reject_reason']}); using tap",
                )
            )

    photo_pts = [p.photo_xy for p in points if p.photo_xy is not None]
    validate_corners(photo_pts, w_img, h_img)
    H = homography([p.mm_xy for p in points], photo_pts)

    all_snapped = all(p.source == "snapped" for p in points)
    if all_snapped:
        method = "tap_snap"
        quality = "auto"
    else:
        method = "tap_manual" if all(p.source != "snapped" for p in points) else "tap_mixed"
        quality = "manual"

    return Registration(
        ok=True,
        method=method,
        quality=quality,
        points=points,
        homography_mm_to_px=H,
        uncertainty_mm=_rms_uncertainty_mm(points, H),
    )


def to_photo_corners(reg: Registration) -> list[PhotoCorner]:
    """Convert an accepted Registration into 4 PhotoCorner objects in TL, TR, BR, BL order."""

    if not reg.ok:
        raise ValueError(reg.reason or "registration is not valid")
    by_corner = {p.corner: p for p in reg.points}
    if len(by_corner) != 4 or any(k not in by_corner for k in CORNER_KEYS):
        raise ValueError("registration does not contain all 4 corners")
    pts: list[tuple[float, float]] = []
    for k in CORNER_KEYS:
        xy = by_corner[k].photo_xy
        if xy is None:
            raise ValueError(f"registration point '{k}' has no photo coordinates")
        pts.append((float(xy[0]), float(xy[1])))

    from panelcad.reconstruct.models import PhotoCorner

    return [PhotoCorner(x=x, y=y) for x, y in pts]
