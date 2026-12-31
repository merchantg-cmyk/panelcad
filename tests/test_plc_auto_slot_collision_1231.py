"""Regression tests for automatic PLC slot assignment colliding with later explicit slots."""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.plc_tags import (
    keyence_address_collisions,
    omron_address_collisions,
    render_tags,
    tia_byte_collisions,
)

_LOGIX_SPEC_RE = re.compile(r"^Local:(\d+):([IO])\.(?:Pt|Ch)(\d+)\.Data$")


def _studio5000_alias_rows(text: str) -> list[tuple[str, str]]:
    """Return (name, specifier) pairs from Studio 5000 ALIAS lines."""

    rows = list(csv.reader(text.splitlines()))
    return [(row[2], row[5]) for row in rows if row and row[0] == "ALIAS" and len(row) >= 6]


def _studio5000_slot(specifier: str) -> int:
    match = _LOGIX_SPEC_RE.fullmatch(specifier)
    assert match is not None, specifier
    return int(match.group(1))


def _module_slots_from_studio5000(
    io_rows: list[dict[str, str]],
    studio_text: str,
) -> dict[str, set[int]]:
    aliases = _studio5000_alias_rows(studio_text)
    assert len(aliases) == len(io_rows)
    slots_by_module: dict[str, set[int]] = {}
    for io_row, (_name, specifier) in zip(io_rows, aliases, strict=True):
        module = io_row["module"]
        slots_by_module.setdefault(module, set()).add(_studio5000_slot(specifier))
    return slots_by_module


def _tia_csv_addresses(text: str) -> list[str]:
    body = [line for line in text.splitlines() if line and not line.startswith("#")]
    return [row[2] for row in csv.reader(body[1:])]


def _domore_elements(text: str) -> list[str]:
    return [row[0] for row in csv.reader(text.splitlines()) if row]


def _keyence_devices(text: str) -> list[str]:
    body = [line for line in text.splitlines() if line and not line.startswith("#")]
    return [row[1] for row in csv.reader(body[1:])]


def _sysmac_addresses(text: str) -> list[str]:
    body = [line for line in text.splitlines() if line and not line.startswith("#")]
    return [row[2] for row in csv.reader(body[1:])]


def _cxprogrammer_addresses(text: str) -> list[str]:
    return [line.split("\t")[2] for line in text.splitlines() if line]


def _io_row(
    module: str,
    address: str,
    io_type: str,
    tag: str,
    *,
    slot: str = "",
    description: str = "",
    wire: str = "",
    sheet_address: str = "",
    address_style: str = "",
) -> dict[str, str]:
    row: dict[str, str] = {
        "module": module,
        "address": address,
        "type": io_type,
        "tag": tag,
        "description": description or tag,
        "wire": wire,
        "device": tag,
        "spare": "no",
        "slot": slot,
    }
    if sheet_address:
        row["sheet_address"] = sheet_address
    if address_style:
        row["address_style"] = address_style
    return row


def test_later_explicit_slot_one_skips_for_earlier_automatic_modules(tmp_path: Path) -> None:
    session = Session.create("Slot One Collision")
    session.place("iec.plc.compact_16dio", ref="PLC1", x=60, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC2", x=220, y=40)
    session.set_component_properties("PLC2", {"slot": "1"})
    session.place("iec.operators.pb_no", ref="S1", x=20, y=40)
    session.place("iec.contactors.coil", ref="CR1", x=140, y=40)
    session.place("iec.operators.pb_no", ref="S2", x=180, y=40)
    session.place("iec.contactors.coil", ref="CR2", x=300, y=40)
    session.wire("S1.14", "PLC1.I0_0", number="101")
    session.wire("PLC1.Q0_0", "CR1.A1", number="102")
    session.wire("S2.14", "PLC2.I0_0", number="201")
    session.wire("PLC2.Q0_0", "CR2.A1", number="202")

    rows = session.io_rows()
    assert len(rows) == 16

    studio = render_tags(rows, target="studio5000")
    aliases = _studio5000_alias_rows(studio)
    specifiers = [spec for _name, spec in aliases]
    assert len(specifiers) == 16
    assert len(specifiers) == len(set(specifiers))

    by_name = dict(aliases)
    assert by_name["S1"] == "Local:2:I.Pt00.Data"
    assert by_name["CR1"] == "Local:2:O.Pt00.Data"
    assert by_name["S2"] == "Local:1:I.Pt00.Data"
    assert by_name["CR2"] == "Local:1:O.Pt00.Data"

    slots = _module_slots_from_studio5000(rows, studio)
    assert slots == {"PLC1": {2}, "PLC2": {1}}

    exported_path = tmp_path / "studio5000.csv"
    session.export_plc_tags(exported_path, target="studio5000")
    file_aliases = _studio5000_alias_rows(exported_path.read_text(encoding="utf-8"))
    file_specs = [spec for _name, spec in file_aliases]
    assert len(file_specs) == len(set(file_specs)) == 16

    four_mod = Session.create("Multiple Auto Before Explicit Slot One")
    four_mod.place("iec.plc.compact_16dio", ref="PLC1", x=40, y=40)
    four_mod.place("iec.plc.compact_16dio", ref="PLC2", x=140, y=40)
    four_mod.place("iec.plc.compact_16dio", ref="PLC3", x=240, y=40)
    four_mod.place("iec.plc.compact_16dio", ref="PLC4", x=340, y=40)
    four_mod.set_component_properties("PLC3", {"slot": "1"})

    four_rows = four_mod.io_rows()
    four_studio = render_tags(four_rows, target="studio5000")
    four_specs = [spec for _name, spec in _studio5000_alias_rows(four_studio)]
    assert len(four_specs) == len(set(four_specs)) == len(four_rows)
    assert _module_slots_from_studio5000(four_rows, four_studio) == {
        "PLC1": {2},
        "PLC2": {3},
        "PLC3": {1},
        "PLC4": {4},
    }


def test_later_explicit_slot_two_allows_slot_one_and_skips_slot_two() -> None:
    session = Session.create("Explicit Slot Two Later")
    session.place("iec.plc.compact_16dio", ref="PLC1", x=40, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC2", x=140, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC3", x=240, y=40)
    session.set_component_properties("PLC3", {"slot": "2"})

    rows = session.io_rows()
    studio = render_tags(rows, target="studio5000")
    specifiers = [spec for _name, spec in _studio5000_alias_rows(studio)]
    assert len(specifiers) == len(set(specifiers)) == len(rows)
    assert _module_slots_from_studio5000(rows, studio) == {
        "PLC1": {1},
        "PLC2": {3},
        "PLC3": {2},
    }

    row_list = [
        _io_row("M1", "I0_0", "DI", "START_1"),
        _io_row("M1", "I0_1", "DI", "STOP_1"),
        _io_row("M2", "I0_0", "DI", "START_2"),
        _io_row("M2", "I0_1", "DI", "STOP_2"),
        _io_row("M3", "I0_0", "DI", "START_3", slot="2"),
        _io_row("M3", "I0_1", "DI", "STOP_3", slot="2"),
        _io_row("M4", "I0_0", "DI", "START_4"),
    ]
    studio_rows = render_tags(row_list, target="studio5000")
    specs_rows = [spec for _name, spec in _studio5000_alias_rows(studio_rows)]
    assert len(specs_rows) == len(set(specs_rows)) == len(row_list)
    assert _module_slots_from_studio5000(row_list, studio_rows) == {
        "M1": {1},
        "M2": {3},
        "M3": {2},
        "M4": {4},
    }

    in_order = [
        _io_row("M1", "I0_0", "DI", "A_IN"),
        _io_row("M2", "I0_0", "DI", "B_IN", slot="2"),
        _io_row("M3", "I0_0", "DI", "C_IN"),
    ]
    studio_in_order = render_tags(in_order, target="studio5000")
    assert _module_slots_from_studio5000(in_order, studio_in_order) == {
        "M1": {1},
        "M2": {2},
        "M3": {3},
    }


@pytest.mark.confirm_generic_layout
def test_explicit_slot_zero_preserved_with_mixed_explicit_and_automatic_slots(
    tmp_path: Path,
) -> None:
    session = Session.create("Mixed Slot Zero")
    session.place("iec.plc.compact_16dio", ref="PLC1", x=40, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC2", x=140, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC3", x=240, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC4", x=340, y=40)
    session.set_component_properties("PLC2", {"slot": 0})
    session.set_component_properties("PLC3", {"slot": "1"})

    rows = session.io_rows()
    studio = render_tags(rows, target="studio5000")
    specifiers = [spec for _name, spec in _studio5000_alias_rows(studio)]
    assert len(specifiers) == len(set(specifiers)) == len(rows)
    assert _module_slots_from_studio5000(rows, studio) == {
        "PLC1": {2},
        "PLC2": {0},
        "PLC3": {1},
        "PLC4": {3},
    }

    zero_start_rows = [
        _io_row("AUTO_A", "I0_0", "DI", "IN_A"),
        _io_row("PIN_0", "I0_0", "DI", "IN_0", slot="0"),
        _io_row("AUTO_B", "I0_0", "DI", "IN_B"),
    ]
    studio_zero_start = render_tags(zero_start_rows, target="studio5000", logix_slot=0)
    zero_specs = [spec for _name, spec in _studio5000_alias_rows(studio_zero_start)]
    assert len(zero_specs) == len(set(zero_specs)) == 3
    assert _module_slots_from_studio5000(zero_start_rows, studio_zero_start) == {
        "AUTO_A": {1},
        "PIN_0": {0},
        "AUTO_B": {2},
    }

    numeric_zero_rows = [
        {"module": "AUTO_1", "address": "I0_0", "type": "DI", "tag": "A1", "description": "A1", "slot": ""},
        {"module": "PIN_ZERO", "address": "I0_0", "type": "DI", "tag": "Z0", "description": "Z0", "slot": 0},
        {"module": "PIN_ONE", "address": "I0_0", "type": "DI", "tag": "P1", "description": "P1", "slot": 1},
    ]
    studio_numeric = render_tags(numeric_zero_rows, target="studio5000")
    numeric_aliases = dict(_studio5000_alias_rows(studio_numeric))
    assert numeric_aliases["A1"] == "Local:2:I.Pt00.Data"
    assert numeric_aliases["Z0"] == "Local:0:I.Pt00.Data"
    assert numeric_aliases["P1"] == "Local:1:I.Pt00.Data"

    mixed_io = Session.create("Generic And Verified Logix Modules")
    mixed_io.place("iec.plc.compact_16dio", ref="PLC1", x=40, y=40)
    mixed_io.io_add_module("ab.5069_ib16", ref="IB0", slot=0)
    mixed_io.io_add_module("ab.5069_ob16", ref="OB1", slot=1)
    mixed_io.io_assign_point("IB0", "I00", tag="PB_START", description="Start", field="pushbutton")
    mixed_io.io_assign_point("OB1", "Q0", tag="SOL_VALVE", description="Valve", field="solenoid")
    mixed_io.io_generate_sheets()

    mixed_path = tmp_path / "mixed-logix.csv"
    mixed_io.export_plc_tags(mixed_path, target="studio5000")
    mixed_text = mixed_path.read_text(encoding="utf-8")
    mixed_aliases = _studio5000_alias_rows(mixed_text)
    mixed_specs = [spec for _name, spec in mixed_aliases]
    assert len(mixed_specs) == len(set(mixed_specs))
    mixed_by_name = dict(mixed_aliases)
    assert mixed_by_name["PB_START"] == "Local:0:I.Pt00.Data"
    assert mixed_by_name["SOL_VALVE"] == "Local:1:O.Pt00.Data"
    assert _module_slots_from_studio5000(mixed_io.io_rows(), mixed_text) == {
        "PLC1": {2},
        "IB0": {0},
        "OB1": {1},
    }


def test_out_of_order_explicit_slots_zero_duplicates_across_all_tag_formats(
    tmp_path: Path,
) -> None:
    session = Session.create("Out Of Order Explicit Slots")
    session.place("iec.plc.compact_16dio", ref="PLC1", x=40, y=40)
    session.place("iec.plc.di16", ref="PLC2", x=140, y=40)
    session.place("nema.plc.analog_1ai_1ao", ref="AIO1", x=240, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC3", x=340, y=40)
    session.place("iec.plc.compact_16dio", ref="PLC4", x=440, y=40)
    session.place("iec.plc.di16", ref="PLC5", x=540, y=40)
    session.set_component_properties("PLC3", {"slot": "3"})
    session.set_component_properties("PLC4", {"slot": "1"})

    rows = session.io_rows()

    studio = render_tags(rows, target="studio5000")
    studio_aliases = _studio5000_alias_rows(studio)
    studio_specs = [spec for _name, spec in studio_aliases]
    studio_names = [name for name, _spec in studio_aliases]
    assert len(studio_specs) == len(set(studio_specs)) == len(rows)
    assert len(studio_names) == len({name.casefold() for name in studio_names})
    assert _module_slots_from_studio5000(rows, studio) == {
        "PLC1": {2},
        "PLC2": {4},
        "AIO1": {5},
        "PLC3": {3},
        "PLC4": {1},
        "PLC5": {6},
    }

    tia_csv = render_tags(rows, target="tia_csv")
    tia_addrs = _tia_csv_addresses(tia_csv)
    assert len(tia_addrs) == len(rows)
    assert len(tia_addrs) == len(set(tia_addrs))
    assert tia_byte_collisions(tia_addrs) == []

    from openpyxl import load_workbook

    tia_xlsx = tmp_path / "out-of-order.xlsx"
    session.export_plc_tags(tia_xlsx, target="tia")
    wb = load_workbook(tia_xlsx)
    xlsx_addrs = [
        str(row[3])
        for row in wb["PLCTags"].iter_rows(min_row=2, values_only=True)
        if row[0]
    ]
    assert len(xlsx_addrs) == len(rows)
    assert len(xlsx_addrs) == len(set(xlsx_addrs))
    assert tia_byte_collisions(xlsx_addrs) == []

    domore = render_tags(rows, target="domore")
    domore_elems = _domore_elements(domore)
    assert len(domore_elems) == len(rows)
    assert len(domore_elems) == len(set(domore_elems))

    keyence = render_tags(rows, target="keyence")
    keyence_devs = _keyence_devices(keyence)
    assert len(keyence_devs) == len(rows)
    assert keyence_address_collisions(keyence_devs) == []

    sysmac = render_tags(rows, target="sysmac")
    sysmac_addrs = _sysmac_addresses(sysmac)
    assert len(sysmac_addrs) == len(rows)
    assert omron_address_collisions(sysmac_addrs) == []

    cxp = render_tags(rows, target="cxprogrammer")
    cxp_addrs = _cxprogrammer_addresses(cxp)
    assert len(cxp_addrs) == len(rows)
    assert omron_address_collisions(cxp_addrs) == []


def test_non_colliding_explicit_slot_nxt_advancement_and_multi_row_modules() -> None:
    # Explicit slot 5 before automatic module still advances nxt to 6.
    after_five = [
        _io_row("E1", "I0_0", "DI", "E_IN", slot="5"),
        _io_row("A1", "I0_0", "DI", "A_IN"),
    ]
    assert _module_slots_from_studio5000(
        after_five,
        render_tags(after_five, target="studio5000"),
    ) == {"E1": {5}, "A1": {6}}

    # Auto, explicit 5, auto keeps 1, 5, 6.
    bracketed = [
        _io_row("A1", "I0_0", "DI", "A1_IN"),
        _io_row("E1", "I0_0", "DI", "E1_IN", slot="5"),
        _io_row("A2", "I0_0", "DI", "A2_IN"),
    ]
    assert _module_slots_from_studio5000(
        bracketed,
        render_tags(bracketed, target="studio5000"),
    ) == {"A1": {1}, "E1": {5}, "A2": {6}}

    # Auto after explicit 5 skips slot 6 when a later module pins slot 6.
    skip_six = [
        _io_row("A1", "I0_0", "DI", "A1_IN"),
        _io_row("E1", "I0_0", "DI", "E1_IN", slot="5"),
        _io_row("A2", "I0_0", "DI", "A2_IN"),
        _io_row("E2", "I0_0", "DI", "E2_IN", slot="6"),
    ]
    skip_six_studio = render_tags(skip_six, target="studio5000")
    skip_six_specs = [spec for _name, spec in _studio5000_alias_rows(skip_six_studio)]
    assert len(skip_six_specs) == len(set(skip_six_specs)) == 4
    assert _module_slots_from_studio5000(skip_six, skip_six_studio) == {
        "A1": {1},
        "E1": {5},
        "A2": {7},
        "E2": {6},
    }

    # Same module across multiple rows keeps one slot even if explicit slot appears on a later row.
    multi_row = [
        _io_row("AUTO1", "I0_0", "DI", "A1_0"),
        _io_row("AUTO1", "I0_1", "DI", "A1_1"),
        _io_row("PIN1", "I0_0", "DI", "P1_0"),
        _io_row("PIN1", "I0_1", "DI", "P1_1", slot="1"),
    ]
    multi_studio = render_tags(multi_row, target="studio5000")
    multi_specs = [spec for _name, spec in _studio5000_alias_rows(multi_studio)]
    assert len(multi_specs) == len(set(multi_specs)) == 4
    assert _module_slots_from_studio5000(multi_row, multi_studio) == {
        "AUTO1": {2},
        "PIN1": {1},
    }

    # Stored Logix sheet_address is preserved and its slot is not reused by an earlier auto module.
    stored_logix = [
        _io_row("PLC1", "I0_0", "DI", "AUTO_IN"),
        _io_row(
            "IB1",
            "I00",
            "DI",
            "STORED_IN",
            sheet_address="Local:1:I.Pt00.Data",
            address_style="logix",
        ),
    ]
    stored_studio = render_tags(stored_logix, target="studio5000")
    stored_aliases = dict(_studio5000_alias_rows(stored_studio))
    assert stored_aliases["AUTO_IN"] == "Local:2:I.Pt00.Data"
    assert stored_aliases["STORED_IN"] == "Local:1:I.Pt00.Data"
