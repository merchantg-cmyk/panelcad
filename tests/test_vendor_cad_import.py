"""Tests for verified_dimensions.json (schema 1.0) and vendor CAD ingestion pipeline.

Uses ONLY clearly marked synthetic test fixtures in tests/fixtures/synthetic_vendor_cad/.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panelcad import Session
from panelcad.cli.main import app
from panelcad.library.panel import effective_footprint, is_layout_ready
from panelcad.library.parts import default_parts_catalog
from panelcad.library.vendor_import import (
    _all_bbox,
    import_verified_catalog,
    load_overlay_into_catalog,
)

FIX_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_vendor_cad"
FIX_JSON = FIX_DIR / "verified_dimensions.json"
FIX_CAD = FIX_DIR / "vendor_cad"


def test_import_verified_catalog_dxf_svg_pdf_and_parametric(tmp_path: Path) -> None:
    overlay = tmp_path / "verified_parts.yaml"
    res = import_verified_catalog(FIX_JSON, cad_dir=FIX_CAD, out_overlay=overlay)

    assert res.schema_version == "1.0"
    assert res.total_parts == 21
    assert res.imported_cad == 3
    assert res.flagged_aspect_mismatch == 1
    assert res.missing_dimensions == 2
    assert res.partial_parts == 1
    assert overlay.is_file()

    by_pn = {e.part_number: e for e in res.entries}

    # DXF front elevation (sheet border, title block, dimensions, text dropped)
    mcb = by_pn["SYN-MCB-3P-20"]
    assert mcb.status == "imported_cad"
    assert mcb.footprint_source == "cad_dxf"
    assert mcb.cad_deviation_mm is not None and mcb.cad_deviation_mm <= 0.1
    assert mcb.primitive_count >= 10

    # SVG front elevation (nested transform, sheet border, titleblock group, text dropped)
    cnt = by_pn["SYN-CNT-3P-12"]
    assert cnt.status == "imported_cad"
    assert cnt.footprint_source == "cad_svg"
    assert cnt.cad_deviation_mm is not None and cnt.cad_deviation_mm <= 0.1
    assert cnt.primitive_count >= 10

    # Vector PDF front elevation (2x scale normalized down to 68 x 128, border/text dropped)
    vfd = by_pn["SYN-VFD-1HP"]
    assert vfd.status == "imported_cad"
    assert vfd.footprint_source == "cad_pdf"
    assert vfd.cad_deviation_mm is not None and vfd.cad_deviation_mm <= 0.1
    assert vfd.primitive_count >= 10

    # Bad aspect ratio DXF: never distorted, flagged, keeps verified size, parametric fallback
    bad = by_pn["SYN-PSU-BAD-ASP"]
    assert bad.status == "imported_parametric"
    assert bad.footprint_source == "parametric"
    assert any("cad_aspect_mismatch" in w for w in bad.warnings)
    assert bad.width_mm == 85.0 and bad.height_mm == 75.0

    # Unknown / partial dimensions stay null and never guessed
    unk = by_pn["SYN-UNKNOWN-01"]
    assert unk.status == "missing_dimensions"
    assert unk.width_mm is None and unk.height_mm is None
    part_missing = by_pn["SYN-PARTIAL-02"]
    assert part_missing.status == "missing_dimensions"
    assert part_missing.height_mm is None

    # Verify overlay loads cleanly into PartsCatalog and normalized CAD bboxes match W x H within 0.1 mm
    cat = load_overlay_into_catalog(overlay)
    for pn, want_w, want_h in (
        ("SYN-MCB-3P-20", 52.5, 111.0),
        ("SYN-CNT-3P-12", 45.0, 80.0),
        ("SYN-VFD-1HP", 68.0, 128.0),
    ):
        part = cat.get(pn)
        assert part.width_mm == want_w
        assert part.height_mm == want_h
        bbox = _all_bbox(part.footprint_draw)
        assert bbox is not None
        bw = bbox[2] - bbox[0]
        bh = bbox[3] - bbox[1]
        assert abs(bw - want_w) <= 0.1, f"{pn}: width {bw} vs {want_w}"
        assert abs(bh - want_h) <= 0.1, f"{pn}: height {bh} vs {want_h}"

    # Missing/partial parts must NOT appear with fabricated sizes
    assert "SYN-UNKNOWN-01" not in {p.catalog for p in cat.parts.values()}
    assert "SYN-PARTIAL-02" not in {p.catalog for p in cat.parts.values()}


def test_import_rejects_duplicate_manufacturer_part_number(tmp_path: Path) -> None:
    dup_json = tmp_path / "dup.json"
    base = json.loads(FIX_JSON.read_text(encoding="utf-8"))
    base["parts"] = [base["parts"][4], base["parts"][4]]
    dup_json.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate manufacturer"):
        import_verified_catalog(dup_json, out_overlay=tmp_path / "out.yaml")


def test_import_flags_inch_mm_disagreement(tmp_path: Path) -> None:
    bad_in = tmp_path / "bad_in.json"
    base = json.loads(FIX_JSON.read_text(encoding="utf-8"))
    entry = dict(base["parts"][4])
    entry["dimensions_in"] = {"width": 5.0, "height": 2.953, "depth": 3.937}
    base["parts"] = [entry]
    bad_in.write_text(json.dumps(base), encoding="utf-8")
    res = import_verified_catalog(bad_in, out_overlay=tmp_path / "out.yaml")
    assert any("disagrees with dimensions_mm.width" in w for w in res.entries[0].warnings)


def test_cli_parts_import_verified_json(tmp_path: Path) -> None:
    overlay = tmp_path / "overlay.yaml"
    report = tmp_path / "report.json"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "parts",
            "import-verified",
            str(FIX_JSON),
            "--cad-dir",
            str(FIX_CAD),
            "--out",
            str(overlay),
            "--report",
            str(report),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["ok"] is True
    assert data["imported_cad"] == 3
    assert data["flagged_aspect_mismatch"] == 1
    assert data["missing_dimensions"] == 2
    assert overlay.is_file()
    assert report.is_file()


def test_imported_overlay_feeds_session_and_renderer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    overlay_dir = tmp_path / "overlay"
    overlay_path = overlay_dir / "verified_parts.yaml"
    import_verified_catalog(FIX_JSON, cad_dir=FIX_CAD, out_overlay=overlay_path)
    monkeypatch.setenv("PANELCAD_LIBRARY_PATH", str(overlay_dir))

    parts = default_parts_catalog()
    assert parts.get("SYN-MCB-3P-20", "SynBreaker").footprint_source == "cad_dxf"
    assert parts.get("SYN-CNT-3P-12", "SynSwitch").footprint_source == "cad_svg"
    assert parts.get("SYN-VFD-1HP", "SynDrive").footprint_source == "cad_pdf"

    s = Session.create("CAD Demo")
    s.place("iec.breakers.mcb_3p_32a", ref="Q1", x=20, y=20)
    s.assign_part("Q1", "SYN-MCB-3P-20", manufacturer="SynBreaker")
    q1 = s.sheet().component("Q1")
    dev = s.catalog.get(q1.library_id)
    assert is_layout_ready(dev, q1)
    fp = effective_footprint(dev, q1)
    assert (fp.width_mm, fp.height_mm, fp.depth_mm) == (52.5, 111.0, 69.0)

    s.add_sheet("enclosure", kind="panel_layout")
    s.set_enclosure(width_mm=400, height_mm=400, depth_mm=200, sheet_id="enclosure")
    s.layout_from_schematic()
    svg = s.export_svg(tmp_path / "enc.svg", sheet_id="enclosure").read_text(encoding="utf-8")
    assert "Q1" in svg
    assert "SYN-MCB-3P-20" in svg
