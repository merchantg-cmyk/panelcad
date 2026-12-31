"""Chunked, resumable IEC <-> NEMA conversion.

Plan writes a workspace JSON. Each chunk converts tags, one sheet's symbols,
or one sheet's ladder/column layout. A stop resumes at the next pending chunk.
The source project file is never written; the default is a save-as copy.

Tag letters come from the counterpart symbol: IEC ``ref_prefix`` on that
device, NEMA prefixes in ``ref_prefixes.yaml``. An unmapped symbol keeps its
library id and is resolved at the target standard. The symbol pairs live in
``standard_map.ENTRIES``. Nothing here invents a library symbol.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from panelcad.convert.ai_assist import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    ConversionAIBackend,
    NoOpAIBackend,
    RecordedJSONBackend,
    rank_layout_candidates,
    resolve_ai_backend,
    resolve_ambiguous_role,
    reword_sheet_notes,
    suggest_symbol_counterpart,
)
from panelcad.convert.flags import sheet_flags, suggest_cleanup
from panelcad.convert.plan import (
    ConversionChunk,
    _is_ambiguous_symbol,
    decisions_for_layout_chunk,
    decisions_for_symbols_chunk,
    decisions_for_tags_chunk,
    resolve_conversion_decision,
    sync_project_conversion_decisions,
)
from panelcad.convert.layout_convert import (
    apply_sheet_rails,
    consolidate_control_sheets,
    is_power_sheet,
    needs_column_or_ladder,
    parts_on_sheet,
    rail_kind,
    relayout_sheet,
)
from panelcad.convert.table import (
    convert_contact_number,
    convert_contact_pin_labels,
    convert_contact_terminals,
    convert_terminal_suffix,
    counterpart,
    extra_pins,
    format_wire_number,
    parse_device_tag,
    pin_map,
    role_prefix_for,
    target_standard,
)
from panelcad.core.models import Project
from panelcad.core.refs import resolve_ref_prefix, sheet_drawing_standard

_VENDOR_NOTE = (
    "Leave the vendor symbol on the sheet, or pick a counterpart "
    "from the library and place it yourself."
)
_PIN_NOTE = "Leave it as drawn, or pick a counterpart that has the same terminals."
_LAYOUT_KINDS = {"panel_layout", "door_layout"}
_TEXT_KEYS = ("link", "callout", "xref")
_ROLE_RANK = {
    "breaker": 0,
    "disconnect": 0,
    "mpcb": 0,
    "contactor": 1,
    "fwd": 1,
    "rev": 1,
    "main": 1,
    "star": 1,
    "delta": 1,
    "ss": 1,
    "overload": 2,
    "motor": 3,
    "drive": 3,
    "softstarter": 3,
    "transformer": 4,
    "psu": 4,
    "plc": 5,
    "relay": 8,
    "starter_coil": 30,
    "fwd_coil": 30,
    "rev_coil": 30,
    "main_coil": 30,
    "star_coil": 30,
    "delta_coil": 30,
    "ss_coil": 30,
}
_KIND_RANK = {
    "schematic": 0,
    "io": 1,
    "network": 2,
    "terminal": 3,
    "panel_layout": 4,
    "door_layout": 5,
}


_WS_AI_BACKENDS: dict[str, Any] = {}


def _normalize_mode(
    mode: str = "rules_only",
    *,
    ai_assist: bool = False,
    ai_backend: Any = None,
) -> str:
    raw = str(mode or "").strip().lower().replace("-", "_")
    if isinstance(ai_backend, NoOpAIBackend) and not ai_assist and raw in {"", "rules_only", "standard", "none"}:
        return "rules_only"
    if ai_assist or ai_backend is not None or raw in {"ai_assisted", "ai", "assisted", "ai_assist"}:
        return "ai_assisted"
    return "rules_only"


def _normalize_wire_mode(wire_mode: str = "line_ref") -> str:
    raw = str(wire_mode or "").strip().lower().replace("-", "_").replace(" ", "_")
    if raw in {"keep", "keep_existing", "keep_existing_wire_numbers", "keep_wire_numbers", "preserve"}:
        return "keep"
    return "line_ref"


def _is_ai_enabled(ws: dict[str, Any]) -> bool:
    return bool(ws.get("ai_assist")) or str(ws.get("mode") or "rules_only") == "ai_assisted"


def _serialize_ai_backend(backend: Any) -> dict[str, Any] | None:
    if isinstance(backend, RecordedJSONBackend):
        return {
            "kind": "recorded_json",
            "model": backend.model,
            "use_heuristics": backend.use_heuristics,
            "recordings": backend.recordings,
        }
    return None


def _resolve_ws_ai_backend(
    session: Any,
    ws: dict[str, Any],
    explicit_backend: Any = None,
) -> ConversionAIBackend:
    if not _is_ai_enabled(ws) and explicit_backend is None:
        return NoOpAIBackend()
    ws_key = str(ws.get("path") or "")
    candidate = explicit_backend
    if candidate is None and ws_key and ws_key in _WS_AI_BACKENDS:
        candidate = _WS_AI_BACKENDS[ws_key]
    if candidate is None:
        candidate = getattr(session, "_convert_ai_backend", None)
    if candidate is None and isinstance(ws.get("ai_backend_config"), dict):
        cfg = ws["ai_backend_config"]
        if cfg.get("kind") == "recorded_json":
            candidate = RecordedJSONBackend(
                cfg.get("recordings") or {},
                model=str(cfg.get("model") or "recorded-json/v1"),
                use_heuristics=bool(cfg.get("use_heuristics", True)),
            )
    backend = resolve_ai_backend(
        candidate,
        mode=str(ws.get("mode") or "ai_assisted"),
        ai_assist=True,
    )
    if ws_key:
        _WS_AI_BACKENDS[ws_key] = backend
    return backend


def conversion_plan(
    session: Any,
    target: str,
    *,
    sheets: list[str] | None = None,
    out: str | Path | None = None,
    workspace: str | Path | None = None,
    resume: str | Path | None = None,
    keep_numbers: bool = False,
    wire_mode: str = "line_ref",
    mode: str = "rules_only",
    ai_assist: bool = False,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Build the sheet list, tag map, and chunks. Does not change the drawing.

    ``resume`` loads an existing workspace instead of planning again.
    """

    if resume:
        ws = _load(resume)
        session._convert_workspace = Path(ws["path"])
        if ai_backend is not None:
            _WS_AI_BACKENDS[str(ws["path"])] = resolve_ai_backend(
                ai_backend, mode="ai_assisted", ai_assist=True
            )
        return _public(ws)
    std = target_standard(target)
    orig_project: Project = session.project
    unconsolidate_on_start = False
    if std == "IEC" and _can_unconsolidate_for_iec(orig_project, sheets):
        unconsolidated = _build_unconsolidated_project(orig_project)
        session.project = unconsolidated
        unconsolidate_on_start = True
    try:
        return _build_conversion_plan(
            session,
            std,
            sheets=sheets,
            out=out,
            workspace=workspace,
            keep_numbers=keep_numbers,
            wire_mode=wire_mode,
            unconsolidate_on_start=unconsolidate_on_start,
            mode=mode,
            ai_assist=ai_assist,
            ai_backend=ai_backend,
            confidence_threshold=confidence_threshold,
        )
    finally:
        if unconsolidate_on_start:
            session.project = orig_project


def _can_unconsolidate_for_iec(project: Project, sheets: list[str] | None) -> bool:
    block = project.properties.get("convert_standard")
    if not isinstance(block, dict):
        return False
    mp = block.get("multipage")
    if not isinstance(mp, dict):
        return False
    kept = list(mp.get("kept_sheets") or [])
    split_map = mp.get("split_nema_sheets")
    if not kept or not isinstance(split_map, dict) or not split_map:
        return False
    present_ids = {s.id for s in project.sheets}
    if not set(kept).issubset(present_ids):
        return False
    if sheets is not None:
        req = {str(s).strip() for s in sheets if str(s).strip()}
        if not set(kept).issubset(req):
            return False
    return True


def _build_unconsolidated_project(project: Project) -> Project:
    from panelcad.core.models import Sheet

    copy_proj = Project.model_validate(project.model_dump(mode="json"))
    block = copy_proj.properties.get("convert_standard") or {}
    mp = block.get("multipage") or {}
    kept_set = set(mp.get("kept_sheets") or [])
    consolidated_from = list(mp.get("consolidated_from") or [])
    sheet_order = list(mp.get("sheet_order") or [])
    split_map = mp.get("split_nema_sheets") or {}

    by_existing = {s.id: s for s in copy_proj.sheets if s.id not in kept_set}
    restored_sheets = {
        sid: Sheet.model_validate(sdata)
        for sid, sdata in split_map.items()
        if isinstance(sdata, dict)
    }
    new_sheets = []
    seen: set[str] = set()
    for sid in sheet_order:
        if sid in restored_sheets and sid not in seen:
            new_sheets.append(restored_sheets[sid])
            seen.add(sid)
        elif sid in by_existing and sid not in seen:
            new_sheets.append(by_existing[sid])
            seen.add(sid)
    for sid in consolidated_from:
        if sid in restored_sheets and sid not in seen:
            new_sheets.append(restored_sheets[sid])
            seen.add(sid)
    for s in copy_proj.sheets:
        if s.id not in kept_set and s.id not in seen:
            new_sheets.append(s)
            seen.add(s.id)
    if new_sheets:
        copy_proj.sheets = new_sheets
    if isinstance(block, dict):
        block.pop("multipage", None)
    _sync_cable_wire_numbers(copy_proj)
    return copy_proj


def _build_conversion_plan(
    session: Any,
    std: str,
    *,
    sheets: list[str] | None = None,
    out: str | Path | None = None,
    workspace: str | Path | None = None,
    keep_numbers: bool = False,
    wire_mode: str = "line_ref",
    unconsolidate_on_start: bool = False,
    mode: str = "rules_only",
    ai_assist: bool = False,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    project: Project = session.project
    from panelcad.core.migrations import migrate_legacy_nema_overload_pins

    migrate_legacy_nema_overload_pins(project)
    if sheets is None:
        sheet_ids = [sheet.id for sheet in project.sheets]
    else:
        sheet_ids = [str(item) for item in sheets if str(item).strip()]
        if not sheet_ids:
            raise ValueError("no sheets selected")
        for sid in sheet_ids:
            try:
                project.sheet(sid)
            except KeyError as exc:
                raise ValueError(f"no sheet '{sid}'") from exc
    whole = set(sheet_ids) == {sheet.id for sheet in project.sheets}
    source_standards = [sheet_drawing_standard(project, project.sheet(sid)) for sid in sheet_ids]
    if source_standards and all(item == source_standards[0] for item in source_standards):
        source_standard = source_standards[0]
    else:
        source_standard = sheet_drawing_standard(project, None)
    dest = Path(out) if out else _default_out(getattr(session, "path", None), std, project.name)
    _refuse_source(getattr(session, "path", None), dest)
    ws_path = Path(workspace) if workspace else _workspace_for(dest)
    eff_mode = _normalize_mode(
        mode,
        ai_assist=ai_assist,
        ai_backend=ai_backend if ai_backend is not None else getattr(session, "_convert_ai_backend", None),
    )
    active_backend: ConversionAIBackend | None = None
    if eff_mode == "ai_assisted":
        active_backend = resolve_ai_backend(
            ai_backend if ai_backend is not None else getattr(session, "_convert_ai_backend", None),
            mode=eff_mode,
            ai_assist=True,
        )
        _WS_AI_BACKENDS[str(ws_path)] = active_backend
    planned_ai_decisions: list[dict[str, Any]] = []
    tag_map, bumps = _plan_tags(
        session,
        std,
        sheet_ids,
        keep_numbers=keep_numbers,
        ai_backend=active_backend,
        confidence_threshold=confidence_threshold,
        ai_decisions_out=planned_ai_decisions,
    )
    tags_chunk: dict[str, Any] = {
        "id": "tags",
        "kind": "tags",
        "sheet": "",
        "status": "pending",
        "tag_map": tag_map,
        "tag_bumps": bumps,
        "issues": [],
        "suggestion": "",
    }
    if planned_ai_decisions:
        tags_chunk["planned_ai_decisions"] = planned_ai_decisions
    chunks: list[dict[str, Any]] = [tags_chunk]
    for sid in sheet_ids:
        sheet = project.sheet(sid)
        members = [comp.id for comp in sheet.components]
        chunks.append(
            {
                "id": f"{sid}:symbols",
                "kind": "symbols",
                "sheet": sid,
                "status": "pending",
                "members": members,
                "issues": [],
                "suggestion": "",
                "pin_rewrites": [],
            }
        )
        parts = parts_on_sheet(session, sheet)
        if _wants_layout(sheet, parts, std):
            chunks.append(
                {
                    "id": f"{sid}:layout",
                    "kind": "layout",
                    "sheet": sid,
                    "status": "pending",
                    "issues": [],
                    "suggestion": "",
                    "rail": {},
                }
            )
    ws: dict[str, Any] = {
        "version": 1,
        "path": str(ws_path),
        "source_path": str(session.path) if getattr(session, "path", None) else "",
        "out_path": str(dest),
        "target": std,
        "source_standard": source_standard,
        "sheets": sheet_ids,
        "whole_project": whole,
        "keep_numbers": bool(keep_numbers),
        "wire_mode": _normalize_wire_mode(wire_mode),
        "chunks": chunks,
        "source_project": project.model_dump(mode="json"),
        "working_project": None,
        "unconsolidate_on_start": bool(unconsolidate_on_start),
        "unmapped_preview": _preview_unmapped(session, sheet_ids, std),
    }
    if eff_mode == "ai_assisted":
        ws["mode"] = "ai_assisted"
        ws["ai_assist"] = True
        ws["confidence_threshold"] = float(confidence_threshold)
        serialized_backend = _serialize_ai_backend(active_backend)
        if serialized_backend is not None:
            ws["ai_backend_config"] = serialized_backend
    _save(ws)
    session._convert_workspace = ws_path
    return _public(ws)


def next_chunk(
    session: Any,
    workspace: str | Path | None = None,
    *,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Convert the next pending chunk and save the workspace."""

    ws = _load(_ws_path(session, workspace))
    if ai_backend is not None:
        ws["mode"] = "ai_assisted"
        ws["ai_assist"] = True
        ws["confidence_threshold"] = float(confidence_threshold)
        _WS_AI_BACKENDS[str(ws["path"])] = resolve_ai_backend(
            ai_backend, mode="ai_assisted", ai_assist=True
        )
    _resume_working(session, ws)
    chunk = next((item for item in ws["chunks"] if item["status"] == "pending"), None)
    if chunk is None:
        _write_out(session, ws)
        payload = _public(ws)
        payload["done"] = True
        payload["chunk"] = None
        return payload
    _execute(session, ws, chunk)
    chunk["status"] = "done"
    _stamp_working(session, ws)
    _save(ws)
    _write_out(session, ws)
    payload = _public(ws)
    payload["done"] = not any(item["status"] == "pending" for item in ws["chunks"])
    payload["chunk"] = _chunk_public(chunk)
    return payload


def apply_conversion(
    session: Any,
    workspace: str | Path | None = None,
    *,
    out: str | Path | None = None,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Run every pending chunk. Writes the save-as project when finished."""

    ws = _load(_ws_path(session, workspace))
    if ai_backend is not None:
        ws["mode"] = "ai_assisted"
        ws["ai_assist"] = True
        ws["confidence_threshold"] = float(confidence_threshold)
        _WS_AI_BACKENDS[str(ws["path"])] = resolve_ai_backend(
            ai_backend, mode="ai_assisted", ai_assist=True
        )
    if out:
        dest = Path(out)
        _refuse_source(ws.get("source_path") or getattr(session, "path", None), dest)
        ws["out_path"] = str(dest)
    _resume_working(session, ws)
    for chunk in ws["chunks"]:
        if chunk["status"] != "pending":
            continue
        _execute(session, ws, chunk)
        chunk["status"] = "done"
        _stamp_working(session, ws)
        _save(ws)
    from panelcad.core.terminal_strip import reconcile_panel_strips

    if reconcile_panel_strips(session.project, session.catalog):
        _stamp_working(session, ws)
        _save(ws)
    _write_out(session, ws)
    payload = _public(ws)
    payload["done"] = True
    return payload


def convert_standard(
    session: Any,
    target: str,
    *,
    sheets: list[str] | None = None,
    out: str | Path | None = None,
    workspace: str | Path | None = None,
    keep_numbers: bool = False,
    wire_mode: str = "line_ref",
    mode: str = "rules_only",
    ai_assist: bool = False,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Plan and apply in one call."""

    planned = conversion_plan(
        session,
        target,
        sheets=sheets,
        out=out,
        workspace=workspace,
        keep_numbers=keep_numbers,
        wire_mode=wire_mode,
        mode=mode,
        ai_assist=ai_assist,
        ai_backend=ai_backend,
        confidence_threshold=confidence_threshold,
    )
    return apply_conversion(
        session,
        planned["workspace"],
        out=planned["out_path"],
        ai_backend=ai_backend,
    )


def start_conversion(
    session: Any,
    target: str = "NEMA/ANSI",
    *,
    sheets: list[str] | None = None,
    out: str | Path | None = None,
    workspace: str | Path | None = None,
    keep_numbers: bool = False,
    wire_mode: str = "line_ref",
    mode: str = "rules_only",
    ai_assist: bool = False,
    ai_backend: Any = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    plan_only: bool = False,
) -> dict[str, Any]:
    """Start an IEC <-> NEMA conversion (either plan-only or full apply)."""

    if plan_only:
        return conversion_plan(
            session,
            target,
            sheets=sheets,
            out=out,
            workspace=workspace,
            keep_numbers=keep_numbers,
            wire_mode=wire_mode,
            mode=mode,
            ai_assist=ai_assist,
            ai_backend=ai_backend,
            confidence_threshold=confidence_threshold,
        )
    return convert_standard(
        session,
        target,
        sheets=sheets,
        out=out,
        workspace=workspace,
        keep_numbers=keep_numbers,
        wire_mode=wire_mode,
        mode=mode,
        ai_assist=ai_assist,
        ai_backend=ai_backend,
        confidence_threshold=confidence_threshold,
    )


class ConversionEngine:
    """Stateful helper wrapping chunked IEC <-> NEMA conversion with optional AI advisor."""

    def __init__(
        self,
        session: Any = None,
        target: str = "NEMA/ANSI",
        *,
        out: str | Path | None = None,
        workspace: str | Path | None = None,
        wire_mode: str = "line_ref",
        mode: str = "rules_only",
        ai_assist: bool = False,
        ai_backend: Any = None,
        confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    ) -> None:
        self.session = session
        self.target = target
        self.out = out
        self.workspace = workspace
        self.wire_mode = _normalize_wire_mode(wire_mode)
        self.mode = _normalize_mode(mode, ai_assist=ai_assist, ai_backend=ai_backend)
        self.ai_assist = self.mode == "ai_assisted"
        self.ai_backend = ai_backend
        self.confidence_threshold = float(confidence_threshold)

    def plan(
        self,
        target: str | None = None,
        *,
        sheets: list[str] | None = None,
        out: str | Path | None = None,
        workspace: str | Path | None = None,
        resume: str | Path | None = None,
        keep_numbers: bool = False,
        wire_mode: str | None = None,
    ) -> dict[str, Any]:
        return conversion_plan(
            self.session,
            target or self.target,
            sheets=sheets,
            out=out or self.out,
            workspace=workspace or self.workspace,
            resume=resume,
            keep_numbers=keep_numbers,
            wire_mode=wire_mode or self.wire_mode,
            mode=self.mode,
            ai_assist=self.ai_assist,
            ai_backend=self.ai_backend,
            confidence_threshold=self.confidence_threshold,
        )

    def convert(
        self,
        target: str | None = None,
        *,
        sheets: list[str] | None = None,
        out: str | Path | None = None,
        workspace: str | Path | None = None,
        keep_numbers: bool = False,
        wire_mode: str | None = None,
    ) -> dict[str, Any]:
        return convert_standard(
            self.session,
            target or self.target,
            sheets=sheets,
            out=out or self.out,
            workspace=workspace or self.workspace,
            keep_numbers=keep_numbers,
            wire_mode=wire_mode or self.wire_mode,
            mode=self.mode,
            ai_assist=self.ai_assist,
            ai_backend=self.ai_backend,
            confidence_threshold=self.confidence_threshold,
        )

    start = convert
    run = convert

    def resolve_decision(
        self,
        decision: Any,
        resolution: str = "accept",
        chosen_option: str | None = None,
        *,
        workspace: str | Path | dict[str, Any] | None = None,
        out: str | Path | None = None,
    ) -> dict[str, Any]:
        return resolve_conversion_decision(
            self.session,
            decision,
            resolution,
            chosen_option,
            workspace=workspace,
            out=out,
            target=self.target,
        )

    start_conversion = convert

    def next_chunk(self, workspace: str | Path | None = None) -> dict[str, Any]:
        return next_chunk(self.session, workspace)

    def apply(self, workspace: str | Path | None = None, *, out: str | Path | None = None) -> dict[str, Any]:
        return apply_conversion(self.session, workspace, out=out, ai_backend=self.ai_backend)

    def accept(self, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
        return accept_chunk(self.session, chunk_id, workspace)

    def revert(self, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
        return revert_chunk(self.session, chunk_id, workspace)

    def rerun(self, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
        return rerun_chunk(self.session, chunk_id, workspace)

    def review(self, workspace: str | Path | None = None) -> dict[str, Any]:
        return review(self.session, workspace)


def accept_chunk(session: Any, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
    ws = _load(_ws_path(session, workspace))
    chunk = _chunk(ws, chunk_id)
    if chunk["status"] not in {"done", "accepted"}:
        raise ValueError(f"chunk {chunk_id} is not ready to accept")
    chunk["status"] = "accepted"
    sync_project_conversion_decisions(session.project, ws)
    _stamp_working(session, ws)
    _save(ws)
    if ws.get("out_written") and ws.get("out_path"):
        dest = Path(ws["out_path"])
        if dest.is_file():
            session.save(dest)
            ws["out_written"] = {"path": str(dest), "sha256": _file_hash(dest)}
            _save(ws)
    return _public(ws)


def revert_chunk(session: Any, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
    """Drop this chunk and anything that depends on it, then rebuild from the plan."""

    ws = _load(_ws_path(session, workspace))
    chunk = _chunk(ws, chunk_id)
    for dep in _dependents(ws, chunk):
        if dep["status"] in {"done", "accepted"}:
            dep["status"] = "pending"
    before = json.loads(json.dumps(ws))
    chunk["status"] = "reverted"
    _rebuild(session, ws)
    if not any(item.get("status") == "pending" for item in ws["chunks"]):
        # A revert that leaves nothing pending is checked before anything is
        # written or removed. A block refuses this revert only: the workspace
        # stays as it was and the caller's undo step puts the drawing back.
        from panelcad.convert.from_to_check import RevertRefused

        report = connection_report(session, ws)
        if not report["ok"]:
            _save(before)
            raise RevertRefused(report, chunk_id=str(chunk_id))
    sync_project_conversion_decisions(session.project, ws)
    _stamp_working(session, ws)
    _save(ws)
    _write_out(session, ws)
    return _public(ws)


def rerun_chunk(session: Any, chunk_id: str, workspace: str | Path | None = None) -> dict[str, Any]:
    """Replay earlier chunks from the saved source, then run this chunk again."""

    ws = _load(_ws_path(session, workspace))
    chunk = _chunk(ws, chunk_id)
    dependents = _dependents(ws, chunk)
    previous = {item["id"]: item["status"] for item in dependents}
    for dep in dependents:
        dep["status"] = "pending"
    chunk["status"] = "pending"
    _rebuild(session, ws)
    _execute(session, ws, chunk)
    chunk["status"] = "done"
    for dep in dependents:
        if previous.get(dep["id"]) in {"done", "accepted"}:
            _execute(session, ws, dep)
            dep["status"] = previous[dep["id"]]
    _stamp_working(session, ws)
    _save(ws)
    _write_out(session, ws)
    return _public(ws)


def review(session: Any, workspace: str | Path | None = None) -> dict[str, Any]:
    ws = _load(_ws_path(session, workspace))
    return _public(ws)


def _wants_layout(sheet: Any, parts: list[Any], target: str) -> bool:
    if is_power_sheet(sheet, parts):
        return False
    if not needs_column_or_ladder(sheet, parts):
        return False
    # PLC I/O keeps a horizontal ladder. Its rails are the control pair
    # (L+/0V or 24V/0V, and X1/X2 for AC in both standards). Style alone
    # cannot tell a finished conversion from one that still needs those rails.
    if rail_kind(sheet, parts) == "io":
        return True
    style = str(getattr(sheet, "drawing_style", "") or "")
    if target_standard(target) == "IEC":
        return style != "iec"
    return style != "ladder"


def _execute(session: Any, ws: dict[str, Any], chunk: dict[str, Any]) -> None:
    kind = chunk["kind"]
    if kind == "tags":
        _apply_tags(session, ws, chunk)
    elif kind == "symbols":
        _apply_symbols(session, ws, chunk)
    elif kind == "layout":
        _apply_layout(session, ws, chunk)
    else:
        raise ValueError(f"unknown chunk kind '{kind}'")
    _refresh_xref(session)
    sync_project_conversion_decisions(session.project, ws)


def _apply_tags(session: Any, ws: dict[str, Any], chunk: dict[str, Any]) -> None:
    from panelcad.core.terminal_strip import _purge_stale_terminal_furniture

    _purge_stale_terminal_furniture(session.project, session.catalog)
    mapping = {str(old): str(new) for old, new in (chunk.get("tag_map") or {}).items() if old != new}
    _rename_all(session.project, mapping)
    prev = session.project.properties.get("convert_standard")
    prev_target = ""
    if isinstance(prev, dict) and prev.get("target"):
        try:
            prev_target = target_standard(str(prev.get("target")))
        except ValueError:
            prev_target = ""
    prev_rails: dict[str, Any] = {}
    if isinstance(prev, dict) and isinstance(prev.get("rails"), dict):
        same_target = bool(prev_target) and prev_target == target_standard(ws["target"])
        for sh_id, sh_rail in prev["rails"].items():
            if not isinstance(sh_rail, dict):
                continue
            copied_rail = dict(sh_rail)
            if same_target:
                copied_rail.pop("wire_numbers", None)
            prev_rails[str(sh_id)] = copied_rail
    prev_positions: dict[str, Any] = {}
    if isinstance(prev, dict) and isinstance(prev.get("positions"), dict):
        for sh_id, sh_pos in prev["positions"].items():
            if not isinstance(sh_pos, dict):
                continue
            comp_pos = dict(sh_pos.get("components") or {})
            remapped_comp_pos = dict(comp_pos)
            for old_ref, new_ref in mapping.items():
                if old_ref in comp_pos:
                    remapped_comp_pos[new_ref] = comp_pos[old_ref]
            prev_positions[str(sh_id)] = {
                "components": remapped_comp_pos,
                "wires": dict(sh_pos.get("wires") or {}),
            }
    session.project.properties["convert_standard"] = {
        "source": ws["source_standard"],
        "target": ws["target"],
        "tag_map": dict(chunk.get("tag_map") or {}),
        "rails": prev_rails,
        "positions": prev_positions,
    }
    if ws.get("whole_project"):
        session.project.title_block.standard = ws["target"]
    issues = [
        {
            "flag": "tag_collision",
            "detail": (
                f"{row['from']} could not take the next number, so it is now {row['to']}. "
                "Another device on the drawing already uses that number."
            ),
            "ref": row["from"],
        }
        for row in (chunk.get("tag_bumps") or [])
        if str(row.get("from") or "") != str(row.get("to") or "")
    ]
    if _is_ai_enabled(ws):
        ai_backend = _resolve_ws_ai_backend(session, ws)
        threshold = float(ws.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD) or DEFAULT_CONFIDENCE_THRESHOLD)
        ai_decs = list(chunk.get("planned_ai_decisions") or [])
        note_decs = reword_sheet_notes(
            session.project,
            ws["target"],
            backend=ai_backend,
            confidence_threshold=threshold,
            apply=True,
            chunk="tags",
            sheets=ws.get("sheets"),
        )
        ai_decs.extend(d.to_dict() for d in note_decs)
        chunk["ai_decisions"] = ai_decs
    chunk["issues"] = issues
    chunk["suggestion"] = suggest_cleanup(issues)
    chunk["decisions"] = [d.to_dict() for d in decisions_for_tags_chunk(session, ws, chunk)]


def _apply_symbols(session: Any, ws: dict[str, Any], chunk: dict[str, Any]) -> None:
    sheet = session.sheet(chunk["sheet"])
    sheet.standard = ws["target"]
    chunk.pop("rail", None)
    tag_map = _active_tag_map(ws)
    wanted = {tag_map.get(ref, ref) for ref in (chunk.get("members") or [])}
    issues: list[dict[str, Any]] = []
    rewrites: list[dict[str, str]] = []
    if _is_ai_enabled(ws):
        chunk["ai_decisions"] = []
    for page in session.project.sheets:
        if page.id != sheet.id and page.kind not in _LAYOUT_KINDS:
            continue
        for comp in list(page.components):
            if comp.id not in wanted:
                continue
            _swap_one(session, comp, page, ws["target"], issues, rewrites, ws=ws, chunk=chunk)
    _assign_iec_family_contact_slots(session.project, ws["target"], wanted)
    block_before_rails = session.project.properties.get("convert_standard")
    prior_sheet_rail = (
        dict((block_before_rails.get("rails") or {}).get(sheet.id) or {})
        if isinstance(block_before_rails, dict)
        else {}
    )
    _apply_ladder_only_rails(session, ws, chunk, sheet)
    _apply_sheet_wire_numbers_for_chunk(session, ws, chunk, sheet, prior_rail=prior_sheet_rail)
    _rebuild_power_routes(session, sheet)
    has_layout = any(
        c.get("kind") == "layout" and c.get("sheet") == sheet.id
        for c in (ws.get("chunks") or [])
    )
    if not has_layout and str(getattr(sheet, "kind", "") or "") not in _LAYOUT_KINDS:
        issues.extend(sheet_flags(session, sheet.id))
    chunk["issues"] = issues
    chunk["pin_rewrites"] = rewrites
    chunk["suggestion"] = suggest_cleanup(issues)
    chunk["decisions"] = [d.to_dict() for d in decisions_for_symbols_chunk(session, ws, chunk)]




def _apply_ladder_only_rails(session: Any, ws: dict[str, Any], chunk: dict[str, Any], sheet: Any) -> None:
    """Convert control rails on a ladder sheet that has no layout chunk (e.g. L+/0V <-> 24V/0V)."""

    has_layout = any(
        c.get("kind") == "layout" and c.get("sheet") == sheet.id
        for c in (ws.get("chunks") or [])
    )
    if has_layout:
        return
    if str(getattr(sheet, "kind", "") or "") in _LAYOUT_KINDS:
        return
    if is_power_sheet(sheet):
        _tidy_power_sheet(session, sheet)
        return
    std = target_standard(ws["target"])
    tb = getattr(session.project, "title_block", None)
    tb_hot = str(getattr(tb, "rail_hot", "") or "") if tb is not None else ""
    tb_ret = str(getattr(tb, "rail_return", "") or "") if tb is not None else ""
    s_hot = str(sheet.rail_hot or tb_hot)
    s_ret = str(sheet.rail_return or tb_ret)
    block = session.project.properties.get("convert_standard")
    stored = ((block.get("rails") or {}).get(sheet.id) or {}) if isinstance(block, dict) else {}
    wire_ends = {str(w.frm or "") for w in sheet.wires} | {str(w.to or "") for w in sheet.wires}
    if not isinstance(block, dict):
        block = {
            "source": ws["source_standard"],
            "target": ws["target"],
            "tag_map": _active_tag_map(ws),
            "rails": {},
        }
        session.project.properties["convert_standard"] = block
    is_ladder = str(getattr(sheet, "drawing_style", "") or "") == "ladder"
    needs_rail = is_ladder and (
        (std == "NEMA/ANSI" and (s_hot == "L+" or s_ret == "M" or "L+" in wire_ends or "M" in wire_ends))
        or (std == "IEC" and bool(stored))
    )
    if needs_rail:
        parts = parts_on_sheet(session, sheet)
        record = apply_sheet_rails(session, sheet.id, std, parts, columns=False)
        rails = dict(block.get("rails") or {})
        rails[sheet.id] = record
        block["rails"] = rails
        chunk["rail"] = record
    _tidy_non_layout_ladder_sheet(session, sheet, std, block)


_NEMA_WIRE_SKIP_TOKENS = frozenset(
    {
        "L1", "L2", "L3", "N", "PE", "GND", "24V", "+24V", "0V",
        "L+", "M", "X1", "X2", "H1", "H2", "COM", "T1", "T2", "T3", "U1", "V1",
    }
)


def _nema_skip_tokens(sheet: Any) -> frozenset[str]:
    if is_power_sheet(sheet):
        return _NEMA_WIRE_SKIP_TOKENS | {"W1"}
    return _NEMA_WIRE_SKIP_TOKENS


def _wire_touches_component(wire: Any, comp_id: str) -> bool:
    prefix = f"{comp_id}."
    for end in (wire.frm, wire.to):
        text = str(end or "")
        if text == comp_id or text.startswith(prefix):
            return True
    return False


def _project_wire_network_ids(project: Project, catalog: Any) -> dict[int, int]:
    """Map ``id(wire)`` across all non-layout sheets to its project-wide electrical network id."""

    from panelcad.core.electrical import symbol_role, terminal_lands
    from panelcad.core.wire_numbering import is_comms_wire, wire_networks
    from panelcad.core.xref import is_offpage_component, offpage_from_match, offpage_partner

    parent: dict[int, int] = {}

    def find(item: int) -> int:
        root = parent.setdefault(item, item)
        while parent[root] != root:
            parent[root] = parent[parent[root]]
            root = parent[root]
        parent[item] = root
        return root

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for items in wire_networks(project, catalog):
        if not items:
            continue
        head = id(items[0][1])
        find(head)
        for _item_sheet, wire in items[1:]:
            union(head, id(wire))

    for sh in project.sheets:
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        for wire in sh.wires:
            find(id(wire))

    def _device_of(comp: Any) -> Any:
        if catalog is None:
            return None
        return catalog.devices.get(comp.library_id)

    def _attached_wires(sh: Any, comp_id: str) -> list[Any]:
        return [
            wire
            for wire in sh.wires
            if not is_comms_wire(sh, wire, catalog) and _wire_touches_component(wire, comp_id)
        ]

    offpages: list[tuple[Any, Any]] = []
    sheet_map: dict[str, Any] = {}
    term_side_wires: dict[tuple[str, str], list[tuple[str, Any]]] = {}
    for sh in project.sheets:
        kind = str(getattr(sh, "kind", "") or "")
        if kind in _LAYOUT_KINDS or kind == "terminal":
            continue
        sheet_map[sh.id] = sh
        for comp in sh.components:
            dev = _device_of(comp)
            if is_offpage_component(comp, dev):
                offpages.append((sh, comp))
                continue
            if dev is not None and symbol_role(dev) == "terminal":
                internal, external = terminal_lands(sh, comp, dev)
                for side, side_wires in (("internal", internal), ("external", external)):
                    for wire in side_wires:
                        if not is_comms_wire(sh, wire, catalog):
                            term_side_wires.setdefault((comp.id, side), []).append((sh.id, wire))

    by_link: dict[str, list[tuple[Any, Any]]] = {}
    for sh, comp in offpages:
        link = str((comp.properties or {}).get("link") or "").strip()
        if link:
            by_link.setdefault(link, []).append((sh, comp))

    candidate_pairs: list[tuple[Any, Any, Any, Any]] = []
    for sh, comp in offpages:
        props = comp.properties or {}
        if catalog is not None:
            for matched in (
                offpage_from_match(project, catalog, sh, comp),
                offpage_partner(project, catalog, sh, comp),
            ):
                if matched is not None and matched[0].id != sh.id:
                    candidate_pairs.append((sh, comp, matched[0], matched[1]))
        dest_sid = str(props.get("dest_sheet") or "").strip()
        dest_ref = str(props.get("dest_ref") or "").strip()
        if dest_sid and dest_sid != sh.id and dest_ref and dest_sid in sheet_map:
            dest_sheet = sheet_map[dest_sid]
            for other in dest_sheet.components:
                if other.id == dest_ref and is_offpage_component(other, _device_of(other)):
                    candidate_pairs.append((sh, comp, dest_sheet, other))
        if dest_sid and dest_sid != sh.id and dest_sid in sheet_map:
            dest_sheet = sheet_map[dest_sid]
            tag = str(props.get("tag") or "").strip()
            for other in dest_sheet.components:
                if not is_offpage_component(other, _device_of(other)):
                    continue
                oprops = other.properties or {}
                if str(oprops.get("dest_sheet") or "").strip() != sh.id:
                    continue
                otag = str(oprops.get("tag") or "").strip()
                if (tag and otag and tag == otag) or (other.id == comp.id):
                    candidate_pairs.append((sh, comp, dest_sheet, other))

    for members in by_link.values():
        if len(members) < 2:
            continue
        for idx, (sh_a, comp_a) in enumerate(members):
            for sh_b, comp_b in members[idx + 1 :]:
                if sh_a.id != sh_b.id:
                    candidate_pairs.append((sh_a, comp_a, sh_b, comp_b))

    for sh_a, comp_a, sh_b, comp_b in candidate_pairs:
        wires_a = _attached_wires(sh_a, comp_a.id)
        wires_b = _attached_wires(sh_b, comp_b.id)
        if not wires_a or not wires_b:
            continue
        head = id(wires_a[0])
        for wire in wires_a[1:]:
            union(head, id(wire))
        for wire in wires_b:
            union(head, id(wire))

    for entries in term_side_wires.values():
        if len({sid for sid, _w in entries}) < 2:
            continue
        head = id(entries[0][1])
        for _sid, wire in entries[1:]:
            union(head, id(wire))

    root_to_idx: dict[int, int] = {}
    net_of: dict[int, int] = {}
    for sh in project.sheets:
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        for wire in sh.wires:
            wid = id(wire)
            root = find(wid)
            net_idx = root_to_idx.get(root)
            if net_idx is None:
                net_idx = len(root_to_idx)
                root_to_idx[root] = net_idx
            net_of[wid] = net_idx
    return net_of


def _converted_sheet_wire_maps(
    ws: dict[str, Any],
    current_sheet_id: str,
) -> dict[str, dict[str, str]]:
    """Return ``sheet_id -> {new_num: old_num}`` for other sheets already converted in ``ws``."""

    done_maps: dict[str, dict[str, str]] = {}
    for item in ws.get("chunks") or []:
        if item.get("status") not in {"done", "accepted"}:
            continue
        if item.get("kind") not in {"symbols", "layout"}:
            continue
        sid = str(item.get("sheet") or "")
        if not sid or sid == current_sheet_id:
            continue
        wn_map = done_maps.setdefault(sid, {})
        rail = item.get("rail")
        if isinstance(rail, dict) and isinstance(rail.get("wire_numbers"), dict):
            for new_k, old_v in rail["wire_numbers"].items():
                new_s = str(new_k or "").strip()
                old_s = str(old_v or "").strip()
                if new_s and old_s:
                    wn_map[new_s] = old_s
    return done_maps


def _pending_stored_wire_maps(
    session: Any,
    sheet_id: str,
    stored_rails: dict[str, Any] | None,
    done_sheets: set[str],
    selected_sheets: set[str],
) -> dict[str, dict[str, str]]:
    """Return ``sheet_id -> {cur_num: orig_num}`` from prior conversion metadata for unconverted sheets."""

    result: dict[str, dict[str, str]] = {}
    block = session.project.properties.get("convert_standard")
    all_rails = (block.get("rails") or {}) if isinstance(block, dict) else {}
    for sh in session.project.sheets:
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        if sh.id in done_sheets or sh.id not in selected_sheets:
            continue
        raw_rail = stored_rails if sh.id == sheet_id else all_rails.get(sh.id)
        raw_wn = raw_rail.get("wire_numbers") if isinstance(raw_rail, dict) else None
        if isinstance(raw_wn, dict) and raw_wn:
            cleaned = {
                str(k).strip(): str(v).strip()
                for k, v in raw_wn.items()
                if str(k).strip() and str(v).strip()
            }
            if cleaned:
                result[sh.id] = cleaned
    return result


def _number_conflicts(
    candidate: str,
    old_num: str,
    my_net: int,
    reverse_map: dict[str, str],
    owners: dict[str, set[int]],
) -> bool:
    """True if assigning ``candidate`` to ``(my_net, old_num)`` would collide with another circuit."""

    if candidate in reverse_map and reverse_map[candidate] != old_num:
        return True
    existing = owners.get(candidate.upper())
    if not existing:
        return False
    return any(net_id != my_net for net_id in existing)


def _next_free_iec_wire_number(
    orig: str,
    sheet_idx: int,
    old_num: str,
    my_net: int,
    reverse_map: dict[str, str],
    owners: dict[str, set[int]],
) -> str:
    """Pick the next collision-free IEC-style wire number near ``orig``."""

    match = re.match(r"^(.*?)(\d+)$", orig)
    if match:
        prefix, digits = match.group(1), match.group(2)
        width = len(digits) if len(digits) > 1 and digits.startswith("0") else 0
        num = int(digits) + 1
        while True:
            cand = f"{prefix}{num:0{width}d}" if width else f"{prefix}{num}"
            if not _number_conflicts(cand, old_num, my_net, reverse_map, owners):
                return cand
            num += 1
    n = 1
    while True:
        cand = f"{sheet_idx}-{n}"
        if not _number_conflicts(cand, old_num, my_net, reverse_map, owners):
            return cand
        n += 1


def _convert_sheet_wire_numbers(
    session: Any,
    ws: dict[str, Any],
    sheet: Any,
    record: dict[str, Any],
    *,
    stored_rails: dict[str, Any] | None = None,
) -> None:
    """Convert or preserve wire numbers on ``sheet`` according to ``ws['wire_mode']``."""

    w_mode = _normalize_wire_mode(str(ws.get("wire_mode") or "line_ref"))
    if w_mode == "keep":
        return
    if str(getattr(sheet, "kind", "") or "") in _LAYOUT_KINDS:
        return
    std = target_standard(ws["target"])
    sheet_idx = next(
        (i + 1 for i, s in enumerate(session.project.sheets) if s.id == sheet.id),
        1,
    )
    net_of = _project_wire_network_ids(session.project, getattr(session, "catalog", None))
    done_maps = _converted_sheet_wire_maps(ws, sheet.id)
    done_sheets = set(done_maps)
    selected_sheets = {str(s) for s in (ws.get("sheets") or []) if str(s).strip()}
    if not selected_sheets:
        selected_sheets = {s.id for s in session.project.sheets}
    selected_sheets.add(sheet.id)

    locked_net_nums: set[tuple[int, str]] = set()
    for sh in session.project.sheets:
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        for wire in sh.wires:
            raw = str(wire.number or "").strip()
            if raw and getattr(wire, "number_locked", False):
                locked_net_nums.add((net_of[id(wire)], raw))

    reverse_wn: dict[str, str] = dict(record.get("wire_numbers") or {})
    local_forward: dict[str, str] = {
        str(old_v).strip(): str(new_k).strip()
        for new_k, old_v in reverse_wn.items()
        if str(new_k).strip() and str(old_v).strip()
    }
    assigned: dict[tuple[int, str], str] = {}
    owners: dict[str, set[int]] = {}

    for sh in session.project.sheets:
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        if sh.id in done_sheets:
            sh_rev_wn = done_maps[sh.id]
            for wire in sh.wires:
                raw = str(wire.number or "").strip()
                if not raw:
                    continue
                net_id = net_of[id(wire)]
                owners.setdefault(raw.upper(), set()).add(net_id)
                if not getattr(wire, "number_locked", False) and raw in sh_rev_wn:
                    orig_num = sh_rev_wn[raw]
                    if orig_num and orig_num != raw:
                        assigned.setdefault((net_id, orig_num), raw)
        elif sh.id not in selected_sheets:
            for wire in sh.wires:
                raw = str(wire.number or "").strip()
                if not raw:
                    continue
                owners.setdefault(raw.upper(), set()).add(net_of[id(wire)])

    if std == "IEC":
        pending_stored_maps = _pending_stored_wire_maps(
            session, sheet.id, stored_rails, done_sheets, selected_sheets
        )
        net_stored_target: dict[tuple[int, str], str] = {}
        for sh in session.project.sheets:
            if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
                continue
            if sh.id in done_sheets or sh.id not in selected_sheets:
                continue
            sh_stored = pending_stored_maps.get(sh.id) or {}
            if not sh_stored:
                continue
            for wire in sh.wires:
                raw = str(wire.number or "").strip()
                if not raw:
                    continue
                net_id = net_of[id(wire)]
                if getattr(wire, "number_locked", False) or (net_id, raw) in locked_net_nums:
                    continue
                orig = sh_stored.get(raw, "")
                if orig and orig != raw:
                    net_stored_target.setdefault((net_id, raw), orig)

        if not assigned and not net_stored_target and not local_forward:
            return

        for sh in session.project.sheets:
            if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
                continue
            if sh.id in done_sheets or sh.id not in selected_sheets:
                continue
            sh_stored = pending_stored_maps.get(sh.id) or {}
            for wire in sh.wires:
                raw = str(wire.number or "").strip()
                if not raw:
                    continue
                net_id = net_of[id(wire)]
                if getattr(wire, "number_locked", False) or (net_id, raw) in locked_net_nums:
                    owners.setdefault(raw.upper(), set()).add(net_id)
                    continue
                if (net_id, raw) in assigned:
                    owners.setdefault(assigned[(net_id, raw)].upper(), set()).add(net_id)
                    continue
                if sh.id == sheet.id and raw in local_forward:
                    owners.setdefault(local_forward[raw].upper(), set()).add(net_id)
                    continue
                orig = sh_stored.get(raw) or net_stored_target.get((net_id, raw), "")
                if not orig or orig == raw:
                    owners.setdefault(raw.upper(), set()).add(net_id)

        cur_stored = pending_stored_maps.get(sheet.id) or {}
        for wire in sheet.wires:
            if getattr(wire, "number_locked", False):
                continue
            cur = str(wire.number or "").strip()
            if not cur:
                continue
            net_id = net_of[id(wire)]
            if (net_id, cur) in locked_net_nums:
                continue
            reused = assigned.get((net_id, cur))
            if reused:
                reverse_wn[reused] = cur
                owners.setdefault(reused.upper(), set()).add(net_id)
                wire.number = reused
                continue
            if cur in local_forward:
                chosen = local_forward[cur]
                assigned[(net_id, cur)] = chosen
                owners.setdefault(chosen.upper(), set()).add(net_id)
                wire.number = chosen
                continue
            orig = cur_stored.get(cur) or net_stored_target.get((net_id, cur), "")
            if not orig or orig == cur:
                continue
            if _number_conflicts(orig, cur, net_id, reverse_wn, owners):
                orig = _next_free_iec_wire_number(orig, sheet_idx, cur, net_id, reverse_wn, owners)
            assigned[(net_id, cur)] = orig
            reverse_wn[orig] = cur
            owners.setdefault(orig.upper(), set()).add(net_id)
            wire.number = orig
        if reverse_wn:
            record["wire_numbers"] = reverse_wn
        return

    if std == "NEMA/ANSI":
        for sh_i, sh in enumerate(session.project.sheets, start=1):
            if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
                continue
            if sh.id in done_sheets or sh.id not in selected_sheets:
                continue
            sh_skip = _nema_skip_tokens(sh)
            for wire in sh.wires:
                raw = str(wire.number or "").strip()
                if not raw:
                    continue
                net_id = net_of[id(wire)]
                if (
                    getattr(wire, "number_locked", False)
                    or (net_id, raw) in locked_net_nums
                    or raw.upper() in sh_skip
                ):
                    owners.setdefault(raw.upper(), set()).add(net_id)
                    continue
                if (net_id, raw) in assigned:
                    owners.setdefault(assigned[(net_id, raw)].upper(), set()).add(net_id)
                    continue
                if sh.id == sheet.id and raw in local_forward:
                    owners.setdefault(local_forward[raw].upper(), set()).add(net_id)
                    continue
                cand = format_wire_number(raw, "NEMA/ANSI", sheet=sh_i, keep=False)
                if not cand or cand == raw:
                    owners.setdefault(raw.upper(), set()).add(net_id)

        cur_skip = _nema_skip_tokens(sheet)
        for wire in sheet.wires:
            if getattr(wire, "number_locked", False):
                continue
            old_num = str(wire.number or "").strip()
            if not old_num or old_num.upper() in cur_skip:
                continue
            net_id = net_of[id(wire)]
            if (net_id, old_num) in locked_net_nums:
                continue
            reused = assigned.get((net_id, old_num))
            if reused:
                reverse_wn[reused] = old_num
                owners.setdefault(reused.upper(), set()).add(net_id)
                wire.number = reused
                continue
            if old_num in local_forward:
                chosen = local_forward[old_num]
                assigned[(net_id, old_num)] = chosen
                owners.setdefault(chosen.upper(), set()).add(net_id)
                wire.number = chosen
                continue
            cand = format_wire_number(old_num, "NEMA/ANSI", sheet=sheet_idx, keep=False)
            if not cand or cand == old_num:
                continue
            if _number_conflicts(cand, old_num, net_id, reverse_wn, owners):
                base_digits = "".join(ch for ch in cand if ch.isdigit())
                base_n = int(base_digits) if base_digits else (sheet_idx * 100 + 1)
                while _number_conflicts(str(base_n), old_num, net_id, reverse_wn, owners):
                    base_n += 1
                cand = str(base_n)
            assigned[(net_id, old_num)] = cand
            reverse_wn[cand] = old_num
            owners.setdefault(cand.upper(), set()).add(net_id)
            wire.number = cand
        if reverse_wn:
            record["wire_numbers"] = reverse_wn


def _apply_sheet_wire_numbers_for_chunk(
    session: Any,
    ws: dict[str, Any],
    chunk: dict[str, Any],
    sheet: Any,
    *,
    prior_rail: dict[str, Any] | None = None,
) -> None:
    if str(getattr(sheet, "kind", "") or "") in _LAYOUT_KINDS:
        return
    block = session.project.properties.get("convert_standard")
    if not isinstance(block, dict):
        block = {
            "source": ws["source_standard"],
            "target": ws["target"],
            "tag_map": _active_tag_map(ws),
            "rails": {},
        }
        session.project.properties["convert_standard"] = block
    rails = dict(block.get("rails") or {})
    stored_rail = dict(prior_rail) if prior_rail is not None else dict(rails.get(sheet.id) or {})
    has_layout = any(
        c.get("kind") == "layout" and c.get("sheet") == sheet.id
        for c in (ws.get("chunks") or [])
    )
    record = dict(chunk.get("rail") or {})
    _convert_sheet_wire_numbers(session, ws, sheet, record, stored_rails=stored_rail)
    if record:
        chunk["rail"] = record
        if not has_layout:
            rails[sheet.id] = record
            block["rails"] = rails
    elif not has_layout and stored_rail.get("wire_numbers"):
        cleaned = dict(stored_rail)
        cleaned.pop("wire_numbers", None)
        if cleaned:
            rails[sheet.id] = cleaned
        else:
            rails.pop(sheet.id, None)
        block["rails"] = rails
    _sync_cable_wire_numbers(
        session.project,
        sheet_id=sheet.id,
        forward_wn=_forward_wire_number_map(ws, record, stored_rails=stored_rail),
    )


def _tidy_power_sheet(session: Any, sheet: Any) -> None:
    """Ensure a 3-phase power sheet has no control ladder rails and de-crowd overlapping vertical feeders."""

    from panelcad.render.sheet import pin_world
    from panelcad.render.titleblock import title_block_rect, working_rect
    from panelcad.render.wire_labels import boxes_overlap
    from panelcad.render.wiring import clear_route_cache, component_obstacle

    wire_ends = {str(w.frm or "") for w in sheet.wires} | {str(w.to or "") for w in sheet.wires}
    hot = str(getattr(sheet, "rail_hot", "") or "")
    ret = str(getattr(sheet, "rail_return", "") or "")
    if str(getattr(sheet, "drawing_style", "") or "") in {"", "ladder", "iec", "schematic"}:
        if hot not in wire_ends and ret not in wire_ends:
            sheet.drawing_style = "freeform"  # type: ignore[assignment]
            sheet.rail_hot = ""
            sheet.rail_return = ""

    power_comps = [
        c
        for c in sheet.components
        if str(c.properties.get("role") or "") not in {"to", "from"}
        and "offpage" not in str(c.library_id or "").lower()
    ]
    if len(power_comps) < 2:
        return
    boxes: list[tuple[Any, tuple[float, float, float, float]]] = []
    for c in power_comps:
        try:
            boxes.append((c, component_obstacle(sheet, session.catalog, c, pad=0.0)))
        except Exception:
            return
    has_overlap = any(
        boxes_overlap(ba, bb, pad=-0.5)
        for i, (_ca, ba) in enumerate(boxes)
        for _cb, bb in boxes[i + 1 :]
    )
    if not has_overlap:
        return

    xs = [float(c.x) for c in power_comps]
    if max(xs) - min(xs) > 30.0:
        return

    ordered = sorted(boxes, key=lambda item: (float(item[0].y), float(item[0].x), item[0].id))
    anchor_comp = ordered[0][0]
    try:
        anchor_dev = session.catalog.get(anchor_comp.library_id)
        anchor_pxs = [
            pin_world(anchor_comp, p)[0]
            for p in anchor_dev.pins
            if p.side in {"top", "bottom"}
        ]
        anchor_mid_x = (min(anchor_pxs) + max(anchor_pxs)) * 0.5 if anchor_pxs else float(anchor_comp.x) + 20.0
    except Exception:
        anchor_mid_x = float(anchor_comp.x) + 20.0

    _wx, wy, _ww, _wh = working_rect(sheet)
    _tx, ty, _tw, _th = title_block_rect(sheet)
    heights = [float(b[3] - b[1]) for _c, b in ordered]
    total_h = sum(heights)
    avail_h = (ty - 1.5) - (wy + 7.0)
    gap = 3.0
    if total_h + gap * (len(ordered) - 1) > avail_h and len(ordered) > 1:
        gap = max(1.0, (avail_h - total_h) / (len(ordered) - 1))
    stack_h = total_h + gap * (len(ordered) - 1)
    cur_y = max(wy + 7.0, min(float(ordered[0][0].y), (ty - 1.5) - stack_h))

    for comp, box in ordered:
        h = float(box[3] - box[1])
        comp.y = round(cur_y, 1)
        try:
            dev = session.catalog.get(comp.library_id)
            local_xs = [float(p.x) for p in dev.pins if p.side in {"top", "bottom"}]
            if local_xs:
                local_mid = (min(local_xs) + max(local_xs)) * 0.5
                comp.x = round(anchor_mid_x - local_mid, 1)
        except Exception:
            pass
        cur_y += h + gap

    for wire in sheet.wires:
        wire.points = []
    clear_route_cache()


def _tidy_non_layout_ladder_sheet(session: Any, sheet: Any, std: str, block: dict[str, Any]) -> None:
    """De-crowd same-row symbols and clear backtracking waypoints on a non-layout ladder sheet."""

    from panelcad.core.geometry import Point
    from panelcad.core.ink import schematic_ink_rect
    from panelcad.render.sheet import pin_side_world, pin_world
    from panelcad.render.titleblock import title_block_rect, working_rect
    from panelcad.render.wiring import clear_route_cache

    pos_map = block.setdefault("positions", {})
    if std == "IEC":
        saved = pos_map.get(sheet.id)
        if isinstance(saved, dict):
            comp_saved = saved.get("components") or {}
            for comp in sheet.components:
                row = comp_saved.get(comp.id)
                if isinstance(row, dict):
                    comp.x = float(row.get("x", comp.x))
                    comp.y = float(row.get("y", comp.y))
                    comp.rotation = int(row.get("rotation", 0))  # type: ignore[assignment]
                    comp.scale = float(row.get("scale", 1.0))
            wire_saved = saved.get("wires") or {}
            for wire in sheet.wires:
                pts = wire_saved.get(wire.id)
                if isinstance(pts, list):
                    wire.points = [Point(x=float(p["x"]), y=float(p["y"])) for p in pts if isinstance(p, dict)]
            clear_route_cache()
        return

    if sheet.id not in pos_map:
        pos_map[sheet.id] = {
            "components": {
                comp.id: {
                    "x": float(comp.x),
                    "y": float(comp.y),
                    "rotation": int(comp.rotation or 0),
                    "scale": float(comp.scale or 1.0),
                }
                for comp in sheet.components
            },
            "wires": {
                wire.id: [{"x": float(pt.x), "y": float(pt.y)} for pt in (wire.points or [])]
                for wire in sheet.wires
            },
        }

    wx, wy, ww, _wh = working_rect(sheet)
    _tx, ty, _tw, _th = title_block_rect(sheet)
    from panelcad.core.ladder import RAIL_INSET
    from panelcad.core.layout import is_generated_io_sheet, is_io_sheet
    from panelcad.render.wiring import route_sheet_wires

    min_x = None
    max_ink_x = None
    min_y = None
    max_y = None
    for comp in sheet.components:
        try:
            dev = session.catalog.get(comp.library_id)
        except KeyError:
            continue
        ink = schematic_ink_rect(dev, comp.x, comp.y, comp.id, component=comp)
        min_x = ink[0] if min_x is None else min(min_x, ink[0])
        max_ink_x = ink[2] if max_ink_x is None else max(max_ink_x, ink[2])
        min_y = ink[1] if min_y is None else min(min_y, ink[1])
        max_y = ink[3] if max_y is None else max(max_y, ink[3])
    # Reserve the left NEMA rung-number margin (wx .. wx + RAIL_INSET) when
    # converting a non-ladder sheet whose components or left-margin wires sit
    # inside that strip. Hand-drawn I/O sheets anchor rung numbers clear of
    # their painted 24V supply bus in titleblock.nema_rung_number_anchor().
    hand_io = is_io_sheet(sheet) and not is_generated_io_sheet(sheet)
    min_left = min_x
    if not hand_io and min_left is not None:
        try:
            routes = route_sheet_wires(sheet, session.catalog, project=session.project)
            for pts in routes.values():
                for pt in pts:
                    min_left = min(min_left, float(pt.x))
        except (KeyError, ValueError, IndexError):
            pass
    target_left = wx + RAIL_INSET
    if min_left is not None and max_ink_x is not None and min_left < target_left - 0.1:
        max_dx = (wx + ww - 2.0) - max_ink_x
        if max_dx > 0.5:
            need_dx = target_left - min_left
            dx = round(min(max_dx, float(int(need_dx + 0.999))), 1)
            if dx > 0.0:
                for comp in sheet.components:
                    comp.x = round(float(comp.x) + dx, 1)
                for wire in sheet.wires:
                    if wire.points:
                        wire.points = [
                            Point(x=round(float(pt.x) + dx, 1), y=float(pt.y))
                            for pt in wire.points
                        ]
    if min_y is not None and max_y is not None:
        dy = 0.0
        if min_y < wy + 0.5:
            cand = float(int((wy + 1.0 - min_y) + 0.999))
            if max_y + cand <= ty - 2.0:
                dy = cand
        elif max_y > ty - 2.0:
            cand = -float(int((max_y - (ty - 2.0)) + 0.999))
            if min_y + cand >= wy + 0.5:
                dy = cand
        if dy != 0.0:
            for comp in sheet.components:
                comp.y = round(float(comp.y) + dy, 1)
            for wire in sheet.wires:
                if wire.points:
                    wire.points = [Point(x=float(pt.x), y=round(float(pt.y) + dy, 1)) for pt in wire.points]

    max_x = wx + ww - 20.0
    comps = sorted(sheet.components, key=lambda c: (float(c.x), float(c.y), c.id))
    for i, a in enumerate(comps):
        try:
            a_dev = session.catalog.get(a.library_id)
            a_w = float(getattr(a_dev, "schematic_width", 0.0) or 24.0)
        except KeyError:
            a_w = 24.0
        for b in comps[i + 1 :]:
            if abs(float(a.y) - float(b.y)) > 15.0:
                continue
            if float(b.x) < float(a.x) + a_w + 10.0:
                need_x = float(a.x) + a_w + 18.0
                if need_x <= max_x:
                    b.x = need_x

    for wire in sheet.wires:
        if not wire.points:
            continue
        frm = str(wire.frm or "")
        if "." not in frm:
            continue
        ref, pid = frm.split(".", 1)
        try:
            comp = sheet.component(ref)
            pin = session.catalog.get(comp.library_id).pin(pid)
        except (KeyError, ValueError):
            continue
        ax, ay = pin_world(comp, pin)
        side = pin_side_world(comp, pin)
        pt0 = wire.points[0]
        if (
            (side == "right" and float(pt0.x) < ax - 0.5)
            or (side == "left" and float(pt0.x) > ax + 0.5)
            or (side == "bottom" and float(pt0.y) < ay - 0.5)
            or (side == "top" and float(pt0.y) > ay + 0.5)
        ):
            wire.points = []
    clear_route_cache()


def _parent_is_timer(project: Project, comp_id: str) -> bool:
    parsed = parse_device_tag(comp_id)
    if parsed is None:
        return False
    base = f"{parsed[0]}{parsed[1]}"
    if parsed[0].upper() in {"KT", "TR", "T", "TD", "TDR"}:
        return True
    for sheet in project.sheets:
        for other in sheet.components:
            if other.id == base and "timer" in str(other.library_id or "").lower():
                return True
    return False


def _remap_contact_properties(project: Project, comp: Any, target: str) -> None:
    """Normalize contact terminals, pin_labels, and contact_no for the target standard."""

    lid = str(comp.library_id or "")
    is_contact = (
        lid.endswith((".aux_no", ".aux_nc", ".ol_contact"))
        or ".operators." in lid
    )
    if not is_contact:
        return
    std = target_standard(target)
    role = str(comp.properties.get("role") or "")
    delayed = str(comp.properties.get("delayed") or "").upper()
    is_nc = (
        lid.endswith((".aux_nc", ".pb_nc", ".estop", ".selector_nc"))
        or role == "tr_nc"
        or delayed == "NC"
    )
    state = "NC" if is_nc else "NO"
    if std == "NEMA/ANSI":
        if "terminals" in comp.properties:
            comp.properties["terminals"] = convert_contact_terminals(
                str(comp.properties["terminals"]),
                "NEMA/ANSI",
                state=state,
                delayed=delayed,
            )
        labels = comp.properties.get("pin_labels")
        if isinstance(labels, dict):
            comp.properties["pin_labels"] = convert_contact_pin_labels(
                labels,
                {},
                "NEMA/ANSI",
                state=state,
                delayed=delayed,
            )
        for key in ("contact_no", "contact_number"):
            if key in comp.properties:
                comp.properties[key] = convert_contact_number(
                    str(comp.properties[key]),
                    "NEMA/ANSI",
                    state=state,
                    delayed=delayed,
                )
        return

    # std == "IEC"
    if lid.endswith((".aux_no", ".aux_nc")) and (
        role in {"tr_nc", "tr_no"}
        or delayed in {"NC", "NO"}
        or comp.id.endswith(("-16", "-18"))
        or _parent_is_timer(project, comp.id)
    ):
        if is_nc:
            comp.properties["terminals"] = "15-16"
            comp.properties["pin_labels"] = {"21": "15", "22": "16"}
            comp.properties["delayed"] = "NC"
        else:
            comp.properties["terminals"] = "15-18"
            comp.properties["pin_labels"] = {"13": "15", "14": "18"}
            comp.properties["delayed"] = "NO"
        return

    if lid.endswith((".aux_no", ".aux_nc")):
        slot = 1
        if comp.id.endswith(("-43", "-44", "-41", "-42")):
            slot = 4
        elif comp.id.endswith(("-33", "-34", "-31", "-32")):
            slot = 3
        elif comp.id.endswith(("-23", "-24")) or role in {
            "main_aux_tr",
            "fwd_run_aux",
            "rev_run_aux",
            "ss_run_aux",
        }:
            slot = 2
        if slot >= 2:
            if is_nc:
                comp.properties["terminals"] = f"{slot}1-{slot}2"
                comp.properties["pin_labels"] = {"21": f"{slot}1", "22": f"{slot}2"}
            else:
                comp.properties["terminals"] = f"{slot}3-{slot}4"
                comp.properties["pin_labels"] = {"13": f"{slot}3", "14": f"{slot}4"}
            return

    if "terminals" in comp.properties:
        comp.properties["terminals"] = convert_contact_terminals(
            str(comp.properties["terminals"]),
            "IEC",
            state=state,
            delayed=delayed,
            slot=1,
        )
    labels = comp.properties.get("pin_labels")
    if isinstance(labels, dict):
        comp.properties["pin_labels"] = convert_contact_pin_labels(
            labels,
            {},
            "IEC",
            state=state,
            delayed=delayed,
            slot=1,
        )
    for key in ("contact_no", "contact_number"):
        if key in comp.properties:
            comp.properties[key] = convert_contact_number(
                str(comp.properties[key]),
                "IEC",
                state=state,
                delayed=delayed,
                slot=1,
            )


def _assign_iec_family_contact_slots(project: Project, target: str, wanted: set[str]) -> None:
    """Ensure multiple aux contacts on the same non-timer parent get sequential IEC terminal pairs."""

    if target_standard(target) != "IEC":
        return
    by_parent: dict[tuple[str, str], list[Any]] = {}
    for sheet in project.sheets:
        if sheet.kind in _LAYOUT_KINDS:
            continue
        for comp in sheet.components:
            if comp.id not in wanted:
                continue
            lid = str(comp.library_id or "")
            if not lid.endswith((".aux_no", ".aux_nc")):
                continue
            if _parent_is_timer(project, comp.id):
                continue
            parsed = parse_device_tag(comp.id)
            if parsed is None or not parsed[2]:
                continue
            base = f"{parsed[0]}{parsed[1]}"
            state = "NC" if lid.endswith(".aux_nc") else "NO"
            by_parent.setdefault((base, state), []).append(comp)

    for (_base, state), members in by_parent.items():
        if len(members) <= 1:
            continue
        used_slots: set[int] = set()
        for comp in members:
            terms = str(comp.properties.get("terminals") or "")
            if terms in {"23-24", "21-22"} and comp.properties.get("pin_labels"):
                used_slots.add(2 if terms == "23-24" else 1)
            elif terms in {"33-34", "31-32"}:
                used_slots.add(3)
            elif terms in {"43-44", "41-42"}:
                used_slots.add(4)
        next_slot = 1
        for comp in members:
            terms = str(comp.properties.get("terminals") or "")
            if terms in {"23-24", "33-34", "43-44", "31-32", "41-42"}:
                continue
            while next_slot in used_slots:
                next_slot += 1
            used_slots.add(next_slot)
            if next_slot >= 2:
                if state == "NC":
                    comp.properties["terminals"] = f"{next_slot}1-{next_slot}2"
                    comp.properties["pin_labels"] = {"21": f"{next_slot}1", "22": f"{next_slot}2"}
                else:
                    comp.properties["terminals"] = f"{next_slot}3-{next_slot}4"
                    comp.properties["pin_labels"] = {"13": f"{next_slot}3", "14": f"{next_slot}4"}
            next_slot += 1


def _power_route_kind(parts: list[Any]) -> str | None:
    """Circuit Builder kind whose power shelves ``finish_power_routes`` stores."""

    roles = {str(getattr(part, "role", "") or "") for part in parts}
    if "motor" not in roles:
        return None
    if "softstarter" in roles:
        return "soft_starter"
    if "star" in roles:
        return "star_delta"
    if "rev" in roles:
        return "reversing"
    if "drive" in roles:
        return "vfd"
    return None


def _rebuild_power_routes(session: Any, sheet: Any) -> None:
    """Store the shelves a fresh insert of the target standard would store.

    ``_wants_layout`` is false on a power sheet, so the symbol swap never
    runs the layout chunk. The bypass shelf from the source standard is then
    left in place, and a lead with no waypoints autoroutes across another phase.
    """

    if str(getattr(sheet, "kind", "") or "") in _LAYOUT_KINDS:
        return
    parts = parts_on_sheet(session, sheet)
    kind = _power_route_kind(parts)
    if kind is None:
        return
    from panelcad.core.circuit_extra import finish_power_routes

    finish_power_routes(session, sheet.id, parts, kind)


def _consolidatable_control_sheets(session: Any, ws: dict[str, Any]) -> list[str]:
    if target_standard(ws.get("target") or "") != "NEMA/ANSI":
        return []
    src_proj_data = ws.get("source_project")
    if not isinstance(src_proj_data, dict):
        return []
    src_proj = Project.model_validate(src_proj_data)
    selected = set(ws.get("sheets") or [])
    layout_sheets = {
        str(c.get("sheet") or "")
        for c in (ws.get("chunks") or [])
        if c.get("kind") == "layout"
    }
    _power_tokens = (
        "motors.",
        "loads.motor",
        "breakers.mcb_3p",
        "breakers.mccb",
        "contactors.ac3",
        "contactors.three_pole",
        "drives.",
        "starters.",
    )
    ctrl_sids: list[str] = []
    for sh in src_proj.sheets:
        if sh.id not in selected or sh.id not in layout_sheets:
            continue
        if str(getattr(sh, "kind", "") or "") in _LAYOUT_KINDS:
            continue
        if any(
            any(tok in str(getattr(c, "library_id", "") or "").lower() for tok in _power_tokens)
            for c in sh.components
        ):
            continue
        if any(
            str(c.properties.get("role") or "") == "plc"
            or ".plc" in str(getattr(c, "library_id", "") or "").lower()
            for c in sh.components
        ):
            continue
        parts = parts_on_sheet(session, sh)
        rk = rail_kind(sh, parts)
        if rk in {"power", "io"}:
            continue
        ctrl_sids.append(sh.id)
    return ctrl_sids if len(ctrl_sids) >= 2 else []


def _apply_layout(session: Any, ws: dict[str, Any], chunk: dict[str, Any]) -> None:
    sheet_id = str(chunk["sheet"])
    block_before = session.project.properties.get("convert_standard")
    prior_rail = (
        dict((block_before.get("rails") or {}).get(sheet_id) or {})
        if isinstance(block_before, dict)
        else {}
    )
    record = relayout_sheet(session, sheet_id, ws["target"])
    sym_chunk = next(
        (
            c
            for c in (ws.get("chunks") or [])
            if c.get("kind") == "symbols"
            and str(c.get("sheet") or "") == sheet_id
            and c.get("status") in {"done", "accepted"}
        ),
        None,
    )
    if sym_chunk is not None:
        layout_forward_wn = _forward_wire_number_map(ws, record, stored_rails=prior_rail)
        sym_wn = (sym_chunk.get("rail") or {}).get("wire_numbers")
        if isinstance(sym_wn, dict) and sym_wn:
            merged_wn = dict(sym_wn)
            merged_wn.update(record.get("wire_numbers") or {})
            record["wire_numbers"] = merged_wn
    else:
        _convert_sheet_wire_numbers(
            session,
            ws,
            session.sheet(sheet_id),
            record,
            stored_rails=prior_rail,
        )
        layout_forward_wn = _forward_wire_number_map(ws, record, stored_rails=prior_rail)
    block = session.project.properties.get("convert_standard")
    if not isinstance(block, dict):
        block = {
            "source": ws["source_standard"],
            "target": ws["target"],
            "tag_map": _active_tag_map(ws),
            "rails": {},
        }
        session.project.properties["convert_standard"] = block
    rails = dict(block.get("rails") or {})
    rails[sheet_id] = record
    block["rails"] = rails
    chunk["rail"] = record
    _sync_cable_wire_numbers(
        session.project,
        sheet_id=sheet_id,
        forward_wn=layout_forward_wn,
    )

    ctrl_sids = _consolidatable_control_sheets(session, ws)
    if sheet_id in ctrl_sids:
        pre_map = ws.setdefault("pre_consolidate_sheets", {})
        pre_map[sheet_id] = session.sheet(sheet_id).model_dump(mode="json")
        done_layouts = {
            str(c.get("sheet") or "")
            for c in (ws.get("chunks") or [])
            if c.get("kind") == "layout" and (c.get("status") in {"done", "accepted"} or c is chunk)
        }
        if set(ctrl_sids).issubset(done_layouts):
            sheet_order = [s.id for s in session.project.sheets]
            c_info = consolidate_control_sheets(session, ctrl_sids)
            _sync_cable_wire_numbers(
                session.project,
                sheet_remap=c_info.get("target_for_sheet") or None,
            )
            block["multipage"] = {
                "consolidated_from": list(ctrl_sids),
                "kept_sheets": list(c_info["kept_sheets"]),
                "removed_sheets": list(c_info["removed_sheets"]),
                "target_for_sheet": dict(c_info.get("target_for_sheet") or {}),
                "sheet_order": sheet_order,
                "split_nema_sheets": dict(pre_map),
            }
            kept_set = set(c_info["kept_sheets"])
            for c_item in ws.get("chunks") or []:
                if c_item.get("kind") != "layout":
                    continue
                c_sid = str(c_item.get("sheet") or "")
                if c_sid not in ctrl_sids:
                    continue
                if c_sid in kept_set:
                    c_issues = sheet_flags(session, c_sid)
                    c_item["issues"] = c_issues
                    c_item["suggestion"] = suggest_cleanup(c_issues)
                else:
                    c_item["issues"] = []
                    c_item["suggestion"] = suggest_cleanup([])
                c_item["decisions"] = [d.to_dict() for d in decisions_for_layout_chunk(session, ws, c_item)]
            return

    issues = sheet_flags(session, sheet_id)
    for ref in record.get("unplaced") or []:
        issues.append(
            {
                "flag": "unplaced",
                "detail": f"{ref} is wired into a rung but was not placed on the ladder. Check it before accepting.",
                "ref": ref,
            }
        )
    if _is_ai_enabled(ws):
        ai_backend = _resolve_ws_ai_backend(session, ws)
        threshold = float(ws.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD) or DEFAULT_CONFIDENCE_THRESHOLD)
        custom_cands = list((ws.get("layout_candidates") or {}).get(sheet_id) or [])
        cands = custom_cands or [
            {
                "id": "ladder_standard",
                "description": f"Standard {ws['target']} ladder layout on {sheet_id}",
                "flags": list(issues),
                "rungs": len(getattr(session.sheet(sheet_id), "components", []) or []),
            },
            {
                "id": "ladder_compact",
                "description": f"Compact {ws['target']} ladder layout on {sheet_id}",
                "flags": list(issues),
                "rungs": len(getattr(session.sheet(sheet_id), "components", []) or []),
            },
        ]
        lres = rank_layout_candidates(
            cands,
            sheet_id=sheet_id,
            target=ws["target"],
            chunk=str(chunk.get("id") or f"{sheet_id}:layout"),
            session=session,
            backend=ai_backend,
            confidence_threshold=threshold,
        )
        chunk["selected_layout_candidate"] = lres.selected_id
        chunk["ai_decisions"] = [lres.decision.to_dict()]
    chunk["issues"] = issues
    chunk["suggestion"] = suggest_cleanup(issues)
    chunk["decisions"] = [d.to_dict() for d in decisions_for_layout_chunk(session, ws, chunk)]


def _swap_one(
    session: Any,
    comp: Any,
    sheet: Any,
    target: str,
    issues: list[dict[str, Any]],
    rewrites: list[dict[str, str]],
    *,
    ws: dict[str, Any] | None = None,
    chunk: dict[str, Any] | None = None,
) -> None:
    low_lib = str(comp.library_id or "").lower()
    if "offpage" in low_lib or "junction" in low_lib or "connection.node" in low_lib or "connection.ground" in low_lib:
        return
    new_lib = counterpart(comp.library_id, target)
    ai_mapping: dict[str, str] | None = None
    if new_lib is None:
        if ws is not None and chunk is not None and _is_ai_enabled(ws) and sheet.id == str(chunk.get("sheet") or ""):
            ai_backend = _resolve_ws_ai_backend(session, ws)
            threshold = float(ws.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD) or DEFAULT_CONFIDENCE_THRESHOLD)
            wired = _wired_pins(session.project, comp.id, sheet.id)
            sugg = suggest_symbol_counterpart(
                comp,
                target,
                wired_pins=wired,
                catalog=session.catalog,
                sheet=sheet,
                sheet_id=sheet.id,
                chunk=str(chunk.get("id") or f"{sheet.id}:symbols"),
                backend=ai_backend,
                confidence_threshold=threshold,
            )
            if sugg.decision is not None:
                chunk.setdefault("ai_decisions", []).append(sugg.decision.to_dict())
            if sugg.accepted and sugg.suggested_library_id:
                new_lib = sugg.suggested_library_id
                ai_mapping = dict(sugg.pin_map)
            else:
                issues.append(_unmapped_issue(session, comp, sheet.id))
                return
        else:
            issues.append(_unmapped_issue(session, comp, sheet.id))
            return
    if new_lib == comp.library_id:
        return
    try:
        device = session.catalog.get(new_lib)
    except KeyError:
        issues.append(_unmapped_issue(session, comp, sheet.id, missing=new_lib))
        return
    mapping = ai_mapping if ai_mapping is not None else pin_map(comp.library_id, target)
    target_pins = {pin.id for pin in device.pins}
    wired = _wired_pins(session.project, comp.id, sheet.id)
    extras = extra_pins(comp.library_id, target)
    if (
        comp.library_id == "iec.operators.estop"
        and target_standard(target) == "NEMA/ANSI"
        and ({"21", "22"} & wired)
        and "nema.operators.estop_2nc" in session.catalog.devices
    ):
        new_lib = "nema.operators.estop_2nc"
        device = session.catalog.get(new_lib)
        mapping = {}
        target_pins = {pin.id for pin in device.pins}
        extras = set()
    legacy_ol_map: dict[str, str] = {}
    if (
        comp.library_id == "nema.protection.overload"
        and new_lib == "iec.protection.overload_9a"
    ):
        # Preserve connections on legacy in-memory NEMA overloads still wired to T1/T2/T3.
        legacy_ol = {"T1": "1", "T2": "3", "T3": "5"}
        legacy_refs = (
            set(wired)
            | set(comp.pin_overrides or {})
            | set((comp.properties.get("pin_labels") or {}) if isinstance(comp.properties.get("pin_labels"), dict) else ())
            | {str(p) for p in (comp.properties.get("hidden_pins") or [])}
        )
        legacy_ol_map = {k: v for k, v in legacy_ol.items() if k in legacy_refs and k not in mapping}
    effective_mapping = {**mapping, **legacy_ol_map} if legacy_ol_map else mapping
    blocked = []
    for pin in wired:
        mapped = effective_mapping.get(pin, pin)
        if mapped not in target_pins:
            blocked.append(pin)
    blocked.extend(pin for pin in wired if pin in extras and pin not in blocked)
    if blocked:
        name = _device_label(session, comp.library_id)
        joined = ", ".join(blocked)
        issues.append(
            {
                "flag": "unmapped_pin",
                "detail": (
                    f"{comp.id} {name} stays as drawn. The wired terminal {joined} "
                    f"is not on the other symbol. {_PIN_NOTE}"
                ),
                "ref": comp.id,
                "sheet": sheet.id,
                "library_id": comp.library_id,
            }
        )
        return
    source_lib = comp.library_id
    comp.library_id = new_lib
    is_layout = str(getattr(sheet, "kind", "") or "") in _LAYOUT_KINDS
    if legacy_ol_map:
        _remap_pins(
            session.project,
            comp,
            legacy_ol_map,
            target_pins,
            [],
            sheet_id=sheet.id,
            record_rewrites=False,
        )
    if mapping:
        _remap_pins(
            session.project,
            comp,
            mapping,
            target_pins,
            rewrites,
            sheet_id=sheet.id,
            record_rewrites=not is_layout,
        )
    elif not legacy_ol_map:
        _drop_unknown_hidden(comp, target_pins)
    _remap_contact_properties(session.project, comp, target)
    _keep_supply_pin_labels(comp, device)
    _lift_off_title(comp, device, sheet)
    _flag_unwired_overload_aux(comp, source_lib, new_lib, extras, wired, sheet.id, issues)


_SUPPLY_PIN_IDS = {"L", "N", "PE"}


def _lift_off_title(comp: Any, device: Any, sheet: Any) -> None:
    """Slide one symbol up when its ink crosses into the title block.

    A NEMA motor body is the same height as the IEC one, and a stack that was
    already sitting on the title line overlaps once the tag and pin dots are
    counted. Only this symbol moves.
    """

    from panelcad.core.ink import schematic_ink_rect
    from panelcad.render.titleblock import title_block_rect

    _tx, ty, _tw, _th = title_block_rect(sheet)
    ink = schematic_ink_rect(device, comp.x, comp.y, comp.id, component=comp)
    limit = ty - 0.2
    if ink[3] > limit:
        comp.y -= ink[3] - limit


def _keep_supply_pin_labels(comp: Any, device: Any) -> None:
    """L, N, and PE are drawn on an IEC sheet because the standard shows pin ids.

    A NEMA ladder hides a caption that is only the pin id. Keep those three
    as explicit labels so the supply still shows them after the swap.
    """

    present = {pin.id for pin in device.pins}
    if not _SUPPLY_PIN_IDS.intersection(present):
        return
    labels = dict(comp.properties.get("pin_labels") or {})
    for pin_id in _SUPPLY_PIN_IDS:
        if pin_id in present and not str(labels.get(pin_id) or "").strip():
            labels[pin_id] = pin_id
    comp.properties["pin_labels"] = labels


def _flag_unwired_overload_aux(
    comp: Any,
    source_lib: str,
    new_lib: str,
    extras: set[str],
    wired: set[str],
    sheet_id: str,
    issues: list[dict[str, Any]],
) -> None:
    """The NEMA overload draws one NC aux. Say so when the IEC 97-98 pair is left behind.

    A wired 97/98 never reaches here: the swap is blocked and the contact stays.
    """

    if "overload" not in source_lib and "overload" not in new_lib:
        return
    missing = [pin for pin in sorted(extras) if pin not in wired]
    if not missing:
        return
    joined = ", ".join(missing)
    issues.append(
        {
            "flag": "unmapped_pin",
            "detail": (
                f"{comp.id} auxiliary {joined} is not on the other overload symbol. "
                "It is not wired, so the symbol was still swapped. "
                "Pick a counterpart that has the same terminals if that contact is needed."
            ),
            "ref": comp.id,
            "sheet": sheet_id,
            "library_id": comp.library_id,
        }
    )


def _device_label(session: Any, library_id: str) -> str:
    try:
        device = session.catalog.get(library_id)
    except KeyError:
        return str(library_id)
    name = str(getattr(device, "name", "") or "").strip()
    return name or str(library_id)


def _unmapped_issue(session: Any, comp: Any, sheet_id: str, *, missing: str = "") -> dict[str, str]:
    """Shop note: keep the vendor symbol, or choose a counterpart yourself."""

    name = _device_label(session, comp.library_id)
    if missing:
        detail = (
            f"{comp.id} {name} ({comp.library_id}) stays as drawn. "
            f"The other standard's symbol is not in this library. {_VENDOR_NOTE}"
        )
    else:
        detail = (
            f"{comp.id} {name} ({comp.library_id}) has no matching symbol "
            f"in the other standard. {_VENDOR_NOTE}"
        )
    return {
        "flag": "unmapped_symbol",
        "detail": detail,
        "ref": comp.id,
        "sheet": sheet_id,
        "library_id": comp.library_id,
    }


def _remap_pins(
    project: Project,
    comp: Any,
    mapping: dict[str, str],
    target_pins: set[str],
    rewrites: list[dict[str, str]],
    *,
    sheet_id: str | None = None,
    record_rewrites: bool = True,
) -> None:
    prefix = comp.id + "."
    for sheet in project.sheets:
        if sheet_id is None or sheet.id == sheet_id:
            for wire in sheet.wires:
                wire.frm = _remap_end(wire.frm, prefix, mapping)
                wire.to = _remap_end(wire.to, prefix, mapping)
        for other in sheet.components:
            if str(other.properties.get("dest_ref") or "") != comp.id:
                continue
            dest_sheet = str(other.properties.get("dest_sheet") or "")
            if sheet_id is not None:
                if dest_sheet and dest_sheet != sheet_id:
                    continue
                if not dest_sheet and sheet.id != sheet_id:
                    continue
            dest_pin = str(other.properties.get("dest_pin") or "")
            if dest_pin in mapping:
                other.properties["dest_pin"] = mapping[dest_pin]
            link = other.properties.get("link")
            if isinstance(link, str) and link:
                other.properties["link"] = _remap_link(link, comp.id, mapping, sheet_id=sheet_id)
    link = comp.properties.get("link")
    if isinstance(link, str) and link:
        comp.properties["link"] = _remap_link(link, comp.id, mapping, sheet_id=sheet_id)
    labels = comp.properties.get("pin_labels")
    if isinstance(labels, dict):
        remapped: dict[str, Any] = {}
        for key, value in labels.items():
            new_key = mapping.get(str(key), str(key))
            if new_key in target_pins:
                remapped[new_key] = value
        comp.properties["pin_labels"] = remapped
    hidden = comp.properties.get("hidden_pins")
    if isinstance(hidden, list):
        kept = []
        for pin in hidden:
            new_pin = mapping.get(str(pin), str(pin))
            if new_pin in target_pins and new_pin not in kept:
                kept.append(new_pin)
        if kept:
            comp.properties["hidden_pins"] = kept
        else:
            comp.properties.pop("hidden_pins", None)
    overrides = dict(comp.pin_overrides or {})
    if overrides:
        moved = {}
        for key, value in overrides.items():
            new_key = mapping.get(str(key), str(key))
            if new_key in target_pins:
                moved[new_key] = value
        comp.pin_overrides = moved
    if project.cables:
        target_sheet = None
        if sheet_id is not None:
            try:
                target_sheet = project.sheet(sheet_id)
            except KeyError:
                target_sheet = None
        if target_sheet is None or target_sheet.kind not in _LAYOUT_KINDS:
            _remap_cables_pins(project, comp.id, mapping, sheet_id=sheet_id)
    if record_rewrites:
        for old, new in mapping.items():
            if old != new:
                rewrites.append({"ref": comp.id, "pin": new, "was": old})


def _drop_unknown_hidden(comp: Any, target_pins: set[str]) -> None:
    hidden = comp.properties.get("hidden_pins")
    if not isinstance(hidden, list):
        return
    kept = [str(pin) for pin in hidden if str(pin) in target_pins]
    if kept:
        comp.properties["hidden_pins"] = kept
    else:
        comp.properties.pop("hidden_pins", None)


def _remap_end(end: str, prefix: str, mapping: dict[str, str]) -> str:
    text = str(end or "")
    if not text.startswith(prefix):
        return text
    pin = text[len(prefix) :]
    if pin in mapping:
        return prefix + mapping[pin]
    return text


def _remap_link(
    link: str,
    ref: str,
    mapping: dict[str, str],
    *,
    sheet_id: str | None = None,
) -> str:
    parts = []
    for piece in str(link).split("|"):
        if ":" in piece:
            piece_sheet, end = piece.split(":", 1)
            if sheet_id is None or piece_sheet == sheet_id:
                parts.append(f"{piece_sheet}:{_remap_end(end, ref + '.', mapping)}")
            else:
                parts.append(piece)
        else:
            parts.append(_remap_end(piece, ref + ".", mapping))
    return "|".join(parts)


def _wired_pins(project: Project, ref: str, sheet_id: str | None = None) -> set[str]:
    """Pins this instance actually lands on.

    A coil and its contactor share one tag. Power wires on the other sheet
    belong to the contactor, not to the coil, so they must not block the swap.
    Off-page ``dest_pin`` references still count from every sheet.
    """

    pins: set[str] = set()
    prefix = ref + "."
    for sheet in project.sheets:
        if sheet_id is None or sheet.id == sheet_id:
            for wire in sheet.wires:
                for end in (wire.frm, wire.to):
                    text = str(end or "")
                    if text.startswith(prefix):
                        pins.add(text.split(".", 1)[1])
        for comp in sheet.components:
            if str(comp.properties.get("dest_ref") or "") == ref:
                dest_pin = str(comp.properties.get("dest_pin") or "")
                if dest_pin:
                    pins.add(dest_pin.split(".", 1)[0])
    return pins


def _is_ambiguous_family_for_ai(
    session: Any,
    fam: dict[str, Any],
    ai_backend: ConversionAIBackend | None,
) -> bool:
    if ai_backend is None or not ai_backend.available():
        return False
    leader = min(fam["members"].values(), key=_rank)
    comp_id = str(leader.get("id") or "")
    base = str(fam.get("base") or "")
    lib_id = str(leader.get("library_id") or "")
    low_lib = lib_id.lower()
    if "offpage" in low_lib or "junction" in low_lib or "connection.node" in low_lib or "connection.ground" in low_lib:
        return False
    role = str(leader.get("role") or "").strip()
    parsed = parse_device_tag(comp_id)
    prefix = parsed[0].upper() if parsed else ""
    if isinstance(ai_backend, RecordedJSONBackend):
        role_bucket = ai_backend.recordings.get("resolve_role") or {}
        if comp_id in role_bucket or base in role_bucket or f"-{comp_id}" in role_bucket or "*" in role_bucket:
            return True
    if not role and (
        (prefix in {"K", "Q", "S", "F", "B", "CR", "M", "CB", "DISC", "FU", "OL", "PB"} and _is_ambiguous_symbol(session, lib_id))
        or "generic" in low_lib
        or "custom" in low_lib
        or "unknown" in low_lib
    ):
        return True
    return False


def _plan_tags(
    session: Any,
    target: str,
    sheet_ids: list[str],
    *,
    keep_numbers: bool = False,
    ai_backend: ConversionAIBackend | None = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    ai_decisions_out: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    from panelcad.core.terminal_strip import (
        has_schematic_terminal_strips,
        is_stale_terminal_furniture,
    )

    project: Project = session.project
    from panelcad.core.migrations import migrate_legacy_nema_overload_pins

    migrate_legacy_nema_overload_pins(project)
    selected = set(sheet_ids)
    sheet_pos = {sheet.id: index for index, sheet in enumerate(project.sheets)}
    has_real_strips = has_schematic_terminal_strips(project, session.catalog)
    non_layout_ids = (
        {c.id for sh in project.sheets if sh.kind not in _LAYOUT_KINDS for c in sh.components}
        if has_real_strips
        else set()
    )
    strip_sheet_names = {
        str(sh.strip or "").strip()
        for sh in project.sheets
        if sh.kind == "terminal" and str(sh.strip or "").strip()
    }
    families: dict[str, dict[str, Any]] = {}
    for sheet in project.sheets:
        for comp in sheet.components:
            if sheet.kind in _LAYOUT_KINDS and is_stale_terminal_furniture(
                project,
                session.catalog,
                comp,
                has_real_strips=has_real_strips,
                non_layout_ids=non_layout_ids,
            ):
                continue
            parsed = parse_device_tag(comp.id)
            if parsed is None:
                continue
            letters, number, suffix = parsed
            base = f"{letters}{number}"
            fam = families.setdefault(base, {"base": base, "number": number, "members": {}})
            place = (_place_rank(sheet.kind), sheet_pos[sheet.id], float(comp.x), float(comp.y))
            row = {
                "id": comp.id,
                "suffix": suffix,
                "role": str(comp.properties.get("role") or ""),
                "strip": str(comp.properties.get("strip") or ""),
                "kind": sheet.kind,
                "library_id": comp.library_id,
                "sheet": sheet.id,
                "sheets": {sheet.id},
                "places": [place],
            }
            current = fam["members"].get(comp.id)
            if current is None:
                fam["members"][comp.id] = row
            elif _rank(row) < _rank(current):
                row["sheets"] = set(current.get("sheets") or {current["sheet"]})
                row["sheets"].add(sheet.id)
                row["places"] = list(current.get("places") or []) + [place]
                fam["members"][comp.id] = row
            else:
                current.setdefault("sheets", {current["sheet"]}).add(sheet.id)
                current.setdefault("places", []).append(place)
    inverse = _inverse_map(project, target)
    frozen = {comp.id for sheet in project.sheets for comp in sheet.components}
    in_scope = []
    for fam in families.values():
        sheets_hit = set()
        for member in fam["members"].values():
            sheets_hit.add(member["sheet"])
            sheets_hit.update(member.get("sheets") or ())
        if sheets_hit & selected:
            in_scope.append(fam)
            frozen.difference_update(fam["members"].keys())
    in_scope.sort(key=lambda fam: (_rank(min(fam["members"].values(), key=_rank)), fam["base"]))
    taken = set(frozen)
    mapping: dict[str, str] = {}
    bumps: list[dict[str, str]] = []
    pending: list[dict[str, Any]] = []
    for fam in in_scope:
        members = list(fam["members"].values())
        if (fam["base"] in inverse or all(m["id"] in inverse for m in members)) and _inverse_fits(fam, inverse, taken):
            for member in members:
                new_id = inverse[member["id"]] if member["id"] in inverse else inverse[fam["base"]] + member["suffix"]
                mapping[member["id"]] = new_id
                taken.add(new_id)
            continue
        prefix = _target_prefix(session, project, fam, target)
        if ai_backend is not None and not _is_terminal_family(fam, prefix) and _is_ambiguous_family_for_ai(session, fam, ai_backend):
            leader = min(fam["members"].values(), key=_rank)
            leader_sheet = project.sheet(leader["sheet"])
            comp_obj = next((c for c in leader_sheet.components if c.id == leader["id"]), None)
            if comp_obj is not None:
                res = resolve_ambiguous_role(
                    comp_obj,
                    target,
                    backend=ai_backend,
                    project=project,
                    sheet=leader_sheet,
                    confidence_threshold=confidence_threshold,
                    fallback_prefix=prefix,
                    chunk="tags",
                )
                fam["_ai_role_res"] = res
                if res.accepted and res.prefix:
                    prefix = res.prefix
                    fam["ai_role"] = res.role
        fam["prefix"] = prefix
        if _is_terminal_family(fam, prefix):
            keep_hyphen = (
                fam["base"] in strip_sheet_names
                or any(str(m.get("strip") or "").strip() for m in members)
                or (
                    target_standard(target) == "IEC"
                    and any(
                        str(m.get("suffix") or "").startswith("-")
                        and not str(m.get("id") or "").startswith("-")
                        for m in members
                    )
                )
            )
            for member in members:
                if keep_hyphen:
                    sfx = str(member.get("suffix") or "")
                    if len(sfx) >= 2 and sfx[0] in {":", "-"} and sfx[1:].isalnum():
                        member["suffix"] = f"-{sfx[1:]}"
                else:
                    member["suffix"] = convert_terminal_suffix(member["suffix"], target)
        if keep_numbers:
            _assign_kept_number(fam, prefix, taken, mapping, bumps)
        else:
            pending.append(fam)
    if pending:
        _assign_sequential(pending, taken, mapping, bumps)
    if ai_decisions_out is not None:
        for fam in in_scope:
            res = fam.get("_ai_role_res")
            if res is None or res.decision is None:
                continue
            leader = min(fam["members"].values(), key=_rank)
            orig_id = str(leader["id"])
            final_id = mapping.get(orig_id, orig_id)
            res.decision.component_id = final_id
            res.decision.before["id"] = orig_id
            res.decision.after["id"] = final_id
            res.decision.after["prefix"] = str(fam.get("prefix") or "")
            ai_decisions_out.append(res.decision.to_dict())
    changed = {old: new for old, new in mapping.items() if old != new}
    return changed, bumps


def _place_rank(kind: str) -> int:
    if kind in {"schematic", "io"}:
        return 0
    return 1


def _family_place(fam: dict[str, Any]) -> tuple:
    places = [place for member in fam["members"].values() for place in (member.get("places") or [])]
    if not places:
        return (9, 999, 0.0, 0.0, fam["base"])
    return min(places)


def _is_terminal_family(fam: dict[str, Any], prefix: str) -> bool:
    if prefix.upper() in {"TB", "X", "XT"}:
        return True
    for member in fam["members"].values():
        lib_id = str(member.get("library_id") or "").lower()
        role = str(member.get("role") or "").lower()
        if "terminal" in lib_id or role in {"terminal", "tb", "terminal_block", "terminal_strip"}:
            return True
    return False


_ISA_TRANSMITTER_PREFIXES = frozenset(
    {
        "AT",
        "DT",
        "FT",
        "LT",
        "MT",
        "PT",
        "QT",
        "ST",
        "TT",
        "VT",
        "WT",
        "ZT",
        "AIT",
        "LIT",
        "PIT",
        "PDT",
        "FIT",
        "TIT",
        "DPI",
    }
)


def _is_isa_transmitter_prefix(prefix: str) -> bool:
    """True for an ISA-5.1 transmitter prefix (2-letter LT/TT/... or 3-letter AIT/LIT/PIT/PDT/FIT/TIT/DPI).

    A generic IEC sensor letter such as B is not one, so it still converts to the
    target library prefix (TT).
    """

    return prefix.upper() in _ISA_TRANSMITTER_PREFIXES


def _target_prefix(session: Any, project: Project, fam: dict[str, Any], target: str) -> str:
    """Letter of the symbol we are switching to.

    A NEMA device's own ref_prefix is CB/M/ES. resolve_ref_prefix only consults
    ref_prefixes.yaml for NEMA/ANSI, so looking up the source device at IEC
    leaves the tag unchanged. IEC 81346-2 letters are the counterpart's
    library ref_prefix. When a component carries an explicit ``role`` (or is an
    unmapped tag with a known role/prefix), ``role_prefix_for`` disambiguates
    shared IEC prefixes (``-K`` contactor vs relay vs timer, ``-Q`` breaker vs
    disconnect vs contactor, ``-F`` fuse vs overload, ``-S`` operator roles).
    """

    leader = min(fam["members"].values(), key=_rank)
    src_lib = str(leader["library_id"] or "")
    lib_id = src_lib
    role = str(leader.get("role") or "")
    parsed = parse_device_tag(leader["id"])
    src_prefix = parsed[0] if parsed else ""
    if "offpage" in lib_id.lower() or "junction" in lib_id.lower() or "connection.node" in lib_id.lower():
        return src_prefix or "OP"
    mapped = counterpart(lib_id, target)
    if mapped:
        lib_id = mapped
    try:
        device = session.catalog.get(lib_id) if lib_id else None
    except KeyError:
        device = None
    if (
        src_prefix
        and _is_isa_transmitter_prefix(src_prefix)
        and (
            "transmitter" in lib_id.lower()
            or "transmitter" in src_lib.lower()
            or (
                device is not None
                and "transmitter" in str(getattr(device, "category", "") or "").lower()
            )
        )
    ):
        return src_prefix
    if (
        "accessories." in lib_id.lower()
        or (device is not None and str(getattr(device, "category", "") or "").lower() == "connection.accessory")
    ):
        acc_prefix = role_prefix_for(
            target,
            role=role,
            category=str(getattr(device, "category", "") or "") if device is not None else "connection.accessory",
            library_id=lib_id,
            source_prefix=src_prefix,
        )
        return acc_prefix or src_prefix or (device.ref_prefix if device is not None else "XS")
    overrides = getattr(project, "ref_prefixes", None)
    if device is not None and overrides:
        cat = str(getattr(device, "category", "") or "").strip()
        if cat and cat in overrides:
            return resolve_ref_prefix(
                device,
                standard=target,
                maps=getattr(session.catalog, "ref_prefix_maps", None),
                overrides=overrides,
            )
    if role:
        by_role = role_prefix_for(target, role=role, source_prefix=src_prefix)
        if by_role:
            return by_role
    if device is None:
        by_fallback = role_prefix_for(
            target,
            role=role,
            library_id=lib_id,
            source_prefix=src_prefix,
        )
        if by_fallback:
            return by_fallback
        return src_prefix or "A"
    return resolve_ref_prefix(
        device,
        standard=target,
        maps=getattr(session.catalog, "ref_prefix_maps", None),
        overrides=overrides,
    )


def _assign_kept_number(
    fam: dict[str, Any],
    prefix: str,
    taken: set[str],
    mapping: dict[str, str],
    bumps: list[dict[str, str]],
) -> None:
    members = list(fam["members"].values())
    suffixes = [member["suffix"] for member in members]
    chosen_n = int(fam["number"])
    assigned = _fit(prefix, chosen_n, suffixes, taken)
    bumped = False
    if assigned is None:
        bumped = True
        chosen_n = 1
        assigned = None
        while chosen_n < 10000:
            assigned = _fit(prefix, chosen_n, suffixes, taken)
            if assigned is not None:
                break
            chosen_n += 1
        if assigned is None:
            raise ValueError(f"no free tag for {fam['base']}")
    for member, new_id in zip(members, assigned, strict=True):
        mapping[member["id"]] = new_id
        taken.add(new_id)
    target_base = f"{prefix}{chosen_n}"
    if bumped and target_base != fam["base"]:
        bumps.append({"from": fam["base"], "to": target_base, "flag": "tag_collision"})


def _assign_sequential(
    pending: list[dict[str, Any]],
    taken: set[str],
    mapping: dict[str, str],
    bumps: list[dict[str, str]],
) -> None:
    """Number each letter family 1, 2, 3… in sheet, then column, order."""

    buckets: dict[str, list[dict[str, Any]]] = {}
    for fam in pending:
        buckets.setdefault(str(fam["prefix"]), []).append(fam)
    for prefix, group in buckets.items():
        group.sort(key=lambda fam: (_family_place(fam), fam["base"]))
        number = 1
        for fam in group:
            members = list(fam["members"].values())
            suffixes = [member["suffix"] for member in members]
            skipped = False
            while _fit(prefix, number, suffixes, taken) is None:
                skipped = True
                number += 1
                if number > 10000:
                    raise ValueError(f"no free tag for {fam['base']}")
            assigned = _fit(prefix, number, suffixes, taken)
            assert assigned is not None
            for member, new_id in zip(members, assigned, strict=True):
                mapping[member["id"]] = new_id
                taken.add(new_id)
            # A normal rename (S2 -> PB1) is not a collision, and keeping a
            # tag's own valid name (XS3 -> XS3) is not a collision either. Flag
            # only a hole that forces a device onto a different number.
            target_base = f"{prefix}{number}"
            if skipped and target_base != fam["base"]:
                bumps.append(
                    {"from": fam["base"], "to": target_base, "flag": "tag_collision"}
                )
            number += 1


def _inverse_map(project: Project, target: str) -> dict[str, str]:
    record = project.properties.get("convert_standard")
    if not isinstance(record, dict):
        return {}
    stored = record.get("tag_map") or {}
    if not isinstance(stored, dict) or not stored:
        return {}
    try:
        source = target_standard(str(record.get("source") or ""))
        previous = target_standard(str(record.get("target") or ""))
    except ValueError:
        return {}
    if source != target_standard(target) or previous == target_standard(target):
        return {}
    inverse: dict[str, str] = {}
    for old, new in stored.items():
        if str(old) != str(new):
            inverse[str(new)] = str(old)
    return inverse


def _inverse_fits(fam: dict[str, Any], inverse: dict[str, str], taken: set[str]) -> bool:
    new_base = inverse.get(fam["base"])
    seen: set[str] = set()
    for member in fam["members"].values():
        if member["id"] in inverse:
            new_id = inverse[member["id"]]
        elif new_base is not None:
            new_id = new_base + member["suffix"]
        else:
            return False
        if new_id in taken or new_id in seen:
            return False
        seen.add(new_id)
    return True


def _fit(prefix: str, number: int, suffixes: list[str], taken: set[str]) -> list[str] | None:
    ids = [f"{prefix}{number}{suffix}" for suffix in suffixes]
    if len(ids) != len(set(ids)):
        return None
    if any(item in taken for item in ids):
        return None
    return ids


def _rank(member: dict[str, Any]) -> tuple[int, int, str]:
    role = str(member.get("role") or "")
    role_rank = _ROLE_RANK.get(role, 40)
    if member.get("suffix"):
        role_rank += 10
    kind_rank = _KIND_RANK.get(str(member.get("kind") or ""), 9)
    return (role_rank, kind_rank, str(member.get("id") or ""))


def _rename_all(project: Project, mapping: dict[str, str]) -> None:
    changed = [(old, new) for old, new in mapping.items() if old != new]
    changed.sort(key=lambda pair: len(pair[0]), reverse=True)
    rails = _rail_names(project)
    temps: list[tuple[str, str]] = []
    for index, (old, new) in enumerate(changed):
        temp = f"__cvt{index}"
        _rename_exact(project, old, temp, rails)
        temps.append((temp, new))
    for temp, new in temps:
        _rename_exact(project, temp, new, rails)
    changed_map = dict(changed)
    strip_map, strip_sep = _strip_rename_map(project, changed_map)
    _rewrite_strip_names(project, changed_map, strip_map=strip_map)
    _remap_cables_tags(project, changed_map, strip_map, strip_sep, rails)
    _rewrite_texts(project, changed_map, rails)


_TERMINAL_STRIP_PREFIXES = frozenset({"TB", "X", "XT"})
_CABLE_GROUND_SUFFIXES = (
    " PE / EMC shield clamp",
    " PE",
    " frame",
)


def _strip_rename_map(
    project: Project,
    mapping: dict[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Derive ``(strip_map, strip_sep)`` for renamed terminal strips in one pass."""

    known_strips: set[str] = set()
    for sheet in project.sheets:
        if sheet.kind == "terminal" and str(sheet.strip or "").strip():
            known_strips.add(str(sheet.strip).strip())
        for comp in sheet.components:
            cur_strip = str(comp.properties.get("strip") or "").strip()
            if cur_strip:
                known_strips.add(cur_strip)
    for cable in project.cables:
        for raw_strip in (cable.from_strip, cable.to_strip):
            clean = str(raw_strip or "").strip()
            if clean:
                known_strips.add(clean)
                if clean.startswith("-"):
                    known_strips.add(clean.lstrip("-"))

    strip_map: dict[str, str] = {}
    strip_sep: dict[str, str] = {}

    new_to_old = {new: old for old, new in mapping.items() if old != new}
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id not in new_to_old:
                continue
            cur_strip = str(comp.properties.get("strip") or "").strip()
            if not cur_strip:
                continue
            np = parse_device_tag(comp.id)
            if np is None or not np[2] or np[2][0] not in {"-", ":"}:
                continue
            new_base = f"{np[0]}{np[1]}"
            strip_sep[cur_strip] = np[2][0]
            if cur_strip != new_base:
                strip_map[cur_strip] = new_base

    for old, new in mapping.items():
        if old == new:
            continue
        op = parse_device_tag(old)
        np = parse_device_tag(new)
        if op is None or np is None:
            continue
        if not op[2] or not np[2]:
            continue
        if op[2][0] not in {"-", ":"} or np[2][0] not in {"-", ":"}:
            continue
        old_base = f"{op[0]}{op[1]}"
        new_base = f"{np[0]}{np[1]}"
        is_strip = (
            old_base in known_strips
            or f"-{old_base}" in known_strips
            or op[0].upper() in _TERMINAL_STRIP_PREFIXES
            or np[0].upper() in _TERMINAL_STRIP_PREFIXES
        )
        if not is_strip:
            continue
        if old_base != new_base:
            strip_map.setdefault(old_base, new_base)
            strip_sep.setdefault(old_base, np[2][0])
            if old.startswith("-") and f"-{old_base}" in known_strips:
                strip_map.setdefault(f"-{old_base}", new_base)
                strip_sep.setdefault(f"-{old_base}", np[2][0])
        elif op[2][0] != np[2][0]:
            strip_sep.setdefault(old_base, np[2][0])
            if old.startswith("-") and f"-{old_base}" in known_strips:
                strip_sep.setdefault(f"-{old_base}", np[2][0])

    return strip_map, strip_sep


def _remap_cable_strip(
    value: str,
    mapping: dict[str, str],
    strip_map: dict[str, str],
) -> str:
    text = str(value or "")
    if not text:
        return text
    if text in strip_map:
        return strip_map[text]
    if text.startswith("-") and text.lstrip("-") in strip_map:
        return strip_map[text.lstrip("-")]
    if text in mapping:
        return mapping[text]
    return text


def _remap_cable_terminal_token(
    text: str,
    mapping: dict[str, str],
    strip_map: dict[str, str],
    strip_sep: dict[str, str],
) -> str:
    if text in mapping:
        return mapping[text]
    parsed = parse_device_tag(text)
    if parsed is not None:
        letters, number, suffix = parsed
        base = f"{letters}{number}"
        if suffix and suffix[0] in {"-", ":"}:
            key = f"-{base}" if text.startswith("-") and f"-{base}" in strip_map else base
            new_base = strip_map.get(key)
            sep_key = f"-{base}" if text.startswith("-") and f"-{base}" in strip_sep else base
            new_sep = strip_sep.get(sep_key)
            if new_base is not None or (new_sep is not None and new_sep != suffix[0]):
                target_base = (
                    new_base
                    if new_base is not None
                    else (f"-{base}" if text.startswith("-") else base)
                )
                target_sep = new_sep if new_sep is not None else suffix[0]
                return f"{target_base}{target_sep}{suffix[1:]}"
    if text in strip_map:
        return strip_map[text]
    return text


def _remap_cable_ref(
    value: str,
    mapping: dict[str, str],
    strip_map: dict[str, str],
    strip_sep: dict[str, str],
    rails: set[str] | None = None,
) -> str:
    """Remap one structured cable reference in a single simultaneous pass.

    Preserves free-text notes (such as spare-conductor descriptions and shield
    cut-back instructions) verbatim.
    """

    text = str(value or "")
    if not text or not text.strip():
        return text
    if rails and text in rails and text not in mapping:
        return text
    if text in mapping:
        return mapping[text]
    if " " not in text:
        if "." in text:
            ref, pin = text.split(".", 1)
            new_ref = _remap_cable_terminal_token(ref, mapping, strip_map, strip_sep)
            if new_ref != ref:
                return f"{new_ref}.{pin}"
            return text
        return _remap_cable_terminal_token(text, mapping, strip_map, strip_sep)
    for suffix in _CABLE_GROUND_SUFFIXES:
        if text.endswith(suffix):
            head = text[: -len(suffix)]
            if head in mapping:
                return f"{mapping[head]}{suffix}"
            if head in strip_map:
                return f"{strip_map[head]}{suffix}"
            break
    return text


def _remap_cables_tags(
    project: Project,
    mapping: dict[str, str],
    strip_map: dict[str, str],
    strip_sep: dict[str, str],
    rails: set[str] | None = None,
) -> None:
    """Simultaneously remap structured device/strip/terminal refs on all cables."""

    if not project.cables or (not mapping and not strip_map and not strip_sep):
        return
    for cable in project.cables:
        if cable.from_strip:
            cable.from_strip = _remap_cable_strip(cable.from_strip, mapping, strip_map)
        if cable.to_strip:
            cable.to_strip = _remap_cable_strip(cable.to_strip, mapping, strip_map)
        if cable.from_device:
            cable.from_device = mapping.get(cable.from_device, cable.from_device)
        if cable.to_device:
            cable.to_device = mapping.get(cable.to_device, cable.to_device)
        if cable.from_terminals:
            cable.from_terminals = [
                _remap_cable_ref(term, mapping, strip_map, strip_sep, rails)
                for term in cable.from_terminals
            ]
        if cable.to_terminals:
            cable.to_terminals = [
                _remap_cable_ref(term, mapping, strip_map, strip_sep, rails)
                for term in cable.to_terminals
            ]
        for land in cable.assignments:
            if land.spare:
                continue
            if land.panel_terminal:
                land.panel_terminal = _remap_cable_ref(
                    land.panel_terminal, mapping, strip_map, strip_sep, rails
                )
            if land.field_terminal:
                land.field_terminal = _remap_cable_ref(
                    land.field_terminal, mapping, strip_map, strip_sep, rails
                )


def _remap_cables_pins(
    project: Project,
    ref: str,
    pin_mapping: dict[str, str],
    *,
    sheet_id: str | None = None,
) -> None:
    """Remap pin halves of structured ``REF.PIN`` references on all cables."""

    if not project.cables or not pin_mapping:
        return
    prefix = ref + "."
    for cable in project.cables:
        assigned_sheets = {
            str(land.sheet or "").strip()
            for land in cable.assignments
            if str(land.sheet or "").strip()
        }
        cable_on_sheet = (
            sheet_id is None or not assigned_sheets or sheet_id in assigned_sheets
        )
        if cable_on_sheet:
            if cable.from_terminals:
                cable.from_terminals = [
                    _remap_end(term, prefix, pin_mapping) for term in cable.from_terminals
                ]
            if cable.to_terminals:
                cable.to_terminals = [
                    _remap_end(term, prefix, pin_mapping) for term in cable.to_terminals
                ]
        for land in cable.assignments:
            if land.spare:
                continue
            land_sheet = str(land.sheet or "").strip()
            if sheet_id is not None:
                if land_sheet and land_sheet != sheet_id:
                    continue
                if not land_sheet and not cable_on_sheet:
                    continue
            if land.panel_terminal:
                land.panel_terminal = _remap_end(land.panel_terminal, prefix, pin_mapping)
            if land.field_terminal:
                land.field_terminal = _remap_end(land.field_terminal, prefix, pin_mapping)


def _forward_wire_number_map(
    ws: dict[str, Any],
    record: dict[str, Any],
    *,
    stored_rails: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Return ``old_number -> new_number`` applied to wires in the current pass."""

    del stored_rails
    forward: dict[str, str] = {}
    for from_key, to_key in (("from_hot", "to_hot"), ("from_ret", "to_ret")):
        old_val = str(record.get(from_key) or "").strip()
        new_val = str(record.get(to_key) or "").strip()
        if old_val and new_val and old_val != new_val:
            forward[old_val] = new_val
    if _normalize_wire_mode(str(ws.get("wire_mode") or "line_ref")) == "keep":
        return forward
    wn = record.get("wire_numbers")
    if isinstance(wn, dict):
        for new_num, old_num in wn.items():
            if str(old_num) != str(new_num):
                forward[str(old_num)] = str(new_num)
    return forward


def _sync_cable_wire_numbers(
    project: Project,
    *,
    sheet_id: str | None = None,
    forward_wn: dict[str, str] | None = None,
    sheet_remap: dict[str, str] | None = None,
) -> None:
    """Keep conductor ``wire_number`` and ``sheet`` aligned with the converted wires."""

    if not project.cables:
        return
    by_sheet_wire: dict[tuple[str, str], Any] = {}
    by_wire_id: dict[str, list[tuple[str, Any]]] = {}
    for sh in project.sheets:
        for wire in sh.wires:
            by_sheet_wire[(sh.id, wire.id)] = wire
            by_wire_id.setdefault(wire.id, []).append((sh.id, wire))

    for cable in project.cables:
        for land in cable.assignments:
            if land.spare:
                continue
            if sheet_remap and land.sheet in sheet_remap:
                land.sheet = sheet_remap[land.sheet]
            if land.wire_id:
                wire = by_sheet_wire.get((land.sheet, land.wire_id)) if land.sheet else None
                if wire is None:
                    matches = by_wire_id.get(land.wire_id) or []
                    if len(matches) == 1:
                        land.sheet, wire = matches[0]
                    elif sheet_id:
                        for m_sid, m_wire in matches:
                            if m_sid == sheet_id:
                                land.sheet, wire = m_sid, m_wire
                                break
                if wire is not None and (sheet_id is None or land.sheet == sheet_id):
                    actual = str(wire.number or wire.net or "").strip()
                    if actual:
                        land.wire_number = actual
                continue
            if land.wire_number and forward_wn:
                if sheet_id is None or not land.sheet or land.sheet == sheet_id:
                    if land.wire_number in forward_wn:
                        land.wire_number = forward_wn[land.wire_number]


def _rewrite_strip_names(
    project: Project,
    mapping: dict[str, str],
    *,
    strip_map: dict[str, str] | None = None,
) -> None:
    """Keep strip sheets and strip properties in sync when strip terminals rename (e.g. TB1-1 -> X1-1)."""

    if strip_map is None:
        strip_map, _strip_sep = _strip_rename_map(project, mapping)
    if not strip_map:
        return
    for sheet in project.sheets:
        if sheet.kind == "terminal" and str(sheet.strip or "") in strip_map:
            old_s = str(sheet.strip)
            new_s = strip_map[old_s]
            sheet.strip = new_s
            if old_s in str(sheet.title or ""):
                sheet.title = str(sheet.title).replace(old_s, new_s)
        for comp in sheet.components:
            cur_strip = str(comp.properties.get("strip") or "")
            if cur_strip in strip_map:
                comp.properties["strip"] = strip_map[cur_strip]


def _rail_names(project: Project) -> set[str]:
    names: set[str] = set()
    for sheet in project.sheets:
        hot = str(getattr(sheet, "rail_hot", "") or "")
        ret = str(getattr(sheet, "rail_return", "") or "")
        if hot:
            names.add(hot)
        if ret:
            names.add(ret)
    return names


def _rename_exact(project: Project, old: str, new: str, rails: set[str]) -> None:
    """Rename a device refdes. Terminal names, nets, and rail names stay."""

    if old == new:
        return
    for sheet in project.sheets:
        ids = [comp.id for comp in sheet.components]
        if new in ids and old not in ids:
            raise ValueError(f"{sheet.id} already has {new}")
    for sheet in project.sheets:
        for comp in sheet.components:
            if comp.id == old:
                comp.id = new
            for key in ("parent", "dest_ref", "tag"):
                if comp.properties.get(key) == old:
                    comp.properties[key] = new
        for wire in sheet.wires:
            wire.frm = _swap_end(wire.frm, old, new, rails)
            wire.to = _swap_end(wire.to, old, new, rails)


def _swap_end(end: str, old: str, new: str, rails: set[str] | None = None) -> str:
    """Rename the device half of ``REF.PIN``. A bare rail token is not a device."""

    text = str(end or "")
    prefix = old + "."
    if text.startswith(prefix):
        return new + text[len(old) :]
    if text == old and text not in (rails or set()):
        return new
    return text


def _rewrite_texts(project: Project, mapping: dict[str, str], rails: set[str] | None = None) -> None:
    rails = rails or set()
    keys = [old for old, new in mapping.items() if old != new and old not in rails]
    keys.sort(key=len, reverse=True)
    if not keys:
        return
    # A dot keeps the pin: ``M1.U1`` must not become ``M1.VFD1`` when device U1 is renamed.
    pattern = re.compile("|".join(rf"(?<![A-Za-z0-9.:-]){re.escape(old)}(?![A-Za-z0-9])" for old in keys))

    def _sub(text: str) -> str:
        return pattern.sub(lambda match: mapping[match.group(0)], text)

    for sheet in project.sheets:
        for comp in sheet.components:
            for key in _TEXT_KEYS:
                value = comp.properties.get(key)
                if isinstance(value, str) and value:
                    comp.properties[key] = _sub(value)


def _planned_tag_map(ws: dict[str, Any]) -> dict[str, str]:
    for chunk in ws["chunks"]:
        if chunk["kind"] == "tags":
            return {str(old): str(new) for old, new in (chunk.get("tag_map") or {}).items()}
    return {}


def _preview_unmapped(session: Any, sheet_ids: list[str], target: str) -> list[dict[str, str]]:
    selected = set(sheet_ids)
    rows: list[dict[str, str]] = []
    for sheet in session.project.sheets:
        if sheet.id not in selected:
            continue
        for comp in sheet.components:
            low_lib = str(comp.library_id or "").lower()
            if "offpage" in low_lib or "junction" in low_lib or "connection.node" in low_lib or "connection.ground" in low_lib:
                continue
            if counterpart(comp.library_id, target) is None:
                rows.append(_unmapped_issue(session, comp, sheet.id))
    return rows


def _active_tag_map(ws: dict[str, Any]) -> dict[str, str]:
    for chunk in ws["chunks"]:
        if chunk["kind"] == "tags" and chunk["status"] in {"done", "accepted"}:
            return {str(old): str(new) for old, new in (chunk.get("tag_map") or {}).items()}
    return {}


def _refresh_xref(session: Any) -> None:
    from panelcad.core.xref import update_cross_references
    from panelcad.render.wiring import clear_route_cache

    update_cross_references(session.project, session.catalog)
    clear_route_cache()


def _dependents(ws: dict[str, Any], chunk: dict[str, Any]) -> list[dict[str, Any]]:
    index = ws["chunks"].index(chunk)
    if chunk["kind"] == "tags":
        return list(ws["chunks"][index + 1 :])
    if chunk["kind"] == "symbols":
        return [
            item
            for item in ws["chunks"][index + 1 :]
            if item["kind"] == "layout"
        ]
    if chunk["kind"] == "layout":
        return [
            item
            for item in ws["chunks"][index + 1 :]
            if item["kind"] == "layout"
        ]
    return []


def _rebuild(session: Any, ws: dict[str, Any]) -> None:
    ws.pop("pre_consolidate_sheets", None)
    _install(session, Project.model_validate(ws["source_project"]))
    for chunk in ws["chunks"]:
        if chunk["status"] not in {"done", "accepted"}:
            continue
        _execute(session, ws, chunk)


def _resume_working(session: Any, ws: dict[str, Any]) -> None:
    if any(chunk["status"] in {"done", "accepted"} for chunk in ws["chunks"]):
        if ws.get("working_project"):
            _install(session, Project.model_validate(ws["working_project"]))
        return
    if ws.get("unconsolidate_on_start") and ws.get("source_project"):
        _install(session, Project.model_validate(ws["source_project"]))


def _install(session: Any, project: Project) -> None:
    aid = str(getattr(session, "active_sheet_id", "") or "")
    session.project = project
    touch = getattr(session, "_touch_drawing", None)
    if callable(touch):
        touch()
    if aid and any(sheet.id == aid for sheet in project.sheets):
        return
    if project.sheets:
        session.active_sheet_id = project.sheets[0].id


def _stamp_working(session: Any, ws: dict[str, Any]) -> None:
    sync_project_conversion_decisions(session.project, ws)
    ws["working_project"] = session.project.model_dump(mode="json")
    try:
        object.__setattr__(session.project, "_conversion_workspace", ws)
    except Exception:
        pass


def _chunk(ws: dict[str, Any], chunk_id: str) -> dict[str, Any]:
    for chunk in ws["chunks"]:
        if chunk["id"] == chunk_id:
            return chunk
    raise ValueError(f"no chunk '{chunk_id}'")


def _public(ws: dict[str, Any]) -> dict[str, Any]:
    tag_map: dict[str, str] = {}
    pin_rewrites: list[dict[str, str]] = []
    rail_map: dict[str, dict[str, Any]] = {}
    unmapped: list[dict[str, Any]] = []
    for chunk in ws["chunks"]:
        if chunk["status"] not in {"done", "accepted"}:
            continue
        tag_map.update({str(k): str(v) for k, v in (chunk.get("tag_map") or {}).items()})
        pin_rewrites.extend(chunk.get("pin_rewrites") or [])
        if chunk.get("rail"):
            sid_key = str(chunk.get("sheet") or "")
            prev_rail = dict(rail_map.get(sid_key) or {})
            prev_wn = dict(prev_rail.get("wire_numbers") or {})
            prev_rail.update(chunk["rail"])
            if prev_wn or (chunk["rail"].get("wire_numbers")):
                prev_wn.update(chunk["rail"].get("wire_numbers") or {})
                prev_rail["wire_numbers"] = prev_wn
            rail_map[sid_key] = prev_rail
        for issue in chunk.get("issues") or []:
            if issue.get("flag") in {"unmapped_symbol", "unmapped_pin"}:
                unmapped.append(dict(issue))
    pending = [chunk["id"] for chunk in ws["chunks"] if chunk["status"] == "pending"]
    chunk_rows = [_chunk_public(chunk) for chunk in ws["chunks"]]
    all_decisions: list[dict[str, Any]] = []
    reason_codes: list[str] = []
    for c_row in chunk_rows:
        if c_row["status"] not in {"done", "accepted"}:
            continue
        for dec in c_row.get("decisions") or []:
            all_decisions.append(dec)
            rc = str(dec.get("reason_code") or "")
            if rc and rc not in reason_codes:
                reason_codes.append(rc)
    return {
        "workspace": ws["path"],
        "out_path": ws.get("out_path") or "",
        "target": ws["target"],
        "source_standard": ws["source_standard"],
        "source_path": ws.get("source_path") or "",
        "sheets": list(ws.get("sheets") or []),
        "whole_project": bool(ws.get("whole_project")),
        "keep_numbers": bool(ws.get("keep_numbers", False)),
        "wire_mode": _normalize_wire_mode(str(ws.get("wire_mode") or "line_ref")),
        "tag_map": tag_map,
        "planned_tag_map": _planned_tag_map(ws),
        "pin_rewrites": pin_rewrites,
        "unmapped_preview": list(ws.get("unmapped_preview") or []),
        "rail_map": rail_map,
        "unmapped": unmapped,
        "pending": pending,
        "done": not pending,
        "chunks": chunk_rows,
        "decisions": all_decisions,
        "reason_codes": reason_codes,
        "connection_check": ws.get("connection_check") or {},
        "from_to_check": ws.get("connection_check") or {},
        "same_netlist": bool((ws.get("connection_check") or {}).get("ok", True)),
    }


def _chunk_public(chunk: dict[str, Any]) -> dict[str, Any]:
    c_obj = ConversionChunk.from_dict(chunk)
    return c_obj.to_dict()


def _default_out(source: Path | None, target: str, name: str) -> Path:
    token = "iec" if target_standard(target) == "IEC" else "nema"
    if source is not None:
        source = Path(source)
        text = source.name
        if text.endswith(".pcad.yaml"):
            stem = text[: -len(".pcad.yaml")]
            return source.with_name(f"{stem}-{token}.pcad.yaml")
        return source.with_name(f"{source.stem}-{token}{source.suffix or '.yaml'}")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "project"
    return Path.cwd() / f"{slug}-{token}.pcad.yaml"


def _workspace_for(out: Path) -> Path:
    text = out.name
    if text.endswith(".pcad.yaml"):
        stem = text[: -len(".pcad.yaml")]
    else:
        stem = out.stem
    return out.with_name(stem + ".convert.json")


def _refuse_source(source: Path | str | None, dest: Path) -> None:
    if not source:
        return
    try:
        same = Path(source).resolve() == Path(dest).resolve()
    except OSError:
        same = str(source) == str(dest)
    if same:
        raise ValueError("refusing to overwrite the source project; choose a different save-as path")


def _ws_path(session: Any, workspace: str | Path | None) -> Path:
    if workspace:
        return Path(workspace)
    current = getattr(session, "_convert_workspace", None)
    if current:
        return Path(current)
    raise ValueError("no conversion workspace; call convert_standard_plan first")


def _load(path: str | Path) -> dict[str, Any]:
    dest = Path(path)
    if not dest.is_file():
        raise ValueError(f"no conversion workspace at {dest}")
    data = json.loads(dest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "chunks" not in data:
        raise ValueError(f"{dest} is not a conversion workspace")
    data["path"] = str(dest)
    return data


def _save(ws: dict[str, Any]) -> None:
    dest = Path(ws["path"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(ws, indent=2), encoding="utf-8")


def connection_report(session: Any, ws: dict[str, Any]) -> dict[str, Any]:
    """From-To nets before and after, mapped back through the conversion maps."""

    from panelcad.convert.from_to_check import check_connections

    public = _public(ws)
    before = Project.model_validate(ws["source_project"])
    return check_connections(
        before,
        session.project,
        session.catalog,
        tag_map=public["tag_map"],
        pin_rewrites=public["pin_rewrites"],
        rail_map=public["rail_map"],
    )


def _write_out(session: Any, ws: dict[str, Any]) -> None:
    from panelcad.convert.from_to_check import ConnectionLost

    report = connection_report(session, ws)
    # Mid-way through a stepped conversion the sheets are half renamed (one
    # sheet's rails converted, the next not yet), so the nets cannot match.
    # Record the check, but only block once every chunk has run. Nothing is
    # saved until then, and a copy from an earlier run is removed, so a
    # half-converted or unchecked copy never sits at the save-as path.
    partial = any(chunk.get("status") == "pending" for chunk in ws["chunks"])
    report["partial"] = partial
    ws["connection_check"] = report
    if partial or not report["ok"]:
        _drop_written(session, ws)
        _save(ws)
        if partial:
            return
        raise ConnectionLost(report, source_project=ws["source_project"])
    _save(ws)
    raw = ws.get("out_path") or ""
    if not raw:
        return
    dest = Path(raw)
    _refuse_source(ws.get("source_path"), dest)
    dropped = str(ws.get("out_dropped") or "")
    if dropped and dest.exists() and _same_path(dropped, dest):
        # We removed our own copy here and cleared the session's disk stamp.
        # Something new now sits at that path, so it is not ours to replace.
        raise FileExistsError(
            f"{dest} was created after the earlier converted copy was removed; "
            "it was not overwritten. Move it or choose a different save-as path."
        )
    session.save(dest)
    ws.pop("out_dropped", None)
    ws["out_written"] = {"path": str(dest), "sha256": _file_hash(dest)}
    _save(ws)


def _same_path(a: Path | str, b: Path | str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return str(a) == str(b)


def _file_hash(path: Path) -> str:
    import hashlib

    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _drop_written(session: Any, ws: dict[str, Any]) -> None:
    """Remove the save-as copy this workspace wrote, only if it is unchanged since.

    Saving the copy made it the session's file, so its on-disk stamp is
    cleared too; otherwise the next save to the same path is refused as
    "changed on disk".
    """

    info = ws.pop("out_written", None) or {}
    raw = str(info.get("path") or "")
    digest = str(info.get("sha256") or "")
    if not raw or not digest:
        return
    path = Path(raw)
    source = ws.get("source_path")
    try:
        if source and path.resolve() == Path(source).resolve():
            return
    except OSError:
        return
    if path.is_file() and _file_hash(path) == digest:
        try:
            path.unlink()
        except OSError:
            return
        stamped = getattr(session, "_stamped_path", None)
        try:
            same = stamped is not None and Path(stamped).resolve() == path.resolve()
        except OSError:
            same = False
        ws["out_dropped"] = str(path)
        if same:
            session._disk_stamp = ""
