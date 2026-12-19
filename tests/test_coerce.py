"""One numeric coercion per behavior, and a shrink-only list of the leftovers.

Identical ``_num`` / ``_optional_float`` copies drifted: ``d037be3`` had to
delete a second enclosure-defaults cache, and ``8fc9242`` had to teach one
parts iterator that a lazy catalog is a Mapping and not a dict.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path

import pytest

from panelcad.core.coerce import first_float, format_fixed, lenient_float, strict_optional_float

SRC = Path(__file__).resolve().parents[1] / "src"
LOCAL_NAMES = frozenset({"_num", "_optional_float"})

# Specialized parsers that are not the shared helpers. Delete a line when that
# function is gone. A new ``def _num`` or ``def _optional_float`` fails.
LOCAL_COERCIONS = frozenset(
    {
        "src/panelcad/core/circuit_builder.py:_supply_capacity_w._num",
        "src/panelcad/core/motor_apply.py:_num",
        "src/panelcad/core/power_budget.py:_num",
        "src/panelcad/core/sizing_checks.py:_optional_float",
        "src/panelcad/core/thermal.py:_num",
        "src/panelcad/electrical/nameplate.py:_num",
        "src/panelcad/gui/quote_dock.py:_num",
        "src/panelcad/gui/sccr_dialog.py:_optional_float",
        "src/panelcad/importer/extract.py:_num",
        "src/panelcad/render/power_report.py:_num",
    }
)


def _local_coercions(root: Path) -> dict[str, ast.AST]:
    found: dict[str, ast.AST] = {}

    def walk(node: ast.AST, prefix: str, rel: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                if child.name in LOCAL_NAMES:
                    found[f"{rel}:{qual}"] = child
                walk(child, qual, rel)
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}.{child.name}" if prefix else child.name, rel)
            else:
                walk(child, prefix, rel)

    for path in sorted(root.rglob("*.py")):
        if path.name == "coerce.py":
            continue
        rel = path.relative_to(SRC.parent).as_posix()
        walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), "", rel)
    return found


def parts_pool_checked_as_dict(source: str, filename: str = "<src>") -> list[str]:
    """Lines that treat a ``.parts`` pool as a dict.

    ``8fc9242``: ``_LazyCloneDict`` is a Mapping and not a dict, so
    ``isinstance(pool, dict)`` skipped every catalog part.
    """

    tree = ast.parse(source, filename=filename)
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        pools: set[str] = set()
        for sub in ast.walk(node):
            if not (
                isinstance(sub, ast.Assign)
                and len(sub.targets) == 1
                and isinstance(sub.targets[0], ast.Name)
                and isinstance(sub.value, ast.Call)
            ):
                continue
            call = sub.value
            if not (
                isinstance(call.func, ast.Name)
                and call.func.id == "getattr"
                and len(call.args) >= 2
                and isinstance(call.args[1], ast.Constant)
                and call.args[1].value == "parts"
            ):
                continue
            pools.add(sub.targets[0].id)
        if not pools:
            continue
        for sub in ast.walk(node):
            if not (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id == "isinstance"
                and len(sub.args) >= 2
                and isinstance(sub.args[0], ast.Name)
                and sub.args[0].id in pools
            ):
                continue
            kind = sub.args[1]
            names = []
            if isinstance(kind, ast.Name):
                names = [kind.id]
            elif isinstance(kind, ast.Tuple):
                names = [elt.id for elt in kind.elts if isinstance(elt, ast.Name)]
            if "dict" in names:
                hits.append(
                    f"{filename}:{sub.lineno}: isinstance({sub.args[0].id}, dict) on a .parts pool. "
                    "Use collections.abc.Mapping. A parts catalog is a Mapping and not a dict."
                )
    return hits


def test_lenient_float_swallows_bad_text_and_keeps_bool_as_one() -> None:
    assert lenient_float(None) is None
    assert lenient_float("") is None
    assert lenient_float("nope") is None
    assert lenient_float("12.5") == 12.5
    assert lenient_float(True) == 1.0


def test_strict_optional_float_raises_on_bad_text() -> None:
    assert strict_optional_float(None) is None
    assert strict_optional_float("") is None
    assert strict_optional_float(0) == 0.0
    with pytest.raises(ValueError):
        strict_optional_float("nope")


def test_format_fixed_drops_trailing_zeros() -> None:
    assert format_fixed(None) == ""
    assert format_fixed(2) == "2"
    assert format_fixed(2.5) == "2.5"
    assert format_fixed(2.25) == "2.25"


def test_first_float_skips_a_blank_alias() -> None:
    assert first_float({"kw": "", "kW": 1.5}, "kw", "kW") == 1.5
    assert first_float({"kw": None, "kW": 2}, "kw", "kW") == 2.0
    assert first_float({"kw": 0, "kW": 5}, "kw", "kW") == 0.0
    assert first_float({"volts": "", "voltage": ""}, "volts", "voltage") is None


def test_local_numeric_coercions_only_shrink() -> None:
    found = _local_coercions(SRC)
    extra = sorted(set(found) - LOCAL_COERCIONS)
    stale = sorted(LOCAL_COERCIONS - set(found))
    assert extra == [], (
        "new _num or _optional_float. Use panelcad.core.coerce "
        "(lenient_float, strict_optional_float, format_fixed, or first_float): " + ", ".join(extra)
    )
    assert stale == [], "allowlist still names a function that is gone; delete it: " + ", ".join(stale)
    bodies: dict[str, list[str]] = {}
    for key, node in found.items():
        dumped = ast.dump(ast.Module(body=node.body, type_ignores=[]))
        bodies.setdefault(dumped, []).append(key)
    copies = [locs for locs in bodies.values() if len(locs) > 1]
    assert copies == [], "identical coercions must be one function in panelcad.core.coerce: " + str(copies)


def test_agent_ops_share_first_float() -> None:
    path = SRC / "panelcad" / "cli" / "agent.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    seen: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in {"op_insert_circuit", "op_size_motor_circuit"}:
            calls = {
                sub.func.id
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
            }
            assert "first_float" in calls, node.name
            nested = [
                sub.name
                for sub in ast.walk(node)
                if isinstance(sub, ast.FunctionDef) and sub.name in LOCAL_NAMES
            ]
            assert nested == [], node.name
            seen.add(node.name)
    assert seen == {"op_insert_circuit", "op_size_motor_circuit"}


def test_iter_parts_reads_a_mapping_that_is_not_a_dict() -> None:
    from panelcad.core.power_budget import _iter_parts

    class Lazy(Mapping):
        def __getitem__(self, key: str) -> str:
            return {"a": "part-a"}[key]

        def __iter__(self):
            return iter(("a",))

        def __len__(self) -> int:
            return 1

    class Catalog:
        parts = Lazy()

    assert not isinstance(Catalog.parts, dict)
    assert _iter_parts(Catalog()) == ["part-a"]


def test_no_parts_pool_is_checked_as_a_dict() -> None:
    hits: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        hits.extend(
            parts_pool_checked_as_dict(
                path.read_text(encoding="utf-8"),
                path.relative_to(SRC.parent).as_posix(),
            )
        )
    assert hits == []
