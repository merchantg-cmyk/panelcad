"""Shipped industrial example panels (Start Page gallery and CLI ``example``)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ExamplePanelSpec:
    """Metadata for one shipped industrial example panel project."""

    id: str
    title: str
    subtitle: str
    filename: str
    manifest_filename: str
    default_device: str
    default_symptom: str
    aliases: tuple[str, ...] = ()


EXAMPLE_PANELS: tuple[ExamplePanelSpec, ...] = (
    ExamplePanelSpec(
        id="01_dol_motor_starter",
        title="DOL Motor Starter (480V / 120V)",
        subtitle="5 HP 3-phase starter, control transformer, E-stop, seal-in, OL, pilots, DIN strips",
        filename="01_dol_motor_starter.pcad.yaml",
        manifest_filename="01_dol_motor_starter.twin.json",
        default_device="K1",
        default_symptom="motor_wont_start",
        aliases=("01", "dol_motor_starter", "dol-motor-starter"),
    ),
    ExamplePanelSpec(
        id="02_vfd_plc_conveyor_panel",
        title="VFD + PLC Conveyor Panel (480V / 24VDC)",
        subtitle="VFD, BRX PLC, 24VDC PSU, safety relay, Ethernet switch, HMI, multi-sheet",
        filename="02_vfd_plc_conveyor_panel.pcad.yaml",
        manifest_filename="02_vfd_plc_conveyor_panel.twin.json",
        default_device="U1",
        default_symptom="vfd_faulted",
        aliases=("02", "vfd_plc", "conveyor", "vfd-plc-conveyor"),
    ),
    ExamplePanelSpec(
        id="03_booster_pump_control_panel",
        title="Dual Booster Pump Panel (480V / 120V / 24VDC)",
        subtitle="2 pump starters, alternating relay, HOA selectors, pressure switches, alarm pilots",
        filename="03_booster_pump_control_panel.pcad.yaml",
        manifest_filename="03_booster_pump_control_panel.twin.json",
        default_device="M1",
        default_symptom="motor_wont_start",
        aliases=("03", "booster_pump", "pump", "booster-pump"),
    ),
)


def example_panels_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "examples" / "panels"


def resolve_example_panel(kind: str) -> ExamplePanelSpec | None:
    needle = str(kind or "").strip().lower()
    if not needle:
        return None
    for spec in EXAMPLE_PANELS:
        if needle == spec.id.lower() or needle in {a.lower() for a in spec.aliases}:
            return spec
    return None


def example_panel_path(example_id: str) -> Path:
    spec = resolve_example_panel(example_id)
    if spec is None:
        raise KeyError(f"Unknown example panel {example_id!r}")
    return example_panels_dir() / spec.filename


def example_manifest_path(example_id: str) -> Path:
    spec = resolve_example_panel(example_id)
    if spec is None:
        raise KeyError(f"Unknown example panel {example_id!r}")
    return example_panels_dir() / spec.manifest_filename


def list_examples() -> list[dict[str, str]]:
    """List all shipped CLI examples (keeping ``dol`` first for compatibility)."""

    rows = [
        {
            "id": "dol",
            "title": "DOL Starter (generated default)",
            "subtitle": "Built-in multi-sheet DOL starter generator",
            "path": "examples/dol_starter.pcad.yaml",
        }
    ]
    for spec in EXAMPLE_PANELS:
        rows.append(
            {
                "id": spec.id,
                "title": spec.title,
                "subtitle": spec.subtitle,
                "path": f"examples/panels/{spec.filename}",
                "manifest": f"examples/panels/{spec.manifest_filename}",
            }
        )
    return rows


def copy_example_panel(example_id: str, dest_dir: Path | str) -> Path:
    """Copy a shipped example panel into *dest_dir* so the shipped file is never edited."""

    spec = resolve_example_panel(example_id)
    if spec is None:
        raise KeyError(f"Unknown example panel {example_id!r}")
    src = example_panels_dir() / spec.filename
    if not src.is_file():
        raise FileNotFoundError(f"Example panel file not found: {src}")
    folder = Path(dest_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stem = spec.filename.removesuffix(".pcad.yaml")
    target = folder / f"{stem}-copy.pcad.yaml"
    counter = 2
    while target.exists():
        target = folder / f"{stem}-copy-{counter}.pcad.yaml"
        counter += 1
    shutil.copy2(src, target)
    return target
