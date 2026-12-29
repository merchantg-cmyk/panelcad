"""Altered-reality focus mode specifications and circuit diagnosis helpers.

Pure Python core module with zero Qt imports. Builds focus plans and concise
"Circuit Logic & What Went Wrong" summaries directly from the existing
``core.troubleshoot``, ``core.troubleshoot_guide``, and
``core.troubleshoot_trace`` modules without guessing missing values.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

from panelcad.core.models import Project
from panelcad.core.troubleshoot import (
    SYMPTOMS,
    circuit_for,
    normalize_symptom,
    safety_block,
)
from panelcad.core.troubleshoot_guide import guide
from panelcad.core.troubleshoot_trace import trace_target
from panelcad.core.xref_index import QueryError
from panelcad.library.catalog import Catalog
from panelcad.library.panel import _CHILD_TAG

UNKNOWN_TEXT = "?"


class FocusMode(str, Enum):
    """Altered-reality display modes for Troubleshoot focus views."""

    NORMAL = "normal"
    DIM_OTHERS = "dim_others"
    ISOLATE_CIRCUIT = "isolate_circuit"
    FAULT_PATH = "fault_path"


DEFAULT_FOCUS_MODE = FocusMode.NORMAL

FOCUS_MODE_ORDER: tuple[FocusMode, ...] = (
    FocusMode.NORMAL,
    FocusMode.DIM_OTHERS,
    FocusMode.ISOLATE_CIRCUIT,
    FocusMode.FAULT_PATH,
)


@dataclass(frozen=True)
class FocusModeSpec:
    """Opacity and label parameters for a single focus mode."""

    mode: FocusMode
    label: str
    description: str
    non_focus_opacity: float
    furniture_opacity: float
    enclosure_opacity: float


FOCUS_MODE_SPECS: dict[FocusMode, FocusModeSpec] = {
    FocusMode.NORMAL: FocusModeSpec(
        mode=FocusMode.NORMAL,
        label="Normal",
        description="Standard drawing contrast with trace outline markers.",
        non_focus_opacity=1.0,
        furniture_opacity=1.0,
        enclosure_opacity=1.0,
    ),
    FocusMode.DIM_OTHERS: FocusModeSpec(
        mode=FocusMode.DIM_OTHERS,
        label="Dim Others",
        description="Fade non-focused wires and devices while keeping context faintly visible.",
        non_focus_opacity=0.18,
        furniture_opacity=0.35,
        enclosure_opacity=0.55,
    ),
    FocusMode.ISOLATE_CIRCUIT: FocusModeSpec(
        mode=FocusMode.ISOLATE_CIRCUIT,
        label="Isolate Circuit",
        description="Hide non-focused content almost completely while keeping sheet frame and title.",
        non_focus_opacity=0.04,
        furniture_opacity=0.12,
        enclosure_opacity=0.25,
    ),
    FocusMode.FAULT_PATH: FocusModeSpec(
        mode=FocusMode.FAULT_PATH,
        label="Fault Path",
        description="Dim non-focused items and highlight suspect devices and fault callout in fault color.",
        non_focus_opacity=0.16,
        furniture_opacity=0.35,
        enclosure_opacity=0.55,
    ),
}


def normalize_focus_mode(value: FocusMode | str | None) -> FocusMode:
    """Normalize a focus mode enum or string into ``FocusMode``."""

    if isinstance(value, FocusMode):
        return value
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not raw:
        return DEFAULT_FOCUS_MODE
    aliases = {
        "normal": FocusMode.NORMAL,
        "dim": FocusMode.DIM_OTHERS,
        "dim_others": FocusMode.DIM_OTHERS,
        "isolate": FocusMode.ISOLATE_CIRCUIT,
        "isolate_circuit": FocusMode.ISOLATE_CIRCUIT,
        "fault": FocusMode.FAULT_PATH,
        "fault_path": FocusMode.FAULT_PATH,
    }
    if raw in aliases:
        return aliases[raw]
    raise ValueError(
        f"Unknown focus mode {value!r}. Expected one of: "
        + ", ".join(member.value for member in FOCUS_MODE_ORDER)
    )


def parent_device_tag(ref: str) -> str:
    """Extract parent device tag from a child contact ref (for example ``K1-13`` -> ``K1``)."""

    text = str(ref or "").strip()
    if not text:
        return ""
    match = _CHILD_TAG.match(text)
    if match:
        return match.group(1)
    return text


def expand_device_tags(tags: list[str] | tuple[str, ...]) -> list[str]:
    """Return unique tags preserving order, adding parent tags for child contacts."""

    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = str(raw or "").strip()
        if not tag:
            continue
        for candidate in (tag, parent_device_tag(tag)):
            key = candidate.casefold()
            if candidate and key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def _clean_text(value: Any) -> str:
    text = str(value or "").strip()
    return text if text else UNKNOWN_TEXT


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _join_unique_sentences(parts: list[str]) -> str:
    """Join diagnosis parts while deduplicating repeated guidance sentences.

    Specific sentences unique to one part appear in their original order first;
    boilerplate action sentences repeated across multiple causes (for example,
    "Confirm the field device and the conductor.") appear once at the end.
    """

    part_sentences: list[list[str]] = []
    part_presence: dict[str, int] = {}
    for raw in parts:
        cleaned = " ".join(str(raw or "").split()).strip()
        if not cleaned:
            continue
        sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
        if not sents:
            continue
        part_sentences.append(sents)
        seen_in_part: set[str] = set()
        for sent in sents:
            key = sent.casefold()
            if key not in seen_in_part:
                seen_in_part.add(key)
                part_presence[key] = part_presence.get(key, 0) + 1

    specific: list[str] = []
    shared: list[str] = []
    seen_specific: set[str] = set()
    seen_shared: set[str] = set()
    for sents in part_sentences:
        for sent in sents:
            key = sent.casefold()
            if part_presence.get(key, 0) > 1:
                if key not in seen_shared:
                    seen_shared.add(key)
                    shared.append(sent)
            else:
                if key not in seen_specific:
                    seen_specific.add(key)
                    specific.append(sent)
    return " ".join([*specific, *shared])


def _format_segment_chain(segments: list[dict[str, Any]]) -> str:
    names: list[str] = []
    for seg in segments:
        ref = str(seg.get("ref") or "").strip()
        if not ref:
            continue
        if not names or names[-1].casefold() != ref.casefold():
            names.append(ref)
    # Collapse consecutive repeated 2-step bounces (e.g. 3-phase parallel wires:
    # U1 -> K1 -> U1 -> K1 -> U1 -> K1 -> U1 -> M1 -> ... => U1 -> K1 -> U1 -> M1).
    collapsed: list[str] = []
    idx = 0
    n = len(names)
    while idx < n:
        if (
            len(collapsed) >= 2
            and idx + 1 < n
            and collapsed[-2].casefold() == names[idx].casefold()
            and collapsed[-1].casefold() == names[idx + 1].casefold()
        ):
            idx += 2
            continue
        collapsed.append(names[idx])
        idx += 1
    return " -> ".join(collapsed)


def _voltage_label(trace_payload: dict[str, Any], circuit: dict[str, Any] | None) -> str:
    voltage = trace_payload.get("voltage")
    if isinstance(voltage, dict):
        text = str(voltage.get("text") or "").strip()
        if text:
            return text
        val = str(voltage.get("value") or "").strip()
        if val:
            return val
    if isinstance(circuit, dict):
        for section in (circuit.get("control") or {}, circuit.get("power") or {}):
            v = section.get("voltage")
            if isinstance(v, dict):
                text = str(v.get("text") or v.get("value") or "").strip()
                if text:
                    return text
    return UNKNOWN_TEXT


def _build_normal_logic(
    trace_payload: dict[str, Any],
    circuit: dict[str, Any] | None,
) -> str:
    parts: list[str] = []
    if isinstance(circuit, dict):
        control_segs = list((circuit.get("control") or {}).get("segments") or [])
        ctrl_chain = _format_segment_chain(control_segs)
        if ctrl_chain:
            parts.append(f"Control path: {ctrl_chain}.")
        power_phases = list((circuit.get("power") or {}).get("phases") or [])
        if power_phases:
            first_phase = power_phases[0]
            pwr_chain = _format_segment_chain(list(first_phase.get("segments") or []))
            if pwr_chain:
                parts.append(f"Power path: {pwr_chain}.")
    if not parts:
        ep_displays = [
            str(ep.get("display") or "").strip()
            for ep in (trace_payload.get("endpoints") or [])
            if str(ep.get("display") or "").strip()
        ]
        if ep_displays:
            shown = ep_displays[:6]
            extra = f" (+{len(ep_displays) - 6} more)" if len(ep_displays) > 6 else ""
            parts.append(f"Connected endpoints: {', '.join(shown)}{extra}.")
    volt = _voltage_label(trace_payload, circuit)
    parts.append(f"Supply voltage: {volt}.")
    return " ".join(parts) if parts else UNKNOWN_TEXT


def _format_expected(expected: dict[str, Any] | None) -> str:
    if not isinstance(expected, dict):
        return UNKNOWN_TEXT
    if expected.get("needs_info"):
        return UNKNOWN_TEXT
    text = str(expected.get("text") or "").strip()
    if text:
        return text
    val = str(expected.get("value") or "").strip()
    return val if val else UNKNOWN_TEXT


def _unique_nonempty(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def build_circuit_diagnosis(
    project: Project,
    catalog: Catalog,
    trace_payload: dict[str, Any],
    *,
    symptom: str = "",
    readings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build Circuit Logic & What Went Wrong details from troubleshoot core modules."""

    selected = _clean_text(trace_payload.get("selected"))
    primary_ref = str(
        trace_payload.get("checklist_ref") or trace_payload.get("focus_device") or ""
    ).strip()

    chosen_symptom = ""
    raw_symptom = str(symptom or trace_payload.get("checklist_symptom") or "").strip()
    if raw_symptom:
        try:
            chosen_symptom = normalize_symptom(raw_symptom)
        except QueryError:
            chosen_symptom = ""

    circuit: dict[str, Any] | None = None
    if primary_ref:
        try:
            circuit = circuit_for(project, catalog, primary_ref)
        except QueryError:
            circuit = None

    guide_payload: dict[str, Any] | None = None
    if primary_ref and chosen_symptom:
        try:
            guide_payload = guide(project, catalog, primary_ref, chosen_symptom, readings)
        except QueryError:
            guide_payload = None
    if guide_payload is None and isinstance(trace_payload.get("checklist"), dict):
        guide_payload = trace_payload["checklist"]
        if not chosen_symptom:
            chosen_symptom = str(guide_payload.get("symptom") or "").strip()

    symptom_title = (
        SYMPTOMS[chosen_symptom]["title"]
        if chosen_symptom in SYMPTOMS
        else _clean_text((guide_payload or {}).get("symptom_title"))
    )

    normal_logic = _build_normal_logic(trace_payload, circuit)

    suspect_devices_raw: list[str] = []
    suspect_wires_raw: list[str] = []
    likely_parts: list[str] = []
    test_points: list[dict[str, Any]] = []

    if isinstance(guide_payload, dict):
        fault_text = str(guide_payload.get("fault_text") or "").strip()
        if fault_text:
            likely_parts.append(fault_text)
        fault_between = guide_payload.get("fault_between") or {}
        if isinstance(fault_between, dict):
            first_wrong = fault_between.get("first_wrong")
            if isinstance(first_wrong, dict):
                suspect_devices_raw.append(str(first_wrong.get("device") or ""))
                suspect_wires_raw.append(str(first_wrong.get("wire") or ""))
        causes = list(guide_payload.get("causes") or [])
        for cause in causes[:3]:
            if not isinstance(cause, dict):
                continue
            ref = str(cause.get("ref") or "").strip()
            wire = str(cause.get("wire") or "").strip()
            if ref:
                suspect_devices_raw.append(ref)
            if wire:
                suspect_wires_raw.append(wire)
            cause_text = str(cause.get("text") or "").strip()
            if cause_text and len(likely_parts) < 3:
                likely_parts.append(cause_text)
        next_check = guide_payload.get("next_check")
        if isinstance(next_check, dict):
            nc_dev = str(next_check.get("device") or "").strip()
            nc_wire = str(next_check.get("wire") or "").strip()
            if nc_dev and not suspect_devices_raw:
                suspect_devices_raw.append(nc_dev)
            if nc_wire and not suspect_wires_raw:
                suspect_wires_raw.append(nc_wire)

        for check in list(guide_payload.get("checks") or []):
            if not isinstance(check, dict):
                continue
            test_points.append(
                {
                    "order": check.get("order") or 0,
                    "energized": _clean_text(check.get("energized")),
                    "device": _clean_text(check.get("device")),
                    "terminal": _clean_text(check.get("terminal")),
                    "wire": _clean_text(check.get("wire")),
                    "page_zone": _clean_text(check.get("page_zone")),
                    "meter_leads": _clean_text(check.get("meter_leads")),
                    "expected": _format_expected(check.get("expected")),
                }
            )

    suspect_devices = _unique_nonempty(suspect_devices_raw)
    suspect_wires = _unique_nonempty(suspect_wires_raw)
    likely_fault = _join_unique_sentences(likely_parts) or UNKNOWN_TEXT

    if symptom_title != UNKNOWN_TEXT and suspect_devices:
        fault_callout = f"FAULT PATH: {symptom_title} — Check {' / '.join(suspect_devices[:3])}"
    elif symptom_title != UNKNOWN_TEXT:
        fault_callout = f"FAULT PATH: {symptom_title}"
    elif suspect_devices:
        fault_callout = f"CHECK: {' / '.join(suspect_devices[:3])}"
    else:
        fault_callout = f"FOCUS: {selected}"

    circuit_name = selected
    if primary_ref and primary_ref.casefold() not in selected.casefold():
        circuit_name = f"{selected} ({primary_ref})"

    return {
        "circuit_name": circuit_name,
        "normal_logic": normal_logic,
        "symptom": chosen_symptom or UNKNOWN_TEXT,
        "symptom_title": symptom_title,
        "likely_fault": likely_fault,
        "suspect_devices": suspect_devices,
        "suspect_wires": suspect_wires,
        "fault_callout": fault_callout,
        "test_points": test_points,
        "safety_loto": safety_block()["loto"],
        "voltage": _voltage_label(trace_payload, circuit),
    }


def _is_coil_or_load(catalog: Catalog, library_id: str) -> bool:
    try:
        dev = catalog.get(library_id)
    except KeyError:
        return False
    cat = (dev.category or "").lower()
    lid = (library_id or "").lower()
    return (
        lid.endswith(".coil")
        or cat.startswith(("load.", "drive."))
        or (cat.startswith(("switching.contactor", "switching.relay")) and "aux" not in lid)
    )


def _resolve_complete_control_path(
    project: Project,
    catalog: Catalog,
    primary_ref: str,
    seed_refs: list[str] | None = None,
    seed_wire_ids: list[str] | None = None,
    sheet_id: str = "",
) -> tuple[list[str], list[str], list[str], str]:
    """Return ``(refs, wire_ids, unique_wire_numbers, load_ref)`` along the full control path."""

    refs: list[str] = []
    seg_wire_nums: set[str] = set()
    control_sheet_ids: set[str] = set()
    if sheet_id:
        control_sheet_ids.add(sheet_id)

    if primary_ref:
        try:
            circuit = circuit_for(project, catalog, primary_ref)
        except QueryError:
            circuit = None
        if isinstance(circuit, dict):
            control_segs = list((circuit.get("control") or {}).get("segments") or [])
            for seg in control_segs:
                ref = str(seg.get("ref") or "").strip()
                if ref:
                    refs.append(ref)
                wn = str(seg.get("wire") or "").strip()
                if wn:
                    seg_wire_nums.add(wn)
                sid = str(seg.get("sheet") or "").strip()
                if sid:
                    control_sheet_ids.add(sid)

    if not control_sheet_ids and primary_ref:
        for sh in project.sheets:
            if sh.kind in ("schematic", "io") and any(
                c.id.casefold() == primary_ref.casefold() for c in sh.components
            ):
                control_sheet_ids.add(sh.id)

    wire_ids: list[str] = list(seed_wire_ids or [])
    path_wire_ids: set[str] = set(wire_ids)
    safe_wire_nums: list[str] = []
    primary_cf = primary_ref.casefold()
    load_ref = primary_ref if primary_ref else ""

    for sh in project.sheets:
        if sh.id not in control_sheet_ids or sh.kind not in ("schematic", "io"):
            continue
        comp_by_cf = {c.id.casefold(): c for c in sh.components}
        by_num: dict[str, list[str]] = {}
        adj: dict[str, list[tuple[Any, str]]] = {}
        for w in sh.wires:
            wn = str(w.number or "").strip()
            if wn:
                by_num.setdefault(wn, []).append(w.id)
            fref = str(w.frm or "").split(".")[0].strip()
            tref = str(w.to or "").split(".")[0].strip()
            if fref and tref:
                adj.setdefault(fref.casefold(), []).append((w, tref))
                adj.setdefault(tref.casefold(), []).append((w, fref))
            in_seg = bool(wn and wn in seg_wire_nums)
            is_direct_primary = bool(primary_cf) and (
                fref.casefold() == primary_cf or tref.casefold() == primary_cf
            )
            if in_seg or is_direct_primary:
                wire_ids.append(w.id)
                path_wire_ids.add(w.id)
                if fref:
                    refs.append(fref)
                if tref:
                    refs.append(tref)

        # If the traced target is a switch/contact/wire (not itself a coil/load),
        # walk forward along series control elements (stopping at terminals and lamps)
        # to locate the controlled coil/load and its return wire to the return terminal.
        def _is_terminal(ref_cf: str) -> bool:
            c = comp_by_cf.get(ref_cf)
            if c is None:
                return False
            try:
                dev = catalog.get(c.library_id)
            except KeyError:
                return False
            return (dev.category or "").lower().startswith("connection.terminal")

        def _is_lamp(ref_cf: str) -> bool:
            c = comp_by_cf.get(ref_cf)
            if c is None:
                return False
            return "pilot_light" in (c.library_id or "").lower()

        frontier_seeds = _unique_nonempty([*(seed_refs or []), *refs, primary_ref])
        if not (
            primary_cf in comp_by_cf
            and _is_coil_or_load(catalog, comp_by_cf[primary_cf].library_id)
        ):
            visited: set[str] = set()
            queue: list[str] = [r for r in frontier_seeds if r.casefold() in comp_by_cf and not _is_terminal(r.casefold())]
            found_load = ""
            while queue:
                cur = queue.pop(0)
                cur_cf = cur.casefold()
                if cur_cf in visited:
                    continue
                visited.add(cur_cf)
                cur_comp = comp_by_cf.get(cur_cf)
                if cur_comp is None:
                    continue
                if _is_coil_or_load(catalog, cur_comp.library_id):
                    if not found_load:
                        found_load = cur_comp.id
                    refs.append(cur_comp.id)
                    # Include the direct return wire off this coil/load to its return terminal.
                    for w, nbr in adj.get(cur_cf, []):
                        nbr_cf = nbr.casefold()
                        if _is_terminal(nbr_cf):
                            wire_ids.append(w.id)
                            path_wire_ids.add(w.id)
                            refs.append(nbr)
                    continue
                for w, nbr in adj.get(cur_cf, []):
                    nbr_cf = nbr.casefold()
                    if _is_terminal(nbr_cf) or _is_lamp(nbr_cf):
                        continue
                    nbr_comp = comp_by_cf.get(nbr_cf)
                    if nbr_comp is None:
                        continue
                    # Include series control wires going forward to another control device/coil
                    wire_ids.append(w.id)
                    path_wire_ids.add(w.id)
                    refs.append(nbr_comp.id)
                    if nbr_cf not in visited:
                        queue.append(nbr_comp.id)
            if found_load:
                load_ref = found_load

        for wn, wids in by_num.items():
            if wids and all(wid in path_wire_ids for wid in wids):
                safe_wire_nums.append(wn)

    return _unique_nonempty(refs), _unique_nonempty(wire_ids), _unique_nonempty(safe_wire_nums), load_ref


def build_focus_plan(
    project: Project,
    catalog: Catalog,
    *,
    kind: str,
    target: str,
    sheet_id: str = "",
    symptom: str = "",
    readings: list[dict[str, Any]] | None = None,
    mode: FocusMode | str = FocusMode.DIM_OTHERS,
) -> dict[str, Any]:
    """Trace a target using real project connectivity and build a complete focus plan."""

    focus_mode = normalize_focus_mode(mode)
    if symptom:
        symptom_id = normalize_symptom(symptom)
    else:
        symptom_id = ""
    payload = trace_target(
        project,
        catalog,
        kind,
        target,
        sheet_id=sheet_id,
        symptom=symptom_id,
    )
    if not payload.get("devices") and not payload.get("wire_ids") and not payload.get("wire_numbers"):
        raise QueryError(f"Could not find {kind} {target!r} in project.")

    diagnosis = build_circuit_diagnosis(
        project,
        catalog,
        payload,
        symptom=symptom_id,
        readings=readings,
    )
    primary_ref = str(
        payload.get("checklist_ref") or payload.get("focus_device") or ""
    ).strip()
    raw_schematic_devices = list(payload.get("devices") or [])
    raw_wire_ids = list(payload.get("wire_ids") or [])
    raw_wires = list(payload.get("wire_numbers") or [])
    circuit_load_ref = primary_ref

    if primary_ref and (focus_mode is FocusMode.FAULT_PATH or symptom_id):
        ctrl_refs, ctrl_wire_ids, ctrl_safe_nums, found_load = _resolve_complete_control_path(
            project,
            catalog,
            primary_ref,
            seed_refs=raw_schematic_devices,
            seed_wire_ids=raw_wire_ids,
            sheet_id=str(sheet_id or payload.get("focus_sheet") or ""),
        )
        raw_schematic_devices.extend(ctrl_refs)
        raw_wire_ids.extend(ctrl_wire_ids)
        raw_wires.extend(ctrl_safe_nums)
        if found_load:
            circuit_load_ref = found_load

    schematic_devices = _unique_nonempty(raw_schematic_devices)
    devices = expand_device_tags(schematic_devices)
    suspect_devices = expand_device_tags(list(diagnosis.get("suspect_devices") or []))
    wires = _unique_nonempty(raw_wires)
    wire_ids = _unique_nonempty(raw_wire_ids)
    suspect_wires = _unique_nonempty(list(diagnosis.get("suspect_wires") or []))
    endpoints = list(payload.get("endpoints") or [])
    terminals = _unique_nonempty(
        [str(ep.get("display") or "") for ep in endpoints if isinstance(ep, dict)]
    )
    focus_sheet = str(sheet_id or payload.get("focus_sheet") or "").strip()
    if focus_sheet:
        # Validate target sheet exists.
        project.sheet(focus_sheet)

    selected = str(payload.get("selected") or target)
    if (
        circuit_load_ref
        and circuit_load_ref.casefold() not in selected.casefold()
        and (focus_mode is FocusMode.FAULT_PATH or symptom_id)
    ):
        banner_title = f"Control Circuit {circuit_load_ref} (via {selected})"
    else:
        banner_title = selected

    highlight = {
        "devices": devices,
        "schematic_devices": schematic_devices,
        "wires": wires,
        "wire_ids": wire_ids,
        "focus": str(payload.get("focus_device") or ""),
        "focus_wire": str(payload.get("focus_wire") or ""),
        "sheet": "",
        "focus_mode": focus_mode.value,
        "suspect_devices": suspect_devices,
        "suspect_wires": suspect_wires,
        "fault_callout": str(diagnosis.get("fault_callout") or ""),
        "endpoints": endpoints,
    }

    return {
        "mode": focus_mode.value,
        "mode_label": FOCUS_MODE_SPECS[focus_mode].label,
        "kind": str(payload.get("kind") or kind),
        "target": str(target),
        "selected": selected,
        "banner_title": banner_title,
        "sheet_id": focus_sheet,
        "sheets": list(payload.get("sheets") or []),
        "devices": devices,
        "schematic_devices": schematic_devices,
        "focus_device": str(payload.get("focus_device") or ""),
        "wires": wires,
        "wire_ids": wire_ids,
        "focus_wire": str(payload.get("focus_wire") or ""),
        "endpoints": endpoints,
        "terminals": terminals,
        "suspect_devices": suspect_devices,
        "suspect_wires": suspect_wires,
        "fault_callout": str(diagnosis.get("fault_callout") or ""),
        "diagnosis": diagnosis,
        "trace": payload,
        "highlight": highlight,
    }
