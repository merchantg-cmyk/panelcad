"""Regression tests and AST guardrail for DXF and SVG export parity fixes.

Covers:
1. ``sheet_no`` forwarding in ``sheet_to_svg`` and ``sheet_to_dxf`` (plus project
   sheet-index resolution matching ``page.py``) so multi-sheet NEMA ladder
   projects export exact sheet 2+/3+ rung numbers (201+, 301+, ...), backed by
   an AST guardrail over every ``draw_sheet_body`` caller in ``src/panelcad``.
2. DXF CAD layer routing on network sheets (``ethernet``, ``serial``) and I/O
   sheets (``io``) so devices, port/card details, wires, bus rails, labels,
   wire numbers, and cross-references land on proper CAD layers without leaking
   onto ``TITLEBLOCK`` or into subsequent drawing.
3. Elimination of ``#ffffff`` phase-run undercoat halos on cream ``#f7f4ea``
   SVG surfaces and DXF power sheets while preserving white-paper PDF masking.
"""

from __future__ import annotations

import ast
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import ezdxf
import pymupdf
from ezdxf import units as dxf_units
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.config import (
    BackgroundPolicy,
    ColorPolicy,
    Configuration,
    LineweightPolicy,
)
from ezdxf.addons.drawing.pyqt import PyQtBackend
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QGraphicsScene

import panelcad
from panelcad import Session
from panelcad.core.models import Component
from panelcad.render.dxf import DxfPainter, sheet_to_dxf
from panelcad.render.qt_painter import QtPainter
from panelcad.render.svg import SvgPainter, sheet_to_svg

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = REPO_ROOT / "examples"
PANELS = EXAMPLES / "panels"
EX_01 = PANELS / "01_dol_motor_starter.pcad.yaml"
EX_02 = PANELS / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = PANELS / "03_booster_pump_control_panel.pcad.yaml"
EX_DOL = EXAMPLES / "dol_starter.pcad.yaml"
EX_SEAL = EXAMPLES / "xref_nema_seal_in.pcad.yaml"

_RUNG_RE = re.compile(r"^[1-9]\d{2,}$")


def _active_panelcad_src() -> Path:
    """Resolve the active imported ``panelcad`` package directory."""

    return Path(panelcad.__file__).resolve().parent


def _qt_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _normalize_pdf_text(text: str) -> str:
    """Normalize PDF ligatures across Windows and Linux font engines."""

    return unicodedata.normalize("NFKC", text or "")


# ---------------------------------------------------------------------------
# 1. AST guardrail ensuring every draw_sheet_body caller forwards sheet_no
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BodyCall:
    path: str
    lineno: int
    enclosing: str
    has_sheet_no: bool


class _DrawSheetBodyVisitor(ast.NodeVisitor):
    """Find direct, aliased, attribute, and local-variable calls to ``draw_sheet_body``."""

    def __init__(self, rel_path: str, module_name: str) -> None:
        self.rel_path = rel_path
        self.module_name = module_name
        self.calls: list[BodyCall] = []
        root_funcs: set[str] = {"draw_sheet_body"} if module_name == "panelcad.render.contents" else set()
        self._func_scopes: list[set[str]] = [root_funcs]
        self._mod_scopes: list[set[str]] = [set()]
        self._enclosing: list[str] = []

    def _is_target_func_name(self, name: str) -> bool:
        return any(name in scope for scope in reversed(self._func_scopes))

    def _is_target_module_name(self, name: str) -> bool:
        return any(name in scope for scope in reversed(self._mod_scopes))

    def _resolve_import_from(self, node: ast.ImportFrom) -> str:
        mod = node.module or ""
        if node.level == 0:
            return mod
        parts = self.module_name.split(".")
        base = parts[: max(0, len(parts) - node.level)]
        return ".".join([*base, *([mod] if mod else [])])

    def _expr_targets_draw_sheet_body(self, expr: ast.AST) -> bool:
        if isinstance(expr, ast.Name):
            return self._is_target_func_name(expr.id) or expr.id == "draw_sheet_body"
        if isinstance(expr, ast.Attribute) and expr.attr == "draw_sheet_body":
            return True
        return False

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "panelcad.render.contents":
                local = alias.asname or alias.name.split(".", 1)[0]
                self._mod_scopes[-1].add(local)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        resolved = self._resolve_import_from(node)
        for alias in node.names:
            local = alias.asname or alias.name
            if alias.name == "draw_sheet_body" and (
                not resolved or resolved == "panelcad.render.contents" or resolved.endswith(".contents")
            ):
                self._func_scopes[-1].add(local)
            elif alias.name == "contents" and resolved in {"panelcad.render", "render", ""}:
                self._mod_scopes[-1].add(local)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if self._expr_targets_draw_sheet_body(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self._func_scopes[-1].add(target.id)
        elif isinstance(node.value, ast.Name) and self._is_target_module_name(node.value.id):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self._mod_scopes[-1].add(target.id)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None and isinstance(node.target, ast.Name):
            if self._expr_targets_draw_sheet_body(node.value):
                self._func_scopes[-1].add(node.target.id)
            elif isinstance(node.value, ast.Name) and self._is_target_module_name(node.value.id):
                self._mod_scopes[-1].add(node.target.id)
        self.generic_visit(node)

    def _visit_scoped(self, node: ast.AST, name: str) -> None:
        self._func_scopes.append(set())
        self._mod_scopes.append(set())
        self._enclosing.append(name)
        try:
            self.generic_visit(node)
        finally:
            self._enclosing.pop()
            self._mod_scopes.pop()
            self._func_scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scoped(node, node.name)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        matched = False
        if isinstance(func, ast.Name):
            matched = self._is_target_func_name(func.id) or func.id == "draw_sheet_body"
        elif isinstance(func, ast.Attribute) and func.attr == "draw_sheet_body":
            matched = True
        if matched:
            has_sheet_no = any(kw.arg == "sheet_no" for kw in node.keywords)
            enclosing = ".".join(self._enclosing) if self._enclosing else "<module>"
            self.calls.append(
                BodyCall(
                    path=self.rel_path,
                    lineno=int(node.lineno),
                    enclosing=enclosing,
                    has_sheet_no=has_sheet_no,
                )
            )
        self.generic_visit(node)


def scan_draw_sheet_body_source(
    source: str, rel_path: str, module_name: str = ""
) -> list[BodyCall]:
    tree = ast.parse(source, filename=rel_path)
    visitor = _DrawSheetBodyVisitor(rel_path, module_name)
    visitor.visit(tree)
    return visitor.calls


def scan_draw_sheet_body_tree(pkg_root: Path | None = None) -> list[BodyCall]:
    root = pkg_root if pkg_root is not None else _active_panelcad_src()
    src_parent = root.parent
    calls: list[BodyCall] = []
    for py_file in sorted(root.rglob("*.py")):
        rel_path = f"src/{py_file.relative_to(src_parent).as_posix()}"
        mod_rel = py_file.relative_to(src_parent).with_suffix("")
        parts = list(mod_rel.parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        module_name = ".".join(parts)
        calls.extend(
            scan_draw_sheet_body_source(
                py_file.read_text(encoding="utf-8"),
                rel_path,
                module_name,
            )
        )
    return calls


def draw_sheet_body_violations(calls: list[BodyCall]) -> list[str]:
    return [
        f"{call.path}:{call.lineno}: draw_sheet_body (in {call.enclosing}) omits sheet_no"
        for call in calls
        if not call.has_sheet_no
    ]


def test_draw_sheet_body_callers_always_forward_sheet_no() -> None:
    """Every ``draw_sheet_body`` call in ``src/panelcad`` must explicitly pass ``sheet_no``."""

    calls = scan_draw_sheet_body_tree(_active_panelcad_src())
    paths = {call.path for call in calls}
    assert "src/panelcad/render/svg.py" in paths
    assert "src/panelcad/render/dxf.py" in paths
    assert "src/panelcad/render/page.py" in paths
    violations = draw_sheet_body_violations(calls)
    assert violations == [], "\n".join(violations)


def test_draw_sheet_body_ast_guardrail_flags_synthetic_omissions() -> None:
    """AST checker detects direct, attribute, import-alias, and local-alias omissions."""

    sample = """
from panelcad.render import contents as c
from panelcad.render.contents import draw_sheet_body
from panelcad.render.contents import draw_sheet_body as _draw_body

def bad(painter, sheet, catalog, project):
    draw_sheet_body(painter, sheet, catalog, project=project)
    _draw_body(painter, sheet, catalog, project=project)
    c.draw_sheet_body(painter, sheet, catalog, project=project)
    fn = draw_sheet_body
    fn(painter, sheet, catalog, project=project)
    fn2 = c.draw_sheet_body
    fn2(painter, sheet, catalog, project=project)

def good(painter, sheet, catalog, project, sheet_index):
    draw_sheet_body(painter, sheet, catalog, project=project, sheet_no=sheet_index + 1)
    _draw_body(painter, sheet, catalog, project=project, sheet_no=sheet_index + 1)
    c.draw_sheet_body(painter, sheet, catalog, project=project, sheet_no=sheet_index + 1)
    fn = _draw_body
    fn(painter, sheet, catalog, project=project, sheet_no=sheet_index + 1)
"""
    calls = scan_draw_sheet_body_source(sample, "src/panelcad/synthetic.py", "panelcad.synthetic")
    violations = draw_sheet_body_violations(calls)
    assert len(violations) == 5, violations
    passing = [call for call in calls if call.has_sheet_no]
    assert len(passing) == 4


# ---------------------------------------------------------------------------
# 2. Multi-sheet NEMA ladder SVG and DXF rung numbers + sheet_no forwarding
# ---------------------------------------------------------------------------


def _svg_left_rung_numbers(svg_text: str, sheet) -> list[str]:
    from panelcad.render.titleblock import nema_rung_number_anchor

    anchor_x, _align = nema_rung_number_anchor(sheet)
    root = ET.fromstring(svg_text)
    found: list[str] = []
    for el in root.iter():
        if not el.tag.endswith("text"):
            continue
        token = (el.text or "").strip()
        if not _RUNG_RE.match(token):
            continue
        x = float(el.attrib.get("x", "999"))
        if abs(x - anchor_x) <= 1.0:
            found.append(token)
    return found


def _dxf_left_rung_numbers(dxf_path: Path, sheet) -> list[str]:
    from panelcad.render.titleblock import nema_rung_number_anchor

    anchor_x, _align = nema_rung_number_anchor(sheet)
    doc = ezdxf.readfile(str(dxf_path))
    assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc.audit().errors == []
    found: list[str] = []
    for entity in doc.modelspace().query("TEXT"):
        if entity.dxf.layer != "TITLEBLOCK":
            continue
        token = str(entity.dxf.text or "").strip()
        if not _RUNG_RE.match(token):
            continue
        ins = (
            entity.dxf.align_point
            if int(getattr(entity.dxf, "halign", 0) or 0)
            else entity.dxf.insert
        )
        if abs(float(ins[0]) - anchor_x) <= 1.0:
            found.append(token)
    return found


def _pdf_page_tokens(pdf_path: Path, page_index: int) -> set[str]:
    doc = pymupdf.open(str(pdf_path))
    try:
        text = _normalize_pdf_text(doc[page_index].get_text("text"))
    finally:
        doc.close()
    return set(re.findall(r"\b[1-9]\d{2,}\b", text))


def test_nema_sheet2_and_sheet3_svg_and_dxf_match_pdf_rung_numbers(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Multi-sheet NEMA SVG and DXF exports emit sheet 2+/3+ rung numbers and forward sheet_no."""

    import panelcad.render.dxf as dxf_mod
    import panelcad.render.svg as svg_mod

    seen_svg_sheet_nos: list[tuple[str, int]] = []
    seen_dxf_sheet_nos: list[tuple[str, int]] = []
    orig_svg_body = svg_mod.draw_sheet_body
    orig_dxf_body = dxf_mod.draw_sheet_body

    def _spy_svg_body(painter, sheet, catalog, **kwargs):
        seen_svg_sheet_nos.append((sheet.id, int(kwargs.get("sheet_no", -1))))
        return orig_svg_body(painter, sheet, catalog, **kwargs)

    def _spy_dxf_body(painter, sheet, catalog, **kwargs):
        seen_dxf_sheet_nos.append((sheet.id, int(kwargs.get("sheet_no", -1))))
        return orig_dxf_body(painter, sheet, catalog, **kwargs)

    monkeypatch.setattr(svg_mod, "draw_sheet_body", _spy_svg_body)
    monkeypatch.setattr(dxf_mod, "draw_sheet_body", _spy_dxf_body)

    cases: list[tuple[str, Session, list[tuple[str, int]]]] = []
    for slug, src, targets in (
        ("01_dol", EX_01, [("control", 2)]),
        ("02_vfd", EX_02, [("control", 2), ("io", 3)]),
        ("03_booster", EX_03, [("control", 2)]),
        ("dol_starter", EX_DOL, [("control", 2), ("io", 3)]),
    ):
        out_yaml = tmp_path / f"{slug}_nema.pcad.yaml"
        s = Session.open(src)
        s.convert_standard("nema", out=out_yaml)
        cases.append((slug, Session.open(out_yaml), targets))
    cases.append(("xref_nema_seal_in", Session.open(EX_SEAL), [("aux", 2)]))

    for slug, sess, targets in cases:
        pdf_path = tmp_path / f"{slug}.pdf"
        sess.export_pdf(pdf_path)

        for sheet_id, expected_sheet_no in targets:
            sheet = sess.project.sheet(sheet_id)
            prefix = str(expected_sheet_no)
            pdf_nums = _pdf_page_tokens(pdf_path, expected_sheet_no - 1)

            # Direct sheet_to_svg / sheet_to_dxf with project (omitting sheet_index)
            seen_svg_sheet_nos.clear()
            svg_direct = sheet_to_svg(sheet, sess.catalog, project=sess.project)
            direct_svg_seen = list(seen_svg_sheet_nos)

            seen_dxf_sheet_nos.clear()
            dxf_direct = tmp_path / f"{slug}_{sheet_id}_direct.dxf"
            sheet_to_dxf(dxf_direct, sheet, sess.catalog, project=sess.project)
            direct_dxf_seen = list(seen_dxf_sheet_nos)

            # Session export (explicit sheet_index)
            seen_svg_sheet_nos.clear()
            svg_sess_path = sess.export_svg(tmp_path / f"{slug}_{sheet_id}_sess.svg", sheet_id=sheet_id)
            sess_svg_seen = list(seen_svg_sheet_nos)

            seen_dxf_sheet_nos.clear()
            dxf_sess_path = sess.export_dxf(tmp_path / f"{slug}_{sheet_id}_sess.dxf", sheet_id=sheet_id)
            sess_dxf_seen = list(seen_dxf_sheet_nos)

            for label, rungs in (
                ("svg_direct", _svg_left_rung_numbers(svg_direct, sheet)),
                ("svg_session", _svg_left_rung_numbers(svg_sess_path.read_text(encoding="utf-8"), sheet)),
                ("dxf_direct", _dxf_left_rung_numbers(dxf_direct, sheet)),
                ("dxf_session", _dxf_left_rung_numbers(dxf_sess_path, sheet)),
            ):
                assert rungs, f"{slug}:{sheet_id}:{label} emitted no left-margin rung numbers"
                assert all(num.startswith(prefix) for num in rungs), (
                    f"{slug}:{sheet_id}:{label} expected sheet-{expected_sheet_no} rungs ({prefix}xx), got {rungs}"
                )
                assert not any(num.startswith("1") for num in rungs), (
                    f"{slug}:{sheet_id}:{label} defaulted to sheet-1 rungs: {rungs}"
                )
                assert set(rungs) <= pdf_nums, (
                    f"{slug}:{sheet_id}:{label} rungs {rungs} missing from PDF page {expected_sheet_no}: {sorted(pdf_nums)}"
                )

            assert direct_svg_seen == [(sheet_id, expected_sheet_no)], (slug, direct_svg_seen)
            assert direct_dxf_seen == [(sheet_id, expected_sheet_no)], (slug, direct_dxf_seen)
            assert sess_svg_seen == [(sheet_id, expected_sheet_no)], (slug, sess_svg_seen)
            assert sess_dxf_seen == [(sheet_id, expected_sheet_no)], (slug, sess_dxf_seen)


# ---------------------------------------------------------------------------
# 3. DXF CAD layer assignment on network and I/O sheets
# ---------------------------------------------------------------------------


def _working_area_entities_on_layer(doc: ezdxf.document.Drawing, sheet, layer: str) -> list[str]:
    """Entities on *layer* that sit strictly inside the sheet's drawable working area."""

    pw, ph = sheet.page.dimensions()
    hits: list[str] = []
    for entity in doc.modelspace():
        if entity.dxf.layer != layer:
            continue
        kind = entity.dxftype()
        if kind == "TEXT":
            ins = (
                entity.dxf.align_point
                if int(getattr(entity.dxf, "halign", 0) or 0)
                else entity.dxf.insert
            )
            x, y = float(ins[0]), float(ins[1])
            if 15.5 < x < pw - 15.5 and 50.0 < y < ph - 15.5:
                hits.append(f"TEXT:{entity.dxf.text!r}@({x:.1f},{y:.1f})")
        elif kind == "LINE":
            ys = (float(entity.dxf.start[1]), float(entity.dxf.end[1]))
            if max(ys) > 50.0:
                hits.append(f"LINE@y={ys}")
        elif kind == "CIRCLE":
            cy = float(entity.dxf.center[1])
            if cy > 50.0:
                hits.append(f"CIRCLE@y={cy:.1f}")
        elif kind == "LWPOLYLINE":
            ys = [float(p[1]) for p in entity.get_points("xy")]
            if ys and max(ys) > 50.0:
                hits.append(f"LWPOLYLINE@ymax={max(ys):.1f}")
    return hits


def test_dxf_network_sheets_assign_proper_cad_layers_without_titleblock_leak(
    tmp_path: Path,
) -> None:
    """Network DXFs route nodes, ports, cables, labels, and SEE refs off TITLEBLOCK."""

    session = Session.open(EX_DOL)
    for sheet_id, expected_nodes, expected_wires in (("ethernet", 3, 2), ("serial", 2, 1)):
        sheet = session.sheet(sheet_id)
        dxf_path = session.export_dxf(tmp_path / f"dol_{sheet_id}.dxf", sheet_id=sheet_id)
        doc = ezdxf.readfile(str(dxf_path))
        assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
        assert doc.audit().errors == []

        msp = list(doc.modelspace())
        by_layer: dict[str, list] = {}
        for entity in msp:
            by_layer.setdefault(entity.dxf.layer, []).append(entity)

        assert _working_area_entities_on_layer(doc, sheet, "TITLEBLOCK") == [], sheet_id
        assert len([e for e in by_layer.get("DEVICES", []) if e.dxftype() == "LWPOLYLINE"]) == expected_nodes
        assert len([e for e in by_layer.get("DEVICES_DETAIL", []) if e.dxftype() == "CIRCLE"]) >= expected_nodes
        assert len([e for e in by_layer.get("WIRES", []) if e.dxftype() == "LWPOLYLINE"]) == expected_wires
        assert all(e.dxftype() == "TEXT" for e in by_layer.get("WIRE_NUMBERS", []))
        assert len(by_layer.get("WIRE_NUMBERS", [])) == expected_wires
        assert all(e.dxftype() == "TEXT" for e in by_layer.get("TEXT", []))
        assert len(by_layer.get("TEXT", [])) >= expected_nodes * 3 + 1
        xref_texts = [e.dxf.text for e in by_layer.get("XREF", []) if e.dxftype() == "TEXT"]
        assert len(xref_texts) == expected_nodes
        assert all(text.startswith("SEE ") for text in xref_texts)


def test_dxf_io_sheets_assign_proper_cad_layers_and_keep_titleblock_clean(
    tmp_path: Path,
) -> None:
    """Hand-drawn and schematic I/O DXFs route cards, wires, buses, dots, and labels cleanly."""

    # 1. Hand-drawn I/O sheet: dol_starter / io
    dol = Session.open(EX_DOL)
    io_sheet = dol.sheet("io")
    dxf_dol = dol.export_dxf(tmp_path / "dol_io.dxf", sheet_id="io")
    doc_dol = ezdxf.readfile(str(dxf_dol))
    assert int(doc_dol.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc_dol.audit().errors == []

    by_layer: dict[str, list] = {}
    for entity in doc_dol.modelspace():
        by_layer.setdefault(entity.dxf.layer, []).append(entity)

    assert _working_area_entities_on_layer(doc_dol, io_sheet, "TITLEBLOCK") == []
    assert len([e for e in by_layer.get("WIRES", []) if e.dxftype() == "LWPOLYLINE"]) >= len(io_sheet.wires)
    assert len([e for e in by_layer.get("WIRES", []) if e.dxftype() == "LINE"]) == 2
    assert len([e for e in by_layer.get("WIRES", []) if e.dxftype() == "CIRCLE"]) >= 1
    assert len(by_layer.get("DEVICES", [])) >= 60
    assert len(by_layer.get("DEVICES_DETAIL", [])) >= 10
    assert all(e.dxftype() == "TEXT" for e in by_layer.get("TEXT", []))
    text_vals = {e.dxf.text for e in by_layer.get("TEXT", [])}
    assert {"A2", "X0", "Y0", "24V", "0V"} <= text_vals
    assert all(e.dxftype() == "TEXT" for e in by_layer.get("WIRE_NUMBERS", []))
    assert len(by_layer.get("WIRE_NUMBERS", [])) >= 4

    # 2. Schematic I/O sheet: 02_vfd_plc / io (both IEC and NEMA)
    s02 = Session.open(EX_02)
    dxf_02 = s02.export_dxf(tmp_path / "02_io.dxf", sheet_id="io")
    doc_02 = ezdxf.readfile(str(dxf_02))
    assert int(doc_02.header["$INSUNITS"]) == int(dxf_units.MM)
    assert doc_02.audit().errors == []
    assert _working_area_entities_on_layer(doc_02, s02.sheet("io"), "TITLEBLOCK") == []
    assert any(e.dxf.layer == "WIRES" for e in doc_02.modelspace())
    assert any(e.dxf.layer == "DEVICES" for e in doc_02.modelspace())
    assert any(e.dxf.layer == "TEXT" for e in doc_02.modelspace())

    # 3. Hand-drawn I/O sheet with an off-page callout puts the callout on XREF without leaking.
    s_custom = Session.create("IO Offpage Layer Check")
    s_custom.add_sheet("io", title="I/O", kind="io")
    io_custom = s_custom.sheet("io")
    io_custom.components.append(
        Component(id="A2", library_id="adc.click.c2_03cpu", x=165.0, y=40.0)
    )
    io_custom.components.append(
        Component(
            id="OP1",
            library_id="iec.connection.offpage",
            x=260.0,
            y=56.0,
            properties={"callout": "TO 2 / 2-B1"},
        )
    )
    dxf_custom = s_custom.export_dxf(tmp_path / "custom_io.dxf", sheet_id="io")
    doc_custom = ezdxf.readfile(str(dxf_custom))
    assert doc_custom.audit().errors == []
    xref_vals = [e.dxf.text for e in doc_custom.modelspace().query("TEXT") if e.dxf.layer == "XREF"]
    assert "TO 2 / 2-B1" in xref_vals
    assert all(e.dxftype() == "TEXT" for e in doc_custom.modelspace() if e.dxf.layer == "XREF")


# ---------------------------------------------------------------------------
# 4. Elimination of white #ffffff phase-run undercoat halos in SVG and DXF
# ---------------------------------------------------------------------------


def _render_svg_mm_crop(
    svg_text: str,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    px_per_mm: float = 16.0,
) -> QImage:
    _qt_app()
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    assert renderer.isValid()
    vb = renderer.viewBoxF()
    w_px = max(1, int(round((x1_mm - x0_mm) * px_per_mm)))
    h_px = max(1, int(round((y1_mm - y0_mm) * px_per_mm)))
    img = QImage(w_px, h_px, QImage.Format.Format_ARGB32)
    img.fill(QColor("#f7f4ea"))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    target = QRectF(
        -x0_mm * px_per_mm,
        -y0_mm * px_per_mm,
        vb.width() * px_per_mm,
        vb.height() * px_per_mm,
    )
    renderer.render(painter, target)
    painter.end()
    return img


def _render_dxf_mm_crop(
    dxf_path: Path,
    page_h: float,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    px_per_mm: float = 16.0,
) -> QImage:
    _qt_app()
    doc = ezdxf.readfile(str(dxf_path))
    scene = QGraphicsScene()
    ctx = RenderContext(doc)
    lw_scale = px_per_mm / (72.0 / 25.4)
    cfg = Configuration(
        background_policy=BackgroundPolicy.CUSTOM,
        custom_bg_color="#f7f4ea",
        color_policy=ColorPolicy.COLOR,
        lineweight_policy=LineweightPolicy.ABSOLUTE,
        min_lineweight=0.15,
        lineweight_scaling=lw_scale,
    )
    backend = PyQtBackend()
    backend.set_scene(scene)
    Frontend(ctx, backend, config=cfg).draw_layout(doc.modelspace(), finalize=True)
    src = QRectF(x0_mm, page_h - y1_mm, x1_mm - x0_mm, y1_mm - y0_mm)
    w_px = max(1, int(round((x1_mm - x0_mm) * px_per_mm)))
    h_px = max(1, int(round((y1_mm - y0_mm) * px_per_mm)))
    img = QImage(w_px, h_px, QImage.Format.Format_ARGB32)
    img.fill(QColor("#f7f4ea"))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    scene.render(
        painter,
        QRectF(0.0, 0.0, float(w_px), float(h_px)),
        src,
        Qt.AspectRatioMode.IgnoreAspectRatio,
    )
    painter.end()
    return img.flipped(Qt.Orientation.Vertical)


def _count_white_halo_pixels(img: QImage) -> int:
    count = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.red() > 249 and c.green() > 246 and c.blue() > 238:
                count += 1
    return count


def test_svg_and_dxf_power_phase_runs_have_no_white_undercoat_halos(tmp_path: Path) -> None:
    """Power-sheet phase runs emit no white #ffffff halo strokes on cream SVG or DXF surfaces."""

    _qt_app()
    for slug, src in (
        ("01_dol", EX_01),
        ("02_vfd", EX_02),
        ("03_booster", EX_03),
        ("dol_starter", EX_DOL),
    ):
        session = Session.open(src)
        svg_path = session.export_svg(tmp_path / f"{slug}_power.svg", sheet_id="power")
        svg_text = svg_path.read_text(encoding="utf-8")
        assert 'stroke="#ffffff"' not in svg_text, f"{slug} power SVG contains white undercoat halo"
        assert 'stroke="#f7f4ea" stroke-width="0.75"' in svg_text, (
            f"{slug} power SVG lost cream surface undercoat masking"
        )

        dxf_path = session.export_dxf(tmp_path / f"{slug}_power.dxf", sheet_id="power")
        doc = ezdxf.readfile(str(dxf_path))
        assert int(doc.header["$INSUNITS"]) == int(dxf_units.MM)
        assert doc.audit().errors == []
        device_polys = [
            e
            for e in doc.modelspace().query("LWPOLYLINE")
            if e.dxf.layer == "DEVICES"
        ]
        white_polys = [e for e in device_polys if getattr(e.dxf, "true_color", None) == 0xFFFFFF]
        cream_polys = [e for e in device_polys if getattr(e.dxf, "true_color", None) == 0xF7F4EA]
        assert white_polys == [], f"{slug} power DXF emitted {len(white_polys)} white undercoat polylines"
        assert cream_polys == [], f"{slug} power DXF emitted {len(cream_polys)} cream undercoat bands"
        # Phase-colored pole polylines (e.g. IEC L1 brown #6b3e23, L3 grey #7f7f7f) remain intact.
        colors = {getattr(e.dxf, "true_color", None) for e in device_polys}
        assert 0x6B3E23 in colors, f"{slug} power DXF missing L1 phase pole strokes"
        assert 0x7F7F7F in colors, f"{slug} power DXF missing L3 phase pole strokes"

    # Visual pixel check on 01_dol power Q1/F1 poles in both SVG and DXF on cream #f7f4ea.
    s01 = Session.open(EX_01)
    _pw, page_h = s01.sheet("power").page.dimensions()
    svg_01 = (tmp_path / "01_dol_power.svg").read_text(encoding="utf-8")
    dxf_01 = tmp_path / "01_dol_power.dxf"
    for comp_name, box in (("Q1", (40.0, 18.0, 80.0, 78.0)), ("F1", (40.0, 152.0, 80.0, 206.0))):
        svg_img = _render_svg_mm_crop(svg_01, *box, px_per_mm=12.0)
        dxf_img = _render_dxf_mm_crop(dxf_01, page_h, *box, px_per_mm=12.0)
        assert _count_white_halo_pixels(svg_img) == 0, f"01_dol {comp_name} SVG still shows white halo pixels"
        assert _count_white_halo_pixels(dxf_img) == 0, f"01_dol {comp_name} DXF still shows white halo pixels"

    assert SvgPainter().paper_color() == "#f7f4ea"
    assert DxfPainter(ezdxf.new("R2010")).paper_color() is None
    probe_img = QImage(4, 4, QImage.Format.Format_ARGB32)
    qp = QPainter(probe_img)
    try:
        assert QtPainter(qp, print_paper=True).paper_color() == "#ffffff"
    finally:
        qp.end()
