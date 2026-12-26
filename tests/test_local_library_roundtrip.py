"""Round-trip persistence tests for project-local and in-memory custom library parts."""

from __future__ import annotations

import shutil

import yaml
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
    assert host.project.local_library[lid] == yaml.safe_load(isolated.read_text(encoding="utf-8"))["local_library"][lid]
    assert host.project.local_library[lid].get("name") != "HOST VERSION"
    reopened = open_project(resaved)
    assert reopened.catalog.get(lid) == imported_dev
    assert reopened.catalog.get(lid).name != "HOST VERSION"
    assert _render_all_sheets(reopened) == orig_svgs


def _with_symbol_text(device, text: str, *, name: str, ref_prefix: str):
    """Copy of a local part whose drawn symbol text, name, and ref prefix differ."""

    dev = device.model_copy(deep=True)
    dev.name = name
    dev.ref_prefix = ref_prefix
    for prim in dev.primitives:
        if prim.type == "text":
            prim.text = text
    return dev


def _isolated_copy(src: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "hoa.pcad.yaml"
    shutil.copy2(src, dest)
    return dest


def test_undo_redo_replace_import_restores_same_id_local_symbol(tmp_path: Path) -> None:
    """Undo after replace-import renders the host symbol; redo renders the imported one."""

    lid = "local.instrument.transmitter_420"
    base = build_plc_hoa_analog_sample()
    base_dev = base.catalog.get(lid)

    imported = build_plc_hoa_analog_sample()
    imported.catalog.devices[lid] = _with_symbol_text(
        base_dev, "IMPTT", name="IMPORTED VERSION", ref_prefix="IMPTT"
    )
    imp_path = tmp_path / "imp" / "hoa.pcad.yaml"
    imported.save(imp_path)
    imp_iso = _isolated_copy(imp_path, tmp_path / "imp_iso")
    imp_svg = _render_all_sheets(imported)["main"]

    host = build_plc_hoa_analog_sample()
    host.catalog.devices[lid] = _with_symbol_text(base_dev, "TT", name="HOST VERSION", ref_prefix="TT")
    host_svg = _render_all_sheets(host)["main"]
    assert ">TT<" in host_svg and ">IMPTT<" not in host_svg
    assert ">IMPTT<" in imp_svg

    host.import_any(imp_iso, replace=True)
    assert _render_all_sheets(host)["main"] == imp_svg

    assert host.undo()
    assert host.catalog.get(lid).ref_prefix == "TT"
    undone = _render_all_sheets(host)["main"]
    assert undone == host_svg
    assert ">IMPTT<" not in undone

    assert host.redo()
    assert host.catalog.get(lid).ref_prefix == "IMPTT"
    redone = _render_all_sheets(host)["main"]
    assert redone == imp_svg
    assert ">IMPTT<" in redone


def _host_only_session():
    raw = {
        "id": "custom.host_only",
        "name": "Host only sensor",
        "category": "sensor.switch",
        "ref_prefix": "HS",
        "standard": "NEMA/ANSI",
        "schematic": {
            "width": 24,
            "height": 18,
            "pins": [
                {"id": "1", "x": 0, "y": 9, "side": "left"},
                {"id": "2", "x": 24, "y": 9, "side": "right"},
            ],
            "draw": [{"rect": [4, 2, 16, 14]}, {"text": [12, 10, "HS", 3]}],
        },
        "panel": {"w": 0, "h": 0, "d": 0, "din": False, "in_panel": False, "mount": "field"},
    }
    host = Session.create("Host job")
    dev = _device_from_raw("local", raw)
    host.catalog.devices[dev.library_id] = dev
    host.place(dev.library_id, ref="HS1", x=100, y=60, snap=False)
    return host, dev.library_id


def test_undo_redo_replace_import_restores_host_only_local_part(tmp_path: Path) -> None:
    """Undo after replace-import brings back a host-only local part, saved or not."""

    imported = build_plc_hoa_analog_sample()
    imp_path = tmp_path / "imp" / "hoa.pcad.yaml"
    imported.save(imp_path)
    imp_iso = _isolated_copy(imp_path, tmp_path / "imp_iso")
    imp_svgs = _render_all_sheets(imported)

    for saved in (False, True):
        host, lid = _host_only_session()
        if saved:
            host.save(tmp_path / "host_saved" / "host.pcad.yaml")
        host_svgs = _render_all_sheets(host)
        assert ">HS<" in "".join(host_svgs.values())

        host.import_any(imp_iso, replace=True)
        assert lid not in host.catalog.devices
        assert _render_all_sheets(host) == imp_svgs

        assert host.undo()
        assert lid in host.catalog.devices
        assert _render_all_sheets(host) == host_svgs

        assert host.redo()
        assert lid not in host.catalog.devices
        assert _render_all_sheets(host) == imp_svgs


def _library_yaml(folder: Path, filename: str, raw: dict) -> Path:
    lib = folder / "library"
    lib.mkdir(parents=True, exist_ok=True)
    path = lib / filename
    path.write_text(
        yaml.safe_dump({"library": "local", "version": "0.1", "devices": [raw]}, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _file_part_raw(device_id: str, text: str, *, name: str, ref_prefix: str) -> dict:
    return {
        "id": device_id,
        "name": name,
        "category": "sensor.switch",
        "ref_prefix": ref_prefix,
        "standard": "NEMA/ANSI",
        "schematic": {
            "width": 24,
            "height": 18,
            "pins": [
                {"id": "1", "x": 0, "y": 9, "side": "left"},
                {"id": "2", "x": 24, "y": 9, "side": "right"},
            ],
            "draw": [{"rect": [4, 2, 16, 14]}, {"text": [12, 10, text, 3]}],
        },
        "panel": {"w": 0, "h": 0, "d": 0, "din": False, "in_panel": False, "mount": "field"},
    }


def _open_host_in(folder: Path) -> Session:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "host.pcad.yaml"
    Session.create("Host job").save(path)
    return open_project(path)


def test_undo_redo_replace_import_restores_host_library_file_part(tmp_path: Path) -> None:
    """Undo after replace-import brings back a part loaded from the host library folder."""

    lid = "local.custom.file_part"
    dir_a = tmp_path / "dir_a"
    _library_yaml(dir_a, "file_part.yaml", _file_part_raw("custom.file_part", "FP", name="File part", ref_prefix="FP"))
    host = _open_host_in(dir_a)
    assert host.catalog.source_path(lid) is not None
    host.place(lid, ref="FP1", x=100, y=60, snap=False)
    host_svgs = _render_all_sheets(host)
    assert ">FP<" in "".join(host_svgs.values())
    catalog = host.catalog
    devices = host.catalog.devices

    imported = build_plc_hoa_analog_sample()
    imp_path = tmp_path / "dir_b" / "hoa.pcad.yaml"
    imported.save(imp_path)
    imp_svgs = _render_all_sheets(imported)

    host.import_any(imp_path, replace=True)
    assert lid not in host.catalog.devices
    assert _render_all_sheets(host) == imp_svgs

    assert host.undo()
    assert host.catalog is catalog
    assert host.catalog.devices is devices
    assert lid in host.catalog.devices
    assert _render_all_sheets(host) == host_svgs

    assert host.redo()
    assert lid not in host.catalog.devices
    assert _render_all_sheets(host) == imp_svgs


def test_undo_redo_replace_import_restores_host_library_file_override(tmp_path: Path) -> None:
    """Undo restores a host library-file override of a same-id embedded imported part."""

    from panelcad.library.catalog import device_to_raw

    lid = "local.instrument.transmitter_420"
    base = build_plc_hoa_analog_sample()
    file_dev = _with_symbol_text(base.catalog.get(lid), "FILETT", name="FILE VERSION", ref_prefix="FILETT")
    raw = device_to_raw(file_dev)
    raw["id"] = file_dev.id

    dir_a = tmp_path / "dir_a"
    _library_yaml(dir_a, "tt.yaml", raw)
    saved = dir_a / "host.pcad.yaml"
    base.save(saved)
    host = open_project(saved)
    assert host.catalog.get(lid).ref_prefix == "FILETT"
    host_svg = _render_all_sheets(host)["main"]
    assert ">FILETT<" in host_svg

    imported = build_plc_hoa_analog_sample()
    imported.catalog.devices[lid] = _with_symbol_text(
        base.catalog.get(lid), "IMPTT", name="IMPORTED VERSION", ref_prefix="IMPTT"
    )
    imp_path = tmp_path / "dir_b" / "hoa.pcad.yaml"
    imported.save(imp_path)
    imp_svg = _render_all_sheets(imported)["main"]
    assert ">IMPTT<" in imp_svg

    host.import_any(imp_path, replace=True)
    assert _render_all_sheets(host)["main"] == imp_svg

    assert host.undo()
    undone = _render_all_sheets(host)["main"]
    assert undone == host_svg
    assert ">FILETT<" in undone
    assert ">IMPTT<" not in undone
    assert host.catalog.get(lid).ref_prefix == "FILETT"

    assert host.redo()
    redone = _render_all_sheets(host)["main"]
    assert redone == imp_svg
    assert ">IMPTT<" in redone
    assert ">FILETT<" not in redone


def test_undo_redo_replace_import_drops_imported_folder_library_override(tmp_path: Path) -> None:
    """Undo drops a library-folder override that came from the imported project folder."""

    lid = "local.custom.file_part"
    dir_a = tmp_path / "dir_a"
    _library_yaml(dir_a, "file_part.yaml", _file_part_raw("custom.file_part", "FP", name="Host file part", ref_prefix="FP"))
    host = _open_host_in(dir_a)
    host.place(lid, ref="FP1", x=100, y=60, snap=False)
    host_svgs = _render_all_sheets(host)
    assert ">FP<" in "".join(host_svgs.values())

    imported = build_plc_hoa_analog_sample()
    dir_b = tmp_path / "dir_b"
    imp_path = dir_b / "hoa.pcad.yaml"
    imported.save(imp_path)
    _library_yaml(
        dir_b,
        "override.yaml",
        _file_part_raw("custom.file_part", "OVR", name="Imported override", ref_prefix="OVR"),
    )

    host.import_any(imp_path, replace=True)
    assert host.catalog.get(lid).ref_prefix == "OVR"
    imported_svgs = _render_all_sheets(host)

    assert host.undo()
    assert host.catalog.get(lid).ref_prefix == "FP"
    undone = _render_all_sheets(host)
    assert undone == host_svgs
    assert ">OVR<" not in "".join(undone.values())

    assert host.redo()
    assert host.catalog.get(lid).ref_prefix == "OVR"
    assert _render_all_sheets(host) == imported_svgs
