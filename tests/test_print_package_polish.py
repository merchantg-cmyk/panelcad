"""Focused unit and render tests for print-package and parsing polish items."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelcad import Session
from panelcad.core.enclosure import parse_watts_value
from panelcad.core.ink import PIN_DOT_R, symbol_ink_box, text_box
from panelcad.core.models import Revision
from panelcad.core.thermal import _parse_setting_float, compute_heat_load, settings_from
from panelcad.render.contents import (
    _estimate_cover_text_w,
    _fit_cover_title,
    _latest_cover_revision,
)
from panelcad.render.label_avoid import clear_resolved_labels, covered_labels, resolve_labels
from panelcad.render.painter import Painter
from panelcad.render.pdf import sheet_to_pdf
from panelcad.render.print_package import (
    MARGIN_X,
    MARGIN_Y,
    PackagePage,
    _fit_package_cover_title,
    _paint_cover,
    extract_pdf_text,
)
from panelcad.render.sheet_labels import (
    pin_caption_boxes,
    sheet_conductor_boxes,
    sheet_terminal_dots,
)
from panelcad.render.svg import sheet_to_svg
from panelcad.render.wire_labels import boxes_overlap


def _qt_app():
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])


def _pdf_text_spans_mm(pdf_path: Path, page_index: int = 0) -> list[dict[str, float | str]]:
    """Extract text spans with bounding boxes in millimetres from a PDF page."""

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
    """Minimal Painter recording drawn text calls and rectangle tops."""

    def __init__(self) -> None:
        self.texts: list[tuple[float, float, str, float, str]] = []
        self.rects: list[tuple[float, float, float, float]] = []

    def set_stroke(self, color: str, width: float) -> None:
        return

    def set_fill(self, color: str | None) -> None:
        return

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        self.rects.append((x, y, w, h))

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        return

    def circle(self, x: float, y: float, r: float) -> None:
        return

    def polyline(self, points: list[tuple[float, float]]) -> None:
        return

    def text(self, x: float, y: float, text: str, size: float, align: str = "middle", rotate: float = 0) -> None:
        self.texts.append((x, y, str(text), float(size), align))


# ---------------------------------------------------------------------------
# 1. Print-package front cover page (_paint_cover)
# ---------------------------------------------------------------------------


def test_print_package_cover_short_title_renders_at_exact_legacy_positions():
    """Short project titles stay single-line at 8.0 mm with unchanged description and table Y."""

    _qt_app()
    s = Session.create("Motor Control Panel")
    s.set_title_block(drawing_number="E-101", standard="NEMA/ANSI", rev="A", date="2026-01-15")
    page = PackagePage("cover", "Cover", 215.9, 279.4)
    rec = _RecordingPainter()

    _paint_cover(rec, s.project, page, 0, 1, Path.cwd())

    x = MARGIN_X + 6.0
    y = MARGIN_Y + 10.0
    title_hits = [t for t in rec.texts if t[2] == "Motor Control Panel"]
    assert len(title_hits) == 1
    assert title_hits[0] == (x, y + 78.0, "Motor Control Panel", 8.0, "start")

    desc_hits = [t for t in rec.texts if "control-panel drawing set" in t[2]]
    assert len(desc_hits) == 1
    assert desc_hits[0][1] == pytest.approx(y + 90.0)

    customer_hits = [t for t in rec.texts if t[2] == "CUSTOMER"]
    assert len(customer_hits) == 1
    assert customer_hits[0][1] == pytest.approx(y + 108.0 + 3.4)


def test_print_package_cover_long_title_wraps_inside_frame_and_uses_latest_revision(tmp_path: Path):
    """Long titles wrap inside the letter frame without overlapping, and latest revision displays."""

    _qt_app()
    long_title = (
        "Automated Multi-Zone Industrial Pump Station Variable Frequency Drive "
        "Motor Control Center and Telemetry Integration Panel Assembly"
    )
    assert len(long_title) > 100

    s = Session.create(long_title)
    s.set_title_block(
        drawing_number="E-4800-MCC",
        standard="NEMA/ANSI",
    )
    # Chronological oldest-first list: latest revision must be C / 2026-12-24.
    s.project.title_block.revisions = [
        Revision(rev="A", date="2026-01-15", description="Preliminary issue"),
        Revision(rev="B", date="2026-06-10", description="Issued for review"),
        Revision(rev="C", date="2026-12-24", description="Issued for construction"),
    ]

    max_title_w = 215.9 - 2 * (MARGIN_X + 6.0)
    lines, title_size = _fit_package_cover_title(long_title, max_title_w)
    assert len(lines) >= 2
    assert " ".join(lines) == long_title
    assert title_size < 8.0

    pdf = tmp_path / "cover_long_title.pdf"
    s.print_package(pdf, paper="letter", sections=["cover"])

    text = extract_pdf_text(pdf, 0)
    assert "PRINT PACKAGE" in text
    assert "2026-12-24" in text
    assert "2026-01-15" not in text

    spans = _pdf_text_spans_mm(pdf, 0)
    frame_left = MARGIN_X / 2.0
    frame_right = 215.9 - MARGIN_X / 2.0

    # Locate rendered title lines, description, CUSTOMER table header, and REVISION/DATE values.
    title_spans = [
        sp for sp in spans if any(word in str(sp["text"]) for word in ("Automated", "Variable", "Telemetry", "Assembly"))
    ]
    assert len(title_spans) >= 2
    for sp in title_spans:
        assert float(sp["x0"]) >= frame_left + 1.0
        assert float(sp["x1"]) <= frame_right - 1.0, f"Title clipped right frame: {sp}"

    distinct_title_rows = {round(float(sp["y0"]), 1) for sp in title_spans}
    assert len(distinct_title_rows) >= 2
    title_bottom = max(float(sp["y1"]) for sp in title_spans)

    desc_spans = [sp for sp in spans if "control-panel drawing set" in str(sp["text"])]
    assert desc_spans
    desc_top = min(float(sp["y0"]) for sp in desc_spans)
    desc_bottom = max(float(sp["y1"]) for sp in desc_spans)
    assert desc_top > title_bottom + 1.0, "Description overlaps wrapped title"

    customer_span = next(sp for sp in spans if sp["text"] == "CUSTOMER")
    assert float(customer_span["y0"]) > desc_bottom + 2.0, "Field table overlaps description"

    version_span = next(sp for sp in spans if str(sp["text"]).startswith("PanelCAD "))
    sheets_span = next(sp for sp in spans if sp["text"] == "SHEETS")
    assert float(version_span["y0"]) > float(sheets_span["y1"]) + 4.0

    # Verify REVISION cell value is C (not A) and DATE cell value is 2026-12-24.
    rev_label = next(sp for sp in spans if sp["text"] == "REVISION")
    rev_value_spans = [
        sp
        for sp in spans
        if abs(float(sp["x0"]) - float(rev_label["x0"])) < 4.0
        and float(rev_label["y1"]) <= float(sp["y0"]) <= float(rev_label["y1"]) + 10.0
    ]
    assert any(sp["text"] == "C" for sp in rev_value_spans), rev_value_spans

    date_label = next(sp for sp in spans if sp["text"] == "DATE")
    date_value_spans = [
        sp
        for sp in spans
        if abs(float(sp["x0"]) - float(date_label["x0"])) < 4.0
        and float(date_label["y1"]) <= float(sp["y0"]) <= float(date_label["y1"]) + 10.0
    ]
    assert any(sp["text"] == "2026-12-24" for sp in date_value_spans), date_value_spans

    # Newest-first order also yields C / 2026-12-24.
    s.project.title_block.revisions = list(reversed(s.project.title_block.revisions))
    pdf_rev = tmp_path / "cover_long_title_reversed.pdf"
    s.print_package(pdf_rev, paper="letter", sections=["cover"])
    rev_text = extract_pdf_text(pdf_rev, 0)
    assert "2026-12-24" in rev_text
    assert "2026-01-15" not in rev_text


# ---------------------------------------------------------------------------
# 2. Cover sheet minor polish (src/panelcad/render/contents.py)
# ---------------------------------------------------------------------------


def test_fit_cover_title_appends_ellipsis_only_when_truncated(tmp_path: Path):
    """_fit_cover_title adds '...' only when the 4-line fallback actually drops words."""

    _qt_app()
    # Fits cleanly without dropping words -> no ellipsis.
    medium_title = (
        "Automated Multi-Zone Industrial Pump Station Variable Frequency Drive "
        "Motor Control Center and Telemetry Integration Assembly"
    )
    med_lines, med_size = _fit_cover_title(medium_title, 366.0)
    assert not med_lines[-1].endswith("...")
    assert " ".join(med_lines) == medium_title
    assert all(_estimate_cover_text_w(line, med_size) <= 366.0 + 1e-6 for line in med_lines)

    # Fits in exactly 4 lines at 3.0 mm on a 170 mm budget with zero dropped words -> no ellipsis.
    four_line_title = " ".join(f"Segment{i:02d}" for i in range(1, 31))
    four_lines, four_size = _fit_cover_title(four_line_title, 170.0)
    assert len(four_lines) == 4
    assert four_size == pytest.approx(3.0)
    assert not four_lines[-1].endswith("...")
    assert " ".join(four_lines) == four_line_title

    # Extreme title (>400 chars on a 170 mm budget, and >900 chars on 366 mm) drops words -> ellipsis.
    extreme_450 = " ".join(
        f"Industrial Control Assembly Subsystem Module Section {i:02d}" for i in range(1, 12)
    )
    assert len(extreme_450) > 450
    trunc_lines, trunc_size = _fit_cover_title(extreme_450, 170.0)
    assert len(trunc_lines) == 4
    assert trunc_size == pytest.approx(3.0)
    assert trunc_lines[-1].endswith("...")
    assert all(_estimate_cover_text_w(line, trunc_size) <= 170.0 + 1e-6 for line in trunc_lines)

    # Render cover sheet PDF on A4 portrait with extreme >400-char title and verify ellipsis in PDF.
    s = Session.create(extreme_450)
    s.set_title_block(drawing_number="E-900", standard="IEC")
    cover = s.project.sheets[0]
    cover.title = "Cover"
    cover.page.size = "A4"
    cover.page.orientation = "portrait"
    s.add_sheet("sh-2", title="Power Distribution", kind="schematic", make_active=False)

    pdf = tmp_path / "cover_extreme_title.pdf"
    s.export_pdf(pdf, sheet_id="main")
    extracted = extract_pdf_text(pdf, 0)
    assert "..." in extracted
    spans = _pdf_text_spans_mm(pdf, 0)
    ellipsis_spans = [sp for sp in spans if "..." in str(sp["text"])]
    assert ellipsis_spans
    for sp in ellipsis_spans:
        assert float(sp["x0"]) >= 8.0
        assert float(sp["x1"]) <= 202.0


def test_cover_sheet_overflow_uses_plural_sheets_without_dead_singular_branch():
    """Sheet-index overflow always omits >=2 sheets and prints plural 'sheets'."""

    contents_path = Path(__file__).resolve().parents[1] / "src" / "panelcad" / "render" / "contents.py"
    source = contents_path.read_text(encoding="utf-8")
    assert 'if remaining == 1 else "sheets"' not in source
    assert 'f"... (+{remaining} more sheets)"' in source

    s = Session.create("Overflow Cover")
    s.project.sheets[0].title = "Cover"
    for i in range(2, 47):
        s.add_sheet(f"s-{i:02d}", title=f"Control Sheet {i:02d}", kind="schematic", make_active=False)
    svg = sheet_to_svg(s.project.sheets[0], s.catalog, s.project)
    assert "... (+" in svg and "more sheets)" in svg


def test_latest_cover_revision_parses_slash_dates_and_falls_back_to_first_unranked():
    """_latest_cover_revision handles MM/DD/YYYY, M/D/YYYY, mixed ISO+slash, and first (newest) unranked fallback."""

    s = Session.create("Rev Parsing")

    # MM/DD/YYYY dates (oldest-first and newest-first).
    s.project.title_block.revisions = [
        Revision(rev="PRELIM", date="01/15/2026"),
        Revision(rev="IFC", date="12/24/2026"),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "12/24/2026")
    s.project.title_block.revisions = list(reversed(s.project.title_block.revisions))
    assert _latest_cover_revision(s.project) == ("IFC", "12/24/2026")

    # Single-digit M/D/YYYY dates compared accurately against two-digit months/days.
    s.project.title_block.revisions = [
        Revision(rev="DRAFT", date="1/5/2026"),
        Revision(rev="REVIEW", date="2/9/2026"),
        Revision(rev="FINAL", date="11/3/2026"),
    ]
    assert _latest_cover_revision(s.project) == ("FINAL", "11/3/2026")

    # Mixed ISO and M/D/YYYY dates are comparable.
    s.project.title_block.revisions = [
        Revision(rev="PRELIM", date="2026-06-15"),
        Revision(rev="IFC", date="12/24/2026"),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "12/24/2026")

    s.project.title_block.revisions = [
        Revision(rev="PRELIM", date="1/5/2026"),
        Revision(rev="IFC", date="2026-06-15"),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "2026-06-15")

    # All unranked with no parseable dates -> prefer the first (newest) non-empty entry.
    s.project.title_block.revisions = [
        Revision(rev="IFC", date=""),
        Revision(rev="PRELIM", date=""),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "")

    s.project.title_block.revisions = [
        Revision(rev="IFC", date="see note"),
        Revision(rev="PRELIM", date=""),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "see note")

    s.project.title_block.revisions = [
        Revision(rev="", date=""),
        Revision(rev="IFC", date="13/45/2026"),
        Revision(rev="FOR REVIEW", date="invalid-date"),
        Revision(rev="PRELIM", date=""),
    ]
    assert _latest_cover_revision(s.project) == ("IFC", "13/45/2026")


# ---------------------------------------------------------------------------
# 3. IEC non-ladder stacked terminal label alignment (src/panelcad/render/label_avoid.py)
# ---------------------------------------------------------------------------


def _build_iec_plc_io_session(*, drawing_style: str = "iec") -> Session:
    s = Session.create("IEC Stacked Terminals")
    s.set_title_block(standard="IEC")
    sh = s.project.sheets[0]
    sh.id = "plc-io"
    sh.title = "PLC I/O"
    sh.drawing_style = drawing_style
    sh.standard = "IEC"
    sh.rail_hot = "L+"
    sh.rail_return = "0V"

    s.place("iec.plc.compact_16dio", ref="A1", x=140, y=69, sheet_id="plc-io", snap=False)
    s.place("iec.plc.analog_1ai_1ao", ref="PLC2", x=300, y=190, sheet_id="plc-io", snap=False)
    s.place("iec.loads.transmitter_2wire", ref="LT1", x=60, y=215, sheet_id="plc-io", snap=False)
    for idx in range(1, 7):
        s.place("iec.terminals.x_2p5", ref=f"TB1-{idx}", x=350, y=40 + idx * 16, sheet_id="plc-io", snap=False)
    s.place("iec.terminals.pe_4", ref="TB1-7", x=350, y=160, sheet_id="plc-io", snap=False)

    s.wire("LT1.SIG", "TB1-1.A", sheet_id="plc-io", number="405")
    s.wire("TB1-1.B", "PLC2.AI0", sheet_id="plc-io", number="405")
    s.wire("PLC2.AO0", "TB1-2.A", sheet_id="plc-io", number="406")
    s.wire("TB1-3.A", "A1.I0_3", sheet_id="plc-io", number="407")
    s.wire("TB1-4.A", "A1.Q0_1", sheet_id="plc-io", number="408")
    return s


def test_iec_non_ladder_stacked_terminals_share_one_consistent_side_no_overlaps(tmp_path: Path):
    """Non-ladder IEC stacked terminals TB1-1..TB1-7 align on one consistent side with zero overlaps."""

    _qt_app()
    for style in ("iec", "freeform", ""):
        s = _build_iec_plc_io_session(drawing_style=style)
        sh = s.project.sheet("plc-io")
        clear_resolved_labels()
        resolved = resolve_labels(s.project, s.catalog, sh, ladder=False, sheet_no=4)
        assert covered_labels(s.project, s.catalog, sh, ladder=False, sheet_no=4) == []

        pins = pin_caption_boxes(sh, s.catalog)
        conductors = sheet_conductor_boxes(sh, s.catalog, s.project)
        dots = sheet_terminal_dots(sh, s.catalog, ladder=False)
        assert dots, f"{style}: expected terminal connection dots in non-ladder mode"
        sides: dict[str, str] = {}
        boxes: dict[str, tuple[float, float, float, float]] = {}
        inks: dict[str, tuple[float, float, float, float]] = {}

        for idx in range(1, 8):
            cid = f"TB1-{idx}"
            comp = sh.component(cid)
            ink = symbol_ink_box(comp, s.catalog.get(comp.library_id))
            inks[cid] = ink
            x, y, align, size = resolved.tags[cid]
            box = text_box(x, y, cid, size, align)
            assert box is not None
            boxes[cid] = box
            sides[cid] = "right" if x >= ink[2] else ("left" if x <= ink[0] else "center")

        assert len(set(sides.values())) == 1, f"{style}: split sides {sides}"
        assert set(sides.values()) == {"right"}, f"{style}: expected right alignment, got {sides}"
        left_edges = [b[0] for b in boxes.values()]
        assert max(left_edges) - min(left_edges) <= 0.5, f"{style}: misaligned X {left_edges}"

        for cid, box in boxes.items():
            own_ink = inks[cid]
            own_dot_right = max(
                dbox[2] for dname, dbox in dots if dname.startswith(f"terminal:{cid}.")
            )
            assert box[0] >= own_ink[2] + 8.0, (
                f"{style}: {cid} does not use clean right offset past terminal ink {own_ink[2]}: {box}"
            )
            assert box[0] >= own_dot_right + 6.0, (
                f"{style}: {cid} sits too close to connection dot right edge {own_dot_right}: {box}"
            )
            for oid, ink in inks.items():
                assert not boxes_overlap(box, ink, pad=0.0), f"{style}: {cid} overlaps ink {oid}"
            for oid, obox in boxes.items():
                if oid != cid:
                    assert not boxes_overlap(box, obox, pad=0.0), f"{style}: {cid} overlaps tag {oid}"
            for pname, pbox in pins:
                assert not boxes_overlap(box, pbox, pad=0.0), f"{style}: {cid} overlaps pin {pname}"
            for dname, dbox in dots:
                assert not boxes_overlap(box, dbox, pad=2.0), f"{style}: {cid} crowds dot {dname}"
            for wname, wbox in conductors:
                assert not boxes_overlap(box, wbox, pad=0.0), f"{style}: {cid} overlaps wire {wname}"

    # Render the freeform (non-ladder) IEC plc-io sheet to PDF and verify PDF tag X positions.
    s_free = _build_iec_plc_io_session(drawing_style="freeform")
    sh_free = s_free.project.sheet("plc-io")
    pdf = tmp_path / "iec_freeform_plc_io.pdf"
    sheet_to_pdf(sh_free, s_free.catalog, pdf, project=s_free.project)
    spans = _pdf_text_spans_mm(pdf, 0)
    tb_spans = {f"TB1-{i}": next(sp for sp in spans if sp["text"] == f"TB1-{i}") for i in range(1, 8)}
    for cid, sp in tb_spans.items():
        assert float(sp["x0"]) > 366.0, f"{cid} PDF span not on right of terminal body: {sp}"
        assert float(sp["x0"]) >= 366.0 + PIN_DOT_R + 6.0, (
            f"{cid} PDF span does not clear right pin stub / connection dot: {sp}"
        )
    x0_vals = [float(sp["x0"]) for sp in tb_spans.values()]
    assert max(x0_vals) - min(x0_vals) <= 0.5, f"Inconsistent PDF X alignment: {x0_vals}"


def test_iec_non_ladder_stacked_terminals_choose_left_when_right_is_blocked():
    """When the right side of a non-ladder IEC terminal column is blocked, all align cleanly left."""

    s = Session.create("IEC Stacked Left")
    s.set_title_block(standard="IEC")
    sh = s.project.sheets[0]
    sh.drawing_style = "freeform"
    sh.standard = "IEC"

    for idx in range(1, 5):
        s.place("iec.terminals.x_2p5", ref=f"TB1-{idx}", x=200, y=50 + idx * 16, snap=False)
    # Place a wide PLC module immediately to the right of TB1-1..TB1-4 so right seats are blocked.
    s.place("iec.plc.compact_16dio", ref="A1", x=220, y=55, snap=False)

    clear_resolved_labels()
    resolved = resolve_labels(s.project, s.catalog, sh, ladder=False, sheet_no=1)
    dots = sheet_terminal_dots(sh, s.catalog, ladder=False)
    assert dots
    sides = {}
    right_edges = []
    for idx in range(1, 5):
        cid = f"TB1-{idx}"
        comp = sh.component(cid)
        ink = symbol_ink_box(comp, s.catalog.get(comp.library_id))
        x, y, align, size = resolved.tags[cid]
        box = text_box(x, y, cid, size, align)
        assert box is not None
        assert not boxes_overlap(box, ink, pad=0.0)
        own_dot_left = min(
            dbox[0] for dname, dbox in dots if dname.startswith(f"terminal:{cid}.")
        )
        assert box[2] <= ink[0] - 8.0, f"{cid} does not clear left terminal ink {ink[0]}: {box}"
        assert box[2] <= own_dot_left - 6.0, (
            f"{cid} sits too close to left connection dot {own_dot_left}: {box}"
        )
        for dname, dbox in dots:
            assert not boxes_overlap(box, dbox, pad=2.0), f"{cid} crowds dot {dname}"
        right_edges.append(box[2])
        sides[cid] = "right" if x >= ink[2] else ("left" if x <= ink[0] else "center")
    assert set(sides.values()) == {"left"}, sides
    assert max(right_edges) - min(right_edges) <= 0.5, f"Misaligned left-side tags: {right_edges}"


# ---------------------------------------------------------------------------
# 4. Thermal altitude and enclosure watts parsing hardening
# ---------------------------------------------------------------------------


def test_thermal_altitude_m_hardening_and_unit_conversion():
    """altitude_m rejects negatives and temperature suffixes, accepts m/ft, and defaults cleanly."""

    assert _parse_setting_float(0, altitude=True) == 0.0
    assert _parse_setting_float(500, altitude=True) == pytest.approx(500.0)
    assert _parse_setting_float("500", altitude=True) == pytest.approx(500.0)
    assert _parse_setting_float("500 m", altitude=True) == pytest.approx(500.0)
    assert _parse_setting_float("1200.5m", altitude=True) == pytest.approx(1200.5)
    assert _parse_setting_float("1000 ft", altitude=True) == pytest.approx(304.8)
    assert _parse_setting_float("3280.84 ft", altitude=True) == pytest.approx(1000.0, abs=0.01)

    for bad_alt in (
        -5,
        -0.1,
        "-5",
        "-5 m",
        "-100 ft",
        "\u22125",
        "45 C",
        "45 °C",
        "45 deg C",
        "deg C",
        "50%",
        float("nan"),
        float("inf"),
        "-inf",
        "bad",
        True,
    ):
        assert _parse_setting_float(bad_alt, altitude=True) is None, f"Should reject {bad_alt!r}"

    # Verify settings_from defaults invalid altitude_m while preserving temperature parsing.
    s = Session.create("Altitude Settings")
    s.project.properties["thermal"] = {
        "ambient_c": "45 C",
        "max_internal_c": "55 °C",
        "altitude_m": -5,
    }
    parsed_neg = settings_from(s.project)
    assert parsed_neg.altitude_m == pytest.approx(0.0)
    assert parsed_neg.ambient_c == pytest.approx(45.0)
    assert parsed_neg.max_internal_c == pytest.approx(55.0)

    for bad_str in ("45 C", "45 °C", "45 deg C", "deg C"):
        s.project.properties["thermal"]["altitude_m"] = bad_str
        parsed_bad = settings_from(s.project)
        assert parsed_bad.altitude_m == pytest.approx(0.0), bad_str

    # Verify ft -> m conversion flows end-to-end into compute_heat_load air_factor.
    s.place("iec.drives.vfd_1k5", ref="U1", x=20, y=20)
    s.add_sheet("panel", title="Enclosure", kind="panel_layout", make_active=False)
    s.set_enclosure(width_mm=400, height_mm=500, depth_mm=200, sheet_id="panel")
    s.project.properties["thermal"]["altitude_m"] = "3500 ft"
    report = compute_heat_load(s.project, s.catalog, s.parts)
    assert report["altitude_m"] == pytest.approx(3500.0 * 0.3048)
    assert report["air_factor_m3k_per_wh"] == pytest.approx(3.8)


def test_parse_watts_value_handles_thousands_and_european_commas_safely():
    """Comma-formatted watts parse accurately and never read digits after a comma standalone."""

    assert parse_watts_value("1,500 W") == pytest.approx(1500.0)
    assert parse_watts_value("1,500.5 W") == pytest.approx(1500.5)
    assert parse_watts_value("1,234,567.25 W") == pytest.approx(1234567.25)
    assert parse_watts_value("1,500") == pytest.approx(1500.0)
    assert parse_watts_value("1,500.5") == pytest.approx(1500.5)
    assert parse_watts_value("24V, 1,500 W") == pytest.approx(1500.0)
    assert parse_watts_value("24V, 500 W") == pytest.approx(500.0)

    # European decimal comma must NEVER become 5000 W (5 kW) or 5 W.
    euro_kw = parse_watts_value("1,5 kW")
    assert euro_kw != pytest.approx(5000.0)
    assert euro_kw in (pytest.approx(1500.0), None)
    assert euro_kw == pytest.approx(1500.0)
    assert parse_watts_value("12,5 W") == pytest.approx(12.5)
    assert parse_watts_value("0,5 kW") == pytest.approx(500.0)

    # Malformed or negative comma strings must be rejected safely (never read tail digits).
    for bad in (
        ",500 W",
        "1,2345 W",
        "1,23,45 W",
        "1,500,5 W",
        "1,5.2 kW",
        "1.500,5 W",
        "1,,500 W",
        "1,500, W",
        "-1,500 W",
        "-1,500.5 W",
        "-1,5 kW",
        "\u22121,500 W",
        -5,
        "-5 W",
        "-0.5kW",
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "inf",
        "NaN W",
        "inf kW",
        True,
        False,
        None,
        "",
    ):
        assert parse_watts_value(bad) is None, f"Should reject {bad!r}"

    # Plain values remain unchanged.
    assert parse_watts_value(0) == 0.0
    assert parse_watts_value(25.5) == pytest.approx(25.5)
    assert parse_watts_value("0 W") == 0.0
    assert parse_watts_value("12.5 W") == pytest.approx(12.5)
    assert parse_watts_value("1.5 kW") == pytest.approx(1500.0)
