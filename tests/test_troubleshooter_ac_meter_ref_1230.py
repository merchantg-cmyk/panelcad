"""Regression tests for domain-aware AC/DC meter references in the troubleshooter."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad.api.session import Session
from panelcad.convert.engine import convert_standard
from panelcad.core.digital_twin import _default_fault_scenarios
from panelcad.core.focus_view import FocusMode, build_focus_plan
from panelcad.core.models import Component, Project, Sheet, TitleBlock, Wire
from panelcad.core.troubleshoot import (
    checkpoints,
    circuit_for,
    citation_errors,
    prose_violations,
)
from panelcad.examples.panels import EXAMPLE_PANELS, example_panel_path
from panelcad.library.catalog import Catalog

ROOT = Path(__file__).resolve().parents[1]
DOL_STARTER = ROOT / "examples" / "dol_starter.pcad.yaml"


def _catalog() -> Catalog:
    return Catalog.load_builtin()


def _make_project(sheets: list[Sheet], catalog: Catalog, *, name: str = "Synthetic Panel") -> Project:
    for sheet in sheets:
        for comp in sheet.components:
            assert catalog.get(comp.library_id) is not None
    return Project(
        name=name,
        title_block=TitleBlock(standard="IEC", rail_hot="L1", rail_return="L2"),
        sheets=sheets,
    )


def _assert_check_consistency(project: Project, catalog, payload: dict) -> None:
    assert citation_errors(project, payload, catalog) == []
    assert prose_violations(payload) == []
    for check in payload["checks"]:
        if check["energized"] != "LIVE":
            continue
        leads = str(check.get("meter_leads") or "")
        instruction = str(check.get("instruction") or "")
        assert leads, f"empty meter_leads on {check['id']}"
        assert leads in instruction, f"{leads!r} missing from {instruction!r}"
        expected = check.get("expected") or {}
        if not expected.get("needs_info") and expected.get("text"):
            assert str(expected["text"]) in instruction, (
                f"{expected['text']!r} missing from {instruction!r}"
            )


def _live_checks(payload: dict) -> list[dict]:
    return [row for row in payload["checks"] if row["energized"] == "LIVE"]


def test_three_phase_480v_references_sibling_phase_not_0vdc() -> None:
    """480V 3-phase motor feeder checks measure phase-to-phase expecting 480 VAC."""

    catalog = _catalog()
    power = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=40, y=30),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=40, y=90),
            Component(id="M1", library_id="iec.loads.motor_3ph", x=40, y=160),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=220, y=40),
            Component(id="X1-1", library_id="iec.terminals.x_2p5", x=280, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=280, y=80),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="K1.L1", net="480V_L1", number="1"),
            Wire(id="w2", frm="Q1.4", to="K1.L2", net="480V_L2", number="2"),
            Wire(id="w3", frm="Q1.6", to="K1.L3", net="480V_L3", number="3"),
            Wire(id="w4", frm="K1.T1", to="M1.U1", net="480V_U1", number="4"),
            Wire(id="w5", frm="K1.T2", to="M1.V1", net="480V_V1", number="5"),
            Wire(id="w6", frm="K1.T3", to="M1.W1", net="480V_W1", number="6"),
            Wire(id="w7", frm="G1.plus", to="X1-1.A", net="24VDC", number="201"),
            Wire(id="w8", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    project = _make_project([power], catalog)
    payload = checkpoints(project, catalog, "M1", "motor_trips")
    _assert_check_consistency(project, catalog, payload)

    live = _live_checks(payload)
    by_dev_pin = {(c["device"], c["terminal"]): c for c in live}

    assert by_dev_pin[("Q1", "2")]["meter_leads"] == "wire 1 to wire 2"
    assert by_dev_pin[("Q1", "4")]["meter_leads"] == "wire 2 to wire 3"
    assert by_dev_pin[("Q1", "6")]["meter_leads"] == "wire 3 to wire 1"
    assert by_dev_pin[("M1", "U1")]["meter_leads"] == "wire 4 to wire 5"
    assert by_dev_pin[("M1", "V1")]["meter_leads"] == "wire 5 to wire 6"
    assert by_dev_pin[("M1", "W1")]["meter_leads"] == "wire 6 to wire 4"
    for check in live:
        assert "0vdc" not in check["meter_leads"].casefold()
        assert check["expected"]["needs_info"] is False
        assert check["expected"]["text"] == "480 VAC"
        assert check["expected"]["volts"] == 480.0


def test_120vac_control_hot_references_own_secondary_neutral_not_0vdc() -> None:
    """120VAC control circuit hot wires reference their own secondary neutral, even with 0VDC present."""

    catalog = _catalog()
    power = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(
                id="T1",
                library_id="iec.power.control_transformer",
                x=60,
                y=40,
                properties={"primary_voltage": "480V", "secondary": "120VAC"},
            ),
            Component(id="PB1", library_id="iec.operators.pb_nc", x=120, y=40),
            Component(id="PB2", library_id="iec.operators.pb_no", x=180, y=40),
            Component(id="CR1", library_id="iec.relays.cr", x=240, y=40),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=320, y=40),
            Component(id="X1-1", library_id="iec.terminals.x_2p5", x=380, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=380, y=80),
        ],
        wires=[
            Wire(id="w1", frm="T1.X1", to="PB1.11", net="120VAC_X1", number="100"),
            Wire(id="w2", frm="PB1.12", to="PB2.13", net="120VAC_STOP", number="101"),
            Wire(id="w3", frm="PB2.14", to="CR1.A1", net="120VAC_CR1", number="102"),
            Wire(id="w4", frm="CR1.A2", to="T1.X2", net="120VAC_N", number="100N"),
            Wire(id="w5", frm="G1.plus", to="X1-1.A", net="24VDC", number="201"),
            Wire(id="w6", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    project = _make_project([power], catalog)

    circ = circuit_for(project, catalog, "CR1")
    assert circ["control"]["return"]["name"] == "120VAC_N"
    assert circ["control"]["return"]["wire"] == "100N"

    payload = checkpoints(project, catalog, "CR1", "motor_wont_start")
    _assert_check_consistency(project, catalog, payload)
    live = _live_checks(payload)
    assert len(live) >= 2
    for check in live:
        assert "0vdc" not in check["meter_leads"].casefold()
        assert "wire 100N" in check["meter_leads"]
        assert check["expected"]["needs_info"] is False
        assert check["expected"]["text"] == "120 VAC"
        assert check["expected"]["volts"] == 120.0


def test_two_ac_secondaries_keep_separate_neutrals() -> None:
    """Separate 120VAC and 24VAC transformer secondaries each reference their own neutral."""

    catalog = _catalog()
    sheet = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(
                id="T1",
                library_id="iec.power.control_transformer",
                x=60,
                y=40,
                properties={"secondary": "120VAC"},
            ),
            Component(
                id="T2",
                library_id="iec.power.control_transformer",
                x=60,
                y=140,
                properties={"secondary": "24VAC"},
            ),
            Component(id="CR1", library_id="iec.relays.cr", x=180, y=40),
            Component(id="CR2", library_id="iec.relays.cr", x=180, y=140),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=280, y=40),
            Component(id="X1-1", library_id="iec.terminals.x_2p5", x=340, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=340, y=80),
        ],
        wires=[
            Wire(id="w1", frm="T1.X1", to="CR1.A1", net="120VAC_HOT", number="100"),
            Wire(id="w2", frm="CR1.A2", to="T1.X2", net="120VAC_N", number="100N"),
            Wire(id="w3", frm="T2.X1", to="CR2.A1", net="24VAC_HOT", number="240"),
            Wire(id="w4", frm="CR2.A2", to="T2.X2", net="24VAC_N", number="240N"),
            Wire(id="w5", frm="G1.plus", to="X1-1.A", net="24VDC", number="201"),
            Wire(id="w6", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    project = _make_project([sheet], catalog)

    c1 = checkpoints(project, catalog, "CR1", "no_control_power")
    c2 = checkpoints(project, catalog, "CR2", "no_control_power")
    _assert_check_consistency(project, catalog, c1)
    _assert_check_consistency(project, catalog, c2)

    live_1 = _live_checks(c1)
    live_2 = _live_checks(c2)
    assert live_1
    assert live_2
    for row in live_1:
        assert row["meter_leads"] == "wire 100 to wire 100N"
        assert row["expected"]["text"] == "120 VAC"
    for row in live_2:
        assert row["meter_leads"] == "wire 240 to wire 240N"
        assert row["expected"]["text"] == "24 VAC"


def test_120vac_neutral_never_claims_120vac_to_0vdc() -> None:
    """AC neutral checks measure hot-to-neutral, bonded-to-ground (0 VAC), or unknown — never to 0VDC."""

    catalog = _catalog()

    # Case 1: Paired hot + neutral on transformer and PSU (like shipped examples).
    sheet_paired = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(
                id="T1",
                library_id="iec.power.control_transformer",
                x=60,
                y=40,
                properties={"primary_voltage": "480V", "secondary": "120VAC"},
            ),
            Component(id="FU3", library_id="iec.breakers.mcb_1p_16a", x=120, y=40),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=180, y=40),
            Component(id="X1-1", library_id="iec.terminals.x_2p5", x=240, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=240, y=80),
        ],
        wires=[
            Wire(id="w1", frm="T1.X1", to="FU3.1", net="120VAC_X1", number="100"),
            Wire(id="w2", frm="FU3.2", to="G1.L", net="120VAC_L", number="101"),
            Wire(id="w3", frm="T1.X2", to="G1.N", net="120VAC_N", number="100N"),
            Wire(id="w4", frm="G1.plus", to="X1-1.A", net="24VDC", number="201"),
            Wire(id="w5", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    proj_paired = _make_project([sheet_paired], catalog)
    t1_checks = checkpoints(proj_paired, catalog, "T1", "no_control_power")
    _assert_check_consistency(proj_paired, catalog, t1_checks)
    neutral_t1 = [c for c in _live_checks(t1_checks) if c["wire"] == "100N"]
    assert neutral_t1
    for row in neutral_t1:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert row["meter_leads"] in {"wire 100 to wire 100N", "wire 101 to wire 100N"}
        assert row["expected"]["text"] == "120 VAC"

    # Case 2: Grounded/bonded neutral with no hot wired -> expects 0 VAC to earth ground.
    sheet_bonded = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id="T1", library_id="iec.power.control_transformer", x=60, y=40),
            Component(id="PE1", library_id="iec.connection.ground", x=120, y=80),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=200, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=260, y=80),
        ],
        wires=[
            Wire(id="w1", frm="T1.X2", to="PE1.A", net="120VAC_N", number="100N"),
            Wire(id="w2", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    proj_bonded = _make_project([sheet_bonded], catalog)
    bonded_checks = checkpoints(proj_bonded, catalog, "T1", "no_control_power")
    _assert_check_consistency(proj_bonded, catalog, bonded_checks)
    bonded_n = [c for c in _live_checks(bonded_checks) if c["wire"] == "100N"]
    assert bonded_n
    for row in bonded_n:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert row["meter_leads"] == "wire 100N to earth ground"
        assert row["expected"]["volts"] == 0.0
        assert row["expected"]["text"] == "0 VAC"

    # Case 3: Isolated unbonded neutral (no hot, no PE bond, 0VDC present elsewhere) -> unknown ref.
    sheet_isolated = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id="T1", library_id="iec.power.control_transformer", x=60, y=40),
            Component(id="X1-3", library_id="iec.terminals.x_2p5", x=120, y=40),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=200, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=260, y=80),
        ],
        wires=[
            Wire(id="w1", frm="T1.X2", to="X1-3.A", net="120VAC_N", number="100N"),
            Wire(id="w2", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    proj_isolated = _make_project([sheet_isolated], catalog)
    iso_checks = checkpoints(proj_isolated, catalog, "T1", "no_control_power")
    _assert_check_consistency(proj_isolated, catalog, iso_checks)
    iso_n = [c for c in _live_checks(iso_checks) if c["wire"] == "100N"]
    assert iso_n
    for row in iso_n:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert "unknown" in row["meter_leads"].casefold()
        assert row["expected"]["needs_info"] is True
        assert row["expected"]["volts"] is None


def test_24vdc_circuits_still_reference_0vdc() -> None:
    """24VDC control circuits and DC power supplies continue referencing 0VDC / 0V."""

    catalog = _catalog()
    sheet = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=40, y=40),
            Component(id="S1", library_id="iec.operators.pb_no", x=120, y=40),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=200, y=40),
        ],
        wires=[
            Wire(id="w1", frm="G1.plus", to="S1.13", net="24VDC", number="201"),
            Wire(id="w2", frm="S1.14", to="K1.A1", net="24VDC_COIL", number="202"),
            Wire(id="w3", frm="K1.A2", to="G1.minus", net="0VDC", number="200"),
        ],
    )
    project = _make_project([sheet], catalog)
    payload = checkpoints(project, catalog, "K1", "motor_wont_start")
    _assert_check_consistency(project, catalog, payload)
    live = _live_checks(payload)
    assert live
    for row in live:
        assert row["meter_leads"].endswith("to 0VDC")
        assert row["expected"]["text"] == "24 VDC"
        assert row["expected"]["volts"] == 24.0

    # Also verify shipped dol_starter keeps 0V on DC control and uses phase-to-phase on power.
    dol = Session.open(DOL_STARTER)
    dol_pwr = dol.checkpoints("G1", "no_control_power")
    _assert_check_consistency(dol.project, dol.catalog, dol_pwr)
    g1_plus = next(c for c in _live_checks(dol_pwr) if c["device"] == "G1" and c["terminal"] == "plus")
    assert g1_plus["meter_leads"] == "G1 terminal plus to 0V"
    assert g1_plus["expected"]["text"] == "24 VDC"

    dol_m1 = dol.checkpoints("M1", "motor_trips")
    _assert_check_consistency(dol.project, dol.catalog, dol_m1)
    for row in _live_checks(dol_m1):
        assert "0v" not in row["meter_leads"].casefold()
        assert " to " in row["meter_leads"]


def test_unknown_reference_fallback_never_guesses_0vdc() -> None:
    """AC or isolated nets with no valid reference report unknown instead of guessing 0VDC."""

    catalog = _catalog()

    # 1. Single 120VAC hot wire with no AC neutral on the drawing, while 0VDC exists on another sheet.
    ac_sheet = Sheet(
        id="ac_only",
        title="AC Control",
        kind="schematic",
        components=[
            Component(id="FU1", library_id="iec.breakers.mcb_1p_16a", x=60, y=40),
            Component(id="X1-1", library_id="iec.terminals.x_2p5", x=120, y=40),
        ],
        wires=[
            Wire(id="w1", frm="FU1.2", to="X1-1.A", net="120VAC_HOT", number="100"),
        ],
    )
    dc_sheet = Sheet(
        id="dc_other",
        title="DC Power",
        kind="schematic",
        components=[
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=60, y=40),
            Component(id="X2-1", library_id="iec.terminals.x_2p5", x=120, y=40),
        ],
        wires=[
            Wire(id="w2", frm="G1.minus", to="X2-1.A", net="0VDC", number="200"),
        ],
    )
    proj_ac_missing_n = _make_project([ac_sheet, dc_sheet], catalog)
    res_ac = checkpoints(proj_ac_missing_n, catalog, "FU1", "no_control_power")
    _assert_check_consistency(proj_ac_missing_n, catalog, res_ac)
    live_ac = _live_checks(res_ac)
    assert live_ac
    for row in live_ac:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert "unknown" in row["meter_leads"].casefold()
        assert row["expected"]["needs_info"] is True
        assert row["expected"]["volts"] is None

    # 2. Single 480V phase wire with no sibling phase wired, while both 120VAC_N and 0VDC exist.
    single_480 = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=40, y=40),
            Component(id="X0-1", library_id="iec.terminals.x_2p5", x=100, y=40),
            Component(id="T1", library_id="iec.power.control_transformer", x=180, y=40),
            Component(id="G1", library_id="iec.power.psu_24v_5a", x=260, y=40),
            Component(id="X1-2", library_id="iec.terminals.x_2p5", x=320, y=80),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="X0-1.A", net="480V_L1", number="1"),
            Wire(id="w2", frm="T1.X1", to="G1.L", net="120VAC_L", number="100"),
            Wire(id="w3", frm="T1.X2", to="G1.N", net="120VAC_N", number="100N"),
            Wire(id="w4", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
        ],
    )
    proj_480_missing_sib = _make_project([single_480], catalog)
    res_480 = checkpoints(proj_480_missing_sib, catalog, "Q1", "motor_trips")
    _assert_check_consistency(proj_480_missing_sib, catalog, res_480)
    live_480 = _live_checks(res_480)
    assert live_480
    for row in live_480:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert "100n" not in row["meter_leads"].casefold()
        assert "unknown" in row["meter_leads"].casefold()
        assert row["expected"]["needs_info"] is True

    # 3. Unlabelled isolated wire with no rails or DC supply link, while 0VDC exists elsewhere.
    iso_sheet = Sheet(
        id="misc",
        title="Misc",
        kind="schematic",
        components=[
            Component(id="X9-1", library_id="iec.terminals.x_2p5", x=60, y=40),
            Component(id="X9-2", library_id="iec.terminals.x_2p5", x=120, y=40),
        ],
        wires=[
            Wire(id="w1", frm="X9-1.B", to="X9-2.A", net="SIG_ISO", number="901"),
        ],
    )
    proj_iso = _make_project([iso_sheet, dc_sheet], catalog)
    res_iso = checkpoints(proj_iso, catalog, "X9-1", "no_control_power")
    _assert_check_consistency(proj_iso, catalog, res_iso)
    live_iso = _live_checks(res_iso)
    assert live_iso
    for row in live_iso:
        assert "0vdc" not in row["meter_leads"].casefold()
        assert "unknown" in row["meter_leads"].casefold()
        assert row["expected"]["needs_info"] is True


@pytest.mark.parametrize("standard", ["IEC", "NEMA"])
@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_shipped_examples_iec_and_nema_have_valid_ac_meter_references(
    spec,
    standard: str,
    tmp_path: Path,
) -> None:
    """All 3 shipped examples (IEC & NEMA) have zero AC->0VDC or neutral->0VDC live checks."""

    src_path = example_panel_path(spec.id)
    if standard == "IEC":
        session = Session.open(src_path)
    else:
        nema_out = tmp_path / f"{spec.id}_nema.pcad.yaml"
        ws_out = tmp_path / f"{spec.id}_ws.json"
        convert_standard(Session.open(src_path), "NEMA", out=nema_out, workspace=ws_out)
        session = Session.open(nema_out)

    project = session.project
    catalog = session.catalog

    # Map wire numbers on schematic sheets to their drawing net names.
    wire_nets: dict[str, set[str]] = {}
    for sheet in project.sheets:
        if sheet.kind not in {"schematic", "io"}:
            continue
        for wire in sheet.wires:
            wn = str(wire.number or "").strip()
            net_name = str(wire.net or "").strip()
            if wn and net_name:
                wire_nets.setdefault(wn, set()).add(net_name)

    scenarios = _default_fault_scenarios(project, catalog)
    assert scenarios

    saw_480_phase_check = False
    saw_120_hot_check = False
    saw_120_neutral_check = False
    saw_24vdc_check = False

    for ref, symptom in scenarios:
        payload = checkpoints(project, catalog, ref, symptom)
        _assert_check_consistency(project, catalog, payload)

        for check in _live_checks(payload):
            leads = str(check["meter_leads"])
            leads_cf = leads.casefold()
            exp = check["expected"]
            wire_no = str(check.get("wire") or "")
            net_names = wire_nets.get(wire_no, set())
            net_blob = " ".join(sorted(net_names))

            is_480 = "480V" in net_blob
            is_vfd_out = any(n.startswith("VFD_") for n in net_names)
            is_120_neutral = any(n.endswith("_N") for n in net_names) or wire_no.upper().endswith("N")
            is_120_hot = "120VAC" in net_blob and not is_120_neutral
            is_pe = wire_no.upper() == "PE" or "PE" in net_names
            is_24vdc = "24VDC" in net_blob

            if is_480 or is_vfd_out or is_120_hot or is_120_neutral:
                assert "0vdc" not in leads_cf, f"{spec.id} [{standard}] {ref}:{symptom} {leads!r}"
                assert not leads_cf.endswith(" to 0v"), f"{spec.id} [{standard}] {ref}:{symptom} {leads!r}"

            if is_120_neutral:
                saw_120_neutral_check = True
                assert "0vdc" not in leads_cf, f"{spec.id} [{standard}] neutral references 0VDC: {leads!r}"
                assert " to " in leads
                assert wire_no in leads

            if is_pe:
                assert "0vdc" not in leads_cf, f"{spec.id} [{standard}] PE references 0VDC: {leads!r}"

            if is_480:
                saw_480_phase_check = True
                assert leads.startswith(f"wire {wire_no} to wire "), (
                    f"{spec.id} [{standard}] expected phase-to-phase leads, got {leads!r}"
                )
                assert exp["needs_info"] is False
                assert exp["text"] == "480 VAC"
                assert exp["volts"] == 480.0

            if is_vfd_out:
                assert leads.startswith(f"wire {wire_no} to wire "), (
                    f"{spec.id} [{standard}] expected phase-to-phase VFD leads, got {leads!r}"
                )

            if is_120_hot:
                saw_120_hot_check = True
                assert "0vdc" not in leads_cf
                assert "N" in leads, f"{spec.id} [{standard}] expected AC neutral ref, got {leads!r}"
                assert exp["needs_info"] is False
                assert exp["text"] == "120 VAC"
                assert exp["volts"] == 120.0

            if is_24vdc:
                saw_24vdc_check = True
                assert leads.endswith("to 0VDC"), f"{spec.id} [{standard}] expected 0VDC ref, got {leads!r}"
                assert exp["needs_info"] is False
                assert exp["text"] == "24 VDC"

    assert saw_480_phase_check, f"{spec.id} [{standard}] missing 480V phase checks"
    assert saw_120_hot_check, f"{spec.id} [{standard}] missing 120VAC hot checks"
    assert saw_120_neutral_check, f"{spec.id} [{standard}] missing 120VAC neutral checks"
    assert saw_24vdc_check, f"{spec.id} [{standard}] missing 24VDC checks"

    # Focus View diagnosis must also propagate the corrected meter leads.
    t1_plan = build_focus_plan(
        project,
        catalog,
        kind="component",
        target="T1",
        symptom="no_control_power",
        mode=FocusMode.FAULT_PATH,
    )
    tps = t1_plan["diagnosis"]["test_points"]
    assert tps
    for tp in tps:
        assert "0vdc" not in str(tp["meter_leads"]).casefold()


@pytest.mark.parametrize("same_sheet", [True, False], ids=["same_sheet", "cross_sheet"])
def test_isolated_120vac_hot_never_guesses_unrelated_t1_neutral(same_sheet: bool) -> None:
    """Isolated 120VAC hot alongside an unrelated T1/100N reports unknown reference, never 100N."""

    catalog = _catalog()
    t1_components = [
        Component(
            id="T1",
            library_id="iec.power.control_transformer",
            x=60,
            y=40,
            properties={"primary_voltage": "480V", "secondary": "120VAC"},
        ),
        Component(id="G1", library_id="iec.power.psu_24v_5a", x=160, y=40),
        Component(id="X1-2", library_id="iec.terminals.x_2p5", x=220, y=80),
    ]
    t1_wires = [
        Wire(id="w1", frm="T1.X1", to="G1.L", net="120VAC_L", number="100"),
        Wire(id="w2", frm="T1.X2", to="G1.N", net="120VAC_N", number="100N"),
        Wire(id="w3", frm="G1.minus", to="X1-2.A", net="0VDC", number="200"),
    ]
    iso_components = [
        Component(id="FU9", library_id="iec.breakers.mcb_1p_16a", x=60, y=160),
        Component(id="X9-1", library_id="iec.terminals.x_2p5", x=140, y=160),
    ]
    iso_wires = [
        Wire(id="w9", frm="FU9.2", to="X9-1.A", net="120VAC_ISO", number="301"),
    ]

    if same_sheet:
        sheets = [
            Sheet(
                id="power",
                title="Power",
                kind="schematic",
                components=t1_components + iso_components,
                wires=t1_wires + iso_wires,
            )
        ]
    else:
        sheets = [
            Sheet(id="power", title="Power", kind="schematic", components=t1_components, wires=t1_wires),
            Sheet(id="aux", title="Aux AC", kind="schematic", components=iso_components, wires=iso_wires),
        ]

    project = _make_project(sheets, catalog)

    # T1's own connected secondary still resolves to 100N.
    t1_checks = checkpoints(project, catalog, "T1", "no_control_power")
    _assert_check_consistency(project, catalog, t1_checks)
    t1_hot = [c for c in _live_checks(t1_checks) if c["wire"] == "100"]
    assert t1_hot
    for row in t1_hot:
        assert row["meter_leads"] == "wire 100 to wire 100N"
        assert row["expected"]["text"] == "120 VAC"

    # Isolated FU9 / X9-1 (wire 301) has no neutral of its own -> must report unknown reference.
    res_iso = checkpoints(project, catalog, "FU9", "no_control_power")
    _assert_check_consistency(project, catalog, res_iso)
    live_iso = _live_checks(res_iso)
    assert live_iso
    for row in live_iso:
        leads_cf = row["meter_leads"].casefold()
        assert "100n" not in leads_cf
        assert "0vdc" not in leads_cf
        assert "unknown" in leads_cf
        assert row["expected"]["needs_info"] is True
        assert row["expected"]["volts"] is None

    circ_iso = circuit_for(project, catalog, "FU9")
    assert circ_iso["control"]["return"] == {"name": "", "wire": ""}


@pytest.mark.parametrize("same_sheet", [True, False], ids=["same_sheet", "cross_sheet"])
def test_separate_24vdc_supply_without_minus_never_guesses_other_supply_0vdc(same_sheet: bool) -> None:
    """Separate 24VDC supply G2 with minus undrawn never references G1's 0VDC_1."""

    catalog = _catalog()
    g1_components = [
        Component(id="G1", library_id="iec.power.psu_24v_5a", x=60, y=40),
        Component(id="X1-1", library_id="iec.terminals.x_2p5", x=140, y=40),
        Component(id="X1-2", library_id="iec.terminals.x_2p5", x=140, y=80),
    ]
    g1_wires = [
        Wire(id="w1", frm="G1.plus", to="X1-1.A", net="24VDC_1", number="201"),
        Wire(id="w2", frm="G1.minus", to="X1-2.A", net="0VDC_1", number="200"),
    ]
    g2_components = [
        Component(id="G2", library_id="iec.power.psu_24v_5a", x=60, y=160),
        Component(id="X8-1", library_id="iec.terminals.x_2p5", x=140, y=160),
    ]
    g2_wires = [
        Wire(id="w8", frm="G2.plus", to="X8-1.A", net="24VDC_2", number="401"),
    ]

    if same_sheet:
        sheets = [
            Sheet(
                id="power",
                title="Power",
                kind="schematic",
                components=g1_components + g2_components,
                wires=g1_wires + g2_wires,
            )
        ]
    else:
        sheets = [
            Sheet(id="dc1", title="DC Supply 1", kind="schematic", components=g1_components, wires=g1_wires),
            Sheet(id="dc2", title="DC Supply 2", kind="schematic", components=g2_components, wires=g2_wires),
        ]

    project = _make_project(sheets, catalog)

    # G1 still resolves to its own 0VDC_1.
    g1_checks = checkpoints(project, catalog, "G1", "no_control_power")
    _assert_check_consistency(project, catalog, g1_checks)
    g1_plus = [c for c in _live_checks(g1_checks) if c["wire"] == "201"]
    assert g1_plus
    for row in g1_plus:
        assert row["meter_leads"] == "wire 201 to 0VDC_1"
        assert row["expected"]["text"] == "24 VDC"

    # G2 has no minus drawn -> must report unknown reference, never 0VDC_1.
    g2_checks = checkpoints(project, catalog, "G2", "no_control_power")
    _assert_check_consistency(project, catalog, g2_checks)
    live_g2 = _live_checks(g2_checks)
    assert live_g2
    for row in live_g2:
        leads_cf = row["meter_leads"].casefold()
        assert "0vdc" not in leads_cf
        assert "200" not in leads_cf
        assert "unknown" in leads_cf
        assert row["expected"]["needs_info"] is True
        assert row["expected"]["volts"] is None

    circ_g2 = circuit_for(project, catalog, "G2")
    assert circ_g2["control"]["return"] == {"name": "", "wire": ""}


def test_isolated_circuits_never_guess_unrelated_same_sheet_ladder_rail() -> None:
    """An isolated AC hot or unlabelled circuit never guesses an unrelated L2 rail on the same sheet."""

    catalog = _catalog()
    sheet = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(id="CR1", library_id="iec.relays.cr", x=120, y=40),
            Component(id="FU9", library_id="iec.breakers.mcb_1p_16a", x=60, y=140),
            Component(id="X9-1", library_id="iec.terminals.x_2p5", x=140, y=140),
            Component(id="X9-2", library_id="iec.terminals.x_2p5", x=60, y=200),
            Component(id="X9-3", library_id="iec.terminals.x_2p5", x=140, y=200),
        ],
        wires=[
            Wire(id="w1", frm="L1", to="CR1.A1", net="120VAC_L1", number="101"),
            Wire(id="w2", frm="CR1.A2", to="L2", net="120VAC_L2", number="102"),
            Wire(id="w9", frm="FU9.2", to="X9-1.A", net="120VAC_ISO", number="301"),
            Wire(id="w10", frm="X9-2.B", to="X9-3.A", net="SIG_ISO", number="902"),
        ],
    )
    project = _make_project([sheet], catalog)

    # Connected ladder circuit CR1 still resolves to L2.
    cr1_checks = checkpoints(project, catalog, "CR1", "no_control_power")
    _assert_check_consistency(project, catalog, cr1_checks)
    cr1_live = _live_checks(cr1_checks)
    assert cr1_live
    for row in cr1_live:
        assert row["meter_leads"] == "wire 101 to L2"
        assert row["expected"]["text"] == "120 VAC"

    # Isolated 120VAC hot and isolated unlabelled circuit must never guess L2.
    for ref in ("FU9", "X9-2"):
        res = checkpoints(project, catalog, ref, "no_control_power")
        _assert_check_consistency(project, catalog, res)
        live = _live_checks(res)
        assert live
        for row in live:
            leads_cf = row["meter_leads"].casefold()
            assert "l2" not in leads_cf
            assert "unknown" in leads_cf
            assert row["expected"]["needs_info"] is True
            assert row["expected"]["volts"] is None
        circ = circuit_for(project, catalog, ref)
        assert circ["control"]["return"] == {"name": "", "wire": ""}
