from __future__ import annotations

import csv
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from panelcad.api.session import Session
from panelcad.core.models import (
    Component,
    Enclosure,
    Project,
    Rail,
    Sheet,
    Wire,
)
from panelcad.core.panel_wiring import (
    WIRE_BY_WIRE_COLUMNS,
    build_wire_by_wire_schedule,
    export_wire_by_wire_csv,
    find_layout_sheet,
    mark_wire_installed,
    route_panel_wires,
)
from panelcad.gui.wiring_walkthrough import WiringWalkthroughPanel

REPO_ROOT = Path(__file__).resolve().parents[1]
DOL_PANEL_EXAMPLE = REPO_ROOT / "examples" / "panels" / "01_dol_motor_starter.pcad.yaml"
BOOSTER_PANEL_EXAMPLE = REPO_ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"
PREFIXED_DOL_EXAMPLE = REPO_ROOT / "examples" / "dol_starter.pcad.yaml"


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _table_done_count(panel: WiringWalkthroughPanel) -> int:
    return sum(
        1
        for row_idx in range(panel.table.rowCount())
        if panel.table.item(row_idx, 8) is not None and panel.table.item(row_idx, 8).text() == "DONE"
    )


def _build_layout_wires_project(wires: list[Wire]) -> Project:
    """Build a minimal schematic + panel layout project for deterministic wiring tests."""
    sch = Sheet(
        id="s1",
        title="Main Schematic",
        kind="schematic",
        components=[
            Component(id="CB1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=40.0),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=100.0, y=40.0),
            Component(id="F1", library_id="iec.protection.overload_9a", x=160.0, y=40.0),
        ],
        wires=wires,
    )
    lay = Sheet(
        id="layout1",
        title="Backpanel Layout",
        kind="layout",
        enclosure=Enclosure(
            x=20.0,
            y=60.0,
            width_mm=400.0,
            height_mm=400.0,
            depth_mm=200.0,
            draw_scale=0.5,
        ),
        rails=[Rail(id="din1", x=40.0, y=120.0, length_mm=160.0, height_mm=14.0)],
        components=[
            Component(id="CB1", library_id="iec.breakers.mcb_3p_32a", x=55.0, y=110.0, scale=0.5),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=100.0, y=110.0, scale=0.5),
            Component(id="F1", library_id="iec.protection.overload_9a", x=145.0, y=110.0, scale=0.5),
        ],
        properties={
            "layout_items": [
                {
                    "id": "wt-top",
                    "kind": "duct",
                    "x": 30.0,
                    "y": 80.0,
                    "length_mm": 180.0,
                    "width_mm": 16.0,
                    "orientation": "h",
                },
                {
                    "id": "wt-mid",
                    "kind": "duct",
                    "x": 30.0,
                    "y": 170.0,
                    "length_mm": 180.0,
                    "width_mm": 16.0,
                    "orientation": "h",
                },
                {
                    "id": "wt-left",
                    "kind": "duct",
                    "x": 30.0,
                    "y": 80.0,
                    "length_mm": 110.0,
                    "width_mm": 16.0,
                    "orientation": "v",
                },
                {
                    "id": "wt-right",
                    "kind": "duct",
                    "x": 194.0,
                    "y": 80.0,
                    "length_mm": 110.0,
                    "width_mm": 16.0,
                    "orientation": "v",
                },
            ]
        },
    )
    return Project(name="Installed Wire Collision Test", sheets=[sch, lay])


@pytest.mark.parametrize(
    ("step_idx", "expected_wire_number"),
    [
        (0, "1"),
        (1, "2"),
        (2, "3"),
        (5, "6"),
        (6, "10"),
    ],
)
def test_consecutive_numeric_wires_dol_motor_starter_no_step_collision(
    step_idx: int,
    expected_wire_number: str,
) -> None:
    # By integer step index
    session_by_step = Session.open(DOL_PANEL_EXAMPLE)
    initial_routes = route_panel_wires(session_by_step)
    assert initial_routes[step_idx].wire_number == expected_wire_number

    assert mark_wire_installed(session_by_step, step_idx, installed=True) is True
    routes_after_step = route_panel_wires(session_by_step)
    installed_after_step = [r for r in routes_after_step if r.installed]
    expected_steps = [r.step_index for r in routes_after_step if r.wire_number == expected_wire_number]
    assert [r.step_index for r in installed_after_step] == expected_steps
    assert find_layout_sheet(session_by_step.project).properties["installed_wires"] == [
        expected_wire_number
    ]

    # By string wire number
    session_by_num = Session.open(DOL_PANEL_EXAMPLE)
    assert mark_wire_installed(session_by_num, expected_wire_number, installed=True) is True
    routes_after_num = route_panel_wires(session_by_num)
    installed_after_num = [r for r in routes_after_num if r.installed]
    assert [r.step_index for r in installed_after_num] == expected_steps
    assert find_layout_sheet(session_by_num.project).properties["installed_wires"] == [
        expected_wire_number
    ]

    # Specifically confirm wire 2 does not mark step index 2 (wire 3, Q1:6 -> K1:L3)
    if expected_wire_number == "2":
        wire3 = routes_after_step[2]
        assert wire3.wire_number == "3"
        assert wire3.from_endpoint == "Q1:6"
        assert wire3.to_endpoint == "K1:L3"
        assert wire3.installed is False


@pytest.mark.parametrize(
    ("step_idx", "expected_wire_number"),
    [
        (0, "11"),
        (1, "12"),
        (4, "15"),
        (11, "26"),
    ],
)
def test_numeric_wires_booster_pump_panel_no_step_collision(
    step_idx: int,
    expected_wire_number: str,
) -> None:
    # By integer step index
    session_by_step = Session.open(BOOSTER_PANEL_EXAMPLE)
    initial_routes = route_panel_wires(session_by_step)
    assert initial_routes[step_idx].wire_number == expected_wire_number

    assert mark_wire_installed(session_by_step, step_idx, installed=True) is True
    routes_after_step = route_panel_wires(session_by_step)
    installed_after_step = [r for r in routes_after_step if r.installed]
    expected_steps = [r.step_index for r in routes_after_step if r.wire_number == expected_wire_number]
    assert [r.step_index for r in installed_after_step] == expected_steps

    # By string wire number
    session_by_num = Session.open(BOOSTER_PANEL_EXAMPLE)
    assert mark_wire_installed(session_by_num, expected_wire_number, installed=True) is True
    routes_after_num = route_panel_wires(session_by_num)
    installed_after_num = [r for r in routes_after_num if r.installed]
    assert [r.step_index for r in installed_after_num] == expected_steps

    # Specifically confirm wire 11 does not mark step index 11 (wire 26)
    if expected_wire_number == "11":
        wire26 = routes_after_step[11]
        assert wire26.wire_number == "26"
        assert wire26.installed is False


def test_prefixed_wires_dol_starter_stay_correct() -> None:
    session_by_num = Session.open(PREFIXED_DOL_EXAMPLE)
    assert mark_wire_installed(session_by_num, "W2", installed=True) is True
    routes_num = route_panel_wires(session_by_num)
    assert [r.wire_number for r in routes_num if r.installed] == ["W2"]
    assert find_layout_sheet(session_by_num.project).properties["installed_wires"] == ["W2"]

    assert mark_wire_installed(session_by_num, "W2", installed=False) is True
    assert [r for r in route_panel_wires(session_by_num) if r.installed] == []
    assert "installed_wires" not in find_layout_sheet(session_by_num.project).properties

    session_by_step = Session.open(PREFIXED_DOL_EXAMPLE)
    assert mark_wire_installed(session_by_step, 0, installed=True) is True
    routes_step = route_panel_wires(session_by_step)
    assert [r.wire_number for r in routes_step if r.installed] == ["W2"]


def test_mark_and_unmark_by_wire_id() -> None:
    session = Session.open(DOL_PANEL_EXAMPLE)
    initial = route_panel_wires(session)
    wire2 = initial[1]
    assert wire2.wire_number == "2"

    assert mark_wire_installed(session, wire2.wire_id, installed=True) is True
    routes = route_panel_wires(session)
    assert [r.wire_number for r in routes if r.installed] == ["2"]
    assert routes[2].installed is False
    assert find_layout_sheet(session.project).properties["installed_wires"] == ["2"]

    assert mark_wire_installed(session, wire2.wire_id, installed=False) is True
    assert [r for r in route_panel_wires(session) if r.installed] == []
    assert "installed_wires" not in find_layout_sheet(session.project).properties

    prefixed = Session.open(PREFIXED_DOL_EXAMPLE)
    w2_route = route_panel_wires(prefixed)[0]
    assert w2_route.wire_number == "W2"
    assert mark_wire_installed(prefixed, w2_route.wire_id, installed=True) is True
    assert [r.wire_number for r in route_panel_wires(prefixed) if r.installed] == ["W2"]
    assert mark_wire_installed(prefixed, w2_route.wire_id, installed=False) is True
    assert [r for r in route_panel_wires(prefixed) if r.installed] == []


def test_unmark_collision_wire_and_legacy_wire_id_or_endpoint_tokens() -> None:
    # 1. Unmarking wire 3 (step index 2) when wire 2 is installed must clear wire 3
    #    without removing wire 2, and never stay stuck DONE.
    session = Session.open(DOL_PANEL_EXAMPLE)
    assert mark_wire_installed(session, 1, installed=True) is True
    assert mark_wire_installed(session, 2, installed=True) is True
    routes_both = route_panel_wires(session)
    assert [r.wire_number for r in routes_both if r.installed] == ["2", "3"]

    assert mark_wire_installed(session, 2, installed=False) is True
    routes_after_unmark = route_panel_wires(session)
    assert [r.wire_number for r in routes_after_unmark if r.installed] == ["2"]
    assert routes_after_unmark[2].installed is False
    assert find_layout_sheet(session.project).properties["installed_wires"] == ["2"]

    # Unmarking wire 3 again when it is not installed must leave wire 2 untouched.
    assert mark_wire_installed(session, 2, installed=False) is True
    assert [r.wire_number for r in route_panel_wires(session) if r.installed] == ["2"]

    # 2. Legacy stored token using wire_id clears on unmark without clearing other wires.
    sheet = find_layout_sheet(session.project)
    wire2 = routes_after_unmark[1]
    sheet.properties["installed_wires"] = ["1", wire2.wire_id]
    routes_wid = route_panel_wires(session)
    assert [r.wire_number for r in routes_wid if r.installed] == ["1", "2"]

    assert mark_wire_installed(session, 1, installed=False) is True
    routes_wid_after = route_panel_wires(session)
    assert [r.wire_number for r in routes_wid_after if r.installed] == ["1"]
    assert sheet.properties["installed_wires"] == ["1"]

    # 3. Legacy stored token using endpoint pair clears on unmark without clearing other wires.
    ep2 = f"{wire2.from_endpoint}->{wire2.to_endpoint}"
    sheet.properties["installed_wires"] = ["1", ep2]
    routes_ep = route_panel_wires(session)
    assert [r.wire_number for r in routes_ep if r.installed] == ["1", "2"]

    assert mark_wire_installed(session, 1, installed=False) is True
    routes_ep_after = route_panel_wires(session)
    assert [r.wire_number for r in routes_ep_after if r.installed] == ["1"]
    assert sheet.properties["installed_wires"] == ["1"]

    # 4. Integer YAML token [2] behaves identically to ["2"] and never marks step index 2.
    sheet.properties["installed_wires"] = [2]
    routes_int = route_panel_wires(session)
    assert [r.wire_number for r in routes_int if r.installed] == ["2"]
    assert routes_int[2].installed is False
    assert mark_wire_installed(session, 1, installed=False) is True
    assert [r for r in route_panel_wires(session) if r.installed] == []
    assert "installed_wires" not in sheet.properties


def test_exact_wire_number_precedence_over_wire_id_and_endpoint_pair() -> None:
    project = _build_layout_wires_project(
        [
            Wire(
                id="a",
                number="w-2",
                gauge="14 AWG",
                color="BK",
                type="MTW",
                frm="CB1.2",
                to="K1.L1",
            ),
            Wire(
                id="b",
                number="2",
                gauge="14 AWG",
                color="RD",
                type="MTW",
                frm="CB1.4",
                to="K1.L2",
            ),
            Wire(
                id="c",
                number="CB1:6->K1:L3",
                gauge="14 AWG",
                color="BU",
                type="MTW",
                frm="K1.T1",
                to="F1.1",
            ),
            Wire(
                id="d",
                number="4",
                gauge="14 AWG",
                color="WH",
                type="MTW",
                frm="CB1.6",
                to="K1.L3",
            ),
        ]
    )
    session = Session(project)
    sheet = find_layout_sheet(session.project)
    initial = route_panel_wires(session)
    assert len(initial) == 4

    route_num_w2 = next(r for r in initial if r.wire_number == "w-2")
    route_id_w2 = next(r for r in initial if r.wire_id == "w-2")
    assert route_num_w2.step_index != route_id_w2.step_index

    route_num_ep = next(r for r in initial if r.wire_number == "CB1:6->K1:L3")
    route_ep_target = next(
        r for r in initial if f"{r.from_endpoint}->{r.to_endpoint}" == "CB1:6->K1:L3"
    )
    assert route_num_ep.step_index != route_ep_target.step_index

    # Stored token "w-2" equals a current wire number, so it must match ONLY that wire,
    # never the different route whose wire_id is "w-2".
    assert mark_wire_installed(session, "w-2", installed=True) is True
    routes = route_panel_wires(session)
    assert [r.step_index for r in routes if r.installed] == [route_num_w2.step_index]
    assert routes[route_id_w2.step_index].installed is False

    # Unmarking the route whose wire_id is "w-2" must NOT remove "w-2".
    assert mark_wire_installed(session, route_id_w2.step_index, installed=False) is True
    assert sheet.properties["installed_wires"] == ["w-2"]
    assert [r.step_index for r in route_panel_wires(session) if r.installed] == [
        route_num_w2.step_index
    ]

    # Stored token "CB1:6->K1:L3" equals a current wire number, so it must match ONLY
    # that wire, never the different route with endpoint pair "CB1:6->K1:L3".
    assert mark_wire_installed(session, route_num_ep.step_index, installed=True) is True
    routes_ep = route_panel_wires(session)
    assert {r.step_index for r in routes_ep if r.installed} == {
        route_num_w2.step_index,
        route_num_ep.step_index,
    }
    assert routes_ep[route_ep_target.step_index].installed is False

    # Unmarking the route with endpoint pair "CB1:6->K1:L3" must NOT remove that token.
    assert mark_wire_installed(session, route_ep_target.step_index, installed=False) is True
    assert sorted(sheet.properties["installed_wires"]) == ["CB1:6->K1:L3", "w-2"]
    assert {r.step_index for r in route_panel_wires(session) if r.installed} == {
        route_num_w2.step_index,
        route_num_ep.step_index,
    }

    # Unmarking the actual wires clears their tokens cleanly.
    assert mark_wire_installed(session, route_num_w2.step_index, installed=False) is True
    assert [r.step_index for r in route_panel_wires(session) if r.installed] == [
        route_num_ep.step_index
    ]
    assert mark_wire_installed(session, route_num_ep.step_index, installed=False) is True
    assert [r for r in route_panel_wires(session) if r.installed] == []


def test_duplicate_conductors_sharing_one_wire_number() -> None:
    project = _build_layout_wires_project(
        [
            Wire(
                id="dup-a",
                number="2",
                gauge="14 AWG",
                color="BK",
                type="MTW",
                frm="CB1.2",
                to="K1.L1",
            ),
            Wire(
                id="dup-b",
                number="2",
                gauge="14 AWG",
                color="BK",
                type="MTW",
                frm="CB1.4",
                to="K1.L2",
            ),
            Wire(
                id="other-c",
                number="3",
                gauge="14 AWG",
                color="BU",
                type="MTW",
                frm="CB1.6",
                to="K1.L3",
            ),
            Wire(
                id="other-d",
                number="4",
                gauge="18 AWG",
                color="WH",
                type="MTW",
                frm="K1.T1",
                to="F1.1",
            ),
        ]
    )
    session = Session(project)

    assert mark_wire_installed(session, 0, installed=True) is True
    sched = build_wire_by_wire_schedule(session)
    assert [r.step_index for r in sched.rows if r.installed] == [0, 1]
    assert sched.installed_wires == 2
    assert sched.rows[2].wire_number == "3"
    assert sched.rows[2].installed is False

    # Unmarking via the second conductor clears the shared wire number.
    assert mark_wire_installed(session, 1, installed=False) is True
    sched_after = build_wire_by_wire_schedule(session)
    assert sched_after.installed_wires == 0
    assert [r for r in sched_after.rows if r.installed] == []


def test_save_and_reopen_preserves_installed_without_step_collision(tmp_path: Path) -> None:
    dol_session = Session.open(DOL_PANEL_EXAMPLE)
    assert mark_wire_installed(dol_session, 1, installed=True) is True
    saved_dol = tmp_path / "dol_saved.pcad.yaml"
    dol_session.save(saved_dol)

    reopened_dol = Session.open(saved_dol)
    sched_dol = build_wire_by_wire_schedule(reopened_dol)
    assert find_layout_sheet(reopened_dol.project).properties["installed_wires"] == ["2"]
    assert [r.wire_number for r in sched_dol.rows if r.installed] == ["2"]
    assert sched_dol.rows[2].wire_number == "3"
    assert sched_dol.rows[2].installed is False
    assert sched_dol.installed_wires == 1

    booster_session = Session.open(BOOSTER_PANEL_EXAMPLE)
    assert mark_wire_installed(booster_session, "11", installed=True) is True
    saved_booster = tmp_path / "booster_saved.pcad.yaml"
    booster_session.save(saved_booster)

    reopened_booster = Session.open(saved_booster)
    sched_booster = build_wire_by_wire_schedule(reopened_booster)
    assert find_layout_sheet(reopened_booster.project).properties["installed_wires"] == ["11"]
    assert [r.wire_number for r in sched_booster.rows if r.installed] == ["11"]
    assert sched_booster.rows[11].wire_number == "26"
    assert sched_booster.rows[11].installed is False
    assert sched_booster.installed_wires == 1


def test_csv_export_installed_column(tmp_path: Path) -> None:
    dol_session = Session.open(DOL_PANEL_EXAMPLE)
    assert mark_wire_installed(dol_session, 1, installed=True) is True
    dol_csv = export_wire_by_wire_csv(dol_session, tmp_path / "dol_wbw.csv")
    with dol_csv.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == list(WIRE_BY_WIRE_COLUMNS)
        rows = list(reader)

    yes_rows = [row for row in rows if row["installed"] == "Yes"]
    assert [row["wire_number"] for row in yes_rows] == ["2"]
    wire3_row = next(row for row in rows if row["wire_number"] == "3")
    assert wire3_row["from_tag"] == "Q1"
    assert wire3_row["from_pin"] == "6"
    assert wire3_row["to_tag"] == "K1"
    assert wire3_row["to_pin"] == "L3"
    assert wire3_row["installed"] == "No"

    booster_session = Session.open(BOOSTER_PANEL_EXAMPLE)
    assert mark_wire_installed(booster_session, 0, installed=True) is True
    booster_csv = export_wire_by_wire_csv(booster_session, tmp_path / "booster_wbw.csv")
    with booster_csv.open("r", encoding="utf-8", newline="") as handle:
        booster_rows = list(csv.DictReader(handle))

    assert [row["wire_number"] for row in booster_rows if row["installed"] == "Yes"] == ["11"]
    wire26_row = next(row for row in booster_rows if row["wire_number"] == "26")
    assert wire26_row["installed"] == "No"


def test_gui_wiring_walkthrough_checkbox_and_completed_count() -> None:
    _ensure_qapp()
    session = Session.open(DOL_PANEL_EXAMPLE)
    panel = WiringWalkthroughPanel(session)
    try:
        assert _table_done_count(panel) == 0
        assert build_wire_by_wire_schedule(session).installed_wires == 0

        # Check wire 2 (step index 1)
        panel.select_wire_step(1)
        assert panel.installed_check.isChecked() is False
        panel.installed_check.setChecked(True)

        assert panel.table.item(1, 8).text() == "DONE"
        assert panel.table.item(2, 8).text() == "TODO"
        assert _table_done_count(panel) == 1
        assert build_wire_by_wire_schedule(session).installed_wires == 1

        # Selecting step 2 (wire 3) must show unchecked; checking and unchecking clears it
        panel.select_wire_step(2)
        assert panel.installed_check.isChecked() is False
        panel.installed_check.setChecked(True)
        assert panel.table.item(2, 8).text() == "DONE"
        assert panel.table.item(3, 8).text() == "TODO"
        assert _table_done_count(panel) == 2
        assert build_wire_by_wire_schedule(session).installed_wires == 2

        panel.installed_check.setChecked(False)
        assert panel.installed_check.isChecked() is False
        assert panel.table.item(2, 8).text() == "TODO"
        assert panel.table.item(1, 8).text() == "DONE"
        assert _table_done_count(panel) == 1
        assert build_wire_by_wire_schedule(session).installed_wires == 1

        # Unchecking a wire marked by a legacy endpoint-pair token clears it via checkbox
        sheet = find_layout_sheet(session.project)
        wire3 = route_panel_wires(session)[2]
        sheet.properties["installed_wires"] = ["2", f"{wire3.from_endpoint}->{wire3.to_endpoint}"]
        panel.refresh()
        panel.select_wire_step(2)
        assert panel.installed_check.isChecked() is True
        assert _table_done_count(panel) == 2

        panel.installed_check.setChecked(False)
        assert panel.installed_check.isChecked() is False
        assert panel.table.item(2, 8).text() == "TODO"
        assert panel.table.item(1, 8).text() == "DONE"
        assert _table_done_count(panel) == 1
        assert sheet.properties["installed_wires"] == ["2"]
    finally:
        panel.close()


def test_checking_one_wire_increases_completed_count_by_only_its_conductors() -> None:
    _ensure_qapp()

    # 1. Shipped panels with numeric wire numbers
    for example_path in (DOL_PANEL_EXAMPLE, BOOSTER_PANEL_EXAMPLE):
        session = Session.open(example_path)
        panel = WiringWalkthroughPanel(session)
        try:
            routes = route_panel_wires(session)
            for idx, route in enumerate(routes):
                panel.select_wire_step(idx)
                if panel.installed_check.isChecked():
                    continue
                gui_before = _table_done_count(panel)
                sched_before = build_wire_by_wire_schedule(session).installed_wires
                expected_delta = sum(1 for r in routes if r.wire_number == route.wire_number)

                panel.installed_check.setChecked(True)

                gui_after = _table_done_count(panel)
                sched_after = build_wire_by_wire_schedule(session).installed_wires
                assert gui_after - gui_before == expected_delta
                assert sched_after - sched_before == expected_delta
        finally:
            panel.close()

    # 2. Duplicate conductors sharing one wire number
    dup_project = _build_layout_wires_project(
        [
            Wire(id="d1", number="2", gauge="14 AWG", color="BK", type="MTW", frm="CB1.2", to="K1.L1"),
            Wire(id="d2", number="2", gauge="14 AWG", color="BK", type="MTW", frm="CB1.4", to="K1.L2"),
            Wire(id="d3", number="3", gauge="14 AWG", color="BU", type="MTW", frm="CB1.6", to="K1.L3"),
            Wire(id="d4", number="4", gauge="18 AWG", color="WH", type="MTW", frm="K1.T1", to="F1.1"),
        ]
    )
    dup_session = Session(dup_project)
    dup_panel = WiringWalkthroughPanel(dup_session)
    try:
        dup_routes = route_panel_wires(dup_session)
        assert _table_done_count(dup_panel) == 0

        # Checking wire "2" (2 conductors) increases completed count by exactly 2, not 3
        dup_panel.select_wire_step(0)
        dup_panel.installed_check.setChecked(True)
        expected_dup = sum(1 for r in dup_routes if r.wire_number == "2")
        assert expected_dup == 2
        assert _table_done_count(dup_panel) == expected_dup
        assert build_wire_by_wire_schedule(dup_session).installed_wires == expected_dup
        assert dup_panel.table.item(2, 8).text() == "TODO"

        # Checking wire "3" (1 conductor) increases completed count by exactly 1
        dup_panel.select_wire_step(2)
        dup_panel.installed_check.setChecked(True)
        assert _table_done_count(dup_panel) == expected_dup + 1
        assert build_wire_by_wire_schedule(dup_session).installed_wires == expected_dup + 1
    finally:
        dup_panel.close()
