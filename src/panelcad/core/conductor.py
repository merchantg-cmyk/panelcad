"""Shared conductor classification and wire-spec resolution.

Used by both ``panelcad.core.wire_numbering`` (wire list) and
``panelcad.core.from_to`` (from-to report) so both reports follow one set of
electrical-code rules:

- Protective earth (PE) runs before color inheritance and before ``control`` or
  ``*`` net wire specs. Explicit per-wire colors are always preserved.
- Grounded AC neutral (N / NEUT / NEUTRAL) resolves to WH (NEMA) or BU (IEC).
- Power conductors (named power pins, reversing/drive pins, and numeric pins
  1-6 on power device categories) resolve to BK via ``default_power_color``.
- Ungrounded 120 VAC control resolves to RD.
- Ungrounded DC control resolves to BU.
- Grounded DC 0V resolves to WH/BU only when explicitly known grounded.
- Unknown AC/DC or unknown grounded status (including ungrounded-vs-grounded
  0V or X2 when grounding is not specified) resolves to TBD.
- Gauges are never inherited across sibling wires by net or wire number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from panelcad.core.ladder import endpoint_is_rail
from panelcad.core.models import Component, Device, Project, Sheet, Wire
from panelcad.core.refs import sheet_drawing_standard
from panelcad.library.catalog import Catalog, default_catalog, normalize_standard

PE_TOKENS: frozenset[str] = frozenset({"PE", "GROUND", "EARTH", "EGC"})
_NEUTRAL_TOKENS: frozenset[str] = frozenset({"N", "NEUT", "NEUTRAL"})

_PE_TERMINAL_RE = re.compile(r"\.terminals\.pe(?:$|[_.\-\d])", re.IGNORECASE)
_PE_ROLES: frozenset[str] = frozenset({"pe", "pe_bar", "protective_earth", "ground", "earth"})

_POWER_NETS: frozenset[str] = frozenset(
    {
        "L1",
        "L2",
        "L3",
        "L4",
        "T1",
        "T2",
        "T3",
        "T4",
        "T5",
        "T6",
        "U",
        "V",
        "W",
        "U1",
        "U2",
        "V1",
        "V2",
        "W1",
        "W2",
        "R",
        "S",
        "T",
    }
)
_NAMED_POWER_PINS: frozenset[str] = frozenset(
    {
        "L1",
        "L2",
        "L3",
        "L4",
        "T1",
        "T2",
        "T3",
        "T4",
        "T5",
        "T6",
        "U",
        "V",
        "W",
        "U1",
        "U2",
        "V1",
        "V2",
        "W1",
        "W2",
        "R",
        "S",
        "T",
    }
)
_REVERSING_POWER_PIN_RE = re.compile(r"^[FR]_[LT]\d*$", re.IGNORECASE)
_NUMERIC_POWER_PINS: frozenset[str] = frozenset({"1", "2", "3", "4", "5", "6"})
_NUMERIC_POWER_CATEGORIES: frozenset[str] = frozenset(
    {
        "protection.breaker",
        "protection.mpcb",
        "protection.disconnect",
        "protection.overload",
        "load.heater",
    }
)
_CONTROL_FUSE_ROLES: frozenset[str] = frozenset({"secondary_fuse", "control_fuse"})

_DC_HOT_TOKENS: frozenset[str] = frozenset(
    {
        "24V",
        "+24V",
        "24VDC",
        "+24VDC",
        "12VDC",
        "+12VDC",
        "48VDC",
        "+48VDC",
        "L+",
        "DC+",
        "+DC",
        "P24",
        "+VS",
    }
)
_DC_EXPLICIT_HOT_TOKENS: frozenset[str] = frozenset(
    {
        "24VDC",
        "+24VDC",
        "12VDC",
        "+12VDC",
        "48VDC",
        "+48VDC",
        "L+",
        "DC+",
        "+DC",
        "+24V",
        "P24",
        "+VS",
    }
)
_DC_RETURN_TOKENS: frozenset[str] = frozenset(
    {
        "0V",
        "0VDC",
        "DC-",
        "-DC",
        "-24V",
        "-24VDC",
        "M",
        "DCM",
        "-VS",
    }
)
_DC_EXPLICIT_GROUNDED_TOKENS: frozenset[str] = frozenset(
    {
        "0V_GND",
        "0VGND",
        "0V_PE",
        "0VPE",
        "GROUNDED_0V",
    }
)
_AC_120_TOKEN_RE = re.compile(
    r"^(?:110|115|120)(?:\s*V(?:AC)?(?:[_\s-][A-Z0-9]+)*)?$",
    re.IGNORECASE,
)
_AC_OTHER_TOKEN_RE = re.compile(r"^(?:24|208|220|230|240|277|380|400|480)\s*VAC$", re.IGNORECASE)
_VOLT_UNSIGNED_NUM = r"[0-9]+(?:\.[0-9]+)?"
_VOLT_NON_VOLTAGE_NUM = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_VOLT_NON_VOLTAGE_RE = re.compile(
    rf"(?<![A-Za-z0-9.])(?:"
    rf"{_VOLT_NON_VOLTAGE_NUM}(?:\s*[/\-–]\s*{_VOLT_NON_VOLTAGE_NUM})?\s*(?:[mkMG])?Hz"
    rf"|{_VOLT_NON_VOLTAGE_NUM}(?:\s*[/\-–]\s*{_VOLT_NON_VOLTAGE_NUM})?\s*(?:(?:[mkMG])?VA(?:R)?|(?:[mkMG])?W|watts?)"
    rf"|{_VOLT_NON_VOLTAGE_NUM}(?:\s*[/\-–]\s*{_VOLT_NON_VOLTAGE_NUM})?\s*(?:(?:[mkµu])?A|amps?)"
    rf"|(?:[0-9]+(?:\s*[-–]\s*|\s+)[0-9]+\s*/\s*[1-9][0-9]*|[0-9]+\s*/\s*[1-9][0-9]*|{_VOLT_NON_VOLTAGE_NUM})\s*hp\.?"
    rf"|[123](?:\s*[-–]\s*|\s*)?(?:phase|ph\.?)"
    rf")(?![A-Za-z0-9])"
    rf"|(?<![A-Za-z0-9.])[123]\s*[~ØøφΦ](?![0-9])"
    rf"|(?<![A-Za-z0-9])(?:single|two|three)(?:\s*[-–]\s*|\s+)phase(?![A-Za-z0-9])"
    rf"|(?:(?:\+/-|[±+-])\s*)?(?<![A-Za-z0-9.]){_VOLT_NON_VOLTAGE_NUM}\s*%",
    re.IGNORECASE,
)
_VOLT_AC_MARKER_RE = re.compile(r"(?<![A-Za-z])V?AC(?![A-Za-z])", re.IGNORECASE)
_VOLT_DC_MARKER_RE = re.compile(r"(?<![A-Za-z])V?DC(?![A-Za-z])", re.IGNORECASE)
_VOLT_SCALED_UNIT_RE = re.compile(
    rf"(?<![A-Za-z0-9.]){_VOLT_UNSIGNED_NUM}\s*[mkMµu](?:volts?|v)(?:\s*(?:AC|DC))?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_VOLT_OPT_UNIT_KIND = (
    r"(?:\s*(?:volts?(?:\s+(?:AC|DC))?|v(?:\s*(?:AC|DC))?|AC|DC)(?![A-Za-z0-9]))?"
)
_VOLT_SLASH_DUAL_RE = re.compile(
    rf"(?<![A-Za-z0-9.]){_VOLT_UNSIGNED_NUM}(?:\s*Y)?{_VOLT_OPT_UNIT_KIND}"
    rf"\s*/\s*(?:V?(?:AC|DC)\s*)?[+-]?{_VOLT_UNSIGNED_NUM}(?:\s*Y)?",
    re.IGNORECASE,
)
_VOLT_CHAINED_DASH_RE = re.compile(
    rf"(?<![A-Za-z0-9.]){_VOLT_UNSIGNED_NUM}\s*[-–]\s*{_VOLT_UNSIGNED_NUM}\s*[-–]\s*{_VOLT_UNSIGNED_NUM}(?![A-Za-z0-9.])"
)
_VOLT_STANDALONE_NUM_RE = re.compile(rf"(?<![A-Za-z0-9.]){_VOLT_UNSIGNED_NUM}(?![A-Za-z0-9.])")
_VOLT_RANGE_PATTERN = (
    rf"(?:(?<![A-Za-z0-9])V?(?P<rpkind>AC|DC)(?:\s+|(?=[0-9]))|(?<![A-Za-z0-9.]))"
    rf"(?P<rv1>{_VOLT_UNSIGNED_NUM})"
    rf"(?:\s*(?:volts?\s+(?P<rk1a>AC|DC)|v\s*(?P<rk1b>AC|DC)|(?P<ru1>volts?|v)|(?P<rk1c>AC|DC))(?![A-Za-z0-9]))?"
    rf"\s*[-–]\s*"
    rf"(?P<rv2>{_VOLT_UNSIGNED_NUM})"
    rf"(?:\s*(?:volts?\s+(?P<rk2a>AC|DC)|v\s*(?P<rk2b>AC|DC)|(?P<ru2>volts?|v)|(?P<rk2c>AC|DC))(?![A-Za-z0-9])"
    rf"|(?![A-Za-z0-9]|\.[0-9]))"
)
_VOLT_CANDIDATE_RE = re.compile(
    rf"(?P<range>{_VOLT_RANGE_PATTERN})"
    rf"|(?<![A-Za-z0-9])V?(?P<pk1>AC|DC)\s+(?:"
    rf"(?P<psign1>\+/-|[±+-])?(?P<pv1>{_VOLT_UNSIGNED_NUM})"
    rf"\s*(?:volts?\s+(?P<psk1a>AC|DC)|v\s*(?P<psk1b>AC|DC)|(?P<pu1>volts?|v)|(?P<psk1c>AC|DC))(?![A-Za-z0-9])"
    rf"|(?P<psign1b>\+/-|[±+-])?(?P<pv1b>{_VOLT_UNSIGNED_NUM})(?![A-Za-z0-9]|\.[0-9])"
    rf")"
    rf"|(?<![A-Za-z0-9])V?(?P<pk2>AC|DC)(?P<pv2>{_VOLT_UNSIGNED_NUM})"
    rf"\s*(?:volts?(?:\s+(?P<psk2a>AC|DC))?|v(?:\s*(?P<psk2b>AC|DC))?)(?![A-Za-z0-9])"
    rf"|(?<![A-Za-z0-9.])(?P<ssign>\+/-|[±+-])?(?P<sv>{_VOLT_UNSIGNED_NUM})"
    rf"\s*(?:volts?\s+(?P<sk1>AC|DC)|v\s*(?P<sk2>AC|DC)|(?P<su>volts?|v)|(?P<sk3>AC|DC))(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_VOLT_BARE_SINGLE_RE = re.compile(rf"^\+?({_VOLT_UNSIGNED_NUM})$")
_VOLT_BARE_RANGE_RE = re.compile(rf"^({_VOLT_UNSIGNED_NUM})\s*[-–]\s*({_VOLT_UNSIGNED_NUM})$")
_EXPLICIT_CONTROL_RAIL_TOKENS: frozenset[str] = frozenset(
    {
        "24V",
        "+24V",
        "24VDC",
        "+24VDC",
        "0V",
        "0VDC",
        "L+",
        "M",
        "DC+",
        "DC-",
        "X1",
        "X2",
        "120",
        "120V",
        "120VAC",
        "24VAC",
    }
)


@dataclass(frozen=True)
class ConductorEnd:
    """Normalized endpoint metadata shared by wire_numbering and from_to."""

    device: str = ""
    pin: str = ""
    sheet_id: str = ""
    component: Component | None = None
    category: str = ""
    library_id: str = ""
    kind: str = ""  # "device", "terminal", "rail", "passthrough", ""
    is_pe: bool = False
    raw: str = ""


@dataclass(frozen=True)
class ConductorClassification:
    """Result of classifying a conductor."""

    kind: str  # "pe", "neutral", "power", "dc_grounded", "dc_control", "ac_control", "control"
    spec_class: str  # "pe", "neutral", "power", or "control"
    default_color: str  # "GN/YE", "WH", "BU", "BK", "RD", "WH/BU", or "TBD"
    default_type: str = "MTW"


def default_power_color(
    project: Project,
    *,
    number: str = "",
    net: str = "",
    pins: tuple[str, ...] = (),
) -> str:
    """Color used when a power conductor has no color of its own."""

    del project, number, net, pins
    return "BK"


def _device_of(catalog: Catalog | None, comp: Component | None) -> Device | None:
    if catalog is None or comp is None or not comp.library_id:
        return None
    try:
        return catalog.get(comp.library_id)
    except KeyError:
        return None


def component_category(comp: Component | None, catalog: Catalog | None = None) -> str:
    """Lowercase device category from catalog, with library-id fallback."""

    if comp is None:
        return ""
    device = _device_of(catalog, comp)
    if device is not None and device.category:
        return str(device.category).strip().lower()
    lib = str(comp.library_id or "").strip().lower()
    if not lib:
        return ""
    if ".connection.ground" in lib or lib == "connection.ground":
        return "connection.ground"
    if ".terminals." in lib:
        return "connection.terminal"
    if ".connection.offpage" in lib or "offpage" in lib:
        return "connection.offpage"
    if any(tok in lib for tok in (".connection.node", ".connection.junction", ".connection.waypoint")):
        return "connection.node"
    if ".breakers.mpcb" in lib:
        return "protection.mpcb"
    if ".breakers." in lib:
        return "protection.breaker"
    if ".protection.disconnect" in lib or ".protection.fused_disconnect" in lib:
        return "protection.disconnect"
    if ".protection.fuse" in lib:
        return "protection.fuse"
    if ".protection.ol_contact" in lib:
        return "protection.overload"
    if ".protection.overload" in lib:
        return "protection.overload"
    if ".contactors.aux_" in lib:
        return "switching.aux"
    if ".contactors." in lib:
        return "switching.contactor"
    if ".relays.safety" in lib:
        return "switching.safety"
    if ".relays." in lib:
        return "switching.relay"
    if ".timers.contact_" in lib:
        return "timing.contact"
    if ".timers." in lib:
        return "timing.timer"
    if ".operators.selector" in lib:
        return "operator.selector"
    if ".operators.pb_" in lib:
        return "operator.pushbutton"
    if ".operators.estop" in lib:
        return "operator.estop"
    if ".operators.pilot_light" in lib or ".operators.beacon" in lib or ".operators.stack_light" in lib:
        return "operator.light"
    if ".operators." in lib:
        return "operator.pushbutton"
    if ".drives." in lib:
        return "drive.vfd"
    if ".loads.heater" in lib:
        return "load.heater"
    if ".loads.motor" in lib:
        return "load.motor"
    if ".loads.transmitter" in lib:
        return "load.transmitter"
    if ".power.psu" in lib:
        return "power.supply"
    if ".power.control_transformer" in lib or "transformer" in lib:
        return "power.transformer"
    if ".power.receptacle" in lib:
        return "power.receptacle"
    if ".plc." in lib:
        return "control.plc"
    if ".hmi." in lib:
        return "control.hmi"
    if ".sensors." in lib:
        return "sensor.proximity"
    return ""


def is_pe_component(comp: Component | None, catalog: Catalog | None = None) -> bool:
    """True for protective earth / grounding symbols and PE terminals.

    Matches ``.terminals.pe*``, ``connection.ground``, and explicit PE roles.
    Does not match bare ``GND`` nets or ordinary feed-through terminals.
    """

    if comp is None:
        return False
    role = str((comp.properties or {}).get("role") or "").strip().lower()
    if role in _PE_ROLES:
        return True
    lib = str(comp.library_id or "").strip().lower()
    if lib and (_PE_TERMINAL_RE.search(lib) or ".connection.ground" in lib or lib == "connection.ground"):
        return True
    cat = component_category(comp, catalog)
    return cat == "connection.ground" or cat.startswith("connection.ground.")


def _end_is_pe(end: ConductorEnd, catalog: Catalog | None) -> bool:
    if end.is_pe:
        return True
    if is_pe_component(end.component, catalog):
        return True
    lib = str(end.library_id or "").strip().lower()
    if lib and (_PE_TERMINAL_RE.search(lib) or ".connection.ground" in lib or lib == "connection.ground"):
        return True
    cat = str(end.category or "").strip().lower()
    if cat == "connection.ground" or cat.startswith("connection.ground."):
        return True
    pin_u = str(end.pin or "").strip().upper()
    if pin_u in PE_TOKENS:
        return True
    dev_u = str(end.device or "").strip().upper()
    if not pin_u and dev_u in PE_TOKENS:
        return True
    raw_s = str(end.raw or "").strip()
    if raw_s and "." not in raw_s and raw_s.upper() in PE_TOKENS:
        return True
    return False


def is_pe_conductor(
    number: str,
    net: str,
    ends: Iterable[ConductorEnd],
    catalog: Catalog | None = None,
) -> bool:
    """True when net, number, pin, bare endpoint, or landed symbol is protective earth."""

    if str(number or "").strip().upper() in PE_TOKENS:
        return True
    if str(net or "").strip().upper() in PE_TOKENS:
        return True
    return any(_end_is_pe(end, catalog) for end in ends)


def _end_is_passthrough_or_terminal(end: ConductorEnd) -> bool:
    if end.kind in {"terminal", "passthrough"}:
        return True
    cat = str(end.category or "").strip().lower()
    return cat in {"connection.terminal", "connection.node", "connection.offpage"}


def is_neutral_conductor(
    number: str,
    net: str,
    ends: Iterable[ConductorEnd],
) -> bool:
    """True when net, number, rail, or non-node/non-terminal pin is AC neutral (N/NEUT/NEUTRAL)."""

    if str(number or "").strip().upper() in _NEUTRAL_TOKENS:
        return True
    if str(net or "").strip().upper() in _NEUTRAL_TOKENS:
        return True
    for end in ends:
        pin_u = str(end.pin or "").strip().upper()
        dev_u = str(end.device or "").strip().upper()
        if end.kind == "rail" or not pin_u:
            if dev_u in _NEUTRAL_TOKENS:
                return True
            continue
        if _end_is_passthrough_or_terminal(end):
            continue
        if pin_u in _NEUTRAL_TOKENS:
            return True
    return False


def _end_is_named_power_pin(end: ConductorEnd) -> bool:
    if end.kind == "rail" or _end_is_passthrough_or_terminal(end):
        return False
    pin_u = str(end.pin or "").strip().upper()
    if not pin_u:
        return False
    if pin_u in _NAMED_POWER_PINS or _REVERSING_POWER_PIN_RE.match(pin_u):
        return True
    cat = str(end.category or "").strip().lower()
    if pin_u == "L" and (cat.startswith("power.supply") or cat.startswith("drive.")):
        return True
    if pin_u == "H" and cat.startswith("power.receptacle"):
        return True
    if pin_u in {"AC1", "AC2"} and cat.startswith("drive."):
        return True
    if pin_u in {"H1", "H2", "H3", "H4"} and cat.startswith("power.transformer"):
        return True
    return False


def _end_is_strict_numeric_power_pin(end: ConductorEnd) -> bool:
    if end.kind == "rail" or _end_is_passthrough_or_terminal(end):
        return False
    pin_u = str(end.pin or "").strip().upper()
    if pin_u not in _NUMERIC_POWER_PINS:
        return False
    cat = str(end.category or "").strip().lower()
    if cat in _NUMERIC_POWER_CATEGORIES:
        return True
    if cat == "power.transformer" and pin_u in {"1", "2"}:
        return True
    return False


def _end_is_power_fuse_pin(end: ConductorEnd) -> bool:
    if end.kind == "rail" or _end_is_passthrough_or_terminal(end):
        return False
    pin_u = str(end.pin or "").strip().upper()
    if pin_u not in _NUMERIC_POWER_PINS:
        return False
    cat = str(end.category or "").strip().lower()
    if cat != "protection.fuse":
        return False
    lib = str(end.library_id or "").strip().lower()
    if "fuse_control" in lib:
        return False
    if end.component is not None:
        role = str((end.component.properties or {}).get("role") or "").strip().lower()
        if role in _CONTROL_FUSE_ROLES:
            return False
    return True


def _end_is_explicit_control(end: ConductorEnd) -> bool:
    pin_u = str(end.pin or "").strip().upper()
    dev_u = str(end.device or "").strip().upper()
    if end.kind == "rail" or not pin_u:
        return dev_u in _EXPLICIT_CONTROL_RAIL_TOKENS
    cat = str(end.category or "").strip().lower()
    if cat.startswith(
        (
            "operator.",
            "control.",
            "switching.aux",
            "switching.relay",
            "switching.safety",
            "switching.alternating",
            "timing.",
            "sensor.",
            "load.transmitter",
        )
    ):
        return True
    if cat == "power.transformer" and pin_u in {"X1", "X2"}:
        return True
    if cat == "power.supply" and pin_u in {"PLUS", "MINUS", "+", "-"}:
        return True
    if cat == "switching.contactor" and pin_u in {
        "A1",
        "A2",
        "F_A1",
        "F_A2",
        "R_A1",
        "R_A2",
        "13",
        "14",
        "21",
        "22",
        "3",
        "4",
    }:
        return True
    if cat == "protection.overload" and pin_u in {"95", "96", "97", "98"}:
        return True
    return False


def _token_is_120vac(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    return bool(_AC_120_TOKEN_RE.match(raw))


def _token_is_explicit_control(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    up = raw.upper()
    return (
        up in _EXPLICIT_CONTROL_RAIL_TOKENS
        or up in _DC_HOT_TOKENS
        or up in _DC_RETURN_TOKENS
        or _token_is_120vac(raw)
        or bool(_AC_OTHER_TOKEN_RE.match(raw))
    )


def _is_power_conductor(
    number: str,
    net: str,
    ends: list[ConductorEnd],
    *,
    sheet_domain: str = "unknown",
) -> bool:
    if any(_end_is_named_power_pin(end) or _end_is_strict_numeric_power_pin(end) for end in ends):
        return True
    if any(_end_is_power_fuse_pin(end) for end in ends):
        if not any(_end_is_explicit_control(end) for end in ends) and not (
            _token_is_explicit_control(net) or _token_is_explicit_control(number)
        ):
            return True
    for raw in (net, number):
        tok = str(raw or "").strip().upper()
        if tok not in _POWER_NETS:
            continue
        if tok in {"L1", "L2"} and sheet_domain == "ac_120":
            continue
        return True
    return False


def _parse_voltage_spec(value: Any) -> tuple[float, str] | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return (v, "") if v > 0 else None
    text = str(value).strip()
    if not text:
        return None

    # Replace non-voltage quantities with equal-length spaces so offsets match `text`.
    cleaned = _VOLT_NON_VOLTAGE_RE.sub(lambda m: " " * len(m.group(0)), text)
    if not cleaned.strip():
        return None

    has_ac = bool(_VOLT_AC_MARKER_RE.search(cleaned))
    has_dc = bool(_VOLT_DC_MARKER_RE.search(cleaned))
    if has_ac and has_dc:
        return None

    if _VOLT_SCALED_UNIT_RE.search(cleaned):
        return None
    if _VOLT_SLASH_DUAL_RE.search(cleaned) or _VOLT_CHAINED_DASH_RE.search(cleaned):
        return None

    def _same_domain_range(lo: float, hi: float, kind: str) -> bool:
        if lo <= 0 or hi <= 0 or lo > hi:
            return False
        if kind == "dc":
            return True
        return (100.0 <= lo and hi <= 130.0) or hi < 100.0 or lo > 130.0

    explicit_matches: list[tuple[re.Match[str], float, float | None, str, bool, str]] = []
    for match in _VOLT_CANDIDATE_RE.finditer(cleaned):
        if match.group("range") is not None:
            pkind = match.group("rpkind") or ""
            k1 = match.group("rk1a") or match.group("rk1b") or match.group("rk1c") or ""
            k2 = match.group("rk2a") or match.group("rk2b") or match.group("rk2c") or ""
            u1 = match.group("ru1") or ""
            u2 = match.group("ru2") or ""
            has_v_unit = bool(
                u1
                or u2
                or match.group("rk1a")
                or match.group("rk1b")
                or match.group("rk2a")
                or match.group("rk2b")
            )
            if not (pkind or k1 or k2 or u1 or u2):
                continue
            kind = (pkind or k1 or k2).lower()
            explicit_matches.append(
                (match, float(match.group("rv1")), float(match.group("rv2")), kind, has_v_unit, "")
            )
        elif match.group("pk1") is not None:
            kind = match.group("pk1").lower()
            raw_val = match.group("pv1") or match.group("pv1b")
            sign = match.group("psign1") or match.group("psign1b") or ""
            has_v_unit = bool(match.group("pu1") or match.group("psk1a") or match.group("psk1b"))
            explicit_matches.append((match, float(raw_val), None, kind, has_v_unit, sign))
        elif match.group("pk2") is not None:
            kind = match.group("pk2").lower()
            explicit_matches.append((match, float(match.group("pv2")), None, kind, True, ""))
        else:
            kind = (match.group("sk1") or match.group("sk2") or match.group("sk3") or "").lower()
            has_v_unit = bool(match.group("su") or match.group("sk1") or match.group("sk2"))
            sign = match.group("ssign") or ""
            explicit_matches.append((match, float(match.group("sv")), None, kind, has_v_unit, sign))

    if explicit_matches:
        if len(explicit_matches) != 1:
            return None
        match, v1, v2, kind, has_v_unit, sign = explicit_matches[0]
        remainder = cleaned[: match.start()] + " " * (match.end() - match.start()) + cleaned[match.end() :]
        if _VOLT_STANDALONE_NUM_RE.search(remainder):
            return None
        if not kind and has_v_unit:
            if has_ac:
                kind = "ac"
            elif has_dc:
                kind = "dc"
        if sign == "-" and kind == "ac":
            prev_idx = match.start() - 1
            if prev_idx < 0 or text[prev_idx].isspace() or text[prev_idx] in ",;(/":
                return None
        if v2 is not None:
            if not _same_domain_range(v1, v2, kind):
                return None
            return (v1, kind)
        if v1 <= 0:
            return None
        return (v1, kind)

    bare = cleaned.strip(" \t\r\n,;()/").rstrip(" \t\r\n-–")
    if not bare:
        return None
    bare_range = _VOLT_BARE_RANGE_RE.match(bare)
    if bare_range:
        lo, hi = float(bare_range.group(1)), float(bare_range.group(2))
        if not _same_domain_range(lo, hi, ""):
            return None
        return (lo, "")
    bare_single = _VOLT_BARE_SINGLE_RE.match(bare)
    if bare_single:
        volts = float(bare_single.group(1))
        return (volts, "") if volts > 0 else None
    return None


_SECONDARY_KEYS: tuple[str, ...] = ("secondary", "Vout", "output_voltage", "control_voltage", "voltage")
_DEVICE_VOLTAGE_KEYS: tuple[str, ...] = ("coil", "control_voltage", "circuit_voltage", "voltage")


def _is_explicit_spec(value: Any) -> bool:
    """True when a property holds a non-blank, explicitly stored specification."""

    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _transformer_secondary_domain(
    comp: Component,
    device: Device | None,
    sheet: Sheet,
    project: Project,
) -> str:
    for raw in (
        getattr(sheet, "control_voltage", None),
        getattr(project, "control_voltage", None),
    ):
        if raw is not None:
            v = float(raw)
            if 100.0 <= v <= 130.0:
                return "ac_120"
            if v > 0:
                return "ac_other"
    instance_props = comp.properties or {}
    for key in _SECONDARY_KEYS:
        raw = instance_props.get(key)
        if not _is_explicit_spec(raw):
            continue
        parsed = _parse_voltage_spec(raw)
        if parsed is None:
            # An explicit but ambiguous/unreadable instance secondary must not
            # fall through to the library default or inherit the sheet voltage.
            return "ambiguous"
        return _domain_from_voltage(parsed)
    library_props = (device.properties if device is not None else {}) or {}
    for key in _SECONDARY_KEYS:
        parsed = _parse_voltage_spec(library_props.get(key))
        if parsed is not None:
            return _domain_from_voltage(parsed)
    return "ac_other"


def _domain_from_voltage(parsed: tuple[float, str]) -> str:
    v, kind = parsed
    if kind == "dc":
        return "dc"
    if 100.0 <= v <= 130.0:
        return "ac_120"
    return "ac_other"


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    token = str(value).strip().lower()
    if token in {"1", "true", "yes", "y", "grounded", "pelv"}:
        return True
    if token in {"0", "false", "no", "n", "ungrounded", "floating", "isolated", "selv"}:
        return False
    return None


def _grounding_from_mapping(mapping: Any, domain: str) -> bool | None:
    if not isinstance(mapping, dict):
        return None
    if domain == "dc":
        bool_keys = ("dc_grounded", "grounded_0v", "zero_v_grounded", "control_grounded", "grounded")
        str_keys = ("dc_grounding", "control_grounding", "grounding")
        ungrounded_keys = ("dc_ungrounded", "ungrounded")
    else:
        bool_keys = ("ac_grounded", "x2_grounded", "control_grounded", "grounded")
        str_keys = ("ac_grounding", "control_grounding", "grounding")
        ungrounded_keys = ("ac_ungrounded", "ungrounded")
    for key in bool_keys:
        if key in mapping:
            parsed = _parse_bool(mapping.get(key))
            if parsed is not None:
                return parsed
    for key in str_keys:
        if key in mapping:
            parsed = _parse_bool(mapping.get(key))
            if parsed is not None:
                return parsed
    for key in ungrounded_keys:
        if key in mapping:
            parsed = _parse_bool(mapping.get(key))
            if parsed is True:
                return False
            if parsed is False:
                return True
    return None


def _named_spec(project: Project, name: str):
    if not name:
        return None
    specs = getattr(project, "net_wire_specs", None) or {}
    if name in specs:
        return specs[name]
    upper = name.upper()
    for key, spec in specs.items():
        if str(key).upper() == upper:
            return spec
    return None


def make_wire_ends(
    sheet: Sheet,
    project: Project,
    wire: Wire,
    catalog: Catalog | None,
    comps_by_id: dict[str, Component],
) -> list[ConductorEnd]:
    """Build normalized ConductorEnd entries for a schematic wire's endpoints."""

    from panelcad.core.wire_numbering import split_end

    ends: list[ConductorEnd] = []
    for raw in (wire.frm, wire.to):
        text = str(raw or "").strip()
        if endpoint_is_rail(sheet, text, project):
            name = split_end(text)[0] or text
            ends.append(
                ConductorEnd(
                    device=name,
                    pin="",
                    sheet_id=sheet.id,
                    kind="rail",
                    raw=text,
                )
            )
            continue
        dev, pin = split_end(text)
        comp = comps_by_id.get(dev.upper()) if dev else None
        cat = component_category(comp, catalog)
        lib = str(comp.library_id or "") if comp is not None else ""
        kind = "device"
        if cat == "connection.terminal":
            kind = "terminal"
        elif cat in {"connection.node", "connection.offpage"}:
            kind = "passthrough"
        elif not pin:
            kind = "rail"
        ends.append(
            ConductorEnd(
                device=dev,
                pin=pin,
                sheet_id=sheet.id,
                component=comp,
                category=cat,
                library_id=lib,
                kind=kind,
                is_pe=is_pe_component(comp, catalog),
                raw=text,
            )
        )
    return ends


def _direct_wire_domain(
    sheet: Sheet,
    project: Project,
    wire: Wire,
    ends: list[ConductorEnd],
    catalog: Catalog | None,
) -> str:
    """Voltage/current domain evidenced directly by a single wire and its ends."""

    for raw in (wire.net, wire.number):
        tok = str(raw or "").strip()
        if not tok:
            continue
        up = tok.upper()
        if _AC_OTHER_TOKEN_RE.match(tok):
            return "ac_other"
        if _token_is_120vac(tok):
            return "ac_120"
        if up in _DC_EXPLICIT_HOT_TOKENS or up in _DC_RETURN_TOKENS or up in _DC_EXPLICIT_GROUNDED_TOKENS:
            return "dc"
    for end in ends:
        pin_u = str(end.pin or "").strip().upper()
        dev_u = str(end.device or "").strip().upper()
        if end.kind == "rail" or not pin_u:
            if _AC_OTHER_TOKEN_RE.match(dev_u):
                return "ac_other"
            if _token_is_120vac(dev_u):
                return "ac_120"
            if dev_u in _DC_EXPLICIT_HOT_TOKENS or dev_u in _DC_RETURN_TOKENS:
                return "dc"
            continue
        if end.category.startswith("power.supply") and pin_u in {"PLUS", "MINUS", "+", "-"}:
            return "dc"
        if end.category.startswith("power.transformer") and pin_u in {"X1", "X2"} and end.component is not None:
            return _transformer_secondary_domain(
                end.component,
                _device_of(catalog, end.component),
                sheet,
                project,
            )
    # Check explicit user instance voltage property on a landed device (never library defaults).
    ambiguous = False
    for end in ends:
        if end.component is None:
            continue
        props = end.component.properties or {}
        end_parsed = False
        end_explicit_unparsed = False
        for key in _DEVICE_VOLTAGE_KEYS:
            raw = props.get(key)
            parsed = _parse_voltage_spec(raw)
            if parsed is None:
                if _is_explicit_spec(raw):
                    end_explicit_unparsed = True
                continue
            end_parsed = True
            v, kind = parsed
            if kind == "dc":
                return "dc"
            if kind == "ac" and 100.0 <= v <= 130.0:
                return "ac_120"
        if end_explicit_unparsed and not end_parsed:
            ambiguous = True
    if ambiguous:
        return "ambiguous"
    return "unknown"


def _wire_is_dc_return(
    sheet: Sheet,
    wire: Wire,
    ends: list[ConductorEnd],
    *,
    sheet_domain: str,
) -> bool:
    ret_rail = str(getattr(sheet, "rail_return", "") or "").strip().upper()
    for raw in (wire.net, wire.number):
        tok = str(raw or "").strip().upper()
        if tok in _DC_RETURN_TOKENS or tok in _DC_EXPLICIT_GROUNDED_TOKENS or tok == "GND":
            return True
        if sheet_domain == "dc" and ret_rail and tok == ret_rail:
            return True
    for end in ends:
        pin_u = str(end.pin or "").strip().upper()
        dev_u = str(end.device or "").strip().upper()
        if end.kind == "rail" or not pin_u:
            if dev_u in _DC_RETURN_TOKENS or dev_u == "GND":
                return True
            if sheet_domain == "dc" and ret_rail and dev_u == ret_rail:
                return True
            continue
        if end.category.startswith("power.supply") and pin_u in {"MINUS", "-"}:
            return True
        if end.category.startswith("control.plc") and pin_u in {"0V", "-VS"}:
            return True
    return False


def _wire_is_ac_return(
    sheet: Sheet,
    wire: Wire,
    ends: list[ConductorEnd],
    *,
    sheet_domain: str,
) -> bool:
    ret_rail = str(getattr(sheet, "rail_return", "") or "").strip().upper()
    for raw in (wire.net, wire.number):
        tok = str(raw or "").strip().upper()
        if tok == "X2":
            return True
        if sheet_domain == "ac_120" and ret_rail and tok == ret_rail and tok not in _NEUTRAL_TOKENS:
            return True
    for end in ends:
        pin_u = str(end.pin or "").strip().upper()
        dev_u = str(end.device or "").strip().upper()
        if end.kind == "rail" or not pin_u:
            if dev_u == "X2":
                return True
            if sheet_domain == "ac_120" and ret_rail and dev_u == ret_rail and dev_u not in _NEUTRAL_TOKENS:
                return True
            continue
        if end.category.startswith("power.transformer") and pin_u == "X2":
            return True
    return False


class ProjectConductorContext:
    """Project-wide electrical context shared across wire_list_rows and from_to_rows."""

    def __init__(self, project: Project, catalog: Catalog | None = None) -> None:
        from panelcad.core.wire_numbering import is_comms_wire, wire_networks

        self.project = project
        self.catalog = catalog if catalog is not None else default_catalog()
        self.sheet_by_id: dict[str, Sheet] = {sh.id: sh for sh in project.sheets}
        self.comps_by_sheet: dict[str, dict[str, Component]] = {}
        self.sheet_domain: dict[str, str] = {}
        self.wire_network_id: dict[int, int] = {}
        self.network_domain: dict[int, str] = {}
        self.network_ambiguous: dict[int, bool] = {}
        self.network_grounded: dict[int, bool] = {}
        self.network_neutral: dict[int, bool] = {}
        self.network_dc_return: dict[int, bool] = {}
        self.network_ac_return: dict[int, bool] = {}
        self.sheet_supply_comps: dict[str, list[Component]] = {}

        # Step 1: index components and compute per-sheet domain.
        wire_ends_cache: dict[int, list[ConductorEnd]] = {}
        wire_is_comms: dict[int, bool] = {}
        for sheet in project.sheets:
            if sheet.kind in {"panel_layout", "door_layout"}:
                continue
            cmap = {comp.id.upper(): comp for comp in sheet.components}
            self.comps_by_sheet[sheet.id] = cmap
            supplies: list[Component] = []
            for comp in sheet.components:
                cat = component_category(comp, self.catalog)
                if cat.startswith(("power.supply", "power.transformer")):
                    supplies.append(comp)
            self.sheet_supply_comps[sheet.id] = supplies

            for wire in sheet.wires:
                wire_ends_cache[id(wire)] = make_wire_ends(sheet, project, wire, self.catalog, cmap)
                wire_is_comms[id(wire)] = is_comms_wire(sheet, wire, self.catalog)

            self.sheet_domain[sheet.id] = self._infer_sheet_domain(sheet, wire_ends_cache, wire_is_comms)

        # Step 2: propagate domain, neutral/return-leg identity, and schematic ground bonds per wire network.
        networks = wire_networks(project, self.catalog)
        for net_idx, group in enumerate(networks):
            doms: set[str] = set()
            sheet_doms: set[str] = set()
            ambiguous = False
            grounded = False
            neutral = False
            dc_ret = False
            ac_ret = False
            for sheet, wire in group:
                self.wire_network_id[id(wire)] = net_idx
                ends = wire_ends_cache.get(id(wire))
                if ends is None:
                    cmap = self.comps_by_sheet.get(sheet.id, {})
                    ends = make_wire_ends(sheet, project, wire, self.catalog, cmap)
                    wire_ends_cache[id(wire)] = ends
                if is_pe_conductor(wire.number, wire.net or "", ends, self.catalog):
                    grounded = True
                if str(wire.net or "").strip().upper() in _DC_EXPLICIT_GROUNDED_TOKENS or (
                    str(wire.number or "").strip().upper() in _DC_EXPLICIT_GROUNDED_TOKENS
                ):
                    grounded = True
                if wire_is_comms.get(id(wire), False):
                    continue
                if is_neutral_conductor(wire.number, wire.net or "", ends):
                    neutral = True
                sdom = self.sheet_domain.get(sheet.id, "unknown")
                if _wire_is_dc_return(sheet, wire, ends, sheet_domain=sdom):
                    dc_ret = True
                if _wire_is_ac_return(sheet, wire, ends, sheet_domain=sdom):
                    ac_ret = True
                ddom = _direct_wire_domain(sheet, project, wire, ends, self.catalog)
                if ddom == "ambiguous":
                    ambiguous = True
                elif ddom != "unknown":
                    doms.add(ddom)
                elif sdom != "unknown":
                    sheet_doms.add(sdom)
                # Also treat net="24V" as DC when not contradicted by AC.
                if str(wire.net or "").strip().upper() == "24V" or str(wire.number or "").strip().upper() == "24V":
                    if "ac_120" not in doms and "ac_other" not in doms and sdom != "ac_other":
                        doms.add("dc")

            chosen = "unknown"
            if len(doms) == 1:
                chosen = next(iter(doms))
            elif not doms and ambiguous:
                # A device on this network carries an explicit ambiguous voltage;
                # do not inherit the sheet voltage for it.
                chosen = "unknown"
            elif not doms and len(sheet_doms) == 1:
                chosen = next(iter(sheet_doms))
            elif "dc" in doms and "ac_120" not in doms and "ac_other" not in doms:
                chosen = "dc"
            elif "ac_120" in doms and "dc" not in doms:
                chosen = "ac_120"
            self.network_domain[net_idx] = chosen
            self.network_ambiguous[net_idx] = ambiguous and not doms
            self.network_grounded[net_idx] = grounded
            self.network_neutral[net_idx] = neutral
            self.network_dc_return[net_idx] = dc_ret
            self.network_ac_return[net_idx] = ac_ret

    def _infer_sheet_domain(
        self,
        sheet: Sheet,
        wire_ends_cache: dict[int, list[ConductorEnd]],
        wire_is_comms: dict[int, bool],
    ) -> str:
        if sheet.kind == "network":
            return "unknown"

        own_hot = str(getattr(sheet, "rail_hot", "") or "").strip()
        own_ret = str(getattr(sheet, "rail_return", "") or "").strip()
        hot_u = own_hot.upper()
        ret_u = own_ret.upper()

        # Inherit title-block rails on ladder/iec sheets only when non-generic (not bare L1/L2).
        if not hot_u and not ret_u and sheet.drawing_style in {"ladder", "iec"}:
            tb_hot = str(getattr(self.project.title_block, "rail_hot", "") or "").strip()
            tb_ret = str(getattr(self.project.title_block, "rail_return", "") or "").strip()
            if tb_hot.upper() not in {"", "L1"} or tb_ret.upper() not in {"", "L2"}:
                hot_u = tb_hot.upper()
                ret_u = tb_ret.upper()

        if hot_u and _AC_OTHER_TOKEN_RE.match(hot_u):
            return "ac_other"
        if hot_u and _token_is_120vac(hot_u):
            return "ac_120"
        if (hot_u in _DC_HOT_TOKENS or ret_u in _DC_RETURN_TOKENS) and not _AC_OTHER_TOKEN_RE.match(hot_u):
            return "dc"

        sheet_cv = getattr(sheet, "control_voltage", None)
        if sheet_cv is not None:
            cv = float(sheet_cv)
            if 100.0 <= cv <= 130.0:
                return "ac_120"

        # Inspect active wiring on the sheet.
        has_power_wires = False
        has_wired_psu = False
        has_wired_120v_cpt = False
        has_wired_other_cpt = False
        has_dc_hot_wire = False
        has_dc_ret_wire = False
        has_120v_wire = False

        for wire in sheet.wires:
            if wire_is_comms.get(id(wire), False):
                continue
            ends = wire_ends_cache[id(wire)]
            if is_pe_conductor(wire.number, wire.net or "", ends, self.catalog):
                continue
            if is_neutral_conductor(wire.number, wire.net or "", ends):
                continue
            if _is_power_conductor(wire.number, wire.net or "", ends, sheet_domain="unknown"):
                has_power_wires = True
                continue
            for raw in (wire.net, wire.number):
                tok = str(raw or "").strip()
                up = tok.upper()
                if up in _DC_HOT_TOKENS:
                    has_dc_hot_wire = True
                if up in _DC_RETURN_TOKENS:
                    has_dc_ret_wire = True
                if _token_is_120vac(tok):
                    has_120v_wire = True
            for end in ends:
                pin_u = str(end.pin or "").strip().upper()
                if end.category.startswith("power.supply") and pin_u in {"PLUS", "MINUS", "+", "-"}:
                    has_wired_psu = True
                elif end.category.startswith("power.transformer") and pin_u in {"X1", "X2"} and end.component is not None:
                    tdom = _transformer_secondary_domain(
                        end.component,
                        _device_of(self.catalog, end.component),
                        sheet,
                        self.project,
                    )
                    if tdom == "ac_120":
                        has_wired_120v_cpt = True
                    else:
                        has_wired_other_cpt = True

        if sheet_cv is not None and float(sheet_cv) <= 60.0:
            if (has_wired_psu or (has_dc_hot_wire and has_dc_ret_wire)) and not has_wired_other_cpt:
                return "dc"

        if not has_power_wires:
            if (has_wired_120v_cpt or has_120v_wire) and not has_wired_psu and not has_dc_hot_wire:
                return "ac_120"
            if (has_wired_psu or (has_dc_hot_wire and has_dc_ret_wire)) and not has_wired_120v_cpt and not has_wired_other_cpt:
                return "dc"
            proj_cv = getattr(self.project, "control_voltage", None)
            if proj_cv is not None and 100.0 <= float(proj_cv) <= 130.0 and not has_wired_psu and not has_dc_hot_wire:
                return "ac_120"

        return "unknown"

    def explicit_grounding(self, sheet: Sheet | None, domain: str) -> bool | None:
        """Check explicit grounding metadata on sheet, supply devices, or project."""

        if sheet is not None:
            found = _grounding_from_mapping(sheet.properties, domain)
            if found is not None:
                return found
            found = _grounding_from_mapping((sheet.properties or {}).get("control"), domain)
            if found is not None:
                return found
            for comp in self.sheet_supply_comps.get(sheet.id, ()):
                cat = component_category(comp, self.catalog)
                if domain == "dc" and not cat.startswith("power.supply"):
                    continue
                if domain == "ac_120" and not cat.startswith("power.transformer"):
                    continue
                found = _grounding_from_mapping(comp.properties, domain)
                if found is not None:
                    return found

        pprops = self.project.properties or {}
        found = _grounding_from_mapping(pprops, domain)
        if found is not None:
            return found
        found = _grounding_from_mapping(pprops.get("control"), domain)
        if found is not None:
            return found
        return None

    def is_iec(self, sheet: Sheet | None) -> bool:
        if sheet is not None:
            return sheet_drawing_standard(self.project, sheet) == "IEC"
        return normalize_standard(self.project.title_block.standard, default="NEMA/ANSI") == "IEC"


def classify_conductor(
    ctx: ProjectConductorContext,
    sheet: Sheet | None,
    *,
    number: str,
    net: str,
    ends: list[ConductorEnd],
    wires: list[Wire] | None = None,
) -> ConductorClassification:
    """Single shared conductor classifier for wire_numbering and from_to."""

    from panelcad.core.wire_numbering import end_is_comms, is_comms_wire

    # 1. Protective earth ALWAYS runs first.
    if is_pe_conductor(number, net, ends, ctx.catalog):
        return ConductorClassification(kind="pe", spec_class="pe", default_color="GN/YE")

    # 2. Grounded AC neutral (N, NEUT, NEUTRAL), propagated across each wire network.
    wire_list = list(wires or ())
    net_ids = [ctx.wire_network_id[id(w)] for w in wire_list if id(w) in ctx.wire_network_id]
    if is_neutral_conductor(number, net, ends) or any(ctx.network_neutral.get(nid, False) for nid in net_ids):
        neutral_color = "BU" if ctx.is_iec(sheet) else "WH"
        return ConductorClassification(kind="neutral", spec_class="neutral", default_color=neutral_color)

    # 3. Comms conductors (Ethernet, RS-485, network sheets) are neither power nor DC control.
    if sheet is not None:
        if sheet.kind == "network":
            return ConductorClassification(kind="control", spec_class="control", default_color="TBD")
        if wire_list and all(is_comms_wire(sheet, w, ctx.catalog) for w in wire_list):
            return ConductorClassification(kind="control", spec_class="control", default_color="TBD")
        if any(end.raw and end_is_comms(sheet, end.raw, ctx.catalog) for end in ends):
            return ConductorClassification(kind="control", spec_class="control", default_color="TBD")

    sdom = ctx.sheet_domain.get(sheet.id, "unknown") if sheet is not None else "unknown"

    # 4. Power conductors (named power pins, reversing/drive pins, numeric 1-6 by category).
    if _is_power_conductor(number, net, ends, sheet_domain=sdom):
        pins = tuple(end.pin for end in ends if end.pin)
        pcolor = default_power_color(ctx.project, number=number, net=net, pins=pins)
        return ConductorClassification(kind="power", spec_class="power", default_color=pcolor)

    # 5. Control circuit domain and grounding status.
    net_dom = "unknown"
    net_ambiguous = False
    net_grounded = False
    net_dc_ret = False
    net_ac_ret = False
    for nid in net_ids:
        nd = ctx.network_domain.get(nid, "unknown")
        if nd != "unknown" and net_dom == "unknown":
            net_dom = nd
        if ctx.network_ambiguous.get(nid, False):
            net_ambiguous = True
        if ctx.network_grounded.get(nid, False):
            net_grounded = True
        if ctx.network_dc_return.get(nid, False):
            net_dc_ret = True
        if ctx.network_ac_return.get(nid, False):
            net_ac_ret = True

    # Direct wire evidence overrides network/sheet fallback.
    direct_dom = "unknown"
    if sheet is not None and wire_list:
        for w in wire_list:
            dd = _direct_wire_domain(sheet, ctx.project, w, ends, ctx.catalog)
            if dd != "unknown":
                direct_dom = dd
                break
    else:
        for raw in (net, number):
            tok = str(raw or "").strip()
            up = tok.upper()
            if _AC_OTHER_TOKEN_RE.match(tok):
                direct_dom = "ac_other"
                break
            if _token_is_120vac(tok):
                direct_dom = "ac_120"
                break
            if up in _DC_EXPLICIT_HOT_TOKENS or up in _DC_RETURN_TOKENS or up in _DC_EXPLICIT_GROUNDED_TOKENS:
                direct_dom = "dc"
                break

    if direct_dom == "ambiguous":
        domain = net_dom
    else:
        domain = direct_dom if direct_dom != "unknown" else net_dom
        if domain == "unknown" and not net_ambiguous:
            domain = sdom
    if domain == "unknown" and (str(net or "").strip().upper() == "24V" or str(number or "").strip().upper() == "24V"):
        domain = "dc"

    is_dc_ret = net_dc_ret
    is_ac_ret = net_ac_ret
    if sheet is not None and wire_list:
        for w in wire_list:
            if _wire_is_dc_return(sheet, w, ends, sheet_domain=sdom):
                is_dc_ret = True
            if _wire_is_ac_return(sheet, w, ends, sheet_domain=sdom):
                is_ac_ret = True
    else:
        for raw in (net, number):
            up = str(raw or "").strip().upper()
            if up in _DC_RETURN_TOKENS or up in _DC_EXPLICIT_GROUNDED_TOKENS or up == "GND":
                is_dc_ret = True
            if up == "X2":
                is_ac_ret = True

    if str(net or "").strip().upper() in _DC_EXPLICIT_GROUNDED_TOKENS or (
        str(number or "").strip().upper() in _DC_EXPLICIT_GROUNDED_TOKENS
    ):
        net_grounded = True

    if domain == "dc":
        if is_dc_ret:
            grounded = True if net_grounded else ctx.explicit_grounding(sheet, "dc")
            if grounded is True:
                return ConductorClassification(kind="dc_grounded", spec_class="control", default_color="WH/BU")
            if grounded is False:
                return ConductorClassification(kind="dc_control", spec_class="control", default_color="BU")
            return ConductorClassification(kind="control", spec_class="control", default_color="TBD")
        return ConductorClassification(kind="dc_control", spec_class="control", default_color="BU")

    if domain == "ac_120":
        if is_ac_ret:
            grounded = True if net_grounded else ctx.explicit_grounding(sheet, "ac_120")
            if grounded is True:
                neutral_color = "BU" if ctx.is_iec(sheet) else "WH"
                return ConductorClassification(kind="neutral", spec_class="neutral", default_color=neutral_color)
            if grounded is False:
                return ConductorClassification(kind="ac_control", spec_class="control", default_color="RD")
            return ConductorClassification(kind="control", spec_class="control", default_color="TBD")
        return ConductorClassification(kind="ac_control", spec_class="control", default_color="RD")

    return ConductorClassification(kind="control", spec_class="control", default_color="TBD")


def resolve_conductor_spec(
    ctx: ProjectConductorContext,
    sheet: Sheet | None,
    *,
    explicit_color: str,
    explicit_gauge: str,
    explicit_type: str,
    net: str,
    number: str,
    ends: list[ConductorEnd],
    wires: list[Wire] | None = None,
    blank_gauge: str = "",
) -> tuple[str, str, str, ConductorClassification]:
    """Resolve ``(size, color, wire_type, classification)`` consistently.

    Precedence:
    - Color: explicit wire color -> PE/neutral guard (runs before ``control``
      and ``*`` net specs) -> exact net/number spec -> class spec -> ``*`` spec
      (non-PE, non-neutral) -> classifier default.
    - Gauge: explicit wire gauge -> exact net/number spec -> class spec -> ``*``
      spec -> ``blank_gauge`` (no sibling wire inheritance).
    - Type: explicit wire type -> exact net/number spec -> class spec -> ``*``
      spec -> classifier default (``MTW``).
    """

    cls = classify_conductor(ctx, sheet, number=number, net=net, ends=ends, wires=wires)
    net_raw = str(net or "").strip()
    num_raw = str(number or "").strip()
    exact = _named_spec(ctx.project, net_raw) if net_raw else None
    if exact is None and num_raw and num_raw.upper() != net_raw.upper():
        exact = _named_spec(ctx.project, num_raw)
    class_spec = _named_spec(ctx.project, cls.spec_class)
    starred = _named_spec(ctx.project, "*")

    # Color
    color = str(explicit_color or "").strip()
    if not color:
        if cls.kind == "pe":
            # PE runs before color inheritance and never falls back to control or * specs.
            pe_exact = exact if (net_raw.upper() in PE_TOKENS or num_raw.upper() in PE_TOKENS) else None
            for spec in (pe_exact, class_spec):
                if spec is not None and str(getattr(spec, "color", "") or "").strip():
                    color = str(spec.color).strip()
                    break
            if not color:
                color = cls.default_color
        elif cls.kind == "neutral":
            # Neutral never falls back to control or * specs.
            for spec in (exact, class_spec):
                if spec is not None and str(getattr(spec, "color", "") or "").strip():
                    color = str(spec.color).strip()
                    break
            if not color:
                color = cls.default_color
        else:
            for spec in (exact, class_spec, starred):
                if spec is not None and str(getattr(spec, "color", "") or "").strip():
                    color = str(spec.color).strip()
                    break
            if not color:
                color = cls.default_color

    # Gauge: ONLY the wire's own gauge or an explicit net_wire_specs entry (no sibling inheritance).
    gauge = str(explicit_gauge or "").strip()
    if not gauge:
        for spec in (exact, class_spec, starred):
            if spec is not None and str(getattr(spec, "size", "") or "").strip():
                gauge = str(spec.size).strip()
                break
        if not gauge:
            gauge = blank_gauge
    else:
        gauge = str(explicit_gauge)

    # Wire type
    wire_type = str(explicit_type or "").strip()
    if not wire_type:
        for spec in (exact, class_spec, starred):
            if spec is not None and str(getattr(spec, "wire_type", "") or "").strip():
                wire_type = str(spec.wire_type).strip()
                break
        if not wire_type:
            wire_type = cls.default_type

    return gauge, color, wire_type, cls
