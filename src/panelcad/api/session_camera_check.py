"""Camera Check methods for :class:`panelcad.api.session.Session` (lazy cv2/numpy imports)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class SessionCameraCheckMixin:
    """Backplate photo verification methods against a panel_layout sheet."""

    def camera_check_spec(
        self,
        sheet_id: str,
        *,
        hole_inset_mm: float = 21.46,
        hole_dia_mm: float = 19.05,
        stage: str = "before",
    ) -> dict[str, Any]:
        from panelcad.camera_check.spec import build_check_spec, check_spec_to_dict

        spec = build_check_spec(
            self,
            sheet_id,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
            stage=stage,
        )
        return check_spec_to_dict(spec)

    def camera_check_register(
        self,
        sheet_id: str,
        photo: Path | str,
        *,
        lens: Path | str | None = None,
        taps: list[dict[str, Any]] | None = None,
        hole_inset_mm: float = 21.46,
        hole_dia_mm: float = 19.05,
    ) -> dict[str, Any]:
        from panelcad.camera_check.lens import load_lens_profile
        from panelcad.camera_check.service import register_photo_only
        from panelcad.camera_check.source import StillImageSource

        lens_profile = load_lens_profile(lens) if lens is not None else None
        source = StillImageSource(photo, lens_profile=lens_profile)
        reg, lens_applied, warnings = register_photo_only(
            self,
            sheet_id,
            source,
            taps=taps,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
        )
        return {
            "ok": reg.ok,
            "lens_applied": lens_applied,
            "warnings": warnings,
            "registration": reg.to_dict(),
        }

    def camera_check_run(
        self,
        sheet_id: str,
        photo: Path | str,
        out_dir: Path | str | None = None,
        *,
        stage: str = "before",
        lens: Path | str | None = None,
        taps: list[dict[str, Any]] | None = None,
        hole_inset_mm: float = 21.46,
        hole_dia_mm: float = 19.05,
        ok_max_mm: float = 2.0,
        warn_max_mm: float = 5.0,
    ) -> dict[str, Any]:
        from panelcad.camera_check.lens import load_lens_profile
        from panelcad.camera_check.models import CompareThresholds
        from panelcad.camera_check.service import run_camera_check
        from panelcad.camera_check.source import StillImageSource
        from panelcad.camera_check.summary import build_summary_dict

        lens_profile = load_lens_profile(lens) if lens is not None else None
        source = StillImageSource(photo, lens_profile=lens_profile)
        thresholds = CompareThresholds(ok_max_mm=ok_max_mm, warn_max_mm=warn_max_mm)
        result = run_camera_check(
            self,
            sheet_id,
            source,
            out_dir=out_dir,
            stage=stage,
            taps=taps,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
            thresholds=thresholds,
        )
        return build_summary_dict(result)
