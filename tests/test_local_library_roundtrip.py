"""Round-trip persistence tests for project-local and in-memory custom library parts."""

from __future__ import annotations

import shutil
from pathlib import Path

from panelcad.api.session import Session, open_project
from panelcad.core.checks import run_checks
from panelcad.examples.field_cables import build_plc_hoa_analog_sample
from panelcad.library.catalog import _device_from_raw
from panelcad.render.svg import sheet_to_svg


def _render_all_sheets(session: Session) -> dict[str, str]:
    total = len(session.project.sheets)
    return {
        sheet.id: sheet_to_svg(
            sheet,
            session.catalog,
            project=session.project,
            sheet_index=idx,
            sheet_count=total,
        )
        for idx, sheet in enumerate(session.project.sheets)
    }


def _check_tuples(session: Session) -> list[tuple[str, str, str, str, str]]:
    return [
        (f.severity, f.check, f.sheet_id or "", f.target or "", f.message)
        for f in run_checks(session.project, session.catalog)
    ]


def test_plc_hoa_analog_sample_round_trip_resolves_local_part(tmp_path: Path) -> None:
    original = build_plc_hoa_analog_sample()
    orig_svgs = _render_all_sheets(original)
    orig_checks = _check_tuples(original)

    saved = tmp_path / "hoa.pcad.yaml"
    original.save(saved)

    # Copy only the YAML file to a fresh directory to confirm self-contained reopen.
    moved_dir = tmp_path / "fresh"
    moved_dir.mkdir()
    moved = moved_dir / "hoa_reopened.pcad.yaml"
    shutil.copy2(saved, moved)

    reopened = open_project(moved)
    assert "local.instrument.transmitter_420" in reopened.catalog.devices
    assert reopened.catalog.get("local.instrument.transmitter_420") == original.catalog.get(
        "local.instrument.transmitter_420"
    )

    reopened_svgs = _render_all_sheets(reopened)
    assert reopened_svgs == orig_svgs

    reopened_checks = _check_tuples(reopened)
    assert reopened_checks == orig_checks
    assert not any(
        "unknown library_id" in msg or ("dangling_wire" == check and "TT1" in msg)
        for _sev, check, _sid, _target, msg in reopened_checks
    )


def test_arbitrary_custom_local_part_round_trips_and_prunes(tmp_path: Path) -> None:
    session = Session.create("Custom part test")
    raw = {
        "id": "custom.pressure_switch",
        "name": "Differential pressure switch",
        "category": "sensor.switch",
        "ref_prefix": "PS",
        "standard": "NEMA/ANSI",
        "tags": ["pressure", "custom"],
        "schematic": {
            "width": 24,
            "height": 18,
            "pins": [
                {"id": "1", "x": 0, "y": 9, "side": "left"},
                {"id": "2", "x": 24, "y": 9, "side": "right"},
            ],
            "draw": [{"rect": [4, 2, 16, 14]}, {"text": [12, 10, "PS", 3]}],
        },
        "panel": {"w": 0, "h": 0, "d": 0, "din": False, "in_panel": False, "mount": "field"},
        "props": {"location": "field", "signal": "discrete"},
    }
    device = _device_from_raw("local", raw)
    session.catalog.devices[device.library_id] = device
    session.place(device.library_id, ref="PS1", x=100, y=60, snap=False)
    session.place("iec.terminals.x_2p5", ref="TB1-1", x=60, y=60, snap=False)
    session.wire("TB1-1.B", "PS1.1", gauge="#18")

    orig_svgs = _render_all_sheets(session)
    path = tmp_path / "custom.pcad.yaml"
    session.save(path)

    reopened = open_project(path)
    loaded_dev = reopened.catalog.get("local.custom.pressure_switch")
    assert loaded_dev == device
    assert loaded_dev.standard == "NEMA/ANSI"
    assert _render_all_sheets(reopened) == orig_svgs

    # Deleting the component and re-saving prunes unused local_library entries.
    reopened.sheet().wires.clear()
    reopened.sheet().components = [c for c in reopened.sheet().components if c.id != "PS1"]
    pruned_path = tmp_path / "pruned.pcad.yaml"
    reopened.save(pruned_path)
    assert "local_library:" not in pruned_path.read_text(encoding="utf-8")


def test_builtin_only_project_omits_local_library_in_yaml(tmp_path: Path) -> None:
    session = Session.create("Builtin only")
    session.place("iec.operators.pb_no", ref="S1", x=40, y=40, snap=False)
    path = tmp_path / "builtin.pcad.yaml"
    session.save(path)
    text = path.read_text(encoding="utf-8")
    assert "local_library:" not in text
    reopened = open_project(path)
    assert reopened.project.local_library == {}
    assert [c.id for c in reopened.sheet().components] == ["S1"]


def test_import_project_file_and_import_any_install_local_library(tmp_path: Path) -> None:
    """Replace-importing a standalone .pcad.yaml registers embedded local parts for rendering."""

    from panelcad.io.exchange import import_any, import_project_file

    original = build_plc_hoa_analog_sample()
    orig_svgs = _render_all_sheets(original)
    saved = tmp_path / "standalone" / "hoa.pcad.yaml"
    original.save(saved)

    # Copy YAML to an isolated folder with no sibling library/ directory.
    isolated = tmp_path / "isolated" / "hoa.pcad.yaml"
    isolated.parent.mkdir(parents=True)
    shutil.copy2(saved, isolated)

    # 1. import_project_file(replace=True)
    sess_replace = Session.create("Replace target")
    import_project_file(sess_replace, isolated, replace=True)
    assert "local.instrument.transmitter_420" in sess_replace.catalog.devices
    assert _render_all_sheets(sess_replace) == orig_svgs

    # 2. import_any() on standalone .pcad.yaml
    sess_any = Session.create("Import-any target")
    result = import_any(sess_any, isolated)
    assert result["kind"] == "project"
    assert "local.instrument.transmitter_420" in sess_any.catalog.devices
    assert _render_all_sheets(sess_any) == orig_svgs


def test_merge_import_preserves_local_library_across_save_and_reopen(tmp_path: Path) -> None:
    """Merge-importing a standalone .pcad.yaml installs and preserves embedded local parts."""

    from panelcad.io.exchange import import_project_file

    original = build_plc_hoa_analog_sample()
    saved = tmp_path / "source" / "hoa.pcad.yaml"
    original.save(saved)

    isolated = tmp_path / "isolated" / "hoa.pcad.yaml"
    isolated.parent.mkdir(parents=True)
    shutil.copy2(saved, isolated)

    # Target session has a differently-named sheet so imported 'main' (with TT1) merges cleanly.
    merged = Session.create("Host job", sheet_id="host", title="Host")
    merged.place("iec.operators.pb_no", ref="S1", x=40, y=40, snap=False)
    import_project_file(merged, isolated, replace=False)

    assert "local.instrument.transmitter_420" in merged.catalog.devices
    assert "local.instrument.transmitter_420" in merged.project.local_library
    merged_svgs = _render_all_sheets(merged)
    assert "main" in merged_svgs

    # Save and reopen in a clean directory: embedded local part must survive and render.
    resaved = tmp_path / "resaved" / "merged.pcad.yaml"
    merged.save(resaved)
    reopened = open_project(resaved)
    assert "local.instrument.transmitter_420" in reopened.catalog.devices
    assert "local.instrument.transmitter_420" in reopened.project.local_library
    assert _render_all_sheets(reopened) == merged_svgs


def test_replace_import_overrides_host_local_part_with_same_id(tmp_path: Path) -> None:
    """Replace-importing a standalone project must use its own local part, not a host part with the same id."""

    from panelcad.io.exchange import import_project_file
    from panelcad.library.catalog import device_to_raw

    lid = "local.instrument.transmitter_420"
    original = build_plc_hoa_analog_sample()
    orig_svgs = _render_all_sheets(original)
    imported_dev = original.catalog.get(lid)
    saved = tmp_path / "source" / "hoa.pcad.yaml"
    original.save(saved)
    isolated = tmp_path / "isolated" / "hoa.pcad.yaml"
    isolated.parent.mkdir(parents=True)
    shutil.copy2(saved, isolated)

    host = Session.create("Host job")
    host_dev = imported_dev.model_copy(deep=True)
    host_dev.name = "HOST VERSION"
    host_dev.ref_prefix = "HOSTTT"
    host.catalog.devices[lid] = host_dev
    host.place("iec.operators.pb_no", ref="S1", x=40, y=40, snap=False)

    import_project_file(host, isolated, replace=True)

    assert host.catalog.get(lid) == imported_dev
    assert host.catalog.get(lid).name != "HOST VERSION"
    assert _render_all_sheets(host) == orig_svgs
    assert "HOST VERSION" not in "".join(_render_all_sheets(host).values())

    resaved = tmp_path / "resaved" / "hoa.pcad.yaml"
    host.save(resaved)
    assert host.project.local_library[lid] == device_to_raw(imported_dev) or (
        host.project.local_library[lid].get("name") == imported_dev.name
    )
    assert host.project.local_library[lid].get("name") != "HOST VERSION"
    reopened = open_project(resaved)
    assert reopened.catalog.get(lid) == imported_dev
    assert reopened.catalog.get(lid).name != "HOST VERSION"
    assert _render_all_sheets(reopened) == orig_svgs
