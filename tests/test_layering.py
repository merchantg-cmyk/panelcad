"""Architectural layering and god-class decomposition guard tests (H5/H6)."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "panelcad"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _violations(subdir: str, forbidden_prefixes: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    for py in sorted((SRC / subdir).glob("*.py")):
        for mod in sorted(_imported_modules(py)):
            if any(mod == pref or mod.startswith(f"{pref}.") for pref in forbidden_prefixes):
                hits.append(f"{py.relative_to(SRC)} -> {mod}")
    return hits


def test_ocr_layer_does_not_import_importer_api_or_gui() -> None:
    assert _violations("ocr", ("panelcad.importer", "panelcad.api", "panelcad.gui")) == []


def test_render_layer_does_not_import_api_or_gui() -> None:
    assert _violations("render", ("panelcad.api", "panelcad.gui")) == []


# Pin math lives in panelcad.core.pin_geometry. render.sheet re-exports it.
# Importing those names from render is the 3e0f601 / 9bf68a9 mistake.
PIN_GEOMETRY_NAMES = frozenset(
    {
        "named_pin_ids",
        "parse_pin_ref",
        "pin_side_world",
        "pin_world",
        "resolve_pin",
    }
)

UPPER_PREFIXES = (
    "panelcad.render",
    "panelcad.importer",
    "panelcad.convert",
    "panelcad.reconstruct",
    "panelcad.gui",
    "panelcad.cli",
)

# Frozen edges core already has. Delete a name when that import is gone.
# A name that is not listed fails the ratchet.
_CORE_UPPER_ALLOWLIST = """
ansi_drafting.py -> panelcad.render.contents: draw_sheet_body
ansi_drafting.py -> panelcad.render.label_avoid: share_resolved_labels
ansi_drafting.py -> panelcad.render.painter: COIL_TAG_MM, Painter
ansi_drafting.py -> panelcad.render.sheet_labels: CONTACT_TAG_MM
ansi_drafting.py -> panelcad.render.terminal_strip: TAG_SIZE, WIRE_SIZE
ansi_drafting.py -> panelcad.render.titleblock: BORDER_STROKE, RAIL_LABEL_MM, RAIL_STROKE, RUNG_NUMBER_MM, ZONE_LABEL_MM, draw_sheet_frame
ansi_drafting.py -> panelcad.render.wire_labels: MARK_SIZE, share_wire_marks
ansi_drafting.py -> panelcad.render.xref: XREF_SIZE
checks.py -> panelcad.convert.plan: ConversionDecision, SHEET_FLAG_REASON_CODES
checks.py -> panelcad.importer.checks: findings_from_payload
checks.py -> panelcad.importer.electrical_rules: validate_transformer_control_rules
checks.py -> panelcad.reconstruct.checks: reconstruct_findings
checks.py -> panelcad.reconstruct.placeholder: is_needs_info_component
checks.py -> panelcad.render.io_ladder: is_io_module
checks.py -> panelcad.render.label_avoid: covered_labels
checks.py -> panelcad.render.painter: is_control_coil
checks.py -> panelcad.render.titleblock: body_hits_title_block, title_block_rect
circuit_builder.py -> panelcad.render.titleblock: title_block_rect, working_rect
circuit_extra.py -> panelcad.render.titleblock: working_rect
circuit_extra.py -> panelcad.render.wiring: clear_route_cache, sheet_obstacles
circuit_iec.py -> panelcad.render.titleblock: working_rect
circuit_ladder.py -> panelcad.render.painter: is_control_coil
circuit_ladder.py -> panelcad.render.titleblock: working_rect
circuit_ladder.py -> panelcad.render.wiring: clear_route_cache
circuit_layout.py -> panelcad.render.titleblock: title_block_rect, working_rect
cleanup.py -> panelcad.render.io_ladder: LEFT_X, RIGHT_X, TOP_Y, io_card_column, io_card_size, io_field_is_left, io_module_kind, io_pin_is_input, io_pin_layout, is_io_module
cleanup.py -> panelcad.render.titleblock: working_rect
cleanup.py -> panelcad.render.wire_labels: mark_box
cleanup.py -> panelcad.render.wiring: _symbol_size, clear_route_cache
cleanup.py -> panelcad.render.xref: annotation_box
elementary_layout.py -> panelcad.importer.electrical_rules: validate_transformer_control_rules
elementary_layout.py -> panelcad.render.label_avoid: TAG_REACH, resolve_labels, share_resolved_labels
elementary_layout.py -> panelcad.render.sheet_labels: _expects_visible_tag, place_device_tags, sheet_text_boxes
elementary_layout.py -> panelcad.render.titleblock: title_block_rect, working_rect
elementary_layout.py -> panelcad.render.wire_labels: share_wire_marks
elementary_layout.py -> panelcad.render.wiring: _path_enters_own_body, clear_route_cache, component_obstacle, route_sheet_wires, sheet_obstacles, wire_ends
from_to.py -> panelcad.render.titleblock: working_rect
ga500.py -> panelcad.render.titleblock: working_rect
ga500.py -> panelcad.render.wiring: clear_route_cache, route_sheet_wires, wire_ends
ink.py -> panelcad.render.painter: is_control_coil, notes_box
io_sheets.py -> panelcad.render.hops: _proper_cross, _same_net
io_sheets.py -> panelcad.render.titleblock: working_rect
io_sheets.py -> panelcad.render.wiring: route_sheet_wires
ladder.py -> panelcad.render.titleblock: working_rect
layout.py -> panelcad.render.painter: notes_box
layout.py -> panelcad.render.titleblock: working_rect
models.py -> panelcad.reconstruct.models: Reconstruction
motor_apply.py -> panelcad.render.titleblock: working_rect
net_rails.py -> panelcad.render.io_ladder: io_bus_spans, io_bus_xs, is_io_module
net_rails.py -> panelcad.render.titleblock: working_rect
net_rails.py -> panelcad.render.wire_labels: place_wire_marks
net_rails.py -> panelcad.render.wiring: _orthogonal, component_obstacle, route_sheet_wires, sheet_obstacles, wire_ends
panel_wiring.py -> panelcad.render.page: paint_sheet
power_layout.py -> panelcad.render.titleblock: working_rect
power_layout.py -> panelcad.render.wiring: clear_route_cache
print_sanity.py -> panelcad.render.io_ladder: io_pin_layout, is_io_module
print_sanity.py -> panelcad.render.junctions: _point_on, junction_points, sheet_wire_nets
print_sanity.py -> panelcad.render.wiring: _ROUTE_CACHE, _route_key, route_sheet_wires
references.py -> panelcad.render.io_ladder: is_io_module
sheet_quality.py -> panelcad.render.wiring: route_sheet_wires
signal_layout.py -> panelcad.render.io_ladder: CARD_W, LEFT_X, TOP_Y, io_bus_xs, io_channels, io_pin_is_input, io_pin_layout, is_io_module
signal_layout.py -> panelcad.render.titleblock: title_block_rect, working_rect
signal_layout.py -> panelcad.render.wire_labels: END_KEEP, MARK_SIZE, _text_w
signal_layout.py -> panelcad.render.wiring: _symbol_size, clear_route_cache, route_sheet_wires
spacing.py -> panelcad.render.painter: notes_box
spacing.py -> panelcad.render.titleblock: SCHEMATIC_SNAP_MM, body_hits_title_block, working_rect
terminal_strip.py -> panelcad.render.terminal_strip: readable_page_count
terminal_strip.py -> panelcad.render.titleblock: working_rect
xref.py -> panelcad.convert.table: convert_contact_terminals
zones.py -> panelcad.render.titleblock: working_rect
"""


def _is_upper(module: str) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in UPPER_PREFIXES)


def _parse_allowlist(text: str) -> dict[tuple[str, str], frozenset[str]]:
    parsed: dict[tuple[str, str], frozenset[str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        edge, names = line.split(": ", 1)
        filename, module = edge.split(" -> ", 1)
        parsed[(filename, module)] = frozenset(part.strip() for part in names.split(","))
    return parsed


def format_upper_import(filename: str, module: str, name: str, lineno: int) -> str:
    """Name the replacement when the import is pin math from an upper layer."""

    if name in PIN_GEOMETRY_NAMES and module.startswith("panelcad.render"):
        return (
            f"{filename}:{lineno}: imports {name} from {module}. "
            f"Use panelcad.core.pin_geometry.{name}."
        )
    return (
        f"{filename}:{lineno}: imports {name} from {module}. "
        "core must not import render, importer, convert, or reconstruct."
    )


def upper_imports_in(path: Path) -> list[tuple[str, str, int]]:
    """(module, imported name, line) for one file. `*` is a module import."""

    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(path))
    found: list[tuple[str, str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and _is_upper(node.module):
            for alias in node.names:
                found.append((node.module, alias.name, node.lineno))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_upper(alias.name):
                    found.append((alias.name, "*", node.lineno))
    return found


def core_upper_imports() -> dict[tuple[str, str], dict[str, int]]:
    """(filename, module) -> {imported name: first line}."""

    edges: dict[tuple[str, str], dict[str, int]] = {}
    for py in sorted((SRC / "core").glob("*.py")):
        for module, name, lineno in upper_imports_in(py):
            slot = edges.setdefault((py.name, module), {})
            slot.setdefault(name, lineno)
    return edges


def test_core_layer_does_not_import_gui_or_render_sheet() -> None:
    hits: list[str] = []
    for (filename, module), names in sorted(core_upper_imports().items()):
        if module in {"panelcad.gui", "panelcad.render.sheet"} or module.startswith(
            ("panelcad.gui.", "panelcad.render.sheet.")
        ):
            for name, lineno in sorted(names.items()):
                hits.append(format_upper_import(filename, module, name, lineno))
    assert hits == []


def test_core_upper_layer_imports_only_shrink() -> None:
    allowed = _parse_allowlist(_CORE_UPPER_ALLOWLIST)
    found = core_upper_imports()
    problems: list[str] = []
    for key, names in sorted(found.items()):
        filename, module = key
        extra = set(names) - allowed.get(key, frozenset())
        for name in sorted(extra):
            problems.append(format_upper_import(filename, module, name, names[name]))
    for key, names in sorted(allowed.items()):
        filename, module = key
        stale = names - set(found.get(key, {}))
        for name in sorted(stale):
            problems.append(
                f"{filename} -> {module}: allowlist still names {name}. "
                "That import is gone; delete it from the allowlist."
            )
    assert problems == []


def test_compatibility_reexports_and_mixin_decomposition() -> None:
    from panelcad.api.session import Session
    from panelcad.api.session_ports import SessionPortsMixin
    from panelcad.api.session_reconstruct import SessionReconstructMixin
    from panelcad.api.session_troubleshoot import SessionTroubleshootMixin
    from panelcad.core import pin_geometry
    from panelcad.gui import canvas, canvas_items
    from panelcad.gui.main_window import MainWindow
    from panelcad.gui.main_window_lifecycle import MainWindowLifecycleMixin
    from panelcad.importer import tesseract_runtime as imp_rt
    from panelcad.ocr import tesseract_runtime as ocr_rt
    from panelcad.render import sheet

    assert imp_rt is ocr_rt
    assert sheet.parse_pin_ref is pin_geometry.parse_pin_ref
    assert sheet.pin_world is pin_geometry.pin_world
    assert issubclass(Session, SessionTroubleshootMixin)
    assert issubclass(Session, SessionReconstructMixin)
    assert issubclass(Session, SessionPortsMixin)
    assert issubclass(MainWindow, MainWindowLifecycleMixin)
    assert canvas.ComponentItem is canvas_items.ComponentItem
    assert canvas.WireItem is canvas_items.WireItem
