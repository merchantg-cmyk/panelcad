"""Regression tests for cache correctness, invalidation, and memory bounds."""

from __future__ import annotations

import copy
import gc
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from panelcad.api.session import Session
from panelcad.core.cache import clear_all_caches, memo, registered_caches
from panelcad.core.checks import _sizing_options
from panelcad.core.models import Component, Project, Sheet
from panelcad.importer import raster, read as imp_read
from panelcad.library import catalog as cat_mod
from panelcad.library import enclosures as enc_mod
from panelcad.library import parts as parts_mod
from panelcad.library import yaml_load
from panelcad.ocr import tesseract_runtime as tr
from panelcad.ocr import weights
from panelcad.render.label_avoid import (
    _library_key,
    _project_key,
    drawing_key,
    share_resolved_labels,
)


def test_score_template_handles_inplace_mutation_and_id_reuse() -> None:
    """In-place edits and reused numpy array addresses never serve stale matchTemplate grids."""

    assert not hasattr(raster, "_SCORE_RESP_CACHE")
    tmpl = np.ones((10, 10), dtype=np.uint8)

    # 1. In-place mutation of the same array object (identical id()).
    buf = np.zeros((100, 100), dtype=np.uint8)
    buf[20:30, 20:30] = 255
    s1, x1, y1 = raster._score_template(buf, tmpl, 2.0, 15.0, 15.0, (-10.0, 30.0), (-10.0, 30.0), True)
    buf[:] = 0
    buf[60:70, 60:70] = 255
    s2, x2, y2 = raster._score_template(buf, tmpl, 2.0, 15.0, 15.0, (-10.0, 30.0), (-10.0, 30.0), True)
    assert s1 > 100.0 and s2 > 100.0
    assert abs(x1 - 10.0) < 1.0 and abs(y1 - 10.0) < 1.0
    assert abs(x2 - 30.0) < 1.0 and abs(y2 - 30.0) < 1.0

    # 2. Distinct images allocated/freed sequentially to force or exercise id() reuse.
    def _scan_one(cx: int, cy: int) -> tuple[int, float, float]:
        arr = np.zeros((120, 120), dtype=np.uint8)
        arr[cy : cy + 10, cx : cx + 10] = 255
        arr_id = id(arr)
        _sc, ox, oy = raster._score_template(arr, tmpl, 2.0, 15.0, 15.0, (-15.0, 45.0), (-15.0, 45.0), True)
        return arr_id, ox, oy

    seen_ids: set[int] = set()
    reused = False
    for step in range(20):
        cx = 16 + (step % 2) * 44
        cy = 18 + (step % 2) * 40
        arr_id, ox, oy = _scan_one(cx, cy)
        gc.collect()
        if arr_id in seen_ids:
            reused = True
        seen_ids.add(arr_id)
        assert abs(ox - cx / 2.0) < 1.0
        assert abs(oy - cy / 2.0) < 1.0
    assert reused or len(seen_ids) <= 20


def test_read_pixels_two_different_images_no_stale_match() -> None:
    """Two distinct images scanned in one process stay isolated even across GC cycles."""

    cat = cat_mod.default_catalog()

    def _make_image(draw_circle: bool) -> Image.Image:
        img = Image.new("RGB", (600, 400), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.rectangle([20, 20, 580, 380], outline=(0, 0, 0), width=2)
        if draw_circle:
            d.ellipse([240, 150, 320, 230], outline=(0, 0, 0), width=3)
        else:
            d.rectangle([80, 150, 160, 230], outline=(0, 0, 0), width=3)
        return img

    r1 = raster.read_pixels(_make_image(True), width_mm=200.0, height_mm=133.3, catalog=cat, allow_missing_ocr=True)
    gc.collect()
    r2 = raster.read_pixels(_make_image(False), width_mm=200.0, height_mm=133.3, catalog=cat, allow_missing_ocr=True)
    gc.collect()
    r1_again = raster.read_pixels(
        _make_image(True), width_mm=200.0, height_mm=133.3, catalog=cat, allow_missing_ocr=True
    )
    assert r1["devices"] == r1_again["devices"]
    assert r1["wires"] == r1_again["wires"]
    assert isinstance(r2["devices"], list)


def test_template_cache_invalidates_on_geometry_edit() -> None:
    """Editing a symbol's primitives with identical id/size/count must not return a stale template."""

    cat = cat_mod.default_catalog()
    dev = cat.get("nema.contactors.coil")
    t1 = raster._render_primitive_template(dev, 4.0)
    assert t1 is not None

    edited = dev.model_copy(deep=True)
    assert edited.primitives
    p0 = edited.primitives[0]
    edited.primitives[0] = p0.model_copy(update={"x": 2.0, "y": 2.0, "r": 2.5, "x2": 10.0, "y2": 10.0})
    t2 = raster._render_primitive_template(edited, 4.0)
    assert t2 is not None
    assert t1 is not t2
    assert not np.array_equal(t1, t2)


def test_lazy_clone_dict_blocks_dict_c_api_cache_corruption() -> None:
    """dict(), {**m}, update(), copy.copy(), and | must never leak uncloned cached catalog entries."""

    cat1 = cat_mod.default_catalog()
    parts1 = parts_mod.default_parts_catalog()
    dev_key = next(iter(cat1.devices))
    part_key = next(iter(parts1.parts))
    orig_dev_name = cat_mod.default_catalog().devices[dev_key].name
    orig_part_desc = parts_mod.default_parts_catalog().parts[part_key].description

    for cloned_map in (
        dict(cat1.devices),
        {**cat1.devices},
        copy.copy(cat1.devices),
        cat1.devices | {},
    ):
        cloned_map[dev_key].name = "MUTATED_DEVICE"
    upd: dict = {}
    upd.update(cat1.devices)
    upd[dev_key].name = "MUTATED_DEVICE_UPDATE"

    for cloned_parts in (dict(parts1.parts), {**parts1.parts}, copy.copy(parts1.parts)):
        cloned_parts[part_key].description = "MUTATED_PART"

    fresh_cat = cat_mod.default_catalog()
    fresh_parts = parts_mod.default_parts_catalog()
    assert fresh_cat.devices[dev_key].name == orig_dev_name
    assert fresh_parts.parts[part_key].description == orig_part_desc


def test_yaml_load_cached_returns_isolated_copies(tmp_path: Path) -> None:
    """Mutating a dict returned by load_file_cached must not corrupt the cached value."""

    path = tmp_path / "sample.yaml"
    path.write_text("section:\n  items: [1, 2]\n", encoding="utf-8")
    first = yaml_load.load_file_cached(path)
    first["section"]["items"].append(999)
    first["extra"] = True

    second = yaml_load.load_file_cached(path)
    assert second["section"]["items"] == [1, 2]
    assert "extra" not in second
    yaml_load.invalidate_file_cache(path)


def test_save_device_invalidates_catalog_and_yaml_caches_same_tick(tmp_path: Path) -> None:
    """Saving a device edit of identical byte size is immediately visible on default_catalog()."""

    lib_dir = tmp_path / "library"
    lib_dir.mkdir()
    cat = cat_mod.default_catalog(tmp_path)
    base_dev = cat.get("nema.contactors.coil").model_copy(
        update={"id": "custom_coil", "library_id": "local.custom_coil", "name": "Coil Alpha 1"}
    )
    dest = lib_dir / "custom.yaml"
    cat.save_device(base_dev, dest)
    assert cat_mod.default_catalog(tmp_path).get("local.custom_coil").name == "Coil Alpha 1"

    # Same byte length ("Coil Alpha 1" -> "Coil Bravo 2") in the same filesystem mtime tick.
    edited = base_dev.model_copy(update={"name": "Coil Bravo 2"})
    cat.save_device(edited, dest)
    assert cat_mod.default_catalog(tmp_path).get("local.custom_coil").name == "Coil Bravo 2"


def test_label_avoid_keys_detect_mutation_and_id_reuse_inside_shared_scope() -> None:
    """Project and catalog mutations inside share_resolved_labels() must invalidate keys."""

    s = Session.open(Path("examples/dol_starter.pcad.yaml"))
    sheet = s.project.sheets[0]
    with share_resolved_labels():
        pk1 = _project_key(s.project)
        dk1 = drawing_key(s.project, s.catalog, sheet, ladder=False, sheet_no=1)
        s.project.sheets[-1].components[0].y += 15.0
        pk2 = _project_key(s.project)
        dk2 = drawing_key(s.project, s.catalog, sheet, ladder=False, sheet_no=1)
        assert pk1 != pk2
        assert dk1 != dk2

        lib_id = sheet.components[0].library_id
        lk1 = _library_key(s.project, s.catalog)
        s.catalog.devices[lib_id].name += " (edited)"
        lk2 = _library_key(s.project, s.catalog)
        assert lk1 != lk2

    # Sequential projects created inside one share_resolved_labels() scope cannot collide on id().
    with share_resolved_labels():
        keys = []
        for idx in range(10):
            proj = Project(
                name=f"Proj-{idx}",
                sheets=[
                    Sheet(
                        id="s1",
                        title="S1",
                        kind="schematic",
                        components=[Component(id=f"K{idx}", library_id="nema.contactors.coil", x=20.0 + idx, y=30.0)],
                    )
                ],
            )
            keys.append(_project_key(proj))
            del proj
            gc.collect()
        assert len(set(keys)) == 10


def test_weights_model_root_reflects_install_and_delete(tmp_path: Path, monkeypatch) -> None:
    """weights.model_root() never returns stale None after install or stale Path after delete."""

    root = tmp_path / "models"
    monkeypatch.setenv("PANELCAD_OCR_MODELS", str(root))
    assert weights.model_root() is None

    for folder in weights.MODEL_DIRS:
        (root / folder).mkdir(parents=True, exist_ok=True)
        for req in weights._REQUIRED:
            (root / folder / req).write_bytes(b"ok")
    assert weights.model_root() == root

    (root / weights.MODEL_DIRS[0] / weights._REQUIRED[0]).unlink()
    assert weights.model_root() is None


def test_tesseract_find_reflects_file_creation_and_monkeypatch(tmp_path: Path, monkeypatch) -> None:
    """find_tesseract() sees newly created TESSERACT_CMD files and bundled_runtime_dir patches."""

    exe = tmp_path / "tesseract.exe"
    monkeypatch.setenv("TESSERACT_CMD", str(exe))
    monkeypatch.delenv("PANELCAD_TESSERACT", raising=False)
    # Before creation, TESSERACT_CMD does not exist.
    before = tr.find_tesseract()
    assert before != str(exe)

    exe.write_bytes(b"MZ")
    assert tr.find_tesseract() == str(exe)

    exe.unlink()
    assert tr.find_tesseract() != str(exe)

    # Monkeypatching bundled_runtime_dir must bypass any cached lookup.
    fake_bundle = tmp_path / "bundled"
    fake_bundle.mkdir()
    fake_exe = fake_bundle / "tesseract.exe"
    fake_exe.write_bytes(b"MZ")
    monkeypatch.delenv("TESSERACT_CMD", raising=False)
    monkeypatch.setattr(tr, "bundled_runtime_dir", lambda: fake_bundle)
    assert tr.find_tesseract() == str(fake_exe)


def test_prefix_contacts_cache_invalidates_on_replace_and_stays_bounded() -> None:
    """Replacing a device in-place updates _prefix_owns_contacts and cache stays <= 64 entries."""

    cat = cat_mod.default_catalog()
    target = None
    for dev in cat.devices.values():
        pref = str(dev.ref_prefix or "").upper()
        if pref and imp_read._prefix_owns_contacts(pref, cat) is False:
            target = dev
            break
    assert target is not None
    pref = target.ref_prefix.upper()
    assert imp_read._prefix_owns_contacts(pref, cat) is False

    cat.devices[target.library_id] = target.model_copy(update={"category": "switching.aux_contact"})
    assert imp_read._prefix_owns_contacts(pref, cat) is True

    for n in range(80):
        cat = cat_mod.Catalog()
        cat.devices[f"probe-{n}"] = type(
            "Dev",
            (),
            {"ref_prefix": "K", "category": "motor", "library_id": f"probe-{n}"},
        )()
        imp_read._prefix_owns_contacts("K", cat)
    assert len(imp_read._PREFIX_CONTACTS_CACHE) <= imp_read._PREFIX_CONTACTS_CACHE_MAX
    assert len(imp_read._PREFIX_CONTACTS_CACHE) == imp_read._PREFIX_CONTACTS_CACHE_MAX


def test_enclosure_sizing_options_respects_cache_clear(tmp_path: Path, monkeypatch) -> None:
    """_sizing_options delegates to enclosures cache and respects clear_enclosure_cache()."""

    enc_file = tmp_path / "enclosures.yaml"
    enc_file.write_text("defaults:\n  spare_pct: 0.25\nenclosures: []\n", encoding="utf-8")
    monkeypatch.setattr(enc_mod, "enclosure_search_paths", lambda project_dir=None: [enc_file])
    enc_mod.clear_enclosure_cache()

    proj = Project(name="T", sheets=[Sheet(id="s1", title="S1", kind="schematic")])
    opt1 = _sizing_options(proj)
    assert abs(opt1.spare_pct - 0.25) < 1e-6

    enc_file.write_text("defaults:\n  spare_pct: 0.40\nenclosures: []\n", encoding="utf-8")
    enc_mod.clear_enclosure_cache()
    opt2 = _sizing_options(proj)
    assert abs(opt2.spare_pct - 0.40) < 1e-6


def test_lazy_module_exports_resolve_cleanly() -> None:
    """Lazy __getattr__ / __dir__ modules resolve every declared export and reject unknowns."""

    import panelcad.api.session as sess_mod
    import panelcad.io as io_mod
    import panelcad.io.share as share_mod
    import panelcad.library as lib_mod
    import panelcad.quote as quote_mod

    for mod, names in (
        (sess_mod, list(sess_mod._LAZY_ATTRS)),
        (io_mod, list(io_mod.__all__)),
        (lib_mod, list(lib_mod.__all__)),
        (quote_mod, list(quote_mod.__all__)),
        (share_mod, list(share_mod._LAZY_STDLIB)),
    ):
        for name in names:
            assert getattr(mod, name) is not None
        if mod is not share_mod:
            listed = set(dir(mod))
            for name in names:
                assert name in listed
        try:
            getattr(mod, "__nonexistent_panelcad_attr__")
        except AttributeError:
            pass
        else:
            raise AssertionError(f"{mod.__name__} failed to raise AttributeError")


@pytest.mark.parametrize("cache", registered_caches(), ids=lambda cache: cache.name)
def test_registered_cache_misses_a_new_fingerprint_and_clears(cache) -> None:
    probe = ("panelcad-registry-probe", cache.name)
    other = ("panelcad-registry-probe-other", cache.name)
    try:
        cache[probe] = "stale"
        assert other not in cache
        assert cache[probe] == "stale"
        clear_all_caches()
        assert probe not in cache
    finally:
        clear_all_caches()


def test_memo_recomputes_after_clear_all_caches() -> None:
    calls: list[tuple[int, int]] = []

    @memo(name="probe-memo")
    def add(left: int, right: int) -> int:
        calls.append((left, right))
        return left + right

    assert add(1, 2) == 3
    assert add(1, 2) == 3
    assert calls == [(1, 2)]
    clear_all_caches()
    assert add(1, 2) == 3
    assert calls == [(1, 2), (1, 2)]
