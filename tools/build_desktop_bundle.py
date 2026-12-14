#!/usr/bin/env python3
"""E0.3-gated desktop bundle staging, PyInstaller --onedir build, and SHA-256 packager (Slice E6.3)."""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Sequence

PUBLIC_BUNDLE_INCLUDES: tuple[str, ...] = (
    "src/career_intel",
    "examples/starter_packs",
    "examples/demo_workspace",
    "directories",
    "pyproject.toml",
    "README.md",
)

EXCLUDED_BASENAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".pytest_tmp",
        ".git",
        ".venv",
        "venv",
        ".DS_Store",
    }
)


APP_NAME = "ChatterguruCareerIntel"


def platform_tag(system: str | None = None, machine: str | None = None) -> str:
    """Name the build's OS and CPU, e.g. windows-x64 or macos-arm64."""
    os_name = (system or platform.system()).strip().lower()
    os_tag = {"windows": "windows", "darwin": "macos"}.get(os_name, "linux")
    cpu = (machine or platform.machine()).strip().lower()
    cpu_tag = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(cpu, cpu or "unknown")
    return f"{os_tag}-{cpu_tag}"


class DesktopBuildError(RuntimeError):
    """Raised when public-safe staging, E0.3 gate verification, or packaging fails."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256_manifest(artifacts: Sequence[Path], output_path: Path) -> Path:
    """Write a deterministic GNU-compatible SHA256SUMS.txt manifest."""
    if not artifacts:
        raise DesktopBuildError("At least one artifact is required to write SHA256SUMS.txt.")
    lines = [
        f"{sha256_file(artifact)}  {artifact.name}"
        for artifact in sorted(artifacts, key=lambda p: p.name)
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return output_path


def stage_public_source_tree(
    repo_root: Path,
    staging_dir: Path,
    *,
    includes: Sequence[str] = PUBLIC_BUNDLE_INCLUDES,
) -> Path:
    """Copy strictly allowlisted public product files into staging_dir (never owner files)."""
    root = Path(repo_root).resolve()
    dest = Path(staging_dir).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    for rel in includes:
        src = root / rel
        if not src.exists():
            continue
        if src.is_symlink():
            raise DesktopBuildError(f"Refusing to stage symlinked path: {rel}")
        target = dest / rel
        if src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            continue
        for dirpath_str, dirnames, filenames in os.walk(src, followlinks=False):
            current = Path(dirpath_str)
            kept: list[str] = []
            for dirname in sorted(dirnames):
                if dirname in EXCLUDED_BASENAMES:
                    continue
                if (current / dirname).is_symlink():
                    raise DesktopBuildError(f"Refusing to stage symlinked directory: {dirname}")
                kept.append(dirname)
            dirnames[:] = kept

            for filename in sorted(filenames):
                if filename in EXCLUDED_BASENAMES or filename.endswith((".pyc", ".pyo")):
                    continue
                src_file = current / filename
                if src_file.is_symlink():
                    raise DesktopBuildError(f"Refusing to stage symlinked file: {src_file.name}")
                rel_child = src_file.relative_to(root)
                out_file = dest / rel_child
                out_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, out_file)

    return dest


def run_public_safe_gate(
    repo_root: Path,
    target_dir: Path,
    *,
    private_list: Path | None = None,
    allow_empty_private_list: bool = False,
) -> None:
    """Run tools/check_public_safe.py fail-closed on a staged release directory."""
    gate_script = Path(repo_root) / "tools" / "check_public_safe.py"
    if not gate_script.is_file():
        raise DesktopBuildError(f"Private-data release gate script missing: {gate_script}")

    cmd = [sys.executable, str(gate_script)]
    if private_list is not None:
        cmd.extend(["--private-list", str(private_list)])
    elif allow_empty_private_list:
        cmd.append("--allow-empty-private-list")
    cmd.append(str(target_dir))

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DesktopBuildError(
            f"Private-data release gate failed (exit {proc.returncode}): {detail}"
        )


def zip_directory_deterministic(source_dir: Path, output_zip: Path) -> Path:
    """Package a staged or built --onedir directory into a deterministic ZIP."""
    src = Path(source_dir).resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    fixed_time = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(src.rglob("*")):
            if file_path.is_dir() or file_path.is_symlink():
                continue
            rel = file_path.relative_to(src).as_posix()
            info = zipfile.ZipInfo(filename=rel, date_time=fixed_time)
            info.create_system = 3  # Unix, so the ZIP bytes do not depend on the build OS
            info.compress_type = zipfile.ZIP_DEFLATED
            # Keep the execute bit, or the macOS/Linux app will not start after unzipping.
            executable = os.name != "nt" and os.access(file_path, os.X_OK)
            info.external_attr = (0o100755 if executable else 0o100644) << 16
            zf.writestr(info, file_path.read_bytes())
    return output_zip


def build_pyinstaller_command(
    *,
    staged_root: Path,
    dist_dir: Path,
    work_dir: Path,
    app_name: str = APP_NAME,
) -> list[str]:
    """Construct the PyInstaller --onedir build command from a gated staged tree."""
    sep = ";" if os.name == "nt" else ":"
    launcher_script = staged_root / "src" / "career_intel" / "desktop_launcher.py"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--name",
        app_name,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--paths",
        str(staged_root / "src"),
        "--add-data",
        f"{staged_root / 'src' / 'career_intel'}{sep}career_intel",
        "--add-data",
        f"{staged_root / 'examples' / 'starter_packs'}{sep}examples/starter_packs",
        "--add-data",
        f"{staged_root / 'examples' / 'demo_workspace'}{sep}examples/demo_workspace",
    ]
    if (staged_root / "directories").is_dir():
        cmd.extend(["--add-data", f"{staged_root / 'directories'}{sep}directories"])
    # The UI is run from its source files, which PyInstaller does not analyse, so
    # collect every career_intel module to pull in the libraries the pages import.
    cmd.extend(
        [
            "--collect-submodules",
            "career_intel",
            "--collect-all",
            "streamlit",
            str(launcher_script),
        ]
    )
    return cmd


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_desktop_bundle",
        description="Stage public-safe sources, run E0.3 gate, optionally build PyInstaller --onedir, and emit SHA256SUMS.txt.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("dist/desktop"),
        help="Directory for staged/built release artifacts.",
    )
    parser.add_argument(
        "--private-list",
        type=Path,
        default=None,
        help="Path to external private-string list for tools/check_public_safe.py.",
    )
    parser.add_argument(
        "--allow-empty-private-list",
        action="store_true",
        help="Dry-run only: allow running without a private list (fail-closed by default).",
    )
    parser.add_argument(
        "--stage-only",
        action="store_true",
        help="Stage allowlisted public sources, verify E0.3 gate, and create a gated source snapshot ZIP without invoking PyInstaller.",
    )
    args = parser.parse_args(argv)

    out_dir = Path(args.output_dir).resolve()
    staging_dir = out_dir / "staged_public_tree"
    stage_public_source_tree(args.repo_root, staging_dir)
    run_public_safe_gate(
        args.repo_root,
        staging_dir,
        private_list=args.private_list,
        allow_empty_private_list=args.allow_empty_private_list,
    )

    if args.stage_only:
        snapshot_zip = zip_directory_deterministic(
            staging_dir, out_dir / "career-intel-public-snapshot.zip"
        )
        manifest = write_sha256_manifest([snapshot_zip], out_dir / "SHA256SUMS.txt")
        sys.stdout.write(f"Staged and gated snapshot: {snapshot_zip}\nManifest: {manifest}\n")
        return 0

    dist_dir = out_dir / "pyinstaller_dist"
    work_dir = out_dir / "pyinstaller_work"
    cmd = build_pyinstaller_command(
        staged_root=staging_dir, dist_dir=dist_dir, work_dir=work_dir
    )
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise DesktopBuildError(f"PyInstaller build failed with exit code {proc.returncode}.")

    built_dir = dist_dir / APP_NAME
    run_public_safe_gate(
        args.repo_root,
        built_dir,
        private_list=args.private_list,
        allow_empty_private_list=args.allow_empty_private_list,
    )
    bundle_zip = zip_directory_deterministic(
        built_dir, out_dir / f"{APP_NAME}-{platform_tag()}.zip"
    )
    manifest = write_sha256_manifest([bundle_zip], out_dir / "SHA256SUMS.txt")
    sys.stdout.write(f"Built and gated desktop bundle: {bundle_zip}\nManifest: {manifest}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
