"""On-device OCR backends for scan import and as-built reconstruct.

``electrical`` is the default reader for shop drawings. ``tesseract`` is the
fallback when that engine cannot load and a binary is already present.
Neither backend calls a cloud service. Select one with
``PANELCAD_OCR_BACKEND`` or ``panelcad import --ocr-backend``.
"""

from panelcad.ocr.backend import active_backend, ocr_scope
from panelcad.ocr.capture import (
    CaptureReadResult,
    CaptureSpan,
    DeskewInfo,
    read_capture_page,
    read_photo_crop,
    to_ocr_spans,
)
from panelcad.ocr.dispatch import get_engine, image_to_data, image_to_string
from panelcad.ocr.types import OcrSpan

__all__ = [
    "CaptureReadResult",
    "CaptureSpan",
    "DeskewInfo",
    "OcrSpan",
    "active_backend",
    "get_engine",
    "image_to_data",
    "image_to_string",
    "ocr_scope",
    "read_capture_page",
    "read_photo_crop",
    "to_ocr_spans",
]
