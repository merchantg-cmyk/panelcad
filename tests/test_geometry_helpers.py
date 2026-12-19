"""Shared geometry helpers in ``panelcad.core.geometry`` and a shrink-only AST ratchet.

PR #26 (0934833) added duplicate copies of ``_collapse_collinear`` in both
``render/crossings.py`` and ``render/junctions.py``, plus ``_pt_seg_dist`` and
``_point_to_seg_dist`` alongside existing point-to-segment distance copies across
``core/``, ``importer/``, ``render/``, ``gui/``, and ``tests/``.

Canonical implementations live in ``panelcad.core.geometry`` (``collapse_collinear``
and ``point_to_segment_dist``), and this ratchet rejects any new local copy.
"""

from __future__ import annotations

import ast
import math
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = (ROOT / "src", ROOT / "tests")
CANONICAL_PATH = "src/panelcad/core/geometry.py"

COLLINEAR_NAME_RE = re.compile(r"^_?collapse_collinear$")
SEG_DIST_NAME_RE = re.compile(
    r"^_?(?:(?:pt|point)_(?:to_)?)?seg(?:ment)?_dist(?:ance)?$"
    r"|^_?dist_(?:pt|point)_(?:to_)?seg(?:ment)?$"
)

# Specialized helper that is not clamped point-to-segment distance:
# label_avoid._segment_distance returns 10**6 when the perpendicular projection
# falls outside [0, 1]. Delete this line if that function is ever removed.
LOCAL_GEOMETRY_HELPERS = frozenset(
    {
        "src/panelcad/render/label_avoid.py:_segment_distance",
    }
)


def _local_geometry_helpers(roots: tuple[Path, ...] = SCAN_ROOTS, base: Path = ROOT) -> dict[str, str]:
    """Return ``{"posix/path.py:qualname": kind}`` for local geometry helper defs."""

    found: dict[str, str] = {}

    def walk(node: ast.AST, prefix: str, rel: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                if COLLINEAR_NAME_RE.match(child.name):
                    found[f"{rel}:{qual}"] = "collapse_collinear"
                elif SEG_DIST_NAME_RE.match(child.name):
                    found[f"{rel}:{qual}"] = "point_to_segment_dist"
                walk(child, qual, rel)
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}.{child.name}" if prefix else child.name, rel)
            else:
                walk(child, prefix, rel)

    for scan_root in roots:
        if not scan_root.exists():
            continue
        for path in sorted(scan_root.rglob("*.py")):
            rel = path.relative_to(base).as_posix()
            if rel == CANONICAL_PATH:
                continue
            walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), "", rel)
    return found


def test_collapse_collinear_handles_short_and_duplicate_inputs() -> None:
    from panelcad.core.geometry import collapse_collinear

    assert collapse_collinear([]) == []
    single = [(1.0, 2.0)]
    out_single = collapse_collinear(single)
    assert out_single == [(1.0, 2.0)]
    assert out_single is not single
    assert collapse_collinear([(0.0, 0.0), (0.02, 0.01), (10.0, 0.0)]) == [(0.0, 0.0), (10.0, 0.0)]


def test_collapse_collinear_drops_axis_aligned_interior_stubs_and_keeps_corners() -> None:
    from panelcad.core.geometry import collapse_collinear

    pts = [
        (0.0, 10.0),
        (6.0, 10.02),
        (20.0, 10.0),
        (20.01, 25.0),
        (20.0, 40.0),
    ]
    assert collapse_collinear(pts) == [(0.0, 10.0), (20.0, 10.0), (20.0, 40.0)]


def test_collapse_collinear_preserves_diagonal_interior_point() -> None:
    from panelcad.core.geometry import collapse_collinear

    pts = [(0.0, 0.0), (5.0, 5.0), (10.0, 10.0)]
    assert collapse_collinear(pts) == pts


def test_point_to_segment_dist_interior_endpoints_and_degenerate() -> None:
    from panelcad.core.geometry import point_to_segment_dist

    assert point_to_segment_dist(5.0, 3.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(3.0)
    assert point_to_segment_dist(5.0, 0.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(0.0)
    assert point_to_segment_dist(-3.0, 4.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(5.0)
    assert point_to_segment_dist(13.0, -4.0, 0.0, 0.0, 10.0, 0.0) == pytest.approx(5.0)
    assert point_to_segment_dist(0.0, 10.0, 0.0, 0.0, 10.0, 10.0) == pytest.approx(math.hypot(5.0, 5.0))
    assert point_to_segment_dist(3.0, 4.0, 0.0, 0.0, 0.0, 0.0) == pytest.approx(5.0)
    assert point_to_segment_dist(3.0, 4.0, 0.0, 0.0, 1e-8, 1e-8) == pytest.approx(5.0)


def test_no_duplicate_geometry_helpers_in_src_or_tests() -> None:
    for entry in LOCAL_GEOMETRY_HELPERS:
        assert "\\" not in entry, entry

    found = _local_geometry_helpers()
    extra = sorted(set(found) - LOCAL_GEOMETRY_HELPERS)
    stale = sorted(LOCAL_GEOMETRY_HELPERS - set(found))

    assert extra == [], (
        "Duplicate local geometry helper(s) found. Use panelcad.core.geometry "
        "(collapse_collinear or point_to_segment_dist) instead: "
        + ", ".join(f"{loc} -> panelcad.core.geometry.{found[loc]}" for loc in extra)
    )
    assert stale == [], (
        "LOCAL_GEOMETRY_HELPERS still names a function that is gone; delete it: "
        + ", ".join(stale)
    )


def test_geometry_helper_ratchet_catches_new_local_copies(tmp_path: Path) -> None:
    src_file = tmp_path / "src" / "mod.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text(
        "def _collapse_collinear(pts):\n    return pts\n",
        encoding="utf-8",
    )
    test_file = tmp_path / "tests" / "test_mod.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "def _pt_seg_dist(px, py, x1, y1, x2, y2):\n    return 0.0\n",
        encoding="utf-8",
    )

    found = _local_geometry_helpers((tmp_path / "src", tmp_path / "tests"), base=tmp_path)
    assert found == {
        "src/mod.py:_collapse_collinear": "collapse_collinear",
        "tests/test_mod.py:_pt_seg_dist": "point_to_segment_dist",
    }
