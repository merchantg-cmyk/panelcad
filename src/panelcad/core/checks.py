"""Live design checks. One engine for the GUI, CLI, JSONL agent, and audit CSV.

``Session.validate()`` stays the structural error strings a script already
knows. This module adds severity, locations, suppressions, and the shop
checks (tags, dangling wires, schematic vs panel, ratings) on top of that
same walk. Do not invent a second validator.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal

from panelcad.core.circuit import is_coil_control_pin, is_motor_library, sto_pins_for_device
from panelcad.core.electrical import (
    LAYOUT_KINDS,
    SCHEMATIC_KINDS,
    _SKIP_CATEGORIES,
    _TERM_RE,
    _parse_terminal_id,
    audit_schematic_panel,
    family_key,
    is_coil_only_device,
    is_power_pole_device,
    symbol_role,
    terminal_identity,
    terminal_lands,
    wire_number_conflicts,
)
from panelcad.core.ladder import endpoint_is_rail, is_rail_ref, rail_names
from panelcad.core.layout import footprint_size, is_layout_sheet, rects_overlap
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.library.catalog import Catalog
from panelcad.library.panel import effective_footprint, is_incabinet
from panelcad.library.ports import effective_ports
from panelcad.core.pin_geometry import named_pin_ids, parse_pin_ref, pin_world

Severity = Literal["error", "warning", "info"]

SUPPRESSED_KEY = "suppressed_checks"
LIVE_DEBOUNCE_MS = 450

# Existing Session.validate() messages. New shop checks are not in this set so
# a clean drawing still returns [] from validate().
STRUCTURAL_CHECKS = frozenset(
    {
        "format",
        "duplicate_sheet",
        "duplicate_rail",
        "rail_length",
        "duplicate_tag",
        "duplicate_tray",
        "duplicate_panel",
        "duplicate_cable",
        "duplicate_wire",
        "unknown_library",
        "unknown_panel",
        "dangling_pin_override",
        "footprint_overlap",
        "wire_same_pin",
        "dangling_wire",
        "wire_number_conflict",
    }
)

CHECK_IDS: tuple[str, ...] = (
    "format",
    "duplicate_sheet",
    "duplicate_rail",
    "rail_length",
    "duplicate_tag",
    "duplicate_tray",
    "duplicate_panel",
    "duplicate_cable",
    "duplicate_wire",
    "duplicate_device_tag",
    "reference_target_missing",
    "unknown_library",
    "unknown_panel",
    "dangling_pin_override",
    "footprint_overlap",
    "wire_same_pin",
    "dangling_wire",
    "unconnected_device",
    "wire_number_conflict",
    "cross_sheet_wire_number",
    "safety_test_pulse",
    "missing_panel",
    "missing_door",
    "missing_schematic",
    "terminal_missing",
    "terminal_not_on_strip",
    "empty_terminal_sheet",
    "missing_part_number",
    "unverified_part",
    "catalog_missing_dimensions",
    "catalog_poles",
    "catalog_current",
    "catalog_coil_voltage",
    "catalog_pilot_voltage",
    "catalog_secondary_voltage",
    "protection_over_downstream",
    "vfd_estop_not_safety_rated",
    "overload_outside_fla",
    "coil_voltage_mismatch",
    "outside_enclosure",
    "device_on_wire_duct",
    "device_off_din_rail",
    "panel_needs_enclosure",
    "panel_enclosure_tight",
    "heat_rise_over_limit",
    "heat_not_checked",
    "above_max_ambient",
    "nema4_filter_fan",
    "missing_footprint",
    "contact_without_coil",
    "unwired_coil",
    "contact_count_exceeded",
    "duplicate_contact_number",
    "broken_offpage",
    "offpage_missing_from",
    "control_power_margin",
    "control_power_inrush",
    "control_power_protection",
    "control_power_method",
    "transformer_primary_on_control_rail",
    "transformer_x1_direct_to_l1",
    "transformer_x1_unprotected",
    "transformer_x1_on_return_rail",
    "transformer_x2_on_hot_rail",
    "sccr_below_available",
    "shield_ungrounded",
    "instrument_shield_both_ends",
    "wire_undersized",
    "protection_above_430_52",
    "overload_range_misses_fla",
    "overload_needs_nameplate",
    "breaker_frame_below_rating",
    "contactor_undersized",
    "duplicate_address",
    "placeholder_footprint",
    "layout_not_ready",
    "symbol_on_title_block",
    "soft_starter_overload",
    "cutout_unknown",
    "cutout_unresolved",
    "cutout_edge",
    "cutout_flange",
    "cutout_overlap",
    "cutout_clearance",
    "reconstruct_unconfirmed",
    "reconstruct_unscaled",
    "reconstruct_inferred_wire",
    "reconstruct_generic_layout",
    "reconstruct_print_mismatch",
    "reconstruct_print_unextracted",
    "reconstruct_print_missing_on_photos",
    "reconstruct_print_missing_on_print",
    "reconstruct_print_catalog_mismatch",
    "reconstruct_print_wire_missing",
    "reconstruct_unreadable",
    "reconstruct_needs_info",
    "reconstruct_scale_perspective",
    "nameplate_missing_field",
    "nameplate_sccr_below_available",
    "nameplate_fla_above_ocpd",
    "nameplate_flc_approximate",
    "nameplate_unconfirmed",
    "page_over_dense",
    "note_overlap",
    "note_outside_frame",
    "wire_end_off_pin",
    "label_covered_by_wire",
    "convert.needs_review",
    "convert.sheet_flag",
    "rail_to_rail_short",
    "open_ended_device",
    "incomplete_rung",
    "seal_in_wiring",
    "different_net_touch",
)

_VULGAR_FRACTIONS: dict[str, float] = {
    "\u00bc": 1.0 / 4.0,
    "\u00bd": 1.0 / 2.0,
    "\u00be": 3.0 / 4.0,
    "\u2150": 1.0 / 7.0,
    "\u2151": 1.0 / 9.0,
    "\u2152": 1.0 / 10.0,
    "\u2153": 1.0 / 3.0,
    "\u2154": 2.0 / 3.0,
    "\u2155": 1.0 / 5.0,
    "\u2156": 2.0 / 5.0,
    "\u2157": 3.0 / 5.0,
    "\u2158": 4.0 / 5.0,
    "\u2159": 1.0 / 6.0,
    "\u215a": 5.0 / 6.0,
    "\u215b": 1.0 / 8.0,
    "\u215c": 3.0 / 8.0,
    "\u215d": 5.0 / 8.0,
    "\u215e": 7.0 / 8.0,
}
_VULGAR_CHARS = "".join(_VULGAR_FRACTIONS)
_AMP_HWS = r"[ \t\u00a0]"
_AMP_DASH = r"[-\u2010\u2011\u2013]"
_AMP_SLASH_PART = r"[0-9]+(?:\.[0-9]+)?"
_AMP_LEFT_BOUNDARY = (
    rf"(?<![A-Za-z0-9._{_VULGAR_CHARS}])"
    r"(?<![0-9],)"
    rf"(?<![0-9{_VULGAR_CHARS}]/)"
)
_AMP_UNIT = r"(?:kA|mA|A)\b"
_AMP_THOUSANDS_RE = re.compile(r"^[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]+)?$")
_AMP_PLAIN_DEC_RE = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$")


def _amp_qty_pattern(prefix: str) -> str:
    """Whole current-quantity token grammar: mixed, simple, vulgar, decimal/int."""

    return (
        rf"(?P<{prefix}m_whole>[0-9]+)(?:{_AMP_HWS}*{_AMP_DASH}{_AMP_HWS}*|{_AMP_HWS}+)"
        rf"(?P<{prefix}m_num>{_AMP_SLASH_PART}){_AMP_HWS}*/{_AMP_HWS}*(?P<{prefix}m_den>{_AMP_SLASH_PART})"
        rf"|(?P<{prefix}mv_whole>[0-9]+)(?:{_AMP_HWS}*{_AMP_DASH}{_AMP_HWS}*|{_AMP_HWS}*)"
        rf"(?P<{prefix}mv_frac>[{_VULGAR_CHARS}])"
        rf"|(?P<{prefix}f_num>{_AMP_SLASH_PART}){_AMP_HWS}*/{_AMP_HWS}*(?P<{prefix}f_den>{_AMP_SLASH_PART})"
        rf"|(?P<{prefix}v_frac>[{_VULGAR_CHARS}])"
        rf"|(?P<{prefix}dec>[0-9]+(?:,[0-9]+)*(?:\.[0-9]+)*|\.[0-9]+(?:\.[0-9]+)*)"
    )


_AMP_RE = re.compile(
    rf"{_AMP_LEFT_BOUNDARY}(?:{_amp_qty_pattern('')})\s*(?P<unit>{_AMP_UNIT})",
    re.I,
)
_AMP_BARE_RE = re.compile(rf"^(?:{_amp_qty_pattern('')})$")
_NUM_RE = re.compile(r"([0-9]+(?:[.][0-9]+)?)")
_VOLT_RE = re.compile(r"([0-9]+(?:[.][0-9]+)?)\s*V\s*(DC|AC)?", re.I)
_AWG_RE = re.compile(r"(?:#|AWG\s*)?(\d{1,2})\s*(?:AWG|GA|GAUGE)?\s*$", re.I)
_MM2_RE = re.compile(r"([0-9]+(?:[.][0-9]+)?)\s*(?:MM2|MM²|MM\^2)\s*$", re.I)
_RANGE_RE = re.compile(
    rf"{_AMP_LEFT_BOUNDARY}"
    rf"(?:{_amp_qty_pattern('lo_')})"
    rf"(?:\s*(?P<lo_unit>{_AMP_UNIT}))?"
    rf"{_AMP_HWS}*{_AMP_DASH}{_AMP_HWS}*"
    rf"(?:{_amp_qty_pattern('hi_')})"
    rf"\s*(?P<hi_unit>{_AMP_UNIT})",
    re.I,
)
_RANGE_BARE_RE = re.compile(
    rf"^(?:{_amp_qty_pattern('lo_')})"
    rf"{_AMP_HWS}*{_AMP_DASH}{_AMP_HWS}*"
    rf"(?:{_amp_qty_pattern('hi_')})$"
)

# Conservative chassis / control-panel ampacity. Used only when a gauge is set.
_AWG_AMPACITY = {18: 14.0, 16: 18.0, 14: 25.0, 12: 30.0, 10: 40.0, 8: 55.0, 6: 75.0, 4: 95.0}
_MM2_AMPACITY = {
    0.5: 6.0,
    0.75: 9.0,
    1.0: 12.0,
    1.5: 16.0,
    2.5: 24.0,
    4.0: 32.0,
    6.0: 41.0,
    10.0: 57.0,
    16.0: 76.0,
    25.0: 101.0,
}

# NEC 240.4(D) small-conductor copper overcurrent protection limits.
_NEC_240_4_D_LIMITS: dict[str, float] = {"18": 7.0, "16": 10.0, "14": 15.0, "12": 20.0, "10": 30.0}
# NEC 240.6(A) standard OCPD ratings up to 800 A for NEC 240.4(B) next-size-up.
_NEC_240_6_A_UP_TO_800: tuple[float, ...] = (
    15.0, 20.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0,
    110.0, 125.0, 150.0, 175.0, 200.0, 225.0, 250.0, 300.0, 350.0, 400.0, 450.0,
    500.0, 600.0, 700.0, 800.0,
)
_NEC_COPPER_SUFFIX_TOKENS = frozenset(
    {
        "CU", "COPPER", "THHN", "THWN", "THWN-2", "THW", "THW-2", "TW", "MTW",
        "XHHW", "XHHW-2", "RHW", "RHW-2", "RHH", "USE", "USE-2", "UF", "NM",
        "NM-B", "TFFN", "SIS", "AWM", "STR", "STRANDED", "SOLID",
    }
)
_KCMIL_RE = re.compile(r"^(?:#\s*)?(\d{3,4})\s*(?:kcmil|mcm)(?:\s+(.*))?$", re.I)
_AUGHT_RE = re.compile(r"^(?:#\s*|AWG\s*)?([1-4]/0|0{1,4})\s*(?:AWG|GA|GAUGE)?(?:\s+(.*))?$", re.I)
_NEC_AWG_RE = re.compile(r"^(?:#\s*|AWG\s*)?(\d{1,2})\s*(?:AWG|GA|GAUGE)?(?:\s+(.*))?$", re.I)
# Equipment termination temperature keys (NEC 110.14(C)(1)). Wire insulation text
# is never used to select 75 C; project-level keys apply to equipment terminations.
_OCPD_TEMP_KEYS = ("termination_c", "temp_rating", "terminal_temp_c", "temp_c")
_PROJECT_TEMP_KEYS = ("termination_c", "terminal_temp_c")
_PROP_TEMP_FULL_RE = re.compile(r"^(60|75)\s*(?:°\s*|deg\s*)?C?$", re.I)
_EXPLICIT_TEMP_C_RE = re.compile(r"\b(60|75)\s*(?:°\s*|deg\s*)?C\b", re.I)
_POWER_POLE_PAIRS = (
    ("1", "2"),
    ("3", "4"),
    ("5", "6"),
    ("L1", "T1"),
    ("L2", "T2"),
    ("L3", "T3"),
    ("L4", "T4"),
    ("F_L1", "F_T1"),
    ("F_L2", "F_T2"),
    ("F_L3", "F_T3"),
    ("R_L1", "R_T1"),
    ("R_L2", "R_T2"),
    ("R_L3", "R_T3"),
)
# Current nema.protection.overload uses 1/3/5 -> 2/4/6 (covered by _POWER_POLE_PAIRS).
# Retained for backward compatibility with legacy symbols/data using T1/T2/T3 -> 2/4/6.
_NEMA_OL_POLE_PAIRS = (("T1", "2"), ("T2", "4"), ("T3", "6"))
_CONTROL_CONTACT_PAIRS = (
    ("11", "12"), ("21", "22"), ("13", "14"), ("23", "24"),
    ("1", "2"), ("3", "4"), ("95", "96"), ("97", "98"),
)
_DRIVE_LINE_PINS = frozenset(
    {"L1", "L2", "L3", "R", "S", "T", "R/L1", "S/L2", "T/L3", "L1/R", "L2/S", "L3/T", "L", "N", "AC1", "AC2"}
)
_DRIVE_MOTOR_PINS = frozenset({"U", "V", "W", "T1", "T2", "T3", "U/T1", "V/T2", "W/T3"})
_DRIVE_NON_RUN_PINS = frozenset(
    {
        "RA", "RB", "RC", "NO", "NC", "HLFB", "PE", "GND", "E", "SC", "SP",
        "STO1", "STO2", "STO_1", "STO_2", "STOA", "STOB", "STO_A", "STO_B",
        "STO_COM", "STOCOM", "STO_24V", "S1_STO", "S2_STO",
    }
)
_SAFETY_IN_PINS = frozenset({"S11", "S12", "S21", "S22", "Y1", "Y2", "A1", "A2", "CH1", "CH2"})
_SAFETY_OUT_PINS = frozenset({"13", "14", "23", "24", "33", "34", "43", "44"})


@dataclass
class Finding:
    """One design problem. ``key()`` is stable so a shop can ignore it in YAML."""

    check: str
    severity: Severity
    message: str
    sheet: str = ""
    ref: str = ""
    target: str = ""
    x: float | None = None
    y: float | None = None
    suppressed: bool = False
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def code(self) -> str:
        return self.check

    @property
    def sheet_id(self) -> str:
        return self.sheet

    @property
    def component_id(self) -> str:
        return self.ref

    @property
    def reason_code(self) -> str:
        return self.extra.get("reason_code", self.target)

    def key(self) -> str:
        return f"{self.check}:{self.sheet}:{self.ref}:{self.target}"

    def to_row(self) -> dict[str, str]:
        return {
            "id": self.key(),
            "check": self.check,
            "severity": self.severity,
            "message": self.message,
            "sheet": self.sheet,
            "ref": self.ref,
            "target": self.target,
            "x": "" if self.x is None else f"{self.x:g}",
            "y": "" if self.y is None else f"{self.y:g}",
            "suppressed": "yes" if self.suppressed else "",
            "library_id": self.extra.get("library_id", ""),
            "sheets": self.extra.get("sheets", ""),
            "photo_id": self.extra.get("photo_id", ""),
            "item_id": self.extra.get("item_id", ""),
            "action": self.extra.get("action", ""),
            "fix": self.extra.get("fix", ""),
            "crop": self.extra.get("crop", ""),
        }


def suppressed_ids(project: Project) -> list[str]:
    raw = project.properties.get(SUPPRESSED_KEY) or []
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def set_suppressed_ids(project: Project, ids: Iterable[str]) -> None:
    project.properties[SUPPRESSED_KEY] = [str(item).strip() for item in ids if str(item).strip()]


def assert_pin_ref(
    project: Project,
    catalog: Catalog,
    sheet: Sheet,
    pin_ref: str,
    *,
    hot_ret: tuple[str, str] | None = None,
    comp_map: dict[str, Component] | None = None,
    pin_map_cache: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Same rules as ``Session._assert_pin`` — rail name, pin, or comms port."""

    hot, ret = hot_ret if hot_ret is not None else rail_names(sheet, project)
    # A bare rail word is a legal end. A device pin such as L1.X2 is not.
    if is_rail_ref(pin_ref, hot, ret):
        return
    comp_id, pin_id = parse_pin_ref(pin_ref)
    if comp_map is not None:
        comp = comp_map.get(comp_id)
        if comp is None:
            raise KeyError(f"no component '{comp_id}' on sheet '{sheet.id}'")
    else:
        comp = sheet.component(comp_id)
    device = catalog.get(comp.library_id)
    if pin_map_cache is not None:
        pmap = pin_map_cache.get(device.library_id)
        if pmap is None:
            pmap = {p.id: p for p in device.pins}
            pin_map_cache[device.library_id] = pmap
        if pin_id in pmap:
            return
    else:
        try:
            device.pin(pin_id)
            return
        except KeyError:
            pass
    if any(p.id == pin_id for p in effective_ports(device, comp)):
        return
    # A print-import needs-info anchor keeps the pins the wire named.
    # A reconstruct trace can name a pin the symbol does not list. That is
    # still the existing device, not a new terminal.
    props = getattr(comp, "properties", None) or {}
    raw = str(props.get("print_import_pins") or "")
    named = str(props.get("reconstruct_named_pins") or "")
    allowed = {part.strip() for part in f"{raw},{named}".split(",") if part.strip()}
    if pin_id in allowed:
        return
    pins = ",".join(p.id for p in device.pins)
    raise KeyError(f"{device.library_id} has no pin or port '{pin_id}'. pins={pins}")


_WIRE_CONFLICT_RE = re.compile(r"^wire number (.+) is used on \d+ different nets$", re.DOTALL)


def _wire_conflict_target(message: str) -> str:
    """Extract the conflicting wire number from a ``wire_number_conflicts`` message."""

    match = _WIRE_CONFLICT_RE.match(message)
    if match is not None:
        return match.group(1).strip()
    return message.strip()


def structural_findings(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    pin_map_cache: dict[str, dict[str, Any]] | None = None,
) -> list[Finding]:
    """The checks ``Session.validate()`` already ran — same messages, with locations."""

    findings: list[Finding] = []
    if project.format != "panelcad":
        findings.append(Finding("format", "error", "format must be panelcad"))
    seen_panels: set[str] = set()
    valid_panels: set[str] = set()
    for panel in project.panels:
        if panel.id in seen_panels:
            findings.append(
                Finding("duplicate_panel", "error", f"duplicate panel id {panel.id}", ref=panel.id)
            )
        seen_panels.add(panel.id)
        valid_panels.add(panel.id)
    if project.active_panel and project.active_panel not in valid_panels:
        findings.append(
            Finding(
                "unknown_panel",
                "error",
                f"active_panel references unknown panel {project.active_panel}",
                ref="active_panel",
                target=project.active_panel,
            )
        )
    seen_cables: set[str] = set()
    for cable in project.cables:
        if cable.tag in seen_cables:
            findings.append(
                Finding("duplicate_cable", "error", f"duplicate cable tag {cable.tag}", ref=cable.tag)
            )
        seen_cables.add(cable.tag)
        for attr in ("from_panel", "to_panel"):
            p_id = str(getattr(cable, attr, "") or "")
            if p_id and p_id not in valid_panels:
                findings.append(
                    Finding(
                        "unknown_panel",
                        "error",
                        f"cable {cable.tag} {attr} references unknown panel {p_id}",
                        ref=cable.tag,
                        target=p_id,
                    )
                )
    seen_sheets: set[str] = set()
    seen_wires_project: dict[str, str] = {}
    for sheet in project.sheets:
        if sheet.id in seen_sheets:
            findings.append(
                Finding("duplicate_sheet", "error", f"duplicate sheet id {sheet.id}", sheet=sheet.id, ref=sheet.id)
            )
        seen_sheets.add(sheet.id)
        if sheet.panel and sheet.panel not in valid_panels:
            findings.append(
                Finding(
                    "unknown_panel",
                    "error",
                    f"{sheet.id}: unknown panel {sheet.panel}",
                    sheet=sheet.id,
                    ref=sheet.id,
                    target=sheet.panel,
                )
            )
        seen_refs: set[str] = set()
        seen_rails: set[str] = set()
        seen_trays: set[str] = set()
        for tray in sheet.trays:
            if tray.id in seen_trays:
                findings.append(
                    Finding(
                        "duplicate_tray",
                        "error",
                        f"{sheet.id}: duplicate tray {tray.id}",
                        sheet=sheet.id,
                        ref=tray.id,
                        x=tray.x,
                        y=tray.y,
                    )
                )
            seen_trays.add(tray.id)
        for rail in sheet.rails:
            if rail.id in seen_rails:
                findings.append(
                    Finding(
                        "duplicate_rail",
                        "error",
                        f"{sheet.id}: duplicate rail {rail.id}",
                        sheet=sheet.id,
                        ref=rail.id,
                        x=rail.x,
                        y=rail.y,
                    )
                )
            seen_rails.add(rail.id)
            if rail.length_mm <= 0:
                findings.append(
                    Finding(
                        "rail_length",
                        "error",
                        f"{sheet.id}:{rail.id} rail length must be > 0",
                        sheet=sheet.id,
                        ref=rail.id,
                        x=rail.x,
                        y=rail.y,
                    )
                )
        for comp in sheet.components:
            if comp.id in seen_refs:
                findings.append(
                    Finding(
                        "duplicate_tag",
                        "error",
                        f"{sheet.id}: duplicate ref {comp.id}",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            seen_refs.add(comp.id)
            if comp.panel and comp.panel not in valid_panels:
                findings.append(
                    Finding(
                        "unknown_panel",
                        "error",
                        f"{sheet.id}:{comp.id} unknown panel {comp.panel}",
                        sheet=sheet.id,
                        ref=comp.id,
                        target=comp.panel,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            device = catalog.devices.get(comp.library_id)
            if device is None:
                findings.append(
                    Finding(
                        "unknown_library",
                        "error",
                        f"{sheet.id}:{comp.id} unknown library_id {comp.library_id}",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            elif comp.pin_overrides:
                valid_pins = (
                    {p.id for p in device.pins}
                    | {pt.id for pt in effective_ports(device, comp)}
                    | set(named_pin_ids(comp))
                )
                for pin_id in comp.pin_overrides:
                    if pin_id not in valid_pins:
                        findings.append(
                            Finding(
                                "dangling_pin_override",
                                "error",
                                f"{sheet.id}:{comp.id} pin_override references unknown pin '{pin_id}'",
                                sheet=sheet.id,
                                ref=comp.id,
                                target=pin_id,
                                x=comp.x,
                                y=comp.y,
                            )
                        )
        if is_layout_sheet(sheet):
            boxes: list[tuple[str, float, float, float, float]] = []
            for comp in sheet.components:
                device = catalog.devices.get(comp.library_id)
                if device is None:
                    continue
                w, h = footprint_size(device, comp)
                for oid, ox, oy, ow, oh in boxes:
                    if rects_overlap(comp.x, comp.y, w, h, ox, oy, ow, oh):
                        findings.append(
                            Finding(
                                "footprint_overlap",
                                "error",
                                f"{sheet.id}: {comp.id} overlaps {oid}",
                                sheet=sheet.id,
                                ref=comp.id,
                                target=oid,
                                x=comp.x,
                                y=comp.y,
                            )
                        )
                boxes.append((comp.id, comp.x, comp.y, w, h))
        seen_wires_sheet: set[str] = set()
        hot_ret = rail_names(sheet, project)
        cmap = comp_by_id.get(id(sheet)) if comp_by_id is not None else None
        for wire in sheet.wires:
            if wire.id in seen_wires_sheet:
                x, y = _wire_xy(sheet, catalog, wire, comp_map=cmap)
                findings.append(
                    Finding(
                        "duplicate_wire",
                        "error",
                        f"{sheet.id}: duplicate wire id {wire.id}",
                        sheet=sheet.id,
                        ref=wire.id,
                        x=x,
                        y=y,
                    )
                )
            elif wire.id in seen_wires_project:
                x, y = _wire_xy(sheet, catalog, wire, comp_map=cmap)
                first_sheet = seen_wires_project[wire.id]
                findings.append(
                    Finding(
                        "duplicate_wire",
                        "error",
                        f"{sheet.id}: duplicate wire id {wire.id} (already on {first_sheet})",
                        sheet=sheet.id,
                        ref=wire.id,
                        target=first_sheet,
                        x=x,
                        y=y,
                    )
                )
            seen_wires_sheet.add(wire.id)
            seen_wires_project.setdefault(wire.id, sheet.id)
            if str(wire.frm).strip().upper() == str(wire.to).strip().upper():
                x, y = _wire_xy(sheet, catalog, wire, comp_map=cmap)
                findings.append(
                    Finding(
                        "wire_same_pin",
                        "error",
                        f"{sheet.id}:{wire.id} from and to are the same pin ({wire.frm})",
                        sheet=sheet.id,
                        ref=wire.id,
                        target=str(wire.frm),
                        x=x,
                        y=y,
                    )
                )
            for end in (wire.frm, wire.to):
                try:
                    assert_pin_ref(
                        project,
                        catalog,
                        sheet,
                        end,
                        hot_ret=hot_ret,
                        comp_map=cmap,
                        pin_map_cache=pin_map_cache,
                    )
                except Exception as exc:
                    x, y = _end_xy(sheet, catalog, end, comp_map=cmap) or _wire_xy(
                        sheet, catalog, wire, comp_map=cmap
                    )
                    findings.append(
                        Finding(
                            "dangling_wire",
                            "error",
                            f"{sheet.id}:{wire.id} {exc}",
                            sheet=sheet.id,
                            ref=wire.id,
                            target=str(end),
                            x=x,
                            y=y,
                        )
                    )
    for message in wire_number_conflicts(project, catalog):
        findings.append(
            Finding(
                "wire_number_conflict",
                "error",
                message,
                target=_wire_conflict_target(message),
            )
        )
    return findings


def structural_messages(project: Project, catalog: Catalog) -> list[str]:
    """Exact ``Session.validate()`` strings, in the same order."""

    return [item.message for item in structural_findings(project, catalog)]


def run_checks(
    project: Project,
    catalog: Catalog,
    *,
    include_suppressed: bool = False,
    parts: Any = None,
    project_path: Any = None,
    label_cover: bool = False,
) -> list[Finding]:
    """Every live check. Structural findings first, then shop design checks.

    *label_cover* runs the label placer for sheets not yet drawn. Off, the
    covered-label check reads only sheets whose labels are already placed, so
    a quick check on a large project stays quick.
    """

    from panelcad.core.enclosure import collect_parts
    from panelcad.library.panel import occupies_panel_layout
    from panelcad.library.parts import default_parts_catalog

    comp_by_id: dict[int, dict[str, Component]] = {}
    loc: dict[str, tuple[str, float, float]] = {}
    on_layout: set[str] = set()
    kinds: dict[str, set[str]] = {}
    coil_only_tags: dict[str, list[Component]] = {}
    for sheet in project.sheets:
        cmap: dict[str, Component] = {}
        is_lay = sheet.kind in LAYOUT_KINDS
        is_schem_or_io = sheet.kind in {"schematic", "io"}
        for comp in sheet.components:
            cmap.setdefault(comp.id, comp)
            loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
            kinds.setdefault(comp.id, set()).add(sheet.kind)
            if is_lay:
                dev = _device(catalog, comp)
                if dev is None or occupies_panel_layout(dev, comp):
                    on_layout.add(comp.id)
            if is_schem_or_io and is_coil_only_device(_device(catalog, comp)):
                coil_only_tags.setdefault(comp.id, []).append(comp)
        comp_by_id[id(sheet)] = cmap

    pin_map_cache: dict[str, dict[str, Any]] = {}
    wires_by_ref: dict[int, dict[str, list[Wire]]] = {}
    adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] = {}

    shared_parts = parts if parts is not None else default_parts_catalog()
    collected_parts = collect_parts(project, catalog)

    findings = list(
        structural_findings(
            project, catalog, comp_by_id=comp_by_id, pin_map_cache=pin_map_cache
        )
    )
    findings.extend(_duplicate_device_tags(project, catalog))
    findings.extend(_duplicate_io_addresses(project, catalog))
    findings.extend(_placeholder_footprints(project, catalog))
    findings.extend(
        _layout_not_ready(project, catalog, loc=loc, on_layout=on_layout, kinds=kinds)
    )
    findings.extend(_unconnected_devices(project, catalog, wires_by_ref=wires_by_ref))
    findings.extend(_cross_sheet_wire_number_findings(project, catalog))
    findings.extend(_audit_findings(project, catalog, loc=loc))
    findings.extend(_terminal_findings(project, catalog, comp_by_id=comp_by_id))
    findings.extend(_missing_part_numbers(project, catalog))
    findings.extend(_unverified_parts(project, catalog))
    findings.extend(_catalog_missing_dimensions(project, catalog))
    findings.extend(_catalog_match_findings(project, catalog, shared_parts))
    findings.extend(
        _protection_over_downstream(
            project, catalog, comp_by_id=comp_by_id, adj_by_sheet=adj_by_sheet
        )
    )
    findings.extend(
        _vfd_estop_not_safety_rated(
            project, catalog, comp_by_id=comp_by_id, adj_by_sheet=adj_by_sheet
        )
    )
    findings.extend(
        _overload_outside_fla(
            project, catalog, comp_by_id=comp_by_id, adj_by_sheet=adj_by_sheet
        )
    )
    findings.extend(_coil_voltage_mismatch(project, catalog, wires_by_ref=wires_by_ref))
    findings.extend(_unwired_coils(project, catalog, coil_only_tags=coil_only_tags))
    findings.extend(_outside_enclosure(project, catalog))
    findings.extend(_panel_mounting_findings(project, catalog))
    findings.extend(_panel_enclosure_findings(project, catalog))
    findings.extend(_on_title_block(project, catalog))
    from panelcad.core.thermal import compute_heat_load

    thermal_report = compute_heat_load(project, catalog, shared_parts)
    findings.extend(_heat_rise_over_limit(project, catalog, thermal_report=thermal_report))
    findings.extend(
        _thermal_limit_findings(
            project, catalog, parts=shared_parts if parts is None else None, thermal_report=thermal_report
        )
    )
    findings.extend(_missing_footprint(project, catalog, collected_parts=collected_parts, loc=loc))
    findings.extend(_soft_starter_without_overload(project))
    findings.extend(_xref_findings(project, catalog))
    findings.extend(_control_power_findings(project, catalog, shared_parts))
    findings.extend(_transformer_control_findings(project, catalog, comp_by_id=comp_by_id))
    findings.extend(_sccr_findings(project, catalog))
    findings.extend(_cable_shield_findings(project))
    findings.extend(_sizing_findings(project, catalog, shared_parts))
    findings.extend(_cutout_findings(project, catalog))
    findings.extend(_reconstruct_findings(project, project_path=project_path))
    findings.extend(
        _layout_not_ready_findings(project, catalog, loc=loc, on_layout=on_layout, kinds=kinds)
    )
    findings.extend(_nameplate_findings(project, catalog))
    findings.extend(_print_import_findings(project))
    findings.extend(_power_column_overflow(project))
    findings.extend(_page_density(project, catalog))
    findings.extend(
        _wire_end_off_pin(
            project, catalog, comp_by_id=comp_by_id, pin_map_cache=pin_map_cache
        )
    )
    findings.extend(_label_covered(project, catalog, compute=label_cover))
    from panelcad.core.transformer_jumpers import jumper_findings

    findings.extend(jumper_findings(project, catalog))
    findings.extend(_conversion_decision_findings(project, catalog))
    from panelcad.core.print_sanity import note_placement_findings, print_sanity_findings

    findings.extend(
        print_sanity_findings(
            project, catalog, comp_by_id=comp_by_id, compute_routes=label_cover
        )
    )
    findings.extend(note_placement_findings(project, catalog, compute_routes=True))
    hidden = set(suppressed_ids(project))
    out: list[Finding] = []
    seen: set[str] = set()
    for item in findings:
        key = item.key()
        if key in seen:
            continue
        seen.add(key)
        item.suppressed = key in hidden
        if item.suppressed and not include_suppressed:
            continue
        out.append(item)
    out.sort(key=_finding_rank)
    return out


# A wire end further than this (mm, on the sheet) from any symbol ink is
# drawn off the device.
OFF_PIN_TOL = 0.75


def _drawn_from_primitives(device: Device, comp: Component) -> bool:
    """True for symbols the generic painter draws from library primitives."""

    from panelcad.render.painter import is_control_coil

    props = comp.properties or {}
    if props.get("ladder_card") or props.get("ladder_coil"):
        return False
    cat = (device.category or "").lower()
    if cat.startswith("connection.notes") or not device.primitives:
        return False
    if is_control_coil(device, comp.library_id):
        return False
    try:
        from panelcad.render.io_ladder import is_io_module

        if is_io_module(device):
            return False
    except Exception:
        return False
    return True


def _wire_end_off_pin(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    pin_map_cache: dict[str, dict[str, Any]] | None = None,
) -> list[Finding]:
    """A wire whose end lands in white space beside the symbol it names."""

    from panelcad.core.pin_ink import pin_gap
    from panelcad.core.pin_geometry import parse_pin_ref

    out: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind not in ("schematic", "io"):
            continue
        cmap = comp_by_id.get(id(sheet)) if comp_by_id is not None else None
        for wire in sheet.wires:
            for end in (wire.frm, wire.to):
                if "." not in str(end):
                    continue
                try:
                    cid, pid = parse_pin_ref(end)
                    if cmap is not None:
                        comp = cmap.get(cid)
                        if comp is None:
                            continue
                    else:
                        comp = sheet.component(cid)
                except (KeyError, ValueError):
                    continue
                device = _device(catalog, comp)
                if device is None or not _drawn_from_primitives(device, comp):
                    continue
                if pin_map_cache is not None:
                    pmap = pin_map_cache.get(device.library_id)
                    if pmap is None:
                        pmap = {p.id: p for p in device.pins}
                        pin_map_cache[device.library_id] = pmap
                    pin = pmap.get(pid)
                else:
                    pin = next((p for p in device.pins if p.id == pid), None)
                if pin is None:
                    continue
                gap = pin_gap(device, comp, pin) * comp.visual_scale()
                if gap <= OFF_PIN_TOL:
                    continue
                x, y = _end_xy(sheet, catalog, end, comp_map=cmap) or (None, None)
                out.append(
                    Finding(
                        "wire_end_off_pin",
                        "warning",
                        f"{sheet.id}:{wire.id} ends {gap:.1f} mm off the {comp.id} symbol at pin {pid}. "
                        f"Library {comp.library_id} has no graphics at that pin; move the pin onto the body "
                        "or add a lead to the symbol.",
                        sheet=sheet.id,
                        ref=wire.id,
                        target=str(end),
                        x=x,
                        y=y,
                        extra={"library_id": comp.library_id},
                    )
                )
    return out


def _label_covered(project: Project, catalog: Catalog, *, compute: bool = True) -> list[Finding]:
    """Tags and wire numbers still crossed by a wire or another symbol after placement."""

    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet
    from panelcad.render.label_avoid import covered_labels

    from panelcad.core.ladder import sheet_drawing_style

    out: list[Finding] = []
    for sheet_no, sheet in enumerate(project.sheets, start=1):
        if sheet.kind not in ("schematic", "io", "network"):
            continue
        # Same choice draw_sheet_body makes, so the seats checked are the seats drawn.
        style = sheet_drawing_style(sheet, project)
        generated = is_generated_io_sheet(sheet)
        hand_io = is_io_sheet(sheet) and not generated
        ladder = (style == "ladder" and (sheet.kind == "schematic" or generated)) or (
            style == "iec" and sheet.kind == "schematic"
        )
        try:
            items = covered_labels(
                project,
                catalog,
                sheet,
                ladder=ladder,
                sheet_no=1 if hand_io else sheet_no,
                captions=not hand_io,
                peek=not compute,
            )
        except (KeyError, ValueError, IndexError):
            continue
        for item in items or ():
            what = "tag" if item.kind == "tag" else "wire number"
            out.append(
                Finding(
                    "label_covered_by_wire",
                    "warning",
                    f"{sheet.id}: {what} '{item.text.splitlines()[0]}' is covered by {', '.join(item.by[:3])}. "
                    "No clear seat was found; move the device or open a gap.",
                    sheet=sheet.id,
                    ref=item.owner,
                    target=item.kind,
                    x=item.x,
                    y=item.y,
                )
            )
    return out


def _page_density(project: Project, catalog: Catalog) -> list[Finding]:
    """Warn when a schematic or I/O page holds more than its usable area allows."""

    from panelcad.core.spacing import page_fullness

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.closed:
            continue
        row = page_fullness(sheet, catalog)
        if not row.get("over_dense"):
            continue
        findings.append(
            Finding(
                "page_over_dense",
                "warning",
                str(row.get("message") or f"Sheet {sheet.id} is over the page limit"),
                sheet=sheet.id,
                ref=sheet.id,
            )
        )
    return findings


def _power_column_overflow(project: Project) -> list[Finding]:
    """Cleanup records this when the columns still do not fit at the minimum scale."""

    raw = project.properties.get("power_column_overflow") or {}
    if not isinstance(raw, dict):
        return []
    findings: list[Finding] = []
    for sheet_id, message in raw.items():
        text = str(message or "").strip()
        if not text:
            continue
        findings.append(
            Finding(
                "power_columns_overflow",
                "warning",
                text,
                sheet=str(sheet_id),
                ref=str(sheet_id),
            )
        )
    return findings


# Import gaps stay above the per-device rows that a print import adds by the hundred.
_IMPORT_GAP_CHECKS = (
    "print_wire",
    "print_unplaced",
    "print_unreadable",
    "print_unknown_part",
    "print_unresolved_xref",
    "print_sheet_number",
)
_DEVICE_NOISE_CHECKS = (
    "unconnected_device",
    "missing_part_number",
    "missing_footprint",
    "print_low_confidence",
)


def _finding_rank(item: Finding) -> tuple:
    """Import gaps first, then other checks, then the repeated per-device rows."""

    if item.check in _IMPORT_GAP_CHECKS:
        band = 0
        group = _IMPORT_GAP_CHECKS.index(item.check)
    elif item.check in _DEVICE_NOISE_CHECKS:
        band = 2
        group = _DEVICE_NOISE_CHECKS.index(item.check)
    else:
        band = 1
        group = 0
    severity = {"error": 0, "warning": 1, "info": 2}.get(item.severity, 1)
    return (band, group, severity, item.check, item.sheet, item.ref, item.message)


def _reconstruct_findings(project: Project, project_path: Any = None) -> list[Finding]:
    from panelcad.reconstruct.checks import reconstruct_findings

    return reconstruct_findings(project, project_path=project_path)


def _has_layout_sheet(project: Project) -> bool:
    return any(sheet.kind in LAYOUT_KINDS for sheet in project.sheets)


def _layout_not_ready_findings(
    project: Project,
    catalog: Catalog,
    *,
    loc: dict[str, tuple[str, float, float]] | None = None,
    on_layout: set[str] | None = None,
    kinds: dict[str, set[str]] | None = None,
) -> list[Finding]:
    """Error when a panel/door occupant has neither catalog dims nor a confirmed envelope.

    Schematic-only projects stay quiet. Once a layout sheet exists, generic
    table sizes are a build error for schematic occupants, I/O modules, and
    anything already on a layout. I/O ladder field devices stay on the I/O
    sheet (PR #40 ``bc4e3ca``).
    """

    from panelcad.library.panel import (
        LAYOUT_READY_FIX,
        is_info_needed_placeholder,
        is_layout_ready,
        layout_ready_gap,
        occupies_panel_layout,
    )

    if not _has_layout_sheet(project):
        return []
    findings: list[Finding] = []
    seen: set[str] = set()
    if loc is None or on_layout is None or kinds is None:
        loc = {}
        on_layout = set()
        kinds = {}
        for sheet in project.sheets:
            for comp in sheet.components:
                loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
                kinds.setdefault(comp.id, set()).add(sheet.kind)
                if sheet.kind in LAYOUT_KINDS:
                    dev = _device(catalog, comp)
                    if dev is None or occupies_panel_layout(dev, comp):
                        on_layout.add(comp.id)
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            if is_info_needed_placeholder(comp):
                continue
            device = catalog.devices.get(comp.library_id)
            if device is None:
                continue
            if not occupies_panel_layout(device, comp):
                continue
            if is_layout_ready(device, comp):
                continue
            homes = kinds.get(comp.id, set())
            io_module = bool(
                (comp.properties or {}).get("io_module")
                or (comp.properties or {}).get("io_module_ref")
            )
            if not (comp.id in on_layout or "schematic" in homes or io_module):
                continue
            seen.add(comp.id)
            sheet_id, x, y = loc.get(comp.id, (sheet.id, comp.x, comp.y))
            gap = layout_ready_gap(device, comp)
            where = "on the layout" if comp.id in on_layout else "needed for the layout"
            findings.append(
                Finding(
                    "layout_not_ready",
                    "error",
                    f"{comp.id} {where}: {gap}",
                    sheet=sheet_id,
                    ref=comp.id,
                    x=x,
                    y=y,
                    extra={"library_id": comp.library_id, "fix": LAYOUT_READY_FIX, "action": "pick_catalog"},
                )
            )
    return findings


def _cutout_findings(project: Project, catalog: Catalog) -> list[Finding]:
    from panelcad.core.cutout import cutout_check_rows

    findings: list[Finding] = []
    for row in cutout_check_rows(project, catalog):
        findings.append(
            Finding(
                str(row["check"]),
                "warning",
                str(row["message"]),
                sheet=str(row.get("sheet") or ""),
                ref=str(row.get("ref") or ""),
                target=str(row.get("target") or ""),
                x=row.get("x"),
                y=row.get("y"),
            )
        )
    return findings


def _control_power_findings(project: Project, catalog: Catalog, parts: Any) -> list[Finding]:
    from panelcad.core.power_budget import control_power_findings
    from panelcad.library.parts import default_parts_catalog

    catalog_parts = parts if parts is not None else default_parts_catalog()
    found: list[Finding] = []
    for item in control_power_findings(project, catalog, catalog_parts):
        found.append(
            Finding(
                item.check,
                item.severity,  # type: ignore[arg-type]
                item.message,
                sheet=item.sheet,
                ref=item.ref,
                target=item.target,
                x=item.x,
                y=item.y,
            )
        )
    return found


def _sccr_findings(project: Project, catalog: Catalog) -> list[Finding]:
    from panelcad.electrical.sccr import sccr_findings

    return sccr_findings(project, catalog)


def _print_import_findings(project: Project) -> list[Finding]:
    payload = project.properties.get("print_import")
    if not isinstance(payload, dict) or not payload:
        return []
    from panelcad.importer.checks import findings_from_payload

    return findings_from_payload(payload)


def _sizing_findings(project: Project, catalog: Catalog, parts: Any = None) -> list[Finding]:
    from panelcad.core.sizing_checks import collect_sizing_issues

    findings: list[Finding] = []
    for row in collect_sizing_issues(project, catalog, parts):
        severity: Severity = "warning"
        raw = str(row.get("severity") or "warning")
        if raw in {"error", "warning", "info"}:
            severity = raw  # type: ignore[assignment]
        findings.append(
            Finding(
                str(row.get("check") or ""),
                severity,
                str(row.get("message") or ""),
                sheet=str(row.get("sheet") or ""),
                ref=str(row.get("ref") or ""),
                target=str(row.get("target") or ""),
                x=row.get("x"),
                y=row.get("y"),
            )
        )
    return findings


def _nameplate_findings(project: Project, catalog: Catalog) -> list[Finding]:
    from panelcad.electrical.nameplate import nameplate_findings

    return nameplate_findings(project, catalog)


def _device(catalog: Catalog, comp: Component) -> Device | None:
    return catalog.devices.get(comp.library_id)


def _skip_device(device: Device | None) -> bool:
    if device is None:
        return True
    cat = device.category or ""
    return cat.startswith(_SKIP_CATEGORIES) or "offpage" in device.library_id or cat == "connection.notes"


def _merged_props(device: Device | None, comp: Component) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if device is not None:
        props.update(device.properties)
    props.update(comp.properties)
    return props


def _end_xy(
    sheet: Sheet,
    catalog: Catalog,
    pin_ref: str,
    *,
    comp_map: dict[str, Component] | None = None,
) -> tuple[float, float] | None:
    try:
        cid, pid = parse_pin_ref(pin_ref)
        if comp_map is not None:
            comp = comp_map.get(cid)
            if comp is None:
                return None
        else:
            comp = sheet.component(cid)
        device = catalog.devices.get(comp.library_id)
        if device is None:
            return (comp.x, comp.y)
        from panelcad.core.pin_geometry import resolve_pin

        return pin_world(comp, resolve_pin(device, comp, pid))
    except Exception:
        try:
            cid, _pid = parse_pin_ref(pin_ref)
            if comp_map is not None:
                comp = comp_map.get(cid)
                if comp is None:
                    return None
            else:
                comp = sheet.component(cid)
            return (comp.x, comp.y)
        except Exception:
            return None


def _wire_xy(
    sheet: Sheet,
    catalog: Catalog,
    wire: Wire,
    *,
    comp_map: dict[str, Component] | None = None,
) -> tuple[float | None, float | None]:
    a = _end_xy(sheet, catalog, wire.frm, comp_map=comp_map)
    b = _end_xy(sheet, catalog, wire.to, comp_map=comp_map)
    if a and b:
        return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    if a:
        return a
    if b:
        return b
    if wire.points:
        mid = wire.points[len(wire.points) // 2]
        return (mid.x, mid.y)
    return (None, None)


def _sheet_wires_by_ref(
    sheet: Sheet, wires_by_ref: dict[int, dict[str, list[Wire]]]
) -> dict[str, list[Wire]]:
    idx = wires_by_ref.get(id(sheet))
    if idx is not None:
        return idx
    idx = {}
    for wire in sheet.wires:
        seen_toks: set[str] = set()
        for end in (wire.frm, wire.to):
            tok = str(end).upper().split(".", 1)[0]
            if tok and tok not in seen_toks:
                seen_toks.add(tok)
                idx.setdefault(tok, []).append(wire)
    wires_by_ref[id(sheet)] = idx
    return idx


def _lands_on(
    sheet: Sheet,
    ref: str,
    *,
    wires_by_ref: dict[int, dict[str, list[Wire]]] | None = None,
) -> list[Wire]:
    token = str(ref).upper()
    if wires_by_ref is not None and "." not in token:
        return _sheet_wires_by_ref(sheet, wires_by_ref).get(token, [])
    prefix = token + "."
    found: list[Wire] = []
    for wire in sheet.wires:
        for end in (wire.frm, wire.to):
            text = str(end).upper()
            if text == token or text.startswith(prefix):
                found.append(wire)
                break
    return found


def _duplicate_device_tags(project: Project, catalog: Catalog) -> list[Finding]:
    """Two independent schematic devices that reused a tag. Coil + contact is fine.

    A copy on a network or overview sheet, a rack view of an I/O module, or a
    copy marked with ``mark_reference`` points at the primary device and is
    not a second device (see ``core.references``).
    """

    from panelcad.core.references import reference_map, reference_target

    refs = reference_map(project, catalog)
    findings: list[Finding] = []
    groups: dict[str, list[tuple[Sheet, Component, Device | None]]] = {}
    for sheet in project.sheets:
        if sheet.kind not in SCHEMATIC_KINDS and sheet.kind != "network":
            continue
        for comp in sheet.components:
            link = refs.get(id(comp))
            target = reference_target(comp)
            if link is not None and (not target or link.primary_sheet.id == target):
                continue
            if target:
                findings.append(
                    Finding(
                        "reference_target_missing",
                        "warning",
                        f"{comp.id} on {sheet.id} is marked as a reference of sheet {target}, "
                        f"but no primary {comp.id} was found there",
                        sheet=sheet.id,
                        ref=comp.id,
                        target=target,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            if link is not None:
                continue
            device = _device(catalog, comp)
            if _skip_device(device):
                continue
            groups.setdefault(comp.id, []).append((sheet, comp, device))
    for ref, items in groups.items():
        if len(items) < 2:
            continue
        roles = [symbol_role(device) for _s, _c, device in items]
        if all(role == "contact" for role in roles):
            continue
        # Power poles on one sheet and the coil on another are one contactor.
        if _split_coil_and_poles(items):
            continue
        # One coil/parent plus its contacts is a family, not a clash.
        if all(role in {"coil", "contact", "parent"} for role in roles) and sum(
            1 for role in roles if role in {"coil", "parent"}
        ) <= 1:
            continue
        first_sheet, first, _d = items[0]
        others = ",".join(f"{sheet.id}:{comp.id}" for sheet, comp, _dev in items[1:])
        findings.append(
            Finding(
                "duplicate_device_tag",
                "error",
                f"{ref} is used as a device tag on more than one schematic ({first_sheet.id} and {others})",
                sheet=first_sheet.id,
                ref=ref,
                target=others,
                x=first.x,
                y=first.y,
            )
        )
    return findings


def _split_coil_and_poles(items: list[tuple[Sheet, Component, Device | None]]) -> bool:
    """One power-pole symbol plus at most one coil symbol, and their contacts."""

    poles = 0
    coils = 0
    for _sheet, _comp, device in items:
        if symbol_role(device) == "contact":
            continue
        if is_power_pole_device(device):
            poles += 1
        elif is_coil_only_device(device):
            coils += 1
        else:
            return False
    return poles == 1 and coils <= 1


def _duplicate_io_addresses(project: Project, catalog: Catalog) -> list[Finding]:
    """Two I/O points that print the same platform address."""

    from panelcad.core.electrical import _module_sheet_address

    seen: dict[str, tuple[str, str]] = {}
    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            if not comp.properties.get("io_module"):
                continue
            device = _device(catalog, comp)
            if device is None:
                continue
            for pin in device.pins:
                text, _style = _module_sheet_address(catalog, comp, pin.id)
                if not text:
                    continue
                prior = seen.get(text)
                if prior is None:
                    seen[text] = (comp.id, pin.id)
                    continue
                findings.append(
                    Finding(
                        "duplicate_address",
                        "warning",
                        f"{comp.id}.{pin.id} repeats address {text} already used by {prior[0]}.{prior[1]}",
                        sheet=sheet.id,
                        ref=comp.id,
                        target=text,
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _has_layout_sheet(project: Project) -> bool:
    return any(sheet.kind in LAYOUT_KINDS for sheet in project.sheets)


def _layout_not_ready(
    project: Project,
    catalog: Catalog,
    *,
    loc: dict[str, tuple[str, float, float]] | None = None,
    on_layout: set[str] | None = None,
    kinds: dict[str, set[str]] | None = None,
) -> list[Finding]:
    """Error when a panel/door occupant has neither catalog dims nor a confirmed envelope.

    Schematic-only projects stay quiet. Once a layout sheet exists (or a part
    already sits on one), generic table sizes are a build error.
    """

    from panelcad.library.panel import (
        LAYOUT_READY_FIX,
        is_layout_ready,
        layout_ready_gap,
        occupies_panel_layout,
    )

    if not _has_layout_sheet(project):
        return []
    findings: list[Finding] = []
    seen: set[str] = set()
    if loc is None or on_layout is None or kinds is None:
        loc = {}
        on_layout = set()
        kinds = {}
        for sheet in project.sheets:
            for comp in sheet.components:
                loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
                kinds.setdefault(comp.id, set()).add(sheet.kind)
                if sheet.kind in LAYOUT_KINDS:
                    dev = _device(catalog, comp)
                    if dev is None or occupies_panel_layout(dev, comp):
                        on_layout.add(comp.id)
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            device = _device(catalog, comp)
            if device is None:
                continue
            if not occupies_panel_layout(device, comp):
                continue
            if is_layout_ready(device, comp):
                continue
            homes = kinds.get(comp.id, set())
            io_module = bool(
                (comp.properties or {}).get("io_module")
                or (comp.properties or {}).get("io_module_ref")
            )
            # I/O ladder field devices stay on the I/O sheet. Flag the module
            # (needed for the rack), schematic occupants, and anything already
            # sitting on a layout.
            if not (
                comp.id in on_layout
                or "schematic" in homes
                or io_module
            ):
                continue
            seen.add(comp.id)
            sheet_id, x, y = loc.get(comp.id, (sheet.id, comp.x, comp.y))
            gap = layout_ready_gap(device, comp)
            where = "on the layout" if comp.id in on_layout else "needed for the layout"
            findings.append(
                Finding(
                    "layout_not_ready",
                    "error",
                    f"{comp.id} {where}: {gap}",
                    sheet=sheet_id,
                    ref=comp.id,
                    x=x,
                    y=y,
                    extra={"library_id": comp.library_id, "fix": LAYOUT_READY_FIX},
                )
            )
    return findings


def layout_build_blockers(project: Project, catalog: Catalog) -> list[Finding]:
    """Unready parts that already sit on a backpanel or door.

    Schematic occupants still show as Problems (needed for the layout) so they
    can be fixed before packing. They do not hold a from-to or revision print.
    """

    return [
        item
        for item in _layout_not_ready(project, catalog)
        if item.check == "layout_not_ready" and "on the layout" in item.message
    ]


def _blocker_is_needs_info_placeholder(project: Project, ref: str) -> bool:
    """True when every layout copy of ``ref`` is a reconstruct.needs_info marker."""

    from panelcad.reconstruct.placeholder import is_needs_info_component

    found = False
    for sheet in project.sheets:
        if sheet.kind not in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            if comp.id != ref:
                continue
            found = True
            if not is_needs_info_component(comp):
                return False
    return found


def require_layout_ready_for_build(
    project: Project,
    catalog: Catalog,
    *,
    allow_needs_info_placeholders: bool = False,
) -> None:
    """Block print-package and quote while a laid-out part is still generic.

    ``allow_needs_info_placeholders`` lets a print package through when the
    only laid-out parts that are not ready are reconstruct INFO NEEDED
    markers. Those pages are stamped NOT FOR BUILD. A real generic or any
    other unconfirmed part still raises. Quote and build pricing do not use
    this allowance.
    """

    from panelcad.library.panel import LAYOUT_READY_FIX

    rows = layout_build_blockers(project, catalog)
    if allow_needs_info_placeholders:
        rows = [
            item
            for item in rows
            if not _blocker_is_needs_info_placeholder(project, item.ref)
        ]
    if not rows:
        return
    refs = ", ".join(item.ref for item in rows[:16])
    extra = f", … and {len(rows) - 16} more" if len(rows) > 16 else ""
    raise ValueError(
        f"NOT FOR BUILD: {len(rows)} part(s) need a catalog part or a confirmed "
        f"envelope before a layout print package or quote can be exported: "
        f"{refs}{extra}. {LAYOUT_READY_FIX}"
    )


def _placeholder_footprints(project: Project, catalog: Catalog) -> list[Finding]:
    """Generic module outlines are not maker dimensions."""

    from panelcad.library.panel import effective_footprint

    findings: list[Finding] = []
    seen: set[str] = set()
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            if not (comp.properties.get("io_module") or comp.properties.get("io_module_ref")):
                continue
            device = _device(catalog, comp)
            if device is None:
                continue
            fp = effective_footprint(device, comp)
            marked = str(comp.properties.get("placeholder_footprint") or "").lower() in {"1", "true", "yes"}
            if fp.dim_source == "catalog" and not marked:
                continue
            seen.add(comp.id)
            findings.append(
                Finding(
                    "placeholder_footprint",
                    "warning",
                    f"{comp.id} footprint is a placeholder, not a maker dimension",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return findings


def _is_intentional_unwired(comp: Component, device: Device, refs: dict[int, object]) -> bool:
    """True for intentional spares, test points, and unwired reference copies."""

    from panelcad.core.references import reference_target

    if id(comp) in refs or reference_target(comp):
        return True
    props = comp.properties or {}
    if str(props.get("accessory") or "").strip().lower() == "reference":
        return True
    if str(props.get("spare") or "").strip().lower() in {"1", "true", "yes", "y", "spare"}:
        return True
    lid = (comp.library_id or device.library_id or "").lower()
    cat = (device.category or "").lower()
    tags = {str(t).lower() for t in (device.tags or ())}
    if "spare" in lid or "spare" in tags:
        return True
    if cat.startswith("connection.test") or "test_point" in lid or "testpoint" in lid or "test_point" in tags:
        return True
    return False


def _unconnected_devices(
    project: Project,
    catalog: Catalog,
    *,
    wires_by_ref: dict[int, dict[str, list[Wire]]] | None = None,
) -> list[Finding]:
    from panelcad.core.references import reference_map

    refs = reference_map(project, catalog)
    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if _is_intentional_unwired(comp, device, refs):
                continue
            role = symbol_role(device)
            if role == "terminal":
                continue
            if role == "contact":
                continue
            if not device.pins:
                continue
            if _lands_on(sheet, comp.id, wires_by_ref=wires_by_ref):
                continue
            findings.append(
                Finding(
                    "unconnected_device",
                    "warning",
                    f"{sheet.id}:{comp.id} has no wires",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return findings


def _cross_sheet_wire_number_findings(project: Project, catalog: Catalog) -> list[Finding]:
    """Flag conflicting wire numbers on the same side of the same terminal across sheets.

    Feed-through terminals normally carry different numbers on opposite sides
    (panel/internal pin A vs field/external pin B), so sides are compared
    independently. Unnumbered ends and matching numbers are not flagged.
    """

    from panelcad.core.terminal_strip import family_strips as _family_strips

    # Map strip name -> terminal strip sheet ids showing that strip.
    strip_sheets: dict[str, list[str]] = {}
    for sheet in project.sheets:
        if sheet.kind != "terminal":
            continue
        key = str(sheet.strip or "")
        for strip_name in _family_strips(project, catalog, key):
            strip_sheets.setdefault(strip_name, [])
            if sheet.id not in strip_sheets[strip_name]:
                strip_sheets[strip_name].append(sheet.id)

    # (ref, side) -> list of (sheet_id, ordered_unique_nums, norm_set, x, y, is_ref)
    records: dict[tuple[str, str], list[tuple[str, list[str], frozenset[str], float, float, bool]]] = {}
    ref_strip: dict[str, str] = {}

    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or symbol_role(device) != "terminal":
                continue
            ident = terminal_identity(comp, device)
            if ident is not None:
                ref_strip.setdefault(comp.id, ident[0])
            internal, external = terminal_lands(sheet, comp, device)
            is_ref = (
                str((comp.properties or {}).get("accessory") or "").strip().lower() == "reference"
                or bool(str((comp.properties or {}).get("reference_of") or "").strip())
            )
            for side, wires in (("internal", internal), ("external", external)):
                nums: list[str] = []
                for wire in wires:
                    num = str(wire.number or "").strip()
                    if not num or num.startswith("?"):
                        continue
                    if num not in nums:
                        nums.append(num)
                if not nums:
                    continue
                norm = frozenset(n.upper() for n in nums)
                records.setdefault((comp.id, side), []).append(
                    (sheet.id, nums, norm, comp.x, comp.y, is_ref)
                )

    findings: list[Finding] = []
    for (ref, side), entries in sorted(records.items()):
        # Group by sheet id in order of appearance.
        by_sheet: dict[str, tuple[list[str], set[str], float, float, bool]] = {}
        for sheet_id, nums, norm, x, y, is_ref in entries:
            if sheet_id not in by_sheet:
                by_sheet[sheet_id] = (list(nums), set(norm), x, y, is_ref)
            else:
                prev_nums, prev_norm, px, py, prev_ref = by_sheet[sheet_id]
                for n in nums:
                    if n not in prev_nums:
                        prev_nums.append(n)
                prev_norm.update(norm)
                by_sheet[sheet_id] = (prev_nums, prev_norm, px, py, prev_ref and is_ref)
        if len(by_sheet) < 2:
            continue
        unique_sets = {frozenset(vals[1]) for vals in by_sheet.values()}
        if len(unique_sets) < 2:
            continue

        strip_name = ref_strip.get(ref, "")
        tsheets = strip_sheets.get(strip_name, [])
        primary_sheet = next(
            (sid for sid, (_n, _s, _x, _y, is_ref) in by_sheet.items() if not is_ref),
            next(iter(by_sheet)),
        )
        parts: list[str] = []
        sheet_names: list[str] = []
        for sid, (nums, _norm, _x, _y, _is_ref) in by_sheet.items():
            label = sid
            if sid == primary_sheet and tsheets:
                label = f"{sid} ({', '.join(tsheets)})"
            parts.append(f"{label}: {'/'.join(nums)}")
            sheet_names.append(sid)
        for ts in tsheets:
            if ts not in sheet_names:
                sheet_names.append(ts)

        first_sheet = next(iter(by_sheet))
        first_x = by_sheet[first_sheet][2]
        first_y = by_sheet[first_sheet][3]
        findings.append(
            Finding(
                "cross_sheet_wire_number",
                "error",
                f"{ref} ({side} side) has conflicting wire numbers across sheets: {' vs '.join(parts)}",
                sheet=first_sheet,
                ref=ref,
                target=side,
                x=first_x,
                y=first_y,
                extra={"sheets": ",".join(sheet_names)},
            )
        )

    # Also compare wire numbers across paired off-page arrows/connectors.
    from panelcad.core.xref import is_offpage_component, offpage_from_match, offpage_partner

    def _offpage_wire_numbers(sheet: Sheet, comp_id: str) -> list[str]:
        prefix = f"{comp_id}."
        nums: list[str] = []
        for wire in sheet.wires:
            frm = str(wire.frm or "")
            to = str(wire.to or "")
            if not (frm == comp_id or frm.startswith(prefix) or to == comp_id or to.startswith(prefix)):
                continue
            num = str(wire.number or "").strip()
            if not num or num.startswith("?"):
                continue
            if num not in nums:
                nums.append(num)
        return nums

    offpages: list[tuple[Sheet, Component]] = []
    sheet_map: dict[str, Sheet] = {}
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        sheet_map[sheet.id] = sheet
        for comp in sheet.components:
            if is_offpage_component(comp, _device(catalog, comp)):
                offpages.append((sheet, comp))

    paired_seen: set[frozenset[tuple[str, str]]] = set()
    by_link: dict[str, list[tuple[Sheet, Component]]] = {}
    for sheet, comp in offpages:
        link = str((comp.properties or {}).get("link") or "").strip()
        if link:
            by_link.setdefault(link, []).append((sheet, comp))

    candidate_pairs: list[tuple[Sheet, Component, Sheet, Component]] = []
    for sheet, comp in offpages:
        props = comp.properties or {}
        for matched in (
            offpage_from_match(project, catalog, sheet, comp),
            offpage_partner(project, catalog, sheet, comp),
        ):
            if matched is not None and matched[0].id != sheet.id:
                candidate_pairs.append((sheet, comp, matched[0], matched[1]))
        dest_sid = str(props.get("dest_sheet") or "").strip()
        dest_ref = str(props.get("dest_ref") or "").strip()
        if dest_sid and dest_sid != sheet.id and dest_ref and dest_sid in sheet_map:
            dest_sheet = sheet_map[dest_sid]
            for other in dest_sheet.components:
                if other.id == dest_ref and is_offpage_component(other, _device(catalog, other)):
                    candidate_pairs.append((sheet, comp, dest_sheet, other))
        if dest_sid and dest_sid != sheet.id and dest_sid in sheet_map:
            dest_sheet = sheet_map[dest_sid]
            tag = str(props.get("tag") or "").strip()
            for other in dest_sheet.components:
                if not is_offpage_component(other, _device(catalog, other)):
                    continue
                oprops = other.properties or {}
                if str(oprops.get("dest_sheet") or "").strip() != sheet.id:
                    continue
                otag = str(oprops.get("tag") or "").strip()
                if (tag and otag and tag == otag) or (other.id == comp.id):
                    candidate_pairs.append((sheet, comp, dest_sheet, other))

    for members in by_link.values():
        if len(members) < 2:
            continue
        for idx, (sa, ca) in enumerate(members):
            for sb, cb in members[idx + 1 :]:
                if sa.id != sb.id:
                    candidate_pairs.append((sa, ca, sb, cb))

    for sheet_a, comp_a, sheet_b, comp_b in candidate_pairs:
        key = frozenset({(sheet_a.id, comp_a.id), (sheet_b.id, comp_b.id)})
        if key in paired_seen:
            continue
        paired_seen.add(key)
        nums_a = _offpage_wire_numbers(sheet_a, comp_a.id)
        nums_b = _offpage_wire_numbers(sheet_b, comp_b.id)
        if not nums_a or not nums_b:
            continue
        if {n.upper() for n in nums_a} == {n.upper() for n in nums_b}:
            continue
        findings.append(
            Finding(
                "cross_sheet_wire_number",
                "error",
                f"{comp_a.id}/{comp_b.id} off-page pair has conflicting wire numbers across sheets: "
                f"{sheet_a.id}: {'/'.join(nums_a)} vs {sheet_b.id}: {'/'.join(nums_b)}",
                sheet=sheet_a.id,
                ref=comp_a.id,
                target=f"{sheet_b.id}:{comp_b.id}",
                x=comp_a.x,
                y=comp_a.y,
                extra={"sheets": f"{sheet_a.id},{sheet_b.id}"},
            )
        )
    return findings


def _layout_fit_reason(project: Project, ref: str) -> str:
    """Why the last Build layout left ``ref`` off, if that enclosure is still the current one."""

    stored = project.properties.get("layout_unplaced") or {}
    if not isinstance(stored, dict):
        return ""
    if "reasons" in stored:
        reasons = stored.get("reasons") or {}
        reason = str(reasons.get(ref) or "") if isinstance(reasons, dict) else ""
        if not reason:
            return ""
        sheet = next((item for item in project.sheets if item.id == stored.get("sheet")), None)
        enc = sheet.enclosure if sheet is not None else None
        if enc is None:
            return "Build layout again for the new enclosure size."
        same = (
            abs(float(enc.width_mm) - float(stored.get("width_mm") or 0.0)) <= 0.5
            and abs(float(enc.height_mm) - float(stored.get("height_mm") or 0.0)) <= 0.5
            and abs(float(enc.depth_mm) - float(stored.get("depth_mm") or enc.depth_mm)) <= 0.5
        )
        if same:
            return reason
        return "Build layout again for the new enclosure size."
    return str(stored.get(ref) or "")


def _audit_findings(
    project: Project,
    catalog: Catalog,
    *,
    loc: dict[str, tuple[str, float, float]] | None = None,
) -> list[Finding]:
    if loc is None:
        loc = {}
        for sheet in project.sheets:
            for comp in sheet.components:
                loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
    findings: list[Finding] = []
    for row in audit_schematic_panel(project, catalog):
        issue = str(row.get("issue") or "")
        ref = str(row.get("ref") or "")
        sheets = str(row.get("sheets") or "")
        sheet_id = sheets.split(",", 1)[0] if sheets else loc.get(ref, ("", 0.0, 0.0))[0]
        xy = loc.get(ref)
        if issue == "missing_panel":
            message = f"{ref} is on the schematic but missing from the panel layout"
            reason = _layout_fit_reason(project, ref)
            if reason:
                message = f"{message}. {reason}"
        elif issue == "missing_door":
            message = f"{ref} is on the schematic but missing from the door layout"
        elif issue == "missing_schematic":
            message = f"{ref} is on the layout but missing from the schematic"
        else:
            message = f"{ref} {issue}"
        findings.append(
            Finding(
                issue or "audit",
                "warning",
                message,
                sheet=sheet_id,
                ref=ref,
                target=str(row.get("library_id") or ""),
                x=xy[1] if xy else None,
                y=xy[2] if xy else None,
                extra={"library_id": str(row.get("library_id") or ""), "sheets": sheets},
            )
        )
    return findings


def _terminal_assigned(comp: Component) -> bool:
    if str(comp.properties.get("strip") or "").strip():
        return True
    return _parse_terminal_id(comp.id) is not None


def _terminal_ref_prefixes(catalog: Catalog) -> set[str]:
    """Letter prefixes of real terminal-block symbols (X, GND), not device tags."""

    prefixes: set[str] = set()
    for device in catalog.devices.values():
        if symbol_role(device) != "terminal":
            continue
        prefix = str(device.ref_prefix or "").strip().upper()
        if prefix:
            prefixes.add(prefix)
    return prefixes or {"X"}


def _is_terminal_block_tag(
    cid: str, catalog: Catalog, *, prefixes: set[str] | None = None
) -> bool:
    """True when ``cid`` is a strip terminal (X1-4), not a device contact (M1-2, CR1-13)."""

    match = _TERM_RE.match(cid)
    if not match:
        return False
    strip = match.group(1).upper()
    if prefixes is None:
        prefixes = _terminal_ref_prefixes(catalog)
    for prefix in prefixes:
        if strip == prefix:
            return True
        if strip.startswith(prefix) and strip[len(prefix) :].isdigit():
            return True
    return False


def _terminal_findings(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
) -> list[Finding]:
    terminals: dict[str, tuple[Sheet, Component]] = {}
    devices: set[str] = set()
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if symbol_role(device) != "terminal":
                devices.add(comp.id)
                continue
            terminals[comp.id] = (sheet, comp)
    findings: list[Finding] = []
    for sheet, comp in terminals.values():
        if _terminal_assigned(comp):
            continue
        findings.append(
            Finding(
                "terminal_not_on_strip",
                "warning",
                f"{sheet.id}:{comp.id} is a terminal but is not on a strip",
                sheet=sheet.id,
                ref=comp.id,
                x=comp.x,
                y=comp.y,
            )
        )
    seen: set[str] = set()
    prefixes: set[str] | None = None
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        cmap = comp_by_id.get(id(sheet)) if comp_by_id is not None else None
        for wire in sheet.wires:
            for end in (wire.frm, wire.to):
                try:
                    cid, _pid = parse_pin_ref(end)
                except ValueError:
                    continue
                if cid in terminals or cid in devices:
                    continue
                if prefixes is None:
                    prefixes = _terminal_ref_prefixes(catalog)
                if not _is_terminal_block_tag(cid, catalog, prefixes=prefixes):
                    continue
                key = f"{sheet.id}:{wire.id}:{cid}"
                if key in seen:
                    continue
                seen.add(key)
                x, y = _end_xy(sheet, catalog, end, comp_map=cmap) or _wire_xy(
                    sheet, catalog, wire, comp_map=cmap
                )
                findings.append(
                    Finding(
                        "terminal_missing",
                        "warning",
                        f"{sheet.id}:{wire.id} references terminal {cid} which is not on a strip",
                        sheet=sheet.id,
                        ref=wire.id,
                        target=cid,
                        x=x,
                        y=y,
                    )
                )
    from panelcad.core.terminal_strip import layout_terminal_strip, list_terminal_strips

    known_strips = [
        str(row.get("strip") or "")
        for row in list_terminal_strips(project, catalog)
        if int(row.get("terminals") or 0) > 0 and str(row.get("strip") or "").strip()
    ]
    for sheet in project.sheets:
        if sheet.kind != "terminal":
            continue
        non_acc = [
            comp
            for comp in sheet.components
            if not str(comp.properties.get("accessory") or "").strip()
        ]
        strip_name = str(sheet.strip or "").strip()
        if not non_acc and not strip_name:
            continue
        if strip_name:
            drawn = layout_terminal_strip(project, catalog, strip_name).get("items") or []
        else:
            drawn = [
                item
                for name in known_strips
                for item in (layout_terminal_strip(project, catalog, name).get("items") or [])
            ]
        if not drawn:
            findings.append(
                Finding(
                    "empty_terminal_sheet",
                    "error",
                    f"{sheet.id}: terminal sheet draws no terminal strip blocks",
                    sheet=sheet.id,
                    ref=strip_name or sheet.id,
                )
            )
    return findings


def _missing_part_numbers(project: Project, catalog: Catalog) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[str] = set()
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if device.category == "connection.accessory":
                continue
            if symbol_role(device) == "contact":
                continue
            props = _merged_props(device, comp)
            if props.get("addon") or props.get("layout_furniture"):
                continue
            if comp.properties.get("io_owner") and not comp.properties.get("io_module"):
                continue
            if not is_incabinet(device, comp) and sheet.kind in LAYOUT_KINDS:
                continue
            part = str(props.get("part_number") or props.get("catalog") or "").strip()
            if part:
                seen.add(comp.id)
                continue
            seen.add(comp.id)
            findings.append(
                Finding(
                    "missing_part_number",
                    "info",
                    f"{comp.id} has no part number",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return findings


def _unverified_parts(project: Project, catalog: Catalog) -> list[Finding]:
    """Info when a placed device uses a partially verified catalog entry."""

    findings: list[Finding] = []
    seen: set[str] = set()
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            verified = str(comp.properties.get("catalog_verified") or "").strip().lower()
            if verified != "partial":
                continue
            seen.add(comp.id)
            mfr = str(comp.properties.get("manufacturer") or "").strip()
            sku = str(comp.properties.get("catalog") or comp.properties.get("part_number") or "").strip()
            label = " ".join(bit for bit in (mfr, sku) if bit) or "catalog part"
            findings.append(
                Finding(
                    "unverified_part",
                    "info",
                    f"{comp.id} uses partially verified {label}",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                    extra={"library_id": comp.library_id},
                )
            )
    return findings


def _catalog_missing_dimensions(project: Project, catalog: Catalog) -> list[Finding]:
    """Info when an assigned catalog SKU did not publish a width and height.

    Enclosure packing still uses the generic symbol size. This flag tells
    auto-sizing that those millimetres are not the maker's drawing.
    """

    findings: list[Finding] = []
    seen: set[str] = set()
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id in seen:
                continue
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            sku = str(comp.properties.get("catalog") or comp.properties.get("part_number") or "").strip()
            if not sku:
                continue
            fp = effective_footprint(device, comp)
            if str(fp.dim_source or "") == "catalog":
                continue
            seen.add(comp.id)
            mfr = str(comp.properties.get("manufacturer") or "").strip()
            label = " ".join(bit for bit in (mfr, sku) if bit)
            findings.append(
                Finding(
                    "catalog_missing_dimensions",
                    "info",
                    f"{comp.id} catalog {label} has no published width/height; enclosure sizing is using the generic symbol",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                    extra={"library_id": comp.library_id, "catalog": sku},
                )
            )
    return findings


def _eval_amp_quantity(match: re.Match[str], prefix: str = "") -> float | None:
    """Evaluate a matched quantity token; reject zero denominators and improper slash pairs."""

    groups = match.groupdict()
    try:
        m_whole = groups.get(f"{prefix}m_whole")
        if m_whole is not None:
            m_num = groups[f"{prefix}m_num"]
            m_den = groups[f"{prefix}m_den"]
            if not (m_num.isdigit() and m_den.isdigit()):
                return None
            num, den = int(m_num), int(m_den)
            if den == 0 or num >= den:
                return None
            val = int(m_whole) + num / den
        elif groups.get(f"{prefix}mv_whole") is not None:
            val = int(groups[f"{prefix}mv_whole"]) + _VULGAR_FRACTIONS[groups[f"{prefix}mv_frac"]]
        elif groups.get(f"{prefix}f_num") is not None:
            f_num = groups[f"{prefix}f_num"]
            f_den = groups[f"{prefix}f_den"]
            if not (f_num.isdigit() and f_den.isdigit()):
                return None
            num, den = int(f_num), int(f_den)
            if den == 0 or num >= den:
                return None
            val = num / den
        elif groups.get(f"{prefix}v_frac") is not None:
            val = _VULGAR_FRACTIONS[groups[f"{prefix}v_frac"]]
        elif groups.get(f"{prefix}dec") is not None:
            raw = groups[f"{prefix}dec"]
            if "," in raw:
                if not _AMP_THOUSANDS_RE.fullmatch(raw):
                    return None
                val = float(raw.replace(",", ""))
            else:
                if not _AMP_PLAIN_DEC_RE.fullmatch(raw):
                    return None
                val = float(raw)
        else:
            return None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def _scale_amp_unit(val: float, unit: str | None) -> float | None:
    if unit is None:
        return val
    token = unit.lower()
    if token == "a":
        return val
    if token == "ma":
        return val / 1000.0
    return None


def _has_unary_minus(text: str, start: int) -> bool:
    """True when ``text[start]`` is preceded directly by a unary minus rather than a range dash."""

    if start <= 0 or text[start - 1] not in {"-", "\u2212"}:
        return False
    if start == 1:
        return True
    before = text[start - 2]
    return before.isspace() or before in "([:=,;@"


def _preceded_by_numeric_slash(text: str, start: int) -> bool:
    """True when ``text[start]`` follows a numeric slash, even across horizontal spaces."""

    idx = start - 1
    while idx >= 0 and text[idx] in " \t\u00a0":
        idx -= 1
    if idx < 0 or text[idx] != "/":
        return False
    idx -= 1
    while idx >= 0 and text[idx] in " \t\u00a0":
        idx -= 1
    return idx >= 0 and (text[idx].isdigit() or text[idx] in _VULGAR_FRACTIONS)


def _range_is_mixed_fraction(match: re.Match[str]) -> bool:
    """True when a range match actually split a single mixed fraction such as ``1-1/2 A``."""

    groups = match.groupdict()
    if groups.get("lo_unit") is not None:
        return False
    lo_dec = groups.get("lo_dec")
    if lo_dec is None or not lo_dec.isdigit() or int(lo_dec) < 1:
        return False
    return groups.get("hi_f_num") is not None or groups.get("hi_v_frac") is not None


def parse_amps(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("\u2044", "/")
    pos = 0
    matched_unit_token = False
    while pos < len(normalized):
        match = _AMP_RE.search(normalized, pos)
        if not match:
            break
        start = match.start()
        if _preceded_by_numeric_slash(normalized, start):
            pos = start + 1
            continue
        unit = match.group("unit").lower()
        if unit == "ka":
            matched_unit_token = True
            pos = match.end()
            continue
        if _has_unary_minus(normalized, start):
            return None
        qty = _eval_amp_quantity(match)
        if qty is None:
            return None
        return _scale_amp_unit(qty, unit)
    if matched_unit_token:
        return None
    bare = _AMP_BARE_RE.fullmatch(normalized)
    if bare:
        return _eval_amp_quantity(bare)
    return None


def parse_amp_range(value: Any) -> tuple[float, float] | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("\u2044", "/")
    pos = 0
    while pos < len(normalized):
        match = _RANGE_RE.search(normalized, pos)
        if not match:
            break
        start = match.start()
        if _preceded_by_numeric_slash(normalized, start):
            pos = start + 1
            continue
        if start > 0 and normalized[start - 1] in {"-", "\u2010", "\u2011", "\u2013", "\u2212"}:
            return None
        lo_unit = match.group("lo_unit")
        hi_unit = match.group("hi_unit")
        if (lo_unit and lo_unit.lower() == "ka") or hi_unit.lower() == "ka":
            pos = match.end()
            continue
        low_qty = _eval_amp_quantity(match, "lo_")
        high_qty = _eval_amp_quantity(match, "hi_")
        if low_qty is None or high_qty is None:
            return None
        if _range_is_mixed_fraction(match):
            pos = match.end()
            continue
        low = _scale_amp_unit(low_qty, lo_unit or hi_unit)
        high = _scale_amp_unit(high_qty, hi_unit)
        if low is None or high is None:
            return None
        if high < low:
            low, high = high, low
        return (low, high)
    bare = _RANGE_BARE_RE.fullmatch(normalized)
    if not bare:
        return None
    low_qty = _eval_amp_quantity(bare, "lo_")
    high_qty = _eval_amp_quantity(bare, "hi_")
    if low_qty is None or high_qty is None or _range_is_mixed_fraction(bare):
        return None
    if high_qty < low_qty:
        low_qty, high_qty = high_qty, low_qty
    return (low_qty, high_qty)


def parse_volts(value: Any) -> tuple[float, str] | None:
    text = str(value or "").strip()
    if not text:
        return None
    match = _VOLT_RE.search(text.replace(" ", ""))
    if not match:
        return None
    kind = (match.group(2) or "").lower()
    return (float(match.group(1)), kind)


def gauge_ampacity(gauge: str) -> float | None:
    text = str(gauge or "").strip()
    if not text:
        return None
    mm = _mm2_ampacity(text, clamp_out_of_range=True)
    if mm is not None:
        return mm
    awg = _AWG_RE.match(text)
    return _AWG_AMPACITY.get(int(awg.group(1))) if awg else None


def _device_amps(device: Device | None, comp: Component) -> float | None:
    props = _merged_props(device, comp)
    for key in ("In", "Ie", "Ith", "current", "Iout", "Ir", "FLA", "fla"):
        amps = parse_amps(props.get(key))
        if amps is not None:
            return amps
    return None


def _is_protection(device: Device | None) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lid = device.library_id.lower()
    return (
        cat.startswith("protection.breaker")
        or cat.startswith("protection.fuse")
        or cat.startswith("protection.mpcb")
        or "fuse" in lid
        or "breaker" in lid
        or "mcb" in lid
        or "mccb" in lid
        or "mpcb" in lid
    )


def _load_pins(device: Device) -> set[str]:
    pins = list(device.pins)
    if not pins:
        return set()
    bottoms = {p.id for p in pins if p.side == "bottom"}
    if bottoms:
        return bottoms
    even = {p.id for p in pins if p.id.isdigit() and int(p.id) % 2 == 0}
    if even:
        return even
    if len(pins) == 2:
        return {pins[-1].id}
    return {p.id for p in pins}


def _adjacency(sheet: Sheet) -> dict[str, list[tuple[str, Wire]]]:
    graph: dict[str, list[tuple[str, Wire]]] = {}
    for wire in sheet.wires:
        try:
            a_ref, a_pin = parse_pin_ref(wire.frm)
            b_ref, b_pin = parse_pin_ref(wire.to)
        except ValueError:
            continue
        graph.setdefault(f"{a_ref}.{a_pin}", []).append((f"{b_ref}.{b_pin}", wire))
        graph.setdefault(f"{b_ref}.{b_pin}", []).append((f"{a_ref}.{a_pin}", wire))
    return graph


def _adjacency_for_sheet(
    sheet: Sheet, adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] | None
) -> dict[str, list[tuple[str, Wire]]]:
    if adj_by_sheet is None:
        return _adjacency(sheet)
    graph = adj_by_sheet.get(id(sheet))
    if graph is None:
        graph = _adjacency(sheet)
        adj_by_sheet[id(sheet)] = graph
    return graph


def _extract_temp_c(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = int(value)
        return num if num in {60, 75} and float(value) == float(num) else None
    text = str(value).strip()
    if not text:
        return None
    match = _PROP_TEMP_FULL_RE.fullmatch(text)
    if match:
        return int(match.group(1))
    found = [int(val) for val in _EXPLICIT_TEMP_C_RE.findall(text)]
    return max(found) if found else None


def _temp_from_props(props: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        temp = _extract_temp_c(props.get(key))
        if temp is not None:
            return temp
    return None


def _protection_temp_c(
    project: Project,
    comp: Component,
    device: Device | None,
    rating: float,
    *,
    larger_than_1_awg: bool = False,
) -> int:
    """Equipment termination temperature column per NEC 110.14(C)(1).

    Never uses wire insulation text (``wire.wire_type``) to choose 75 C.
    Explicit equipment termination markings on the protecting device take
    precedence, followed by project-level equipment termination markings
    (``termination_c`` / ``terminal_temp_c``). When unmarked, circuits rated
    over 100 A or conductors larger than 1 AWG use 75 C per 110.14(C)(1)(b);
    circuits rated 100 A or less with 14-1 AWG conductors use 60 C per
    110.14(C)(1)(a).
    """

    comp_temp = _temp_from_props(_merged_props(device, comp), _OCPD_TEMP_KEYS)
    if comp_temp is not None:
        return comp_temp
    proj_temp = _temp_from_props(getattr(project, "properties", None) or {}, _PROJECT_TEMP_KEYS)
    if proj_temp is not None:
        return proj_temp
    return 75 if (rating > 100.0 or larger_than_1_awg) else 60


def _mm2_ampacity(text: str, *, clamp_out_of_range: bool = False) -> float | None:
    compact = text.replace("²", "2").replace("^2", "2")
    mm = _MM2_RE.match(compact.replace(" ", ""))
    if mm:
        size = float(mm.group(1))
        if size in _MM2_AMPACITY:
            return _MM2_AMPACITY[size]
        if clamp_out_of_range or 0.5 <= size <= 25.0:
            return _MM2_AMPACITY[min(_MM2_AMPACITY, key=lambda item: abs(item - size))]
        return None
    if "." in text and _NUM_RE.fullmatch(text):
        return _MM2_AMPACITY.get(float(text))
    return None


def _valid_copper_suffix(tail: str | None) -> bool:
    if not tail:
        return True
    tokens = [tok for tok in re.split(r"[\s/,]+", tail.strip()) if tok]
    return all(tok.upper() in _NEC_COPPER_SUFFIX_TOKENS for tok in tokens)


def _parse_nec_gauge(text: str) -> tuple[str, str | None, bool] | None:
    """Parse an AWG/kcmil copper gauge into ``(canonical_gauge, awg_key, larger_than_1_awg)``."""

    raw = str(text or "").strip()
    kcmil = _KCMIL_RE.match(raw)
    if kcmil and _valid_copper_suffix(kcmil.group(2)):
        return (f"{kcmil.group(1)} kcmil", None, True)
    aught = _AUGHT_RE.match(raw)
    if aught and _valid_copper_suffix(aught.group(2)):
        norm = {"0": "1/0", "00": "2/0", "000": "3/0", "0000": "4/0"}.get(aught.group(1), aught.group(1))
        return (f"{norm} AWG", None, True)
    awg = _NEC_AWG_RE.match(raw)
    if awg and _valid_copper_suffix(awg.group(2)):
        key = str(int(awg.group(1)))
        return (f"{key} AWG", key, False)
    return None


def _next_standard_ocpd_800(amp: float) -> float:
    """NEC 240.4(B) next standard OCPD rating up to 800 A per NEC 240.6(A)."""

    if amp > 800.0 + 1e-9:
        return amp
    for std in _NEC_240_6_A_UP_TO_800:
        if std >= amp - 1e-9:
            return std
    return amp


def _protection_wire_limit(
    project: Project, comp: Component, device: Device | None, rating: float, gauge: str
) -> float | None:
    """Allowed OCPD rating for ``gauge`` under NEC 310.16, 110.14(C)(1), 240.4(B), and 240.4(D)."""

    from panelcad.core.motor_sizing import ampacity_of

    mm_cap = _mm2_ampacity(gauge)
    if mm_cap is not None:
        return mm_cap
    parsed = _parse_nec_gauge(gauge)
    if parsed is None:
        return None
    canonical, awg_key, over_1 = parsed
    if awg_key in {"18", "16"}:
        return _NEC_240_4_D_LIMITS[awg_key]
    temp_c = _protection_temp_c(project, comp, device, rating, larger_than_1_awg=over_1)
    amp = ampacity_of(canonical, table="nec_310_16", temp_c=temp_c)
    if amp is None:
        return None
    if awg_key is not None and awg_key in _NEC_240_4_D_LIMITS:
        return min(amp, _NEC_240_4_D_LIMITS[awg_key])
    return _next_standard_ocpd_800(amp)


def _control_tap_limit(
    project: Project, comp: Component, device: Device | None, rating: float, gauge: str
) -> float | None:
    """NEC Table 430.72(B) Column C (beyond enclosure / default) limit for motor control taps."""

    from panelcad.core.motor_sizing import _TABLE_430_72

    mm_cap = _mm2_ampacity(gauge)
    if mm_cap is not None:
        return mm_cap
    parsed = _parse_nec_gauge(gauge)
    if parsed is None:
        return None
    _canonical, awg_key, _over_1 = parsed
    if awg_key is not None and awg_key.isdigit():
        row = _TABLE_430_72.get(int(awg_key))
        if row is not None and row[2] is not None:
            return float(row[2])
    return _protection_wire_limit(project, comp, device, rating, gauge)


def _pair_partner(
    pin_id: str, pin_ids: set[str], pairs: Iterable[tuple[str, str]]
) -> str | None:
    for a, b in pairs:
        if a in pin_ids and b in pin_ids:
            if pin_id == a:
                return b
            if pin_id == b:
                return a
    return None


def _is_power_contactor(device: Device | None) -> bool:
    return device is not None and (
        is_power_pole_device(device)
        or (
            (device.category or "").lower().startswith("switching.contactor")
            and not is_coil_only_device(device)
            and symbol_role(device) != "contact"
        )
    )


def _power_pole_partner(device: Device | None, pin_id: str) -> str | None:
    """Matching opposite pole pin for pass-through power devices (never crosses poles or OCPDs)."""

    if device is None or _is_protection(device):
        return None
    pin_ids = {p.id for p in device.pins}
    if pin_id not in pin_ids:
        return None
    cat = (device.category or "").lower()
    if symbol_role(device) == "terminal" or cat in {"connection.terminal", "connection.node"}:
        if len(device.pins) == 2:
            a, b = device.pins[0].id, device.pins[1].id
            return b if pin_id == a else a
        return _pair_partner(pin_id, pin_ids, (("A", "B"), *_POWER_POLE_PAIRS))
    is_ol = _is_overload(device)
    is_disc = cat.startswith("protection.disconnect") or "disconnect" in device.library_id.lower()
    if not (is_disc or _is_power_contactor(device) or is_ol):
        return None
    pairs = (
        (*_POWER_POLE_PAIRS, *_NEMA_OL_POLE_PAIRS)
        if (is_ol and "T1" in pin_ids and "2" in pin_ids and "L1" not in pin_ids and "1" not in pin_ids)
        else _POWER_POLE_PAIRS
    )
    return _pair_partner(pin_id, pin_ids, pairs)


def _is_motor_component(device: Device | None, comp: Component | None) -> bool:
    return comp is not None and (
        is_motor_library(comp.library_id)
        or str((comp.properties or {}).get("role") or "").strip().lower() == "motor"
        or (device is not None and (device.category or "").lower().startswith("load.motor"))
    )


def _is_soft_starter(device: Device | None, comp: Component | None) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lid = ((comp.library_id if comp is not None else "") or device.library_id or "").lower()
    return "softstarter" in cat or "softstarter" in lid


def _edges_on_simple_st_paths(
    edges: list[tuple[str, str, str | None]],
    sources: set[str],
    targets: set[str],
) -> set[str]:
    """Return wire IDs that lie on at least one simple path from ``sources`` to ``targets``.

    An edge lies on a simple S-T path iff it shares a biconnected component with
    the virtual (S, T) edge in the graph augmented with virtual source/sink nodes.
    """

    if not sources or not targets or not edges:
        return set()
    src_node = "__NEC_SRC__"
    tgt_node = "__NEC_TGT__"
    adj: dict[str, list[tuple[str, int]]] = {}
    edge_wire: dict[int, str | None] = {}
    next_eid = 0

    def _add(u: str, v: str, wid: str | None) -> int:
        nonlocal next_eid
        eid = next_eid
        next_eid += 1
        adj.setdefault(u, []).append((v, eid))
        adj.setdefault(v, []).append((u, eid))
        edge_wire[eid] = wid
        return eid

    for u, v, wid in edges:
        if u != v:
            _add(u, v, wid)
    for s in sources:
        _add(src_node, s, None)
    for t in targets:
        _add(tgt_node, t, None)
    virtual_eid = _add(src_node, tgt_node, None)

    disc: dict[str, int] = {src_node: 0}
    low: dict[str, int] = {src_node: 0}
    timer = 1
    edge_stack: list[int] = []
    # Iterative Tarjan biconnected components: (node, parent_eid, next_neighbor_idx)
    frames: list[list[Any]] = [[src_node, -1, 0]]
    result: set[str] = set()

    while frames:
        frame = frames[-1]
        u: str = frame[0]
        p_eid: int = frame[1]
        idx: int = frame[2]
        nbrs = adj.get(u, ())
        if idx < len(nbrs):
            v, eid = nbrs[idx]
            frame[2] = idx + 1
            if eid == p_eid:
                continue
            if v not in disc:
                edge_stack.append(eid)
                disc[v] = low[v] = timer
                timer += 1
                frames.append([v, eid, 0])
            elif disc[v] < disc[u]:
                edge_stack.append(eid)
                if disc[v] < low[u]:
                    low[u] = disc[v]
        else:
            frames.pop()
            if frames:
                parent_u: str = frames[-1][0]
                if low[u] < low[parent_u]:
                    low[parent_u] = low[u]
                if low[u] >= disc[parent_u]:
                    bcc: list[int] = []
                    while edge_stack:
                        top = edge_stack.pop()
                        bcc.append(top)
                        if top == p_eid:
                            break
                    if virtual_eid in bcc:
                        for eid in bcc:
                            wid = edge_wire.get(eid)
                            if wid is not None:
                                result.add(wid)
    return result


def _is_control_tap_wire(
    wire: Wire,
    cmap: dict[str, Component],
    catalog: Catalog,
) -> bool:
    """True when a wire taps onto a motor-control coil, operator, relay, or aux contact."""

    for raw in (wire.frm, wire.to):
        try:
            ref, pin = parse_pin_ref(raw)
        except ValueError:
            continue
        comp = cmap.get(ref)
        if comp is None:
            continue
        dev = _device(catalog, comp)
        if dev is None:
            continue
        if pin.upper() in {"A1", "A2"} or is_coil_control_pin(comp.library_id, pin):
            return True
        cat = (dev.category or "").lower()
        if symbol_role(dev) in {"coil", "contact"} or cat.startswith(
            ("operator.", "switching.relay", "switching.aux", "control.")
        ):
            return True
    return False


def _drive_motor_targets(
    sheet: Sheet,
    graph: dict[str, list[tuple[str, Wire]]],
    cmap: dict[str, Component],
    catalog: Catalog,
) -> tuple[set[str], set[str]]:
    """Return ``(drive_ids_feeding_motor, soft_starter_motor_ids)`` on ``sheet``."""

    from collections import deque

    feeding_drives: set[str] = set()
    ss_motors: set[str] = set()
    for comp in sheet.components:
        dev = _device(catalog, comp)
        if dev is None:
            continue
        is_vfd = _is_vfd_drive(dev, comp)
        is_ss = _is_soft_starter(dev, comp)
        if not (is_vfd or is_ss):
            continue
        out_pins = [
            p.id
            for p in dev.pins
            if p.id.upper() in _DRIVE_MOTOR_PINS
            or (p.side == "bottom" and p.electrical == "power")
        ]
        if not out_pins:
            continue
        seen = {f"{comp.id}.{p.id}" for p in dev.pins}
        q = deque(f"{comp.id}.{pid}" for pid in out_pins)
        while q:
            tok = q.popleft()
            for nxt, _w in graph.get(tok, ()):
                if nxt in seen:
                    continue
                seen.add(nxt)
                try:
                    nref, npin = parse_pin_ref(nxt)
                except ValueError:
                    continue
                oc = cmap.get(nref)
                od = _device(catalog, oc) if oc is not None else None
                if _is_motor_component(od, oc):
                    feeding_drives.add(comp.id)
                    if is_ss:
                        ss_motors.add(nref)
                    continue
                q.append(nxt)
                partner = _power_pole_partner(od, npin)
                if partner is not None:
                    opp = f"{nref}.{partner}"
                    if opp not in seen:
                        seen.add(opp)
                        q.append(opp)
    return feeding_drives, ss_motors


def _protection_over_downstream(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] | None = None,
) -> list[Finding]:
    from collections import deque

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        graph = _adjacency_for_sheet(sheet, adj_by_sheet)
        cmap = (comp_by_id.get(id(sheet)) if comp_by_id is not None else None) or {
            c.id: c for c in sheet.components
        }
        feeding_drives, ss_motors = _drive_motor_targets(sheet, graph, cmap, catalog)
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or not _is_protection(device):
                continue
            rating = _device_amps(device, comp)
            if rating is None:
                continue
            ocpd_pins = {f"{comp.id}.{p.id}" for p in device.pins}
            start_pins = {f"{comp.id}.{p}" for p in _load_pins(device)}
            reached_wires: dict[str, Wire] = {}

            # Layer 0: pins and wires reachable from OCPD load pins before crossing an OL pole.
            l0_seen: set[str] = set(ocpd_pins)
            l0_q: deque[str] = deque(start_pins)
            l0_edges: list[tuple[str, str, str | None]] = []
            l0_edge_keys: set[tuple[str, str, str | None]] = set()
            ol_bridges: list[tuple[str, str]] = []
            l0_direct_goals: set[str] = set()

            def _add_edge(
                elist: list[tuple[str, str, str | None]],
                ekeys: set[tuple[str, str, str | None]],
                u: str,
                v: str,
                wid: str | None,
            ) -> None:
                key = (u, v, wid) if u <= v else (v, u, wid)
                if key not in ekeys:
                    ekeys.add(key)
                    elist.append((u, v, wid))

            while l0_q:
                token = l0_q.popleft()
                for nxt, wire in graph.get(token, []):
                    if nxt in ocpd_pins:
                        continue
                    reached_wires.setdefault(wire.id, wire)
                    _add_edge(l0_edges, l0_edge_keys, token, nxt, wire.id)
                    try:
                        nref, npin = parse_pin_ref(nxt)
                    except ValueError:
                        continue
                    if nref == comp.id:
                        continue
                    other_comp = cmap.get(nref)
                    other = _device(catalog, other_comp) if other_comp is not None else None
                    if nref in feeding_drives and other is not None and npin in _drive_line_pins(other):
                        l0_direct_goals.add(nxt)
                    if _is_motor_component(other, other_comp) and (
                        _is_mpcb(device) or nref in ss_motors
                    ):
                        l0_direct_goals.add(nxt)
                    if nxt not in l0_seen:
                        l0_seen.add(nxt)
                        l0_q.append(nxt)
                    partner = _power_pole_partner(other, npin)
                    if partner is not None:
                        opp = f"{nref}.{partner}"
                        if _is_overload(other):
                            ol_bridges.append((nxt, opp))
                        else:
                            _add_edge(l0_edges, l0_edge_keys, nxt, opp, None)
                            if opp not in l0_seen:
                                l0_seen.add(opp)
                                l0_q.append(opp)

            # Layer 1: pins and wires reachable from OL load-side pins to motors.
            ol_starts = {ol_out for _ol_in, ol_out in ol_bridges}
            l1_seen: set[str] = set(ocpd_pins) | set(ol_starts)
            l1_q: deque[str] = deque(ol_starts)
            l1_edges: list[tuple[str, str, str | None]] = []
            l1_edge_keys: set[tuple[str, str, str | None]] = set()
            l1_motor_goals: set[str] = set()

            while l1_q:
                token = l1_q.popleft()
                for nxt, wire in graph.get(token, []):
                    if nxt in ocpd_pins:
                        continue
                    reached_wires.setdefault(wire.id, wire)
                    _add_edge(l1_edges, l1_edge_keys, token, nxt, wire.id)
                    try:
                        nref, npin = parse_pin_ref(nxt)
                    except ValueError:
                        continue
                    if nref == comp.id:
                        continue
                    other_comp = cmap.get(nref)
                    other = _device(catalog, other_comp) if other_comp is not None else None
                    if _is_motor_component(other, other_comp):
                        l1_motor_goals.add(nxt)
                    if nxt not in l1_seen:
                        l1_seen.add(nxt)
                        l1_q.append(nxt)
                    partner = _power_pole_partner(other, npin)
                    if partner is not None and not _is_overload(other):
                        opp = f"{nref}.{partner}"
                        _add_edge(l1_edges, l1_edge_keys, nxt, opp, None)
                        if opp not in l1_seen:
                            l1_seen.add(opp)
                            l1_q.append(opp)

            # Determine which OL exits can reach a motor in Layer 1.
            l1_adj_nodes: dict[str, list[str]] = {}
            for u, v, _wid in l1_edges:
                l1_adj_nodes.setdefault(u, []).append(v)
                l1_adj_nodes.setdefault(v, []).append(u)
            l1_can_reach_motor: set[str] = set(l1_motor_goals)
            mq: deque[str] = deque(l1_motor_goals)
            while mq:
                node = mq.popleft()
                for prev in l1_adj_nodes.get(node, ()):
                    if prev not in l1_can_reach_motor:
                        l1_can_reach_motor.add(prev)
                        mq.append(prev)
            active_bridges = [
                (ol_in, ol_out) for ol_in, ol_out in ol_bridges if ol_out in l1_can_reach_motor
            ]
            l0_goals = l0_direct_goals | {ol_in for ol_in, _ol_out in active_bridges}
            active_ol_outs = {ol_out for _ol_in, ol_out in active_bridges}

            motor_wires = _edges_on_simple_st_paths(l0_edges, start_pins, l0_goals)
            motor_wires |= _edges_on_simple_st_paths(l1_edges, active_ol_outs, l1_motor_goals)
            has_motor_branch = bool(motor_wires)

            for wire in reached_wires.values():
                if wire.id in motor_wires:
                    continue
                gauge_text = str(wire.gauge or "").strip()
                if not gauge_text:
                    continue
                is_ctrl_tap = has_motor_branch and _is_control_tap_wire(wire, cmap, catalog)
                if is_ctrl_tap:
                    cap = _control_tap_limit(project, comp, device, rating, gauge_text)
                else:
                    cap = _protection_wire_limit(project, comp, device, rating, gauge_text)
                if cap is None:
                    sev: Severity = "info"
                    msg = f"{comp.id} ({rating:g} A): wire {wire.id} ({gauge_text}) not evaluated (unknown wire size)"
                elif rating > cap + 0.05:
                    sev = "warning"
                    if is_ctrl_tap:
                        msg = (
                            f"{comp.id} ({rating:g} A) exceeds the {cap:g} A "
                            f"NEC 430.72(B) control-tap limit for {wire.id} ({gauge_text})"
                        )
                    else:
                        msg = f"{comp.id} ({rating:g} A) exceeds the {cap:g} A limit for {wire.id} ({gauge_text})"
                else:
                    continue
                x, y = _wire_xy(sheet, catalog, wire, comp_map=cmap)
                findings.append(
                    Finding("protection_over_downstream", sev, msg, sheet=sheet.id, ref=comp.id, target=wire.id, x=x, y=y)
                )
    return findings


def _is_vfd_drive(device: Device | None, comp: Component) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lid = (comp.library_id or device.library_id or "").lower()
    return "softstarter" not in cat and "softstarter" not in lid and (
        cat.startswith("drive.") or ".drives." in lid or "vfd" in lid
    )


def _is_estop_component(device: Device | None, comp: Component) -> bool:
    cat = (device.category or "").lower() if device is not None else ""
    lid = (comp.library_id or "").lower()
    role = str((comp.properties or {}).get("role") or "").strip().lower()
    tags = {str(t).lower() for t in (device.tags or ())} if device is not None else set()
    return cat == "operator.estop" or "estop" in lid or "e_stop" in lid or role == "estop" or "estop" in tags


def _is_safety_relay_device(device: Device | None, comp: Component) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lid = (comp.library_id or device.library_id or "").lower()
    tags = {str(t).lower() for t in (device.tags or ())}
    return cat.startswith("switching.safety") or (
        ("relay" in cat or ".relays." in lid) and ("safety" in lid or "safety" in tags)
    )


def _is_supply_device(device: Device | None) -> bool:
    return device is not None and (device.category or "").lower().startswith(
        ("power.supply", "power.transformer")
    )


def _is_offpage_comp(device: Device | None, comp: Component | None) -> bool:
    cat = (device.category or "").lower() if device is not None else ""
    lid = (comp.library_id or "").lower() if comp is not None else ""
    return "offpage" in cat or "offpage" in lid


def _drive_line_pins(device: Device) -> set[str]:
    return {
        p.id
        for p in device.pins
        if p.id.upper() in _DRIVE_LINE_PINS
        or (p.side == "top" and p.electrical == "power" and p.id.upper() not in {"PE", "GND", "E"})
    }


def _drive_run_input_pins(device: Device) -> set[str]:
    line = _drive_line_pins(device)
    sto = sto_pins_for_device(device)
    sto_all = ({*sto[0], sto[1]} - {None}) if sto is not None else set()
    return {
        p.id
        for p in device.pins
        if p.id not in line
        and p.id not in sto_all
        and p.id.upper() not in _DRIVE_MOTOR_PINS
        and p.id.upper() not in _DRIVE_NON_RUN_PINS
        and not (p.side == "bottom" and p.electrical == "power")
        and p.electrical != "output"
        and (p.electrical == "input" or p.side in {"left", "right"})
    }


def _control_pass_through_pins(device: Device | None, pin_id: str) -> list[str]:
    """Opposite pin(s) a control-circuit series trace may cross through."""

    if device is None or _is_supply_device(device):
        return []
    pin_ids = {p.id for p in device.pins}
    if pin_id not in pin_ids:
        return []
    cat = (device.category or "").lower()
    if cat.startswith("operator.selector"):
        left = [p.id for p in device.pins if p.side == "left"]
        right = [p.id for p in device.pins if p.side == "right"]
        if len(left) == 1 and right:
            return right if pin_id == left[0] else (left if pin_id in right else [])
    is_term = symbol_role(device) == "terminal" or cat in {"connection.terminal", "connection.node"}
    is_switch = (
        cat.startswith("operator.") and not cat.startswith(("operator.light", "operator.horn"))
    ) or symbol_role(device) == "contact"
    if not (is_term or is_switch):
        return []
    if len(device.pins) == 2:
        a, b = device.pins[0].id, device.pins[1].id
        return [b if pin_id == a else a]
    if is_switch:
        partner = _pair_partner(pin_id, pin_ids, _CONTROL_CONTACT_PAIRS)
        return [partner] if partner is not None else []
    return []


def _upstream_load_to_line_partner(device: Device | None, pin_id: str) -> tuple[str | None, bool]:
    """Return ``(line_partner, is_contactor_load_side)`` when walking upstream from load to line.

    Only crosses from a LOAD pin to its matching LINE pin (never enters a parallel
    branch on its line side). Feed-through terminals pass through symmetrically.
    """

    if device is None:
        return (None, False)
    pin_ids = {p.id for p in device.pins}
    if pin_id not in pin_ids:
        return (None, False)
    cat = (device.category or "").lower()
    if symbol_role(device) == "terminal" or cat in {"connection.terminal", "connection.node"}:
        if len(device.pins) == 2:
            a, b = device.pins[0].id, device.pins[1].id
            return (b if pin_id == a else a, False)
        return (_pair_partner(pin_id, pin_ids, (("A", "B"), *_POWER_POLE_PAIRS)), False)
    is_cont = _is_power_contactor(device)
    is_ol = _is_overload(device)
    is_prot = _is_protection(device)
    is_disc = cat.startswith("protection.disconnect") or "disconnect" in device.library_id.lower()
    if not (is_cont or is_ol or is_prot or is_disc):
        return (None, False)
    pairs = (
        (*_POWER_POLE_PAIRS, *_NEMA_OL_POLE_PAIRS)
        if (is_ol and "T1" in pin_ids and "2" in pin_ids and "L1" not in pin_ids and "1" not in pin_ids)
        else _POWER_POLE_PAIRS
    )
    # In each (line_pin, load_pin) pair, moving upstream requires arriving at load_pin.
    for line_pin, load_pin in pairs:
        if line_pin in pin_ids and load_pin in pin_ids and pin_id == load_pin:
            return (line_pin, is_cont)
    return (None, False)


def _vfd_estop_not_safety_rated(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] | None = None,
) -> list[Finding]:
    """Flag a VFD whose E-stop only drops the drive run/enable digital input.

    Not flagged when E-stop (or an E-stop-controlled safety relay) interrupts
    certified STO channels in series, or interrupts in series the coil of an
    upstream line contactor whose LOAD side feeds all used VFD line poles.
    """

    from collections import deque

    schem_sheets = [s for s in project.sheets if s.kind in SCHEMATIC_KINDS]
    if not schem_sheets:
        return []

    sheet_comps: dict[str, dict[str, Component]] = {}
    sheet_devs: dict[str, dict[str, Device | None]] = {}
    drives: list[tuple[Sheet, Component, Device]] = []
    for sheet in schem_sheets:
        cmap = (comp_by_id.get(id(sheet)) if comp_by_id is not None else None) or {
            c.id: c for c in sheet.components
        }
        sheet_comps[sheet.id] = cmap
        dmap = {c.id: _device(catalog, c) for c in sheet.components}
        sheet_devs[sheet.id] = dmap
        for comp in sheet.components:
            dev = dmap[comp.id]
            if dev is not None and _is_vfd_drive(dev, comp):
                drives.append((sheet, comp, dev))
    if not drives:
        return []

    PinNode = tuple[str, str, str]
    pin_graph: dict[PinNode, list[PinNode]] = {}
    rail_nodes: set[PinNode] = set()

    def _link(a: PinNode, b: PinNode) -> None:
        pin_graph.setdefault(a, []).append(b)
        pin_graph.setdefault(b, []).append(a)

    def _first_pin(sid: str, comp: Component) -> str:
        dev = sheet_devs.get(sid, {}).get(comp.id)
        return dev.pins[0].id if (dev is not None and dev.pins) else "A"

    def _wire_node(sheet: Sheet, raw: str, hot: str, ret: str) -> PinNode | None:
        if is_rail_ref(raw, hot, ret):
            node: PinNode = (sheet.id, "__RAIL__", str(raw).strip().upper())
            rail_nodes.add(node)
            return node
        try:
            ref, pin = parse_pin_ref(raw)
        except ValueError:
            return None
        return (sheet.id, ref, pin)

    offpages: list[tuple[Sheet, Component]] = []
    by_link: dict[str, list[tuple[Sheet, Component]]] = {}
    for sheet in schem_sheets:
        hot, ret = rail_names(sheet, project)
        for wire in sheet.wires:
            na = _wire_node(sheet, wire.frm, hot, ret)
            nb = _wire_node(sheet, wire.to, hot, ret)
            if na is not None and nb is not None:
                _link(na, nb)
        for comp in sheet.components:
            if _is_offpage_comp(sheet_devs[sheet.id].get(comp.id), comp):
                offpages.append((sheet, comp))
                link = str((comp.properties or {}).get("link") or "").strip()
                if link:
                    by_link.setdefault(link, []).append((sheet, comp))

    for members in by_link.values():
        for i, (sa, ca) in enumerate(members):
            pa = _first_pin(sa.id, ca)
            for sb, cb in members[i + 1 :]:
                _link((sa.id, ca.id, pa), (sb.id, cb.id, _first_pin(sb.id, cb)))
    for sa, ca in offpages:
        props = ca.properties or {}
        dest_sid = str(props.get("dest_sheet") or "").strip()
        dest_ref = str(props.get("dest_ref") or "").strip()
        cb = sheet_comps.get(dest_sid, {}).get(dest_ref) if dest_sid and dest_ref else None
        if cb is not None:
            _link((sa.id, ca.id, _first_pin(sa.id, ca)), (dest_sid, cb.id, _first_pin(dest_sid, cb)))

    def _is_source_node(node: PinNode) -> bool:
        if node in rail_nodes:
            return True
        nsid, ncid, _npid = node
        return _is_supply_device(sheet_devs.get(nsid, {}).get(ncid))

    def _reachable(
        start_nodes: list[PinNode],
        *,
        blocked_comp: tuple[str, str] | None = None,
        allow_blocked_pins: set[PinNode] | None = None,
        open_estops: bool = False,
        open_safety_relays: set[str] | None = None,
        safety_relays: set[str] | None = None,
    ) -> set[PinNode]:
        visited: set[PinNode] = set(start_nodes)
        q: deque[PinNode] = deque(start_nodes)
        while q:
            node = q.popleft()
            for nxt in pin_graph.get(node, ()):
                nsid, ncid, npid = nxt
                if blocked_comp is not None and (nsid, ncid) == blocked_comp:
                    if not allow_blocked_pins or nxt not in allow_blocked_pins:
                        continue
                    visited.add(nxt)
                    continue
                if nxt in rail_nodes:
                    visited.add(nxt)
                    continue
                comp = sheet_comps.get(nsid, {}).get(ncid)
                dev = sheet_devs.get(nsid, {}).get(ncid)
                if _is_supply_device(dev):
                    visited.add(nxt)
                    continue
                is_es = comp is not None and _is_estop_component(dev, comp)
                is_sr_out = False
                if safety_relays and comp is not None and dev is not None:
                    fkey = family_key(comp, dev) or comp.id
                    if fkey in safety_relays and (
                        npid in _SAFETY_OUT_PINS or symbol_role(dev) == "contact"
                    ):
                        is_sr_out = True
                if open_estops and is_es:
                    visited.add(nxt)
                    continue
                if open_safety_relays and is_sr_out and comp is not None and dev is not None:
                    fkey = family_key(comp, dev) or comp.id
                    if fkey in open_safety_relays:
                        visited.add(nxt)
                        continue
                opps: list[str] = []
                if is_sr_out and dev is not None:
                    partner = _pair_partner(npid, {p.id for p in dev.pins}, _CONTROL_CONTACT_PAIRS)
                    if partner is not None:
                        opps = [partner]
                else:
                    opps = _control_pass_through_pins(dev, npid)
                if nxt not in visited:
                    visited.add(nxt)
                    cat = (dev.category or "").lower() if dev is not None else ""
                    if (
                        dev is None
                        or opps
                        or _is_offpage_comp(dev, comp)
                        or symbol_role(dev) in {"terminal", "contact"}
                        or cat in {"connection.terminal", "connection.node"}
                    ):
                        q.append(nxt)
                for opp in opps:
                    opp_node: PinNode = (nsid, ncid, opp)
                    if opp_node not in visited:
                        visited.add(opp_node)
                        q.append(opp_node)
        return visited

    def _trace_estop(
        start_nodes: list[PinNode],
        *,
        blocked_comp: tuple[str, str] | None = None,
    ) -> str | None:
        reached = _reachable(start_nodes, blocked_comp=blocked_comp, open_estops=True)
        for nsid, ncid, _npid in reached:
            if ncid == "__RAIL__":
                continue
            comp = sheet_comps.get(nsid, {}).get(ncid)
            dev = sheet_devs.get(nsid, {}).get(ncid)
            if comp is not None and _is_estop_component(dev, comp):
                return comp.id
        return None

    def _safety_relay_broken_by_estop(sheet_id: str, comp: Component, dev: Device) -> bool:
        pin_ids = {p.id for p in dev.pins}
        # Dual-channel safety relay input loops (e.g., S11-S12, S21-S22) or A1/A2 supply.
        pairs = [
            (a, b)
            for a, b in (("S11", "S12"), ("S21", "S22"), ("Y1", "Y2"))
            if a in pin_ids and b in pin_ids
        ]
        wired_pairs = [
            (a, b)
            for a, b in pairs
            if pin_graph.get((sheet_id, comp.id, a)) and pin_graph.get((sheet_id, comp.id, b))
        ]
        if wired_pairs:
            for a, b in wired_pairs:
                na: PinNode = (sheet_id, comp.id, a)
                nb: PinNode = (sheet_id, comp.id, b)
                closed = _reachable(
                    [na], blocked_comp=(sheet_id, comp.id), allow_blocked_pins={nb}, open_estops=False
                )
                opened = _reachable(
                    [na], blocked_comp=(sheet_id, comp.id), allow_blocked_pins={nb}, open_estops=True
                )
                if nb in closed and nb not in opened:
                    return True
            return False
        starts = [
            (sheet_id, comp.id, p.id)
            for p in dev.pins
            if p.id.upper() in _SAFETY_IN_PINS and pin_graph.get((sheet_id, comp.id, p.id))
        ]
        for start in starts:
            closed = _reachable([start], blocked_comp=(sheet_id, comp.id), open_estops=False)
            opened = _reachable([start], blocked_comp=(sheet_id, comp.id), open_estops=True)
            if any(_is_source_node(n) for n in closed) and not any(_is_source_node(n) for n in opened):
                return True
        return False

    def _coil_broken_in_series(
        csid: str,
        cid: str,
        *,
        safety_relays: set[str],
    ) -> bool:
        a1: PinNode = (csid, cid, "A1")
        a2: PinNode = (csid, cid, "A2")
        c_a1 = {
            n
            for n in _reachable(
                [a1],
                blocked_comp=(csid, cid),
                open_estops=False,
                safety_relays=safety_relays,
            )
            if _is_source_node(n)
        }
        c_a2 = {
            n
            for n in _reachable(
                [a2],
                blocked_comp=(csid, cid),
                open_estops=False,
                safety_relays=safety_relays,
            )
            if _is_source_node(n)
        }
        if not c_a1 or not c_a2:
            return False
        o_a1 = {
            n
            for n in _reachable(
                [a1],
                blocked_comp=(csid, cid),
                open_estops=True,
                open_safety_relays=safety_relays,
                safety_relays=safety_relays,
            )
            if _is_source_node(n)
        }
        o_a2 = {
            n
            for n in _reachable(
                [a2],
                blocked_comp=(csid, cid),
                open_estops=True,
                open_safety_relays=safety_relays,
                safety_relays=safety_relays,
            )
            if _is_source_node(n)
        }
        return (not o_a1) or (not o_a2)

    estop_safety_relays: set[str] = set()
    contactor_coils: dict[str, list[tuple[str, str]]] = {}
    for sheet in schem_sheets:
        for comp in sheet.components:
            dev = sheet_devs[sheet.id].get(comp.id)
            if dev is None:
                continue
            if _is_safety_relay_device(dev, comp):
                if _safety_relay_broken_by_estop(sheet.id, comp, dev):
                    estop_safety_relays.add(family_key(comp, dev) or comp.id)
            pin_ids = {p.id for p in dev.pins}
            if {"A1", "A2"} <= pin_ids and (
                is_coil_only_device(dev)
                or is_power_pole_device(dev)
                or is_coil_control_pin(comp.library_id, "A1")
            ):
                tag = family_key(comp, dev) or comp.id
                contactor_coils.setdefault(tag, []).append((sheet.id, comp.id))

    findings: list[Finding] = []
    for sheet, drive_comp, drive_dev in drives:
        sto = sto_pins_for_device(drive_dev)
        if sto is not None:
            sto_ch, sto_src = sto
            src_node: PinNode = (sheet.id, drive_comp.id, sto_src)
            sto_ok = True
            for ch in sto_ch:
                ch_node: PinNode = (sheet.id, drive_comp.id, ch)
                closed = _reachable(
                    [ch_node],
                    blocked_comp=(sheet.id, drive_comp.id),
                    allow_blocked_pins={src_node},
                    open_estops=False,
                    safety_relays=estop_safety_relays,
                )
                opened = _reachable(
                    [ch_node],
                    blocked_comp=(sheet.id, drive_comp.id),
                    allow_blocked_pins={src_node},
                    open_estops=True,
                    open_safety_relays=estop_safety_relays,
                    safety_relays=estop_safety_relays,
                )
                closed_fed = src_node in closed or any(_is_source_node(n) for n in closed)
                opened_fed = src_node in opened or any(_is_source_node(n) for n in opened)
                if not (closed_fed and not opened_fed):
                    sto_ok = False
                    break
            if sto_ok:
                continue

        graph = _adjacency_for_sheet(sheet, adj_by_sheet)
        cmap = sheet_comps[sheet.id]
        used_line_pins = [
            pid for pid in sorted(_drive_line_pins(drive_dev)) if graph.get(f"{drive_comp.id}.{pid}")
        ]
        upstream_contactors: set[str] | None = None
        for pid in used_line_pins:
            pin_contactors: set[str] = set()
            seen_pwr = {f"{drive_comp.id}.{p.id}" for p in drive_dev.pins}
            q_pwr = deque([f"{drive_comp.id}.{pid}"])
            while q_pwr:
                tok = q_pwr.popleft()
                for nxt, _wire in graph.get(tok, ()):
                    if nxt in seen_pwr:
                        continue
                    seen_pwr.add(nxt)
                    try:
                        nref, npin = parse_pin_ref(nxt)
                    except ValueError:
                        continue
                    other_comp = cmap.get(nref)
                    other_dev = sheet_devs[sheet.id].get(nref)
                    if other_comp is None or other_dev is None:
                        continue
                    line_partner, is_cont_load = _upstream_load_to_line_partner(other_dev, npin)
                    if is_cont_load:
                        pin_contactors.add(family_key(other_comp, other_dev) or other_comp.id)
                    # Continue walking wire junctions at this pin (e.g., tee on a bus),
                    # and cross upstream from load -> line only on pass-through devices.
                    q_pwr.append(nxt)
                    if line_partner is not None:
                        opp = f"{nref}.{line_partner}"
                        if opp not in seen_pwr:
                            seen_pwr.add(opp)
                            q_pwr.append(opp)
            upstream_contactors = (
                pin_contactors
                if upstream_contactors is None
                else (upstream_contactors & pin_contactors)
            )

        if upstream_contactors and any(
            _coil_broken_in_series(csid, cid, safety_relays=estop_safety_relays)
            for ctag in upstream_contactors
            for csid, cid in contactor_coils.get(ctag, ())
        ):
            continue

        run_pins = _drive_run_input_pins(drive_dev)
        if not run_pins:
            continue
        estop_id = _trace_estop(
            [(sheet.id, drive_comp.id, pid) for pid in sorted(run_pins)],
            blocked_comp=(sheet.id, drive_comp.id),
        )
        if estop_id is not None:
            findings.append(
                Finding(
                    "vfd_estop_not_safety_rated",
                    "warning",
                    (
                        f"{drive_comp.id} E-stop ({estop_id}) only drops the drive run input; "
                        "wire certified STO terminals or an upstream line contactor"
                    ),
                    sheet=sheet.id,
                    ref=drive_comp.id,
                    target=estop_id,
                    x=drive_comp.x,
                    y=drive_comp.y,
                )
            )
    return findings


def _is_overload(device: Device | None) -> bool:
    if device is None:
        return False
    if symbol_role(device) == "contact":
        return False
    cat = (device.category or "").lower()
    lid = device.library_id.lower()
    return cat.startswith("protection.overload") or "overload" in lid


def _is_mpcb(device: Device | None) -> bool:
    if device is None:
        return False
    cat = (device.category or "").lower()
    lid = device.library_id.lower()
    return cat.startswith("protection.mpcb") or "mpcb" in lid


def _is_adjustable_protection(device: Device | None) -> bool:
    """Thermal-adjustable devices: overload relays and motor protectors."""

    return _is_overload(device) or _is_mpcb(device)


def _amp_range_from_props(props: dict[str, Any]) -> tuple[float, float] | None:
    rng = parse_amp_range(props.get("range"))
    if rng:
        return rng
    low, high = props.get("amps_min"), props.get("amps_max")
    if low in (None, "") or high in (None, ""):
        return None
    try:
        amin, amax = float(low), float(high)
    except (TypeError, ValueError):
        return None
    if amax < amin:
        amin, amax = amax, amin
    return (amin, amax)


def _overload_setting(device: Device | None, comp: Component) -> float | None:
    props = _merged_props(device, comp)
    for key in ("setting", "Ir", "FLA", "fla", "In"):
        amps = parse_amps(props.get(key))
        if amps is not None:
            return amps
    return None


def _motor_fla(device: Device | None, comp: Component) -> float | None:
    props = _merged_props(device, comp)
    for key in ("FLA", "fla", "In", "Ie", "Iout", "current"):
        amps = parse_amps(props.get(key))
        if amps is not None:
            return amps
    return None


def _connected_refs(
    sheet: Sheet,
    start: str,
    *,
    adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] | None = None,
) -> set[str]:
    graph = _adjacency_for_sheet(sheet, adj_by_sheet)
    seen: set[str] = set()
    refs: set[str] = {start}
    queue = [key for key in graph if key.startswith(start + ".")]
    while queue:
        token = queue.pop()
        if token in seen:
            continue
        seen.add(token)
        try:
            refs.add(parse_pin_ref(token)[0])
        except ValueError:
            pass
        for nxt, _wire in graph.get(token, []):
            if nxt not in seen:
                queue.append(nxt)
    return refs


def _overload_outside_fla(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
    adj_by_sheet: dict[int, dict[str, list[tuple[str, Wire]]]] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        cmap = comp_by_id.get(id(sheet)) if comp_by_id is not None else None
        overloads: list[tuple[Component, Device]] = []
        motors: list[tuple[Component, Device]] = []
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None:
                continue
            if _is_adjustable_protection(device):
                overloads.append((comp, device))
            elif is_motor_library(comp.library_id) or (device.category or "").startswith("load.motor"):
                motors.append((comp, device))
        for ol, ol_dev in overloads:
            setting = _overload_setting(ol_dev, ol)
            props = _merged_props(ol_dev, ol)
            rng = _amp_range_from_props(props)
            named = str(ol.properties.get("motor") or "").strip()
            partners: list[tuple[Component, Device]] = []
            if named:
                if cmap is not None:
                    motor = cmap.get(named)
                    if motor is not None:
                        mdev = _device(catalog, motor)
                        if mdev is not None:
                            partners.append((motor, mdev))
                else:
                    try:
                        motor = sheet.component(named)
                        mdev = _device(catalog, motor)
                        if mdev is not None:
                            partners.append((motor, mdev))
                    except KeyError:
                        partners = []
            if not partners:
                connected = _connected_refs(sheet, ol.id, adj_by_sheet=adj_by_sheet)
                partners = [(m, d) for m, d in motors if m.id in connected]
            if not partners and len(motors) == 1:
                partners = list(motors)
            for motor, mdev in partners:
                ol_current = parse_amps(ol.properties.get("ol_fla"))
                fla = ol_current if ol_current is not None else _motor_fla(mdev, motor)
                if fla is None or setting is None:
                    continue
                low, high = fla * 0.9, fla * 1.25
                if rng:
                    low = max(low, rng[0])
                    high = min(high, rng[1] * 1.01)
                if setting + 1e-6 < low or setting - 1e-6 > high:
                    findings.append(
                        Finding(
                            "overload_outside_fla",
                            "warning",
                            f"{ol.id} setting {setting:g}A is outside motor {motor.id} FLA {fla:g}A",
                            sheet=sheet.id,
                            ref=ol.id,
                            target=motor.id,
                            x=ol.x,
                            y=ol.y,
                        )
                    )
            if setting is not None and rng and not partners:
                if setting + 1e-6 < rng[0] or setting - 1e-6 > rng[1]:
                    findings.append(
                        Finding(
                            "overload_outside_fla",
                            "warning",
                            f"{ol.id} setting {setting:g}A is outside overload range {rng[0]:g}–{rng[1]:g}A",
                            sheet=sheet.id,
                            ref=ol.id,
                            x=ol.x,
                            y=ol.y,
                        )
                    )
    return findings


def _hint_voltage(text: str) -> tuple[float, str] | None:
    parsed = parse_volts(text)
    if parsed:
        return parsed
    token = "".join(ch for ch in str(text).upper() if ch.isalnum())
    table = {
        "24VDC": (24.0, "dc"),
        "24VAC": (24.0, "ac"),
        "24V": (24.0, ""),
        "0VDC": (0.0, "dc"),
        "120VAC": (120.0, "ac"),
        "120V": (120.0, "ac"),
        "230VAC": (230.0, "ac"),
        "240VAC": (240.0, "ac"),
    }
    return table.get(token)


def _rail_voltage(sheet: Sheet, project: Project) -> tuple[float, str] | None:
    hot, ret = rail_names(sheet, project)
    for name in (hot, ret, f"{hot}/{ret}"):
        hint = _hint_voltage(name)
        if hint and hint[0] > 0:
            return hint
    return None


def _end_voltage(sheet: Sheet, project: Project, pin_ref: str, wire: Wire) -> tuple[float, str] | None:
    for raw in (wire.net, wire.label, wire.number):
        hint = _hint_voltage(str(raw or ""))
        if hint and hint[0] > 0:
            return hint
    if endpoint_is_rail(sheet, pin_ref, project):
        return _rail_voltage(sheet, project)
    return None


def _voltages_conflict(coil: tuple[float, str], circuit: tuple[float, str]) -> bool:
    if circuit[0] <= 0:
        return False
    if abs(coil[0] - circuit[0]) > 0.6:
        return True
    if coil[1] and circuit[1] and coil[1] != circuit[1]:
        return True
    return False


def _coil_voltage_mismatch(
    project: Project,
    catalog: Catalog,
    *,
    wires_by_ref: dict[int, dict[str, list[Wire]]] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None:
                continue
            role = symbol_role(device)
            if role not in {"coil", "parent"} and not is_coil_control_pin(comp.library_id, "A1"):
                continue
            props = _merged_props(device, comp)
            coil = parse_volts(props.get("coil") or props.get("voltage") or props.get("Un"))
            if coil is None:
                continue
            landed = _lands_on(sheet, comp.id, wires_by_ref=wires_by_ref)
            if not landed:
                continue
            circuit: tuple[float, str] | None = None
            for wire in landed:
                if role == "parent":
                    on_coil = False
                    for candidate in (wire.frm, wire.to):
                        try:
                            ccid, cpid = parse_pin_ref(candidate)
                        except ValueError:
                            continue
                        if ccid == comp.id and is_coil_control_pin(comp.library_id, cpid):
                            on_coil = True
                            break
                    if not on_coil:
                        continue
                for end in (wire.frm, wire.to):
                    try:
                        cid, _pid = parse_pin_ref(end)
                    except ValueError:
                        cid = ""
                    if cid == comp.id:
                        other = wire.to if str(wire.frm).upper().startswith(comp.id.upper() + ".") else wire.frm
                        circuit = _end_voltage(sheet, project, other, wire)
                    else:
                        circuit = _end_voltage(sheet, project, end, wire)
                    if circuit:
                        break
                if circuit:
                    break
            if circuit is None:
                continue
            if _voltages_conflict(coil, circuit):
                kind = (coil[1] or "").upper()
                findings.append(
                    Finding(
                        "coil_voltage_mismatch",
                        "warning",
                        f"{comp.id} coil {coil[0]:g}V{kind} does not match its control circuit "
                        f"({circuit[0]:g}V{(circuit[1] or '').upper()})",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _unwired_coils(
    project: Project,
    catalog: Catalog,
    *,
    coil_only_tags: dict[str, list[Component]] | None = None,
) -> list[Finding]:
    """A contactor coil with no wire on A1 or A2 is not a control circuit."""

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind not in {"schematic", "io"}:
            continue
        landed: set[str] = set()
        for wire in sheet.wires:
            landed.add(wire.frm)
            landed.add(wire.to)
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None:
                continue
            pins = {pin.id for pin in device.pins}
            cat = (device.category or "").lower()
            lib = (comp.library_id or "").lower()
            if cat == "load.brake" or "brake_coil" in lib:
                if "A1" in pins and "A2" in pins:
                    open_pins = [pin for pin in ("A1", "A2") if f"{comp.id}.{pin}" not in landed]
                    if open_pins:
                        findings.append(
                            Finding(
                                "unwired_coil",
                                "warning",
                                f"{comp.id} brake coil has no connection on {', '.join(open_pins)}",
                                sheet=sheet.id,
                                ref=comp.id,
                                target=",".join(open_pins),
                                x=comp.x,
                                y=comp.y,
                            )
                        )
                continue
            coil_pairs = [
                pair
                for pair in (("A1", "A2"), ("F_A1", "F_A2"), ("R_A1", "R_A2"))
                if pair[0] in pins and pair[1] in pins and is_coil_control_pin(comp.library_id, pair[0])
            ]
            if not coil_pairs:
                continue
            # The power-pole symbol still has A1/A2. The coil is the one on the ladder.
            if is_power_pole_device(device) and _coil_drawn_separately(
                project, catalog, comp, coil_only_tags=coil_only_tags
            ):
                continue
            for p1, p2 in coil_pairs:
                open_pins = [pin for pin in (p1, p2) if f"{comp.id}.{pin}" not in landed]
                if not open_pins:
                    continue
                findings.append(
                    Finding(
                        "unwired_coil",
                        "warning",
                        f"{comp.id} contactor coil has no connection on {', '.join(open_pins)}",
                        sheet=sheet.id,
                        ref=comp.id,
                        target=",".join(open_pins),
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _coil_drawn_separately(
    project: Project,
    catalog: Catalog,
    comp: Component,
    *,
    coil_only_tags: dict[str, list[Component]] | None = None,
) -> bool:
    """True when this tag also has a coil-only symbol on a schematic sheet."""

    if coil_only_tags is not None:
        matches = coil_only_tags.get(comp.id)
        if not matches:
            return False
        return len(matches) > 1 or matches[0] is not comp
    for sheet in project.sheets:
        if sheet.kind not in {"schematic", "io"}:
            continue
        for other in sheet.components:
            if other.id != comp.id or other is comp:
                continue
            if is_coil_only_device(_device(catalog, other)):
                return True
    return False


def _catalog_match_findings(project: Project, catalog: Catalog, parts: Any = None) -> list[Finding]:
    from panelcad.core.catalog_match import collect_catalog_mismatches

    findings: list[Finding] = []
    for item in collect_catalog_mismatches(project, catalog, parts):
        findings.append(
            Finding(
                str(item["check"]),
                item["severity"],  # type: ignore[arg-type]
                str(item["message"]),
                sheet=str(item.get("sheet") or ""),
                ref=str(item.get("ref") or ""),
                target=str(item.get("target") or ""),
                x=item.get("x"),
                y=item.get("y"),
            )
        )
    return findings


def _on_title_block(project: Project, catalog: Catalog) -> list[Finding]:
    from panelcad.core.ink import schematic_ink_rect
    from panelcad.core.layout import symbol_body_size
    from panelcad.render.titleblock import body_hits_title_block, title_block_rect

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind not in {"schematic", "io"}:
            continue
        tx, ty, tw, _th = title_block_rect(sheet)
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None:
                continue
            width, height = symbol_body_size(sheet, device, comp)
            if bool(comp.mirror) or int(comp.rotation or 0):
                from panelcad.core.route import component_aabb

                s = comp.visual_scale()
                bx0, by0, bx1, by1 = component_aabb(
                    comp.x,
                    comp.y,
                    float(device.schematic_width) * s,
                    float(device.schematic_height) * s,
                    int(comp.rotation or 0),
                    bool(comp.mirror),
                )
                hit = body_hits_title_block(sheet, bx0, by0, bx1 - bx0, by1 - by0)
            else:
                hit = body_hits_title_block(sheet, comp.x, comp.y, width, height)
            if not hit and str(comp.properties.get("role") or "") not in {"to", "from"}:
                ink = schematic_ink_rect(device, comp.x, comp.y, comp.id, component=comp)
                hit = ink[3] > ty + 1.0 and ink[2] > tx + 0.2 and ink[0] < tx + tw - 0.2
            if not hit:
                continue
            findings.append(
                Finding(
                    "symbol_on_title_block",
                    "warning",
                    f"{sheet.id}:{comp.id} sits on the title block",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return findings


def _panel_enclosure_findings(project: Project, catalog: Catalog) -> list[Finding]:
    """A panel backpanel needs a catalog box. A chosen box that the parts miss stays chosen."""

    from panelcad.core.layout import enclosure_is_sized, footprint_size
    from panelcad.core.panels import panel_backpanel_chosen, panel_tag
    from panelcad.library.panel import effective_footprint, is_incabinet

    findings: list[Finding] = []
    for panel in project.panels:
        sheet = next(
            (
                item
                for item in project.sheets
                if item.kind == "panel_layout" and item.panel == panel.id
            ),
            None,
        )
        if sheet is None:
            continue
        tag = panel_tag(panel)
        if not enclosure_is_sized(sheet.enclosure, sheet.page):
            findings.append(
                Finding(
                    "panel_needs_enclosure",
                    "warning",
                    f"{tag} has no enclosure. Pick a catalog box or run Size Enclosure.",
                    sheet=sheet.id,
                    ref=tag,
                )
            )
            continue
        if not panel_backpanel_chosen(project, sheet) or sheet.enclosure is None:
            continue
        enc = sheet.enclosure
        scale = float(enc.draw_scale or 1.0) or 1.0
        right = enc.x + enc.width_mm * scale
        bottom = enc.y + enc.height_mm * scale
        outside = False
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if not is_incabinet(device, comp) and effective_footprint(device, comp).mount in {"none", "field"}:
                continue
            width, height = footprint_size(device, comp)
            if width <= 0 and height <= 0:
                continue
            if (
                comp.x + 0.05 < enc.x
                or comp.y + 0.05 < enc.y
                or comp.x + width - 0.05 > right
                or comp.y + height - 0.05 > bottom
            ):
                outside = True
                break
        stored = project.properties.get("panel_unplaced") or {}
        pending: list[str] = []
        if isinstance(stored, dict):
            raw = stored.get(sheet.id) or []
            if isinstance(raw, dict):
                owners = [str(ref) for ref in raw.get("owners") or [] if str(ref)]
                raw = raw.get("refs") or []
                if owners:
                    alive = {comp.id for item in project.sheets for comp in item.components}
                    if not any(ref in alive for ref in owners):
                        raw = []
            if isinstance(raw, (list, tuple)):
                present = {comp.id for comp in sheet.components}
                pending = [str(ref) for ref in raw if str(ref) and str(ref) not in present]
        if not outside and not pending:
            continue
        name = str(enc.catalog or enc.name or panel.enclosure_id or tag).strip()
        if pending:
            names = ", ".join(pending)
            verb = "does" if len(pending) == 1 else "do"
            message = (
                f"{tag} enclosure {name} does not fit the circuit. "
                f"{names} {verb} not fit in the free backplate. "
                "Run Size Enclosure to choose a larger box."
            )
        else:
            message = (
                f"{tag} enclosure {name} does not fit the circuit. "
                "Run Size Enclosure to choose a larger box."
            )
        findings.append(
            Finding(
                "panel_enclosure_tight",
                "warning",
                message,
                sheet=sheet.id,
                ref=tag,
                target=str(panel.enclosure_id or ""),
            )
        )
    return findings


def _outside_enclosure(project: Project, catalog: Catalog) -> list[Finding]:
    findings: list[Finding] = []
    for sheet in project.sheets:
        if not is_layout_sheet(sheet) or sheet.enclosure is None:
            continue
        enc = sheet.enclosure
        scale = float(enc.draw_scale or 1.0) or 1.0
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if not is_incabinet(device, comp) and effective_footprint(device, comp).mount in {"none", "field"}:
                continue
            w, h = footprint_size(device, comp)
            if w <= 0 and h <= 0:
                continue
            ox, oy = comp.x, comp.y
            if (
                ox + 0.05 < enc.x
                or oy + 0.05 < enc.y
                or ox + w - 0.05 > enc.x + enc.width_mm * scale
                or oy + h - 0.05 > enc.y + enc.height_mm * scale
            ):
                place = "door" if sheet.kind == "door_layout" else "enclosure"
                findings.append(
                    Finding(
                        "outside_enclosure",
                        "warning",
                        f"{sheet.id}:{comp.id} does not fit the {place}",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _transformer_control_findings(
    project: Project,
    catalog: Catalog,
    *,
    comp_by_id: dict[int, dict[str, Component]] | None = None,
) -> list[Finding]:
    """Error when a control transformer breaks primary/secondary rail wiring rules."""

    from panelcad.core.ladder import is_ladder_sheet, rail_names
    from panelcad.importer.electrical_rules import validate_transformer_control_rules

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        hot, ret = rail_names(sheet, project)
        rail_tokens = {str(hot or "").strip().upper(), str(ret or "").strip().upper()}
        has_rails = is_ladder_sheet(sheet, project) or any(
            str(end or "").strip().upper() in rail_tokens
            for wire in (sheet.wires or [])
            for end in (wire.frm, wire.to)
            if "." not in str(end or "")
        )
        if not has_rails:
            continue
        by_id = (
            comp_by_id.get(id(sheet))
            if comp_by_id is not None
            else {comp.id: comp for comp in sheet.components}
        )
        for viol in validate_transformer_control_rules(sheet, hot_rail=hot, return_rail=ret):
            comp = by_id.get(viol.device) if by_id is not None else None
            findings.append(
                Finding(
                    viol.code,
                    "error",
                    f"{sheet.id}: {viol.message}",
                    sheet=sheet.id,
                    ref=viol.device,
                    target=viol.wire_id,
                    x=comp.x if comp is not None else None,
                    y=comp.y if comp is not None else None,
                )
            )
    return findings


def _panel_mounting_findings(project: Project, catalog: Catalog) -> list[Finding]:
    """Error when a panel device overlaps wire duct or a DIN device sits off its rail."""

    from panelcad.core.layout import (
        footprint_overlaps_tray,
        is_rail_module,
        sits_fully_on_a_rail,
    )
    from panelcad.library.panel import is_info_needed_placeholder

    door_refs: set[str] = set()
    for dsheet in project.sheets:
        if dsheet.kind != "door_layout":
            continue
        for dcomp in dsheet.components:
            ddev = _device(catalog, dcomp)
            if ddev is None:
                continue
            fp = effective_footprint(ddev, dcomp)
            cat = (ddev.category or "").lower()
            if fp.mount == "door" or cat.startswith(("operator.", "control.hmi", "protection.disconnect")):
                door_refs.add(dcomp.id)

    findings: list[Finding] = []
    for sheet in project.sheets:
        if sheet.kind != "panel_layout":
            continue
        trays = list(sheet.trays or [])
        rails = list(sheet.rails or [])
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None or _skip_device(device):
                continue
            if is_info_needed_placeholder(comp, device):
                continue
            if not is_incabinet(device, comp) and effective_footprint(device, comp).mount in {"none", "field"}:
                continue
            w, h = footprint_size(device, comp)
            if w <= 0.0 or h <= 0.0:
                continue
            if trays and footprint_overlaps_tray(comp.x, comp.y, w, h, trays):
                findings.append(
                    Finding(
                        "device_on_wire_duct",
                        "error",
                        f"{sheet.id}:{comp.id} sits on a wire duct",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
            props = comp.properties or {}
            is_door_ref = (
                str(props.get("envelope_confirmed_mount") or "").strip().lower() == "door"
                or bool(str(props.get("reference_of") or "").strip())
                or str(props.get("accessory") or "").strip().lower() == "reference"
                or (
                    comp.id in door_refs
                    and "reference" in str(props.get("description") or "").lower()
                )
            )
            if (
                not is_door_ref
                and is_rail_module(device, comp)
                and not sits_fully_on_a_rail(comp, device, rails)
            ):
                findings.append(
                    Finding(
                        "device_off_din_rail",
                        "error",
                        f"{sheet.id}:{comp.id} is not seated on a DIN rail",
                        sheet=sheet.id,
                        ref=comp.id,
                        x=comp.x,
                        y=comp.y,
                    )
                )
    return findings


def _xref_findings(project: Project, catalog: Catalog) -> list[Finding]:
    from panelcad.core.xref import xref_problems

    findings: list[Finding] = []
    for item in xref_problems(project, catalog):
        findings.append(
            Finding(
                str(item["check"]),
                item["severity"],  # type: ignore[arg-type]
                str(item["message"]),
                sheet=str(item.get("sheet") or ""),
                ref=str(item.get("ref") or ""),
                target=str(item.get("target") or ""),
                x=item.get("x"),
                y=item.get("y"),
            )
        )
    return findings


def _sizing_options(project: Project):
    from panelcad.core.enclosure import options_from_defaults
    from panelcad.library.enclosures import load_enclosures

    stored = project.properties.get("enclosure_sizing") or {}
    defaults = dict(load_enclosures().defaults)
    if isinstance(stored, dict):
        defaults.update(stored)
    return options_from_defaults(defaults)


def _builtin_parts():
    cached = getattr(_builtin_parts, "cached", None)
    if cached is None:
        from panelcad.library.parts import default_parts_catalog

        cached = default_parts_catalog()
        _builtin_parts.cached = cached
    return cached


def _thermal_limit_findings(
    project: Project,
    catalog: Catalog,
    *,
    parts: Any = None,
    thermal_report: dict[str, Any] | None = None,
) -> list[Finding]:
    """Component max-ambient and sealed-enclosure closed-loop checks from the thermal report."""

    from panelcad.core.thermal import compute_heat_load

    report = (
        thermal_report
        if thermal_report is not None
        else compute_heat_load(project, catalog, parts if parts is not None else _builtin_parts())
    )
    findings: list[Finding] = []
    for item in report.get("findings") or []:
        raw_sev = str(item.get("severity") or "warning").strip().lower()
        sev: Severity = raw_sev if raw_sev in {"error", "warning", "info"} else "warning"  # type: ignore[assignment]
        findings.append(
            Finding(
                str(item.get("check") or ""),
                sev,
                str(item.get("message") or ""),
                sheet=str(item.get("sheet") or ""),
                ref=str(item.get("ref") or ""),
                x=item.get("x"),
                y=item.get("y"),
            )
        )
    return findings


def _heat_rise_over_limit(
    project: Project,
    catalog: Catalog,
    *,
    collected_parts: Any = None,
    thermal_report: dict[str, Any] | None = None,
) -> list[Finding]:
    """Check enclosure temperature rise using the same thermal calculator as the thermal report."""

    from panelcad.core.thermal import compute_heat_load

    del collected_parts
    report = (
        thermal_report
        if thermal_report is not None
        else compute_heat_load(project, catalog, _builtin_parts())
    )
    enc_info = report.get("enclosure")
    if not enc_info:
        return []
    rise = report.get("rise_k")
    allowed = report.get("allowed_rise_k")
    if rise is None or allowed is None or float(rise) <= float(allowed) + 1e-6:
        return []
    sheet_id = str(enc_info.get("sheet") or "")
    enc_name = str(enc_info.get("name") or "") or "enclosure"
    enc_x = None
    enc_y = None
    for item in project.sheets:
        if item.id == sheet_id and item.enclosure is not None:
            enc_x = item.enclosure.x
            enc_y = item.enclosure.y
            break
    return [
        Finding(
            "heat_rise_over_limit",
            "warning",
            (
                f"{sheet_id or 'panel'}: temperature rise {float(rise):g} K "
                f"from {float(report['watts_total']):g} W exceeds the {float(allowed):g} K limit "
                f"(ambient {float(report['ambient_c']):g} °C, max {float(report['max_internal_c']):g} °C)"
            ),
            sheet=sheet_id,
            ref=enc_name,
            x=enc_x,
            y=enc_y,
        )
    ]


def _soft_starter_without_overload(project: Project) -> list[Finding]:
    """A soft-starter motor with no overload device must say the starter protects it."""

    findings: list[Finding] = []
    for sheet in project.sheets:
        motors = []
        overloads = 0
        soft = False
        for comp in sheet.components:
            role = str(comp.properties.get("role") or "")
            if role == "softstarter":
                soft = True
            elif role == "motor":
                motors.append(comp)
            elif role == "overload":
                overloads += 1
        if not soft:
            continue
        plain = [
            comp
            for comp in motors
            if "soft starter internal" not in str(comp.properties.get("description") or "").lower()
        ]
        if len(plain) <= overloads:
            continue
        for comp in plain[overloads:]:
            findings.append(
                Finding(
                    "soft_starter_overload",
                    "warning",
                    (
                        f"{comp.id} has no overload. If the soft starter's built-in overload "
                        "protects this motor, the description should say "
                        "'overload: soft starter internal'."
                    ),
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return findings


def _missing_footprint(
    project: Project,
    catalog: Catalog,
    *,
    collected_parts: Any = None,
    loc: dict[str, tuple[str, float, float]] | None = None,
) -> list[Finding]:
    from panelcad.core.enclosure import collect_parts

    findings: list[Finding] = []
    if loc is None:
        loc = {}
        for sheet in project.sheets:
            for comp in sheet.components:
                loc.setdefault(comp.id, (sheet.id, comp.x, comp.y))
    cabinet, door = collected_parts if collected_parts is not None else collect_parts(project, catalog)
    seen: set[str] = set()
    for part in (*cabinet, *door):
        if not part.missing_size or part.ref in seen:
            continue
        seen.add(part.ref)
        sheet_id, x, y = loc.get(part.ref, ("", 0.0, 0.0))
        findings.append(
            Finding(
                "missing_footprint",
                "info",
                f"{part.ref} has no library width/height for enclosure sizing",
                sheet=sheet_id,
                ref=part.ref,
                x=x,
                y=y,
            )
        )
    return findings


def _cable_shield_findings(project: Project) -> list[Finding]:
    """Shield practice a shop can check without opening the cable editor.

    A shielded cable with neither end grounded is a warning. An instrument
    shield grounded at both ends is a warning. The landings themselves come
    from the cable; this does not invent a bond.
    """

    from panelcad.core.cables import shield_end_grounded

    findings: list[Finding] = []
    for cable in project.cables:
        if not cable.shield and not cable.drain:
            continue
        drains = [
            item
            for item in cable.assignments
            if item.shield or item.role == "shield" or item.id == "SH"
        ]
        if not drains:
            panel_grounded = False
            field_grounded = False
        else:
            panel_grounded = any(shield_end_grounded(item.panel_terminal) for item in drains)
            field_grounded = any(shield_end_grounded(item.field_terminal) for item in drains)
        if not panel_grounded and not field_grounded:
            findings.append(
                Finding(
                    "shield_ungrounded",
                    "warning",
                    f"{cable.tag} shield is not grounded at either end",
                    ref=cable.tag,
                    target="SH",
                )
            )
        if (cable.to_kind or "").lower() == "instrument" and panel_grounded and field_grounded:
            findings.append(
                Finding(
                    "instrument_shield_both_ends",
                    "warning",
                    f"{cable.tag} instrument shield is grounded at both ends",
                    ref=cable.tag,
                    target="SH",
                )
            )
    return findings


def _conversion_decision_findings(project: Project, catalog: Catalog) -> list[Finding]:
    """Surface unresolved conversion decisions and sheet flags in the Problems panel."""

    from panelcad.convert.plan import SHEET_FLAG_REASON_CODES, ConversionDecision

    raw = project.properties.get("last_conversion_decisions")
    if not isinstance(raw, list) or not raw:
        return []
    findings: list[Finding] = []
    for item in raw:
        if not isinstance(item, (dict, ConversionDecision)):
            continue
        dec = ConversionDecision.from_dict(item)
        if not dec.needs_review:
            continue
        check_id = (
            "convert.sheet_flag"
            if dec.reason_code in SHEET_FLAG_REASON_CODES
            else "convert.needs_review"
        )
        sh_id = str(dec.sheet_id or "")
        comp_id = str(dec.component_id or "")
        x: float | None = None
        y: float | None = None
        if sh_id and comp_id:
            try:
                comp = project.sheet(sh_id).component(comp_id)
                x, y = float(comp.x), float(comp.y)
            except Exception:
                pass
        msg = dec.message or f"Conversion decision '{dec.reason_code}' requires review."
        sev: Severity = "warning" if dec.severity not in ("error", "warning", "info") else dec.severity  # type: ignore[assignment]
        findings.append(
            Finding(
                check=check_id,
                severity=sev,
                message=msg,
                sheet=sh_id,
                ref=comp_id or sh_id,
                target=dec.reason_code,
                x=x,
                y=y,
                extra={
                    "reason_code": dec.reason_code,
                    "chunk_id": dec.chunk_id,
                },
            )
        )
    return findings


def check_project(
    project: Project,
    catalog: Catalog | None = None,
    *,
    include_suppressed: bool = False,
    label_cover: bool = True,
) -> list[Finding]:
    """Run ``run_checks`` on ``project`` with the default catalog when none is passed."""

    if catalog is None:
        from panelcad.library.catalog import default_catalog

        catalog = default_catalog()
    return run_checks(
        project,
        catalog,
        include_suppressed=include_suppressed,
        label_cover=label_cover,
    )
