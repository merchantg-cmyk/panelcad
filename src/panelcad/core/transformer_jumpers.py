"""Primary jumpers on a dual-winding control transformer.

A control transformer with two primary windings (H1-H2 and H3-H4) is set for its
supply by jumpers. The higher rated voltage puts the windings in series (H2-H3).
The lower one puts them in parallel (H1-H3 and H2-H4). The jumper set is only
drawn when both the rated primary pair and the applied voltage are known; anything
else is reported, never guessed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from panelcad.core.pins import pin_caption
from panelcad.core.ratings import (
    HORIZ_WS,
    STRICT_DECIMAL_PAT,
    VULGAR_CHARS,
    QuantityPolicy,
    eval_quantity_match,
    is_present,
    preceded_by_numeric_slash,
    quantity_pattern,
)

SERIES = (("H2", "H3"),)
PARALLEL = (("H1", "H3"), ("H2", "H4"))
_TERMINALS = ("H1", "H2", "H3", "H4")
_TOL = 0.06  # 6 % covers 480 vs 460 and 240 vs 230 nameplates.

# Strip frequency expressions (50/60 Hz, 50-60Hz, 47-63 Hz, 50 Hz/60 Hz, 60Hz,
# etc.) before extracting voltages without eating adjacent voltages in strings
# like "480/240/60Hz" or "240V/60Hz".
_EN_EM_DASH = "\u2013\u2014"
_FREQ_RE = re.compile(
    rf"""
    (?<![\d.])
    (?:
        (?:(?:50|60)(?:\.0+)? \s* (?:[/~,&{_EN_EM_DASH}-] | \bor\b | \band\b | \bto\b) \s*)+
      | (?:4\d|5\d|6\d)(?:\.\d+)? \s* (?:[~{_EN_EM_DASH}-] | \bto\b) \s*
    )?
    \d+(?:\.\d+)? \s* hz (?![a-z])
    """,
    re.IGNORECASE | re.VERBOSE,
)

_APPARENT_POWER_QTY = quantity_pattern(
    allow_vulgar=True,
    allow_slash_whitespace=True,
    allow_dash_whitespace=True,
    allow_grouped_whole=True,
    allow_trailing_dot=False,
    slash_part=r"[0-9]+",
    hws=HORIZ_WS,
)
_APPARENT_POWER_POLICY = QuantityPolicy(
    allow_negative=False,
    allow_zero=True,
    allow_vulgar=True,
    allow_euro_decimal=True,
    proper_fraction_only=True,
    reduced_fraction_only=True,
    require_positive_whole=True,
    allowed_denominators=frozenset({2, 3, 4, 5, 6, 8, 16}),
    single_digit_numerator=True,
    reject_leading_zero_frac=True,
    allow_grouped_mixed_whole=True,
)
_APPARENT_POWER_RE = re.compile(
    rf"(?<![A-Za-z0-9_.{VULGAR_CHARS}])(?:{_APPARENT_POWER_QTY}){HORIZ_WS}*(?P<unit>mva|kva|va)(?![A-Za-z])",
    re.IGNORECASE,
)
_APPLIED_NUM_RE = re.compile(rf"(?<![0-9.])({STRICT_DECIMAL_PAT})(?![0-9.])")
_APPLIED_AFTER_RE = re.compile(
    r"^\s*(?:$|(?![A-Za-z])|(?:v(?:olts?|ac|dc)?|v\s+(?:ac|dc)|ac|dc|x(?=\s*[0-9])"
    r"|or|and|to|nom|nominal|rms|line|supply|primary|pri|input)(?![A-Za-z]))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class JumperPlan:
    mode: str  # "series", "parallel", or "unknown"
    links: tuple[tuple[str, str], ...]  # pairs of pin ids to tie
    reason: str = ""


@dataclass(frozen=True)
class _AppliedPrimarySpec:
    key: str
    raw: Any
    voltages: tuple[float, ...]
    had_apparent_power: bool


def _volts(text: Any) -> list[float]:
    raw = str(text or "")
    head = _FREQ_RE.sub(" ", raw.split("(", 1)[0])
    found = [float(v) for v in re.findall(r"(\d+(?:\.\d+)?)\s*(?=V|/|x|X|\s*V)", head)]
    if not found:
        found = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", head)]
    return [v for v in found if 24.0 <= v <= 1000.0]


def _strip_apparent_power(text: str) -> tuple[str, bool]:
    """Remove explicit VA/kVA/MVA quantities from applied-supply text."""
    stripped = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal stripped
        if eval_quantity_match(match, policy=_APPARENT_POWER_POLICY) is not None:
            stripped = True
            return " "
        if match.group("m_whole") is not None:
            stripped = True
            return match.group(0)[: match.start("m_num") - match.start()] + " "
        if match.group("f_num") is not None:
            stripped = True
            if preceded_by_numeric_slash(text, match.start()):
                return match.group(0)[: match.start("f_den") - match.start()] + " "
            return " "
        return match.group(0)

    return _APPARENT_POWER_RE.sub(_replace, text), stripped


def _extract_cleaned_applied_voltages(cleaned: str, *, had_apparent_power: bool) -> list[float]:
    out: list[float] = []
    for match in _APPLIED_NUM_RE.finditer(cleaned):
        start = match.start()
        if not had_apparent_power and cleaned[:start].strip() in ("-", "\u2212"):
            continue
        if start > 0:
            prev = cleaned[start - 1]
            if prev == "_":
                continue
            if prev.isalpha() and not (
                prev in ("x", "X")
                and start >= 2
                and (cleaned[start - 2].isdigit() or cleaned[start - 2] in ("v", "V"))
            ):
                continue
        if _APPLIED_AFTER_RE.match(cleaned[match.end() :]) is None:
            continue
        val = float(match.group(1).replace(",", ""))
        if 24.0 <= val <= 1000.0:
            out.append(val)
    return out


def _parse_applied_voltages(value: Any) -> tuple[list[float], bool]:
    """Extract real applied voltages after removing parentheticals, Hz, and VA/kVA/MVA."""
    if value is None or isinstance(value, bool):
        return [], False
    if isinstance(value, (int, float)):
        val = float(value)
        if not math.isfinite(val) or val < 24.0 or val > 1000.0:
            return [], False
        return [val], False

    raw = str(value).replace("\u2044", "/")
    head = raw.split("(", 1)[0]
    head = _FREQ_RE.sub(" ", head)
    cleaned, had_apparent_power = _strip_apparent_power(head)
    return _extract_cleaned_applied_voltages(cleaned, had_apparent_power=had_apparent_power), had_apparent_power


def _applied_primary_spec(component: Any) -> _AppliedPrimarySpec | None:
    props = component.properties or {}
    for key in ("primary_voltage", "supply_voltage"):
        if key not in props:
            continue
        raw = props[key]
        if not is_present(raw, allow_bool=False):
            continue
        voltages, had_apparent_power = _parse_applied_voltages(raw)
        if not voltages and not had_apparent_power:
            continue
        return _AppliedPrimarySpec(
            key=key,
            raw=raw,
            voltages=tuple(voltages),
            had_apparent_power=had_apparent_power,
        )
    return None


def is_dual_primary(device: Any) -> bool:
    if not (device.category or "").lower().startswith("power.transformer"):
        return False
    ids = {str(pin.id) for pin in device.pins}
    return set(_TERMINALS) <= ids


def rated_primaries(device: Any, component: Any) -> list[float]:
    text = component.properties.get("primary") or (device.properties or {}).get("primary")
    return sorted(set(_volts(text)), reverse=True)


def applied_primary(component: Any) -> float | None:
    spec = _applied_primary_spec(component)
    if spec is None or not spec.voltages:
        return None
    return spec.voltages[0]


def _pin_by_caption(device: Any, component: Any) -> dict[str, str] | None:
    """Physical terminal name -> pin id. None when a name is missing or repeated."""
    seen: dict[str, list[str]] = {}
    for pin in device.pins:
        cap = pin_caption(pin, component)
        seen.setdefault(cap, []).append(str(pin.id))
    out: dict[str, str] = {}
    for name in _TERMINALS:
        ids = seen.get(name) or []
        relabelled = [pid for pid in ids if pid != name]
        if len(ids) == 1:
            out[name] = ids[0]
        elif relabelled and len(relabelled) == 1:
            # The instance renamed another pin to this terminal; that rename wins.
            out[name] = relabelled[0]
        else:
            return None
    if len(set(out.values())) != len(out):
        return None
    return out


def jumper_plan(device: Any, component: Any) -> JumperPlan | None:
    if component is None or not is_dual_primary(device):
        return None
    rated = rated_primaries(device, component)
    if len(rated) < 2:
        return JumperPlan("unknown", (), "the part's dual primary rating (for example 480/240 V) is not given")
    spec = _applied_primary_spec(component)
    if spec is None:
        return JumperPlan("unknown", (), "the applied primary voltage is not set (primary_voltage)")
    if not spec.voltages:
        if spec.had_apparent_power:
            raw_text = str(spec.raw).strip()
            return JumperPlan(
                "unknown",
                (),
                f"{spec.key} ({raw_text}) gives only apparent power, not an applied primary voltage",
            )
        return JumperPlan("unknown", (), "the applied primary voltage is not set (primary_voltage)")

    high, low = rated[0], rated[-1]
    modes: set[str] = set()
    unmatched: list[float] = []
    for volts in spec.voltages:
        matches_high = abs(volts - high) <= high * _TOL
        matches_low = abs(volts - low) <= low * _TOL
        if matches_high and matches_low:
            modes.update(("series", "parallel"))
        elif matches_high:
            modes.add("series")
        elif matches_low:
            modes.add("parallel")
        else:
            unmatched.append(volts)

    if not unmatched and len(modes) == 1:
        mode = next(iter(modes))
        wanted = SERIES if mode == "series" else PARALLEL
    elif not modes and len(set(unmatched)) == 1:
        applied = unmatched[0]
        return JumperPlan("unknown", (), f"{applied:g} V matches neither primary rating ({high:g} V / {low:g} V)")
    else:
        raw_text = str(spec.raw).strip()
        unique_volts = list(dict.fromkeys(spec.voltages))
        if len(unique_volts) == 1:
            return JumperPlan(
                "unknown",
                (),
                f"applied supply {spec.key} ({raw_text}) is ambiguous for primary rating ({high:g} V / {low:g} V)",
            )
        volt_list = ", ".join(f"{v:g} V" for v in unique_volts)
        return JumperPlan(
            "unknown",
            (),
            f"applied supply {spec.key} ({raw_text}) has conflicting voltages ({volt_list}) "
            f"for primary rating ({high:g} V / {low:g} V)",
        )

    pins = _pin_by_caption(device, component)
    if pins is None:
        return JumperPlan("unknown", (), "terminals H1-H4 cannot each be matched to one pin")
    return JumperPlan(mode, tuple((pins[a], pins[b]) for a, b in wanted))


def jumper_findings(project: Any, catalog: Any) -> list[Any]:
    from panelcad.core.checks import LAYOUT_KINDS, Finding, _device

    out = []
    for sheet in project.sheets:
        if sheet.kind in LAYOUT_KINDS or sheet.kind == "terminal":
            continue
        for comp in sheet.components:
            device = _device(catalog, comp)
            if device is None:
                continue
            plan = jumper_plan(device, comp)
            if plan is None or plan.mode != "unknown":
                continue
            out.append(
                Finding(
                    check="transformer_jumpers_unknown",
                    severity="warning",
                    message=f"{comp.id}: primary jumpers not shown because {plan.reason}. "
                    "Set the dual primary rating and the applied voltage, then the series (H2-H3) "
                    "or parallel (H1-H3, H2-H4) links are drawn.",
                    sheet=sheet.id,
                    ref=comp.id,
                    x=comp.x,
                    y=comp.y,
                )
            )
    return out


def jumper_primitives(device: Any, component: Any) -> list[Any]:
    """Links drawn in the symbol's own frame, between the pin ends and the H labels.

    Each link leaves its terminal sideways, runs vertically on its own track, and has a
    dot at both terminals so it does not read as a connection where it only crosses.
    """
    from panelcad.core.primitives import Primitive

    plan = jumper_plan(device, component)
    if plan is None or not plan.links:
        return []
    pins = {str(pin.id): pin for pin in device.pins}
    tracks = (2.2, 4.4)
    out: list[Any] = []
    for index, (a, b) in enumerate(plan.links):
        pa, pb = pins[a], pins[b]
        x = float(pa.x) + (tracks[index % 2] if float(pa.x) <= device.schematic_width / 2 else -tracks[index % 2])
        out.append(Primitive(type="line", x=x, y=float(pa.y), x2=x, y2=float(pb.y)))
        for pin in (pa, pb):
            out.append(Primitive(type="circle", x=x, y=float(pin.y), r=0.55, fill=True))
    return out
