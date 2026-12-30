"""Behavioral tests for NEMA/IEC terminal-strip standard parity (PE, feed-through, accessories)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.cli.main import app
from panelcad.core.models import Device, PinDef
from panelcad.core.terminal_strip import add_terminal as core_add_terminal
from panelcad.core.terminal_strip import layout_terminal_strip
from panelcad.examples.panels import example_panel_path
from panelcad.gui.main_window import MainWindow
from panelcad.gui.terminal_dialog import TerminalStripDialog
from panelcad.io.bom import grouped_rows
from panelcad.io.yaml_format import dump_project
from panelcad.render.terminal_strip import PE_FILL, physical_scene_for_sheet


def _qt_app() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def _find_strip_action(window: MainWindow, label: str):
    for menu_action in window.menuBar().actions():
        menu = menu_action.menu()
        if menu is None or menu.title().replace("&", "") != "Strip":
            continue
        for action in menu.actions():
            if action.text().replace("&", "") == label:
                return action
    raise AssertionError(f"Strip menu action {label!r} not found")


def _strip_library_ids(session: Session, strip: str) -> list[str]:
    layout = layout_terminal_strip(session.project, session.catalog, strip)
    return [str(item["library_id"]) for item in layout["items"]]


def _component_by_id(session: Session, ref: str):
    for sheet in session.project.sheets:
        if sheet.kind in {"panel_layout", "door_layout", "layout"}:
            continue
        for comp in sheet.components:
            if comp.id == ref:
                return sheet, comp
    raise AssertionError(f"component {ref!r} not found")


def _bom_by_library(session: Session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in grouped_rows(session.project, session.catalog):
        lid = str(row["library_id"])
        counts[lid] = counts.get(lid, 0) + int(row["qty"])
    return counts


def test_gui_strip_menu_adds_standard_matched_pe_and_regular_terminals_nema_and_iec() -> None:
    app = _qt_app()

    # 1. NEMA project with an open strip.
    nema = Session.create("NEMA GUI strip")
    nema.set_title_block(standard="NEMA/ANSI")
    nema.place("nema.terminals.x_2p5", ref="TB1-1", x=40.0, y=40.0, snap=False)
    nema.place("nema.terminals.x_2p5", ref="TB1-2", x=40.0, y=70.0, snap=False)
    nema.open_terminal_strip("TB1")

    win_nema = MainWindow(nema)
    try:
        win_nema.show()
        app.processEvents()

        add_pe = _find_strip_action(win_nema, "Add PE terminal")
        add_reg = _find_strip_action(win_nema, "Add terminal (2.5 mm²)")
        add_part = _find_strip_action(win_nema, "Add partition")

        add_pe.trigger()
        app.processEvents()
        _sh, pe_comp = _component_by_id(nema, "TB1-PE")
        assert pe_comp.library_id == "nema.terminals.pe"
        assert "terminal" not in pe_comp.properties

        # Existing terminals are not renamed or renumbered.
        rows_after_pe = [r for r in nema.terminal_strip_rows() if r["strip"] == "TB1"]
        assert [(r["ref"], r["terminal"], r["library_id"]) for r in rows_after_pe] == [
            ("TB1-1", "1", "nema.terminals.x_2p5"),
            ("TB1-2", "2", "nema.terminals.x_2p5"),
            ("TB1-PE", "PE", "nema.terminals.pe"),
        ]
        pe_row = next(r for r in rows_after_pe if r["ref"] == "TB1-PE")
        assert pe_row["spare"] == ""

        # Strip drawing shows the added PE block in green with ground mark and TB1-PE label.
        strip_sheet = nema.project.sheet("strip-tb1")
        scene = physical_scene_for_sheet(nema.project, nema.catalog, strip_sheet)
        pe_block = next(b for b in scene["blocks"] if b["ref"] == "TB1-PE")
        assert pe_block["pe"] is True
        assert pe_block["fill"].lower() == PE_FILL.lower()
        assert len(pe_block["ground"]) == 3
        assert any(t["role"] == "tag" and t["text"] == "TB1-PE" for t in scene["texts"])

        add_reg.trigger()
        app.processEvents()
        _sh, reg_comp = _component_by_id(nema, "TB1-3")
        assert reg_comp.library_id == "nema.terminals.x_2p5"

        add_part.trigger()
        app.processEvents()

        # Zero IEC terminal or accessory symbols on the NEMA strip or BOM.
        nema_lids = _strip_library_ids(nema, "TB1")
        assert "nema.terminals.pe" in nema_lids
        assert "nema.terminals.x_2p5" in nema_lids
        assert "nema.accessories.end_stop" in nema_lids
        assert "nema.accessories.end_plate" in nema_lids
        assert "nema.accessories.partition" in nema_lids
        assert not any(lid.startswith("iec.") for lid in nema_lids)
        assert not any(lid.startswith("iec.") for lid in _bom_by_library(nema))
    finally:
        win_nema.close()

    # 2. IEC project with an open strip.
    iec = Session.create("IEC GUI strip")
    iec.set_title_block(standard="IEC")
    iec.place("iec.terminals.x_2p5", ref="X1-1", x=40.0, y=40.0, snap=False)
    iec.place("iec.terminals.x_2p5", ref="X1-2", x=40.0, y=70.0, snap=False)
    iec.open_terminal_strip("X1")

    win_iec = MainWindow(iec)
    try:
        win_iec.show()
        app.processEvents()

        _find_strip_action(win_iec, "Add PE terminal").trigger()
        app.processEvents()
        _sh, iec_pe = _component_by_id(iec, "X1-PE")
        assert iec_pe.library_id == "iec.terminals.pe_4"

        _find_strip_action(win_iec, "Add terminal (2.5 mm²)").trigger()
        app.processEvents()
        _sh, iec_reg = _component_by_id(iec, "X1-3")
        assert iec_reg.library_id == "iec.terminals.x_2p5"

        _find_strip_action(win_iec, "Add partition").trigger()
        app.processEvents()

        iec_lids = _strip_library_ids(iec, "X1")
        assert "iec.terminals.pe_4" in iec_lids
        assert "iec.terminals.x_2p5" in iec_lids
        assert "iec.accessories.end_stop" in iec_lids
        assert "iec.accessories.end_plate" in iec_lids
        assert "iec.accessories.partition" in iec_lids
        assert not any(lid.startswith("nema.") for lid in iec_lids)
    finally:
        win_iec.close()


def test_gui_sheet_standard_override_controls_added_terminal_standard() -> None:
    app = _qt_app()

    # IEC project whose terminal strip sheet explicitly overrides standard to NEMA/ANSI.
    s = Session.create("Mixed sheet standard")
    s.set_title_block(standard="IEC")
    s.open_terminal_strip("TB9")
    s.project.sheet("strip-tb9").standard = "NEMA/ANSI"

    window = MainWindow(s)
    try:
        window.show()
        app.processEvents()
        _find_strip_action(window, "Add PE terminal").trigger()
        app.processEvents()
        _find_strip_action(window, "Add terminal (2.5 mm²)").trigger()
        app.processEvents()

        _sh, pe_comp = _component_by_id(s, "TB9-PE")
        _sh, reg_comp = _component_by_id(s, "TB9-1")
        assert pe_comp.library_id == "nema.terminals.pe"
        assert reg_comp.library_id == "nema.terminals.x_2p5"
        assert not any(lid.startswith("iec.") for lid in _strip_library_ids(s, "TB9"))
    finally:
        window.close()

    # Reverse: NEMA project whose terminal strip sheet explicitly overrides standard to IEC.
    s_rev = Session.create("NEMA with IEC strip sheet")
    s_rev.set_title_block(standard="NEMA/ANSI")
    s_rev.open_terminal_strip("X9")
    s_rev.project.sheet("strip-x9").standard = "IEC"

    win_rev = MainWindow(s_rev)
    try:
        win_rev.show()
        app.processEvents()
        _find_strip_action(win_rev, "Add PE terminal").trigger()
        app.processEvents()
        _find_strip_action(win_rev, "Add terminal (2.5 mm²)").trigger()
        app.processEvents()

        _sh, pe_comp = _component_by_id(s_rev, "X9-PE")
        _sh, reg_comp = _component_by_id(s_rev, "X9-1")
        assert pe_comp.library_id == "iec.terminals.pe_4"
        assert reg_comp.library_id == "iec.terminals.x_2p5"
        assert not any(lid.startswith("nema.") for lid in _strip_library_ids(s_rev, "X9"))
    finally:
        win_rev.close()


def test_core_session_cli_and_agent_add_terminal_follow_drawing_standard(tmp_path: Path) -> None:
    # NEMA project: default id, IEC PE id, IEC feed_through id all map to NEMA equivalents.
    nema = Session.create("NEMA core")
    nema.set_title_block(standard="NEMA/ANSI")

    r_default = nema.add_terminal("TB1")
    assert r_default["library_id"] == "nema.terminals.x_2p5"
    assert r_default["ref"] == "TB1-1"
    assert r_default["terminal"] == "1"
    assert _component_by_id(nema, "TB1-1")[1].library_id == "nema.terminals.x_2p5"

    r_pe = nema.add_terminal("TB1", library_id="iec.terminals.pe_4")
    assert r_pe["library_id"] == "nema.terminals.pe"
    assert r_pe["ref"] == "TB1-PE"
    assert r_pe["terminal"] == "PE"
    assert _component_by_id(nema, "TB1-PE")[1].library_id == "nema.terminals.pe"

    r_ft = nema.add_terminal("TB1", library_id="iec.terminals.feed_through")
    assert r_ft["library_id"] == "nema.terminals.feed_through"
    assert _component_by_id(nema, r_ft["ref"])[1].library_id == "nema.terminals.feed_through"

    # Direct core call with omitted library_id follows NEMA standard too.
    r_core = core_add_terminal(nema, "TB1")
    assert r_core["library_id"] == "nema.terminals.x_2p5"
    assert _component_by_id(nema, r_core["ref"])[1].library_id == "nema.terminals.x_2p5"

    # IEC project: defaults stay IEC and NEMA built-in ids map to IEC equivalents.
    iec = Session.create("IEC core")
    iec.set_title_block(standard="IEC")

    i_default = iec.add_terminal("X1")
    assert i_default["library_id"] == "iec.terminals.x_2p5"
    assert _component_by_id(iec, i_default["ref"])[1].library_id == "iec.terminals.x_2p5"

    i_pe = iec.add_terminal("X1", library_id="iec.terminals.pe_4")
    assert i_pe["library_id"] == "iec.terminals.pe_4"
    assert i_pe["ref"] == "X1-PE"
    assert i_pe["terminal"] == "PE"

    i_pe_mapped = iec.add_terminal("X1", library_id="nema.terminals.pe")
    assert i_pe_mapped["library_id"] == "iec.terminals.pe_4"
    assert i_pe_mapped["ref"] == "X1-PE2"
    assert i_pe_mapped["terminal"] == "PE2"
    assert _component_by_id(iec, "X1-PE2")[1].library_id == "iec.terminals.pe_4"

    i_reg_mapped = iec.add_terminal("X1", library_id="nema.terminals.x_2p5")
    assert i_reg_mapped["library_id"] == "iec.terminals.x_2p5"
    assert _component_by_id(iec, i_reg_mapped["ref"])[1].library_id == "iec.terminals.x_2p5"

    # CLI and Agent paths on a saved NEMA project file.
    proj_path = tmp_path / "nema_cli.pcad.yaml"
    cli_src = Session.create("NEMA CLI")
    cli_src.set_title_block(standard="NEMA/ANSI")
    cli_src.open_terminal_strip("TB3")
    cli_src.save(proj_path)

    runner = CliRunner()
    res_reg = runner.invoke(app, ["electrical", "strip-add", str(proj_path), "--strip", "TB3"])
    assert res_reg.exit_code == 0, res_reg.output
    res_pe = runner.invoke(
        app,
        ["electrical", "strip-add", str(proj_path), "--strip", "TB3", "--library", "iec.terminals.pe_4"],
    )
    assert res_pe.exit_code == 0, res_pe.output

    reloaded = Session.open(proj_path)
    assert _component_by_id(reloaded, "TB3-1")[1].library_id == "nema.terminals.x_2p5"
    assert _component_by_id(reloaded, "TB3-PE")[1].library_id == "nema.terminals.pe"
    assert not any(lid.startswith("iec.") for lid in _strip_library_ids(reloaded, "TB3"))

    agent = Agent()
    assert agent.handle({"id": 1, "op": "open", "path": str(proj_path)})["ok"] is True
    ag_reg = agent.handle({"id": 2, "op": "add_terminal", "strip": "TB3"})
    assert ag_reg["ok"] is True
    assert ag_reg["result"]["library_id"] == "nema.terminals.x_2p5"
    ag_pe = agent.handle(
        {"id": 3, "op": "add_terminal", "strip": "TB3", "library_id": "iec.terminals.pe_4"}
    )
    assert ag_pe["ok"] is True
    assert ag_pe["result"]["library_id"] == "nema.terminals.pe"
    assert ag_pe["result"]["ref"] == "TB3-PE2"


def test_custom_and_vendor_terminal_ids_are_untouched_and_do_not_override_standard() -> None:
    s = Session.create("OEM on NEMA")
    s.set_title_block(standard="NEMA/ANSI")
    custom_pe = Device(
        library_id="custom.terminals.earth_1",
        id="earth_1",
        name="Custom PE block",
        category="connection.terminal",
        ref_prefix="GND",
        tags=["terminal", "pe"],
        schematic_width=16.0,
        schematic_height=26.0,
        pins=[
            PinDef(id="A", x=0.0, y=12.0, side="left"),
            PinDef(id="B", x=16.0, y=12.0, side="right"),
        ],
        properties={"type": "PE"},
    )
    s.catalog.devices[custom_pe.library_id] = custom_pe

    # Vendor OEM terminal (standard: OEM) stays untouched.
    vendor = s.add_terminal("TB5", library_id="iec.terminals.phoenix_ut_2p5")
    assert vendor["library_id"] == "iec.terminals.phoenix_ut_2p5"
    assert _component_by_id(s, vendor["ref"])[1].library_id == "iec.terminals.phoenix_ut_2p5"

    # Adding a standard PE terminal on a NEMA strip holding OEM parts still chooses NEMA PE.
    nema_pe = s.add_terminal("TB5", library_id="iec.terminals.pe_4")
    assert nema_pe["library_id"] == "nema.terminals.pe"
    assert nema_pe["ref"] == "TB5-PE"

    # Custom PE terminal id stays untouched and gets PE identity.
    cust = s.add_terminal("TB5", library_id="custom.terminals.earth_1")
    assert cust["library_id"] == "custom.terminals.earth_1"
    assert cust["ref"] == "TB5-PE2"
    assert cust["terminal"] == "PE2"


def test_opening_brand_new_strip_uses_standard_accessories_with_no_mixing() -> None:
    # Brand-new NEMA project with zero terminals before opening strip.
    nema = Session.create("Fresh NEMA")
    nema.set_title_block(standard="NEMA/ANSI")
    opened_nema = nema.open_terminal_strip("TB1")
    nema_ids = [item["library_id"] for item in opened_nema["items"]]
    assert nema_ids.count("nema.accessories.end_stop") == 2
    assert nema_ids.count("nema.accessories.end_plate") == 2
    assert not any(lid.startswith("iec.") for lid in nema_ids)

    nema.add_terminal("TB1")
    part = nema.add_strip_accessory("TB1", "partition")
    assert part["library_id"] == "nema.accessories.partition"
    assert _component_by_id(nema, part["ref"])[1].library_id == "nema.accessories.partition"
    assert not any(lid.startswith("iec.") for lid in _strip_library_ids(nema, "TB1"))
    assert not any(lid.startswith("iec.") for lid in _bom_by_library(nema))

    # Brand-new IEC project with zero terminals before opening strip.
    iec = Session.create("Fresh IEC")
    iec.set_title_block(standard="IEC")
    opened_iec = iec.open_terminal_strip("X1")
    iec_ids = [item["library_id"] for item in opened_iec["items"]]
    assert iec_ids.count("iec.accessories.end_stop") == 2
    assert iec_ids.count("iec.accessories.end_plate") == 2
    assert not any(lid.startswith("nema.") for lid in iec_ids)

    iec.add_terminal("X1")
    iec_part = iec.add_strip_accessory("X1", "partition")
    assert iec_part["library_id"] == "iec.accessories.partition"
    assert not any(lid.startswith("nema.") for lid in _strip_library_ids(iec, "X1"))


def test_undo_redo_and_non_renumbering_on_converted_nema_panel(tmp_path: Path) -> None:
    app = _qt_app()

    # Convert shipped DOL starter example panel to NEMA (contains TB2-1, TB2-2, TB2-3, TB2-PE).
    nema_path = tmp_path / "dol_nema.pcad.yaml"
    Session.open(example_panel_path("01_dol_motor_starter")).convert_standard("nema", out=nema_path)
    nema = Session.open(nema_path)
    nema.open_terminal_strip("TB2")

    before_yaml = dump_project(nema.project)
    undo_depth_before = len(nema.undo_command_names())
    before_rows = [r for r in nema.terminal_strip_rows() if r["strip"] == "TB2"]
    assert [(r["ref"], r["terminal"]) for r in before_rows] == [
        ("TB2-1", "1"),
        ("TB2-2", "2"),
        ("TB2-3", "3"),
        ("TB2-PE", "PE"),
    ]

    window = MainWindow(nema)
    try:
        window.show()
        app.processEvents()
        _find_strip_action(window, "Add PE terminal").trigger()
        app.processEvents()
    finally:
        window.close()

    assert len(nema.undo_command_names()) == undo_depth_before + 1
    after_yaml = dump_project(nema.project)
    assert after_yaml != before_yaml

    # New PE terminal carries TB2-PE2 with NEMA PE symbol; existing TB2-1..3 and TB2-PE unchanged.
    after_rows = [r for r in nema.terminal_strip_rows() if r["strip"] == "TB2"]
    assert [(r["ref"], r["terminal"], r["library_id"]) for r in after_rows] == [
        ("TB2-1", "1", "nema.terminals.x_2p5"),
        ("TB2-2", "2", "nema.terminals.x_2p5"),
        ("TB2-3", "3", "nema.terminals.x_2p5"),
        ("TB2-PE", "PE", "nema.terminals.pe"),
        ("TB2-PE2", "PE2", "nema.terminals.pe"),
    ]
    assert not any(lid.startswith("iec.") for lid in _strip_library_ids(nema, "TB2"))
    # Panel layout footprint for TB2-PE2 uses nema.terminals.pe as well.
    enclosure = nema.project.sheet("enclosure")
    assert enclosure.component("TB2-PE2").library_id == "nema.terminals.pe"
    assert enclosure.component("TB2-PE").library_id == "nema.terminals.pe"

    # Atomic single undo restores the entire project snapshot exactly.
    assert nema.undo() is True
    assert dump_project(nema.project) == before_yaml

    # Single redo restores the added PE terminal with the exact same library_id and label.
    assert nema.redo() is True
    assert dump_project(nema.project) == after_yaml
    assert _component_by_id(nema, "TB2-PE2")[1].library_id == "nema.terminals.pe"
    assert nema.project.sheet("enclosure").component("TB2-PE2").library_id == "nema.terminals.pe"


def test_insert_pe_mid_strip_preserves_existing_numbers_and_jumper_safety() -> None:
    s = Session.create("Mid strip PE")
    s.set_title_block(standard="NEMA/ANSI")
    s.place("nema.terminals.x_2p5", ref="TB1-1", x=40.0, y=20.0, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-2", x=40.0, y=50.0, snap=False)
    s.place("nema.terminals.x_2p5", ref="TB1-5", x=40.0, y=80.0, snap=False)

    added = s.add_terminal("TB1", library_id="iec.terminals.pe_4", after="TB1-1")
    assert added["ref"] == "TB1-PE"
    assert added["terminal"] == "PE"
    assert added["library_id"] == "nema.terminals.pe"

    # Existing numeric terminal TB1-5 keeps its tag and terminal identity without renumbering.
    rows = [r for r in s.terminal_strip_rows() if r["strip"] == "TB1"]
    assert [(r["ref"], r["terminal"]) for r in rows] == [
        ("TB1-1", "1"),
        ("TB1-PE", "PE"),
        ("TB1-2", "2"),
        ("TB1-5", "5"),
    ]

    # Live-to-PE jumper across the inserted NEMA PE block is still rejected; PE-to-PE is allowed.
    try:
        s.jumper_terminals(["TB1-1", "TB1-PE"])
    except ValueError as exc:
        assert "TB1-PE" in str(exc)
    else:
        raise AssertionError("expected live-to-PE jumper to be rejected")

    second = s.add_terminal("TB1", library_id="iec.terminals.pe_4", after="TB1-PE")
    assert second["ref"] == "TB1-PE2"
    jumped = s.jumper_terminals(["TB1-PE", "TB1-PE2"])
    assert jumped["refs"] == ["TB1-PE", "TB1-PE2"]


def test_terminal_strip_dialog_default_name_helper() -> None:
    _qt_app()
    dlg_default = TerminalStripDialog([])
    assert dlg_default.strip_name() == "X1"
    dlg_default.close()

    dlg_nema = TerminalStripDialog([], default_name="TB1")
    assert dlg_nema.strip_name() == "TB1"
    dlg_nema.close()
