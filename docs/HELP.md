# PanelCAD User Guide

PanelCAD is an industrial control panel CAD and troubleshooting digital twin organized around three workspace modes: **Build**, **Capture**, and **Troubleshoot**.

Switch modes at any time using the segmented bar under the menu bar, **View -> Mode**, or keyboard shortcuts:

- `Ctrl+Alt+1` — **Build** mode
- `Ctrl+Alt+2` — **Capture** mode
- `Ctrl+Alt+3` — **Troubleshoot** mode

Switching modes preserves the open project, active sheet, current selection, and undo/redo history.

---

## Start Page & Example Panels Gallery

The Start Page groups actions by mode (**Build**, **Capture**, **Troubleshoot**) and provides an **Example Panels** gallery with one-click open:

1. **DOL Motor Starter (480V / 120V)** — `examples/panels/01_dol_motor_starter.pcad.yaml`
2. **VFD + PLC Conveyor Panel (480V / 24VDC)** — `examples/panels/02_vfd_plc_conveyor_panel.pcad.yaml`
3. **Dual Booster Pump Panel (480V / 120V / 24VDC)** — `examples/panels/03_booster_pump_control_panel.pcad.yaml`

Clicking **Open example** copies the shipped `.pcad.yaml` into your user examples folder and opens the copy. The shipped file is never modified.

---

## Build Mode

Author schematics, panel layouts, door layouts, wire numbers, terminal strips, BOMs, and print packages.

The **Build workflow** toolbar exposes the fast path:

- **Circuit Builder** — insert a motor or control circuit.
- **Auto Wire Numbers** — assign wire numbers across all schematic sheets.
- **Build Layout** — pack layout-ready devices onto DIN rails and backplates with slotted wire ducts.
- **BOM** — inspect and export grouped or per-reference bills of materials.
- **Wire List / From-To** — export the From-To wire schedule.
- **Terminal Strips** — manage strip terminals, accessories, and jumpers.
- **Print Package** — export a single PDF covering cover sheet, index, drawings, BOM, wire list, terminal strips, and checks.

---

## Capture Mode

Turn existing prints or panel photos into an editable PanelCAD project:

1. **Source** — import a print PDF/image (**Import Print…**) or panel photos (**From Photos…**, **Photos -> Drawings…**).
2. **Extract** — run OCR using the local electrical OCR backend (`PANELCAD_OCR_MODELS`) or Tesseract.
3. **Review** — inspect source crops beside the rebuilt sheet in the **Print review** dock (`Accept`, `Fix`, `Reject`, From-To schedule, leftover questions).
4. **Rebuild** — rebuild an editable project.

See [CAPTURE_MODE.md](CAPTURE_MODE.md) for OCR backend details.

---

## Photo Overlay & Camera Check

- **Photo Overlay** (`Capture -> Photo Overlay…`): inspect cabinet photos overlaid with expected devices and missing/needs-info badges. Click any box or badge to jump to that device or resolve missing information inline.
- **Camera Check** (`Capture -> Camera Check…` or `panelcad camera-check run`): verify a physical backplate photo against a `panel_layout` sheet in true millimetres. Uses 4-corner mounting hole detection (with optional manual tap fallback) and outputs an annotated overlay PNG plus a `panelcad.camera_check/1` JSON summary (`PASS`, `WARN`, `FAIL`, or `NOT_REGISTERED`).

See [CAMERA_CHECK.md](CAMERA_CHECK.md) for corner-hole specifications and tap schemas.

---

## Troubleshoot Mode & Altered-Reality Focus Views

Troubleshoot mode is **read-only**. A `READ-ONLY` badge appears on the mode bar, mutating actions are disabled, and clicking any wire, net, terminal, PLC I/O point, or device traces its real electrical connectivity across sheets.

### Safety First

> Qualified persons only. Follow site lockout/tagout (LOTO) before any work, and prove zero energy before a `DE-ENERGIZED` check. `LIVE` checks are energized work — follow NFPA 70E and site arc-flash PPE requirements. Verify all readings against the actual panel; drawing values may be out of date.

### Focus Mode Selector

Choose how strongly non-focused items fade on schematics and panel layouts:

| Mode | Behavior |
| --- | --- |
| **Normal** | Default rendering with trace outline markers and full contrast everywhere. |
| **Dim Others** | Fades non-focused wires and devices to low-contrast ghost opacity while keeping context faintly visible and highlighting the traced path in crisp high-contrast cyan. |
| **Isolate Circuit** | Hides non-focused content almost completely while keeping the sheet frame and title block crisp. |
| **Fault Path** | Dims non-focused content, highlights the traced path, highlights suspect devices and wires from the selected fault scenario in crimson, and places a non-overlapping fault callout banner. |

### Circuit Logic & What Went Wrong

Inside the **Troubleshoot Inspector** side panel, the **Circuit Logic & What Went Wrong** section displays:

- **Normal circuit logic** — control path, power path, and stated supply voltage (shows `?` when the drawing does not state a value).
- **Likely fault cause** — narrowed fault window and top ranked causes for the selected symptom.
- **Meter test points & expected readings** — ordered `DE-ENERGIZED` and `LIVE` steps with device/terminal/wire, meter lead placement, and expected reading (`?` when unknown, never guessed).

Click any checklist step to focus that device and wire on the sheet. Click **Open full guided walk** to open the full `TroubleshootDock` with OK / Wrong / Skipped marking, sidecar logging, CSV/PDF export, and optional user-configured AI explanation.

### Headless Focus View CLI

Render altered-reality focus views as PNGs directly from the CLI (schematic, panel layout, or registered panel photo):

```bash
python -m panelcad.cli.main focus-view examples/panels/01_dol_motor_starter.pcad.yaml \
  --wire 104 --fault motor_wont_start --mode fault_path --sheet control \
  --out focus_wire.png --json
```

See [CLI.md](CLI.md) for all flags, JSON schemas, and photo-overlay examples.

---

## Digital-Twin JSON Manifests

Export a plain, documented JSON file (`panelcad-digital-twin`, schema `1.0`) containing devices with verified part numbers and panel positions, terminals, From-To wires with voltage (`?` when unstated), and fault checklists:

```bash
python -m panelcad.cli.main twin-manifest examples/panels/01_dol_motor_starter.pcad.yaml \
  --out dol.twin.json --json
```

External tools and connectors may read this file directly without importing PanelCAD.
