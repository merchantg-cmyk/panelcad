"""Full-print OCR from PaddleOCR, without the Paddle runtime.

Stock PaddleOCR on this machine loads PP-OCRv6 medium and the PaddlePaddle
wheel, with oneDNN turned off. A shop drawing does not need that stack.
This module asks PaddleOCR for two smaller English models from the same
family and runs them with ONNX Runtime:

* PP-OCRv5 mobile reads the page. On a schematic that is enough.
* PP-OCRv6 small reads enlarged crops where the glyphs are only a few
  pixels tall (a terminal strip, a row of panel nameplates). The page pass
  shrinks those until the digits disappear.

No image is sent anywhere. The weights are the published ONNX exports
(Apache-2.0, Copyright PaddlePaddle Authors). PanelCAD loads them from the
app-local directory shipped with the install. This module does not download
them and does not read ``~/.paddlex``.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import cv2
import numpy as np

from panelcad.ocr.types import OcrSpan

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
os.environ.setdefault("ORT_LOG_SEVERITY_LEVEL", "3")

log = logging.getLogger("panelcad.ocr.ppocr")

_SOURCE = "electrical"
_PAGE: Any = None
_DETAIL: Any = None
_LAST_ERROR: str = ""
_MAX_FINE_CROPS = 2
# Capture-mode dense prints can spend more fine-crop / detector budget.
_DENSE_FINE_CROPS = 6
_CROP_PAD = 24


class OcrRuntimeError(RuntimeError):
    """Raised when the bundled electrical ONNX OCR engine fails to load or run."""


def last_error() -> str:
    """Most recent PP-OCR load or inference error, or empty string when clean."""

    return _LAST_ERROR


def clear_last_error() -> None:
    """Reset the recorded PP-OCR load or inference error before a new read."""

    global _LAST_ERROR
    _LAST_ERROR = ""


def runtime_packages() -> list[str]:
    """Import names whose on-disk size belongs to this reader, not to PanelCAD."""

    return ["paddleocr", "paddlex", "onnxruntime", "pyclipper", "shapely"]


def model_dirs() -> list[str]:
    """ONNX weight directories shipped with this install, when they are present."""

    from panelcad.ocr.weights import MODEL_DIRS, model_root

    root = model_root()
    if root is None:
        return []
    return [str(root / name) for name in MODEL_DIRS if (root / name).is_dir()]


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import paddleocr  # noqa: F401
    except ImportError:
        return False
    return True


def read_print(
    image: np.ndarray,
    *,
    upright: bool = False,
    dense: bool = False,
) -> list[OcrSpan] | None:
    """Read a full print. None means the local engine cannot load.

    A missing wheel or a missing weight file is None. This does not download
    a model to fill the gap. Runtime failures are logged rather than swallowed.
    When ``upright=True``, 180-degree textline flipping is disabled so already-
    upright schematic tags (``PL1``, ``OL1``, ``106``, ``107``) are not inverted.
    ``dense=True`` is the Capture-mode path: higher detector side limits, more
    fine-crop windows, and vertical re-reads without the default 40-box cap.
    Default ``read_print(image)`` keeps the ``main`` scan_ladder behaviour.
    """

    global _LAST_ERROR
    from panelcad.ocr.weights import weights_ready

    if image.size == 0 or not weights_ready() or not available():
        return None
    height, width = image.shape[:2]
    long_side = max(height, width)
    if dense:
        # Capture asked for the dense-print budget. Default callers stay on main.
        limits = [3200] if long_side >= 4000 else [2000]
        if 3000 <= long_side < 4000:
            limits = [2560, 3200]
    else:
        # A D-size panel stays near 2560. A tabloid reads at 2000, and a fax or
        # a skewed sheet is tried at both because each scale catches different tags.
        limits = [2560] if long_side >= 4000 else [2000]
        if 3000 <= long_side < 4000:
            limits = [2000, 2560]
    reorient = True if dense else None
    max_boxes = None if dense else 40
    try:
        spans = []
        for limit in limits:
            spans.extend(
                _predict(
                    _page(),
                    image,
                    limit,
                    upright=upright,
                    reorient_vertical=reorient,
                    max_vertical_boxes=max_boxes,
                )
            )
        _LAST_ERROR = ""
    except Exception as exc:
        _LAST_ERROR = f"{type(exc).__name__}: {exc}"
        log.warning("electrical PP-OCR page read failed (falling back): %s", _LAST_ERROR)
        return None
    for origin, crop, scale in _fine_crops(image, dense=dense):
        try:
            detail = _predict(
                _detail(),
                crop,
                2000,
                upright=upright,
                reorient_vertical=reorient,
                max_vertical_boxes=max_boxes,
            )
        except Exception as exc:
            log.warning("electrical PP-OCR fine-crop read failed at %s: %s: %s", origin, type(exc).__name__, exc)
            continue
        for span in detail:
            spans.append(_place(span, origin, scale))
    return spans


def read_crop(image: np.ndarray, *, upright: bool = False) -> list[OcrSpan] | None:
    """Read a tight, already-oriented crop using the bundled detail ONNX reader.

    When ``upright=True``, textline 180-degree orientation flipping is disabled
    so short upright schematic tags (e.g. ``PL1``, ``OL1``, ``106``) are not
    inverted into misreads (``17D``, ``170``, ``901``).

    Returns None when the ONNX runtime or shipped weights are unavailable so
    callers can fall back to the glyph matcher without downloading anything.
    """

    from panelcad.ocr.weights import weights_ready

    if image.size == 0 or not weights_ready() or not available():
        return None
    short = min(int(image.shape[0]), int(image.shape[1]))
    if short < 3:
        return []
    primary, pad = crop_canvas_transform(int(image.shape[0]), int(image.shape[1]))
    border = (255, 255, 255) if image.ndim == 3 else 255

    def _run(scale: int) -> list[OcrSpan] | None:
        enlarged = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        padded = cv2.copyMakeBorder(
            enlarged,
            pad,
            pad,
            pad,
            pad,
            cv2.BORDER_CONSTANT,
            value=border,
        )
        try:
            found = _predict(_detail(), padded, 2000, upright=upright)
        except Exception:
            return None
        if found is None:
            return None
        return _map_canvas_spans(found, image, scale, pad)

    spans = _run(primary)
    if spans is None:
        return None
    best_conf = max((span.confidence for span in spans), default=0.0)
    if best_conf < 0.85:
        alt_scale = 3 if primary == 4 else 4
        alt = _run(alt_scale)
        if alt:
            alt_conf = max((span.confidence for span in alt), default=0.0)
            if alt_conf > best_conf:
                return alt
    return spans


def crop_canvas_transform(height: int, width: int) -> tuple[int, int]:
    """Primary ``(scale, pad)`` that ``read_crop`` applies before the detail reader.

    Capture maps padded-canvas boxes back with this pair so a mock or a
    leftover canvas-space span uses the same numbers as the live reader.
    """

    short = min(int(height), int(width))
    scale = 4 if short < 16 else (3 if short < 56 else 2)
    return scale, _CROP_PAD


def _map_canvas_spans(
    spans: list[OcrSpan],
    crop: np.ndarray,
    scale: int,
    pad: int,
) -> list[OcrSpan]:
    """Undo ``read_crop`` enlargement and padding. Boxes land on the input crop."""

    height, width = int(crop.shape[0]), int(crop.shape[1])
    mapped: list[OcrSpan] = []
    for span in spans:
        left = int(round((span.left - pad) / float(scale)))
        top = int(round((span.top - pad) / float(scale)))
        right = int(round((span.left + span.width - pad) / float(scale)))
        bottom = int(round((span.top + span.height - pad) / float(scale)))
        left = max(0, min(max(0, width - 1), left))
        top = max(0, min(max(0, height - 1), top))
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


def _page() -> Any:
    global _PAGE
    if _PAGE is None:
        _PAGE = _reader("PP-OCRv5_mobile_det", "en_PP-OCRv5_mobile_rec")
    return _PAGE


def _detail() -> Any:
    global _DETAIL
    if _DETAIL is None:
        _DETAIL = _reader("PP-OCRv6_small_det", "PP-OCRv6_small_rec")
    return _DETAIL


def _reader(det_name: str, rec_name: str) -> Any:
    from panelcad.ocr.weights import model_directory

    det_dir = model_directory(det_name)
    rec_dir = model_directory(rec_name)
    ori_dir = model_directory("PP-LCNet_x1_0_textline_ori")
    if det_dir is None or rec_dir is None or ori_dir is None:
        raise FileNotFoundError("electrical OCR weights are not installed")
    # A model_dir is a local folder. These flags stop PaddleX from treating a
    # missing file as a request to download one.
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from paddleocr import PaddleOCR

    return PaddleOCR(
        device="cpu",
        engine="onnxruntime",
        enable_mkldnn=False,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=True,
        text_detection_model_name=det_name,
        text_recognition_model_name=rec_name,
        text_detection_model_dir=str(det_dir),
        text_recognition_model_dir=str(rec_dir),
        textline_orientation_model_name="PP-LCNet_x1_0_textline_ori",
        textline_orientation_model_dir=str(ori_dir),
        text_det_limit_type="max",
    )


def _reader_image(image: np.ndarray) -> np.ndarray:
    """Give PaddleX an H×W×3 image.

    Its detector unpacks ``src_h, src_w, _ = img.shape``. A gray plane has
    no third axis. Three equal channels are the same picture in RGB and in
    BGR. A fourth channel is alpha; the first three stay in the order the
    caller already used, which is RGB for a PIL image.
    """

    arr = np.asarray(image)
    if arr.ndim == 2:
        return np.stack((arr, arr, arr), axis=-1)
    if arr.ndim != 3:
        return arr
    channels = int(arr.shape[2])
    if channels == 1:
        plane = arr[:, :, 0]
        return np.stack((plane, plane, plane), axis=-1)
    if channels > 3:
        return np.ascontiguousarray(arr[:, :, :3])
    return arr


def _predict(
    reader: Any,
    image: np.ndarray,
    limit: int,
    *,
    upright: bool = False,
    reorient_vertical: bool | None = None,
    max_vertical_boxes: int | None = 40,
) -> list[OcrSpan]:
    rgb = _reader_image(image)
    kwargs: dict[str, Any] = {
        "text_det_limit_side_len": limit,
        "text_det_limit_type": "max",
    }
    used_upright = False
    if upright:
        kwargs["use_textline_orientation"] = False
        used_upright = True
    try:
        result = reader.predict(rgb, **kwargs)
    except TypeError:
        kwargs.pop("use_textline_orientation", None)
        used_upright = False
        result = reader.predict(rgb, **kwargs)
    spans = _spans(result)
    # Default page reads match main: vertical re-read only when upright=True.
    # Capture dense mode asks for the re-read on every page.
    do_reorient = used_upright if reorient_vertical is None else bool(reorient_vertical)
    if do_reorient and spans and rgb.ndim == 3:
        spans = _reorient_vertical_spans(reader, rgb, spans, max_boxes=max_vertical_boxes)
    return spans


def _reorient_vertical_spans(
    reader: Any,
    rgb: np.ndarray,
    spans: list[OcrSpan],
    *,
    max_boxes: int | None = 40,
) -> list[OcrSpan]:
    """Re-read tall vertical text boxes rotated 90 deg CW and CCW as horizontal text.

    Horizontal text on an upright engineering drawing is never upside down, so
    disabling textline orientation avoids 180-degree flips of short tags
    (``PL1`` -> ``17D``, ``106`` -> ``901``). Rotated 90-degree labels (such as
    vertical terminal-strip tags on panel layouts) can read bottom-to-top or
    top-to-bottom; rotating those tall boxes both ways into horizontal strips
    recovers the upright reading without relying on the textline orientation
    classifier.

    Default ``max_boxes`` stays 40 so scan_ladder callers match ``main``.
    Capture dense reads pass ``None`` to lift the cap. A tall box is not
    treated as rotated just because ``height > width``: single characters and
    clean short upright tokens stay put unless a multi-character rotated read
    clearly beats a weak upright read.
    """

    height, width = rgb.shape[:2]
    if height < 16 or width < 16:
        return spans
    # Do not reorient vertical text on a sideways (90/270-deg) page such as an
    # auto_rotate orientation probe, where most text lines on the sheet are vertical.
    vert_count = sum(
        1
        for span in spans
        if span.height > span.width * 1.35 and span.width >= 6 and span.height >= 12
    )
    if vert_count == 0:
        return spans
    horiz_count = sum(1 for span in spans if span.width >= span.height)
    if len(spans) >= 8 and vert_count > horiz_count:
        return spans
    out: list[OcrSpan] = []
    checked = 0
    box_cap = len(spans) if max_boxes is None else max(0, int(max_boxes))
    for span in spans:
        if (
            checked < box_cap
            and _clearly_vertical_box(span)
            and not _upright_short_token(span)
        ):
            checked += 1
            pad = max(4, int(round(0.25 * min(span.width, span.height))))
            x0 = max(0, span.left - pad)
            y0 = max(0, span.top - pad)
            x1 = min(width, span.left + span.width + pad)
            y1 = min(height, span.top + span.height + pad)
            if x1 > x0 + 4 and y1 > y0 + 8:
                crop = rgb[y0:y1, x0:x1]
                best_span: OcrSpan | None = None
                best_key: tuple[float, int, int] = (-1.0, -1, -1)
                # Try 90 deg CW first (standard ANSI/IEC bottom-to-top vertical text),
                # then 90 deg CCW (top-to-bottom), both recognized strictly upright.
                # CW undoes 270° clockwise glyph rotation; CCW undoes 90°.
                for pref, rot_code, rotation_deg in (
                    (1, cv2.ROTATE_90_CLOCKWISE, 270),
                    (0, cv2.ROTATE_90_COUNTERCLOCKWISE, 90),
                ):
                    horiz = cv2.rotate(crop, rot_code)
                    if horiz.shape[0] < 48:
                        horiz = cv2.resize(horiz, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                    padded = cv2.copyMakeBorder(
                        horiz, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(255, 255, 255)
                    )
                    try:
                        re_res = reader.predict(
                            padded,
                            text_det_limit_side_len=1024,
                            text_det_limit_type="max",
                            use_textline_orientation=False,
                        )
                        re_spans = _spans(re_res)
                    except Exception:
                        log.debug(
                            "electrical PP-OCR vertical span reorient failed at (%s, %s)",
                            span.left,
                            span.top,
                            exc_info=True,
                        )
                        re_spans = []
                    if not re_spans:
                        continue
                    re_spans.sort(key=lambda item: item.left)
                    text = "".join(item.text for item in re_spans).strip()
                    conf = min(item.confidence for item in re_spans)
                    if not text:
                        continue
                    # Quantize confidence to 0.03 buckets so near-ties favor standard CW (bottom-to-top).
                    key = (round(conf / 0.03) * 0.03, pref, len(text))
                    if key > best_key:
                        best_key = key
                        best_span = OcrSpan(
                            text=text,
                            left=span.left,
                            top=span.top,
                            width=span.width,
                            height=span.height,
                            confidence=round(conf, 4),
                            rotation=rotation_deg,
                            source=span.source,
                        )
                if best_span is not None and _rotated_read_wins(span, best_span):
                    span = best_span
        out.append(span)
    return out


def _spans(result: Any) -> list[OcrSpan]:
    spans: list[OcrSpan] = []
    for page in result or []:
        texts = _field(page, "rec_texts") or []
        scores = _field(page, "rec_scores") or []
        polys = _field(page, "rec_polys") or _field(page, "dt_polys") or []
        dt_polys = _field(page, "dt_polys") or []
        angles = _field(page, "textline_orientation_angles")
        for index, text in enumerate(texts):
            cleaned = str(text).strip()
            if not cleaned:
                continue
            score = float(scores[index]) if index < len(scores) else 1.0
            poly = polys[index] if index < len(polys) else None
            left, top, right, bottom = _poly_box(poly)
            width = max(1, right - left)
            height = max(1, bottom - top)
            spans.append(
                OcrSpan(
                    text=cleaned,
                    left=left,
                    top=top,
                    width=width,
                    height=height,
                    confidence=round(score, 4),
                    rotation=_span_rotation(
                        poly, width, height, angles, dt_polys, index, len(texts), cleaned
                    ),
                    source=_SOURCE,
                )
            )
    return spans


def _alnum_len(text: str) -> int:
    return sum(1 for char in str(text or "") if char.isalnum())


def _clearly_vertical_box(span: OcrSpan) -> bool:
    if span.width < 6 or span.height < 16:
        return False
    # Single characters stay on the strict gate so upright 6/3/M are not rotated.
    if _alnum_len(span.text) <= 1:
        return span.height > span.width * 2.0
    # Terminal tags such as X1-1 sit near 1.8× taller than wide.
    return span.height >= span.width * 1.5


def _upright_short_token(span: OcrSpan) -> bool:
    """A clean single character or short upright token is not rotated text."""

    if _alnum_len(span.text) <= 1:
        return True
    return span.confidence >= 0.80 and _alnum_len(span.text) <= 4 and not _clearly_vertical_box(span)


def _rotated_read_wins(original: OcrSpan, rotated: OcrSpan) -> bool:
    """Keep a clean upright token. A rotated re-read must be multi-character and better."""

    if rotated.confidence < 0.50:
        return False
    if _alnum_len(rotated.text) < 2:
        return False
    if _upright_short_token(original) and original.confidence >= 0.70:
        return False
    if original.confidence >= 0.80 and _alnum_len(original.text) >= 2:
        return rotated.confidence >= original.confidence + 0.08 and _alnum_len(rotated.text) > _alnum_len(
            original.text
        )
    return rotated.confidence + 0.02 >= original.confidence or original.confidence < 0.70


def _span_rotation(
    poly: Any,
    width: int,
    height: int,
    angles: Any,
    dt_polys: Any,
    index: int,
    text_count: int,
    text: str = "",
) -> int:
    """Clockwise glyph rotation: 0, 90, 180, or 270.

    PaddleOCR's textline classifier only reports 0 vs 180 (class id 0 or 1).
    A tall crop is first turned with ``np.rot90`` (CCW), so a 180 class on a
    vertical box means the original glyphs were at 270°. A noisy 180 guess on
    wide upright text is not enough to report 180: schematic labels stay at 0
    unless Capture itself rotated the crop by 180°.
    """

    ori = _orientation_class(poly, angles, dt_polys, index, text_count)
    alnum = _alnum_len(text)
    if alnum <= 1:
        return 0
    vertical = height >= width * 1.5 and width >= 6 and height >= 16
    if vertical and alnum >= 2:
        return 270 if ori == 1 else 90
    return 0


def _orientation_class(
    poly: Any,
    angles: Any,
    dt_polys: Any,
    index: int,
    text_count: int,
) -> int:
    """Return 0, 1, or -1 from Paddle's textline_orientation_angles.

    Angles are stored against ``dt_polys``. Recognition may drop low-score
    lines, so ``rec_texts[i]`` is not always ``angles[i]``. Match the polygon
    when the lists differ.
    """

    if angles is None:
        return -1
    values = [int(item) for item in np.asarray(angles).reshape(-1).tolist()]
    if not values:
        return -1
    if poly is not None and dt_polys is not None and len(values) != text_count:
        target = np.asarray(poly).reshape(-1, 2)
        for det_index, det in enumerate(dt_polys):
            if det_index >= len(values):
                break
            other = np.asarray(det).reshape(-1, 2)
            if other.shape == target.shape and np.allclose(other, target, atol=1.5):
                return values[det_index]
    if index < len(values):
        value = values[index]
        if value in {0, 1, -1}:
            return value
        if value in {180, 270}:
            return 1
        return 0
    return -1


def _field(page: Any, name: str) -> Any:
    if hasattr(page, "get"):
        value = page.get(name)
        if value is not None:
            return value
    return getattr(page, name, None)


def _poly_box(poly: Any) -> tuple[int, int, int, int]:
    if poly is None:
        return 0, 0, 1, 1
    points = np.asarray(poly).reshape(-1, 2)
    if points.size == 0:
        return 0, 0, 1, 1
    return (
        int(points[:, 0].min()),
        int(points[:, 1].min()),
        int(points[:, 0].max()),
        int(points[:, 1].max()),
    )


def _place(span: OcrSpan, origin: tuple[int, int], scale: float) -> OcrSpan:
    return OcrSpan(
        text=span.text,
        left=int(round(origin[0] + span.left / scale)),
        top=int(round(origin[1] + span.top / scale)),
        width=max(1, int(round(span.width / scale))),
        height=max(1, int(round(span.height / scale))),
        confidence=span.confidence,
        rotation=span.rotation,
        source=span.source,
    )


def _fine_crops(
    image: np.ndarray, *, dense: bool = False
) -> list[tuple[tuple[int, int], np.ndarray, float]]:
    """Enlarge dense blocks of tiny glyphs above the title band.

    A terminal strip or panel legend sits in a corner and its wire numbers are
    only a few pixels tall. Filtering connected components in NumPy (instead of
    bailing out at ``count > 6000``) keeps speckled scans from losing fine-crop
    enrichment. Window sums use a 20 px cell grid so each candidate still matches
    the original exact 720×500 sliding window (an 80 px cell grid over-counted
    sideways pages and flipped faded panel scans 180°).

    Default callers keep two windows and the 18 px glyph cap from ``main``.
    Capture dense mode raises the window count and scales the glyph cap so
    300 dpi ``QS1`` / ``X1-3`` strokes still reach the detail reader.
    """

    gray = image if image.ndim == 2 else cv2.cvtColor(image[:, :, :3], cv2.COLOR_RGB2GRAY)
    _threshold, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(ink, 8)
    if count <= 1:
        return []
    height, width = image.shape[:2]
    ceiling = int(height * 0.72)
    body = stats[1:]
    xs = body[:, cv2.CC_STAT_LEFT]
    ys = body[:, cv2.CC_STAT_TOP]
    ws = body[:, cv2.CC_STAT_WIDTH]
    hs = body[:, cv2.CC_STAT_HEIGHT]
    areas = body[:, cv2.CC_STAT_AREA]
    max_crops = _DENSE_FINE_CROPS if dense else _MAX_FINE_CROPS
    max_hs, max_ws = 18, 40
    if dense:
        long_side = max(height, width)
        glyph_scale = max(1.0, long_side / 2400.0)
        max_hs = min(36, max(18, int(round(18 * glyph_scale))))
        max_ws = min(72, max(40, int(round(40 * glyph_scale))))
    # Vectorized glyph-size filter strips 1-7 px dust speckles even on very noisy scans.
    mask = (areas >= 8) & (hs >= 4) & (hs <= max_hs) & (ws >= 1) & (ws <= max_ws) & (ys < ceiling)
    gx = xs[mask]
    gy = ys[mask]
    if gx.size < 30:
        return []

    win_w, win_h, step, cell = 720, 500, 80, 20
    nx = max(1, (width + cell - 1) // cell)
    ny = max(1, (max(1, ceiling) + cell - 1) // cell)
    grid = np.zeros((ny, nx), dtype=np.int32)
    np.add.at(grid, (np.clip(gy // cell, 0, ny - 1), np.clip(gx // cell, 0, nx - 1)), 1)
    kw = win_w // cell
    kh = win_h // cell
    pad_y = max(0, kh - 1)
    pad_x = max(0, kw - 1)
    integral = np.pad(grid, ((1, pad_y), (1, pad_x))).cumsum(axis=0).cumsum(axis=1)
    tops = np.arange(0, max(1, ceiling - 40), step) // cell
    lefts = np.arange(0, max(1, width - 80), step) // cell
    if tops.size == 0 or lefts.size == 0:
        return []
    t0 = tops[:, None]
    l0 = lefts[None, :]
    sums = (
        integral[t0 + kh, l0 + kw]
        - integral[t0, l0 + kw]
        - integral[t0 + kh, l0]
        + integral[t0, l0]
    )

    crops: list[tuple[tuple[int, int], np.ndarray, float]] = []
    chosen_boxes: list[tuple[int, int, int, int]] = []
    work_sums = sums.copy()
    while len(crops) < max_crops:
        flat = int(np.argmax(work_sums))
        best_count = int(work_sums.flat[flat])
        if best_count < 40:
            break
        row, col = divmod(flat, work_sums.shape[1])
        best_left = int(lefts[col] * cell)
        best_top = int(tops[row] * cell)
        x0 = max(0, best_left - 8)
        y0 = max(0, best_top - 8)
        x1 = min(width, best_left + win_w + 8)
        y1 = min(height, best_top + win_h + 8)
        # Suppress the chosen window neighborhood so a second crop covers a distinct region.
        r0, r1 = max(0, row - (kh * cell) // step + 1), min(work_sums.shape[0], row + (kh * cell) // step)
        c0, c1 = max(0, col - (kw * cell) // step + 1), min(work_sums.shape[1], col + (kw * cell) // step)
        work_sums[r0:r1, c0:c1] = 0
        if any(
            not (x1 <= ox0 or x0 >= ox1 or y1 <= oy0 or y0 >= oy1)
            for ox0, oy0, ox1, oy1 in chosen_boxes
        ):
            continue
        chosen_boxes.append((x0, y0, x1, y1))
        crop = image[y0:y1, x0:x1]
        scale = 4.0
        if max(crop.shape[:2]) * scale > 2800:
            scale = 2800 / max(crop.shape[:2])
        enlarged = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        crops.append(((x0, y0), enlarged, scale))
    return crops
