# PanelCAD Camera Check

Markerless photo-to-layout verification for industrial control panel backplates. Camera Check compares a physical backplate photo (before or after wiring) against a PanelCAD `panel_layout` sheet in true millimetres, producing a structured `panelcad.camera_check/1` JSON report and an annotated overlay PNG.

## Pipeline Overview

1. **Frame acquisition (`FrameSource`)** — Loads a still image (or future live/fixed camera stream) into a `Frame` containing the BGR image, SHA-256 digest, dimensions, and optional `LensProfile`.
2. **Optional lens undistortion (`LensProfile`)** — When a `panelcad.lens/1` profile is supplied, removes radial and tangential lens distortion before geometric registration.
3. **Markerless 4-corner registration** — Detects the four corner mounting holes (`TL`, `TR`, `BR`, `BL`) via ellipse snapping, with optional operator tap fallback (`hole` snap-then-tap or `plate_corner` direct tap), to compute a planar homography (`homography_mm_to_px`).
4. **Rectification & foreground comparison** — Warps the backplate plane to a rectified top-down view at `4.0 px/mm`, normalizes illumination via Lab flat-fielding, and scores each layout device's presence and placement offset (`dx_mm`, `dy_mm`, `offset_mm`).
5. **Outputs** — Writes a `panelcad.camera_check/1` JSON summary and a dark-slate annotated overlay PNG showing the verdict banner, backplate/rail/duct projection, device statuses, displacement arrows, and registration point provenance.

## CLI Usage

### Inspect the extracted layout specification

```bash
panelcad camera-check spec job.pcad.yaml --sheet layout --stage before --json
```

### Run a camera check against a photo

```bash
panelcad camera-check run job.pcad.yaml photo.jpg --sheet layout --stage before --out-dir out/
```

Common options:

- `--sheet`: Target `panel_layout` sheet ID (defaults to the active or first layout sheet).
- `--stage`: Build stage, `before` (aliases: `before_wiring`, `pre`, `rough_in`) or `after` (aliases: `after_wiring`, `post`, `wired`).
- `--lens`: Path to a `panelcad.lens/1` JSON calibration file.
- `--taps`: Path to a JSON file containing operator corner taps (see Tap Fallback Schema below).
- `--hole-inset`: Override corner mounting hole inset from plate edges in mm (default `21.46`).
- `--hole-dia`: Override corner mounting hole diameter in mm (default `19.05`).
- `--ok-max-mm`: Maximum position offset for `OK` status in mm (default `2.0`).
- `--warn-max-mm`: Maximum position offset for `WARN` status in mm (default `5.0`).
- `--out-dir` / `--out`: Output directory or path for the JSON summary and overlay PNG.
- `--json`: Print machine-readable JSON output to stdout.

### Exit Codes

| Code | Verdict / Condition |
| --- | --- |
| `0` | `PASS` or `WARN` |
| `1` | `FAIL` (one or more devices `FAIL` or `MISSING`) |
| `2` | `NOT_REGISTERED` or invalid inputs / arguments |

## Python Session API & JSONL Agent Ops

### Python (`SessionCameraCheckMixin`)

`Session` exposes Camera Check through `SessionCameraCheckMixin`:

```python
from panelcad import Session

s = Session.open("job.pcad.yaml")
spec = s.camera_check_spec(sheet_id="layout", stage="before")
reg = s.camera_check_register("photo.jpg", sheet_id="layout", lens_path="lens.json")
result = s.camera_check_run(
    "photo.jpg",
    sheet_id="layout",
    stage="before",
    lens_path="lens.json",
    taps_path="taps.json",
    out_dir="out",
)
```

- `camera_check_spec(...)` extracts true-mm plate dimensions, corner holes, rails, wire ducts, layout-ready devices, and excluded components from the `panel_layout` sheet.
- `camera_check_register(...)` runs lens undistortion (if provided) and 4-corner registration without full device comparison.
- `camera_check_run(...)` runs the full pipeline and writes the summary JSON and overlay PNG.

### JSONL Agent (`panelcad agent`)

Equivalent operations are available over `panelcad agent` stdin/stdout JSONL:

```json
{"id": 1, "op": "open", "path": "job.pcad.yaml"}
{"id": 2, "op": "camera_check_spec", "sheet_id": "layout", "stage": "before"}
{"id": 3, "op": "camera_check_run", "photo_path": "photo.jpg", "sheet_id": "layout", "stage": "before", "out_dir": "out"}
```

## Corner Hole Pattern

By default, Camera Check expects four circular mounting holes inset symmetrically from the backplate edges:

- **Default inset**: `21.46 mm` (`DEFAULT_HOLE_INSET_MM`) from each plate edge
- **Default diameter**: `19.05 mm` (`DEFAULT_HOLE_DIA_MM`, 3/4 in)

Expected corners are ordered `TL`, `TR`, `BR`, `BL` in true backplate mm (origin `(0, 0)` at top-left):

- `TL`: `(inset, inset)`
- `TR`: `(plate_width_mm - inset, inset)`
- `BR`: `(plate_width_mm - inset, plate_height_mm - inset)`
- `BL`: `(inset, plate_height_mm - inset)`

Use `--hole-inset` and `--hole-dia` (or the corresponding API parameters) when checking custom or non-standard subpanels.

## Tap Fallback Schema & Provenance

When automatic corner-hole detection cannot locate one or more holes (for example due to occlusion, shadows, or mounting bolts), supply a JSON array of manual taps for the affected corners:

```json
[
  {"corner": "TL", "kind": "hole", "x_px": 412.5, "y_px": 288.0},
  {"corner": "TR", "kind": "hole", "x_px": 3410.0, "y_px": 295.5},
  {"corner": "BR", "kind": "plate_corner", "x_px": 3488.0, "y_px": 2690.0},
  {"corner": "BL", "kind": "hole", "x_px": 398.0, "y_px": 2624.0}
]
```

- `corner`: One of `"TL"`, `"TR"`, `"BR"`, `"BL"`.
- `kind`:
  - `"hole"` — Tap near a corner mounting hole. Registration attempts local ellipse snapping first; if snapping passes rim-contrast and fit checks, it uses the snapped center (`source: "snapped"`). If snapping fails, it falls back to the tapped coordinates (`source: "tapped"`).
  - `"plate_corner"` — Direct tap on the outer corner of the backplate (`(0,0)`, `(W,0)`, `(W,H)`, or `(0,H)` in mm). Used directly without hole snapping (`source: "plate_corner_tap"`).

Each `RegPoint` records its provenance (`"snapped"`, `"tapped"`, `"plate_corner_tap"`, or `"failed"`). Registration summarizes overall quality and estimated plane uncertainty (`uncertainty_mm`):

- `"auto"`: All four corners resolved cleanly via `"snapped"` hole fits (lowest `uncertainty_mm`).
- `"manual"`: One or more corners relied on `"tapped"` or `"plate_corner_tap"` fallback, increasing `uncertainty_mm` accordingly.
- Failed registration yields `ok: false`, `verdict: "NOT_REGISTERED"`, and lists `failed_corners`.

## Lens Calibration Schema (`panelcad.lens/1`)

```json
{
  "schema": "panelcad.lens/1",
  "name": "shop-overhead-cam",
  "image_size": [4000, 3000],
  "K": [
    [3200.0, 0.0, 2000.0],
    [0.0, 3200.0, 1500.0],
    [0.0, 0.0, 1.0]
  ],
  "dist": [-0.18, 0.04, 0.0, 0.0, 0.0]
}
```

- `schema`: Must be `"panelcad.lens/1"`.
- `image_size`: `[width_px, height_px]` matching the calibration resolution.
- `K`: 3x3 pinhole intrinsic camera matrix.
- `dist`: OpenCV radial and tangential distortion coefficients (`[k1, k2, p1, p2, k3, ...]`).

**Why calibration matters:** Planar homography assumes straight lines in the 3D backplate plane map to straight lines in the image. Uncalibrated wide-angle or phone lenses introduce barrel or pincushion distortion that bows plate edges and shifts corner holes radially. Even if the four corner holes align exactly, residual distortion across the interior of the plate bends the mapping by several millimetres, degrading device offset accuracy.

## Position Tolerances & Statuses

Comparison runs on the rectified `4.0 px/mm` plane using Lab flat-field foreground delta (`DEFAULT_FG_DELTA = 24.0`), minimum presence evidence (`DEFAULT_PRESENT_EVIDENCE = 0.50`), and a `35.0 mm` search window:

| Status | Condition | Overlay Callout |
| --- | --- | --- |
| `OK` | Present and `offset_mm <= 2.0` (`ok_max_mm`) | Green outline + compact ref pill |
| `WARN` | Present and `2.0 < offset_mm <= 5.0` (`warn_max_mm`) | Amber fill/outline, dashed observed box, shift arrow |
| `FAIL` | Present and `offset_mm > 5.0` | Red fill/outline, dashed observed box, shift arrow |
| `MISSING` | Presence evidence below threshold | Magenta fill/outline + diagonal `X` |
| `UNRESOLVED_ALONG_ROW` | Foreground present, but periodic/packed row makes lateral offset ambiguous | Slate-grey fill/outline |

Overall verdict:

- `NOT_REGISTERED`: Homography could not be established.
- `FAIL`: Any device is `FAIL` or `MISSING`.
- `WARN`: No `FAIL` or `MISSING`, and at least one device is `WARN` or `UNRESOLVED_ALONG_ROW`.
- `PASS`: All checked devices are `OK`.

### Known Limitations

- **Packed identical rows (`UNRESOLVED_ALONG_ROW`)**: Closely spaced identical devices (such as terminal blocks or uniform relays on a DIN rail) create repeating foreground profiles that cannot be uniquely localized along the row axis without per-device identity cues.
- **Occluded corner holes**: Holes blocked by bolts, wires, or chassis flanges cannot be auto-snapped and require `--taps` (`hole` or `plate_corner` fallback).
- **Low-contrast devices**: Devices whose color and brightness closely match the bare galvanized or painted backplate may fall below the foreground delta threshold.
- **Wiring covering devices**: Heavy wire bundles or duct covers in the `after` stage can partially occlude device footprints and shift apparent centroids.
- **No OCR / nameplate check in PR A**: Camera Check verifies physical presence and 2D position against layout footprints; it does not read part numbers or device labels to detect swapped parts of identical size.

## Pluggable `FrameSource` Protocol

Acquisition is decoupled from registration and comparison through the `FrameSource` protocol, which yields `Frame` instances (`image_bgr`, `name`, `sha256`, `width_px`, `height_px`, `lens_profile`, `metadata`). Still image files use a file-backed `FrameSource` today; future fixed overhead, USB, or network cameras can implement the same protocol without modifying registration, comparison, or overlay rendering.
