"""Regression tests for terminal-strip sheet standard metadata and Qt scene cleanup."""

from __future__ import annotations

import gc
from pathlib import Path

import pytest
import shiboken6
import yaml
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QGraphicsRectItem, QGraphicsScene, QGraphicsView

from panelcad import Session
from panelcad.gui.canvas import ComponentItem, SchematicView
from panelcad.gui.canvas_items import _SheetScene
from panelcad.gui.main_window import MainWindow
from panelcad.io.yaml_format import dump_project
from panelcad.render.svg import sheet_to_svg


def _qt_app() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def _settle_qt(app: QApplication) -> None:
    for _ in range(4):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    gc.collect()


def _close_view(app: QApplication, view: QGraphicsView) -> None:
    if shiboken6.isValid(view):
        release = getattr(view, "release_scenes", None)
        if callable(release):
            release()
        view.close()
        view.deleteLater()
    _settle_qt(app)


def _strip_library_ids(session: Session, strip: str) -> list[str]:
    from panelcad.core.terminal_strip import layout_terminal_strip

    layout = layout_terminal_strip(session.project, session.catalog, strip)
    return [str(item["library_id"]) for item in layout["items"]]


# ---------------------------------------------------------------------------
# Fix 1: Fresh-project and continuation terminal-strip sheet standard metadata
# ---------------------------------------------------------------------------


def test_fresh_iec_and_nema_projects_populate_strip_sheet_standard() -> None:
    # Fresh IEC project with blank initial schematic sheet standard.
    iec = Session.create("Fresh IEC")
    iec.set_title_block(standard="IEC")
    assert iec.project.sheet("main").standard == ""

    before_yaml = dump_project(iec.project)
    iec.open_terminal_strip("X1")

    strip_iec = iec.project.sheet("strip-x1")
    assert strip_iec.standard == "IEC"
    json_dump = iec.project.model_dump(mode="json")
    strip_json = next(s for s in json_dump["sheets"] if s["id"] == "strip-x1")
    assert strip_json["standard"] == "IEC"
    yaml_loaded = yaml.safe_load(dump_project(iec.project))
    strip_yaml = next(s for s in yaml_loaded["sheets"] if s["id"] == "strip-x1")
    assert strip_yaml["standard"] == "IEC"
    svg_iec = sheet_to_svg(strip_iec, iec.catalog, iec.project)
    assert "IEC" in svg_iec

    # Undo/redo round-trip preserves strip-sheet standard metadata.
    assert iec.undo() is True
    assert dump_project(iec.project) == before_yaml
    assert iec.redo() is True
    assert iec.project.sheet("strip-x1").standard == "IEC"

    # Fresh NEMA project (default title_block.standard == "NEMA/ANSI") with blank sheet standard.
    nema = Session.create("Fresh NEMA")
    assert nema.project.title_block.standard == "NEMA/ANSI"
    assert nema.project.sheet("main").standard == ""

    nema.open_terminal_strip("TB1")
    strip_nema = nema.project.sheet("strip-tb1")
    assert strip_nema.standard == "NEMA/ANSI"
    nema_json = next(
        s for s in nema.project.model_dump(mode="json")["sheets"] if s["id"] == "strip-tb1"
    )
    assert nema_json["standard"] == "NEMA/ANSI"
    svg_nema = sheet_to_svg(strip_nema, nema.catalog, nema.project)
    assert "NEMA/ANSI" in svg_nema

    # Direct add_terminal on a fresh NEMA project also stamps the strip sheet standard.
    nema2 = Session.create("Fresh NEMA Direct Add")
    added = nema2.add_terminal("TB2")
    assert added["library_id"] == "nema.terminals.x_2p5"
    assert nema2.project.sheet("strip-tb2").standard == "NEMA/ANSI"


def test_whitespace_only_sheet_standard_falls_back_to_project_standard() -> None:
    iec = Session.create("Whitespace IEC")
    iec.set_title_block(standard="IEC")
    iec.project.sheet("main").standard = "   \t  "

    iec.open_terminal_strip("X1")
    assert iec.project.sheet("strip-x1").standard == "IEC"
    lids_iec = _strip_library_ids(iec, "X1")
    assert lids_iec and all(lid.startswith("iec.") for lid in lids_iec)

    nema = Session.create("Whitespace NEMA")
    nema.set_title_block(standard="NEMA/ANSI")
    nema.project.sheet("main").standard = "   "

    nema.open_terminal_strip("TB1")
    assert nema.project.sheet("strip-tb1").standard == "NEMA/ANSI"
    lids_nema = _strip_library_ids(nema, "TB1")
    assert lids_nema and all(lid.startswith("nema.") for lid in lids_nema)

    # An existing strip sheet whose standard became whitespace-only is healed on open/sync.
    nema.project.sheet("strip-tb1").standard = "  \n "
    nema.open_terminal_strip("TB1")
    assert nema.project.sheet("strip-tb1").standard == "NEMA/ANSI"


def test_explicit_active_sheet_standard_and_symbol_resolution_preserved() -> None:
    # NEMA project with active sheet explicitly overriding standard to IEC.
    nema_with_iec = Session.create("NEMA with IEC sheet")
    nema_with_iec.set_title_block(standard="NEMA/ANSI")
    nema_with_iec.project.sheet("main").standard = "IEC"

    nema_with_iec.open_terminal_strip("X1")
    assert nema_with_iec.project.sheet("strip-x1").standard == "IEC"
    added_iec = nema_with_iec.add_terminal("X1")
    assert added_iec["library_id"] == "iec.terminals.x_2p5"
    assert all(lid.startswith("iec.") for lid in _strip_library_ids(nema_with_iec, "X1"))

    # IEC project with padded explicit active-sheet override to NEMA/ANSI.
    iec_with_nema = Session.create("IEC with NEMA sheet")
    iec_with_nema.set_title_block(standard="IEC")
    iec_with_nema.project.sheet("main").standard = "  NEMA/ANSI  "

    iec_with_nema.open_terminal_strip("TB1")
    assert iec_with_nema.project.sheet("strip-tb1").standard == "NEMA/ANSI"
    added_nema = iec_with_nema.add_terminal("TB1")
    assert added_nema["library_id"] == "nema.terminals.x_2p5"
    assert all(lid.startswith("nema.") for lid in _strip_library_ids(iec_with_nema, "TB1"))

    # Existing unanimous IEC terminals on a default-NEMA project keep IEC strip standard.
    legacy = Session.create("Legacy IEC strip")
    legacy.place("iec.terminals.x_2p5", ref="X1-1", x=40.0, y=20.0, snap=False)
    legacy.place("iec.terminals.x_2p5", ref="X1-2", x=40.0, y=50.0, snap=False)
    legacy.open_terminal_strip("X1")
    assert legacy.project.sheet("strip-x1").standard == "IEC"
    assert all(lid.startswith("iec.") for lid in _strip_library_ids(legacy, "X1"))


@pytest.mark.parametrize(
    ("project_standard", "strip_name", "expected_prefix"),
    [
        ("IEC", "X1", "iec."),
        ("NEMA/ANSI", "TB1", "nema."),
    ],
)
def test_continuation_strip_sheets_populate_standard_cleanly(
    project_standard: str,
    strip_name: str,
    expected_prefix: str,
) -> None:
    session = Session.create(f"Continued {project_standard}")
    session.set_title_block(standard=project_standard)
    assert session.project.sheet("main").standard == ""

    opened = session.open_terminal_strip(strip_name)
    primary = session.project.sheet(opened["sheet"])
    assert primary.standard == project_standard

    # Shrink strip sheet so additional terminals force continuation sheet(s).
    primary.page.size = "custom"
    primary.page.width_mm = 90.0
    primary.page.height_mm = 220.0
    for _ in range(18):
        added = session.add_terminal(strip_name)
        assert added["library_id"].startswith(expected_prefix)
    session.open_terminal_strip(strip_name)

    pages = [
        sh
        for sh in session.project.sheets
        if sh.kind == "terminal" and sh.strip == strip_name
    ]
    assert len(pages) >= 2
    assert all(sh.standard == project_standard for sh in pages)

    # Whitespace-only standard on a continuation sheet is replaced on sync.
    continued = next(sh for sh in pages if int(sh.strip_part or 1) >= 2)
    continued.standard = "   "
    session.open_terminal_strip(strip_name)
    assert continued.standard == project_standard

    # Explicit non-blank override on a continuation sheet is preserved.
    other_std = "NEMA/ANSI" if project_standard == "IEC" else "IEC"
    continued.standard = other_std
    session.open_terminal_strip(strip_name)
    assert continued.standard == other_std


def test_strip_sheet_standard_persists_across_save_and_reload(tmp_path: Path) -> None:
    # 1. Fresh IEC project with continuation sheet saved and reloaded.
    iec_path = tmp_path / "fresh_iec.pcad.yaml"
    iec = Session.create("Persist IEC")
    iec.set_title_block(standard="IEC")
    opened = iec.open_terminal_strip("X1")
    primary = iec.project.sheet(opened["sheet"])
    primary.page.size = "custom"
    primary.page.width_mm = 90.0
    primary.page.height_mm = 220.0
    for _ in range(18):
        iec.add_terminal("X1")
    iec.open_terminal_strip("X1")
    iec.save(iec_path)

    reloaded_iec = Session.open(iec_path)
    iec_pages = [
        sh for sh in reloaded_iec.project.sheets if sh.kind == "terminal" and sh.strip == "X1"
    ]
    assert len(iec_pages) >= 2
    assert all(sh.standard == "IEC" for sh in iec_pages)
    pe_iec = reloaded_iec.add_terminal("X1", library_id="nema.terminals.pe")
    assert pe_iec["library_id"] == "iec.terminals.pe_4"

    # 2. Fresh NEMA project with default NEMA strip AND explicit IEC-sheet strip saved and reloaded.
    nema_path = tmp_path / "fresh_nema.pcad.yaml"
    nema = Session.create("Persist NEMA")
    nema.open_terminal_strip("TB1")
    iec_sheet = nema.add_sheet("sub-iec", title="Sub IEC", kind="schematic", make_active=True)
    iec_sheet.standard = "IEC"
    nema.open_terminal_strip("X2")
    nema.save(nema_path)

    reloaded_nema = Session.open(nema_path)
    assert reloaded_nema.project.sheet("strip-tb1").standard == "NEMA/ANSI"
    assert reloaded_nema.project.sheet("strip-x2").standard == "IEC"

    pe_nema = reloaded_nema.add_terminal("TB1", library_id="iec.terminals.pe_4")
    assert pe_nema["library_id"] == "nema.terminals.pe"
    pe_sub = reloaded_nema.add_terminal("X2", library_id="nema.terminals.pe")
    assert pe_sub["library_id"] == "iec.terminals.pe_4"


# ---------------------------------------------------------------------------
# Fix 2: Qt scene cleanup in SchematicView.release_scenes()
# ---------------------------------------------------------------------------


def _multi_sheet_session() -> Session:
    session = Session.create("Scene Cleanup")
    session.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0, snap=False)
    session.add_sheet("second", title="Second")
    session.place("iec.contactors.coil", ref="K1", x=60.0, y=50.0, sheet_id="second", snap=False)
    session.add_sheet("third", title="Third")
    session.place("iec.operators.pb_nc", ref="S2", x=80.0, y=60.0, sheet_id="third", snap=False)
    session.set_active_sheet("main")
    return session


def test_release_scenes_deletes_released_scenes_and_keeps_active_scene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _qt_app()
    monkeypatch.setenv("PANELCAD_SCENE_SLOTS", "4")
    session = _multi_sheet_session()
    view = SchematicView(session)
    try:
        scene_main = view.scene

        session.set_active_sheet("second")
        view.reload()
        scene_second = view.scene
        assert scene_second is not scene_main

        session.set_active_sheet("third")
        view.reload()
        scene_third = view.scene
        assert scene_third is not scene_main
        assert scene_third is not scene_second

        # Move one cached scene into _spare_scenes via a drawing edit, while keeping
        # another cached scene in _sheet_scenes after switching back.
        session.move("S2", 95.0, 65.0, sheet_id="third", snap=False)
        view.reload()
        spare_scenes = [sc for sc, _items in view._spare_scenes]
        assert spare_scenes
        assert scene_main in spare_scenes or scene_second in spare_scenes

        # Visit second again so one scene sits in _sheet_scenes (inactive) and one in _spare_scenes.
        session.set_active_sheet("second")
        view.reload()
        active_scene = view.scene
        detached_scenes = [
            sc
            for sc in (scene_main, scene_second, scene_third)
            if sc is not active_scene
        ]
        assert len(detached_scenes) == 2
        assert all(shiboken6.isValid(sc) for sc in detached_scenes)
        assert shiboken6.isValid(active_scene)

        view.release_scenes()
        _settle_qt(app)

        # Every detached cached/spare scene is actually C++-deleted after DeferredDelete.
        for dead in detached_scenes:
            assert not shiboken6.isValid(dead)

        # Active viewport scene survives cleanly and remains mounted on the view.
        assert shiboken6.isValid(active_scene)
        assert view.scene is active_scene
        assert QGraphicsView.scene(view) is active_scene
        assert active_scene.items() == []

        # Viewport retains no references to released scenes.
        assert view._sheet_scenes == {}
        assert view._spare_scenes == []
        live_scene_children = [ch for ch in view.children() if isinstance(ch, QGraphicsScene)]
        assert live_scene_children == [active_scene]
        for dead in detached_scenes:
            assert dead not in view.__dict__.values()

        # Viewport remains usable after release_scenes(): reload and selection signals still work.
        selection_hits: list[int] = []
        view.selection_changed.connect(lambda: selection_hits.append(1))
        view.reload()
        assert view.scene is active_scene
        assert len(active_scene.items()) > 0
        comp_item = next(
            item
            for item in active_scene.items()
            if isinstance(item, ComponentItem) and item.component_id == "K1"
        )
        comp_item.setSelected(True)
        app.processEvents()
        assert selection_hits
    finally:
        _close_view(app, view)


def test_release_scenes_double_release_and_duplicate_references_are_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _qt_app()
    monkeypatch.setenv("PANELCAD_SCENE_SLOTS", "4")
    session = _multi_sheet_session()
    view = SchematicView(session)
    try:
        scene_main = view.scene
        session.set_active_sheet("second")
        view.reload()
        active_scene = view.scene
        assert active_scene is not scene_main

        # Inject duplicate references: same detached scene in multiple slots and spare list,
        # plus the active scene duplicated into _spare_scenes.
        view._sheet_scenes["dup-slot"] = _SheetScene("dup-slot", "s", scene_main, [])
        view._spare_scenes.append((scene_main, []))
        view._spare_scenes.append((scene_main, []))
        view._spare_scenes.append((active_scene, []))

        # Double-release before deferred deletion, then release again after deferred deletion.
        view.release_scenes()
        view.release_scenes()
        _settle_qt(app)
        view.release_scenes()
        _settle_qt(app)

        assert not shiboken6.isValid(scene_main)
        assert shiboken6.isValid(active_scene)
        assert view.scene is active_scene
        assert QGraphicsView.scene(view) is active_scene
    finally:
        _close_view(app, view)


def test_release_scenes_guards_already_deleted_cpp_scenes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _qt_app()
    monkeypatch.setenv("PANELCAD_SCENE_SLOTS", "4")
    session = _multi_sheet_session()
    view = SchematicView(session)
    try:
        scene_main = view.scene
        session.set_active_sheet("second")
        view.reload()
        scene_second = view.scene
        session.set_active_sheet("third")
        view.reload()
        active_scene = view.scene

        # Put scene_second in _spare_scenes too, then C++-delete scene_main and an extra spare
        # scene before release_scenes() runs.
        dead_spare = QGraphicsScene(view)
        view._spare_scenes.append((dead_spare, []))
        shiboken6.delete(scene_main)
        shiboken6.delete(dead_spare)
        assert not shiboken6.isValid(scene_main)
        assert not shiboken6.isValid(dead_spare)

        view.release_scenes()
        _settle_qt(app)

        assert not shiboken6.isValid(scene_second)
        assert shiboken6.isValid(active_scene)
        assert view.scene is active_scene

        # Even if the active scene was externally C++-deleted, release_scenes() does not crash.
        shiboken6.delete(active_scene)
        assert not shiboken6.isValid(active_scene)
        view.release_scenes()
        _settle_qt(app)
    finally:
        _close_view(app, view)


def test_release_scenes_preserves_scene_attached_to_another_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _qt_app()
    monkeypatch.setenv("PANELCAD_SCENE_SLOTS", "4")
    session = _multi_sheet_session()
    view = SchematicView(session)
    other_view = QGraphicsView()
    try:
        shared_scene = view.scene
        session.set_active_sheet("second")
        view.reload()
        active_scene = view.scene
        assert shared_scene is not active_scene

        # Attach the parked scene to another live view and place a known item on it.
        shared_scene.clear()
        marker = QGraphicsRectItem(0.0, 0.0, 10.0, 10.0)
        shared_scene.addItem(marker)
        other_view.setScene(shared_scene)
        assert other_view.scene() is shared_scene

        view.release_scenes()
        _settle_qt(app)

        # Shared scene is neither deleted nor wiped while attached to other_view.
        assert shiboken6.isValid(shared_scene)
        assert other_view.scene() is shared_scene
        assert len(shared_scene.items()) == 1
        assert shiboken6.isValid(active_scene)
        assert view.scene is active_scene
    finally:
        other_view.setScene(None)
        other_view.close()
        other_view.deleteLater()
        _close_view(app, view)


def test_mainwindow_swapped_sheets_release_all_scenes_on_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _qt_app()
    monkeypatch.setenv("PANELCAD_CONFIG", str(tmp_path))
    monkeypatch.setenv("PANELCAD_SCENE_SLOTS", "4")

    session = _multi_sheet_session()
    window = MainWindow(session)
    window.resize(1000, 700)
    window.show()
    app.processEvents()

    seen_scenes: list[QGraphicsScene] = [window.canvas.scene]
    for sid in ("second", "third", "main"):
        window._switch_sheet(sid)
        app.processEvents()
        if all(window.canvas.scene is not known for known in seen_scenes):
            seen_scenes.append(window.canvas.scene)

    assert len(seen_scenes) == 3
    assert all(shiboken6.isValid(sc) for sc in seen_scenes)

    window.close()
    del window
    _settle_qt(app)

    assert all(not shiboken6.isValid(sc) for sc in seen_scenes)
