"""Numeric coercions. One function per behavior."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def lenient_float(value: Any) -> float | None:
    """Missing when the value is blank or ``float()`` cannot parse it."""

    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def strict_optional_float(value: Any) -> float | None:
    """Missing when blank. Any other value is ``float()`` and may raise."""

    if value is None or value == "":
        return None
    return float(value)


def format_fixed(value: float | None) -> str:
    """Two decimal places, trailing zeros dropped. Blank when missing."""

    if value is None:
        return ""
    rounded = round(float(value), 2)
    if abs(rounded - int(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def first_float(msg: Mapping[str, Any], *keys: str) -> float | None:
    """First alias that is present and not blank.

    A blank ``kw`` does not hide ``kW``. ``0`` is a value.
    """

    for key in keys:
        if key not in msg or msg[key] in (None, ""):
            continue
        return float(msg[key])
    return None
