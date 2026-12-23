"""Interactive read-only Troubleshoot inspector panel."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panelcad.core.troubleshoot import SYMPTOMS
from panelcad.core.troubleshoot_trace import search_project, trace_target
from panelcad.core.xref_index import QueryError


class TroubleshootInspectorPanel(QWidget):
    """Side panel for read-only interactive tracing, search, xrefs, From-To, and checklist."""

    highlight_requested = Signal(dict)
    sheet_jump_requested = Signal(str)
    open_full_walk_requested = Signal(str, str)
    status_message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("troubleshootInspectorPanel")
        self._session = None
        self._current_trace: dict[str, Any] | None = None
        self._search_hits: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.mode_banner = QLabel("READ-ONLY  —  Click a wire, terminal, PLC point, or device to trace across sheets.")
        self.mode_banner.setObjectName("troubleshootModeBanner")
        self.mode_banner.setWordWrap(True)
        root.addWidget(self.mode_banner)

        search_row = QHBoxLayout()
        search_row.setSpacing(4)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("troubleshootSearch")
        self.search_input.setPlaceholderText("Find wire #, device tag, terminal, or PLC I/O...")
        self.search_input.returnPressed.connect(self._on_search)
        self.search_button = QPushButton("Find")
        self.search_button.setObjectName("troubleshootSearchButton")
        self.search_button.clicked.connect(self._on_search)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("troubleshootClearButton")
        self.clear_button.clicked.connect(self.clear_trace)
        search_row.addWidget(self.search_input, 1)
        search_row.addWidget(self.search_button)
        search_row.addWidget(self.clear_button)
        root.addLayout(search_row)

        self.search_matches = QListWidget()
        self.search_matches.setObjectName("troubleshootSearchMatches")
        self.search_matches.setMaximumHeight(92)
        self.search_matches.hide()
        self.search_matches.itemClicked.connect(self._on_match_clicked)
        root.addWidget(self.search_matches)

        self.selected_label = QLabel("Selected: —")
        self.selected_label.setObjectName("troubleshootSelectedItem")
        self.selected_label.setWordWrap(True)
        root.addWidget(self.selected_label)

        self.net_info = QLabel("Net / wires: —\nSheets: —\nEndpoints: —")
        self.net_info.setObjectName("troubleshootNetInfo")
        self.net_info.setWordWrap(True)
        root.addWidget(self.net_info)

        self.plc_info = QLabel("")
        self.plc_info.setObjectName("troubleshootPlcInfo")
        self.plc_info.setWordWrap(True)
        self.plc_info.hide()
        root.addWidget(self.plc_info)

        xref_title = QLabel("Cross-References (Sheet / Zone)")
        xref_title.setObjectName("troubleshootXrefHeading")
        root.addWidget(xref_title)
        self.xref_table = QTableWidget(0, 5)
        self.xref_table.setObjectName("troubleshootXrefTable")
        self.xref_table.setHorizontalHeaderLabels(["Device / Ref", "Element", "Sheet", "Zone", "Wires"])
        self.xref_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.xref_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.xref_table.verticalHeader().setVisible(False)
        xhdr = self.xref_table.horizontalHeader()
        if xhdr is not None:
            xhdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            xhdr.setStretchLastSection(True)
        self.xref_table.cellClicked.connect(self._on_xref_clicked)
        root.addWidget(self.xref_table, 2)

        ft_title = QLabel("From-To Connections")
        ft_title.setObjectName("troubleshootFromToHeading")
        root.addWidget(ft_title)
        self.from_to_table = QTableWidget(0, 5)
        self.from_to_table.setObjectName("troubleshootFromToTable")
        self.from_to_table.setHorizontalHeaderLabels(["Wire #", "From", "To", "Sheet", "Crossing"])
        self.from_to_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.from_to_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.from_to_table.verticalHeader().setVisible(False)
        fhdr = self.from_to_table.horizontalHeader()
        if fhdr is not None:
            fhdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            fhdr.setStretchLastSection(True)
        root.addWidget(self.from_to_table, 2)

        chk_row = QHBoxLayout()
        chk_title = QLabel("Fault Checklist")
        chk_title.setObjectName("troubleshootChecklistHeading")
        self.symptom_combo = QComboBox()
        self.symptom_combo.setObjectName("troubleshootChecklistSymptom")
        for item in SYMPTOMS.values():
            self.symptom_combo.addItem(item["title"], item["id"])
        self.symptom_combo.currentIndexChanged.connect(self._on_symptom_changed)
        chk_row.addWidget(chk_title)
        chk_row.addWidget(self.symptom_combo, 1)
        root.addLayout(chk_row)

        self.checklist = QListWidget()
        self.checklist.setObjectName("troubleshootChecklistList")
        self.checklist.setWordWrap(True)
        root.addWidget(self.checklist, 2)

        self.open_walk_btn = QPushButton("Open full guided walk")
        self.open_walk_btn.setObjectName("troubleshootOpenFullWalk")
        self.open_walk_btn.clicked.connect(self._on_open_full_walk)
        root.addWidget(self.open_walk_btn)

        self.apply_theme()

    def apply_theme(self) -> None:
        from panelcad.theme import ui_hex

        text = ui_hex("text")
        muted = ui_hex("muted")
        panel = ui_hex("panel")
        border = ui_hex("border")
        accent = ui_hex("accent")
        self.mode_banner.setStyleSheet(
            f"background: {panel}; color: {text}; border-left: 3px solid {accent};"
            f" border-top: 1px solid {border}; border-right: 1px solid {border};"
            f" border-bottom: 1px solid {border}; padding: 5px 8px; font-weight: 600;"
        )
        self.selected_label.setStyleSheet(f"font-weight: 700; color: {text};")
        self.net_info.setStyleSheet(f"color: {text};")
        self.plc_info.setStyleSheet(f"color: {accent}; font-weight: 600;")
        for name in (
            "troubleshootXrefHeading",
            "troubleshootFromToHeading",
            "troubleshootChecklistHeading",
        ):
            lbl = self.findChild(QLabel, name)
            if lbl is not None:
                lbl.setStyleSheet(f"font-weight: 600; color: {muted};")

    def set_session(self, session: Any) -> None:
        self._session = session
        self.clear_trace()

    def current_trace(self) -> dict[str, Any] | None:
        return self._current_trace

    def clear_trace(self) -> None:
        self._current_trace = None
        self._search_hits = []
        self.search_matches.clear()
        self.search_matches.hide()
        self.selected_label.setText("Selected: —")
        self.net_info.setText("Net / wires: —\nSheets: —\nEndpoints: —")
        self.plc_info.setText("")
        self.plc_info.hide()
        self.xref_table.setRowCount(0)
        self.from_to_table.setRowCount(0)
        self.checklist.clear()
        self.highlight_requested.emit({"clear": True})

    def search(self, query: str) -> dict[str, Any] | None:
        """Search wire numbers, tags, terminals, and PLC I/O addresses; jump to top hit."""

        if self._session is None:
            return None
        text = str(query or "").strip()
        self.search_input.setText(text)
        if not text:
            self.clear_trace()
            return None
        hits = search_project(self._session.project, self._session.catalog, text)
        self._search_hits = hits
        self.search_matches.clear()
        if not hits:
            self.search_matches.hide()
            self.selected_label.setText(f"No match for '{text}'")
            self.status_message.emit(f"Troubleshoot find: no match for '{text}'")
            return None
        if len(hits) > 1:
            for hit in hits[:20]:
                where = f" [{hit['sheet']} {hit['zone']}]".strip() if hit.get("sheet") or hit.get("zone") else ""
                item = QListWidgetItem(f"{hit['label']}{where} — {hit['detail']}")
                item.setData(Qt.ItemDataRole.UserRole, hit)
                self.search_matches.addItem(item)
            self.search_matches.show()
        else:
            self.search_matches.hide()
        top = hits[0]
        return self._activate_hit(top)

    def trace_item(
        self,
        kind: str,
        target: str,
        *,
        sheet_id: str = "",
        symptom: str = "",
        jump: bool = False,
    ) -> dict[str, Any] | None:
        if self._session is None:
            return None
        if kind == "empty" or not target:
            self.clear_trace()
            return None
        try:
            payload = trace_target(
                self._session.project,
                self._session.catalog,
                kind,
                target,
                sheet_id=sheet_id,
                symptom=symptom,
            )
        except QueryError as exc:
            self.status_message.emit(str(exc))
            return None
        self._current_trace = payload
        self._populate(payload)
        if jump and payload.get("focus_sheet"):
            self.sheet_jump_requested.emit(str(payload["focus_sheet"]))
        highlight = dict(payload.get("highlight") or {})
        self.highlight_requested.emit(highlight)
        self.status_message.emit(f"Traced {payload.get('selected') or target}")
        return payload

    def _on_search(self) -> None:
        self.search(self.search_input.text())

    def _on_match_clicked(self, item: QListWidgetItem) -> None:
        hit = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(hit, dict):
            self._activate_hit(hit)

    def _activate_hit(self, hit: dict[str, Any]) -> dict[str, Any] | None:
        return self.trace_item(
            str(hit.get("kind") or "component"),
            str(hit.get("target") or ""),
            sheet_id=str(hit.get("sheet") or ""),
            jump=True,
        )

    def _on_xref_clicked(self, row: int, _col: int) -> None:
        sheet_item = self.xref_table.item(row, 2)
        if sheet_item is None:
            return
        sheet_id = str(sheet_item.data(Qt.ItemDataRole.UserRole) or sheet_item.text() or "").strip()
        if sheet_id:
            self.sheet_jump_requested.emit(sheet_id)
            if self._current_trace is not None:
                self.highlight_requested.emit(dict(self._current_trace.get("highlight") or {}))

    def _on_symptom_changed(self) -> None:
        if self._current_trace is None or self._session is None:
            return
        ref = str(self._current_trace.get("checklist_ref") or self._current_trace.get("focus_device") or "")
        symptom = str(self.symptom_combo.currentData() or "")
        if not ref or not symptom:
            return
        from panelcad.core.troubleshoot_guide import guide

        try:
            payload = guide(self._session.project, self._session.catalog, ref, symptom)
        except QueryError:
            return
        self._current_trace["checklist"] = payload
        self._current_trace["checklist_symptom"] = symptom
        self._fill_checklist(payload)

    def _on_open_full_walk(self) -> None:
        if self._current_trace is None:
            self.open_full_walk_requested.emit("", "")
            return
        ref = str(self._current_trace.get("checklist_ref") or self._current_trace.get("focus_device") or "")
        symptom = str(self.symptom_combo.currentData() or self._current_trace.get("checklist_symptom") or "")
        self.open_full_walk_requested.emit(ref, symptom)

    def _populate(self, payload: dict[str, Any]) -> None:
        self.selected_label.setText(f"Selected: {payload.get('selected') or '—'}")
        nets = ", ".join(payload.get("net_names") or []) or "—"
        wires = ", ".join(payload.get("wire_numbers") or []) or "—"
        voltage = payload.get("voltage")
        if isinstance(voltage, dict) and voltage.get("text"):
            volt_txt = str(voltage["text"])
        else:
            volt_txt = "needs info"
        sheets = ", ".join(
            f"{s['id']} (p{s['number']})" if s.get("number") else s["id"]
            for s in (payload.get("sheets") or [])
        ) or "—"
        ep_texts = [ep.get("display") or "" for ep in (payload.get("endpoints") or []) if ep.get("display")]
        if len(ep_texts) > 8:
            ep_str = ", ".join(ep_texts[:8]) + f" (+{len(ep_texts) - 8} more)"
        else:
            ep_str = ", ".join(ep_texts) or "—"
        self.net_info.setText(
            f"Net: {nets}   |   Wire #: {wires}   |   V: {volt_txt}\n"
            f"Sheets: {sheets}\n"
            f"Endpoints: {ep_str}"
        )

        plc_rows = list(payload.get("plc_io") or [])
        if plc_rows:
            lines = []
            for row in plc_rows[:4]:
                addr = row.get("address") or row.get("point") or ""
                tag = row.get("tag") or ""
                mod = row.get("module") or ""
                direction = row.get("direction") or ""
                lines.append(" ".join(p for p in ("PLC I/O:", addr, f"({tag})" if tag else "", direction, mod) if p))
            self.plc_info.setText("\n".join(lines))
            self.plc_info.show()
        else:
            self.plc_info.setText("")
            self.plc_info.hide()

        xrefs = list(payload.get("cross_refs") or [])
        self.xref_table.setRowCount(len(xrefs))
        for r, row in enumerate(xrefs):
            self.xref_table.setItem(r, 0, QTableWidgetItem(str(row.get("ref") or row.get("device") or "")))
            self.xref_table.setItem(r, 1, QTableWidgetItem(str(row.get("element") or row.get("role") or "")))
            sheet_id = str(row.get("sheet") or "")
            sheet_no = str(row.get("sheet_no") or "")
            sheet_cell = QTableWidgetItem(f"{sheet_id} (p{sheet_no})" if sheet_no else sheet_id)
            sheet_cell.setData(Qt.ItemDataRole.UserRole, sheet_id)
            self.xref_table.setItem(r, 2, sheet_cell)
            self.xref_table.setItem(r, 3, QTableWidgetItem(str(row.get("page_zone") or row.get("zone") or "")))
            self.xref_table.setItem(r, 4, QTableWidgetItem(str(row.get("wires") or "")))

        ft_rows = list(payload.get("from_to") or [])
        self.from_to_table.setRowCount(len(ft_rows))
        for r, row in enumerate(ft_rows):
            self.from_to_table.setItem(r, 0, QTableWidgetItem(str(row.get("wire_number") or "")))
            self.from_to_table.setItem(r, 1, QTableWidgetItem(str(row.get("from") or "")))
            self.from_to_table.setItem(r, 2, QTableWidgetItem(str(row.get("to") or "")))
            sh = str(row.get("from_sheet") or "")
            to_sh = str(row.get("to_sheet") or "")
            if to_sh and to_sh != sh:
                sh = f"{sh} → {to_sh}"
            self.from_to_table.setItem(r, 3, QTableWidgetItem(sh))
            self.from_to_table.setItem(r, 4, QTableWidgetItem(str(row.get("crossing") or "")))

        symptom = str(payload.get("checklist_symptom") or "")
        if symptom:
            idx = self.symptom_combo.findData(symptom)
            if idx >= 0:
                self.symptom_combo.blockSignals(True)
                self.symptom_combo.setCurrentIndex(idx)
                self.symptom_combo.blockSignals(False)
        self._fill_checklist(payload.get("checklist"))

    def _fill_checklist(self, guide_payload: dict[str, Any] | None) -> None:
        self.checklist.clear()
        if not guide_payload:
            self.checklist.addItem("Select a device or wired net to see fault checks.")
            return
        checks = list(guide_payload.get("checks") or [])
        if not checks:
            self.checklist.addItem("No guided checks available for this item.")
            return
        for check in checks:
            order = check.get("order") or ""
            energized = str(check.get("energized") or "")
            dev = str(check.get("device") or "")
            term = f".{check['terminal']}" if check.get("terminal") else ""
            wire = f" wire {check['wire']}" if check.get("wire") else ""
            pz = str(check.get("page_zone") or "")
            exp = check.get("expected") or {}
            exp_txt = "needs info" if exp.get("needs_info") else str(exp.get("text") or exp.get("value") or "")
            line = f"{order}. [{energized}] {pz} {dev}{term}{wire}"
            if exp_txt:
                line += f" — exp: {exp_txt}"
            self.checklist.addItem(line.strip())
