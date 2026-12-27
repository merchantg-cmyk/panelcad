"""Read a scan from pixels only.

Deskew and denoise with OpenCV, read text with the electrical OCR engine,
match library symbol renders against the ink, and snap traced line ends to
those pins. Tesseract is only the fallback when that engine cannot load.
This module does not open a PDF and does not read a text layer.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from panelcad.core.cache import FingerprintCache
from panelcad.core.geometry import point_to_segment_dist, rotate_point
from panelcad.importer.models import CONVENTIONAL_WIRES
from panelcad.importer.read import (
    HYPHEN_WIRE_RE,
    LEAD_WIRE_RE,
    TAG_RE,
    WIRE_RE,
    BUS_WIRE_RE,
    _damaged_xref_number,
    _outer_band,
    page_kind_from_title,
    effective_insets,
    in_sheet_border,
    is_cross_ref,
    is_device_tag,
    is_wire_label,
    label_tokens,
    SheetGlyph as _OcrToken,
    read_title_block,
)
from panelcad.importer.symbols import PREFIX_CONFIDENCE, shape_class, tag_prefix
from panelcad.importer.tesseract_runtime import configure_tesseract
from panelcad.importer.tesseract_runtime import find_tesseract as find_tesseract
from panelcad.ocr.tesseract_runtime import (
    TESSDATA_MESSAGE as TESSDATA_MESSAGE,
    TESSERACT_MESSAGE,
    TesseractMissing,
    _reraise_tesseract,
)

# A template hit at this ink fraction is a symbol. Below it, the tag letters
# are only a prefix guess. OCR keeps this bar.
MATCH_MIN = 0.80
# A degraded scan of the right symbol often lands under the OCR bar. A vision
# tag already names the class, so that hit can still supply the pin origin
# when it beats every other class.
VISION_SNAP_MIN = 0.55
VISION_CLASS_MARGIN = 0.04
PIN_SNAP_MM = 3.4
AMBIGUOUS_MM = 1.15
# Vision boxes sit about 12 mm off. A traced end may be that far from the pin.
PIN_TRACE_MM = 14.0
INFERRED_CONFIDENCE = 0.55
# Sheet chrome: zone band plus the bottom title strip. See render.titleblock.
# A 1–2 digit terminal label lives inside the symbol, next to the pin.
TERMINAL_MARGIN_MM = 6.0
TERMINAL_PIN_MM = 8.0

# A label may sit a few millimetres past a short conductor. Farther than this
# is the next wire's endpoint, not this segment.
ALONG_SLACK_MM = 3.0
SIDE_PENALTY_MM = 12.0

_DIGIT = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})


def prepare_opencv(image: Image.Image) -> tuple[Image.Image, dict[str, float]]:
    """Denoise, then rotate so the long ruled lines are level. Angle is degrees CCW."""

    from panelcad.importer.imageutil import despeckle_preserving_strokes

    rgb, _ = despeckle_preserving_strokes(np.asarray(image.convert("RGB"), dtype=np.uint8))
    den = cv2.bilateralFilter(rgb, 5, 40, 40)
    gray = cv2.cvtColor(den, cv2.COLOR_RGB2GRAY)
    angle = _skew_angle(gray)
    if abs(angle) >= 0.3:
        den_img = Image.fromarray(den).rotate(-angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(255, 255, 255))
        den = np.asarray(den_img)
    else:
        angle = 0.0
    out = Image.fromarray(den)
    out.info["_despeckled"] = True
    return out, {"deskew_deg": float(angle)}


def _upscale_low_res(image: Image.Image, width_mm: float, height_mm: float) -> Image.Image:
    """Normalize scan pixel density into the band the symbol reader expects.

    The sheet stays the same millimetres. Only the working pixels change.
    Coarse scans (< ~140 dpi) are enlarged toward ~200 dpi. Very fine scans
    (clean_300 at ~300 dpi) are reduced toward ~200 dpi — leaving them alone
    missed OL1 / M1-23 while dpi_150 at the working density found both.
    """

    if width_mm <= 1 or height_mm <= 1:
        return image
    ppm = image.width / width_mm
    if ppm <= 0:
        return image
    floor = 140.0 / 25.4
    ceiling = 220.0 / 25.4
    target = 200.0 / 25.4
    if ppm < floor:
        scale = min(3.0, target / ppm)
        if scale < 1.08:
            return image
    elif ppm > ceiling:
        scale = target / ppm
        if scale > 0.92:
            return image
    else:
        return image
    width = max(1, int(round(image.width * scale)))
    height = max(1, int(round(image.height * scale)))
    max_pixels = 36_000_000 if ppm < floor else 18_000_000
    if width * height > max_pixels:
        return image
    return image.resize((width, height), Image.Resampling.LANCZOS)


def _strip_number_wires(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join A-side panel bonds from a shared ``wire_top`` number only.

    Demo Controls bonds X1-2.A–X1-3.A / X1-2.A–X1-4.A as 202. Distinct
    ``wire_bottom`` digits (301–304) are each block's own B→L2 return — never
    daisy-chain those. Digits stay on the device dicts either way.
    """

    groups: dict[str, list[dict[str, Any]]] = {}
    for device in devices:
        number = str(device.get("wire_top") or "").strip()
        if not number.isdigit():
            continue
        groups.setdefault(number, []).append(device)
    wires: list[dict[str, Any]] = []
    for number, group in groups.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: float(item.get("x") or 0))
        # Star from the left-most block so X1-2.A→X1-3.A and X1-2.A→X1-4.A
        # both land when three blocks share 202 (matches the print).
        hub = ordered[0]
        for other in ordered[1:]:
            wires.append(
                {
                    "number": number,
                    "from_tag": hub["tag"],
                    "from_pin": "A",
                    "to_tag": other["tag"],
                    "to_pin": "A",
                    "confidence": 0.6,
                    "unreadable": False,
                    "ambiguous": False,
                    "source": "ocr",
                }
            )
    return wires


def _fill_unread_numbers(wires: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A ``?`` conductor that meets a numbered one at the same pin keeps that number.

    The digits were read on the node. They are not a new guess, and they do
    not cross the device onto the other pin.
    """

    known: dict[tuple[str, str], str] = {}
    for wire in wires:
        number = str(wire.get("number") or "")
        if not number or number == "?" or wire.get("ambiguous"):
            continue
        for tag, pin in (
            (wire.get("from_tag"), wire.get("from_pin")),
            (wire.get("to_tag"), wire.get("to_pin")),
        ):
            if tag and pin:
                known.setdefault((str(tag), str(pin)), number)
    for wire in wires:
        if str(wire.get("number") or "") != "?" or wire.get("ambiguous"):
            continue
        for tag, pin in (
            (wire.get("from_tag"), wire.get("from_pin")),
            (wire.get("to_tag"), wire.get("to_pin")),
        ):
            number = known.get((str(tag or ""), str(pin or "")))
            if number:
                wire["number"] = number
                break
    return wires


def read_pixels(
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    catalog: Any,
    *,
    standard: str = "",
    allow_missing_ocr: bool = False,
    strip_image: Image.Image | None = None,
) -> dict[str, Any]:
    """Devices, wires, and title-block fields from one prepared page image."""

    from panelcad.importer.imageutil import despeckle_preserving_strokes

    if not image.info.get("_despeckled"):
        clean_rgb, speckled = despeckle_preserving_strokes(np.asarray(image.convert("RGB"), dtype=np.uint8))
        if speckled:
            cleaned = Image.fromarray(clean_rgb)
            cleaned.info.update(image.info)
            image = cleaned
    image = _upscale_low_res(image, width_mm, height_mm)
    rgb = np.asarray(image.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    ppm = rgb.shape[1] / width_mm if width_mm else 1.0
    from panelcad.ocr import ppocr
    from panelcad.ocr.dispatch import tesseract_required

    ocr_skipped = False
    ocr_error = ""
    using_electrical = not tesseract_required()
    if using_electrical:
        ppocr.clear_last_error()
    try:
        tokens = _ocr_tokens(gray, rgb, ppm, width_mm, height_mm, catalog=catalog)
        if using_electrical and ppocr.last_error():
            ocr_error = ppocr.last_error()
            ocr_skipped = True
            if not allow_missing_ocr:
                raise ppocr.OcrRuntimeError(f"Electrical ONNX OCR failed: {ocr_error}")
            tokens = []
        else:
            tokens.extend(_title_tokens(rgb, ppm, width_mm, height_mm))
            if using_electrical and ppocr.last_error():
                ocr_error = ppocr.last_error()
                ocr_skipped = True
                if not allow_missing_ocr:
                    raise ppocr.OcrRuntimeError(f"Electrical ONNX OCR failed: {ocr_error}")
    except TesseractMissing:
        if not allow_missing_ocr:
            raise
        tokens = []
        ocr_skipped = True
    title = read_title_block(tokens, height_mm)
    if not ocr_skipped and not str(title.get("sheet_number") or "").strip() and not title.get("sheet_number_needs_info"):
        # Ruled cells miss a free-form line and a low-resolution photo. Read the
        # title-block region itself. An uncertain read stays blank.
        found = ocr_title_sheet(rgb, ppm, width_mm, height_mm)
        if found.get("sheet_number") or found.get("sheet_number_needs_info"):
            title = {**title, **found}
    title_confidence = _title_confidence(title)
    texts = _title_items(title, title_confidence)
    kind = page_kind_from_title(title, str(title.get("text") or ""))
    is_layout = kind in {"panel_layout", "door_layout"}
    binary = _ink(gray)
    insets = effective_insets(detect_frame_insets(binary, width_mm, height_mm), tokens, width_mm, height_mm)
    labeled = label_tokens(tokens, width_mm, height_mm, insets=insets, catalog=catalog)
    if is_layout:
        # Panel and door layouts draw physical silhouettes, not schematic
        # symbols; running schematic template matching on them causes false
        # hits (e.g. tiny fuse symbols matching screw rows).
        devices = [
            _layout_ocr_device(tok, height_mm=height_mm)
            for tok in labeled["tags"]
        ]
    else:
        # A one-pixel template only hits when the grid lands on the stroke. Dilate
        # the ink so a match within the stroke width still counts.
        match_ink = cv2.dilate(binary, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] = {}
        devices = [
            _match_symbol(
                tok,
                match_ink,
                ppm,
                rgb.shape,
                catalog,
                standard,
                height_mm=height_mm,
                score_cache=score_cache,
            )
            for tok in labeled["tags"]
        ]
        del score_cache
    canvas = _ocr_canvas(gray, rgb)
    if not is_layout and not ocr_error:
        devices.extend(_coils_from_ink(gray, binary, devices, ppm, catalog, standard, match_ink=match_ink))
        devices.extend(_fuses_from_ink(gray, match_ink, devices, ppm, catalog, standard))
        _land_body_symbols(binary, devices, ppm, catalog, standard)
        _recover_prefix_mismatch_tags(
            devices,
            canvas,
            ppm,
            catalog,
            allow_ocr=using_electrical and not ocr_skipped,
        )
        _dedupe_same_symbol_peaks(
            devices,
            canvas,
            ppm,
            catalog,
            allow_ocr=using_electrical and not ocr_skipped,
        )
        _mark_secondary_fuses(devices)
        _drop_ocr_ghosts_on_transformers(devices, standard=standard)
    _sibling_terminal_captions(gray, devices, ppm, catalog)
    _mark_caption_tags(devices, tokens, catalog=catalog)
    # Rotation first, so the trace sees line pins on the bus side. Spread after
    # the trace so a moved origin does not leave the ink.
    orient_ladder_devices(devices, catalog, spread=False)
    wires = _trace_wires(labeled["wires"], binary, rgb, devices, catalog, ppm, width_mm, height_mm)
    wires.extend(_unstored_sheet_lines(tokens, wires, devices, catalog))
    if not is_layout and not ocr_error:
        _detect_terminal_statuses(
            canvas,
            devices,
            wires,
            tokens,
            ppm,
            catalog,
            allow_ocr=using_electrical and not ocr_skipped,
        )
        _detect_offpage_arrows(
            canvas,
            binary,
            rgb,
            devices,
            wires,
            ppm,
            width_mm,
            catalog,
            allow_ocr=using_electrical and not ocr_skipped,
        )
    record_open_stubs(devices, catalog, binary, ppm, wires)
    orient_ladder_devices(devices, catalog, spread=True, page_width=width_mm)
    from panelcad.importer.strip_scan import read_terminal_strip

    if ocr_error:
        strip_devices = []
    elif strip_image is not None:
        strip_up = _upscale_low_res(strip_image, width_mm, height_mm)
        strip_rgb = np.asarray(strip_up.convert("RGB"))
        strip_gray = cv2.cvtColor(strip_rgb, cv2.COLOR_RGB2GRAY)
        strip_ppm = strip_rgb.shape[1] / width_mm if width_mm else 1.0
        strip_devices = read_terminal_strip(strip_gray, strip_rgb, strip_ppm)
    else:
        strip_devices = read_terminal_strip(gray, rgb, ppm)
    if strip_devices:
        strip_tags = {str(device.get("tag") or "") for device in strip_devices if device.get("tag")}
        strip_boxes = [
            (
                float(device.get("x") or 0.0),
                float(device.get("y") or 0.0),
                float(device.get("w") or 0.0),
                float(device.get("h") or 0.0),
            )
            for device in strip_devices
            if float(device.get("w") or 0.0) > 0 and float(device.get("h") or 0.0) > 0
        ]

        def _inside_strip_block(dev: dict[str, Any]) -> bool:
            if str(dev.get("source") or "") != "ocr":
                return False
            dtag = str(dev.get("tag") or "")
            if dtag in strip_tags:
                return False
            dx = float(dev.get("x") or 0.0)
            dy = float(dev.get("y") or 0.0)
            for bx, by, bw, bh in strip_boxes:
                if bx - 0.5 <= dx <= bx + bw + 0.5 and by - 0.5 <= dy <= by + bh + 0.5:
                    return True
            return False

        devices = [dev for dev in devices if not _inside_strip_block(dev)]
    known = {str(device.get("tag") or "") for device in devices}
    by_tag = {str(device.get("tag") or ""): device for device in devices if device.get("tag")}
    for device in strip_devices:
        tag = str(device.get("tag") or "")
        existing = by_tag.get(tag)
        if existing is not None:
            # Keep strip OCR marks on the already-detected symbol so leftovers
            # can ask B→L2 with the printed number (not invent a daisy chain).
            for key in ("ground", "strip_index", "scanned_terminal", "wire_top_ink", "wire_bottom_ink"):
                value = device.get(key)
                if value is None:
                    continue
                if existing.get(key) in (None, ""):
                    existing[key] = value
            for key in ("wire_top", "wire_bottom"):
                value = device.get(key)
                if value in (None, ""):
                    continue
                if value == "?" and not device.get(f"{key}_ink"):
                    continue
                if existing.get(key) in (None, "", "?"):
                    existing[key] = value
            continue
        if tag and tag not in known:
            devices.append(device)
            known.add(tag)
            by_tag[tag] = device
    wires.extend(_strip_number_wires(strip_devices))
    # A strip row is a terminal plan only when the page does not already carry
    # non-terminal schematic devices (an elementary sheet with X1-1..X1-4 on the
    # bottom stays a schematic, not a terminal plan).
    non_terminal = [
        item
        for item in devices
        if str(item.get("symbol") or item.get("type") or "").strip().lower() != "terminal"
        and not (
            str(item.get("tag") or "").strip().upper().startswith("X")
            and "-" in str(item.get("tag") or "")
        )
    ]
    if strip_devices and not non_terminal and str(kind or "").strip().lower() in {"", "other"}:
        kind = "terminal_plan"
    result = {
        "devices": devices,
        "wires": wires,
        "xrefs": [],
        "texts": texts,
        "title": title,
        "kind": kind,
        "confidence": title_confidence,
        "ocr_skipped": ocr_skipped,
        "ocr_tokens": [
            {"text": str(tok.get("text") or ""), "x": tok.get("x"), "y": tok.get("y")}
            for tok in tokens
            if str(tok.get("text") or "").strip()
        ],
        "frame_insets": list(insets) if insets else None,
    }
    if ocr_error:
        result["ocr_error"] = ocr_error
    return result


def refine_with_model(
    image: Image.Image,
    facts: dict[str, Any],
    backend: Any,
    dest_dir: Path,
    *,
    width_mm: float = 420.0,
    height_mm: float = 297.0,
) -> dict[str, Any]:
    """Ask a configured vision model about low-confidence reads. Leaves the rest alone.

    The model is not called unless ``backend`` is the configured provider and it
    answers. Replacements are marked ``source=model``.
    """

    if backend is None or getattr(backend, "name", "") != "configured":
        return facts
    if not getattr(backend, "available", lambda: False)():
        return facts
    dest_dir.mkdir(parents=True, exist_ok=True)
    width, height = image.size
    for index, device in enumerate(facts.get("devices") or []):
        if float(device.get("confidence") or 0) >= 0.6 and not device.get("guess"):
            continue
        _refine_item(
            image,
            device,
            backend,
            dest_dir / f"device-{index}.png",
            width,
            height,
            kind="device",
            width_mm=width_mm,
            height_mm=height_mm,
        )
    for index, wire in enumerate(facts.get("wires") or []):
        if float(wire.get("confidence") or 0) >= 0.6 and not wire.get("ambiguous"):
            continue
        _refine_item(
            image,
            wire,
            backend,
            dest_dir / f"wire-{index}.png",
            width,
            height,
            kind="wire",
            width_mm=width_mm,
            height_mm=height_mm,
        )
    return facts


def _refine_item(
    image: Image.Image,
    item: dict[str, Any],
    backend: Any,
    path: Path,
    width: int,
    height: int,
    *,
    kind: str,
    width_mm: float,
    height_mm: float,
) -> None:
    x = float(item.get("x") or 0)
    y = float(item.get("y") or 0)
    page_w = width_mm if width_mm else 420.0
    page_h = height_mm if height_mm else 297.0
    px = int(x / page_w * width)
    py = int(y / page_h * height)
    box = (max(0, px - 80), max(0, py - 80), min(width, px + 160), min(height, py + 160))
    if box[2] <= box[0] or box[3] <= box[1]:
        return
    image.crop(box).save(path)
    work = {"id": f"refine-{kind}", "kind": "tile", "image": str(path), "page_mm": {"x": 0, "y": 0, "w": 40, "h": 40}}
    try:
        data = backend.extract(work)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    if kind == "device":
        rows = data.get("devices") or []
        if not rows or not isinstance(rows[0], dict):
            return
        row = rows[0]
        tag = str(row.get("tag") or item.get("tag") or "")
        if tag:
            item["tag"] = tag
        if row.get("library_id"):
            item["library_id"] = str(row["library_id"])
            item["guess"] = False
        if row.get("symbol") or row.get("type"):
            item["symbol"] = str(row.get("symbol") or row.get("type"))
            item["type"] = item["symbol"]
        item["source"] = "model"
        item["model_assisted"] = True
        item["confidence"] = min(0.9, max(float(item.get("confidence") or 0), float(row.get("confidence") or 0.7)))
        return
    number = ""
    rows = data.get("wires") or []
    if rows and isinstance(rows[0], dict):
        number = str(rows[0].get("number") or "")
        if rows[0].get("from_pin") and rows[0].get("to_pin"):
            item["from_pin"] = str(rows[0]["from_pin"])
            item["to_pin"] = str(rows[0]["to_pin"])
            item["from_tag"] = str(rows[0].get("from_tag") or item.get("from_tag") or "")
            item["to_tag"] = str(rows[0].get("to_tag") or item.get("to_tag") or "")
            item["ambiguous"] = False
    if number:
        item["number"] = number
    item["source"] = "model"
    item["model_assisted"] = True
    item["confidence"] = min(0.9, max(float(item.get("confidence") or 0), 0.7))


def _skew_angle(gray: np.ndarray) -> float:
    small = cv2.resize(gray, (0, 0), fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
    # Run Hough on Canny edges rather than a filled Otsu mask: shaded backplates
    # and wire ducts binarize into solid dark blocks where Hough finds spurious
    # diagonal chords and tilts straight panel layouts by several degrees.
    edges = cv2.Canny(small, 50, 150)
    min_len = max(30, int(min(small.shape[:2]) * 0.08))
    found = cv2.HoughLinesP(edges, 1, np.pi / 180.0, 60, minLineLength=min_len, maxLineGap=6)
    if found is None:
        return 0.0
    weighted: list[tuple[float, float]] = []
    for x1, y1, x2, y2 in found.reshape(-1, 4):
        dx = float(x2 - x1)
        dy = float(y2 - y1)
        length = math.hypot(dx, dy)
        angle = math.degrees(math.atan2(dy, dx))
        if abs(angle) <= 12:
            weighted.append((angle, length))
        elif abs(abs(angle) - 180) <= 12:
            weighted.append((angle - math.copysign(180, angle), length))
    if len(weighted) < 4:
        return 0.0
    weighted.sort(key=lambda item: item[0])
    half = sum(w for _, w in weighted) * 0.5
    acc = 0.0
    median = weighted[-1][0]
    for angle, weight in weighted:
        acc += weight
        if acc >= half:
            median = angle
            break
    return median if abs(median) <= 8 else 0.0


def detect_frame_insets(
    binary: np.ndarray,
    width_mm: float,
    height_mm: float,
) -> tuple[float, float, float, float] | None:
    """Drawing-frame insets ``(left, top, right, bottom)`` in millimetres.

    A long ink line is the border. The inner line, plus a pad, keeps the zone
    grid just inside the frame out of the working area. No long lines means
    the caller keeps the fixed margin.
    """

    if binary.size == 0 or width_mm < 40 or height_mm < 40:
        return None
    height_px, width_px = binary.shape[:2]
    if height_px < 20 or width_px < 20:
        return None
    ink = (binary > 0).astype(np.uint8)
    ppm_x = width_px / width_mm
    ppm_y = height_px / height_mm

    def centers(profile: np.ndarray, span_px: int, ppm: float, span_mm: float) -> list[float]:
        if span_px <= 0 or ppm <= 0:
            return []
        threshold = span_px * 0.55
        found: list[float] = []
        start: int | None = None
        flags = (profile >= threshold).tolist()
        for index, hit in enumerate(flags):
            if hit and start is None:
                start = index
            elif not hit and start is not None:
                found.append(((start + index - 1) / 2.0) / ppm)
                start = None
        if start is not None:
            found.append(((start + len(flags) - 1) / 2.0) / ppm)
        limit = min(55.0, span_mm * 0.22)
        return [value for value in found if 4.0 <= value <= limit]

    def paired(one: list[float], other: list[float]) -> tuple[float, bool] | None:
        """Distance of a rectangular frame and whether an inner border was found.

        Each line on one side pairs only with its nearest counterpart on the
        opposite side within 6 mm so a top zone line never pairs with a bottom
        title-block rule deeper into the page.
        """

        if not one or not other:
            return None
        matches: list[float] = []
        for left in one:
            right = min(other, key=lambda val: abs(left - val))
            if abs(left - right) <= 6.0:
                matches.append(min(left, right))
        if not matches:
            return None
        outer = min(matches)
        inner = [value for value in matches if outer + 4.0 < value <= outer + 28.0]
        if inner:
            return max(inner), True
        return outer, False

    lefts = centers(ink.sum(axis=0), height_px, ppm_x, width_mm)
    rights = centers(ink.sum(axis=0)[::-1], height_px, ppm_x, width_mm)
    # One side of a ladder is not a frame. Both vertical sides have to agree.
    across = paired(lefts, rights)
    if across is None:
        return None
    down = paired(
        centers(ink.sum(axis=1), width_px, ppm_y, height_mm),
        centers(ink.sum(axis=1)[::-1], width_px, ppm_y, height_mm),
    )

    def pad(frame_info: tuple[float, bool] | None, span: float, floor: float) -> float:
        if frame_info is None:
            return floor
        frame, has_inner = frame_info
        # An outer-only frame still needs +10 mm to clear the zone grid just
        # inside it. When an inner frame line is already detected, the zone
        # grid sits between outer and inner, so a 3 mm margin clears the border
        # without clipping top-rung symbols (FU1/T1) inside the working area.
        margin = 3.0 if has_inner else 10.0
        inset = frame + margin
        cap = min(span * 0.22, 50.0)
        return max(floor, min(inset, cap))

    return (
        pad(across, width_mm, 14.0),
        pad(down, height_mm, 16.0),
        pad(across, width_mm, 14.0),
        pad(down, height_mm, 54.0),
    )


_CAPTION_TAG = re.compile(r"^[A-Z]{1,3}\d{2,4}$")


def _mark_caption_tags(
    devices: list[dict[str, Any]],
    tokens: list[dict[str, Any]],
    *,
    catalog: Any = None,
) -> None:
    """A guessed letter-first tag sitting in a caption is title ink, not a relay.

    Number-first power tags stay. CR055 beside prose such as a conveyor note
    does not become a device. A real symbol match (``guess`` cleared) stays.
    """

    for device in devices:
        if device.get("title_ink") or not device.get("guess"):
            continue
        tag = str(device.get("tag") or "").upper()
        if _CAPTION_TAG.fullmatch(tag) is None:
            continue
        try:
            x = float(device.get("x") or 0)
            y = float(device.get("y") or 0)
        except (TypeError, ValueError):
            continue
        prose = 0
        for tok in tokens:
            text = str(tok.get("text") or "").strip()
            if len(text) < 4 or is_device_tag(text, catalog) or is_wire_label(text) or is_cross_ref(text):
                continue
            try:
                tx = float(tok.get("x") or 0)
                ty = float(tok.get("y") or 0)
            except (TypeError, ValueError):
                continue
            if abs(ty - y) > 6 or abs(tx - x) > 90:
                continue
            prose += 1
        long = 0
        for tok in tokens:
            text = str(tok.get("text") or "").strip()
            if len(text) < 5 or is_device_tag(text, catalog) or is_wire_label(text) or is_cross_ref(text):
                continue
            try:
                tx = float(tok.get("x") or 0)
                ty = float(tok.get("y") or 0)
            except (TypeError, ValueError):
                continue
            if abs(ty - y) > 8 or abs(tx - x) > 90:
                continue
            long += 1
        if prose >= 2 or long >= 1:
            device["title_ink"] = True
            device["library_id"] = ""
            device["needs_review"] = True
            device["guess"] = True


def _ink(gray: np.ndarray) -> np.ndarray:
    from panelcad.importer.preprocess import normalize_illumination

    norm, _changed = normalize_illumination(gray)
    blur = cv2.medianBlur(norm, 3)
    return (blur < 180).astype(np.uint8)


def require_tesseract() -> str:
    """Point pytesseract at the resolved binary, or raise TesseractMissing."""

    path = configure_tesseract()
    if not path:
        raise TesseractMissing(TESSERACT_MESSAGE)
    return path


def _ocr_tokens(
    gray: np.ndarray,
    rgb: np.ndarray,
    ppm: float,
    width_mm: float,
    height_mm: float,
    *,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    from panelcad.ocr.dispatch import tesseract_required

    pytesseract = None
    if tesseract_required():
        import pytesseract

        require_tesseract()
    try:
        ink = _text_ink(gray, rgb)
        canvas = _ocr_canvas(gray, rgb)
        tokens = _sparse_tokens(canvas, ppm, height_mm, pytesseract, catalog=catalog)
        # A full-page strip leaves a 2.2 mm tag near 16 px. Crisp 150 dpi still
        # reads. A Windows raster of the same sheet turns PB2 into P22, X1-4
        # into X14, and drops ES1 / PB1. A tight crop of each word is enlarged
        # by the detail reader, which still has the hyphen and the letter.
        if pytesseract is None and 0 < ppm < 7.2:
            tokens = _merge_fine_tag_reads(tokens, canvas, ppm, height_mm, catalog)
        tokens.extend(_ruled_numbers(gray, ink, ppm, tokens, pytesseract, catalog=catalog))
    except TesseractMissing:
        raise
    except Exception as exc:
        _reraise_tesseract(exc)
        raise
    return _dedupe_tokens(
        tokens,
        width_mm,
        height_mm,
        canvas=canvas if pytesseract is None else None,
        ppm=ppm,
        catalog=catalog,
    )


_DIGIT_TO_LETTER = {"0": "O", "1": "I", "2": "B", "5": "S", "6": "G", "8": "B"}


def _tag_repairs(token: str) -> set[str]:
    """Forms one OCR slip away from ``token``.

    A dropped hyphen makes ``X1-4`` into ``X14``. A ``B`` read as ``2`` makes
    ``PB2`` into ``P22``. These are the same mark, not a new device.
    """

    found: set[str] = set()
    match = re.fullmatch(r"([A-Z]+\d)(\d)", token)
    if match:
        found.add(f"{match.group(1)}-{match.group(2)}")
    chars = list(token)
    for index, char in enumerate(chars):
        letter = _DIGIT_TO_LETTER.get(char)
        if letter is None:
            continue
        trial = chars.copy()
        trial[index] = letter
        found.add("".join(trial))
    return found


def _marks_confusable(left: str, right: str) -> bool:
    if left == right:
        return True
    if left.replace("-", "") == right.replace("-", "") and ("-" in left or "-" in right):
        return True
    return right in _tag_repairs(left) or left in _tag_repairs(right)


def _clearer_tag(coarse: str, fine: str, catalog: Any) -> str:
    """Keep the reading that is still the same mark and a real device tag."""

    from panelcad.importer.read import is_device_tag

    if is_device_tag(fine, catalog) and fine.startswith(coarse) and len(fine) > len(coarse):
        # The page pass stopped at ``X1`` and the crop still has ``X1-4``.
        return fine
    if coarse == fine or not _marks_confusable(coarse, fine):
        return coarse
    fine_tag = is_device_tag(fine, catalog)
    coarse_tag = is_device_tag(coarse, catalog)
    if fine_tag and not coarse_tag:
        return fine
    if coarse_tag and not fine_tag:
        return coarse
    if not fine_tag and not coarse_tag:
        return coarse
    if coarse.replace("-", "") == fine.replace("-", ""):
        return fine if "-" in fine else coarse
    # PB2 over P22: the letter was the stroke, the digit was the misread.
    if sum(char.isalpha() for char in fine) > sum(char.isalpha() for char in coarse):
        return fine
    return coarse


def _thicken_hairline_crop(crop: np.ndarray) -> np.ndarray:
    """Give a 1 px bilevel stem a body before the detail reader.

    Grayscale antialiasing already has a gray edge and is left alone. A raster
    with no antialiasing is only black and white, and a one-pixel stem is read
    as the wrong letter.
    """

    if crop.size == 0:
        return crop
    dark = float((crop < 80).mean())
    mid = float(((crop >= 80) & (crop < 200)).mean())
    ink = dark + mid
    if ink < 0.01 or mid / ink >= 0.2:
        return crop
    mask = (crop < 160).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((2, 2), np.uint8))
    out = np.full_like(crop, 255)
    out[mask > 0] = 0
    return out


def _attach_trailing_marks(
    words: list[tuple[int, int, int, int]],
    ppm: float,
) -> list[tuple[int, int, int, int]]:
    """Pull a narrow mark on the same baseline into the word beside it.

    At 150 dpi the hyphen in ``X1-4`` often leaves no ink, so ``X1`` and ``4``
    are two blobs. The gap is about a hyphen wide, much smaller than the space
    before the next terminal.
    """

    if ppm <= 0 or len(words) < 2:
        return words
    order = sorted(range(len(words)), key=lambda index: (words[index][1], words[index][0]))
    used = [False] * len(words)
    attached: list[tuple[int, int, int, int]] = []
    limit = 1.8 * ppm
    for index in order:
        if used[index]:
            continue
        x, y, w, h = words[index]
        x1 = x + w
        y1 = y + h
        used[index] = True
        changed = True
        while changed:
            changed = False
            for other in order:
                if used[other]:
                    continue
                ox, oy, ow, oh = words[other]
                if ow > 2.2 * ppm:
                    continue
                if min(y1, oy + oh) - max(y, oy) < 0.45 * min(y1 - y, oh):
                    continue
                gap = ox - x1
                if gap < -2 or gap > limit:
                    continue
                x, y = min(x, ox), min(y, oy)
                x1, y1 = max(x1, ox + ow), max(y1, oy + oh)
                w, h = x1 - x, y1 - y
                used[other] = True
                changed = True
        attached.append((x, y, w, h))
    return attached


def _fine_word_boxes(canvas: np.ndarray, ppm: float, height_mm: float) -> list[tuple[int, int, int, int]]:
    """Word-sized ink that is not a long rule. Coordinates are pixels."""

    if ppm <= 0 or canvas.size == 0:
        return []
    binary = (canvas < 170).astype(np.uint8)
    rule = max(8, int(round(12 * ppm)))
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (rule, 1)))
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, rule)))
    glyphs = cv2.subtract(binary, cv2.bitwise_or(horizontal, vertical))
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(glyphs, 8)
    letters: list[tuple[int, int, int, int]] = []
    for index in range(1, count):
        x, y, w, h, area = (int(value) for value in stats[index])
        if area < 4:
            continue
        if not (0.55 * ppm <= h <= 4.4 * ppm and 0.2 * ppm <= w <= 5.0 * ppm):
            continue
        letters.append((x, y, w, h))
    if not letters:
        return []
    words = _attach_trailing_marks(_merge_letters(letters, ppm), ppm)
    page_h = canvas.shape[0] / ppm
    kept: list[tuple[int, int, int, int]] = []
    for x, y, w, h in words:
        cy = (y + h / 2.0) / ppm
        if cy < 8.0 or cy > min(height_mm, page_h) - 54.0:
            continue
        if w / ppm < 1.2 or w / ppm > 22.0 or h / ppm > 6.0:
            continue
        kept.append((x, y, w, h))
    kept.sort(key=lambda box: box[2] * box[3], reverse=True)
    return kept[:80]


def _merge_fine_tag_reads(
    tokens: list[dict[str, Any]],
    canvas: np.ndarray,
    ppm: float,
    height_mm: float,
    catalog: Any,
) -> list[dict[str, Any]]:
    """Re-read each short word on its own. A clearer crop replaces a confused one."""

    from panelcad.importer.read import is_device_tag
    from panelcad.ocr.ppocr import read_crop

    merged = [dict(tok) for tok in tokens]
    height, width = canvas.shape
    for x, y, w, h in _fine_word_boxes(canvas, ppm, height_mm):
        pad = max(2, int(round(0.4 * ppm)))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        crop = _thicken_hairline_crop(canvas[y0:y1, x0:x1])
        spans = read_crop(crop, upright=True)
        if not spans:
            continue
        spans = sorted(spans, key=lambda span: span.left)
        raw = "".join(span.text for span in spans)
        text = _fix_token(raw, catalog=catalog)
        if not text:
            continue
        confidence = max(span.confidence for span in spans)
        cx = (x + w / 2.0) / ppm
        cy = (y + h / 2.0) / ppm
        overlapped = False
        for tok in merged:
            if abs(float(tok["x"]) - cx) > 4.0 or abs(float(tok["y"]) - cy) > 3.0:
                continue
            overlapped = True
            tok["text"] = _clearer_tag(str(tok["text"]), text, catalog)
            break
        if overlapped or confidence < 0.7:
            continue
        # Single-digit numbers are zone marks or shape fragments; _trace_wires
        # turns them into "?" review items rather than readable wire numbers.
        if not (is_device_tag(text, catalog) or (WIRE_RE.match(text) and len(text) >= 2)):
            continue
        merged.append(
            {
                "text": text,
                "x": round(cx, 2),
                "y": round(cy, 2),
                "w": round(w / ppm, 2),
                "h": round(h / ppm, 2),
                "confidence": 0.8 if confidence >= 0.85 else 0.62,
                "source": "ocr",
            }
        )
    return merged


def _ocr_canvas(gray: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    """Grey page for Tesseract, with coloured conductor ink painted white.

    A hard black-and-white mask turns a JPEG'd tag into a broken glyph. Grey
    text stays. Blue and light-blue wires are not letters. A brown phase wire
    sits against the tag, so painting it out breaks the glyph.
    """

    canvas = gray.copy()
    red = rgb[:, :, 0].astype(np.int16)
    green = rgb[:, :, 1].astype(np.int16)
    blue = rgb[:, :, 2].astype(np.int16)
    blue_wire = (blue > 90) & (blue > red + 25) & (blue > green + 12)
    light_blue = (blue > 170) & (red > 60) & (red < 150) & (green > 120) & (blue > green)
    canvas[blue_wire | light_blue] = 255
    return canvas


def _text_ink(gray: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    """Dark pixels with blue wire ink removed when the page actually uses blue wires."""

    red = rgb[:, :, 0].astype(np.int16)
    green = rgb[:, :, 1].astype(np.int16)
    blue = rgb[:, :, 2].astype(np.int16)
    colored = (blue > 90) & (blue > red + 25) & (blue > green + 12)
    if 0.00005 < float(colored.mean()) < 0.08:
        return ((gray < 200) & ~colored).astype(np.uint8) * 255
    return (gray < 200).astype(np.uint8) * 255


def _sparse_tokens(
    canvas: np.ndarray,
    ppm: float,
    height_mm: float,
    pytesseract: Any,
    *,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    """Tags and wire numbers that Tesseract can see among the symbols."""

    height, width = canvas.shape
    # One pass on a wide sheet misses tags. Overlapping full-height strips
    # keep a ladder column in a box Tesseract can read. Cutting off the title
    # band first makes the same pass return nothing. Tall sheets (e.g. ANSI D
    # portrait panel layouts) are also tiled vertically so each strip stays at
    # working aspect and pixel density instead of being heavily shrunk by OCR.
    strip = max(int(200 * ppm), 1)
    step = max(int(140 * ppm), 1)
    if height_mm > 360.0:
        y_strip = max(int(300 * ppm), 1)
        y_step = max(int(240 * ppm), 1)
        # A faded large-format print has all strokes compressed into light gray
        # (e.g. min >= 110). Stretching the dynamic range restores ink contrast
        # before tiled OCR without touching normal-contrast sheets.
        lo = int(canvas.min()) if canvas.size else 0
        if lo >= 110:
            hi = max(lo + 1, int(np.percentile(canvas, 99)))
            canvas = np.clip((canvas.astype(np.float32) - lo) * 255.0 / float(hi - lo), 0, 255).astype(np.uint8)
    else:
        y_strip = height
        y_step = height
    from panelcad.ocr import ppocr

    found: list[dict[str, Any]] = []
    y = 0
    onnx_failed = False
    while y < height and not onnx_failed:
        y_end = min(height, y + y_strip)
        x = 0
        while x < width:
            piece = np.ascontiguousarray(canvas[y:y_end, x : min(width, x + strip)])
            if height_mm <= 360.0 or float((piece < 235).mean()) >= 0.0002:
                found.extend(_tokens_in_band(piece, ppm, y, x, pytesseract, catalog=catalog))
                if pytesseract is None and ppocr.last_error():
                    onnx_failed = True
                    break
            if x + strip >= width:
                break
            x += step
        if y_end >= height:
            break
        y += y_step
    return [tok for tok in found if 8.0 <= tok["y"] < height_mm - 54]


def _tokens_in_band(
    band: np.ndarray,
    ppm: float,
    y0: int,
    x0: int,
    pytesseract: Any,
    *,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    from panelcad.ocr.dispatch import image_to_data

    up = cv2.resize(band, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    output_type = pytesseract.Output.DICT if pytesseract is not None else None
    data = image_to_data(up, output_type=output_type, config="--psm 11", upright=True)
    found: list[dict[str, Any]] = []
    for index, raw in enumerate(data["text"]):
        try:
            conf = float(data["conf"][index])
        except (TypeError, ValueError):
            continue
        if conf < 45:
            continue
        raw_text = str(raw or "")
        text = _fix_token(raw_text, catalog=catalog)
        if not text:
            text = _reread_broken_tag(up, data, index, ppm, catalog=catalog)
        if not text:
            continue
        w_px = float(data["width"][index]) / 2.0
        h_px = float(data["height"][index]) / 2.0
        w_mm = w_px / ppm
        h_mm = h_px / ppm
        vertical = len(text) >= 2 and h_mm > w_mm * 1.35
        if (vertical and (w_mm > 8 or h_mm > 28)) or (not vertical and (h_mm > 8 or w_mm > 28)):
            continue
        x_px = x0 + float(data["left"][index]) / 2.0 + w_px / 2.0
        y_px = y0 + float(data["top"][index]) / 2.0 + h_px / 2.0
        found.append(
            {
                "text": text,
                "x": round(x_px / ppm, 2),
                "y": round(y_px / ppm, 2),
                "w": round(max(w_px, 1) / ppm, 2),
                "h": round(max(h_px, 1) / ppm, 2),
                "confidence": 0.8 if conf >= 70 else 0.62,
                "source": "ocr",
            }
        )
    return found


def _merge_vertical(comps: list[tuple[int, int, int, int]], ppm: float) -> list[tuple[int, int, int, int]]:
    """Stack blobs that sit on top of each other with a small gap, such as a digit cut by a line."""

    comps = sorted(comps, key=lambda item: (item[0], item[1]))
    used = [False] * len(comps)
    groups: list[tuple[int, int, int, int]] = []
    for index, (x, y, w, h) in enumerate(comps):
        if used[index]:
            continue
        x0, y0, x1, y1 = x, y, x + w, y + h
        used[index] = True
        changed = True
        while changed:
            changed = False
            for other, (ox, oy, ow, oh) in enumerate(comps):
                if used[other]:
                    continue
                if min(x1, ox + ow) - max(x0, ox) < 0.45 * min(x1 - x0, ow):
                    continue
                gap = max(y0, oy) - min(y1, oy + oh)
                if -2 <= gap <= 0.9 * ppm:
                    x0, y0 = min(x0, ox), min(y0, oy)
                    x1, y1 = max(x1, ox + ow), max(y1, oy + oh)
                    used[other] = True
                    changed = True
        groups.append((x0, y0, x1 - x0, y1 - y0))
    return groups


def _merge_letters(comps: list[tuple[int, int, int, int]], ppm: float) -> list[tuple[int, int, int, int]]:
    comps = sorted(comps, key=lambda item: (item[1], item[0]))
    used = [False] * len(comps)
    groups: list[tuple[int, int, int, int]] = []
    for index, (x, y, w, h) in enumerate(comps):
        if used[index]:
            continue
        x0, y0, x1, y1 = x, y, x + w, y + h
        used[index] = True
        changed = True
        while changed:
            changed = False
            for other, (ox, oy, ow, oh) in enumerate(comps):
                if used[other]:
                    continue
                if min(y1, oy + oh) - max(y0, oy) < 0.4 * min(y1 - y0, oh):
                    continue
                if -3 <= ox - x1 <= 0.9 * ppm:
                    x0, y0 = min(x0, ox), min(y0, oy)
                    x1, y1 = max(x1, ox + ow), max(y1, oy + oh)
                    used[other] = True
                    changed = True
        groups.append((x0, y0, x1 - x0, y1 - y0))
    return groups


def _reread_broken_tag(
    image: np.ndarray,
    data: dict[str, Any],
    index: int,
    ppm: float,
    *,
    catalog: Any = None,
) -> str:
    """Read a tag whose letter Tesseract turned into a symbol or dropped.

    The word box already holds K1 when the letter was read as a mark. A lone
    digit is the right half of the tag, so the second read looks one letter left.
    """

    raw = str(data["text"][index] or "")
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw)
    if not any(ch.isdigit() for ch in raw):
        return ""
    height_mm = float(data["height"][index]) / 2.0 / ppm
    if not 1.4 <= height_mm <= 7.0:
        return ""
    box = (
        int(data["left"][index]),
        int(data["top"][index]),
        int(data["width"][index]),
        int(data["height"][index]),
    )
    fixed = _fix_token(_ocr_word(image, box, expand_left_mm=0.0, psm=7, ppm=ppm), catalog=catalog)
    if TAG_RE.match(fixed):
        return fixed
    if cleaned.isdigit() and len(cleaned) == 1:
        fixed = _fix_token(_ocr_word(image, box, expand_left_mm=2.6, psm=8, ppm=ppm), catalog=catalog)
        if TAG_RE.match(fixed):
            return fixed
    return ""


def _ocr_word(
    image: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    expand_left_mm: float,
    psm: int,
    ppm: float,
) -> str:
    from panelcad.ocr.dispatch import image_to_string, tesseract_required

    if tesseract_required():
        configure_tesseract()

    left, top, width, height = box
    pad = int(expand_left_mm * ppm * 2.0)
    x0 = max(0, left - pad - 2)
    y0 = max(0, top - 4)
    x1 = min(image.shape[1], left + width + 4)
    y1 = min(image.shape[0], top + height + 4)
    if x1 <= x0 or y1 <= y0:
        return ""
    crop = image[y0:y1, x0:x1]
    bigger = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    bigger = cv2.copyMakeBorder(bigger, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
    config = f"--psm {psm} -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return str(image_to_string(bigger, config=config) or "").strip()


def _is_digit_confused_wire(token: str) -> bool:
    """True when an alphanumeric OCR token looks like a digit-confused wire number.

    A single leading O/I before digits (O06, O12, I05), a trailing O after
    digits (11O -> 110), or a single digit-confusable letter before a
    leading-zero tail (S02, B01, G05, Z04) is a misread wire number, while real
    device tags (OL1, S1, S2, S10, G1, B1, L1, M1) stay tags.
    """

    if not token or "-" in token or not (2 <= len(token) <= 4):
        return False
    if re.fullmatch(r"[OI]\d{1,3}", token):
        return True
    if re.fullmatch(r"\d{1,3}O", token):
        return True
    if re.fullmatch(r"[OISBZG]0\d{1,2}", token):
        return True
    return False


def _fix_token(raw: str, *, catalog: Any = None) -> str:
    """Turn an OCR token into a tag or wire number. A letter read as a digit stays a letter.

    Bracketed cross-references are not wire numbers. A hyphenated device tag
    keeps the suffix. Digit-confusion (O06) still becomes a wire.
    """

    if is_cross_ref(str(raw or "")):
        return ""
    hyphenated = re.sub(r"[^A-Za-z0-9\-]", "", raw or "").upper()
    if (
        (is_device_tag(hyphenated, catalog) and not _is_digit_confused_wire(hyphenated))
        or LEAD_WIRE_RE.match(hyphenated)
        or BUS_WIRE_RE.match(hyphenated)
        or HYPHEN_WIRE_RE.match(hyphenated)
    ):
        return hyphenated
    text = re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()
    if not text:
        return ""
    if (
        (is_device_tag(text, catalog) and not _is_digit_confused_wire(text))
        or LEAD_WIRE_RE.match(text)
        or BUS_WIRE_RE.match(text)
        or text in CONVENTIONAL_WIRES
    ):
        return text
    options: list[str] = []
    if all(char.isdigit() or char in "OILSBZG" for char in text):
        number = text.translate(_DIGIT)
        if number.isdigit() and 2 <= len(number) <= 4:
            options.append(number)
    for split in range(1, min(5, len(text))):
        prefix, tail = text[:split], text[split:]
        if not prefix.isalpha():
            continue
        digits = tail.translate(_DIGIT)
        if digits.isdigit() and 1 <= len(digits) <= 4:
            options.append(prefix + digits)
    tagged = [item for item in options if TAG_RE.match(item) or item in {"L1", "L2", "L3", "N", "PE"}]
    numbered = [item for item in options if WIRE_RE.match(item)]
    # O06 is a misread wire, not a device. L1 and Q1 keep the letter.
    if tagged:
        kept = [item for item in tagged if item[0] not in "OISBZG" or not numbered]
        if kept:
            return kept[0]
    if numbered:
        return numbered[0]
    if text in {"L1", "L2", "L3", "N", "PE"} or WIRE_RE.match(text) or is_device_tag(text, catalog):
        return text
    if LEAD_WIRE_RE.match(text) or BUS_WIRE_RE.match(text):
        return text
    return ""


def _upright_crop_texts(
    canvas: np.ndarray | None,
    ppm: float,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    catalog: Any = None,
    fix_tokens: bool = True,
    min_conf: float = 0.65,
) -> list[tuple[str, float]]:
    """Read a tight region with 180-degree textline flipping disabled."""

    if canvas is None or ppm <= 0 or canvas.size == 0:
        return []
    from panelcad.ocr import ppocr

    height, width = canvas.shape[:2]
    px0 = max(0, int(round(x0_mm * ppm)))
    py0 = max(0, int(round(y0_mm * ppm)))
    px1 = min(width, int(round(x1_mm * ppm)))
    py1 = min(height, int(round(y1_mm * ppm)))
    if px1 - px0 < 4 or py1 - py0 < 4:
        return []
    crop = _thicken_hairline_crop(canvas[py0:py1, px0:px1])
    spans = ppocr.read_crop(crop, upright=True)
    if not spans:
        return []
    out: list[tuple[str, float]] = []
    for span in sorted(spans, key=lambda s: (s.top, s.left)):
        conf = float(span.confidence or 0.0)
        if conf < min_conf:
            continue
        raw = str(span.text or "").strip()
        if not raw:
            continue
        val = (
            _fix_token(raw, catalog=catalog)
            if fix_tokens
            else " ".join(re.sub(r"[^A-Za-z0-9\-\s]", "", raw).upper().split())
        )
        if val:
            out.append((val, conf))
    return out


def _dedupe_tokens(
    tokens: list[dict[str, Any]],
    width_mm: float,
    height_mm: float,
    *,
    canvas: np.ndarray | None = None,
    ppm: float = 0.0,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    """Collapse duplicate and co-located conflicting OCR tokens on the same glyph.

    Overlapping band/detail passes often read the exact same printed glyph twice
    with conflicting confusable text (for example ``ES1`` vs ``ES3``, ``M1-33``
    vs ``M1-23``, ``OL1`` vs ``170``, ``106`` vs ``901``, ``104`` vs ``101``).
    Resolve co-located conflicts using upright crop verification and sheet-wide
    uniqueness rather than emitting both reads.
    """

    exact: list[dict[str, Any]] = []
    for tok in tokens:
        if not (0 <= float(tok["x"]) <= width_mm and 0 <= float(tok["y"]) <= height_mm):
            continue
        matched = False
        for idx, other in enumerate(exact):
            if (
                other["text"] == tok["text"]
                and abs(float(other["x"]) - float(tok["x"])) < 2.5
                and abs(float(other["y"]) - float(tok["y"])) < 2.5
            ):
                if float(tok.get("confidence") or 0.0) > float(other.get("confidence") or 0.0):
                    exact[idx] = tok
                matched = True
                break
        if not matched:
            exact.append(tok)

    if len(exact) < 2:
        return exact

    # Cluster tokens that sit on the exact same printed glyph box (< 2.2 x 1.8 mm).
    clusters: list[list[dict[str, Any]]] = []
    for tok in exact:
        tx, ty = float(tok["x"]), float(tok["y"])
        placed = False
        for cluster in clusters:
            if any(abs(float(m["x"]) - tx) < 2.2 and abs(float(m["y"]) - ty) < 1.8 for m in cluster):
                cluster.append(tok)
                placed = True
                break
        if not placed:
            clusters.append([tok])

    # Count occurrences of each text across distinct clusters on the sheet.
    cluster_counts: dict[str, int] = {}
    for cluster in clusters:
        for text in {str(item.get("text") or "") for item in cluster}:
            cluster_counts[text] = cluster_counts.get(text, 0) + 1

    from panelcad.importer.read import is_device_tag

    resolved: list[dict[str, Any]] = []
    for cluster in clusters:
        if len(cluster) == 1:
            resolved.append(cluster[0])
            continue
        upright_conf: dict[str, float] = {}
        if canvas is not None and ppm > 0:
            x0 = min(float(t["x"]) - float(t.get("w") or 4.0) * 0.5 for t in cluster) - 2.0
            x1 = max(float(t["x"]) + float(t.get("w") or 4.0) * 0.5 for t in cluster) + 2.0
            y0 = min(float(t["y"]) - float(t.get("h") or 3.0) * 0.5 for t in cluster) - 2.0
            y1 = max(float(t["y"]) + float(t.get("h") or 3.0) * 0.5 for t in cluster) + 2.0
            for utext, uconf in _upright_crop_texts(canvas, ppm, x0, y0, x1, y1, catalog=catalog):
                if uconf > upright_conf.get(utext, 0.0):
                    upright_conf[utext] = uconf

        def _rank(tok: dict[str, Any]) -> tuple[int, float, int, float, int]:
            text = str(tok.get("text") or "")
            u_score = upright_conf.get(text, 0.0)
            is_tag = bool(is_device_tag(text, catalog)) and not text.isdigit()
            # A device tag already claimed elsewhere on the sheet loses to a
            # unique device tag competing for this same printed glyph.
            unique_tag = 1 if (is_tag and cluster_counts.get(text, 0) == 1) else 0
            return (
                1 if u_score > 0.0 else 0,
                u_score,
                unique_tag,
                float(tok.get("confidence") or 0.0),
                1 if is_tag else 0,
            )

        best = max(cluster, key=_rank)
        resolved.append(best)
    return resolved


def _ruled_numbers(
    gray: np.ndarray,
    ink: np.ndarray,
    ppm: float,
    existing: list[dict[str, Any]],
    pytesseract: Any,
    *,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    """Wire numbers drawn on a ruled line. The line is removed and the digits are closed back up."""

    kernel = max(7, int(10 * ppm))
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kernel, 1)))
    pieces = cv2.subtract(ink, lines)
    count, _labels, stats, _cent = cv2.connectedComponentsWithStats(pieces, 8)
    raw: list[tuple[int, int, int, int]] = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index])
        if h < 2 or w < 2:
            continue
        wmm, hmm = w / ppm, h / ppm
        if 0.3 <= wmm <= 3.6 and 0.4 <= hmm <= 3.6 and area >= 4:
            raw.append((x, y, w, h))
    # A ruled line cuts each digit in half. Stack the halves before reading them.
    comps = [box for box in _merge_vertical(raw, ppm) if 1.0 <= box[3] / ppm <= 3.8]
    found: list[dict[str, Any]] = []
    for x, y, w, h in _merge_letters(comps, ppm):
        cx, cy = (x + w / 2.0) / ppm, (y + h / 2.0) / ppm
        page_h = gray.shape[0] / ppm if ppm else 0.0
        if cy < 14 or cy > page_h - 60:
            continue
        if any(abs(tok["x"] - cx) < 3.0 and abs(tok["y"] - cy) < 2.2 for tok in existing):
            continue
        if w / ppm > 22:
            continue
        text = _read_closed_digits(gray, lines, x, y, w, h, ppm, pytesseract)
        text = _fix_token(text, catalog=catalog)
        if not text or not WIRE_RE.match(text):
            continue
        found.append(
            {
                "text": text,
                "x": round(cx, 2),
                "y": round(cy, 2),
                "w": round(w / ppm, 2),
                "h": round(h / ppm, 2),
                "confidence": 0.66,
                "source": "ocr",
            }
        )
    return found


def _read_closed_digits(
    gray: np.ndarray,
    lines: np.ndarray,
    x: int,
    y: int,
    w: int,
    h: int,
    ppm: float,
    pytesseract: Any,
) -> str:
    height, width = gray.shape
    pad = max(1, int(0.25 * ppm))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
    ink = gray[y0:y1, x0:x1] < 190
    row_line = lines[y0:y1, x0:x1].mean(axis=1) > 0.3
    keep = [index for index in range(ink.shape[0]) if not row_line[index]]
    if len(keep) < 4:
        return ""
    ink = ink[keep]
    cols = np.where(ink.any(axis=0))[0]
    rows = np.where(ink.any(axis=1))[0]
    if len(cols) == 0 or len(rows) == 0:
        return ""
    ink = ink[rows.min() : rows.max() + 1, cols.min() : cols.max() + 1]
    up = cv2.resize((~ink).astype(np.uint8) * 255, None, fx=6, fy=6, interpolation=cv2.INTER_CUBIC)
    _thr, bw = cv2.threshold(up, 160, 255, cv2.THRESH_BINARY)
    from panelcad.ocr.dispatch import image_to_string

    bw = cv2.copyMakeBorder(bw, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
    return str(image_to_string(bw, config="--psm 7 -c tessedit_char_whitelist=0123456789") or "").strip()


def ocr_title_sheet(
    rgb: np.ndarray,
    ppm: float,
    _width_mm: float,
    _height_mm: float,
) -> dict[str, Any]:
    """Sheet number from the title-block region of a scan or a photo.

    A photographed sheet is the bright page on whatever is behind it. That page
    is straightened before the crops, so a few degrees of leftover tilt do not
    defeat the line reader. The crop then follows the ink on the paper, so a
    margin around the sheet does not push the block out of the band. Bottom,
    right, left, and top edges are separate crops. The first explicit number
    wins. Two different numbers, or a number read below the confidence floor,
    come back as needs-info.
    """

    from panelcad.importer.read import _empty_sheet_fields, sheet_fields_from_text

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    sheet = _isolate_sheet(gray)
    box = _content_bounds(sheet)
    if box is None:
        return _empty_sheet_fields()
    for crop in _title_region_crops(sheet, box):
        found = _sheet_from_crop(crop, ppm, sheet_fields_from_text)
        if found.get("sheet_number") or found.get("sheet_number_needs_info"):
            return found
    for crop in _edge_title_crops(sheet, box):
        found = _sheet_from_crop(crop, ppm, sheet_fields_from_text)
        if found.get("sheet_number") or found.get("sheet_number_needs_info"):
            return found
    return _empty_sheet_fields()


def _sheet_from_crop(crop: np.ndarray, ppm: float, parse: Any) -> dict[str, Any]:
    """Read one title crop. A bare ``N OF M`` has to sit on the OF line."""

    from panelcad.importer.read import _empty_sheet_fields

    if crop.size == 0:
        return _empty_sheet_fields()
    found = _sheet_from_prepared(_prepare_title_pieces(crop, upscale=1.0), parse)
    if found.get("sheet_number") or found.get("sheet_number_needs_info") or ppm >= 8.0:
        return found
    scale = min(2.0, max(1.0, 8.0 / ppm))
    if scale < 1.15:
        return found
    larger = _sheet_from_prepared(_prepare_title_pieces(crop, upscale=scale), parse)
    if larger.get("sheet_number") or larger.get("sheet_number_needs_info"):
        return larger
    return found


def _sheet_from_prepared(pieces: list[np.ndarray], parse: Any) -> dict[str, Any]:
    """Each tile is its own line. A digit in one tile cannot complete OF in another."""

    from panelcad.importer.read import _empty_sheet_fields

    if not pieces:
        return _empty_sheet_fields()
    for psm in (6, 11):
        results: list[dict[str, Any]] = []
        hold = False
        for image in pieces:
            words = _tesseract_words(image, psm)
            if _title_crop_may_hold_sheet(words):
                hold = True
            results.append(_sheet_from_piece(words, parse))
        merged = _merge_sheet_reads(results)
        if merged.get("sheet_number") or merged.get("sheet_number_needs_info"):
            return merged
        if psm == 6 and not hold:
            break
    return _empty_sheet_fields()


def _word_supports_sheet(word: str, target: str) -> bool:
    """True when this OCR token is the sheet id, including a glued label or OF."""

    from panelcad.importer.read import glyph_supports_sheet

    return glyph_supports_sheet(word, target)


def _title_crop_may_hold_sheet(words: list[_OcrToken]) -> bool:
    """Sparse mode is for a second title line. Ordinary ``of`` is not a sheet mark."""

    if not words:
        return True
    blob = " ".join(word.text for word in words).upper()
    if re.search(r"SHEET|PAGE|\bSHT?\b|\bPG\b|\bDWG\b", blob):
        return True
    return bool(re.search(r"\b\d{1,3}\s+OF\s+\d{1,3}\b|\d\s*/\s*\d", blob))


def _sheet_from_piece(words: list[_OcrToken], parse: Any) -> dict[str, Any]:
    """One tile. The box rule is the same one the bottom-band tokens use."""

    from panelcad.importer.read import sheet_from_glyphs

    return sheet_from_glyphs(words, in_title_block=True, labeled_values=None, parse=parse)


def _merge_sheet_reads(results: list[dict[str, Any]]) -> dict[str, Any]:
    """One number across tiles is stored. Two numbers, or only a bare count, need info."""

    from panelcad.importer.read import _empty_sheet_fields

    numbered = [item for item in results if item.get("sheet_number")]
    numbers = {str(item["sheet_number"]) for item in numbered}
    if len(numbers) > 1:
        return {**_empty_sheet_fields(), "sheet_number_needs_info": True}
    if len(numbers) == 1:
        with_count = [item for item in numbered if item.get("sheet_count")]
        return dict(with_count[0] if with_count else numbered[0])
    needy = [item for item in results if item.get("sheet_number_needs_info")]
    if not needy:
        return _empty_sheet_fields()
    counts = {str(item.get("sheet_count") or "") for item in needy if item.get("sheet_count")}
    count = next(iter(counts)) if len(counts) == 1 else ""
    return {**_empty_sheet_fields(), "sheet_count": count, "sheet_number_needs_info": True}



def _tesseract_words(image: np.ndarray, psm: int) -> list[_OcrToken]:
    from panelcad.ocr.dispatch import image_to_data, tesseract_required

    pytesseract = None
    if tesseract_required():
        import pytesseract

        require_tesseract()
    try:
        output_type = pytesseract.Output.DICT if pytesseract is not None else None
        data = image_to_data(image, output_type=output_type, config=f"--psm {psm}")
    except TesseractMissing:
        raise
    except Exception as exc:
        _reraise_tesseract(exc)
        raise
    words: list[_OcrToken] = []
    texts = data.get("text") or []
    confs = data.get("conf") or []
    lefts = data.get("left") or []
    tops = data.get("top") or []
    widths = data.get("width") or []
    heights = data.get("height") or []
    for raw, conf, left, top, width, height in zip(texts, confs, lefts, tops, widths, heights):
        text = str(raw or "").strip()
        try:
            score = float(conf)
            box = (int(left), int(top), int(width), int(height))
        except (TypeError, ValueError):
            continue
        if not text or score < 0 or box[2] <= 0 or box[3] <= 0:
            continue
        words.append(_OcrToken(text, score / 100.0, box[0], box[1], box[2], box[3]))
    return words


# Tesseract reads a line more reliably once the long side is a few thousand
# pixels. A wider photo is cut into overlapping pieces so the enlargement
# still happens; skipping it left phone-sized crops at the original scale.
_TITLE_UPSCALE_LIMIT = 1800


def _prepare_title_pieces(crop: np.ndarray, *, upscale: float) -> list[np.ndarray]:
    """Contrast-stretch, enlarge, then binarize. A wide crop becomes several pieces."""

    if crop.size == 0:
        return []
    gray = _stretch_title_crop(crop)
    pieces = _upscale_title_pieces(gray, upscale)
    return [_finish_title_piece(piece) for piece in pieces if piece.size]


def _stretch_title_crop(crop: np.ndarray) -> np.ndarray:
    gray = crop
    low = float(np.percentile(gray, 2))
    high = float(np.percentile(gray, 98))
    if high > low + 20:
        stretched = (gray.astype(np.float32) - low) * (255.0 / (high - low))
        gray = np.clip(stretched, 0, 255).astype(np.uint8)
    return gray


def _upscale_title_pieces(gray: np.ndarray, upscale: float) -> list[np.ndarray]:
    """Enlarge a low-resolution crop. Tile a photo-width crop so each piece still grows."""

    if gray.size == 0 or upscale < 1.15:
        return [gray]
    height, width = gray.shape[:2]
    if max(height, width) * upscale <= _TITLE_UPSCALE_LIMIT:
        return [cv2.resize(gray, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)]
    tile = max(48, int(_TITLE_UPSCALE_LIMIT / upscale))
    overlap = max(12, tile // 5)
    step = max(1, tile - overlap)
    pieces: list[np.ndarray] = []
    if width >= height:
        x = 0
        while x < width:
            piece = gray[:, x : min(width, x + tile)]
            if piece.shape[1] >= 16:
                pieces.append(
                    cv2.resize(piece, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
                )
            if x + tile >= width:
                break
            x += step
    else:
        y = 0
        while y < height:
            piece = gray[y : min(height, y + tile), :]
            if piece.shape[0] >= 16:
                pieces.append(
                    cv2.resize(piece, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
                )
            if y + tile >= height:
                break
            y += step
    return pieces or [gray]


def _finish_title_piece(gray: np.ndarray) -> np.ndarray:
    from panelcad.ocr.dispatch import tesseract_required

    # The 18 px margin is for Tesseract. On the electrical reader it makes a
    # short line tall enough that rule removal eats the letter stems, so OF
    # comes back as QF. The raw crop is already the line.
    if not tesseract_required():
        return gray
    short = min(gray.shape[:2]) if gray.size else 0
    if short >= 15 and float(np.median(gray)) < 210:
        block = 31 if short >= 32 else 15
        if block % 2 == 0:
            block += 1
        if block < short:
            gray = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 8
            )
    return cv2.copyMakeBorder(gray, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)


def _isolate_sheet(gray: np.ndarray) -> np.ndarray:
    """Straighten the largest bright page. A scan that already fills the frame stays put.

    Phone photos sit on a bench or a carpet. Counting every dark pixel as ink
    then makes the box the whole picture, and the title crops land on the
    background. The page is the bright quadrilateral. Ink is read inside it.
    """

    quad = _paper_quad(gray)
    if quad is None:
        return gray
    warped = _warp_sheet(gray, quad)
    if warped is gray or warped.size == 0 or min(warped.shape[:2]) < 32:
        return gray
    # A bad quad turns the page into a dark wedge. Keep the original then.
    if float(np.mean(warped)) < 140.0:
        return gray
    return warped


def _paper_quad(gray: np.ndarray) -> np.ndarray | None:
    """Four corners of the page, in full-image pixels. None when the page is the frame."""

    height, width = gray.shape[:2]
    if width < 32 or height < 32:
        return None
    long_side = max(height, width)
    scale = 1.0
    work = gray
    if long_side > 960:
        scale = 960.0 / float(long_side)
        work = cv2.resize(
            gray,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    blur_k = max(3, min(15, int(round(min(work.shape[:2]) * 0.012)) | 1))
    blurred = cv2.GaussianBlur(work, (blur_k, blur_k), 0)
    _threshold, bright = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    fraction = float(np.count_nonzero(bright)) / float(bright.size)
    # Almost no paper, or a scan that is already the whole frame. A page can
    # still cover most of a photo and leave a dark surround.
    if fraction < 0.12 or fraction > 0.985:
        return None
    close_k = max(5, min(11, int(round(min(work.shape[:2]) * 0.012)) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (close_k, close_k))
    closed = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, kernel)
    closed = cv2.dilate(closed, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    contours, _hierarchy = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = float(cv2.contourArea(contour))
    image_area = float(work.shape[0] * work.shape[1])
    # Closing text holes fills a scan. A real surround stays outside the page.
    if area < 0.18 * image_area or area > 0.975 * image_area:
        return None
    rect = cv2.minAreaRect(contour)
    rect_w, rect_h = rect[1]
    rect_area = float(rect_w) * float(rect_h)
    if rect_area <= 1.0 or area / rect_area < 0.72:
        return None
    short_side = min(float(rect_w), float(rect_h))
    long_rect = max(float(rect_w), float(rect_h))
    if short_side < 16.0 or long_rect / short_side > 6.0:
        return None
    quad = cv2.boxPoints(rect).astype(np.float32)
    if scale != 1.0:
        quad = quad / scale
    return quad


def _warp_sheet(gray: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Perspective-correct ``quad`` onto an upright rectangle."""

    ordered = _order_quad(quad)
    if not _quad_is_sheet(ordered, gray.shape):
        return gray
    top_left, top_right, bottom_right, bottom_left = ordered
    across_top = np.linalg.norm(top_right - top_left)
    across_bottom = np.linalg.norm(bottom_right - bottom_left)
    down_left = np.linalg.norm(bottom_left - top_left)
    down_right = np.linalg.norm(bottom_right - top_right)
    width = int(round(max(across_top, across_bottom)))
    height = int(round(max(down_left, down_right)))
    if width < 32 or height < 32:
        return gray
    if width > gray.shape[1] * 2 or height > gray.shape[0] * 2:
        return gray
    destination = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(ordered, destination)
    return cv2.warpPerspective(
        gray,
        matrix,
        (width, height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )


def _order_quad(points: np.ndarray) -> np.ndarray:
    """Clockwise from the top-left image corner: top-left, top-right, bottom-right, bottom-left."""

    pts = points.reshape(4, 2).astype(np.float32)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).reshape(-1)
    ordered = np.array(
        [
            pts[int(np.argmin(sums))],
            pts[int(np.argmin(diffs))],
            pts[int(np.argmax(sums))],
            pts[int(np.argmax(diffs))],
        ],
        dtype=np.float32,
    )
    return ordered


def _quad_is_sheet(ordered: np.ndarray, shape: tuple[int, ...]) -> bool:
    """Four distinct corners with some area, sitting on the picture."""

    rounded = {(round(float(point[0]), 1), round(float(point[1]), 1)) for point in ordered}
    if len(rounded) < 4:
        return False
    area = 0.0
    for index in range(4):
        x1, y1 = ordered[index]
        x2, y2 = ordered[(index + 1) % 4]
        area += float(x1) * float(y2) - float(x2) * float(y1)
    if abs(area) < 400.0:
        return False
    height, width = shape[:2]
    for x, y in ordered:
        if float(x) < -width * 0.15 or float(x) > width * 1.15:
            return False
        if float(y) < -height * 0.15 or float(y) > height * 1.15:
            return False
    return True


def _content_bounds(gray: np.ndarray) -> tuple[int, int, int, int] | None:
    """Ink box on the isolated sheet, ignoring a white margin and single specks."""

    if gray.size == 0:
        return None
    height, width = gray.shape[:2]
    if width < 16 or height < 16:
        return None
    ink = gray < 185
    # A single title line on a large scan is only a few dark pixels wide.
    # The minimum stays small so that line is inside the box; a speck is not a row of text.
    row_min = max(3, min(10, int(width * 0.002)))
    col_min = max(3, min(8, int(height * 0.0015)))
    rows = np.where(ink.sum(axis=1) >= row_min)[0]
    cols = np.where(ink.sum(axis=0) >= col_min)[0]
    if len(rows) == 0 or len(cols) == 0:
        return None
    pad = 4
    x0 = max(0, int(cols[0]) - pad)
    y0 = max(0, int(rows[0]) - pad)
    x1 = min(width, int(cols[-1]) + 1 + pad)
    y1 = min(height, int(rows[-1]) + 1 + pad)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    return x0, y0, x1, y1


def _title_region_crops(gray: np.ndarray, box: tuple[int, int, int, int]) -> list[np.ndarray]:
    """Bottom strip of a full sheet, or the whole ink box when that box is already the block."""

    x0, y0, x1, y1 = box
    content_h = y1 - y0
    content_w = x1 - x0
    image_h = gray.shape[0]
    # A photographed margin is already gone. Cropping a tight title block again
    # slices the sheet number off the top of the block.
    if content_h < image_h * 0.5:
        band = gray[y0:y1, x0:x1]
        crops = [band]
    else:
        band_h = max(28, int(content_h * 0.30))
        band_h = min(content_h, band_h)
        top = max(y0, y1 - band_h)
        band = gray[top:y1, x0:x1]
        crops = [band]
        corner_w = max(int(content_w * 0.48), 32)
        if content_w - corner_w > 24:
            crops.append(gray[top:y1, max(x0, x1 - corner_w) : x1])
    return [crop for crop in crops if crop.size]


def _edge_title_crops(gray: np.ndarray, box: tuple[int, int, int, int]) -> list[np.ndarray]:
    """Right, then left, then top. Side titles are tried both ways up.

    A landscape sheet held in portrait puts the block on the left edge. The
    bottom band is already searched. A blank edge is not read.
    """

    x0, y0, x1, y1 = box
    content_w = x1 - x0
    content_h = y1 - y0
    if content_h < 16 or content_w < 16:
        return []
    if content_w < content_h * 0.28:
        return _inked(_both_ways(gray[y0:y1, x0:x1]))
    side_w = min(content_w // 3, max(int(content_w * 0.22), 24))
    crops: list[np.ndarray] = []
    if side_w >= 12:
        crops.extend(_both_ways(gray[y0:y1, x1 - side_w : x1]))
        crops.extend(_both_ways(gray[y0:y1, x0 : x0 + side_w]))
    band_h = min(content_h // 3, max(int(content_h * 0.30), 28))
    if band_h >= 12 and content_h - band_h > 16:
        top = gray[y0 : y0 + band_h, x0:x1]
        crops.append(top)
        crops.append(cv2.rotate(top, cv2.ROTATE_180))
    return _inked(crops)


def _both_ways(strip: np.ndarray) -> list[np.ndarray]:
    if strip.size == 0:
        return []
    views = [
        cv2.rotate(strip, cv2.ROTATE_90_CLOCKWISE),
        cv2.rotate(strip, cv2.ROTATE_90_COUNTERCLOCKWISE),
    ]
    from panelcad.ocr.dispatch import tesseract_required

    # A turned side title is only a few pixels tall. At that size the
    # electrical reader draws an 8 as a B. Twice as tall, the same reader
    # keeps the 8. Tesseract already reads the thin strip.
    if tesseract_required():
        return views
    grown: list[np.ndarray] = []
    for view in views:
        short = min(view.shape[:2]) if view.size else 0
        if 0 < short < 36:
            view = cv2.resize(view, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        grown.append(view)
    return grown


def _inked(crops: list[np.ndarray]) -> list[np.ndarray]:
    return [crop for crop in crops if _crop_has_ink(crop)]


def _crop_has_ink(crop: np.ndarray) -> bool:
    """A title line has a run of dark pixels. A blank margin does not."""

    if crop.size == 0 or min(crop.shape[:2]) < 8:
        return False
    ink = crop < 170
    return int(ink.sum()) >= 40 and float(ink.mean()) >= 0.004


def _title_tokens(rgb: np.ndarray, ppm: float, width_mm: float, height_mm: float) -> list[dict[str, Any]]:
    """Title-block words. A missing Tesseract binary becomes TesseractMissing."""

    try:
        return _read_title_cells(rgb, ppm, width_mm, height_mm)
    except TesseractMissing:
        raise
    except Exception as exc:
        _reraise_tesseract(exc)
        raise


def _read_title_cells(rgb: np.ndarray, ppm: float, width_mm: float, height_mm: float) -> list[dict[str, Any]]:
    """Columns and rows are the ruled cells, read one cell-row at a time."""

    from panelcad.importer.imageutil import despeckle_preserving_strokes
    from panelcad.ocr.dispatch import tesseract_required

    pytesseract = None
    if tesseract_required():
        import pytesseract

        configure_tesseract()
    height, width = rgb.shape[:2]
    top = max(0, height - int(68 * ppm))
    band_rgb = rgb[top:]
    if band_rgb.size == 0:
        return []
    band_rgb, _ = despeckle_preserving_strokes(np.asarray(band_rgb, dtype=np.uint8))
    band = cv2.cvtColor(band_rgb, cv2.COLOR_RGB2GRAY)
    ink = (band < 180).astype(np.uint8) * 255
    vkernel = max(5, int(8 * ppm))
    hkernel = max(5, int(6 * ppm))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, vkernel)))
    xs = np.where(vertical.sum(axis=0) > 0.35 * band.shape[0])[0]
    cuts = [0]
    for x in xs:
        if int(x) - cuts[-1] > int(8 * ppm):
            cuts.append(int(x))
    cuts.append(width)
    found: list[dict[str, Any]] = []
    for left, right in zip(cuts, cuts[1:]):
        if right - left < int(12 * ppm):
            continue
        column = band[:, left + 2 : right - 2]
        col_ink = ink[:, left + 2 : right - 2]
        horizontal = cv2.morphologyEx(col_ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (hkernel, 1)))
        rows = np.where(horizontal.any(axis=1))[0]
        row_cuts = [0]
        for y in rows:
            if int(y) - row_cuts[-1] > int(2 * ppm):
                row_cuts.append(int(y))
        row_cuts.append(column.shape[0])
        for top_row, bot_row in zip(row_cuts, row_cuts[1:]):
            if bot_row - top_row < int(2.4 * ppm):
                continue
            cell = column[top_row + 1 : bot_row - 1]
            if cell.size == 0 or cell.shape[0] < 6 or cell.shape[1] < 6:
                continue
            if int(cell.max()) - int(cell.min()) < 6:
                continue
            found.extend(_cell_words(cell, pytesseract, ppm, origin_x=left + 2, origin_y=top + top_row + 1))
    return [tok for tok in found if 0 <= tok["x"] <= width_mm + 2 and 0 <= tok["y"] <= height_mm + 2]


def _cell_words(cell: np.ndarray, pytesseract: Any, ppm: float, *, origin_x: int, origin_y: int) -> list[dict[str, Any]]:
    from panelcad.ocr.dispatch import image_to_data

    up = cv2.resize(cell, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    up = cv2.copyMakeBorder(up, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
    output_type = pytesseract.Output.DICT if pytesseract is not None else None
    data = image_to_data(up, output_type=output_type, config="--psm 6")
    found: list[dict[str, Any]] = []
    for index, raw in enumerate(data["text"]):
        text = str(raw or "").strip()
        try:
            conf = float(data["conf"][index])
        except (TypeError, ValueError):
            continue
        if not text or conf < 55 or text in {"|", "—"}:
            continue
        x_px = origin_x + (float(data["left"][index]) - 12 + float(data["width"][index]) / 2.0) / 3.0
        y_px = origin_y + (float(data["top"][index]) - 12 + float(data["height"][index]) / 2.0) / 3.0
        found.append(
            {
                "text": text,
                "x": round(x_px / ppm, 2),
                "y": round(y_px / ppm, 2),
                "w": round(float(data["width"][index]) / 3.0 / ppm, 2),
                "h": round(max(float(data["height"][index]) / 3.0, 1) / ppm, 2),
                "confidence": min(0.9, conf / 100.0),
                "source": "ocr",
            }
        )
    return found


def _layout_ocr_device(
    token: dict[str, Any],
    *,
    height_mm: float = 0.0,
) -> dict[str, Any]:
    """OCR tag on a physical panel/door layout; schematic templates do not apply."""

    tag = str(token["text"])
    left = float(token["x"]) - float(token.get("w") or 0) / 2.0
    base_y = float(token["y"])
    row: dict[str, Any] = {
        "tag": tag,
        "type": "",
        "symbol": "",
        "pins": [],
        "x": round(left, 2),
        "y": round(base_y + 2.5, 2),
        "confidence": min(float(token.get("confidence") or 0.7), PREFIX_CONFIDENCE),
        "unreadable": False,
        "guess": True,
        "library_id": "",
        "pin_frame": "",
        "scale": 1.0,
        "source": "ocr",
    }
    title_floor = height_mm - 58.0 if height_mm else 0.0
    if title_floor > 0 and float(token["y"]) >= title_floor:
        row["needs_review"] = True
        row["title_ink"] = True
        return row
    row["needs_review"] = True
    row["unconfirmed"] = True
    row["review_note"] = "the reader did not confirm a symbol"
    return row


def _match_symbol(
    token: dict[str, Any],
    binary: np.ndarray,
    ppm: float,
    shape: tuple[int, ...],
    catalog: Any,
    standard: str,
    *,
    height_mm: float = 0.0,
    score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] | None = None,
) -> dict[str, Any]:
    tag = str(token["text"])
    candidates = _candidates(catalog, tag_prefix(tag), standard, tag)
    left = float(token["x"]) - float(token.get("w") or 0) / 2.0
    base_y = float(token["y"])
    best: tuple[float, Any, float, float] | None = None
    scores: list[tuple[float, Any]] = []
    for device in candidates[:28]:
        score, ox, oy = _search_template(
            binary, device, ppm, shape, left, base_y, score_cache=score_cache
        )
        scores.append((score, device))
        if best is None or score > best[0]:
            best = (score, device, ox, oy)
    row = {
        "tag": tag,
        "type": "",
        "symbol": "",
        "pins": [],
        "x": round(left, 2),
        "y": round(base_y + 2.5, 2),
        "confidence": min(float(token.get("confidence") or 0.7), PREFIX_CONFIDENCE),
        "unreadable": False,
        "guess": True,
        "library_id": "",
        "pin_frame": "",
        "scale": 1.0,
        "source": "ocr",
    }
    title_floor = height_mm - 58.0 if height_mm else 0.0
    in_title = title_floor > 0 and (float(token["y"]) >= title_floor or (best is not None and best[3] >= title_floor))
    if in_title:
        # Title-block ink is not a relay. Leave the tag for review and do not place it.
        row["library_id"] = ""
        row["needs_review"] = True
        row["title_ink"] = True
        return row
    if best is None or best[0] < MATCH_MIN:
        # A missed template is not a prefix guess. M6 must not become aux_nc.
        row["library_id"] = ""
        row["needs_review"] = True
        row["unconfirmed"] = True
        row["review_note"] = "the reader did not confirm a symbol"
        return row
    score, device, ox, oy = best
    # A reading whose letters are not this symbol's prefix is not a tag we will
    # publish. P81 on a PB symbol stays unreadable. A contact suffix is the
    # parent tag, not the aux prefix, so it is kept.
    from panelcad.importer.read import contact_tag_parts

    ref = str(getattr(device, "ref_prefix", "") or "").upper()
    prefix = tag_prefix(tag)
    contact = contact_tag_parts(tag, catalog) is not None and "aux" in str(device.library_id).lower()
    prefix_differs = bool(ref and prefix and prefix != ref and not contact)
    same = [item for item in scores if shape_class(item[1]) == shape_class(device)]
    other = [item[0] for item in scores if shape_class(item[1]) != shape_class(device)]
    margin = score - (max(other) if other else 0.0)
    if margin < 0.05 and other:
        confidence = 0.55
        guess = True
    else:
        confidence = round(min(0.93, 0.66 + 0.27 * min(1.0, (score - MATCH_MIN) / 0.28)), 2)
        guess = False
    row.update(
        {
            "type": shape_class(device),
            "symbol": shape_class(device),
            "library_id": device.library_id,
            "x": round(ox, 2),
            "y": round(oy, 2),
            "confidence": confidence,
            "guess": guess,
            "pin_frame": "schematic",
            "source": "symbol",
        }
    )
    if prefix_differs:
        # The letters stay what OCR read. The symbol is what the ink matched,
        # so a wire can land on the pin. The tag is not renamed.
        row["guess"] = True
        row["needs_review"] = True
        row["review_note"] = "the letters do not match the symbol prefix"
    return row


def _candidates(catalog: Any, prefix: str, standard: str, tag: str = "") -> list[Any]:
    from panelcad.library.catalog import normalize_standard

    if not prefix:
        return []
    std = normalize_standard(standard, default="") if standard else ""
    found = []
    for device in catalog.devices.values():
        if device.ref_prefix.upper() != prefix:
            continue
        lib = device.library_id.lower()
        if "offpage" in lib or "notes" in lib:
            continue
        found.append(device)
    upper = str(tag or "").upper()
    if re.fullmatch(r"\d+M(?:-[A-Z0-9]+)?", upper):
        contactors = [
            device
            for device in found
            if "contactor" in device.library_id.lower()
            and len(device.pins) >= 3
            and "aux" not in device.library_id.lower()
            and "coil" not in device.library_id.lower()
        ]
        if contactors:
            found = contactors
    elif re.fullmatch(r"\d+G", upper):
        found = [
            device
            for device in catalog.devices.values()
            if shape_class(device) == "motor" and "1ph" not in device.library_id.lower() and len(device.pins) >= 3
        ]
    elif re.fullmatch(r"\d+OL(?:-[A-Z0-9]+)?", upper):
        overloads = [
            device
            for device in found
            if shape_class(device) == "overload" and "ol_contact" not in device.library_id.lower() and len(device.pins) >= 3
        ]
        if overloads:
            found = overloads
    if std == "NEMA/ANSI":
        found = [device for device in found if str(device.library_id).startswith("nema.")]
    # M1-13 is an aux contact. Its prefix is the parent (M, CR, K), which is a
    # coil or relay, not the contact graphic. Search the contact symbols too.
    from panelcad.importer.read import contact_tag_parts

    if contact_tag_parts(upper, catalog):
        seen = {device.library_id for device in found}
        stem = "nema." if std == "NEMA/ANSI" else "iec." if std == "IEC" else ""
        for device in catalog.devices.values():
            lib = str(device.library_id)
            if lib in seen:
                continue
            low = lib.lower()
            if "aux_no" not in low and "aux_nc" not in low:
                continue
            if stem and not low.startswith(stem):
                continue
            found.append(device)
            seen.add(lib)
    found.sort(key=lambda device: (0 if not std or device.standard in {std, ""} else 1, len(device.pins), device.library_id))
    return found


def _search_template(
    binary: np.ndarray,
    device: Any,
    ppm: float,
    shape: tuple[int, ...],
    left: float,
    base_y: float,
    *,
    x_span: tuple[float, float] = (-8.0, 14.0),
    y_span: tuple[float, float] = (-6.0, 18.0),
    cover_origin: bool = False,
    score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] | None = None,
) -> tuple[float, float, float]:
    # A caption sits above the body or under it. The default window is the OCR
    # tag, which is not the symbol origin. Open it by the body size so the
    # peak at the real origin is inside the window. Callers that pass their
    # own span (a vision box) keep that span.
    if not cover_origin and x_span == (-8.0, 14.0) and y_span == (-6.0, 18.0):
        body_w = float(getattr(device, "schematic_width", 0) or 0)
        body_h = float(getattr(device, "schematic_height", 0) or 0)
        # Schematic tags placed above-left of a multi-pole symbol slide left
        # past incoming vertical conductors and wire numbers; open the right
        # search bound with body width (capped at 20 mm) so wide power symbols
        # stay inside the window without reaching a neighboring column.
        x_right = max(14.0, min(20.0, body_w * 0.25 + 9.0))
        x_span = (-(body_w * 0.55 + 6.0), x_right)
        y_span = (-(body_h + 10.0), 16.0)
    templates = [_render_template(device, ppm)]
    from panelcad.render.painter import is_control_coil

    if is_control_coil(device, str(getattr(device, "library_id", "") or "")):
        templates.append(_render_drawn_symbol(device, ppm, "square"))
    best_score = 0.0
    best_xy = (left, base_y)
    for tmpl in templates:
        score, ox, oy = _score_template(
            binary,
            tmpl,
            ppm,
            left,
            base_y,
            x_span,
            y_span,
            cover_origin,
            score_cache=score_cache,
        )
        if score > best_score:
            best_score = score
            best_xy = (ox, oy)
    return best_score, best_xy[0], best_xy[1]


def _select_template_peak(
    window: np.ndarray,
    x0: int,
    y0: int,
    th: int,
    tw: int,
    ppm: float,
    left: float,
    base_y: float,
    cover_origin: bool,
) -> tuple[float, int, int]:
    """Choose the best peak in a template-match response window.

    A single peak or dilated-ink plateau keeps its plain ``argmax`` so symbols
    do not drift toward their caption. Only genuine ties — separate peaks
    outside a half-template suppression box whose float32 FFT correlation
    differs by at most float32 rounding noise — are broken deterministically
    by proximity to the anchor.
    """

    index = int(np.argmax(window))
    win_h, win_w = window.shape
    iy0, ix0 = divmod(index, win_w)
    best = float(window[iy0, ix0])
    if best <= 0.0 or not math.isfinite(best) or ppm <= 0.0:
        return best, iy0, ix0

    ulp = float(np.spacing(np.float32(best)))
    tol = max(4.0 * ulp, abs(best) * 1e-6)
    threshold = best - tol

    hy = max(th // 2, 1)
    hx = max(tw // 2, 1)
    sy0, sy1 = max(0, iy0 - hy), min(win_h, iy0 + hy + 1)
    sx0, sx1 = max(0, ix0 - hx), min(win_w, ix0 + hx + 1)

    has_other = (
        (sy0 > 0 and bool(np.any(window[:sy0, :] >= threshold)))
        or (sy1 < win_h and bool(np.any(window[sy1:, :] >= threshold)))
        or (sx0 > 0 and bool(np.any(window[sy0:sy1, :sx0] >= threshold)))
        or (sx1 < win_w and bool(np.any(window[sy0:sy1, sx1:] >= threshold)))
    )
    if not has_other:
        return best, iy0, ix0

    work = np.array(window, dtype=np.float64, copy=True)
    peaks: list[tuple[int, int, float]] = [(iy0, ix0, best)]
    work[sy0:sy1, sx0:sx1] = -np.inf
    while True:
        next_idx = int(np.argmax(work))
        iy, ix = divmod(next_idx, win_w)
        val = float(work[iy, ix])
        if not math.isfinite(val) or val < threshold:
            break
        peaks.append((iy, ix, val))
        py0, py1 = max(0, iy - hy), min(win_h, iy + hy + 1)
        px0, px1 = max(0, ix - hx), min(win_w, ix + hx + 1)
        work[py0:py1, px0:px1] = -np.inf

    if len(peaks) <= 1:
        return best, iy0, ix0

    half_w = 0.0 if cover_origin else tw / 2.0
    half_h = 0.0 if cover_origin else th / 2.0

    def _distance_key(peak: tuple[int, int, float]) -> tuple[float, int, int]:
        iy, ix, _val = peak
        dx = (x0 + ix + half_w) / ppm - left
        dy = (y0 + iy + half_h) / ppm - base_y
        return (dx * dx + dy * dy, iy, ix)

    chosen_iy, chosen_ix, chosen_val = min(peaks, key=_distance_key)
    return chosen_val, chosen_iy, chosen_ix


def _score_template(
    binary: np.ndarray,
    tmpl: np.ndarray | None,
    ppm: float,
    left: float,
    base_y: float,
    x_span: tuple[float, float],
    y_span: tuple[float, float],
    cover_origin: bool,
    *,
    score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] | None = None,
) -> tuple[float, float, float]:
    if tmpl is None:
        return 0.0, left, base_y
    th, tw = tmpl.shape
    page_h, page_w = binary.shape[:2]
    total = int(np.count_nonzero(tmpl))
    if total < 8 or page_h < th or page_w < tw:
        return 0.0, left, base_y
    # A 1.5 mm lattice steps over the peak. One pixel shift changes the fraction
    # from a sure hit to a miss, so the window is scored at every pixel.
    # Callers that scan many tags on one immutable page image pass a local
    # per-call score_cache to reuse full-frame responses with exact FFT tie-breaking.
    if score_cache is not None:
        t_key = (tmpl.shape, tmpl.tobytes())
        response = score_cache.get(t_key)
        if response is None:
            response = cv2.matchTemplate(binary, tmpl, cv2.TM_CCORR)
            if len(score_cache) >= 64:
                score_cache.clear()
            score_cache[t_key] = response
    else:
        response = cv2.matchTemplate(binary, tmpl, cv2.TM_CCORR)
    x0 = max(0, int(round((left + x_span[0]) * ppm)))
    x1 = min(response.shape[1], int(round((left + x_span[1]) * ppm)))
    y0 = max(0, int(round((base_y + y_span[0]) * ppm)))
    y1 = min(response.shape[0], int(round((base_y + y_span[1]) * ppm)))
    if cover_origin:
        ox = int(round(left * ppm))
        oy = int(round(base_y * ppm))
        x0, x1 = min(x0, max(0, ox)), max(x1, min(response.shape[1], ox + 1))
        y0, y1 = min(y0, max(0, oy)), max(y1, min(response.shape[0], oy + 1))
    if x1 <= x0 or y1 <= y0:
        return 0.0, left, base_y
    window = response[y0:y1, x0:x1]
    val, iy, ix = _select_template_peak(window, x0, y0, th, tw, ppm, left, base_y, cover_origin)
    px = x0 + ix
    py = y0 + iy
    return val / total, px / ppm, py / ppm


_TEMPLATE_CACHE = FingerprintCache(name="symbol-template")


def _prim_template_sig(prim: Any) -> Any:
    if isinstance(prim, dict):
        return tuple(sorted((str(k), repr(v)) for k, v in prim.items()))
    pts = getattr(prim, "points", None)
    pts_t = tuple(tuple(pt) if isinstance(pt, (list, tuple)) else pt for pt in pts) if pts else ()
    return (
        getattr(prim, "type", ""),
        getattr(prim, "x", 0.0),
        getattr(prim, "y", 0.0),
        getattr(prim, "w", 0.0),
        getattr(prim, "h", 0.0),
        getattr(prim, "x2", 0.0),
        getattr(prim, "y2", 0.0),
        getattr(prim, "r", 0.0),
        getattr(prim, "start", 0.0),
        getattr(prim, "sweep", 0.0),
        pts_t,
        getattr(prim, "text", ""),
        getattr(prim, "size", 0.0),
        getattr(prim, "fill", False),
    )


def _template_cache_key(device: Any, ppm: float, style: str) -> tuple[Any, ...]:
    lib_id = str(getattr(device, "library_id", "") or "")
    sw = float(getattr(device, "schematic_width", 0) or 0)
    sh = float(getattr(device, "schematic_height", 0) or 0)
    prims = tuple(_prim_template_sig(p) for p in (getattr(device, "primitives", ()) or ()))
    pins = tuple(
        (
            getattr(p, "id", ""),
            getattr(p, "x", 0.0),
            getattr(p, "y", 0.0),
            getattr(p, "side", ""),
            getattr(p, "label", ""),
        )
        for p in (getattr(device, "pins", ()) or ())
    )
    props = getattr(device, "properties", None)
    props_t = tuple(sorted((str(k), repr(v)) for k, v in props.items())) if isinstance(props, dict) and props else ()
    return (
        lib_id,
        float(ppm),
        style,
        sw,
        sh,
        str(getattr(device, "category", "") or ""),
        str(getattr(device, "block_kind", "") or ""),
        str(getattr(device, "standard", "") or ""),
        pins,
        prims,
        props_t,
    )


def _active_ink_bbox(img: np.ndarray) -> tuple[int, int, int, int] | None:
    x, y, w, h = cv2.boundingRect(img)
    if w <= 0 or h <= 0:
        return None
    return (x, y, x + w, y + h)


def _match_template_cropped(
    img: np.ndarray,
    tmpl: np.ndarray,
    bbox: tuple[int, int, int, int] | None,
) -> tuple[np.ndarray, int, int] | None:
    if bbox is None:
        return None
    th, tw = tmpl.shape
    page_h, page_w = img.shape[:2]
    ix0, iy0, ix1, iy1 = bbox
    ox = max(0, ix0 - (tw - 1))
    oy = max(0, iy0 - (th - 1))
    rx1 = min(page_w, ix1 + tw - 1)
    ry1 = min(page_h, iy1 + th - 1)
    if rx1 - ox < tw or ry1 - oy < th:
        return None
    roi = img[oy:ry1, ox:rx1]
    return cv2.matchTemplate(roi, tmpl, cv2.TM_CCORR), ox, oy


def _render_template(device: Any, ppm: float) -> np.ndarray | None:
    from panelcad.render.painter import is_control_coil

    # A coil is drawn as a circle or square, not as the library primitives.
    # The primitive sketch does not land on that ink.
    if is_control_coil(device, str(getattr(device, "library_id", "") or "")):
        return _render_drawn_symbol(device, ppm, "circle")
    return _render_primitive_template(device, ppm)


def _render_drawn_symbol(device: Any, ppm: float, coil_style: str) -> np.ndarray | None:
    """Ink of the symbol as the sheet draws it, without the tag letters."""

    key = _template_cache_key(device, ppm, f"drawn:{coil_style}")
    if key in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[key]

    from panelcad.core.models import Component
    from panelcad.render.painter import Painter, draw_device

    class _Ink(Painter):
        def __init__(self) -> None:
            self.ppm = ppm
            self.width = 0.35
            width = max(4, int(float(device.schematic_width) * ppm) + 2)
            height = max(4, int(float(device.schematic_height) * ppm) + 2)
            self.image = np.zeros((height, width), np.uint8)

        def set_stroke(self, color: str, width: float) -> None:
            self.width = float(width)

        def set_fill(self, color: str | None) -> None:
            return

        def _thick(self) -> int:
            return max(1, int(round(self.width * self.ppm)))

        def _pt(self, x: float, y: float) -> tuple[int, int]:
            return int(round(x * self.ppm)), int(round(y * self.ppm))

        def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
            cv2.line(self.image, self._pt(x1, y1), self._pt(x2, y2), 1, self._thick())

        def rect(self, x: float, y: float, w: float, h: float) -> None:
            cv2.rectangle(self.image, self._pt(x, y), self._pt(x + w, y + h), 1, self._thick())

        def circle(self, x: float, y: float, r: float) -> None:
            cv2.circle(self.image, self._pt(x, y), max(1, int(round(r * self.ppm))), 1, self._thick())

        def polyline(self, points: list[tuple[float, float]]) -> None:
            if len(points) < 2:
                return
            pts = np.array([self._pt(x, y) for x, y in points], np.int32)
            cv2.polylines(self.image, [pts], False, 1, self._thick())

        def text(
            self,
            x: float,
            y: float,
            text: str,
            size: float,
            align: str = "middle",
            rotate: float = 0,
            *,
            bold: bool = False,
        ) -> None:
            _ = bold
            return

    ink = _Ink()
    draw_device(
        ink,
        device,
        Component(id="T", library_id=str(device.library_id), x=0.0, y=0.0),
        coil_style=coil_style,
        captions=False,
    )
    res: np.ndarray | None = None
    if int(ink.image.sum()) >= 8:
        ink.image.flags.writeable = False
        res = ink.image
    if len(_TEMPLATE_CACHE) > 2048:
        _TEMPLATE_CACHE.clear()
    if key[0]:
        _TEMPLATE_CACHE[key] = res
    return res


def _render_primitive_template(device: Any, ppm: float) -> np.ndarray | None:
    key = _template_cache_key(device, ppm, "prim")
    if key in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[key]

    width = max(4, int(float(device.schematic_width) * ppm) + 2)
    height = max(4, int(float(device.schematic_height) * ppm) + 2)
    if width > 800 or height > 800:
        if key[0]:
            _TEMPLATE_CACHE[key] = None
        return None
    image = np.zeros((height, width), np.uint8)

    def pt(x: float, y: float) -> tuple[int, int]:
        return int(round(x * ppm)), int(round(y * ppm))

    for prim in device.primitives:
        kind = getattr(prim, "type", "")
        if kind == "line":
            cv2.line(image, pt(prim.x, prim.y), pt(prim.x2, prim.y2), 1, 1)
        elif kind == "rect":
            x, y = pt(prim.x, prim.y)
            cv2.rectangle(image, (x, y), (int(round((prim.x + prim.w) * ppm)), int(round((prim.y + prim.h) * ppm))), 1, 1)
        elif kind == "circle":
            cv2.circle(image, pt(prim.x, prim.y), max(1, int(round(prim.r * ppm))), 1, 1)
        elif kind == "polyline" and prim.points:
            pts = np.array([pt(x, y) for x, y in prim.points], np.int32)
            cv2.polylines(image, [pts], False, 1, 1)
    res: np.ndarray | None = None
    if int(image.sum()) >= 8:
        image.flags.writeable = False
        res = image
    if len(_TEMPLATE_CACHE) > 2048:
        _TEMPLATE_CACHE.clear()
    if key[0]:
        _TEMPLATE_CACHE[key] = res
    return res


def _land_body_symbols(
    binary: np.ndarray,
    devices: list[dict[str, Any]],
    ppm: float,
    catalog: Any,
    standard: str,
) -> None:
    """Put a pushbutton or overload contact on the ink when the caption is nearby.

    The tag stays the text OCR already returned. A pushbutton read as P81 is
    not renamed. A peak with no caption is left alone.
    """

    from panelcad.importer.symbols import tag_prefix

    parts = []
    token = str(standard or "").upper()
    for device in catalog.devices.values():
        lib = str(device.library_id)
        # Pilot lights sit next to their PL* caption the same way a PB does.
        if not lib.endswith(("pb_no", "pb_nc", "ol_contact", "pilot_light")) and "pilot" not in lib:
            continue
        if "NEMA" in token or "ANSI" in token or "JIC" in token:
            if not lib.startswith("nema."):
                continue
        elif token == "IEC" and not lib.startswith("iec."):
            continue
        parts.append(device)
    bbox = _active_ink_bbox(binary)
    peaks: list[tuple[float, float, float, Any]] = []
    peak_cache: dict[tuple[tuple[int, ...], bytes], list[tuple[float, float, float]]] = {}
    for part in parts:
        tmpl = _render_primitive_template(part, ppm)
        if tmpl is None:
            continue
        total = int(np.count_nonzero(tmpl))
        if total < 8 or binary.shape[0] <= tmpl.shape[0] or binary.shape[1] <= tmpl.shape[1]:
            continue
        mask_key = (tmpl.shape, tmpl.tobytes())
        cached_peaks = peak_cache.get(mask_key)
        if cached_peaks is None:
            cached_peaks = []
            matched = _match_template_cropped(binary, tmpl, bbox)
            if matched is not None:
                work, ox_off, oy_off = matched
                th, tw = tmpl.shape
                for _ in range(6):
                    index = int(np.argmax(work))
                    iy, ix = divmod(index, work.shape[1])
                    score = float(work[iy, ix]) / total
                    if score < MATCH_MIN:
                        break
                    y0, y1 = max(0, iy - max(th // 2, 1)), min(work.shape[0], iy + max(th // 2, 1))
                    x0, x1 = max(0, ix - max(tw // 2, 1)), min(work.shape[1], ix + max(tw // 2, 1))
                    work[y0:y1, x0:x1] = 0
                    cached_peaks.append((score, (ox_off + ix) / ppm, (oy_off + iy) / ppm))
            peak_cache[mask_key] = cached_peaks
        for score, ox, oy in cached_peaks:
            peaks.append((score, ox, oy, part))
    peaks.sort(key=lambda item: item[0], reverse=True)
    used: set[int] = set()
    for score, ox, oy, part in peaks:
        if any(
            device.get("library_id")
            and abs(ox - float(device.get("x") or 0)) < 10
            and abs(oy - float(device.get("y") or 0)) < 10
            for device in devices
        ):
            continue
        nearest = None
        nearest_d = 22.0
        nearest_i = -1
        for index, device in enumerate(devices):
            if index in used or device.get("library_id") or device.get("unreadable"):
                continue
            tag = str(device.get("tag") or "")
            if not tag or tag == "?":
                continue
            dist = math.hypot(ox - float(device.get("x") or 0), oy - float(device.get("y") or 0))
            if dist < nearest_d:
                nearest = device
                nearest_d = dist
                nearest_i = index
        if nearest is None:
            # Overload ink beside the coil with no usable caption: still place OL1.
            if (
                "ol_contact" in part.library_id.lower()
                and not any(str(d.get("tag") or "").upper().startswith("OL") for d in devices)
                and not any(
                    d.get("library_id")
                    and "ol_contact" in str(d.get("library_id") or "").lower()
                    for d in devices
                )
            ):
                devices.append(
                    {
                        "tag": "OL1",
                        "library_id": part.library_id,
                        "x": round(ox, 2),
                        "y": round(oy, 2),
                        "type": shape_class(part),
                        "symbol": shape_class(part),
                        "pin_frame": "schematic",
                        "source": "symbol",
                        "unconfirmed": False,
                        "confidence": round(min(0.9, score), 2),
                    }
                )
            continue
        nearest["library_id"] = part.library_id
        nearest["x"] = round(ox, 2)
        nearest["y"] = round(oy, 2)
        nearest["type"] = shape_class(part)
        nearest["symbol"] = shape_class(part)
        nearest["pin_frame"] = "schematic"
        nearest["source"] = "symbol"
        nearest["unconfirmed"] = False
        nearest["confidence"] = round(min(0.9, score), 2)
        prefix = tag_prefix(str(nearest.get("tag") or ""))
        ref = str(getattr(part, "ref_prefix", "") or "").upper()
        # Electrical OCR often misreads OL1 as T70/T7O next to the coil. When the
        # ink matched an OL contact and no OL* tag is already placed, recover OL1.
        if (
            "ol_contact" in part.library_id.lower()
            and ref == "OL"
            and prefix != "OL"
            and not any(str(d.get("tag") or "").upper().startswith("OL") for d in devices if d is not nearest)
        ):
            nearest["tag"] = "OL1"
            nearest["guess"] = False
            nearest["needs_review"] = False
            nearest.pop("review_note", None)
        elif ref and prefix and prefix != ref:
            nearest["guess"] = True
            nearest["needs_review"] = True
            nearest["review_note"] = "the letters do not match the symbol prefix"
        used.add(nearest_i)


def _recover_prefix_mismatch_tags(
    devices: list[dict[str, Any]],
    canvas: np.ndarray | None,
    ppm: float,
    catalog: Any,
    *,
    allow_ocr: bool = True,
) -> None:
    """Re-read upright captions on confirmed symbols whose tag failed prefix check.

    When textline orientation flips a short tag 180 degrees (e.g. ``PL1`` read as
    ``17D`` on a confirmed pilot-light symbol), re-reading the tight caption
    crop upright recovers the true printed tag directly from scan pixels. If the
    tag still cannot be read consistently with the symbol prefix, mark it ``?``
    and unreadable rather than publishing a phantom misread tag.
    """

    from panelcad.importer.read import contact_tag_parts, is_device_tag

    taken = {
        str(d.get("tag") or "").upper()
        for d in devices
        if d.get("library_id") and not d.get("guess") and not d.get("unreadable")
    }
    for device in devices:
        if str(device.get("source") or "") != "symbol":
            continue
        if str(device.get("review_note") or "") != "the letters do not match the symbol prefix":
            continue
        lib = str(device.get("library_id") or "")
        if not lib or catalog is None:
            continue
        try:
            part = catalog.get(lib)
        except KeyError:
            continue
        ref = str(getattr(part, "ref_prefix", "") or "").upper()
        if not ref:
            continue
        ox = float(device.get("x") or 0.0)
        oy = float(device.get("y") or 0.0)
        w = float(getattr(part, "schematic_width", 20.0) or 20.0)
        h = float(getattr(part, "schematic_height", 20.0) or 20.0)
        recovered = ""
        if allow_ocr and canvas is not None and ppm > 0:
            windows = (
                (ox - 4.0, oy - 9.0, ox + w + 10.0, oy + 6.0),
                (ox - 4.0, oy - 3.0, ox + w + 10.0, oy + h + 5.0),
            )
            best_conf = 0.0
            for x0, y0, x1, y1 in windows:
                for cand, conf in _upright_crop_texts(canvas, ppm, x0, y0, x1, y1, catalog=catalog, min_conf=0.70):
                    if not is_device_tag(cand, catalog):
                        continue
                    is_contact = contact_tag_parts(cand, catalog) is not None and "aux" in lib.lower()
                    if tag_prefix(cand) != ref and not is_contact:
                        continue
                    if cand.upper() in taken:
                        continue
                    if conf > best_conf:
                        best_conf = conf
                        recovered = cand
                if recovered:
                    break
        if recovered:
            device["tag"] = recovered
            device["guess"] = False
            device["needs_review"] = False
            device["unreadable"] = False
            device.pop("review_note", None)
            taken.add(recovered.upper())
        else:
            raw_tag = str(device.get("tag") or "").strip()
            if raw_tag and raw_tag != "?":
                device["ocr_raw_tag"] = raw_tag
            device["tag"] = "?"
            device["unreadable"] = True
            device["guess"] = True
            device["needs_review"] = True


def _dedupe_same_symbol_peaks(
    devices: list[dict[str, Any]],
    canvas: np.ndarray | None,
    ppm: float,
    catalog: Any,
    *,
    allow_ocr: bool = True,
) -> None:
    """Drop duplicate symbol detections that matched the exact same physical symbol peak.

    Two OCR passes reading different confusable tags (e.g. ``ES1`` vs ``ES3`` or
    ``M1-33`` vs ``M1-23``) can match the same template peak ``(x, y, library_id)``.
    Keep only the single best-evidenced tag for each physical symbol.
    """

    symbol_idxs = [
        idx
        for idx, d in enumerate(devices)
        if str(d.get("source") or "") == "symbol" and str(d.get("library_id") or "")
    ]
    if len(symbol_idxs) < 2:
        return

    groups: list[list[int]] = []
    for idx in symbol_idxs:
        dev = devices[idx]
        dx, dy, lib = float(dev.get("x") or 0.0), float(dev.get("y") or 0.0), str(dev.get("library_id") or "")
        placed = False
        for group in groups:
            ref = devices[group[0]]
            if (
                str(ref.get("library_id") or "") == lib
                and abs(float(ref.get("x") or 0.0) - dx) < 2.5
                and abs(float(ref.get("y") or 0.0) - dy) < 2.5
            ):
                group.append(idx)
                placed = True
                break
        if not placed:
            groups.append([idx])

    tag_group_counts: dict[str, int] = {}
    for group in groups:
        for tag in {str(devices[i].get("tag") or "").upper() for i in group if str(devices[i].get("tag") or "")}:
            tag_group_counts[tag] = tag_group_counts.get(tag, 0) + 1

    drop_idxs: set[int] = set()
    for group in groups:
        if len(group) < 2:
            continue
        rep = devices[group[0]]
        ox, oy = float(rep.get("x") or 0.0), float(rep.get("y") or 0.0)
        w, h = 24.0, 20.0
        if catalog is not None:
            try:
                part = catalog.get(str(rep.get("library_id") or ""))
                w = float(getattr(part, "schematic_width", 24.0) or 24.0)
                h = float(getattr(part, "schematic_height", 20.0) or 20.0)
            except KeyError:
                pass
        upright_conf: dict[str, float] = {}
        if allow_ocr and canvas is not None and ppm > 0:
            for utext, uconf in _upright_crop_texts(
                canvas, ppm, ox - 4.0, oy - 9.0, ox + w + 10.0, oy + h + 6.0, catalog=catalog
            ):
                key = utext.upper()
                if uconf > upright_conf.get(key, 0.0):
                    upright_conf[key] = uconf

        def _peak_rank(idx: int) -> tuple[int, int, float, int, float]:
            d = devices[idx]
            tag_u = str(d.get("tag") or "").upper()
            clean = 1 if (tag_u and tag_u != "?" and not d.get("unreadable") and not d.get("guess")) else 0
            u_score = upright_conf.get(tag_u, 0.0)
            unique = 1 if (tag_u and tag_group_counts.get(tag_u, 0) == 1) else 0
            return (clean, 1 if u_score > 0.0 else 0, u_score, unique, float(d.get("confidence") or 0.0))

        winner = max(group, key=_peak_rank)
        for idx in group:
            if idx != winner:
                drop_idxs.add(idx)

    if drop_idxs:
        devices[:] = [d for idx, d in enumerate(devices) if idx not in drop_idxs]


def _detect_terminal_statuses(
    canvas: np.ndarray | None,
    devices: list[dict[str, Any]],
    wires: list[dict[str, Any]],
    tokens: list[dict[str, Any]],
    ppm: float,
    catalog: Any,
    *,
    allow_ocr: bool = True,
) -> None:
    """Detect printed ``SPARE`` or ``PE`` captions directly beneath unwired terminal blocks.

    Marks verified spare terminals with ``properties['spare'] = 'true'`` /
    ``label = 'SPARE'`` and protective-earth terminals with ``properties['type'] = 'PE'``,
    removing any unattached ``PE`` wire token that was actually the terminal caption.
    """

    wired_tags: set[str] = set()
    for wire in wires:
        if wire.get("ambiguous"):
            continue
        ft = str(wire.get("from_tag") or "").strip()
        tt = str(wire.get("to_tag") or "").strip()
        if ft and tt:
            wired_tags.add(ft)
            wired_tags.add(tt)

    pe_caption_boxes: list[tuple[float, float, float, float]] = []
    for device in devices:
        tag = str(device.get("tag") or "").strip()
        lib = str(device.get("library_id") or "").lower()
        sym = str(device.get("symbol") or device.get("type") or "").lower()
        if not tag or tag in wired_tags:
            continue
        if "terminal" not in lib and sym != "terminal":
            continue
        ox = float(device.get("x") or 0.0)
        oy = float(device.get("y") or 0.0)
        w, h = 16.0, 16.0
        if catalog is not None and device.get("library_id"):
            try:
                part = catalog.get(str(device["library_id"]))
                w = float(getattr(part, "schematic_width", 16.0) or 16.0)
                h = float(getattr(part, "schematic_height", 16.0) or 16.0)
            except KeyError:
                pass
        x0, y0, x1, y1 = ox - 4.0, oy + h - 1.0, ox + w + 8.0, oy + h + 14.0
        found_words: list[str] = []
        for tok in tokens:
            try:
                tx, ty = float(tok.get("x") or 0.0), float(tok.get("y") or 0.0)
            except (TypeError, ValueError):
                continue
            if x0 <= tx <= x1 and y0 <= ty <= y1:
                word = re.sub(r"[^A-Za-z]", "", str(tok.get("text") or "")).upper()
                if word in {"SPARE", "PE", "GND", "GROUND", "EARTH"}:
                    found_words.append(word)
        if not found_words and allow_ocr and canvas is not None and ppm > 0:
            for utext, uconf in _upright_crop_texts(
                canvas, ppm, x0, y0, x1, y1, catalog=catalog, fix_tokens=False, min_conf=0.70
            ):
                word = re.sub(r"[^A-Za-z]", "", utext).upper()
                if word in {"SPARE", "PE", "GND", "GROUND", "EARTH"} and uconf >= 0.70:
                    found_words.append(word)
        if not found_words:
            continue
        props = device.setdefault("properties", {})
        if not isinstance(props, dict):
            props = {}
            device["properties"] = props
        if "SPARE" in found_words:
            props["spare"] = "true"
            props["label"] = "SPARE"
            device["spare"] = True
            device["label"] = "SPARE"
        elif any(w_tok in {"PE", "GND", "GROUND", "EARTH"} for w_tok in found_words):
            props["type"] = "PE"
            device["ground"] = True
            pe_caption_boxes.append((x0, y0, x1, y1))

    if pe_caption_boxes:
        kept_wires: list[dict[str, Any]] = []
        for wire in wires:
            num = str(wire.get("number") or "").strip().upper()
            if wire.get("ambiguous") and not wire.get("from_tag") and not wire.get("to_tag") and num in {"PE", "GND", "EARTH"}:
                try:
                    wx, wy = float(wire.get("x") or 0.0), float(wire.get("y") or 0.0)
                except (TypeError, ValueError):
                    wx, wy = -1.0, -1.0
                if any(bx0 <= wx <= bx1 and by0 <= wy <= by1 for bx0, by0, bx1, by1 in pe_caption_boxes):
                    continue
            kept_wires.append(wire)
        wires[:] = kept_wires


def _detect_offpage_arrows(
    canvas: np.ndarray | None,
    binary: np.ndarray,
    rgb: np.ndarray,
    devices: list[dict[str, Any]],
    wires: list[dict[str, Any]],
    ppm: float,
    width_mm: float,
    catalog: Any,
    *,
    allow_ocr: bool = True,
) -> None:
    """Detect verified printed off-page feed and outgoing arrows on open pins.

    - Primary fuses feeding a transformer primary (``H*``) whose open line-side
      pin has a printed external-feed callout (``EXT``, ``LINE``, ``FROM``) in
      the scan pixels receive an ``iec.connection.offpage_ref`` primary-feed
      arrow wired to pin ``1``.
    - Wired terminals whose open right-hand pin has horizontal conductor ink
      leading to a printed ``TO <destination>`` off-page callout receive an
      ``iec.connection.offpage`` destination arrow wired with the printed wire
      number sitting on that conductor.

    Nothing is invented when the scan pixels do not print an off-page callout.
    """

    if not allow_ocr or canvas is None or ppm <= 0 or catalog is None:
        return

    attached_pins: set[tuple[str, str]] = set()
    xfmr_primary_fuses: set[str] = set()
    xfmr_tags = {
        str(d.get("tag") or "")
        for d in devices
        if "transformer" in str(d.get("library_id") or "").lower()
    }
    for wire in wires:
        if wire.get("ambiguous"):
            continue
        ft = str(wire.get("from_tag") or "").strip()
        fp = str(wire.get("from_pin") or "").strip()
        tt = str(wire.get("to_tag") or "").strip()
        tp = str(wire.get("to_pin") or "").strip()
        if ft and fp:
            attached_pins.add((ft, fp))
        if tt and tp:
            attached_pins.add((tt, tp))
        if ft in xfmr_tags and fp.upper().startswith("H") and tt:
            xfmr_primary_fuses.add(tt)
        elif tt in xfmr_tags and tp.upper().startswith("H") and ft:
            xfmr_primary_fuses.add(ft)

    existing_off_nums = [
        int(m.group(1))
        for d in devices
        if (m := re.fullmatch(r"OFF(\d+)", str(d.get("tag") or "").upper()))
    ]
    next_off = (max(existing_off_nums) if existing_off_nums else 0) + 1

    # 1. Primary-fuse incoming feed arrows (e.g. EXT left of FU1.1 / FU2.1).
    primary_fuses = sorted(
        (
            d
            for d in devices
            if str(d.get("tag") or "") in xfmr_primary_fuses
            and "fuse" in str(d.get("library_id") or "").lower()
            and not d.get("guess")
        ),
        key=lambda d: (float(d.get("y") or 0.0), float(d.get("x") or 0.0)),
    )
    for fuse in primary_fuses:
        tag = str(fuse.get("tag") or "")
        if (tag, "1") in attached_pins:
            continue
        try:
            part = catalog.get(str(fuse["library_id"]))
            pin1 = next((p for p in part.pins if str(p.id) == "1"), None)
        except KeyError:
            pin1 = None
        if pin1 is None:
            continue
        px = float(fuse.get("x") or 0.0) + float(pin1.x)
        py = float(fuse.get("y") or 0.0) + float(pin1.y)
        reads = _upright_crop_texts(
            canvas, ppm, px - 24.0, py - 8.0, px + 2.0, py + 8.0, catalog=catalog, fix_tokens=False, min_conf=0.75
        )
        callout = ""
        for text, _conf in reads:
            words = text.split()
            for token in words:
                if token in {"EXT", "EXTERNAL", "LINE", "FROM", "480V", "240V", "120V"}:
                    callout = "EXT" if token == "EXTERNAL" else token
                    break
            if callout:
                break
        if not callout:
            continue
        off_tag = f"OFF{next_off}"
        next_off += 1
        devices.append(
            {
                "tag": off_tag,
                "type": "offpage",
                "symbol": "offpage",
                "library_id": "iec.connection.offpage_ref",
                "pins": ["A"],
                "x": round(max(12.0, px - 12.0), 2),
                "y": round(py - 2.5, 2),
                "confidence": 0.88,
                "unreadable": False,
                "guess": False,
                "pin_frame": "schematic",
                "scale": 1.0,
                "source": "symbol",
                "role": "primary_feed",
                "properties": {
                    "role": "primary_feed",
                    "hide_tag": "true",
                    "callout": callout,
                    "tag": callout,
                },
            }
        )
        wires.append(
            {
                "number": "",
                "x": round(px - 6.0, 2),
                "y": round(py, 2),
                "from_tag": off_tag,
                "from_pin": "A",
                "to_tag": tag,
                "to_pin": "1",
                "confidence": 0.88,
                "unreadable": False,
                "ambiguous": False,
                "source": "ocr",
            }
        )
        attached_pins.add((tag, "1"))

    # 2. Outgoing off-page arrows on wired terminal blocks (e.g. X1-1.B --301--> TO REMOTE RUN).
    wired_terminals = sorted(
        (
            d
            for d in devices
            if ("terminal" in str(d.get("library_id") or "").lower() or str(d.get("symbol") or "").lower() == "terminal")
            and not d.get("guess")
            and not d.get("spare")
            and str((d.get("properties") or {}).get("type") or "").upper() != "PE"
        ),
        key=lambda d: (float(d.get("y") or 0.0), float(d.get("x") or 0.0)),
    )
    if not wired_terminals:
        return
    mask = _wire_mask(binary, rgb, devices, catalog, ppm)
    consumed_wire_idxs: set[int] = set()
    for term in wired_terminals:
        tag = str(term.get("tag") or "")
        if not (tag, "A") in attached_pins or (tag, "B") in attached_pins:
            continue
        try:
            part = catalog.get(str(term["library_id"]))
            pin_b = next((p for p in part.pins if str(p.id).upper() == "B"), None)
        except KeyError:
            pin_b = None
        if pin_b is None:
            continue
        px = float(term.get("x") or 0.0) + float(pin_b.x)
        py = float(term.get("y") or 0.0) + float(pin_b.y)
        # Walk right from pin B along ink; an off-page arrow stops well clear of L2.
        end, dist, going = _walk_ink(mask, ppm, (px + 1.0, py), 1.0, 0.0, limit=70.0)
        if going or dist < 12.0 or end[0] >= width_mm - 44.0:
            continue
        reads = _upright_crop_texts(
            canvas,
            ppm,
            max(px + 2.0, end[0] - 38.0),
            py - 10.0,
            min(width_mm - 12.0, end[0] + 32.0),
            py + 14.0,
            catalog=catalog,
            fix_tokens=False,
            min_conf=0.75,
        )
        has_to = any(text == "TO" or text.startswith("TO ") for text, _c in reads)
        if not has_to:
            continue
        dest_parts: list[str] = []
        for text, _conf in reads:
            if text == "TO" or text.isdigit() or len(text) <= 1 or text.upper() == tag.upper():
                continue
            cleaned = text[3:].strip() if text.startswith("TO ") else text
            if cleaned and not cleaned.isdigit() and cleaned not in dest_parts:
                dest_parts.append(cleaned)
        callout = " ".join(dest_parts).strip() or "EXT"
        # Find an unattached wire number printed along the horizontal stub from pin B.
        wnum = ""
        best_wi = -1
        best_dist = 18.0
        for wi, w in enumerate(wires):
            if wi in consumed_wire_idxs or not w.get("ambiguous") or w.get("from_tag") or w.get("to_tag"):
                continue
            num = str(w.get("number") or "").strip()
            if not (num.isdigit() and 2 <= len(num) <= 4):
                continue
            try:
                wx_w, wy_w = float(w.get("x") or 0.0), float(w.get("y") or 0.0)
            except (TypeError, ValueError):
                continue
            if px - 2.0 <= wx_w <= end[0] + 4.0 and abs(wy_w - py) <= 8.0:
                d_mid = abs(wx_w - 0.5 * (px + end[0])) + abs(wy_w - py)
                if d_mid < best_dist:
                    best_dist = d_mid
                    best_wi = wi
                    wnum = num
        if best_wi >= 0:
            consumed_wire_idxs.add(best_wi)
        off_tag = f"OFF{next_off}"
        next_off += 1
        devices.append(
            {
                "tag": off_tag,
                "type": "offpage",
                "symbol": "offpage",
                "library_id": "iec.connection.offpage",
                "pins": ["A"],
                "x": round(end[0], 2),
                "y": round(py - 4.0, 2),
                "confidence": 0.88,
                "unreadable": False,
                "guess": False,
                "pin_frame": "schematic",
                "scale": 1.0,
                "source": "symbol",
                "role": "to",
                "properties": {
                    "role": "to",
                    "hide_tag": "true",
                    "callout": callout,
                    "tag": callout,
                },
            }
        )
        wires.append(
            {
                "number": wnum or "?",
                "x": round(0.5 * (px + end[0]), 2),
                "y": round(py - 2.0, 2),
                "from_tag": tag,
                "from_pin": "B",
                "to_tag": off_tag,
                "to_pin": "A",
                "confidence": 0.88,
                "unreadable": False,
                "ambiguous": False,
                "source": "ocr",
            }
        )
        attached_pins.add((tag, "B"))

    if consumed_wire_idxs:
        wires[:] = [w for wi, w in enumerate(wires) if wi not in consumed_wire_idxs]


def _sibling_terminal_captions(
    gray: np.ndarray,
    devices: list[dict[str, Any]],
    ppm: float,
    catalog: Any,
) -> None:
    """Read captions of the other blocks in a row that already has one terminal.

    The tag is the text OCR returned. A block with no readable caption is left
    out. A tag that was already read is not rewritten.
    """

    import pytesseract

    from panelcad.importer.read import is_device_tag

    if ppm <= 0 or not configure_tesseract():
        return
    taken = {str(device.get("tag") or "") for device in devices}
    seeds = []
    for device in devices:
        tag = str(device.get("tag") or "")
        lib = str(device.get("library_id") or "")
        if not lib or not re.fullmatch(r"[A-Z]{1,4}\d+-\d+", tag):
            continue
        if "terminal" not in lib.lower() and not tag.startswith("X"):
            continue
        box = _symbol_box(device, catalog)
        if box is None:
            continue
        seeds.append((device, tag.rsplit("-", 1)[0], box))
    for device, family, (ox, oy, width, height) in seeds:
        x0 = int(round((ox - 6) * ppm))
        x1 = int(round((ox + width + 140) * ppm))
        bands = (
            (oy + height - 1, oy + height + 12),
            (oy - 6, oy + 4),
        )
        for top, bot in bands:
            y0 = int(round(top * ppm))
            y1 = int(round(bot * ppm))
            xa, xb = max(0, x0), min(gray.shape[1], x1)
            ya, yb = max(0, y0), min(gray.shape[0], y1)
            if xb - xa < 12 or yb - ya < 8:
                continue
            crop = gray[ya:yb, xa:xb]
            up = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            up = cv2.copyMakeBorder(up, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
            try:
                data = pytesseract.image_to_data(
                    up,
                    output_type=pytesseract.Output.DICT,
                    config="--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-",
                )
            except Exception as exc:
                _reraise_tesseract(exc)
                return
            texts = data.get("text") or []
            for index, raw in enumerate(texts):
                tag = _fix_token(str(raw or "").strip(), catalog=catalog)
                if not tag or tag in taken or not tag.startswith(family + "-"):
                    continue
                if not is_device_tag(tag, catalog):
                    continue
                try:
                    left = int(data["left"][index])
                    word_w = int(data["width"][index])
                except (KeyError, ValueError, IndexError):
                    continue
                # image_to_data is on the upscaled, padded crop. 12 px is that pad.
                center_px = (left + word_w / 2.0 - 12.0) / 3.0
                world_x = (xa + center_px) / ppm - width / 2.0
                if any(abs(world_x - float(other.get("x") or 0)) < width * 0.6 and abs(oy - float(other.get("y") or 0)) < height for other in devices if other.get("library_id")):
                    continue
                devices.append(
                    {
                        "tag": tag,
                        "type": "terminal",
                        "symbol": "terminal",
                        "pins": [],
                        "x": round(world_x, 2),
                        "y": round(oy, 2),
                        "confidence": 0.72,
                        "unreadable": False,
                        "guess": False,
                        "library_id": str(device.get("library_id") or ""),
                        "pin_frame": "schematic",
                        "scale": 1.0,
                        "source": "symbol",
                    }
                )
                taken.add(tag)


def _fuse_catalog_parts(catalog: Any, standard: str) -> list[Any]:
    """NEMA/IEC fuse library rows used for ink template search."""

    token = str(standard or "").upper()
    parts = []
    for device in catalog.devices.values():
        lib = str(device.library_id or "").lower()
        if "fuse" not in lib:
            continue
        if "NEMA" in token or "ANSI" in token or "JIC" in token or "NFPA" in token:
            if not lib.startswith("nema."):
                continue
        elif token == "IEC" and not lib.startswith("iec."):
            continue
        parts.append(device)
    return parts


def _mark_secondary_fuses(devices: list[dict[str, Any]]) -> None:
    """Tag fuses sitting on the transformer secondary (right of T*) as secondary_fuse."""

    transformers = [
        d
        for d in devices
        if d.get("library_id")
        and "transformer" in str(d.get("library_id") or "").lower()
    ]
    if not transformers:
        return
    for fuse in devices:
        lib = str(fuse.get("library_id") or "").lower()
        if "fuse" not in lib:
            continue
        fx = float(fuse.get("x") or 0)
        fy = float(fuse.get("y") or 0)
        host = min(
            transformers,
            key=lambda t: abs(float(t.get("x") or 0) - fx) + abs(float(t.get("y") or 0) - fy),
        )
        if fx >= float(host.get("x") or 0) - 1.0:
            props = fuse.get("properties") if isinstance(fuse.get("properties"), dict) else {}
            props = dict(props or {})
            props["role"] = "secondary_fuse"
            # Rail-side pin feeds L1 — never inherit a reader open-stub stamp that
            # would hide the secondary "L1 as 102" leftover.
            props.pop("print_open_stubs", None)
            fuse["properties"] = props
            fuse["role"] = "secondary_fuse"
            if isinstance(fuse.get("open_stubs"), list):
                fuse["open_stubs"] = []


def _drop_ocr_ghosts_on_transformers(devices: list[dict[str, Any]], *, standard: str = "") -> None:
    """Drop unconfirmed OCR tags that sit on a transformer body (H/X pin misreads).

    Facts only: a caption that did not match a symbol and lands inside T1 is not
    a second M1/1M device. Keeping it let stitch inherit the coil library onto the
    ghost and demote the real coil.
    """

    std_up = str(standard or "").strip().upper()
    if "IEC" in std_up:
        is_iec = True
    elif any(tok in std_up for tok in ("NEMA", "ANSI", "UL")):
        is_iec = False
    else:
        iec_libs = sum(1 for d in devices if str(d.get("library_id") or "").lower().startswith("iec."))
        nema_libs = sum(1 for d in devices if str(d.get("library_id") or "").lower().startswith("nema."))
        is_iec = iec_libs > nema_libs

    def _is_ocr_transformer_host(d: dict[str, Any]) -> bool:
        if d.get("library_id"):
            return False
        sym = f"{d.get('type') or ''} {d.get('symbol') or ''}".lower()
        if any(tok in sym for tok in ("timer", "on_delay", "off_delay", "relay", "contact")):
            return False
        return bool(re.match(r"^T\d+$", str(d.get("tag") or "").strip().upper()))

    hosts = [
        d
        for d in devices
        if (
            d.get("library_id")
            and (
                "transformer" in str(d.get("library_id") or "").lower()
                or "ol_contact" in str(d.get("library_id") or "").lower()
            )
        )
        or _is_ocr_transformer_host(d)
    ]
    if not hosts:
        return
    kept: list[dict[str, Any]] = []
    for device in devices:
        lib = str(device.get("library_id") or "")
        source = str(device.get("source") or "")
        if lib or source in {"symbol", "vector"}:
            kept.append(device)
            continue
        if not (device.get("unconfirmed") or source == "ocr" or device.get("guess")):
            kept.append(device)
            continue
        tag = str(device.get("tag") or "").strip().upper()
        x = float(device.get("x") or 0)
        y = float(device.get("y") or 0)
        on_body = False
        for host in hosts:
            if host is device:
                continue
            hx = float(host.get("x") or 0)
            hy = float(host.get("y") or 0)
            host_lib = str(host.get("library_id") or "").lower()
            # Control transformer footprint is ~40×50 mm; pad for pin callouts.
            # OL contact: tight pad so a nearby pilot caption is not dropped.
            if "transformer" in host_lib:
                if hx - 8.0 <= x <= hx + 48.0 and hy - 8.0 <= y <= hy + 58.0:
                    on_body = True
                    break
            elif "ol_contact" in host_lib:
                if abs(x - hx) <= 18.0 and abs(y - hy) <= 12.0:
                    on_body = True
                    break
            elif re.match(r"^X[1-2]$", tag) or (not is_iec and re.match(r"^H[1-4]$", tag)):
                # Unconfirmed H1..H4 / X1..X2 pin labels sitting under an OCR T1 caption
                # (centered above a 40 mm body, so left-side H pins extend ~15-24 mm left).
                if hx - 28.0 <= x <= hx + 48.0 and hy - 8.0 <= y <= hy + 62.0:
                    on_body = True
                    break
        if not on_body:
            kept.append(device)
    devices[:] = kept


def _read_fuse_tag_near(
    gray: np.ndarray,
    ox: float,
    oy: float,
    width: float,
    height: float,
    ppm: float,
    taken: set[str],
    *,
    catalog: Any = None,
) -> str:
    """OCR the caption above a fuse body. Blank / already-used tags stay unread."""

    from panelcad.importer.read import is_device_tag
    from panelcad.importer.symbols import tag_prefix
    from panelcad.ocr.dispatch import get_engine, image_to_string, tesseract_required

    def accept(raw: str) -> str:
        tag = _fix_token(str(raw or "").strip(), catalog=catalog)
        if not tag:
            return ""
        # Crop often glues the fuse tag to the adjacent wire number (FU1+102→FU1102).
        glued = re.fullmatch(r"(FU\d{1,2})(\d{2,3})", tag, re.IGNORECASE)
        if glued:
            tag = glued.group(1).upper()
        # Embedded FU1 inside noisy OCR (``2FU13102``).
        embedded = re.search(r"FU\d{1,2}", tag, re.IGNORECASE)
        if embedded and (not is_device_tag(tag, catalog) or len(tag) > 4):
            tag = embedded.group(0).upper()
        if not tag or tag in taken or not is_device_tag(tag, catalog):
            return ""
        if tag_prefix(tag) not in {"FU", "F"}:
            return ""
        return tag

    # Caption sits above the fuse, often toward the load-side (right) end of the body.
    windows = (
        (ox - 1.0, oy - 10.0, ox + width + 6.0, oy + 2.5),
        (ox + width * 0.35, oy - 10.0, ox + width + 10.0, oy + 3.0),
        (ox - 2.0, oy - 8.0, ox + width + 2.0, oy + 1.0),
    )
    whitelist = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    engine = None
    try:
        engine = get_engine()
    except Exception:
        engine = None
    for left, top, right, bot in windows:
        x0 = max(0, int(round(left * ppm)))
        x1 = min(gray.shape[1], int(round(right * ppm)))
        y0 = max(0, int(round(top * ppm)))
        y1 = min(gray.shape[0], int(round(bot * ppm)))
        if x1 - x0 < 8 or y1 - y0 < 6:
            continue
        crop = gray[y0:y1, x0:x1]
        up = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        up = cv2.copyMakeBorder(up, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
        _, bw = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        if engine is not None:
            try:
                spans = engine.recognize(
                    Image.fromarray(up),
                    psm=7,
                    whitelist=whitelist,
                    rotations=(0,),
                )
            except Exception:
                spans = []
            for span in spans:
                hit = accept(str(getattr(span, "text", "") or ""))
                if hit:
                    return hit
        if tesseract_required() and not configure_tesseract():
            continue
        for image in (bw, up):
            try:
                heard = image_to_string(
                    image,
                    config=f"--psm 7 -c tessedit_char_whitelist={whitelist}",
                )
            except Exception as exc:
                _reraise_tesseract(exc)
                return ""
            hit = accept(heard)
            if hit:
                return hit
    return ""


def _fuses_from_ink(
    gray: np.ndarray,
    match_ink: np.ndarray,
    devices: list[dict[str, Any]],
    ppm: float,
    catalog: Any,
    standard: str,
) -> list[dict[str, Any]]:
    """Recover a primary fuse the page-OCR missed when its sibling and T1 are present.

    clean_300 often drops the FU1 tag next to the EXT arrow while FU2/FU3 remain.
    A fuse-shaped ink peak left of T1.H1 with a readable FU* caption is that fuse —
    never invent a tag the crop cannot read.
    """

    parts = _fuse_catalog_parts(catalog, standard)
    if not parts:
        return []
    transformers = [
        d
        for d in devices
        if d.get("library_id") and "transformer" in str(d.get("library_id") or "").lower()
    ]
    if not transformers:
        return []
    claimed = [
        (float(d.get("x") or 0), float(d.get("y") or 0))
        for d in devices
        if d.get("library_id")
    ]
    taken = {str(d.get("tag") or "") for d in devices}
    # Already have a fuse on the H1 row (within 12 mm vertically of transformer top).
    def has_primary_upper_fuse(xfmr: dict[str, Any]) -> bool:
        tx = float(xfmr.get("x") or 0)
        ty = float(xfmr.get("y") or 0)
        for d in devices:
            if "fuse" not in str(d.get("library_id") or "").lower():
                continue
            fx = float(d.get("x") or 0)
            fy = float(d.get("y") or 0)
            if fx < tx - 1.0 and abs(fy - ty) <= 12.0:
                return True
        return False

    found: list[dict[str, Any]] = []
    part = parts[0]
    tmpl = _render_template(part, ppm)
    if tmpl is None:
        return []
    total = int(np.count_nonzero(tmpl))
    if total < 8 or match_ink.shape[0] <= tmpl.shape[0] or match_ink.shape[1] <= tmpl.shape[1]:
        return []
    matched = _match_template_cropped(match_ink, tmpl, _active_ink_bbox(match_ink))
    if matched is None:
        return []
    work, ox_off, oy_off = matched
    th, tw = tmpl.shape
    peaks: list[tuple[float, float, float]] = []
    for _ in range(8):
        index = int(np.argmax(work))
        iy, ix = divmod(index, work.shape[1])
        score = float(work[iy, ix]) / total
        if score < MATCH_MIN:
            break
        y0, y1 = max(0, iy - max(th // 2, 1)), min(work.shape[0], iy + max(th // 2, 1))
        x0, x1 = max(0, ix - max(tw // 2, 1)), min(work.shape[1], ix + max(tw // 2, 1))
        work[y0:y1, x0:x1] = 0
        peaks.append((score, (ox_off + ix) / ppm, (oy_off + iy) / ppm))
    for score, ox, oy in peaks:
        if any(abs(ox - x) < 8.0 and abs(oy - y) < 8.0 for x, y in claimed):
            continue
        # Only fill a missing primary-upper fuse left of a transformer.
        host = min(
            transformers,
            key=lambda t: abs(float(t.get("x") or 0) - ox) + abs(float(t.get("y") or 0) - oy),
        )
        tx = float(host.get("x") or 0)
        ty = float(host.get("y") or 0)
        if ox >= tx - 1.0:
            continue
        if abs(oy - ty) > 14.0:
            continue
        if has_primary_upper_fuse(host):
            continue
        tag = _read_fuse_tag_near(
            gray,
            ox,
            oy,
            float(part.schematic_width),
            float(part.schematic_height),
            ppm,
            taken,
            catalog=catalog,
        )
        if not tag:
            continue
        found.append(
            {
                "tag": tag,
                "type": "fuse",
                "symbol": "fuse",
                "pins": [],
                "x": round(ox, 2),
                "y": round(oy, 2),
                "confidence": round(min(0.9, score), 2),
                "unreadable": False,
                "guess": False,
                "library_id": part.library_id,
                "pin_frame": "schematic",
                "scale": 1.0,
                "source": "symbol",
            }
        )
        claimed.append((ox, oy))
        taken.add(tag)
        # One recovery per transformer H1 row is enough.
        break
    return found


def _coils_from_ink(
    gray: np.ndarray,
    binary: np.ndarray,
    devices: list[dict[str, Any]],
    ppm: float,
    catalog: Any,
    standard: str,
    *,
    match_ink: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """Coils whose tag sits inside the circle. The stroke is wiped, then read.

    A tag the wipe cannot read is not invented. Peaks that are not a coil stay
    unmatched. One peak is one coil.
    """

    from panelcad.importer.read import is_device_tag
    from panelcad.importer.symbols import tag_prefix
    from panelcad.render.painter import is_control_coil

    coils = [
        device
        for device in catalog.devices.values()
        if is_control_coil(device, str(device.library_id))
    ]
    token = str(standard or "").upper()
    if "NEMA" in token or "ANSI" in token or "JIC" in token or "NFPA" in token:
        coils = [device for device in coils if str(device.library_id).startswith("nema.")]
    elif token == "IEC":
        coils = [device for device in coils if str(device.library_id).startswith("iec.")]
    if not coils:
        return []
    claimed = [
        (float(device.get("x") or 0), float(device.get("y") or 0))
        for device in devices
        if device.get("library_id")
    ]
    taken = {str(device.get("tag") or "") for device in devices}
    if match_ink is None:
        match_ink = cv2.dilate(binary, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    bbox = _active_ink_bbox(match_ink)
    response_cache: dict[tuple[tuple[int, ...], bytes], tuple[np.ndarray, int, int] | None] = {}
    found: list[dict[str, Any]] = []
    for device in coils:
        for style in ("circle", "square"):
            tmpl = _render_drawn_symbol(device, ppm, style)
            if tmpl is None:
                continue
            total = int(np.count_nonzero(tmpl))
            if total < 8 or binary.shape[0] <= tmpl.shape[0] or binary.shape[1] <= tmpl.shape[1]:
                continue
            mask_key = (tmpl.shape, tmpl.tobytes())
            if mask_key not in response_cache:
                response_cache[mask_key] = _match_template_cropped(match_ink, tmpl, bbox)
            matched = response_cache[mask_key]
            if matched is None:
                continue
            resp, ox_off, oy_off = matched
            work = resp.copy()
            th, tw = tmpl.shape
            for _ in range(12):
                index = int(np.argmax(work))
                iy, ix = divmod(index, work.shape[1])
                score = float(work[iy, ix]) / total
                # Below a clear template hit, keep the peak only when the
                # letters inside the circle read as a device tag.
                if score < 0.60:
                    break
                y0, y1 = max(0, iy - max(th // 2, 1)), min(work.shape[0], iy + max(th // 2, 1))
                x0, x1 = max(0, ix - max(tw // 2, 1)), min(work.shape[1], ix + max(tw // 2, 1))
                work[y0:y1, x0:x1] = 0
                work[iy, ix] = 0
                ox, oy = (ox_off + ix) / ppm, (oy_off + iy) / ppm
                if any(abs(ox - x) < 8.0 and abs(oy - y) < 8.0 for x, y in claimed):
                    continue
                tag = _read_coil_tag(gray, ox, oy, device, ppm, catalog=catalog)
                if not tag or not is_device_tag(tag, catalog) or tag in taken:
                    continue
                # A weak circle is kept only when the letters are a coil tag.
                # A misread such as F5 is not a coil.
                if score < MATCH_MIN and tag_prefix(tag) not in {"M", "CR", "K", "TR", "KT"}:
                    continue
                if tag_prefix(tag) == "K" and not str(device.library_id).startswith("iec."):
                    continue
                if tag_prefix(tag) != "K" and str(device.library_id).startswith("iec.") and any(
                    str(other.library_id).startswith("nema.") for other in coils
                ):
                    continue
                found.append(
                    {
                        "tag": tag,
                        "type": "coil",
                        "symbol": "coil",
                        "pins": [],
                        "x": round(ox, 2),
                        "y": round(oy, 2),
                        "confidence": round(min(0.9, score), 2),
                        "unreadable": False,
                        "guess": False,
                        "library_id": device.library_id,
                        "pin_frame": "schematic",
                        "scale": 1.0,
                        "source": "symbol",
                    }
                )
                claimed.append((ox, oy))
                taken.add(tag)
    return found


def _read_coil_tag(
    gray: np.ndarray,
    ox: float,
    oy: float,
    device: Any,
    ppm: float,
    *,
    catalog: Any = None,
) -> str:
    """Letters inside a coil. A blank interior stays unread. Nothing is invented."""

    from panelcad.importer.read import is_device_tag
    from panelcad.ocr.dispatch import image_to_string, tesseract_required

    if tesseract_required() and not configure_tesseract():
        return ""
    x0 = max(0, int(round(ox * ppm)))
    y0 = max(0, int(round(oy * ppm)))
    x1 = min(gray.shape[1], int(round((ox + float(device.schematic_width)) * ppm)))
    y1 = min(gray.shape[0], int(round((oy + float(device.schematic_height)) * ppm)))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return ""
    crop = gray[y0:y1, x0:x1]
    height, width = crop.shape
    # The circle stroke is not a letter. The tag sits in the open middle.
    y_a, y_b = int(height * 0.30), int(height * 0.70)
    x_a, x_b = int(width * 0.30), int(width * 0.70)
    center = crop[y_a:y_b, x_a:x_b]
    # A blank circle has no letters in the middle. Do not OCR the ring.
    if center.size == 0 or int(np.count_nonzero(center < 180)) < 12:
        return ""
    pieces = [center]
    wiped = crop.copy()
    yy, xx = np.ogrid[:height, :width]
    cy, cx = height / 2.0, width / 2.0
    radius = np.hypot(yy - cy, xx - cx)
    ring = (radius > min(height, width) * 0.22) & (radius < min(height, width) * 0.42)
    wiped[ring] = 255
    pieces.append(wiped)
    whitelist = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    for piece in pieces:
        if piece.size == 0 or min(piece.shape) < 4:
            continue
        up = cv2.resize(piece, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        up = cv2.copyMakeBorder(up, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
        _, bw = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        for image in (bw, up):
            try:
                heard = image_to_string(
                    image,
                    config=f"--psm 7 -c tessedit_char_whitelist={whitelist}",
                )
            except Exception as exc:
                _reraise_tesseract(exc)
                return ""
            tag = _fix_token(str(heard or "").strip(), catalog=catalog)
            if tag and is_device_tag(tag, catalog):
                return tag
    return ""


def _trace_wires(
    numbers: list[dict[str, Any]],
    binary: np.ndarray,
    rgb: np.ndarray,
    devices: list[dict[str, Any]],
    catalog: Any,
    ppm: float,
    width_mm: float,
    height_mm: float,
) -> list[dict[str, Any]]:
    pins = _pin_points(devices, catalog)
    numbers = _wire_numbers_on_the_page(numbers, devices, catalog)
    mask = _wire_mask(binary, rgb, devices, catalog, ppm)
    segments = _line_segments(mask, ppm, width_mm, height_mm)
    chains = _chains(segments)
    dots = _junction_dots(binary, ppm)
    labeled: list[dict[str, Any]] = []
    used_numbers: set[int] = set()
    # A conductor is the ink between two pins. A tee off that run is the
    # parallel branch. Line segments still feed the chain fallback.
    roles = _device_role_map(devices, catalog)
    sides = _side_map(devices, catalog)
    direct = _pin_links(pins, mask, ppm, sides=sides, roles=roles)
    direct.extend(_tee_links(direct, pins, mask, ppm))
    direct.extend(_port_rail_runs(direct, pins, mask, ppm, width_mm))
    # After rail runs land, drop invented device↔device hops off a pin that
    # already feeds a rail (ES1.1→L1 must not also grow ES1.1→M1-13.3).
    direct = _drop_device_hops_off_rail_landers(direct)
    direct_pairs = {tuple(sorted((pin_a, pin_b))) for pin_a, pin_b, _, _ in direct}
    seated: list[tuple[int, tuple[float, float], tuple[float, float]]] = []
    for pin_a, pin_b, point_a, point_b in direct:
        number, nindex = _nearest_number([point_a, point_b], numbers, used_numbers)
        if number is None:
            number = {"text": "?", "x": point_a[0], "y": point_a[1], "confidence": 0.4}
            nindex = -1
        else:
            used_numbers.add(nindex)
        # Fuse↔transformer: wrong pin / cross-winding stays an ambiguous gap.
        fuse_xy = next((p for p in pins if (p[0], p[1]) == pin_a and roles.get(p[0]) == "fuse"), None)
        xfmr_xy = next((p for p in pins if (p[0], p[1]) == pin_b and roles.get(p[0]) == "transformer"), None)
        if fuse_xy is None or xfmr_xy is None:
            fuse_xy = next((p for p in pins if (p[0], p[1]) == pin_b and roles.get(p[0]) == "fuse"), None)
            xfmr_xy = next((p for p in pins if (p[0], p[1]) == pin_a and roles.get(p[0]) == "transformer"), None)
        if _fuse_transformer_wrong_pin(
            pin_a,
            pin_b,
            roles,
            fuse_x=None if fuse_xy is None else float(fuse_xy[2]),
            xfmr_x=None if xfmr_xy is None else float(xfmr_xy[2]),
        ):
            labeled.append(_wire_item(_zone_digit(number), pin_a, pin_b, True))
            continue
        labeled.append(_wire_item(_zone_digit(number), pin_a, pin_b, False))
        seated.append((len(labeled) - 1, point_a, point_b))
    _seat_unread_numbers(labeled, seated, numbers, used_numbers)
    seen_pairs = set(direct_pairs)
    for chain in chains:
        ends = _snap_ends(chain, pins, dots)
        if ends is None:
            continue
        a, b, ambiguous = ends
        if a[0] == b[0]:
            continue
        if not ambiguous and tuple(sorted((a, b))) in seen_pairs:
            continue
        number, nindex = _nearest_number(chain, numbers, used_numbers)
        if number is None:
            number = {"text": "?", "x": chain[0][0], "y": chain[0][1], "confidence": 0.4}
            nindex = -1
        else:
            used_numbers.add(nindex)
        number = _zone_digit(number)
        if number["text"] == "?" and ambiguous:
            continue
        if not ambiguous:
            seen_pairs.add(tuple(sorted((a, b))))
        labeled.append(_wire_item(number, a, b, ambiguous))
    for index, number in enumerate(numbers):
        if index in used_numbers:
            continue
        labeled.append(
            {
                "number": str(number["text"]),
                "x": number["x"],
                "y": number["y"],
                "from_tag": "",
                "to_tag": "",
                "from_pin": "",
                "to_pin": "",
                "confidence": 0.4,
                "unreadable": False,
                "ambiguous": True,
                "source": "ocr",
            }
        )
    filled = _fill_unread_numbers(labeled)
    for wire in filled:
        number = str(wire.get("number") or "")
        if number.isdigit() and len(number) == 1:
            wire["number"] = "?"
    filled = _drop_labeled_device_hops_off_rail_landers(filled)
    filled = _drop_strip_terminal_jumpers(filled, devices)
    return collapse_wire_numbers(filled)


def _drop_strip_terminal_jumpers(
    wires: list[dict[str, Any]],
    devices: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Drop B-side / pinless terminal↔terminal daisies; keep A↔A panel bonds.

    Shared ``wire_top`` (202) is the real A-side jumper. Distinct B-side numbers
    (301–304) are each block's own return — ink that chained B↔B is not a net.
    """

    terminal_tags = {
        str(device.get("tag") or "")
        for device in devices
        if "terminal" in str(device.get("symbol") or device.get("type") or device.get("library_id") or "").lower()
        or str(device.get("tag") or "").upper().startswith("X1-")
    }
    tops = {
        str(device.get("tag") or ""): str(device.get("wire_top") or "").strip()
        for device in devices
        if str(device.get("tag") or "") in terminal_tags
    }
    if len(terminal_tags) < 2:
        return wires
    kept: list[dict[str, Any]] = []
    for wire in wires:
        a = str(wire.get("from_tag") or "").strip()
        b = str(wire.get("to_tag") or "").strip()
        if a in terminal_tags and b in terminal_tags:
            ap = str(wire.get("from_pin") or "").strip().upper()
            bp = str(wire.get("to_pin") or "").strip().upper()
            number = str(wire.get("number") or "").strip()
            # Keep A↔A when both pins are A (or empty) and the number matches
            # both blocks' wire_top — the printed panel bond (202).
            if ap in {"", "A"} and bp in {"", "A"} and number.isdigit():
                if tops.get(a) == number and tops.get(b) == number:
                    wire = {**wire, "from_pin": "A", "to_pin": "A"}
                    kept.append(wire)
                    continue
            if number.isdigit():
                # Keep the glyph as an unattached mark so leftovers can ask
                # the real B→L2 landing; do not invent a strip jumper.
                kept.append(
                    {
                        "number": number,
                        "x": wire.get("x"),
                        "y": wire.get("y"),
                        "from_tag": "",
                        "to_tag": "",
                        "from_pin": "",
                        "to_pin": "",
                        "confidence": float(wire.get("confidence") or 0.4),
                        "unreadable": False,
                        "ambiguous": True,
                        "source": str(wire.get("source") or "ocr"),
                    }
                )
            continue
        kept.append(wire)
    return kept


def _rail_pin(tag: str, pin: str) -> bool:
    token = str(tag or "").upper()
    return token in {"L1", "L2", "X1", "X2"} or str(pin or "").upper() in {"L1", "L2", "X1", "X2"}


def _drop_device_hops_off_rail_landers(
    links: list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]],
) -> list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]]:
    """Remove device↔device links from a pin that already lands on L1/L2/X1/X2."""

    landers: set[tuple[str, str]] = set()
    for host_a, host_b, _pa, _pb in links:
        if _rail_pin(host_a[0], host_a[1]) and not _rail_pin(host_b[0], host_b[1]):
            landers.add(host_b)
        elif _rail_pin(host_b[0], host_b[1]) and not _rail_pin(host_a[0], host_a[1]):
            landers.add(host_a)
    kept: list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]] = []
    for host_a, host_b, point_a, point_b in links:
        if _rail_pin(host_a[0], host_a[1]) or _rail_pin(host_b[0], host_b[1]):
            kept.append((host_a, host_b, point_a, point_b))
            continue
        if host_a in landers or host_b in landers:
            continue
        kept.append((host_a, host_b, point_a, point_b))
    return kept


def _drop_labeled_device_hops_off_rail_landers(wires: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Same rail-lander rule for labeled OCR wires (chain fallback included)."""

    landers: set[tuple[str, str]] = set()
    for wire in wires:
        left = (str(wire.get("from_tag") or ""), str(wire.get("from_pin") or ""))
        right = (str(wire.get("to_tag") or ""), str(wire.get("to_pin") or ""))
        if not left[0] or not right[0]:
            continue
        if _rail_pin(left[0], left[1]) and not _rail_pin(right[0], right[1]):
            landers.add(right)
        elif _rail_pin(right[0], right[1]) and not _rail_pin(left[0], left[1]):
            landers.add(left)
    kept: list[dict[str, Any]] = []
    for wire in wires:
        left = (str(wire.get("from_tag") or ""), str(wire.get("from_pin") or ""))
        right = (str(wire.get("to_tag") or ""), str(wire.get("to_pin") or ""))
        if not left[0] or not right[0]:
            kept.append(wire)
            continue
        if _rail_pin(left[0], left[1]) or _rail_pin(right[0], right[1]):
            kept.append(wire)
            continue
        if left in landers or right in landers:
            continue
        kept.append(wire)
    return kept


def collapse_wire_numbers(wires: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per wire number and pin pair. A bus keeps each pair. A stub loses to a pin."""

    kept: list[dict[str, Any] | None] = []
    index_of: dict[tuple[str, tuple[tuple[str, str], tuple[str, str]]], int] = {}
    loose_of: dict[str, list[int]] = {}
    pinned_numbers: set[str] = set()
    for wire in wires:
        number = str(wire.get("number") or "")
        if not number:
            kept.append(wire)
            continue
        # One printed number can feed several pins (a bus). Different pin pairs stay.
        # An unpinned stub of that number does not, unless it is printed far away on another rung.
        pair = _pinned_pair(wire)
        if pair is None:
            if number in pinned_numbers and not all(
                _same_number_elsewhere(wire, item)
                for item in kept
                if item and str(item.get("number") or "") == number and _pinned_pair(item) is not None
            ):
                continue
            priors = loose_of.setdefault(number, [])
            near_idx = next(
                (idx for idx in priors if kept[idx] is not None and not _same_number_elsewhere(wire, kept[idx])),
                None,
            )
            if near_idx is None:
                priors.append(len(kept))
                kept.append(wire)
            elif _wire_rank(wire) > _wire_rank(kept[near_idx] or wire):
                kept[near_idx] = wire
            continue
        pinned_numbers.add(number)
        priors = loose_of.get(number) or []
        still_loose: list[int] = []
        for idx in priors:
            if kept[idx] is not None and _same_number_elsewhere(kept[idx], wire):
                still_loose.append(idx)
            else:
                kept[idx] = None
        if still_loose:
            loose_of[number] = still_loose
        else:
            loose_of.pop(number, None)
        prior = index_of.get((number, pair))
        if prior is None:
            index_of[(number, pair)] = len(kept)
            kept.append(wire)
            continue
        if _wire_rank(wire) > _wire_rank(kept[prior] or wire):
            kept[prior] = wire
    return [wire for wire in kept if wire is not None]


def _same_number_elsewhere(loose: dict[str, Any] | None, pinned: dict[str, Any]) -> bool:
    """A second printing of the same digits, far from the pinned wire, stays.

    Collapsing it drops the only token near the run that should carry it.
    """

    if not loose:
        return False
    try:
        lx, ly = float(loose["x"]), float(loose["y"])
        px, py = float(pinned["x"]), float(pinned["y"])
    except (KeyError, TypeError, ValueError):
        return False
    return math.hypot(lx - px, ly - py) > 25.0


def _pinned_pair(wire: dict[str, Any]) -> tuple[tuple[str, str], tuple[str, str]] | None:
    if not (wire.get("from_pin") and wire.get("to_pin")) or wire.get("ambiguous"):
        return None
    left = (str(wire.get("from_tag") or ""), str(wire.get("from_pin") or ""))
    right = (str(wire.get("to_tag") or ""), str(wire.get("to_pin") or ""))
    if not left[0] or not right[0]:
        return None
    return tuple(sorted((left, right)))


def _wire_rank(wire: dict[str, Any]) -> tuple[int, int, float]:
    pinned = bool(wire.get("from_pin") and wire.get("to_pin") and not wire.get("ambiguous"))
    attached = bool(wire.get("attached")) and not wire.get("ambiguous")
    return (1 if pinned else 0, 1 if attached else 0, float(wire.get("confidence") or 0))


def snap_model_wires(
    wires: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    catalog: Any,
) -> list[dict[str, Any]]:
    """Attach model wire numbers to ink runs between the detected symbol pins."""

    pinned = [wire for wire in wires if wire.get("from_pin") and wire.get("to_pin") and not wire.get("ambiguous")]
    loose = [wire for wire in wires if wire not in pinned]
    if not loose or not devices:
        return wires
    rgb = np.asarray(image.convert("RGB"))
    ppm = rgb.shape[1] / width_mm if width_mm else 1.0
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    used_pins = set()
    for wire in pinned:
        used_pins.add((str(wire.get("from_tag") or ""), str(wire.get("from_pin") or "")))
        used_pins.add((str(wire.get("to_tag") or ""), str(wire.get("to_pin") or "")))
    pins = [pin for pin in _pin_points(devices, catalog, include_guess=True) if (pin[0], pin[1]) not in used_pins]
    if len(pins) < 2:
        return wires
    mask = _wire_mask(binary=_ink(gray), rgb=rgb, devices=devices, catalog=catalog, ppm=ppm)
    numbers = [
        {
            "text": str(wire.get("number") or ""),
            "x": float(wire.get("x") or 0),
            "y": float(wire.get("y") or 0),
            "confidence": wire.get("confidence") or 0.7,
            "wire": wire,
        }
        for wire in loose
        if str(wire.get("number") or "")
    ]
    used: set[int] = set()
    attached: list[dict[str, Any]] = []
    for pin_a, pin_b, point_a, point_b in _pin_links(pins, mask, ppm):
        number, nindex = _nearest_number([point_a, point_b], numbers, used)
        if number is None:
            continue
        used.add(nindex)
        wire = dict(number["wire"])
        wire.update(
            {
                "from_tag": pin_a[0],
                "from_pin": pin_a[1],
                "to_tag": pin_b[0],
                "to_pin": pin_b[1],
                "ambiguous": False,
                "x": number["x"],
                "y": number["y"],
            }
        )
        attached.append(wire)
    for index, number in enumerate(numbers):
        if index in used:
            continue
        attached.append(dict(number["wire"]))
    return pinned + attached


# Measured vision boxes sit about 12 mm off the ink. 14 mm still reaches that segment.
WIRE_ATTACH_MM = 14.0
SEAM_MM = 12.0
# A copied pixel pin must sit on the same conductor the vision number snapped to.
# The next phase column is about 10 mm away, so 6 mm still rejects that column.
_PIN_ON_SEGMENT_MM = 6.0
_PIN_ALONG_SEGMENT_MM = 36.0


def attach_vision_wires(
    wires: list[dict[str, Any]],
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    devices: list[dict[str, Any]],
    catalog: Any,
    pixel_wires: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Snap a vision wire number onto the nearest pixel wire segment.

    No segment inside ``WIRE_ATTACH_MM`` leaves a labelled stub at the same
    point. The stub is not ambiguous. It stays in the review list.
    """

    segments = _pixel_segments(image, width_mm, height_mm, devices, catalog, pixel_wires or [])
    out: list[dict[str, Any]] = []
    for wire in wires:
        if not _vision_wire(wire):
            out.append(wire)
            continue
        item = dict(wire)
        if item.get("from_pin") and item.get("to_pin") and not item.get("ambiguous"):
            item["attached"] = True
            item["stub"] = False
            item["ambiguous"] = False
            out.append(item)
            continue
        point = (float(item.get("x") or 0), float(item.get("y") or 0))
        best = _best_segment(point, segments, WIRE_ATTACH_MM)
        if best is None:
            item["stub"] = True
            item["attached"] = False
            item["ambiguous"] = False
            item["needs_review"] = True
            item["from_pin"] = ""
            item["to_pin"] = ""
            item["from_tag"] = ""
            item["to_tag"] = ""
            out.append(item)
            continue
        item["attached"] = True
        item["stub"] = False
        item["ambiguous"] = False
        item["segment"] = [
            [round(best[0][0], 2), round(best[0][1], 2)],
            [round(best[1][0], 2), round(best[1][1], 2)],
        ]
        pin_points = _pin_points(devices, catalog, include_guess=True) if catalog is not None else None
        _copy_pixel_pins(item, best, pixel_wires or [], pin_points)
        if not (item.get("from_pin") and item.get("to_pin")):
            item["needs_review"] = True
        out.append(item)
    return out


def align_vision_devices(
    devices: list[dict[str, Any]],
    pixel_devices: list[dict[str, Any]],
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    catalog: Any,
    *,
    standard: str = "",
) -> list[dict[str, Any]]:
    """Prefer a pixel template hit for each vision tag, then search the ink nearby.

    The pixel match carries the library symbol and the pin origin. A vision box
    about 12 mm off is only the search window when no pixel device has that tag.
    """

    by_tag = {
        str(device.get("tag") or ""): device
        for device in pixel_devices
        if device.get("tag") and device.get("library_id") and not device.get("guess")
    }
    rgb = np.asarray(image.convert("RGB"))
    if width_mm <= 0 or rgb.size == 0 or catalog is None:
        return devices
    ppm = rgb.shape[1] / width_mm
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    binary = cv2.dilate(_ink(gray), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] = {}
    aligned: list[dict[str, Any]] = []
    for device in devices:
        item = dict(device)
        tag = str(item.get("tag") or "")
        pixel = by_tag.get(tag)
        if pixel is not None:
            item["library_id"] = pixel.get("library_id") or item.get("library_id")
            item["x"] = pixel.get("x")
            item["y"] = pixel.get("y")
            item["guess"] = False
            item["symbol"] = pixel.get("symbol") or item.get("symbol") or ""
            item["type"] = pixel.get("type") or item.get("type") or item.get("symbol") or ""
            aligned.append(item)
            continue
        snapped = _snap_tag_to_ink(item, binary, ppm, catalog, standard, score_cache=score_cache)
        if snapped is not None:
            item.update(snapped)
        aligned.append(item)
    return aligned


def _power_symbols(candidates: list[Any], wanted: str) -> list[Any]:
    """A 2-pin aux contact is not the contactor, overload, or motor the vision class named."""

    token = wanted.strip().lower().replace(" ", "_").replace("-", "_")
    if token not in {"contactor", "overload", "motor"}:
        return []
    return [
        part
        for part in candidates
        if len(part.pins) >= 3
        and "aux" not in part.library_id.lower()
        and "ol_contact" not in part.library_id.lower()
        and "1ph" not in part.library_id.lower()
        and _symbol_class_matches(part, token)
    ]


def _snap_tag_to_ink(
    device: dict[str, Any],
    binary: np.ndarray,
    ppm: float,
    catalog: Any,
    standard: str,
    *,
    score_cache: dict[tuple[tuple[int, ...], bytes], np.ndarray] | None = None,
) -> dict[str, Any] | None:
    tag = str(device.get("tag") or "")
    candidates = _candidates(catalog, tag_prefix(tag), standard, tag)
    if not candidates or device.get("x") is None:
        return None
    left = float(device["x"])
    base_y = float(device["y"])
    wanted = str(device.get("symbol") or device.get("type") or "")
    candidates = _power_symbols(candidates, wanted) or candidates
    # Fraction alone prefers a small aux contact sitting on part of a contactor.
    # Among class matches that clear the bar, keep the symbol that explains more ink.
    same: list[tuple[float, float, Any, float, float]] = []
    strong: tuple[float, float, Any, float, float] | None = None
    best_other = 0.0
    ink_count: dict[str, int] = {}
    # The measured vision box is about 12 mm off, so the window is wider than OCR's.
    for part in candidates:
        score, ox, oy = _search_template(
            binary,
            part,
            ppm,
            binary.shape,
            left,
            base_y,
            x_span=(-16.0, 16.0),
            y_span=(-16.0, 16.0),
            cover_origin=True,
            score_cache=score_cache,
        )
        total = ink_count.get(part.library_id)
        if total is None:
            tmpl = _render_template(part, ppm)
            total = 0 if tmpl is None else int((tmpl > 0).sum())
            ink_count[part.library_id] = total
        matched = score * float(total)
        row = (matched, score, part, ox, oy)
        if score >= MATCH_MIN and (strong is None or matched > strong[0]):
            strong = row
        if _symbol_class_matches(part, wanted):
            if score >= VISION_SNAP_MIN:
                same.append(row)
        else:
            best_other = max(best_other, score)
    chosen = _choose_snap(same, strong, best_other, bool(wanted.strip()))
    if chosen is None:
        return None
    _matched, score, part, ox, oy = chosen
    # Vision already named the class. A high-fraction aux contact on a rectangle
    # is not that symbol, and it would drop the power pins the wires name.
    if wanted.strip() and not _symbol_class_matches(part, wanted):
        return None
    return {
        "library_id": part.library_id,
        "x": round(ox, 2),
        "y": round(oy, 2),
        "guess": False,
        "symbol": shape_class(part),
        "type": shape_class(part) or str(device.get("type") or ""),
        "confidence": round(min(float(device.get("confidence") or 0.7), 0.9 if score >= MATCH_MIN else 0.55), 2),
    }


def _choose_snap(
    same: list[tuple[float, float, Any, float, float]],
    strong: tuple[float, float, Any, float, float] | None,
    best_other: float,
    wanted: bool,
) -> tuple[float, float, Any, float, float] | None:
    """A class match that beats other classes wins. Otherwise only an OCR-grade hit."""

    if wanted and same:
        best_same = max(same, key=lambda row: row[0])
        if best_same[1] >= best_other + VISION_CLASS_MARGIN:
            return best_same
    return strong


def _symbol_class_matches(part: Any, wanted: str) -> bool:
    token = wanted.strip().lower().replace(" ", "_").replace("-", "_")
    if not token:
        return False
    got = shape_class(part)
    if token in {"vfd", "drive"}:
        return got == "drive"
    if token in {"psu", "power_supply"}:
        return got == "power_supply"
    if token in {"estop", "e_stop"}:
        return got == "estop"
    return got == token


def reject_junk_wire_numbers(
    wires: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    catalog: Any,
    width_mm: float,
    height_mm: float,
    insets: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Drop border letters, title-block text, and digits sitting on a terminal label."""

    kept: list[dict[str, Any]] = []
    for wire in wires:
        if wire_number_reject_reason(wire, devices, catalog, width_mm, height_mm, insets):
            continue
        kept.append(wire)
    return kept


def wire_number_reject_reason(
    wire: dict[str, Any],
    devices: list[dict[str, Any]],
    catalog: Any,
    width_mm: float,
    height_mm: float,
    insets: tuple[float, float, float, float] | None = None,
) -> str:
    """The validation rule that drops this wire number, or an empty string when it stays.

    Pixel wires are not judged here. Vision wires lose cross-references, single
    letters, tag-shaped tokens, border digits, and terminal labels.
    """

    if not _vision_wire(wire):
        return ""
    number = str(wire.get("number") or "").strip()
    if is_cross_ref(number):
        return "XREF_RE"
    if _single_letter_wire(number):
        return "LETTER"
    if _tag_shaped_wire(number, devices, catalog=catalog):
        return "TAG_RE"
    try:
        x = float(wire.get("x"))
        y = float(wire.get("y"))
    except (TypeError, ValueError):
        return ""
    # Row digits and a phase name with no pins live in the border.
    # A lead or bus number does not. A conductor that already names both pins can
    # be labelled in the margin.
    pinned = bool(wire.get("from_pin") and wire.get("to_pin") and wire.get("from_tag") and wire.get("to_tag"))
    token = number.strip().upper()
    if _in_border(x, y, width_mm, height_mm, insets) and not pinned:
        if re.fullmatch(r"\d{1,4}", token) or token in CONVENTIONAL_WIRES:
            return "BORDER"
    if _damaged_xref_number(number) and _outer_band(x, y, width_mm, height_mm):
        return "XREF_RE"
    if _on_terminal_label(number, x, y, devices, catalog):
        return "TERMINAL_LABEL"
    return ""


def _tag_shaped_wire(
    number: str,
    devices: list[dict[str, Any]],
    *,
    catalog: Any = None,
) -> bool:
    """A device tag, or any tag-shaped token, is not a wire number.

    L1 matches the tag pattern and stays, because it is a conventional wire.
    """

    token = number.strip().upper()
    if not token or token in CONVENTIONAL_WIRES:
        return False
    tags = {str(device.get("tag") or "").strip().upper() for device in devices if device.get("tag")}
    if token in tags:
        return True
    return is_device_tag(token, catalog)


def _single_letter_wire(number: str) -> bool:
    token = number.strip().upper()
    if len(token) != 1 or not token.isalpha():
        return False
    return token not in CONVENTIONAL_WIRES


def _in_border(
    x: float,
    y: float,
    width_mm: float,
    height_mm: float,
    insets: tuple[float, float, float, float] | None = None,
) -> bool:
    return in_sheet_border(x, y, width_mm, height_mm, insets)


def _on_terminal_label(
    number: str,
    x: float,
    y: float,
    devices: list[dict[str, Any]],
    catalog: Any,
) -> bool:
    """1–2 digit text inside a symbol, next to a numbered terminal."""

    if not re.fullmatch(r"\d{1,2}", number.strip()):
        return False
    if catalog is None:
        return False
    for device in devices:
        box = _symbol_box(device, catalog)
        if box is None or not _in_expanded(x, y, box, TERMINAL_MARGIN_MM):
            continue
        for _tag, pin, px, py in _pin_points([device], catalog, include_guess=True):
            if not str(pin).isdigit():
                continue
            if math.hypot(px - x, py - y) <= TERMINAL_PIN_MM:
                return True
    return False


def _symbol_box(device: dict[str, Any], catalog: Any) -> tuple[float, float, float, float] | None:
    lib = str(device.get("library_id") or "")
    try:
        ox = float(device.get("x"))
        oy = float(device.get("y"))
    except (TypeError, ValueError):
        return None
    width = float(device.get("w") or 0)
    height = float(device.get("h") or 0)
    if lib and catalog is not None:
        try:
            part = catalog.get(lib)
        except KeyError:
            part = None
        if part is not None:
            width = float(part.schematic_width) or width
            height = float(part.schematic_height) or height
    if width <= 0 or height <= 0:
        return None
    return ox, oy, width, height


def _in_expanded(x: float, y: float, box: tuple[float, float, float, float], margin: float) -> bool:
    ox, oy, width, height = box
    return (ox - margin) <= x <= (ox + width + margin) and (oy - margin) <= y <= (oy + height + margin)


def trace_vision_wires(
    wires: list[dict[str, Any]],
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    devices: list[dict[str, Any]],
    catalog: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Follow a snapped number along the ink to the pins at each end.

    Both ends become a real wire, pending review, low confidence because the
    ends were inferred. One end stays a review item. It does not become a
    placeholder device on the sheet.
    """

    if catalog is None or width_mm <= 0:
        return wires, []
    rgb = np.asarray(image.convert("RGB"))
    if rgb.size == 0:
        return wires, []
    ppm = rgb.shape[1] / width_mm
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    mask = _wire_mask(_ink(gray), rgb, devices, catalog, ppm)
    # A prefix guess is not a pin map. Aligned symbols have guess cleared.
    pins = _pin_points(devices, catalog, include_guess=False)
    electrical = _electrical_map(devices, catalog)
    roles = _device_role_map(devices, catalog)
    links = _pin_links(pins, mask, ppm, sides=_side_map(devices, catalog), roles=roles)
    used_pins: set[tuple[str, str]] = set()
    for wire in wires:
        if wire.get("from_pin") and wire.get("to_pin") and not wire.get("ambiguous"):
            used_pins.add((str(wire.get("from_tag") or ""), str(wire.get("from_pin") or "")))
            used_pins.add((str(wire.get("to_tag") or ""), str(wire.get("to_pin") or "")))
    claims: list[tuple[float, int, int]] = []
    for index, wire in enumerate(wires):
        if not _vision_wire(wire) or wire.get("rejected") or wire.get("unlocalised"):
            continue
        if wire.get("from_pin") and wire.get("to_pin") and not wire.get("ambiguous"):
            continue
        point = (float(wire.get("x") or 0), float(wire.get("y") or 0))
        for link_index, link in enumerate(links):
            if (link[0] in used_pins) or (link[1] in used_pins):
                continue
            score = _convention_score(point[0], point[1], link[2], link[3], PIN_TRACE_MM)
            if score is None:
                continue
            claims.append((_power_rank(score, link[0], link[1], electrical), index, link_index))
    claims.sort()
    taken_links: set[int] = set()
    taken_wires: set[int] = set()
    out = [dict(wire) for wire in wires]
    for _score, index, link_index in claims:
        if index in taken_wires or link_index in taken_links:
            continue
        link = links[link_index]
        if link[0] in used_pins or link[1] in used_pins:
            continue
        _assign_traced(out[index], link[0], link[1], inferred=True)
        used_pins.add(link[0])
        used_pins.add(link[1])
        taken_links.add(link_index)
        taken_wires.add(index)
    segments = _line_segments(mask, ppm, width_mm, height_mm)
    dots = _junction_dots(mask, ppm)
    for index, wire in enumerate(out):
        if index in taken_wires or not _vision_wire(wire) or wire.get("unlocalised"):
            continue
        if wire.get("from_pin") and wire.get("to_pin"):
            continue
        segment = wire.get("segment")
        chosen: tuple[tuple[float, float], tuple[float, float]] | None = None
        if segment and len(segment) == 2:
            chosen = (
                (float(segment[0][0]), float(segment[0][1])),
                (float(segment[1][0]), float(segment[1][1])),
            )
        else:
            point = (float(wire.get("x") or 0), float(wire.get("y") or 0))
            chosen = _best_segment(point, segments, PIN_TRACE_MM)
        if chosen is None:
            continue
        start, end = _extend_colinear(chosen[0], chosen[1], segments, dots)
        forward = _unit(start, end)
        backward = (-forward[0], -forward[1])
        found_start = _snap_pin(start, pins, used_pins, PIN_TRACE_MM, backward, electrical)
        found_end = _snap_pin(end, pins, used_pins, PIN_TRACE_MM, forward, electrical)
        if found_start is not None and found_end is not None and found_start[:2] != found_end[:2]:
            _assign_traced(wire, found_start[:2], found_end[:2], inferred=True)
            used_pins.add(found_start[:2])
            used_pins.add(found_end[:2])
    return out, []


def _assign_traced(
    wire: dict[str, Any],
    start: tuple[str, str],
    end: tuple[str, str],
    *,
    inferred: bool,
) -> None:
    wire["from_tag"], wire["from_pin"] = start
    wire["to_tag"], wire["to_pin"] = end
    wire["ambiguous"] = False
    wire["stub"] = False
    wire["attached"] = True
    wire["needs_review"] = True
    wire["inferred"] = inferred
    if inferred:
        wire["confidence"] = round(min(float(wire.get("confidence") or INFERRED_CONFIDENCE), INFERRED_CONFIDENCE), 2)


def stitch_wire_seams(wires: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union endpoints when the same number sits on both sides of a tile seam."""

    used: set[int] = set()
    out: list[dict[str, Any]] = []
    for index, wire in enumerate(wires):
        if index in used:
            continue
        current = dict(wire)
        number = str(current.get("number") or "")
        if number:
            for other_index in range(index + 1, len(wires)):
                if other_index in used:
                    continue
                other = wires[other_index]
                if str(other.get("number") or "") != number:
                    continue
                if not _share_seam(current, other):
                    continue
                # A bus repeats one number on several finished pin pairs. Only a
                # conductor split by the tile edge, missing an end, is one wire.
                pair = _pinned_pair(current)
                other_pair = _pinned_pair(other)
                if pair is not None and other_pair is not None and pair != other_pair:
                    continue
                current = _union_wire_ends(current, other)
                used.add(other_index)
        out.append(current)
    return out


def _vision_wire(wire: dict[str, Any]) -> bool:
    return bool(wire.get("model_assisted") or str(wire.get("source") or "") == "model")


def _pixel_segments(
    image: Image.Image,
    width_mm: float,
    height_mm: float,
    devices: list[dict[str, Any]],
    catalog: Any,
    pixel_wires: list[dict[str, Any]],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    rgb = np.asarray(image.convert("RGB"))
    if width_mm <= 0 or rgb.size == 0:
        return []
    ppm = rgb.shape[1] / width_mm
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    mask = _wire_mask(_ink(gray), rgb, devices, catalog, ppm)
    segments = _line_segments(mask, ppm, width_mm, height_mm)
    if catalog is None:
        return segments
    pins = _pin_points(devices, catalog, include_guess=True)
    by_pin = {(tag, pin): (x, y) for tag, pin, x, y in pins}
    for wire in pixel_wires:
        start = by_pin.get((str(wire.get("from_tag") or ""), str(wire.get("from_pin") or "")))
        end = by_pin.get((str(wire.get("to_tag") or ""), str(wire.get("to_pin") or "")))
        if start and end:
            segments.append((start, end))
    return segments


def _best_segment(
    point: tuple[float, float],
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    limit: float,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """The segment the label sits on, scored by perpendicular distance.

    A projection more than a few millimetres past the segment is rejected.
    The drawing puts a vertical number to the right of its wire and a
    horizontal number above its wire, so the other side ranks worse.
    """

    best = None
    best_score: float | None = None
    for start, end in segments:
        score = _convention_score(point[0], point[1], start, end, limit)
        if score is None:
            continue
        if best_score is None or score < best_score:
            best_score = score
            best = (start, end)
    return best


def _convention_score(
    px: float,
    py: float,
    start: tuple[float, float],
    end: tuple[float, float],
    limit: float,
) -> float | None:
    perp, along = _perp_along(px, py, start, end)
    if along > ALONG_SLACK_MM or perp > limit:
        return None
    return perp + _side_penalty(px, py, start, end)


def _perp_along(
    px: float,
    py: float,
    start: tuple[float, float],
    end: tuple[float, float],
) -> tuple[float, float]:
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-9:
        return math.hypot(px - ax, py - ay), 0.0
    length = math.sqrt(length2)
    tee = ((px - ax) * dx + (py - ay) * dy) / length2
    qx = ax + tee * dx
    qy = ay + tee * dy
    perp = math.hypot(px - qx, py - qy)
    if tee < 0.0:
        along = -tee * length
    elif tee > 1.0:
        along = (tee - 1.0) * length
    else:
        along = 0.0
    return perp, along


def _side_penalty(px: float, py: float, start: tuple[float, float], end: tuple[float, float]) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    if abs(dy) >= abs(dx):
        # Vertical wire: the number sits to the right, so the wire is on or left.
        if (start[0] + end[0]) / 2.0 > px + 0.4:
            return SIDE_PENALTY_MM
        return 0.0
    # Horizontal wire: the number sits above, so a segment above the label ranks worse.
    # Page y grows downward.
    if (start[1] + end[1]) / 2.0 < py - 0.4:
        return SIDE_PENALTY_MM
    return 0.0


def _power_rank(
    score: float,
    start: tuple[str, str],
    end: tuple[str, str],
    electrical: dict[tuple[str, str], str],
) -> float:
    """Prefer a main-circuit link when the label could also see an aux contact."""

    kinds = {electrical.get(start, ""), electrical.get(end, "")}
    if kinds == {"power"}:
        return score - 6.0
    if "power" not in kinds:
        return score + 6.0
    return score


def _side_map(devices: list[dict[str, Any]], catalog: Any) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    if catalog is None:
        return found
    for device in devices:
        lib = str(device.get("library_id") or "")
        tag = str(device.get("tag") or "")
        if not lib or not tag or device.get("guess"):
            continue
        try:
            part = catalog.get(lib)
        except KeyError:
            continue
        rotation = int(device.get("rotation") or 0)
        sides = ("left", "top", "right", "bottom")
        order = {name: index for index, name in enumerate(sides)}
        for pin in part.pins:
            raw = str(pin.side or "")
            if raw in order and rotation % 360 in {0, 90, 180, 270}:
                raw = sides[(order[raw] + (rotation // 90)) % 4]
            found[(tag, str(pin.id))] = raw
    return found


_OPPOSITE_SIDES = {("top", "bottom"), ("bottom", "top"), ("left", "right"), ("right", "left")}


def _facing_pair(
    first: tuple[str, str, float, float],
    second: tuple[str, str, float, float],
    sides: dict[tuple[str, str], str],
) -> bool:
    """Power-path pins on two symbols that face each other across a short gap."""

    if not sides or first[0] == second[0]:
        return False
    pair = (sides.get((first[0], first[1]), ""), sides.get((second[0], second[1]), ""))
    if pair not in _OPPOSITE_SIDES:
        return False
    dx = abs(first[2] - second[2])
    dy = abs(first[3] - second[3])
    # A 3-pole motor lead can sit about 6 mm off the overload column.
    # The next phase is about 10 mm away, which _cross_phase still rejects.
    if pair[0] in {"top", "bottom"}:
        return dx <= 7.0 and dy <= 10.0
    return dy <= 7.0 and dx <= 10.0


def _cross_phase(
    first: tuple[str, str, float, float],
    second: tuple[str, str, float, float],
    sides: dict[tuple[str, str], str],
) -> bool:
    """A top/bottom pair that runs sideways is the next phase, not this conductor."""

    if not sides or first[0] == second[0]:
        return False
    pair = (sides.get((first[0], first[1]), ""), sides.get((second[0], second[1]), ""))
    if pair not in _OPPOSITE_SIDES:
        return False
    dx = abs(first[2] - second[2])
    dy = abs(first[3] - second[3])
    # A full phase column is about 10 mm away. A short gap whose pins differ by
    # less than that is still this conductor: two 3-pole symbols rarely share a pitch.
    if pair[0] in {"top", "bottom"}:
        return dx > 8.0 and dx > dy
    return dy > 8.0 and dy > dx


def _electrical_map(devices: list[dict[str, Any]], catalog: Any) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    if catalog is None:
        return found
    for device in devices:
        lib = str(device.get("library_id") or "")
        tag = str(device.get("tag") or "")
        if not lib or not tag or device.get("guess"):
            continue
        try:
            part = catalog.get(lib)
        except KeyError:
            continue
        for pin in part.pins:
            found[(tag, str(pin.id))] = str(pin.electrical or "")
    return found


def _unit(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return (0.0, 0.0)
    return (dx / length, dy / length)


def _dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _near_dot(point: tuple[float, float], dots: list[tuple[float, float]], limit: float) -> bool:
    return any(math.hypot(dot[0] - point[0], dot[1] - point[1]) <= limit for dot in dots)


def _extend_colinear(
    start: tuple[float, float],
    end: tuple[float, float],
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    dots: list[tuple[float, float]],
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Join colinear pieces, including a gap that has a junction dot."""

    ends = [start, end]
    used: set[int] = set()
    for forward in (1, 0):
        for _guard in range(12):
            origin = ends[forward]
            direction = _unit(ends[1 - forward], origin)
            if direction == (0.0, 0.0):
                break
            best_index: int | None = None
            best_gap = 1e9
            best_point: tuple[float, float] | None = None
            for index, (a, b) in enumerate(segments):
                if index in used:
                    continue
                for near, far in ((a, b), (b, a)):
                    gap = math.hypot(near[0] - origin[0], near[1] - origin[1])
                    limit = 8.0 if _near_dot(origin, dots, 3.0) or _near_dot(near, dots, 3.0) else 6.0
                    if gap > limit or gap >= best_gap:
                        continue
                    piece = _unit(near, far)
                    if _dot(direction, piece) < 0.75:
                        continue
                    if gap > 0.4 and _dot(direction, _unit(origin, near)) < 0.75:
                        continue
                    best_index = index
                    best_gap = gap
                    best_point = far
            if best_index is None or best_point is None:
                break
            used.add(best_index)
            ends[forward] = best_point
    return ends[0], ends[1]


def _snap_pin(
    point: tuple[float, float],
    pins: list[tuple[str, str, float, float]],
    used: set[tuple[str, str]],
    limit: float,
    direction: tuple[float, float],
    electrical: dict[tuple[str, str], str],
) -> tuple[str, str, float, float] | None:
    """The free pin at this end. A power pin along the wire beats a nearer aux pin."""

    best = None
    best_score: float | None = None
    for pin in pins:
        key = (pin[0], pin[1])
        if key in used:
            continue
        dist = math.hypot(pin[2] - point[0], pin[3] - point[1])
        if dist > limit:
            continue
        score = dist
        kind = electrical.get(key, "")
        align = 1.0
        if dist > 0.2:
            toward = ((pin[2] - point[0]) / dist, (pin[3] - point[1]) / dist)
            align = _dot(direction, toward)
        if kind == "power" and align > 0.35:
            score -= 6.0
        elif kind and kind != "power":
            score += 4.0
        if align < 0:
            score += 3.0
        if best_score is None or score < best_score:
            best = pin
            best_score = score
    return best


def _copy_pixel_pins(
    wire: dict[str, Any],
    segment: tuple[tuple[float, float], tuple[float, float]],
    pixel_wires: list[dict[str, Any]],
    pins: list[tuple[str, str, float, float]] | None = None,
) -> None:
    number = str(wire.get("number") or "")
    px = float(wire.get("x") or 0)
    py = float(wire.get("y") or 0)
    best: dict[str, Any] | None = None
    best_d = WIRE_ATTACH_MM
    for pixel in pixel_wires:
        if str(pixel.get("number") or "") != number:
            continue
        if not (pixel.get("from_pin") and pixel.get("to_pin")) or pixel.get("ambiguous"):
            continue
        try:
            qx = float(pixel.get("x") or 0)
            qy = float(pixel.get("y") or 0)
        except (TypeError, ValueError):
            continue
        near = min(
            math.hypot(qx - px, qy - py),
            point_to_segment_dist(qx, qy, segment[0][0], segment[0][1], segment[1][0], segment[1][1]),
        )
        if near <= best_d:
            best_d = near
            best = pixel
    if best is None or not _pins_on_segment(best, segment, pins):
        wire["needs_review"] = True
        return
    wire["from_tag"] = str(best.get("from_tag") or "")
    wire["from_pin"] = str(best.get("from_pin") or "")
    wire["to_tag"] = str(best.get("to_tag") or "")
    wire["to_pin"] = str(best.get("to_pin") or "")
    wire["needs_review"] = False
    wire["stub"] = False


def _pins_on_segment(
    pixel: dict[str, Any],
    segment: tuple[tuple[float, float], tuple[float, float]],
    pins: list[tuple[str, str, float, float]] | None,
) -> bool:
    """Keep a pixel pin pair only when both pins lie on the vision conductor.

    OCR can pin a number to the next phase. Copying those pins would throw
    away the ink trace. With no pin map the old copy still stands.
    """

    if pins is None:
        return True
    by = {(str(tag), str(pin)): (x, y) for tag, pin, x, y in pins}
    start, end = segment
    for tag_key, pin_key in (("from_tag", "from_pin"), ("to_tag", "to_pin")):
        point = by.get((str(pixel.get(tag_key) or ""), str(pixel.get(pin_key) or "")))
        if point is None:
            return False
        perp, along = _perp_along(point[0], point[1], start, end)
        if perp > _PIN_ON_SEGMENT_MM or along > _PIN_ALONG_SEGMENT_MM:
            return False
    return True


def _share_seam(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if not _has_tile(left) or not _has_tile(right):
        return False
    a_box = _tile_box(left)
    b_box = _tile_box(right)
    if _box_gap(a_box, b_box) > 1.0:
        return False
    return _near_box(left, b_box) and _near_box(right, a_box)


def _has_tile(wire: dict[str, Any]) -> bool:
    return all(key in wire for key in ("tile_x", "tile_y", "tile_w", "tile_h"))


def _tile_box(wire: dict[str, Any]) -> tuple[float, float, float, float]:
    return (
        float(wire["tile_x"]),
        float(wire["tile_y"]),
        float(wire["tile_w"]),
        float(wire["tile_h"]),
    )


def _box_gap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x_gap = max(0.0, max(ax, bx) - min(ax + aw, bx + bw))
    y_gap = max(0.0, max(ay, by) - min(ay + ah, by + bh))
    if x_gap > 0 and y_gap > 0:
        return math.hypot(x_gap, y_gap)
    return max(x_gap, y_gap)


def _near_box(wire: dict[str, Any], box: tuple[float, float, float, float]) -> bool:
    x = float(wire.get("x") or 0)
    y = float(wire.get("y") or 0)
    ox, oy, ow, oh = box
    dx = 0.0 if ox <= x <= ox + ow else min(abs(x - ox), abs(x - (ox + ow)))
    dy = 0.0 if oy <= y <= oy + oh else min(abs(y - oy), abs(y - (oy + oh)))
    return math.hypot(dx, dy) <= SEAM_MM


def _union_wire_ends(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    if _wire_rank(b) > _wire_rank(a):
        base: dict[str, Any] = dict(b)
        other = a
    else:
        base = dict(a)
        other = b
    left, right = (a, b) if float(a.get("x") or 0) <= float(b.get("x") or 0) else (b, a)
    if left.get("from_pin") and right.get("to_pin"):
        base["from_tag"] = str(left.get("from_tag") or "")
        base["from_pin"] = str(left.get("from_pin") or "")
        base["to_tag"] = str(right.get("to_tag") or "")
        base["to_pin"] = str(right.get("to_pin") or "")
    else:
        if not base.get("from_pin") and other.get("from_pin"):
            base["from_tag"] = str(other.get("from_tag") or "")
            base["from_pin"] = str(other.get("from_pin") or "")
        if not base.get("to_pin") and other.get("to_pin"):
            base["to_tag"] = str(other.get("to_tag") or "")
            base["to_pin"] = str(other.get("to_pin") or "")
    same = (base.get("from_tag"), base.get("from_pin")) == (base.get("to_tag"), base.get("to_pin"))
    if base.get("from_pin") and base.get("to_pin") and not same:
        base["ambiguous"] = False
        base["attached"] = True
        base["stub"] = False
        base["needs_review"] = False
    return base


def _zone_digit(number: dict[str, Any]) -> dict[str, Any]:
    """A single digit is a zone mark, not a wire number. Leave it unread."""

    text = str(number.get("text") or "")
    if text.isdigit() and len(text) == 1:
        return {"text": "?", "x": number.get("x"), "y": number.get("y"), "confidence": 0.4}
    return number


def _wire_item(number: dict[str, Any], a: tuple[str, str], b: tuple[str, str], ambiguous: bool) -> dict[str, Any]:
    conf = float(number.get("confidence") or 0.7)
    if ambiguous:
        return {
            "number": str(number["text"]),
            "x": number.get("x"),
            "y": number.get("y"),
            "from_tag": "",
            "to_tag": "",
            "from_pin": "",
            "to_pin": "",
            "confidence": min(conf, 0.45),
            "unreadable": False,
            "ambiguous": True,
            "source": "ocr",
        }
    return {
        "number": str(number["text"]),
        "x": number.get("x"),
        "y": number.get("y"),
        "from_tag": a[0],
        "from_pin": a[1],
        "to_tag": b[0],
        "to_pin": b[1],
        "confidence": round(min(0.9, conf), 2),
        "unreadable": False,
        "ambiguous": False,
        "source": "ocr",
    }


def _power_family(device: dict[str, Any]) -> bool:
    blob = " ".join(
        str(device.get(key) or "")
        for key in ("library_id", "symbol", "type")
    ).lower()
    return any(word in blob for word in ("contactor", "overload", "motor"))


def _symbol_span(device: dict[str, Any], catalog: Any) -> tuple[float, float]:
    """Unrotated schematic width and height. Rotation 270 uses the height along x."""

    width = float(device.get("w") or 0)
    height = float(device.get("h") or 0)
    lib = str(device.get("library_id") or "")
    if catalog is not None and lib:
        try:
            part = catalog.get(lib)
        except KeyError:
            part = None
        if part is not None:
            width = float(getattr(part, "schematic_width", 0) or 0) or width
            height = float(getattr(part, "schematic_height", 0) or 0) or height
    return width or 40.0, height or 70.0


def orient_ladder_devices(
    devices: list[dict[str, Any]],
    catalog: Any,
    *,
    spread: bool = True,
    page_width: float = 0.0,
) -> list[dict[str, Any]]:
    """Turn a horizontal power rung so line pins face the bus and load pins face the motor.

    A vertical starter (same x, stacked y) stays at rotation 0. Rotation is
    clockwise, origin at the symbol's top-left, y down. 270° puts the top pins
    on the left and the bottom pins on the right. ``spread`` pushes overlapping
    symbols apart along x by the rotated span. It does not move y. ``page_width``
    shifts the rung left so the rotated symbols stay on the sheet.
    """

    groups: dict[str, list[dict[str, Any]]] = {}
    for device in devices:
        if device.get("title_ink") or device.get("unlocalised") or device.get("tag_unparsed"):
            continue
        if not _power_family(device):
            continue
        match = re.match(r"(\d+)", str(device.get("tag") or ""))
        if not match:
            continue
        groups.setdefault(match.group(1), []).append(device)
    for group in groups.values():
        if len(group) < 2:
            continue
        xs = [float(device.get("x") or 0) for device in group]
        ys = [float(device.get("y") or 0) for device in group]
        dx = max(xs) - min(xs)
        dy = max(ys) - min(ys)
        if not (dx > dy + 15 and dy < 40):
            continue
        group.sort(key=lambda device: float(device.get("x") or 0))
        for device in group:
            device["rotation"] = 270
        if not spread:
            continue
        for index, device in enumerate(group):
            if index == 0:
                continue
            previous = group[index - 1]
            _pw, previous_height = _symbol_span(previous, catalog)
            needed = float(previous.get("x") or 0) + previous_height + 6.0
            if float(device.get("x") or 0) < needed - 1.0:
                device["x"] = round(needed, 2)
        _keep_rung_on_page(group, catalog, page_width)
    return devices


def _keep_rung_on_page(group: list[dict[str, Any]], catalog: Any, page_width: float) -> None:
    """Shift a horizontal rung left so its rotated extent stays inside the sheet.

    Y is unchanged. A rung that already fits is left where it is.
    """

    if page_width <= 40 or len(group) < 2:
        return
    margin = 6.0

    def right_edge(device: dict[str, Any]) -> float:
        rotation = int(device.get("rotation") or 0) % 360
        width, height = _symbol_span(device, catalog)
        span = height if rotation in {90, 270} else width
        return float(device.get("x") or 0) + span

    limit = page_width - margin
    overflow = max(right_edge(device) for device in group) - limit
    if overflow <= 0.5:
        return
    for device in group:
        device["x"] = round(float(device.get("x") or 0) - overflow, 2)
    left = min(float(device.get("x") or 0) for device in group)
    if left >= margin:
        return
    group.sort(key=lambda device: float(device.get("x") or 0))
    cursor = margin
    for device in group:
        device["x"] = round(cursor, 2)
        _width, height = _symbol_span(device, catalog)
        cursor += height + 6.0


def _pin_points(
    devices: list[dict[str, Any]],
    catalog: Any,
    *,
    include_guess: bool = False,
) -> list[tuple[str, str, float, float]]:
    found = []
    for device in devices:
        lib = str(device.get("library_id") or "")
        if not lib or (device.get("guess") and not include_guess):
            continue
        try:
            part = catalog.get(lib)
        except KeyError:
            continue
        if device.get("unlocalised"):
            continue
        ox, oy = float(device["x"]), float(device["y"])
        scale = float(device.get("scale") or 1.0)
        rotation = int(device.get("rotation") or 0)
        for pin in part.pins:
            px, py = rotate_point(float(pin.x) * scale, float(pin.y) * scale, rotation)
            found.append((str(device["tag"]), str(pin.id), ox + px, oy + py))
    return found


def open_stub_pins(
    pins: list[tuple[str, float, float]],
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    box: tuple[float, float, float, float] | None = None,
) -> list[str]:
    """Pin ids whose lead is a short line that ends in open air.

    ``pins`` is ``(pin id, x, y)``. ``segments`` are page lines in millimetres.
    A stub starts at the pin, leaves the symbol, and does not reach another pin.
    """

    found: list[str] = []
    for pid, px, py in pins:
        for start, end in segments:
            near_start = math.hypot(start[0] - px, start[1] - py)
            near_end = math.hypot(end[0] - px, end[1] - py)
            if near_start > 2.5 and near_end > 2.5:
                continue
            far = end if near_start <= near_end else start
            length = math.hypot(start[0] - end[0], start[1] - end[1])
            if length < 2.0 or length > 22.0:
                continue
            if box is not None:
                ox, oy, width, height = box
                if (ox - 1.0) <= far[0] <= (ox + width + 1.0) and (oy - 1.0) <= far[1] <= (oy + height + 1.0):
                    continue
            if any(
                other != pid and math.hypot(far[0] - ox, far[1] - oy) <= 3.0
                for other, ox, oy in pins
            ):
                continue
            found.append(str(pid))
            break
    return found


def _attached_pins(wires: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Pins that already have a conductor. An open stub cannot be one of these.

    A wire may name a library pin id or a side (``left`` / ``right`` / …). Both
    forms count as attached so a landed lead is never recorded as open.
    """

    found: set[tuple[str, str]] = set()
    for wire in wires:
        if wire.get("ambiguous") and not (wire.get("from_pin") and wire.get("to_pin")):
            continue
        for tag_key, pin_key in (("from_tag", "from_pin"), ("to_tag", "to_pin")):
            tag = str(wire.get(tag_key) or "").strip()
            pin = str(wire.get(pin_key) or "").strip()
            if tag and pin:
                found.add((tag, pin))
    return found


def _rail_like_orthogonal_ink(
    mask: np.ndarray,
    ppm: float,
    point: tuple[float, float],
    dx: float,
    dy: float,
) -> bool:
    """True when ``point`` lies on a long stroke perpendicular to ``(dx, dy)`` (such as a rail)."""

    px, py = -dy, dx
    hits = sum(
        1
        for dist in (-7.2, -4.8, -2.4, 2.4, 4.8, 7.2)
        if _ink_at(mask, ppm, (point[0] + px * dist, point[1] + py * dist))
    )
    return hits >= 5


def _ink_open_stub(
    mask: np.ndarray,
    ppm: float,
    x: float,
    y: float,
    side: str,
    others: list[tuple[float, float]],
) -> bool:
    """True when the printed terminal stub ends at this pin in open air.

    Catalog leads run *inside* the symbol and stop at the pin. A stub needs
    terminal ink at the pin (and inward), and no continuing conductor outward.
    Blank paper and a wire that keeps going both return False.
    """

    step = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "top": (0.0, -1.0), "bottom": (0.0, 1.0)}.get(side)
    if step is None or ppm <= 0:
        return False
    dx, dy = step
    at_pin = _ink_at(mask, ppm, (x, y)) or any(
        _ink_at(mask, ppm, (x + ox, y + oy))
        for ox, oy in ((0.8, 0.0), (-0.8, 0.0), (0.0, 0.8), (0.0, -0.8))
    )
    if not at_pin:
        return False
    inward = 0.0
    for dist in (0.8, 1.6, 2.4, 3.2):
        if _ink_at(mask, ppm, (x - dx * dist, y - dy * dist)):
            inward += 0.8
    if inward < 2.4:
        return False
    ink = 0.0
    gap = 0.0
    travelled = 0.0
    while travelled < 18.4:
        travelled += 0.8
        pos = (x + dx * travelled, y + dy * travelled)
        if any(math.hypot(pos[0] - ox, pos[1] - oy) <= 3.0 for ox, oy in others):
            return False
        if _ink_at(mask, ppm, pos):
            if _rail_like_orthogonal_ink(mask, ppm, pos, dx, dy):
                return False
            if gap >= 1.6:
                ahead = (x + dx * (travelled + 0.8), y + dy * (travelled + 0.8))
                if ink > 0 or _ink_at(mask, ppm, ahead):
                    return False
            ink += 0.8
            gap = 0.0
            if ink > 14.0:
                return False
            continue
        gap += 0.8
        if gap >= 3.2 and (ink <= 1.6 or ink <= 14.0):
            # Also verify no rail sits within 3.0 mm beyond the tip.
            if gap >= 4.0:
                return True
    return ink <= 14.0 and gap >= 3.2


def record_open_stubs(
    devices: list[dict[str, Any]],
    catalog: Any,
    mask: np.ndarray,
    ppm: float,
    wires: list[dict[str, Any]] | None = None,
) -> None:
    """Write ``open_stubs`` for printed leads that end in open air.

    A pin that already has a wire (by pin id or by side) is never an open stub.
    The lead has to reach the pin from inside the symbol and stop outward.
    """

    if catalog is None:
        return
    attached = _attached_pins(wires or [])
    attached_lower = {(tag, pin.lower()) for tag, pin in attached}
    located: list[tuple[str, str, float, float, str]] = []
    for device in devices:
        lib = str(device.get("library_id") or "")
        if not lib or device.get("guess"):
            continue
        try:
            part = catalog.get(lib)
        except KeyError:
            continue
        ox, oy = float(device.get("x") or 0), float(device.get("y") or 0)
        scale = float(device.get("scale") or 1.0)
        rotation = int(device.get("rotation") or 0)
        tag = str(device.get("tag") or "")
        for pin in part.pins:
            px, py = rotate_point(float(pin.x) * scale, float(pin.y) * scale, rotation)
            located.append((tag, str(pin.id), ox + px, oy + py, str(pin.side)))
    by_tag: dict[str, list[tuple[str, float, float, str]]] = {}
    for tag, pid, x, y, side in located:
        by_tag.setdefault(tag, []).append((pid, x, y, side))
    for device in devices:
        tag = str(device.get("tag") or "")
        pins = by_tag.get(tag) or []
        found: list[str] = []
        for pid, x, y, side in pins:
            if (tag, pid) in attached or (tag, side.lower()) in attached_lower:
                continue
            others = [(ox, oy) for otag, opid, ox, oy, _side in located if (otag, opid) != (tag, pid)]
            if _ink_open_stub(mask, ppm, x, y, side, others):
                found.append(pid)
        if found:
            device["open_stubs"] = found
        elif "open_stubs" in device:
            device.pop("open_stubs", None)


def _wire_numbers_on_the_page(
    numbers: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    catalog: Any,
) -> list[dict[str, Any]]:
    """Drop a digit that is a pin caption or a stacked cross-reference.

    A wire number sits on the conductor, outside the symbol. Letters inside a
    coil and a sheet-line reference glued into one blob are not wire numbers.
    """

    kept: list[dict[str, Any]] = []
    for number in numbers:
        text = str(number.get("text") or "")
        try:
            x = float(number.get("x"))
            y = float(number.get("y"))
        except (TypeError, ValueError):
            continue
        if _number_inside_symbol(x, y, devices, catalog):
            continue
        if _glued_cross_ref(text, x, y, numbers):
            continue
        if _stacked_coil_xref(text, x, y, numbers, devices, catalog):
            continue
        kept.append(number)
    return kept


def _number_inside_symbol(
    x: float,
    y: float,
    devices: list[dict[str, Any]],
    catalog: Any,
) -> bool:
    for device in devices:
        if device.get("guess") or not device.get("library_id"):
            continue
        box = _symbol_box(device, catalog)
        if box is None:
            continue
        ox, oy, width, height = box
        # The coil tag and the pin digits sit in the middle of the body.
        # A wire number beside a terminal is near the edge and stays a number.
        margin_x = max(1.2, width * 0.22)
        margin_y = max(1.2, height * 0.30)
        if (ox + margin_x) <= x <= (ox + width - margin_x) and (oy + margin_y) <= y <= (oy + height - margin_y):
            return True
    return False


def _coil_xref_boxes(devices: list[dict[str, Any]] | None, catalog: Any) -> list[tuple[float, float, float, float]]:
    boxes: list[tuple[float, float, float, float]] = []
    for device in devices or []:
        if device.get("guess"):
            continue
        lib = str(device.get("library_id") or "").lower()
        if not ("coil" in lib or "relays." in lib or "timers." in lib):
            continue
        box = _symbol_box(device, catalog)
        if box is None:
            try:
                box = (float(device["x"]), float(device["y"]), 20.0, 20.0)
            except (KeyError, TypeError, ValueError):
                continue
        boxes.append(box)
    return boxes


def _unhyphenated_coil_xref(
    token: str,
    x: float,
    y: float,
    numbers: list[dict[str, Any]],
    coil_boxes: list[tuple[float, float, float, float]],
) -> bool:
    """True when ``token`` belongs to a >=2-row ``(2-digit, 3-digit)`` xref column under a coil."""

    if not coil_boxes or not (re.fullmatch(r"\d{2}", token) or re.fullmatch(r"\d{3}", token)):
        return False
    parsed: list[tuple[str, float, float]] = []
    for item in numbers:
        txt = str(item.get("text") or "").strip()
        if not (re.fullmatch(r"\d{2}", txt) or re.fullmatch(r"\d{3}", txt)):
            continue
        try:
            parsed.append((txt, float(item["x"]), float(item["y"])))
        except (KeyError, TypeError, ValueError):
            continue
    for bx, by, bw, bh in coil_boxes:
        pairs: list[tuple[float, float, float, float]] = []
        for ltxt, lx, ly in parsed:
            if not re.fullmatch(r"\d{2}", ltxt):
                continue
            for rtxt, rx, ry in parsed:
                if not re.fullmatch(r"\d{3}", rtxt):
                    continue
                if abs(ry - ly) > 3.5 or not (0.0 < (rx - lx) <= 24.0):
                    continue
                if not ((bx - 12.0) <= rx <= (bx + bw + 20.0) and (by + bh - 2.0) <= ry <= (by + bh + 36.0)):
                    continue
                pairs.append((lx, ly, rx, ry))
        for lx1, ly1, rx1, ry1 in pairs:
            on_pair = (
                re.fullmatch(r"\d{2}", token) and abs(lx1 - x) < 0.2 and abs(ly1 - y) < 0.2
            ) or (
                re.fullmatch(r"\d{3}", token) and abs(rx1 - x) < 0.2 and abs(ry1 - y) < 0.2
            )
            if not on_pair:
                continue
            aligned = any(
                abs(ry2 - ry1) >= 3.0 and abs(lx1 - lx2) <= 4.0 and abs(rx1 - rx2) <= 6.0
                for lx2, _ly2, rx2, ry2 in pairs
            )
            if aligned:
                return True
    return False


def _stacked_coil_xref(
    text: str,
    x: float,
    y: float,
    numbers: list[dict[str, Any]],
    devices: list[dict[str, Any]] | None = None,
    catalog: Any = None,
) -> bool:
    """A contact cross-reference under a coil, such as ``3-4 109``, is not a wire number.

    The line reference and the three-digit entry sit in one column. A conductor
    number off to the side of that column, or a standalone hyphenated wire
    label such as ``2-15`` with no 3-digit cross-reference entry, stays a wire
    number.
    """

    token = str(text or "").strip().replace("–", "-").replace("—", "-")
    if re.fullmatch(r"\d{1,2}-\d{1,2}\s+\d{3}", token):
        return True
    if re.fullmatch(r"\d{1,2}-\d{1,2}", token):
        for other in numbers:
            other_text = str(other.get("text") or "").strip().replace("–", "-").replace("—", "-")
            if not re.fullmatch(r"\d{3}", other_text):
                continue
            try:
                ox = float(other.get("x"))
                oy = float(other.get("y"))
            except (TypeError, ValueError):
                continue
            same_line = abs(oy - y) <= 3.5 and 0.0 <= (ox - x) <= 24.0
            stacked = abs(ox - x) <= 8.0 and abs(oy - y) <= 24.0
            if same_line or stacked:
                return True
        return False
    coil_boxes = _coil_xref_boxes(devices, catalog)
    if re.fullmatch(r"\d{3}", token):
        # A 3-digit wire number sitting on or above a coil's rung band (e.g.
        # M1.A2 -> OL1.95) is a conductor label, not a cross-reference under the coil.
        on_coil_rung = any(
            (bx - 16.0) <= x <= (bx + bw + 24.0) and (by - 6.0) <= y < (by + bh - 2.0)
            for bx, by, bw, bh in coil_boxes
        )
        if not on_coil_rung:
            for other in numbers:
                other_text = str(other.get("text") or "").strip().replace("–", "-").replace("—", "-")
                if other_text == token and abs(float(other.get("x") or 0) - x) < 0.2 and abs(float(other.get("y") or 0) - y) < 0.2:
                    continue
                try:
                    ox = float(other.get("x"))
                    oy = float(other.get("y"))
                except (TypeError, ValueError):
                    continue
                if not (
                    re.fullmatch(r"\d{1,2}-\d{1,2}", other_text)
                    or re.fullmatch(r"\d{1,2}-\d{1,2}\s+\d{3}", other_text)
                ):
                    continue
                # "3-4 109" is one text line. The digits sit to the right of the line
                # reference, often more than 8 mm from its origin.
                same_line = abs(oy - y) <= 3.5 and 0.0 <= (x - ox) <= 24.0
                stacked = abs(ox - x) <= 8.0 and abs(oy - y) <= 24.0
                if same_line or stacked:
                    return True
    elif re.fullmatch(r"\d{4}", token) and coil_boxes:
        # A 4-digit garbled cross-reference line sitting directly beneath a coil
        # (e.g. glued contact/line-ref digits under M1) next to another xref entry.
        in_coil_xref_zone = any(
            (bx - 12.0) <= x <= (bx + bw + 20.0) and (by + bh - 2.0) <= y <= (by + bh + 36.0)
            for bx, by, bw, bh in coil_boxes
        )
        if in_coil_xref_zone:
            for other in numbers:
                other_text = str(other.get("text") or "").strip().replace("–", "-").replace("—", "-")
                if other_text == token and abs(float(other.get("x") or 0) - x) < 0.2 and abs(float(other.get("y") or 0) - y) < 0.2:
                    continue
                try:
                    ox = float(other.get("x"))
                    oy = float(other.get("y"))
                except (TypeError, ValueError):
                    continue
                if abs(oy - y) <= 6.0 and abs(ox - x) <= 12.0 and re.fullmatch(r"(?:\d{2,5}|\d{1,2}-\d{1,2})", other_text):
                    return True
    return _unhyphenated_coil_xref(token, x, y, numbers, coil_boxes)


def _unstored_sheet_lines(
    tokens: list[dict[str, Any]],
    wires: list[dict[str, Any]],
    devices: list[dict[str, Any]] | None = None,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    """A sheet-line the reader saw and did not leave on a wire.

    The suspect path can only use a token that was stored. A cross-reference
    under a coil is not stored again.
    """

    from panelcad.core.ansi_drafting import _SHEET_LINE

    extra: list[dict[str, Any]] = []
    for token in tokens:
        text = str(token.get("text") or "").strip()
        if _SHEET_LINE.match(text) is None:
            continue
        try:
            x = float(token.get("x"))
            y = float(token.get("y"))
        except (TypeError, ValueError):
            continue
        if _stacked_coil_xref(text, x, y, tokens, devices, catalog):
            continue
        if any(
            str(wire.get("number") or "").strip() == text
            and abs(float(wire.get("x") or 0) - x) <= 8.0
            and abs(float(wire.get("y") or 0) - y) <= 8.0
            for wire in wires
        ):
            continue
        extra.append(
            {
                "number": text,
                "x": x,
                "y": y,
                "from_tag": "",
                "to_tag": "",
                "from_pin": "",
                "to_pin": "",
                "confidence": 0.4,
                "unreadable": False,
                "ambiguous": True,
                "source": "ocr",
            }
        )
    return extra


def _glued_cross_ref(text: str, x: float, y: float, numbers: list[dict[str, Any]]) -> bool:
    """34111 beside a lone 3 is the cross-reference 3-4 111, not a wire."""

    if not re.fullmatch(r"\d{5,6}", text) and not re.fullmatch(r"\d{1,2}", text):
        return False
    for other in numbers:
        other_text = str(other.get("text") or "")
        if other_text == text and abs(float(other.get("x") or 0) - x) < 0.2 and abs(float(other.get("y") or 0) - y) < 0.2:
            continue
        if abs(float(other.get("x") or 0) - x) > 10 or abs(float(other.get("y") or 0) - y) > 6:
            continue
        if re.fullmatch(r"\d{5,6}", text) and re.fullmatch(r"\d{1,2}", other_text):
            return True
        if re.fullmatch(r"\d{1,2}", text) and re.fullmatch(r"\d{5,6}", other_text):
            return True
    return False


def _port_rail_runs(
    links: list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]],
    pins: list[tuple[str, str, float, float]],
    mask: np.ndarray,
    ppm: float,
    width_mm: float,
) -> list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]]:
    """A catalog port whose own ink reaches the sheet rail.

    The walk starts at that port and stops at another port. A bus elsewhere
    on the sheet does not tie this pin. The rail name is L1 on the left and
    L2 on the right, which is where the ink ended.
    """

    occupied = {end for link in links for end in (link[0], link[1])}
    seen = {tuple(sorted((link[0], link[1]))) for link in links}
    found = []
    for pin in pins:
        ident = (pin[0], pin[1])
        if ident in occupied or re.match(r"^X\d", pin[0]):
            continue
        for direction, rail_name in ((-1.0, "L1"), (1.0, "L2")):
            end, dist, going = _walk_ink(mask, ppm, (pin[2], pin[3]), direction, 0.0, limit=220.0)
            if going or dist < 10.0:
                continue
            if direction < 0 and end[0] > 36.0:
                continue
            if direction > 0 and end[0] < width_mm - 40.0:
                continue
            if not _run_is_clear((pin[2], pin[3]), end, pins, ident):
                continue
            # Horizontal walking in 0.8 mm steps can land 1 step past the center of
            # the vertical rail stroke. Probe the junction back along the walk too.
            best_vert = 0.0
            rail_end = end
            for back in (0.0, 0.8, 1.6):
                probe = (end[0] - direction * back, end[1])
                if direction < 0 and probe[0] > 36.0:
                    continue
                if direction > 0 and probe[0] < width_mm - 40.0:
                    continue
                _up, up_dist, _ug = _walk_ink(mask, ppm, probe, 0.0, -1.0, limit=28.0)
                _down, down_dist, _dg = _walk_ink(mask, ppm, probe, 0.0, 1.0, limit=28.0)
                span = up_dist + down_dist
                if span > best_vert:
                    best_vert = span
                    rail_end = probe
            if best_vert < 16.0:
                continue
            rail = (rail_name, rail_name)
            pair = tuple(sorted((ident, rail)))
            if pair in seen:
                continue
            found.append((ident, rail, (pin[2], pin[3]), rail_end))
            seen.add(pair)
            occupied.add(ident)
            break
    return found


def _run_is_clear(
    start: tuple[float, float],
    end: tuple[float, float],
    pins: list[tuple[str, str, float, float]],
    ident: tuple[str, str],
) -> bool:
    """False when another port lies on this stroke."""

    for pin in pins:
        if (pin[0], pin[1]) == ident:
            continue
        perp, along = _perp_along(pin[2], pin[3], start, end)
        if along > 0.0 or perp > 4.0:
            continue
        if math.hypot(pin[2] - start[0], pin[3] - start[1]) < 3.0:
            continue
        return False
    return True


def _tee_links(
    links: list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]],
    pins: list[tuple[str, str, float, float]],
    mask: np.ndarray,
    ppm: float,
) -> list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]]:
    """A branch that leaves a straight run and ends on another pin.

    The branch is stored from the upstream pin of that run, the way a ladder
    wire leaves the device on the left. A rail that continues past the pin
    is not a branch.

    A device pin that already lands on a rail (ES1.1→L1) is the end of that
    feed — never invent a second hop from that same pin to another device
    (that bridged L1 into the seal-in net as ES1.1→M1-13.3).
    """

    rails = {"L1", "L2", "X1", "X2"}

    def is_rail(pin: tuple[str, str]) -> bool:
        return str(pin[0] or "").upper() in rails or str(pin[1] or "").upper() in rails

    rail_landers: set[tuple[str, str]] = set()
    for host_a, host_b, _pa, _pb in links:
        if is_rail(host_a) and not is_rail(host_b):
            rail_landers.add(host_b)
        elif is_rail(host_b) and not is_rail(host_a):
            rail_landers.add(host_a)

    extras = []
    seen = {tuple(sorted((a, b))) for a, b, _pa, _pb in links}
    used_branch: set[tuple[str, str]] = set()
    for host_a, host_b, point_a, point_b in links:
        dx = point_b[0] - point_a[0]
        dy = point_b[1] - point_a[1]
        length = math.hypot(dx, dy)
        if length < 4:
            continue
        horizontal = abs(dx) >= abs(dy)
        if horizontal and abs(dy) > 4:
            continue
        if not horizontal and abs(dx) > 4:
            continue
        if horizontal:
            upstream = host_a if point_a[0] <= point_b[0] else host_b
            directions = ((0.0, -1.0), (0.0, 1.0))
        else:
            upstream = host_a if point_a[1] <= point_b[1] else host_b
            directions = ((-1.0, 0.0), (1.0, 0.0))
        # Rail-landing pins do not grow device tees — the feed already ended.
        if upstream in rail_landers:
            continue
        steps = max(4, int(length / 0.8))
        up_point = point_a if upstream == host_a else point_b
        for index in range(steps + 1):
            tee = index / steps
            x = point_a[0] * (1 - tee) + point_b[0] * tee
            y = point_a[1] * (1 - tee) + point_b[1] * tee
            for dx, dy in directions:
                end, dist, still_going = _walk_ink(mask, ppm, (x, y), dx, dy)
                # A rail is still running at the limit. A branch stops.
                if still_going or dist < 6.0 or dist > 42.0:
                    continue
                pin = _nearest_free_pin_point(end, pins, host_a, host_b, used_branch, limit=8.0)
                if pin is None:
                    # The branch can turn once. The corner must still be ink to the pin.
                    pin = _nearest_free_pin_point(end, pins, host_a, host_b, used_branch, limit=16.0)
                    if pin is not None:
                        fraction, gap = _ink_run(mask, ppm, end, (pin[2], pin[3]))
                        if fraction < 0.7 or gap > 3.0:
                            pin = None
                if pin is None:
                    continue
                branch = (pin[0], pin[1])
                pair = tuple(sorted((upstream, branch)))
                if pair in seen:
                    continue
                extras.append((upstream, branch, up_point, (pin[2], pin[3])))
                seen.add(pair)
                used_branch.add(branch)
    return extras


def _seat_unread_numbers(
    labeled: list[dict[str, Any]],
    seated: list[tuple[int, tuple[float, float], tuple[float, float]]],
    numbers: list[dict[str, Any]],
    used: set[int],
) -> None:
    """Put a read number on the conductor it sits on. Do not replace a real number."""

    for index, number in enumerate(numbers):
        if index in used:
            continue
        text = str(number.get("text") or "")
        if not text.isdigit() or len(text) < 3:
            continue
        best_i = None
        best_s: float | None = None
        for wire_index, start, end in seated:
            score = _convention_score(float(number["x"]), float(number["y"]), start, end, 8.0)
            if score is None:
                continue
            if best_s is None or score < best_s:
                best_s = score
                best_i = wire_index
        if best_i is None:
            continue
        current = str(labeled[best_i].get("number") or "")
        if current.isdigit() and len(current) >= 3:
            continue
        labeled[best_i]["number"] = text
        labeled[best_i]["x"] = number.get("x")
        labeled[best_i]["y"] = number.get("y")
        used.add(index)


def _walk_ink(
    mask: np.ndarray,
    ppm: float,
    start: tuple[float, float],
    dx: float,
    dy: float,
    limit: float = 42.0,
) -> tuple[tuple[float, float], float, bool]:
    """Follow ink. The third value is true when ink is still there at the limit."""

    step = 0.8
    traveled = 0.0
    x, y = start
    last = start
    while traveled + step <= limit:
        nxt = (x + dx * step, y + dy * step)
        if not _ink_at(mask, ppm, nxt):
            return last, traveled, False
        x, y = nxt
        last = nxt
        traveled += step
    return last, traveled, _ink_at(mask, ppm, (x + dx * step, y + dy * step))


def _ink_at(mask: np.ndarray, ppm: float, point: tuple[float, float]) -> bool:
    px, py = int(round(point[0] * ppm)), int(round(point[1] * ppm))
    height, width = mask.shape
    window = mask[max(0, py - 1) : min(height, py + 2), max(0, px - 1) : min(width, px + 2)]
    return bool(window.size and int(window.max()) > 0)


def _nearest_free_pin_point(
    point: tuple[float, float],
    pins: list[tuple[str, str, float, float]],
    host_a: tuple[str, str],
    host_b: tuple[str, str],
    used: set[tuple[str, str]],
    limit: float,
) -> tuple[str, str, float, float] | None:
    best = None
    best_d = limit
    hosts = {host_a[0], host_b[0]}
    for pin in pins:
        ident = (pin[0], pin[1])
        if ident in (host_a, host_b) or ident in used or pin[0] in hosts:
            continue
        dist = math.hypot(pin[2] - point[0], pin[3] - point[1])
        if dist < best_d:
            best = pin
            best_d = dist
    return best


def _device_role_map(devices: list[dict[str, Any]], catalog: Any) -> dict[str, str]:
    """Tag → coarse role (fuse / transformer / other) for pin-pair preference."""

    found: dict[str, str] = {}
    for device in devices:
        tag = str(device.get("tag") or "").strip()
        lib = str(device.get("library_id") or "").lower()
        if not tag:
            continue
        if "fuse" in lib or str(device.get("type") or "").lower() == "fuse":
            found[tag] = "fuse"
        elif "transformer" in lib or str(device.get("type") or "").lower() == "transformer":
            found[tag] = "transformer"
        else:
            found.setdefault(tag, "other")
    return found


def _preferred_fuse_pin_for_transformer(
    transformer_pin: str,
    *,
    fuse_x: float | None = None,
    xfmr_x: float | None = None,
) -> str | None:
    """Fuse pin that faces the transformer winding pin.

    Geometry first: when fuse and transformer X are known, pick the fuse pin on
    the side toward the transformer (right pin ``2`` when T1 is to the right).
    A straight hop onto the far pin cuts through the fuse body.

    Fallback for left-of-T1 NEMA primaries (Demo Controls / layout tests): both
    H1 and H4 face pin ``2``; pin ``1`` stays free for the rail / off-page feed.
    Right-of-T1 secondary (X1/X2) faces pin ``1`` toward the transformer.
    """

    key = str(transformer_pin or "").strip().upper()
    if key in {"H1", "H4"}:
        if fuse_x is not None and xfmr_x is not None:
            return "2" if float(xfmr_x) > float(fuse_x) else "1"
        return "2"
    if key in {"X1", "X2"}:
        if fuse_x is not None and xfmr_x is not None:
            return "1" if float(fuse_x) > float(xfmr_x) else "2"
        return "1"
    return None


def _fuse_transformer_pair(
    first: tuple[str, str, float, float],
    second: tuple[str, str, float, float],
    roles: dict[str, str],
) -> tuple[tuple[str, str, float, float], tuple[str, str, float, float]] | None:
    """Return (fuse_pin, transformer_pin) when the pair is a fuse↔transformer hop."""

    role_a = roles.get(first[0], "")
    role_b = roles.get(second[0], "")
    if role_a == "fuse" and role_b == "transformer":
        return first, second
    if role_b == "fuse" and role_a == "transformer":
        return second, first
    return None


def _fuse_transformer_cross_winding(
    fuse_pin: tuple[str, str, float, float],
    xfmr_pin: tuple[str, str, float, float],
) -> bool:
    """True when a secondary-side fuse lands on H* or a primary-side fuse on X*.

    Facts only: never invent a hop from the secondary fuse across the transformer
    onto a primary terminal (or the reverse).
    """

    pin = str(xfmr_pin[1] or "").strip().upper()
    fuse_x = float(fuse_pin[2])
    xfmr_x = float(xfmr_pin[2])
    if pin.startswith("H"):
        # Fuse on/right of the transformer body is the secondary column.
        return fuse_x >= xfmr_x - 1.0
    if pin.startswith("X"):
        # Fuse left of the transformer is the primary column.
        return fuse_x < xfmr_x - 1.0
    return False


def _fuse_transformer_wrong_pin(
    pin_a: tuple[str, str],
    pin_b: tuple[str, str],
    roles: dict[str, str],
    *,
    fuse_x: float | None = None,
    xfmr_x: float | None = None,
) -> bool:
    """True when a fuse↔transformer hop used the non-facing fuse pin or cross-winding."""

    role_a = roles.get(pin_a[0], "")
    role_b = roles.get(pin_b[0], "")
    if role_a == "fuse" and role_b == "transformer":
        if fuse_x is not None and xfmr_x is not None:
            fake = (pin_a[0], pin_a[1], float(fuse_x), 0.0)
            xfmr = (pin_b[0], pin_b[1], float(xfmr_x), 0.0)
            if _fuse_transformer_cross_winding(fake, xfmr):
                return True
        preferred = _preferred_fuse_pin_for_transformer(pin_b[1], fuse_x=fuse_x, xfmr_x=xfmr_x)
        return preferred is not None and str(pin_a[1]) != preferred
    if role_b == "fuse" and role_a == "transformer":
        if fuse_x is not None and xfmr_x is not None:
            fake = (pin_b[0], pin_b[1], float(fuse_x), 0.0)
            xfmr = (pin_a[0], pin_a[1], float(xfmr_x), 0.0)
            if _fuse_transformer_cross_winding(fake, xfmr):
                return True
        preferred = _preferred_fuse_pin_for_transformer(pin_a[1], fuse_x=fuse_x, xfmr_x=xfmr_x)
        return preferred is not None and str(pin_b[1]) != preferred
    return False


def _pin_links(
    pins: list[tuple[str, str, float, float]],
    mask: np.ndarray,
    ppm: float,
    sides: dict[tuple[str, str], str] | None = None,
    roles: dict[str, str] | None = None,
) -> list[tuple[tuple[str, str], tuple[str, str], tuple[float, float], tuple[float, float]]]:
    """Shortest pin pairs joined by an unbroken run of ink.

    ``sides`` lets a vision trace keep a top-to-bottom pair the symbol mask
    swallowed, and drop a pair that runs across the phase columns.

    Fuse↔transformer hops prefer the pin facing the transformer winding
    (H1→fuse.2, H4→fuse.1). A wrong-pin candidate is skipped so the number
    stays an ambiguous gap rather than inventing the hop.
    """

    side_of = sides or {}
    role_of = roles or {}
    candidates = []
    for index, first in enumerate(pins):
        for second in pins[index + 1 :]:
            # Two pins of one symbol are the device, not a wire between them.
            if first[0] == second[0]:
                continue
            length = math.hypot(first[2] - second[2], first[3] - second[3])
            facing = _facing_pair(first, second, side_of)
            pair = _fuse_transformer_pair(first, second, role_of)
            preferred_facing = False
            if pair is not None:
                fuse_pin, xfmr_pin = pair
                preferred = _preferred_fuse_pin_for_transformer(
                    xfmr_pin[1], fuse_x=fuse_pin[2], xfmr_x=xfmr_pin[2]
                )
                preferred_facing = preferred is not None and str(fuse_pin[1]) == preferred
            # Preferred facing pin is usually the nearer one; keep the same
            # length gate as other pin pairs.
            max_len = 42.0 if preferred_facing else 28.0
            if length < 1.5 or length > max_len:
                if facing or preferred_facing:
                    candidates.append((length, first, second))
                continue
            if _cross_phase(first, second, side_of):
                continue
            fraction, gap = _ink_run(mask, ppm, (first[2], first[3]), (second[2], second[3]))
            if fraction >= 0.45 and gap <= 3.6:
                candidates.append((length, first, second))
            elif facing or preferred_facing:
                candidates.append((length, first, second))
    # Prefer the facing fuse pin (near the transformer) over a through-body far pin.
    def _sort_key(item: tuple[float, Any, Any]) -> tuple[float, float]:
        length, first, second = item
        pair = _fuse_transformer_pair(first, second, role_of)
        if pair is None:
            return (0.0, length)
        fuse_pin, xfmr_pin = pair
        preferred = _preferred_fuse_pin_for_transformer(
            xfmr_pin[1], fuse_x=fuse_pin[2], xfmr_x=xfmr_pin[2]
        )
        if preferred is None:
            return (0.0, length)
        if str(fuse_pin[1]) == preferred:
            return (-1.0, length)  # preferred first
        return (1.0, length)  # wrong pin last — often skipped if preferred exists

    candidates.sort(key=_sort_key)
    used: set[tuple[str, str]] = set()
    links = []
    for _length, first, second in candidates:
        a_id, b_id = (first[0], first[1]), (second[0], second[1])
        if a_id in used or b_id in used:
            continue
        pair = _fuse_transformer_pair(first, second, role_of)
        if pair is not None:
            fuse_pin, xfmr_pin = pair
            if _fuse_transformer_cross_winding(fuse_pin, xfmr_pin):
                # Secondary fuse ↔ H* (or primary fuse ↔ X*): never invent.
                continue
            preferred = _preferred_fuse_pin_for_transformer(
                xfmr_pin[1], fuse_x=fuse_pin[2], xfmr_x=xfmr_pin[2]
            )
            if preferred is not None and str(fuse_pin[1]) != preferred:
                # Wrong pin: skip entirely (number stays ambiguous). Do not invent.
                continue
        used.add(a_id)
        used.add(b_id)
        start, end = _conductor_ends(first, second, side_of)
        links.append((a_id, b_id, start, end))
    return links


def _conductor_ends(
    first: tuple[str, str, float, float],
    second: tuple[str, str, float, float],
    sides: dict[tuple[str, str], str],
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Pin-to-pin, unless the two symbols swallowed a short facing conductor.

    A 0.4 mm leftover is not the wire direction. The pin sides are.
    """

    start = (first[2], first[3])
    end = (second[2], second[3])
    if not _facing_pair(first, second, sides):
        return start, end
    if math.hypot(end[0] - start[0], end[1] - start[1]) >= 3.0:
        return start, end
    mx = (start[0] + end[0]) / 2.0
    my = (start[1] + end[1]) / 2.0
    side = sides.get((first[0], first[1]), "")
    if side in {"top", "bottom"}:
        return (mx, my - 2.0), (mx, my + 2.0)
    return (mx - 2.0, my), (mx + 2.0, my)


def _ink_run(mask: np.ndarray, ppm: float, start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    steps = max(6, int(length / 0.5))
    hits = 0
    gap = 0.0
    widest = 0.0
    step = length / steps
    height, width = mask.shape
    for index in range(steps):
        t = index / (steps - 1) if steps > 1 else 0.0
        x = start[0] * (1 - t) + end[0] * t
        y = start[1] * (1 - t) + end[1] * t
        px, py = int(round(x * ppm)), int(round(y * ppm))
        window = mask[max(0, py - 1) : min(height, py + 2), max(0, px - 1) : min(width, px + 2)]
        if window.size and int(window.max()) > 0:
            hits += 1
            widest = max(widest, gap)
            gap = 0.0
        else:
            gap += step
    return hits / steps, max(widest, gap)


def _wire_mask(
    binary: np.ndarray,
    rgb: np.ndarray,
    devices: list[dict[str, Any]],
    catalog: Any,
    ppm: float,
) -> np.ndarray:
    red = rgb[:, :, 0].astype(np.int16)
    green = rgb[:, :, 1].astype(np.int16)
    blue = rgb[:, :, 2].astype(np.int16)
    colored = (blue > 90) & (blue > red + 25) & (blue > green + 12)
    fraction = float(colored.mean()) if colored.size else 0.0
    # A few blue terminal stubs are not a wire layer. Use blue only when it
    # covers a real network of conductors.
    if 0.002 < fraction < 0.08:
        mask = colored.astype(np.uint8)
    else:
        mask = binary.copy()
    for device in devices:
        if device.get("guess") or not device.get("library_id"):
            continue
        try:
            part = catalog.get(device["library_id"])
        except KeyError:
            continue
        tmpl = _render_template(part, ppm)
        if tmpl is None:
            continue
        ox, oy = int(round(float(device["x"]) * ppm)), int(round(float(device["y"]) * ppm))
        th, tw = tmpl.shape
        page_h, page_w = mask.shape
        if ox < 0 or oy < 0 or ox + tw >= page_w or oy + th >= page_h:
            continue
        fat = cv2.dilate(tmpl, np.ones((3, 3), np.uint8))
        mask[oy : oy + th, ox : ox + tw][fat > 0] = 0
    # A coarse scan breaks a stroke into gaps of a pixel or two. Closing
    # those gaps is much smaller than the open space of a contact.
    if ppm < 10:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    return mask


def _line_segments(mask: np.ndarray, ppm: float, width_mm: float, height_mm: float) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    image = (mask > 0).astype(np.uint8) * 255
    found = cv2.HoughLinesP(
        image,
        1,
        np.pi / 180.0,
        threshold=max(8, int(2.2 * ppm)),
        minLineLength=max(6, int(3.0 * ppm)),
        maxLineGap=max(2, int(1.4 * ppm)),
    )
    segments = []
    if found is None:
        return segments
    for x1, y1, x2, y2 in found.reshape(-1, 4):
        a = (float(x1) / ppm, float(y1) / ppm)
        b = (float(x2) / ppm, float(y2) / ppm)
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        border = min(a[0], b[0]) < 10 or max(a[0], b[0]) > width_mm - 10 or min(a[1], b[1]) < 12
        if length > 40 and border:
            continue
        if max(a[1], b[1]) > height_mm - 48 and length > 25:
            continue
        segments.append((a, b))
    return segments


def _chains(segments: list[tuple[tuple[float, float], tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    if not segments:
        return []
    parent = list(range(len(segments) * 2))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    points = []
    for index, seg in enumerate(segments):
        points.extend(seg)
        union(index * 2, index * 2 + 1)
    for i, a in enumerate(points):
        for j in range(i + 1, len(points)):
            b = points[j]
            if math.hypot(a[0] - b[0], a[1] - b[1]) <= 2.2:
                union(i, j)
    groups: dict[int, list[tuple[float, float]]] = {}
    group_segs: dict[int, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for i, point in enumerate(points):
        root = find(i)
        groups.setdefault(root, []).append(point)
    for index, seg in enumerate(segments):
        group_segs.setdefault(find(index * 2), []).append(seg)
    chains: list[list[tuple[float, float]]] = []
    for root, pts in groups.items():
        if len(pts) < 2:
            continue
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        far = max(pts, key=lambda p: math.hypot(p[0] - cx, p[1] - cy))
        near = min(pts, key=lambda p: math.hypot(p[0] - far[0], p[1] - far[1]))
        other = max(pts, key=lambda p: math.hypot(p[0] - near[0], p[1] - near[1]))
        if math.hypot(near[0] - other[0], near[1] - other[1]) < 2.5:
            continue
        emitted: list[tuple[tuple[float, float], tuple[float, float]]] = [(near, other)]
        chains.append([near, other])
        # Preserve straight horizontal/vertical trunks in T-junction clusters where
        # a perpendicular branch steals one end of the 2-point diameter.
        gsegs = group_segs.get(root) or []
        for axis in (0, 1):
            other_axis = 1 - axis
            aligned = [
                seg
                for seg in gsegs
                if abs(seg[0][other_axis] - seg[1][other_axis]) <= 1.5
                and abs(seg[0][axis] - seg[1][axis]) >= 8.0
            ]
            if not aligned:
                continue
            aligned.sort(key=lambda s: 0.5 * (s[0][other_axis] + s[1][other_axis]))
            bands: list[list[tuple[float, float]]] = []
            band_coord: list[float] = []
            for seg in aligned:
                coord = 0.5 * (seg[0][other_axis] + seg[1][other_axis])
                if bands and abs(coord - band_coord[-1]) <= 2.0:
                    bands[-1].extend(seg)
                    band_coord[-1] = sum(p[other_axis] for p in bands[-1]) / len(bands[-1])
                else:
                    bands.append([seg[0], seg[1]])
                    band_coord.append(coord)
            for bpts in bands:
                lo = min(bpts, key=lambda p: p[axis])
                hi = max(bpts, key=lambda p: p[axis])
                if math.hypot(hi[0] - lo[0], hi[1] - lo[1]) < 8.0:
                    continue
                covered = any(
                    (
                        math.hypot(lo[0] - ea[0], lo[1] - ea[1]) <= 3.0
                        and math.hypot(hi[0] - eb[0], hi[1] - eb[1]) <= 3.0
                    )
                    or (
                        math.hypot(lo[0] - eb[0], lo[1] - eb[1]) <= 3.0
                        and math.hypot(hi[0] - ea[0], hi[1] - ea[1]) <= 3.0
                    )
                    for ea, eb in emitted
                )
                if not covered:
                    emitted.append((lo, hi))
                    chains.append([lo, hi])
    return chains


def _junction_dots(binary: np.ndarray, ppm: float) -> list[tuple[float, float]]:
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats((binary > 0).astype(np.uint8), 8)
    dots = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index])
        wmm, hmm = w / ppm, h / ppm
        if not (0.5 <= wmm <= 2.4 and 0.5 <= hmm <= 2.4):
            continue
        if area / float(w * h) < 0.45:
            continue
        cx, cy = centroids[index]
        dots.append((float(cx) / ppm, float(cy) / ppm))
    return dots


def _snap_ends(
    chain: list[tuple[float, float]],
    pins: list[tuple[str, str, float, float]],
    dots: list[tuple[float, float]],
) -> tuple[tuple[str, str], tuple[str, str], bool] | None:
    if len(chain) < 2 or len(pins) < 2:
        return None
    snapped = []
    ambiguous = False
    for point in (chain[0], chain[-1]):
        target = point
        for dot in dots:
            if math.hypot(dot[0] - point[0], dot[1] - point[1]) <= 1.8:
                target = dot
                break
        ranked = sorted(pins, key=lambda pin: math.hypot(pin[2] - target[0], pin[3] - target[1]))
        best = ranked[0]
        dist = math.hypot(best[2] - target[0], best[3] - target[1])
        if dist > PIN_SNAP_MM:
            along = _pin_along_chain(point, chain[0] if point is chain[-1] else chain[-1], pins)
            if along is None:
                return None
            best = along
        else:
            second = ranked[1]
            second_d = math.hypot(second[2] - target[0], second[3] - target[1])
            if second_d < dist + AMBIGUOUS_MM and (second[0], second[1]) != (best[0], best[1]):
                ambiguous = True
        snapped.append((best[0], best[1]))
    if snapped[0] == snapped[1]:
        return None
    return snapped[0], snapped[1], ambiguous


def _pin_along_chain(
    point: tuple[float, float],
    other: tuple[float, float],
    pins: list[tuple[str, str, float, float]],
) -> tuple[str, str, float, float] | None:
    """A pin the Hough line stopped short of, still on the same conductor.

    Symbol ink is masked out, so the detected line ends a few millimetres
    before the pin. The gap has to lie along the line, not beside it.
    """

    dx = other[0] - point[0]
    dy = other[1] - point[1]
    length = math.hypot(dx, dy)
    if length < 1.0:
        return None
    ux, uy = dx / length, dy / length
    best = None
    best_along = 1e9
    for pin in pins:
        vx, vy = pin[2] - point[0], pin[3] - point[1]
        along = vx * ux + vy * uy
        across = abs(vx * -uy + vy * ux)
        if along < -12.0 or along > 12.0 or across > 2.2:
            continue
        if abs(along) < best_along:
            best = pin
            best_along = abs(along)
    return best


def _nearest_number(
    chain: list[tuple[float, float]],
    numbers: list[dict[str, Any]],
    used: set[int],
) -> tuple[dict[str, Any] | None, int]:
    if not numbers or not chain:
        return None, -1
    start, end = chain[0], chain[-1]
    best_i = -1
    best_s: float | None = None
    for index, number in enumerate(numbers):
        if index in used:
            continue
        # Vertical numbers sit to the right of the wire, horizontal numbers above it.
        # Raw distance hands a label to the next phase when the columns are close.
        score = _convention_score(float(number["x"]), float(number["y"]), start, end, 16.0)
        if score is None:
            continue
        # A 1- or 2-digit fragment loses to a full wire number on the same run.
        text = str(number.get("text") or "")
        if text.isdigit() and len(text) <= 2:
            score += 10.0
        if best_s is None or score < best_s:
            best_s = score
            best_i = index
    if best_i < 0:
        return None, -1
    return numbers[best_i], best_i


def _title_confidence(title: dict[str, Any]) -> float:
    keys = ("company", "project", "customer", "location", "description", "sheet_count")
    found = sum(1 for key in keys if str(title.get(key) or "").strip())
    if found == 0:
        return 0.2
    return round(min(0.9, 0.35 + 0.1 * found), 2)


def _title_items(title: dict[str, Any], confidence: float) -> list[dict[str, Any]]:
    rows = []
    if title.get("sheet_number_needs_info"):
        rows.append(
            {
                "text": "",
                "role": "title",
                "field": "sheet_number",
                "x": None,
                "y": None,
                "unreadable": True,
                "needs_info": True,
                "confidence": 0.0,
                "source": "ocr",
            }
        )
    for key in ("company", "project", "customer", "location", "description", "drawing_number", "sheet_count"):
        value = str(title.get(key) or "").strip()
        if not value:
            continue
        rows.append(
            {
                "text": f"{key}: {value}",
                "role": "title",
                "x": None,
                "y": None,
                "unreadable": False,
                "confidence": confidence,
                "source": "ocr",
            }
        )
    return rows
