"""Wire-number labels for a sleeve or wrap printer.

The job is the drawing wire list (``wire_list_rows``). A blank number is
unknown. A number that is ``?`` or starts with ``?`` is unreadable. Both print
as ``?`` and are flagged. The net and the wire label are not a number.

CSV layouts follow the vendor import notes in ``docs/wire-labels.md``. This
module does not open a printer, a driver, or an SDK.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from panelcad.core.from_to import write_table
from panelcad.core.models import Project
from panelcad.core.wire_numbering import wire_list_rows

GENERIC_COLUMNS: tuple[str, ...] = ("wire_number", "from", "to", "copies", "flag")
BRADY_COLUMNS: tuple[str, ...] = ("Wire Number", "From", "To")
PTOUCH_COLUMNS: tuple[str, ...] = ("Text", "FromTo")
DYMO_COLUMNS: tuple[str, ...] = ("Label", "Detail")
EPSON_COLUMNS: tuple[str, ...] = ("Text1", "Text2")

# Pages cited in docs/wire-labels.md. A layout change has to name the page it follows.
BRADY_DOC_URLS: tuple[str, ...] = (
    "https://support.bradyid.com/articles/en_US/Knowledge/How-Do-I-Import-Data-From-a-CSV-File-into-Brady-Workstation",
    "https://support.bradyid.com/articles/en_US/Knowledge/How-to-format-Excel-files-for-importing-into-Brady-software",
    "https://support.bradyid.com/articles/en_US/Knowledge/Custom-Designer-Advanced-Import",
    "https://support.bradyid.com/articles/en_US/Knowledge/Data-Automation-5-Steps-To-Set-Up-And-Configure-Data-Automation",
    "https://d37iyw84027v1q.cloudfront.net/Common/Data_automation_manual_Europe_English.pdf",
    "https://support.bradyid.com/s/article/How-to-Import-Excel-Data-in-the-Express-Labels-Mobile-App",
    "https://www.bradyid.com/software/expresslabelsmobile",
    "https://support.bradyid.com/articles/en_US/Knowledge/Brady-Printer-Software-Compatibility",
    "https://support.bradyid.com/s/article/Express-Labels-Mobile-App-Compatible-Printers",
    "https://www.bradyid.com/resources/guides/portable-printer-faqs",
    "https://support.bradyid.com/articles/en_US/Knowledge/Printers-that-can-direct-print-from-the-Brady-Workstation-software",
    "https://support.bradyid.com/s/article/Data-Import-in-LabelMark-6",
)
PTOUCH_DOC_URLS: tuple[str, ...] = (
    "https://support.brother.ca/app/answers/detail/a_id/126424/~/import-a-database---p-touch-editor-5.x",
    "https://help.brother-usa.com/app/answers/detail/a_id/64025/~/how-do-i-create-and-transfer%2Fdownload-my-label-template-with-database-to-the",
    "https://support.brother.com/g/s/es/htmldoc/ptouch/e310bt/usen/html/GUID-CE60F119-350E-47E0-B387-220E63745490_1.html",
    "https://www.brother.co.uk/support/all-apps/p-touch-editor-6",
    "https://download.brother.com/pub/com/bpac/download/bPAC_SDK20.pdf",
    "https://atyourside.brother.co.uk/developer-centre/developer-resources",
    "https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf",
    "https://www.brother.cn/minisite/b-pack/dev/dev/cf/index.htm",
    "https://download.brother.com/welcome/docp100252/cv_ptp900_chn_ptemp_104.pdf",
    "https://support.brother.com/g/s/es/htmldoc/mobilesdk/overview/supported-printer.html",
)
DYMO_DOC_URLS: tuple[str, ...] = (
    "https://www.dymorhino.com/user/products/large/DYMO-ID-User-Guide.pdf",
    "https://www.dymo.ca/support?cfid=software-faqs",
    "https://mediaserver.newellrubbermaid.com/industrial/Help/win/en/Content/What's%20New.htm",
    "https://www.dymo-express.co.uk/user/R6000plus_UserGuide_en.pdf",
)
EPSON_DOC_URLS: tuple[str, ...] = (
    "https://download4.epson.biz/sec_pubs/bs/html/m001248/en/chapter3_3.html",
    "https://files.support.epson.com/docid/cpd4/cpd40145/source/label_printers/source/computer/label_editor/tasks/label_editor_importing_data.html",
    "https://download4.epson.biz/sec_pubs/bs/html/m001248/en/chapter3_4.html",
    "https://labelworks.epson.com/pages/label-editor-mobile",
    "https://cdn.automationdirect.com/static/manuals/epsonprinters/lwpx400instructionmanual.pdf",
)

GENERIC_NOTE = (
    "PanelCAD wire-label CSV. One row per label. copies is how many sleeves to print. "
    "flag is unknown, unreadable, or empty. A flagged number is ?."
)
BRADY_NOTE = (
    "Brady Workstation Advanced Import and Express Labels: the first row is field names "
    "and each later row is one label. A copies column would print as text, so each sleeve "
    "is its own row. Map Wire Number. Data Automation's Label Copies control is not a column "
    "in this file."
)
PTOUCH_NOTE = (
    "P-touch Editor database. Check Header Row Contains Field Names. "
    "Text is the wire number. FromTo is already joined (from -> to) so one merge field is enough. "
    "Each row is one sleeve."
)
DYMO_NOTE = (
    "DYMO ID data grid. Check Use first row as column headers. "
    "Map Label onto the text box. Each row is one sleeve, so the print dialog Copies stays 1."
)
EPSON_NOTE = (
    "Epson Label Editor. Check Use first row as column headers. "
    "Place Text1 on the label. Each row is one sleeve, so the print dialog Copies stays 1."
)
PDF_NOTE = (
    "Letter sheet of label cells at the chosen tape or sleeve width. "
    "The border is a cut guide. The footer carries the flagged count, outside the cells."
)

# id, label, width mm, length mm. Length is the printed cell, not a cartridge.
LABEL_PRESETS: tuple[tuple[str, str, float, float], ...] = (
    ("6mm", "6 mm / 1/4 in tape", 6.0, 25.4),
    ("9mm", "9 mm / 3/8 in tape", 9.0, 25.4),
    ("12mm", "12 mm / 1/2 in tape", 12.0, 50.8),
    ("18mm", "18 mm / 3/4 in tape", 18.0, 50.8),
    ("24mm", "24 mm / 1 in tape", 24.0, 50.8),
    ("36mm", "36 mm / 1-1/2 in tape", 36.0, 50.8),
    ("50mm", "50.8 mm / 2 in heat-shrink", 50.8, 50.8),
)

PAGE_W_MM = 215.9
PAGE_H_MM = 279.4
_MARGIN_X = 10.0
_HEADER_H = 12.0
_FOOTER_H = 10.0
_GAP = 2.0

_TARGETS: dict[str, dict[str, Any]] = {
    "generic": {
        "columns": GENERIC_COLUMNS,
        "expand": False,
        "note": GENERIC_NOTE,
        "doc_urls": (),
        "product": "PanelCAD wire labels",
    },
    "brady": {
        "columns": BRADY_COLUMNS,
        "expand": True,
        "note": BRADY_NOTE,
        "doc_urls": BRADY_DOC_URLS,
        "product": "Brady Workstation / Express Labels",
    },
    "ptouch": {
        "columns": PTOUCH_COLUMNS,
        "expand": True,
        "note": PTOUCH_NOTE,
        "doc_urls": PTOUCH_DOC_URLS,
        "product": "Brother P-touch Editor",
    },
    "dymo": {
        "columns": DYMO_COLUMNS,
        "expand": True,
        "note": DYMO_NOTE,
        "doc_urls": DYMO_DOC_URLS,
        "product": "DYMO ID",
    },
    "epson": {
        "columns": EPSON_COLUMNS,
        "expand": True,
        "note": EPSON_NOTE,
        "doc_urls": EPSON_DOC_URLS,
        "product": "Epson Label Editor",
    },
}


@dataclass(frozen=True)
class WireLabel:
    """One logical label. ``copies`` is the number of physical sleeves."""

    number: str
    from_text: str
    to_text: str
    copies: int
    flagged: bool
    flag: str
    wire_ids: tuple[str, ...]
    sheet: str

    def public(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "from": self.from_text,
            "to": self.to_text,
            "copies": self.copies,
            "flagged": self.flagged,
            "flag": self.flag,
            "wire_ids": list(self.wire_ids),
            "sheet": self.sheet,
        }


@dataclass(frozen=True)
class WireLabelJob:
    labels: tuple[WireLabel, ...]
    source_rows: int
    per_end: bool
    include_from_to: bool
    copies: int
    sort: bool
    dedupe: bool

    @property
    def flagged(self) -> int:
        return sum(1 for label in self.labels if label.flagged)

    @property
    def physical(self) -> int:
        return sum(label.copies for label in self.labels)

    def public(self) -> dict[str, Any]:
        return {
            "source_rows": self.source_rows,
            "labels": [label.public() for label in self.labels],
            "count": len(self.labels),
            "physical": self.physical,
            "flagged": self.flagged,
            "per_end": self.per_end,
            "include_from_to": self.include_from_to,
            "copies": self.copies,
            "sort": self.sort,
            "dedupe": self.dedupe,
        }


def classify_wire_number(raw: object) -> tuple[str, str]:
    """Printed text and a flag. Unknown and unreadable both print as ``?``."""

    text = str(raw or "").strip()
    if not text:
        return "?", "unknown"
    if text.startswith("?"):
        return "?", "unreadable"
    return text, ""


def normalize_target(value: str | None) -> str:
    token = "".join(ch.lower() for ch in str(value or "generic") if ch.isalnum())
    if token in {"generic", "csv", "panelcad"}:
        return "generic"
    if token in {"brady", "workstation", "bradyworkstation", "express", "expresslabels", "labelmark"}:
        return "brady"
    if token in {"ptouch", "ptoucheditor", "brother"}:
        return "ptouch"
    if token in {"dymo", "dymoid", "xtl", "rhino"}:
        return "dymo"
    if token in {"epson", "labelworks", "labeleditor"}:
        return "epson"
    names = "generic, brady, ptouch, dymo, epson"
    raise ValueError(f"unknown wire-label target '{value}' ({names})")


def normalize_format(value: str | None, path: Path | None = None) -> str:
    if value:
        token = "".join(ch.lower() for ch in str(value) if ch.isalnum())
        if token in {"csv", "comma"}:
            return "csv"
        if token == "pdf":
            return "pdf"
        raise ValueError(f"unknown wire-label format '{value}' (csv or pdf)")
    if path is not None and path.suffix.lower() == ".pdf":
        return "pdf"
    return "csv"


def normalize_preset(value: str | None) -> str:
    token = "".join(ch.lower() for ch in str(value or "12mm") if ch.isalnum())
    aliases = {
        "6mm": "6mm",
        "9mm": "9mm",
        "12mm": "12mm",
        "18mm": "18mm",
        "24mm": "24mm",
        "36mm": "36mm",
        "50mm": "50mm",
        "2in": "50mm",
    }
    found = aliases.get(token)
    if found is None:
        ids = ", ".join(item[0] for item in LABEL_PRESETS)
        raise ValueError(f"unknown label preset '{value}' ({ids})")
    return found


def _preset(preset: str) -> tuple[str, str, float, float]:
    key = normalize_preset(preset)
    for item in LABEL_PRESETS:
        if item[0] == key:
            return item
    ids = ", ".join(item[0] for item in LABEL_PRESETS)
    raise ValueError(f"unknown label preset '{preset}' ({ids})")


def _as_bool(value: bool, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _copies(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("copies must be a whole number from 1 to 99")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("copies must be a whole number from 1 to 99") from None
    if number < 1 or number > 99:
        raise ValueError("copies must be a whole number from 1 to 99")
    return number


def _positive_mm(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive number of millimetres")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive number of millimetres") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive number of millimetres")
    return number


def _number_key(text: str) -> tuple:
    """Same order as the from-to report: numeric, then d-d, then text."""

    raw = str(text or "").strip()
    if raw.isdigit():
        return (0, int(raw), 0, "")
    match = re.fullmatch(r"(\d+)-(\d+)", raw)
    if match:
        return (1, int(match.group(1)), int(match.group(2)), "")
    return (2, 0, 0, raw.upper())


def _sort_key(index: int, label: WireLabel) -> tuple:
    if label.flagged:
        return (1, index)
    return (0, *_number_key(label.number), index)


def usable_width_mm() -> float:
    return PAGE_W_MM - 2.0 * _MARGIN_X


def usable_height_mm() -> float:
    return PAGE_H_MM - _HEADER_H - _FOOTER_H


def label_grid(width_mm: float, length_mm: float) -> tuple[int, int]:
    """How many cells of this size fit on the letter page."""

    width = float(width_mm)
    length = float(length_mm)
    span_w = usable_width_mm()
    span_h = usable_height_mm()
    if width > span_w + 1e-6 or length > span_h + 1e-6:
        raise ValueError(
            f"label {width:g} mm by {length:g} mm does not fit a letter page"
        )
    cols = int((span_w + _GAP) // (width + _GAP))
    rows = int((span_h + _GAP) // (length + _GAP))
    return max(cols, 1), max(rows, 1)


def resolve_label_size(
    preset: str | None = "12mm",
    width_mm: float | None = None,
    length_mm: float | None = None,
) -> tuple[str, str, float, float]:
    """Preset id or ``custom``, a caption, and the cell size in millimetres."""

    chosen = _preset(preset or "12mm")
    if width_mm is None and length_mm is None:
        label_grid(chosen[2], chosen[3])
        return chosen
    width = chosen[2] if width_mm is None else _positive_mm(width_mm, "width")
    length = chosen[3] if length_mm is None else _positive_mm(length_mm, "length")
    label_grid(width, length)
    return ("custom", f"{width:g} x {length:g} mm", width, length)


def build_wire_label_job(
    project: Project,
    *,
    per_end: bool = False,
    include_from_to: bool = False,
    copies: int = 1,
    sort: bool = True,
    dedupe: bool = True,
) -> WireLabelJob:
    """One label per wire-list row, then sort, dedupe, and the copy count.

    Dedupe runs before the per-end pair. Two segments that share a number and
    print the same text become one label, then two sleeves when per-end is on.
    Flagged labels are never merged.
    """

    use_copies = _copies(copies)
    use_per_end = _as_bool(per_end, "per_end")
    use_from_to = _as_bool(include_from_to, "include_from_to")
    use_sort = _as_bool(sort, "sort")
    use_dedupe = _as_bool(dedupe, "dedupe")
    multiplier = use_copies * (2 if use_per_end else 1)
    rows = wire_list_rows(project)
    made: list[WireLabel] = []
    for row in rows:
        printed, flag = classify_wire_number(row.get("number", ""))
        made.append(
            WireLabel(
                number=printed,
                from_text=str(row.get("from") or "") if use_from_to else "",
                to_text=str(row.get("to") or "") if use_from_to else "",
                copies=1,
                flagged=bool(flag),
                flag=flag,
                wire_ids=(str(row.get("wire") or ""),),
                sheet=str(row.get("sheet") or ""),
            )
        )
    if use_sort:
        ordered = sorted(enumerate(made), key=lambda pair: _sort_key(pair[0], pair[1]))
        made = [label for _index, label in ordered]
    if use_dedupe:
        merged: list[WireLabel] = []
        seen: dict[tuple[str, str, str], int] = {}
        for label in made:
            if label.flagged:
                merged.append(label)
                continue
            key = (label.number, label.from_text, label.to_text)
            slot = seen.get(key)
            if slot is None:
                seen[key] = len(merged)
                merged.append(label)
                continue
            previous = merged[slot]
            merged[slot] = replace(previous, wire_ids=previous.wire_ids + label.wire_ids)
        made = merged
    made = [replace(label, copies=multiplier) for label in made]
    return WireLabelJob(
        labels=tuple(made),
        source_rows=len(rows),
        per_end=use_per_end,
        include_from_to=use_from_to,
        copies=use_copies,
        sort=use_sort,
        dedupe=use_dedupe,
    )


def from_to_line(label: WireLabel) -> str:
    left = label.from_text.strip()
    right = label.to_text.strip()
    if left and right:
        return f"{left} -> {right}"
    return left or right


def physical_labels(job: WireLabelJob) -> list[WireLabel]:
    """One entry per sleeve, copies of a label kept together."""

    out: list[WireLabel] = []
    for label in job.labels:
        out.extend([label] * label.copies)
    return out


def csv_records(job: WireLabelJob, target: str = "generic") -> tuple[tuple[str, ...], list[dict[str, str]]]:
    use = normalize_target(target)
    spec = _TARGETS[use]
    columns: tuple[str, ...] = spec["columns"]
    labels = physical_labels(job) if spec["expand"] else list(job.labels)
    rows: list[dict[str, str]] = []
    for label in labels:
        if use == "generic":
            rows.append(
                {
                    "wire_number": label.number,
                    "from": label.from_text,
                    "to": label.to_text,
                    "copies": str(label.copies),
                    "flag": label.flag,
                }
            )
        elif use == "brady":
            rows.append(
                {
                    "Wire Number": label.number,
                    "From": label.from_text,
                    "To": label.to_text,
                }
            )
        else:
            rows.append({columns[0]: label.number, columns[1]: from_to_line(label)})
    return columns, rows


def write_wire_label_csv(path: Path | str, job: WireLabelJob, *, target: str = "generic") -> dict[str, Any]:
    use = normalize_target(target)
    spec = _TARGETS[use]
    columns, rows = csv_records(job, use)
    dest = write_table(path, rows, columns)
    return {
        "path": str(dest),
        "format": "csv",
        "target": use,
        "columns": list(columns),
        "file_rows": len(rows),
        "note": spec["note"],
        "doc_urls": list(spec["doc_urls"]),
        "product": spec["product"],
    }


def _fit_size(text: str, box_w: float, box_h: float) -> float:
    from panelcad.render.qt_painter import text_width_mm

    size = min(box_h, 8.0)
    guard = 0
    while size > 1.2 and text_width_mm(text, size, bold=True) > box_w * 0.88:
        size -= 0.15
        guard += 1
        if guard > 48:
            break
    return max(size, 0.9)


def write_wire_label_pdf(
    path: Path | str,
    job: WireLabelJob,
    *,
    preset: str = "12mm",
    width_mm: float | None = None,
    length_mm: float | None = None,
) -> dict[str, Any]:
    """Letter PDF. One cell per sleeve. Footer holds the flagged count."""

    preset_id, caption, width, length = resolve_label_size(preset, width_mm, length_mm)
    cols, rows_per = label_grid(width, length)
    from panelcad.qt_app import ensure_qt_app
    from panelcad.render.pdf import atomic_pdf_writer
    from panelcad.render.qt_painter import QtPainter
    per_page = cols * rows_per
    sleeves = physical_labels(job)
    pages = 1 if not sleeves else math.ceil(len(sleeves) / per_page)
    ensure_qt_app()
    dest = Path(path)
    with atomic_pdf_writer(
        dest,
        resolution=144,
        title="Wire labels",
        creator="PanelCAD",
        width_mm=PAGE_W_MM,
        height_mm=PAGE_H_MM,
    ) as (writer, painter):
        _paint_labels(
            writer,
            painter,
            QtPainter,
            sleeves,
            caption=caption,
            width=width,
            length=length,
            cols=cols,
            rows_per=rows_per,
            flagged=job.flagged,
            physical=len(sleeves),
        )
    return {
        "path": str(dest),
        "format": "pdf",
        "preset": preset_id,
        "preset_label": caption,
        "width_mm": width,
        "length_mm": length,
        "columns_on_page": cols,
        "rows_on_page": rows_per,
        "pages": pages,
        "file_rows": len(sleeves),
        "note": PDF_NOTE,
        "doc_urls": [],
        "product": "PanelCAD wire-label sheet",
    }


def _paint_labels(
    writer: Any,
    painter: Any,
    painter_cls: Any,
    sleeves: list[WireLabel],
    *,
    caption: str,
    width: float,
    length: float,
    cols: int,
    rows_per: int,
    flagged: int,
    physical: int,
) -> None:
    from PySide6.QtCore import QRectF

    from panelcad.render.page import PRINT_PAPER

    per_page = cols * rows_per
    pages = 1 if not sleeves else math.ceil(len(sleeves) / per_page)

    def start() -> Any:
        dpi_x = float(writer.logicalDpiX() or 72)
        dpi_y = float(writer.logicalDpiY() or 72)
        painter.resetTransform()
        painter.scale(dpi_x / 25.4, dpi_y / 25.4)
        painter.fillRect(QRectF(0, 0, PAGE_W_MM, PAGE_H_MM), PRINT_PAPER)
        pen = painter_cls(painter, print_paper=True)
        pen.text(_MARGIN_X, 8.0, f"Wire labels   {caption}", 3.2, align="start", color="#111111")
        footer = f"{physical} labels"
        if flagged:
            footer += f"    flagged {flagged}"
        pen.text(_MARGIN_X, PAGE_H_MM - 6.0, footer, 2.6, align="start", color="#111111")
        return pen

    for page in range(pages):
        if page:
            writer.newPage()
        pen = start()
        chunk = sleeves[page * per_page : (page + 1) * per_page]
        origin_y = _HEADER_H
        for index, label in enumerate(chunk):
            col = index % cols
            row = index // cols
            x = _MARGIN_X + col * (width + _GAP)
            y = origin_y + row * (length + _GAP)
            pen.set_fill(None)
            pen.set_stroke("#222222", 0.2)
            pen.rect(x, y, width, length)
            _paint_cell(pen, label, x, y, width, length)


def _paint_cell(pen: Any, label: WireLabel, x: float, y: float, width: float, length: float) -> None:
    detail = from_to_line(label)
    cx = x + width / 2.0
    if detail:
        number_size = _fit_size(label.number, width, min(length * 0.42, width * 0.72))
        detail_size = min(number_size * 0.55, _fit_size(detail, width, length * 0.2))
        base = y + length * 0.46
        pen.text(cx, base, label.number, number_size, align="middle", bold=True, color="#111111")
        pen.text(
            cx,
            base + number_size * 0.55 + detail_size,
            detail,
            detail_size,
            align="middle",
            color="#111111",
        )
        return
    number_size = _fit_size(label.number, width, min(length * 0.7, width * 0.8))
    pen.text(cx, y + length * 0.58, label.number, number_size, align="middle", bold=True, color="#111111")


def export_wire_labels(
    project: Project,
    path: Path | str,
    *,
    fmt: str | None = None,
    target: str = "generic",
    preset: str = "12mm",
    width_mm: float | None = None,
    length_mm: float | None = None,
    per_end: bool = False,
    include_from_to: bool = False,
    copies: int = 1,
    sort: bool = True,
    dedupe: bool = True,
) -> dict[str, Any]:
    """Write the wire-label job as CSV or PDF. The suffix picks the format when ``fmt`` is omitted."""

    dest = Path(path)
    kind = normalize_format(fmt, dest)
    job = build_wire_label_job(
        project,
        per_end=per_end,
        include_from_to=include_from_to,
        copies=copies,
        sort=sort,
        dedupe=dedupe,
    )
    if kind == "pdf":
        info = write_wire_label_pdf(
            dest,
            job,
            preset=preset,
            width_mm=width_mm,
            length_mm=length_mm,
        )
    else:
        info = write_wire_label_csv(dest, job, target=target)
    return {**job.public(), **info}
