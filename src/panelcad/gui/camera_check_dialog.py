"""Visual Camera Check dialog with reality overlay, verdict banner, device table, and manual 4-corner alignment."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

_CORNER_ORDER: tuple[str, ...] = ("TL", "TR", "BR", "BL")
_CORNER_LABELS: dict[str, str] = {
    "TL": "Top-Left (TL)",
    "TR": "Top-Right (TR)",
    "BR": "Bottom-Right (BR)",
    "BL": "Bottom-Left (BL)",
}

_VERDICT_STYLES: dict[str, tuple[str, str, str]] = {
    # verdict -> (pill text, background hex, foreground hex)
    "PASS": ("PASS", "#15803d", "#ffffff"),
    "FAIL": ("FAIL", "#b91c1c", "#ffffff"),
    "WARN": ("WARN", "#d97706", "#111827"),
    "UNRESOLVED": ("UNRESOLVED", "#d97706", "#111827"),
    "NOT_REGISTERED": ("UNRESOLVED", "#b45309", "#ffffff"),
    "READY": ("READY", "#334155", "#f8fafc"),
    "ERROR": ("FAIL", "#991b1b", "#ffffff"),
}

_STATUS_CELL_COLORS: dict[str, tuple[str, str]] = {
    # status -> (bg hex, fg hex)
    "OK": ("#dcfce7", "#14532d"),
    "WARN": ("#fef3c7", "#78350f"),
    "FAIL": ("#fee2e2", "#7f1d1d"),
    "MISSING": ("#fae8ff", "#701a75"),
    "UNRESOLVED_ALONG_ROW": ("#e2e8f0", "#334155"),
}


class CameraOverlayView(QWidget):
    """Smooth-scaling overlay/photo preview canvas with optional 4-corner manual picking."""

    corner_picked = Signal(str, float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cameraCheckOverlayView")
        self.setMinimumSize(460, 360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._photo_pixmap = QPixmap()
        self._overlay_pixmap = QPixmap()
        self._show_overlay = False
        self._pick_mode = False
        self._manual_corners: dict[str, tuple[float, float]] = {}
        self._placeholder = "Choose a backplate photo and click Run Camera Check."

    def set_placeholder(self, text: str) -> None:
        self._placeholder = str(text or "")
        self.update()

    def set_raw_photo(self, pixmap: QPixmap) -> None:
        self._photo_pixmap = QPixmap(pixmap) if not pixmap.isNull() else QPixmap()
        self._show_overlay = False
        self.update()

    def set_overlay_pixmap(self, pixmap: QPixmap) -> None:
        self._overlay_pixmap = QPixmap(pixmap) if not pixmap.isNull() else QPixmap()
        self._show_overlay = not self._overlay_pixmap.isNull()
        self.update()

    def clear_overlay(self) -> None:
        self._overlay_pixmap = QPixmap()
        self._show_overlay = False
        self.update()

    def active_pixmap(self) -> QPixmap:
        if self._show_overlay and not self._pick_mode and not self._overlay_pixmap.isNull():
            return self._overlay_pixmap
        if not self._photo_pixmap.isNull():
            return self._photo_pixmap
        return self._overlay_pixmap

    def pixmap(self) -> QPixmap:
        return self.active_pixmap()

    def overlay_pixmap(self) -> QPixmap:
        return self._overlay_pixmap

    def set_pick_mode(self, enabled: bool) -> None:
        self._pick_mode = bool(enabled)
        self.setCursor(
            Qt.CursorShape.CrossCursor if self._pick_mode else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def set_manual_corners(self, corners: dict[str, tuple[float, float]]) -> None:
        self._manual_corners = {
            k: (float(v[0]), float(v[1])) for k, v in corners.items() if k in _CORNER_ORDER
        }
        self.update()

    def next_corner_key(self) -> str:
        for key in _CORNER_ORDER:
            if key not in self._manual_corners:
                return key
        return _CORNER_ORDER[0]

    def _draw_rect_for(self, pix: QPixmap) -> QRectF:
        if pix.isNull() or pix.width() <= 0 or pix.height() <= 0:
            return QRectF()
        avail = self.contentsRect().adjusted(8, 8, -8, -8)
        if avail.width() <= 0 or avail.height() <= 0:
            return QRectF()
        scaled = pix.size()
        scaled.scale(avail.size(), Qt.AspectRatioMode.KeepAspectRatio)
        ox = avail.x() + (avail.width() - scaled.width()) / 2.0
        oy = avail.y() + (avail.height() - scaled.height()) / 2.0
        return QRectF(ox, oy, float(scaled.width()), float(scaled.height()))

    def _widget_to_photo_px(self, pos: QPointF) -> tuple[float, float] | None:
        pix = self._photo_pixmap
        if pix.isNull() or pix.width() <= 0 or pix.height() <= 0:
            return None
        rect = self._draw_rect_for(pix)
        if rect.isEmpty() or not rect.contains(pos):
            return None
        px = (pos.x() - rect.x()) * (pix.width() / rect.width())
        py = (pos.y() - rect.y()) * (pix.height() / rect.height())
        px = max(0.0, min(float(pix.width() - 1), px))
        py = max(0.0, min(float(pix.height() - 1), py))
        return (px, py)

    def simulate_click_photo_px(self, x_px: float, y_px: float) -> str | None:
        """Programmatically pick the next manual corner at raw photo pixel coordinates."""
        if not self._pick_mode:
            return None
        corner = self.next_corner_key()
        if len(self._manual_corners) >= 4:
            self._manual_corners.clear()
            corner = _CORNER_ORDER[0]
        self._manual_corners[corner] = (float(x_px), float(y_px))
        self.corner_picked.emit(corner, float(x_px), float(y_px))
        self.update()
        return corner

    def mousePressEvent(self, event) -> None:
        if self._pick_mode and event.button() == Qt.MouseButton.LeftButton:
            pt = self._widget_to_photo_px(event.position())
            if pt is not None:
                self.simulate_click_photo_px(pt[0], pt[1])
                return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        frame = self.rect().adjusted(0, 0, -1, -1)
        painter.fillRect(frame, QColor("#0f172a"))
        painter.setPen(QPen(QColor("#334155"), 1))
        painter.drawRect(frame)

        pix = self.active_pixmap()
        if pix.isNull():
            painter.setPen(QColor("#94a3b8"))
            painter.drawText(
                frame.adjusted(16, 16, -16, -16),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._placeholder,
            )
            painter.end()
            return

        target = self._draw_rect_for(pix)
        scaled = pix.scaled(
            int(round(target.width())),
            int(round(target.height())),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawPixmap(int(round(target.x())), int(round(target.y())), scaled)

        if self._pick_mode and self._manual_corners and not self._photo_pixmap.isNull():
            sx = target.width() / max(1.0, float(self._photo_pixmap.width()))
            sy = target.height() / max(1.0, float(self._photo_pixmap.height()))
            ordered_pts: list[tuple[str, QPointF]] = []
            for key in _CORNER_ORDER:
                if key in self._manual_corners:
                    px, py = self._manual_corners[key]
                    ordered_pts.append((key, QPointF(target.x() + px * sx, target.y() + py * sy)))

            if len(ordered_pts) >= 2:
                painter.setPen(QPen(QColor("#38bdf8"), 2, Qt.PenStyle.DashLine))
                for idx in range(len(ordered_pts) - 1):
                    painter.drawLine(ordered_pts[idx][1], ordered_pts[idx + 1][1])
                if len(ordered_pts) == 4:
                    painter.drawLine(ordered_pts[3][1], ordered_pts[0][1])

            font = QFont(self.font())
            font.setBold(True)
            font.setPointSize(9)
            painter.setFont(font)
            for idx, (key, pt) in enumerate(ordered_pts, start=1):
                painter.setPen(QPen(QColor("#0f172a"), 4))
                painter.drawEllipse(pt, 8.0, 8.0)
                painter.setPen(QPen(QColor("#22c55e"), 2))
                painter.drawEllipse(pt, 8.0, 8.0)
                painter.drawLine(QPointF(pt.x() - 12, pt.y()), QPointF(pt.x() + 12, pt.y()))
                painter.drawLine(QPointF(pt.x(), pt.y() - 12), QPointF(pt.x(), pt.y() + 12))
                badge = QRectF(pt.x() + 10, pt.y() - 12, 46, 18)
                painter.fillRect(badge, QColor(15, 23, 42, 220))
                painter.setPen(QPen(QColor("#22c55e"), 1))
                painter.drawRect(badge)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, f"{idx}:{key}")

        painter.end()


def _fmt_mm(val: Any, *, signed: bool = False) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "-"
    return f"{num:+.2f}" if signed else f"{num:.2f}"


class CameraCheckDialog(QDialog):
    """Run ``Session.camera_check_run`` against a panel_layout sheet and photo with visual overlay."""

    def __init__(self, session: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("cameraCheckDialog")
        self.setWindowTitle("Camera Check - Reality Overlay")
        self.resize(1160, 760)
        self.setMinimumSize(860, 580)
        self._session = session
        self._last_summary: dict[str, Any] | None = None
        self._overlay_path: Path | None = None
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._manual_taps: dict[str, dict[str, Any]] = {}
        self._run_seq = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Row 1: Sheet, Stage, Photo picker, Run button
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        input_row.addWidget(QLabel("Sheet:"))
        self.sheet_combo = QComboBox()
        self.sheet_combo.setObjectName("cameraCheckSheet")
        self.sheet_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.sheet_combo.setMinimumContentsLength(16)
        self.sheet_combo.setMinimumWidth(150)
        for sheet in session.project.sheets:
            if sheet.kind == "panel_layout":
                self.sheet_combo.addItem(f"{sheet.title or sheet.id} ({sheet.id})", sheet.id)
        input_row.addWidget(self.sheet_combo)

        input_row.addWidget(QLabel("Stage:"))
        self.stage_combo = QComboBox()
        self.stage_combo.setObjectName("cameraCheckStage")
        self.stage_combo.addItem("Before wiring", "before")
        self.stage_combo.addItem("After wiring", "after")
        input_row.addWidget(self.stage_combo)

        input_row.addWidget(QLabel("Photo:"))
        self.photo_edit = QLineEdit()
        self.photo_edit.setObjectName("cameraCheckPhoto")
        self.photo_edit.setMinimumWidth(220)
        self.photo_edit.setPlaceholderText("Select backplate photo (PNG / JPEG)...")
        self.photo_edit.textChanged.connect(self._on_photo_text_changed)
        input_row.addWidget(self.photo_edit, 1)

        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.setObjectName("cameraCheckBrowse")
        self.browse_btn.clicked.connect(self._browse_photo)
        input_row.addWidget(self.browse_btn)

        self.run_btn = QPushButton("Run Camera Check")
        self.run_btn.setObjectName("cameraCheckRun")
        self.run_btn.setStyleSheet(
            "QPushButton { font-weight: 700; padding: 5px 14px; "
            "background: #2563eb; color: #ffffff; border-radius: 4px; }"
            "QPushButton:disabled { background: #64748b; color: #e2e8f0; }"
        )
        self.run_btn.clicked.connect(self._run_check)
        input_row.addWidget(self.run_btn)
        root.addLayout(input_row)

        # Row 2: Manual 4-corner alignment + overlay actions
        tools_row = QHBoxLayout()
        tools_row.setSpacing(6)
        self.manual_align_btn = QPushButton("Manual 4-Corner Align")
        self.manual_align_btn.setObjectName("cameraCheckManualAlign")
        self.manual_align_btn.setCheckable(True)
        self.manual_align_btn.toggled.connect(self._on_manual_align_toggled)
        tools_row.addWidget(self.manual_align_btn)

        tools_row.addWidget(QLabel("Corners:"))
        self.tap_kind_combo = QComboBox()
        self.tap_kind_combo.setObjectName("cameraCheckTapKind")
        self.tap_kind_combo.addItem("Corner Holes (auto-snap)", "hole")
        self.tap_kind_combo.addItem("Backplate Corners", "plate_corner")
        self.tap_kind_combo.currentIndexChanged.connect(self._on_tap_kind_changed)
        tools_row.addWidget(self.tap_kind_combo)

        self.clear_corners_btn = QPushButton("Clear Corners")
        self.clear_corners_btn.setObjectName("cameraCheckClearCorners")
        self.clear_corners_btn.setEnabled(False)
        self.clear_corners_btn.clicked.connect(self.clear_manual_taps)
        tools_row.addWidget(self.clear_corners_btn)

        self.manual_hint_label = QLabel("Auto-registration enabled (or click Manual 4-Corner Align).")
        self.manual_hint_label.setObjectName("cameraCheckManualHint")
        self.manual_hint_label.setStyleSheet("color: #64748b; font-size: 11px;")
        tools_row.addWidget(self.manual_hint_label, 1)

        self.save_overlay_btn = QPushButton("Save Overlay...")
        self.save_overlay_btn.setObjectName("cameraCheckSaveOverlay")
        self.save_overlay_btn.setEnabled(False)
        self.save_overlay_btn.clicked.connect(self._on_save_overlay)
        tools_row.addWidget(self.save_overlay_btn)

        self.open_overlay_btn = QPushButton("Open Overlay")
        self.open_overlay_btn.setObjectName("cameraCheckOpenOverlay")
        self.open_overlay_btn.setEnabled(False)
        self.open_overlay_btn.clicked.connect(self._on_open_overlay)
        tools_row.addWidget(self.open_overlay_btn)
        root.addLayout(tools_row)

        # Top verdict banner
        self.verdict_banner = QFrame()
        self.verdict_banner.setObjectName("cameraCheckVerdictBanner")
        self.verdict_banner.setStyleSheet(
            "QFrame#cameraCheckVerdictBanner { background: #0f172a; border: 1px solid #334155; border-radius: 6px; }"
        )
        banner_layout = QHBoxLayout(self.verdict_banner)
        banner_layout.setContentsMargins(10, 8, 10, 8)
        banner_layout.setSpacing(12)

        self.verdict_pill = QLabel("READY")
        self.verdict_pill.setObjectName("cameraCheckVerdictPill")
        self.verdict_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.verdict_pill.setMinimumWidth(116)
        self.verdict_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        banner_layout.addWidget(self.verdict_pill)

        banner_meta = QVBoxLayout()
        banner_meta.setContentsMargins(0, 0, 0, 0)
        banner_meta.setSpacing(2)

        self.counts_label = QLabel("OK: 0  |  WARN: 0  |  FAIL: 0  |  MISSING: 0  |  UNRESOLVED: 0")
        self.counts_label.setObjectName("cameraCheckCounts")
        self.counts_label.setStyleSheet("color: #f8fafc; font-weight: 700; font-size: 12px;")
        self.counts_label.setWordWrap(True)
        banner_meta.addWidget(self.counts_label)

        self.reg_meta_label = QLabel("Registration: not run yet")
        self.reg_meta_label.setObjectName("cameraCheckRegMeta")
        self.reg_meta_label.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        self.reg_meta_label.setWordWrap(True)
        banner_meta.addWidget(self.reg_meta_label)

        self.warnings_label = QLabel("")
        self.warnings_label.setObjectName("cameraCheckWarnings")
        self.warnings_label.setStyleSheet("color: #fde047; font-size: 11px; font-weight: 600;")
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setVisible(False)
        banner_meta.addWidget(self.warnings_label)

        banner_layout.addLayout(banner_meta, 1)
        root.addWidget(self.verdict_banner)

        # Main splitter: visual overlay preview (left) + Device Results / Raw JSON tabs (right)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        self.overlay_view = CameraOverlayView()
        self.overlay_view.corner_picked.connect(self._on_corner_picked)
        self.splitter.addWidget(self.overlay_view)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("cameraCheckTabs")
        self.tabs.setMinimumWidth(440)

        self.device_table = QTableWidget(0, 6)
        self.device_table.setObjectName("cameraCheckDeviceTable")
        self.device_table.setHorizontalHeaderLabels(
            ["Ref", "Status", "dx mm", "dy mm", "offset mm", "Note"]
        )
        self.device_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.device_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.device_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.device_table.setAlternatingRowColors(True)
        self.device_table.verticalHeader().setVisible(False)
        header = self.device_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.device_table, "Device Results")

        self.output = QPlainTextEdit()
        self.output.setObjectName("cameraCheckOutput")
        self.output.setReadOnly(True)
        mono = QFont("Consolas", 9)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.output.setFont(mono)
        self.tabs.addTab(self.output, "Raw JSON")

        self.splitter.addWidget(self.tabs)
        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 4)
        self.splitter.setSizes([660, 500])
        root.addWidget(self.splitter, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)

        self._set_verdict_pill("READY")
        if self.sheet_combo.count() == 0:
            msg = "Add or build a panel_layout sheet before running Camera Check."
            self.output.setPlainText(msg)
            self.overlay_view.set_placeholder(msg)
            self.run_btn.setEnabled(False)
            self.manual_align_btn.setEnabled(False)
        else:
            self.output.setPlainText("Choose a backplate photo and click Run Camera Check.")

    def _set_verdict_pill(self, verdict: str, *, custom_text: str | None = None) -> None:
        key = str(verdict or "READY").upper()
        pill_text, bg, fg = _VERDICT_STYLES.get(key, ("UNRESOLVED", "#d97706", "#111827"))
        self.verdict_pill.setText(custom_text or pill_text)
        self.verdict_pill.setStyleSheet(
            f"background: {bg}; color: {fg}; font-weight: 800; font-size: 14px; "
            f"padding: 8px 14px; border-radius: 5px;"
        )

    def _browse_photo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select backplate photo",
            self.photo_edit.text().strip(),
            "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)",
        )
        if path:
            self.photo_edit.setText(path)

    def _on_photo_text_changed(self, text: str) -> None:
        path = Path(text.strip()) if text.strip() else None
        if path is not None and path.is_file():
            pix = QPixmap(str(path))
            if not pix.isNull():
                self._manual_taps.clear()
                self.overlay_view.set_manual_corners({})
                self.overlay_view.clear_overlay()
                self.overlay_view.set_raw_photo(pix)
                self.clear_corners_btn.setEnabled(False)
                self.save_overlay_btn.setEnabled(False)
                self.open_overlay_btn.setEnabled(False)
                self._update_manual_hint()

    def _on_tap_kind_changed(self, _index: int) -> None:
        kind = str(self.tap_kind_combo.currentData() or "hole")
        for tap in self._manual_taps.values():
            tap["kind"] = kind
        self._update_manual_hint()

    def _on_manual_align_toggled(self, checked: bool) -> None:
        if checked:
            photo_txt = self.photo_edit.text().strip()
            if photo_txt and Path(photo_txt).is_file():
                pix = QPixmap(photo_txt)
                if not pix.isNull():
                    self.overlay_view.set_raw_photo(pix)
            self.overlay_view.set_pick_mode(True)
        else:
            self.overlay_view.set_pick_mode(False)
            if not self.overlay_view.overlay_pixmap().isNull():
                self.overlay_view.set_overlay_pixmap(self.overlay_view.overlay_pixmap())
        self._update_manual_hint()

    def _on_corner_picked(self, corner: str, x_px: float, y_px: float) -> None:
        kind = str(self.tap_kind_combo.currentData() or "hole")
        if len(self._manual_taps) >= 4 and corner == _CORNER_ORDER[0]:
            self._manual_taps.clear()
        self._manual_taps[corner] = {
            "corner": corner,
            "kind": kind,
            "x_px": round(float(x_px), 2),
            "y_px": round(float(y_px), 2),
        }
        self.clear_corners_btn.setEnabled(bool(self._manual_taps))
        self._update_manual_hint()

    def _update_manual_hint(self) -> None:
        count = len(self._manual_taps)
        if self.manual_align_btn.isChecked():
            if count < 4:
                nxt = self.overlay_view.next_corner_key()
                self.manual_hint_label.setText(
                    f"Pick corner {count + 1}/4: {_CORNER_LABELS[nxt]} on the photo."
                )
                self.manual_hint_label.setStyleSheet("color: #2563eb; font-size: 11px; font-weight: 700;")
            else:
                self.manual_hint_label.setText(
                    "4 corners set (TL, TR, BR, BL). Click Run Camera Check to register with manual corners."
                )
                self.manual_hint_label.setStyleSheet("color: #15803d; font-size: 11px; font-weight: 700;")
        elif count == 4:
            self.manual_hint_label.setText(
                "Using 4 manual corners (TL, TR, BR, BL). Click Clear Corners for auto-registration."
            )
            self.manual_hint_label.setStyleSheet("color: #15803d; font-size: 11px; font-weight: 600;")
        elif count > 0:
            self.manual_hint_label.setText(
                f"{count}/4 manual corners picked. Toggle Manual 4-Corner Align to finish or Clear Corners."
            )
            self.manual_hint_label.setStyleSheet("color: #b45309; font-size: 11px; font-weight: 600;")
        else:
            self.manual_hint_label.setText("Auto-registration enabled (or click Manual 4-Corner Align).")
            self.manual_hint_label.setStyleSheet("color: #64748b; font-size: 11px;")

    def set_manual_taps(self, taps: list[dict[str, Any]]) -> None:
        """Programmatically set manual corner taps (list of dicts with corner, kind, x_px, y_px)."""
        self._manual_taps.clear()
        coords: dict[str, tuple[float, float]] = {}
        for item in taps:
            corner = str(item.get("corner") or "")
            if corner not in _CORNER_ORDER:
                continue
            kind = str(item.get("kind") or self.tap_kind_combo.currentData() or "hole")
            x_px = float(item["x_px"])
            y_px = float(item["y_px"])
            self._manual_taps[corner] = {
                "corner": corner,
                "kind": kind,
                "x_px": x_px,
                "y_px": y_px,
            }
            coords[corner] = (x_px, y_px)
        self.overlay_view.set_manual_corners(coords)
        self.clear_corners_btn.setEnabled(bool(self._manual_taps))
        self._update_manual_hint()

    def manual_taps(self) -> list[dict[str, Any]]:
        return [dict(self._manual_taps[k]) for k in _CORNER_ORDER if k in self._manual_taps]

    def clear_manual_taps(self) -> None:
        self._manual_taps.clear()
        self.overlay_view.set_manual_corners({})
        self.clear_corners_btn.setEnabled(False)
        self._update_manual_hint()

    def last_summary(self) -> dict[str, Any] | None:
        return self._last_summary

    def overlay_pixmap(self) -> QPixmap:
        return self.overlay_view.overlay_pixmap()

    def overlay_path(self) -> Path | None:
        return self._overlay_path

    def save_overlay_to_path(self, dest: Path | str) -> Path:
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        if self._overlay_path is not None and self._overlay_path.is_file():
            shutil.copyfile(self._overlay_path, target)
            return target
        pix = self.overlay_view.overlay_pixmap()
        if pix.isNull() or not pix.save(str(target), "PNG"):
            raise RuntimeError("No Camera Check overlay image is available to save.")
        return target

    def _on_save_overlay(self) -> None:
        if self._overlay_path is None and self.overlay_view.overlay_pixmap().isNull():
            return
        sheet_id = str(self.sheet_combo.currentData() or "panel")
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "Save Camera Check Overlay",
            f"camera-check-{sheet_id}-overlay.png",
            "PNG Images (*.png)",
        )
        if not chosen:
            return
        try:
            self.save_overlay_to_path(chosen)
        except (OSError, RuntimeError) as exc:
            self.warnings_label.setText(f"Could not save overlay: {exc}")
            self.warnings_label.setVisible(True)

    def _on_open_overlay(self) -> None:
        if self._overlay_path is not None and self._overlay_path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._overlay_path)))

    def _populate_results(self, summary: dict[str, Any], overlay_file: Path | None) -> None:
        self._last_summary = summary
        verdict = str(summary.get("verdict") or "NOT_REGISTERED").upper()
        counts = summary.get("counts") or {}
        n_ok = int(counts.get("OK", 0))
        n_warn = int(counts.get("WARN", 0))
        n_fail = int(counts.get("FAIL", 0))
        n_miss = int(counts.get("MISSING", 0))
        n_unres = int(counts.get("UNRESOLVED_ALONG_ROW", 0))

        if verdict == "WARN" and n_warn == 0 and n_unres > 0:
            self._set_verdict_pill("UNRESOLVED", custom_text="WARN / UNRESOLVED")
        elif verdict == "NOT_REGISTERED":
            self._set_verdict_pill("NOT_REGISTERED", custom_text="UNRESOLVED")
        else:
            self._set_verdict_pill(verdict)

        self.counts_label.setText(
            f"OK: {n_ok}  |  WARN: {n_warn}  |  FAIL: {n_fail}  |  "
            f"MISSING: {n_miss}  |  UNRESOLVED: {n_unres}"
        )

        reg = summary.get("registration") or {}
        lens_applied = bool(summary.get("lens_applied"))
        lens_name = str(summary.get("lens_name") or "").strip()
        lens_txt = f"Lens: {lens_name or 'calibrated'}" if lens_applied else "Lens: uncalibrated"
        if reg.get("ok"):
            method = str(reg.get("method") or "auto")
            quality = str(reg.get("quality") or "")
            unc = reg.get("uncertainty_mm")
            unc_txt = f"+/- {float(unc):.2f} mm" if unc is not None else "n/a"
            q_part = f", {quality}" if quality else ""
            self.reg_meta_label.setText(
                f"Registration: {method} ({unc_txt}{q_part})  |  {lens_txt}"
            )
        else:
            reason = str(reg.get("reason") or "registration failed")
            failed = reg.get("failed_corners") or []
            f_part = f" [failed: {', '.join(str(c) for c in failed)}]" if failed else ""
            self.reg_meta_label.setText(
                f"Registration: FAILED - {reason}{f_part}  |  {lens_txt}"
            )

        warnings = [str(w).strip() for w in (summary.get("warnings") or []) if str(w).strip()]
        if not reg.get("ok"):
            hint = (
                "Auto-registration failed. Click 'Manual 4-Corner Align', pick TL, TR, BR, BL "
                "on the photo, and click Run Camera Check."
            )
            if hint not in warnings:
                warnings.append(hint)
        if warnings:
            self.warnings_label.setText("Warning: " + "  |  ".join(warnings))
            self.warnings_label.setVisible(True)
        else:
            self.warnings_label.setText("")
            self.warnings_label.setVisible(False)

        # Populate Device Results table
        devices = list(summary.get("devices") or [])
        self.device_table.setRowCount(len(devices))
        for row_idx, dev in enumerate(devices):
            ref = str(dev.get("ref") or "")
            status = str(dev.get("status") or "")
            dx_txt = _fmt_mm(dev.get("dx_mm"), signed=True)
            dy_txt = _fmt_mm(dev.get("dy_mm"), signed=True)
            off_txt = _fmt_mm(dev.get("offset_mm"), signed=False)
            note = str(dev.get("note") or "")

            values = [ref, status, dx_txt, dy_txt, off_txt, note]
            for col_idx, val in enumerate(values):
                item = QTableWidgetItem(val)
                if col_idx in (2, 3, 4):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                elif col_idx == 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    bg_hex, fg_hex = _STATUS_CELL_COLORS.get(status, ("#e2e8f0", "#1e293b"))
                    item.setBackground(QColor(bg_hex))
                    item.setForeground(QColor(fg_hex))
                    bold_font = QFont(self.font())
                    bold_font.setBold(True)
                    item.setFont(bold_font)
                elif col_idx == 0:
                    bold_font = QFont(self.font())
                    bold_font.setBold(True)
                    item.setFont(bold_font)
                if note and col_idx == 5:
                    item.setToolTip(note)
                self.device_table.setItem(row_idx, col_idx, item)

        self.output.setPlainText(json.dumps(summary, indent=2, default=str))

        if overlay_file is not None and overlay_file.is_file():
            self._overlay_path = overlay_file
            pix = QPixmap(str(overlay_file))
            if not pix.isNull():
                if self.manual_align_btn.isChecked():
                    self.manual_align_btn.blockSignals(True)
                    self.manual_align_btn.setChecked(False)
                    self.manual_align_btn.blockSignals(False)
                    self.overlay_view.set_pick_mode(False)
                self.overlay_view.set_overlay_pixmap(pix)
                self.save_overlay_btn.setEnabled(True)
                self.open_overlay_btn.setEnabled(True)

        self.tabs.setCurrentIndex(0)
        self._update_manual_hint()

    def run_check(self) -> dict[str, Any] | None:
        """Execute Camera Check on the selected sheet and photo and refresh UI."""
        sheet_id = str(self.sheet_combo.currentData() or "")
        photo = self.photo_edit.text().strip()
        if not sheet_id or not photo:
            msg = "Select both a panel layout sheet and a photo file."
            self.output.setPlainText(msg)
            self.warnings_label.setText(msg)
            self.warnings_label.setVisible(True)
            return None

        taps_arg: list[dict[str, Any]] | None = None
        if self._manual_taps:
            if len(self._manual_taps) != 4:
                msg = (
                    f"Manual alignment has {len(self._manual_taps)}/4 corners. "
                    "Pick all 4 corners (TL, TR, BR, BL) or click Clear Corners."
                )
                self.warnings_label.setText(msg)
                self.warnings_label.setVisible(True)
                return None
            taps_arg = self.manual_taps()

        if self._temp_dir is None:
            self._temp_dir = tempfile.TemporaryDirectory(prefix="panelcad_camera_check_")
        self._run_seq += 1
        run_dir = Path(self._temp_dir.name) / f"run_{self._run_seq}"
        run_dir.mkdir(parents=True, exist_ok=True)
        stage = str(self.stage_combo.currentData() or "before")

        try:
            summary = self._session.camera_check_run(
                sheet_id,
                photo,
                out_dir=run_dir,
                stage=stage,
                taps=taps_arg,
            )
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            self._set_verdict_pill("ERROR")
            self.reg_meta_label.setText("Registration: error")
            self.warnings_label.setText(f"Camera Check failed: {exc}")
            self.warnings_label.setVisible(True)
            self.output.setPlainText(f"Camera Check failed: {exc}")
            return None

        overlay_file = run_dir / "overlay.png"
        self._populate_results(summary, overlay_file if overlay_file.is_file() else None)
        return summary

    def _run_check(self) -> None:
        self.run_check()

    def _cleanup_temp(self) -> None:
        if self._temp_dir is not None:
            try:
                self._temp_dir.cleanup()
            except OSError:
                pass
            self._temp_dir = None

    def done(self, result: int) -> None:
        self._cleanup_temp()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._cleanup_temp()
        super().closeEvent(event)
