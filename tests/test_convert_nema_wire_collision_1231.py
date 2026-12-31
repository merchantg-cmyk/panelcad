"""Regression tests for IEC <-> NEMA wire-number collision avoidance."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.checks import Finding, run_checks
from panelcad.core.electrical import wire_number_conflicts
from panelcad.core.models import Cable, CableConductor
from panelcad.io.wire_markers import export_wire_markers, marker_rows


def _wire_conflicts(session: Session) -> list[Finding]:
    return [
        item
        for item in run_checks(session.project, session.catalog)
        if item.check == "wire_number_conflict"
    ]


def _cross_sheet_conflicts(session: Session) -> list[Finding]:
    return [
        item
        for item in run_checks(session.project, session.catalog)
        if item.check == "cross_sheet_wire_number"
    ]


def _set_wire(
    session: Session,
    frm: str,
    to: str,
    *,
    net: str,
    number: str,
    locked: bool = False,
) -> object:
    wire = session.wire(frm, to, net=net)
    wire.number = number
    wire.number_locked = locked
    return wire


def _wire_numbers_by_net(session: Session, sheet_id: str = "main") -> dict[str, list[str]]:
    by_net: dict[str, list[str]] = {}
    for wire in session.sheet(sheet_id).wires:
        by_net.setdefault(str(wire.net or ""), []).append(str(wire.number or ""))
    return by_net


def _marker_texts_by_device(session: Session) -> dict[str, set[str]]:
    rows, _blank = marker_rows(session.project, session.catalog)
    by_dev: dict[str, set[str]] = {}
    for row in rows:
        by_dev.setdefault(str(row["device"]), set()).add(str(row["text"]))
    return by_dev


def _build_two_circuit_iec_session(
    name: str,
    first_num: str,
    second_num: str,
    *,
    first_locked: bool = False,
    second_locked: bool = False,
    with_layout: bool = False,
) -> Session:
    session = Session.create(name)
    session.set_title_block(standard="IEC")
    sheet = session.sheet()
    if with_layout:
        sheet.drawing_style = "iec"
        sheet.rail_hot = "L+"
        sheet.rail_return = "0V"
        session.place("iec.operators.pb_no", ref="S1", x=60.0, y=60.0, rotation=90, snap=False)
        session.place("iec.contactors.coil", ref="K1", x=60.0, y=140.0, rotation=90, snap=False)
        _set_wire(session, "L+", "S1.13", net="L+", number="L+")
        _set_wire(session, "S1.14", "K1.A1", net="CIRCUIT_A", number=first_num, locked=first_locked)
        _set_wire(session, "K1.A2", "0V", net="0V", number="0V")

        session.place("iec.operators.pb_no", ref="S2", x=140.0, y=60.0, rotation=90, snap=False)
        session.place("iec.contactors.coil", ref="K2", x=140.0, y=140.0, rotation=90, snap=False)
        _set_wire(session, "L+", "S2.13", net="L+", number="L+")
        _set_wire(session, "S2.14", "K2.A1", net="CIRCUIT_B", number=second_num, locked=second_locked)
        _set_wire(session, "K2.A2", "0V", net="0V", number="0V")
    else:
        session.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0, snap=False)
        session.place("iec.contactors.coil", ref="K1", x=120.0, y=40.0, snap=False)
        _set_wire(session, "S1.14", "K1.A1", net="CIRCUIT_A", number=first_num, locked=first_locked)

        session.place("iec.operators.pb_no", ref="S2", x=40.0, y=100.0, snap=False)
        session.place("iec.contactors.coil", ref="K2", x=120.0, y=100.0, snap=False)
        _set_wire(session, "S2.14", "K2.A1", net="CIRCUIT_B", number=second_num, locked=second_locked)
    return session


@pytest.mark.parametrize("kept_first", [True, False], ids=["kept_before_converted", "converted_before_kept"])
@pytest.mark.parametrize("with_layout", [False, True], ids=["no_layout", "with_layout"])
def test_iec_to_nema_reserves_kept_nema_number_both_sheet_orders_and_roundtrips(
    kept_first: bool,
    with_layout: bool,
    tmp_path: Path,
) -> None:
    first_num, second_num = ("101", "1-1") if kept_first else ("1-1", "101")
    kept_net = "CIRCUIT_A" if kept_first else "CIRCUIT_B"
    conv_net = "CIRCUIT_B" if kept_first else "CIRCUIT_A"
    session = _build_two_circuit_iec_session(
        f"collision_{kept_first}_{with_layout}",
        first_num,
        second_num,
        with_layout=with_layout,
    )
    assert _wire_conflicts(session) == []

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "out_nema.pcad.yaml",
        workspace=tmp_path / "out_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert res_nema["same_netlist"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net[kept_net] == ["101"]
    assert by_net[conv_net] == ["102"]
    assert _wire_conflicts(session) == []
    assert wire_number_conflicts(session.project, session.catalog) == []
    assert session.validate() == []

    # Printed wire markers on the two independent coils must carry distinct wire numbers.
    markers = _marker_texts_by_device(session)
    kept_coil = res_nema["tag_map"].get("K1", "K1") if kept_first else res_nema["tag_map"].get("K2", "K2")
    conv_coil = res_nema["tag_map"].get("K2", "K2") if kept_first else res_nema["tag_map"].get("K1", "K1")
    assert "101" in markers[kept_coil]
    assert "102" in markers[conv_coil]
    assert "101" not in markers[conv_coil]

    # Round-trip back to IEC restores 1-1 while keeping 101 intact and conflict-free.
    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "out_iec.pcad.yaml",
        workspace=tmp_path / "out_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert res_iec["same_netlist"] is True
    by_net_back = _wire_numbers_by_net(session)
    assert by_net_back[kept_net] == ["101"]
    assert by_net_back[conv_net] == ["1-1"]
    assert _wire_conflicts(session) == []

    # Converting IEC -> NEMA a second time stays idempotent and conflict-free.
    res_nema_again = session.convert_standard(
        "nema",
        out=tmp_path / "out_nema_2.pcad.yaml",
        workspace=tmp_path / "out_nema_2.convert.json",
    )
    assert res_nema_again["connection_check"]["ok"] is True
    by_net_again = _wire_numbers_by_net(session)
    assert by_net_again[kept_net] == ["101"]
    assert by_net_again[conv_net] == ["102"]
    assert _wire_conflicts(session) == []


@pytest.mark.parametrize("converted_first", [True, False], ids=["converted_before_kept", "kept_before_converted"])
def test_iec_to_nema_fallback_skips_kept_unlocked_and_locked_numbers(
    converted_first: bool,
    tmp_path: Path,
) -> None:
    session = Session.create(f"fallback_chain_{converted_first}")
    session.set_title_block(standard="IEC")

    converted_specs = [
        ("CONV_1", "1-1", False),
        ("CONV_2", "1-2", False),
    ]
    kept_specs = [
        ("KEPT_101", "101", False),
        ("LOCKED_102", "102", True),
        ("KEPT_103", "103", False),
    ]
    ordered = (converted_specs + kept_specs) if converted_first else (kept_specs + converted_specs)

    for idx, (net_name, wire_num, is_locked) in enumerate(ordered, start=1):
        y = 30.0 + idx * 30.0
        session.place("iec.operators.pb_no", ref=f"S{idx}", x=40.0, y=y, snap=False)
        session.place("iec.contactors.coil", ref=f"K{idx}", x=120.0, y=y, snap=False)
        _set_wire(session, f"S{idx}.14", f"K{idx}.A1", net=net_name, number=wire_num, locked=is_locked)

    assert _wire_conflicts(session) == []

    res = session.convert_standard(
        "nema",
        out=tmp_path / "chain_nema.pcad.yaml",
        workspace=tmp_path / "chain_nema.convert.json",
    )
    assert res["connection_check"]["ok"] is True
    assert res["same_netlist"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["KEPT_101"] == ["101"]
    assert by_net["LOCKED_102"] == ["102"]
    assert by_net["KEPT_103"] == ["103"]
    assert by_net["CONV_1"] == ["104"]
    assert by_net["CONV_2"] == ["105"]
    assert _wire_conflicts(session) == []

    # Round-trip back to IEC restores 1-1 and 1-2 while leaving 101, locked 102, and 103 untouched.
    res_back = session.convert_standard(
        "iec",
        out=tmp_path / "chain_iec.pcad.yaml",
        workspace=tmp_path / "chain_iec.convert.json",
    )
    assert res_back["connection_check"]["ok"] is True
    by_net_back = _wire_numbers_by_net(session)
    assert by_net_back["KEPT_101"] == ["101"]
    assert by_net_back["LOCKED_102"] == ["102"]
    assert by_net_back["KEPT_103"] == ["103"]
    assert by_net_back["CONV_1"] == ["1-1"]
    assert by_net_back["CONV_2"] == ["1-2"]
    assert _wire_conflicts(session) == []


@pytest.mark.parametrize("multi_first", [True, False], ids=["multi_before_kept", "kept_before_multi"])
def test_iec_to_nema_multi_segment_wires_share_converted_number_and_avoid_kept(
    multi_first: bool,
    tmp_path: Path,
) -> None:
    session = Session.create(f"multi_seg_{multi_first}")
    session.set_title_block(standard="IEC")

    def add_multi_circuits() -> None:
        # Multi-segment net sharing "1-1" across two wire segments.
        session.place("iec.operators.pb_no", ref="S1", x=30.0, y=40.0, snap=False)
        session.place("iec.contactors.coil", ref="K1", x=110.0, y=40.0, snap=False)
        session.place("iec.operators.pilot_light", ref="H1", x=190.0, y=40.0, snap=False)
        _set_wire(session, "S1.14", "K1.A1", net="MULTI_A", number="1-1")
        _set_wire(session, "K1.A1", "H1.X1", net="MULTI_A", number="1-1")

        # Second multi-segment net sharing "1-2" across two wire segments.
        session.place("iec.operators.pb_no", ref="S2", x=30.0, y=90.0, snap=False)
        session.place("iec.contactors.coil", ref="K2", x=110.0, y=90.0, snap=False)
        session.place("iec.operators.pilot_light", ref="H2", x=190.0, y=90.0, snap=False)
        _set_wire(session, "S2.14", "K2.A1", net="MULTI_B", number="1-2")
        _set_wire(session, "K2.A1", "H2.X1", net="MULTI_B", number="1-2")

    def add_kept_circuits() -> None:
        # Independent circuit already carrying unlocked "101".
        session.place("iec.operators.pb_no", ref="S3", x=30.0, y=140.0, snap=False)
        session.place("iec.contactors.coil", ref="K3", x=110.0, y=140.0, snap=False)
        _set_wire(session, "S3.14", "K3.A1", net="KEPT_UNLOCKED", number="101", locked=False)

        # Independent circuit carrying locked "102".
        session.place("iec.operators.pb_no", ref="S4", x=30.0, y=190.0, snap=False)
        session.place("iec.contactors.coil", ref="K4", x=110.0, y=190.0, snap=False)
        _set_wire(session, "S4.14", "K4.A1", net="KEPT_LOCKED", number="102", locked=True)

    if multi_first:
        add_multi_circuits()
        add_kept_circuits()
    else:
        add_kept_circuits()
        add_multi_circuits()

    assert _wire_conflicts(session) == []

    res = session.convert_standard(
        "nema",
        out=tmp_path / "multi_nema.pcad.yaml",
        workspace=tmp_path / "multi_nema.convert.json",
    )
    assert res["connection_check"]["ok"] is True
    assert res["same_netlist"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["KEPT_UNLOCKED"] == ["101"]
    assert by_net["KEPT_LOCKED"] == ["102"]
    assert by_net["MULTI_A"] == ["103", "103"]
    assert by_net["MULTI_B"] == ["104", "104"]
    assert _wire_conflicts(session) == []

    res_back = session.convert_standard(
        "iec",
        out=tmp_path / "multi_iec.pcad.yaml",
        workspace=tmp_path / "multi_iec.convert.json",
    )
    assert res_back["connection_check"]["ok"] is True
    by_net_back = _wire_numbers_by_net(session)
    assert by_net_back["KEPT_UNLOCKED"] == ["101"]
    assert by_net_back["KEPT_LOCKED"] == ["102"]
    assert by_net_back["MULTI_A"] == ["1-1", "1-1"]
    assert by_net_back["MULTI_B"] == ["1-2", "1-2"]
    assert _wire_conflicts(session) == []


def test_iec_to_nema_reserves_branch_suffix_skip_tokens_opaque_and_empty_wires(
    tmp_path: Path,
) -> None:
    session = Session.create("special_kept_numbers")
    session.set_title_block(standard="IEC")

    # Circuit whose IEC sub-branch 1.1.2 converts to candidate "101A", placed BEFORE the kept wires.
    specs = [
        ("CONV_BRANCH", "1.1.2"),
        ("EMPTY_NET", ""),
        ("SKIP_L1", "L1"),
        ("SKIP_24V", "24V"),
        ("OPAQUE_SIG", "SIG_CTRL"),
        ("KEPT_BRANCH", "101A"),
        ("KEPT_BASE", "101"),
    ]
    wires_and_nums = []
    for idx, (net_name, wire_num) in enumerate(specs, start=1):
        y = 20.0 + idx * 28.0
        session.place("iec.operators.pb_no", ref=f"S{idx}", x=40.0, y=y, snap=False)
        session.place("iec.contactors.coil", ref=f"K{idx}", x=120.0, y=y, snap=False)
        wires_and_nums.append((session.wire(f"S{idx}.14", f"K{idx}.A1", net=net_name), wire_num))
    for wire, wire_num in wires_and_nums:
        wire.number = wire_num
        wire.number_locked = False

    assert _wire_conflicts(session) == []

    res = session.convert_standard(
        "nema",
        out=tmp_path / "special_nema.pcad.yaml",
        workspace=tmp_path / "special_nema.convert.json",
    )
    assert res["connection_check"]["ok"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["EMPTY_NET"] == [""]
    assert by_net["SKIP_L1"] == ["L1"]
    assert by_net["SKIP_24V"] == ["24V"]
    assert by_net["OPAQUE_SIG"] == ["SIG_CTRL"]
    assert by_net["KEPT_BRANCH"] == ["101A"]
    assert by_net["KEPT_BASE"] == ["101"]
    # Candidate "101A" collided with KEPT_BRANCH, and base digit 101 collided with KEPT_BASE -> 102.
    assert by_net["CONV_BRANCH"] == ["102"]
    assert _wire_conflicts(session) == []

    res_back = session.convert_standard(
        "iec",
        out=tmp_path / "special_iec.pcad.yaml",
        workspace=tmp_path / "special_iec.convert.json",
    )
    assert res_back["connection_check"]["ok"] is True
    by_net_back = _wire_numbers_by_net(session)
    assert by_net_back["CONV_BRANCH"] == ["1.1.2"]
    assert by_net_back["KEPT_BRANCH"] == ["101A"]
    assert by_net_back["KEPT_BASE"] == ["101"]
    assert by_net_back["EMPTY_NET"] == [""]
    assert by_net_back["OPAQUE_SIG"] == ["SIG_CTRL"]
    assert _wire_conflicts(session) == []


@pytest.mark.parametrize("kept_before_restored", [True, False], ids=["kept_first", "restored_first"])
@pytest.mark.parametrize("kept_locked", [False, True], ids=["kept_unlocked", "kept_locked"])
def test_nema_to_iec_restore_avoids_collision_with_kept_numbers_and_preserves_multisegment(
    kept_before_restored: bool,
    kept_locked: bool,
    tmp_path: Path,
) -> None:
    # Start from a valid IEC sheet with a multi-segment wire "1-1" and convert IEC -> NEMA.
    session = Session.create(f"iec_restore_{kept_before_restored}_{kept_locked}")
    session.set_title_block(standard="IEC")
    session.place("iec.operators.pb_no", ref="S1", x=30.0, y=40.0, snap=False)
    session.place("iec.contactors.coil", ref="K1", x=110.0, y=40.0, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=190.0, y=40.0, snap=False)
    _set_wire(session, "S1.14", "K1.A1", net="RESTORE_NET", number="1-1")
    _set_wire(session, "K1.A1", "H1.X1", net="RESTORE_NET", number="1-1")

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "seed_nema.pcad.yaml",
        workspace=tmp_path / "seed_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session)["RESTORE_NET"] == ["101", "101"]

    # While in NEMA, add two independent circuits that already occupy "1-1" and "1-2".
    session.place("nema.operators.pb_no", ref="PB9", x=30.0, y=100.0, snap=False)
    session.place("nema.contactors.coil", ref="M9", x=110.0, y=100.0, snap=False)
    w_kept_1 = _set_wire(session, "PB9.4", "M9.A1", net="NEW_KEPT_1", number="1-1", locked=kept_locked)

    session.place("nema.operators.pb_no", ref="PB10", x=30.0, y=150.0, snap=False)
    session.place("nema.contactors.coil", ref="M10", x=110.0, y=150.0, snap=False)
    w_kept_2 = _set_wire(session, "PB10.4", "M10.A1", net="NEW_KEPT_2", number="1-2", locked=False)

    # Control wire order in sheet.wires so both before-and-after positions are tested.
    sheet = session.sheet()
    restore_wires = [w for w in sheet.wires if w.net == "RESTORE_NET"]
    kept_wires = [w_kept_1, w_kept_2]
    sheet.wires = (kept_wires + restore_wires) if kept_before_restored else (restore_wires + kept_wires)
    assert _wire_conflicts(session) == []

    # Converting NEMA -> IEC must not collide RESTORE_NET ("101" -> stored "1-1") with NEW_KEPT_1/2.
    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "back_iec.pcad.yaml",
        workspace=tmp_path / "back_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert res_iec["same_netlist"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["NEW_KEPT_1"] == ["1-1"]
    assert by_net["NEW_KEPT_2"] == ["1-2"]
    assert by_net["RESTORE_NET"] == ["1-3", "1-3"]
    assert _wire_conflicts(session) == []
    assert wire_number_conflicts(session.project, session.catalog) == []

    markers = _marker_texts_by_device(session)
    kept_coil = res_iec["tag_map"].get("M9", "M9")
    restored_coil = res_iec["tag_map"].get("M1", "M1")
    assert "1-1" in markers[kept_coil]
    assert "1-3" in markers[restored_coil]
    assert "1-1" not in markers[restored_coil]


def test_iec_to_nema_stepwise_plan_next_apply_reserves_kept_wire_numbers(tmp_path: Path) -> None:
    session = _build_two_circuit_iec_session(
        "stepwise_collision",
        "1-1",
        "101",
        with_layout=True,
    )
    out_path = tmp_path / "step_nema.pcad.yaml"
    ws_path = tmp_path / "step_nema.convert.json"

    plan = session.convert_standard_plan("nema", out=out_path, workspace=ws_path)
    assert plan["pending"]
    first = session.convert_standard_next(ws_path)
    assert first["chunk"]["id"] == "tags"
    finished = session.convert_standard_apply(ws_path)
    assert finished["done"] is True
    assert finished["connection_check"]["ok"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["CIRCUIT_A"] == ["102"]
    assert by_net["CIRCUIT_B"] == ["101"]
    assert _wire_conflicts(session) == []


def test_iec_ladder_only_rails_sheet_avoids_collision_and_roundtrips(tmp_path: Path) -> None:
    """A ladder sheet with L+/0V rails (no layout chunk) avoids wire collisions and restores on round-trip."""

    session = Session.create("ladder_only_rails")
    session.set_title_block(standard="IEC")
    sheet = session.sheet()
    sheet.drawing_style = "ladder"
    sheet.rail_hot = "L+"
    sheet.rail_return = "0V"

    session.place("iec.operators.pb_no", ref="S1", x=80.0, y=50.0, snap=False)
    session.place("iec.contactors.coil", ref="K1", x=220.0, y=50.0, snap=False)
    _set_wire(session, "L+", "S1.13", net="L+", number="L+")
    _set_wire(session, "S1.14", "K1.A1", net="RUNG_CONV", number="1-1")
    _set_wire(session, "K1.A2", "0V", net="0V", number="0V")

    session.place("iec.operators.pb_no", ref="S2", x=80.0, y=100.0, snap=False)
    session.place("iec.contactors.coil", ref="K2", x=220.0, y=100.0, snap=False)
    _set_wire(session, "L+", "S2.13", net="L+", number="L+")
    _set_wire(session, "S2.14", "K2.A1", net="RUNG_KEPT", number="101")
    _set_wire(session, "K2.A2", "0V", net="0V", number="0V")

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "ladder_only_nema.pcad.yaml",
        workspace=tmp_path / "ladder_only_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session)["RUNG_KEPT"] == ["101"]
    assert _wire_numbers_by_net(session)["RUNG_CONV"] == ["102"]
    assert _wire_conflicts(session) == []

    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "ladder_only_iec.pcad.yaml",
        workspace=tmp_path / "ladder_only_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session)["RUNG_KEPT"] == ["101"]
    assert _wire_numbers_by_net(session)["RUNG_CONV"] == ["1-1"]
    assert _wire_conflicts(session) == []


def test_same_net_feedthrough_unifies_while_independent_circuit_avoids_kept_number(
    tmp_path: Path,
) -> None:
    """Converting a segment on the same electrical net unifies with its net while another net bumps."""

    session = Session.create("feedthrough_and_independent")
    session.set_title_block(standard="IEC")

    # Circuit 1 passes through a feed-through terminal: panel side is already "101", field side is "1.1".
    session.place("iec.operators.pb_no", ref="S1", x=30.0, y=40.0, snap=False)
    session.place(
        "iec.terminals.x_2p5",
        ref="X1-1",
        x=110.0,
        y=40.0,
        properties={"strip": "X1", "terminal": "1"},
        snap=False,
    )
    session.place("iec.contactors.coil", ref="K1", x=190.0, y=40.0, snap=False)
    _set_wire(session, "S1.14", "X1-1.A", net="NET_SHARED", number="101")
    _set_wire(session, "X1-1.B", "K1.A1", net="NET_SHARED", number="1.1")

    # Circuit 2 is an independent net with "1.2", colliding with Circuit 3's kept "102".
    session.place("iec.operators.pb_no", ref="S2", x=30.0, y=100.0, snap=False)
    session.place("iec.contactors.coil", ref="K2", x=190.0, y=100.0, snap=False)
    _set_wire(session, "S2.14", "K2.A1", net="NET_INDEP_CONV", number="1.2")

    session.place("iec.operators.pb_no", ref="S3", x=30.0, y=160.0, snap=False)
    session.place("iec.contactors.coil", ref="K3", x=190.0, y=160.0, snap=False)
    _set_wire(session, "S3.14", "K3.A1", net="NET_INDEP_KEPT", number="102")

    res = session.convert_standard(
        "nema",
        out=tmp_path / "ft_nema.pcad.yaml",
        workspace=tmp_path / "ft_nema.convert.json",
    )
    assert res["connection_check"]["ok"] is True

    by_net = _wire_numbers_by_net(session)
    assert by_net["NET_SHARED"] == ["101", "101"]
    assert by_net["NET_INDEP_KEPT"] == ["102"]
    assert by_net["NET_INDEP_CONV"] == ["103"]
    assert _wire_conflicts(session) == []


def _export_marker_csv_rows(session: Session, csv_path: Path) -> list[dict[str, str]]:
    export_wire_markers(session.project, session.catalog, csv_path, target="generic")
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _assert_marker_csv_consistency(
    rows: list[dict[str, str]],
    *,
    shared_devices: set[str],
    shared_number: str,
    other_expected: dict[str, str],
) -> None:
    shared_rows = [row for row in rows if row["device"] in shared_devices]
    assert {row["device"] for row in shared_rows} == shared_devices
    assert {row["text"] for row in shared_rows} == {shared_number}

    other_rows = [row for row in rows if row["device"] not in shared_devices]
    assert all(row["text"] != shared_number for row in other_rows)
    for dev, expected_num in other_expected.items():
        dev_rows = [row for row in other_rows if row["device"] == dev]
        assert dev_rows, f"expected wire marker rows for {dev}"
        assert {row["text"] for row in dev_rows} == {expected_num}


def _build_cross_sheet_iec_session(
    name: str,
    *,
    shared_num: str = "1-2",
    s1_indep_num: str | None = None,
    s2_indep_num: str | None = None,
    indep_locked: bool = False,
    net_name: str = "SHARED",
    use_wire_offpage: bool = False,
) -> Session:
    session = Session.create(name, sheet_id="s1", title="Sheet 1")
    session.set_title_block(standard="IEC")
    session.place("iec.operators.pb_no", ref="S1", x=40.0, y=40.0, sheet_id="s1", snap=False)
    if s1_indep_num is not None:
        session.place("iec.operators.pb_no", ref="S2", x=40.0, y=110.0, sheet_id="s1", snap=False)
        session.place("iec.contactors.coil", ref="K2", x=120.0, y=110.0, sheet_id="s1", snap=False)
        w_s1 = session.wire("S2.14", "K2.A1", net="INDEP_S1", sheet_id="s1")
        w_s1.number = s1_indep_num
        w_s1.number_locked = indep_locked

    session.add_sheet("s2", title="Sheet 2")
    session.place("iec.contactors.coil", ref="K1", x=120.0, y=40.0, sheet_id="s2", snap=False)
    if s2_indep_num is not None:
        session.place("iec.operators.pb_no", ref="S3", x=40.0, y=110.0, sheet_id="s2", snap=False)
        session.place("iec.contactors.coil", ref="K3", x=120.0, y=110.0, sheet_id="s2", snap=False)
        w_s2 = session.wire("S3.14", "K3.A1", net="INDEP_S2", sheet_id="s2")
        w_s2.number = s2_indep_num
        w_s2.number_locked = indep_locked

    if use_wire_offpage:
        linked = session.wire_offpage(
            "S1.14",
            "K1.A1",
            from_sheet="s1",
            to_sheet="s2",
            net=net_name or None,
            number=shared_num,
        )
        for sid, wid in (("s1", linked["from_wire"]), ("s2", linked["to_wire"])):
            wire = next(w for w in session.sheet(sid).wires if w.id == wid)
            wire.number = shared_num
            wire.number_locked = False
    else:
        op1 = session.place(
            "iec.connection.offpage",
            ref="OP1",
            x=120.0,
            y=40.0,
            sheet_id="s1",
            properties={
                "link": "SHARED_LINK",
                "role": "to",
                "dest_sheet": "s2",
                "dest_ref": "OP2",
            },
            snap=False,
        )
        op2 = session.place(
            "iec.connection.offpage_from",
            ref="OP2",
            x=40.0,
            y=40.0,
            sheet_id="s2",
            properties={
                "link": "SHARED_LINK",
                "role": "from",
                "dest_sheet": "s1",
                "dest_ref": "OP1",
            },
            snap=False,
        )
        w1 = session.wire("S1.14", f"{op1.id}.A", net=net_name or None, sheet_id="s1")
        w1.number = shared_num
        w1.number_locked = False
        w2 = session.wire(f"{op2.id}.A", "K1.A1", net=net_name or None, sheet_id="s2")
        w2.number = shared_num
        w2.number_locked = False

    return session


@pytest.mark.parametrize(
    ("conflict_layout", "s1_num", "s2_num", "expected_shared"),
    [
        ("s1_has_102", "102", None, "103"),
        ("s2_has_102", None, "102", "103"),
        ("s1_102_s2_103", "102", "103", "104"),
    ],
    ids=["s1_has_102", "s2_has_102", "s1_102_s2_103"],
)
@pytest.mark.parametrize("indep_locked", [False, True], ids=["unlocked", "locked"])
def test_cross_sheet_offpage_iec_to_nema_collision_markers_erc_and_roundtrip(
    conflict_layout: str,
    s1_num: str | None,
    s2_num: str | None,
    expected_shared: str,
    indep_locked: bool,
    tmp_path: Path,
) -> None:
    session = _build_cross_sheet_iec_session(
        f"cross_{conflict_layout}_{indep_locked}",
        shared_num="1-2",
        s1_indep_num=s1_num,
        s2_indep_num=s2_num,
        indep_locked=indep_locked,
    )
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert session.validate() == []

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "cross_nema.pcad.yaml",
        workspace=tmp_path / "cross_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert res_nema["same_netlist"] is True

    s1_nets = _wire_numbers_by_net(session, "s1")
    s2_nets = _wire_numbers_by_net(session, "s2")
    assert s1_nets["SHARED"] == [expected_shared]
    assert s2_nets["SHARED"] == [expected_shared]
    if s1_num is not None:
        assert s1_nets["INDEP_S1"] == [s1_num]
        w_indep_1 = next(w for w in session.sheet("s1").wires if w.net == "INDEP_S1")
        assert w_indep_1.number_locked is indep_locked
    if s2_num is not None:
        assert s2_nets["INDEP_S2"] == [s2_num]
        w_indep_2 = next(w for w in session.sheet("s2").wires if w.net == "INDEP_S2")
        assert w_indep_2.number_locked is indep_locked

    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert wire_number_conflicts(session.project, session.catalog) == []
    assert session.validate() == []

    tag_map = res_nema["tag_map"]
    shared_devs = {tag_map.get("S1", "S1"), tag_map.get("K1", "K1")}
    other_expected: dict[str, str] = {}
    if s1_num is not None:
        other_expected[tag_map.get("S2", "S2")] = s1_num
        other_expected[tag_map.get("K2", "K2")] = s1_num
    if s2_num is not None:
        other_expected[tag_map.get("S3", "S3")] = s2_num
        other_expected[tag_map.get("K3", "K3")] = s2_num

    nema_csv_rows = _export_marker_csv_rows(session, tmp_path / "nema_markers.csv")
    _assert_marker_csv_consistency(
        nema_csv_rows,
        shared_devices=shared_devs,
        shared_number=expected_shared,
        other_expected=other_expected,
    )

    # Round-trip back to IEC restores 1-2 on both sheets and keeps independent numbers intact.
    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "cross_iec.pcad.yaml",
        workspace=tmp_path / "cross_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert res_iec["same_netlist"] is True

    assert _wire_numbers_by_net(session, "s1")["SHARED"] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == ["1-2"]
    if s1_num is not None:
        assert _wire_numbers_by_net(session, "s1")["INDEP_S1"] == [s1_num]
    if s2_num is not None:
        assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == [s2_num]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert session.validate() == []

    iec_other: dict[str, str] = {}
    if s1_num is not None:
        iec_other["S2"] = s1_num
        iec_other["K2"] = s1_num
    if s2_num is not None:
        iec_other["S3"] = s2_num
        iec_other["K3"] = s2_num
    iec_csv_rows = _export_marker_csv_rows(session, tmp_path / "iec_markers.csv")
    _assert_marker_csv_consistency(
        iec_csv_rows,
        shared_devices={"S1", "K1"},
        shared_number="1-2",
        other_expected=iec_other,
    )

    # Re-converting IEC -> NEMA stays idempotent and conflict-free.
    res_nema_again = session.convert_standard(
        "nema",
        out=tmp_path / "cross_nema_2.pcad.yaml",
        workspace=tmp_path / "cross_nema_2.convert.json",
    )
    assert res_nema_again["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session, "s1")["SHARED"] == [expected_shared]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == [expected_shared]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []


@pytest.mark.parametrize(
    ("conflict_layout", "s1_num", "s2_num", "expected_restored"),
    [
        ("s1_has_1_2", "1-2", None, "1-3"),
        ("s2_has_1_2", None, "1-2", "1-3"),
        ("s1_1_2_s2_1_3", "1-2", "1-3", "1-4"),
    ],
    ids=["s1_has_1_2", "s2_has_1_2", "s1_1_2_s2_1_3"],
)
@pytest.mark.parametrize("indep_locked", [False, True], ids=["unlocked", "locked"])
def test_cross_sheet_offpage_nema_to_iec_restore_avoids_collisions_and_keeps_markers_consistent(
    conflict_layout: str,
    s1_num: str | None,
    s2_num: str | None,
    expected_restored: str,
    indep_locked: bool,
    tmp_path: Path,
) -> None:
    session = _build_cross_sheet_iec_session(
        f"cross_restore_{conflict_layout}_{indep_locked}",
        shared_num="1-2",
    )
    res_seed = session.convert_standard(
        "nema",
        out=tmp_path / "seed_nema.pcad.yaml",
        workspace=tmp_path / "seed_nema.convert.json",
    )
    assert res_seed["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session, "s1")["SHARED"] == ["102"]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == ["102"]

    # While in NEMA, add independent circuits occupying 1-2 and/or 1-3 on Sheet 1 and/or Sheet 2.
    if s1_num is not None:
        session.place("nema.operators.pb_no", ref="PB9", x=40.0, y=110.0, sheet_id="s1", snap=False)
        session.place("nema.contactors.coil", ref="M9", x=120.0, y=110.0, sheet_id="s1", snap=False)
        w1 = session.wire("PB9.4", "M9.A1", net="NEW_KEPT_S1", sheet_id="s1")
        w1.number = s1_num
        w1.number_locked = indep_locked
    if s2_num is not None:
        session.place("nema.operators.pb_no", ref="PB10", x=40.0, y=110.0, sheet_id="s2", snap=False)
        session.place("nema.contactors.coil", ref="M10", x=120.0, y=110.0, sheet_id="s2", snap=False)
        w2 = session.wire("PB10.4", "M10.A1", net="NEW_KEPT_S2", sheet_id="s2")
        w2.number = s2_num
        w2.number_locked = indep_locked

    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []

    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "restore_iec.pcad.yaml",
        workspace=tmp_path / "restore_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert res_iec["same_netlist"] is True

    assert _wire_numbers_by_net(session, "s1")["SHARED"] == [expected_restored]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == [expected_restored]
    if s1_num is not None:
        assert _wire_numbers_by_net(session, "s1")["NEW_KEPT_S1"] == [s1_num]
    if s2_num is not None:
        assert _wire_numbers_by_net(session, "s2")["NEW_KEPT_S2"] == [s2_num]

    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert wire_number_conflicts(session.project, session.catalog) == []
    assert session.validate() == []

    tag_map = res_iec["tag_map"]
    shared_devs = {
        tag_map.get(res_seed["tag_map"].get("S1", "S1"), "S1"),
        tag_map.get(res_seed["tag_map"].get("K1", "K1"), "K1"),
    }
    other_expected: dict[str, str] = {}
    if s1_num is not None:
        other_expected[tag_map.get("PB9", "PB9")] = s1_num
        other_expected[tag_map.get("M9", "M9")] = s1_num
    if s2_num is not None:
        other_expected[tag_map.get("PB10", "PB10")] = s2_num
        other_expected[tag_map.get("M10", "M10")] = s2_num

    csv_rows = _export_marker_csv_rows(session, tmp_path / "restore_iec_markers.csv")
    _assert_marker_csv_consistency(
        csv_rows,
        shared_devices=shared_devs,
        shared_number=expected_restored,
        other_expected=other_expected,
    )


def test_cross_sheet_wire_offpage_stepwise_and_cable_sync_roundtrips(tmp_path: Path) -> None:
    session = _build_cross_sheet_iec_session(
        "cross_stepwise_cable",
        shared_num="1-2",
        s2_indep_num="102",
        indep_locked=False,
        use_wire_offpage=True,
    )
    w_s1_shared = next(w for w in session.sheet("s1").wires if w.net == "SHARED")
    w_s2_shared = next(w for w in session.sheet("s2").wires if w.net == "SHARED")
    session.project.cables.append(
        Cable(
            tag="W501",
            kind="field",
            from_device="S1",
            to_device="K1",
            from_terminals=["S1.14"],
            to_terminals=["K1.A1"],
            cable_type="2C #16 TC-ER",
            conductors=2,
            gauge="#16",
            assignments=[
                CableConductor(
                    id="1",
                    panel_terminal="S1.14",
                    field_terminal="K1.A1",
                    sheet="s2",
                    wire_id=w_s2_shared.id,
                    wire_number="1-2",
                    role="signal",
                ),
                CableConductor(
                    id="2",
                    panel_terminal="S1.14",
                    field_terminal="K1.A1",
                    sheet="s1",
                    wire_id="",
                    wire_number="1-2",
                    role="signal",
                ),
            ],
        )
    )
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []

    out_nema = tmp_path / "step_cross_nema.pcad.yaml"
    ws_nema = tmp_path / "step_cross_nema.convert.json"
    plan = session.convert_standard_plan("nema", out=out_nema, workspace=ws_nema)
    assert plan["pending"]

    step_tags = session.convert_standard_next(ws_nema)
    assert step_tags["chunk"]["id"] == "tags"

    # Sheet 1 converts before Sheet 2 and must already avoid Sheet 2's kept 102.
    step_s1 = session.convert_standard_next(ws_nema)
    assert step_s1["chunk"]["id"] == "s1:symbols"
    s1_after_step = next(w for w in session.sheet("s1").wires if w.id == w_s1_shared.id)
    assert s1_after_step.number == "103"

    finished = session.convert_standard_apply(ws_nema)
    assert finished["done"] is True
    assert finished["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session, "s1")["SHARED"] == ["103"]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == ["103"]
    assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == ["102"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert session.validate() == []

    cable = session.project.cables[0]
    assert [land.wire_number for land in cable.assignments] == ["103", "103"]

    tag_map = finished["tag_map"]
    csv_rows = _export_marker_csv_rows(session, tmp_path / "step_cross_markers.csv")
    _assert_marker_csv_consistency(
        csv_rows,
        shared_devices={tag_map.get("S1", "S1"), tag_map.get("K1", "K1")},
        shared_number="103",
        other_expected={
            tag_map.get("S3", "S3"): "102",
            tag_map.get("K3", "K3"): "102",
        },
    )

    # Round-trip back to IEC restores 1-2 on both sheets and on both cable conductors.
    res_back = session.convert_standard(
        "iec",
        out=tmp_path / "step_cross_iec.pcad.yaml",
        workspace=tmp_path / "step_cross_iec.convert.json",
    )
    assert res_back["connection_check"]["ok"] is True
    assert _wire_numbers_by_net(session, "s1")["SHARED"] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == ["102"]
    assert [land.wire_number for land in session.project.cables[0].assignments] == ["1-2", "1-2"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []


def test_cross_sheet_offpage_link_only_blank_net_avoids_collision_and_roundtrips(
    tmp_path: Path,
) -> None:
    """Off-page arrows joined only by link property (blank wire.net) stay unified and conflict-free."""

    session = _build_cross_sheet_iec_session(
        "cross_link_only",
        shared_num="1-2",
        s2_indep_num="102",
        indep_locked=False,
        net_name="",
        use_wire_offpage=False,
    )
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "link_only_nema.pcad.yaml",
        workspace=tmp_path / "link_only_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert [w.number for w in session.sheet("s1").wires] == ["103"]
    assert _wire_numbers_by_net(session, "s2")[""] == ["103"]
    assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == ["102"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []

    tag_map = res_nema["tag_map"]
    csv_rows = _export_marker_csv_rows(session, tmp_path / "link_only_markers.csv")
    _assert_marker_csv_consistency(
        csv_rows,
        shared_devices={tag_map.get("S1", "S1"), tag_map.get("K1", "K1")},
        shared_number="103",
        other_expected={
            tag_map.get("S3", "S3"): "102",
            tag_map.get("K3", "K3"): "102",
        },
    )

    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "link_only_iec.pcad.yaml",
        workspace=tmp_path / "link_only_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert [w.number for w in session.sheet("s1").wires] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")[""] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == ["102"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []


def test_cross_sheet_iec_control_consolidation_avoids_collision_and_roundtrips(
    tmp_path: Path,
) -> None:
    """Two IEC control sheets that consolidate onto one NEMA ladder sheet avoid cross-sheet wire collisions."""

    session = Session.create("cross_control_consolidate", sheet_id="s1", title="Control 1")
    session.set_title_block(standard="IEC")
    s1 = session.sheet("s1")
    s1.drawing_style = "iec"
    s1.rail_hot = "L+"
    s1.rail_return = "0V"
    session.place("iec.operators.pb_no", ref="S1", x=70.0, y=65.0, rotation=90, sheet_id="s1", snap=False)
    op1 = session.place(
        "iec.connection.offpage",
        ref="OP1",
        x=70.0,
        y=155.0,
        rotation=90,
        sheet_id="s1",
        properties={"link": "SHARED_CTRL", "role": "to", "label": "/2.1 SHARED"},
        snap=False,
    )
    _set_wire(session, "L+", "S1.13", net="L+", number="L+")
    w_s1 = session.wire("S1.14", f"{op1.id}.A", net="SHARED", sheet_id="s1")
    w_s1.number = "1-2"
    w_s1.number_locked = False

    s2 = session.add_sheet("s2", title="Control 2")
    s2.drawing_style = "iec"
    s2.rail_hot = "L+"
    s2.rail_return = "0V"
    session.set_active_sheet("s2")
    op2 = session.place(
        "iec.connection.offpage_from",
        ref="OP2",
        x=70.0,
        y=40.0,
        rotation=90,
        sheet_id="s2",
        properties={"link": "SHARED_CTRL", "role": "from", "label": "/1.1 SHARED"},
        snap=False,
    )
    session.place("iec.contactors.coil", ref="K1", x=70.0, y=155.0, rotation=90, sheet_id="s2", snap=False)
    w_s2 = session.wire(f"{op2.id}.A", "K1.A1", net="SHARED", sheet_id="s2")
    w_s2.number = "1-2"
    w_s2.number_locked = False
    _set_wire(session, "K1.A2", "0V", net="0V", number="0V")

    session.place("iec.operators.pb_no", ref="S2", x=160.0, y=65.0, rotation=90, sheet_id="s2", snap=False)
    session.place("iec.contactors.coil", ref="K2", x=160.0, y=155.0, rotation=90, sheet_id="s2", snap=False)
    _set_wire(session, "L+", "S2.13", net="L+", number="L+")
    w_indep = session.wire("S2.14", "K2.A1", net="INDEP_S2", sheet_id="s2")
    w_indep.number = "102"
    w_indep.number_locked = False
    _set_wire(session, "K2.A2", "0V", net="0V", number="0V")

    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []

    res_nema = session.convert_standard(
        "nema",
        out=tmp_path / "cons_nema.pcad.yaml",
        workspace=tmp_path / "cons_nema.convert.json",
    )
    assert res_nema["connection_check"]["ok"] is True
    assert len(session.project.sheets) == 1
    ctrl_nets = _wire_numbers_by_net(session, session.project.sheets[0].id)
    assert ctrl_nets["SHARED"] == ["103"]
    assert ctrl_nets["INDEP_S2"] == ["102"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert session.validate() == []

    tag_map = res_nema["tag_map"]
    csv_rows = _export_marker_csv_rows(session, tmp_path / "cons_nema_markers.csv")
    shared_rows = [
        row
        for row in csv_rows
        if (row["device"] == tag_map.get("S1", "S1") and row["pin"] == "4")
        or (row["device"] == tag_map.get("K1", "K1") and row["pin"] == "A1")
    ]
    assert len(shared_rows) == 2
    assert {row["text"] for row in shared_rows} == {"103"}
    indep_rows = [
        row
        for row in csv_rows
        if (row["device"] == tag_map.get("S2", "S2") and row["pin"] == "4")
        or (row["device"] == tag_map.get("K2", "K2") and row["pin"] == "A1")
    ]
    assert len(indep_rows) == 2
    assert {row["text"] for row in indep_rows} == {"102"}

    # Round-trip back to IEC unconsolidates and restores 1-2 on both sheets and 102 on Sheet 2.
    res_iec = session.convert_standard(
        "iec",
        out=tmp_path / "cons_iec.pcad.yaml",
        workspace=tmp_path / "cons_iec.convert.json",
    )
    assert res_iec["connection_check"]["ok"] is True
    assert len(session.project.sheets) == 2
    assert _wire_numbers_by_net(session, "s1")["SHARED"] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["SHARED"] == ["1-2"]
    assert _wire_numbers_by_net(session, "s2")["INDEP_S2"] == ["102"]
    assert _wire_conflicts(session) == []
    assert _cross_sheet_conflicts(session) == []
    assert session.validate() == []
