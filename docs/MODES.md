# PanelCAD Workspace Modes

PanelCAD organizes its authoring, import, and diagnostics tools into three first-class workspace modes behind a single mode switcher. Switching modes preserves the open project, active sheet, current selection, and undo/redo history.

## Switching Modes

- **Mode switcher toolbar** (`modeSwitcher`): segmented **Build** (`modeBuild`), **Capture** (`modeCapture`), and **Troubleshoot** (`modeTroubleshoot`) buttons directly under the menu bar.
- **View menu**: **View → Mode → Build mode / Capture mode / Troubleshoot mode**.
- **Keyboard shortcuts**:
  - `Ctrl+Alt+1` — **Build** mode
  - `Ctrl+Alt+2` — **Capture** mode
  - `Ctrl+Alt+3` — **Troubleshoot** mode
- **Start Page**: groups project entry cards under **Build**, **Capture**, and **Troubleshoot** (`startModeBuild`, `startModeCapture`, `startModeTroubleshoot`).

The default mode is **Build**, so existing workflows stay unchanged until you switch. Mode state lives in `panelcad.core.modes` (`WorkspaceMode`, `ModeSpec`, `MODE_SPECS`, `normalize_mode`, `ModeController`) with no Qt dependencies.

## Build Mode

The authoring workspace. All existing schematic, panel layout, terminal strip, library, inspector, BOM, problems, power, quote, motor sizing, and AI docks remain available.

A compact **Build workflow** toolbar (`buildWorkflowToolbar`) puts the fast path in one place, calling the existing actions directly:

- **Circuit Builder** — insert a motor or control circuit (`Insert → Circuit Builder…`)
- **Auto Wire Numbers** — run automatic wire numbering (`Reports → Number wires`)
- **Build Layout** — generate panel layout from schematic devices (`Insert → Build layout from schematic`)
- **BOM** — show and raise the Bill of Materials dock
- **Wire List / From-To** — export the From-To wire schedule (`Reports → Wire List (From-To)…`)
- **Terminal Strips** — open or edit terminal strips (`Strip → Open strip…`)
- **Print Package** — print or export the build package (`File → Print Package…`)

## Capture Mode

One guided workspace for turning existing prints or panel photos into an editable PanelCAD project:

1. **Source** — import a print PDF/image (`Import Print…`) or panel photos (`From Photos…`, `Photos → Drawings…`).
2. **Extract** — runs the existing `ImportJob` or reconstruct pipeline using the active OCR backend.
3. **Review** — inspects the source page or photo beside the rebuilt sheet, lists all unconfirmed / needs-info items, and reuses the existing **Print review** dock (`Accept`, `Fix`, `Reject`, From-To schedule, leftover questions, diagnostics).
4. **Rebuild** — rebuilds an editable PanelCAD project (clean ladder or preserve mode).

Capture mode also exposes **Photo Overlay…** (Cabinet Photo Feedback Overlay) and **Camera Check…** (runs `Session.camera_check_run` against a `panel_layout` sheet).

See [CAPTURE_MODE.md](CAPTURE_MODE.md) for the OCR backend registration hook.

## Troubleshoot Mode

A **read-only** interactive diagnostics workspace. A `READ-ONLY` badge appears on the mode bar while active, mutating menu/toolbar actions are disabled, and the canvas blocks dragging, dropping, nudging, deleting, rotating, scaling, wiring, and editing.

- **Click-to-trace**: clicking a wire, net, terminal, PLC I/O point, or component highlights the full electrically connected net or path across sheets (following off-page references via `dest_sheet`/`dest_ref`/`dest_pin` or shared `link`, plus feed-through terminals and matching `strip:terminal` identities) using `canvas.highlight_trace`.
- **Quick Search** (`troubleshootSearch`): finds wire numbers, net names, device tags, terminals, and PLC I/O addresses, jumps to the matching sheet, and highlights the full connected net.
- **Side Inspector** (`troubleshootInspectorPanel`): displays the selected item, net name, wire numbers, voltage (or `needs info`), sheets touched, endpoints, cross-references with sheet and zone (click a row to jump sheets while keeping highlights visible), From-To connections, PLC I/O details when relevant, and the fault checklist from the existing guided walk (`core.troubleshoot_guide.guide`).
- **Full guided walk**: **Open full guided walk** opens the existing `TroubleshootDock` (lockout/arc-flash guidance, `OK` / `Wrong` / `Skipped`, log, CSV, PDF, and optional user-configured AI explanation).
