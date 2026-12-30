from __future__ import annotations

import copy as _copy
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from panelcad.core.block import parse_attributes
from panelcad.core.cache import FingerprintCache
from panelcad.core.models import Device, PinDef
from panelcad.core.primitives import Primitive, expand_draw_item, land_leads_on_circle
from panelcad.library import yaml_load as _lib_yaml
from panelcad.library.io_modules import (
    IoGroup,
    IoModule,
    IoPoint,
    IoPower,
    finalize_io_modules,
    install_io_modules,
    is_io_module_file,
)
from panelcad.library.panel import resolve_panel
from panelcad.library.parts import _LazyCloneDict, is_parts_library_file
from panelcad.library.paths import library_search_paths
from panelcad.library.ports import parse_port

_LazyDeviceDict = _LazyCloneDict


class _TrackedDict(dict):
    """``dict`` subclass that notifies its owner whenever entries are mutated."""

    def __init__(self, initial: Any = (), on_change: Callable[[], None] | None = None) -> None:
        super().__init__(initial)
        self._on_change = on_change

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        self._notify()

    def __delitem__(self, key: Any) -> None:
        super().__delitem__(key)
        self._notify()

    def pop(self, key: Any, *args: Any) -> Any:
        if len(args) > 1:
            raise TypeError(f"pop expected at most 2 arguments, got {1 + len(args)}")
        if key in self:
            val = super().pop(key)
            self._notify()
            return val
        if args:
            return args[0]
        raise KeyError(key)

    def popitem(self) -> tuple[Any, Any]:
        item = super().popitem()
        self._notify()
        return item

    def clear(self) -> None:
        if self:
            super().clear()
            self._notify()

    def update(self, *args: Any, **kwargs: Any) -> None:
        tmp = dict(*args, **kwargs)
        if tmp:
            super().update(tmp)
            self._notify()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return super().__getitem__(key)
        super().__setitem__(key, default)
        self._notify()
        return default

    def __ior__(self, other: Any) -> "_TrackedDict":
        self.update(other)
        return self

    def copy(self) -> dict[Any, Any]:
        return dict(self)

    def __copy__(self) -> dict[Any, Any]:
        return dict(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> dict[Any, Any]:
        return {_copy.deepcopy(k, memo): _copy.deepcopy(v, memo) for k, v in self.items()}


class _TrackedPrefixMap(_TrackedDict):
    """Nested ``dict[str, dict[str, str]]`` whose inner dicts also bump catalog version."""

    def __init__(self, initial: Any = (), on_change: Callable[[], None] | None = None) -> None:
        dict.__init__(self)
        self._on_change = on_change
        if initial:
            for key, val in dict(initial).items():
                dict.__setitem__(self, key, self._wrap(val))

    def _wrap(self, value: Any) -> Any:
        if isinstance(value, _TrackedDict) and value._on_change == self._on_change:
            return value
        if isinstance(value, dict):
            return _TrackedDict(value, self._on_change)
        return value

    def __setitem__(self, key: Any, value: Any) -> None:
        dict.__setitem__(self, key, self._wrap(value))
        self._notify()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return dict.__getitem__(self, key)
        wrapped = self._wrap(default)
        dict.__setitem__(self, key, wrapped)
        self._notify()
        return wrapped

    def update(self, *args: Any, **kwargs: Any) -> None:
        tmp = dict(*args, **kwargs)
        if tmp:
            for key, val in tmp.items():
                dict.__setitem__(self, key, self._wrap(val))
            self._notify()

    def copy(self) -> dict[Any, Any]:
        return {k: dict(v) if isinstance(v, dict) else v for k, v in self.items()}

    def __copy__(self) -> dict[Any, Any]:
        return self.copy()


class _TrackedList(list):
    """``list`` subclass that notifies its owner whenever elements are mutated."""

    def __init__(self, initial: Any = (), on_change: Callable[[], None] | None = None) -> None:
        super().__init__(initial)
        self._on_change = on_change

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def __setitem__(self, index: Any, value: Any) -> None:
        super().__setitem__(index, value)
        self._notify()

    def __delitem__(self, index: Any) -> None:
        super().__delitem__(index)
        self._notify()

    def append(self, value: Any) -> None:
        super().append(value)
        self._notify()

    def extend(self, values: Any) -> None:
        items = list(values)
        if items:
            super().extend(items)
            self._notify()

    def insert(self, index: Any, value: Any) -> None:
        super().insert(index, value)
        self._notify()

    def pop(self, index: Any = -1) -> Any:
        val = super().pop(index)
        self._notify()
        return val

    def remove(self, value: Any) -> None:
        super().remove(value)
        self._notify()

    def clear(self) -> None:
        if self:
            super().clear()
            self._notify()

    def reverse(self) -> None:
        if len(self) > 1:
            super().reverse()
            self._notify()

    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        if len(self) > 1:
            super().sort(key=key, reverse=reverse)
            self._notify()

    def __iadd__(self, values: Any) -> "_TrackedList":
        self.extend(values)
        return self

    def __imul__(self, count: Any) -> "_TrackedList":
        before = len(self)
        super().__imul__(count)
        if len(self) != before:
            self._notify()
        return self

    def copy(self) -> list[Any]:
        return list(self)

    def __copy__(self) -> list[Any]:
        return list(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> list[Any]:
        return [_copy.deepcopy(v, memo) for v in self]


class Catalog:
    def __init__(self) -> None:
        self._version: int = 0
        self._devices: Any = _TrackedDict({}, self._bump_version)
        self._loaded_files_data: _TrackedList = _TrackedList([], self._bump_version)
        self._device_files_data: _TrackedDict = _TrackedDict({}, self._bump_version)
        self._ref_prefix_maps: _TrackedPrefixMap = _TrackedPrefixMap({}, self._bump_version)
        self._io_modules: Any = _TrackedDict({}, self._bump_version)

    @property
    def version(self) -> int:
        """Monotonic counter incremented whenever catalog contents are mutated."""

        return self._version

    def _bump_version(self) -> None:
        self._version += 1

    @property
    def devices(self) -> dict[str, Device]:
        return self._devices

    @devices.setter
    def devices(self, value: Any) -> None:
        if isinstance(value, _LazyCloneDict):
            value._on_change = self._bump_version
            self._devices = value
        elif isinstance(value, _TrackedDict) and value._on_change == self._bump_version:
            self._devices = value
        else:
            self._devices = _TrackedDict(value, self._bump_version)
        self._bump_version()

    @property
    def _loaded_files(self) -> list[Path]:
        return self._loaded_files_data

    @_loaded_files.setter
    def _loaded_files(self, value: Any) -> None:
        if isinstance(value, _TrackedList) and value._on_change == self._bump_version:
            self._loaded_files_data = value
        else:
            self._loaded_files_data = _TrackedList(value, self._bump_version)
        self._bump_version()

    @property
    def _device_files(self) -> dict[str, Path]:
        return self._device_files_data

    @_device_files.setter
    def _device_files(self, value: Any) -> None:
        if isinstance(value, _TrackedDict) and value._on_change == self._bump_version:
            self._device_files_data = value
        else:
            self._device_files_data = _TrackedDict(value, self._bump_version)
        self._bump_version()

    @property
    def ref_prefix_maps(self) -> dict[str, dict[str, str]]:
        return self._ref_prefix_maps

    @ref_prefix_maps.setter
    def ref_prefix_maps(self, value: Any) -> None:
        if isinstance(value, _TrackedPrefixMap) and value._on_change == self._bump_version:
            self._ref_prefix_maps = value
        else:
            self._ref_prefix_maps = _TrackedPrefixMap(value, self._bump_version)
        self._bump_version()

    @property
    def io_modules(self) -> dict[str, Any]:
        return self._io_modules

    @io_modules.setter
    def io_modules(self, value: Any) -> None:
        if isinstance(value, _LazyCloneDict):
            value._on_change = self._bump_version
            self._io_modules = value
        elif isinstance(value, _TrackedDict) and value._on_change == self._bump_version:
            self._io_modules = value
        else:
            self._io_modules = _TrackedDict(value, self._bump_version)
        self._bump_version()

    @classmethod
    def load_builtin(cls, project_dir: Path | None = None) -> "Catalog":
        return default_catalog(project_dir)

    def __contains__(self, library_id: object) -> bool:
        return str(library_id) in self.devices

    def load_defaults(self, project_dir: Path | None = None) -> None:
        from panelcad.core.refs import (
            NEMA_STANDARD,
            PREFIX_FILENAME,
            _as_prefix_map,
            _merge_prefix_maps,
            _prefix_search_dirs,
            is_prefix_library_file,
        )

        prefix_data_by_dir: dict[str, dict[str, Any]] = {}
        for directory in library_search_paths(project_dir):
            self.load_dir(
                directory,
                _is_prefix_fn=is_prefix_library_file,
                _prefix_sink=prefix_data_by_dir,
            )
        merged: dict[str, dict[str, str]] = {}
        for directory in _prefix_search_dirs(project_dir):
            resolved = os.path.realpath(directory)
            data = prefix_data_by_dir.get(resolved)
            if data is None:
                path = directory / PREFIX_FILENAME
                if path.is_file():
                    raw = _lib_yaml.load_file_cached(path) or {}
                    data = raw if isinstance(raw, dict) else {}
            if not data:
                continue
            block = data.get("standards")
            if not isinstance(block, dict):
                block = {
                    key: value
                    for key, value in data.items()
                    if key not in {"kind", "version", "devices"}
                }
            maps: dict[str, dict[str, str]] = {}
            for raw_std, raw_map in (block or {}).items():
                std = normalize_standard(str(raw_std), default="")
                if std != NEMA_STANDARD:
                    continue
                mapped = _as_prefix_map(raw_map)
                if mapped:
                    maps[std] = mapped
            _merge_prefix_maps(merged, maps)
        _replace_mapping(self.ref_prefix_maps, merged)
        self._bump_version()

    def load_dir(
        self,
        directory: Path,
        *,
        _is_prefix_fn: Any = None,
        _prefix_sink: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        try:
            with os.scandir(directory) as it:
                entries = [entry.name for entry in it]
        except OSError:
            return
        if _is_prefix_fn is None:
            from panelcad.core.refs import is_prefix_library_file

            _is_prefix_fn = is_prefix_library_file
        yaml_names = sorted(n for n in entries if n.endswith(".yaml"))
        yml_names = sorted(n for n in entries if n.endswith(".yml"))
        for name in yaml_names + yml_names:
            self.load_file(
                directory / name,
                _is_prefix_fn=_is_prefix_fn,
                _prefix_sink=_prefix_sink,
            )
        finalize_io_modules(self)

    def load_file(
        self,
        path: Path,
        *,
        _is_prefix_fn: Any = None,
        _prefix_sink: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        data = _lib_yaml.load_file_cached(path) or {}
        if _is_prefix_fn is None:
            from panelcad.core.refs import is_prefix_library_file

            _is_prefix_fn = is_prefix_library_file
        if _is_prefix_fn(data):
            self._loaded_files.append(path)
            if _prefix_sink is not None and path.name == "ref_prefixes.yaml" and isinstance(data, dict):
                _prefix_sink[os.path.realpath(path.parent)] = data
            return
        if is_parts_library_file(data):
            self._loaded_files.append(path)
            return
        if is_io_module_file(data):
            install_io_modules(self, data, path)
            self._loaded_files.append(path)
            return
        if str(data.get("kind") or "") == "cutouts":
            self._loaded_files.append(path)
            return
        lib_name = str(data.get("library", "local"))
        for raw in list(data.get("devices") or []) + expand_jumper_tables(data):
            device = _device_from_raw(lib_name, raw)
            self.devices[device.library_id] = device
            self._device_files[device.library_id] = path
        self._loaded_files.append(path)

    def get(self, library_id: str) -> Device:
        try:
            return self.devices[library_id]
        except KeyError as exc:
            raise KeyError(f"unknown library_id '{library_id}'") from exc

    def search(self, query: str = "", standard: str | None = None) -> list[Device]:
        q = query.lower().strip()
        want = normalize_standard(standard, default="") if standard else ""
        items = [
            d
            for d in self.devices.values()
            if d.library_id not in {"reconstruct.needs_info", "reconstruct.measured_envelope"}
        ]
        if want:
            items = [d for d in items if d.standard == want]
        if q:
            compact = q.replace("/", "").replace("-", "").replace(" ", "")
            items = [
                d
                for d in items
                if q in d.library_id.lower()
                or q in d.name.lower()
                or q in d.category.lower()
                or compact in d.standard.lower().replace("/", "")
                or any(q in t.lower() for t in d.tags)
            ]
        return sorted(items, key=_search_key)

    def categories(self) -> list[str]:
        return sorted({d.category for d in self.devices.values()})

    def snapshot(self) -> dict[str, Any]:
        """Copy of every catalog field, isolated from later in-place changes."""

        return {
            "devices": _copy_devices(self.devices),
            "loaded_files": list(self._loaded_files),
            "device_files": dict(self._device_files),
            "ref_prefix_maps": {key: dict(value) for key, value in self.ref_prefix_maps.items()},
            "io_modules": _copy_io_modules(self.io_modules),
        }

    def restore_snapshot(self, snap: dict[str, Any]) -> None:
        """Put every catalog field back to ``snap``, keeping this catalog and its containers."""

        _replace_mapping(self.devices, _copy_devices(snap["devices"]))
        self._loaded_files[:] = list(snap["loaded_files"])
        _replace_mapping(self._device_files, dict(snap["device_files"]))
        _replace_mapping(
            self.ref_prefix_maps,
            {key: dict(value) for key, value in snap["ref_prefix_maps"].items()},
        )
        _replace_mapping(self.io_modules, _copy_io_modules(snap["io_modules"]))
        self._bump_version()

    def copy_from(self, other: "Catalog") -> None:
        """Replace this catalog's contents with ``other``, keeping this catalog object."""

        self.restore_snapshot(other.snapshot())

    def source_path(self, library_id: str) -> Path | None:
        return self._device_files.get(library_id)

    def save_device(self, device: Device, path: Path | str) -> Path:
        """Write or replace one device in a YAML library file. Reload it into this catalog."""

        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        lib_name = device.library_id.split(".", 1)[0] if "." in device.library_id else "local"
        if dest.is_file():
            data = _lib_yaml.safe_load(dest.read_text(encoding="utf-8")) or {}
            lib_name = str(data.get("library") or lib_name)
            devices_raw = list(data.get("devices") or [])
        else:
            data = {"library": lib_name, "version": "0.1"}
            devices_raw = []
        raw = device_to_raw(device)
        replaced = False
        for i, existing in enumerate(devices_raw):
            if str(existing.get("id") or "") == device.id:
                devices_raw[i] = raw
                replaced = True
                break
        if not replaced:
            devices_raw.append(raw)
        data["library"] = lib_name
        data["devices"] = devices_raw
        dest.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        _lib_yaml.invalidate_file_cache(dest)
        _CATALOG_CACHE.clear()
        loaded = _device_from_raw(lib_name, raw)
        self.devices[loaded.library_id] = loaded
        self._device_files[loaded.library_id] = dest
        return dest


_STANDARD_RANK = {"IEC": 0, "NEMA/ANSI": 1, "OEM": 2}


def normalize_standard(value: str | None, *, default: str = "IEC") -> str:
    """Map library names and aliases onto IEC, NEMA/ANSI, or OEM.

    NEMA/ANSI is one North American group. ANSI, JIC, and NFPA all land there.
    """

    if value is None or str(value).strip() == "":
        return default
    token = "".join(ch.lower() for ch in str(value) if ch.isalnum())
    if token in {"nema", "ansi", "jic", "nfpa", "nemaansi"}:
        return "NEMA/ANSI"
    if token in {"oem", "adc"}:
        return "OEM"
    if token == "iec":
        return "IEC"
    return default


def _search_key(device: Device) -> tuple[int, str]:
    return (_STANDARD_RANK.get(device.standard, 9), device.library_id)


def _as_tag(value: Any) -> str:
    # YAML 1.1 parses unquoted no/yes/on/off as booleans.
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


_JUMPER_SCHEMATIC = {
    "width": 10,
    "height": 8,
    "pins": [],
    "draw": [{"rect": [1, 2, 8, 4]}],
}


def expand_jumper_tables(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn a compact ``jumpers:`` table into catalog devices you can extend."""

    rows: list[dict[str, Any]] = []
    for series in data.get("jumpers") or []:
        if not isinstance(series, dict):
            continue
        family = str(series.get("family") or "generic")
        try:
            pitch = float(series.get("pitch_mm") or 5.2)
        except (TypeError, ValueError):
            pitch = 5.2
        manufacturer = str(series.get("manufacturer") or "")
        kind = str(series.get("kind") or "bridge")
        cut_default = bool(series.get("cut_to_length") or False)
        pitch_slug = f"{pitch:g}".replace(".", "p")
        for item in series.get("items") or []:
            if not isinstance(item, dict):
                continue
            try:
                poles = int(item.get("poles") or 2)
            except (TypeError, ValueError):
                poles = 2
            poles = max(2, poles)
            device_id = str(item.get("id") or f"jumpers.{family}_{poles}p_{pitch_slug}")
            cut = bool(item["cut_to_length"]) if "cut_to_length" in item else cut_default
            part = str(item.get("part_number") or f"{poles}-pole jumper")
            name = str(item.get("name") or part)
            props: dict[str, Any] = {
                "accessory": "jumper",
                "jumper_family": family,
                "pitch_mm": pitch,
                "poles": poles,
                "jumper_kind": str(item.get("kind") or kind),
                "cut_to_length": cut,
                "manufacturer": str(item.get("manufacturer") or manufacturer),
                "part_number": part,
                "catalog": str(item.get("catalog") or part),
            }
            extra = item.get("props")
            if isinstance(extra, dict):
                props.update(extra)
            raw: dict[str, Any] = {
                "id": device_id,
                "name": name,
                "category": "connection.jumper",
                "ref_prefix": "J",
                "tags": ["jumper", kind, family],
                "schematic": dict(_JUMPER_SCHEMATIC),
                "panel": {
                    "w": max(1.0, pitch * max(poles - 1, 1)),
                    "h": 4.0,
                    "d": 3.0,
                    "din": False,
                    "in_panel": True,
                    "mount": "none",
                    "dims": "catalog",
                },
                "props": props,
            }
            standard = item.get("standard") or series.get("standard")
            if standard:
                raw["standard"] = standard
            rows.append(raw)
    return rows


def _device_from_raw(lib_name: str, raw: dict[str, Any]) -> Device:
    schematic = raw.get("schematic") or {}
    panel_raw = raw.get("panel") or {}
    pins = [PinDef.model_validate(p) for p in schematic.get("pins", [])]  # includes optional OEM label
    primitives: list[Primitive] = []
    for item in schematic.get("draw", []):
        primitives.append(expand_draw_item(item))
    primitives = land_leads_on_circle(str(raw.get("category", "")), pins, primitives)
    attributes = parse_attributes(schematic.get("attributes"))
    footprint_primitives: list[Primitive] = []
    footprint_attributes = []
    if isinstance(panel_raw, dict):
        for item in panel_raw.get("draw") or []:
            footprint_primitives.append(expand_draw_item(item))
        footprint_attributes = parse_attributes(panel_raw.get("attributes"))
    box = schematic.get("box")
    if box and len(box) == 4:
        w, h = float(box[2]), float(box[3])
    elif box and len(box) == 2:
        w, h = float(box[0]), float(box[1])
    else:
        w = float(schematic.get("width", 20))
        h = float(schematic.get("height", 40))
    category = str(raw.get("category", "misc"))
    panel = resolve_panel(category, panel_raw if isinstance(panel_raw, dict) else {})
    ports = [parse_port(p) for p in raw.get("ports") or [] if isinstance(p, dict)]
    device_id = str(raw["id"])
    return Device(
        library_id=f"{lib_name}.{device_id}",
        id=device_id,
        name=str(raw.get("name", device_id)),
        category=category,
        ref_prefix=str(raw.get("ref_prefix", "A")),
        tags=[_as_tag(t) for t in raw.get("tags", [])],
        schematic_width=w,
        schematic_height=h,
        pins=pins,
        primitives=primitives,
        attributes=attributes,
        ports=ports,
        panel=panel,
        footprint_primitives=footprint_primitives,
        footprint_attributes=footprint_attributes,
        block_kind=str(raw.get("block") or ""),
        properties=dict(raw.get("props") or raw.get("properties") or {}),
        standard=normalize_standard(raw.get("standard") or lib_name),
    )


def _primitive_to_draw(prim: Any) -> dict[str, Any]:
    if not isinstance(prim, Primitive):
        if isinstance(prim, dict):
            if any(k in prim for k in ("rect", "line", "circle", "arc", "polyline", "text")):
                return dict(prim)
            prim = expand_draw_item(prim)
        else:
            prim = Primitive.model_validate(prim)
    if prim.type == "rect":
        item: dict[str, Any] = {"rect": [prim.x, prim.y, prim.w, prim.h]}
        if prim.fill:
            item["fill"] = True
        return item
    if prim.type == "line":
        return {"line": [prim.x, prim.y, prim.x2, prim.y2]}
    if prim.type == "circle":
        item = {"circle": [prim.x, prim.y, prim.r]}
        if prim.fill:
            item["fill"] = True
        return item
    if prim.type == "arc":
        return {"arc": [prim.x, prim.y, prim.r, prim.start, prim.sweep]}
    if prim.type == "polyline":
        return {"polyline": [list(p) for p in prim.points]}
    if prim.type == "text":
        return {"text": [prim.x, prim.y, prim.text, prim.size]}
    return prim.model_dump()


def device_to_raw(device: Device) -> dict[str, Any]:
    pins: list[dict[str, Any]] = []
    for pin in device.pins:
        rec: dict[str, Any] = {"id": pin.id, "x": pin.x, "y": pin.y, "side": pin.side}
        if pin.electrical and pin.electrical != "passive":
            rec["electrical"] = pin.electrical
        if pin.label:
            rec["label"] = pin.label
        pins.append(rec)
    panel = device.panel
    raw: dict[str, Any] = {
        "id": device.id,
        "name": device.name,
        "category": device.category,
        "ref_prefix": device.ref_prefix,
        "tags": list(device.tags),
        "schematic": {
            "width": device.schematic_width,
            "height": device.schematic_height,
            "pins": pins,
            "draw": [_primitive_to_draw(p) for p in device.primitives],
        },
        "panel": {
            "w": panel.width_mm,
            "h": panel.height_mm,
            "d": panel.depth_mm,
            "din": panel.din_rail,
            "in_panel": panel.in_panel,
            "mount": panel.mount,
            "dims": panel.dim_source,
        },
    }
    if panel.clip_offset_mm is not None:
        raw["panel"]["clip_offset_mm"] = float(panel.clip_offset_mm)
    if device.attributes:
        raw["schematic"]["attributes"] = [a.model_dump() for a in device.attributes]
    if device.footprint_primitives:
        raw["panel"]["draw"] = [_primitive_to_draw(p) for p in device.footprint_primitives]
    if device.footprint_attributes:
        raw["panel"]["attributes"] = [a.model_dump() for a in device.footprint_attributes]
    if device.block_kind:
        raw["block"] = device.block_kind
    if device.properties:
        raw["props"] = dict(device.properties)
    if device.ports:
        raw["ports"] = [p.model_dump() for p in device.ports]
    if device.standard and device.standard not in {"IEC", "NEMA/ANSI"}:
        raw["standard"] = device.standard
    return raw


def _library_namespace(library_id: str, device_id: str) -> str:
    suffix = f".{device_id}"
    if device_id and library_id.endswith(suffix) and len(library_id) > len(suffix):
        return library_id[: -len(suffix)]
    if "." in library_id:
        return library_id.split(".", 1)[0]
    return "local"


def sync_project_local_library(project: Any, catalog: Catalog) -> None:
    """Persist non-builtin library parts referenced by ``project`` into ``project.local_library``."""

    from panelcad.library.paths import is_builtin_path

    used_ids = sorted(
        {
            str(comp.library_id)
            for sheet in getattr(project, "sheets", []) or []
            for comp in getattr(sheet, "components", []) or []
            if getattr(comp, "library_id", None)
        }
    )
    existing = getattr(project, "local_library", None)
    existing_map = dict(existing) if isinstance(existing, dict) else {}
    embedded: dict[str, dict[str, Any]] = {}
    for lid in used_ids:
        device = catalog.devices.get(lid)
        if device is None:
            saved = existing_map.get(lid)
            if isinstance(saved, dict):
                embedded[lid] = dict(saved)
            continue
        if is_builtin_path(catalog.source_path(lid)):
            continue
        raw = device_to_raw(device)
        if device.panel.depth_from_generic and isinstance(raw.get("panel"), dict):
            raw["panel"]["depth_from_generic"] = True
        lib_name = _library_namespace(lid, device.id)
        if device.standard and normalize_standard(lib_name) != device.standard:
            raw["standard"] = device.standard
        embedded[lid] = raw
    project.local_library = embedded


def _copy_devices(devices: Any) -> dict[str, Any]:
    if isinstance(devices, _LazyCloneDict):
        return {lid: _fast_clone_device(device) for lid, device in devices._data.items()}
    return {lid: _fast_clone_device(device) for lid, device in devices.items()}


def _copy_io_modules(modules: Any) -> dict[str, Any]:
    if isinstance(modules, _LazyCloneDict):
        return {mid: _fast_clone_io_module(module) for mid, module in modules._data.items()}
    return {mid: _fast_clone_io_module(module) for mid, module in modules.items()}


def _replace_mapping(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Replace the contents of ``target`` without replacing the mapping object."""

    target.clear()
    target.update(source)


def install_project_local_library(project: Any, catalog: Catalog) -> None:
    """Register embedded project-local library devices into ``catalog`` when missing."""

    stored = getattr(project, "local_library", None)
    if not isinstance(stored, dict):
        return
    for lid, raw in stored.items():
        if not isinstance(raw, dict):
            continue
        key = str(lid)
        if key in catalog.devices:
            continue
        device_id = str(raw.get("id") or "").strip()
        if not device_id:
            continue
        lib_name = _library_namespace(key, device_id)
        device = _device_from_raw(lib_name, raw)
        panel_raw = raw.get("panel")
        if isinstance(panel_raw, dict) and panel_raw.get("depth_from_generic"):
            device.panel.depth_from_generic = True
        if device.library_id != key:
            device.library_id = key
        catalog.devices[key] = device


_CATALOG_CACHE = FingerprintCache(name="device-catalog")
_CATALOG_CACHE_MAX = 4


def _catalog_source_key(project_dir: Path | None) -> tuple:
    """Search path plus file mtimes. A saved library edit or a new overlay misses."""

    env = os.environ.get("PANELCAD_LIBRARY_PATH", "")
    root = "" if project_dir is None else os.path.realpath(project_dir)
    files: list[tuple[str, int, int]] = []
    for directory in library_search_paths(project_dir):
        try:
            folder = os.stat(directory)
        except OSError:
            files.append((str(directory), 0, 0))
            continue
        resolved_dir = os.path.realpath(directory)
        files.append((resolved_dir, int(folder.st_mtime_ns), 0))
        yaml_entries = []
        yml_entries = []
        with os.scandir(resolved_dir) as it:
            for entry in it:
                name = entry.name
                if name.endswith(".yaml"):
                    yaml_entries.append((name, entry))
                elif name.endswith(".yml"):
                    yml_entries.append((name, entry))
        yaml_entries.sort(key=lambda x: x[0])
        yml_entries.sort(key=lambda x: x[0])
        for name, entry in yaml_entries + yml_entries:
            try:
                stat = entry.stat()
            except OSError:
                files.append((os.path.join(str(directory), name), 0, 0))
            else:
                files.append((os.path.join(resolved_dir, name), int(stat.st_mtime_ns), int(stat.st_size)))
    return (env, root, tuple(files))


def _fast_clone_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {k: _fast_clone_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_fast_clone_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_fast_clone_value(v) for v in value)
    if isinstance(value, set):
        return {_fast_clone_value(v) for v in value}
    model_copy = getattr(value, "model_copy", None)
    if callable(model_copy):
        return model_copy(deep=True)
    import copy

    return copy.deepcopy(value)


def _fast_clone_primitive(prim: Any) -> Any:
    if isinstance(prim, Primitive):
        return prim.model_copy(update={"points": list(prim.points)} if prim.points else None)
    return _fast_clone_value(prim)


def _fast_clone_device(device: Any) -> Any:
    if not isinstance(device, Device):
        copy_fn = getattr(device, "model_copy", None)
        return copy_fn(deep=True) if copy_fn is not None else device
    return device.model_copy(
        update={
            "tags": list(device.tags),
            "pins": [p.model_copy() for p in device.pins],
            "primitives": [_fast_clone_primitive(p) for p in device.primitives],
            "attributes": [a.model_copy() for a in device.attributes],
            "ports": [p.model_copy() for p in device.ports],
            "panel": device.panel.model_copy(),
            "footprint_primitives": [_fast_clone_primitive(p) for p in device.footprint_primitives],
            "footprint_attributes": [a.model_copy() for a in device.footprint_attributes],
            "properties": {k: _fast_clone_value(v) for k, v in device.properties.items()} if device.properties else {},
        }
    )


def _fast_clone_io_module(mod: Any) -> Any:
    if not isinstance(mod, IoModule):
        return _fast_clone_value(mod)
    return IoModule(
        id=mod.id,
        catalog=mod.catalog,
        manufacturer=mod.manufacturer,
        platform=mod.platform,
        series=mod.series,
        library_id=mod.library_id,
        verified=mod.verified,
        message=mod.message,
        source=mod.source,
        point_type=mod.point_type,
        supply=mod.supply,
        address_style=mod.address_style,
        address_base=mod.address_base,
        io_type=mod.io_type,
        return_note=mod.return_note,
        points=[
            IoPoint(pin=p.pin, terminal=p.terminal, index=p.index, pair=p.pair, name=p.name)
            for p in mod.points
        ],
        groups=[IoGroup(common=g.common, points=list(g.points)) for g in mod.groups],
        power=[
            IoPower(pin=p.pin, terminal=p.terminal, role=p.role, point=p.point)
            for p in mod.power
        ],
        unwired=[
            IoPower(pin=p.pin, terminal=p.terminal, role=p.role, point=p.point)
            for p in mod.unwired
        ],
        terminal_order=[list(row) for row in mod.terminal_order],
        panel=_fast_clone_value(mod.panel) if mod.panel else {},
        accessories=[dict(acc) for acc in mod.accessories],
    )


def _detach_catalog(source: Catalog) -> Catalog:
    """A new device dict. Editing one session does not change the next."""

    shared_keys = getattr(source, "_shared_device_keys", None)
    if shared_keys is None:
        shared_keys = {}
        source._shared_device_keys = shared_keys
    copy = Catalog()
    copy._devices = _LazyDeviceDict(
        source.devices, _fast_clone_device, on_change=copy._bump_version
    )
    copy._devices._shared_keys = shared_keys
    copy._loaded_files_data = _TrackedList(source._loaded_files, copy._bump_version)
    copy._device_files_data = _TrackedDict(source._device_files, copy._bump_version)
    copy._ref_prefix_maps = _TrackedPrefixMap(source.ref_prefix_maps, copy._bump_version)
    copy._io_modules = _LazyDeviceDict(
        source.io_modules, _fast_clone_io_module, on_change=copy._bump_version
    )
    return copy


def default_catalog(project_dir: Path | None = None) -> Catalog:
    """Builtin symbol library, plus user, project, and PANELCAD_LIBRARY_PATH overlays.

    Parsed files stay cached while the search path and those mtimes stay put.
    Each call gets its own device dict.
    """

    key = _catalog_source_key(project_dir)
    found = _CATALOG_CACHE.get(key)
    if found is None:
        found = Catalog()
        found.load_defaults(project_dir)
        _CATALOG_CACHE[key] = found
        while len(_CATALOG_CACHE) > _CATALOG_CACHE_MAX:
            _CATALOG_CACHE.pop(next(iter(_CATALOG_CACHE)))
    return _detach_catalog(found)

Library = Catalog
