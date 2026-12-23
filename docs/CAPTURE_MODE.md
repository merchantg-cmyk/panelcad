# Capture Mode and OCR Engine Registration Hook

Capture mode consolidates PanelCAD's print import, panel photo reconstruction, photo feedback overlay, and camera check flows into one guided workspace:

1. **Choose Source**: print PDF/image (`Import Print…`) or panel photos (`From Photos…` / `Photos → Drawings…`).
2. **Run Extraction**: delegates to `panelcad.importer.pipeline.ImportJob` or the `panelcad.reconstruct` package.
3. **Review & Verify**: shows the source page or photo beside the rebuilt drawing, lists unconfirmed and `needs-info` items, and integrates with the existing `ImportReviewPanel` (`Accept`, `Fix`, `Reject`, From-To edits, leftover questions).
4. **Rebuild**: regenerates an editable PanelCAD project.

Additional entry points inside Capture mode:

- **Photo Overlay…** — opens the Cabinet Photo Feedback Overlay (`PhotoFeedbackDialog`).
- **Camera Check…** — runs `Session.camera_check_run(sheet_id, photo)` on a selected `panel_layout` sheet.

---

## OCR Engine Registration Hook

PanelCAD ships two built-in OCR backends:

- `electrical` (default) — local PP-OCR ONNX print reader plus electrical glyph matcher (`panelcad.ocr.electrical.ElectricalOcr`).
- `tesseract` — external Tesseract binary wrapper (`panelcad.ocr.tesseract_engine.TesseractOcr`).

To plug in a custom OCR engine without modifying PanelCAD's importer or dispatch code, register a factory implementing the `OcrEngine` protocol.

### Public API

Exported from both `panelcad.ocr.backend` and `panelcad.ocr.dispatch`:

- `register_ocr_engine(name: str, factory: Callable[[], OcrEngine], *, aliases: Iterable[str] = (), overwrite: bool = False) -> str`
  - Registers a zero-argument callable returning an `OcrEngine` instance.
  - `name` and aliases must match `^[a-z][a-z0-9_-]*$` (lowercased and stripped).
  - Built-in engines (`electrical`, `tesseract`) and built-in aliases (`tess`, `panelcad`, `shop`) cannot be overridden (`ValueError`).
  - Re-registering an existing custom name raises `ValueError` unless `overwrite=True`.
  - Returns the normalized engine name.
- `unregister_ocr_engine(name: str) -> bool`
  - Removes a custom engine and its aliases. Raises `ValueError` for built-in names; returns `False` if not registered.
- `registered_ocr_engines() -> tuple[str, ...]`
  - Returns the sorted tuple of all selectable names (built-in plus registered custom engines).
- `get_registered_factory(name: str) -> Callable[[], OcrEngine] | None` (in `panelcad.ocr.backend`)
  - Returns the registered factory for a custom name or alias, or `None`.

Selection and scoping API (unchanged semantics, now aware of registered custom engines):

- Environment variable: `PANELCAD_OCR_BACKEND=<name>`
- `panelcad.ocr.backend.active_backend() -> str`
- `panelcad.ocr.backend.normalize_backend(name: str | None) -> str | None`
- `panelcad.ocr.backend.use_backend(name: str | None) -> Token[str]`
- `panelcad.ocr.backend.reset_backend(token: Token[str]) -> None`
- `panelcad.ocr.backend.ocr_scope(name: str | None)` (context manager)
- `panelcad.ocr.dispatch.get_engine(name: str | None = None) -> OcrEngine`
- `panelcad.ocr.dispatch.image_to_data(image, output_type=None, config="", **kwargs)`
- `panelcad.ocr.dispatch.image_to_string(image, config="", **kwargs)`

When a custom registered engine is active:

- `tesseract_required()` returns `False`.
- `image_to_data()` calls `engine.recognize(arr, psm=psm, whitelist=whitelist, rotations=rotations)` and converts returned `OcrSpan` items into Tesseract's `DICT` format (`conf` scaled from `0.0–1.0` to `0.0–100.0`).
- `image_to_string()` joins span texts using the same `psm` rules (`8`/`10` joined directly, `7`/`13` space-joined, otherwise newline-joined).
- Built-in `electrical` and `tesseract` behavior is completely unchanged.

### Protocol Contract (`panelcad.ocr.types`)

```python
@dataclass(frozen=True)
class OcrSpan:
    text: str
    left: int
    top: int
    width: int
    height: int
    confidence: float  # 0.0 to 1.0
    rotation: int = 0  # 0, 90, 180, or 270 clockwise
    source: str = ""

class OcrEngine(Protocol):
    name: str
    def available(self) -> bool: ...
    def recognize(
        self,
        image: np.ndarray,
        *,
        psm: int = 6,
        whitelist: str | None = None,
        rotations: tuple[int, ...] = (0,),
    ) -> list[OcrSpan]: ...
```

### Example

```python
import numpy as np
from panelcad.ocr.backend import ocr_scope
from panelcad.ocr.dispatch import (
    image_to_data,
    image_to_string,
    register_ocr_engine,
    unregister_ocr_engine,
)
from panelcad.ocr.types import OcrSpan


class MyPartnerOcr:
    name = "partner_ocr"

    def available(self) -> bool:
        return True

    def recognize(
        self,
        image: np.ndarray,
        *,
        psm: int = 6,
        whitelist: str | None = None,
        rotations: tuple[int, ...] = (0,),
    ) -> list[OcrSpan]:
        return [
            OcrSpan(
                text="K1",
                left=10,
                top=12,
                width=24,
                height=14,
                confidence=0.95,
                rotation=0,
                source=self.name,
            )
        ]


register_ocr_engine("partner_ocr", MyPartnerOcr, aliases=("partner",))

with ocr_scope("partner_ocr"):
    data = image_to_data(img, config="--psm 7")
    text = image_to_string(img, config="--psm 8")

# Or via environment variable:
#   PANELCAD_OCR_BACKEND=partner_ocr

unregister_ocr_engine("partner_ocr")
```

### Layering Rules

Custom OCR modules placed under `src/panelcad/ocr/` **must not** import `panelcad.importer`, `panelcad.api`, or `panelcad.gui`. This is enforced by `tests/test_layering.py`.
