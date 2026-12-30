#!/usr/bin/env python3
"""Verify that release version metadata and example digital-twin manifests are in sync.

Usage (from the repo root):

    python scripts/check_release_sync.py
    python scripts/check_release_sync.py --fix
    python scripts/check_release_sync.py --root /path/to/checkout --json
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SyncIssue:
    """One release-sync failure."""

    path: str
    kind: str
    message: str


@dataclass(frozen=True)
class SyncReport:
    """Result of checking (and optionally fixing) a checkout's release sync."""

    root: str
    version: str | None
    pyproject_version: str | None
    checked_manifests: tuple[str, ...]
    updated_manifests: tuple[str, ...]
    issues: tuple[SyncIssue, ...]

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "root": self.root,
            "version": self.version,
            "pyproject_version": self.pyproject_version,
            "checked_manifests": list(self.checked_manifests),
            "updated_manifests": list(self.updated_manifests),
            "issues": [
                {"path": item.path, "kind": item.kind, "message": item.message}
                for item in self.issues
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SyncReport:
        issues = tuple(
            SyncIssue(
                path=str(item.get("path", "")),
                kind=str(item.get("kind", "")),
                message=str(item.get("message", "")),
            )
            for item in data.get("issues", ())
            if isinstance(item, dict)
        )
        return cls(
            root=str(data.get("root", "")),
            version=data.get("version"),
            pyproject_version=data.get("pyproject_version"),
            checked_manifests=tuple(str(p) for p in data.get("checked_manifests", ())),
            updated_manifests=tuple(str(p) for p in data.get("updated_manifests", ())),
            issues=issues,
        )


def read_version_py(root: Path) -> tuple[str | None, SyncIssue | None]:
    """Read ``__version__`` from ``<root>/src/panelcad/version.py`` without importing."""

    rel = "src/panelcad/version.py"
    path = root / "src" / "panelcad" / "version.py"
    if not path.is_file():
        return None, SyncIssue(path=rel, kind="missing_version", message=f"Missing {rel}")
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        return None, SyncIssue(
            path=rel,
            kind="invalid_version",
            message=f"Could not parse {rel}: {exc}",
        )
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        val = node.value.value.strip()
                        if val:
                            return val, None
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "__version__":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    val = node.value.value.strip()
                    if val:
                        return val, None
    return None, SyncIssue(
        path=rel,
        kind="missing_version",
        message=f"Could not find string __version__ in {rel}",
    )


def read_pyproject_version(root: Path) -> tuple[str | None, SyncIssue | None]:
    """Read ``[project].version`` from ``<root>/pyproject.toml``."""

    rel = "pyproject.toml"
    path = root / rel
    if not path.is_file():
        return None, SyncIssue(path=rel, kind="missing_pyproject", message=f"Missing {rel}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, SyncIssue(
            path=rel,
            kind="invalid_pyproject",
            message=f"Could not parse {rel}: {exc}",
        )
    project = data.get("project")
    if not isinstance(project, dict):
        return None, SyncIssue(
            path=rel,
            kind="missing_pyproject_version",
            message=f"Missing [project] table in {rel}",
        )
    raw_version = project.get("version")
    if not isinstance(raw_version, str) or not raw_version.strip():
        return None, SyncIssue(
            path=rel,
            kind="missing_pyproject_version",
            message=f"Missing [project].version in {rel}",
        )
    return raw_version.strip(), None


def _detect_line_ending(path: Path) -> bytes:
    if path.is_file():
        try:
            raw = path.read_bytes()
        except OSError:
            return b"\n"
        if b"\r\n" in raw:
            return b"\r\n"
        if b"\n" in raw:
            return b"\n"
    return b"\n"


def _serialize_manifest(manifest: dict[str, Any], *, line_ending: bytes = b"\n") -> bytes:
    text = json.dumps(manifest, indent=2) + "\n"
    data = text.encode("utf-8")
    if line_ending == b"\r\n":
        data = data.replace(b"\n", b"\r\n")
    return data


def _describe_manifest_diff(committed: Any, fresh: dict[str, Any]) -> str:
    if not isinstance(committed, dict):
        return f"expected JSON object, got {type(committed).__name__}"
    parts: list[str] = []
    if committed.get("generator") != fresh.get("generator"):
        parts.append(f"generator {committed.get('generator')!r} != {fresh.get('generator')!r}")
    all_keys = sorted(set(committed) | set(fresh))
    other_keys = [
        key
        for key in all_keys
        if key != "generator"
        and (
            (key in committed) != (key in fresh)
            or committed.get(key) != fresh.get(key)
        )
    ]
    if other_keys:
        parts.append("differs in: " + ", ".join(other_keys))
    return "; ".join(parts) if parts else "content differs"


def _can_run_in_process(root: Path, expected_version: str | None) -> bool:
    """True only when importing ``panelcad`` in this process will use ``root/src``."""

    src_dir = (root / "src").resolve()
    pkg = sys.modules.get("panelcad")
    if pkg is None:
        return True
    loaded_file = getattr(pkg, "__file__", None)
    if not loaded_file:
        return False
    try:
        if not Path(loaded_file).resolve().is_relative_to(src_dir):
            return False
    except OSError:
        return False
    version_mod = sys.modules.get("panelcad.version")
    if version_mod is not None and getattr(version_mod, "__version__", None) != expected_version:
        return False
    paths_mod = sys.modules.get("panelcad.library.paths")
    if paths_mod is not None:
        try:
            if paths_mod.repo_root().resolve() != root:
                return False
        except OSError:
            return False
    return True


def _run_in_subprocess(root: Path, *, fix: bool) -> SyncReport:
    """Run the sync check in a clean Python process pinned to ``root/src``."""

    src_dir = (root / "src").resolve()
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--root",
        str(root),
        "--json",
        "--in-process",
    ]
    if fix:
        cmd.append("--fix")

    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    pp_parts = [str(src_dir)]
    for item in existing_pp.split(os.pathsep):
        if not item:
            continue
        try:
            if Path(item).resolve() == src_dir:
                continue
        except OSError:
            pass
        pp_parts.append(item)
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.setdefault("PYDANTIC_AI_NO_BANNER", "1")

    try:
        proc = subprocess.run(
            cmd,
            env=env,
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return SyncReport(
            root=str(root),
            version=None,
            pyproject_version=None,
            checked_manifests=(),
            updated_manifests=(),
            issues=(
                SyncIssue(
                    path="scripts/check_release_sync.py",
                    kind="subprocess_error",
                    message=f"Failed to launch release sync subprocess: {exc}",
                ),
            ),
        )

    stdout = proc.stdout.strip()
    if stdout:
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and "issues" in data:
            return SyncReport.from_dict(data)

    detail = proc.stderr.strip() or stdout or f"exit code {proc.returncode}"
    return SyncReport(
        root=str(root),
        version=None,
        pyproject_version=None,
        checked_manifests=(),
        updated_manifests=(),
        issues=(
            SyncIssue(
                path="src/panelcad",
                kind="checkout_error",
                message=f"Release sync subprocess failed: {detail}",
            ),
        ),
    )


def _check_in_process(root: Path, *, fix: bool) -> SyncReport:
    root = root.resolve()
    src_dir = (root / "src").resolve()
    issues: list[SyncIssue] = []
    checked: list[str] = []
    updated: list[str] = []

    disk_version, ver_issue = read_version_py(root)
    if ver_issue is not None:
        issues.append(ver_issue)

    pyproject_version, py_issue = read_pyproject_version(root)
    if py_issue is not None:
        issues.append(py_issue)

    if disk_version and pyproject_version and disk_version != pyproject_version:
        issues.append(
            SyncIssue(
                path="pyproject.toml",
                kind="version_mismatch",
                message=(
                    f"Version mismatch: pyproject.toml={pyproject_version!r} "
                    f"!= src/panelcad/version.py={disk_version!r}"
                ),
            )
        )

    pkg_init = src_dir / "panelcad" / "__init__.py"
    if not pkg_init.is_file():
        issues.append(
            SyncIssue(
                path="src/panelcad/__init__.py",
                kind="missing_source",
                message="Checkout is missing src/panelcad/__init__.py",
            )
        )
    if not (root / "libraries" / "builtin").is_dir():
        issues.append(
            SyncIssue(
                path="libraries/builtin",
                kind="missing_libraries",
                message="Checkout is missing libraries/builtin",
            )
        )

    can_import = (
        disk_version is not None
        and pkg_init.is_file()
        and (root / "libraries" / "builtin").is_dir()
        and (root / "pyproject.toml").is_file()
    )
    if not can_import:
        return SyncReport(
            root=str(root),
            version=disk_version,
            pyproject_version=pyproject_version,
            checked_manifests=tuple(checked),
            updated_manifests=tuple(updated),
            issues=tuple(issues),
        )

    src_str = str(src_dir)
    if not sys.path or sys.path[0] != src_str:
        sys.path.insert(0, src_str)

    try:
        import panelcad
        import panelcad.version as version_mod
        from panelcad.api.session import Session
        from panelcad.core.digital_twin import build_digital_twin_manifest
        from panelcad.examples.panels import EXAMPLE_PANELS
        from panelcad.library.paths import repo_root
    except (ImportError, OSError, SyntaxError, ValueError) as exc:
        issues.append(
            SyncIssue(
                path="src/panelcad",
                kind="checkout_import_error",
                message=f"Could not import panelcad from {src_dir}: {exc}",
            )
        )
        return SyncReport(
            root=str(root),
            version=disk_version,
            pyproject_version=pyproject_version,
            checked_manifests=tuple(checked),
            updated_manifests=tuple(updated),
            issues=tuple(issues),
        )

    loaded_file = getattr(panelcad, "__file__", None)
    if not loaded_file or not Path(loaded_file).resolve().is_relative_to(src_dir):
        issues.append(
            SyncIssue(
                path="src/panelcad",
                kind="wrong_source",
                message=(
                    f"Imported panelcad from {loaded_file!r}, expected source under {src_dir}"
                ),
            )
        )
        return SyncReport(
            root=str(root),
            version=disk_version,
            pyproject_version=pyproject_version,
            checked_manifests=tuple(checked),
            updated_manifests=tuple(updated),
            issues=tuple(issues),
        )

    runtime_version = str(getattr(version_mod, "__version__", "") or "")
    if runtime_version != disk_version:
        issues.append(
            SyncIssue(
                path="src/panelcad/version.py",
                kind="version_mismatch",
                message=(
                    f"Imported panelcad.version.__version__={runtime_version!r} "
                    f"!= disk {disk_version!r}"
                ),
            )
        )
        return SyncReport(
            root=str(root),
            version=disk_version,
            pyproject_version=pyproject_version,
            checked_manifests=tuple(checked),
            updated_manifests=tuple(updated),
            issues=tuple(issues),
        )

    resolved_repo = repo_root().resolve()
    if resolved_repo != root:
        issues.append(
            SyncIssue(
                path="libraries/builtin",
                kind="wrong_repo_root",
                message=f"PanelCAD repo_root() resolved to {resolved_repo}, expected {root}",
            )
        )
        return SyncReport(
            root=str(root),
            version=runtime_version,
            pyproject_version=pyproject_version,
            checked_manifests=tuple(checked),
            updated_manifests=tuple(updated),
            issues=tuple(issues),
        )

    panels_dir = root / "examples" / "panels"
    expected_generator = f"panelcad/{runtime_version}"

    for spec in EXAMPLE_PANELS:
        rel_proj = f"examples/panels/{spec.filename}"
        rel_manifest = f"examples/panels/{spec.manifest_filename}"
        proj_path = panels_dir / spec.filename
        manifest_path = panels_dir / spec.manifest_filename

        if not proj_path.is_file():
            issues.append(
                SyncIssue(
                    path=rel_proj,
                    kind="missing_project",
                    message=f"Missing example panel project {rel_proj}",
                )
            )
            continue

        try:
            session = Session.open(proj_path)
            fresh = build_digital_twin_manifest(
                session.project,
                session.catalog,
                example_id=spec.id,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            issues.append(
                SyncIssue(
                    path=rel_proj,
                    kind="generation_error",
                    message=f"Failed to generate digital-twin manifest from {rel_proj}: {exc}",
                )
            )
            continue

        if fresh.get("generator") != expected_generator:
            issues.append(
                SyncIssue(
                    path=rel_manifest,
                    kind="generator_mismatch",
                    message=(
                        f"Generated manifest for {rel_proj} stamped generator "
                        f"{fresh.get('generator')!r}, expected {expected_generator!r}"
                    ),
                )
            )
            continue

        checked.append(rel_manifest)
        committed: Any = None
        missing_manifest = not manifest_path.is_file()
        parse_error: str | None = None
        if not missing_manifest:
            try:
                committed = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                parse_error = str(exc)

        in_sync = not missing_manifest and parse_error is None and committed == fresh
        if in_sync:
            continue

        if fix:
            line_ending = _detect_line_ending(manifest_path)
            try:
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_bytes(_serialize_manifest(fresh, line_ending=line_ending))
                reloaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                issues.append(
                    SyncIssue(
                        path=rel_manifest,
                        kind="write_error",
                        message=f"Failed to regenerate {rel_manifest}: {exc}",
                    )
                )
                continue
            if reloaded != fresh:
                issues.append(
                    SyncIssue(
                        path=rel_manifest,
                        kind="write_error",
                        message=f"Regenerated {rel_manifest} did not round-trip cleanly",
                    )
                )
                continue
            updated.append(rel_manifest)
            continue

        if missing_manifest:
            issues.append(
                SyncIssue(
                    path=rel_manifest,
                    kind="missing_manifest",
                    message=f"Missing example twin manifest {rel_manifest}",
                )
            )
        elif parse_error is not None:
            issues.append(
                SyncIssue(
                    path=rel_manifest,
                    kind="invalid_manifest",
                    message=f"Invalid JSON in {rel_manifest}: {parse_error}",
                )
            )
        else:
            detail = _describe_manifest_diff(committed, fresh)
            issues.append(
                SyncIssue(
                    path=rel_manifest,
                    kind="stale_manifest",
                    message=f"{rel_manifest} is out of sync with {rel_proj} ({detail})",
                )
            )

    return SyncReport(
        root=str(root),
        version=runtime_version,
        pyproject_version=pyproject_version,
        checked_manifests=tuple(checked),
        updated_manifests=tuple(updated),
        issues=tuple(issues),
    )


def check_release_sync(
    root: Path,
    *,
    fix: bool = False,
    in_process: bool = False,
) -> SyncReport:
    """Verify (and optionally regenerate) release metadata and example twin manifests.

    Always evaluates against the source tree under ``root/src``. When a different
    ``panelcad`` checkout is already imported in this process, delegates to a clean
    subprocess with ``PYTHONPATH`` pinned to ``root/src``.
    """

    resolved = Path(root).resolve()
    disk_version, _ = read_version_py(resolved)
    if in_process or _can_run_in_process(resolved, disk_version):
        return _check_in_process(resolved, fix=fix)
    return _run_in_subprocess(resolved, fix=fix)


def format_report(report: SyncReport) -> str:
    """Render a human-readable summary of *report*."""

    if report.ok:
        if report.updated_manifests:
            names = ", ".join(report.updated_manifests)
            return (
                f"Release sync OK ({report.version}): "
                f"regenerated {len(report.updated_manifests)} manifest(s) ({names})."
            )
        return (
            f"Release sync OK ({report.version}): pyproject.toml and "
            f"{len(report.checked_manifests)} example twin manifest(s) are in sync."
        )

    lines = [f"Release sync check failed for {report.root}:"]
    for issue in report.issues:
        lines.append(f"  - [{issue.kind}] {issue.message}")
    manifest_kinds = {"missing_manifest", "invalid_manifest", "stale_manifest"}
    if any(issue.kind in manifest_kinds for issue in report.issues):
        lines.append(
            "Run `python scripts/check_release_sync.py --fix` to regenerate example twin manifests."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository checkout root (default: repo containing this script)",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="Regenerate out-of-sync, invalid, or missing example twin manifests",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_out",
        help="Print the check report as JSON",
    )
    parser.add_argument(
        "--in-process",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)

    root = (args.root or Path(__file__).resolve().parent.parent).resolve()
    report = check_release_sync(root, fix=args.fix, in_process=args.in_process)
    if args.json_out:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        stream = sys.stdout if report.ok else sys.stderr
        print(format_report(report), file=stream)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
