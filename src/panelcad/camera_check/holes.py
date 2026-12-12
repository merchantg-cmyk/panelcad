"""Markerless corner-hole detector and coarse backplate quad finder."""

from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

MIN_VISIBLE_FRAC: float = 0.60
MAX_INVERTED_FRAC: float = 0.25
MIN_RIM_CONTRAST: float = 5.0

_GAUSS_SIGMA = 1.2
_ANG_BINS = 24


def _ensure_gray(image: np.ndarray) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 3:
        return cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    return arr


def _outward_gradients(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    g = cv2.GaussianBlur(gray, (0, 0), _GAUSS_SIGMA).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return g, gx, gy


def _sample_outward_grad(
    gx: np.ndarray,
    gy: np.ndarray,
    cx: float,
    cy: float,
    rs: np.ndarray,
    angle: float,
) -> np.ndarray:
    ca = math.cos(angle)
    sa = math.sin(angle)
    xs = (cx + rs * ca).astype(np.float32).reshape(-1, 1)
    ys = (cy + rs * sa).astype(np.float32).reshape(-1, 1)
    gxr = cv2.remap(gx, xs, ys, cv2.INTER_LINEAR).ravel()
    gyr = cv2.remap(gy, xs, ys, cv2.INTER_LINEAR).ravel()
    return np.maximum(gxr * ca + gyr * sa, 0.0)


def _parabolic_peak_offset(vals: np.ndarray, idx: int) -> float:
    denom = float(vals[idx - 1] - 2.0 * vals[idx] + vals[idx + 1])
    if abs(denom) < 1e-6:
        return 0.0
    offset = 0.5 * float(vals[idx - 1] - vals[idx + 1]) / denom
    return float(np.clip(offset, -0.5, 0.5))


def _angular_coverage(pts: np.ndarray, cx: float, cy: float) -> float:
    if len(pts) == 0:
        return 0.0
    ang = np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx)
    bins = np.unique(((ang + math.pi) / (2.0 * math.pi) * _ANG_BINS).astype(int) % _ANG_BINS)
    return float(len(bins)) / float(_ANG_BINS)


def _circle3(pts: np.ndarray) -> tuple[float, float, float] | None:
    (x1, y1), (x2, y2), (x3, y3) = pts
    denom = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(denom) < 1e-9:
        return None
    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3
    ux = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / denom
    uy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / denom
    r = float(math.hypot(x1 - ux, y1 - uy))
    if not (math.isfinite(ux) and math.isfinite(uy) and math.isfinite(r) and r > 0.0):
        return None
    return (float(ux), float(uy), r)


def _circle_ls(pts: np.ndarray) -> tuple[float, float, float] | None:
    a = np.column_stack([2.0 * pts[:, 0], 2.0 * pts[:, 1], np.ones(len(pts), dtype=np.float64)])
    b = (pts ** 2).sum(axis=1)
    sol, *_ = np.linalg.lstsq(a, b, rcond=None)
    cx, cy = float(sol[0]), float(sol[1])
    r = float(math.sqrt(max(float(sol[2]) + cx * cx + cy * cy, 0.0)))
    if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(r) and r > 0.0):
        return None
    return (cx, cy, r)


def fit_circle_robust(
    pts: np.ndarray,
    iters: int = 60,
    tol: float = 1.5,
    seed: int = 0,
) -> tuple[tuple[float, float, float], np.ndarray] | None:
    """3-point RANSAC circle fit + algebraic least-squares refit on inliers."""

    pts_arr = np.asarray(pts, dtype=np.float64)
    if pts_arr.ndim != 2 or pts_arr.shape[1] != 2 or len(pts_arr) < 6:
        return None
    n = len(pts_arr)
    rng = np.random.default_rng(seed)
    best: tuple[float, float, float] | None = None
    best_in: np.ndarray | None = None
    best_count = 0
    for _ in range(iters):
        idx = rng.choice(n, 3, replace=False)
        circ = _circle3(pts_arr[idx])
        if circ is None:
            continue
        dists = np.abs(np.hypot(pts_arr[:, 0] - circ[0], pts_arr[:, 1] - circ[1]) - circ[2])
        inl = dists < tol
        count = int(inl.sum())
        if count > best_count:
            best = circ
            best_in = inl
            best_count = count
    if best is None or best_in is None or best_count < 6:
        return None
    refit = _circle_ls(pts_arr[best_in])
    if refit is None:
        return None
    return refit, best_in


def radial_refine(
    gray: np.ndarray,
    cx: float,
    cy: float,
    r_nom: float,
    n_rays: int = 72,
    span: float = 0.45,
) -> tuple[tuple[float, float, float] | None, int]:
    """Refine circle center/radius using positive outward radial gradient peaks."""

    if r_nom <= 1.0:
        return None, 0
    _, gx, gy = _outward_gradients(_ensure_gray(gray))
    lo = max(1.0, r_nom * (1.0 - span))
    hi = r_nom * (1.0 + span)
    steps = max(5, int((hi - lo) * 4.0) + 3)
    rs = np.linspace(lo, hi, steps)
    dr = float(rs[1] - rs[0])
    pts: list[tuple[float, float]] = []
    for k in range(n_rays):
        a = 2.0 * math.pi * k / n_rays
        v = _sample_outward_grad(gx, gy, cx, cy, rs, a)
        i = int(np.argmax(v))
        if 0 < i < len(rs) - 1 and v[i] > 12.0:
            rr = float(rs[i]) + _parabolic_peak_offset(v, i) * dr
            pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    if len(pts) < 12:
        return None, len(pts)
    res = fit_circle_robust(np.asarray(pts, dtype=np.float64), tol=1.0, seed=0)
    if res is None:
        return None, len(pts)
    return res[0], len(pts)


def ray_edge_points(
    gray: np.ndarray,
    cx: float,
    cy: float,
    r_ref: float,
    n_rays: int = 180,
    lo: float = 0.60,
    hi: float = 1.45,
) -> np.ndarray:
    """Collect sub-pixel rim points where outward radial gradient peaks above threshold."""

    if r_ref <= 1.0:
        return np.empty((0, 2), dtype=np.float64)
    _, gx, gy = _outward_gradients(_ensure_gray(gray))
    r_lo = max(1.0, lo * r_ref)
    r_hi = hi * r_ref
    steps = max(5, int((r_hi - r_lo) * 4.0) + 3)
    rs = np.linspace(r_lo, r_hi, steps)
    dr = float(rs[1] - rs[0])
    pts: list[tuple[float, float]] = []
    for k in range(n_rays):
        a = 2.0 * math.pi * k / n_rays
        v = _sample_outward_grad(gx, gy, cx, cy, rs, a)
        i = int(np.argmax(v))
        if 0 < i < len(rs) - 1 and v[i] > 10.0:
            rr = float(rs[i]) + _parabolic_peak_offset(v, i) * dr
            pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    if not pts:
        return np.empty((0, 2), dtype=np.float64)
    return np.asarray(pts, dtype=np.float64)


def _ellipse_res(ellipse: Any, pts: np.ndarray) -> np.ndarray:
    (cx, cy), (w, h), ang = ellipse
    a = max(float(w), 1e-3) / 2.0
    b = max(float(h), 1e-3) / 2.0
    t = math.radians(float(ang))
    ct, st = math.cos(t), math.sin(t)
    dx = pts[:, 0] - float(cx)
    dy = pts[:, 1] - float(cy)
    u = dx * ct + dy * st
    v = -dx * st + dy * ct
    return np.abs(np.sqrt((u / a) ** 2 + (v / b) ** 2) - 1.0) * (a + b) / 2.0


def _valid_ellipse(ellipse: Any) -> bool:
    (ex, ey), (w, h), ang = ellipse
    return (
        math.isfinite(ex)
        and math.isfinite(ey)
        and math.isfinite(w)
        and math.isfinite(h)
        and math.isfinite(ang)
        and w > 1e-3
        and h > 1e-3
    )


def fit_ellipse_robust(
    pts: np.ndarray,
    iters: int = 80,
    tol: float = 1.0,
    seed: int = 0,
) -> tuple[Any, np.ndarray] | None:
    """RANSAC cv2.fitEllipse + refit on inliers."""

    pts_arr = np.asarray(pts, dtype=np.float64)
    if pts_arr.ndim != 2 or pts_arr.shape[1] != 2 or len(pts_arr) < 8:
        return None
    rng = np.random.default_rng(seed)
    best: tuple[Any, int, np.ndarray] | None = None
    for _ in range(iters):
        idx = rng.choice(len(pts_arr), 6, replace=False)
        try:
            cand = cv2.fitEllipse(pts_arr[idx].astype(np.float32))
        except cv2.error:
            continue
        if not _valid_ellipse(cand):
            continue
        inl = _ellipse_res(cand, pts_arr) < tol
        count = int(inl.sum())
        if best is None or count > best[1]:
            best = (cand, count, inl)
    if best is None or best[1] < 8:
        return None
    ellipse, _, inl = best
    try:
        refit = cv2.fitEllipse(pts_arr[inl].astype(np.float32))
    except cv2.error:
        return ellipse, inl
    if _valid_ellipse(refit):
        return refit, inl
    return ellipse, inl


def ellipse_refine(
    gray: np.ndarray,
    cx: float,
    cy: float,
    r_nom_px: float,
) -> dict[str, Any] | None:
    """Fit an ellipse to outward radial gradient rim points around a candidate bore."""

    if r_nom_px <= 1.0:
        return None
    pts = ray_edge_points(gray, cx, cy, r_nom_px, n_rays=180, lo=0.60, hi=1.45)
    res = fit_ellipse_robust(pts, iters=80, tol=1.0, seed=0)
    if res is None:
        return None
    ellipse, inl = res
    (ex, ey), (w, h), ang = ellipse
    min_dim = min(float(w), float(h))
    max_dim = max(float(w), float(h))
    if min_dim < 0.55 * 2.0 * r_nom_px or max_dim > 1.6 * 2.0 * r_nom_px:
        return None
    inlier_pts = pts[inl]
    ang_cover = _angular_coverage(inlier_pts, float(ex), float(ey))
    if ang_cover < 0.45:
        return None
    rms_px = float(np.sqrt(np.mean(_ellipse_res(ellipse, inlier_pts) ** 2)))
    return {
        "cx": float(ex),
        "cy": float(ey),
        "axes": (float(w), float(h)),
        "angle": float(ang),
        "axis_ratio": float(min_dim / max_dim),
        "inlier_frac": float(inl.mean()),
        "ang_cover": float(ang_cover),
        "rms_px": rms_px,
    }


def _ellipse_radius_at(ellipse: dict[str, Any], angle: float) -> float:
    w, h = ellipse["axes"]
    a = max(float(w), 1e-3) / 2.0
    b = max(float(h), 1e-3) / 2.0
    t = math.radians(float(ellipse["angle"]))
    dt = angle - t
    denom = math.sqrt((math.cos(dt) / a) ** 2 + (math.sin(dt) / b) ** 2)
    return 1.0 / max(denom, 1e-6)


def bore_quality(
    gray: np.ndarray,
    cx: float,
    cy: float,
    r_nom_px: float,
    ellipse: dict[str, Any] | None = None,
    n_ang: int = 72,
) -> tuple[float, float, float]:
    """Measure visible rim fraction, rim contrast, and inverted-contrast fraction."""

    g, gx, gy = _outward_gradients(_ensure_gray(gray))
    hits = 0
    cons: list[float] = []
    rin_fracs = np.linspace(0.62, 0.85, 5)
    rout_fracs = np.linspace(1.15, 1.45, 5)
    for k in range(n_ang):
        a = 2.0 * math.pi * k / n_ang
        r_ref = _ellipse_radius_at(ellipse, a) if ellipse is not None else float(r_nom_px)
        r_ref = max(r_ref, 1.0)
        steps = max(9, int(0.38 * r_ref * 4.0) + 3)
        rs = np.linspace(0.82 * r_ref, 1.20 * r_ref, steps)
        v = _sample_outward_grad(gx, gy, cx, cy, rs, a)
        if float(np.max(v)) > 8.0:
            hits += 1
        ca, sa = math.cos(a), math.sin(a)
        rin = rin_fracs * r_ref
        rout = rout_fracs * r_ref
        vi = cv2.remap(
            g,
            (cx + rin * ca).astype(np.float32).reshape(-1, 1),
            (cy + rin * sa).astype(np.float32).reshape(-1, 1),
            cv2.INTER_LINEAR,
        )
        vo = cv2.remap(
            g,
            (cx + rout * ca).astype(np.float32).reshape(-1, 1),
            (cy + rout * sa).astype(np.float32).reshape(-1, 1),
            cv2.INTER_LINEAR,
        )
        cons.append(float(np.median(vo)) - float(np.median(vi)))
    cons_arr = np.asarray(cons, dtype=np.float64)
    visible_frac = float(hits) / float(n_ang)
    rim_contrast = float(np.median(cons_arr))
    inverted_frac = float((cons_arr < -12.0).mean())
    return visible_frac, rim_contrast, inverted_frac


def _empty_hole_result(reason: str) -> dict[str, Any]:
    return {
        "accepted": False,
        "cx": None,
        "cy": None,
        "r": None,
        "visible_frac": None,
        "rim_contrast": None,
        "inverted_frac": None,
        "rms_px": None,
        "reject_reason": reason,
    }


def _canny_candidates(
    roi: np.ndarray,
    x0: int,
    y0: int,
    seed_xy: tuple[float, float],
    search_r_px: float,
    r_nom_px: float,
) -> list[dict[str, float]]:
    rb = cv2.GaussianBlur(roi, (0, 0), 1.0)
    edges = cv2.Canny(rb, 25, 70)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    yy, xx = np.mgrid[0 : roi.shape[0], 0 : roi.shape[1]]
    cands: list[dict[str, float]] = []
    for cnt in contours:
        if len(cnt) < 12:
            continue
        pts = cnt.reshape(-1, 2).astype(np.float64)
        res = fit_circle_robust(pts, tol=1.2, seed=0)
        if res is None:
            continue
        (cx, cy, r), inl = res
        if not (0.55 * r_nom_px <= r <= 1.6 * r_nom_px):
            continue
        cover = _angular_coverage(pts[inl], cx, cy)
        if cover < 0.35:
            continue
        gx_c = cx + x0
        gy_c = cy + y0
        d = math.hypot(gx_c - seed_xy[0], gy_c - seed_xy[1])
        if d > search_r_px:
            continue
        rr = np.hypot(xx - cx, yy - cy)
        inner = roi[rr < 0.8 * r]
        outer = roi[(rr > 1.25 * r) & (rr < 1.9 * r)]
        if inner.size < 10 or outer.size < 10:
            continue
        contrast = float(np.median(outer)) - float(np.median(inner))
        if contrast <= 0.0:
            continue
        score = (
            cover * 2.0
            + contrast / 60.0
            - (d / max(search_r_px, 1.0)) * 0.8
            - abs(math.log(r / r_nom_px)) * 1.0
        )
        cands.append({"cx": gx_c, "cy": gy_c, "r": r, "score": score})

    for cand in cands:
        has_inner = any(
            other is not cand
            and other["r"] < 0.88 * cand["r"]
            and math.hypot(other["cx"] - cand["cx"], other["cy"] - cand["cy"]) < 0.25 * r_nom_px
            for other in cands
        )
        if has_inner:
            cand["score"] += 1.2
    return cands


def detect_hole(
    gray: np.ndarray,
    seed_xy: tuple[float, float],
    search_r_px: float,
    r_nom_px: float,
) -> dict[str, Any]:
    """Detect and verify a corner mounting hole bore near seed_xy."""

    try:
        g_img = _ensure_gray(gray)
        if (
            g_img.ndim != 2
            or g_img.size == 0
            or not (math.isfinite(seed_xy[0]) and math.isfinite(seed_xy[1]))
            or not (math.isfinite(search_r_px) and search_r_px > 1.0)
            or not (math.isfinite(r_nom_px) and r_nom_px > 1.0)
        ):
            return _empty_hole_result("invalid input for hole detection")

        h, w = g_img.shape[:2]
        x0 = max(0, int(math.floor(seed_xy[0] - search_r_px)))
        y0 = max(0, int(math.floor(seed_xy[1] - search_r_px)))
        x1 = min(w, int(math.ceil(seed_xy[0] + search_r_px)))
        y1 = min(h, int(math.ceil(seed_xy[1] + search_r_px)))
        roi = g_img[y0:y1, x0:x1]
        if roi.size == 0:
            return _empty_hole_result("search ROI outside image")

        cands = _canny_candidates(roi, x0, y0, seed_xy, search_r_px, r_nom_px)
        if cands:
            best = max(cands, key=lambda item: item["score"])
            cx, cy, r = best["cx"], best["cy"], best["r"]
            ref, _ = radial_refine(g_img, cx, cy, r)
            if (
                ref is not None
                and math.hypot(ref[0] - cx, ref[1] - cy) < 0.35 * r
                and 0.6 * r < ref[2] < 1.5 * r
            ):
                cx, cy, r = ref
        else:
            ref, _ = radial_refine(g_img, seed_xy[0], seed_xy[1], r_nom_px)
            if (
                ref is None
                or math.hypot(ref[0] - seed_xy[0], ref[1] - seed_xy[1]) > search_r_px
                or not (0.55 * r_nom_px <= ref[2] <= 1.6 * r_nom_px)
            ):
                return _empty_hole_result("no circular bore candidate found")
            cx, cy, r = ref

        el = ellipse_refine(g_img, cx, cy, r_nom_px)
        if el is not None and math.hypot(el["cx"] - cx, el["cy"] - cy) < 0.6 * r_nom_px:
            cx, cy = el["cx"], el["cy"]
            r = 0.25 * (el["axes"][0] + el["axes"][1])
            rms_px: float | None = el["rms_px"]
        else:
            el = None
            rms_px = None

        vf, mc, inv = bore_quality(g_img, cx, cy, r_nom_px, ellipse=el)
        accepted = (
            vf >= MIN_VISIBLE_FRAC
            and inv <= MAX_INVERTED_FRAC
            and mc >= MIN_RIM_CONTRAST
        )
        return {
            "accepted": bool(accepted),
            "cx": float(cx),
            "cy": float(cy),
            "r": float(r),
            "visible_frac": float(vf),
            "rim_contrast": float(mc),
            "inverted_frac": float(inv),
            "rms_px": rms_px,
            "reject_reason": "" if accepted else "bore rim occluded or washed out",
        }
    except (cv2.error, IndexError, KeyError, OverflowError, TypeError, ValueError):
        return _empty_hole_result("hole detection error")


def order_quad(pts: np.ndarray) -> list[tuple[float, float]]:
    """Order 4 quad vertices clockwise starting at top-left: (TL, TR, BR, BL)."""

    arr = np.asarray(pts, dtype=np.float64).reshape(4, 2)
    centroid = arr.mean(axis=0)
    angles = np.arctan2(arr[:, 1] - centroid[1], arr[:, 0] - centroid[0])
    cw = arr[np.argsort(angles)]
    tl_idx = int(np.argmin(cw[:, 0] + cw[:, 1]))
    ordered = np.roll(cw, -tl_idx, axis=0)
    return [(float(p[0]), float(p[1])) for p in ordered]


def _quad_from_mask(mask: np.ndarray, img_area: float) -> list[tuple[float, float]] | None:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    valid = [
        cnt
        for cnt in contours
        if 0.06 * img_area <= cv2.contourArea(cnt) <= 0.97 * img_area
    ]
    valid.sort(key=cv2.contourArea, reverse=True)
    for cnt in valid[:5]:
        hull = cv2.convexHull(cnt)
        hull_area = float(cv2.contourArea(hull))
        if not (0.06 * img_area <= hull_area <= 0.97 * img_area):
            continue
        perim = float(cv2.arcLength(hull, True))
        if perim <= 1.0:
            continue
        for eps in np.linspace(0.005, 0.08, 40):
            approx = cv2.approxPolyDP(hull, float(eps) * perim, True)
            if len(approx) != 4 or not cv2.isContourConvex(approx):
                continue
            approx_area = float(cv2.contourArea(approx))
            if approx_area < 0.06 * img_area or approx_area < 0.50 * hull_area:
                continue
            quad = order_quad(approx.reshape(4, 2))
            if quad[0][0] < quad[1][0] and quad[0][1] < quad[3][1]:
                return quad
    return None


def estimate_plate_quad(gray: np.ndarray) -> list[tuple[float, float]] | None:
    """Automatically locate the coarse backplate quadrilateral (TL, TR, BR, BL)."""

    g_img = _ensure_gray(gray)
    if g_img.ndim != 2 or g_img.size == 0:
        return None
    h, w = g_img.shape[:2]
    img_area = float(h * w)
    if img_area < 100.0:
        return None

    blurred = cv2.GaussianBlur(g_img, (0, 0), 3.0)
    k_size = max(15, min(45, int(round(0.015 * max(h, w))) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k_size, k_size))

    _, otsu = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    closed = cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, kernel)
    quad = _quad_from_mask(closed, img_area)
    if quad is not None:
        return quad

    edges = cv2.Canny(blurred, 25, 80)
    dilated = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    edge_closed = cv2.morphologyEx(dilated, cv2.MORPH_CLOSE, kernel)
    return _quad_from_mask(edge_closed, img_area)
