"""Tests for shipped industrial example panels, Start Page gallery, and CLI docs accuracy."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFrame, QPushButton
from typer.testing import CliRunner

from panelcad.api.session import Session
from panelcad.cli.main import app
from panelcad.core.checks import run_checks
from panelcad.core.digital_twin import build_digital_twin_manifest
from panelcad.core.layout import enclosure_drawn_size, rail_aabb, rects_overlap, tray_aabb
from panelcad.examples.panels import EXAMPLE_PANELS, copy_example_panel, example_manifest_path, example_panel_path
from panelcad.gui.start_page import StartPage
from panelcad.library.panel import display_footprint_size, is_layout_ready

ROOT = Path(__file__).resolve().parents[1]
CLI_DOC = ROOT / "docs" / "CLI.md"
runner = CliRunner()


def _app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def _example_sessions() -> dict[str, Session]:
    """Read-only shipped example sessions loaded once per module."""

    return {spec.id: Session.open(example_panel_path(spec.id)) for spec in EXAMPLE_PANELS}


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_example_panel_valid_zero_errors_and_layout_quality(spec, _example_sessions) -> None:
    path = example_panel_path(spec.id)
    assert path.is_file(), f"missing {path}"
    session = _example_sessions[spec.id]
    assert session.validate() == []

    findings = run_checks(session.project, session.catalog)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], "\n".join(f"{f.check} {f.sheet}/{f.ref}: {f.message}" for f in errors)

    # Panel layout dimensional/overlap/containment sanity
    enc_sheet = session.project.sheet("enclosure")
    assert enc_sheet.enclosure is not None
    enc = enc_sheet.enclosure
    dw, dh, _scale = enclosure_drawn_size(enc)
    boxes: list[tuple[str, float, float, float, float]] = []
    for comp in enc_sheet.components:
        dev = session.catalog.get(comp.library_id)
        if not is_layout_ready(dev, comp):
            continue
        w, h = display_footprint_size(dev, comp)
        if w <= 0 or h <= 0:
            continue
        assert comp.x >= enc.x - 1.0
        assert comp.y >= enc.y - 1.0
        assert comp.x + w <= enc.x + dw + 1.0
        assert comp.y + h <= enc.y + dh + 1.0
        boxes.append((comp.id, comp.x, comp.y, w, h))
    for i, (aid, ax, ay, aw, ah) in enumerate(boxes):
        for bid, bx, by, bw, bh in boxes[i + 1 :]:
            assert not rects_overlap(ax, ay, aw, ah, bx, by, bw, bh), f"{spec.id}: {aid} overlaps {bid}"
    for rail in enc_sheet.rails:
        rx, ry, rw, rh = rail_aabb(rail)
        assert rx >= enc.x - 1.0 and ry >= enc.y - 1.0 and rx + rw <= enc.x + dw + 1.0 and ry + rh <= enc.y + dh + 1.0
    for tray in enc_sheet.trays:
        tx, ty, tw, th = tray_aabb(tray)
        assert tx >= enc.x - 1.0 and ty >= enc.y - 1.0 and tx + tw <= enc.x + dw + 1.0 and ty + th <= enc.y + dh + 1.0


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_example_panel_exports_package_focus_view_and_manifest(spec, tmp_path: Path) -> None:
    _app()
    path = example_panel_path(spec.id)

    pdf_out = tmp_path / f"{spec.id}.pdf"
    pkg_res = runner.invoke(app, ["package", str(path), "--pdf", str(pdf_out), "--json"])
    assert pkg_res.exit_code == 0, pkg_res.output
    pkg_data = json.loads(pkg_res.output)
    assert pkg_data["ok"] is True
    assert pkg_data["pages"] >= 4
    assert pdf_out.is_file() and pdf_out.stat().st_size > 5000

    png_out = tmp_path / f"{spec.id}_focus.png"
    fv_res = runner.invoke(
        app,
        [
            "focus-view",
            str(path),
            "--device",
            spec.default_device,
            "--fault",
            spec.default_symptom,
            "--mode",
            "fault_path",
            "--out",
            str(png_out),
            "--json",
        ],
    )
    assert fv_res.exit_code == 0, fv_res.output
    fv_data = json.loads(fv_res.output)
    assert fv_data["ok"] is True
    assert png_out.is_file() and png_out.stat().st_size > 5000

    manifest_out = tmp_path / f"{spec.id}.twin.json"
    tm_res = runner.invoke(
        app,
        ["twin-manifest", str(path), "--out", str(manifest_out), "--example-id", spec.id, "--json"],
    )
    assert tm_res.exit_code == 0, tm_res.output
    tm_summary = json.loads(tm_res.output)
    assert tm_summary["ok"] is True
    assert tm_summary["format"] == "panelcad-digital-twin"
    assert tm_summary["schema"] == "1.0"
    manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert manifest["devices"]
    assert manifest["terminals"]
    assert manifest["wires"]
    assert manifest["fault_checklists"]


def test_cli_example_list_copy_and_dol_default(tmp_path: Path) -> None:
    listed = runner.invoke(app, ["example", "--list", "--json"])
    assert listed.exit_code == 0, listed.output
    data = json.loads(listed.output)
    assert data["ok"] is True
    ids = [row["id"] for row in data["examples"]]
    assert ids[0] == "dol"
    for spec in EXAMPLE_PANELS:
        assert spec.id in ids

    dol_out = tmp_path / "dol.pcad.yaml"
    res_dol = runner.invoke(app, ["example", "dol", "--out", str(dol_out)])
    assert res_dol.exit_code == 0, res_dol.output
    assert dol_out.is_file()

    ex_out = tmp_path / "ex01.pcad.yaml"
    res_ex = runner.invoke(app, ["example", "01_dol_motor_starter", "--out", str(ex_out), "--json"])
    assert res_ex.exit_code == 0, res_ex.output
    assert json.loads(res_ex.output)["ok"] is True
    assert ex_out.is_file()


def test_start_page_example_gallery_and_copy_never_edits_shipped(tmp_path: Path) -> None:
    _app()
    page = StartPage()
    gallery = page.findChild(QFrame, "startExamplePanels")
    assert gallery is not None
    opened: list[str] = []
    page.example_panel_opened.connect(opened.append)
    for spec in EXAMPLE_PANELS:
        card = page.findChild(QFrame, f"exampleCard_{spec.id}")
        btn = page.findChild(QPushButton, f"openExample_{spec.id}")
        assert card is not None and btn is not None
        btn.click()
        src = example_panel_path(spec.id)
        copied = copy_example_panel(spec.id, tmp_path)
        assert copied.is_file()
        assert copied.resolve() != src.resolve()
    assert opened == [spec.id for spec in EXAMPLE_PANELS]


def test_every_cli_command_documented_in_cli_md_exits_zero_on_help() -> None:
    assert CLI_DOC.is_file()
    text = CLI_DOC.read_text(encoding="utf-8")
    pattern = re.compile(r"^\|\s*`panelcad ([^`]+)`\s*\|", re.MULTILINE)
    commands = pattern.findall(text)
    assert len(commands) >= 100, f"expected >= 100 documented commands, found {len(commands)}"
    failures: list[str] = []
    for cmd in commands:
        parts = cmd.strip().split()
        res = runner.invoke(app, [*parts, "--help"])
        if res.exit_code != 0:
            failures.append(f"{cmd} -> exit {res.exit_code}")
    assert failures == [], "\n".join(failures)


@pytest.mark.parametrize("spec", EXAMPLE_PANELS, ids=lambda s: s.id)
def test_example_twin_manifests_in_sync_with_projects(spec, _example_sessions) -> None:
    proj_path = example_panel_path(spec.id)
    manifest_path = example_manifest_path(spec.id)
    assert manifest_path.is_file(), f"missing committed manifest {manifest_path}"
    session = _example_sessions[spec.id]
    fresh = build_digital_twin_manifest(session.project, session.catalog, example_id=spec.id)
    committed = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert committed == fresh, f"{manifest_path.name} is out of sync with {proj_path.name}"
