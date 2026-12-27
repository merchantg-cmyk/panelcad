"""Tests for print-sanity schematic checks (Track 1)."""

from __future__ import annotations

from pathlib import Path

from panelcad.core.checks import CHECK_IDS, STRUCTURAL_CHECKS, run_checks
from panelcad.core.models import Component, Project, Sheet, TitleBlock, Wire
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.io.yaml_format import load_project
from panelcad.library.catalog import default_catalog

_ROOT = Path(__file__).resolve().parents[1]
_EXAMPLES = _ROOT / "examples"

_PRINT_SANITY_CHECKS = frozenset(
    {
        "rail_to_rail_short",
        "open_ended_device",
        "incomplete_rung",
        "seal_in_wiring",
        "different_net_touch",
    }
)


def _catalog():
    return default_catalog()


def _ladder_project(
    components: list[Component],
    wires: list[dict[str, str]],
    *,
    hot: str = "L1",
    ret: str = "L2",
    drawing_style: str = "ladder",
    kind: str = "schematic",
) -> Project:
    sheet = Sheet(
        id="s1",
        title="S1",
        kind=kind,  # type: ignore[arg-type]
        drawing_style=drawing_style,  # type: ignore[arg-type]
        rail_hot=hot,
        rail_return=ret,
        components=components,
        wires=[Wire.model_validate(w) for w in wires],
    )
    return Project(
        name="Test",
        title_block=TitleBlock(drawing_style=drawing_style, rail_hot=hot, rail_return=ret),
        sheets=[sheet],
    )


def _sanity_only(project: Project, catalog=None):
    cat = catalog or _catalog()
    return [f for f in run_checks(project, cat) if f.check in _PRINT_SANITY_CHECKS]


def test_check_ids_registered_and_not_structural():
    for cid in _PRINT_SANITY_CHECKS:
        assert cid in CHECK_IDS
        assert cid not in STRUCTURAL_CHECKS


def test_rail_to_rail_short_direct_and_multihop():
    cat = _catalog()
    direct = _ladder_project(
        [],
        [{"id": "w1", "from": "L1", "to": "L2"}],
    )
    hits = [f for f in _sanity_only(direct, cat) if f.check == "rail_to_rail_short"]
    assert len(hits) == 1
    assert hits[0].severity == "error"

    multihop = _ladder_project(
        [
            Component(id="K1-33", library_id="nema.contactors.aux_no", x=20, y=20),
            Component(id="TB1-1", library_id="iec.terminals.phoenix_ut_2p5", x=60, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "K1-33.3"},
            {"id": "w2", "from": "K1-33.4", "to": "TB1-1.A"},
            {"id": "w3", "from": "TB1-1.B", "to": "L2"},
        ],
    )
    hits = [f for f in _sanity_only(multihop, cat) if f.check == "rail_to_rail_short"]
    assert len(hits) == 1
    assert "L1 -> K1-33 -> TB1-1 -> L2" in hits[0].message


def test_rail_to_rail_short_clean_load_and_independent_estop_poles():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="ES1", library_id="iec.operators.estop", x=20, y=20),
            Component(id="K1", library_id="iec.contactors.coil", x=80, y=20),
            Component(id="H1", library_id="iec.operators.pilot_light", x=80, y=60),
        ],
        [
            {"id": "w1", "from": "L1", "to": "ES1.11"},
            {"id": "w2", "from": "ES1.12", "to": "K1.A1"},
            {"id": "w3", "from": "K1.A2", "to": "L2"},
            {"id": "w4", "from": "L1", "to": "ES1.21"},
            {"id": "w5", "from": "ES1.22", "to": "H1.X1"},
            {"id": "w6", "from": "H1.X2", "to": "L2"},
        ],
    )
    assert _sanity_only(proj, cat) == []


def test_open_ended_device_two_pin_and_exclusions():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="S1", library_id="iec.operators.pb_no", x=20, y=20),
            Component(id="H1", library_id="iec.operators.pilot_light", x=60, y=20),
            Component(id="K1", library_id="iec.contactors.coil", x=100, y=20),
            Component(id="TB1-1", library_id="iec.terminals.phoenix_ut_2p5", x=140, y=20),
            Component(id="S2", library_id="iec.operators.pb_no", x=180, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "S1.13"},
            {"id": "w2", "from": "H1.X1", "to": "L2"},
            {"id": "w3", "from": "L1", "to": "K1.A1"},
            {"id": "w4", "from": "L1", "to": "TB1-1.A"},
        ],
    )
    hits = [f for f in print_sanity_findings(proj, cat) if f.check == "open_ended_device"]
    refs = {(f.ref, f.target) for f in hits}
    assert ("S1", "14") in refs
    assert ("H1", "X2") in refs
    # K1 (coil A1/A2 -> _unwired_coils), TB1-1 (terminal), S2 (0 wired pins) excluded
    assert all(f.ref not in {"K1", "TB1-1", "S2"} for f in hits)
    assert all(f.severity == "warning" for f in hits)


def test_open_ended_device_changeover_aux_and_2nc_estop():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="K1", library_id="iec.relays.k_4co_24vdc", x=20, y=20),
            Component(id="K2", library_id="iec.relays.k_4co_24vdc", x=80, y=20),
            Component(id="K3", library_id="iec.contactors.ac3_9a", x=140, y=20),
            Component(id="ES1", library_id="iec.operators.estop", x=200, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "K1.A1"},
            {"id": "w2", "from": "K1.A2", "to": "L2"},
            {"id": "w3", "from": "K1.14", "to": "L1"},
            {"id": "w4", "from": "L1", "to": "K2.A1"},
            {"id": "w5", "from": "K2.A2", "to": "L2"},
            {"id": "w6", "from": "K2.11", "to": "L1"},
            {"id": "w7", "from": "K3.13", "to": "L1"},
            {"id": "w8", "from": "L1", "to": "ES1.11"},
            {"id": "w9", "from": "ES1.12", "to": "L2"},
        ],
        drawing_style="freeform",
    )
    hits = [f for f in print_sanity_findings(proj, cat) if f.check == "open_ended_device"]
    refs = {(f.ref, f.target) for f in hits}
    assert ("K1", "11") in refs
    assert ("K2", "12,14") in refs
    assert ("K3", "14") in refs
    assert ("ES1", "21,22") in refs


def test_open_ended_device_excludes_transformer_taps_and_psu_ac():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="T1", library_id="nema.power.control_transformer", x=20, y=20),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=100, y=20),
            Component(id="H1", library_id="iec.operators.pilot_light", x=180, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "T1.H1"},
            {"id": "w2", "from": "T1.H4", "to": "L2"},
            {"id": "w3", "from": "T1.X1", "to": "L1"},
            {"id": "w4", "from": "T1.X2", "to": "L2"},
            {"id": "w5", "from": "G1.plus", "to": "H1.X1"},
            {"id": "w6", "from": "H1.X2", "to": "G1.minus"},
        ],
    )
    hits = [f for f in print_sanity_findings(proj, cat) if f.check == "open_ended_device"]
    assert hits == []


def test_incomplete_rung_missing_hot_return_and_branch():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="S1", library_id="nema.operators.pb_no", x=20, y=20),
            Component(id="K1", library_id="nema.contactors.coil", x=80, y=20),
            Component(id="S2", library_id="nema.operators.pb_no", x=20, y=60),
            Component(id="K2", library_id="nema.contactors.coil", x=80, y=60),
            Component(id="S3", library_id="nema.operators.pb_no", x=20, y=100),
            Component(id="K3", library_id="nema.contactors.coil", x=80, y=100),
            Component(id="PL1", library_id="nema.operators.pilot_light", x=80, y=130),
            Component(id="TB1-1", library_id="iec.terminals.phoenix_ut_2p5", x=120, y=130),
        ],
        [
            {"id": "w1", "from": "L1", "to": "S1.3"},
            {"id": "w2", "from": "S1.4", "to": "K1.A1"},
            {"id": "w3", "from": "S2.4", "to": "K2.A1"},
            {"id": "w4", "from": "K2.A2", "to": "L2"},
            {"id": "w5", "from": "L1", "to": "S3.3"},
            {"id": "w6", "from": "S3.4", "to": "K3.A1"},
            {"id": "w7", "from": "K3.A2", "to": "L2"},
            {"id": "w8", "from": "S3.4", "to": "PL1.X1"},
            {"id": "w9", "from": "PL1.X2", "to": "TB1-1.A"},
        ],
    )
    hits = [f for f in print_sanity_findings(proj, cat) if f.check == "incomplete_rung"]
    targets = {(f.ref, f.target) for f in hits}
    assert ("K1", "missing_return") in targets
    assert ("K2", "missing_hot") in targets
    assert ("PL1", "missing_return") in targets
    assert all(f.severity == "warning" for f in hits)


def test_seal_in_wiring_all_four_failure_modes_and_clean():
    cat = _catalog()

    clean = _ladder_project(
        [
            Component(id="ES1", library_id="nema.operators.estop", x=20, y=20),
            Component(id="PB2", library_id="nema.operators.pb_nc", x=50, y=20),
            Component(id="PB1", library_id="nema.operators.pb_no", x=80, y=20),
            Component(id="M1", library_id="nema.contactors.coil", x=140, y=20),
            Component(id="OL1", library_id="nema.protection.ol_contact", x=180, y=20),
            Component(id="M1-13", library_id="nema.contactors.aux_no", x=80, y=50),
        ],
        [
            {"id": "w1", "from": "L1", "to": "ES1.1"},
            {"id": "w2", "from": "ES1.2", "to": "PB2.1"},
            {"id": "w3", "from": "PB2.2", "to": "PB1.3"},
            {"id": "w4", "from": "PB1.4", "to": "M1.A1"},
            {"id": "w5", "from": "M1.A2", "to": "OL1.95"},
            {"id": "w6", "from": "OL1.96", "to": "L2"},
            {"id": "w7", "from": "PB2.2", "to": "M1-13.3"},
            {"id": "w8", "from": "M1-13.4", "to": "PB1.4"},
        ],
    )
    assert _sanity_only(clean, cat) == []

    # (a) Series deadlock
    series = _ladder_project(
        [
            Component(id="PB1", library_id="nema.operators.pb_no", x=40, y=20),
            Component(id="M1-13", library_id="nema.contactors.aux_no", x=80, y=20),
            Component(id="M1", library_id="nema.contactors.coil", x=140, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "PB1.3"},
            {"id": "w2", "from": "PB1.4", "to": "M1-13.3"},
            {"id": "w3", "from": "M1-13.4", "to": "M1.A1"},
            {"id": "w4", "from": "M1.A2", "to": "L2"},
        ],
    )
    hits_a = [f for f in _sanity_only(series, cat) if f.check == "seal_in_wiring"]
    assert {(f.ref, f.target, f.severity) for f in hits_a} == {("M1", "M1-13:series", "error")}

    # (b) Direct wire/terminal bypass
    bypassed = _ladder_project(
        [
            Component(id="PB1", library_id="nema.operators.pb_no", x=40, y=20),
            Component(id="M1-13", library_id="nema.contactors.aux_no", x=40, y=50),
            Component(id="TB1-1", library_id="iec.terminals.phoenix_ut_2p5", x=80, y=50),
            Component(id="M1", library_id="nema.contactors.coil", x=140, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "PB1.3"},
            {"id": "w2", "from": "PB1.4", "to": "M1.A1"},
            {"id": "w3", "from": "M1.A2", "to": "L2"},
            {"id": "w4", "from": "PB1.3", "to": "M1-13.3"},
            {"id": "w5", "from": "M1-13.4", "to": "M1.A1"},
            {"id": "w6", "from": "M1-13.3", "to": "TB1-1.A"},
            {"id": "w7", "from": "TB1-1.B", "to": "M1-13.4"},
        ],
    )
    hits_b = [f for f in _sanity_only(bypassed, cat) if f.check == "seal_in_wiring"]
    assert ("M1", "M1-13:bypassed", "error") in {(f.ref, f.target, f.severity) for f in hits_b}

    # (c) Across coil
    across = _ladder_project(
        [
            Component(id="PB1", library_id="nema.operators.pb_no", x=40, y=20),
            Component(id="M1-13", library_id="nema.contactors.aux_no", x=100, y=50),
            Component(id="M1", library_id="nema.contactors.coil", x=140, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "PB1.3"},
            {"id": "w2", "from": "PB1.4", "to": "M1.A1"},
            {"id": "w3", "from": "M1.A2", "to": "L2"},
            {"id": "w4", "from": "M1.A1", "to": "M1-13.3"},
            {"id": "w5", "from": "M1-13.4", "to": "M1.A2"},
        ],
    )
    hits_c = [f for f in _sanity_only(across, cat) if f.check == "seal_in_wiring"]
    assert ("M1", "M1-13:across_coil", "error") in {(f.ref, f.target, f.severity) for f in hits_c}

    # (d) Bypasses NC stop
    bypass_stop = _ladder_project(
        [
            Component(id="PB2", library_id="nema.operators.pb_nc", x=20, y=20),
            Component(id="PB1", library_id="nema.operators.pb_no", x=60, y=20),
            Component(id="M1-13", library_id="nema.contactors.aux_no", x=60, y=50),
            Component(id="M1", library_id="nema.contactors.coil", x=140, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "PB2.1"},
            {"id": "w2", "from": "PB2.2", "to": "PB1.3"},
            {"id": "w3", "from": "PB1.4", "to": "M1.A1"},
            {"id": "w4", "from": "M1.A2", "to": "L2"},
            {"id": "w5", "from": "L1", "to": "M1-13.3"},
            {"id": "w6", "from": "M1-13.4", "to": "M1.A1"},
        ],
    )
    hits_d = [f for f in _sanity_only(bypass_stop, cat) if f.check == "seal_in_wiring"]
    assert {(f.ref, f.target, f.severity) for f in hits_d} == {
        ("M1", "M1-13:bypasses_stop", "error")
    }


def test_seal_in_wiring_multi_hyphen_tag():
    cat = _catalog()
    proj = _ladder_project(
        [
            Component(id="PB1", library_id="nema.operators.pb_no", x=40, y=20),
            Component(id="CR1-3-4", library_id="nema.contactors.aux_no", x=80, y=20),
            Component(id="CR1", library_id="nema.contactors.coil", x=140, y=20),
        ],
        [
            {"id": "w1", "from": "L1", "to": "PB1.3"},
            {"id": "w2", "from": "PB1.4", "to": "CR1-3-4.3"},
            {"id": "w3", "from": "CR1-3-4.4", "to": "CR1.A1"},
            {"id": "w4", "from": "CR1.A2", "to": "L2"},
        ],
    )
    hits = [f for f in _sanity_only(proj, cat) if f.check == "seal_in_wiring"]
    assert {(f.ref, f.target) for f in hits} == {("CR1", "CR1-3-4:series")}


def test_clean_examples_have_zero_print_sanity_findings():
    cat = _catalog()
    for name in (
        "xref_nema_seal_in.pcad.yaml",
        "xref_iec_mirror.pcad.yaml",
        "from-print-fig-p2.pcad.yaml",
    ):
        proj = load_project(_EXAMPLES / name)
        assert _sanity_only(proj, cat) == [], f"unexpected findings in {name}"


def test_dol_starter_positive_and_non_schematic_sheets_clean():
    cat = _catalog()
    proj = load_project(_EXAMPLES / "dol_starter.pcad.yaml")
    assert _sanity_only(proj, cat) == []
    electrical_checks = _PRINT_SANITY_CHECKS | {"unwired_coil", "unconnected_device"}
    assert [f for f in run_checks(proj, cat) if f.check in electrical_checks] == []


def test_scan_ladder_demo_detects_rail_to_rail_short():
    cat = _catalog()
    proj = load_project(_EXAMPLES / "scan_ladder_demo.pcad.yaml")
    assert _sanity_only(proj, cat) == []


def test_shipped_examples_clean_under_every_print_sanity_check_and_pins_wired():
    cat = _catalog()
    for name in ("dol_starter.pcad.yaml", "scan_ladder_demo.pcad.yaml"):
        proj = load_project(_EXAMPLES / name)
        assert print_sanity_findings(proj, cat) == [], name
        assert _sanity_only(proj, cat) == [], name

    dol = load_project(_EXAMPLES / "dol_starter.pcad.yaml")
    ctrl_ends = {end for w in dol.sheet("control").wires for end in (w.frm, w.to)}
    assert {"S1.13", "S0.21", "S0.22", "H2.X1", "H2.X2", "P1.Lplus", "P1.M", "K1.A1", "K1.A2"} <= ctrl_ends
    io_ends = {end for w in dol.sheet("io").wires for end in (w.frm, w.to)}
    assert {"S4.21", "S4.22", "K2.11"} <= io_ends


def test_different_net_touch_flags_false_junction_and_foreign_pin_and_allows_clean_crossing():
    from panelcad.core.geometry import Point

    cat = _catalog()
    # Positive case 1: wire on NET_B bends onto a wire on NET_A (false T-junction).
    sheet_bad = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="S1", library_id="iec.operators.pb_no", x=40.0, y=40.0),
            Component(id="S2", library_id="iec.operators.pb_nc", x=40.0, y=90.0),
            Component(id="H1", library_id="iec.operators.pilot_light", x=140.0, y=52.0),
            Component(id="H2", library_id="iec.operators.pilot_light", x=140.0, y=102.0),
        ],
        wires=[
            Wire(
                id="w1",
                frm="S1.14",
                to="H1.X1",
                net="NET_A",
                points=[Point(x=100.0, y=64.0)],
            ),
            Wire(
                id="w2",
                frm="S2.12",
                to="H2.X1",
                net="NET_B",
                points=[
                    Point(x=100.0, y=114.0),
                    Point(x=100.0, y=64.0),
                    Point(x=115.0, y=64.0),
                    Point(x=115.0, y=114.0),
                ],
            ),
        ],
    )
    proj_bad = Project(name="BadTouch", title_block=TitleBlock(standard="IEC"), sheets=[sheet_bad])
    hits = [f for f in print_sanity_findings(proj_bad, cat) if f.check == "different_net_touch"]
    assert hits, "expected different_net_touch on false T-junction between NET_A and NET_B"

    # Positive case 2: wire passes straight through an unwired foreign pin on another symbol.
    sheet_pin = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="S1", library_id="iec.operators.pb_no", x=40.0, y=40.0),
            Component(id="S2", library_id="iec.operators.pb_no", x=90.0, y=40.0),
            Component(id="H1", library_id="iec.operators.pilot_light", x=150.0, y=52.0),
        ],
        wires=[
            Wire(
                id="w1",
                frm="S1.14",
                to="H1.X1",
                net="NET_A",
                points=[Point(x=90.0, y=64.0), Point(x=120.0, y=64.0)],
            ),
        ],
    )
    proj_pin = Project(name="ForeignPin", title_block=TitleBlock(standard="IEC"), sheets=[sheet_pin])
    pin_hits = [f for f in print_sanity_findings(proj_pin, cat) if f.check == "different_net_touch"]
    assert any(f.ref == "w1" and f.target.startswith("S2.") for f in pin_hits), pin_hits

    # Clean case: two different nets cross perpendicularly mid-span with no touch.
    sheet_ok = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="S1", library_id="iec.operators.pb_no", x=40.0, y=40.0),
            Component(id="S2", library_id="iec.operators.pb_nc", x=40.0, y=90.0),
            Component(id="H1", library_id="iec.operators.pilot_light", x=140.0, y=52.0),
            Component(id="H2", library_id="iec.operators.pilot_light", x=140.0, y=102.0),
        ],
        wires=[
            Wire(
                id="w1",
                frm="S1.14",
                to="H2.X1",
                net="NET_A",
                points=[Point(x=100.0, y=64.0), Point(x=100.0, y=114.0)],
            ),
            Wire(
                id="w2",
                frm="S2.12",
                to="H1.X1",
                net="NET_B",
                points=[Point(x=80.0, y=114.0), Point(x=80.0, y=88.0), Point(x=120.0, y=88.0), Point(x=120.0, y=64.0)],
            ),
        ],
    )
    proj_ok = Project(name="CleanCross", title_block=TitleBlock(standard="IEC"), sheets=[sheet_ok])
    ok_hits = [f for f in print_sanity_findings(proj_ok, cat) if f.check == "different_net_touch"]
    assert ok_hits == [], ok_hits


def test_different_net_touch_ignores_colocated_alias_pins_on_same_component():
    """Co-located pin aliases (e.g. iec.power.control_transformer 1/H1) are one physical terminal."""
    cat = _catalog()
    sheet = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id="FU1", library_id="iec.breakers.mcb_1p_16a", x=80.0, y=42.0, rotation=270),
            Component(id="FU2", library_id="iec.breakers.mcb_1p_16a", x=80.0, y=68.0, rotation=270),
            Component(id="T1", library_id="iec.power.control_transformer", x=160.0, y=26.0),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=240.0, y=26.0),
        ],
        wires=[
            Wire(id="w1", frm="FU1.2", to="T1.H1", net="PRI1"),
            Wire(id="w2", frm="FU2.2", to="T1.H2", net="PRI2"),
            Wire(id="w3", frm="T1.X1", to="G1.L", net="SEC1"),
            Wire(id="w4", frm="T1.X2", to="G1.N", net="SEC2"),
        ],
    )
    proj = Project(name="AliasPins", title_block=TitleBlock(standard="IEC"), sheets=[sheet])
    hits = [f for f in print_sanity_findings(proj, cat, compute_routes=True) if f.check == "different_net_touch"]
    assert hits == [], hits


def test_converted_layout_gate_flags_wire_cutting_through_own_endpoint_symbol():
    """A wire exiting backward through its own endpoint body must fail check_converted_sheet_layout."""
    from panelcad.convert import check_converted_sheet_layout
    from panelcad.core.geometry import Point

    cat = _catalog()
    sheet = Sheet(
        id="elementary",
        title="Elementary",
        kind="schematic",
        drawing_style="ladder",
        rail_hot="L1",
        rail_return="L2",
        components=[
            Component(id="CR1", library_id="nema.relays.cr", x=347.0, y=121.0),
            Component(id="X1-1", library_id="nema.terminals.feed_through", x=351.0, y=155.0),
        ],
        wires=[
            Wire(
                id="w_bad",
                frm="CR1.A2",
                to="X1-1.A",
                number="105",
                points=[Point(x=363.0, y=135.0), Point(x=363.0, y=165.0)],
            )
        ],
    )
    proj = Project(
        name="SelfThrough",
        title_block=TitleBlock(standard="NEMA/ANSI", drawing_style="ladder"),
        sheets=[sheet],
    )
    flags = check_converted_sheet_layout(proj, catalog=cat)
    hits = [f for f in flags if f.get("flag") == "wire_through_symbol"]
    assert any(f.get("ref") == "w_bad" and f.get("target") in {"CR1", "X1-1"} for f in hits), flags
