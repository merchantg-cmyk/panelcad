"""Idempotent in-memory load migrations for PanelCAD project documents."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from panelcad.core.models import Project, Sheet

NEMA_OVERLOAD_LIBRARY_ID = "nema.protection.overload"
LEGACY_NEMA_OL_LINE_PIN_MAP: dict[str, str] = {
    "T1": "1",
    "T2": "3",
    "T3": "5",
}


def _mapped_legacy_pin(pin: object) -> str | None:
    cleaned = str(pin or "").strip()
    if not cleaned:
        return None
    return LEGACY_NEMA_OL_LINE_PIN_MAP.get(cleaned.upper())


def _rewrite_endpoint(raw: str, ol_refs: set[str]) -> tuple[str, bool]:
    text = str(raw or "")
    if not text or not ol_refs:
        return text, False
    for sep in (".", ":"):
        if sep in text:
            ref, pin = text.rsplit(sep, 1)
            if ref in ol_refs:
                mapped = _mapped_legacy_pin(pin)
                if mapped is not None:
                    return f"{ref}{sep}{mapped}", True
            break
    return text, False


def _rewrite_link(
    link: str,
    sheet_ol_refs: dict[str, set[str]],
    fallback_ol_refs: set[str],
    default_sheet: str = "",
    unknown_sheet_refs: set[str] | None = None,
) -> tuple[str, bool]:
    changed = False
    parts: list[str] = []
    unknown_refs = unknown_sheet_refs or set()
    for piece in str(link).split("|"):
        if ":" in piece:
            sid, end = piece.split(":", 1)
            refs = sheet_ol_refs.get(sid)
            if refs is None:
                refs = unknown_refs
            new_end, hit = _rewrite_endpoint(end, refs)
            if hit:
                changed = True
            parts.append(f"{sid}:{new_end}")
        else:
            refs = (
                sheet_ol_refs.get(default_sheet, set()) | fallback_ol_refs
                if default_sheet
                else fallback_ol_refs
            )
            new_piece, hit = _rewrite_endpoint(piece, refs)
            if hit:
                changed = True
            parts.append(new_piece)
    return "|".join(parts), changed


def _migrate_overload_component(comp: Any) -> bool:
    changed = False
    overrides = getattr(comp, "pin_overrides", None)
    if isinstance(overrides, dict) and overrides:
        remapped_ov: dict[str, Any] = {}
        ov_changed = False
        for key, value in overrides.items():
            mapped = _mapped_legacy_pin(key)
            if mapped is not None:
                if mapped not in overrides and mapped not in remapped_ov:
                    remapped_ov[mapped] = value
                ov_changed = True
            else:
                remapped_ov[key] = value
        if ov_changed:
            comp.pin_overrides = remapped_ov
            changed = True

    props = getattr(comp, "properties", None)
    if not isinstance(props, dict):
        return changed

    pin_labels = props.get("pin_labels")
    if isinstance(pin_labels, dict) and pin_labels:
        remapped_labels: dict[str, Any] = {}
        labels_changed = False
        for key, value in pin_labels.items():
            mapped = _mapped_legacy_pin(key)
            if mapped is not None:
                if mapped not in pin_labels and mapped not in remapped_labels:
                    remapped_labels[mapped] = value
                labels_changed = True
            else:
                remapped_labels[key] = value
        if labels_changed:
            props["pin_labels"] = remapped_labels
            changed = True

    hidden = props.get("hidden_pins")
    if isinstance(hidden, list) and hidden:
        remapped_hidden: list[str] = []
        hidden_changed = False
        for pin in hidden:
            pin_s = str(pin)
            mapped = _mapped_legacy_pin(pin_s)
            target = mapped if mapped is not None else pin_s
            if target != pin_s:
                hidden_changed = True
            if target not in remapped_hidden:
                remapped_hidden.append(target)
        if hidden_changed:
            props["hidden_pins"] = remapped_hidden
            changed = True

    return changed


def _rewrite_terminal_token(raw: str, ol_refs: set[str], device_is_ol: bool) -> tuple[str, bool]:
    text = str(raw or "")
    if not text:
        return text, False
    updated, hit = _rewrite_endpoint(text, ol_refs)
    if hit:
        return updated, True
    if device_is_ol and "." not in text and ":" not in text:
        mapped = _mapped_legacy_pin(text)
        if mapped is not None:
            return mapped, True
    return text, False


def _migrate_sheet_property_refs(props: dict[str, Any], ol_refs: set[str]) -> bool:
    if not props or not ol_refs:
        return False
    changed = False
    for key in ("jumpers", "terminal_links", "panel_wiring"):
        entries = props.get(key)
        if not isinstance(entries, list):
            continue
        for idx, entry in enumerate(entries):
            if isinstance(entry, str):
                updated, hit = _rewrite_endpoint(entry, ol_refs)
                if hit:
                    entries[idx] = updated
                    changed = True
            elif isinstance(entry, dict):
                for field in ("from", "frm", "to", "from_ref", "to_ref"):
                    if isinstance(entry.get(field), str):
                        updated, hit = _rewrite_endpoint(entry[field], ol_refs)
                        if hit:
                            entry[field] = updated
                            changed = True
                ref = str(entry.get("ref") or entry.get("device") or "")
                if ref in ol_refs:
                    for pin_field in ("pin", "from_pin", "to_pin"):
                        if isinstance(entry.get(pin_field), str):
                            mapped = _mapped_legacy_pin(entry[pin_field])
                            if mapped is not None:
                                entry[pin_field] = mapped
                                changed = True
    return changed


def _migrate_sheet_internal(
    sheet: Any,
    sheet_ol_refs: dict[str, set[str]],
    fallback_ol_refs: set[str],
    *,
    unknown_sheet_refs: set[str] | None = None,
) -> bool:
    changed = False
    ol_refs = sheet_ol_refs.get(sheet.id, set())
    unknown_refs = unknown_sheet_refs or set()

    for comp in getattr(sheet, "components", None) or ():
        if comp.library_id == NEMA_OVERLOAD_LIBRARY_ID:
            if _migrate_overload_component(comp):
                changed = True
        props = getattr(comp, "properties", None)
        if isinstance(props, dict):
            dest_ref = str(props.get("dest_ref") or "")
            if dest_ref and isinstance(props.get("dest_pin"), str):
                dest_sheet = str(props.get("dest_sheet") or "").strip()
                target_refs = (
                    sheet_ol_refs.get(dest_sheet, unknown_refs)
                    if dest_sheet
                    else fallback_ol_refs
                )
                if dest_ref in target_refs:
                    mapped = _mapped_legacy_pin(props["dest_pin"])
                    if mapped is not None:
                        props["dest_pin"] = mapped
                        changed = True
            link = props.get("link")
            if isinstance(link, str) and link:
                new_link, hit = _rewrite_link(
                    link,
                    sheet_ol_refs,
                    fallback_ol_refs,
                    default_sheet=sheet.id,
                    unknown_sheet_refs=unknown_refs,
                )
                if hit:
                    props["link"] = new_link
                    changed = True

    if ol_refs:
        for wire in getattr(sheet, "wires", None) or ():
            new_frm, hit_frm = _rewrite_endpoint(wire.frm, ol_refs)
            if hit_frm:
                wire.frm = new_frm
                changed = True
            new_to, hit_to = _rewrite_endpoint(wire.to, ol_refs)
            if hit_to:
                wire.to = new_to
                changed = True
        sheet_props = getattr(sheet, "properties", None)
        if isinstance(sheet_props, dict):
            if _migrate_sheet_property_refs(sheet_props, ol_refs):
                changed = True

    return changed


def migrate_legacy_nema_overload_sheet(
    sheet: Sheet,
    *,
    extra_overload_refs: Iterable[str] | None = None,
    overload_refs_by_sheet: Mapping[str, Iterable[str]] | None = None,
    non_overload_refs_by_sheet: Mapping[str, Iterable[str]] | None = None,
) -> bool:
    """Rewrite legacy T1/T2/T3 line pins on ``nema.protection.overload`` in a single sheet.

    Optional ``extra_overload_refs`` (overload ids on other sheets),
    ``overload_refs_by_sheet`` (per-sheet overload ids for other sheets), and
    ``non_overload_refs_by_sheet`` (per-sheet non-overload ids for other sheets)
    let cross-sheet off-page ``dest_pin`` and ``link`` properties rewrite cleanly
    even when ``sheet`` itself has no overload while preventing unqualified refs
    from rewriting when an id clashes with a non-overload on another sheet.

    Idempotent: calling a second time makes no changes and returns ``False``.
    """

    own_ol_refs: set[str] = set()
    own_non_ol_refs: set[str] = set()
    for comp in getattr(sheet, "components", None) or ():
        if comp.library_id == NEMA_OVERLOAD_LIBRARY_ID:
            own_ol_refs.add(comp.id)
        else:
            own_non_ol_refs.add(comp.id)

    sheet_ol_refs: dict[str, set[str]] = {}
    by_sheet_ol_refs: set[str] = set()
    if overload_refs_by_sheet:
        for sid, refs in overload_refs_by_sheet.items():
            sid_s = str(sid)
            if sid_s == sheet.id:
                continue
            ref_set = {str(r) for r in refs if r}
            sheet_ol_refs[sid_s] = ref_set
            by_sheet_ol_refs.update(ref_set)

    other_non_ol_refs: set[str] = set()
    if non_overload_refs_by_sheet:
        for sid, refs in non_overload_refs_by_sheet.items():
            sid_s = str(sid)
            if sid_s == sheet.id:
                continue
            sheet_ol_refs.setdefault(sid_s, set())
            other_non_ol_refs.update(str(r) for r in refs if r)

    sheet_ol_refs[sheet.id] = own_ol_refs

    extra_refs = {str(r) for r in (extra_overload_refs or ()) if r}
    if not own_ol_refs and not extra_refs and not by_sheet_ol_refs:
        return False

    if extra_overload_refs is not None:
        fallback_ol_refs = own_ol_refs | (extra_refs - own_non_ol_refs)
    else:
        cross_fallback = by_sheet_ol_refs - other_non_ol_refs
        fallback_ol_refs = (own_ol_refs - other_non_ol_refs) | (
            cross_fallback - own_non_ol_refs
        )

    has_sheet_map = (
        overload_refs_by_sheet is not None or non_overload_refs_by_sheet is not None
    )
    unknown_sheet_refs = (
        extra_refs if (extra_overload_refs is not None and not has_sheet_map) else None
    )
    return _migrate_sheet_internal(
        sheet,
        sheet_ol_refs,
        fallback_ol_refs,
        unknown_sheet_refs=unknown_sheet_refs,
    )


def _migrate_reconstruct_obj(
    store: Any,
    sheet_ol_refs: dict[str, set[str]],
    global_ol_refs: set[str],
) -> bool:
    if store is None:
        return False
    changed = False
    for step in getattr(store, "checklist", None) or ():
        new_from, hit_from = _rewrite_endpoint(getattr(step, "from_ref", ""), global_ol_refs)
        if hit_from:
            step.from_ref = new_from
            changed = True
        new_to, hit_to = _rewrite_endpoint(getattr(step, "to_ref", ""), global_ol_refs)
        if hit_to:
            step.to_ref = new_to
            changed = True
    for item in getattr(store, "items", None) or ():
        term = str(getattr(item, "terminal", "") or "")
        if not term:
            continue
        item_sheet = str(getattr(item, "sheet", "") or "")
        refs = sheet_ol_refs.get(item_sheet, global_ol_refs) if item_sheet else global_ol_refs
        is_ol = (
            getattr(item, "library_id", "") == NEMA_OVERLOAD_LIBRARY_ID
            or str(getattr(item, "placed_ref", "") or "") in refs
            or (not getattr(item, "library_id", "") and str(getattr(item, "tag", "") or "") in refs)
        )
        if is_ol:
            mapped = _mapped_legacy_pin(term)
            if mapped is not None:
                item.terminal = mapped
                changed = True
    return changed


def _migrate_embedded_reconstruct_dict(
    data: dict[str, Any],
    sheet_ol_refs: dict[str, set[str]],
    global_ol_refs: set[str],
) -> bool:
    changed = False
    inferred = data.get("inferred_wires")
    if isinstance(inferred, list):
        for row in inferred:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("sheet") or "")
            refs = sheet_ol_refs.get(sid, global_ol_refs) if sid else global_ol_refs
            for field in ("from", "to"):
                if isinstance(row.get(field), str):
                    updated, hit = _rewrite_endpoint(row[field], refs)
                    if hit:
                        row[field] = updated
                        changed = True
    rec = data.get("reconstruct")
    if isinstance(rec, dict):
        checklist = rec.get("checklist")
        if isinstance(checklist, list):
            for step in checklist:
                if not isinstance(step, dict):
                    continue
                for field in ("from_ref", "to_ref"):
                    if isinstance(step.get(field), str):
                        updated, hit = _rewrite_endpoint(step[field], global_ol_refs)
                        if hit:
                            step[field] = updated
                            changed = True
        items = rec.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("terminal"), str):
                    continue
                sid = str(item.get("sheet") or "")
                refs = sheet_ol_refs.get(sid, global_ol_refs) if sid else global_ol_refs
                is_ol = (
                    item.get("library_id") == NEMA_OVERLOAD_LIBRARY_ID
                    or str(item.get("placed_ref") or "") in refs
                    or (not item.get("library_id") and str(item.get("tag") or "") in refs)
                )
                if is_ol:
                    mapped = _mapped_legacy_pin(item["terminal"])
                    if mapped is not None:
                        item["terminal"] = mapped
                        changed = True
    return changed


def migrate_legacy_nema_overload_pins(project: Project) -> bool:
    """Rewrite legacy T1/T2/T3 line pins on ``nema.protection.overload`` components to 1/3/5.

    Only rewrites references targeting components whose ``library_id`` is
    ``nema.protection.overload``. Motors, contactors, disconnects, drives, and
    ``nema.protection.overload_1ph`` are never touched.

    Idempotent: calling a second time makes no changes and returns ``False``.
    """

    sheets = getattr(project, "sheets", None) or ()
    sheet_ol_refs: dict[str, set[str]] = {}
    all_ol_refs: set[str] = set()
    non_ol_refs: set[str] = set()
    for sheet in sheets:
        ol_refs: set[str] = set()
        for comp in getattr(sheet, "components", None) or ():
            if comp.library_id == NEMA_OVERLOAD_LIBRARY_ID:
                ol_refs.add(comp.id)
                all_ol_refs.add(comp.id)
            else:
                non_ol_refs.add(comp.id)
        sheet_ol_refs[sheet.id] = ol_refs

    global_ol_refs = all_ol_refs - non_ol_refs
    changed = False

    if all_ol_refs:
        for sheet in sheets:
            if _migrate_sheet_internal(sheet, sheet_ol_refs, global_ol_refs):
                changed = True

        for cable in getattr(project, "cables", None) or ():
            from_is_ol = str(getattr(cable, "from_device", "") or "") in global_ol_refs
            to_is_ol = str(getattr(cable, "to_device", "") or "") in global_ol_refs
            if from_is_ol and getattr(cable, "from_terminals", None):
                for idx, term in enumerate(cable.from_terminals):
                    updated, hit = _rewrite_terminal_token(term, global_ol_refs, True)
                    if hit:
                        cable.from_terminals[idx] = updated
                        changed = True
            if to_is_ol and getattr(cable, "to_terminals", None):
                for idx, term in enumerate(cable.to_terminals):
                    updated, hit = _rewrite_terminal_token(term, global_ol_refs, True)
                    if hit:
                        cable.to_terminals[idx] = updated
                        changed = True
            for assign in getattr(cable, "assignments", None) or ():
                sid = str(getattr(assign, "sheet", "") or "")
                refs = sheet_ol_refs.get(sid, global_ol_refs) if sid else global_ol_refs
                new_p, hit_p = _rewrite_terminal_token(
                    getattr(assign, "panel_terminal", ""), refs, from_is_ol
                )
                if hit_p:
                    assign.panel_terminal = new_p
                    changed = True
                new_f, hit_f = _rewrite_terminal_token(
                    getattr(assign, "field_terminal", ""), refs, to_is_ol
                )
                if hit_f:
                    assign.field_terminal = new_f
                    changed = True

    rec_store = getattr(project, "reconstruct", None)
    if rec_store is not None:
        if _migrate_reconstruct_obj(rec_store, sheet_ol_refs, global_ol_refs):
            changed = True

    proj_props = getattr(project, "properties", None)
    if isinstance(proj_props, dict):
        embedded = proj_props.get("panelcad_reconstruct")
        if isinstance(embedded, dict):
            if _migrate_embedded_reconstruct_dict(embedded, sheet_ol_refs, global_ol_refs):
                changed = True

    return changed
