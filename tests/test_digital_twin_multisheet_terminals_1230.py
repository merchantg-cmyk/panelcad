"""Regression tests for multi-sheet terminals and device metadata in digital-twin manifests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from panelcad.api.session import Session
from panelcad.cli.main import app
from panelcad.core.digital_twin import (
    DIGITAL_TWIN_FORMAT,
    DIGITAL_TWIN_SCHEMA,
    build_digital_twin_manifest,
    write_digital_twin_manifest,
)
from panelcad.core.models import Component, Project, Sheet, TitleBlock, Wire
from panelcad.library.catalog import Catalog

STANDARDS = ("IEC", "NEMA/ANSI")
runner = CliRunner()


def _catalog() -> Catalog:
    return Catalog.load_builtin()


def _symbols(standard: str) -> dict[str, str]:
    if standard == "IEC":
        return {
            "terminal": "iec.terminals.x_2p5",
            "breaker": "iec.breakers.mcb_1p_16a",
            "contactor": "iec.contactors.ac3_9a",
            "relay": "iec.relays.cr",
            "strip": "X1",
            "term_id": "X1-1",
            "term2_id": "X1-2",
            "contactor_id": "K1",
            "relay_id": "K2",
            "breaker_id": "Q1",
        }
    return {
        "terminal": "nema.terminals.x_2p5",
        "breaker": "nema.breakers.mcb_1p_16a",
        "contactor": "nema.contactors.ac3_9a",
        "relay": "nema.relays.cr",
        "strip": "TB1",
        "term_id": "TB1-1",
        "term2_id": "TB1-2",
        "contactor_id": "M1",
        "relay_id": "CR1",
        "breaker_id": "CB1",
    }


def _make_project(
    sheets: list[Sheet],
    *,
    standard: str,
    name: str = "Synthetic Multi-Sheet Panel",
) -> Project:
    return Project(
        name=name,
        title_block=TitleBlock(standard=standard, rail_hot="L1", rail_return="L2"),
        sheets=sheets,
    )


def _find_terminal(manifest: dict[str, Any], term_id: str) -> dict[str, Any]:
    matches = [row for row in manifest["terminals"] if row["id"].casefold() == term_id.casefold()]
    assert len(matches) == 1, f"expected 1 terminal entry for {term_id}, got {matches}"
    return matches[0]


def _find_device(manifest: dict[str, Any], tag: str) -> dict[str, Any]:
    matches = [row for row in manifest["devices"] if row["tag"].casefold() == tag.casefold()]
    assert len(matches) == 1, f"expected 1 device entry for {tag}, got {matches}"
    return matches[0]


@pytest.mark.parametrize("standard", STANDARDS)
def test_multisheet_terminal_merges_and_deduplicates_wires_independent_of_sheet_order(
    standard: str,
) -> None:
    """A terminal on two schematic sheets merges all wires, deduplicated, regardless of sheet order."""

    catalog = _catalog()
    sym = _symbols(standard)

    sheet_power = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id=sym["breaker_id"], library_id=sym["breaker"], x=40.0, y=40.0),
            Component(id=sym["term_id"], library_id=sym["terminal"], x=120.0, y=40.0),
            Component(
                id="X1",
                library_id=sym["terminal"],
                x=120.0,
                y=90.0,
                properties={"strip": "TB1", "terminal": "1"},
            ),
        ],
        wires=[
            Wire(id="w1", frm=f"{sym['breaker_id']}.2", to=f"{sym['term_id']}.A", net="NET_A", number="205"),
            Wire(id="w2", frm=f"{sym['term_id']}.B", to="X1.A", net="NET_SHARED", number="101"),
        ],
    )
    sheet_control = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=40.0,
                y=40.0,
                properties={"part_number": "3004362", "manufacturer": "VendorAlpha"},
            ),
            Component(
                id="X1",
                library_id=sym["terminal"],
                x=40.0,
                y=90.0,
                properties={"strip": "TB1", "terminal": "1", "part_number": 3004362},
            ),
            Component(id=sym["relay_id"], library_id=sym["relay"], x=140.0, y=40.0),
        ],
        wires=[
            Wire(id="w3", frm=f"{sym['term_id']}.A", to=f"{sym['relay_id']}.A1", net="NET_SHARED", number="101"),
            Wire(id="w4", frm=f"{sym['term_id']}.B", to=f"{sym['relay_id']}.A2", net="NET_C", number="12"),
            Wire(id="w5", frm="X1.B", to=f"{sym['relay_id']}.A2", net="NET_D", number="205"),
        ],
    )

    proj_ab = _make_project([sheet_power, sheet_control], standard=standard)
    proj_ba = _make_project(
        [sheet_control.model_copy(deep=True), sheet_power.model_copy(deep=True)],
        standard=standard,
    )

    manifest_ab = build_digital_twin_manifest(proj_ab, catalog)
    manifest_ba = build_digital_twin_manifest(proj_ba, catalog)

    term_ab = _find_terminal(manifest_ab, sym["term_id"])
    term_ba = _find_terminal(manifest_ba, sym["term_id"])
    assert term_ab["wires"] == ["12", "101", "205"]
    assert term_ba["wires"] == ["12", "101", "205"]
    assert term_ab["part_number"] == "3004362"
    assert term_ba["part_number"] == "3004362"

    x1_ab = _find_terminal(manifest_ab, "X1")
    x1_ba = _find_terminal(manifest_ba, "X1")
    assert x1_ab["strip"] == "TB1"
    assert x1_ab["terminal"] == "1"
    assert x1_ab["wires"] == ["101", "205"]
    assert x1_ba["wires"] == ["101", "205"]
    assert x1_ab["part_number"] == "3004362"
    assert x1_ba["part_number"] == "3004362"

    dev_ab = _find_device(manifest_ab, sym["term_id"])
    assert dev_ab["part_number"] == "3004362"
    assert dev_ab["manufacturer"] == "VendorAlpha"
    assert [loc["sheet"] for loc in dev_ab["schematic_locations"]] == ["power", "control"]


@pytest.mark.parametrize("standard", STANDARDS)
def test_terminal_plan_sheet_before_schematic_still_yields_schematic_wires(
    standard: str,
) -> None:
    """A terminal-plan or layout sheet placed before schematic sheets must not drop wires."""

    catalog = _catalog()
    sym = _symbols(standard)

    terminal_plan = Sheet(
        id="terminal_plan",
        title="Terminal Plan",
        kind="terminal",
        strip=sym["strip"],
        components=[
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=20.0,
                y=20.0,
                properties={"strip": sym["strip"], "terminal": "1"},
            ),
            Component(
                id=sym["term2_id"],
                library_id=sym["terminal"],
                x=30.0,
                y=20.0,
                properties={"strip": sym["strip"], "terminal": "2"},
            ),
        ],
    )
    sheet_1 = Sheet(
        id="sheet1",
        title="Schematic 1",
        kind="schematic",
        components=[
            Component(id=sym["breaker_id"], library_id=sym["breaker"], x=40.0, y=40.0),
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=120.0,
                y=40.0,
                properties={"part_number": "3004362", "manufacturer": "VendorAlpha"},
            ),
        ],
        wires=[
            Wire(id="w1", frm=f"{sym['breaker_id']}.2", to=f"{sym['term_id']}.A", net="N1", number="101"),
        ],
    )
    sheet_2 = Sheet(
        id="sheet2",
        title="Schematic 2",
        kind="io",
        components=[
            Component(id=sym["term_id"], library_id=sym["terminal"], x=40.0, y=40.0),
            Component(id=sym["term2_id"], library_id=sym["terminal"], x=40.0, y=80.0),
            Component(id=sym["relay_id"], library_id=sym["relay"], x=140.0, y=40.0),
        ],
        wires=[
            Wire(id="w2", frm=f"{sym['term_id']}.B", to=f"{sym['relay_id']}.A1", net="N2", number="205"),
            Wire(id="w3", frm=f"{sym['relay_id']}.A2", to=f"{sym['term2_id']}.A", net="N3", number="200"),
        ],
    )

    plan_first = _make_project([terminal_plan, sheet_1, sheet_2], standard=standard)
    plan_last = _make_project(
        [
            sheet_1.model_copy(deep=True),
            sheet_2.model_copy(deep=True),
            terminal_plan.model_copy(deep=True),
        ],
        standard=standard,
    )

    manifest_first = build_digital_twin_manifest(plan_first, catalog)
    manifest_last = build_digital_twin_manifest(plan_last, catalog)

    t1_first = _find_terminal(manifest_first, sym["term_id"])
    t1_last = _find_terminal(manifest_last, sym["term_id"])
    assert t1_first["wires"] == ["101", "205"]
    assert t1_first["wires"] == t1_last["wires"]
    assert t1_first["sheet"] == "sheet1"
    assert t1_first["sheet"] == t1_last["sheet"]
    assert t1_first["part_number"] == "3004362"
    assert t1_first["part_number"] == t1_last["part_number"]

    t2_first = _find_terminal(manifest_first, sym["term2_id"])
    assert t2_first["wires"] == ["200"]
    assert t2_first["sheet"] == "sheet2"

    d1_first = _find_device(manifest_first, sym["term_id"])
    assert d1_first["part_number"] == "3004362"
    assert d1_first["manufacturer"] == "VendorAlpha"


@pytest.mark.parametrize("standard", STANDARDS)
def test_terminal_metadata_fills_missing_without_clobbering_earlier_values(
    standard: str,
) -> None:
    """Later terminal part_number/manufacturer fills blanks; earlier non-empty values win."""

    catalog = _catalog()
    sym = _symbols(standard)

    # term_id: missing metadata on sheet 1, filled on sheet 2, ignored on sheet 3.
    # term2_id: non-empty metadata on sheet 1 must not be clobbered by sheet 2.
    # X9: no explicit strip/terminal on sheet 1, explicit strip/terminal + catalog fallback on sheet 2.
    sheet_1 = Sheet(
        id="s1",
        title="Sheet 1",
        kind="schematic",
        components=[
            Component(id=sym["term_id"], library_id=sym["terminal"], x=40.0, y=40.0, properties={}),
            Component(
                id=sym["term2_id"],
                library_id=sym["terminal"],
                x=40.0,
                y=80.0,
                properties={
                    "part_number": "PN-FIRST",
                    "manufacturer": "VendorFirst",
                    "description": "Primary feed terminal",
                },
            ),
            Component(id="X9", library_id=sym["terminal"], x=40.0, y=120.0, properties={}),
        ],
        wires=[
            Wire(id="w1", frm=f"{sym['term_id']}.A", to=f"{sym['term2_id']}.A", net="N1", number="101"),
            Wire(id="w2", frm=f"{sym['term2_id']}.B", to="X9.A", net="N2", number="102"),
        ],
    )
    sheet_2 = Sheet(
        id="s2",
        title="Sheet 2",
        kind="schematic",
        components=[
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=40.0,
                y=40.0,
                properties={"part_number": "3004362"},
            ),
            Component(
                id=sym["term2_id"],
                library_id=sym["terminal"],
                x=40.0,
                y=80.0,
                properties={
                    "part_number": "PN-SECOND",
                    "manufacturer": "VendorSecond",
                    "description": "Later terminal description",
                },
            ),
            Component(
                id="X9",
                library_id=sym["terminal"],
                x=40.0,
                y=120.0,
                properties={
                    "strip": sym["strip"],
                    "terminal": "9",
                    "catalog": "CAT-X9",
                    "manufacturer": "VendorCatalog",
                },
            ),
        ],
        wires=[
            Wire(id="w3", frm=f"{sym['term_id']}.B", to="X9.B", net="N3", number="205"),
        ],
    )
    sheet_3 = Sheet(
        id="s3",
        title="Sheet 3",
        kind="schematic",
        components=[
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=40.0,
                y=40.0,
                properties={
                    "part_number": "PN-THIRD",
                    "manufacturer": "VendorThird",
                    "description": "Feed-through block 2.5mm2",
                },
            ),
        ],
    )

    project = _make_project([sheet_1, sheet_2, sheet_3], standard=standard)
    manifest = build_digital_twin_manifest(project, catalog)

    t1 = _find_terminal(manifest, sym["term_id"])
    assert t1["part_number"] == "3004362"
    assert t1["wires"] == ["101", "205"]

    d1 = _find_device(manifest, sym["term_id"])
    assert d1["part_number"] == "3004362"
    assert d1["manufacturer"] == "VendorThird"
    assert d1["name"] == "Feed-through block 2.5mm2"

    t2 = _find_terminal(manifest, sym["term2_id"])
    assert t2["part_number"] == "PN-FIRST"
    assert t2["wires"] == ["101", "102"]

    d2 = _find_device(manifest, sym["term2_id"])
    assert d2["part_number"] == "PN-FIRST"
    assert d2["manufacturer"] == "VendorFirst"
    assert d2["name"] == "Primary feed terminal"

    tx9 = _find_terminal(manifest, "X9")
    assert tx9["strip"] == sym["strip"]
    assert tx9["terminal"] == "9"
    assert tx9["part_number"] == "CAT-X9"
    assert tx9["wires"] == ["102", "205"]

    dx9 = _find_device(manifest, "X9")
    assert dx9["part_number"] == "CAT-X9"
    assert dx9["manufacturer"] == "VendorCatalog"


@pytest.mark.parametrize("standard", STANDARDS)
def test_device_metadata_fills_missing_without_clobbering_earlier_values(
    standard: str,
) -> None:
    """Device part_number, manufacturer, and description fill from later sheets without clobbering."""

    catalog = _catalog()
    sym = _symbols(standard)

    # contactor_id: missing metadata (whitespace-only on sheet 1), filled on sheet 2, not clobbered by sheet 3.
    # relay_id: complete metadata on sheet 1, must not be clobbered by sheet 2.
    sheet_1 = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(
                id=sym["contactor_id"],
                library_id=sym["contactor"],
                x=60.0,
                y=60.0,
                properties={"part_number": "  ", "manufacturer": "", "description": "   "},
            ),
            Component(
                id=sym["relay_id"],
                library_id=sym["relay"],
                x=140.0,
                y=60.0,
                properties={
                    "part_number": "RLY-100",
                    "manufacturer": "VendorFirst",
                    "description": "Initial control relay",
                    "dim_source": "catalog",
                    "width_mm": 22.5,
                    "height_mm": 80.0,
                    "depth_mm": 70.0,
                    "mount": "din_rail",
                },
            ),
        ],
    )
    sheet_2 = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(
                id=sym["contactor_id"],
                library_id=sym["contactor"],
                x=80.0,
                y=50.0,
                properties={
                    "part_number": "CNT-200",
                    "manufacturer": "VendorAlpha",
                    "description": "Main motor contactor 12A",
                    "dim_source": "catalog",
                    "width_mm": 45.0,
                    "height_mm": 81.0,
                    "depth_mm": 80.5,
                    "mount": "din_rail",
                },
            ),
            Component(
                id=sym["relay_id"],
                library_id=sym["relay"],
                x=160.0,
                y=50.0,
                properties={
                    "part_number": "RLY-999",
                    "manufacturer": "VendorOther",
                    "description": "Different relay description",
                    "dim_source": "measured",
                    "width_mm": 30.0,
                    "height_mm": 90.0,
                    "depth_mm": 75.0,
                },
            ),
        ],
    )
    sheet_3 = Sheet(
        id="enclosure",
        title="Panel Layout",
        kind="panel_layout",
        components=[
            Component(
                id=sym["contactor_id"],
                library_id=sym["contactor"],
                x=100.0,
                y=100.0,
                properties={
                    "part_number": "CNT-LATE",
                    "manufacturer": "VendorLate",
                    "description": "Late contactor description",
                },
            ),
        ],
    )

    project = _make_project([sheet_1, sheet_2, sheet_3], standard=standard)
    manifest = build_digital_twin_manifest(project, catalog)

    contactor = _find_device(manifest, sym["contactor_id"])
    assert contactor["part_number"] == "CNT-200"
    assert contactor["manufacturer"] == "VendorAlpha"
    assert contactor["name"] == "Main motor contactor 12A"
    assert contactor["dim_source"] == "catalog"
    assert contactor["footprint_mm"] == {"width": 45.0, "height": 81.0, "depth": 80.5}
    assert [loc["sheet"] for loc in contactor["schematic_locations"]] == ["power", "control"]
    assert [pos["sheet"] for pos in contactor["panel_positions"]] == ["enclosure"]

    relay = _find_device(manifest, sym["relay_id"])
    assert relay["part_number"] == "RLY-100"
    assert relay["manufacturer"] == "VendorFirst"
    assert relay["name"] == "Initial control relay"
    assert relay["dim_source"] == "catalog"
    assert relay["footprint_mm"] == {"width": 22.5, "height": 80.0, "depth": 70.0}


@pytest.mark.parametrize("standard", STANDARDS)
def test_save_reopen_export_and_determinism(standard: str, tmp_path: Path) -> None:
    """Save/reopen, twin-manifest CLI/file export, and repeated builds produce identical manifests."""

    sym = _symbols(standard)
    terminal_plan = Sheet(
        id="strip_plan",
        title="Terminal Plan",
        kind="terminal",
        strip=sym["strip"],
        components=[
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=20.0,
                y=20.0,
                properties={"strip": sym["strip"], "terminal": "1"},
            ),
        ],
    )
    sheet_1 = Sheet(
        id="power",
        title="Power",
        kind="schematic",
        components=[
            Component(id=sym["breaker_id"], library_id=sym["breaker"], x=40.0, y=40.0),
            Component(id=sym["contactor_id"], library_id=sym["contactor"], x=100.0, y=40.0),
            Component(id=sym["term_id"], library_id=sym["terminal"], x=160.0, y=40.0),
        ],
        wires=[
            Wire(id="w1", frm=f"{sym['breaker_id']}.2", to=f"{sym['term_id']}.A", net="NET_1", number="101"),
        ],
    )
    sheet_2 = Sheet(
        id="control",
        title="Control",
        kind="schematic",
        components=[
            Component(
                id=sym["contactor_id"],
                library_id=sym["contactor"],
                x=40.0,
                y=40.0,
                properties={
                    "part_number": "CNT-24V",
                    "manufacturer": "VendorAlpha",
                    "description": "Control contactor 24VDC",
                },
            ),
            Component(
                id=sym["term_id"],
                library_id=sym["terminal"],
                x=120.0,
                y=40.0,
                properties={
                    "part_number": "3004362",
                    "manufacturer": "VendorBeta",
                },
            ),
        ],
        wires=[
            Wire(id="w2", frm=f"{sym['term_id']}.B", to=f"{sym['contactor_id']}.A1", net="NET_2", number="205"),
        ],
    )

    project = _make_project([terminal_plan, sheet_1, sheet_2], standard=standard)
    session = Session(project, catalog=_catalog())

    manifest_first = build_digital_twin_manifest(session.project, session.catalog)
    manifest_second = build_digital_twin_manifest(session.project, session.catalog)
    assert manifest_first == manifest_second
    assert json.dumps(manifest_first, indent=2) == json.dumps(manifest_second, indent=2)

    proj_path = tmp_path / f"panel_{standard.replace('/', '_').lower()}.pcad.yaml"
    session.save(proj_path)

    reopened = Session.open(proj_path)
    manifest_reopened = build_digital_twin_manifest(reopened.project, reopened.catalog)
    assert manifest_reopened == manifest_first

    exported_path = tmp_path / "exported.twin.json"
    write_digital_twin_manifest(reopened.project, reopened.catalog, exported_path)
    exported_data = json.loads(exported_path.read_text(encoding="utf-8"))
    assert exported_data == manifest_first

    cli_out = tmp_path / "cli.twin.json"
    res = runner.invoke(app, ["twin-manifest", str(proj_path), "--out", str(cli_out), "--json"])
    assert res.exit_code == 0, res.output
    cli_data = json.loads(cli_out.read_text(encoding="utf-8"))
    assert cli_data == manifest_first

    term = _find_terminal(cli_data, sym["term_id"])
    assert term["wires"] == ["101", "205"]
    assert term["part_number"] == "3004362"
    assert term["sheet"] == "power"

    contactor = _find_device(cli_data, sym["contactor_id"])
    assert contactor["part_number"] == "CNT-24V"
    assert contactor["manufacturer"] == "VendorAlpha"
    assert contactor["name"] == "Control contactor 24VDC"


def test_single_sheet_manifest_schema_and_keys_unchanged() -> None:
    """Single-sheet project keeps exact manifest schema, keys, and deterministic ordering."""

    catalog = _catalog()
    sheet = Sheet(
        id="main",
        title="Main",
        kind="schematic",
        components=[
            Component(
                id="Q1",
                library_id="iec.breakers.mcb_1p_16a",
                x=40.0,
                y=40.0,
                properties={
                    "part_number": "MCB-16A",
                    "manufacturer": "VendorAlpha",
                    "description": "1P 16A breaker",
                },
            ),
            Component(
                id="X1-1",
                library_id="iec.terminals.x_2p5",
                x=120.0,
                y=40.0,
                properties={
                    "part_number": "3004362",
                    "manufacturer": "VendorBeta",
                },
            ),
        ],
        wires=[
            Wire(id="w1", frm="Q1.2", to="X1-1.A", net="NET_1", number="101"),
        ],
    )
    project = _make_project([sheet], standard="IEC", name="Single Sheet Panel")
    manifest = build_digital_twin_manifest(project, catalog)

    assert manifest["format"] == DIGITAL_TWIN_FORMAT
    assert manifest["schema"] == DIGITAL_TWIN_SCHEMA
    assert set(manifest.keys()) == {
        "format",
        "schema",
        "generator",
        "example_id",
        "project",
        "safety",
        "enclosure",
        "devices",
        "terminals",
        "wires",
        "fault_checklists",
    }
    assert [d["tag"] for d in manifest["devices"]] == ["Q1", "X1-1"]
    for dev in manifest["devices"]:
        assert set(dev.keys()) == {
            "tag",
            "name",
            "category",
            "library_id",
            "manufacturer",
            "part_number",
            "dim_source",
            "mounting",
            "footprint_mm",
            "schematic_locations",
            "panel_positions",
        }
    assert len(manifest["terminals"]) == 1
    term = manifest["terminals"][0]
    assert term == {
        "id": "X1-1",
        "strip": "X1",
        "terminal": "1",
        "sheet": "main",
        "part_number": "3004362",
        "wires": ["101"],
    }
