"""Capture-mode OCR: photo crops and structured page reads.

Additive to the existing ``OcrSpan`` / ``get_engine`` surface. Capture mode
asks for one nameplate, wire marker, or terminal number at a time, or for a
full scan with a kind and a real rotation on every span. Unreadable ink comes
back as ``"?"``. The reader never invents a character it did not see.

On-device only: PP-OCR weights already shipped with the install, then the
configured electrical or Tesseract engine. No cloud OCR API.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

import cv2
import numpy as np
from PIL import Image, ImageOps

from panelcad.ocr.types import OcrSpan

log = logging.getLogger("panelcad.ocr.capture")

ImageLike = np.ndarray | Image.Image | str | Path
Rotation = Literal[0, 90, 180, 270]
SpanKind = Literal[
    "wire_label", "device_tag", "terminal_label", "part_number", "nameplate", "title", "text"
]
CropKind = Literal["auto", "wire_label", "device_tag", "terminal_label", "part_number", "nameplate"]
PageKind = Literal["auto", "schematic", "panel", "terminal", "io", "network", "photo"]
Backend = Literal["auto", "electrical", "tesseract"]

UNREADABLE = "?"

_ROTATIONS: tuple[Rotation, ...] = (0, 90, 180, 270)
_NOISE = re.compile(r"^[\W_]+$", re.UNICODE)
_STROKE_NOISE = frozenset({"-", ".", "I", "|", "l", "—", "–", "•", "·"})
_WIRE = re.compile(
    r"^(?:\d{1,5}|\d{1,2}-\d{1,2}|[A-Z]\d{3,5}|\d{3,5}[A-Z]|\d{1,4}T\d{1,2}|"
    r"\d{1,4}[BC]\d{0,4}[A-Z]?|\d{1,3}[BC]\*?)$"
)
_TERMINAL = re.compile(r"^(?:X\d{1,3}[-:]\d{1,3}|TB\d{1,3}[-:]\d{1,3}|X\d{1,3})$")
_DEVICE = re.compile(
    r"^(?:[A-Z]{1,6}-?\d{1,4}[A-Z]?|\d{1,4}[A-Z]{1,4}(?:-[A-Z0-9]{1,4})?|"
    r"[IQ]\d{1,3}\.[0-9X]\d{0,2}L?|PWS|HMI)$"
)
_PART = re.compile(
    r"^(?:P/?N[:.]?\s*)?(?=[A-Z0-9./-]*\d)[A-Z0-9]{2,}(?:[-/][A-Z0-9]{1,}){1,}$",
    re.IGNORECASE,
)
_NAMEPLATE = re.compile(
    r"(?:\b(?:INPUT|OUTPUT|MODEL|MADE IN|SUPPLIER|SERIAL|CAT(?:ALOG)?|"
    r"VOLTS?|AMPS?|HERTZ|VAC|VDC|HZ)\b|\d+\s*(?:VAC|VDC|VA|HZ|A|V)\b|"
    r"\d+V(?:\s*AC|\s*DC)?)",
    re.IGNORECASE,
)
_TITLE = re.compile(
    r"^(?:SHEET|SHT|PAGE|TITLE|DRAWING|DWG|REV|REVISION|OF|SCALE|DATE)$",
    re.IGNORECASE,
)
_PUNCT_KEEP = re.compile(r"[^A-Za-z0-9\-:/.+#]")
_SHORT_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-:/.]{0,15}")


@dataclass(frozen=True)
class CaptureSpan:
    """One text span in input-image pixels.

    text is "?" (UNREADABLE) when a text region was found but could not be read
    with enough confidence. A value is never guessed or completed.
    bbox_px is (x0, y0, x1, y1) on the image the caller passed in, after EXIF
    orientation is applied. rotation_deg is how far the glyphs are turned
    clockwise from upright left-to-right text. polygon keeps the detector's
    quadrilateral for skewed or perspective text, when there is one.
    """

    text: str
    bbox_px: tuple[int, int, int, int]
    confidence: float
    rotation_deg: Rotation = 0
    kind: SpanKind | None = None
    source: str = ""
    polygon: tuple[tuple[int, int], ...] | None = None

    @property
    def unreadable(self) -> bool:
        return self.text == UNREADABLE


@dataclass(frozen=True)
class DeskewInfo:
    applied: bool
    angle_deg: float = 0.0
    perspective: bool = False
    homography: tuple[tuple[float, float, float], ...] | None = None  # input px -> deskewed px


@dataclass(frozen=True)
class CaptureReadResult:
    spans: tuple[CaptureSpan, ...]
    backend: str  # backend that actually produced the spans
    width: int
    height: int
    deskew: DeskewInfo = field(default_factory=lambda: DeskewInfo(applied=False))
    elapsed_s: float = 0.0
    warnings: tuple[str, ...] = ()


def read_photo_crop(
    image: ImageLike,
    *,
    kind: CropKind = "auto",
    deskew: bool = True,
    box: tuple[int, int, int, int] | None = None,
    backend: Backend = "auto",
    min_confidence: float = 0.5,
    rotations: Sequence[Rotation] = (0, 90, 270, 180),
) -> CaptureReadResult:
    """Read one tight photo crop: nameplate, part number, wire label, terminal label.

    image may be a full photo when box is given; box is (x0, y0, x1, y1) in
    input pixels and returned bbox_px are mapped back to the full input image.
    deskew=True estimates in-plane skew and, for a 4-corner label, perspective,
    and rectifies the crop before reading. kind picks the reader and the
    post-processing: "nameplate"/"part_number" keep punctuation and keep each
    line as its own span; "wire_label"/"terminal_label" try the rotated passes
    and keep short alphanumeric tokens. Spans under min_confidence come back
    with text "?". backend="auto" uses electrical and falls back to tesseract
    only when the ONNX reader cannot load.
    """

    started = time.perf_counter()
    rgb, width, height = _load_rgb(image)
    warnings: list[str] = []
    crop, origin = _slice_box(rgb, box)
    deskew_info = DeskewInfo(applied=False)
    work = crop
    inverse: np.ndarray | None = None
    if deskew and work.size:
        work, deskew_info, inverse = _deskew_crop(work)

    tried = _normalize_rotations(rotations, kind)
    raw_spans, used_backend, raw_warnings = _read_oriented(
        work,
        rotations=tried,
        backend=backend,
        crop=True,
        min_confidence=min_confidence,
    )
    warnings.extend(raw_warnings)

    if _weak_read(raw_spans, min_confidence) and work.size:
        enhanced = _enhance_photo(work)
        extra, extra_backend, extra_warnings = _read_oriented(
            enhanced,
            rotations=tried,
            backend=backend,
            crop=True,
            min_confidence=min_confidence,
        )
        warnings.extend(extra_warnings)
        if _read_score(extra) > _read_score(raw_spans):
            raw_spans = extra
            used_backend = extra_backend
            warnings.append("enhancement_pass")

    mapped = [
        _map_span_to_input(span, origin=origin, inverse=inverse, full_size=(width, height))
        for span in raw_spans
    ]
    finished = _finalize_spans(
        mapped,
        crop_box=_crop_box_on_input(origin, crop.shape[1], crop.shape[0], width, height),
        image=crop,
        kind=kind,
        page_kind=None,
        min_confidence=min_confidence,
        classify=True,
        source=used_backend,
    )
    return CaptureReadResult(
        spans=tuple(finished),
        backend=used_backend,
        width=width,
        height=height,
        deskew=deskew_info,
        elapsed_s=time.perf_counter() - started,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def read_capture_page(
    image: ImageLike,
    *,
    page_kind: PageKind = "auto",
    backend: Backend = "auto",
    classify: bool = True,
    deskew: bool = False,
    min_confidence: float = 0.5,
) -> CaptureReadResult:
    """Read a full scan or photo and return structured spans.

    page_kind selects resolution/tiling and the kind heuristics. classify=True
    fills CaptureSpan.kind from text shape plus page_kind (e.g. "X1-3" on a
    terminal sheet -> terminal_label); otherwise kind stays None.
    """

    started = time.perf_counter()
    rgb, width, height = _load_rgb(image)
    warnings: list[str] = []
    work = rgb
    deskew_info = DeskewInfo(applied=False)
    inverse: np.ndarray | None = None
    if deskew and work.size:
        work, deskew_info, inverse = _deskew_crop(work)

    spans, used_backend, read_warnings = _read_page(work, page_kind=page_kind, backend=backend)
    warnings.extend(read_warnings)
    if page_kind == "photo" and _weak_read(spans, min_confidence) and work.size:
        enhanced = _enhance_photo(work)
        extra, extra_backend, extra_warnings = _read_page(
            enhanced, page_kind=page_kind, backend=backend
        )
        warnings.extend(extra_warnings)
        if _read_score(extra) > _read_score(spans):
            spans = extra
            used_backend = extra_backend
            warnings.append("enhancement_pass")

    mapped = [
        _map_span_to_input(span, origin=(0, 0), inverse=inverse, full_size=(width, height))
        for span in spans
    ]
    finished = _finalize_spans(
        mapped,
        crop_box=(0, 0, width, height),
        image=rgb,
        kind="auto",
        page_kind=page_kind,
        min_confidence=min_confidence,
        classify=classify,
        source=used_backend,
    )
    return CaptureReadResult(
        spans=tuple(finished),
        backend=used_backend,
        width=width,
        height=height,
        deskew=deskew_info,
        elapsed_s=time.perf_counter() - started,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def to_ocr_spans(spans: Sequence[CaptureSpan]) -> list[OcrSpan]:
    """Convert back to the existing panelcad.ocr.types.OcrSpan (left/top/width/height)."""

    converted: list[OcrSpan] = []
    for span in spans:
        x0, y0, x1, y1 = span.bbox_px
        converted.append(
            OcrSpan(
                text=span.text,
                left=int(x0),
                top=int(y0),
                width=max(1, int(x1) - int(x0)),
                height=max(1, int(y1) - int(y0)),
                confidence=float(span.confidence),
                rotation=int(span.rotation_deg),
                source=span.source,
            )
        )
    return converted


def classify_span_kind(
    text: str,
    *,
    page_kind: PageKind | None = None,
    crop_kind: CropKind | None = None,
) -> SpanKind:
    """Deterministic electrical kind from the token shape and the page/crop hint."""

    token = str(text or "").strip()
    if not token or token == UNREADABLE:
        if crop_kind and crop_kind != "auto":
            return crop_kind
        return "text"
    compact = token.replace(" ", "")
    upper = compact.upper()

    if crop_kind in {"nameplate", "part_number"} and (
        _NAMEPLATE.search(token) or _PART.match(upper) or ":" in token
    ):
        return crop_kind
    if _TITLE.match(token):
        return "title"
    if _TERMINAL.match(upper) or (
        page_kind == "terminal" and re.fullmatch(r"\d{1,3}", upper) is not None
    ):
        return "terminal_label"
    if crop_kind == "terminal_label" and _SHORT_TOKEN.fullmatch(compact):
        return "terminal_label"
    if _NAMEPLATE.search(token) and (page_kind == "photo" or crop_kind in {"auto", "nameplate", None}):
        return "nameplate"
    if _PART.match(upper) and not _DEVICE.match(upper) and not _WIRE.match(upper):
        return "part_number"
    if crop_kind == "part_number":
        return "part_number"
    if crop_kind == "nameplate":
        return "nameplate"
    if _DEVICE.match(upper) and not _WIRE.match(upper):
        return "device_tag"
    if crop_kind == "device_tag" and _SHORT_TOKEN.fullmatch(compact):
        return "device_tag"
    if _WIRE.match(upper) or (
        crop_kind == "wire_label" and re.fullmatch(r"[A-Z0-9\-]{1,8}", upper) is not None
    ):
        return "wire_label"
    if crop_kind == "wire_label":
        return "wire_label"
    return "text"


def _load_rgb(image: ImageLike) -> tuple[np.ndarray, int, int]:
    if isinstance(image, (str, Path)):
        with Image.open(image) as handle:
            rgb = np.asarray(ImageOps.exif_transpose(handle).convert("RGB"))
        return rgb, int(rgb.shape[1]), int(rgb.shape[0])
    if isinstance(image, Image.Image):
        rgb = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
        return rgb, int(rgb.shape[1]), int(rgb.shape[0])
    arr = np.asarray(image)
    if arr.ndim == 2:
        rgb = np.stack((arr, arr, arr), axis=-1)
    elif arr.ndim == 3 and arr.shape[2] == 1:
        plane = arr[:, :, 0]
        rgb = np.stack((plane, plane, plane), axis=-1)
    elif arr.ndim == 3 and arr.shape[2] >= 3:
        rgb = np.ascontiguousarray(arr[:, :, :3])
    else:
        raise ValueError("image must be a path, a PIL image, or an HxW / HxWxC array")
    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    return rgb, int(rgb.shape[1]), int(rgb.shape[0])


def _slice_box(
    rgb: np.ndarray, box: tuple[int, int, int, int] | None
) -> tuple[np.ndarray, tuple[int, int]]:
    if box is None:
        return rgb, (0, 0)
    height, width = rgb.shape[:2]
    x0, y0, x1, y1 = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    x0, x1 = max(0, min(x0, x1)), min(width, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(height, max(y0, y1))
    if x1 <= x0 or y1 <= y0:
        return rgb[0:0, 0:0], (x0, y0)
    return rgb[y0:y1, x0:x1], (x0, y0)


def _normalize_rotations(rotations: Sequence[Rotation], kind: CropKind) -> tuple[Rotation, ...]:
    ordered: list[Rotation] = []
    for item in rotations:
        value = int(item) % 360
        if value in _ROTATIONS and value not in ordered:
            ordered.append(value)  # type: ignore[arg-type]
    if not ordered:
        ordered = [0]
    if kind in {"wire_label", "terminal_label"}:
        for extra in (90, 270, 180):
            if extra not in ordered:
                ordered.append(extra)  # type: ignore[arg-type]
    return tuple(ordered)


def _deskew_crop(
    rgb: np.ndarray,
) -> tuple[np.ndarray, DeskewInfo, np.ndarray | None]:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    if gray.size == 0 or min(gray.shape[:2]) < 8:
        return rgb, DeskewInfo(applied=False), None
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    _thr, ink = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    quad = _label_quad(ink)
    if quad is not None:
        warped, homography = _warp_quad(rgb, quad)
        inverse = np.linalg.inv(homography)
        info = DeskewInfo(
            applied=True,
            angle_deg=0.0,
            perspective=True,
            homography=tuple(tuple(float(v) for v in row) for row in homography),
        )
        return warped, info, inverse

    coords = np.column_stack(np.where(ink > 0))
    if coords.shape[0] < 24:
        return rgb, DeskewInfo(applied=False), None
    rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
    angle = float(rect[2])
    size_w, size_h = rect[1]
    if size_w < size_h:
        angle += 90.0
    if angle > 45.0:
        angle -= 90.0
    if abs(angle) < 0.4 or abs(angle) > 25.0:
        return rgb, DeskewInfo(applied=False), None
    height, width = rgb.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle, 1.0)
    rotated = cv2.warpAffine(
        rgb,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    homography = np.vstack([matrix, [0.0, 0.0, 1.0]])
    inverse = np.linalg.inv(homography)
    info = DeskewInfo(
        applied=True,
        angle_deg=round(angle, 3),
        perspective=False,
        homography=tuple(tuple(float(v) for v in row) for row in homography),
    )
    return rotated, info, inverse


def _label_quad(ink: np.ndarray) -> np.ndarray | None:
    contours, _ = cv2.findContours(ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    height, width = ink.shape[:2]
    min_area = 0.18 * float(height * width)
    best: np.ndarray | None = None
    best_area = 0.0
    for contour in contours:
        peri = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.04 * peri, True)
        if len(approx) != 4:
            continue
        area = float(cv2.contourArea(approx))
        if area < min_area or area <= best_area:
            continue
        best = approx.reshape(4, 2).astype(np.float32)
        best_area = area
    if best is None:
        return None
    # Axis-aligned labels do not need a perspective warp.
    xs, ys = best[:, 0], best[:, 1]
    if float(xs.max() - xs.min()) < 8 or float(ys.max() - ys.min()) < 8:
        return None
    rect = cv2.minAreaRect(best)
    box = cv2.boxPoints(rect)
    if float(np.max(np.linalg.norm(best - _order_quad(box), axis=1))) < 3.0:
        return None
    return _order_quad(best)


def _order_quad(points: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=np.float32).reshape(4, 2)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).reshape(-1)
    ordered = np.zeros((4, 2), dtype=np.float32)
    ordered[0] = pts[int(np.argmin(sums))]
    ordered[2] = pts[int(np.argmax(sums))]
    ordered[1] = pts[int(np.argmin(diffs))]
    ordered[3] = pts[int(np.argmax(diffs))]
    return ordered


def _warp_quad(rgb: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    width = int(
        max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2]), 8)
    )
    height = int(
        max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2]), 8)
    )
    dest = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    homography = cv2.getPerspectiveTransform(quad, dest)
    warped = cv2.warpPerspective(rgb, homography, (width, height), flags=cv2.INTER_CUBIC)
    return warped, homography


def _enhance_photo(rgb: np.ndarray) -> np.ndarray:
    """CLAHE, specular-glare suppression, then a light unsharp mask."""

    work = _suppress_glare(rgb)
    lab = cv2.cvtColor(work, cv2.COLOR_RGB2LAB)
    lightness, chroma_a, chroma_b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.4, tileGridSize=(8, 8))
    boosted = clahe.apply(lightness)
    merged = cv2.merge((boosted, chroma_a, chroma_b))
    contrast = cv2.cvtColor(merged, cv2.COLOR_LAB2RGB)
    blur = cv2.GaussianBlur(contrast, (0, 0), 1.1)
    return cv2.addWeighted(contrast, 1.35, blur, -0.35, 0)


def _suppress_glare(rgb: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    glare = ((hsv[:, :, 2] >= 245) & (hsv[:, :, 1] <= 45)).astype(np.uint8) * 255
    if int(cv2.countNonZero(glare)) < 12:
        return rgb
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    glare = cv2.dilate(glare, kernel)
    return cv2.inpaint(rgb, glare, 3, cv2.INPAINT_TELEA)


def _read_oriented(
    image: np.ndarray,
    *,
    rotations: Sequence[Rotation],
    backend: Backend,
    crop: bool,
    min_confidence: float,
) -> tuple[list[CaptureSpan], str, list[str]]:
    best: list[CaptureSpan] = []
    best_backend = "electrical"
    best_score = -1.0
    warnings: list[str] = []
    height, width = image.shape[:2]
    for rotation in rotations:
        view, applied = _upright_view(image, int(rotation))
        spans, used, view_warnings = _read_view(view, backend=backend, crop=crop)
        warnings.extend(view_warnings)
        mapped = [_unmap_rotation(span, applied, width, height, int(rotation)) for span in spans]
        score = _read_score(mapped)
        if score > best_score:
            best = mapped
            best_backend = used
            best_score = score
        if rotation == 0 and score >= max(min_confidence, 0.85) and not _weak_read(mapped, min_confidence):
            break
    return best, best_backend, warnings


def _read_view(
    image: np.ndarray, *, backend: Backend, crop: bool
) -> tuple[list[CaptureSpan], str, list[str]]:
    warnings: list[str] = []
    if backend == "tesseract":
        return _engine_spans(image, "tesseract", crop=crop), "tesseract", warnings

    ppocr_spans = _ppocr_spans(image, crop=crop)
    if ppocr_spans is not None:
        return ppocr_spans, "electrical", warnings

    warnings.append("ppocr_unavailable")
    electrical = _engine_spans(image, "electrical", crop=crop)
    if electrical or backend == "electrical":
        return electrical, "electrical", warnings
    tess = _engine_spans(image, "tesseract", crop=crop)
    if tess:
        warnings.append("tesseract_fallback")
        return tess, "tesseract", warnings
    return electrical, "electrical", warnings


def _read_page(
    image: np.ndarray, *, page_kind: PageKind, backend: Backend
) -> tuple[list[CaptureSpan], str, list[str]]:
    crop = min(image.shape[:2]) < 900 and page_kind == "photo"
    return _read_view(image, backend=backend, crop=crop)


def _ppocr_spans(image: np.ndarray, *, crop: bool) -> list[CaptureSpan] | None:
    from panelcad.ocr import ppocr

    try:
        raw = ppocr.read_crop(image) if crop else ppocr.read_print(image, dense=True)
    except (RuntimeError, OSError, ValueError):
        log.debug("capture PP-OCR read failed", exc_info=True)
        return None
    if raw is None:
        return None
    mapped = _crop_space_spans(raw, image) if crop else raw
    return [_from_ocr_span(span) for span in mapped]


def _crop_space_spans(spans: list[OcrSpan], crop: np.ndarray) -> list[OcrSpan]:
    """Map leftover padded-canvas boxes back to crop pixels.

    ``read_crop`` now returns boxes on the input crop. Test doubles may still
    hand back either crop-space or canvas-space boxes. Crop-space mocks are
    left alone. Canvas-space boxes use ``crop_canvas_transform`` so the scale
    and pad match ``read_crop``.
    """

    if not spans:
        return spans
    height, width = int(crop.shape[0]), int(crop.shape[1])
    max_x = max(span.left + span.width for span in spans)
    max_y = max(span.top + span.height for span in spans)
    if max_x <= width + 2 and max_y <= height + 2:
        return spans
    from panelcad.ocr.ppocr import crop_canvas_transform

    scale, pad = crop_canvas_transform(height, width)
    mapped: list[OcrSpan] = []
    for span in spans:
        left = int(round((span.left - pad) / float(scale)))
        top = int(round((span.top - pad) / float(scale)))
        right = int(round((span.left + span.width - pad) / float(scale)))
        bottom = int(round((span.top + span.height - pad) / float(scale)))
        left = max(0, min(width - 1, left))
        top = max(0, min(height - 1, top))
        right = max(left + 1, min(width, right))
        bottom = max(top + 1, min(height, bottom))
        mapped.append(
            OcrSpan(
                text=span.text,
                left=left,
                top=top,
                width=max(1, right - left),
                height=max(1, bottom - top),
                confidence=span.confidence,
                rotation=span.rotation,
                source=span.source,
            )
        )
    return mapped


def _engine_spans(image: np.ndarray, name: str, *, crop: bool) -> list[CaptureSpan]:
    from panelcad.ocr.dispatch import get_engine

    engine = get_engine(name)
    if not engine.available():
        return []
    psm = 7 if crop else 6
    rotations = (0,)
    spans = engine.recognize(image, psm=psm, rotations=rotations)
    return [_from_ocr_span(span) for span in spans]


def _from_ocr_span(span: OcrSpan) -> CaptureSpan:
    rotation = int(span.rotation) % 360
    if rotation not in _ROTATIONS:
        rotation = 0
    x0, y0 = int(span.left), int(span.top)
    x1, y1 = x0 + max(1, int(span.width)), y0 + max(1, int(span.height))
    rotation = _trusted_rotation(rotation, (x0, y0, x1, y1), explicit_180=False)
    return CaptureSpan(
        text=str(span.text),
        bbox_px=(x0, y0, x1, y1),
        confidence=float(span.confidence),
        rotation_deg=rotation,  # type: ignore[arg-type]
        kind=None,
        source=str(span.source or ""),
        polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
    )


def _trusted_rotation(
    rotation: int,
    bbox: tuple[int, int, int, int],
    *,
    explicit_180: bool,
) -> int:
    """Drop a noisy 180 guess on wide upright text unless Capture turned 180°."""

    if rotation != 180 or explicit_180:
        return rotation if rotation in _ROTATIONS else 0
    width = max(1, int(bbox[2]) - int(bbox[0]))
    height = max(1, int(bbox[3]) - int(bbox[1]))
    if width >= height:
        return 0
    return 180


def _upright_view(image: np.ndarray, text_rotation: int) -> tuple[np.ndarray, int]:
    applied = (360 - int(text_rotation)) % 360
    if applied == 90:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE), applied
    if applied == 180:
        return cv2.rotate(image, cv2.ROTATE_180), applied
    if applied == 270:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE), applied
    return image, 0


def _unmap_rotation(
    span: CaptureSpan,
    applied_cw: int,
    width: int,
    height: int,
    text_rotation: int,
) -> CaptureSpan:
    if applied_cw == 0:
        rotation = span.rotation_deg if span.rotation_deg in _ROTATIONS else 0
        rotation = _trusted_rotation(int(rotation), span.bbox_px, explicit_180=False)
        return CaptureSpan(
            text=span.text,
            bbox_px=span.bbox_px,
            confidence=span.confidence,
            rotation_deg=rotation,  # type: ignore[arg-type]
            kind=span.kind,
            source=span.source,
            polygon=span.polygon,
        )
    x0, y0, x1, y1 = span.bbox_px
    corners = ((x0, y0), (x1, y0), (x0, y1), (x1, y1))
    points = [_unmap_point(x, y, applied_cw, width, height) for x, y in corners]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    left, top = max(0, min(xs)), max(0, min(ys))
    right, bottom = min(width, max(xs) + 1), min(height, max(ys) + 1)
    combined = (int(span.rotation_deg) + int(text_rotation)) % 360
    if combined not in _ROTATIONS:
        combined = int(text_rotation) if int(text_rotation) in _ROTATIONS else 0
    combined = _trusted_rotation(
        int(combined),
        (left, top, max(left + 1, right), max(top + 1, bottom)),
        explicit_180=int(text_rotation) == 180,
    )
    polygon = None
    if span.polygon:
        polygon = tuple(_unmap_point(x, y, applied_cw, width, height) for x, y in span.polygon)
    return CaptureSpan(
        text=span.text,
        bbox_px=(left, top, max(left + 1, right), max(top + 1, bottom)),
        confidence=span.confidence,
        rotation_deg=combined,  # type: ignore[arg-type]
        kind=span.kind,
        source=span.source,
        polygon=polygon,
    )


def _unmap_point(x: int, y: int, applied_cw: int, width: int, height: int) -> tuple[int, int]:
    if applied_cw == 90:
        return y, height - 1 - x
    if applied_cw == 180:
        return width - 1 - x, height - 1 - y
    if applied_cw == 270:
        return width - 1 - y, x
    return x, y


def _map_span_to_input(
    span: CaptureSpan,
    *,
    origin: tuple[int, int],
    inverse: np.ndarray | None,
    full_size: tuple[int, int],
) -> CaptureSpan:
    x0, y0, x1, y1 = span.bbox_px
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    poly = list(span.polygon) if span.polygon else corners
    if inverse is not None:
        corners = [_apply_homography(inverse, x, y) for x, y in corners]
        poly = [_apply_homography(inverse, x, y) for x, y in poly]
    ox, oy = origin
    full_w, full_h = full_size
    mapped_corners = [(int(round(x + ox)), int(round(y + oy))) for x, y in corners]
    mapped_poly = tuple((int(round(x + ox)), int(round(y + oy))) for x, y in poly)
    xs = [p[0] for p in mapped_corners]
    ys = [p[1] for p in mapped_corners]
    left = max(0, min(full_w, min(xs)))
    top = max(0, min(full_h, min(ys)))
    right = max(left + 1, min(full_w, max(xs)))
    bottom = max(top + 1, min(full_h, max(ys)))
    return CaptureSpan(
        text=span.text,
        bbox_px=(left, top, right, bottom),
        confidence=span.confidence,
        rotation_deg=span.rotation_deg,
        kind=span.kind,
        source=span.source,
        polygon=mapped_poly,
    )


def _apply_homography(matrix: np.ndarray, x: float, y: float) -> tuple[float, float]:
    vec = matrix @ np.array([float(x), float(y), 1.0], dtype=np.float64)
    if abs(float(vec[2])) < 1e-9:
        return float(x), float(y)
    return float(vec[0] / vec[2]), float(vec[1] / vec[2])


def _finalize_spans(
    spans: list[CaptureSpan],
    *,
    crop_box: tuple[int, int, int, int],
    image: np.ndarray,
    kind: CropKind,
    page_kind: PageKind | None,
    min_confidence: float,
    classify: bool,
    source: str,
) -> list[CaptureSpan]:
    kept: list[CaptureSpan] = []
    saw_region = False
    for span in spans:
        text = _postprocess_text(span.text, kind)
        if not text:
            continue
        saw_region = True
        unreadable = (
            span.confidence < float(min_confidence)
            or _is_noise(text, span.confidence, min_confidence)
        )
        out_text = UNREADABLE if unreadable else text
        classified = text if unreadable else out_text
        out_kind = (
            classify_span_kind(classified, page_kind=page_kind, crop_kind=kind) if classify else None
        )
        if unreadable and kind != "auto":
            out_kind = kind if classify else None
        kept.append(
            CaptureSpan(
                text=out_text,
                bbox_px=span.bbox_px,
                confidence=float(span.confidence if not unreadable else min(span.confidence, min_confidence * 0.5)),
                rotation_deg=span.rotation_deg if span.rotation_deg in _ROTATIONS else 0,
                kind=out_kind,
                source=span.source or source,
                polygon=span.polygon,
            )
        )
    if kept:
        return _dedupe(kept)
    if _has_ink(image) or saw_region:
        x0, y0, x1, y1 = crop_box
        fallback_kind = classify_span_kind(UNREADABLE, page_kind=page_kind, crop_kind=kind) if classify else None
        return [
            CaptureSpan(
                text=UNREADABLE,
                bbox_px=(x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)),
                confidence=0.0,
                rotation_deg=0,
                kind=fallback_kind,
                source=source,
                polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
            )
        ]
    return []


def _postprocess_text(text: str, kind: CropKind) -> str:
    cleaned = " ".join(str(text or "").split())
    if kind in {"nameplate", "part_number"}:
        return cleaned
    if kind in {"wire_label", "terminal_label"}:
        token = _PUNCT_KEEP.sub("", cleaned).upper()
        match = _SHORT_TOKEN.search(token)
        return match.group(0) if match else token
    return cleaned


def _is_noise(text: str, confidence: float, min_confidence: float) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped in _STROKE_NOISE and confidence < max(min_confidence, 0.7):
        return True
    if _NOISE.match(stripped):
        return True
    if len(stripped) == 1 and stripped in _STROKE_NOISE:
        return True
    return False


def _has_ink(image: np.ndarray) -> bool:
    if image.size == 0:
        return False
    gray = image if image.ndim == 2 else cv2.cvtColor(image[:, :, :3], cv2.COLOR_RGB2GRAY)
    if float(cv2.meanStdDev(gray)[1][0, 0]) < 3.0:
        return False
    _thr, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink_count = int(cv2.countNonZero(ink))
    return 12 <= ink_count <= int(0.72 * ink.size)


def _weak_read(spans: Sequence[CaptureSpan], min_confidence: float) -> bool:
    readable = [
        span
        for span in spans
        if span.text
        and span.text != UNREADABLE
        and span.confidence >= min_confidence
        and not _is_noise(span.text, span.confidence, min_confidence)
    ]
    if not readable:
        return True
    return max(span.confidence for span in readable) < 0.72


def _read_score(spans: Sequence[CaptureSpan]) -> float:
    score = 0.0
    for span in spans:
        if not span.text or span.text == UNREADABLE or _is_noise(span.text, span.confidence, 0.5):
            continue
        score += float(span.confidence) * max(len(span.text), 1)
    return score


def _dedupe(spans: list[CaptureSpan]) -> list[CaptureSpan]:
    ordered = sorted(spans, key=lambda item: (item.bbox_px[1], item.bbox_px[0], -item.confidence))
    kept: list[CaptureSpan] = []
    for span in ordered:
        duplicate = False
        for other in kept:
            if span.text != other.text:
                continue
            if _iou(span.bbox_px, other.bbox_px) >= 0.5:
                duplicate = True
                break
        if not duplicate:
            kept.append(span)
    return kept


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    if inter <= 0:
        return 0.0
    area = max(1, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)
    return inter / area


def _crop_box_on_input(
    origin: tuple[int, int], crop_w: int, crop_h: int, full_w: int, full_h: int
) -> tuple[int, int, int, int]:
    x0, y0 = origin
    return (
        max(0, x0),
        max(0, y0),
        min(full_w, x0 + max(1, crop_w)),
        min(full_h, y0 + max(1, crop_h)),
    )
