"""Shop quote built from the drawing.

Prices come only from a price list the user imports, fields the user stored on
a library part, or amounts typed into the quote. Labor minutes and shop rates
ship as example defaults the shop is expected to edit. They are not industry
standards. A quote is written to a file. Nothing is sent.
"""

from __future__ import annotations

import importlib

__all__ = [
    "build_quote",
    "drawing_counts",
    "example_labor_table",
    "set_cutout_counter",
]

_LAZY_EXPORTS = {
    "build_quote": ("panelcad.quote.build", "build_quote"),
    "drawing_counts": ("panelcad.quote.labor", "drawing_counts"),
    "example_labor_table": ("panelcad.quote.labor", "example_labor_table"),
    "set_cutout_counter": ("panelcad.quote.labor", "set_cutout_counter"),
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
