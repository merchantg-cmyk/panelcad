"""Workspace mode state (Build, Capture, Troubleshoot). Pure Python, no Qt imports."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class WorkspaceMode(str, Enum):
    """First-class PanelCAD workspace modes."""

    BUILD = "build"
    CAPTURE = "capture"
    TROUBLESHOOT = "troubleshoot"


DEFAULT_MODE = WorkspaceMode.BUILD


@dataclass(frozen=True)
class ModeSpec:
    """Display and behavior metadata for one workspace mode."""

    mode: WorkspaceMode
    label: str
    shortcut: str
    summary: str
    read_only: bool = False


MODE_SPECS: dict[WorkspaceMode, ModeSpec] = {
    WorkspaceMode.BUILD: ModeSpec(
        mode=WorkspaceMode.BUILD,
        label="Build",
        shortcut="Ctrl+Alt+1",
        summary="Author schematics, panel layouts, wire numbers, BOMs, terminal strips, and print packages.",
        read_only=False,
    ),
    WorkspaceMode.CAPTURE: ModeSpec(
        mode=WorkspaceMode.CAPTURE,
        label="Capture",
        shortcut="Ctrl+Alt+2",
        summary="Import prints or panel photos, verify extracted items, and rebuild an editable project.",
        read_only=False,
    ),
    WorkspaceMode.TROUBLESHOOT: ModeSpec(
        mode=WorkspaceMode.TROUBLESHOOT,
        label="Troubleshoot",
        shortcut="Ctrl+Alt+3",
        summary="Trace connected nets across sheets, search tags/wires/PLC I/O, and walk fault checks read-only.",
        read_only=True,
    ),
}

MODE_ORDER: tuple[WorkspaceMode, ...] = (
    WorkspaceMode.BUILD,
    WorkspaceMode.CAPTURE,
    WorkspaceMode.TROUBLESHOOT,
)


def normalize_mode(value: WorkspaceMode | str) -> WorkspaceMode:
    """Return the canonical ``WorkspaceMode`` for a mode enum or string name."""

    if isinstance(value, WorkspaceMode):
        return value
    raw = str(value or "").strip().lower()
    for member in WorkspaceMode:
        if raw == member.value:
            return member
    raise ValueError(
        f"Unknown workspace mode {value!r}. Expected one of: "
        + ", ".join(member.value for member in MODE_ORDER)
    )


ModeListener = Callable[[WorkspaceMode, WorkspaceMode], None]


class ModeController:
    """Holds the active workspace mode and notifies subscribers on change."""

    def __init__(self, initial: WorkspaceMode | str = DEFAULT_MODE) -> None:
        self._mode: WorkspaceMode = normalize_mode(initial)
        self._listeners: list[ModeListener] = []

    @property
    def mode(self) -> WorkspaceMode:
        return self._mode

    @property
    def spec(self) -> ModeSpec:
        return MODE_SPECS[self._mode]

    @property
    def is_read_only(self) -> bool:
        return self.spec.read_only

    def set_mode(self, value: WorkspaceMode | str) -> bool:
        """Switch to *value*. Returns ``True`` when the active mode changed."""

        target = normalize_mode(value)
        if target is self._mode:
            return False
        previous = self._mode
        self._mode = target
        for listener in list(self._listeners):
            listener(previous, target)
        return True

    def subscribe(self, listener: ModeListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: ModeListener) -> None:
        self._listeners = [cb for cb in self._listeners if cb is not listener]
