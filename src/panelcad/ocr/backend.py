"""Which OCR backend the importer and reconstruct paths call."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

# Empty means "read PANELCAD_OCR_BACKEND, otherwise electrical".
_CHOICE: ContextVar[str] = ContextVar("panelcad_ocr_backend", default="")

_BUILTIN_ALIASES = {
    "tess": "tesseract",
    "panelcad": "electrical",
    "shop": "electrical",
}
_BUILTIN_NAMES = frozenset({"tesseract", "electrical"})
_CUSTOM_ALIASES: dict[str, str] = {}
_REGISTRY: dict[str, Callable[[], Any]] = {}
_ENGINE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


def _all_names() -> set[str]:
    return set(_BUILTIN_NAMES) | set(_REGISTRY)


def _resolve_alias(name: str) -> str:
    if name in _BUILTIN_ALIASES:
        return _BUILTIN_ALIASES[name]
    return _CUSTOM_ALIASES.get(name, name)


def register_ocr_engine(
    name: str,
    factory: Callable[[], Any],
    *,
    aliases: Iterable[str] = (),
    overwrite: bool = False,
) -> str:
    """Register a custom ``OcrEngine`` factory selectable by name or env var.

    Built-in engines (``electrical`` and ``tesseract``) cannot be overridden.
    Raises ``ValueError`` for invalid names, colliding aliases, or duplicate
    custom names when ``overwrite`` is ``False``.
    """

    key = str(name or "").strip().lower()
    if not key or not _ENGINE_NAME_RE.match(key):
        raise ValueError(
            f"OCR engine name must match {_ENGINE_NAME_RE.pattern!r}. Got {name!r}."
        )
    if key in _BUILTIN_NAMES or key in _BUILTIN_ALIASES:
        raise ValueError(f"Cannot override built-in OCR engine {key!r}.")
    if not callable(factory):
        raise TypeError(f"OCR engine factory for {key!r} must be callable.")
    if key in _REGISTRY and not overwrite:
        raise ValueError(f"OCR engine {key!r} is already registered.")
    normalized_aliases: list[str] = []
    for raw in aliases:
        alias = str(raw or "").strip().lower()
        if not alias:
            continue
        if not _ENGINE_NAME_RE.match(alias):
            raise ValueError(
                f"OCR engine alias must match {_ENGINE_NAME_RE.pattern!r}. Got {raw!r}."
            )
        if alias in _BUILTIN_NAMES or alias in _BUILTIN_ALIASES:
            raise ValueError(f"Cannot override built-in OCR alias {alias!r}.")
        if alias in _REGISTRY and alias != key:
            raise ValueError(f"OCR alias {alias!r} collides with registered engine {alias!r}.")
        existing_owner = _CUSTOM_ALIASES.get(alias)
        if existing_owner is not None and existing_owner != key and not overwrite:
            raise ValueError(f"OCR alias {alias!r} is already registered for {existing_owner!r}.")
        normalized_aliases.append(alias)
    if overwrite and key in _REGISTRY:
        for alias, owner in list(_CUSTOM_ALIASES.items()):
            if owner == key:
                _CUSTOM_ALIASES.pop(alias, None)
    _REGISTRY[key] = factory
    for alias in normalized_aliases:
        _CUSTOM_ALIASES[alias] = key
    return key


def unregister_ocr_engine(name: str) -> bool:
    """Remove a previously registered custom OCR engine and its aliases.

    Raises ``ValueError`` for built-in engines. Returns ``False`` if *name*
    was not registered.
    """

    key = str(name or "").strip().lower()
    if key in _BUILTIN_NAMES:
        raise ValueError(f"Cannot unregister built-in OCR engine {key!r}.")
    if key not in _REGISTRY:
        return False
    _REGISTRY.pop(key, None)
    for alias, owner in list(_CUSTOM_ALIASES.items()):
        if owner == key:
            _CUSTOM_ALIASES.pop(alias, None)
    return True


def registered_ocr_engines() -> tuple[str, ...]:
    """All selectable OCR engine names (built-in and registered custom)."""

    return tuple(sorted(_all_names()))


def get_registered_factory(name: str) -> Callable[[], Any] | None:
    """Return the factory for a registered custom engine name or alias, else ``None``."""

    key = _resolve_alias(str(name or "").strip().lower())
    return _REGISTRY.get(key)


def normalize_backend(name: str | None) -> str | None:
    """Normalize a backend name, or ``None`` when the caller did not choose.

    None leaves the environment variable in charge. An unknown name is an
    error so a typo does not silently change a shop import.
    """

    if name is None:
        return None
    text = str(name).strip().lower()
    if not text:
        return None
    text = _resolve_alias(text)
    valid = _all_names()
    if text not in valid:
        choices = ", ".join(repr(item) for item in sorted(valid))
        raise ValueError(
            f"OCR backend must be 'tesseract', 'electrical', or a registered engine ({choices}). Got {name!r}."
        )
    return text


def active_backend() -> str:
    """The backend for this call. The context choice wins over the environment."""

    chosen = _CHOICE.get().strip().lower()
    if not chosen:
        chosen = os.environ.get("PANELCAD_OCR_BACKEND", "").strip().lower()
    chosen = _resolve_alias(chosen)
    if chosen in _all_names():
        return chosen
    return "electrical"


def use_backend(name: str | None) -> Token[str]:
    """Pin the backend until ``reset_backend``. None clears the pin."""

    normalized = normalize_backend(name)
    return _CHOICE.set(normalized or "")


def reset_backend(token: Token[str]) -> None:
    _CHOICE.reset(token)


def choice_is_explicit() -> bool:
    """True when this call or the environment named a backend."""

    if _CHOICE.get().strip():
        return True
    return bool(os.environ.get("PANELCAD_OCR_BACKEND", "").strip())


def page_engine_ready() -> bool:
    """True when the shipped weights and ONNX Runtime can load."""

    from panelcad.ocr.ppocr import available
    from panelcad.ocr.weights import weights_ready

    return weights_ready() and available()


def tesseract_required() -> bool:
    """True only for an explicit tesseract choice, or a failed electrical load.

    The default is electrical. Tesseract is the fallback when that engine
    cannot load and a tesseract binary is already on the machine. A missing
    binary does not make the scan ask for one.
    """

    current = active_backend()
    if current in _REGISTRY:
        return False
    if current == "tesseract":
        return True
    if choice_is_explicit():
        return False
    if page_engine_ready():
        return False
    from panelcad.ocr.tesseract_runtime import find_tesseract

    return bool(find_tesseract())


@contextmanager
def ocr_scope(name: str | None) -> Iterator[str]:
    """Use ``name`` for the block. None keeps the current environment choice."""

    if normalize_backend(name) is None:
        yield active_backend()
        return
    token = use_backend(name)
    try:
        yield active_backend()
    finally:
        reset_backend(token)
