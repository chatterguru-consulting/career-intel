"""Fail-closed E0.3-gated clean public repository snapshot exporter (Slice E0.4b / FR-0.2 & FR-0.3).

Exports ONLY git-tracked, allowlisted public product files into a fresh directory
(excluding owner profile, resumes, personal configs, local data, and git history).
Refuses when untracked or git-ignored files sit under the allowlist, when a tracked
file name looks like a secret store, or when any exported path or file content
matches the external private-string list. The staged copy is scanned by
``tools/check_public_safe.py`` with no excluded directories, and staging is deleted
with zero output on any failure.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

SNAPSHOT_SCHEMA_VERSION = "1"
MANIFEST_FILENAME = "PUBLIC_SNAPSHOT_MANIFEST.json"

ALLOWLIST_DIRS: tuple[str, ...] = (
    "src",
    "tests",
    "tools",
    "directories",
    "examples",
    "web",
    "docs",
    "templates",
)
ALLOWLIST_ROOT_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "requirements.txt",
    "streamlit_app.py",
    "Dockerfile",
    "render.yaml",
    ".streamlit/config.toml",
    "README.md",
    "IP_BOUNDARY.md",
    "AGENTS.md",
    ".gitignore",
    "LICENSE",
)
# Build and cache directories that are never exported. Always a superset of the E0.3
# gate's own DEFAULT_EXCLUDED_DIRS (merged in at load time), and the staged copy is
# then scanned with NO excluded directories, so nothing exported can go unscanned.
EXCLUDED_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".pytest_tmp",
        ".ruff_cache",
        ".mypy_cache",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
    }
)
EXCLUDED_DIR_SUFFIXES: tuple[str, ...] = (".egg-info",)
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo", ".pyd", ".tmp"})
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class PublicSnapshotError(RuntimeError):
    """Raised when public snapshot export fails safety, confirmation, or E0.3 checks."""


@dataclass(frozen=True)
class PublicSnapshotResult:
    """Verified clean public repository snapshot export summary."""

    destination: Path
    manifest_path: Path
    file_count: int
    tree_sha256: str
    gate_passed: bool
    # Tracked allowlisted files left out because they sit in build/cache directories.
    skipped: tuple[str, ...] = ()


def _load_gate_module(gate_script: Path) -> ModuleType:
    """Import the E0.3 gate so the exporter shares its exclusions and matching rules."""
    if not gate_script.is_file():
        raise PublicSnapshotError(f"Missing E0.3 gate script: {gate_script}")
    name = "_career_intel_public_safe_gate"
    spec = importlib.util.spec_from_file_location(name, gate_script)
    if spec is None or spec.loader is None:
        raise PublicSnapshotError(f"Cannot load E0.3 gate script: {gate_script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise PublicSnapshotError(f"Cannot load E0.3 gate script: {gate_script}: {exc}") from exc
    return module


def _load_secret_name_rule() -> Callable[[str], bool]:
    """Reuse the bundle exporter's secret-store file-name rule (case-folded, ``.env*``)."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    from career_intel.bundle import _is_forbidden_filename

    def is_secret_name(rel_posix: str) -> bool:
        # The bundle rule covers ".env*" and secret-store stems; "prod.env" style names too.
        return _is_forbidden_filename(rel_posix) or rel_posix.casefold().endswith(".env")

    return is_secret_name


def _is_junction(path: Path) -> bool:
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        return bool(checker(path))
    tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if tag is None:
        return False
    try:
        return getattr(os.lstat(path), "st_reparse_tag", None) == tag
    except OSError:
        return False


def _refuse_linked_path(raw: Path, what: str) -> Path:
    """Check the UNRESOLVED path and every existing parent for symlinks/junctions.

    Returns the absolute, unresolved path. Must run before ``resolve()``, which would
    otherwise follow the link and hide it.
    """
    absolute = Path(os.path.abspath(Path(raw).expanduser()))
    for candidate in (absolute, *absolute.parents):
        if candidate.is_symlink() or _is_junction(candidate):
            raise PublicSnapshotError(
                f"Refusing {what}: {candidate} is a symlink or junction (checked {absolute})."
            )
    return absolute


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _validate_destination(destination: Path, source_root: Path) -> Path:
    absolute = _refuse_linked_path(destination, "destination")
    for part in absolute.parts:
        stem = Path(part).stem.upper()
        if stem in _WINDOWS_RESERVED_NAMES or part.upper() in _WINDOWS_RESERVED_NAMES:
            raise PublicSnapshotError(f"Destination contains Windows reserved name: {part!r}")
    dest = absolute.resolve()
    if _is_within(dest, source_root):
        raise PublicSnapshotError(
            f"Refusing a destination inside the source repository: {dest}"
        )
    if dest.exists():
        if not dest.is_dir():
            raise PublicSnapshotError(f"Destination exists and is not a directory: {dest}")
        if any(dest.iterdir()):
            raise PublicSnapshotError(f"Refusing to overwrite non-empty directory: {dest}")
    return dest


def _validate_private_list(
    private_list: Path, source_root: Path, gate: ModuleType
) -> tuple[Path, tuple[Any, ...]]:
    absolute = _refuse_linked_path(private_list, "private-list file")
    path = absolute.resolve()
    if not path.is_file():
        raise PublicSnapshotError(
            f"External --private-list file not found: {path}. Export fails closed without it."
        )
    if _is_within(path, source_root):
        raise PublicSnapshotError(
            "Private-list file must be stored OUTSIDE the source repository (FR-0.2)."
        )
    try:
        rules = tuple(gate.load_private_rules(path))
    except gate.PrivateListError as exc:
        raise PublicSnapshotError(f"Invalid private-list file: {exc}") from exc
    if not rules:
        raise PublicSnapshotError(
            "Private-list file contains no active terms; refusing to bypass E0.3 gate."
        )
    return path, rules


def _git(source_root: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "-C", str(source_root), *args],
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PublicSnapshotError(f"git is required to list exportable files: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise PublicSnapshotError(f"git {args[0]} failed in {source_root}: {detail}")
    return proc.stdout


def _is_allowlisted(rel_posix: str) -> bool:
    if rel_posix in ALLOWLIST_ROOT_FILES:
        return True
    return rel_posix.split("/", 1)[0] in ALLOWLIST_DIRS and "/" in rel_posix


def _is_build_artifact(rel_posix: str, excluded_dirs: frozenset[str]) -> bool:
    parts = rel_posix.split("/")
    for part in parts[:-1]:
        if part in excluded_dirs or part.endswith(EXCLUDED_DIR_SUFFIXES):
            return True
    return Path(parts[-1]).suffix.lower() in EXCLUDED_SUFFIXES


def _parse_untracked_and_ignored(status_z: bytes) -> list[str]:
    tokens = status_z.decode("utf-8", errors="surrogateescape").split("\0")
    found: list[str] = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            i += 1  # porcelain -z puts the rename/copy source in the next field
        if code in ("??", "!!"):
            found.append(path.rstrip("/"))
    return found


def _collect_allowlisted_files(
    source_root: Path,
    excluded_dirs: frozenset[str],
    is_secret_name: Callable[[str], bool],
) -> tuple[list[tuple[Path, str]], list[str]]:
    """Return sorted (abs_src_path, rel_posix) pairs for TRACKED allowlisted files.

    Only files git tracks are exported. Untracked or git-ignored files under the
    allowlist (local ``.env`` files, private notes) make the export refuse, so a dirty
    tree is never published by accident; build/cache output is the only exception.
    """
    toplevel = _git(source_root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    if not toplevel or Path(toplevel).resolve() != source_root:
        raise PublicSnapshotError(
            f"Source root must be the top level of a git repository: {source_root}"
        )

    pathspec = ["--", *ALLOWLIST_ROOT_FILES, *ALLOWLIST_DIRS]
    status = _git(
        source_root,
        "status",
        "--porcelain=v1",
        "-z",
        "--ignored=traditional",
        "--untracked-files=all",
        *pathspec,
    )
    stray = sorted(
        path
        for path in _parse_untracked_and_ignored(status)
        if _is_allowlisted(path) and not _is_build_artifact(path, excluded_dirs)
    )
    if stray:
        secret_like = [p for p in stray if is_secret_name(p)]
        listing = "\n".join(f"- {p}" for p in stray[:50])
        reason = (
            "including secret-like files " + ", ".join(secret_like[:10])
            if secret_like
            else "commit or remove them first"
        )
        raise PublicSnapshotError(
            f"Refusing export: {len(stray)} untracked or git-ignored file(s) under the public "
            f"allowlist ({reason}):\n{listing}"
        )

    listed = _git(source_root, "ls-files", "-z", "--cached", *pathspec)
    collected: list[tuple[Path, str]] = []
    skipped: list[str] = []
    for rel_posix in sorted(set(listed.decode("utf-8", errors="surrogateescape").split("\0"))):
        if not rel_posix or not _is_allowlisted(rel_posix):
            continue
        if _is_build_artifact(rel_posix, excluded_dirs):
            skipped.append(rel_posix)
            continue
        if is_secret_name(rel_posix):
            raise PublicSnapshotError(
                f"Refusing export: tracked allowlisted file looks like a secret store: {rel_posix}"
            )
        parts = rel_posix.split("/")
        for depth in range(1, len(parts) + 1):
            candidate = source_root.joinpath(*parts[:depth])
            if candidate.is_symlink() or _is_junction(candidate):
                raise PublicSnapshotError(
                    f"Refusing symlinked or junctioned path in export: {rel_posix}"
                )
        fpath = source_root.joinpath(*parts)
        if not fpath.is_file():
            # Tracked but deleted in the working tree: nothing to export.
            skipped.append(rel_posix)
            continue
        collected.append((fpath, rel_posix))

    collected.sort(key=lambda pair: pair[1])
    return collected, skipped


def _check_paths_against_private_list(
    rel_paths: Sequence[str], rules: Sequence[Any], gate: ModuleType
) -> None:
    """Fail closed if any exported path (as listed in the manifest) matches a private rule."""
    for rel_posix in rel_paths:
        findings = gate._scan_text(rel_posix, "path", rules)
        if findings:
            rule_ids = sorted({f.rule_index for f in findings if f.rule_index is not None})
            raise PublicSnapshotError(
                "E0.3 private-data release gate FAILED: an exported file path matches private "
                f"rule(s) {rule_ids} (path redacted); aborted export."
            )


def _scan_staging(
    gate: ModuleType, staging_dir: Path, rules: Sequence[Any], expected_files: int
) -> None:
    """Scan the complete staged copy with NO excluded directories, then prove full coverage."""
    report = gate.scan_targets([staging_dir], rules, excluded_dirs=frozenset())
    if not report.passed:
        detail = "\n".join(f.format_line(show_match=False) for f in report.findings)
        raise PublicSnapshotError(
            f"E0.3 private-data release gate FAILED; aborted export and deleted staging.\n{detail}"
        )
    if report.scanned_files != expected_files:
        raise PublicSnapshotError(
            "E0.3 private-data release gate FAILED: scanned "
            f"{report.scanned_files} of {expected_files} staged file(s); aborted export."
        )


def _compute_tree_hash(entries: Sequence[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for rel_posix, file_sha in entries:
        h.update(f"{rel_posix}:{file_sha}\n".encode("utf-8"))
    return h.hexdigest()


def export_public_snapshot(
    *,
    source_root: Path,
    destination: Path,
    private_list: Path,
    confirmed: bool = False,
    gate_script: Path | None = None,
) -> PublicSnapshotResult:
    """Export an E0.3-verified clean public snapshot to ``destination`` atomically.

    Requires ``confirmed=True``. Fails closed and removes all staged files if
    ``tools/check_public_safe.py`` reports any private-string match.
    """
    if confirmed is not True:
        raise PublicSnapshotError(
            "Explicit confirmation (confirmed=True) is required before exporting a public snapshot."
        )

    src_root = Path(source_root).expanduser().resolve()
    gate_path = (
        Path(gate_script) if gate_script else Path(__file__).resolve().parent / "check_public_safe.py"
    )
    gate = _load_gate_module(gate_path)
    dest = _validate_destination(Path(destination), src_root)
    _priv_path, rules = _validate_private_list(Path(private_list), src_root, gate)

    excluded_dirs = EXCLUDED_DIR_NAMES | frozenset(gate.DEFAULT_EXCLUDED_DIRS)
    files, skipped = _collect_allowlisted_files(src_root, excluded_dirs, _load_secret_name_rule())
    if not files:
        raise PublicSnapshotError("No allowlisted public files found to export.")
    _check_paths_against_private_list([rel for _, rel in files], rules, gate)

    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".public_snapshot_stage_", dir=str(dest.parent)))
    manifest_entries: list[tuple[str, str]] = []
    try:
        for abs_src, rel_posix in files:
            target = staging / Path(*rel_posix.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            data = abs_src.read_bytes()
            target.write_bytes(data)
            manifest_entries.append((rel_posix, hashlib.sha256(data).hexdigest()))

        # Mandatory fail-closed E0.3 scan on the complete staged snapshot BEFORE publishing.
        _scan_staging(gate, staging, rules, len(manifest_entries))

        tree_sha = _compute_tree_hash(manifest_entries)
        manifest_payload: dict[str, Any] = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "gate_passed": True,
            "file_count": len(manifest_entries),
            "tree_sha256": tree_sha,
            "files": [{"path": p, "sha256": s} for p, s in manifest_entries],
        }
        manifest_bytes = (json.dumps(manifest_payload, indent=2) + "\n").encode("utf-8")
        manifest_tmp = staging / MANIFEST_FILENAME
        manifest_tmp.write_bytes(manifest_bytes)

        if dest.exists():
            dest.rmdir()  # verified empty above
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return PublicSnapshotResult(
        destination=dest,
        manifest_path=dest / MANIFEST_FILENAME,
        file_count=len(manifest_entries),
        tree_sha256=tree_sha,
        gate_passed=True,
        skipped=tuple(skipped),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export a fail-closed E0.3-gated clean public repository snapshot."
    )
    parser.add_argument(
        "--source-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Source repository root",
    )
    parser.add_argument("--destination", required=True, help="Empty target directory for clean snapshot")
    parser.add_argument(
        "--private-list",
        required=True,
        help="Path to external private-string list (must be outside the source repo)",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Explicit confirmation required to write the public snapshot",
    )
    args = parser.parse_args(argv)

    result = export_public_snapshot(
        source_root=Path(args.source_root),
        destination=Path(args.destination),
        private_list=Path(args.private_list),
        confirmed=args.confirm,
    )
    print(
        f"Exported {result.file_count} verified public files to {result.destination} "
        f"(tree_sha256={result.tree_sha256[:16]}...)"
    )
    if result.skipped:
        print(f"Skipped {len(result.skipped)} tracked build/cache file(s):")
        for rel in result.skipped:
            print(f"- {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
