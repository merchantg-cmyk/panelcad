from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


_STANDARD_SHEETS_MM: tuple[tuple[str, float, float], ...] = (
    ("ANSI A", 279.4, 215.9),
    ("ANSI B", 431.8, 279.4),
    ("A3", 420.0, 297.0),
    ("A4", 297.0, 210.0),
)


@dataclass
class PreparedScan:
    image: Image.Image
    quarter_turns: int = 0
    deskew_deg: float = 0.0
    rectified: bool = False
    perspective_quad: list[tuple[float, float]] | None = None
    homography: list[list[float]] | None = None
    illumination_normalized: bool = False
    effective_dpi: tuple[float, float] | None = None
    source_dpi: tuple[float, float] | None = None
    sharp_image: Image.Image | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "quarter_turns": int(self.quarter_turns),
            "deskew_deg": round(float(self.deskew_deg), 2),
            "rectified": bool(self.rectified),
            "illumination_normalized": bool(self.illumination_normalized),
        }
        if self.perspective_quad is not None:
            data["perspective_quad"] = [
                [round(float(x), 2), round(float(y), 2)] for x, y in self.perspective_quad
            ]
        if self.homography is not None:
            data["homography"] = [
                [round(float(v), 6) for v in row] for row in self.homography
            ]
        if self.effective_dpi is not None:
            data["effective_dpi"] = [
                round(float(self.effective_dpi[0]), 2),
                round(float(self.effective_dpi[1]), 2),
            ]
        if self.source_dpi is not None:
            data["source_dpi"] = [
                round(float(self.source_dpi[0]), 2),
                round(float(self.source_dpi[1]), 2),
            ]
        return data

    def __iter__(self):
        yield self.image
        yield self.to_dict()

    def __getitem__(self, index: int) -> Any:
        return (self.image, self.to_dict())[index]

    def map_point(self, x: float, y: float) -> tuple[float, float]:
        if not self.homography:
            return float(x), float(y)
        H = np.asarray(self.homography, dtype=np.float64)
        pt = np.array([[[float(x), float(y)]]], dtype=np.float64)
        mapped = cv2.perspectiveTransform(pt, H)[0, 0]
        return float(mapped[0]), float(mapped[1])

    def unmap_point(self, x: float, y: float) -> tuple[float, float]:
        if not self.homography:
            return float(x), float(y)
        H = np.asarray(self.homography, dtype=np.float64)
        inv = np.linalg.inv(H)
        pt = np.array([[[float(x), float(y)]]], dtype=np.float64)
        mapped = cv2.perspectiveTransform(pt, inv)[0, 0]
        return float(mapped[0]), float(mapped[1])


def order_quad_corners(pts: np.ndarray) -> np.ndarray:
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    ordered = np.zeros((4, 2), dtype=np.float32)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(4)
    ordered[0] = pts[np.argmin(s)]     # top-left
    ordered[2] = pts[np.argmax(s)]     # bottom-right
    ordered[1] = pts[np.argmin(diff)]  # top-right
    ordered[3] = pts[np.argmax(diff)]  # bottom-left
    return ordered


def _quad_metrics(quad: np.ndarray, width: int, height: int) -> dict[str, float] | None:
    pts = order_quad_corners(quad)
    area = float(cv2.contourArea(pts))
    img_area = float(max(1, width * height))
    area_ratio = area / img_area
    if area_ratio < 0.22 or area_ratio > 0.985:
        return None
    if not cv2.isContourConvex(pts.astype(np.int32)):
        return None

    top_vec = pts[1] - pts[0]
    right_vec = pts[2] - pts[1]
    bottom_vec = pts[2] - pts[3]
    left_vec = pts[3] - pts[0]

    top_len = float(np.linalg.norm(top_vec))
    bottom_len = float(np.linalg.norm(bottom_vec))
    left_len = float(np.linalg.norm(left_vec))
    right_len = float(np.linalg.norm(right_vec))
    if min(top_len, bottom_len, left_len, right_len) < min(width, height) * 0.25:
        return None

    # Interior angles must be reasonably close to a rectangle (50..130 deg)
    edges = [top_vec, right_vec, pts[3] - pts[2], -left_vec]
    for i in range(4):
        u = -edges[(i - 1) % 4]
        v = edges[i]
        denom = float(np.linalg.norm(u) * np.linalg.norm(v))
        if denom <= 1e-6:
            return None
        cos_a = float(np.clip(np.dot(u, v) / denom, -1.0, 1.0))
        ang = math.degrees(math.acos(cos_a))
        if ang < 50.0 or ang > 130.0:
            return None

    top_ang = math.degrees(math.atan2(float(top_vec[1]), float(top_vec[0])))
    bottom_ang = math.degrees(math.atan2(float(bottom_vec[1]), float(bottom_vec[0])))
    left_ang = math.degrees(math.atan2(float(left_vec[0]), float(left_vec[1])))
    right_ang = math.degrees(math.atan2(float(right_vec[0]), float(right_vec[1])))

    horiz_convergence = abs(top_ang - bottom_ang)
    vert_convergence = abs(left_ang - right_ang)
    max_tilt = max(abs(top_ang), abs(bottom_ang), abs(left_ang), abs(right_ang))
    keystone = max(
        abs(top_len - bottom_len) / max(top_len, bottom_len, 1.0),
        abs(left_len - right_len) / max(left_len, right_len, 1.0),
    )

    margin = max(3.0, min(width, height) * 0.004)
    if (
        (pts[:, 0] < -margin).any()
        or (pts[:, 1] < -margin).any()
        or (pts[:, 0] > width + margin).any()
        or (pts[:, 1] > height + margin).any()
    ):
        return None

    return {
        "area_ratio": area_ratio,
        "keystone": keystone,
        "convergence_deg": max(horiz_convergence, vert_convergence),
        "max_tilt_deg": max_tilt,
        "top_len": top_len,
        "bottom_len": bottom_len,
        "left_len": left_len,
        "right_len": right_len,
    }


def _approx_quad_from_contour(cnt: np.ndarray) -> np.ndarray | None:
    hull = cv2.convexHull(cnt)
    peri = cv2.arcLength(hull, True)
    if peri <= 0:
        return None
    for eps_scale in (0.015, 0.02, 0.03, 0.04, 0.05, 0.06):
        approx = cv2.approxPolyDP(hull, eps_scale * peri, True)
        if len(approx) == 4:
            return order_quad_corners(approx.reshape(4, 2))
    return None


def _line_intersection(
    line1: tuple[float, float, float, float],
    line2: tuple[float, float, float, float],
) -> tuple[float, float] | None:
    x1, y1, x2, y2 = line1
    x3, y3, x4, y4 = line2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-6:
        return None
    px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
    py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
    return float(px), float(py)


def _detect_paper_sheet_quad(gray: np.ndarray) -> tuple[np.ndarray, dict[str, float]] | None:
    h, w = gray.shape[:2]
    border_strip = np.concatenate(
        [gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]]
    )
    # A paper sheet photographed on a desk/floor/panel door has non-white border pixels
    if float(np.percentile(border_strip, 25)) > 235.0:
        return None

    scale = min(1.0, 1000.0 / float(max(h, w)))
    small = (
        cv2.resize(gray, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else gray
    )
    sh, sw = small.shape[:2]
    blur = cv2.GaussianBlur(small, (7, 7), 0)

    candidates: list[tuple[float, np.ndarray, dict[str, float]]] = []
    otsu_val, _ = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    thresholds = sorted({int(otsu_val), int(np.percentile(blur, 35)), int(np.percentile(blur, 45))})
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))

    for thr in thresholds:
        if thr < 60 or thr > 235:
            continue
        mask = (blur >= thr).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in sorted(cnts, key=cv2.contourArea, reverse=True)[:3]:
            quad_small = _approx_quad_from_contour(cnt)
            if quad_small is None:
                continue
            quad = quad_small / float(scale)
            metrics = _quad_metrics(quad, w, h)
            if metrics is None:
                continue
            # Require either perspective keystone/convergence or a clear sheet tilt on background
            if (
                metrics["keystone"] < 0.012
                and metrics["convergence_deg"] < 0.75
                and metrics["max_tilt_deg"] < 0.6
                and metrics["area_ratio"] > 0.94
            ):
                continue
            score = metrics["area_ratio"] * (1.0 + min(0.5, metrics["keystone"] * 4.0 + metrics["convergence_deg"] * 0.05))
            candidates.append((score, quad, metrics))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_quad, best_metrics = candidates[0]
    return best_quad, best_metrics


def _outer_rule(
    lines: list[tuple[float, float, tuple[float, float, float, float]]],
    *,
    outward,
) -> tuple[float, float, float, float]:
    """The border segment: nearly as long as the longest, and farthest out.

    ``outward`` is ``min`` for the top and left bands and ``max`` for the
    bottom and right. A short title-block rule never outranks the frame. A
    long interior rail does not outrank a border that is still most of that
    length.
    """

    longest = max(item[0] for item in lines)
    floor = longest * 0.45
    pool = [item for item in lines if item[0] >= floor] or lines
    return outward(pool, key=lambda item: item[1])[2]


def _detect_border_frame_quad(gray: np.ndarray) -> tuple[np.ndarray, dict[str, float]] | None:
    h, w = gray.shape[:2]
    scale = min(1.0, 1200.0 / float(max(h, w)))
    small = (
        cv2.resize(gray, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else gray
    )
    sh, sw = small.shape[:2]
    norm_small, _ = normalize_illumination(small, force=True)
    inv = cv2.adaptiveThreshold(
        norm_small,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        31,
        10,
    )
    close_k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(inv, cv2.MORPH_CLOSE, close_k)

    # 1. Try contour approximation of the outer title-block/sheet frame
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for cnt in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
        quad_small = _approx_quad_from_contour(cnt)
        if quad_small is None:
            continue
        quad = quad_small / float(scale)
        metrics = _quad_metrics(quad, w, h)
        if metrics is None or metrics["area_ratio"] < 0.35 or metrics["area_ratio"] > 0.96:
            continue
        # Only perspective-warp a frame when it actually has keystone or non-parallel edges
        # (pure 2D rotations on white background have parallel opposite edges and are handled by deskew).
        if metrics["keystone"] >= 0.015 or metrics["convergence_deg"] >= 0.85:
            return quad, metrics
        # An intact full-sheet border contour with parallel opposite edges proves
        # there is no perspective keystone; do not fall through to 1-degree quantized
        # Hough lines that can hallucinate convergence on a plain skewed scan.
        if metrics["area_ratio"] >= 0.55:
            return None

    # 2. Fallback to outer extremal Hough lines (top, bottom, left, right border segments)
    lines = cv2.HoughLinesP(
        closed,
        1.0,
        np.pi / 180.0,
        threshold=max(60, int(min(sw, sh) * 0.18)),
        minLineLength=max(60, int(min(sw, sh) * 0.22)),
        maxLineGap=max(12, int(min(sw, sh) * 0.03)),
    )
    if lines is None:
        return None

    top_lines: list[tuple[float, float, tuple[float, float, float, float]]] = []
    bottom_lines: list[tuple[float, float, tuple[float, float, float, float]]] = []
    left_lines: list[tuple[float, float, tuple[float, float, float, float]]] = []
    right_lines: list[tuple[float, float, tuple[float, float, float, float]]] = []

    for raw in lines.reshape(-1, 4):
        x1, y1, x2, y2 = [float(v) / float(scale) for v in raw]
        length = math.hypot(x2 - x1, y2 - y1)
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
        if abs(ang) <= 25.0 or abs(abs(ang) - 180.0) <= 25.0:
            ymid = 0.5 * (y1 + y2)
            if ymid < h * 0.32:
                top_lines.append((length, ymid, (x1, y1, x2, y2)))
            elif ymid > h * 0.68:
                bottom_lines.append((length, ymid, (x1, y1, x2, y2)))
        elif 65.0 <= abs(ang) <= 115.0:
            xmid = 0.5 * (x1 + x2)
            if xmid < w * 0.32:
                left_lines.append((length, xmid, (x1, y1, x2, y2)))
            elif xmid > w * 0.68:
                right_lines.append((length, xmid, (x1, y1, x2, y2)))

    if not (top_lines and bottom_lines and left_lines and right_lines):
        return None

    # The sheet edge is the outer rule, not the longest ink in that band.
    # A net rail is longer than a skewed border segment, and a title-block
    # rule is shorter than the frame, so a line has to be nearly as long as
    # the longest in the band before its position can win.
    top_l = _outer_rule(top_lines, outward=min)
    bottom_l = _outer_rule(bottom_lines, outward=max)
    left_l = _outer_rule(left_lines, outward=min)
    right_l = _outer_rule(right_lines, outward=max)

    tl = _line_intersection(top_l, left_l)
    tr = _line_intersection(top_l, right_l)
    br = _line_intersection(bottom_l, right_l)
    bl = _line_intersection(bottom_l, left_l)
    if None in (tl, tr, br, bl):
        return None

    quad = order_quad_corners(np.array([tl, tr, br, bl], dtype=np.float32))
    metrics = _quad_metrics(quad, w, h)
    if metrics is None or metrics["area_ratio"] < 0.35 or metrics["area_ratio"] > 0.96:
        return None
    if metrics["keystone"] >= 0.015 or metrics["convergence_deg"] >= 0.85:
        return quad, metrics
    return None


def detect_sheet_quad(image_or_gray: Image.Image | np.ndarray) -> np.ndarray | None:
    if isinstance(image_or_gray, Image.Image):
        rgb = np.asarray(image_or_gray.convert("RGB"), dtype=np.uint8)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    elif image_or_gray.ndim == 3:
        gray = cv2.cvtColor(image_or_gray, cv2.COLOR_RGB2GRAY)
    else:
        gray = image_or_gray

    paper = _detect_paper_sheet_quad(gray)
    if paper is not None:
        return paper[0]
    border = _detect_border_frame_quad(gray)
    if border is not None:
        return border[0]
    return None


def rectify_perspective(
    image: Image.Image,
    quad: np.ndarray | None = None,
) -> tuple[Image.Image, list[tuple[float, float]] | None, list[list[float]] | None, bool]:
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]

    if quad is None:
        quad = detect_sheet_quad(gray)
    if quad is None:
        return image, None, None, False

    src_pts = order_quad_corners(quad)
    metrics = _quad_metrics(src_pts, w, h)
    if metrics is None:
        return image, None, None, False

    dst_w = int(round(max(metrics["top_len"], metrics["bottom_len"])))
    dst_h = int(round(max(metrics["left_len"], metrics["right_len"])))
    if dst_w < 64 or dst_h < 64:
        return image, None, None, False

    dst_pts = np.array(
        [
            [0.0, 0.0],
            [float(dst_w - 1), 0.0],
            [float(dst_w - 1), float(dst_h - 1)],
            [0.0, float(dst_h - 1)],
        ],
        dtype=np.float32,
    )
    H = cv2.getPerspectiveTransform(src_pts, dst_pts)
    warped = cv2.warpPerspective(
        rgb,
        H,
        (dst_w, dst_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    quad_list = [(float(pt[0]), float(pt[1])) for pt in src_pts]
    h_list = [[float(v) for v in row] for row in H]
    return Image.fromarray(warped), quad_list, h_list, True


def _hist_median_and_dark(gray: np.ndarray) -> tuple[float, float]:
    total = int(gray.size)
    if total <= 0:
        return 255.0, 0.0
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    cdf = np.cumsum(hist, dtype=np.int64)
    mid1 = (total - 1) // 2
    mid2 = total // 2
    v1 = int(np.searchsorted(cdf, mid1, side="right"))
    v2 = int(np.searchsorted(cdf, mid2, side="right"))
    median = 0.5 * (v1 + v2)
    dark = float(cdf[199]) / float(total)
    return median, dark


def _hist_quantile(cdf: np.ndarray, total: int, q: float) -> float:
    if total <= 1:
        return float(np.searchsorted(cdf, 0, side="right"))
    pos = (total - 1) * (q / 100.0)
    lo_idx = int(pos)
    hi_idx = min(total - 1, lo_idx + 1)
    frac = pos - lo_idx
    v_lo = int(np.searchsorted(cdf, lo_idx, side="right"))
    if hi_idx == lo_idx or frac == 0.0:
        return float(v_lo)
    v_hi = int(np.searchsorted(cdf, hi_idx, side="right"))
    return v_lo + frac * (v_hi - v_lo)


def normalize_illumination(
    gray_or_image: np.ndarray | Image.Image,
    *,
    force: bool = False,
) -> tuple[np.ndarray, bool]:
    if isinstance(gray_or_image, Image.Image):
        rgb = np.asarray(gray_or_image.convert("RGB"), dtype=np.uint8)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    elif gray_or_image.ndim == 3:
        gray = cv2.cvtColor(gray_or_image, cv2.COLOR_RGB2GRAY)
    else:
        gray = gray_or_image

    if gray.size == 0:
        return gray, False

    # A clean line drawing is already white. Rewriting it softens the tags.
    # A photo or a faded sheet has a lower median or a large dark region.
    if not force:
        median, dark = _hist_median_and_dark(gray)
        if median >= 248.0 and dark < 0.08:
            return gray, False

    h, w = gray.shape[:2]
    ksize = max(31, (min(h, w) // 16) | 1)
    if ksize % 2 == 0:
        ksize += 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    bg = cv2.GaussianBlur(bg, (0, 0), sigmaX=max(8.0, ksize * 0.25))

    bg_hist = cv2.calcHist([bg], [0], None, [256], [0, 256]).ravel()
    bg_cdf = np.cumsum(bg_hist, dtype=np.int64)
    bg_total = int(bg.size)
    p98 = _hist_quantile(bg_cdf, bg_total, 98.0)
    p5 = _hist_quantile(bg_cdf, bg_total, 5.0)
    bg_spread = p98 - p5
    if not force and bg_spread < 12.0 and p5 >= 238.0:
        return gray, False

    bg_safe = np.maximum(bg, 32)
    divided = cv2.divide(gray, bg_safe, scale=255)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(divided)
    # Blend divided and CLAHE so crisp background stays pure white while faint lines under shadows pop
    blended = cv2.addWeighted(divided, 0.65, enhanced, 0.35, 0)
    blended[divided >= 234] = 255
    return blended, True


def is_default_camera_dpi(
    dpi: tuple[float, float] | None,
    width_px: int,
    height_px: int,
    *,
    min_long_edge_px: int = 1600,
) -> bool:
    if max(int(width_px), int(height_px)) < min_long_edge_px:
        return False
    if dpi is None or dpi[0] is None or dpi[1] is None:
        return True
    xdpi, ydpi = float(dpi[0]), float(dpi[1])
    if xdpi <= 0 or ydpi <= 0:
        return True
    return xdpi <= 96.5 and ydpi <= 96.5


def normalize_camera_dpi(
    width_px: int,
    height_px: int,
    dpi: tuple[float, float] | None,
    *,
    sheet_mm: tuple[float, float] | None = None,
    min_long_edge_px: int = 1600,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None, bool]:
    source_dpi = (
        (round(float(dpi[0]), 2), round(float(dpi[1]), 2))
        if dpi and dpi[0] > 0 and dpi[1] > 0
        else None
    )
    if not is_default_camera_dpi(source_dpi, width_px, height_px, min_long_edge_px=min_long_edge_px):
        return source_dpi, source_dpi, False

    if sheet_mm is None:
        portrait = height_px > width_px
        long_px = max(width_px, height_px)
        short_px = min(width_px, height_px)
        ratio = long_px / max(short_px, 1)
        _, best_long, best_short = min(
            _STANDARD_SHEETS_MM,
            key=lambda item: abs((item[1] / item[2]) - ratio),
        )
        sheet_mm = (best_short, best_long) if portrait else (best_long, best_short)

    eff_x = round(float(width_px) * 25.4 / max(float(sheet_mm[0]), 1e-6), 2)
    eff_y = round(float(height_px) * 25.4 / max(float(sheet_mm[1]), 1e-6), 2)
    return (eff_x, eff_y), source_dpi, True


@lru_cache(maxsize=16)
def _probe_char_templates(font_px: int, bold: bool = False) -> dict[str, np.ndarray]:
    if bold:
        candidates = (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        )
    else:
        candidates = (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "C:/Windows/Fonts/DejaVuSans.ttf",
            "C:/Windows/Fonts/arial.ttf",
        )
    font_path = next((c for c in candidates if Path(c).exists()), None)
    font = (
        ImageFont.truetype(font_path, size=max(10, int(font_px)))
        if font_path
        else ImageFont.load_default()
    )
    tmpls: dict[str, np.ndarray] = {}
    for ch in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        canvas = Image.new("L", (96, 96), 0)
        ImageDraw.Draw(canvas).text((8, 8), ch, fill=255, font=font)
        arr = np.asarray(canvas, dtype=np.uint8)
        ys, xs = np.where(arr > 48)
        if len(xs):
            tmpls[ch] = (arr[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1] > 96).astype(np.float32)
    return tmpls


def fallback_probe_text_score(probe: Image.Image, tag_re: Any, title_re: Any) -> float:
    gray = np.asarray(probe.convert("L"), dtype=np.uint8)
    ink = (gray < 190).astype(np.uint8) * 255
    num, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    if num <= 1:
        return 0.0
    glyphs: list[tuple[int, int, int, int]] = []
    for i in range(1, num):
        gx = int(stats[i, cv2.CC_STAT_LEFT])
        gy = int(stats[i, cv2.CC_STAT_TOP])
        gw = int(stats[i, cv2.CC_STAT_WIDTH])
        gh = int(stats[i, cv2.CC_STAT_HEIGHT])
        area = int(stats[i, cv2.CC_STAT_AREA])
        if 3 <= gw <= 160 and 10 <= gh <= 180 and area >= 10 and gh < gray.shape[0] * 0.4 and gw < gray.shape[1] * 0.25:
            glyphs.append((gx, gy, gw, gh))
    if not glyphs or len(glyphs) > 600:
        return 0.0

    med_h = int(np.median([g[3] for g in glyphs]))
    t_reg = _probe_char_templates(max(16, min(72, med_h)), False)
    t_bold = _probe_char_templates(max(16, min(72, med_h)), True)
    decoded: list[dict[str, Any]] = []
    for gx, gy, gw, gh in glyphs:
        crop = (gray[gy : gy + gh, gx : gx + gw] < 195).astype(np.float32)
        best_ch, best_sc = "", -1.0
        for tmpls in (t_reg, t_bold):
            for ch, tmpl in tmpls.items():
                th, tw = tmpl.shape[:2]
                if abs((gw / max(gh, 1)) - (tw / max(th, 1))) > 0.20:
                    continue
                res = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_LINEAR)
                a, b = res - res.mean(), tmpl - tmpl.mean()
                denom = float(np.linalg.norm(a) * np.linalg.norm(b))
                if denom > 1e-6:
                    sc = float(np.sum(a * b) / denom)
                    if sc > best_sc:
                        best_sc, best_ch = sc, ch
        if best_sc >= 0.78 and best_ch:
            decoded.append({"x": gx, "y": gy, "w": gw, "h": gh, "ch": best_ch, "sc": best_sc})
    if not decoded:
        return 0.0

    decoded.sort(key=lambda g: (g["y"] // max(6, med_h // 2), g["x"]))
    used = [False] * len(decoded)
    words: list[list[dict[str, Any]]] = []
    for i, g in enumerate(decoded):
        if used[i]:
            continue
        used[i] = True
        line = [g]
        for j in range(i + 1, len(decoded)):
            if used[j]:
                continue
            cand = decoded[j]
            last = line[-1]
            same_y = abs((cand["y"] + cand["h"] * 0.5) - (last["y"] + last["h"] * 0.5)) <= max(4.0, last["h"] * 0.35)
            sim_h = abs(cand["h"] - last["h"]) <= max(4, int(last["h"] * 0.35))
            gap = cand["x"] - (last["x"] + last["w"])
            if same_y and sim_h and -2 <= gap <= max(3, int(last["h"] * 0.26)):
                line.append(cand)
                used[j] = True
        words.append(line)

    total = 0.0
    for w in words:
        w.sort(key=lambda g: g["x"])
        txt = "".join(g["ch"] for g in w)
        avg_sc = sum(g["sc"] for g in w) / len(w)
        min_sc = min(g["sc"] for g in w)
        if (tag_re.match(txt) or title_re.match(txt)) and avg_sc >= 0.82 and min_sc >= 0.78:
            total += avg_sc * 100.0
    return total
