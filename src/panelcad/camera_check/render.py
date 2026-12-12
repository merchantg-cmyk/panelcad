"""Annotated overlay renderer for PanelCAD Camera Check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

from panelcad.camera_check.models import CheckResult, DeviceResult, RectSpec, RegPoint

_BANNER_BG: tuple[int, int, int] = (42, 23, 15)  # #0f172a in BGR
_BANNER_BORDER: tuple[int, int, int] = (82, 64, 48)
_TEXT_PRIMARY: tuple[int, int, int] = (252, 250, 248)
_TEXT_SECONDARY: tuple[int, int, int] = (232, 222, 210)

_VERDICT_COLORS: dict[str, tuple[int, int, int]] = {
    "PASS": (60, 175, 60),
    "WARN": (0, 170, 235),
    "FAIL": (50, 50, 225),
    "NOT_REGISTERED": (45, 45, 170),
}

_PLATE_COLOR: tuple[int, int, int] = (235, 210, 40)
_RAIL_COLOR: tuple[int, int, int] = (170, 130, 80)
_DUCT_COLOR: tuple[int, int, int] = (140, 145, 110)

_STATUS_COLORS: dict[str, tuple[int, int, int]] = {
    "OK": (60, 200, 60),
    "WARN": (0, 190, 255),
    "FAIL": (50, 55, 240),
    "MISSING": (220, 50, 220),
    "UNRESOLVED_ALONG_ROW": (165, 165, 175),
}

_REG_COLORS: dict[str, tuple[int, int, int]] = {
    "snapped": (60, 220, 60),
    "tapped": (0, 190, 255),
    "plate_corner_tap": (0, 140, 255),
    "failed": (50, 50, 240),
}


def _map_pts(H: Any, pts_mm: Any, scale: float, banner_h: int) -> np.ndarray:
    """Project (N, 2) mm coordinates through homography H to scaled canvas pixels."""
    H_mat = np.asarray(H, dtype=np.float64).reshape(3, 3)
    pts = np.asarray(pts_mm, dtype=np.float64).reshape(-1, 2)
    if pts.size == 0:
        return np.empty((0, 2), dtype=np.float64)
    ones = np.ones((pts.shape[0], 1), dtype=np.float64)
    hom = np.hstack((pts, ones)) @ H_mat.T
    w = hom[:, 2:3]
    safe_w = np.where(np.abs(w) < 1e-12, 1e-12, w)
    px = hom[:, :2] / safe_w
    px[:, 0] *= float(scale)
    px[:, 1] = px[:, 1] * float(scale) + float(banner_h)
    return px


def _rect_corners_mm(x: float, y: float, w: float, h: float) -> list[tuple[float, float]]:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _normalize_bgr(image_bgr: np.ndarray) -> np.ndarray:
    arr = np.asarray(image_bgr)
    if arr.ndim == 2:
        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    elif arr.ndim == 3 and arr.shape[2] == 4:
        arr = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    elif arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected 2D/3-channel image, got shape {arr.shape}")
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return arr


def _fit_font_scale(
    text: str,
    font: int,
    base_scale: float,
    thickness: int,
    max_width: int,
    min_scale: float = 0.28,
) -> float:
    scale = base_scale
    (tw, _), _ = cv2.getTextSize(text, font, scale, thickness)
    if tw > max_width and tw > 0:
        scale = max(min_scale, scale * (max_width / float(tw)))
    return scale


def _fill_rounded_rect(
    canvas: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: tuple[int, int, int],
    radius: int = 6,
) -> None:
    r = max(0, min(radius, (x2 - x1) // 2, (y2 - y1) // 2))
    if r <= 1:
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, -1)
        return
    cv2.rectangle(canvas, (x1 + r, y1), (x2 - r, y2), color, -1)
    cv2.rectangle(canvas, (x1, y1 + r), (x2, y2 - r), color, -1)
    for cx, cy in (
        (x1 + r, y1 + r),
        (x2 - r, y1 + r),
        (x2 - r, y2 - r),
        (x1 + r, y2 - r),
    ):
        cv2.circle(canvas, (cx, cy), r, color, -1, cv2.LINE_AA)


def _draw_pill(
    canvas: np.ndarray,
    text: str,
    x: int,
    y: int,
    border_color: tuple[int, int, int],
    *,
    banner_h: int,
    font_scale: float = 0.45,
    thickness: int = 1,
    pad_x: int = 6,
    pad_y: int = 4,
    bg_color: tuple[int, int, int] = _BANNER_BG,
    text_color: tuple[int, int, int] = _TEXT_PRIMARY,
) -> None:
    total_h, canvas_w = canvas.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), baseline = cv2.getTextSize(text, font, font_scale, thickness)
    pill_w = tw + 2 * pad_x
    pill_h = th + baseline + 2 * pad_y

    min_x = 4
    max_x = max(min_x, canvas_w - pill_w - 4)
    min_y = banner_h + 4
    max_y = max(min_y, min(total_h - 24, total_h - pill_h - 4))

    px1 = max(min_x, min(x, max_x))
    py1 = max(min_y, min(y, max_y))
    px2 = min(canvas_w - 2, px1 + pill_w)
    py2 = min(total_h - 2, py1 + pill_h)

    cv2.rectangle(canvas, (px1, py1), (px2, py2), bg_color, -1)
    cv2.rectangle(canvas, (px1, py1), (px2, py2), border_color, 1, cv2.LINE_AA)
    tx = px1 + pad_x
    ty = py1 + pad_y + th
    cv2.putText(canvas, text, (tx, ty), font, font_scale, text_color, thickness, cv2.LINE_AA)


def _draw_dashed_polygon(
    canvas: np.ndarray,
    pts: np.ndarray,
    color: tuple[int, int, int],
    *,
    thickness: int = 2,
    dash_len: float = 9.0,
    gap_len: float = 6.0,
) -> None:
    n = len(pts)
    for i in range(n):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        dx = float(p1[0] - p0[0])
        dy = float(p1[1] - p0[1])
        seg_len = float(np.hypot(dx, dy))
        if seg_len < 1.0:
            continue
        ux = dx / seg_len
        uy = dy / seg_len
        pos = 0.0
        while pos < seg_len:
            end = min(seg_len, pos + dash_len)
            a = (int(round(p0[0] + ux * pos)), int(round(p0[1] + uy * pos)))
            b = (int(round(p0[0] + ux * end)), int(round(p0[1] + uy * end)))
            cv2.line(canvas, a, b, color, thickness, cv2.LINE_AA)
            pos += dash_len + gap_len


def _blend_polygon_fill(
    canvas: np.ndarray,
    poly_i32: np.ndarray,
    color: tuple[int, int, int],
    *,
    banner_h: int,
    alpha: float = 0.18,
) -> None:
    total_h, canvas_w = canvas.shape[:2]
    x0 = max(0, int(poly_i32[:, 0].min()))
    y0 = max(banner_h, int(poly_i32[:, 1].min()))
    x1 = min(canvas_w, int(poly_i32[:, 0].max()) + 1)
    y1 = min(total_h, int(poly_i32[:, 1].max()) + 1)
    if x1 <= x0 or y1 <= y0:
        return
    roi = canvas[y0:y1, x0:x1]
    overlay = roi.copy()
    local_poly = poly_i32 - np.array([x0, y0], dtype=np.int32)
    cv2.fillPoly(overlay, [local_poly], color)
    cv2.addWeighted(overlay, alpha, roi, 1.0 - alpha, 0.0, dst=roi)


def _brighten_color(color: tuple[int, int, int]) -> tuple[int, int, int]:
    return (
        min(255, int(color[0] * 0.45 + 145)),
        min(255, int(color[1] * 0.45 + 145)),
        min(255, int(color[2] * 0.45 + 145)),
    )


def _draw_banner(canvas: np.ndarray, result: CheckResult, banner_h: int) -> None:
    canvas_w = canvas.shape[1]
    canvas[:banner_h, :] = _BANNER_BG
    cv2.line(canvas, (0, banner_h - 1), (canvas_w - 1, banner_h - 1), _BANNER_BORDER, 1)

    font = cv2.FONT_HERSHEY_SIMPLEX
    verdict = result.verdict or "NOT_REGISTERED"
    badge_bg = _VERDICT_COLORS.get(verdict, (80, 80, 90))
    badge_fg = (24, 24, 24) if verdict == "WARN" else (255, 255, 255)

    badge_scale = max(0.54, min(0.84, banner_h / 112.0))
    badge_thick = 2
    (bw, bh), _ = cv2.getTextSize(verdict, font, badge_scale, badge_thick)
    pad_x = max(12, int(round(banner_h * 0.16)))
    pill_h = max(36, min(banner_h - 16, bh + 20))
    pill_w = bw + 2 * pad_x
    pill_x1 = 14
    pill_y1 = (banner_h - pill_h) // 2
    pill_x2 = min(canvas_w - 14, pill_x1 + pill_w)
    pill_y2 = pill_y1 + pill_h

    _fill_rounded_rect(canvas, pill_x1, pill_y1, pill_x2, pill_y2, badge_bg, radius=8)
    tx = pill_x1 + max(0, (pill_x2 - pill_x1 - bw) // 2)
    ty = pill_y1 + (pill_h + bh) // 2
    cv2.putText(canvas, verdict, (tx, ty), font, badge_scale, badge_fg, badge_thick, cv2.LINE_AA)

    n_ok = sum(1 for d in result.devices if d.status == "OK")
    n_warn = sum(1 for d in result.devices if d.status == "WARN")
    n_fail = sum(1 for d in result.devices if d.status == "FAIL")
    n_miss = sum(1 for d in result.devices if d.status == "MISSING")
    n_unres = sum(1 for d in result.devices if d.status == "UNRESOLVED_ALONG_ROW")

    line1 = (
        f"Sheet: {result.spec.sheet_id}  |  Stage: {result.stage}  |  "
        f"OK:{n_ok}  WARN:{n_warn}  FAIL:{n_fail}  "
        f"MISSING:{n_miss}  UNRESOLVED:{n_unres}"
    )

    reg = result.registration
    if reg.ok:
        unc = reg.uncertainty_mm if reg.uncertainty_mm is not None else 0.0
        reg_str = f"Reg: {reg.method} ({reg.quality}, +/-{unc:.2f}mm)"
    else:
        reg_str = f"Reg: FAILED ({reg.reason})"

    lens_str = (
        f"Lens: {result.lens_name or 'calibrated'}" if result.lens_applied else "Lens: UNCALIBRATED"
    )
    tol_str = (
        f"Tol: OK<={result.thresholds.ok_max_mm:g}mm WARN<={result.thresholds.warn_max_mm:g}mm"
    )
    line2 = f"{reg_str}  |  {lens_str}  |  {tol_str}"

    text_x = pill_x2 + 18
    avail_w = max(80, canvas_w - text_x - 14)

    s1 = _fit_font_scale(line1, font, max(0.45, min(0.62, banner_h / 145.0)), 1, avail_w)
    s2 = _fit_font_scale(line2, font, max(0.40, min(0.52, banner_h / 172.0)), 1, avail_w)
    (_, h1), _ = cv2.getTextSize(line1, font, s1, 1)
    (_, h2), _ = cv2.getTextSize(line2, font, s2, 1)

    y1 = max(h1 + 8, int(round(banner_h * 0.42)))
    y2 = min(banner_h - 10, max(y1 + h2 + 8, int(round(banner_h * 0.77))))

    cv2.putText(canvas, line1, (text_x, y1), font, s1, _TEXT_PRIMARY, 1, cv2.LINE_AA)
    cv2.putText(canvas, line2, (text_x, y2), font, s2, _TEXT_SECONDARY, 1, cv2.LINE_AA)


def _draw_rects(
    canvas: np.ndarray,
    H: Any,
    rects: list[RectSpec],
    color: tuple[int, int, int],
    scale: float,
    banner_h: int,
) -> None:
    for rect in rects:
        pts_mm = _rect_corners_mm(rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm)
        poly = np.round(_map_pts(H, pts_mm, scale, banner_h)).astype(np.int32)
        cv2.polylines(canvas, [poly], True, color, 1, cv2.LINE_AA)


def _device_label(dev: DeviceResult) -> str:
    if dev.status in {"FAIL", "WARN"}:
        if dev.offset_mm is not None:
            return f"{dev.ref} {dev.status} {dev.offset_mm:.1f}mm"
        return f"{dev.ref} {dev.status}"
    if dev.status == "MISSING":
        return f"{dev.ref} MISSING"
    if dev.status == "UNRESOLVED_ALONG_ROW":
        return f"{dev.ref} UNRESOLVED"
    return f"{dev.ref} {dev.status}"


def _draw_devices(
    canvas: np.ndarray,
    H: Any,
    devices: list[DeviceResult],
    scale: float,
    banner_h: int,
) -> None:
    ok_devices = [d for d in devices if d.status == "OK"]
    non_ok_devices = [d for d in devices if d.status != "OK"]

    ok_color = _STATUS_COLORS["OK"]
    for dev in ok_devices:
        x, y, w, h = dev.expected_mm
        poly = np.round(_map_pts(H, _rect_corners_mm(x, y, w, h), scale, banner_h)).astype(np.int32)
        cv2.polylines(canvas, [poly], True, ok_color, 2, cv2.LINE_AA)
        lx = int(poly[:, 0].min())
        ly = int(poly[:, 1].min())
        _draw_pill(
            canvas,
            dev.ref,
            lx + 2,
            ly + 2,
            ok_color,
            banner_h=banner_h,
            font_scale=0.38,
            pad_x=4,
            pad_y=2,
        )

    label_queue: list[tuple[str, int, int, tuple[int, int, int]]] = []
    for dev in non_ok_devices:
        status_color = _STATUS_COLORS.get(dev.status, (180, 180, 180))
        x, y, w, h = dev.expected_mm
        exp_pts = _map_pts(H, _rect_corners_mm(x, y, w, h), scale, banner_h)
        exp_i32 = np.round(exp_pts).astype(np.int32)

        _blend_polygon_fill(canvas, exp_i32, status_color, banner_h=banner_h, alpha=0.18)
        cv2.polylines(canvas, [exp_i32], True, status_color, 3, cv2.LINE_AA)

        if dev.status == "MISSING":
            cv2.line(
                canvas,
                tuple(exp_i32[0]),
                tuple(exp_i32[2]),
                _STATUS_COLORS["MISSING"],
                2,
                cv2.LINE_AA,
            )
            cv2.line(
                canvas,
                tuple(exp_i32[1]),
                tuple(exp_i32[3]),
                _STATUS_COLORS["MISSING"],
                2,
                cv2.LINE_AA,
            )

        if dev.status in {"WARN", "FAIL"} and dev.dx_mm is not None and dev.dy_mm is not None:
            obs_pts = _map_pts(
                H,
                _rect_corners_mm(x + dev.dx_mm, y + dev.dy_mm, w, h),
                scale,
                banner_h,
            )
            _draw_dashed_polygon(canvas, obs_pts, _brighten_color(status_color), thickness=2)

            centres = _map_pts(
                H,
                [
                    (x + w * 0.5, y + h * 0.5),
                    (x + dev.dx_mm + w * 0.5, y + dev.dy_mm + h * 0.5),
                ],
                scale,
                banner_h,
            )
            c_exp, c_obs = centres[0], centres[1]
            dist_px = float(np.hypot(c_obs[0] - c_exp[0], c_obs[1] - c_exp[1]))
            if dist_px >= 3.0:
                tip_len = min(0.35, max(0.15, 10.0 / dist_px))
                cv2.arrowedLine(
                    canvas,
                    (int(round(c_exp[0])), int(round(c_exp[1]))),
                    (int(round(c_obs[0])), int(round(c_obs[1]))),
                    status_color,
                    2,
                    cv2.LINE_AA,
                    tipLength=tip_len,
                )

        lx = int(round(exp_pts[:, 0].min()))
        ly = int(round(exp_pts[:, 1].min())) - 24
        label_queue.append((_device_label(dev), lx, ly, status_color))

    for text, lx, ly, status_color in label_queue:
        _draw_pill(
            canvas,
            text,
            lx,
            ly,
            status_color,
            banner_h=banner_h,
            font_scale=0.45,
            pad_x=6,
            pad_y=3,
        )


def _draw_registration_points(
    canvas: np.ndarray,
    points: list[RegPoint],
    scale: float,
    banner_h: int,
) -> None:
    for pt in points:
        if pt.photo_xy is None:
            continue
        px = int(round(pt.photo_xy[0] * scale))
        py = int(round(pt.photo_xy[1] * scale + banner_h))
        color = _REG_COLORS.get(pt.source, (200, 200, 200))

        if pt.source == "snapped":
            cv2.circle(canvas, (px, py), 9, color, 2, cv2.LINE_AA)
            cv2.line(canvas, (px - 14, py), (px + 14, py), color, 2, cv2.LINE_AA)
            cv2.line(canvas, (px, py - 14), (px, py + 14), color, 2, cv2.LINE_AA)
            tag = f"{pt.corner}:snap"
        elif pt.source == "tapped":
            diamond = np.array(
                [[px, py - 10], [px + 10, py], [px, py + 10], [px - 10, py]],
                dtype=np.int32,
            )
            cv2.polylines(canvas, [diamond], True, color, 2, cv2.LINE_AA)
            tag = f"{pt.corner}:tap"
        elif pt.source == "plate_corner_tap":
            cv2.rectangle(canvas, (px - 9, py - 9), (px + 9, py + 9), color, 2, cv2.LINE_AA)
            tag = f"{pt.corner}:corner"
        elif pt.source == "failed":
            cv2.line(canvas, (px - 10, py - 10), (px + 10, py + 10), color, 2, cv2.LINE_AA)
            cv2.line(canvas, (px - 10, py + 10), (px + 10, py - 10), color, 2, cv2.LINE_AA)
            tag = f"{pt.corner}:FAIL"
        else:
            cv2.circle(canvas, (px, py), 7, color, 2, cv2.LINE_AA)
            tag = f"{pt.corner}:{pt.source}"

        _draw_pill(
            canvas,
            tag,
            px + 12,
            py - 10,
            color,
            banner_h=banner_h,
            font_scale=0.38,
            pad_x=4,
            pad_y=2,
        )


def render_overlay(
    image_bgr: np.ndarray,
    result: CheckResult,
    *,
    max_width: int = 2400,
) -> np.ndarray:
    """Render a diagnostic BGR overlay image for a Camera Check result."""
    img = _normalize_bgr(image_bgr)
    img_h, img_w = img.shape[:2]

    if max_width > 0 and img_w > max_width:
        scale = max_width / float(img_w)
        canvas_w = int(max_width)
        canvas_h = max(1, int(round(img_h * scale)))
        body = cv2.resize(img, (canvas_w, canvas_h), interpolation=cv2.INTER_AREA)
    else:
        scale = 1.0
        canvas_w = img_w
        canvas_h = img_h
        body = img.copy()

    banner_h = max(78, int(round(canvas_w * 0.048)))
    canvas = np.empty((banner_h + canvas_h, canvas_w, 3), dtype=np.uint8)
    canvas[banner_h:, :] = body

    _draw_banner(canvas, result, banner_h)

    reg = result.registration
    if reg.ok and reg.homography_mm_to_px is not None:
        H = reg.homography_mm_to_px
        plate_pts = _rect_corners_mm(
            0.0,
            0.0,
            result.spec.plate_width_mm,
            result.spec.plate_height_mm,
        )
        plate_poly = np.round(_map_pts(H, plate_pts, scale, banner_h)).astype(np.int32)
        cv2.polylines(canvas, [plate_poly], True, _PLATE_COLOR, 2, cv2.LINE_AA)

        _draw_rects(canvas, H, result.spec.rails, _RAIL_COLOR, scale, banner_h)
        _draw_rects(canvas, H, result.spec.ducts, _DUCT_COLOR, scale, banner_h)
        _draw_devices(canvas, H, result.devices, scale, banner_h)

    _draw_registration_points(canvas, reg.points, scale, banner_h)
    return canvas


def save_overlay_png(
    image_bgr: np.ndarray,
    result: CheckResult,
    out_path: Path | str,
    *,
    max_width: int = 2400,
) -> Path:
    """Render the Camera Check overlay and save it as a PNG file."""
    overlay = render_overlay(image_bgr, result, max_width=max_width)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", overlay)
    if not ok:
        raise RuntimeError(f"Failed to encode overlay PNG for {target}")
    target.write_bytes(encoded.tobytes())
    return target
