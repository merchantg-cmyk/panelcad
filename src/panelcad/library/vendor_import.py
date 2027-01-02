"""Ingest verified_dimensions.json (schema 1.0) and vendor 2D CAD files (DXF/SVG/PDF).

Follows ``catalog/SCHEMA.md`` strictly:
- ``dimensions_mm`` is authoritative; optional ``dimensions_in`` is cross-checked within 0.1 mm.
- Unknown dimensions stay null and are never guessed.
- Front-elevation geometry from DXF, SVG, or vector PDF is stripped of title blocks,
  borders, dimension lines, and text, then uniformly scaled to verified W x H.
- Aspect ratio disagreement beyond 0.1 mm never distorts the CAD: verified W x H are kept,
  the part is flagged, and rendering falls back to the category parametric silhouette.
"""

from __future__ import annotations

import json
import logging
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from panelcad.library.catalog import default_catalog
from panelcad.library.parts import (
    ADJUSTABLE_CATEGORIES,
    CatalogPart,
    PartsCatalog,
    normalize_manufacturer,
    part_key,
)

SCHEMA_VERSION = "1.0"
ASPECT_TOL_MM = 0.1
IN_TO_MM = 25.4
INCH_TOL_MM = 0.1

log = logging.getLogger("panelcad.library.vendor_import")

_DROP_LAYER_RE = re.compile(
    r"(^|[_\-\s])(dim|dims|dimension|dimensions|text|txt|annot|annotation|annotations|"
    r"title|titleblock|title_block|border|frame|sheet|format|logo|note|notes|hatch|"
    r"callout|leader|defpoints)($|[_\-\s])",
    re.IGNORECASE,
)

_DROP_DXF_TYPES = frozenset(
    {
        "TEXT",
        "MTEXT",
        "DIMENSION",
        "ARC_DIMENSION",
        "LARGE_RADIAL_DIMENSION",
        "LEADER",
        "MULTILEADER",
        "MLEADER",
        "ATTDEF",
        "ATTRIB",
        "HATCH",
        "POINT",
        "SOLID",
        "WIPEOUT",
        "IMAGE",
        "OLE2FRAME",
        "VIEWPORT",
    }
)

_DROP_SVG_TAGS = frozenset(
    {
        "text",
        "tspan",
        "textpath",
        "image",
        "defs",
        "clippath",
        "mask",
        "pattern",
        "marker",
        "metadata",
        "title",
        "desc",
        "style",
        "script",
    }
)

# Schema 1.0 category string -> (PanelCAD category, default library_id)
_CATEGORY_MAP: dict[str, tuple[str, str]] = {
    "breaker": ("protection.breaker", "iec.breakers.mcb_3p_32a"),
    "mcb": ("protection.breaker", "iec.breakers.mcb_3p_32a"),
    "mcb_1p": ("protection.breaker", "iec.breakers.mcb_1p_16a"),
    "mcb_3p": ("protection.breaker", "iec.breakers.mcb_3p_32a"),
    "mccb": ("protection.breaker", "iec.breakers.mccb_3p_100a"),
    "mpcb": ("protection.mpcb", "iec.breakers.mpcb_3p"),
    "protection.breaker": ("protection.breaker", "iec.breakers.mcb_3p_32a"),
    "protection.mpcb": ("protection.mpcb", "iec.breakers.mpcb_3p"),
    "fuse_holder": ("protection.fuse", "iec.protection.fuse"),
    "fuse": ("protection.fuse", "iec.protection.fuse"),
    "protection.fuse": ("protection.fuse", "iec.protection.fuse"),
    "overload": ("protection.overload", "iec.protection.overload_9a"),
    "protection.overload": ("protection.overload", "iec.protection.overload_9a"),
    "contactor": ("switching.contactor", "iec.contactors.ac3_9a"),
    "switching.contactor": ("switching.contactor", "iec.contactors.ac3_9a"),
    "relay": ("switching.relay", "iec.relays.k_4co_24vdc"),
    "switching.relay": ("switching.relay", "iec.relays.k_4co_24vdc"),
    "safety_relay": ("switching.safety", "iec.relays.safety_24vdc"),
    "switching.safety": ("switching.safety", "iec.relays.safety_24vdc"),
    "timer": ("timing.timer", "iec.timers.on_delay"),
    "timing.timer": ("timing.timer", "iec.timers.on_delay"),
    "plc": ("control.plc", "iec.plc.compact_16dio"),
    "io": ("control.plc", "iec.plc.di16"),
    "io_module": ("control.plc", "iec.plc.di16"),
    "control.plc": ("control.plc", "iec.plc.compact_16dio"),
    "psu": ("power.supply", "iec.power.psu_24v_5a"),
    "power_supply": ("power.supply", "iec.power.psu_24v_5a"),
    "power.supply": ("power.supply", "iec.power.psu_24v_5a"),
    "transformer": ("power.transformer", "nema.power.control_transformer"),
    "power.transformer": ("power.transformer", "nema.power.control_transformer"),
    "vfd": ("drive.vfd", "adc.durapulse.gs21_20p5"),
    "drive": ("drive.vfd", "adc.durapulse.gs21_20p5"),
    "drive.vfd": ("drive.vfd", "adc.durapulse.gs21_20p5"),
    "soft_starter": ("drive.softstarter", "adc.durapulse.gs21_20p5"),
    "softstarter": ("drive.softstarter", "adc.durapulse.gs21_20p5"),
    "drive.softstarter": ("drive.softstarter", "adc.durapulse.gs21_20p5"),
    "terminal_block": ("connection.terminal", "iec.terminals.x_2p5"),
    "terminal": ("connection.terminal", "iec.terminals.x_2p5"),
    "pe_terminal": ("connection.terminal", "iec.terminals.pe_4"),
    "ground_terminal": ("connection.terminal", "iec.terminals.pe_4"),
    "connection.terminal": ("connection.terminal", "iec.terminals.x_2p5"),
    "end_stop": ("connection.accessory", "iec.accessories.end_stop"),
    "end_plate": ("connection.accessory", "iec.accessories.end_plate"),
    "partition": ("connection.accessory", "iec.accessories.partition"),
    "connection.accessory": ("connection.accessory", "iec.accessories.end_stop"),
    "hmi": ("control.hmi", "iec.hmi.panel_7in"),
    "control.hmi": ("control.hmi", "iec.hmi.panel_7in"),
    "pushbutton": ("operator.pushbutton", "iec.operators.pb_no"),
    "pb_no": ("operator.pushbutton", "iec.operators.pb_no"),
    "pb_nc": ("operator.pushbutton", "iec.operators.pb_nc"),
    "operator.pushbutton": ("operator.pushbutton", "iec.operators.pb_no"),
    "estop": ("operator.estop", "iec.operators.estop"),
    "e_stop": ("operator.estop", "iec.operators.estop"),
    "operator.estop": ("operator.estop", "iec.operators.estop"),
    "pilot_light": ("operator.light", "iec.operators.pilot_light"),
    "indicator": ("operator.light", "iec.operators.pilot_light"),
    "operator.light": ("operator.light", "iec.operators.pilot_light"),
    "selector": ("operator.selector", "iec.operators.selector_3pos"),
    "selector_switch": ("operator.selector", "iec.operators.selector_3pos"),
    "operator.selector": ("operator.selector", "iec.operators.selector_3pos"),
}

_FORMAT_PRIORITY = {".dxf": 0, ".svg": 1, ".pdf": 2}
_SKIP_NON_VECTOR_EXTS = frozenset({".dwg", ".zip"})


@dataclass
class PartImportEntry:
    manufacturer: str
    part_number: str
    status: str  # imported_cad | imported_parametric | missing_dimensions | skipped
    verification_status: str
    width_mm: float | None = None
    height_mm: float | None = None
    depth_mm: float | None = None
    footprint_source: str = ""
    cad_file: str = ""
    cad_raw_w: float | None = None
    cad_raw_h: float | None = None
    cad_scaled_w: float | None = None
    cad_scaled_h: float | None = None
    cad_deviation_mm: float | None = None
    primitive_count: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manufacturer": self.manufacturer,
            "part_number": self.part_number,
            "status": self.status,
            "verification_status": self.verification_status,
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "depth_mm": self.depth_mm,
            "footprint_source": self.footprint_source,
            "cad_file": self.cad_file,
            "cad_raw_w": self.cad_raw_w,
            "cad_raw_h": self.cad_raw_h,
            "cad_scaled_w": self.cad_scaled_w,
            "cad_scaled_h": self.cad_scaled_h,
            "cad_deviation_mm": self.cad_deviation_mm,
            "primitive_count": self.primitive_count,
            "warnings": list(self.warnings),
        }


@dataclass
class ImportResult:
    source_json: str
    cad_dir: str
    overlay_path: str
    schema_version: str
    total_parts: int = 0
    imported_cad: int = 0
    imported_parametric: int = 0
    missing_dimensions: int = 0
    flagged_aspect_mismatch: int = 0
    partial_parts: int = 0
    warnings: list[str] = field(default_factory=list)
    entries: list[PartImportEntry] = field(default_factory=list)
    catalog_parts: list[CatalogPart] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_json": self.source_json,
            "cad_dir": self.cad_dir,
            "overlay_path": self.overlay_path,
            "schema_version": self.schema_version,
            "total_parts": self.total_parts,
            "imported_cad": self.imported_cad,
            "imported_parametric": self.imported_parametric,
            "missing_dimensions": self.missing_dimensions,
            "flagged_aspect_mismatch": self.flagged_aspect_mismatch,
            "partial_parts": self.partial_parts,
            "warnings": list(self.warnings),
            "entries": [e.to_dict() for e in self.entries],
        }


# ---------------------------------------------------------------------------
# Geometry normalization primitives (dict format compatible with expand_draw_item)
# ---------------------------------------------------------------------------

def _prim_bbox(prim: dict[str, Any]) -> tuple[float, float, float, float] | None:
    if "line" in prim:
        x1, y1, x2, y2 = prim["line"]
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    if "rect" in prim:
        x, y, w, h = prim["rect"]
        return (min(x, x + w), min(y, y + h), max(x, x + w), max(y, y + h))
    if "circle" in prim:
        cx, cy, r = prim["circle"]
        ar = abs(r)
        return (cx - ar, cy - ar, cx + ar, cy + ar)
    if "polyline" in prim:
        pts = prim["polyline"]
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))
    return None


def _all_bbox(prims: list[dict[str, Any]]) -> tuple[float, float, float, float] | None:
    boxes = [b for b in (_prim_bbox(p) for p in prims) if b is not None]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _is_frame_rect(
    prim: dict[str, Any],
    b: tuple[float, float, float, float],
    all_b: list[tuple[float, float, float, float]],
    idx: int,
    sheet_area: float,
) -> bool:
    """True when ``prim`` is an enclosing drawing sheet border around smaller interior content."""
    if len(all_b) <= 1:
        return False
    is_rect_like = "rect" in prim or (
        "polyline" in prim and len(prim["polyline"]) in (4, 5)
    )
    if not is_rect_like:
        return False
    x0, y0, x1, y1 = b
    rw, rh = x1 - x0, y1 - y0
    if rw <= 0 or rh <= 0:
        return False
    # Only large outer rectangles can be sheet borders (skips tiny hatches/screws in O(1))
    if sheet_area > 0 and (rw * rh) < sheet_area * 0.20:
        return False
    mx = rw * 0.02
    my = rh * 0.02
    ix0 = math.inf
    iy0 = math.inf
    ix1 = -math.inf
    iy1 = -math.inf
    inner_count = 0
    for j, ob in enumerate(all_b):
        if j == idx:
            continue
        if (
            ob[0] > x0 + mx
            and ob[2] < x1 - mx
            and ob[1] > y0 + my
            and ob[3] < y1 - my
        ):
            inner_count += 1
            if ob[0] < ix0:
                ix0 = ob[0]
            if ob[1] < iy0:
                iy0 = ob[1]
            if ob[2] > ix1:
                ix1 = ob[2]
            if ob[3] > iy1:
                iy1 = ob[3]
    if inner_count < 2:
        return False
    iw, ih = ix1 - ix0, iy1 - iy0
    # Sheet borders surround the drawing with significant empty margin (area >= 2.2x inner)
    return (rw * rh) >= 2.2 * max(iw * ih, 1e-6)


def filter_elevation_geometry(prims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip sheet border frames, corner title blocks, and distant stray annotations."""
    if len(prims) <= 3:
        return list(prims)

    # 1. Remove outer sheet border rectangles
    bboxes = [_prim_bbox(p) for p in prims]
    valid = [(p, b) for p, b in zip(prims, bboxes) if b is not None]
    if not valid:
        return []

    all_b = [b for _p, b in valid]
    total_x0 = min(b[0] for b in all_b)
    total_y0 = min(b[1] for b in all_b)
    total_x1 = max(b[2] for b in all_b)
    total_y1 = max(b[3] for b in all_b)
    sheet_area = max(0.0, (total_x1 - total_x0) * (total_y1 - total_y0))

    kept: list[tuple[dict[str, Any], tuple[float, float, float, float]]] = []
    for idx, (p, b) in enumerate(valid):
        if _is_frame_rect(p, b, all_b, idx, sheet_area):
            continue
        kept.append((p, b))
    if not kept:
        kept = valid

    # 2. Spatial clustering via uniform grid hash (O(n) even on 50k+ PDF primitives)
    n = len(kept)
    if n <= 3:
        return [p for p, _b in kept]

    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    min_x = min(b[0] for _p, b in kept)
    min_y = min(b[1] for _p, b in kept)
    max_x = max(b[2] for _p, b in kept)
    max_y = max(b[3] for _p, b in kept)
    span_x = max_x - min_x
    span_y = max_y - min_y
    tol = max(1.0, min(span_x, span_y) * 0.08)

    # Use a grid cell size >= tol (capped so a single primitive never spans > 64 cells)
    cell = max(tol, max(span_x, span_y) / 64.0, 1e-3)
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (_p, (ax0, ay0, ax1, ay1)) in enumerate(kept):
        gx0 = int(math.floor((ax0 - tol) / cell))
        gx1 = int(math.floor((ax1 + tol) / cell))
        gy0 = int(math.floor((ay0 - tol) / cell))
        gy1 = int(math.floor((ay1 + tol) / cell))
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                bucket = grid.setdefault((gx, gy), [])
                if bucket:
                    # Union against the first representative if overlapping, or check small bucket
                    first = bucket[0]
                    if len(bucket) <= 16:
                        for j in bucket:
                            bx0, by0, bx1, by1 = kept[j][1]
                            if (
                                ax0 - tol <= bx1
                                and ax1 + tol >= bx0
                                and ay0 - tol <= by1
                                and ay1 + tol >= by0
                            ):
                                union(i, j)
                    else:
                        # Dense cell: any primitive overlapping cell within tol connects to cell cluster
                        union(i, first)
                bucket.append(i)

    clusters: dict[int, list[tuple[dict[str, Any], tuple[float, float, float, float]]]] = {}
    for i, item in enumerate(kept):
        clusters.setdefault(find(i), []).append(item)

    if len(clusters) == 1:
        return [p for p, _b in kept]

    # Pick the best cluster representing the front elevation:
    # prefer largest bounding-box area among non-tiny clusters, breaking ties by count
    # (penalizes flat thin title-block corner tables compared to component elevations).
    sheet_x1 = max_x
    sheet_y1 = max_y

    def _cluster_score(items: list[tuple[dict[str, Any], tuple[float, float, float, float]]]) -> tuple[int, float]:
        cx0 = min(b[0] for _p, b in items)
        cy0 = min(b[1] for _p, b in items)
        cx1 = max(b[2] for _p, b in items)
        cy1 = max(b[3] for _p, b in items)
        cw, ch = cx1 - cx0, cy1 - cy0
        area = cw * ch
        # Title block sits tightly in bottom-right corner with wide flat ratio
        is_corner_tb = (
            len(clusters) > 1
            and cx1 >= sheet_x1 - tol
            and cy1 >= sheet_y1 - tol
            and cw > ch * 2.2
            and cx0 > (min_x + span_x * 0.45)
        )
        if is_corner_tb:
            return (0, area * 0.01)
        if len(items) == 1 and area < max(span_x * span_y * 0.01, 1.0):
            return (0, area * 0.01)
        return (1, area + len(items) * 0.5)

    best_cluster = max(clusters.values(), key=_cluster_score)
    return [p for p, _b in best_cluster]


def _transform_prim(
    prim: dict[str, Any],
    ox: float,
    oy: float,
    scale: float,
) -> dict[str, Any]:
    def tx(x: float) -> float:
        return round((x - ox) * scale, 3)

    def ty(y: float) -> float:
        return round((y - oy) * scale, 3)

    if "line" in prim:
        x1, y1, x2, y2 = prim["line"]
        return {"line": [tx(x1), ty(y1), tx(x2), ty(y2)]}
    if "rect" in prim:
        x, y, w, h = prim["rect"]
        out: dict[str, Any] = {"rect": [tx(x), ty(y), round(w * scale, 3), round(h * scale, 3)]}
        if prim.get("fill"):
            out["fill"] = True
        return out
    if "circle" in prim:
        cx, cy, r = prim["circle"]
        out = {"circle": [tx(cx), ty(cy), round(abs(r) * scale, 3)]}
        if prim.get("fill"):
            out["fill"] = True
        return out
    if "polyline" in prim:
        return {"polyline": [[tx(p[0]), ty(p[1])] for p in prim["polyline"]]}
    return dict(prim)


def normalize_cad_footprint(
    raw_prims: list[dict[str, Any]],
    width_mm: float,
    height_mm: float,
    *,
    tol_mm: float = ASPECT_TOL_MM,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Filter, verify uniform aspect ratio, and scale CAD primitives to ``width_mm x height_mm``.

    Returns ``(normalized_prims, metrics)``. If aspect ratio disagrees beyond ``tol_mm``,
    returns ``([], metrics_with_mismatch_flag)`` — NEVER distorts non-uniformly.
    """
    filtered = filter_elevation_geometry(raw_prims)
    bbox = _all_bbox(filtered)
    if bbox is None:
        return ([], {"error": "no geometry after filtering", "raw_w": 0.0, "raw_h": 0.0})

    min_x, min_y, max_x, max_y = bbox
    raw_w = max_x - min_x
    raw_h = max_y - min_y
    if raw_w <= 1e-6 or raw_h <= 1e-6:
        return ([], {"error": "degenerate CAD bounding box", "raw_w": raw_w, "raw_h": raw_h})

    scale = min(width_mm / raw_w, height_mm / raw_h)
    scaled_w = raw_w * scale
    scaled_h = raw_h * scale
    dev_w = abs(scaled_w - width_mm)
    dev_h = abs(scaled_h - height_mm)
    max_dev = max(dev_w, dev_h)
    metrics: dict[str, Any] = {
        "raw_w": round(raw_w, 3),
        "raw_h": round(raw_h, 3),
        "scaled_w": round(scaled_w, 3),
        "scaled_h": round(scaled_h, 3),
        "deviation_mm": round(max_dev, 4),
        "aspect_mismatch": max_dev > tol_mm,
        "scale": round(scale, 6),
    }
    if max_dev > tol_mm:
        return ([], metrics)

    # Center any sub-tolerance residual inside [0, width_mm] x [0, height_mm]
    scaled = [_transform_prim(p, min_x, min_y, scale) for p in filtered]
    return (scaled, metrics)


# ---------------------------------------------------------------------------
# DXF front-elevation extractor
# ---------------------------------------------------------------------------

def _is_dropped_layer(layer_name: str) -> bool:
    return bool(_DROP_LAYER_RE.search(str(layer_name or "")))


def _sample_arc_points(
    cx: float,
    cy: float,
    r: float,
    start_deg: float,
    end_deg: float,
    steps: int = 16,
) -> list[tuple[float, float]]:
    sweep = (end_deg - start_deg) % 360.0
    if sweep < 1e-6:
        sweep = 360.0
    n = max(6, int(math.ceil(steps * (sweep / 90.0))))
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        ang = math.radians(start_deg + sweep * (i / float(n)))
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _extract_dxf_entity(entity: Any, out: list[dict[str, Any]], depth: int = 0) -> None:
    if depth > 6:
        return
    etype = entity.dxftype()
    if etype in _DROP_DXF_TYPES:
        return
    layer = str(getattr(entity.dxf, "layer", "") or "")
    if _is_dropped_layer(layer):
        return
    if etype == "INSERT":
        for child in entity.virtual_entities():
            _extract_dxf_entity(child, out, depth + 1)
        return
    if etype == "LINE":
        s = entity.dxf.start
        e = entity.dxf.end
        out.append({"line": [float(s.x), float(s.y), float(e.x), float(e.y)]})
    elif etype == "LWPOLYLINE":
        pts = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
        if entity.closed and len(pts) >= 2:
            pts.append(pts[0])
        if len(pts) == 5 and pts[0] == pts[4]:
            xs = [p[0] for p in pts[:4]]
            ys = [p[1] for p in pts[:4]]
            if len({round(x, 3) for x in xs}) == 2 and len({round(y, 3) for y in ys}) == 2:
                out.append({"rect": [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]})
                return
        if len(pts) >= 2:
            out.append({"polyline": [list(p) for p in pts]})
    elif etype == "POLYLINE":
        pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in entity.vertices]
        if entity.is_closed and len(pts) >= 2:
            pts.append(pts[0])
        if len(pts) >= 2:
            out.append({"polyline": [list(p) for p in pts]})
    elif etype == "CIRCLE":
        c = entity.dxf.center
        r = float(entity.dxf.radius)
        if r > 0:
            out.append({"circle": [float(c.x), float(c.y), r]})
    elif etype == "ARC":
        c = entity.dxf.center
        r = float(entity.dxf.radius)
        if r > 0:
            pts = _sample_arc_points(
                float(c.x),
                float(c.y),
                r,
                float(entity.dxf.start_angle),
                float(entity.dxf.end_angle),
            )
            out.append({"polyline": [list(p) for p in pts]})
    elif etype == "ELLIPSE":
        pts = [(float(p.x), float(p.y)) for p in entity.flattening(0.25)]
        if len(pts) >= 2:
            out.append({"polyline": [list(p) for p in pts]})
    elif etype == "SPLINE":
        pts = [(float(p.x), float(p.y)) for p in entity.flattening(0.25)]
        if len(pts) >= 2:
            out.append({"polyline": [list(p) for p in pts]})


def extract_dxf_geometry(path: Path) -> list[dict[str, Any]]:
    """Read DXF front-elevation vectors (drops text, dimensions, hatches, title layers)."""
    import ezdxf

    doc = ezdxf.readfile(path)
    raw: list[dict[str, Any]] = []
    for entity in doc.modelspace():
        _extract_dxf_entity(entity, raw)
    if not raw:
        return []
    # Flip AutoCAD Y-up to PanelCAD Y-down
    bbox = _all_bbox(raw)
    if bbox is None:
        return []
    max_y = bbox[3]
    flipped: list[dict[str, Any]] = []
    for p in raw:
        if "line" in p:
            x1, y1, x2, y2 = p["line"]
            flipped.append({"line": [x1, max_y - y1, x2, max_y - y2]})
        elif "rect" in p:
            x, y, w, h = p["rect"]
            flipped.append({"rect": [x, max_y - (y + h), w, h]})
        elif "circle" in p:
            cx, cy, r = p["circle"]
            flipped.append({"circle": [cx, max_y - cy, r]})
        elif "polyline" in p:
            flipped.append({"polyline": [[px, max_y - py] for px, py in p["polyline"]]})
    return flipped


# ---------------------------------------------------------------------------
# SVG front-elevation extractor
# ---------------------------------------------------------------------------

_XF_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_PATH_TOKEN_RE = re.compile(r"[MLHVCSQTAZmlhvcsqtaz]|-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


def _mul_mat(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    # 2D affine (a, b, c, d, e, f) -> [[a, c, e], [b, d, f], [0, 0, 1]]
    return (
        a[0] * b[0] + a[2] * b[1],
        a[1] * b[0] + a[3] * b[1],
        a[0] * b[2] + a[2] * b[3],
        a[1] * b[2] + a[3] * b[3],
        a[0] * b[4] + a[2] * b[5] + a[4],
        a[1] * b[4] + a[3] * b[5] + a[5],
    )


def _apply_mat(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _parse_svg_transform(raw: str) -> tuple[float, ...]:
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for name, arg_str in _XF_RE.findall(raw or ""):
        vals = [float(v) for v in re.split(r"[\s,]+", arg_str.strip()) if v]
        op = name.lower()
        if op == "translate" and len(vals) >= 1:
            tx = vals[0]
            ty = vals[1] if len(vals) >= 2 else 0.0
            mat = _mul_mat(mat, (1.0, 0.0, 0.0, 1.0, tx, ty))
        elif op == "scale" and len(vals) >= 1:
            sx = vals[0]
            sy = vals[1] if len(vals) >= 2 else sx
            mat = _mul_mat(mat, (sx, 0.0, 0.0, sy, 0.0, 0.0))
        elif op == "rotate" and len(vals) >= 1:
            ang = math.radians(vals[0])
            c, s = math.cos(ang), math.sin(ang)
            if len(vals) >= 3:
                cx, cy = vals[1], vals[2]
                mat = _mul_mat(mat, (1.0, 0.0, 0.0, 1.0, cx, cy))
                mat = _mul_mat(mat, (c, s, -s, c, 0.0, 0.0))
                mat = _mul_mat(mat, (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                mat = _mul_mat(mat, (c, s, -s, c, 0.0, 0.0))
        elif op == "matrix" and len(vals) >= 6:
            mat = _mul_mat(mat, tuple(vals[:6]))
    return mat


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _parse_svg_points(raw: str) -> list[tuple[float, float]]:
    nums = [float(v) for v in re.findall(r"-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", raw or "")]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _parse_svg_path(d: str) -> list[list[tuple[float, float]]]:
    tokens = _PATH_TOKEN_RE.findall(d or "")
    subpaths: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    idx = 0
    cmd = ""
    n = len(tokens)

    def next_f() -> float:
        nonlocal idx
        val = float(tokens[idx])
        idx += 1
        return val

    while idx < n:
        tok = tokens[idx]
        if tok.isalpha():
            cmd = tok
            idx += 1
            if cmd in ("Z", "z"):
                if cur:
                    cur.append((sx, sy))
                    subpaths.append(cur)
                    cur = []
                cx, cy = sx, sy
            continue
        if not cmd:
            break
        if cmd in ("M", "m"):
            x, y = next_f(), next_f()
            if cmd == "m":
                x, y = cx + x, cy + y
            if cur:
                subpaths.append(cur)
            cur = [(x, y)]
            cx, cy = x, y
            sx, sy = x, y
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            x, y = next_f(), next_f()
            if cmd == "l":
                x, y = cx + x, cy + y
            cur.append((x, y))
            cx, cy = x, y
        elif cmd in ("H", "h"):
            x = next_f()
            cx = cx + x if cmd == "h" else x
            cur.append((cx, cy))
        elif cmd in ("V", "v"):
            y = next_f()
            cy = cy + y if cmd == "v" else y
            cur.append((cx, cy))
        elif cmd in ("C", "c"):
            vals = [next_f() for _ in range(6)]
            if cmd == "c":
                x1, y1, x2, y2, x, y = (
                    cx + vals[0], cy + vals[1], cx + vals[2], cy + vals[3], cx + vals[4], cy + vals[5]
                )
            else:
                x1, y1, x2, y2, x, y = vals
            for k in range(1, 9):
                t = k / 8.0
                mt = 1.0 - t
                px = mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x
                py = mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y
                cur.append((px, py))
            cx, cy = x, y
        elif cmd in ("Q", "q"):
            vals = [next_f() for _ in range(4)]
            if cmd == "q":
                x1, y1, x, y = cx + vals[0], cy + vals[1], cx + vals[2], cy + vals[3]
            else:
                x1, y1, x, y = vals
            for k in range(1, 7):
                t = k / 6.0
                mt = 1.0 - t
                px = mt**2 * cx + 2 * mt * t * x1 + t**2 * x
                py = mt**2 * cy + 2 * mt * t * y1 + t**2 * y
                cur.append((px, py))
            cx, cy = x, y
        elif cmd in ("A", "a"):
            _rx, _ry, _rot, _large, _sweep, x, y = [next_f() for _ in range(7)]
            if cmd == "a":
                x, y = cx + x, cy + y
            cur.append((x, y))
            cx, cy = x, y
        else:
            idx += 1
    if cur:
        subpaths.append(cur)
    return subpaths


def _walk_svg(elem: ET.Element, mat: tuple[float, ...], out: list[dict[str, Any]]) -> None:
    tag = _local_tag(elem.tag)
    if tag in _DROP_SVG_TAGS:
        return
    gid = f"{elem.attrib.get('id', '')} {elem.attrib.get('class', '')}"
    if _is_dropped_layer(gid):
        return
    xf = elem.attrib.get("transform")
    local_mat = _mul_mat(mat, _parse_svg_transform(xf)) if xf else mat

    if tag == "line":
        x1 = float(elem.attrib.get("x1", 0))
        y1 = float(elem.attrib.get("y1", 0))
        x2 = float(elem.attrib.get("x2", 0))
        y2 = float(elem.attrib.get("y2", 0))
        ax, ay = _apply_mat(local_mat, x1, y1)
        bx, by = _apply_mat(local_mat, x2, y2)
        out.append({"line": [ax, ay, bx, by]})
    elif tag == "rect":
        x = float(elem.attrib.get("x", 0))
        y = float(elem.attrib.get("y", 0))
        w = float(elem.attrib.get("width", 0))
        h = float(elem.attrib.get("height", 0))
        if w > 0 and h > 0:
            p0 = _apply_mat(local_mat, x, y)
            p1 = _apply_mat(local_mat, x + w, y)
            p2 = _apply_mat(local_mat, x + w, y + h)
            p3 = _apply_mat(local_mat, x, y + h)
            if abs(local_mat[1]) < 1e-6 and abs(local_mat[2]) < 1e-6:
                xs = [p0[0], p2[0]]
                ys = [p0[1], p2[1]]
                out.append({"rect": [min(xs), min(ys), abs(xs[1] - xs[0]), abs(ys[1] - ys[0])]})
            else:
                out.append({"polyline": [list(p0), list(p1), list(p2), list(p3), list(p0)]})
    elif tag == "circle":
        cx = float(elem.attrib.get("cx", 0))
        cy = float(elem.attrib.get("cy", 0))
        r = float(elem.attrib.get("r", 0))
        if r > 0:
            ncx, ncy = _apply_mat(local_mat, cx, cy)
            sc = math.hypot(local_mat[0], local_mat[1])
            out.append({"circle": [ncx, ncy, r * sc]})
    elif tag == "ellipse":
        cx = float(elem.attrib.get("cx", 0))
        cy = float(elem.attrib.get("cy", 0))
        rx = float(elem.attrib.get("rx", 0))
        ry = float(elem.attrib.get("ry", 0))
        if rx > 0 and ry > 0:
            pts = [
                _apply_mat(local_mat, cx + rx * math.cos(a), cy + ry * math.sin(a))
                for a in (math.radians(i * 15.0) for i in range(25))
            ]
            out.append({"polyline": [list(p) for p in pts]})
    elif tag in ("polyline", "polygon"):
        pts = [_apply_mat(local_mat, x, y) for x, y in _parse_svg_points(elem.attrib.get("points", ""))]
        if tag == "polygon" and len(pts) >= 2:
            pts.append(pts[0])
        if len(pts) >= 2:
            out.append({"polyline": [list(p) for p in pts]})
    elif tag == "path":
        for sp in _parse_svg_path(elem.attrib.get("d", "")):
            pts = [_apply_mat(local_mat, x, y) for x, y in sp]
            if len(pts) >= 2:
                out.append({"polyline": [list(p) for p in pts]})

    for child in elem:
        _walk_svg(child, local_mat, out)


def extract_svg_geometry(path: Path) -> list[dict[str, Any]]:
    """Read SVG front-elevation vectors (drops text, images, defs, and annotation groups)."""
    tree = ET.parse(path)
    root = tree.getroot()
    out: list[dict[str, Any]] = []
    _walk_svg(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), out)
    return out


# ---------------------------------------------------------------------------
# Vector PDF front-elevation extractor
# ---------------------------------------------------------------------------

def extract_pdf_geometry(path: Path, page_index: int = 0) -> list[dict[str, Any]]:
    """Extract vector line/rect/curve paths from a vector PDF page (ignores text/images)."""
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        if page_index >= len(doc):
            return []
        page = doc[page_index]
        out: list[dict[str, Any]] = []
        for drawing in page.get_drawings():
            items = drawing.get("items") or []
            for item in items:
                kind = item[0]
                if kind == "l":
                    p1, p2 = item[1], item[2]
                    out.append({"line": [float(p1.x), float(p1.y), float(p2.x), float(p2.y)]})
                elif kind == "re":
                    r = item[1]
                    rw = float(r.x1 - r.x0)
                    rh = float(r.y1 - r.y0)
                    if rw > 0 and rh > 0:
                        out.append({"rect": [float(r.x0), float(r.y0), rw, rh]})
                elif kind == "c":
                    p0, p1, p2, p3 = item[1], item[2], item[3], item[4]
                    pts = []
                    for k in range(9):
                        t = k / 8.0
                        mt = 1.0 - t
                        px = mt**3 * p0.x + 3 * mt**2 * t * p1.x + 3 * mt * t**2 * p2.x + t**3 * p3.x
                        py = mt**3 * p0.y + 3 * mt**2 * t * p1.y + 3 * mt * t**2 * p2.y + t**3 * p3.y
                        pts.append([float(px), float(py)])
                    out.append({"polyline": pts})
                elif kind == "qu":
                    q = item[1]
                    pts = [
                        [float(q.ul.x), float(q.ul.y)],
                        [float(q.ur.x), float(q.ur.y)],
                        [float(q.lr.x), float(q.lr.y)],
                        [float(q.ll.x), float(q.ll.y)],
                        [float(q.ul.x), float(q.ul.y)],
                    ]
                    out.append({"polyline": pts})
        return out
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Schema 1.0 mapping & ingestion
# ---------------------------------------------------------------------------

def _map_mounting(raw_mounting: dict[str, Any] | None, notes: str = "") -> str:
    if not isinstance(raw_mounting, dict):
        return "none"
    mtype = str(raw_mounting.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if mtype in ("din", "din_rail"):
        return "din"
    if mtype in ("panel", "duct"):
        return "panel"
    if mtype == "door":
        return "door"
    if mtype == "din_or_panel":
        if "panel only" in notes.lower():
            return "panel"
        return "din"
    if mtype in ("enclosure", "other", "field_mount", "renewal_part", ""):
        return "none"
    return "none"


def _map_category_and_library(raw_category: str, available_libs: set[str]) -> tuple[str, str]:
    token = str(raw_category or "").strip().lower().replace("-", "_").replace(" ", "_")
    if token in _CATEGORY_MAP:
        cat, lib = _CATEGORY_MAP[token]
        if lib in available_libs:
            return cat, lib
    # Fuzzy keyword fallback strictly targeting known valid library devices
    for key, (cat, lib) in _CATEGORY_MAP.items():
        if key in token and lib in available_libs:
            return cat, lib
    return ("switching.relay", "iec.relays.k_4co_24vdc")


def _positive_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def _select_front_cad_candidates(
    vendor_cad: dict[str, Any] | None, cad_dir: Path | None
) -> tuple[list[tuple[str, Path]], list[str]]:
    warnings: list[str] = []
    if not isinstance(vendor_cad, dict) or cad_dir is None:
        return ([], warnings)
    files = list(vendor_cad.get("local_files") or [])
    explicit = str(vendor_cad.get("front_view_file") or "").strip()
    if explicit:
        files = [explicit] + [f for f in files if f != explicit]
    supported: list[tuple[int, int, str, Path]] = []
    for idx, rel in enumerate(files):
        rel_str = str(rel or "").strip()
        if not rel_str:
            continue
        p = cad_dir / Path(rel_str)
        ext = p.suffix.lower()
        if not p.is_file():
            warnings.append(f"CAD file not found: {rel_str}")
            continue
        if ext in _SKIP_NON_VECTOR_EXTS:
            warnings.append(f"Skipped non-vector CAD source ({ext.lstrip('.').upper()}): {rel_str}")
            continue
        if ext in _FORMAT_PRIORITY:
            prio = -1 if (explicit and rel_str == explicit) else _FORMAT_PRIORITY[ext]
            supported.append((prio, idx, rel_str, p))
        else:
            warnings.append(f"Skipped unsupported CAD file format ({ext or 'none'}): {rel_str}")
    supported.sort(key=lambda item: (item[0], item[1]))
    return ([(rel_str, path) for _prio, _idx, rel_str, path in supported], warnings)


def _select_front_cad_file(vendor_cad: dict[str, Any] | None, cad_dir: Path | None) -> tuple[Path | None, str, list[str]]:
    candidates, warnings = _select_front_cad_candidates(vendor_cad, cad_dir)
    if candidates:
        rel_str, path = candidates[0]
        return (path, rel_str, warnings)
    return (None, "", warnings)


def _format_citation(datasheet: dict[str, Any] | None) -> str:
    if not isinstance(datasheet, dict):
        return ""
    doc_id = str(datasheet.get("document_id") or "").strip()
    page = str(datasheet.get("page_citation") or "").strip()
    if doc_id and page:
        return f"{doc_id}, {page}"
    return doc_id or page


def _resolve_source_url(datasheet: dict[str, Any] | None, vendor_cad: dict[str, Any] | None) -> str:
    for block in (datasheet, vendor_cad):
        if not isinstance(block, dict):
            continue
        url = str(block.get("source_url") or "").strip()
        if url.startswith("http://") or url.startswith("https://"):
            return url
    return ""


def import_verified_catalog(
    json_path: Path | str,
    *,
    cad_dir: Path | str | None = None,
    out_overlay: Path | str | None = None,
) -> ImportResult:
    """Parse ``verified_dimensions.json`` (schema 1.0), process vendor CAD, write YAML overlay."""
    src = Path(json_path)
    data = json.loads(src.read_text(encoding="utf-8"))
    version = str(data.get("schema_version") or "")
    if version != SCHEMA_VERSION:
        raise ValueError(f"{src}: expected schema_version '{SCHEMA_VERSION}', got '{version}'")

    resolved_cad_dir: Path | None = None
    if cad_dir is not None:
        resolved_cad_dir = Path(cad_dir)
    elif data.get("vendor_cad_dir"):
        candidate = Path(str(data["vendor_cad_dir"]))
        if candidate.is_dir():
            resolved_cad_dir = candidate
        elif (src.parent / "vendor_cad").is_dir():
            resolved_cad_dir = src.parent / "vendor_cad"

    overlay_dest = Path(out_overlay) if out_overlay is not None else src.parent / "verified_parts.yaml"
    if overlay_dest.suffix.lower() not in {".yaml", ".yml"}:
        overlay_dest = overlay_dest / "verified_parts.yaml"

    result = ImportResult(
        source_json=str(src),
        cad_dir=str(resolved_cad_dir) if resolved_cad_dir else "",
        overlay_path=str(overlay_dest),
        schema_version=version,
    )

    raw_parts = data.get("parts") or []
    if not isinstance(raw_parts, list):
        raise ValueError(f"{src}: 'parts' must be an array")

    available_libs = set(default_catalog().devices.keys())
    seen_keys: set[str] = set()

    for raw in raw_parts:
        if not isinstance(raw, dict):
            continue
        result.total_parts += 1
        manufacturer = str(raw.get("manufacturer") or "").strip()
        part_number = str(raw.get("part_number") or "").strip()
        if not manufacturer or not part_number:
            result.warnings.append(f"Skipped entry missing manufacturer or part_number: {raw!r}")
            continue

        identity = part_key(manufacturer, part_number)
        if identity in seen_keys:
            raise ValueError(f"Duplicate manufacturer + part_number in {src}: {manufacturer} {part_number}")
        seen_keys.add(identity)

        v_status = str(raw.get("verification_status") or "missing_official_doc").strip().lower()
        if v_status == "partial":
            result.partial_parts += 1

        dims_mm = raw.get("dimensions_mm") if isinstance(raw.get("dimensions_mm"), dict) else {}
        dims_in = raw.get("dimensions_in") if isinstance(raw.get("dimensions_in"), dict) else {}
        w_mm = _positive_float(dims_mm.get("width"))
        h_mm = _positive_float(dims_mm.get("height"))
        d_mm = _positive_float(dims_mm.get("depth"))

        entry = PartImportEntry(
            manufacturer=normalize_manufacturer(manufacturer),
            part_number=part_number,
            status="missing_dimensions",
            verification_status=v_status,
            width_mm=w_mm,
            height_mm=h_mm,
            depth_mm=d_mm,
        )

        # Cross-check optional dimensions_in against authoritative dimensions_mm
        for axis, mm_val in (("width", w_mm), ("height", h_mm), ("depth", d_mm)):
            in_val = _positive_float(dims_in.get(axis))
            if mm_val is not None and in_val is not None:
                diff = abs(mm_val - in_val * IN_TO_MM)
                if diff > INCH_TOL_MM:
                    entry.warnings.append(
                        f"dimensions_in.{axis} ({in_val} in = {in_val * IN_TO_MM:.2f} mm) "
                        f"disagrees with dimensions_mm.{axis} ({mm_val:.2f} mm) by {diff:.2f} mm"
                    )

        datasheet = raw.get("datasheet") if isinstance(raw.get("datasheet"), dict) else {}
        vendor_cad = raw.get("vendor_cad") if isinstance(raw.get("vendor_cad"), dict) else {}
        citation = _format_citation(datasheet)
        source_url = _resolve_source_url(datasheet, vendor_cad)
        if v_status == "verified" and not citation and not source_url:
            entry.warnings.append("verified part is missing datasheet citation / source_url")

        # Unknown dimensions stay null — never guess a size!
        if w_mm is None or h_mm is None or v_status == "missing_official_doc":
            entry.status = "missing_dimensions"
            entry.width_mm = None if w_mm is None else w_mm
            entry.height_mm = None if h_mm is None else h_mm
            entry.warnings.append("dimensions missing (width/height null or unverified); omitted from layout footprints")
            result.missing_dimensions += 1
            result.entries.append(entry)
            continue

        if not source_url:
            entry.status = "skipped"
            entry.warnings.append("missing valid http(s) source URL required by CatalogPart")
            result.warnings.append(f"{entry.manufacturer} {entry.part_number}: missing http(s) source URL")
            result.entries.append(entry)
            continue

        notes_text = str(raw.get("notes") or "")
        mounting_block = raw.get("mounting") if isinstance(raw.get("mounting"), dict) else {}
        mounting = _map_mounting(mounting_block, notes_text)
        cat, lib_id = _map_category_and_library(str(raw.get("category") or ""), available_libs)

        cutout_raw = mounting_block.get("cutout_mm")
        cutout_mm = None
        if isinstance(cutout_raw, dict) and any(
            cutout_raw.get(k) not in (None, "") for k in ("width", "height", "diameter")
        ):
            cutout_mm = {k: v for k, v in cutout_raw.items() if v is not None}

        # Extract & normalize CAD front elevation if available (try candidates in priority order;
        # any malformed/corrupt/unsupported file records a per-part warning and falls back cleanly).
        footprint_draw: list[dict[str, Any]] = []
        footprint_source = "parametric"
        cad_file_rel = ""
        candidates, cad_warns = _select_front_cad_candidates(vendor_cad, resolved_cad_dir)
        entry.warnings.extend(cad_warns)

        part_flagged_aspect = False
        for cand_rel, cand_path in candidates:
            ext = cand_path.suffix.lower()
            try:
                if ext == ".dxf":
                    raw_prims = extract_dxf_geometry(cand_path)
                    fmt = "dxf"
                elif ext == ".svg":
                    raw_prims = extract_svg_geometry(cand_path)
                    fmt = "svg"
                elif ext == ".pdf":
                    raw_prims = extract_pdf_geometry(cand_path)
                    fmt = "pdf"
                else:
                    entry.warnings.append(f"Skipped unsupported CAD file ({cand_rel})")
                    continue
            except Exception as exc:
                log.debug("CAD parse failed for %s", cand_rel, exc_info=True)
                entry.warnings.append(
                    f"CAD parse error ({cand_rel}): {type(exc).__name__}: {exc}"
                )
                continue

            if not raw_prims or not fmt:
                entry.warnings.append(f"CAD parse warning ({cand_rel}): no vector geometry extracted")
                continue

            try:
                norm_prims, metrics = normalize_cad_footprint(raw_prims, w_mm, h_mm, tol_mm=ASPECT_TOL_MM)
            except Exception as exc:
                log.debug("CAD normalization failed for %s", cand_rel, exc_info=True)
                entry.warnings.append(
                    f"CAD normalization error ({cand_rel}): {type(exc).__name__}: {exc}"
                )
                continue

            entry.cad_file = cand_rel
            entry.cad_raw_w = metrics.get("raw_w")
            entry.cad_raw_h = metrics.get("raw_h")
            entry.cad_scaled_w = metrics.get("scaled_w")
            entry.cad_scaled_h = metrics.get("scaled_h")
            entry.cad_deviation_mm = metrics.get("deviation_mm")
            if metrics.get("aspect_mismatch"):
                part_flagged_aspect = True
                entry.warnings.append(
                    f"cad_aspect_mismatch ({cand_rel}): CAD {metrics.get('raw_w')}x{metrics.get('raw_h')} "
                    f"scaled uniformly gives {metrics.get('scaled_w')}x{metrics.get('scaled_h')} mm "
                    f"vs verified {w_mm}x{h_mm} mm (dev {metrics.get('deviation_mm')} mm > {ASPECT_TOL_MM} mm); "
                    "kept verified size and fell back to parametric silhouette"
                )
                continue
            if norm_prims:
                footprint_draw = norm_prims
                footprint_source = f"cad_{fmt}"
                cad_file_rel = cand_rel
                entry.primitive_count = len(norm_prims)
                part_flagged_aspect = False
                break
            entry.warnings.append(
                f"CAD normalization failed ({cand_rel}): {metrics.get('error', 'unknown')}"
            )

        if part_flagged_aspect and not footprint_source.startswith("cad_"):
            result.flagged_aspect_mismatch += 1

        if footprint_source.startswith("cad_"):
            entry.status = "imported_cad"
            result.imported_cad += 1
        else:
            entry.status = "imported_parametric"
            result.imported_parametric += 1
        entry.footprint_source = footprint_source

        part_verified = "full" if v_status == "verified" else "partial"
        if part_verified == "full" and cat in ADJUSTABLE_CATEGORIES:
            # verified_dimensions.json holds mechanical dimensions, not amp ranges;
            # keep CatalogPart's adjustable-category rule strict by marking partial.
            part_verified = "partial"
            entry.warnings.append(
                "adjustable category lacks electrical amps_min/amps_max; stored as verified=partial"
            )

        part = CatalogPart(
            manufacturer=entry.manufacturer,
            catalog=part_number,
            library_id=lib_id,
            category=cat,
            description=str(raw.get("description") or ""),
            verified=part_verified,  # type: ignore[arg-type]
            source=source_url,
            source_date=str(raw.get("verified_at") or "")[:10],
            mounting=mounting,  # type: ignore[arg-type]
            width_mm=w_mm,
            height_mm=h_mm,
            depth_mm=d_mm,
            notes=notes_text,
            footprint_draw=footprint_draw,
            footprint_source=footprint_source,
            cad_file=cad_file_rel,
            citation=citation,
            cutout_mm=cutout_mm,
            cad_warnings=list(entry.warnings),
        )
        result.catalog_parts.append(part)
        result.entries.append(entry)

    if out_overlay is not None or result.catalog_parts:
        write_parts_overlay(overlay_dest, result.catalog_parts)

    return result


def write_parts_overlay(path: Path | str, parts: list[CatalogPart]) -> Path:
    """Write a ``kind: manufacturer_parts`` YAML overlay loadable by ``PartsCatalog``."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for part in parts:
        row: dict[str, Any] = {
            "manufacturer": part.manufacturer,
            "catalog": part.catalog,
            "library_id": part.library_id,
            "category": part.category,
            "description": part.description,
            "verified": part.verified,
            "source": part.source,
        }
        if part.source_date:
            row["source_date"] = part.source_date
        if part.mounting:
            row["mounting"] = part.mounting
        if part.width_mm is not None:
            row["width_mm"] = part.width_mm
        if part.height_mm is not None:
            row["height_mm"] = part.height_mm
        if part.depth_mm is not None:
            row["depth_mm"] = part.depth_mm
        if part.notes:
            row["notes"] = part.notes
        if part.citation:
            row["citation"] = part.citation
        if part.cad_file:
            row["cad_file"] = part.cad_file
        if part.footprint_source:
            row["footprint_source"] = part.footprint_source
        if part.footprint_draw:
            row["footprint_draw"] = part.footprint_draw
        if part.cutout_mm:
            row["cutout_mm"] = part.cutout_mm
        if part.cad_warnings:
            row["cad_warnings"] = part.cad_warnings
        rows.append(row)

    payload = {
        "kind": "manufacturer_parts",
        "version": "0.1",
        "parts": rows,
    }
    dest.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return dest


def load_overlay_into_catalog(overlay_path: Path) -> PartsCatalog:
    """Load an overlay file into a fresh ``PartsCatalog`` (useful for verification)."""
    cat = PartsCatalog()
    cat.load_file(overlay_path)
    return cat
