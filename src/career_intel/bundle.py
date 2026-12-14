"""Deterministic, security-hardened .careerbundle.zip import/export (Slice E1.4)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import re
import stat
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

from .workspace_profile import (
    WorkspaceProfile,
    WorkspaceProfileError,
    load_workspace_profile,
    validate_workspace_profile_data,
)

BUNDLE_SCHEMA_VERSION = "1"
BUNDLE_FORMAT = "careerbundle"
MANIFEST_FILENAME = "bundle_manifest.json"
FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)

MAX_BUNDLE_FILES = 500
MAX_BUNDLE_BYTES = 25 * 1024 * 1024  # 25 MiB total uncompressed
MAX_SINGLE_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB per file
# Compressed archive cap, checked before the archive is read into memory.
MAX_ARCHIVE_BYTES = MAX_BUNDLE_BYTES + 1024 * 1024
# profile.yaml and the browser JSON bridge are small, strictly validated documents.
MAX_PROFILE_BYTES = 256 * 1024
# ZIP "made by" system: always Unix, so the same workspace exports the same bytes on any OS.
_ZIP_CREATE_SYSTEM_UNIX = 3

_ALLOWED_ROOT_FILES = frozenset({"profile.yaml", "PROFILE.md", "README.md"})
_ALLOWED_DIR_EXTENSIONS: Mapping[str, frozenset[str]] = {
    "config": frozenset({".yaml", ".yml"}),
    "resumes/source": frozenset({".md", ".txt"}),
    "resumes/tailored": frozenset({".md", ".json", ".docx", ".txt"}),
    "data/pursuits": frozenset({".json", ".md"}),
    "data/discovery/accepted": frozenset({".json"}),
    "data/discovery/feedback": frozenset({".json"}),
    "data/raw/job_posts": frozenset({".md", ".txt"}),
    "data/raw/contracting_opportunities": frozenset({".md", ".txt"}),
}

# Whole file stems that name a secrets store. Matched against the stem only, so an
# ordinary job post such as "1password_platform_engineer.md" is not mistaken for one.
_FORBIDDEN_STEM_RE = re.compile(
    r"^(?:secrets?|credentials?|passwords?|api[_-]?keys?|tokens?|private[_-]?keys?|"
    r"service[_-]?account)$"
)
# Characters Windows cannot store in a file name (":" would also create an NTFS stream).
_WINDOWS_INVALID_CHARS_RE = re.compile(r'[<>:"|?*\x00-\x1f]')
_SECRET_CONTENT_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(
        r"\b(?:OPENAI|ANTHROPIC|GEMINI)_API_KEY\s*[:=]\s*['\"]?[A-Za-z0-9._-]{12,}",
        re.IGNORECASE,
    ),
)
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


class CareerBundleError(ValueError):
    """Raised when a .careerbundle.zip fails validation, safety, or confirmation checks."""


@dataclass(frozen=True)
class BundleFileEntry:
    """One verified file entry inside a .careerbundle.zip archive."""

    rel_path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class BundleInspection:
    """Read-only inspection summary of a validated .careerbundle.zip archive."""

    schema_version: str
    files: tuple[BundleFileEntry, ...]
    total_bytes: int
    has_manifest: bool


@dataclass(frozen=True)
class BundleExportResult:
    """Result of exporting a workspace to deterministic .careerbundle.zip bytes/file."""

    output_path: Path | None
    bundle_bytes: bytes
    sha256: str
    files: tuple[BundleFileEntry, ...]
    total_bytes: int
    # Allowlisted paths left out because their names look like secret stores.
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True)
class BundleImportResult:
    """Result of a confirmed atomic .careerbundle.zip workspace import."""

    destination: Path
    files_written: tuple[str, ...]
    total_bytes: int


def _is_forbidden_filename(rel_posix: str) -> bool:
    base = posixpath.basename(rel_posix.casefold())
    if base.startswith(".env"):
        return True
    stem = base.split(".", 1)[0]
    return bool(_FORBIDDEN_STEM_RE.match(stem))


def _contains_secret_material(rel_posix: str, data: bytes) -> bool:
    if rel_posix.casefold().endswith(".docx"):
        return False
    text = data.decode("utf-8", errors="ignore")
    return any(pattern.search(text) for pattern in _SECRET_CONTENT_PATTERNS)


def _validate_rel_posix_path(raw_name: str, *, allow_manifest: bool = False) -> str:
    if not raw_name or "\x00" in raw_name:
        raise CareerBundleError("Bundle contains an empty or null-byte path.")
    if "\\" in raw_name:
        raise CareerBundleError(f"Bundle member uses non-POSIX backslash path: {raw_name!r}")
    if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
        raise CareerBundleError(f"Bundle member uses absolute or drive-prefixed path: {raw_name!r}")

    parts = raw_name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise CareerBundleError(f"Bundle member contains unsafe traversal segment: {raw_name!r}")

    for part in parts:
        if _WINDOWS_INVALID_CHARS_RE.search(part) or part.endswith((" ", ".")):
            raise CareerBundleError(
                f"Bundle member name is not a valid Windows file name: {raw_name!r}"
            )
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES or part.upper() in _WINDOWS_RESERVED_NAMES:
            raise CareerBundleError(f"Bundle member contains Windows reserved name: {raw_name!r}")

    normalized = posixpath.normpath(raw_name)
    if normalized != raw_name or normalized.startswith(".."):
        raise CareerBundleError(f"Bundle member path is not normalized: {raw_name!r}")

    if allow_manifest and normalized == MANIFEST_FILENAME:
        return normalized

    if _is_forbidden_filename(normalized):
        raise CareerBundleError(f"Bundle member looks like a secret/key file: {normalized!r}")

    if not is_allowed_bundle_path(normalized):
        raise CareerBundleError(f"Bundle member is outside the portable workspace allowlist: {normalized!r}")

    return normalized


def is_allowed_bundle_path(rel_posix: str) -> bool:
    """Return True if a normalized POSIX relative path belongs to the workspace allowlist."""
    if rel_posix in _ALLOWED_ROOT_FILES:
        return True
    suffix = Path(rel_posix).suffix.lower()
    for prefix, allowed_exts in _ALLOWED_DIR_EXTENSIONS.items():
        if rel_posix.startswith(prefix + "/") and suffix in allowed_exts:
            return True
    return False


def _collect_exportable_files(
    workspace_root: Path,
) -> tuple[list[tuple[str, bytes]], list[str]]:
    root = Path(workspace_root)
    if root.is_symlink() or not root.is_dir():
        raise CareerBundleError(f"Workspace directory is invalid or symlinked: {root}")

    collected: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    total_bytes = 0

    for dirpath_str, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath_str)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname.startswith(".") or dirname in {"__pycache__", ".git", ".venv", "venv"}:
                continue
            sub = current / dirname
            if sub.is_symlink():
                raise CareerBundleError(f"Refusing to bundle symlinked directory: {sub.name}")
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            file_path = current / filename
            rel_posix = file_path.relative_to(root).as_posix()
            if not is_allowed_bundle_path(rel_posix):
                continue
            if file_path.is_symlink():
                raise CareerBundleError(f"Refusing to bundle symlinked file: {rel_posix}")
            if _is_forbidden_filename(rel_posix):
                skipped.append(rel_posix)
                continue
            try:
                _validate_rel_posix_path(rel_posix)
            except CareerBundleError:
                # Import would refuse this name, so do not export it either.
                skipped.append(rel_posix)
                continue
            raw = file_path.read_bytes()
            if len(raw) > MAX_SINGLE_FILE_BYTES:
                raise CareerBundleError(
                    f"Workspace file exceeds single-file bundle limit ({MAX_SINGLE_FILE_BYTES} bytes): {rel_posix}"
                )
            if _contains_secret_material(rel_posix, raw):
                raise CareerBundleError(
                    f"Refusing to export file containing secret/API-key material: {rel_posix}"
                )
            total_bytes += len(raw)
            if total_bytes > MAX_BUNDLE_BYTES:
                raise CareerBundleError(
                    f"Workspace exceeds maximum bundle size ({MAX_BUNDLE_BYTES} bytes)."
                )
            if len(collected) + 1 > MAX_BUNDLE_FILES:
                raise CareerBundleError(
                    f"Workspace exceeds maximum bundle file count ({MAX_BUNDLE_FILES})."
                )
            collected.append((rel_posix, raw))

    collected.sort(key=lambda item: item[0])
    if not collected:
        raise CareerBundleError("Workspace contains no portable files to export.")
    return collected, sorted(skipped)


def _write_deterministic_zip(files: list[tuple[str, bytes]]) -> tuple[bytes, tuple[BundleFileEntry, ...]]:
    entries: list[BundleFileEntry] = []
    for rel_posix, raw in files:
        entries.append(
            BundleFileEntry(
                rel_path=rel_posix,
                size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )

    manifest_obj = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "format": BUNDLE_FORMAT,
        "file_count": len(entries),
        "files": [
            {"path": e.rel_path, "size": e.size, "sha256": e.sha256} for e in entries
        ],
    }
    manifest_bytes = (
        json.dumps(manifest_obj, indent=2, sort_keys=False) + "\n"
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        def _add_member(name: str, payload: bytes) -> None:
            info = zipfile.ZipInfo(filename=name, date_time=FIXED_ZIP_DATE_TIME)
            info.create_system = _ZIP_CREATE_SYSTEM_UNIX
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zf.writestr(info, payload)

        _add_member(MANIFEST_FILENAME, manifest_bytes)
        for rel_posix, raw in files:
            _add_member(rel_posix, raw)

    return buf.getvalue(), tuple(entries)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise CareerBundleError(f"Refusing to overwrite symlink: {path}")
    stem = path.stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES or path.name.upper() in _WINDOWS_RESERVED_NAMES:
        raise CareerBundleError(f"Refusing to write Windows reserved filename: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".bundle_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def export_workspace_bundle(
    workspace_root: Path,
    output_path: Path | None = None,
) -> BundleExportResult:
    """Export portable workspace files into a deterministic .careerbundle.zip."""
    files, skipped = _collect_exportable_files(workspace_root)
    bundle_bytes, entries = _write_deterministic_zip(files)
    total_bytes = sum(e.size for e in entries)

    saved_path: Path | None = None
    if output_path is not None:
        dest = Path(output_path)
        _atomic_write_bytes(dest, bundle_bytes)
        saved_path = dest

    return BundleExportResult(
        output_path=saved_path,
        bundle_bytes=bundle_bytes,
        sha256=hashlib.sha256(bundle_bytes).hexdigest(),
        files=entries,
        total_bytes=total_bytes,
        skipped=tuple(skipped),
    )


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


def _read_and_validate_bundle(
    source: Path | str | bytes,
    *,
    max_files: int = MAX_BUNDLE_FILES,
    max_total_bytes: int = MAX_BUNDLE_BYTES,
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
) -> tuple[BundleInspection, dict[str, bytes]]:
    if isinstance(source, (str, os.PathLike)):
        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise CareerBundleError(f"Bundle archive is missing or symlinked: {source}")
        if source.stat().st_size > MAX_ARCHIVE_BYTES:
            raise CareerBundleError(
                f"Bundle archive file exceeds maximum size ({MAX_ARCHIVE_BYTES} bytes)."
            )
        raw_zip = source.read_bytes()
    else:
        raw_zip = bytes(source)
        if len(raw_zip) > MAX_ARCHIVE_BYTES:
            raise CareerBundleError(
                f"Bundle archive exceeds maximum size ({MAX_ARCHIVE_BYTES} bytes)."
            )

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise CareerBundleError(f"Invalid or corrupt .careerbundle.zip archive: {exc}") from exc

    payloads: dict[str, bytes] = {}
    entries: list[BundleFileEntry] = []
    manifest_data: Mapping[str, object] | None = None
    total_bytes = 0

    with zf:
        infos = zf.infolist()
        if len(infos) > max_files + 1:
            raise CareerBundleError(
                f"Bundle archive exceeds maximum file count ({max_files})."
            )
        seen_names: set[str] = set()
        seen_folded: set[str] = set()
        for info in infos:
            if _is_zip_symlink(info):
                raise CareerBundleError(
                    f"Bundle archive contains forbidden symlink member: {info.filename!r}"
                )
            if info.is_dir():
                continue
            rel = _validate_rel_posix_path(info.filename, allow_manifest=True)
            if rel in seen_names or rel.casefold() in seen_folded:
                # Case-only duplicates would silently overwrite each other on Windows/macOS.
                raise CareerBundleError(f"Bundle archive contains duplicate member: {rel!r}")
            seen_names.add(rel)
            seen_folded.add(rel.casefold())

            if info.file_size > max_single_file_bytes:
                raise CareerBundleError(
                    f"Bundle member exceeds single-file size limit ({max_single_file_bytes} bytes): {rel}"
                )
            if total_bytes + info.file_size > max_total_bytes:
                raise CareerBundleError(
                    f"Bundle archive exceeds maximum decompressed size ({max_total_bytes} bytes)."
                )

            data = zf.read(info)
            if len(data) > max_single_file_bytes:
                raise CareerBundleError(
                    f"Bundle member decompressed size exceeds limit ({max_single_file_bytes} bytes): {rel}"
                )
            total_bytes += len(data)
            if total_bytes > max_total_bytes:
                raise CareerBundleError(
                    f"Bundle archive exceeds maximum decompressed size ({max_total_bytes} bytes)."
                )

            if rel == MANIFEST_FILENAME:
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CareerBundleError(f"Malformed {MANIFEST_FILENAME}: {exc}") from exc
                if not isinstance(parsed, Mapping):
                    raise CareerBundleError(f"{MANIFEST_FILENAME} must be a JSON object.")
                if str(parsed.get("schema_version", "")) != BUNDLE_SCHEMA_VERSION:
                    raise CareerBundleError(
                        f"Unsupported bundle schema_version: {parsed.get('schema_version')!r}"
                    )
                manifest_data = parsed
                continue

            if _contains_secret_material(rel, data):
                raise CareerBundleError(
                    f"Bundle member contains forbidden secret/API-key material: {rel}"
                )

            payloads[rel] = data
            entries.append(
                BundleFileEntry(
                    rel_path=rel,
                    size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                )
            )

    if not entries:
        raise CareerBundleError("Bundle archive contains no portable workspace files.")

    if manifest_data is None:
        raise CareerBundleError(
            f"Bundle archive has no {MANIFEST_FILENAME}; it was not made by Career Intel."
        )
    manifest_files = manifest_data.get("files")
    if not isinstance(manifest_files, list):
        raise CareerBundleError("bundle_manifest.json 'files' must be a list.")
    expected = {
        str(item["path"]): str(item["sha256"])
        for item in manifest_files
        if isinstance(item, Mapping) and "path" in item and "sha256" in item
    }
    actual = {e.rel_path: e.sha256 for e in entries}
    if expected != actual:
        raise CareerBundleError(
            "Bundle integrity check failed: archive contents do not match bundle_manifest.json."
        )

    if "profile.yaml" in payloads:
        _validate_profile_payload(payloads["profile.yaml"])

    entries.sort(key=lambda e: e.rel_path)
    inspection = BundleInspection(
        schema_version=BUNDLE_SCHEMA_VERSION,
        files=tuple(entries),
        total_bytes=sum(e.size for e in entries),
        has_manifest=manifest_data is not None,
    )
    return inspection, payloads


def _validate_profile_payload(data: bytes) -> None:
    if len(data) > MAX_PROFILE_BYTES:
        raise CareerBundleError(
            f"profile.yaml exceeds maximum size ({MAX_PROFILE_BYTES} bytes)."
        )
    try:
        parsed = yaml.safe_load(data.decode("utf-8"))
        validate_workspace_profile_data(parsed, source_kind="profile_yaml")
    except (UnicodeDecodeError, yaml.YAMLError, WorkspaceProfileError) as exc:
        raise CareerBundleError(f"Bundle profile.yaml is not a valid profile: {exc}") from exc


def inspect_workspace_bundle(
    source: Path | str | bytes,
    *,
    max_files: int = MAX_BUNDLE_FILES,
    max_total_bytes: int = MAX_BUNDLE_BYTES,
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
) -> BundleInspection:
    """Validate and inspect a .careerbundle.zip read-only without writing anything."""
    inspection, _ = _read_and_validate_bundle(
        source,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        max_single_file_bytes=max_single_file_bytes,
    )
    return inspection


def import_workspace_bundle(
    source: Path | str | bytes,
    destination: Path,
    *,
    confirmed: bool = False,
    max_files: int = MAX_BUNDLE_FILES,
    max_total_bytes: int = MAX_BUNDLE_BYTES,
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
) -> BundleImportResult:
    """Import a validated .careerbundle.zip into a fresh workspace directory."""
    if confirmed is not True:
        raise CareerBundleError(
            "Workspace bundle import requires explicit confirmation (confirmed=True)."
        )

    dest = Path(destination)
    if dest.is_symlink():
        raise CareerBundleError(f"Refusing to import into symlink destination: {dest}")
    if dest.parent.exists() and dest.parent.is_symlink():
        raise CareerBundleError(
            f"Refusing to import beneath symlinked directory: {dest.parent}"
        )
    for part in dest.parts:
        stem = Path(part).stem.upper()
        if stem in _WINDOWS_RESERVED_NAMES or part.upper() in _WINDOWS_RESERVED_NAMES:
            raise CareerBundleError(f"Destination contains Windows reserved name: {part!r}")
    if dest.exists():
        if not dest.is_dir():
            raise CareerBundleError(f"Destination exists and is not a directory: {dest}")
        if any(dest.iterdir()):
            raise CareerBundleError(
                f"Refusing to overwrite non-empty workspace directory: {dest}"
            )

    inspection, payloads = _read_and_validate_bundle(
        source,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        max_single_file_bytes=max_single_file_bytes,
    )

    # Stage the whole workspace beside the destination, then move it into place, so
    # a failure part-way through never leaves a half-imported workspace behind.
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".bundle_import_", dir=str(dest.parent)))
    written: list[str] = []
    try:
        for entry in inspection.files:
            target = staging / Path(*entry.rel_path.split("/"))
            _atomic_write_bytes(target, payloads[entry.rel_path])
            written.append(entry.rel_path)
        if dest.exists():
            dest.rmdir()  # verified empty above
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return BundleImportResult(
        destination=dest,
        files_written=tuple(written),
        total_bytes=inspection.total_bytes,
    )


def export_profile_json(workspace_root: Path) -> str:
    """Serialize the workspace's active WorkspaceProfile to JSON for web-tier continuity."""
    profile = load_workspace_profile(workspace_root)
    return json.dumps(profile.to_dict(), indent=2, sort_keys=False) + "\n"


def import_profile_json(raw_json: str) -> WorkspaceProfile:
    """Parse and strictly validate a browser-stored WorkspaceProfile JSON string."""
    if len(raw_json.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise CareerBundleError(
            f"Profile JSON exceeds maximum size ({MAX_PROFILE_BYTES} bytes)."
        )
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise CareerBundleError(f"Invalid profile JSON: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise CareerBundleError("Profile JSON must be an object.")
    try:
        return validate_workspace_profile_data(parsed, source_kind="profile_yaml")
    except WorkspaceProfileError as exc:
        raise CareerBundleError(str(exc)) from exc
