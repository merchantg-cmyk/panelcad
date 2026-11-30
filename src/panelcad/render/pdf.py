from __future__ import annotations

import io
import logging
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from panelcad.core.models import Project, Sheet
from panelcad.library.catalog import Catalog

log = logging.getLogger("panelcad.render.pdf")


def _new_sibling_temp(dest: Path, suffix: str = ".partial") -> Path:
    """Create and immediately close a unique sibling temp file for atomic PDF replace."""

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=suffix, dir=str(dest.parent))
    os.close(fd)
    return Path(raw)


@contextmanager
def atomic_pdf_path(path: Path | str) -> Iterator[Path]:
    """Yield a sibling temp path; atomically replace ``path`` only if non-empty and error-free."""

    dest = Path(path)
    tmp = _new_sibling_temp(dest)
    try:
        yield tmp
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise OSError(f"PDF export produced an empty file: {dest}")
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


@contextmanager
def atomic_pdf_writer(
    path: Path | str,
    *,
    resolution: int = 300,
    title: str = "",
    creator: str | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
) -> Iterator[tuple[Any, Any]]:
    """Open a QPdfWriter + QPainter on a temp file, close handles cleanly, then os.replace."""

    from PySide6.QtGui import QPainter, QPdfWriter

    from panelcad.render.page import configure_full_page

    with atomic_pdf_path(path) as tmp:
        writer: Any = QPdfWriter(str(tmp))
        painter: Any = None
        try:
            writer.setResolution(int(resolution))
            if title:
                writer.setTitle(title)
            if creator and hasattr(writer, "setCreator"):
                writer.setCreator(creator)
            if width_mm is not None and height_mm is not None:
                configure_full_page(writer, width_mm, height_mm)
            painter = QPainter(writer)
            yield writer, painter
        finally:
            if painter is not None:
                if painter.isActive():
                    painter.end()
                del painter
            del writer


def _pdf_string(value: str) -> bytes:
    """Encode a Python str as a PDF 1.4 literal or UTF-16BE hex string."""

    if value.isascii():
        escaped = (
            value.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
            .replace("\r", "\\r")
            .replace("\n", "\\n")
        )
        return b"(" + escaped.encode("ascii") + b")"
    return b"<FEFF" + value.encode("utf-16-be").hex().upper().encode("ascii") + b">"


def _find_dict_end(buf: bytes, start: int) -> int:
    """Return index right after the closing ``>>`` matching ``<<`` opened before ``start``."""

    n = len(buf)
    i = start
    depth = 1
    while i < n:
        ch = buf[i]
        if ch == 40:  # '('
            i += 1
            pdepth = 1
            while i < n and pdepth > 0:
                c = buf[i]
                if c == 92:  # '\\'
                    i += 2
                    continue
                if c == 40:
                    pdepth += 1
                elif c == 41:
                    pdepth -= 1
                i += 1
            continue
        if ch == 60:  # '<'
            if i + 1 < n and buf[i + 1] == 60:
                depth += 1
                i += 2
                continue
            end = buf.find(b">", i + 1)
            i = n if end == -1 else end + 1
            continue
        if ch == 62 and i + 1 < n and buf[i + 1] == 62:  # '>>'
            depth -= 1
            i += 2
            if depth == 0:
                return i - 2
            continue
        i += 1
    return -1


def _extract_info_entries(raw: bytes, info_num: int, info_gen: int) -> list[bytes]:
    """Preserve existing /Info entries other than /Title, /Producer, and /PanelCADProject."""

    hdr = f"{info_num} {info_gen} obj".encode("ascii")
    m = re.search(rb"(?:^|[\r\n])" + re.escape(hdr) + rb"\s*<<", raw)
    if m is None:
        return []
    end = _find_dict_end(raw, m.end())
    if end == -1:
        return []
    body = raw[m.end() : end]
    kept: list[bytes] = []
    skip_keys = {b"/Title", b"/Producer", b"/PanelCADProject"}
    n = len(body)
    i = 0
    while i < n:
        while i < n and body[i] in b" \t\r\n":
            i += 1
        if i >= n or body[i] != 47:  # '/'
            break
        k_start = i
        i += 1
        while i < n and body[i] not in b" \t\r\n/<>[]()":
            i += 1
        key = body[k_start:i]
        while i < n and body[i] in b" \t\r\n":
            i += 1
        if i >= n:
            break
        v_start = i
        ch = body[i]
        if ch == 40:  # '('
            i += 1
            pdepth = 1
            while i < n and pdepth > 0:
                c = body[i]
                if c == 92:
                    i += 2
                    continue
                if c == 40:
                    pdepth += 1
                elif c == 41:
                    pdepth -= 1
                i += 1
        elif ch == 60:  # '<'
            if i + 1 < n and body[i + 1] == 60:
                d_end = _find_dict_end(body, i + 2)
                if d_end == -1:
                    break
                i = d_end + 2
            else:
                h_end = body.find(b">", i + 1)
                if h_end == -1:
                    break
                i = h_end + 1
        elif ch == 91:  # '['
            i += 1
            bdepth = 1
            while i < n and bdepth > 0:
                if body[i] == 91:
                    bdepth += 1
                elif body[i] == 93:
                    bdepth -= 1
                i += 1
        else:
            while i < n and body[i] not in b"\r\n/":
                i += 1
        val = body[v_start:i].strip()
        if key not in skip_keys and val:
            kept.append(key + b" " + val)
    return kept


def _embed_project_metadata_pypdf(
    raw: bytes,
    pdf_path: Path,
    project: Project,
    project_json: str,
) -> None:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(raw))
    writer = PdfWriter()
    writer.append(reader)
    writer.add_metadata(
        {
            "/Title": project.name or "PanelCAD Project",
            "/Producer": "PanelCAD",
            "/PanelCADProject": project_json,
        }
    )
    meta_tmp = _new_sibling_temp(pdf_path, suffix=".meta.partial")
    try:
        with meta_tmp.open("wb") as fh:
            writer.write(fh)
        if meta_tmp.stat().st_size == 0:
            raise OSError("metadata rewrite produced an empty PDF")
        os.replace(meta_tmp, pdf_path)
    finally:
        meta_tmp.unlink(missing_ok=True)


def _embed_project_metadata(pdf_path: Path, project: Project, sheets: list[Sheet] | None) -> None:
    """Embed serialized project metadata into ``pdf_path`` without holding ``pdf_path`` open."""

    raw = pdf_path.read_bytes()
    if not raw:
        return
    if sheets is None or (
        len(sheets) == len(project.sheets)
        and all(a is b for a, b in zip(sheets, project.sheets))
    ):
        proj_copy = project
    else:
        proj_copy = project.model_copy(update={"sheets": list(sheets)})
    project_json = proj_copy.model_dump_json()

    tail = raw[-2048:]
    m = re.search(
        rb"trailer\s*<<(.*?)>>\s*startxref\s+(\d+)\s+%%EOF\s*$",
        tail,
        re.S,
    )
    if m is not None and b"<<" not in m.group(1):
        trailer_body = m.group(1)
        size_m = re.search(rb"/Size\s+(\d+)", trailer_body)
        root_m = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", trailer_body)
        if size_m is not None and root_m is not None:
            old_size = int(size_m.group(1))
            old_xref = int(m.group(2))
            root_ref = root_m.group(1)
            info_m = re.search(rb"/Info\s+(\d+)\s+(\d+)\s+R", trailer_body)
            id_m = re.search(rb"/ID\s*(\[[^\]]*\])", trailer_body)
            entries = (
                _extract_info_entries(raw, int(info_m.group(1)), int(info_m.group(2)))
                if info_m is not None
                else []
            )
            entries.extend(
                [
                    b"/Title " + _pdf_string(project.name or "PanelCAD Project"),
                    b"/Producer " + _pdf_string("PanelCAD"),
                    b"/PanelCADProject " + _pdf_string(project_json),
                ]
            )
            new_info_num = old_size
            prefix = b"" if raw.endswith(b"\n") else b"\n"
            info_offset = len(raw) + len(prefix)
            obj_bytes = (
                f"{new_info_num} 0 obj\n<<\n".encode("ascii")
                + b"\n".join(entries)
                + b"\n>>\nendobj\n"
            )
            xref_offset = info_offset + len(obj_bytes)
            trailer_lines = [
                f"/Size {new_info_num + 1}".encode("ascii"),
                b"/Root " + root_ref,
                f"/Info {new_info_num} 0 R".encode("ascii"),
                f"/Prev {old_xref}".encode("ascii"),
            ]
            if id_m is not None:
                trailer_lines.append(b"/ID " + id_m.group(1))
            chunk = (
                prefix
                + obj_bytes
                + b"xref\n0 1\n0000000000 65535 f \n"
                + f"{new_info_num} 1\n{info_offset:010d} 00000 n \n".encode("ascii")
                + b"trailer\n<<\n"
                + b"\n".join(trailer_lines)
                + b"\n>>\nstartxref\n"
                + f"{xref_offset}\n%%EOF\n".encode("ascii")
            )
            with pdf_path.open("r+b") as fh:
                fh.seek(0, os.SEEK_END)
                fh.write(chunk)
            return

    _embed_project_metadata_pypdf(raw, pdf_path, project, project_json)


def project_to_pdf(
    project: Project,
    catalog: Catalog,
    path: Path | str,
    *,
    sheets: list[Sheet] | None = None,
    base_dir: Path | None = None,
) -> None:
    """Multi-page PDF: one page per sheet, full title block on each.

    The file is replaced only after the pages paint. A failure leaves no partial PDF.
    """
    from PySide6.QtGui import QPdfWriter

    from panelcad.render.page import paint_project_on_device

    with atomic_pdf_path(path) as tmp:
        writer: Any = QPdfWriter(str(tmp))
        try:
            writer.setResolution(300)
            writer.setTitle(project.name)
            paint_project_on_device(writer, project, catalog, sheets=sheets, base_dir=base_dir)
        finally:
            # Drop the writer before reading or replacing so Qt closes the OS handle.
            del writer
        try:
            _embed_project_metadata(tmp, project, sheets)
        except Exception as exc:  # noqa: BLE001 — painted PDF stays intact without metadata
            log.warning("could not embed PanelCAD metadata into PDF %s: %s", path, exc)


def sheet_to_pdf(
    sheet: Sheet,
    catalog: Catalog,
    path: Path | str,
    project: Project | None = None,
    sheet_index: int = 0,
    sheet_count: int = 1,
    title: str = "",
    base_dir: Path | None = None,
) -> None:
    del sheet_index, sheet_count
    if project is None:
        project = Project(name=title or sheet.title or sheet.id, sheets=[sheet])
    project_to_pdf(project, catalog, path, sheets=[sheet], base_dir=base_dir)
