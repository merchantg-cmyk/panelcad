# Wire-number labels

File → Export → Wire Labels…. One label per wire number from the drawing wire list, written as a vendor CSV or a PDF of cells. No printer is opened.

## Drive

`scripts/launch.sh wire-labels`

Sample: `examples/sample_catalog.pcad.yaml`.

Menu: **File → Export → Wire Labels…** (`menu_action(win, "File", "Wire Labels…")` walks the Export submenu).

Dialog: `WireLabelDialog`. Widgets: `target` (Brady for this journey), `per_end`, `dedupe`, `sort`, `path`. OK is the dialog button box. The journey does not open Browse, so no file dialog appears. Offscreen, a mouse click on `per_end` misses; the journey falls back to Space, the same way the print-package list does.

Checks: the CSV header is `Wire Number,From,To`, `101` is the first sleeve, `101` and `0V` each have two rows (per end, after dedupe of the two `0V` wires), and the status bar says `flagged 0`.

## Gotchas

Dedupe is on by default and runs before the per-end pair. The two `0V` wires on the control sheet become two sleeves, not four. Layout-sheet wires are not in the wire list, so the enclosure sheet adds no rows.
