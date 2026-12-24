"""Synthetic regression tests for cross-sheet wire numbers, safety test-pulse,
unused power poles, single-wire load stubs, and BOM-to-layout omissions."""

from __future__ import annotations

from panelcad.core.checks import CHECK_IDS, STRUCTURAL_CHECKS, run_checks
from panelcad.core.models import Component, Device, PanelFootprint, PinDef, Project, Sheet, Wire
from panelcad.gui.problems import check_label
from panelcad.library.catalog import default_catalog


def _checks(project: Project, check_id: str, catalog=None):
    cat = catalog or default_catalog()
    return [f for f in run_checks(project, cat) if f.check == check_id]


def test_new_check_ids_registered_and_labeled():
    for cid in ("cross_sheet_wire_number", "safety_test_pulse"):
        assert cid in CHECK_IDS
        assert cid not in STRUCTURAL_CHECKS
        assert check_label(cid) != cid


def test_cross_sheet_wire_number_mismatch_and_clean_cases():
    cat = default_catalog()
    # Conflicting numbers on the SAME side (internal pin A) of X1-1 across sheets.
    proj_bad = Project(
        name="CrossSheetBad",
        sheets=[
            Sheet(
                id="s1_power",
                title="Power",
                kind="schematic",
                components=[
                    Component(id="CB1", library_id="iec.breakers.mcb_1p_16a", x=40, y=40),
                    Component(id="X1-1", library_id="iec.terminals.feed_through", x=40, y=100),
                ],
                wires=[Wire(id="w1", **{"from": "CB1.2", "to": "X1-1.A"}, number="L14")],
            ),
            Sheet(
                id="s2_drive",
                title="Drive",
                kind="schematic",
                components=[
                    Component(id="M1", library_id="iec.loads.motor_1ph", x=120, y=40),
                    Component(
                        id="X1-1",
                        library_id="iec.terminals.feed_through",
                        x=120,
                        y=100,
                        properties={"accessory": "reference"},
                    ),
                ],
                wires=[Wire(id="w2", **{"from": "M1.U1", "to": "X1-1.A"}, number="L11")],
            ),
            Sheet(id="strip_x1", title="Terminal Strip X1", kind="terminal", strip="X1"),
        ],
    )
    hits = _checks(proj_bad, "cross_sheet_wire_number", cat)
    assert len(hits) == 1
    assert hits[0].severity == "error"
    assert hits[0].ref == "X1-1"
    assert "strip_x1" in hits[0].message
    assert "L14" in hits[0].message and "L11" in hits[0].message
    assert "s1_power" in hits[0].message and "s2_drive" in hits[0].message

    # Same number on same side -> clean.
    proj_same = proj_bad.model_copy(deep=True)
    proj_same.sheets[1].wires[0].number = "L14"
    assert _checks(proj_same, "cross_sheet_wire_number", cat) == []

    # One side unnumbered -> clean.
    proj_blank = proj_bad.model_copy(deep=True)
    proj_blank.sheets[1].wires[0].number = ""
    assert _checks(proj_blank, "cross_sheet_wire_number", cat) == []

    # Opposite sides of feed-through terminal (A vs B) with different numbers -> clean.
    proj_opp = proj_bad.model_copy(deep=True)
    proj_opp.sheets[1].wires[0].to = "X1-1.B"
    assert _checks(proj_opp, "cross_sheet_wire_number", cat) == []


def test_unused_power_pole_and_single_wire_load_stub():
    cat = default_catalog()
    proj = Project(
        name="UnusedPoleAndStub",
        sheets=[
            Sheet(
                id="pwr",
                title="Power",
                kind="schematic",
                components=[
                    Component(id="QS1", library_id="iec.protection.disconnect_3p", x=40, y=40),
                    Component(id="KM1", library_id="iec.contactors.ac3_32a", x=40, y=120),
                    Component(id="M1", library_id="iec.loads.motor_1ph", x=140, y=40),
                    Component(id="M2", library_id="iec.loads.motor_3ph", x=140, y=120),
                    Component(id="S1", library_id="iec.operators.pb_no", x=240, y=40),
                    Component(
                        id="S2",
                        library_id="iec.operators.pb_no",
                        x=240,
                        y=100,
                        properties={"spare": True},
                    ),
                ],
                wires=[
                    Wire(id="w1", **{"from": "QS1.1", "to": "KM1.L1"}, number="101"),
                    Wire(id="w2", **{"from": "QS1.3", "to": "KM1.L2"}, number="102"),
                    Wire(id="w3", **{"from": "QS1.2", "to": "M1.U1"}, number="103"),
                    Wire(id="w4", **{"from": "QS1.4", "to": "KM1.T1"}, number="104"),
                    Wire(id="w5", **{"from": "KM1.T2", "to": "M2.U1"}, number="105"),
                    Wire(id="w6", **{"from": "KM1.A1", "to": "M2.V1"}, number="106"),
                ],
            )
        ],
    )
    open_hits = _checks(proj, "open_ended_device", cat)
    refs_targets = {(f.ref, f.target) for f in open_hits}
    assert ("QS1", "5,6") in refs_targets
    assert ("KM1", "L3,T3") in refs_targets
    assert any(f.ref == "M1" and "U2" in f.target for f in open_hits)
    assert any(f.ref == "M2" and "W1" in f.target for f in open_hits)

    unconn = {f.ref for f in _checks(proj, "unconnected_device", cat)}
    assert "S1" in unconn
    assert "S2" not in unconn  # intentional spare excluded


def test_test_point_and_reference_copy_excluded_from_unconnected():
    cat = default_catalog()
    cat.devices["synth.test_point"] = Device(
        library_id="synth.test_point",
        id="test_point",
        name="Test Point",
        category="connection.test_point",
        pins=[PinDef(id="1", x=0, y=0)],
    )
    proj = Project(
        name="Exclusions",
        sheets=[
            Sheet(
                id="s1",
                title="S1",
                kind="schematic",
                components=[
                    Component(id="TP1", library_id="synth.test_point", x=40, y=40),
                    Component(
                        id="K1",
                        library_id="iec.contactors.coil",
                        x=100,
                        y=40,
                        properties={"accessory": "reference"},
                    ),
                ],
            )
        ],
    )
    unconn = _checks(proj, "unconnected_device", cat)
    assert unconn == []


def test_safety_test_pulse_flags_short_and_bypass_and_passes_clean_dual_channel():
    cat = default_catalog()

    def _base_components():
        return [
            Component(id="X2-1", library_id="iec.terminals.feed_through", x=20, y=20),
            Component(id="X2-2", library_id="iec.terminals.feed_through", x=20, y=200),
            Component(id="ES1", library_id="iec.operators.estop_2nc", x=70, y=50),
            Component(id="S1", library_id="iec.operators.pb_no", x=70, y=120),
            Component(id="KS1", library_id="iec.relays.safety_24vdc", x=160, y=40),
            Component(id="KM1", library_id="iec.contactors.coil", x=260, y=50),
            Component(id="H1", library_id="iec.operators.pilot_light", x=260, y=110),
        ]

    # Clean dual-channel wiring (with +24V on A1, 13, 23).
    clean = Project(
        name="SafetyClean",
        sheets=[
            Sheet(
                id="safety",
                title="Safety",
                kind="schematic",
                components=_base_components(),
                wires=[
                    Wire(id="w1", **{"from": "X2-1.B", "to": "KS1.A1"}, number="+24V", net="+24V"),
                    Wire(id="w2", **{"from": "KS1.A2", "to": "X2-2.B"}, number="0V", net="0V"),
                    Wire(id="w3", **{"from": "KS1.S11", "to": "ES1.11"}, number="S11"),
                    Wire(id="w4", **{"from": "ES1.12", "to": "KS1.S12"}, number="S12"),
                    Wire(id="w5", **{"from": "KS1.S21", "to": "ES1.21"}, number="S21"),
                    Wire(id="w6", **{"from": "ES1.22", "to": "KS1.S22"}, number="S22"),
                    Wire(id="w7", **{"from": "KS1.S33", "to": "S1.13"}, number="S33"),
                    Wire(id="w8", **{"from": "S1.14", "to": "KS1.S34"}, number="S34"),
                    Wire(id="w9", **{"from": "X2-1.B", "to": "KS1.13"}, number="+24V", net="+24V"),
                    Wire(id="w10", **{"from": "KS1.14", "to": "KM1.A1"}, number="14"),
                    Wire(id="w11", **{"from": "KM1.A2", "to": "X2-2.B"}, number="0V", net="0V"),
                    Wire(id="w12", **{"from": "X2-1.B", "to": "KS1.23"}, number="+24V", net="+24V"),
                    Wire(id="w13", **{"from": "KS1.24", "to": "H1.X1"}, number="24"),
                    Wire(id="w14", **{"from": "H1.X2", "to": "X2-2.B"}, number="0V", net="0V"),
                ],
            )
        ],
    )
    assert _checks(clean, "safety_test_pulse", cat) == []

    # Faulty: S11, S21 (via ES1.21), and S33 tied to +24V.
    bad = clean.model_copy(deep=True)
    bad.sheets[0].wires.extend(
        [
            Wire(id="wb1", **{"from": "X2-1.B", "to": "KS1.S11"}, number="+24V", net="+24V"),
            Wire(id="wb2", **{"from": "X2-1.B", "to": "ES1.21"}, number="+24V", net="+24V"),
            Wire(id="wb3", **{"from": "X2-1.B", "to": "KS1.S33"}, number="+24V", net="+24V"),
        ]
    )
    hits = _checks(bad, "safety_test_pulse", cat)
    targets = {f.target for f in hits}
    assert {"S11", "S21", "S33"} <= targets
    assert all(f.severity == "error" for f in hits)
    assert "13" not in targets and "23" not in targets

    # Faulty: S11-S12 bridged and S33-S34 bypassed.
    bridged = clean.model_copy(deep=True)
    bridged.sheets[0].wires.extend(
        [
            Wire(id="wj1", **{"from": "KS1.S11", "to": "KS1.S12"}, number="J1"),
            Wire(id="wj2", **{"from": "KS1.S33", "to": "KS1.S34"}, number="J2"),
        ]
    )
    btargets = {f.target for f in _checks(bridged, "safety_test_pulse", cat)}
    assert "S11-S12" in btargets
    assert "S33-S34" in btargets


def test_bom_to_layout_omissions_distinguish_door_and_panel():
    cat = default_catalog()
    cat.devices["synth.door_disc"] = Device(
        library_id="synth.door_disc",
        id="door_disc",
        name="Door Disconnect",
        category="protection.disconnect",
        panel=PanelFootprint(width_mm=65, height_mm=65, depth_mm=30, din_rail=False, in_panel=False, mount="door"),
    )
    proj = Project(
        name="BomLayout",
        sheets=[
            Sheet(
                id="sch",
                title="Schematic",
                kind="schematic",
                components=[
                    Component(id="QS1", library_id="synth.door_disc", x=40, y=40),
                    Component(id="CB1", library_id="iec.breakers.mcb_1p_16a", x=100, y=40),
                    Component(id="H1", library_id="iec.operators.pilot_light", x=160, y=40),
                ],
            ),
            Sheet(id="panel", title="Backplate", kind="panel_layout", components=[]),
            Sheet(
                id="door",
                title="Door",
                kind="door_layout",
                components=[Component(id="QS1", library_id="synth.door_disc", x=40, y=40)],
            ),
        ],
    )
    missing_panel = {f.ref for f in _checks(proj, "missing_panel", cat)}
    missing_door = {f.ref for f in _checks(proj, "missing_door", cat)}
    assert missing_panel == {"CB1"}
    assert "QS1" not in missing_panel
    assert "QS1" not in missing_door
    assert missing_door == {"H1"}


def test_symmetric_outgoing_power_chain_not_flagged():
    cat = default_catalog()

    def _proj(extra_wires: list[Wire]) -> Project:
        return Project(
            name="OutgoingChain",
            sheets=[
                Sheet(
                    id="pwr",
                    title="Power",
                    kind="schematic",
                    components=[
                        Component(id="K1", library_id="iec.contactors.ac3_9a", x=40, y=40),
                        Component(id="F1", library_id="iec.protection.overload_9a", x=40, y=120),
                        Component(id="M1", library_id="iec.loads.motor_3ph", x=140, y=120),
                    ],
                    wires=[
                        Wire(id="w1", **{"from": "K1.T1", "to": "F1.1"}, number="101"),
                        Wire(id="w2", **{"from": "K1.T2", "to": "F1.3"}, number="102"),
                        Wire(id="w3", **{"from": "K1.T3", "to": "F1.5"}, number="103"),
                        *extra_wires,
                    ],
                )
            ],
        )

    clean = _proj([])
    f1_clean = [f for f in _checks(clean, "open_ended_device", cat) if f.ref == "F1"]
    assert f1_clean == []

    partial = _proj([Wire(id="w4", **{"from": "F1.2", "to": "M1.U1"}, number="201")])
    f1_partial = [f for f in _checks(partial, "open_ended_device", cat) if f.ref == "F1"]
    assert {f.target for f in f1_partial} == {"4", "6"}
