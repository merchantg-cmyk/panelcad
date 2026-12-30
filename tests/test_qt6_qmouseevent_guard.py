"""Regression and AST guardrail tests for Qt6 QMouseEvent deprecation cleanup."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import warnings

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QGraphicsView

from panelcad import Session
from panelcad.gui.canvas import ComponentItem
from panelcad.gui.main_window import MainWindow

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "panelcad"


@dataclass(frozen=True)
class QMouseEventCall:
    path: str
    lineno: int
    nargs: int
    deprecated: bool


def _is_mouse_button_expr(expr: ast.expr) -> bool:
    parts: list[str] = []
    cur: ast.expr | None = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return "MouseButton" in parts


def _is_deprecated_qmouseevent_call(node: ast.Call) -> bool:
    kw_names = {kw.arg for kw in node.keywords if kw.arg is not None}
    if "globalPos" in kw_names or "globalPosition" in kw_names:
        return False
    if any(isinstance(arg, ast.Starred) for arg in node.args):
        return True
    non_device_kw = [kw for kw in node.keywords if kw.arg is not None and kw.arg != "device"]
    total_non_device = len(node.args) + len(non_device_kw)
    if total_non_device == 5:
        return True
    if len(node.args) == 6 and not non_device_kw and _is_mouse_button_expr(node.args[2]):
        return True
    return False


class _QMouseEventVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.calls: list[QMouseEventCall] = []
        self._aliases: list[set[str]] = [{"QMouseEvent"}]

    def _is_qmouseevent_name(self, name: str) -> bool:
        return any(name in scope for scope in reversed(self._aliases))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name == "QMouseEvent":
                self._aliases[-1].add(alias.asname or alias.name)
        self.generic_visit(node)

    def _visit_scoped(self, node: ast.AST) -> None:
        self._aliases.append(set())
        try:
            self.generic_visit(node)
        finally:
            self._aliases.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scoped(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        matched = False
        if isinstance(func, ast.Name) and self._is_qmouseevent_name(func.id):
            matched = True
        elif isinstance(func, ast.Attribute) and func.attr == "QMouseEvent":
            matched = True
        if matched:
            self.calls.append(
                QMouseEventCall(
                    path=self.rel_path,
                    lineno=int(node.lineno),
                    nargs=len(node.args),
                    deprecated=_is_deprecated_qmouseevent_call(node),
                )
            )
        self.generic_visit(node)


def _scan_source(source: str, rel_path: str = "<memory>") -> list[QMouseEventCall]:
    tree = ast.parse(source, filename=rel_path)
    visitor = _QMouseEventVisitor(rel_path)
    visitor.visit(tree)
    return visitor.calls


_CapturedPress = tuple[
    QPointF,
    QPointF,
    Qt.MouseButton,
    Qt.MouseButton,
    Qt.KeyboardModifier,
]


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _viewport_mouse_event(
    canvas: QGraphicsView,
    kind: QMouseEvent.Type,
    local_pos: QPointF,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    viewport = canvas.viewport()
    global_pos = QPointF(viewport.mapToGlobal(local_pos))
    return QMouseEvent(kind, local_pos, global_pos, button, buttons, modifiers)


def test_empty_select_drag_synthetic_press_has_no_deprecation_and_uses_viewport_global_pos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    session = Session.create("EmptyDragGuard")
    session.place("iec.operators.pb_no", ref="S1", x=80.0, y=80.0)
    window = MainWindow(session)
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    try:
        canvas = window.canvas
        canvas.set_place_mode("iec.operators.pb_no")
        item = next(
            i
            for i in canvas.scene.items()
            if isinstance(i, ComponentItem) and i.component_id == "S1"
        )
        rect = item.sceneBoundingRect()
        start_scene = QPointF(rect.left() - 25.0, rect.top() - 25.0)
        end_scene = QPointF(rect.right() + 25.0, rect.bottom() + 25.0)
        start_pos = QPointF(canvas.mapFromScene(start_scene)) + QPointF(0.25, 0.75)
        end_pos = QPointF(canvas.mapFromScene(end_scene)) + QPointF(0.5, 0.25)
        assert (end_pos - start_pos).manhattanLength() >= 8.0
        assert not canvas._in_title_block(canvas.mapToScene(start_pos.toPoint()))

        captured: list[_CapturedPress] = []
        orig_press = QGraphicsView.mousePressEvent

        def spy_press(view: QGraphicsView, ev: QMouseEvent) -> None:
            if view is canvas:
                captured.append(
                    (
                        QPointF(ev.position()),
                        QPointF(ev.globalPosition()),
                        ev.button(),
                        ev.buttons(),
                        ev.modifiers(),
                    )
                )
            orig_press(view, ev)

        monkeypatch.setattr(QGraphicsView, "mousePressEvent", spy_press)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            canvas.mousePressEvent(
                _viewport_mouse_event(
                    canvas,
                    QMouseEvent.Type.MouseButtonPress,
                    start_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            assert captured == []
            canvas.mouseMoveEvent(
                _viewport_mouse_event(
                    canvas,
                    QMouseEvent.Type.MouseMove,
                    end_pos,
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            assert len(captured) == 1
            canvas.mouseReleaseEvent(
                _viewport_mouse_event(
                    canvas,
                    QMouseEvent.Type.MouseButtonRelease,
                    end_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            app.processEvents()

        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert dep_warnings == []

        pos, global_pos, button, buttons, modifiers = captured[0]
        expected_global = QPointF(canvas.viewport().mapToGlobal(start_pos))
        assert pos == start_pos
        assert global_pos == expected_global
        if canvas.viewport().pos() != QPoint(0, 0):
            assert global_pos != QPointF(canvas.mapToGlobal(start_pos))
        assert button == Qt.MouseButton.LeftButton
        assert buttons == Qt.MouseButton.LeftButton
        assert modifiers == Qt.KeyboardModifier.NoModifier

        assert canvas.mode == "select"
        assert canvas.place_library_id is None
        assert item.isSelected()
        assert [c.id for c in session.sheet().components] == ["S1"]
    finally:
        window.close()
        app.processEvents()


def test_empty_click_release_synthetic_press_has_no_deprecation_and_uses_viewport_global_pos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    session = Session.create("EmptyClickGuard")
    session.place("iec.operators.pb_no", ref="S1", x=80.0, y=80.0)
    window = MainWindow(session)
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    try:
        canvas = window.canvas
        item = next(
            i
            for i in canvas.scene.items()
            if isinstance(i, ComponentItem) and i.component_id == "S1"
        )
        item.setSelected(True)
        assert item.isSelected()

        rect = item.sceneBoundingRect()
        empty_scene = QPointF(rect.right() + 45.0, rect.top())
        click_pos = QPointF(canvas.mapFromScene(empty_scene)) + QPointF(0.375, 0.625)
        assert not canvas._in_title_block(canvas.mapToScene(click_pos.toPoint()))

        captured: list[_CapturedPress] = []
        orig_press = QGraphicsView.mousePressEvent

        def spy_press(view: QGraphicsView, ev: QMouseEvent) -> None:
            if view is canvas:
                captured.append(
                    (
                        QPointF(ev.position()),
                        QPointF(ev.globalPosition()),
                        ev.button(),
                        ev.buttons(),
                        ev.modifiers(),
                    )
                )
            orig_press(view, ev)

        monkeypatch.setattr(QGraphicsView, "mousePressEvent", spy_press)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            canvas.mousePressEvent(
                _viewport_mouse_event(
                    canvas,
                    QMouseEvent.Type.MouseButtonPress,
                    click_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            assert captured == []
            canvas.mouseReleaseEvent(
                _viewport_mouse_event(
                    canvas,
                    QMouseEvent.Type.MouseButtonRelease,
                    click_pos,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            app.processEvents()

        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert dep_warnings == []

        assert len(captured) == 1
        pos, global_pos, button, buttons, modifiers = captured[0]
        expected_global = QPointF(canvas.viewport().mapToGlobal(click_pos))
        assert pos == click_pos
        assert global_pos == expected_global
        if canvas.viewport().pos() != QPoint(0, 0):
            assert global_pos != QPointF(canvas.mapToGlobal(click_pos))
        assert button == Qt.MouseButton.LeftButton
        assert buttons == Qt.MouseButton.LeftButton
        assert modifiers == Qt.KeyboardModifier.NoModifier

        assert not item.isSelected()
    finally:
        window.close()
        app.processEvents()


def test_src_panelcad_forbids_deprecated_five_arg_qmouseevent() -> None:
    all_calls: list[QMouseEventCall] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        all_calls.extend(_scan_source(source, rel))

    canvas_calls = [c for c in all_calls if c.path == "src/panelcad/gui/canvas.py"]
    assert len(canvas_calls) >= 2

    deprecated = [c for c in all_calls if c.deprecated]
    assert deprecated == [], (
        "Deprecated Qt6 5-arg QMouseEvent calls found in src/panelcad: "
        + ", ".join(f"{c.path}:{c.lineno} ({c.nargs} args)" for c in deprecated)
    )


def test_ast_guard_detects_deprecated_qmouseevent_variants() -> None:
    bad_source = """
from PySide6.QtGui import QMouseEvent as ME
import PySide6.QtGui as QtGui

def f(t, p, g, b, bs, m, dev):
    QMouseEvent(t, p, b, bs, m)
    QtGui.QMouseEvent(t, p, b, bs, m)
    ME(t, p, b, bs, m)
    QMouseEvent(t, p, b, bs, m, device=dev)
    QMouseEvent(t, p, Qt.MouseButton.LeftButton, bs, m, dev)
"""
    good_source = """
def g(t, p, s, gp, b, bs, m):
    QMouseEvent(t, p, gp, b, bs, m)
    QMouseEvent(t, p, s, gp, b, bs, m)
"""
    bad_calls = _scan_source(bad_source, "bad.py")
    assert len(bad_calls) == 5
    assert all(c.deprecated for c in bad_calls)

    good_calls = _scan_source(good_source, "good.py")
    assert len(good_calls) == 2
    assert all(not c.deprecated for c in good_calls)
