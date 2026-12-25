"""Property-based tests for IEC <-> NEMA conversion, YAML round-trips, BOM/quote, From-To, exports, revisions, and network/PLC I/O.

Covers BUG-052 through BUG-060 from bug_catalog.json.
"""

from __future__ import annotations

import csv
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import ezdxf
import pytest
import yaml
from hypothesis import given, settings, strategies as st

from panelcad.api.session import Session
from panelcad.convert import engine
from panelcad.convert.ai_assist import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    HARD_LAYOUT_FLAGS,
    ROLE_PREFIX_TABLE,
    RecordedJSONBackend,
    rank_layout_candidates,
    resolve_ambiguous_role,
    revert_reworded_notes,
    reword_sheet_notes,
    suggest_symbol_counterpart,
)
from panelcad.convert.flags import sheet_flags
from panelcad.convert.from_to_check import (
    SCORER_VERSION,
    ConnectionLost,
    RevertRefused,
    check_connections,
)
from panelcad.convert.netlist import same_netlist, sheet_edges
from panelcad.convert.plan import (
    ALL_REASON_CODES,
    ConversionChunk,
    ConversionDecision,
)
from panelcad.convert.standard_map import CONTACT_PIN_MAP_TABLE, ROLE_TAG_TABLE
from panelcad.convert.table import (
    convert_contact_number,
    convert_contact_pin_labels,
    convert_contact_terminals,
    convert_terminal_tag,
    rename_tag_by_role,
)
from panelcad.core.circuit_ladder import prepare_ladder_sheet
from panelcad.core.cutout import collect_features
from panelcad.core.ink import schematic_ink_rect
from panelcad.core.ladder import is_ladder_sheet, stamp_drawing_style
from panelcad.core.models import Component, Device, Enclosure, Project, Rail, Sheet, Wire
from panelcad.core.panel_wiring import (
    CUT_INCREMENT_IN,
    CUT_INCREMENT_MM,
    INCH_MM,
    WireByWireSchedule,
    _compute_cut_length,
    build_wire_by_wire_schedule,
    export_wire_by_wire_csv,
)
from panelcad.core.plc_tags import export_plc_tags, render_tags
from panelcad.core.revisions import bump_letters, next_rev_token
from panelcad.io.bom import (
    _norm_header,
    csv_header_is_bom,
    grouped_rows,
    instance_rows,
    read_bom_csv,
)
from panelcad.io.vendor_strip.xmlcheck import validate_phoenix_xml, validate_wago_xml
from panelcad.io.wire_markers import MARKER_COLUMNS, marker_rows
from panelcad.io.yaml_format import load_project
from panelcad.library.catalog import Library
from panelcad.library.panel import effective_footprint, is_layout_ready
from panelcad.library.parts import CatalogPart, write_parts_csv
from panelcad.library.ports import is_known_ip
from panelcad.quote.build import build_quote
from panelcad.render.dxf import DxfPainter
from panelcad.render.revision_report import write_compare_csv
from panelcad.render.svg import SvgPainter
from panelcad.render.titleblock import title_block_rect, working_rect
from tests.properties.strategies import (
    IEC_CONTACTS,
    IEC_LOADS,
    NON_FINITE_FLOATS,
)
from tests.test_convert_multipage import (
    build_multipage_conveyor_iec,
    build_multipage_duplex_pump_iec,
)


_CIRCUIT_KINDS = ("dol", "reversing", "star_delta", "soft_starter", "vfd", "plc_motor")
_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def _circuit_kwargs(kind: str) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"kind": kind, "control": "local"}
    if kind == "vfd":
        kwargs["drive"] = "generic_1k5"
    if kind == "star_delta":
        kwargs["timer_seconds"] = 8
    if kind == "plc_motor":
        kwargs["hp"] = 5
        kwargs["voltage"] = 480
    if kind == "soft_starter":
        kwargs["bypass"] = True
    return kwargs


# ---------------------------------------------------------------------------
# BUG-052: IEC <-> NEMA conversion net preservation, rollback, multipage
# ---------------------------------------------------------------------------


@settings(max_examples=2)
@given(
    kind=st.sampled_from(_CIRCUIT_KINDS),
    start=st.sampled_from(["NEMA/ANSI", "IEC"]),
    wire_mode=st.sampled_from(["line_ref", "keep"]),
)
def test_prop_iec_to_nema_conversion_preserves_all_from_to_nets_roundtrip(
    kind: str,
    start: str,
    wire_mode: str,
) -> None:
    """BUG-052 (04b0e18, 5fda7ce, 779c184, test_convert_from_to.py, test_convert_standard.py):
    Converting any standard circuit both ways preserves every From-To net with zero lost or merged nets.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create(f"ft-{start}-{kind}")
        if start == "IEC":
            session.set_title_block(standard="IEC")
        session.insert_circuit(standard=start, **_circuit_kwargs(kind))

        before_snap = Project.model_validate(session.project.model_dump(mode="json"))
        before_edges = sheet_edges(session.project)
        before_tags = sorted(c.id for sh in session.project.sheets for c in sh.components)

        target = "iec" if start == "NEMA/ANSI" else "nema"
        back = "nema" if target == "iec" else "iec"

        res = session.convert_standard(
            target,
            out=tmp_path / "mid.pcad.yaml",
            workspace=tmp_path / "mid.convert.json",
            wire_mode=wire_mode,
        )
        report = res["connection_check"]
        assert report["scorer"] == SCORER_VERSION
        assert report["ok"] is True, (report.get("missing"), report.get("extra"))
        assert report["missing"] == []
        assert report["extra"] == []
        assert report["nets_before"] == report["nets_after"] > 0

        direct_check = check_connections(
            before_snap,
            session.project,
            session.catalog,
            tag_map=res["tag_map"],
            pin_rewrites=res["pin_rewrites"],
            rail_map=res["rail_map"],
        )
        assert direct_check["ok"] is True
        assert same_netlist(
            before_edges,
            sheet_edges(session.project),
            tag_map=res["tag_map"],
            pin_rewrites=res["pin_rewrites"],
            rail_map=res["rail_map"],
        )

        # Round-trip back restores original netlist and component tags
        res_back = session.convert_standard(
            back,
            out=tmp_path / "back.pcad.yaml",
            workspace=tmp_path / "back.convert.json",
            wire_mode=wire_mode,
        )
        assert res_back["connection_check"]["ok"] is True
        assert sheet_edges(session.project) == before_edges
        after_tags = sorted(c.id for sh in session.project.sheets for c in sh.components)
        assert after_tags == before_tags


@settings(max_examples=3)
@given(
    rungs=st.lists(
        st.tuples(st.sampled_from(IEC_CONTACTS), st.sampled_from(IEC_LOADS)),
        min_size=1,
        max_size=3,
    )
)
def test_prop_custom_iec_ladder_conversion_preserves_nets(
    rungs: list[tuple[tuple[str, str, str], tuple[str, str, str]]],
) -> None:
    """BUG-052 (04b0e18, 5fda7ce, test_convert_from_to.py):
    Arbitrary parameterized IEC control schematics convert to NEMA and back with all From-To nets intact.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("PropIEC")
        session.set_title_block(standard="IEC")
        sheet = session.sheet()
        sheet.drawing_style = "iec"
        sheet.rail_hot = "L+"
        sheet.rail_return = "0V"
        for idx, (contact, load) in enumerate(rungs):
            x = 60.0 + idx * 70.0
            c_lib, c_in, c_out = contact
            l_lib, l_in, l_out = load
            c_ref = f"-S{idx + 1}"
            l_ref = f"-H{idx + 1}" if "pilot" in l_lib else f"-K{idx + 1}"
            session.place(c_lib, ref=c_ref, x=x, y=55.0, rotation=90)
            session.place(l_lib, ref=l_ref, x=x, y=130.0, rotation=90)
            session.wire("L+", f"{c_ref}.{c_in}", net="L+", number="L+")
            session.wire(f"{c_ref}.{c_out}", f"{l_ref}.{l_in}", net=f"W{idx + 1}", number=str(idx + 1))
            session.wire(f"{l_ref}.{l_out}", "0V", net="0V", number="0V")

        before_edges = sheet_edges(session.project)
        res = session.convert_standard(
            "nema",
            out=tmp_path / "out.pcad.yaml",
            workspace=tmp_path / "ws.convert.json",
        )
        assert res["connection_check"]["ok"] is True
        assert res["connection_check"]["nets_before"] == res["connection_check"]["nets_after"] > 0
        assert same_netlist(
            before_edges,
            sheet_edges(session.project),
            tag_map=res["tag_map"],
            pin_rewrites=res["pin_rewrites"],
            rail_map=res["rail_map"],
        )


@settings(max_examples=3)
@given(extra_rungs=st.integers(min_value=0, max_value=3), include_power=st.booleans())
def test_prop_multipage_consolidation_preserves_sheets_nets_and_power_column(
    extra_rungs: int,
    include_power: bool,
) -> None:
    """BUG-052 (ebb311f, test_convert_multipage.py):
    Multi-page IEC control sheets consolidate into NEMA ladder sheets (max 6 rungs/sheet) while keeping
    every From-To net, keeping 3-phase power sheets off the right rail, and restoring pages on round-trip.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        if extra_rungs == 0:
            session = build_multipage_conveyor_iec(include_power_sheet=include_power)
            expected_iec_sheets = 4 if include_power else 3
            expected_nema_sheets = 2 if include_power else 1
        else:
            session = build_multipage_duplex_pump_iec()
            s4 = session.project.sheets[3]
            session.set_active_sheet(s4.id)
            for idx in range(extra_rungs):
                x = 145.0 + idx * 70.0
                aux = session.place("iec.contactors.aux_no", ref=f"KM1-{23 + idx * 10}", x=x, y=90.0, rotation=90)
                aux.properties["parent"] = "KM1"
                aux.properties["terminals"] = f"{23 + idx * 10}-{24 + idx * 10}"
                aux.properties["pin_labels"] = {"13": str(23 + idx * 10), "14": str(24 + idx * 10)}
                lamp = session.place("iec.operators.pilot_light", ref=f"P{2 + idx}", x=x, y=160.0, rotation=90)
                session.wire("OP6.A", f"{aux.id}.13", net="LAG_CALL")
                session.wire(f"{aux.id}.14", f"{lamp.id}.X1", net=f"N_EXTRA_{idx}")
                session.wire(f"{lamp.id}.X2", "0V", net="0V")
            expected_iec_sheets = 4
            total_rungs = 6 + extra_rungs
            expected_nema_sheets = (total_rungs + 5) // 6

        before_snap = session.project.model_copy(deep=True)
        res = session.convert_standard(
            "nema",
            out=tmp_path / "mp-nema.pcad.yaml",
            workspace=tmp_path / "mp-nema.convert.json",
        )
        assert res["connection_check"]["ok"] is True
        assert res["connection_check"]["nets_before"] == res["connection_check"]["nets_after"] > 0
        assert len(session.project.sheets) == expected_nema_sheets
        for sh in session.project.sheets:
            assert sheet_flags(session, sh.id) == []

        if extra_rungs == 0 and include_power:
            pwr = session.sheet("main")
            assert not is_ladder_sheet(pwr, session.project)
            for comp in pwr.components:
                assert 85.0 <= float(comp.x) <= 125.0

        back = session.convert_standard(
            "iec",
            out=tmp_path / "mp-iec.pcad.yaml",
            workspace=tmp_path / "mp-iec.convert.json",
        )
        assert back["connection_check"]["ok"] is True
        assert len(session.project.sheets) == expected_iec_sheets
        for s_before, s_after in zip(before_snap.sheets, session.project.sheets):
            assert s_after.id == s_before.id
            assert {c.id: c.library_id for c in s_after.components} == {
                c.id: c.library_id for c in s_before.components
            }


@settings(max_examples=2)
@given(kind=st.sampled_from(["dol", "reversing"]))
def test_prop_conversion_rollback_on_connection_lost_and_revert_refused(kind: str) -> None:
    """BUG-052 (04b0e18, test_convert_from_to.py):
    ConnectionLost rolls back stepped conversion without saving; RevertRefused leaves converted drawing and file intact.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create(f"rollback-{kind}")
        session.insert_circuit(standard="NEMA/ANSI", **_circuit_kwargs(kind))
        before_dump = session.project.model_dump(mode="json")

        out_lost = tmp_path / "lost.pcad.yaml"
        ws_lost = tmp_path / "lost.convert.json"
        plan = engine.conversion_plan(session, "iec", out=out_lost, workspace=ws_lost)

        real_execute = engine._execute

        def drop_wire_last(session_: Any, ws: dict[str, Any], chunk: dict[str, Any]) -> None:
            real_execute(session_, ws, chunk)
            if chunk is ws["chunks"][-1]:
                for sh in session_.project.sheets:
                    if sh.wires:
                        sh.wires.pop()
                        break

        engine._execute = drop_wire_last
        try:
            with pytest.raises(ConnectionLost):
                for _ in range(50):
                    session.convert_standard_next(plan["workspace"])
            assert not out_lost.exists()
            assert session.project.model_dump(mode="json") == before_dump
        finally:
            engine._execute = real_execute

        # Now run a valid conversion and verify RevertRefused keeps converted state & output bytes intact
        out_ok = tmp_path / "ok.pcad.yaml"
        ws_ok = tmp_path / "ok.convert.json"
        res = session.convert_standard("iec", out=out_ok, workspace=ws_ok)
        assert out_ok.exists() and res["connection_check"]["ok"]
        converted_dump = session.project.model_dump(mode="json")
        out_bytes = out_ok.read_bytes()
        ws_text = ws_ok.read_text(encoding="utf-8")
        target_chunk = res["chunks"][-1]["id"]

        real_rebuild = engine._rebuild

        def break_on_rebuild(session_: Any, ws: dict[str, Any]) -> None:
            real_rebuild(session_, ws)
            for sh in session_.project.sheets:
                if sh.wires:
                    sh.wires.pop()
                    break

        engine._rebuild = break_on_rebuild
        try:
            with pytest.raises(RevertRefused):
                session.convert_standard_revert(target_chunk, ws_ok)
            assert session.project.model_dump(mode="json") == converted_dump
            assert out_ok.read_bytes() == out_bytes
            assert ws_ok.read_text(encoding="utf-8") == ws_text
        finally:
            engine._rebuild = real_rebuild


# ---------------------------------------------------------------------------
# BUG-053: Role-tag renaming, pin mapping, terminal tags, Y clamp, power guard, rail guess
# ---------------------------------------------------------------------------


@given(
    row=st.sampled_from(ROLE_TAG_TABLE),
    num=st.integers(min_value=1, max_value=99),
    aspect=st.sampled_from(["", "-", "=A1+P1-"]),
)
def test_prop_role_tag_renaming_preserves_index_both_ways(
    row: dict[str, Any],
    num: int,
    aspect: str,
) -> None:
    """BUG-053 (5fda7ce, 779c184, test_convert_standard.py):
    ROLE_TAG_TABLE renames tags between IEC and NEMA prefixes while preserving tag numbers.
    """
    role = str(row["role"])
    iec_pfx = str(row["iec_prefix"])
    nema_pfx = str(row["nema_prefix"])
    iec_tag = f"{aspect}{iec_pfx}{num}"
    nema_tag = f"{nema_pfx}{num}"

    renamed_to_nema = rename_tag_by_role(iec_tag, "nema", role=role)
    assert renamed_to_nema == nema_tag

    renamed_to_iec = rename_tag_by_role(nema_tag, "iec", role=role)
    assert renamed_to_iec == f"{iec_pfx}{num}"


@given(
    strip_num=st.integers(min_value=1, max_value=20),
    pin=st.integers(min_value=1, max_value=40),
    prefix_opt=st.sampled_from(["-", "", "=A1+P1-"]),
)
def test_prop_terminal_tag_roundtrip_iec_nema(
    strip_num: int,
    pin: int,
    prefix_opt: str,
) -> None:
    """BUG-053 (5fda7ce, test_convert_standard.py):
    Terminal designation converts cleanly between -X<strip>:<pin> and TB<strip>-<pin>.
    """
    iec_raw = f"{prefix_opt}X{strip_num}:{pin}"
    nema = convert_terminal_tag(iec_raw, "nema")
    assert nema == f"TB{strip_num}-{pin}"
    back = convert_terminal_tag(nema, "iec")
    assert back == f"X{strip_num}:{pin}"


@given(row=st.sampled_from(CONTACT_PIN_MAP_TABLE))
def test_prop_contact_pin_map_iec_nema_bijection(row: dict[str, Any]) -> None:
    """BUG-053 (5fda7ce, 779c184, test_convert_standard.py):
    IEC contact pin pairs (13/14->3/4, 11/12->1/2, 15/16->1/2, 15/18->3/4, OL 95/96 & 97/98)
    and pin labels map accurately between IEC and NEMA.
    """
    iec_terms = str(row["iec_terminals"])
    nema_terms = str(row["nema_terminals"])
    state = str(row["state"])
    delayed = str(row.get("delayed") or "")
    slot = int(row.get("slot") or 1)

    assert convert_contact_terminals(iec_terms, "nema", state=state, delayed=delayed) == nema_terms
    assert convert_contact_terminals(
        nema_terms, "iec", state=state, delayed=delayed, kind=str(row["kind"]), slot=slot
    ) == iec_terms
    iec_pins = [str(p) for p in row["iec_pins"]]
    nema_pins = [str(p) for p in row["nema_pins"]]
    p_nema_to_iec = {str(k): str(v) for k, v in row["pins_nema_to_iec"].items()}
    p_iec_to_nema = {str(k): str(v) for k, v in row["pins_iec_to_nema"].items()}

    for i_pin, n_pin in zip(iec_pins, nema_pins):
        assert convert_contact_number(i_pin, "nema", state=state, delayed=delayed) == p_iec_to_nema[i_pin]
        if row["kind"] != "operator_nc":
            assert convert_contact_number(n_pin, "iec", state=state, delayed=delayed, slot=slot) == p_nema_to_iec[n_pin]

    if row["id"] in ("overload_nc", "overload_no"):
        sym_in, sym_out = iec_pins[0], iec_pins[1]
        pin_map = {sym_in: nema_pins[0], sym_out: nema_pins[1]}
    elif row["kind"] == "operator_nc":
        sym_in, sym_out = "11", "12"
        pin_map = {}
    elif state == "NC":
        sym_in, sym_out = "21", "22"
        pin_map = {}
    else:
        sym_in, sym_out = "13", "14"
        pin_map = {}

    converted_labels = convert_contact_pin_labels(
        {sym_in: iec_pins[0], sym_out: iec_pins[1]},
        pin_map,
        "nema",
        state=state,
        delayed=delayed,
    )
    assert converted_labels == {nema_pins[0]: nema_pins[0], nema_pins[1]: nema_pins[1]}


@settings(max_examples=3)
@given(
    control_voltage=st.sampled_from([120, 230]),
    rail_hint=st.sampled_from([24, 120, 240]),
)
def test_prop_conversion_y_clamp_ac_power_guard_and_rail_guess_isolation(
    control_voltage: int,
    rail_hint: int,
) -> None:
    """BUG-053 (779c184, test_convert_standard.py):
    1. Converted control sheets clamp components inside working_rect and above title_block_rect.
    2. AC control sheets (120V/230V) stay on X1/X2 and never merge with supply phase L1/L2/L3/N.
    3. A rail_voltage_hint (rail guess) picks rail names without polluting stated control_voltage.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        # 1 & 2: AC control stays on X1/X2 and off supply phase
        session = Session.create("ac-guard")
        session.set_title_block(standard="IEC")
        built = session.insert_circuit(
            kind="plc_motor",
            control="local",
            standard="IEC",
            hp=5,
            voltage=400,
            control_voltage=control_voltage,
        )
        session.convert_standard(
            "nema",
            out=tmp_path / "ac-nema.pcad.yaml",
            workspace=tmp_path / "ac-nema.convert.json",
        )
        ctrl = session.sheet(built["control_sheet"])
        io = session.sheet(built["io_sheet"])
        assert (ctrl.rail_hot, ctrl.rail_return) == ("X1", "X2")
        assert (io.rail_hot, io.rail_return) == ("X1", "X2")
        for sh in (ctrl, io):
            for wire in sh.wires:
                for val in (wire.frm, wire.to, wire.net, wire.number):
                    assert str(val or "") not in {"L1", "L2", "L3", "N"}

        # Title-block Y clamp check on converted control sheet
        _wx, wy, _ww, _wh = working_rect(ctrl)
        _tx, ty, _tw, _th = title_block_rect(ctrl)
        for comp in ctrl.components:
            dev = session.catalog.get(comp.library_id)
            ink = schematic_ink_rect(dev, comp.x, comp.y, comp.id, component=comp)
            assert ink[1] >= wy
            assert ink[3] <= ty - 2.0

        # 3: Rail guess is never stored as stated control_voltage
        guess_sess = Session.create("rail-guess")
        hot, ret = prepare_ladder_sheet(guess_sess, "main", {"rail_voltage_hint": rail_hint})
        expected_pair = ("X1", "X2") if rail_hint >= 100 else ("24V", "0V")
        assert (hot, ret) == expected_pair
        assert guess_sess.sheet("main").control_voltage is None
        assert guess_sess.project.control_voltage is None


# ---------------------------------------------------------------------------
# BUG-054: ConversionDecision reason codes & AI advisor validation gates
# ---------------------------------------------------------------------------


@given(
    reason_code=st.sampled_from(sorted(ALL_REASON_CODES)),
    comp_id=st.sampled_from(["K1", "S1", "M1", "U99"]),
    sheet_id=st.sampled_from(["main", "s1", "control"]),
    needs_review=st.booleans(),
    conf=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_prop_conversion_decisions_roundtrip_all_reason_codes(
    reason_code: str,
    comp_id: str,
    sheet_id: str,
    needs_review: bool,
    conf: float,
) -> None:
    """BUG-054 (a115aac, test_convert_decisions.py):
    All ConversionDecision reason codes round-trip cleanly through dict/chunk/plan serialization.
    """
    dec = ConversionDecision(
        reason_code=reason_code,
        component_id=comp_id,
        sheet_id=sheet_id,
        before={"library_id": "iec.relays.cr"},
        after={"library_id": "nema.relays.cr"},
        needs_review=needs_review,
        message=f"Decision for {comp_id}",
        chunk_id=f"{sheet_id}:symbols",
        confidence=conf,
    )
    rt = ConversionDecision.from_dict(dec.to_dict())
    assert rt.reason_code in ALL_REASON_CODES
    assert rt.reason_code == reason_code
    assert rt.component_id == comp_id
    assert rt.sheet_id == sheet_id
    assert rt.needs_review == needs_review
    assert rt.accepted == (not needs_review)
    assert rt.confidence == pytest.approx(conf)

    chunk = ConversionChunk(id=f"{sheet_id}:symbols", kind="symbols", sheet=sheet_id, decisions=[rt])
    chunk_rt = ConversionChunk.from_dict(chunk.to_dict())
    assert chunk_rt.reason_codes == [reason_code]
    assert chunk_rt.needs_review == needs_review


@given(
    role_and_tag=st.sampled_from(
        [
            ("control_relay", "K1"),
            ("contactor", "K1"),
            ("circuit_breaker", "Q1"),
            ("disconnect_switch", "Q1"),
            ("fuse", "F1"),
            ("overload_relay", "F1"),
        ]
    ),
    conf=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    bad_role=st.sampled_from(["invented_role", "hallucinated_device", "magic_box"]),
    hard_flag=st.sampled_from(sorted(HARD_LAYOUT_FLAGS)),
)
def test_prop_ai_assist_validates_roles_symbols_and_hard_layout_flags(
    role_and_tag: tuple[str, str],
    conf: float,
    bad_role: str,
    hard_flag: str,
) -> None:
    """BUG-054 (f3da9b4, test_convert_ai_assist.py):
    AI advisor enforces ROLE_PREFIX_TABLE, confidence threshold, wired-pin coverage, and HARD_LAYOUT_FLAGS.
    """
    role, src_tag = role_and_tag
    _iec_pfx, nema_pfx = ROLE_PREFIX_TABLE[role]
    backend = RecordedJSONBackend(
        {
            "roles": {
                src_tag: {
                    "role": role,
                    "prefix": nema_pfx,
                    "confidence": conf,
                    "reason": "Role inference",
                },
                "K_BAD": {
                    "role": bad_role,
                    "prefix": "ZZ",
                    "confidence": 0.99,
                    "reason": "Hallucinated",
                },
            }
        }
    )
    res_valid = resolve_ambiguous_role(src_tag, target="nema", library_id="iec.relays.cr", backend=backend)
    assert res_valid.valid is True
    assert res_valid.decision.proposal["prefix"] == nema_pfx
    expected_accept = conf >= DEFAULT_CONFIDENCE_THRESHOLD
    assert res_valid.accepted is expected_accept
    assert res_valid.needs_review is (not expected_accept)
    if expected_accept:
        assert res_valid.prefix == nema_pfx

    res_bad = resolve_ambiguous_role("K_BAD", target="nema", library_id="iec.relays.cr", backend=backend)
    assert res_bad.valid is False
    assert res_bad.accepted is False
    assert res_bad.needs_review is True

    # Symbol counterpart gate: non-existent symbol or missing wired pin is always rejected
    catalog = Library.load_builtin()
    sym_backend = RecordedJSONBackend(
        {
            "symbols": {
                "iec.custom.fake": {
                    "suggested_library_id": "nema.relays.nonexistent_xyz",
                    "pin_map": {"A1": "A1", "A2": "A2"},
                    "confidence": 0.99,
                    "reason": "Bad lib",
                },
                "iec.custom.coil": {
                    "suggested_library_id": "nema.relays.cr",
                    "pin_map": {"A1": "A1", "A2": "A2"},
                    "confidence": 0.95,
                    "reason": "Valid 2-pin coil",
                },
            }
        }
    )
    bad_sym = suggest_symbol_counterpart(
        "K1", "iec.custom.fake", target="nema", wired_pins=["A1", "A2"], catalog=catalog, backend=sym_backend
    )
    assert bad_sym.valid is False and bad_sym.accepted is False and bad_sym.needs_review is True

    missing_pin = suggest_symbol_counterpart(
        "K1", "iec.custom.coil", target="nema", wired_pins=["A1", "A2", "98"], catalog=catalog, backend=sym_backend
    )
    assert missing_pin.valid is False and missing_pin.accepted is False and missing_pin.needs_review is True

    # Layout candidate ranking disqualifies any candidate with a HARD_LAYOUT_FLAG even if AI picks it at 0.99
    sess = Session.create("rank-gate")
    candidates = [
        {"id": "bad_cand", "flags": [hard_flag], "rungs": 10},
        {"id": "clean_cand", "flags": [], "rungs": 5},
    ]
    rank_backend = RecordedJSONBackend(
        {"layouts": {"main": {"chosen_id": "bad_cand", "confidence": 0.99, "reason": "Prefer bad"}}}
    )
    ranked = rank_layout_candidates(sess, "main", candidates, backend=rank_backend)
    assert "bad_cand" in ranked.disqualified_ids
    assert ranked.chosen_id == "clean_cand"
    assert ranked.accepted is False


@settings(max_examples=4)
@given(
    german_note=st.sampled_from(["Not-Halt Kreis prüfen", "Steuerspannung 24VDC", "Schütz und Klemmenleiste"]),
)
def test_prop_rules_only_parity_and_note_reword_revert(german_note: str) -> None:
    """BUG-054 (f3da9b4, test_convert_ai_assist.py):
    rules_only mode matches default conversion deterministically, and reword_sheet_notes + revert restores text.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        s1 = Session.create("parity")
        s1.set_title_block(standard="IEC")
        s1.place("iec.operators.estop", "S1", x=60, y=60)
        s1.place("iec.contactors.coil", "K1", x=140, y=60)
        s1.wire("S1.12", "K1.A1", net="W1", number="101")
        s1.sheet("main").title = german_note
        s2 = Session(Project.model_validate(s1.project.model_dump(mode="json")))

        res_rules = s1.convert_standard(
            "nema", out=tmp_path / "r.pcad.yaml", workspace=tmp_path / "r.convert.json", mode="rules_only"
        )
        res_def = s2.convert_standard(
            "nema", out=tmp_path / "d.pcad.yaml", workspace=tmp_path / "d.convert.json"
        )
        assert res_rules["decisions"] == res_def["decisions"]
        assert res_rules["tag_map"] == res_def["tag_map"]
        assert res_rules["pin_rewrites"] == res_def["pin_rewrites"]

        # Note reword and revert on an IEC project
        s_note = Session.create("reword")
        s_note.set_title_block(standard="IEC")
        s_note.sheet("main").title = german_note
        s_note.sheet("main").description = "Schütz nach IEC 60204-1"
        decs = reword_sheet_notes(s_note.project, target="nema", sheets=["main"], backend=RecordedJSONBackend({}))
        assert decs
        assert s_note.sheet("main").title != german_note
        revert_reworded_notes(s_note.project, sheets=["main"])
        assert s_note.sheet("main").title == german_note
        assert s_note.sheet("main").description == "Schütz nach IEC 60204-1"


# ---------------------------------------------------------------------------
# BUG-055: YAML roundtrip preserves freeform style and sanitizes non-finite control_voltage
# ---------------------------------------------------------------------------


@settings(max_examples=6)
@given(
    project_style=st.sampled_from(["", "ladder", "schematic", "freeform"]),
    sheet_style=st.sampled_from(["ladder", "iec", "freeform", "schematic"]),
)
def test_prop_yaml_roundtrip_preserves_sheet_drawing_style(
    project_style: str,
    sheet_style: str,
) -> None:
    """BUG-055 (0265e1e, test_sheet_style_roundtrip.py):
    An explicit sheet drawing_style (ladder/iec/freeform) survives YAML save/reload and stamp_drawing_style
    regardless of project title_block.drawing_style; 'schematic' survives when project_style is blank.
    """
    if project_style and sheet_style == "schematic":
        # 'schematic' is the legacy follower style, not in SHEET_OWN_STYLES; skip follower combination.
        sheet_style = "freeform"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "style.pcad.yaml"
        s = Session.create("style-rt", sheet_id="main")
        s.project.title_block.drawing_style = project_style  # type: ignore[assignment]
        s.add_sheet("styled", title="Styled", kind="schematic")
        styled = s.sheet("styled")
        styled.drawing_style = sheet_style  # type: ignore[assignment]
        s.place("iec.operators.pb_no", ref="S1", x=40, y=40, sheet_id="styled")
        s.save(path)

        for _ in range(2):
            loaded = Session.open(path)
            assert loaded.sheet("styled").drawing_style == sheet_style
            stamp_drawing_style(loaded.project)
            assert loaded.sheet("styled").drawing_style == sheet_style
            if project_style:
                assert loaded.sheet("main").drawing_style == project_style
            loaded.save(path)
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            by_id = {str(item["id"]): str(item.get("drawing_style") or "") for item in raw["sheets"]}
            assert by_id["styled"] == sheet_style


@given(bad_val=NON_FINITE_FLOATS)
def test_prop_nonfinite_control_voltage_sanitized_on_load_and_roundtrip(bad_val: Any) -> None:
    """BUG-055 (CHANGELOG 0.5.7, models.py):
    .nan / .inf / -inf / string non-finite control_voltage reopens as None (never non-empty).
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "nonfinite.pcad.yaml"
        yaml_token = str(bad_val)
        if yaml_token.lower() in {"nan", ".nan"}:
            yaml_lit = ".nan"
        elif yaml_token.lower() in {"inf", ".inf"}:
            yaml_lit = ".inf"
        else:
            yaml_lit = "-.inf"

        if bad_val not in {".nan", ".inf", "-.inf"}:
            raw = {
                "format": "panelcad",
                "version": "0.1",
                "name": "nonfinite",
                "control_voltage": bad_val,
                "sheets": [
                    {
                        "id": "main",
                        "title": "Main",
                        "kind": "schematic",
                        "control_voltage": bad_val,
                    }
                ],
            }
            proj = Project.model_validate(raw)
            assert proj.control_voltage is None
            assert proj.sheets[0].control_voltage is None
        path.write_text(
            f"format: panelcad\nversion: '0.1'\nname: nonfinite\n"
            f"control_voltage: {yaml_lit}\n"
            f"sheets:\n  - id: main\n    title: Main\n    kind: schematic\n"
            f"    control_voltage: {yaml_lit}\n",
            encoding="utf-8",
        )
        reloaded = load_project(path)
        assert reloaded.control_voltage is None
        assert reloaded.sheets[0].control_voltage is None


@settings(max_examples=5)
@given(voltage=st.sampled_from([24.0, 48.0, 120.0, 230.0, 240.0]))
def test_prop_finite_positive_control_voltage_roundtrips(voltage: float) -> None:
    """BUG-055: Valid finite positive control_voltage round-trips intact through YAML."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "finite.pcad.yaml"
        s = Session.create("finite-v")
        s.set_control_voltage(voltage)
        s.save(path)
        loaded = Session.open(path)
        assert loaded.project.control_voltage == pytest.approx(voltage)
        assert loaded.sheet("main").control_voltage == pytest.approx(voltage)


# ---------------------------------------------------------------------------
# BUG-056: needs-info / INFO NEEDED / bom:no exclusion, flat BOM dedup, vendor CSV aliases
# ---------------------------------------------------------------------------


@settings(max_examples=8)
@given(
    n_real=st.integers(min_value=1, max_value=3),
    dup_on_second_sheet=st.booleans(),
    n_needs_info=st.integers(min_value=1, max_value=3),
    include_bom_no=st.booleans(),
)
def test_prop_needs_info_excluded_from_bom_quote_cutouts_and_flat_dedup(
    n_real: int,
    dup_on_second_sheet: bool,
    n_needs_info: int,
    include_bom_no: bool,
) -> None:
    """BUG-056 (test_needs_info_bom.py, test_bugs_d.py, test_vendor_bom_csv.py):
    needs-info / INFO NEEDED / bom:no parts stay off counted BOM, quote totals, and cutouts,
    never receive invented mm, and flat BOM counts each physical ref once across sheets.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("bom-excl")
        session.add_sheet("s2", kind="schematic")

        real_libs = ["iec.breakers.mcb_1p_16a", "iec.contactors.coil", "iec.operators.pilot_light"]
        real_refs: list[str] = []
        for idx in range(n_real):
            ref = f"Q{idx + 1}"
            real_refs.append(ref)
            session.place(real_libs[idx % len(real_libs)], ref=ref, x=20.0 + idx * 40.0, y=30.0, sheet_id="main")
            if dup_on_second_sheet:
                # Same physical ref drawn on a second sheet must NOT be double-counted in flat BOM
                session.place(real_libs[idx % len(real_libs)], ref=ref, x=20.0 + idx * 40.0, y=30.0, sheet_id="s2")

        before_quote = build_quote(session.project, session.catalog, session.parts)

        ni_refs: list[str] = []
        for idx in range(n_needs_info):
            ref = f"U{idx + 1}"
            ni_refs.append(ref)
            if idx % 3 == 0:
                session.place(
                    "reconstruct.needs_info",
                    ref=ref,
                    x=20.0 + idx * 30.0,
                    y=90.0,
                    sheet_id="main",
                    allow_needs_info=True,
                    properties={"description": "INFO NEEDED", "part_number": f"NI-{idx}", "reconstruct_needs_info": True},
                )
            elif idx % 3 == 1:
                lib_id = f"local.job{idx}.needs_info"
                session.catalog.devices[lib_id] = Device(
                    library_id=lib_id, id="needs_info", name="Unknown", category="switching.relay"
                )
                session.place(lib_id, ref=ref, x=20.0 + idx * 30.0, y=90.0, sheet_id="main", allow_needs_info=True, properties={"part_number": f"NI-{idx}"})
            else:
                lib_id = f"local.marker_{idx}"
                session.catalog.devices[lib_id] = Device(
                    library_id=lib_id, id=f"mk_{idx}", name="INFO NEEDED", category="switching.relay"
                )
                session.place(lib_id, ref=ref, x=20.0 + idx * 30.0, y=90.0, sheet_id="main", allow_needs_info=True, properties={"part_number": f"NI-{idx}"})

        if include_bom_no:
            session.catalog.devices["local.note_only"] = Device(
                library_id="local.note_only",
                id="note_only",
                name="Job Note",
                category="connection.notes",
                properties={"bom": False},
            )
            session.place("local.note_only", ref="N_OFF", x=20.0, y=140.0, sheet_id="main", allow_needs_info=True)

        flat = instance_rows(session.project, session.catalog)
        grouped = grouped_rows(session.project, session.catalog)
        flat_refs = [r["ref"] for r in flat]

        # Flat BOM counts every physical ref at most once
        assert len(flat_refs) == len(set(flat_refs))
        assert set(flat_refs) == set(real_refs)
        assert sum(int(r["qty"]) for r in flat) == sum(int(r["qty"]) for r in grouped) == n_real
        for bad_ref in ni_refs + (["N_OFF"] if include_bom_no else []):
            assert bad_ref not in flat_refs

        # Zero-footprint invariant for every needs-info component
        for ref in ni_refs:
            comp = session.sheet("main").component(ref)
            dev = session.catalog.get(comp.library_id)
            fp = effective_footprint(dev, comp)
            assert (fp.width_mm, fp.height_mm, fp.depth_mm) == (0.0, 0.0, 0.0)
            assert is_layout_ready(dev, comp) is False

        # Cutouts exclude needs-info refs
        cutout_refs = {item.ref for rows in collect_features(session.project, session.catalog).values() for item in rows}
        assert cutout_refs.isdisjoint(set(ni_refs))

        # Quote totals exclude needs-info cost/sell and count them separately
        after_quote = build_quote(session.project, session.catalog, session.parts)
        assert [r for r in after_quote["parts"] if r.get("needs_info")] == []
        assert after_quote["needs_info"] == n_needs_info
        assert after_quote["totals"]["parts_cost"] == before_quote["totals"]["parts_cost"]
        assert after_quote["totals"]["parts_sell"] == before_quote["totals"]["parts_sell"]
        assert after_quote["totals"]["total"] == before_quote["totals"]["total"]
        assert after_quote["lines"] == before_quote["lines"]

        # Exported BOM CSV round-trips without inventing new needs-info parts
        bom_csv = tmp_path / "bom.csv"
        session.export_bom(bom_csv, grouped=False)
        csv_rows = read_bom_csv(bom_csv)
        counted = [r for r in csv_rows if str(r.get("counted") or "").lower() == "yes"]
        assert sum(int(float(r["qty"] or 0)) for r in counted) == n_real
        reimport = session.import_bom(bom_csv)
        assert reimport["created"] == []


@given(
    title_lines=st.lists(
        st.sampled_from(["Acme Control Panel", "Vendor Parts List - Rev 2", "Generated 2026-10-01"]),
        min_size=0,
        max_size=3,
    ),
    part_hdr=st.sampled_from(["Part #", "part", "Item Number", "Model", "Manufacturer Part Number"]),
    mfr_hdr=st.sampled_from(["Brand", "Make", "Mfr."]),
    qty_hdr=st.sampled_from(["Count", "Quantity Required", "Qty Req."]),
)
def test_prop_vendor_bom_csv_title_lines_and_header_aliases(
    title_lines: list[str],
    part_hdr: str,
    mfr_hdr: str,
    qty_hdr: str,
) -> None:
    """BUG-056 (test_vendor_bom_csv.py):
    Vendor BOM CSVs with 0..3 title lines above the header and aliased headers parse cleanly.
    """
    assert _norm_header(part_hdr) == "part_number"
    assert _norm_header(mfr_hdr) == "manufacturer"
    assert _norm_header(qty_hdr) == "qty"
    assert csv_header_is_bom([part_hdr, mfr_hdr, qty_hdr, "Description"]) is True

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "vendor.csv"
        body = "\n".join(
            [
                *title_lines,
                f"{part_hdr},{mfr_hdr},{qty_hdr},Description",
                "IV3-500CA,Keyence,2,Vision sensor head",
            ]
        ) + "\n"
        path.write_text(body, encoding="utf-8")
        rows = read_bom_csv(path)
        assert len(rows) == 1
        assert rows[0]["part_number"] == "IV3-500CA"
        assert rows[0]["manufacturer"] == "Keyence"
        assert rows[0]["qty"] == "2"


# ---------------------------------------------------------------------------
# BUG-057: From-To inheritance chain, TBD gauge, WireByWireSchedule cut length
# ---------------------------------------------------------------------------


@given(
    wire_gauge=st.sampled_from(["", "14 AWG"]),
    wire_color=st.sampled_from(["", "OG"]),
    wire_type=st.sampled_from(["", "THHN"]),
    net_size=st.sampled_from(["", "16"]),
    net_color=st.sampled_from(["", "RD"]),
    class_size=st.sampled_from(["", "12"]),
    star_size=st.sampled_from(["", "18"]),
    is_power=st.booleans(),
)
def test_prop_from_to_inheritance_chain_and_tbd_gauge(
    wire_gauge: str,
    wire_color: str,
    wire_type: str,
    net_size: str,
    net_color: str,
    class_size: str,
    star_size: str,
    is_power: bool,
) -> None:
    """BUG-057 (test_from_to.py, from_to.py):
    From-To spec inheritance follows wire -> exact net -> control/power class -> * -> fallback,
    and an unspecified gauge always reports 'TBD' (never inventing a default size).
    """
    session = Session.create("inheritance")
    if is_power:
        session.place("iec.contactors.ac3_9a", ref="K1", x=20, y=20)
        session.place("iec.loads.motor_3ph", ref="M1", x=120, y=20)
        net_name = "T1"
        cls_name = "power"
        builtin_color = "BK"
        session.wire("K1.T1", "M1.U1", net=net_name, gauge=wire_gauge, color=wire_color, wire_type=wire_type)
    else:
        session.place("iec.contactors.coil", ref="K1", x=20, y=20)
        session.place("iec.operators.pilot_light", ref="H1", x=120, y=20)
        net_name = "RUN"
        cls_name = "control"
        builtin_color = "TBD"
        session.wire("K1.A2", "H1.X1", net=net_name, gauge=wire_gauge, color=wire_color, wire_type=wire_type)

    if net_size or net_color:
        session.set_net_wire_spec(net_name, size=net_size, color=net_color)
    if class_size:
        session.set_net_wire_spec(cls_name, size=class_size)
    if star_size:
        session.set_net_wire_spec("*", size=star_size)

    rows = session.from_to_rows()
    assert len(rows) == 1
    row = rows[0]

    expected_size = (
        wire_gauge.replace(" AWG", "").strip()
        or net_size
        or class_size
        or star_size
        or "TBD"
    )
    expected_color = wire_color or net_color or builtin_color
    expected_type = wire_type or "MTW"

    assert row["size"] == expected_size
    assert row["color"] == expected_color
    assert row["type"] == expected_type


@given(
    seg1=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    seg2=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    extra_seg=st.floats(min_value=5.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    draw_scale=st.sampled_from([0.25, 0.5, 1.0]),
    z_from=st.floats(min_value=5.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    z_to=st.floats(min_value=5.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    extra_z=st.floats(min_value=1.0, max_value=30.0, allow_nan=False, allow_infinity=False),
)
def test_prop_cut_length_rounding_and_monotonicity(
    seg1: float,
    seg2: float,
    extra_seg: float,
    draw_scale: float,
    z_from: float,
    z_to: float,
    extra_z: float,
) -> None:
    """BUG-057 (panel_wiring.py, test_panel_wire_routing.py):
    _compute_cut_length rounds up to 10mm / 0.5in increments and is strictly monotone wrt path length and Z drops.
    """
    pts_base = [(0.0, 0.0), (seg1, 0.0), (seg1, seg2)]
    pts_longer = [(0.0, 0.0), (seg1, 0.0), (seg1, seg2 + extra_seg)]

    path_b, raw_b, cut_mm_b, cut_in_b = _compute_cut_length(pts_base, draw_scale, z_from, z_to)
    _path_l, raw_l, cut_mm_l, cut_in_l = _compute_cut_length(pts_longer, draw_scale, z_from, z_to)
    _path_z, raw_z, cut_mm_z, cut_in_z = _compute_cut_length(pts_base, draw_scale, z_from + extra_z, z_to)

    assert cut_mm_b >= raw_b - 1e-6
    assert (cut_mm_b % CUT_INCREMENT_MM) == pytest.approx(0.0, abs=1e-6)
    assert cut_in_b >= (raw_b / INCH_MM) - 1e-6
    assert (cut_in_b / CUT_INCREMENT_IN) == pytest.approx(round(cut_in_b / CUT_INCREMENT_IN), abs=1e-6)
    assert path_b >= 0.0

    # Monotonicity wrt path extension and Z-drop increase
    assert raw_l > raw_b
    assert cut_mm_l >= cut_mm_b
    assert cut_in_l >= cut_in_b
    assert raw_z > raw_b
    assert cut_mm_z >= cut_mm_b
    assert cut_in_z >= cut_in_b


@settings(max_examples=4)
@given(scale=st.sampled_from([0.5, 1.0]))
def test_prop_wire_by_wire_schedule_totals_match_rows(scale: float) -> None:
    """BUG-057 (panel_wiring.py, test_panel_wire_routing.py):
    WireByWireSchedule aggregates cut lengths consistently and exports CSV with valid positive lengths.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sch = Sheet(
            id="s1",
            title="Main",
            kind="schematic",
            components=[
                Component(id="CB1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=40.0),
                Component(id="K1", library_id="iec.contactors.ac3_9a", x=100.0, y=40.0),
            ],
            wires=[
                Wire(id="w1", number="101", gauge="14 AWG", color="BK", wire_type="MTW", frm="CB1.2", to="K1.L1"),
                Wire(id="w2", number="102", gauge="14 AWG", color="RD", wire_type="MTW", frm="CB1.4", to="K1.L2"),
            ],
        )
        lay = Sheet(
            id="layout1",
            title="Panel",
            kind="layout",
            enclosure=Enclosure(x=20.0, y=60.0, width_mm=400.0, height_mm=400.0, depth_mm=200.0, draw_scale=scale),
            rails=[Rail(id="din1", x=40.0, y=120.0, length_mm=160.0, height_mm=14.0)],
            properties={
                "layout_items": [
                    {"id": "wt-top", "kind": "duct", "x": 30.0, "y": 80.0, "length_mm": 180.0, "width_mm": 16.0, "orientation": "h"},
                    {"id": "wt-mid", "kind": "duct", "x": 30.0, "y": 170.0, "length_mm": 180.0, "width_mm": 16.0, "orientation": "h"},
                    {"id": "wt-left", "kind": "duct", "x": 30.0, "y": 80.0, "length_mm": 110.0, "width_mm": 16.0, "orientation": "v"},
                    {"ref": "CB1", "kind": "device", "device": "iec.breakers.mcb_3p_32a", "x": 55.0, "y": 110.0, "scale": scale},
                    {"ref": "K1", "kind": "device", "device": "iec.contactors.ac3_9a", "x": 110.0, "y": 110.0, "scale": scale},
                ]
            },
        )
        session = Session(Project(name="ScheduleProp", sheets=[sch, lay]))
        sched = build_wire_by_wire_schedule(session, "layout1")
        assert isinstance(sched, WireByWireSchedule)
        assert sched.total_wires == 2
        assert sched.total_length_mm == pytest.approx(round(sum(r.cut_length_mm for r in sched.rows), 1))
        assert sched.total_length_in == pytest.approx(round(sum(r.cut_length_in for r in sched.rows), 1))
        for r in sched.rows:
            assert (r.cut_length_mm % CUT_INCREMENT_MM) == pytest.approx(0.0, abs=1e-6)
            assert r.cut_length_mm >= r.raw_length_mm - 1e-6

        csv_out = export_wire_by_wire_csv(session, tmp_path / "wbw.csv", sheet_id="layout1")
        raw_bytes = csv_out.read_bytes()
        assert b"\r\r\n" not in raw_bytes


# ---------------------------------------------------------------------------
# BUG-058: CSV CRLF & empty headers, DXF/SVG arc(), vendor strip XML schema
# ---------------------------------------------------------------------------


@settings(max_examples=5)
@given(has_content=st.booleans())
def test_prop_csv_writers_single_crlf_and_preserve_headers_when_empty(has_content: bool) -> None:
    """BUG-058 (test_from_to.py, bom.py, from_to.py, wire_markers.py, cables.py, plc_tags.py):
    All CSV writers emit single CRLF (never \\r\\r\\n) and keep their header row even when empty.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("csv-prop")
        if has_content:
            session.place("iec.contactors.coil", ref="K1", x=20, y=20)
            session.place("iec.operators.pilot_light", ref="H1", x=80, y=20)
            session.wire("K1.A2", "H1.X1", net="RUN", number="101")
            session.place("iec.plc.compact_16dio", ref="A1", x=40, y=80)
            session.place("iec.operators.pb_no", ref="S1", x=160, y=80)
            session.wire("S1.13", "A1.I0_0", net="START", number="102")
            session.add_cable(tag="CBL1", to_device="K1", cable_type="3C+G #14", conductors=4, gauge="#14")

        bom = tmp_path / "bom.csv"
        from_to = tmp_path / "from_to.csv"
        markers = tmp_path / "markers.csv"
        cable_sched = tmp_path / "cables.csv"
        cable_pull = tmp_path / "pull.csv"
        cable_term = tmp_path / "term.csv"
        compare = tmp_path / "compare.csv"
        parts_csv = tmp_path / "parts.csv"
        studio = tmp_path / "studio5000.csv"
        tia = tmp_path / "tia.csv"

        session.export_bom(bom)
        session.export_from_to(from_to)
        session.export_wire_markers(markers, target="generic")
        session.export_cable_schedule(cable_sched)
        session.export_cable_pull_list(cable_pull)
        session.export_cable_terminations(cable_term)
        write_compare_csv(compare, {"rows": []})
        write_parts_csv(
            parts_csv,
            [
                CatalogPart(
                    manufacturer="Wago",
                    catalog="2002-1201",
                    library_id="iec.terminals.x_2p5",
                    category="connection.terminal",
                    verified="partial",
                    source="https://www.wago.com/us/2002-1201",
                )
            ]
            if has_content
            else [],
        )
        export_plc_tags(session.project, session.catalog, studio, target="studio5000")
        export_plc_tags(session.project, session.catalog, tia, target="tia_csv")

        for path in (bom, from_to, markers, cable_sched, cable_pull, cable_term, compare, parts_csv, studio, tia):
            data = path.read_bytes()
            assert len(data) > 0, path.name
            assert b"\r\r\n" not in data, path.name
            assert b"\r\n" in data, path.name
            assert data.endswith(b"\r\n"), path.name
            # Must have at least 1 non-empty header line
            first_line = data.splitlines()[0].decode("utf-8-sig").strip()
            assert first_line != "", path.name


@given(
    cx=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    cy=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    radius=st.floats(min_value=1.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    start_deg=st.floats(min_value=-360.0, max_value=360.0, allow_nan=False, allow_infinity=False),
    sweep_deg=st.floats(min_value=5.0, max_value=350.0, allow_nan=False, allow_infinity=False),
    neg_sweep=st.booleans(),
)
def test_prop_dxf_and_svg_painters_support_arc(
    cx: float,
    cy: float,
    radius: float,
    start_deg: float,
    sweep_deg: float,
    neg_sweep: bool,
) -> None:
    """BUG-058 (dxf.py, svg.py):
    Both DxfPainter and SvgPainter implement arc() without raising and emit valid ARC / SVG path entities.
    """
    sweep = -sweep_deg if neg_sweep else sweep_deg
    doc = ezdxf.new("R2010")
    dxf_p = DxfPainter(doc, flip_height=297.0)
    dxf_p.set_layer("0")
    dxf_p.arc(cx, cy, radius, start_deg, sweep)
    arcs = list(doc.modelspace().query("ARC"))
    assert len(arcs) == 1
    assert float(arcs[0].dxf.radius) == pytest.approx(radius, rel=1e-4)

    svg_p = SvgPainter()
    svg_p.arc(cx, cy, radius, start_deg, sweep)
    assert len(svg_p.parts) == 1
    assert svg_p.parts[0].startswith("<path ")
    assert " A " in svg_p.parts[0]


@settings(max_examples=5)
@given(n_terminals=st.integers(min_value=1, max_value=5))
def test_prop_vendor_strip_xml_passes_xsd_validation(n_terminals: int) -> None:
    """BUG-058 (test_vendor_strip_native.py):
    Phoenix Clipx and Wago SmartDesigner XML exports validate against their XSD schemas for any strip size.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("strip-xml")
        for idx in range(1, n_terminals + 1):
            session.place("iec.terminals.x_2p5", ref=f"X1-{idx}", x=40.0, y=20.0 + idx * 25.0)
        if n_terminals >= 2:
            session.wire("X1-1.A", "X1-2.A", net="N1", number="10")
        session.open_terminal_strip("X1")

        phx_xml = tmp_path / "x1_phoenix.xml"
        wago_xml = tmp_path / "x1_wago.xml"
        session.export_terminal_strip(phx_xml, "X1", "clipx")
        session.export_terminal_strip(wago_xml, "X1", "wagoxml")

        assert validate_phoenix_xml(phx_xml) == []
        assert validate_wago_xml(wago_xml) == []
        ET.parse(phx_xml)
        ET.parse(wago_xml)


# ---------------------------------------------------------------------------
# BUG-059: Revision bump monotonicity & diff accuracy, network blank IP preserved
# ---------------------------------------------------------------------------


@given(
    letter_tokens=st.lists(
        st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=1, max_size=2),
        min_size=0,
        max_size=6,
    ),
    number_tokens=st.lists(st.integers(min_value=0, max_value=50).map(str), min_size=0, max_size=6),
)
def test_prop_revision_token_monotonicity(
    letter_tokens: list[str],
    number_tokens: list[str],
) -> None:
    """BUG-059 (revisions.py, test_revisions.py):
    next_rev_token and bump_letters always produce a token strictly higher in rank than all existing tokens.
    """
    nxt_l = next_rev_token(letter_tokens, "letter")
    nxt_rank = (len(nxt_l), nxt_l)
    for tok in letter_tokens:
        assert nxt_rank > (len(tok), tok)
    assert bump_letters("Z") == "AA"
    assert bump_letters("AZ") == "BA"

    nxt_n = next_rev_token(number_tokens, "number")
    for tok in number_tokens:
        assert int(nxt_n) > int(tok)


@settings(max_examples=5)
@given(n_added=st.integers(min_value=1, max_value=3), scheme=st.sampled_from(["letter", "number"]))
def test_prop_revision_issue_order_and_diff_accuracy(n_added: int, scheme: str) -> None:
    """BUG-059 (revisions.py, test_revisions.py):
    Issuing revisions sequentially preserves monotonic rev order, avoids nested snapshots,
    and compare_revisions reports exact device additions and wire renumbers.
    """
    session = Session.create("rev-prop")
    session.place("iec.contactors.coil", ref="K1", x=40.0, y=40.0)
    session.place("iec.operators.pilot_light", ref="H1", x=120.0, y=40.0)
    session.wire("K1.A2", "H1.X1", number="101")

    r1 = session.issue_revision(scheme=scheme, description="Initial", date="2026-10-01", auto_clouds=False)
    for idx in range(n_added):
        session.place("iec.operators.pilot_light", ref=f"H{idx + 2}", x=120.0 + (idx + 1) * 40.0, y=40.0)
    session.set_wire_spec(frm="K1.A2", to="H1.X1", number="202")
    r2 = session.issue_revision(description="Modified", date="2026-10-02", auto_clouds=False)

    if scheme == "letter":
        assert (len(r2["rev"]), r2["rev"]) > (len(r1["rev"]), r1["rev"])
    else:
        assert int(r2["rev"]) > int(r1["rev"])

    for issued in session.project.revision_control.issued:
        ctrl = issued.snapshot.get("revision_control") or {}
        assert "issued" not in ctrl

    report = session.compare_revisions(r1["rev"], r2["rev"])
    assert report["counts"]["devices_added"] >= n_added
    assert report["counts"]["wires_renumbered"] >= 1
    added_tags = {row.get("tag") for row in report["rows"] if row.get("section") == "device" and row.get("change") == "added"}
    for idx in range(n_added):
        assert f"H{idx + 2}" in added_tags


@settings(max_examples=6)
@given(
    blank_style=st.sampled_from(["", "   ", "TBD", "tbd"]),
    known_ip=st.sampled_from(["10.1.2.3", "172.16.8.8", "192.168.1.10"]),
)
def test_prop_network_autolayout_preserves_known_and_never_invents_ips(
    blank_style: str,
    known_ip: str,
) -> None:
    """BUG-059 (test_network.py, ports.py):
    layout_network never invents 192.168.1.x (or any IPv4) for devices without an IP, and preserves known IPs.
    """
    assert is_known_ip(blank_style) is False
    assert is_known_ip(known_ip) is True

    s = Session.create("net-prop")
    s.place("iec.network.switch_5p", ref="SW1", x=40, y=40)
    s.place("iec.hmi.panel_7in", ref="HMI1", x=140, y=40)
    s.place("adc.click.c2_03cpu", ref="CPU1", x=240, y=40)
    s.set_address("SW1", ip=known_ip)
    s.set_component_properties("HMI1", {"ip": blank_style})
    s.set_component_properties("CPU1", {"ip": blank_style})
    s.add_sheet("lan", title="LAN", kind="network")
    s.set_network(name="LAN", medium="ethernet", protocol="Ethernet")

    res = s.layout_network(sheet_id="lan", medium="ethernet")
    assert res["devices"] == 3

    for sh_id in ("main", "lan"):
        sh = s.sheet(sh_id)
        sw_ip = str(sh.component("SW1").properties.get("ip") or "").strip()
        assert sw_ip == known_ip
        for ref in ("HMI1", "CPU1"):
            comp = sh.component(ref)
            stored = str(comp.properties.get("ip") or comp.properties.get("address") or "").strip()
            assert not _IPV4_RE.match(stored), (ref, stored)
            assert stored == "" or stored.upper() == "TBD"


# ---------------------------------------------------------------------------
# BUG-060: Wire markers end-count parity & PLC tag CSV/XLSX exports
# ---------------------------------------------------------------------------


@settings(max_examples=8)
@given(
    n_numbered=st.integers(min_value=1, max_value=4),
    n_unnumbered=st.integers(min_value=0, max_value=2),
    use_junction=st.booleans(),
    style=st.sampled_from(["heat-shrink", "clip-on"]),
    target=st.sampled_from(["generic", "phoenix", "weidmueller", "brady"]),
)
def test_prop_wire_markers_match_conductor_ends_and_skip_junctions(
    n_numbered: int,
    n_unnumbered: int,
    use_junction: bool,
    style: str,
    target: str,
) -> None:
    """BUG-060 (test_from_to.py, wire_markers.py):
    Printed wire markers equal 2 * numbered conductor ends, skip junction dots, and track blank_ends.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("markers-prop")
        for idx in range(n_numbered):
            y = 20.0 + idx * 35.0
            k_ref = f"K{idx + 1}"
            h_ref = f"H{idx + 1}"
            session.place("iec.contactors.coil", ref=k_ref, x=20.0, y=y)
            session.place("iec.operators.pilot_light", ref=h_ref, x=120.0, y=y)
            if use_junction and idx == 0:
                session.place("iec.connection.node", ref="N1", x=70.0, y=y)
                session.wire(f"{k_ref}.A2", "N1.A", net=f"NET{idx}", number=str(101 + idx))
                session.wire("N1.B", f"{h_ref}.X1", net=f"NET{idx}", number=str(101 + idx))
            else:
                session.wire(f"{k_ref}.A2", f"{h_ref}.X1", net=f"NET{idx}", number=str(101 + idx))

        for idx in range(n_unnumbered):
            y = 180.0 + idx * 35.0
            k_ref = f"KU{idx + 1}"
            h_ref = f"HU{idx + 1}"
            session.place("iec.contactors.coil", ref=k_ref, x=20.0, y=y)
            session.place("iec.operators.pilot_light", ref=h_ref, x=120.0, y=y)
            session.wire(f"{k_ref}.A2", f"{h_ref}.X1", net=f"UNUM{idx}", number="")

        ft_rows = session.from_to_rows()
        numbered_ft = [r for r in ft_rows if str(r.get("wire_number") or "").strip()]
        unnumbered_ft = [r for r in ft_rows if not str(r.get("wire_number") or "").strip()]

        m_rows, blank_ends = marker_rows(session.project, session.catalog, style=style)
        assert len(m_rows) == 2 * len(numbered_ft)
        assert blank_ends == 2 * len(unnumbered_ft)
        for row in m_rows:
            assert row["device"] and row["pin"]
            assert row["device"] != "N1"
            assert row["style"] == style

        dest = tmp_path / "markers.csv"
        info = session.export_wire_markers(dest, target=target, style=style)
        assert info["rows"] == len(m_rows)
        assert info["blank_ends"] == blank_ends
        text = dest.read_text(encoding="utf-8")
        if target != "phoenix":
            assert text.splitlines()[0] == ",".join(MARKER_COLUMNS)
        else:
            assert len(text.splitlines()) == len(m_rows)


@settings(max_examples=5)
@given(
    n_di=st.integers(min_value=1, max_value=3),
    n_do=st.integers(min_value=1, max_value=2),
    name_from=st.sampled_from(["device", "description"]),
    prefix=st.sampled_from(["", "M1"]),
)
def test_prop_plc_tag_exports_cover_all_points_and_valid_formats(
    n_di: int,
    n_do: int,
    name_from: str,
    prefix: str,
) -> None:
    """BUG-060 (test_plc_io.py, plc_tags.py):
    PLC tag exports include every I/O point and produce valid Studio 5000, TIA CSV, Do-more CSV, and TIA XLSX.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        session = Session.create("plc-tags-prop")
        session.place("iec.plc.compact_16dio", ref="PLC1", x=100.0, y=60.0)
        connected_tags: list[str] = []
        for idx in range(n_di):
            ref = f"S{idx + 1}"
            session.place("iec.operators.pb_no", ref=ref, x=20.0, y=30.0 + idx * 30.0)
            session.set_component_properties(ref, {"function": f"Start{idx + 1}"})
            session.wire(f"{ref}.14", f"PLC1.I0_{idx}", number=str(101 + idx))
            connected_tags.append(ref)
        for idx in range(n_do):
            ref = f"CR{idx + 1}"
            session.place("iec.contactors.coil", ref=ref, x=180.0, y=30.0 + idx * 30.0)
            session.set_component_properties(ref, {"function": f"Run{idx + 1}"})
            session.wire(f"PLC1.Q0_{idx}", f"{ref}.A1", number=str(201 + idx))
            connected_tags.append(ref)

        rows = session.io_rows()
        by_addr = {r["address"]: r for r in rows}
        for idx in range(n_di):
            assert by_addr[f"I0_{idx}"]["tag"] == f"S{idx + 1}"
            assert by_addr[f"I0_{idx}"]["spare"] == "no"
        for idx in range(n_do):
            assert by_addr[f"Q0_{idx}"]["tag"] == f"CR{idx + 1}"
            assert by_addr[f"Q0_{idx}"]["spare"] == "no"

        # Studio 5000 CSV: 7 fields per data row
        studio = render_tags(rows, target="studio5000", prefix=prefix, name_from=name_from)
        studio_rows = list(csv.reader(studio.splitlines()))
        assert studio_rows[0] == ["0.3"]
        assert studio_rows[2] == ["TYPE", "SCOPE", "NAME", "DESCRIPTION", "DATATYPE", "SPECIFIER", "ATTRIBUTES"]
        data_rows = studio_rows[3:]
        assert len(data_rows) == len(rows)
        assert all(len(r) == 7 for r in data_rows)

        # Do-more CSV: 4 fields, 1 <= len(nickname) <= 16, no comma in description
        domore = render_tags(rows, target="domore", prefix=prefix, name_from=name_from)
        domore_rows = list(csv.reader(domore.splitlines()))
        assert len(domore_rows) == len(rows)
        for r in domore_rows:
            assert len(r) == 4
            assert 1 <= len(r[1]) <= 16
            assert "," not in r[3]

        # TIA CSV: header + all points
        tia = render_tags(rows, target="tia_csv", prefix=prefix, name_from=name_from)
        assert "name,data_type,logical_address,comment" in tia
        assert "%I0.0" in tia and "%Q0.0" in tia

        # TIA XLSX: valid workbook with PLCTags and TagTableProperties sheets
        from openpyxl import load_workbook

        xlsx_path = tmp_path / "tia.xlsx"
        export_plc_tags(session.project, session.catalog, xlsx_path, target="tia", prefix=prefix, name_from=name_from)
        book = load_workbook(xlsx_path)
        assert book.sheetnames == ["PLCTags", "TagTableProperties"]
        tag_sheet = book["PLCTags"]
        body = [r for r in tag_sheet.iter_rows(min_row=2, values_only=True) if r[0]]
        assert len(body) == len(rows)
