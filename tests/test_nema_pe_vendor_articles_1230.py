"""Regression tests for NEMA PE and accessory vendor article parity across CSV and XML exports."""

from __future__ import annotations

import csv
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from typer.testing import CliRunner
import yaml

from panelcad import Session
from panelcad.cli.agent import Agent
from panelcad.cli.main import app
from panelcad.convert.standard_map import ENTRIES
from panelcad.examples.panels import EXAMPLE_PANELS, example_panel_path
from panelcad.io.vendor_strip.export import export_rows
from panelcad.io.vendor_strip.mapping import load_article_table, map_article
from panelcad.io.vendor_strip.xmlcheck import (
    PHOENIX_NS,
    WAGO_NS,
    validate_phoenix_xml,
    validate_wago_xml,
)
from panelcad.library.catalog import Catalog, default_catalog
from panelcad.library.parts import default_parts_catalog
from panelcad.library.paths import builtin_library_dir

VENDORS = ("phoenix", "weidmueller", "wago")

EXPECTED_PE_ARTICLES = {
    "phoenix": "3044128",
    "weidmueller": "1010100000",
    "wago": "2004-1207",
}

EXPECTED_PE_DESIGNATIONS = {
    "phoenix": "UT 4-PE",
    "weidmueller": "WPE 4",
    "wago": "2-conductor ground terminal block 4 mm²",
}

EXPECTED_X2P5_ARTICLES = {
    "phoenix": "3044076",
    "weidmueller": "1020000000",
    "wago": "2002-1201",
}

EXPECTED_ACCESSORY_ARTICLES = {
    "end_stop": {
        "phoenix": "3022218",
        "weidmueller": "1061200000",
        "wago": "249-116",
    },
    "end_plate": {
        "phoenix": "3047028",
        "weidmueller": "1050000000",
        "wago": "2002-1291",
    },
    "partition": {
        "phoenix": "3047167",
        "weidmueller": "1050100000",
        "wago": "2002-1292",
    },
}


def _csv_rows_by_tag(path: Path, vendor: str) -> dict[str, dict[str, str]]:
    if vendor == "weidmueller":
        with path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh, delimiter=";"))
        return {
            row[1]: {"article": row[0], "tag": row[1], "marker": row[2]}
            for row in rows
        }
    with path.open("r", encoding="utf-8", newline="") as fh:
        rows_dict = list(csv.DictReader(fh))
    return {row["Tag"]: row for row in rows_dict}


def _xml_items_by_tag(path: Path, namespace: str) -> dict[str, dict[str, str]]:
    root = ET.parse(path).getroot()
    items = root.findall(f"{{{namespace}}}TerminalStrip/{{{namespace}}}Item")
    by_tag: dict[str, dict[str, str]] = {}
    for item in items:
        tag = item.findtext(f"{{{namespace}}}Tag") or ""
        by_tag[tag] = {
            "kind": item.findtext(f"{{{namespace}}}Kind") or "",
            "article": item.findtext(f"{{{namespace}}}Article") or "",
            "designation": item.findtext(f"{{{namespace}}}Designation") or "",
            "library_id": item.findtext(f"{{{namespace}}}LibraryId") or "",
            "mapped": item.findtext(f"{{{namespace}}}Mapped") or "",
        }
    return by_tag


def _export_all_formats(
    session: Session,
    out_dir: Path,
    strip: str,
    prefix: str,
) -> dict[str, dict[str, object]]:
    phx_csv = out_dir / f"{prefix}_phoenix.csv"
    phx_xml = out_dir / f"{prefix}_phoenix.xml"
    wmc_csv = out_dir / f"{prefix}_weidmueller.csv"
    wago_csv = out_dir / f"{prefix}_wago.csv"
    wago_xml = out_dir / f"{prefix}_wago.xml"

    phx_csv_res = session.export_terminal_strip(phx_csv, strip, "phoenix")
    phx_xml_res = session.export_terminal_strip(phx_xml, strip, "clipx")
    wmc_csv_res = session.export_terminal_strip(wmc_csv, strip, "weidmueller")
    wago_csv_res = session.export_terminal_strip(wago_csv, strip, "wago")
    wago_xml_res = session.export_terminal_strip(wago_xml, strip, "wagoxml")

    assert validate_phoenix_xml(phx_xml) == []
    assert validate_wago_xml(wago_xml) == []

    return {
        "phoenix_csv": {
            "result": phx_csv_res,
            "path": phx_csv,
            "by_tag": _csv_rows_by_tag(phx_csv, "phoenix"),
        },
        "phoenix_xml": {
            "result": phx_xml_res,
            "path": phx_xml,
            "by_tag": _xml_items_by_tag(phx_xml, PHOENIX_NS),
        },
        "weidmueller_csv": {
            "result": wmc_csv_res,
            "path": wmc_csv,
            "by_tag": _csv_rows_by_tag(wmc_csv, "weidmueller"),
        },
        "wago_csv": {
            "result": wago_csv_res,
            "path": wago_csv,
            "by_tag": _csv_rows_by_tag(wago_csv, "wago"),
        },
        "wago_xml": {
            "result": wago_xml_res,
            "path": wago_xml,
            "by_tag": _xml_items_by_tag(wago_xml, WAGO_NS),
        },
    }


def test_nema_terminal_and_accessory_vendor_article_parity_guard() -> None:
    """Every NEMA terminal/accessory mapped from a vendor-mapped IEC symbol has matching articles."""

    yaml_path = builtin_library_dir() / "terminal_vendor_articles.yaml"
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    vendor_articles = raw.get("vendor_articles") or {}
    assert isinstance(vendor_articles, dict)

    catalog = default_catalog()
    table = load_article_table(catalog)

    checked_pairs: list[tuple[str, str]] = []
    for entry in ENTRIES:
        nema_id = str(entry.get("nema") or "")
        iec_id = str(entry.get("iec") or "")
        if not (
            nema_id.startswith("nema.terminals.")
            or nema_id.startswith("nema.accessories.")
        ):
            continue
        if not (
            iec_id.startswith("iec.terminals.")
            or iec_id.startswith("iec.accessories.")
        ):
            continue
        if iec_id not in vendor_articles:
            continue

        checked_pairs.append((iec_id, nema_id))
        assert nema_id in vendor_articles, (
            f"{nema_id} is mapped from vendor-mapped {iec_id} in standard_map.py "
            "but is missing from libraries/builtin/terminal_vendor_articles.yaml"
        )
        for vendor in VENDORS:
            iec_raw = vendor_articles[iec_id].get(vendor)
            nema_raw = vendor_articles[nema_id].get(vendor)
            assert isinstance(iec_raw, dict) and iec_raw.get("article"), (
                f"{iec_id} missing {vendor} entry"
            )
            assert isinstance(nema_raw, dict) and nema_raw.get("article"), (
                f"{nema_id} missing {vendor} entry"
            )
            assert nema_raw == iec_raw, (
                f"{nema_id} {vendor} entry {nema_raw!r} differs from {iec_id} {iec_raw!r}"
            )

            iec_lookup = table.lookup(iec_id, vendor)
            nema_lookup = table.lookup(nema_id, vendor)
            assert nema_lookup == iec_lookup

            iec_mapped = map_article(catalog, None, vendor, library_id=iec_id, table=table)
            nema_mapped = map_article(catalog, None, vendor, library_id=nema_id, table=table)
            assert nema_mapped.mapped is True
            assert nema_mapped.source == "library.vendor_articles"
            assert nema_mapped.article == iec_mapped.article
            assert nema_mapped.designation == iec_mapped.designation

    assert set(checked_pairs) >= {
        ("iec.terminals.x_2p5", "nema.terminals.x_2p5"),
        ("iec.terminals.pe_4", "nema.terminals.pe"),
        ("iec.accessories.end_plate", "nema.accessories.end_plate"),
        ("iec.accessories.end_stop", "nema.accessories.end_stop"),
        ("iec.accessories.partition", "nema.accessories.partition"),
    }

    # Short unprefixed alias matches PE articles across all three vendors too.
    for vendor, expected_article in EXPECTED_PE_ARTICLES.items():
        short_lookup = table.lookup("terminals.pe", vendor)
        assert short_lookup is not None
        assert short_lookup["article"] == expected_article
        assert short_lookup["designation"] == EXPECTED_PE_DESIGNATIONS[vendor]

    # Parts catalog reuse of terminal_vendor_articles.yaml remains valid with no unknown symbols.
    parts = default_parts_catalog()
    assert parts.validate_against_symbols(catalog.devices) == []


@pytest.mark.confirm_generic_layout
def test_converted_nema_pe_exports_exact_vendor_articles_csv_and_xml(tmp_path: Path) -> None:
    """Converted DOL example panel emits vendor-specific PE articles (not WAGO fallback)."""

    nema_path = tmp_path / "dol_nema.pcad.yaml"
    Session.open(example_panel_path("01_dol_motor_starter")).convert_standard(
        "nema", out=nema_path
    )
    session = Session.open(nema_path)
    session.open_terminal_strip("TB2")

    pe_comp = session.project.sheet("power").component("TB2-PE")
    assert pe_comp.library_id == "nema.terminals.pe"
    assert pe_comp.properties.get("manufacturer") == "WAGO"
    assert pe_comp.properties.get("part_number") == "2004-1207"

    exported = _export_all_formats(session, tmp_path, "TB2", "converted")

    for key, payload in exported.items():
        res = payload["result"]
        assert res["unmapped"] == 0, f"{key}: unexpected warnings {res['warnings']}"
        assert res["warnings"] == []

    # Phoenix CSV & XML: exact UT 4-PE 3044128, never WAGO 2004-1207 or literal library id.
    phx_csv_row = exported["phoenix_csv"]["by_tag"]["TB2-PE"]
    assert phx_csv_row["Article"] == EXPECTED_PE_ARTICLES["phoenix"]
    phx_csv_text = exported["phoenix_csv"]["path"].read_text(encoding="utf-8")
    assert "2004-1207" not in phx_csv_text
    assert "nema.terminals.pe" not in phx_csv_text

    phx_xml_item = exported["phoenix_xml"]["by_tag"]["TB2-PE"]
    assert phx_xml_item["article"] == EXPECTED_PE_ARTICLES["phoenix"]
    assert phx_xml_item["designation"] == EXPECTED_PE_DESIGNATIONS["phoenix"]
    assert phx_xml_item["library_id"] == "nema.terminals.pe"
    assert phx_xml_item["mapped"] == "true"
    assert "2004-1207" not in exported["phoenix_xml"]["path"].read_text(encoding="utf-8")

    # Weidmueller CSV: exact WPE 4 1010100000, never WAGO 2004-1207 or literal library id.
    wmc_row = exported["weidmueller_csv"]["by_tag"]["TB2-PE"]
    assert wmc_row["article"] == EXPECTED_PE_ARTICLES["weidmueller"]
    wmc_text = exported["weidmueller_csv"]["path"].read_text(encoding="utf-8")
    assert "2004-1207" not in wmc_text
    assert "nema.terminals.pe" not in wmc_text
    with pytest.raises(ValueError, match="no published XML"):
        session.export_terminal_strip(
            tmp_path / "wmc_rejected.xml", "TB2", "weidmueller", file_format="xml"
        )

    # WAGO CSV & XML: exact 2004-1207.
    wago_csv_row = exported["wago_csv"]["by_tag"]["TB2-PE"]
    assert wago_csv_row["Article"] == EXPECTED_PE_ARTICLES["wago"]
    assert "nema.terminals.pe" not in exported["wago_csv"]["path"].read_text(encoding="utf-8")

    wago_xml_item = exported["wago_xml"]["by_tag"]["TB2-PE"]
    assert wago_xml_item["article"] == EXPECTED_PE_ARTICLES["wago"]
    assert wago_xml_item["library_id"] == "nema.terminals.pe"
    assert wago_xml_item["mapped"] == "true"

    # Regular terminals and NEMA end hardware also resolve cleanly across all three vendors.
    for vendor, csv_key in (
        ("phoenix", "phoenix_csv"),
        ("weidmueller", "weidmueller_csv"),
        ("wago", "wago_csv"),
    ):
        by_tag = exported[csv_key]["by_tag"]
        article_field = "article" if vendor == "weidmueller" else "Article"
        assert by_tag["TB2-1"][article_field] == EXPECTED_X2P5_ARTICLES[vendor]
        assert by_tag["TB2-2"][article_field] == EXPECTED_X2P5_ARTICLES[vendor]
        assert by_tag["TB2-3"][article_field] == EXPECTED_X2P5_ARTICLES[vendor]


@pytest.mark.confirm_generic_layout
def test_converted_generic_iec_pe_without_part_number_exports_all_vendors(tmp_path: Path) -> None:
    """Converted generic IEC PE terminal (no part_number) maps cleanly across all vendors."""

    iec = Session.create("Generic IEC strip")
    iec.set_title_block(standard="IEC")
    iec.place("iec.terminals.x_2p5", ref="X1-1", x=40.0, y=40.0, snap=False)
    iec.place("iec.terminals.pe_4", ref="X1-PE", x=40.0, y=80.0, snap=False)
    iec.open_terminal_strip("X1")

    nema_path = tmp_path / "generic_nema.pcad.yaml"
    iec.convert_standard("nema", out=nema_path)
    nema = Session.open(nema_path)
    strip_name = nema.list_terminal_strips()[0]["strip"]
    pe_ref = f"{strip_name}-PE"

    pe_rows = [
        r
        for r in export_rows(nema.project, nema.catalog, strip_name, vendor="phoenix")
        if r["tag"] == pe_ref
    ]
    assert len(pe_rows) == 1
    assert pe_rows[0]["library_id"] == "nema.terminals.pe"

    exported = _export_all_formats(nema, tmp_path, strip_name, "generic_converted")
    for key, payload in exported.items():
        assert payload["result"]["unmapped"] == 0, key

    assert exported["phoenix_csv"]["by_tag"][pe_ref]["Article"] == EXPECTED_PE_ARTICLES["phoenix"]
    assert exported["phoenix_xml"]["by_tag"][pe_ref]["article"] == EXPECTED_PE_ARTICLES["phoenix"]
    assert (
        exported["phoenix_xml"]["by_tag"][pe_ref]["designation"]
        == EXPECTED_PE_DESIGNATIONS["phoenix"]
    )
    assert (
        exported["weidmueller_csv"]["by_tag"][pe_ref]["article"]
        == EXPECTED_PE_ARTICLES["weidmueller"]
    )
    assert exported["wago_csv"]["by_tag"][pe_ref]["Article"] == EXPECTED_PE_ARTICLES["wago"]
    assert exported["wago_xml"]["by_tag"][pe_ref]["article"] == EXPECTED_PE_ARTICLES["wago"]
    assert exported["wago_xml"]["by_tag"][pe_ref]["designation"] == EXPECTED_PE_DESIGNATIONS["wago"]


@pytest.mark.confirm_generic_layout
def test_newly_added_nema_pe_exports_exact_vendor_articles_csv_and_xml(tmp_path: Path) -> None:
    """Newly placed and strip-added nema.terminals.pe blocks export exact articles via API, CLI, and Agent."""

    session = Session.create("Fresh NEMA strip")
    session.set_title_block(standard="NEMA/ANSI")
    session.place("nema.terminals.x_2p5", ref="TB1-1", x=40.0, y=40.0, snap=False)
    session.place("nema.terminals.pe", ref="TB1-PE", x=40.0, y=80.0, snap=False)
    session.open_terminal_strip("TB1")

    added_direct = session.add_terminal("TB1", library_id="nema.terminals.pe")
    assert added_direct["library_id"] == "nema.terminals.pe"
    assert added_direct["ref"] == "TB1-PE2"

    added_mapped = session.add_terminal("TB1", library_id="iec.terminals.pe_4")
    assert added_mapped["library_id"] == "nema.terminals.pe"
    assert added_mapped["ref"] == "TB1-PE3"

    partition = session.add_strip_accessory("TB1", "partition")
    assert partition["library_id"] == "nema.accessories.partition"
    part_ref = partition["ref"]

    exported = _export_all_formats(session, tmp_path, "TB1", "newly_added")
    for key, payload in exported.items():
        res = payload["result"]
        assert res["unmapped"] == 0, f"{key}: {res['warnings']}"
        assert res["warnings"] == []

    pe_refs = ("TB1-PE", "TB1-PE2", "TB1-PE3")
    for ref in pe_refs:
        assert exported["phoenix_csv"]["by_tag"][ref]["Article"] == EXPECTED_PE_ARTICLES["phoenix"]
        assert exported["phoenix_xml"]["by_tag"][ref]["article"] == EXPECTED_PE_ARTICLES["phoenix"]
        assert (
            exported["phoenix_xml"]["by_tag"][ref]["designation"]
            == EXPECTED_PE_DESIGNATIONS["phoenix"]
        )
        assert exported["phoenix_xml"]["by_tag"][ref]["mapped"] == "true"

        assert (
            exported["weidmueller_csv"]["by_tag"][ref]["article"]
            == EXPECTED_PE_ARTICLES["weidmueller"]
        )

        assert exported["wago_csv"]["by_tag"][ref]["Article"] == EXPECTED_PE_ARTICLES["wago"]
        assert exported["wago_xml"]["by_tag"][ref]["article"] == EXPECTED_PE_ARTICLES["wago"]
        assert (
            exported["wago_xml"]["by_tag"][ref]["designation"]
            == EXPECTED_PE_DESIGNATIONS["wago"]
        )
        assert exported["wago_xml"]["by_tag"][ref]["mapped"] == "true"

    # Literal internal library ID must never appear in CSV exports.
    for csv_key in ("phoenix_csv", "weidmueller_csv", "wago_csv"):
        assert "nema.terminals.pe" not in exported[csv_key]["path"].read_text(encoding="utf-8")

    # Verify NEMA partition, end stops, and end plates match expected vendor articles.
    assert (
        exported["phoenix_csv"]["by_tag"][part_ref]["Article"]
        == EXPECTED_ACCESSORY_ARTICLES["partition"]["phoenix"]
    )
    assert (
        exported["phoenix_xml"]["by_tag"][part_ref]["article"]
        == EXPECTED_ACCESSORY_ARTICLES["partition"]["phoenix"]
    )
    assert (
        exported["weidmueller_csv"]["by_tag"][part_ref]["article"]
        == EXPECTED_ACCESSORY_ARTICLES["partition"]["weidmueller"]
    )
    assert (
        exported["wago_csv"]["by_tag"][part_ref]["Article"]
        == EXPECTED_ACCESSORY_ARTICLES["partition"]["wago"]
    )
    assert (
        exported["wago_xml"]["by_tag"][part_ref]["article"]
        == EXPECTED_ACCESSORY_ARTICLES["partition"]["wago"]
    )

    # Verify saved project round-trips through CLI and Agent strip export surfaces.
    job_path = tmp_path / "nema_strip.pcad.yaml"
    session.save(job_path)

    runner = CliRunner()
    for vendor, suffix, expected_article in (
        ("phoenix", "cli_phx.csv", EXPECTED_PE_ARTICLES["phoenix"]),
        ("clipx", "cli_phx.xml", EXPECTED_PE_ARTICLES["phoenix"]),
        ("weidmueller", "cli_wmc.csv", EXPECTED_PE_ARTICLES["weidmueller"]),
        ("wago", "cli_wago.csv", EXPECTED_PE_ARTICLES["wago"]),
        ("wagoxml", "cli_wago.xml", EXPECTED_PE_ARTICLES["wago"]),
    ):
        dest = tmp_path / suffix
        ran = runner.invoke(
            app,
            [
                "electrical",
                "strip-export",
                str(job_path),
                "--strip",
                "TB1",
                "--vendor",
                vendor,
                "-o",
                str(dest),
            ],
        )
        assert ran.exit_code == 0, ran.output
        assert expected_article in dest.read_text(encoding="utf-8")

    agent = Agent()
    assert agent.handle({"id": 1, "op": "open", "path": str(job_path)})["ok"] is True
    for req_id, vendor, filename, expected_article in (
        (2, "phoenix", "ag_phx.csv", EXPECTED_PE_ARTICLES["phoenix"]),
        (3, "clipx", "ag_phx.xml", EXPECTED_PE_ARTICLES["phoenix"]),
        (4, "weidmueller", "ag_wmc.csv", EXPECTED_PE_ARTICLES["weidmueller"]),
        (5, "wago", "ag_wago.csv", EXPECTED_PE_ARTICLES["wago"]),
        (6, "wagoxml", "ag_wago.xml", EXPECTED_PE_ARTICLES["wago"]),
    ):
        dest = tmp_path / filename
        reply = agent.handle(
            {
                "id": req_id,
                "op": "export_terminal_strip",
                "path": str(dest),
                "strip": "TB1",
                "vendor": vendor,
            }
        )
        assert reply["ok"] is True
        assert reply["result"]["unmapped"] == 0
        assert expected_article in dest.read_text(encoding="utf-8")


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("override_vendor", "manufacturer", "custom_part"),
    [
        ("phoenix", "Phoenix Contact", "3044999"),
        ("weidmueller", "Weidmüller", "1010199999"),
        ("wago", "WAGO", "2004-9999"),
    ],
)
def test_manufacturer_part_number_override_applies_only_to_matching_vendor(
    tmp_path: Path,
    override_vendor: str,
    manufacturer: str,
    custom_part: str,
) -> None:
    """Explicit manufacturer + part_number overrides that vendor; others use exact library SKUs."""

    session = Session.create("Vendor part override")
    session.set_title_block(standard="NEMA/ANSI")
    session.place("nema.terminals.pe", ref="TB1-PE", x=40.0, y=40.0, snap=False)
    session.set_component_properties(
        "TB1-PE",
        {"manufacturer": manufacturer, "part_number": custom_part},
    )
    session.open_terminal_strip("TB1")

    exported = _export_all_formats(session, tmp_path, "TB1", f"mfr_{override_vendor}")
    for key, payload in exported.items():
        assert payload["result"]["unmapped"] == 0, key

    expected = {
        vendor: (custom_part if vendor == override_vendor else EXPECTED_PE_ARTICLES[vendor])
        for vendor in VENDORS
    }

    assert exported["phoenix_csv"]["by_tag"]["TB1-PE"]["Article"] == expected["phoenix"]
    assert exported["phoenix_xml"]["by_tag"]["TB1-PE"]["article"] == expected["phoenix"]
    assert exported["weidmueller_csv"]["by_tag"]["TB1-PE"]["article"] == expected["weidmueller"]
    assert exported["wago_csv"]["by_tag"]["TB1-PE"]["Article"] == expected["wago"]
    assert exported["wago_xml"]["by_tag"]["TB1-PE"]["article"] == expected["wago"]


@pytest.mark.confirm_generic_layout
def test_component_vendor_articles_override_precedence_csv_and_xml(tmp_path: Path) -> None:
    """properties.vendor_articles beats both manufacturer+part_number and builtin library entries."""

    session = Session.create("Override precedence")
    session.set_title_block(standard="NEMA/ANSI")
    session.place("nema.terminals.pe", ref="TB1-PE", x=40.0, y=40.0, snap=False)
    session.place("nema.terminals.pe", ref="TB1-PE2", x=40.0, y=80.0, snap=False)

    # Full per-vendor override beats a conflicting manufacturer+part_number.
    session.set_component_properties(
        "TB1-PE",
        {
            "manufacturer": "WAGO",
            "part_number": "2004-1207",
            "vendor_articles": {
                "phoenix": {"article": "3044888", "designation": "Custom PHX PE"},
                "weidmueller": "1010188888",
                "wago": {"article": "2004-8888", "designation": "Custom WAGO PE"},
            },
        },
    )
    # Partial override affects only Phoenix; Weidmueller and WAGO fall back to library defaults.
    session.set_component_properties(
        "TB1-PE2",
        {
            "vendor_articles": {
                "phoenix": "3044777",
            },
        },
    )
    session.open_terminal_strip("TB1")

    # Even if the panel layout sheet appears before the schematic sheet, schematic overrides win.
    panel_sheets = [sh for sh in session.project.sheets if sh.kind == "panel_layout"]
    other_sheets = [sh for sh in session.project.sheets if sh.kind != "panel_layout"]
    if panel_sheets:
        session.project.sheets = panel_sheets + other_sheets
        for comp in panel_sheets[0].components:
            if comp.id in {"TB1-PE", "TB1-PE2"}:
                comp.properties.pop("vendor_articles", None)

    exported = _export_all_formats(session, tmp_path, "TB1", "override_prec")
    for key, payload in exported.items():
        assert payload["result"]["unmapped"] == 0, key

    # TB1-PE: explicit vendor_articles win for all three vendors in CSV and XML.
    assert exported["phoenix_csv"]["by_tag"]["TB1-PE"]["Article"] == "3044888"
    assert exported["phoenix_xml"]["by_tag"]["TB1-PE"]["article"] == "3044888"
    assert exported["phoenix_xml"]["by_tag"]["TB1-PE"]["designation"] == "Custom PHX PE"
    assert exported["weidmueller_csv"]["by_tag"]["TB1-PE"]["article"] == "1010188888"
    assert exported["wago_csv"]["by_tag"]["TB1-PE"]["Article"] == "2004-8888"
    assert exported["wago_xml"]["by_tag"]["TB1-PE"]["article"] == "2004-8888"
    assert exported["wago_xml"]["by_tag"]["TB1-PE"]["designation"] == "Custom WAGO PE"

    # TB1-PE2: Phoenix uses explicit override; Weidmueller and WAGO use library defaults.
    assert exported["phoenix_csv"]["by_tag"]["TB1-PE2"]["Article"] == "3044777"
    assert exported["phoenix_xml"]["by_tag"]["TB1-PE2"]["article"] == "3044777"
    assert (
        exported["weidmueller_csv"]["by_tag"]["TB1-PE2"]["article"]
        == EXPECTED_PE_ARTICLES["weidmueller"]
    )
    assert exported["wago_csv"]["by_tag"]["TB1-PE2"]["Article"] == EXPECTED_PE_ARTICLES["wago"]
    assert exported["wago_xml"]["by_tag"]["TB1-PE2"]["article"] == EXPECTED_PE_ARTICLES["wago"]


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_all_example_panels_converted_nema_pe_zero_unmapped(spec, tmp_path: Path) -> None:
    """Every shipped example panel converted to NEMA exports PE terminals with zero warnings."""

    nema_path = tmp_path / f"{spec.id}_nema.pcad.yaml"
    Session.open(example_panel_path(spec.id)).convert_standard("nema", out=nema_path)
    session = Session.open(nema_path)

    exported = _export_all_formats(session, tmp_path, "TB2", spec.id)
    for key, payload in exported.items():
        assert payload["result"]["unmapped"] == 0, f"{spec.id} {key}: {payload['result']['warnings']}"

    assert exported["phoenix_csv"]["by_tag"]["TB2-PE"]["Article"] == EXPECTED_PE_ARTICLES["phoenix"]
    assert exported["phoenix_xml"]["by_tag"]["TB2-PE"]["article"] == EXPECTED_PE_ARTICLES["phoenix"]
    assert (
        exported["weidmueller_csv"]["by_tag"]["TB2-PE"]["article"]
        == EXPECTED_PE_ARTICLES["weidmueller"]
    )
    assert exported["wago_csv"]["by_tag"]["TB2-PE"]["Article"] == EXPECTED_PE_ARTICLES["wago"]
    assert exported["wago_xml"]["by_tag"]["TB2-PE"]["article"] == EXPECTED_PE_ARTICLES["wago"]


def _assert_tag_articles_all_formats(
    exported: dict[str, dict[str, object]],
    tag: str,
    expected_articles: dict[str, str],
    *,
    expected_designations: dict[str, str] | None = None,
    expected_library_id: str | None = None,
) -> None:
    assert exported["phoenix_csv"]["by_tag"][tag]["Article"] == expected_articles["phoenix"]
    assert exported["phoenix_xml"]["by_tag"][tag]["article"] == expected_articles["phoenix"]
    assert exported["phoenix_xml"]["by_tag"][tag]["mapped"] == "true"
    assert exported["weidmueller_csv"]["by_tag"][tag]["article"] == expected_articles["weidmueller"]
    assert exported["wago_csv"]["by_tag"][tag]["Article"] == expected_articles["wago"]
    assert exported["wago_xml"]["by_tag"][tag]["article"] == expected_articles["wago"]
    assert exported["wago_xml"]["by_tag"][tag]["mapped"] == "true"
    if expected_designations:
        assert (
            exported["phoenix_xml"]["by_tag"][tag]["designation"]
            == expected_designations["phoenix"]
        )
        assert exported["wago_xml"]["by_tag"][tag]["designation"] == expected_designations["wago"]
    if expected_library_id:
        assert exported["phoenix_xml"]["by_tag"][tag]["library_id"] == expected_library_id
        assert exported["wago_xml"]["by_tag"][tag]["library_id"] == expected_library_id


def _strip_accessory_tags_by_kind(session: Session, strip: str) -> dict[str, list[str]]:
    by_kind: dict[str, list[str]] = {"end_stop": [], "end_plate": [], "partition": []}
    for sheet in session.project.sheets:
        for comp in sheet.components:
            if str(comp.properties.get("strip") or "") != strip:
                continue
            kind = str(comp.properties.get("accessory") or "")
            if kind in by_kind and comp.id not in by_kind[kind]:
                by_kind[kind].append(comp.id)
    return by_kind


def _synthetic_vendor_entries(prefix: str) -> dict[str, dict[str, str]]:
    return {
        "phoenix": {"article": f"91{prefix}", "designation": f"SYN-PHX-{prefix}"},
        "wago": {"article": f"92-{prefix}", "designation": f"SYN-WAGO-{prefix}"},
        "weidmueller": {"article": f"93{prefix}000", "designation": f"SYN-WMC-{prefix}"},
    }


def _all_builtin_skus() -> set[str]:
    skus = set(EXPECTED_PE_ARTICLES.values()) | set(EXPECTED_X2P5_ARTICLES.values())
    for vendor_map in EXPECTED_ACCESSORY_ARTICLES.values():
        skus.update(vendor_map.values())
    return skus


@pytest.mark.confirm_generic_layout
@pytest.mark.parametrize(
    ("case_id", "standard", "strip", "lib_ids"),
    [
        (
            "nema",
            "NEMA/ANSI",
            "TB1",
            {
                "pe": "nema.terminals.pe",
                "x_2p5": "nema.terminals.x_2p5",
                "end_plate": "nema.accessories.end_plate",
                "end_stop": "nema.accessories.end_stop",
                "partition": "nema.accessories.partition",
            },
        ),
        (
            "iec",
            "IEC",
            "X1",
            {
                "pe": "iec.terminals.pe_4",
                "x_2p5": "iec.terminals.x_2p5",
                "end_plate": "iec.accessories.end_plate",
                "end_stop": "iec.accessories.end_stop",
                "partition": "iec.accessories.partition",
            },
        ),
    ],
    ids=("nema", "iec"),
)
def test_project_library_vendor_articles_override_builtin_all_formats(
    tmp_path: Path,
    case_id: str,
    standard: str,
    strip: str,
    lib_ids: dict[str, str],
) -> None:
    """Project library/terminal_vendor_articles.yaml beats built-in defaults on reopened projects."""

    proj_dir = tmp_path / f"project_{case_id}"
    proj_dir.mkdir(parents=True, exist_ok=True)
    job_path = proj_dir / f"{case_id}_panel.pcad.yaml"

    session = Session.create(f"Project Override {case_id.upper()}")
    session.set_title_block(standard=standard)
    session.place(lib_ids["x_2p5"], ref=f"{strip}-1", x=40.0, y=40.0, snap=False)
    session.place(lib_ids["pe"], ref=f"{strip}-PE", x=40.0, y=80.0, snap=False)
    session.place(lib_ids["x_2p5"], ref=f"{strip}-2", x=40.0, y=120.0, snap=False)
    session.place(lib_ids["pe"], ref=f"{strip}-PE2", x=40.0, y=160.0, snap=False)

    # Component manufacturer + part_number override: beats project library for Phoenix only.
    session.set_component_properties(
        f"{strip}-2",
        {"manufacturer": "Phoenix Contact", "part_number": "9900201"},
    )
    # Component vendor_articles override: beats component part_number and project library.
    comp_pe2_entries = {
        "phoenix": {"article": "9900301", "designation": "COMP-PHX-PE"},
        "wago": {"article": "9900-302", "designation": "COMP-WAGO-PE"},
        "weidmueller": {"article": "9900303000", "designation": "COMP-WMC-PE"},
    }
    session.set_component_properties(
        f"{strip}-PE2",
        {
            "manufacturer": "WAGO",
            "part_number": "2004-1207",
            "vendor_articles": comp_pe2_entries,
        },
    )

    session.open_terminal_strip(strip)
    partition = session.add_strip_accessory(strip, "partition")
    assert partition["library_id"] == lib_ids["partition"]
    session.save(job_path)

    custom_by_role = {
        "pe": _synthetic_vendor_entries("101"),
        "x_2p5": _synthetic_vendor_entries("102"),
        "end_plate": _synthetic_vendor_entries("103"),
        "end_stop": _synthetic_vendor_entries("104"),
        "partition": _synthetic_vendor_entries("105"),
    }
    override_payload = {
        "library": "vendor_articles",
        "version": "0.1",
        "vendor_articles": {
            lib_ids[role]: entries for role, entries in custom_by_role.items()
        },
    }
    lib_dir = proj_dir / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (lib_dir / "terminal_vendor_articles.yaml").write_text(
        yaml.safe_dump(override_payload, sort_keys=False),
        encoding="utf-8",
    )

    reopened = Session.open(job_path)
    acc_tags = _strip_accessory_tags_by_kind(reopened, strip)
    assert len(acc_tags["end_stop"]) == 2
    assert len(acc_tags["end_plate"]) == 2
    assert acc_tags["partition"] == [partition["ref"]]

    exported = _export_all_formats(reopened, tmp_path / f"out_{case_id}", strip, f"proj_{case_id}")
    for key, payload in exported.items():
        res = payload["result"]
        assert res["unmapped"] == 0, f"{case_id} {key}: {res['warnings']}"
        assert res["warnings"] == []

    def _articles(entries: dict[str, dict[str, str]]) -> dict[str, str]:
        return {vendor: rec["article"] for vendor, rec in entries.items()}

    def _designations(entries: dict[str, dict[str, str]]) -> dict[str, str]:
        return {vendor: rec["designation"] for vendor, rec in entries.items()}

    # All 5 library IDs use project library overrides across all 5 export formats.
    _assert_tag_articles_all_formats(
        exported,
        f"{strip}-1",
        _articles(custom_by_role["x_2p5"]),
        expected_designations=_designations(custom_by_role["x_2p5"]),
        expected_library_id=lib_ids["x_2p5"],
    )
    _assert_tag_articles_all_formats(
        exported,
        f"{strip}-PE",
        _articles(custom_by_role["pe"]),
        expected_designations=_designations(custom_by_role["pe"]),
        expected_library_id=lib_ids["pe"],
    )
    for role in ("end_stop", "end_plate", "partition"):
        for tag in acc_tags[role]:
            _assert_tag_articles_all_formats(
                exported,
                tag,
                _articles(custom_by_role[role]),
                expected_designations=_designations(custom_by_role[role]),
                expected_library_id=lib_ids[role],
            )

    # No overridden built-in default SKU should leak into any exported file.
    builtin_skus = _all_builtin_skus()
    for key, payload in exported.items():
        text = payload["path"].read_text(encoding="utf-8")
        for sku in builtin_skus:
            assert sku not in text, f"{case_id} {key} leaked built-in SKU {sku}"

    # Component manufacturer + part_number beats project library for Phoenix;
    # WAGO and Weidmueller still inherit project library overrides.
    x2_expected = dict(_articles(custom_by_role["x_2p5"]))
    x2_expected["phoenix"] = "9900201"
    _assert_tag_articles_all_formats(
        exported,
        f"{strip}-2",
        x2_expected,
        expected_library_id=lib_ids["x_2p5"],
    )

    # Component vendor_articles wins over both project library and part_number across all 5 formats.
    _assert_tag_articles_all_formats(
        exported,
        f"{strip}-PE2",
        _articles(comp_pe2_entries),
        expected_designations=_designations(comp_pe2_entries),
        expected_library_id=lib_ids["pe"],
    )


@pytest.mark.confirm_generic_layout
def test_project_library_unprefixed_aliases_override_builtin_without_weakening_exact_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unprefixed aliases in project library override built-ins while exact IDs beat aliases."""

    proj_dir = tmp_path / "project_aliases"
    proj_dir.mkdir(parents=True, exist_ok=True)
    lib_dir = proj_dir / "library"
    lib_dir.mkdir(parents=True, exist_ok=True)

    alias_by_role = {
        "x_2p5": _synthetic_vendor_entries("201"),
        "pe_nema": _synthetic_vendor_entries("202"),
        "pe_iec": _synthetic_vendor_entries("203"),
        "end_plate": _synthetic_vendor_entries("204"),
        "end_stop": _synthetic_vendor_entries("205"),
        "partition": _synthetic_vendor_entries("206"),
    }
    # Partial exact override on nema.terminals.x_2p5 for Phoenix only:
    # Phoenix must take the exact ID, while WAGO and Weidmueller use the project alias.
    exact_nema_x2p5_phx = {"article": "94201", "designation": "EXACT-NEMA-PHX-X"}
    # Omit Weidmueller from accessories.partition to verify unoverridden vendors fall back
    # to built-in defaults rather than becoming unmapped.
    partition_alias_partial = {
        "phoenix": alias_by_role["partition"]["phoenix"],
        "wago": alias_by_role["partition"]["wago"],
    }

    override_payload = {
        "library": "vendor_articles",
        "version": "0.1",
        "vendor_articles": {
            "terminals.x_2p5": alias_by_role["x_2p5"],
            "nema.terminals.x_2p5": {"phoenix": exact_nema_x2p5_phx},
            "terminals.pe": alias_by_role["pe_nema"],
            "terminals.pe_4": alias_by_role["pe_iec"],
            "accessories.end_plate": alias_by_role["end_plate"],
            "accessories.end_stop": alias_by_role["end_stop"],
            "accessories.partition": partition_alias_partial,
        },
    }
    (lib_dir / "terminal_vendor_articles.yaml").write_text(
        yaml.safe_dump(override_payload, sort_keys=False),
        encoding="utf-8",
    )

    # Save and reopen both a NEMA project and an IEC project sharing proj_dir/library.
    nema_job = proj_dir / "nema_alias.pcad.yaml"
    nema_src = Session.create("NEMA Alias Project")
    nema_src.set_title_block(standard="NEMA/ANSI")
    nema_src.place("nema.terminals.x_2p5", ref="TB1-1", x=40.0, y=40.0, snap=False)
    nema_src.place("nema.terminals.pe", ref="TB1-PE", x=40.0, y=80.0, snap=False)
    nema_src.open_terminal_strip("TB1")
    nema_part = nema_src.add_strip_accessory("TB1", "partition")
    nema_src.save(nema_job)

    iec_job = proj_dir / "iec_alias.pcad.yaml"
    iec_src = Session.create("IEC Alias Project")
    iec_src.set_title_block(standard="IEC")
    iec_src.place("iec.terminals.x_2p5", ref="X1-1", x=40.0, y=40.0, snap=False)
    iec_src.place("iec.terminals.pe_4", ref="X1-PE", x=40.0, y=80.0, snap=False)
    iec_src.open_terminal_strip("X1")
    iec_part = iec_src.add_strip_accessory("X1", "partition")
    iec_src.save(iec_job)

    nema_reopened = Session.open(nema_job)
    iec_reopened = Session.open(iec_job)

    nema_exported = _export_all_formats(nema_reopened, tmp_path / "alias_nema", "TB1", "alias_nema")
    iec_exported = _export_all_formats(iec_reopened, tmp_path / "alias_iec", "X1", "alias_iec")

    for label, exported in (("nema", nema_exported), ("iec", iec_exported)):
        for key, payload in exported.items():
            assert payload["result"]["unmapped"] == 0, f"{label} {key}: {payload['result']}"
            assert payload["result"]["warnings"] == []

    def _articles(entries: dict[str, dict[str, str]]) -> dict[str, str]:
        return {vendor: rec["article"] for vendor, rec in entries.items()}

    # NEMA: exact Phoenix override beats alias; WAGO and Weidmueller take project alias.
    nema_x_expected = dict(_articles(alias_by_role["x_2p5"]))
    nema_x_expected["phoenix"] = exact_nema_x2p5_phx["article"]
    _assert_tag_articles_all_formats(
        nema_exported,
        "TB1-1",
        nema_x_expected,
        expected_designations={
            "phoenix": exact_nema_x2p5_phx["designation"],
            "wago": alias_by_role["x_2p5"]["wago"]["designation"],
        },
        expected_library_id="nema.terminals.x_2p5",
    )
    _assert_tag_articles_all_formats(
        nema_exported,
        "TB1-PE",
        _articles(alias_by_role["pe_nema"]),
        expected_library_id="nema.terminals.pe",
    )
    nema_acc = _strip_accessory_tags_by_kind(nema_reopened, "TB1")
    for tag in nema_acc["end_stop"]:
        _assert_tag_articles_all_formats(nema_exported, tag, _articles(alias_by_role["end_stop"]))
    for tag in nema_acc["end_plate"]:
        _assert_tag_articles_all_formats(nema_exported, tag, _articles(alias_by_role["end_plate"]))
    _assert_tag_articles_all_formats(
        nema_exported,
        nema_part["ref"],
        {
            "phoenix": alias_by_role["partition"]["phoenix"]["article"],
            "wago": alias_by_role["partition"]["wago"]["article"],
            "weidmueller": EXPECTED_ACCESSORY_ARTICLES["partition"]["weidmueller"],
        },
    )

    # IEC: unprefixed aliases beat built-in iec.* entries across all 5 formats.
    _assert_tag_articles_all_formats(
        iec_exported,
        "X1-1",
        _articles(alias_by_role["x_2p5"]),
        expected_library_id="iec.terminals.x_2p5",
    )
    _assert_tag_articles_all_formats(
        iec_exported,
        "X1-PE",
        _articles(alias_by_role["pe_iec"]),
        expected_library_id="iec.terminals.pe_4",
    )
    iec_acc = _strip_accessory_tags_by_kind(iec_reopened, "X1")
    for tag in iec_acc["end_stop"]:
        _assert_tag_articles_all_formats(iec_exported, tag, _articles(alias_by_role["end_stop"]))
    for tag in iec_acc["end_plate"]:
        _assert_tag_articles_all_formats(iec_exported, tag, _articles(alias_by_role["end_plate"]))
    _assert_tag_articles_all_formats(
        iec_exported,
        iec_part["ref"],
        {
            "phoenix": alias_by_role["partition"]["phoenix"]["article"],
            "wago": alias_by_role["partition"]["wago"]["article"],
            "weidmueller": EXPECTED_ACCESSORY_ARTICLES["partition"]["weidmueller"],
        },
    )

    # Deterministic deduplication and precedence: project > user > built-in even when
    # catalog._loaded_files lists project before user and built-in, with duplicates.
    user_dir = tmp_path / "user_library"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "terminal_vendor_articles.yaml").write_text(
        yaml.safe_dump(
            {
                "library": "vendor_articles",
                "version": "0.1",
                "vendor_articles": {
                    "nema.terminals.pe": {
                        "phoenix": {"article": "9500001", "designation": "USER-PHX-PE"},
                    },
                    "iec.accessories.partition": {
                        "weidmueller": {"article": "9500002000", "designation": "USER-WMC-PART"},
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("panelcad.io.vendor_strip.mapping.user_library_dir", lambda: user_dir)

    cat = Catalog()
    cat._loaded_files = [
        lib_dir / "terminal_vendor_articles.yaml",
        lib_dir / "other.yaml",
        user_dir / "terminal_vendor_articles.yaml",
        builtin_library_dir() / "terminal_vendor_articles.yaml",
        builtin_library_dir() / "iec.yaml",
    ]
    table = load_article_table(cat)
    assert len(table.layers) == 3
    # Project alias beats user exact override for nema.terminals.pe.
    assert table.lookup("nema.terminals.pe", "phoenix") == alias_by_role["pe_nema"]["phoenix"]
    # User override beats built-in when project omits weidmueller on partition.
    assert table.lookup("iec.accessories.partition", "weidmueller") == {
        "article": "9500002000",
        "designation": "USER-WMC-PART",
    }
