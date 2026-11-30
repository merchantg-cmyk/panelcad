"""Compact undo snapshots.

A step stores a full project only every few edits. The steps between store the
fields that actually changed. Restoring replays those steps onto the last full
copy. The drawing that comes back is the same dict a full copy would have kept.
"""

from __future__ import annotations

import math
from typing import Any

# A full copy this often caps how far a restore has to replay.
FULL_EVERY = 16

_NO_CHANGE = object()


def _clone(value: Any) -> Any:
    """Copy mutable containers so snapshots and patches stay isolated, preserving object identity."""

    if isinstance(value, dict):
        return {_clone(k): _clone(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_clone(item) for item in value)
    if isinstance(value, set):
        return {_clone(item) for item in value}
    if isinstance(value, bytearray):
        return bytearray(value)
    return value


def values_equal(a: Any, b: Any) -> bool:
    """Exact-type structural equality (distinguishes bool/int/float and -0.0/0.0; NaN == NaN)."""

    if a is b:
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) and math.isnan(b):
            return True
        if a == 0.0 and b == 0.0:
            return math.copysign(1.0, a) == math.copysign(1.0, b)
        return a == b
    if isinstance(a, dict):
        if len(a) != len(b):
            return False
        if all(isinstance(k, str) for k in a) and all(isinstance(k, str) for k in b):
            for k, av in a.items():
                if k not in b or not values_equal(av, b[k]):
                    return False
            return True
        b_items = list(b.items())
        for ak, av in a.items():
            matched = False
            for idx, (bk, bv) in enumerate(b_items):
                if type(ak) is type(bk) and values_equal(ak, bk) and values_equal(av, bv):
                    b_items.pop(idx)
                    matched = True
                    break
            if not matched:
                return False
        return True
    if isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return False
        return all(values_equal(x, y) for x, y in zip(a, b, strict=True))
    return bool(a == b)


def diff_value(old: Any, new: Any) -> Any:
    """Patch that turns ``old`` into ``new``. ``None`` when they already match."""

    if old is new:
        return None
    if type(old) is not type(new):
        return ("set", _clone(new))
    if isinstance(old, float):
        return None if values_equal(old, new) else ("set", new)
    if type(old) is dict:
        if not (all(isinstance(k, str) for k in old) and all(isinstance(k, str) for k in new)):
            return None if values_equal(old, new) else ("set", _clone(new))
        patch: dict[Any, Any] = {}
        for key in old.keys() - new.keys():
            patch[key] = ("del",)
        for key, value in new.items():
            if key not in old:
                patch[key] = ("set", _clone(value))
                continue
            child = diff_value(old[key], value)
            if child is not None:
                patch[key] = ("patch", child)
        if not patch:
            return None
        return ("dict", patch)
    if type(old) is list:
        listed = _diff_list(old, new)
        if listed is not _NO_CHANGE:
            return listed
        return ("set", _clone(new))
    if type(old) is tuple:
        return None if values_equal(old, new) else ("set", _clone(new))
    if old == new:
        return None
    return ("set", _clone(new))


def apply_value(old: Any, patch: Any) -> Any:
    """Copy ``old`` with ``patch`` applied. Returned containers are isolated from ``old`` and ``patch``."""

    if not isinstance(patch, tuple) or not patch:
        return _clone(old)
    kind = patch[0]
    if kind == "set":
        return _clone(patch[1])
    if kind == "dict":
        base = dict(old) if isinstance(old, dict) else {}
        touched: set[Any] = set()
        for key, child in patch[1].items():
            touched.add(key)
            if child[0] == "del":
                base.pop(key, None)
            elif child[0] == "set":
                base[key] = _clone(child[1])
            else:
                base[key] = apply_value(base.get(key), child[1])
        for key in list(base.keys()):
            if key not in touched:
                base[key] = _clone(base[key])
        return base
    if kind == "ids":
        return _apply_ids(old if isinstance(old, list) else [], patch[1])
    if kind == "idx":
        base = list(old) if isinstance(old, list) else []
        patched = {index for index, _ in patch[1]}
        for index, child in patch[1]:
            if 0 <= index < len(base):
                base[index] = apply_value(base[index], child)
        for index in range(len(base)):
            if index not in patched:
                base[index] = _clone(base[index])
        return base
    return _clone(old)


def diff_snap(old: dict[str, Any] | None, new: dict[str, Any]) -> Any:
    if old is None:
        return ("set", _clone(new))
    return diff_value(old, new)


def apply_snap(old: dict[str, Any], patch: Any) -> dict[str, Any]:
    applied = apply_value(old, patch)
    if isinstance(applied, dict):
        return applied
    return _clone(old)


def _identities(items: list[Any]) -> dict[str, Any] | None:
    found: dict[str, Any] = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        ident = item.get("id")
        if not isinstance(ident, str) or not ident or ident in found:
            return None
        found[ident] = item
    return found


def _diff_list(old: list[Any], new: list[Any]) -> Any:
    old_ids = _identities(old)
    new_ids = _identities(new)
    if old_ids is not None and new_ids is not None:
        ops: list[Any] = []
        changed = len(old) != len(new)
        old_order = [item["id"] for item in old]
        new_order = [item["id"] for item in new]
        if old_order != new_order:
            changed = True
        for item in new:
            ident = item["id"]
            prev = old_ids.get(ident)
            if prev is None:
                ops.append(("add", ident, _clone(item)))
                changed = True
                continue
            child = diff_value(prev, item)
            if child is None:
                ops.append(("keep", ident))
            else:
                ops.append(("patch", ident, child))
                changed = True
        if not changed:
            return None
        return ("ids", ops)
    if len(old) == len(new):
        changes = []
        for index, (left, right) in enumerate(zip(old, new, strict=True)):
            child = diff_value(left, right)
            if child is not None:
                changes.append((index, child))
        if not changes:
            return None
        return ("idx", changes)
    return _NO_CHANGE


def _apply_ids(old: list[Any], ops: list[Any]) -> list[Any]:
    by_id = _identities(old) or {}
    out: list[Any] = []
    for op in ops:
        kind = op[0]
        if kind == "keep":
            if op[1] in by_id:
                out.append(_clone(by_id[op[1]]))
        elif kind == "add":
            out.append(_clone(op[2]))
        elif kind == "patch":
            base = by_id.get(op[1])
            out.append(apply_value(base, op[2]) if base is not None else _clone(op[2]))
    return out
