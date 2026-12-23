"""Capture mode workspace panel and Camera Check dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from panelcad.importer.models import LOW_CONFIDENCE
from panelcad.ocr.backend import active_backend


def _is_flagged_item(item: dict[str, Any]) -> bool:
    if str(item.get("kind") or "") == "note":
        return False
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    confidence = float(item.get("confidence") or 0.0)
    status = str(item.get("status") or "pending").lower()
    return bool(
        status == "pending"
        or confidence < LOW_CONFIDENCE
        or item.get("unreadable")
        or payload.get("needs_review")
        or payload.get("stub")
        or payload.get("ambiguous")
    )


def _discover_job_sources(job: Any) -> list[tuple[str, Path]]:
    """Return ``[(label, image_path), ...]`` for pages/sources on an ``ImportJob``."""

    found: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def _add(label: str, raw: Any) -> None:
        if not raw:
            return
        path = Path(str(raw))
        if not path.is_file():
            return
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}:
            return
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        found.append((label, path))

    manifest = getattr(job, "manifest", None) or {}
    ws = getattr(job, "ws", None)
    if ws is not None and isinstance(manifest, dict):
        for page_id in manifest.get("pages") or []:
            page_data = ws.read_json("pages", str(page_id), "page.json", default={}) or {}
            page_dir = ws.root / "pages" / str(page_id)
            img = page_data.get("image")
            if img:
                img_path = Path(str(img))
                if not img_path.is_absolute():
                    img_path = ws.root / img_path
                _add(f"Page {page_id} ({img_path.name})", img_path)
            if page_dir.is_dir():
                for candidate in sorted(page_dir.glob("*.png")):
                    _add(f"Page {page_id} ({candidate.name})", candidate)
            _add(f"Source {page_id}", page_data.get("source"))
        for idx, src in enumerate(manifest.get("sources") or [], start=1):
            src_path = Path(str(src))
            _add(f"Source {idx}: {src_path.name}", src_path)
    return found


def _discover_session_photos(session: Any) -> list[tuple[str, Path]]:
    """Return ``[(label, photo_path), ...]`` from a session's reconstruct record."""

    found: list[tuple[str, Path]] = []
    if session is None:
        return found
    recon = getattr(session.project, "reconstruct", None)
    if recon is None:
        return found
    base = session.path.parent if getattr(session, "path", None) else None
    for idx, photo in enumerate(getattr(recon, "photos", None) or [], start=1):
        for attr in ("path", "file", "local_path"):
            raw = getattr(photo, attr, None)
            if not raw:
                continue
            p = Path(str(raw))
            if not p.is_absolute() and base is not None:
                p = base / p
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}:
                role = str(getattr(photo, "role", "") or "photo").replace("_", " ")
                found.append((f"Photo {idx} ({role}): {p.name}", p))
                break
    return found


class CaptureWorkspacePanel(QWidget):
    """Guided Capture workspace: Source -> Extract -> Review -> Rebuild."""

    import_print_requested = Signal()
    from_photos_requested = Signal()
    photos_to_drawings_requested = Signal()
    photo_overlay_requested = Signal()
    camera_check_requested = Signal()
    rebuild_requested = Signal()
    review_item_selected = Signal(int)
    capture_ocr_completed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("captureWorkspacePanel")
        self._session = None
        self._job = None
        self._sources: list[tuple[str, Path]] = []
        self._source_pixmap = QPixmap()
        self._source_caption_full = "No source loaded"
        self._last_capture_ocr = None
        self._last_crop_ocr = None

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        header = QLabel(
            "Capture Workflow\n"
            "1.\u00a0Source \u2192 2.\u00a0Extract \u2192 3.\u00a0Review \u2192 4.\u00a0Rebuild"
        )
        header.setObjectName("captureHeader")
        header.setWordWrap(True)
        root.addWidget(header)

        self.ocr_label = QLabel("")
        self.ocr_label.setObjectName("captureOcrBackend")
        self.ocr_label.setWordWrap(True)
        root.addWidget(self.ocr_label)

        actions_grid = QGridLayout()
        actions_grid.setContentsMargins(0, 0, 0, 0)
        actions_grid.setHorizontalSpacing(4)
        actions_grid.setVerticalSpacing(4)
        self.import_print_btn = QPushButton("Import Print...")
        self.import_print_btn.setObjectName("captureImportPrint")
        self.import_print_btn.clicked.connect(self.import_print_requested.emit)
        self.from_photos_btn = QPushButton("From Photos...")
        self.from_photos_btn.setObjectName("captureFromPhotos")
        self.from_photos_btn.clicked.connect(self.from_photos_requested.emit)
        self.photos_to_drawings_btn = QPushButton("Photos -> Drawings...")
        self.photos_to_drawings_btn.setObjectName("capturePhotosToDrawings")
        self.photos_to_drawings_btn.clicked.connect(self.photos_to_drawings_requested.emit)
        self.photo_overlay_btn = QPushButton("Photo Overlay...")
        self.photo_overlay_btn.setObjectName("capturePhotoOverlay")
        self.photo_overlay_btn.clicked.connect(self.photo_overlay_requested.emit)
        self.camera_check_btn = QPushButton("Camera Check...")
        self.camera_check_btn.setObjectName("captureCameraCheck")
        self.camera_check_btn.clicked.connect(self.camera_check_requested.emit)
        self.rebuild_btn = QPushButton("Rebuild Project")
        self.rebuild_btn.setObjectName("captureRebuild")
        self.rebuild_btn.clicked.connect(self.rebuild_requested.emit)
        actions_grid.addWidget(self.import_print_btn, 0, 0)
        actions_grid.addWidget(self.from_photos_btn, 0, 1)
        actions_grid.addWidget(self.photos_to_drawings_btn, 1, 0)
        actions_grid.addWidget(self.photo_overlay_btn, 1, 1)
        actions_grid.addWidget(self.camera_check_btn, 2, 0)
        actions_grid.addWidget(self.rebuild_btn, 2, 1)
        root.addLayout(actions_grid)

        src_row = QHBoxLayout()
        src_row.addWidget(QLabel("Source:"))
        self.source_selector = QComboBox()
        self.source_selector.setObjectName("captureSourceSelector")
        self.source_selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.source_selector.setMinimumContentsLength(10)
        self.source_selector.setMinimumWidth(0)
        self.source_selector.currentIndexChanged.connect(self._on_source_changed)
        src_row.addWidget(self.source_selector, 1)
        self.read_ocr_btn = QPushButton("OCR")
        self.read_ocr_btn.setObjectName("captureReadOcr")
        self.read_ocr_btn.setToolTip(
            "Run Capture OCR (panelcad.ocr.capture) on the current source page"
        )
        self.read_ocr_btn.clicked.connect(lambda: self.run_capture_page_ocr())
        src_row.addWidget(self.read_ocr_btn)
        root.addLayout(src_row)

        self.source_preview = QLabel("Import a print PDF/image or load panel photos\nto view the source beside the rebuilt sheet.")
        self.source_preview.setObjectName("captureSourcePreview")
        self.source_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source_preview.setMinimumHeight(110)
        self.source_preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        root.addWidget(self.source_preview, 2)

        self.source_caption = QLabel("No source loaded")
        self.source_caption.setObjectName("captureSourceCaption")
        self.source_caption.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.source_caption.setWordWrap(False)
        self.source_caption.setMinimumWidth(0)
        self.source_caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.source_caption.setToolTip("No source loaded")
        root.addWidget(self.source_caption)

        self.status_summary = QLabel("Review items: 0 total, 0 unconfirmed / needs-info")
        self.status_summary.setObjectName("captureStatusSummary")
        self.status_summary.setWordWrap(True)
        root.addWidget(self.status_summary)

        self.needs_info_list = QListWidget()
        self.needs_info_list.setObjectName("captureNeedsInfoList")
        self.needs_info_list.setMinimumHeight(80)
        self.needs_info_list.currentRowChanged.connect(self._on_needs_row_changed)
        root.addWidget(self.needs_info_list, 1)

        self.refresh_ocr_label()
        self.apply_theme()

    def refresh_ocr_label(self) -> None:
        self.ocr_label.setText(f"OCR backend: {active_backend()} (set PANELCAD_OCR_BACKEND or register_ocr_engine)")

    def apply_theme(self) -> None:
        from panelcad.theme import ui_hex

        border = ui_hex("border")
        panel = ui_hex("panel")
        muted = ui_hex("muted")
        text = ui_hex("text")
        self.findChild(QLabel, "captureHeader").setStyleSheet(
            f"font-weight: 700; font-size: 11px; color: {text};"
        )
        self.ocr_label.setStyleSheet(f"color: {muted}; font-size: 11px;")
        self.source_preview.setStyleSheet(
            f"background: {panel}; color: {muted}; border: 1px solid {border}; border-radius: 3px;"
        )
        self.source_caption.setStyleSheet(f"color: {muted}; font-size: 11px;")
        self.status_summary.setStyleSheet(f"font-weight: 600; color: {text};")

    def set_session(self, session: Any) -> None:
        self._session = session
        self.refresh_ocr_label()
        if self._job is None:
            self._sources = _discover_session_photos(session)
            self._reload_sources()
        self.refresh_items()

    def set_import_job(self, job: Any, *, session: Any = None) -> None:
        self._job = job
        if session is not None:
            self._session = session
        self.refresh_ocr_label()
        sources = _discover_job_sources(job) if job is not None else []
        if not sources and self._session is not None:
            sources = _discover_session_photos(self._session)
        self._sources = sources
        self._reload_sources()
        self.refresh_items()

    def current_source_pixmap(self) -> QPixmap:
        return self._source_pixmap

    def current_source_path(self) -> Path | None:
        idx = self.source_selector.currentIndex()
        if 0 <= idx < len(self._sources):
            return self._sources[idx][1]
        if self._sources:
            return self._sources[0][1]
        return None

    def last_capture_ocr(self) -> Any:
        return self._last_capture_ocr

    def last_crop_ocr(self) -> Any:
        return self._last_crop_ocr

    def run_capture_page_ocr(
        self,
        image: Any = None,
        *,
        page_kind: str = "auto",
        deskew: bool = False,
        min_confidence: float = 0.5,
    ) -> Any:
        """Read the active Capture source page through ``panelcad.ocr.capture``."""

        from panelcad.importer.capture_ocr import capture_read_page

        target = image if image is not None else self.current_source_path()
        if target is None:
            return None
        read = capture_read_page(
            target,
            page_kind=page_kind,  # type: ignore[arg-type]
            deskew=deskew,
            min_confidence=min_confidence,
        )
        self._last_capture_ocr = read
        self.ocr_label.setText(f"OCR backend: {active_backend()} — {read.summary_text()}")
        self.capture_ocr_completed.emit(read)
        return read

    def run_capture_crop_ocr(
        self,
        image: Any = None,
        *,
        kind: str = "auto",
        box: tuple[int, int, int, int] | None = None,
        deskew: bool = True,
        min_confidence: float = 0.5,
    ) -> Any:
        """Read a photo/tag crop through ``panelcad.ocr.capture``."""

        from panelcad.importer.capture_ocr import capture_read_crop

        target = image if image is not None else self.current_source_path()
        if target is None:
            return None
        read = capture_read_crop(
            target,
            kind=kind,  # type: ignore[arg-type]
            box=box,
            deskew=deskew,
            min_confidence=min_confidence,
        )
        self._last_crop_ocr = read
        self.ocr_label.setText(f"OCR backend: {active_backend()} — {read.summary_text()}")
        return read

    def _reload_sources(self) -> None:
        self.source_selector.blockSignals(True)
        self.source_selector.clear()
        for label, path in self._sources:
            self.source_selector.addItem(label, str(path))
        self.source_selector.blockSignals(False)
        if self._sources:
            self._show_source_path(self._sources[0][1])
        else:
            self._source_pixmap = QPixmap()
            self.source_preview.setPixmap(QPixmap())
            self.source_preview.setText(
                "Import a print PDF/image or load panel photos\nto view the source beside the rebuilt sheet."
            )
            self._set_source_caption("No source loaded")

    def full_source_caption(self) -> str:
        return self._source_caption_full

    def _set_source_caption(self, full_text: str) -> None:
        self._source_caption_full = str(full_text or "")
        self.source_caption.setToolTip(self._source_caption_full)
        self._update_source_caption_elided()

    def _update_source_caption_elided(self) -> None:
        avail = self.source_caption.width() - 4
        if avail < 60:
            avail = max(120, self.width() - 20)
        elided = self.source_caption.fontMetrics().elidedText(
            self._source_caption_full,
            Qt.TextElideMode.ElideMiddle,
            avail,
        )
        self.source_caption.setText(elided)

    def _on_source_changed(self, index: int) -> None:
        if index < 0 or index >= len(self._sources):
            return
        self._show_source_path(self._sources[index][1])

    def _show_source_path(self, path: Path) -> None:
        pix = QPixmap(str(path))
        self._source_pixmap = pix
        if pix.isNull():
            self.source_preview.setPixmap(QPixmap())
            self.source_preview.setText(f"Cannot preview {path.name}")
            self._set_source_caption(str(path))
            return
        self._set_source_caption(f"{path.name}  ({pix.width()} × {pix.height()} px)")
        self._update_preview_scaled()

    def _update_preview_scaled(self) -> None:
        if self._source_pixmap.isNull():
            return
        target = self.source_preview.size()
        w = max(80, target.width() - 8)
        h = max(80, target.height() - 8)
        scaled = self._source_pixmap.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.source_preview.setText("")
        self.source_preview.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview_scaled()
        self._update_source_caption_elided()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_source_caption_elided()

    def refresh_items(self) -> None:
        self.needs_info_list.clear()
        total = 0
        flagged_count = 0
        if self._job is not None:
            items = list(self._job.review_items() or [])
            total = len(items)
            for idx, item in enumerate(items):
                if not _is_flagged_item(item):
                    continue
                flagged_count += 1
                kind = str(item.get("kind") or "item")
                text = str(item.get("text") or ("unreadable" if item.get("unreadable") else "—"))
                conf = float(item.get("confidence") or 0.0)
                status = str(item.get("status") or "pending")
                row = QListWidgetItem(f"[{status}] {kind}: {text} ({conf:.2f})")
                row.setData(Qt.ItemDataRole.UserRole, idx)
                self.needs_info_list.addItem(row)
        if self._session is not None:
            recon = getattr(self._session.project, "reconstruct", None)
            if recon is not None:
                for item in getattr(recon, "items", None) or []:
                    if not getattr(item, "needs_info", False) and str(getattr(item, "status", "")) == "confirmed":
                        continue
                    flagged_count += 1
                    total += 1
                    label = str(getattr(item, "tag", "") or getattr(item, "label_text", "") or getattr(item, "id", "item"))
                    row = QListWidgetItem(f"[photo] {label}: needs confirmation")
                    row.setData(Qt.ItemDataRole.UserRole, -1)
                    self.needs_info_list.addItem(row)
        self.status_summary.setText(
            f"Review items: {total} total, {flagged_count} unconfirmed / needs-info"
        )
        if flagged_count == 0 and total > 0:
            self.needs_info_list.addItem("All extracted items are confirmed.")
        elif total == 0:
            self.needs_info_list.addItem("No capture items loaded yet.")

    def _on_needs_row_changed(self, row_index: int) -> None:
        item = self.needs_info_list.item(row_index)
        if item is None:
            return
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, int) and idx >= 0:
            self.review_item_selected.emit(idx)


class CameraCheckDialog(QDialog):
    """Run ``Session.camera_check_run`` against a panel_layout sheet and photo."""

    def __init__(self, session: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cameraCheckDialog")
        self.setWindowTitle("Camera Check")
        self.resize(520, 380)
        self._session = session

        root = QVBoxLayout(self)
        form = QFormLayout()
        self.sheet_combo = QComboBox()
        self.sheet_combo.setObjectName("cameraCheckSheet")
        for sheet in session.project.sheets:
            if sheet.kind == "panel_layout":
                self.sheet_combo.addItem(f"{sheet.title or sheet.id} ({sheet.id})", sheet.id)
        form.addRow("Panel layout sheet:", self.sheet_combo)

        photo_row = QHBoxLayout()
        self.photo_edit = QLineEdit()
        self.photo_edit.setObjectName("cameraCheckPhoto")
        self.photo_edit.setPlaceholderText("Select backplate photo (PNG / JPEG)...")
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse_photo)
        photo_row.addWidget(self.photo_edit, 1)
        photo_row.addWidget(browse)
        form.addRow("Photo:", photo_row)
        root.addLayout(form)

        self.run_btn = QPushButton("Run Camera Check")
        self.run_btn.setObjectName("cameraCheckRun")
        self.run_btn.clicked.connect(self._run_check)
        root.addWidget(self.run_btn)

        self.output = QPlainTextEdit()
        self.output.setObjectName("cameraCheckOutput")
        self.output.setReadOnly(True)
        if self.sheet_combo.count() == 0:
            self.output.setPlainText("Add or build a panel_layout sheet before running Camera Check.")
            self.run_btn.setEnabled(False)
        else:
            self.output.setPlainText("Choose a backplate photo and click Run Camera Check.")
        root.addWidget(self.output, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)

    def _browse_photo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select backplate photo",
            self.photo_edit.text().strip(),
            "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)",
        )
        if path:
            self.photo_edit.setText(path)

    def _run_check(self) -> None:
        sheet_id = str(self.sheet_combo.currentData() or "")
        photo = self.photo_edit.text().strip()
        if not sheet_id or not photo:
            self.output.setPlainText("Select both a panel layout sheet and a photo file.")
            return
        try:
            summary = self._session.camera_check_run(sheet_id, photo)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            self.output.setPlainText(f"Camera Check failed: {exc}")
            return
        import json

        self.output.setPlainText(json.dumps(summary, indent=2, default=str))
