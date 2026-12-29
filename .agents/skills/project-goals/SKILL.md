---
name: project-goals
description: North-star outcome, subsystem quality scorecard, diminishing-returns cutoffs, and independent review/merge bar for PanelCAD. Use when prioritizing work, verifying subsystems, defining done, or judging PR merge readiness.
---

# PanelCAD Project Goals

**North-star outcome:** Deliver fast, neat, electrically sound industrial control panel prints and
digital-twin views with minimal human input.

## Subsystem Scorecard

### (a) Schematic and Network Rendering / Print Sanity

- **Success metric(s):** Electrically valid ladders and power/network sheets with orthogonal routing,
  readable non-overlapping tags/wire marks, clear `SEE` footers, and idempotent `Session.cleanup()`.
- **Baseline & target + diminishing-returns cutoff:** Baseline = same checks on the base commit;
  target = zero regressions and visually crisp prints. Stop once wires, labels, and rungs are clean;
  do not micro-tune wire aesthetics that already clear symbols and text.
- **Verification method:** `pytest` on `tests/test_checks_print_sanity.py`, `tests/test_schematic_quality.py`,
  `tests/test_network.py`, `tests/test_wire_routing_and_knockout.py`, `tests/test_erc_hardening.py`,
  and `tests/invariants/test_layout_geometry_invariants.py`, plus visual PDF/SVG review.
- **Hard gates:** Zero `rail_to_rail_short`, `seal_in_wiring`, `different_net_touch`, `wire_through_symbol`,
  or covered-label regressions; no `ROUTE_CROSSINGS` growth; unknown IPs stay blank/`TBD`;
  `tests/test_layering.py` and `tests/test_project_arg_guard.py` green.

### (b) Panel Layout and Terminal Strips

- **Success metric(s):** True-scale enclosure layouts (footprints within 0.1 mm), centered/seated DIN
  hardware, zero part/duct/label overlaps, and complete physical terminal-strip sets.
- **Baseline & target + diminishing-returns cutoff:** Baseline = same suites on the base commit;
  target = zero-touch clean placement and 100% model-to-drawn block parity. Stop once footprints,
  rails, ducts, and strip labels fit cleanly; avoid per-SKU cosmetic spacing tweaks.
- **Verification method:** `pytest` on `tests/test_panel_layout_quality.py`, `tests/test_din_rail_align.py`,
  `tests/test_din_rail_seating.py`, `tests/test_terminal_strip_physical.py`, and
  `tests/invariants/test_layout_geometry_invariants.py`, plus visual print inspection.
- **Hard gates:** Zero `device_overlap`, `device_on_wire_duct`, `device_off_din_rail`, or
  `empty_terminal_sheet` findings; drawn footprints within 0.1 mm; strip tags >= 2 mm via continuation
  sheets; zero dropped blocks; `reconstruct.needs_info` excluded from BOM/quote.

### (c) Digital Twin and Focus Views + CLI/Walkthroughs

- **Success metric(s):** Synced `panelcad-digital-twin` (`*.twin.json`) manifests, clear Focus Views
  (`normal`, `dim_others`, `isolate_circuit`, `fault_path`, photo overlays), and working CLI walkthroughs.
- **Baseline & target + diminishing-returns cutoff:** Baseline = same suites and walkthroughs on the
  base commit; target = 100% manifest sync, obstacle-free callouts/pills, and exit-0 CLI help/recipes.
  Stop once views/manifests mirror real connectivity; do not invent fault prose beyond drawing evidence.
- **Verification method:** `pytest` on `tests/test_focus_view.py`, `tests/test_examples_and_cli_docs.py`,
  and `tests/test_troubleshoot.py`, plus `docs/WALKTHROUGHS.md` commands (`example`, `validate`,
  `check --json`, `focus-view --json`, `twin-manifest --json`, `camera-check spec`).
- **Hard gates:** Committed `examples/panels/*.twin.json` match `build_digital_twin_manifest`; every
  `docs/CLI.md` command exits 0 on `--help`; zero `prose_violations`/`citation_errors`; unknowns stay `?`.

### (d) Scan Importers and Built-in OCR

- **Success metric(s):** Reliable offline scan import on `clean_300` and `dpi_150` sheets with honest
  `?` markers for unread ink and actionable review questions.
- **Baseline & target + diminishing-returns cutoff:** Baseline = `tests/test_panel_variants.py`,
  `tests/test_h1_scan_pipeline.py`, `tests/test_electrical_ocr.py`, `scripts/scan_ladder.py`, and
  `tests/fixtures/public_prints/baseline_scorecard.json` on the base commit; target = zero regression on
  `clean_300` and `dpi_150`. **Cutoff:** stop tuning built-in OCR once `clean_300`/`dpi_150` hold; do not
  chase glyph micro-fixes or degraded `phone` captures (use review questions or `docs/AGENTS.md`).
- **Verification method:** `pytest` on `tests/test_h1_scan_pipeline.py`, `tests/test_electrical_ocr.py`,
  `tests/test_panel_variants.py`, `tests/test_scan_ladder.py`, `tests/test_public_print_fixtures.py`;
  run `scripts/scan_ladder.py score` for scan pipeline changes.
- **Hard gates:** Unread tags/wires stay `?`; `preserve`-mode scans stay issue-blocked;
  `PANEL_RECALL_FLOORS` and OCR tests pass without loosening floors; zero runtime network downloads.

### (e) Exporters and Package Generation

- **Success metric(s):** Deterministic PDF print packages, true-scale mm DXF, SVG, BOM CSV, wire lists,
  wire-label CSVs, vendor terminal-strip CSV/XML, and IEC-to-NEMA conversion scorecards.
- **Baseline & target + diminishing-returns cutoff:** Baseline = exporter and release suites on the
  base commit; target = deterministic output, zero truncation, and golden wire-list parity. Stop once
  exports pass schema/reader checks and visual review; avoid speculative vendor formats without samples.
- **Verification method:** `pytest` on `tests/test_print_package.py`, `tests/test_print_package_polish.py`,
  `tests/test_dxf.py`, `tests/test_svg_and_reports.py`, `tests/test_vendor_strip_native.py`,
  `tests/test_wire_label_export.py`, `tests/test_convert_scorecard.py`, `tests/test_needs_info_bom.py`,
  and `tests/test_release.py`, plus `panelcad package --pdf` visual review.
- **Hard gates:** Deterministic page counts/outlines on white paper; zero ellipsis (`…`) wraps in BOM
  tables; DXF `$INSUNITS` in mm with required layers; `tests/golden/wire_list/` parity intact;
  `reconstruct.needs_info` off BOM/quote; zero packaging regressions.

### (f) Live Qt GUI Verification (`verify-panelcad`)

- **Success metric(s):** Real PySide6 journeys driven via `QMenuBar`, modal dialogs, and `QTest` input
  with captured screenshots and independently verified output files.
- **Baseline & target + diminishing-returns cutoff:** Baseline = matching journey passing on the base
  commit; target = `result.json` `ok: true` (exit 0) for touched GUI, export, wiring, conversion, or
  design-check paths. Stop after one targeted proof per change; skip unrelated journeys and live-AI paths.
- **Verification method:** Run `.cursor/skills/verify-panelcad/scripts/launch.sh` (Linux offscreen) or
  `.cursor/skills/verify-panelcad/scripts/run-windows.ps1` (Windows native Qt) across `drive.py` journeys
  (`print-package`, `print-dialog`, `wire-labels`, `iec-to-nema-convert`, `panel-wiring`,
  `dol-photos-pdf`, `elementary-print`, `leftover-questions`, `undo`), then `cleanup.sh` and review PNGs.
- **Hard gates:** Isolated scratch env/settings/registry (never touching installs or repo `examples/`);
  zero unexpected modal dialogs (`NN-unexpected-*.png`); real menu/widget driving only (never direct
  `Session` or `MainWindow` slot calls); outputs verified independently of UI state.

## Review & Merge Bar

- **Independent review only:** Every PR is reviewed by an independent reviewer, never self-reviewed.
- **Bounded rounds:** Cap review at 1-2 rounds, blocking only on reproducible live defects or broken hard gates.
- **Conservative low-risk PRs:** Verify with local tests (`scripts/check` or targeted suites + ratchets),
  targeted `verify-panelcad` proof, and independent visual and functional PASS, followed by batched
  post-merge `main` sweeps.
- **Owner gate and escalation:** Risky, destructive, architectural, or breaking changes wait for the
  project owner. If round 2 still has a blocking defect, hold and escalate to the project owner rather
  than merging or looping indefinitely.
