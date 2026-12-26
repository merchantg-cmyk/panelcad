"""Help → Report a bug, the crash dialog, next-start recovery, and Settings."""

from __future__ import annotations

import bisect
import math
from pathlib import Path

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPointF, QRect, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QDesktopServices,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPalette,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from panelcad.api.session import Session
from panelcad.diag.crash import (
    UncleanExit,
    acknowledge_unclean,
    load_crash,
    plain_when,
    recovery_sentence,
)
from panelcad.diag.report import (
    ReportRequest,
    preview_text,
    recent_actions_text,
    traceback_summary,
)
from panelcad.diag.settings import destination_line

TEST_TIP = "Add a webhook, or a bot token and a channel id."


def grab_png(widget: QWidget | None) -> bytes | None:
    if widget is None:
        return None
    try:
        pix = widget.grab()
        if pix.isNull() or pix.width() < 2:
            return None
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not pix.save(buf, "PNG"):
            return None
        data = bytes(buf.data())
        buf.close()
        return data or None
    except Exception:
        return None


def screen_work_area(widget: QWidget | None = None) -> QRect:
    """Available geometry of the widget's screen, including its origin.

    Tests replace this. ``screen_limit`` is only the width and height.
    """

    screen = widget.screen() if widget is not None else None
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return QRect(0, 0, 1366, 768)
    return screen.availableGeometry()


def screen_limit(widget: QWidget | None = None) -> tuple[int, int]:
    """Available screen size. Tests replace this to imitate a laptop or a desktop."""

    rect = screen_work_area(widget)
    return max(int(rect.width()), 1), max(int(rect.height()), 1)


def _place_dialog(dialog: QDialog) -> None:
    """Move ``dialog`` so its frame sits inside the current screen's work area."""

    area = screen_work_area(dialog)
    sw, sh = screen_limit(dialog)
    box = QRect(int(area.x()), int(area.y()), int(sw), int(sh))
    frame = dialog.frameGeometry()
    extra_h = max(0, frame.height() - dialog.height())
    extra_w = max(0, frame.width() - dialog.width())
    if extra_h or extra_w:
        fitted_w = min(dialog.width(), max(420, box.width() - extra_w))
        fitted_h = min(dialog.height(), max(280, box.height() - extra_h))
        if fitted_w != dialog.width() or fitted_h != dialog.height():
            dialog.resize(fitted_w, fitted_h)
            frame = dialog.frameGeometry()
    x, y, w, h = frame.x(), frame.y(), frame.width(), frame.height()
    if w > box.width():
        x = box.x()
    else:
        x = min(max(x, box.x()), box.x() + box.width() - w)
    if h > box.height():
        y = box.y()
    else:
        y = min(max(y, box.y()), box.y() + box.height() - h)
    dialog.move(dialog.x() + (x - frame.x()), dialog.y() + (y - frame.y()))


def _layout_height(dialog: QDialog, width: int) -> int:
    """Height the layout needs at ``width``, including wrapped labels.

    ``sizeHint`` is often the height at a different width, so a resize to that
    hint is shorter than the wrapped text and Qt logs "Unable to set geometry".
    """

    hint = max(dialog.sizeHint().height(), 1)
    layout = dialog.layout()
    if layout is None or not layout.hasHeightForWidth():
        return hint
    try:
        measured = int(layout.totalHeightForWidth(width))
    except (TypeError, ValueError):
        return hint
    if measured <= 0:
        return hint
    return max(measured, hint)


def clamp_dialog(dialog: QDialog, *, width: int) -> None:
    """Keep a dialog inside the screen. Extra text scrolls inside the dialog."""

    sw, sh = screen_limit(dialog)
    max_w = min(width, max(420, sw - 48))
    max_h = max(280, sh - 48)
    dialog.setMaximumSize(max_w, max_h)
    dialog.setMinimumSize(0, 0)
    layout = dialog.layout()
    if layout is not None:
        # The layout's own minimum is the wrapped height at the narrowest width.
        # Asking for the shorter height at the real width then logs
        # "Unable to set geometry" on Windows.
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.invalidate()
        layout.activate()
    height = min(_layout_height(dialog, max_w), max_h)
    dialog.resize(max_w, height)
    _place_dialog(dialog)


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wrapping(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


_ELLIPSIS = "\u2026"
_LINE_SEP = "\u2028"


def _fits_single_line(text: str, font: QFont, option: QTextOption, avail_w: float) -> bool:
    probe = QTextLayout(text, font)
    probe.setTextOption(option)
    probe.beginLayout()
    first = probe.createLine()
    if not first.isValid():
        probe.endLayout()
        return True
    first.setLineWidth(avail_w)
    second = probe.createLine()
    probe.endLayout()
    return (not second.isValid()) and first.naturalTextWidth() <= max(1.0, avail_w - 0.5)


def _layout_text_lines(
    text: str, font: QFont, option: QTextOption, avail_w: float, line_step: float
) -> tuple[QTextLayout, list[tuple[int, int]], int]:
    layout = QTextLayout(text, font)
    layout.setTextOption(option)
    layout.beginLayout()
    spans: list[tuple[int, int]] = []
    y = 0.0
    bottom = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(avail_w)
        line.setPosition(QPointF(0.0, y))
        spans.append((line.textStart(), line.textLength()))
        bottom = y + line.height()
        y += max(line.height(), line_step)
    layout.endLayout()
    return layout, spans, math.ceil(bottom) + 2


class _WrappingPath(QLabel):
    """Multi-line path label using QTextLayout wrap-anywhere, capped cleanly at 5 lines."""

    def __init__(
        self,
        full: str,
        parent: QWidget | None = None,
        *,
        object_name: str = "",
        max_lines: int = 5,
    ) -> None:
        super().__init__(parent)
        self._max_lines = max(1, int(max_lines))
        self._sel_anchor = 0
        self._sel_cursor = 0
        self._selecting = False
        self._cache_key: tuple[str, str, int, int] | None = None
        self._cache_layout: QTextLayout | None = None
        self._cache_display = ""
        self._cache_disp_to_raw: list[int] = [0]
        self._cache_truncated = False
        self._cache_height = 0
        if object_name:
            self.setObjectName(object_name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        text = str(full or "")
        self.setToolTip(text)
        self.setText(text)

    def _margins(self) -> tuple[int, int, int, int]:
        cm = self.contentsMargins()
        margin = self.margin()
        return cm.left() + margin, cm.top() + margin, cm.right() + margin, cm.bottom() + margin

    def _invalidate_layout(self) -> None:
        self._cache_key = None
        self._cache_layout = None

    def setText(self, text: str) -> None:
        super().setText(str(text or ""))
        self._sel_anchor = 0
        self._sel_cursor = 0
        self._selecting = False
        self._invalidate_layout()
        self.updateGeometry()
        self.update()

    def hasSelectedText(self) -> bool:
        return self._sel_anchor != self._sel_cursor

    def selectionStart(self) -> int:
        if not self.hasSelectedText():
            return -1
        return min(self._sel_anchor, self._sel_cursor)

    def selectedText(self) -> str:
        if not self.hasSelectedText():
            return ""
        lo, hi = sorted((self._sel_anchor, self._sel_cursor))
        return self.text()[lo:hi]

    def setSelection(self, start: int, length: int) -> None:
        total = len(self.text())
        lo = max(0, min(int(start), total))
        hi = max(0, min(lo + max(0, int(length)), total))
        self._sel_anchor = lo
        self._sel_cursor = hi
        self.update()

    def _copy_selection(self) -> None:
        selected = self.selectedText()
        if selected:
            clipboard = QGuiApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(selected)

    def _build_layout(self, avail_w: int) -> tuple[QTextLayout, str, list[int], bool, int]:
        raw = self.text()
        font = self.font()
        width_px = max(1, int(avail_w))
        key = (raw, font.key(), width_px, self._max_lines)
        if self._cache_key == key and self._cache_layout is not None:
            return (
                self._cache_layout,
                self._cache_display,
                self._cache_disp_to_raw,
                self._cache_truncated,
                self._cache_height,
            )

        fm = QFontMetricsF(font)
        line_step = max(1.0, float(fm.lineSpacing()))
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        width_f = float(width_px)

        if not raw:
            layout = QTextLayout("", font)
            layout.setTextOption(option)
            layout.beginLayout()
            layout.endLayout()
            display_text = ""
            disp_to_raw = [0]
            truncated = False
            text_h = math.ceil(fm.height())
        else:
            prepared = raw.replace("\n", _LINE_SEP)
            full_layout, spans, full_h = _layout_text_lines(
                prepared, font, option, width_f, line_step
            )
            if len(spans) <= self._max_lines:
                layout = full_layout
                display_text = prepared
                disp_to_raw = list(range(len(raw) + 1))
                truncated = False
                text_h = max(full_h, math.ceil(fm.height()))
            else:
                kept_slices = [
                    (start, start + length) for start, length in spans[: self._max_lines - 1]
                ]
                tail_start = spans[self._max_lines - 1][0]
                tail_seg = prepared[tail_start:].split(_LINE_SEP, 1)[0]
                elided = fm.elidedText(tail_seg, Qt.TextElideMode.ElideRight, width_f)
                prefix = elided[:-1] if elided.endswith(_ELLIPSIS) else tail_seg
                prefix = prefix.rstrip(" ")
                candidate = prefix + _ELLIPSIS
                while prefix and not _fits_single_line(candidate, font, option, width_f):
                    prefix = prefix[:-1].rstrip(" ")
                    candidate = prefix + _ELLIPSIS

                parts: list[str] = []
                disp_to_raw = []
                for seg_start, seg_end in kept_slices:
                    seg_text = prepared[seg_start:seg_end]
                    if seg_text.endswith(_LINE_SEP):
                        seg_text = seg_text[:-1]
                        seg_end -= 1
                    parts.append(seg_text)
                    disp_to_raw.extend(range(seg_start, seg_end))
                    disp_to_raw.append(seg_end)
                parts.append(candidate)
                disp_to_raw.extend(range(tail_start, tail_start + len(prefix)))
                disp_to_raw.append(tail_start + len(prefix))
                disp_to_raw.append(len(raw))
                display_text = _LINE_SEP.join(parts)

                layout, _disp_spans, text_h = _layout_text_lines(
                    display_text, font, option, width_f, line_step
                )
                truncated = True
                text_h = max(text_h, math.ceil(fm.height()))

        self._cache_key = key
        self._cache_layout = layout
        self._cache_display = display_text
        self._cache_disp_to_raw = disp_to_raw
        self._cache_truncated = truncated
        self._cache_height = text_h
        return layout, display_text, disp_to_raw, truncated, text_h

    def laid_out_lines(self, width: int | None = None) -> list[tuple[str, float]]:
        """Displayed line strings and their painted widths for the given widget width."""

        left_m, _top_m, right_m, _bottom_m = self._margins()
        target_w = self.width() if width is None else int(width)
        avail_w = max(1, target_w - left_m - right_m)
        layout, display_text, _d2r, _trunc, _height = self._build_layout(avail_w)
        lines: list[tuple[str, float]] = []
        for idx in range(layout.lineCount()):
            line = layout.lineAt(idx)
            seg = display_text[line.textStart() : line.textStart() + line.textLength()]
            lines.append((seg.rstrip(_LINE_SEP), float(line.naturalTextWidth())))
        return lines

    def is_truncated(self, width: int | None = None) -> bool:
        left_m, _top_m, right_m, _bottom_m = self._margins()
        target_w = self.width() if width is None else int(width)
        avail_w = max(1, target_w - left_m - right_m)
        _layout, _disp, _d2r, truncated, _height = self._build_layout(avail_w)
        return truncated

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        left_m, top_m, right_m, bottom_m = self._margins()
        avail_w = max(1, int(width) - left_m - right_m)
        _layout, _disp, _d2r, _trunc, text_h = self._build_layout(avail_w)
        return text_h + top_m + bottom_m

    def sizeHint(self) -> QSize:
        left_m, _top_m, right_m, _bottom_m = self._margins()
        raw = self.text()
        current_w = self.width()
        if current_w > 40:
            hint_w = current_w
        else:
            fm = QFontMetricsF(self.font())
            natural_w = math.ceil(fm.horizontalAdvance(raw)) + left_m + right_m if raw else 1
            hint_w = min(max(natural_w, 1), 580)
        return QSize(hint_w, self.heightForWidth(hint_w))

    def minimumSizeHint(self) -> QSize:
        _left_m, top_m, _right_m, bottom_m = self._margins()
        fm = QFontMetricsF(self.font())
        return QSize(0, math.ceil(fm.height()) + top_m + bottom_m)

    def _hit_test(self, pos: QPointF) -> int:
        left_m, top_m, right_m, _bottom_m = self._margins()
        avail_w = max(1, self.width() - left_m - right_m)
        layout, display_text, disp_to_raw, _trunc, _height = self._build_layout(avail_w)
        count = layout.lineCount()
        if count <= 0:
            return 0
        rel_x = float(pos.x()) - float(left_m)
        rel_y = float(pos.y()) - float(top_m)
        chosen = layout.lineAt(count - 1)
        if rel_y <= 0.0:
            chosen = layout.lineAt(0)
        else:
            for idx in range(count):
                line = layout.lineAt(idx)
                next_top = (
                    layout.lineAt(idx + 1).y() if idx + 1 < count else line.y() + line.height()
                )
                if rel_y < next_top:
                    chosen = line
                    break
        disp_pos = chosen.xToCursor(rel_x)
        disp_pos = max(0, min(int(disp_pos), len(display_text)))
        return disp_to_raw[disp_pos]

    def _raw_range_to_disp(
        self, raw_lo: int, raw_hi: int, disp_to_raw: list[int], truncated: bool
    ) -> tuple[int, int]:
        last_idx = len(disp_to_raw) - 1
        if truncated and last_idx >= 1 and raw_lo > disp_to_raw[last_idx - 1]:
            disp_lo = last_idx - 1
        else:
            disp_lo = bisect.bisect_left(disp_to_raw, raw_lo)
        if truncated and last_idx >= 1 and raw_hi > disp_to_raw[last_idx - 1]:
            disp_hi = last_idx
        else:
            disp_hi = bisect.bisect_left(disp_to_raw, raw_hi)
        disp_lo = max(0, min(disp_lo, last_idx))
        disp_hi = max(disp_lo, min(disp_hi, last_idx))
        return disp_lo, disp_hi

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        del event
        painter = QPainter(self)
        self.drawFrame(painter)
        left_m, top_m, right_m, bottom_m = self._margins()
        avail_w = max(1, self.width() - left_m - right_m)
        avail_h = max(1, self.height() - top_m - bottom_m)
        clip = QRect(left_m, top_m, avail_w, avail_h)
        painter.setClipRect(clip)
        painter.setPen(self.palette().color(self.foregroundRole()))

        layout, _disp, disp_to_raw, truncated, _height = self._build_layout(avail_w)
        selections: list[QTextLayout.FormatRange] = []
        if self.hasSelectedText():
            raw_lo, raw_hi = sorted((self._sel_anchor, self._sel_cursor))
            disp_lo, disp_hi = self._raw_range_to_disp(raw_lo, raw_hi, disp_to_raw, truncated)
            if disp_hi > disp_lo:
                group = (
                    QPalette.ColorGroup.Active if self.hasFocus() else QPalette.ColorGroup.Inactive
                )
                fmt = QTextCharFormat()
                fmt.setBackground(self.palette().brush(group, QPalette.ColorRole.Highlight))
                fmt.setForeground(self.palette().brush(group, QPalette.ColorRole.HighlightedText))
                sel_range = QTextLayout.FormatRange()
                sel_range.start = disp_lo
                sel_range.length = disp_hi - disp_lo
                sel_range.format = fmt
                selections.append(sel_range)
        layout.draw(painter, QPointF(float(left_m), float(top_m)), selections)
        painter.end()

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._invalidate_layout()
            self.updateGeometry()
        self.update()

    def changeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().changeEvent(event)
        if event.type() in {
            QEvent.Type.FontChange,
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ContentsRectChange,
            QEvent.Type.LayoutDirectionChange,
        }:
            self._invalidate_layout()
            self.updateGeometry()
            self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._hit_test(event.position())
            self._sel_anchor = idx
            self._sel_cursor = idx
            self._selecting = True
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._selecting:
            self._sel_cursor = self._hit_test(event.position())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton and self._selecting:
            self._sel_cursor = self._hit_test(event.position())
            self._selecting = False
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton:
            raw = self.text()
            if not raw:
                event.accept()
                return
            idx = min(self._hit_test(event.position()), len(raw) - 1)
            seps = {"\\", "/", " ", "\t", "\n"}
            lo = idx
            hi = idx + 1
            if raw[idx] not in seps:
                while lo > 0 and raw[lo - 1] not in seps:
                    lo -= 1
                while hi < len(raw) and raw[hi] not in seps:
                    hi += 1
            self._sel_anchor = lo
            self._sel_cursor = hi
            self._selecting = False
            self.update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selection()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.setSelection(0, len(self.text()))
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        menu = QMenu(self)
        copy_action = menu.addAction("Copy")
        copy_action.setEnabled(self.hasSelectedText())
        copy_action.triggered.connect(self._copy_selection)
        select_all = menu.addAction("Select All")
        select_all.setEnabled(bool(self.text()))
        select_all.triggered.connect(lambda: self.setSelection(0, len(self.text())))
        menu.exec(event.globalPos())
        event.accept()

    def focusOutEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().focusOutEvent(event)
        self.update()


def _wrapping_path(full: str, *, object_name: str = "") -> QLabel:
    """Full path on its own row, wrapped and selectable, capped cleanly at 5 lines."""

    return _WrappingPath(full, object_name=object_name, max_lines=5)


class _ElidedPath(QLabel):
    """One line, middle-elided. The full path stays in the tooltip and can be copied from Details."""

    def __init__(self, full: str, parent: QWidget | None = None, *, object_name: str = "") -> None:
        super().__init__(parent)
        self._full = str(full or "")
        if object_name:
            self.setObjectName(object_name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setWordWrap(False)
        self.setToolTip(self._full)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(self._full)

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        width = max(40, self.contentsRect().width())
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, width))


def _open_folder(path: str) -> None:
    folder = str(Path(path).parent)
    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


def _heading(text: str, object_name: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setStyleSheet("font-weight: 600;")
    return label


def _send_notice(result: dict) -> tuple[bool, str]:
    from panelcad.diag.reporters import delivery_message

    send = result.get("send") if isinstance(result.get("send"), dict) else {}
    path = str(result.get("path") or "")
    text = str(send.get("message") or "")
    if not text:
        text = delivery_message(send, path)
    return bool(send.get("ok")), text


def _recovery_details(info: UncleanExit) -> str:
    lines: list[str] = []
    if info.reasons:
        lines.append("Markers: " + ", ".join(info.reasons))
    if info.crash_id:
        lines.append(f"Crash id: {info.crash_id}")
    if info.crash_path:
        lines.append(f"Crash record: {info.crash_path}")
    if info.project_path:
        lines.append(f"Project file: {info.project_path}")
    if info.recovery_path:
        lines.append(f"Recovery copy: {info.recovery_path}")
    fault = info.fault_text.strip()
    if fault:
        lines.append("")
        lines.append(fault)
    return "\n".join(lines) or "No extra detail was recorded."


class BugReportDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        session: Session,
        *,
        title: str = "",
        what: str = "",
        steps: str = "",
        contact: str = "",
        traceback: str = "",
        crash_id: str = "",
        include_project: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setProperty("_pc_own_fit", True)
        self.setObjectName("bugReportDialog")
        self.setWindowTitle("Report a bug")
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self._session = session
        self._window = parent
        self._traceback = traceback
        self._crash_id = crash_id
        self._created = _utc_now()

        compact = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.title_edit = QLineEdit()
        self.title_edit.setObjectName("bugTitle")
        self.title_edit.setPlaceholderText("Short summary")
        self.title_edit.setText(title)
        self.what = QTextEdit()
        self.what.setPlaceholderText("What happened?")
        self.what.setPlainText(what)
        self.what.setFixedHeight(72)
        self.what.setSizePolicy(compact)
        self.steps = QTextEdit()
        self.steps.setPlaceholderText("What did you do just before this?")
        self.steps.setPlainText(steps)
        self.steps.setFixedHeight(84)
        self.steps.setSizePolicy(compact)
        self.contact = QLineEdit()
        self.contact.setPlaceholderText("Optional")
        self.contact.setText(contact)

        self.shot = QCheckBox("Screenshot of the main window")
        self.shot.setChecked(True)
        self.project_box = QCheckBox("Current project file")
        self.project_box.setChecked(include_project)
        self.log_box = QCheckBox("Last log")
        self.log_box.setChecked(True)
        self.sys_box = QCheckBox("System info")
        self.sys_box.setChecked(True)

        self.show_preview = QCheckBox("Show what will be sent")
        self.show_preview.setObjectName("showPreview")
        self.show_preview.setChecked(False)
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("bugPreview")
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.preview.setVisible(False)
        self.preview.setMinimumHeight(120)

        root = QVBoxLayout(self)
        root.addWidget(QLabel("Report a bug"))
        form = QFormLayout()
        form.addRow("Title", self.title_edit)
        form.addRow("What happened", self.what)
        form.addRow("Steps to reproduce", self.steps)
        form.addRow("Contact name", self.contact)
        root.addLayout(form)

        include = QGroupBox("Include")
        grid = QGridLayout(include)
        boxes = (self.shot, self.project_box, self.log_box, self.sys_box)
        for index, box in enumerate(boxes):
            grid.addWidget(box, index // 2, index % 2)
        root.addWidget(include)
        root.addWidget(self.show_preview)
        root.addWidget(self.preview, 1)
        self.destination = QLabel(destination_line())
        self.destination.setObjectName("bugDestination")
        self.destination.setWordWrap(True)
        root.addWidget(self.destination)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.clicked.connect(lambda: self._commit(send=False))
        self.save_btn = save
        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("sendButton")
        self.send_btn.clicked.connect(lambda: self._commit(send=True))
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        buttons.addWidget(save)
        buttons.addWidget(self.send_btn)
        buttons.addWidget(close)
        root.addLayout(buttons)

        self.title_edit.textChanged.connect(self.refresh_preview)
        self.what.textChanged.connect(self.refresh_preview)
        self.what.textChanged.connect(self._refresh_send)
        self.steps.textChanged.connect(self.refresh_preview)
        self.contact.textChanged.connect(self.refresh_preview)
        for box in boxes:
            box.toggled.connect(self.refresh_preview)
        self.show_preview.toggled.connect(self._toggle_preview)
        self.refresh_preview()
        self._refresh_send()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self._refresh_send()
        self._fit()

    def _refresh_send(self) -> None:
        # Enabled with or without an endpoint, once the description is filled.
        # A click with nowhere to send still says the report was only saved.
        self.destination.setText(destination_line())
        ready = bool(self.what.toPlainText().strip())
        self.send_btn.setEnabled(ready)
        self.save_btn.setEnabled(ready)
        tip = "" if ready else "Describe what happened."
        self.send_btn.setToolTip(tip)
        self.save_btn.setToolTip(tip)

    def _toggle_preview(self, open_: bool) -> None:
        if open_:
            self.preview.setVisible(True)
            self._fit()
            return
        self.preview.setMinimumHeight(0)
        self.preview.setMaximumHeight(16777215)
        self.preview.setVisible(False)
        self.setMinimumSize(0, 0)
        QTimer.singleShot(0, self, self._collapse_to_contents)

    def _collapse_to_contents(self) -> None:
        """Shrink after the layout has dropped the preview. A direct resize stays tall."""

        self.setMinimumSize(0, 0)
        layout = self.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        self.adjustSize()
        self._fit()

    def _fit(self) -> None:
        _sw, sh = screen_limit(self)
        max_h = max(280, sh - 48)
        if self.preview.isVisible():
            budget = max(140, max_h - 470)
            self.preview.setMinimumHeight(budget)
            self.preview.setMaximumHeight(budget)
        clamp_dialog(self, width=760)

    def _title(self) -> str:
        typed = self.title_edit.text().strip()
        if typed:
            return typed.splitlines()[0].strip()[:120]
        text = self.what.toPlainText().strip()
        if not text:
            return "PanelCAD bug report"
        return text.splitlines()[0].strip()[:120]

    def _preview_request(self) -> ReportRequest:
        return ReportRequest(
            title=self._title(),
            description=self.what.toPlainText().strip(),
            steps=self.steps.toPlainText().strip(),
            contact=self.contact.text().strip(),
            include_log=self.log_box.isChecked(),
            include_system=self.sys_box.isChecked(),
            include_screenshot=self.shot.isChecked(),
            include_project=self.project_box.isChecked(),
            screenshot_png=b"png" if self.shot.isChecked() else None,
            project_bytes=b"project" if self.project_box.isChecked() else None,
            project_source=str(self._session.path or ""),
            traceback=self._traceback,
            created=self._created,
            crash_id=self._crash_id,
            recent_actions=recent_actions_text(self._session),
        )

    def refresh_preview(self) -> None:
        text = preview_text(self._preview_request())
        if len(text) > 20_000:
            text = text[:20_000] + "\n… preview truncated; Save writes the full log\n"
        self.preview.setPlainText(text)

    def _commit(self, *, send: bool) -> None:
        if not self.what.toPlainText().strip():
            QMessageBox.information(self, "Report a bug", "Describe what happened.")
            return
        png = grab_png(self._window) if self.shot.isChecked() else None
        try:
            result = self._session.report_bug(
                self._title(),
                self.what.toPlainText().strip(),
                include_project=self.project_box.isChecked(),
                include_screenshot=bool(png),
                send=send,
                steps=self.steps.toPlainText().strip(),
                contact=self.contact.text().strip(),
                screenshot_png=png,
                traceback=self._traceback,
                crash_id=self._crash_id,
                created=self._created,
                include_log=self.log_box.isChecked(),
                include_system=self.sys_box.isChecked(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Report a bug", str(exc))
            return
        path = str(result.get("path") or "")
        if not send:
            QMessageBox.information(self, "Report a bug", f"Saved on this computer:\n{path}")
            self.accept()
            return
        ok, text = _send_notice(result)
        if ok:
            QMessageBox.information(self, "Report a bug", text)
            self.accept()
            return
        QMessageBox.warning(self, "Report a bug", text)


class CrashDialog(QDialog):
    def __init__(self, parent: QWidget | None, record: dict) -> None:
        super().__init__(parent)
        self.setProperty("_pc_own_fit", True)
        self.setObjectName("crashDialog")
        self.setWindowTitle("PanelCAD hit an error")
        self._record = dict(record)
        self._path = str(record.get("path") or "")
        detail = self._load()
        self._session = _session_or_new(parent)

        root = QVBoxLayout(self)
        title = QLabel("PanelCAD hit an error")
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        root.addWidget(title)
        root.addWidget(
            _wrapping(
                "A crash record is on this computer. "
                "Report fills in a bug report. Save report writes a zip. Close keeps working."
            )
        )
        recovery = str(detail.get("recovery_path") or self._record.get("recovery_path") or "")
        project_path = str(detail.get("project_path") or self._record.get("project_path") or "")
        project_name = str(detail.get("project_name") or self._record.get("project_name") or "")
        sentence = recovery_sentence(
            project_path=project_path,
            project_name=project_name,
            recovery_path=recovery,
            recovery_exists=bool(recovery) and Path(recovery).is_file(),
        )
        recovery_label = _wrapping(sentence)
        recovery_label.setObjectName("crashRecovery")
        root.addWidget(recovery_label)
        tb = str(detail.get("traceback") or "")
        frame, exc_line = traceback_summary(tb)
        if not exc_line:
            exc_line = str(detail.get("exception") or "").strip()
        summary = "\n".join(line for line in (frame, exc_line) if line)
        if summary:
            first_label = _wrapping(summary)
            first_label.setObjectName("crashTraceFirst")
            root.addWidget(first_label)
        self.tb_toggle = QCheckBox("Show traceback")
        self.tb_toggle.setObjectName("showTraceback")
        self.tb_toggle.setChecked(False)
        self.tb_view = QPlainTextEdit()
        self.tb_view.setObjectName("crashTrace")
        self.tb_view.setReadOnly(True)
        self.tb_view.setPlainText(tb)
        self.tb_view.setVisible(False)
        self.tb_view.setMinimumHeight(80)
        self.tb_view.setMaximumHeight(160)
        if tb.strip():
            root.addWidget(self.tb_toggle)
            root.addWidget(self.tb_view, 1)
            self.tb_toggle.toggled.connect(self._toggle_trace)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        report = QPushButton("Report")
        report.setObjectName("primary")
        report.clicked.connect(self._report)
        save = QPushButton("Save report")
        save.clicked.connect(self._save)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        buttons.addWidget(report)
        buttons.addWidget(save)
        buttons.addWidget(close)
        root.addLayout(buttons)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self._fit()

    def _toggle_trace(self, open_: bool) -> None:
        self.tb_view.setVisible(open_)
        self._fit()

    def _fit(self) -> None:
        clamp_dialog(self, width=680)

    def _load(self) -> dict:
        if self._path and Path(self._path).is_file():
            try:
                return load_crash(self._path)
            except (OSError, ValueError):
                return dict(self._record)
        return dict(self._record)

    def _save(self) -> None:
        detail = self._load()
        try:
            result = self._session.report_bug(
                "PanelCAD hit an error",
                str(detail.get("exception") or "Unhandled error"),
                include_project=False,
                include_screenshot=False,
                send=False,
                traceback=str(detail.get("traceback") or ""),
                crash_id=str(detail.get("id") or self._record.get("id") or ""),
            )
        except Exception as exc:
            QMessageBox.warning(self, "PanelCAD hit an error", str(exc))
            return
        QMessageBox.information(
            self,
            "PanelCAD hit an error",
            f"Saved on this computer:\n{result.get('path')}",
        )

    def _report(self) -> None:
        detail = self._load()
        dlg = BugReportDialog(
            self.parentWidget() or self,
            self._session,
            title="PanelCAD hit an error",
            what=str(detail.get("exception") or "Unhandled error"),
            traceback=str(detail.get("traceback") or ""),
            crash_id=str(detail.get("id") or ""),
        )
        dlg.exec()


class RecoveryDialog(QDialog):
    def __init__(self, parent: QWidget | None, session: Session, info: UncleanExit) -> None:
        super().__init__(parent)
        self.setProperty("_pc_own_fit", True)
        self.setObjectName("recoveryDialog")
        self.setWindowTitle("PanelCAD")
        self._session = session
        self._info = info
        self._window = parent
        recovery = info.recovery_path
        has_recovery = bool(recovery) and Path(recovery).is_file()

        root = QVBoxLayout(self)
        title = QLabel("PanelCAD closed unexpectedly last time.")
        title.setObjectName("recoveryLead")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        title.setWordWrap(True)
        root.addWidget(title)
        when = plain_when(info.when)
        if when:
            root.addWidget(_wrapping(f"Last active {when}"))
        root.addWidget(_heading("Project", "recoveryProjectHeading"))
        if info.project_name:
            root.addWidget(_wrapping(info.project_name))
        if info.project_path:
            root.addWidget(_wrapping_path(info.project_path, object_name="recoveryProjectPath"))
        if not info.project_name and not info.project_path:
            root.addWidget(QLabel("No project was open."))
        root.addWidget(_heading("Recovery copy", "recoveryCopyHeading"))
        if has_recovery:
            copy_row = QHBoxLayout()
            copy_row.addWidget(_ElidedPath(recovery, object_name="recoveryCopyPath"), 1)
            opener = QPushButton("Open folder")
            opener.setObjectName("recoveryOpenFolder")
            opener.clicked.connect(lambda _checked=False, path=recovery: _open_folder(path))
            copy_row.addWidget(opener)
            root.addLayout(copy_row)
        else:
            root.addWidget(QLabel("No recovery copy was saved."))
        self.details = QCheckBox("Details")
        self.details.setObjectName("recoveryDetails")
        self.details.setChecked(False)
        self.details_view = QPlainTextEdit()
        self.details_view.setObjectName("recoveryDetailsText")
        self.details_view.setReadOnly(True)
        self.details_view.setPlainText(_recovery_details(info))
        self.details_view.setVisible(False)
        self.details_view.setMinimumHeight(72)
        self.details_view.setMaximumHeight(140)
        self.details.toggled.connect(self._toggle_details)
        root.addWidget(self.details)
        root.addWidget(self.details_view)
        self.destination = QLabel(destination_line())
        self.destination.setObjectName("recoveryDestination")
        self.destination.setWordWrap(True)
        root.addWidget(self.destination)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        send = QPushButton("Send report")
        send.setObjectName("primary")
        send.clicked.connect(self._send)
        send.setEnabled(True)
        reopen = QPushButton("Reopen recovery copy")
        reopen.setEnabled(has_recovery)
        reopen.clicked.connect(self._reopen)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        buttons.addWidget(send)
        buttons.addWidget(reopen)
        buttons.addWidget(close)
        root.addLayout(buttons)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self._fit()

    def _toggle_details(self, open_: bool) -> None:
        self.details_view.setVisible(open_)
        self._fit()

    def _fit(self) -> None:
        clamp_dialog(self, width=640)

    def _send(self) -> None:
        description = "PanelCAD closed unexpectedly last time."
        if self._info.project_name or self._info.project_path:
            description += f"\nProject: {self._info.project_name} {self._info.project_path}".rstrip()
        if self._info.recovery_path:
            description += f"\nRecovery copy: {self._info.recovery_path}"
        traceback = self._info.fault_text
        crash_id = self._info.crash_id
        if self._info.crash_path and Path(self._info.crash_path).is_file():
            try:
                detail = load_crash(self._info.crash_path)
            except (OSError, ValueError):
                detail = {}
            traceback = str(detail.get("traceback") or traceback)
            crash_id = str(detail.get("id") or crash_id)
            if detail.get("exception"):
                description = str(detail["exception"]) + "\n" + description
        try:
            result = self._session.report_bug(
                "PanelCAD closed unexpectedly",
                description,
                include_project=False,
                include_screenshot=False,
                send=True,
                traceback=traceback,
                crash_id=crash_id,
            )
        except Exception as exc:
            QMessageBox.warning(self, "PanelCAD", str(exc))
            return
        ok, text = _send_notice(result)
        if ok:
            QMessageBox.information(self, "PanelCAD", text)
        else:
            QMessageBox.warning(self, "PanelCAD", text)

    def _reopen(self) -> None:
        path = Path(self._info.recovery_path)
        window = self._window
        if window is None or not hasattr(window, "open_recovery"):
            QMessageBox.warning(self, "PanelCAD", f"Recovery copy:\n{path}")
            return
        project = self._info.project_path.strip() or None
        window.open_recovery(path, project)
        self.accept()




def __getattr__(name: str):
    """Settings lives with Appearance. Importing it from here stays valid."""

    if name == "SettingsDialog":
        from panelcad.gui.settings_dialog import SettingsDialog

        return SettingsDialog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")



def _session_or_new(parent: QWidget | None) -> Session:
    session = getattr(parent, "session", None)
    if isinstance(session, Session):
        return session
    return Session.create("Crash report")


def offer_unclean_exit(window: QWidget, info: UncleanExit) -> None:
    from panelcad.gui.splash import close_splash

    close_splash()
    session = getattr(window, "session", None)
    if not isinstance(session, Session):
        session = Session.create("Untitled Panel")
    try:
        RecoveryDialog(window, session, info).exec()
    finally:
        acknowledge_unclean(info)
