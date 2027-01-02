"""Shared electrical quantity, fraction, unit-scaling, and phase parsers.

Every module that parses user-entered or catalog electrical ratings (currents,
real power, apparent power, horsepower, phase counts, grouped-thousands
decimals, or mixed/simple/vulgar fractions) should build on this module rather
than re-implementing local fraction tables, token grammars, or unit scalers.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

# Canonical Unicode vulgar fraction table (U+00BC..U+00BE, U+2150..U+215E).
VULGAR_FRACTIONS: Mapping[str, float] = MappingProxyType(
    {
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
)
VULGAR_CHARS: str = "".join(VULGAR_FRACTIONS)

# Standard horsepower-to-kilowatt conversion factors.
# IEC/NIST mechanical horsepower (thermal calculations) vs shop 0.746 factor (enclosure heat).
HP_TO_KW: float = 0.745699872
HP_TO_KW_NOMINAL: float = 0.746

HORIZ_WS: str = r"[ \t\u00a0\u2009]"
DASH_CHARS: str = r"[-\u2010\u2011\u2013]"
GROUPED_INT_PAT: str = r"[1-9][0-9]{0,2}(?:,[0-9]{3})+"
GROUPED_DECIMAL_PAT: str = rf"(?:(?:[0-9]{{1,3}}(?:,[0-9]{{3}})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)"
STRICT_DECIMAL_PAT: str = rf"(?:{GROUPED_INT_PAT}(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"

THOUSANDS_NUM_RE: re.Pattern[str] = re.compile(r"^[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]+)?$")
THOUSANDS_NUM_TRAILING_DOT_RE: re.Pattern[str] = re.compile(
    r"^[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]*)?$"
)
GROUPED_INT_RE: re.Pattern[str] = re.compile(rf"^{GROUPED_INT_PAT}$")
EURO_DECIMAL_RE: re.Pattern[str] = re.compile(r"^(?:0,[0-9]+|[1-9][0-9]*,[0-9]{1,2})$")
PLAIN_DECIMAL_RE: re.Pattern[str] = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$")
PLAIN_DECIMAL_TRAILING_DOT_RE: re.Pattern[str] = re.compile(r"^(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")

NONFINITE_RE: re.Pattern[str] = re.compile(r"\b(?:nan|inf(?:inity)?)\b", re.IGNORECASE)
STANDARD_REF_RE: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9])UL\s+508A(?![A-Za-z0-9])", re.IGNORECASE
)

_PHASE_ONE_RE: re.Pattern[str] = re.compile(
    rf"^(?:1(?:(?:{HORIZ_WS}*[-\u2013]{HORIZ_WS}*|{HORIZ_WS}*)(?:ph\.?|phase|[~ØøφΦ]))?"
    rf"|single(?:{HORIZ_WS}*[-\u2013]{HORIZ_WS}*|{HORIZ_WS}+)phase)$",
    re.IGNORECASE,
)
_PHASE_THREE_RE: re.Pattern[str] = re.compile(
    rf"^(?:3(?:(?:{HORIZ_WS}*[-\u2013]{HORIZ_WS}*|{HORIZ_WS}*)(?:ph\.?|phase|[~ØøφΦ]))?"
    rf"|three(?:{HORIZ_WS}*[-\u2013]{HORIZ_WS}*|{HORIZ_WS}+)phase)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QuantityPolicy:
    """Explicit validation rules for evaluating a parsed electrical quantity token."""

    allow_negative: bool = False
    allow_zero: bool = True
    allow_vulgar: bool = True
    allow_euro_decimal: bool = False
    allow_trailing_dot: bool = False
    proper_fraction_only: bool = False
    reduced_fraction_only: bool = False
    require_positive_whole: bool = False
    allowed_denominators: frozenset[int] | None = None
    max_simple_denominator: int | None = None
    single_digit_numerator: bool = False
    reject_leading_zero_frac: bool = False
    allow_grouped_mixed_whole: bool = True


DEFAULT_QUANTITY_POLICY = QuantityPolicy()


def is_present(value: Any, *, allow_bool: bool = True) -> bool:
    """True when ``value`` is neither ``None`` nor blank text."""

    if value is None:
        return False
    if not allow_bool and isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def first_present(props: Mapping[str, Any], *keys: str, allow_bool: bool = True) -> Any:
    """Return the first value in ``props`` for ``keys`` that is present (non-None, non-blank)."""

    for key in keys:
        if key not in props:
            continue
        value = props[key]
        if is_present(value, allow_bool=allow_bool):
            return value
    return None


def normalize_rating_text(value: Any, *, reject_nonfinite: bool = True) -> str | None:
    """Normalize Unicode minus/fraction-slash and strip whitespace; None if blank/nonfinite."""

    text = str(value).strip().replace("\u2212", "-").replace("\u2044", "/")
    if not text:
        return None
    if reject_nonfinite and NONFINITE_RE.search(text):
        return None
    return text


def parse_decimal_number(
    raw: str,
    *,
    allow_euro_decimal: bool = False,
    allow_trailing_dot: bool = False,
    allow_negative: bool = False,
    allow_zero: bool = True,
) -> float | None:
    """Validate and parse a plain, leading-dot, grouped-thousands, or European decimal token."""

    token = raw.strip()
    if not token:
        return None
    sign = 1.0
    if token.startswith("-"):
        if not allow_negative:
            return None
        sign = -1.0
        token = token[1:].lstrip(" ")
    elif token.startswith("+"):
        token = token[1:].lstrip(" ")
    if not token:
        return None

    thousands_re = THOUSANDS_NUM_TRAILING_DOT_RE if allow_trailing_dot else THOUSANDS_NUM_RE
    plain_re = PLAIN_DECIMAL_TRAILING_DOT_RE if allow_trailing_dot else PLAIN_DECIMAL_RE

    if "," in token:
        if thousands_re.fullmatch(token):
            normalized = token.replace(",", "")
        elif allow_euro_decimal and EURO_DECIMAL_RE.fullmatch(token):
            normalized = token.replace(",", ".")
        else:
            return None
    elif plain_re.fullmatch(token):
        normalized = token
    else:
        return None

    try:
        val = sign * float(normalized)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(val):
        return None
    if not allow_negative and val < 0.0:
        return None
    if not allow_zero and val == 0.0:
        return None
    return 0.0 if val == 0.0 else val


def quantity_pattern(
    prefix: str = "",
    *,
    include_sign: bool = False,
    allow_sign_whitespace: bool = False,
    allow_vulgar: bool = True,
    allow_slash_whitespace: bool = True,
    allow_dash_whitespace: bool = True,
    allow_grouped_whole: bool = False,
    allow_trailing_dot: bool = False,
    slash_part: str = r"(?:[0-9]+(?:,[0-9]+)*(?:\.[0-9]+)*|\.[0-9]+(?:\.[0-9]+)*)",
    hws: str = HORIZ_WS,
    dash: str = DASH_CHARS,
) -> str:
    """Build a named-group regex fragment matching mixed/simple/vulgar fractions or decimals."""

    whole_pat = r"[0-9]+(?:,[0-9]+)*" if allow_grouped_whole else r"[0-9]+"
    slash_sep = rf"{hws}*/{hws}*" if allow_slash_whitespace else "/"
    if allow_dash_whitespace:
        mixed_sep = rf"(?:{hws}*{dash}{hws}*|{hws}+)"
        mv_sep = rf"(?:{hws}*{dash}{hws}*|{hws}*)"
    else:
        mixed_sep = rf"(?:{dash}|{hws}+)"
        mv_sep = rf"(?:{dash}|{hws}*)"

    dec_tail = r"(?:\.[0-9]*)?" if allow_trailing_dot else ""
    dec_pat = (
        rf"[0-9]+(?:[.,][0-9]+)*{dec_tail}|\.[0-9]+(?:[.,][0-9]+)*"
        if allow_trailing_dot
        else r"[0-9]+(?:[.,][0-9]+)*|\.[0-9]+(?:[.,][0-9]+)*"
    )

    alts = [
        (
            rf"(?P<{prefix}m_whole>{whole_pat}){mixed_sep}"
            rf"(?P<{prefix}m_num>{slash_part}){slash_sep}(?P<{prefix}m_den>{slash_part})"
        ),
    ]
    if allow_vulgar:
        alts.append(
            rf"(?P<{prefix}mv_whole>{whole_pat}){mv_sep}(?P<{prefix}mv_frac>[{VULGAR_CHARS}])"
        )
    alts.append(rf"(?P<{prefix}f_num>{slash_part}){slash_sep}(?P<{prefix}f_den>{slash_part})")
    if allow_vulgar:
        alts.append(rf"(?P<{prefix}v_frac>[{VULGAR_CHARS}])")
    alts.append(rf"(?P<{prefix}dec>{dec_pat})")

    body = "|".join(alts)
    if not include_sign:
        return body
    sign_pat = rf"(?P<{prefix}sign>[+-]\s*)?" if allow_sign_whitespace else rf"(?P<{prefix}sign>[+-]?)"
    return rf"{sign_pat}(?:{body})"


def _parse_whole_int(text: str, policy: QuantityPolicy) -> int | None:
    if "," in text:
        if not policy.allow_grouped_mixed_whole or not GROUPED_INT_RE.fullmatch(text):
            return None
        whole = int(text.replace(",", ""))
    else:
        if not (text.isascii() and text.isdigit()):
            return None
        if policy.reject_leading_zero_frac and len(text) > 1 and text.startswith("0"):
            return None
        whole = int(text)
    if policy.require_positive_whole and whole < 1:
        return None
    return whole


def _parse_fraction_pair(
    num_text: str,
    den_text: str,
    policy: QuantityPolicy,
    *,
    is_simple: bool,
) -> float | None:
    if not (num_text.isascii() and num_text.isdigit() and den_text.isascii() and den_text.isdigit()):
        return None
    if policy.single_digit_numerator and len(num_text) != 1:
        return None
    if policy.reject_leading_zero_frac and (
        den_text.startswith("0") or (len(num_text) > 1 and num_text.startswith("0"))
    ):
        return None
    num = int(num_text)
    den = int(den_text)
    if den <= 0:
        return None
    if policy.allowed_denominators is not None and den not in policy.allowed_denominators:
        return None
    if policy.proper_fraction_only and (num <= 0 or num >= den):
        if not (not policy.reduced_fraction_only and not policy.require_positive_whole and num == 0 and policy.allow_zero):
            return None
    if policy.reduced_fraction_only and (num <= 0 or math.gcd(num, den) != 1):
        return None
    if is_simple and policy.max_simple_denominator is not None and den > policy.max_simple_denominator:
        return None
    return num / den


def eval_quantity_match(
    match: re.Match[str],
    prefix: str = "",
    *,
    policy: QuantityPolicy = DEFAULT_QUANTITY_POLICY,
) -> float | None:
    """Evaluate a match produced by ``quantity_pattern`` under ``policy``."""

    groups = match.groupdict()
    raw_sign = (groups.get(f"{prefix}sign") or "").strip()
    if raw_sign == "-":
        if not policy.allow_negative:
            return None
        sign = -1.0
    else:
        sign = 1.0

    try:
        m_whole = groups.get(f"{prefix}m_whole")
        if m_whole is not None:
            whole = _parse_whole_int(m_whole, policy)
            if whole is None:
                return None
            frac = _parse_fraction_pair(
                groups[f"{prefix}m_num"],
                groups[f"{prefix}m_den"],
                policy,
                is_simple=False,
            )
            if frac is None:
                return None
            mag = whole + frac
        elif groups.get(f"{prefix}mv_whole") is not None:
            if not policy.allow_vulgar:
                return None
            whole = _parse_whole_int(groups[f"{prefix}mv_whole"], policy)
            if whole is None:
                return None
            mag = whole + VULGAR_FRACTIONS[groups[f"{prefix}mv_frac"]]
        elif groups.get(f"{prefix}f_num") is not None:
            frac = _parse_fraction_pair(
                groups[f"{prefix}f_num"],
                groups[f"{prefix}f_den"],
                policy,
                is_simple=True,
            )
            if frac is None:
                return None
            mag = frac
        elif groups.get(f"{prefix}v_frac") is not None:
            if not policy.allow_vulgar:
                return None
            mag = VULGAR_FRACTIONS[groups[f"{prefix}v_frac"]]
        elif groups.get(f"{prefix}dec") is not None:
            parsed = parse_decimal_number(
                groups[f"{prefix}dec"],
                allow_euro_decimal=policy.allow_euro_decimal,
                allow_trailing_dot=policy.allow_trailing_dot,
                allow_negative=False,
                allow_zero=True,
            )
            if parsed is None:
                return None
            mag = parsed
        else:
            return None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None

    val = sign * mag
    if not math.isfinite(val):
        return None
    if not policy.allow_negative and val < 0.0:
        return None
    if not policy.allow_zero and val == 0.0:
        return None
    return 0.0 if val == 0.0 else val


_BARE_QTY_CACHE: dict[tuple[bool, bool, bool, bool, bool, bool], re.Pattern[str]] = {}


def _bare_qty_regex(
    *,
    include_sign: bool,
    allow_sign_whitespace: bool,
    allow_vulgar: bool,
    allow_slash_whitespace: bool,
    allow_dash_whitespace: bool,
    allow_trailing_dot: bool,
) -> re.Pattern[str]:
    key = (
        include_sign,
        allow_sign_whitespace,
        allow_vulgar,
        allow_slash_whitespace,
        allow_dash_whitespace,
        allow_trailing_dot,
    )
    cached = _BARE_QTY_CACHE.get(key)
    if cached is not None:
        return cached
    pat = quantity_pattern(
        include_sign=include_sign,
        allow_sign_whitespace=allow_sign_whitespace,
        allow_vulgar=allow_vulgar,
        allow_slash_whitespace=allow_slash_whitespace,
        allow_dash_whitespace=allow_dash_whitespace,
        allow_grouped_whole=True,
        allow_trailing_dot=allow_trailing_dot,
    )
    compiled = re.compile(rf"^\s*(?:{pat})\s*$")
    _BARE_QTY_CACHE[key] = compiled
    return compiled


def parse_quantity(
    value: Any,
    *,
    policy: QuantityPolicy = DEFAULT_QUANTITY_POLICY,
    allow_leading_plus: bool = True,
    allow_sign_whitespace: bool = False,
    allow_slash_whitespace: bool = True,
    allow_dash_whitespace: bool = True,
    reject_nonfinite: bool = True,
) -> float | None:
    """Parse a bare numeric or fractional quantity under ``policy``."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            val = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(val):
            return None
        if not policy.allow_negative and val < 0.0:
            return None
        if not policy.allow_zero and val == 0.0:
            return None
        return 0.0 if val == 0.0 else val

    text = normalize_rating_text(value, reject_nonfinite=reject_nonfinite)
    if text is None:
        return None
    if text.startswith("+") and not allow_leading_plus:
        return None
    bare_re = _bare_qty_regex(
        include_sign=True,
        allow_sign_whitespace=allow_sign_whitespace,
        allow_vulgar=policy.allow_vulgar,
        allow_slash_whitespace=allow_slash_whitespace,
        allow_dash_whitespace=allow_dash_whitespace,
        allow_trailing_dot=policy.allow_trailing_dot,
    )
    match = bare_re.fullmatch(text)
    if match is None:
        return None
    return eval_quantity_match(match, policy=policy)


def has_unary_minus(
    text: str,
    start: int,
    *,
    before_chars: str = " \t\r\n(,;:=@",
    allow_unicode_minus: bool = True,
) -> bool:
    """True when ``text[start]`` is directly preceded by a unary minus rather than a range dash."""

    if start <= 0:
        return False
    prev = text[start - 1]
    if prev != "-" and not (allow_unicode_minus and prev == "\u2212"):
        return False
    if start == 1:
        return True
    before = text[start - 2]
    return before.isspace() or before in before_chars


def preceded_by_numeric_slash(
    text: str,
    start: int,
    *,
    allow_thin_space: bool = True,
) -> bool:
    """True when ``text[start]`` follows a numeric slash, even across horizontal whitespace."""

    ws = " \t\u00a0\u2009" if allow_thin_space else " \t\u00a0"
    idx = start - 1
    while idx >= 0 and text[idx] in ws:
        idx -= 1
    if idx < 0 or text[idx] != "/":
        return False
    idx -= 1
    while idx >= 0 and text[idx] in ws:
        idx -= 1
    return idx >= 0 and (text[idx].isdigit() or text[idx] in VULGAR_FRACTIONS)


def has_invalid_slash_prefix(prefix: str) -> bool:
    """True when ``prefix`` ends with a slash that does not follow an ASCII unit letter."""

    stripped = prefix.rstrip(" \t")
    if not stripped:
        return False
    if stripped.endswith("\u2044"):
        return True
    if not stripped.endswith("/"):
        return False
    before_slash = stripped[:-1].rstrip(" \t")
    return not (before_slash and before_slash[-1].isascii() and before_slash[-1].isalpha())


def scale_si_unit(raw: float, unit: str) -> float:
    """Scale ``raw`` by SI prefix words (milli/kilo/mega) or symbols (m/k/K/M)."""

    low = unit.lower()
    if low.startswith("milli"):
        return raw / 1000.0
    if low.startswith("kilo"):
        return raw * 1000.0
    if low.startswith("mega"):
        return raw * 1_000_000.0
    if unit.startswith("m"):
        return raw / 1000.0
    if unit.startswith(("k", "K")):
        return raw * 1000.0
    if unit.startswith("M"):
        return raw * 1_000_000.0
    return raw


def parse_unit_quantity(
    value: Any,
    *,
    unit_re: re.Pattern[str],
    scale_unit: Callable[[float, str], float | None],
    default_scale: float = 1.0,
    policy: QuantityPolicy = DEFAULT_QUANTITY_POLICY,
    allow_leading_plus: bool = True,
    allow_sign_whitespace: bool = False,
    allow_slash_whitespace: bool = True,
    allow_dash_whitespace: bool = True,
    reject_nonfinite: bool = True,
    strip_standard_ref: bool = False,
) -> float | None:
    """Parse an explicitly unit-qualified rating or fall back to a bare quantity with ``default_scale``."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        base = parse_quantity(value, policy=policy)
        if base is None:
            return None
        scaled = base * default_scale
        if not math.isfinite(scaled):
            return None
        return 0.0 if scaled == 0.0 else scaled

    text = normalize_rating_text(value, reject_nonfinite=reject_nonfinite)
    if text is None:
        return None
    cleaned = STANDARD_REF_RE.sub(" ", text) if strip_standard_ref else text
    match = unit_re.search(cleaned)
    if match is not None:
        qty = eval_quantity_match(match, policy=policy)
        if qty is None:
            return None
        scaled = scale_unit(qty, match.group("unit"))
        if scaled is None or not math.isfinite(scaled):
            return None
        return 0.0 if scaled == 0.0 else scaled

    bare = parse_quantity(
        text,
        policy=policy,
        allow_leading_plus=allow_leading_plus,
        allow_sign_whitespace=allow_sign_whitespace,
        allow_slash_whitespace=allow_slash_whitespace,
        allow_dash_whitespace=allow_dash_whitespace,
        reject_nonfinite=reject_nonfinite,
    )
    if bare is None:
        return None
    scaled = bare * default_scale
    if not math.isfinite(scaled):
        return None
    return 0.0 if scaled == 0.0 else scaled


# ---------------------------------------------------------------------------
# Pre-built electrical unit regexes and convenience parsers
# ---------------------------------------------------------------------------

_THERMAL_PREFIX = r"(?:^|[\s(:=]|(?<!\d),)"
_STRICT_PREFIX = r"(?:^|[\s(:=])"

_THERMAL_QTY = quantity_pattern(
    include_sign=True,
    allow_sign_whitespace=False,
    allow_vulgar=True,
    allow_grouped_whole=True,
    allow_trailing_dot=True,
    slash_part=r"[0-9]+",
    hws=r"[ \t\u00a0]",
)
_ENCLOSURE_QTY = quantity_pattern(
    include_sign=True,
    allow_sign_whitespace=True,
    allow_vulgar=True,
    allow_grouped_whole=True,
    allow_trailing_dot=False,
    slash_part=r"[0-9]+",
    hws=r"[ \t\u00a0]",
)

_THERMAL_POWER_RE = re.compile(
    rf"{_THERMAL_PREFIX}{_THERMAL_QTY}\s*(?P<unit>kw|mw|watts?|w|horsepower|h\.p\.|hp)(?![a-z])",
    re.IGNORECASE,
)
_ENCLOSURE_POWER_RE = re.compile(
    rf"{_STRICT_PREFIX}{_ENCLOSURE_QTY}\s*(?P<unit>kw|watts?|w|horsepower|horse|h\.p\.|hp)(?![a-z0-9])",
    re.IGNORECASE,
)
_THERMAL_WATTS_RE = re.compile(
    rf"{_THERMAL_PREFIX}{_THERMAL_QTY}\s*(?P<unit>kw|mw|watts?|w)(?![a-z])",
    re.IGNORECASE,
)
_ENCLOSURE_WATTS_RE = re.compile(
    rf"{_STRICT_PREFIX}{_ENCLOSURE_QTY}\s*(?P<unit>kw|watts?|w)(?![a-z0-9])",
    re.IGNORECASE,
)
_THERMAL_VA_RE = re.compile(
    rf"{_THERMAL_PREFIX}{_THERMAL_QTY}\s*(?P<unit>mva|kva|va)(?![a-z])",
    re.IGNORECASE,
)
_ENCLOSURE_VA_RE = re.compile(
    rf"{_STRICT_PREFIX}{_ENCLOSURE_QTY}\s*(?P<unit>kva|va)(?![a-z0-9])",
    re.IGNORECASE,
)
_THERMAL_CURRENT_RE = re.compile(
    rf"{_THERMAL_PREFIX}{_THERMAL_QTY}\s*(?P<unit>ma|amps?|a)(?:(?:dc|ac)(?![a-z]))?(?![a-z])",
    re.IGNORECASE,
)
_ENCLOSURE_CURRENT_RE = re.compile(
    rf"{_STRICT_PREFIX}{_ENCLOSURE_QTY}\s*(?P<unit>ma|amps?|a)(?:(?:dc|ac)(?![a-z0-9]))?(?![a-z0-9])",
    re.IGNORECASE,
)


def parse_power_kw(
    value: Any,
    *,
    default_unit: str = "kw",
    hp_to_kw: float = HP_TO_KW,
    allow_negative: bool = False,
    allow_euro_decimal: bool = False,
    include_mw: bool = True,
    allow_trailing_dot: bool = False,
    strict_prefix: bool = False,
) -> float | None:
    """Parse real or mechanical power (kW, W, optional mW, HP) into kilowatts."""

    scales: dict[str, float] = {
        "kw": 1.0,
        "w": 0.001,
        "watt": 0.001,
        "watts": 0.001,
        "hp": hp_to_kw,
        "h.p.": hp_to_kw,
        "horse": hp_to_kw,
        "horsepower": hp_to_kw,
    }
    if include_mw:
        scales["mw"] = 1e-6

    policy = QuantityPolicy(
        allow_negative=allow_negative,
        allow_zero=True,
        allow_vulgar=True,
        allow_euro_decimal=allow_euro_decimal,
        allow_trailing_dot=allow_trailing_dot,
    )
    unit_re = _ENCLOSURE_POWER_RE if strict_prefix else _THERMAL_POWER_RE

    def _scale(qty: float, unit: str) -> float | None:
        factor = scales.get(unit.lower())
        return None if factor is None else qty * factor

    return parse_unit_quantity(
        value,
        unit_re=unit_re,
        scale_unit=_scale,
        default_scale=scales[default_unit.lower()],
        policy=policy,
        allow_sign_whitespace=strict_prefix,
    )


def parse_power_watts(
    value: Any,
    *,
    allow_negative: bool = False,
    allow_euro_decimal: bool = False,
    include_mw: bool = True,
    allow_trailing_dot: bool = False,
    strict_prefix: bool = False,
) -> float | None:
    """Parse active power (kW, W, optional mW) into watts."""

    scales: dict[str, float] = {"kw": 1000.0, "w": 1.0, "watt": 1.0, "watts": 1.0}
    if include_mw:
        scales["mw"] = 0.001

    policy = QuantityPolicy(
        allow_negative=allow_negative,
        allow_zero=True,
        allow_vulgar=True,
        allow_euro_decimal=allow_euro_decimal,
        allow_trailing_dot=allow_trailing_dot,
    )
    unit_re = _ENCLOSURE_WATTS_RE if strict_prefix else _THERMAL_WATTS_RE

    def _scale(qty: float, unit: str) -> float | None:
        factor = scales.get(unit.lower())
        return None if factor is None else qty * factor

    return parse_unit_quantity(
        value,
        unit_re=unit_re,
        scale_unit=_scale,
        default_scale=1.0,
        policy=policy,
        allow_sign_whitespace=strict_prefix,
    )


def parse_apparent_power_va(
    value: Any,
    *,
    default_unit: str = "va",
    allow_negative: bool = False,
    allow_euro_decimal: bool = False,
    include_mva: bool = True,
    allow_trailing_dot: bool = False,
    strict_prefix: bool = False,
) -> float | None:
    """Parse apparent power (VA, kVA, optional MVA) into volt-amperes."""

    scales: dict[str, float] = {"va": 1.0, "kva": 1000.0}
    if include_mva:
        scales["mva"] = 1_000_000.0

    policy = QuantityPolicy(
        allow_negative=allow_negative,
        allow_zero=True,
        allow_vulgar=True,
        allow_euro_decimal=allow_euro_decimal,
        allow_trailing_dot=allow_trailing_dot,
    )
    unit_re = _ENCLOSURE_VA_RE if strict_prefix else _THERMAL_VA_RE

    def _scale(qty: float, unit: str) -> float | None:
        factor = scales.get(unit.lower())
        return None if factor is None else qty * factor

    return parse_unit_quantity(
        value,
        unit_re=unit_re,
        scale_unit=_scale,
        default_scale=scales[default_unit.lower()],
        policy=policy,
        allow_sign_whitespace=strict_prefix,
    )


def parse_current_amps(
    value: Any,
    *,
    allow_negative: bool = False,
    allow_euro_decimal: bool = False,
    allow_trailing_dot: bool = False,
    strict_prefix: bool = False,
) -> float | None:
    """Parse electric current (A, amp, amps, mA) into amperes."""

    scales: dict[str, float] = {"a": 1.0, "amp": 1.0, "amps": 1.0, "ma": 0.001}
    policy = QuantityPolicy(
        allow_negative=allow_negative,
        allow_zero=True,
        allow_vulgar=True,
        allow_euro_decimal=allow_euro_decimal,
        allow_trailing_dot=allow_trailing_dot,
    )
    unit_re = _ENCLOSURE_CURRENT_RE if strict_prefix else _THERMAL_CURRENT_RE

    def _scale(qty: float, unit: str) -> float | None:
        factor = scales.get(unit.lower())
        return None if factor is None else qty * factor

    return parse_unit_quantity(
        value,
        unit_re=unit_re,
        scale_unit=_scale,
        default_scale=1.0,
        policy=policy,
        allow_sign_whitespace=strict_prefix,
    )


def parse_phases(value: Any, *, default: int = 3, strict: bool = False) -> int:
    """Parse a motor/system phase count (1 or 3) from numeric or textual forms.

    When ``strict=True`` (interactive forms), unrecognized or out-of-range
    values (such as ``0``, ``2``, ``"2Ph"``, ``"TBD"``, or ``bool``) raise
    ``ValueError``. When ``strict=False`` (stored drawing checks), blank,
    zero, or unrecognized values fall back to ``default``.
    """

    if value is None:
        return default
    if isinstance(value, bool):
        if strict:
            raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
        return int(value) if value else default
    if isinstance(value, int):
        if value in (1, 3):
            return value
        if strict:
            raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
        return default if value == 0 else value
    if isinstance(value, float):
        if math.isfinite(value) and value in (1.0, 3.0):
            return int(value)
        if strict:
            raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
        if not math.isfinite(value) or value == 0.0:
            return default
        return int(value)
    if not isinstance(value, str):
        if strict:
            raise ValueError(f"Invalid Phases value {value!r}: choose 1-phase or 3-phase.")
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return default if parsed == 0 else parsed

    raw = value.strip()
    if not raw:
        return default
    if _PHASE_ONE_RE.fullmatch(raw):
        return 1
    if _PHASE_THREE_RE.fullmatch(raw):
        return 3
    if not strict:
        try:
            parsed = int(raw)
        except ValueError:
            return default
        return default if parsed == 0 else parsed
    raise ValueError(f"Invalid Phases value {raw!r}: choose 1-phase or 3-phase.")
