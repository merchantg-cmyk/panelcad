"""Library YAML reader. Uses the libyaml C loader when PyYAML has it.

The parts library is read on every start. The pure-Python ``SafeLoader``
spent about 2 s on the shop PC parsing it; ``CSafeLoader`` builds the same
plain data (dicts, lists, str, int, float, bool, None, dates) in a fraction
of that. Both are safe loaders, so no tags beyond the YAML core schema.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from panelcad.core.cache import FingerprintCache

try:
    _Loader: Any = yaml.CSafeLoader
except AttributeError:  # PyYAML built without libyaml
    _Loader = yaml.SafeLoader


def safe_load(text: str) -> Any:
    """Parse ``text`` like ``yaml.safe_load``.

    If libyaml rejects a user file that the pure-Python loader accepts, the
    pure-Python result is used, so a speed-up never turns into an open error.
    """

    if _Loader is yaml.SafeLoader:
        return yaml.safe_load(text)
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError:
        return yaml.safe_load(text)


def loader_name() -> str:
    return _Loader.__name__


_FILE_CACHE = FingerprintCache(name="yaml-file")
_FILE_CACHE_MAX = 128


def _clone_plain(value: Any) -> Any:
    """Deep-copy plain YAML container trees so callers cannot mutate cached dicts/lists."""

    t = type(value)
    if t is dict:
        return {k: _clone_plain(v) for k, v in value.items()}
    if t is list:
        return [_clone_plain(v) for v in value]
    if t is set:
        return {_clone_plain(v) for v in value}
    return value


def load_file_cached(path: Path | str) -> Any:
    """Parse ``path`` via ``safe_load`` and cache in-memory by realpath, mtime, and size."""

    p = Path(path)
    st = p.stat()
    key = (
        os.path.realpath(p),
        int(st.st_mtime_ns),
        int(st.st_size),
        id(_Loader),
        id(safe_load),
    )
    if key in _FILE_CACHE:
        return _clone_plain(_FILE_CACHE[key])
    data = safe_load(p.read_text(encoding="utf-8"))
    _FILE_CACHE[key] = data
    while len(_FILE_CACHE) > _FILE_CACHE_MAX:
        _FILE_CACHE.pop(next(iter(_FILE_CACHE)))
    return _clone_plain(data)


def invalidate_file_cache(path: Path | str | None = None) -> None:
    """Drop cached entries for ``path`` (or all entries when ``path`` is None)."""

    if path is None:
        _FILE_CACHE.clear()
        return
    target = os.path.realpath(path)
    for key in [k for k in _FILE_CACHE if k[0] == target]:
        _FILE_CACHE.pop(key, None)


def clear_file_cache() -> None:
    _FILE_CACHE.clear()
