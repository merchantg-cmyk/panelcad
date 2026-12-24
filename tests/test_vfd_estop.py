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


def test_sto_metadata_rejects_substrings_sto_plus_minus_and_transformers(monkeypatch) -> None:
    from panelcad.core import circuit_builder
    from panelcad.core.circuit import sto_pins_for_device
    from panelcad.library.catalog import default_catalog

    cat = default_catalog()
    # GA500 drives expose explicit STO metadata (H1, H2, HC).
    assert sto_pins_for_device(cat.get("nema.drives.ga500")) == (("H1", "H2"), "HC")
    assert sto_pins_for_device(cat.get("iec.drives.ga500")) == (("H1", "H2"), "HC")

    # Control transformers with H1/H2 must NEVER be treated as STO devices.
    assert sto_pins_for_device(cat.get("nema.power.control_transformer")) is None
    assert sto_pins_for_device(cat.get("iec.power.control_transformer")) is None
    xfmr = Device(
        library_id="synth.xfmr_h1_h2",
        id="xfmr",
        name="Control Transformer",
        category="power.transformer",
        ref_prefix="T",
        pins=[
            PinDef(id="H1", x=0, y=10, side="left", electrical="power"),
            PinDef(id="H2", x=0, y=30, side="left", electrical="power"),
            PinDef(id="X1", x=40, y=10, side="right", electrical="power"),
            PinDef(id="X2", x=40, y=30, side="right", electrical="power"),
        ],
        properties={"sto": {"channels": ["H1", "H2"], "source": "X1", "common": "X2"}},
    )
    assert sto_pins_for_device(xfmr) is None

    # STOP, E-STOP, and STO_FB must NOT be matched as STO pins.
    bad_substrings = Device(
        library_id="synth.vfd_stop_fb",
        id="vfd_stop_fb",
        name="VFD with STOP and STO_FB",
        category="drive.vfd",
        ref_prefix="VFD",
        pins=[
            PinDef(id="L1", x=10, y=0, side="top", electrical="power"),
            PinDef(id="L2", x=20, y=0, side="top", electrical="power"),
            PinDef(id="L3", x=30, y=0, side="top", electrical="power"),
            PinDef(id="U", x=10, y=60, side="bottom", electrical="power"),
            PinDef(id="V", x=20, y=60, side="bottom", electrical="power"),
            PinDef(id="W", x=30, y=60, side="bottom", electrical="power"),
            PinDef(id="DI1", x=50, y=10, side="right", electrical="input"),
            PinDef(id="COM", x=50, y=20, side="right", electrical="input"),
            PinDef(id="STOP", x=50, y=30, side="right", electrical="input", label="STOP"),
            PinDef(id="E-STOP", x=50, y=40, side="right", electrical="input", label="E-STOP"),
            PinDef(id="STO_FB", x=50, y=50, side="right", electrical="output", label="STO_FB"),
        ],
    )
    assert sto_pins_for_device(bad_substrings) is None

    # STO+/STO- without explicit metadata must NOT be matched as two-channel STO.
    sto_plus_minus = Device(
        library_id="synth.vfd_sto_pm",
        id="vfd_sto_pm",
        name="VFD with STO+/STO-",
        category="drive.vfd",
        ref_prefix="VFD",
        pins=[
            PinDef(id="L1", x=10, y=0, side="top", electrical="power"),
            PinDef(id="L2", x=20, y=0, side="top", electrical="power"),
            PinDef(id="L3", x=30, y=0, side="top", electrical="power"),
            PinDef(id="U", x=10, y=60, side="bottom", electrical="power"),
            PinDef(id="V", x=20, y=60, side="bottom", electrical="power"),
            PinDef(id="W", x=30, y=60, side="bottom", electrical="power"),
            PinDef(id="DI1", x=50, y=10, side="right", electrical="input"),
            PinDef(id="COM", x=50, y=20, side="right", electrical="input"),
            PinDef(id="STO+", x=50, y=30, side="right", electrical="input"),
            PinDef(id="STO-", x=50, y=40, side="right", electrical="input"),
        ],
    )
    assert sto_pins_for_device(sto_plus_minus) is None

    # Inserting a drive with STOP/E-STOP/STO_FB and no explicit STO metadata falls back
    # to an upstream line contactor instead of wiring STO1->E-stop->STO2.
    s = Session.create("Fallback To Line Contactor")
    s.catalog.devices["synth.vfd_stop_fb"] = bad_substrings
    patched = dict(circuit_builder.DRIVES)
    patched["stop_fb"] = {
        "library_id": "synth.vfd_stop_fb",
        "phases": 3,
        "line": ("L1", "L2", "L3"),
        "motor": ("U", "V", "W"),
        "run": "DI1",
        "common": "COM",
        "kw": 1.5,
        "hp": None,
    }
    monkeypatch.setattr(circuit_builder, "DRIVES", patched)
    res = s.insert_circuit(kind="vfd", drive="stop_fb", control="local")
    assert any(c["role"] == "contactor" for c in res["components"])
    assert res.get("control_sheet")
    assert _vfd_estop_rows(s) == []


def test_vfd_estop_parallel_dol_parallel_24v_branch_master_contactor_and_message() -> None:
    # (1) Parallel DOL contactor on the same breaker must NOT clear the VFD warning.
    par_dol = Session.create("Parallel DOL On Same Breaker")
    par_dol.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=20)
    par_dol.place("nema.contactors.ac3_9a", ref="M_DOL", x=120, y=100)
    par_dol.place("nema.protection.overload", ref="OL1", x=120, y=180)
    par_dol.place("nema.loads.motor_3ph", ref="MTR_DOL", x=120, y=240)
    par_dol.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=150)
    par_dol.place("nema.power.psu_24v_5a", ref="PS1", x=240, y=20)
    par_dol.place("nema.operators.estop", ref="ES1", x=240, y=90)
    par_dol.place("nema.operators.estop", ref="ES2", x=240, y=160)
    for bpin, cpin, vpin in (("2", "L1", "L1"), ("4", "L2", "L2"), ("6", "L3", "L3")):
        par_dol.wire(f"CB1.{bpin}", f"M_DOL.{cpin}", net=f"L_{bpin}")
        par_dol.wire(f"CB1.{bpin}", f"VFD1.{vpin}", net=f"L_{bpin}")
    par_dol.wire("M_DOL.T1", "OL1.T1", net="T1")
    par_dol.wire("OL1.2", "MTR_DOL.T1", net="U1")
    par_dol.wire("PS1.plus", "ES1.1", net="24V")
    par_dol.wire("ES1.2", "M_DOL.A1", net="ES_DOL")
    par_dol.wire("M_DOL.A2", "PS1.minus", net="0V")
    par_dol.wire("VFD1.COM", "ES2.1", net="COM")
    par_dol.wire("ES2.2", "VFD1.DI1", net="RUN")
    rows_dol = _vfd_estop_rows(par_dol)
    assert len(rows_dol) == 1
    assert rows_dol[0]["ref"] == "VFD1"
    # (3) Message text must not claim a single contactor is "safety-rated".
    msg_low = rows_dol[0]["message"].lower()
    assert "safety-rated" not in msg_low
    assert "safety rated" not in msg_low

    # (2) E-stop on a parallel 24 V branch to a PLC input must NOT clear the VFD warning.
    par_plc = Session.create("Parallel 24V Branch To PLC")
    par_plc.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=20)
    par_plc.place("nema.contactors.ac3_9a", ref="M1", x=40, y=100)
    par_plc.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=190)
    par_plc.place("nema.power.psu_24v_5a", ref="PS1", x=180, y=20)
    par_plc.place("nema.terminals.feed_through", ref="TB24-1", x=180, y=80)
    par_plc.place("nema.operators.estop", ref="ES1", x=180, y=140)
    par_plc.place("nema.plc.compact_16dio", ref="PLC1", x=260, y=140)
    par_plc.place("nema.operators.estop", ref="ES2", x=180, y=210)
    for bpin, cpin, tpin in (("2", "L1", "T1"), ("4", "L2", "T2"), ("6", "L3", "T3")):
        par_plc.wire(f"CB1.{bpin}", f"M1.{cpin}", net=f"L_{bpin}")
        par_plc.wire(f"M1.{tpin}", f"VFD1.{cpin}", net=f"T_{bpin}")
    par_plc.wire("PS1.plus", "TB24-1.A", net="24V")
    par_plc.wire("TB24-1.B", "M1.A1", net="24V_COIL")
    par_plc.wire("M1.A2", "PS1.minus", net="0V")
    # Parallel branch from the same 24 V terminal through ES1 to PLC input only.
    par_plc.wire("TB24-1.B", "ES1.1", net="24V_ES")
    par_plc.wire("ES1.2", "PLC1.I0_0", net="ES_PLC")
    par_plc.wire("VFD1.COM", "ES2.1", net="COM")
    par_plc.wire("ES2.2", "VFD1.DI1", net="RUN")
    rows_plc = _vfd_estop_rows(par_plc)
    assert len(rows_plc) == 1
    assert rows_plc[0]["ref"] == "VFD1"

    # Partial-pole upstream contactor (only 1 of 3 used VFD poles passes through M1) still flags.
    partial = Session.create("Partial Pole Contactor")
    partial.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=20)
    partial.place("nema.contactors.ac3_9a", ref="M1", x=40, y=100)
    partial.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=190)
    partial.place("nema.power.psu_24v_5a", ref="PS1", x=180, y=20)
    partial.place("nema.operators.estop", ref="ES1", x=180, y=100)
    partial.wire("CB1.2", "M1.L1", net="L1")
    partial.wire("M1.T1", "VFD1.L1", net="T1")
    partial.wire("CB1.4", "VFD1.L2", net="L2")
    partial.wire("CB1.6", "VFD1.L3", net="L3")
    partial.wire("PS1.plus", "ES1.1", net="24V")
    partial.wire("ES1.2", "M1.A1", net="ES")
    partial.wire("M1.A2", "PS1.minus", net="0V")
    partial.wire("VFD1.COM", "ES1.1", net="COM")
    partial.wire("ES1.2", "VFD1.DI1", net="RUN")
    assert len(_vfd_estop_rows(partial)) == 1

    # Master contactor ahead of the branch breaker feeding all used poles IS recognized (not flagged).
    master = Session.create("Master Contactor Ahead Of Breaker")
    master.place("nema.contactors.ac3_32a", ref="M_MCR", x=40, y=20)
    master.place("nema.breakers.mcb_3p_32a", ref="CB1", x=40, y=110)
    master.place("nema.drives.vfd_1k5", ref="VFD1", x=40, y=200)
    master.place("nema.power.psu_24v_5a", ref="PS1", x=180, y=20)
    master.place("nema.operators.estop", ref="ES1", x=180, y=100)
    master.place("nema.operators.estop", ref="ES2", x=180, y=180)
    for tpin, binp, bout, vpin in (
        ("T1", "1", "2", "L1"),
        ("T2", "3", "4", "L2"),
        ("T3", "5", "6", "L3"),
    ):
        master.wire(f"M_MCR.{tpin}", f"CB1.{binp}", net=f"MCR_{vpin}")
        master.wire(f"CB1.{bout}", f"VFD1.{vpin}", net=f"VFD_{vpin}")
    master.wire("PS1.plus", "ES1.1", net="24V")
    master.wire("ES1.2", "M_MCR.A1", net="ES_MCR")
    master.wire("M_MCR.A2", "PS1.minus", net="0V")
    master.wire("VFD1.COM", "ES2.1", net="COM")
    master.wire("ES2.2", "VFD1.DI1", net="RUN")
    assert _vfd_estop_rows(master) == []


def _wired_pins_of(sheet, comp_id: str) -> set[str]:
    pins: set[str] = set()
    prefix = f"{comp_id}."
    for wire in sheet.wires:
        for end in (wire.frm, wire.to):
            if end.startswith(prefix):
                pins.add(end[len(prefix) :])
    return pins


def test_ga500_after_dol_with_shared_estop_and_line_contactor_true() -> None:
    # Case 1: DOL (local) then Yaskawa GA500 (local, default shared_estop=True).
    s = Session.create("DOL then GA500")
    s.insert_circuit(kind="dol", control="local")
    r_ga = s.insert_circuit(
        kind="vfd",
        drive="generic_1k5",
        manufacturer="Yaskawa",
        fla=4.8,
        voltage=480,
        control="local",
        shared_estop=True,
    )
    drive_row = next(c for c in r_ga["components"] if c["role"] == "drive")
    ga_sheet = s.sheet(drive_row["sheet"])
    drive = ga_sheet.component(drive_row["id"])
    assert drive.library_id.endswith("drives.ga500")
    drive_pins = _wired_pins_of(ga_sheet, drive.id)
    assert {"H1", "H2", "HC", "S1", "S2", "S5", "SN", "SC", "SP"} <= drive_pins
    assert _vfd_estop_rows(s) == []
    assert _by_check(s, "unwired_coil") == []
    assert _by_check(s, "dangling_wire") == []
    assert not [r for r in _by_check(s, "open_ended_device") if r["ref"] == drive.id]

    # Case 2: GA500 with line_contactor=True must redraw the run string and wire H1/H2/HC.
    lc = Session.create("GA500 Line Contactor")
    r_lc = lc.insert_circuit(
        kind="vfd",
        drive="generic_1k5",
        manufacturer="Yaskawa",
        fla=4.8,
        voltage=480,
        line_contactor=True,
        control="local",
    )
    assert any(c["role"] == "contactor" for c in r_lc["components"])
    assert r_lc.get("control_sheet")
    lc_drive_row = next(c for c in r_lc["components"] if c["role"] == "drive")
    lc_sheet = lc.sheet(lc_drive_row["sheet"])
    lc_drive = lc_sheet.component(lc_drive_row["id"])
    assert lc_drive.library_id.endswith("drives.ga500")
    lc_pins = _wired_pins_of(lc_sheet, lc_drive.id)
    assert {"H1", "H2", "HC", "S1", "S2", "S5", "SN", "SC", "SP"} <= lc_pins
    assert _vfd_estop_rows(lc) == []
    assert _by_check(lc, "unwired_coil") == []
    assert _by_check(lc, "dangling_wire") == []
    assert not [r for r in _by_check(lc, "open_ended_device") if r["ref"] == lc_drive.id]

    # Case 3: Design checks must NOT silently miss an unwired STO on a drive with STO metadata.
    unwired_sto = Session.create("Unwired GA500 STO")
    unwired_sto.place("nema.drives.ga500", ref="VFD1", x=40, y=40)
    unwired_sto.place("nema.loads.motor_3ph", ref="MTR1", x=40, y=180)
    unwired_sto.place("nema.operators.pb_no", ref="PB1", x=140, y=60)
    for upin, mpin in (("U", "T1"), ("V", "T2"), ("W", "T3")):
        unwired_sto.wire(f"VFD1.{upin}", f"MTR1.{mpin}", net=upin)
    unwired_sto.wire("VFD1.SN", "PB1.3", net="SN")
    unwired_sto.wire("PB1.4", "VFD1.S1", net="RUN")
    sto_open = [
        r
        for r in _by_check(unwired_sto, "open_ended_device")
        if r["ref"] == "VFD1" and "H1" in r["message"]
    ]
    assert sto_open


def test_plc_motor_vfd_auto_does_not_restart_on_estop_reset() -> None:
    from collections import deque

    from panelcad.core.ladder import rail_names

    for standard in ("NEMA/ANSI", "IEC"):
        s = Session.create(f"PLC VFD Auto Estop Reset {standard}")
        s.set_title_block(standard=standard)
        res = s.insert_circuit(
            kind="plc_motor",
            starter="vfd",
            drive="generic_1k5",
            control="local",
        )
        ctrl = s.sheet(res["control_sheet"])
        hot, _ret = rail_names(ctrl, s.project)
        hot_tok = hot.strip().upper()

        # Build control-sheet adjacency of wires + contact pass-throughs controlled by state.
        def _energized(*, estop_closed: bool, reset_pressed: bool, seal_closed: bool, auto_cr_closed: bool) -> set[str]:
            adj: dict[str, list[str]] = {}
            for w in ctrl.wires:
                a = w.frm.strip().upper() if "." not in w.frm else w.frm
                b = w.to.strip().upper() if "." not in w.to else w.to
                adj.setdefault(a, []).append(b)
                adj.setdefault(b, []).append(a)
            for comp in ctrl.components:
                role = str(comp.properties.get("role") or "")
                dev = s.catalog.get(comp.library_id)
                pins = [p.id for p in dev.pins]
                if role == "estop":
                    if estop_closed and len(pins) >= 2:
                        adj.setdefault(f"{comp.id}.{pins[0]}", []).append(f"{comp.id}.{pins[1]}")
                        adj.setdefault(f"{comp.id}.{pins[1]}", []).append(f"{comp.id}.{pins[0]}")
                elif role == "stop":
                    if len(pins) >= 2:
                        adj.setdefault(f"{comp.id}.{pins[0]}", []).append(f"{comp.id}.{pins[1]}")
                        adj.setdefault(f"{comp.id}.{pins[1]}", []).append(f"{comp.id}.{pins[0]}")
                elif role == "estop_reset":
                    if reset_pressed and len(pins) >= 2:
                        adj.setdefault(f"{comp.id}.{pins[0]}", []).append(f"{comp.id}.{pins[1]}")
                        adj.setdefault(f"{comp.id}.{pins[1]}", []).append(f"{comp.id}.{pins[0]}")
                elif role == "run_seal":
                    if seal_closed and len(pins) >= 2:
                        adj.setdefault(f"{comp.id}.{pins[0]}", []).append(f"{comp.id}.{pins[1]}")
                        adj.setdefault(f"{comp.id}.{pins[1]}", []).append(f"{comp.id}.{pins[0]}")
                elif role == "hoa":
                    # Auto position: COM connects to selector_auto (last right pin).
                    left = [p.id for p in dev.pins if p.side == "left"]
                    right = sorted((p for p in dev.pins if p.side == "right"), key=lambda p: p.y)
                    if left and right:
                        com_p = left[0]
                        auto_p = right[-1].id
                        adj.setdefault(f"{comp.id}.{com_p}", []).append(f"{comp.id}.{auto_p}")
                        adj.setdefault(f"{comp.id}.{auto_p}", []).append(f"{comp.id}.{com_p}")
                elif role == "cr_no":
                    if auto_cr_closed and len(pins) >= 2:
                        adj.setdefault(f"{comp.id}.{pins[0]}", []).append(f"{comp.id}.{pins[1]}")
                        adj.setdefault(f"{comp.id}.{pins[1]}", []).append(f"{comp.id}.{pins[0]}")
            seen = {hot_tok}
            q = deque([hot_tok])
            while q:
                cur = q.popleft()
                for nxt in adj.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        q.append(nxt)
            return seen

        coil = next(c for c in ctrl.components if c.properties.get("role") == "starter_coil")
        run_ops = [
            c
            for c in ctrl.components
            if "offpage" in c.library_id.lower() and c.properties.get("dest_pin") == "DI1"
        ]
        assert run_ops, f"expected off-page RUN output to VFD DI1 on {standard}"

        # After E-stop reset (E-stop re-closed, seal open, reset NOT pressed, Auto CR STILL closed):
        # NEITHER line contactor coil NOR VFD RUN may re-energize!
        after_reset = _energized(estop_closed=True, reset_pressed=False, seal_closed=False, auto_cr_closed=True)
        assert f"{coil.id}.A1" not in after_reset, standard
        for op in run_ops:
            assert f"{op.id}.A" not in after_reset, (standard, op.id)

        # While E-stop is open, even with reset pressed and Auto CR closed, neither energizes.
        during_estop = _energized(estop_closed=False, reset_pressed=True, seal_closed=False, auto_cr_closed=True)
        assert f"{coil.id}.A1" not in during_estop, standard
        for op in run_ops:
            assert f"{op.id}.A" not in during_estop, (standard, op.id)

        # After deliberate Reset + latched seal-in with E-stop closed and Auto CR closed, BOTH energize.
        running = _energized(estop_closed=True, reset_pressed=False, seal_closed=True, auto_cr_closed=True)
        assert f"{coil.id}.A1" in running, standard
        assert any(f"{op.id}.A" in running for op in run_ops), standard

        assert _vfd_estop_rows(s) == []
        assert _by_check(s, "unwired_coil") == []
        assert _by_check(s, "dangling_wire") == []


def test_plc_motor_vfd_and_generic_vfd_have_zero_wire_through_symbol() -> None:
    from panelcad.convert.flags import _wire_through_symbol

    for standard in ("NEMA/ANSI", "IEC"):
        s = Session.create(f"PLC VFD Routing {standard}")
        s.set_title_block(standard=standard)
        s.insert_circuit(kind="plc_motor", starter="vfd", drive="generic_1k5", control="local")
        for sheet in s.project.sheets:
            if sheet.kind in {"schematic", "io"}:
                assert _wire_through_symbol(s, sheet) == [], (standard, sheet.id)

        v = Session.create(f"Plain VFD Routing {standard}")
        v.set_title_block(standard=standard)
        v.insert_circuit(kind="vfd", drive="generic_1k5", control="local")
        for sheet in v.project.sheets:
            if sheet.kind in {"schematic", "io"}:
                assert _wire_through_symbol(v, sheet) == [], (standard, sheet.id)


def test_single_phase_vfd_line_contactor_has_no_unused_l3_t3_finding() -> None:
    for standard in ("NEMA/ANSI", "IEC"):
        for drive in ("gs20_0p5", "es1_0p75"):
            s = Session.create(f"1Ph VFD {drive} {standard}")
            s.set_title_block(standard=standard)
            res = s.insert_circuit(kind="vfd", drive=drive, control="local")
            cont_id = next(c["id"] for c in res["components"] if c["role"] == "contactor")
            l3_t3 = [
                r
                for r in _by_check(s, "open_ended_device")
                if r["ref"] == cont_id and ("L3" in r["message"] or "T3" in r["message"])
            ]
            assert l3_t3 == [], (standard, drive, l3_t3)
            assert _vfd_estop_rows(s) == []


def test_single_phase_vfd_line_contactor_has_no_l3_stub_or_label() -> None:
    import xml.etree.ElementTree as ET

    from panelcad.render.phase_ink import line_side_callouts, line_side_runs, pole_runs
    from panelcad.render.svg import sheet_to_svg

    for standard in ("NEMA/ANSI", "IEC"):
        for drive in ("gs20_0p5", "es1_0p75"):
            for branch in ("breaker", "disconnect"):
                s = Session.create(f"1Ph VFD No L3 {drive} {branch} {standard}")
                s.set_title_block(standard=standard)
                res = s.insert_circuit(kind="vfd", drive=drive, branch=branch, control="local")
                power = s.sheet(res["sheet"])
                cont_id = next(c["id"] for c in res["components"] if c["role"] == "contactor")
                cont = power.component(cont_id)

                # Keep unused_poles_ok on the 3-pole contactor.
                assert cont.properties.get("unused_poles_ok") is True, (standard, drive, branch)

                # No wire ends on the line contactor L3 or T3.
                wired_pins = _wired_pins_of(power, cont_id)
                assert "L3" not in wired_pins, (standard, drive, branch, wired_pins)
                assert "T3" not in wired_pins, (standard, drive, branch, wired_pins)

                # No phantom L3 supply stub, L3 callout, or L3/T3 pole paint on the contactor.
                runs = line_side_runs(s.project, power, s.catalog)
                callouts = line_side_callouts(s.project, power, s.catalog, runs=runs)
                poles = pole_runs(s.project, power, s.catalog)
                assert not [r for r in runs if r.ref.startswith(f"{cont_id}.")], (
                    standard,
                    drive,
                    branch,
                    runs,
                )
                assert not [c for c in callouts if c.ref.startswith(f"{cont_id}.")], (
                    standard,
                    drive,
                    branch,
                    callouts,
                )
                assert not [
                    r for r in poles if r.ref in {f"{cont_id}.L3", f"{cont_id}.T3"}
                ], (standard, drive, branch, poles)

                if branch == "breaker":
                    svg = sheet_to_svg(power, s.catalog, project=s.project)
                    root = ET.fromstring(svg)
                    l3_texts = [
                        (el.text or "").strip()
                        for el in root.iter()
                        if el.tag.endswith("text") and (el.text or "").strip() == "L3"
                    ]
                    assert l3_texts == [], (standard, drive, l3_texts)

        # Generated 3-phase VFD keeps its L3 wire and 3-phase supply callouts on the breaker.
        s3 = Session.create(f"3Ph VFD Keeps L3 {standard}")
        s3.set_title_block(standard=standard)
        res3 = s3.insert_circuit(kind="vfd", drive="generic_1k5", control="local")
        power3 = s3.sheet(res3["sheet"])
        cont3_id = next(c["id"] for c in res3["components"] if c["role"] == "contactor")
        wired3 = _wired_pins_of(power3, cont3_id)
        assert {"L1", "L2", "L3", "T1", "T2", "T3"} <= wired3, (standard, wired3)
        callouts3 = line_side_callouts(s3.project, power3, s3.catalog)
        assert {"L1", "L2", "L3"} <= {c.text for c in callouts3}, (standard, callouts3)


def test_iec_generic_vfd_after_ga500_does_not_crash() -> None:
    s = Session.create("IEC GA500 then Generic VFD")
    s.set_title_block(standard="IEC")
    r1 = s.insert_circuit(kind="vfd", drive="generic_1k5", control="local", manufacturer="Yaskawa")
    r2 = s.insert_circuit(kind="vfd", drive="generic_1k5", control="local")
    assert r2.get("control_sheet")
    ctrl = s.sheet(r2["control_sheet"])
    assert any(c.properties.get("role") == "estop" for c in ctrl.components)
    d1_row = next(c for c in r1["components"] if c["role"] == "drive")
    assert s.sheet(d1_row["sheet"]).component(d1_row["id"]).library_id.endswith("drives.ga500")
    assert _vfd_estop_rows(s) == []
    assert _by_check(s, "unwired_coil") == []
    assert _by_check(s, "dangling_wire") == []


def test_ga500_after_generic_vfd_swaps_second_drive_and_isolates_controls() -> None:
    from panelcad.convert.flags import _wire_through_symbol

    for standard in ("IEC", "NEMA/ANSI"):
        s = Session.create(f"Generic VFD then GA500 {standard}")
        s.set_title_block(standard=standard)
        r1 = s.insert_circuit(kind="vfd", drive="generic_1k5", control="local")
        r2 = s.insert_circuit(kind="vfd", drive="generic_1k5", control="local", manufacturer="Yaskawa")

        d1_row = next(c for c in r1["components"] if c["role"] == "drive")
        d2_row = next(c for c in r2["components"] if c["role"] == "drive")
        assert d1_row["id"] != d2_row["id"]
        sh1 = s.sheet(d1_row["sheet"])
        sh2 = s.sheet(d2_row["sheet"])
        d1 = sh1.component(d1_row["id"])
        d2 = sh2.component(d2_row["id"])

        # First drive remains generic vfd_1k5 with its run string intact.
        assert d1.library_id.endswith("drives.vfd_1k5"), (standard, d1.library_id)
        d1_pins = _wired_pins_of(sh1, d1.id)
        assert {"COM", "DI1"} <= d1_pins

        # Second drive is swapped to GA500 with H1/H2/HC and 3-wire run string wired.
        assert d2.library_id.endswith("drives.ga500"), (standard, d2.library_id)
        d2_pins = _wired_pins_of(sh2, d2.id)
        assert {"H1", "H2", "HC", "S1", "S2", "S5", "SN", "SC", "SP"} <= d2_pins

        # Second drive's STO E-stop is dedicated on its sheet, NOT the first circuit's
        # motor-control 24 V coil-loop E-stop.
        assert not r2.get("shared_estop"), (standard, r2.get("shared_estop"))
        ctrl_estop = next(c for c in s.sheet(r1["control_sheet"]).components if c.properties.get("role") == "estop")
        assert not any(
            ctrl_estop.id in {w.frm.split(".", 1)[0], w.to.split(".", 1)[0]}
            and d2.id in {w.frm.split(".", 1)[0], w.to.split(".", 1)[0]}
            for w in sh2.wires
        )

        assert _vfd_estop_rows(s) == [], standard
        assert _by_check(s, "unwired_coil") == [], standard
        assert _by_check(s, "dangling_wire") == [], standard
        assert not [r for r in _by_check(s, "open_ended_device") if r["ref"] in {d1.id, d2.id}], standard
        for sheet in s.project.sheets:
            if sheet.kind in {"schematic", "io"}:
                assert _wire_through_symbol(s, sheet) == [], (standard, sheet.id)

