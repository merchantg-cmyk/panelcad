"""Interactive read-only Troubleshoot inspector panel."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panelcad.core.focus_view import (
    DEFAULT_FOCUS_MODE,
    FOCUS_MODE_ORDER,
    FOCUS_MODE_SPECS,
    UNKNOWN_TEXT,
    build_circuit_diagnosis,
    expand_device_tags,
    normalize_focus_mode,
)
from panelcad.core.troubleshoot import SYMPTOMS
from panelcad.core.troubleshoot_trace import search_project, trace_target
from panelcad.core.xref_index import QueryError


class TroubleshootInspectorPanel(QWidget):
    """Side panel for read-only interactive tracing, focus modes, logic, and checklist."""

    highlight_requested = Signal(dict)
    focus_mode_changed = Signal(str)
    sheet_jump_requested = Signal(str)
    open_full_walk_requested = Signal(str, str)
    status_message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("troubleshootInspectorPanel")
        self._session = None
        self._current_trace: dict[str, Any] | None = None
        self._current_diagnosis: dict[str, Any] | None = None
        self._search_hits: list[dict[str, Any]] = []
        self._focus_mode: str = DEFAULT_FOCUS_MODE.value

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.mode_banner = QLabel(
            "READ-ONLY  —  Click a wire, terminal, PLC point, or device to trace across sheets."
        )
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

        focus_row = QHBoxLayout()
        focus_row.setSpacing(6)
        focus_lbl = QLabel("Focus Mode")
        focus_lbl.setObjectName("troubleshootFocusHeading")
        self.focus_mode_combo = QComboBox()
        self.focus_mode_combo.setObjectName("troubleshootFocusMode")
        for mode in FOCUS_MODE_ORDER:
            spec = FOCUS_MODE_SPECS[mode]
            self.focus_mode_combo.addItem(spec.label, mode.value)
            idx = self.focus_mode_combo.count() - 1
            self.focus_mode_combo.setItemData(idx, spec.description, Qt.ItemDataRole.ToolTipRole)
        self.focus_mode_combo.setToolTip(
            "Altered-reality focus mode: Normal, Dim Others, Isolate Circuit, or Fault Path."
        )
        self.focus_mode_combo.currentIndexChanged.connect(self._on_focus_mode_changed)
        focus_row.addWidget(focus_lbl)
        focus_row.addWidget(self.focus_mode_combo, 1)
        root.addLayout(focus_row)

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

        # Circuit Logic & What Went Wrong section
        self.logic_section = QFrame()
        self.logic_section.setObjectName("troubleshootLogicSection")
        self.logic_section.setFrameShape(QFrame.Shape.StyledPanel)
        logic_lay = QVBoxLayout(self.logic_section)
        logic_lay.setContentsMargins(8, 6, 8, 6)
        logic_lay.setSpacing(4)

        logic_heading = QLabel("Circuit Logic & What Went Wrong")
        logic_heading.setObjectName("troubleshootLogicHeading")
        logic_lay.addWidget(logic_heading)

        normal_hdr = QLabel("Normal circuit logic")
        normal_hdr.setObjectName("troubleshootNormalLogicHeading")
        logic_lay.addWidget(normal_hdr)
        self.normal_logic_label = QLabel("—")
        self.normal_logic_label.setObjectName("troubleshootNormalLogic")
        self.normal_logic_label.setWordWrap(True)
        logic_lay.addWidget(self.normal_logic_label)

        fault_hdr = QLabel("Likely fault cause")
        fault_hdr.setObjectName("troubleshootLikelyFaultHeading")
        logic_lay.addWidget(fault_hdr)
        self.likely_fault_label = QLabel("—")
        self.likely_fault_label.setObjectName("troubleshootLikelyFault")
        self.likely_fault_label.setWordWrap(True)
        logic_lay.addWidget(self.likely_fault_label)

        tp_hdr = QLabel("Meter test points & expected readings")
        tp_hdr.setObjectName("troubleshootTestPointsHeading")
        logic_lay.addWidget(tp_hdr)
        self.test_points_table = QTableWidget(0, 5)
        self.test_points_table.setObjectName("troubleshootTestPointsTable")
        self.test_points_table.setHorizontalHeaderLabels(
            ["#", "State", "Point / Wire", "Meter Leads", "Expected"]
        )
        self.test_points_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.test_points_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.test_points_table.verticalHeader().setVisible(False)
        self.test_points_table.setMinimumHeight(130)
        self.test_points_table.setMaximumHeight(240)
        self.test_points_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.test_points_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.test_points_table.setWordWrap(True)
        thdr = self.test_points_table.horizontalHeader()
        if thdr is not None:
            thdr.setMinimumSectionSize(20)
            thdr.setStretchLastSection(False)
            thdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            thdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            thdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
            thdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            thdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.test_points_table.setColumnWidth(0, 24)
        self.test_points_table.setColumnWidth(1, 74)
        logic_lay.addWidget(self.test_points_table)
        root.addWidget(self.logic_section)

        xref_title = QLabel("Cross-References (Sheet / Zone)")
        xref_title.setObjectName("troubleshootXrefHeading")
        root.addWidget(xref_title)
        self.xref_table = QTableWidget(0, 5)
        self.xref_table.setObjectName("troubleshootXrefTable")
        self.xref_table.setHorizontalHeaderLabels(["Device / Ref", "Element", "Sheet", "Zone", "Wires"])
        self.xref_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.xref_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.xref_table.verticalHeader().setVisible(False)
        self.xref_table.setMinimumHeight(96)
        self.xref_table.setMaximumHeight(170)
        xhdr = self.xref_table.horizontalHeader()
        if xhdr is not None:
            xhdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            xhdr.setStretchLastSection(True)
        self.xref_table.cellClicked.connect(self._on_xref_clicked)
        root.addWidget(self.xref_table)

        ft_title = QLabel("From-To Connections")
        ft_title.setObjectName("troubleshootFromToHeading")
        root.addWidget(ft_title)
        self.from_to_table = QTableWidget(0, 5)
        self.from_to_table.setObjectName("troubleshootFromToTable")
        self.from_to_table.setHorizontalHeaderLabels(["Wire #", "From", "To", "Sheet", "Crossing"])
        self.from_to_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.from_to_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.from_to_table.verticalHeader().setVisible(False)
        self.from_to_table.setMinimumHeight(96)
        self.from_to_table.setMaximumHeight(170)
        fhdr = self.from_to_table.horizontalHeader()
        if fhdr is not None:
            fhdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            fhdr.setStretchLastSection(True)
        root.addWidget(self.from_to_table)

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
        self.checklist.setMinimumHeight(100)
        self.checklist.setMaximumHeight(180)
        self.checklist.itemClicked.connect(self._on_checklist_item_clicked)
        root.addWidget(self.checklist)

        self.open_walk_btn = QPushButton("Open full guided walk")
        self.open_walk_btn.setObjectName("troubleshootOpenFullWalk")
        self.open_walk_btn.clicked.connect(self._on_open_full_walk)
        root.addWidget(self.open_walk_btn)
        root.addStretch(1)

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
        self.logic_section.setStyleSheet(
            f"QFrame#troubleshootLogicSection {{"
            f" background: {panel};"
            f" border: 1px solid {border};"
            f" border-left: 3px solid #dc2626;"
            f" border-radius: 3px;"
            f"}}"
        )
        self.selected_label.setStyleSheet(f"font-weight: 700; color: {text};")
        self.net_info.setStyleSheet(f"color: {text};")
        self.plc_info.setStyleSheet(f"color: {accent}; font-weight: 600;")
        self.normal_logic_label.setStyleSheet(f"color: {text};")
        self.likely_fault_label.setStyleSheet("color: #dc2626; font-weight: 600;")
        for name in (
            "troubleshootFocusHeading",
            "troubleshootLogicHeading",
            "troubleshootXrefHeading",
            "troubleshootFromToHeading",
            "troubleshootChecklistHeading",
        ):
            lbl = self.findChild(QLabel, name)
            if lbl is not None:
                lbl.setStyleSheet(f"font-weight: 700; color: {text if 'Logic' in name else muted};")
        for name in (
            "troubleshootNormalLogicHeading",
            "troubleshootLikelyFaultHeading",
            "troubleshootTestPointsHeading",
        ):
            lbl = self.findChild(QLabel, name)
            if lbl is not None:
                lbl.setStyleSheet(f"font-weight: 600; color: {muted}; font-size: 11px;")

    def focus_mode(self) -> str:
        return self._focus_mode

    def set_focus_mode(self, mode: str) -> None:
        normalized = normalize_focus_mode(mode).value
        idx = self.focus_mode_combo.findData(normalized)
        if idx >= 0:
            self.focus_mode_combo.blockSignals(True)
            self.focus_mode_combo.setCurrentIndex(idx)
            self.focus_mode_combo.blockSignals(False)
        self._focus_mode = normalized
        self.focus_mode_changed.emit(normalized)
        if self._current_trace is not None:
            self.highlight_requested.emit(self._build_highlight_spec(self._current_trace))

    def current_diagnosis(self) -> dict[str, Any] | None:
        return self._current_diagnosis

    def set_session(self, session: Any) -> None:
        self._session = session
        self.clear_trace()

    def current_trace(self) -> dict[str, Any] | None:
        return self._current_trace

    def clear_trace(self) -> None:
        self._current_trace = None
        self._current_diagnosis = None
        self._search_hits = []
        self.search_matches.clear()
        self.search_matches.hide()
        self.selected_label.setText("Selected: —")
        self.net_info.setText("Net / wires: —\nSheets: —\nEndpoints: —")
        self.plc_info.setText("")
        self.plc_info.hide()
        self.normal_logic_label.setText("—")
        self.likely_fault_label.setText("—")
        self.test_points_table.setRowCount(0)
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
                where = (
                    f" [{hit['sheet']} {hit['zone']}]".strip()
                    if hit.get("sheet") or hit.get("zone")
                    else ""
                )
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
        self._current_diagnosis = build_circuit_diagnosis(
            self._session.project,
            self._session.catalog,
            payload,
            symptom=symptom,
        )
        self._populate(payload)
        if jump and payload.get("focus_sheet"):
            self.sheet_jump_requested.emit(str(payload["focus_sheet"]))
        self.highlight_requested.emit(self._build_highlight_spec(payload))
        self.status_message.emit(f"Traced {payload.get('selected') or target}")
        return payload

    def _build_highlight_spec(
        self,
        payload: dict[str, Any],
        *,
        override_focus: str = "",
        override_wire: str = "",
    ) -> dict[str, Any]:
        highlight = dict(payload.get("highlight") or {})
        diag = self._current_diagnosis or {}
        highlight["devices"] = expand_device_tags(list(highlight.get("devices") or []))
        if "schematic_devices" in highlight:
            highlight["schematic_devices"] = list(highlight.get("schematic_devices") or [])
        highlight["focus_mode"] = self._focus_mode
        highlight["suspect_devices"] = expand_device_tags(list(diag.get("suspect_devices") or []))
        highlight["suspect_wires"] = list(diag.get("suspect_wires") or [])
        highlight["fault_callout"] = str(diag.get("fault_callout") or "")
        highlight["endpoints"] = list(payload.get("endpoints") or [])
        if override_focus:
            highlight["focus"] = override_focus
        if override_wire:
            highlight["focus_wire"] = override_wire
        return highlight

    def _on_focus_mode_changed(self) -> None:
        raw = str(self.focus_mode_combo.currentData() or DEFAULT_FOCUS_MODE.value)
        self._focus_mode = normalize_focus_mode(raw).value
        self.focus_mode_changed.emit(self._focus_mode)
        if self._current_trace is not None:
            self.highlight_requested.emit(self._build_highlight_spec(self._current_trace))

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
                self.highlight_requested.emit(self._build_highlight_spec(self._current_trace))

    def _on_checklist_item_clicked(self, item: QListWidgetItem) -> None:
        check = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(check, dict) or self._current_trace is None:
            return
        sheet_id = str(check.get("sheet") or "").strip()
        if sheet_id:
            self.sheet_jump_requested.emit(sheet_id)
        dev = str(check.get("device") or "").strip()
        wire = str(check.get("wire") or "").strip()
        spec = self._build_highlight_spec(
            self._current_trace,
            override_focus=dev,
            override_wire=wire,
        )
        if dev and dev not in spec["suspect_devices"]:
            spec["suspect_devices"] = expand_device_tags([dev, *spec["suspect_devices"]])
        if wire and wire not in spec["suspect_wires"]:
            spec["suspect_wires"] = [wire, *spec["suspect_wires"]]
        self.highlight_requested.emit(spec)

    def _on_symptom_changed(self) -> None:
        if self._current_trace is None or self._session is None:
            return
        ref = str(
            self._current_trace.get("checklist_ref") or self._current_trace.get("focus_device") or ""
        )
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
        self._current_diagnosis = build_circuit_diagnosis(
            self._session.project,
            self._session.catalog,
            self._current_trace,
            symptom=symptom,
        )
        self._fill_logic(self._current_diagnosis)
        self._fill_checklist(payload)
        self.highlight_requested.emit(self._build_highlight_spec(self._current_trace))

    def _on_open_full_walk(self) -> None:
        if self._current_trace is None:
            self.open_full_walk_requested.emit("", "")
            return
        ref = str(
            self._current_trace.get("checklist_ref") or self._current_trace.get("focus_device") or ""
        )
        symptom = str(
            self.symptom_combo.currentData() or self._current_trace.get("checklist_symptom") or ""
        )
        self.open_full_walk_requested.emit(ref, symptom)

    def _populate(self, payload: dict[str, Any]) -> None:
        self.selected_label.setText(f"Selected: {payload.get('selected') or '—'}")
        nets = ", ".join(payload.get("net_names") or []) or "—"
        wires = ", ".join(payload.get("wire_numbers") or []) or "—"
        voltage = payload.get("voltage")
        if isinstance(voltage, dict) and voltage.get("text"):
            volt_txt = str(voltage["text"])
        else:
            volt_txt = UNKNOWN_TEXT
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
                lines.append(
                    " ".join(p for p in ("PLC I/O:", addr, f"({tag})" if tag else "", direction, mod) if p)
                )
            self.plc_info.setText("\n".join(lines))
            self.plc_info.show()
        else:
            self.plc_info.setText("")
            self.plc_info.hide()

        self._fill_logic(self._current_diagnosis)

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

    def _fill_logic(self, diagnosis: dict[str, Any] | None) -> None:
        if not diagnosis:
            self.normal_logic_label.setText(UNKNOWN_TEXT)
            self.likely_fault_label.setText(UNKNOWN_TEXT)
            self.test_points_table.setRowCount(0)
            return
        self.normal_logic_label.setText(str(diagnosis.get("normal_logic") or UNKNOWN_TEXT))
        self.likely_fault_label.setText(str(diagnosis.get("likely_fault") or UNKNOWN_TEXT))
        points = list(diagnosis.get("test_points") or [])
        self.test_points_table.setRowCount(len(points))
        for r, tp in enumerate(points):
            dev = str(tp.get("device") or UNKNOWN_TEXT)
            term = str(tp.get("terminal") or "")
            wire = str(tp.get("wire") or "")
            loc_parts = [f"{dev}.{term}" if term and term != UNKNOWN_TEXT else dev]
            if wire and wire != UNKNOWN_TEXT:
                loc_parts.append(f"w{wire}")
            self.test_points_table.setItem(r, 0, QTableWidgetItem(str(tp.get("order") or "")))
            self.test_points_table.setItem(r, 1, QTableWidgetItem(str(tp.get("energized") or UNKNOWN_TEXT)))
            self.test_points_table.setItem(r, 2, QTableWidgetItem(" ".join(loc_parts)))
            self.test_points_table.setItem(r, 3, QTableWidgetItem(str(tp.get("meter_leads") or UNKNOWN_TEXT)))
            self.test_points_table.setItem(r, 4, QTableWidgetItem(str(tp.get("expected") or UNKNOWN_TEXT)))
        self.test_points_table.resizeRowsToContents()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "test_points_table") and self.test_points_table.rowCount() > 0:
            self.test_points_table.resizeRowsToContents()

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
            exp_txt = UNKNOWN_TEXT if exp.get("needs_info") else str(exp.get("text") or exp.get("value") or UNKNOWN_TEXT)
            line = f"{order}. [{energized}] {pz} {dev}{term}{wire}"
            if exp_txt:
                line += f" — exp: {exp_txt}"
            item = QListWidgetItem(line.strip())
            item.setData(Qt.ItemDataRole.UserRole, check)
            self.checklist.addItem(item)
