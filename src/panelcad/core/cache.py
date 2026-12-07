"""Process caches keyed by a content fingerprint.

``memo`` and ``FingerprintCache`` register with ``clear_all_caches``.
Pass a fingerprint of the inputs, not ``id()`` of a live object.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterator
from functools import wraps
from typing import Generic, TypeVar

_T = TypeVar("_T")


class FingerprintCache(Generic[_T]):
    """Map from a content fingerprint to a value. Registered for ``clear_all_caches``."""

    def __init__(self, *, name: str, maxsize: int | None = None) -> None:
        self.name = name
        self.maxsize = maxsize
        self._data: dict[Hashable, _T] = {}
        self._order: list[Hashable] = []
        _REGISTRY.append(self)

    def get(self, fingerprint: Hashable, default: _T | None = None) -> _T | None:
        return self._data.get(fingerprint, default)

    def __contains__(self, fingerprint: object) -> bool:
        return fingerprint in self._data

    def __getitem__(self, fingerprint: Hashable) -> _T:
        return self._data[fingerprint]

    def __setitem__(self, fingerprint: Hashable, value: _T) -> None:
        if fingerprint not in self._data:
            self._order.append(fingerprint)
        self._data[fingerprint] = value
        self._trim()

    def pop(self, fingerprint: Hashable, *default: _T) -> _T:
        if fingerprint in self._data:
            try:
                self._order.remove(fingerprint)
            except ValueError:
                pass
            return self._data.pop(fingerprint)
        if default:
            return default[0]
        raise KeyError(fingerprint)

    def clear(self) -> None:
        self._data.clear()
        self._order.clear()

    def __len__(self) -> int:
        return len(self._data)

    def __iter__(self) -> Iterator[Hashable]:
        return iter(self._data)

    def _trim(self) -> None:
        if self.maxsize is None:
            return
        while len(self._data) > self.maxsize and self._order:
            self._data.pop(self._order.pop(0), None)


_REGISTRY: list[FingerprintCache[object]] = []


def clear_all_caches() -> None:
    """Drop every cache built by this module."""

    for cache in tuple(_REGISTRY):
        cache.clear()


def registered_caches() -> tuple[FingerprintCache[object], ...]:
    return tuple(_REGISTRY)


def memo(
    maxsize: int | None = 128, *, name: str | None = None
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Cache a pure function. The arguments are the content fingerprint."""

    def decorate(fn: Callable[..., _T]) -> Callable[..., _T]:
        cache: FingerprintCache[_T] = FingerprintCache(name=name or fn.__qualname__, maxsize=maxsize)

        @wraps(fn)
        def wrapper(*args: Hashable, **kwargs: Hashable) -> _T:
            key = (args, tuple(sorted(kwargs.items())))
            if key in cache:
                return cache[key]
            value = fn(*args, **kwargs)
            cache[key] = value
            return value

        return wrapper

    return decorate
