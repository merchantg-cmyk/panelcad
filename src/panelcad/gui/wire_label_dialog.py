"""File → Export → Wire Labels…."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from panelcad.io.wire_labels import (
    BRADY_NOTE,
    DYMO_NOTE,
    EPSON_NOTE,
    LABEL_PRESETS,
    PDF_NOTE,
    PTOUCH_NOTE,
)

_FORMATS = (
    ("csv", "CSV for a label program"),
    ("pdf", "PDF sheet of label cells"),
)

_TARGETS = (
    ("generic", "Generic CSV — copies and flag"),
    ("brady", "Brady Workstation / Express Labels"),
    ("ptouch", "P-touch Editor"),
    ("dymo", "DYMO ID"),
    ("epson", "Epson Label Editor"),
)

_SUMMARY = (
    "One label per wire number. Unknown or unreadable numbers print as ? and are flagged.\n"
    "CSV: generic keeps copies and a flag. Brady, P-touch, DYMO, and Epson repeat a row per sleeve.\n"
    "PDF: a letter sheet of cells at the tape or sleeve width."
)


def labels_doc_path() -> Path | None:
    """Repo copy of docs/wire-labels.md, when this file sits in the source tree."""

    path = Path(__file__).resolve().parents[3] / "docs" / "wire-labels.md"
    return path if path.is_file() else None


class WireLabelDialog(QDialog):
    """Format, vendor layout or sleeve size, and the label options."""

    def __init__(self, parent: QWidget | None = None, suggested: str | Path | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("wireLabelDialog")
        self.setWindowTitle("Export Wire Labels")
        self.setMinimumWidth(640)
        layout = QVBoxLayout(self)
        title = QLabel("Wire-number labels")
        font = title.font()
        font.setPointSize(11)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        self.summary = QLabel(_SUMMARY)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.details = QLabel('<a href="wire-labels">Details…</a>')
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.details.setToolTip("Open docs/wire-labels.md for the vendor notes.")
        self.details.linkActivated.connect(self._open_details)
        layout.addWidget(self.details)
        form = QFormLayout()
        self.format = QComboBox()
        self.format.setObjectName("wireLabelFormat")
        for value, label in _FORMATS:
            self.format.addItem(label, value)
        self.format.currentIndexChanged.connect(self._sync_format)
        form.addRow("File", self.format)
        self.target = QComboBox()
        self.target.setObjectName("wireLabelTarget")
        for value, label in _TARGETS:
            self.target.addItem(label, value)
        form.addRow("CSV layout", self.target)
        self.preset = QComboBox()
        self.preset.setObjectName("wireLabelPreset")
        for preset_id, label, _width, _length in LABEL_PRESETS:
            self.preset.addItem(label, preset_id)
        self.preset.setCurrentIndex(self.preset.findData("12mm"))
        form.addRow("Sleeve / tape", self.preset)
        self.per_end = QCheckBox("One label per wire end (two copies)")
        self.per_end.setObjectName("wireLabelPerEnd")
        form.addRow("", self.per_end)
        self.from_to = QCheckBox("Print from and to terminals")
        self.from_to.setObjectName("wireLabelFromTo")
        form.addRow("", self.from_to)
        self.copies = QSpinBox()
        self.copies.setObjectName("wireLabelCopies")
        self.copies.setRange(1, 99)
        self.copies.setValue(1)
        form.addRow("Copies", self.copies)
        self.sort = QCheckBox("Sort by wire number")
        self.sort.setObjectName("wireLabelSort")
        self.sort.setChecked(True)
        form.addRow("", self.sort)
        self.dedupe = QCheckBox("Dedupe labels that print the same text")
        self.dedupe.setObjectName("wireLabelDedupe")
        self.dedupe.setChecked(True)
        form.addRow("", self.dedupe)
        self.path = QLineEdit(str(suggested or "wire_labels.csv"))
        self.path.setObjectName("wireLabelPath")
        path_row = QHBoxLayout()
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        path_row.addWidget(self.path, 1)
        path_row.addWidget(browse)
        form.addRow("Path", path_row)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._sync_format()

    def _browse(self) -> None:
        kind = str(self.format.currentData() or "csv")
        if kind == "pdf":
            file_filter, suffix = "PDF (*.pdf)", ".pdf"
        else:
            file_filter, suffix = "CSV (*.csv)", ".csv"
        path, _chosen = QFileDialog.getSaveFileName(self, "Wire labels", self.path.text(), file_filter)
        if not path:
            return
        if not path.lower().endswith(suffix):
            path += suffix
        self.path.setText(path)

    def _sync_format(self) -> None:
        kind = str(self.format.currentData() or "csv")
        pdf = kind == "pdf"
        self.target.setEnabled(not pdf)
        self.preset.setEnabled(pdf)
        text = self.path.text().strip()
        if pdf and text.lower().endswith(".csv"):
            self.path.setText(text[:-4] + ".pdf")
        elif not pdf and text.lower().endswith(".pdf"):
            self.path.setText(text[:-4] + ".csv")

    def _open_details(self, _link: str = "") -> None:
        path = labels_doc_path()
        if path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            return
        QMessageBox.information(
            self,
            "Wire label formats",
            "\n\n".join((BRADY_NOTE, PTOUCH_NOTE, DYMO_NOTE, EPSON_NOTE, PDF_NOTE)),
        )

    def values(self) -> dict[str, object]:
        kind = str(self.format.currentData() or "csv")
        suffix = ".pdf" if kind == "pdf" else ".csv"
        path = self.path.text().strip() or f"wire_labels{suffix}"
        if not path.lower().endswith(suffix):
            path += suffix
        return {
            "path": path,
            "format": kind,
            "target": str(self.target.currentData() or "generic"),
            "preset": str(self.preset.currentData() or "12mm"),
            "per_end": self.per_end.isChecked(),
            "include_from_to": self.from_to.isChecked(),
            "copies": int(self.copies.value()),
            "sort": self.sort.isChecked(),
            "dedupe": self.dedupe.isChecked(),
        }
