"""Regression tests for preserving wire numbers across feed-through toggles."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.wire_numbering import release_feedthrough_numbers


def _wire_numbers_by_id(session: Session) -> dict[str, str]:
    return {wire.id: wire.number for sheet in session.project.sheets for wire in sheet.wires}


def _wire_locks_by_id(session: Session) -> dict[str, bool]:
    return {wire.id: wire.number_locked for sheet in session.project.sheets for wire in sheet.wires}


def test_disabled_auto_numbering_preserves_feedthrough_numbers_on_toggle_and_reopen(
    tmp_path: Path,
) -> None:
    session = Session.create("Disabled Feedthrough")
    session.place("iec.contactors.coil", ref="K1", x=20, y=20, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB1", x=70, y=20, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=120, y=20, snap=False)

    session.place("nema.operators.pb_no", ref="PB1", x=20, y=70, snap=False)
    session.place("nema.terminals.feed_through", ref="TB2", x=70, y=70, snap=False)
    session.place("nema.operators.limit_nc", ref="LS1", x=120, y=70, snap=False)

    session.place("iec.contactors.coil", ref="K2", x=20, y=120, snap=False)
    session.place("iec.operators.pilot_light", ref="H2", x=120, y=120, snap=False)

    w_num_a = session.wire("K1.A1", "TB1.A", wire_id="w_num_a")
    w_num_b = session.wire("TB1.B", "H1.X1", wire_id="w_num_b")
    w_conv_a = session.wire("K1.A2", "TB2.A", wire_id="w_conv_a")
    w_conv_b = session.wire("TB2.B", "H1.X2", wire_id="w_conv_b")
    w_non_ft = session.wire("K2.A1", "H2.X1", wire_id="w_non_ft")

    session.set_wire_spec(w_conv_a.id, number="24V", locked=False)
    session.set_wire_spec(w_conv_b.id, number="24V", locked=False)
    session.set_wire_spec(w_non_ft.id, number="305", locked=False)

    assert w_num_a.number == "101"
    assert w_num_b.number == "101"
    assert w_num_a.number_locked is False
    assert w_num_b.number_locked is False

    expected_numbers = {
        "w_num_a": "101",
        "w_num_b": "101",
        "w_conv_a": "24V",
        "w_conv_b": "24V",
        "w_non_ft": "305",
    }
    expected_locks = {wid: False for wid in expected_numbers}

    # Disable auto-numbering, then toggle split_feedthrough on via session API.
    session.set_wire_numbering(enabled=False)
    assert session.wire_numbering()["enabled"] is False
    assert session.wire_numbering()["split_feedthrough"] is False

    settings = session.set_wire_numbering(split_feedthrough=True)
    assert settings["enabled"] is False
    assert settings["split_feedthrough"] is True
    assert _wire_numbers_by_id(session) == expected_numbers
    assert _wire_locks_by_id(session) == expected_locks
    assert release_feedthrough_numbers(session.project, session.catalog) == 0
    assert _wire_numbers_by_id(session) == expected_numbers

    # Survives save and reopen with split_feedthrough=True.
    split_file = tmp_path / "disabled_split.pcad.yaml"
    session.save(split_file)
    reopened = Session.open(split_file)
    assert reopened.wire_numbering()["enabled"] is False
    assert reopened.wire_numbering()["split_feedthrough"] is True
    assert _wire_numbers_by_id(reopened) == expected_numbers

    # Toggling split_feedthrough back off while disabled also leaves numbers intact.
    settings_off = reopened.set_wire_numbering(split_feedthrough=False)
    assert settings_off["enabled"] is False
    assert settings_off["split_feedthrough"] is False
    assert _wire_numbers_by_id(reopened) == expected_numbers

    unified_file = tmp_path / "disabled_unified.pcad.yaml"
    reopened.save(unified_file)
    reopened_off = Session.open(unified_file)
    assert reopened_off.wire_numbering()["enabled"] is False
    assert reopened_off.wire_numbering()["split_feedthrough"] is False
    assert _wire_numbers_by_id(reopened_off) == expected_numbers

    # Disabling auto-numbering and toggling split in the same call must also keep numbers.
    same_call = Session.create("Same Call Disable")
    same_call.place("nema.operators.pb_no", ref="PB1", x=20, y=20, snap=False)
    same_call.place("nema.terminals.feed_through", ref="TB1", x=70, y=20, snap=False)
    same_call.place("nema.operators.limit_nc", ref="LS1", x=120, y=20, snap=False)
    wa = same_call.wire("PB1.3", "TB1.A", wire_id="wa")
    wb = same_call.wire("TB1.B", "LS1.1", wire_id="wb")
    assert (wa.number, wb.number) == ("101", "101")
    same_call.set_wire_numbering(enabled=False, split_feedthrough=True)
    assert (wa.number, wb.number) == ("101", "101")


def test_enabled_auto_numbering_preserves_unlocked_conventional_names_on_feedthrough() -> None:
    session = Session.create("Conventional Feedthrough")
    names = ("24V", "0V", "L1", "N", "PE")
    wire_pairs: list[tuple[str, str, str]] = []

    for idx, conv in enumerate(names, start=1):
        y = float(idx * 40)
        left_ref = f"K{idx}"
        tb_ref = f"TB{idx}"
        right_ref = f"H{idx}"
        session.place("iec.contactors.coil", ref=left_ref, x=20, y=y, snap=False)
        session.place("iec.terminals.x_2p5", ref=tb_ref, x=70, y=y, snap=False)
        session.place("iec.operators.pilot_light", ref=right_ref, x=120, y=y, snap=False)
        w_a = session.wire(f"{left_ref}.A1", f"{tb_ref}.A", wire_id=f"w_{idx}_a")
        w_b = session.wire(f"{tb_ref}.B", f"{right_ref}.X1", wire_id=f"w_{idx}_b")
        # Assign conventional names while explicitly unlocked and without wire.net
        # so preservation relies on wire_numbering.is_protected rather than lock/net.
        session.set_wire_spec(w_a.id, number=conv, locked=False)
        session.set_wire_spec(w_b.id, number=conv, locked=False)
        wire_pairs.append((w_a.id, w_b.id, conv))

    # Also test a conventional net propagated across a feed-through terminal where
    # only the source wire carries net="24V" and the downstream wire has no net.
    session.place("iec.power.psu_24v_5a", ref="G1", x=20, y=260, snap=False)
    session.place("nema.terminals.feed_through", ref="TB_PROP", x=70, y=260, snap=False)
    session.place("iec.operators.pilot_light", ref="H_PROP", x=120, y=260, snap=False)
    w_prop_in = session.wire("G1.plus", "TB_PROP.A", net="24V", wire_id="w_prop_in")
    w_prop_out = session.wire("TB_PROP.B", "H_PROP.X1", wire_id="w_prop_out")
    assert w_prop_in.number == "24V"
    assert w_prop_out.number == "24V"
    assert w_prop_in.number_locked is False
    assert w_prop_out.number_locked is False
    assert not w_prop_out.net

    # Baseline parity check: number_wires(overwrite=True) preserves all of them.
    session.number_wires(overwrite=True)
    for wa_id, wb_id, conv in wire_pairs:
        wa = session.find_wire(wire_id=wa_id)
        wb = session.find_wire(wire_id=wb_id)
        assert wa.number == conv and wa.number_locked is False
        assert wb.number == conv and wb.number_locked is False
    assert w_prop_in.number == "24V"
    assert w_prop_out.number == "24V"

    # Toggle split_feedthrough ON -> all unlocked conventional names must survive.
    session.set_wire_numbering(split_feedthrough=True)
    for wa_id, wb_id, conv in wire_pairs:
        wa = session.find_wire(wire_id=wa_id)
        wb = session.find_wire(wire_id=wb_id)
        assert wa.number == conv and wa.number_locked is False
        assert wb.number == conv and wb.number_locked is False
    assert w_prop_in.number == "24V" and w_prop_in.number_locked is False
    assert w_prop_out.number == "24V" and w_prop_out.number_locked is False

    # Toggle split_feedthrough OFF -> all unlocked conventional names still survive.
    session.set_wire_numbering(split_feedthrough=False)
    for wa_id, wb_id, conv in wire_pairs:
        wa = session.find_wire(wire_id=wa_id)
        wb = session.find_wire(wire_id=wb_id)
        assert wa.number == conv and wa.number_locked is False
        assert wb.number == conv and wb.number_locked is False
    assert w_prop_in.number == "24V" and w_prop_in.number_locked is False
    assert w_prop_out.number == "24V" and w_prop_out.number_locked is False


def test_project_and_sheet_rail_extras_preserved_on_feedthrough_toggles() -> None:
    session = Session.create("Rail Extras")
    session.set_title_block(rail_hot="X1", rail_return="X2")

    # Sheet 1 uses project rails X1 / X2 (not in global _CONVENTIONAL).
    session.place("iec.contactors.coil", ref="K1", x=20, y=20, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB1", x=70, y=20, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=120, y=20, snap=False)
    w_x1_a = session.wire("K1.A1", "TB1.A", wire_id="w_x1_a")
    w_x1_b = session.wire("TB1.B", "H1.X1", wire_id="w_x1_b")
    session.set_wire_spec(w_x1_a.id, number="X1", locked=False)
    session.set_wire_spec(w_x1_b.id, number="X1", locked=False)

    session.place("iec.contactors.coil", ref="K2", x=20, y=70, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB2", x=70, y=70, snap=False)
    session.place("iec.operators.pilot_light", ref="H2", x=120, y=70, snap=False)
    w_x2_a = session.wire("K2.A1", "TB2.A", wire_id="w_x2_a")
    w_x2_b = session.wire("TB2.B", "H2.X1", wire_id="w_x2_b")
    session.set_wire_spec(w_x2_a.id, number="X2", locked=False)
    session.set_wire_spec(w_x2_b.id, number="X2", locked=False)

    # Sheet 2 defines sheet-specific rail names BUS_A / BUS_B plus a normal numeric pair.
    sheet2 = session.add_sheet("ctrl", kind="schematic")
    sheet2.rail_hot = "BUS_A"
    sheet2.rail_return = "BUS_B"
    session.place("iec.contactors.coil", ref="K3", x=20, y=20, sheet_id="ctrl", snap=False)
    session.place("iec.terminals.x_2p5", ref="TB3", x=70, y=20, sheet_id="ctrl", snap=False)
    session.place("iec.operators.pilot_light", ref="H3", x=120, y=20, sheet_id="ctrl", snap=False)
    w_bus_a = session.wire("K3.A1", "TB3.A", sheet_id="ctrl", wire_id="w_bus_a")
    w_bus_b = session.wire("TB3.B", "H3.X1", sheet_id="ctrl", wire_id="w_bus_b")
    session.set_wire_spec(w_bus_a.id, sheet_id="ctrl", number="BUS_A", locked=False)
    session.set_wire_spec(w_bus_b.id, sheet_id="ctrl", number="BUS_B", locked=False)

    session.place("iec.contactors.coil", ref="K4", x=20, y=70, sheet_id="ctrl", snap=False)
    session.place("iec.terminals.x_2p5", ref="TB4", x=70, y=70, sheet_id="ctrl", snap=False)
    session.place("iec.operators.pilot_light", ref="H4", x=120, y=70, sheet_id="ctrl", snap=False)
    w_norm_a = session.wire("K4.A1", "TB4.A", sheet_id="ctrl", wire_id="w_norm_a")
    w_norm_b = session.wire("TB4.B", "H4.X1", sheet_id="ctrl", wire_id="w_norm_b")
    assert w_norm_a.number == w_norm_b.number == "201"

    # Matches number_wires(overwrite=True) protection rules.
    session.number_wires(overwrite=True)
    assert (w_x1_a.number, w_x1_b.number) == ("X1", "X1")
    assert (w_x2_a.number, w_x2_b.number) == ("X2", "X2")
    assert (w_bus_a.number, w_bus_b.number) == ("BUS_A", "BUS_B")

    # Split ON preserves rail extras and splits the normal numeric feed-through pair.
    session.set_wire_numbering(split_feedthrough=True)
    assert (w_x1_a.number, w_x1_b.number) == ("X1", "X1")
    assert (w_x2_a.number, w_x2_b.number) == ("X2", "X2")
    assert (w_bus_a.number, w_bus_b.number) == ("BUS_A", "BUS_B")
    assert w_norm_a.number == "201"
    assert w_norm_b.number == "202"

    # Split OFF preserves rail extras and unifies the normal numeric feed-through pair.
    session.set_wire_numbering(split_feedthrough=False)
    assert (w_x1_a.number, w_x1_b.number) == ("X1", "X1")
    assert (w_x2_a.number, w_x2_b.number) == ("X2", "X2")
    assert (w_bus_a.number, w_bus_b.number) == ("BUS_A", "BUS_B")
    assert w_norm_a.number == "201"
    assert w_norm_b.number == "201"


def test_locked_wire_numbers_and_locked_blanks_survive_feedthrough_toggles() -> None:
    session = Session.create("Locked Feedthrough")

    # Pair 1: both sides locked to custom values.
    session.place("iec.contactors.coil", ref="K1", x=20, y=20, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB1", x=70, y=20, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=120, y=20, snap=False)
    w_lock_a = session.wire("K1.A1", "TB1.A", number="LOCK-A", wire_id="w_lock_a")
    w_lock_b = session.wire("TB1.B", "H1.X1", number="LOCK-B", wire_id="w_lock_b")

    # Pair 2: locked side + unlocked side.
    session.place("iec.contactors.coil", ref="K2", x=20, y=70, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB2", x=70, y=70, snap=False)
    session.place("iec.operators.pilot_light", ref="H2", x=120, y=70, snap=False)
    w_mix_locked = session.wire("K2.A1", "TB2.A", number="W77", wire_id="w_mix_locked")
    w_mix_auto = session.wire("TB2.B", "H2.X1", wire_id="w_mix_auto")
    assert w_mix_locked.number == "W77" and w_mix_locked.number_locked is True
    assert w_mix_auto.number == "W77" and w_mix_auto.number_locked is False

    # Pair 3: locked blank on both sides.
    session.place("iec.contactors.coil", ref="K3", x=20, y=120, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB3", x=70, y=120, snap=False)
    session.place("iec.operators.pilot_light", ref="H3", x=120, y=120, snap=False)
    w_blank_a = session.wire("K3.A1", "TB3.A", wire_id="w_blank_a")
    w_blank_b = session.wire("TB3.B", "H3.X1", wire_id="w_blank_b")
    session.set_wire_spec(w_blank_a.id, number="", locked=True)
    session.set_wire_spec(w_blank_b.id, number="", locked=True)

    # Toggle split ON.
    session.set_wire_numbering(split_feedthrough=True)
    assert (w_lock_a.number, w_lock_a.number_locked) == ("LOCK-A", True)
    assert (w_lock_b.number, w_lock_b.number_locked) == ("LOCK-B", True)
    assert (w_mix_locked.number, w_mix_locked.number_locked) == ("W77", True)
    assert w_mix_auto.number == "101" and w_mix_auto.number_locked is False
    assert (w_blank_a.number, w_blank_a.number_locked) == ("", True)
    assert (w_blank_b.number, w_blank_b.number_locked) == ("", True)

    # Toggle split OFF.
    session.set_wire_numbering(split_feedthrough=False)
    assert (w_lock_a.number, w_lock_a.number_locked) == ("LOCK-A", True)
    assert (w_lock_b.number, w_lock_b.number_locked) == ("LOCK-B", True)
    assert (w_mix_locked.number, w_mix_locked.number_locked) == ("W77", True)
    assert w_mix_auto.number == "W77" and w_mix_auto.number_locked is False
    assert (w_blank_a.number, w_blank_a.number_locked) == ("", True)
    assert (w_blank_b.number, w_blank_b.number_locked) == ("", True)


@pytest.mark.parametrize(
    ("scheme", "terminal_lib", "first_num", "second_num"),
    [
        ("sheet_line", "nema.terminals.feed_through", "101", "102"),
        ("iec", "iec.terminals.x_2p5", "1-1", "1-2"),
    ],
)
def test_normal_numeric_feedthrough_wires_split_and_unify_by_scheme(
    scheme: str,
    terminal_lib: str,
    first_num: str,
    second_num: str,
) -> None:
    session = Session.create(f"Scheme {scheme}")
    session.set_wire_numbering(scheme=scheme, start=1, enabled=True, split_feedthrough=False)

    session.place("nema.operators.pb_no", ref="PB1", x=20, y=40, snap=False)
    session.place(terminal_lib, ref="TB1", x=70, y=40, snap=False)
    session.place("nema.operators.limit_nc", ref="LS1", x=120, y=40, snap=False)

    w_left = session.wire("PB1.3", "TB1.A", wire_id="w_left")
    w_right = session.wire("TB1.B", "LS1.1", wire_id="w_right")
    assert (w_left.number, w_right.number) == (first_num, first_num)
    assert w_left.number_locked is False
    assert w_right.number_locked is False

    # Split ON -> distinct numbers in active scheme.
    session.set_wire_numbering(split_feedthrough=True)
    assert (w_left.number, w_right.number) == (first_num, second_num)
    assert w_left.number_locked is False
    assert w_right.number_locked is False

    # Split OFF -> unified back to one number in active scheme.
    session.set_wire_numbering(split_feedthrough=False)
    assert (w_left.number, w_right.number) == (first_num, first_num)
    assert w_left.number_locked is False
    assert w_right.number_locked is False


def test_wires_not_landing_on_feedthrough_terminals_are_unaffected() -> None:
    session = Session.create("Non Feedthrough")

    # Ordinary device-to-device wire (unlocked custom numeric value).
    session.place("iec.contactors.coil", ref="K1", x=20, y=20, snap=False)
    session.place("iec.operators.pilot_light", ref="H1", x=120, y=20, snap=False)
    w_direct = session.wire("K1.A1", "H1.X1", wire_id="w_direct")
    session.set_wire_spec(w_direct.id, number="450", locked=False)

    # PE terminal is not a feed-through terminal.
    session.place("nema.operators.pb_no", ref="PB1", x=20, y=70, snap=False)
    session.place("nema.terminals.pe", ref="PE1", x=70, y=70, snap=False)
    session.place("nema.operators.limit_nc", ref="LS1", x=120, y=70, snap=False)
    w_pe_a = session.wire("PB1.3", "PE1.A", wire_id="w_pe_a")
    w_pe_b = session.wire("PE1.B", "LS1.1", wire_id="w_pe_b")
    session.set_wire_spec(w_pe_a.id, number="451", locked=False)
    session.set_wire_spec(w_pe_b.id, number="452", locked=False)

    # Feed-through pair on the same sheet to prove the toggle actively runs.
    session.place("nema.operators.pb_no", ref="PB2", x=20, y=120, snap=False)
    session.place("nema.terminals.feed_through", ref="TB1", x=70, y=120, snap=False)
    session.place("nema.operators.limit_nc", ref="LS2", x=120, y=120, snap=False)
    w_ft_a = session.wire("PB2.3", "TB1.A", wire_id="w_ft_a")
    w_ft_b = session.wire("TB1.B", "LS2.1", wire_id="w_ft_b")
    assert (w_ft_a.number, w_ft_b.number) == ("101", "101")

    session.set_wire_numbering(split_feedthrough=True)
    assert (w_ft_a.number, w_ft_b.number) == ("101", "102")
    assert w_direct.number == "450" and w_direct.number_locked is False
    assert w_pe_a.number == "451" and w_pe_a.number_locked is False
    assert w_pe_b.number == "452" and w_pe_b.number_locked is False

    session.set_wire_numbering(split_feedthrough=False)
    assert (w_ft_a.number, w_ft_b.number) == ("101", "101")
    assert w_direct.number == "450" and w_direct.number_locked is False
    assert w_pe_a.number == "451" and w_pe_a.number_locked is False
    assert w_pe_b.number == "452" and w_pe_b.number_locked is False
