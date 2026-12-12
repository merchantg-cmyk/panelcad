"""JSON summary serialization with path sanitization for Camera Check."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from panelcad.camera_check.models import SUMMARY_SCHEMA, VALID_DEVICE_STATUSES, CheckResult

_WIN_ABS_RE = re.compile(r"(?:^|[\s\"'=])[A-Za-z]:[/\\]")
_POSIX_ABS_RE = re.compile(r"^/[^\s]")


def _basename(value: str) -> str:
    if not value:
        return ""
    return PurePosixPath(value.replace("\\", "/")).name


def _has_abs_path(value: str) -> bool:
    if not value:
        return False
    if _WIN_ABS_RE.search(value):
        return True
    if value.startswith("\\\\"):
        return True
    return bool(_POSIX_ABS_RE.match(value))


def _assert_no_absolute_paths(obj: Any, field_path: str = "summary") -> None:
    if isinstance(obj, str):
        if _has_abs_path(obj):
            raise ValueError(f"absolute path not allowed in '{field_path}': {obj!r}")
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            _assert_no_absolute_paths(val, f"{field_path}.{key}")
        return
    if isinstance(obj, (list, tuple)):
        for idx, val in enumerate(obj):
            _assert_no_absolute_paths(val, f"{field_path}[{idx}]")


def build_summary_dict(result: CheckResult) -> dict[str, Any]:
    """Build a JSON-serializable summary dictionary with basenames only."""

    spec = result.spec
    counts: dict[str, int] = {"total": len(result.devices)}
    for status in VALID_DEVICE_STATUSES:
        counts[status] = sum(1 for d in result.devices if d.status == status)
    counts["excluded"] = len(spec.excluded)

    lens_name = _basename(result.lens_name) if _has_abs_path(result.lens_name) else result.lens_name

    payload: dict[str, Any] = {
        "schema": SUMMARY_SCHEMA,
        "verdict": result.verdict,
        "inputs": {
            "sheet_id": spec.sheet_id,
            "photo_name": _basename(result.photo_name),
            "photo_sha256": result.photo_sha256,
            "stage": result.stage,
            "spec_sha256": spec.sha256,
            "plate_mm": [float(spec.plate_width_mm), float(spec.plate_height_mm)],
            "hole_pattern_mm": {
                "inset_mm": float(spec.hole_inset_mm),
                "dia_mm": float(spec.hole_dia_mm),
            },
        },
        "lens_applied": bool(result.lens_applied),
        "lens_name": lens_name,
        "warnings": list(result.warnings),
        "registration": result.registration.to_dict(),
        "thresholds": result.thresholds.to_dict(),
        "counts": counts,
        "devices": [d.to_dict() for d in result.devices],
        "excluded": [e.to_dict() for e in spec.excluded],
        "outputs": {
            "overlay_png": _basename(result.overlay_filename) if result.overlay_filename else "",
            "summary_json": _basename(result.summary_filename) if result.summary_filename else "",
        },
    }
    _assert_no_absolute_paths(payload)
    return payload


def write_summary_json(result: CheckResult, out_path: Path | str) -> Path:
    """Serialize the check summary to formatted UTF-8 JSON and return its path."""

    payload = build_summary_dict(result)
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest
