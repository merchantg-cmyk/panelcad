"""AST guardrail ensuring project-aware render/routing helpers receive ``project``."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "panelcad"

# Map helper name -> (defining module, 1-based positional index for ``project`` or None if kw-only).
TARGET_HELPERS: dict[str, tuple[str, int | None]] = {
    "route_sheet_wires": ("panelcad.render.wiring", 3),
    "place_wire_marks": ("panelcad.render.wire_labels", None),
    "pin_caption_boxes": ("panelcad.render.sheet_labels", None),
}

# Explicit, minimal allowlist of (posix_rel_path, line_number, helper_name) -> reason.
# Only call sites where no Project can possibly exist may be added here.
# Every entry must match a real omitting call site so the allowlist cannot rot.
ALLOWLIST: dict[tuple[str, int, str], str] = {}


@dataclass(frozen=True)
class HelperCall:
    path: str
    lineno: int
    helper: str
    enclosing: str
    has_project: bool


def _call_passes_project(node: ast.Call, helper: str) -> bool:
    if any(kw.arg == "project" for kw in node.keywords):
        return True
    pos_index = TARGET_HELPERS[helper][1]
    if pos_index is None:
        return False
    if len(node.args) < pos_index:
        return False
    return not any(isinstance(arg, ast.Starred) for arg in node.args[:pos_index])


class _HelperCallVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str, module_name: str) -> None:
        self.rel_path = rel_path
        self.module_name = module_name
        self.calls: list[HelperCall] = []
        # Stack of scope maps: local_name -> canonical helper name.
        root_bindings: dict[str, str] = {}
        for helper, (mod, _pos) in TARGET_HELPERS.items():
            if module_name == mod:
                root_bindings[helper] = helper
        self._scopes: list[dict[str, str]] = [root_bindings]
        self._enclosing: list[str] = []

    def _bind(self, local_name: str, helper: str) -> None:
        self._scopes[-1][local_name] = helper

    def _lookup(self, name: str) -> str | None:
        for scope in reversed(self._scopes):
            if name in scope:
                return scope[name]
        return None

    def _resolve_import_from(self, node: ast.ImportFrom) -> str:
        mod = node.module or ""
        if node.level == 0:
            return mod
        parts = self.module_name.split(".")
        base = parts[: max(0, len(parts) - node.level)]
        return ".".join([*base, *([mod] if mod else [])])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        resolved_mod = self._resolve_import_from(node)
        for alias in node.names:
            if alias.name not in TARGET_HELPERS:
                continue
            target_mod = TARGET_HELPERS[alias.name][0]
            if not resolved_mod or resolved_mod == target_mod or resolved_mod.endswith(
                "." + target_mod.rsplit(".", 1)[-1]
            ):
                local = alias.asname or alias.name
                self._bind(local, alias.name)
        self.generic_visit(node)

    def _visit_scoped(self, node: ast.AST, name: str) -> None:
        self._scopes.append({})
        self._enclosing.append(name)
        try:
            self.generic_visit(node)
        finally:
            self._enclosing.pop()
            self._scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        helper: str | None = None
        if isinstance(func, ast.Name):
            helper = self._lookup(func.id)
            if helper is None and func.id in TARGET_HELPERS:
                helper = func.id
        elif isinstance(func, ast.Attribute) and func.attr in TARGET_HELPERS:
            helper = func.attr
        if helper is not None:
            enclosing = ".".join(self._enclosing) if self._enclosing else "<module>"
            self.calls.append(
                HelperCall(
                    path=self.rel_path,
                    lineno=int(node.lineno),
                    helper=helper,
                    enclosing=enclosing,
                    has_project=_call_passes_project(node, helper),
                )
            )
        self.generic_visit(node)


def scan_source(source: str, rel_path: str, module_name: str = "") -> list[HelperCall]:
    tree = ast.parse(source, filename=rel_path)
    visitor = _HelperCallVisitor(rel_path, module_name)
    visitor.visit(tree)
    return visitor.calls


def scan_tree(root: Path = SRC_ROOT) -> list[HelperCall]:
    calls: list[HelperCall] = []
    for py_file in sorted(root.rglob("*.py")):
        rel_path = py_file.relative_to(REPO_ROOT).as_posix()
        mod_rel = py_file.relative_to(REPO_ROOT / "src").with_suffix("")
        parts = list(mod_rel.parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        module_name = ".".join(parts)
        calls.extend(scan_source(py_file.read_text(encoding="utf-8"), rel_path, module_name))
    return calls


def check_calls(
    calls: list[HelperCall],
    allowlist: dict[tuple[str, int, str], str],
) -> tuple[list[str], list[str]]:
    """Return ``(violations, stale_allowlist_entries)``."""

    omitting_keys: set[tuple[str, int, str]] = set()
    violations: list[str] = []
    for call in calls:
        if call.has_project:
            continue
        key = (call.path, call.lineno, call.helper)
        omitting_keys.add(key)
        if key not in allowlist:
            violations.append(
                f"{call.path}:{call.lineno}: {call.helper} (in {call.enclosing}) omits project argument"
            )
    stale: list[str] = []
    for key in sorted(allowlist):
        if key not in omitting_keys:
            path, lineno, helper = key
            stale.append(
                f"{path}:{lineno}: allowlist entry for {helper} no longer matches an omitting call"
            )
    return violations, stale


def test_project_aware_helpers_always_receive_project() -> None:
    calls = scan_tree(SRC_ROOT)
    assert calls, "expected helper calls under src/panelcad"

    # Confirm src/panelcad/convert/flags.py is scanned and its calls pass.
    flags_calls = [c for c in calls if c.path == "src/panelcad/convert/flags.py"]
    assert flags_calls, "expected route_sheet_wires calls in src/panelcad/convert/flags.py"
    assert all(c.has_project for c in flags_calls)

    violations, stale = check_calls(calls, ALLOWLIST)
    messages = [*violations, *stale]
    assert not messages, "\n".join(messages)


def test_scanner_flags_omitting_and_accepts_passing_calls() -> None:
    sample = """
from panelcad.render import wiring as w
from panelcad.render.wiring import route_sheet_wires as _route
from panelcad.render.wire_labels import place_wire_marks as _marks
from panelcad.render.sheet_labels import pin_caption_boxes

def route_sheet_wires(sheet, catalog, project=None):
    return {}

def bad_calls(sheet, catalog, routes, project):
    _route(sheet, catalog)
    w.route_sheet_wires(
        sheet,
        catalog,
    )
    _marks(sheet, catalog, routes, True, project)
    pin_caption_boxes(sheet, catalog, project)

def good_calls(sheet, catalog, routes, project):
    _route(sheet, catalog, project)
    w.route_sheet_wires(sheet, catalog, project=project)
    _marks(sheet, catalog, routes, ladder=True, project=project)
    pin_caption_boxes(sheet, catalog, project=project)
"""
    calls = scan_source(sample, "src/panelcad/synthetic.py", "panelcad.synthetic")
    violations, stale = check_calls(calls, {})
    assert not stale
    assert len(violations) == 4, violations
    assert any(
        "src/panelcad/synthetic.py:11:" in msg and "route_sheet_wires" in msg for msg in violations
    )
    assert any(
        "src/panelcad/synthetic.py:12:" in msg and "route_sheet_wires" in msg for msg in violations
    )
    assert any(
        "src/panelcad/synthetic.py:16:" in msg and "place_wire_marks" in msg for msg in violations
    )
    assert any(
        "src/panelcad/synthetic.py:17:" in msg and "pin_caption_boxes" in msg for msg in violations
    )

    # Confirm passing calls (positional 3rd arg for route_sheet_wires, keyword for all) passed.
    passing = [c for c in calls if c.has_project]
    assert len(passing) == 4


def test_scanner_allowlist_accepts_matching_and_rejects_stale_entries() -> None:
    sample = """
from panelcad.render.wiring import route_sheet_wires

def f(sheet, catalog, project):
    route_sheet_wires(sheet, catalog)
    route_sheet_wires(sheet, catalog, project=project)
"""
    calls = scan_source(sample, "src/panelcad/synthetic.py", "panelcad.synthetic")
    matching_allow = {
        ("src/panelcad/synthetic.py", 5, "route_sheet_wires"): "no project exists here"
    }
    violations, stale = check_calls(calls, matching_allow)
    assert violations == []
    assert stale == []

    stale_allow = {
        ("src/panelcad/synthetic.py", 5, "route_sheet_wires"): "real omitting call",
        ("src/panelcad/synthetic.py", 6, "route_sheet_wires"): "already passes project",
        ("src/panelcad/synthetic.py", 99, "place_wire_marks"): "removed call",
    }
    violations2, stale2 = check_calls(calls, stale_allow)
    assert violations2 == []
    assert len(stale2) == 2
    assert any(":6:" in msg and "route_sheet_wires" in msg for msg in stale2)
    assert any(":99:" in msg and "place_wire_marks" in msg for msg in stale2)
