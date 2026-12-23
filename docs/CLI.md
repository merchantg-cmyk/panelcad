# PanelCAD CLI Reference (Bot & Automation Guide)

Complete reference for the `panelcad` CLI (`python -m panelcad.cli.main`).
Generated from the live Typer command tree — every command listed below exits `0` on `--help`.

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Success (or `PASS` / `WARN` for `camera-check run`). |
| `1` | Command failed (missing device/wire/sheet, design error, failed photo registration, or `FAIL` for `camera-check run`). |
| `2` | Bad arguments (missing required flag, invalid mode/enum, or `NOT_REGISTERED` for `camera-check run`). |

## Environment Variables

| Variable | Example | Purpose |
| --- | --- | --- |
| `QT_QPA_PLATFORM` | `offscreen` | Run Qt rendering, PDF/PNG export, and focus views headlessly with no display. |
| `PANELCAD_DATA_DIR` | `/path/to/scratch/data` | Override application data directory (keeps user profile untouched). |
| `PANELCAD_CONFIG` | `/path/to/scratch/config` | Override config/settings/recent-projects directory. |
| `PANELCAD_BUG_REPORTS` | `off` | Disable outbound bug report posting. |
| `PANELCAD_WEB_ACCESS` | `off` | Disable outbound web requests in automation. |
| `PANELCAD_OCR_MODELS` | `/path/to/ocr-models` | Point Capture-mode electrical OCR to pinned local ONNX model files. |
| `PANELCAD_LIBRARY_PATH` | `/path/to/overlay_dir` | Add extra manufacturer parts overlay directories (`parts/*.yaml`). |

## Headless Recipes for Grok Bots

```bash
# Isolate headless execution
export QT_QPA_PLATFORM=offscreen
export PANELCAD_BUG_REPORTS=off
export PANELCAD_WEB_ACCESS=off

# 1. List shipped examples and copy one out
python -m panelcad.cli.main example --list --json
python -m panelcad.cli.main example 01_dol_motor_starter --out work/dol.pcad.yaml --json

# 2. Validate, run design checks, and export a print package PDF
python -m panelcad.cli.main validate work/dol.pcad.yaml
python -m panelcad.cli.main check work/dol.pcad.yaml --json
python -m panelcad.cli.main package work/dol.pcad.yaml --pdf work/dol_package.pdf --json

# 3. Render an Altered-Reality Focus View PNG (Fault Path mode)
python -m panelcad.cli.main focus-view work/dol.pcad.yaml --wire 104 --fault motor_wont_start --mode fault_path --sheet control --out work/focus_wire.png --json
python -m panelcad.cli.main focus-view work/dol.pcad.yaml --device K1 --fault motor_wont_start --mode fault_path --sheet enclosure --out work/focus_layout.png --json

# 4. Render a Focus View over a registered panel backplate photo
python -m panelcad.cli.main focus-view work/dol.pcad.yaml --device K1 --fault motor_wont_start --mode fault_path --photo plate.png --taps taps.json --out work/focus_photo.png --json

# 5. Export a plain digital-twin JSON manifest (schema 1.0)
python -m panelcad.cli.main twin-manifest work/dol.pcad.yaml --out work/dol.twin.json --json

# 6. Run Camera Check on a backplate photo
python -m panelcad.cli.main camera-check run --project work/dol.pcad.yaml --sheet enclosure --photo plate.png --taps taps.json --out work/cam_check --json
```

## Key JSON Output Schemas

### `focus-view --json`

```json
{
  "ok": true,
  "mode": "fault_path",
  "mode_label": "Fault Path",
  "background": "schematic | panel_layout | photo_overlay",
  "sheet": "control",
  "kind": "wire_number",
  "target": "104",
  "selected": "Wire 104",
  "symptom": "motor_wont_start",
  "symptom_title": "Motor won't start",
  "focused_devices": ["S1", "K1-13", "K1", "F1-95", "F1"],
  "focused_wires": ["104"],
  "suspect_devices": ["S0", "F1-95", "K1"],
  "suspect_wires": ["104"],
  "endpoints": ["S1:14", "F1-95:95"],
  "terminals": ["S1:14", "F1-95:95"],
  "fault_callout": "FAULT PATH: Motor won't start — Check S0 / F1-95 / K1",
  "diagnosis": { "normal_logic": "...", "likely_fault": "...", "test_points": [...], "safety_loto": "..." },
  "output_path": "work/focus_wire.png",
  "width_px": 2600,
  "height_px": 2005,
  "size_bytes": 123456
}
```

When `--photo` is passed, `registration` is included with `ok`, `method`, `quality`, `uncertainty_mm`, and `warnings`.

### `twin-manifest --json` and `panelcad-digital-twin` (schema `1.0`)

CLI stdout summary (`--json`): `ok`, `format`, `schema`, `path`, `devices`, `terminals`, `wires`, `fault_checklists`.

Manifest file format (`*.twin.json`):

| Key | Type | Description |
| --- | --- | --- |
| `format` | string | Always `panelcad-digital-twin` |
| `schema` | string | `1.0` |
| `generator` | string | `panelcad/<version>` |
| `example_id` | string | Optional example identifier |
| `project` | object | `name`, `drawing_number`, `revision`, `standard`, `description`, `sheets[]` |
| `safety` | object | Lockout/tagout, NFPA 70E arc-flash, disclaimer, prohibited actions |
| `enclosure` | object\|null | `sheet`, `name`, `width_mm`, `height_mm`, `depth_mm`, `panel_width_mm`, `panel_height_mm`, `draw_scale`, `rails`, `wire_ducts` |
| `devices` | array | Unique devices: `tag`, `name`, `category`, `library_id`, `manufacturer`, `part_number`, `dim_source`, `mounting`, `footprint_mm`, `schematic_locations`, `panel_positions` |
| `terminals` | array | Terminal strip entries: `id`, `strip`, `terminal`, `sheet`, `part_number`, `wires[]` |
| `wires` | array | From-To rows: `wire_number`, `net`, `from`, `to`, `from_sheet`, `to_sheet`, `crossing`, `voltage` (`?` when unstated) |
| `fault_checklists` | array | Per-scenario diagnosis: `id`, `ref`, `symptom`, `symptom_title`, `normal_logic`, `likely_fault`, `suspect_devices[]`, `fault_callout`, `path`, `checks[]` |

### `check --json`

Returns `{"ok": bool, "errors": [...], "problems": [...], "questions": [...]}`. Each problem includes `id`, `check`, `severity` (`error` | `warning` | `info`), `message`, `sheet`, `ref`, `target`, `x`, `y`.

### `package --json`

Returns `{"ok": true, "pdf": "...", "pages": int, "sheets": [...], "sections": [...]}` (plus `package` and `warnings` when `--out` is passed).

### `camera-check run --json`

Returns the `panelcad.camera_check/1` summary (`verdict`, `counts`, `registration`, `devices`, `warnings`). See [CAMERA_CHECK.md](CAMERA_CHECK.md).

### `parts import-verified --json`

Returns `ok`, `total_parts`, `imported_cad`, `imported_parametric`, `missing_dimensions`, `flagged_aspect_mismatch`, `overlay_path`, and `entries[]`.

## Complete Command Index

| Command | Description | Key Flags |
| --- | --- | --- |
| `panelcad agent` | JSONL stdin/stdout protocol for AI tools. | — |
| `panelcad ai` | Draw with a Pydantic AI agent. Tools place and wire; the router keeps paths orthogonal. | `--project`, `--model`, `--name` |
| `panelcad bom export` | Write the bill of materials. | `--out`, `--grouped`, `--json` |
| `panelcad bom import` | Import a BOM CSV/JSON to update parts and optionally place missing refs. | `--no-place` |
| `panelcad bug-report` | Write a bug-report zip. --send posts it when a webhook or Slack bot is configured. | `--title`, `--description`, `--project`, `--send`, `--steps`, `--contact` |
| `panelcad camera-check run` | Verify a built backplate photo against a panel_layout sheet. | `--project`, `--sheet`, `--photo`, `--out`, `--stage`, `--lens`, `--taps`, `--hole-inset-mm`, +4 more |
| `panelcad camera-check spec` | Print the expected true-mm CheckSpec JSON for a panel_layout sheet. | `--project`, `--sheet`, `--hole-inset-mm`, `--hole-dia-mm`, `--stage` |
| `panelcad capture-server` | Start the PanelCAD Mobile Field Capture web server for phones and tablets. | `--host`, `--port`, `--workspace`, `--project`, `--webhook-url`, `--access-token` |
| `panelcad check` | Design Problems plus structural errors. Same findings as the Problems dock. | `--json`, `--include-suppressed` |
| `panelcad convert` | Convert a project between IEC and NEMA, one sheet and one circuit at a time. | `--to`, `--sheets`, `--out`, `--resume`, `--keep-numbers` |
| `panelcad cutouts dxf` | Export 1:1 shop DXF (layers CUT, DRILL, DIM, TEXT, OUTLINE). | `--out`, `--datum`, `--style`, `--view`, `--units`, `--surfaces` |
| `panelcad cutouts generate` | List cutout sheets for the door, backplate, and walls. | `--pdf`, `--datum`, `--style`, `--view`, `--units`, `--persist`, `--surfaces` |
| `panelcad cutouts set` | Write a cutout onto one device. Does not invent a manufacturer hole. | `--cutout`, `--unknown`, `--clear`, `--surface`, `--include-key`, `--min-center-x`, `--min-center-y`, `--pitch-swap`, +1 more |
| `panelcad delete` | Delete a component and the wires that land on it. | `--sheet` |
| `panelcad describe` | Read the project back: sheets, devices, Problems, and wires. | `--sheet`, `--json` |
| `panelcad device` | Print JSON details for a single library device ID. | — |
| `panelcad electrical audit` | Schematic devices missing a panel or door footprint, and the reverse. | `--out` |
| `panelcad electrical cables` | Field cable schedule for everything leaving the panel. | `--out`, `--pdf`, `--pull`, `--terminations`, `--propose`, `--spares`, `--replace` |
| `panelcad electrical checks` | Live design checks: the same findings as the GUI problems panel. | `--out`, `--include-suppressed`, `--json` |
| `panelcad electrical circuit` | Insert a motor circuit. New panel devices go in free space; operators go on the door. | `--kind`, `--drive`, `--branch`, `--line-contactor`, `--control`, `--kw`, `--hp`, `--voltage`, +26 more |
| `panelcad electrical from-to` | From-to report: one conductor per row, from the netlist. Does not renumber. | `--out`, `--sort` |
| `panelcad electrical io` | Export the PLC I/O list to CSV/JSON or stdout. | `--out`, `--import` |
| `panelcad electrical items` | Store BOM item numbers on each device for panel balloons. | — |
| `panelcad electrical net-spec` | Set the size, color, and type a net's wires inherit when their own fields are blank. | `--net`, `--size`, `--color`, `--type` |
| `panelcad electrical number-wires` | Full renumber. Locked and conventional names stay. One undo in the GUI/Session. | `--start`, `--overwrite`, `--scheme` |
| `panelcad electrical numbering` | Show or set automatic wire-number settings. Opening a file never renumbers. | `--scheme`, `--start`, `--auto` |
| `panelcad electrical phase-colors` | Set project phase colors for 3-phase power sheets. | `--voltage`, `--high-from`, `--enabled`, `--nema240`, `--nema480`, `--iec`, `--neutral`, `--iec-neutral`, +1 more |
| `panelcad electrical plc-io` | PLC I/O list: address, type, tag, description, connected device, and spares. | `--out` |
| `panelcad electrical plc-tags` | Export PLC tags. tia is the Excel tag table. keyence and sysmac are labeled generic CSVs. | `--out`, `--target`, `--prefix`, `--name-from`, `--logix-style`, `--logix-slot`, `--analog-start` |
| `panelcad electrical power-budget` | Sum control loads on each supply and compare them with the rating. | `--margin`, `--supply`, `--out`, `--pdf` |
| `panelcad electrical retag` | Retag devices on a sheet or project according to standard prefixes. | `--mode`, `--apply-prefixes` |
| `panelcad electrical sccr` | UL 508A Supplement SB short-circuit current rating. | `--pdf`, `--png`, `--available-ka`, `--voltage`, `--ref`, `--sccr-ka` |
| `panelcad electrical set-wire` | Set one wire's number, color, gauge, or type. Same fields as JSONL set_wire_spec. | `--number`, `--id`, `--from`, `--to`, `--sheet`, `--color`, `--gauge`, `--type`, +1 more |
| `panelcad electrical size-motor` | Size one motor branch from NEC tables, or record an IEC nameplate current. | `--hp`, `--kw`, `--volts`, `--phases`, `--fla`, `--standard`, `--device`, `--wire-table`, +1 more |
| `panelcad electrical strip-accessory` | Add an accessory (end stop, end plate, partition) to a terminal strip. | `--strip`, `--kind`, `--after` |
| `panelcad electrical strip-add` | Add a terminal on the schematic that already holds the strip. | `--strip`, `--library`, `--after` |
| `panelcad electrical strip-delete` | Delete a terminal or accessory from a terminal strip. | `--ref` |
| `panelcad electrical strip-export` | Export one strip for Phoenix, WAGO, or Weidmüller. CSV is the confirmed fallback. | `--strip`, `--vendor`, `--out`, `--format` |
| `panelcad electrical strip-jumper` | Add or update a jumper bridging adjacent terminals on a strip. | `--refs`, `--group`, `--clear` |
| `panelcad electrical strip-list` | List terminal strips, how many levels each has, and the drawing sheet. | `--json` |
| `panelcad electrical strip-move` | Move a terminal block to a new position on a terminal strip. | `--strip`, `--ref`, `--direction` |
| `panelcad electrical strip-open` | Open the DIN-rail drawing and add end stops and end plates if they are missing. | `--strip` |
| `panelcad electrical strip-reorder` | Set the level order. Schematic positions stay put. | `--strip`, `--refs` |
| `panelcad electrical strip-retag` | Rename tags to STRIP-n in level order. Wires follow. | `--strip` |
| `panelcad electrical terminals` | Write the terminal-strip table. | `--out`, `--strip`, `--rename`, `--json` |
| `panelcad electrical thermal` | Watt loss, temperature rise, and cooling for the enclosure already chosen. | `--pdf`, `--json`, `--ambient`, `--tmax`, `--tmin`, `--save` |
| `panelcad electrical troubleshoot causes` | Ranked causes. A first wrong reading narrows the fault to that segment. | `--ref`, `--symptom`, `--readings` |
| `panelcad electrical troubleshoot checkpoints` | Ordered LIVE and DE-ENERGIZED checks. Each flow starts with lockout text. | `--ref`, `--symptom` |
| `panelcad electrical troubleshoot circuit` | Control and power path for one device. Missing voltages are needs-info. | `--ref` |
| `panelcad electrical troubleshoot downstream` | Walk from a terminal toward the load or return. | `--endpoint` |
| `panelcad electrical troubleshoot export` | Write the open troubleshoot.json document. The project file is not changed. | `--out` |
| `panelcad electrical troubleshoot guide` | Guided next check, fault window, and causes. Same walk as the Troubleshoot dock. | `--ref`, `--symptom`, `--readings` |
| `panelcad electrical troubleshoot log` | Append readings to <project>.troubleshoot-log.json beside the project. | `--ref`, `--symptom`, `--readings`, `--who`, `--note` |
| `panelcad electrical troubleshoot plc-point` | One PLC I/O point from the drawing. | `--address` |
| `panelcad electrical troubleshoot session-csv` | Write the guided session as CSV. The project file is not changed. | `--out`, `--ref`, `--symptom`, `--readings`, `--who`, `--note` |
| `panelcad electrical troubleshoot session-pdf` | Write the guided session as PDF. The page opens with the lockout text. | `--out`, `--ref`, `--symptom`, `--readings`, `--who`, `--note` |
| `panelcad electrical troubleshoot upstream` | Walk from a terminal toward the supply. | `--endpoint` |
| `panelcad electrical wire-labels` | Wire-number labels from the wire list. CSV for a label program, or a PDF of cells. | `--out`, `--format`, `--target`, `--preset`, `--width-mm`, `--length-mm`, `--per-end`, `--from-to`, +3 more |
| `panelcad electrical wire-list` | Legacy from/to wire list: device, terminal, number, color, gauge. | `--out`, `--json` |
| `panelcad electrical wire-markers` | One marker per wire end. Phoenix is a single column; other vendors get the generic CSV. | `--out`, `--target`, `--style`, `--sort` |
| `panelcad electrical xref` | Device cross-reference and troubleshooting index. Derived unless --write. | `--out`, `--write`, `--nc-mark`, `--device`, `--zone`, `--wire`, `--json` |
| `panelcad electrical xref-settings` | Show or set cross-reference display settings. Opening a file never writes refs. | `--nc-mark`, `--on`, `--rung-pitch`, `--rung-numbers` |
| `panelcad enclosure apply` | Write the recommended enclosure as one undo step. | `--sheet`, `--place`, `--spare`, `--nema`, `--material`, `--ambient`, `--tmax`, `--separate-control-rail`, +1 more |
| `panelcad enclosure recommend` | Recommend a standard box. Does not change the project. | `--sheet`, `--spare`, `--nema`, `--material`, `--ambient`, `--tmax`, `--separate-control-rail`, `--json` |
| `panelcad example` | List or write a shipped PanelCAD example project. | `--out`, `--list`, `--json` |
| `panelcad export` | Export everything: project, JSON, BOM, wires, library, sheets, SVG, PDF, DXF. | `--out`, `--no-pdf` |
| `panelcad focus-view` | Render an altered-reality wire/circuit Focus View PNG (schematic, panel layout, or registered photo). | `--out`, `--wire`, `--device`, `--net`, `--plc`, `--fault`, `--mode`, `--sheet`, +8 more |
| `panelcad gui` | Launch the PanelCAD desktop GUI, optionally opening a project file. | — |
| `panelcad import` | Import a package, or turn a print (PDF, scan, DXF, SVG) into a PanelCAD project. | `--into`, `--out`, `--photos`, `--standard`, `--resume`, `--workspace`, `--external`, `--vision-backend`, +17 more |
| `panelcad inspect` | Dump the project so an AI or script can read it without the GUI. | `--sheet`, `--json` |
| `panelcad io generate` | Add verified I/O modules and draw their schematic sheets. | `--module`, `--all`, `--ref`, `--slot`, `--position`, `--polarity`, `--address-base`, `--fuses`, +1 more |
| `panelcad io modules` | List I/O modules. Unverified rows print the reason they will not auto-draw. | `--platform` |
| `panelcad io regenerate` | Redraw every I/O sheet already in the project. Does not add a module. | `--fuses` |
| `panelcad layout` | Pack unique schematic devices onto DIN rails on a panel_layout sheet. | `--sheet` |
| `panelcad library assign` | Assign a verified catalog SKU to a placed device (keeps the symbol). | `--manufacturer` |
| `panelcad library import` | Import device definitions from an external library file into the project. | — |
| `panelcad library list` | List available library device IDs, optionally filtered by query. | `--query` |
| `panelcad library parts` | Search verified manufacturer catalog parts. | `--query`, `--manufacturer`, `--category`, `--amps-min`, `--amps-max` |
| `panelcad logs` | Print the logs folder. | `--path` |
| `panelcad nameplate` | Build the industrial control panel nameplate from the drawing. | `--pdf`, `--dxf`, `--png`, `--set`, `--size` |
| `panelcad new` | Create an empty project. | `--out`, `--json` |
| `panelcad package` | One-click print package. Default writes a PDF next to the project. | `--pdf`, `--out`, `--paper`, `--sections`, `--sheets`, `--json` |
| `panelcad parts import-verified` | Import verified_dimensions.json (schema 1.0) and vendor CAD into a parts overlay. | `--cad-dir`, `--out`, `--report`, `--json` |
| `panelcad place` | Place a library symbol onto a sheet and save the project. | `--lib`, `--ref`, `--x`, `--y`, `--sheet` |
| `panelcad print` | Write a drawing sheet as SVG, PDF, or DXF, and the BOM or wire list. | `--svg`, `--pdf`, `--dxf`, `--bom`, `--wires`, `--sheet`, `--json` |
| `panelcad quote build` | Add up parts and labor for this drawing. Does not send the quote. | `--out`, `--today` |
| `panelcad quote export` | Write a quote file. Customer view omits cost and markup columns. | `--out`, `--view`, `--format`, `--today` |
| `panelcad quote import-prices` | Replace this project's price list. Nothing is downloaded. | `--price-mode`, `--preferred-vendor` |
| `panelcad quote set` | Save quote header fields on the project. Nothing is sent. | `--number`, `--customer`, `--project-name`, `--currency`, `--price-mode`, `--preferred-vendor`, `--parts-markup`, `--labor-markup`, +4 more |
| `panelcad reconstruct accept-strip` | Accept a suggested strip and write its terminal sheet. Does not ask for millimetres. | `--tag`, `--blocks` |
| `panelcad reconstruct add` | Add panel photos. A folder is read one level deep (png, jpg, tiff, bmp, webp). | `--role`, `--note`, `--json` |
| `panelcad reconstruct answer` | Record an answer for a reconstruct checklist step. | `--text`, `--photo`, `--confirm` |
| `panelcad reconstruct checklist` | List the open reconstruct intake and confirmation checklist. | — |
| `panelcad reconstruct clear-scale` | Clear the saved pixel-to-mm scale from a panel photo. | — |
| `panelcad reconstruct compare` | Compare reconstructed photo items against the imported print. | `--print` |
| `panelcad reconstruct confirm` | Confirm a reconstructed item with a catalog SKU or verified dimensions. | `--catalog`, `--manufacturer`, `--width-mm`, `--height-mm`, `--depth-mm`, `--mount`, `--tag`, `--library-id` |
| `panelcad reconstruct corners` | Record the four enclosure/backplate corner pixel coordinates on a photo. | `--points` |
| `panelcad reconstruct feedback` | Annotated cabinet PNGs plus missing.json, the devices that still need info. | `--out`, `--photo`, `--filter`, `--json` |
| `panelcad reconstruct identify` | Identify visible devices and strips from attached panel photos. | `--photo` |
| `panelcad reconstruct missed-strip` | Box a terminal strip on a photo. Asks how many blocks when the pitch is not visible. | `--tag`, `--blocks` |
| `panelcad reconstruct next` | Show the next open question or action in the reconstruct checklist. | — |
| `panelcad reconstruct photos` | List panel photos attached to a reconstruct project. | — |
| `panelcad reconstruct photos-to-drawings` | Read imported photos and write drawings, stopping only for flagged items. | `--accept`, `--dismiss` |
| `panelcad reconstruct place` | Place confirmed reconstructed items onto a panel_layout sheet. | `--sheet` |
| `panelcad reconstruct place-needs-info` | Place unresolved needs-info placeholders on a layout sheet. | — |
| `panelcad reconstruct scale` | Set pixel-to-mm scale on a panel photo from a known dimension or catalog part. | `--kind`, `--p1`, `--p2`, `--known-mm`, `--known-height-mm`, `--catalog`, `--manufacturer`, `--slot`, +1 more |
| `panelcad reconstruct tag` | Tag a panel photo with its role (front, backplate, door, close_up) and note. | `--role`, `--note` |
| `panelcad reconstruct unconfirmed` | List reconstructed items that are not yet confirmed with verified sizes. | — |
| `panelcad release publish-feed` | Compute sha256 and write or update the release feed manifest. | `--zip`, `--feed`, `--notes`, `--notes-file`, `--date`, `--min-version`, `--download`, `--download-url`, +2 more |
| `panelcad rename` | Rename a component. The new tag is used on wires, the I/O list, and the sheet. | `--sheet` |
| `panelcad rev compare` | Diff devices, wires, terminals, BOM, and layout moves between two revisions. | `--csv`, `--pdf`, `--json` |
| `panelcad rev issue` | Snapshot the project, bump the rev, and fill the title-block revision table. | `--description`, `--rev`, `--scheme`, `--date`, `--drawn`, `--checked`, `--approved`, `--clear-clouds`, +1 more |
| `panelcad rev list` | List issued revisions. The current rev is on every sheet title block. | `--json` |
| `panelcad send` | Queue Session ops for an open GUI (AI never clicks the window). | `--model`, `--hello`, `--idle`, `--say` |
| `panelcad settings set` | Save appearance. Example: panelcad settings set theme dark. | — |
| `panelcad settings show` | Print the saved theme and sheet canvas. | — |
| `panelcad sharpen` | Run a weak local model against PanelCAD's JSONL CLI. Traces stay in PanelCAD/.sharpen. | `--project`, `--pdf`, `--page`, `--pages`, `--standard`, `--style`, `--model`, `--host`, +3 more |
| `panelcad sheets` | List drawing sheets. | `--json` |
| `panelcad twin-manifest` | Export a panelcad-digital-twin (schema 1.0) JSON manifest for external readers. | `--out`, `--example-id`, `--json` |
| `panelcad update check` | Read the release feed. Does not download or install. | `--feed`, `--json` |
| `panelcad update install` | Download the installer, verify sha256, and start the Windows upgrade. | `--confirm`, `--dry-run`, `--feed`, `--expect-version`, `--expect-sha256` |
| `panelcad update rollback` | Restore src, scripts, and packaging files. Drawings in the program folder stay. | `--confirm`, `--dry-run` |
| `panelcad validate` | Structural check. Exit 1 when the project cannot be read as a drawing. | `--design`, `--json` |
| `panelcad version` | Print the PanelCAD version. | `--json` |
| `panelcad wire` | Connect two terminals or rails with a wire and save the project. | `--from`, `--to`, `--net`, `--sheet`, `--number` |
| `panelcad wire-numbering` | Show or set automatic wire numbers. Changing the feed-through split renumbers unlocked wires. | `--scheme`, `--start`, `--auto`, `--split-feedthrough` |
