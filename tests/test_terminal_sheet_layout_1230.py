"""Geometric regression tests for physical terminal-strip wire-label and end-stop layout."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import ezdxf
import pytest

from panelcad import Session
from panelcad.render.svg import sheet_to_svg
from panelcad.render.terminal_strip import (
    layout_physical_pages,
    physical_scene_for_sheet,
    rects_overlap,
    text_rects,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = (
    "01_dol_motor_starter.pcad.yaml",
    "02_vfd_plc_conveyor_panel.pcad.yaml",
    "03_booster_pump_control_panel.pcad.yaml",
)
# Matches the 0.7 mm clamp-bar stroke width drawn in _ink_block.
STOP_BAR_STROKE_MM = 0.7
MIN_WIRE_CLEAR_SCALE = 0.6


def _open_all_strips(session: Session) -> list[str]:
    strips = [str(row["strip"]) for row in session.list_terminal_strips()]
    for strip in strips:
        session.open_terminal_strip(strip)
    return strips


def _strip_scenes(session: Session) -> list[tuple[str, dict[str, Any]]]:
    scenes: list[tuple[str, dict[str, Any]]] = []
    for sheet in session.project.sheets:
        if sheet.kind != "terminal":
            continue
        scenes.append((sheet.id, physical_scene_for_sheet(session.project, session.catalog, sheet)))
    return scenes


def _bar_rect(
    line: tuple[float, float, float, float],
    stroke: float = STOP_BAR_STROKE_MM,
) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = (float(v) for v in line)
    half = stroke / 2.0
    return (
        min(x1, x2) - half,
        min(y1, y2) - half,
        abs(x2 - x1) + stroke,
        abs(y2 - y1) + stroke,
    )


def _rotated_glyph_rect(label: dict[str, Any]) -> tuple[float, float, float, float]:
    """Conservative drawn ink box for rotate=-90 text from its actual baseline x."""
    rx, ry, rw, rh = (float(v) for v in label["rect"])
    if abs(float(label.get("rotate") or 0.0) + 90.0) > 1e-3:
        return (rx, ry, rw, rh)
    size = max(0.9, float(label["size"]))
    base_x = float(label["x"])
    return (base_x - size * 0.90, ry, size * 1.15, rh)


def _owning_block(label: dict[str, Any], blocks: list[dict[str, Any]]) -> dict[str, Any] | None:
    lx, ly, lw, lh = (float(v) for v in label["rect"])
    lcx = lx + lw / 2.0
    lcy = ly + lh / 2.0
    role = str(label.get("role") or "")
    candidates = [
        b
        for b in blocks
        if float(b["x"]) - 0.15 <= lcx <= float(b["x"]) + float(b["w"]) + 0.15
    ]
    if not candidates:
        return None
    if role == "panel":
        above = [b for b in candidates if ly + lh <= float(b["y"]) + 2.0]
        return min(above, key=lambda b: abs(float(b["y"]) - (ly + lh))) if above else None
    if role == "field":
        below = [b for b in candidates if ly >= float(b["y"]) + float(b["h"]) - 2.0]
        return min(below, key=lambda b: abs(ly - (float(b["y"]) + float(b["h"])))) if below else None
    return min(
        candidates,
        key=lambda b: abs(lcy - (float(b["y"]) + float(b["h"]) / 2.0)),
    )


def _assert_wire_label_clearances(scene: dict[str, Any], context: str) -> None:
    scale = float(scene.get("scale") or 1.0)
    min_clear = MIN_WIRE_CLEAR_SCALE * scale
    blocks = scene.get("blocks") or []
    rails = scene.get("rails") or []
    texts = scene.get("texts") or []
    assert blocks, f"{context}: expected blocks"
    assert rails, f"{context}: expected DIN rails"

    for label in texts:
        role = str(label.get("role") or "")
        if role not in {"panel", "field"}:
            continue
        lx, ly, lw, lh = (float(v) for v in label["rect"])
        block = _owning_block(label, blocks)
        assert block is not None, f"{context}: missing owning block for {role} label {label['text']!r}"
        bx, by, bw, bh = float(block["x"]), float(block["y"]), float(block["w"]), float(block["h"])
        if role == "panel":
            clear_block = by - (ly + lh)
            assert clear_block >= min_clear - 1e-6, (
                f"{context}: panel wire label {label['text']!r} too close to block top "
                f"({clear_block:.3f} mm < {min_clear:.3f} mm)"
            )
        else:
            clear_block = ly - (by + bh)
            assert clear_block >= min_clear - 1e-6, (
                f"{context}: field wire label {label['text']!r} too close to block bottom "
                f"({clear_block:.3f} mm < {min_clear:.3f} mm)"
            )
            lcx = lx + lw / 2.0
            matching_rails = [
                r
                for r in rails
                if float(r["x"]) - 2.0 <= lcx <= float(r["x"]) + float(r["w"]) + 2.0
                and float(r["y"]) >= by + bh
            ]
            assert matching_rails, f"{context}: missing rail under field label {label['text']!r}"
            rail = min(matching_rails, key=lambda r: float(r["y"]))
            visible_rail_top = float(rail["y"]) - float(rail.get("lip") or 0.0)
            clear_rail = visible_rail_top - (ly + lh)
            assert clear_rail >= min_clear - 1e-6, (
                f"{context}: field wire label {label['text']!r} too close to rail top lip "
                f"({clear_rail:.3f} mm < {min_clear:.3f} mm, label_bottom={ly + lh:.3f}, "
                f"rail_visible_top={visible_rail_top:.3f})"
            )


def _assert_end_stop_and_block_labels(scene: dict[str, Any], context: str) -> None:
    blocks = scene.get("blocks") or []
    texts = scene.get("texts") or []
    assert blocks, f"{context}: expected blocks"

    for block in blocks:
        kind = str(block.get("kind") or "")
        bx, by, bw, bh = float(block["x"]), float(block["y"]), float(block["w"]), float(block["h"])
        owned_labels = [
            label
            for label in texts
            if str(label.get("role") or "") in {"tag", "mark"}
            and _owning_block(label, blocks) is block
        ]
        for label in owned_labels:
            for tag_name, rect in (
                ("rect", tuple(float(v) for v in label["rect"])),
                ("glyph", _rotated_glyph_rect(label)),
            ):
                lx, ly, lw, lh = rect
                assert lx >= bx - 1e-6 and lx + lw <= bx + bw + 1e-6, (
                    f"{context}: {kind} {block['ref']} {label['role']} {label['text']!r} ({tag_name}) "
                    f"exceeds block X bounds: {rect} vs [{bx:.2f}, {bx + bw:.2f}]"
                )
                assert ly >= by - 1e-6 and ly + lh <= by + bh + 1e-6, (
                    f"{context}: {kind} {block['ref']} {label['role']} {label['text']!r} ({tag_name}) "
                    f"exceeds block Y bounds: {rect} vs [{by:.2f}, {by + bh:.2f}]"
                )

        if kind != "end_stop":
            continue
        marks = block.get("marks") or []
        assert len(marks) == 2, f"{context}: end_stop {block['ref']} expected 2 clamp bars"
        bar_rects = [_bar_rect(line) for line in marks]
        for br in bar_rects:
            assert br[0] >= bx - 1e-6 and br[0] + br[2] <= bx + bw + 1e-6, (
                f"{context}: end_stop {block['ref']} clamp bar outside block X: {br}"
            )
            assert br[1] >= by - 1e-6 and br[1] + br[3] <= by + bh + 1e-6, (
                f"{context}: end_stop {block['ref']} clamp bar outside block Y: {br}"
            )
        roles = {str(label.get("role") or "") for label in owned_labels}
        assert "tag" in roles and "mark" in roles, (
            f"{context}: end_stop {block['ref']} missing tag or STOP mark: {owned_labels}"
        )
        for label in owned_labels:
            stored = tuple(float(v) for v in label["rect"])
            drawn = _rotated_glyph_rect(label)
            for br in bar_rects:
                assert not rects_overlap(stored, br, gap=0.0), (
                    f"{context}: end_stop {block['ref']} {label['text']!r} rect {stored} overlaps clamp bar {br}"
                )
                assert not rects_overlap(drawn, br, gap=0.0), (
                    f"{context}: end_stop {block['ref']} {label['text']!r} drawn ink {drawn} overlaps clamp bar {br}"
                )


def _assert_no_text_overlaps(scene: dict[str, Any], context: str) -> None:
    rects = text_rects(scene)
    for i, left in enumerate(rects):
        for right in rects[i + 1 :]:
            assert not rects_overlap(left, right, gap=0.0), (
                f"{context}: text rects overlap: {left} vs {right}"
            )


@pytest.fixture(scope="module")
def example_strip_scenes(
    tmp_path_factory: pytest.TempPathFactory,
) -> list[tuple[str, str, dict[str, Any]]]:
    base = tmp_path_factory.mktemp("terminal_examples")
    collected: list[tuple[str, str, dict[str, Any]]] = []
    for filename in EXAMPLES:
        src = ROOT / "examples" / "panels" / filename
        stem = filename.replace(".pcad.yaml", "")

        iec_copy = base / f"{stem}_iec.pcad.yaml"
        shutil.copy2(src, iec_copy)
        iec_session = Session.open(iec_copy)
        assert _open_all_strips(iec_session), f"{stem} IEC had no strips"
        for sheet_id, scene in _strip_scenes(iec_session):
            collected.append((f"{stem}-IEC", sheet_id, scene))

        nema_copy = base / f"{stem}_nema.pcad.yaml"
        orig_session = Session.open(src)
        orig_session.convert_standard("nema", out=nema_copy)
        nema_session = Session.open(nema_copy)
        assert _open_all_strips(nema_session), f"{stem} NEMA had no strips"
        for sheet_id, scene in _strip_scenes(nema_session):
            collected.append((f"{stem}-NEMA", sheet_id, scene))
    return collected


def test_shipped_example_wire_labels_clear_blocks_and_din_rail(
    example_strip_scenes: list[tuple[str, str, dict[str, Any]]],
) -> None:
    assert len(example_strip_scenes) >= 24
    for project_tag, sheet_id, scene in example_strip_scenes:
        _assert_wire_label_clearances(scene, f"{project_tag}:{sheet_id}")


def test_shipped_example_end_stops_clear_bars_and_stay_inside_blocks(
    example_strip_scenes: list[tuple[str, str, dict[str, Any]]],
) -> None:
    assert len(example_strip_scenes) >= 24
    for project_tag, sheet_id, scene in example_strip_scenes:
        _assert_end_stop_and_block_labels(scene, f"{project_tag}:{sheet_id}")


def test_shipped_example_terminal_sheets_have_no_overlapping_text(
    example_strip_scenes: list[tuple[str, str, dict[str, Any]]],
) -> None:
    assert len(example_strip_scenes) >= 24
    for project_tag, sheet_id, scene in example_strip_scenes:
        _assert_no_text_overlaps(scene, f"{project_tag}:{sheet_id}")


@pytest.mark.confirm_generic_layout
def test_reduced_scale_long_wire_labels_and_continuation_pages() -> None:
    session = Session.create("Long strip layout")
    for idx in range(1, 15):
        lib = "iec.terminals.pe_4" if idx == 7 else "iec.terminals.x_2p5"
        session.place(lib, ref=f"X1-{idx}", x=40.0, y=20.0 + idx * 12.0)
    session.set_wire_numbering(enabled=False)
    session.wire("X1-1.A", "X1-2.A", number="120VAC_HOT_1")
    session.wire("X1-1.B", "X1-2.B", number="120VAC_FLD_1")
    session.wire("X1-3.A", "X1-4.A", number="24VDC_COM")
    session.wire("X1-3.B", "X1-4.B", number="24VDC_RET_A")
    session.wire("X1-8.B", "X1-9.B", number="MOTOR_SHLD_01")
    session.jumper_terminals(["X1-5", "X1-6"])
    opened = session.open_terminal_strip("X1")
    session.add_strip_accessory("X1", "partition", after="X1-10")
    sheet = session.project.sheet(opened["sheet"])

    # Width just under 19 blocks at scale 1.0 forces reduced scale under fit_pages=1.
    sheet.page.size = "custom"
    sheet.page.width_mm = 192.0
    sheet.page.height_mm = 195.0
    fitted = layout_physical_pages(session.project, session.catalog, sheet, fit_pages=1)
    assert len(fitted) == 1
    assert float(fitted[0]["scale"]) < 0.95
    _assert_wire_label_clearances(fitted[0], "fitted:page-1")
    _assert_end_stop_and_block_labels(fitted[0], "fitted:page-1")
    _assert_no_text_overlaps(fitted[0], "fitted:page-1")

    # Narrow custom page forces continuation pages under fit_pages=None.
    sheet.page.width_mm = 130.0
    sheet.page.height_mm = 175.0
    session.open_terminal_strip("X1")
    pages = layout_physical_pages(session.project, session.catalog, sheet, fit_pages=None)
    assert len(pages) >= 2
    for idx, page in enumerate(pages, start=1):
        _assert_wire_label_clearances(page, f"continued:page-{idx}")
        _assert_end_stop_and_block_labels(page, f"continued:page-{idx}")
        _assert_no_text_overlaps(page, f"continued:page-{idx}")


def test_terminal_sheet_svg_pdf_and_dxf_consistency(tmp_path: Path) -> None:
    src = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
    copy_path = tmp_path / "conveyor.pcad.yaml"
    shutil.copy2(src, copy_path)
    session = Session.open(copy_path)
    session.open_terminal_strip("X1")
    sheet = session.project.sheet("strip-x1")
    scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
    _assert_wire_label_clearances(scene, "conveyor:strip-x1")
    _assert_end_stop_and_block_labels(scene, "conveyor:strip-x1")
    _assert_no_text_overlaps(scene, "conveyor:strip-x1")

    svg = sheet_to_svg(sheet, session.catalog, session.project)
    for token in ("120N", "STOP", "X1-PE", "TS35"):
        assert token in svg

    pdf_path = tmp_path / "strip-x1.pdf"
    session.export_pdf(pdf_path, sheet_id=sheet.id)
    assert pdf_path.stat().st_size > 500

    dxf_path = tmp_path / "strip-x1.dxf"
    session.export_dxf(dxf_path, sheet_id=sheet.id)
    doc = ezdxf.readfile(str(dxf_path))
    dxf_texts = {ent.dxf.text for ent in doc.modelspace().query("TEXT")}
    for token in ("120N", "STOP", "X1-PE", "TS35"):
        assert token in dxf_texts
