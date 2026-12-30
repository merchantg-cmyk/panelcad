"""Tests for scripts/check_release_sync.py and release-build guard wiring."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from panelcad.examples.panels import EXAMPLE_PANELS
from panelcad.version import __version__

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, module_name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _make_synthetic_checkout(tmp_path: Path) -> Path:
    """Create an isolated checkout copy with source, libraries, examples, and scripts."""

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    ignore_cache = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")
    shutil.copytree(ROOT / "src", checkout / "src", ignore=ignore_cache)
    shutil.copytree(ROOT / "libraries", checkout / "libraries", ignore=ignore_cache)
    shutil.copytree(ROOT / "examples" / "panels", checkout / "examples" / "panels")
    (checkout / "scripts").mkdir()
    shutil.copy2(
        ROOT / "scripts" / "check_release_sync.py",
        checkout / "scripts" / "check_release_sync.py",
    )
    shutil.copy2(ROOT / "pyproject.toml", checkout / "pyproject.toml")
    return checkout


def _set_checkout_version(checkout: Path, new_version: str) -> None:
    version_path = checkout / "src" / "panelcad" / "version.py"
    version_text = version_path.read_text(encoding="utf-8")
    updated_version = re.sub(
        r'^__version__\s*=\s*"[^"]+"',
        f'__version__ = "{new_version}"',
        version_text,
        count=1,
        flags=re.M,
    )
    version_path.write_text(updated_version, encoding="utf-8")

    pyproject_path = checkout / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    updated_pyproject = re.sub(
        r'^version\s*=\s*"[^"]+"',
        f'version = "{new_version}"',
        pyproject_text,
        count=1,
        flags=re.M,
    )
    pyproject_path.write_text(updated_pyproject, encoding="utf-8")


def test_check_release_sync_passes_on_repo_checkout() -> None:
    sync = _load_script("check_release_sync.py", "panelcad_check_release_sync_test")
    report = sync.check_release_sync(ROOT)
    assert report.ok is True, sync.format_report(report)
    assert report.issues == ()
    assert report.version == __version__
    assert report.pyproject_version == __version__
    expected_manifests = tuple(f"examples/panels/{spec.manifest_filename}" for spec in EXAMPLE_PANELS)
    assert report.checked_manifests == expected_manifests

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_release_sync.py"), "--json"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["version"] == __version__
    assert payload["checked_manifests"] == list(expected_manifests)


def test_check_release_sync_fails_on_stale_manifest_and_fixes_preserving_eol(
    tmp_path: Path,
) -> None:
    sync = _load_script("check_release_sync.py", "panelcad_check_release_sync_stale")
    checkout = _make_synthetic_checkout(tmp_path)

    crlf_manifest = checkout / "examples" / "panels" / "01_dol_motor_starter.twin.json"
    lf_manifest = checkout / "examples" / "panels" / "02_vfd_plc_conveyor_panel.twin.json"

    data_crlf = json.loads(crlf_manifest.read_text(encoding="utf-8"))
    data_crlf["generator"] = "panelcad/0.0.1"
    crlf_manifest.write_bytes((json.dumps(data_crlf, indent=2) + "\n").replace("\n", "\r\n").encode("utf-8"))

    data_lf = json.loads(lf_manifest.read_text(encoding="utf-8"))
    data_lf["devices"] = []
    lf_manifest.write_bytes((json.dumps(data_lf, indent=2) + "\n").encode("utf-8"))

    stale_report = sync.check_release_sync(checkout)
    assert stale_report.ok is False
    issues_by_path = {issue.path: issue for issue in stale_report.issues}
    assert issues_by_path["examples/panels/01_dol_motor_starter.twin.json"].kind == "stale_manifest"
    assert "panelcad/0.0.1" in issues_by_path["examples/panels/01_dol_motor_starter.twin.json"].message
    assert issues_by_path["examples/panels/02_vfd_plc_conveyor_panel.twin.json"].kind == "stale_manifest"
    assert "devices" in issues_by_path["examples/panels/02_vfd_plc_conveyor_panel.twin.json"].message

    fix_report = sync.check_release_sync(checkout, fix=True)
    assert fix_report.ok is True, sync.format_report(fix_report)
    assert set(fix_report.updated_manifests) == {
        "examples/panels/01_dol_motor_starter.twin.json",
        "examples/panels/02_vfd_plc_conveyor_panel.twin.json",
    }

    crlf_bytes = crlf_manifest.read_bytes()
    lf_bytes = lf_manifest.read_bytes()
    assert b"\r\n" in crlf_bytes and crlf_bytes.endswith(b"\r\n")
    assert b"\r\n" not in lf_bytes and lf_bytes.endswith(b"\n")

    after_report = sync.check_release_sync(checkout)
    assert after_report.ok is True, sync.format_report(after_report)


def test_check_release_sync_handles_missing_and_invalid_manifests(tmp_path: Path) -> None:
    sync = _load_script("check_release_sync.py", "panelcad_check_release_sync_broken")
    checkout = _make_synthetic_checkout(tmp_path)

    missing_manifest = checkout / "examples" / "panels" / "02_vfd_plc_conveyor_panel.twin.json"
    invalid_manifest = checkout / "examples" / "panels" / "03_booster_pump_control_panel.twin.json"
    missing_manifest.unlink()
    invalid_manifest.write_text("{not valid json", encoding="utf-8")

    broken_report = sync.check_release_sync(checkout)
    assert broken_report.ok is False
    kinds = {issue.path: issue.kind for issue in broken_report.issues}
    assert kinds["examples/panels/02_vfd_plc_conveyor_panel.twin.json"] == "missing_manifest"
    assert kinds["examples/panels/03_booster_pump_control_panel.twin.json"] == "invalid_manifest"

    fix_report = sync.check_release_sync(checkout, fix=True)
    assert fix_report.ok is True, sync.format_report(fix_report)
    assert missing_manifest.is_file()
    assert json.loads(missing_manifest.read_text(encoding="utf-8"))["generator"] == f"panelcad/{__version__}"
    assert json.loads(invalid_manifest.read_text(encoding="utf-8"))["generator"] == f"panelcad/{__version__}"


def test_check_release_sync_uses_checkout_source_and_checks_pyproject_version(
    tmp_path: Path,
) -> None:
    sync = _load_script("check_release_sync.py", "panelcad_check_release_sync_isolation")
    checkout = _make_synthetic_checkout(tmp_path)

    # Mismatched pyproject.toml fails even when manifests match version.py.
    pyproject_path = checkout / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    pyproject_path.write_text(
        re.sub(r'^version\s*=\s*"[^"]+"', 'version = "0.0.1"', pyproject_text, count=1, flags=re.M),
        encoding="utf-8",
    )
    mismatch_report = sync.check_release_sync(checkout)
    assert mismatch_report.ok is False
    assert any(issue.kind == "version_mismatch" for issue in mismatch_report.issues)

    # Bumping both version.py and pyproject.toml inside the checkout must evaluate
    # against checkout/src (9.8.7), not the already-imported host worktree package.
    _set_checkout_version(checkout, "9.8.7")
    stale_after_bump = sync.check_release_sync(checkout)
    assert stale_after_bump.ok is False
    assert stale_after_bump.version == "9.8.7"
    assert stale_after_bump.pyproject_version == "9.8.7"
    assert len(stale_after_bump.issues) == len(EXAMPLE_PANELS)
    assert all(issue.kind == "stale_manifest" for issue in stale_after_bump.issues)
    assert all("panelcad/9.8.7" in issue.message for issue in stale_after_bump.issues)

    fixed_after_bump = sync.check_release_sync(checkout, fix=True)
    assert fixed_after_bump.ok is True, sync.format_report(fixed_after_bump)
    first_manifest = checkout / "examples" / "panels" / "01_dol_motor_starter.twin.json"
    assert json.loads(first_manifest.read_text(encoding="utf-8"))["generator"] == "panelcad/9.8.7"


def test_build_release_invokes_guard_before_downloads_or_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = _load_script("build-release.py", "panelcad_build_release_sync_guard")
    sync = _load_script("check_release_sync.py", "panelcad_check_release_sync_build")
    checkout = _make_synthetic_checkout(tmp_path)

    stale_manifest = checkout / "examples" / "panels" / "01_dol_motor_starter.twin.json"
    stale_data = json.loads(stale_manifest.read_text(encoding="utf-8"))
    stale_data["generator"] = "panelcad/0.0.1"
    stale_manifest.write_text(json.dumps(stale_data, indent=2) + "\n", encoding="utf-8")

    fetch_calls: list[str] = []

    def _forbid_tesseract():
        fetch_calls.append("tesseract")
        raise AssertionError("tesseract download must not run when release sync fails")

    def _forbid_electrical():
        fetch_calls.append("electrical")
        raise AssertionError("electrical OCR download must not run when release sync fails")

    monkeypatch.setattr(build, "_tesseract_fetch_tools", _forbid_tesseract)
    monkeypatch.setattr(build, "_electrical_fetch_tools", _forbid_electrical)

    out_dir = tmp_path / "dist"
    with pytest.raises(SystemExit) as excinfo:
        build.build_release(
            checkout,
            out_dir,
            include_tesseract=True,
            include_electrical=True,
        )

    message = str(excinfo.value)
    assert "01_dol_motor_starter.twin.json" in message
    assert "check_release_sync.py --fix" in message
    assert fetch_calls == []
    assert not out_dir.exists()

    # Once regenerated, the release build proceeds and ships the synced manifest.
    fix_report = sync.check_release_sync(checkout, fix=True)
    assert fix_report.ok is True, sync.format_report(fix_report)

    archive, checksum = build.build_release(checkout, out_dir)
    assert archive.is_file()
    assert checksum.is_file()
    prefix = f"PanelCAD-{__version__}/"
    with zipfile.ZipFile(archive) as zf:
        packaged = json.loads(
            zf.read(f"{prefix}examples/panels/01_dol_motor_starter.twin.json").decode("utf-8")
        )
    assert packaged["generator"] == f"panelcad/{__version__}"
