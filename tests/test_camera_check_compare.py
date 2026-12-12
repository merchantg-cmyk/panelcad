"""Comparison, tolerance band, packed-row, and summary JSON tests for Camera Check."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from panelcad.camera_check.models import SUMMARY_SCHEMA
from panelcad.camera_check.service import run_camera_check
from panelcad.camera_check.source import StillImageSource
from panelcad.camera_check.spec import build_check_spec
from tests.camera_check_synth import build_synthetic_panel_session, render_synthetic_photo


def _by_ref(result_devices: list[Any]) -> dict[str, Any]:
    return {dev.ref: dev for dev in result_devices}


def _iter_strings(node: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(node, str):
        strings.append(node)
    elif isinstance(node, dict):
        for key, val in node.items():
            if isinstance(key, str):
                strings.append(key)
            strings.extend(_iter_strings(val))
    elif isinstance(node, (list, tuple)):
        for item in node:
            strings.extend(_iter_strings(item))
    return strings


@pytest.mark.parametrize(("stage", "seed"), [("before", 101), ("after", 102)])
def test_clean_panel_before_and_after_wiring(
    tmp_path: Path,
    stage: str,
    seed: int,
) -> None:
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1", stage=stage)
    photo_path = tmp_path / f"clean_{stage}.png"
    render_synthetic_photo(spec, photo_path, stage=stage, seed=seed)

    result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(photo_path),
        stage=stage,
    )

    assert result.registration.ok is True
    assert result.registration.method == "auto"
    assert result.verdict == "PASS"
    assert len(result.devices) == len(spec.devices)
    for dev in result.devices:
        assert dev.status == "OK"
        assert dev.offset_mm is not None
        assert dev.offset_mm < 0.5


@pytest.mark.parametrize(
    ("missing_ref", "seed"),
    [("T1", 201), ("K2", 202)],
)
def test_missing_device_detected(
    tmp_path: Path,
    missing_ref: str,
    seed: int,
) -> None:
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1", stage="before")
    photo_path = tmp_path / f"missing_{missing_ref}.png"
    render_synthetic_photo(
        spec,
        photo_path,
        defects=[("remove", missing_ref, 0.0, 0.0)],
        stage="before",
        seed=seed,
    )

    result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(photo_path),
        stage="before",
    )

    assert result.registration.ok is True
    assert result.verdict == "FAIL"
    by_ref = _by_ref(result.devices)
    missing_dev = by_ref[missing_ref]
    assert missing_dev.status == "MISSING"
    assert missing_dev.dx_mm is None
    assert missing_dev.dy_mm is None
    assert missing_dev.offset_mm is None
    for ref, dev in by_ref.items():
        if ref != missing_ref:
            assert dev.status == "OK"


def test_shifted_devices_fail_over_5mm(tmp_path: Path) -> None:
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1", stage="before")

    photo_t1 = tmp_path / "shift_t1.png"
    render_synthetic_photo(
        spec,
        photo_t1,
        defects=[("move", "T1", 8.0, 0.0)],
        stage="before",
        seed=301,
    )
    res_t1 = run_camera_check(session, "panel-1", StillImageSource(photo_t1), stage="before")
    assert res_t1.verdict == "FAIL"
    t1 = _by_ref(res_t1.devices)["T1"]
    assert t1.status == "FAIL"
    assert t1.dx_mm is not None and abs(t1.dx_mm - 8.0) < 1.0
    assert t1.dy_mm is not None and abs(t1.dy_mm) < 1.0
    assert t1.offset_mm is not None and abs(t1.offset_mm - 8.0) < 1.0

    photo_m1 = tmp_path / "shift_m1.png"
    render_synthetic_photo(
        spec,
        photo_m1,
        defects=[("move", "M1", 0.0, 7.0)],
        stage="before",
        seed=302,
    )
    res_m1 = run_camera_check(session, "panel-1", StillImageSource(photo_m1), stage="before")
    assert res_m1.verdict == "FAIL"
    m1 = _by_ref(res_m1.devices)["M1"]
    assert m1.status == "FAIL"
    assert m1.dy_mm is not None and abs(m1.dy_mm - 7.0) < 1.0


def test_tolerance_bands_ok_warn_fail(tmp_path: Path) -> None:
    session = build_synthetic_panel_session()
    spec = build_check_spec(session, "panel-1", stage="before")

    cases = [
        (1.4, "OK", "PASS", 401),
        (3.5, "WARN", "WARN", 402),
        (6.5, "FAIL", "FAIL", 403),
    ]
    for dx_mm, expected_status, expected_verdict, seed in cases:
        photo_path = tmp_path / f"band_{seed}.png"
        render_synthetic_photo(
            spec,
            photo_path,
            defects=[("move", "T1", dx_mm, 0.0)],
            stage="before",
            seed=seed,
        )
        result = run_camera_check(
            session,
            "panel-1",
            StillImageSource(photo_path),
            stage="before",
        )
        t1 = _by_ref(result.devices)["T1"]
        assert t1.status == expected_status
        assert result.verdict == expected_verdict
        if expected_status == "WARN":
            assert t1.offset_mm is not None
            assert 2.5 < t1.offset_mm < 4.5


@pytest.mark.parametrize(
    ("shift_x_mm", "seed"),
    [(3.0, 501), (0.0, 502)],
)
def test_packed_row_reports_unresolved_along_row(
    tmp_path: Path,
    shift_x_mm: float,
    seed: int,
) -> None:
    session = build_synthetic_panel_session(include_packed_row=True)
    spec = build_check_spec(session, "panel-1", stage="before")
    defects = [("move", "PK2", shift_x_mm, 0.0)] if shift_x_mm != 0.0 else []
    photo_path = tmp_path / f"packed_{seed}.png"
    render_synthetic_photo(
        spec,
        photo_path,
        defects=defects,
        stage="before",
        seed=seed,
    )

    result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(photo_path),
        stage="before",
    )

    pk2 = _by_ref(result.devices)["PK2"]
    assert pk2.position_resolvable_x is False
    assert pk2.position_resolvable_along_axis == "y_only"
    assert pk2.status == "UNRESOLVED_ALONG_ROW"
    assert pk2.status != "OK"
    assert result.verdict == "WARN"


def test_summary_json_schema_and_no_absolute_paths(tmp_path: Path) -> None:
    session = build_synthetic_panel_session(include_unready=True)
    spec = build_check_spec(session, "panel-1", stage="before")
    photo_path = tmp_path / "panel_photo.png"
    render_synthetic_photo(spec, photo_path, stage="before", seed=601)

    out_dir = tmp_path / "check_out"
    result = run_camera_check(
        session,
        "panel-1",
        StillImageSource(photo_path),
        out_dir=out_dir,
        stage="before",
    )

    summary_path = out_dir / "summary.json"
    overlay_path = out_dir / "overlay.png"
    assert summary_path.is_file()
    assert overlay_path.is_file()
    assert result.verdict == "PASS"

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    expected_keys = {
        "schema",
        "verdict",
        "inputs",
        "lens_applied",
        "lens_name",
        "warnings",
        "registration",
        "thresholds",
        "counts",
        "devices",
        "excluded",
        "outputs",
    }
    assert set(payload.keys()) == expected_keys
    assert payload["schema"] == SUMMARY_SCHEMA
    assert payload["inputs"]["photo_name"] == "panel_photo.png"
    assert payload["outputs"]["overlay_png"] == "overlay.png"
    assert payload["outputs"]["summary_json"] == "summary.json"
    assert len(payload["excluded"]) >= 2

    forbidden_substrings = (
        str(tmp_path),
        str(tmp_path).replace("\\", "/"),
        "C:\\",
        "C:/",
        "/Users/",
        "/home/",
    )
    for text in _iter_strings(payload):
        lower = text.lower()
        for bad in forbidden_substrings:
            assert bad.lower() not in lower, f"absolute path leaked in summary: {text!r}"
