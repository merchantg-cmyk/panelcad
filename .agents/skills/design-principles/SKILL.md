---
name: design-principles
description: Durable engineering judgment rules, quality bars, and escalation boundaries for PanelCAD changes. Use when scoping features, weighing tradeoffs, reviewing PRs, or deciding when to escalate to the project owner.
---

# PanelCAD Design Principles

Apply these eight judgment rules whenever types, lints, and tests do not settle a tradeoff alone.

## 1. Real Wired-Up Implementations, Zero Stubs

- **Rule:** Wire every feature end to end through `Session`, YAML persistence, and its user surface
  (Qt menus/dialogs, `panelcad` CLI, and `panelcad agent` JSONL), proven on shipped projects
  (`examples/dol_starter.pcad.yaml`, `examples/panels/`). Reject stubs, placeholders, or GUI-only state.
- **Why:** Unwired controls and GUI-only models break headless workflows and hide integration defects
  until real panel jobs fail.
- **Violation example:** Shipping a menu action or CLI command that returns placeholder JSON or edits
  a Qt item without mutating `Session` and round-tripping `.pcad.yaml`.
- **Escalation boundary:** Stop and ask the project owner if end-to-end wiring needs a new dependency,
  a breaking `.pcad.yaml` schema change, or live network/paid-API credentials.

## 2. Print Sanity and Visual Polish Over Unit-Test-Only Sign-Off

- **Rule:** Treat inspected rendered prints as ground truth: schematic, network, panel-layout,
  terminal-strip, and Focus View changes must pass `tests/test_checks_print_sanity.py` and the
  subsystem quality suites, plus visual inspection of exported PDF/PNG/SVG pages.
- **Why:** Geometry tests can pass while prints still clip tags, stack wire numbers, touch unrelated
  nets, or look unreadable on the shop floor.
- **Violation example:** Signing off a routing or label tweak on unit tests alone when rendered sheets
  place wire marks over `SEE` footers or symbol bodies.
- **Escalation boundary:** Stop and ask the project owner when visual polish conflicts with NEMA/ANSI
  or IEC drafting conventions, sheet sizing, or title-block density.

## 3. Automatic Clean Output Over Manual User Cleanup

- **Rule:** Make auto-layout, `Session.cleanup()`, orthogonal routing, DIN rail centering/snapping,
  and label avoidance emit print-ready output on first pass and stay idempotent on reruns.
- **Why:** Users and headless pipelines need clean sheets immediately rather than hand-dragging
  colliding tags, misaligned DIN hardware, or overlapping wires.
- **Violation example:** Leaving terminal blocks off-center on DIN rails or letting `Session.cleanup()`
  create overlaps and telling users to drag parts into place manually.
- **Escalation boundary:** Stop and ask the project owner before changing auto-layout defaults in a
  way that moves user-placed coordinates on existing saved projects without explicit user action.

## 4. Mechanical Rules in Code and Tests; Skills Hold Judgment

- **Rule:** Put repeatable invariants in code, types, lints, or tests (`ruff` `BLE001`/`TID251`,
  `tests/test_layering.py`, `tests/test_ble001_ratchet.py`, `tests/test_coerce.py`,
  `tests/test_geometry_helpers.py`, `tests/test_project_arg_guard.py`, `tests/invariants/`). When a
  bug class recurs, add an AST, invariant, or regression test instead of more skill prose.
- **Why:** Prose drifts and gets skipped; automated ratchets catch regressions on every `scripts/check`.
- **Violation example:** Writing a markdown reminder "always pass `project=` to `route_sheet_wires`"
  instead of enforcing it in an AST guardrail test.
- **Escalation boundary:** Stop and ask the project owner if a new mechanical rule requires altering
  protected invariant baselines or broadly rewriting legacy allowlists.

## 5. Honest Unknowns, Never Loosened Gates

- **Rule:** Keep unread OCR/scan values as `?`, unknown IPs blank or `TBD`, and unverified parts as
  `reconstruct.needs_info` (`bom: no`, off BOM/quote, print `NOT FOR BUILD`). Never weaken checkers,
  invariants, `PANEL_RECALL_FLOORS`, or scan scoring, or add `skip`/`xfail` to hide failures.
- **Why:** Guessed wire numbers, SKUs, or footprints cause miswired panels and wrong enclosures;
  loosened gates silently hide regressions.
- **Violation example:** Replacing an unread `?` wire number with a sequential guess, turning an
  unknown scan token into a pushbutton, or lowering a recall floor to make a branch pass.
- **Escalation boundary:** Stop and ask the project owner if an existing gate, invariant, or threshold
  appears genuinely wrong or conflicts with an intentional product change.

## 6. Pragmatic, Low-Priority Built-In OCR

- **Rule:** Keep offline OCR (`src/panelcad/ocr/`, `scripts/scan_ladder.py`) focused on `clean_300`
  and `dpi_150` scans. Do not let glyph/font micro-edge cases or degraded `phone` captures block core
  CAD, layout, rendering, or UX work; route noisy scans to review questions or `docs/AGENTS.md`.
- **Why:** Built-in OCR hits steep diminishing returns on noisy photos and can stall higher-value CAD
  and print features for weeks.
- **Violation example:** Tuning character heuristics across multiple PRs for a 72 DPI skewed phone
  photo while schematic routing, panel layout, or GUI bugs remain open.
- **Escalation boundary:** Stop and ask the project owner before bundling new OCR weights, adding OCR
  dependencies, or funding a major importer rewrite for phone-scan edge cases.

## 7. Strict Standalone Repository and Product Boundary

- **Rule:** Keep PanelCAD a clean, standalone electrical panel CAD package. External operational,
  quoting, or manufacturing systems integrate only via explicit public interfaces (`.pcad.yaml`,
  `panelcad` CLI `--json`, `panelcad agent` JSONL, `*.twin.json`, CSV/PDF/DXF/vendor-strip exports),
  never shared internal packages or site-specific logic.
- **Why:** Coupling CAD internals to external systems breaks standalone releases and leaks private
  workflows into core code.
- **Violation example:** Importing an external operational package inside `src/panelcad/` or hardcoding
  site-specific terminal naming inside `src/panelcad/render/terminal_strip.py`.
- **Escalation boundary:** Stop and ask the project owner before adding any new external connector
  contract, transport protocol, or machine-readable schema version.

## 8. Public Repository Hygiene

- **Rule:** Commit zero personal, customer, staff, company, or city names, local paths, hostnames,
  email addresses, secrets/tokens, or internal assistant/bot names or IDs in code, fixtures, docs,
  skills, or commit messages. Use generic fixtures and neutral terms (`project owner`,
  `independent reviewer`, `external systems`).
- **Why:** PanelCAD is a public AGPL-3.0 repository; leaked identifying data, customer prints, or
  credentials cannot be cleanly erased once published.
- **Violation example:** Committing a real customer drawing, a local home-directory path in a fixture,
  or an internal automation handle in docs or a commit message.
- **Escalation boundary:** Stop and ask the project owner before committing any third-party sample,
  print fixture, or log excerpt with uncertain licensing or potentially identifying text.
