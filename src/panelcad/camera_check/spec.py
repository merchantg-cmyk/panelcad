"""Extract true-millimetre backplate CheckSpec from a PanelCAD Session."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from panelcad.camera_check.models import (
    CORNER_KEYS,
    DEFAULT_HOLE_DIA_MM,
    DEFAULT_HOLE_INSET_MM,
    CheckSpec,
    DeviceSpec,
    ExcludedDevice,
    HoleSpec,
    RectSpec,
    normalize_stage,
)
from panelcad.core.layout import backplate_sheet_bounds, rail_aabb, tray_aabb
from panelcad.library.panel import (
    display_footprint_size,
    effective_footprint,
    is_layout_ready,
    occupies_panel_layout,
)


def _require_positive_finite(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a positive finite number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a positive finite number") from exc
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError(f"{label} must be positive and finite (got {value!r})")
    return num


def build_check_spec(
    session: Any,
    sheet_id: str,
    *,
    hole_inset_mm: float = DEFAULT_HOLE_INSET_MM,
    hole_dia_mm: float = DEFAULT_HOLE_DIA_MM,
    stage: str = "before",
) -> CheckSpec:
    """Build a deterministic true-mm CheckSpec for a panel_layout sheet."""

    norm_stage = normalize_stage(stage)
    inset = _require_positive_finite(hole_inset_mm, "hole_inset_mm")
    dia = _require_positive_finite(hole_dia_mm, "hole_dia_mm")

    sheet = session.sheet(sheet_id)
    if sheet.kind not in ("panel_layout", "layout") or sheet.enclosure is None:
        raise ValueError(
            f"sheet {sheet_id!r} must be a panel_layout/layout sheet with an enclosure"
        )

    enc = sheet.enclosure
    draw_scale = float(enc.draw_scale) if enc.draw_scale and enc.draw_scale > 1e-12 else 1.0
    bp_left, bp_top, bp_right, bp_bottom = backplate_sheet_bounds(enc)
    plate_w_mm = (bp_right - bp_left) / draw_scale
    plate_h_mm = (bp_bottom - bp_top) / draw_scale
    if plate_w_mm <= 0.0 or plate_h_mm <= 0.0:
        raise ValueError(
            f"backplate dimensions must be positive (got {plate_w_mm} x {plate_h_mm} mm)"
        )
    if inset * 2.0 >= min(plate_w_mm, plate_h_mm):
        raise ValueError(
            f"hole_inset_mm ({inset}) * 2 must be less than min plate dimension "
            f"({min(plate_w_mm, plate_h_mm)})"
        )

    corner_coords = {
        "TL": (inset, inset),
        "TR": (plate_w_mm - inset, inset),
        "BR": (plate_w_mm - inset, plate_h_mm - inset),
        "BL": (inset, plate_h_mm - inset),
    }
    corner_holes = [
        HoleSpec(
            corner=corner,
            x_mm=corner_coords[corner][0],
            y_mm=corner_coords[corner][1],
            dia_mm=dia,
        )
        for corner in CORNER_KEYS
    ]

    parts = getattr(session, "parts", None)
    devices: list[DeviceSpec] = []
    excluded: list[ExcludedDevice] = []
    for comp in sheet.components:
        try:
            device = session.catalog.get(comp.library_id)
        except KeyError:
            excluded.append(ExcludedDevice(ref=comp.id, reason="unknown_library_id"))
            continue

        if not occupies_panel_layout(device, comp):
            excluded.append(ExcludedDevice(ref=comp.id, reason="does_not_occupy_layout"))
            continue

        fp = effective_footprint(device, comp)
        if fp.mount in ("door", "field", "none") or not fp.in_panel:
            reason = (
                f"mount_{fp.mount}" if fp.mount in ("door", "field", "none") else "not_in_panel"
            )
            excluded.append(ExcludedDevice(ref=comp.id, reason=reason))
            continue

        if not is_layout_ready(device, comp, parts=parts):
            excluded.append(ExcludedDevice(ref=comp.id, reason="not_layout_ready"))
            continue

        dw, dh = display_footprint_size(device, comp)
        w_mm = float(dw) / draw_scale
        h_mm = float(dh) / draw_scale
        rot = int(comp.rotation or 0)
        if rot in (90, 270):
            w_mm, h_mm = h_mm, w_mm
        if w_mm <= 0.0 or h_mm <= 0.0:
            excluded.append(ExcludedDevice(ref=comp.id, reason="zero_size"))
            continue

        x_mm = (float(comp.x) - bp_left) / draw_scale
        y_mm = (float(comp.y) - bp_top) / draw_scale
        props = comp.properties or {}
        part_number = str(props.get("part_number") or props.get("catalog") or "")
        label = str(props.get("label") or "")
        devices.append(
            DeviceSpec(
                ref=comp.id,
                library_id=comp.library_id,
                part_number=part_number,
                category=device.category,
                x_mm=x_mm,
                y_mm=y_mm,
                width_mm=w_mm,
                height_mm=h_mm,
                rotation=rot,
                mount=fp.mount,
                label=label,
            )
        )

    rails = [
        RectSpec(
            id=rail.id,
            x_mm=(float(rx) - bp_left) / draw_scale,
            y_mm=(float(ry) - bp_top) / draw_scale,
            width_mm=float(rw) / draw_scale,
            height_mm=float(rh) / draw_scale,
            kind="rail",
        )
        for rail in sheet.rails
        for rx, ry, rw, rh in (rail_aabb(rail),)
    ]

    ducts = [
        RectSpec(
            id=tray.id,
            x_mm=(float(tx) - bp_left) / draw_scale,
            y_mm=(float(ty) - bp_top) / draw_scale,
            width_mm=float(tw) / draw_scale,
            height_mm=float(th) / draw_scale,
            kind="duct",
        )
        for tray in sheet.trays
        for tx, ty, tw, th in (tray_aabb(tray),)
    ]

    spec = CheckSpec(
        sheet_id=str(sheet.id),
        plate_width_mm=plate_w_mm,
        plate_height_mm=plate_h_mm,
        hole_inset_mm=inset,
        hole_dia_mm=dia,
        corner_holes=corner_holes,
        devices=devices,
        rails=rails,
        ducts=ducts,
        excluded=excluded,
        stage=norm_stage,
        sha256="",
    )
    payload = spec.to_dict()
    payload.pop("sha256", None)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    spec.sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return spec


def check_spec_to_dict(spec: CheckSpec) -> dict[str, Any]:
    """Serialize a CheckSpec to a JSON-ready dictionary."""

    return spec.to_dict()
