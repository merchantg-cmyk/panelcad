from __future__ import annotations

import importlib

__all__ = ["Catalog", "CatalogPart", "PartsCatalog", "default_catalog", "default_parts_catalog"]

_LAZY_EXPORTS = {
    "Catalog": ("panelcad.library.catalog", "Catalog"),
    "default_catalog": ("panelcad.library.catalog", "default_catalog"),
    "CatalogPart": ("panelcad.library.parts", "CatalogPart"),
    "PartsCatalog": ("panelcad.library.parts", "PartsCatalog"),
    "default_parts_catalog": ("panelcad.library.parts", "default_parts_catalog"),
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
