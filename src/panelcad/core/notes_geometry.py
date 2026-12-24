"""Pure geometry and text-wrapping helpers for schematic note blocks."""

from __future__ import annotations

from collections.abc import Callable

from panelcad.core.models import Component, Sheet

NOTE_MIN_WIDTH_MM = 28.0
NOTE_DEFAULT_MAX_WIDTH_MM = 140.0
NOTE_FRAME_PAD_MM = 1.0

_text_width_provider: Callable[[str, float], float | None] | None = None


def register_note_text_width_provider(
    provider: Callable[[str, float], float | None] | None,
) -> None:
    """Register an optional font-metrics width callback (e.g. from the renderer)."""

    global _text_width_provider
    _text_width_provider = provider


def _positive_float(value: object) -> float | None:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if parsed > 0:
        return parsed
    return None


def _has_explicit_note_size(component: Component) -> bool:
    return (
        _positive_float(component.properties.get("width")) is not None
        or _positive_float(component.properties.get("height")) is not None
    )


def _approx_note_text_width(text: str, size: float) -> float:
    """Conservative proportional glyph-width estimate for Arial/DejaVu sans-serif."""

    total_em = 0.0
    for ch in text:
        if ch in "W@":
            total_em += 0.98
        elif ch in "M%":
            total_em += 0.88
        elif ch in "wm":
            total_em += 0.82
        elif ch in "OQGDCHNU":
            total_em += 0.78
        elif "A" <= ch <= "Z":
            if ch in "IJ":
                total_em += 0.42
            elif ch == "L":
                total_em += 0.60
            else:
                total_em += 0.72
        elif ch in "iljtfr.,:;!' ":
            total_em += 0.40
        else:
            total_em += 0.62
    return total_em * float(size) * 1.03


def _note_text_width(text: str, size: float) -> float:
    """Measured glyph width when a provider is registered, else conservative estimate."""

    if not text:
        return 0.0
    approx = _approx_note_text_width(text, size)
    provider = _text_width_provider
    if provider is not None:
        try:
            measured = provider(text, size)
        except (ImportError, RuntimeError, TypeError, ValueError):
            measured = None
        if measured is not None:
            return max(approx, float(measured))
    return approx


def _break_long_token(word: str, usable: float, size: float) -> list[str]:
    chunks: list[str] = []
    cur = ""
    for ch in word:
        trial = cur + ch
        if cur and _note_text_width(trial, size) > usable:
            chunks.append(cur)
            cur = ch
        else:
            cur = trial
    if cur:
        chunks.append(cur)
    return chunks


def note_lines(raw: str, width: float, size: float = 2.6) -> list[str]:
    """Wrap note text so each line fits inside the box with padding."""

    pad = 8.0 * (float(size) / 2.6)
    usable = max(8.0, float(width) - pad)
    lines: list[str] = []
    for para in str(raw or "").replace("\r", "").split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        line = ""
        for word in words:
            if _note_text_width(word, size) > usable:
                if line:
                    lines.append(line)
                    line = ""
                chunks = _break_long_token(word, usable, size)
                lines.extend(chunks[:-1])
                line = chunks[-1] if chunks else ""
                continue
            trial = word if not line else f"{line} {word}"
            if _note_text_width(trial, size) <= usable or not line:
                line = trial
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
    return lines or [""]


def notes_box(
    component: Component,
    scale: float = 1.0,
    *,
    max_width: float | None = None,
) -> tuple[float, float]:
    """Fitted notes rectangle from the text, not the 372×196 library default."""
    s = scale if scale > 0 else 1.0
    raw = str(component.properties.get("text") or component.properties.get("tag") or "")
    size = 2.6 * s
    explicit_w = _positive_float(component.properties.get("width"))
    explicit_h = _positive_float(component.properties.get("height"))
    if explicit_w is not None:
        width = explicit_w * s
    elif not raw.strip():
        width = 40.0 * s
    else:
        longest = max(
            (_note_text_width(" ".join(p.split()), size) for p in raw.replace("\r", "").split("\n")),
            default=0.0,
        )
        cap = NOTE_DEFAULT_MAX_WIDTH_MM * s
        if max_width is not None:
            cap = min(cap, max(NOTE_MIN_WIDTH_MM * s, float(max_width)))
        width = max(NOTE_MIN_WIDTH_MM * s, min(longest + 8.0 * s, cap))
    if not raw.strip():
        h = 16.0 * s
    else:
        n = max(1, len(note_lines(raw, width, size)))
        h = (10.0 + n * (2.6 + 1.8) + 4.0) * s
    if explicit_h is not None:
        h = max(h, explicit_h * s)
    return (width, h)


def notes_rect(
    component: Component,
    sheet: Sheet | None = None,
    scale: float | None = None,
) -> tuple[float, float, float, float]:
    """Drawn (x, y, w, h) for a notes block, clamped inside the frame unless explicitly sized."""

    s = component.visual_scale() if scale is None else (scale if scale > 0 else 1.0)
    if sheet is not None and not _has_explicit_note_size(component):
        from panelcad.core.zones import zone_grid

        grid = zone_grid(sheet)
        wx, wy, ww, wh = grid.wx, grid.wy, grid.ww, grid.wh
        avail_w = max(NOTE_MIN_WIDTH_MM * s, ww - 2.0 * NOTE_FRAME_PAD_MM)
        w, h = notes_box(component, s, max_width=avail_w)
        ox = float(component.x)
        oy = float(component.y)
        ox = min(ox, wx + ww - NOTE_FRAME_PAD_MM - w)
        ox = max(ox, wx + NOTE_FRAME_PAD_MM)
        oy = min(oy, wy + wh - NOTE_FRAME_PAD_MM - h)
        oy = max(oy, wy + NOTE_FRAME_PAD_MM)
        return (ox, oy, w, h)
    w, h = notes_box(component, s)
    return (float(component.x), float(component.y), w, h)
