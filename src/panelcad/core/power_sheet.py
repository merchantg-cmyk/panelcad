"""Whether a schematic sheet is a 3-phase power feeder.

Kept out of the conversion package so opening a project does not import the
importer, OCR, or the circuit builder.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

_POWER_LIB_TOKENS = (
    "motors.",
    "loads.motor",
    "breakers.mcb_3p",
    "breakers.mccb",
    "contactors.ac3",
    "contactors.three_pole",
    "contactors.power",
    "protection.overload_3p",
    "protection.overload_9a",
    "protection.overload",
    "protection.thermal_ol",
    "drives.",
    "starters.",
    "disconnect",
)
_POWER_ROLES = frozenset(
    {
        "motor",
        "contactor",
        "overload",
        "breaker",
        "drive",
        "softstarter",
        "star",
        "delta",
        "main_contactor",
        "fwd",
        "rev",
        "bypass",
    }
)


@lru_cache(maxsize=2048)
def _is_power_library_id(library_id: str) -> bool:
    lid = library_id.lower()
    if lid.endswith((".ol_contact", ".aux_no", ".aux_nc", ".coil")):
        return False
    return any(tok in lid for tok in _POWER_LIB_TOKENS)


def is_power_sheet(sheet: Any, parts: list[Any] | None = None) -> bool:
    """True when a schematic sheet contains 3-phase power feeder components."""

    roles = {part.role for part in (parts or []) if getattr(part, "role", None)}
    if roles & _POWER_ROLES:
        return True
    for comp in getattr(sheet, "components", []) or []:
        raw_role = comp.properties.get("role")
        if raw_role:
            role = str(raw_role).strip().lower()
            if role in _POWER_ROLES:
                return True
        lid = getattr(comp, "library_id", "") or ""
        if lid and _is_power_library_id(str(lid)):
            return True
    return False
