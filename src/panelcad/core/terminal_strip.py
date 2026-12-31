"""Graphical terminal strip: one schematic record, measured at catalog width.

Schematic reading order (sheet, then top to bottom, then left to right) is the
terminal order. This layout records that order at catalog block width. A long
strip continues on the next row, then on the next sheet. It is never scaled down.
The sheet picture is drawn by ``panelcad.render.terminal_strip`` from these
records (uniform blocks, one labeled group per strip). Panel packing still uses
catalog footprints, not the picture's block size.

Reordering on the strip moves those symbols into the new order, writes levels
1..n, and retags to ``STRIP-n``. ``sequence_terminal_strip`` reads the schematic
and writes the same levels (and the same tags when ``rename`` is set). After a
reorder, sequence changes nothing. Retag uses that same schematic order.

End stops, end plates, and partitions are real hardware on the panel DIN rail
(category ``connection.accessory``), packed with the terminal footprints. A
jumper is still ``properties.jumper`` on the terminal (so old files load). The
catalog pick for that span is a real BOM part, drawn on the bar.
"""

from __future__ import annotations

from typing import Any

from panelcad.core.electrical import (
    LAYOUT_KINDS,
    SCHEMATIC_KINDS,
    _apply_rename_plan,
    _device,
    _is_numeric_terminal,
    _is_spare,
    is_pe_terminal,
    terminal_identity,
    terminal_lands,
)
from panelcad.core.layout import clip_offset, footprint_size
from panelcad.core.models import Component, Project, Rail, Sheet, Wire
from panelcad.core.refs import NEMA_STANDARD, sheet_drawing_standard
from panelcad.library.catalog import Catalog, normalize_standard
from panelcad.render.titleblock import working_rect

ACCESSORIES: dict[str, tuple[str, str]] = {
    "end_plate": ("iec.accessories.end_plate", "XP"),
    "end_stop": ("iec.accessories.end_stop", "XS"),
    "partition": ("iec.accessories.partition", "XD"),
}
_TERMINAL_STANDARD_PAIRS: tuple[tuple[str, str], ...] = (
    ("iec.terminals.x_2p5", "nema.terminals.x_2p5"),
    ("iec.terminals.pe_4", "nema.terminals.pe"),
    ("iec.terminals.feed_through", "nema.terminals.feed_through"),
)
_IEC_TO_NEMA_TERMINAL: dict[str, str] = dict(_TERMINAL_STANDARD_PAIRS)
_NEMA_TO_IEC_TERMINAL: dict[str, str] = {nema: iec for iec, nema in _TERMINAL_STANDARD_PAIRS}
_KIND_ALIAS = {
    "endplate": "end_plate",
    "end_plate": "end_plate",
    "plate": "end_plate",
    "endstop": "end_stop",
    "end_stop": "end_stop",
    "stop": "end_stop",
    "partition": "partition",
    "divider": "partition",
    "separator": "partition",
}

# Fallback millimetres when a symbol has no panel footprint.
WIDTHS = {"terminal": 5.2, "end_plate": 2.5, "end_stop": 9.5, "partition": 2.0}
BLOCK_H = 47.0
HEADER = 14.0
CALLOUT = 18.0
RAIL_BAND = 16.0
ROW_GAP = 8.0


def _require_name(strip: str) -> str:
    name = str(strip or "").strip()
    if not name:
        raise ValueError("strip name is required")
    return name


def _normalize_kind(kind: str) -> str:
    token = str(kind or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _KIND_ALIAS.get(token, token)


def _end_ref(end: str) -> str:
    return str(end or "").split(".", 1)[0]


def _used_ids(project: Project) -> set[str]:
    return {comp.id for sheet in project.sheets for comp in sheet.components}


def _next_id(project: Project, prefix: str) -> str:
    used = _used_ids(project)
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def _next_pe_id(project: Project, strip: str) -> str:
    """Allocate the next unused PE terminal tag on ``strip`` (e.g. TB2-PE, TB2-PE2)."""
    used = _used_ids(project)
    first = f"{strip}-PE"
    if first not in used:
        return first
    n = 2
    while f"{strip}-PE{n}" in used:
        n += 1
    return f"{strip}-PE{n}"


def _active_sheet(session: Any) -> Sheet | None:
    getter = getattr(session, "sheet", None)
    if not callable(getter):
        return None
    try:
        return getter()
    except (KeyError, ValueError):
        return None


def _terminal_library_standard(catalog: Catalog, library_id: str) -> str:
    """Return ``'NEMA/ANSI'`` or ``'IEC'`` for standard built-in terminal ids, else ``''``."""
    lid = str(library_id or "").strip()
    if not lid:
        return ""
    if lid in _NEMA_TO_IEC_TERMINAL:
        return NEMA_STANDARD
    if lid in _IEC_TO_NEMA_TERMINAL:
        return "IEC"
    device = catalog.devices.get(lid)
    if device is not None and str(device.standard or "").strip().upper() == "OEM":
        return ""
    if lid.startswith("nema."):
        return NEMA_STANDARD
    if lid.startswith("iec."):
        return "IEC"
    return ""


def _strip_standard(
    project: Project,
    catalog: Catalog,
    strip: str = "",
    *,
    active_sheet: Sheet | None = None,
    home_sheet: Sheet | None = None,
) -> str:
    """Resolve the effective drawing standard for terminal strip operations.

    Explicit per-sheet standards on the strip or its home schematic sheet win;
    otherwise an existing strip with unanimous standard-specific terminals keeps
    its standard (preventing mixed-standard strips); otherwise the active sheet
    or project title-block standard applies.
    """
    name = str(strip or "").strip()
    strip_sheet = (
        next((s for s in _strip_pages(project, name) if int(s.strip_part or 1) == 1), None)
        if name
        else None
    )
    terms = _schematic_terminals(project, catalog, name) if name else []
    home = home_sheet if home_sheet is not None else (_home_sheet(project, terms) if terms else None)

    for candidate in (strip_sheet, home):
        if candidate is None:
            continue
        raw = str(getattr(candidate, "standard", "") or "").strip()
        if raw:
            return normalize_standard(raw, default=NEMA_STANDARD)

    if terms:
        stds = {
            std
            for _sh, comp in terms
            if (std := _terminal_library_standard(catalog, comp.library_id))
        }
        if len(stds) == 1:
            return next(iter(stds))

    if active_sheet is not None:
        raw = str(getattr(active_sheet, "standard", "") or "").strip()
        if raw:
            return normalize_standard(raw, default=NEMA_STANDARD)

    return sheet_drawing_standard(project, None)


def resolve_terminal_library_id(
    catalog: Catalog,
    library_id: str | None = None,
    *,
    standard: str = NEMA_STANDARD,
    pe: bool = False,
) -> str:
    """Map built-in standard terminal ids onto the equivalent id for ``standard``.

    Custom and vendor/OEM library ids without a known standard pair are returned
    untouched.
    """
    std = normalize_standard(standard, default=NEMA_STANDARD)
    raw = str(library_id or "").strip()
    if not raw:
        if pe:
            preferred = "nema.terminals.pe" if std == NEMA_STANDARD else "iec.terminals.pe_4"
            fallback = "iec.terminals.pe_4"
        else:
            preferred = "nema.terminals.x_2p5" if std == NEMA_STANDARD else "iec.terminals.x_2p5"
            fallback = "iec.terminals.x_2p5"
        return preferred if preferred in catalog.devices else fallback
    if std == NEMA_STANDARD:
        mapped = _IEC_TO_NEMA_TERMINAL.get(raw)
    else:
        mapped = _NEMA_TO_IEC_TERMINAL.get(raw)
    if mapped and mapped in catalog.devices:
        return mapped
    return raw


def terminal_library_id_for_strip(
    session: Any,
    strip: str,
    library_id: str | None = None,
    *,
    pe: bool = False,
) -> str:
    """Resolve the terminal library id for ``strip`` under its active standard."""
    name = _require_name(strip)
    std = _strip_standard(
        session.project,
        session.catalog,
        name,
        active_sheet=_active_sheet(session),
    )
    return resolve_terminal_library_id(session.catalog, library_id, standard=std, pe=pe)


def _is_pe_device(device: Any, library_id: str) -> bool:
    probe = Component(id="", library_id=library_id, x=0.0, y=0.0)
    return is_pe_terminal(probe, device)


def _schematic_terminals(project: Project, catalog: Catalog, strip: str) -> list[tuple[Sheet, Component]]:
    found: list[tuple[int, int, int, float, float, str, Sheet, Component]] = []
    for index, sheet in enumerate(project.sheets):
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            if str(comp.properties.get("accessory") or "").strip():
                continue
            ident = terminal_identity(comp, _device(catalog, comp))
            if ident is None or ident[0] != strip:
                continue
            raw_idx = comp.properties.get("strip_index")
            if raw_idx not in (None, ""):
                try:
                    found.append((index, 0, int(raw_idx), float(comp.x), float(comp.y), comp.id, sheet, comp))
                    continue
                except (TypeError, ValueError):
                    pass
            if sheet.kind == "terminal":
                found.append((index, 1, 0, float(comp.x), float(comp.y), comp.id, sheet, comp))
            else:
                found.append((index, 2, 0, float(comp.y), float(comp.x), comp.id, sheet, comp))
    found.sort(key=lambda row: (row[0], row[1], row[2], row[3], row[4], row[5]))
    return [(sheet, comp) for _index, _mode, _sidx, _a, _b, _ref, sheet, comp in found]


def _accessories(project: Project, strip: str) -> list[tuple[Sheet, Component]]:
    found: list[tuple[Sheet, Component]] = []
    for sheet in project.sheets:
        for comp in sheet.components:
            if str(comp.properties.get("strip") or "") != strip:
                continue
            if not str(comp.properties.get("accessory") or "").strip():
                continue
            found.append((sheet, comp))
    return found


def _caption(wires: list[Wire]) -> str:
    parts: list[str] = []
    for wire in wires:
        head = str(wire.number or wire.net or wire.label or "").strip()
        spec = wire.spec_text()
        text = " ".join(part for part in (head, spec) if part)
        if text and text not in parts:
            parts.append(text)
    return ", ".join(parts)


def _strip_pages(project: Project, name: str) -> list[Sheet]:
    pages = [sheet for sheet in project.sheets if sheet.kind == "terminal" and sheet.strip == name]
    pages.sort(key=lambda sheet: (int(sheet.strip_part or 1), sheet.id))
    return pages


def _page_sheet(project: Project, name: str) -> Sheet:
    pages = _strip_pages(project, name)
    for sheet in pages:
        if int(sheet.strip_part or 1) == 1:
            return sheet
    if pages:
        return pages[0]
    return Sheet(id="strip", kind="terminal", strip=name)


def _normalize_sheet_standard(raw: Any) -> str:
    """Return a clean non-empty sheet standard string, or ``''`` for blank/whitespace."""
    text = str(raw or "").strip()
    if not text:
        return ""
    return normalize_standard(text, default="") or text


def _resolve_strip_sheet_standard(session: Any, name: str) -> str:
    """Resolve the non-empty drawing standard to store on a terminal-strip sheet.

    Preserves an explicit standard on the strip's home sheet, unanimous
    standard-specific terminals already on the strip, or the active sheet,
    falling back to the project's drawing standard.
    """
    terms = _schematic_terminals(session.project, session.catalog, name)
    home = _home_sheet(session.project, terms) if terms else None
    active = _active_sheet(session)

    if home is not None:
        std = _normalize_sheet_standard(getattr(home, "standard", ""))
        if std:
            return std

    if terms:
        stds = {
            std
            for _sh, comp in terms
            if (std := _terminal_library_standard(session.catalog, comp.library_id))
        }
        if len(stds) == 1:
            return next(iter(stds))

    if active is not None:
        std = _normalize_sheet_standard(getattr(active, "standard", ""))
        if std:
            return std

    return sheet_drawing_standard(session.project, None)


def _ensure_strip_sheet(session: Any, name: str) -> Sheet:
    for sheet in _strip_pages(session.project, name):
        if int(sheet.strip_part or 1) == 1:
            if not _normalize_sheet_standard(getattr(sheet, "standard", "")):
                sheet.standard = _resolve_strip_sheet_standard(session, name)
            return sheet
    from panelcad.api.session import _slug

    inherited_std = _resolve_strip_sheet_standard(session, name)

    base = f"strip-{_slug(name)}"
    sid = base
    n = 2
    existing = {sheet.id for sheet in session.project.sheets}
    while sid in existing:
        sid = f"{base}-{n}"
        n += 1
    sheet = session.add_sheet(sid, title=f"Terminal strip {name}", kind="terminal", make_active=False)
    sheet.strip = name
    sheet.strip_part = 1
    sheet.standard = inherited_std
    return sheet


def _ensure_panel(session: Any) -> Sheet:
    for sheet in session.project.sheets:
        if sheet.kind == "panel_layout":
            if not sheet.rails:
                sheet.rails = [Rail(id="r1", x=40.0, y=80.0, length_mm=400.0)]
            return sheet
    existing = {sheet.id for sheet in session.project.sheets}
    sid = "panel"
    n = 2
    while sid in existing:
        sid = f"panel-{n}"
        n += 1
    return session.add_sheet(sid, title="Panel", kind="panel_layout", make_active=False)


def _block_mm(catalog: Catalog, comp: Component | None, kind: str) -> tuple[float, float]:
    if comp is not None:
        device = _device(catalog, comp)
        if device is not None:
            width, height = footprint_size(device, comp)
            if width > 0 and height > 0:
                return (float(width), float(height))
    return (WIDTHS.get(kind, 5.2), BLOCK_H)


def _ordered_parts(
    terminals: list[tuple[Sheet, Component]],
    accessories: list[Component],
) -> list[tuple[str, Component, Sheet | None]]:
    known = {comp.id for _sheet, comp in terminals}

    def acc(kind: str, end: str = "") -> list[Component]:
        rows: list[Component] = []
        for comp in accessories:
            if str(comp.properties.get("accessory") or "") != kind:
                continue
            if end and str(comp.properties.get("end") or "") != end:
                continue
            rows.append(comp)
        return rows

    by_after: dict[str, list[Component]] = {}
    loose: list[Component] = []
    for comp in acc("partition"):
        after = str(comp.properties.get("after") or "")
        if after in known:
            by_after.setdefault(after, []).append(comp)
        else:
            loose.append(comp)

    sequence: list[tuple[str, Component, Sheet | None]] = []
    for comp in acc("end_stop", "left"):
        sequence.append(("end_stop", comp, None))
    for comp in acc("end_plate", "left"):
        sequence.append(("end_plate", comp, None))
    for sheet, comp in terminals:
        sequence.append(("terminal", comp, sheet))
        for part in by_after.get(comp.id, []):
            sequence.append(("partition", part, None))
    for comp in loose:
        sequence.append(("partition", comp, None))
    for comp in acc("end_plate", "right"):
        sequence.append(("end_plate", comp, None))
    for comp in acc("end_stop", "right"):
        sequence.append(("end_stop", comp, None))
    return sequence


def _accessory_library_id(
    project: Project,
    catalog: Catalog,
    kind: str,
    strip: str = "",
    *,
    active_sheet: Sheet | None = None,
) -> str:
    default_id, _prefix = ACCESSORIES[kind]
    nema_id = f"nema.accessories.{kind}"
    if nema_id not in catalog.devices:
        return default_id
    std = _strip_standard(project, catalog, strip, active_sheet=active_sheet)
    return nema_id if std == NEMA_STANDARD else default_id


def _place_accessory(
    session: Any,
    sheet: Sheet,
    name: str,
    kind: str,
    *,
    end: str = "",
    after: str = "",
) -> tuple[str, str]:
    _default_id, prefix = ACCESSORIES[kind]
    library_id = _accessory_library_id(
        session.project,
        session.catalog,
        kind,
        name,
        active_sheet=_active_sheet(session),
    )
    ref = _next_id(session.project, prefix)
    props: dict[str, str] = {"strip": name, "accessory": kind}
    if end:
        props["end"] = end
    if after:
        props["after"] = after
    session.place(library_id, ref=ref, x=0.0, y=0.0, sheet_id=sheet.id, properties=props, snap=False)
    return ref, library_id


def _ends_present(project: Project, name: str) -> dict[str, set[str]]:
    have: dict[str, set[str]] = {"end_stop": set(), "end_plate": set()}
    for _sheet, comp in _accessories(project, name):
        kind = str(comp.properties.get("accessory") or "")
        end = str(comp.properties.get("end") or "")
        if kind in have and end in {"left", "right"}:
            have[kind].add(end)
    return have


def _ensure_ends(session: Any, name: str) -> None:
    have = _ends_present(session.project, name)
    missing = [
        (kind, end)
        for kind in ("end_stop", "end_plate")
        for end in ("left", "right")
        if end not in have[kind]
    ]
    if not missing:
        return
    sheet = _ensure_strip_sheet(session, name)
    for kind, end in missing:
        _place_accessory(session, sheet, name, kind, end=end)


def _write_levels(project: Project, catalog: Catalog, name: str) -> None:
    terminals = _schematic_terminals(project, catalog, name)
    preserved_ids: set[str] = set()
    numeric: list[Component] = []
    for _sheet, comp in terminals:
        ident = terminal_identity(comp, _device(catalog, comp))
        label = ident[1] if ident is not None else ""
        if _is_numeric_terminal(label):
            numeric.append(comp)
        else:
            preserved_ids.add(comp.id)
    level = 1
    for comp in numeric:
        while f"{name}-{level}" in preserved_ids:
            level += 1
        comp.properties["strip"] = name
        comp.properties["terminal"] = str(level)
        level += 1


def _pinned_sheet(sheet: Sheet, comp: Component, moving: set[str]) -> str | None:
    for wire in sheet.wires:
        refs = {_end_ref(wire.frm), _end_ref(wire.to)}
        if comp.id not in refs:
            continue
        for other in refs - {comp.id}:
            if other not in moving:
                return sheet.id
    return None


def _transfer_wires(src: Sheet, dest: Sheet, ref: str, dest_of: dict[str, str]) -> None:
    if src.id == dest.id:
        return
    keep: list[Wire] = []
    moved: list[Wire] = []
    for wire in src.wires:
        refs = {_end_ref(wire.frm), _end_ref(wire.to)}
        if ref not in refs:
            keep.append(wire)
            continue
        others = refs - {ref}
        if others and all(dest_of.get(other) == dest.id for other in others):
            moved.append(wire)
        else:
            keep.append(wire)
    src.wires = keep
    dest.wires.extend(moved)


def _permute_slots(project: Project, catalog: Catalog, name: str, ordered_refs: list[str]) -> None:
    """Put ``ordered_refs`` into the schematic slots the strip already occupies."""

    found = _schematic_terminals(project, catalog, name)
    by_id = {comp.id: comp for _sheet, comp in found}
    located = {comp.id: sheet for sheet, comp in found}
    slots = [(sheet.id, float(comp.x), float(comp.y)) for sheet, comp in found]
    if len(slots) != len(ordered_refs) or any(ref not in by_id for ref in ordered_refs):
        raise ValueError(f"reorder lost a terminal on {name}")
    moving = set(ordered_refs)
    dest_of: dict[str, str] = {}
    for (sid, _x, _y), ref in zip(slots, ordered_refs, strict=True):
        dest_of[ref] = _pinned_sheet(located[ref], by_id[ref], moving) or sid
    for ref, sheet in located.items():
        sheet.components = [comp for comp in sheet.components if comp.id != ref]
    for (sid, x, y), ref in zip(slots, ordered_refs, strict=True):
        del sid
        comp = by_id[ref]
        src = located[ref]
        dest = project.sheet(dest_of[ref])
        comp.x = float(x)
        comp.y = float(y)
        if src.id != dest.id:
            _transfer_wires(src, dest, ref, dest_of)
        dest.components.append(comp)


def _home_sheet(project: Project, terminals: list[tuple[Sheet, Component]]) -> Sheet | None:
    counts: dict[str, int] = {}
    for sheet, _comp in terminals:
        if sheet.kind == "terminal":
            continue
        counts[sheet.id] = counts.get(sheet.id, 0) + 1
    best: Sheet | None = None
    best_n = 0
    for sheet in project.sheets:
        n = counts.get(sheet.id, 0)
        if n > best_n:
            best = sheet
            best_n = n
    if best is not None:
        return best
    for sheet in project.sheets:
        if sheet.kind in SCHEMATIC_KINDS:
            return sheet
    return None


def _retag(session: Any, name: str) -> list[dict[str, str]]:
    """Rename numeric terminals to STRIP-n in schematic order; preserve named terminals."""

    project = session.project
    catalog = session.catalog
    ordered = _schematic_terminals(project, catalog, name)
    if not ordered:
        raise ValueError(f"no terminals on {name}")
    preserved_ids: set[str] = set()
    numeric: list[tuple[Sheet, Component]] = []
    for sheet, comp in ordered:
        ident = terminal_identity(comp, _device(catalog, comp))
        label = ident[1] if ident is not None else ""
        if _is_numeric_terminal(label):
            numeric.append((sheet, comp))
        else:
            preserved_ids.add(comp.id)
    mapping: dict[str, str] = {}
    plan: list[tuple[Sheet, str, str]] = []
    level = 1
    for sheet, comp in numeric:
        while f"{name}-{level}" in preserved_ids:
            level += 1
        new = f"{name}-{level}"
        mapping[comp.id] = new
        comp.properties["strip"] = name
        comp.properties["terminal"] = str(level)
        if comp.id != new:
            plan.append((sheet, comp.id, new))
        for page in project.sheets:
            if page.kind not in LAYOUT_KINDS:
                continue
            for foot in page.components:
                if foot.id != comp.id:
                    continue
                foot.properties["strip"] = name
                foot.properties["terminal"] = str(level)
                if foot.id != new:
                    plan.append((page, foot.id, new))
        level += 1
    renamed = _apply_rename_plan(project, plan)
    for _sheet, comp in _accessories(project, name):
        after = str(comp.properties.get("after") or "")
        mapped = mapping.get(after)
        if mapped and mapped != after:
            comp.properties["after"] = mapped
    return renamed


def has_schematic_terminal_strips(project: Project, catalog: Catalog) -> bool:
    """True when the project defines at least one terminal strip on a schematic/I/O sheet."""

    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            if str(comp.properties.get("accessory") or "").strip():
                continue
            if terminal_identity(comp, _device(catalog, comp)) is not None:
                return True
    return False


def is_stale_terminal_furniture(
    project: Project,
    catalog: Catalog,
    comp: Component,
    *,
    has_real_strips: bool | None = None,
    non_layout_ids: set[str] | None = None,
) -> bool:
    """True for auto-generated circuit terminal placeholders superseded by a real strip."""

    props = comp.properties or {}
    if not props.get("layout_furniture"):
        return False
    if str(props.get("strip") or "").strip():
        return False
    if has_real_strips is None:
        has_real_strips = has_schematic_terminal_strips(project, catalog)
    if not has_real_strips:
        return False
    if non_layout_ids is None:
        non_layout_ids = {
            c.id
            for sh in project.sheets
            if sh.kind not in LAYOUT_KINDS
            for c in sh.components
        }
    if comp.id in non_layout_ids:
        return False
    if str(props.get("layout_band") or "").strip().lower() == "terminal":
        return True
    if not props.get("layout_circuit"):
        return False
    device = _device(catalog, comp)
    if device is None:
        return False
    cat = (device.category or "").lower()
    if cat == "connection.terminal":
        return True
    acc = str(props.get("accessory") or device.properties.get("accessory") or "").strip().lower()
    return cat == "connection.accessory" and acc in {"end_stop", "end_plate", "partition"}


def _purge_stale_terminal_furniture_sheets(project: Project, catalog: Catalog) -> set[str]:
    has_real = has_schematic_terminal_strips(project, catalog)
    if not has_real:
        return set()
    non_layout_ids = {
        c.id
        for sh in project.sheets
        if sh.kind not in LAYOUT_KINDS
        for c in sh.components
    }
    purged: set[str] = set()
    for sheet in project.sheets:
        if sheet.kind not in LAYOUT_KINDS:
            continue
        kept = [
            comp
            for comp in sheet.components
            if not is_stale_terminal_furniture(
                project,
                catalog,
                comp,
                has_real_strips=True,
                non_layout_ids=non_layout_ids,
            )
        ]
        if len(kept) != len(sheet.components):
            sheet.components = kept
            purged.add(sheet.id)
    return purged


def _purge_stale_terminal_furniture(project: Project, catalog: Catalog) -> bool:
    return bool(_purge_stale_terminal_furniture_sheets(project, catalog))


def _panel_scale_for(panel: Sheet) -> float:
    enc = getattr(panel, "enclosure", None)
    if enc is None:
        return 1.0
    scale = float(getattr(enc, "draw_scale", 1.0) or 1.0)
    if scale <= 0.0 or scale >= 0.999:
        return 1.0
    # Match existing components on this sheet; only apply draw_scale when
    # placed panel devices are already scaled down to it.
    if panel.components and all(
        abs(float(getattr(c, "scale", 1.0) or 1.0) - 1.0) < 0.01 for c in panel.components
    ):
        return 1.0
    return scale


def _pick_clear_rail(
    panel: Sheet,
    total_w: float,
    max_h: float,
    clip_h: float,
    blocked: list[tuple[float, float, float, float]],
) -> tuple[Rail, float]:
    from panelcad.core.layout import rects_overlap, tray_aabb

    tray_boxes = [tray_aabb(t) for t in (panel.trays or [])]
    best_rank: tuple[int, int, int, int] | None = None
    best_choice: tuple[Rail, float] = (panel.rails[0], float(panel.rails[0].x))
    for idx, rail in enumerate(panel.rails):
        y = float(rail.y) - clip_h
        rx = float(rail.x)
        rlen = max(float(rail.length_mm), 0.0)
        cursor = rx
        guard = 0
        while guard < 40 and max_h > 0 and any(
            rects_overlap(cursor, y, max(total_w, 0.1), max_h, *box, tol=0.2) for box in blocked
        ):
            guard += 1
            hits = [
                box
                for box in blocked
                if rects_overlap(cursor, y, max(total_w, 0.1), max_h, *box, tol=0.2)
            ]
            cursor = max(box[0] + box[2] for box in hits)
        hits_tray = 1 if (
            max_h > 0
            and any(
                rects_overlap(cursor, y, max(total_w, 0.1), max_h, *tbox, tol=0.05)
                for tbox in tray_boxes
            )
        ) else 0
        overflows = 1 if (rlen > 0 and cursor + total_w > rx + rlen + 0.5) else 0
        occupied = 1 if any(
            rects_overlap(rx, y, max(rlen, total_w, 0.1), max_h, *box, tol=0.2)
            for box in blocked
        ) else 0
        is_term_rail = 0 if "terminal" in str(rail.id or "").lower() else 1
        rank = (hits_tray, overflows, occupied, is_term_rail, -float(rail.y), idx)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_choice = (rail, cursor)
    return best_choice


def _pack_strip_on_panel(
    project: Project,
    catalog: Catalog,
    name: str,
    panel: Sheet,
    *,
    allow_generic_furniture: bool = True,
) -> bool:
    from panelcad.core.layout import rects_overlap
    from panelcad.library.panel import is_layout_ready, occupies_panel_layout

    terminals = _schematic_terminals(project, catalog, name)
    pairs = _accessories(project, name)
    if not terminals and not pairs:
        return False
    records = [comp.model_copy(deep=True) for _sheet, comp in pairs]
    acc_ids = {comp.id for comp in records}
    term_ids = {comp.id for _sheet, comp in terminals}

    ready: list[tuple[str, Component, Sheet | None, bool]] = []
    for kind, src, home in _ordered_parts(terminals, records):
        device = catalog.get(src.library_id)
        if kind == "terminal":
            w_fp, h_fp = footprint_size(device, src)
            if w_fp <= 0.0 or h_fp <= 0.0:
                if not allow_generic_furniture:
                    continue
                w_mm, h_mm = _block_mm(catalog, src, kind)
                if w_mm <= 0.0 or h_mm <= 0.0:
                    continue
                ready.append((kind, src, home, True))
            elif occupies_panel_layout(device, src) and not is_layout_ready(device, src):
                if not allow_generic_furniture:
                    continue
                w_mm, h_mm = _block_mm(catalog, src, kind)
                if w_mm <= 0.0 or h_mm <= 0.0:
                    continue
                ready.append((kind, src, home, True))
            else:
                ready.append((kind, src, home, False))
        else:
            if occupies_panel_layout(device, src) and not is_layout_ready(device, src):
                continue
            ready.append((kind, src, home, False))

    if not ready:
        return False
    if not panel.rails:
        panel.rails = [Rail(id="r1", x=40.0, y=80.0, length_mm=400.0)]

    existing_clip_offsets: dict[str, float] = {
        comp.id: comp.clip_offset_mm
        for comp in panel.components
        if comp.clip_offset_mm is not None
    }
    _purge_stale_terminal_furniture(project, catalog)
    copied_acc: set[str] = {src.id for _kind, src, _home, _furn in ready if src.id in acc_ids}
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS:
            sheet.components = [
                comp
                for comp in sheet.components
                if comp.id not in term_ids
                and comp.id not in acc_ids
                and str(comp.properties.get("strip") or "") != name
            ]
        else:
            # Keep unready accessories on the strip sheet so the drawing / BOM
            # still lists them. Only the copies that landed on the panel leave.
            sheet.components = [comp for comp in sheet.components if comp.id not in copied_acc]

    scale = _panel_scale_for(panel)
    blocked: list[tuple[float, float, float, float]] = []
    for comp in panel.components:
        try:
            device = catalog.get(comp.library_id)
        except KeyError:
            continue
        width, height = footprint_size(device, comp)
        if width > 0 and height > 0:
            blocked.append((comp.x, comp.y, width, height))

    total_w = 0.0
    max_h = 0.0
    max_clip = 0.0
    for kind, src, _home, _furn in ready:
        device = catalog.get(src.library_id)
        probe = src.model_copy(deep=True)
        if probe.clip_offset_mm is None and probe.id in existing_clip_offsets:
            probe.clip_offset_mm = existing_clip_offsets[probe.id]
        if scale < 0.999 and abs(float(probe.scale or 1.0) - 1.0) < 0.01:
            probe.scale = scale
        w, h = footprint_size(device, probe)
        if w <= 0.0 or h <= 0.0:
            bw, bh = _block_mm(catalog, probe, kind)
            w = w if w > 0.0 else bw * float(probe.scale or 1.0)
            h = h if h > 0.0 else bh * float(probe.scale or 1.0)
        total_w += w
        max_h = max(max_h, h)
        max_clip = max(max_clip, clip_offset(device, probe))

    rail, cursor = _pick_clear_rail(panel, total_w, max_h, max_clip, blocked)
    for kind, src, _sheet, is_furniture in ready:
        device = catalog.get(src.library_id)
        comp = src.model_copy(deep=True)
        if comp.clip_offset_mm is None and comp.id in existing_clip_offsets:
            comp.clip_offset_mm = existing_clip_offsets[comp.id]
        if scale < 0.999 and abs(float(comp.scale or 1.0) - 1.0) < 0.01:
            comp.scale = scale
        comp.properties["strip"] = name
        if is_furniture:
            comp.properties["layout_furniture"] = True
        width, height = footprint_size(device, comp)
        if width <= 0.0 or height <= 0.0:
            bw, bh = _block_mm(catalog, comp, kind)
            if kind == "terminal":
                comp.properties["width_mm"] = bw
                comp.properties["height_mm"] = bh
                comp.properties["depth_mm"] = 48.0
                comp.properties["din_rail"] = True
                comp.properties["in_panel"] = True
                comp.properties["mount"] = "din_rail"
                comp.properties["dim_source"] = "generic"
                comp.properties["layout_furniture"] = True
            width = width if width > 0.0 else bw * float(comp.scale or 1.0)
            height = height if height > 0.0 else bh * float(comp.scale or 1.0)
        y = float(rail.y) - clip_offset(device, comp)
        step = max(float(width), 0.0)
        guard = 0
        while guard < 40 and height > 0 and any(
            rects_overlap(cursor, y, max(step, 0.1), height, *box, tol=0.2) for box in blocked
        ):
            guard += 1
            hits = [
                box
                for box in blocked
                if rects_overlap(cursor, y, max(step, 0.1), height, *box, tol=0.2)
            ]
            cursor = max(box[0] + box[2] for box in hits)
        comp.x = cursor
        comp.y = y
        panel.components.append(comp)
        if step > 0 and height > 0:
            blocked.append((comp.x, comp.y, step, height))
        cursor += step
    if cursor - float(rail.x) > float(rail.length_mm):
        rail.length_mm = cursor - float(rail.x) + 2.0
    return True


def _strip_panel_is_broken(
    project: Project,
    catalog: Catalog,
    panel: Sheet,
    strip: str,
) -> bool:
    """Detect collapsed, dropped-terminal, or duct-colliding strip auto-sync on *panel*."""

    from panelcad.core.layout import rects_overlap, tray_aabb

    terminals = _schematic_terminals(project, catalog, strip)
    if not terminals:
        return False
    term_ids = {comp.id for _sh, comp in terminals}
    strip_comps = [
        comp
        for comp in panel.components
        if str(comp.properties.get("strip") or "") == strip or comp.id in term_ids
    ]
    if not strip_comps:
        return False
    placed_terms = [comp for comp in strip_comps if comp.id in term_ids]
    stops = [
        comp
        for comp in strip_comps
        if str(comp.properties.get("accessory") or "") == "end_stop"
    ]
    # Broken signature 1: strip end stops are on panel while schematic terminals are missing.
    if stops and len(placed_terms) < len(term_ids):
        return True
    # Broken signature 2: any placed terminal has a zero-size panel footprint or
    # strip components share identical coordinates / overlap each other.
    boxes: list[tuple[float, float, float, float]] = []
    coords: list[tuple[float, float]] = []
    for comp in strip_comps:
        dev = _device(catalog, comp)
        if dev is None:
            continue
        w, h = footprint_size(dev, comp)
        if comp.id in term_ids and (w <= 0.0 or h <= 0.0):
            return True
        if w > 0.0 and h > 0.0:
            boxes.append((comp.x, comp.y, w, h))
        coords.append((float(comp.x), float(comp.y)))
    for i, a in enumerate(coords):
        for b in coords[i + 1 :]:
            if abs(a[0] - b[0]) < 0.1 and abs(a[1] - b[1]) < 0.1:
                return True
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            if rects_overlap(*a, *b, tol=0.2):
                return True
    # Broken signature 3: strip auto-sync sits on a wire duct while another rail is clear.
    tray_boxes = [tray_aabb(t) for t in (panel.trays or [])]
    if stops and tray_boxes and len(panel.rails) >= 2:
        hits_tray = any(
            rects_overlap(*box, *tbox, tol=0.05) for box in boxes for tbox in tray_boxes
        )
        if hits_tray:
            max_h = max((b[3] for b in boxes), default=BLOCK_H)
            clip_h = max(
                (
                    clip_offset(dev, comp)
                    for comp in strip_comps
                    if (dev := _device(catalog, comp)) is not None
                ),
                default=max_h * 0.5,
            )
            for rail in panel.rails:
                ry = float(rail.y) - clip_h
                if not any(
                    rects_overlap(float(rail.x), ry, max(float(rail.length_mm), 10.0), max_h, *tbox, tol=0.05)
                    for tbox in tray_boxes
                ):
                    return True
    return False


def _align_strip_accessories_standard(
    project: Project,
    catalog: Catalog,
    strip: str,
    standard: str,
) -> bool:
    """Align generic strip accessories on ``strip`` to ``standard`` (NEMA/ANSI or IEC)."""

    std = normalize_standard(standard, default=NEMA_STANDARD)
    target_prefix = "nema.accessories." if std == NEMA_STANDARD else "iec.accessories."
    other_prefix = "iec.accessories." if std == NEMA_STANDARD else "nema.accessories."
    changed = False
    for _sheet, comp in _accessories(project, strip):
        kind = str(comp.properties.get("accessory") or "").strip()
        if kind not in ACCESSORIES:
            continue
        target = f"{target_prefix}{kind}"
        if comp.library_id == f"{other_prefix}{kind}" and target in catalog.devices:
            comp.library_id = target
            changed = True
    return changed


def _normalize_strip_accessories_standard(project: Project, catalog: Catalog) -> bool:
    """Align generic strip accessories to nema.accessories.* when the strip uses NEMA terminals."""

    changed = False
    for name in _strip_names(project, catalog):
        terms = _schematic_terminals(project, catalog, name)
        if not any(str(c.library_id or "").startswith("nema.") for _sh, c in terms):
            continue
        if _align_strip_accessories_standard(project, catalog, name, NEMA_STANDARD):
            changed = True
    return changed


def panel_strips_need_reconcile(project: Project, catalog: Catalog) -> bool:
    """Fast read-only check before cloning/reconciling a saved project."""

    has_real = has_schematic_terminal_strips(project, catalog)
    if has_real:
        non_layout_ids = {
            c.id
            for sh in project.sheets
            if sh.kind not in LAYOUT_KINDS
            for c in sh.components
        }
        for sheet in project.sheets:
            if sheet.kind not in LAYOUT_KINDS:
                continue
            for comp in sheet.components:
                if is_stale_terminal_furniture(
                    project,
                    catalog,
                    comp,
                    has_real_strips=True,
                    non_layout_ids=non_layout_ids,
                ):
                    return True
    for name in _strip_names(project, catalog):
        terms = _schematic_terminals(project, catalog, name)
        if any(str(c.library_id or "").startswith("nema.") for _sh, c in terms):
            for _sh, comp in _accessories(project, name):
                kind = str(comp.properties.get("accessory") or "").strip()
                if (
                    kind in ACCESSORIES
                    and comp.library_id == f"iec.accessories.{kind}"
                    and f"nema.accessories.{kind}" in catalog.devices
                ):
                    return True
        for sheet in project.sheets:
            if sheet.kind == "panel_layout" and _strip_panel_is_broken(project, catalog, sheet, name):
                return True
    return False


def reconcile_panel_strips(project: Project, catalog: Catalog) -> bool:
    """Repair stale circuit terminal furniture and collapsed/duct-hitting strip syncs."""

    purged_sheets = _purge_stale_terminal_furniture_sheets(project, catalog)
    changed = bool(purged_sheets)
    if _normalize_strip_accessories_standard(project, catalog):
        changed = True
    for name in _strip_names(project, catalog):
        for sheet in project.sheets:
            if sheet.kind != "panel_layout":
                continue
            if sheet.id in purged_sheets or _strip_panel_is_broken(project, catalog, sheet, name):
                if _pack_strip_on_panel(project, catalog, name, sheet, allow_generic_furniture=True):
                    changed = True
    return changed


def sync_strip_panel(session: Any, strip: str) -> None:
    """Pack this strip's terminals and end hardware on the panel DIN rail."""

    name = _require_name(strip)
    project = session.project
    catalog = session.catalog
    terminals = _schematic_terminals(project, catalog, name)
    pairs = _accessories(project, name)
    if not terminals and not pairs:
        return
    records = [comp.model_copy(deep=True) for _sheet, comp in pairs]
    from panelcad.library.panel import is_layout_ready, occupies_panel_layout

    existing_panels = [sheet for sheet in project.sheets if sheet.kind in LAYOUT_KINDS]
    if not existing_panels:
        ready_occupant = any(
            occupies_panel_layout(catalog.get(src.library_id), src)
            and is_layout_ready(catalog.get(src.library_id), src)
            for _kind, src, _home in _ordered_parts(terminals, records)
        )
        if not ready_occupant:
            return
        panel = _ensure_panel(session)
        _pack_strip_on_panel(project, catalog, name, panel, allow_generic_furniture=False)
        return
    panel = existing_panels[0]
    _pack_strip_on_panel(project, catalog, name, panel, allow_generic_furniture=True)


def _sync_pages(session: Any, name: str) -> int:
    primary = _ensure_strip_sheet(session, name)
    primary.strip = name
    primary.strip_part = 1
    primary_std = _normalize_sheet_standard(getattr(primary, "standard", ""))
    if not primary_std:
        primary_std = _resolve_strip_sheet_standard(session, name)
        primary.standard = primary_std
    layout = layout_terminal_strip(session.project, session.catalog, name)
    parts = max([1, *[int(item["part"]) for item in layout["items"]]])
    from panelcad.render.terminal_strip import readable_page_count

    parts = max(parts, readable_page_count(session.project, session.catalog, primary))
    existing = {int(sheet.strip_part or 1): sheet for sheet in _strip_pages(session.project, name)}
    for part in range(2, parts + 1):
        sheet = existing.get(part)
        if sheet is None:
            sid = f"{primary.id}-{part}"
            n = part
            ids = {page.id for page in session.project.sheets}
            while sid in ids:
                n += 1
                sid = f"{primary.id}-{n}"
            sheet = session.add_sheet(
                sid,
                title=f"Terminal strip {name} ({part})",
                kind="terminal",
                make_active=False,
            )
        sheet.strip = name
        sheet.strip_part = part
        sheet.page = primary.page.model_copy(deep=True)
        if not _normalize_sheet_standard(getattr(sheet, "standard", "")):
            sheet.standard = primary_std
        if part > 1 and not str(sheet.title or "").strip():
            sheet.title = f"Terminal strip {name} ({part})"
    for sheet in list(session.project.sheets):
        if sheet.kind != "terminal" or sheet.strip != name:
            continue
        if int(sheet.strip_part or 1) > parts and not sheet.components:
            session.project.sheets = [page for page in session.project.sheets if page.id != sheet.id]
            if session.active_sheet_id == sheet.id:
                session.active_sheet_id = primary.id
    return parts


def _strip_names(project: Project, catalog: Catalog) -> list[str]:
    order: list[str] = []
    seen: set[str] = set()
    for page in project.sheets:
        if page.kind in LAYOUT_KINDS:
            continue
        for comp in page.components:
            ident = terminal_identity(comp, _device(catalog, comp))
            if ident is None or ident[0] in seen:
                continue
            seen.add(ident[0])
            order.append(ident[0])
    for row in list_terminal_strips(project, catalog):
        name = str(row.get("strip") or "")
        if name and name not in seen:
            seen.add(name)
            order.append(name)
    return order


def _terminal_sheets(project: Project) -> list[Sheet]:
    return [sheet for sheet in project.sheets if sheet.kind == "terminal"]


def _terminal_home_sheet(project: Project) -> Sheet | None:
    sheets = _terminal_sheets(project)
    if not sheets:
        return None
    primaries = [sheet for sheet in sheets if int(sheet.strip_part or 1) == 1]
    return primaries[0] if primaries else sheets[0]


def _board_key(project: Project) -> str | None:
    """Family that draws strips which do not have a sheet of their own.

    An unnamed terminal sheet is that board. Otherwise the first terminal
    sheet takes those strips, so a strip is never left off the print.
    """

    for sheet in _terminal_sheets(project):
        if int(sheet.strip_part or 1) == 1 and not str(sheet.strip or "").strip():
            return ""
    home = _terminal_home_sheet(project)
    if home is None:
        return None
    return str(home.strip or "")


def family_strips(project: Project, catalog: Catalog, key: str) -> list[str]:
    """Strips drawn by every page of one sheet family."""

    names = _strip_names(project, catalog)
    dedicated = {
        str(sheet.strip or "").strip()
        for sheet in _terminal_sheets(project)
        if str(sheet.strip or "").strip()
    }
    board = _board_key(project)
    picked: list[str] = []
    if key and (key == board or key in dedicated or key in names):
        picked.append(key)
    if board is not None and key == board:
        for name in names:
            if name == key or name in dedicated:
                continue
            picked.append(name)
    seen: set[str] = set()
    ordered: list[str] = []
    for name in picked:
        if name and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def list_terminal_strips(project: Project, catalog: Catalog) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    sheets: dict[str, str] = {}
    for sheet in project.sheets:
        if sheet.kind == "terminal" and str(sheet.strip or "").strip():
            counts.setdefault(sheet.strip, 0)
            if int(sheet.strip_part or 1) == 1:
                sheets[sheet.strip] = sheet.id
        if sheet.kind in LAYOUT_KINDS:
            for comp in sheet.components:
                acc_strip = str(comp.properties.get("strip") or "").strip()
                if acc_strip and str(comp.properties.get("accessory") or "").strip():
                    counts.setdefault(acc_strip, counts.get(acc_strip, 0))
            continue
        for comp in sheet.components:
            ident = terminal_identity(comp, _device(catalog, comp))
            if ident is not None:
                counts[ident[0]] = counts.get(ident[0], 0) + 1
            acc_strip = str(comp.properties.get("strip") or "").strip()
            if acc_strip and str(comp.properties.get("accessory") or "").strip():
                counts.setdefault(acc_strip, counts.get(acc_strip, 0))
    return [
        {"strip": name, "terminals": counts.get(name, 0), "sheet": sheets.get(name, "")}
        for name in sorted(counts)
    ]


def layout_terminal_strip(project: Project, catalog: Catalog, strip: str) -> dict[str, Any]:
    """Catalog-width blocks. Rows continue across the sheet, then onto the next sheet."""

    name = _require_name(strip)
    terminals = _schematic_terminals(project, catalog, name)
    accessories = [comp for _sheet, comp in _accessories(project, name)]
    sequence = _ordered_parts(terminals, accessories)
    page = _page_sheet(project, name)
    left, top, width, height = working_rect(page)
    right = left + width
    bottom = top + height
    content_top = top + HEADER

    raw: list[dict[str, Any]] = []
    for kind, comp, sheet in sequence:
        block_w, block_h = _block_mm(catalog, comp, kind)
        item: dict[str, Any] = {
            "kind": kind,
            "ref": comp.id,
            "library_id": comp.library_id,
            "x": 0.0,
            "y": 0.0,
            "w": block_w,
            "h": block_h,
            "level": "",
            "jumper": "",
            "spare": False,
            "pe": False,
            "internal": "",
            "external": "",
            "sheet": sheet.id if sheet is not None else "",
            "end": str(comp.properties.get("end") or ""),
            "part": 1,
            "row": 0,
        }
        if kind == "terminal" and sheet is not None:
            device = _device(catalog, comp)
            ident = terminal_identity(comp, device)
            internal, external = terminal_lands(sheet, comp, device)
            internal_text = _caption(internal) or str(comp.properties.get("wire_top") or "").strip()
            external_text = _caption(external) or str(comp.properties.get("wire_bottom") or "").strip()
            item["level"] = ident[1] if ident else ""
            item["jumper"] = str(comp.properties.get("jumper") or "")
            item["pe"] = is_pe_terminal(comp, device)
            item["internal"] = internal_text
            item["external"] = external_text
            if internal_text or external_text:
                raw_spare = str(comp.properties.get("spare") or "").strip().lower()
                item["spare"] = raw_spare in {"1", "true", "yes", "y", "spare"}
            else:
                item["spare"] = _is_spare(comp, internal, external, device) == "yes"
        raw.append(item)

    rows: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    cursor = left
    for item in raw:
        if current and cursor + float(item["w"]) > right + 0.05:
            rows.append(current)
            current = []
            cursor = left
        current.append(item)
        cursor += float(item["w"])
    if current:
        rows.append(current)

    items: list[dict[str, Any]] = []
    part = 1
    row_in_part = 0
    y_cursor = content_top + CALLOUT
    for row_blocks in rows:
        block_h = max(float(block["h"]) for block in row_blocks)
        row_bottom = y_cursor + block_h + CALLOUT + RAIL_BAND
        if row_in_part > 0 and row_bottom > bottom + 0.5:
            part += 1
            row_in_part = 0
            y_cursor = content_top + CALLOUT
        x = left
        for block in row_blocks:
            block["x"] = x
            block["y"] = y_cursor + block_h - float(block["h"])
            block["part"] = part
            block["row"] = row_in_part
            items.append(block)
            x += float(block["w"])
        y_cursor += CALLOUT + block_h + CALLOUT + RAIL_BAND + ROW_GAP
        row_in_part += 1

    jumpers: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []
    run_id = ""
    run_key: tuple[int, int] | None = None

    def _flush() -> None:
        nonlocal run, run_id, run_key
        if len(run) >= 2 and run_id:
            jumpers.append(
                {
                    "id": run_id,
                    "refs": [block["ref"] for block in run],
                    "x1": run[0]["x"] + min(1.2, run[0]["w"] * 0.2),
                    "x2": run[-1]["x"] + run[-1]["w"] - min(1.2, run[-1]["w"] * 0.2),
                    "y": run[0]["y"] + min(9.0, run[0]["h"] * 0.2),
                    "ticks": [block["x"] + block["w"] / 2.0 for block in run],
                    "part": run[0]["part"],
                    "row": run[0]["row"],
                }
            )
        run = []
        run_id = ""
        run_key = None

    for item in items:
        if item["kind"] != "terminal":
            continue
        jid = str(item["jumper"] or "")
        key = (int(item["part"]), int(item["row"]))
        if jid and jid == run_id and key == run_key:
            run.append(item)
            continue
        _flush()
        if jid:
            run = [item]
            run_id = jid
            run_key = key
    _flush()

    from panelcad.core.jumper import attach_jumper_catalog

    attach_jumper_catalog(catalog, jumpers, items, project)
    sheet_id = ""
    for candidate in _strip_pages(project, name):
        if int(candidate.strip_part or 1) == 1:
            sheet_id = candidate.id
            break
    return {
        "strip": name,
        "sheet": sheet_id,
        "parts": part if items else 1,
        "items": items,
        "jumpers": jumpers,
    }


def open_terminal_strip(session: Any, strip: str) -> dict[str, Any]:
    name = _require_name(strip)
    active = _active_sheet(session)
    standard = _strip_standard(session.project, session.catalog, name, active_sheet=active)
    sheet = _ensure_strip_sheet(session, name)
    _ensure_ends(session, name)
    _align_strip_accessories_standard(session.project, session.catalog, name, standard)
    sync_strip_panel(session, name)
    _sync_pages(session, name)
    session.set_active_sheet(sheet.id)
    return layout_terminal_strip(session.project, session.catalog, name)


def add_terminal(
    session: Any,
    strip: str,
    library_id: str | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    name = _require_name(strip)
    catalog = session.catalog
    active = _active_sheet(session)
    standard = _strip_standard(session.project, catalog, name, active_sheet=active)
    resolved_id = resolve_terminal_library_id(catalog, library_id, standard=standard)
    device = catalog.get(resolved_id)
    terminals = _schematic_terminals(session.project, catalog, name)
    after_ref = str(after or "").strip()
    ids = [comp.id for _sheet, comp in terminals]
    if after_ref and after_ref not in ids:
        raise ValueError(f"no terminal {after_ref} on {name}")
    home = _home_sheet(session.project, terminals)
    if home is None:
        home = _ensure_strip_sheet(session, name)
    slots = [(sheet.id, float(comp.x), float(comp.y)) for sheet, comp in terminals]
    if slots:
        last_sid, last_x, last_y = slots[-1]
        del last_sid
        extra = (home.id, last_x, last_y + 28.0)
    else:
        extra = (home.id, 40.0, 40.0)
    slots.append(extra)
    is_pe = _is_pe_device(device, resolved_id)
    if is_pe:
        ref = _next_pe_id(session.project, name)
        props: dict[str, Any] = {"strip": name}
    else:
        ref = _next_id(session.project, f"{name}-")
        props = {"strip": name, "terminal": "0"}
    if after_ref:
        ids.insert(ids.index(after_ref) + 1, ref)
    else:
        ids.append(ref)
    session.place(
        resolved_id,
        ref=ref,
        x=extra[1],
        y=extra[2],
        sheet_id=home.id,
        properties=props,
        snap=False,
    )
    _permute_slots(session.project, catalog, name, ids)
    if not is_pe:
        _write_levels(session.project, catalog, name)
    _align_strip_accessories_standard(session.project, catalog, name, standard)
    sync_strip_panel(session, name)
    _sync_pages(session, name)
    placed = None
    placed_sheet = home.id
    for sheet, comp in _schematic_terminals(session.project, catalog, name):
        if comp.id == ref:
            placed = comp
            placed_sheet = sheet.id
            break
    if placed is None:
        raise ValueError(f"could not place {ref} on {name}")
    ident = terminal_identity(placed, device)
    terminal_label = str(placed.properties.get("terminal") or (ident[1] if ident else ""))
    return {
        "ref": ref,
        "strip": name,
        "terminal": terminal_label,
        "sheet": placed_sheet,
        "library_id": resolved_id,
    }


def _order_and_retag(session: Any, name: str, refs: list[str]) -> dict[str, Any]:
    _permute_slots(session.project, session.catalog, name, refs)
    renamed = _retag(session, name)
    sync_strip_panel(session, name)
    _sync_pages(session, name)
    return {
        "renamed": renamed,
        "layout": layout_terminal_strip(session.project, session.catalog, name),
    }


def reorder_terminals(session: Any, strip: str, refs: list[str]) -> dict[str, Any]:
    """Move schematic symbols into ``refs`` order, then retag STRIP-n to match."""

    name = _require_name(strip)
    want = [str(ref).strip() for ref in refs if str(ref).strip()]
    have = [comp.id for _sheet, comp in _schematic_terminals(session.project, session.catalog, name)]
    if not have:
        raise ValueError(f"no terminals on {name}")
    if len(want) != len(set(want)):
        raise ValueError("reorder list has a duplicate ref")
    missing = [ref for ref in have if ref not in set(want)]
    extra = [ref for ref in want if ref not in set(have)]
    if missing or extra or len(want) != len(have):
        detail: list[str] = []
        if missing:
            detail.append("missing " + ", ".join(missing))
        if extra:
            detail.append("not on this strip: " + ", ".join(extra))
        raise ValueError(f"reorder must list every terminal on {name} ({'; '.join(detail)})")
    return _order_and_retag(session, name, want)["layout"]


def move_terminal(session: Any, strip: str, ref: str, direction: str) -> dict[str, Any]:
    name = _require_name(strip)
    token = str(direction or "").strip().lower()
    if token in {"earlier", "left", "up", "-1"}:
        delta = -1
    elif token in {"later", "right", "down", "1", "+1"}:
        delta = 1
    else:
        raise ValueError("direction must be earlier or later")
    ids = [comp.id for _sheet, comp in _schematic_terminals(session.project, session.catalog, name)]
    if ref not in ids:
        raise ValueError(f"no terminal {ref} on {name}")
    index = ids.index(ref)
    other = index + delta
    if other < 0 or other >= len(ids):
        edge = "first" if delta < 0 else "last"
        raise ValueError(f"{ref} is already {edge}")
    ids[index], ids[other] = ids[other], ids[index]
    return _order_and_retag(session, name, ids)["layout"]


def retag_terminal_strip(session: Any, strip: str) -> dict[str, Any]:
    """Rename tags to STRIP-n in schematic order. The same rule as reorder and sequence."""

    name = _require_name(strip)
    renamed = _retag(session, name)
    sync_strip_panel(session, name)
    _sync_pages(session, name)
    return {
        "renamed": renamed,
        "layout": layout_terminal_strip(session.project, session.catalog, name),
    }


def add_strip_accessory(
    session: Any,
    strip: str,
    kind: str,
    after: str | None = None,
) -> dict[str, Any]:
    name = _require_name(strip)
    token = _normalize_kind(kind)
    if token not in ACCESSORIES:
        raise ValueError(f"unknown accessory '{kind}'")
    after_ref = str(after or "").strip()
    end = ""
    if token == "partition":
        ids = [comp.id for _sheet, comp in _schematic_terminals(session.project, session.catalog, name)]
        if after_ref:
            if after_ref not in ids:
                raise ValueError(f"no terminal {after_ref} on {name}")
        elif ids:
            after_ref = ids[-1]
        else:
            raise ValueError("a partition needs a terminal to sit beside")
    else:
        have = _ends_present(session.project, name)
        end = "left" if "left" not in have[token] else "right"
        after_ref = ""
    sheet = _ensure_strip_sheet(session, name)
    standard = _strip_standard(
        session.project,
        session.catalog,
        name,
        active_sheet=_active_sheet(session),
    )
    ref, library_id = _place_accessory(session, sheet, name, token, end=end, after=after_ref)
    _align_strip_accessories_standard(session.project, session.catalog, name, standard)
    sync_strip_panel(session, name)
    _sync_pages(session, name)
    return {
        "ref": ref,
        "kind": token,
        "strip": name,
        "after": after_ref,
        "end": end,
        "sheet": sheet.id,
        "library_id": library_id,
    }


def remove_strip_component(session: Any, ref: str) -> dict[str, Any]:
    """Delete ``ref`` from the schematic, the strip, and the panel. Caller checkpoints."""

    token = str(ref or "").strip()
    if not token:
        raise KeyError("no component ''")
    project = session.project
    catalog = session.catalog
    strip_name = ""
    found = False
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id != token:
                continue
            found = True
            ident = terminal_identity(comp, _device(catalog, comp))
            if ident is not None:
                strip_name = ident[0]
            elif str(comp.properties.get("strip") or "").strip():
                strip_name = str(comp.properties.get("strip") or "").strip()
    if not found:
        raise KeyError(f"no component '{token}'")
    touched: list[str] = []
    for sheet in project.sheets:
        before = len(sheet.components)
        sheet.components = [comp for comp in sheet.components if comp.id != token]
        if len(sheet.components) != before:
            touched.append(sheet.id)
        sheet.wires = [
            wire
            for wire in sheet.wires
            if _end_ref(wire.frm) != token and _end_ref(wire.to) != token
        ]
    from panelcad.core.jumper import _drop_orphans

    _drop_orphans(project, catalog)
    if strip_name:
        if _schematic_terminals(project, catalog, strip_name):
            _write_levels(project, catalog, strip_name)
        sync_strip_panel(session, strip_name)
        _sync_pages(session, strip_name)
    return {"ref": token, "strip": strip_name, "sheets": touched}
