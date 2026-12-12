"""Pure-Python data models and constants for Camera Check (no cv2/numpy imports)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

CORNER_KEYS: tuple[str, ...] = ("TL", "TR", "BR", "BL")

DEFAULT_HOLE_INSET_MM: float = 21.46
DEFAULT_HOLE_DIA_MM: float = 19.05
DEFAULT_OK_MAX_MM: float = 2.0
DEFAULT_WARN_MAX_MM: float = 5.0
DEFAULT_PRESENT_EVIDENCE: float = 0.50
DEFAULT_FG_DELTA: float = 24.0

LENS_SCHEMA: str = "panelcad.lens/1"
SUMMARY_SCHEMA: str = "panelcad.camera_check/1"

VALID_TAP_KINDS: tuple[str, ...] = ("hole", "plate_corner")
VALID_REG_SOURCES: tuple[str, ...] = ("snapped", "tapped", "plate_corner_tap", "failed")
VALID_DEVICE_STATUSES: tuple[str, ...] = (
    "OK",
    "WARN",
    "FAIL",
    "MISSING",
    "UNRESOLVED_ALONG_ROW",
)
VALID_VERDICTS: tuple[str, ...] = ("PASS", "WARN", "FAIL", "NOT_REGISTERED")


def normalize_stage(stage: str) -> str:
    """Normalize a build stage token to 'before' or 'after'."""

    token = str(stage or "").strip().lower().replace("-", "_")
    if token in {"before", "before_wiring", "pre", "rough_in"}:
        return "before"
    if token in {"after", "after_wiring", "post", "wired"}:
        return "after"
    raise ValueError(f"invalid stage '{stage}': expected 'before' or 'after'")


@dataclass
class LensProfile:
    """Camera intrinsic matrix and radial/tangential distortion coefficients."""

    schema: str
    image_size: tuple[int, int]
    K: list[list[float]]
    dist: list[float]
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "name": self.name,
            "image_size": [int(self.image_size[0]), int(self.image_size[1])],
            "K": [[float(v) for v in row] for row in self.K],
            "dist": [float(v) for v in self.dist],
        }


@dataclass
class Frame:
    """Single acquired BGR image frame with optional lens calibration and metadata."""

    image_bgr: Any
    name: str
    sha256: str
    width_px: int
    height_px: int
    lens_profile: LensProfile | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class HoleSpec:
    """Expected corner mounting hole in true backplate mm (origin top-left)."""

    corner: str
    x_mm: float
    y_mm: float
    dia_mm: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RectSpec:
    """Axis-aligned rectangle in true backplate mm (rail or wire duct)."""

    id: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    kind: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeviceSpec:
    """Layout-ready device footprint in true backplate mm."""

    ref: str
    library_id: str
    part_number: str
    category: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    rotation: int = 0
    mount: str = "backplate"
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExcludedDevice:
    """Component skipped from checking with an explicit reason."""

    ref: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckSpec:
    """Complete true-mm specification extracted from a panel_layout sheet."""

    sheet_id: str
    plate_width_mm: float
    plate_height_mm: float
    hole_inset_mm: float
    hole_dia_mm: float
    corner_holes: list[HoleSpec]
    devices: list[DeviceSpec]
    rails: list[RectSpec]
    ducts: list[RectSpec]
    excluded: list[ExcludedDevice]
    stage: str = "before"
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sheet_id": self.sheet_id,
            "stage": self.stage,
            "plate_width_mm": float(self.plate_width_mm),
            "plate_height_mm": float(self.plate_height_mm),
            "hole_inset_mm": float(self.hole_inset_mm),
            "hole_dia_mm": float(self.hole_dia_mm),
            "corner_holes": [h.to_dict() for h in self.corner_holes],
            "devices": [d.to_dict() for d in self.devices],
            "rails": [r.to_dict() for r in self.rails],
            "ducts": [d.to_dict() for d in self.ducts],
            "excluded": [e.to_dict() for e in self.excluded],
            "sha256": self.sha256,
        }


@dataclass
class Tap:
    """Operator tap near a corner mounting hole or directly on a plate corner."""

    corner: str
    kind: str
    x_px: float
    y_px: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "corner": self.corner,
            "kind": self.kind,
            "x_px": float(self.x_px),
            "y_px": float(self.y_px),
        }


@dataclass
class RegPoint:
    """Provenance and quality metrics for one of the 4 registration points."""

    corner: str
    kind: str
    source: str
    ok: bool
    mm_xy: tuple[float, float]
    photo_xy: tuple[float, float] | None
    visible_frac: float | None = None
    rim_contrast: float | None = None
    inverted_frac: float | None = None
    ellipse_rms_px: float | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "corner": self.corner,
            "kind": self.kind,
            "source": self.source,
            "ok": bool(self.ok),
            "mm_xy": [float(self.mm_xy[0]), float(self.mm_xy[1])],
            "photo_xy": (
                [float(self.photo_xy[0]), float(self.photo_xy[1])]
                if self.photo_xy is not None
                else None
            ),
            "visible_frac": self.visible_frac,
            "rim_contrast": self.rim_contrast,
            "inverted_frac": self.inverted_frac,
            "ellipse_rms_px": self.ellipse_rms_px,
            "reason": self.reason,
        }


@dataclass
class Registration:
    """Result of registering the backplate plane to the photo."""

    ok: bool
    method: str
    quality: str
    points: list[RegPoint]
    homography_mm_to_px: list[list[float]] | None = None
    uncertainty_mm: float | None = None
    reason: str = ""
    failed_corners: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": bool(self.ok),
            "method": self.method,
            "quality": self.quality,
            "uncertainty_mm": self.uncertainty_mm,
            "reason": self.reason,
            "failed_corners": list(self.failed_corners),
            "homography_mm_to_px": self.homography_mm_to_px,
            "points": [p.to_dict() for p in self.points],
        }


@dataclass
class CompareThresholds:
    """Tolerances and image comparison parameters."""

    ok_max_mm: float = DEFAULT_OK_MAX_MM
    warn_max_mm: float = DEFAULT_WARN_MAX_MM
    present_evidence: float = DEFAULT_PRESENT_EVIDENCE
    fg_delta: float = DEFAULT_FG_DELTA
    search_mm: float = 35.0
    rectify_px_per_mm: float = 4.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeviceResult:
    """Measured placement result for one layout device."""

    ref: str
    library_id: str
    part_number: str
    status: str
    expected_mm: tuple[float, float, float, float]
    dx_mm: float | None
    dy_mm: float | None
    offset_mm: float | None
    evidence: float
    position_resolvable_x: bool = True
    position_resolvable_y: bool = True
    position_resolvable_along_axis: str = "both"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "library_id": self.library_id,
            "part_number": self.part_number,
            "status": self.status,
            "expected_mm": [float(v) for v in self.expected_mm],
            "dx_mm": self.dx_mm,
            "dy_mm": self.dy_mm,
            "offset_mm": self.offset_mm,
            "evidence": float(self.evidence),
            "position_resolvable_x": bool(self.position_resolvable_x),
            "position_resolvable_y": bool(self.position_resolvable_y),
            "position_resolvable_along_axis": self.position_resolvable_along_axis,
            "note": self.note,
        }


@dataclass
class CheckResult:
    """End-to-end camera check outcome."""

    spec: CheckSpec
    photo_name: str
    photo_sha256: str
    stage: str
    lens_applied: bool
    lens_name: str
    registration: Registration
    thresholds: CompareThresholds
    devices: list[DeviceResult]
    verdict: str
    warnings: list[str] = field(default_factory=list)
    overlay_filename: str = ""
    summary_filename: str = ""
