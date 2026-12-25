"""Shared unused-pole suppression helpers for schematic rendering and labeling."""

from __future__ import annotations

from collections.abc import Container
from typing import Any

_TRUTHY_FLAGS = frozenset({"1", "true", "yes", "y", "on"})


def has_unused_poles_ok(comp: Any) -> bool:
    """Return True when ``comp.properties['unused_poles_ok']`` is truthy."""

    props = getattr(comp, "properties", None) or {}
    return str(props.get("unused_poles_ok") or "").strip().lower() in _TRUTHY_FLAGS


def is_suppressed_unused_power_pin(
    comp: Any,
    pin: Any,
    wired_ends: Container[str],
    *,
    unused_poles_ok: bool | None = None,
) -> bool:
    """Return True when an unwired power pole on ``comp`` should be suppressed."""

    enabled = has_unused_poles_ok(comp) if unused_poles_ok is None else unused_poles_ok
    if not enabled:
        return False
    return getattr(pin, "electrical", None) == "power" and f"{comp.id}.{pin.id}" not in wired_ends
