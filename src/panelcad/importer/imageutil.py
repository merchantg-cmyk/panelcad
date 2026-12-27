"""Deskew, denoise, and auto-rotate a scan. Pure Pillow, no model."""

from __future__ import annotations

import re
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image, ImageFilter

if TYPE_CHECKING:
    import numpy as np


def prepare_scan(
    image: Image.Image,
    *,
    rectify: bool = True,
    normalize_lighting: bool = True,
):
    """EXIF orientation, 90-degree auto-rotate, 4-corner perspective dewarp, deskew, then denoise.

    Returns a PreparedScan (which unpacks as ``(clean_image, metadata_dict)`` for
    tuple callers while exposing ``.homography``, ``.perspective_quad``, and
    ``.map_point()``).
    """
    from .preprocess import (
        PreparedScan,
        is_default_camera_dpi,
        normalize_camera_dpi,
        normalize_illumination,
        rectify_perspective,
    )
    import cv2
    import numpy as np

    raw_dpi = image.info.get("dpi")
    dpi_tuple = None
    if isinstance(raw_dpi, tuple) and len(raw_dpi) == 2:
        try:
            dpi_tuple = (float(raw_dpi[0]), float(raw_dpi[1]))
        except (TypeError, ValueError):
            dpi_tuple = None

    image = ImageOps_exif(image)
    image, dpi_tuple = _raise_coarse_scan(image, dpi_tuple)
    large_format = _is_large_format_sheet(image, dpi_tuple)
    turned, quarter = auto_rotate(image, large_format=large_format)

    work_img = turned
    quad_list = None
    homography = None
    rectified = False
    if rectify:
        rect_img, quad_list, homography, rectified = rectify_perspective(turned)
        if rectified:
            work_img = rect_img

    fixed, skew = (work_img.convert("RGB"), 0.0) if rectified else deskew(work_img)
    crop_dpi = dpi_tuple
    if quarter % 2 == 1 and crop_dpi is not None:
        crop_dpi = (crop_dpi[1], crop_dpi[0])
    fixed = _crop_scanner_bed(fixed, crop_dpi)
    illum_applied = False
    if normalize_lighting:
        rgb = np.asarray(fixed.convert("RGB"), dtype=np.uint8)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        norm_gray, illum_applied = normalize_illumination(gray)
        if illum_applied:
            fixed = Image.fromarray(cv2.cvtColor(norm_gray, cv2.COLOR_GRAY2RGB))

    sharp = fixed.convert("RGB")
    # A 3x3 median erases thin 1-2 px text stems and hyphens on line drawings
    # (turning X1-4 into X14, PB2 into P22, PL1 into 17D, and 201 into 200 even
    # on crisp 300 dpi CAD rasters). Keep thin strokes on scanned prints and let
    # despeckle_preserving_strokes remove real toner speckles. Camera photos
    # stay on the median path; their 72 dpi tag is not a scan scale.
    thin_strokes = large_format
    if dpi_tuple is not None and not is_default_camera_dpi(dpi_tuple, fixed.width, fixed.height):
        xdpi = float(dpi_tuple[0])
        if xdpi >= 72.0:
            thin_strokes = True
    clean = denoise(fixed, preserve_thin_strokes=thin_strokes)
    eff_dpi, src_dpi, norm_dpi = normalize_camera_dpi(clean.width, clean.height, dpi_tuple)
    if norm_dpi and eff_dpi is not None and dpi_tuple is not None:
        clean.info["dpi"] = eff_dpi
        sharp.info["dpi"] = eff_dpi
    elif dpi_tuple is not None:
        # A coarse scan was enlarged. The new dpi keeps the sheet millimetres.
        clean.info["dpi"] = dpi_tuple
        sharp.info["dpi"] = dpi_tuple

    return PreparedScan(
        image=clean,
        quarter_turns=quarter,
        deskew_deg=skew,
        rectified=rectified,
        perspective_quad=quad_list,
        homography=homography,
        illumination_normalized=illum_applied,
        effective_dpi=eff_dpi,
        source_dpi=src_dpi,
        sharp_image=sharp,
    )


def ImageOps_exif(image: Image.Image) -> Image.Image:
    try:
        from PIL import ImageOps

        return ImageOps.exif_transpose(image)
    except Exception:
        return image


def _raise_coarse_scan(
    image: Image.Image,
    dpi: tuple[float, float] | None,
) -> tuple[Image.Image, tuple[float, float] | None]:
    """Enlarge a scan stored under about 140 dpi before denoising.

    Coarse 100 dpi line drawings lose thin strokes when processed directly.
    The pixel count goes up and the dpi tag goes up with it, so the sheet
    millimetres stay the same. A 72 dpi camera/phone photo is not enlarged.
    """

    from .preprocess import is_default_camera_dpi

    if dpi is None or is_default_camera_dpi(dpi, image.width, image.height):
        return image, dpi
    xdpi, ydpi = float(dpi[0]), float(dpi[1])
    if xdpi < 72 or xdpi >= 140 or ydpi < 72:
        return image, dpi
    scale = min(3.0, 200.0 / xdpi)
    if scale < 1.08:
        return image, dpi
    new_w = max(1, int(round(image.width * scale)))
    new_h = max(1, int(round(image.height * scale)))
    if new_w * new_h > 36_000_000:
        return image, dpi
    enlarged = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
    new_dpi = (xdpi * scale, ydpi * scale)
    enlarged.info["dpi"] = new_dpi
    return enlarged, new_dpi


def _crop_scanner_bed(
    image: Image.Image,
    dpi: tuple[float, float] | None = None,
) -> Image.Image:
    """Drop padding around a rotated sheet so the page stays a standard size.

    Deskew fills the new corners white. The drawing border is the ink. A scan
    that already runs to the edge is left alone. A page that is already a named
    sheet is left alone too, so the crop does not eat a real paper margin.
    """

    import numpy as np

    if _named_sheet(image, dpi):
        return image
    gray = np.asarray(image.convert("L"))
    height, width = gray.shape
    if height < 40 or width < 40:
        return image
    ink = gray < 200
    if not (0.002 < float(ink.mean()) < 0.35):
        return image
    ys, xs = np.where(ink)
    if len(xs) < 200:
        return image
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    margin = min(x0, y0, width - 1 - x1, height - 1 - y1)
    # The border sits one sheet margin (8 mm) in from the paper. Put that
    # margin back so a rotated page is the paper, not the ink. The file's DPI
    # makes the pad the same millimetres on a letter sheet and on ANSI D.
    pad = int(round(0.019 * max(width, height)))
    dpi = image.info.get("dpi")
    if isinstance(dpi, tuple) and dpi and float(dpi[0] or 0) >= 72:
        pad = max(4, int(round(8.0 * float(dpi[0]) / 25.4)))
    if margin < max(8, pad // 2):
        return image
    box = (
        max(0, x0 - pad),
        max(0, y0 - pad),
        min(width, x1 + 1 + pad),
        min(height, y1 + 1 + pad),
    )
    if box[0] < 4 and box[1] < 4 and box[2] > width - 5 and box[3] > height - 5:
        return image
    return image.crop(box)


def _named_sheet(image: Image.Image, dpi: tuple[float, float] | None) -> bool:
    """True when these pixels at this DPI already match a named sheet within 8 mm."""

    if dpi is None:
        return False
    try:
        xdpi, ydpi = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError):
        return False
    if xdpi < 72 or ydpi < 72:
        return False
    from panelcad.core.geometry import match_page_size

    width_mm = image.width / xdpi * 25.4
    height_mm = image.height / ydpi * 25.4
    return match_page_size(width_mm, height_mm)[0] != "custom"


def _is_large_format_sheet(image: Image.Image, dpi: tuple[float, float] | None) -> bool:
    """True for large-format drawings (ANSI C/D/E, A1/A0) with small tags relative to page size."""

    if dpi is None:
        return False
    try:
        xdpi, ydpi = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError):
        return False
    if xdpi < 80 or ydpi < 80:
        return False
    width_mm = image.width / xdpi * 25.4
    height_mm = image.height / ydpi * 25.4
    return max(width_mm, height_mm) >= 500.0


def _coerce_rgb_uint8(rgb: np.ndarray) -> np.ndarray | None:
    """Convert 2D grayscale or 1/3/4-channel image arrays to contiguous uint8 RGB.

    Returns ``None`` for empty, tiny (<5 px), unsupported ndim/channel, or
    non-numeric arrays so callers can return the input unchanged.
    """

    import cv2
    import numpy as np

    arr = np.asarray(rgb)
    if arr.size == 0 or arr.ndim not in {2, 3}:
        return None
    if min(arr.shape[:2]) < 5:
        return None
    if arr.ndim == 3 and arr.shape[2] not in {1, 3, 4}:
        return None

    if arr.dtype == np.uint8:
        work = arr
    elif arr.dtype == np.bool_:
        work = arr.astype(np.uint8) * 255
    elif np.issubdtype(arr.dtype, np.floating):
        finite = np.nan_to_num(arr, nan=0.0, posinf=255.0, neginf=0.0)
        if float(finite.min()) >= 0.0 and float(finite.max()) <= 1.0:
            work = np.rint(finite * 255.0).astype(np.uint8)
        else:
            work = np.rint(np.clip(finite, 0.0, 255.0)).astype(np.uint8)
    elif np.issubdtype(arr.dtype, np.integer):
        if arr.dtype == np.uint16 and int(arr.max()) > 255:
            work = (arr >> 8).astype(np.uint8)
        else:
            work = np.clip(arr, 0, 255).astype(np.uint8)
    else:
        return None

    if work.ndim == 2:
        work = cv2.cvtColor(np.ascontiguousarray(work), cv2.COLOR_GRAY2RGB)
    elif work.shape[2] == 1:
        work = cv2.cvtColor(np.ascontiguousarray(work[:, :, 0]), cv2.COLOR_GRAY2RGB)
    elif work.shape[2] == 4:
        work = cv2.cvtColor(np.ascontiguousarray(work), cv2.COLOR_RGBA2RGB)
    elif not work.flags["C_CONTIGUOUS"]:
        work = np.ascontiguousarray(work)
    return work


def despeckle_preserving_strokes(rgb: np.ndarray) -> tuple[np.ndarray, bool]:
    """Remove dense 1-2 px toner speckles and interior 1 px salt holes.

    Returns ``(cleaned_rgb, changed)``. Clean and low-DPI non-speckled images
    are returned untouched so thin glyph counters do not fill in. Grayscale,
    RGBA, and numeric non-``uint8`` images are converted to 3-channel
    ``uint8`` RGB; invalid shapes/dtypes or tiny crops are returned unchanged.
    """

    import cv2
    import numpy as np

    work = _coerce_rgb_uint8(rgb)
    if work is None:
        return rgb, False
    gray = cv2.cvtColor(work, cv2.COLOR_RGB2GRAY)
    dark = (gray < 180).astype(np.uint8)
    # Require at least 250 speckles per megapixel (minimum 40 on tiny crops) so
    # clean/median-filtered sheets (~10-60/MP) are never touched.
    speckle_floor = max(40, round(gray.size * 0.00025))
    if cv2.countNonZero(dark) < speckle_floor:
        return work, False
    count, labels, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    if count <= 1:
        return work, False
    widths = stats[1:, cv2.CC_STAT_WIDTH]
    heights = stats[1:, cv2.CC_STAT_HEIGHT]
    tiny = np.where((widths <= 2) & (heights <= 2))[0] + 1
    if len(tiny) < speckle_floor:
        return work, False

    out = work.copy()
    lut = np.zeros(count, dtype=np.bool_)
    lut[tiny] = True
    speck = lut[labels]
    med5 = cv2.medianBlur(work, 5)
    out[speck] = med5[speck]
    changed = bool(np.any(out[speck] != work[speck]))

    gray2 = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
    kernel = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], dtype=np.uint8)
    dark_nb = cv2.filter2D((gray2 < 160).astype(np.uint8), -1, kernel)
    salt = (gray2 > 220) & (dark_nb >= 6)
    if np.any(salt):
        med3 = cv2.medianBlur(out, 3)
        if np.any(med3[salt] != out[salt]):
            out[salt] = med3[salt]
            changed = True
    if not changed:
        return work, False
    return out, True


def denoise(image: Image.Image, *, preserve_thin_strokes: bool = False) -> Image.Image:
    """Remove scan noise.

    Standard sheets keep the 3x3 median filter. Large-format sheets (ANSI
    C/D/E panel layouts) carry 1-2 px text strokes at 100-200 dpi that a full
    3x3 median erases, so ``preserve_thin_strokes=True`` only replaces isolated
    dark speckle dots (and interior 1-pixel salt holes) when speckle noise is
    present.
    """

    import cv2
    import numpy as np

    rgb = np.asarray(image if image.mode == "RGB" else image.convert("RGB"), dtype=np.uint8)
    if not preserve_thin_strokes:
        return Image.fromarray(cv2.medianBlur(rgb, 3))

    cleaned, _changed = despeckle_preserving_strokes(rgb)
    return Image.fromarray(cleaned)


_QUARTER_TRANSPOSE = {
    1: Image.Transpose.ROTATE_270,
    2: Image.Transpose.ROTATE_180,
    3: Image.Transpose.ROTATE_90,
}


def _apply_quarter_turns(image: Image.Image, quarter: int) -> tuple[Image.Image, int]:
    """Apply ``quarter`` 90-degree clockwise (270-degree CCW) turns to ``image``.

    Matches the quarter-turn convention used by ``_text_scores``,
    ``_glyph_quarter``, ``_title_orientations``, and ``_ink_rotate`` (each
    step is ``Image.Transpose.ROTATE_270``).
    """

    turns = int(quarter) % 4
    transpose = _QUARTER_TRANSPOSE.get(turns)
    if transpose is None:
        return image, 0
    return image.transpose(transpose), turns


def _settle_opposite_near_tie(
    scores: list[float],
    glyph: int | None,
    quarter: int | None,
    image: Image.Image,
) -> int | None:
    """Break a 180° coin flip with the title block when letter shape is absent.

    Electrical OCR reads a line and its reverse, so the two weak quarters
    often differ by only a little. The weak-side compass then turns an
    upright ladder over, or picks the upside-down end of a 90° page. Bottom
    ink is the title block. It may choose only the upright end of the axis
    that actually read.
    """

    if quarter not in {0, 1, 2, 3} or glyph in {0, 1, 2, 3} or len(scores) != 4:
        return quarter
    values = [float(score) for score in scores]
    strongest = max(values)
    if strongest < 80.0:
        return quarter
    weakest = min(values)
    if weakest / strongest < 0.36:
        return quarter
    weak_at = values.index(weakest)
    opposite = values[(weak_at + 2) % 4]
    if opposite <= 0.0 or weakest / opposite <= 0.80:
        return quarter
    upright_max = max(values[0], values[2])
    side_max = max(values[1], values[3])
    dominant = (0, 2) if upright_max >= side_max else (1, 3)
    _image, ink_q = _ink_rotate(image)
    if ink_q in dominant and values[ink_q] >= 80.0:
        return ink_q
    return quarter


def auto_rotate(image: Image.Image, *, large_format: bool | None = None) -> tuple[Image.Image, int]:
    """Put the page upright. Returns quarter turns applied (each is 90° CCW).

    Tag scores decide when they can. Electrical OCR transcribes a line in
    either direction, and a rotated copy carries that score vector around
    with it, so the choice is a ratio between the four quarters, not a fixed
    cutoff. Letter shape only splits a tie that the ratios leave open. A
    ruled title band is used when there is no tag score. The page stays as
    scanned when none of those is decisive.
    """

    import numpy as np

    if large_format is None:
        raw_dpi = image.info.get("dpi")
        dpi_tuple = raw_dpi if isinstance(raw_dpi, tuple) and len(raw_dpi) == 2 else None
        large_format = _is_large_format_sheet(image, dpi_tuple)
    # Remove toner speckles on a temporary probe so orientation OCR does not
    # drop below threshold while keeping the returned image un-filtered until
    # prepare_scan extracts sharp/clean images.
    cleaned_rgb, speckled = despeckle_preserving_strokes(np.asarray(image.convert("RGB"), dtype=np.uint8))
    probe_source = Image.fromarray(cleaned_rgb) if speckled else image
    # Tags decide before a title-band guess, including on a line drawing
    # whose BOX thumbnail looks blank.
    scores = _text_scores(probe_source, horizontal_only=True) if large_format else _text_scores(probe_source)
    glyph = _glyph_quarter(probe_source)
    quarter = _settle_opposite_near_tie(scores, glyph, choose_quarter(scores, glyph), probe_source)
    if len(scores) == 4 and quarter in {0, 1, 2, 3}:
        # Electrical OCR enables 180-degree textline flipping by default, so
        # upright and upside-down quarters can tie once vertical boxes are
        # filtered out. Probe just the two opposite quarters strictly upright
        # (no 180-degree flip) to pick the true upright orientation.
        opposite = (quarter + 2) % 4
        if scores[opposite] >= 80.0 or glyph == opposite:
            settled = _settle_upright_opposite(probe_source, quarter, opposite)
            if settled is not None:
                quarter = settled
            elif large_format and glyph in {quarter, opposite} and scores[opposite] >= scores[quarter] * 0.80:
                quarter = glyph
    if quarter is None and large_format and max(probe_source.size) > 2600:
        # On a large D-size sheet (skewed, speckled, or 1-bit fax), shrinking
        # to 2400 px can collapse small text below OCR height. Retry once on
        # a deskewed 3600 px probe before falling back to border ink heuristics.
        probe_img, _ = deskew(probe_source)
        retry_scores = _text_scores(probe_img, target_long=3600, horizontal_only=True)
        quarter = _settle_opposite_near_tie(
            retry_scores, glyph, choose_quarter(retry_scores, glyph), probe_img
        )
    if quarter is not None:
        return _apply_quarter_turns(image, quarter)
    titled = _decisive_title(probe_source)
    if titled is not None:
        return _apply_quarter_turns(image, titled[1])
    degrees, confidence = _osd_reading(probe_source)
    if confidence >= 4.0 and degrees in {90, 180, 270}:
        return _turn_clockwise(image, degrees)
    if confidence >= 4.0 and degrees == 0:
        return image, 0
    _, ink_q = _ink_rotate(probe_source)
    return _apply_quarter_turns(image, ink_q)


def _title_orientations(image: Image.Image) -> list[tuple[Image.Image, float]]:
    """Each quarter turn and how much longer the bottom rule is than the top."""

    found: list[tuple[Image.Image, float]] = []
    current = image
    for quarter in range(4):
        if quarter:
            current = current.transpose(Image.Transpose.ROTATE_270)
        found.append((current, _title_line_score(current)))
    return found


def _decisive_title(image: Image.Image) -> tuple[Image.Image, int] | None:
    """The turn that puts a sheet-wide rule on the bottom, when one exists."""

    ranked = _title_orientations(image)
    scores = [score for _turned, score in ranked]
    best_q = max(range(4), key=lambda index: scores[index])
    best = scores[best_q]
    second = max(score for index, score in enumerate(scores) if index != best_q)
    if best >= 0.45 and best >= second + 0.25:
        return ranked[best_q][0], best_q
    return None


def _ink_rotate(image: Image.Image) -> tuple[Image.Image, int]:
    """A solid title band at the bottom beats the same band on another edge.

    Used when no sheet-wide rule is decisive. A corner title block still has
    more ink on the bottom than on the top.
    """

    original = _bottom_ink(image)
    best_img = image
    best_q = 0
    best_score = original
    current = image
    for quarter in range(1, 4):
        current = current.transpose(Image.Transpose.ROTATE_270)
        score = _bottom_ink(current)
        if score > best_score:
            best_score = score
            best_img = current
            best_q = quarter
    if best_score > original + 0.008:
        return best_img, best_q
    return image, 0


def _title_line_score(image: Image.Image) -> float:
    """Longest horizontal rule in the bottom band, minus the same in the top.

    A filled pixel count treats a rotated title edge as a title band. A rule
    has to cross the page, so a 90° turn scores near zero and 180° does not.
    """

    probe = _binary_probe(image, 420)
    width, height = probe.size
    if width < 8 or height < 8:
        return 0.0
    pix = probe.tobytes()

    def longest(y0: int, y1: int) -> float:
        best = 0
        start = max(0, y0)
        stop = min(height, max(start + 1, y1))
        for y in range(start, stop):
            run = 0
            row = pix[y * width : (y + 1) * width]
            for value in row:
                if value < 128:
                    run += 1
                    if run > best:
                        best = run
                else:
                    run = 0
        return best / float(width)

    top = longest(int(height * 0.02), int(height * 0.16))
    bottom = longest(int(height * 0.80), int(height * 0.98))
    return bottom - top


def _turn_clockwise(image: Image.Image, degrees: int) -> tuple[Image.Image, int]:
    """Clockwise correction, reported as CCW quarter-turns so callers stay consistent."""

    quarters = {90: 3, 180: 2, 270: 1}.get(int(degrees) % 360, 0)
    return _apply_quarter_turns(image, quarters)


_TITLE_WORD = re.compile(
    r"^(?:MOTOR|STARTERS?|ELEMENTARY|DIAGRAM|SHEET|JOB|DATE|DRAWN|POWER|CONTROL|"
    r"WIRE|TITLE|REV|CONTACTOR|OVERLOAD|NEMA|ANSI|IEC|TERMINAL|PANEL|LAYOUT)$"
)
_TAG_LIKE = re.compile(r"^(?:[A-Z]{1,4}\d{1,4}[A-Z]?|\d{1,4}[A-Z]{1,4}(?:-[A-Z0-9]{1,4})?)$")


def _osd_reading(image: Image.Image) -> tuple[int | None, float]:
    """Tesseract OSD. Confidence 0 when the electrical reader is in use, the binary is missing, or the page is blank."""

    from panelcad.ocr.dispatch import tesseract_required

    if not tesseract_required():
        return None, 0.0
    try:
        import pytesseract

        from panelcad.importer.raster import configure_tesseract

        configure_tesseract()
    except ImportError:
        return None, 0.0
    probe = image.convert("L")
    probe.thumbnail((1000, 1000), Image.Resampling.BOX)
    try:
        raw = str(pytesseract.image_to_osd(probe, config="--psm 0") or "")
    except Exception:
        return None, 0.0
    rotate_match = re.search(r"Rotate:\s*(\d+)", raw)
    conf_match = re.search(r"Orientation confidence:\s*([0-9.]+)", raw)
    if not rotate_match or not conf_match:
        return None, 0.0
    try:
        rotate = int(rotate_match.group(1))
        confidence = float(conf_match.group(1))
    except ValueError:
        return None, 0.0
    if rotate not in {0, 90, 180, 270}:
        return None, 0.0
    return rotate, confidence


def _text_scores(
    image: Image.Image,
    *,
    target_long: int = 2400,
    horizontal_only: bool = False,
) -> list[float]:
    from panelcad.ocr.dispatch import active_backend

    electrical = active_backend() == "electrical"
    pytesseract = None
    if not electrical:
        try:
            import pytesseract

            from panelcad.importer.raster import configure_tesseract

            configure_tesseract()
        except ImportError:
            return []
    probe = image if image.mode == "L" else image.convert("L")
    long_side = max(probe.size)
    if long_side >= 800 and abs(long_side - target_long) > 1:
        scale = float(target_long) / float(long_side)
        probe = probe.resize(
            (max(1, int(round(probe.width * scale))), max(1, int(round(probe.height * scale)))),
            Image.Resampling.LANCZOS,
        )
    scores: list[float] = []
    current = probe
    for quarter in range(4):
        if quarter:
            current = current.transpose(Image.Transpose.ROTATE_270)
        scores.append(
            _text_score(
                current,
                pytesseract,
                target_long=target_long,
                horizontal_only=horizontal_only,
            )
        )
    return scores


def _axis_tied(left: float, right: float) -> bool:
    """Opposite quarters within 1.5% are one reading, not two directions.

    Which of the two is listed first is not a direction. A wider gap, such as
    the short scan whose weak pair differs by about 2.4%, is a real minimum.
    """

    higher = max(left, right)
    if higher <= 0.0:
        return True
    return abs(left - right) <= higher * 0.015


def choose_quarter(scores: list[float], glyph: int | None) -> int | None:
    """Pick how many CCW quarter turns put the page upright.

    The four scores rotate with the page. Comparing them to a fixed cutoff
    treats an upright sheet that also reads upside down the same as a sheet
    whose best quarter is a real 90° turn. The decision uses the shape of
    the four scores:

    - Opposite quarters within 1.5% are tied. The index of the first weak
      score is then just list order, so letter shape breaks the tie. With
      no letter shape, an upright read that ties its reverse stays upright.
    - One quarter that scores at least twice the stronger quarter on the
      other axis is the only direction the page read. Letter shape does not
      override that. A lead whose runner-up is still on the other axis is
      not this case.
    - When every quarter read and one is distinctly weak, that quarter sits
      one turn clockwise of upright.
    - Otherwise letter shape splits what is left, and only when that quarter
      scored. With no letter signal, a page that already reads upright is
      not turned over just because the upside-down pass scored more.

    None means there is no tag score. The title band decides those pages.
    """

    if len(scores) != 4:
        return None
    values = [float(score) for score in scores]
    strongest = max(values)
    if strongest < 80.0:
        return None
    # No letter shape, and only the upright pair reads. The side quarters
    # scored nothing. A near tie follows the higher score. A larger
    # upside-down lead stays put. A page that still reads on a side is not
    # this case: that vector belongs to the ratio rules below.
    if (
        glyph not in {0, 1, 2, 3}
        and values[0] >= 80.0
        and values[2] >= 80.0
        and max(values[1], values[3]) < 80.0
    ):
        higher = 0 if values[0] >= values[2] else 2
        lower = 2 if higher == 0 else 0
        if values[higher] <= values[lower] * 1.05:
            return higher
        return 0
    # 0 against 180, and 90 against 270. A tie on both axes has no weakest
    # index. Letter shape, not argmin order, chooses.
    if _axis_tied(values[0], values[2]) and _axis_tied(values[1], values[3]):
        if glyph in {0, 1, 2, 3} and values[glyph] >= 80.0:
            return glyph
        if values[0] >= 80.0:
            return 0
    upright_pair = 0 if values[0] >= values[2] else 2
    side_pair = 1 if values[1] >= values[3] else 3
    if values[upright_pair] >= values[side_pair]:
        winner, other = upright_pair, side_pair
    else:
        winner, other = side_pair, upright_pair
    # Twice the stronger quarter on the other axis. The page read in one
    # direction, so letter shape does not override that quarter. A lead
    # whose runner-up is still on the other axis stays under this bar.
    if values[other] <= 0.0 or values[winner] >= values[other] * 2.0:
        return winner
    # When both quarters on glyph's axis beat both perpendicular quarters and
    # glyph itself achieves the strongest text score (including an exact tie
    # with its opposite), both text axis and letter shape confirm glyph; do not
    # flip 180° on a minor dip between the two weaker side quarters.
    if glyph in {0, 1, 2, 3} and values[glyph] >= strongest:
        opposite = (glyph + 2) % 4
        if min(values[glyph], values[opposite]) > max(
            values[(glyph + 1) % 4],
            values[(glyph + 3) % 4],
        ):
            return glyph
    weakest = min(values)
    # All four quarters read, and the low one is not a tie. It sits one
    # turn clockwise of upright.
    if weakest / strongest >= 0.36:
        return (values.index(weakest) + 1) % 4
    if glyph in {0, 1, 2, 3} and values[glyph] >= 80.0:
        return glyph
    if values[0] >= 80.0 and values[2] >= 80.0 and max(values[1], values[3]) < min(values[0], values[2]):
        higher = 0 if values[0] >= values[2] else 2
        lower = 2 if higher == 0 else 0
        if values[higher] <= values[lower] * 1.05:
            return higher
        return 0
    return values.index(strongest)


def _glyph_quarter(image: Image.Image) -> int | None:
    """Quarter turn that puts the heavy top of a capital letter on top.

    None when the page has no lettering, so a blank test page still follows
    the tag scores.
    """

    scale = 900.0 / float(max(image.size))
    gray = image if image.mode == "L" else image.convert("L")
    probe = gray.resize(
        (max(1, int(gray.width * scale)), max(1, int(gray.height * scale)))
    )
    scores: list[int] = []
    current = probe
    for quarter in range(4):
        if quarter:
            current = current.transpose(Image.Transpose.ROTATE_270)
        scores.append(_glyph_balance(current, pre_scaled=True))
    best_q = max(range(4), key=lambda index: scores[index])
    best = scores[best_q]
    second = max(score for index, score in enumerate(scores) if index != best_q)
    if best < 40 or best < second + 40:
        return None
    return best_q


def _glyph_balance(image: Image.Image, *, pre_scaled: bool = False) -> int:
    """Ink in the top third of each letter band, minus the bottom third."""

    import numpy as np

    if pre_scaled:
        probe = image if image.mode == "L" else image.convert("L")
    else:
        scale = 900.0 / float(max(image.size))
        gray = image if image.mode == "L" else image.convert("L")
        probe = gray.resize(
            (max(1, int(gray.width * scale)), max(1, int(gray.height * scale)))
        )
    arr = np.asarray(probe)
    ink = arr < 160
    if int(ink.sum()) < 200:
        # Faded prints can keep all strokes above 160; fall back to a contrast
        # threshold relative to the darkest stroke on the page.
        darkest = int(arr.min())
        if darkest < 220:
            ink = arr < min(225, int(darkest + (255 - darkest) * 0.45))
    height, width = ink.shape
    row = ink.sum(axis=1)
    rule = row > width * 0.35
    ink = ink.copy()
    ink[rule] = False
    row = ink.sum(axis=1)
    ys = np.where((row > 6) & (row < width * 0.55))[0]
    if len(ys) < 3:
        return 0
    bands: list[tuple[int, int]] = []
    start = prev = int(ys[0])
    for y in list(ys[1:]) + [10**9]:
        y = int(y)
        if y > prev + 2:
            bands.append((start, prev))
            start = y
        prev = y
    total = 0
    for top_y, bot_y in bands:
        span = bot_y - top_y + 1
        if span < 8 or span > int(height * 0.12):
            continue
        sl = ink[top_y : bot_y + 1]
        if int(sl.sum()) < 30:
            continue
        third = max(1, span // 3)
        top_ink = int(sl[:third].sum())
        bot_ink = int(sl[span - third :].sum())
        total += top_ink - bot_ink
    return total


def _settle_upright_opposite(
    image: Image.Image,
    quarter: int,
    opposite: int,
    *,
    target_long: int = 2400,
) -> int | None:
    """Break a 180-degree near-tie under electrical OCR by disabling 180-degree textline flips."""

    from panelcad.ocr.dispatch import active_backend

    if active_backend() != "electrical":
        return None
    cur_img, _ = _apply_quarter_turns(image, quarter)
    opp_img, _ = _apply_quarter_turns(image, opposite)
    u_cur = _text_score(cur_img, None, target_long=target_long, horizontal_only=True, upright=True)
    u_opp = _text_score(opp_img, None, target_long=target_long, horizontal_only=True, upright=True)
    if u_opp >= max(80.0, u_cur * 1.25):
        return opposite
    if u_cur >= max(80.0, u_opp * 1.25):
        return quarter
    return None


def _text_score(
    image: Image.Image,
    pytesseract: object,
    *,
    target_long: int = 2400,
    horizontal_only: bool = False,
    upright: bool = False,
) -> float:
    """Score tags and title words on a probe large enough to read a line drawing.

    An 800 px thumbnail of a wide sheet scores nothing, so a top rule would
    decide the rotation. The long side stays near ``target_long`` px.
    """

    probe = image if image.mode == "L" else image.convert("L")
    long_side = max(probe.size)
    # Shrink a large sheet, and enlarge a small scan, so tags stay readable.
    if long_side >= 800 and abs(long_side - target_long) > 1:
        scale = float(target_long) / float(long_side)
        probe = probe.resize(
            (max(1, int(round(probe.width * scale))), max(1, int(round(probe.height * scale)))),
            Image.Resampling.LANCZOS,
        )
    try:
        from panelcad.ocr.dispatch import active_backend, image_to_data

        is_electrical = active_backend() == "electrical" or pytesseract is None
        if is_electrical:
            data = image_to_data(probe, config="--psm 11", upright=upright)
        else:
            data = pytesseract.image_to_data(probe, output_type=pytesseract.Output.DICT, config="--psm 11")
    except Exception:
        from .preprocess import fallback_probe_text_score

        return fallback_probe_text_score(probe, _TAG_LIKE, _TITLE_WORD)
    total = 0.0
    widths = data.get("width") or []
    heights = data.get("height") or []
    for index, (raw, conf) in enumerate(zip(data.get("text") or [], data.get("conf") or [])):
        text = str(raw or "").strip().upper()
        try:
            confidence = float(conf)
        except (TypeError, ValueError):
            continue
        if confidence < 40 or not text:
            continue
        if "III" in text:
            # Parallel symbol or conductor strokes misread by glyph matching
            # (e.g. "4III") are not real device tags or title words.
            continue
        # Under electrical OCR, PP-OCR detects and rotates tall vertical boxes
        # 90 degrees so horizontal words on a sideways quarter still read at high
        # confidence. Ignore strongly vertical multi-character boxes so sideways
        # turns do not inflate the wrong orientation (and keep the tighter 1.2x
        # guard on large-format sheets with mixed horizontal/vertical labels).
        if (
            is_electrical
            and len(text) >= 2
            and index < len(widths)
            and index < len(heights)
        ):
            try:
                box_w = float(widths[index])
                box_h = float(heights[index])
            except (TypeError, ValueError):
                box_w = box_h = 0.0
            aspect_limit = 1.2 if horizontal_only else 1.4
            if box_w > 0 and box_h > box_w * aspect_limit:
                continue
        if _TAG_LIKE.match(text) or _TITLE_WORD.match(text):
            total += confidence
    return total


def _dark_fraction(image: Image.Image) -> float:
    import numpy as np

    probe = image.convert("L")
    probe.thumbnail((180, 180), Image.Resampling.BOX)
    arr = np.asarray(probe)
    if arr.size == 0:
        return 0.0
    return float(np.count_nonzero(arr < 128)) / float(arr.size)


def deskew(image: Image.Image, *, limit: float = 5.0, step: float = 0.5) -> tuple[Image.Image, float]:
    """Rotate by a small angle so ruled lines run horizontally. Angle is degrees CCW."""

    probe = _binary_probe(image, 520)
    best_angle = 0.0
    best_var = _row_variance(probe)
    angle = -limit
    while angle <= limit + 1e-6:
        if abs(angle) > 1e-6:
            trial = probe.rotate(angle, resample=Image.Resampling.NEAREST, expand=False, fillcolor=255)
            score = _row_variance(trial)
            if score > best_var * 1.04:
                best_var = score
                best_angle = angle
        angle += step
    if abs(best_angle) < 1e-6:
        return image.convert("RGB"), 0.0
    fixed = image.convert("RGB").rotate(
        best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=False,
        fillcolor=(255, 255, 255),
    )
    return fixed, best_angle


def degrade_scan(
    image: Image.Image,
    *,
    quarter_turns: int = 1,
    skew_deg: float = 1.7,
    jpeg_quality: int = 42,
    blur: float = 1.1,
    stain: bool = False,
    fold: bool = False,
) -> Image.Image:
    """Turn a clean render into a fake shop scan: rotate, skew, blur, noise, JPEG.

    A stain or fold is drawn on the upright page, in the drawing area, before the rotation.
    """

    image = image.convert("RGB")
    if stain:
        image = _coffee_stain(image)
    if fold:
        image = _fold_line(image)
    turns = quarter_turns % 4
    for _ in range(turns):
        image = image.transpose(Image.Transpose.ROTATE_270)
    if abs(skew_deg) > 0.05:
        image = image.rotate(skew_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255))
    if blur > 0.05:
        image = image.filter(ImageFilter.GaussianBlur(radius=blur))
    image = _speckle(image, amount=18 if not stain else 26)
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=jpeg_quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def _probe_cutoff(gray: Image.Image) -> int:
    """Ink cutoff for a BOX thumbnail, scaled to the page's paper-to-ink range.

    A fixed gray cut (200) keeps thick borders on a gray or faded scan while
    dropping thinner title-block rules whose BOX average lands just above 200.
    Scaling the drop below paper to the page's own contrast keeps thin rules
    visible across crisp, soft-antialiased, faded, and low-contrast prints.
    """

    hist = gray.histogram()
    total = sum(hist)
    if total <= 0:
        return 200

    def quantile_at(counts: list[int], target: int) -> int:
        acc = 0
        for level, count in enumerate(counts):
            acc += count
            if acc > target:
                return level
        return len(counts) - 1

    paper = quantile_at(hist, int(total * 0.90))
    ink_limit = max(0, paper - 25)
    ink_counts = hist[:ink_limit]
    ink_total = sum(ink_counts)
    if ink_total < 16:
        return min(200, max(40, paper - 15))
    # Cap at 0.2% of page pixels so a shaded panel backplate does not pull
    # ``dark`` off the actual ink strokes, while still skipping toner speckles.
    target = min(int(ink_total * 0.10), int(total * 0.002))
    dark = quantile_at(ink_counts, target)
    span = paper - dark
    if span < 20:
        return min(200, max(40, paper - 15))
    adaptive = int(round(paper - 0.22 * span))
    return max(40, min(paper - 12, adaptive))


def _binary_probe(image: Image.Image, width: int) -> Image.Image:
    gray = image.convert("L")
    cutoff = _probe_cutoff(gray)
    gray.thumbnail((width, width), Image.Resampling.BOX)
    return gray.point(lambda value, cut=cutoff: 0 if value < cut else 255)


def _bottom_ink(image: Image.Image) -> float:
    """Ink in the bottom title-block band minus ink along the top margin.

    The probe is binarized, so a thin rule counts. A BOX thumbnail does not.
    """

    import numpy as np

    probe = _binary_probe(image, 420)
    arr = np.asarray(probe)
    height, width = arr.shape[:2]

    def band(y0: int, y1: int) -> float:
        a = max(0, y0)
        b = min(height, y1)
        if b <= a or width <= 0:
            return 0.0
        sl = arr[a:b]
        return float(np.count_nonzero(sl < 128)) / float(sl.size)

    top = band(int(height * 0.02), int(height * 0.14))
    bottom = band(int(height * 0.82), int(height * 0.98))
    return bottom - top


def _row_variance(image: Image.Image) -> float:
    import numpy as np

    arr = np.asarray(image)
    if arr.ndim < 2 or arr.shape[0] < 4 or arr.shape[1] < 4:
        return 0.0
    rows = np.count_nonzero(arr < 128, axis=1).astype(np.float64)
    return float(np.var(rows))


def _speckle(image: Image.Image, *, amount: int) -> Image.Image:
    import random

    out = image.copy()
    pix = out.load()
    width, height = out.size
    rnd = random.Random(7)
    step = 3
    for y in range(0, height, step):
        for x in range(0, width, step):
            red, green, blue = pix[x, y]
            delta = rnd.randint(-amount, amount)
            pix[x, y] = (_clamp(red + delta), _clamp(green + delta), _clamp(blue + delta))
    return out


def _clamp(value: int) -> int:
    return 0 if value < 0 else 255 if value > 255 else value


def _coffee_stain(image: Image.Image) -> Image.Image:
    """A brown ring in the upper-middle of the sheet, clear of the title block."""

    from PIL import ImageDraw

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = image.size
    cx, cy = int(width * 0.62), int(height * 0.38)
    radius = int(min(width, height) * 0.08)
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    draw.ellipse(box, fill=(92, 52, 24, 70))
    inner = int(radius * 0.55)
    draw.ellipse((cx - inner, cy - inner, cx + inner, cy + inner), fill=(255, 255, 255, 0))
    stained = Image.alpha_composite(image.convert("RGBA"), overlay)
    return stained.convert("RGB")


def _fold_line(image: Image.Image) -> Image.Image:
    """A vertical crease through the drawing, stopping above the title band."""

    from PIL import ImageDraw

    out = image.convert("RGB")
    draw = ImageDraw.Draw(out)
    width, height = out.size
    x = int(width * 0.46)
    y0 = int(height * 0.12)
    y1 = int(height * 0.72)
    draw.line((x, y0, x, y1), fill=(186, 176, 160), width=max(2, width // 400))
    return out
