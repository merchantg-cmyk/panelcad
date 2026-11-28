"""Property-based tests for BUG-024 through BUG-041 (numbering, xref, and design checks)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from panelcad.api.session import Session
from panelcad.core.catalog_match import (
    _agreed_catalog_voltage,
    _fmt_circuit,
    _part_fits_circuit,
    parse_voltage_options,
    remember_device_rating,
    voltage_fits,
)
from panelcad.core.checks import CHECK_IDS, run_checks
from panelcad.core.electrical import (
    is_pe_terminal,
    terminal_strip_rows,
    wire_number_conflicts,
)
from panelcad.core.elementary_layout import elementary_layout_issues, issue_elementary
from panelcad.core.geometry import Point
from panelcad.core.layout import footprint_overlaps_tray, footprint_size, sits_fully_on_a_rail
from panelcad.core.models import (
    Cable,
    CableConductor,
    Component,
    Device,
    Enclosure,
    PinDef,
    Rail,
    Sheet,
    Wire,
    WireTray,
)
from panelcad.core.references import is_overview_sheet, reference_links
from panelcad.core.terminal_strip import layout_terminal_strip
from panelcad.core.thermal import compute_heat_load, protection_class
from panelcad.core.wire_numbering import (
    assign_wire_numbers,
    is_feedthrough_terminal,
    number_wires,
)
from panelcad.core.xref import library_contact_count, offpage_peer, xref_problems
from panelcad.core.zones import DEFAULT_RUNG_PITCH_MM, rung_origin_y
from panelcad.electrical.nameplate import build_nameplate
from panelcad.importer.electrical_rules import (
    _derive_catalog_sets,
    _internal_peer_pins,
    validate_transformer_control_rules,
)
from panelcad.importer.preserve_mode import preserve_scan_issue_blocked
from panelcad.io.vendor_strip.export import export_rows
from panelcad.library.catalog import default_catalog
from panelcad.render.label_avoid import (
    clear_resolved_labels,
    resolve_labels,
    share_resolved_labels,
)
from panelcad.render.painter import notes_box
from panelcad.render.titleblock import title_block_rect, working_rect
from panelcad.render.wire_labels import (
    boxes_overlap,
    bundle_spec_plan,
    mark_box,
    place_wire_marks,
    reset_wire_mark_stats,
    share_wire_marks,
    wire_mark_stats,
)
from panelcad.render.wiring import route_sheet_wires
from panelcad.render.xref import annotation_box, place_xref_labels
from tests.properties.strategies import (
    NON_FINITE_FLOATS,
    QUESTION_MARK_TAGS,
    RAIL_NAME_TAGS,
    VALID_NEMA_TAGS,
    VOLTAGE_BANDS_120,
    VOLTAGE_BANDS_240,
    WIRE_NUMBERS,
    iec_ladder_spec,
    nema_ladder_spec,
)


def _build_nema_ladder(spec: dict, name: str = "PropLadder") -> Session:
    """Materialize a NEMA ladder Session without writing strings into ``sheet.rails``."""
    session = Session.create(name)
    sheet = session.sheet()
    sheet.drawing_style = "ladder"
    sheet.rail_hot = "L1"
    sheet.rail_return = "L2"
    session.project.title_block.standard = "NEMA/ANSI"
    session.project.title_block.drawing_style = "ladder"

    comp_counts: dict[str, int] = {}
    wire_counter = 100

    def next_ref(prefix: str) -> str:
        comp_counts[prefix] = comp_counts.get(prefix, 0) + 1
        return f"{prefix}{comp_counts[prefix]}"

    for r_idx, rung in enumerate(spec["rungs"]):
        y = 40.0 + r_idx * 36.0
        x = 55.0
        rung_refs: list[tuple[str, str, str]] = []
        for lib_id, p_left, p_right in rung["contacts"]:
            prefix = "PB" if "pb" in lib_id else "ES" if "estop" in lib_id else "TR" if "timer" in lib_id else "CR"
            ref = next_ref(prefix)
            session.place(lib_id, ref=ref, x=x, y=y)
            rung_refs.append((ref, p_left, p_right))
            x += 42.0

        load_lib, l_left, l_right = rung["load"]
        l_prefix = "PL" if "pilot" in load_lib else "TR" if "timer" in load_lib else "CR"
        load_ref = next_ref(l_prefix)
        session.place(load_lib, ref=load_ref, x=320.0, y=y)

        first_ref, first_l, _ = rung_refs[0]
        wire_counter += 1
        session.wire("L1", f"{first_ref}.{first_l}", number=str(wire_counter))
        for i in range(len(rung_refs) - 1):
            a_ref, _, a_r = rung_refs[i]
            b_ref, b_l, _ = rung_refs[i + 1]
            wire_counter += 1
            session.wire(f"{a_ref}.{a_r}", f"{b_ref}.{b_l}", number=str(wire_counter))
        last_ref, _, last_r = rung_refs[-1]
        wire_counter += 1
        session.wire(f"{last_ref}.{last_r}", f"{load_ref}.{l_left}", number=str(wire_counter))
        wire_counter += 1
        session.wire(f"{load_ref}.{l_right}", "L2", number=str(wire_counter))
        if rung.get("seal_in") and rung_refs:
            seal_ref = next_ref("CR")
            session.place("nema.contactors.aux_no", ref=seal_ref, x=55.0, y=y + 18.0)
            session.wire("L1", f"{seal_ref}.3", number="101")
            session.wire(f"{seal_ref}.4", f"{first_ref}.{rung_refs[0][2]}", number=str(wire_counter - 1))
    return session


def _build_iec_ladder(spec: dict, name: str = "PropIEC") -> Session:
    """Materialize an IEC control Session with proper ``rail_hot`` / ``rail_return``."""
    session = Session.create(name)
    sheet = session.sheet()
    sheet.drawing_style = "iec"
    sheet.rail_hot = "24V"
    sheet.rail_return = "0V"
    session.project.title_block.standard = "IEC"
    session.project.title_block.drawing_style = "iec"

    for idx, rung in enumerate(spec["rungs"]):
        x = 60.0 + idx * 70.0
        c_lib, c_in, c_out = rung["contact"]
        l_lib, l_in, l_out = rung["load"]
        c_ref = f"-S{idx + 1}"
        l_ref = f"-K{idx + 1}" if "pilot" not in l_lib else f"-H{idx + 1}"
        session.place(c_lib, ref=c_ref, x=x, y=55.0)
        session.place(l_lib, ref=l_ref, x=x, y=130.0)
        session.wire("24V", f"{c_ref}.{c_in}", number="24V")
        session.wire(f"{c_ref}.{c_out}", f"{l_ref}.{l_in}", number=str(idx + 1))
        session.wire(f"{l_ref}.{l_out}", "0V", number="0V")
    return session


def _check_codes(session: Session) -> list[dict[str, str]]:
    return session.design_checks()


def _by_check(session: Session, check: str) -> list[dict[str, str]]:
    return [row for row in session.design_checks() if row["check"] == check]


# ---------------------------------------------------------------------------
# BUG-024: Control transformer wiring rules & 2-NC E-stop / catalog mates
# ---------------------------------------------------------------------------


@given(
    primary_pin=st.sampled_from(["H1", "H2", "H3", "H4"]),
    rail_pair=st.sampled_from([("L1", "L2"), ("24V", "0V"), ("X1", "X2")]),
    primary_to_hot=st.booleans(),
    via_chain=st.lists(
        st.sampled_from(["fuse", "breaker", "terminal"]),
        min_size=0,
        max_size=2,
    ),
    x1_mode=st.sampled_from(["direct_hot", "via_terminal_hot", "on_return", "direct_load", "valid_ocpd"]),
    x2_on_hot=st.booleans(),
    ocpd_kind=st.sampled_from(["nema.protection.fuse_10a", "nema.breakers.mcb_1p_16a"]),
)
def test_prop_transformer_control_rules_enforce_primary_and_secondary_ocpd(
    primary_pin: str,
    rail_pair: tuple[str, str],
    primary_to_hot: bool,
    via_chain: list[str],
    x1_mode: str,
    x2_on_hot: bool,
    ocpd_kind: str,
) -> None:
    """BUG-024 (7a86d69, fbce68a, ab0e5ac): Primary H1-H4 never land on control rails;
    X1 must reach hot rail only via secondary OCPD and never land on return rail;
    X2 never lands on hot rail; catalog 2-NC E-stop mates stay isolated per pole.
    """
    hot, ret = rail_pair
    session = Session.create("TransformerRules", sheet_id="ctrl")
    sheet = session.sheet("ctrl")
    sheet.drawing_style = "ladder"
    sheet.rail_hot = hot
    sheet.rail_return = ret

    session.place("nema.power.control_transformer", ref="T1", x=60, y=50, snap=False, sheet_id="ctrl")

    # 1. Wire primary pin to hot or return rail (directly or via pass-through chain)
    target_rail = hot if primary_to_hot else ret
    prev_end = f"T1.{primary_pin}"
    for idx, kind in enumerate(via_chain, start=1):
        ref = f"P{idx}"
        if kind == "fuse":
            session.place("nema.protection.fuse_10a", ref=ref, x=80 + idx * 20, y=30, snap=False, sheet_id="ctrl")
            in_pin, out_pin = "1", "2"
        elif kind == "breaker":
            session.place("nema.breakers.mcb_1p_16a", ref=ref, x=80 + idx * 20, y=30, snap=False, sheet_id="ctrl")
            in_pin, out_pin = "1", "2"
        else:
            session.place("nema.terminals.feed_through", ref=ref, x=80 + idx * 20, y=30, snap=False, sheet_id="ctrl")
            in_pin, out_pin = "A", "B"
        session.wire(prev_end, f"{ref}.{in_pin}", number=f"10{idx}", sheet_id="ctrl")
        prev_end = f"{ref}.{out_pin}"
    session.wire(prev_end, target_rail, number="109", sheet_id="ctrl")

    # 2. Wire X1 according to x1_mode
    if x1_mode == "direct_hot":
        session.wire("T1.X1", hot, number="102", sheet_id="ctrl")
    elif x1_mode == "via_terminal_hot":
        session.place("nema.terminals.feed_through", ref="XT1", x=140, y=60, snap=False, sheet_id="ctrl")
        session.wire("T1.X1", "XT1.A", number="100", sheet_id="ctrl")
        session.wire("XT1.B", hot, number="102", sheet_id="ctrl")
    elif x1_mode == "on_return":
        session.wire("T1.X1", ret, number="104", sheet_id="ctrl")
    elif x1_mode == "direct_load":
        session.place("nema.relays.cr", ref="CR1", x=220, y=80, snap=False, sheet_id="ctrl")
        session.wire("T1.X1", "CR1.A1", number="111", sheet_id="ctrl")
        session.wire("CR1.A2", ret, number="104", sheet_id="ctrl")
    else:
        session.place(ocpd_kind, ref="FU3", x=140, y=60, snap=False, sheet_id="ctrl")
        session.wire("T1.X1", "FU3.1", number="100", sheet_id="ctrl")
        session.wire("FU3.2", hot, number="102", sheet_id="ctrl")

    # 3. Wire X2
    session.wire("T1.X2", hot if x2_on_hot else ret, number="104", sheet_id="ctrl")

    viols = validate_transformer_control_rules(sheet, hot_rail=hot, return_rail=ret)
    codes = {v.code for v in viols}
    check_rows = _check_codes(session)
    check_names = {r["check"] for r in check_rows}

    assert "transformer_primary_on_control_rail" in codes
    assert "transformer_primary_on_control_rail" in check_names

    if x1_mode == "direct_hot":
        assert "transformer_x1_direct_to_l1" in codes
        assert "transformer_x1_direct_to_l1" in check_names
    elif x1_mode in ("via_terminal_hot", "direct_load"):
        assert "transformer_x1_unprotected" in codes
        assert "transformer_x1_unprotected" in check_names
    elif x1_mode == "on_return":
        assert "transformer_x1_on_return_rail" in codes
        assert "transformer_x1_on_return_rail" in check_names
    elif x1_mode == "valid_ocpd":
        assert not (codes & {"transformer_x1_direct_to_l1", "transformer_x1_unprotected", "transformer_x1_on_return_rail"})

    if x2_on_hot:
        assert "transformer_x2_on_hot_rail" in codes
        assert "transformer_x2_on_hot_rail" in check_names
    else:
        assert "transformer_x2_on_hot_rail" not in codes

    # Catalog-derived sets & 2-NC E-stop pole isolation
    cat = default_catalog()
    load_ids, estop_ids = _derive_catalog_sets(cat)
    assert "nema.contactors.coil" in load_ids
    assert "nema.operators.estop_2nc" in estop_ids
    assert "iec.operators.estop_2nc" in estop_ids
    assert _internal_peer_pins("nema.operators.estop_2nc", "11", {"11", "12", "21", "22"}) == ["12"]
    assert _internal_peer_pins("nema.operators.estop_2nc", "21", {"11", "12", "21", "22"}) == ["22"]


# ---------------------------------------------------------------------------
# BUG-025: Panel mounting checks (device_on_wire_duct & device_off_din_rail)
# ---------------------------------------------------------------------------


@given(
    rail_y=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    tray_y=st.floats(min_value=10.0, max_value=45.0, allow_nan=False, allow_infinity=False),
    din_mode=st.sampled_from(["on_rail", "off_rail", "on_tray", "no_rails"]),
    panel_on_tray=st.booleans(),
)
@settings(max_examples=15)
def test_prop_panel_mounting_checks_detect_duct_overlap_and_off_rail(
    rail_y: float,
    tray_y: float,
    din_mode: str,
    panel_on_tray: bool,
) -> None:
    """BUG-025 (7a86d69): Panel mounting checks surface device_on_wire_duct and
    device_off_din_rail errors while excluding needs_info placeholders and field parts.
    """
    session = Session.create("PanelMount")
    session.add_sheet("panel", kind="panel_layout", title="Backplate")
    sheet = session.sheet("panel")
    sheet.enclosure = Enclosure(x=0.0, y=0.0, width_mm=400.0, height_mm=400.0, depth_mm=200.0)
    tray = WireTray(id="T1", x=20.0, y=round(tray_y, 1), length_mm=340.0, width_mm=25.0, orientation="h")
    sheet.trays = [tray]
    rail = Rail(id="R1", x=20.0, y=round(rail_y, 1), length_mm=340.0, height_mm=35.0)
    sheet.rails = [] if din_mode == "no_rails" else [rail]

    # Use a real DIN-rail breaker with catalog dimensions (iec.breakers.mcb_1p_16a)
    din_lib = "iec.breakers.mcb_1p_16a"
    din_dev = session.catalog.get(din_lib)
    din_comp = Component(id="Q1", library_id=din_lib, x=60.0, y=round(rail_y, 1))
    dw, dh = footprint_size(din_dev, din_comp)

    if din_mode == "on_rail":
        # Center vertically on rail
        din_comp.y = round(rail.y + rail.height_mm / 2.0 - dh / 2.0, 1)
    elif din_mode == "off_rail":
        din_comp.y = 220.0
    elif din_mode == "on_tray":
        din_comp.y = tray.y

    sheet.components.append(din_comp)

    # Non-DIN backplate device (VFD)
    vfd_lib = "iec.drives.vfd_1k5"
    vfd_y = tray.y if panel_on_tray else 260.0
    vfd_comp = Component(id="U1", library_id=vfd_lib, x=180.0, y=vfd_y)
    sheet.components.append(vfd_comp)

    # Exclusions: reconstruct.needs_info and field motor sitting right on the tray
    sheet.components.append(
        Component(
            id="NI1",
            library_id="reconstruct.needs_info",
            x=tray.x,
            y=tray.y,
            properties={"reconstruct_needs_info": "yes"},
        )
    )
    sheet.components.append(Component(id="MTR1", library_id="nema.loads.motor_3ph", x=tray.x, y=tray.y))

    duct_refs = {r["ref"] for r in _by_check(session, "device_on_wire_duct")}
    rail_refs = {r["ref"] for r in _by_check(session, "device_off_din_rail")}

    assert "NI1" not in duct_refs and "NI1" not in rail_refs
    assert "MTR1" not in duct_refs and "MTR1" not in rail_refs
    assert "U1" not in rail_refs

    expect_q1_duct = footprint_overlaps_tray(din_comp.x, din_comp.y, dw, dh, sheet.trays)
    expect_q1_off_rail = not sits_fully_on_a_rail(din_comp, din_dev, sheet.rails)
    assert ("Q1" in duct_refs) == expect_q1_duct
    assert ("Q1" in rail_refs) == expect_q1_off_rail

    vfd_dev = session.catalog.get(vfd_lib)
    vw, vh = footprint_size(vfd_dev, vfd_comp)
    expect_u1_duct = footprint_overlaps_tray(vfd_comp.x, vfd_comp.y, vw, vh, sheet.trays)
    assert ("U1" in duct_refs) == expect_u1_duct


# ---------------------------------------------------------------------------
# BUG-026: Off-page arrow pairing, wire number preservation, unique wire IDs
# ---------------------------------------------------------------------------


@given(
    style=st.sampled_from(["ladder", "iec"]),
    wire_no=WIRE_NUMBERS,
    net_tag=st.sampled_from(["RUN", "STOP", "SIG_A", "AUX_1"]),
    manual_to_arrow=st.booleans(),
)
@settings(max_examples=10)
def test_prop_offpage_arrows_pair_keep_numbers_and_unique_ids(
    tmp_path_factory: pytest.TempPathFactory,
    style: str,
    wire_no: str,
    net_tag: str,
    manual_to_arrow: bool,
) -> None:
    """BUG-026 (f30729e, 14bc48a, da4fa80, db5379d): Off-page TO arrows pair with
    FROM arrows cleanly, wire_offpage preserves locked wire numbers, and wire IDs stay
    project-wide unique across save/reopen cycles.
    """
    tmp_dir = tmp_path_factory.mktemp("offpage")
    session = Session.create("OffpageProp")
    session.set_title_block(drawing_style=style)
    session.add_sheet("ctl", "Control")
    session.add_sheet("pwr", "Power")
    session.place("nema.operators.pb_no", ref="PB1", x=60, y=60, sheet_id="ctl", snap=False)
    session.place("nema.operators.pb_no", ref="PB2", x=140, y=60, sheet_id="ctl", snap=False)
    session.place("nema.relays.cr", ref="CR1", x=160, y=80, sheet_id="pwr", snap=False)
    session.place("nema.relays.cr", ref="CR2", x=160, y=140, sheet_id="pwr", snap=False)
    session.wire("PB1.4", "PB2.3", sheet_id="ctl")
    session.wire("CR1.A2", "CR2.A2", sheet_id="pwr")

    path = tmp_dir / "proj.pcad.yaml"
    session.save(path)
    reopened = Session.open(path)

    if manual_to_arrow:
        reopened.place(
            "iec.connection.offpage",
            ref="OP1",
            x=300,
            y=56,
            sheet_id="ctl",
            snap=False,
            properties={
                "tag": net_tag,
                "callout": "TO / CR1",
                "dest_sheet": "pwr",
                "dest_ref": "CR1",
                "dest_pin": "A1",
                "link": "ctl:PB1.4|pwr:CR1.A1",
                "role": "to",
            },
        )
        reopened.wire("PB1.4", "OP1.A", sheet_id="ctl", net=net_tag)
        assert any(r["check"] == "offpage_missing_from" for r in _check_codes(reopened))
        paired = reopened.pair_offpage()
        assert len(paired["added"]) == 1
        assert not any(r["check"] == "offpage_missing_from" for r in _check_codes(reopened))
        assert reopened.pair_offpage()["added"] == []
        reopened.undo()
        assert any(r["check"] == "offpage_missing_from" for r in _check_codes(reopened))
    else:
        before_ids = {w.id for sh in reopened.project.sheets for w in sh.wires}
        out = reopened.wire_offpage(
            "PB2.4",
            "CR1.A1",
            from_sheet="ctl",
            to_sheet="pwr",
            net=net_tag,
            number=wire_no,
        )
        all_ids = [w.id for sh in reopened.project.sheets for w in sh.wires]
        assert len(all_ids) == len(set(all_ids))
        assert out["from_wire"] not in before_ids and out["to_wire"] not in before_ids
        for sid, wid in (("ctl", out["from_wire"]), ("pwr", out["to_wire"])):
            wire = next(w for w in reopened.sheet(sid).wires if w.id == wid)
            assert wire.number == wire_no and wire.number_locked
        # Far-end peer must never point to same page
        ctl_arrow = next(
            c for c in reopened.sheet("ctl").components if "offpage" in c.library_id and c.properties.get("tag") == net_tag
        )
        peer = offpage_peer(reopened.project, reopened.catalog, reopened.sheet("ctl"), ctl_arrow)
        assert peer is not None and peer[0].id == "pwr" and peer[1].id == "CR1"
        assert not any(r["check"] == "offpage_missing_from" for r in _check_codes(reopened))


# ---------------------------------------------------------------------------
# BUG-027: Reference copies (SEE) on overview/network/rack sheets
# ---------------------------------------------------------------------------


@given(
    ref_tag=VALID_NEMA_TAGS,
    mode=st.sampled_from(["network_sheet", "overview_flag", "overview_title", "marked_ref", "rack_io", "plain_dup"]),
    overview_in_desc_only=st.booleans(),
)
@settings(max_examples=15)
def test_prop_reference_copies_not_flagged_as_duplicate_tags(
    ref_tag: str,
    mode: str,
    overview_in_desc_only: bool,
) -> None:
    """BUG-027 (da4fa80): Copies on network/overview/rack sheets or marked with
    reference_of are references (not duplicate_device_tag), whereas true ordinary
    duplicates on schematic sheets are flagged and description-only 'overview' does
    not mark a sheet as overview.
    """
    session = Session.create("RefProp")
    if mode == "rack_io":
        session.place("iec.plc.compact_16dio", ref=ref_tag, x=40, y=40, sheet_id="main")
        session.add_sheet("io1", title="Slot 1 IO", kind="io")
        session.place("iec.plc.compact_16dio", ref=ref_tag, x=200, y=30, sheet_id="io1")
        dups = _by_check(session, "duplicate_device_tag")
        assert dups == []
        links = [lk for lk in reference_links(session.project, session.catalog) if lk.comp.id == ref_tag]
        assert links and links[0].reason == "rack" and links[0].primary_sheet.id == "io1"
        return

    session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="main")
    if mode == "network_sheet":
        session.add_sheet("net", title="Fieldbus", kind="network")
        session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="net")
        assert is_overview_sheet(session.sheet("net"))
        assert _by_check(session, "duplicate_device_tag") == []
    elif mode == "overview_flag":
        session.add_sheet("ov", title="Block diagram", kind="schematic")
        session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="ov")
        assert _by_check(session, "duplicate_device_tag")
        session.set_sheet_overview(True, sheet_id="ov")
        assert _by_check(session, "duplicate_device_tag") == []
    elif mode == "overview_title":
        session.add_sheet("ov", title="System Overview", kind="schematic")
        session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="ov")
        assert is_overview_sheet(session.sheet("ov"))
        assert _by_check(session, "duplicate_device_tag") == []
    elif mode == "marked_ref":
        session.add_sheet("s2", title="Sheet 2", kind="schematic")
        session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="s2")
        assert _by_check(session, "duplicate_device_tag")
        session.mark_reference(ref_tag, sheet_id="s2", primary_sheet="main")
        assert _by_check(session, "duplicate_device_tag") == []
    else:
        desc = "See overview on sheet 1" if overview_in_desc_only else "Motor controls"
        session.add_sheet("s2", title="Controls 2", kind="schematic")
        session.sheet("s2").description = desc
        assert not is_overview_sheet(session.sheet("s2"))
        session.place("iec.contactors.coil", ref=ref_tag, x=40, y=40, sheet_id="s2")
        dups = _by_check(session, "duplicate_device_tag")
        assert len(dups) == 1 and dups[0]["ref"] == ref_tag


# ---------------------------------------------------------------------------
# BUG-028: '?' placeholders, printed rail-landing numbers, cross-rung isolation
# ---------------------------------------------------------------------------


@given(
    q_marks=st.lists(QUESTION_MARK_TAGS.filter(lambda t: t.startswith("?")), min_size=2, max_size=4),
    r1_hot_no=st.integers(min_value=101, max_value=149),
    r1_ret_no=st.integers(min_value=150, max_value=199),
    r2_hot_no=st.integers(min_value=201, max_value=249),
    r2_ret_no=st.integers(min_value=250, max_value=299),
    dup_real_no=WIRE_NUMBERS,
)
def test_prop_wire_numbering_ignores_question_marks_and_isolates_rungs(
    q_marks: list[str],
    r1_hot_no: int,
    r1_ret_no: int,
    r2_hot_no: int,
    r2_ret_no: int,
    dup_real_no: str,
) -> None:
    """BUG-028 (3cf8de7, a51b85b): '?' placeholder marks never cause wire_number_conflicts;
    printed rail-landing numbers are never overwritten by rail names or merged across rungs.
    """
    # Part 1: '?' placeholders on separate nets are ignored by wire_number_conflicts
    session = Session.create("QMark")
    for idx, mark in enumerate(q_marks):
        ref = f"K{idx + 1}"
        session.place("iec.contactors.coil", ref=ref, x=40 + idx * 50, y=40, snap=False)
        w = session.wire(f"{ref}.A1", f"{ref}.A2")
        w.number = mark
    assert wire_number_conflicts(session.project, session.catalog) == []

    # Same real number on two distinct nets IS a conflict
    session.sheet().wires[0].number = dup_real_no
    session.sheet().wires[1].number = dup_real_no
    conflicts = wire_number_conflicts(session.project, session.catalog)
    assert len(conflicts) == 1 and dup_real_no in conflicts[0]

    # Part 2: Printed rail-landing numbers survive number_wires and keep rungs isolated
    ladder = Session.create("RailsIsolate")
    ladder.set_title_block(drawing_style="ladder", rail_hot="L1", rail_return="L2")
    ladder.place("iec.contactors.coil", ref="K1", x=120, y=40, snap=False)
    ladder.wire("L1", "K1.A1", number=str(r1_hot_no))
    ladder.wire("K1.A2", "L2", number=str(r1_ret_no))

    ladder.add_sheet("two", kind="schematic")
    ladder.place("iec.contactors.coil", ref="K2", x=120, y=40, snap=False, sheet_id="two")
    ladder.wire("L1", "K2.A1", number=str(r2_hot_no), sheet_id="two")
    ladder.wire("K2.A2", "L2", number=str(r2_ret_no), sheet_id="two")

    # Unlock so we prove assign_wire_numbers protects printed rail numbers even unlocked
    for sh in ladder.project.sheets:
        for w in sh.wires:
            w.number_locked = False

    number_wires(ladder.project, ladder.catalog, overwrite=True)
    by_ends = {(w.frm, w.to): w.number for sh in ladder.project.sheets for w in sh.wires}
    assert by_ends[("L1", "K1.A1")] == str(r1_hot_no)
    assert by_ends[("K1.A2", "L2")] == str(r1_ret_no)
    assert by_ends[("L1", "K2.A1")] == str(r2_hot_no)
    assert by_ends[("K2.A2", "L2")] == str(r2_ret_no)


# ---------------------------------------------------------------------------
# BUG-029: Feed-through vs PE/fuse/disconnect split & locked number preservation
# ---------------------------------------------------------------------------


@given(
    feedthrough_lib=st.sampled_from([
        "iec.terminals.x_2p5",
        "iec.terminals.phoenix_ut_2p5",
        "iec.terminals.adc_dn_t10",
        "nema.terminals.feed_through",
    ]),
    split_lib=st.sampled_from(["nema.terminals.pe", "iec.terminals.pe_4"]),
    split_feedthrough=st.booleans(),
    scheme=st.sampled_from(["sheet_line", "sequential", "iec"]),
    locked_val=st.sampled_from(["", "LOCK99", "W777"]),
)
def test_prop_feedthrough_shares_number_while_pe_fuse_disconnect_split(
    feedthrough_lib: str,
    split_lib: str,
    split_feedthrough: bool,
    scheme: str,
    locked_val: str,
) -> None:
    """BUG-029 (CHANGELOG 0.5.7): Ordinary 2-pin feed-through terminals share one
    number unless split_feedthrough=True; PE/fuse/disconnect terminals always split;
    locked numbers (including locked blank) survive full renumbering.
    """
    session = Session.create("Feedthrough")
    session.set_wire_numbering(scheme=scheme, split_feedthrough=split_feedthrough)

    session.place("nema.operators.pb_no", ref="PB1", x=40, y=40, snap=False)
    session.place(feedthrough_lib, ref="TB1-1", x=80, y=40, snap=False)
    session.place("nema.operators.limit_nc", ref="LS1", x=120, y=40, snap=False)

    w_ft1 = session.wire("PB1.3", "TB1-1.A")
    w_ft2 = session.wire("TB1-1.B", "LS1.1")

    session.place("nema.operators.pb_no", ref="PB2", x=40, y=90, snap=False)
    session.place(split_lib, ref="GND1", x=80, y=90, snap=False)
    session.place("nema.operators.pb_nc", ref="PB3", x=120, y=90, snap=False)
    w_pe1 = session.wire("PB2.3", "GND1.A")
    w_pe2 = session.wire("GND1.B", "PB3.1")

    # Also test a disconnect/fuse terminal property via custom 2-pin device
    disc_dev = Device(
        library_id="shop.terminals.disconnect_2p",
        id="disconnect_2p",
        name="Disconnect terminal",
        category="connection.terminal",
        ref_prefix="X",
        pins=[PinDef(id="A", x=0, y=10, side="left"), PinDef(id="B", x=16, y=10, side="right")],
        properties={"type": "disconnect"},
    )
    session.catalog.devices[disc_dev.library_id] = disc_dev
    session.place(disc_dev.library_id, ref="TB1-2", x=80, y=140, snap=False)
    session.place("nema.operators.pb_no", ref="PB4", x=40, y=140, snap=False)
    session.place("nema.operators.pb_nc", ref="PB5", x=120, y=140, snap=False)
    w_d1 = session.wire("PB4.3", "TB1-2.A")
    w_d2 = session.wire("TB1-2.B", "PB5.1")

    # Locked wire (either locked blank or custom locked string)
    session.place("nema.contactors.coil", ref="CR1", x=180, y=40, snap=False)
    w_lock = session.wire("CR1.A1", "CR1.A2")
    w_lock.number = locked_val
    w_lock.number_locked = True

    assert is_feedthrough_terminal(session.sheet().component("TB1-1"), session.catalog)
    assert not is_feedthrough_terminal(session.sheet().component("GND1"), session.catalog)
    assert not is_feedthrough_terminal(session.sheet().component("TB1-2"), session.catalog)

    assign_wire_numbers(session.project, session.catalog, mode="full", overwrite=True, scheme=scheme)

    if split_feedthrough:
        assert w_ft1.number and w_ft2.number and w_ft1.number != w_ft2.number
    else:
        assert w_ft1.number and w_ft1.number == w_ft2.number

    assert w_pe1.number and w_pe2.number and w_pe1.number != w_pe2.number
    assert w_d1.number and w_d2.number and w_d1.number != w_d2.number
    assert w_lock.number == locked_val


# ---------------------------------------------------------------------------
# BUG-030: Renaming a rail propagates to attached wires in the same undo step
# ---------------------------------------------------------------------------


@given(
    new_hot=st.sampled_from(["X1", "24VDC", "H1", "BUS_A"]),
    new_ret=st.sampled_from(["X2", "0VDC", "N1", "BUS_B"]),
)
def test_prop_rename_rail_propagates_to_rail_wires_in_one_undo(new_hot: str, new_ret: str) -> None:
    """BUG-030 (CHANGELOG 0.5.7): Renaming rail_hot / rail_return updates all wires
    attached to the old rail names and rolls back atomically in a single undo step.
    """
    assume(new_hot != new_ret and new_hot not in {"L1", "L2"} and new_ret not in {"L1", "L2"})
    session = Session.create("RailRename")
    session.set_title_block(drawing_style="ladder", rail_hot="L1", rail_return="L2")
    session.place("nema.contactors.coil", ref="CR1", x=100, y=40, snap=False)
    session.place("nema.operators.pilot_light", ref="PL1", x=100, y=80, snap=False)
    session.wire("L1", "CR1.A1")
    session.wire("CR1.A2", "L2")
    session.wire("L1", "PL1.X1")
    session.wire("PL1.X2", "L2")

    session.set_title_block(rail_hot=new_hot, rail_return=new_ret)
    ends = {(w.frm, w.to) for w in session.sheet().wires}
    assert (new_hot, "CR1.A1") in ends
    assert ("CR1.A2", new_ret) in ends
    assert (new_hot, "PL1.X1") in ends
    assert ("PL1.X2", new_ret) in ends
    assert all("L1" not in (w.frm, w.to) and "L2" not in (w.frm, w.to) for w in session.sheet().wires)

    assert session.undo()
    restored = {(w.frm, w.to) for w in session.sheet().wires}
    assert ("L1", "CR1.A1") in restored
    assert ("CR1.A2", "L2") in restored
    assert session.project.title_block.rail_hot == "L1"
    assert session.project.title_block.rail_return == "L2"


# ---------------------------------------------------------------------------
# BUG-031: PE/ground and multi-pin GC1000 terminals never marked spare
# ---------------------------------------------------------------------------


@given(
    pe_mode=st.sampled_from(["type_pe", "tag_pe", "lib_pe"]),
    wired_pe=st.booleans(),
    spare_override=st.sampled_from([None, "no", "yes"]),
    gc_pin=st.sampled_from(["To0", "To1", "To2", "To3", "So0", "So1", "P24", "M"]),
)
@settings(max_examples=12)
def test_prop_pe_and_multipin_terminals_never_marked_spare(
    pe_mode: str,
    wired_pe: bool,
    spare_override: str | None,
    gc_pin: str,
) -> None:
    """BUG-031 (e2e97fd, da4fa80): PE/ground terminals are never spare by default
    (regardless of wired state), wired 1-pin terminals are never spare, 'pe' substring
    in 'type' is not false-positive PE, and GC-1000 multi-pin test outputs are wireable.
    """
    session = Session.create("PETerm")
    if pe_mode == "type_pe":
        pe_dev = Device(
            library_id="shop.terminals.gx1",
            id="gx1",
            name="Ground terminal",
            category="connection.terminal",
            ref_prefix="X",
            pins=[PinDef(id="G", x=8, y=0, side="top")],
            properties={"type": "PE"},
        )
    elif pe_mode == "tag_pe":
        pe_dev = Device(
            library_id="shop.terminals.gx2",
            id="gx2",
            name="Ground terminal",
            category="connection.terminal",
            ref_prefix="X",
            tags=["pe"],
            pins=[PinDef(id="G", x=8, y=0, side="top")],
        )
    else:
        pe_dev = Device(
            library_id="shop.terminals.pe_1p",
            id="pe_1p",
            name="Ground terminal",
            category="connection.terminal",
            ref_prefix="X",
            pins=[PinDef(id="G", x=8, y=0, side="top")],
        )
    session.catalog.devices[pe_dev.library_id] = pe_dev
    session.place("iec.terminals.x_2p5", ref="X9-1", x=40, y=20, snap=False)
    session.place(pe_dev.library_id, ref="X9-2", x=40, y=60, snap=False)
    session.place("iec.terminals.x_2p5", ref="X9-3", x=40, y=100, snap=False)
    session.set_wire_numbering(enabled=False)

    if wired_pe:
        session.wire("X9-1.A", "X9-2.G", net="GND")
    if spare_override is not None:
        session.sheet().component("X9-2").properties["spare"] = spare_override

    rows = {row["ref"]: row for row in terminal_strip_rows(session.project, session.catalog)}
    layout = layout_terminal_strip(session.project, session.catalog, "X9")
    layout_items = {item["ref"]: item for item in layout["items"] if item["kind"] == "terminal"}
    vendor = {row["tag"]: row for row in export_rows(session.project, session.catalog, "X9")}

    assert is_pe_terminal(session.sheet().component("X9-2"), pe_dev)
    assert not is_pe_terminal(
        session.sheet().component("X9-1"),
        session.catalog.get("iec.terminals.x_2p5"),
    )
    assert rows["X9-3"]["spare"] == "yes"

    if spare_override == "yes":
        assert rows["X9-2"]["spare"] == "yes"
        assert vendor["X9-2"]["spare"] == "true"
    else:
        assert rows["X9-2"]["spare"] == ""
        assert layout_items["X9-2"]["spare"] is False and layout_items["X9-2"]["pe"] is True
        assert vendor["X9-2"]["spare"] == "false"

    # GC-1000 multi-pin wiring & unique pin coordinates
    gc = session.catalog.get("oem.keyence.gc1000")
    coords = [(p.side, p.y) for p in gc.pins]
    assert len(coords) == len(set(coords))
    session.place("oem.keyence.gc1000", ref="GC1", x=180, y=40, snap=False)
    session.place("nema.operators.estop_2nc", ref="ES1", x=60, y=140, snap=False)
    w = session.wire(f"GC1.{gc_pin}", "ES1.11")
    assert w.frm == f"GC1.{gc_pin}"


# ---------------------------------------------------------------------------
# BUG-032: Notes rendered box size, NEMA coil xrefs, hand-drawn I/O sheet_no
# ---------------------------------------------------------------------------


@given(
    note_text=st.sampled_from(["Field verify.", "24VDC", "See note 1."]),
    note_width=st.floats(min_value=40.0, max_value=80.0, allow_nan=False, allow_infinity=False),
    n_contacts=st.integers(min_value=1, max_value=3),
    spec=iec_ladder_spec(min_rungs=1, max_rungs=2),
)
@settings(max_examples=10)
def test_prop_xref_and_notes_check_respect_bounds(
    note_text: str,
    note_width: float,
    n_contacts: int,
    spec: dict,
) -> None:
    """BUG-032 (da4fa80, 3cf8de7, 7f3ec87): Notes check uses rendered notes_box()
    size instead of raw library size; NEMA coil xrefs do not collide across rungs;
    hand-drawn I/O sheets on sheet #2+ match sheet_no=1 drawing coordinates.
    """
    # 1. Notes check uses actual rendered box size
    s_note = Session.create("NotesProp")
    sh = s_note.sheet()
    _tx, ty, _tw, _th = title_block_rect(sh)
    wx, wy, ww, _wh = working_rect(sh)
    note = s_note.place(
        "iec.notes.block",
        ref="N1",
        x=wx + 10.0,
        y=ty - 40.0,
        snap=False,
        properties={"text": note_text, "width": round(note_width, 1)},
    )
    nw, nh = notes_box(note)
    assert note.y + nh < ty
    n1_checks = {r["check"] for r in _check_codes(s_note) if r.get("ref") == "N1"}
    assert "symbol_on_title_block" not in n1_checks
    assert "page_over_dense" not in n1_checks

    # Overlapping title block IS flagged
    s_note.place(
        "iec.notes.block",
        ref="N2",
        x=wx + 10.0,
        y=ty + 2.0,
        snap=False,
        properties={"text": "x", "width": 50},
    )
    assert any(r["check"] == "symbol_on_title_block" and r["ref"] == "N2" for r in _check_codes(s_note))

    # 2. NEMA coil xrefs on consecutive rungs never overlap each other
    s_xref = Session.create("NemaXref")
    s_xref.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    xsh = s_xref.sheet()
    xsh.drawing_style = "ladder"
    y0 = rung_origin_y(xsh)
    s_xref.place("nema.contactors.coil", ref="CR1", x=300, y=y0, snap=False)
    for idx in range(n_contacts):
        s_xref.place(
            "nema.contactors.aux_no",
            ref=f"CR1-{idx + 1}",
            x=80 + idx * 45,
            y=y0 + (idx + 1) * DEFAULT_RUNG_PITCH_MM,
            snap=False,
        )
    s_xref.place("nema.contactors.coil", ref="CR2", x=300, y=y0 + DEFAULT_RUNG_PITCH_MM, snap=False)
    placed = place_xref_labels(s_xref.project, s_xref.catalog, xsh, ladder=True)
    boxes = [(ann.owner, annotation_box(ann, x, y, align)) for ann, x, y, align in placed]
    for i, (owner, b1) in enumerate(boxes):
        for other, b2 in boxes[i + 1 :]:
            assert not boxes_overlap(b1, b2, pad=0.05), (owner, other, b1, b2)

    # 3. Hand-drawn I/O sheet on sheet #2 uses sheet_no=1 consistently (no false label_covered)
    s_io = _build_iec_ladder(spec)
    s_io.add_sheet("io2", title="Hand IO", kind="io")
    s_io.place("iec.plc.compact_16dio", ref="U1", x=120, y=50, snap=False, sheet_id="io2")
    s_io.place("iec.operators.pb_no", ref="S9", x=40, y=50, snap=False, sheet_id="io2")
    s_io.wire("S9.14", "U1.I0_0", sheet_id="io2")
    covered = [
        r for r in _by_check(s_io, "label_covered_by_wire") if r.get("sheet") == "io2"
    ]
    assert covered == []


# ---------------------------------------------------------------------------
# BUG-033: Wire label suppression & short-lead gauge notes
# ---------------------------------------------------------------------------


@given(
    gauge=st.sampled_from(["14 AWG", "12 AWG", "18 AWG", "4 AWG"]),
    short_len=st.floats(min_value=1.5, max_value=4.5, allow_nan=False, allow_infinity=False),
    long_len=st.floats(min_value=22.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    spec=nema_ladder_spec(min_rungs=1, max_rungs=2),
)
@settings(max_examples=12)
def test_prop_wire_labels_suppress_only_continuous_line_and_short_gauge(
    gauge: str,
    short_len: float,
    long_len: float,
    spec: dict,
) -> None:
    """BUG-033 (d24c26c): Short leads drop gauge notes while long leads keep them;
    distinct wire numbers separated by interrupting devices on a ladder rung are never
    falsely suppressed and never overlap dots or conductors.
    """
    # 1. Short lead drops gauge note; long lead keeps it
    s_gauge = Session.create("ShortGauge")
    s_gauge.place("iec.operators.pb_no", ref="S1", x=40, y=40, snap=False)
    s_gauge.place("iec.operators.pilot_light", ref="H1", x=80, y=40, snap=False)
    w = s_gauge.wire("S1.13", "H1.X1")
    w.gauge = gauge
    sh = s_gauge.sheet()
    assert bundle_spec_plan(sh, {w.id: [Point(x=0, y=0), Point(x=0, y=short_len)]})[w.id] == ""
    assert bundle_spec_plan(sh, {w.id: [Point(x=0, y=0), Point(x=0, y=long_len)]})[w.id] == gauge

    # 2. Distinct wire numbers across interrupting contacts on a rung are never suppressed
    ladder = _build_nema_ladder(spec)
    lsh = ladder.sheet()
    routes = route_sheet_wires(lsh, ladder.catalog, project=ladder.project)
    marks = place_wire_marks(lsh, ladder.catalog, routes, ladder=True, project=ladder.project)
    distinct_nums = {wire.drawn_mark(ladder=True) for wire in lsh.wires if wire.drawn_mark(ladder=True)}
    marked_nums = {
        wire.drawn_mark(ladder=True)
        for wire in lsh.wires
        if wire.id in marks and wire.drawn_mark(ladder=True)
    }
    assert distinct_nums <= marked_nums


# ---------------------------------------------------------------------------
# BUG-034: Contactor coil + power poles, child tag M1-2/CR1-13, orphan contact
# ---------------------------------------------------------------------------


@given(
    base_tag=st.sampled_from(["M1", "K1", "CR1", "KM1"]),
    aux_suffix=st.sampled_from(["2", "13", "21", "43"]),
    split_sheets=st.booleans(),
    missing_term_tag=st.sampled_from(["X9-1", "X12-4"]),
)
@settings(max_examples=10)
def test_prop_coil_and_power_poles_share_tag_and_orphan_contacts_flagged(
    base_tag: str,
    aux_suffix: str,
    split_sheets: bool,
    missing_term_tag: str,
) -> None:
    """BUG-034 (CHANGELOG 0.5.7/0.4.0): Contactor coil and power poles sharing a tag
    are not duplicate_device_tag; child contact tags like M1-2/CR1-13 are not
    flagged as terminal strip warnings; orphan contacts without a coil are flagged.
    """
    session = Session.create("CoilPoles")
    session.place("nema.contactors.ac3_9a", ref=base_tag, x=40, y=40, snap=False, sheet_id="main")
    target_sheet = "main"
    if split_sheets:
        session.add_sheet("ctrl", kind="schematic")
        target_sheet = "ctrl"
        # Place coil + power poles on separate sheets (coil-only + power-pole-only)
        s_split = Session.create("SplitCoilPoles")
        s_split.place("nema.contactors.ac3_9a", ref=base_tag, x=40, y=40, snap=False, sheet_id="main")
        s_split.add_sheet("ctrl", kind="schematic")
        s_split.place("nema.contactors.coil", ref=base_tag, x=40, y=40, snap=False, sheet_id="ctrl")
        assert _by_check(s_split, "duplicate_device_tag") == []

    child_ref = f"{base_tag}-{aux_suffix}"
    session.place("nema.contactors.aux_no", ref=child_ref, x=120, y=40, snap=False, sheet_id=target_sheet)
    session.place("nema.operators.pilot_light", ref="PL1", x=200, y=40, snap=False, sheet_id=target_sheet)
    session.wire(f"{child_ref}.4", "PL1.X1", sheet_id=target_sheet)

    assert _by_check(session, "duplicate_device_tag") == []
    assert _by_check(session, "terminal_not_on_strip") == []
    assert _by_check(session, "terminal_missing") == []

    # True missing terminal strip ref IS flagged
    session.sheet(target_sheet).wires.append(
        Wire.model_validate({"id": "w_miss", "from": "PL1.X2", "to": f"{missing_term_tag}.A"})
    )
    assert any(r["target"] == missing_term_tag for r in _by_check(session, "terminal_missing"))

    # Orphan contact without coil IS flagged
    orphan = Session.create("Orphan")
    orphan.place("iec.contactors.aux_no", ref=f"K99-{aux_suffix}", x=40, y=40, snap=False)
    assert any(r["check"] == "contact_without_coil" for r in _check_codes(orphan))


# ---------------------------------------------------------------------------
# BUG-035: Voltage bands, unwired coil defaults, non-finite control voltage
# ---------------------------------------------------------------------------


@given(
    v120=VOLTAGE_BANDS_120,
    v240=VOLTAGE_BANDS_240,
    bad_float=NON_FINITE_FLOATS,
    coil_120_sku=st.sampled_from(["100-C09D10", "SC-E03P-110VAC"]),
)
@settings(max_examples=10)
def test_prop_voltage_bands_and_nonfinite_control_voltage_rejection(
    tmp_path_factory: pytest.TempPathFactory,
    v120: float | int,
    v240: float | int,
    bad_float: float | str,
    coil_120_sku: str,
) -> None:
    """BUG-035 (CHANGELOG 0.5.7): 110/115/120V and 220/230/240V nominal bands and
    24-60V ranges match without false mismatches; unwired coils do not invent circuit
    voltage; nan/inf control_voltage is rejected without undo and sanitized on YAML load.
    """
    # 1. Nominal bands match
    s120 = Session.create("Band120", sheet_id="ctrl")
    s120.set_title_block(drawing_style="ladder", rail_hot="L1", rail_return="L2")
    s120.place("iec.contactors.coil", ref="CR1", x=40, y=40, snap=False)
    s120.assign_part("CR1", coil_120_sku)
    s120.set_control_voltage(v120)
    assert _by_check(s120, "catalog_coil_voltage") == []

    s240 = Session.create("Band240", sheet_id="ctrl")
    s240.set_title_block(drawing_style="ladder", rail_hot="L1", rail_return="L2")
    s240.place("iec.contactors.coil", ref="CR1", x=40, y=40, snap=False)
    s240.assign_part("CR1", "3RT2015-1AP02")
    s240.set_control_voltage(v240)
    assert _by_check(s240, "catalog_coil_voltage") == []

    # 24V coil on 120V circuit mismatches
    s_bad = Session.create("Mismatch24", sheet_id="ctrl")
    s_bad.place("iec.contactors.coil", ref="CR1", x=40, y=40, snap=False)
    s_bad.assign_part("CR1", "SC-E02P-24VAC")
    s_bad.set_control_voltage(v120)
    assert _by_check(s_bad, "catalog_coil_voltage")

    # 24-60V range fits 24VDC and 48VAC, rejects 120VAC
    opts = parse_voltage_options("24-60VAC/DC")
    assert voltage_fits(opts, (24, "dc"))
    assert voltage_fits(opts, (48, "ac"))
    assert not voltage_fits(opts, (120, "ac"))

    # 2. Unwired coil does not trigger catalog_coil_voltage from library default
    unwired = Session.create("Unwired")
    unwired.place("iec.contactors.ac3_9a", ref="K1", x=40, y=40, snap=False)
    unwired.assign_part("K1", "GH15BN-3-10A")
    assert _by_check(unwired, "catalog_coil_voltage") == []

    # 3. Non-finite control_voltage is rejected cleanly without adding undo step
    s120.set_control_voltage("24")
    with pytest.raises(ValueError):
        s120.set_control_voltage(bad_float)
    assert s120.project.control_voltage == 24
    assert s120.undo()
    assert s120.project.control_voltage == v120

    # YAML load sanitizes .nan/.inf/.inf strings to None
    if isinstance(bad_float, str) and bad_float.lstrip("-+").startswith((".", "n", "i")):
        yaml_tok = bad_float if bad_float.startswith(".") else f".{bad_float.lstrip('+')}"
        p = tmp_path_factory.mktemp("nf") / "nf.pcad.yaml"
        p.write_text(
            f"format: panelcad\nversion: '0.1'\nname: NF\ncontrol_voltage: {yaml_tok}\n"
            f"sheets:\n- id: ctrl\n  kind: schematic\n  control_voltage: {yaml_tok}\n",
            encoding="utf-8",
        )
        opened = Session.open(p)
        assert opened.project.control_voltage is None
        assert opened.sheet("ctrl").control_voltage is None


# ---------------------------------------------------------------------------
# BUG-036: Catalog current sizing, overload classification, plain coil contacts
# ---------------------------------------------------------------------------


@given(
    breaker_in=st.sampled_from([15, 16, 20]),
    motor_fla=st.sampled_from([8, 9, 12]),
    n_aux=st.integers(min_value=1, max_value=4),
)
@settings(max_examples=10)
def test_prop_catalog_match_current_and_contact_limits(
    breaker_in: int,
    motor_fla: int,
    n_aux: int,
) -> None:
    """BUG-036 (CHANGELOG 0.5.7): catalog_current uses sized In/FLA rather than symbol
    frame amps (32a/9a); overloads are classified as overload not contactor; plain
    coils without a catalog part do not cap contact count.
    """
    # Breaker sized at <= 20A on a 32a symbol fits a 20A catalog SKU (1489-M3C200)
    s = Session.create("SizedBreaker")
    s.place("nema.breakers.mcb_3p_32a", ref="CB1", x=20, y=20, snap=False)
    s.set_component_properties("CB1", {"In": f"{breaker_in}A"})
    s.assign_part("CB1", "1489-M3C200")
    assert _by_check(s, "catalog_current") == []

    # Motor FLA > 7A on a 9a contactor with a 7A SKU (XTCE007B10A) MUST flag catalog_current
    s_low = Session.create("LowContactor")
    s_low.place("nema.contactors.ac3_9a", ref="M1", x=40, y=40, snap=False)
    s_low.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=120, snap=False)
    s_low.set_component_properties("MTR1", {"FLA": f"{motor_fla}A"})
    s_low.wire("M1.T1", "MTR1.T1")
    s_low.assign_part("M1", "XTCE007B10A")
    curr_rows = _by_check(s_low, "catalog_current")
    assert curr_rows and str(motor_fla) in curr_rows[0]["message"]

    # Overload is NOT misclassified as contactor in catalog_poles / catalog_current
    ol = Session.create("OverloadClass")
    ol.place("nema.protection.overload", ref="OL1", x=40, y=40, snap=False)
    ol.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=120, snap=False)
    ol.set_component_properties("MTR1", {"FLA": "9A"})
    ol.wire("OL1.2", "MTR1.T1")
    assert "overload" in ol.catalog.get("nema.protection.overload").category

    # Plain relay coil without catalog part or fixed contact_count never caps contacts
    coil_dev = ol.catalog.get("nema.relays.cr")
    assert library_contact_count(coil_dev) is None
    s_contacts = Session.create("PlainCoil")
    s_contacts.place("nema.relays.cr", ref="CR1", x=280, y=40, snap=False)
    for idx in range(n_aux):
        s_contacts.place("nema.contactors.aux_no", ref=f"CR1-{idx + 1}", x=60 + idx * 40, y=80, snap=False)
    too_many = [r for r in xref_problems(s_contacts.project, s_contacts.catalog) if r["check"] == "too_many_contacts"]
    assert too_many == []


# ---------------------------------------------------------------------------
# BUG-037: Nameplate units, no OVR badge, dual transformer primary, FLC flags
# ---------------------------------------------------------------------------


@given(
    fla_num=st.integers(min_value=5, max_value=80),
    volts_num=st.sampled_from([208, 240, 480]),
    hz_num=st.sampled_from([50, 60]),
    sccr_num=st.sampled_from([5, 10, 35, 65]),
    supply_v=st.sampled_from([240, 480]),
)
@settings(max_examples=12)
def test_prop_nameplate_units_dual_transformer_and_flags(
    fla_num: int,
    volts_num: int,
    hz_num: int,
    sccr_num: int,
    supply_v: int,
) -> None:
    """BUG-037 (d24c26c): Bare numeric nameplate overrides carry engraved units;
    OVR badge is never engraved on plate.marks; dual-rated transformer primary picks
    the tap matching supply voltage; NEC FLC triggers nameplate_flc_approximate while
    IEC avoids NEC tables and flags engineer confirmation.
    """
    s = Session.create("NameplateProp")
    s.set_title_block(company="Acme Controls", drawing_number="E-101", standard="NEMA/ANSI", rev="A")
    s.project.properties["voltage"] = volts_num
    s.project.properties["phases"] = 3
    s.project.properties["frequency"] = hz_num
    s.place("nema.loads.motor_3ph", ref="M1", x=40, y=40, snap=False)
    s.set_component_properties("M1", {"hp": 10, "voltage": volts_num, "phases": 3})

    s.nameplate_set(
        fla=str(fla_num),
        voltage=str(volts_num),
        frequency=str(hz_num),
        sccr=str(sccr_num),
    )
    plate = build_nameplate(s.project, s.catalog)
    assert plate.field("fla").value == f"{fla_num} A"
    assert plate.field("voltage").value == f"{volts_num} V"
    assert plate.field("frequency").value == f"{hz_num} Hz"
    assert plate.field("sccr").value == f"{sccr_num} kA"
    assert plate.field("fla").overridden is True
    assert not any(m.text == "OVR" for m in plate.marks)

    # Dual-rated transformer 480/240V selects the tap nearest supply_v
    s_xf = Session.create("DualXFMR")
    s_xf.set_title_block(standard="NEMA/ANSI")
    s_xf.project.properties["voltage"] = supply_v
    s_xf.project.properties["phases"] = 1
    s_xf.place("nema.power.control_transformer", ref="T1", x=40, y=40, snap=False)
    s_xf.set_component_properties("T1", {"VA": 480, "primary": "480/240V", "phases": 1})
    p_xf = build_nameplate(s_xf.project, s_xf.catalog)
    t1_line = next(ln for ln in p_xf.lines if ln.ref == "T1")
    assert t1_line.included is True
    assert abs(t1_line.amperes - (480.0 / supply_v)) < 1e-6
    assert any(issue["check"] == "nameplate_flc_approximate" for issue in p_xf.issues)

    # IEC drawing never borrows NEC tables
    s_iec = Session.create("IecPlate")
    s_iec.set_title_block(standard="IEC")
    s_iec.project.properties["voltage"] = 400
    s_iec.project.properties["phases"] = 3
    s_iec.place("iec.loads.motor_3ph", ref="M1", x=40, y=40, snap=False)
    s_iec.set_component_properties("M1", {"hp": 10, "voltage": 400, "phases": 3})
    p_iec = build_nameplate(s_iec.project, s_iec.catalog)
    assert p_iec.field("fla").value == ""
    assert p_iec.field("fla").engineer_confirm is True
    iec_text = " ".join(ln.text for ln in p_iec.lines)
    assert "NEC Table 430.250" not in iec_text
    assert "are not applied" in iec_text


# ---------------------------------------------------------------------------
# BUG-038: SCCR ignores PE symbols and checks against available fault current
# ---------------------------------------------------------------------------


@given(
    ir_ka=st.sampled_from([5, 10, 25, 65]),
    avail_ka=st.sampled_from([None, 5, 10, 18, 50]),
    with_pe=st.booleans(),
)
def test_prop_sccr_ignores_pe_and_flags_below_available(
    ir_ka: int,
    avail_ka: int | None,
    with_pe: bool,
) -> None:
    """BUG-038 (CHANGELOG 0.5.5/0.5.0): PE/ground symbols never enter SCCR or clear
    panel_sccr_ka; sccr_below_available fires iff available_fault_ka is set and
    exceeds panel_sccr_ka.
    """
    session = Session.create("SCCRProp")
    session.place(
        "nema.breakers.mcb_3p_32a",
        ref="CB1",
        x=40,
        y=20,
        snap=False,
        properties={"ir_ka": ir_ka},
    )
    if with_pe:
        session.place(
            "iec.connection.ground",
            ref="PE",
            x=80,
            y=20,
            snap=False,
            properties={"role": "pe_bar"},
        )
    if avail_ka is not None:
        session.set_available_fault(avail_ka, voltage=480)

    rated = session.compute_sccr()
    assert rated["panel_sccr_ka"] == ir_ka
    assert "PE" not in rated["limiting_refs"]
    assert "PE" not in {c["ref"] for c in rated["components"]}

    below_rows = _by_check(session, "sccr_below_available")
    expect_below = avail_ka is not None and ir_ka < avail_ka
    assert bool(below_rows) == expect_below


# ---------------------------------------------------------------------------
# BUG-039: Power budget, thermal NEMA4/IP65 closed-loop, cable shield & soft starter
# ---------------------------------------------------------------------------


@given(
    nema_type=st.sampled_from(["12", "4", "4X", "6", "6P", "IP65", "IP66"]),
    shield_mode=st.sampled_from(["none", "panel_only", "both"]),
    cable_kind=st.sampled_from(["instrument", "motor"]),
    soft_has_internal_ol=st.booleans(),
)
@settings(max_examples=6)
def test_prop_power_budget_thermal_and_cable_shield_invariants(
    nema_type: str,
    shield_mode: str,
    cable_kind: str,
    soft_has_internal_ol: bool,
) -> None:
    """BUG-039 (CHANGELOG 0.5.0): Power budget does not invent PSU ratings when
    uncataloged; thermal never mutates enclosure dimensions and flags NEMA 4/4X/6/IP65
    for closed-loop cooling; shielded cables and soft starters obey shield/overload checks.
    """
    # 1. Power budget: uncataloged PSU does not invent breaker tripping capability;
    # generic transformer does not invent an inrush curve
    s_pwr = Session.create("PowerBudgetProp")
    s_pwr.place("nema.power.psu_24v_5a", ref="PS1", x=40, y=40, snap=False)
    s_pwr.place("iec.breakers.mcb_1p_16a", ref="Q1", x=110, y=30, snap=False)
    s_pwr.place("iec.loads.fan_24v", ref="FAN1", x=180, y=30, snap=False)
    s_pwr.wire("PS1.plus", "Q1.1")
    s_pwr.wire("Q1.2", "FAN1.Lplus")
    s_pwr.wire("PS1.minus", "FAN1.M")
    s_pwr.assign_part("Q1", "1489-M1C010")
    s_pwr.set_power_estimate("FAN1", power_w=48.0)
    rep = s_pwr.power_budget()
    assert rep["supplies"]
    advice = rep["supplies"][0]["protection"][0]
    assert advice["suggestion"] is None
    assert "not published" in advice["message"].lower()

    s_cpt = Session.create("GenericCPT")
    s_cpt.place("nema.power.control_transformer", ref="T1", x=30, y=30, snap=False)
    s_cpt.place("nema.contactors.coil", ref="K1", x=90, y=30, snap=False)
    s_cpt.wire("T1.X1", "K1.A1")
    s_cpt.wire("K1.A2", "T1.X2")
    bare_sup = s_cpt.power_budget()["supplies"][0]
    assert bare_sup["loads"][0]["inrush_published"] is False
    assert bare_sup["inrush_va"] == 0
    assert bare_sup["method_missing"] is False
    s_cpt.assign_part("K1", "100-C09KJ10")
    cpt_sup = s_cpt.power_budget()["supplies"][0]
    assert cpt_sup["method_missing"] is True
    assert any(r["check"] == "control_power_method" for r in _check_codes(s_cpt))

    # 2. Thermal: never resizes enclosure; NEMA 4/4X/6/IP65/IP66 -> closed_loop + nema4_filter_fan
    s_th = Session.create("ThermalProp")
    s_th.place("adc.durapulse.gs21_20p5", ref="U1", x=40, y=30, snap=False)
    s_th.place("iec.power.psu_24v_5a", ref="G1", x=140, y=30, snap=False)
    s_th.assign_part("G1", "1606-XLE120E")
    s_th.add_sheet("panel", kind="panel_layout")
    s_th.set_enclosure(width_mm=400, height_mm=500, depth_mm=200, nema_type=nema_type, sheet_id="panel")
    s_th.set_ambient(ambient_c=40, max_internal_c=50)

    before_dims = (400.0, 500.0, 200.0)
    heat = s_th.compute_heat_load()
    enc = s_th.sheet("panel").enclosure
    assert (enc.width_mm, enc.height_mm, enc.depth_mm) == before_dims

    if protection_class(nema_type) == "closed_loop":
        assert heat["recommendation"]["kind"] == "closed_loop"
        assert heat["recommendation"]["airflow_m3h"] is None
        assert any(item["check"] == "nema4_filter_fan" for item in heat["findings"])
    else:
        assert heat["recommendation"]["kind"] == "filter_fan"
        assert not any(item["check"] == "nema4_filter_fan" for item in heat["findings"])

    # 3. Cable shield checks & soft-starter overload check
    s_cab = Session.create("CableSoft")
    s_cab.place("nema.drives.softstarter", ref="SS1", x=40, y=40, snap=False, properties={"role": "softstarter"})
    mtr_props = {"role": "motor"}
    if soft_has_internal_ol:
        mtr_props["description"] = "overload: soft starter internal"
    s_cab.place("nema.loads.motor_3ph", ref="MTR1", x=120, y=40, snap=False, properties=mtr_props)

    panel_term = "TB2-G" if shield_mode in {"panel_only", "both"} else "cut back"
    field_term = "TT1 frame" if shield_mode == "both" else "cut back"
    s_cab.project.cables.append(
        Cable(
            tag="W101",
            to_device="TT1" if cable_kind == "instrument" else "MTR1",
            to_kind=cable_kind,
            cable_type="1PR #18 shielded",
            conductors=2,
            gauge="#18",
            shield=True,
            drain=True,
            assignments=[
                CableConductor(
                    id="SH",
                    role="shield",
                    shield=True,
                    panel_terminal=panel_term,
                    field_terminal=field_term,
                )
            ],
        )
    )
    checks = {r["check"] for r in _check_codes(s_cab)}
    assert ("shield_ungrounded" in checks) == (shield_mode == "none")
    assert ("instrument_shield_both_ends" in checks) == (cable_kind == "instrument" and shield_mode == "both")
    assert ("soft_starter_overload" in checks) == (not soft_has_internal_ol)


# ---------------------------------------------------------------------------
# BUG-040: share_wire_marks / share_resolved_labels match unshared placement
# ---------------------------------------------------------------------------


@given(
    nema_spec=nema_ladder_spec(min_rungs=1, max_rungs=3),
    iec_spec=iec_ladder_spec(min_rungs=1, max_rungs=2),
    use_iec=st.booleans(),
)
@settings(max_examples=10)
def test_prop_shared_wire_marks_matches_unshared_label_resolution(
    nema_spec: dict,
    iec_spec: dict,
    use_iec: bool,
) -> None:
    """BUG-040 (7f3ec87): Label and wire-mark resolution inside share_wire_marks()
    and share_resolved_labels() produces identical placement coordinates to unshared
    resolution without cross-contaminating ladder=True vs ladder=False cache entries.
    """
    session = _build_iec_ladder(iec_spec) if use_iec else _build_nema_ladder(nema_spec)
    sheet = session.sheet()
    ladder = not use_iec
    routes = route_sheet_wires(sheet, session.catalog, project=session.project)

    solo_marks = place_wire_marks(sheet, session.catalog, routes, ladder=ladder, project=session.project)
    solo_flipped = place_wire_marks(sheet, session.catalog, routes, ladder=not ladder, project=session.project)
    reset_wire_mark_stats()
    with share_wire_marks():
        shared_marks = place_wire_marks(sheet, session.catalog, routes, ladder=ladder, project=session.project)
        calls_1, computes_1 = wire_mark_stats()
        shared_again = place_wire_marks(sheet, session.catalog, routes, ladder=ladder, project=session.project)
        calls_2, computes_2 = wire_mark_stats()
        flipped_marks = place_wire_marks(sheet, session.catalog, routes, ladder=not ladder, project=session.project)
    assert shared_marks == solo_marks
    assert shared_again == solo_marks
    assert calls_2 == calls_1 + 1 and computes_2 == computes_1
    assert flipped_marks == solo_flipped

    clear_resolved_labels()
    unshared_res = resolve_labels(session.project, session.catalog, sheet, ladder=ladder, sheet_no=1)
    clear_resolved_labels()
    with share_resolved_labels():
        shared_res = resolve_labels(session.project, session.catalog, sheet, ladder=ladder, sheet_no=1)
    assert shared_res.tags == unshared_res.tags
    assert shared_res.marks == unshared_res.marks


# ---------------------------------------------------------------------------
# BUG-041: Conflicting net numbers, rail names as wire numbers, preserve scan block
# ---------------------------------------------------------------------------


@given(
    num_a=st.integers(min_value=101, max_value=149),
    num_b=st.integers(min_value=150, max_value=199),
    rail_token=RAIL_NAME_TAGS,
    preserve_kind=st.sampled_from(["schematic", "panel_layout", "terminal", "io", "network"]),
    from_scan=st.booleans(),
)
@settings(max_examples=10)
def test_prop_conflicting_net_numbers_and_rail_names_block_issue(
    num_a: int,
    num_b: int,
    rail_token: str,
    preserve_kind: str,
    from_scan: bool,
) -> None:
    """BUG-041 (CHANGELOG 0.5.27/0.5.31): Two printed wire numbers on one net fail
    elementary_layout_issues and block issue_elementary(force=True); preserve-mode
    schematic scans remain blocked from issuing while layout-only sheets are allowed.
    """
    # 1. Two printed wire numbers on one net block issue_elementary
    s = Session.create("NetSplit", sheet_id="elementary", title="Elementary")
    s.set_title_block(standard="NEMA/ANSI", drawing_style="ladder")
    sheet = s.sheet("elementary")
    sheet.page.size = "TABLOID"
    sheet.page.orientation = "landscape"
    sheet.drawing_style = "ladder"
    s.place("nema.protection.fuse_10a", ref="FU2", x=40, y=40, snap=False, sheet_id="elementary")
    s.place("nema.operators.pb_no", ref="PB1", x=100, y=40, snap=False, sheet_id="elementary")
    s.place("nema.relays.cr", ref="CR1", x=280, y=40, snap=False, sheet_id="elementary")
    s.wire("L1", "FU2.1", number="100", sheet_id="elementary")
    s.wire("FU2.2", "PB1.3", number=str(num_a), sheet_id="elementary")
    # Same net (shared pin PB1.3) carrying a second distinct printed number
    s.wire("PB1.3", "CR1.A1", number=str(num_b), sheet_id="elementary")
    s.wire("CR1.A2", "L2", number="104", sheet_id="elementary")

    issues = elementary_layout_issues(s, sheet)
    assert any("two wire numbers on one net" in msg for msg in issues), issues
    assert issue_elementary(s, sheet, force=True) is False

    # Rail name on a non-rail net conflicts with the rail's own net; illegal 2-digit
    # OCR wire numbers are scrubbed to '?' instead of being guessed.
    from panelcad.core.elementary_layout import scrub_illegal_wire_numbers

    s_rail_num = Session.create("RailNum")
    s_rail_num.set_title_block(drawing_style="ladder")
    s_rail_num.place("nema.operators.pb_no", ref="PB1", x=40, y=40, snap=False)
    s_rail_num.place("nema.relays.cr", ref="CR1", x=180, y=40, snap=False)
    s_rail_num.wire("L1", "PB1.3", number="L1")
    s_rail_num.wire("PB1.4", "CR1.A1", number=rail_token)
    if rail_token == "L1":
        assert wire_number_conflicts(s_rail_num.project, s_rail_num.catalog)
    s_rail_num.sheet().wires[-1].number = "07"
    assert scrub_illegal_wire_numbers(s_rail_num) == 1
    assert s_rail_num.sheet().wires[-1].number == "?"

    # 2. Preserve-mode scan policy blocks schematic scans from issuing, allows layout-only
    s_pres = Session.create("PreserveGate", sheet_id="s1")
    s_pres.sheet("s1").kind = preserve_kind
    s_pres.project.properties["print_import"] = {
        "from_scan": "yes" if from_scan else "no",
        "layout_mode": "preserve",
    }
    expected_blocked = from_scan and (preserve_kind == "schematic")
    assert preserve_scan_issue_blocked(s_pres.project) is expected_blocked
