"""Regression tests for IEC <-> NEMA wire-number collision avoidance."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.checks import Finding, run_checks
from panelcad.core.electrical import wire_number_conflicts
from panelcad.io.wire_markers import marker_rows


def _wire_conflicts(session: Session) -> list[Finding]:
    return [
        item
        for item in run_checks(session.project, session.catalog)
        if item.check == "wire_number_conflict"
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
