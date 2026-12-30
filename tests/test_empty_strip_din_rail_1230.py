"""Regression tests for empty terminal-strip sheets (no stray DIN rail or accessory-only blocks)."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.main import app as cli_app
from panelcad.core.models import Rail, Sheet
from panelcad.core.terminal_strip import layout_terminal_strip
from panelcad.gui.main_window import MainWindow
from panelcad.gui.strip_canvas import StripBlockItem, StripJumperItem, StripSceneItem
from panelcad.render.svg import sheet_to_svg
from panelcad.render.terminal_strip import (
    LEGEND,
    MIN_TAG_MM,
    PE_FILL,
    RAIL_EDGE,
    RAIL_FILL,
    drawn_block_refs,
    layout_physical_pages,
    model_block_refs,
    physical_scene_for_sheet,
    rects_overlap,
    text_rects,
)


def _qt_app() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def _assert_clean_empty_scene(
    scene: dict,
    *,
    expected_title: str,
    expected_note: str,
) -> None:
    assert scene["rails"] == []
    assert scene["blocks"] == []
    assert scene["jumpers"] == []
    assert scene["groups"] == []

    texts = scene["texts"]
    titles = [label["text"] for label in texts if label["role"] == "title"]
    notes = [label["text"] for label in texts if label["role"] == "note"]
    legend_texts = [label["text"] for label in texts if label["role"] == "legend"]
    roles = {label["role"] for label in texts}

    assert titles == [expected_title]
    assert notes == [expected_note]
    assert legend_texts
    assert legend_texts == list(scene["legend"])
    joined_legend = " ".join(legend_texts)
    for sentence in LEGEND:
        assert sentence in joined_legend

    assert roles == {"title", "note", "legend"}
    all_text_values = {label["text"] for label in texts}
    assert scene["rail_name"] not in all_text_values
    assert "TS35" not in all_text_values
    assert "Internal" not in all_text_values
    assert "Field" not in all_text_values
    assert "STOP" not in all_text_values
    assert "END" not in all_text_values
    assert "PART" not in all_text_values

    rects = text_rects(scene)
    for i, left in enumerate(rects):
        for right in rects[i + 1 :]:
            assert not rects_overlap(left, right, gap=0.05), (left, right)


def _assert_clean_empty_svg(
    svg: str,
    *,
    expected_title: str,
    expected_note: str,
) -> None:
    lower = svg.lower()
    assert expected_title in svg
    assert expected_note in svg
    assert "panel-side" in svg
    assert RAIL_FILL.lower() not in lower
    assert RAIL_EDGE.lower() not in lower
    for stray in (">TS35<", ">STOP<", ">END<", ">PART<", ">Internal<", ">Field<"):
        assert stray not in svg


@pytest.mark.parametrize(
    ("standard", "strip_name", "prefix"),
    [
        ("IEC", "X1", "iec."),
        ("NEMA/ANSI", "TB1", "nema."),
    ],
)
def test_fresh_empty_strip_renders_clean_empty_state_and_recovers_on_first_terminal(
    tmp_path: Path,
    standard: str,
    strip_name: str,
    prefix: str,
) -> None:
    session = Session.create(f"Fresh {standard} strip")
    session.set_title_block(standard=standard)
    opened = session.open_terminal_strip(strip_name)

    # Project model keeps its end stops and end plates intact.
    item_kinds = [item["kind"] for item in opened["items"]]
    assert item_kinds == ["end_stop", "end_plate", "end_plate", "end_stop"]
    assert all(str(item["library_id"]).startswith(prefix) for item in opened["items"])

    sheet = session.project.sheet(opened["sheet"])
    scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
    _assert_clean_empty_scene(
        scene,
        expected_title=f"Terminal strip {strip_name}",
        expected_note="No terminals on this sheet.",
    )
    assert drawn_block_refs(session.project, session.catalog) == []
    assert model_block_refs(session.project, session.catalog) == []

    # Direct SVG export has no DIN rail fill/edge primitives or stray labels.
    svg = sheet_to_svg(sheet, session.catalog, session.project)
    _assert_clean_empty_svg(
        svg,
        expected_title=f"Terminal strip {strip_name}",
        expected_note="No terminals on this sheet.",
    )

    # CLI `panelcad print --svg` reproduces the same clean empty SVG.
    proj_path = tmp_path / f"empty_{strip_name.lower()}.pcad.yaml"
    svg_path = tmp_path / f"empty_{strip_name.lower()}.svg"
    session.save(proj_path)
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["print", str(proj_path), "--svg", str(svg_path), "--sheet", sheet.id],
    )
    assert res.exit_code == 0, res.output
    _assert_clean_empty_svg(
        svg_path.read_text(encoding="utf-8"),
        expected_title=f"Terminal strip {strip_name}",
        expected_note="No terminals on this sheet.",
    )

    # DXF export also omits RAIL and DEVICES entities for the empty strip.
    dxf_path = tmp_path / f"empty_{strip_name.lower()}.dxf"
    session.export_dxf(dxf_path, sheet_id=sheet.id)
    doc = ezdxf.readfile(str(dxf_path))
    layers = {ent.dxf.layer for ent in doc.modelspace()}
    assert "RAIL" not in layers
    assert "DEVICES" not in layers

    # Adding the first terminal restores the normal populated drawing with end hardware.
    added = session.add_terminal(strip_name)
    populated = physical_scene_for_sheet(session.project, session.catalog, sheet)
    assert len(populated["rails"]) == 1
    assert [block["kind"] for block in populated["blocks"]] == [
        "end_stop",
        "end_plate",
        "terminal",
        "end_plate",
        "end_stop",
    ]
    assert added["ref"] in [block["ref"] for block in populated["blocks"]]
    assert any(label["role"] == "rail" and label["text"] == "TS35" for label in populated["texts"])
    assert any(label["role"] == "side" and label["text"] == "Internal" for label in populated["texts"])
    assert any(label["role"] == "side" and label["text"] == "Field" for label in populated["texts"])
    pop_svg = sheet_to_svg(sheet, session.catalog, session.project)
    assert RAIL_FILL.lower() in pop_svg.lower()
    assert RAIL_EDGE.lower() in pop_svg.lower()
    assert added["ref"] in pop_svg


@pytest.mark.parametrize(
    ("standard", "strip_name", "term_lib"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5"),
    ],
)
def test_strip_with_all_terminals_removed_leaves_hardware_and_renders_empty_state(
    standard: str,
    strip_name: str,
    term_lib: str,
) -> None:
    session = Session.create(f"Cleared {standard} strip")
    session.set_title_block(standard=standard)
    panel = session.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    panel.rails = [Rail(id="r1", x=40.0, y=80.0, length_mm=300.0)]
    session.place(term_lib, ref=f"{strip_name}-1", x=40.0, y=30.0, snap=False)
    session.place(term_lib, ref=f"{strip_name}-2", x=40.0, y=60.0, snap=False)
    opened = session.open_terminal_strip(strip_name)
    session.add_strip_accessory(strip_name, "partition", after=f"{strip_name}-1")

    sheet = session.project.sheet(opened["sheet"])
    before = physical_scene_for_sheet(session.project, session.catalog, sheet)
    assert len(before["rails"]) == 1
    assert len(before["blocks"]) == 7

    # Remove all terminals; end stops, end plates, and partition remain in the model.
    session.delete_strip_component(f"{strip_name}-1")
    session.delete_strip_component(f"{strip_name}-2")

    remaining = layout_terminal_strip(session.project, session.catalog, strip_name)["items"]
    assert remaining
    assert all(item["kind"] != "terminal" for item in remaining)
    assert [item["kind"] for item in remaining].count("end_stop") == 2
    assert [item["kind"] for item in remaining].count("end_plate") == 2

    scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
    _assert_clean_empty_scene(
        scene,
        expected_title=f"Terminal strip {strip_name}",
        expected_note="No terminals on this sheet.",
    )
    svg = sheet_to_svg(sheet, session.catalog, session.project)
    _assert_clean_empty_svg(
        svg,
        expected_title=f"Terminal strip {strip_name}",
        expected_note="No terminals on this sheet.",
    )


def test_unassigned_and_bare_named_terminal_sheets_stay_clean() -> None:
    unassigned = Session.create("Unassigned terminal sheet")
    blank_sheet = unassigned.add_sheet("terminals", title="Terminals", kind="terminal", make_active=False)
    blank_scene = physical_scene_for_sheet(unassigned.project, unassigned.catalog, blank_sheet)
    _assert_clean_empty_scene(
        blank_scene,
        expected_title="Terminal strip",
        expected_note="Open a strip to draw the rail and the blocks.",
    )
    _assert_clean_empty_svg(
        sheet_to_svg(blank_sheet, unassigned.catalog, unassigned.project),
        expected_title="Terminal strip",
        expected_note="Open a strip to draw the rail and the blocks.",
    )

    named_bare = Session.create("Named bare strip sheet")
    bare_sheet = Sheet(id="strip-x9", title="Terminal strip X9", kind="terminal", strip="X9")
    named_bare.project.sheets.append(bare_sheet)
    bare_scene = physical_scene_for_sheet(named_bare.project, named_bare.catalog, bare_sheet)
    _assert_clean_empty_scene(
        bare_scene,
        expected_title="Terminal strip X9",
        expected_note="No terminals on this sheet.",
    )
    _assert_clean_empty_svg(
        sheet_to_svg(bare_sheet, named_bare.catalog, named_bare.project),
        expected_title="Terminal strip X9",
        expected_note="No terminals on this sheet.",
    )


def test_shared_sheet_family_drops_only_empty_strips_or_shows_empty_state() -> None:
    # 1. Unnamed board sheet sharing an empty strip (X1 accessories only) and a populated strip (X2).
    mixed = Session.create("Shared board mixed")
    mixed.place(
        "iec.accessories.end_stop",
        ref="XS1",
        x=0.0,
        y=0.0,
        properties={"strip": "X1", "accessory": "end_stop", "end": "left"},
        snap=False,
    )
    mixed.place(
        "iec.accessories.end_plate",
        ref="XP1",
        x=0.0,
        y=0.0,
        properties={"strip": "X1", "accessory": "end_plate", "end": "left"},
        snap=False,
    )
    mixed.place("iec.terminals.x_2p5", ref="X2-1", x=40.0, y=30.0, snap=False)
    mixed.place("iec.terminals.x_2p5", ref="X2-2", x=40.0, y=60.0, snap=False)
    mixed.place(
        "iec.accessories.end_stop",
        ref="XS2",
        x=0.0,
        y=0.0,
        properties={"strip": "X2", "accessory": "end_stop", "end": "left"},
        snap=False,
    )
    board = mixed.add_sheet("terminals", title="Terminals", kind="terminal", make_active=False)

    scene = physical_scene_for_sheet(mixed.project, mixed.catalog, board)
    assert [group["strip"] for group in scene["groups"]] == ["X2"]
    assert len(scene["rails"]) == 1
    assert scene["rails"][0]["strip"] == "X2"
    assert [block["ref"] for block in scene["blocks"]] == ["XS2", "X2-1", "X2-2"]
    assert drawn_block_refs(mixed.project, mixed.catalog) == ["XS2", "X2-1", "X2-2"]
    assert model_block_refs(mixed.project, mixed.catalog) == ["XS2", "X2-1", "X2-2"]

    # 2. Unnamed board sheet where all strips in the family are empty (accessories only).
    all_empty = Session.create("Shared board all empty")
    for strip_name, ref_prefix in (("X1", "A"), ("X2", "B")):
        all_empty.place(
            "iec.accessories.end_stop",
            ref=f"XS{ref_prefix}",
            x=0.0,
            y=0.0,
            properties={"strip": strip_name, "accessory": "end_stop", "end": "left"},
            snap=False,
        )
        all_empty.place(
            "iec.accessories.end_plate",
            ref=f"XP{ref_prefix}",
            x=0.0,
            y=0.0,
            properties={"strip": strip_name, "accessory": "end_plate", "end": "right"},
            snap=False,
        )
    empty_board = all_empty.add_sheet("terminals", title="Terminals", kind="terminal", make_active=False)
    empty_scene = physical_scene_for_sheet(all_empty.project, all_empty.catalog, empty_board)
    _assert_clean_empty_scene(
        empty_scene,
        expected_title="Terminal strip",
        expected_note="No terminals on this sheet.",
    )
    _assert_clean_empty_svg(
        sheet_to_svg(empty_board, all_empty.catalog, all_empty.project),
        expected_title="Terminal strip",
        expected_note="No terminals on this sheet.",
    )

    # 3. Named board sheet (X1 empty, unassigned X2 populated) draws only X2.
    named_board = Session.create("Named board mixed")
    named_board.set_title_block(standard="IEC")
    named_board.open_terminal_strip("X1")
    named_board.place("iec.terminals.x_2p5", ref="X2-1", x=40.0, y=30.0, snap=False)
    x1_sheet = named_board.project.sheet("strip-x1")
    named_scene = physical_scene_for_sheet(named_board.project, named_board.catalog, x1_sheet)
    assert [group["strip"] for group in named_scene["groups"]] == ["X2"]
    assert [block["ref"] for block in named_scene["blocks"]] == ["X2-1"]
    assert len(named_scene["rails"]) == 1


@pytest.mark.parametrize(
    ("standard", "strip_name", "term_lib", "pe_lib"),
    [
        ("IEC", "X1", "iec.terminals.x_2p5", "iec.terminals.pe_4"),
        ("NEMA/ANSI", "TB1", "nema.terminals.x_2p5", "nema.terminals.pe"),
    ],
)
def test_populated_strips_unchanged_with_hardware_jumper_wires_and_pe(
    standard: str,
    strip_name: str,
    term_lib: str,
    pe_lib: str,
) -> None:
    session = Session.create(f"Populated {standard}")
    session.set_title_block(standard=standard)
    for idx in range(1, 5):
        session.place(term_lib, ref=f"{strip_name}-{idx}", x=40.0, y=20.0 + idx * 14.0, snap=False)
    session.place(pe_lib, ref=f"{strip_name}-PE", x=40.0, y=95.0, snap=False)
    session.set_wire_numbering(enabled=False)
    session.wire(f"{strip_name}-1.A", f"{strip_name}-2.A", number="101")
    session.wire(f"{strip_name}-1.B", f"{strip_name}-2.B", number="201")
    session.jumper_terminals([f"{strip_name}-1", f"{strip_name}-2"], group="J1")
    opened = session.open_terminal_strip(strip_name)
    part = session.add_strip_accessory(strip_name, "partition", after=f"{strip_name}-3")

    sheet = session.project.sheet(opened["sheet"])
    scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
    layout = layout_terminal_strip(session.project, session.catalog, strip_name)

    expected_refs = [item["ref"] for item in layout["items"]]
    expected_kinds = [
        "end_stop",
        "end_plate",
        "terminal",
        "terminal",
        "terminal",
        "partition",
        "terminal",
        "terminal",
        "end_plate",
        "end_stop",
    ]
    assert [block["ref"] for block in scene["blocks"]] == expected_refs
    assert [block["kind"] for block in scene["blocks"]] == expected_kinds
    assert part["ref"] in expected_refs
    assert drawn_block_refs(session.project, session.catalog) == expected_refs
    assert model_block_refs(session.project, session.catalog) == expected_refs

    # Rail count and geometry stay intact.
    assert len(scene["rails"]) == 1
    rail = scene["rails"][0]
    first_blk = scene["blocks"][0]
    last_blk = scene["blocks"][-1]
    assert rail["strip"] == strip_name
    assert rail["label"] == "TS35"
    assert rail["h"] > 0.0 and rail["lip"] > 0.0
    assert rail["x"] <= first_blk["x"] + 1e-6
    assert rail["x"] + rail["w"] >= last_blk["x"] + last_blk["w"] - 1e-6
    assert rail["y"] - rail["lip"] > first_blk["y"] + first_blk["h"]

    # Jumper, PE block, wire labels, side labels, and rail label are all rendered.
    assert len(scene["jumpers"]) == 1
    assert scene["jumpers"][0]["id"] == "J1"
    assert scene["jumpers"][0]["refs"] == [f"{strip_name}-1", f"{strip_name}-2"]

    pe_blk = next(block for block in scene["blocks"] if block["ref"] == f"{strip_name}-PE")
    assert pe_blk["pe"] is True
    assert pe_blk["fill"].lower() == PE_FILL.lower()
    assert len(pe_blk["ground"]) == 3

    assert any(label["role"] == "rail" and label["text"] == "TS35" for label in scene["texts"])
    assert any(label["role"] == "side" and label["text"] == "Internal" for label in scene["texts"])
    assert any(label["role"] == "side" and label["text"] == "Field" for label in scene["texts"])
    assert any(label["role"] == "panel" and label["text"] == "101" for label in scene["texts"])
    assert any(label["role"] == "field" and label["text"] == "201" for label in scene["texts"])
    assert any(label["role"] == "mark" and label["text"] == "STOP" for label in scene["texts"])
    assert any(label["role"] == "mark" and label["text"] == "END" for label in scene["texts"])
    assert any(label["role"] == "mark" and label["text"] == "PART" for label in scene["texts"])

    rects = text_rects(scene)
    for i, left in enumerate(rects):
        for right in rects[i + 1 :]:
            assert not rects_overlap(left, right, gap=0.05), (left, right)

    svg = sheet_to_svg(sheet, session.catalog, session.project)
    assert f"Terminal strip {strip_name}" in svg
    assert RAIL_FILL.lower() in svg.lower()
    assert RAIL_EDGE.lower() in svg.lower()
    assert "TS35" in svg
    assert "J1" in svg


def test_populated_continuation_sheets_render_all_blocks_and_rails_unchanged() -> None:
    session = Session.create("Continued NEMA strip")
    session.set_title_block(standard="NEMA/ANSI")
    session.place("nema.terminals.x_2p5", ref="TB1-1", x=40.0, y=20.0, snap=False)
    opened = session.open_terminal_strip("TB1")
    first_sheet = session.project.sheet(opened["sheet"])
    first_sheet.page.size = "custom"
    first_sheet.page.width_mm = 110.0
    first_sheet.page.height_mm = 180.0
    for _ in range(19):
        session.add_terminal("TB1")
    session.jumper_terminals(["TB1-1", "TB1-2"], group="J1")
    session.open_terminal_strip("TB1")

    pages = layout_physical_pages(session.project, session.catalog, first_sheet, fit_pages=None)
    assert len(pages) >= 2
    sheets = [
        sheet
        for sheet in session.project.sheets
        if sheet.kind == "terminal" and sheet.strip == "TB1"
    ]
    assert len(sheets) == len(pages)

    drawn: list[str] = []
    for sheet in sheets:
        scene = physical_scene_for_sheet(session.project, session.catalog, sheet)
        assert len(scene["rails"]) >= 1
        assert scene["blocks"]
        assert float(scene["tag_size"]) + 1e-6 >= MIN_TAG_MM
        drawn.extend(block["ref"] for block in scene["blocks"])
        rects = text_rects(scene)
        for i, left in enumerate(rects):
            for right in rects[i + 1 :]:
                assert not rects_overlap(left, right, gap=0.02), (left, right)

    model = model_block_refs(session.project, session.catalog)
    assert drawn == model
    assert drawn_block_refs(session.project, session.catalog) == model


def test_empty_strip_keeps_panel_packing_intact_and_gui_canvas_clean() -> None:
    app = _qt_app()
    session = Session.create("Empty GUI and panel")
    session.set_title_block(standard="IEC")
    panel = session.add_sheet("enclosure", title="Enclosure", kind="panel_layout", make_active=False)
    panel.rails = [Rail(id="r1", x=40.0, y=80.0, length_mm=300.0)]
    session.open_terminal_strip("X1")

    # End hardware components remain intact in the project model and panel packing is unchanged.
    model_x1 = [
        comp
        for sh in session.project.sheets
        for comp in sh.components
        if str(comp.properties.get("strip") or "") == "X1"
    ]
    assert sorted(str(comp.properties.get("accessory") or "") for comp in model_x1) == [
        "end_plate",
        "end_plate",
        "end_stop",
        "end_stop",
    ]
    packed = [comp for comp in panel.components if str(comp.properties.get("strip") or "") == "X1"]
    assert [str(comp.properties.get("accessory") or "") for comp in sorted(packed, key=lambda c: c.x)] == [
        "end_stop",
        "end_stop",
    ]

    # GUI canvas on strip-x1 draws only the empty scene with zero selectable strip blocks.
    window = MainWindow(session)
    try:
        window.show()
        app.processEvents()
        window._refresh_from_session(fit=True)
        app.processEvents()
        items = window.canvas.scene.items()
        assert any(isinstance(item, StripSceneItem) for item in items)
        assert not any(isinstance(item, StripBlockItem) for item in items)
        assert not any(isinstance(item, StripJumperItem) for item in items)
        assert window.canvas._strip_caption == "terminal strip X1  ·  0 terminals"
    finally:
        window.close()
