"""Capture-mode OCR contract, unreadable fallback, rotation, and ppocr fixes.

These tests do not need the shipped ONNX weights. Page and crop readers are
mocked at the ``ppocr`` boundary so the suite stays offline.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from panelcad.ocr import (
    CaptureReadResult,
    CaptureSpan,
    OcrSpan,
    get_engine,
    image_to_data,
    image_to_string,
    read_capture_page,
    read_photo_crop,
    to_ocr_spans,
)
from panelcad.ocr.capture import UNREADABLE, _crop_space_spans, classify_span_kind
from panelcad.ocr.dispatch import get_engine as dispatch_get_engine
from panelcad.ocr.ppocr import (
    _MAX_FINE_CROPS,
    _fine_crops,
    _reorient_vertical_spans,
    _span_rotation,
    _spans,
    crop_canvas_transform,
)
from panelcad.ocr.types import OcrSpan as TypesOcrSpan


def _ink_crop(text: str = "K1", *, width: int = 120, height: int = 48) -> np.ndarray:
    image = np.full((height, width, 3), 255, np.uint8)
    cv2.putText(image, text, (8, height - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    return image


def _ocr(text: str, *, left: int = 8, top: int = 8, width: int = 40, height: int = 18, conf: float = 0.96, rotation: int = 0) -> OcrSpan:
    return OcrSpan(
        text=text,
        left=left,
        top=top,
        width=width,
        height=height,
        confidence=conf,
        rotation=rotation,
        source="electrical",
    )


def test_capture_span_contract() -> None:
    span = CaptureSpan(
        text="QS1",
        bbox_px=(10, 20, 40, 36),
        confidence=0.91,
        rotation_deg=90,
        kind="device_tag",
        source="electrical",
        polygon=((10, 20), (40, 20), (40, 36), (10, 36)),
    )
    assert span.unreadable is False
    assert span.rotation_deg in {0, 90, 180, 270}
    assert span.kind == "device_tag"
    unread = CaptureSpan(text=UNREADABLE, bbox_px=(0, 0, 8, 8), confidence=0.1)
    assert unread.unreadable is True
    result = CaptureReadResult(spans=(span,), backend="electrical", width=100, height=80)
    assert result.deskew.applied is False
    assert result.spans[0].bbox_px == (10, 20, 40, 36)


def test_unreadable_ink_returns_question_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = _ink_crop("??")

    def fake_crop(_image, **_kwargs):
        return [_ocr("TANIREH", conf=0.37)]

    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", fake_crop)
    result = read_photo_crop(crop, kind="wire_label", deskew=False, min_confidence=0.5)
    assert result.spans
    assert all(span.text == UNREADABLE for span in result.spans)
    assert all(span.unreadable for span in result.spans)
    assert all(span.confidence < 0.5 for span in result.spans)


def test_blank_crop_emits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    blank = np.full((40, 80, 3), 255, np.uint8)
    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", lambda *_a, **_k: [])
    result = read_photo_crop(blank, deskew=False)
    assert result.spans == ()


def test_noise_strokes_are_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = _ink_crop("-")
    monkeypatch.setattr(
        "panelcad.ocr.ppocr.read_crop",
        lambda *_a, **_k: [_ocr("-", conf=0.64), _ocr(".", conf=0.55, left=30)],
    )
    result = read_photo_crop(crop, deskew=False)
    assert result.spans
    assert all(span.text == UNREADABLE for span in result.spans)


def test_rotation_deg_propagates_from_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    page = np.full((200, 240, 3), 255, np.uint8)
    cv2.putText(page, "TB1", (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)

    def fake_print(_image, **_kwargs):
        return [
            _ocr("K1", rotation=0),
            _ocr("TB1", left=40, top=20, width=16, height=50, rotation=90),
            _ocr("107", left=80, rotation=0),
            _ocr("X1-1", left=120, top=20, width=14, height=48, rotation=270),
        ]

    monkeypatch.setattr("panelcad.ocr.ppocr.read_print", fake_print)
    result = read_capture_page(page, classify=True, deskew=False)
    by_text = {span.text: span.rotation_deg for span in result.spans}
    assert by_text["K1"] == 0
    assert by_text["TB1"] == 90
    assert by_text["107"] == 0
    assert by_text["X1-1"] == 270


def test_read_photo_crop_box_maps_back_to_full_image(monkeypatch: pytest.MonkeyPatch) -> None:
    photo = np.full((160, 200, 3), 240, np.uint8)
    photo[50:90, 40:110] = _ink_crop("10A", width=70, height=40)

    def fake_crop(image, **_kwargs):
        assert image.shape[0] == 40 and image.shape[1] == 70
        return [_ocr("10A", left=6, top=8, width=30, height=16)]

    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", fake_crop)
    result = read_photo_crop(photo, box=(40, 50, 110, 90), deskew=False, kind="nameplate")
    assert result.width == 200 and result.height == 160
    assert result.spans
    x0, y0, x1, y1 = result.spans[0].bbox_px
    assert x0 >= 40 and y0 >= 50
    assert x1 <= 110 and y1 <= 90
    assert result.spans[0].text == "10A"


def test_read_photo_crop_deskew_records_homography(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = np.full((80, 180, 3), 255, np.uint8)
    cv2.rectangle(crop, (20, 24), (160, 56), (0, 0, 0), 2)
    cv2.putText(crop, "M1", (70, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
    matrix = cv2.getRotationMatrix2D((90, 40), 8.0, 1.0)
    skewed = cv2.warpAffine(crop, matrix, (180, 80), borderValue=(255, 255, 255))
    monkeypatch.setattr(
        "panelcad.ocr.ppocr.read_crop",
        lambda *_a, **_k: [_ocr("M1", conf=0.93)],
    )
    result = read_photo_crop(skewed, deskew=True, kind="device_tag")
    assert result.spans[0].text == "M1"
    if result.deskew.applied:
        assert result.deskew.homography is not None
        assert abs(result.deskew.angle_deg) >= 0.4 or result.deskew.perspective


def test_enhancement_pass_runs_when_raw_read_is_weak(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = np.full((48, 120, 3), 90, np.uint8)
    cv2.putText(crop, "FU1", (10, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (110, 110, 110), 2)
    calls = {"n": 0}
    original = crop.copy()

    def fake_crop(image, **_kwargs):
        calls["n"] += 1
        if image.shape == original.shape and np.array_equal(image, original):
            return [_ocr("FUI", conf=0.41)]
        return [_ocr("FU1", conf=0.94)]

    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", fake_crop)
    result = read_photo_crop(crop, deskew=False, kind="device_tag", rotations=(0,))
    assert calls["n"] >= 2
    assert "enhancement_pass" in result.warnings
    assert any(span.text == "FU1" for span in result.spans)


def test_multi_rotation_selects_the_readable_orientation(monkeypatch: pytest.MonkeyPatch) -> None:
    upright = _ink_crop("W12", width=110, height=46)
    turned = cv2.rotate(upright, cv2.ROTATE_90_CLOCKWISE)

    def fake_crop(image, **_kwargs):
        if image.shape[1] >= image.shape[0]:
            return [_ocr("W12", conf=0.95)]
        return [_ocr("Z", conf=0.22)]

    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", fake_crop)
    result = read_photo_crop(turned, deskew=False, kind="wire_label", rotations=(0, 90, 270, 180))
    match = [span for span in result.spans if span.text == "W12"]
    assert match, [span.text for span in result.spans]
    assert match[0].rotation_deg == 90


def test_kind_classification_for_shop_tokens() -> None:
    assert classify_span_kind("104") == "wire_label"
    assert classify_span_kind("1B12") == "wire_label"
    assert classify_span_kind("1C3") == "wire_label"
    assert classify_span_kind("QS1") == "device_tag"
    assert classify_span_kind("QF1") == "device_tag"
    assert classify_span_kind("SB1") == "device_tag"
    assert classify_span_kind("HL3") == "device_tag"
    assert classify_span_kind("X1-3", page_kind="terminal") == "terminal_label"
    assert classify_span_kind("X1-3") == "terminal_label"
    assert classify_span_kind("700-HA32A1-3") == "part_number"
    assert classify_span_kind("120V AC") == "nameplate"
    assert classify_span_kind("SHEET") == "title"
    assert classify_span_kind("Allen-Bradley") == "text"


def test_read_photo_crop_sets_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = _ink_crop("QS1")
    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", lambda *_a, **_k: [_ocr("QS1")])
    result = read_photo_crop(crop, deskew=False, kind="auto")
    assert result.spans[0].kind == "device_tag"
    named = read_photo_crop(crop, deskew=False, kind="nameplate")
    assert named.spans[0].kind == "nameplate"


def test_read_capture_page_classifies_and_can_skip_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    page = np.full((180, 220, 3), 255, np.uint8)
    cv2.rectangle(page, (10, 10), (80, 40), (0, 0, 0), 1)
    monkeypatch.setattr(
        "panelcad.ocr.ppocr.read_print",
        lambda *_a, **_k: [_ocr("X1-2"), _ocr("201", left=90)],
    )
    classified = read_capture_page(page, page_kind="terminal", classify=True)
    kinds = {span.text: span.kind for span in classified.spans}
    assert kinds["X1-2"] == "terminal_label"
    assert kinds["201"] == "terminal_label"
    plain = read_capture_page(page, page_kind="terminal", classify=False)
    assert all(span.kind is None for span in plain.spans)


def test_to_ocr_spans_round_trip() -> None:
    spans = [
        CaptureSpan(text="K1", bbox_px=(4, 6, 24, 20), confidence=0.9, rotation_deg=0, source="electrical"),
        CaptureSpan(text="TB1", bbox_px=(30, 8, 44, 50), confidence=0.8, rotation_deg=270, source="electrical"),
    ]
    converted = to_ocr_spans(spans)
    assert converted[0] == TypesOcrSpan("K1", 4, 6, 20, 14, 0.9, 0, "electrical")
    assert converted[1].left == 30 and converted[1].width == 14
    assert converted[1].rotation == 270
    assert converted[1].height == 42


def test_backward_compatible_ocr_exports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PANELCAD_OCR_BACKEND", raising=False)
    assert get_engine is dispatch_get_engine
    assert get_engine().name == "electrical"
    assert OcrSpan is TypesOcrSpan
    sample = _ink_crop("TB1")
    data = image_to_data(sample, config="--psm 7")
    for key in ("text", "conf", "left", "top", "width", "height"):
        assert key in data
    assert isinstance(image_to_string(sample, config="--psm 8"), str)
    span = OcrSpan("K1", 1, 2, 3, 4, 0.5)
    assert span.as_dict()["rotation"] == 0


def test_ppocr_spans_report_orientation_classes() -> None:
    page = {
        "rec_texts": ["K1", "TB1", "107", "X1-1"],
        "rec_scores": [0.9, 0.9, 0.9, 0.9],
        "rec_polys": [
            [[10, 10], [40, 10], [40, 24], [10, 24]],
            [[50, 10], [64, 10], [64, 60], [50, 60]],
            [[80, 10], [110, 10], [110, 24], [80, 24]],
            [[130, 10], [144, 10], [144, 58], [130, 58]],
        ],
        "dt_polys": [
            [[10, 10], [40, 10], [40, 24], [10, 24]],
            [[50, 10], [64, 10], [64, 60], [50, 60]],
            [[80, 10], [110, 10], [110, 24], [80, 24]],
            [[130, 10], [144, 10], [144, 58], [130, 58]],
        ],
        "textline_orientation_angles": [0, 0, 1, 1],
    }
    spans = _spans([page])
    by_text = {span.text: span.rotation for span in spans}
    assert by_text["K1"] == 0
    assert by_text["TB1"] == 90
    assert by_text["107"] == 0
    assert by_text["X1-1"] == 270


def test_span_rotation_matches_dropped_detection_polygons() -> None:
    rec_poly = [[50, 10], [64, 10], [64, 60], [50, 60]]
    dt_polys = [
        [[10, 10], [40, 10], [40, 24], [10, 24]],
        rec_poly,
    ]
    rotation = _span_rotation(rec_poly, 14, 50, [0, 1], dt_polys, 0, 1, "X1-1")
    assert rotation == 270


def test_upright_narrow_and_single_char_spans_stay_rotation_zero() -> None:
    page = {
        "rec_texts": ["6", "3", "M", "T-TX", "X1-1"],
        "rec_scores": [0.95, 0.94, 0.93, 0.92, 0.91],
        "rec_polys": [
            [[10, 10], [18, 10], [18, 28], [10, 28]],
            [[24, 10], [32, 10], [32, 30], [24, 30]],
            [[38, 10], [48, 10], [48, 32], [38, 32]],
            [[54, 10], [90, 10], [90, 24], [54, 24]],
            [[100, 8], [114, 8], [114, 56], [100, 56]],
        ],
        "dt_polys": [
            [[10, 10], [18, 10], [18, 28], [10, 28]],
            [[24, 10], [32, 10], [32, 30], [24, 30]],
            [[38, 10], [48, 10], [48, 32], [38, 32]],
            [[54, 10], [90, 10], [90, 24], [54, 24]],
            [[100, 8], [114, 8], [114, 56], [100, 56]],
        ],
        "textline_orientation_angles": [1, 0, 1, 1, 1],
    }
    spans = _spans([page])
    by_text = {span.text: span.rotation for span in spans}
    assert by_text["6"] == 0
    assert by_text["3"] == 0
    assert by_text["M"] == 0
    assert by_text["T-TX"] == 0
    assert by_text["X1-1"] == 270


def test_wide_upright_text_ignores_noisy_textline_180() -> None:
    page = {
        "rec_texts": ["T-tX", "Z-TX", "7-TX", "90t", "X1-1"],
        "rec_scores": [0.71, 0.68, 0.66, 0.62, 0.88],
        "rec_polys": [
            [[10, 20], [48, 20], [48, 34], [10, 34]],
            [[56, 20], [94, 20], [94, 34], [56, 34]],
            [[102, 20], [140, 20], [140, 34], [102, 34]],
            [[148, 20], [180, 20], [180, 34], [148, 34]],
            [[188, 20], [230, 20], [230, 34], [188, 34]],
        ],
        "dt_polys": [
            [[10, 20], [48, 20], [48, 34], [10, 34]],
            [[56, 20], [94, 20], [94, 34], [56, 34]],
            [[102, 20], [140, 20], [140, 34], [102, 34]],
            [[148, 20], [180, 20], [180, 34], [148, 34]],
            [[188, 20], [230, 20], [230, 34], [188, 34]],
        ],
        "textline_orientation_angles": [1, 1, 1, 1, 1],
    }
    spans = _spans([page])
    assert spans
    assert all(span.rotation == 0 for span in spans)


def test_vertical_multichar_tags_at_1_8_aspect_report_270() -> None:
    texts = ["X1-1", "X1-2", "X1-3", "X1-4", "6", "3", "M"]
    polys = []
    for index, text in enumerate(texts):
        left = 10 + index * 20
        if len(text) <= 1:
            polys.append([[left, 10], [left + 8, 10], [left + 8, 28], [left, 28]])
        else:
            # ~1.8× taller than wide, the terminal/clean_300 aspect.
            polys.append([[left, 8], [left + 10, 8], [left + 10, 26], [left, 26]])
    page = {
        "rec_texts": texts,
        "rec_scores": [0.93] * len(texts),
        "rec_polys": polys,
        "dt_polys": polys,
        "textline_orientation_angles": [1, 1, 1, 1, 1, 0, 1],
    }
    spans = _spans([page])
    by_text = {span.text: span.rotation for span in spans}
    assert by_text["X1-1"] == 270
    assert by_text["X1-2"] == 270
    assert by_text["X1-3"] == 270
    assert by_text["X1-4"] == 270
    assert by_text["6"] == 0
    assert by_text["3"] == 0
    assert by_text["M"] == 0


def test_vertical_reread_is_not_capped_at_forty_boxes() -> None:
    class Reader:
        def __init__(self) -> None:
            self.calls = 0

        def predict(self, *_args, **_kwargs):
            self.calls += 1
            return [
                {
                    "rec_texts": ["TB1"],
                    "rec_scores": [0.91],
                    "rec_polys": [[[24, 24], [70, 24], [70, 40], [24, 40]]],
                    "textline_orientation_angles": [-1],
                }
            ]

    rgb = np.full((400, 200, 3), 255, np.uint8)
    spans = [
        OcrSpan("TB", 10, 8 + index * 8, 12, 40, 0.4, 0, "electrical")
        for index in range(45)
    ]
    # Keep more horizontal than vertical boxes so the sideways-page skip does not fire.
    spans.extend(
        OcrSpan("K1", 40, 10 + index * 6, 36, 12, 0.9, 0, "electrical")
        for index in range(50)
    )
    reader = Reader()
    out = _reorient_vertical_spans(reader, rgb, spans, max_boxes=None)
    assert reader.calls == 90
    assert len(out) == 95
    vertical = [span for span in out if span.height > span.width]
    assert len(vertical) == 45
    assert all(span.rotation in {90, 270} for span in vertical)
    assert all(span.text == "TB1" for span in vertical)


def test_default_fine_crops_match_main_budget() -> None:
    assert _MAX_FINE_CROPS == 2


def test_fine_crops_keep_300_dpi_glyph_heights() -> None:
    img = np.full((3300, 4200, 3), 255, np.uint8)
    for row in range(6):
        for col in range(12):
            x0 = 180 + col * 18
            y0 = 160 + row * 28
            cv2.rectangle(img, (x0, y0), (x0 + 6, y0 + 22), (0, 0, 0), -1)
    crops = _fine_crops(img, dense=True)
    assert len(crops) >= 1
    (_ox, _oy), enlarged, scale = crops[0]
    assert enlarged.size > 0 and scale > 1.0


def test_crop_canvas_transform_round_trip_for_three_short_side_bands() -> None:
    cases = (
        (12, 20, 4),   # short < 16
        (40, 80, 3),   # 16 <= short < 56
        (64, 120, 2),  # short >= 56
    )
    for height, width, expected_scale in cases:
        scale, pad = crop_canvas_transform(height, width)
        assert scale == expected_scale
        assert pad == 24
        crop = np.full((height, width, 3), 255, np.uint8)
        # Place the crop-space box near the far edge so the padded canvas
        # coordinates sit outside the crop and the mock-span guard does not fire.
        crop_left, crop_top, crop_w, crop_h = width - 12, height - 8, 10, 6
        canvas = OcrSpan(
            text="K1",
            left=pad + crop_left * scale,
            top=pad + crop_top * scale,
            width=crop_w * scale,
            height=crop_h * scale,
            confidence=0.9,
            rotation=0,
            source="electrical",
        )
        mapped = _crop_space_spans([canvas], crop)
        assert mapped[0].left == crop_left
        assert mapped[0].top == crop_top
        assert mapped[0].width == crop_w
        assert mapped[0].height == crop_h
        already = OcrSpan("K1", 2, 3, 10, 6, 0.9, 0, "electrical")
        assert _crop_space_spans([already], crop)[0] == already


def test_read_photo_crop_falls_back_when_ppocr_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    crop = _ink_crop("K1")
    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", lambda *_a, **_k: None)

    class Engine:
        name = "electrical"

        def available(self) -> bool:
            return True

        def recognize(self, image, **_kwargs):
            return [_ocr("K1")]

    monkeypatch.setattr("panelcad.ocr.dispatch.get_engine", lambda name=None: Engine())
    result = read_photo_crop(crop, deskew=False, backend="electrical", rotations=(0,))
    assert "ppocr_unavailable" in result.warnings
    assert result.backend == "electrical"
    assert any(span.text == "K1" for span in result.spans)


def test_path_and_pil_inputs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    crop = _ink_crop("CR12")
    path = tmp_path / "crop.png"
    Image.fromarray(crop).save(path)
    monkeypatch.setattr("panelcad.ocr.ppocr.read_crop", lambda *_a, **_k: [_ocr("CR12")])
    from_path = read_photo_crop(path, deskew=False)
    from_pil = read_photo_crop(Image.fromarray(crop), deskew=False)
    assert from_path.spans[0].text == "CR12"
    assert from_pil.spans[0].text == "CR12"
    assert from_path.width == crop.shape[1]
