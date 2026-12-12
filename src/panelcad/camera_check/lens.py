"""Lens calibration profile validation, loading, and undistortion."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from panelcad.camera_check.models import LENS_SCHEMA, LensProfile


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(
        float(value)
    )


def _camera_matrices(profile: LensProfile) -> tuple[np.ndarray, np.ndarray]:
    k_mat = np.asarray(profile.K, dtype=np.float64)
    dist_vec = np.asarray(profile.dist, dtype=np.float64)
    return k_mat, dist_vec


def validate_lens_profile(data: dict[str, Any]) -> LensProfile:
    """Validate a raw lens profile dictionary and return a typed LensProfile."""

    if not isinstance(data, dict):
        raise ValueError("lens profile data must be a dict")
    if data.get("schema") != LENS_SCHEMA:
        raise ValueError(
            f"invalid lens schema {data.get('schema')!r}; expected {LENS_SCHEMA!r}"
        )

    raw_size = data.get("image_size")
    if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 2:
        raise ValueError("image_size must be a 2-element list or tuple [width, height]")
    w_raw, h_raw = raw_size
    if (
        not isinstance(w_raw, int)
        or isinstance(w_raw, bool)
        or not isinstance(h_raw, int)
        or isinstance(h_raw, bool)
        or w_raw <= 0
        or h_raw <= 0
    ):
        raise ValueError("image_size entries must be positive integers")

    raw_k = data.get("K")
    if not isinstance(raw_k, (list, tuple)) or len(raw_k) != 3:
        raise ValueError("K must be a 3x3 numeric matrix")
    k_mat: list[list[float]] = []
    for row_idx, row in enumerate(raw_k):
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError(f"K row {row_idx} must have 3 elements")
        parsed_row: list[float] = []
        for col_idx, val in enumerate(row):
            if not _is_finite_number(val):
                raise ValueError(f"K[{row_idx}][{col_idx}] must be a finite number")
            parsed_row.append(float(val))
        k_mat.append(parsed_row)

    if k_mat[0][0] <= 0.0 or k_mat[1][1] <= 0.0:
        raise ValueError("K[0][0] and K[1][1] focal lengths must be positive")
    if abs(k_mat[2][2] - 1.0) >= 1e-3:
        raise ValueError(f"K[2][2] must be ~1.0 (got {k_mat[2][2]})")
    if abs(k_mat[2][0]) >= 1e-6 or abs(k_mat[2][1]) >= 1e-6:
        raise ValueError("K[2][0] and K[2][1] must be ~0.0")

    raw_dist = data.get("dist")
    if not isinstance(raw_dist, (list, tuple)) or len(raw_dist) not in (4, 5, 8):
        raise ValueError("dist must be a list or tuple of 4, 5, or 8 numbers")
    dist_vec: list[float] = []
    for idx, val in enumerate(raw_dist):
        if not _is_finite_number(val):
            raise ValueError(f"dist[{idx}] must be a finite number")
        dist_vec.append(float(val))

    name = str(data.get("name") or "")
    return LensProfile(
        schema=LENS_SCHEMA,
        image_size=(int(w_raw), int(h_raw)),
        K=k_mat,
        dist=dist_vec,
        name=name,
    )


def load_lens_profile(path: Path | str) -> LensProfile:
    """Load and validate a lens calibration JSON file."""

    profile_path = Path(path)
    if not profile_path.is_file():
        raise FileNotFoundError(f"lens profile not found: {profile_path}")
    try:
        data = json.loads(profile_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in lens profile {profile_path.name}: {exc}") from exc
    profile = validate_lens_profile(data)
    profile.name = str(data.get("name") or profile_path.stem)
    return profile


def undistort_image(image_bgr: np.ndarray, profile: LensProfile) -> np.ndarray:
    """Undistort a BGR image whose dimensions match the lens profile."""

    if image_bgr is None or not isinstance(image_bgr, np.ndarray) or image_bgr.ndim < 2:
        raise ValueError("image_bgr must be a non-empty 2D/3D numpy array")
    img_size = (int(image_bgr.shape[1]), int(image_bgr.shape[0]))
    expected_size = tuple(profile.image_size)
    if img_size != expected_size:
        raise ValueError(
            f"image size {img_size} does not match lens profile image_size {expected_size}"
        )
    k_mat, dist_vec = _camera_matrices(profile)
    return cv2.undistort(image_bgr, k_mat, dist_vec, None, k_mat)


def undistort_point(x_px: float, y_px: float, profile: LensProfile) -> tuple[float, float]:
    """Undistort a single pixel coordinate using the lens profile."""

    k_mat, dist_vec = _camera_matrices(profile)
    pts = np.array([[[float(x_px), float(y_px)]]], dtype=np.float64)
    res = cv2.undistortPoints(pts, k_mat, dist_vec, P=k_mat)
    return (float(res[0, 0, 0]), float(res[0, 0, 1]))
