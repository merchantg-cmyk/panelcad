"""Capture-mode OCR bridge on top of ``panelcad.ocr.capture``.

Keeps Capture mode wired to ``read_capture_page``, ``read_photo_crop``, and
``to_ocr_spans`` without modifying ``panelcad.ocr`` or adding Qt imports to
core/importer modules. Default OCR backends (``electrical``, ``tesseract``) and
custom engines registered via ``register_ocr_engine`` continue working as
before.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from panelcad.ocr import (
    CaptureReadResult,
    CaptureSpan,
    OcrSpan,
    active_backend,
    get_engine,
    read_capture_page,
    read_photo_crop,
    to_ocr_spans,
)
from panelcad.ocr.backend import get_registered_factory
from panelcad.ocr.capture import (
    UNREADABLE,
    Backend,
    CropKind,
    ImageLike,
    PageKind,
    Rotation,
    classify_span_kind,
)


@dataclass(frozen=True)
class CaptureOcrRead:
    """Result of a Capture-mode OCR read alongside converted ``OcrSpan``s."""

    result: CaptureReadResult
    ocr_spans: tuple[OcrSpan, ...]
    rotation_counts: dict[int, int]
    unreadable_count: int

    def readable_text(self) -> str:
        """Space-joined readable span texts, ``'?'`` when all spans are unreadable, or ``''``."""

        if not self.result.spans:
            return ""
        readable = [span.text for span in self.result.spans if not span.unreadable and span.text.strip()]
        if readable:
            return " ".join(readable)
        return UNREADABLE

    def summary_text(self) -> str:
        """One-line summary including span count, rotation breakdown, and backend."""

        total = len(self.result.spans)
        rot_parts = [
            f"{deg}\u00b0: {count}"
            for deg, count in sorted(self.rotation_counts.items())
            if count > 0
        ]
        detail_parts = list(rot_parts)
        if self.unreadable_count:
            detail_parts.append(f"unreadable: {self.unreadable_count}")
        detail = f" ({', '.join(detail_parts)})" if detail_parts else ""
        return f"{total} span(s){detail} via {self.result.backend}"

    def to_review_items(
        self,
        *,
        page_id: str = "capture",
        source_path: str = "",
    ) -> list[dict[str, Any]]:
        """Format ``CaptureSpan`` entries as review items for ``ImportReviewPanel``."""

        items: list[dict[str, Any]] = []
        for idx, span in enumerate(self.result.spans):
            x0, y0, x1, y1 = span.bbox_px
            kind = str(span.kind or "text")
            items.append(
                {
                    "id": f"{page_id}-ocr-{idx}",
                    "kind": kind,
                    "text": "" if span.unreadable else span.text,
                    "confidence": float(span.confidence),
                    "status": "pending",
                    "unreadable": bool(span.unreadable),
                    "source": "ocr",
                    "page_id": page_id,
                    "tile_id": f"rot{span.rotation_deg}",
                    "crop": source_path,
                    "crop_box": [int(x0), int(y0), max(1, int(x1 - x0)), max(1, int(y1 - y0))],
                    "crop_span": [max(1, int(self.result.width)), max(1, int(self.result.height))],
                    "payload": {
                        "rotation_deg": int(span.rotation_deg),
                        "ocr_backend": self.result.backend,
                        "capture_kind": kind,
                        "bbox_px": list(span.bbox_px),
                        "needs_review": bool(span.unreadable or span.confidence < 0.75),
                    },
                }
            )
        return items


def _wrap_result(result: CaptureReadResult) -> CaptureOcrRead:
    ocr_spans = tuple(to_ocr_spans(result.spans))
    rot_counts: dict[int, int] = {0: 0, 90: 0, 180: 0, 270: 0}
    unreadable = 0
    for span in result.spans:
        rot_counts[int(span.rotation_deg)] = rot_counts.get(int(span.rotation_deg), 0) + 1
        if span.unreadable:
            unreadable += 1
    return CaptureOcrRead(
        result=result,
        ocr_spans=ocr_spans,
        rotation_counts=rot_counts,
        unreadable_count=unreadable,
    )


def _resolve_backend(backend: Backend | None) -> tuple[Backend, str | None]:
    if backend is not None:
        return backend, None
    chosen = active_backend()
    if get_registered_factory(chosen) is not None:
        return "auto", chosen
    if chosen == "tesseract":
        return "tesseract", None
    return "auto", None


def _load_rgb_array(image: ImageLike) -> np.ndarray:
    if isinstance(image, (str, Path)):
        with Image.open(image) as handle:
            return np.asarray(ImageOps.exif_transpose(handle).convert("RGB"))
    if isinstance(image, Image.Image):
        return np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
    arr = np.asarray(image)
    if arr.ndim == 2:
        return np.stack((arr, arr, arr), axis=-1)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        return np.ascontiguousarray(arr[:, :, :3])
    raise ValueError("image must be a path, PIL image, or HxW / HxWxC array")


def _custom_engine_result(
    image: ImageLike,
    engine_name: str,
    *,
    crop: bool,
    box: tuple[int, int, int, int] | None = None,
    crop_kind: CropKind | None = None,
    page_kind: PageKind | None = None,
    classify: bool = True,
    min_confidence: float = 0.5,
) -> CaptureReadResult:
    rgb = _load_rgb_array(image)
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    ox, oy = 0, 0
    work = rgb
    if box is not None:
        x0, y0, x1, y1 = (int(v) for v in box)
        x0, x1 = max(0, min(x0, x1)), min(width, max(x0, x1))
        y0, y1 = max(0, min(y0, y1)), min(height, max(y0, y1))
        ox, oy = x0, y0
        work = rgb[y0:y1, x0:x1]
    engine = get_engine(engine_name)
    raw_spans = engine.recognize(work, psm=7 if crop else 6, rotations=(0,)) if work.size else []
    converted: list[CaptureSpan] = []
    for span in raw_spans:
        x0 = max(0, min(width, ox + int(span.left)))
        y0 = max(0, min(height, oy + int(span.top)))
        x1 = max(x0 + 1, min(width, x0 + max(1, int(span.width))))
        y1 = max(y0 + 1, min(height, y0 + max(1, int(span.height))))
        conf = float(span.confidence)
        text = str(span.text or "").strip()
        if not text or conf < min_confidence:
            text = UNREADABLE
        rot = int(span.rotation) % 360
        if rot not in (0, 90, 180, 270):
            rot = 0
        kind = (
            classify_span_kind(text, page_kind=page_kind, crop_kind=crop_kind)
            if classify
            else None
        )
        converted.append(
            CaptureSpan(
                text=text,
                bbox_px=(x0, y0, x1, y1),
                confidence=conf,
                rotation_deg=rot,  # type: ignore[arg-type]
                kind=kind,
                source=str(span.source or engine_name),
                polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
            )
        )
    return CaptureReadResult(
        spans=tuple(converted),
        backend=engine_name,
        width=width,
        height=height,
    )


def capture_read_page(
    image: ImageLike,
    *,
    page_kind: PageKind = "auto",
    backend: Backend | None = None,
    classify: bool = True,
    deskew: bool = False,
    min_confidence: float = 0.5,
) -> CaptureOcrRead:
    """Read a full Capture source page via ``panelcad.ocr.read_capture_page`` + ``to_ocr_spans``."""

    resolved_backend, custom_name = _resolve_backend(backend)
    if custom_name is not None:
        result = _custom_engine_result(
            image,
            custom_name,
            crop=False,
            page_kind=page_kind,
            classify=classify,
            min_confidence=min_confidence,
        )
        return _wrap_result(result)
    result = read_capture_page(
        image,
        page_kind=page_kind,
        backend=resolved_backend,
        classify=classify,
        deskew=deskew,
        min_confidence=min_confidence,
    )
    return _wrap_result(result)


def capture_read_crop(
    image: ImageLike,
    *,
    kind: CropKind = "auto",
    box: tuple[int, int, int, int] | None = None,
    deskew: bool = True,
    backend: Backend | None = None,
    min_confidence: float = 0.5,
    rotations: Sequence[Rotation] = (0, 90, 270, 180),
) -> CaptureOcrRead:
    """Read a Capture photo or review crop via ``panelcad.ocr.read_photo_crop`` + ``to_ocr_spans``."""

    resolved_backend, custom_name = _resolve_backend(backend)
    if custom_name is not None:
        result = _custom_engine_result(
            image,
            custom_name,
            crop=True,
            box=box,
            crop_kind=kind,
            classify=True,
            min_confidence=min_confidence,
        )
        return _wrap_result(result)
    result = read_photo_crop(
        image,
        kind=kind,
        deskew=deskew,
        box=box,
        backend=resolved_backend,
        min_confidence=min_confidence,
        rotations=rotations,
    )
    return _wrap_result(result)
