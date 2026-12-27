"""Local OCR for shop electrical drawings.

Tesseract is a general page reader. A schematic is a different page: short
device tags, wire numbers, terminal and cable ids, and a title block. The
glyphs are small, sometimes turned a quarter turn, and often crossed by a
wire or sitting on a blue sheet.

A full print is read by PP-OCR weights from PaddleOCR, running on this PC
through ONNX Runtime (see ``ppocr.py``). A tight crop, the kind the importer
cuts around one tag, still uses the glyph matcher below: rules come out, the
ink is cut into glyphs, and each glyph is matched to a prototype bank built
from the DejaVu fonts in this repo, OpenCV's stroke fonts, and the usual
Windows UI fonts when those files are on the machine. No image leaves the
process.

It is not a claim to beat Tesseract or Paddle. ``scripts/bench_electrical_ocr.py``
measures that. The importer still decides which tokens are tags and wire
numbers; this module only returns words and boxes.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from panelcad.ocr.tesseract_engine import _unmap_point
from panelcad.ocr.types import OcrSpan

_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-:/."
_CANVAS_W = 16
_CANVAS_H = 24
_MIN_NCC = 0.40
# A gap wider than this, relative to the glyph height, starts a new word.
_WORD_GAP = 0.42
_SOURCE = "electrical"
# A wire number is digits. These glyphs are the usual misreads of a digit, and
# only get rewritten when the rest of the word is already numeric. 10M stays
# 10M. 1O4 becomes 104.
_DIGIT_LOOKALIKE = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})
_DESIGNATION_LEFT = re.compile(r"^[A-Z]{1,6}\d{1,4}(?:-\d{1,4})?$")
_DESIGNATION_RIGHT = re.compile(r"^\d{1,4}$")

_Bank = tuple[np.ndarray, np.ndarray, list[str], np.ndarray, list[str], np.ndarray]
_BANK: _Bank | None = None


@dataclass
class _Glyph:
    label: str
    confidence: float
    x: int
    y: int
    w: int
    h: int

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0


class ElectricalOcr:
    """Glyph matcher for tags, wire numbers, and title-block words."""

    name = _SOURCE

    def available(self) -> bool:
        return True

    def recognize(
        self,
        image: np.ndarray | Image.Image,
        *,
        psm: int = 6,
        whitelist: str | None = None,
        rotations: tuple[int, ...] = (0,),
        upright: bool = False,
    ) -> list[OcrSpan]:
        arr = _as_array(image)
        if arr.size == 0 or min(arr.shape[:2]) < 6:
            return []
        allowed = _allowed(whitelist)
        mode = _mode(psm)
        if mode == "page" and min(arr.shape[:2]) >= 900:
            from panelcad.ocr.ppocr import read_print

            try:
                printed = read_print(arr, upright=bool(upright) and tuple(rotations) == (0,))
            except TypeError:
                printed = read_print(arr)
            if printed is not None:
                if allowed is not None:
                    printed = [span for span in printed if any(ch.upper() in allowed for ch in span.text)]
                return printed
        found: list[OcrSpan] = []
        for rotation in rotations:
            if rotation not in {0, 90, 180, 270}:
                continue
            turned, applied = _upright_view(arr, rotation)
            spans = _read_upright(turned, mode=mode, allowed=allowed, rotation=rotation)
            found.extend(_unmap_spans(spans, applied, arr.shape[1], arr.shape[0]))
        return _suppress_overlaps(found)


def _suppress_overlaps(spans: list[OcrSpan]) -> list[OcrSpan]:
    """Keep an upright word. A turned read fills ink the upright pass missed.

    A single turned glyph can score as high as a real word and sit on the
    same pixels. That must not replace SHEET or OF. A turned word replaces
    an upright fragment only when the upright read was already weak.
    """

    upright = [span for span in spans if span.rotation == 0 and span.confidence >= 0.62]
    kept = list(upright)
    rest = [span for span in spans if span not in upright]
    for span in sorted(rest, key=lambda item: (item.confidence * max(len(item.text), 1)), reverse=True):
        x0 = span.left
        y0 = span.top
        x1 = x0 + span.width
        y1 = y0 + span.height
        overlapped = False
        for other in kept:
            ox0 = other.left
            oy0 = other.top
            ox1 = ox0 + other.width
            oy1 = oy0 + other.height
            if x1 <= ox0 or ox1 <= x0 or y1 <= oy0 or oy1 <= y0:
                continue
            if _iou(span, other) > 0.3:
                overlapped = True
                break
        if overlapped:
            continue
        kept.append(span)
    return kept


def _iou(left: OcrSpan, right: OcrSpan) -> float:
    x0 = max(left.left, right.left)
    y0 = max(left.top, right.top)
    x1 = min(left.left + left.width, right.left + right.width)
    y1 = min(left.top + left.height, right.top + right.height)
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    if inter <= 0:
        return 0.0
    area = left.width * left.height + right.width * right.height - inter
    if area <= 0:
        return 0.0
    return inter / area


def _mode(psm: int) -> str:
    if psm in {8, 10}:
        return "word"
    if psm in {7, 13}:
        return "line"
    return "page"


def _allowed(whitelist: str | None) -> set[str] | None:
    if not whitelist:
        return None
    return {ch.upper() for ch in whitelist if not ch.isspace()}


def _as_array(image: np.ndarray | Image.Image) -> np.ndarray:
    if isinstance(image, Image.Image):
        return np.asarray(image.convert("RGB"))
    return np.asarray(image)


def _upright_view(image: np.ndarray, text_rotation: int) -> tuple[np.ndarray, int]:
    """Rotate so clockwise-turned text stands upright.

    The returned angle is the clockwise rotation applied to the image. Boxes
    read on this view are mapped back by the inverse.
    """

    applied = (360 - int(text_rotation)) % 360
    return _rotate_cw(image, applied), applied


def _rotate_cw(image: np.ndarray, degrees: int) -> np.ndarray:
    if degrees == 90:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    if degrees == 180:
        return cv2.rotate(image, cv2.ROTATE_180)
    if degrees == 270:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


def _unmap_spans(spans: list[OcrSpan], applied_cw: int, width: int, height: int) -> list[OcrSpan]:
    if applied_cw == 0:
        return spans
    mapped: list[OcrSpan] = []
    for span in spans:
        corners = (
            (span.left, span.top),
            (span.left + span.width - 1, span.top),
            (span.left, span.top + span.height - 1),
            (span.left + max(span.width - 1, 0), span.top + max(span.height - 1, 0)),
        )
        points = [_unmap_point(x, y, applied_cw, width, height) for x, y in corners]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        left = max(0, min(xs))
        top = max(0, min(ys))
        right = min(width - 1, max(xs))
        bottom = min(height - 1, max(ys))
        mapped.append(
            OcrSpan(
                text=span.text,
                left=int(left),
                top=int(top),
                width=int(max(1, right - left + 1)),
                height=int(max(1, bottom - top + 1)),
                confidence=span.confidence,
                rotation=span.rotation,
                source=span.source,
            )
        )
    return mapped


def _read_upright(
    image: np.ndarray,
    *,
    mode: str,
    allowed: set[str] | None,
    rotation: int,
) -> list[OcrSpan]:
    gray = _gray(image)
    if gray.size == 0 or float(cv2.meanStdDev(gray)[1][0, 0]) < 3.0:
        return []
    ink = _ink(gray)
    # A tag on a sheet is a few hundred dark pixels, not a percentage of the page.
    ink_count = cv2.countNonZero(ink)
    if ink_count < 25 or float(ink_count) / float(ink.size) > 0.72:
        return []
    ink = _suppress_rules(ink)
    boxes = _glyph_boxes(ink, mode)
    if not boxes:
        return []
    features = [_feature_at(gray, ink, x, y, w, h) for x, y, w, h in boxes]
    predictions = _classify_batch(features)
    glyphs: list[_Glyph] = []
    for (x, y, w, h), (label, confidence) in zip(boxes, predictions):
        if allowed is not None and label not in allowed:
            continue
        if confidence < _MIN_NCC:
            continue
        glyphs.append(_Glyph(label, confidence, x, y, w, h))
    if not glyphs:
        return []
    if mode == "word":
        groups = [sorted(glyphs, key=lambda item: item.x)]
        return _spans(groups, rotation, spaces=False)
    if mode == "line":
        ordered = sorted(glyphs, key=lambda item: item.x)
        return _spans(_split_words(ordered), rotation, spaces=False)
    lines = _cluster_lines(glyphs)
    spans: list[OcrSpan] = []
    for line in lines:
        ordered = sorted(line, key=lambda item: item.x)
        spans.extend(_spans(_split_words(ordered), rotation, spaces=False))
    return _join_designations(spans)


def _hist_quantile_from_cdf(cdf: np.ndarray, total: int, q: float) -> float:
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


def _gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        gray = image
    elif image.ndim == 3:
        channels = image.shape[2]
        if channels == 4:
            image = image[:, :, :3]
        # Callers pass RGB (PIL) or a single gray plane. OpenCV samples in this
        # package are RGB as well.
        gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    else:
        return np.zeros((1, 1), np.uint8)
    if gray.dtype != np.uint8:
        gray = np.clip(gray, 0, 255).astype(np.uint8)
    total = int(gray.size)
    if total == 0:
        return gray
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    cdf = np.cumsum(hist, dtype=np.int64)
    mid1 = (total - 1) // 2
    mid2 = total // 2
    median = 0.5 * (
        int(np.searchsorted(cdf, mid1, side="right"))
        + int(np.searchsorted(cdf, mid2, side="right"))
    )
    # A blue sheet or a dark photo has light ink. Flip so ink is dark.
    if median < 115.0:
        gray = 255 - gray
        hist = hist[::-1]
        cdf = np.cumsum(hist, dtype=np.int64)
    low = _hist_quantile_from_cdf(cdf, total, 2.0)
    high = _hist_quantile_from_cdf(cdf, total, 98.0)
    if high > low + 18.0:
        vals = np.arange(256, dtype=np.float32)
        lut = np.clip((vals - low) * (255.0 / (high - low)), 0, 255).astype(np.uint8)
        gray = cv2.LUT(gray, lut)
    return gray


def _ink(gray: np.ndarray) -> np.ndarray:
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    _thr, binary = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return binary


def _rule_kernel(length: int) -> int:
    proportional = max(28, int(length * 0.45))
    if length >= 2000:
        return min(proportional, 220)
    return proportional


def _suppress_rules(ink: np.ndarray) -> np.ndarray:
    """Drop long straight rules. A wire through a digit is one of those rules."""

    height, width = ink.shape
    rules: np.ndarray | None = None
    vert_rules: np.ndarray | None = None
    # A rule runs a long way across the crop. A glyph stem does not. The
    # importer enlarges a tag before this runs, so a short kernel would delete
    # the upright of a "1".
    # A full sheet only needs a short kernel: wires are long and letters are not.
    # An enlarged word crop is the opposite, so the kernel has to stay taller
    # than the digit stem or a "1" disappears.
    if width >= 28:
        kernel = _rule_kernel(width)
        row_sums = cv2.reduce(ink, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
        active_rows = np.flatnonzero(row_sums >= kernel * 255)
        if active_rows.size > 0:
            sub = np.ascontiguousarray(ink[active_rows, :])
            horiz_sub = cv2.morphologyEx(
                sub, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kernel, 1))
            )
            if cv2.countNonZero(horiz_sub) > 0:
                rules = np.zeros_like(ink)
                rules[active_rows, :] = horiz_sub
    if height >= 40:
        kernel = _rule_kernel(height)
        col_sums = cv2.reduce(ink, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
        active_cols = np.flatnonzero(col_sums >= kernel * 255)
        if active_cols.size > 0:
            sub = np.ascontiguousarray(ink[:, active_cols])
            vert_sub = cv2.morphologyEx(
                sub, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, kernel))
            )
            if cv2.countNonZero(vert_sub) > 0:
                vert_rules = np.zeros_like(ink)
                vert_rules[:, active_cols] = vert_sub
                if rules is None:
                    rules = vert_rules.copy()
                else:
                    rules[:, active_cols] = cv2.bitwise_or(rules[:, active_cols], vert_sub)
    if rules is None:
        return ink
    cleaned = cv2.subtract(ink, rules)
    # Join a glyph only where a rule cut it. Other letters keep their original gap.
    closed = cv2.morphologyEx(cleaned, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 5)))
    bridge = cv2.dilate(rules, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 5)))
    out = cv2.bitwise_or(cleaned, cv2.bitwise_and(closed, bridge))
    if vert_rules is not None:
        # Restore pixels strictly inside a removed vertical rule where ink sits
        # directly on both sides (such as a filled terminal pin dot bisected by
        # its phase conductor), so one dot does not split into two 'I' crescents.
        closed_h = cv2.morphologyEx(out, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (13, 1)))
        out = cv2.bitwise_or(out, cv2.bitwise_and(closed_h, vert_rules))
    return out


def _glyph_boxes(ink: np.ndarray, mode: str) -> list[tuple[int, int, int, int]]:
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(ink, 8)
    if count > 4000 or count <= 1:
        return []
    height, width = ink.shape
    body = stats[1:]
    xs = body[:, cv2.CC_STAT_LEFT]
    ys = body[:, cv2.CC_STAT_TOP]
    ws = body[:, cv2.CC_STAT_WIDTH]
    hs = body[:, cv2.CC_STAT_HEIGHT]
    areas = body[:, cv2.CC_STAT_AREA]
    keep = (areas >= 8) & (hs >= 4) & (ws >= 1)
    if mode == "page":
        # A full sheet uses a low cap so a symbol box is not a glyph. A
        # tight crop is mostly the word, so the same cap would drop it.
        max_h = height * 0.92 if height < 200 else max(64.0, height * 0.18)
        keep &= (hs <= max_h) & (ws <= width * 0.5) & ~((hs <= 3) & (ws > 36)) & ~((ws <= 5) & (hs > 24))
    else:
        keep &= ~((hs > height * 0.96) & (ws > width * 0.96))
    raw = [
        (int(row[0]), int(row[1]), int(row[2]), int(row[3]))
        for row in body[keep, :4].tolist()
    ]
    raw = _merge_stacked_dots(raw)
    return _split_wide(ink, raw)


def _merge_stacked_dots(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """A colon is two dots. Stack them into one glyph before classification."""

    if len(boxes) < 2:
        return boxes
    heights = sorted(box[3] for box in boxes)
    typical = heights[len(heights) // 2]
    dot_limit = typical * 0.7
    dot_widths = [box[2] for box in boxes if box[3] < dot_limit]
    if not dot_widths:
        return boxes
    max_dot_w = max(dot_widths)
    gap_limit = typical * 0.8
    used = [False] * len(boxes)
    merged: list[tuple[int, int, int, int]] = []
    order = sorted(range(len(boxes)), key=lambda index: (boxes[index][0], boxes[index][1]))
    n_order = len(order)
    for pos in range(n_order):
        index = order[pos]
        if used[index]:
            continue
        x, y, w, h = boxes[index]
        if h >= dot_limit:
            merged.append((x, y, w, h))
            used[index] = True
            continue
        partner = None
        x_stop = x + w * 0.5 + max_dot_w
        cx = x + w / 2.0
        for pos2 in range(pos + 1, n_order):
            other = order[pos2]
            if used[other]:
                continue
            ox, oy, ow, oh = boxes[other]
            if ox > x_stop:
                break
            if oh >= dot_limit:
                continue
            if abs(cx - (ox + ow / 2.0)) > max(w, ow):
                continue
            gap = max(y, oy) - min(y + h, oy + oh)
            if -2 <= gap <= gap_limit:
                partner = other
                break
        if partner is None:
            merged.append((x, y, w, h))
            used[index] = True
            continue
        ox, oy, ow, oh = boxes[partner]
        x0 = min(x, ox)
        y0 = min(y, oy)
        x1 = max(x + w, ox + ow)
        y1 = max(y + h, oy + oh)
        merged.append((x0, y0, x1 - x0, y1 - y0))
        used[index] = True
        used[partner] = True
    return merged


def _split_wide(ink: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Split a blob that is wide enough to be two touching glyphs."""

    pieces: list[tuple[int, int, int, int]] = []
    for x, y, w, h in boxes:
        if w < h * 1.25 or w < 12:
            pieces.append((x, y, w, h))
            continue
        column = ink[y : y + h, x : x + w].sum(axis=0).astype(np.float32)
        if column.size < 8:
            pieces.append((x, y, w, h))
            continue
        peak = float(np.percentile(column, 80))
        if peak <= 0:
            continue
        valley = column < peak * 0.18
        cuts = _valley_spans(valley)
        # A cut near either end is the side bearing, not a letter boundary.
        inner = [span for span in cuts if span[0] > w * 0.18 and span[1] < w * 0.82]
        if not inner:
            pieces.append((x, y, w, h))
            continue
        edges = [0]
        for start, stop in inner:
            edges.append((start + stop) // 2)
        edges.append(w)
        for left, right in zip(edges, edges[1:]):
            if right - left < 2:
                continue
            piece = ink[y : y + h, x + left : x + right]
            ys, xs = np.where(piece > 0)
            if len(xs) == 0:
                continue
            pieces.append(
                (
                    x + left + int(xs.min()),
                    y + int(ys.min()),
                    int(xs.max() - xs.min() + 1),
                    int(ys.max() - ys.min() + 1),
                )
            )
    return pieces


def _valley_spans(valley: np.ndarray) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for index, on in enumerate(valley.tolist()):
        if on and start is None:
            start = index
        elif not on and start is not None:
            if index - start >= 1:
                spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, len(valley)))
    return spans


def _cluster_lines(glyphs: list[_Glyph]) -> list[list[_Glyph]]:
    lines: list[list[_Glyph]] = []
    centers: list[float] = []
    heights: list[float] = []
    for glyph in sorted(glyphs, key=lambda item: (item.cy, item.x)):
        placed = False
        for index, line in enumerate(lines):
            if abs(glyph.cy - centers[index]) <= 0.55 * max(glyph.h, heights[index]):
                line.append(glyph)
                centers[index] = sum(item.cy for item in line) / len(line)
                heights[index] = sum(item.h for item in line) / len(line)
                placed = True
                break
        if not placed:
            lines.append([glyph])
            centers.append(glyph.cy)
            heights.append(float(glyph.h))
    return lines


def _split_words(glyphs: list[_Glyph]) -> list[list[_Glyph]]:
    if not glyphs:
        return []
    groups = [[glyphs[0]]]
    for previous, glyph in zip(glyphs, glyphs[1:]):
        gap = glyph.x - (previous.x + previous.w)
        if gap > _WORD_GAP * max(previous.h, glyph.h, 1):
            groups.append([glyph])
        else:
            groups[-1].append(glyph)
    return groups


def _spans(groups: list[list[_Glyph]], rotation: int, *, spaces: bool) -> list[OcrSpan]:
    spans: list[OcrSpan] = []
    for group in groups:
        if not group:
            continue
        text = _wire_digits("".join(glyph.label for glyph in group))
        if spaces:
            text = " ".join(glyph.label for glyph in group)
        if not text:
            continue
        confidence = sum(glyph.confidence for glyph in group) / len(group)
        if confidence < _MIN_NCC:
            continue
        left = min(glyph.x for glyph in group)
        top = min(glyph.y for glyph in group)
        right = max(glyph.x + glyph.w for glyph in group)
        bottom = max(glyph.y + glyph.h for glyph in group)
        spans.append(
            OcrSpan(
                text=text,
                left=int(left),
                top=int(top),
                width=int(max(1, right - left)),
                height=int(max(1, bottom - top)),
                confidence=round(float(confidence), 4),
                rotation=rotation,
                source=_SOURCE,
            )
        )
    return spans


def _join_designations(spans: list[OcrSpan]) -> list[OcrSpan]:
    """Glue a suffix that the hyphen no longer connects.

    A ruled hyphen is removed with the wires, so M1 and 13 come back as two
    words a fraction of a glyph apart. They are one reference designation.
    """

    ordered = sorted(spans, key=lambda span: (span.top + span.height / 2, span.left))
    used: set[int] = set()
    merged: list[OcrSpan] = []
    for index, span in enumerate(ordered):
        if index in used:
            continue
        current = span
        progressed = True
        while progressed:
            progressed = False
            if not _DESIGNATION_LEFT.match(current.text):
                break
            for other_index, nxt in enumerate(ordered):
                if other_index == index or other_index in used:
                    continue
                height = max(current.height, nxt.height, 1)
                if abs((current.top + current.height / 2) - (nxt.top + nxt.height / 2)) > 0.45 * height:
                    continue
                gap = nxt.left - (current.left + current.width)
                if gap < -3 or gap > 1.15 * height:
                    continue
                if not _DESIGNATION_RIGHT.match(nxt.text):
                    continue
                if current.text.endswith("-"):
                    text = f"{current.text}{nxt.text}"
                else:
                    text = f"{current.text}-{nxt.text}"
                right = max(current.left + current.width, nxt.left + nxt.width)
                bottom = max(current.top + current.height, nxt.top + nxt.height)
                left = min(current.left, nxt.left)
                top = min(current.top, nxt.top)
                current = OcrSpan(
                    text=text,
                    left=left,
                    top=top,
                    width=max(1, right - left),
                    height=max(1, bottom - top),
                    confidence=min(current.confidence, nxt.confidence),
                    rotation=current.rotation,
                    source=current.source,
                )
                used.add(other_index)
                progressed = True
                break
        merged.append(current)
    return merged


def _wire_digits(text: str) -> str:
    """Rewrite a single digit lookalike inside a number. OL1 and L1 stay tags/phases."""

    if len(text) < 2:
        return text
    letters = [char for char in text if char.isalpha()]
    if len(letters) != 1:
        return text
    if not (any(char.isdigit() for char in text) and all(char.isdigit() or char in "OILSBZG" for char in text)):
        return text
    # Keep leading-letter phase/device marks (L1, S1, G1, B1, Z1) intact unless
    # the leading letter is O/I or precedes a leading-zero wire number (S02, G05).
    if text[0].isalpha() and not (text[0] in "OI" or (len(text) >= 3 and text[1] == "0")):
        return text
    return text.translate(_DIGIT_LOOKALIKE)


def _feature_at(gray: np.ndarray, ink: np.ndarray, x: int, y: int, w: int, h: int) -> np.ndarray:
    """A 4 px caption has no shape until the gray crop is enlarged."""

    if h >= 11:
        return _feature(ink[y : y + h, x : x + w])
    pad = 1
    y0, x0 = max(0, y - pad), max(0, x - pad)
    y1 = min(gray.shape[0], y + h + pad)
    x1 = min(gray.shape[1], x + w + pad)
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        return _feature(ink[y : y + h, x : x + w])
    enlarged = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    return _feature(_ink(enlarged))


def _feature(crop: np.ndarray) -> np.ndarray:
    binary = (crop > 0).astype(np.uint8)
    return _fit(binary).reshape(-1)


def _fit(binary: np.ndarray) -> np.ndarray:
    canvas = np.zeros((_CANVAS_H, _CANVAS_W), np.float32)
    x, y, width, height = cv2.boundingRect(binary)
    if width < 1 or height < 1:
        return canvas
    crop = binary[y : y + height, x : x + width]
    scale = min(_CANVAS_W / width, _CANVAS_H / height)
    resized_w = max(1, int(round(width * scale)))
    resized_h = max(1, int(round(height * scale)))
    resized = cv2.resize(crop, (resized_w, resized_h), interpolation=cv2.INTER_AREA)
    resized = (resized > 0.3).astype(np.float32)
    y0 = (_CANVAS_H - resized_h) // 2
    x0 = (_CANVAS_W - resized_w) // 2
    canvas[y0 : y0 + resized_h, x0 : x0 + resized_w] = resized
    return canvas


def _classify_batch(features: list[np.ndarray]) -> list[tuple[str, float]]:
    if not features:
        return []
    _centered, _norms, _labels, unit_bank, unique_labels, class_ids = _bank()
    if unit_bank.size == 0 or not unique_labels:
        return [("", 0.0)] * len(features)
    samples = np.stack(features).astype(np.float32)
    samples -= samples.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(samples, axis=1, keepdims=True) + 1e-6
    samples /= norms
    sims = unit_bank @ samples.T
    num_classes = len(unique_labels)
    class_scores = np.full((num_classes, len(features)), -np.inf, dtype=np.float32)
    np.maximum.at(class_scores, class_ids, sims)
    results: list[tuple[str, float]] = []
    for j in range(len(features)):
        col = class_scores[:, j]
        idx1 = int(np.argmax(col))
        score1 = float(col[idx1])
        label = unique_labels[idx1]
        if num_classes > 1:
            col[idx1] = -np.inf
            idx2 = int(np.argmax(col))
            score2 = float(col[idx2])
            label = _prefer_electrical_pair(label, unique_labels[idx2], score1 - score2)
        results.append((label, max(0.0, min(1.0, score1))))
    return results


def _classify(feature: np.ndarray) -> tuple[str, float]:
    return _classify_batch([feature])[0]


def _prefer_electrical_pair(label: str, second: str, margin: float) -> str:
    """A near tie between two lookalikes keeps the one shop text actually uses.

    The prototypes still decide. This only fires when the runner-up is close,
    and it does not add the held-out alphabet to the bank.
    """

    if margin < 0.10 and {label, second} == {"1", "I"}:
        return "1"
    # A coil circle turns the digit 1 into a hook that ties with J.
    if margin < 0.04 and label == "J" and second == "1":
        return "1"
    if margin < 0.12 and label == "O" and second == "Q":
        return "Q"
    return label


def _bank() -> _Bank:
    global _BANK
    if _BANK is None:
        _BANK = _build_bank()
    return _BANK


def _build_bank() -> _Bank:
    features: list[np.ndarray] = []
    labels: list[str] = []
    for label, crop in _prototypes():
        feat = _feature(crop)
        if float(feat.sum()) < 2:
            continue
        features.append(feat)
        labels.append(label)
    if not features:
        empty = np.zeros((0, _CANVAS_W * _CANVAS_H), np.float32)
        empty_1d = np.zeros((0,), np.float32)
        empty_ids = np.zeros((0,), np.int32)
        return empty, empty_1d, [], empty, [], empty_ids
    matrix = np.stack(features).astype(np.float32)
    centered = matrix - matrix.mean(axis=1, keepdims=True)
    norms = (np.linalg.norm(centered, axis=1) + 1e-6).astype(np.float32)
    unit_bank = np.ascontiguousarray((centered / norms[:, None]).astype(np.float32))
    unique_labels = list(dict.fromkeys(labels))
    label_to_id = {lbl: idx for idx, lbl in enumerate(unique_labels)}
    class_ids = np.array([label_to_id[lbl] for lbl in labels], dtype=np.int32)
    return centered, norms, labels, unit_bank, unique_labels, class_ids


def _prototypes() -> list[tuple[str, np.ndarray]]:
    found: list[tuple[str, np.ndarray]] = []
    for path in _font_files():
        for size in (32, 48):
            try:
                font = ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
            for char in _CHARSET:
                crop = _render_pil(char, font)
                if crop is not None:
                    found.append((char, crop))
                    thick = cv2.dilate(crop, np.ones((2, 2), np.uint8))
                    found.append((char, thick))
    for font, scale, thickness in (
        (cv2.FONT_HERSHEY_SIMPLEX, 1.5, 2),
        (cv2.FONT_HERSHEY_DUPLEX, 1.3, 2),
        (cv2.FONT_HERSHEY_COMPLEX, 1.15, 1),
        (cv2.FONT_HERSHEY_SIMPLEX, 1.1, 1),
    ):
        for char in _CHARSET:
            crop = _render_hershey(char, font, scale, thickness)
            if crop is not None:
                found.append((char, crop))
    return found


def _render_pil(char: str, font: ImageFont.ImageFont) -> np.ndarray | None:
    canvas = Image.new("L", (180, 180), 255)
    ImageDraw.Draw(canvas).text((16, 16), char, fill=0, font=font)
    ink = 255 - np.asarray(canvas)
    return _bbox(ink)


def _render_hershey(char: str, font: int, scale: float, thickness: int) -> np.ndarray | None:
    canvas = np.full((140, 140), 255, np.uint8)
    cv2.putText(canvas, char, (12, 100), font, scale, 0, thickness, cv2.LINE_AA)
    return _bbox((canvas < 210).astype(np.uint8) * 255)


def _bbox(ink: np.ndarray) -> np.ndarray | None:
    ys, xs = np.where(ink > 0)
    if len(xs) == 0:
        return None
    return ink[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]


def _font_files() -> list[Path]:
    """DejaVu from the repo, then the Windows fonts a shop PC actually has.

    Liberation and other Linux families are left out on purpose. The benchmark
    can draw with a face that is not in the bank and show that gap.
    """

    here = Path(__file__).resolve()
    roots = [
        here.parents[3] / "tests" / "fonts",
        Path.cwd() / "tests" / "fonts",
    ]
    names = ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")
    found: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        for name in names:
            path = root / name
            key = str(path)
            if path.is_file() and key not in seen:
                found.append(path)
                seen.add(key)
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for name in ("arial.ttf", "arialbd.ttf", "consola.ttf", "calibri.ttf", "segoeui.ttf", "cour.ttf"):
        path = Path(windir) / "Fonts" / name
        key = str(path)
        if path.is_file() and key not in seen:
            found.append(path)
            seen.add(key)
    return found
