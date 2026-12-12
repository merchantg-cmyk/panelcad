"""Image acquisition sources for Camera Check."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np

from panelcad.camera_check.models import Frame, LensProfile


class FrameSource(Protocol):
    """Protocol for camera or still-image frame providers."""

    def acquire(self) -> Frame:
        """Acquire and return a single Frame."""
        ...


class StillImageSource:
    """Load a still BGR image from disk with SHA-256 provenance."""

    def __init__(
        self,
        path: Path | str,
        *,
        lens_profile: LensProfile | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.path = Path(path)
        self.lens_profile = lens_profile
        self.metadata = dict(metadata) if metadata is not None else {}

    def acquire(self) -> Frame:
        """Read, hash, and decode the image file into a Frame."""

        if not self.path.is_file():
            raise FileNotFoundError(f"still image not found: {self.path}")
        raw = self.path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        buf = np.frombuffer(raw, np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            raise ValueError(f"failed to decode image: {self.path.name}")
        return Frame(
            image_bgr=img,
            name=self.path.name,
            sha256=digest,
            width_px=int(img.shape[1]),
            height_px=int(img.shape[0]),
            lens_profile=self.lens_profile,
            metadata=dict(self.metadata),
        )
