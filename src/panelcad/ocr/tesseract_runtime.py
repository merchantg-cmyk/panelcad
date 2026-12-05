"""Locate and configure the Tesseract OCR binary for ``panelcad.ocr`` and ``importer``.

Order: an explicit env override, the Tesseract 5 runtime shipped beside
this install, then PATH and the usual system folders. When the shipped
copy is selected, every pytesseract invocation gets ``--tessdata-dir``
pointing at that copy's tessdata so a system model cannot replace it.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

from panelcad.core.cache import FingerprintCache

# src/panelcad/ocr/this_file.py -> repository or install root.
_INSTALL_ROOT = Path(__file__).resolve().parents[3]
_RUNTIME_REL = Path("resources") / "ocr" / "tesseract"
_TESSDATA_FLAG = "--tessdata-dir"
_TESSERACT_NAMES = {"tesseract.exe", "tesseract"}

TESSERACT_MESSAGE = (
    "Scans need OCR or vision turned on. "
    "Tesseract OCR was not found. PanelCAD looks for the runtime shipped with the install, "
    "then for the tesseract command on PATH. "
    "Official source: https://github.com/tesseract-ocr/tesseract "
    "Downloads: https://tesseract-ocr.github.io/tessdoc/Downloads.html"
)
TESSDATA_MESSAGE = (
    "Tesseract language data eng.traineddata was not found. "
    "Install the English traineddata next to Tesseract's tessdata directory. "
    "Official source: https://github.com/tesseract-ocr/tessdata"
)


class TesseractMissing(RuntimeError):
    """The tesseract binary is not installed. The message names the official source."""


_pop_lock = threading.Lock()
_pop_depth = 0
_pop_saved = None
_active_tessdata: str | None = None


def install_root() -> Path:
    """Directory that contains ``resources/`` and ``src/`` for this install."""

    return _INSTALL_ROOT


def bundled_runtime_dir() -> Path | None:
    """App-relative Tesseract folder when ``tesseract.exe`` is there."""

    directory = install_root() / _RUNTIME_REL
    if (directory / "tesseract.exe").is_file():
        return directory
    return None


def bundled_executable() -> Path | None:
    directory = bundled_runtime_dir()
    if directory is None:
        return None
    executable = directory / "tesseract.exe"
    if executable.is_file():
        return executable
    return None


def bundled_tessdata_dir() -> Path | None:
    directory = bundled_runtime_dir()
    if directory is None:
        return None
    tessdata = directory / "tessdata"
    if tessdata.is_dir():
        return tessdata
    return None


def _env_override(key: str) -> str:
    value = str(os.environ.get(key) or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return value


_SYSTEM_TESSERACT_PATHS = (
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)


def _system_tesseract_candidates() -> list[str]:
    found: list[str] = []
    located = shutil.which("tesseract")
    if located:
        found.append(located)
    found.extend(_SYSTEM_TESSERACT_PATHS)
    return found


def _existing(path: str) -> str:
    candidate = Path(path)
    if path and candidate.is_file():
        return str(candidate)
    return ""


def _which_tesseract_cached() -> str:
    path_env = os.environ.get("PATH", "")
    dir_mtimes: list[tuple[str, int]] = []
    for entry in path_env.split(os.pathsep):
        if not entry:
            continue
        try:
            dir_mtimes.append((entry, int(os.stat(entry).st_mtime_ns)))
        except OSError:
            dir_mtimes.append((entry, 0))
    key = (path_env, tuple(dir_mtimes))
    if key in _WHICH_CACHE:
        cached = _WHICH_CACHE[key]
        if not cached or Path(cached).is_file():
            return cached
    located = shutil.which("tesseract") or ""
    if len(_WHICH_CACHE) >= 32:
        _WHICH_CACHE.clear()
    _WHICH_CACHE[key] = located
    return located


def find_tesseract() -> str:
    """Tesseract binary, or empty when none of the lookup steps finds a file."""

    if not _can_use_find_cache():
        return _find_tesseract_uncached()
    for key in ("TESSERACT_CMD", "PANELCAD_TESSERACT"):
        found = _existing(_env_override(key))
        if found:
            return found
    bundled = bundled_executable()
    if bundled is not None:
        return str(bundled)
    located = _existing(_which_tesseract_cached())
    if located:
        return located
    for candidate in _SYSTEM_TESSERACT_PATHS:
        found = _existing(candidate)
        if found:
            return found
    return ""


def _find_tesseract_uncached() -> str:
    for key in ("TESSERACT_CMD", "PANELCAD_TESSERACT"):
        found = _existing(_env_override(key))
        if found:
            return found
    bundled = bundled_executable()
    if bundled is not None:
        return str(bundled)
    for candidate in _system_tesseract_candidates():
        found = _existing(candidate)
        if found:
            return found
    return ""


_ORIG_SHUTIL_WHICH = shutil.which
_ORIG_PATH_IS_FILE = Path.is_file
_ORIG_PATH_IS_DIR = Path.is_dir
_ORIG_OS_ISFILE = os.path.isfile
_ORIG_OS_ISDIR = os.path.isdir
_ORIG_OS_EXISTS = os.path.exists
_ORIG_INSTALL_ROOT = install_root
_ORIG_BUNDLED_RUNTIME_DIR = bundled_runtime_dir
_ORIG_BUNDLED_EXECUTABLE = bundled_executable
_ORIG_EXISTING = _existing
_ORIG_SYSTEM_TESSERACT_CANDIDATES = _system_tesseract_candidates
_WHICH_CACHE = FingerprintCache(name="tesseract-which")


def _can_use_find_cache() -> bool:
    return (
        shutil.which is _ORIG_SHUTIL_WHICH
        and Path.is_file is _ORIG_PATH_IS_FILE
        and Path.is_dir is _ORIG_PATH_IS_DIR
        and os.path.isfile is _ORIG_OS_ISFILE
        and os.path.isdir is _ORIG_OS_ISDIR
        and os.path.exists is _ORIG_OS_EXISTS
        and install_root is _ORIG_INSTALL_ROOT
        and bundled_runtime_dir is _ORIG_BUNDLED_RUNTIME_DIR
        and bundled_executable is _ORIG_BUNDLED_EXECUTABLE
        and _existing is _ORIG_EXISTING
        and _system_tesseract_candidates is _ORIG_SYSTEM_TESSERACT_CANDIDATES
    )


def _same_path(left: str, right: Path) -> bool:
    return os.path.normcase(str(Path(left))) == os.path.normcase(str(right))


def command_with_tessdata(cmd: list[str], tessdata: str) -> list[str]:
    """Append ``--tessdata-dir`` as its own argv element.

    pytesseract splits the config string with ``shlex`` in non-POSIX mode on
    Windows, which keeps quote characters inside the path. A separate argv
    element keeps a user-profile path that contains spaces intact.
    """

    if _TESSDATA_FLAG in cmd:
        return list(cmd)
    return [*cmd, _TESSDATA_FLAG, tessdata]


def _is_tesseract_command(executable: object) -> bool:
    return Path(str(executable)).name.lower() in _TESSERACT_NAMES


def _popen_with_tessdata(cmd, *args, **kwargs):
    if (
        _active_tessdata
        and isinstance(cmd, (list, tuple))
        and cmd
        and _is_tesseract_command(cmd[0])
    ):
        cmd = command_with_tessdata(list(cmd), _active_tessdata)
    if _pop_saved is None:
        raise RuntimeError("tesseract subprocess hook is not installed")
    return _pop_saved(cmd, *args, **kwargs)


def _wrap_run(original, tessdata: str):
    def run_tesseract(*args, **kwargs):
        global _pop_depth, _pop_saved
        import subprocess

        with _pop_lock:
            if _pop_depth == 0:
                _pop_saved = subprocess.Popen
                subprocess.Popen = _popen_with_tessdata
            _pop_depth += 1
        try:
            return original(*args, **kwargs)
        finally:
            with _pop_lock:
                _pop_depth -= 1
                if _pop_depth == 0 and _pop_saved is not None:
                    subprocess.Popen = _pop_saved
                    _pop_saved = None

    run_tesseract.__panelcad_original__ = original  # type: ignore[attr-defined]
    run_tesseract.__panelcad_tessdata__ = tessdata  # type: ignore[attr-defined]
    return run_tesseract


def _activate(pytesseract, tessdata: Path) -> None:
    global _active_tessdata
    module = pytesseract.pytesseract
    current = module.run_tesseract
    original = getattr(current, "__panelcad_original__", current)
    text = str(tessdata)
    with _pop_lock:
        _active_tessdata = text
    module.run_tesseract = _wrap_run(original, text)


def _deactivate(pytesseract) -> None:
    global _active_tessdata
    module = pytesseract.pytesseract
    current = module.run_tesseract
    original = getattr(current, "__panelcad_original__", None)
    with _pop_lock:
        _active_tessdata = None
    if original is not None:
        module.run_tesseract = original


def _deactivate_if_loaded() -> None:
    import sys

    module = sys.modules.get("pytesseract")
    if module is not None:
        _deactivate(module)


def configure_tesseract() -> str:
    """Point pytesseract at :func:`find_tesseract`. Empty when nothing is installed."""

    path = find_tesseract()
    if not path:
        _deactivate_if_loaded()
        return ""
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = path
    bundled = bundled_executable()
    tessdata = bundled_tessdata_dir()
    if bundled is not None and tessdata is not None and _same_path(path, bundled):
        _activate(pytesseract, tessdata)
    else:
        _deactivate(pytesseract)
    return path


def reraise_tesseract(exc: BaseException) -> None:
    name = type(exc).__name__
    if name == "TesseractNotFoundError":
        raise TesseractMissing(TESSERACT_MESSAGE) from None
    if name == "TesseractError":
        raise TesseractMissing(TESSDATA_MESSAGE) from None
    text = str(exc).lower()
    if isinstance(exc, (FileNotFoundError, OSError)) and "tesseract" in text:
        raise TesseractMissing(TESSERACT_MESSAGE) from None


_reraise_tesseract = reraise_tesseract
