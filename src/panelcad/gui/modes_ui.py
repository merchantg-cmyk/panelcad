"""Mode switcher segmented control and Build-mode workflow toolbar."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolBar,
    QWidget,
)

from panelcad.core.modes import MODE_ORDER, MODE_SPECS, WorkspaceMode, normalize_mode


class ModeSwitcher(QFrame):
    """Segmented Build / Capture / Troubleshoot mode switcher."""

    mode_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("modeSwitcher")
        self._buttons: dict[WorkspaceMode, QPushButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)

        names = {
            WorkspaceMode.BUILD: "modeBuild",
            WorkspaceMode.CAPTURE: "modeCapture",
            WorkspaceMode.TROUBLESHOOT: "modeTroubleshoot",
        }
        for mode in MODE_ORDER:
            spec = MODE_SPECS[mode]
            btn = QPushButton(spec.label)
            btn.setObjectName(names[mode])
            btn.setCheckable(True)
            btn.setToolTip(f"{spec.summary} ({spec.shortcut})")
            btn.setStatusTip(f"Switch to {spec.label} mode ({spec.shortcut})")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(26)
            btn.clicked.connect(lambda _checked=False, m=mode: self.mode_selected.emit(m.value))
            self._group.addButton(btn)
            self._buttons[mode] = btn
            row.addWidget(btn)

        self._active = WorkspaceMode.BUILD
        self.set_active_mode(self._active)
        self.apply_theme()

    def button(self, mode: WorkspaceMode | str) -> QPushButton:
        return self._buttons[normalize_mode(mode)]

    def set_active_mode(self, mode: WorkspaceMode | str) -> None:
        target = normalize_mode(mode)
        self._active = target
        for key, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key is target)
            btn.blockSignals(False)

    def apply_theme(self) -> None:
        from panelcad.theme import ui_hex

        panel = ui_hex("panel")
        border = ui_hex("border")
        text = ui_hex("text")
        accent = ui_hex("accent")
        on_accent = ui_hex("on_accent")
        hover = ui_hex("button_hover")
        self.setStyleSheet(
            f"QFrame#modeSwitcher {{"
            f" background: {panel};"
            f" border: 1px solid {border};"
            f" border-radius: 5px;"
            f"}}"
            f"QFrame#modeSwitcher QPushButton {{"
            f" background: transparent;"
            f" color: {text};"
            f" border: none;"
            f" border-radius: 3px;"
            f" padding: 3px 12px;"
            f" font-weight: 600;"
            f"}}"
            f"QFrame#modeSwitcher QPushButton:hover:!checked {{"
            f" background: {hover};"
            f"}}"
            f"QFrame#modeSwitcher QPushButton:checked {{"
            f" background: {accent};"
            f" color: {on_accent};"
            f"}}"
        )


class BuildWorkflowToolbar(QToolBar):
    """Fast-path authoring workflow bar for Build mode. Calls existing actions."""

    def __init__(
        self,
        *,
        on_circuit_builder: Callable[[], None],
        on_number_wires: Callable[[], None],
        on_build_layout: Callable[[], None],
        on_show_bom: Callable[[], None],
        on_from_to: Callable[[], None],
        on_terminal_strips: Callable[[], None],
        on_print_package: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("Build workflow", parent)
        self.setObjectName("buildWorkflowToolbar")
        self.setMovable(False)
        self.setFloatable(False)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(16, 16))
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)

        label = QLabel("  Build: ")
        label.setObjectName("buildWorkflowLabel")
        self.addWidget(label)

        self._icon_actions: list[tuple[QAction, str]] = []
        specs = (
            ("Circuit Builder", "buildCircuitBuilder", "workflow", "Insert a motor or control circuit", on_circuit_builder),
            ("Auto Wire Numbers", "buildNumberWires", "cable", "Assign automatic wire numbers across the project", on_number_wires),
            ("Build Layout", "buildLayoutFromSchematic", "layout-dashboard", "Generate panel layout from schematic devices", on_build_layout),
            ("BOM", "buildShowBom", "list", "Show the Bill of Materials dock", on_show_bom),
            ("Wire List / From-To", "buildFromTo", "cable", "Export From-To wire schedule", on_from_to),
            ("Terminal Strips", "buildTerminalStrips", "list", "Open or edit terminal strips", on_terminal_strips),
            ("Print Package", "buildPrintPackage", "printer", "Print or export the full build package", on_print_package),
        )
        for text, obj_name, icon, tip, slot in specs:
            act = QAction(text, self)
            act.setObjectName(obj_name)
            act.setToolTip(tip)
            act.setStatusTip(tip)
            act.triggered.connect(lambda _checked=False, fn=slot: fn())
            self.addAction(act)
            self._icon_actions.append((act, icon))
            widget = self.widgetForAction(act)
            if widget is not None:
                widget.setObjectName(obj_name)
                widget.setStyleSheet("padding: 3px 8px;")
        self.apply_theme()

    def apply_theme(self) -> None:
        from panelcad.gui.theme import themed_icon
        from panelcad.theme import ui_hex

        for act, icon_name in self._icon_actions:
            act.setIcon(themed_icon(icon_name))
        label = self.findChild(QLabel, "buildWorkflowLabel")
        if label is not None:
            label.setStyleSheet(f"color: {ui_hex('muted')}; font-weight: 600;")
