"""Plate rectification, flat-field Lab background subtraction, and device comparison."""

from __future__ import annotations

import cv2
import numpy as np

from panelcad.camera_check.models import (
    CheckSpec,
    CompareThresholds,
    DeviceResult,
    DeviceSpec,
    Registration,
)


def rectify_plate(
    image_bgr: np.ndarray,
    H_mm_to_px: list[list[float]],
    spec: CheckSpec,
    px_per_mm: float = 4.0,
) -> np.ndarray:
    """Warp a camera frame into a rectified top-down backplate image at px_per_mm."""

    scale = np.diag([px_per_mm, px_per_mm, 1.0])
    h_inv = np.linalg.inv(np.asarray(H_mm_to_px, dtype=np.float64))
    w_px = max(1, int(round(spec.plate_width_mm * px_per_mm)))
    h_px = max(1, int(round(spec.plate_height_mm * px_per_mm)))
    return cv2.warpPerspective(image_bgr, scale @ h_inv, (w_px, h_px), flags=cv2.INTER_AREA)


def flat_field_delta(
    rect_bgr: np.ndarray,
    empty_mask: np.ndarray,
    px_per_mm: float = 4.0,
) -> np.ndarray:
    """Compute per-pixel Lab distance from a quadratic flat-field backplate model."""

    sigma = max(1.0, 0.6 * px_per_mm)
    blurred = cv2.GaussianBlur(rect_bgr, (0, 0), sigma)
    lab = cv2.cvtColor(blurred, cv2.COLOR_BGR2LAB).astype(np.float32)
    h, w = lab.shape[:2]

    step = max(4, int(round(3.0 * px_per_mm)))
    ys, xs = np.nonzero(empty_mask[::step, ::step])
    ys = ys * step
    xs = xs * step
    if len(xs) < 20:
        fb_step = step * 2
        gy_fb, gx_fb = np.mgrid[0:h:fb_step, 0:w:fb_step]
        ys = gy_fb.ravel()
        xs = gx_fb.ravel()

    nx = xs.astype(np.float32) / float(w) - np.float32(0.5)
    ny = ys.astype(np.float32) / float(h) - np.float32(0.5)
    design = np.column_stack([np.ones_like(nx), nx, ny, nx * nx, nx * ny, ny * ny])

    keep = np.ones(len(xs), dtype=bool)
    coef: list[np.ndarray] = []
    min_pts = min(6, len(xs))
    for _ in range(3):
        if int(np.count_nonzero(keep)) < min_pts:
            keep = np.ones(len(xs), dtype=bool)
        design_k = design[keep]
        ys_k = ys[keep]
        xs_k = xs[keep]
        coef = [
            np.linalg.lstsq(design_k, lab[ys_k, xs_k, c], rcond=None)[0]
            for c in range(3)
        ]
        res = np.sqrt(sum((design @ coef[c] - lab[ys, xs, c]) ** 2 for c in range(3)))
        thresh = max(3.0, float(np.percentile(res, 90)))
        keep = res < thresh

    gx = (np.arange(w, dtype=np.float32) / float(w) - np.float32(0.5))[None, :]
    gy = (np.arange(h, dtype=np.float32) / float(h) - np.float32(0.5))[:, None]
    gx2 = gx * gx
    gy2 = gy * gy
    gxy = gx * gy

    sq_dist = np.zeros((h, w), dtype=np.float32)
    for c in range(3):
        c0, c1, c2, c3, c4, c5 = (float(v) for v in coef[c])
        bg_c = (c0 + c1 * gx + c3 * gx2) + (c2 * gy + c5 * gy2) + c4 * gxy
        diff = lab[:, :, c] - bg_c
        sq_dist += diff * diff
    return np.sqrt(sq_dist)


def _same_lookalike_identity(a: DeviceSpec, b: DeviceSpec) -> bool:
    if a.part_number and b.part_number:
        return a.part_number == b.part_number
    return (a.library_id, a.category) == (b.library_id, b.category)


def _median_box_lab(
    dev: DeviceSpec,
    rect_lab: np.ndarray,
    px_per_mm: float,
) -> np.ndarray | None:
    h_img, w_img = rect_lab.shape[:2]
    x0 = max(0, int(round(dev.x_mm * px_per_mm)))
    y0 = max(0, int(round(dev.y_mm * px_per_mm)))
    x1 = min(w_img, int(round((dev.x_mm + dev.width_mm) * px_per_mm)))
    y1 = min(h_img, int(round((dev.y_mm + dev.height_mm) * px_per_mm)))
    if x1 <= x0 or y1 <= y0:
        return None
    patch = rect_lab[y0:y1, x0:x1]
    return np.median(patch.reshape(-1, 3), axis=0)


def _detect_packed_row_axes(
    dev: DeviceSpec,
    devices: list[DeviceSpec],
    rect_lab: np.ndarray,
    px_per_mm: float,
    tied_mask: np.ndarray,
) -> tuple[bool, bool, str]:
    """Check whether touching look-alike neighbours make X or Y shifts unresolvable."""

    dev_lab = _median_box_lab(dev, rect_lab, px_per_mm)
    left_touch = False
    right_touch = False
    top_touch = False
    bottom_touch = False

    for other in devices:
        if other is dev or other.ref == dev.ref:
            continue
        if abs(dev.height_mm - other.height_mm) > 4.0:
            continue
        if abs(dev.width_mm - other.width_mm) > 4.0:
            continue
        if not _same_lookalike_identity(dev, other):
            continue
        other_lab = _median_box_lab(other, rect_lab, px_per_mm)
        if dev_lab is None or other_lab is None:
            continue
        if float(np.linalg.norm(dev_lab - other_lab)) >= 18.0:
            continue

        v_overlap = min(dev.y_mm + dev.height_mm, other.y_mm + other.height_mm) - max(
            dev.y_mm, other.y_mm
        )
        if v_overlap >= 0.7 * min(dev.height_mm, other.height_mm):
            if -1.0 <= dev.x_mm - (other.x_mm + other.width_mm) <= 3.0:
                left_touch = True
            if -1.0 <= other.x_mm - (dev.x_mm + dev.width_mm) <= 3.0:
                right_touch = True

        h_overlap = min(dev.x_mm + dev.width_mm, other.x_mm + other.width_mm) - max(
            dev.x_mm, other.x_mm
        )
        if h_overlap >= 0.7 * min(dev.width_mm, other.width_mm):
            if -1.0 <= dev.y_mm - (other.y_mm + other.height_mm) <= 3.0:
                top_touch = True
            if -1.0 <= other.y_mm - (dev.y_mm + dev.height_mm) <= 3.0:
                bottom_touch = True

    ys, xs = np.nonzero(tied_mask)
    xs_span_mm = float(xs.max() - xs.min()) / px_per_mm if len(xs) > 0 else 0.0
    ys_span_mm = float(ys.max() - ys.min()) / px_per_mm if len(ys) > 0 else 0.0

    resolvable_x = not (
        (left_touch and right_touch) or ((left_touch or right_touch) and xs_span_mm > 2.5)
    )
    resolvable_y = not (
        (top_touch and bottom_touch) or ((top_touch or bottom_touch) and ys_span_mm > 2.5)
    )

    if resolvable_x and resolvable_y:
        axis_tag = "both"
    elif not resolvable_x and resolvable_y:
        axis_tag = "y_only"
    elif resolvable_x and not resolvable_y:
        axis_tag = "x_only"
    else:
        axis_tag = "none"
    return resolvable_x, resolvable_y, axis_tag


def _fill_rects(
    shape_hw: tuple[int, int],
    rects: list[tuple[float, float, float, float]],
    px_per_mm: float,
) -> np.ndarray:
    h_img, w_img = shape_hw
    mask = np.zeros((h_img, w_img), dtype=np.uint8)
    for x_mm, y_mm, w_mm, h_mm in rects:
        x0 = max(0, int(round(x_mm * px_per_mm)))
        y0 = max(0, int(round(y_mm * px_per_mm)))
        x1 = min(w_img - 1, int(round((x_mm + w_mm) * px_per_mm)) - 1)
        y1 = min(h_img - 1, int(round((y_mm + h_mm) * px_per_mm)) - 1)
        if x1 >= x0 and y1 >= y0:
            cv2.rectangle(mask, (x0, y0), (x1, y1), 255, -1)
    return mask


def _missing_result(
    dev: DeviceSpec,
    evidence: float = -1.0,
    res_x: bool = True,
    res_y: bool = True,
    axis_tag: str = "both",
) -> DeviceResult:
    return DeviceResult(
        ref=dev.ref,
        library_id=dev.library_id,
        part_number=dev.part_number,
        status="MISSING",
        expected_mm=(
            float(dev.x_mm),
            float(dev.y_mm),
            float(dev.width_mm),
            float(dev.height_mm),
        ),
        dx_mm=None,
        dy_mm=None,
        offset_mm=None,
        evidence=float(evidence),
        position_resolvable_x=res_x,
        position_resolvable_y=res_y,
        position_resolvable_along_axis=axis_tag,
    )


def compare_devices(
    image_bgr: np.ndarray,
    reg: Registration,
    spec: CheckSpec,
    thresholds: CompareThresholds | None = None,
) -> list[DeviceResult]:
    """Compare rectified photo foreground against expected device footprints."""

    if not reg.ok or reg.homography_mm_to_px is None:
        return []

    tol = thresholds or CompareThresholds()
    ppm = tol.rectify_px_per_mm
    rect_bgr = rectify_plate(image_bgr, reg.homography_mm_to_px, spec, px_per_mm=ppm)
    rect_lab = cv2.cvtColor(rect_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    img_h, img_w = rect_bgr.shape[:2]
    shape_hw = (img_h, img_w)

    dev_masks = {
        d.ref: _fill_rects(shape_hw, [(d.x_mm, d.y_mm, d.width_mm, d.height_mm)], ppm)
        for d in spec.devices
    }
    anydev = np.zeros(shape_hw, dtype=np.uint8)
    for m in dev_masks.values():
        anydev |= m

    furn_rects = [
        (r.x_mm, r.y_mm, r.width_mm, r.height_mm) for r in spec.rails + spec.ducts
    ]
    furn = _fill_rects(shape_hw, furn_rects, ppm)

    holes_mask = np.zeros(shape_hw, dtype=np.uint8)
    for hole in spec.corner_holes:
        cx = int(round(hole.x_mm * ppm))
        cy = int(round(hole.y_mm * ppm))
        rad = max(1, int(round(0.8 * hole.dia_mm * ppm)))
        cv2.circle(holes_mask, (cx, cy), rad, 255, -1)

    k_busy = max(3, int(round(8.0 * ppm)) | 1)
    busy = cv2.dilate(anydev | furn | holes_mask, np.ones((k_busy, k_busy), np.uint8))

    delta = flat_field_delta(rect_bgr, busy == 0, px_per_mm=ppm)
    fg = (delta > tol.fg_delta).astype(np.uint8) * 255
    k_open = max(3, int(round(0.8 * ppm)) | 1)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((k_open, k_open), np.uint8))

    pad = int(round(tol.search_mm * ppm))
    results: list[DeviceResult] = []

    for d in spec.devices:
        m = dev_masks[d.ref]
        claimed = (((anydev & ~m) | furn | holes_mask) & ~m) > 0

        x = int(round(d.x_mm * ppm))
        y = int(round(d.y_mm * ppm))
        w = max(2, int(round(d.width_mm * ppm)))
        h = max(2, int(round(d.height_mm * ppm)))

        wx0 = max(0, x - pad)
        wy0 = max(0, y - pad)
        wx1 = min(img_w, x + w + pad)
        wy1 = min(img_h, y + h + pad)
        if wx1 <= wx0 or wy1 <= wy0:
            results.append(_missing_result(d))
            continue

        obs = (fg[wy0:wy1, wx0:wx1] > 0).astype(np.float32)
        unclaimed = (~claimed[wy0:wy1, wx0:wx1]).astype(np.float32)
        if obs.shape[0] < h or obs.shape[1] < w:
            pad_h = max(0, h - obs.shape[0])
            pad_w = max(0, w - obs.shape[1])
            obs = np.pad(obs, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=0.0)
            unclaimed = np.pad(
                unclaimed, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=0.0
            )

        tmpl = np.ones((h, w), dtype=np.float32)
        a_map = cv2.matchTemplate(obs * unclaimed, tmpl, cv2.TM_CCORR)
        b_map = cv2.matchTemplate(unclaimed, tmpl, cv2.TM_CCORR)

        nx = x - wx0
        ny = y - wy0
        yy, xx = np.indices(a_map.shape)
        in_range = (
            (np.abs(yy - ny) <= pad)
            & (np.abs(xx - nx) <= pad)
            & (b_map >= 0.15 * w * h)
        )
        if not np.any(in_range):
            results.append(_missing_result(d))
            continue

        cost = np.where(in_range, b_map - 2.0 * a_map, np.inf)
        cmin = float(cost.min())
        tied = cost <= cmin + 0.01 * w * h

        n_cc, cc = cv2.connectedComponents(tied.astype(np.uint8))
        if n_cc > 2:
            best_c = 1
            best_d = np.inf
            for ci in range(1, n_cc):
                ys_c, xs_c = np.nonzero(cc == ci)
                dist = float(np.hypot(ys_c - ny, xs_c - nx).min())
                if dist < best_d:
                    best_d = dist
                    best_c = ci
            tied = cc == best_c

        ys_t, xs_t = np.nonzero(tied)
        cy_ = float(ys_t.mean())
        cx_ = float(xs_t.mean())
        j_y = int(np.clip(round(cy_), 0, a_map.shape[0] - 1))
        j_x = int(np.clip(round(cx_), 0, a_map.shape[1] - 1))
        ev = float((2.0 * a_map[j_y, j_x] - b_map[j_y, j_x]) / max(float(b_map[j_y, j_x]), 1.0))

        dx_mm = float((cx_ - nx) / ppm)
        dy_mm = float((cy_ - ny) / ppm)
        offset_mm = float(np.hypot(dx_mm, dy_mm))

        res_x, res_y, axis_tag = _detect_packed_row_axes(
            d, spec.devices, rect_lab, ppm, tied
        )

        if ev < tol.present_evidence:
            results.append(
                _missing_result(
                    d,
                    evidence=ev,
                    res_x=res_x,
                    res_y=res_y,
                    axis_tag=axis_tag,
                )
            )
            continue

        note = ""
        if offset_mm > tol.warn_max_mm:
            status = "FAIL"
        elif offset_mm > tol.ok_max_mm:
            status = "WARN"
        elif not res_x or not res_y:
            status = "UNRESOLVED_ALONG_ROW"
            note = "touching look-alike neighbors; shift along row cannot be resolved"
        else:
            status = "OK"

        results.append(
            DeviceResult(
                ref=d.ref,
                library_id=d.library_id,
                part_number=d.part_number,
                status=status,
                expected_mm=(
                    float(d.x_mm),
                    float(d.y_mm),
                    float(d.width_mm),
                    float(d.height_mm),
                ),
                dx_mm=dx_mm,
                dy_mm=dy_mm,
                offset_mm=offset_mm,
                evidence=ev,
                position_resolvable_x=res_x,
                position_resolvable_y=res_y,
                position_resolvable_along_axis=axis_tag,
                note=note,
            )
        )

    return results


def compute_verdict(reg: Registration, devices: list[DeviceResult]) -> str:
    """Compute overall check verdict from registration and device statuses."""

    if not reg.ok:
        return "NOT_REGISTERED"
    if any(d.status in ("FAIL", "MISSING") for d in devices):
        return "FAIL"
    if any(d.status in ("WARN", "UNRESOLVED_ALONG_ROW") for d in devices):
        return "WARN"
    return "PASS"
