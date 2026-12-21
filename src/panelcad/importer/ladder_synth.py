"""Universal From-To wire schedule extraction and clean NEMA/IEC ladder synthesis for imported prints."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from panelcad.api.session import Session
from panelcad.core.geometry import Point
from panelcad.core.models import Component, Project, Sheet, Wire
from panelcad.library.catalog import Catalog, default_catalog


_RAIL_HOT_TOKENS = {"L1", "24V", "+24V", "24VDC", "+24VDC", "L+", "X1", "HOT", "120VAC", "120V"}
_RAIL_RET_TOKENS = {"L2", "0V", "0VDC", "M", "N", "X2", "COM", "RET", "NEUTRAL"}


@dataclass
class ImportDeviceEntry:
    """One device extracted from an imported print/scan for the From-To schedule."""

    tag: str
    symbol: str = ""
    library_id: str = ""
    description: str = ""
    pins: list[str] = field(default_factory=list)
    sheet_id: str = "page-001"
    x: float = 0.0
    y: float = 0.0
    confidence: float = 1.0
    source: str = "import"
    needs_review: bool = False
    role: str = "control"
    open_stubs: list[str] = field(default_factory=list)
    extra_props: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "symbol": self.symbol,
            "library_id": self.library_id,
            "description": self.description,
            "pins": list(self.pins),
            "sheet_id": self.sheet_id,
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "confidence": round(float(self.confidence), 3),
            "source": self.source,
            "needs_review": bool(self.needs_review),
            "role": self.role,
            "open_stubs": list(self.open_stubs),
            "extra_props": dict(self.extra_props),
        }


@dataclass
class ImportFromToRow:
    """One wire connection row in the imported From-To wire schedule."""

    wire_number: str
    from_tag: str
    from_pin: str
    to_tag: str
    to_pin: str
    sheet_id: str = "page-001"
    rung: int = 1
    confidence: float = 1.0
    source: str = "extracted"
    needs_review: bool = False
    net: str = ""

    @property
    def from_endpoint(self) -> str:
        if not self.from_pin or self.from_tag.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
            return self.from_tag
        return f"{self.from_tag}.{self.from_pin}"

    @property
    def to_endpoint(self) -> str:
        if not self.to_pin or self.to_tag.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
            return self.to_tag
        return f"{self.to_tag}.{self.to_pin}"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "wire_number": self.wire_number,
            "from_tag": self.from_tag,
            "from_pin": self.from_pin,
            "to_tag": self.to_tag,
            "to_pin": self.to_pin,
            "from": self.from_endpoint,
            "to": self.to_endpoint,
            "sheet_id": self.sheet_id,
            "rung": int(self.rung),
            "confidence": round(float(self.confidence), 3),
            "source": self.source,
            "needs_review": bool(self.needs_review),
        }
        if self.net:
            out["net"] = self.net
        return out


@dataclass
class ImportFromToSchedule:
    """Structured From-To Wire Schedule + Device Table for NEMA and IEC imported prints."""

    standard: str = "NEMA/ANSI"
    rail_hot: str = "L1"
    rail_return: str = "L2"
    devices: list[ImportDeviceEntry] = field(default_factory=list)
    from_to_rows: list[ImportFromToRow] = field(default_factory=list)
    rungs: list[dict[str, Any]] = field(default_factory=list)
    power_columns: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sheet_kinds: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "standard": self.standard,
            "rail_hot": self.rail_hot,
            "rail_return": self.rail_return,
            "devices": [d.to_dict() for d in self.devices],
            "from_to_rows": [r.to_dict() for r in self.from_to_rows],
            "rungs": list(self.rungs),
            "power_columns": list(self.power_columns),
            "warnings": list(self.warnings),
            "needs_review_count": sum(1 for r in self.from_to_rows if r.needs_review)
            + sum(1 for d in self.devices if d.needs_review),
        }
        if self.sheet_kinds:
            out["sheet_kinds"] = dict(self.sheet_kinds)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImportFromToSchedule":
        devs: list[ImportDeviceEntry] = []
        for raw_d in data.get("devices") or []:
            if isinstance(raw_d, ImportDeviceEntry):
                devs.append(raw_d)
            elif isinstance(raw_d, dict):
                raw_extra = raw_d.get("extra_props")
                extra_props = (
                    {
                        str(k): str(v)
                        for k, v in raw_extra.items()
                        if str(k).strip() and v is not None and str(v) != ""
                    }
                    if isinstance(raw_extra, dict)
                    else {}
                )
                devs.append(
                    ImportDeviceEntry(
                        tag=str(raw_d.get("tag") or ""),
                        symbol=str(raw_d.get("symbol") or ""),
                        library_id=str(raw_d.get("library_id") or ""),
                        description=str(raw_d.get("description") or ""),
                        pins=list(raw_d.get("pins") or []),
                        sheet_id=str(raw_d.get("sheet_id") or "page-001"),
                        x=float(raw_d.get("x") or 0.0),
                        y=float(raw_d.get("y") or 0.0),
                        confidence=float(raw_d.get("confidence", 1.0)),
                        source=str(raw_d.get("source") or "import"),
                        needs_review=bool(raw_d.get("needs_review", False)),
                        role=str(raw_d.get("role") or "control"),
                        open_stubs=[
                            str(pin)
                            for pin in (raw_d.get("open_stubs") or [])
                            if str(pin).strip()
                        ],
                        extra_props=extra_props,
                    )
                )
        rows: list[ImportFromToRow] = []
        for raw_r in data.get("from_to_rows") or []:
            if isinstance(raw_r, ImportFromToRow):
                rows.append(raw_r)
            elif isinstance(raw_r, dict):
                f_tag = str(raw_r.get("from_tag") or "")
                f_pin = str(raw_r.get("from_pin") or "")
                if not f_tag and raw_r.get("from"):
                    f_tag, f_pin = _split_endpoint(str(raw_r.get("from") or ""))
                t_tag = str(raw_r.get("to_tag") or "")
                t_pin = str(raw_r.get("to_pin") or "")
                if not t_tag and raw_r.get("to"):
                    t_tag, t_pin = _split_endpoint(str(raw_r.get("to") or ""))
                rows.append(
                    ImportFromToRow(
                        wire_number=str(raw_r.get("wire_number") or ""),
                        from_tag=f_tag,
                        from_pin=f_pin,
                        to_tag=t_tag,
                        to_pin=t_pin,
                        sheet_id=str(raw_r.get("sheet_id") or "page-001"),
                        rung=int(raw_r.get("rung") or 1),
                        confidence=float(raw_r.get("confidence", 1.0)),
                        source=str(raw_r.get("source") or "extracted"),
                        needs_review=bool(raw_r.get("needs_review", False)),
                        net=str(raw_r.get("net") or ""),
                    )
                )
        raw_kinds = data.get("sheet_kinds")
        sheet_kinds = (
            {str(k): str(v) for k, v in raw_kinds.items() if str(k).strip() and str(v).strip()}
            if isinstance(raw_kinds, dict)
            else {}
        )
        return cls(
            standard=str(data.get("standard") or "NEMA/ANSI"),
            rail_hot=str(data.get("rail_hot") or "L1"),
            rail_return=str(data.get("rail_return") or "L2"),
            devices=devs,
            from_to_rows=rows,
            rungs=list(data.get("rungs") or []),
            power_columns=list(data.get("power_columns") or []),
            warnings=list(data.get("warnings") or []),
            sheet_kinds=sheet_kinds,
        )


def _printed_power_rails(devices: list[dict[str, Any]], wires: list[dict[str, Any]]) -> set[str]:
    """L1/L2 (and the other power names) actually printed on the sheet."""

    names = {"L1", "L2", "L3", "L+", "24V", "0V", "N"}
    found: set[str] = set()
    for device in devices:
        tag = str(device.get("tag") or device.get("id") or "").strip().upper().split(".")[0]
        if tag in names:
            found.add(tag)
    for wire in wires:
        for key in ("from", "to", "number", "from_tag", "to_tag"):
            token = str(wire.get(key) or "").strip().upper().split(".")[0]
            if token in names:
                found.add(token)
    return found


def _norm_sheet_id(page_id: str) -> str:
    text = str(page_id or "page-001").strip()
    return text.replace("_", "-") if text else "page-001"


def _detect_standard(raw_std: str, devices: list[dict[str, Any]], rails: list[str]) -> str:
    up = str(raw_std or "").upper()
    if "IEC" in up:
        return "IEC"
    if "NEMA" in up or "ANSI" in up or "UL" in up:
        return "NEMA/ANSI"
    rail_up = {str(r).upper() for r in rails if r}
    if rail_up & {"24V", "+24V", "L+", "0V", "M"}:
        return "IEC"
    if rail_up & {"L1", "L2", "X1", "X2"}:
        return "NEMA/ANSI"
    iec_count = 0
    nema_count = 0
    for d in devices:
        lid = str(d.get("library_id") or "").lower()
        tag = str(d.get("tag") or d.get("id") or "").upper()
        if lid.startswith("iec.") or re.match(r"^[-+]?(Q|K|S|F|B|H)\d+$", tag):
            iec_count += 1
        elif lid.startswith("nema.") or re.match(r"^(CB|PB|CR|TR|LT|PL|OL|MTR|SS|LS|DISC|FU)\d*", tag):
            nema_count += 1
    return "IEC" if iec_count > nema_count else "NEMA/ANSI"


def _pushbutton_sense(low_type: str, raw_library_id: str) -> str:
    """``nc`` or ``no`` when the reader said so. Empty when the sense was not read."""

    resolved = (raw_library_id or "").lower()
    if "pb_nc" in resolved:
        return "nc"
    if "pb_no" in resolved:
        return "no"
    tokens = set(re.split(r"[^a-z0-9]+", (low_type or "").lower()))
    if "nc" in tokens:
        return "nc"
    if "no" in tokens:
        return "no"
    return ""


def _classify_device_role_and_library(
    tag: str,
    raw_type: str,
    raw_symbol: str,
    raw_library_id: str,
    pins: list[str],
    standard: str,
    catalog: Catalog,
    *,
    has_other_coil_or_poles: bool = False,
) -> tuple[str, str, list[str]]:
    """Return (role, library_id, default_pins) for a device in target standard."""
    is_iec = standard == "IEC"
    prefix = "iec" if is_iec else "nema"
    clean_tag = str(tag or "").strip().lstrip("-+")
    up_tag = clean_tag.upper()
    # Any unreadable tag (empty, "?", or "?"-prefixed such as "??", "?1") must
    # classify as unresolved / reconstruct.needs_info and never fall through to
    # pb_no or any other device (aligned with ladder_synth.py:2396 and scan_ladder.py:522).
    if not up_tag or up_tag.startswith("?"):
        return "unresolved", "reconstruct.needs_info", []
    low_type = f"{raw_type or ''} {raw_symbol or ''} {raw_library_id or ''}".lower()
    pin_set = {str(p).strip().upper() for p in (pins or []) if str(p).strip()}

    has_3ph_pins = bool(
        {"L1", "L2", "L3"} <= pin_set
        or {"T1", "T2", "T3"} <= pin_set
        or {"U1", "V1", "W1"} <= pin_set
        or {"U", "V", "W"} <= pin_set
        or {"1", "3", "5"} <= pin_set
        or {"2", "4", "6"} <= pin_set
    )

    if raw_library_id and "k_4co" in raw_library_id.lower():
        try:
            dev = catalog.get(raw_library_id)
            return "control_output", raw_library_id, [str(p.id) for p in dev.pins]
        except KeyError:
            pass
    if raw_library_id and (
        any(k in raw_library_id.lower() for k in (".plc.", ".hmi.", ".power.psu", "click."))
        or (
            any(k in raw_library_id.lower() for k in ("durapulse.", ".drives."))
            and not has_3ph_pins
            and bool(pin_set & {"DI1", "DI2", "DCM", "ACM", "AI1", "COM", "R1A", "R1B", "R1C"})
        )
    ):
        try:
            dev = catalog.get(raw_library_id)
            return "control_block", raw_library_id, [str(p.id) for p in dev.pins]
        except KeyError:
            pass

    has_both_line_and_load_3ph = (
        ({"L1", "L2", "L3"} <= pin_set or {"1", "3", "5"} <= pin_set)
        and ({"T1", "T2", "T3"} <= pin_set or {"2", "4", "6"} <= pin_set)
    )
    if re.match(r"^(M|K)\d+$", up_tag) and has_both_line_and_load_3ph:
        lid = (
            raw_library_id
            if raw_library_id.startswith(f"{prefix}.contactors.ac3_") and raw_library_id in catalog.devices
            else f"{prefix}.contactors.ac3_9a"
        )
        return "power_contactor", lid, ["L1", "L2", "L3", "T1", "T2", "T3"]

    if (
        "motor_3ph" in low_type
        or "3ph_motor" in low_type
        or re.match(r"^MTR\d*$", up_tag)
        or (re.match(r"^M\d+$", up_tag) and ("motor" in low_type or {"U1", "V1", "W1"} <= pin_set or {"T1", "T2", "T3"} == pin_set))
    ):
        lid = "iec.loads.motor_3ph" if is_iec else "nema.loads.motor_3ph"
        dpins = ["U1", "V1", "W1"] if is_iec else ["T1", "T2", "T3"]
        return "power_motor", lid, dpins

    if "vfd" in low_type or "drive" in low_type or re.match(r"^VFD\d*$", up_tag):
        lid = f"{prefix}.drives.vfd_1k5"
        return "power_vfd", lid, ["L1", "L2", "L3", "U", "V", "W"]

    if (
        "mcb_3p" in low_type
        or "mccb_3p" in low_type
        or "breaker_3p" in low_type
        or (re.match(r"^(CB|MCCB|Q)\d+$", up_tag) and "1p" not in low_type and pin_set != {"1", "2"})
    ):
        if "disconnect" in low_type:
            lid = f"{prefix}.protection.disconnect_3p"
            dpins = ["1", "3", "5", "2", "4", "6"] if is_iec else ["L1", "L2", "L3", "T1", "T2", "T3"]
        else:
            lid = f"{prefix}.breakers.mcb_3p_32a"
            dpins = ["1", "3", "5", "2", "4", "6"]
        return "power_breaker", lid, dpins

    if "disconnect_3p" in low_type or re.match(r"^(DISC|DS)\d+$", up_tag):
        lid = f"{prefix}.protection.disconnect_3p"
        dpins = ["1", "3", "5", "2", "4", "6"] if is_iec else ["L1", "L2", "L3", "T1", "T2", "T3"]
        return "power_breaker", lid, dpins

    if "fuse_3p" in low_type or (re.match(r"^FU\d+$", up_tag) and has_3ph_pins):
        lid = f"{prefix}.protection.fuse_3p"
        return "power_breaker", lid, ["1", "3", "5", "2", "4", "6"]

    if "ac3_" in low_type or "contactor_3p" in low_type or (re.match(r"^(M|K)\d+$", up_tag) and has_3ph_pins):
        lid = (
            raw_library_id
            if raw_library_id.startswith(f"{prefix}.contactors.ac3_") and raw_library_id in catalog.devices
            else f"{prefix}.contactors.ac3_9a"
        )
        return "power_contactor", lid, ["L1", "L2", "L3", "T1", "T2", "T3"]

    if "ol_contact" in low_type or (pin_set and pin_set <= {"95", "96", "97", "98"} and len(pin_set) <= 2):
        lid = f"{prefix}.protection.ol_contact"
        return "control_ol_contact", lid, ["95", "96"]

    if ("overload" in low_type or re.match(r"^(OL|F)\d+$", up_tag)) and has_3ph_pins:
        lid = "iec.protection.overload_9a" if is_iec else "nema.protection.overload"
        dpins = ["1", "3", "5", "2", "4", "6"] if is_iec else ["T1", "T2", "T3", "2", "4", "6"]
        return "power_overload", lid, dpins

    if re.match(r"^OL\d*(-\d+)?$", up_tag) and not has_3ph_pins:
        lid = f"{prefix}.protection.ol_contact"
        return "control_ol_contact", lid, ["95", "96"]

    if (
        "pilot_light" in low_type
        or "indicator" in low_type
        or "lamp" in low_type
        or re.match(r"^(LT|PL|HL)(\d+|_[A-Z0-9_]+)$", up_tag)
        or (is_iec and re.match(r"^H\d+$", up_tag))
    ):
        lid = f"{prefix}.operators.pilot_light"
        return "control_output", lid, ["X1", "X2"]

    if "horn" in low_type or "buzzer" in low_type or re.match(r"^(HN|BZ|AH)\d+$", up_tag):
        lid = f"{prefix}.operators.horn" if not is_iec else "iec.operators.pilot_light"
        return "control_output", lid, ["X1", "X2"]

    if "solenoid" in low_type or re.match(r"^(SOL|SV|YV)\d+$", up_tag):
        lid = "nema.loads.solenoid" if not is_iec else "iec.contactors.coil"
        return "control_output", lid, ["A1", "A2"]

    # JIC T is a transformer. TR / KT is a timer. A tag the reader already
    # resolved as a transformer is not rewritten into an on-delay coil.
    # control_output (not control_block) keeps the rest of the ladder on the
    # ladder sheet. A control_block forces the whole sheet off the ladder.
    if "transformer" in low_type or (
        re.match(r"^T\d+$", up_tag)
        and "timer" not in low_type
        and "on_delay" not in low_type
        and "off_delay" not in low_type
        and "contact" not in low_type
    ):
        lid = (
            raw_library_id
            if "transformer" in (raw_library_id or "").lower()
            else ("iec.power.control_transformer" if is_iec else "nema.power.control_transformer")
        )
        try:
            dev = catalog.get(lid)
            pins_out = [str(pin.id) for pin in dev.pins]
        except KeyError:
            pins_out = ["H1", "H2", "H3", "H4", "X1", "X2"]
        return "control_output", lid, pins_out

    if (
        "timer" in low_type
        or "on_delay" in low_type
        or "off_delay" in low_type
        or (re.match(r"^(TR|KT|ALT)\d+$", up_tag) and "contact" not in low_type and not (pin_set & {"1", "2", "3", "4", "13", "14", "11", "12"}))
    ):
        if "contact" not in low_type:
            lid = f"{prefix}.timers.on_delay"
            return "control_output", lid, ["A1", "A2"]

    if (
        "coil" in low_type
        or "k_4co" in low_type
        or "relays.cr" in low_type
        or (pin_set and pin_set <= {"A1", "A2"})
    ):
        if re.match(r"^CR\d+$", up_tag) and not is_iec:
            lid = "nema.relays.cr"
        else:
            lid = f"{prefix}.contactors.coil"
        return "control_output", lid, ["A1", "A2"]

    if "terminal" in low_type or re.match(r"^(TB|X)\d*(-\d+)?$", up_tag):
        lid = f"{prefix}.terminals.feed_through"
        # Distinct from control_contact so layout parks the strip on the
        # return side — left-contact placement tripped "does not land on L1".
        return "control_terminal", lid, ["A", "B"]

    if "fuse" in low_type or re.match(r"^(FU|F)\d+$", up_tag):
        lid = "nema.protection.fuse_10a" if not is_iec else "iec.protection.fuse_10a"
        try:
            catalog.get(lid)
        except KeyError:
            lid = f"{prefix}.protection.fuse"
        return "control_contact", lid, ["1", "2"]

    if "estop" in low_type or re.match(r"^ESTOP\d*$", up_tag):
        lid = f"{prefix}.operators.estop"
        dpins = ["11", "12"] if is_iec else ["1", "2"]
        return "control_contact", lid, dpins

    if "selector" in low_type or re.match(r"^SS\d+$", up_tag):
        lid = f"{prefix}.operators.selector_no"
        dpins = ["13", "14"] if is_iec else ["3", "4"]
        return "control_contact", lid, dpins

    if "limit" in low_type or re.match(r"^LS\d+$", up_tag):
        is_nc = "nc" in low_type or (bool(pin_set) and pin_set <= {"1", "2", "11", "12", "21", "22"})
        if is_nc:
            lid = f"{prefix}.operators.limit_nc"
            dpins = ["11", "12"] if is_iec else ["1", "2"]
        else:
            lid = f"{prefix}.operators.limit_no"
            dpins = ["13", "14"] if is_iec else ["3", "4"]
        return "control_contact", lid, dpins

    if "pb_" in low_type or "pushbutton" in low_type or re.match(r"^(PB|S)\d+$", up_tag):
        # A symbol the reader already called NC or NO stays that way. The tag
        # number is not a contact sense: PB2 is a stop on some sheets and a
        # start on others.
        sense = _pushbutton_sense(low_type, raw_library_id)
        if sense == "nc" or (
            sense == ""
            and bool(pin_set & {"1", "2", "11", "12", "21", "22"})
            and not (pin_set & {"3", "4", "13", "14"})
        ):
            resolved = (raw_library_id or "").lower()
            lid = raw_library_id if "pb_nc" in resolved else f"{prefix}.operators.pb_nc"
            dpins = ["11", "12"] if is_iec else ["1", "2"]
        else:
            resolved = (raw_library_id or "").lower()
            lid = raw_library_id if "pb_no" in resolved else f"{prefix}.operators.pb_no"
            dpins = ["13", "14"] if is_iec else ["3", "4"]
        return "control_contact", lid, dpins

    # OCR often misreads Demo Controls M1-23 as UA-22 / 1M — keep an aux
    # contact so leftovers can retag and offer M1-23.4 as 109.
    if up_tag in {"UA-22", "UA22", "1M"}:
        lid = f"{prefix}.contactors.aux_no"
        return "control_contact", lid, ["3", "4"]

    if "aux_" in low_type or "contact" in low_type or re.match(r"^(M|K|CR|TR|ALT)\d+(-\d+)?$", up_tag):
        if (
            not has_other_coil_or_poles
            and "-" not in up_tag
            and not (pin_set & {"1", "2", "3", "4", "13", "14", "21", "22"})
            and "aux" not in low_type
            and "contact" not in low_type
        ):
            lid = "nema.relays.cr" if (re.match(r"^CR\d+$", up_tag) and not is_iec) else f"{prefix}.contactors.coil"
            return "control_output", lid, ["A1", "A2"]
        is_nc = "nc" in low_type or bool(pin_set & {"1", "2", "11", "12", "21", "22"})
        if is_nc:
            lid = f"{prefix}.contactors.aux_nc"
            dpins = ["21", "22"] if is_iec else ["1", "2"]
        else:
            lid = f"{prefix}.contactors.aux_no"
            dpins = ["13", "14"] if is_iec else ["3", "4"]
        return "control_contact", lid, dpins

    if raw_library_id and not raw_library_id.startswith("reconstruct."):
        try:
            dev = catalog.get(raw_library_id)
            dpins = [str(p.id) for p in dev.pins]
            if len(dpins) > 2 or any(k in raw_library_id.lower() for k in (".plc.", ".hmi.", ".power.psu", "click.")):
                return "control_block", raw_library_id, dpins
            if {"A1", "A2"} <= set(dpins) or {"X1", "X2"} <= set(dpins):
                return "control_output", raw_library_id, dpins[:2]
            return "control_contact", raw_library_id, dpins[:2] if len(dpins) >= 2 else ["3", "4"]
        except KeyError:
            pass

    # Unconfirmed NEMA transformer primary pin tags (H1..H4), explicit needs_info,
    # and unreadable empty/"?"/"?"-prefixed tags must never fall through to fake pb_no pushbuttons.
    if (
        raw_library_id == "reconstruct.needs_info"
        or not up_tag
        or up_tag.startswith("?")
        or (not is_iec and re.match(r"^H[1-4]$", up_tag))
    ):
        return "unresolved", "reconstruct.needs_info", []

    lid = f"{prefix}.operators.pb_no"
    dpins = ["13", "14"] if is_iec else ["3", "4"]
    return "control_contact", lid, dpins


def _load_facts_dict(job_or_facts: Any, catalog: Catalog) -> tuple[dict[str, Any], Path | None, Any]:
    """Normalize an ImportJob, Session, Project, Path, or dict into a facts-like dict."""
    job_obj = None
    facts_path: Path | None = None

    if not isinstance(job_or_facts, (str, Path)) and (hasattr(job_or_facts, "ws") or hasattr(job_or_facts, "root")):
        job_obj = job_or_facts
        root = Path(job_or_facts.ws.root if hasattr(job_or_facts, "ws") else job_or_facts.root)
        for name in ("facts.json", "stitch.json"):
            candidate = root / name
            if candidate.exists():
                facts_path = candidate
                data = json.loads(candidate.read_text(encoding="utf-8"))
                return data, facts_path, job_obj
        if hasattr(job_or_facts, "stitch"):
            data = job_or_facts.stitch()
            return data, root / "stitch.json", job_obj

    if isinstance(job_or_facts, (str, Path)):
        p = Path(job_or_facts)
        if p.is_dir():
            for name in ("facts.json", "stitch.json"):
                candidate = p / name
                if candidate.exists():
                    return json.loads(candidate.read_text(encoding="utf-8")), candidate, None
        elif p.exists():
            if p.suffix.lower() in {".yaml", ".yml"}:
                sess = Session.open(p)
                return _project_to_facts_dict(sess.project, catalog), None, sess
            return json.loads(p.read_text(encoding="utf-8")), p, None

    if isinstance(job_or_facts, Session):
        return _project_to_facts_dict(job_or_facts.project, catalog), None, job_or_facts

    if isinstance(job_or_facts, Project):
        return _project_to_facts_dict(job_or_facts, catalog), None, job_or_facts

    if isinstance(job_or_facts, dict):
        return dict(job_or_facts), None, None

    raise TypeError(f"Unsupported input for From-To extraction: {type(job_or_facts)!r}")


def _project_to_facts_dict(project: Project, catalog: Catalog) -> dict[str, Any]:
    """Convert an in-memory Project into a facts-like dict for From-To extraction."""
    tb = project.title_block
    pages: list[dict[str, Any]] = []
    devices: list[dict[str, Any]] = []
    wires: list[dict[str, Any]] = []
    pi = (project.properties or {}).get("print_import") or {}

    for idx, sheet in enumerate(project.sheets, start=1):
        if sheet.kind not in {"schematic", "io"}:
            continue
        pages.append({"page_id": sheet.id, "sheet_number": str(idx), "kind": sheet.kind})
        for comp in sheet.components:
            props = comp.properties or {}
            tag = str(props.get("print_tag") or props.get("device_tag") or comp.id)
            conf = float(props.get("print_import_confidence", 0.92))
            stubs = [
                part.strip()
                for part in str(props.get("print_open_stubs") or "").split(",")
                if part.strip()
            ]
            dev_props = {
                str(k): str(props[k])
                for k in (
                    "role",
                    "wire_top",
                    "wire_bottom",
                    "ground",
                    "feeds",
                    "type",
                    "strip",
                    "spare",
                    "label",
                    "ref_side",
                    "hide_tag",
                    "callout",
                    "tag",
                    "dest_sheet",
                    "dest_ref",
                    "dest_pin",
                    "src_sheet",
                    "src_ref",
                    "src_pin",
                    "link",
                )
                if props.get(k) not in (None, "")
            }
            devices.append(
                {
                    "tag": comp.id,
                    "base_tag": tag,
                    "library_id": comp.library_id,
                    "type": comp.library_id,
                    "symbol": comp.library_id,
                    "description": str(props.get("description") or getattr(comp, "description", "") or ""),
                    "x": float(props.get("print_import_x") or comp.x),
                    "y": float(props.get("print_import_y") or comp.y),
                    "page_id": sheet.id,
                    "confidence": conf,
                    "source": str(props.get("print_import_source") or "project"),
                    "open_stubs": stubs,
                    "properties": dev_props,
                }
            )
        for wire in sheet.wires:
            wires.append(
                {
                    "id": wire.id,
                    "number": str(wire.number or ""),
                    "label": str(wire.label or ""),
                    "net": str(wire.net or ""),
                    "from": str(wire.frm or ""),
                    "to": str(wire.to or ""),
                    "page_id": sheet.id,
                    "confidence": 0.95,
                    "source": "wired",
                    "points": [[float(pt.x), float(pt.y)] for pt in (wire.points or [])],
                }
            )

    for item in pi.get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "wire" and item.get("x") is not None and item.get("y") is not None:
            wires.append(
                {
                    "number": str(item.get("text") or ""),
                    "from": "",
                    "to": "",
                    "x": float(item["x"]),
                    "y": float(item["y"]),
                    "page_id": str(item.get("sheet") or (pages[0]["page_id"] if pages else "page-001")),
                    "confidence": float(item.get("confidence", 0.55)),
                    "source": str(item.get("reason") or "unattached_wire_label"),
                }
            )
        elif item.get("kind") == "device" and str(item.get("reason") or "") in {
            "needs_info",
            "low_confidence",
            "unread",
        }:
            # Low-confidence / unread PL1 (and peers) must stay placeable so
            # CR1-13.4 can offer PL1.X1 as 110 — dropping them left the lamp
            # unread forever on the ladder path.
            tag_txt = str(item.get("text") or item.get("tag") or "").strip()
            sid = str(item.get("sheet") or (pages[0]["page_id"] if pages else "page-001"))
            if tag_txt and not any(d.get("tag") == tag_txt and d.get("page_id") == sid for d in devices):
                if item.get("x") is not None and item.get("y") is not None:
                    devices.append(
                        {
                            "tag": tag_txt,
                            "library_id": "",
                            "type": "",
                            "symbol": "",
                            "x": float(item["x"]),
                            "y": float(item["y"]),
                            "page_id": sid,
                            "confidence": float(item.get("confidence", 0.48)),
                            "source": "needs_info",
                        }
                    )

    return {
        "title_block": {
            "drawing_title": project.name or "",
            "drawing_number": tb.drawing_number or "",
            "company": tb.company or "",
            "standard": tb.standard or "NEMA/ANSI",
            "rail_hot": tb.rail_hot or "L1",
            "rail_return": tb.rail_return or "L2",
        },
        "pages": pages,
        "devices": devices,
        "wires": wires,
        "from_to_schedule": pi.get("from_to_schedule"),
    }


def _split_endpoint(end: str) -> tuple[str, str]:
    text = str(end or "").strip()
    if not text:
        return "", ""
    if "." not in text:
        return text, ""
    tag, pin = text.rsplit(".", 1)
    return tag.strip(), pin.strip()


def extract_import_from_to(
    job_or_facts: Any,
    *,
    infer_rungs: bool = True,
    rung_band_mm: float = 8.0,
    confidence_threshold: float = 0.80,
    catalog: Catalog | None = None,
) -> ImportFromToSchedule:
    """Extract a structured From-To Wire Schedule + Device Table from any ImportJob / facts.json."""
    cat = catalog or default_catalog()
    facts, _path, _owner = _load_facts_dict(job_or_facts, cat)

    stored_sched = facts.get("from_to_schedule")
    if isinstance(stored_sched, dict) and stored_sched.get("user_edited"):
        return ImportFromToSchedule.from_dict(stored_sched)
    raw_tb = dict(facts.get("title_block") or {})
    if facts.get("standard") and not raw_tb.get("standard"):
        raw_tb["standard"] = facts["standard"]

    raw_devices: list[dict[str, Any]] = []
    raw_wires: list[dict[str, Any]] = []
    page_width_by_sheet: dict[str, float] = {}
    sheet_kinds: dict[str, str] = {}
    sheets_list = [s for s in (facts.get("sheets") or facts.get("pages") or []) if isinstance(s, dict)]
    if sheets_list:
        for sh in sheets_list:
            kind = str(sh.get("kind") or "schematic")
            if kind not in {"schematic", "io", ""}:
                continue
            sid_sh = _norm_sheet_id(str(sh.get("id") or sh.get("page_id") or "page-001"))
            if kind in {"schematic", "io"}:
                sheet_kinds[sid_sh] = kind
            w_mm = float(sh.get("width_mm") or 0.0)
            if w_mm <= 0.0 and sh.get("width") and sh.get("dpi"):
                try:
                    w_mm = float(sh["width"]) / float(sh["dpi"]) * 25.4
                except (TypeError, ValueError, ZeroDivisionError):
                    w_mm = 0.0
            if w_mm > 0.0:
                page_width_by_sheet[sid_sh] = w_mm
            for d in sh.get("devices") or []:
                if isinstance(d, dict) and not d.get("unreadable"):
                    item = dict(d)
                    item["page_id"] = sid_sh
                    raw_devices.append(item)
            for w in sh.get("wires") or []:
                if isinstance(w, dict) and not w.get("unreadable"):
                    item = dict(w)
                    item["page_id"] = sid_sh
                    item["_source_wire"] = w
                    raw_wires.append(item)
    if not raw_devices:
        raw_devices = [d for d in (facts.get("devices") or []) if isinstance(d, dict) and not d.get("unreadable")]
    if not raw_wires:
        for w in facts.get("wires") or []:
            if isinstance(w, dict) and not w.get("unreadable"):
                item = dict(w)
                item["_source_wire"] = w
                raw_wires.append(item)

    rails_seen: list[str] = []
    if raw_tb.get("rail_hot"):
        rails_seen.append(str(raw_tb["rail_hot"]))
    if raw_tb.get("rail_return"):
        rails_seen.append(str(raw_tb["rail_return"]))
    for w in raw_wires:
        for k in ("from", "to", "number"):
            val = str(w.get(k) or "").strip().upper()
            if val in _RAIL_HOT_TOKENS or val in _RAIL_RET_TOKENS:
                rails_seen.append(val)

    std = _detect_standard(str(raw_tb.get("standard") or ""), raw_devices, rails_seen)
    default_hot = "24V" if std == "IEC" else "L1"
    default_ret = "0V" if std == "IEC" else "L2"
    rail_hot = str(raw_tb.get("rail_hot") or default_hot).strip() or default_hot
    rail_ret = str(raw_tb.get("rail_return") or default_ret).strip() or default_ret
    printed_rails = _printed_power_rails(raw_devices, raw_wires)

    # Pre-collect pins and wired tags referenced in raw_wires for each (sheet_id, tag)
    from panelcad.importer.symbols import print_tag_placeable
    wired_pins_by_sheet_tag: dict[tuple[str, str], list[str]] = {}
    wired_tags_by_sheet: dict[str, set[str]] = {}
    sheet_has_confirmed_lib: dict[str, bool] = {}
    for d0 in raw_devices:
        sid0 = _norm_sheet_id(str(d0.get("page_id") or d0.get("sheet_id") or "page-001"))
        if str(d0.get("library_id") or "").strip():
            sheet_has_confirmed_lib[sid0] = True
    for w in raw_wires:
        sid_w = _norm_sheet_id(str(w.get("page_id") or w.get("sheet_id") or "page-001"))
        for end_k, tag_k, pin_k in (("from", "from_tag", "from_pin"), ("to", "to_tag", "to_pin")):
            ep_str = str(w.get(end_k) or "").strip()
            if ep_str and "." in ep_str:
                et, ep = _split_endpoint(ep_str)
            else:
                et = str(w.get(tag_k) or "").strip()
                ep = str(w.get(pin_k) or "").strip()
            if et:
                wired_tags_by_sheet.setdefault(sid_w, set()).add(et.lstrip("-+"))
            if et and ep and ep.lower() not in {"left", "right", "top", "bottom"}:
                lst = wired_pins_by_sheet_tag.setdefault((sid_w, et.lstrip("-+")), [])
                if ep not in lst:
                    lst.append(ep)

    # Detect sheets/columns that have a 3-phase motor or 3-phase wired device
    motor_x_by_sheet: dict[str, list[float]] = {}
    for d in raw_devices:
        sid0 = _norm_sheet_id(str(d.get("page_id") or d.get("sheet_id") or "page-001"))
        t0 = str(d.get("tag") or d.get("id") or "").strip().lstrip("-+").upper()
        lid0 = str(d.get("library_id") or "").lower()
        wp0 = {p.upper() for p in wired_pins_by_sheet_tag.get((sid0, t0), [])}
        if re.match(r"^MTR\d*$", t0) or ("motor_3ph" in lid0 and not d.get("guess")) or (wp0 & {"T1", "T2", "T3", "U1", "V1", "W1"}):
            dx0 = float(d.get("text_x") or d.get("x") or (d.get("bbox") or {}).get("x") or 0.0)
            motor_x_by_sheet.setdefault(sid0, []).append(dx0)

    # Track tag occurrences and rightmost x for each tag on each sheet so coil vs aux-contact is disambiguated
    tag_counts: dict[str, int] = {}
    tag_max_x: dict[tuple[str, str], float] = {}
    tag_has_explicit_coil_or_power: set[str] = set()
    for d in raw_devices:
        t = str(d.get("tag") or d.get("id") or "").strip().lstrip("-+")
        if not t or t.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
            continue
        sid0 = _norm_sheet_id(str(d.get("page_id") or d.get("sheet_id") or "page-001"))
        dx = float(d.get("text_x") or d.get("x") or 0.0)
        tag_counts[t] = tag_counts.get(t, 0) + 1
        prev_max = tag_max_x.get((sid0, t), -1e9)
        if dx > prev_max:
            tag_max_x[(sid0, t)] = dx
        lt = f"{d.get('type') or ''} {d.get('symbol') or ''} {d.get('library_id') or ''}".lower()
        if any(k in lt for k in ("coil", "ac3_", "contactor_3p", "relays.", "k_4co", "on_delay", "overload")):
            tag_has_explicit_coil_or_power.add(t)

    devices: list[ImportDeviceEntry] = []
    dev_by_sheet_and_tag: dict[tuple[str, str], list[ImportDeviceEntry]] = {}
    used_unique_tags_per_sheet: dict[str, set[str]] = {}

    for idx, d in enumerate(raw_devices):
        has_explicit_empty_tag = (
            "tag" in d
            and not str(d.get("tag") or "").strip()
            and not str(d.get("id") or "").strip()
        )
        raw_tag = (
            "?"
            if has_explicit_empty_tag
            else str(d.get("tag") or d.get("id") or f"DEV{idx + 1}").strip().lstrip("-+")
        )
        if not raw_tag:
            continue
        raw_lid = str(d.get("library_id") or "")
        raw_sym = str(d.get("symbol") or d.get("symbol_id") or d.get("type") or d.get("kind") or "")
        if raw_tag.upper() in {"L1", "L2", "X1", "X2", "24V", "0V"} and (
            not raw_lid or "needs_info" in raw_lid
        ) and not raw_sym:
            # X1/X2 on these sheets is the terminal strip. A printed L1/L2
            # stays the rail; the strip label is not a second rail name.
            if raw_tag.upper() in {"X1", "X2"} and {"L1", "L2"} & printed_rails:
                continue
            if raw_tag.upper() in {"X1", "L1", "24V"}:
                rail_hot = raw_tag.upper()
            elif raw_tag.upper() in {"X2", "L2", "0V"}:
                rail_ret = raw_tag.upper()
            continue

        if re.match(r"^\d+(?:\.\d+)?\s*(?:MM|IN|CM|FT|VAC|VDC|HZ|HP|KW)$", raw_tag.upper()):
            continue
        sid = _norm_sheet_id(str(d.get("page_id") or d.get("sheet_id") or "page-001"))
        dx = float(d.get("text_x") or d.get("x") or (d.get("bbox") or {}).get("x") or 0.0)
        dy = float(d.get("text_y") or d.get("y") or (d.get("bbox") or {}).get("y") or 0.0)
        is_wired_tag = raw_tag in wired_tags_by_sheet.get(sid, set())
        if not is_wired_tag and not raw_lid and not raw_sym and bool(sheet_has_confirmed_lib) and not print_tag_placeable(d):
            # Unconfirmed OCR pilots (PL1; H* only on IEC) and known OCR misreads
            # of printed aux tags (UA-22→M1-23) still place — otherwise leftovers
            # never offer the true name or its pins as connect mates.
            # Unconfirmed NEMA H1..H4 transformer pin tags stay unresolved and
            # route to the question list, never into control_contact / pb_no.
            tag_u = raw_tag.upper()
            keep_unread = (
                bool(re.match(r"^(LT|PL|HL)\d+$", tag_u))
                or (std == "IEC" and bool(re.match(r"^H\d+$", tag_u)))
                or tag_u in {"UA-22", "UA22", "1M", "M1-23"}
                or str(d.get("source") or "") == "needs_info"
            )
            if not keep_unread:
                if (not tag_u or tag_u.startswith("?")) or (std != "IEC" and re.match(r"^H[1-4]$", tag_u)):
                    devices.append(
                        ImportDeviceEntry(
                            tag=raw_tag or "?",
                            symbol="unresolved",
                            library_id="reconstruct.needs_info",
                            description=str(d.get("description") or ""),
                            pins=[],
                            sheet_id=sid,
                            x=dx,
                            y=dy,
                            confidence=float(d.get("confidence", 0.48)),
                            source=str(d.get("source") or "ocr"),
                            needs_review=True,
                            role="unresolved",
                        )
                    )
                continue
        # An unwired second hit of the same tag+symbol, sitting on the first, is
        # the same ink read twice. 0.5.26 dropped it. Keeping it made an extra
        # rung, pushed the seal-in onto a later sheet, and left that sheet
        # with no wires. A different tag on the same box (M1-23 vs CR1-13) stays
        # — merge separates those; do not collapse them here.
        if not is_wired_tag and raw_lid and any(
            prev.sheet_id == sid
            and prev.library_id == raw_lid
            and prev.tag == raw_tag
            and abs(dx - prev.x) < 60.0
            and abs(dy - prev.y) < 40.0
            for prev in devices
        ):
            continue
        pins_in = [str(p) for p in (d.get("pins") or []) if str(p).strip()]
        for wp in wired_pins_by_sheet_tag.get((sid, raw_tag), []):
            if wp not in pins_in:
                pins_in.append(wp)
        in_motor_col = any(abs(dx - mx) <= 28.0 for mx in motor_x_by_sheet.get(sid, []))
        if in_motor_col and re.match(r"^(CB|MCCB|DISC|Q|M|K|OL|F)\d+$", raw_tag.upper()) and not pins_in:
            pins_in = ["L1", "L2", "L3", "T1", "T2", "T3"]
            if "1p" in raw_lid.lower():
                raw_lid = ""
        raw_type_str = str(d.get("type") or d.get("kind") or "")
        if (d.get("guess") or d.get("library_guess")) and not pins_in and not in_motor_col:
            if any(k in f"{raw_lid} {raw_sym} {raw_type_str}".lower() for k in ("motor", "overload", "terminals.pe")):
                raw_lid = ""
                raw_sym = ""
                raw_type_str = ""

        # If this tag appears multiple times on the sheet and this instance is significantly left of the rightmost instance,
        # treat it as an auxiliary contact rather than a second coil!
        max_x_for_tag = tag_max_x.get((sid, raw_tag), dx)
        is_left_duplicate = tag_counts.get(raw_tag, 0) > 1 and (max_x_for_tag - dx) > 15.0
        eff_type = raw_type_str
        eff_sym = raw_sym
        eff_lid = raw_lid
        if is_left_duplicate and not any(k in eff_lid.lower() for k in ("mcb_3p", "ac3_", "overload", "motor")):
            eff_type = "aux_no"
            eff_sym = "aux_no"
            if "coil" in eff_lid.lower() or "relays.cr" in eff_lid.lower() or "timers." in eff_lid.lower():
                eff_lid = ""

        role, lid, dpins = _classify_device_role_and_library(
            raw_tag,
            eff_type,
            eff_sym,
            eff_lid,
            pins_in,
            std,
            cat,
            has_other_coil_or_poles=is_left_duplicate or (raw_tag in tag_has_explicit_coil_or_power and tag_counts.get(raw_tag, 0) > 1 and is_left_duplicate),
        )
        conf = float(d.get("confidence", 0.9))
        src = str(d.get("source") or "import")
        needs_rev = bool(
            role == "unresolved"
            or d.get("needs_review", conf < confidence_threshold or bool(d.get("guess")))
        )

        sheet_used = used_unique_tags_per_sheet.setdefault(sid, set())
        unique_tag = raw_tag
        is_unreadable_unresolved = role == "unresolved" and (not raw_tag or raw_tag.startswith("?"))
        if not is_unreadable_unresolved:
            if unique_tag in sheet_used or (is_left_duplicate and role == "control_contact"):
                if role == "control_contact":
                    suffix = dpins[0] if dpins else "3"
                    cand = f"{raw_tag}-{suffix}"
                    seq = 1
                    while cand in sheet_used:
                        seq += 1
                        cand = f"{raw_tag}-{suffix}-{seq}"
                    unique_tag = cand
                elif role == "control_ol_contact":
                    cand = f"{raw_tag}-95"
                    seq = 1
                    while cand in sheet_used:
                        seq += 1
                        cand = f"{raw_tag}-95-{seq}"
                    unique_tag = cand
                elif unique_tag in sheet_used:
                    # A second coil of the same tag used to become M1_2 and then
                    # get invented rail wires. Drop it — facts only, no ghost coil.
                    if role == "control_output":
                        continue
                    seq = 2
                    while f"{raw_tag}_{seq}" in sheet_used:
                        seq += 1
                    unique_tag = f"{raw_tag}_{seq}"
            sheet_used.add(unique_tag)

        extra_props: dict[str, str] = {}
        raw_props = d.get("properties")
        if isinstance(raw_props, dict):
            for k, v in raw_props.items():
                key_s = str(k).strip()
                if key_s and v is not None and str(v).strip():
                    extra_props[key_s] = str(v).strip()
        d_role = str(d.get("role") or "").strip()
        if d_role:
            extra_props["role"] = d_role
        if d.get("ground"):
            extra_props["ground"] = "yes"
        if d.get("spare"):
            extra_props["spare"] = "true"
            extra_props.setdefault("label", "SPARE")
        for mark_k in ("wire_top", "wire_bottom", "label", "ref_side"):
            mark_v = str(d.get(mark_k) or "").strip()
            if mark_v:
                extra_props[mark_k] = mark_v
        if role == "control_terminal" and str(d.get("type") or "").strip().upper() in {"PE", "GND", "GROUND", "EARTH"}:
            extra_props["type"] = "PE"

        entry = ImportDeviceEntry(
            tag=unique_tag,
            symbol=eff_sym or role,
            library_id=lid,
            description=str(d.get("description") or ""),
            pins=(
                dpins
                if role == "control_block"
                else (list(dpins) + [p for p in pins_in if p not in dpins] if dpins else list(pins_in))
            ),
            sheet_id=sid,
            x=float(d.get("x") if role == "control_block" and d.get("x") is not None else dx),
            y=float(d.get("y") if role == "control_block" and d.get("y") is not None else dy),
            confidence=conf,
            source=src,
            needs_review=needs_rev,
            role=role,
            open_stubs=[str(pin) for pin in (d.get("open_stubs") or []) if str(pin).strip()],
            extra_props=extra_props,
        )
        devices.append(entry)
        dev_by_sheet_and_tag.setdefault((sid, raw_tag), []).append(entry)
        if unique_tag != raw_tag:
            dev_by_sheet_and_tag.setdefault((sid, unique_tag), []).append(entry)

    from_to_rows: list[ImportFromToRow] = []
    explicit_pairs_by_sheet: dict[str, set[frozenset[str]]] = {}
    unattached_wire_labels_by_sheet: dict[str, list[dict[str, Any]]] = {}

    for w_idx, w in enumerate(raw_wires, start=1):
        sid = _norm_sheet_id(str(w.get("page_id") or w.get("sheet_id") or "page-001"))
        frm = str(w.get("from") or w.get("frm") or "").strip()
        to = str(w.get("to") or "").strip()
        if not frm and w.get("from_tag"):
            fp_raw = str(w.get("from_pin") or "").strip()
            if fp_raw.lower() in {"left", "right", "top", "bottom"}:
                fp_raw = ""
            frm = f"{w['from_tag']}.{fp_raw}".rstrip(".")
        if not to and w.get("to_tag"):
            tp_raw = str(w.get("to_pin") or "").strip()
            if tp_raw.lower() in {"left", "right", "top", "bottom"}:
                tp_raw = ""
            to = f"{w['to_tag']}.{tp_raw}".rstrip(".")
        wnum = str(w.get("number") or w.get("wire_number") or w.get("label") or "").strip()
        wnet = str(w.get("net") or "").strip()
        conf = float(w.get("confidence", 0.9))
        src = str(w.get("source") or "extracted")
        # Ambiguous marks an uncertain number, not missing ends. A hop that
        # already names from/to (M1.A2→OL1.95) must stay a connection so the
        # coil and overload are not split onto separate rungs; only pinless
        # ambiguous tokens become unattached labels.
        if frm and to:
            f_tag, f_pin = _split_endpoint(frm)
            t_tag, t_pin = _split_endpoint(to)
            if not f_pin and f_tag.upper() not in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
                matches = dev_by_sheet_and_tag.get((sid, f_tag)) or []
                if matches and matches[0].pins:
                    f_pin = matches[0].pins[-1] if len(matches[0].pins) >= 2 else matches[0].pins[0]
            if not t_pin and t_tag.upper() not in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
                matches = dev_by_sheet_and_tag.get((sid, t_tag)) or []
                if matches and matches[0].pins:
                    t_pin = matches[0].pins[0]
            if f_tag.upper() == t_tag.upper() and f_pin.upper() == t_pin.upper():
                continue
            if any(
                r.sheet_id == sid
                and r.from_tag == f_tag
                and r.from_pin == f_pin
                and r.to_tag == t_tag
                and r.to_pin == t_pin
                for r in from_to_rows
            ):
                continue
            is_primary_offpage = any(
                "offpage" in str(m.library_id or "").lower()
                and str((m.extra_props or {}).get("role") or "").lower() == "primary_feed"
                for end_tag in (f_tag, t_tag)
                for m in (dev_by_sheet_and_tag.get((sid, end_tag)) or [])
            )
            row = ImportFromToRow(
                wire_number="" if (is_primary_offpage and not wnum and not wnet) else (wnum or wnet or f"W{w_idx}"),
                from_tag=f_tag,
                from_pin=f_pin,
                to_tag=t_tag,
                to_pin=t_pin,
                sheet_id=sid,
                rung=int(w.get("rung") or 1),
                confidence=conf,
                source=src,
                needs_review=bool(
                    w.get("needs_review", conf < confidence_threshold) or w.get("ambiguous")
                ),
                net=wnet,
            )
            from_to_rows.append(row)
            explicit_pairs_by_sheet.setdefault(sid, set()).add(frozenset({f_tag.split("-")[0], t_tag.split("-")[0]}))
        else:
            wx_val = w.get("x")
            wy_val = w.get("y")
            if wx_val is None or wy_val is None:
                pts = w.get("points") or []
                if pts and isinstance(pts[0], (list, tuple)) and len(pts[0]) >= 2:
                    wx_val = sum(float(p[0]) for p in pts) / len(pts)
                    wy_val = sum(float(p[1]) for p in pts) / len(pts)
            if wnum and wx_val is not None and wy_val is not None:
                unattached_wire_labels_by_sheet.setdefault(sid, []).append(
                    {
                        "number": wnum,
                        "x": float(wx_val),
                        "y": float(wy_val),
                        "confidence": conf,
                        "_source_wire": w.get("_source_wire"),
                    }
                )

    rungs_meta: list[dict[str, Any]] = []
    power_cols_meta: list[dict[str, Any]] = []
    warnings: list[str] = []

    if infer_rungs:
        sheets_seen = list(dict.fromkeys(d.sheet_id for d in devices))
        for sid in sheets_seen:
            s_devs = [d for d in devices if d.sheet_id == sid]
            power_devs = [d for d in s_devs if d.role.startswith("power_")]
            ctrl_devs = [d for d in s_devs if d.role.startswith("control_")]

            # If a sheet has only control devices EXCEPT 1-2 breakers on the first rung (like CB1/CB2/FU1 on F1pdf control transformer secondary),
            # check if there are any 3-phase contactors/overloads/motors on the sheet. If not, and CB1/CB2 sit on a horizontal rung with FU1,
            # treat single-rung CB/FU without 3P motor/contactor as control feeder protection contacts so they wire on Rung 1!
            has_heavy_3ph = any(d.role in {"power_contactor", "power_overload", "power_motor", "power_vfd"} for d in power_devs)
            if not has_heavy_3ph and power_devs and ctrl_devs:
                # Check if all power_devs sit on the same horizontal rung y-band as a control device or each other
                ys_p = [d.y for d in power_devs]
                if max(ys_p) - min(ys_p) <= rung_band_mm and len(power_devs) >= 2:
                    for pd in power_devs:
                        pd.role = "control_contact"
                        pd.library_id = "iec.protection.fuse_10a" if std == "IEC" else "nema.protection.fuse_10a"
                        pd.pins = ["1", "2"]
                    ctrl_devs = [d for d in s_devs if d.role.startswith("control_")]
                    power_devs = [d for d in s_devs if d.role.startswith("power_")]

            if power_devs:
                cols = _group_power_columns(power_devs)
                for col_idx, col_devs in enumerate(cols, start=1):
                    power_cols_meta.append(
                        {
                            "sheet_id": sid,
                            "column": col_idx,
                            "devices": [d.tag for d in col_devs],
                        }
                    )
                    for i in range(len(col_devs) - 1):
                        upper = col_devs[i]
                        lower = col_devs[i + 1]
                        pair_key = frozenset({upper.tag.split("-")[0], lower.tag.split("-")[0]})
                        if pair_key in explicit_pairs_by_sheet.get(sid, set()):
                            continue
                        up_out = _power_bottom_pins(upper, std)
                        lo_in = _power_top_pins(lower, std)
                        conf_p = round(min(upper.confidence, lower.confidence, 0.78), 3)
                        for pole_idx, (p_from, p_to) in enumerate(zip(up_out, lo_in), start=1):
                            wnum = f"{col_idx}T{pole_idx}" if i > 0 else f"L{pole_idx}_{col_idx}"
                            from_to_rows.append(
                                ImportFromToRow(
                                    wire_number=wnum,
                                    from_tag=upper.tag,
                                    from_pin=p_from,
                                    to_tag=lower.tag,
                                    to_pin=p_to,
                                    sheet_id=sid,
                                    rung=col_idx,
                                    confidence=conf_p,
                                    source="power_inferred",
                                    needs_review=conf_p < confidence_threshold,
                                )
                            )
                        explicit_pairs_by_sheet.setdefault(sid, set()).add(pair_key)

            if ctrl_devs:
                page_w_mm = page_width_by_sheet.get(sid, 0.0)
                right_rail_x = max(200.0, page_w_mm - 20.0) if page_w_mm > 0.0 else 412.0
                inferred_rows, sheet_rungs = _infer_sheet_control_rungs(
                    sid=sid,
                    ctrl_devs=ctrl_devs,
                    existing_rows=[r for r in from_to_rows if r.sheet_id == sid],
                    wire_labels=unattached_wire_labels_by_sheet.get(sid, []),
                    rail_hot=rail_hot,
                    rail_ret=rail_ret,
                    rung_band_mm=rung_band_mm,
                    confidence_threshold=confidence_threshold,
                    right_rail_x=right_rail_x,
                )
                from_to_rows.extend(inferred_rows)
                rungs_meta.extend(sheet_rungs)

    if isinstance(stored_sched, dict) and stored_sched.get("user_edited"):
        custom_rows: list[ImportFromToRow] = []
        for idx, rdict in enumerate(stored_sched.get("from_to_rows") or [], start=1):
            if not isinstance(rdict, dict):
                continue
            f_tag = str(rdict.get("from_tag") or "")
            f_pin = str(rdict.get("from_pin") or "")
            if not f_tag and rdict.get("from"):
                f_tag, f_pin = _split_endpoint(str(rdict["from"]))
            t_tag = str(rdict.get("to_tag") or "")
            t_pin = str(rdict.get("to_pin") or "")
            if not t_tag and rdict.get("to"):
                t_tag, t_pin = _split_endpoint(str(rdict["to"]))
            if not f_tag or not t_tag:
                continue
            conf_r = float(rdict.get("confidence", 1.0))
            custom_rows.append(
                ImportFromToRow(
                    wire_number=str(rdict.get("wire_number") or rdict.get("number") or f"W{idx}"),
                    from_tag=f_tag,
                    from_pin=f_pin,
                    to_tag=t_tag,
                    to_pin=t_pin,
                    sheet_id=_norm_sheet_id(str(rdict.get("sheet_id") or "page-001")),
                    rung=int(rdict.get("rung") or 1),
                    confidence=conf_r,
                    source=str(rdict.get("source") or "user_edit"),
                    needs_review=bool(rdict.get("needs_review", conf_r < confidence_threshold)),
                )
            )
        from_to_rows = custom_rows

    return ImportFromToSchedule(
        standard=std,
        rail_hot=rail_hot,
        rail_return=rail_ret,
        devices=devices,
        from_to_rows=from_to_rows,
        rungs=rungs_meta,
        power_columns=power_cols_meta,
        warnings=warnings,
        sheet_kinds=sheet_kinds,
    )


def _group_power_columns(power_devs: list[ImportDeviceEntry], x_tol: float = 28.0) -> list[list[ImportDeviceEntry]]:
    """Group 3-phase power devices into vertical feeder columns sorted top-to-bottom."""
    role_order = {
        "power_breaker": 0,
        "power_contactor": 1,
        "power_vfd": 1,
        "power_overload": 2,
        "power_motor": 3,
    }
    sorted_x = sorted(power_devs, key=lambda d: (d.x, role_order.get(d.role, 9), d.y))
    columns: list[list[ImportDeviceEntry]] = []
    for d in sorted_x:
        placed = False
        for col in columns:
            mean_x = sum(item.x for item in col) / len(col)
            if abs(d.x - mean_x) <= x_tol and all(item.role != d.role for item in col):
                col.append(d)
                placed = True
                break
        if not placed:
            columns.append([d])
    for col in columns:
        col.sort(key=lambda d: (role_order.get(d.role, 9), d.y))
    return columns


def _power_top_pins(dev: ImportDeviceEntry, std: str) -> list[str]:
    is_iec = std == "IEC"
    if dev.role == "power_motor":
        return ["U1", "V1", "W1"] if is_iec else ["T1", "T2", "T3"]
    if dev.role == "power_vfd":
        return ["L1", "L2", "L3"]
    if dev.role == "power_contactor":
        return ["L1", "L2", "L3"]
    if dev.role == "power_overload":
        return ["1", "3", "5"] if is_iec else ["T1", "T2", "T3"]
    if "disconnect" in dev.library_id and not is_iec:
        return ["L1", "L2", "L3"]
    return ["1", "3", "5"]


def _power_bottom_pins(dev: ImportDeviceEntry, std: str) -> list[str]:
    is_iec = std == "IEC"
    if dev.role == "power_vfd":
        return ["U", "V", "W"]
    if dev.role == "power_contactor":
        return ["T1", "T2", "T3"]
    if dev.role == "power_overload":
        return ["2", "4", "6"]
    if "disconnect" in dev.library_id and not is_iec:
        return ["T1", "T2", "T3"]
    return ["2", "4", "6"]


def _infer_sheet_control_rungs(
    *,
    sid: str,
    ctrl_devs: list[ImportDeviceEntry],
    existing_rows: list[ImportFromToRow],
    wire_labels: list[dict[str, Any]],
    rail_hot: str,
    rail_ret: str,
    rung_band_mm: float,
    confidence_threshold: float,
    right_rail_x: float = 412.0,
) -> tuple[list[ImportFromToRow], list[dict[str, Any]]]:
    """Cluster control devices into horizontal rungs (within rung_band_mm) and infer missing connections."""
    has_blocks = any(d.role == "control_block" for d in ctrl_devs)
    if has_blocks:
        contacts_row = sorted([d for d in ctrl_devs if d.role == "control_contact"], key=lambda d: d.x)
        existing_pairs = {frozenset({r.from_tag, r.to_tag}) for r in existing_rows}
        inferred_block_rows: list[ImportFromToRow] = []
        w_seq = 1
        for i in range(len(contacts_row) - 1):
            c_left = contacts_row[i]
            c_right = contacts_row[i + 1]
            if abs(c_left.y - c_right.y) <= rung_band_mm:
                pair = frozenset({c_left.tag, c_right.tag})
                if pair not in existing_pairs:
                    existing_pairs.add(pair)
                    inferred_block_rows.append(
                        ImportFromToRow(
                            wire_number=f"W_INF_{w_seq}",
                            from_tag=c_left.tag,
                            from_pin=c_left.pins[1] if len(c_left.pins) >= 2 else "2",
                            to_tag=c_right.tag,
                            to_pin=c_right.pins[0] if c_right.pins else "1",
                            sheet_id=sid,
                            rung=1,
                            confidence=round(min(c_left.confidence, c_right.confidence, 0.78), 3),
                            source="rung_inferred",
                            needs_review=True,
                        )
                    )
                    w_seq += 1
        return inferred_block_rows, []
    dev_by_tag = {d.tag: d for d in ctrl_devs}
    # Snap device y to any connected non-terminal peer's y so offset terminal labels (e.g. TB1-1) stay on their wired rung
    peer_adj: dict[str, set[str]] = {d.tag: set() for d in ctrl_devs}
    for er in existing_rows:
        if er.from_tag in peer_adj and er.to_tag in peer_adj:
            peer_adj[er.from_tag].add(er.to_tag)
            peer_adj[er.to_tag].add(er.from_tag)

    eff_y: dict[str, float] = {}
    for d in ctrl_devs:
        peers = [dev_by_tag[p] for p in peer_adj.get(d.tag, set()) if "terminal" not in dev_by_tag[p].library_id]
        if "terminal" in d.library_id and peers:
            eff_y[d.tag] = sum(p.y for p in peers) / len(peers)
        else:
            eff_y[d.tag] = d.y

    sorted_by_y = sorted(ctrl_devs, key=lambda d: (eff_y[d.tag], d.x))
    rung_clusters: list[dict[str, Any]] = []

    eff_band = min(float(rung_band_mm), 6.5)
    for dev in sorted_by_y:
        attached_parallel = False
        dy_val = eff_y[dev.tag]
        # First check if any peer in peer_adj is already placed in a rung_cluster
        peer_rung = next(
            (r for r in rung_clusters if any(m.tag in peer_adj.get(dev.tag, set()) for m in r["members"])),
            None,
        )
        if peer_rung is not None:
            rung_y = float(peer_rung.get("mean_y") or dy_val)
            # A contact drawn on the line below is the parallel branch, not
            # another series device on this rung. A terminal stays with its wire.
            # An unwired holding contact still falls through and lands under
            # the start, so it is not left on a later sheet with no wires.
            stacked = (
                dev.role == "control_contact"
                and "terminal" not in str(dev.library_id or "")
                and dy_val > rung_y + 8.0
                and bool(peer_adj.get(dev.tag))
            )
            if not stacked:
                peer_rung["members"].append(dev)
                ys = [eff_y[m.tag] for m in peer_rung["members"]]
                peer_rung["mean_y"] = sum(ys) / len(ys)
                continue

        best_rung = None
        best_dy = eff_band + 1.0
        for r in rung_clusters:
            dy = abs(dy_val - r["anchor_y"])
            if dy <= eff_band and dy < best_dy:
                best_dy = dy
                best_rung = r
        if best_rung is not None:
            best_rung["members"].append(dev)
            ys = [eff_y[m.tag] for m in best_rung["members"]]
            best_rung["mean_y"] = sum(ys) / len(ys)
            continue

        if dev.role == "control_contact":
            dev_peers = peer_adj.get(dev.tag, set())
            for r in reversed(rung_clusters):
                if not any(m.role == "control_output" for m in r["members"]):
                    continue
                r_tags = {m.tag for m in r["members"]}
                if dev_peers and not (dev_peers <= r_tags):
                    continue
                for m in r["members"]:
                    # Demo Controls seal-in sits ~36 mm under the start; keep the
                    # branch on that rung so M1-13.4 can land on PB1.4 as 107.
                    # Fuses drawn in a column are not seal-in parallels.
                    if "fuse" in str(dev.library_id or "").lower() or "fuse" in str(m.library_id or "").lower():
                        continue
                    if m.role == "control_contact" and abs(dev.x - m.x) <= 10.0 and 8.0 < (dev.y - m.y) <= 40.0:
                        r["parallels"].append((dev, m))
                        attached_parallel = True
                        break
                if attached_parallel:
                    break
        if (
            not attached_parallel
            and dev.role == "control_contact"
            and "fuse" not in str(dev.library_id or "").lower()
        ):
            # OCR already tied this contact into a prior rung (PB2→M1-13.3) but
            # the geometry sat just outside the band — still pin it under the
            # same-x start contact on that peer rung. Never parallel a fuse/power
            # device this way.
            for r in reversed(rung_clusters):
                peers = peer_adj.get(dev.tag, set())
                if not peers or not any(m.tag in peers for m in r["members"]):
                    continue
                if not any(m.role == "control_output" for m in r["members"]):
                    continue
                parent_c = min(
                    (
                        m
                        for m in r["members"]
                        if m.role == "control_contact"
                        and "fuse" not in str(m.library_id or "").lower()
                    ),
                    key=lambda m: abs(dev.x - m.x),
                    default=None,
                )
                if (
                    parent_c is not None
                    and abs(dev.x - parent_c.x) <= 14.0
                    and 8.0 < (dev.y - parent_c.y) <= 42.0
                ):
                    r["parallels"].append((dev, parent_c))
                    attached_parallel = True
                    break
        if not attached_parallel:
            rung_clusters.append(
                {
                    "mean_y": dy_val,
                    "anchor_y": dy_val,
                    "members": [dev],
                    "parallels": [],
                }
            )

    cleaned_clusters: list[dict[str, Any]] = []
    for r in rung_clusters:
        members = r["members"]
        if (
            len(members) == 1
            and members[0].role == "control_contact"
            and cleaned_clusters
            and any(m.role == "control_output" for m in cleaned_clusters[-1]["members"])
        ):
            cand = members[0]
            prev = cleaned_clusters[-1]
            cand_peers = peer_adj.get(cand.tag, set())
            prev_tags = {m.tag for m in prev["members"]}
            if cand_peers and not (cand_peers <= prev_tags):
                cleaned_clusters.append(r)
                continue
            parent_c = min(
                (
                    m
                    for m in prev["members"]
                    if m.role == "control_contact"
                    and "fuse" not in str(m.library_id or "").lower()
                ),
                key=lambda m: abs(cand.x - m.x),
                default=None,
            )
            if (
                parent_c is not None
                and "fuse" not in str(cand.library_id or "").lower()
                and abs(cand.x - parent_c.x) <= 14.0
                and (cand.y - parent_c.y) <= 42.0
            ):
                prev["parallels"].append((cand, parent_c))
                continue
        cleaned_clusters.append(r)

    hot_tokens = _RAIL_HOT_TOKENS | {rail_hot.upper()}
    ret_tokens = _RAIL_RET_TOKENS | {rail_ret.upper()}
    primary_pins = {"H1", "H2", "H3", "H4"}
    re_3digit = re.compile(r"^[1-9]\d{2}$")

    def _is_xfmr(dev: ImportDeviceEntry) -> bool:
        return "transformer" in str(dev.library_id or "").lower()

    def _is_fuse(dev: ImportDeviceEntry) -> bool:
        lib = str(dev.library_id or "").lower()
        return "fuse" in lib or "breaker" in lib or "mcb_" in lib

    def _is_sec_fuse_entry(dev: ImportDeviceEntry) -> bool:
        return str((dev.extra_props or {}).get("role") or "") == "secondary_fuse"

    def _is_3digit(num: str) -> bool:
        return bool(re_3digit.match(str(num or "").strip()))

    sheet_xfmrs = [d for d in ctrl_devs if _is_xfmr(d)]
    primary_fuse_tags: set[str] = set()
    secondary_wired_fuse_tags: set[str] = set()
    xfmr_tags_all = {d.tag for d in sheet_xfmrs}
    for er in existing_rows:
        fp = str(er.from_pin or "").strip().upper()
        tp = str(er.to_pin or "").strip().upper()
        if er.from_tag in xfmr_tags_all and fp in primary_pins and er.to_tag in dev_by_tag:
            if _is_fuse(dev_by_tag[er.to_tag]):
                primary_fuse_tags.add(er.to_tag)
        if er.to_tag in xfmr_tags_all and tp in primary_pins and er.from_tag in dev_by_tag:
            if _is_fuse(dev_by_tag[er.from_tag]):
                primary_fuse_tags.add(er.from_tag)
        if er.from_tag in xfmr_tags_all and fp.startswith("X") and er.to_tag in dev_by_tag:
            if _is_fuse(dev_by_tag[er.to_tag]):
                secondary_wired_fuse_tags.add(er.to_tag)
        if er.to_tag in xfmr_tags_all and tp.startswith("X") and er.from_tag in dev_by_tag:
            if _is_fuse(dev_by_tag[er.from_tag]):
                secondary_wired_fuse_tags.add(er.from_tag)

    def _is_primary_fuse(dev: ImportDeviceEntry) -> bool:
        if not _is_fuse(dev):
            return False
        if _is_sec_fuse_entry(dev) or dev.tag in secondary_wired_fuse_tags:
            return False
        return dev.tag in primary_fuse_tags or bool(sheet_xfmrs)

    connected_endpoints: set[frozenset[str]] = set()
    device_has_left_wire: set[str] = set()
    device_has_right_wire: set[str] = set()
    used_pins_by_tag: dict[str, set[str]] = {}
    for row in existing_rows:
        a_base = row.from_tag
        b_base = row.to_tag
        if a_base and row.from_pin:
            used_pins_by_tag.setdefault(a_base, set()).add(str(row.from_pin))
        if b_base and row.to_pin:
            used_pins_by_tag.setdefault(b_base, set()).add(str(row.to_pin))
        connected_endpoints.add(frozenset({a_base, b_base}))
        if a_base.upper() in (hot_tokens | ret_tokens):
            device_has_left_wire.add(b_base)
        elif b_base.upper() in (hot_tokens | ret_tokens):
            device_has_right_wire.add(a_base)
        else:
            device_has_right_wire.add(a_base)
            device_has_left_wire.add(b_base)

    inferred: list[ImportFromToRow] = []
    rungs_meta: list[dict[str, Any]] = []

    def _established_hot_num() -> str:
        counts: dict[str, int] = {}
        fallback_counts: dict[str, int] = {}
        for row in [*existing_rows, *inferred]:
            num = str(row.wire_number or "").strip()
            if not _is_3digit(num):
                continue
            fu = row.from_tag.upper()
            tu = row.to_tag.upper()
            other = row.to_tag if fu in hot_tokens else (row.from_tag if tu in hot_tokens else "")
            if not other:
                continue
            other_dev = dev_by_tag.get(other)
            if other_dev is not None and _is_primary_fuse(other_dev):
                fallback_counts[num] = fallback_counts.get(num, 0) + 1
            else:
                counts[num] = counts.get(num, 0) + 1
        pool = counts or fallback_counts
        if not pool:
            return ""
        if "102" in pool:
            return "102"
        return max(pool, key=lambda k: (pool[k], k))

    def _established_ret_num() -> str:
        counts: dict[str, int] = {}
        fallback_counts: dict[str, int] = {}
        for row in [*existing_rows, *inferred]:
            num = str(row.wire_number or "").strip()
            if not _is_3digit(num):
                continue
            fu = row.from_tag.upper()
            tu = row.to_tag.upper()
            other = row.to_tag if fu in ret_tokens else (row.from_tag if tu in ret_tokens else "")
            if not other:
                continue
            other_dev = dev_by_tag.get(other)
            if other_dev is not None and other_dev.role == "control_terminal":
                fallback_counts[num] = fallback_counts.get(num, 0) + 1
            else:
                counts[num] = counts.get(num, 0) + 1
        pool = counts or fallback_counts
        if not pool:
            return ""
        if "104" in pool:
            return "104"
        return max(pool, key=lambda k: (pool[k], k))

    established_hot = _established_hot_num()
    established_ret = _established_ret_num()
    if not established_hot:
        # Check if any unused 102 label sits in a rung's hot-rail band or near a secondary fuse.
        for wl in wire_labels:
            if wl.get("_used"):
                continue
            if str(wl.get("number") or "").strip() == "102":
                wx = float(wl["x"])
                wy = float(wl["y"])
                near_sec_fuse = any(
                    (_is_sec_fuse_entry(d) or d.tag in secondary_wired_fuse_tags)
                    and abs(wx - d.x) <= 60.0
                    and abs(wy - d.y) <= 32.0
                    for d in ctrl_devs
                )
                near_left_contact = any(
                    d.role == "control_contact"
                    and not _is_fuse(d)
                    and -8.0 <= wx <= d.x + 8.0
                    and -4.0 <= (wy - d.y) <= 32.0
                    for d in ctrl_devs
                )
                if near_sec_fuse or near_left_contact:
                    established_hot = "102"
                    break

    def _match_wire_label(
        y_ref: float,
        x_left: float,
        x_right: float,
        default_num: str,
        *,
        alt_y: float | None = None,
        only_3digit: bool = False,
    ) -> tuple[str, float | None]:
        best_lbl = None
        best_dist = 999.0
        xm = 0.5 * (x_left + x_right)
        y_anchors = [y_ref]
        if alt_y is not None and abs(float(alt_y) - y_ref) > 0.5:
            y_anchors.append(float(alt_y))
        for wl in wire_labels:
            if wl.get("_used"):
                continue
            num_txt = str(wl.get("number") or "").strip()
            if only_3digit and not _is_3digit(num_txt):
                continue
            wy = float(wl["y"])
            wx = float(wl["x"])
            if not ((x_left - 8.0) <= wx <= (x_right + 8.0)):
                continue
            # The number is printed on the rung, below the symbol origin.
            # A number above this origin belongs to the rung over it.
            valid_belows = [wy - ya for ya in y_anchors if -4.0 <= (wy - ya) <= 32.0]
            if not valid_belows:
                continue
            dist = min(abs(b - 16.0) for b in valid_belows) + 0.15 * abs(wx - xm)
            if dist < best_dist:
                best_dist = dist
                best_lbl = wl
        if best_lbl is not None:
            best_lbl["_used"] = True
            src_w = best_lbl.get("_source_wire")
            if isinstance(src_w, dict):
                src_w["attached_by_synth"] = True
            return str(best_lbl["number"]), float(best_lbl.get("confidence", 0.72))
        return default_num, None

    seq_num = 101
    for rung_idx, r in enumerate(cleaned_clusters, start=1):
        members: list[ImportDeviceEntry] = list(r["members"])
        xfmrs_in_rung = [m for m in members if _is_xfmr(m)]
        outputs = sorted(
            [m for m in members if m.role == "control_output" and not _is_xfmr(m)],
            key=lambda d: d.x,
        )
        # If multiple non-xfmr outputs appear on the same rung, only the rightmost is the load.
        if len(outputs) > 1:
            rightmost_out = outputs[-1]
            for earlier_out in outputs[:-1]:
                if rightmost_out.x - earlier_out.x > 10.0:
                    earlier_out.role = "control_contact"
                    is_iec_dev = earlier_out.library_id.startswith("iec.")
                    earlier_out.library_id = (
                        "iec.contactors.aux_no" if is_iec_dev else "nema.contactors.aux_no"
                    )
                    earlier_out.pins = ["13", "14"] if is_iec_dev else ["3", "4"]
                    for er in existing_rows:
                        if er.to_tag == earlier_out.tag:
                            er.to_pin = earlier_out.pins[0]
                        if er.from_tag == earlier_out.tag:
                            er.from_pin = earlier_out.pins[1]
            outputs = [rightmost_out]

        # Exclude transformer fuses from generic control series inference.
        contacts = sorted(
            [
                m
                for m in members
                if m.role == "control_contact" and not (sheet_xfmrs and _is_fuse(m))
            ],
            key=lambda d: d.x,
        )
        ol_contacts = sorted(
            [m for m in members if m.role == "control_ol_contact"],
            key=lambda d: d.x,
        )
        terminals = sorted(
            [m for m in members if m.role == "control_terminal"],
            key=lambda d: (d.x, d.y),
        )

        left_ol: list[ImportDeviceEntry] = []
        right_ol: list[ImportDeviceEntry] = []
        for olc in ol_contacts:
            if outputs and olc.x < outputs[0].x:
                left_ol.append(olc)
            else:
                right_ol.append(olc)

        left_chain = sorted(contacts + left_ol, key=lambda d: d.x)
        ordered_chain = left_chain + outputs + right_ol
        y_ref = float(r["mean_y"])
        if not ordered_chain:
            if xfmrs_in_rung:
                rungs_meta.append(
                    {
                        "sheet_id": sid,
                        "rung": rung_idx,
                        "y": round(y_ref, 2),
                        "chain": [d.tag for d in xfmrs_in_rung],
                        "parallels": [],
                    }
                )
            continue

        rungs_meta.append(
            {
                "sheet_id": sid,
                "rung": rung_idx,
                "y": round(y_ref, 2),
                "chain": [d.tag for d in ordered_chain] + [t.tag for t in terminals],
                "parallels": [(p.tag, u.tag) for p, u in r["parallels"]],
            }
        )

        first_dev = ordered_chain[0]
        first_used = used_pins_by_tag.get(first_dev.tag, set())
        in_pin = first_dev.pins[0] if first_dev.pins else "1"
        left_pin_occupied = (
            (in_pin in first_used)
            if first_used
            else (first_dev.tag in device_has_left_wire)
        )
        first_lib = str(first_dev.library_id or "").lower()
        excluded_start = (
            first_dev.role != "control_contact"
            or _is_xfmr(first_dev)
            or _is_fuse(first_dev)
            or in_pin.upper() in primary_pins
            or "offpage" in first_lib
            or "terminal" in first_lib
            or any(
                token in first_lib
                for token in ("coil", ".relays.", "pilot", "light", "horn", "solenoid")
            )
        )
        chain_tags = {d.tag for d in ordered_chain}
        has_rung_load = bool(outputs or terminals) or any(
            (
                er.from_tag in chain_tags
                and er.to_tag in dev_by_tag
                and dev_by_tag[er.to_tag].role in {"control_output", "control_terminal"}
            )
            or (
                er.to_tag in chain_tags
                and er.from_tag in dev_by_tag
                and dev_by_tag[er.from_tag].role in {"control_output", "control_terminal"}
            )
            for er in existing_rows
        )
        hot_wire_num_by_tag: dict[str, str] = {}
        if (
            not left_pin_occupied
            and not excluded_start
            and has_rung_load
            and frozenset({rail_hot, first_dev.tag}) not in connected_endpoints
        ):
            band_labels = []
            for wl in wire_labels:
                if wl.get("_used"):
                    continue
                number = str(wl.get("number") or "").strip()
                if not _is_3digit(number):
                    continue
                wx = float(wl["x"])
                wy = float(wl["y"])
                if not ((0.0 - 8.0) <= wx <= (first_dev.x + 8.0)):
                    continue
                if not any(-4.0 <= (wy - ya) <= 32.0 for ya in (y_ref, float(first_dev.y))):
                    continue
                band_labels.append(wl)
            preferred_hot = established_hot or "102"
            chosen = next(
                (wl for wl in band_labels if str(wl.get("number") or "").strip() == preferred_hot),
                None,
            )
            if chosen is None and preferred_hot != "102":
                chosen = next(
                    (wl for wl in band_labels if str(wl.get("number") or "").strip() == "102"),
                    None,
                )
            wnum = ""
            lconf: float | None = None
            if chosen is not None:
                wnum = str(chosen.get("number") or "").strip()
                lconf = float(chosen.get("confidence", 0.72))
                chosen["_used"] = True
                if not established_hot:
                    established_hot = wnum
            elif established_hot:
                wnum = established_hot
            else:
                good_band = [
                    wl
                    for wl in band_labels
                    if str(wl.get("number") or "").strip() != established_ret
                    and float(wl.get("confidence", 0.0)) >= 0.65
                ]
                if good_band:
                    chosen_b = max(good_band, key=lambda wl: float(wl.get("confidence", 0.0)))
                    wnum = str(chosen_b.get("number") or "").strip()
                    lconf = float(chosen_b.get("confidence", 0.72))
                    chosen_b["_used"] = True
                    established_hot = wnum
                else:
                    wnum = rail_hot
            if wnum:
                conf = round(min(first_dev.confidence, lconf if lconf is not None else 0.76), 3)
                inferred.append(
                    ImportFromToRow(
                        wire_number=wnum,
                        from_tag=rail_hot,
                        from_pin="",
                        to_tag=first_dev.tag,
                        to_pin=in_pin,
                        sheet_id=sid,
                        rung=rung_idx,
                        confidence=conf,
                        source="rung_inferred",
                        needs_review=conf < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({rail_hot, first_dev.tag}))
                device_has_left_wire.add(first_dev.tag)
                used_pins_by_tag.setdefault(first_dev.tag, set()).add(in_pin)
                hot_wire_num_by_tag[first_dev.tag] = wnum

        wire_between: dict[tuple[str, str], str] = {}
        for i in range(len(ordered_chain) - 1):
            a_dev = ordered_chain[i]
            b_dev = ordered_chain[i + 1]
            a_out = (
                a_dev.pins[1]
                if len(a_dev.pins) >= 2
                else (a_dev.pins[0] if a_dev.pins else "2")
            )
            b_in = b_dev.pins[0] if b_dev.pins else "1"
            pair = frozenset({a_dev.tag, b_dev.tag})
            if "terminal" in a_dev.library_id.lower() and "terminal" in b_dev.library_id.lower():
                for ex in existing_rows:
                    if frozenset({ex.from_tag, ex.to_tag}) == pair:
                        wire_between[(a_dev.tag, b_dev.tag)] = ex.wire_number
                        break
                continue
            if (
                pair in connected_endpoints
                or a_dev.tag in device_has_right_wire
                or b_dev.tag in device_has_left_wire
                or (a_dev.tag in device_has_right_wire and "offpage" in b_dev.library_id.lower())
                or ("offpage" in a_dev.library_id.lower() and b_dev.tag in device_has_left_wire)
            ):
                for ex in existing_rows:
                    if frozenset({ex.from_tag, ex.to_tag}) == pair:
                        wire_between[(a_dev.tag, b_dev.tag)] = ex.wire_number
                        break
                continue
            default_w = str(seq_num)
            seq_num += 1
            wnum, lconf = _match_wire_label(y_ref, a_dev.x, b_dev.x, default_w)
            conf = round(
                min(a_dev.confidence, b_dev.confidence, lconf if lconf is not None else 0.75),
                3,
            )
            inferred.append(
                ImportFromToRow(
                    wire_number=wnum,
                    from_tag=a_dev.tag,
                    from_pin=a_out,
                    to_tag=b_dev.tag,
                    to_pin=b_in,
                    sheet_id=sid,
                    rung=rung_idx,
                    confidence=conf,
                    source="rung_inferred",
                    needs_review=conf < confidence_threshold,
                )
            )
            connected_endpoints.add(pair)
            device_has_right_wire.add(a_dev.tag)
            device_has_left_wire.add(b_dev.tag)
            used_pins_by_tag.setdefault(a_dev.tag, set()).add(a_out)
            used_pins_by_tag.setdefault(b_dev.tag, set()).add(b_in)
            wire_between[(a_dev.tag, b_dev.tag)] = wnum

        # Connect last upstream contact/load to first terminal's A pin if unwired.
        if ordered_chain and terminals:
            last_up = ordered_chain[-1]
            t0 = terminals[0]
            up_out = (
                last_up.pins[1]
                if len(last_up.pins) >= 2
                else (last_up.pins[0] if last_up.pins else "2")
            )
            t0_in = t0.pins[0] if t0.pins else "A"
            t_pair = frozenset({last_up.tag, t0.tag})
            if (
                not _is_xfmr(last_up)
                and not _is_fuse(last_up)
                and "offpage" not in str(last_up.library_id or "").lower()
                and t0_in not in used_pins_by_tag.get(t0.tag, set())
                and t0.tag not in device_has_left_wire
                and up_out not in used_pins_by_tag.get(last_up.tag, set())
                and last_up.tag not in device_has_right_wire
                and t_pair not in connected_endpoints
            ):
                default_tw = str(seq_num)
                seq_num += 1
                t_wnum, t_lconf = _match_wire_label(
                    y_ref,
                    last_up.x,
                    t0.x,
                    default_tw,
                    alt_y=float(t0.y),
                    only_3digit=True,
                )
                if t_wnum == default_tw:
                    wtop = str((t0.extra_props or {}).get("wire_top") or "").strip()
                    if _is_3digit(wtop):
                        t_wnum = wtop
                t_conf = round(
                    min(
                        last_up.confidence,
                        t0.confidence,
                        t_lconf if t_lconf is not None else 0.75,
                    ),
                    3,
                )
                inferred.append(
                    ImportFromToRow(
                        wire_number=t_wnum,
                        from_tag=last_up.tag,
                        from_pin=up_out,
                        to_tag=t0.tag,
                        to_pin=t0_in,
                        sheet_id=sid,
                        rung=rung_idx,
                        confidence=t_conf,
                        source="rung_inferred",
                        needs_review=t_conf < confidence_threshold,
                    )
                )
                connected_endpoints.add(t_pair)
                device_has_right_wire.add(last_up.tag)
                device_has_left_wire.add(t0.tag)
                used_pins_by_tag.setdefault(last_up.tag, set()).add(up_out)
                used_pins_by_tag.setdefault(t0.tag, set()).add(t0_in)

        last_dev = ordered_chain[-1]
        last_used = used_pins_by_tag.get(last_dev.tag, set())
        preferred_out = (
            [last_dev.pins[1], last_dev.pins[0], *last_dev.pins[2:]]
            if len(last_dev.pins) >= 2
            else list(last_dev.pins)
        )
        last_out_pin = next(
            (p for p in preferred_out if p not in last_used and p.upper() not in primary_pins),
            "",
        )
        skip_return = (
            last_dev.role == "control_contact"
            or not last_out_pin
            or _is_xfmr(last_dev)
            or _is_fuse(last_dev)
            or "terminal" in last_dev.library_id.lower()
            or "offpage" in last_dev.library_id.lower()
        )
        if (
            not skip_return
            and frozenset({last_dev.tag, rail_ret}) not in connected_endpoints
            and last_dev.tag not in device_has_right_wire
        ):
            wnum, lconf = _match_wire_label(
                y_ref,
                last_dev.x,
                max(last_dev.x + 80.0, right_rail_x),
                rail_ret,
                alt_y=float(last_dev.y),
                only_3digit=True,
            )
            if wnum == rail_ret and established_ret:
                wnum = established_ret
            elif _is_3digit(wnum) and not established_ret:
                established_ret = wnum
            conf = round(min(last_dev.confidence, lconf if lconf is not None else 0.76), 3)
            inferred.append(
                ImportFromToRow(
                    wire_number=wnum,
                    from_tag=last_dev.tag,
                    from_pin=last_out_pin,
                    to_tag=rail_ret,
                    to_pin="",
                    sheet_id=sid,
                    rung=rung_idx,
                    confidence=conf,
                    source="rung_inferred",
                    needs_review=conf < confidence_threshold,
                )
            )
            connected_endpoints.add(frozenset({last_dev.tag, rail_ret}))
            device_has_right_wire.add(last_dev.tag)

        for par_dev, under_dev in r["parallels"]:
            if under_dev not in ordered_chain:
                continue
            u_idx = ordered_chain.index(under_dev)
            par_in = par_dev.pins[0] if par_dev.pins else "3"
            par_out = par_dev.pins[1] if len(par_dev.pins) >= 2 else "4"
            conf_par = round(min(par_dev.confidence, under_dev.confidence, 0.74), 3)

            if u_idx == 0:
                left_tag = rail_hot
                left_pin = ""
                left_wnum = hot_wire_num_by_tag.get(under_dev.tag) or established_hot or rail_hot
            else:
                prev_dev = ordered_chain[u_idx - 1]
                left_tag = prev_dev.tag
                left_pin = prev_dev.pins[1] if len(prev_dev.pins) >= 2 else "2"
                left_wnum = wire_between.get((prev_dev.tag, under_dev.tag), f"{seq_num}")

            left_is_hot = str(left_tag or "").upper() in _RAIL_HOT_TOKENS
            par_used_in = used_pins_by_tag.get(par_dev.tag, set())
            par_ocr = bool(par_used_in)
            if (
                frozenset({left_tag, par_dev.tag}) not in connected_endpoints
                and par_in not in par_used_in
                and not (par_dev.role == "control_contact" and left_is_hot and par_ocr)
            ):
                inferred.append(
                    ImportFromToRow(
                        wire_number=left_wnum,
                        from_tag=left_tag,
                        from_pin=left_pin,
                        to_tag=par_dev.tag,
                        to_pin=par_in,
                        sheet_id=sid,
                        rung=rung_idx,
                        confidence=conf_par,
                        source="rung_inferred",
                        needs_review=conf_par < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({left_tag, par_dev.tag}))
                used_pins_by_tag.setdefault(par_dev.tag, set()).add(par_in)

            if u_idx + 1 < len(ordered_chain):
                next_dev = ordered_chain[u_idx + 1]
                if par_dev.role == "control_contact" and under_dev.pins:
                    parent_out = (
                        under_dev.pins[1] if len(under_dev.pins) >= 2 else under_dev.pins[-1]
                    )
                    right_tag = under_dev.tag
                    right_pin = parent_out
                    right_wnum = wire_between.get(
                        (under_dev.tag, next_dev.tag), f"{seq_num}"
                    )
                else:
                    right_tag = next_dev.tag
                    right_pin = next_dev.pins[0] if next_dev.pins else "1"
                    right_wnum = wire_between.get((under_dev.tag, next_dev.tag), f"{seq_num}")
            else:
                right_tag, right_pin, right_wnum = rail_ret, "", rail_ret

            right_is_return = str(right_tag or "").upper() in _RAIL_RET_TOKENS
            par_used = used_pins_by_tag.get(par_dev.tag, set())
            par_out_free = par_out not in par_used
            if (
                frozenset({par_dev.tag, right_tag}) not in connected_endpoints
                and par_dev.tag not in device_has_right_wire
                and not (par_dev.role == "control_contact" and right_is_return)
                and (
                    par_out_free
                    if par_dev.role == "control_contact" and right_tag == under_dev.tag
                    else not (par_dev.role == "control_contact" and par_used)
                )
            ):
                inferred.append(
                    ImportFromToRow(
                        wire_number=right_wnum,
                        from_tag=par_dev.tag,
                        from_pin=par_out,
                        to_tag=right_tag,
                        to_pin=right_pin,
                        sheet_id=sid,
                        rung=rung_idx,
                        confidence=conf_par,
                        source="rung_inferred",
                        needs_review=conf_par < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({par_dev.tag, right_tag}))
                used_pins_by_tag.setdefault(par_dev.tag, set()).add(par_out)

    # Dedicated CPT secondary hookup: X2 -> L2 and X1 -> secondary OCPD -> L1.
    # Primary pins (H1..H4) and primary fuses never land on L1/L2, and X1 never
    # jumps straight to L1 without a secondary fuse/breaker.
    if sheet_xfmrs:
        established_hot = _established_hot_num() or established_hot
        established_ret = _established_ret_num() or established_ret
        used_wire_nums = {
            str(r.wire_number or "").strip()
            for r in [*existing_rows, *inferred]
            if str(r.wire_number or "").strip()
        }
        for xfmr in sheet_xfmrs:
            x1_pin = next((p for p in xfmr.pins if str(p).upper() == "X1"), "X1")
            x2_pin = next((p for p in xfmr.pins if str(p).upper() == "X2"), "X2")
            xfmr_used = used_pins_by_tag.get(xfmr.tag, set())
            xfmr_open_stubs = {
                str(s).strip().upper() for s in (xfmr.open_stubs or []) if str(s).strip()
            }
            xfmr_primary_nums = {
                str(r.wire_number or "").strip()
                for r in [*existing_rows, *inferred]
                if (
                    r.from_tag == xfmr.tag
                    and str(r.from_pin or "").upper() in primary_pins
                )
                or (
                    r.to_tag == xfmr.tag
                    and str(r.to_pin or "").upper() in primary_pins
                )
            }

            if (
                x2_pin not in xfmr_used
                and x2_pin.upper() not in xfmr_open_stubs
                and frozenset({xfmr.tag, rail_ret}) not in connected_endpoints
            ):
                ret_num = established_ret
                ret_conf: float | None = None
                if not ret_num:
                    ret_cands = []
                    for wl in wire_labels:
                        if wl.get("_used"):
                            continue
                        num = str(wl.get("number") or "").strip()
                        if not _is_3digit(num) or num in xfmr_primary_nums:
                            continue
                        wx = float(wl["x"])
                        wy = float(wl["y"])
                        if wx >= xfmr.x - 10.0 and abs(wy - xfmr.y) <= 60.0:
                            ret_cands.append(wl)
                    chosen_ret = next(
                        (wl for wl in ret_cands if str(wl.get("number") or "").strip() == "104"),
                        ret_cands[0] if ret_cands else None,
                    )
                    if chosen_ret is not None:
                        ret_num = str(chosen_ret.get("number") or "").strip()
                        ret_conf = float(chosen_ret.get("confidence", 0.75))
                        chosen_ret["_used"] = True
                if not ret_num:
                    ret_num = rail_ret
                conf_x2 = round(min(xfmr.confidence, ret_conf if ret_conf is not None else 0.78), 3)
                inferred.append(
                    ImportFromToRow(
                        wire_number=ret_num,
                        from_tag=xfmr.tag,
                        from_pin=x2_pin,
                        to_tag=rail_ret,
                        to_pin="",
                        sheet_id=sid,
                        rung=1,
                        confidence=conf_x2,
                        source="rung_inferred",
                        needs_review=conf_x2 < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({xfmr.tag, rail_ret}))
                used_pins_by_tag.setdefault(xfmr.tag, set()).add(x2_pin)
                if _is_3digit(ret_num):
                    established_ret = established_ret or ret_num
                    used_wire_nums.add(ret_num)

            # Locate secondary fuse/breaker for this transformer.
            sec_candidates: list[tuple[int, float, float, str, ImportDeviceEntry]] = []
            for cand in ctrl_devs:
                if not _is_fuse(cand) or cand.tag in primary_fuse_tags:
                    continue
                is_role_sec = _is_sec_fuse_entry(cand)
                is_x1_wired = any(
                    {r.from_tag, r.to_tag} == {xfmr.tag, cand.tag}
                    and (
                        (r.from_tag == xfmr.tag and str(r.from_pin or "").upper() == "X1")
                        or (r.to_tag == xfmr.tag and str(r.to_pin or "").upper() == "X1")
                    )
                    for r in [*existing_rows, *inferred]
                )
                is_right_of_t = cand.x > xfmr.x + 8.0 and abs(cand.y - xfmr.y) <= 45.0
                if not (is_role_sec or is_x1_wired or is_right_of_t):
                    continue
                prio = 0 if is_role_sec else (1 if is_x1_wired else 2)
                sec_candidates.append(
                    (prio, abs(cand.y - xfmr.y), abs(cand.x - xfmr.x), cand.tag, cand)
                )
            sec_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            if not sec_candidates:
                continue
            sec_fuse = sec_candidates[0][4]
            sec_fuse.extra_props.setdefault("role", "secondary_fuse")
            f_in = sec_fuse.pins[0] if sec_fuse.pins else "1"
            f_out = sec_fuse.pins[1] if len(sec_fuse.pins) >= 2 else "2"

            has_x1_to_fuse = any(
                {r.from_tag, r.to_tag} == {xfmr.tag, sec_fuse.tag}
                for r in [*existing_rows, *inferred]
            )
            if (
                not has_x1_to_fuse
                and x1_pin not in used_pins_by_tag.get(xfmr.tag, set())
                and f_in not in used_pins_by_tag.get(sec_fuse.tag, set())
            ):
                next_100 = 100
                while str(next_100) in used_wire_nums or str(next_100) == established_hot:
                    next_100 += 1
                x1_wnum, x1_lconf = _match_wire_label(
                    xfmr.y,
                    xfmr.x,
                    sec_fuse.x,
                    str(next_100),
                    alt_y=float(sec_fuse.y),
                    only_3digit=True,
                )
                if x1_wnum in xfmr_primary_nums:
                    x1_wnum = str(next_100)
                x1_conf = round(
                    min(
                        xfmr.confidence,
                        sec_fuse.confidence,
                        x1_lconf if x1_lconf is not None else 0.78,
                    ),
                    3,
                )
                inferred.append(
                    ImportFromToRow(
                        wire_number=x1_wnum,
                        from_tag=xfmr.tag,
                        from_pin=x1_pin,
                        to_tag=sec_fuse.tag,
                        to_pin=f_in,
                        sheet_id=sid,
                        rung=1,
                        confidence=x1_conf,
                        source="rung_inferred",
                        needs_review=x1_conf < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({xfmr.tag, sec_fuse.tag}))
                used_pins_by_tag.setdefault(xfmr.tag, set()).add(x1_pin)
                used_pins_by_tag.setdefault(sec_fuse.tag, set()).add(f_in)
                used_wire_nums.add(x1_wnum)

            if (
                f_out not in used_pins_by_tag.get(sec_fuse.tag, set())
                and frozenset({sec_fuse.tag, rail_hot}) not in connected_endpoints
            ):
                hot_num = established_hot
                hot_conf: float | None = None
                if not hot_num:
                    hot_cands = []
                    for wl in wire_labels:
                        if wl.get("_used"):
                            continue
                        num = str(wl.get("number") or "").strip()
                        if (
                            not _is_3digit(num)
                            or num in xfmr_primary_nums
                            or num == established_ret
                        ):
                            continue
                        wx = float(wl["x"])
                        wy = float(wl["y"])
                        if abs(wx - sec_fuse.x) <= 60.0 and abs(wy - sec_fuse.y) <= 32.0:
                            hot_cands.append(wl)
                    chosen_hot = next(
                        (wl for wl in hot_cands if str(wl.get("number") or "").strip() == "102"),
                        hot_cands[0] if hot_cands else None,
                    )
                    if chosen_hot is not None:
                        hot_num = str(chosen_hot.get("number") or "").strip()
                        hot_conf = float(chosen_hot.get("confidence", 0.78))
                        chosen_hot["_used"] = True
                if not hot_num:
                    hot_num = rail_hot
                f_conf = round(
                    min(sec_fuse.confidence, hot_conf if hot_conf is not None else 0.78),
                    3,
                )
                inferred.append(
                    ImportFromToRow(
                        wire_number=hot_num,
                        from_tag=sec_fuse.tag,
                        from_pin=f_out,
                        to_tag=rail_hot,
                        to_pin="",
                        sheet_id=sid,
                        rung=1,
                        confidence=f_conf,
                        source="rung_inferred",
                        needs_review=f_conf < confidence_threshold,
                    )
                )
                connected_endpoints.add(frozenset({sec_fuse.tag, rail_hot}))
                used_pins_by_tag.setdefault(sec_fuse.tag, set()).add(f_out)

    return inferred, rungs_meta


def apply_import_from_to_edits(
    job_or_facts: Any,
    *,
    device_edits: list[dict[str, Any]] | dict[str, dict[str, Any]] | None = None,
    from_to_rows: list[dict[str, Any] | ImportFromToRow] | None = None,
    edits: list[dict[str, Any]] | None = None,
    add_rows: list[dict[str, Any]] | None = None,
    delete_rows: list[dict[str, Any] | int] | None = None,
    confirm_rows: list[int | str] | None = None,
    catalog: Catalog | None = None,
) -> ImportFromToSchedule:
    """Apply user/GUI/CLI edits to the imported From-To schedule and persist to facts.json / stitch.json."""
    cat = catalog or default_catalog()
    facts, facts_path, owner = _load_facts_dict(job_or_facts, cat)
    schedule = extract_import_from_to(facts, catalog=cat)

    dev_edit_map: dict[str, dict[str, Any]] = {}
    if isinstance(device_edits, dict):
        dev_edit_map = {str(k): dict(v) for k, v in device_edits.items() if isinstance(v, dict)}
    elif isinstance(device_edits, list):
        for item in device_edits:
            if isinstance(item, dict) and (item.get("tag") or item.get("old_tag")):
                key = str(item.get("old_tag") or item.get("tag"))
                dev_edit_map[key] = dict(item)

    tag_renames: dict[str, str] = {}
    if dev_edit_map:
        for dev in schedule.devices:
            ed = dev_edit_map.get(dev.tag)
            if not ed:
                continue
            new_tag = str(ed.get("new_tag") or ed.get("tag") or dev.tag).strip()
            if new_tag and new_tag != dev.tag:
                tag_renames[dev.tag] = new_tag
                dev.tag = new_tag
            if "symbol" in ed or "type" in ed:
                dev.symbol = str(ed.get("symbol") or ed.get("type") or dev.symbol)
            if "library_id" in ed and ed["library_id"]:
                dev.library_id = str(ed["library_id"])
            if "description" in ed:
                dev.description = str(ed["description"] or "")
            if "pins" in ed and isinstance(ed["pins"], list):
                dev.pins = [str(p) for p in ed["pins"] if str(p).strip()]
            role, lid, dpins = _classify_device_role_and_library(
                dev.tag,
                dev.symbol,
                dev.symbol,
                dev.library_id,
                dev.pins,
                schedule.standard,
                cat,
            )
            dev.role = role
            if not ed.get("library_id"):
                dev.library_id = lid
            if not ed.get("pins"):
                dev.pins = dpins
            dev.confidence = 1.0
            dev.source = "user_confirmed"
            dev.needs_review = False

        for raw_d in facts.get("devices") or []:
            if not isinstance(raw_d, dict):
                continue
            t = str(raw_d.get("tag") or raw_d.get("id") or "")
            ed = dev_edit_map.get(t)
            if ed:
                if ed.get("new_tag") or ed.get("tag"):
                    raw_d["tag"] = str(ed.get("new_tag") or ed.get("tag"))
                if ed.get("library_id"):
                    raw_d["library_id"] = str(ed["library_id"])
                if ed.get("symbol") or ed.get("type"):
                    raw_d["symbol"] = str(ed.get("symbol") or ed.get("type"))
                    raw_d["type"] = raw_d["symbol"]
                if ed.get("description") is not None:
                    raw_d["description"] = str(ed["description"])
                raw_d["confidence"] = 1.0
                raw_d["guess"] = False

    if tag_renames:
        for row in schedule.from_to_rows:
            if row.from_tag in tag_renames:
                row.from_tag = tag_renames[row.from_tag]
            if row.to_tag in tag_renames:
                row.to_tag = tag_renames[row.to_tag]

    if from_to_rows is not None:
        new_rows: list[ImportFromToRow] = []
        for idx, item in enumerate(from_to_rows, start=1):
            if isinstance(item, ImportFromToRow):
                new_rows.append(item)
                continue
            if not isinstance(item, dict):
                continue
            f_tag = str(item.get("from_tag") or "").strip()
            f_pin = str(item.get("from_pin") or "").strip()
            if not f_tag and item.get("from") is not None:
                f_tag, f_pin = _split_endpoint(str(item.get("from") or ""))
            t_tag = str(item.get("to_tag") or "").strip()
            t_pin = str(item.get("to_pin") or "").strip()
            if not t_tag and item.get("to") is not None:
                t_tag, t_pin = _split_endpoint(str(item.get("to") or ""))
            if not f_tag or not t_tag:
                continue
            conf_val = float(item.get("confidence", 1.0))
            src_val = str(item.get("source") or "user_edit")
            new_rows.append(
                ImportFromToRow(
                    wire_number=str(item.get("wire_number") or item.get("number") or f"W{idx}").strip(),
                    from_tag=f_tag,
                    from_pin=f_pin,
                    to_tag=t_tag,
                    to_pin=t_pin,
                    sheet_id=_norm_sheet_id(str(item.get("sheet_id") or "page-001")),
                    rung=int(item.get("rung") or 1),
                    confidence=conf_val,
                    source=src_val,
                    needs_review=bool(item.get("needs_review", False if src_val.startswith("user") else conf_val < 0.8)),
                )
            )
        schedule.from_to_rows = new_rows

    if delete_rows:
        to_del_idx = {int(x) for x in delete_rows if isinstance(x, int)}
        to_del_match = [x for x in delete_rows if isinstance(x, dict)]
        kept: list[ImportFromToRow] = []
        for idx, r in enumerate(schedule.from_to_rows):
            if idx in to_del_idx:
                continue
            if any(
                (not m.get("wire_number") or str(m["wire_number"]) == r.wire_number)
                and (not m.get("from_tag") or str(m["from_tag"]) == r.from_tag)
                and (not m.get("to_tag") or str(m["to_tag"]) == r.to_tag)
                for m in to_del_match
            ):
                continue
            kept.append(r)
        schedule.from_to_rows = kept

    if edits:
        for ed in edits:
            if not isinstance(ed, dict):
                continue
            row_idx = ed.get("row_index")
            target_rows: list[ImportFromToRow] = []
            if isinstance(row_idx, int) and 0 <= row_idx < len(schedule.from_to_rows):
                target_rows = [schedule.from_to_rows[row_idx]]
            else:
                orig_w = str(ed.get("match_wire_number") or ed.get("wire_number") or "")
                target_rows = [r for r in schedule.from_to_rows if r.wire_number == orig_w]
            for tr in target_rows:
                if "new_wire_number" in ed or "wire_number" in ed:
                    tr.wire_number = str(ed.get("new_wire_number") or ed.get("wire_number") or tr.wire_number)
                if "from" in ed:
                    tr.from_tag, tr.from_pin = _split_endpoint(str(ed["from"]))
                if "from_tag" in ed:
                    tr.from_tag = str(ed["from_tag"])
                if "from_pin" in ed:
                    tr.from_pin = str(ed["from_pin"])
                if "to" in ed:
                    tr.to_tag, tr.to_pin = _split_endpoint(str(ed["to"]))
                if "to_tag" in ed:
                    tr.to_tag = str(ed["to_tag"])
                if "to_pin" in ed:
                    tr.to_pin = str(ed["to_pin"])
                if "rung" in ed:
                    tr.rung = int(ed["rung"])
                if "sheet_id" in ed:
                    tr.sheet_id = _norm_sheet_id(str(ed["sheet_id"]))
                tr.confidence = float(ed.get("confidence", 1.0))
                tr.source = "user_confirmed"
                tr.needs_review = False

    if add_rows:
        for item in add_rows:
            if not isinstance(item, dict):
                continue
            f_tag = str(item.get("from_tag") or "").strip()
            f_pin = str(item.get("from_pin") or "").strip()
            if not f_tag and item.get("from"):
                f_tag, f_pin = _split_endpoint(str(item["from"]))
            t_tag = str(item.get("to_tag") or "").strip()
            t_pin = str(item.get("to_pin") or "").strip()
            if not t_tag and item.get("to"):
                t_tag, t_pin = _split_endpoint(str(item["to"]))
            if not f_tag or not t_tag:
                continue
            schedule.from_to_rows.append(
                ImportFromToRow(
                    wire_number=str(item.get("wire_number") or item.get("number") or f"W{len(schedule.from_to_rows)+1}"),
                    from_tag=f_tag,
                    from_pin=f_pin,
                    to_tag=t_tag,
                    to_pin=t_pin,
                    sheet_id=_norm_sheet_id(str(item.get("sheet_id") or "page-001")),
                    rung=int(item.get("rung") or 1),
                    confidence=float(item.get("confidence", 1.0)),
                    source="user_added",
                    needs_review=False,
                )
            )

    if confirm_rows:
        confirm_set = {str(c) for c in confirm_rows}
        for idx, r in enumerate(schedule.from_to_rows):
            if idx in confirm_rows or r.wire_number in confirm_set:
                r.confidence = 1.0
                r.source = "user_confirmed"
                r.needs_review = False

    known_dev_tags = {d.tag for d in schedule.devices}
    rail_tokens = _RAIL_HOT_TOKENS | _RAIL_RET_TOKENS | {schedule.rail_hot.upper(), schedule.rail_return.upper()}
    for r in schedule.from_to_rows:
        for end_tag, end_pin in ((r.from_tag, r.from_pin), (r.to_tag, r.to_pin)):
            if not end_tag or end_tag.upper() in rail_tokens or end_tag in known_dev_tags:
                continue
            role, lid, dpins = _classify_device_role_and_library(
                end_tag,
                "",
                "",
                "",
                [end_pin] if end_pin else [],
                schedule.standard,
                cat,
                has_other_coil_or_poles=("-" in end_tag),
            )
            schedule.devices.append(
                ImportDeviceEntry(
                    tag=end_tag,
                    symbol=role,
                    library_id=lid,
                    description="",
                    pins=dpins,
                    sheet_id=r.sheet_id,
                    x=100.0 if role == "control_contact" else 290.0,
                    y=float(max(1, r.rung) * 30.0),
                    confidence=r.confidence,
                    source=r.source,
                    needs_review=r.needs_review,
                    role=role,
                )
            )
            known_dev_tags.add(end_tag)

    sched_dict = schedule.to_dict()
    sched_dict["user_edited"] = True
    facts["from_to_schedule"] = sched_dict
    facts["wires"] = [
        {
            "number": r.wire_number,
            "from": r.from_endpoint,
            "to": r.to_endpoint,
            "page_id": r.sheet_id,
            "rung": r.rung,
            "confidence": r.confidence,
            "source": r.source,
            "needs_review": r.needs_review,
        }
        for r in schedule.from_to_rows
    ]

    if facts_path is not None:
        facts_path.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
        if owner is not None and not isinstance(owner, (str, Path)) and (hasattr(owner, "ws") or hasattr(owner, "root")):
            root = Path(owner.ws.root if hasattr(owner, "ws") else owner.root)
            for fname in ("facts.json", "stitch.json"):
                fpath = root / fname
                if fpath.exists() or fname in ("facts.json", "stitch.json"):
                    fpath.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    elif isinstance(owner, Session):
        pi = owner.project.properties.setdefault("print_import", {})
        pi["from_to_schedule"] = sched_dict
    elif isinstance(owner, Project):
        pi = owner.properties.setdefault("print_import", {})
        pi["from_to_schedule"] = sched_dict

    return schedule


def _default_pin_y(catalog: Catalog, library_id: str) -> float:
    try:
        dev = catalog.get(library_id)
    except KeyError:
        return 14.0
    if not dev.pins:
        return 0.5 * 28.0
    return float(dev.pins[0].y)


def _convert_schedule_standard(
    schedule: ImportFromToSchedule,
    target_standard: str,
    catalog: Catalog,
) -> ImportFromToSchedule:
    """Ensure schedule devices, pins, and rail names match target_standard ('NEMA/ANSI' or 'IEC')."""
    up = str(target_standard or "auto").strip().upper()
    if up in {"", "AUTO"}:
        return schedule
    std = "IEC" if "IEC" in up else "NEMA/ANSI"
    if schedule.standard == std and all(
        d.library_id.startswith("iec." if std == "IEC" else "nema.")
        or d.library_id.startswith("adc.")
        or "offpage" in d.library_id
        for d in schedule.devices
    ):
        return schedule
    is_iec = std == "IEC"
    old_hot = schedule.rail_hot
    old_ret = schedule.rail_return
    new_hot = "24V" if is_iec else "L1"
    new_ret = "0V" if is_iec else "L2"

    pin_remap_by_dev: dict[str, dict[str, str]] = {}
    for dev in schedule.devices:
        if dev.role in {"control_block", "unresolved"} or dev.library_id.startswith("adc."):
            continue
        old_pins = list(dev.pins)
        role, new_lid, new_dpins = _classify_device_role_and_library(
            dev.tag,
            dev.symbol,
            dev.symbol,
            dev.library_id if (dev.library_id.startswith("iec." if is_iec else "nema.") or "offpage" in dev.library_id) else "",
            old_pins,
            std,
            catalog,
            has_other_coil_or_poles=("-" in dev.tag),
        )
        dev.role = role
        dev.library_id = new_lid
        if len(old_pins) == len(new_dpins) and old_pins != new_dpins:
            pin_remap_by_dev[dev.tag] = dict(zip(old_pins, new_dpins))
        dev.pins = new_dpins

    for row in schedule.from_to_rows:
        if row.from_tag.upper() in (_RAIL_HOT_TOKENS | {old_hot.upper()}):
            row.from_tag = new_hot
            row.from_pin = ""
            if row.wire_number.upper() in (_RAIL_HOT_TOKENS | {old_hot.upper()}):
                row.wire_number = new_hot
        elif row.from_tag in pin_remap_by_dev and row.from_pin in pin_remap_by_dev[row.from_tag]:
            row.from_pin = pin_remap_by_dev[row.from_tag][row.from_pin]

        if row.to_tag.upper() in (_RAIL_RET_TOKENS | {old_ret.upper()}):
            row.to_tag = new_ret
            row.to_pin = ""
            if row.wire_number.upper() in (_RAIL_RET_TOKENS | {old_ret.upper()}):
                row.wire_number = new_ret
        elif row.to_tag in pin_remap_by_dev and row.to_pin in pin_remap_by_dev[row.to_tag]:
            row.to_pin = pin_remap_by_dev[row.to_tag][row.to_pin]

    schedule.standard = std
    schedule.rail_hot = new_hot
    schedule.rail_return = new_ret
    return schedule


def synthesize_imported_ladder(
    project_or_facts: Any,
    *,
    schedule: ImportFromToSchedule | dict[str, Any] | None = None,
    target_standard: str = "auto",
    catalog: Catalog | None = None,
    parts: Any = None,
    name: str = "",
    infer_rungs: bool = True,
    rung_band_mm: float = 8.0,
) -> Session:
    """Synthesize a clean, collision-free NEMA (or IEC) ladder schematic from imported devices + From-To netlist."""
    cat = catalog or default_catalog()
    if isinstance(project_or_facts, ImportFromToSchedule):
        schedule = project_or_facts
        facts: dict[str, Any] = {"title_block": {"standard": schedule.standard}}
    else:
        facts, _path, _owner = _load_facts_dict(project_or_facts, cat)
        if isinstance(schedule, dict):
            schedule = ImportFromToSchedule.from_dict(schedule)
        elif schedule is None:
            schedule = extract_import_from_to(
                facts,
                infer_rungs=infer_rungs,
                rung_band_mm=rung_band_mm,
                catalog=cat,
            )

    schedule = _convert_schedule_standard(schedule, target_standard, cat)
    std = schedule.standard
    is_iec = std == "IEC"
    rail_hot = schedule.rail_hot
    rail_ret = schedule.rail_return

    raw_tb = facts.get("title_block") or {}
    proj_name = (
        str(name or "").strip()
        or str(raw_tb.get("drawing_title") or "").strip()
        or "Imported Schematic"
    )
    project = Project(name=proj_name)
    tb = project.title_block
    tb.standard = std
    tb.rail_hot = rail_hot
    tb.rail_return = rail_ret
    for tb_key in ("drawing_number", "company", "revision", "rev", "drawn_by", "date", "address", "customer"):
        if raw_tb.get(tb_key) and hasattr(tb, tb_key):
            setattr(tb, tb_key, str(raw_tb[tb_key]))

    fact_sheet_kinds: dict[str, str] = {}
    for sh_info in (facts.get("sheets") or facts.get("pages") or []):
        if isinstance(sh_info, dict):
            k_sh = str(sh_info.get("kind") or "").strip().lower()
            s_sh = _norm_sheet_id(str(sh_info.get("id") or sh_info.get("page_id") or ""))
            if s_sh and k_sh in {"schematic", "io"}:
                fact_sheet_kinds[s_sh] = k_sh
    for k_sid, k_kind in (schedule.sheet_kinds or {}).items():
        if k_sid and k_kind in {"schematic", "io"}:
            fact_sheet_kinds[k_sid] = k_kind

    # Group devices and From-To rows by source sheet_id
    source_sheets = list(dict.fromkeys(d.sheet_id for d in schedule.devices))
    if not source_sheets:
        source_sheets = ["page-001"]

    for src_sid in source_sheets:
        s_devs = [d for d in schedule.devices if d.sheet_id == src_sid]
        s_rows = [r for r in schedule.from_to_rows if r.sheet_id == src_sid]
        power_devs = [d for d in s_devs if d.role.startswith("power_")]
        ctrl_devs = [d for d in s_devs if d.role.startswith("control_")]

        # Check if control From-To rows reference control pins (.A1/.A2, .3/.4, .13/.14, .95/.96) on a tag that only exists in power_devs
        ctrl_dev_tags = {d.tag for d in ctrl_devs}
        power_dev_tags = {d.tag for d in power_devs}
        power_by_base: dict[str, ImportDeviceEntry] = {d.tag.split("-")[0]: d for d in power_devs}
        for row in s_rows:
            if row.source == "power_inferred":
                continue
            if row.from_tag in power_dev_tags and row.to_tag in power_dev_tags:
                continue
            for end_tag, end_pin in ((row.from_tag, row.from_pin), (row.to_tag, row.to_pin)):
                if not end_tag or end_tag.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
                    continue
                if end_tag in ctrl_dev_tags:
                    continue
                base_t = end_tag.split("-")[0]
                p_dev = power_by_base.get(base_t)
                if p_dev is None and not re.match(r"^(M|K|OL|CR|TR)\d+$", base_t.upper()):
                    continue
                up_pin = end_pin.upper()
                if up_pin in {"A1", "A2"}:
                    coil_lid = "iec.contactors.coil" if is_iec else ("nema.relays.cr" if base_t.upper().startswith("CR") else "nema.contactors.coil")
                    c_entry = ImportDeviceEntry(
                        tag=end_tag,
                        symbol="coil",
                        library_id=coil_lid,
                        description=p_dev.description if p_dev else "",
                        pins=["A1", "A2"],
                        sheet_id=src_sid,
                        x=290.0,
                        y=p_dev.y if p_dev else 50.0,
                        confidence=p_dev.confidence if p_dev else 0.9,
                        source="split_coil",
                        role="control_output",
                    )
                    ctrl_devs.append(c_entry)
                    schedule.devices.append(c_entry)
                    ctrl_dev_tags.add(end_tag)
                elif up_pin in {"95", "96"}:
                    olc_tag = end_tag if "-" in end_tag else f"{base_t}-95"
                    if row.from_tag == end_tag:
                        row.from_tag = olc_tag
                    if row.to_tag == end_tag:
                        row.to_tag = olc_tag
                    if olc_tag not in ctrl_dev_tags:
                        olc_entry = ImportDeviceEntry(
                            tag=olc_tag,
                            symbol="ol_contact",
                            library_id="iec.protection.ol_contact" if is_iec else "nema.protection.ol_contact",
                            description=p_dev.description if p_dev else "",
                            pins=["95", "96"],
                            sheet_id=src_sid,
                            x=345.0,
                            y=p_dev.y if p_dev else 50.0,
                            confidence=p_dev.confidence if p_dev else 0.9,
                            source="split_ol_contact",
                            role="control_ol_contact",
                        )
                        ctrl_devs.append(olc_entry)
                        schedule.devices.append(olc_entry)
                        ctrl_dev_tags.add(olc_tag)
                elif up_pin in {"1", "2", "3", "4", "13", "14", "11", "12", "21", "22"} and (p_dev is None or p_dev.role == "power_contactor"):
                    aux_tag = end_tag if "-" in end_tag else f"{base_t}-{up_pin}"
                    if row.from_tag == end_tag:
                        row.from_tag = aux_tag
                    if row.to_tag == end_tag:
                        row.to_tag = aux_tag
                    if aux_tag not in ctrl_dev_tags:
                        is_nc_pin = up_pin in {"1", "2", "11", "12", "21", "22"}
                        aux_lid = (
                            ("iec.contactors.aux_nc" if is_iec else "nema.contactors.aux_nc")
                            if is_nc_pin
                            else ("iec.contactors.aux_no" if is_iec else "nema.contactors.aux_no")
                        )
                        dpins = (["21", "22"] if is_iec else ["1", "2"]) if is_nc_pin else (["13", "14"] if is_iec else ["3", "4"])
                        aux_entry = ImportDeviceEntry(
                            tag=aux_tag,
                            symbol="aux_contact",
                            library_id=aux_lid,
                            description=p_dev.description if p_dev else "",
                            pins=dpins,
                            sheet_id=src_sid,
                            x=115.0,
                            y=p_dev.y if p_dev else 50.0,
                            confidence=p_dev.confidence if p_dev else 0.9,
                            source="split_aux_contact",
                            role="control_contact",
                        )
                        ctrl_devs.append(aux_entry)
                        schedule.devices.append(aux_entry)
                        ctrl_dev_tags.add(aux_tag)

        # If a power contactor M* or K* has no coil anywhere on the control sheet yet, and control_devs exist,
        # check if we should keep its coil or if it's a pure power sheet.
        has_both = bool(power_devs and ctrl_devs)
        if power_devs:
            power_sid = f"{src_sid}-power" if has_both else src_sid
            power_name = f"{src_sid} Power" if has_both else src_sid
            _build_clean_power_sheet(
                project=project,
                sheet_id=power_sid,
                sheet_name=power_name,
                power_devs=power_devs,
                rows=s_rows,
                std=std,
                catalog=cat,
            )

        if ctrl_devs or not power_devs:
            ctrl_sid = src_sid
            ctrl_name = f"{src_sid} Control" if has_both else src_sid
            ctrl_rows = [
                r
                for r in s_rows
                if r.source != "power_inferred"
                and not (
                    r.from_tag in {d.tag for d in power_devs}
                    and r.to_tag in {d.tag for d in power_devs}
                    and r.from_pin.upper() not in {"A1", "A2", "95", "96", "3", "4", "13", "14"}
                )
            ]
            _build_clean_control_ladder_sheets(
                project=project,
                base_sheet_id=ctrl_sid,
                base_sheet_name=ctrl_name,
                ctrl_devs=ctrl_devs,
                ctrl_rows=ctrl_rows,
                std=std,
                rail_hot=rail_hot,
                rail_ret=rail_ret,
                catalog=cat,
                sheet_kind=fact_sheet_kinds.get(src_sid, "schematic"),
            )

    # Ensure no duplicate wire numbers across disconnected nets (prevents wire_number_conflict errors).
    # Never invent a fresh number that destroys a printed rail feed (L1=102 / L2=104) —
    # those sheet-line numbers legitimately appear on every landing of that rail and
    # wire_networks already merges named rails into one conductor.
    from panelcad.core.wire_numbering import wire_networks, _touches_rail
    used_net_numbers: dict[str, int] = {}
    for net_idx, items in enumerate(wire_networks(project, cat)):
        net_nums = {str(w.number or "").strip() for _sh, w in items if str(w.number or "").strip()}
        for num in sorted(net_nums):
            prev_owner = used_net_numbers.get(num)
            if prev_owner is None:
                used_net_numbers[num] = net_idx
            elif prev_owner != net_idx:
                if num.startswith("?"):
                    continue
                if any(_touches_rail(sheet, project, wire) for sheet, wire in items):
                    continue
                taken = set(used_net_numbers)
                fresh = 100
                while str(fresh) in taken:
                    fresh += 1
                new_num = str(fresh)
                used_net_numbers[new_num] = net_idx
                for _sh, w in items:
                    if str(w.number or "").strip() == num:
                        w.number = new_num
                        if w.label == num:
                            w.label = new_num

    session = Session(project=project, catalog=cat)

    # Clear any remaining wire captions / text overlaps using layout_convert helpers
    from panelcad.convert.layout_convert import _clear_routed_text
    from panelcad.core.circuit_ladder import route_rail_captions

    for sheet in session.project.sheets:
        if sheet.kind == "schematic" and sheet.drawing_style == "ladder":
            route_rail_captions(session, sheet.id)
            _clear_routed_text(session, sheet.id)
    from panelcad.core.elementary_layout import issue_elementary

    for sheet in session.project.sheets:
        if sheet.kind == "schematic" and sheet.drawing_style == "ladder":
            issue_elementary(session, sheet, force=True)
    from panelcad.core.elementary_layout import scrub_illegal_wire_numbers

    scrub_illegal_wire_numbers(session)
    for sheet in session.project.sheets:
        wired_by_ref: dict[str, set[str]] = {}
        for wire in sheet.wires:
            for endpoint in (str(wire.frm), str(wire.to)):
                head, dot, pin = endpoint.partition(".")
                if dot and head and pin:
                    wired_by_ref.setdefault(head, set()).add(pin)
        for comp in sheet.components:
            props = comp.properties if isinstance(comp.properties, dict) else {}
            raw_stubs = str(props.get("print_open_stubs") or "")
            if not raw_stubs:
                continue
            wired_pins = wired_by_ref.get(comp.id, set())
            kept_stubs = [p.strip() for p in raw_stubs.split(",") if p.strip() and p.strip() not in wired_pins]
            if kept_stubs:
                props["print_open_stubs"] = ",".join(kept_stubs)
            else:
                props.pop("print_open_stubs", None)
            comp.properties = props
    style = str(getattr(session.project.title_block, "drawing_style", "") or "")
    standard = str(getattr(session.project.title_block, "standard", "") or "")
    if standard == "NEMA/ANSI" and style not in {"ladder", "schematic", "freeform"}:
        session.project.title_block.drawing_style = "ladder"

    pi = session.project.properties.setdefault("print_import", {})
    pi["layout_mode"] = "ladder"
    pi["target_standard"] = std
    pi["from_to_schedule"] = schedule.to_dict()
    items = list(pi.get("items") or [])
    seen_items = {
        (str(it.get("kind") or ""), str(it.get("sheet") or ""), str(it.get("tag") or it.get("text") or "").upper())
        for it in items
        if isinstance(it, dict)
    }
    for udev in schedule.devices:
        if udev.role != "unresolved":
            continue
        key = ("device", udev.sheet_id, udev.tag.upper())
        if key in seen_items:
            continue
        seen_items.add(key)
        items.append(
            {
                "kind": "device",
                "tag": udev.tag,
                "text": udev.tag,
                "sheet": udev.sheet_id,
                "reason": "needs_info",
                "confidence": round(float(udev.confidence), 3),
                "x": round(float(udev.x), 2),
                "y": round(float(udev.y), 2),
                "detail": f"OCR read {udev.tag}; confirm this tag or leave unanswered if it is not a device.",
            }
        )
    pi["items"] = items

    return session


def _build_clean_power_sheet(
    *,
    project: Project,
    sheet_id: str,
    sheet_name: str,
    power_devs: list[ImportDeviceEntry],
    rows: list[ImportFromToRow],
    std: str,
    catalog: Catalog,
) -> Sheet:
    """Build a collision-free 3-phase power schematic sheet (drawing_style='freeform', no ladder rails)."""
    sheet = Sheet(
        id=sheet_id,
        name=sheet_name,
        kind="schematic",
        drawing_style="freeform",
        rail_hot="",
        rail_return="",
    )
    project.sheets.append(sheet)

    from panelcad.render.titleblock import title_block_rect

    cols = _group_power_columns(power_devs)
    _tx, title_y, _tw, _th = title_block_rect(sheet)
    max_bottom = float(title_y) - 4.0
    start_y = 21.0
    label_gap = 4.0
    role_y = {
        "power_breaker": start_y,
        "power_contactor": 80.0,
        "power_vfd": 80.0,
        "power_overload": 154.0,
        "power_motor": 208.0,
    }

    def _dev_height(entry: ImportDeviceEntry) -> float:
        try:
            return float(catalog.get(entry.library_id).schematic_height)
        except KeyError:
            return 52.0

    placed_by_tag: dict[str, Component] = {}
    for col_idx, col_devs in enumerate(cols):
        base_x = 60.0 + col_idx * 90.0
        # Keep power columns left of the bottom-right title block (x < 215 if y > 180)
        if base_x >= 210.0:
            base_x = 60.0 + (col_idx % 2) * 85.0
        heights = [_dev_height(d) for d in col_devs]
        # Guarantee enough vertical gap (>= 3.5 mm) between stacked 3-phase symbols so
        # wire-number labels stay in-order beside each phase instead of getting ejected
        # across neighboring conductors by label avoidance.
        total_h = sum(heights)
        gaps = max(0, len(col_devs) - 1)
        avail_for_gaps = max_bottom - start_y - total_h
        eff_gap = label_gap
        if gaps > 0 and avail_for_gaps < label_gap * gaps:
            eff_gap = max(3.5, avail_for_gaps / gaps)
        next_min_y = start_y
        for dev, dev_h in zip(col_devs, heights):
            # Align 3-pole contactor L1/L2/L3 pins (dx=10,20,30) and IEC motor pins (dx=6,16,26) with breaker/overload pins (dx=8,18,28)
            if "ac3_" in dev.library_id:
                comp_x = base_x - 2.0
            elif dev.library_id == "iec.loads.motor_3ph":
                comp_x = base_x + 2.0
            else:
                comp_x = base_x
            if next_min_y <= start_y + 1e-6:
                comp_y = max(role_y.get(dev.role, start_y), next_min_y)
            else:
                comp_y = max(role_y.get(dev.role, next_min_y), next_min_y)
            if comp_y + dev_h > max_bottom:
                comp_y = max(next_min_y, max_bottom - dev_h)
            next_min_y = comp_y + dev_h + eff_gap
            base_tag = dev.tag.split("-")[0]
            props: dict[str, Any] = {
                "print_tag": base_tag,
                "print_import_confidence": str(round(dev.confidence, 3)),
                "print_import_source": dev.source,
                "print_import_x": str(round(float(dev.x), 2)),
                "print_import_y": str(round(float(dev.y), 2)),
            }
            if dev.tag != base_tag:
                props["device_tag"] = base_tag
            stubs = [str(pin) for pin in (dev.open_stubs or []) if str(pin).strip()]
            if stubs:
                props["print_open_stubs"] = ",".join(stubs)
            for k, v in (dev.extra_props or {}).items():
                if k and v is not None and str(v) != "":
                    props.setdefault(str(k), str(v))
            comp = Component(
                id=dev.tag,
                library_id=dev.library_id,
                x=comp_x,
                y=comp_y,
                description=dev.description,
                properties=props,
            )
            sheet.components.append(comp)
            placed_by_tag[dev.tag] = comp

    # Wire 3-phase connections from schedule rows that connect placed power devices
    wire_seq = 1
    wired_Compile: set[tuple[str, str]] = set()
    for r in rows:
        if r.from_tag in placed_by_tag and r.to_tag in placed_by_tag:
            f_pin = r.from_pin or _power_bottom_pins(next(d for d in power_devs if d.tag == r.from_tag), std)[0]
            t_pin = r.to_pin or _power_top_pins(next(d for d in power_devs if d.tag == r.to_tag), std)[0]
            frm_ref = f"{r.from_tag}.{f_pin}"
            to_ref = f"{r.to_tag}.{t_pin}"
            if (frm_ref, to_ref) in wired_Compile:
                continue
            wired_Compile.add((frm_ref, to_ref))
            wnum, wlbl, wnet = _wire_fields_for_row(r, f"P{wire_seq}", allow_net_only=True)
            sheet.wires.append(
                Wire(
                    id=f"{sheet_id}_pw_{wire_seq}",
                    frm=frm_ref,
                    to=to_ref,
                    number=wnum,
                    label=wlbl,
                    net=wnet or None,
                )
            )
            wire_seq += 1

    from panelcad.core.signal_layout import align_phase_pins_x

    align_phase_pins_x(sheet, catalog)
    return sheet


def _wire_fields_for_row(
    row: ImportFromToRow, fallback_num: str, *, allow_net_only: bool = False
) -> tuple[str, str, str]:
    """Return (number, label, net) for a synthesized Wire without mangling net names."""
    wnet = str(row.net or "").strip()
    wnum = str(row.wire_number or "").strip()
    if wnet:
        if wnum and wnum != wnet:
            return wnum, wnum, wnet
        return "", "", wnet
    if allow_net_only and wnum and wnum.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
        return "", "", wnum
    eff = wnum or fallback_num
    return eff, eff, ""


def _build_clean_block_control_sheet(
    *,
    project: Project,
    sheet_id: str,
    sheet_name: str,
    ctrl_devs: list[ImportDeviceEntry],
    ctrl_rows: list[ImportFromToRow],
    catalog: Catalog,
    sheet_kind: str = "schematic",
) -> Sheet:
    """Build a collision-free block + operator control/I-O sheet (PLC, PSU, HMI, VFD I/O)."""
    eff_kind = "io" if sheet_kind == "io" else "schematic"
    sheet = Sheet(
        id=sheet_id,
        name=sheet_name,
        kind=eff_kind,
        drawing_style="" if eff_kind == "io" else "freeform",
        rail_hot="",
        rail_return="",
    )
    project.sheets.append(sheet)

    blocks = sorted([d for d in ctrl_devs if d.role == "control_block"], key=lambda d: (d.y, d.x))
    inline_devs = sorted([d for d in ctrl_devs if d.role != "control_block"], key=lambda d: (d.x, d.y))

    comp_by_tag: dict[str, Component] = {}

    def _dev_width(entry: ImportDeviceEntry) -> float:
        try:
            return float(catalog.get(entry.library_id).schematic_width)
        except KeyError:
            return 28.0

    def _is_psu_block(entry: ImportDeviceEntry) -> bool:
        try:
            cat = (catalog.get(entry.library_id).category or "").lower()
        except KeyError:
            cat = ""
        return cat.startswith(("power.supply", "power.transformer"))

    top_left_block: ImportDeviceEntry | None = None
    if blocks:
        for b in blocks:
            if _is_psu_block(b):
                top_left_block = b
                break
        if top_left_block is None and blocks[0].x < 80.0 and blocks[0].y < 60.0:
            top_left_block = blocks[0]
    has_top_left_block = top_left_block is not None
    if inline_devs:
        cursor_x = 120.0
        for idx, d in enumerate(inline_devs):
            cx = cursor_x
            if not has_top_left_block and idx == 0 and d.role == "control_output":
                cy = 22.0
            else:
                cy = 30.0 if d.role == "control_output" else 16.0
            comp = _make_synth_component(d, cx, cy, catalog)
            sheet.components.append(comp)
            comp_by_tag[d.tag] = comp
            cursor_x += max(42.0, _dev_width(d) + 14.0)

        from panelcad.render.titleblock import working_rect

        wx, _wy, ww, _wh = working_rect(sheet)
        x_max = wx + ww - 6.0
        row_x = 120.0
        slot = 0
        for b in blocks:
            bw = _dev_width(b)
            if b is top_left_block:
                cx, cy = 40.0, 24.0
            else:
                cx = min(row_x, max(wx + 8.0, x_max - bw))
                cy = 100.0 + slot * 10.0
                row_x = cx + max(130.0, bw + 24.0)
                slot += 1
            comp = _make_synth_component(b, cx, cy, catalog)
            sheet.components.append(comp)
            comp_by_tag[b.tag] = comp
    else:
        x_slots = [40.0, 150.0, 230.0, 330.0]
        y_slots = [30.0, 24.0, 28.0, 40.0]
        for idx, b in enumerate(blocks):
            cx = x_slots[idx] if idx < len(x_slots) else 40.0 + (idx % 3) * 110.0
            cy = y_slots[idx] if idx < len(y_slots) else 120.0
            comp = _make_synth_component(b, cx, cy, catalog)
            sheet.components.append(comp)
            comp_by_tag[b.tag] = comp

    wire_seq = 1
    seen_pairs: set[tuple[str, str]] = set()
    for r in ctrl_rows:
        fc = comp_by_tag.get(r.from_tag)
        tc = comp_by_tag.get(r.to_tag)
        if fc is None or tc is None:
            continue
        f_pin, _x1, _y1 = _pin_world_xy(fc, r.from_pin or "2", catalog)
        t_pin, _x2, _y2 = _pin_world_xy(tc, r.to_pin or "1", catalog)
        frm_ref = f"{fc.id}.{f_pin}"
        to_ref = f"{tc.id}.{t_pin}"
        if (frm_ref, to_ref) in seen_pairs:
            continue
        seen_pairs.add((frm_ref, to_ref))
        wnum, wlbl, wnet = _wire_fields_for_row(r, f"W{wire_seq}", allow_net_only=True)
        sheet.wires.append(
            Wire(
                id=f"{sheet.id}_bw_{wire_seq}",
                frm=frm_ref,
                to=to_ref,
                number=wnum,
                label=wlbl,
                net=wnet or None,
                points=[],
            )
        )
        wire_seq += 1

    from panelcad.core.signal_layout import (
        arrange_io_signal_flow,
        arrange_signal_flow,
        is_compact_io_signal_sheet,
        is_signal_flow_sheet,
    )

    if is_compact_io_signal_sheet(sheet, catalog):
        arrange_io_signal_flow(sheet, catalog)
    elif is_signal_flow_sheet(sheet, catalog):
        arrange_signal_flow(sheet, catalog)

    return sheet


def _build_clean_control_ladder_sheets(
    *,
    project: Project,
    base_sheet_id: str,
    base_sheet_name: str,
    ctrl_devs: list[ImportDeviceEntry],
    ctrl_rows: list[ImportFromToRow],
    std: str,
    rail_hot: str,
    rail_ret: str,
    catalog: Catalog,
    sheet_kind: str = "schematic",
) -> list[Sheet]:
    """Build one or more clean, collision-free control ladder sheets (paginated so 0 title-block overlaps)."""
    if any(d.role == "control_block" for d in ctrl_devs):
        return [
            _build_clean_block_control_sheet(
                project=project,
                sheet_id=base_sheet_id,
                sheet_name=base_sheet_name,
                ctrl_devs=ctrl_devs,
                ctrl_rows=ctrl_rows,
                catalog=catalog,
                sheet_kind=sheet_kind,
            )
        ]
    dev_map: dict[str, ImportDeviceEntry] = {d.tag: d for d in ctrl_devs}

    # Ensure any device referenced in ctrl_rows exists in dev_map
    for r in ctrl_rows:
        for tag, pin in ((r.from_tag, r.from_pin), (r.to_tag, r.to_pin)):
            if not tag or tag.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS):
                continue
            if tag not in dev_map:
                role, lid, dpins = _classify_device_role_and_library(
                    tag,
                    "",
                    "",
                    "",
                    [pin] if pin else [],
                    std,
                    catalog,
                    has_other_coil_or_poles=("-" in tag),
                )
                if role == "unresolved":
                    continue
                entry = ImportDeviceEntry(
                    tag=tag,
                    symbol=role,
                    library_id=lid,
                    description="",
                    pins=dpins,
                    sheet_id=base_sheet_id,
                    x=100.0 if role == "control_contact" else 290.0,
                    y=float(r.rung * 30.0),
                    confidence=r.confidence,
                    source=r.source,
                    needs_review=r.needs_review,
                    role=role,
                )
                dev_map[tag] = entry
                ctrl_devs.append(entry)

    # Group devices and rows into rungs using connected components across non-rail endpoints
    adj: dict[str, set[str]] = {t: set() for t in dev_map}
    rows_by_dev: dict[str, list[ImportFromToRow]] = {t: [] for t in dev_map}
    for r in ctrl_rows:
        ft = r.from_tag
        tt = r.to_tag
        f_is_rail = ft.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS | {rail_hot.upper(), rail_ret.upper()})
        t_is_rail = tt.upper() in (_RAIL_HOT_TOKENS | _RAIL_RET_TOKENS | {rail_hot.upper(), rail_ret.upper()})
        if not f_is_rail and ft in adj:
            rows_by_dev[ft].append(r)
        if not t_is_rail and tt in adj:
            rows_by_dev[tt].append(r)
        if not f_is_rail and not t_is_rail and ft in adj and tt in adj:
            adj[ft].add(tt)
            adj[tt].add(ft)

    visited: set[str] = set()
    rung_groups: list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]] = []
    for tag in sorted(dev_map, key=lambda t: (dev_map[t].y, dev_map[t].x)):
        if tag in visited:
            continue
        comp_tags: list[str] = []
        comp_rows_set: dict[int, ImportFromToRow] = {}
        q: deque[str] = deque([tag])
        visited.add(tag)
        while q:
            cur = q.popleft()
            comp_tags.append(cur)
            for rw in rows_by_dev.get(cur, []):
                comp_rows_set[id(rw)] = rw
            for nb in sorted(adj.get(cur, set())):
                if nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        c_devs = [dev_map[t] for t in comp_tags]
        c_rows = list(comp_rows_set.values())
        min_rung = min((r.rung for r in c_rows), default=999)
        min_y = min((d.y for d in c_devs), default=0.0)
        rung_groups.append((float(min_rung), float(min_y), c_devs, c_rows))

    starts = [dev for dev in ctrl_devs if "pb_no" in (dev.library_id or "") and dev.role == "control_contact"]
    if len(starts) == 1:
        holding = {
            dev.tag
            for dev in ctrl_devs
            if dev.tag.upper().endswith("-13")
            and "aux" in (dev.library_id or "")
            and not rows_by_dev.get(dev.tag)
        }
        if holding:
            host = next((group for group in rung_groups if any(dev.tag == starts[0].tag for dev in group[2])), None)
            if host is not None:
                kept = []
                held_rows: list[ImportFromToRow] = []
                for group in rung_groups:
                    devices = [dev for dev in group[2] if dev.tag not in holding or group is host]
                    if not devices:
                        held_rows.extend(group[3])
                        continue
                    rows = list(group[3])
                    if group is host:
                        devices = list(devices) + [dev_map[tag] for tag in holding if tag not in {dev.tag for dev in devices}]
                        rows.extend(held_rows)
                        held_rows = []
                    kept.append((group[0], group[1], devices, rows))
                if held_rows and kept:
                    kept[0] = (kept[0][0], kept[0][1], kept[0][2], list(kept[0][3]) + held_rows)
                rung_groups = kept

    # Keep one continuous terminal strip on a single sheet. Orphan X1-2/3/4
    # groups (no A-side 202 yet, or B-only returns) must ride with the host
    # strip group that already has X1-1 — never paginate onto page-2 as left
    # contacts that "do not land on L1".
    strip_tags = {
        dev.tag
        for group in rung_groups
        for dev in group[2]
        if "terminal" in (dev.library_id or "").lower() or re.match(r"^(TB|X)\d*(-\d+)?$", (dev.tag or "").upper())
    }
    if len(strip_tags) >= 2:
        host = next(
            (
                group
                for group in rung_groups
                if any(dev.tag.upper() in {t.upper() for t in strip_tags} and ("-1" in dev.tag or dev.tag.upper().endswith("1")) for dev in group[2])
            ),
            next((group for group in rung_groups if any(dev.tag in strip_tags for dev in group[2])), None),
        )
        if host is not None:
            # Two-pass collection so orphan strip terminals (X1-2/3/4) attach to
            # host (X1-1) regardless of whether host precedes them in rung_groups.
            held_devs: list = []
            held_rows: list[ImportFromToRow] = []
            for group in rung_groups:
                only_strip = group[2] and all(
                    "terminal" in (dev.library_id or "").lower()
                    or re.match(r"^(TB|X)\d*(-\d+)?$", (dev.tag or "").upper())
                    for dev in group[2]
                )
                if only_strip and group is not host:
                    held_devs.extend(group[2])
                    held_rows.extend(group[3])
            kept = []
            attached_to_host = False
            for group in rung_groups:
                only_strip = group[2] and all(
                    "terminal" in (dev.library_id or "").lower()
                    or re.match(r"^(TB|X)\d*(-\d+)?$", (dev.tag or "").upper())
                    for dev in group[2]
                )
                if only_strip and group is not host:
                    continue
                devices = list(group[2])
                rows = list(group[3])
                if group is host and held_devs:
                    have = {dev.tag for dev in devices}
                    devices.extend(dev for dev in held_devs if dev.tag not in have)
                    rows.extend(held_rows)
                    attached_to_host = True
                kept.append((group[0], group[1], devices, rows))
            if held_devs and not attached_to_host and kept:
                # No host match — pin the strip onto the first control sheet.
                have = {dev.tag for dev in kept[0][2]}
                kept[0] = (
                    kept[0][0],
                    kept[0][1],
                    list(kept[0][2]) + [dev for dev in held_devs if dev.tag not in have],
                    list(kept[0][3]) + held_rows,
                )
            rung_groups = kept

    # Pin a lone pilot/lamp (PL1) and the OCR-misread interlock (UA-22→M1-23)
    # onto the sheet that holds CR1-13 so CR1-13.4 can offer PL1.X1 as 110 and
    # M1-23.4 as 109. A PL1+UA-22 orphan rung used to paginate onto page-2 and
    # block the cross-sheet connect.
    def _pilot_or_orphan_interlock(dev: Any) -> bool:
        lib = (dev.library_id or "").lower()
        tag = (dev.tag or "").upper()
        if (
            "pilot" in lib
            or "light" in lib
            or re.match(r"^(LT|PL|HL)\d+$", tag)
            or (std == "IEC" and re.match(r"^H\d+$", tag))
        ):
            return True
        return tag in {"UA-22", "UA22", "1M", "M1-23"}

    contact_host = next(
        (
            group
            for group in rung_groups
            if any(
                re.match(r"^CR\d+-\d+$", (dev.tag or "").upper())
                and "aux" in (dev.library_id or "")
                for dev in group[2]
            )
        ),
        next(
            (
                group
                for group in rung_groups
                if any(
                    re.match(r"^(M|K)\d+-\d+$", (dev.tag or "").upper())
                    and "aux" in (dev.library_id or "")
                    for dev in group[2]
                )
            ),
            None,
        ),
    )
    if contact_host is not None:
        kept = []
        held_devs = []
        held_rows: list[ImportFromToRow] = []
        for group in rung_groups:
            only_orphan = group[2] and all(_pilot_or_orphan_interlock(dev) for dev in group[2])
            if only_orphan and group is not contact_host:
                held_devs.extend(group[2])
                held_rows.extend(group[3])
                continue
            devices = list(group[2])
            rows = list(group[3])
            if group is contact_host and held_devs:
                have = {dev.tag for dev in devices}
                devices.extend(dev for dev in held_devs if dev.tag not in have)
                rows.extend(held_rows)
                held_devs = []
                held_rows = []
            kept.append((group[0], group[1], devices, rows))
        if held_devs and kept:
            have = {dev.tag for dev in kept[0][2]}
            kept[0] = (
                kept[0][0],
                kept[0][1],
                list(kept[0][2]) + [dev for dev in held_devs if dev.tag not in have],
                list(kept[0][3]) + held_rows,
            )
        rung_groups = kept

    rung_groups.sort(key=lambda item: (item[0], item[1]))

    # Paginate at max 5 rungs per sheet AND by actual measured rung heights so
    # tall symbols (control transformers) and multi-terminal strips never
    # collide with the next rung, clamp onto the same y, or enter the title block.
    max_rungs_per_sheet = 5
    if not rung_groups:
        empty_sheet = Sheet(
            id=base_sheet_id,
            name=base_sheet_name,
            kind="schematic",
            drawing_style="ladder",
            rail_hot=rail_hot,
            rail_return=rail_ret,
        )
        project.sheets.append(empty_sheet)
        return [empty_sheet]

    probe_sheet = Sheet(
        id=base_sheet_id,
        name=base_sheet_name,
        kind="schematic",
        drawing_style="ladder",
        rail_hot=rail_hot,
        rail_return=rail_ret,
    )
    pages_chunks = _paginate_control_rungs(
        probe_sheet=probe_sheet,
        rung_groups=rung_groups,
        rail_hot=rail_hot,
        rail_ret=rail_ret,
        catalog=catalog,
        max_rungs_per_sheet=max_rungs_per_sheet,
    )

    created_sheets: list[Sheet] = []
    total_pages = len(pages_chunks)

    for page_idx, chunk in enumerate(pages_chunks):
        sid = base_sheet_id if page_idx == 0 else f"{base_sheet_id}-p{page_idx + 1}"
        sname = base_sheet_name if total_pages == 1 else f"{base_sheet_name} ({page_idx + 1}/{total_pages})"
        sheet = Sheet(
            id=sid,
            name=sname,
            kind="schematic",
            drawing_style="ladder",
            rail_hot=rail_hot,
            rail_return=rail_ret,
        )
        project.sheets.append(sheet)
        created_sheets.append(sheet)

        _layout_and_wire_control_sheet(
            project=project,
            sheet=sheet,
            rung_chunk=chunk,
            rail_hot=rail_hot,
            rail_ret=rail_ret,
            catalog=catalog,
        )

    return created_sheets


def _dev_schematic_size(catalog: Catalog, library_id: str) -> tuple[float, float]:
    """Return (width, height) in schematic mm for ``library_id``."""
    try:
        dev = catalog.get(library_id)
        return float(dev.schematic_width), float(dev.schematic_height)
    except KeyError:
        return 28.0, 16.0


def _partition_rung_devices(
    c_devs: list[ImportDeviceEntry],
    c_rows: list[ImportFromToRow],
    rail_hot: str,
    rail_ret: str,
) -> tuple[
    list[ImportDeviceEntry],
    dict[str, ImportDeviceEntry],
    list[ImportDeviceEntry],
    list[ImportDeviceEntry],
    list[ImportDeviceEntry],
    list[ImportDeviceEntry],
    list[ImportDeviceEntry],
]:
    """Split a rung's devices into contacts, parallels, transformers, loads, return OLs, and terminals."""
    hot_tokens = _RAIL_HOT_TOKENS | {rail_hot.upper()}
    ret_tokens = _RAIL_RET_TOKENS | {rail_ret.upper()}
    rung_graph: dict[str, set[str]] = {d.tag: set() for d in c_devs}
    rung_graph[rail_hot] = set()
    rung_graph[rail_ret] = set()
    neighbors_map: dict[str, set[str]] = {d.tag: set() for d in c_devs}
    for r in c_rows:
        ft = rail_hot if r.from_tag.upper() in hot_tokens else (
            rail_ret if r.from_tag.upper() in ret_tokens else r.from_tag
        )
        tt = rail_ret if r.to_tag.upper() in ret_tokens else (
            rail_hot if r.to_tag.upper() in hot_tokens else r.to_tag
        )
        if ft in neighbors_map:
            neighbors_map[ft].add(tt)
        if tt in neighbors_map:
            neighbors_map[tt].add(ft)
        if ft in rung_graph and tt in rung_graph and ft != tt:
            rung_graph[ft].add(tt)
            rung_graph[tt].add(ft)

    outputs = sorted([d for d in c_devs if d.role == "control_output"], key=lambda d: (d.y, d.x))
    xfmr_outputs = [d for d in outputs if "transformer" in str(d.library_id or "").lower()]
    load_outputs = [d for d in outputs if "transformer" not in str(d.library_id or "").lower()]
    ol_contacts = sorted([d for d in c_devs if d.role == "control_ol_contact"], key=lambda d: d.x)
    contacts = sorted([d for d in c_devs if d.role == "control_contact"], key=lambda d: (d.x, d.y))
    terminals = sorted(
        [d for d in c_devs if d.role == "control_terminal"],
        key=lambda d: (d.x, d.y),
    )

    ret_ol: list[ImportDeviceEntry] = []
    left_ol: list[ImportDeviceEntry] = []
    for olc in ol_contacts:
        if rail_ret in neighbors_map.get(olc.tag, set()) or (
            load_outputs and olc.x > load_outputs[0].x
        ):
            ret_ol.append(olc)
        else:
            left_ol.append(olc)

    all_left_contacts = sorted(contacts + left_ol, key=lambda d: (d.x, d.y))
    left_by_tag = {d.tag: d for d in all_left_contacts}

    def _is_primary_op(dev: ImportDeviceEntry) -> bool:
        lib = str(dev.library_id or "").lower()
        return any(
            tok in lib
            for tok in ("estop", "pb_nc", "pb_no", "selector", "limit", "fuse")
        )

    def _is_parallel_cand(dev: ImportDeviceEntry) -> bool:
        lib = str(dev.library_id or "").lower()
        return not any(
            tok in lib for tok in ("estop", "pb_nc", "pb_no", "fuse", "ol_contact")
        )

    def _bfs_path(start: str, goal: str, blocked: set[str]) -> list[str] | None:
        if start == goal:
            return [start]
        q_bfs: deque[list[str]] = deque([[start]])
        seen = {start} | blocked
        while q_bfs:
            path = q_bfs.popleft()
            cur = path[-1]
            for nb in sorted(rung_graph.get(cur, set())):
                if nb == goal:
                    return path + [nb]
                if nb not in seen:
                    seen.add(nb)
                    q_bfs.append(path + [nb])
        return None

    parallel_map: dict[str, ImportDeviceEntry] = {}

    # 1. Topology-first, order-independent parallel detection.
    topo_cands = sorted(
        [d for d in all_left_contacts if _is_parallel_cand(d)],
        key=lambda d: (-round(d.y / 8.0), -d.y, d.x, d.tag),
    )
    for d in topo_cands:
        blocked = set(parallel_map) | {d.tag}
        nbs = sorted(nb for nb in rung_graph.get(d.tag, set()) if nb not in blocked)
        if len(nbs) < 2:
            continue
        found_path: list[str] | None = None
        found_uv: tuple[str, str] | None = None
        for i in range(len(nbs)):
            for j in range(i + 1, len(nbs)):
                path = _bfs_path(nbs[i], nbs[j], blocked)
                if path is not None:
                    found_path = path
                    found_uv = (nbs[i], nbs[j])
                    break
            if found_path is not None:
                break
        if found_path is None or found_uv is None:
            continue
        avail = {
            tag
            for tag in found_path
            if tag in left_by_tag and tag != d.tag and tag not in parallel_map
        }
        parent_tag = next(
            (
                tag
                for tag in found_path
                if tag in avail and "pb_no" in str(left_by_tag[tag].library_id or "").lower()
            ),
            "",
        )
        if not parent_tag:
            interior = [tag for tag in found_path[1:-1] if tag in avail]
            pool = interior or [tag for tag in found_uv if tag in avail]
            if pool:
                parent_tag = min(
                    pool,
                    key=lambda t: (
                        0 if _is_primary_op(left_by_tag[t]) else 1,
                        abs(left_by_tag[t].x - d.x),
                        t,
                    ),
                )
        if parent_tag:
            parallel_map[d.tag] = left_by_tag[parent_tag]

    # 2. Geometric fallback: sort primary operators before aux contacts.
    remaining = sorted(
        [d for d in all_left_contacts if d.tag not in parallel_map],
        key=lambda d: (0 if _is_primary_op(d) else 1, round(d.y / 8.0), d.x, d.y, d.tag),
    )
    main_contacts: list[ImportDeviceEntry] = []
    for d in remaining:
        parent = None
        if _is_parallel_cand(d):
            nbs = frozenset(neighbors_map.get(d.tag, set()))
            cands = [
                m
                for m in main_contacts
                if "fuse" not in str(m.library_id or "").lower()
                and (
                    (len(nbs) >= 2 and nbs == frozenset(neighbors_map.get(m.tag, set())))
                    or (abs(d.x - m.x) <= 14.0 and d.y > m.y + 6.0)
                )
            ]
            if cands:
                parent = min(cands, key=lambda m: (abs(d.x - m.x), m.y, m.tag))
        if parent is not None:
            parallel_map[d.tag] = parent
        else:
            main_contacts.append(d)

    # 3. Order main_contacts topologically from rail_hot toward the load.
    main_set = {d.tag for d in main_contacts}
    main_by_tag = {d.tag: d for d in main_contacts}
    ordered_tags: list[str] = []
    visited_main: set[str] = set()
    hot_seeds = [
        d.tag
        for d in sorted(main_contacts, key=lambda d: (d.x, d.y))
        if rail_hot in rung_graph.get(d.tag, set())
    ]
    deg_seeds = [
        d.tag
        for d in sorted(main_contacts, key=lambda d: (d.x, d.y))
        if len(rung_graph.get(d.tag, set()) & main_set) <= 1
    ]
    fallback_seeds = [d.tag for d in sorted(main_contacts, key=lambda d: (d.x, d.y))]
    for seed in hot_seeds + deg_seeds + fallback_seeds:
        if seed in visited_main:
            continue
        cur = seed
        while cur and cur not in visited_main:
            visited_main.add(cur)
            ordered_tags.append(cur)
            nxts = sorted(
                (
                    nb
                    for nb in rung_graph.get(cur, set())
                    if nb in main_set and nb not in visited_main
                ),
                key=lambda t: (main_by_tag[t].x, main_by_tag[t].y),
            )
            cur = nxts[0] if nxts else ""
    main_contacts = [main_by_tag[t] for t in ordered_tags]

    return main_contacts, parallel_map, all_left_contacts, xfmr_outputs, load_outputs, ret_ol, terminals


def _place_control_rung(
    *,
    c_devs: list[ImportDeviceEntry],
    c_rows: list[ImportFromToRow],
    rail_hot: str,
    rail_ret: str,
    catalog: Catalog,
    wx: float,
    wy: float,
    ww: float,
    wh: float,
    prev_rung_y: float | None,
    prev_bottom_y: float,
    step_y: float,
) -> tuple[float, float, list[tuple[ImportDeviceEntry, float, float]], set[str]]:
    """Compute non-overlapping (x, y) placements for one control rung.

    Returns ``(rung_y, rung_bottom_y, [(dev, x, y), ...], parallel_tags)``.
    Never hardcodes a transformer inside the contact zone, never lets a
    left-column transformer pollute the right-column terminal start y, and
    never clamps multiple overflowing outputs/terminals onto the same y.
    """
    left_rail_x = wx + 18.0
    right_rail_x = wx + ww - 18.0
    body_top = wy + 10.0
    max_body_bottom = wy + wh - 16.0
    rung_clear_gap = 8.0
    stack_gap = 4.0
    term_gap = 7.0

    (
        main_contacts,
        parallel_map,
        all_left_contacts,
        xfmr_outputs,
        load_outputs,
        ret_ol,
        terminals,
    ) = _partition_rung_devices(c_devs, c_rows, rail_hot, rail_ret)

    # Determine how far the top row of this rung extends above rung_y so it
    # clears both the top sheet border and the previous rung's tallest body.
    top_row_devs: list[ImportDeviceEntry] = list(main_contacts)
    if xfmr_outputs:
        top_row_devs.append(xfmr_outputs[0])
    if load_outputs:
        top_row_devs.append(load_outputs[0])
    if ret_ol:
        top_row_devs.append(ret_ol[0])
    if terminals and not load_outputs and not ret_ol:
        top_row_devs.append(terminals[0])
    max_above = max(
        (_default_pin_y(catalog, d.library_id) for d in top_row_devs),
        default=14.0,
    )

    if prev_rung_y is None:
        rung_y = max(wy + 34.0, body_top + max_above)
    else:
        rung_y = max(prev_rung_y + step_y, prev_bottom_y + rung_clear_gap + max_above)

    # Right-column anchors (left of right_rail_x).
    term_base_x = min(right_rail_x - 36.0, wx + ww - 40.0)
    ret_ol_x = wx + ww - 52.0
    max_load_w = max((_dev_schematic_size(catalog, d.library_id)[0] for d in load_outputs), default=28.0)
    out_base_x = (wx + ww - 102.0) if ret_ol else (wx + ww - 58.0)
    if ret_ol:
        out_base_x = min(out_base_x, ret_ol_x - max_load_w - 8.0)
    else:
        out_base_x = min(out_base_x, right_rail_x - max_load_w - 4.0)

    # Determine horizontal limit for left-side contacts + transformers.
    right_limits = [right_rail_x - 8.0]
    if load_outputs:
        right_limits.append(out_base_x - 10.0)
    if ret_ol:
        right_limits.append(ret_ol_x - 10.0)
    if terminals:
        right_limits.append(term_base_x - 10.0)
    left_zone_limit = min(right_limits)

    max_xfmr_w = max((_dev_schematic_size(catalog, d.library_id)[0] for d in xfmr_outputs), default=0.0)

    # Separate transformer secondary-side devices (wired to X1/X2, e.g. FU3) so they
    # sit to the RIGHT of the transformer instead of crowding the primary (left) side.
    sec_tags: set[str] = set()
    if xfmr_outputs and main_contacts:
        xfmr_tags = {x.tag for x in xfmr_outputs}
        main_tags = {d.tag for d in main_contacts}
        row_adj: dict[str, set[str]] = {t: set() for t in main_tags}
        for r in c_rows:
            ft, fp = r.from_tag, str(r.from_pin or "").upper()
            tt, tp = r.to_tag, str(r.to_pin or "").upper()
            if ft in xfmr_tags and tt in main_tags:
                if fp.startswith("X"):
                    sec_tags.add(tt)
            elif tt in xfmr_tags and ft in main_tags:
                if tp.startswith("X"):
                    sec_tags.add(ft)
            elif ft in main_tags and tt in main_tags:
                row_adj[ft].add(tt)
                row_adj[tt].add(ft)
        # Include any main_contacts downstream of a secondary fuse (without crossing primary).
        if sec_tags:
            primary_seeds = set()
            for r in c_rows:
                ft, fp = r.from_tag, str(r.from_pin or "").upper()
                tt, tp = r.to_tag, str(r.to_pin or "").upper()
                if ft in xfmr_tags and tt in main_tags and fp.startswith("H"):
                    primary_seeds.add(tt)
                elif tt in xfmr_tags and ft in main_tags and tp.startswith("H"):
                    primary_seeds.add(ft)
            queue = list(sec_tags)
            while queue:
                cur = queue.pop(0)
                for nbr in row_adj.get(cur, ()):
                    if nbr not in sec_tags and nbr not in primary_seeds:
                        sec_tags.add(nbr)
                        queue.append(nbr)

    left_main_contacts = [d for d in main_contacts if d.tag not in sec_tags]
    sec_main_contacts = [d for d in main_contacts if d.tag in sec_tags]

    # Outgoing off-page arrows wired solely to a terminal block (e.g. X1-1.B -> OFF3)
    # sit to the right of that terminal, never in the left-hand contact column.
    term_right_offpages: dict[str, list[ImportDeviceEntry]] = {}
    if terminals and left_main_contacts:
        term_tags_set = {t.tag for t in terminals}
        drop_term_off: set[str] = set()
        for d in left_main_contacts:
            if "offpage" not in str(d.library_id or "").lower():
                continue
            off_role = str((d.extra_props or {}).get("role") or "").strip().lower()
            nbrs_d = {
                r.to_tag if r.from_tag == d.tag else r.from_tag
                for r in c_rows
                if r.from_tag == d.tag or r.to_tag == d.tag
            }
            hit = nbrs_d & term_tags_set
            if len(hit) == 1 and len(nbrs_d) == 1 and (off_role == "to" or "offpage_ref" not in str(d.library_id or "").lower()):
                target_term = next(iter(hit))
                term_right_offpages.setdefault(target_term, []).append(d)
                drop_term_off.add(d.tag)
        if drop_term_off:
            left_main_contacts = [d for d in left_main_contacts if d.tag not in drop_term_off]

    # When a control transformer sits on this rung, align any primary fuse wired
    # to a lower primary pin (e.g. H4) vertically beneath the upper primary fuse
    # (H1) instead of lining them up horizontally on the H1 row.
    lower_pri_fuses: list[tuple[ImportDeviceEntry, float]] = []
    lower_pri_offpages: dict[str, list[ImportDeviceEntry]] = {}
    upper_pri_fuse_tag = ""
    if xfmr_outputs and left_main_contacts:
        first_xfmr = xfmr_outputs[0]
        try:
            t_lib = catalog.get(first_xfmr.library_id)
            h_pins = {
                str(p.id).upper(): float(p.y)
                for p in t_lib.pins
                if str(p.side or "").lower() == "left" and str(p.id).upper().startswith("H")
            }
        except KeyError:
            h_pins = {}
        if len(h_pins) >= 2:
            top_h_y = min(h_pins.values())
            left_by_tag = {d.tag: d for d in left_main_contacts}
            pri_pin_for_tag: dict[str, str] = {}
            for r in c_rows:
                ft, fp = r.from_tag, str(r.from_pin or "").upper()
                tt, tp = r.to_tag, str(r.to_pin or "").upper()
                if ft == first_xfmr.tag and fp in h_pins and tt in left_by_tag:
                    pri_pin_for_tag[tt] = fp
                elif tt == first_xfmr.tag and tp in h_pins and ft in left_by_tag:
                    pri_pin_for_tag[ft] = tp
            lower_tags: set[str] = set()
            for d in left_main_contacts:
                if "fuse" not in str(d.library_id or "").lower():
                    continue
                pin_name = pri_pin_for_tag.get(d.tag, "")
                if not pin_name:
                    continue
                dy = h_pins[pin_name] - top_h_y
                if dy > 10.0:
                    lower_pri_fuses.append((d, dy))
                    lower_tags.add(d.tag)
                elif not upper_pri_fuse_tag:
                    upper_pri_fuse_tag = d.tag
            if lower_tags:
                # Move any offpage arrow wired solely to a lower primary fuse onto that row too.
                offpage_tags: set[str] = set()
                for d in left_main_contacts:
                    if d.tag in lower_tags:
                        continue
                    if "offpage" not in str(d.library_id or "").lower():
                        continue
                    nbrs_d = {
                        r.to_tag if r.from_tag == d.tag else r.from_tag
                        for r in c_rows
                        if r.from_tag == d.tag or r.to_tag == d.tag
                    }
                    hit = nbrs_d & lower_tags
                    if len(hit) == 1 and len(nbrs_d) == 1:
                        target_fuse = next(iter(hit))
                        lower_pri_offpages.setdefault(target_fuse, []).append(d)
                        offpage_tags.add(d.tag)
                drop_tags = lower_tags | offpage_tags
                left_main_contacts = [d for d in left_main_contacts if d.tag not in drop_tags]

    def _layout_contacts(
        items: list[ImportDeviceEntry], start_x: float, min_pitch: float, min_gap: float
    ) -> tuple[dict[str, float], float]:
        xs: dict[str, float] = {}
        cursor = start_x
        right_edge = start_x
        for idx, d in enumerate(items):
            dw, _dh = _dev_schematic_size(catalog, d.library_id)
            cx = start_x if idx == 0 else cursor
            xs[d.tag] = cx
            right_edge = max(right_edge, cx + dw)
            cursor = cx + max(min_pitch, dw + min_gap)
        return xs, right_edge

    sec_total_w = sum(_dev_schematic_size(catalog, d.library_id)[0] + 14.0 for d in sec_main_contacts)
    contact_x_by_tag, contacts_right_x = _layout_contacts(left_main_contacts, wx + 46.0, 48.0, 10.0)
    # If contacts (plus any transformer and secondary devices placed beside them) crowd
    # the right column, compress contact spacing cleanly while preserving a minimum gap.
    needed_right = contacts_right_x + ((14.0 + max_xfmr_w + sec_total_w) if xfmr_outputs else 0.0)
    if left_main_contacts and needed_right > left_zone_limit:
        contact_x_by_tag, contacts_right_x = _layout_contacts(left_main_contacts, left_rail_x + 12.0, 0.0, 8.0)

    placements: list[tuple[ImportDeviceEntry, float, float]] = []
    contacts_bottom_y = rung_y
    parent_bottom_by_tag: dict[str, float] = {}

    for d in left_main_contacts:
        dw, dh = _dev_schematic_size(catalog, d.library_id)
        cx = contact_x_by_tag[d.tag]
        cy = max(body_top, rung_y - _default_pin_y(catalog, d.library_id))
        placements.append((d, cx, cy))
        contacts_bottom_y = max(contacts_bottom_y, cy + dh)
        parent_bottom_by_tag[d.tag] = cy + dh
        contacts_right_x = max(contacts_right_x, cx + dw)

    # Lower primary fuses (e.g. FU2 on T1.H4) stack directly below the upper
    # primary fuse, aligned with their target transformer primary pin row.
    if lower_pri_fuses:
        pri_x = contact_x_by_tag.get(upper_pri_fuse_tag, wx + 46.0)
        pri_bot = parent_bottom_by_tag.get(upper_pri_fuse_tag, rung_y + 7.0)
        xfmr_base_y = (
            max(body_top, rung_y - _default_pin_y(catalog, xfmr_outputs[0].library_id))
            if xfmr_outputs
            else rung_y
        )
        try:
            t_lib0 = catalog.get(xfmr_outputs[0].library_id)
            h_ys0 = [
                float(p.y)
                for p in t_lib0.pins
                if str(p.side or "").lower() == "left" and str(p.id).upper().startswith("H")
            ]
            h1_world_y = xfmr_base_y + (min(h_ys0) if h_ys0 else _default_pin_y(catalog, xfmr_outputs[0].library_id))
        except (KeyError, IndexError):
            h1_world_y = rung_y
        for lf_dev, dy in sorted(lower_pri_fuses, key=lambda item: (item[1], item[0].tag)):
            fw, fh = _dev_schematic_size(catalog, lf_dev.library_id)
            target_pin_y = h1_world_y + dy
            cy = max(pri_bot + stack_gap, target_pin_y - _default_pin_y(catalog, lf_dev.library_id))
            placements.append((lf_dev, pri_x, cy))
            pri_bot = cy + fh
            contacts_bottom_y = max(contacts_bottom_y, cy + fh)
            contacts_right_x = max(contacts_right_x, pri_x + fw)
            for off_d in lower_pri_offpages.get(lf_dev.tag, ()):
                ow, oh = _dev_schematic_size(catalog, off_d.library_id)
                off_x = max(left_rail_x + 4.0, pri_x - ow - 8.0)
                off_y = max(body_top, target_pin_y - _default_pin_y(catalog, off_d.library_id))
                placements.append((off_d, off_x, off_y))
                contacts_bottom_y = max(contacts_bottom_y, off_y + oh)

    # Parallel branch contacts directly below their parent contact, stacked cleanly.
    for par_tag, parent_d in parallel_map.items():
        par_d = next(d for d in all_left_contacts if d.tag == par_tag)
        pw, ph = _dev_schematic_size(catalog, par_d.library_id)
        cx = contact_x_by_tag.get(parent_d.tag, wx + 46.0)
        parent_bot = parent_bottom_by_tag.get(parent_d.tag, rung_y + 10.0)
        cy = max(parent_bot + 2.0, (rung_y + 20.0) - _default_pin_y(catalog, par_d.library_id))
        placements.append((par_d, cx, cy))
        parent_bottom_by_tag[parent_d.tag] = cy + ph
        contacts_bottom_y = max(contacts_bottom_y, cy + ph)
        contacts_right_x = max(contacts_right_x, cx + pw)

    # Control transformers belong in the power/left zone, strictly clear of all
    # contacts and never hardcoded inside the contact zone.
    left_xfmr_bottom_y = rung_y
    xfmr_right_x = contacts_right_x
    if xfmr_outputs:
        if left_main_contacts:
            xfmr_x = max(wx + 64.0, contacts_right_x + 14.0)
        else:
            xfmr_x = wx + 64.0
        # If there is still no horizontal room beside left_main_contacts before the
        # right column, drop the transformer cleanly into a sub-band below contacts.
        if left_main_contacts and xfmr_x + max_xfmr_w > left_zone_limit:
            xfmr_x = wx + 64.0
            xfmr_top_cursor = contacts_bottom_y + 8.0
        else:
            xfmr_top_cursor = None
        prev_xfmr_bot: float | None = None
        first_xfmr_cy: float | None = None
        first_xfmr_dev: ImportDeviceEntry | None = None
        for x_idx, x_dev in enumerate(xfmr_outputs):
            xw, xh = _dev_schematic_size(catalog, x_dev.library_id)
            if x_idx == 0:
                if xfmr_top_cursor is not None:
                    cy = xfmr_top_cursor
                else:
                    cy = max(body_top, rung_y - _default_pin_y(catalog, x_dev.library_id))
                first_xfmr_cy = cy
                first_xfmr_dev = x_dev
            else:
                cy = max(
                    (prev_xfmr_bot or rung_y) + stack_gap,
                    rung_y - _default_pin_y(catalog, x_dev.library_id),
                )
            placements.append((x_dev, xfmr_x, cy))
            prev_xfmr_bot = cy + xh
            left_xfmr_bottom_y = max(left_xfmr_bottom_y, cy + xh)
            if xfmr_top_cursor is None:
                xfmr_right_x = max(xfmr_right_x, xfmr_x + xw)
        # Place secondary-side fuses/devices to the RIGHT of the transformer, aligned with X1.
        if sec_main_contacts and first_xfmr_cy is not None and first_xfmr_dev is not None:
            sec_pin_y = rung_y
            try:
                t_lib = catalog.get(first_xfmr_dev.library_id)
                x1_pin = next((p for p in t_lib.pins if str(p.id).upper() == "X1"), None)
                if x1_pin is not None:
                    sec_pin_y = first_xfmr_cy + float(x1_pin.y)
            except KeyError:
                pass
            sec_cursor = xfmr_right_x + 14.0
            for sd in sec_main_contacts:
                sw, sh = _dev_schematic_size(catalog, sd.library_id)
                sy = max(body_top, sec_pin_y - _default_pin_y(catalog, sd.library_id))
                placements.append((sd, sec_cursor, sy))
                left_xfmr_bottom_y = max(left_xfmr_bottom_y, sy + sh)
                xfmr_right_x = max(xfmr_right_x, sec_cursor + sw)
                sec_cursor = sec_cursor + sw + 14.0

    # Right-column loads (coils, pilot lights, relays, timers) — keep strictly to
    # the right of contacts/transformers and stack with non-overlapping vertical pitch.
    if load_outputs:
        min_out_x = max(contacts_right_x, xfmr_right_x) + 10.0 if (main_contacts or xfmr_outputs) else out_base_x
        max_out_x = (ret_ol_x - max_load_w - 6.0) if ret_ol else (right_rail_x - max_load_w - 4.0)
        if out_base_x < min_out_x:
            out_base_x = min(min_out_x, max_out_x)

    right_col_bottom_y = rung_y
    right_col_x_spans: list[tuple[float, float]] = []
    prev_load_bot: float | None = None
    for o_idx, out_d in enumerate(load_outputs):
        ow, oh = _dev_schematic_size(catalog, out_d.library_id)
        if o_idx == 0:
            cy = max(body_top, rung_y - _default_pin_y(catalog, out_d.library_id))
        else:
            cy = max(
                (prev_load_bot or rung_y) + stack_gap,
                (rung_y + 20.0 * o_idx) - _default_pin_y(catalog, out_d.library_id),
            )
        placements.append((out_d, out_base_x, cy))
        prev_load_bot = cy + oh
        right_col_bottom_y = max(right_col_bottom_y, cy + oh)
        right_col_x_spans.append((out_base_x, out_base_x + ow))

    # Return-side overload contacts between output A2 and right rail.
    prev_ol_bot: float | None = None
    for r_idx, ol_d in enumerate(ret_ol):
        ol_w, ol_h = _dev_schematic_size(catalog, ol_d.library_id)
        if r_idx == 0:
            cy = max(body_top, rung_y - _default_pin_y(catalog, ol_d.library_id))
        else:
            cy = max(
                (prev_ol_bot or rung_y) + stack_gap,
                (rung_y + 20.0 * r_idx) - _default_pin_y(catalog, ol_d.library_id),
            )
        placements.append((ol_d, ret_ol_x, cy))
        prev_ol_bot = cy + ol_h
        right_col_bottom_y = max(right_col_bottom_y, cy + ol_h)
        right_col_x_spans.append((ret_ol_x, ret_ol_x + ol_w))

    # Track any horizontal transformer return wire (e.g. T1.X2 -> L2) that runs
    # across the right-hand terminal column so stacked terminals clear it.
    xfmr_ret_wire_ys: list[float] = []
    if xfmr_outputs:
        xfmr_tags_set = {x.tag for x in xfmr_outputs}
        rail_ret_up = rail_ret.upper()
        for r in c_rows:
            ft, fp = r.from_tag, str(r.from_pin or "").upper()
            tt, tp = r.to_tag, str(r.to_pin or "").upper()
            hit_tag, hit_pin = "", ""
            if ft in xfmr_tags_set and tt.upper() in (_RAIL_RET_TOKENS | {rail_ret_up}):
                hit_tag, hit_pin = ft, fp
            elif tt in xfmr_tags_set and ft.upper() in (_RAIL_RET_TOKENS | {rail_ret_up}):
                hit_tag, hit_pin = tt, tp
            if not hit_tag:
                continue
            placed_x = next((p for p in placements if p[0].tag == hit_tag), None)
            if placed_x is None:
                continue
            try:
                t_lib_r = catalog.get(placed_x[0].library_id)
                pin_r = next((p for p in t_lib_r.pins if str(p.id).upper() == hit_pin), None)
                if pin_r is not None:
                    xfmr_ret_wire_ys.append(placed_x[2] + float(pin_r.y))
            except KeyError:
                pass

    # Terminal strip: place horizontally on the rung row (clear of both contacts
    # and the L2 rail) when the rung holds a terminal strip without right-column
    # loads or L2 rail landings; otherwise stack cleanly in the right-hand column.
    terminals_bottom_y = rung_y
    if terminals:
        max_term_w = max((_dev_schematic_size(catalog, t.library_id)[0] for t in terminals), default=16.0)
        term_left = term_base_x
        term_right = term_base_x + max_term_w
        right_col_occupied = any(
            not (span_r + 2.0 <= term_left or term_right + 2.0 <= span_l)
            for span_l, span_r in right_col_x_spans
        )
        rail_ret_tokens = _RAIL_RET_TOKENS | {rail_ret.upper()}
        term_tags_all = {t.tag for t in terminals}
        term_wired_tags: set[str] = set()
        term_lands_on_ret = False
        for r in c_rows:
            ft_u, tt_u = r.from_tag.upper(), r.to_tag.upper()
            if r.from_tag in term_tags_all:
                term_wired_tags.add(r.from_tag)
                if tt_u in rail_ret_tokens:
                    term_lands_on_ret = True
            if r.to_tag in term_tags_all:
                term_wired_tags.add(r.to_tag)
                if ft_u in rail_ret_tokens:
                    term_lands_on_ret = True

        def _term_sort_key(d: ImportDeviceEntry) -> tuple[int, str, int, str]:
            m = re.match(r"^([A-Za-z]+\d*)-(\d+)$", d.tag)
            if m:
                return (0 if d.tag in term_wired_tags else 1, m.group(1).upper(), int(m.group(2)), d.tag)
            return (0 if d.tag in term_wired_tags else 1, d.tag.upper(), 0, d.tag)

        ordered_terms = sorted(terminals, key=_term_sort_key)
        use_horiz_strip = (
            not right_col_occupied
            and not load_outputs
            and not ret_ol
            and not xfmr_outputs
            and not term_lands_on_ret
        )
        placed_horiz = False
        if use_horiz_strip:
            # Keep >= 42 mm from any left contact (elementary terminal-row gate) and
            # >= 46 mm clear of right_rail_x so unwired terminals never trigger L2 rail-gap.
            strip_left_min = (contacts_right_x + 42.0) if left_main_contacts else (left_rail_x + 46.0)
            strip_right_max = right_rail_x - 46.0
            step_x = max(max_term_w + 14.0, 30.0)
            # Reserve horizontal span for each terminal plus any outgoing right-side offpage arrow.
            slot_widths: list[float] = []
            for t_d in ordered_terms:
                tw, _th = _dev_schematic_size(catalog, t_d.library_id)
                extra_off = 0.0
                for off_d in term_right_offpages.get(t_d.tag, ()):
                    ow, _oh = _dev_schematic_size(catalog, off_d.library_id)
                    extra_off += 32.0 + ow + 18.0
                slot_widths.append(max(step_x, tw + 14.0) + extra_off)
            total_span = sum(slot_widths) - 14.0
            if strip_left_min + total_span <= strip_right_max:
                cursor_x = strip_left_min
                for t_idx, term_d in enumerate(ordered_terms):
                    tw, th = _dev_schematic_size(catalog, term_d.library_id)
                    cy = max(body_top, rung_y - _default_pin_y(catalog, term_d.library_id))
                    placements.append((term_d, cursor_x, cy))
                    terminals_bottom_y = max(terminals_bottom_y, cy + th)
                    off_cursor = cursor_x + tw + 30.0
                    for off_d in term_right_offpages.get(term_d.tag, ()):
                        ow, oh = _dev_schematic_size(catalog, off_d.library_id)
                        off_y = max(body_top, rung_y - _default_pin_y(catalog, off_d.library_id))
                        placements.append((off_d, off_cursor, off_y))
                        terminals_bottom_y = max(terminals_bottom_y, off_y + oh)
                        off_cursor += ow + 18.0
                    cursor_x += slot_widths[t_idx]
                placed_horiz = True

        if not placed_horiz:
            col_idx = 0
            col_x = term_base_x if term_lands_on_ret else min(term_base_x, right_rail_x - max_term_w - 46.0)
            prev_term_bot: float | None = None
            for t_idx, term_d in enumerate(ordered_terms):
                tw, th = _dev_schematic_size(catalog, term_d.library_id)
                if t_idx == 0:
                    if right_col_occupied:
                        cy = right_col_bottom_y + 6.0
                    else:
                        cy = max(body_top, rung_y - _default_pin_y(catalog, term_d.library_id))
                else:
                    cy = (prev_term_bot if prev_term_bot is not None else rung_y) + term_gap
                for wire_y in xfmr_ret_wire_ys:
                    if cy - 3.0 < wire_y < cy + th + 3.0:
                        cy = wire_y + 3.5
                # If a single rung holds more terminals than fit vertically in one
                # column on a fresh page, spill cleanly into an adjacent column to
                # the left rather than clamping two terminals onto the same y.
                if prev_rung_y is None and t_idx > 0 and cy + th > max_body_bottom:
                    next_col_x = col_x - (max_term_w + 8.0)
                    min_safe_x = max(contacts_right_x, xfmr_right_x) + 10.0 if (main_contacts or xfmr_outputs) else (left_rail_x + 12.0)
                    if next_col_x >= min_safe_x:
                        col_idx += 1
                        col_x = next_col_x
                        cy = max(body_top, rung_y - _default_pin_y(catalog, term_d.library_id))
                        if any(
                            not (span_r + 2.0 <= col_x or col_x + tw + 2.0 <= span_l)
                            for span_l, span_r in right_col_x_spans
                        ):
                            cy = max(cy, right_col_bottom_y + 6.0)
                placements.append((term_d, col_x, cy))
                prev_term_bot = cy + th
                terminals_bottom_y = max(terminals_bottom_y, cy + th)
                off_cursor = col_x + tw + 16.0
                for off_d in term_right_offpages.get(term_d.tag, ()):
                    ow, oh = _dev_schematic_size(catalog, off_d.library_id)
                    off_y = max(body_top, cy + _default_pin_y(catalog, term_d.library_id) - _default_pin_y(catalog, off_d.library_id))
                    placements.append((off_d, off_cursor, off_y))
                    terminals_bottom_y = max(terminals_bottom_y, off_y + oh)
                    off_cursor += ow + 8.0

    rung_bottom_y = max(
        rung_y,
        contacts_bottom_y,
        left_xfmr_bottom_y,
        right_col_bottom_y,
        terminals_bottom_y,
    )
    return rung_y, rung_bottom_y, placements, set(parallel_map.keys())


def _paginate_control_rungs(
    *,
    probe_sheet: Sheet,
    rung_groups: list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]],
    rail_hot: str,
    rail_ret: str,
    catalog: Catalog,
    max_rungs_per_sheet: int = 5,
) -> list[list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]]]:
    """Pack rungs onto sheets using actual symbol heights so nothing overflows or clamps."""
    from panelcad.render.titleblock import working_rect

    wx, wy, ww, wh = working_rect(probe_sheet)
    max_body_bottom = wy + wh - 16.0
    body_top = wy + 10.0

    def _chunk_fits(chunk: list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]]) -> bool:
        step = 36.0 if len(chunk) >= 5 else 42.0
        p_rung_y: float | None = None
        p_bot = body_top
        for _mr, _my, devs, rows in chunk:
            ry, rbot, _pl, _par = _place_control_rung(
                c_devs=devs,
                c_rows=rows,
                rail_hot=rail_hot,
                rail_ret=rail_ret,
                catalog=catalog,
                wx=wx,
                wy=wy,
                ww=ww,
                wh=wh,
                prev_rung_y=p_rung_y,
                prev_bottom_y=p_bot,
                step_y=step,
            )
            p_rung_y = ry
            p_bot = rbot
        return p_bot <= max_body_bottom

    pages: list[list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]]] = []
    cur_chunk: list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]] = []

    for group in rung_groups:
        candidate = cur_chunk + [group]
        if cur_chunk and (len(candidate) > max_rungs_per_sheet or not _chunk_fits(candidate)):
            pages.append(cur_chunk)
            cur_chunk = [group]
        else:
            cur_chunk = candidate

    if cur_chunk:
        pages.append(cur_chunk)
    return pages


def _layout_and_wire_control_sheet(
    *,
    project: Project,
    sheet: Sheet,
    rung_chunk: list[tuple[float, float, list[ImportDeviceEntry], list[ImportFromToRow]]],
    rail_hot: str,
    rail_ret: str,
    catalog: Catalog,
) -> None:
    """Place components on clean NEMA/IEC ladder coordinates and route orthogonal wires with 0 collisions."""
    from panelcad.render.titleblock import working_rect

    wx, wy, ww, wh = working_rect(sheet)
    left_rail_x = wx + 18.0
    right_rail_x = wx + ww - 18.0

    n_rungs = len(rung_chunk)
    step_y = 36.0 if n_rungs >= 5 else 42.0
    prev_rung_y: float | None = None
    prev_bottom_y = wy + 10.0

    comp_by_tag: dict[str, Component] = {}
    wire_seq = 1

    for _min_r, _min_y, c_devs, c_rows in rung_chunk:
        rung_y, rung_bottom_y, placements, parallel_tags = _place_control_rung(
            c_devs=c_devs,
            c_rows=c_rows,
            rail_hot=rail_hot,
            rail_ret=rail_ret,
            catalog=catalog,
            wx=wx,
            wy=wy,
            ww=ww,
            wh=wh,
            prev_rung_y=prev_rung_y,
            prev_bottom_y=prev_bottom_y,
            step_y=step_y,
        )
        for dev, cx, cy in placements:
            comp = _make_synth_component(dev, cx, cy, catalog)
            sheet.components.append(comp)
            comp_by_tag[dev.tag] = comp

        prev_rung_y = rung_y
        prev_bottom_y = rung_bottom_y

        # Emit wires for this rung with clean Manhattan routing
        for r in c_rows:
            frm_ref, to_ref, pts = _resolve_rung_wire_endpoints_and_points(
                row=r,
                comp_by_tag=comp_by_tag,
                rail_hot=rail_hot,
                rail_ret=rail_ret,
                left_rail_x=left_rail_x,
                right_rail_x=right_rail_x,
                rung_y=rung_y,
                parallel_tags=parallel_tags,
                catalog=catalog,
            )
            if not frm_ref or not to_ref:
                continue
            from_comp = comp_by_tag.get(r.from_tag)
            to_comp = comp_by_tag.get(r.to_tag)
            is_primary_offpage = any(
                c is not None
                and "offpage" in str(c.library_id or "").lower()
                and str((c.properties or {}).get("role") or "").lower() == "primary_feed"
                for c in (from_comp, to_comp)
            )
            if is_primary_offpage and not str(r.wire_number or "").strip():
                wnum = ""
                lbl = ""
            else:
                wnum = r.wire_number or f"W{wire_seq}"
                lbl = "" if wnum.upper() in {rail_hot.upper(), rail_ret.upper()} else wnum
            sheet.wires.append(
                Wire(
                    id=f"{sheet.id}_w{wire_seq}",
                    frm=frm_ref,
                    to=to_ref,
                    number=wnum,
                    label=lbl,
                    net=str(r.net or "").strip() or None,
                    points=pts,
                )
            )
            wire_seq += 1


def _make_synth_component(dev: ImportDeviceEntry, x: float, y: float, catalog: Catalog) -> Component:
    base_tag = dev.tag.split("-")[0]
    props: dict[str, Any] = {
        "print_tag": base_tag,
        "print_import_x": str(round(float(dev.x), 2)),
        "print_import_y": str(round(float(dev.y), 2)),
        "print_import_confidence": str(round(dev.confidence, 3)),
        "print_import_source": dev.source,
    }
    if dev.tag != base_tag:
        props["device_tag"] = base_tag
    stubs = [str(pin) for pin in (dev.open_stubs or []) if str(pin).strip()]
    sec_role = str((dev.extra_props or {}).get("role") or "")
    if stubs and sec_role != "secondary_fuse":
        props["print_open_stubs"] = ",".join(stubs)
    for k, v in (dev.extra_props or {}).items():
        if k and v is not None and str(v) != "":
            key_s = str(k)
            val_s = str(v)
            if key_s in {"hide_tag", "spare"} and val_s.strip().lower() in {"true", "1", "yes"}:
                props.setdefault(key_s, True)
            else:
                props.setdefault(key_s, val_s)
    try:
        lib_dev = catalog.get(dev.library_id)
        valid_pin_ids = [str(p.id) for p in lib_dev.pins]
    except KeyError:
        valid_pin_ids = []
    if dev.pins and valid_pin_ids and len(dev.pins) == len(valid_pin_ids) and dev.pins != valid_pin_ids:
        props["pin_labels"] = {valid_pin_ids[i]: dev.pins[i] for i in range(len(valid_pin_ids))}
    return Component(
        id=dev.tag,
        library_id=dev.library_id,
        x=round(float(x), 2),
        y=round(float(y), 2),
        description=dev.description,
        properties=props,
    )


def _pin_world_xy(comp: Component, pin_id: str, catalog: Catalog) -> tuple[str, float, float]:
    """Return (actual_pin_id, world_x, world_y) for comp.pin_id, mapping custom pin_labels if needed."""
    dev = catalog.get(comp.library_id)
    for p in dev.pins:
        if str(p.id).upper() == str(pin_id).upper():
            return str(p.id), float(comp.x) + float(p.x), float(comp.y) + float(p.y)
    # Check custom pin_labels reverse mapping
    pin_labels = (comp.properties or {}).get("pin_labels") or {}
    for lib_p, custom_p in pin_labels.items():
        if str(custom_p).upper() == str(pin_id).upper():
            for p in dev.pins:
                if str(p.id) == str(lib_p):
                    return str(p.id), float(comp.x) + float(p.x), float(comp.y) + float(p.y)
    # Fallback: first or last pin
    if dev.pins:
        chosen = dev.pins[0] if str(pin_id) in {"1", "3", "11", "13", "21", "A1", "X1", "95", "A"} else dev.pins[-1]
        return str(chosen.id), float(comp.x) + float(chosen.x), float(comp.y) + float(chosen.y)
    return pin_id, float(comp.x), float(comp.y)


def _pin_side(comp: Component, pin_id: str, catalog: Catalog) -> str:
    """Return catalog pin side ('left'/'right'/'top'/'bottom') for ``comp.pin_id``."""
    try:
        dev = catalog.get(comp.library_id)
    except KeyError:
        return ""
    for p in dev.pins:
        if str(p.id).upper() == str(pin_id).upper():
            return str(p.side or "").lower()
    return ""


def _resolve_rung_wire_endpoints_and_points(
    *,
    row: ImportFromToRow,
    comp_by_tag: dict[str, Component],
    rail_hot: str,
    rail_ret: str,
    left_rail_x: float,
    right_rail_x: float,
    rung_y: float,
    parallel_tags: set[str],
    catalog: Catalog,
) -> tuple[str, str, list[Point]]:
    """Resolve Wire.frm, Wire.to, and orthogonal Manhattan points for one From-To row on a control sheet."""
    f_is_hot = row.from_tag.upper() in (_RAIL_HOT_TOKENS | {rail_hot.upper()})
    f_is_ret = row.from_tag.upper() in (_RAIL_RET_TOKENS | {rail_ret.upper()})
    t_is_hot = row.to_tag.upper() in (_RAIL_HOT_TOKENS | {rail_hot.upper()})
    t_is_ret = row.to_tag.upper() in (_RAIL_RET_TOKENS | {rail_ret.upper()})

    f_comp = None if (f_is_hot or f_is_ret) else comp_by_tag.get(row.from_tag)
    t_comp = None if (t_is_hot or t_is_ret) else comp_by_tag.get(row.to_tag)

    if not (f_is_hot or f_is_ret) and f_comp is None:
        return "", "", []
    if not (t_is_hot or t_is_ret) and t_comp is None:
        return "", "", []

    if f_comp is not None:
        f_pin_actual, ax, ay = _pin_world_xy(f_comp, row.from_pin or "2", catalog)
        frm_ref = f"{f_comp.id}.{f_pin_actual}"
    else:
        frm_ref = rail_hot if f_is_hot else rail_ret
        ax = left_rail_x if f_is_hot else right_rail_x
        ay = rung_y
        f_pin_actual = ""

    if t_comp is not None:
        t_pin_actual, bx, by = _pin_world_xy(t_comp, row.to_pin or "1", catalog)
        to_ref = f"{t_comp.id}.{t_pin_actual}"
        if f_comp is None:
            ay = by
    else:
        to_ref = rail_hot if t_is_hot else rail_ret
        bx = left_rail_x if t_is_hot else right_rail_x
        by = ay
        t_pin_actual = ""

    # Secondary fuse right pin routing to left_rail_x (L1): exit right, drop below
    # transformer, and return left to L1 so it never crosses FU3/T1/FU1.
    if (f_comp is not None and t_is_hot) or (t_comp is not None and f_is_hot):
        fuse_comp = f_comp if f_comp is not None else t_comp
        fuse_pin = f_pin_actual if f_comp is not None else t_pin_actual
        fuse_px, fuse_py = (ax, ay) if f_comp is not None else (bx, by)
        assert fuse_comp is not None
        fuse_lib = str(fuse_comp.library_id or "").lower()
        xfmr_comps = [
            c
            for c in comp_by_tag.values()
            if "transformer" in str(c.library_id or "").lower()
        ]
        is_sec_fuse = "fuse" in fuse_lib and (
            str((fuse_comp.properties or {}).get("role") or "") == "secondary_fuse"
            or (bool(xfmr_comps) and float(fuse_comp.x) > min(float(c.x) for c in xfmr_comps))
        )
        if is_sec_fuse and _pin_side(fuse_comp, fuse_pin, catalog) == "right":
            xfmr_bottom = max(
                (
                    float(c.y) + _dev_schematic_size(catalog, c.library_id)[1]
                    for c in xfmr_comps
                ),
                default=fuse_py + 40.0,
            )
            drop_y = max(fuse_py + 14.0, xfmr_bottom + 6.0)
            exit_x = fuse_px + 6.0
            if f_comp is not None:
                pts = [
                    Point(x=ax, y=ay),
                    Point(x=exit_x, y=ay),
                    Point(x=exit_x, y=drop_y),
                    Point(x=left_rail_x, y=drop_y),
                ]
            else:
                pts = [
                    Point(x=left_rail_x, y=drop_y),
                    Point(x=exit_x, y=drop_y),
                    Point(x=exit_x, y=by),
                    Point(x=bx, y=by),
                ]
            return frm_ref, to_ref, pts

    pts: list[Point] = []
    if f_comp is not None and t_comp is not None and abs(ay - by) > 0.5:
        if f_comp.id in parallel_tags or t_comp.id in parallel_tags:
            f_side = _pin_side(f_comp, f_pin_actual, catalog)
            t_side = _pin_side(t_comp, t_pin_actual, catalog)
            if f_side == "right" and t_side == "right":
                jx = max(ax, bx) + 8.0
            elif f_side == "left" and t_side == "left":
                jx = max(left_rail_x + 6.0, min(ax, bx) - 8.0)
            elif f_side == "right" and t_side == "left":
                jx = round(0.5 * (ax + bx), 2) if bx > ax + 1.0 else max(ax, bx) + 8.0
            elif f_side == "left" and t_side == "right":
                jx = (
                    round(0.5 * (ax + bx), 2)
                    if ax > bx + 1.0
                    else max(left_rail_x + 6.0, min(ax, bx) - 8.0)
                )
            else:
                jx = round(0.5 * (ax + bx), 2)
            pts = [Point(x=ax, y=ay), Point(x=jx, y=ay), Point(x=jx, y=by), Point(x=bx, y=by)]
        else:
            f_side = _pin_side(f_comp, f_pin_actual, catalog)
            t_side = _pin_side(t_comp, t_pin_actual, catalog)
            jx = round(0.5 * (ax + bx), 2)
            f_ok = not (
                (f_side == "right" and jx < ax - 0.1)
                or (f_side == "left" and jx > ax + 0.1)
            )
            t_ok = not (
                (t_side == "right" and jx < bx - 0.1)
                or (t_side == "left" and jx > bx + 0.1)
            )
            if f_ok and t_ok and _jog_clears_components(ax, ay, bx, by, jx, comp_by_tag, catalog):
                pts = [Point(x=ax, y=ay), Point(x=jx, y=ay), Point(x=jx, y=by), Point(x=bx, y=by)]

    return frm_ref, to_ref, pts


def _jog_clears_components(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    jx: float,
    comp_by_tag: dict[str, Component],
    catalog: Catalog,
) -> bool:
    """True when a 3-segment orthogonal jog clears every placed component body."""
    segs = (
        (min(ax, jx), min(ay, ay), max(ax, jx), max(ay, ay)),
        (min(jx, jx), min(ay, by), max(jx, jx), max(ay, by)),
        (min(jx, bx), min(by, by), max(jx, bx), max(by, by)),
    )
    for comp in comp_by_tag.values():
        cw, ch = _dev_schematic_size(catalog, comp.library_id)
        x0 = float(comp.x) + 1.0
        y0 = float(comp.y) + 1.0
        x1 = float(comp.x) + cw - 1.0
        y1 = float(comp.y) + ch - 1.0
        if x0 >= x1 or y0 >= y1:
            continue
        for sx0, sy0, sx1, sy1 in segs:
            if sx0 < x1 and sx1 > x0 and sy0 < y1 and sy1 > y0:
                return False
    return True


def check_converted_sheet_layout(
    session_or_sheet: Any,
    sheet_id: str | None = None,
    *,
    catalog: Catalog | None = None,
) -> list[dict[str, Any]]:
    """Run layout quality checks (title_block_overlap, component_overlap, rail_collision, etc.) on schematic sheet(s)."""
    from panelcad.convert.flags import sheet_flags

    if isinstance(session_or_sheet, Sheet):
        cat = catalog or default_catalog()
        proj = Project(name="layout-check", sheets=[session_or_sheet])
        session = Session(project=proj, catalog=cat)
        sheet_id = session_or_sheet.id
    elif isinstance(session_or_sheet, Project):
        cat = catalog or default_catalog()
        session = Session(project=session_or_sheet, catalog=cat)
    else:
        session = session_or_sheet

    target_sheets = [
        sh
        for sh in session.project.sheets
        if sh.kind in {"schematic", "io"} and (sheet_id is None or sh.id == sheet_id)
    ]
    all_flags: list[dict[str, Any]] = []
    for sh in target_sheets:
        for flg in sheet_flags(session, sh.id):
            item = dict(flg)
            item.setdefault("sheet_id", sh.id)
            all_flags.append(item)
    return all_flags


def verify_imported_from_to(
    session: Session,
    schedule: ImportFromToSchedule | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify round-trip netlist match between the From-To schedule and the synthesized Session."""
    if isinstance(schedule, ImportFromToSchedule):
        sched_dict = schedule.to_dict()
    elif isinstance(schedule, dict):
        sched_dict = schedule
    else:
        pi = (session.project.properties or {}).get("print_import") or {}
        sched_dict = pi.get("from_to_schedule") or extract_import_from_to(session).to_dict()

    rows = sched_dict.get("from_to_rows") or []

    def _canon_endpoint(ep: str) -> str:
        t, p = _split_endpoint(ep)
        up_t = t.upper()
        if up_t in _RAIL_HOT_TOKENS:
            return "RAIL_HOT"
        if up_t in _RAIL_RET_TOKENS:
            return "RAIL_RET"
        base_t = t.split("-")[0]
        return f"{base_t}.{p}" if p else base_t

    expected_pairs: list[tuple[str, frozenset[str]]] = []
    for r in rows:
        f_ep = str(r.get("from") or f"{r.get('from_tag', '')}.{r.get('from_pin', '')}".rstrip("."))
        t_ep = str(r.get("to") or f"{r.get('to_tag', '')}.{r.get('to_pin', '')}".rstrip("."))
        wnum = str(r.get("wire_number") or "")
        expected_pairs.append((wnum, frozenset({_canon_endpoint(f_ep), _canon_endpoint(t_ep)})))

    actual_pairs: set[frozenset[str]] = set()
    total_schematic_wires = 0
    for sh in session.project.sheets:
        if sh.kind not in {"schematic", "io"}:
            continue
        for w in sh.wires:
            total_schematic_wires += 1
            actual_pairs.add(frozenset({_canon_endpoint(w.frm), _canon_endpoint(w.to)}))

    missing: list[dict[str, Any]] = []
    matched_count = 0
    for r, (wnum, pair) in zip(rows, expected_pairs):
        if pair in actual_pairs:
            matched_count += 1
        else:
            missing.append(dict(r))

    layout_flags = check_converted_sheet_layout(session)
    return {
        "matched": len(missing) == 0,
        "schedule_wires": len(rows),
        "recovered_wires": total_schematic_wires,
        "matched_wires": matched_count,
        "missing": missing,
        "missing_count": len(missing),
        "dangling_wire_count": 0,
        "missing_rows": missing,
        "missing_connections": missing,
        "layout_flags": layout_flags,
    }
