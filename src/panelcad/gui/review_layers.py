"""Quick review layer visibility state, real obstacle collector, and overlay UI widgets."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from panelcad.core.layout import is_layout_sheet, is_network_sheet
from panelcad.core.models import Project, Sheet
from panelcad.gui.hover_ref import HoverRefState
from panelcad.library.catalog import Catalog
from panelcad.theme import canvas_hex, ui_hex

Box = tuple[float, float, float, float]
NamedBox = tuple[str, Box]

LAYER_KEYS = ("wires", "wire_numbers", "pin_captions", "obstacles")
LAYER_LABELS: dict[str, str] = {
    "wires": "Wires",
    "wire_numbers": "Wire Numbers",
    "pin_captions": "Pin Captions",
    "obstacles": "Bounding Boxes / Obstacles",
}


@dataclass
class ReviewLayerState:
    """View-only visibility toggles for schematic review."""

    wires: bool = True
    wire_numbers: bool = True
    pin_captions: bool = True
    obstacles: bool = False

    def get(self, key: str) -> bool:
        if key not in LAYER_KEYS:
            raise KeyError(f"unknown review layer {key!r}")
        return bool(getattr(self, key))

    def set(self, key: str, enabled: bool) -> bool:
        if key not in LAYER_KEYS:
            raise KeyError(f"unknown review layer {key!r}")
        flag = bool(enabled)
        changed = getattr(self, key) != flag
        setattr(self, key, flag)
        return changed

    def as_dict(self) -> dict[str, bool]:
        return {
            "wires": self.wires,
            "wire_numbers": self.wire_numbers,
            "pin_captions": self.pin_captions,
            "obstacles": self.obstacles,
        }


@dataclass(frozen=True)
class ReviewObstacleData:
    """Real symbol bounds and label-placement obstacle boxes for one sheet."""

    symbol_boxes: tuple[NamedBox, ...]
    wire_mark_obstacles: tuple[NamedBox, ...]
    pin_caption_boxes: tuple[NamedBox, ...]


def collect_review_obstacles(
    sheet: Sheet,
    catalog: Catalog,
    project: Project | None = None,
) -> ReviewObstacleData:
    """Collect the real symbol bounding boxes and label-placement obstacles.

    Reuses the exact rendering computations:
    - ``render.sheet_labels.sheet_symbol_bodies`` and ``render.wiring.component_obstacle``
    - ``render.sheet_labels.pin_caption_boxes``
    - ``render.wire_labels._ref_obstacles``, ``_pin_obstacles``, and placed ``mark_box``
      rects via ``render.label_avoid.resolve_labels`` / ``place_wire_marks``.

    Read-only: never mutates ``sheet``, ``catalog``, or ``project``.
    """

    from panelcad.core.ladder import sheet_drawing_style
    from panelcad.render.label_avoid import resolve_labels, share_resolved_labels
    from panelcad.render.sheet_labels import pin_caption_boxes, sheet_symbol_bodies
    from panelcad.render.wire_labels import (
        _pin_obstacles,
        _ref_obstacles,
        bundle_spec_plan,
        mark_box,
        place_wire_marks,
        share_wire_marks,
    )
    from panelcad.render.wiring import component_obstacle, route_sheet_wires

    symbol_boxes: list[NamedBox] = []
    seen_ids: set[str] = set()
    layout = is_layout_sheet(sheet)
    network = is_network_sheet(sheet)

    if not layout and not network and sheet.kind != "terminal":
        for name, box in sheet_symbol_bodies(sheet, catalog):
            symbol_boxes.append((name, box))
            if ":" in name:
                seen_ids.add(name.split(":", 1)[1])

    for comp in sheet.components:
        if comp.id in seen_ids:
            continue
        try:
            box = component_obstacle(sheet, catalog, comp, pad=0.0)
        except (KeyError, ValueError, AttributeError):
            continue
        symbol_boxes.append((f"body:{comp.id}", box))
        seen_ids.add(comp.id)

    pin_boxes: list[NamedBox] = []
    if not layout and sheet.kind != "terminal":
        try:
            pin_boxes = list(pin_caption_boxes(sheet, catalog, project=project))
        except (KeyError, ValueError, IndexError, AttributeError):
            pin_boxes = []

    wire_obs: list[NamedBox] = []
    if not layout and sheet.kind != "terminal":
        style = sheet_drawing_style(sheet, project) if project is not None else ""
        elementary = style in {"ladder", "iec"} and sheet.kind == "schematic"
        try:
            for idx, box in enumerate(_ref_obstacles(sheet, catalog, ladder=elementary)):
                wire_obs.append((f"ref_obstacle:{idx}", box))
        except (KeyError, ValueError, IndexError, AttributeError):
            pass
        try:
            for idx, box in enumerate(_pin_obstacles(sheet, catalog)):
                wire_obs.append((f"pin_obstacle:{idx}", box))
        except (KeyError, ValueError, IndexError, AttributeError):
            pass
        if sheet.wires:
            with share_wire_marks(), share_resolved_labels():
                marks = {}
                routes = {}
                specs: dict[str, str] = {}
                if project is not None:
                    try:
                        resolved = resolve_labels(project, catalog, sheet, ladder=elementary)
                        routes = resolved.routes
                        marks = resolved.marks
                        specs = resolved.specs or {}
                    except (KeyError, ValueError, IndexError):
                        routes = {}
                        marks = {}
                if not marks:
                    try:
                        routes = route_sheet_wires(sheet, catalog, project=project)
                        marks = place_wire_marks(
                            sheet, catalog, routes, ladder=elementary, project=project
                        )
                        specs = bundle_spec_plan(sheet, routes, ladder=elementary)
                    except (KeyError, ValueError, IndexError):
                        marks = {}
                for wire in sheet.wires:
                    at = marks.get(wire.id)
                    mark = wire.drawn_mark(ladder=elementary)
                    if at is None or not mark:
                        continue
                    box = mark_box(
                        at[0],
                        at[1],
                        mark,
                        align=at[2],
                        spec=specs.get(wire.id, ""),
                    )
                    wire_obs.append((f"wire_mark:{wire.id}", box))

    return ReviewObstacleData(
        symbol_boxes=tuple(symbol_boxes),
        wire_mark_obstacles=tuple(wire_obs),
        pin_caption_boxes=tuple(pin_boxes),
    )


class HoverRefBadge(QFrame):
    """Compact corner readout showing ``Sheet · Zone · Object`` and one-click Copy Ref."""

    badge_hover_changed = Signal(bool)
    copy_requested = Signal()
    unpin_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hoverRefBadge")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self._showing_copied = False
        self._sheet_fallback = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 5, 8, 5)
        outer.setSpacing(2)

        self.live_label = QLabel("")
        self.live_label.setObjectName("hoverLiveLabel")
        self.live_label.hide()
        outer.addWidget(self.live_label)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.pin_tag = QLabel("PINNED")
        self.pin_tag.setObjectName("hoverPinTag")
        self.pin_tag.hide()
        row.addWidget(self.pin_tag)

        self.ref_label = QLabel("")
        self.ref_label.setObjectName("hoverRefText")
        row.addWidget(self.ref_label)

        self.copy_button = QPushButton("Copy Ref")
        self.copy_button.setObjectName("hoverCopyRefButton")
        self.copy_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_button.setToolTip("Copy sheet/zone reference to clipboard (Ctrl+Shift+C)")
        self.copy_button.clicked.connect(self.copy_requested.emit)
        row.addWidget(self.copy_button)

        self.unpin_button = QPushButton("x")
        self.unpin_button.setObjectName("hoverUnpinButton")
        self.unpin_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.unpin_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.unpin_button.setToolTip("Unpin reference (resume live hover)")
        self.unpin_button.setFixedWidth(20)
        self.unpin_button.hide()
        self.unpin_button.clicked.connect(self.unpin_requested.emit)
        row.addWidget(self.unpin_button)

        outer.addLayout(row)

        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.timeout.connect(self._clear_copied)

        self.apply_theme()

    def set_sheet_fallback(self, sheet_name: str) -> None:
        self._sheet_fallback = str(sheet_name or "").strip()

    def sync_state(self, state: HoverRefState) -> None:
        """Update displayed live/pinned labels from ``HoverRefState``."""

        copy_target = state.copy_target()
        if copy_target is None:
            placeholder = f"{self._sheet_fallback} \u00b7 --" if self._sheet_fallback else "--"
            self.ref_label.setText(placeholder)
            self.live_label.hide()
            self.pin_tag.hide()
            self.unpin_button.hide()
            self.copy_button.setEnabled(False)
        else:
            self.ref_label.setText(copy_target.text)
            self.copy_button.setEnabled(True)
            distinct = state.has_distinct_pin()
            show_pin = state.locked or distinct
            self.pin_tag.setVisible(show_pin)
            self.unpin_button.setVisible(state.locked)
            if distinct and state.live is not None:
                self.live_label.setText(f"Cursor: {state.live.text}")
                self.live_label.show()
            else:
                self.live_label.hide()
        self.adjustSize()

    def show_copied(self, duration_ms: int = 1500) -> None:
        """Briefly switch the Copy Ref button to 'Copied' as visual confirmation."""

        self._showing_copied = True
        self.copy_button.setText("Copied")
        self.copy_button.setProperty("copied", True)
        self._apply_copy_button_style()
        self.adjustSize()
        self._copied_timer.start(max(100, int(duration_ms)))

    def _clear_copied(self) -> None:
        self._showing_copied = False
        self.copy_button.setText("Copy Ref")
        self.copy_button.setProperty("copied", False)
        self._apply_copy_button_style()
        self.adjustSize()

    def is_showing_copied(self) -> bool:
        return self._showing_copied

    def current_ref_text(self) -> str:
        return self.ref_label.text()

    def copy_to_clipboard(self, text: str) -> bool:
        clean = str(text or "").strip()
        if not clean:
            return False
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(clean)
        self.show_copied()
        return True

    def enterEvent(self, event) -> None:
        self.badge_hover_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.badge_hover_changed.emit(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        # Consume clicks on the badge frame so they never leak to the canvas underneath.
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        event.accept()

    def _apply_copy_button_style(self) -> None:
        if self._showing_copied:
            bg = ui_hex("banner_success_bg")
            fg = ui_hex("banner_success_fg")
            border = ui_hex("banner_success_fg")
        else:
            bg = ui_hex("button")
            fg = ui_hex("text")
            border = ui_hex("border")
        hover = ui_hex("button_hover")
        muted = ui_hex("muted")
        self.copy_button.setStyleSheet(
            f"QPushButton#hoverCopyRefButton {{"
            f" background: {bg};"
            f" color: {fg};"
            f" border: 1px solid {border};"
            f" border-radius: 3px;"
            f" padding: 3px 9px;"
            f" font-weight: 600;"
            f" font-size: 9pt;"
            f"}}"
            f"QPushButton#hoverCopyRefButton:hover:enabled {{"
            f" background: {hover};"
            f"}}"
            f"QPushButton#hoverCopyRefButton:disabled {{"
            f" color: {muted};"
            f"}}"
        )

    def apply_theme(self) -> None:
        panel = ui_hex("panel")
        border = ui_hex("border")
        text = ui_hex("text")
        muted = ui_hex("muted")
        accent = ui_hex("accent")
        on_accent = ui_hex("on_accent")
        hover = ui_hex("button_hover")
        self.setStyleSheet(
            f"QFrame#hoverRefBadge {{"
            f" background: {panel};"
            f" border: 1px solid {border};"
            f" border-radius: 6px;"
            f"}}"
            f"QLabel#hoverRefText {{"
            f" color: {text};"
            f" background: transparent;"
            f" font-weight: 600;"
            f" font-size: 9.5pt;"
            f"}}"
            f"QLabel#hoverLiveLabel {{"
            f" color: {muted};"
            f" background: transparent;"
            f" font-size: 8.5pt;"
            f"}}"
            f"QLabel#hoverPinTag {{"
            f" background: {accent};"
            f" color: {on_accent};"
            f" border-radius: 3px;"
            f" padding: 1px 5px;"
            f" font-weight: 700;"
            f" font-size: 7.5pt;"
            f"}}"
            f"QPushButton#hoverUnpinButton {{"
            f" background: transparent;"
            f" color: {muted};"
            f" border: 1px solid {border};"
            f" border-radius: 3px;"
            f" padding: 1px 4px;"
            f" font-size: 8.5pt;"
            f"}}"
            f"QPushButton#hoverUnpinButton:hover {{"
            f" background: {hover};"
            f" color: {text};"
            f"}}"
        )
        self._apply_copy_button_style()
        self.adjustSize()


class ReviewObstaclesLegend(QFrame):
    """Compact viewport legend shown only while Bounding Boxes / Obstacles is ON."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("reviewObstaclesLegend")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._swatches: list[tuple[QFrame, str]] = []

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(10)
        for role, caption in (
            ("obstacle_body", "Symbol Bodies"),
            ("obstacle_wire_mark", "Wire / Ref Obstacles"),
            ("obstacle_pin_caption", "Pin Captions"),
        ):
            item = QHBoxLayout()
            item.setContentsMargins(0, 0, 0, 0)
            item.setSpacing(4)
            swatch = QFrame(self)
            swatch.setFixedSize(10, 10)
            self._swatches.append((swatch, role))
            item.addWidget(swatch)
            lbl = QLabel(caption, self)
            lbl.setObjectName("reviewLegendLabel")
            item.addWidget(lbl)
            row.addLayout(item)
        self.apply_theme()

    def mousePressEvent(self, event) -> None:
        event.accept()

    def apply_theme(self) -> None:
        panel = ui_hex("panel")
        border = ui_hex("border")
        muted = ui_hex("muted")
        self.setStyleSheet(
            f"QFrame#reviewObstaclesLegend {{"
            f" background: {panel};"
            f" border: 1px solid {border};"
            f" border-radius: 6px;"
            f"}}"
            f"QLabel#reviewLegendLabel {{"
            f" color: {muted};"
            f" background: transparent;"
            f" font-size: 8.5pt;"
            f" font-weight: 600;"
            f"}}"
        )
        for swatch, role in self._swatches:
            color = str(canvas_hex(role))
            swatch.setStyleSheet(
                f"background: {color}; border: 1px solid {border}; border-radius: 2px;"
            )
        self.adjustSize()


class ReviewLayersBar(QFrame):
    """Compact review visibility bar above the viewport."""

    layer_toggled = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("reviewLayersBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._buttons: dict[str, QPushButton] = {}

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 8, 5)
        row.setSpacing(6)

        self._title = QLabel("Review layers:")
        self._title.setObjectName("reviewLayersTitle")
        self._title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(self._title)

        specs = (
            ("wires", "Wires", "layerToggleWires", True, "Show or hide routed wire lines in the viewport"),
            (
                "wire_numbers",
                "Wire Numbers",
                "layerToggleWireNumbers",
                True,
                "Show or hide wire number marks in the viewport",
            ),
            (
                "pin_captions",
                "Pin Captions",
                "layerTogglePinCaptions",
                True,
                "Show or hide terminal pin captions in the viewport",
            ),
            (
                "obstacles",
                "Bounding Boxes / Obstacles",
                "layerToggleObstacles",
                False,
                "Show or hide symbol bounds and label-placement obstacle boxes",
            ),
        )
        for key, label, obj_name, default_on, tip in specs:
            btn = QPushButton(label)
            btn.setObjectName(obj_name)
            btn.setCheckable(True)
            btn.setChecked(default_on)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setToolTip(tip)
            btn.setStatusTip(tip)
            btn.setProperty("layer_key", key)
            btn.toggled.connect(self._on_sender_toggled)
            self._buttons[key] = btn
            row.addWidget(btn)

        row.addStretch(1)
        self.apply_theme()

    def minimumSizeHint(self) -> QSize:
        return QSize(120, max(34, super().minimumSizeHint().height()))

    def _on_sender_toggled(self, checked: bool) -> None:
        sender = self.sender()
        key = str(sender.property("layer_key") or "") if sender is not None else ""
        if key:
            self._on_button_toggled(key, checked)

    def _on_button_toggled(self, key: str, checked: bool) -> None:
        self.layer_toggled.emit(key, bool(checked))

    def button(self, key: str) -> QPushButton:
        return self._buttons[key]

    def sync_state(self, state: ReviewLayerState) -> None:
        for key, btn in self._buttons.items():
            wanted = state.get(key)
            if btn.isChecked() != wanted:
                btn.blockSignals(True)
                btn.setChecked(wanted)
                btn.blockSignals(False)

    def apply_theme(self) -> None:
        panel = ui_hex("panel")
        border = ui_hex("border")
        text = ui_hex("text")
        muted = ui_hex("muted")
        accent = ui_hex("accent")
        on_accent = ui_hex("on_accent")
        button = ui_hex("button")
        hover = ui_hex("button_hover")
        self.setStyleSheet(
            f"QFrame#reviewLayersBar {{"
            f" background: {panel};"
            f" border-bottom: 1px solid {border};"
            f"}}"
            f"QLabel#reviewLayersTitle {{"
            f" color: {muted};"
            f" background: transparent;"
            f" font-weight: 600;"
            f" font-size: 9pt;"
            f"}}"
            f"QFrame#reviewLayersBar QPushButton {{"
            f" background: {button};"
            f" color: {muted};"
            f" border: 1px solid {border};"
            f" border-radius: 4px;"
            f" padding: 4px 10px;"
            f" min-height: 20px;"
            f" font-size: 9pt;"
            f" font-weight: 500;"
            f"}}"
            f"QFrame#reviewLayersBar QPushButton:hover:!checked {{"
            f" background: {hover};"
            f" color: {text};"
            f"}}"
            f"QFrame#reviewLayersBar QPushButton:checked {{"
            f" background: {accent};"
            f" color: {on_accent};"
            f" border: 1px solid {accent};"
            f" font-weight: 600;"
            f"}}"
        )
