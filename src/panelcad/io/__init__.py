from __future__ import annotations

import importlib

__all__ = [
    "dump_project",
    "load_project",
    "save_project",
    "read_bom_csv",
    "write_bom_csv",
    "export_package",
    "import_any",
    "sniff",
]

_LAZY_EXPORTS = {
    "dump_project": ("panelcad.io.yaml_format", "dump_project"),
    "load_project": ("panelcad.io.yaml_format", "load_project"),
    "save_project": ("panelcad.io.yaml_format", "save_project"),
    "read_bom_csv": ("panelcad.io.bom", "read_bom_csv"),
    "write_bom_csv": ("panelcad.io.bom", "write_bom_csv"),
    "export_package": ("panelcad.io.exchange", "export_package"),
    "import_any": ("panelcad.io.exchange", "import_any"),
    "sniff": ("panelcad.io.exchange", "sniff"),
}


def __getattr__(name: str):
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    mod = importlib.import_module(mod_name)
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
