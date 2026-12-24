"""VFD E-stop safety wiring (STO / upstream line contactor) and ERC check tests."""

from __future__ import annotations

from panelcad import Session
from panelcad.core.checks import CHECK_IDS, STRUCTURAL_CHECKS
from panelcad.core.models import Device, PinDef
from panelcad.gui.problems import check_label


def _vfd_estop_rows(session: Session) -> list[dict[str, str]]:
    return [
        row
        for row in session.design_checks()
        if row["check"] == "vfd_estop_not_safety_rated"
    ]


def _by_check(session: Session, check: str) -> list[dict[str, str]]:
    return [row for row in session.design_checks() if row["check"] == check]


def _sheet_networks(sheet):
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for wire in sheet.wires:
        ra, rb = find(wire.frm), find(wire.to)
        if ra != rb:
            parent[rb] = ra
    return find


def test_vfd_estop_check_registered_and_labeled() -> None:
    assert "vfd_estop_not_safety_rated" in CHECK_IDS
    assert "vfd_estop_not_safety_rated" not in STRUCTURAL_CHECKS
    assert check_label("vfd_estop_not_safety_rated") == "VFD E-stop not safety rated"


def test_generated_generic_vfd_with_line_contactor_opens_contactor_coil() -> None:
    for standard in ("NEMA/ANSI", "IEC"):
        s = Session.create(f"VFD Line Contactor {standard}")
        s.set_title_block(standard=standard)
        result = s.insert_circuit(
            kind="vfd",
            drive="generic_1k5",
            line_contactor=True,
            control="local",
        )
        assert result.get("control_sheet")
        power_sheet = s.sheet(result["sheet"])
        ctrl_sheet = s.sheet(result["control_sheet"])

        drive_id = next(c["id"] for c in result["components"] if c["role"] == "drive")
        contactor_id = next(c["id"] for c in result["components"] if c["role"] == "contactor")
        estop_id = next(c["id"] for c in result["components"] if c["role"] == "estop")

        # E-stop lives on the control sheet in series with the line contactor coil.
        assert any(c.id == estop_id for c in ctrl_sheet.components)
        assert any(c.id == contactor_id for c in ctrl_sheet.components)
        assert not any(c.id == estop_id for c in power_sheet.components)

        # Drive COM/DI1 run circuit uses stop/start only (not E-stop).
        power_wires = [(w.frm, w.to) for w in power_sheet.wires]
        assert any(f"{drive_id}.COM" in pair for pair in power_wires)
        assert any(f"{drive_id}.DI1" in pair for pair in power_wires)
        assert not any(
            end.startswith(f"{estop_id}.") for pair in power_wires for end in pair
        )

        # No unsafe VFD E-stop, no unwired contactor coil, and no coil voltage mismatch.
        assert _vfd_estop_rows(s) == []
        assert _by_check(s, "unwired_coil") == []
        assert _by_check(s, "coil_voltage_mismatch") == []

        # Single undo cleanly removes the circuit.
        assert s.undo()
        assert s.sheet().components == []


def test_generated_generic_vfd_without_line_contactor_is_safe() -> None:
    s = Session.create("Generic VFD Auto Line Contactor")
    result = s.insert_circuit(
        kind="vfd",
        drive="generic_1k5",
        line_contactor=False,
        control="local",
    )
    assert result.get("control_sheet")
    power_sheet = s.sheet(result["sheet"])
    ctrl_sheet = s.sheet(result["control_sheet"])

    drive_id = next(c["id"] for c in result["components"] if c["role"] == "drive")
    contactor_id = next(c["id"] for c in result["components"] if c["role"] == "contactor")
    estop_id = next(c["id"] for c in result["components"] if c["role"] == "estop")

    # Non-STO drive adds an upstream line contactor whose coil is opened by E-stop.
    assert any(c.id == estop_id for c in ctrl_sheet.components)
    assert any(c.id == contactor_id for c in ctrl_sheet.components)
    assert not any(c.id == estop_id for c in power_sheet.components)
    power_wires = [(w.frm, w.to) for w in power_sheet.wires]
    assert any(f"{drive_id}.COM" in pair for pair in power_wires)
    assert any(f"{drive_id}.DI1" in pair for pair in power_wires)
    assert not any(end.startswith(f"{estop_id}.") for pair in power_wires for end in pair)
    assert _vfd_estop_rows(s) == []
    assert _by_check(s, "unwired_coil") == []
    assert _by_check(s, "coil_voltage_mismatch") == []

    # Single undo removes the whole generated circuit cleanly.
    assert s.undo()
    assert s.sheet().components == []

    # Power-only VFD (no local control / no E-stop) does not add a line contactor and is not flagged.
    power_only = Session.create("VFD Power Only")
    po_res = power_only.insert_circuit(kind="vfd", drive="generic_1k5", control="none")
    assert not any(c["role"] == "contactor" for c in po_res["components"])
    assert _vfd_estop_rows(power_only) == []


def test_all_generated_vfd_local_control_circuits_are_safe() -> None:
    cases = [
        ("NEMA/ANSI", dict(kind="vfd", drive="generic_1k5", line_contactor=False, control="local")),
        ("NEMA/ANSI", dict(kind="vfd", drive="generic_1k5", line_contactor=True, control="local")),
        ("IEC", dict(kind="vfd", drive="generic_1k5", line_contactor=False, control="local")),
        ("IEC", dict(kind="vfd", drive="generic_1k5", line_contactor=True, control="local")),
        ("NEMA/ANSI", dict(kind="vfd", drive="gs20_0p5", line_contactor=False, control="local")),
        ("IEC", dict(kind="vfd", drive="gs20_0p5", line_contactor=False, control="local")),
        ("NEMA/ANSI", dict(kind="vfd", drive="es1_0p75", line_contactor=False, control="local")),
        ("IEC", dict(kind="vfd", drive="es1_0p75", line_contactor=False, control="local")),
        (
            "NEMA/ANSI",
            dict(
                kind="vfd",
                drive="generic_1k5",
                manufacturer="Yaskawa",
                fla=4.8,
                voltage=480,
                line_contactor=False,
                control="local",
            ),
        ),
        (
            "NEMA/ANSI",
            dict(kind="plc_motor", starter="vfd", drive="generic_1k5", control="local"),
        ),
    ]
    for standard, kwargs in cases:
        s = Session.create(f"Safe VFD {standard} {kwargs}")
        s.set_title_block(standard=standard)
        s.insert_circuit(**kwargs)
        assert _vfd_estop_rows(s) == [], (standard, kwargs)
        assert _by_check(s, "unwired_coil") == [], (standard, kwargs)
        assert _by_check(s, "dangling_wire") == [], (standard, kwargs)


def test_generated_ga500_uses_h1_h2_and_is_not_flagged() -> None:
    s = Session.create("GA500 STO")
    result = s.insert_circuit(
        kind="vfd",
        drive="generic_1k5",
        manufacturer="Yaskawa",
        fla=4.8,
        voltage=480,
        line_contactor=False,
        control="local",
    )
    sheet = s.sheet(result["sheet"])
    drive = next(c for c in sheet.components if c.properties.get("role") == "drive")
    estop = next(c for c in sheet.components if c.properties.get("role") == "estop")
    assert drive.library_id.endswith("drives.ga500")
    find = _sheet_networks(sheet)
    assert find(f"{estop.id}.11") == find(f"{drive.id}.H1")
    assert find(f"{estop.id}.21") == find(f"{drive.id}.H2")
    assert find(f"{estop.id}.12") == find(f"{drive.id}.HC")
    assert find(f"{estop.id}.22") == find(f"{drive.id}.HC")
    assert _vfd_estop_rows(s) == []


def test_circuit_builder_sto_drive_symbol_wires_estop_to_sto(monkeypatch) -> None:
    from panelcad.core import circuit_builder

    patched = dict(circuit_builder.DRIVES)
    patched["ga500_direct"] = {
        "library_id": "iec.drives.ga500",
        "phases": 3,
        "line": ("L1", "L2", "L3"),
        "motor": ("U", "V", "W"),
        "run": "S1",
        "common": "SN",
        "kw": 1.5,
        "hp": None,
    }
    monkeypatch.setattr(circuit_builder, "DRIVES", patched)

    s = Session.create("Direct STO VFD")
    result = s.insert_circuit(kind="vfd", drive="ga500_direct", control="local")
    sheet = s.sheet(result["sheet"])
    drive = next(c for c in sheet.components if c.properties.get("role") == "drive")
    estop = next(c for c in sheet.components if c.properties.get("role") == "estop")
    find = _sheet_networks(sheet)
    assert find(f"{estop.id}.11") == find(f"{drive.id}.H1")
    assert find(f"{estop.id}.21") == find(f"{drive.id}.H2")
    assert find(f"{estop.id}.12") == find(f"{drive.id}.HC")
    assert find(f"{estop.id}.22") == find(f"{drive.id}.HC")
    assert find(f"{drive.id}.H1") != find(f"{drive.id}.S1")
    assert _vfd_estop_rows(s) == []


def test_hand_built_estop_only_on_run_input_is_flagged() -> None:
    # 1) Generic VFD: E-stop only breaks COM -> DI1.
    s = Session.create("Hand Run Only")
    s.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=40)
    s.place("nema.operators.estop", ref="ES1", x=120, y=50)
    s.place("nema.operators.pb_nc", ref="PB1", x=160, y=50)
    s.place("nema.operators.pb_no", ref="PB2", x=200, y=50)
    s.wire("VFD1.COM", "ES1.1", net="COM")
    s.wire("ES1.2", "PB1.1", net="ES")
    s.wire("PB1.2", "PB2.3", net="STOP")
    s.wire("PB2.4", "VFD1.DI1", net="RUN")
    rows = _vfd_estop_rows(s)
    assert len(rows) == 1
    assert rows[0]["ref"] == "VFD1"
    assert rows[0]["target"] == "ES1"

    # 2) GA500 where E-stop was mistakenly placed in S1 run input instead of H1/H2.
    ga_bad = Session.create("Hand GA500 Wrong")
    ga_bad.place("nema.drives.ga500", ref="VFD1", x=40, y=40)
    ga_bad.place("nema.operators.estop", ref="ES1", x=140, y=50)
    ga_bad.wire("VFD1.SN", "ES1.1", net="SN")
    ga_bad.wire("ES1.2", "VFD1.S1", net="RUN")
    ga_rows = _vfd_estop_rows(ga_bad)
    assert len(ga_rows) == 1
    assert ga_rows[0]["ref"] == "VFD1"

    # 3) Generic VFD with an upstream contactor whose coil is NOT opened by E-stop.
    unwired_lc = Session.create("Contactor Without Estop")
    unwired_lc.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=20)
    unwired_lc.place("nema.contactors.ac3_9a", ref="M1", x=40, y=100)
    unwired_lc.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=190)
    unwired_lc.place("nema.power.psu_24v_5a", ref="PS1", x=200, y=20)
    unwired_lc.place("nema.operators.estop", ref="ES1", x=140, y=200)
    unwired_lc.wire("CB1.2", "M1.L1", net="L1")
    unwired_lc.wire("M1.T1", "VFD1.L1", net="T1")
    unwired_lc.wire("PS1.plus", "M1.A1", net="24V")
    unwired_lc.wire("M1.A2", "PS1.minus", net="0V")
    unwired_lc.wire("VFD1.COM", "ES1.1", net="COM")
    unwired_lc.wire("ES1.2", "VFD1.DI1", net="RUN")
    assert len(_vfd_estop_rows(unwired_lc)) == 1


def test_hand_built_sto_and_input_contactor_estop_not_flagged() -> None:
    # 1) Hand-built GA500 with 2NC E-stop on H1/H2/HC.
    sto_s = Session.create("Hand GA500 STO")
    sto_s.place("nema.drives.ga500", ref="VFD1", x=40, y=40)
    sto_s.place("nema.operators.estop_2nc", ref="ES1", x=140, y=90)
    sto_s.place("nema.operators.pb_no", ref="PB1", x=140, y=40)
    sto_s.wire("VFD1.H1", "ES1.11", net="SD1")
    sto_s.wire("VFD1.H2", "ES1.21", net="SD2")
    sto_s.wire("VFD1.HC", "ES1.12", net="HC")
    sto_s.wire("ES1.22", "ES1.12", net="HC")
    sto_s.wire("VFD1.SN", "PB1.3", net="SN")
    sto_s.wire("PB1.4", "VFD1.S1", net="RUN")
    assert _vfd_estop_rows(sto_s) == []

    # 2) Hand-built custom drive with STO1/STO2/STO_COM.
    custom = Session.create("Hand Custom STO")
    custom.catalog.devices["synth.vfd_sto"] = Device(
        library_id="synth.vfd_sto",
        id="vfd_sto",
        name="VFD with STO",
        category="drive.vfd",
        ref_prefix="VFD",
        pins=[
            PinDef(id="L1", x=10, y=0, side="top", electrical="power"),
            PinDef(id="L2", x=20, y=0, side="top", electrical="power"),
            PinDef(id="L3", x=30, y=0, side="top", electrical="power"),
            PinDef(id="U", x=10, y=60, side="bottom", electrical="power"),
            PinDef(id="V", x=20, y=60, side="bottom", electrical="power"),
            PinDef(id="W", x=30, y=60, side="bottom", electrical="power"),
            PinDef(id="DI1", x=50, y=15, side="right", electrical="input"),
            PinDef(id="COM", x=50, y=25, side="right", electrical="input"),
            PinDef(id="STO1", x=50, y=35, side="right", electrical="input"),
            PinDef(id="STO2", x=50, y=45, side="right", electrical="input"),
            PinDef(id="STO_COM", x=50, y=55, side="right", electrical="input"),
        ],
    )
    custom.place("synth.vfd_sto", ref="VFD1", x=40, y=40)
    custom.place("nema.operators.estop_2nc", ref="ES1", x=140, y=60)
    custom.wire("VFD1.STO1", "ES1.11", net="STO1")
    custom.wire("VFD1.STO2", "ES1.21", net="STO2")
    custom.wire("VFD1.STO_COM", "ES1.12", net="STO_COM")
    custom.wire("ES1.22", "ES1.12", net="STO_COM")
    assert _vfd_estop_rows(custom) == []

    # 3) Hand-built generic VFD with upstream line contactor opened by E-stop (same sheet).
    lc_same = Session.create("Hand Line Contactor Same Sheet")
    lc_same.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=20)
    lc_same.place("nema.contactors.ac3_9a", ref="M1", x=40, y=100)
    lc_same.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=190)
    lc_same.place("nema.power.psu_24v_5a", ref="PS1", x=160, y=40)
    lc_same.place("nema.operators.estop", ref="ES1", x=160, y=110)
    lc_same.wire("CB1.2", "M1.L1", net="L1")
    lc_same.wire("M1.T1", "VFD1.L1", net="T1")
    lc_same.wire("PS1.plus", "ES1.1", net="24V")
    lc_same.wire("ES1.2", "M1.A1", net="ES")
    lc_same.wire("M1.A2", "PS1.minus", net="0V")
    assert _vfd_estop_rows(lc_same) == []

    # 4) Hand-built generic VFD with upstream line contactor opened by safety relay controlled by E-stop.
    sr = Session.create("Hand Safety Relay Line Contactor")
    sr.place("iec.breakers.mcb_3p_32a", ref="Q1", x=40, y=20)
    sr.place("iec.contactors.ac3_9a", ref="K1", x=40, y=100)
    sr.place("iec.drives.vfd_1k5", ref="U1", x=40, y=190)
    sr.place("iec.power.psu_24v_5a", ref="G1", x=160, y=20)
    sr.place("iec.operators.estop_2nc", ref="ES1", x=160, y=90)
    sr.place("iec.relays.safety_24vdc", ref="KS1", x=220, y=90)
    sr.wire("Q1.2", "K1.L1", net="L1")
    sr.wire("K1.T1", "U1.L1", net="T1")
    sr.wire("KS1.S11", "ES1.11", net="S11")
    sr.wire("ES1.12", "KS1.S12", net="S12")
    sr.wire("KS1.S21", "ES1.21", net="S21")
    sr.wire("ES1.22", "KS1.S22", net="S22")
    sr.wire("G1.plus", "KS1.13", net="24V")
    sr.wire("KS1.14", "K1.A1", net="SAFE_OUT")
    sr.wire("K1.A2", "G1.minus", net="0V")
    assert _vfd_estop_rows(sr) == []


def test_shared_estop_between_dol_and_vfd_line_contactor() -> None:
    for line_contactor in (False, True):
        for standard in ("NEMA/ANSI", "IEC"):
            s = Session.create(f"Shared Estop DOL+VFD {standard} lc={line_contactor}")
            s.set_title_block(standard=standard)
            s.insert_circuit(kind="dol", control="local")
            res = s.insert_circuit(
                kind="vfd",
                drive="generic_1k5",
                line_contactor=line_contactor,
                control="local",
                shared_estop=True,
                shared_supply=True,
            )
            assert res.get("shared_estop")
            assert any(c["role"] == "contactor" for c in res["components"])
            assert _vfd_estop_rows(s) == []
            assert _by_check(s, "unwired_coil") == []

