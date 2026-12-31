"""Regression tests for unique wire_number_conflict finding keys and suppressions."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.core.checks import (
    Finding,
    run_checks,
    structural_findings,
    structural_messages,
)
from panelcad.core.electrical import wire_number_conflicts
from panelcad.core.models import Component, Wire, WireNumbering
from panelcad.examples.panels import EXAMPLE_PANELS, example_panel_path


def _wire_conflicts(
    session: Session,
    *,
    include_suppressed: bool = False,
) -> list[Finding]:
    return [
        item
        for item in run_checks(
            session.project,
            session.catalog,
            include_suppressed=include_suppressed,
        )
        if item.check == "wire_number_conflict"
    ]


def _build_conflict_session(
    name: str,
    wire_numbers: list[str],
    *,
    standard: str = "IEC",
) -> Session:
    """Create a synthetic project with one isolated net per entry in *wire_numbers*."""

    prefix = "nema" if standard.upper() == "NEMA" else "iec"
    scheme = "sheet_line" if prefix == "nema" else "iec"
    session = Session.create(name)
    session.set_title_block(standard=standard.upper())
    session.project.wire_numbering = WireNumbering(scheme=scheme)

    for index, number in enumerate(wire_numbers, start=1):
        y = 20.0 + index * 30.0
        coil_ref = f"K{index}"
        light_ref = f"H{index}"
        session.place(f"{prefix}.contactors.coil", ref=coil_ref, x=30.0, y=y, snap=False)
        session.place(f"{prefix}.operators.pilot_light", ref=light_ref, x=110.0, y=y, snap=False)
        session.wire(f"{coil_ref}.A1", f"{light_ref}.X1", net=f"NET_{index}")
        session.sheet().wires[-1].number = number
    return session


def test_two_distinct_wire_number_conflicts_reported_with_distinct_keys() -> None:
    session = _build_conflict_session("TwoConflicts", ["9001", "9001", "9002", "9002"])

    conflicts = _wire_conflicts(session)
    assert len(conflicts) == 2
    assert [item.severity for item in conflicts] == ["error", "error"]
    assert [item.target for item in conflicts] == ["9001", "9002"]
    assert [item.key() for item in conflicts] == [
        "wire_number_conflict:::9001",
        "wire_number_conflict:::9002",
    ]
    assert len({item.key() for item in conflicts}) == 2
    assert [item.message for item in conflicts] == [
        "wire number 9001 is used on 2 different nets",
        "wire number 9002 is used on 2 different nets",
    ]

    rows = [row for row in session.design_checks() if row["check"] == "wire_number_conflict"]
    assert [row["id"] for row in rows] == [
        "wire_number_conflict:::9001",
        "wire_number_conflict:::9002",
    ]
    assert [row["target"] for row in rows] == ["9001", "9002"]


def test_suppressing_one_wire_number_conflict_leaves_other_visible(tmp_path: Path) -> None:
    session = _build_conflict_session("SuppressOne", ["9001", "9001", "9002", "9002"])

    initial = _wire_conflicts(session)
    assert [item.target for item in initial] == ["9001", "9002"]
    conflict_9001 = next(item for item in initial if item.target == "9001")
    conflict_9002 = next(item for item in initial if item.target == "9002")

    res = session.suppress_finding(conflict_9001.key())
    assert res["suppressed"] is True

    visible = _wire_conflicts(session)
    assert [item.key() for item in visible] == [conflict_9002.key()]
    assert [item.target for item in visible] == ["9002"]

    visible_rows = [row for row in session.design_checks() if row["check"] == "wire_number_conflict"]
    assert [row["id"] for row in visible_rows] == [conflict_9002.key()]

    all_items = _wire_conflicts(session, include_suppressed=True)
    assert len(all_items) == 2
    by_target = {item.target: item for item in all_items}
    assert by_target["9001"].suppressed is True
    assert by_target["9002"].suppressed is False

    saved = tmp_path / "suppressed_conflict.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    assert [item.key() for item in _wire_conflicts(reopened)] == [conflict_9002.key()]

    reopened.unsuppress_finding(conflict_9001.key())
    assert [item.key() for item in _wire_conflicts(reopened)] == [
        conflict_9001.key(),
        conflict_9002.key(),
    ]


def test_agent_jsonl_reports_and_suppresses_single_wire_conflict(tmp_path: Path) -> None:
    session = _build_conflict_session("AgentConflicts", ["9001", "9001", "9002", "9002"])
    saved = tmp_path / "agent_conflicts.pcad.yaml"
    session.save(saved)

    agent = Agent()
    assert agent.handle({"id": 1, "op": "open", "path": str(saved)})["ok"]
    before = agent.handle({"id": 2, "op": "design_checks"})
    assert before["ok"]
    before_conflicts = [
        row for row in before["result"]["rows"] if row["check"] == "wire_number_conflict"
    ]
    assert [row["id"] for row in before_conflicts] == [
        "wire_number_conflict:::9001",
        "wire_number_conflict:::9002",
    ]

    suppressed = agent.handle(
        {"id": 3, "op": "suppress_check", "finding_id": "wire_number_conflict:::9001"}
    )
    assert suppressed["ok"]
    after = agent.handle({"id": 4, "op": "design_checks"})
    assert after["ok"]
    after_conflicts = [
        row for row in after["result"]["rows"] if row["check"] == "wire_number_conflict"
    ]
    assert [row["id"] for row in after_conflicts] == ["wire_number_conflict:::9002"]


def test_suppression_key_stays_stable_when_conflict_grows_to_third_net() -> None:
    session = _build_conflict_session("GrowingConflict", ["9001", "9001", "9002", "9002"])
    session.suppress_finding("wire_number_conflict:::9001")

    session.place("iec.contactors.coil", ref="K9", x=30.0, y=220.0, snap=False)
    session.place("iec.operators.pilot_light", ref="H9", x=110.0, y=220.0, snap=False)
    session.wire("K9.A1", "H9.X1", net="NET_9")
    session.sheet().wires[-1].number = "9001"

    visible = _wire_conflicts(session)
    assert [item.key() for item in visible] == ["wire_number_conflict:::9002"]
    all_items = _wire_conflicts(session, include_suppressed=True)
    by_target = {item.target: item for item in all_items}
    assert by_target["9001"].suppressed is True
    assert by_target["9001"].message == "wire number 9001 is used on 3 different nets"
    assert by_target["9002"].suppressed is False


def test_three_or_more_distinct_wire_number_conflicts_all_reported() -> None:
    session = _build_conflict_session(
        "ManyConflicts",
        ["9001", "9001", "9002", "9002", "9003", "9003", "9003", "9004", "9004", "9099", "?", "?"],
    )

    conflicts = _wire_conflicts(session)
    assert [item.target for item in conflicts] == ["9001", "9002", "9003", "9004"]
    assert len({item.key() for item in conflicts}) == 4
    assert [item.message for item in conflicts] == [
        "wire number 9001 is used on 2 different nets",
        "wire number 9002 is used on 2 different nets",
        "wire number 9003 is used on 3 different nets",
        "wire number 9004 is used on 2 different nets",
    ]

    session.suppress_finding(conflicts[0].key())
    session.suppress_finding(conflicts[2].key())
    remaining = _wire_conflicts(session)
    assert [item.target for item in remaining] == ["9002", "9004"]


def test_wire_number_conflict_keys_deterministic_across_runs_and_save_reopen(tmp_path: Path) -> None:
    session = _build_conflict_session(
        "DeterministicKeys",
        ["1-1", "1-1", "CTRL 1", "CTRL 1", "9002", "9002"],
    )

    first = [(item.key(), item.target, item.message) for item in _wire_conflicts(session)]
    second = [(item.key(), item.target, item.message) for item in _wire_conflicts(session)]
    assert first == second
    assert len(first) == 3
    assert len({row[0] for row in first}) == 3

    saved = tmp_path / "deterministic_conflicts.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    after_reopen = [(item.key(), item.target, item.message) for item in _wire_conflicts(reopened)]
    assert after_reopen == first


@pytest.mark.parametrize(
    ("standard", "numbers"),
    [
        ("IEC", ("1-1", "1-2", "1-3")),
        ("NEMA", ("101", "102", "103")),
    ],
)
def test_iec_and_nema_projects_report_and_suppress_wire_conflicts(
    standard: str,
    numbers: tuple[str, str, str],
    tmp_path: Path,
) -> None:
    wire_numbers = [num for num in numbers for _ in range(2)]
    session = _build_conflict_session(f"Conflict_{standard}", wire_numbers, standard=standard)

    conflicts = _wire_conflicts(session)
    expected = sorted(numbers)
    assert [item.target for item in conflicts] == expected
    assert [item.key() for item in conflicts] == [f"wire_number_conflict:::{num}" for num in expected]

    session.suppress_finding(conflicts[0].key())
    assert [item.target for item in _wire_conflicts(session)] == expected[1:]

    saved = tmp_path / f"conflict_{standard.lower()}.pcad.yaml"
    session.save(saved)
    reopened = Session.open(saved)
    assert [item.target for item in _wire_conflicts(reopened)] == expected[1:]


def test_structural_messages_output_unchanged_and_in_order() -> None:
    session = _build_conflict_session("StructuralMessages", ["9002", "9001", "9002", "9003", "9001", "9003"])

    expected_conflicts = wire_number_conflicts(session.project, session.catalog)
    assert expected_conflicts == [
        "wire number 9001 is used on 2 different nets",
        "wire number 9002 is used on 2 different nets",
        "wire number 9003 is used on 2 different nets",
    ]
    assert structural_messages(session.project, session.catalog) == expected_conflicts
    assert session.validate() == expected_conflicts

    session.suppress_finding("wire_number_conflict:::9001")
    assert structural_messages(session.project, session.catalog) == expected_conflicts
    assert session.validate() == expected_conflicts

    struct_items = structural_findings(session.project, session.catalog)
    assert [item.message for item in struct_items] == expected_conflicts
    assert [item.key() for item in struct_items] == [
        "wire_number_conflict:::9001",
        "wire_number_conflict:::9002",
        "wire_number_conflict:::9003",
    ]


def test_other_multi_instance_structural_findings_keep_unique_keys() -> None:
    session = Session.create("OtherStructural")
    sheet = session.sheet()
    session.place("iec.contactors.coil", ref="K1", x=20.0, y=20.0, snap=False)
    session.place("iec.contactors.coil", ref="K2", x=20.0, y=60.0, snap=False)
    sheet.components.append(Component(id="K1", library_id="iec.contactors.coil", x=80.0, y=20.0))
    sheet.components.append(Component(id="K2", library_id="iec.contactors.coil", x=80.0, y=60.0))
    sheet.components.append(Component(id="U1", library_id="missing.part.a", x=140.0, y=20.0))
    sheet.components.append(Component(id="U2", library_id="missing.part.b", x=140.0, y=60.0))
    sheet.wires.append(Wire.model_validate({"id": "w1", "from": "K1.A1", "to": "BAD1.1"}))
    sheet.wires.append(Wire.model_validate({"id": "w2", "from": "K2.A1", "to": "BAD2.1"}))

    findings = run_checks(session.project, session.catalog)
    by_check: dict[str, list[Finding]] = {}
    for item in findings:
        by_check.setdefault(item.check, []).append(item)

    assert len(by_check["duplicate_tag"]) == 2
    assert len(by_check["unknown_library"]) == 2
    assert len(by_check["dangling_wire"]) == 2


_BASE_EXAMPLE_COUNTS: dict[tuple[str, str], dict[tuple[str, str], int]] = {
    ("01_dol_motor_starter", "IEC"): {
        ("info", "catalog_missing_dimensions"): 13,
        ("info", "unverified_part"): 2,
        ("info", "missing_part_number"): 1,
        ("info", "missing_footprint"): 12,
    },
    ("01_dol_motor_starter", "NEMA"): {
        ("warning", "convert.needs_review"): 2,
        ("info", "catalog_missing_dimensions"): 13,
        ("info", "unverified_part"): 2,
        ("info", "missing_part_number"): 1,
        ("info", "missing_footprint"): 12,
    },
    ("02_vfd_plc_conveyor_panel", "IEC"): {
        ("info", "catalog_missing_dimensions"): 33,
        ("info", "unverified_part"): 2,
        ("info", "missing_part_number"): 8,
        ("info", "missing_footprint"): 25,
    },
    ("02_vfd_plc_conveyor_panel", "NEMA"): {
        ("warning", "convert.needs_review"): 8,
        ("info", "catalog_missing_dimensions"): 33,
        ("info", "unverified_part"): 2,
        ("info", "missing_part_number"): 8,
        ("info", "missing_footprint"): 25,
    },
    ("03_booster_pump_control_panel", "IEC"): {
        ("info", "catalog_missing_dimensions"): 16,
        ("info", "unverified_part"): 4,
        ("info", "missing_part_number"): 5,
        ("info", "missing_footprint"): 18,
    },
    ("03_booster_pump_control_panel", "NEMA"): {
        ("warning", "convert.needs_review"): 4,
        ("info", "catalog_missing_dimensions"): 16,
        ("info", "unverified_part"): 4,
        ("info", "missing_part_number"): 5,
        ("info", "missing_footprint"): 18,
    },
}


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_shipped_examples_01_to_03_iec_and_nema_erc_parity(spec, tmp_path: Path) -> None:
    src = example_panel_path(spec.id)
    iec_session = Session.open(src)
    nema_path = tmp_path / f"{spec.id}_nema.pcad.yaml"
    Session.open(src).convert_standard("nema", out=nema_path)
    nema_session = Session.open(nema_path)

    for standard, session in (("IEC", iec_session), ("NEMA", nema_session)):
        assert session.validate() == [], (spec.id, standard)
        assert structural_findings(session.project, session.catalog) == [], (spec.id, standard)

        first = run_checks(session.project, session.catalog)
        second = run_checks(session.project, session.catalog)
        assert [(f.severity, f.key(), f.message) for f in first] == [
            (f.severity, f.key(), f.message) for f in second
        ]
        assert [f for f in first if f.severity == "error"] == [], (spec.id, standard)
        assert [f for f in first if f.check == "wire_number_conflict"] == [], (spec.id, standard)
        assert len(first) == len({f.key() for f in first}), (spec.id, standard)

        counts = dict(Counter((f.severity, f.check) for f in first))
        assert counts == _BASE_EXAMPLE_COUNTS[(spec.id, standard)], (spec.id, standard, counts)
