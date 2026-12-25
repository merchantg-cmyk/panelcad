"""Regression tests for Issue 44: 3-phase NEMA overload line-side pins (1/3/5)."""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from panelcad.api.session import Session
from panelcad.convert.table import pin_map
from panelcad.core.checks import run_checks
from panelcad.core.from_to import export_from_to
from panelcad.core.migrations import (
    migrate_legacy_nema_overload_pins,
    migrate_legacy_nema_overload_sheet,
)
from panelcad.core.models import (
    Cable,
    CableConductor,
    Component,
    Device,
    PinDef,
    PinOverride,
    Project,
    Sheet,
    Wire,
)
from panelcad.core.phase_color import pin_phase_map, wire_phase_pens
from panelcad.core.print_sanity import print_sanity_findings
from panelcad.core.revisions import project_from_snapshot, snapshot_body
from panelcad.core.troubleshoot import build_graph
from panelcad.io.exchange import import_project_file, import_sheet
from panelcad.io.yaml_format import dump_project, load_project
from panelcad.library.catalog import default_catalog
from panelcad.reconstruct.models import ChecklistItem, ObservedItem, Reconstruction
from panelcad.render.label_avoid import clear_resolved_labels, covered_labels
from panelcad.render.sheet import pin_world
from panelcad.render.sheet_labels import colliding_sheet_labels, pin_caption_boxes
from panelcad.render.svg import sheet_to_svg


def _svg_texts(svg: str) -> list[tuple[float, float, str]]:
    root = ET.fromstring(svg)
    out: list[tuple[float, float, str]] = []
    for elem in root.iter():
        if elem.tag.endswith("text"):
            x = float(elem.get("x") or 0.0)
            y = float(elem.get("y") or 0.0)
            text = "".join(elem.itertext()).strip()
            if text:
                out.append((x, y, text))
    return out


def test_nema_overload_symbol_pin_ids_and_1ph_unchanged() -> None:
    cat = default_catalog()
    ol3 = cat.get("nema.protection.overload")
    top_3 = [(p.id, p.x, p.y) for p in ol3.pins if p.side == "top"]
    bot_3 = [(p.id, p.x, p.y) for p in ol3.pins if p.side == "bottom"]
    aux_3 = [(p.id, p.side) for p in ol3.pins if p.side == "right"]
    assert top_3 == [("1", 8.0, 0.0), ("3", 18.0, 0.0), ("5", 28.0, 0.0)]
    assert bot_3 == [("2", 8.0, 50.0), ("4", 18.0, 50.0), ("6", 28.0, 50.0)]
    assert aux_3 == [("95", "right"), ("96", "right")]
    assert not ({"T1", "T2", "T3"} & {p.id for p in ol3.pins})

    # 1-phase NEMA overload remains unchanged (1/3 line, 2/4 load, 95/96 aux).
    ol1 = cat.get("nema.protection.overload_1ph")
    assert [p.id for p in ol1.pins if p.side == "top"] == ["1", "3"]
    assert [p.id for p in ol1.pins if p.side == "bottom"] == ["2", "4"]
    assert [p.id for p in ol1.pins if p.side == "right"] == ["95", "96"]

    # Contactor, disconnect, and motor T1/T2/T3 pins remain intact.
    for lib_id in (
        "nema.contactors.ac3_9a",
        "nema.contactors.ac3_32a",
        "nema.protection.disconnect_3p",
        "nema.loads.motor_3ph",
    ):
        dev = cat.get(lib_id)
        assert {"T1", "T2", "T3"} <= {p.id for p in dev.pins}, lib_id


def test_nema_dol_starter_from_to_wire_list_and_other_circuits(tmp_path: Path) -> None:
    s = Session.create("NEMA DOL Pins")
    s.set_title_block(standard="NEMA/ANSI")
    s.insert_circuit(kind="dol", control="local", standard="NEMA/ANSI")

    rows = s.from_to_rows()
    pairs = {(row["from"], row["to"]) for row in rows}
    expected_pairs = {
        ("M1:T1", "OL1:1"),
        ("M1:T2", "OL1:3"),
        ("M1:T3", "OL1:5"),
        ("OL1:2", "MTR1:T1"),
        ("OL1:4", "MTR1:T2"),
        ("OL1:6", "MTR1:T3"),
    }
    assert expected_pairs <= pairs, pairs

    csv_path = tmp_path / "dol_from_to.csv"
    export_from_to(s.project, s.catalog, csv_path)
    csv_text = csv_path.read_text(encoding="utf-8")
    for forbidden in ("OL1:T1", "OL1:T2", "OL1:T3"):
        assert forbidden not in csv_text, forbidden
    parsed = list(csv.DictReader(io.StringIO(csv_text)))
    csv_pairs = {(r["from"], r["to"]) for r in parsed}
    assert expected_pairs <= csv_pairs, csv_pairs
    assert s.validate() == []

    # Reversing, star-delta (windings & line), and PLC motor NEMA circuits all use OL1.1/3/5.
    for kind, extra in (
        ("reversing", {}),
        ("star_delta", {"timer_seconds": 8, "overload_placement": "windings"}),
        ("star_delta", {"timer_seconds": 8, "overload_placement": "line"}),
        ("plc_motor", {"hp": 5, "voltage": 480}),
    ):
        sess = Session.create(f"NEMA {kind}")
        sess.set_title_block(standard="NEMA/ANSI")
        sess.insert_circuit(kind=kind, control="local", standard="NEMA/ANSI", **extra)
        assert sess.validate() == [], (kind, extra)
        ft = sess.from_to_rows()
        all_ends = {e for r in ft for e in (r["from"], r["to"])}
        assert {"OL1:1", "OL1:3", "OL1:5", "OL1:2", "OL1:4", "OL1:6"} <= all_ends, (kind, extra, all_ends)
        assert not ({"OL1:T1", "OL1:T2", "OL1:T3"} & all_ends), (kind, extra, all_ends)


def test_iec_nema_bidirectional_conversion_and_legacy_nema_convert(tmp_path: Path) -> None:
    # Standard map pin_map for protection.overload is identity in both directions.
    assert pin_map("nema.protection.overload", "IEC") == {}
    assert pin_map("iec.protection.overload_9a", "NEMA/ANSI") == {}

    # 1. IEC -> NEMA -> IEC round-trip keeps 1/3/5 line and 2/4/6 load.
    s = Session.create("Convert OL")
    s.set_title_block(standard="IEC")
    s.insert_circuit(kind="dol", control="local", standard="IEC")

    s.convert_standard(
        "nema",
        out=tmp_path / "to_nema.pcad.yaml",
        workspace=tmp_path / "to_nema.convert.json",
    )
    assert s.validate() == []
    nema_pwr = s.project.sheet("main")
    assert nema_pwr.component("OL1").library_id == "nema.protection.overload"
    nema_pairs = {(r["from"], r["to"]) for r in s.from_to_rows()}
    assert {
        ("M1:T1", "OL1:1"),
        ("M1:T2", "OL1:3"),
        ("M1:T3", "OL1:5"),
        ("OL1:2", "MTR1:T1"),
        ("OL1:4", "MTR1:T2"),
        ("OL1:6", "MTR1:T3"),
    } <= nema_pairs
    assert not any(end in {"OL1:T1", "OL1:T2", "OL1:T3"} for pair in nema_pairs for end in pair)

    s.convert_standard(
        "iec",
        out=tmp_path / "back_iec.pcad.yaml",
        workspace=tmp_path / "back_iec.convert.json",
    )
    assert s.validate() == []
    iec_pwr = s.project.sheet("main")
    assert iec_pwr.component("F1").library_id == "iec.protection.overload_9a"
    iec_pairs = {(r["from"], r["to"]) for r in s.from_to_rows()}
    assert {
        ("K1:T1", "F1:1"),
        ("K1:T2", "F1:3"),
        ("K1:T3", "F1:5"),
        ("F1:2", "M1:U1"),
        ("F1:4", "M1:V1"),
        ("F1:6", "M1:W1"),
    } <= iec_pairs

    # 2. Converting an in-memory legacy NEMA project still carrying OL1.T1/T2/T3 preserves all wires.
    legacy = Session.create("Legacy In-Memory NEMA")
    legacy.set_title_block(standard="NEMA/ANSI")
    legacy.insert_circuit(kind="dol", control="none", standard="NEMA/ANSI")
    pwr = legacy.project.sheet("main")
    for wire in pwr.wires:
        if wire.to == "OL1.1":
            wire.to = "OL1.T1"
        elif wire.to == "OL1.3":
            wire.to = "OL1.T2"
        elif wire.to == "OL1.5":
            wire.to = "OL1.T3"
    res = legacy.convert_standard(
        "iec",
        out=tmp_path / "legacy_to_iec.pcad.yaml",
        workspace=tmp_path / "legacy_to_iec.convert.json",
    )
    assert legacy.validate() == []
    assert not any(
        row.get("flag") == "unmapped_pin" and "T1" in str(row.get("detail") or "")
        for row in (res.get("unmapped") or [])
    )
    converted_pairs = {(r["from"], r["to"]) for r in legacy.from_to_rows()}
    assert {
        ("K1:T1", "F1:1"),
        ("K1:T2", "F1:3"),
        ("K1:T3", "F1:5"),
        ("F1:2", "M1:U1"),
        ("F1:4", "M1:V1"),
        ("F1:6", "M1:W1"),
    } <= converted_pairs


def _legacy_nema_project_dict() -> dict:
    """Build a raw serialized project dict representing a pre-migration shop file."""
    return {
        "format": "panelcad",
        "version": "0.1",
        "name": "Legacy Shop Panel",
        "title_block": {"standard": "NEMA/ANSI"},
        "properties": {
            "panelcad_reconstruct": {
                "format": "panelcad-reconstruct",
                "version": 1,
                "inferred_wires": [
                    {"sheet": "pwr", "id": "w4", "number": "101", "from": "M1.T1", "to": "OL1.T1"}
                ],
                "reconstruct": {
                    "checklist": [
                        {
                            "id": "st1",
                            "kind": "confirm_connection",
                            "prompt": "Verify OL1 line",
                            "from_ref": "M1.T1",
                            "to_ref": "OL1.T1",
                        }
                    ],
                    "items": [
                        {
                            "id": "it1",
                            "photo_id": "p1",
                            "role": "terminal",
                            "library_id": "nema.protection.overload",
                            "placed_ref": "OL1",
                            "sheet": "pwr",
                            "terminal": "T2",
                        }
                    ],
                },
            }
        },
        "cables": [
            {
                "tag": "C1",
                "from_device": "OL1",
                "from_terminals": ["T1", "T2", "T3"],
                "to_device": "MTR1",
                "to_terminals": ["T1", "T2", "T3"],
                "assignments": [
                    {
                        "id": "1",
                        "panel_terminal": "OL1:T1",
                        "field_terminal": "MTR1:T1",
                        "sheet": "pwr",
                    }
                ],
            }
        ],
        "reconstruct": Reconstruction(
            items=[
                ObservedItem(
                    id="obs_ol",
                    photo_id="ph1",
                    role="terminal",
                    library_id="nema.protection.overload",
                    placed_ref="OL1",
                    sheet="pwr",
                    terminal="T3",
                ),
                ObservedItem(
                    id="obs_mtr",
                    photo_id="ph1",
                    role="terminal",
                    library_id="nema.loads.motor_3ph",
                    placed_ref="MTR1",
                    sheet="pwr",
                    terminal="T1",
                ),
            ],
            checklist=[
                ChecklistItem(
                    id="chk1",
                    kind="confirm_connection",
                    prompt="Verify M1 to OL1",
                    from_ref="M1.T1",
                    to_ref="OL1.T1",
                ),
                ChecklistItem(
                    id="chk2",
                    kind="confirm_connection",
                    prompt="Verify OL1 to MTR1",
                    from_ref="OL1.2",
                    to_ref="MTR1.T1",
                ),
            ],
        ).model_dump(mode="json"),
        "sheets": [
            {
                "id": "pwr",
                "title": "Power",
                "kind": "schematic",
                "standard": "NEMA/ANSI",
                "components": [
                    {"id": "DISC1", "library_id": "nema.protection.disconnect_3p", "x": 40.0, "y": 20.0},
                    {"id": "M1", "library_id": "nema.contactors.ac3_9a", "x": 38.0, "y": 90.0},
                    {
                        "id": "OL1",
                        "library_id": "nema.protection.overload",
                        "x": 40.0,
                        "y": 170.0,
                        "pin_overrides": {"T1": {"x": 8.0, "y": 0.0, "side": "top"}},
                        "properties": {
                            "pin_labels": {"T1": "1/L1"},
                            "hidden_pins": ["T3"],
                            "link": "pwr:OL1.T2|pwr:M1.T2",
                        },
                    },
                    {"id": "MTR1", "library_id": "nema.loads.motor_3ph", "x": 40.0, "y": 235.0},
                    {"id": "OL2", "library_id": "nema.protection.overload_1ph", "x": 160.0, "y": 170.0},
                    {"id": "MTR2", "library_id": "nema.loads.motor_1ph", "x": 160.0, "y": 235.0},
                    {"id": "VFD1", "library_id": "nema.drives.vfd_1k5", "x": 260.0, "y": 120.0},
                    {
                        "id": "OP1",
                        "library_id": "iec.connection.offpage_ref",
                        "x": 120.0,
                        "y": 170.0,
                        "properties": {
                            "dest_sheet": "pwr",
                            "dest_ref": "OL1",
                            "dest_pin": "T1",
                            "link": "pwr:OL1.T1",
                        },
                    },
                ],
                "wires": [
                    {"id": "w1", "from": "DISC1.T1", "to": "M1.L1", "net": "L1", "number": "L1"},
                    {"id": "w2", "from": "DISC1.T2", "to": "M1.L2", "net": "L2", "number": "L2"},
                    {"id": "w3", "from": "DISC1.T3", "to": "M1.L3", "net": "L3", "number": "L3"},
                    {"id": "w4", "from": "M1.T1", "to": "OL1.T1", "net": "T1", "number": "101"},
                    {"id": "w5", "from": "M1.T2", "to": "OL1.T2", "net": "T2", "number": "102"},
                    {"id": "w6", "from": "M1.T3", "to": "OL1.T3", "net": "T3", "number": "103"},
                    {"id": "w7", "from": "OL1.2", "to": "MTR1.T1", "net": "T1", "number": "104"},
                    {"id": "w8", "from": "OL1.4", "to": "MTR1.T2", "net": "T2", "number": "105"},
                    {"id": "w9", "from": "OL1.6", "to": "MTR1.T3", "net": "T3", "number": "106"},
                    {"id": "w10", "from": "OL2.2", "to": "MTR2.T1", "net": "M2_1", "number": "201"},
                    {"id": "w11", "from": "OL2.4", "to": "MTR2.T2", "net": "M2_2", "number": "202"},
                ],
            }
        ],
    }


def _assert_migrated(project: Project) -> None:
    pwr = project.sheet("pwr")
    by_id = {w.id: (w.frm, w.to) for w in pwr.wires}
    # Disconnect, contactor, motor, and 1-phase overload pins are untouched.
    assert by_id["w1"] == ("DISC1.T1", "M1.L1")
    assert by_id["w2"] == ("DISC1.T2", "M1.L2")
    assert by_id["w3"] == ("DISC1.T3", "M1.L3")
    assert by_id["w4"] == ("M1.T1", "OL1.1")
    assert by_id["w5"] == ("M1.T2", "OL1.3")
    assert by_id["w6"] == ("M1.T3", "OL1.5")
    assert by_id["w7"] == ("OL1.2", "MTR1.T1")
    assert by_id["w8"] == ("OL1.4", "MTR1.T2")
    assert by_id["w9"] == ("OL1.6", "MTR1.T3")
    assert by_id["w10"] == ("OL2.2", "MTR2.T1")
    assert by_id["w11"] == ("OL2.4", "MTR2.T2")

    ol = pwr.component("OL1")
    assert set(ol.pin_overrides) == {"1"}
    assert ol.properties["pin_labels"] == {"1": "1/L1"}
    assert ol.properties["hidden_pins"] == ["5"]
    assert ol.properties["link"] == "pwr:OL1.3|pwr:M1.T2"

    op = pwr.component("OP1")
    assert op.properties["dest_pin"] == "1"
    assert op.properties["link"] == "pwr:OL1.1"

    cable = project.cables[0]
    assert cable.from_terminals == ["1", "3", "5"]
    assert cable.to_terminals == ["T1", "T2", "T3"]
    assert cable.assignments[0].panel_terminal == "OL1:1"
    assert cable.assignments[0].field_terminal == "MTR1:T1"

    rec = project.reconstruct
    assert rec.checklist[0].from_ref == "M1.T1"
    assert rec.checklist[0].to_ref == "OL1.1"
    assert rec.checklist[1].to_ref == "MTR1.T1"
    assert rec.items[0].terminal == "5"
    assert rec.items[1].terminal == "T1"

    emb = project.properties["panelcad_reconstruct"]
    assert emb["inferred_wires"][0]["to"] == "OL1.1"
    assert emb["reconstruct"]["checklist"][0]["to_ref"] == "OL1.1"
    assert emb["reconstruct"]["items"][0]["terminal"] == "3"


def test_backward_compatible_load_migration_all_paths_and_idempotency(tmp_path: Path) -> None:
    import yaml

    raw_dict = _legacy_nema_project_dict()
    yaml_path = tmp_path / "legacy_shop.pcad.yaml"
    yaml_text = yaml.safe_dump(raw_dict, sort_keys=False)
    yaml_path.write_text(yaml_text, encoding="utf-8")

    # 1. load_project & Session.open migrate in-memory without modifying the file on disk.
    loaded = load_project(yaml_path)
    _assert_migrated(loaded)
    assert yaml_path.read_text(encoding="utf-8") == yaml_text
    assert "OL1.T1" in yaml_path.read_text(encoding="utf-8")

    sess = Session.open(yaml_path)
    _assert_migrated(sess.project)
    assert yaml_path.read_text(encoding="utf-8") == yaml_text
    assert sess.validate() == []

    # Zero dangling-pin or open-ended errors on OL1.
    cat = sess.catalog
    ol1_checks = [
        f for f in run_checks(sess.project, cat)
        if f.code in {"dangling_wire", "unknown_pin"} or (f.ref == "OL1" and f.severity == "error")
    ]
    assert ol1_checks == [], ol1_checks
    ol1_sanity = [f for f in print_sanity_findings(sess.project, cat) if f.ref == "OL1"]
    assert ol1_sanity == [], ol1_sanity

    # Idempotency: running migration a second time changes nothing.
    before_dump = loaded.model_dump(mode="json", by_alias=True)
    assert migrate_legacy_nema_overload_pins(loaded) is False
    assert loaded.model_dump(mode="json", by_alias=True) == before_dump

    # Saving writes the migrated 1/3/5 pins and reloads identically.
    saved_path = tmp_path / "migrated_saved.pcad.yaml"
    saved_path.write_text(dump_project(loaded), encoding="utf-8")
    saved_text = saved_path.read_text(encoding="utf-8")
    assert "OL1.1" in saved_text and "OL1.3" in saved_text and "OL1.5" in saved_text
    assert "OL1.T1" not in saved_text and "OL1.T2" not in saved_text and "OL1.T3" not in saved_text
    assert "M1.T1" in saved_text and "MTR1.T1" in saved_text and "DISC1.T1" in saved_text
    reloaded = load_project(saved_path)
    _assert_migrated(reloaded)

    # 2. Legacy JSON load via Session.from_any and import_project_file.
    json_path = tmp_path / "legacy_shop.json"
    json_path.write_text(json.dumps(raw_dict), encoding="utf-8")
    from_json = Session.from_any(json_path)
    _assert_migrated(from_json.project)
    assert from_json.validate() == []

    imp_sess = Session.create("Target")
    import_project_file(imp_sess, json_path, replace=True)
    _assert_migrated(imp_sess.project)

    # 3. Recovery copy load via Session.open_recovery.
    rec_sess = Session.open_recovery(yaml_path)
    _assert_migrated(rec_sess.project)
    assert rec_sess.validate() == []

    # 4. Revision snapshot restore via project_from_snapshot.
    snap = snapshot_body(Project.model_validate(raw_dict))
    # Force legacy T1/T2/T3 into the snapshot dict to simulate a pre-migration issued snapshot.
    for w in snap["sheets"][0]["wires"]:
        if w["to"] == "OL1.1":
            w["to"] = "OL1.T1"
        elif w["to"] == "OL1.3":
            w["to"] = "OL1.T2"
        elif w["to"] == "OL1.5":
            w["to"] = "OL1.T3"
    restored = project_from_snapshot(snap)
    assert {w.id: w.to for w in restored.sheet("pwr").wires if w.id in {"w4", "w5", "w6"}} == {
        "w4": "OL1.1",
        "w5": "OL1.3",
        "w6": "OL1.5",
    }

    # 5. Standalone legacy sheet import via import_sheet.
    sheet_path = tmp_path / "legacy_sheet.yaml"
    sheet_path.write_text(yaml.safe_dump(raw_dict["sheets"][0], sort_keys=False), encoding="utf-8")
    target_sess = Session.create("SheetImport")
    import_sheet(target_sess, sheet_path, replace=True)
    imp_pwr = target_sess.project.sheet("pwr")
    assert {w.id: w.to for w in imp_pwr.wires if w.id in {"w4", "w5", "w6"}} == {
        "w4": "OL1.1",
        "w5": "OL1.3",
        "w6": "OL1.5",
    }
    assert {w.id: w.frm for w in imp_pwr.wires if w.id in {"w4", "w5", "w6"}} == {
        "w4": "M1.T1",
        "w5": "M1.T2",
        "w6": "M1.T3",
    }

    # 6. Cable model objects with non-OL devices keep their T1/T2/T3 intact.
    non_ol_proj = Project(
        name="NonOL",
        cables=[
            Cable(
                tag="C2",
                from_device="M1",
                from_terminals=["T1", "T2", "T3"],
                to_device="MTR1",
                to_terminals=["T1", "T2", "T3"],
                assignments=[CableConductor(id="1", panel_terminal="M1:T1", field_terminal="MTR1:T1")],
            )
        ],
        sheets=[
            Sheet(
                id="s1",
                components=[
                    Component(id="M1", library_id="nema.contactors.ac3_9a", x=20.0, y=20.0),
                    Component(id="MTR1", library_id="nema.loads.motor_3ph", x=20.0, y=120.0),
                ],
                wires=[Wire(id="w1", frm="M1.T1", to="MTR1.T1", number="101")],
            )
        ],
    )
    assert non_ol_proj.cables[0].from_terminals == ["T1", "T2", "T3"]
    assert non_ol_proj.cables[0].assignments[0].panel_terminal == "M1:T1"
    assert non_ol_proj.sheet("s1").wires[0].frm == "M1.T1"
    assert non_ol_proj.sheet("s1").wires[0].to == "MTR1.T1"


def test_legacy_and_new_overload_checkers_both_trace_poles() -> None:
    """Core checkers trace both new 1/3/5->2/4/6 and legacy T1/T2/T3->2/4/6 overloads."""

    cat = default_catalog()
    legacy_dev = Device(
        library_id="custom.legacy_nema_overload",
        id="legacy_nema_overload",
        name="Legacy NEMA Overload",
        category="protection.overload",
        ref_prefix="OL",
        standard="NEMA/ANSI",
        pins=[
            PinDef(id="T1", x=8, y=0, side="top", electrical="power"),
            PinDef(id="T2", x=18, y=0, side="top", electrical="power"),
            PinDef(id="T3", x=28, y=0, side="top", electrical="power"),
            PinDef(id="2", x=8, y=50, side="bottom", electrical="power"),
            PinDef(id="4", x=18, y=50, side="bottom", electrical="power"),
            PinDef(id="6", x=28, y=50, side="bottom", electrical="power"),
            PinDef(id="95", x=34, y=22, side="right", electrical="output"),
            PinDef(id="96", x=34, y=34, side="right", electrical="output"),
        ],
    )
    cat.devices[legacy_dev.library_id] = legacy_dev

    for lib_id, line_pins in (
        ("nema.protection.overload", ("1", "3", "5")),
        (legacy_dev.library_id, ("T1", "T2", "T3")),
    ):
        sheet = Sheet(
            id="pwr",
            title="Power",
            kind="schematic",
            standard="NEMA/ANSI",
            components=[
                Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
                Component(id="OL1", library_id=lib_id, x=40.0, y=100.0),
                Component(id="MTR1", library_id="nema.loads.motor_3ph", x=40.0, y=190.0),
            ],
            wires=[
                Wire(id="w1", frm="CB1.2", to=f"OL1.{line_pins[0]}", number="L1"),
                Wire(id="w2", frm="CB1.4", to=f"OL1.{line_pins[1]}", number="L2"),
                Wire(id="w3", frm="CB1.6", to=f"OL1.{line_pins[2]}", number="L3"),
                Wire(id="w4", frm="OL1.2", to="MTR1.T1", number="T1"),
                Wire(id="w5", frm="OL1.4", to="MTR1.T2", number="T2"),
                Wire(id="w6", frm="OL1.6", to="MTR1.T3", number="T3"),
            ],
        )
        proj = Project(name=f"Trace-{lib_id}", sheets=[sheet])
        # phase_color
        phases = pin_phase_map(sheet, cat)
        pens = wire_phase_pens(proj, sheet, cat)
        assert (phases.get("OL1.2"), phases.get("OL1.4"), phases.get("OL1.6")) == ("L1", "L2", "L3"), lib_id
        assert (pens["w4"].phase, pens["w5"].phase, pens["w6"].phase) == ("L1", "L2", "L3"), lib_id
        # troubleshoot
        graph = build_graph(proj, cat)
        ol_edges = {
            frozenset((e.pin_a, e.pin_b))
            for e in graph.edges
            if e.ref == "OL1" and e.domain == "power"
        }
        assert ol_edges == {
            frozenset((line_pins[0], "2")),
            frozenset((line_pins[1], "4")),
            frozenset((line_pins[2], "6")),
        }, (lib_id, ol_edges)
        # print_sanity
        assert [f for f in print_sanity_findings(proj, cat) if f.ref == "OL1"] == [], lib_id


def test_rendered_nema_dol_schematic_shows_ol1_pin_labels_without_overlap(tmp_path: Path) -> None:
    s = Session.create("NEMA DOL Render")
    s.set_title_block(standard="NEMA/ANSI")
    s.insert_circuit(kind="dol", control="local", standard="NEMA/ANSI")
    sheet = s.project.sheet("main")
    ol = sheet.component("OL1")
    ol_dev = s.catalog.get(ol.library_id)

    clear_resolved_labels()
    svg = sheet_to_svg(sheet, s.catalog, project=s.project)
    texts = _svg_texts(svg)

    # Verify line-side pins 1, 3, 5 appear near OL1 top pins and load-side 2, 4, 6 near bottom pins.
    for pin_id in ("1", "3", "5", "2", "4", "6"):
        wx, wy = pin_world(ol, ol_dev.pin(pin_id))
        near = [
            (x, y, txt)
            for x, y, txt in texts
            if abs(x - wx) <= 5.0 and abs(y - wy) <= 5.0
        ]
        assert any(txt == pin_id for _x, _y, txt in near), (pin_id, wx, wy, near)
        if pin_id in {"1", "3", "5"}:
            # Must not render legacy T1/T2/T3 on OL1's line side (below M1's bottom pins).
            ol_line_band = [
                txt for x, y, txt in texts
                if abs(x - wx) <= 4.0 and wy <= y <= wy + 5.0
            ]
            assert not ({"T1", "T2", "T3"} & set(ol_line_band)), (pin_id, ol_line_band)

    # M1 load-side T1/T2/T3 and MTR1 T1/T2/T3 remain rendered.
    m1 = sheet.component("M1")
    m1_dev = s.catalog.get(m1.library_id)
    for pin_id in ("T1", "T2", "T3"):
        wx, wy = pin_world(m1, m1_dev.pin(pin_id))
        assert any(
            txt == pin_id and abs(x - wx) <= 5.0 and abs(y - wy) <= 5.0
            for x, y, txt in texts
        ), (pin_id, wx, wy)

    mtr = sheet.component("MTR1")
    mtr_dev = s.catalog.get(mtr.library_id)
    for pin_id in ("T1", "T2", "T3"):
        wx, wy = pin_world(mtr, mtr_dev.pin(pin_id))
        assert any(
            txt == pin_id and abs(x - wx) <= 6.0 and abs(y - wy) <= 6.0
            for x, y, txt in texts
        ), (pin_id, wx, wy)

    # Check label layout & zero overlap/collision on the rendered sheet.
    captions = {name: box for name, box in pin_caption_boxes(sheet, s.catalog)}
    for pin_id in ("1", "3", "5", "2", "4", "6"):
        assert f"pin:OL1:{pin_id}" in captions, captions.keys()
    assert colliding_sheet_labels(s.project, s.catalog, sheet, ladder=False, sheet_no=1) == []
    assert covered_labels(s.project, s.catalog, sheet, ladder=False, sheet_no=1) == []

    # Also verify PDF export succeeds with the real renderer.
    pdf_path = tmp_path / "nema_dol.pdf"
    s.export_pdf(pdf_path)
    assert pdf_path.is_file() and pdf_path.stat().st_size > 1000


def test_overload_migration_drops_stale_legacy_keys_when_numeric_exists() -> None:
    """When both legacy T1/T2/T3 and numeric 1/3/5 keys exist, keep numeric and drop legacy."""

    # Both key orderings (legacy before numeric, numeric before legacy) and case/whitespace variants.
    ol1 = Component(
        id="OL1",
        library_id="nema.protection.overload",
        x=40.0,
        y=100.0,
        pin_overrides={
            "T1": {"x": 1.0, "y": 1.0, "side": "top"},
            "1": {"x": 8.0, "y": 0.0, "side": "top"},
            "3": {"x": 18.0, "y": 0.0, "side": "top"},
            "t2 ": {"x": 2.0, "y": 2.0, "side": "top"},
            "T3": {"x": 3.0, "y": 3.0, "side": "top"},
            "5": {"x": 28.0, "y": 0.0, "side": "top"},
            "2": {"x": 8.0, "y": 50.0, "side": "bottom"},
        },
        properties={
            "pin_labels": {
                "T1": "stale_t1",
                "1": "1/L1",
                "3": "3/L2",
                " t2": "stale_t2",
                "T3 ": "stale_t3",
                "5": "5/L3",
                "2": "2/T1",
            },
            "hidden_pins": ["T1", "1", "t3 ", "5"],
        },
    )
    # Case/whitespace duplicate legacy keys without a pre-existing numeric key keep the first value.
    ol2 = Component(
        id="OL2",
        library_id="nema.protection.overload",
        x=120.0,
        y=100.0,
        pin_overrides={
            "t1": {"x": 9.0, "y": 0.0, "side": "top"},
            "T1 ": {"x": 99.0, "y": 0.0, "side": "top"},
        },
        properties={
            "pin_labels": {
                "t2": "3/L2",
                "T2 ": "dup_t2",
            },
        },
    )
    # Non-overload components (contactor and motor) with T1/T2/T3 keys remain untouched.
    cont = Component(
        id="M1",
        library_id="nema.contactors.ac3_9a",
        x=40.0,
        y=20.0,
        pin_overrides={"T1": {"x": 10.0, "y": 70.0, "side": "bottom"}},
        properties={"pin_labels": {"T1": "2/T1", "T2": "4/T2"}},
    )
    motor = Component(
        id="MTR1",
        library_id="nema.loads.motor_3ph",
        x=40.0,
        y=190.0,
        pin_overrides={"T1": {"x": 8.0, "y": 0.0, "side": "top"}},
        properties={"pin_labels": {"T1": "U1"}},
    )
    sheet = Sheet(id="pwr", components=[ol1, ol2, cont, motor])

    assert migrate_legacy_nema_overload_sheet(sheet) is True
    assert ol1.pin_overrides == {
        "1": PinOverride(x=8.0, y=0.0, side="top"),
        "3": PinOverride(x=18.0, y=0.0, side="top"),
        "5": PinOverride(x=28.0, y=0.0, side="top"),
        "2": PinOverride(x=8.0, y=50.0, side="bottom"),
    }
    assert ol1.properties["pin_labels"] == {
        "1": "1/L1",
        "3": "3/L2",
        "5": "5/L3",
        "2": "2/T1",
    }
    assert ol1.properties["hidden_pins"] == ["1", "5"]

    assert ol2.pin_overrides == {"1": PinOverride(x=9.0, y=0.0, side="top")}
    assert ol2.properties["pin_labels"] == {"3": "3/L2"}

    # Non-overload contactor and motor are completely untouched.
    assert cont.pin_overrides == {"T1": PinOverride(x=10.0, y=70.0, side="bottom")}
    assert cont.properties["pin_labels"] == {"T1": "2/T1", "T2": "4/T2"}
    assert motor.pin_overrides == {"T1": PinOverride(x=8.0, y=0.0, side="top")}
    assert motor.properties["pin_labels"] == {"T1": "U1"}

    # Idempotent on second pass (both sheet-level and project-level).
    assert migrate_legacy_nema_overload_sheet(sheet) is False
    proj = Project(name="IdempotentDrop", sheets=[sheet])
    assert migrate_legacy_nema_overload_pins(proj) is False


def test_single_sheet_migration_cross_sheet_offpage_extra_overload_refs() -> None:
    """migrate_legacy_nema_overload_sheet rewrites cross-sheet off-page refs when supplied."""

    def _make_ctrl_sheet() -> Sheet:
        return Sheet(
            id="ctrl",
            components=[
                Component(
                    id="OP_WITH_SHEET",
                    library_id="iec.connection.offpage_ref",
                    x=20.0,
                    y=40.0,
                    properties={
                        "dest_sheet": "pwr",
                        "dest_ref": "OL1",
                        "dest_pin": "T1",
                        "link": "pwr:OL1.T1|ctrl:OP_WITH_SHEET.1",
                    },
                ),
                Component(
                    id="OP_NO_SHEET",
                    library_id="iec.connection.offpage_ref",
                    x=20.0,
                    y=60.0,
                    properties={
                        "dest_ref": "OL1",
                        "dest_pin": "T2",
                        "link": "OL1.T2",
                    },
                ),
                Component(
                    id="OP_NON_OL",
                    library_id="iec.connection.offpage_ref",
                    x=20.0,
                    y=80.0,
                    properties={
                        "dest_sheet": "pwr",
                        "dest_ref": "M1",
                        "dest_pin": "T1",
                        "link": "pwr:M1.T1|ctrl:OP_NON_OL.1",
                    },
                ),
            ],
        )

    # 1. Existing single-sheet caller with no extra refs behaves exactly as before.
    plain = _make_ctrl_sheet()
    assert migrate_legacy_nema_overload_sheet(plain) is False
    assert plain.component("OP_WITH_SHEET").properties["dest_pin"] == "T1"
    assert plain.component("OP_NO_SHEET").properties["dest_pin"] == "T2"
    assert plain.component("OP_NON_OL").properties["dest_pin"] == "T1"

    # 2. With extra_overload_refs, cross-sheet off-page pins and links rewrite even with no local OL.
    with_extra = _make_ctrl_sheet()
    assert migrate_legacy_nema_overload_sheet(with_extra, extra_overload_refs={"OL1"}) is True
    assert with_extra.component("OP_WITH_SHEET").properties["dest_pin"] == "1"
    assert (
        with_extra.component("OP_WITH_SHEET").properties["link"]
        == "pwr:OL1.1|ctrl:OP_WITH_SHEET.1"
    )
    assert with_extra.component("OP_NO_SHEET").properties["dest_pin"] == "3"
    assert with_extra.component("OP_NO_SHEET").properties["link"] == "OL1.3"
    # Non-overload dest_ref is never rewritten.
    assert with_extra.component("OP_NON_OL").properties["dest_pin"] == "T1"
    assert with_extra.component("OP_NON_OL").properties["link"] == "pwr:M1.T1|ctrl:OP_NON_OL.1"
    # Idempotent.
    assert migrate_legacy_nema_overload_sheet(with_extra, extra_overload_refs={"OL1"}) is False

    # 3. With overload_refs_by_sheet, sheet scoping is respected.
    by_sheet = _make_ctrl_sheet()
    by_sheet.components.append(
        Component(
            id="OP_WRONG_SHEET",
            library_id="iec.connection.offpage_ref",
            x=20.0,
            y=100.0,
            properties={
                "dest_sheet": "other",
                "dest_ref": "OL1",
                "dest_pin": "T3",
                "link": "other:OL1.T3",
            },
        )
    )
    assert (
        migrate_legacy_nema_overload_sheet(
            by_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}, "other": set()},
        )
        is True
    )
    assert by_sheet.component("OP_WITH_SHEET").properties["dest_pin"] == "1"
    assert by_sheet.component("OP_NO_SHEET").properties["dest_pin"] == "3"
    assert by_sheet.component("OP_NON_OL").properties["dest_pin"] == "T1"
    assert by_sheet.component("OP_WRONG_SHEET").properties["dest_pin"] == "T3"
    assert by_sheet.component("OP_WRONG_SHEET").properties["link"] == "other:OL1.T3"
    assert (
        migrate_legacy_nema_overload_sheet(
            by_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}, "other": set()},
        )
        is False
    )

    # 4. Single-sheet caller on a sheet that owns its own overload still works as before.
    own_ol_sheet = Sheet(
        id="pwr",
        components=[
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=100.0),
            Component(id="M1", library_id="nema.contactors.ac3_9a", x=40.0, y=20.0),
        ],
        wires=[Wire(id="w1", frm="M1.T1", to="OL1.T1", number="101")],
    )
    assert migrate_legacy_nema_overload_sheet(own_ol_sheet) is True
    assert own_ol_sheet.wires[0].frm == "M1.T1"
    assert own_ol_sheet.wires[0].to == "OL1.1"
    assert migrate_legacy_nema_overload_sheet(own_ol_sheet) is False


def test_import_sheet_migrates_cross_sheet_offpage_dest_pin(tmp_path: Path) -> None:
    """import_sheet passes existing project overload refs so cross-sheet off-page pins migrate."""

    import yaml

    sess = Session.create("CrossSheetImport")
    sess.set_title_block(standard="NEMA/ANSI")
    sess.insert_circuit(kind="dol", control="none", standard="NEMA/ANSI")
    assert sess.project.sheet("main").component("OL1").library_id == "nema.protection.overload"

    ctrl_dict = {
        "id": "ctrl_imp",
        "title": "Control Import",
        "kind": "schematic",
        "standard": "NEMA/ANSI",
        "components": [
            {
                "id": "OP1",
                "library_id": "iec.connection.offpage_ref",
                "x": 20.0,
                "y": 40.0,
                "properties": {
                    "dest_sheet": "main",
                    "dest_ref": "OL1",
                    "dest_pin": "T1",
                    "link": "main:OL1.T1|ctrl_imp:OP1.1",
                },
            },
            {
                "id": "OP2",
                "library_id": "iec.connection.offpage_ref",
                "x": 20.0,
                "y": 60.0,
                "properties": {
                    "dest_sheet": "main",
                    "dest_ref": "M1",
                    "dest_pin": "T1",
                    "link": "main:M1.T1|ctrl_imp:OP2.1",
                },
            },
        ],
        "wires": [],
    }
    ctrl_path = tmp_path / "ctrl_imp.yaml"
    ctrl_path.write_text(yaml.safe_dump(ctrl_dict, sort_keys=False), encoding="utf-8")

    # Adding a new sheet into a project that already has OL1 on sheet "main".
    assert import_sheet(sess, ctrl_path, replace=True) == "ctrl_imp"
    imported = sess.project.sheet("ctrl_imp")
    assert imported.component("OP1").properties["dest_pin"] == "1"
    assert imported.component("OP1").properties["link"] == "main:OL1.1|ctrl_imp:OP1.1"
    assert imported.component("OP2").properties["dest_pin"] == "T1"
    assert imported.component("OP2").properties["link"] == "main:M1.T1|ctrl_imp:OP2.1"

    # Replacing an existing sheet with the same id also uses the other sheets' overload refs.
    ctrl_dict["components"][0]["properties"]["dest_pin"] = "T3"
    ctrl_dict["components"][0]["properties"]["link"] = "main:OL1.T3|ctrl_imp:OP1.1"
    ctrl_path.write_text(yaml.safe_dump(ctrl_dict, sort_keys=False), encoding="utf-8")
    assert import_sheet(sess, ctrl_path, replace=True) == "ctrl_imp"
    replaced = sess.project.sheet("ctrl_imp")
    assert replaced.component("OP1").properties["dest_pin"] == "5"
    assert replaced.component("OP1").properties["link"] == "main:OL1.5|ctrl_imp:OP1.1"
    assert replaced.component("OP2").properties["dest_pin"] == "T1"


def test_pin_caption_boxes_matches_draw_sheet_body_power_sheet_styles() -> None:
    """pin_caption_boxes agrees with painted draw_sheet_body captions across power-sheet styles."""

    from panelcad.core.ink import text_box
    from panelcad.core.ladder import sheet_drawing_style
    from panelcad.render.contents import draw_sheet_body
    from panelcad.render.painter import Painter

    class _CapturePainter(Painter):
        def __init__(self) -> None:
            self.layer = ""
            self.texts: list[tuple[float, float, str, float, str]] = []

        def set_layer(self, name: str) -> None:
            self.layer = name

        def set_stroke(self, color: str, width: float) -> None:
            pass

        def set_fill(self, color: str | None) -> None:
            pass

        def rect(self, x: float, y: float, w: float, h: float) -> None:
            pass

        def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
            pass

        def circle(self, x: float, y: float, r: float) -> None:
            pass

        def arc(self, cx: float, cy: float, radius: float, start_deg: float, sweep_deg: float) -> None:
            pass

        def polyline(self, points: list[tuple[float, float]]) -> None:
            pass

        def polygon(self, points: list[tuple[float, float]]) -> None:
            pass

        def text(
            self,
            x: float,
            y: float,
            text: str,
            size: float,
            align: str = "middle",
            rotate: float = 0,
            *,
            bold: bool = False,
        ) -> None:
            if self.layer == "TEXT" and text:
                self.texts.append((x, y, text, size, align))

        def image(self, path: str, x: float, y: float, w: float, h: float) -> None:
            pass

    cases: list[tuple[str, Project, Sheet, object]] = []

    # 1. Stamped NEMA power sheet.
    s_nema = Session.create("Stamped NEMA Power")
    s_nema.set_title_block(standard="NEMA/ANSI")
    s_nema.insert_circuit(kind="dol", control="none", standard="NEMA/ANSI")
    cases.append(("stamped_nema", s_nema.project, s_nema.project.sheet("main"), s_nema.catalog))

    # 2. Stamped IEC power sheet.
    s_iec = Session.create("Stamped IEC Power")
    s_iec.set_title_block(standard="IEC")
    s_iec.insert_circuit(kind="dol", control="none", standard="IEC")
    cases.append(("stamped_iec", s_iec.project, s_iec.project.sheet("main"), s_iec.catalog))

    # 3. Unstamped in-memory IEC power sheet with drawing_style="iec".
    cat = default_catalog()
    unstamped_iec_sheet = Sheet(
        id="pwr_iec",
        title="IEC Power",
        kind="schematic",
        standard="IEC",
        drawing_style="iec",
        components=[
            Component(id="Q1", library_id="iec.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="K1", library_id="iec.contactors.ac3_9a", x=40.0, y=90.0),
            Component(id="F1", library_id="iec.protection.overload_9a", x=40.0, y=165.0),
            Component(id="M1", library_id="iec.loads.motor_3ph", x=40.0, y=230.0),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="K1.L1", number="L1"),
            Wire(id="w2", frm="Q1.4", to="K1.L2", number="L2"),
            Wire(id="w3", frm="Q1.6", to="K1.L3", number="L3"),
            Wire(id="w4", frm="K1.T1", to="F1.1", number="101"),
            Wire(id="w5", frm="K1.T2", to="F1.3", number="102"),
            Wire(id="w6", frm="K1.T3", to="F1.5", number="103"),
            Wire(id="w7", frm="F1.2", to="M1.U1", number="104"),
            Wire(id="w8", frm="F1.4", to="M1.V1", number="105"),
            Wire(id="w9", frm="F1.6", to="M1.W1", number="106"),
        ],
    )
    unstamped_iec_proj = Project(
        name="Unstamped IEC Power",
        title_block={"standard": "IEC"},
        sheets=[unstamped_iec_sheet],
    )
    cases.append(("unstamped_iec", unstamped_iec_proj, unstamped_iec_sheet, cat))

    # 4. Unstamped in-memory power sheet with drawing_style="ladder".
    unstamped_ladder_sheet = Sheet(
        id="pwr_ladder",
        title="Ladder Style Power",
        kind="schematic",
        standard="NEMA/ANSI",
        drawing_style="ladder",
        components=[
            Component(id="CB1", library_id="nema.breakers.mcb_3p_32a", x=40.0, y=20.0),
            Component(id="M1", library_id="nema.contactors.ac3_9a", x=40.0, y=90.0),
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=165.0),
            Component(id="MTR1", library_id="nema.loads.motor_3ph", x=40.0, y=230.0),
        ],
        wires=[
            Wire(id="w1", frm="CB1.2", to="M1.L1", number="L1"),
            Wire(id="w2", frm="CB1.4", to="M1.L2", number="L2"),
            Wire(id="w3", frm="CB1.6", to="M1.L3", number="L3"),
            Wire(id="w4", frm="M1.T1", to="OL1.1", number="101"),
            Wire(id="w5", frm="M1.T2", to="OL1.3", number="102"),
            Wire(id="w6", frm="M1.T3", to="OL1.5", number="103"),
            Wire(id="w7", frm="OL1.2", to="MTR1.T1", number="104"),
            Wire(id="w8", frm="OL1.4", to="MTR1.T2", number="105"),
            Wire(id="w9", frm="OL1.6", to="MTR1.T3", number="106"),
        ],
    )
    unstamped_ladder_proj = Project(
        name="Unstamped Ladder Power",
        title_block={"standard": "NEMA/ANSI", "drawing_style": "ladder"},
        sheets=[unstamped_ladder_sheet],
    )
    cases.append(("unstamped_ladder", unstamped_ladder_proj, unstamped_ladder_sheet, cat))

    for label, proj, sh, sheet_cat in cases:
        # All callers (svg.py, page.py, dxf.py, ansi_drafting.py) resolve style via sheet_drawing_style.
        drawn_style = sheet_drawing_style(sh, proj)
        assert drawn_style == "freeform", (label, drawn_style)

        clear_resolved_labels()
        probe = _CapturePainter()
        draw_sheet_body(
            probe,
            sh,
            sheet_cat,
            drawing_style=drawn_style,
            project=proj,
            sheet_no=1,
        )
        painted_boxes: list[tuple[str, tuple[float, float, float, float]]] = []
        for x, y, txt, size, align in probe.texts:
            if abs(size - 1.9) < 1e-6:
                box = text_box(x, y, txt, size, align)
                assert box is not None
                painted_boxes.append((txt, box))

        for with_project in (None, proj):
            computed = pin_caption_boxes(sh, sheet_cat, project=with_project)
            computed_boxes = [(name.split(":", 2)[2], box) for name, box in computed]
            assert len(computed_boxes) == len(painted_boxes) > 0, (
                label,
                with_project is not None,
                computed_boxes,
                painted_boxes,
            )
            for (c_txt, c_box), (p_txt, p_box) in zip(computed_boxes, painted_boxes, strict=True):
                assert c_txt == p_txt, (label, c_txt, p_txt)
                assert all(abs(a - b) < 1e-6 for a, b in zip(c_box, p_box, strict=True)), (
                    label,
                    c_txt,
                    c_box,
                    p_box,
                )


def test_single_sheet_migration_cross_sheet_clash_and_unknown_dest_sheet() -> None:
    """Unqualified cross-sheet clash protection and strict explicit dest_sheet lookup."""

    # 1. Direct call with overload_refs_by_sheet + non_overload_refs_by_sheet (no extra_overload_refs):
    #    OL1 is an overload on pwr1 and a non-overload on pwr2; OL2 clashes with nothing.
    clash_sheet = Sheet(
        id="ctrl",
        components=[
            Component(
                id="OP_CLASH_UNQUAL",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=20.0,
                properties={"dest_ref": "OL1", "dest_pin": "T1", "link": "OL1.T1"},
            ),
            Component(
                id="OP_CLASH_PWR1",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=40.0,
                properties={
                    "dest_sheet": "pwr1",
                    "dest_ref": "OL1",
                    "dest_pin": "T1",
                    "link": "pwr1:OL1.T1|ctrl:OP_CLASH_PWR1.1",
                },
            ),
            Component(
                id="OP_CLASH_PWR2",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=60.0,
                properties={
                    "dest_sheet": "pwr2",
                    "dest_ref": "OL1",
                    "dest_pin": "T2",
                    "link": "pwr2:OL1.T2|ctrl:OP_CLASH_PWR2.1",
                },
            ),
            Component(
                id="OP_CLEAN_UNQUAL",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=80.0,
                properties={"dest_ref": "OL2", "dest_pin": "T2", "link": "OL2.T2"},
            ),
        ],
    )
    assert (
        migrate_legacy_nema_overload_sheet(
            clash_sheet,
            overload_refs_by_sheet={"pwr1": {"OL1", "OL2"}, "pwr2": set()},
            non_overload_refs_by_sheet={"pwr2": {"OL1"}},
        )
        is True
    )
    assert clash_sheet.component("OP_CLASH_UNQUAL").properties["dest_pin"] == "T1"
    assert clash_sheet.component("OP_CLASH_UNQUAL").properties["link"] == "OL1.T1"
    assert clash_sheet.component("OP_CLASH_PWR1").properties["dest_pin"] == "1"
    assert (
        clash_sheet.component("OP_CLASH_PWR1").properties["link"]
        == "pwr1:OL1.1|ctrl:OP_CLASH_PWR1.1"
    )
    assert clash_sheet.component("OP_CLASH_PWR2").properties["dest_pin"] == "T2"
    assert (
        clash_sheet.component("OP_CLASH_PWR2").properties["link"]
        == "pwr2:OL1.T2|ctrl:OP_CLASH_PWR2.1"
    )
    assert clash_sheet.component("OP_CLEAN_UNQUAL").properties["dest_pin"] == "3"
    assert clash_sheet.component("OP_CLEAN_UNQUAL").properties["link"] == "OL2.3"
    # Idempotent.
    assert (
        migrate_legacy_nema_overload_sheet(
            clash_sheet,
            overload_refs_by_sheet={"pwr1": {"OL1", "OL2"}, "pwr2": set()},
            non_overload_refs_by_sheet={"pwr2": {"OL1"}},
        )
        is False
    )

    # 2. Direct call with overload_refs_by_sheet only, no clash: unqualified dest_pin still rewrites.
    no_clash_sheet = Sheet(
        id="ctrl",
        components=[
            Component(
                id="OP_UNQUAL",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=20.0,
                properties={"dest_ref": "OL1", "dest_pin": "T2", "link": "OL1.T2"},
            ),
        ],
    )
    assert (
        migrate_legacy_nema_overload_sheet(
            no_clash_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}},
        )
        is True
    )
    assert no_clash_sheet.component("OP_UNQUAL").properties["dest_pin"] == "3"
    assert no_clash_sheet.component("OP_UNQUAL").properties["link"] == "OL1.3"
    assert (
        migrate_legacy_nema_overload_sheet(
            no_clash_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}},
        )
        is False
    )

    # 3. Explicit unknown dest_sheet does NOT fall back (overload_refs_by_sheet, self-sheet, and project).
    dangling_sheet = Sheet(
        id="ctrl",
        components=[
            Component(
                id="OP_MISSING",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=20.0,
                properties={
                    "dest_sheet": "missing",
                    "dest_ref": "OL1",
                    "dest_pin": "T1",
                    "link": "missing:OL1.T1|ctrl:OP_MISSING.1",
                },
            ),
            Component(
                id="OP_KNOWN",
                library_id="iec.connection.offpage_ref",
                x=20.0,
                y=40.0,
                properties={
                    "dest_sheet": "pwr",
                    "dest_ref": "OL1",
                    "dest_pin": "T3",
                    "link": "pwr:OL1.T3|ctrl:OP_KNOWN.1",
                },
            ),
        ],
    )
    assert (
        migrate_legacy_nema_overload_sheet(
            dangling_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}},
        )
        is True
    )
    assert dangling_sheet.component("OP_MISSING").properties["dest_pin"] == "T1"
    assert (
        dangling_sheet.component("OP_MISSING").properties["link"]
        == "missing:OL1.T1|ctrl:OP_MISSING.1"
    )
    assert dangling_sheet.component("OP_KNOWN").properties["dest_pin"] == "5"
    assert (
        dangling_sheet.component("OP_KNOWN").properties["link"]
        == "pwr:OL1.5|ctrl:OP_KNOWN.1"
    )
    assert (
        migrate_legacy_nema_overload_sheet(
            dangling_sheet,
            overload_refs_by_sheet={"pwr": {"OL1"}},
        )
        is False
    )

    # 4. Self-sheet dest_sheet still works while unknown dest_sheet does not fall back to own_ol_refs.
    self_sheet = Sheet(
        id="pwr",
        components=[
            Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=100.0),
            Component(
                id="OP_SELF",
                library_id="iec.connection.offpage_ref",
                x=100.0,
                y=100.0,
                properties={
                    "dest_sheet": "pwr",
                    "dest_ref": "OL1",
                    "dest_pin": "T1",
                    "link": "pwr:OL1.T1",
                },
            ),
            Component(
                id="OP_UNKNOWN",
                library_id="iec.connection.offpage_ref",
                x=100.0,
                y=120.0,
                properties={
                    "dest_sheet": "nonexistent",
                    "dest_ref": "OL1",
                    "dest_pin": "T2",
                    "link": "nonexistent:OL1.T2",
                },
            ),
        ],
    )
    assert migrate_legacy_nema_overload_sheet(self_sheet) is True
    assert self_sheet.component("OP_SELF").properties["dest_pin"] == "1"
    assert self_sheet.component("OP_SELF").properties["link"] == "pwr:OL1.1"
    assert self_sheet.component("OP_UNKNOWN").properties["dest_pin"] == "T2"
    assert self_sheet.component("OP_UNKNOWN").properties["link"] == "nonexistent:OL1.T2"
    assert migrate_legacy_nema_overload_sheet(self_sheet) is False

    # 5. Project-level migration also leaves explicit unknown dest_sheet untouched.
    proj = Project(
        name="UnknownDestSheetProj",
        sheets=[
            Sheet(
                id="pwr",
                components=[
                    Component(id="OL1", library_id="nema.protection.overload", x=40.0, y=100.0)
                ],
            ),
            Sheet(
                id="ctrl",
                components=[
                    Component(
                        id="OP_MISSING",
                        library_id="iec.connection.offpage_ref",
                        x=20.0,
                        y=20.0,
                        properties={
                            "dest_sheet": "missing",
                            "dest_ref": "OL1",
                            "dest_pin": "T1",
                            "link": "missing:OL1.T1",
                        },
                    ),
                    Component(
                        id="OP_PWR",
                        library_id="iec.connection.offpage_ref",
                        x=20.0,
                        y=40.0,
                        properties={
                            "dest_sheet": "pwr",
                            "dest_ref": "OL1",
                            "dest_pin": "T2",
                            "link": "pwr:OL1.T2",
                        },
                    ),
                ],
            ),
        ],
    )
    # Note: Project model_validator already runs migrate_legacy_nema_overload_pins on construction.
    assert proj.sheet("ctrl").component("OP_MISSING").properties["dest_pin"] == "T1"
    assert proj.sheet("ctrl").component("OP_MISSING").properties["link"] == "missing:OL1.T1"
    assert proj.sheet("ctrl").component("OP_PWR").properties["dest_pin"] == "3"
    assert proj.sheet("ctrl").component("OP_PWR").properties["link"] == "pwr:OL1.3"
    assert migrate_legacy_nema_overload_pins(proj) is False
