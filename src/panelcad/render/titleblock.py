"""Sheet frame: zone coordinates + bottom information boxes.

Shared by the GUI canvas and SVG/PDF/DXF export so prints match the editor.
"""

from __future__ import annotations

import logging
import math
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from panelcad.core.models import Project, Revision, Sheet, TitleBlock
from panelcad.render.painter import Painter
from panelcad.version import __version__

log = logging.getLogger("panelcad.titleblock")

# One nameplate lookup for every sheet in a print or PDF pass. Cleared when the pass ends.
_nameplate_cache: ContextVar[dict[int, list[str]] | None] = ContextVar(
    "panelcad_title_nameplate", default=None
)

MARGIN = 8.0
ZONE = 7.0
TITLE_H = 40.0
INK = "#1a1a1a"
RULE = "#2a2a2a"
FILL = "#f7f4ea"
CELL = "#fbfaf3"
HEADER = "#ece8dc"
LOGO_W = 34.0
LOGO_PAD = 1.8
# Sheet chrome weights and lettering, millimetres. These are the sizes the
# frame, rails, zone grid, and rung numbers are drawn at.
BORDER_STROKE = 0.45
ZONE_FRAME_STROKE = 0.2
ZONE_TICK_STROKE = 0.18
RAIL_STROKE = 1.35
RAIL_LABEL_MM = 3.2
ZONE_LABEL_MM = 2.2
RUNG_NUMBER_MM = 2.0


def sheet_scale_label(sheet: Sheet, tb: TitleBlock) -> str:
    """SCALE cell. A laid-out enclosure uses its draw ratio; other sheets use the title block."""

    enc = sheet.enclosure
    if enc is not None and float(enc.draw_scale or 0) > 0 and (enc.width_mm > 1 or enc.height_mm > 1):
        from panelcad.core.layout import format_draw_ratio

        return format_draw_ratio(float(enc.draw_scale))
    return tb.scale or "NTS"


def title_block_rect(sheet: Sheet) -> tuple[float, float, float, float]:
    """Bottom information strip only (not the whole page)."""
    pw, ph = sheet.page.dimensions()
    return (MARGIN, ph - MARGIN - TITLE_H, pw - 2 * MARGIN, TITLE_H)


def body_hits_title_block(sheet: Sheet, x: float, y: float, width: float, height: float) -> bool:
    """True when a symbol body covers the title-block strip."""

    if width <= 0 or height <= 0:
        return False
    tx, ty, tw, th = title_block_rect(sheet)
    return x < tx + tw - 0.2 and x + width > tx + 0.2 and y < ty + th - 0.2 and y + height > ty + 0.2


# Schematic and I/O sheets snap to this grid. A lift has to land on it too.
SCHEMATIC_SNAP_MM = 2.5


def _snap_down(value: float, step: float = SCHEMATIC_SNAP_MM) -> float:
    """Next grid line at or below ``value``. Smaller y sits further above the title block."""

    if step <= 0:
        return value
    return math.floor((float(value) + 1e-9) / step) * step


def lift_off_title_block(
    sheet: Sheet, x: float, y: float, width: float, height: float
) -> tuple[float, float]:
    """Move a symbol up so its body sits above the title block, on the snap grid."""

    if not body_hits_title_block(sheet, x, y, width, height):
        return (x, y)
    _tx, ty, _tw, _th = title_block_rect(sheet)
    lifted = ty - height - 0.6
    return (x, _snap_down(lifted))


def working_rect(sheet: Sheet) -> tuple[float, float, float, float]:
    """Drawable schematic area above the title block, inside the zone band."""
    pw, ph = sheet.page.dimensions()
    x = MARGIN + ZONE
    y = MARGIN + ZONE
    w = pw - 2 * MARGIN - 2 * ZONE
    h = ph - 2 * MARGIN - ZONE - TITLE_H
    return (x, y, w, h)


def company_logo_rect(sheet: Sheet) -> tuple[float, float, float, float]:
    """Logo cell inside the left title-block company box (mm)."""
    _pw, ph = sheet.page.dimensions()
    x = MARGIN + LOGO_PAD
    y = ph - MARGIN - TITLE_H + LOGO_PAD
    h = TITLE_H - 2 * LOGO_PAD
    return (x, y, LOGO_W, h)


def resolve_logo(logo: str, base_dir: Path | None) -> Path | None:
    if not logo:
        return None
    raw = Path(logo)
    candidates: list[Path] = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        if base_dir is not None:
            candidates.append(base_dir / raw)
        candidates.append(Path.cwd() / raw)
    for path in candidates:
        if path.is_file():
            return path
    return None


def draw_sheet_chrome(
    painter: Painter,
    sheet: Sheet,
    *,
    drawing_style: str = "",
    catalog=None,
    project: Project | None = None,
    sheet_index: int = 0,
) -> None:
    """Border and zone ticks only — sits behind devices."""
    pw, ph = sheet.page.dimensions()
    painter.set_layer("OUTLINE")
    painter.set_stroke(INK, BORDER_STROKE)
    painter.set_fill(None)
    painter.rect(MARGIN, MARGIN, pw - 2 * MARGIN, ph - 2 * MARGIN)
    wx, wy, ww, wh = working_rect(sheet)
    painter.set_stroke("#888888", ZONE_FRAME_STROKE)
    painter.rect(wx, wy, ww, wh)
    nema_lines = False
    if project is not None and sheet.kind in {"schematic", "io"}:
        from panelcad.core.xref import xref_style

        nema_lines = xref_style(project, sheet) == "nema"
    from panelcad.core.ladder import _rails_disabled, sheet_uses_nema_rung_numbers

    _draw_zones(painter, wx, wy, ww, wh)
    rails_off = _rails_disabled(sheet)
    if not rails_off and drawing_style == "ladder" and sheet.kind == "schematic":
        draw_ladder_rails(painter, sheet, project)
        if catalog is not None:
            draw_ladder_rung_lines(painter, sheet, catalog)
    elif not rails_off and drawing_style == "ladder" and sheet.kind == "io":
        # Generated I/O sheets use the ladder rails. Rung ticks stay off; the module sets the pitch.
        draw_ladder_rails(painter, sheet, project)
    if not rails_off and drawing_style == "iec" and sheet.kind == "schematic":
        draw_iec_rails(painter, sheet, project)
    if nema_lines and project is not None and sheet_uses_nema_rung_numbers(sheet):
        draw_nema_rung_numbers(painter, project, sheet, catalog, sheet_no=sheet_index + 1)


def draw_ladder_rails(painter: Painter, sheet: Sheet, project: Project | None = None) -> None:
    """Hot (left) and return (right) rails. Labels follow the sheet, not a fixed L1/L2."""

    from panelcad.core.ladder import RAIL_INSET, _rails_disabled, ladder_rail_ys, rail_names

    if _rails_disabled(sheet):
        return

    wx, _wy, ww, _wh = working_rect(sheet)
    left = wx + RAIL_INSET
    right = wx + ww - RAIL_INSET
    top, bot = ladder_rail_ys(sheet, project)
    hot, ret = rail_names(sheet, project)
    painter.set_stroke(INK, RAIL_STROKE)
    painter.set_fill(None)
    painter.line(left, top, left, bot)
    painter.line(right, top, right, bot)
    painter.set_fill(INK)
    painter.text(left, top - 1.6, hot, RAIL_LABEL_MM, align="middle")
    painter.text(right, top - 1.6, ret, RAIL_LABEL_MM, align="middle")
    painter.set_fill(None)


def draw_iec_rails(painter: Painter, sheet: Sheet, project: Project | None = None) -> None:
    """Hot rail across the top, return rail across the bottom."""

    from panelcad.core.ladder import RAIL_INSET, _rails_disabled, iec_rail_ys, rail_names

    if _rails_disabled(sheet):
        return

    wx, _wy, ww, _wh = working_rect(sheet)
    left = wx + RAIL_INSET
    right = wx + ww - RAIL_INSET
    top, bot = iec_rail_ys(sheet)
    hot, ret = rail_names(sheet, project)
    painter.set_stroke(INK, RAIL_STROKE)
    painter.set_fill(None)
    painter.line(left, top, right, top)
    painter.line(left, bot, right, bot)
    painter.set_fill(INK)
    painter.text(left + 1.2, top - 1.2, hot, RAIL_LABEL_MM, align="start")
    painter.text(left + 1.2, bot + 3.4, ret, RAIL_LABEL_MM, align="start")
    painter.set_fill(None)


def draw_ladder_rung_lines(painter: Painter, sheet: Sheet, catalog) -> None:
    """No-op. Rungs are the wires (pin to pin). Do not paint a bus through symbols."""

    return


def draw_title_block_only(
    painter: Painter,
    project: Project,
    sheet: Sheet,
    sheet_index: int = 0,
    sheet_count: int = 1,
    base_dir: Path | None = None,
    catalog=None,
) -> None:
    pw, ph = sheet.page.dimensions()
    _draw_title_block(painter, project, sheet, sheet_index, sheet_count, pw, ph, base_dir, catalog)


def draw_sheet_frame(
    painter: Painter,
    project: Project,
    sheet: Sheet,
    sheet_index: int = 0,
    sheet_count: int = 1,
    base_dir: Path | None = None,
    catalog=None,
) -> None:
    from panelcad.core.ladder import sheet_drawing_style

    style = sheet_drawing_style(sheet, project)
    draw_sheet_chrome(
        painter,
        sheet,
        drawing_style=style,
        catalog=catalog,
        project=project,
        sheet_index=sheet_index,
    )
    draw_title_block_only(
        painter, project, sheet, sheet_index, sheet_count, base_dir, catalog=catalog
    )


def _draw_zones(
    painter: Painter,
    wx: float,
    wy: float,
    ww: float,
    wh: float,
) -> None:
    from panelcad.core.zones import zone_axes

    cols, rows, cw, rh = zone_axes(ww, wh)
    painter.set_layer("OUTLINE")
    painter.set_stroke("#b5b09f", ZONE_TICK_STROKE)
    painter.set_fill(None)
    for i in range(1, cols):
        x = wx + i * cw
        painter.line(x, wy - ZONE, x, wy)
        painter.line(x, wy + wh, x, wy + wh + ZONE)
    for j in range(1, rows):
        y = wy + j * rh
        painter.line(wx - ZONE, y, wx, y)
        painter.line(wx + ww, y, wx + ww + ZONE, y)

    painter.set_layer("TITLEBLOCK")
    for i in range(cols):
        label = str(i + 1)
        cx = wx + (i + 0.5) * cw
        painter.text(cx, wy - 2.2, label, ZONE_LABEL_MM, align="middle")
        painter.text(cx, wy + wh + 4.8, label, ZONE_LABEL_MM, align="middle")
    for j in range(rows):
        letter = chr(ord("A") + j)
        cy = wy + (j + 0.5) * rh + 1.0
        painter.text(wx - ZONE / 2, cy, letter, ZONE_LABEL_MM, align="middle")
        painter.text(wx + ww + ZONE / 2, cy, letter, ZONE_LABEL_MM, align="middle")


def _io_sheet_rung_ys(sheet: Sheet) -> list[float] | None:
    """Signal-pin Ys on a generated I/O ladder, so the line numbers sit on the rungs."""

    if getattr(sheet, "kind", "") != "io" or getattr(sheet, "drawing_style", "") != "ladder":
        return None
    if not any(
        comp.properties.get("io_module") or comp.properties.get("io_continuation") for comp in sheet.components
    ):
        return None
    ys: set[float] = set()
    for comp in sheet.components:
        if not comp.properties.get("ladder_card"):
            continue
        for ov in comp.pin_overrides.values():
            if getattr(ov, "side", "") in {"left", "right"} and float(ov.y) >= 20.0:
                ys.add(round(float(comp.y) + float(ov.y), 1))
    return sorted(ys)


def nema_rung_number_anchor(sheet: Sheet) -> tuple[float, str]:
    """Return ``(x, align)`` for left-margin NEMA rung numbers on *sheet*.

    Standard ladders reserve ``[wx, wx + RAIL_INSET]`` to the left of the L1
    rail, so rung numbers right-align at ``wx + RAIL_INSET - 2.1``. Hand-drawn
    I/O sheets paint their 24V supply bus inside that strip (``io_bus_xs()[0]``),
    so rung numbers left-align cleanly to the right of that bus instead of
    straddling the rail ink.
    """

    from panelcad.core.ladder import RAIL_INSET
    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet
    from panelcad.core.zones import zone_grid

    grid = zone_grid(sheet)
    default_x = grid.wx + RAIL_INSET - 2.1
    if is_io_sheet(sheet) and not is_generated_io_sheet(sheet):
        from panelcad.render.io_ladder import io_bus_xs

        supply_x, _zero_x = io_bus_xs()
        if grid.wx <= supply_x <= default_x + 0.5:
            return (supply_x + 1.5, "start")
    return (default_x, "end")


def draw_nema_rung_numbers(
    painter: Painter,
    project: Project,
    sheet: Sheet,
    catalog=None,
    *,
    sheet_no: int = 1,
) -> None:
    """Line numbers at the left rail: sheet*100 + rung, at 0.5 in pitch."""

    from panelcad.core.ladder import sheet_uses_nema_rung_numbers
    from panelcad.core.xref import occupied_rung_indices, resolve_settings
    from panelcad.core.zones import nema_line_from_index, rung_pitch_mm, rung_y, zone_grid

    if not sheet_uses_nema_rung_numbers(sheet):
        return

    settings = resolve_settings(project)
    pitch = rung_pitch_mm(project)
    grid = zone_grid(sheet)
    num_x, num_align = nema_rung_number_anchor(sheet)
    io_ys = _io_sheet_rung_ys(sheet)
    if io_ys is not None:
        painter.set_layer("TITLEBLOCK")
        painter.set_fill(INK)
        for index, yy in enumerate(io_ys, start=1):
            line = sheet_no * 100 + index
            painter.text(num_x, yy + 0.7, str(line), RUNG_NUMBER_MM, align=num_align)
        painter.set_fill(None)
        return
    if str(getattr(settings, "rung_numbers", "used")) == "all":
        indexes = list(range(1, grid.max_rung_index(pitch) + 1))
    else:
        indexes = sorted(occupied_rung_indices(project, sheet, catalog))
    painter.set_layer("TITLEBLOCK")
    painter.set_fill(INK)
    for index in indexes:
        line = nema_line_from_index(sheet_no, index)
        yy = rung_y(sheet, index, pitch=pitch)
        painter.text(num_x, yy + 0.7, str(line), RUNG_NUMBER_MM, align=num_align)
    painter.set_fill(None)


def _draw_title_block(
    painter: Painter,
    project: Project,
    sheet: Sheet,
    sheet_index: int,
    sheet_count: int,
    pw: float,
    ph: float,
    base_dir: Path | None = None,
    catalog=None,
) -> None:
    tb: TitleBlock = project.title_block
    x = MARGIN
    y = ph - MARGIN - TITLE_H
    w = pw - 2 * MARGIN
    h = TITLE_H

    painter.set_layer("TITLEBLOCK")
    painter.set_stroke(RULE, 0.4)
    painter.set_fill(FILL)
    painter.rect(x, y, w, h)

    company_w, center_w, meta_w = _title_columns(w)
    _company_box(painter, x, y, company_w, h, tb, sheet, base_dir, _nameplate_lines(project, catalog))
    _center_box(painter, x + company_w, y, center_w, h, project, sheet, tb)
    _meta_box(painter, x + company_w + center_w, y, meta_w, h, sheet, tb, sheet_index, sheet_count)


@contextmanager
def share_title_nameplate():
    """Reuse one title-block nameplate lookup for every sheet in a paint pass."""

    if _nameplate_cache.get() is not None:
        yield
        return
    token = _nameplate_cache.set({})
    try:
        yield
    finally:
        _nameplate_cache.reset(token)


def _nameplate_lines(project: Project, catalog) -> list[str]:
    if catalog is None:
        return []
    cache = _nameplate_cache.get()
    key = id(project)
    if cache is not None and key in cache:
        return cache[key]
    lines = _load_nameplate_lines(project, catalog)
    if cache is not None:
        cache[key] = lines
    return lines


def _load_nameplate_lines(project: Project, catalog) -> list[str]:
    """Nameplate text for the title block. A build failure leaves the block blank."""

    try:
        from panelcad.electrical.nameplate import title_block_lines

        return [line for line in title_block_lines(project, catalog) if line][:2]
    except Exception:
        log.debug("title-block nameplate lines skipped", exc_info=True)
        return []


def _company_box(
    painter: Painter,
    x: float,
    y: float,
    w: float,
    h: float,
    tb: TitleBlock,
    sheet: Sheet,
    base_dir: Path | None,
    nameplate_lines: list[str] | None = None,
) -> None:
    _outline(painter, x, y, w, h, FILL)
    lx, ly, lw, lh = company_logo_rect(sheet)
    logo_path = resolve_logo(tb.logo, base_dir)
    painter.set_stroke("#8a8678", 0.25)
    painter.set_fill(CELL)
    painter.rect(lx, ly, lw, lh)
    painter.set_fill(None)
    if logo_path is not None:
        painter.image(str(logo_path), lx + 0.8, ly + 0.8, lw - 1.6, lh - 1.6)
    else:
        painter.text(lx + lw / 2.0, ly + lh / 2.0 + 1.2, "LOGO", 2.0, align="middle")
    tx = x + LOGO_PAD + LOGO_W + 2.5
    text_w = max(12.0, w - (tx - x) - 1.6)
    painter.text(tx, y + 4.8, "COMPANY", 2.0, align="start")
    comp_lines, comp_size = _fit_cell_text(tb.company or "", text_w, 3.4, min_single=2.0, max_lines=1)
    if comp_lines:
        painter.text(tx, y + 13.2, comp_lines[0], comp_size, align="start")
    addr_lines, addr_size = _fit_cell_text(tb.address or "", text_w, 2.2, min_single=1.5, max_lines=1)
    if addr_lines:
        painter.text(tx, y + 20.2, addr_lines[0], addr_size, align="start")
    lines = [line for line in (nameplate_lines or []) if line][:2]
    if len(lines) == 1:
        np_lines, np_size = _fit_cell_text(lines[0], text_w, 1.55, min_single=1.2, max_lines=1)
        if np_lines:
            painter.text(tx, y + h - 8.4, np_lines[0], np_size, align="start")
    elif len(lines) == 2:
        np0, np0_size = _fit_cell_text(lines[0], text_w, 1.5, min_single=1.2, max_lines=1)
        np1, np1_size = _fit_cell_text(lines[1], text_w, 1.5, min_single=1.2, max_lines=1)
        if np0:
            painter.text(tx, y + h - 12.0, np0[0], np0_size, align="start")
        if np1:
            painter.text(tx, y + h - 8.2, np1[0], np1_size, align="start")
    painter.text(tx, y + h - 3.8, f"PanelCAD {__version__}", 1.8, align="start")


def _center_box(
    painter: Painter,
    x: float,
    y: float,
    w: float,
    h: float,
    project: Project,
    sheet: Sheet,
    tb: TitleBlock,
) -> None:
    _outline(painter, x, y, w, h, FILL)
    row = h / 5.0
    _info_row(painter, x, y + 0 * row, w, row, "PROJECT", project.name)
    # Blank when the scan gave no title — do not invent the sheet id (page_001).
    _info_row(painter, x, y + 1 * row, w, row, "TITLE", sheet.title or "")
    _info_row(painter, x, y + 2 * row, w, row, "DESCRIPTION", sheet.description or "")
    half = w / 2.0
    # The standard name is kept whole. A narrow sheet gives that cell the room,
    # and the letters shrink instead of being cut to an ellipsis.
    standard_w = max(half, _value_width(tb.standard or "NEMA/ANSI", 2.35) + 3.2)
    standard_w = min(standard_w, max(half, w - 24.0))
    _info_row(painter, x, y + 3 * row, w - standard_w, row, "DWG No.", tb.drawing_number)
    _info_row(painter, x + (w - standard_w), y + 3 * row, standard_w, row, "STANDARD", tb.standard, keep=True)
    _info_row(painter, x, y + 4 * row, half, row, "CUSTOMER", tb.customer)
    _info_row(painter, x + half, y + 4 * row, half, row, "LOCATION", tb.location)


def _meta_box(
    painter: Painter,
    x: float,
    y: float,
    w: float,
    h: float,
    sheet: Sheet,
    tb: TitleBlock,
    sheet_index: int,
    sheet_count: int,
) -> None:
    _outline(painter, x, y, w, h, FILL)
    table_h = 24.0
    _revision_table(painter, x, y, w, table_h, tb)
    by = y + table_h
    bh = h - table_h
    page = sheet.page
    fmt = f"{page.size.upper()} {page.orientation[:4].upper()}"
    third = w / 3.0
    half_h = bh / 2.0
    _info_row(painter, x, by, third, half_h, "SHEET", f"{sheet_index + 1} / {sheet_count}")
    _info_row(painter, x + third, by, third, half_h, "SIZE", fmt)
    _info_row(painter, x + 2 * third, by, third, half_h, "SCALE", sheet_scale_label(sheet, tb))
    _info_row(painter, x, by + half_h, third, half_h, "DRAWN", tb.drawn_by)
    _info_row(painter, x + third, by + half_h, third, half_h, "CHECKED", tb.checked_by)
    _info_row(painter, x + 2 * third, by + half_h, third, half_h, "APPROVED", tb.approved_by)


def draw_revision_table(
    painter: Painter, x: float, y: float, w: float, h: float, tb: TitleBlock
) -> None:
    """REV / DATE / DESCRIPTION / DRAWN / CHK / APP. Same cells as the sheet title block."""

    _revision_table(painter, x, y, w, h, tb)


def _revision_table(painter: Painter, x: float, y: float, w: float, h: float, tb: TitleBlock) -> None:
    cols = [("REV", 16.0), ("DATE", 28.0), ("DESCRIPTION", 0.0), ("DRAWN", 26.0), ("CHK", 22.0), ("APP", 22.0)]
    fixed = sum(c[1] for c in cols)
    min_desc = max(44.0, w * 0.42)
    if w - fixed < min_desc and fixed > 0:
        desc_w = min(w * 0.48, min_desc)
        scale = max(0.0, (w - desc_w) / fixed)
        widths = [desc_w if name == "DESCRIPTION" else ww * scale for name, ww in cols]
    else:
        desc_w = w - fixed
        widths = [desc_w if name == "DESCRIPTION" else ww for name, ww in cols]
    row_h = h / 4.0
    headers = [c[0] for c in cols]
    _row_cells(painter, x, y, widths, row_h, headers, header=True)
    revs = list(tb.revisions[:3])
    while len(revs) < 3:
        revs.append(Revision())
    for i, rev in enumerate(revs):
        values = [rev.rev, rev.date, rev.description, rev.drawn, rev.checked, rev.approved]
        _row_cells(painter, x, y + (i + 1) * row_h, widths, row_h, values, header=False)


def _value_width(text: str, size_mm: float) -> float:
    """Approximate advance of one title-block value, millimetres."""

    return len((text or "").replace("\n", " ").strip()) * max(size_mm, 1.0) * 0.52


def _title_columns(inner_w: float) -> tuple[float, float, float]:
    """Company, center, and revision widths. The center can always show NEMA/ANSI."""

    company_pref, meta_pref = 92.0, 168.0
    min_standard = _value_width("NEMA/ANSI", 2.35) + 3.2
    min_center = max(56.0, min_standard * 2.0)
    if inner_w >= company_pref + meta_pref + min_center:
        return company_pref, inner_w - company_pref - meta_pref, meta_pref
    meta = max(72.0, min(meta_pref, inner_w * 0.42))
    company = max(40.0, min(company_pref, inner_w * 0.28))
    center = inner_w - company - meta
    if center < min_standard:
        short = min_standard - center
        meta = max(48.0, meta - short)
        center = inner_w - company - meta
    if center < 16.0:
        center = max(16.0, inner_w * 0.34)
        remain = max(0.0, inner_w - center)
        company = remain * 0.35
        meta = remain - company
    return company, center, meta


_VERY_NARROW_CHARS = frozenset(" ilI1|.,:;!'`")
_NARROW_CHARS = frozenset("fjrt()-/[]{}")
_WIDE_CHARS = frozenset("mwMW@%\u2014")


def _approx_advance_mm(raw: str, size_mm: float) -> float:
    """Proportional Arial/sans fallback advance in millimetres when Qt is inactive."""

    if not raw:
        return 0.0
    scale = max(float(size_mm), 0.5)
    units = 0.0
    for ch in raw:
        if ch in _VERY_NARROW_CHARS:
            units += 0.28
        elif ch in _NARROW_CHARS:
            units += 0.36
        elif ch in _WIDE_CHARS:
            units += 0.80
        elif ch.isupper():
            units += 0.64
        else:
            units += 0.52
    return units * scale


def _measure_text_mm(text: str, size_mm: float) -> float:
    """Measured text advance in millimetres (Qt font metrics when active, else proportional)."""

    raw = (text or "").replace("\n", " ").strip()
    if not raw:
        return 0.0
    size = max(float(size_mm), 0.5)
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None and qt_core.QCoreApplication.instance() is not None:
        from panelcad.render.qt_painter import _on_gui_thread, text_advance_mm

        if _on_gui_thread():
            return text_advance_mm(raw, size, min_size_mm=0.5) * 1.03
    return _approx_advance_mm(raw, size) * 1.03


def _wrap_title_words(raw: str, budget_mm: float, size_mm: float) -> list[str]:
    """Word-wrap ``raw`` so each line stays within ``budget_mm``."""

    budget = max(4.0, float(budget_mm))

    def split_word(word: str) -> list[str]:
        if _measure_text_mm(word, size_mm) <= budget:
            return [word]
        parts: list[str] = []
        rest = word
        while rest and _measure_text_mm(rest, size_mm) > budget:
            lo, hi, best = 1, len(rest), 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if _measure_text_mm(rest[:mid], size_mm) <= budget:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            parts.append(rest[:best])
            rest = rest[best:]
        if rest:
            parts.append(rest)
        return parts or [word]

    lines: list[str] = []
    current = ""
    for word in raw.split():
        for piece in split_word(word):
            trial = f"{current} {piece}".strip() if current else piece
            if _measure_text_mm(trial, size_mm) <= budget:
                current = trial
            else:
                if current:
                    lines.append(current)
                current = piece
    if current:
        lines.append(current)
    return lines or [""]


def _ellipsize_measured(raw: str, budget_mm: float, size_mm: float) -> str:
    """Trim ``raw`` with ``…`` so the result stays within ``budget_mm``."""

    budget = max(3.0, float(budget_mm))
    if _measure_text_mm(raw, size_mm) <= budget:
        return raw
    ellipsis = "…"
    if _measure_text_mm(ellipsis, size_mm) > budget:
        return ellipsis
    lo, hi, best = 1, len(raw), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = raw[:mid].rstrip(" ,;:-") + ellipsis
        if _measure_text_mm(candidate, size_mm) <= budget:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best <= 0:
        return ellipsis
    prefix = raw[:best]
    if " " in prefix and best < len(raw) and raw[best] != " ":
        word_cut = prefix.rsplit(" ", 1)[0].rstrip(" ,;:-")
        if len(word_cut) >= max(4, int(best * 0.65)):
            cand = word_cut + ellipsis
            if _measure_text_mm(cand, size_mm) <= budget:
                return cand
    return prefix.rstrip(" ,;:-") + ellipsis


def _fit_cell_text(
    text: str,
    avail_w: float,
    base_size: float,
    *,
    min_single: float,
    max_lines: int = 1,
    wrap_start: float = 1.65,
    min_wrap: float = 1.35,
) -> tuple[list[str], float]:
    """Fit ``text`` into ``avail_w`` by shrinking first, then wrapping, then ellipsizing."""

    raw = (text or "").replace("\n", " ").strip()
    if not raw:
        return ([], base_size)
    budget = max(4.0, float(avail_w))
    if _measure_text_mm(raw, base_size) <= budget:
        return ([raw], base_size)

    size = round(base_size - 0.05, 2)
    while size >= min_single - 1e-6:
        if _measure_text_mm(raw, size) <= budget:
            return ([raw], size)
        size = round(size - 0.05, 2)

    if max_lines >= 2:
        w_size = min(wrap_start, min_single)
        while w_size >= min_wrap - 1e-6:
            lines = _wrap_title_words(raw, budget, w_size)
            if len(lines) <= max_lines and all(
                _measure_text_mm(line, w_size) <= budget for line in lines
            ):
                return (lines, w_size)
            w_size = round(w_size - 0.05, 2)
        lines = _wrap_title_words(raw, budget, min_wrap)
        kept = list(lines[: max_lines - 1])
        remainder = " ".join(lines[max_lines - 1 :])
        kept.append(_ellipsize_measured(remainder, budget, min_wrap))
        return (kept, min_wrap)

    return ([_ellipsize_measured(raw, budget, min_single)], min_single)


def _ellipsize(text: str, width_mm: float, size_mm: float) -> str:
    """Keep title-block copy inside its cell using measured advance."""

    raw = (text or "").replace("\n", " ").strip()
    if not raw:
        return ""
    return _ellipsize_measured(raw, width_mm, size_mm)


def _row_cells(
    painter: Painter,
    x: float,
    y: float,
    widths: list[float],
    h: float,
    values: list[str],
    header: bool,
) -> None:
    cx = x
    for w, val in zip(widths, values, strict=True):
        _outline(painter, cx, y, w, h, HEADER if header else CELL)
        if header:
            lines, size = _fit_cell_text(val or "", w - 2.0, 2.0, min_single=1.45, max_lines=1)
            if lines:
                painter.text(cx + w / 2.0, y + h / 2.0 + 1.1, lines[0], size, align="middle")
        else:
            can_wrap = h >= 5.5
            lines, size = _fit_cell_text(
                val or "",
                w - 2.4,
                2.3,
                min_single=1.65,
                max_lines=2 if can_wrap else 1,
                wrap_start=1.55,
                min_wrap=1.25,
            )
            if len(lines) == 1:
                painter.text(
                    cx + w / 2.0,
                    y + h / 2.0 + round(size * 0.48, 2),
                    lines[0],
                    size,
                    align="middle",
                )
            elif len(lines) >= 2:
                painter.text(cx + w / 2.0, y + h * 0.43, lines[0], size, align="middle")
                painter.text(cx + w / 2.0, y + h * 0.83, lines[1], size, align="middle")
        cx += w


def _fitted_value(text: str, width_mm: float) -> tuple[str, float]:
    """The whole string, at a smaller size when the cell is narrow."""

    raw = (text or "").replace("\n", " ").strip()
    size = 2.35
    budget = max(1.0, width_mm - 3.2)
    while raw and size > 1.15 and _measure_text_mm(raw, size) > budget:
        size = round(size - 0.05, 2)
    return raw, size


def _info_row(
    painter: Painter,
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    value: str,
    *,
    keep: bool = False,
) -> None:
    _outline(painter, x, y, w, h, CELL)
    # Label near the top of the cell; value near the bottom. Keep a clear gap so
    # AutoCAD TEXT (grows +Y from the baseline) does not sit on the next label.
    painter.text(x + 1.6, y + 2.2, label, 1.55, align="start")
    if keep:
        shown, size = _fitted_value(value or "", w)
        if shown:
            painter.text(x + 1.6, y + h - 1.15, shown, size, align="start")
        return
    can_wrap = h >= 7.5
    lines, size = _fit_cell_text(
        value or "",
        w - 3.2,
        2.35,
        min_single=1.75,
        max_lines=2 if can_wrap else 1,
        wrap_start=1.65,
        min_wrap=1.35,
    )
    if len(lines) == 1:
        painter.text(x + 1.6, y + h - 1.15, lines[0], size, align="start")
    elif len(lines) >= 2:
        y1 = y + 2.2 + 0.55 + size
        y2 = y + h - 1.05
        painter.text(x + 1.6, y1, lines[0], size, align="start")
        painter.text(x + 1.6, y2, lines[1], size, align="start")


def _outline(painter: Painter, x: float, y: float, w: float, h: float, fill: str) -> None:
    painter.set_stroke(RULE, 0.28)
    painter.set_fill(fill)
    painter.rect(x, y, w, h)
    painter.set_fill(None)
