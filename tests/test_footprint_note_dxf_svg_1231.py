"""Footprint wire notes keep DXF catalog captions and SVG/PDF import parity."""

from __future__ import annotations

from pathlib import Path

import ezdxf

from panelcad import Session
from panelcad.importer.pipeline import EmptyImport, ImportJob

ROOT = Path(__file__).resolve().parents[1]
EX_02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
DOL = ROOT / "examples" / "dol_starter.pcad.yaml"


def _dxf_texts(path: Path) -> list[str]:
    doc = ezdxf.readfile(str(path))
    return [e.dxf.text for e in doc.modelspace().query("TEXT") if e.dxf.layer == "TEXT"]


def test_resolved_wire_notes_keep_dxf_catalog_captions(tmp_path: Path) -> None:
    session = Session.open(EX_02)
    dxf = session.export_dxf(tmp_path / "02_enclosure.dxf", sheet_id="enclosure")
    texts = _dxf_texts(dxf)
    # Resolved colors lengthen the notes, but the catalog captions keep the
    # line breaks they had before colors were resolved.
    assert "3RT2027-1BB40" in texts
    assert "LH5946-48-" in texts
    assert "1489-M3C160" in texts
    assert "BX-DM1E-M-D" in texts
    assert "1 BK, 2 BK, 3 BK" in texts
    assert "201 BU, 200, 202 BU" in texts


def _imported(path: Path, workspace: Path) -> tuple[set[str], int]:
    job = ImportJob.start([path], workspace, backend="external")
    try:
        job.build()
    except EmptyImport:
        pass
    merged = job.ws.read_json("pages", "page_001", "merged.json") or {}
    tags = {str(item.get("tag") or "") for item in merged.get("devices") or [] if item.get("tag")}
    return tags, len(merged.get("wires") or [])


def test_color_only_wire_notes_keep_svg_pdf_import_parity(tmp_path: Path) -> None:
    session = Session.open(DOL)
    svg = tmp_path / "enclosure.svg"
    pdf = tmp_path / "enclosure.pdf"
    session.export_svg(svg, sheet_id="enclosure")
    session.export_pdf(pdf, sheet_id="enclosure")
    svg_tags, svg_wires = _imported(svg, tmp_path / "svg-enclosure")
    pdf_tags, pdf_wires = _imported(pdf, tmp_path / "pdf-enclosure")
    assert svg_tags == pdf_tags
    assert svg_wires == pdf_wires

    svg_text = svg.read_text(encoding="utf-8")
    # Color-only notes are still drawn, and the catalog text they sit beside stays.
    assert ">BK, BU<" in svg_text
    assert ">Thermal overload<" in svg_text
    assert ">Contactor AC-3<" in svg_text
