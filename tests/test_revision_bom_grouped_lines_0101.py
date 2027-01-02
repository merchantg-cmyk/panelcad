"""Regression tests for revision BOM comparison across grouped BOM lines."""

from __future__ import annotations

import pytest

from panelcad import Session
from panelcad.core.revisions import _compare_bom, compare_projects
from panelcad.io.bom import grouped_rows
from panelcad.render.revision_report import display_item

PB_LIB = "iec.operators.pb_no"
RELAY_LIB = "iec.relays.k_4co_24vdc"
MCB_LIB = "iec.breakers.mcb_3p_32a"

GREEN = "Start pushbutton, green"
BLUE = "Reset pushbutton, blue"
RED = "Stop pushbutton, red"
YELLOW = "Jog pushbutton, yellow"


def _place_pb(
    session: Session,
    ref: str,
    x: float,
    description: str,
    *,
    y: float = 40.0,
    extra: dict[str, str] | None = None,
) -> None:
    props: dict[str, str] = {"description": description}
    if extra:
        props.update(extra)
    session.place(PB_LIB, ref=ref, x=x, y=y, snap=False, properties=props)


def _three_line_session() -> Session:
    session = Session.create("Control Panel")
    _place_pb(session, "S1", 30.0, GREEN)
    _place_pb(session, "S2", 70.0, BLUE)
    _place_pb(session, "S3", 110.0, RED)
    return session


def _flat_bom_rows(report: dict) -> list[dict[str, str]]:
    return [row for row in report["rows"] if row.get("section") == "bom"]


@pytest.mark.parametrize(
    ("target_index", "target_ref", "target_desc", "other_descs"),
    [
        (0, "S1", GREEN, (BLUE, RED)),
        (1, "S2", BLUE, (GREEN, RED)),
        (2, "S3", RED, (GREEN, BLUE)),
    ],
)
def test_first_middle_last_grouped_bom_lines_add_and_remove(
    target_index: int,
    target_ref: str,
    target_desc: str,
    other_descs: tuple[str, str],
) -> None:
    before = _three_line_session()
    before_grouped = grouped_rows(before.project, before.catalog)
    assert [row["description"] for row in before_grouped] == [GREEN, BLUE, RED]
    assert before_grouped[target_index]["description"] == target_desc

    # Adding a second copy to the first, middle, or last line reports 1 -> 2.
    added = _three_line_session()
    _place_pb(added, "S4", 150.0, target_desc)
    add_report = compare_projects(
        before.project, added.project, before.catalog, left_name="A", right_name="B"
    )
    assert add_report["counts"]["bom"] == 1
    assert len(add_report["bom"]) == 1
    bom_row = add_report["bom"][0]
    assert bom_row["change"] == "qty"
    assert bom_row["field"] == "qty"
    assert bom_row["sheet"] == "main"
    assert bom_row["tag"] == f"{target_ref}, S4"
    assert bom_row["before"] == "1"
    assert bom_row["after"] == "2"
    assert bom_row["detail"] == PB_LIB
    assert bom_row["library_id"] == PB_LIB
    assert bom_row["manufacturer"] == ""
    assert bom_row["part_number"] == ""
    assert bom_row["catalog"] == ""
    assert bom_row["name"] == target_desc

    flat_add = _flat_bom_rows(add_report)
    assert len(flat_add) == 1
    assert flat_add[0]["tag"] == f"{target_ref}, S4"
    assert flat_add[0]["before"] == "1"
    assert flat_add[0]["after"] == "2"
    assert flat_add[0]["name"] == target_desc
    rendered_add = display_item(flat_add[0])
    assert target_desc in rendered_add
    for other in other_descs:
        assert other not in rendered_add

    # Removing one copy from a 2-unit line reports 2 -> 1.
    decremented = compare_projects(
        added.project, before.project, before.catalog, left_name="B", right_name="C"
    )
    assert decremented["counts"]["bom"] == 1
    assert len(decremented["bom"]) == 1
    dec_row = decremented["bom"][0]
    assert dec_row["tag"] == target_ref
    assert dec_row["before"] == "2"
    assert dec_row["after"] == "1"
    assert dec_row["name"] == target_desc

    # Removing the sole copy from the first, middle, or last line reports 1 -> 0.
    removed = _three_line_session()
    removed.delete_component(target_ref)
    rem_report = compare_projects(
        before.project, removed.project, before.catalog, left_name="A", right_name="B"
    )
    assert rem_report["counts"]["bom"] == 1
    assert len(rem_report["bom"]) == 1
    rem_row = rem_report["bom"][0]
    assert rem_row["change"] == "qty"
    assert rem_row["field"] == "qty"
    assert rem_row["tag"] == target_ref
    assert rem_row["before"] == "1"
    assert rem_row["after"] == "0"
    assert rem_row["name"] == target_desc

    flat_rem = _flat_bom_rows(rem_report)
    assert len(flat_rem) == 1
    assert flat_rem[0]["name"] == target_desc
    assert flat_rem[0]["before"] == "1"
    assert flat_rem[0]["after"] == "0"
    rendered_rem = display_item(flat_rem[0])
    assert target_desc in rendered_rem
    for other in other_descs:
        assert other not in rendered_rem


def test_changing_both_shared_bom_lines_preserves_order_and_names() -> None:
    before = Session.create("Control Panel")
    _place_pb(before, "S1", 30.0, GREEN)
    _place_pb(before, "S2", 70.0, RED)

    both_increased = Session.create("Control Panel")
    _place_pb(both_increased, "S1", 30.0, GREEN)
    _place_pb(both_increased, "S2", 70.0, RED)
    _place_pb(both_increased, "S3", 110.0, GREEN)
    _place_pb(both_increased, "S4", 150.0, RED)

    inc_report = compare_projects(
        before.project, both_increased.project, before.catalog, left_name="A", right_name="B"
    )
    assert inc_report["counts"]["bom"] == 2
    assert [
        (row["name"], row["tag"], row["before"], row["after"]) for row in inc_report["bom"]
    ] == [
        (GREEN, "S1, S3", "1", "2"),
        (RED, "S2, S4", "1", "2"),
    ]
    assert [
        (row["name"], row["tag"], row["before"], row["after"])
        for row in _flat_bom_rows(inc_report)
    ] == [
        (GREEN, "S1, S3", "1", "2"),
        (RED, "S2, S4", "1", "2"),
    ]

    add_and_remove = Session.create("Control Panel")
    _place_pb(add_and_remove, "S1", 30.0, GREEN)
    _place_pb(add_and_remove, "S3", 110.0, GREEN)

    mixed_report = compare_projects(
        before.project, add_and_remove.project, before.catalog, left_name="A", right_name="B"
    )
    assert mixed_report["counts"]["bom"] == 2
    assert [
        (row["name"], row["tag"], row["before"], row["after"]) for row in mixed_report["bom"]
    ] == [
        (GREEN, "S1, S3", "1", "2"),
        (RED, "S2", "1", "0"),
    ]


def test_deleting_all_shared_bom_lines_reports_each_line_removed() -> None:
    before = _three_line_session()
    empty = Session.create("Control Panel")

    report = compare_projects(
        before.project, empty.project, before.catalog, left_name="A", right_name="B"
    )
    assert report["counts"]["bom"] == 3
    assert [(row["name"], row["tag"], row["before"], row["after"]) for row in report["bom"]] == [
        (GREEN, "S1", "1", "0"),
        (BLUE, "S2", "1", "0"),
        (RED, "S3", "1", "0"),
    ]
    flat = _flat_bom_rows(report)
    assert len(flat) == 3
    assert [(row["name"], row["tag"], row["before"], row["after"]) for row in flat] == [
        (GREEN, "S1", "1", "0"),
        (BLUE, "S2", "1", "0"),
        (RED, "S3", "1", "0"),
    ]


def test_identical_revisions_with_shared_bom_lines_report_no_bom_change() -> None:
    session = _three_line_session()
    session.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)

    working_report = session.compare_revisions("A", "working")
    assert working_report["bom"] == []
    assert working_report["counts"]["bom"] == 0
    assert _flat_bom_rows(working_report) == []
    assert working_report["rows"] == []

    clone = _three_line_session()
    direct_report = compare_projects(
        session.project, clone.project, session.catalog, left_name="A", right_name="B"
    )
    assert direct_report["bom"] == []
    assert direct_report["counts"]["bom"] == 0
    assert _flat_bom_rows(direct_report) == []


def test_description_only_edits_do_not_emit_spurious_bom_changes() -> None:
    # Single BOM line description edit.
    single = Session.create("Single Line")
    _place_pb(single, "S1", 30.0, GREEN)
    single.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)
    single.set_component_properties("S1", {"description": "Motor start pushbutton, green"})

    single_report = single.compare_revisions("A", "working")
    assert single_report["bom"] == []
    assert single_report["counts"]["bom"] == 0
    assert _flat_bom_rows(single_report) == []

    # Multi-line shared library ID: editing one line's description keeps qty unchanged.
    multi = Session.create("Multi Line")
    _place_pb(multi, "S1", 30.0, GREEN)
    _place_pb(multi, "S2", 70.0, RED)
    multi.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)
    multi.set_component_properties("S1", {"description": "Motor start pushbutton, green"})

    multi_report = multi.compare_revisions("A", "working")
    assert multi_report["bom"] == []
    assert multi_report["counts"]["bom"] == 0
    assert _flat_bom_rows(multi_report) == []

    # Shared-ref preference pairs lines by ref even when both descriptions change and order swaps.
    before_swap = Session.create("Swap")
    _place_pb(before_swap, "S1", 30.0, GREEN)
    _place_pb(before_swap, "S2", 70.0, RED)

    after_swap = Session.create("Swap")
    _place_pb(after_swap, "S2", 70.0, "Emergency stop pushbutton, red")
    _place_pb(after_swap, "S4", 110.0, "Emergency stop pushbutton, red")
    _place_pb(after_swap, "S1", 30.0, "Motor start pushbutton, green")

    swap_report = compare_projects(
        before_swap.project, after_swap.project, before_swap.catalog, left_name="A", right_name="B"
    )
    assert swap_report["counts"]["bom"] == 1
    assert [
        (row["name"], row["tag"], row["before"], row["after"]) for row in swap_report["bom"]
    ] == [("Emergency stop pushbutton, red", "S2, S4", "1", "2")]

    # Shared-ref preference pairs the surviving renamed line and reports the removed line.
    before_del = Session.create("Rename and Delete")
    _place_pb(before_del, "S2", 70.0, RED)
    _place_pb(before_del, "S1", 30.0, GREEN)

    after_del = Session.create("Rename and Delete")
    _place_pb(after_del, "S1", 30.0, "Motor start pushbutton, green")

    del_report = compare_projects(
        before_del.project, after_del.project, before_del.catalog, left_name="A", right_name="B"
    )
    assert del_report["counts"]["bom"] == 1
    assert [
        (row["name"], row["tag"], row["before"], row["after"]) for row in del_report["bom"]
    ] == [(RED, "S2", "1", "0")]

    # Without shared refs, remaining lines in the same group pair in order.
    before_retag = Session.create("Retag")
    _place_pb(before_retag, "S1", 30.0, GREEN)

    after_retag = Session.create("Retag")
    _place_pb(after_retag, "S10", 30.0, "Motor start pushbutton, green")

    retag_report = compare_projects(
        before_retag.project,
        after_retag.project,
        before_retag.catalog,
        left_name="A",
        right_name="B",
    )
    assert retag_report["bom"] == []
    assert retag_report["counts"]["bom"] == 0


def test_notes_only_edits_report_no_bom_change() -> None:
    session = Session.create("Control Panel")
    _place_pb(session, "S1", 30.0, GREEN, extra={"notes": "Door mounted"})
    _place_pb(session, "S2", 70.0, RED, extra={"notes": "Door mounted"})
    session.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)

    session.set_component_properties("S1", {"notes": "Flush bezel, IP65"})
    session.set_component_properties("S2", {"notes": "Extended bezel, IP65"})

    report = session.compare_revisions("A", "working")
    assert report["bom"] == []
    assert report["counts"]["bom"] == 0
    assert _flat_bom_rows(report) == []


def test_same_part_across_two_panels_and_moving_between_panels() -> None:
    def _two_panel_session() -> Session:
        session = Session.create("Multi Panel")
        session.add_panel("CP1", name="Main")
        session.add_panel("CP2", name="Remote")
        session.place(RELAY_LIB, ref="K1", x=40.0, y=40.0, sheet_id="main", panel="CP1", snap=False)
        session.place(RELAY_LIB, ref="K2", x=90.0, y=40.0, sheet_id="main", panel="CP2", snap=False)
        return session

    # Adding a part to the first panel updates only CP1's BOM line.
    add_session = _two_panel_session()
    add_session.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)
    add_session.place(
        RELAY_LIB, ref="K3", x=140.0, y=40.0, sheet_id="main", panel="CP1", snap=False
    )
    add_report = add_session.compare_revisions("A", "working")
    assert add_report["counts"]["bom"] == 1
    assert [
        (row["library_id"], row["tag"], row["before"], row["after"]) for row in add_report["bom"]
    ] == [(RELAY_LIB, "K1, K3", "1", "2")]
    assert len(_flat_bom_rows(add_report)) == 1

    # Moving K1 from CP1 to CP2 removes CP1's line (1 -> 0) and increments CP2 (1 -> 2).
    move_session = _two_panel_session()
    move_session.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)
    move_session.project.sheet("main").component("K1").panel = "cp2"
    move_report = move_session.compare_revisions("A", "working")
    assert move_report["counts"]["bom"] == 2
    assert [
        (row["library_id"], row["tag"], row["before"], row["after"]) for row in move_report["bom"]
    ] == [
        (RELAY_LIB, "K1", "1", "0"),
        (RELAY_LIB, "K1, K2", "1", "2"),
    ]
    flat_move = _flat_bom_rows(move_report)
    assert len(flat_move) == 2
    assert [(row["tag"], row["before"], row["after"]) for row in flat_move] == [
        ("K1", "1", "0"),
        ("K1, K2", "1", "2"),
    ]

    # Moving 1 of 2 items from CP1 to CP2 updates both panel lines (2 -> 1 and 1 -> 2).
    partial_session = _two_panel_session()
    partial_session.place(
        RELAY_LIB, ref="K3", x=140.0, y=40.0, sheet_id="main", panel="CP1", snap=False
    )
    partial_session.issue_revision(
        description="Initial issue", date="2026-10-01", auto_clouds=False
    )
    partial_session.project.sheet("main").component("K1").panel = "cp2"
    partial_report = partial_session.compare_revisions("A", "working")
    assert partial_report["counts"]["bom"] == 2
    assert [(row["tag"], row["before"], row["after"]) for row in partial_report["bom"]] == [
        ("K3", "2", "1"),
        ("K1, K2", "1", "2"),
    ]

    # Moving the sole item from CP1 to CP2 emits removal from CP1 (1 -> 0) and addition to CP2 (0 -> 1).
    sole_session = Session.create("Multi Panel")
    sole_session.add_panel("CP1", name="Main")
    sole_session.add_panel("CP2", name="Remote")
    sole_session.place(
        RELAY_LIB, ref="K1", x=40.0, y=40.0, sheet_id="main", panel="CP1", snap=False
    )
    sole_session.issue_revision(description="Initial issue", date="2026-10-01", auto_clouds=False)
    sole_session.project.sheet("main").component("K1").panel = "cp2"
    sole_report = sole_session.compare_revisions("A", "working")
    assert sole_report["counts"]["bom"] == 2
    assert [(row["tag"], row["before"], row["after"]) for row in sole_report["bom"]] == [
        ("K1", "1", "0"),
        ("K1", "0", "1"),
    ]


def test_single_bom_line_control_preserves_existing_output_and_rated_name() -> None:
    before = Session.create("Control")
    _place_pb(before, "S2", 70.0, RED)

    after = Session.create("Control")
    _place_pb(after, "S2", 70.0, RED)
    _place_pb(after, "S4", 110.0, RED)

    report = compare_projects(
        before.project, after.project, before.catalog, left_name="A", right_name="B"
    )
    assert report["counts"]["bom"] == 1
    assert report["bom"] == [
        {
            "change": "qty",
            "sheet": "main",
            "tag": "S2, S4",
            "field": "qty",
            "before": "1",
            "after": "2",
            "detail": PB_LIB,
            "library_id": PB_LIB,
            "manufacturer": "",
            "part_number": "",
            "catalog": "",
            "name": RED,
            "rating": "",
        }
    ]
    assert _flat_bom_rows(report) == [
        {
            "section": "bom",
            "change": "qty",
            "sheet": "main",
            "tag": "S2, S4",
            "field": "qty",
            "before": "1",
            "after": "2",
            "detail": PB_LIB,
            "name": RED,
            "library_id": PB_LIB,
        }
    ]

    # Single line per 4-field key preserves _bom_faces rated naming behavior.
    rated_before = Session.create("Rated")
    rated_before.place(
        MCB_LIB,
        ref="Q1",
        x=40.0,
        y=40.0,
        snap=False,
        properties={"part_number": "SAMPLE-MCB-16A", "In": "16A"},
    )
    rated_after = Session.create("Rated")
    rated_report = compare_projects(
        rated_before.project,
        rated_after.project,
        rated_before.catalog,
        left_name="A",
        right_name="B",
    )
    assert rated_report["counts"]["bom"] == 1
    assert rated_report["bom"][0]["name"] == "MCB 3P 16A"
    assert rated_report["bom"][0]["rating"] == "In=16A poles=3"
    assert rated_report["bom"][0]["before"] == "1"
    assert rated_report["bom"][0]["after"] == "0"


def test_catalog_fallback_and_duplicate_detailed_keys_do_not_overwrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = Session.create("Fallback")
    _place_pb(before, "S1", 30.0, GREEN, extra={"catalog_fallback": "ALT-A"})
    _place_pb(before, "S2", 70.0, GREEN)

    after = Session.create("Fallback")
    _place_pb(after, "S1", 30.0, GREEN, extra={"catalog_fallback": "ALT-A"})
    _place_pb(after, "S2", 70.0, GREEN)
    _place_pb(after, "S3", 110.0, GREEN, extra={"catalog_fallback": "ALT-A"})

    fallback_report = compare_projects(
        before.project, after.project, before.catalog, left_name="A", right_name="B"
    )
    assert fallback_report["counts"]["bom"] == 1
    assert [(row["name"], row["tag"], row["before"], row["after"]) for row in fallback_report["bom"]] == [
        (GREEN, "S1, S3", "1", "2")
    ]

    # Duplicate detailed keys sum qty and merge refs into a copied row without mutating inputs.
    row_before = {
        "qty": "1",
        "sheet": "main",
        "ref": "S1",
        "library_id": PB_LIB,
        "description": GREEN,
        "manufacturer": "",
        "part_number": "",
        "catalog": "",
        "catalog_fallback": "",
        "panel": "",
    }
    dup_after_1 = dict(row_before)
    dup_after_2 = {
        **row_before,
        "qty": "2",
        "sheet": "s2",
        "ref": "S2, S3",
    }
    before_rows = [row_before]
    after_rows = [dup_after_1, dup_after_2]

    def fake_grouped_rows(project, _catalog):
        return before_rows if project is before.project else after_rows

    monkeypatch.setattr("panelcad.io.bom.grouped_rows", fake_grouped_rows)
    merged = _compare_bom(before.project, after.project, before.catalog)
    assert len(merged) == 1
    assert merged[0]["before"] == "1"
    assert merged[0]["after"] == "3"
    assert merged[0]["tag"] == "S1, S2, S3"
    assert merged[0]["sheet"] == "main,s2"
    # Input rows must remain unmodified.
    assert dup_after_1["qty"] == "1"
    assert dup_after_1["ref"] == "S1"
    assert dup_after_1["sheet"] == "main"


def test_flattened_rows_and_bom_count_match_multi_line_and_new_line_changes() -> None:
    before = _three_line_session()
    _place_pb(before, "S2B", 70.0, BLUE, y=90.0)

    after = _three_line_session()
    _place_pb(after, "S4", 150.0, GREEN)
    _place_pb(after, "S5", 190.0, YELLOW)

    report = compare_projects(
        before.project, after.project, before.catalog, left_name="A", right_name="B"
    )
    bom = report["bom"]
    flat_bom = _flat_bom_rows(report)

    assert report["counts"]["bom"] == 3
    assert len(bom) == 3
    assert len(flat_bom) == 3
    assert [(row["name"], row["tag"], row["before"], row["after"]) for row in bom] == [
        (GREEN, "S1, S4", "1", "2"),
        (BLUE, "S2", "2", "1"),
        (YELLOW, "S5", "0", "1"),
    ]
    for item, flat in zip(bom, flat_bom, strict=True):
        assert flat["section"] == "bom"
        assert flat["change"] == item["change"]
        assert flat["sheet"] == item["sheet"]
        assert flat["tag"] == item["tag"]
        assert flat["field"] == item["field"]
        assert flat["before"] == item["before"]
        assert flat["after"] == item["after"]
        assert flat["detail"] == item["detail"]
        assert flat["name"] == item["name"]
        assert flat["library_id"] == item["library_id"]
