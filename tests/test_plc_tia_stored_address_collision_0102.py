"""Regression tests for TIA automatic address collision with stored TIA addresses."""

from __future__ import annotations

import csv
from pathlib import Path

from openpyxl import load_workbook

from panelcad import Session
from panelcad.core.plc_tags import (
    TIA_PLC_COLUMNS,
    TIA_PROP_COLUMNS,
    _prepare,
    export_plc_tags,
    keyence_address_collisions,
    omron_address_collisions,
    render_tags,
    tia_byte_collisions,
)


def _read_tia_xlsx_rows(path: Path) -> list[tuple[str, str, str]]:
    book = load_workbook(path)
    assert book.sheetnames == ["PLCTags", "TagTableProperties"]
    tags = book["PLCTags"]
    assert [cell.value for cell in tags[1]] == list(TIA_PLC_COLUMNS)
    props = book["TagTableProperties"]
    assert [cell.value for cell in props[1]] == list(TIA_PROP_COLUMNS)
    custom = {item.name: item.value for item in book.custom_doc_props}
    assert custom["TIA_Version"] == "1.0"
    return [
        (str(row[0]), str(row[2]), str(row[3]))
        for row in tags.iter_rows(min_row=2, values_only=True)
        if row[0]
    ]


def _read_tia_csv_rows(text: str) -> list[tuple[str, str, str]]:
    body = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert body[0] == "name,data_type,logical_address,comment"
    return [(row[0], row[1], row[2]) for row in csv.reader(body[1:])]


def _export_both(
    session: Session,
    tmp_path: Path,
    stem: str,
    *,
    analog_start: int | None | str = "project",
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    xlsx_path = tmp_path / f"{stem}.xlsx"
    csv_path = tmp_path / f"{stem}.csv"
    export_plc_tags(
        session.project,
        session.catalog,
        xlsx_path,
        target="tia",
        analog_start=analog_start,
    )
    export_plc_tags(
        session.project,
        session.catalog,
        csv_path,
        target="tia_csv",
        analog_start=analog_start,
    )
    xlsx_rows = _read_tia_xlsx_rows(xlsx_path)
    csv_rows = _read_tia_csv_rows(csv_path.read_text(encoding="utf-8"))
    assert xlsx_rows == csv_rows
    return xlsx_rows, csv_rows


def _by_module_and_address(
    io_rows: list[dict[str, str]],
    exported_rows: list[tuple[str, str, str]],
) -> dict[tuple[str, str], str]:
    assert len(io_rows) == len(exported_rows)
    return {
        (row["module"], row["address"]): addr
        for row, (_name, _dtype, addr) in zip(io_rows, exported_rows, strict=True)
    }


def _assert_clean_tia_addresses(addresses: list[str]) -> None:
    assert len(addresses) == len(set(addresses)), addresses
    assert tia_byte_collisions(addresses) == []


def _io_row(
    module: str,
    address: str,
    io_type: str,
    tag: str,
    *,
    sheet_address: str = "",
    address_style: str = "",
    start_address: str = "",
    slot: str = "",
) -> dict[str, str]:
    row: dict[str, str] = {
        "module": module,
        "address": address,
        "type": io_type,
        "tag": tag,
        "description": tag,
        "wire": "",
        "device": tag,
        "spare": "no",
        "slot": slot,
        "start_address": start_address,
        "sheet_address": sheet_address,
        "address_style": address_style,
    }
    return row


def _expected_sm1221_addresses(base: int) -> list[str]:
    return [f"%I{base + idx // 8}.{idx % 8}" for idx in range(16)]


def test_generic_and_siemens_both_orders_default_and_custom_base(tmp_path: Path) -> None:
    # 1. Generic-first with default Siemens address_base (0): stored %I0.0..%I1.7.
    generic_first = Session.create("Generic First Default Base")
    generic_first.place("iec.plc.compact_16dio", ref="A1", x=60, y=40)
    generic_first.io_add_module("siemens.sm1221_di16", ref="DI1")

    gf_io = generic_first.io_rows()
    gf_xlsx, _gf_csv = _export_both(generic_first, tmp_path, "generic-first-base0")
    gf_addrs = [addr for _name, _dtype, addr in gf_xlsx]
    _assert_clean_tia_addresses(gf_addrs)
    gf_map = _by_module_and_address(gf_io, gf_xlsx)
    assert [gf_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I2.0",
        "%I2.1",
        "%I2.2",
        "%I2.3",
    ]
    assert [gf_map[("A1", f"Q0_{bit}")] for bit in range(4)] == [
        "%Q0.0",
        "%Q0.1",
        "%Q0.2",
        "%Q0.3",
    ]
    assert [gf_map[("DI1", row["address"])] for row in gf_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(0)
    )

    # 2. Siemens-first call order, generic placed on first sheet (main), default base (0).
    siemens_call_first = Session.create("Siemens Call First Main Sheet")
    siemens_call_first.io_add_module("siemens.sm1221_di16", ref="DI1")
    siemens_call_first.place("iec.plc.compact_16dio", ref="A1", x=60, y=40, sheet_id="main")

    scf_io = siemens_call_first.io_rows()
    scf_xlsx, _scf_csv = _export_both(siemens_call_first, tmp_path, "siemens-call-first-base0")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in scf_xlsx])
    scf_map = _by_module_and_address(scf_io, scf_xlsx)
    assert [scf_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I2.0",
        "%I2.1",
        "%I2.2",
        "%I2.3",
    ]
    assert [scf_map[("DI1", row["address"])] for row in scf_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(0)
    )

    # 3. Siemens-first in io_rows order (DI1 before A1) with custom address_base=2 (%I2.0..%I3.7).
    siemens_first_b2 = Session.create("Siemens First Custom Base Two")
    siemens_first_b2.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=2)
    siemens_first_b2.add_sheet("plc-2", title="PLC 2", kind="schematic", make_active=True)
    siemens_first_b2.place("iec.plc.compact_16dio", ref="A1", x=60, y=40, sheet_id="plc-2")

    sfb2_io = siemens_first_b2.io_rows()
    assert sfb2_io[0]["module"] == "DI1"
    assert sfb2_io[-1]["module"] == "A1"
    sfb2_xlsx, _sfb2_csv = _export_both(siemens_first_b2, tmp_path, "siemens-first-base2")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in sfb2_xlsx])
    sfb2_map = _by_module_and_address(sfb2_io, sfb2_xlsx)
    assert [sfb2_map[("DI1", row["address"])] for row in sfb2_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(2)
    )
    assert [sfb2_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I4.0",
        "%I4.1",
        "%I4.2",
        "%I4.3",
    ]
    assert [sfb2_map[("A1", f"Q0_{bit}")] for bit in range(4)] == [
        "%Q0.0",
        "%Q0.1",
        "%Q0.2",
        "%Q0.3",
    ]

    # 4. Generic-first with custom address_base=1: A1 keeps byte 0, A2 shifts past bytes 1..2 to byte 3.
    custom_b1 = Session.create("Custom Base One Partial")
    custom_b1.place("iec.plc.compact_16dio", ref="A1", x=40, y=40)
    custom_b1.place("iec.plc.di16", ref="A2", x=160, y=40)
    custom_b1.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=1)

    cb1_io = custom_b1.io_rows()
    cb1_xlsx, _cb1_csv = _export_both(custom_b1, tmp_path, "custom-base1")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in cb1_xlsx])
    cb1_map = _by_module_and_address(cb1_io, cb1_xlsx)
    assert [cb1_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I0.0",
        "%I0.1",
        "%I0.2",
        "%I0.3",
    ]
    assert [cb1_map[("A2", f"I{bit}")] for bit in range(8)] == [
        f"%I3.{bit}" for bit in range(8)
    ]
    assert [cb1_map[("DI1", row["address"])] for row in cb1_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(1)
    )


def test_disjoint_controls_and_siemens_only_and_generic_only_unchanged(tmp_path: Path) -> None:
    # Disjoint control (generic-first + Siemens address_base=2): A1 stays %I0.0..%I0.3, DI1 %I2.0..%I3.7.
    control_gf = Session.create("Disjoint Generic First")
    control_gf.place("iec.plc.compact_16dio", ref="A1", x=60, y=40)
    control_gf.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=2)
    cgf_io = control_gf.io_rows()
    cgf_xlsx, _cgf_csv = _export_both(control_gf, tmp_path, "disjoint-gf")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in cgf_xlsx])
    cgf_map = _by_module_and_address(cgf_io, cgf_xlsx)
    assert [cgf_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I0.0",
        "%I0.1",
        "%I0.2",
        "%I0.3",
    ]
    assert [cgf_map[("A1", f"Q0_{bit}")] for bit in range(4)] == [
        "%Q0.0",
        "%Q0.1",
        "%Q0.2",
        "%Q0.3",
    ]
    assert [cgf_map[("DI1", row["address"])] for row in cgf_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(2)
    )

    # Disjoint control (Siemens-first with address_base=0, A1 on later sheet): A1 stays %I2.0..%I2.3.
    control_sf = Session.create("Disjoint Siemens First")
    control_sf.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=0)
    control_sf.add_sheet("plc-2", title="PLC 2", kind="schematic", make_active=True)
    control_sf.place("iec.plc.compact_16dio", ref="A1", x=60, y=40, sheet_id="plc-2")
    csf_io = control_sf.io_rows()
    csf_xlsx, _csf_csv = _export_both(control_sf, tmp_path, "disjoint-sf")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in csf_xlsx])
    csf_map = _by_module_and_address(csf_io, csf_xlsx)
    assert [csf_map[("DI1", row["address"])] for row in csf_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(0)
    )
    assert [csf_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I2.0",
        "%I2.1",
        "%I2.2",
        "%I2.3",
    ]

    # Siemens-only project exports exact stored addresses for default and custom base.
    for base in (0, 3):
        siemens_only = Session.create(f"Siemens Only Base {base}")
        siemens_only.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=base)
        so_xlsx, _so_csv = _export_both(siemens_only, tmp_path, f"siemens-only-b{base}")
        so_addrs = [addr for _name, _dtype, addr in so_xlsx]
        _assert_clean_tia_addresses(so_addrs)
        assert so_addrs == _expected_sm1221_addresses(base)

    # Generic-only project is unchanged across TIA and all non-TIA targets.
    generic_only = Session.create("Generic Only")
    generic_only.place("iec.plc.compact_16dio", ref="A1", x=40, y=40)
    generic_only.place("iec.plc.di16", ref="A2", x=160, y=40)
    generic_only.place("nema.plc.analog_1ai_1ao", ref="AIO1", x=280, y=40)
    go_io = generic_only.io_rows()
    go_xlsx, _go_csv = _export_both(generic_only, tmp_path, "generic-only")
    _assert_clean_tia_addresses([addr for _name, _dtype, addr in go_xlsx])
    go_map = _by_module_and_address(go_io, go_xlsx)
    assert [go_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I0.0",
        "%I0.1",
        "%I0.2",
        "%I0.3",
    ]
    assert [go_map[("A1", f"Q0_{bit}")] for bit in range(4)] == [
        "%Q0.0",
        "%Q0.1",
        "%Q0.2",
        "%Q0.3",
    ]
    assert [go_map[("A2", f"I{bit}")] for bit in range(8)] == [
        f"%I1.{bit}" for bit in range(8)
    ]
    assert go_map[("AIO1", "AI0")] == "%IW2"
    assert go_map[("AIO1", "AO0")] == "%QW2"

    # Non-TIA targets remain unchanged on generic-only projects.
    domore_elems = [row[0] for row in csv.reader(render_tags(go_io, target="domore").splitlines()) if row]
    assert domore_elems == [
        "X0",
        "X1",
        "X2",
        "X3",
        "Y0",
        "Y1",
        "Y2",
        "Y3",
        "X8",
        "X9",
        "X10",
        "X11",
        "X12",
        "X13",
        "X14",
        "X15",
        "WX0",
        "WY0",
    ]
    studio_specs = [
        row[5]
        for row in csv.reader(render_tags(go_io, target="studio5000").splitlines())
        if row and row[0] == "ALIAS"
    ]
    assert studio_specs[0] == "Local:1:I.Pt00.Data"
    assert studio_specs[8] == "Local:2:I.Pt00.Data"
    assert studio_specs[-2:] == ["Local:3:I.Ch00.Data", "Local:3:O.Ch00.Data"]
    cxp_addrs = [line.split("\t")[2] for line in render_tags(go_io, target="cxprogrammer").splitlines() if line]
    assert omron_address_collisions(cxp_addrs) == []
    assert cxp_addrs[0] == "0.00"
    assert cxp_addrs[4] == "100.00"
    assert cxp_addrs[-2:] == ["2005", "2001"]
    sysmac_body = [
        line for line in render_tags(go_io, target="sysmac").splitlines() if line and not line.startswith("#")
    ]
    sysmac_addrs = [row[2] for row in csv.reader(sysmac_body[1:])]
    assert omron_address_collisions(sysmac_addrs) == []
    assert sysmac_addrs == cxp_addrs
    kv_body = [
        line for line in render_tags(go_io, target="keyence").splitlines() if line and not line.startswith("#")
    ]
    kv_devs = [row[1] for row in csv.reader(kv_body[1:])]
    assert keyence_address_collisions(kv_devs) == []
    assert kv_devs[0] == "R30000"
    assert kv_devs[-2:] == ["DM10200", "DM10201"]


def test_non_tia_fields_preserved_when_tia_shifts() -> None:
    # Non-TIA fields on _Point (global_index, element, logix, slot, omron, keyence) stay unchanged
    # even when TIA addresses shift due to stored TIA entries.
    mixed_no_tia_style = [
        _io_row("A1", "I0_0", "DI", "AUTO_0"),
        _io_row("A1", "I0_1", "DI", "AUTO_1"),
        _io_row("DI1", "Ia0", "DI", "MOD_0"),
        _io_row("DI1", "Ia1", "DI", "MOD_1"),
    ]
    mixed_with_tia_style = [
        _io_row("A1", "I0_0", "DI", "AUTO_0"),
        _io_row("A1", "I0_1", "DI", "AUTO_1"),
        _io_row("DI1", "Ia0", "DI", "MOD_0", sheet_address="%I0.0", address_style="tia"),
        _io_row("DI1", "Ia1", "DI", "MOD_1", sheet_address="%I0.1", address_style="tia"),
    ]
    pts_base = _prepare(mixed_no_tia_style, prefix="", name_from="device", logix_slot=1)
    pts_tia = _prepare(mixed_with_tia_style, prefix="", name_from="device", logix_slot=1)
    for base_pt, tia_pt in zip(pts_base, pts_tia, strict=True):
        assert tia_pt.global_index == base_pt.global_index
        assert tia_pt.element == base_pt.element
        assert tia_pt.logix == base_pt.logix
        assert tia_pt.slot == base_pt.slot
        assert tia_pt.omron == base_pt.omron
        assert tia_pt.keyence == base_pt.keyence
    assert [pt.tia for pt in pts_tia] == ["%I1.0", "%I1.1", "%I0.0", "%I0.1"]


def test_digital_outputs_image_separation_and_stored_byte_word_dword_claims() -> None:
    # Stored digital outputs (%Q0.0..%Q1.7) shift automatic DO to %Q2.0..%Q2.3 while DI stays %I0.0..%I0.3.
    rows = [
        _io_row("A1", "I0_0", "DI", "IN_0"),
        _io_row("A1", "I0_1", "DI", "IN_1"),
        _io_row("A1", "Q0_0", "DO", "OUT_0"),
        _io_row("A1", "Q0_1", "DO", "OUT_1"),
        _io_row("A1", "Q0_2", "DO", "OUT_2"),
        _io_row("A1", "Q0_3", "DO", "OUT_3"),
    ] + [
        _io_row(
            "DO1",
            f"Qa{idx}",
            "DO",
            f"STORED_Q_{idx}",
            sheet_address=f"%Q{idx // 8}.{idx % 8}",
            address_style="tia",
        )
        for idx in range(16)
    ]
    csv_rows = _read_tia_csv_rows(render_tags(rows, target="tia_csv"))
    _assert_clean_tia_addresses([addr for _n, _t, addr in csv_rows])
    by_name = {name: addr for name, _t, addr in csv_rows}
    assert by_name["IN_0"] == "%I0.0"
    assert by_name["IN_1"] == "%I0.1"
    assert [by_name[f"OUT_{bit}"] for bit in range(4)] == ["%Q2.0", "%Q2.1", "%Q2.2", "%Q2.3"]
    assert [by_name[f"STORED_Q_{idx}"] for idx in range(16)] == [
        f"%Q{idx // 8}.{idx % 8}" for idx in range(16)
    ]

    # Multi-byte automatic output module shifts as a whole group preserving channel order and bit positions.
    multi_do_rows = [
        _io_row("DO_AUTO", f"Q{idx}", "DO", f"AUTO_Q_{idx}") for idx in range(12)
    ] + [
        _io_row(
            "DO_STORED",
            f"S{bit}",
            "DO",
            f"ST_Q1_{bit}",
            sheet_address=f"%Q1.{bit}",
            address_style="tia",
        )
        for bit in range(8)
    ]
    multi_do_csv = _read_tia_csv_rows(render_tags(multi_do_rows, target="tia_csv"))
    _assert_clean_tia_addresses([addr for _n, _t, addr in multi_do_csv])
    multi_do_map = {name: addr for name, _t, addr in multi_do_csv}
    assert [multi_do_map[f"AUTO_Q_{idx}"] for idx in range(12)] == (
        [f"%Q2.{bit}" for bit in range(8)] + [f"%Q3.{bit}" for bit in range(4)]
    )

    # Partial byte: non-overlapping bits stay put; overlapping single bit shifts whole group by +1 byte.
    free_partial = [
        _io_row("A1", "I0_0", "DI", "LOW_0"),
        _io_row("A1", "I0_1", "DI", "LOW_1"),
        _io_row("S1", "H4", "DI", "HIGH_4", sheet_address="%I0.4", address_style="tia"),
        _io_row("S1", "H5", "DI", "HIGH_5", sheet_address="%I0.5", address_style="tia"),
    ]
    free_partial_map = {
        name: addr for name, _t, addr in _read_tia_csv_rows(render_tags(free_partial, target="tia_csv"))
    }
    _assert_clean_tia_addresses(list(free_partial_map.values()))
    assert free_partial_map == {
        "LOW_0": "%I0.0",
        "LOW_1": "%I0.1",
        "HIGH_4": "%I0.4",
        "HIGH_5": "%I0.5",
    }

    hit_partial = [
        _io_row("A1", "I0_0", "DI", "BIT_0"),
        _io_row("A1", "I0_2", "DI", "BIT_2"),
        _io_row("A1", "I0_5", "DI", "BIT_5"),
        _io_row("S1", "X2", "DI", "STORED_2", sheet_address="%I0.2", address_style="tia"),
    ]
    hit_partial_map = {
        name: addr for name, _t, addr in _read_tia_csv_rows(render_tags(hit_partial, target="tia_csv"))
    }
    _assert_clean_tia_addresses(list(hit_partial_map.values()))
    assert hit_partial_map == {
        "BIT_0": "%I1.0",
        "BIT_2": "%I1.2",
        "BIT_5": "%I1.5",
        "STORED_2": "%I0.2",
    }

    # Stored byte (%IB0), word (%IW0), and double words (%ID0, %QD0) block automatic digital bits.
    for stored_addr, io_type, auto_pin, auto_type, expected_auto in (
        ("%IB0", "DI", "I0_0", "DI", "%I1.0"),
        ("%IW0", "AI", "I0_0", "DI", "%I2.0"),
        ("%ID0", "AI", "I0_0", "DI", "%I4.0"),
        ("%QD0", "AO", "Q0_0", "DO", "%Q4.0"),
    ):
        claim_rows = [
            _io_row("AUTO", auto_pin, auto_type, "AUTO_BIT"),
            _io_row("STORED", "S0", io_type, "STORED_CLAIM", sheet_address=stored_addr, address_style="tia"),
        ]
        claim_csv = _read_tia_csv_rows(render_tags(claim_rows, target="tia_csv"))
        _assert_clean_tia_addresses([addr for _n, _t, addr in claim_csv])
        claim_map = {name: addr for name, _t, addr in claim_csv}
        assert claim_map["AUTO_BIT"] == expected_auto
        assert claim_map["STORED_CLAIM"] == stored_addr


def test_digital_analog_overlap_and_analog_analog_overlap(tmp_path: Path) -> None:
    # 1. Public API: automatic analog word avoids stored digital bits (%I2.0..%I3.7).
    dig_ana = Session.create("Digital Analog Overlap")
    dig_ana.place("nema.plc.analog_1ai_1ao", ref="AIO1", x=60, y=40)
    dig_ana.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=2)
    da_io = dig_ana.io_rows()
    da_xlsx, _da_csv = _export_both(dig_ana, tmp_path, "digital-analog-auto")
    _assert_clean_tia_addresses([addr for _n, _t, addr in da_xlsx])
    da_map = _by_module_and_address(da_io, da_xlsx)
    assert da_map[("AIO1", "AI0")] == "%IW4"
    assert da_map[("AIO1", "AO0")] == "%QW0"
    assert [da_map[("DI1", row["address"])] for row in da_io if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(2)
    )

    # Explicit analog_start=2 also skips stored %I2.0..%I3.7 to %IW4 while AO uses %QW2.
    da_forced_xlsx, _da_forced_csv = _export_both(
        dig_ana, tmp_path, "digital-analog-forced", analog_start=2
    )
    _assert_clean_tia_addresses([addr for _n, _t, addr in da_forced_xlsx])
    da_forced_map = _by_module_and_address(da_io, da_forced_xlsx)
    assert da_forced_map[("AIO1", "AI0")] == "%IW4"
    assert da_forced_map[("AIO1", "AO0")] == "%QW2"

    # 2. Relocated automatic digital bytes are recorded before automatic analog assignment.
    reloc = Session.create("Relocated Digital Before Analog")
    reloc.place("iec.plc.compact_16dio", ref="A1", x=40, y=40)
    reloc.place("nema.plc.analog_1ai_1ao", ref="AIO1", x=180, y=40)
    reloc.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=0)
    reloc_io = reloc.io_rows()
    reloc_xlsx, _reloc_csv = _export_both(reloc, tmp_path, "relocated-digital-analog")
    _assert_clean_tia_addresses([addr for _n, _t, addr in reloc_xlsx])
    reloc_map = _by_module_and_address(reloc_io, reloc_xlsx)
    assert [reloc_map[("A1", f"I0_{bit}")] for bit in range(4)] == [
        "%I2.0",
        "%I2.1",
        "%I2.2",
        "%I2.3",
    ]
    assert reloc_map[("AIO1", "AI0")] == "%IW4"
    assert reloc_map[("AIO1", "AO0")] == "%QW2"

    # 3. Stored analog words (%IW / %QW), byte (%IB), and dword (%ID) block automatic analog words.
    analog_overlap_rows = [
        _io_row("AI_STORED", "CH0", "AI", "ST_IW0", sheet_address="%IW0", address_style="tia"),
        _io_row("AI_AUTO", "AI0", "AI", "AUTO_AI0", start_address="0"),
        _io_row("AI_AUTO", "AI1", "AI", "AUTO_AI1", start_address="0"),
        _io_row("AO_STORED", "CH0", "AO", "ST_QW2", sheet_address="%QW2", address_style="tia"),
        _io_row("AO_AUTO", "AO0", "AO", "AUTO_AO0", start_address="2"),
    ]
    ao_csv = _read_tia_csv_rows(render_tags(analog_overlap_rows, target="tia_csv"))
    _assert_clean_tia_addresses([addr for _n, _t, addr in ao_csv])
    ao_map = {name: addr for name, _t, addr in ao_csv}
    assert ao_map == {
        "ST_IW0": "%IW0",
        "AUTO_AI0": "%IW2",
        "AUTO_AI1": "%IW4",
        "ST_QW2": "%QW2",
        "AUTO_AO0": "%QW4",
    }

    # Stored %IW2 blocks a two-channel automatic analog block starting at 0, shifting whole block to %IW4/%IW6.
    mid_word_rows = [
        _io_row("AI_STORED", "CH0", "AI", "ST_IW2", sheet_address="%IW2", address_style="tia"),
        _io_row("AI_AUTO", "AI0", "AI", "AUTO_AI0"),
        _io_row("AI_AUTO", "AI1", "AI", "AUTO_AI1"),
    ]
    mid_csv = _read_tia_csv_rows(render_tags(mid_word_rows, target="tia_csv", analog_start=0))
    _assert_clean_tia_addresses([addr for _n, _t, addr in mid_csv])
    mid_map = {name: addr for name, _t, addr in mid_csv}
    assert mid_map == {"ST_IW2": "%IW2", "AUTO_AI0": "%IW4", "AUTO_AI1": "%IW6"}

    # Stored odd byte (%IB3), output bit (%Q2.0), and dword (%ID2) block overlapping analog words.
    byte_dword_rows = [
        _io_row("S_BYTE", "B3", "DI", "ST_IB3", sheet_address="%IB3", address_style="tia"),
        _io_row("S_DWORD", "D2", "AI", "ST_ID4", sheet_address="%ID4", address_style="tia"),
        _io_row("AI_AUTO", "AI0", "AI", "AUTO_AI", start_address="2"),
        _io_row("S_QBIT", "Q2", "DO", "ST_Q20", sheet_address="%Q2.0", address_style="tia"),
        _io_row("AO_AUTO", "AO0", "AO", "AUTO_AO", start_address="2"),
    ]
    bd_csv = _read_tia_csv_rows(render_tags(byte_dword_rows, target="tia_csv"))
    _assert_clean_tia_addresses([addr for _n, _t, addr in bd_csv])
    bd_map = {name: addr for name, _t, addr in bd_csv}
    assert bd_map["AUTO_AI"] == "%IW8"
    assert bd_map["AUTO_AO"] == "%QW4"


def test_multiple_automatic_modules_avoid_stored_and_each_other(tmp_path: Path) -> None:
    session = Session.create("Multiple Automatic Modules")
    session.place("iec.plc.compact_16dio", ref="A1", x=40, y=40)
    session.place("iec.plc.di16", ref="A2", x=160, y=40)
    session.place("iec.plc.compact_16dio", ref="A3", x=280, y=40)
    session.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=0)

    io_rows = session.io_rows()
    xlsx_rows, _csv_rows = _export_both(session, tmp_path, "multi-auto-modules")
    _assert_clean_tia_addresses([addr for _n, _t, addr in xlsx_rows])
    by_key = _by_module_and_address(io_rows, xlsx_rows)

    assert [by_key[("DI1", row["address"])] for row in io_rows if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(0)
    )
    assert [by_key[("A1", f"I0_{bit}")] for bit in range(4)] == ["%I2.0", "%I2.1", "%I2.2", "%I2.3"]
    assert [by_key[("A2", f"I{bit}")] for bit in range(8)] == [f"%I3.{bit}" for bit in range(8)]
    assert [by_key[("A3", f"I0_{bit}")] for bit in range(4)] == ["%I4.0", "%I4.1", "%I4.2", "%I4.3"]
    assert [by_key[("A1", f"Q0_{bit}")] for bit in range(4)] == ["%Q0.0", "%Q0.1", "%Q0.2", "%Q0.3"]
    assert [by_key[("A3", f"Q0_{bit}")] for bit in range(4)] == ["%Q1.0", "%Q1.1", "%Q1.2", "%Q1.3"]

    # Cascade when A1 shifts from byte 0 onto A2's initial byte 1: A2 shifts to byte 2.
    cascade_rows = [
        _io_row("A1", "I0_0", "DI", "A1_0"),
        _io_row("A1", "I0_1", "DI", "A1_1"),
        _io_row("A2", "I0_0", "DI", "A2_0"),
        _io_row("A2", "I0_1", "DI", "A2_1"),
        _io_row("S1", "B0", "DI", "ST_0", sheet_address="%I0.0", address_style="tia"),
    ]
    cascade_csv = _read_tia_csv_rows(render_tags(cascade_rows, target="tia_csv"))
    _assert_clean_tia_addresses([addr for _n, _t, addr in cascade_csv])
    cascade_map = {name: addr for name, _t, addr in cascade_csv}
    assert cascade_map == {
        "A1_0": "%I1.0",
        "A1_1": "%I1.1",
        "A2_0": "%I2.0",
        "A2_1": "%I2.1",
        "ST_0": "%I0.0",
    }


def test_save_reopen_roundtrip_preserves_stored_and_exports_cleanly(tmp_path: Path) -> None:
    session = Session.create("Roundtrip Mixed TIA")
    session.place("iec.plc.compact_16dio", ref="A1", x=60, y=40)
    session.place("iec.operators.pb_no", ref="S1", x=10, y=40)
    session.place("iec.contactors.coil", ref="CR1", x=160, y=40)
    session.wire("S1.14", "A1.I0_0", number="101")
    session.wire("A1.Q0_0", "CR1.A1", number="102")
    session.place("nema.plc.analog_1ai_1ao", ref="AIO1", x=240, y=40)
    session.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=0)
    session.io_assign_point("DI1", "Ia0", tag="PB_START", description="Start input", field="pushbutton")

    before_xlsx, _before_csv = _export_both(session, tmp_path, "roundtrip-before")
    _assert_clean_tia_addresses([addr for _n, _t, addr in before_xlsx])

    saved_path = tmp_path / "roundtrip-mixed-tia.pcad.yaml"
    session.save(saved_path)
    reopened = Session.open(saved_path)

    di1_comp = next(
        comp
        for sheet in reopened.project.sheets
        for comp in sheet.components
        if comp.id == "DI1" and not comp.properties.get("io_continuation")
    )
    assert di1_comp.properties["address_base"] == 0
    assert di1_comp.properties["pin_labels"]["Ia0"] == "%I0.0"

    after_io = reopened.io_rows()
    after_xlsx, _after_csv = _export_both(reopened, tmp_path, "roundtrip-after")
    assert after_xlsx == before_xlsx
    _assert_clean_tia_addresses([addr for _n, _t, addr in after_xlsx])

    by_name = {name: addr for name, _t, addr in after_xlsx}
    assert by_name["PB_START"] == "%I0.0"
    assert by_name["S1"] == "%I2.0"
    assert by_name["CR1"] == "%Q0.0"
    by_key = _by_module_and_address(after_io, after_xlsx)
    assert by_key[("AIO1", "AI0")] == "%IW4"
    assert by_key[("AIO1", "AO0")] == "%QW2"


def test_explicit_stored_conflicts_preserved_unchanged(tmp_path: Path) -> None:
    session = Session.create("Explicit Stored Conflict")
    session.place("iec.plc.compact_16dio", ref="A1", x=60, y=40)
    session.io_add_module("siemens.sm1221_di16", ref="DI1", address_base=0)
    session.io_add_module("siemens.sm1221_di16", ref="DI2", address_base=0)
    session.io_assign_point("DI1", "Ia0", tag="MOD1_IN0", description="Module 1 input 0", field="pushbutton")
    session.io_assign_point("DI2", "Ia0", tag="MOD2_IN0", description="Module 2 input 0", field="pushbutton")

    io_rows = session.io_rows()
    xlsx_rows, _csv_rows = _export_both(session, tmp_path, "explicit-conflict")
    by_key = _by_module_and_address(io_rows, xlsx_rows)
    by_name = {name: addr for name, _t, addr in xlsx_rows}

    # Both explicitly conflicting stored modules export their stored addresses unchanged.
    assert by_name["MOD1_IN0"] == "%I0.0"
    assert by_name["MOD2_IN0"] == "%I0.0"
    assert [by_key[("DI1", row["address"])] for row in io_rows if row["module"] == "DI1"] == (
        _expected_sm1221_addresses(0)
    )
    assert [by_key[("DI2", row["address"])] for row in io_rows if row["module"] == "DI2"] == (
        _expected_sm1221_addresses(0)
    )

    # Automatic points still avoid the stored addresses without touching stored project data.
    assert [by_key[("A1", f"I0_{bit}")] for bit in range(4)] == ["%I2.0", "%I2.1", "%I2.2", "%I2.3"]
    assert [by_key[("A1", f"Q0_{bit}")] for bit in range(4)] == ["%Q0.0", "%Q0.1", "%Q0.2", "%Q0.3"]
    for ref in ("DI1", "DI2"):
        comp = next(
            c
            for sh in session.project.sheets
            for c in sh.components
            if c.id == ref and not c.properties.get("io_continuation")
        )
        assert comp.properties["address_base"] == 0
        assert comp.properties["pin_labels"]["Ia0"] == "%I0.0"

    # Two explicitly conflicting stored analog words are both preserved while auto analog avoids them.
    analog_conflict_rows = [
        _io_row("S1", "CH0", "AI", "STORED_A", sheet_address="%IW2", address_style="tia"),
        _io_row("S2", "CH0", "AI", "STORED_B", sheet_address="%IW2", address_style="tia"),
        _io_row("AUTO", "AI0", "AI", "AUTO_A", start_address="2"),
    ]
    analog_csv = _read_tia_csv_rows(render_tags(analog_conflict_rows, target="tia_csv"))
    analog_map = {name: addr for name, _t, addr in analog_csv}
    assert analog_map == {"STORED_A": "%IW2", "STORED_B": "%IW2", "AUTO_A": "%IW4"}
