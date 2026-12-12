"""CLI, Session mixin, and Agent JSONL op tests for Camera Check."""

from __future__ import annotations

import json
import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import cv2
import pytest
from typer.testing import CliRunner

from panelcad.api.session import Session
from panelcad.camera_check.models import SUMMARY_SCHEMA
from panelcad.camera_check.spec import build_check_spec
from panelcad.cli.agent import OP_HELP, OPS, run_agent
from panelcad.cli.main import app
from tests.camera_check_synth import build_synthetic_panel_session, render_synthetic_photo


@pytest.fixture(scope="module")
def clean_panel_bundle(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("cam_cli_bundle")
    session = build_synthetic_panel_session()
    project_path = root / "panel.pcad.yaml"
    session.save(project_path)
    spec = build_check_spec(session, "panel-1", stage="before")
    clean_photo = root / "clean.png"
    render_synthetic_photo(spec, clean_photo, stage="before", seed=701)
    return {
        "session": session,
        "project_path": project_path,
        "spec": spec,
        "clean_photo": clean_photo,
    }


def _taps_from_meta(meta: dict[str, Any]) -> list[dict[str, Any]]:
    taps: list[dict[str, Any]] = []
    for corner in ("TL", "TR", "BR", "BL"):
        if corner in ("TL", "TR"):
            xy = meta["plate_corners_px_true"][corner]
            kind = "plate_corner"
        else:
            xy = meta["holes_px_true"][corner]
            kind = "hole"
        taps.append(
            {
                "corner": corner,
                "kind": kind,
                "x_px": float(xy[0]),
                "y_px": float(xy[1]),
            }
        )
    return taps


def test_cli_spec_run_occlusions_bad_inputs_and_subprocess(
    tmp_path: Path,
    clean_panel_bundle: dict[str, Any],
) -> None:
    project_path = clean_panel_bundle["project_path"]
    spec = clean_panel_bundle["spec"]
    clean_photo = clean_panel_bundle["clean_photo"]

    fail_photo = tmp_path / "missing_t1.png"
    render_synthetic_photo(
        spec,
        fail_photo,
        defects=[("remove", "T1", 0.0, 0.0)],
        stage="before",
        seed=702,
    )

    single_occ_photo = tmp_path / "single_hole.png"
    render_synthetic_photo(
        spec,
        single_occ_photo,
        occlusion="single_hole",
        stage="before",
        seed=703,
    )

    duct_occ_photo = tmp_path / "duct_full.png"
    duct_meta = render_synthetic_photo(
        spec,
        duct_occ_photo,
        occlusion="duct_full",
        stage="before",
        seed=704,
    )
    taps_path = tmp_path / "taps.json"
    taps_path.write_text(json.dumps(_taps_from_meta(duct_meta), indent=2), encoding="utf-8")

    runner = CliRunner()

    spec_res = runner.invoke(
        app,
        ["camera-check", "spec", "--project", str(project_path), "--sheet", "panel-1"],
    )
    assert spec_res.exit_code == 0, spec_res.output
    spec_json = json.loads(spec_res.output)
    assert spec_json["sheet_id"] == "panel-1"
    assert len(spec_json["corner_holes"]) == 4
    assert len(spec_json["devices"]) == len(spec.devices)

    out1 = tmp_path / "out1"
    run_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(clean_photo),
            "--out",
            str(out1),
            "--stage",
            "before",
            "--json",
        ],
    )
    assert run_res.exit_code == 0, run_res.output
    run_json = json.loads(run_res.output)
    assert run_json["schema"] == SUMMARY_SCHEMA
    assert run_json["verdict"] == "PASS"
    assert (out1 / "summary.json").is_file()
    overlay_path = out1 / "overlay.png"
    assert overlay_path.is_file()
    assert overlay_path.stat().st_size > 10_000
    overlay_img = cv2.imread(str(overlay_path), cv2.IMREAD_COLOR)
    assert overlay_img is not None and overlay_img.size > 0

    out_fail = tmp_path / "out_fail"
    fail_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(fail_photo),
            "--out",
            str(out_fail),
            "--json",
        ],
    )
    assert fail_res.exit_code == 1, fail_res.output
    assert json.loads(fail_res.output)["verdict"] == "FAIL"

    out_unreg = tmp_path / "out_unreg"
    unreg_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(single_occ_photo),
            "--out",
            str(out_unreg),
            "--json",
        ],
    )
    assert unreg_res.exit_code == 2, unreg_res.output
    assert json.loads(unreg_res.output)["verdict"] == "NOT_REGISTERED"

    out_taps = tmp_path / "out_taps"
    taps_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(duct_occ_photo),
            "--out",
            str(out_taps),
            "--taps",
            str(taps_path),
            "--json",
        ],
    )
    assert taps_res.exit_code == 0, taps_res.output
    taps_json = json.loads(taps_res.output)
    assert taps_json["registration"]["ok"] is True
    assert taps_json["verdict"] == "PASS"
    assert (out_taps / "summary.json").is_file()
    assert (out_taps / "overlay.png").is_file()

    missing_photo_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(tmp_path / "does_not_exist.png"),
            "--out",
            str(tmp_path / "out_bad1"),
        ],
    )
    assert missing_photo_res.exit_code == 2
    assert "Traceback" not in missing_photo_res.output

    bad_lens = tmp_path / "bad_lens.json"
    bad_lens.write_text("{not-json", encoding="utf-8")
    bad_lens_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(clean_photo),
            "--lens",
            str(bad_lens),
            "--out",
            str(tmp_path / "out_bad2"),
        ],
    )
    assert bad_lens_res.exit_code == 2
    assert "Traceback" not in bad_lens_res.output

    bad_taps = tmp_path / "bad_taps.json"
    bad_taps.write_text(json.dumps({"not_taps": 123}), encoding="utf-8")
    bad_taps_res = runner.invoke(
        app,
        [
            "camera-check",
            "run",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
            "--photo",
            str(clean_photo),
            "--taps",
            str(bad_taps),
            "--out",
            str(tmp_path / "out_bad3"),
        ],
    )
    assert bad_taps_res.exit_code == 2
    assert "Traceback" not in bad_taps_res.output

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "panelcad",
            "camera-check",
            "spec",
            "--project",
            str(project_path),
            "--sheet",
            "panel-1",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    proc_json = json.loads(proc.stdout)
    assert proc_json["sheet_id"] == "panel-1"


def test_session_mixin_smoke(
    tmp_path: Path,
    clean_panel_bundle: dict[str, Any],
) -> None:
    session: Session = clean_panel_bundle["session"]
    spec = clean_panel_bundle["spec"]
    photo_path: Path = clean_panel_bundle["clean_photo"]

    spec_dict = session.camera_check_spec("panel-1")
    assert spec_dict["sheet_id"] == "panel-1"
    assert len(spec_dict["corner_holes"]) == 4
    assert len(spec_dict["devices"]) == len(spec.devices)

    reg_dict = session.camera_check_register("panel-1", photo_path)
    assert reg_dict["ok"] is True
    assert reg_dict["registration"]["ok"] is True
    assert reg_dict["registration"]["method"] == "auto"

    out_dir = tmp_path / "session_out"
    run_dict = session.camera_check_run("panel-1", photo_path, out_dir)
    assert run_dict["schema"] == SUMMARY_SCHEMA
    assert run_dict["verdict"] == "PASS"
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "overlay.png").is_file()


def test_agent_ops_camera_check_jsonl(
    tmp_path: Path,
    clean_panel_bundle: dict[str, Any],
) -> None:
    assert "camera_check_spec" in OPS
    assert "camera_check_run" in OPS
    assert "camera_check_spec" in OP_HELP
    assert "camera_check_run" in OP_HELP

    project_path: Path = clean_panel_bundle["project_path"]
    photo_path: Path = clean_panel_bundle["clean_photo"]
    out_dir = tmp_path / "agent_out"

    requests = [
        {"id": 1, "op": "open", "path": str(project_path)},
        {"id": 2, "op": "camera_check_spec", "sheet": "panel-1"},
        {
            "id": 3,
            "op": "camera_check_run",
            "sheet": "panel-1",
            "photo": str(photo_path),
            "out": str(out_dir),
            "stage": "before",
        },
    ]
    stdin = StringIO("\n".join(json.dumps(req) for req in requests) + "\n")
    stdout = StringIO()
    run_agent(stdin, stdout)

    replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(replies) == 3
    assert all(reply["ok"] is True for reply in replies), replies
    assert replies[1]["result"]["sheet_id"] == "panel-1"
    run_result = replies[2]["result"]
    assert run_result["schema"] == SUMMARY_SCHEMA
    assert run_result["verdict"] == "PASS"
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "overlay.png").is_file()
