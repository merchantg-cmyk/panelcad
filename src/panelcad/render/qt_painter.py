from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)

from panelcad.render.painter import Painter

_FONT_FAMILY: str | None = None
_FONTS_READY = False
_GLYPH_PX = 72

_FONT_CACHE: dict[tuple[str, bool], tuple[QFont, QFontMetricsF]] = {}
_ADVANCE_CACHE: dict[tuple[str, bool, str], float] = {}
_ADVANCE_CACHE_MAX = 4096

_COLOR_CACHE: dict[str, QColor] = {}
_PEN_CACHE: dict[tuple[str, float], QPen] = {}
_STYLE_CACHE_MAX = 1024
_NO_BRUSH: QBrush | None = None
_UNSET = object()


def _no_brush() -> QBrush:
    global _NO_BRUSH
    if _NO_BRUSH is None:
        _NO_BRUSH = QBrush(Qt.BrushStyle.NoBrush)
    return _NO_BRUSH


def _cached_color(color: str) -> QColor:
    key = str(color)
    cached = _COLOR_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_COLOR_CACHE) >= _STYLE_CACHE_MAX:
        _COLOR_CACHE.clear()
    qc = QColor(key)
    _COLOR_CACHE[key] = qc
    return qc


def _cached_pen(color: str, width: float) -> QPen:
    key = (str(color), float(width))
    cached = _PEN_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_PEN_CACHE) >= _STYLE_CACHE_MAX:
        _PEN_CACHE.clear()
    pen = QPen(_cached_color(key[0]), key[1])
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    _PEN_CACHE[key] = pen
    return pen


def _make_font(family: str, bold: bool) -> QFont:
    font = QFont(family)
    font.setPixelSize(_GLYPH_PX)
    if bold:
        font.setBold(True)
        font.setWeight(QFont.Weight.Bold)
    font.setHintingPreference(QFont.PreferNoHinting)
    font.setStyleStrategy(QFont.PreferAntialias)
    return font


def _gui_font_metrics(family: str, bold: bool) -> tuple[QFont, QFontMetricsF]:
    key = (family, bool(bold))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_FONT_CACHE) >= 64:
        _FONT_CACHE.clear()
    font = _make_font(family, bold)
    fm = QFontMetricsF(font)
    _FONT_CACHE[key] = (font, fm)
    return font, fm


def _gui_advance_px(family: str, bold: bool, text: str, fm: QFontMetricsF) -> float:
    key = (family, bool(bold), text)
    cached = _ADVANCE_CACHE.get(key)
    if cached is not None:
        return cached
    adv = float(fm.horizontalAdvance(text))
    if len(_ADVANCE_CACHE) >= _ADVANCE_CACHE_MAX:
        _ADVANCE_CACHE.clear()
    _ADVANCE_CACHE[key] = adv
    return adv


def draw_world_text(
    painter: QPainter,
    x: float,
    y: float,
    text: str,
    size_mm: float,
    align: str = "middle",
    rotate: float = 0,
    *,
    bold: bool = False,
    color: str | None = None,
    min_size_mm: float = 0.9,
) -> None:
    """Draw text `size_mm` tall in the painter's world units.

    Glyphs are shaped at a large pixel size, then scaled. Drawing at 1–3 px
    and letting the world transform blow them up mashes letters together.
    """
    if not text:
        return
    floor = max(0.1, float(min_size_mm))
    size_mm = max(floor, float(size_mm))
    family = _font_family()
    scale = size_mm / float(_GLYPH_PX)
    if _on_gui_thread():
        font, fm = _gui_font_metrics(family, bold)
        advance = _gui_advance_px(family, bold, text, fm) * scale
    else:
        font = _make_font(family, bold)
        fm = QFontMetricsF(font)
        advance = float(fm.horizontalAdvance(text)) * scale
    local_x = 0.0
    if align == "middle":
        local_x = -advance / 2.0
    elif align == "end":
        local_x = -advance
    from panelcad.theme import active_screen_ink

    ink = color or active_screen_ink() or "#111111"
    painter.save()
    painter.setPen(_cached_color(ink))
    painter.setBrush(_no_brush())
    painter.setFont(font)
    painter.translate(x, y)
    if rotate:
        painter.rotate(rotate)
    painter.translate(local_x, 0.0)
    painter.scale(scale, scale)
    painter.drawText(QPointF(0.0, 0.0), text)
    painter.restore()


def text_width_mm(
    text: str,
    size_mm: float,
    *,
    bold: bool = False,
    min_size_mm: float = 0.9,
) -> float:
    """Advance of ``text`` in the same font and size as ``draw_world_text``."""

    return text_advance_mm(text, size_mm, bold=bold, min_size_mm=min_size_mm)


def _on_gui_thread() -> bool:
    import threading
    from PySide6.QtCore import QCoreApplication, QThread

    app = QCoreApplication.instance()
    if app is not None:
        return QThread.currentThread() is app.thread()
    return threading.current_thread() is threading.main_thread()


def text_advance_mm(
    text: str,
    size_mm: float,
    *,
    bold: bool = False,
    min_size_mm: float = 0.9,
) -> float:
    """Width of ``text`` in millimetres, using the same font the page draws."""

    if not text:
        return 0.0
    floor = max(0.1, float(min_size_mm))
    size_mm = max(floor, float(size_mm))
    if not _on_gui_thread():
        # QFont/QFontMetricsF/QFontDatabase are not thread-safe on Windows
        # platform font engines; never construct Qt font objects off the GUI thread.
        from panelcad.core.ink import TEXT_ADVANCE

        return float(len(text)) * size_mm * (TEXT_ADVANCE * (1.06 if bold else 1.0))
    family = _font_family()
    _font, fm = _gui_font_metrics(family, bold)
    advance = _gui_advance_px(family, bold, text, fm)
    return advance * (size_mm / float(_GLYPH_PX))


def _add_font(path: Path) -> str | None:
    if not path.is_file():
        return None
    fid = QFontDatabase.addApplicationFont(str(path))
    if fid == -1:
        return None
    families = QFontDatabase.applicationFontFamilies(fid)
    return families[0] if families else None


def _font_family() -> str:
    """Load a real TTF. Named families like 'Segoe UI' tofu under offscreen/PDF."""
    global _FONT_FAMILY, _FONTS_READY
    if _FONTS_READY and _FONT_FAMILY:
        return _FONT_FAMILY
    from panelcad.qt_app import ensure_qt_app

    ensure_qt_app()
    if _FONTS_READY and _FONT_FAMILY:
        return _FONT_FAMILY
    regulars = [
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    ]
    bolds = [
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
        Path(r"C:\Windows\Fonts\segoeuib.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ]
    family = None
    for path in regulars:
        family = _add_font(path)
        if family:
            break
    for path in bolds:
        _add_font(path)
    _FONT_FAMILY = family or "Sans Serif"
    _FONTS_READY = True
    return _FONT_FAMILY


def _screen_or_adapt(color: str) -> str:
    """Keep an explicit canvas token. Adapt every other print hex for the sheet."""

    from panelcad.theme import CanvasColor, adapt_print_color

    if isinstance(color, CanvasColor):
        return str(color)
    return adapt_print_color(color)


# Screen cream used as "paper" inside symbols/title-block cells. Print remaps to white.
_PRINT_FILL = {
    "#f7f4ea": "#ffffff",
    "#fbfaf3": "#ffffff",
    "#ece8dc": "#f2f2f2",
    "#fff8e1": "#ffffff",
    "#fffef8": "#ffffff",
}


class QtPainter(Painter):
    """Adapter so the title-block / sheet frame can draw into the GUI canvas and PDF."""

    def __init__(self, qp: QPainter, *, print_paper: bool = False) -> None:
        self.qp = qp
        self._print_paper = print_paper
        self._stroke_key: tuple[str, float] = ("#111111", 0.35)
        self._fill_target: str | None = None
        self._pen_key: tuple[str, float] | None = None
        self._fill_key: object = _UNSET

    def set_stroke(self, color: str, width: float) -> None:
        if not self._print_paper:
            color = _screen_or_adapt(color)
        self._stroke_key = (str(color), float(width))

    def set_fill(self, color: str | None) -> None:
        if color and self._print_paper:
            color = _PRINT_FILL.get(color.lower(), color)
        elif color:
            color = _screen_or_adapt(color)
        self._fill_target = str(color) if color else None

    def _pen(self) -> QPen:
        return _cached_pen(self._stroke_key[0], self._stroke_key[1])

    def _apply(self) -> None:
        if self._pen_key != self._stroke_key:
            self.qp.setPen(_cached_pen(self._stroke_key[0], self._stroke_key[1]))
            self._pen_key = self._stroke_key
        if self._fill_key is _UNSET or self._fill_key != self._fill_target:
            if self._fill_target is None:
                self.qp.setBrush(_no_brush())
            else:
                self.qp.setBrush(_cached_color(self._fill_target))
            self._fill_key = self._fill_target

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        self._apply()
        self.qp.drawRect(QRectF(x, y, w, h))

    def knockout_rect(self, x: float, y: float, w: float, h: float) -> None:
        color = self.paper_color() or "#ffffff"
        self.qp.save()
        self.qp.setPen(Qt.PenStyle.NoPen)
        self.qp.setBrush(_cached_color(color))
        self.qp.drawRect(QRectF(x, y, w, h))
        self.qp.restore()

    def paper_color(self) -> str | None:
        if self._print_paper:
            return "#ffffff"
        from panelcad.theme import canvas_hex

        return str(canvas_hex("paper"))

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self._apply()
        self.qp.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def circle(self, x: float, y: float, r: float) -> None:
        self._apply()
        self.qp.drawEllipse(QPointF(x, y), r, r)

    def arc(self, cx: float, cy: float, radius: float, start_deg: float, sweep_deg: float) -> None:
        """0° at +X. Positive sweep is counter-clockwise toward the top of the page.

        That is the mathematical sense used by the cutout arc, including when
        page Y increases downward.
        """

        if radius <= 0 or abs(sweep_deg) < 1e-9:
            return
        self._apply()
        rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
        path = QPainterPath()
        path.arcMoveTo(rect, start_deg)
        path.arcTo(rect, start_deg, sweep_deg)
        self.qp.strokePath(path, self._pen())

    def polyline(self, points: list[tuple[float, float]]) -> None:
        if len(points) < 2:
            return
        self._apply()
        self.qp.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))

    def polygon(self, points: list[tuple[float, float]]) -> None:
        if len(points) < 3:
            return
        self._apply()
        self.qp.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        align: str = "middle",
        rotate: float = 0,
        *,
        bold: bool = False,
        color: str | None = None,
        min_size_mm: float = 0.9,
    ) -> None:
        draw_world_text(
            self.qp,
            x,
            y,
            text,
            size,
            align,
            rotate=rotate,
            bold=bold,
            color=color,
            min_size_mm=min_size_mm,
        )

    def image(self, path: str, x: float, y: float, w: float, h: float) -> None:
        target = QRectF(x, y, w, h)
        suffix = path.lower()
        if suffix.endswith(".svg"):
            from PySide6.QtSvg import QSvgRenderer

            renderer = QSvgRenderer(path)
            if renderer.isValid():
                renderer.render(self.qp, target)
                self._pen_key = None
                self._fill_key = _UNSET
            return
        from panelcad.render.images import cached_qimage

        img = cached_qimage(path)
        if img.isNull():
            return
        iw, ih = img.width(), img.height()
        if iw <= 0 or ih <= 0:
            return
        scale = min(w / iw, h / ih)
        dw, dh = iw * scale, ih * scale
        dx = x + (w - dw) / 2.0
        dy = y + (h - dh) / 2.0
        self.qp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.qp.drawImage(QRectF(dx, dy, dw, dh), img)
