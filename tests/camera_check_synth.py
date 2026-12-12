"""Synthetic PanelCAD session and photorealistic panel renderer for Camera Check tests."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from panelcad.api.session import Session
from panelcad.camera_check.models import (
    CORNER_KEYS,
    LENS_SCHEMA,
    CheckSpec,
    DeviceSpec,
    normalize_stage,
)
from panelcad.core.layout import backplate_sheet_bounds
from panelcad.core.models import Component, Enclosure, Project, Rail, Sheet, WireTray

_CATEGORY_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "power.transformer": (50, 52, 56),
    "power.supply": (70, 74, 82),
    "drive.vfd": (70, 74, 82),
    "switching.contactor": (76, 78, 84),
    "protection.breaker": (56, 56, 62),
    "protection.mpcb": (56, 56, 62),
    "connection.terminal": (115, 122, 130),
}

_WIRE_COLORS_BGR: tuple[tuple[int, int, int], ...] = (
    (28, 28, 30),
    (40, 42, 195),
    (185, 92, 24),
    (34, 148, 44),
    (215, 215, 215),
    (36, 192, 218),
)


def _confirmed_props(
    ref: str,
    width_mm: float,
    height_mm: float,
    depth_mm: float,
    mount: str,
    *,
    part_number: str | None = None,
) -> dict[str, Any]:
    return {
        "envelope_confirmed": "yes",
        "envelope_confirmed_width_mm": float(width_mm),
        "envelope_confirmed_height_mm": float(height_mm),
        "envelope_confirmed_depth_mm": float(depth_mm),
        "envelope_confirmed_mount": mount,
        "width_mm": float(width_mm),
        "height_mm": float(height_mm),
        "depth_mm": float(depth_mm),
        "mount": mount,
        "din_rail": mount == "din_rail",
        "in_panel": True,
        "incabinet": True,
        "dim_source": "measured",
        "part_number": part_number or f"SYN-{ref}",
        "label": ref,
    }


def build_synthetic_panel_session(
    *,
    include_packed_row: bool = False,
    include_unready: bool = False,
) -> Session:
    """Build an in-memory PanelCAD Session with a synthetic 800x600 mm panel layout."""

    draw_scale = 0.5
    plate_w_mm = 800.0
    plate_h_mm = 600.0
    enc = Enclosure(
        x=20.0,
        y=20.0,
        width_mm=900.0,
        height_mm=700.0,
        depth_mm=250.0,
        panel_width_mm=plate_w_mm,
        panel_height_mm=plate_h_mm,
        draw_scale=draw_scale,
        sized=True,
        name="Synthetic 800x600",
    )
    bp_left, bp_top, _, _ = backplate_sheet_bounds(enc)

    def to_sheet_xy(x_mm: float, y_mm: float) -> tuple[float, float]:
        return (bp_left + x_mm * draw_scale, bp_top + y_mm * draw_scale)

    duct_inset = 45.0
    duct_w = 36.0
    h_duct_len = plate_w_mm - 2.0 * duct_inset
    v_duct_len = plate_h_mm - 2.0 * (duct_inset + duct_w)
    mid_duct_x = duct_inset + duct_w
    mid_duct_len = plate_w_mm - 2.0 * mid_duct_x

    tray_specs = [
        ("duct-top", duct_inset, duct_inset, h_duct_len, duct_w, "h"),
        (
            "duct-bot",
            duct_inset,
            plate_h_mm - duct_inset - duct_w,
            h_duct_len,
            duct_w,
            "h",
        ),
        ("duct-left", duct_inset, duct_inset + duct_w, v_duct_len, duct_w, "v"),
        (
            "duct-right",
            plate_w_mm - duct_inset - duct_w,
            duct_inset + duct_w,
            v_duct_len,
            duct_w,
            "v",
        ),
        ("duct-mid", mid_duct_x, 320.0, mid_duct_len, duct_w, "h"),
    ]
    trays: list[WireTray] = []
    for tid, x_mm, y_mm, length_mm, width_mm, orient in tray_specs:
        sx, sy = to_sheet_xy(x_mm, y_mm)
        trays.append(
            WireTray(
                id=tid,
                x=sx,
                y=sy,
                length_mm=length_mm * draw_scale,
                width_mm=width_mm * draw_scale,
                orientation=orient,
            )
        )

    rails: list[Rail] = []
    rail_x_mm = 85.0
    rail_len_mm = 630.0
    for rid, y_mm in (("rail-1", 150.0), ("rail-2", 430.0)):
        sx, sy = to_sheet_xy(rail_x_mm, y_mm)
        rails.append(
            Rail(
                id=rid,
                x=sx,
                y=sy,
                length_mm=rail_len_mm * draw_scale,
                height_mm=35.0 * draw_scale,
            )
        )

    default_devices = [
        ("T1", "iec.power.control_transformer", 85.0, 100.0, 110.0, 95.0, 110.0, "backplate"),
        ("PSU1", "iec.power.psu_24v_5a", 235.0, 105.0, 75.0, 110.0, 110.0, "din_rail"),
        ("K1", "iec.contactors.ac3_9a", 350.0, 115.0, 45.0, 80.0, 85.0, "din_rail"),
        ("K2", "iec.contactors.ac3_9a", 435.0, 115.0, 45.0, 80.0, 85.0, "din_rail"),
        ("M1", "iec.breakers.mpcb_3p", 525.0, 110.0, 55.0, 90.0, 80.0, "din_rail"),
        ("TB1", "iec.terminals.feed_through", 120.0, 405.0, 65.0, 50.0, 48.0, "din_rail"),
        ("TB2", "iec.terminals.feed_through", 230.0, 405.0, 65.0, 50.0, 48.0, "din_rail"),
    ]
    components: list[Component] = []
    for ref, lib_id, x_mm, y_mm, w_mm, h_mm, d_mm, mount in default_devices:
        sx, sy = to_sheet_xy(x_mm, y_mm)
        components.append(
            Component(
                id=ref,
                library_id=lib_id,
                x=sx,
                y=sy,
                scale=draw_scale,
                properties=_confirmed_props(ref, w_mm, h_mm, d_mm, mount),
            )
        )

    if include_packed_row:
        for ref, x_mm in (("PK1", 360.0), ("PK2", 406.0), ("PK3", 452.0)):
            sx, sy = to_sheet_xy(x_mm, 390.0)
            components.append(
                Component(
                    id=ref,
                    library_id="iec.contactors.ac3_9a",
                    x=sx,
                    y=sy,
                    scale=draw_scale,
                    properties=_confirmed_props(
                        ref,
                        45.0,
                        80.0,
                        85.0,
                        "din_rail",
                        part_number="SYN-PACK-45",
                    ),
                )
            )

    if include_unready:
        sx_gen, sy_gen = to_sheet_xy(620.0, 115.0)
        components.append(
            Component(
                id="U_GEN",
                library_id="iec.contactors.ac3_9a",
                x=sx_gen,
                y=sy_gen,
                scale=draw_scale,
                properties={"label": "U_GEN"},
            )
        )
        sx_door, sy_door = to_sheet_xy(620.0, 405.0)
        components.append(
            Component(
                id="PB_DOOR",
                library_id="iec.operators.pb_no",
                x=sx_door,
                y=sy_door,
                scale=draw_scale,
                properties={"mount": "door", "label": "PB_DOOR"},
            )
        )

    sheet = Sheet(
        id="panel-1",
        title="Synthetic Panel Layout",
        kind="panel_layout",
        enclosure=enc,
        rails=rails,
        trays=trays,
        components=components,
    )
    project = Project(name="Synthetic Camera Check Panel", sheets=[sheet])
    return Session(project)


def _device_color(dev: DeviceSpec) -> tuple[int, int, int]:
    cat = (dev.category or "").lower()
    if cat in _CATEGORY_COLORS_BGR:
        return _CATEGORY_COLORS_BGR[cat]
    for prefix, col in _CATEGORY_COLORS_BGR.items():
        if cat.startswith(prefix.split(".")[0]):
            return col
    return (72, 74, 80)


def _draw_rail(plate: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> None:
    if x1 <= x0 or y1 <= y0:
        return
    cv2.rectangle(plate, (x0, y0), (x1 - 1, y1 - 1), (222, 224, 226), -1)
    h = y1 - y0
    hat_y0 = y0 + max(1, h // 4)
    hat_y1 = y1 - max(1, h // 4)
    if hat_y1 > hat_y0:
        cv2.rectangle(plate, (x0, hat_y0), (x1 - 1, hat_y1 - 1), (175, 178, 182), -1)
    cv2.rectangle(plate, (x0, y0), (x1 - 1, y1 - 1), (156, 159, 164), 1)


def _draw_duct(
    plate: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    ppm: float,
) -> None:
    if x1 <= x0 or y1 <= y0:
        return
    cv2.rectangle(plate, (x0, y0), (x1 - 1, y1 - 1), (212, 214, 210), -1)
    cv2.rectangle(plate, (x0, y0), (x1 - 1, y1 - 1), (178, 180, 176), 1)
    step = max(8, int(round(12.0 * ppm)))
    w = x1 - x0
    h = y1 - y0
    if w >= h:
        edge = max(2, h // 6)
        for sx in range(x0 + step, x1 - step // 2, step):
            cv2.line(plate, (sx, y0 + 1), (sx, y0 + edge), (184, 186, 182), 1)
            cv2.line(plate, (sx, y1 - 1 - edge), (sx, y1 - 2), (184, 186, 182), 1)
    else:
        edge = max(2, w // 6)
        for sy in range(y0 + step, y1 - step // 2, step):
            cv2.line(plate, (x0 + 1, sy), (x0 + edge, sy), (184, 186, 182), 1)
            cv2.line(plate, (x1 - 1 - edge, sy), (x1 - 2, sy), (184, 186, 182), 1)


def _draw_device(
    plate: np.ndarray,
    dev: DeviceSpec,
    dx_mm: float,
    dy_mm: float,
    ppm: float,
    rng: np.random.Generator,
) -> None:
    x0 = int(round((dev.x_mm + dx_mm) * ppm))
    y0 = int(round((dev.y_mm + dy_mm) * ppm))
    x1 = int(round((dev.x_mm + dx_mm + dev.width_mm) * ppm))
    y1 = int(round((dev.y_mm + dy_mm + dev.height_mm) * ppm))
    h_img, w_img = plate.shape[:2]
    if x1 <= 0 or y1 <= 0 or x0 >= w_img or y0 >= h_img:
        return

    pad_px = max(8, int(round(8.0 * ppm)))
    rx0 = max(0, x0 - pad_px)
    ry0 = max(0, y0 - pad_px)
    rx1 = min(w_img, x1 + pad_px)
    ry1 = min(h_img, y1 + pad_px)
    roi = plate[ry0:ry1, rx0:rx1].astype(np.float32)
    sh_mask = np.zeros(roi.shape[:2], dtype=np.uint8)
    shift_px = max(1, int(round(1.5 * ppm)))
    cv2.rectangle(
        sh_mask,
        (x0 - rx0 + shift_px, y0 - ry0 + shift_px),
        (x1 - rx0 + shift_px, y1 - ry0 + shift_px),
        255,
        -1,
    )
    sigma = max(1.0, 2.0 * ppm)
    sh_alpha = cv2.GaussianBlur(sh_mask, (0, 0), sigma).astype(np.float32) / 255.0 * 0.16
    sh_alpha = sh_alpha[:, :, None]
    plate[ry0:ry1, rx0:rx1] = np.clip(roi * (1.0 - sh_alpha) + 105.0 * sh_alpha, 0, 255).astype(
        np.uint8
    )

    cx0 = max(0, x0)
    cy0 = max(0, y0)
    cx1 = min(w_img, x1)
    cy1 = min(h_img, y1)
    if cx1 <= cx0 or cy1 <= cy0:
        return

    col = np.array(_device_color(dev), dtype=np.float32)
    bh = cy1 - cy0
    bw = cx1 - cx0
    body = np.empty((bh, bw, 3), dtype=np.float32)
    body[:] = col
    body += rng.normal(0.0, 2.5, body.shape).astype(np.float32)
    band = max(2, bh // 12)
    body[:band] *= 0.80
    body[-band:] *= 0.80

    if bw > 24 and bh > 28:
        lbl_col = tuple(int(v) for v in np.clip(col + 42.0, 0.0, 155.0))
        lx0 = max(3, bw // 5)
        lx1 = min(bw - 3, bw - bw // 5)
        ly0 = bh // 3
        ly1 = min(bh - 3, bh // 3 + max(4, bh // 5))
        if lx1 > lx0 and ly1 > ly0:
            cv2.rectangle(body, (lx0, ly0), (lx1, ly1), lbl_col, -1)

    plate[cy0:cy1, cx0:cx1] = np.clip(body, 0, 255).astype(np.uint8)
    border_col = tuple(int(v * 0.55) for v in col)
    cv2.rectangle(plate, (cx0, cy0), (cx1 - 1, cy1 - 1), border_col, max(1, int(round(0.6 * ppm))))


def _draw_wires(
    plate: np.ndarray,
    spec: CheckSpec,
    moved: dict[str, tuple[float, float]],
    removed: set[str],
    ppm: float,
    rng: np.random.Generator,
) -> None:
    for duct in spec.ducts:
        x0 = int(round(duct.x_mm * ppm))
        y0 = int(round(duct.y_mm * ppm))
        w = int(round(duct.width_mm * ppm))
        h = int(round(duct.height_mm * ppm))
        horiz = duct.width_mm >= duct.height_mm
        n_wires = 6
        for k in range(n_wires):
            frac = (k + 1) / (n_wires + 1)
            col = _WIRE_COLORS_BGR[int(rng.integers(len(_WIRE_COLORS_BGR)))]
            th = max(1, int(round(rng.uniform(1.6, 2.6) * ppm)))
            if horiz:
                yy = int(round(y0 + frac * h))
                cv2.line(plate, (x0 + 4, yy), (x0 + w - 4, yy), col, th, cv2.LINE_AA)
            else:
                xx = int(round(x0 + frac * w))
                cv2.line(plate, (xx, y0 + 4), (xx, y0 + h - 4), col, th, cv2.LINE_AA)

    h_ducts = [d for d in spec.ducts if d.width_mm >= d.height_mm]
    for dev in spec.devices:
        if dev.ref in removed:
            continue
        dx_mm, dy_mm = moved.get(dev.ref, (0.0, 0.0))
        dev_x = dev.x_mm + dx_mm
        dev_y = dev.y_mm + dy_mm
        above = [
            d
            for d in h_ducts
            if d.y_mm + d.height_mm <= dev_y + 1.0
            and d.x_mm <= dev_x + dev.width_mm * 0.5 <= d.x_mm + d.width_mm
        ]
        if not above:
            continue
        nearest = max(above, key=lambda d: d.y_mm)
        duct_bot_mm = nearest.y_mm + nearest.height_mm
        n_drops = int(rng.integers(2, 4))
        for k in range(n_drops):
            col = _WIRE_COLORS_BGR[int(rng.integers(len(_WIRE_COLORS_BGR)))]
            th = max(1, int(round(rng.uniform(1.4, 2.3) * ppm)))
            wx = dev_x + dev.width_mm * (k + 1) / (n_drops + 1)
            p1 = (int(round(wx * ppm)), int(round((duct_bot_mm - 4.0) * ppm)))
            p2 = (
                int(round((wx + rng.uniform(-4.0, 4.0)) * ppm)),
                int(round((dev_y + 4.0) * ppm)),
            )
            cv2.line(plate, p1, p2, col, th, cv2.LINE_AA)


def _draw_hole(
    scene: np.ndarray,
    cx_mm: float,
    cy_mm: float,
    dia_mm: float,
    pad_px: int,
    ppm: float,
) -> None:
    cx = int(round(cx_mm * ppm + pad_px))
    cy = int(round(cy_mm * ppm + pad_px))
    r_bore = dia_mm * 0.5 * ppm
    r_chamfer = int(round(r_bore + 1.2 * ppm))
    cv2.circle(scene, (cx, cy), r_chamfer, (228, 230, 232), -1, cv2.LINE_AA)
    cv2.circle(scene, (cx, cy), max(1, int(round(r_bore))), (35, 35, 38), -1, cv2.LINE_AA)

    r_bolt = (13.5 * 0.5) * ppm
    angles = [math.pi / 6.0 + k * math.pi / 3.0 for k in range(6)]
    pts = np.array(
        [[cx + r_bolt * math.cos(a), cy + r_bolt * math.sin(a)] for a in angles],
        dtype=np.int32,
    )
    cv2.fillPoly(scene, [pts], (152, 154, 158), cv2.LINE_AA)
    cv2.polylines(scene, [pts], True, (88, 88, 90), max(1, int(round(0.6 * ppm))), cv2.LINE_AA)


def _apply_occlusion(
    scene: np.ndarray,
    spec: CheckSpec,
    occlusion: str | None,
    pad_px: int,
    ppm: float,
    rng: np.random.Generator,
) -> None:
    if occlusion is None:
        return

    holes = {h.corner: h for h in spec.corner_holes}

    def hole_scene_xy(corner: str) -> tuple[float, float]:
        h = holes[corner]
        return (h.x_mm * ppm + pad_px, h.y_mm * ppm + pad_px)

    if occlusion == "duct_full":
        cover_col = (216, 218, 214)
        border_col = (140, 142, 138)
        for corner in ("TL", "TR"):
            hx, hy = hole_scene_xy(corner)
            hw = int(round(26.0 * ppm))
            x0 = int(round(hx - hw))
            y0 = int(round(hy - hw))
            x1 = int(round(hx + hw))
            y1 = int(round(hy + hw))
            cv2.rectangle(scene, (x0, y0), (x1, y1), cover_col, -1)
            cv2.rectangle(scene, (x0, y0), (x1, y1), border_col, 2)
        return

    if occlusion in ("single_hole", "cover_TR"):
        hx, hy = hole_scene_xy("TR")
        hw = int(round(24.0 * ppm))
        x0 = int(round(hx - hw))
        y0 = int(round(hy - hw))
        x1 = int(round(hx + hw))
        y1 = int(round(hy + hw))
        cv2.rectangle(scene, (x0, y0), (x1, y1), (216, 218, 214), -1)
        cv2.rectangle(scene, (x0, y0), (x1, y1), (140, 142, 138), 2)
        return

    if occlusion == "wires":
        wire_cols = (
            (215, 215, 215),
            (36, 192, 218),
            (185, 92, 24),
            (40, 42, 195),
            (34, 148, 44),
            (215, 215, 215),
        )
        for corner in ("TL", "BL", "BR"):
            hx, hy = hole_scene_xy(corner)
            for k in range(6):
                off = (k - 2.5) * 3.0 * ppm
                col = wire_cols[k % len(wire_cols)]
                th = max(2, int(round(rng.uniform(3.0, 4.4) * ppm)))
                p1 = (int(round(hx - 35.0 * ppm)), int(round(hy + off - 22.0 * ppm)))
                p2 = (int(round(hx + 35.0 * ppm)), int(round(hy + off + 22.0 * ppm)))
                cv2.line(scene, p1, p2, col, th, cv2.LINE_AA)
            for k in range(3):
                off = (k - 1.0) * 5.0 * ppm
                col = wire_cols[(k + 1) % len(wire_cols)]
                th = max(2, int(round(rng.uniform(2.8, 3.8) * ppm)))
                p1 = (int(round(hx - 28.0 * ppm)), int(round(hy + off + 24.0 * ppm)))
                p2 = (int(round(hx + 28.0 * ppm)), int(round(hy + off - 24.0 * ppm)))
                cv2.line(scene, p1, p2, col, th, cv2.LINE_AA)
        return

    if occlusion == "glare":
        hx, hy = hole_scene_xy("TR")
        glare = np.zeros(scene.shape[:2], dtype=np.float32)
        cv2.ellipse(
            glare,
            (int(round(hx + 2.0 * ppm)), int(round(hy - 2.0 * ppm))),
            (int(round(28.0 * ppm)), int(round(20.0 * ppm))),
            20.0,
            0.0,
            360.0,
            1.0,
            -1,
        )
        glare = cv2.GaussianBlur(glare, (0, 0), 5.0 * ppm)[:, :, None]
        strength = np.clip(0.99 * glare, 0.0, 1.0)
        scene[:] = np.clip(
            scene.astype(np.float32) * (1.0 - strength) + 255.0 * strength,
            0.0,
            255.0,
        ).astype(np.uint8)
        return

    raise ValueError(
        f"unknown occlusion mode {occlusion!r}; expected None, 'duct_full', "
        "'single_hole', 'cover_TR', 'wires', or 'glare'"
    )


def _camera_homography(
    w_scene: int,
    h_scene: int,
    out_size: tuple[int, int],
    *,
    yaw: float,
    pitch: float,
    roll: float,
    fill: float = 0.80,
    shift: tuple[float, float] = (0.01, -0.02),
) -> tuple[np.ndarray, np.ndarray]:
    ow, oh = int(out_size[0]), int(out_size[1])
    f = 0.9 * float(ow)
    k_mat = np.array(
        [[f, 0.0, ow / 2.0], [0.0, f, oh / 2.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    rot, _ = cv2.Rodrigues(np.radians([pitch, yaw, roll]))
    z_dist = f * max(float(w_scene), float(h_scene)) / (fill * float(oh))
    center = np.array(
        [[1.0, 0.0, -w_scene / 2.0], [0.0, 1.0, -h_scene / 2.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    extr = np.column_stack([rot[:, 0], rot[:, 1], np.array([0.0, 0.0, z_dist])])
    h_cam = k_mat @ extr @ center
    h_cam = h_cam / h_cam[2, 2]
    shift_mat = np.array(
        [[1.0, 0.0, shift[0] * ow], [0.0, 1.0, shift[1] * oh], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    h_total = shift_mat @ h_cam
    h_total = h_total / h_total[2, 2]
    return h_total, k_mat


def _apply_radial_distortion(
    img: np.ndarray,
    k_mat: np.ndarray,
    k1: float,
) -> np.ndarray:
    h, w = img.shape[:2]
    gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    pts = np.stack([gx.ravel(), gy.ravel()], axis=-1).reshape(-1, 1, 2)
    dist = np.array([float(k1), 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    ideal = cv2.undistortPoints(pts, k_mat, dist, P=k_mat).reshape(h, w, 2)
    return cv2.remap(
        img,
        ideal[..., 0].copy(),
        ideal[..., 1].copy(),
        cv2.INTER_LINEAR,
        borderValue=(40, 40, 40),
    )


def _apply_photo_effects(
    img: np.ndarray,
    k_mat: np.ndarray,
    rng: np.random.Generator,
    *,
    k1: float = 0.0,
    blur: float = 1.0,
    noise: float = 3.5,
) -> np.ndarray:
    arr = img.astype(np.float32)
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    grad = 0.90 + 0.18 * (xx / float(w)) - 0.06 * (yy / float(h))
    vig = 1.0 - 0.14 * (
        ((xx - w / 2.0) / (w / 2.0)) ** 2 + ((yy - h / 2.0) / (h / 2.0)) ** 2
    )
    arr *= (grad * vig)[:, :, None]
    if blur > 0.0:
        arr = cv2.GaussianBlur(arr, (0, 0), float(blur))
    if noise > 0.0:
        arr += rng.normal(0.0, float(noise), arr.shape).astype(np.float32)
    out = np.clip(arr, 0.0, 255.0).astype(np.uint8)
    if k1 != 0.0:
        out = _apply_radial_distortion(out, k_mat, k1)
    return out


def _project_point(h_mat: np.ndarray, x: float, y: float) -> list[float]:
    vec = h_mat @ np.array([float(x), float(y), 1.0], dtype=np.float64)
    w = vec[2] if abs(vec[2]) > 1e-12 else 1e-12
    return [float(vec[0] / w), float(vec[1] / w)]


def render_synthetic_photo(
    spec: CheckSpec,
    out_path: Path | str | None = None,
    *,
    defects: Sequence[tuple[str, str, float, float]] = (),
    stage: str = "before",
    occlusion: str | None = None,
    k1: float = 0.0,
    yaw: float = -14.0,
    pitch: float = 9.0,
    roll: float = 3.0,
    out_size: tuple[int, int] = (2400, 1800),
    seed: int = 42,
    scene_ppm: float = 2.5,
) -> dict[str, Any]:
    """Render a synthetic camera frame and ground-truth metadata for a CheckSpec."""

    norm_stage = normalize_stage(stage)
    rng = np.random.default_rng(seed)

    plate_w_px = max(1, int(round(spec.plate_width_mm * scene_ppm)))
    plate_h_px = max(1, int(round(spec.plate_height_mm * scene_ppm)))
    plate = np.empty((plate_h_px, plate_w_px, 3), dtype=np.uint8)
    plate[:] = np.array((196, 200, 203), dtype=np.uint8)

    for rail in spec.rails:
        x0 = int(round(rail.x_mm * scene_ppm))
        y0 = int(round(rail.y_mm * scene_ppm))
        x1 = int(round((rail.x_mm + rail.width_mm) * scene_ppm))
        y1 = int(round((rail.y_mm + rail.height_mm) * scene_ppm))
        _draw_rail(plate, x0, y0, x1, y1)

    for duct in spec.ducts:
        x0 = int(round(duct.x_mm * scene_ppm))
        y0 = int(round(duct.y_mm * scene_ppm))
        x1 = int(round((duct.x_mm + duct.width_mm) * scene_ppm))
        y1 = int(round((duct.y_mm + duct.height_mm) * scene_ppm))
        _draw_duct(plate, x0, y0, x1, y1, scene_ppm)

    removed = {ref for kind, ref, _, _ in defects if kind == "remove"}
    moved = {ref: (float(dx), float(dy)) for kind, ref, dx, dy in defects if kind == "move"}

    for dev in spec.devices:
        if dev.ref in removed:
            continue
        dx_mm, dy_mm = moved.get(dev.ref, (0.0, 0.0))
        _draw_device(plate, dev, dx_mm, dy_mm, scene_ppm, rng)

    if norm_stage == "after":
        _draw_wires(plate, spec, moved, removed, scene_ppm, rng)

    pad_mm = 55.0
    pad_px = int(round(pad_mm * scene_ppm))
    scene = cv2.copyMakeBorder(
        plate,
        pad_px,
        pad_px,
        pad_px,
        pad_px,
        cv2.BORDER_CONSTANT,
        value=(54, 57, 61),
    )

    for hole in spec.corner_holes:
        _draw_hole(scene, hole.x_mm, hole.y_mm, hole.dia_mm, pad_px, scene_ppm)

    _apply_occlusion(scene, spec, occlusion, pad_px, scene_ppm, rng)

    ow, oh = int(out_size[0]), int(out_size[1])
    h_cam, k_mat = _camera_homography(
        scene.shape[1],
        scene.shape[0],
        (ow, oh),
        yaw=yaw,
        pitch=pitch,
        roll=roll,
        fill=0.80,
    )
    warped = cv2.warpPerspective(
        scene,
        h_cam,
        (ow, oh),
        flags=cv2.INTER_AREA,
        borderValue=(44, 47, 51),
    )
    photo = _apply_photo_effects(warped, k_mat, rng, k1=k1, blur=1.0, noise=3.5)

    saved_path: str | None = None
    if out_path is not None:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.suffix.lower() in (".jpg", ".jpeg"):
            cv2.imwrite(str(target), photo, [cv2.IMWRITE_JPEG_QUALITY, 90])
        else:
            cv2.imwrite(str(target), photo)
        saved_path = str(target)

    sx = float(plate_w_px) / float(spec.plate_width_mm)
    sy = float(plate_h_px) / float(spec.plate_height_mm)
    t_plate = np.array(
        [[sx, 0.0, float(pad_px)], [0.0, sy, float(pad_px)], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    h_gt = h_cam @ t_plate
    if abs(h_gt[2, 2]) > 1e-12:
        h_gt = h_gt / h_gt[2, 2]

    holes_px_true = {
        h.corner: _project_point(h_gt, h.x_mm, h.y_mm) for h in spec.corner_holes
    }
    plate_corners_mm = {
        "TL": (0.0, 0.0),
        "TR": (spec.plate_width_mm, 0.0),
        "BR": (spec.plate_width_mm, spec.plate_height_mm),
        "BL": (0.0, spec.plate_height_mm),
    }
    plate_corners_px_true = {
        corner: _project_point(h_gt, *plate_corners_mm[corner]) for corner in CORNER_KEYS
    }

    dist_list = [float(k1), 0.0, 0.0, 0.0, 0.0]
    k_list = [[float(v) for v in row] for row in k_mat.tolist()]
    lens_profile = {
        "schema": LENS_SCHEMA,
        "name": f"synthetic_k1_{k1:g}" if k1 != 0.0 else "synthetic_pinhole",
        "image_size": [ow, oh],
        "K": k_list,
        "dist": dist_list,
    }

    return {
        "image_bgr": photo,
        "out_path": saved_path,
        "H_plate_mm_to_photo_px": [[float(v) for v in row] for row in h_gt.tolist()],
        "K": k_list,
        "dist": dist_list,
        "image_size": [ow, oh],
        "lens_profile": lens_profile,
        "holes_px_true": holes_px_true,
        "plate_corners_px_true": plate_corners_px_true,
        "defects": [
            {"kind": str(kind), "ref": str(ref), "dx_mm": float(dx), "dy_mm": float(dy)}
            for kind, ref, dx, dy in defects
        ],
    }


def measure_registration_error_mm(
    H_est: list[list[float]],
    H_gt: list[list[float]],
    plate_w_mm: float,
    plate_h_mm: float,
    n: int = 15,
) -> dict[str, float]:
    """Measure registration error in mm across an n x n grid over the backplate."""

    if n < 2:
        raise ValueError("n must be >= 2")
    h_est_inv = np.linalg.inv(np.asarray(H_est, dtype=np.float64))
    h_gt = np.asarray(H_gt, dtype=np.float64)

    xs = np.linspace(0.0, float(plate_w_mm), n)
    ys = np.linspace(0.0, float(plate_h_mm), n)
    gx, gy = np.meshgrid(xs, ys)
    gt_mm = np.column_stack([gx.ravel(), gy.ravel(), np.ones(n * n, dtype=np.float64)])

    px_hom = (h_gt @ gt_mm.T).T
    px_hom = px_hom / px_hom[:, 2:3]
    est_hom = (h_est_inv @ px_hom.T).T
    est_mm = est_hom[:, :2] / est_hom[:, 2:3]

    dists = np.hypot(est_mm[:, 0] - gt_mm[:, 0], est_mm[:, 1] - gt_mm[:, 1])
    return {
        "mean_mm": float(np.mean(dists)),
        "p95_mm": float(np.percentile(dists, 95.0)),
        "max_mm": float(np.max(dists)),
    }
