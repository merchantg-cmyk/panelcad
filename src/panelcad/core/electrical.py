"""Electrical intelligence: wire numbers, tags, cross-reference, terminals, I/O, audit.

These are the drawing tools a panel shop expects from an electrical CAD package.
They read and write the project YAML. Automatic wire numbers live in
``panelcad.core.wire_numbering``; ``number_wires`` here is the full renumber.
Opening a file never assigns numbers.
"""

from __future__ import annotations

import csv
import re
from io import StringIO
from pathlib import Path
from typing import Any

from panelcad.core.conductor import (
    ProjectConductorContext,
    make_wire_ends,
    resolve_conductor_spec,
)
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.core.refs import resolve_ref_prefix, sheet_drawing_standard
from panelcad.library.catalog import Catalog
from panelcad.library.panel import effective_footprint, is_child_contact, is_incabinet

SCHEMATIC_KINDS = {"schematic", "io"}
LAYOUT_KINDS = {"panel_layout", "door_layout", "layout"}
_SKIP_CATEGORIES = ("connection.notes", "connection.offpage", "connection.node", "connection.ground")
_CHILD_RE = re.compile(r"^([A-Za-z]+\d+)[-.](\d+)$")
_CHILD_NAME_RE = re.compile(r"^([A-Za-z]+\d+)[-.]([A-Za-z][A-Za-z0-9]*)$")
_TERM_RE = re.compile(r"^-?([A-Za-z]+[A-Za-z0-9]*?)[-.:](\d+)$")
_TERM_ID_RE = re.compile(r"^-?([A-Za-z]+[A-Za-z0-9]*?)[-.:]([A-Za-z0-9]+)$")
# Coil / contact / parent stay the historic family. Breakers, disconnects,
# drives, operators, and PLC modules join so multi-page elements share a tag.
FAMILY_ROLES = frozenset(
    {"coil", "contact", "parent", "breaker", "disconnect", "drive", "operator", "plc"}
)


def _device(catalog: Catalog, comp: Component) -> Device | None:
    try:
        return catalog.get(comp.library_id)
    except KeyError:
        return None


_POWER_POLE_PINS = frozenset(
    {
        "L1",
        "L2",
        "L3",
        "L4",
        "T1",
        "T2",
        "T3",
        "T4",
        "F_L1",
        "F_L2",
        "F_L3",
        "F_T1",
        "F_T2",
        "F_T3",
        "R_L1",
        "R_L2",
        "R_L3",
        "R_T1",
        "R_T2",
        "R_T3",
    }
)


def is_power_pole_device(device: Device | None) -> bool:
    """A contactor symbol that draws the power poles (L1–L3 / T1–T3).

    The coil-only symbol shares the switching category and A1/A2, but it has
    no power poles. A split device uses both under one tag. An overload also
    has L/T pins; it is not this contactor.
    """

    if device is None or symbol_role(device) not in {"coil", "parent"}:
        return False
    category = (device.category or "").lower()
    library_id = device.library_id.lower()
    if "contactor" not in category and "contactor" not in library_id:
        return False
    pins = {str(pin.id).upper() for pin in device.pins}
    return bool(pins & _POWER_POLE_PINS)


def is_coil_only_device(device: Device | None) -> bool:
    """Coil symbol with no power poles. The ladder coil of a split contactor."""

    return symbol_role(device) == "coil" and not is_power_pole_device(device)


def symbol_role(device: Device | None) -> str:
    """coil, contact, parent (contactor with a coil), terminal, plc, or other."""
    if device is None:
        return "other"
    lid = device.library_id.lower()
    cat = device.category or ""
    if cat == "connection.terminal" or ".terminals." in lid:
        return "terminal"
    if cat.startswith("control.plc") or ".plc." in lid:
        return "plc"
    if (
        cat == "switching.aux"
        or "aux_no" in lid
        or "aux_nc" in lid
        or "ol_contact" in lid
        or ".relays.contact_" in lid
        or str((device.properties or {}).get("type") or "").lower() == "relay_contact"
    ):
        return "contact"
    tags = {str(tag).lower() for tag in device.tags}
    if "contact" in tags and ("aux" in tags or "overload" in tags or cat.startswith("protection")):
        return "contact"
    if lid.endswith(".coil"):
        return "coil"
    if "coil" in tags and (cat.startswith("switching") or cat.startswith("timing")):
        return "coil"
    pins = {p.id.upper() for p in device.pins}
    if cat.startswith("protection.overload") and "ol_contact" not in lid:
        return "parent"
    if cat.startswith("timing.") and "A1" in pins and "A2" in pins:
        return "parent"
    if cat.startswith("switching.") and (
        {"A1", "A2"} <= pins or {"F_A1", "F_A2"} <= pins or {"R_A1", "R_A2"} <= pins
    ):
        return "parent"
    if cat.startswith("protection.breaker") or cat.startswith("protection.mpcb"):
        return "breaker"
    if cat.startswith("protection.disconnect"):
        return "disconnect"
    if cat.startswith("drive."):
        return "drive"
    if cat.startswith(("operator.pushbutton", "operator.selector", "operator.estop", "operator.limit")):
        return "operator"
    return "other"


def child_family_tag(comp_id: str) -> str | None:
    """Parent tag encoded in a child id (M1-13, CB1-AUX, VFD1-FAULT)."""

    match = _CHILD_RE.match(comp_id) or _CHILD_NAME_RE.match(comp_id)
    return match.group(1) if match else None


def element_kind(comp: Component, device: Device | None) -> str:
    """Fine-grained element type for the device index (coil, heater, trip_alarm, …)."""

    role = symbol_role(device)
    if device is None:
        return role
    lid = device.library_id.lower()
    cat = device.category or ""
    props_role = str(comp.properties.get("role") or "").strip().lower()
    if props_role in {"trip", "trip_alarm", "alarm"}:
        return "trip_alarm"
    if props_role in {"ol_contact", "ol_sense"} or "ol_contact" in lid:
        return "ol_contact"
    if props_role in {"fault", "run"}:
        return props_role
    child = _CHILD_NAME_RE.match(comp.id)
    if child and child.group(2).lower() in {"fault", "run"}:
        return child.group(2).lower()
    if role == "contact":
        return "contact"
    if cat.startswith("protection.overload"):
        return "heater"
    if cat.startswith("timing."):
        return "timer"
    if cat.startswith("switching.safety"):
        return "safety"
    if cat.startswith("switching.contactor"):
        return "contactor"
    if cat.startswith("switching.relay"):
        return "relay"
    if role == "coil":
        return "coil"
    if cat.startswith("operator.light"):
        return "lamp"
    if role in FAMILY_ROLES or role in {"terminal"}:
        return role
    return role or "other"


def contact_state(device: Device | None) -> str:
    if device is None:
        return ""
    lid = device.library_id.lower()
    if "aux_nc" in lid or "ol_contact" in lid:
        return "NC"
    if "aux_no" in lid:
        return "NO"
    raw = str(device.properties.get("contact") or "").upper()
    if raw in {"NO", "NC"}:
        return raw
    return ""


# Library `location` values that mean the symbol is ink, not a part you buy.
# A plant name such as "MCC-1" is not in this set, so a field motor stays.
_DRAWING_ONLY_LOCATIONS = frozenset(
    {
        "schematic-only",
        "layout-only",
        "drawing-only",
        "reconstruct-only",
    }
)


def is_drawing_only_mark(device: Device | None, component: Component | None = None) -> bool:
    """True when the symbol is drawing ink, not a purchasable part.

    Off-page arrows, wire nodes, notes, photos, and the earth symbol match.
    A motor, a terminal, or other field or panel equipment does not. The
    decision uses the symbol category and its location. It does not read or
    invent a width, height, or depth.
    """

    library_id = ""
    if component is not None and component.library_id:
        library_id = component.library_id
    elif device is not None:
        library_id = device.library_id or ""
    if "offpage" in library_id.lower():
        return True
    if device is None:
        return False
    category = (device.category or "").lower()
    if category.startswith(_SKIP_CATEGORIES) or "offpage" in (device.library_id or "").lower():
        return True
    device_location = str((device.properties or {}).get("location") or "").strip().lower()
    if device_location in _DRAWING_ONLY_LOCATIONS:
        return True
    if component is None:
        return False
    instance_location = str((component.properties or {}).get("location") or "").strip().lower()
    return instance_location in _DRAWING_ONLY_LOCATIONS


def _skip_device(device: Device | None) -> bool:
    if device is None:
        return True
    return is_drawing_only_mark(device)


def family_key(comp: Component, device: Device | None) -> str | None:
    """Tag shared by a device and its elements. None for parts that are not a family."""
    role = symbol_role(device)
    if role not in FAMILY_ROLES:
        return None
    parent = str(comp.properties.get("parent") or "").strip()
    if parent:
        return parent
    home = str(comp.properties.get("io_continuation") or "").strip()
    if home:
        return home
    child = child_family_tag(comp.id)
    if child and (role == "contact" or child != comp.id):
        return child
    return comp.id


_CABLE_GROUND_SUFFIXES = (
    " PE / EMC shield clamp",
    " PE",
    " frame",
)


def _swap_end(end: str, old: str, new: str) -> str:
    text = str(end)
    if text == old:
        return new
    prefix = old + "."
    if text.startswith(prefix):
        return new + text[len(old) :]
    for suffix in _CABLE_GROUND_SUFFIXES:
        if text == f"{old}{suffix}":
            return f"{new}{suffix}"
    return text


def _layout_matches_panel(
    project: Project,
    src_sheet: Sheet,
    src_comp: Component,
    layout_sheet: Sheet,
    layout_comp: Component,
) -> bool:
    if not project.panels:
        return True
    from panelcad.core.panels import resolve_component_panel

    src_panel = resolve_component_panel(project, src_sheet, src_comp)
    dst_panel = resolve_component_panel(project, layout_sheet, layout_comp)
    if src_panel is not None and dst_panel is not None:
        return src_panel.id == dst_panel.id
    return True


def rename_component(
    project: Project,
    sheet: Sheet,
    old: str,
    new: str,
    *,
    propagate_layout: bool = True,
) -> None:
    """Rename one device and propagate references across wires, children, off-page, reference copies, layout footprints, and cables."""
    new = str(new).strip()
    if not new:
        raise ValueError("new component ref must not be blank")
    if old == new:
        return
    comp = sheet.component(old)
    if any(other.id == new for other in sheet.components):
        raise ValueError(f"{sheet.id} already has {new}")
    ref_copies: list[tuple[Sheet, Component]] = []
    for page in project.sheets:
        if page is sheet or page.kind in LAYOUT_KINDS:
            continue
        for other in page.components:
            if (
                other.id == old
                and str(other.properties.get("reference_of") or "").strip() == sheet.id
            ):
                ref_copies.append((page, other))
    still_elsewhere = (
        any(other is not comp and other.id == old for other in sheet.components)
        or any(
            c.id == old
            for p in project.sheets
            if p is not sheet and p.kind not in LAYOUT_KINDS
            for c in p.components
            if str(c.properties.get("reference_of") or "").strip() != sheet.id
        )
        or any(
            any(other.id == new for other in page.components)
            for page, _copy_comp in ref_copies
        )
    )
    layout_targets: list[tuple[Sheet, Component]] = []
    if propagate_layout and sheet.kind not in LAYOUT_KINDS and not still_elsewhere:
        for page in project.sheets:
            if page is sheet or page.kind not in LAYOUT_KINDS:
                continue
            matches = [
                other
                for other in page.components
                if other.id == old and _layout_matches_panel(project, sheet, comp, page, other)
            ]
            if not matches:
                continue
            if any(other.id == new for other in page.components):
                raise ValueError(f"{page.id} already has {new}")
            for match in matches:
                layout_targets.append((page, match))
    for wire in sheet.wires:
        wire.frm = _swap_end(wire.frm, old, new)
        wire.to = _swap_end(wire.to, old, new)
    for page in project.sheets:
        for other in page.components:
            if str(other.properties.get("dest_sheet") or "") == sheet.id:
                if str(other.properties.get("dest_ref") or "") == old:
                    other.properties["dest_ref"] = new
                if str(other.properties.get("dest_pin") or "").startswith(old + "."):
                    other.properties["dest_pin"] = _swap_end(str(other.properties["dest_pin"]), old, new)
                link = str(other.properties.get("link") or "")
                old_tok = f"{sheet.id}:{old}."
                if old_tok in link:
                    other.properties["link"] = link.replace(old_tok, f"{sheet.id}:{new}.")
            if page is sheet or (sheet.kind not in LAYOUT_KINDS and not still_elsewhere):
                if str(other.properties.get("parent") or "") == old:
                    other.properties["parent"] = new
                if str(other.properties.get("after") or "") == old:
                    other.properties["after"] = new
    comp.id = new
    for page, layout_comp in layout_targets:
        for wire in page.wires:
            wire.frm = _swap_end(wire.frm, old, new)
            wire.to = _swap_end(wire.to, old, new)
        layout_comp.id = new
    for page, copy_comp in ref_copies:
        if not any(o.id == new for o in page.components):
            rename_component(project, page, old, new, propagate_layout=False)
        else:
            copy_comp.properties.pop("reference_of", None)
    if sheet.kind not in LAYOUT_KINDS and not still_elsewhere:
        for cable in project.cables:
            if cable.to_device == old:
                cable.to_device = new
            if cable.from_device == old:
                cable.from_device = new
            cable.from_terminals = [_swap_end(t, old, new) for t in cable.from_terminals]
            cable.to_terminals = [_swap_end(t, old, new) for t in cable.to_terminals]
            for land in cable.assignments:
                land.panel_terminal = _swap_end(land.panel_terminal, old, new)
                land.field_terminal = _swap_end(land.field_terminal, old, new)


def _next_tag(prefix: str, used: set[str]) -> str:
    from panelcad.core.refs import next_tag

    return next_tag(prefix, used)


def _used_ids(project: Project) -> set[str]:
    return {comp.id for sheet in project.sheets for comp in sheet.components}


_TAG_PREFIX_RE = re.compile(r"^([A-Za-z]+)")


def _existing_tag_prefix(comp_id: str, fallback: str) -> str:
    match = _TAG_PREFIX_RE.match(comp_id)
    return match.group(1) if match else fallback


def _device_tag_prefix(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    comp: Component,
    device: Device,
    *,
    apply_prefixes: bool,
) -> str:
    fallback = device.ref_prefix or "A"
    if not apply_prefixes:
        return _existing_tag_prefix(comp.id, fallback)
    return resolve_ref_prefix(
        device,
        standard=sheet_drawing_standard(project, sheet),
        maps=getattr(catalog, "ref_prefix_maps", None),
        overrides=getattr(project, "ref_prefixes", None),
    )


def retag(
    project: Project,
    catalog: Catalog,
    *,
    mode: str = "duplicates",
    apply_prefixes: bool = False,
) -> list[dict[str, str]]:
    """Renumber device tags.

    ``duplicates`` (default) renames a later schematic copy of the same tag when
    it is a second coil, breaker, or other device. A contact that shares its
    coil's tag is left alone, and so is the panel footprint of that tag.

    ``family`` renumbers every schematic device in each existing tag prefix,
    top to bottom, and moves a panel or door footprint when that tag was unique.

    ``standard`` (or ``apply_prefixes``) remaps tags to the sheet's drawing
    standard — JIC/NFPA 79 prefixes on a NEMA/ANSI project. Loading a file
    never does this.
    """
    token = (mode or "duplicates").strip().lower()
    apply = bool(apply_prefixes) or token in {"standard", "prefixes", "nema"}
    if token in {"duplicate", "duplicates", "unique"}:
        return _retag_duplicates(project, catalog, apply_prefixes=apply)
    if token in {"family", "all", "project", "standard", "prefixes", "nema"}:
        return _retag_family(project, catalog, apply_prefixes=apply)
    raise ValueError("retag mode must be 'duplicates', 'family', or 'standard'")


def _retag_duplicates(
    project: Project,
    catalog: Catalog,
    *,
    apply_prefixes: bool = False,
) -> list[dict[str, str]]:
    groups: dict[str, list[tuple[Sheet, Component, Device]]] = {}
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if _skip_device(device) or device is None:
                continue
            groups.setdefault(comp.id, []).append((sheet, comp, device))
    used = _used_ids(project)
    renamed: list[dict[str, str]] = []
    for _ref, items in groups.items():
        parents = [item for item in items if symbol_role(item[2]) in {"coil", "parent"}]
        contacts = [item for item in items if symbol_role(item[2]) == "contact"]
        plain = [item for item in items if symbol_role(item[2]) not in {"coil", "parent", "contact"}]
        extras = parents[1:] + plain[1:]
        if not parents:
            extras += contacts[1:]
        for sheet, comp, device in extras:
            prefix = _device_tag_prefix(
                project, catalog, sheet, comp, device, apply_prefixes=apply_prefixes
            )
            tag = _next_tag(prefix, used)
            old = comp.id
            rename_component(project, sheet, old, tag)
            renamed.append({"sheet": sheet.id, "from": old, "to": tag})
    return renamed


def _retag_family(
    project: Project,
    catalog: Catalog,
    *,
    apply_prefixes: bool = False,
) -> list[dict[str, str]]:
    buckets: dict[str, list[tuple[int, Sheet, Component, Device]]] = {}
    for index, sheet in enumerate(project.sheets):
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if _skip_device(device) or device is None:
                continue
            prefix = _device_tag_prefix(
                project, catalog, sheet, comp, device, apply_prefixes=apply_prefixes
            )
            buckets.setdefault(prefix, []).append((index, sheet, comp, device))
    plan: list[tuple[Sheet, str, str]] = []
    taken: set[str] = set()
    for prefix, items in buckets.items():
        items.sort(key=lambda row: (row[0], row[2].y, row[2].x, row[2].id))
        n = 1
        for _index, sheet, comp, _dev in items:
            while f"{prefix}{n}" in taken:
                n += 1
            new = f"{prefix}{n}"
            taken.add(new)
            n += 1
            if comp.id != new:
                plan.append((sheet, comp.id, new))
    # A panel footprint keeps the tag when exactly one schematic device had it.
    schematic_ids = [old for _sheet, old, _new in plan]
    for sheet, old, new in list(plan):
        if schematic_ids.count(old) != 1:
            continue
        for page in project.sheets:
            if page.kind not in LAYOUT_KINDS:
                continue
            if any(comp.id == old for comp in page.components):
                plan.append((page, old, new))
    return _apply_rename_plan(project, plan)


def _apply_rename_plan(project: Project, plan: list[tuple[Sheet, str, str]]) -> list[dict[str, str]]:
    renamed: list[dict[str, str]] = []
    temps: list[tuple[Sheet, str, str, str]] = []
    for i, (sheet, old, new) in enumerate(plan):
        if old == new:
            continue
        tmp = f"__retag{i}"
        rename_component(project, sheet, old, tmp, propagate_layout=False)
        temps.append((sheet, old, tmp, new))
    for sheet, old, tmp, new in temps:
        rename_component(project, sheet, tmp, new, propagate_layout=False)
        renamed.append({"sheet": sheet.id, "from": old, "to": new})
    return renamed


def number_wires(
    project: Project,
    *,
    start: int = 1,
    overwrite: bool = False,
    scheme: str | None = None,
    catalog: Catalog | None = None,
    sync_cables: bool = True,
) -> dict[str, Any]:
    """Full project renumber. Locked and conventional numbers are never overwritten.

    Incremental assignment (as wires are drawn) lives in
    ``panelcad.core.wire_numbering.assign_wire_numbers``.
    """
    from panelcad.core.wire_numbering import number_wires as _number

    return _number(
        project,
        catalog,
        start=start,
        overwrite=overwrite,
        scheme=scheme,
        sync_cables=sync_cables,
    )


def wire_number_conflicts(project: Project, catalog: Any | None = None) -> list[str]:
    """Same wire number on two different electrical networks."""
    from panelcad.core.wire_numbering import wire_networks

    owners: dict[str, set[int]] = {}
    for index, items in enumerate(wire_networks(project, catalog)):
        for _sheet, wire in items:
            number = str(wire.number or "").strip()
            # "?" is an unreadable mark, not an identity shared by those nets.
            if not number or number.startswith("?"):
                continue
            owners.setdefault(number, set()).add(index)
    errors: list[str] = []
    for number, found in sorted(owners.items(), key=lambda item: item[0]):
        if len(found) > 1:
            errors.append(f"wire number {number} is used on {len(found)} different nets")
    return errors


def _is_scanned_terminal(comp: Component) -> bool:
    """True when an imported terminal-strip placeholder stands in for a scanned block."""

    if str(comp.library_id or "") != "reconstruct.needs_info":
        return False
    props = comp.properties or {}
    if str(props.get("accessory") or "").strip():
        return False
    has_strip_mark = (
        str(props.get("scanned_terminal") or "").strip().lower() in {"1", "true", "yes"}
        or props.get("strip_index") not in (None, "")
        or bool(str(props.get("strip") or "").strip())
    )
    if not has_strip_mark:
        return False
    return bool(str(props.get("strip") or "").strip() or _TERM_RE.match(comp.id))


def _parse_terminal_id(ref: str, explicit_strip: str = "") -> tuple[str, str] | None:
    """Split a terminal id into ``(strip, terminal)`` for numeric or named suffixes."""

    match = _TERM_ID_RE.match(ref)
    if match:
        return match.group(1), match.group(2)
    if explicit_strip:
        body = ref[1:] if ref.startswith("-") else ref
        if body.startswith(explicit_strip) and len(body) > len(explicit_strip) + 1:
            sep = body[len(explicit_strip)]
            suffix = body[len(explicit_strip) + 1 :]
            if sep in {"-", ".", ":"} and suffix.isascii() and suffix.isalnum():
                return explicit_strip, suffix
    return None


def _is_numeric_terminal(label: str) -> bool:
    """True when a terminal level label is strictly ASCII digits."""

    token = str(label or "").strip()
    return bool(token) and token.isascii() and token.isdigit()


def terminal_identity(comp: Component, device: Device | None) -> tuple[str, str] | None:
    if symbol_role(device) != "terminal" and not _is_scanned_terminal(comp):
        return None
    strip = str(comp.properties.get("strip") or "").strip()
    terminal = str(comp.properties.get("terminal") or "").strip()
    parsed = _parse_terminal_id(comp.id, strip)
    if not strip and parsed is not None:
        strip = parsed[0]
    if not terminal and parsed is not None:
        terminal = parsed[1]
    if not strip:
        strip = comp.id
    if not terminal:
        terminal = "1"
    return strip, terminal


def _lands(sheet: Sheet, ref: str, pin: str) -> list[Wire]:
    token = f"{ref}.{pin}".upper()
    found: list[Wire] = []
    for wire in sheet.wires:
        if str(wire.frm).upper() == token or str(wire.to).upper() == token:
            found.append(wire)
    return found


def _wire_text(wires: list[Wire]) -> str:
    parts: list[str] = []
    for wire in wires:
        text = str(wire.number or wire.net or wire.label or wire.id).strip()
        if text and text not in parts:
            parts.append(text)
    return ",".join(parts)


_SPARE_ON = {"1", "true", "yes", "y", "spare"}
_SPARE_OFF = {"0", "false", "no", "n", "off", "none"}


def is_pe_terminal(comp: Component, device: Device | None) -> bool:
    """PE/ground terminal by type/ground property, tags, or library id word."""
    props = {**(device.properties if device is not None else {}), **comp.properties}
    kind = str(props.get("type") or "").strip().upper()
    if kind in {"PE", "GND", "GROUND", "EARTH"}:
        return True
    if str(props.get("ground") or "").strip().lower() in {"1", "true", "yes", "y"}:
        return True
    tags = {str(tag).lower() for tag in (device.tags if device is not None else [])}
    if tags & {"pe", "ground", "earth"}:
        return True
    parts = re.split(r"[^a-z0-9]+", comp.library_id.lower())
    return any(part in {"pe", "ground", "earth", "gnd"} for part in parts)


def terminal_lands(sheet: Sheet, comp: Component, device: Device | None) -> tuple[list[Wire], list[Wire]]:
    """(internal, external) wires on every pin of a terminal.

    Pin A is internal and pin B is external. Any other pin (a one-pin ground
    terminal's G, for example) goes by its side: right is external, anything
    else is internal.
    """
    internal = _lands(sheet, comp.id, "A")
    external = _lands(sheet, comp.id, "B")
    pins = list(device.pins) if device is not None else []
    for pin in pins:
        pid = str(pin.id)
        if pid.upper() in {"A", "B"}:
            continue
        target = external if pin.side == "right" else internal
        for wire in _lands(sheet, comp.id, pid):
            if not any(wire is seen for seen in internal + external):
                target.append(wire)
    return internal, external


def _is_spare(
    comp: Component,
    internal: list[Wire],
    external: list[Wire],
    device: Device | None = None,
) -> str:
    raw = comp.properties.get("spare")
    flag = str(raw if raw is not None else "").strip().lower()
    if flag in _SPARE_ON:
        return "yes"
    if raw is False or flag in _SPARE_OFF:
        return ""
    if internal or external:
        return ""
    if is_pe_terminal(comp, device):
        return ""
    return "yes"


def terminal_strip_rows(project: Project, catalog: Catalog) -> list[dict[str, str]]:
    """Tabular terminal strip: level, internal wire, external wire, jumper, spare.

    Pin A (left) is the internal side. Pin B (right) is the field side.
    Order is schematic reading order (sheet, then top to bottom, then left to right).
    Panel footprints of the same tag are not a second level.
    """
    pending: list[tuple[tuple, dict[str, str]]] = []
    for index, sheet in enumerate(project.sheets):
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            ident = terminal_identity(comp, device)
            if ident is None or device is None:
                continue
            strip, terminal = ident
            internal, external = terminal_lands(sheet, comp, device)
            props = {**device.properties, **comp.properties}
            row = {
                "strip": strip,
                "terminal": terminal,
                "ref": comp.id,
                "sheet": sheet.id,
                "spare": _is_spare(comp, internal, external, device),
                "jumper": str(comp.properties.get("jumper") or ""),
                "internal": _wire_text(internal),
                "external": _wire_text(external),
                "catalog": str(props.get("catalog") or props.get("part_number") or ""),
                "library_id": comp.library_id,
            }
            pending.append(((strip, index, comp.y, comp.x, comp.id), row))
    pending.sort(key=lambda item: item[0])
    return [row for _key, row in pending]


def sequence_terminal_strip(
    project: Project,
    catalog: Catalog,
    strip: str,
    *,
    rename: bool = False,
) -> list[dict[str, str]]:
    """Resequence one strip from schematic reading order (sheet, then top to bottom).

    Schematic position is the order. Numeric terminals receive levels 1..n in
    that order; non-numeric terminals (such as PE, GND, or named levels) stay
    unchanged. ``rename`` also retags numeric terminals to ``STRIP-n`` in that
    same order, including a panel footprint that shares the tag. Reordering on
    the strip drawing moves the symbols into the new order and retags, so a
    later sequence is a no-op.
    """
    name = strip.strip()
    if not name:
        raise ValueError("strip name is required")
    found: list[tuple[int, Sheet, Component, str]] = []
    for index, sheet in enumerate(project.sheets):
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            ident = terminal_identity(comp, device)
            if ident is None or ident[0] != name:
                continue
            found.append((index, sheet, comp, ident[1]))
    found.sort(key=lambda row: (row[0], row[2].y, row[2].x, row[2].id))
    preserved_ids = {
        comp.id for _index, _sheet, comp, terminal in found if not _is_numeric_terminal(terminal)
    }
    numeric = [
        (index, sheet, comp)
        for index, sheet, comp, terminal in found
        if _is_numeric_terminal(terminal)
    ]
    assigned: list[tuple[int, Sheet, Component]] = []
    level = 1
    for _index, sheet, comp in numeric:
        while f"{name}-{level}" in preserved_ids:
            level += 1
        comp.properties["strip"] = name
        comp.properties["terminal"] = str(level)
        assigned.append((level, sheet, comp))
        level += 1
    if rename:
        plan: list[tuple[Sheet, str, str]] = []
        for level, sheet, comp in assigned:
            new = f"{name}-{level}"
            if comp.id != new:
                plan.append((sheet, comp.id, new))
            for page in project.sheets:
                if page.kind not in LAYOUT_KINDS:
                    continue
                if any(other.id == comp.id for other in page.components):
                    plan.append((page, comp.id, new))
        plan = [(sheet, old, new) for sheet, old, new in plan if old != new]
        _apply_rename_plan(project, plan)
    return [row for row in terminal_strip_rows(project, catalog) if row["strip"] == name]


def jumper_terminals(
    project: Project,
    refs: list[str],
    group: str | None = None,
    catalog: Catalog | None = None,
) -> dict[str, Any]:
    """Mark a consecutive span as jumpered. ``refs`` may be the two ends.

    ``properties.jumper`` stays the stored mark so old files still load. The
    catalog pick (family, pitch, poles) is derived when the BOM or strip
    export asks for it.
    """
    from panelcad.core.jumper import apply_jumper

    return apply_jumper(project, catalog, refs, group=group)


def _expect_layout(device: Device, comp: Component) -> str | None:
    """panel, door, or None when the part stays in the field."""
    if _skip_device(device) or is_child_contact(device, comp):
        return None
    # Field devices, terminals, and fuses drawn on an I/O sheet are schematic
    # dressing. The module itself is the part that belongs on the rack.
    if comp.properties.get("io_owner") and not comp.properties.get("io_module"):
        return None
    if comp.properties.get("io_continuation"):
        return None
    footprint = effective_footprint(device, comp)
    if footprint.mount in {"none", "field"} or comp.properties.get("in_panel") is False:
        return None
    if footprint.mount == "door" or device.category.startswith("operator.") or device.category.startswith("control.hmi"):
        return "door"
    if not is_incabinet(device, comp):
        return None
    return "panel"


def audit_schematic_panel(project: Project, catalog: Catalog) -> list[dict[str, str]]:
    """Schematic devices missing a footprint, and footprints missing a schematic tag.

    Same tag on the schematic and on the panel is a match. Notes and off-page
    arrows are ignored. Door operators are expected on a door sheet.
    """
    schematic: dict[str, list[tuple[Sheet, Component, Device]]] = {}
    panel: dict[str, list[str]] = {}
    door: dict[str, list[str]] = {}
    for sheet in project.sheets:
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if sheet.kind in SCHEMATIC_KINDS:
                schematic.setdefault(comp.id, []).append((sheet, comp, device))
            elif sheet.kind in {"panel_layout", "layout"}:
                panel.setdefault(comp.id, []).append(sheet.id)
            elif sheet.kind == "door_layout":
                door.setdefault(comp.id, []).append(sheet.id)
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref, items in schematic.items():
        _sheet, comp, device = next(
            (
                it
                for it in items
                if str((it[1].properties or {}).get("accessory") or "").strip().lower() != "reference"
                and not str((it[1].properties or {}).get("reference_of") or "").strip()
            ),
            items[0],
        )
        expect = _expect_layout(device, comp)
        sheets = ",".join(sheet.id for sheet, _c, _d in items)
        if expect == "panel" and ref not in panel:
            rows.append(
                {
                    "ref": ref,
                    "library_id": comp.library_id,
                    "issue": "missing_panel",
                    "sheets": sheets,
                }
            )
        elif expect == "door" and ref not in door:
            rows.append(
                {
                    "ref": ref,
                    "library_id": comp.library_id,
                    "issue": "missing_door",
                    "sheets": sheets,
                }
            )
        seen.add(ref)
    for ref, sheets in panel.items():
        if ref in seen:
            continue
        device = None
        library_id = ""
        for sheet in project.sheets:
            if sheet.kind not in {"panel_layout", "layout"}:
                continue
            try:
                comp = sheet.component(ref)
            except KeyError:
                continue
            device = _device(catalog, comp)
            library_id = comp.library_id
            break
        if device is None or _skip_device(device) or device.category in {"connection.accessory", "connection.jumper"}:
            continue
        # A catalog aux block mounts on its contactor. It is not its own schematic symbol.
        if comp.properties.get("addon"):
            continue
        rows.append(
            {
                "ref": ref,
                "library_id": library_id,
                "issue": "missing_schematic",
                "sheets": ",".join(sheets),
            }
        )
    for ref, sheets in door.items():
        if ref in schematic:
            continue
        library_id = ""
        for sheet in project.sheets:
            if sheet.kind != "door_layout":
                continue
            try:
                library_id = sheet.component(ref).library_id
            except KeyError:
                continue
            break
        rows.append(
            {
                "ref": ref,
                "library_id": library_id,
                "issue": "missing_schematic",
                "sheets": ",".join(sheets),
            }
        )
    return rows


def _io_type(pin_id: str, electrical: str) -> str | None:
    pid = pin_id.upper()
    if electrical == "power" or pid in {"LPLUS", "M", "PE", "L1", "L2", "L3", "N", "A1", "A2"}:
        return None
    # Word/analog prefixes before the single-letter discrete prefixes (WX before X, IW before I).
    if pid.startswith(("AI", "IW", "WX")):
        return "AI"
    if pid.startswith(("AO", "QW", "WY")):
        return "AO"
    if pid.startswith(("DI", "IN", "I", "X")):
        return "DI"
    if pid.startswith(("DO", "OUT", "Q", "Y")):
        return "DO"
    if electrical == "input":
        return "DI"
    if electrical == "output":
        return "DO"
    return None


def _pin_end(ref: str, pin_id: str) -> str:
    return f"{ref}.{pin_id}".upper()


_ADDRESS_LABEL = re.compile(r"^[A-Za-z]+\d+(?:[._]\d+)?$")


def _point_label(pin_id: str, labels: dict[str, Any]) -> str:
    """Address as drawn (I0.0). Pin ids stay I0_0 so a spreadsheet can round-trip."""

    label = str(labels.get(pin_id) or "").strip()
    if label and _ADDRESS_LABEL.match(label):
        return label.replace("_", ".")
    if "_" in pin_id and _ADDRESS_LABEL.match(pin_id):
        return pin_id.replace("_", ".")
    return pin_id


def _comp_on(project: Project, sheet: Sheet, ref: str) -> tuple[Sheet, Component] | None:
    try:
        return sheet, sheet.component(ref)
    except KeyError:
        pass
    fallback: tuple[Sheet, Component] | None = None
    for page in project.sheets:
        try:
            comp = page.component(ref)
        except KeyError:
            continue
        if page.kind in SCHEMATIC_KINDS:
            return page, comp
        if fallback is None or page.kind not in LAYOUT_KINDS:
            fallback = (page, comp)
    return fallback


def _is_offpage(device: Device | None) -> bool:
    if device is None:
        return False
    cat = device.category or ""
    return cat.startswith("connection.offpage") or "offpage" in device.library_id


def _lands_project(project: Project, ref: str, pin: str) -> list[tuple[Sheet, Wire]]:
    token = f"{ref}.{pin}".upper()
    found: list[tuple[Sheet, Wire]] = []
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for wire in sheet.wires:
            if str(wire.frm).upper() == token or str(wire.to).upper() == token:
                found.append((sheet, wire))
    return found


def _follow_offpage(
    project: Project,
    catalog: Catalog,
    wire: Wire,
    skip: set[str],
) -> tuple[Sheet, Component, Device | None] | None:
    """The field device on the other side of an off-page arrow, matched by wire number."""

    number = str(wire.number or "").strip()
    net = str(wire.net or "").strip()
    if not number and not net:
        return None
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for other in sheet.wires:
            if other is wire:
                continue
            same_number = bool(number) and str(other.number or "").strip() == number
            same_net = bool(net) and not number and str(other.net or "").strip() == net
            if not same_number and not same_net:
                continue
            for end in (other.frm, other.to):
                ref = str(end).split(".", 1)[0]
                if not ref or ref in skip:
                    continue
                found = _comp_on(project, sheet, ref)
                if found is None:
                    continue
                page, comp = found
                device = _device(catalog, comp)
                if _is_offpage(device):
                    continue
                return page, comp, device
    return None


_ROLE_TOKEN = {
    "run_fb": ("RUN_FB", "Run feedback"),
    "run_seal": ("RUN_SEAL", "Run seal"),
    "fwd_seal": ("FWD_SEAL", "Forward seal"),
    "rev_seal": ("REV_SEAL", "Reverse seal"),
    "hoa_auto_fb": ("AUTO", "Auto"),
    "hoa_hand_fb": ("HAND", "Hand"),
    "hoa_off_fb": ("OFF", "Off"),
}


def _tag_piece(text: str) -> str:
    piece = re.sub(r"[^A-Za-z0-9_]", "_", text)
    piece = re.sub(r"_+", "_", piece).strip("_")
    return piece


def _parent_ref(comp: Component, device: Device | None) -> str:
    """Coil or device that owns this contact. Empty when the symbol is the device."""

    parent = str(comp.properties.get("parent") or "").strip()
    if parent and parent != comp.id:
        return parent
    if symbol_role(device) == "contact" or contact_state(device):
        child = child_family_tag(comp.id)
        if child and child != comp.id:
            return child
    return ""


def _hoa_token(comp: Component, role: str, pin_id: str) -> str:
    """AUTO, HAND, or OFF from the contact role or the HOA pin label on the drawing."""

    labels = comp.properties.get("pin_labels") if isinstance(comp.properties.get("pin_labels"), dict) else {}
    label = str(labels.get(pin_id) or "").strip().upper()
    if label in {"A", "AUTO"}:
        return "AUTO"
    if label in {"H", "HAND"}:
        return "HAND"
    if label in {"O", "OFF"}:
        return "OFF"
    low = role.lower()
    if "auto" in low:
        return "AUTO"
    if "hand" in low:
        return "HAND"
    if re.search(r"(^|_)off($|_)", low):
        return "OFF"
    return ""


def _child_function(comp: Component, device: Device | None, pin_id: str) -> tuple[str, str]:
    """Tag token and function label for a contact of a parent device."""

    role = str(comp.properties.get("role") or "").strip().lower()
    state = contact_state(device)
    library = (device.library_id if device is not None else "").lower()
    if role in {"ol_sense", "ol_contact"} or "ol_contact" in library:
        if state == "NO":
            return "TRIP", "Overload trip"
        return "OK", "Overload OK"
    mapped = _ROLE_TOKEN.get(role)
    if mapped is not None:
        return mapped
    hoa = _hoa_token(comp, role, pin_id)
    if hoa:
        label = {"AUTO": "Auto", "HAND": "Hand", "OFF": "Off"}[hoa]
        return hoa, label
    if role and role not in {"contact", "aux"}:
        token = _tag_piece(role).upper()
        if token:
            return token, role.replace("_", " ")
    if state == "NC":
        return "NC", "NC contact"
    if state == "NO":
        return "NO", "NO contact"
    return "", ""


def _connected_identity(
    comp: Component,
    device: Device | None,
    pin_id: str,
) -> tuple[str, str, str]:
    """Device column, function label, and default tag for the landed symbol.

    A contact such as M1-14 keeps its parent (M1) in the device column. The tag
    is the parent plus the contact role or HOA position (M1_RUN_FB, OL1_OK, SEL1_AUTO).
    A pushbutton, coil, or terminal that is the device keeps its own tag.
    """

    explicit = str(comp.properties.get("function") or "").strip()
    parent = _parent_ref(comp, device)
    if not parent:
        function = explicit or (device.name if device is not None else "")
        hoa = _hoa_token(comp, str(comp.properties.get("role") or ""), pin_id)
        if hoa:
            if not explicit:
                function = {"AUTO": "Auto", "HAND": "Hand", "OFF": "Off"}[hoa]
            piece = _tag_piece(comp.id) or comp.id
            return comp.id, function, f"{piece}_{hoa}"
        return comp.id, function, comp.id
    token, label = _child_function(comp, device, pin_id)
    if explicit:
        label = explicit
    if not token and explicit:
        token = _tag_piece(explicit).upper()
    device_id = parent
    piece = _tag_piece(parent) or parent
    tag = f"{piece}_{token}" if token else piece
    function = label or (device.name if device is not None else "")
    return device_id, function, tag


def _module_start_address(comp: Component, device: Device | None) -> str:
    """Process-image byte where this module's analog words begin, if one is set."""

    bags: list[dict[str, Any]] = [comp.properties]
    if device is not None and isinstance(device.properties, dict):
        bags.append(device.properties)
    for bag in bags:
        raw = bag.get("start_address")
        if raw is None or str(raw).strip() == "":
            continue
        return str(raw).strip()
    return ""


def _unique_io_tag(tag: str, used: set[str]) -> str:
    candidate = tag or "Tag"
    n = 1
    while candidate.casefold() in used:
        n += 1
        candidate = f"{tag}_{n}"
    used.add(candidate.casefold())
    return candidate


def _continuation_ids(project: Project) -> dict[str, list[str]]:
    """Continuation-card ids keyed by the home module they draw again."""

    found: dict[str, list[str]] = {}
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            home = str(comp.properties.get("io_continuation") or "").strip()
            if home:
                found.setdefault(home, []).append(comp.id)
    return found


def _follow_terminal(
    project: Project,
    catalog: Catalog,
    term_sheet: Sheet,
    term_comp: Component,
    entry_pin: str,
    visited: set[str],
) -> tuple[Sheet, Component, Device | None, str] | None:
    """Traverse across a feed-through terminal to find a field device on the far side."""

    term_dev = _device(catalog, term_comp)
    pins = [p.id for p in (term_dev.pins if term_dev is not None else ())]
    exit_pins = [pid for pid in pins if pid.upper() != str(entry_pin or "").upper()]
    if not exit_pins:
        exit_pins = ["B"] if str(entry_pin or "").upper() == "A" else ["A"]
    for exit_pin in exit_pins:
        token = _pin_end(term_comp.id, exit_pin)
        for wire_sheet, wire in _lands_project(project, term_comp.id, exit_pin):
            far = wire.to if str(wire.frm).upper() == token else wire.frm
            ref, _, far_pin = str(far).partition(".")
            if not ref or ref in visited:
                continue
            found = _comp_on(project, wire_sheet, ref)
            if found is None:
                continue
            dev_sheet, comp = found
            device = _device(catalog, comp)
            if _is_offpage(device):
                followed = _follow_offpage(project, catalog, wire, visited | {ref})
                if followed is None:
                    continue
                dev_sheet, comp, device = followed
                far_pin = ""
                if comp.id in visited:
                    continue
            if device is not None and symbol_role(device) == "terminal":
                nested = _follow_terminal(
                    project, catalog, dev_sheet, comp, far_pin, visited | {comp.id}
                )
                if nested is not None:
                    return nested
                continue
            return (dev_sheet, comp, device, far_pin)
    return None


def _connected_end(
    project: Project,
    catalog: Catalog,
    plc_ref: str,
    pin_id: str,
) -> tuple[str, str, str, str, str, str, str]:
    """Device, function, wire, sheet id, NEMA line, default tag, and via-terminal.

    The line is the rung through the symbol, the same Y cross-reference uses,
    not the symbol origin. Returns empty strings when the point is spare.
    ``wire`` is still filled when a wire lands but the other end cannot be named.
    When a wire routes through a terminal block, follows the net past the
    terminal to the field device; if nothing is wired past the terminal,
    reports ``Field (via <terminal>)`` rather than presenting the terminal as
    the field device.
    """

    landed = _lands_project(project, plc_ref, pin_id)
    token = _pin_end(plc_ref, pin_id)
    sheets = list(project.sheets)
    chosen: tuple[Sheet, Wire, Sheet, Component, Device | None, str, str] | None = None
    terminal_fallback: tuple[Sheet, Wire, Sheet, Component, Device | None, str] | None = None
    wire_no = ""
    for wire_sheet, wire in landed:
        if not wire_no:
            wire_no = str(wire.number or wire.net or "")
        far = wire.to if str(wire.frm).upper() == token else wire.frm
        ref, _, far_pin = str(far).partition(".")
        if not ref or ref == plc_ref:
            continue
        found = _comp_on(project, wire_sheet, ref)
        if found is None:
            continue
        dev_sheet, comp = found
        device = _device(catalog, comp)
        via_terminal = ""
        if _is_offpage(device):
            followed = _follow_offpage(project, catalog, wire, {plc_ref, ref})
            if followed is None:
                continue
            dev_sheet, comp, device = followed
            far_pin = ""
        if (
            device is not None
            and symbol_role(device) == "terminal"
            and (
                bool(_TERM_RE.match(comp.id))
                or bool(str(comp.properties.get("strip") or "").strip())
            )
        ):
            via_terminal = comp.id
            beyond = _follow_terminal(
                project, catalog, dev_sheet, comp, far_pin, {plc_ref, comp.id}
            )
            if beyond is not None:
                b_sheet, b_comp, b_dev, b_pin = beyond
                chosen = (wire_sheet, wire, b_sheet, b_comp, b_dev, b_pin, via_terminal)
                wire_no = str(wire.number or wire.net or "") or wire_no
                break
            if terminal_fallback is None:
                terminal_fallback = (wire_sheet, wire, dev_sheet, comp, device, far_pin)
                wire_no = str(wire.number or wire.net or "") or wire_no
            continue
        chosen = (wire_sheet, wire, dev_sheet, comp, device, far_pin, via_terminal)
        wire_no = str(wire.number or wire.net or "") or wire_no
        break
    if chosen is not None:
        _wire_sheet, _wire, dev_sheet, comp, device, far_pin, via_terminal = chosen
        device_id, function, tag = _connected_identity(comp, device, far_pin)
        line = _io_connected_loc(project, sheets, dev_sheet, comp, device)
        return device_id, function, wire_no, dev_sheet.id, line, tag, via_terminal
    if terminal_fallback is not None:
        _wire_sheet, _wire, dev_sheet, comp, device, _far_pin = terminal_fallback
        term_ref = comp.id
        line = _io_connected_loc(project, sheets, dev_sheet, comp, device)
        piece = _tag_piece(term_ref) or term_ref
        return f"Field (via {term_ref})", "", wire_no, dev_sheet.id, line, f"Field_{piece}", term_ref
    return "", "", wire_no, "", "", "", ""


def _io_connected_loc(
    project: Project,
    sheets: list[Sheet],
    dev_sheet: Sheet,
    comp: Component,
    device: Device | None,
) -> str:
    """Rung line on ladder/IO sheets, or printed zone-grid location on NEMA non-rung sheets."""

    from panelcad.core.ladder import sheet_uses_nema_rung_numbers
    from panelcad.core.xref import component_location, component_rung_y, xref_style
    from panelcad.core.zones import nema_line_at, sheet_number

    if xref_style(project, dev_sheet) == "nema" and not sheet_uses_nema_rung_numbers(dev_sheet):
        return component_location(project, dev_sheet, comp, device).page_zone()
    rung_y = component_rung_y(comp, device)
    return str(nema_line_at(dev_sheet, rung_y, sheet_number(sheets, dev_sheet.id), project=project))


def _connected_point_info(
    project: Project,
    catalog: Catalog,
    comp_id: str,
    pin_id: str,
    continuations: dict[str, list[str]],
) -> tuple[str, str, str, str, str, str, str]:
    other, function, wire_no, dev_sheet, line, connected_tag, via_terminal = _connected_end(
        project, catalog, comp_id, pin_id
    )
    # Points 8–15 are drawn on the continuation card (IO1_2.I08),
    # so the wire does not land on the home id.
    if not other and not wire_no:
        for cont_id in continuations.get(comp_id, ()):
            other, function, wire_no, dev_sheet, line, connected_tag, via_terminal = _connected_end(
                project, catalog, cont_id, pin_id
            )
            if other or wire_no:
                break
    return other, function, wire_no, dev_sheet, line, connected_tag, via_terminal


def _generic_io_description_parts(
    *,
    head: str,
    other: str,
    function: str,
    via_terminal: str,
    wire_no: str,
    dev_sheet: str,
    line: str,
) -> tuple[list[str], list[str]]:
    """Prefix and suffix segments generated around a generic PLC point note."""

    prefix = [head]
    if function:
        prefix.append(function)
    if via_terminal and f"via {via_terminal}" not in other:
        prefix.append(f"via {via_terminal}")
    suffix: list[str] = []
    if wire_no:
        suffix.append(f"wire {wire_no}")
    if dev_sheet and line:
        loc_kind = "zone" if "-" in line else "line"
        suffix.append(f"sheet {dev_sheet} {loc_kind} {line}")
    return prefix, suffix


def _format_generic_io_description(
    *,
    head: str,
    other: str,
    function: str,
    via_terminal: str,
    note: str,
    wire_no: str,
    dev_sheet: str,
    line: str,
) -> str:
    prefix, suffix = _generic_io_description_parts(
        head=head,
        other=other,
        function=function,
        via_terminal=via_terminal,
        wire_no=wire_no,
        dev_sheet=dev_sheet,
        line=line,
    )
    parts = list(prefix)
    if note and note != function:
        parts.append(note)
    parts.extend(suffix)
    return ", ".join(parts)


def _unwrap_generic_note(text: str, prefix: list[str], suffix: list[str]) -> str:
    """Extract the custom note from a generic PLC description if wrapped in generated parts."""

    bare = ", ".join(prefix + suffix)
    if text == bare:
        return ""
    if prefix and suffix:
        head = ", ".join(prefix) + ", "
        tail = ", " + ", ".join(suffix)
        if text.startswith(head) and text.endswith(tail) and len(text) > len(head) + len(tail):
            return text[len(head) : len(text) - len(tail)].strip()
    elif prefix:
        head = ", ".join(prefix) + ", "
        if text.startswith(head):
            return text[len(head) :].strip()
    elif suffix:
        tail = ", " + ", ".join(suffix)
        if text.endswith(tail):
            return text[: len(text) - len(tail)].strip()
    return text


def parse_io_slot(raw: Any, *, default: int = 1) -> int:
    """Parse an I/O rack or chassis slot, preserving 0 while defaulting blank values."""

    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError("slot must be an integer")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return default
        return int(text)
    return int(raw)


def _collect_io_rows(
    project: Project,
    catalog: Catalog,
    *,
    ignore_generic_tags: bool = False,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    used_tags: set[str] = set()
    continuations = _continuation_ids(project)
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or symbol_role(device) != "plc":
                continue
            # Points 8–15 already have the home module's slot and address.
            if str(comp.properties.get("io_continuation") or "").strip():
                continue
            io_map = comp.properties.get("io") if isinstance(comp.properties.get("io"), dict) else {}
            labels = comp.properties.get("pin_labels") if isinstance(comp.properties.get("pin_labels"), dict) else {}
            raw_slot = comp.properties.get("slot")
            slot = "" if raw_slot is None else str(raw_slot).strip()
            is_io_module = bool(comp.properties.get("io_module"))
            for pin in device.pins:
                kind = _io_type(pin.id, pin.electrical)
                if kind is None:
                    continue
                meta = io_map.get(pin.id) if isinstance(io_map.get(pin.id), dict) else {}
                if str(meta.get("type") or "").upper() in {"DI", "DO", "AI", "AO"}:
                    kind = str(meta.get("type")).upper()
                note = str(meta.get("description") or "").strip()
                other, function, wire_no, dev_sheet, line, connected_tag, via_terminal = (
                    _connected_point_info(project, catalog, comp.id, pin.id, continuations)
                )
                if not wire_no:
                    wire_no = str(meta.get("wire") or "")
                spare = "no" if other or wire_no else "yes"
                if str(meta.get("field") or "").lower() == "spare":
                    spare = "yes"
                explicit_tag = (
                    ""
                    if ignore_generic_tags and not is_io_module
                    else str(meta.get("tag") or "").strip()
                )
                if explicit_tag:
                    tag = explicit_tag
                elif other:
                    tag = connected_tag or other
                else:
                    tag = f"Spare_{pin.id}"
                stored = str(meta.get("address") or "").strip()
                sheet_address = ""
                address_style = ""
                if is_io_module:
                    sheet_address, address_style = _module_sheet_address(catalog, comp, pin.id)
                    if sheet_address:
                        stored = sheet_address
                point = stored or _point_label(pin.id, labels)
                tag = _unique_io_tag(tag, used_tags)
                if spare == "yes":
                    description = note or "spare"
                    function = ""
                    line = ""
                    dev_sheet = ""
                    other = ""
                elif is_io_module:
                    field_ref = str(meta.get("field_ref") or "")
                    other = field_ref
                    function = ""
                    line = ""
                    dev_sheet = sheet.id if field_ref else ""
                    description = note or field_ref or tag
                else:
                    description = _format_generic_io_description(
                        head=other or tag,
                        other=other or "",
                        function=function,
                        via_terminal=via_terminal,
                        note=note,
                        wire_no=wire_no,
                        dev_sheet=dev_sheet,
                        line=line,
                    )
                rows.append(
                    {
                        "sheet": sheet.id,
                        "module": comp.id,
                        "address": pin.id,
                        "type": kind,
                        "description": description,
                        "wire": wire_no,
                        "device": other,
                        "terminal": via_terminal if spare != "yes" else "",
                        "library_id": comp.library_id,
                        "point": point,
                        "tag": tag,
                        "function": function,
                        "line": line,
                        "spare": spare,
                        "device_sheet": dev_sheet,
                        "slot": slot,
                        "start_address": _module_start_address(comp, device),
                        "field": str(meta.get("field") or ""),
                        "sheet_address": sheet_address,
                        "address_style": address_style,
                        "platform": str(comp.properties.get("platform") or ""),
                    }
                )
    return rows


def io_rows(project: Project, catalog: Catalog) -> list[dict[str, str]]:
    """PLC and I/O-module points: address, type, tag, description, device, and spares.

    ``address`` is the pin id (I0_0) so a spreadsheet import still matches the symbol.
    ``point`` is the address as drawn (I0.0). ``description`` is the connected device:
    tag, function, wire number, sheet, and line. A contact reports its parent device
    (M1, not M1-14) and a tag built from that parent plus the contact role.
    Unlanded points are spares. A continuation card is the same module drawn
    again for the next eight points, so its pins stay on the home module.
    """

    from panelcad.core.io_sheets import pull_io_sheet_edits

    pull_io_sheet_edits(project, catalog)
    return _collect_io_rows(project, catalog)


def _module_sheet_address(catalog: Catalog, comp: Component, pin_id: str) -> tuple[str, str]:
    """Platform address from the module record. Same function the sheet uses."""

    from panelcad.library.io_modules import find_module, point_address

    try:
        module = find_module(catalog, str(comp.properties.get("io_module") or ""))
        point = module.point(pin_id)
    except (KeyError, ValueError):
        return "", ""
    raw_base = comp.properties.get("address_base")
    base = module.address_base if raw_base in (None, "") else int(raw_base)
    text = point_address(
        module,
        point,
        slot=parse_io_slot(comp.properties.get("slot"), default=1),
        position=int(comp.properties.get("position") or 1),
        address_base=base,
    )
    return text, module.address_style


def _norm_row(row: dict[str, Any]) -> dict[str, str]:
    return {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}


def _has_generic_plc(project: Project, catalog: Catalog) -> bool:
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS:
            continue
        for comp in sheet.components:
            if comp.properties.get("io_module") or str(comp.properties.get("io_continuation") or "").strip():
                continue
            device = _device(catalog, comp)
            if device is not None and symbol_role(device) == "plc":
                return True
    return False


def import_io_csv(project: Project, catalog: Catalog, path: Path | str) -> dict[str, Any]:
    """Fill PLC pin descriptions and tags from a spreadsheet. Does not create modules."""
    raw = Path(path).read_text(encoding="utf-8-sig")
    raw_rows = [raw_row for raw_row in csv.DictReader(StringIO(raw)) if raw_row]
    updated: list[str] = []
    errors: list[str] = []
    if not raw_rows:
        return {"updated": updated, "errors": errors}
    continuations = _continuation_ids(project)
    pre_rows: dict[tuple[str, str, str], dict[str, str]] = {}
    auto_tags: dict[tuple[str, str, str], str] = {}
    pre_notes: dict[tuple[str, str, str], str] = {}
    pre_explicit_tags: dict[tuple[str, str, str], str] = {}
    if _has_generic_plc(project, catalog):
        pre_rows = {
            (item["sheet"], item["module"], item["address"]): item
            for item in _collect_io_rows(project, catalog)
        }
        auto_tags = {
            (item["sheet"], item["module"], item["address"]): item["tag"]
            for item in _collect_io_rows(project, catalog, ignore_generic_tags=True)
        }
        for page in project.sheets:
            if page.kind not in SCHEMATIC_KINDS:
                continue
            for item in page.components:
                if item.properties.get("io_module"):
                    continue
                item_io = item.properties.get("io")
                if not isinstance(item_io, dict):
                    continue
                for pid, raw_meta in item_io.items():
                    if not isinstance(raw_meta, dict):
                        continue
                    key = (page.id, item.id, str(pid))
                    pre_notes[key] = str(raw_meta.get("description") or "").strip()
                    pre_explicit_tags[key] = str(raw_meta.get("tag") or "").strip()
    for raw_row in raw_rows:
        row = _norm_row(raw_row)
        module = row.get("module") or row.get("ref") or row.get("plc") or ""
        address = row.get("address") or row.get("pin") or ""
        if not module or not address:
            errors.append("row needs module and address")
            continue
        sheet_id = row.get("sheet") or ""
        comp: Component | None = None
        sheet: Sheet | None = None
        pages = (
            [project.sheet(sheet_id)]
            if sheet_id
            else [page for page in project.sheets if page.kind in SCHEMATIC_KINDS]
        )
        for page in pages:
            try:
                comp = page.component(module)
                sheet = page
                break
            except KeyError:
                continue
        if comp is None or sheet is None:
            errors.append(f"no module {module}")
            continue
        device = _device(catalog, comp)
        if device is None or symbol_role(device) != "plc":
            errors.append(f"{module} is not a PLC")
            continue
        pin_id = address
        if io_module_row := bool(comp.properties.get("io_module")):
            from panelcad.core.io_sheets import resolve_point_id

            try:
                pin_id = resolve_point_id(comp, catalog, address)
            except ValueError as exc:
                errors.append(str(exc))
                continue
        elif not any(pin.id == address for pin in device.pins):
            errors.append(f"{module} has no address {address}")
            continue
        address = pin_id
        io_module = io_module_row
        description = row.get("description") or row.get("desc") or ""
        kind = (row.get("type") or "").upper()
        wire_no = row.get("wire") or row.get("wire_number") or row.get("number") or ""
        tag = row.get("tag") or ""
        field = (row.get("field") or "").lower()
        io_map = dict(comp.properties.get("io") or {})
        if io_module:
            meta = dict(io_map[address]) if isinstance(io_map.get(address), dict) else {}
            if description:
                meta["description"] = description
                meta["user_edited"] = True
            if kind:
                meta["type"] = kind
            if wire_no:
                meta["wire"] = wire_no
            if tag:
                meta["tag"] = tag
                meta["user_edited"] = True
            if field:
                meta["field"] = field
                meta["field_library"] = ""
                meta["user_edited"] = True
            io_map[address] = meta
        else:
            existing = dict(io_map[address]) if isinstance(io_map.get(address), dict) else {}
            meta = dict(existing)
            key = (sheet.id, comp.id, address)
            pre_row = pre_rows.get(key)
            pre_note = pre_notes.get(key, str(existing.get("description") or "").strip())
            pre_explicit_tag = pre_explicit_tags.get(key, str(existing.get("tag") or "").strip())
            old_note = str(existing.get("description") or "").strip()
            pin_obj = next((pin for pin in device.pins if pin.id == address), None)
            other, function, conn_wire, dev_sheet, line, connected_tag, via_terminal = (
                _connected_point_info(project, catalog, comp.id, address, continuations)
            )
            auto_base_tag = (connected_tag or other) if other else f"Spare_{address}"
            auto_unique_tag = auto_tags.get(key, "")

            if "type" in row:
                default_kind = (
                    (_io_type(pin_obj.id, pin_obj.electrical) or "") if pin_obj is not None else ""
                )
                if kind in {"DI", "DO", "AI", "AO"} and kind != default_kind:
                    meta["type"] = kind
                elif not kind or kind == default_kind:
                    meta.pop("type", None)

            if "wire" in row or "wire_number" in row or "number" in row:
                if wire_no and wire_no != conn_wire:
                    meta["wire"] = wire_no
                else:
                    meta.pop("wire", None)

            effective_wire = conn_wire or str(meta.get("wire") or "")
            spare = "no" if other or effective_wire else "yes"
            if str(meta.get("field") or "").lower() == "spare":
                spare = "yes"

            if "tag" in row:
                if not tag:
                    meta.pop("tag", None)
                elif pre_row is not None and tag == pre_row["tag"]:
                    if pre_explicit_tag:
                        meta["tag"] = pre_explicit_tag
                    else:
                        meta.pop("tag", None)
                elif tag == auto_base_tag or (auto_unique_tag and tag == auto_unique_tag):
                    meta.pop("tag", None)
                else:
                    meta["tag"] = tag

            if "description" in row or "desc" in row:
                if not description:
                    new_note = ""
                elif pre_row is not None and description == pre_row["description"]:
                    new_note = pre_note
                elif spare == "yes":
                    new_note = "" if description.lower() == "spare" else description
                else:
                    effective_tag = str(meta.get("tag") or "").strip() or auto_base_tag
                    prefix, suffix = _generic_io_description_parts(
                        head=other or effective_tag,
                        other=other or "",
                        function=function,
                        via_terminal=via_terminal,
                        wire_no=effective_wire,
                        dev_sheet=dev_sheet,
                        line=line,
                    )
                    new_note = _unwrap_generic_note(description, prefix, suffix)
                    if (
                        new_note == description
                        and not other
                        and pre_row is not None
                        and pre_row["tag"]
                        and pre_row["tag"] != effective_tag
                    ):
                        alt_prefix, alt_suffix = _generic_io_description_parts(
                            head=pre_row["tag"],
                            other=other or "",
                            function=function,
                            via_terminal=via_terminal,
                            wire_no=effective_wire,
                            dev_sheet=dev_sheet,
                            line=line,
                        )
                        new_note = _unwrap_generic_note(description, alt_prefix, alt_suffix)

                if new_note:
                    meta["description"] = new_note
                    labels = dict(comp.properties.get("pin_labels") or {})
                    labels[address] = new_note
                    comp.properties["pin_labels"] = labels
                else:
                    meta.pop("description", None)
                    if old_note:
                        labels = dict(comp.properties.get("pin_labels") or {})
                        if labels.get(address) == old_note:
                            labels.pop(address, None)
                            if labels:
                                comp.properties["pin_labels"] = labels
                            else:
                                comp.properties.pop("pin_labels", None)

            if meta:
                io_map[address] = meta
            else:
                io_map.pop(address, None)
        if io_map:
            comp.properties["io"] = io_map
        else:
            comp.properties.pop("io", None)
        if wire_no:
            for wire in _lands(sheet, comp.id, address):
                if not str(wire.number or "").strip():
                    wire.number = wire_no
        updated.append(f"{module}.{address}")
    return {"updated": updated, "errors": errors}


def assign_item_numbers(project: Project) -> int:
    """Store the BOM item number on each device so a panel balloon can show it."""
    item = 1
    for sheet in project.sheets:
        for comp in sheet.components:
            if str(comp.properties.get("bom") or "").lower() == "no":
                continue
            comp.properties["item"] = str(item)
            item += 1
    return item - 1


def cable_rows(project: Project) -> list[dict[str, str]]:
    """Field-cable schedule when the project has cables, else wires that share ``wire.cable``."""

    from panelcad.core.cables import cable_rows as _rows

    return _rows(project)


def panel_wire_annotations(project: Project, catalog: Catalog | None = None) -> list[dict[str, str]]:
    """Wire number, resolved color, and gauge beside the panel footprint of each end."""
    loc: dict[str, tuple[str, float, float]] = {}
    for sheet in project.sheets:
        if sheet.kind not in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
    ctx = ProjectConductorContext(project, catalog)
    rows: list[dict[str, str]] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        comps_by_id = ctx.comps_by_sheet.get(sheet.id, {})
        for wire in sheet.wires:
            frm = str(wire.frm).split(".", 1)[0]
            to = str(wire.to).split(".", 1)[0]
            src = loc.get(frm)
            dst = loc.get(to)
            net_raw = str(wire.net or "").strip()
            num_raw = str(wire.number or "").strip()
            ends = make_wire_ends(sheet, project, wire, ctx.catalog, comps_by_id)
            gauge, color, _wire_type, _cls = resolve_conductor_spec(
                ctx,
                sheet,
                explicit_color=str(wire.color or ""),
                explicit_gauge=str(wire.gauge or ""),
                explicit_type=str(getattr(wire, "wire_type", "") or ""),
                net=net_raw,
                number=num_raw,
                ends=ends,
                wires=[wire],
                blank_gauge=wire.gauge,
            )
            rows.append(
                {
                    "sheet": sheet.id,
                    "wire": wire.id,
                    "number": wire.number,
                    "color": color,
                    "gauge": gauge,
                    "cable": wire.cable,
                    "from": wire.frm,
                    "to": wire.to,
                    "from_panel": src[0] if src else "",
                    "from_x": f"{src[1]:g}" if src else "",
                    "from_y": f"{src[2]:g}" if src else "",
                    "to_panel": dst[0] if dst else "",
                    "to_x": f"{dst[1]:g}" if dst else "",
                    "to_y": f"{dst[2]:g}" if dst else "",
                }
            )
    return rows
