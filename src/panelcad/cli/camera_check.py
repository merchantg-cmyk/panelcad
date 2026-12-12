"""CLI commands for PanelCAD Camera Check (lazy Session/cv2 imports)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NoReturn, Optional

import typer

camera_check_app = typer.Typer(
    help="Camera check: verify a built backplate photo against a panel_layout sheet",
    no_args_is_help=True,
)


def _format_error(exc: BaseException) -> str:
    if isinstance(exc, KeyError) and len(exc.args) == 1:
        raw = str(exc.args[0])
    else:
        raw = str(exc)
    lines = [line.strip() for line in raw.strip().splitlines() if line.strip()]
    return lines[0] if lines else type(exc).__name__


def _fail(exc: BaseException, *, json_out: bool = False) -> NoReturn:
    text = _format_error(exc)
    if json_out:
        typer.echo(json.dumps({"ok": False, "error": text}), err=True)
    else:
        typer.echo(text, err=True)
    raise typer.Exit(code=2)


def _open_session(project: Path) -> Any:
    import yaml
    from pydantic import ValidationError

    from panelcad.api.session import Session

    try:
        return Session.open(project)
    except (yaml.YAMLError, ValidationError) as exc:
        raise ValueError(f"failed to load project {project}: {_format_error(exc)}") from exc


def _load_taps_json(taps_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(taps_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("taps"), list):
        return raw["taps"]
    raise ValueError(f"taps JSON in {taps_path.name} must be a list or {{\"taps\": [...]}}")


@camera_check_app.command("spec")
def camera_check_spec_cmd(
    project: Path = typer.Option(..., "--project", help="Path to PanelCAD project (.pcad.yaml)"),
    sheet: str = typer.Option(..., "--sheet", help="panel_layout sheet id"),
    hole_inset_mm: float = typer.Option(21.46, "--hole-inset-mm", help="Corner hole inset from plate edge in mm"),
    hole_dia_mm: float = typer.Option(19.05, "--hole-dia-mm", help="Corner hole diameter in mm"),
    stage: str = typer.Option("before", "--stage", help="Build stage: before or after"),
) -> None:
    """Print the expected true-mm CheckSpec JSON for a panel_layout sheet."""

    try:
        session = _open_session(project)
        spec_dict = session.camera_check_spec(
            sheet,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
            stage=stage,
        )
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        _fail(exc, json_out=False)

    typer.echo(json.dumps(spec_dict, indent=2))


@camera_check_app.command("run")
def camera_check_run_cmd(
    project: Path = typer.Option(..., "--project", help="Path to PanelCAD project (.pcad.yaml)"),
    sheet: str = typer.Option(..., "--sheet", help="panel_layout sheet id"),
    photo: Path = typer.Option(..., "--photo", help="Path to backplate photo"),
    out: Path = typer.Option(..., "--out", help="Output directory for overlay.png and summary.json"),
    stage: str = typer.Option("before", "--stage", help="Build stage: before or after"),
    lens: Optional[Path] = typer.Option(None, "--lens", help="Optional lens calibration profile JSON"),
    taps: Optional[Path] = typer.Option(None, "--taps", help="Optional 4-corner taps JSON"),
    hole_inset_mm: float = typer.Option(21.46, "--hole-inset-mm", help="Corner hole inset from plate edge in mm"),
    hole_dia_mm: float = typer.Option(19.05, "--hole-dia-mm", help="Corner hole diameter in mm"),
    ok_max_mm: float = typer.Option(2.0, "--ok-max-mm", help="Maximum offset in mm for OK status"),
    warn_max_mm: float = typer.Option(5.0, "--warn-max-mm", help="Maximum offset in mm for WARN status"),
    json_out: bool = typer.Option(False, "--json", help="Print the summary JSON to stdout"),
) -> None:
    """Verify a built backplate photo against a panel_layout sheet."""

    try:
        taps_list = _load_taps_json(taps) if taps is not None else None
        session = _open_session(project)
        summary = session.camera_check_run(
            sheet,
            photo,
            out_dir=out,
            stage=stage,
            lens=lens,
            taps=taps_list,
            hole_inset_mm=hole_inset_mm,
            hole_dia_mm=hole_dia_mm,
            ok_max_mm=ok_max_mm,
            warn_max_mm=warn_max_mm,
        )
    except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError, OSError) as exc:
        _fail(exc, json_out=json_out)

    verdict = str(summary.get("verdict") or "NOT_REGISTERED")
    if json_out:
        typer.echo(json.dumps(summary, indent=2))
    else:
        counts = summary.get("counts") or {}
        reg = summary.get("registration") or {}
        typer.echo(f"Verdict: {verdict}")
        typer.echo(
            f"Devices: total={counts.get('total', 0)} "
            f"OK={counts.get('OK', 0)} "
            f"WARN={counts.get('WARN', 0)} "
            f"FAIL={counts.get('FAIL', 0)} "
            f"MISSING={counts.get('MISSING', 0)} "
            f"UNRESOLVED={counts.get('UNRESOLVED_ALONG_ROW', 0)} "
            f"excluded={counts.get('excluded', 0)}"
        )
        if reg.get("ok"):
            unc = reg.get("uncertainty_mm")
            unc_str = f" +/-{unc:.2f}mm" if unc is not None else ""
            typer.echo(f"Registration: {reg.get('method')} ({reg.get('quality')}{unc_str})")
        else:
            typer.echo(f"Registration: failed ({reg.get('reason', '')})")
        for warning in summary.get("warnings") or []:
            typer.echo(f"Warning: {warning}")
        typer.echo(f"Output: {out}")

    if verdict in ("PASS", "WARN"):
        return
    if verdict == "FAIL":
        raise typer.Exit(code=1)
    raise typer.Exit(code=2)
