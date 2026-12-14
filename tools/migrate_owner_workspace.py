"""Fail-closed owner workspace migration and ranked-report hash-parity tool (Slice E0.2).

Copies owner-private workspace files (``PROFILE.md``, ``profile.yaml``, ``config/``,
``resumes/source/``, and optionally ``data/``) from a source checkout into a dedicated
private workspace directory loaded via ``--root`` or ``CAREER_INTEL_WORKSPACE``, and
verifies deterministic SHA-256 ranked-report parity before finishing.

Never deletes or modifies files in ``source_root``; refuses symlinks and non-empty
target directories; requires explicit ``confirmed=True`` (``--confirm``).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from career_intel.report import build_report  # noqa: E402
from career_intel.workspaces import WORKSPACE_ENV_VAR  # noqa: E402

OWNER_FILES: tuple[str, ...] = ("PROFILE.md", "profile.yaml")
OWNER_DIRS: tuple[str, ...] = ("config", "resumes/source")
OPTIONAL_DATA_DIR = "data"
SKIP_DIR_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", ".pytest_tmp"})


class WorkspaceMigrationError(RuntimeError):
    """Raised when workspace migration safety, confirmation, or parity checks fail."""


@dataclass(frozen=True)
class ReportParityResult:
    """Deterministic SHA-256 comparison of ranked weekly report output."""

    source_sha256: str
    destination_sha256: str
    matched: bool
    line_count: int


@dataclass(frozen=True)
class WorkspaceMigrationResult:
    """Summary of one verified owner workspace migration."""

    source_root: Path
    destination: Path
    files_copied: tuple[str, ...]
    total_bytes: int
    parity: ReportParityResult | None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _is_link(path: Path) -> bool:
    """True for symlinks and Windows directory junctions (``is_symlink`` misses junctions)."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _refuse_symlinks(raw: Path, label: str) -> Path:
    # Only the final path component is checked: symlinked system parents such as
    # macOS ``/tmp`` -> ``/private/tmp`` are fine; files copied later are checked
    # individually against the resolved source root.
    absolute = Path(os.path.abspath(Path(raw).expanduser()))
    if _is_link(absolute):
        raise WorkspaceMigrationError(f"Refusing {label}: {absolute} is a symlink or junction.")
    return absolute


def _require_inside(path: Path, root: Path, rel: str) -> None:
    real = Path(os.path.realpath(path))
    if not _is_within(real, root):
        raise WorkspaceMigrationError(
            f"Refusing {rel}: it resolves outside the source workspace ({real})."
        )


def _validate_destination(source_root: Path, destination: Path) -> Path:
    abs_dest = _refuse_symlinks(destination, "destination")
    resolved_dest = abs_dest.resolve()
    allowed_ignored = (source_root / "owner_workspace").resolve()
    if _is_within(resolved_dest, source_root) and resolved_dest != allowed_ignored:
        raise WorkspaceMigrationError(
            "Destination must be outside the source repository (or the git-ignored "
            f"`owner_workspace/` directory): {resolved_dest}"
        )
    if resolved_dest.exists():
        if not resolved_dest.is_dir():
            raise WorkspaceMigrationError(
                f"Destination exists and is not a directory: {resolved_dest}"
            )
        if any(resolved_dest.iterdir()):
            raise WorkspaceMigrationError(
                f"Refusing to overwrite non-empty destination directory: {resolved_dest}"
            )
    return resolved_dest


def _normalize_report_text(text: str, root: Path) -> str:
    resolved = str(root.resolve())
    posix = root.resolve().as_posix()
    return text.replace(resolved, "<WORKSPACE_ROOT>").replace(posix, "<WORKSPACE_ROOT>")


def verify_workspace_report_parity(
    source_root: Path,
    destination_root: Path,
    *,
    week: str = "e02-parity",
    generated_date: date | None = None,
) -> ReportParityResult:
    """Verify identical ranked weekly report output (SHA-256) between two workspaces.

    Both reports use one pinned ``generated_date`` so a run crossing midnight cannot
    produce a spurious mismatch.
    """
    src_root = Path(source_root).expanduser().resolve()
    dst_root = Path(destination_root).expanduser().resolve()
    report_date = generated_date or date.today()
    with tempfile.TemporaryDirectory(prefix="ci_parity_") as td:
        tmp_dir = Path(td)
        src_report = build_report(
            root=src_root,
            week=week,
            output_path=tmp_dir / "src_report.md",
            generated_date=report_date,
        )
        dst_report = build_report(
            root=dst_root,
            week=week,
            output_path=tmp_dir / "dst_report.md",
            generated_date=report_date,
        )
    src_norm = _normalize_report_text(src_report, src_root)
    dst_norm = _normalize_report_text(dst_report, dst_root)
    src_sha = hashlib.sha256(src_norm.encode("utf-8")).hexdigest()
    dst_sha = hashlib.sha256(dst_norm.encode("utf-8")).hexdigest()
    return ReportParityResult(
        source_sha256=src_sha,
        destination_sha256=dst_sha,
        matched=(src_sha == dst_sha),
        line_count=len(dst_norm.splitlines()),
    )


def _collect_owner_files(source_root: Path, *, include_data: bool) -> list[tuple[Path, str]]:
    collected: list[tuple[Path, str]] = []
    for rel_file in OWNER_FILES:
        src = source_root / rel_file
        if _is_link(src):
            raise WorkspaceMigrationError(f"Refusing symlinked owner file: {rel_file}")
        if src.is_file():
            _require_inside(src, source_root, rel_file)
            collected.append((src, rel_file))

    dir_list = list(OWNER_DIRS)
    if include_data:
        dir_list.append(OPTIONAL_DATA_DIR)

    for rel_dir in dir_list:
        base = source_root / rel_dir
        if _is_link(base):
            raise WorkspaceMigrationError(f"Refusing symlinked owner directory: {rel_dir}")
        if not base.is_dir():
            continue
        _require_inside(base, source_root, rel_dir)
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            kept: list[str] = []
            for d in sorted(dirnames):
                if d in SKIP_DIR_NAMES:
                    continue
                sub_dir = Path(dirpath) / d
                if _is_link(sub_dir):
                    # os.walk descends into Windows junctions even with followlinks=False.
                    rel = sub_dir.relative_to(source_root).as_posix()
                    raise WorkspaceMigrationError(
                        f"Refusing symlinked or junction directory inside owner tree: {rel}"
                    )
                kept.append(d)
            dirnames[:] = kept
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                rel_posix = fpath.relative_to(source_root).as_posix()
                _require_inside(fpath, source_root, rel_posix)
                collected.append((fpath, rel_posix))

    collected.sort(key=lambda pair: pair[1])
    return collected


def migrate_owner_workspace(
    *,
    source_root: Path,
    destination: Path,
    confirmed: bool = False,
    include_data: bool = True,
    verify_parity: bool = True,
) -> WorkspaceMigrationResult:
    """Copy owner workspace files into ``destination`` atomically and verify report parity."""
    if confirmed is not True:
        raise WorkspaceMigrationError(
            "Explicit confirmation (confirmed=True) is required before migrating workspace files."
        )
    if verify_parity and not include_data:
        raise WorkspaceMigrationError(
            "Report parity compares the ranked opportunities in data/, so it cannot pass "
            "when data/ is not copied. Use --skip-parity together with --no-data."
        )

    src_root = _refuse_symlinks(Path(source_root), "source root").resolve()
    if not src_root.is_dir():
        raise WorkspaceMigrationError(f"Source root is not a directory: {src_root}")

    dest = _validate_destination(src_root, Path(destination))
    files = _collect_owner_files(src_root, include_data=include_data)
    if not files:
        raise WorkspaceMigrationError(
            f"No owner workspace files (PROFILE.md, profile.yaml, config/, resumes/source/) found in {src_root}."
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".owner_ws_stage_", dir=str(dest.parent)))
    copied: list[str] = []
    total_bytes = 0
    try:
        for abs_src, rel_posix in files:
            target = staging / Path(*rel_posix.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            data = abs_src.read_bytes()
            target.write_bytes(data)
            copied.append(rel_posix)
            total_bytes += len(data)

        # Ensure standard workspace subdirs exist so reports and tailored drafts work immediately.
        for subdir in ("reports", "resumes/tailored"):
            (staging / subdir).mkdir(parents=True, exist_ok=True)

        parity: ReportParityResult | None = None
        if verify_parity:
            parity = verify_workspace_report_parity(src_root, staging)
            if not parity.matched:
                raise WorkspaceMigrationError(
                    "Ranked weekly report parity FAILED between source and migrated workspace "
                    f"(source={parity.source_sha256[:16]}, dest={parity.destination_sha256[:16]})."
                )

        if dest.exists():
            dest.rmdir()
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return WorkspaceMigrationResult(
        source_root=src_root,
        destination=dest,
        files_copied=tuple(copied),
        total_bytes=total_bytes,
        parity=parity,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate personal owner workspace files out of the product repository with report hash-parity verification."
    )
    parser.add_argument(
        "--source-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Source repository root containing personal PROFILE.md / config / resumes.",
    )
    parser.add_argument(
        "--destination",
        required=True,
        help="Empty private target directory outside the repo (or git-ignored owner_workspace/).",
    )
    parser.add_argument(
        "--no-data",
        action="store_true",
        help="Skip copying data/ captures and discovery inbox files.",
    )
    parser.add_argument(
        "--skip-parity",
        action="store_true",
        help="Skip SHA-256 weekly report parity verification.",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Explicit confirmation required to write the migrated private workspace.",
    )
    args = parser.parse_args(argv)

    try:
        result = migrate_owner_workspace(
            source_root=Path(args.source_root),
            destination=Path(args.destination),
            confirmed=args.confirm,
            include_data=not args.no_data,
            verify_parity=not args.skip_parity,
        )
    except WorkspaceMigrationError as exc:
        print(f"Migration refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"Migrated {len(result.files_copied)} files ({result.total_bytes:,} bytes) "
        f"to {result.destination}"
    )
    if result.parity is not None:
        print(
            f"Report parity verified: SHA-256 {result.parity.destination_sha256[:16]}... "
            f"({result.parity.line_count} lines)"
        )
    print(f"Next: set {WORKSPACE_ENV_VAR}={result.destination}")
    print(f"  or run: python -m career_intel.ui --root \"{result.destination}\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
