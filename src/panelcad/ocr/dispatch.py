"""One entry point for the pytesseract calls the importer already makes.

The default backend is the local electrical engine. It returns Tesseract's
dictionary shape and does not open the Tesseract binary.
``PANELCAD_OCR_BACKEND=tesseract`` keeps the previous binary path, including
a monkeypatched ``pytesseract.image_to_data``.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from panelcad.ocr.backend import (
    active_backend,
    get_registered_factory,
    normalize_backend,
    register_ocr_engine,
    registered_ocr_engines,
    tesseract_required,
    unregister_ocr_engine,
)
from panelcad.ocr.electrical import ElectricalOcr
from panelcad.ocr.tesseract_engine import TesseractOcr, parse_tesseract_config
from panelcad.ocr.types import OcrEngine, OcrSpan

__all__ = [
    "get_engine",
    "image_to_data",
    "image_to_string",
    "register_ocr_engine",
    "registered_ocr_engines",
    "tesseract_required",
    "unregister_ocr_engine",
]

_DATA_KEYS = (
    "level",
    "page_num",
    "block_num",
    "par_num",
    "line_num",
    "word_num",
    "left",
    "top",
    "width",
    "height",
    "conf",
    "text",
)


def get_engine(name: str | None = None) -> OcrEngine:
    """The named backend, or the one selected for this call."""

    chosen = normalize_backend(name) if name is not None else active_backend()
    if chosen is None:
        chosen = active_backend()
    factory = get_registered_factory(chosen)
    if factory is not None:
        return factory()
    if chosen == "electrical":
        return ElectricalOcr()
    return TesseractOcr()


def image_to_data(
    image: np.ndarray | Image.Image,
    output_type: Any = None,
    config: str = "",
    **kwargs: Any,
) -> dict[str, list[Any]]:
    """Tesseract's DICT shape, from whichever backend is selected.

    ``output_type`` is accepted so call sites can keep passing
    ``pytesseract.Output.DICT``. Non-Tesseract backends always return a dict.
    """

    cfg = config or str(kwargs.pop("config", "") or "")
    upright = bool(kwargs.pop("upright", False))
    chosen = active_backend()
    factory = get_registered_factory(chosen)
    if factory is not None:
        return _spans_to_dict(_custom_spans(factory(), image, cfg))
    if not tesseract_required():
        return _electrical_dict(image, cfg, upright=upright)
    import pytesseract

    from panelcad.ocr.tesseract_runtime import configure_tesseract

    configure_tesseract()
    call: dict[str, Any] = {}
    if output_type is not None:
        call["output_type"] = output_type
    elif hasattr(pytesseract, "Output"):
        call["output_type"] = pytesseract.Output.DICT
    if cfg:
        call["config"] = cfg
    call.update(kwargs)
    return pytesseract.image_to_data(image, **call)


def image_to_string(
    image: np.ndarray | Image.Image,
    config: str = "",
    **kwargs: Any,
) -> str:
    """The words on ``image``, joined the way ``image_to_string`` joins them."""

    cfg = config or str(kwargs.pop("config", "") or "")
    chosen = active_backend()
    factory = get_registered_factory(chosen)
    if factory is not None:
        return _spans_to_string(_custom_spans(factory(), image, cfg), cfg)
    if not tesseract_required():
        return _electrical_string(image, cfg)
    import pytesseract

    from panelcad.ocr.tesseract_runtime import configure_tesseract

    configure_tesseract()
    if cfg:
        kwargs["config"] = cfg
    return str(pytesseract.image_to_string(image, **kwargs) or "")


def _spans_to_dict(spans: list[OcrSpan]) -> dict[str, list[Any]]:
    rows: dict[str, list[Any]] = {key: [] for key in _DATA_KEYS}
    for index, span in enumerate(spans, start=1):
        rows["level"].append(5)
        rows["page_num"].append(1)
        rows["block_num"].append(1)
        rows["par_num"].append(1)
        rows["line_num"].append(1)
        rows["word_num"].append(index)
        rows["left"].append(int(span.left))
        rows["top"].append(int(span.top))
        rows["width"].append(int(span.width))
        rows["height"].append(int(span.height))
        # Tesseract's conf is 0–100. Call sites compare against 45 and 60.
        rows["conf"].append(round(span.confidence * 100.0, 1))
        rows["text"].append(span.text)
    return rows


def _spans_to_string(spans: list[OcrSpan], config: str) -> str:
    psm, _whitelist = parse_tesseract_config(config)
    texts = [span.text for span in spans if span.text]
    if psm in {8, 10}:
        return "".join(texts)
    if psm in {7, 13}:
        return " ".join(texts)
    return "\n".join(texts)


def _custom_spans(
    engine: OcrEngine,
    image: np.ndarray | Image.Image,
    config: str,
) -> list[OcrSpan]:
    psm, whitelist = parse_tesseract_config(config)
    arr = np.asarray(image) if isinstance(image, Image.Image) else image
    rotations = _rotations_for(arr, psm)
    return list(engine.recognize(arr, psm=psm, whitelist=whitelist, rotations=rotations))


def _electrical_dict(
    image: np.ndarray | Image.Image,
    config: str,
    *,
    upright: bool = False,
) -> dict[str, list[Any]]:
    spans = _electrical_spans(image, config, upright=upright)
    return _spans_to_dict(spans)


def _electrical_string(image: np.ndarray | Image.Image, config: str) -> str:
    spans = _electrical_spans(image, config)
    return _spans_to_string(spans, config)


def _electrical_spans(
    image: np.ndarray | Image.Image,
    config: str,
    *,
    upright: bool = False,
) -> list[OcrSpan]:
    psm, whitelist = parse_tesseract_config(config)
    image = _page_canvas(image, psm)
    rotations = _rotations_for(image, psm)
    engine = ElectricalOcr()
    best: list[OcrSpan] = []
    best_score = -1.0
    for rotation in rotations:
        spans = engine.recognize(
            image,
            psm=psm,
            whitelist=whitelist,
            rotations=(rotation,),
            upright=upright and rotation == 0,
        )
        score = sum(span.confidence for span in spans)
        if score > best_score:
            best = spans
            best_score = score
    return _split_spaced_spans(best)


def _page_canvas(image: np.ndarray | Image.Image, psm: int) -> np.ndarray | Image.Image:
    """Give a wide gray title band to the print reader as RGB.

    The print reader does not accept a one-channel image, and it starts at
    900 px on the short side. A band that is already wide and shorter than
    that is padded with white on the far side. The words stay where they
    were. A small crop and a one-line tag stay with the glyph matcher.
    """

    if psm in {7, 8, 10, 13}:
        return image
    from panelcad.ocr.weights import weights_ready

    if not weights_ready():
        return image
    arr = np.asarray(image if not isinstance(image, Image.Image) else image)
    if arr.size == 0 or arr.ndim < 2:
        return image
    height, width = int(arr.shape[0]), int(arr.shape[1])
    if max(height, width) < 900 or min(height, width) >= 480:
        return image
    rgb = _rgb_array(image)
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    if min(height, width) >= 900:
        return rgb
    canvas = np.full((max(height, 900), max(width, 900), 3), 255, dtype=rgb.dtype)
    canvas[:height, :width] = rgb
    return canvas


def _rgb_array(image: np.ndarray | Image.Image) -> np.ndarray:
    if isinstance(image, Image.Image):
        return np.asarray(image.convert("RGB"))
    arr = np.asarray(image)
    if arr.ndim == 2:
        return np.stack((arr, arr, arr), axis=-1)
    if arr.ndim == 3 and arr.shape[2] == 4:
        return arr[:, :, :3]
    return arr


def _split_spaced_spans(spans: list[OcrSpan]) -> list[OcrSpan]:
    """One print-reader line is several title words. The sheet parser needs each word."""

    pieces: list[OcrSpan] = []
    for span in spans:
        parts = [part for part in span.text.split() if part]
        if len(parts) <= 1:
            pieces.append(span)
            continue
        total = sum(len(part) for part in parts) or 1
        left = span.left
        for part in parts:
            width = max(1, int(round(span.width * len(part) / total)))
            pieces.append(
                OcrSpan(
                    text=part,
                    left=left,
                    top=span.top,
                    width=width,
                    height=span.height,
                    confidence=span.confidence,
                    rotation=span.rotation,
                    source=span.source,
                )
            )
            left += width
    return pieces


def _rotations_for(image: np.ndarray | Image.Image, psm: int) -> tuple[int, ...]:
    """A tall single-line crop may be a vertical wire number. A page is not.

    The importer turns the whole sheet before the page pass. Searching four
    angles on every strip would also read symbol strokes as words. A crop that
    is already one line, and taller than it is wide, is the case worth turning.
    """

    if psm not in {7, 8, 10, 13}:
        return (0,)
    if isinstance(image, Image.Image):
        height, width = image.height, image.width
    else:
        height, width = int(image.shape[0]), int(image.shape[1])
    if height > width * 1.15:
        return (0, 90, 270)
    return (0,)
