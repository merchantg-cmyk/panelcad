"""Shrink-only per-file BLE001 ratchet for files in ruff's per-file-ignores.

PR #25 enabled ruff BLE001 with per-file-ignores for existing files. Because
those files were ignored as a whole, PR #30 (98fa404) silently added three new
blind ``except Exception`` handlers in already-ignored files
(``src/panelcad/convert/flags.py`` and ``src/panelcad/ocr/ppocr.py``).
Later, PR #35 (220494b) bypassed both ``pyproject.toml`` and this ratchet by
adding inline ``# noqa: BLE001`` comments in ``src/panelcad/library/vendor_import.py``.

This test freezes each ignored file's exact BLE001 count with ``--ignore-noqa``
so the list can only shrink, and scans ``src``, ``tests``, and ``scripts`` with
``--ignore-noqa`` so no unlisted file can hide a blind catch behind ``# noqa``.
Adding a blind catch fails; narrowing or removing one fails until the cap is
lowered (and the file is removed from ``per-file-ignores`` at 0).
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"

# Frozen BLE001 counts for every file listed with BLE001 in pyproject.toml's
# [tool.ruff.lint.per-file-ignores]. Lower a number when you narrow/log a
# blind catch; remove the entry (and the pyproject.toml ignore) at 0.
BLE001_CAPS: dict[str, int] = {
    ".cursor/skills/verify-panelcad/scripts/drive.py": 4,
    "scripts/scan_ladder.py": 2,
    "src/panelcad/ai/lookup.py": 1,
    "src/panelcad/ai/sources.py": 4,
    "src/panelcad/ai/troubleshoot_explain.py": 5,
    "src/panelcad/api/prompt.py": 6,
    "src/panelcad/api/session.py": 16,
    "src/panelcad/cli/agent.py": 6,
    "src/panelcad/cli/main.py": 7,
    "src/panelcad/convert/ai_assist.py": 3,
    "src/panelcad/convert/engine.py": 4,
    "src/panelcad/convert/flags.py": 9,
    "src/panelcad/convert/import_convert.py": 8,
    "src/panelcad/convert/plan.py": 5,
    "src/panelcad/convert/scorecard.py": 1,
    "src/panelcad/core/cables.py": 1,
    "src/panelcad/core/checks.py": 5,
    "src/panelcad/core/cleanup.py": 3,
    "src/panelcad/core/elementary_layout.py": 9,
    "src/panelcad/core/io_sheets.py": 1,
    "src/panelcad/core/panel_wiring.py": 1,
    "src/panelcad/core/references.py": 1,
    "src/panelcad/core/refs.py": 1,
    "src/panelcad/core/troubleshoot.py": 1,
    "src/panelcad/diag/crash.py": 17,
    "src/panelcad/diag/log.py": 2,
    "src/panelcad/diag/redact.py": 1,
    "src/panelcad/diag/report.py": 1,
    "src/panelcad/diag/reporters.py": 6,
    "src/panelcad/gui/app.py": 1,
    "src/panelcad/gui/bug_report_dialog.py": 4,
    "src/panelcad/gui/canvas_items.py": 1,
    "src/panelcad/gui/convert_dialog.py": 14,
    "src/panelcad/gui/import_wizard.py": 3,
    "src/panelcad/gui/io_wizard.py": 1,
    "src/panelcad/gui/library_editor.py": 1,
    "src/panelcad/gui/main_window.py": 43,
    "src/panelcad/gui/main_window_lifecycle.py": 6,
    "src/panelcad/gui/object_editor.py": 1,
    "src/panelcad/gui/power_dock.py": 1,
    "src/panelcad/gui/problems.py": 1,
    "src/panelcad/gui/reconstruct_wizard.py": 4,
    "src/panelcad/gui/revision_dialog.py": 2,
    "src/panelcad/gui/settings_dialog.py": 1,
    "src/panelcad/gui/splash.py": 6,
    "src/panelcad/gui/theme.py": 2,
    "src/panelcad/gui/wiring_walkthrough.py": 1,
    "src/panelcad/importer/agent_exchange.py": 2,
    "src/panelcad/importer/build.py": 13,
    "src/panelcad/importer/cleanup.py": 16,
    "src/panelcad/importer/grok_build.py": 1,
    "src/panelcad/importer/imageutil.py": 3,
    "src/panelcad/importer/ingest.py": 7,
    "src/panelcad/importer/leftover_questions.py": 7,
    "src/panelcad/importer/pipeline.py": 11,
    "src/panelcad/importer/raster.py": 6,
    "src/panelcad/importer/read.py": 6,
    "src/panelcad/importer/scan_dispatch.py": 1,
    "src/panelcad/importer/strip_scan.py": 2,
    "src/panelcad/importer/vision.py": 7,
    "src/panelcad/io/exchange.py": 2,
    "src/panelcad/io/share.py": 1,
    "src/panelcad/needs_info.py": 3,
    "src/panelcad/ocr/bench.py": 10,
    "src/panelcad/ocr/ppocr.py": 3,
    "src/panelcad/qt_app.py": 1,
    "src/panelcad/reconstruct/capture_web.py": 13,
    "src/panelcad/reconstruct/feedback.py": 1,
    "src/panelcad/reconstruct/prints.py": 3,
    "src/panelcad/reconstruct/service.py": 1,
    "src/panelcad/reconstruct/terminal_photo.py": 1,
    "src/panelcad/reconstruct/vision.py": 3,
    "src/panelcad/render/cutout_draw.py": 1,
    "src/panelcad/render/label_avoid.py": 1,
    "src/panelcad/render/layout.py": 1,
    "src/panelcad/render/page.py": 1,
    "src/panelcad/render/pdf.py": 1,
    "src/panelcad/render/pdf_outline.py": 1,
    "src/panelcad/sharpen/from_print.py": 2,
    "src/panelcad/sharpen/loop.py": 2,
    "src/panelcad/sharpen/tasks.py": 1,
    "src/panelcad/theme.py": 3,
    "src/panelcad/update/handoff.py": 6,
    "src/panelcad/update/service.py": 1,
    "tests/conftest.py": 18,
    "tests/invariants/test_undo_redo_invariants.py": 1,
    "tests/properties/test_prop_session_undo_and_gui_state.py": 3,
    "tests/test_importer.py": 1,
    "tests/test_layout_ready.py": 1,
    "tests/test_public_print_fixtures.py": 1,
    "tests/test_pytest_exit.py": 1,
    "tests/test_reconstruct_7ed6596.py": 1,
    "tests/test_reconstruct_f7005da.py": 1,
    "tests/test_splash_startup_dialogs.py": 1,
    "tests/test_wire_drag_crash.py": 1,
}


def ble001_ignored_files(pyproject_path: Path = PYPROJECT) -> set[str]:
    """Return POSIX relative paths ignored for BLE001 in pyproject.toml."""

    cfg = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    ignores = cfg.get("tool", {}).get("ruff", {}).get("lint", {}).get("per-file-ignores", {})
    return {
        Path(rel).as_posix()
        for rel, rules in ignores.items()
        if "BLE001" in rules
    }


def _run_ruff_ble001(root: Path, targets: Iterable[str]) -> list[dict]:
    """Run ruff BLE001 with per-file ignores and inline ``# noqa`` disabled."""

    resolved_root = root.resolve()
    items = sorted(Path(rel).as_posix() for rel in targets)
    if not items:
        return []
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--no-cache",
            "--ignore-noqa",
            "--select",
            "BLE001",
            "--target-version",
            "py311",
            "--output-format",
            "json",
            *items,
        ],
        cwd=resolved_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"ruff check failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout or "[]")


def ble001_counts(root: Path, rel_paths: Iterable[str]) -> dict[str, int]:
    """Count ruff BLE001 findings per POSIX relative path with ignores and noqa disabled."""

    resolved_root = root.resolve()
    files = sorted(Path(rel).as_posix() for rel in rel_paths)
    if not files:
        return {}
    findings = _run_ruff_ble001(resolved_root, files)
    counts = Counter(
        Path(item["filename"]).resolve().relative_to(resolved_root).as_posix()
        for item in findings
    )
    return {rel: counts.get(rel, 0) for rel in files}


def ble001_unlisted_findings(
    root: Path,
    scan_paths: Iterable[str],
    ignored: set[str],
) -> list[str]:
    """Return violations for any BLE001 finding outside ``ignored``, including ``# noqa``."""

    resolved_root = root.resolve()
    findings = _run_ruff_ble001(resolved_root, scan_paths)
    problems: list[str] = []
    for item in findings:
        rel = Path(item["filename"]).resolve().relative_to(resolved_root).as_posix()
        if rel in ignored:
            continue
        lineno = item.get("location", {}).get("row", 0)
        problems.append(
            f"{rel}:{lineno}: unlisted BLE001 finding (possibly silenced with `# noqa: BLE001`). "
            "Narrow the exception, re-raise, or log with exc_info=True instead of suppressing BLE001."
        )
    return sorted(problems)


def check_ble001_ratchet(
    counts: Mapping[str, int],
    caps: Mapping[str, int],
    ignored: set[str],
) -> list[str]:
    """Compare actual per-file BLE001 counts against frozen caps and ignore list."""

    problems: list[str] = []
    for rel in sorted(ignored - set(caps)):
        actual = counts.get(rel, 0)
        problems.append(
            f"{rel}: newly added to BLE001 per-file-ignores ({actual} findings). "
            "Do not ignore BLE001 on new files; narrow the exception, re-raise, or log with exc_info=True."
        )
    for rel in sorted(set(caps) - ignored):
        problems.append(
            f"{rel}: no longer ignored for BLE001 in pyproject.toml; delete its stale entry from BLE001_CAPS."
        )
    for rel in sorted(ignored & set(caps)):
        actual = counts.get(rel, 0)
        cap = caps[rel]
        if actual > cap:
            problems.append(
                f"{rel}: {actual} BLE001 findings exceeds cap {cap}. "
                "Narrow the exception, re-raise, or log with exc_info=True instead of adding a blind catch."
            )
        elif actual == 0:
            problems.append(
                f"{rel}: 0 BLE001 findings (cap {cap}). "
                "Remove it from [tool.ruff.lint.per-file-ignores] in pyproject.toml and delete it from BLE001_CAPS."
            )
        elif actual < cap:
            problems.append(
                f"{rel}: {actual} BLE001 findings is below cap {cap}. "
                f"Lower its cap in BLE001_CAPS to {actual} so the ratchet only shrinks."
            )
    return problems


def test_ble001_ignored_files_ratchet() -> None:
    ignored = ble001_ignored_files(PYPROJECT)
    counts = ble001_counts(ROOT, ignored)
    problems = check_ble001_ratchet(counts, BLE001_CAPS, ignored)
    assert problems == [], "\n".join(problems)


def test_no_unlisted_or_noqa_ble001_bypasses() -> None:
    ignored = ble001_ignored_files(PYPROJECT)
    problems = ble001_unlisted_findings(ROOT, ("src", "tests", "scripts"), ignored)
    assert problems == [], "\n".join(problems)


def test_unlisted_ble001_check_catches_noqa_bypass(tmp_path: Path) -> None:
    bad = tmp_path / "src" / "bypass.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except Exception:  # noqa: BLE001\n"
        "        return 0\n",
        encoding="utf-8",
    )
    problems = ble001_unlisted_findings(tmp_path, ("src",), set())
    assert len(problems) == 1
    assert "src/bypass.py:4:" in problems[0]
    assert "exc_info=True" in problems[0]


def test_ble001_caps_use_posix_paths_and_existing_files() -> None:
    for rel, cap in BLE001_CAPS.items():
        assert "\\" not in rel, rel
        assert cap > 0, rel
        assert (ROOT / rel).is_file(), rel


def test_ratchet_rejects_growth_shrinkage_zero_and_new_ignores() -> None:
    caps = {"a.py": 3, "b.py": 2, "c.py": 1, "stale.py": 1}
    ignored = {"a.py", "b.py", "c.py", "new.py"}
    counts = {"a.py": 4, "b.py": 1, "c.py": 0, "new.py": 1}

    problems = check_ble001_ratchet(counts, caps, ignored)
    joined = "\n".join(problems)

    assert "a.py: 4 BLE001 findings exceeds cap 3" in joined
    assert "exc_info=True" in joined
    assert "b.py: 1 BLE001 findings is below cap 2" in joined
    assert "Lower its cap in BLE001_CAPS to 1" in joined
    assert "c.py: 0 BLE001 findings (cap 1)" in joined
    assert "Remove it from [tool.ruff.lint.per-file-ignores]" in joined
    assert "new.py: newly added to BLE001 per-file-ignores" in joined
    assert "stale.py: no longer ignored for BLE001" in joined


def test_wire_through_symbol_logs_exc_info_on_routing_error(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from panelcad.convert import flags
    from panelcad.render import wiring

    def boom(*_args, **_kwargs):
        raise RuntimeError("router exploded")

    monkeypatch.setattr(wiring, "route_sheet_wires", boom)
    sheet = SimpleNamespace(id="S1", kind="schematic", components=[], wires=[])
    session = SimpleNamespace(catalog=None, project=None)

    with caplog.at_level(logging.DEBUG, logger="panelcad.convert.flags"):
        assert flags._wire_through_symbol(session, sheet) == []
    assert any(
        rec.exc_info is not None and "wire_through_symbol routing failed" in rec.getMessage()
        for rec in caplog.records
    )


def test_reorient_vertical_spans_logs_exc_info_on_predict_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from panelcad.ocr.ppocr import _reorient_vertical_spans
    from panelcad.ocr.types import OcrSpan

    class FailingReader:
        def predict(self, *_args, **_kwargs):
            raise RuntimeError("onnx failed")

    rgb = np.full((120, 120, 3), 255, dtype=np.uint8)
    span = OcrSpan(
        text="TB1",
        left=20,
        top=10,
        width=12,
        height=40,
        confidence=0.8,
        rotation=0,
        source="electrical",
    )

    with caplog.at_level(logging.DEBUG, logger="panelcad.ocr.ppocr"):
        out = _reorient_vertical_spans(FailingReader(), rgb, [span])
    assert out == [span]
    assert any(
        rec.exc_info is not None and "vertical span reorient failed" in rec.getMessage()
        for rec in caplog.records
    )


def test_vendor_import_logs_exc_info_on_cad_parse_and_normalize_errors(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from panelcad.library import vendor_import

    cad_dir = tmp_path / "cad"
    cad_dir.mkdir()
    (cad_dir / "bad_parse.svg").write_text("<svg/>", encoding="utf-8")
    (cad_dir / "bad_norm.svg").write_text("<svg/>", encoding="utf-8")

    manifest = tmp_path / "verified_dimensions.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "parts": [
                    {
                        "manufacturer": "Synthetic",
                        "part_number": "SYN-ERR-1",
                        "category": "switching.contactor",
                        "verification_status": "verified",
                        "datasheet": {"source_url": "https://example.invalid/syn-err-1.pdf"},
                        "dimensions_mm": {"width": 45.0, "height": 80.0, "depth": 80.0},
                        "vendor_cad": {
                            "local_files": ["bad_parse.svg", "bad_norm.svg"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def fake_extract(path: Path):
        if path.name == "bad_parse.svg":
            raise RuntimeError("corrupt svg")
        return [{"type": "line", "x1": 0.0, "y1": 0.0, "x2": 10.0, "y2": 10.0}]

    def fake_normalize(*_args, **_kwargs):
        raise RuntimeError("degenerate geometry")

    monkeypatch.setattr(vendor_import, "extract_svg_geometry", fake_extract)
    monkeypatch.setattr(vendor_import, "normalize_cad_footprint", fake_normalize)

    with caplog.at_level(logging.DEBUG, logger="panelcad.library.vendor_import"):
        result = vendor_import.import_verified_catalog(manifest, cad_dir=cad_dir)

    assert len(result.entries) == 1
    warnings = result.entries[0].warnings
    assert any("CAD parse error (bad_parse.svg): RuntimeError: corrupt svg" in w for w in warnings)
    assert any(
        "CAD normalization error (bad_norm.svg): RuntimeError: degenerate geometry" in w
        for w in warnings
    )
    assert any(
        rec.exc_info is not None and "CAD parse failed for bad_parse.svg" in rec.getMessage()
        for rec in caplog.records
    )
    assert any(
        rec.exc_info is not None and "CAD normalization failed for bad_norm.svg" in rec.getMessage()
        for rec in caplog.records
    )
