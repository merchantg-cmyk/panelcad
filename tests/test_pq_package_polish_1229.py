"""Regression tests for print-package polish: portrait title-block cell fitting,
network sheet header deduplication, and network node card subtitle fitting.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.models import Revision
from panelcad.render.network import NODE_W, draw_network_sheet, node_size
from panelcad.render.painter import Painter
from panelcad.render.pdf import sheet_to_pdf
from panelcad.render.svg import sheet_to_svg
from panelcad.render.titleblock import MARGIN, TITLE_H, _title_columns, draw_sheet_frame

ROOT = Path(__file__).resolve().parents[1]
EX_02 = ROOT / "examples" / "panels" / "02_vfd_plc_conveyor_panel.pcad.yaml"
EX_03 = ROOT / "examples" / "panels" / "03_booster_pump_control_panel.pcad.yaml"
EX_DOL = ROOT / "examples" / "dol_starter.pcad.yaml"


def _qt_app():
    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _norm_pdf_text(text: str) -> str:
    """Normalize PDF text so font ligatures (e.g. U+FB01) compare equal to plain text."""

    return unicodedata.normalize("NFKC", text)


def _has_ellipsis(text: str) -> bool:
    """Return True if raw or NFKC-normalized text contains an ellipsis."""

    return "…" in text or "..." in _norm_pdf_text(text)


def _pdf_spans_mm(pdf_path: Path, page_index: int = 0) -> list[dict[str, float | str]]:
    """Extract PDF text spans with bounding boxes in millimetres."""

    import pymupdf

    pt_to_mm = 25.4 / 72.0
    spans: list[dict[str, float | str]] = []
    with pymupdf.open(str(pdf_path)) as doc:
        page = doc[page_index]
        data = page.get_text("dict")
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = str(span.get("text") or "").strip()
                    if not text:
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    spans.append(
                        {
                            "text": text,
                            "x0": x0 * pt_to_mm,
                            "y0": y0 * pt_to_mm,
                            "x1": x1 * pt_to_mm,
                            "y1": y1 * pt_to_mm,
                            "size_mm": float(span.get("size") or 0.0) * pt_to_mm,
                        }
                    )
    return spans


class _RecordingPainter(Painter):
    def __init__(self) -> None:
        self.texts: list[tuple[float, float, str, float, str]] = []

    def set_stroke(self, color: str, width: float) -> None:
        return

    def set_fill(self, color: str | None) -> None:
        return

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        return

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        return

    def circle(self, x: float, y: float, r: float) -> None:
        return

    def polyline(self, points: list[tuple[float, float]]) -> None:
        return

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        align: str = "middle",
        rotate: float = 0,
    ) -> None:
        self.texts.append((x, y, str(text), float(size), align))


# ---------------------------------------------------------------------------
# Defect 1: Portrait title block DESCRIPTION & revision DESCRIPTION fitting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("project_path", "sheet_id", "expected_text", "column_kind"),
    [
        (
            EX_02,
            "enclosure",
            "480V VFD & 24VDC PLC backplate layout — verified catalog footprints (mm)",
            "center_desc",
        ),
        (
            EX_03,
            "enclosure",
            "Dual booster pump backplate layout — verified catalog footprints (mm)",
            "center_desc",
        ),
        (
            EX_DOL,
            "enclosure",
            "Motor starter control, power, and I/O sheets",
            "rev_desc",
        ),
    ],
)
def test_portrait_titleblock_descriptions_fit_without_ellipsis_or_border_clipping(
    tmp_path: Path,
    project_path: Path,
    sheet_id: str,
    expected_text: str,
    column_kind: str,
) -> None:
    """A3 portrait sheet and revision descriptions render whole and stay inside their cells."""

    _qt_app()
    session = Session.open(project_path)
    sheet = session.sheet(sheet_id)
    pw, ph = sheet.page.dimensions()
    assert pw < ph, "Expected portrait page"

    pdf_path = tmp_path / f"{project_path.stem}_{sheet_id}.pdf"
    sheet_to_pdf(sheet, session.catalog, pdf_path, project=session.project)
    spans = _pdf_spans_mm(pdf_path, 0)

    tb_top = ph - MARGIN - TITLE_H
    tb_spans = [sp for sp in spans if float(sp["y0"]) >= tb_top - 0.5]
    assert all(not _has_ellipsis(str(sp["text"])) for sp in tb_spans), [
        sp["text"] for sp in tb_spans if _has_ellipsis(str(sp["text"]))
    ]

    norm_expected = _norm_pdf_text(expected_text)
    matches = [sp for sp in tb_spans if _norm_pdf_text(str(sp["text"])) == norm_expected]
    assert len(matches) == 1, (
        f"Missing full text {expected_text!r} in {[_norm_pdf_text(str(sp['text'])) for sp in tb_spans]}"
    )
    sp = matches[0]

    inner_w = pw - 2 * MARGIN
    company_w, center_w, meta_w = _title_columns(inner_w)
    if column_kind == "center_desc":
        cell_left = MARGIN + company_w
        cell_right = cell_left + center_w
    else:
        cols = [("REV", 16.0), ("DATE", 28.0), ("DESCRIPTION", 0.0), ("DRAWN", 26.0), ("CHK", 22.0), ("APP", 22.0)]
        fixed = sum(w for _, w in cols)
        min_desc = max(44.0, meta_w * 0.42)
        desc_w = min(meta_w * 0.48, min_desc) if meta_w - fixed < min_desc else meta_w - fixed
        scale = max(0.0, (meta_w - desc_w) / fixed) if meta_w - fixed < min_desc else 1.0
        rev_w = 16.0 * scale
        date_w = 28.0 * scale
        cell_left = MARGIN + company_w + center_w + rev_w + date_w
        cell_right = cell_left + desc_w

    assert float(sp["x0"]) >= cell_left + 0.5, f"Left clip: {sp} vs cell [{cell_left}, {cell_right}]"
    assert float(sp["x1"]) <= cell_right - 0.5, f"Right clip: {sp} vs cell [{cell_left}, {cell_right}]"


def test_portrait_titleblock_very_long_description_and_revision_wrap_cleanly(tmp_path: Path) -> None:
    """Extra-long portrait DESCRIPTION and revision notes wrap onto 2 clean lines inside cells."""

    _qt_app()
    s = Session.create("Control Panel Assembly")
    sheet = s.sheet()
    sheet.page.size = "A3"
    sheet.page.orientation = "portrait"
    long_desc = (
        "Three-phase 480VAC motor control backplate layout with DIN rails, "
        "wire ducts, power distribution, and PLC telemetry modules"
    )
    long_rev = "Added redundant safety relay circuit, surge protection, and updated terminal wiring"
    sheet.description = long_desc
    s.project.title_block.revisions = [
        Revision(rev="B", date="2026-12-29", description=long_rev, drawn="ENG"),
    ]

    pdf_path = tmp_path / "long_portrait_tb.pdf"
    sheet_to_pdf(sheet, s.catalog, pdf_path, project=s.project)
    spans = _pdf_spans_mm(pdf_path, 0)

    pw, ph = sheet.page.dimensions()
    tb_top = ph - MARGIN - TITLE_H
    tb_spans = [sp for sp in spans if float(sp["y0"]) >= tb_top - 0.5]
    assert all(not _has_ellipsis(str(sp["text"])) for sp in tb_spans), [
        sp["text"] for sp in tb_spans if _has_ellipsis(str(sp["text"]))
    ]

    inner_w = pw - 2 * MARGIN
    company_w, center_w, meta_w = _title_columns(inner_w)
    center_left = MARGIN + company_w
    center_right = center_left + center_w
    row_h = TITLE_H / 5.0
    desc_top = tb_top + 2 * row_h
    desc_bot = desc_top + row_h

    desc_spans = [
        sp
        for sp in tb_spans
        if center_left <= float(sp["x0"]) <= center_right
        and desc_top <= float(sp["y0"]) <= desc_bot
        and _norm_pdf_text(str(sp["text"])) != _norm_pdf_text("DESCRIPTION")
    ]
    assert len(desc_spans) == 2, f"Expected 2 wrapped lines for long DESCRIPTION, got {desc_spans}"
    joined_desc = " ".join(
        _norm_pdf_text(str(sp["text"])) for sp in sorted(desc_spans, key=lambda x: float(x["y0"]))
    )
    assert joined_desc == _norm_pdf_text(long_desc)
    desc_label = next(
        sp
        for sp in tb_spans
        if _norm_pdf_text(str(sp["text"])) == _norm_pdf_text("DESCRIPTION")
        and center_left <= float(sp["x0"]) <= center_right
    )
    for sp in desc_spans:
        assert float(sp["x0"]) >= center_left + 0.5
        assert float(sp["x1"]) <= center_right - 0.5
        assert float(sp["y0"]) >= float(desc_label["y1"]) - 0.1
        assert float(sp["y1"]) <= desc_bot - 0.2

    # Revision DESCRIPTION cell spans row 1 of the revision table (h = 6.0 mm).
    cols = [("REV", 16.0), ("DATE", 28.0), ("DESCRIPTION", 0.0), ("DRAWN", 26.0), ("CHK", 22.0), ("APP", 22.0)]
    fixed = sum(w for _, w in cols)
    min_desc = max(44.0, meta_w * 0.42)
    rev_desc_w = min(meta_w * 0.48, min_desc)
    scale = (meta_w - rev_desc_w) / fixed
    rev_left = MARGIN + company_w + center_w + 16.0 * scale + 28.0 * scale
    rev_right = rev_left + rev_desc_w
    rev_row_top = tb_top + 6.0
    rev_row_bot = tb_top + 12.0

    rev_spans = [
        sp
        for sp in tb_spans
        if rev_left - 0.5 <= float(sp["x0"])
        and float(sp["x1"]) <= rev_right + 0.5
        and rev_row_top <= float(sp["y0"]) <= rev_row_bot
    ]
    assert len(rev_spans) == 2, f"Expected 2 wrapped lines for long revision note, got {rev_spans}"
    joined_rev = " ".join(
        _norm_pdf_text(str(sp["text"])) for sp in sorted(rev_spans, key=lambda x: float(x["y0"]))
    )
    assert joined_rev == _norm_pdf_text(long_rev)
    for sp in rev_spans:
        assert float(sp["x0"]) >= rev_left + 0.5
        assert float(sp["x1"]) <= rev_right - 0.5
        assert float(sp["y0"]) >= rev_row_top + 0.2
        assert float(sp["y1"]) <= rev_row_bot - 0.2

    # DXF export also keeps TITLEBLOCK labels and wrapped lines non-overlapping.
    import ezdxf

    dxf_path = tmp_path / "long_portrait_tb.dxf"
    s.export_dxf(dxf_path)
    doc = ezdxf.readfile(dxf_path)
    stacked = []
    for entity in doc.modelspace().query("TEXT"):
        if entity.dxf.layer != "TITLEBLOCK":
            continue
        if int(getattr(entity.dxf, "halign", 0) or 0) != 0:
            continue
        x = float(entity.dxf.insert[0])
        y = float(entity.dxf.insert[1])
        h = float(entity.dxf.height)
        w = len(entity.dxf.text) * h * 0.62
        stacked.append((x, y, w, h, entity.dxf.text))
    for i, (ax, ay, aw, ah, at) in enumerate(stacked):
        for bx, by, bw, bh, bt in stacked[i + 1 :]:
            if abs(ax - bx) > 8.0:
                continue
            assert not (ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by), (
                f"DXF titleblock overlap: {at!r} vs {bt!r}"
            )


def test_titleblock_extreme_description_never_crosses_cell_border(tmp_path: Path) -> None:
    """Even an extreme 260-char description stays strictly inside its cell borders."""

    _qt_app()
    s = Session.create("Overflow Guard")
    sheet = s.sheet()
    sheet.page.size = "A4"
    sheet.page.orientation = "portrait"
    sheet.description = " ".join(f"WIDESUBSYSTEMMODULE{i:02d}" for i in range(1, 14))

    pdf_path = tmp_path / "extreme_a4_tb.pdf"
    sheet_to_pdf(sheet, s.catalog, pdf_path, project=s.project)
    spans = _pdf_spans_mm(pdf_path, 0)

    pw, ph = sheet.page.dimensions()
    tb_top = ph - MARGIN - TITLE_H
    inner_w = pw - 2 * MARGIN
    company_w, center_w, _meta_w = _title_columns(inner_w)
    center_left = MARGIN + company_w
    center_right = center_left + center_w
    row_h = TITLE_H / 5.0
    desc_top = tb_top + 2 * row_h
    desc_bot = desc_top + row_h

    desc_spans = [
        sp
        for sp in spans
        if center_left - 1.0 <= float(sp["x0"]) <= center_right + 1.0
        and desc_top <= float(sp["y0"]) <= desc_bot
        and _norm_pdf_text(str(sp["text"])) != _norm_pdf_text("DESCRIPTION")
    ]
    assert desc_spans
    for sp in desc_spans:
        assert float(sp["x0"]) >= center_left + 0.5, sp
        assert float(sp["x1"]) <= center_right - 0.5, sp


# ---------------------------------------------------------------------------
# Defect 2: Network sheet header deduplication ("Modbus RTU · Modbus RTU")
# ---------------------------------------------------------------------------


def test_dol_serial_network_header_deduplicates_matching_name_and_protocol(tmp_path: Path) -> None:
    """When network name and protocol match, the sheet heading prints once instead of twice."""

    _qt_app()
    session = Session.open(EX_DOL)
    serial_sheet = session.sheet("serial")
    eth_sheet = session.sheet("ethernet")

    serial_svg = sheet_to_svg(serial_sheet, session.catalog, session.project)
    assert "Modbus RTU" in serial_svg
    assert "Modbus RTU  ·  Modbus RTU" not in serial_svg
    assert "Modbus RTU · Modbus RTU" not in serial_svg

    serial_pdf = tmp_path / "dol_serial.pdf"
    sheet_to_pdf(serial_sheet, session.catalog, serial_pdf, project=session.project)
    header_spans = [sp for sp in _pdf_spans_mm(serial_pdf, 0) if float(sp["y0"]) < 30.0]
    header_texts = [_norm_pdf_text(str(sp["text"])) for sp in header_spans]
    assert _norm_pdf_text("Modbus RTU") in header_texts, header_texts
    assert not any("·" in t for t in header_texts), header_texts

    # Distinct name and protocol still render together with the middle dot separator.
    eth_svg = sheet_to_svg(eth_sheet, session.catalog, session.project)
    assert "Plant LAN  ·  Modbus TCP" in eth_svg


@pytest.mark.parametrize(
    ("net_name", "sheet_title", "protocol", "expected"),
    [
        ("modbus rtu", "RS-485", "Modbus RTU", "modbus rtu"),
        ("  Modbus RTU  ", "RS-485", "Modbus RTU", "Modbus RTU"),
        ("", "PROFINET", "profinet", "PROFINET"),
        ("", "", "EtherNet/IP", "EtherNet/IP"),
        ("Plant LAN", "Ethernet", "Modbus TCP", "Plant LAN  ·  Modbus TCP"),
        ("Fieldbus", "RS-485", "", "Fieldbus"),
    ],
)
def test_network_sheet_header_variants(
    net_name: str, sheet_title: str, protocol: str, expected: str
) -> None:
    """Header deduplication handles case differences, whitespace, title fallback, and blank fields."""

    s = Session.create("Net Header")
    s.add_sheet("net", title=sheet_title or "net", kind="network")
    s.set_network(name=net_name, medium="serial", protocol=protocol)
    sheet = s.sheet("net")
    sheet.title = sheet_title

    rec = _RecordingPainter()
    draw_network_sheet(rec, sheet, s.catalog, project=s.project)
    headers = [txt for x, y, txt, size, _align in rec.texts if x == 20 and y == 22 and size == 4.0]
    assert headers == [expected]


# ---------------------------------------------------------------------------
# Defect 3: Network node card subtitle fitting to actual card width
# ---------------------------------------------------------------------------


def test_dol_network_node_subtitles_render_full_names_inside_cards(tmp_path: Path) -> None:
    """Network card subtitles use available card width instead of a fixed 18-char cutoff."""

    _qt_app()
    session = Session.open(EX_DOL)

    expected_by_sheet = {
        "ethernet": {
            "A1": "Compact PLC 16DI / 16DO",
            "P1": "HMI 7 inch",
            "A2": "CLICK PLUS CPU Ethernet",
        },
        "serial": {
            "A2": "CLICK PLUS CPU Ethernet",
            "U1": "DURApulse GS20 0.5 hp 230V",
        },
    }

    for sheet_id, expected_subs in expected_by_sheet.items():
        sheet = session.sheet(sheet_id)
        svg = sheet_to_svg(sheet, session.catalog, session.project)
        for sub in expected_subs.values():
            assert sub in svg, f"{sheet_id}: missing full subtitle {sub!r}"

        pdf_path = tmp_path / f"dol_{sheet_id}.pdf"
        sheet_to_pdf(sheet, session.catalog, pdf_path, project=session.project)
        spans = _pdf_spans_mm(pdf_path, 0)

        for comp in sheet.components:
            expected_sub = expected_subs[comp.id]
            w = NODE_W * comp.visual_scale()
            card_left = comp.x
            card_right = comp.x + w
            norm_expected_sub = _norm_pdf_text(expected_sub)
            hits = [
                sp
                for sp in spans
                if _norm_pdf_text(str(sp["text"])) == norm_expected_sub
                and card_left <= float(sp["x0"])
                and float(sp["x1"]) <= card_right
            ]
            assert len(hits) == 1, f"{sheet_id}/{comp.id}: expected {expected_sub!r} inside [{card_left}, {card_right}]"
            sp = hits[0]
            assert float(sp["x0"]) >= card_left + 3.0, sp
            assert float(sp["x1"]) <= card_right - 3.0, sp
            assert not _has_ellipsis(str(sp["text"]))


def test_network_node_extreme_subtitle_stays_inside_card_and_clears_ports(tmp_path: Path) -> None:
    """A very long network node subtitle shrinks/ellipsizes cleanly inside the card bounds."""

    _qt_app()
    s = Session.create("Long Net Node")
    s.add_sheet("net", title="LAN", kind="network")
    s.set_network(name="LAN", medium="ethernet", protocol="Modbus TCP")
    comp = s.place("adc.click.c2_03cpu", ref="A2", x=40.0, y=40.0, snap=False)
    comp.properties["tag"] = (
        "Programmable Logic Controller High-Density Modular Ethernet Gateway Assembly Rev 4"
    )
    sheet = s.sheet("net")

    pdf_path = tmp_path / "long_net_node.pdf"
    sheet_to_pdf(sheet, s.catalog, pdf_path, project=s.project)
    spans = _pdf_spans_mm(pdf_path, 0)

    w, h = node_size(4)
    card_left = comp.x
    card_right = comp.x + w
    subtitle_spans = [
        sp
        for sp in spans
        if comp.y + 12.0 <= float(sp["y0"]) <= comp.y + 18.0
        and card_left - 5.0 <= float(sp["x0"]) <= card_right + 5.0
    ]
    assert len(subtitle_spans) == 1, subtitle_spans
    sp = subtitle_spans[0]
    assert float(sp["x0"]) >= card_left + 2.0, f"Subtitle crossed left card edge: {sp}"
    assert float(sp["x1"]) <= card_right - 2.0, f"Subtitle crossed right card edge: {sp}"


def test_titleblock_draw_sheet_frame_headless_no_crash() -> None:
    """Title block fitting works cleanly via RecordingPainter without relying on QtPainter."""

    s = Session.create("Headless Frame")
    sheet = s.sheet()
    sheet.page.size = "A3"
    sheet.page.orientation = "portrait"
    sheet.description = "480V VFD & 24VDC PLC backplate layout — verified catalog footprints (mm)"
    s.project.title_block.revisions = [
        Revision(rev="A", date="2026-12-29", description="Motor starter control, power, and I/O sheets", drawn="ENG")
    ]
    rec = _RecordingPainter()
    draw_sheet_frame(rec, s.project, sheet, sheet_index=0, sheet_count=1, catalog=s.catalog)
    texts = [t[2] for t in rec.texts]
    assert sheet.description in texts
    assert "Motor starter control, power, and I/O sheets" in texts
    assert all(not _has_ellipsis(t) for t in texts)


def test_pdf_text_normalization_handles_ligatures_without_hiding_ellipses() -> None:
    """NFKC normalization matches PDF font ligatures while preserving strict truncation checks."""

    expected = "480V VFD & 24VDC PLC backplate layout — verified catalog footprints (mm)"
    ligated = "480V VFD & 24VDC PLC backplate layout — veri\ufb01ed catalog footprints (mm)"
    truncated_unicode = "480V VFD & 24VDC PLC backplate layout — veri\ufb01ed catalog footprin\u2026"
    truncated_ascii = "480V VFD & 24VDC PLC backplate layout — veri\ufb01ed catalog footprin..."

    assert _norm_pdf_text(ligated) == _norm_pdf_text(expected)
    assert _norm_pdf_text("o\ufb00line pro\ufb01le \ufb02ow o\ufb03ce ba\ufb04e") == "offline profile flow office baffle"
    assert not _has_ellipsis(ligated)
    assert _has_ellipsis(truncated_unicode)
    assert _has_ellipsis(truncated_ascii)
    assert _norm_pdf_text(truncated_unicode) != _norm_pdf_text(expected)
