"""Targeted regression tests for hot-path performance and exact equivalence."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from panelcad.core.geometry import Point, point_to_segment_dist
from panelcad.core.primitives import Primitive
from panelcad.core.route import route_orthogonal
from panelcad.diag.redact import redact_secrets
from panelcad.importer.vectors import _SegIndex, _ink_score
from panelcad.render.wire_labels import _segment_meets_box


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_redact_secrets_linear_time_and_exact_patterns() -> None:
    """redact_secrets stays O(N) on long non-matching strings and redacts all credential shapes."""

    for payload in (
        "a" * 20_000,
        "secret_" * 3_000,
        "http://example.invalid/" * 1_500,
        "https://example.invalid/" + "hooks/" * 1_500 + "short",
    ):
        t0 = time.perf_counter()
        result = redact_secrets(payload)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1, f"redact_secrets took {elapsed:.3f}s on {len(payload)}-char input"
        assert result == payload

    sample = "\n".join(
        [
            "bot=xoxb-123456-abcdefg",
            "app=xapp-1-ABCDEFGH123",
            "slack=https://hooks.slack.com/services/T00/B00/secret12345",
            "discord=https://discord.com/api/webhooks/12345/token67890",
            "custom=https://relay.example.invalid/hooks/room/secretvalue99",
            "gh=ghp_1234567890abcdef123456",
            "pat=github_pat_1234567890abcdef123456",
            "ai=sk-1234567890abcdef",
            "Authorization: Bearer abcdef1234567890",
            "https://user:pass@host.example.invalid/path",
            "https://api.example.invalid/v1?api_key=supersecret123&ok=1",
            "panel_api_key=abcd1234wxyz",
            "my_secret: 9876543210",
            "db_password=correcthorse",
            "https://docs.example.invalid/hooks/short",
        ]
    )
    redacted = redact_secrets(sample)
    for leaked in (
        "xoxb-123456-abcdefg",
        "xapp-1-ABCDEFGH123",
        "hooks.slack.com",
        "token67890",
        "secretvalue99",
        "ghp_1234567890abcdef123456",
        "github_pat_1234567890abcdef123456",
        "sk-1234567890abcdef",
        "abcdef1234567890",
        "user:pass@",
        "supersecret123",
        "abcd1234wxyz",
        "9876543210",
        "correcthorse",
    ):
        assert leaked not in redacted, f"secret leaked: {leaked}"
    assert "https://relay.example.invalid/hooks/room/[redacted]" in redacted
    assert "Authorization: Bearer [redacted]" in redacted
    assert "panel_api_key=[redacted]" in redacted
    assert "my_secret: [redacted]" in redacted
    assert "db_password=[redacted]" in redacted
    assert "https://docs.example.invalid/hooks/short" in redacted


def test_seg_index_and_ink_score_exact_hits_partials_misses_and_limit() -> None:
    """_SegIndex and _ink_score compute exact match scores, partial scores, misses, and limit exits."""

    device = SimpleNamespace(
        primitives=[
            Primitive(type="line", x=0.0, y=0.0, x2=10.0, y2=0.0),
            Primitive(type="line", x=10.0, y=0.0, x2=10.0, y2=10.0),
            Primitive(type="line", x=0.0, y=10.0, x2=10.0, y2=10.0),
            Primitive(type="circle", x=5.0, y=5.0, r=4.0),
        ]
    )
    ox, oy = 50.0, 60.0
    circle_pts = [
        [ox + 5.0 + 4.0 * math.cos(2.0 * math.pi * k / 16.0), oy + 5.0 + 4.0 * math.sin(2.0 * math.pi * k / 16.0)]
        for k in range(17)
    ]
    curves = [{"kind": "curve", "role": "ink", "points": circle_pts}]

    # Exact hit on all 3 segments + 1 circle => score == 1.0
    exact_lines = [
        {"a": [ox, oy], "b": [ox + 10.0, oy], "role": "ink"},
        {"a": [ox + 10.0, oy], "b": [ox + 10.0, oy + 10.0], "role": "ink"},
        {"a": [ox, oy + 10.0], "b": [ox + 10.0, oy + 10.0], "role": "ink"},
    ]
    assert _ink_score(device, ox, oy, exact_lines, curves) == pytest.approx(1.0, abs=1e-12)

    # Partial hit: 1 endpoint match (0 slack), 1 body-cover match (0.5mm offset), 1 miss, 1 circle hit
    partial_lines = [
        {"a": [ox, oy], "b": [ox + 10.0, oy], "role": "ink"},
        {"a": [ox + 10.5, oy - 5.0], "b": [ox + 10.5, oy + 15.0], "role": "ink"},
    ]
    expected_partial = 3.0 / 4.0 - 0.5 * 0.004
    assert _ink_score(device, ox, oy, partial_lines, curves) == pytest.approx(expected_partial, abs=1e-12)

    # Limit early-exit returns an upper bound strictly below limit when unreachable
    early = _ink_score(device, ox, oy, partial_lines, [], limit=0.9)
    assert early < 0.9

    # Far miss returns exact 0.0
    assert _ink_score(device, ox + 200.0, oy + 200.0, exact_lines, curves) == 0.0

    # _SegIndex.near and any_in cover single-cell and multi-cell queries without duplicates
    segs = [
        ((0.0, 0.0), (20.0, 0.0)),
        ((50.0, 50.0), (52.0, 50.0)),
    ]
    index = _SegIndex(segs, cell=8.0)
    assert index.any_in(49.0, 49.0, 53.0, 51.0) is True
    assert index.any_in(100.0, 100.0, 105.0, 105.0) is False
    near_long = index.near(((2.0, 0.0), (18.0, 0.0)), margin=1.0)
    assert near_long == [((0.0, 0.0), (20.0, 0.0))]
    near_single = index.near(((50.5, 50.0), (51.5, 50.0)), margin=0.2)
    assert near_single == [((50.0, 50.0), (52.0, 50.0))]


def test_theme_event_filter_fast_path_handles_dialog_show_and_resize(monkeypatch: pytest.MonkeyPatch) -> None:
    """Theme watcher skips non-Show/Resize events early and still handles Show/Resize on QWidget/QDialog."""

    from panelcad.gui import theme as gui_theme

    app = _qt_app()
    watcher = gui_theme._ThemeHooks(app)
    titlebar_calls: list[QWidget] = []
    clamp_calls: list[QWidget] = []
    monkeypatch.setattr(gui_theme, "apply_titlebar", titlebar_calls.append)
    monkeypatch.setattr(gui_theme, "clamp_widget_to_screen", clamp_calls.append)

    # Non-Show/Resize events exit immediately without calling titlebar/clamp
    plain_obj = QObject()
    assert watcher.eventFilter(plain_obj, QEvent(QEvent.Type.Paint)) is False
    assert watcher.eventFilter(plain_obj, QEvent(QEvent.Type.Show)) is False
    assert titlebar_calls == []
    assert clamp_calls == []

    widget = QWidget()
    dialog = QDialog()
    try:
        assert watcher.eventFilter(widget, QEvent(QEvent.Type.MouseMove)) is False
        assert titlebar_calls == []
        assert watcher.eventFilter(widget, QEvent(QEvent.Type.Show)) is False
        assert titlebar_calls == [widget]
        assert clamp_calls == []

        assert watcher.eventFilter(dialog, QEvent(QEvent.Type.Show)) is False
        assert titlebar_calls == [widget, dialog]
        assert clamp_calls == [dialog]

        assert watcher.eventFilter(dialog, QEvent(QEvent.Type.Resize)) is False
        assert clamp_calls == [dialog, dialog]
    finally:
        dialog.close()
        widget.close()
        dialog.deleteLater()
        widget.deleteLater()
        watcher.deleteLater()


def test_geometry_and_route_hotpaths_exact() -> None:
    """point_to_segment_dist, _segment_meets_box, and route_orthogonal remain exact."""

    assert point_to_segment_dist(5.0, 3.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(3.0, abs=1e-12)
    assert point_to_segment_dist(-3.0, 4.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(5.0, abs=1e-12)
    assert point_to_segment_dist(4.0, 5.0, 0.0, 0.0, 0.0, 10.0) == pytest.approx(4.0, abs=1e-12)
    assert point_to_segment_dist(0.0, 1.0, 0.0, 0.0, 1.0, 1.0) == pytest.approx(math.sqrt(0.5), abs=1e-12)

    box = (10.0, 10.0, 20.0, 20.0)
    assert _segment_meets_box(Point(x=0.0, y=15.0), Point(x=30.0, y=15.0), box) is True
    assert _segment_meets_box(Point(x=0.0, y=5.0), Point(x=30.0, y=5.0), box) is False
    assert _segment_meets_box(Point(x=0.0, y=0.0), Point(x=25.0, y=25.0), box) is True
    assert _segment_meets_box(Point(x=0.0, y=18.0), Point(x=12.0, y=30.0), box) is False

    obstacles = [(40.0, 10.0, 60.0, 50.0)]
    pts = route_orthogonal(
        20.0,
        30.0,
        "right",
        80.0,
        30.0,
        "left",
        obstacles,
        bounds=(0.0, 0.0, 120.0, 80.0),
    )
    assert pts[0] == Point(x=20.0, y=30.0)
    assert pts[-1] == Point(x=80.0, y=30.0)
    for a, b in zip(pts, pts[1:]):
        assert abs(a.x - b.x) < 1e-4 or abs(a.y - b.y) < 1e-4
