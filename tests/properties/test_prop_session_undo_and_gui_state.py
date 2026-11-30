"""Hypothesis property tests for session undo, GUI state, memory/caches, I/O safety, and diagnostics.

Covers BUG-075 through BUG-085 from the PanelCAD bug catalog.
"""

from __future__ import annotations

import gc
import hashlib
import inspect
import json
import os
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pypdf import PdfReader
from typer.testing import CliRunner

from panelcad.api.session import LayoutNotReadyError, Session
from panelcad.core.geometry import Point
from panelcad.core.models import Enclosure, Rail, WireTray
from panelcad.core.primitives import Primitive
from panelcad.core.troubleshoot import (
    citation_errors,
    likely_causes,
    prose_violations,
)
from panelcad.diag.crash import (
    RECOVERY_KEEP_DAYS,
    RECOVERY_KEEP_NEWEST,
    UncleanExit,
    abandon_session,
    acknowledge_unclean,
    begin_session,
    current_lock_path,
    mark_clean_exit,
    prune_recovery_files,
)
from panelcad.diag.log import configure_logging, reset_logging
from panelcad.diag.paths import recovery_dir
from panelcad.diag.redact import redact_text
from panelcad.diag.report import ReportRequest, create_bug_report
from panelcad.diag.settings import BugSettings
from panelcad.io.exchange import _sha256, _unlink_package_file
from panelcad.io.share import (
    BACKUP_KEEP,
    ProjectChanged,
    prune_backups,
)
from panelcad.render.label_avoid import (
    clear_resolved_labels,
    label_cache_stats,
    resolve_labels,
)
from panelcad.render.page import fit_sheet_to_rect
from panelcad.render.pdf import atomic_pdf_path
from panelcad.render.print_package import plan_print_package, project_description
from panelcad.render.sheet import iter_wire_points
from panelcad.render.wiring import wire_ends
from panelcad.theme import (
    RECENT_LIMIT,
    clear_recent_projects,
    recent_projects,
    remember_project,
)
from tests.properties.strategies import NON_FINITE_FLOATS

_PYTHON_NON_FINITE = st.sampled_from([float("nan"), float("inf"), float("-inf"), "nan", "inf", "-inf"])

_ROOT = Path(__file__).resolve().parents[2]
_SEAL = _ROOT / "examples" / "xref_nema_seal_in.pcad.yaml"
_DOL = _ROOT / "examples" / "dol_starter.pcad.yaml"


def _qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _flush_qt(app) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    for _ in range(3):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))


def _close_widget(app, widget: Any) -> None:
    if widget is None:
        return
    try:
        runner = getattr(widget, "_check_runner", None)
        if runner is not None:
            runner.stop()
    except Exception:  # noqa: BLE001
        pass
    try:
        release = getattr(widget, "release_scenes", None)
        if callable(release):
            release()
    except Exception:  # noqa: BLE001
        pass
    try:
        widget.close()
    except RuntimeError:
        pass
    try:
        widget.deleteLater()
    except RuntimeError:
        pass
    _flush_qt(app)


@contextmanager
def _temp_env(overrides: dict[str, str | None]):
    saved: dict[str, str | None] = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _assert_orthogonal(pts: list[Point], tol: float = 0.25) -> None:
    assert len(pts) >= 2
    for a, b in zip(pts, pts[1:]):
        assert abs(a.x - b.x) <= tol or abs(a.y - b.y) <= tol, (a, b)


# ---------------------------------------------------------------------------
# BUG-075: Wire corner/segment drag & layout items BSP bounds / prepareGeometryChange
# ---------------------------------------------------------------------------


@settings(max_examples=5)
@given(
    enc_x=st.floats(min_value=10.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    enc_y=st.floats(min_value=10.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    enc_w=st.floats(min_value=150.0, max_value=350.0, allow_nan=False, allow_infinity=False),
    enc_h=st.floats(min_value=150.0, max_value=350.0, allow_nan=False, allow_infinity=False),
    new_w=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    new_h=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    tray_len=st.floats(min_value=60.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    rail_len=st.floats(min_value=60.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    zoom_scale=st.floats(min_value=1.8, max_value=5.0, allow_nan=False, allow_infinity=False),
)
def test_prop_wire_drag_and_layout_items_preserve_bsp_bounds(
    enc_x: float,
    enc_y: float,
    enc_w: float,
    enc_h: float,
    new_w: float,
    new_h: float,
    tray_len: float,
    rail_len: float,
    zoom_scale: float,
) -> None:
    """BUG-075 (8036e9b, 2aecc45, b365c13, 43b242a, PR #9, test_wire_drag_crash.py):
    EnclosureItem, TrayItem, RailItem, WireItem, and WireHandleItem cache boundingRect()
    and invoke prepareGeometryChange() BEFORE mutating bounds so QGraphicsScene BSP stays intact.
    """
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QGraphicsScene

    from panelcad.gui.canvas import (
        EnclosureItem,
        RailItem,
        SchematicView,
        TrayItem,
        WireHandleItem,
        WireItem,
    )

    app = _qt_app()

    # Part A: Layout items cache boundingRect() and call prepareGeometryChange() before mutating.
    scene = QGraphicsScene(0, 0, 600, 600)
    enc = Enclosure(
        x=round(enc_x, 1),
        y=round(enc_y, 1),
        width_mm=round(enc_w, 1),
        height_mm=round(enc_h, 1),
        depth_mm=150.0,
    )
    tray = WireTray(id="D1", x=25.0, y=35.0, length_mm=180.0, width_mm=25.0, orientation="h")
    rail = Rail(id="R1", x=30.0, y=120.0, length_mm=170.0, height_mm=35.0)

    enc_item = EnclosureItem(enc)
    tray_item = TrayItem(tray, mm_scale=1.0)
    rail_item = RailItem(rail, mm_scale=1.0)
    for item in (enc_item, tray_item, rail_item):
        scene.addItem(item)
    _ = scene.items(QRectF(0, 0, 600, 600))

    enc_before = enc_item.boundingRect()
    tray_before = tray_item.boundingRect()
    rail_before = rail_item.boundingRect()

    enc.x = round(enc_x + 15.0, 1)
    enc.width_mm = round(new_w, 1)
    enc.height_mm = round(new_h, 1)
    tray.orientation = "v"
    tray.length_mm = round(tray_len, 1)
    rail.y = 155.0
    rail.length_mm = round(rail_len, 1)
    rail.height_mm = 20.0

    assert enc_item.boundingRect() == enc_before
    assert tray_item.boundingRect() == tray_before
    assert rail_item.boundingRect() == rail_before

    for item, before in ((enc_item, enc_before), (tray_item, tray_before), (rail_item, rail_before)):
        events: list[QRectF] = []
        orig_pgc = item.prepareGeometryChange

        def spy_pgc(it=item, orig=orig_pgc, ev=events) -> None:
            ev.append(it.boundingRect())
            orig()

        item.prepareGeometryChange = spy_pgc  # type: ignore[method-assign]
        item.sync_geometry()
        assert events == [before]
        assert item.boundingRect() != before
        item.sync_geometry()
        assert len(events) == 1

    for item in (enc_item, tray_item, rail_item):
        scene.removeItem(item)
    del enc_item, tray_item, rail_item
    gc.collect()
    assert scene.items(QRectF(0, 0, 600, 600)) == []

    # Part B: WireItem / WireHandleItem bounds + zoom + corner drag preserve BSP tree & connectivity.
    session = Session.create("PropBSP")
    session.set_title_block(drawing_style="ladder", rails="L1/L2")
    session.place("nema.operators.pb_no", ref="PB1", x=60.0, y=70.0)
    session.place("nema.contactors.coil", ref="M1", x=180.0, y=70.0)
    w = session.wire("PB1.4", "M1.A1", number="101")
    session.set_wire_route(w.id, [Point(x=110.0, y=94.0), Point(x=110.0, y=114.0), Point(x=160.0, y=114.0)])

    view = SchematicView(session)
    try:
        view.resize(900, 520)
        view.show()
        view.fit_page()
        app.processEvents()
        view.select_ref(w.id)
        app.processEvents()

        wi = next(i for i in view.scene.items() if isinstance(i, WireItem) and i.wire_id == w.id)
        handles = [i for i in view.scene.items() if isinstance(i, WireHandleItem) and i.wire_id == w.id]
        assert handles

        br_wire_before = wi.boundingRect()
        br_handle_before = handles[0].boundingRect()

        # Raw view transform change must not mutate cached boundingRect() before prepareGeometryChange().
        view.scale(zoom_scale, zoom_scale)
        assert wi.boundingRect() == br_wire_before
        assert handles[0].boundingRect() == br_handle_before

        pgc_events: list[QRectF] = []
        orig_wi_pgc = wi.prepareGeometryChange

        def spy_wi_pgc() -> None:
            pgc_events.append(wi.boundingRect())
            orig_wi_pgc()

        wi.prepareGeometryChange = spy_wi_pgc  # type: ignore[method-assign]
        view._refresh_wire_hit_geometry()
        assert pgc_events == [br_wire_before]
        assert wi.boundingRect() != br_wire_before

        # Zoom out, index BSP, zoom in, drag corner with real mouse, verify connectivity & BSP.
        view.fit_page()
        for _ in range(2):
            view.zoom_by(0.8)
        app.processEvents()
        _ = view.scene.items(QRectF(0, 0, 420, 297))
        view.select_ref(w.id)
        app.processEvents()
        for _ in range(5):
            view.zoom_by(1.2)
        corners = [
            i
            for i in view.scene.items()
            if isinstance(i, WireHandleItem) and i.wire_id == w.id and i.kind == "corner"
        ]
        assert corners
        c = corners[0]
        view.centerOn(c.pos())
        app.processEvents()
        p0 = view.mapFromScene(c.pos())
        p1 = view.mapFromScene(QPointF(c.pos().x() + 5.0, c.pos().y() + 5.0))
        if view.viewport().rect().contains(p0) and view.viewport().rect().contains(p1):
            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p0)
            QTest.mouseMove(view.viewport(), p1)
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p1)
            gc.collect()
            app.processEvents()
        _ = view.scene.items(QRectF(0, 0, 420, 297))
        live_w = session.find_wire(wire_id=w.id)
        assert (live_w.frm, live_w.to) == ("PB1.4", "M1.A1")
        ax, ay, _, bx, by, _ = wire_ends(session.sheet(), session.catalog, live_w, session.project)
        pts = iter_wire_points(session.sheet(), session.catalog, live_w, project=session.project)
        _assert_orthogonal(pts)
        assert abs(pts[0].x - ax) <= 0.25 and abs(pts[0].y - ay) <= 0.25
        assert abs(pts[-1].x - bx) <= 0.25 and abs(pts[-1].y - by) <= 0.25
    finally:
        _close_widget(app, view)


# ---------------------------------------------------------------------------
# BUG-076: Worker thread font fallback, GC pause nesting, and LiveCheckRunner recovery
# ---------------------------------------------------------------------------


@settings(max_examples=5)
@given(
    text=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -/", min_size=0, max_size=24),
    size_mm=st.floats(min_value=0.3, max_value=8.0, allow_nan=False, allow_infinity=False),
    bold=st.booleans(),
    initial_gc_on=st.booleans(),
    ops=st.lists(st.sampled_from(["acq_a", "acq_b", "rel_a", "rel_b"]), min_size=1, max_size=10),
    bad_style=st.text(alphabet="abcdefghijklmnopqrstuvwxyz-", min_size=3, max_size=12).filter(
        lambda s: s not in {"ladder", "iec", "single_line", "power", "elementary"}
    ),
)
def test_prop_worker_thread_font_fallback_gc_pause_and_error_recovery(
    text: str,
    size_mm: float,
    bold: bool,
    initial_gc_on: bool,
    ops: list[str],
    bad_style: str,
) -> None:
    """BUG-076 (8036e9b, 26f0ad0, PR #9, test_wire_drag_crash.py, test_check_thread_gc.py,
    test_check_worker_errors.py): Off-GUI-thread text_advance_mm avoids QFontMetricsF,
    _GuiThreadGcPause nests/restores GC state, and LiveCheckRunner recovers from worker errors.
    """
    import panelcad.render.qt_painter as qt_painter
    from panelcad.core.ink import TEXT_ADVANCE
    from panelcad.gui import problems

    app = _qt_app()

    # 1. Off-GUI-thread text_advance_mm must not construct QFontMetricsF.
    orig_fm = qt_painter.QFontMetricsF
    qt_calls: list[str] = []

    class _ForbiddenFM:
        def __init__(self, *_args, **_kwargs) -> None:
            qt_calls.append(threading.current_thread().name)
            raise AssertionError("QFontMetricsF must not be called off GUI thread")

    worker_out: list[float] = []
    worker_err: list[BaseException] = []

    def _run_font() -> None:
        try:
            worker_out.append(qt_painter.text_advance_mm(text, size_mm, bold=bold))
        except BaseException as exc:  # noqa: BLE001
            worker_err.append(exc)

    qt_painter.QFontMetricsF = _ForbiddenFM  # type: ignore[misc]
    try:
        t = threading.Thread(target=_run_font, name="prop-font-worker")
        t.start()
        t.join(timeout=10.0)
        assert not t.is_alive()
    finally:
        qt_painter.QFontMetricsF = orig_fm  # type: ignore[misc]

    assert not worker_err
    assert not qt_calls
    expected = (
        0.0
        if not text
        else float(len(text)) * max(0.9, float(size_mm)) * (TEXT_ADVANCE * (1.06 if bold else 1.0))
    )
    assert worker_out == [pytest.approx(expected)]

    # 2. _GuiThreadGcPause nesting restores initial GC enabled/disabled state.
    problems._GuiThreadGcPause.depth = 0
    if initial_gc_on:
        gc.enable()
    else:
        gc.disable()
    try:
        a = problems._GuiThreadGcPause()
        b = problems._GuiThreadGcPause()
        for op in ops:
            if op == "acq_a":
                a.acquire()
            elif op == "acq_b":
                b.acquire()
            elif op == "rel_a":
                a.release()
            elif op == "rel_b":
                b.release()
            if problems._GuiThreadGcPause.depth > 0:
                assert not gc.isenabled()
        a.release()
        b.release()
        assert problems._GuiThreadGcPause.depth == 0
        assert gc.isenabled() is initial_gc_on
    finally:
        problems._GuiThreadGcPause.depth = 0
        gc.disable()

    # 3. LiveCheckRunner uses a snapshot copy, clears _busy/_gc_pause on worker error, and recovers.
    session = Session.create("RunnerRecovery")
    session.sheet().drawing_style = bad_style  # type: ignore[assignment]
    runner = problems.LiveCheckRunner(session)
    got_rows: list[object] = []
    runner.rows_ready.connect(lambda rows: got_rows.append(rows))
    try:
        runner.run_now()
        assert runner._worker is not None
        assert runner._worker._payload is not session.project
        deadline = time.monotonic() + 10.0
        while runner._busy or runner._gc_pause is not None:
            assert time.monotonic() < deadline
            app.processEvents()
            time.sleep(0.01)

        session.sheet().drawing_style = "ladder"
        runner.run_now()
        deadline = time.monotonic() + 10.0
        while not got_rows or runner._gc_pause is not None:
            assert time.monotonic() < deadline
            app.processEvents()
            time.sleep(0.01)
        assert not runner._busy
    finally:
        runner.stop()
        runner.deleteLater()
        _flush_qt(app)


# ---------------------------------------------------------------------------
# BUG-077: Undo atomicity across drag cancel, scale commit, toolbar, and clean reload
# ---------------------------------------------------------------------------


@settings(max_examples=4)
@given(
    cancel_mode=st.sampled_from(["escape", "sheet_switch", "focus_out"]),
    scale_factor=st.floats(min_value=0.5, max_value=3.0, allow_nan=False, allow_infinity=False).filter(
        lambda v: abs(v - 1.0) > 0.1
    ),
    company=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 ", min_size=1, max_size=14).filter(
        lambda s: s.strip() != ""
    ),
)
def test_prop_undo_atomicity_drag_cancel_and_reload_empty(
    cancel_mode: str,
    scale_factor: float,
    company: str,
) -> None:
    """BUG-077 (7986f5a, d1bf2c6, test_gui_undo_paths.py, test_undo_toolbar.py):
    Escape/sheet-switch/focus-out mid-drag closes the open undo command so later edits push,
    scale commits drop wire routes inside one undo step, toolbar Undo stays in sync,
    and reopening a saved drawing starts with an empty undo/redo stack.
    """
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent

    from panelcad.gui.canvas import ComponentItem
    from panelcad.gui.main_window import MainWindow

    app = _qt_app()

    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "undo_reopen.pcad.yaml"
        seed = Session.create("UndoAtom")
        seed.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0)
        seed.place("iec.contactors.coil", ref="K1", x=120.0, y=40.0)
        w = seed.wire("S1.14", "K1.A1")
        seed.sheet().wires[0].points = [Point(x=80.0, y=20.0), Point(x=100.0, y=20.0)]
        seed.add_sheet("second", make_active=False)
        seed.save(path)

        session = Session.open(path)
        assert session._undo == []
        assert session._redo == []

        win = MainWindow(session)
        try:
            win.resize(1200, 800)
            win.show()
            app.processEvents()
            assert not win._undo_action.isEnabled()

            canvas = win.canvas
            item = next(
                i for i in canvas.scene.items() if isinstance(i, ComponentItem) and i.component_id == "S1"
            )
            center_view = QPointF(canvas.mapFromScene(item.sceneBoundingRect().center()))
            canvas.mousePressEvent(
                QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress,
                    center_view,
                    canvas.viewport().mapToGlobal(center_view),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            assert session.command_open()
            assert canvas._gesture_edit

            if cancel_mode == "escape":
                canvas.keyPressEvent(
                    QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
                )
            elif cancel_mode == "sheet_switch":
                win._switch_sheet("second")
            else:
                canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
            app.processEvents()

            assert session._history_lock == 0
            assert not session.command_open()
            assert not canvas._gesture_edit
            assert session._undo == []
            assert not win._undo_action.isEnabled()

            if cancel_mode == "sheet_switch":
                win._switch_sheet(session.project.sheets[0].id)
                app.processEvents()

            # Later edit must push normally and enable toolbar Undo.
            depth = len(session._undo)
            session.set_title_block(company=company)
            assert len(session._undo) == depth + 1
            assert win._undo_action.isEnabled()

            # Scale commit drops wire routes inside the same single undo step.
            item = next(
                i for i in canvas.scene.items() if isinstance(i, ComponentItem) and i.component_id == "S1"
            )
            before_scale = session.sheet().component("S1").scale
            before_pts = [(p.x, p.y) for p in session.find_wire(wire_id=w.id).points]
            item.apply_scale(scale_factor)
            assert [(p.x, p.y) for p in session.find_wire(wire_id=w.id).points] == before_pts
            assert len(session._undo) == depth + 1
            item.commit_scale()
            assert len(session._undo) == depth + 2
            assert session.find_wire(wire_id=w.id).points == []

            win._undo_action.trigger()
            app.processEvents()
            assert session.sheet().component("S1").scale == before_scale
            assert [(p.x, p.y) for p in session.find_wire(wire_id=w.id).points] == before_pts
        finally:
            _close_widget(app, win)


# ---------------------------------------------------------------------------
# BUG-078: Plain off-grid click and invalid NaN/Inf edits produce 0 undo steps
# ---------------------------------------------------------------------------


@settings(max_examples=4)
@given(
    x=st.floats(min_value=35.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    y=st.floats(min_value=45.0, max_value=110.0, allow_nan=False, allow_infinity=False),
    sheet_kind=st.sampled_from(["schematic", "layout"]),
    bad_float=_PYTHON_NON_FINITE,
    yaml_bad_float=NON_FINITE_FLOATS,
)
def test_prop_noop_click_and_invalid_edits_produce_zero_undo_steps(
    x: float,
    y: float,
    sheet_kind: str,
    bad_float: Any,
    yaml_bad_float: Any,
) -> None:
    """BUG-078 (CHANGELOG 0.5.8, test_offgrid_click.py, test_undo_steps.py):
    Plain clicking an off-grid component never snaps it or pushes an undo step;
    invalid NaN/Inf edits and no-op edits push 0 undo steps and leave state intact.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from panelcad.core.models import Component
    from panelcad.gui.canvas import ComponentItem
    from panelcad.gui.main_window import MainWindow

    # Ensure strictly off-grid coordinates (not a multiple of 2.5 mm).
    off_x = round(x, 1) + 0.37
    off_y = round(y, 1) + 0.37

    app = _qt_app()
    session = Session.create("NoopInvalid")
    if sheet_kind == "layout":
        session.add_sheet("panel", kind="panel_layout")
        session.set_active_sheet("panel")
        session.sheet().components.append(
            Component(id="A1", library_id="iec.breakers.mcb_1p_16a", x=off_x, y=off_y)
        )
    else:
        session.place("iec.operators.pb_no", ref="A1", x=off_x, y=off_y, snap=False)
    session.set_title_block(company="Shop")
    session._undo.clear()
    session._undo_tip = None

    win = MainWindow(session)
    try:
        win.resize(1100, 750)
        win.show()
        app.processEvents()
        canvas = win.canvas
        before_dump = session.project.model_dump(mode="python")

        # 1. Plain click on off-grid part must not snap or push undo.
        item = next(
            i for i in canvas.scene.items() if isinstance(i, ComponentItem) and i.component_id == "A1"
        )
        at = canvas.mapFromScene(item.sceneBoundingRect().center())
        QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)
        QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)
        app.processEvents()

        assert not session.command_open()
        assert session._undo == []
        assert session._redo == []
        comp = session.sheet().component("A1")
        assert (comp.x, comp.y) == (off_x, off_y)
        assert session.project.model_dump(mode="python") == before_dump

        # 2. Invalid NaN/Inf edits must reject and add 0 undo steps.
        with pytest.raises(ValueError):
            session.set_control_voltage(yaml_bad_float)
        assert session._undo == []
        assert session.project.model_dump(mode="python") == before_dump

        with pytest.raises(LayoutNotReadyError):
            session.set_component_properties("A1", {"width_mm": bad_float})
        assert session._undo == []
        assert session.project.model_dump(mode="python") == before_dump

        with pytest.raises(LayoutNotReadyError):
            session.place("iec.operators.pb_no", ref="BAD1", x=60.0, y=60.0, properties={"width_mm": bad_float})
        assert session._undo == []
        assert session.project.model_dump(mode="python") == before_dump

        # 3. No-op edits must push 0 undo steps.
        session.set_title_block(company="Shop")
        session.set_component_properties("A1", {})
        session.set_active_sheet(session.active_sheet_id)
        assert session._undo == []
    finally:
        _close_widget(app, win)


# ---------------------------------------------------------------------------
# BUG-079: Multi-sheet sync_positions, LRU caches, MainWindow free, route cache invalidation
# ---------------------------------------------------------------------------


@settings(max_examples=4)
@given(
    dx=st.floats(min_value=5.0, max_value=45.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=5.0, max_value=45.0, allow_nan=False, allow_infinity=False),
    pin_dy=st.floats(min_value=2.0, max_value=8.0, allow_nan=False, allow_infinity=False),
)
def test_prop_sheet_position_sync_lru_cache_invalidation_and_window_free(
    dx: float,
    dy: float,
    pin_dy: float,
) -> None:
    """BUG-079 (69e00f1, 6ecb594, 95e8222, test_canvas_position_sync.py, test_draw_memory.py,
    test_window_leak.py, test_sheet_route_cache.py): Multi-sheet sync_positions respects item sheet_id,
    pixmap LRU enforces byte cap, MainWindow closes without leaks, and resolve_labels invalidates on
    model edits/renames/library pin changes.
    """
    import shiboken6
    from PIL import Image

    from panelcad import theme
    from panelcad.gui import guidance
    from panelcad.gui.canvas import ComponentItem
    from panelcad.gui.main_window import MainWindow
    from panelcad.render.images import cached_qimage, clear_image_cache, image_cache_bytes

    app = _qt_app()
    dx = round(dx, 1)
    dy = round(dy, 1)
    pin_dy = round(pin_dy, 1)

    # 1. Multi-sheet sync_positions must not clobber model moves or other sheets sharing the same ref.
    session = Session.create("SyncProp")
    session.place("iec.contactors.ac3_9a", ref="M1", x=40.0, y=40.0)
    session.add_sheet("control", title="Control")
    session.place("iec.contactors.coil", ref="M1", x=80.0, y=60.0, sheet_id="control")
    session.set_active_sheet("main")

    def _live_windows() -> int:
        return sum(1 for obj in gc.get_objects() if issubclass(type(obj), MainWindow) and shiboken6.isValid(obj))

    before_wins = _live_windows()
    win = MainWindow(session)
    try:
        win._ai_timer.stop()
        win.resize(1100, 750)
        win.show()
        app.processEvents()

        listeners_baseline = len(theme._listeners)
        fixes_baseline = len(guidance._FIXES)

        # Model move on main + active sheet switched in model before canvas sync.
        session.move("M1", 40.0 + dx, 40.0 + dy, sheet_id="main", snap=False)
        session.set_active_sheet("control")
        win.canvas.sync_positions()
        assert (session.sheet("main").component("M1").x, session.sheet("main").component("M1").y) == pytest.approx(
            (40.0 + dx, 40.0 + dy)
        )
        assert (session.sheet("control").component("M1").x, session.sheet("control").component("M1").y) == pytest.approx(
            (80.0, 60.0)
        )
    finally:
        _close_widget(app, win)
        del win
        gc.collect()

    assert _live_windows() == before_wins
    assert len(theme._listeners) <= listeners_baseline
    assert len(guidance._FIXES) <= fixes_baseline

    # 2. Pixmap LRU cache obeys byte cap.
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        with _temp_env({"PANELCAD_PIXMAP_BYTES": str(8 * 1024 * 1024)}):
            clear_image_cache()
            first = tmp / "a.png"
            Image.new("RGB", (20, 20), (10, 20, 30)).save(first)
            cached_qimage(first)
            weight = image_cache_bytes()
            assert weight > 0
            cap = weight * 2 + 1
            with _temp_env({"PANELCAD_PIXMAP_BYTES": str(cap)}):
                for idx in range(4):
                    p = tmp / f"img_{idx}.png"
                    Image.new("RGB", (20, 20), (idx * 20, 0, 0)).save(p)
                    cached_qimage(p)
                assert image_cache_bytes() <= cap
            clear_image_cache()
            assert image_cache_bytes() == 0

    # 3. resolve_labels cache invalidates on direct model edit, rename, undo, and library pin mutation.
    clear_resolved_labels()
    dol = Session.open(_DOL)

    def _sig(resolved) -> tuple:
        return (
            tuple((wid, tuple((round(p.x, 3), round(p.y, 3)) for p in pts)) for wid, pts in sorted(resolved.routes.items())),
            tuple((wid, round(at[0], 3), round(at[1], 3), at[2]) for wid, at in sorted(resolved.marks.items())),
            tuple((ref, round(at[0], 3), round(at[1], 3), at[2]) for ref, at in sorted(resolved.tags.items())),
        )

    def _res(s: Session, sid: str):
        sh = s.project.sheet(sid)
        return resolve_labels(s.project, s.catalog, sh, ladder=False, sheet_no=s.project.sheets.index(sh) + 1)

    orig_sig = _sig(_res(dol, "power"))
    with dol.command("move"):
        dol.move("M1", 180.0 + dx, 80.0 + dy, "power", snap=False)
    moved = _res(dol, "power")
    assert _sig(moved) != orig_sig
    clear_resolved_labels()
    assert _sig(moved) == _sig(_res(dol, "power"))

    assert dol.undo()
    undone = _res(dol, "power")
    assert _sig(undone) == orig_sig

    device = dol.catalog.get(dol.sheet("power").component("M1").library_id)
    pin = device.pins[0]
    old_py = pin.y
    pin.y = old_py + pin_dy
    try:
        computes_before = label_cache_stats()[0]
        edited = _res(dol, "power")
        assert label_cache_stats()[0] == computes_before + 1
        clear_resolved_labels()
        assert _sig(edited) == _sig(_res(dol, "power"))
    finally:
        pin.y = old_py
        clear_resolved_labels()


# ---------------------------------------------------------------------------
# BUG-080: Wire hit area >= max(3mm, 7px), closest/topmost tie-break, primitive paint
# ---------------------------------------------------------------------------


@settings(max_examples=5)
@given(
    scale=st.floats(min_value=0.35, max_value=8.0, allow_nan=False, allow_infinity=False),
    prim_kind=st.sampled_from(["rect", "line", "circle", "arc", "polyline", "empty_polyline", "text"]),
    coord=st.floats(min_value=1.0, max_value=30.0, allow_nan=False, allow_infinity=False),
)
def test_prop_wire_hit_radius_tie_break_and_primitive_paint(
    scale: float,
    prim_kind: str,
    coord: float,
) -> None:
    """BUG-080 (CHANGELOG 0.5.9/0.5.8, test_wire_hit.py, test_canvas_paint_primitive.py):
    Wire picking hit radius equals max(WIRE_HIT_MM, WIRE_HIT_PX / scale), picks closest then
    topmost wire under covering items, and _paint_primitive paints every primitive type without raising.
    """
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage, QPainter, QPainterPath
    from PySide6.QtWidgets import QGraphicsRectItem

    from panelcad.gui.canvas import (
        WIRE_HIT_MM,
        WIRE_HIT_PX,
        SchematicView,
        WireItem,
        _paint_primitive,
        wire_hit_radius_scene,
    )

    app = _qt_app()

    # 1. Primitive painting never raises.
    if prim_kind == "rect":
        prim = Primitive(type="rect", x=coord, y=coord, w=6.0, h=4.0)
    elif prim_kind == "line":
        prim = Primitive(type="line", x=coord, y=coord, x2=coord + 10.0, y2=coord + 5.0)
    elif prim_kind == "circle":
        prim = Primitive(type="circle", x=coord, y=coord, r=3.0)
    elif prim_kind == "arc":
        prim = Primitive(type="arc", x=coord, y=coord, r=4.0, start=0, sweep=90)
    elif prim_kind == "polyline":
        prim = Primitive(type="polyline", points=[(0.0, 0.0), (coord, 4.0), (coord + 4.0, 0.0)])
    elif prim_kind == "empty_polyline":
        prim = Primitive(type="polyline", points=[])
    else:
        prim = Primitive(type="text", x=coord, y=coord, text="M1")

    img = QImage(64, 64, QImage.Format.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    try:
        _paint_primitive(painter, prim)
    finally:
        painter.end()

    # 2. Wire hit radius & tie-breaking.
    session = Session.create("WireHitProp")
    view = SchematicView(session)
    try:
        view.resize(900, 600)
        view.show()
        app.processEvents()

        p_a = QPainterPath()
        p_a.moveTo(20.0, 40.0)
        p_a.lineTo(300.0, 40.0)
        w_bot = WireItem(p_a, "bot")
        w_top = WireItem(QPainterPath(p_a), "top")

        p_far = QPainterPath()
        p_far.moveTo(20.0, 180.0)
        p_far.lineTo(300.0, 180.0)
        w_far = WireItem(p_far, "far")
        w_far.setZValue(90)

        cover = QGraphicsRectItem(0, 0, 1000, 1000)
        cover.setZValue(200)
        cover.setFlag(cover.GraphicsItemFlag.ItemIsSelectable, True)

        for item in (w_bot, w_top, w_far, cover):
            view._add(item)

        view.resetTransform()
        view.scale(scale, scale)
        view._wire_hit_scale = -1.0
        view._refresh_wire_hit_geometry()

        radius = w_top.hit_width_scene() * 0.5
        expected_radius = max(WIRE_HIT_MM, WIRE_HIT_PX / scale)
        assert radius == pytest.approx(expected_radius, rel=1e-5, abs=1e-5)
        assert radius + 1e-6 >= 3.0
        assert radius * scale + 1e-3 >= 7.0
        assert wire_hit_radius_scene(view) == pytest.approx(expected_radius, rel=1e-5, abs=1e-5)

        # Closest + topmost tie-break even beneath a Z=200 cover item.
        inside = QPointF(150.0, 40.0 + radius * 0.75)
        outside = QPointF(150.0, 40.0 + radius * 1.35)
        assert view.wire_at_scene(inside) is w_top
        assert view.wire_at_scene(outside) is None
    finally:
        _close_widget(app, view)


# ---------------------------------------------------------------------------
# BUG-081: Atomic PDF, print-package cover/index/prune safety, fit_sheet_to_rect
# ---------------------------------------------------------------------------


@settings(max_examples=10)
@given(
    orig_bytes=st.binary(min_size=10, max_size=64),
    sheet_w=st.floats(min_value=200.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    sheet_h=st.floats(min_value=150.0, max_value=420.0, allow_nan=False, allow_infinity=False),
    page_w=st.floats(min_value=100.0, max_value=400.0, allow_nan=False, allow_infinity=False),
    page_h=st.floats(min_value=100.0, max_value=400.0, allow_nan=False, allow_infinity=False),
    traversal=st.sampled_from(["../outside.svg", "svg/../../outside.svg", "..\\outside.svg"]),
    strip_name=st.sampled_from(["X1", "X2", "TB1", "TB2"]),
)
def test_prop_atomic_pdf_print_package_plan_and_fit_rect(
    orig_bytes: bytes,
    sheet_w: float,
    sheet_h: float,
    page_w: float,
    page_h: float,
    traversal: str,
    strip_name: str,
) -> None:
    """BUG-081 (b07ad3e, d1bf2c6, de9395f, test_atomic_pdf.py, test_print_package_selection.py,
    test_print_fit_range.py, test_bugs_a.py): atomic_pdf_path preserves target on error/empty output,
    cover subtitle skips I/O continuation, terminal strips appear on drawing index, traversal prune
    is refused, and fit_sheet_to_rect maps sheet strictly inside page rect.
    """
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    _qt_app()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 1. atomic_pdf_path preserves existing file on exception and refuses empty output.
        dest = tmp / "out.pdf"
        dest.write_bytes(orig_bytes)
        with pytest.raises(RuntimeError):
            with atomic_pdf_path(dest) as tmp_pdf:
                tmp_pdf.write_bytes(b"%PDF-1.4 partial")
                raise RuntimeError("boom")
        assert dest.read_bytes() == orig_bytes
        assert list(tmp.iterdir()) == [dest]

        with pytest.raises(OSError, match="empty"):
            with atomic_pdf_path(dest):
                pass
        assert dest.read_bytes() == orig_bytes
        assert list(tmp.iterdir()) == [dest]

        # 2. Prune refuses path traversal.
        pack = tmp / "pack"
        (pack / "svg").mkdir(parents=True)
        outside = tmp / "outside.svg"
        outside.write_text("keep", encoding="utf-8")
        _unlink_package_file(pack, traversal, {traversal: _sha256(outside)})
        assert outside.exists()

    # 3. Cover subtitle skips I/O continuation; terminal strip appears on drawing index.
    session = Session.create("ConveyorTest")
    session.sheet().description = ""
    session.add_sheet("io2", title="IO2", kind="io")
    io_sheet = session.sheet("io2")
    io_sheet.description = "IO2 C0-16ND3 points 8-15 (cont.)"
    io_sheet.io_cont = "IO2:2"
    desc = project_description(session.project)
    assert "cont." not in desc
    assert "IO2" not in desc
    assert desc.endswith("drawing set")

    session.place("iec.terminals.x_2p5", ref=f"{strip_name}-1", x=40.0, y=30.0)
    session.open_terminal_strip(strip_name)
    plan = plan_print_package(session)
    term_sheet = next(
        s for s in session.project.sheets if s.kind == "terminal" and s.strip == strip_name
    )
    row = next(r for r in plan.index_rows if r.number == strip_name)
    assert strip_name in row.title
    assert plan.pages[row.target].section == "drawings"
    assert plan.pages[row.target].sheet_id == term_sheet.id

    # 4. fit_sheet_to_rect scales and centers sheet inside page rect without overflow.
    img = QImage(32, 32, QImage.Format.Format_ARGB32)
    painter = QPainter(img)
    try:
        rect = QRectF(0.0, 0.0, page_w, page_h)
        s = fit_sheet_to_rect(painter, sheet_w, sheet_h, rect)
        assert s == pytest.approx(min(page_w / sheet_w, page_h / sheet_h))
        mapped = painter.transform().mapRect(QRectF(0.0, 0.0, sheet_w, sheet_h))
        assert mapped.left() >= -1e-6
        assert mapped.top() >= -1e-6
        assert mapped.right() <= page_w + 1e-5
        assert mapped.bottom() <= page_h + 1e-5
    finally:
        painter.end()


# ---------------------------------------------------------------------------
# BUG-082: Open Recent MRU <= 10, share backups <= 30, hash conflict, Save As safety
# ---------------------------------------------------------------------------


@settings(max_examples=4)
@given(
    names=st.lists(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=10),
        min_size=1,
        max_size=24,
    ),
    backup_count=st.integers(min_value=1, max_value=45),
    new_proj_name=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ", min_size=1, max_size=16).filter(
        lambda s: s.strip() != ""
    ),
)
def test_prop_recent_mru_share_backups_and_save_failure_safety(
    names: list[str],
    backup_count: int,
    new_proj_name: str,
) -> None:
    """BUG-082 (CHANGELOG 0.5.10/0.5.7/0.5.6/0.5.5, test_recent_menu.py, test_share.py,
    test_bugs_c.py): Open Recent enforces MRU order and <= 10 limit; share backup pruning
    enforces <= 30; hash conflict raises ProjectChanged without overwriting; failed Save As
    preserves drawing and path.
    """
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from panelcad import settings as pc_settings
    from panelcad.api import session as session_mod
    from panelcad.gui.main_window import MainWindow

    app = _qt_app()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg_dir = tmp / "cfg"
        cfg_dir.mkdir()
        with _temp_env({"PANELCAD_CONFIG": str(cfg_dir)}):
            pc_settings.invalidate()
            clear_recent_projects()
            expected_mru: list[str] = []
            for nm in names:
                p = str(tmp / f"{nm}.pcad.yaml")
                remember_project(p)
                if p in expected_mru:
                    expected_mru.remove(p)
                expected_mru.insert(0, p)
                expected_mru = expected_mru[:RECENT_LIMIT]
            got = recent_projects()
            assert len(got) <= RECENT_LIMIT == 10
            assert got == expected_mru
            pc_settings.invalidate()

        # 2. Backup pruning keeps at most BACKUP_KEEP (30), newest first.
        bdir = tmp / ".job.pcad.yaml.backups"
        bdir.mkdir()
        stamp = "20261016-120000"
        for i in range(backup_count):
            fname = f"{stamp}.pcad.yaml" if i == 0 else f"{stamp}-{i}.pcad.yaml"
            (bdir / fname).write_text(str(i), encoding="utf-8")
        prune_backups(bdir, keep=BACKUP_KEEP)
        kept = list(bdir.glob("*.pcad.yaml"))
        assert len(kept) == min(backup_count, BACKUP_KEEP)
        assert len(kept) <= 30

        # 3. Hash conflict refuses overwrite.
        job_path = tmp / "job.pcad.yaml"
        s1 = Session.create("Original")
        s1.save(job_path)
        s2 = Session.open(job_path)
        s2.project.name = "ExternalEdit"
        s2.save(job_path)
        external_bytes = job_path.read_bytes()
        s1.project.name = new_proj_name
        with pytest.raises(ProjectChanged):
            s1.save()
        assert job_path.read_bytes() == external_bytes

        # 4. Save As failure keeps original file, path, and in-memory drawing intact.
        orig_path = tmp / "keep.pcad.yaml"
        Session.create("KeepDrawing").save(orig_path)
        orig_bytes = orig_path.read_bytes()
        win = MainWindow(Session.open(orig_path))
        blocked = tmp / "ro" / "dest.pcad.yaml"

        orig_save = session_mod.save_project
        orig_dlg = QFileDialog.getSaveFileName
        orig_warn = QMessageBox.warning

        def _deny(_proj, target):
            raise PermissionError(13, "Permission denied", str(target))

        try:
            session_mod.save_project = _deny
            QFileDialog.getSaveFileName = staticmethod(lambda *_a, **_k: (str(blocked), ""))  # type: ignore[assignment]
            QMessageBox.warning = staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Ok)  # type: ignore[assignment]
            win.session.project.name = new_proj_name
            assert win.save_project_as() is False
            assert win.session.path == orig_path
            assert win.session.project.name == new_proj_name
            assert orig_path.read_bytes() == orig_bytes
            assert not blocked.exists()
        finally:
            session_mod.save_project = orig_save
            QFileDialog.getSaveFileName = orig_dlg  # type: ignore[assignment]
            QMessageBox.warning = orig_warn  # type: ignore[assignment]
            _close_widget(app, win)


# ---------------------------------------------------------------------------
# BUG-083: Bug report redaction, empty description, and crash recovery PID/prune
# ---------------------------------------------------------------------------


@settings(max_examples=5)
@given(
    secret_suffix=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=16, max_size=24),
    empty_desc=st.sampled_from(["", " ", "   ", "\t\n  "]),
    n_recovery=st.integers(min_value=21, max_value=26),
)
def test_prop_bug_report_redaction_recovery_prune_and_empty_desc(
    secret_suffix: str,
    empty_desc: str,
    n_recovery: int,
) -> None:
    """BUG-083 (CHANGELOG 0.5.8/0.5.6/0.5.5, test_bug_report.py, test_undo_steps.py, test_bugs_d.py):
    Bug reports redact API keys/webhooks/bot tokens/Bearer tokens, empty descriptions raise ValueError
    or exit 1 without traceback, and recovery pruning respects 20-newest/14-day/lock-pinned bounds.
    """
    from panelcad.cli.main import app as cli_app
    from panelcad.diag.crash import reset_state

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        data_dir = tmp / "panelcad-data"
        ai_key = f"sk-panelcad-{secret_suffix}"
        xai_key = f"xai-{secret_suffix}"
        bot_token = f"xoxb-FAKE-{secret_suffix}"
        gh_token = f"ghp_{secret_suffix}"
        bearer_tok = f"bearer_{secret_suffix}"
        webhook = f"https://hooks.slack.com/services/T00/B00/{secret_suffix}"

        with _temp_env(
            {
                "PANELCAD_DATA_DIR": str(data_dir),
                "PANELCAD_AI_API_KEY": ai_key,
                "PANELCAD_SLACK_BOT_TOKEN": bot_token,
                "PANELCAD_BUG_WEBHOOK": webhook,
            }
        ):
            reset_logging()
            reset_state()
            configure_logging()
            try:
                raw = (
                    f"ai={ai_key} xai={xai_key} bot={bot_token} gh={gh_token} "
                    f"Authorization: Bearer {bearer_tok} hook={webhook}"
                )
                redacted = redact_text(raw)
                for sec in (ai_key, xai_key, bot_token, gh_token, bearer_tok, webhook, secret_suffix):
                    assert sec not in redacted

                session = Session.create("RedactProp")
                rep = session.report_bug(
                    "Redaction test",
                    raw,
                    steps="Run check",
                    settings=BugSettings(webhook_url=webhook, slack_bot_token=bot_token),
                    send=False,
                )
                zbytes = Path(rep["path"]).read_bytes()
                for sec in (ai_key, xai_key, bot_token, gh_token, bearer_tok, webhook):
                    assert sec.encode("utf-8") not in zbytes
                with zipfile.ZipFile(rep["path"]) as zf:
                    rjson = zf.read("report.json").decode("utf-8")
                    assert "[redacted]" in rjson

                # Empty/whitespace description rejected cleanly without traceback.
                with pytest.raises(ValueError, match="description is required"):
                    create_bug_report(ReportRequest(title="Only title", description=empty_desc))
                with pytest.raises(ValueError, match="description is required"):
                    session.report_bug("Only title", empty_desc)
                cli_res = CliRunner().invoke(
                    cli_app, ["bug-report", "--title", "Only title", "--description", empty_desc]
                )
                combined = cli_res.stdout + cli_res.stderr
                assert cli_res.exit_code == 1
                assert "description is required" in combined
                assert "Traceback" not in combined

                # Recovery pruning: newest 20, >14d dropped unless active lock references it, orphans dropped.
                assert begin_session(gui=True) is None
                folder = recovery_dir()
                folder.mkdir(parents=True, exist_ok=True)
                now = time.time()
                for idx in range(n_recovery):
                    p = folder / f"recovery-{idx:02d}.pcad.yaml"
                    p.write_text(f"n: {idx}\n", encoding="utf-8")
                    stamp = now - (n_recovery - idx) * 10
                    os.utime(p, (stamp, stamp))
                old = folder / "recovery-old.pcad.yaml"
                old.write_text("old\n", encoding="utf-8")
                os.utime(old, (now - (RECOVERY_KEEP_DAYS + 2) * 86400, now - (RECOVERY_KEEP_DAYS + 2) * 86400))

                pinned = folder / "recovery-pinned.pcad.yaml"
                pinned.write_text("pinned\n", encoding="utf-8")
                os.utime(pinned, (now - 25 * 86400, now - 25 * 86400))
                lock = current_lock_path()
                assert lock is not None
                lock_data = json.loads(lock.read_text(encoding="utf-8"))
                lock_data["recovery_path"] = str(pinned)
                lock.write_text(json.dumps(lock_data), encoding="utf-8")

                orphan = folder / "recovery-missing.pcad.ai.jsonl"
                orphan.write_text("{}\n", encoding="utf-8")

                prune_recovery_files()
                remaining_yaml = {p.name for p in folder.glob("*.pcad.yaml")}
                assert old.name not in remaining_yaml
                assert pinned.name in remaining_yaml
                assert not orphan.exists()
                assert len(remaining_yaml - {pinned.name}) == RECOVERY_KEEP_NEWEST == 20
                mark_clean_exit(force=True)
            finally:
                reset_logging()
                reset_state()


# ---------------------------------------------------------------------------
# BUG-084: Troubleshoot fault window narrowing, missing voltage, lockout/NFPA 70E
# ---------------------------------------------------------------------------


@settings(max_examples=10)
@given(
    symptom=st.sampled_from(
        [
            "motor_wont_start",
            "motor_trips",
            "wont_stop",
            "no_control_power",
            "plc_input_not_seen",
            "plc_output_on_load_off",
            "vfd_faulted",
        ]
    ),
    data=st.data(),
)
def test_prop_troubleshoot_fault_window_voltage_and_lockout(
    symptom: str,
    data: st.DataObject,
) -> None:
    """BUG-084 (CHANGELOG 0.5.7 #53, 0.5.5, test_troubleshoot.py):
    Troubleshoot narrows fault_between between last_ok and first_wrong within the phase,
    never invents voltage when missing (needs_info=True, volts=None), and includes lockout/NFPA 70E.
    """
    session = Session.open(_SEAL)
    chk = session.checkpoints("M1", symptom)
    assert prose_violations(chk) == []
    assert citation_errors(session.project, chk, session.catalog) == []
    assert chk["lockout"]
    assert "NFPA 70E" in json.dumps(chk)

    # Missing voltage on L1 in seal-in fixture must never be invented.
    live_rows = [row for row in chk["checks"] if row["energized"] == "LIVE"]
    l1_rows = [row for row in live_rows if row.get("device") == "L1"]
    if l1_rows:
        assert l1_rows[0]["expected"]["needs_info"] is True
        assert l1_rows[0]["expected"]["volts"] is None

    # Pick an ordered pair (ok_idx < wrong_idx) within the LIVE checks to test fault window narrowing.
    assume(len(live_rows) >= 2)
    ordered_live = sorted(live_rows, key=lambda r: r["order"])
    ok_idx = data.draw(st.integers(min_value=0, max_value=len(ordered_live) - 2))
    wrong_idx = data.draw(st.integers(min_value=ok_idx + 1, max_value=len(ordered_live) - 1))

    readings = [
        {"id": ordered_live[ok_idx]["id"], "result": "ok"},
        {"id": ordered_live[wrong_idx]["id"], "result": "wrong"},
    ]
    causes = session.likely_causes("M1", symptom, readings)
    assert prose_violations(causes) == []
    assert citation_errors(session.project, causes, session.catalog) == []

    fb = causes["fault_between"]
    assert fb["last_ok"] is not None
    assert fb["first_wrong"] is not None
    assert fb["last_ok"]["id"] == ordered_live[ok_idx]["id"]
    assert fb["first_wrong"]["id"] == ordered_live[wrong_idx]["id"]

    lo_order = ordered_live[ok_idx]["order"]
    hi_order = ordered_live[wrong_idx]["order"]
    expected_segs = {
        row["segment_id"]
        for row in ordered_live
        if lo_order < row["order"] <= hi_order and row.get("segment_id")
    }
    if not expected_segs and ordered_live[wrong_idx].get("segment_id"):
        expected_segs.add(ordered_live[wrong_idx]["segment_id"])
    assert set(causes["window"]) == expected_segs

    guide = session.troubleshoot_guide("M1", symptom, readings)
    assert prose_violations(guide) == []
    assert citation_errors(session.project, guide, session.catalog) == []
    assert "tag out" in guide["how"].casefold() or "lockout" in guide["how"].casefold()


# ---------------------------------------------------------------------------
# BUG-085: CLI net-spec * / all equivalence & MainWindow fix_requested connected once
# ---------------------------------------------------------------------------


@settings(max_examples=4)
@given(
    net_arg=st.sampled_from(["*", "all", "ALL", "All", "COIL", "RUN"]),
    size=st.sampled_from(["14", "16", "18"]),
    color=st.sampled_from(["BK", "BU", "RD"]),
    wire_type=st.sampled_from(["MTW", "THHN"]),
    finding_kind=st.sampled_from(["nameplate_missing_field", "outside_enclosure", "terminal_not_on_strip"]),
)
def test_prop_cli_net_spec_all_and_single_fix_handler(
    net_arg: str,
    size: str,
    color: str,
    wire_type: str,
    finding_kind: str,
) -> None:
    """BUG-085 (CHANGELOG 0.5.0, test_from_to.py, test_bugs_c.py):
    CLI electrical net-spec --net * / all / ALL stores the wildcard spec under '*' consistently,
    and MainWindow connects problems.fix_requested to _fix_finding exactly once.
    """
    from PySide6.QtWidgets import QMessageBox

    from panelcad.cli.main import app as cli_app
    from panelcad.gui.main_window import MainWindow

    source = inspect.getsource(MainWindow)
    assert source.count("fix_requested.connect(self._fix_finding)") == 1

    with tempfile.TemporaryDirectory() as tmpdir:
        job = Path(tmpdir) / "net.pcad.yaml"
        Session.create("NetSpecProp").save(job)
        res = CliRunner().invoke(
            cli_app,
            [
                "electrical",
                "net-spec",
                str(job),
                "--net",
                net_arg,
                "--size",
                size,
                "--color",
                color,
                "--type",
                wire_type,
            ],
        )
        assert res.exit_code == 0, res.output
        expected_key = "*" if net_arg.lower() == "all" else net_arg
        assert f"net {expected_key}" in res.output
        loaded = Session.open(job)
        assert expected_key in loaded.project.net_wire_specs
        if expected_key == "*":
            assert "all" not in loaded.project.net_wire_specs
            assert "ALL" not in loaded.project.net_wire_specs
        spec = loaded.project.net_wire_specs[expected_key]
        assert spec.size == size
        assert spec.color == color
        assert spec.wire_type == wire_type

    app = _qt_app()
    win = MainWindow(Session.create("FixOnce"))
    calls: list[str] = []
    orig_info = QMessageBox.information
    orig_nameplate = win.open_nameplate
    try:
        win.open_nameplate = lambda: calls.append("nameplate")  # type: ignore[method-assign]
        QMessageBox.information = staticmethod(  # type: ignore[assignment]
            lambda *_a, **_k: calls.append("info") or QMessageBox.StandardButton.Ok
        )
        win.problems.fix_requested.emit(
            {"check": finding_kind, "ref": "X1", "message": f"msg {finding_kind}"}
        )
        assert len(calls) == 1
    finally:
        QMessageBox.information = orig_info  # type: ignore[assignment]
        win.open_nameplate = orig_nameplate  # type: ignore[method-assign]
        _close_widget(app, win)
